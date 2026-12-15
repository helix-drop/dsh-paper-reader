#!/usr/bin/env python3
"""Export FNM Notes sidecars from ai_convert notes JSON into a target tree.

For each chapter notes file under <book>/ai_convert/edits/notes/chapter_NNN.json,
writes a .fnm-notes.json next to the assembled chapter md when present, or into
--out-dir using the chapter folder name from ai_convert/chapters/.

Usage:
  python export_fnm_sidecars.py <book_dir>
  python export_fnm_sidecars.py <book_dir> --out-dir /path/to/vault/book
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path


def build_sidecar(chapter_id: str, notes_data: dict) -> dict:
    notes = []
    for d in notes_data.get("definitions", []):
        notes.append(
            {
                "anchor": d.get("anchor", ""),
                "pipeline_kind": d.get("kind", "endnote_num"),
                "displayed_number": d.get("displayed_number", ""),
                "source_page": d.get("source_page"),
                "anchor_page": d.get("anchor_page"),
                "continued_on_page": d.get("continued_on_page"),
                "reclassified_from": d.get("reclassified_from"),
                "ocr_recovered": bool(d.get("ocr_recovered")),
            }
        )
    return {
        "schema_version": 1,
        "generator": "fnm-ai-convert",
        "chapter_id": chapter_id,
        "notes": notes,
    }


def chapter_folder_map(ai_dir: Path) -> dict[str, str]:
    chapters_root = ai_dir / "chapters"
    mapping: dict[str, str] = {}
    if not chapters_root.is_dir():
        return mapping
    for child in chapters_root.iterdir():
        if not child.is_dir():
            continue
        m = re.match(r"^(\d+|t\d+)-", child.name)
        if m:
            mapping[m.group(1)] = child.name
        # also accept bare chapter_id folder
        if re.match(r"^\d+$", child.name):
            mapping[child.name] = child.name
    return mapping


def main() -> None:
    ap = argparse.ArgumentParser(description="Export FNM Notes sidecars from pipeline notes JSON")
    ap.add_argument("book_dir", help="Book root containing ai_convert/")
    ap.add_argument(
        "--out-dir",
        default=None,
        help="Optional vault/book directory; default writes beside assembled chapter md",
    )
    args = ap.parse_args()

    book_dir = Path(args.book_dir)
    ai_dir = book_dir / "ai_convert"
    notes_dir = ai_dir / "edits" / "notes"
    if not notes_dir.is_dir():
        raise SystemExit(f"missing {notes_dir}")

    folders = chapter_folder_map(ai_dir)
    written = 0
    for notes_path in sorted(notes_dir.glob("chapter_*.json")):
        m = re.match(r"chapter_(.+)\.json$", notes_path.name)
        if not m:
            continue
        chapter_id = m.group(1)
        notes_data = json.loads(notes_path.read_text(encoding="utf-8"))
        sidecar = build_sidecar(chapter_id, notes_data)
        folder = folders.get(chapter_id, chapter_id)
        if args.out_dir:
            out_dir = Path(args.out_dir) / folder
        else:
            out_dir = ai_dir / "chapters" / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{folder}.fnm-notes.json"
        out_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written += 1
        print(f"wrote {out_path}")

    print(f"Done: {written} sidecars")


if __name__ == "__main__":
    main()
