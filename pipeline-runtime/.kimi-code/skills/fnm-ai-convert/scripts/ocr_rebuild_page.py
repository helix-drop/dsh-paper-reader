#!/usr/bin/env python3
"""OCR fallback reconstruction for a single body page.

When vision Worker fails (truncation, missed markers, transition-page misclass),
rebuild a v2 body JSON from the best available OCR source. The reconstructed
page is intended to be spot-checked by a Worker against the original image.

Usage:
    python3 ocr_rebuild_page.py <book_dir> <chapter_id> <page_num> [--reason <reason>]
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Reuse the audit writer so rebuilt pages keep their provenance record
# (gate_check blocks body JSON without a worker_audit.jsonl entry).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker_call import write_audit


def load_raw_pages(book_dir, sources=("raw_pages_mineru.json", "raw_pages.json", "raw_pages_paddle.json")):
    """Return dict {bookPage: page_dict} from the first available source."""
    for src in sources:
        p = Path(book_dir) / src
        if not p.exists():
            continue
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        pages = data.get("pages", data if isinstance(data, list) else [])
        return {int(p.get("bookPage")): p for p in pages if p.get("bookPage") is not None}
    return {}


def best_ocr_text(raw_pages, page_num):
    """Return (markdown, footnotes) for page_num from best OCR source."""
    p = raw_pages.get(page_num)
    if not p:
        return "", ""
    md = p.get("markdown", "") or ""
    fn = p.get("footnotes", "") or ""
    return md, fn


def clean_ocr_markdown(md):
    """Normalize MineRU/Paddle markdown artifacts."""
    sup_digits = {'⁰': '0', '¹': '1', '²': '2', '³': '3', '⁴': '4',
                  '⁵': '5', '⁶': '6', '⁷': '7', '⁸': '8', '⁹': '9'}

    # $^{12}$-style latex superscripts → proper [^12] anchor (multi-digit runs
    # must stay ONE anchor; the old char-by-char mapping produced [1][2]-style
    # brackets that extract_markers_from_text never matched → rebuilt pages
    # silently lost all markers, orphaning their note definitions).
    md = re.sub(r"\$\s*\^\s*\{?\s*(\d+)\s*\}?\s*\$", r"[^\1]", md)
    # Ordinal superscripts ($^{e}$ etc.) are typography, not markers.
    md = re.sub(r"\$\s*\^\s*\{?\s*([eE]r?e?)\s*\}?\s*\$", r"\1", md)
    # Unicode superscript runs → one [^N] anchor per run (¹² = note 12).
    md = re.sub(
        f"[{''.join(sup_digits)}]+",
        lambda m: "[^" + "".join(sup_digits[c] for c in m.group(0)) + "]",
        md,
    )
    # Normalize quotes
    md = md.replace('“', '"').replace('”', '"').replace('‘', "'").replace('’', "'")
    return md


def strip_header_footer(md, header_text=""):
    """Remove header/footer lines from OCR markdown."""
    lines = md.split('\n')
    cleaned = []
    for line in lines:
        s = line.strip()
        # Skip short lines that look like page numbers or chapter headers
        if re.match(r"^\d+\s*\|\s*.*$", s):
            continue
        if re.match(r"^\d+$", s):
            continue
        if header_text and header_text in s:
            continue
        cleaned.append(line)
    return '\n'.join(cleaned)


def extract_markers_from_text(text):
    """Find [^N] anchors already inserted; return list of marker objects."""
    markers = []
    seen = set()
    for m in re.finditer(r"\[\^(\d+)\]", text):
        anchor = m.group(0)
        raw = m.group(1)
        if anchor in seen:
            continue
        seen.add(anchor)
        markers.append({
            "anchor": anchor,
            "kind": "endnote_num",
            "raw_glyph": raw,
        })
    return markers


def split_paragraphs(md):
    """Split OCR markdown into paragraphs on blank lines, then further split
    very long runs into plausible paragraphs using sentence boundaries.
    """
    chunks = [p.strip() for p in md.split('\n\n') if p.strip()]
    paragraphs = []
    for chunk in chunks:
        # If chunk is huge, try to split at sentence boundaries that look like
        # paragraph breaks (sentence ends with ./?/! and next starts uppercase).
        if len(chunk) > 1200:
            parts = re.split(r'(?<=[.!?»…])\s+(?=[A-ZÉÀÈÙÇÔÎË"«])', chunk)
            # Only split if parts are reasonably sized
            if all(len(p) > 200 for p in parts):
                paragraphs.extend(p.strip() for p in parts if p.strip())
                continue
        paragraphs.append(chunk)
    return paragraphs


def extract_footnote_definitions(fn_text, page_num):
    """Extract endnote/editorial definitions from OCR footnotes text."""
    defs = []
    if not fn_text:
        return defs
    # Numbered footnotes: "N. text" or "N text"
    entries = re.split(r"\n\s*(?=\d+\.?\s)", fn_text)
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        m = re.match(r"^(\d+)\.?\s+(.*)$", entry, re.DOTALL)
        if m:
            num = m.group(1)
            text = m.group(2).strip()
            defs.append({
                "anchor": f"[^{num}]",
                "kind": "endnote_num",
                "displayed_number": num,
                "text": text,
                "source_page": page_num,
                "anchor_page": None,
            })
    # Editorial symbols: lines starting with * † ‡ § ¶ ||
    for entry in entries:
        entry = entry.strip()
        m = re.match(r"^([*†‡§¶|]+)\s+(.*)$", entry, re.DOTALL)
        if m:
            sym = m.group(1)
            text = m.group(2).strip()
            # Use per-page anchor for now; resymbol_chapter will canonicalize
            anchor = f"[^{page_num:03d}_{sym}]"
            defs.append({
                "anchor": anchor,
                "kind": "editor_symbol",
                "displayed_number": sym,
                "text": text,
                "source_page": page_num,
                "anchor_page": page_num,
            })
    return defs


def _neighbor_flags(book_dir, page_num):
    """Derive this page's cross-page continuity from its neighbours' JSONs.

    A rebuilt page hardcoding continues_*=False used to break the chapter
    continuity pairing whenever a neighbour continued across (observed live:
    pages 9→10 / 32→33 both BLOCKED). Prev-last.continues_to_next implies our
    first paragraph continues_from_prev; next-first.continues_from_prev
    implies our last paragraph continues_to_next. Missing neighbours (not yet
    transcribed) leave False and are reported so the orchestrator re-checks
    at chapter end.
    """
    body_dir = os.path.join(book_dir, "ai_convert", "edits", "body")
    cfp = ctn = False
    notes = []
    prev_path = os.path.join(body_dir, f"page_{page_num - 1:03d}.json")
    if os.path.isfile(prev_path):
        try:
            with open(prev_path, encoding="utf-8") as f:
                prev = json.load(f)
            paras = prev.get("paragraphs", [])
            cfp = bool(paras and paras[-1].get("continues_to_next"))
        except Exception:
            notes.append(f"neighbor flag derivation: prev page {page_num-1} unreadable")
    else:
        notes.append(f"neighbor flag derivation: prev page {page_num-1} absent")
    next_path = os.path.join(body_dir, f"page_{page_num + 1:03d}.json")
    if os.path.isfile(next_path):
        try:
            with open(next_path, encoding="utf-8") as f:
                nxt = json.load(f)
            paras = nxt.get("paragraphs", [])
            ctn = bool(paras and paras[0].get("continues_from_prev"))
        except Exception:
            notes.append(f"neighbor flag derivation: next page {page_num+1} unreadable")
    else:
        notes.append(f"neighbor flag derivation: next page {page_num+1} absent "
                     f"(re-check continuity at chapter end)")
    return cfp, ctn, notes


def build_body_json(chapter_id, page_num, paragraphs, reason, book_dir=None):
    """Build a v2 body page JSON from OCR paragraphs."""
    cfp = ctn = False
    flag_notes = []
    if book_dir:
        cfp, ctn, flag_notes = _neighbor_flags(book_dir, page_num)

    body_paras = []
    for i, text in enumerate(paragraphs, 1):
        markers = extract_markers_from_text(text)
        # Remove bracket anchors from text? No: leave them; spotcheck will verify.
        body_paras.append({
            "pid": f"p{page_num:03d}_{i}",
            "kind": "body",
            "text": text,
            "markers": markers,
            "continues_from_prev": False,
            "continues_to_next": False,
        })
    if body_paras:
        body_paras[0]["continues_from_prev"] = cfp
        body_paras[-1]["continues_to_next"] = ctn
        if ctn:
            t = body_paras[-1]["text"].rstrip()
            if t.endswith("-"):
                body_paras[-1]["text"] = t.rstrip("-").rstrip()

    return {
        "schema_version": 2,
        "book_page": page_num,
        "chapter_id": chapter_id,
        "mode": "ocr_fallback",
        "reason_fallback": reason,
        "regions": ["header", "body", "footer"],
        "paragraph_summary": {
            "continues_from_prev": cfp,
            "continues_to_next": ctn,
            "complete_paragraph_count": max(0, len(body_paras) - int(cfp) - int(ctn)),
        },
        "paragraphs": body_paras,
        "metadata": {
            "header_removed": "",
            "issues": [f"ocr_rebuild: {reason}"] + flag_notes,
        },
    }


def append_notes(book_dir, chapter_id, definitions):
    """Append new definitions to notes/chapter_NNN.json if not already present."""
    if not definitions:
        return
    notes_path = Path(book_dir) / "ai_convert" / "edits" / "notes" / f"chapter_{chapter_id}.json"
    if notes_path.exists():
        with open(notes_path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"schema_version": 2, "chapter_id": chapter_id, "definitions": []}

    existing = {d.get("anchor") for d in data["definitions"]}
    added = 0
    for d in definitions:
        if d["anchor"] not in existing:
            data["definitions"].append(d)
            existing.add(d["anchor"])
            added += 1

    with open(notes_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return added


def main():
    ap = argparse.ArgumentParser(description="OCR fallback page reconstruction")
    ap.add_argument("book_dir", help="Book directory")
    ap.add_argument("chapter_id", help="Chapter ID")
    ap.add_argument("page_num", type=int, help="PDF page number")
    ap.add_argument("--reason", default="vision failure", help="Reason for fallback")
    args = ap.parse_args()
    if not (Path(args.book_dir) / ".candidate.json").exists():
        import subprocess
        from candidate_workflow import create, adopt
        stage = create(args.book_dir, args.chapter_id, [args.page_num])
        forwarded = sys.argv[1:]
        forwarded[0] = str(stage)
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), *forwarded])
        print(f"OCR candidate requires visual verification before adoption: {stage}")
        sys.exit(result.returncode or 1)

    raw_pages = load_raw_pages(args.book_dir)
    md, fn = best_ocr_text(raw_pages, args.page_num)
    if not md:
        print(f"ERROR: no OCR text for page {args.page_num}", file=sys.stderr)
        sys.exit(1)

    md = clean_ocr_markdown(md)
    md = strip_header_footer(md)
    paragraphs = split_paragraphs(md)
    if not paragraphs:
        print(f"ERROR: no paragraphs after cleaning page {args.page_num}", file=sys.stderr)
        sys.exit(1)

    body_json = build_body_json(args.chapter_id, args.page_num, paragraphs,
                                args.reason, book_dir=args.book_dir)

    # Schema 归一化闸门（pid 前缀、markers 字符串→对象、regions 非法枚举、
    # paragraph_summary 派生——重建链降级产物的机械修复）
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from page_json_schema import normalize_body_page
    for fix in normalize_body_page(body_json):
        print(f"  [normalize] p{args.page_num}: {fix}", flush=True)

    body_dir = Path(args.book_dir) / "ai_convert" / "edits" / "body"
    body_dir.mkdir(parents=True, exist_ok=True)
    body_path = body_dir / f"page_{args.page_num:03d}.json"

    # Preserve original vision output if it exists
    if body_path.exists() and not (body_path.with_suffix(".json.vision")).exists():
        existing = json.load(open(body_path, encoding="utf-8"))
        if existing.get("mode") == "vision":
            with open(body_path.with_suffix(".json.vision"), "w", encoding="utf-8") as f:
                json.dump(existing, f, ensure_ascii=False, indent=2)

    with open(body_path, "w", encoding="utf-8") as f:
        json.dump(body_json, f, ensure_ascii=False, indent=2)

    defs = extract_footnote_definitions(fn, args.page_num)
    added = append_notes(args.book_dir, args.chapter_id, defs)

    write_audit(args.book_dir, {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "ocr_rebuild",
        "chapter": args.chapter_id,
        "pages": [args.page_num],
        "reason": args.reason,
        "body_files": [str(body_path)],
        "notes_added": added or 0,
        "status": "ok",
    })

    print(f"✓ Rebuilt page {args.page_num} from OCR ({len(paragraphs)} paragraphs, {added or 0} note defs)")
    print(f"  wrote {body_path}")


if __name__ == "__main__":
    main()
