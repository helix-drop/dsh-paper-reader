#!/usr/bin/env python3
"""Book-type-aware hierarchical PDF batch planner for DSH PaperReader.

Enforces dual limits (page count + estimated JSON output token budget) so PDF
direct-input calls stay well below the ~64K effective output ceiling observed on
free/fast multimodal endpoints (e.g. muse-ember-1.1-free) while preserving
chapter/subsection coherence and handling footnote vs endnote books properly.

Splitting hierarchy for body pages:
  1. Whole chapter if within (target_pages / hard_max_pages) AND est_token_cap.
  2. Greedy bin-packing of valid `toc_subsections` spans up to target_pages &
     est_token_cap without splitting across subsection boundaries.
  3. Balanced equal-ish splitting (`ceil(N / cap)`) when no usable subsections
     exist or a single atomic subsection still exceeds hard_max_pages / token cap,
     snapping split boundaries (+/-2 pages) away from blank/open-continuation pages.

Notes pages (`note_pages` for endnote_only / mixed books):
  - Chunked independently into <= 3-4 pages per batch (high JSON token density).
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any


LATIN_TEXT_DEFAULTS = {
    "target_pages": 25,
    "hard_max_pages": 30,
    "est_token_cap": 30000,
    "notes_batch_pages": 4,
    "scanned_tokens_per_page": 750,
}

NO_NOTES_DEFAULTS = {
    "target_pages": 30,
    "hard_max_pages": 35,
    "est_token_cap": 32000,
    "notes_batch_pages": 4,
    "scanned_tokens_per_page": 700,
}

CJK_VERTICAL_DEFAULTS = {
    "target_pages": 8,
    "hard_max_pages": 10,
    "est_token_cap": 20000,
    "notes_batch_pages": 3,
    "scanned_tokens_per_page": 1100,
}

NOTES_TOKEN_CAP = 24000


def is_muse_ember_model(model_name: str | None = None, provider_cfg: dict[str, Any] | None = None) -> bool:
    """Return True only for Muse Ember models (the only target enabled for PDF batching)."""
    raw = str(model_name or (provider_cfg or {}).get("model") or "").strip().lower()
    if not raw:
        return False
    base = raw.rsplit("/", 1)[-1].split("#", 1)[0].strip()
    return base.startswith("muse-ember") or "muse-ember" in base


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_chapter_entry(book_dir: str | Path, chapter_id: str) -> dict[str, Any] | None:
    chapters = _read_json(Path(book_dir) / "ai_convert" / "chapters.json", [])
    if isinstance(chapters, dict):
        chapters = chapters.get("chapters", [])
    for ch in chapters or []:
        if isinstance(ch, dict) and str(ch.get("id")) == str(chapter_id):
            return ch
    return None


def batch_budget(book_analysis: dict[str, Any] | None) -> dict[str, int]:
    """Return dual page/token budget tuned by book_type, text_flow, and writing_direction."""
    ba = book_analysis or {}
    text_flow = str(ba.get("text_flow") or "").lower()
    writing_direction = str(ba.get("writing_direction") or "horizontal").lower()
    language = str(ba.get("language") or "").lower()
    book_type = str(ba.get("book_type") or "").lower()

    if writing_direction == "vertical" or text_flow in {"cjk", "mixed"} or language in {"zh", "ja", "ko"}:
        return dict(CJK_VERTICAL_DEFAULTS)
    if book_type == "no_notes":
        return dict(NO_NOTES_DEFAULTS)
    return dict(LATIN_TEXT_DEFAULTS)


def should_keep_endnotes_combined(
    body_pages: list[int],
    note_pages: list[int],
    book_analysis: dict[str, Any] | None,
) -> bool:
    """True when an endnote chapter is compact enough for single-pass body+notes PDF."""
    if not body_pages or not note_pages:
        return False
    loc = str((book_analysis or {}).get("note_location") or "")
    if loc not in {"chapter_end_notes", "book_end_notes"}:
        return False
    weighted = len(body_pages) + 3 * len(note_pages)
    return len(note_pages) <= 6 and weighted <= 35


_CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def _text_token_estimate(text: str) -> int:
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return int(cjk * 1.5 + other * 0.31 + 60)


def _load_ocr_char_map(book_dir: Path) -> dict[int, tuple[int, int, str]]:
    """Return {page_num: (char_count, est_tokens, tail_text)} from best local OCR json."""
    out: dict[int, tuple[int, int, str]] = {}
    for fname in ("raw_pages_mineru.json", "raw_pages.json", "raw_pages_paddle.json"):
        p = book_dir / fname
        if not p.is_file():
            continue
        data = _read_json(p)
        if not data:
            continue
        pages = data.get("pages", data if isinstance(data, list) else [])
        for row in pages:
            if not isinstance(row, dict) or row.get("bookPage") is None:
                continue
            pno = int(row["bookPage"])
            md = str(row.get("markdown") or "").strip()
            combined = md
            # Only add separate footnotes when markdown does not already carry them (Paddle)
            if "paddle" in fname:
                fn_parts = []
                for fn_key in ("footnotes", "fnBlocks"):
                    val = row.get(fn_key)
                    if isinstance(val, list):
                        fn_parts.extend(str(x) for x in val)
                    elif isinstance(val, str):
                        fn_parts.append(val)
                if fn_parts:
                    combined = (md + "\n" + "\n".join(fn_parts)).strip()
            total_len = len(combined)
            prev_len = out.get(pno, (0, 0, ""))[0]
            if total_len >= prev_len:
                out[pno] = (total_len, _text_token_estimate(combined) if total_len else 60, md[-120:])
    return out


def _find_pdf_in_dir(book_dir: Path) -> Path | None:
    cur = Path(book_dir)
    for _ in range(5):
        direct = cur / "source.pdf"
        if direct.exists():
            return direct
        for pdf_file in sorted(cur.glob("*.pdf")):
            if pdf_file.exists():
                return pdf_file
        cand = cur / ".candidate.json"
        if not cand.is_file():
            break
        mf_ref = _read_json(cand)
        if not (isinstance(mf_ref, dict) and mf_ref.get("manifest")):
            break
        mf = _read_json(Path(mf_ref["manifest"]))
        if not (isinstance(mf, dict) and mf.get("source")):
            break
        cur = Path(mf["source"])
    return None


def _probe_pdf_pages(book_dir: Path, pages: list[int]) -> tuple[dict[int, tuple[int, int, str]], bool]:
    """Read text-layer lengths, token estimates & tails via PyMuPDF if source PDF exists."""
    src_pdf = _find_pdf_in_dir(book_dir)
    if not src_pdf:
        return {}, False

    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    except ImportError:
        return {}, False

    info: dict[int, tuple[int, int, str]] = {}
    has_text = False
    try:
        with fitz.open(src_pdf) as doc:
            for pno in pages:
                idx = int(pno) - 1
                if 0 <= idx < len(doc):
                    txt = doc[idx].get_text("text").strip()
                    if len(txt) >= 20:
                        has_text = True
                    tok = _text_token_estimate(txt) if txt else 60
                    info[int(pno)] = (len(txt), tok, txt[-120:])
    except Exception:
        return {}, False
    return info, has_text


def _page_stats(
    book_dir: Path,
    pages: list[int],
    book_analysis: dict[str, Any] | None,
    budget: dict[str, int],
) -> dict[int, dict[str, Any]]:
    ocr_map = _load_ocr_char_map(book_dir)
    pdf_map, pdf_has_text = _probe_pdf_pages(book_dir, pages)
    has_ocr = any(v[0] >= 20 for v in ocr_map.values())
    has_text_signal = has_ocr or pdf_has_text

    stats: dict[int, dict[str, Any]] = {}
    for pno in pages:
        ocr_len, ocr_tok, ocr_tail = ocr_map.get(pno, (0, 0, ""))
        pdf_len, pdf_tok, pdf_tail = pdf_map.get(pno, (0, 0, ""))
        # Prefer PDF text layer when present (avoid OCR duplication), fallback to OCR
        if pdf_len >= ocr_len:
            char_len, raw_tok, tail = pdf_len, pdf_tok, pdf_tail
        else:
            char_len, raw_tok, tail = ocr_len, ocr_tok, ocr_tail
        is_blank = bool(has_text_signal and char_len < 20)
        if is_blank:
            est_tok = 60
        elif char_len > 0:
            est_tok = raw_tok
        else:
            est_tok = budget["scanned_tokens_per_page"]

        clean_tail = tail.rstrip()
        looks_clean_end = is_blank or (bool(clean_tail) and clean_tail[-1] in ".!?»…:;。！？）」』")
        stats[pno] = {
            "chars": char_len,
            "is_blank": is_blank,
            "est_tokens": est_tok,
            "clean_end": looks_clean_end,
        }
    return stats


def _build_subsection_spans(
    pages: list[int],
    chapter_entry: dict[str, Any] | None,
) -> list[tuple[list[int], list[str]]]:
    """Partition `pages` along valid toc_subsections page boundaries."""
    if not pages or not chapter_entry:
        return [(pages, [])]
    subs = chapter_entry.get("toc_subsections") or []
    page_set = set(pages)
    valid_starts: list[tuple[int, str]] = []
    for s in subs:
        if not isinstance(s, dict):
            continue
        sp = s.get("page")
        if isinstance(sp, int) and sp in page_set:
            valid_starts.append((sp, str(s.get("title") or "").strip()))
    if not valid_starts:
        return [(pages, [])]

    # Deduplicate same start page while preserving titles in order
    by_start: dict[int, list[str]] = {}
    for sp, title in sorted(valid_starts, key=lambda x: x[0]):
        by_start.setdefault(sp, [])
        if title:
            by_start[sp].append(title)

    cuts = sorted(by_start)
    if cuts[0] != pages[0]:
        cuts = [pages[0]] + cuts

    spans: list[tuple[list[int], list[str]]] = []
    for i, start in enumerate(cuts):
        nxt = cuts[i + 1] if i + 1 < len(cuts) else None
        seg_pages = [p for p in pages if p >= start and (nxt is None or p < nxt)]
        if seg_pages:
            spans.append((seg_pages, by_start.get(start, [])))
    return spans or [(pages, [])]


def _balanced_split_pages(
    pages: list[int],
    stats: dict[int, dict[str, Any]],
    target_pages: int,
    hard_max_pages: int,
    est_token_cap: int,
) -> list[list[int]]:
    """Split a continuous list of pages into balanced chunks <= limits."""
    n = len(pages)
    if n == 0:
        return []
    tot_tok = sum(stats[p]["est_tokens"] for p in pages)
    k = max(
        1,
        math.ceil(n / max(1, target_pages)),
        math.ceil(tot_tok / max(1, est_token_cap)),
    )
    if k == 1 and n <= hard_max_pages and tot_tok <= est_token_cap:
        return [list(pages)]
    k = max(k, math.ceil(n / max(1, hard_max_pages)))

    # Initial near-equal cut indices
    cuts = [0]
    base, rem = divmod(n, k)
    pos = 0
    for idx in range(k):
        pos += base + (1 if idx < rem else 0)
        cuts.append(pos)

    # Snap internal boundaries (+/-2 pages) toward clean-ending or blank pages
    for c_idx in range(1, len(cuts) - 1):
        orig = cuts[c_idx]
        left_bound = cuts[c_idx - 1]
        right_bound = cuts[c_idx + 1]
        best = orig
        best_score = -1
        for delta in (0, -1, 1, -2, 2):
            cand = orig + delta
            left_len = cand - left_bound
            right_len = right_bound - cand
            if left_len < 4 or right_len < 4:
                continue
            if left_len > hard_max_pages or right_len > hard_max_pages:
                continue
            left_tok = sum(stats[p]["est_tokens"] for p in pages[left_bound:cand])
            right_tok = sum(stats[p]["est_tokens"] for p in pages[cand:right_bound])
            if left_tok > est_token_cap or right_tok > est_token_cap:
                continue
            end_page = pages[cand - 1]
            score = (3 if stats[end_page]["clean_end"] else 0) + (2 if stats[end_page]["is_blank"] else 0)
            if delta == 0:
                score += 1
            if score > best_score:
                best_score = score
                best = cand
        cuts[c_idx] = best

    # Final token cap guard: if any resulting chunk still exceeds est_token_cap or hard_max_pages, split by greedy cap
    out: list[list[int]] = []
    for a, b in zip(cuts, cuts[1:]):
        seg = pages[a:b]
        if len(seg) <= hard_max_pages and sum(stats[p]["est_tokens"] for p in seg) <= est_token_cap:
            out.append(seg)
            continue
        cur: list[int] = []
        cur_tok = 0
        for p in seg:
            pt = stats[p]["est_tokens"]
            if cur and (len(cur) >= hard_max_pages or cur_tok + pt > est_token_cap):
                out.append(cur)
                cur = []
                cur_tok = 0
            cur.append(p)
            cur_tok += pt
        if cur:
            out.append(cur)
    return out


def plan_pdf_batches(
    book_dir: str | Path,
    chapter_id: str,
    pages: list[int],
    task: str = "body",
    book_analysis: dict[str, Any] | None = None,
    chapter_entry: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Plan PDF worker batches using book-type + hierarchical chapter/subsection rules."""
    ordered = sorted(dict.fromkeys(int(p) for p in pages))
    if not ordered:
        return []

    bdir = Path(book_dir)
    ba = book_analysis if book_analysis is not None else (_read_json(bdir / "ai_convert" / "book_analysis.json", {}) or {})
    ch = chapter_entry if chapter_entry is not None else load_chapter_entry(bdir, chapter_id)
    budget = batch_budget(ba)
    stats = _page_stats(bdir, ordered, ba, budget)

    note_location = str(ba.get("note_location") or "chapter_end_notes")
    note_numbering = str(ba.get("note_numbering") or "per_chapter")

    def make_batch(batch_pages: list[int], reason: str, titles: list[str] | None = None) -> dict[str, Any]:
        blanks = [p for p in batch_pages if stats[p]["is_blank"]]
        est_tok = sum(stats[p]["est_tokens"] for p in batch_pages)
        return {
            "pages": batch_pages,
            "task": task,
            "split_reason": reason,
            "subsection_titles": list(titles or []),
            "blank_pages": blanks,
            "est_output_tokens": est_tok,
            "note_location": note_location,
            "note_numbering": note_numbering,
        }

    if task == "notes":
        max_np = budget["notes_batch_pages"]
        n = len(ordered)
        k = max(1, math.ceil(n / max_np))
        base, rem = divmod(n, k)
        out = []
        pos = 0
        for idx in range(k):
            sz = base + (1 if idx < rem else 0)
            seg = ordered[pos:pos + sz]
            pos += sz
            # Split further only if notes token estimate exceeds NOTES_TOKEN_CAP
            cur: list[int] = []
            cur_tok = 0
            for p in seg:
                pt = int(stats[p]["est_tokens"] * 2.5)
                if cur and cur_tok + pt > NOTES_TOKEN_CAP:
                    out.append(make_batch(cur, "notes_chunk"))
                    cur = []
                    cur_tok = 0
                cur.append(p)
                cur_tok += pt
            if cur:
                out.append(make_batch(cur, "notes_chunk"))
        return out

    # Body task: Level 1 -> Whole chapter check
    tot_pages = len(ordered)
    tot_tokens = sum(stats[p]["est_tokens"] for p in ordered)
    spans = _build_subsection_spans(ordered, ch)
    has_subsections = len(spans) > 1

    if tot_pages <= budget["target_pages"] and tot_tokens <= budget["est_token_cap"]:
        return [make_batch(ordered, "whole_chapter")]
    if (not has_subsections) and tot_pages <= budget["hard_max_pages"] and tot_tokens <= budget["est_token_cap"]:
        return [make_batch(ordered, "whole_chapter")]

    # Level 2: Subsection greedy bin-packing (when subsections exist)
    if has_subsections:
        batches: list[dict[str, Any]] = []
        cur_pages: list[int] = []
        cur_titles: list[str] = []
        cur_tok = 0
        for seg_pages, seg_titles in spans:
            seg_tok = sum(stats[p]["est_tokens"] for p in seg_pages)
            # Atomic subsection itself exceeds limits -> flush current, balanced-split this subsection
            if len(seg_pages) > budget["hard_max_pages"] or seg_tok > budget["est_token_cap"]:
                if cur_pages:
                    batches.append(make_batch(cur_pages, "subsection_packed", cur_titles))
                    cur_pages, cur_titles, cur_tok = [], [], 0
                sub_chunks = _balanced_split_pages(
                    seg_pages, stats, budget["target_pages"], budget["hard_max_pages"], budget["est_token_cap"]
                )
                for sc in sub_chunks:
                    batches.append(make_batch(sc, "balanced_split", seg_titles))
                continue

            can_merge = (
                cur_pages
                and (len(cur_pages) + len(seg_pages) <= budget["target_pages"])
                and (cur_tok + seg_tok <= budget["est_token_cap"])
            )
            if can_merge:
                cur_pages.extend(seg_pages)
                cur_titles.extend(seg_titles)
                cur_tok += seg_tok
            else:
                if cur_pages:
                    batches.append(make_batch(cur_pages, "subsection_packed", cur_titles))
                cur_pages = list(seg_pages)
                cur_titles = list(seg_titles)
                cur_tok = seg_tok
        if cur_pages:
            reason = "subsection_single" if len(cur_titles) <= 1 and len(spans) > 1 else "subsection_packed"
            batches.append(make_batch(cur_pages, reason, cur_titles))
        return batches

    # Level 3: No usable subsections -> balanced split with clean boundary snapping
    chunks = _balanced_split_pages(
        ordered, stats, budget["target_pages"], budget["hard_max_pages"], budget["est_token_cap"]
    )
    return [make_batch(c, "balanced_split") for c in chunks]


_DRIFT_ANCHOR_RE = re.compile(r"\[\^[^\]\s]+\]")
_DRIFT_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _norm_drift_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _DRIFT_ANCHOR_RE.sub("", text)
    return _DRIFT_STRIP_RE.sub("", cleaned).lower()


def _drift_sim(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # Bound sequence length for fast deterministic scoring on multi-page batches.
    a_s = a[:1600]
    b_s = b[:1600]
    return SequenceMatcher(None, a_s, b_s, autojunk=False).ratio()


def detect_pdf_batch_page_drift(
    batch_pages: list[int],
    candidate_dir: str | Path,
    ocr_map: dict[int, str] | None,
    blank_pages: list[int] | set[int] | None = None,
) -> dict[str, Any]:
    """Detect off-by-one page shifts, page merges, or false blanks inside a multi-page PDF batch.

    Compares each candidate page's transcribed body+footnote text against OCR text for the same
    page and immediate neighbors inside `batch_pages`. When drift is found, returns `rejected_pages`
    starting from the earliest merged/drifted page so `bounded_chapter` can skip committing shifted
    pages and let single-page PNG fallback transcribe them with full budget and unpolluted neighbors.
    """
    result: dict[str, Any] = {
        "drifted_pages": [],
        "reject_from": None,
        "rejected_pages": [],
        "reasons": {},
    }
    if len(batch_pages) < 2 or not ocr_map:
        return result

    cand = Path(candidate_dir)
    blank_set = {int(p) for p in (blank_pages or [])}
    notes_by_page: dict[int, list[str]] = {}
    notes_dir = cand / "ai_convert" / "edits" / "notes"
    if notes_dir.is_dir():
        for nf in notes_dir.glob("chapter_*.json"):
            ndata = _read_json(nf, {})
            for d in (ndata.get("definitions") or []):
                if isinstance(d, dict) and isinstance(d.get("source_page"), int):
                    notes_by_page.setdefault(int(d["source_page"]), []).append(str(d.get("text") or ""))

    pred_norm: dict[int, str] = {}
    ocr_norm: dict[int, str] = {}
    for p in batch_pages:
        bp = cand / f"ai_convert/edits/body/page_{p:03d}.json"
        bdata = _read_json(bp, {}) if bp.is_file() else {}
        body_txt = "\n".join(str(x.get("text") or "") for x in (bdata.get("paragraphs") or []) if isinstance(x, dict))
        note_txt = "\n".join(notes_by_page.get(p, []))
        pred_norm[p] = _norm_drift_text(body_txt + "\n" + note_txt)
        raw = ocr_map.get(p) if isinstance(ocr_map, dict) else ""
        if not raw and isinstance(ocr_map, dict):
            raw = ocr_map.get(str(p), "")
        ocr_norm[p] = _norm_drift_text(str(raw or ""))

    page_set = set(batch_pages)
    reasons: dict[int, str] = {}

    for idx, p in enumerate(batch_pages):
        pt = pred_norm[p]
        ot = ocr_norm[p]
        # 1. False blank / near-empty on a page where OCR clearly has dense text
        if len(pt) < 20 and p not in blank_set and len(ot) >= 150:
            reasons[p] = f"false_blank_vs_ocr(pred={len(pt)},ocr={len(ot)})"
            continue
        # 2. Adjacent off-by-one neighbor alignment shift
        if len(pt) >= 80 and len(ot) >= 80:
            self_sim = _drift_sim(pt, ot)
            for nb in (p - 1, p + 1):
                if nb not in page_set:
                    continue
                n_ot = ocr_norm.get(nb, "")
                if len(n_ot) < 80:
                    continue
                nb_sim = _drift_sim(pt, n_ot)
                if nb_sim >= 0.45 and nb_sim >= self_sim + 0.25:
                    reasons[p] = f"shifted_to_page_{nb}(self={self_sim:.2f},nb={nb_sim:.2f})"
                    break
            if p in reasons:
                continue
        # 3. Two-page merge where page p absorbs next page p+1's text
        nxt = batch_pages[idx + 1] if idx + 1 < len(batch_pages) else None
        if nxt is not None and len(pt) >= 800 and len(ot) >= 100 and len(pt) >= 1.75 * len(ot):
            n_ot = ocr_norm.get(nxt, "")
            if len(n_ot) >= 80:
                tail_slice = pt[max(0, len(pt) - len(n_ot) - 120):]
                tail_sim = _drift_sim(tail_slice, n_ot)
                if tail_sim >= 0.45:
                    reasons[p] = f"merged_with_page_{nxt}(pred={len(pt)},ocr={len(ot)},tail_sim={tail_sim:.2f})"

    if not reasons:
        return result

    drifted = sorted(reasons.keys())
    first_bad = drifted[0]
    first_idx = batch_pages.index(first_bad)
    # If the page immediately before `first_bad` absorbed extra text (merge head), reject it too.
    if first_idx > 0:
        prev_p = batch_pages[first_idx - 1]
        if len(ocr_norm[prev_p]) >= 100 and len(pred_norm[prev_p]) >= 1.5 * len(ocr_norm[prev_p]):
            first_bad = prev_p
            reasons.setdefault(
                prev_p,
                f"merge_head_before_drift(pred={len(pred_norm[prev_p])},ocr={len(ocr_norm[prev_p])})",
            )

    rejected = [p for p in batch_pages if p >= first_bad]
    result["drifted_pages"] = sorted(reasons.keys())
    result["reject_from"] = first_bad
    result["rejected_pages"] = rejected
    result["reasons"] = {str(k): v for k, v in sorted(reasons.items())}
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("book_dir", type=Path)
    ap.add_argument("--chapter", help="Single chapter ID (e.g. 002)")
    ap.add_argument("--all-chapters", action="store_true")
    args = ap.parse_args()

    ba = _read_json(args.book_dir / "ai_convert" / "book_analysis.json", {}) or {}
    chapters = _read_json(args.book_dir / "ai_convert" / "chapters.json", [])
    if isinstance(chapters, dict):
        chapters = chapters.get("chapters", [])
    selected = (
        [c for c in chapters if str(c.get("id")) == str(args.chapter)]
        if args.chapter
        else (chapters if args.all_chapters else chapters[:3])
    )
    report = {"book": args.book_dir.name, "budget": batch_budget(ba), "chapters": []}
    for ch in selected:
        sp, ep = ch.get("start_page"), ch.get("end_page")
        if not (isinstance(sp, int) and isinstance(ep, int)):
            continue
        body_pages = list(range(sp, ep + 1))
        np_ = ch.get("note_pages")
        note_pages = []
        if ba.get("note_location") != "per_page_bottom" and isinstance(np_, list) and len(np_) == 2:
            note_pages = list(range(int(np_[0]), int(np_[1]) + 1))
            mixed = {int(np_[0])} & set(body_pages)
            body_set = set(body_pages) - (set(note_pages) - mixed)
            body_pages = sorted(body_set)
            note_pages = sorted(set(note_pages) - mixed)
        body_batches = plan_pdf_batches(args.book_dir, str(ch["id"]), body_pages, task="body", book_analysis=ba, chapter_entry=ch)
        note_batches = plan_pdf_batches(args.book_dir, str(ch["id"]), note_pages, task="notes", book_analysis=ba, chapter_entry=ch)
        report["chapters"].append({
            "id": ch["id"],
            "body_pages": len(body_pages),
            "note_pages": len(note_pages),
            "combine_endnotes": should_keep_endnotes_combined(body_pages, note_pages, ba),
            "body_batches": [
                {
                    "range": f"{b['pages'][0]}-{b['pages'][-1]} ({len(b['pages'])}p)",
                    "reason": b["split_reason"],
                    "est_tok": b["est_output_tokens"],
                    "blanks": b["blank_pages"],
                }
                for b in body_batches
            ],
            "note_batches": [
                {"range": f"{b['pages'][0]}-{b['pages'][-1]} ({len(b['pages'])}p)"}
                for b in note_batches
            ],
        })
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
