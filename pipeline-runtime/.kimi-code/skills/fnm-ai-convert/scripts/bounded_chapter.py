#!/usr/bin/env python3
"""Keep the v2 transcription/check/render path; bound generation and repair.

OCR is saved first as recovery material. Body/notes Workers keep their complete
specifications. Deterministic checks still run; only model attempts are capped.
Unresolved chapters produce a marked draft without waiving any strict gate.
"""
import argparse
import fcntl
import json
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from marker_evidence import atomic_json, file_hash, read_json
from bounded_convert import atomic_text, convert as save_ocr
from candidate_workflow import create


def chapter_checks(book, chapter):
    from verify_page_json import verify_chapter
    from gate_check import check_body_provenance, check_unresolved_reports
    errors, _ = verify_chapter(str(book), chapter)
    errors += check_body_provenance(str(book), read_json(book / "ai_convert/chapters.json"), {chapter})
    errors += check_unresolved_reports(str(book), [chapter])
    return list(dict.fromkeys(e.replace(str(book), "<book>") for e in errors))


def blocks(errors):
    return {e for e in errors if "WARNING" not in e[:40]}


def jobs_for(chapter, analysis):
    body = set(range(chapter["start_page"], chapter["end_page"] + 1))
    notes = set()
    span = chapter.get("note_pages")
    if analysis.get("note_location") != "per_page_bottom" and isinstance(span, list) and len(span) == 2:
        notes = set(range(span[0], span[1] + 1))
        # The first notes page may include body. Its BODY Worker emits both.
        mixed = {span[0]} & body
        body -= notes - mixed
        notes -= mixed
    return [("body", p) for p in sorted(body)] + [("notes", p) for p in sorted(notes)]


def payload(book, chapter, task, page):
    if task == "body":
        return read_json(book / f"ai_convert/edits/body/page_{page:03d}.json", {})
    data = read_json(book / f"ai_convert/edits/notes/chapter_{chapter}.json", {})
    return {"definitions": [d for d in data.get("definitions", [])
                            if d.get("source_page") == page or d.get("continued_on_page") == page]}


def text_of(data):
    return "\n".join(p.get("text", "") for p in data.get("paragraphs", data.get("definitions", []))
                     if isinstance(p, dict))


_CONTINUABLE_KINDS = {"body", "blockquote", "poetry"}
_NOTE_HEAD = re.compile(r"^(\d{1,3})(?:\.\s+|\s+)(\S[\s\S]*)$")
# A footnote glued onto a body paragraph: "…regulations 80 37 Geo. III".
# The boundary is a letter, then a short number, then another numbered token.
# "c. 96" is not split: the character before the space is a dot.
_NOTE_SPLIT = re.compile(
    r"(?<=[A-Za-z])\s+(?=\d{1,3}\s+(?:[A-Z“\"‘']|\d+\s+[A-Za-z&]))")
_DOT_NOTE = re.compile(r"(?<=[A-Za-z])\.(\d{1,3})(?!\d)")


def vision_chain(provider, model, fallbacks):
    """Primary model, then at most two different fallback models."""
    from worker_call import known_provider
    chain = [{"provider": provider, "model": model, "role": "primary"}]
    for item in fallbacks or []:
        if not isinstance(item, dict):
            raise ValueError("fallback model must include provider and model")
        name = str(item.get("provider") or "")
        chosen = str(item.get("model") or "")
        if not name or not chosen:
            raise ValueError("fallback model must include provider and model")
        if not known_provider(name):
            raise ValueError(f"Unknown fallback provider: {name}")
        if any(entry["provider"] == name and entry["model"] == chosen for entry in chain):
            continue
        if sum(entry["role"] == "fallback" for entry in chain) >= 2:
            break
        chain.append({"provider": name, "model": chosen, "role": "fallback"})
    return chain


def parse_fallback_args(values):
    parsed = []
    for raw in values or []:
        provider, separator, model = str(raw).partition(":")
        if not separator or not provider or not model or ":" in model:
            raise ValueError(f"fallback must be provider:model, got {raw}")
        parsed.append({"provider": provider, "model": model})
    if len(parsed) > 2:
        raise ValueError("at most two fallback models")
    return parsed


def _first_continuable(page):
    for para in page.get("paragraphs") or []:
        if not isinstance(para, dict):
            continue
        if para.get("kind") in _CONTINUABLE_KINDS:
            return para
    return None


def continuity_regressed(old, new):
    """True when a mid-sentence page keeps its text but drops continues_from_prev."""
    before, after = _first_continuable(old), _first_continuable(new)
    if not before or not after:
        return False
    if not before.get("continues_from_prev") or after.get("continues_from_prev"):
        return False
    text = (after.get("text") or "").lstrip("*_“\"' ")
    return bool(text) and text[0].islower()


def _anchors(page):
    found = set()
    for para in page.get("paragraphs") or []:
        if not isinstance(para, dict):
            continue
        for marker in para.get("markers") or []:
            if isinstance(marker, dict) and marker.get("anchor"):
                found.add(marker["anchor"])
        found.update(re.findall(r"\[\^[^\]]+\]", para.get("text") or ""))
    return found


def _defined(page):
    return {item.get("anchor") for item in (page.get("notes_definitions") or [])
            if isinstance(item, dict) and item.get("anchor") and str(item.get("text") or "").strip()}


def supplies_missing_bottom_definitions(old, new):
    missing = _anchors(old) - _defined(old)
    return bool(missing) and missing <= _defined(new)


def _new_page_blockers(page, old_errors, new_errors):
    token = f"page {page}"
    padded = f"page_{int(page):03d}"

    def own(errors):
        return {error for error in errors
                if "WARNING" not in error[:40]
                and (token in error or padded in error)
                and "low_coverage" not in error}

    return bool(own(new_errors) - own(old_errors))


def is_intentionally_empty(body):
    """True when a body page is legitimately empty (blank/plate or explained paratext skip)."""
    if not isinstance(body, dict):
        return False
    regions = body.get("regions") or []
    if "blank" in regions:
        return True
    return (
        "paratext" in regions
        and "body" not in regions
        and bool((body.get("metadata") or {}).get("issues"))
    )


def should_ocr_backfill(body, budget):
    """OCR copy is the last resort after every configured model has failed.

    A selected vision page stays, even when a later round dies on a cut
    connection or an unparseable response.
    """
    # A notes-only vision page has no body paragraphs but is a valid delivery.
    if body.get("mode") != "ocr_fallback" and _defined(body):
        return False
    if (body.get("mode") != "ocr_fallback" and not body.get("error") and not body.get("errors")
            and not text_of(body).strip()
            and (body.get("is_blank") is True or body.get("blocks") == [])):
        return False
    if (text_of(body).strip() or is_intentionally_empty(body)) and body.get("mode") != "ocr_fallback":
        return False
    return (not text_of(body).strip() and not is_intentionally_empty(body)) or (
        budget.get("used", 0) >= 3 and budget.get("last_failed"))


def _note_definition(number, text, page):
    return {
        "anchor": f"[^{number}]",
        "kind": "endnote_num",
        "displayed_number": number,
        "text": text.strip(),
        "source_page": page,
        "anchor_page": None,
    }


def split_body_and_notes(paragraphs, page):
    """Separate numbered footnote paragraphs from body text.

    A marker is inserted only when the definition text was actually split out.
    """
    body_texts = []
    definitions = []
    for text in paragraphs:
        chunks = [part.strip() for part in _NOTE_SPLIT.split(text) if part.strip()] or [text.strip()]
        for index, chunk in enumerate(chunks):
            match = _NOTE_HEAD.match(chunk)
            # A chunk split off the end of a paragraph, or a later paragraph that
            # itself begins with a note number, is a definition. The opening
            # paragraph is left as body so a page of prose is not relabelled.
            starts_note = bool(match) and (index > 0 or body_texts or definitions)
            if starts_note:
                definitions.append(_note_definition(match.group(1), match.group(2), page))
                continue
            body_texts.append(chunk)
    numbers = {item["displayed_number"] for item in definitions}

    def mark(text):
        return _DOT_NOTE.sub(
            lambda found: f".[^{found.group(1)}]" if found.group(1) in numbers else found.group(0),
            text)

    return [mark(text) for text in body_texts], definitions


def fallback_cause(reason):
    text = str(reason).lower()
    if "refusal" in text or "moderation" in text:
        return "vision_refusal"
    if "unreadable" in text:
        return "vision_unreadable"
    return "vision_attempts_exhausted"


def error_pages(error):
    unquoted = re.sub(r": last ends '.*?(?:If boundary is exact|$)", "", str(error))
    unquoted = re.sub(r"'[^']*'", "", unquoted)
    found = set()
    for a, b in re.findall(r"between page (\d+) and (\d+)", unquoted):
        found.update((int(a), int(b)))
    for a, b in re.findall(r"(?:page\s+)?(\d+)→(\d+)", unquoted):
        found.update((int(a), int(b)))
    found.update(int(p) for p in re.findall(r"(?:page\s+|page_)(\d+)", unquoted))
    found.update(int(p) for p in re.findall(r"\bp0*(\d+)_\d+\b", unquoted))
    return found


def affected_pages(errors, book, chapter, jobs):
    found = set()
    anchors = set()
    for error in blocks(errors):
        found.update(error_pages(error))
        anchors.update(re.findall(r"\[\^[^\]]+\]", error))
    if anchors:
        for task, page in jobs:
            if any(a in json.dumps(payload(book, chapter, task, page), ensure_ascii=False) for a in anchors):
                found.add(page)
    # Unlocalized chapter failures remain actionable, but still get one repair.
    if blocks(errors) and not found:
        found = {p for _, p in jobs}
    return found


def _is_quota_error(message):
    s = str(message or '')
    return bool(re.search(r'GoUsageLimitError|usage\s+limit|quota\s+will\s+reset|\bquota\b.*(?:limit|exceeded|reached|exhausted)', s, re.I)) or (
        '(429)' in s and bool(re.search(r'limit|quota|reset', s, re.I))
    )


def _page_has_low_coverage(page, errors):
    for error in errors:
        locations = error_pages(error)
        if page in locations and any(
            term in error.lower()
            for term in ("covers only ", "transcription volume suspiciously low", "low_coverage")
        ):
            return True
    return False


def needs_full_worker(task, page, errors):
    if task == "notes":
        return True
    if _page_has_low_coverage(page, errors):
        return True
    for error in blocks(errors):
        locations = error_pages(error)
        if locations and page not in locations:
            continue
        if any(term in error.lower() for term in ("no definition", "under-segment", "continuity mismatch",
                "paragraph_summary", "schema", "coverage", "missing", "no paragraphs", "paratext")):
            return True
    return False


_AUDIT_ROWS_CACHE = {}


def _audit_rows(audit):
    try:
        st = audit.stat()
    except OSError:
        return ()
    key = (str(audit), st.st_mtime_ns, st.st_size)
    cached = _AUDIT_ROWS_CACHE.get(key)
    if cached is not None:
        return cached
    rows = []
    for line in audit.read_text(encoding='utf-8').splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    if len(_AUDIT_ROWS_CACHE) > 32:
        _AUDIT_ROWS_CACHE.clear()
    _AUDIT_ROWS_CACHE[key] = tuple(rows)
    return _AUDIT_ROWS_CACHE[key]


def independent_vision_page(book, page):
    """Verify the selected bytes and the chain of any image-checked repairs."""
    book = Path(book)
    name = f'page_{page:03d}.json'
    sha = file_hash(book / 'ai_convert/edits/body' / name)
    if not sha:
        return False
    known = set()
    # Older diagnostic receipts predate the audit field. Their attempt file
    # remains immutable; its hash can seed a subsequent repair's parent chain.
    delivery = book.parent.parent
    if delivery.name.startswith('chapter_'):
        for attempt in delivery.glob(f'attempts/page_{page:03d}_round_*/book'):
            for receipt in (attempt / 'ai_convert/requests').glob('*.json'):
                if read_json(receipt, {}).get('input_policy') == 'image_first_no_ocr_v1':
                    candidate_hash = file_hash(attempt / 'ai_convert/edits/body' / name)
                    if candidate_hash:
                        known.add(candidate_hash)
    audit = book / 'ai_convert/worker_audit.jsonl'
    for row in _audit_rows(audit):
        current = (row.get('body_hashes') or {}).get(name)
        if row.get('input_policy') == 'image_first_no_ocr_v1' and current:
            known.add(current)
        elif (row.get('input_policy') == 'image_checked_repair_v1'
              and row.get('parent_input_verified') is True
              and row.get('parent_body_sha256') in known and current):
            known.add(current)
        elif row.get('task') == 'source_checked_edit' and current and row.get('parent_body_sha256') in known:
            from source_checked_edit import valid_receipt, sha as text_sha
            from gate_check import accepted_hashes
            previous = text_sha(row['notes_before_json']) if row.get('notes_before_json') is not None else None
            if valid_receipt(row, previous, accepted_hashes(book)[0], book): known.add(current)
        elif row.get('task') == 'source_checked_note_continuation' and current and row.get('parent_body_sha256') in known:
            from note_continuation import valid_receipt, sha as text_sha
            if valid_receipt(row, text_sha(row['notes_before_json']), book): known.add(current)
        elif row.get('input_policy') == 'deterministic_summary_v1' and current:
            from summary_normalization import valid_receipt
            if valid_receipt(row, known, name):
                known.add(current)
    from issue_annotations import matches_verified_content
    return sha in known or matches_verified_content(book, page, known)


def _fallback_parent(row, page):
    name = f'page_{page:03d}.json'
    current = (row.get('body_hashes') or {}).get(name)
    auth = row.get('fallback_authorization') or {}
    if row.get('input_policy') != 'ocr_fallback_authorized_v1' or not current:
        return False
    if not (auth.get('page') == page or page in (row.get('pages') or [])):
        return False
    return (auth.get('cause') in {'vision_refusal', 'vision_unreadable', 'vision_attempts_exhausted'}
            or str(auth.get('reason', '')).startswith(('vision_refusal', 'vision_unreadable', 'vision_attempts_exhausted'))
            or str(row.get('reason', '')).startswith(('vision_refusal', 'vision_unreadable', 'vision_attempts_exhausted')))


def authorized_fallback_page(book, page):
    book = Path(book)
    name = f'page_{page:03d}.json'
    sha = file_hash(book / 'ai_convert/edits/body' / name)
    audit = book / 'ai_convert/worker_audit.jsonl'
    rows = _audit_rows(audit)
    if not sha or not rows:
        return False
    known = set()
    legacy = False
    from summary_normalization import valid_receipt
    for row in rows:
        current = (row.get('body_hashes') or {}).get(name)
        if _fallback_parent(row, page) and current:
            known.add(current)
        elif (row.get('task') == 'source_checked_edit' and current
              and row.get('parent_body_sha256') in known):
            from source_checked_edit import valid_receipt, sha as text_sha
            from gate_check import accepted_hashes
            previous = text_sha(row['notes_before_json']) if row.get('notes_before_json') is not None else None
            if valid_receipt(row, previous, accepted_hashes(book)[0], book):
                known.add(current)
        elif row.get('input_policy') == 'source_checked_blank_v1' and current:
            from issue_annotations import valid_blank_receipt
            if valid_blank_receipt(row, known, book, name): known.add(current)
        elif row.get('input_policy') == 'deterministic_summary_v1' and current and valid_receipt(row, known, name):
            known.add(current)
        if (row.get('task') in {'ocr_rebuild', 'body'} and page in (row.get('pages') or []) and current == sha):
            legacy = True
    if sha in known or legacy:
        return True
    if not known:
        return False
    from issue_annotations import matches_verified_content
    return matches_verified_content(book, page, known)


def fallback_authorization(budget, page, book=None, provider=None, model=None):
    if book is not None and not any(
        (Path(book) / name).exists() for name in ("raw_pages_mineru.json", "raw_pages_paddle.json")
    ):
        return None
    history = budget.get('history', [])
    previous = history[-2] if len(history) >= 2 else (history[-1] if history else {})
    if budget.get('used') < 2 or previous.get('state') != 'failed':
        return None
    if provider and model:
        tried_same = any(
            c.get('provider') == provider and c.get('model') == model
            for c in (previous.get('calls') or []) + (previous.get('model_failures') or [])
        )
        if not tried_same:
            return None
    reason = str(previous.get('error_message', ''))
    for cause in ('vision_refusal', 'vision_unreadable'):
        if reason.startswith(cause + ':'):
            return {'page': page, 'previous_round': budget.get('used') - 1, 'cause': cause, 'reason': reason[:500]}
    return None


def backfill_page_from_ocr(book, chapter, page, reason, folder):
    """When all model vision attempts have failed, reconstruct body page from PDF/OCR layout
    and perform deterministic cleaning and formatting.
    """
    from datetime import datetime, timezone
    from page_json_schema import normalize_body_page
    from worker_call import write_audit

    book = Path(book)
    paragraphs = []
    heading_title = None

    # 1. Search for source.pdf to perform layout-aware column/block extraction
    pdf_candidates = [
        book / "source.pdf",
        book.parent / "source.pdf",
        book.parent.parent / "source.pdf",
        book.parent.parent.parent / "source.pdf",
        Path(folder).parent.parent.parent / "source.pdf",
        Path(folder).parent.parent / "source.pdf",
        Path(folder).parent.parent.parent / "reference/text-layer/source.pdf"
    ]
    source_pdf = next((p for p in pdf_candidates if p.exists()), None)
    checked_empty_source = False

    if source_pdf:
        try:
            import pymupdf
            with pymupdf.open(str(source_pdf)) as doc:
                p_idx = page - 1
                if 0 <= p_idx < len(doc):
                    checked_empty_source = True
                    pdf_page = doc[p_idx]
                    blocks = pdf_page.get_text("blocks")
                    raw_page_text = "".join(b[4] for b in blocks if isinstance(b[4], str))
                    cid_hits = len(re.findall(r"[\ufffd\uE000-\uF8FF]", raw_page_text))
                    ctrl_hits = len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", raw_page_text))
                    if cid_hits > 3 or (raw_page_text and ctrl_hits > 0.001 * len(raw_page_text)):
                        blocks = []
                    page_h = pdf_page.rect.height
                    page_w = pdf_page.rect.width

                    content_blocks = []
                    for b in blocks:
                        x0, y0, x1, y1, text, bno, btype = b
                        if y1 < 60 or y0 > page_h - 40:
                            continue
                        t = text.strip()
                        if not t:
                            continue
                        if t.startswith(("www.", "http", "Reuters", "See Comment")) or "The printed journal" in t:
                            continue
                        content_blocks.append(b)

                    mid_x = page_w / 2
                    has_two_cols = any(b[0] > mid_x - 50 and b[0] < page_w - 50 for b in content_blocks) and any(b[0] < mid_x - 50 for b in content_blocks)

                    def block_sort_key(b):
                        x0, y0, x1, y1 = b[:4]
                        if y0 < page_h * 0.22 and (x1 - x0 > page_w * 0.5 or y1 < 170):
                            return (0, y0)
                        if has_two_cols:
                            col = 0 if x0 < mid_x - 30 else 1
                            return (col + 1, y0)
                        return (0, y0)

                    sorted_blocks = sorted(content_blocks, key=block_sort_key)
                    for b in sorted_blocks:
                        t = b[4].strip()
                        t = re.sub(r"oﬃ\s*cially", "officially", t)
                        t = re.sub(r"ﬁ\s*rst", "first", t)
                        t = re.sub(r"signiﬁ\s*cance", "significance", t)
                        t = re.sub(r"deﬁ\s*cit", "deficit", t)
                        t = re.sub(r"reﬂ\s*ection", "reflection", t)
                        t = re.sub(r"intensiﬁ\s*ed", "intensified", t)
                        t = re.sub(r"\n\s*", " ", t).strip()
                        if not t:
                            continue
                        if heading_title is None and not paragraphs and b[1] < page_h * 0.22 and len(t) < 150 and not t.endswith((".", ";")):
                            heading_title = t
                            continue
                        if paragraphs and not paragraphs[-1].rstrip().endswith((".", "!", "?", "”", '"', "»", ":")):
                            paragraphs[-1] = paragraphs[-1] + " " + t
                        else:
                            paragraphs.append(t)
                    if not paragraphs and heading_title:
                        paragraphs = [heading_title]
                        heading_title = None
            try:
                pymupdf.TOOLS.store_shrink(100)
            except Exception:
                pass
        except Exception:
            paragraphs = []

    # 2. Fallback to OCR raw pages if PDF layout extraction yielded nothing
    if not paragraphs:
        from ocr_rebuild_page import load_raw_pages, best_ocr_text, clean_ocr_markdown, strip_header_footer, split_paragraphs
        raw_pages = load_raw_pages(str(book))
        if page in raw_pages:
            checked_empty_source = True
        if not raw_pages:
            backup_file = Path(folder) / f"ocr-backup/pages/page_{page:03d}.json"
            if backup_file.exists():
                checked_empty_source = True
                b_data = read_json(backup_file, {})
                sel = b_data.get("selected_text") or ""
                if sel:
                    raw_pages = {page: {"markdown": sel}}
        md, _ = best_ocr_text(raw_pages, page)
        md = clean_ocr_markdown(md)
        md = strip_header_footer(md)
        paragraphs = split_paragraphs(md)

    if not paragraphs:
        if not (checked_empty_source and fallback_cause(reason) in {"vision_unreadable", "vision_refusal"}):
            return None
        body_json = {
            "schema_version": 2,
            "book_page": page,
            "chapter_id": chapter,
            "mode": "ocr_fallback",
            "reason_fallback": f"vision_attempts_exhausted: {reason}",
            "regions": ["blank"],
            "paragraph_summary": {
                "continues_from_prev": False,
                "continues_to_next": False,
                "complete_paragraph_count": 0,
            },
            "paragraphs": [],
            "metadata": {
                "header_removed": "",
                "issues": [f"ocr_fallback_empty_verified: {reason}"],
            },
        }
        normalize_body_page(body_json)
        body_dir = book / "ai_convert/edits/body"
        body_dir.mkdir(parents=True, exist_ok=True)
        body_file = body_dir / f"page_{page:03d}.json"
        atomic_json(body_file, body_json)
        sha = file_hash(body_file)
        write_audit(str(book), {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "task": "body",
            "input_policy": "ocr_fallback_authorized_v1",
            "chapter": chapter,
            "pages": [page],
            "batch_idx": page,
            "provider": "ocr_fallback",
            "model": "deterministic_cleaner",
            "reason": f"vision_attempts_exhausted: {reason}",
            "body_hashes": {f"page_{page:03d}.json": sha},
            "normalization_after_json": body_file.read_text(encoding="utf-8"),
            "fallback_authorization": {
                "page": page,
                "previous_round": 3,
                "cause": fallback_cause(reason),
                "reason": f"vision_attempts_exhausted: {reason}",
            },
            "status": "ok",
        })
        return body_json

    from ocr_rebuild_page import _neighbor_flags, extract_markers_from_text
    paragraphs, note_defs = split_body_and_notes(paragraphs, page)
    cfp, ctn, flag_notes = _neighbor_flags(str(book), page)

    body_paras = []
    pid_idx = 1
    if heading_title:
        body_paras.append({
            "pid": f"p{page:03d}_{pid_idx}",
            "kind": "subheading_h2",
            "text": heading_title,
            "markers": [],
            "continues_from_prev": False,
            "continues_to_next": False,
        })
        pid_idx += 1

    for text in paragraphs:
        markers = extract_markers_from_text(text)
        body_paras.append({
            "pid": f"p{page:03d}_{pid_idx}",
            "kind": "body",
            "text": text,
            "markers": markers,
            "continues_from_prev": False,
            "continues_to_next": False,
        })
        pid_idx += 1

    if body_paras:
        first_body = body_paras[1] if (len(body_paras) > 1 and body_paras[0]["kind"] == "subheading_h2") else body_paras[0]
        first_body["continues_from_prev"] = cfp
        body_paras[-1]["continues_to_next"] = ctn

    body_json = {
        "schema_version": 2,
        "book_page": page,
        "chapter_id": chapter,
        "mode": "ocr_fallback",
        "reason_fallback": f"vision_attempts_exhausted: {reason}",
        "regions": ["header", "body", "fn_separator", "footnote_def", "footer"] if note_defs else ["header", "body", "footer"],
        "paragraph_summary": {
            "continues_from_prev": cfp,
            "continues_to_next": ctn,
            "complete_paragraph_count": max(0, len(body_paras) - int(cfp) - int(ctn)),
        },
        "paragraphs": body_paras,
        "metadata": {
            "header_removed": "",
            "issues": [f"ocr_fallback_exhausted: {reason}"] + flag_notes,
        },
    }
    if note_defs:
        body_json["notes_definitions"] = note_defs

    normalize_body_page(body_json)

    if note_defs:
        from worker_call import append_notes
        append_notes(str(book), chapter, note_defs, source_pages=[page])

    body_dir = book / "ai_convert/edits/body"
    body_dir.mkdir(parents=True, exist_ok=True)
    body_file = body_dir / f"page_{page:03d}.json"
    atomic_json(body_file, body_json)
    sha = file_hash(body_file)

    audit_record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "body",
        "input_policy": "ocr_fallback_authorized_v1",
        "chapter": chapter,
        "pages": [page],
        "batch_idx": page,
        "provider": "ocr_fallback",
        "model": "deterministic_cleaner",
        "reason": f"vision_attempts_exhausted: {reason}",
        "body_hashes": {f"page_{page:03d}.json": sha},
        "normalization_after_json": body_file.read_text(encoding="utf-8"),
        "fallback_authorization": {
            "page": page,
            "previous_round": 3,
            "cause": fallback_cause(reason),
            "reason": f"vision_attempts_exhausted: {reason}"
        },
        "status": "ok"
    }
    if note_defs:
        audit_record["notes_sha256"] = file_hash(book / f"ai_convert/edits/notes/chapter_{chapter}.json")
    write_audit(str(book), audit_record)
    return body_json



def run_worker(book, chapter, task, page, provider, model, timeout, repair, fallback_authorization=None, input_mode="images"):
    errors = chapter_checks(Path(book), chapter) if repair else []
    if task == 'body' and not independent_vision_page(book, page) and not authorized_fallback_page(book, page):
        # Protocol migration is a fresh independent reading. Missing later
        # pages and old OCR-derived candidates are not instructions to repair
        # the page currently shown to the model.
        repair = None
    if (not fallback_authorization and repair and (task != 'body' or independent_vision_page(book, page)) and text_of(payload(book, chapter, task, page)).strip()
            and not needs_full_worker(task, page, errors)):
        from regional_resolution import repair as repair_regions
        return repair_regions(book, chapter, task, page, provider, model, timeout, errors)
    import worker_call as worker
    cfg = dict(worker.get_provider_config(provider, model))
    cfg.update(bounded_attempt=True, bounded_workflow=True,
               request_timeout=timeout, request_deadline=timeout,
               input_mode=input_mode if input_mode in ("images", "pdf") else "images")
    if fallback_authorization:
        cfg['ocr_fallback_authorization'] = fallback_authorization
    if (Path(book) / ".rescue.json").exists():
        cfg["rescue_book"] = str(book)
    analysis = worker.load_book_analysis(str(book))
    if task == "notes":
        continuation_next_page = None
        if repair and errors:
            notes_data = read_json(Path(book) / f"ai_convert/edits/notes/chapter_{chapter}.json", {})
            page_anchors = {
                d.get("anchor")
                for d in (notes_data.get("definitions") or [])
                if isinstance(d, dict) and d.get("source_page") == page and d.get("anchor")
            }
            has_trunc = any(
                ("lacks sentence-final punctuation" in e or "cross-page truncation" in e)
                and any(a in e for a in page_anchors)
                for e in errors
            )
            if has_trunc:
                chs = read_json(Path(book) / "ai_convert/chapters.json", [])
                ch_info = next((c for c in chs if str(c.get("id")) == str(chapter)), None)
                np_ = (ch_info or {}).get("note_pages")
                if (isinstance(np_, (list, tuple)) and len(np_) == 2
                        and int(np_[0]) <= page + 1 <= int(np_[1])
                        and (Path(book) / f"ai_convert/page_images/page_{page + 1:03d}.png").is_file()):
                    continuation_next_page = page + 1
        return worker.process_notes_batch([page], chapter, str(book), "[^N]", cfg,
                                          batch_idx=page, verify_each_batch=True,
                                          continuation_next_page=continuation_next_page)
    ocr = worker.load_raw_pages(str(book))
    if not ocr:
        from bounded_convert import load_sources, baseline
        sources, _ = load_sources(book)
        ocr = {page: baseline(page, sources)[1]}
    try:
        hints = worker.load_prescan(str(book), chapter)
    except (ValueError, KeyError, TypeError):
        # Keep the invalid-prescan finding in chapter checks. Never silently
        # rewrite its evidence, but do not feed stale hints into the Worker.
        hints = {}
    numbering = analysis.get("note_numbering", "per_chapter")
    scheme = "per_page: [^pNNN_k]" if numbering == "per_page" else "per_chapter: [^N]"
    return worker.process_body_batch([page], chapter, str(book), ocr, hints,
        analysis.get("note_location", "chapter_end_notes"), scheme, cfg, batch_idx=page,
        enable_audit=True, repair_note=repair, verify_each_batch=True)


def select_attempt(before, after, chapter, task, page, old_errors, new_errors, initial_notes_sha=None):
    from verify_page_json import verify_body_page, verify_chapter_notes
    old, new = payload(before, chapter, task, page), payload(after, chapter, task, page)
    notes_rel = f"ai_convert/edits/notes/chapter_{chapter}.json"
    notes_unchanged = (
        file_hash(after / notes_rel) == initial_notes_sha
        if initial_notes_sha is not None
        else read_json(before / notes_rel) == read_json(after / notes_rel)
    )
    if old == new and notes_unchanged:
        return False, "no_content_change"
    from native_text_evidence import check_changes
    body_rel = f'ai_convert/edits/body/page_{page:03d}.json'
    native_checks = check_changes(before, page, read_json(before / body_rel, {}), read_json(after / body_rel, {}),
                                 read_json(before / notes_rel, {}), read_json(after / notes_rel, {}))
    atomic_json(after.parent / 'native-checks.json', native_checks)
    if any(c['status'] == 'contradiction' for c in native_checks):
        return False, 'native_text_contradiction'
    if task == "body" and continuity_regressed(old, new):
        return False, "continuity_regression"
    old_text, new_text = text_of(old), text_of(new)
    is_pure_endnotes = task == "body" and ("endnotes" in (new.get("regions") or []) or "endnotes" in (old.get("regions") or []))
    is_blank_page = task == "body" and ("blank" in (new.get("regions") or []) or "blank" in (old.get("regions") or []))
    is_paratext_skip = task == "body" and is_intentionally_empty(new) and "paratext" in (new.get("regions") or [])
    if not new_text.strip() and not is_pure_endnotes and not is_blank_page and not is_paratext_skip:
        return False, "no_usable_structured_content"
    if task == "body":
        valid, _ = verify_body_page(str(after / f"ai_convert/edits/body/page_{page:03d}.json"), chapter, book_dir=str(after))
    else:
        valid, _ = verify_chapter_notes(str(after / f"ai_convert/edits/notes/chapter_{chapter}.json"), chapter)
    if is_paratext_skip and not valid:
        return False, "invalid_paratext_skip"
    if old_text.strip():
        from regional_resolution import blocker_counts, marker_blockers
        regional = read_json(after.parent / "regional/result.json", {})
        local_checks = any(g.get("status") == "selected" for g in regional.get("groups", []))
        ratio = len(new_text) / max(1, len(old_text))
        # A repair that only fills page-bottom definitions already marked in the
        # body is kept. low_coverage from moving footnote text out of the body
        # does not send the page back to the definition-less draft.
        if (task == "body" and valid
                and supplies_missing_bottom_definitions(old, new)
                and not _new_page_blockers(page, old_errors, new_errors)):
            return True, "selected_with_checks"
        if ((not valid and not local_checks) or blocker_counts(new_errors) - blocker_counts(old_errors)
                or marker_blockers(after, chapter) - marker_blockers(before, chapter)):
            return False, "new_structural_or_evidence_failure"
        recovering_low_coverage = (
            task == "body"
            and valid
            and ratio > 1.0
            and _page_has_low_coverage(page, old_errors)
            and not _page_has_low_coverage(page, new_errors)
        )
        if not .85 <= ratio <= 1.35 and not recovering_low_coverage and not is_blank_page and not is_paratext_skip:
            atomic_json(after.parent / "length-warning.json", {"page": page, "ratio": ratio})
    # With no earlier structured text, retain readable partial output as draft;
    # its unresolved schema/check errors still prevent strict assembly.
    return True, "selected_with_checks"


def _anchor_sort_key(anchor):
    m = re.fullmatch(r"\[\^(\d+)\]", str(anchor or ""))
    return (0, int(m.group(1))) if m else (1, str(anchor or ""))


def _merge_notes_concurrently(before, after, chapter, page, new_lines, concurrent_pages=None):
    """Merge sibling-page notes instead of overwriting chapter_NNN.json."""
    notes_rel = f"ai_convert/edits/notes/chapter_{chapter}.json"
    before_path = before / notes_rel
    after_path = after / notes_rel
    if not before_path.is_file() or not after_path.is_file():
        return None
    try:
        before_text = before_path.read_text(encoding="utf-8")
        after_text = after_path.read_text(encoding="utf-8")
        before_data = json.loads(before_text)
        after_data = json.loads(after_text)
    except (OSError, UnicodeError, ValueError):
        return None
    before_defs = before_data.get("definitions")
    after_defs = after_data.get("definitions")
    if not isinstance(before_defs, list) or not isinstance(after_defs, list):
        return None
    after_by_anchor = {
        d.get("anchor"): d for d in after_defs if isinstance(d, dict) and d.get("anchor")
    }
    missing_from_after = [
        d for d in before_defs
        if isinstance(d, dict) and d.get("anchor") and d.get("anchor") not in after_by_anchor
        and d.get("source_page") != page
    ]
    concurrent_updates = {}
    if concurrent_pages:
        for d in before_defs:
            if not isinstance(d, dict):
                continue
            anchor = d.get("anchor")
            sp = d.get("source_page")
            if (not anchor or anchor not in after_by_anchor or sp == page or sp not in concurrent_pages):
                continue
            after_d = after_by_anchor[anchor]
            if d != after_d and after_d.get("continued_on_page") != page:
                concurrent_updates[anchor] = d
    if not missing_from_after and not concurrent_updates:
        return None
    import hashlib
    merged_defs = [
        concurrent_updates.get(d.get("anchor"), d) if isinstance(d, dict) else d
        for d in after_defs
    ]
    for d in missing_from_after:
        merged_defs.append(d)
    merged_defs.sort(key=lambda d: (
        int(d.get("source_page")) if isinstance(d.get("source_page"), int) else 10**9,
        _anchor_sort_key(d.get("anchor")),
    ))
    merged_data = dict(after_data)
    merged_data["definitions"] = merged_defs
    merged_issues = []
    for src in (before_data.get("issues") or [], after_data.get("issues") or []):
        for item in src:
            if isinstance(item, str) and item not in merged_issues:
                merged_issues.append(item)
    if merged_issues or "issues" in before_data or "issues" in after_data:
        merged_data["issues"] = merged_issues
    merged_text = json.dumps(merged_data, ensure_ascii=False, indent=2) + "\n"
    before_sha = hashlib.sha256(before_text.encode("utf-8")).hexdigest()
    after_sha = hashlib.sha256(after_text.encode("utf-8")).hexdigest()
    merged_sha = hashlib.sha256(merged_text.encode("utf-8")).hexdigest()
    merge_row = {
        "task": "merged_notes_attempts",
        "input_policy": "merged_notes_attempts_v1",
        "status": "repaired",
        "chapter": str(chapter),
        "notes_before_json": after_text,
        "notes_after_json": merged_text,
        "notes_sha256": merged_sha,
        "sources": [{"sha256": before_sha}, {"sha256": after_sha}],
    }
    return merged_text, merge_row


def merge_attempt(before, after, chapter, page):
    audit_src = after / "ai_convert/worker_audit.jsonl"
    audit_dst = before / "ai_convert/worker_audit.jsonl"
    new_lines = []
    concurrent_pages = set()
    has_notes_receipt = not audit_src.exists()
    if audit_src.exists():
        existing_dst_lines = audit_dst.read_text(encoding="utf-8").splitlines() if audit_dst.exists() else []
        existing_src_lines = audit_src.read_text(encoding="utf-8").splitlines()
        existing = set(existing_dst_lines)
        src_set = set(existing_src_lines)
        new_lines = [l for l in existing_src_lines if l.strip() and l not in existing]
        for line in existing_dst_lines:
            if not line.strip() or line in src_set:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if str(row.get("chapter") or chapter) == str(chapter):
                for p in row.get("pages") or []:
                    if isinstance(p, int) and p != page:
                        concurrent_pages.add(p)
        last_notes_sha = None
        for line in new_lines:
            try:
                row = json.loads(line)
                if row.get("notes_sha256") and str(row.get("chapter") or chapter) == str(chapter):
                    last_notes_sha = row.get("notes_sha256")
            except ValueError:
                continue
        after_notes_path = after / f"ai_convert/edits/notes/chapter_{chapter}.json"
        if last_notes_sha and after_notes_path.is_file() and file_hash(after_notes_path) == last_notes_sha:
            has_notes_receipt = True
    merged_notes = (
        _merge_notes_concurrently(before, after, chapter, page, new_lines, concurrent_pages=concurrent_pages)
        if has_notes_receipt else None
    )
    rels = [f"edits/body/page_{page:03d}.json", f"edits/prescan/chapter_{chapter}.json"]
    if has_notes_receipt and merged_notes is None:
        rels.insert(1, f"edits/notes/chapter_{chapter}.json")
    for rel in rels:
        source = after / "ai_convert" / rel
        if source.exists():
            target = before / "ai_convert" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    if merged_notes is not None:
        merged_text, merge_row = merged_notes
        target = before / f"ai_convert/edits/notes/chapter_{chapter}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(target, merged_text)
        new_lines = list(new_lines) + [json.dumps(merge_row, ensure_ascii=False)]
    if new_lines:
        audit_dst.parent.mkdir(parents=True, exist_ok=True)
        with open(audit_dst, "a", encoding="utf-8") as f:
            for l in new_lines:
                f.write(l + "\n")


def pending_markdown(book, chapter, jobs, ocr_dir):
    from assemble_chapter import _render_paragraph, _render_footnote_block, _render_endnote_definition
    lines = [f"# 第{chapter}章 · 待核查", "", "本稿保留可用转写；未通过的检查见 report.json。", ""]
    notes = read_json(book / f"ai_convert/edits/notes/chapter_{chapter}.json", {}).get("definitions", [])
    emitted = set()
    for task, page in jobs:
        if task == "notes":
            continue
        lines.extend([f"<!-- PDF page {page} -->", ""])
        data = payload(book, chapter, task, page)
        if text_of(data).strip() or is_intentionally_empty(data):
            for para in data.get("paragraphs", []):
                if not isinstance(para, dict) or not isinstance(para.get("text"), str):
                    continue
                lines.extend([_render_paragraph(para), ""])
                for i, definition in enumerate(notes):
                    if (i not in emitted and definition.get("kind") in {"page_footnote_num", "editor_symbol"}
                            and definition.get("anchor") in para["text"]):
                        try:
                            rendered = _render_footnote_block(definition)
                        except (KeyError, TypeError):
                            rendered = str(definition.get("text", ""))
                        lines.extend([rendered, ""])
                        emitted.add(i)
        else:
            fallback = read_json(ocr_dir / f"pages/page_{page:03d}.json", {})
            lines.extend([f"[第{page}页使用OCR保底，尚无可用结构化转写。]", "",
                          fallback.get("selected_text") or f"[第{page}页暂无可用识别文字。]", ""])
            if not fallback.get("selected_text") and (book / f"ai_convert/page_images/page_{page:03d}.png").exists():
                lines.extend([f"![第{page}页原图](images/page_{page:03d}.png)", ""])
    # Preserve every definition, including orphans and duplicates; never drop
    # an unreferenced footnote merely to make a draft appear consistent.
    remaining = [(i, d) for i, d in enumerate(notes) if i not in emitted]
    if remaining:
        lines.extend(["### NOTES", ""])
        for _, definition in remaining:
            try:
                rendered = (_render_endnote_definition(definition) if definition.get("kind") == "endnote_num"
                            else _render_footnote_block(definition))
            except (KeyError, TypeError):
                rendered = str(definition.get("text") or json.dumps(definition, ensure_ascii=False))
            lines.extend([rendered, ""])
    for task, page in jobs:
        if task == "notes" and not text_of(payload(book, chapter, task, page)).strip():
            fallback = read_json(ocr_dir / f"pages/page_{page:03d}.json", {})
            lines.extend([f"### 第{page}页注释OCR保底", "", fallback.get("selected_text") or "[暂无可用识别文字。]", ""])
            if not fallback.get("selected_text") and (book / f"ai_convert/page_images/page_{page:03d}.png").exists():
                lines.extend([f"![第{page}页原图](images/page_{page:03d}.png)", ""])
    return "\n".join(lines)


def _is_relevant_source_path(rel, chapter, chapter_pages):
    if rel.startswith("ai_convert/edits/notes/chapter_") and not rel.endswith(f"chapter_{chapter}.json"):
        return False
    if rel.startswith("ai_convert/edits/body/page_"):
        try:
            p = int(Path(rel).stem.split("_")[1])
            if chapter_pages and p not in chapter_pages:
                return False
        except Exception:
            pass
    return True


def export_result(book, chapter, jobs, folder, state):
    from assemble_chapter import assemble
    from verify_output import check_file, diagnose_logs
    from mechanical_repairs import apply as apply_mechanical_repairs
    # Receipts for summary arithmetic and verbatim note adoption. No model call
    # and no attempt-budget change. Other body and notes edits stay blocked.
    apply_mechanical_repairs(book, chapter)
    errors = chapter_checks(book, chapter)
    unverified = [page for task, page in jobs if task == 'body'
                  and not independent_vision_page(book, page) and not authorized_fallback_page(book, page)]
    errors += [f'BLOCKED: page {page} lacks a byte-bound independent vision or authorized OCR fallback receipt'
               for page in unverified]
    source = Path(state.get("source", book))
    chapter_pages = {p for _, p in jobs}
    if any(file_hash(source / rel) != sha for rel, sha in state.get("source_hashes", {}).items()
           if _is_relevant_source_path(rel, chapter, chapter_pages)):
        errors.append("BLOCKED: source changed since this run's input snapshot; output retains the prior version")
    output = folder / "output"
    output.mkdir(exist_ok=True)
    assembled = False
    md_findings = []
    if not blocks(errors):
        try:
            assembled, messages = assemble(str(book), chapter)
            if assembled:
                headers = set()
                for task, page in jobs:
                    meta = payload(book, chapter, task, page).get("metadata", {})
                    for field in ("header_removed", "footer_removed"):
                        if isinstance(meta.get(field), str):
                            for s in meta[field].split("|"):
                                part = s.strip()
                                if part and not part.isdigit():
                                    cleaned = re.sub(r'^[(\[\s]+|[)\]\s.]+$', '', part).lower()
                                    if cleaned not in {'continued', 'cont', "cont'd", 'to be continued'}:
                                        headers.add(part)
                for path in (book / "ai_convert/chapters").glob(f"{chapter}-*/*.md"):
                    md_findings += check_file(str(path), removed_headers=headers)
                md_findings += diagnose_logs(str(book / "ai_convert/logs"))
                for category, detail in md_findings:
                    level = "BLOCKED" if category in {"duplicate_chapter_title", "header_residue"} else "WARNING"
                    errors.append(f"{level}: markdown {category}: {detail}")
                assembled = not blocks(errors)
            if assembled:
                for directory in (book / "ai_convert/chapters").glob(f"{chapter}-*"):
                    if directory.is_dir():
                        shutil.copytree(directory, output / directory.name, dirs_exist_ok=True)
            elif not messages or not all(m.startswith("wrote ") for m in messages):
                errors.extend(messages)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            errors.append(f"BLOCKED: assembly failed ({type(exc).__name__})")
    if not assembled:
        for task, page in jobs:
            fallback = read_json(folder / f"ocr-backup/pages/page_{page:03d}.json", {})
            image = book / f"ai_convert/page_images/page_{page:03d}.png"
            if not (text_of(payload(book, chapter, task, page)).strip() or is_intentionally_empty(payload(book, chapter, task, page))) and not fallback.get("selected_text") and image.exists():
                (output / "images").mkdir(exist_ok=True)
                shutil.copy2(image, output / "images" / image.name)
        for directory in output.glob(f"{chapter}-*"):
            if directory.is_dir():
                shutil.rmtree(directory)
        atomic_text(output / f"chapter_{chapter}.pending.md", pending_markdown(book, chapter, jobs, folder / "ocr-backup"))
        notes = read_json(book / f"ai_convert/edits/notes/chapter_{chapter}.json", {}).get("definitions", [])
        fields = ("anchor", "displayed_number", "source_page", "anchor_page", "continued_on_page")
        atomic_json(output / f"chapter_{chapter}.pending.fnm-notes.json", {
            "schema_version": 1, "generator": "fnm-ai-convert", "chapter_id": chapter,
            "notes": [dict({k: d.get(k) for k in fields}, pipeline_kind=d.get("kind")) for d in notes]})
    else:
        (output / f"chapter_{chapter}.pending.md").unlink(missing_ok=True)
        (output / f"chapter_{chapter}.pending.fnm-notes.json").unlink(missing_ok=True)
    # Copy the selected v2 data too; draft delivery never flattens away the
    # body/notes structure or overwrites the source book's accepted artifacts.
    for name in ("body", "notes"):
        source = book / f"ai_convert/edits/{name}"
        if source.exists():
            destination = output / "structured" / name
            destination.mkdir(parents=True, exist_ok=True)
            wanted = {f"page_{p:03d}.json" for _, p in jobs} if name == "body" else {f"chapter_{chapter}.json"}
            for p in source.glob("*.json"):
                if p.name in wanted:
                    shutil.copy2(p, destination / p.name)
    report = {"delivery_status": "produced", "quality_status": "program_checks_passed" if assembled else "pending",
              "input_protocol": {"required": True, "unverified_pages": unverified},
              "chapter": chapter, "errors": list(dict.fromkeys(errors)), "model_round_limit": 2,
              "conditional_model_round_ceiling": 3, "rescue_decision": state.get("rescue_decision"),
              "rescue_last_request": state.get("rescue_last_request"),
              "markdown_findings": md_findings,
              "model_attempts": state["attempts"], "regional_results": [], "selected_input_hashes": {
                  str(p.relative_to(book)): file_hash(p) for p in (book / "ai_convert/edits").rglob("*.json")}}
    report['native_checks'] = []
    for check_path in sorted((folder / 'attempts').glob('*/native-checks.json')):
        checks = read_json(check_path, [])
        report['native_checks'].append({'attempt': check_path.parent.name, 'checks': checks})
    for directory in sorted((folder / "attempts").glob("*/regional")):
        result = read_json(directory / "result.json", {})
        if result:
            report["regional_results"].append(result)
        destination = output / "evidence" / directory.parent.name
        destination.mkdir(parents=True, exist_ok=True)
        for name in ("evidence.json", "result.json", "request.json", "response.txt"):
            if (directory / name).exists():
                shutil.copy2(directory / name, destination / name)
    for plan in (folder / "attempts").glob("*/rescue_plan.json"):
        destination = output / "rescue_plans" / f"{plan.parent.name}.json"
        destination.parent.mkdir(exist_ok=True)
        shutil.copy2(plan, destination)
    for plan in (folder / "attempts").glob("*/book/.rescue.json"):
        destination = output / "rescue_plans" / f"{plan.parent.parent.name}.json"
        if not destination.exists():
            destination.parent.mkdir(exist_ok=True)
            shutil.copy2(plan, destination)
    from regional_resolution import inventory
    from bounded_convert import load_sources
    sources, _ = load_sources(book)
    ledger = [inventory(book, chapter, p, task, sources) for task, p in jobs]
    atomic_json(output / "source_comparison.json", ledger)
    from conditional_rescue import options, public_options
    offers = options(book, chapter, jobs, folder, state, errors, ledger)
    atomic_json(folder / "rescue-inputs.json", offers)
    atomic_json(output / "rescue_options.json", public_options(offers))
    report["source_comparison"] = {"different_regions": sum(r["status"] == "disagreement" for item in ledger for r in item["regions"]),
        "unaligned_regions": sum(r["status"] == "insufficient_evidence" for item in ledger for r in item["regions"]),
        "meaning": "Disagreement and agreement are signals, not proof of correct transcription."}
    atomic_json(output / "report.json", report)
    return report


def refresh_prescan_if_needed(book, chapter, jobs, state, state_path):
    if not any(t == "body" for t, _ in jobs):
        return False
    from marker_evidence import prescan_policy
    notes_hash = file_hash(book / f"ai_convert/edits/notes/chapter_{chapter}.json")
    prescan_path = book / f"ai_convert/edits/prescan/chapter_{chapter}.json"
    prescan_data = read_json(prescan_path, {}) if prescan_path.exists() else {}
    stale_prescan = prescan_path.exists() and prescan_data.get("notes_sha256") != notes_hash
    if (prescan_policy(book) and notes_hash and
            (not state.get("prescan_verified") or not prescan_path.exists()
             or state.get("prescan_notes_hash") != notes_hash or stale_prescan)):
        scanned = subprocess.run([sys.executable, str(Path(__file__).with_name("marker_prescan.py")),
                                  str(book), "--chapter", chapter, "--refresh"], capture_output=True, text=True)
        state["prescan_result"] = scanned.returncode
        state["prescan_verified"] = scanned.returncode == 0
        state["prescan_notes_hash"] = notes_hash
        atomic_json(state_path, state)
        return True
    return False


def _run_pdf_batch_initial_pass(
    book, source, chapter, jobs, requested, all_pages, folder, state, state_path,
    state_lock, provider, model, timeout, concurrency,
):
    """Run batch-first PDF initial transcription for unattempted pages, leaving only failed pages for per-page repair."""
    import worker_call as worker
    if not worker.resolve_source_pdf(book):
        return
    unattempted_body = [
        p for t, p in jobs
        if t == "body" and p in requested
        and state["attempts"][str(p)]["used"] == 0
        and not state["attempts"][str(p)].get("models_exhausted")
    ]
    unattempted_notes = [
        p for t, p in jobs
        if t == "notes" and p in requested
        and state["attempts"][str(p)]["used"] == 0
        and not state["attempts"][str(p)].get("models_exhausted")
    ]
    if not unattempted_body and not unattempted_notes:
        return

    from pdf_batch_planner import plan_pdf_batches
    body_batches = plan_pdf_batches(book, chapter, unattempted_body, task="body") if unattempted_body else []
    notes_batches = plan_pdf_batches(book, chapter, unattempted_notes, task="notes") if unattempted_notes else []
    atomic_json(folder / "pdf_batch_plan.json", {
        "schema_version": 1,
        "chapter": str(chapter),
        "body_batches": body_batches,
        "notes_batches": notes_batches,
    })

    from conditional_rescue import commit_selection
    from mechanical_repairs import apply as apply_mechanical_repairs
    from native_text_evidence import source_version
    from verify_page_json import verify_body_page, verify_chapter_notes

    cfg_base = dict(worker.get_provider_config(provider, model))
    cfg_base.update(
        bounded_attempt=True, bounded_workflow=True,
        request_timeout=timeout, request_deadline=timeout, input_mode="pdf",
    )
    analysis = worker.load_book_analysis(str(book))
    numbering = analysis.get("note_numbering", "per_chapter")
    scheme = "per_page: [^pNNN_k]" if numbering == "per_page" else "per_chapter: [^N]"
    ocr = worker.load_raw_pages(str(book))
    try:
        hints = worker.load_prescan(str(book), chapter)
    except (ValueError, KeyError, TypeError):
        hints = {}

    quota_abort_event = threading.Event()
    quota_state = {"consecutive": 0, "message": ""}

    def run_single_batch(batch_idx, batch):
        if quota_abort_event.is_set():
            return
        task = batch["task"]
        batch_pages = batch["pages"]
        container = folder / f"attempts/pdf_{task}_{batch_pages[0]:03d}_{batch_pages[-1]:03d}"
        if container.exists():
            shutil.rmtree(container, ignore_errors=True)
        candidate = create(book, chapter, batch_pages, container=container)
        initial_notes_sha = file_hash(candidate / f"ai_convert/edits/notes/chapter_{chapter}.json")
        native_version = source_version(book)
        cfg = dict(cfg_base)

        try:
            if task == "body":
                res = worker.process_body_batch(
                    batch_pages, chapter, str(candidate), ocr, hints,
                    analysis.get("note_location", "chapter_end_notes"),
                    scheme, cfg, batch_idx=batch_idx, enable_audit=True,
                    verify_each_batch=False, blank_pages=batch.get("blank_pages"),
                )
            else:
                res = worker.process_notes_batch(
                    batch_pages, chapter, str(candidate), "[^N]", cfg,
                    batch_idx=batch_idx, verify_each_batch=False,
                )
            status = res[1] if isinstance(res, (tuple, list)) and len(res) >= 2 else "error"
            if status not in {"ok", "verify_failed", "review_pending", "marker_review_required"}:
                detail = str(res[2]) if isinstance(res, (tuple, list)) and len(res) > 2 else "pdf_batch_failed"
                raise RuntimeError(detail)
            if source_version(book) != native_version:
                raise ValueError("native_source_changed_during_request")
            if any(file_hash(source / rel) != sha for rel, sha in state["source_hashes"].items()
                   if _is_relevant_source_path(rel, chapter, all_pages)):
                raise ValueError("source_changed_during_request")

            apply_mechanical_repairs(candidate, chapter)
            cand_errors = chapter_checks(candidate, chapter)
            notes_path = candidate / f"ai_convert/edits/notes/chapter_{chapter}.json"
            notes_ok = True if task == "body" else verify_chapter_notes(str(notes_path), chapter)[0]
            rejected_drift_pages = set()
            if task == "body" and len(batch_pages) >= 2:
                from pdf_batch_planner import detect_pdf_batch_page_drift
                drift = detect_pdf_batch_page_drift(
                    batch_pages, candidate, ocr, blank_pages=batch.get("blank_pages"),
                )
                if drift["rejected_pages"]:
                    rejected_drift_pages = set(drift["rejected_pages"])
                    print(
                        f"  [pdf-batch] page drift detected in {batch_pages}: {drift['reasons']}; "
                        f"rejecting {drift['rejected_pages']} for single-page PNG fallback",
                        file=sys.stderr,
                    )

            with state_lock:
                cur_errors = chapter_checks(book, chapter)
                for p in batch_pages:
                    if p in rejected_drift_pages:
                        # Leave rejected shifted/merged pages uncommitted at used=0 so single-page
                        # PNG fallback runs cleanly without stale shifted neighbors.
                        continue
                    budget = state["attempts"][str(p)]
                    budget["used"] += 1
                    budget["worker_invocations"] = budget.get("worker_invocations", 0) + 1
                    selected, reason = select_attempt(
                        book, candidate, chapter, task, p, cur_errors, cand_errors,
                        initial_notes_sha=initial_notes_sha,
                    )
                    if task == "body":
                        bp_path = candidate / f"ai_convert/edits/body/page_{p:03d}.json"
                        page_ok = bp_path.is_file() and verify_body_page(str(bp_path), chapter, book_dir=str(candidate))[0]
                    else:
                        page_ok = notes_ok
                    if selected:
                        commit_selection(book, candidate, chapter, p, folder, merge_attempt)
                        apply_mechanical_repairs(book, chapter)
                    event = {
                        "round": budget["used"],
                        "task": task,
                        "input_mode": "pdf",
                        "split_reason": batch.get("split_reason"),
                        "state": "selected" if selected else "retained_previous",
                        "reason": reason,
                        "worker_status": status,
                        "provider": provider,
                        "model": cfg["model"],
                        "model_role": "primary",
                        "evidence_pages": batch_pages,
                        "outcome": (
                            "corrected" if (selected and page_ok)
                            else ("partially_corrected" if selected else "candidate_rejected")
                        ),
                    }
                    budget["history"].append(event)
                    budget["last_failed"] = False
                    budget["needs_repair"] = not (selected and page_ok)
                quota_state["consecutive"] = 0
                atomic_json(state_path, state)
        except Exception as exc:
            message = re.sub(r"sk-[A-Za-z0-9_-]+", "[credential-redacted]", str(exc))[:1000]
            if _is_quota_error(message):
                with state_lock:
                    quota_state["consecutive"] += 1
                    quota_state["message"] = message
                    if quota_state["consecutive"] >= 3:
                        quota_abort_event.set()
                return
            # Non-quota batch error leaves unattempted pages at used=0 so standard
            # per-page bounded dispatch can handle them without losing budget.
            print(f"  [pdf-batch] fallback to per-page for {task} {batch_pages}: {message[:200]}", file=sys.stderr)

    if body_batches:
        eff = max(1, min(concurrency, len(body_batches)))
        if eff > 1:
            with ThreadPoolExecutor(max_workers=eff) as pool:
                futs = [pool.submit(run_single_batch, i, b) for i, b in enumerate(body_batches)]
                for f in as_completed(futs):
                    f.result()
        else:
            for i, b in enumerate(body_batches):
                run_single_batch(i, b)

    for i, b in enumerate(notes_batches):
        if quota_abort_event.is_set():
            break
        run_single_batch(i, b)

    if quota_abort_event.is_set():
        state["quota_exhausted"] = {"message": quota_state["message"]}
        atomic_json(state_path, state)
        raise RuntimeError(f"供应商额度已用尽，已触发熔断并保留已完成页面与预算：{quota_state['message'][:300]}")


def convert_chapter(source, chapter, output_dir=None, pages=None, provider=None, model=None,
                    timeout=None, checks_only=False, worker_fn=None, rescue_plan=None, concurrency=4,
                    fallbacks=None, input_mode="images"):
    from worker_call import DEFAULT_PROVIDER, PROVIDERS
    provider = provider or DEFAULT_PROVIDER
    if timeout is None:
        timeout = PROVIDERS.get(provider, {}).get("request_deadline", 120)
    if fallbacks:
        vision_chain(provider, model or PROVIDERS.get(provider, {}).get("default_model", ""), fallbacks)
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    source = Path(source).resolve()
    folder = Path(output_dir).resolve() if output_dir else source / f"ai_convert/delivery/chapter_{chapter}"
    folder.mkdir(parents=True, exist_ok=True)
    worker_fn = worker_fn or run_worker
    state_lock = threading.Lock()
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state_path = folder / "state.json"
        state = read_json(state_path)
        if state is None:
            book = create(source, chapter, pages or [], container=folder / "selected")
            state = {"source": str(source), "chapter": chapter, "book": str(book), "attempts": {}, "finished": False}
            state["prescan_notes_hash"] = file_hash(book / f"ai_convert/edits/notes/chapter_{chapter}.json")
            atomic_json(state_path, state)
        elif state["source"] != str(source) or state["chapter"] != chapter:
            raise ValueError("output directory belongs to a different chapter")
        book = Path(state["book"])
        from conditional_rescue import recover_selection, commit_selection, attempt_outcome, require_worker_result, failure_kind, recover_attempt_states
        recover_selection(book, folder)
        recover_attempt_states(folder, state)
        atomic_json(state_path, state)
        chapters = read_json(book / "ai_convert/chapters.json", [])
        info = next(c for c in chapters if str(c.get("id")) == chapter)
        jobs = jobs_for(info, read_json(book / "ai_convert/book_analysis.json", {}))
        all_pages = sorted({p for _, p in jobs})
        if "source_hashes" not in state:
            paths = list(source.glob("raw_pages*.json"))
            paths += [source / f"ai_convert/edits/body/page_{p:03d}.json" for p in all_pages if (source / f"ai_convert/edits/body/page_{p:03d}.json").exists()]
            if (source / f"ai_convert/edits/notes/chapter_{chapter}.json").exists():
                paths.append(source / f"ai_convert/edits/notes/chapter_{chapter}.json")
            paths += [source / f"ai_convert/{name}" for name in ("chapters.json", "book_analysis.json")]
            paths += [source / f"ai_convert/page_images/page_{p:03d}.png" for p in all_pages]
            state["source_hashes"] = {str(p.relative_to(source)): file_hash(p) for p in paths}
            atomic_json(state_path, state)
        save_ocr(book, all_pages, folder / "ocr-backup", ocr_only=True)
        # An immediately available draft is kept even if the process later dies.
        if not (folder / "output").exists():
            export_result(book, chapter, jobs, folder, state)
        retry_finished = bool(state.get("finished") and pages and not checks_only)
        if state.get("finished") and (not pages or checks_only):
            if not checks_only:
                refresh_prescan_if_needed(book, chapter, jobs, state, state_path)
            if rescue_plan and not checks_only:
                from conditional_rescue import run as run_rescue
                run_rescue(book, chapter, jobs, folder, state, rescue_plan, provider, model, timeout, worker_fn)
            return folder / "output", export_result(book, chapter, jobs, folder, state)
        requested = set(pages) if pages else set(all_pages)
        for task, page in jobs:
            key = str(page)
            has_content = bool(text_of(payload(book, chapter, task, page)).strip() or is_intentionally_empty(payload(book, chapter, task, page)))
            state["attempts"].setdefault(key, {"used": 1 if has_content else 0,
                                                "baseline_existing": has_content, "history": []})
        atomic_json(state_path, state)
        active_model = model if model is not None else PROVIDERS.get(provider, {}).get("default_model", "")
        from pdf_batch_planner import is_muse_ember_model
        effective_input_mode = "pdf" if (input_mode == "pdf" and is_muse_ember_model(active_model)) else "images"

        if not checks_only:
            if effective_input_mode == "pdf" and worker_fn is run_worker:
                _run_pdf_batch_initial_pass(
                    book, source, chapter, jobs, requested, all_pages, folder,
                    state, state_path, state_lock, provider, model, timeout, concurrency,
                )
            for _ in range(2):
                if any(file_hash(source / rel) != sha for rel, sha in state["source_hashes"].items()
                       if _is_relevant_source_path(rel, chapter, all_pages)):
                    break
                from mechanical_repairs import apply as apply_mechanical_repairs
                apply_mechanical_repairs(book, chapter)
                errors = chapter_checks(book, chapter)
                blocker_pages = affected_pages(errors, book, chapter, jobs)
                affected = set(blocker_pages)
                from regional_resolution import inventory
                from bounded_convert import load_sources
                sources, _ = load_sources(book)
                ocr_only_sources = {"raw_pages_paddle.json", "raw_pages_mineru.json"}
                ledger = [inventory(book, chapter, p, task, sources) for task, p in jobs]
                for item in ledger:
                    p_no = item["page"]
                    p_budget = state["attempts"].get(str(p_no), {})
                    p_hist = p_budget.get("history") or []
                    r1_pdf_clean = (
                        effective_input_mode == "pdf"
                        and p_budget.get("used") == 1
                        and p_no not in blocker_pages
                        and not p_budget.get("last_failed")
                        and not p_budget.get("needs_repair")
                        and bool(p_hist)
                        and p_hist[-1].get("input_mode") == "pdf"
                        and p_hist[-1].get("outcome") == "corrected"
                    )
                    kept_regions = set()
                    for res_path in folder.glob(f"attempts/page_{p_no:03d}_round_*/regional/result.json"):
                        res = read_json(res_path, {})
                        unresolved = set(res.get("unresolved_regions", []))
                        for d in res.get("decisions", []):
                            if d.get("status") == "keep" and d.get("region_id") not in unresolved:
                                kept_regions.add((d.get("region_id"), d.get("expected_sha256")))
                    for r in item.get("regions", []):
                        if r.get("status") != "disagreement" or (r.get("id"), r.get("expected_sha256")) in kept_regions:
                            continue
                        if r.get("kind") == "definition" and r.get("page") != p_no:
                            continue
                        text = r.get("current", {}).get("text", "")
                        diff_items = [(name, e) for name, e in r.get("ocr", {}).items() if e.get("status") == "differs"]
                        diffs = [e for _, e in diff_items]
                        if r1_pdf_clean and diff_items and all(name in ocr_only_sources for name, _ in diff_items):
                            # On scanned/OCR-only pages already validated in a Round 1 PDF batch,
                            # ignore routine OCR noise (typos/punctuation) and only trigger Round 2
                            # on severe omissions/hallucinations.
                            min_sim = min(float(e.get("similarity", 0)) for e in diffs)
                            if (len(text) >= 120 and min_sim >= 0.72) or (len(text) < 120 and min_sim >= 0.50):
                                continue
                        if diffs and len(text) >= 200:
                            text_digits = re.findall(r"\d+", text)
                            if all(e.get("similarity", 0) >= 0.992 and re.findall(r"\d+", e.get("text", "")) == text_digits for e in diffs):
                                continue
                        affected.add(p_no)
                        break
                affected.update(page for task, page in jobs if task == 'body' and not independent_vision_page(book, page) and not authorized_fallback_page(book, page))
                atomic_json(folder / "output/source_comparison.json", ledger)
                refresh_prescan_if_needed(book, chapter, jobs, state, state_path)

                eligible_jobs = []
                for task, page in jobs:
                    budget = state["attempts"][str(page)]
                    if page not in requested or budget["used"] >= 2 or budget.get("models_exhausted"):
                        continue
                    if retry_finished and page not in affected and not budget.get("last_failed") and not budget.get("needs_repair"):
                        continue
                    if (budget["used"] and budget.get("history")
                            and budget["history"][-1].get("outcome") == "kept"
                            and page not in blocker_pages and not pages):
                        continue
                    if budget["used"] and page not in affected and not pages and not budget.get("last_failed") and not budget.get("needs_repair"):
                        continue
                    eligible_jobs.append((task, page))

                if not eligible_jobs:
                    break

                quota_abort_event = threading.Event()
                quota_state = {'consecutive': 0, 'message': ''}

                def run_job(task, page):
                    if quota_abort_event.is_set():
                        return
                    with state_lock:
                        if quota_abort_event.is_set():
                            return
                        old_errors = list(errors)
                        budget = state["attempts"][str(page)]
                        budget["used"] += 1
                        used_round = budget["used"]
                        event = {"round": used_round, "task": task, "state": "started", "evidence_pages": [page]}
                        budget["history"].append(event)
                        auth = (fallback_authorization(budget, page, book=book, provider=provider, model=model)
                                if task == 'body' else None)
                        if auth:
                            event['fallback_authorization'] = auth
                        atomic_json(state_path, state)

                    repair = None if used_round == 1 else (
                        f"本页是第{used_round}次尝试/修复。对照原图修复下列程序发现的问题。OCR注号仅为候选，"
                        "不得为满足检查而补造注号或定义；原图仍不确定时记录问题并保留可读内容。\n" + "\n".join(e for e in old_errors if not error_pages(e) or page in error_pages(e)))

                    chain = (vision_chain(provider, model, fallbacks) if task == "body"
                             else [{"provider": provider, "model": model, "role": "primary"}])
                    # Configured fallback models are tried before any OCR prompt.
                    allow_ocr_prompt = not any(item["role"] == "fallback" for item in chain)
                    failures = []
                    for index, choice in enumerate(chain):
                        call_started = False
                        call_auth = auth if index == 0 and allow_ocr_prompt else None
                        container = folder / (f"attempts/page_{page:03d}_round_{used_round}" if index == 0
                                              else f"attempts/page_{page:03d}_round_{used_round}_fallback_{index}")
                        try:
                            candidate = create(book, chapter, [page], container=container)
                            initial_notes_sha = file_hash(candidate / f"ai_convert/edits/notes/chapter_{chapter}.json")
                            from native_text_evidence import source_version
                            native_version = source_version(book)

                            with state_lock:
                                budget["worker_invocations"] = budget.get("worker_invocations", 0) + 1
                                event.setdefault("calls", []).append({"provider": choice["provider"], "model": choice["model"], "state": "started"})
                                atomic_json(state_path, state)
                            call_started = True
                            call_input_mode = "images"
                            result = (worker_fn(candidate, chapter, task, page, choice["provider"], choice["model"], timeout, repair,
                                                fallback_authorization=call_auth,
                                                input_mode=call_input_mode) if worker_fn is run_worker else
                                      worker_fn(candidate, chapter, task, page, choice["provider"], choice["model"], timeout, repair))
                            require_worker_result(result)
                            if source_version(book) != native_version:
                                raise ValueError('native_source_changed_during_request')
                            if any(file_hash(source / rel) != sha for rel, sha in state['source_hashes'].items()
                                   if _is_relevant_source_path(rel, chapter, all_pages)):
                                raise ValueError('source_changed_during_request')
                            apply_mechanical_repairs(candidate, chapter)
                            new_errors = chapter_checks(candidate, chapter)
                            selected, reason = select_attempt(
                                book, candidate, chapter, task, page, old_errors, new_errors,
                                initial_notes_sha=initial_notes_sha,
                            )
                            if (task == "body" and index + 1 < len(chain)
                                    and _page_has_low_coverage(page, new_errors)
                                    and (used_round == 1 or not selected)):
                                raise ValueError(f"vision_low_coverage_on_page_{page}")
                            with state_lock:
                                if selected:
                                    selected, reason = select_attempt(
                                        book, candidate, chapter, task, page, old_errors, new_errors,
                                        initial_notes_sha=initial_notes_sha,
                                    )
                                if selected:
                                    commit_selection(book, candidate, chapter, page, folder, merge_attempt)
                                    apply_mechanical_repairs(book, chapter)
                                event["calls"][-1]["state"] = "returned"
                                event.update(state="selected" if selected else "retained_previous", reason=reason,
                                             worker_status=result[1], provider=choice["provider"], model=choice["model"],
                                             model_role=choice["role"])
                                if failures:
                                    event["model_failures"] = failures
                                event['outcome'] = attempt_outcome(candidate, selected, reason, result[1])
                                budget['last_failed'] = False
                                budget['needs_repair'] = event['outcome'] in {'uncertain', 'candidate_rejected', 'partially_corrected'}
                                quota_state['consecutive'] = 0
                                atomic_json(state_path, state)
                            break
                        except Exception as exc:
                            message = __import__('re').sub(r'sk-[A-Za-z0-9_-]+', '[credential-redacted]', str(exc))[:1000]
                            with state_lock:
                                if call_started: event["calls"][-1]["state"] = "failed"
                                atomic_json(state_path, state)
                            failures.append({"provider": choice["provider"], "model": choice["model"],
                                             "role": choice["role"], "error_type": type(exc).__name__,
                                             "error_message": message})
                            if _is_quota_error(message):
                                with state_lock:
                                    # Roll back page attempt budget so quota exhaustion never burns retries or triggers OCR backfill.
                                    budget['used'] = max(0, budget.get('used', 1) - 1)
                                    event.update(state='failed', outcome='failed', failure_kind='quota_exhausted', error_message=message)
                                    budget.update(last_failed=True, models_exhausted=False)
                                    quota_state['consecutive'] += 1
                                    quota_state['message'] = message
                                    if quota_state['consecutive'] >= 3:
                                        quota_abort_event.set()
                                    atomic_json(state_path, state)
                                return
                            if not call_started or 'source_changed' in message:
                                with state_lock:
                                    event.update(state='failed', outcome='failed', failure_kind='local_input', error_message=message)
                                    budget.update(last_failed=True, models_exhausted=True)
                                    atomic_json(state_path, state)
                                break
                    else:
                        last = failures[-1]
                        has_dual_ocr_sources = any(
                            (book / name).exists() for name in ("raw_pages_mineru.json", "raw_pages_paddle.json")
                        )
                        can_authorize_ocr_round = (
                            task == "body"
                            and used_round == 1
                            and allow_ocr_prompt
                            and has_dual_ocr_sources
                            and str(last.get("error_message", "")).startswith(("vision_refusal:", "vision_unreadable:"))
                        )
                        with state_lock:
                            event.update(state='failed', outcome='failed', error_type=last["error_type"],
                                         failure_kind=failure_kind(RuntimeError(last["error_message"])),
                                         error_message=last["error_message"], model_failures=failures,
                                         models_exhausted=not can_authorize_ocr_round)
                            budget["last_failed"] = True
                            budget["models_exhausted"] = not can_authorize_ocr_round
                            atomic_json(state_path, state)

                # Execute body pages before notes pages so notes workers observe the
                # chapter's exact body anchor bounds on shared boundary pages.
                phases = [
                    [(t, p) for t, p in eligible_jobs if t == "body"],
                    [(t, p) for t, p in eligible_jobs if t != "body"],
                ]
                for phase_jobs in phases:
                    if not phase_jobs or quota_abort_event.is_set():
                        continue
                    eff_concurrency = max(1, min(concurrency, len(phase_jobs)))
                    if eff_concurrency > 1:
                        with ThreadPoolExecutor(max_workers=eff_concurrency) as executor:
                            futures = [executor.submit(run_job, task, page) for task, page in phase_jobs]
                            for f in as_completed(futures):
                                f.result()
                    else:
                        for task, page in phase_jobs:
                            run_job(task, page)

                export_result(book, chapter, jobs, folder, state)
                if quota_abort_event.is_set():
                    state['quota_exhausted'] = {'message': quota_state['message']}
                    atomic_json(state_path, state)
                    raise RuntimeError(f"供应商额度已用尽，已触发熔断并保留已完成页面与预算：{quota_state['message'][:300]}")

        # OCR copy runs only when no selected vision page remains and every
        # configured model failed. A later transport or parse failure must not
        # replace an earlier vision selection.
        for task, page in jobs:
            if task != 'body':
                continue
            budget = state["attempts"].get(str(page), {})
            if not should_ocr_backfill(payload(book, chapter, task, page), budget):
                continue
            err_msg = ""
            for h in reversed(budget.get("history", [])):
                msg = str(h.get("error_message") or "")
                if msg.startswith(("vision_unreadable:", "vision_refusal:")):
                    err_msg = msg
                    break
                if msg and not err_msg:
                    err_msg = msg
            reason = err_msg or "all_vision_attempts_failed"
            rebuilt = backfill_page_from_ocr(book, chapter, page, reason, folder)
            if rebuilt:
                budget["last_failed"] = False
                budget["needs_repair"] = False
                budget["fallback_applied"] = "ocr_layout_cleaned"
                atomic_json(state_path, state)
                export_result(book, chapter, jobs, folder, state)

        # All checks may run again, but they never replenish the model budget.
        # A targeted page test must not close the entire chapter and silently
        # prevent unprocessed pages from using their remaining budget.
        state["finished"] = bool(state.get("finished")) or (not checks_only and requested == set(all_pages))
        atomic_json(state_path, state)
        if rescue_plan and not checks_only:
            from conditional_rescue import run as run_rescue
            run_rescue(book, chapter, jobs, folder, state, rescue_plan, provider, model, timeout, worker_fn)
        return folder / "output", export_result(book, chapter, jobs, folder, state)


def main():
    from worker_call import parse_pages
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir")
    parser.add_argument("--chapter", required=True)
    parser.add_argument("--pages")
    parser.add_argument("--output-dir")
    parser.add_argument("--provider", help="API provider; defaults to worker_call.DEFAULT_PROVIDER")
    parser.add_argument("--model")
    parser.add_argument("--fallback", action="append", default=[], metavar="PROVIDER:MODEL",
                        help="Up to two vision models tried, in order, after the primary model fails. OCR copy runs only after all of them fail.")
    parser.add_argument("--timeout", type=int, help="Per-request seconds; default: provider setting or 120")
    parser.add_argument("--checks-only", action="store_true")
    parser.add_argument("--rescue-plan", help="Optional final correction plan with current issue IDs and new source images")
    parser.add_argument("--concurrency", type=int, default=4, help="Page-level concurrency limit; default: 4")
    parser.add_argument("--input-mode", choices=["images", "pdf"], default="images",
                        help="Worker attachment format: images (default PNGs) or pdf (sliced source PDF pages)")
    args = parser.parse_args()
    if args.timeout is not None and args.timeout <= 0:
        parser.error("timeout must be positive")
    try:
        fallbacks = parse_fallback_args(args.fallback)
    except ValueError as exc:
        parser.error(str(exc))
    output, report = convert_chapter(args.book_dir, args.chapter, args.output_dir,
        parse_pages(args.pages) if args.pages else None, args.provider, args.model, args.timeout, args.checks_only,
        rescue_plan=args.rescue_plan, concurrency=args.concurrency, fallbacks=fallbacks,
        input_mode=args.input_mode)
    print(json.dumps({"output": str(output), "quality_status": report["quality_status"],
                      "remaining_findings": len(report["errors"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
