#!/usr/bin/env python3
"""Apply an ordered correction table to all chapter Markdown files.

Borrowed from yanouyuan's corrections.py pattern — supports ordered find/replace
and "protect → replace → restore" for context-dependent fixes.

Usage:
    python apply_corrections.py <chapters_dir> <corrections.json>
"""

import argparse, glob, json, os, sys

SENTINEL = ""


def apply_corrections(text, corrections):
    pairs = corrections.get("pairs", [])
    protect_restore = corrections.get("protect_restore", [])

    for pr in protect_restore:
        protect_phrase = pr.get("protect", "")
        sentinel = pr.get("sentinel", SENTINEL)
        if protect_phrase:
            text = text.replace(protect_phrase, sentinel)

    for pair in pairs:
        old = pair.get("old", "")
        new = pair.get("new", "")
        if old and old != new:
            text = text.replace(old, new)

    for pr in protect_restore:
        protect_phrase = pr.get("protect", "")
        sentinel = pr.get("sentinel", SENTINEL)
        replace_pair = pr.get("replace", {})
        old = replace_pair.get("old", "")
        new = replace_pair.get("new", "")
        if old and old != new:
            text = text.replace(old, new)
        if protect_phrase:
            text = text.replace(sentinel, protect_phrase)

    return text


def main():
    ap = argparse.ArgumentParser(description="Apply correction table to chapters")
    ap.add_argument("chapters_dir", help="Directory with chapter .md files")
    ap.add_argument("corrections", help="Path to corrections.json")
    args = ap.parse_args()

    with open(args.corrections, encoding="utf-8") as f:
        corrections = json.load(f)

    files = sorted(glob.glob(os.path.join(args.chapters_dir, "*.md")))
    if not files:
        sys.exit(f"No .md files found in {args.chapters_dir}")

    total_changes = 0
    for filepath in files:
        with open(filepath, encoding="utf-8") as f:
            original = f.read()

        corrected = apply_corrections(original, corrections)
        if corrected != original:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(corrected)
            total_changes += 1
            print(f"  corrected: {os.path.basename(filepath)}")

    print(f"Done: {total_changes}/{len(files)} files modified")


if __name__ == "__main__":
    main()
