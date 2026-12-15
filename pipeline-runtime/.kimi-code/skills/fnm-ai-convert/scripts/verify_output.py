#!/usr/bin/env python3
"""Scan generated chapter Markdown files for error markers.

Inspired by yanouyuan/scanned-pdf-to-docx check.py — drive every count to zero.

Usage:
    python verify_output.py <chapters_dir> [--out report.txt] [--logs <logs_dir>]

With --logs: also runs a READ-ONLY cross-page diagnostic over NNN_page_log.json
files — detects continuity_state gaps/contradictions, footnote marker jumps,
and endnote numbering breaks. Diagnostic only; never modifies markdown.
"""

import argparse, glob, json, os, re, sys
import unicodedata


# Refs = every [^N] anchor except line-start definitions ([^N]: ...).
# A lookahead `(?!:)` alone misfires on anchors legitimately followed by a
# colon inside body text (e.g. flattened table rows "…affray][^7]: No clause"),
# reporting them as orphan_def + ref_gap false positives.
ALL_ANCHOR = re.compile(r"\[\^(\d+)\]")
DEF_PATTERN = re.compile(r"^\[\^(\d+)\]:\s*(.*)", re.MULTILINE)
BARE_NUMBER = re.compile(r"[.。,，;；:：!！?？)）»\"](\d{1,3})(?=[\s,，.。;；\)]|$)")
# Empty quotes = an opening quote closed with no content inside.
# Straight-quote enumeration ("preconscious," "dynamic") must NOT match:
# the trailing (?![A-Za-z0-9]) excludes a closing quote immediately
# followed by another quoted term. Also exclude markdown emphasis (`*`)
# and CJK chars — "*kuang* illness," "*kuang*" and 「…」枚举同样不是空引号.
# Curly pairs only count in opening→closing
# order, so ” “ enumeration gaps never match.
EMPTY_QUOTES = re.compile(r'[“”]\s*[”]|"\s*"(?![A-Za-z0-9*一-鿿])')
EMPTY_BRACKETS = re.compile(r"[\[【《]\s*[\]】》]")
# v2 additions: detect untranscribed Unicode superscripts and malformed
# [footnote] blocks in the final assembled markdown
BARE_SUPERSCRIPT = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]")
FOOTNOTE_BLOCK = re.compile(r"^\[footnote\]\s+\\(\S+)\s+(.+)$", re.MULTILINE)
BAD_FOOTNOTE_BLOCK = re.compile(r"^\[footnote\](?!\s+\\)", re.MULTILINE)
# Hallucinated footnote placeholder patterns: model saw marker but not definition content
# → emits a description of what it saw instead of actual footnote body
HALLUCINATED_DEF_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"^The footnote marker is (?:a )?superscript",
        r"^superscript footnote marker",
        r"^The (?:this )?footnote marker (?:appears as a|\(?\d+\)? is)",
        r"^The (?:following )?footnote marker (?:\S+ )?is in the original text",
        r"^This is a footnote marker",
        r"^Footnote marker \d+ (?:is|in the) original",
        r"^This (?:note )?marker appears as",
        r"^The (?:footnote|marker) (?:is|was|appears)",
    ]
]
# Real footnotes have page refs (p. N), author names, book titles, citations.
# Placeholders are uniformly short metadata descriptions. A definition with < 25 chars
# and no content keywords is suspicious.
MIN_REAL_DEF_LENGTH = 25
REAL_DEF_KEYWORDS = [" p. ", " pp. ", " ibid.", " op. ", " cit.",
                     " see ", " cf. ", " see ", " loc. ", " trans.",
                     " par ", " trad.", " éd.", " vol. ", " tome ",
                     " (", ").", " (p.", " 19", " 20", ": p."]


def check_file(filepath, removed_headers=None):
    with open(filepath, encoding="utf-8") as f:
        text = f.read()

    lines = text.splitlines()

    defs = {m.group(1): m.group(2) for m in DEF_PATTERN.finditer(text)}
    def_positions = {m.start() for m in DEF_PATTERN.finditer(text)}
    refs = [m.group(1) for m in ALL_ANCHOR.finditer(text)
            if m.start() not in def_positions]

    issues = []

    # Chapter-top title duplication (census-calibrated, zero false positives):
    # the title-page heading material must appear only once in the opening
    # lines — assembler title injection fires when the chapters.json title
    # fails to match the body's first heading.
    top_heads = [re.sub(r"^#+\s*", "", l).strip()
                 for l in lines[:12] if l.strip().startswith("#")]
    norm_heads = [
        re.sub(r"\s+", "", unicodedata.normalize("NFKC",
            re.sub(r"^(第?\d+章?|[0-9]+[.、．]?|第[一二三四五六七八九十百]+章)[.、．]?\s*", "", h)
        )).lower()
        for h in top_heads
    ]
    seen, dup_heads = set(), set()
    for h in norm_heads:
        if h in seen:
            dup_heads.add(h)
        seen.add(h)
    if dup_heads:
        issues.append(("duplicate_chapter_title",
                       f"chapter title repeated in opening lines: {top_heads[:4]}"))

    # Removed-header residue (evidence = metadata.header_removed/footer_removed
    # collected from the book's body JSONs by main()): a string the worker
    # recorded as removed header must not reappear as a body line. Title-zone
    # (first 12 lines) is exempt — running heads equal to the chapter title
    # legitimately appear there.
    if removed_headers:
        doc_title_norm = re.sub(
            r"[^a-z0-9\u4e00-\u9fff]+", "",
            re.sub(r"^#+\s*", "", next((l.strip() for l in lines[:5] if l.strip().startswith("#")), "")).lower(),
        )
        for ln, line in enumerate(lines[12:], 13):
            s = line.strip()
            if s and s in removed_headers:
                cleaned = re.sub(r'^[(\[\s]+|[)\]\s.]+$', '', s).lower()
                if cleaned in {'continued', 'cont', "cont'd", 'to be continued'}:
                    continue
                if ln <= 40:
                    nearby_headings = [
                        re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", re.sub(r"^#+\s*", "", lines[k].strip()).lower())
                        for k in range(max(0, ln - 4), min(len(lines), ln + 3))
                        if lines[k].strip().startswith("#")
                    ]
                    has_cover_author = any(
                        re.match(rf"^authors?\s*(?:\(s\))?\s*:\s*{re.escape(s)}\b", prev.strip(), re.I)
                        for prev in lines[:ln - 1]
                    )
                    if has_cover_author or (doc_title_norm and doc_title_norm in nearby_headings):
                        continue
                issues.append(("header_residue",
                               f"line {ln}: removed header reappears as body line: {s[:60]!r}"))

    ref_set = set(refs)
    def_set = set(defs.keys())

    for r in sorted(ref_set - def_set, key=lambda x: int(x)):
        issues.append(("orphan_ref", f"[^{r}] in body but no [^{r}]: definition"))

    for d in sorted(def_set - ref_set, key=lambda x: int(x)):
        issues.append(("orphan_def", f"[^{d}]: defined but never referenced in body"))

    from collections import Counter
    ref_counts = Counter(refs)
    waived_dups = set()
    if any(c > 1 for c in ref_counts.values()):
        try:
            md_path = os.path.abspath(filepath)
            ch_match = re.match(r"^(\d{3,6})\b", os.path.basename(os.path.dirname(md_path))) or re.match(
                r"^(\d{3,6})\b", os.path.basename(md_path)
            )
            ai_dir = None
            cur_dir = os.path.dirname(md_path)
            for _ in range(5):
                if os.path.basename(cur_dir) == "ai_convert":
                    ai_dir = cur_dir
                    break
                parent = os.path.dirname(cur_dir)
                if parent == cur_dir:
                    break
                cur_dir = parent
            if ch_match and ai_dir:
                cid = ch_match.group(1)
                notes_file = os.path.join(ai_dir, "edits", "notes", f"chapter_{cid}.json")
                if os.path.isfile(notes_file):
                    with open(notes_file, encoding="utf-8") as nf:
                        ndata = json.load(nf)
                    cand = set()
                    for it in ndata.get("issues", []) or []:
                        if isinstance(it, str) and it.startswith("duplicate_anchor_waived:"):
                            cand.update(m.group(1) for m in re.finditer(r"\[\^([^\]]+)\]", it))
                    if cand:
                        from marker_evidence import review_chapter
                        mr = review_chapter(os.path.dirname(ai_dir), cid, persist=False)
                        if mr.get("status") == "clear" and not mr.get("conflicts"):
                            confirmed = set(mr.get("visually_confirmed_pages") or [])
                            for r_cand in cand:
                                occ_pages = {
                                    o.get("page") for o in mr.get("occurrences", [])
                                    if o.get("anchor") == f"[^{r_cand}]"
                                }
                                if occ_pages and occ_pages <= confirmed:
                                    waived_dups.add(r_cand)
        except Exception:
            waived_dups = set()
    for r, count in ref_counts.items():
        if count > 1 and r not in waived_dups:
            issues.append(("duplicate_ref", f"[^{r}] appears {count} times in body"))

    for marker, content in defs.items():
        if not content.strip():
            issues.append(("empty_def", f"[^{marker}]: has no content"))

    if ref_set:
        nums = sorted(int(x) for x in ref_set)
        for i in range(len(nums) - 1):
            gap = nums[i + 1] - nums[i]
            if gap > 1:
                missing = [str(nums[i] + j) for j in range(1, gap)]
                issues.append(("ref_gap", f"gap after [^{nums[i]}]: missing {', '.join(missing)}"))

    body_end = text.find("\n[^")
    body_text = text[:body_end] if body_end > 0 else text
    for m in BARE_NUMBER.finditer(body_text):
        num = m.group(1)
        if num in def_set and num not in ref_set:
            ctx_start = max(0, m.start() - 15)
            ctx_end = min(len(body_text), m.end() + 15)
            context = body_text[ctx_start:ctx_end].replace("\n", " ")
            issues.append(("suspect_bare", f"bare '{num}' near ...{context}... — possible missed anchor"))

    for m in EMPTY_QUOTES.finditer(text):
        issues.append(("empty_quotes", f"empty quotes at position {m.start()}"))

    for m in EMPTY_BRACKETS.finditer(text):
        issues.append(("empty_brackets", f"empty brackets at position {m.start()}"))

    # v2 additions
    # 1. Hallucinated footnote detection: model saw marker but not content
    for marker, content in defs.items():
        stripped = content.strip()
        # Pattern 1: direct description of what the marker looks like
        for pat in HALLUCINATED_DEF_PATTERNS:
            if pat.match(stripped):
                issues.append(("hallucinated_def",
                    f"[^{marker}]: appears to be a hallucinated placeholder → {stripped[:80]}"))
                break
        # Pattern 2: too-short definitions lacking real citation keywords
        if len(stripped) < MIN_REAL_DEF_LENGTH:
            has_keyword = any(kw.lower() in stripped.lower() for kw in REAL_DEF_KEYWORDS)
            if not has_keyword and len(stripped) > 0:
                issues.append(("suspicious_short_def",
                    f"[^{marker}]: suspiciously short definition ({len(stripped)} chars,"
                    f" no citation keywords) → {stripped[:80]}"))

    # 2. Bare Unicode superscript residue (ignore academic edition superscripts prefixing 4-digit years like ²1928)
    edition_spans = {
        (em.start(), em.end())
        for em in re.finditer(r'(?:^|(?<=[\s(\[«"“‘/,;:]))[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2}(?=(?:1[4-9]\d{2}|20\d{2})\b)', text)
    }
    for m in BARE_SUPERSCRIPT.finditer(text):
        if any(s <= m.start() < e for s, e in edition_spans):
            continue
        ctx_start = max(0, m.start() - 15)
        ctx_end = min(len(text), m.end() + 15)
        context = text[ctx_start:ctx_end].replace("\n", " ")
        issues.append(("bare_superscript",
                       f"bare Unicode superscript '{m.group(0)}' at …{context}…"))

    for m in BAD_FOOTNOTE_BLOCK.finditer(text):
        issues.append(("bad_footnote_block",
                       f"malformed [footnote] block at position {m.start()} "
                       f"(must start with '[footnote] \\X ')"))

    # NOTES region numbering continuity (separate from inline [^N] refs)
    notes_split = text.split("### NOTES")
    if len(notes_split) == 2:
        notes_region = notes_split[1]
        notes_defs = DEF_PATTERN.findall(notes_region)
        if notes_defs:
            nums = sorted(int(n) for n, _ in notes_defs)
            for i in range(len(nums) - 1):
                gap = nums[i + 1] - nums[i]
                if gap > 1:
                    missing = ", ".join(str(nums[i] + j) for j in range(1, gap))
                    issues.append(("notes_region_gap",
                                   f"NOTES region missing {missing} between [^{nums[i]}] and [^{nums[i+1]}]"))

    return issues


def diagnose_logs(logs_dir):
    """READ-ONLY cross-page diagnostic over NNN_page_log.json files.

    Detects:
    - continuity_state missing on pages (except optionally the first)
    - continues_to_next / continues_from_prev contradictions between adjacent pages
    - footnote marker jumps (numeric markers should be continuous across a chapter
      for per_chapter / endnote numbering)
    - endnote numbering breaks (last_endnote_num discontinuity)
    Returns list of (category, message) issues. Never modifies anything.
    """
    issues = []
    log_files = sorted(glob.glob(os.path.join(logs_dir, "*_page_log.json")))
    if not log_files:
        return [("no_logs", f"no *_page_log.json found in {logs_dir}")]

    for lf in log_files:
        name = os.path.basename(lf)
        try:
            with open(lf, encoding="utf-8") as f:
                log = json.load(f)
        except Exception as e:
            issues.append(("bad_log", f"{name}: cannot parse — {e}"))
            continue

        pages = log.get("pages", [])
        if not pages:
            issues.append(("empty_log", f"{name}: no page entries"))
            continue

        # v2 page logs don't carry continuity_state (per-page checks moved
        # into verify_page_json --chapter). Skip the legacy cross-page
        # diagnostic on those logs entirely.
        if log.get("schema_version") == 2:
            continue

        for i, pg in enumerate(pages):
            bp = pg.get("book_page", "?")
            cs = pg.get("continuity_state")

            # 1. continuity_state presence (first page may legitimately be null/empty)
            if i > 0 and not cs:
                issues.append(("missing_continuity",
                               f"{name} p{bp}: continuity_state 缺失 — 跨页状态未维护"))

            # 2. continues_to_next ↔ next.continues_from_prev consistency
            if i + 1 < len(pages):
                nxt = pages[i + 1]
                to_next = pg.get("continues_to_next")
                from_prev = nxt.get("continues_from_prev")
                if to_next is not None and from_prev is not None and to_next != from_prev:
                    issues.append(("continuity_contradiction",
                                   f"{name} p{bp}→p{nxt.get('book_page')}: "
                                   f"continues_to_next={to_next} 但下页 continues_from_prev={from_prev}"))

        # 3. footnote marker continuity (numeric markers across the chapter)
        all_markers = []
        for pg in pages:
            for m in pg.get("footnotes_found", []):
                if str(m).isdigit():
                    all_markers.append(int(m))
        if all_markers:
            nums = sorted(set(all_markers))
            for i in range(len(nums) - 1):
                gap = nums[i + 1] - nums[i]
                if gap > 1:
                    missing = list(range(nums[i] + 1, nums[i + 1]))
                    issues.append(("marker_gap",
                                   f"{name}: 脚注 marker 跳号 [{nums[i]}]→[{nums[i+1]}], 缺 {missing}"))

        # 4. endnote numbering breaks (last_endnote_num across pages)
        end_nums = []
        for pg in pages:
            cs = pg.get("continuity_state") or {}
            v = cs.get("last_endnote_num")
            if v is not None:
                end_nums.append((pg.get("book_page", "?"), int(v)))
        for i in range(len(end_nums) - 1):
            if end_nums[i + 1][1] < end_nums[i][1]:
                issues.append(("endnote_break",
                               f"{name}: 尾注编号回退 p{end_nums[i][0]}={end_nums[i][1]} "
                               f"→ p{end_nums[i+1][0]}={end_nums[i+1][1]}"))

    return issues


def main():
    ap = argparse.ArgumentParser(description="Verify chapter Markdown output")
    ap.add_argument("chapters_dir", help="Directory with chapter .md files (searched recursively)")
    ap.add_argument("--out", default=None, help="Output report file (default: stdout)")
    ap.add_argument("--logs", default=None,
                    help="logs/ dir with *_page_log.json — run read-only cross-page diagnostic")
    args = ap.parse_args()

    # Recursive glob: chapters live in per-chapter subfolders (NNN-Title/NNN-Title.md)
    files = sorted(glob.glob(os.path.join(args.chapters_dir, "**", "*.md"), recursive=True))
    if not files:
        files = sorted(glob.glob(os.path.join(args.chapters_dir, "*.md")))
    if not files:
        sys.exit(f"No .md files found in {args.chapters_dir}")

    out = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout

    # Build the removed-header evidence set from the book's body JSONs when
    # chapters_dir lives under <book>/ai_convert/chapters (header_residue check).
    removed_headers = set()
    book_ai = os.path.dirname(os.path.abspath(args.chapters_dir.rstrip("/")))
    body_dir = os.path.join(book_ai, "edits", "body")
    if os.path.isdir(body_dir):
        for bp in glob.glob(os.path.join(body_dir, "page_*.json")):
            try:
                with open(bp, encoding="utf-8") as f:
                    pd = json.load(f)
            except Exception:
                continue
            meta = pd.get("metadata") or {}
            for k in ("header_removed", "footer_removed"):
                v = meta.get(k)
                if isinstance(v, str) and v.strip():
                    for part in re.split(r"\s*\|\s*", v):
                        part = part.strip()
                        if part and not part.isdigit():
                            cleaned = re.sub(r'^[(\[\s]+|[)\]\s.]+$', '', part).lower()
                            if cleaned not in {'continued', 'cont', "cont'd", 'to be continued'}:
                                removed_headers.add(part)

    total_issues = 0
    category_counts = {}

    out.write("=== FNM AI Convert Verification Report ===\n\n")

    for filepath in files:
        filename = os.path.basename(filepath)
        issues = check_file(filepath, removed_headers=removed_headers)

        if issues:
            out.write(f"--- {filename}: {len(issues)} issue(s) ---\n")
            for cat, msg in issues:
                out.write(f"  [{cat}] {msg}\n")
                category_counts[cat] = category_counts.get(cat, 0) + 1
            out.write("\n")
            total_issues += len(issues)
        else:
            out.write(f"--- {filename}: CLEAN ---\n")

    out.write(f"\n=== Summary: {total_issues} total issues across {len(files)} chapters ===\n")
    if category_counts:
        for cat in sorted(category_counts.keys()):
            out.write(f"  {cat}: {category_counts[cat]}\n")
        out.write("\nGoal: drive every count to zero.\n")
    else:
        out.write("All chapters clean!\n")

    # Cross-page diagnostic (read-only)
    if args.logs:
        out.write("\n=== Cross-Page Diagnostic (read-only, from page_logs) ===\n\n")
        log_issues = diagnose_logs(args.logs)
        if log_issues:
            for cat, msg in log_issues:
                out.write(f"  [{cat}] {msg}\n")
            out.write(f"\n{len(log_issues)} cross-page signal(s) — review in Phase 3.\n")
        else:
            out.write("No cross-page anomalies detected.\n")

    if args.out:
        out.close()
        print(f"Report written to {args.out}")


if __name__ == "__main__":
    main()
