"""Shared OCR-candidate routing and occurrence-level visual evidence.

This module never edits body, notes, or OCR. Disagreement is a review task,
not permission to insert an anchor or rebuild a page from OCR.
"""
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

ANCHOR = re.compile(r"\[\^[^\]\s]+\]")
SUP = re.compile(r"\$\s*\^?\{\s*\d+\s*\}\s*\$|<sup>.*?</sup>|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\^[^\]]+\]")
REVIEW_FLAGS = {"missing_expected_markers", "marker_review_required"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def normalize_hints(hints):
    """Normalize current objects and legacy lists/strings without losing repeats."""
    if not isinstance(hints, dict):
        raise ValueError("prescan hints must be a page mapping")
    result = {}
    for page, entries in hints.items():
        page = str(int(page))
        if isinstance(entries, str):
            entries = [entries]
        if not isinstance(entries, list):
            raise ValueError(f"page {page}: malformed prescan hints")
        values = []
        for entry in entries:
            if isinstance(entry, str):
                matches = list(ANCHOR.finditer(entry))
                for i, m in enumerate(matches):
                    end = matches[i + 1].start() if i + 1 < len(matches) else len(entry)
                    values.append({"anchor": m.group(), "context": entry[m.end():end].strip("、（）… ")})
                if entry.strip() and not matches:
                    raise ValueError(f"page {page}: hint contains no anchor")
            elif isinstance(entry, dict) and ANCHOR.fullmatch(str(entry.get("anchor", ""))):
                values.append(dict(entry, context=str(entry.get("context") or "")))
            else:
                raise ValueError(f"page {page}: malformed hint entry")
        for index, value in enumerate(values):
            value["candidate_id"] = digest([page, index, value["anchor"], value["context"]])[:24]
        if values:
            result[page] = values
    return result


def prescan_policy(book_dir, note_location=None):
    ba = read_json(Path(book_dir) / "ai_convert/book_analysis.json", {})
    # An explicit CLI argument cannot re-enable hints forbidden by book analysis.
    locations = {ba.get("note_location"), note_location} - {None, ""}
    if "per_page_bottom" in locations or ba.get("ocr_footnote_quality") == "poor":
        return False
    return bool(locations) and locations <= {"chapter_end_notes", "book_end_notes", "mixed"}


def load_hints(book_dir, chapter_id, note_location=None):
    if not prescan_policy(book_dir, note_location):
        return {}
    data = read_json(Path(book_dir) / f"ai_convert/edits/prescan/chapter_{chapter_id}.json", {})
    if data.get("notes_sha256") is not None and data["notes_sha256"] != file_hash(
            Path(book_dir) / f"ai_convert/edits/notes/chapter_{chapter_id}.json"):
        raise ValueError("prescan note definitions changed; regenerate with --refresh")
    for source, sha in data.get("source_hashes", {}).items():
        if source not in {"raw_pages_paddle.json", "raw_pages_mineru.json"} or file_hash(Path(book_dir) / source) != sha:
            raise ValueError("prescan OCR source changed; regenerate with --refresh")
    if data.get("pathway") is not None:
        return normalize_hints(data.get("per_page_hints", {})) if data["pathway"] == 1 else {}
    if data.get("verdict") != "PASS":
        return {}
    return normalize_hints(data.get("hints", {}))


def format_hints(entries):
    return "、".join(h["anchor"] + (f"（…{h['context']}…）" if h.get("context") else "")
                    for h in entries)


def missing_hints(page_data, hints):
    hints = normalize_hints(hints or {})
    found = {m.get("anchor") for p in page_data.get("paragraphs", []) for m in p.get("markers", [])}
    return [h for h in hints.get(str(page_data.get("book_page")), []) if h["anchor"] not in found]


def norm(text):
    text = ANCHOR.sub("", str(text))
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def label(value):
    value = unicodedata.normalize("NFKC", str(value or "")).strip()
    return value if re.fullmatch(r"\d+[a-z]?|[*†‡§¶◆]+", value) else None


def occurrences(page, definitions=()):
    defs = {d["anchor"]: d for d in definitions}
    canonical = {}
    note_ids = {}
    for definition in definitions:
        key = (definition.get("kind"), definition.get("displayed_number"),
               definition.get("source_page"), definition.get("text"))
        note_ids[definition["anchor"]] = canonical.setdefault(key, definition["anchor"])
    result = []
    for para in page.get("paragraphs", []):
        by_anchor = defaultdict(list)
        for m in para.get("markers", []):
            by_anchor[m.get("anchor")].append(m)
        used = Counter()
        text = para.get("text", "")
        for match in ANCHOR.finditer(text):
            anchor = match.group()
            markers = by_anchor.get(anchor, [])
            marker = markers[min(used[anchor], len(markers) - 1)] if markers else {}
            used[anchor] += 1
            definition = defs.get(anchor, {})
            printed = (label(marker.get("raw_glyph")) or label(definition.get("displayed_number"))
                       or label(anchor[2:-1]))
            position = [page.get("book_page"), para.get("pid"), match.start(), anchor]
            result.append({"occurrence_id": digest(position)[:24], "page": page.get("book_page"),
                           "pid": para.get("pid"), "offset": match.start(), "anchor": anchor,
                           "printed_label": printed, "note_id": note_ids.get(anchor),
                           "kind": marker.get("kind"), "before": ANCHOR.sub("", text[:match.start()])[-100:],
                           "after": ANCHOR.sub("", text[match.end():])[:60]})
    return result


def context_matches(before, actual_before, after="", actual_after=""):
    left, actual = norm(before)[-32:], norm(actual_before)
    if left:
        tail = actual[-len(left):]
        return tail == left or (len(left) >= 12 and SequenceMatcher(None, left, tail).ratio() >= .88)
    right, actual = norm(after)[:32], norm(actual_after)
    return bool(right) and actual.startswith(right)


def validate_observation(data):
    if not isinstance(data, dict) or type(data.get("complete")) is not bool:
        raise ValueError("observation requires boolean complete")
    if not isinstance(data.get("uncertain_regions"), list) or not all(isinstance(x, str) for x in data["uncertain_regions"]):
        raise ValueError("observation requires uncertain_regions")
    if not isinstance(data.get("references"), list):
        raise ValueError("observation requires references")
    for ref in data["references"]:
        if not isinstance(ref, dict) or not isinstance(ref.get("before"), str) or not isinstance(ref.get("after"), str):
            raise ValueError("reference requires before/after source text")
        if ref.get("label") is not None and not label(ref["label"]):
            raise ValueError("invalid printed label")
        if not norm(ref["before"]) and not norm(ref["after"]):
            raise ValueError("reference location is empty")
    if data["complete"] and (data["uncertain_regions"] or any(r.get("label") is None for r in data["references"])):
        raise ValueError("complete observation cannot contain uncertainty")
    return data


def compare_observation(items, observation):
    """One-to-one occurrence matching; order and duplicates are not discarded."""
    refs = observation["references"]
    assigned = {}
    def match(index, seen):
        ref = refs[index]
        for j, item in enumerate(items):
            if j in seen or item["printed_label"] != ref.get("label"):
                continue
            if not context_matches(ref["before"], item["before"], ref["after"], item["after"]):
                continue
            seen.add(j)
            if j not in assigned or match(assigned[j], seen):
                assigned[j] = index
                return True
        return False
    unmatched_refs = [i for i in range(len(refs)) if not match(i, set())]
    return {"missing": [refs[i] for i in unmatched_refs],
            "extra": [item for j, item in enumerate(items) if j not in assigned],
            "matched": len(assigned)}


def load_observation(book_dir, page):
    base = Path(book_dir) / "ai_convert"
    index = read_json(base / f"marker_review/observations/page_{page:03d}.json")
    if index is None:
        return None
    record = base / "marker_review/observations" / index["record"]
    if record.parent.resolve() != (base / "marker_review/observations").resolve():
        raise ValueError("invalid observation record path")
    if file_hash(record) != index["sha256"]:
        raise ValueError("observation hash mismatch")
    data = read_json(record)
    if data.get("page") != page or data.get("image_sha256") != file_hash(base / f"page_images/page_{page:03d}.png"):
        raise ValueError("observation image version changed")
    audit_path = base / "worker_audit.jsonl"
    audited = False
    for line in audit_path.read_text().splitlines() if audit_path.exists() else []:
        entry = json.loads(line)
        if (entry.get("task") == "marker_observation" and entry.get("status") == "ok"
                and entry.get("observation_sha256") == index["sha256"]
                and entry.get("model") == data.get("model")):
            audited = True
    if not audited:
        raise ValueError("observation has no matching audit record")
    validate_observation(data["observation"])
    return data


def review_chapter(book_dir, chapter_id, persist=True):
    base = Path(book_dir) / "ai_convert"
    chapters = read_json(base / "chapters.json", [])
    chapter = next(c for c in chapters if str(c.get("id")) == str(chapter_id))
    notes = read_json(base / f"edits/notes/chapter_{chapter_id}.json", {})
    pages, items, hashes, conflicts = {}, {}, {}, []
    def add(kind, page, detail):
        item = {"kind": kind, "page": page, "detail": detail}
        item["conflict_id"] = digest(item)[:24]
        conflicts.append(item)
    try:
        hints = load_hints(book_dir, chapter_id)
    except (ValueError, TypeError, KeyError) as e:
        hints = {}
        add("invalid_prescan", chapter["start_page"], str(e))
    for pg in range(chapter["start_page"], chapter["end_page"] + 1):
        path = base / f"edits/body/page_{pg:03d}.json"
        if not path.exists():
            continue
        pages[pg] = read_json(path)
        hashes[str(pg)] = file_hash(path)
        items[pg] = occurrences(pages[pg], notes.get("definitions", []))
    confirmed = set()
    observations = {}
    for pg, page_items in items.items():
        try:
            observation = load_observation(book_dir, pg)
        except (ValueError, KeyError, TypeError, OSError) as e:
            add("invalid_observation", pg, str(e))
            continue
        if observation:
            observations[str(pg)] = observation["image_sha256"]
            value = observation["observation"]
            if not value["complete"]:
                add("visual_uncertain", pg, value["uncertain_regions"])
            else:
                comparison = compare_observation(page_items, value)
                if comparison["missing"] or comparison["extra"]:
                    add("visual_reference_mismatch", pg, comparison)
                else:
                    confirmed.add(pg)
    # Raw candidate provenance: detect edited contexts in legacy prescans too.
    prescan_path = base / f"edits/prescan/chapter_{chapter_id}.json"
    ps = read_json(prescan_path, {})
    engine = ps.get("hint_engine")
    raw_path = Path(book_dir) / f"raw_pages_{engine}.json"
    raw_pages = read_json(raw_path, {}).get("pages", []) if engine in {"mineru", "paddle"} else []
    raw_map = {str(p.get("bookPage")): p for p in raw_pages}
    for page, candidates in hints.items():
        pg = int(page)
        if pg not in pages or pg in confirmed:
            continue
        for h in candidates:
            anchor, ctx = h["anchor"], h.get("context", "")
            if ctx and page in raw_map:
                from marker_prescan import page_text
                if norm(ctx) not in norm(page_text(raw_map[page])):
                    add("prescan_source_conflict", pg, h)
            found = [o for o in items[pg] if o["anchor"] == anchor]
            if not found:
                nearby = [p for p in items if abs(p - pg) <= 3 and any(o["anchor"] == anchor for o in items[p])]
                add("candidate_page_conflict" if nearby else "candidate_unconfirmed", pg,
                    dict(h, nearby_pages=nearby))
            elif ctx:
                m = SUP.search(ctx)
                if m and not any(context_matches(ctx[:m.start()], o["before"]) for o in found):
                    add("candidate_location_conflict", pg, h)
    grouped = defaultdict(list)
    numbering = read_json(base / "book_analysis.json", {}).get("note_numbering")
    for pg, page_items in items.items():
        for item in page_items:
            m_pref = re.fullmatch(r"\[\^([A-Za-z][A-Za-z0-9_-]*?)\d+\]", str(item.get("anchor") or ""))
            scope = pg if numbering == "per_page" or item["kind"] == "editor_symbol" else (m_pref.group(1) if m_pref else None)
            if item["printed_label"]:
                grouped[(scope, item["printed_label"])].append(item)
        for issue in pages[pg].get("metadata", {}).get("issues", []):
            if ("hint_not_confirmed" in str(issue) or "not located in body" in str(issue)) and pg not in confirmed:
                add("worker_unconfirmed", pg, str(issue))
    for group in grouped.values():
        if len(group) > 1:
            for item in group:
                if item["page"] not in confirmed:
                    add("repeated_printed_label", item["page"], group)
    # Hashes bind the report to its inputs. Visual observations are re-compared
    # with current occurrences on every verify; an old verdict is never reused.
    conflicts = list({c["conflict_id"]: c for c in conflicts}.values())
    report = {"schema_version": 1, "chapter_id": chapter_id,
              "input_hashes": {"body": hashes, "notes": file_hash(base / f"edits/notes/chapter_{chapter_id}.json"),
                               "prescan": file_hash(prescan_path), "observed_images": observations},
              "occurrences": [o for page in items.values() for o in page],
              "visually_confirmed_pages": sorted(confirmed), "conflicts": conflicts,
              "status": "pending" if conflicts else "clear"}
    if persist:
        atomic_json(base / f"marker_review/chapter_{chapter_id}.json", report)
    return report


def review_errors(report):
    return [f"BLOCKED: marker_review page {c['page']} {c['kind']} ({c['conflict_id']}); "
            "run marker_review.py for independent image observation; do not insert OCR candidates"
            for c in report["conflicts"]]
