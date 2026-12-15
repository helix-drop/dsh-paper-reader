#!/usr/bin/env python3
"""Assemble chapter Markdown files into an Obsidian-compatible ZIP.

Each chapter gets its own folder to avoid footnote number collisions:
  001-Introduction/001-Introduction.md
  001-Introduction/001-Introduction.fnm-notes.json

Usage:
    python assemble_obsidian_zip.py <chapters_dir> --out <BookName>.obsidian.zip [--title BookName]
"""

import argparse, glob, os, re, zipfile


def build_index(chapters, title):
    lines = [f"# {title}", "", "## 目录", ""]
    for stem, chapter_title in chapters:
        lines.append(f"- [[{stem}/{stem}|{chapter_title}]]")
    return "\n".join(lines) + "\n"


def extract_title(filepath):
    with open(filepath, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("## "):
                return line[3:].strip()
            if line.startswith("# "):
                return line[2:].strip()
    return os.path.splitext(os.path.basename(filepath))[0]


def iter_chapter_mds(chapters_dir):
    """Yield (md_path, stem) for chapter markdown files."""
    # Nested layout: chapters_dir/001-foo/001-foo.md
    nested = sorted(glob.glob(os.path.join(chapters_dir, "*", "*.md")))
    for filepath in nested:
        filename = os.path.basename(filepath)
        if filename == "index.md":
            continue
        stem = os.path.splitext(filename)[0]
        parent = os.path.basename(os.path.dirname(filepath))
        if parent == stem:
            yield filepath, stem
            continue
    # Flat layout: chapters_dir/*.md
    for filepath in sorted(glob.glob(os.path.join(chapters_dir, "*.md"))):
        filename = os.path.basename(filepath)
        if filename == "index.md":
            continue
        stem = os.path.splitext(filename)[0]
        yield filepath, stem


def main():
    ap = argparse.ArgumentParser(description="Assemble Obsidian ZIP from chapter MDs")
    ap.add_argument("chapters_dir", help="Directory with chapter .md files (flat or nested)")
    ap.add_argument("--out", required=True, help="Output ZIP path")
    ap.add_argument("--title", default=None, help="Book title for index (default: from dirname)")
    args = ap.parse_args()

    chapters_files = list(iter_chapter_mds(args.chapters_dir))
    # de-dupe by stem (prefer nested)
    by_stem = {}
    for filepath, stem in chapters_files:
        by_stem.setdefault(stem, filepath)
    files = sorted(by_stem.items(), key=lambda x: x[0])
    if not files:
        print(f"No .md files found in {args.chapters_dir}")
        return

    title = args.title or os.path.basename(os.path.dirname(args.chapters_dir)) or "Book"

    chapters = []
    for stem, filepath in files:
        chapter_title = extract_title(filepath)
        chapters.append((stem, chapter_title))

    index_content = build_index(chapters, title)

    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.md", index_content)
        for stem, filepath in files:
            filename = os.path.basename(filepath)
            with open(filepath, encoding="utf-8") as f:
                content = f.read()
            zf.writestr(f"{stem}/{filename}", content)
            sidecar = os.path.join(os.path.dirname(filepath), f"{stem}.fnm-notes.json")
            if os.path.isfile(sidecar):
                with open(sidecar, encoding="utf-8") as f:
                    zf.writestr(f"{stem}/{stem}.fnm-notes.json", f.read())

    print(f"Done → {args.out} ({len(chapters)} chapters, per-folder layout)")


if __name__ == "__main__":
    main()
