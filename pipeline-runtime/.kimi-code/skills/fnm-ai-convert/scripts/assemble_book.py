#!/usr/bin/env python3
"""Book-level verification + assembly of finalized chapters into a complete book.

Runs AFTER gate 3c / verify --all (finalize_book.sh wires the full sequence).

Book-level checks (this script's own responsibility, beyond chapter verify):
  - every chapters.json entry has a non-empty assembled chapter md
  - chapter slugs are unique
  - page continuity: each chapter starts at prev end_page + 1 (gaps/overlaps
    reported; gaps may be legitimate blank/plate pages → WARNING not BLOCK)
  - unresolved similarity_report / actions files → BLOCKED
  - single file: footnote anchors are chapter-scoped ([^1] repeats per
    chapter), so refs AND defs are rewritten to [^cNNN-…] before concatenation;
    post-rewrite collision check must be clean

Outputs (under ai_convert/book/<BookName>/):
  - 00-<BookName>.md            ordered index (Obsidian MOC) + assembly report
  - NNN-<slug>.md               chapter files copied in order
  - <BookName>-full.md          whole book in one md (always produced):
                                "# 书名" + "## 目录" ([[#章标题]] per chapter,
                                same order as 00 index) + chapters concatenated
                                in chapters.json order, anchors namespaced

Usage:
  python3 assemble_book.py <book_dir> [--title "书名"] [--allow-partial]
"""

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone

ANCHOR_RE = re.compile(r"\[\^([^\]\s]+)\]")
HEADING_RE = re.compile(r"^#{1,3}\s+(.+?)\s*$", re.MULTILINE)


def first_heading(md_text):
    """Chapter title heading (assemble_chapter writes it as the first ## line)."""
    m = HEADING_RE.search(md_text)
    return m.group(1).strip() if m else None


def load_chapters(book_dir):
    path = os.path.join(book_dir, "ai_convert", "chapters.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def find_chapter_md(chapters_dir, chapter_id):
    for pat in (f"{chapter_id}-*", f"{chapter_id}*"):
        import glob
        dirs = sorted(glob.glob(os.path.join(chapters_dir, pat)))
        for d in dirs:
            if not os.path.isdir(d):
                continue
            mds = sorted(glob.glob(os.path.join(d, "*.md")))
            if mds:
                return mds[0]
    return None


def _is_paratext_only_chapter(book_dir, chapter):
    """True when every body page in a chapter is blank/paratext (with at least one paratext)
    and the chapter has no note definitions."""
    start_page = chapter.get("start_page")
    end_page = chapter.get("end_page")
    cid = chapter.get("id")
    if not isinstance(start_page, int) or not isinstance(end_page, int) or not cid:
        return False
    note_range = set()
    np_ = chapter.get("note_pages")
    if isinstance(np_, (list, tuple)) and len(np_) == 2 and all(isinstance(x, int) for x in np_):
        note_range = set(range(np_[0], np_[1] + 1))
    ai_dir = os.path.join(book_dir, "ai_convert")
    notes_path = os.path.join(ai_dir, "edits", "notes", f"chapter_{cid}.json")
    if os.path.isfile(notes_path):
        try:
            with open(notes_path, encoding="utf-8") as f:
                if (json.load(f) or {}).get("definitions"):
                    return False
        except Exception:
            return False
    body_dir = os.path.join(ai_dir, "edits", "body")
    saw_page = False
    saw_paratext = False
    for page_num in range(start_page, end_page + 1):
        p = os.path.join(body_dir, f"page_{page_num:03d}.json")
        if not os.path.isfile(p):
            if page_num in note_range:
                continue
            return False
        try:
            with open(p, encoding="utf-8") as f:
                pd = json.load(f)
        except Exception:
            return False
        saw_page = True
        if pd.get("paragraphs"):
            return False
        if "paratext" in (pd.get("regions") or []):
            saw_paratext = True
    return saw_page and saw_paratext


def book_level_checks(book_dir, chapters, allow_partial):
    """Return (blocked, warnings, chapter_files). chapter_files preserves
    chapters.json order; missing entries are None."""
    blocked, warnings = [], []
    chapters_dir = os.path.join(book_dir, "ai_convert", "chapters")
    chapter_files = []
    slugs = {}

    for c in chapters:
        cid = c.get("id")
        md = find_chapter_md(chapters_dir, cid) if cid else None
        if md is None or os.path.getsize(md) < 50:
            # Narrow exemption: part-divider chapters whose entire content is
            # one or more Markdown headings matching the injected chapter title.
            if md is not None:
                with open(md, encoding="utf-8") as f:
                    md_text = f.read().strip()
                if not md_text and _is_paratext_only_chapter(book_dir, c):
                    warnings.append(
                        f"WARNING: chapter {cid}: 纯出版/宣传副文本章（全部页面按 paratext 省略，整书装配时已跳过）")
                    chapter_files.append(md)
                    continue
                lines = md_text.splitlines()
                if lines and all(HEADING_RE.fullmatch(line) for line in lines):
                    plain = " ".join(HEADING_RE.fullmatch(line).group(1) for line in lines)
                    from assemble_chapter import _norm_loose
                    divider = _norm_loose(plain) == _norm_loose(c.get("title", ""))
                else:
                    divider = False
                if divider:
                    warnings.append(
                        f"WARNING: chapter {cid}: 分节隔页章（装配 md 仅含章题，"
                        "与印刷版式一致）")
                    chapter_files.append(md)
                    continue
            msg = f"chapter {cid}: 装配 md 缺失或为空"
            (warnings if allow_partial else blocked).append(
                ("WARNING: " if allow_partial else "BLOCKED: ") + msg)
            chapter_files.append(None)
            continue
        slug = os.path.basename(md)
        if slug in slugs:
            blocked.append(f"BLOCKED: 章文件名冲突: {slug} (chapters {slugs[slug]} 与 {cid})")
        slugs[slug] = cid
        chapter_files.append(md)

    # Page continuity between consecutive chapters
    prev = None
    for c in chapters:
        if prev is not None:
            gap = c.get("start_page", 0) - prev.get("end_page", 0)
            if gap < 1:
                blocked.append(
                    f"BLOCKED: chapter {prev['id']}→{c['id']} 页范围重叠 "
                    f"({prev.get('end_page')} → {c.get('start_page')})")
            elif gap > 1:
                warnings.append(
                    f"WARNING: chapter {prev['id']}→{c['id']} 之间有 {gap - 1} 页"
                    f"间隙(pdf {prev.get('end_page')+1}..{c.get('start_page')-1})"
                    f"——章间空白/图版页属正常,其他情况需人工确认")
        prev = c

    # Unresolved reports = unfinished chapter work. Hard block for the real
    # book; draft mode (--allow-partial) downgrades to WARNING since a draft
    # preview is explicitly not a deliverable.
    for sub in ("similarity_report", "actions"):
        d = os.path.join(book_dir, "ai_convert", sub)
        if os.path.isdir(d):
            leftover = [f for f in os.listdir(d) if f.endswith(".json")]
            if leftover:
                msg = (f"{sub}/ 存在未处理文件: {', '.join(sorted(leftover)[:5])}"
                       f" — 按 §3.A4 处理清空后再装配全书")
                (warnings if allow_partial else blocked).append(
                    ("WARNING(draft): " if allow_partial else "BLOCKED: ") + msg)

    return blocked, warnings, chapter_files


def namespace_anchors(md_text, chapter_id):
    """Rewrite every [^x] token (refs and defs alike) to [^cNNN-x] so chapters
    can be concatenated without footnote collisions. Purely mechanical — text
    content untouched."""
    out = ANCHOR_RE.sub(lambda m: f"[^c{chapter_id}-{m.group(1)}]", md_text)
    # editor_symbol 定义块（golden 形式 `[footnote-N]\* …`）不含 [^…] token，
    # 上面的命名空间化够不到它——于是全称化后的正文里 [^cNNN-*] 标记没有
    # 对应定义（The regulation of madness ch003 实测）。把块行补写成标准脚注
    # 定义行 `[^cNNN-*]: \* …`，脚注完整性校验与 Obsidian 渲染都依赖它。
    lines = out.split("\n")
    for i, ln in enumerate(lines):
        m = re.match(r"^\[footnote-\d*\]\\(\S+)\s+(.*)$", ln)
        if m and f"[^c{chapter_id}-{m.group(1)}]" in out:
            lines[i] = (f"[^c{chapter_id}-{m.group(1)}]: "
                        f"\\{m.group(1)} {m.group(2)}")
    return "\n".join(lines)


def assemble(book_dir, title, allow_partial):
    chapters = load_chapters(book_dir)
    blocked, warnings, chapter_files = book_level_checks(
        book_dir, chapters, allow_partial)

    for w in warnings:
        print(f"⚠ {w}", file=sys.stderr)
    if blocked:
        print("\n  BOOK ASSEMBLY BLOCKED", file=sys.stderr)
        for b in blocked:
            print(f"  ✗ {b}", file=sys.stderr)
        sys.exit(1)

    book_name = title or os.path.basename(os.path.abspath(book_dir))
    out_dir = os.path.join(book_dir, "ai_convert", "book", book_name)
    os.makedirs(out_dir, exist_ok=True)

    skipped_paratext = set()
    for c, md in zip(chapters, chapter_files):
        if md is not None and _is_paratext_only_chapter(book_dir, c):
            with open(md, encoding="utf-8") as f:
                if not f.read().strip():
                    skipped_paratext.add(c.get("id"))

    # Copy chapters in order + build index
    active_count = sum(1 for c, f in zip(chapters, chapter_files) if f and c.get("id") not in skipped_paratext)
    total_active = len(chapters) - len(skipped_paratext)
    index_lines = [
        f"# {book_name}",
        "",
        f"> 装配时间: {datetime.now(timezone.utc).isoformat()}",
        f"> 章节数: {active_count} / {total_active}"
        + ("（部分装配 --allow-partial）" if allow_partial and None in chapter_files else ""),
        "",
        "## 目录",
        "",
    ]
    copied = []
    for c, md in zip(chapters, chapter_files):
        if c.get("id") in skipped_paratext:
            continue
        if md is None:
            index_lines.append(f"- ~~{c.get('id')}（缺失）~~")
            continue
        base = os.path.basename(md)
        shutil.copyfile(md, os.path.join(out_dir, base))
        copied.append((c, base, md))
        index_lines.append(f"- [[{os.path.splitext(base)[0]}]]"
                           f"（pdf {c.get('start_page')}–{c.get('end_page')}）")

    with open(os.path.join(out_dir, f"00-{book_name}.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(index_lines) + "\n")

    # Whole-book single file (always produced): head = title + 目录, then
    # chapters in chapters.json order separated by ---. TOC mirrors 00 index
    # (one entry per chapters.json row, missing chapters struck through).
    parts, toc, all_anchors, linked = [], [], {}, set()
    for c, md in zip(chapters, chapter_files):
        if c.get("id") in skipped_paratext:
            continue
        if md is None:
            toc.append(f"- ~~{c.get('id')}（缺失）~~")
            continue
        cid = c.get("id")
        with open(md, encoding="utf-8") as f:
            text = namespace_anchors(f.read(), cid)
        # Post-rewrite collision check across chapters
        for a in ANCHOR_RE.findall(text):
            if a in all_anchors and all_anchors[a] != cid:
                print(f"  ✗ BLOCKED: 命名空间化后 anchor 仍冲突: [^{a}] "
                      f"(chapters {all_anchors[a]} / {cid})", file=sys.stderr)
                sys.exit(1)
            all_anchors[a] = cid
        pages = f"（pdf {c.get('start_page')}–{c.get('end_page')}）"
        heading = first_heading(text)
        # [[#…]] resolves to the first matching heading — link only the first
        # occurrence of a duplicated title, list the rest as plain text
        if heading and heading not in linked:
            toc.append(f"- [[#{heading}]]{pages}")
            linked.add(heading)
        else:
            toc.append(f"- {heading or os.path.splitext(os.path.basename(md))[0]}{pages}")
        parts.append(text.strip() + "\n")

    head = "\n".join([f"# {book_name}", "", "## 目录", ""] + toc) + "\n"
    single_path = os.path.join(out_dir, f"{book_name}-full.md")
    with open(single_path, "w", encoding="utf-8") as f:
        f.write("\n\n---\n\n".join([head] + parts) + "\n")

    print(f"✓ book assembled → {out_dir}")
    print(f"  chapters: {len(copied)}/{len(chapters)}  index: 00-{book_name}.md"
          f"  single-file: {os.path.basename(single_path)}"
          f"（目录 {len(toc)} 条 / 章节 {len(chapters)}）")


def main():
    ap = argparse.ArgumentParser(description="Book-level verify + assembly")
    ap.add_argument("book_dir")
    ap.add_argument("--title", default=None, help="书名(默认取目录名)")
    ap.add_argument("--single-file", action="store_true",
                    help="已废弃:单文件现在总是产出(保留兼容,无作用)")
    ap.add_argument("--allow-partial", action="store_true",
                    help="允许缺章的草稿装配(缺章降为 WARNING,索引中标注)")
    args = ap.parse_args()
    assemble(args.book_dir, args.title, args.allow_partial)


if __name__ == "__main__":
    main()
