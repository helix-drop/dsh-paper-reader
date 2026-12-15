#!/usr/bin/env python3
"""Resymbol editor_symbol anchors for a chapter.

During Phase 3 body transcription, editor_symbol markers use per-page prefixes
(e.g. [^p030_*]) so that repeated symbols across pages do not trigger the
chapter-wide anchor uniqueness check.  At chapter end, this script assigns the
canonical sequence:

    * -> ** -> † -> ‡ -> § -> || -> ¶ -> # -> †† -> ‡‡ -> ††† -> ...

and synchronises both body markers and notes definitions.

Symbols outside the standard set (◆, ◇, ...) are one-off publisher marks: they
keep their printed glyph and per-page anchor, are not resymboled, and their
definitions are never removed as stale.

Usage:
    python3 resymbol_chapter.py <book_dir> <chapter_id>
"""

import argparse
import json
import re
import sys
from pathlib import Path

# Canonical editor-symbol sequence.  If a chapter ever exceeds this list,
# extend with longer repeated glyphs (primes) rather than inventing new shapes.
CANONICAL_SYMBOLS = [
    "*", "**", "†", "‡", "§", "||", "¶", "#",
    "††", "‡‡", "§§", "¶¶", "##",
    "†††", "‡‡‡", "§§§", "¶¶¶", "###",
    "††††", "‡‡‡‡", "§§§§", "¶¶¶¶", "####",
    "†††††", "‡‡‡‡‡", "§§§§§", "¶¶¶¶¶", "#####",
    "††††††", "‡‡‡‡‡‡", "§§§§§§", "¶¶¶¶¶¶", "######",
]

# Standard footnote symbols participating in the canonical sequence above.
# One-off publisher marks outside this set (◆, ◇, ...) keep their own glyph
# and per-page anchor: they are never resymboled, and their definitions are
# never dropped as stale (Napoleon ch004 p209 ◆ — a real page-level editorial
# note — was deleted this way before this guard existed).
STANDARD_SYMBOL_RE = re.compile(r"^[*†‡§¶|#]+$")


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser(
        description="Assign canonical editor_symbol anchors for a chapter."
    )
    parser.add_argument("book_dir")
    parser.add_argument("chapter_id")
    args = parser.parse_args()

    book_dir = Path(args.book_dir)
    chapter_id = args.chapter_id

    chapters_path = book_dir / "ai_convert" / "chapters.json"
    body_dir = book_dir / "ai_convert" / "edits" / "body"
    notes_path = book_dir / "ai_convert" / "edits" / "notes" / f"chapter_{chapter_id}.json"

    if not chapters_path.exists():
        print(f"ERROR: {chapters_path} not found", file=sys.stderr)
        sys.exit(1)

    with open(chapters_path) as f:
        chapters = json.load(f)
    ch = next((c for c in chapters if str(c.get("id")) == chapter_id), None)
    if ch is None:
        print(f"ERROR: chapter {chapter_id} not found in {chapters_path}", file=sys.stderr)
        sys.exit(1)

    start_page = ch["start_page"]
    end_page = ch["end_page"]

    # Load body pages for this chapter
    pages = []
    for p in range(start_page, end_page + 1):
        bp = body_dir / f"page_{p:03d}.json"
        if bp.exists():
            pages.append((p, load_json(bp)))

    if not pages:
        print(f"No body pages found for chapter {chapter_id}")
        return

    from marker_evidence import file_hash
    before_hashes = {f"page_{page:03d}.json": file_hash(body_dir / f"page_{page:03d}.json") for page, _ in pages}
    before_notes_hash = file_hash(notes_path)
    # Collect editor_symbol markers in chapter order
    markers = []
    for page_num, data in pages:
        if data.get("chapter_id") != chapter_id:
            continue
        for pi, para in enumerate(data.get("paragraphs", [])):
            for mi, m in enumerate(para.get("markers", [])):
                if m.get("kind") == "editor_symbol":
                    markers.append({
                        "page": page_num,
                        "pid": para["pid"],
                        "para_idx": pi,
                        "marker_idx": mi,
                        "old_anchor": m["anchor"],
                        "raw_glyph": m.get("raw_glyph", "*"),
                    })

    # Exclude non-standard one-off marks (◆, ◇, ...) from canonical
    # reassignment — they keep their printed glyph and per-page anchor.
    markers = [m for m in markers if STANDARD_SYMBOL_RE.match(m["raw_glyph"])]

    if not markers:
        print(f"No standard editor_symbol markers in chapter {chapter_id}; nothing to resymbol.")
        return

    if len(markers) > len(CANONICAL_SYMBOLS):
        print(
            f"ERROR: chapter {chapter_id} has {len(markers)} editor_symbol markers, "
            f"but canonical list only has {len(CANONICAL_SYMBOLS)}. Extend CANONICAL_SYMBOLS.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Assign canonical anchors by chapter-wide order
    for i, m in enumerate(markers):
        m["new_anchor"] = f"[^{CANONICAL_SYMBOLS[i]}]"
        m["new_displayed"] = CANONICAL_SYMBOLS[i]

    # Update body JSONs: replace old anchors in text and markers
    for page_num, data in pages:
        changed = False
        marker_lookup = {
            (m["pid"], m["marker_idx"]): m
            for m in markers
            if m["page"] == page_num
        }
        for para in data.get("paragraphs", []):
            for mi, m in enumerate(para.get("markers", [])):
                if m.get("kind") != "editor_symbol":
                    continue
                mm = marker_lookup.get((para["pid"], mi))
                if not mm:
                    continue
                old = m["anchor"]
                new = mm["new_anchor"]
                if old != new:
                    # Replace every occurrence of the old anchor in this paragraph
                    para["text"] = para["text"].replace(old, new)
                    m["anchor"] = new
                    changed = True
        if changed:
            save_json(body_dir / f"page_{page_num:03d}.json", data)

    # Update notes JSON
    notes = load_json(notes_path) if notes_path.exists() else {
        "schema_version": 2,
        "chapter_id": chapter_id,
        "definitions": [],
        "issues": [],
    }
    defs = notes.get("definitions", [])

    # Map (old_anchor, source_page) -> (new_anchor, new_displayed)
    mapping = {(m["old_anchor"], m["page"]): (m["new_anchor"], m["new_displayed"]) for m in markers}

    # Update existing editor_symbol definitions
    seen_keys = set()
    for d in defs:
        if d.get("kind") != "editor_symbol":
            continue
        key = (d.get("anchor"), d.get("source_page"))
        if key in mapping:
            new_anchor, new_displayed = mapping[key]
            d["anchor"] = new_anchor
            d["displayed_number"] = new_displayed
            if d.get("anchor_page") is None:
                d["anchor_page"] = d.get("source_page")
            seen_keys.add(key)

    # Add placeholders for any editor_symbol markers without a definition
    missing = 0
    for m in markers:
        key = (m["old_anchor"], m["page"])
        if key in seen_keys:
            continue
        defs.append({
            "anchor": m["new_anchor"],
            "kind": "editor_symbol",
            "displayed_number": m["new_displayed"],
            "text": "[?] Editorial note definition not captured",
            "source_page": m["page"],
            "anchor_page": m["page"],
        })
        seen_keys.add(key)
        missing += 1

    # Collect editor_symbol anchors actually referenced in body after rewrite
    referenced_editor_anchors = set()
    for page_num, data in pages:
        for para in data.get("paragraphs", []):
            for m in para.get("markers", []):
                if m.get("kind") == "editor_symbol":
                    referenced_editor_anchors.add(m["anchor"])

    # Remove stale editor_symbol definitions: within chapter range but no longer
    # referenced by any body marker (e.g., leftovers from earlier transcription runs).
    cleaned_defs = []
    removed_stale = 0
    for d in defs:
        if d.get("kind") != "editor_symbol":
            cleaned_defs.append(d)
            continue
        # Preserve one-off publisher marks (◆, ◇, ...) even when no body marker
        # references them — page-level editorial notes with real content must
        # never be dropped as stale.
        if not STANDARD_SYMBOL_RE.match(d.get("displayed_number", "") or ""):
            cleaned_defs.append(d)
            continue
        sp = d.get("source_page")
        anchor = d.get("anchor")
        if start_page <= sp <= end_page and anchor not in referenced_editor_anchors:
            removed_stale += 1
            continue
        cleaned_defs.append(d)
    defs = cleaned_defs

    # Remove duplicate editor_symbol definitions, keeping the first
    unique_defs = []
    seen = set()
    for d in defs:
        key = (d.get("anchor"), d.get("kind"))
        if key in seen:
            continue
        seen.add(key)
        unique_defs.append(d)
    notes["definitions"] = unique_defs

    # Update issues log
    issues = notes.get("issues", [])
    issues = [i for i in issues if not i.startswith("resymbol:")]
    issues.append(f"resymbol: assigned canonical anchors to {len(markers)} editor_symbol markers")
    if missing:
        issues.append(
            f"resymbol: {missing} editor_symbol definition(s) missing, placeholder(s) added"
        )
    notes["issues"] = issues

    save_json(notes_path, notes)
    changed = {name: file_hash(body_dir / name) for name, sha in before_hashes.items() if file_hash(body_dir / name) != sha}
    notes_hash = file_hash(notes_path)
    if changed or notes_hash != before_notes_hash:
        record = {"task": "resymbol", "status": "repaired", "chapter": chapter_id,
            "input_policy": "deterministic_editor_symbol_v1", "body_hashes": changed,
            "parent_body_hashes": before_hashes, "notes_sha256": notes_hash,
            "parent_notes_sha256": before_notes_hash,
            "mapping": [{"page": m["page"], "old": m["old_anchor"], "new": m["new_anchor"]} for m in markers]}
        with (book_dir / "ai_convert/worker_audit.jsonl").open("a") as audit:
            audit.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(f"✓ Resymbolized chapter {chapter_id}: {len(markers)} editor_symbol marker(s)")
    for m in markers:
        print(
            f"  page {m['page']} {m['pid']} {m['old_anchor']} (glyph={m['raw_glyph']}) "
            f"-> {m['new_anchor']}"
        )
    if missing:
        print(f"  ⚠ {missing} placeholder definition(s) added")


if __name__ == "__main__":
    main()
