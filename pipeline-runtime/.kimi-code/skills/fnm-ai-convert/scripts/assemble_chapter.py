#!/usr/bin/env python3
r"""Assemble a chapter Markdown file from v2 body pages + chapter notes.

The §3.5 step from the legacy flow ("AI manually concats page markdown snippets
and appends notes at file tail") is replaced by this script. It is the only
place that knows the book_type → render table:

   note kind            mixed / footnote_only   endnote_only
   ─────────────────────────────────────────────────────────
   editor_symbol        [footnote] \X … block   [footnote] \X … block
                        after anchor's para     after anchor's para
   endnote_num          ### NOTES region        ### NOTES region
   page_footnote_num    [footnote] \X … block   n/a

Usage:
   python assemble_chapter.py <book_dir> --chapter 002

Reads:
  ai_convert/edits/body/page_NNN.json     (for pages in chapter range)
  ai_convert/edits/notes/chapter_NNN.json
  ai_convert/chapters.json                (for chapter title + page range)
  ai_convert/book_analysis.json           (for book_type)

Writes:
  ai_convert/chapters/<NNN>-<slug>/<NNN>-<slug>.md
  ai_convert/logs/<NNN>_page_log.json

The script runs verify_page_json's chapter-wide checks first; if anything fails,
nothing is written. Body markers ↔ notes definitions must be 1-1, anchors
chapter-unique, no cross-page hyphen leftovers, no bare Unicode superscripts.
"""

import argparse
import json
import os
import re
import sys
import unicodedata

# Make sibling imports work whether run directly or via gate_check
_SELF_DIR = os.path.dirname(os.path.abspath(__file__))
if _SELF_DIR not in sys.path:
    sys.path.insert(0, _SELF_DIR)

from verify_page_json import verify_chapter, _CONTINUABLE_KINDS  # noqa: E402


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def _slugify(title):
    r"""Slug rules: accent-fold Latin, keep CJK/any-script word chars, dashes.

    纯 CJK 章名（如「序」）不能被清洗成空 → "untitled"；\w 在 Python3 对
    Unicode 感知，汉字/假名/谚文都保留。Latin 部分仍先 NFKD 折叠掉重音，
    与既有西文书（Biopolitics/Napoleon）的 slug 保持不变。
    """
    if not title:
        return "untitled"
    # Strip accents (no effect on CJK ideographs)
    nfkd = unicodedata.normalize("NFKD", title)
    folded = "".join(c for c in nfkd if not unicodedata.combining(c))
    # Replace non-word runs (punctuation/whitespace, incl. 全角) with single dash
    slug = re.sub(r"[^\w]+", "-", folded).strip("-_")
    # Cap pathological lengths; keep filenames readable in Obsidian
    return slug[:60].strip("-_") or "untitled"


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _chapter_title(chapter):
    """Pick the human-readable title for the chapter folder/file name."""
    return chapter.get("title") or chapter.get("display_title") or chapter.get("id") or "chapter"


def _norm_title(s):
    """Whitespace/case-insensitive title comparison.

    NFKC folds full-width spaces and full-width glyphs; removing ALL whitespace
    then makes '第二章　X' == '第二章 X' and '5. “Danxi said…”' == '5 “Danxi
    said…”' comparable regardless of which side (chapters.json metadata or the
    page transcription) used which convention.
    """
    s = re.sub(r"\[\^[^\s\]]+\]", "", s or "")
    s = re.sub(r"[\(\[\{（【].*?[\)\]\}）】]", "", s)
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).upper()


def _strip_combining(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _norm_loose(s):
    """_norm_title + accents and punctuation stripped (alnum + CJK only).

    Needed for two-line title pages: '5' + '“Danxi said…”' must compare equal
    to the chapters.json title '5. “Danxi said…”'.
    """
    s = _strip_combining(_norm_title(s))
    return re.sub(r"[^0-9A-Z一-鿿㐀-䶿]+", "", s)


def _strip_chapter_number(title):
    """Drop a leading chapter-number prefix: '5. X' → 'X', '第二章 X' → 'X', 'Chapitre 1: X' → 'X'."""
    return re.sub(r"^\s*(?:第[0-9一二三四五六七八九十百]+[章节篇部卷]|Chapter\s+\d+|Chapitre\s+\d+|[IVXLCDM]+\b|\d+)[.、．:：·\s-]*", "", title, flags=re.I)


def is_chapter_number_line(text):
    t = text.strip()
    return bool(re.fullmatch(r"(?:第[0-9一二三四五六七八九十百]+[章节篇部卷]|Chapter\s+\d+|Chapitre\s+\d+|[IVXLCDM]+|\d+)[.、．:：·]?", t, re.I))


def is_probable_author(text):
    t = text.strip()
    if len(t) > 60 or "\n" in t:
        return False
    if re.search(r"[。！？\.\!\?«»“”\"]", t):
        return False
    if any(w in t for w in ("章", "节", "篇", "部", "卷", "附录", "前言", "导言", "序", "目", "课", "讲", "NOTES", "Notes", "Table")):
        return False
    if is_chapter_number_line(t):
        return False
    if re.fullmatch(r"[A-Z\u00C0-\u017F][a-z\u00C0-\u017F\-]+(?:\s+[A-Z\u00C0-\u017F][a-z\u00C0-\u017F\-]+){1,3}", t):
        return True
    if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}(?:·[\u4e00-\u9fa5]{2,6})?", t):
        return True
    return False


def is_title_match(text, title_variants):
    nl = _norm_loose(text)
    if not nl:
        return False
    raw = text.strip()
    if len(raw) > 140 or "\n\n" in raw:
        return False
    if re.search(r"^[A-Z][a-z]+,\s+[A-Z][a-z]+,", raw):
        return False
    if nl in title_variants:
        return True
    stripped = _norm_loose(_strip_chapter_number(raw))
    if stripped and stripped in title_variants:
        return True
    for v in title_variants:
        if not v:
            continue
        if nl == v:
            return True
        if (nl.startswith(v) or v.startswith(nl)) and abs(len(nl) - len(v)) <= 15:
            return True
        if len(v) >= 12 and len(nl) >= 12 and abs(len(nl) - len(v)) <= 10 and (v in nl or nl in v):
            return True
    return False


def normalize_chapter_head(merged, title, title_variants):
    """Normalize chapter openings: collapse number lines, dedupe faux-titre, epigraphs and convert authors to bylines."""
    if not merged:
        return title, title_variants

    title_variants.add(_norm_loose(title))
    title_variants.add(_norm_loose(_strip_chapter_number(title)))

    # Step 1: Multi-line chapter number + title:
    if merged and merged[0]["kind"] in ("subheading_h2", "subheading_h3"):
        first = merged[0]
        if (is_chapter_number_line(first["text"]) and len(merged) > 1
                and merged[1]["kind"] in ("subheading_h2", "subheading_h3")):
            second = merged.pop(1)
            first["text"] = first["text"].strip() + " " + second["text"].strip()
            p1 = first.get("pid_chain") or ([first["pid"]] if "pid" in first else [])
            p2 = second.get("pid_chain") or ([second["pid"]] if "pid" in second else [])
            first["pid_chain"] = p1 + p2
            first["markers"] = first.get("markers", []) + second.get("markers", [])
            first["kind"] = "subheading_h2"
            title = first["text"]
            title_variants.add(_norm_loose(title))
            title_variants.add(_norm_loose(_strip_chapter_number(title)))
        elif (len(merged) > 1 and merged[1]["kind"] in ("subheading_h2", "subheading_h3")
              and _norm_loose(first["text"] + " " + merged[1]["text"]) in title_variants):
            second = merged.pop(1)
            first["text"] = first["text"].strip() + " " + second["text"].strip()
            p1 = first.get("pid_chain") or ([first["pid"]] if "pid" in first else [])
            p2 = second.get("pid_chain") or ([second["pid"]] if "pid" in second else [])
            first["pid_chain"] = p1 + p2
            first["markers"] = first.get("markers", []) + second.get("markers", [])
            first["kind"] = "subheading_h2"
            title = first["text"]
            title_variants.add(_norm_loose(title))
            title_variants.add(_norm_loose(_strip_chapter_number(title)))
        elif re.fullmatch(r"(?:[IVXLC]+|\d+)\.?", title.strip()):
            first["text"] = title.strip() + " " + first["text"].strip()
            first["kind"] = "subheading_h2"
            title = first["text"]
            title_variants.add(_norm_loose(title))
            title_variants.add(_norm_loose(_strip_chapter_number(title)))

    # Step 2: Check for leading authors
    authors = []
    idx = 0
    while idx < min(len(merged), 4) and is_probable_author(merged[idx]["text"]):
        authors.append(merged[idx])
        idx += 1

    if authors:
        for _ in range(len(authors)):
            merged.pop(0)

        # Case A: Faux-titre title + subtitle (2 items) followed by opening title (1 item)
        # e.g. Ch 9: "« ÊTRE JUSTE AVEC FREUD »" + "L'HISTOIRE..." + "« Être juste avec Freud » L'histoire..."
        if len(merged) >= 3 and is_title_match(merged[2]["text"], title_variants):
            if _norm_loose(merged[0]["text"] + " " + merged[1]["text"]) == _norm_loose(merged[2]["text"]):
                merged.pop(1)
                merged.pop(0)

        # Case B: Faux-titre title + subtitle followed by opening title + subtitle
        # e.g. Ch 2: [0] LECTURES... [1] INTRODUCTION [2] Lectures... [3] Introduction
        if (len(merged) >= 4 and is_title_match(merged[0]["text"], title_variants)
                and is_title_match(merged[2]["text"], title_variants)
                and (merged[1].get("kind") == "subheading_h3" or merged[1].get("text", "").strip().lower() in ("introduction", "导论"))
                and (merged[3].get("kind") == "subheading_h3" or merged[3].get("text", "").strip().lower() in ("introduction", "导论"))):
            merged.pop(1)
            merged.pop(0)

        # Case C: Direct adjacent duplicate titles: merged[0] and merged[1]
        if len(merged) >= 2 and is_title_match(merged[0]["text"], title_variants) and is_title_match(merged[1]["text"], title_variants):
            p0 = merged[0]
            p1 = merged[1]
            if re.search(r"[a-z]", p1["text"]) or "[" in p1["text"]:
                merged.pop(0)
            else:
                merged.pop(1)

        # Case D: Title with epigraph in between: merged[0] (title), merged[1] (blockquote), merged[2] (opening title)
        if len(merged) >= 3 and is_title_match(merged[0]["text"], title_variants) and is_title_match(merged[2]["text"], title_variants):
            if merged[1].get("kind") == "blockquote" or "«" in merged[1].get("text", ""):
                merged.pop(0)
                t_item = merged.pop(1)
                merged.insert(0, t_item)

        # Ensure primary title is subheading_h2
        if merged and is_title_match(merged[0]["text"], title_variants):
            merged[0]["kind"] = "subheading_h2"
        elif merged and len(merged[0]["text"]) < 100 and (merged[0]["text"].isupper() or merged[0].get("kind") in ("subheading_h2", "subheading_h3")):
            merged[0]["kind"] = "subheading_h2"

        # Combine authors into a single byline paragraph
        author_text = ", ".join(a["text"].strip() for a in authors)
        byline_p = {
            "pid_chain": [pid for a in authors for pid in (a.get("pid_chain") or [a.get("pid")])],
            "kind": "byline",
            "text": author_text,
            "markers": [m for a in authors for m in a.get("markers", [])]
        }
        merged.insert(1, byline_p)

        # Deduplicate duplicate subtitles if any (e.g. INTRODUCTION and Introduction in Ch 2)
        sub_h3 = [i for i in range(2, min(len(merged), 6)) if merged[i].get("kind") == "subheading_h3" or merged[i].get("text", "").strip().lower() in ("introduction", "导论")]
        if len(sub_h3) >= 2:
            if re.search(r"[a-z]", merged[sub_h3[1]]["text"]):
                merged.pop(sub_h3[0])
            else:
                merged.pop(sub_h3[1])

        return title, title_variants

    # If no leading author, check for duplicate titles at start:
    if len(merged) >= 2 and merged[0]["kind"] in ("subheading_h2", "subheading_h3") and merged[1]["kind"] in ("subheading_h2", "subheading_h3"):
        if is_title_match(merged[0]["text"], title_variants) and is_title_match(merged[1]["text"], title_variants):
            merged.pop(0)
            return title, title_variants

    return title, title_variants


# -----------------------------------------------------------------------------
# Paragraph merging — the cross-page wiring
# -----------------------------------------------------------------------------
# -----------------------------------------------------------------------------
# Cross-page join: evidence-based joining (language-aware)
# -----------------------------------------------------------------------------
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f]")

# Lexical-hyphen affixes: when OCR shows a line-end hyphen and no frequency
# evidence exists, these components default to keeping the hyphen
# ("time-honored", "psycho-behavioral"), not to a syllabic join.
_HYPHEN_PREFIXES = {
    "co", "pre", "pro", "anti", "non", "semi", "quasi", "self", "cross",
    "counter", "inter", "intra", "mid", "post", "sub", "super", "supra",
    "trans", "ultra", "psycho", "socio", "neuro", "pseudo", "re",
    "time", "long", "short", "second", "third", "late", "early", "high",
    "low", "well", "ill", "good", "old", "new", "full", "part", "half",
    "one", "two", "first", "last", "same", "self", "all", "ever", "much",
    "over", "under", "up", "down", "off", "on", "in", "out", "by",
}
_HYPHEN_SUFFIXES = {
    "centered", "based", "like", "style", "type", "wide", "wise", "free",
    "less", "proof", "related", "specific", "oriented", "driven", "bound",
    "worthy", "prone", "dependent", "independent", "sided", "handed",
    "eyed", "minded", "hearted", "headed", "footed", "backed", "faced",
    "generation", "honored", "imperial",
}


def _norm_ocr_text(s):
    """Normalize OCR text for evidence lookup: strip footnote markers/markdown."""
    s = re.sub(r"\$\s*\^\{?\d+\}?\$?", "", s or "")
    s = re.sub(r"[*_#>|]", " ", s)
    return re.sub(r"\s+", " ", s)


def build_join_ctx(book_dir, book_analysis=None):
    """Build join context: per-page normalized OCR + whole-book OCR haystack.

    Returns None when no OCR base text is available (joins fall back to
    language defaults). OCR here is evidence for line-end hyphens and for
    lexical-hyphen frequency — never a source of content.
    """
    raw_path = os.path.join(book_dir, "raw_pages.json")
    if not os.path.isfile(raw_path):
        return None
    try:
        pages = _load(raw_path).get("pages", [])
    except Exception:
        return None
    per_page = {}
    haystack_parts = []
    for pg in pages:
        bp = pg.get("bookPage")
        txt = _norm_ocr_text(pg.get("markdown", ""))
        if isinstance(bp, int):
            per_page[bp] = txt
        haystack_parts.append(txt)
    return {
        "per_page": per_page,
        "haystack": " ".join(haystack_parts).lower(),
        "language": (book_analysis or {}).get("language", ""),
    }


def _word_pair(left, right):
    """Last latin word of left / first latin word of right (or None)."""
    m1 = re.search(r"([A-Za-z]+)[^A-Za-z]*$", left.rstrip("*_"))
    m2 = re.match(r"[^A-Za-z]*([A-Za-z]+)", right.lstrip("*_"))
    if not m1 or not m2:
        return None
    return m1.group(1), m2.group(1)


def decide_join(left, right, left_page, right_page, ctx):
    """Decide the separator between two cross-page fragments.

    Returns one of: "" (direct join), " " (space), "-" (lexical hyphen).

    Rules (in order):
    1. Either boundary char is CJK → direct join (Chinese/Japanese text never
       takes an inter-word space, horizontal or vertical).
    2. left already ends with whitespace (or right starts with it) → direct
       join (the space is already materialized in the fragment).
    3. Latin pair with OCR evidence:
       - OCR line-end shows `lw-` at the page boundary → hyphen break:
         joined form attested elsewhere in the book → "" (soft hyphen);
         hyphenated form attested elsewhere → "-" (lexical hyphen);
         known lexical affix → "-";
         otherwise language default: fr → "" (syllabic hyphenation),
         other → "-" (safer: a stray visible hyphen beats a fused non-word).
       - no hyphen evidence → " " (word boundary: the overwhelmingly
         common Latin case; the old letter+lowercase→direct-join heuristic
         fused 309 word pairs in a single English book).
    4. No OCR → same default by language.
    """
    if not left or not right:
        return ""
    # Anchor attachment: a footnote anchor always joins directly to the
    # preceding word, in any script ("狂[^2]", "word[^66]").
    if right.startswith("[^"):
        return ""
    lc_cjk = bool(_CJK_RE.match(left[-1]))
    rc_cjk = bool(_CJK_RE.match(right[0]))
    if lc_cjk and rc_cjk:
        # CJK→CJK: no inter-word space exists in Chinese/Japanese text —
        # direct join (a page break inside 心血不足 must not yield 心血 不足).
        return ""
    if lc_cjk or rc_cjk:
        # CJK↔Latin transition: mixed-script text conventionally carries a
        # space between scripts ("張從正 (4.2)", "*Yuji weiyi* 玉機微義").
        return " "
    if left[-1].isspace() or right[0].isspace():
        return ""
    pair = _word_pair(left, right)
    lang = (ctx or {}).get("language", "")
    default = "" if lang == "fr" else "-"
    if not pair:
        return " "
    lw, rw = pair
    if ctx and left_page in ctx.get("per_page", {}):
        page_txt = ctx["per_page"].get(left_page, "")
        hay = ctx.get("haystack", "")
        hyphen_at_break = bool(
            re.search(re.escape(lw) + r"-\s*$", page_txt)
            or re.search(
                re.escape(lw) + r"-\s+" + re.escape(rw),
                page_txt + " " + ctx["per_page"].get(right_page, ""),
            )
        )
        if hyphen_at_break:
            if re.search(r"(?<![a-z-])" + re.escape((lw + rw).lower()) + r"(?![a-z-])", hay):
                return ""
            if re.search(r"(?<![a-z])" + re.escape((lw + "-" + rw).lower()) + r"(?![a-z])", hay):
                return "-"
            if lw.lower() in _HYPHEN_PREFIXES or rw.lower() in _HYPHEN_SUFFIXES:
                return "-"
            return default
        return " "
    # No OCR evidence for the boundary: old heuristic's fallback, inverted —
    # Latin word boundaries are the common case; only join directly when the
    # language default says syllabic hyphenation dominates (fr).
    if lang == "fr":
        return ""
    return " "


def merge_paragraphs(body_pages, join_ctx=None, title_variants=None):
    """Walk body pages in order, joining paragraphs across pages when
    continues_to_next / continues_from_prev say they're the same paragraph.

    Returns a list of merged paragraphs, each:
        {"pid_chain": ["p018_3", "p019_1"], "kind": "body", "text": "...",
         "markers": [...]}

    Editor_symbol anchors stay inside the paragraph text where they belong.
    Standalone kinds (figure_caption, abstract, subheadings) never merge across
    pages even if a model mistakenly sets continues_from_prev=true.
    """
    merged = []
    cur = None
    prev_page = None
    has_seen_body = False
    for page in body_pages:
        page_num = page.get("book_page")
        page_paras = page.get("paragraphs", [])

        # Defensive running-header filter on non-first pages:
        # If the first item on a page AFTER body text has begun is a subheading whose text matches
        # the chapter title or book title, it is a leaked running header that the vision model
        # failed to strip. Discard it so it does not become a spurious section heading or
        # pollute paragraph continuation. (If no body paragraph has appeared yet, we are still
        # on the chapter opening/part-title sequence, handled by normalize_chapter_head).
        if title_variants and prev_page is not None and page_paras and has_seen_body:
            p0 = page_paras[0]
            if p0.get("kind") in ("subheading_h2", "subheading_h3"):
                norm_p0 = _norm_loose(p0.get("text", ""))
                if norm_p0 in title_variants:
                    print(f"  [assemble_chapter] Stripped leaked running header from page {page_num}: {p0.get('text')}", file=sys.stderr)
                    page_paras = page_paras[1:]

        for idx, p in enumerate(page_paras):
            if p.get("kind") == "body" and not is_probable_author(p.get("text", "")):
                has_seen_body = True
            is_first_on_page = (idx == 0)
            can_merge = (
                cur is not None
                and is_first_on_page
                and cur.get("kind") in _CONTINUABLE_KINDS
                and p.get("kind") in _CONTINUABLE_KINDS
                and p.get("continues_from_prev")
            )
            if can_merge:
                left = cur["text"]
                right = p["text"]
                sep = decide_join(left, right, prev_page, page_num, join_ctx)
                cur["text"] = left + sep + right
                cur["pid_chain"].append(p["pid"])
                cur["markers"].extend(p.get("markers", []))
            else:
                cur = {
                    "pid_chain": [p["pid"]],
                    "kind": p.get("kind", "body"),
                    "text": p.get("text", ""),
                    "markers": list(p.get("markers", [])),
                }
                merged.append(cur)
        prev_page = page_num
    return merged


# -----------------------------------------------------------------------------
# Rendering
# -----------------------------------------------------------------------------
def _render_paragraph(p):
    """Render one merged paragraph to Markdown lines (without trailing blank)."""
    kind = p["kind"]
    text = p["text"]
    if kind == "subheading_h2":
        return f"## {text}"
    if kind == "subheading_h3":
        return f"### {text}"
    if kind == "byline":
        return f"*{text}*"
    if kind == "blockquote":
        return "\n".join(f"> {line}" for line in text.split("\n"))
    if kind == "poetry":
        # Poetry usually inside a quote in golden; preserve as ">"-prefixed lines
        return "\n".join(f"> {line}" for line in text.split("\n"))
    if kind in ("figure_caption", "abstract"):
        # Avoid nested emphasis when the caption/abstract already contains
        # markdown bold/italic markers (e.g. figure number "**3**").
        if "*" in text or "_" in text:
            return text
        return f"*{text}*"
    return text  # body


def _render_footnote_block(definition):
    r"""Render an inline [footnote] block.

    Golden format (from real_golden_template):
        [footnote-135]\* Lapsus manifeste. M. Foucault dit : l'histoire
    The displayed_number is escaped with a leading backslash so Markdown
    doesn't treat '*' as emphasis. The source page is embedded in the block
    tag so readers can locate the original page image for editorial notes.
    """
    disp = definition["displayed_number"]
    if definition.get("kind") == "editor_symbol":
        # Canonical symbol references need matching Markdown definitions.
        # Page/display metadata remains in the FNM Notes sidecar.
        text = definition["text"].replace("\n", "\n    ")
        return f"{definition['anchor']}: {text}"
    source_page = definition.get("source_page", "")
    tag = f"[footnote-{source_page}]" if source_page else "[footnote]"
    return f"{tag}\\{disp} {definition['text']}"


def _render_endnote_definition(definition, has_printed_number=True):
    """### NOTES section line.

    With printed number (Biopolitics/Goldstein): '[^N]: N. text'
    Without (Heidegger):                        '[^N]: text'
    """
    anchor = definition["anchor"]
    disp = definition.get("displayed_number", "")
    text = definition["text"].replace("\n", "\n    ")
    if has_printed_number and disp:
        return f"{anchor}: {disp}. {text}"
    return f"{anchor}: {text}"


def assemble(book_dir, chapter_id):
    """Run all checks then write chapter md + page log. Returns (ok, errors)."""
    # 1. Hard validation up front — never write a bad md
    errors, failed = verify_chapter(book_dir, chapter_id)
    blocking = [e for e in errors if "WARNING" not in e[:40]]
    if blocking:
        return False, blocking

    # 2. Load required artifacts
    ai_dir = os.path.join(book_dir, "ai_convert")
    chapters = _load(os.path.join(ai_dir, "chapters.json"))
    chapter = next((c for c in chapters if c.get("id") == chapter_id), None)
    if not chapter:
        return False, [f"chapter {chapter_id} missing from chapters.json"]

    book_analysis_path = os.path.join(ai_dir, "book_analysis.json")
    book_analysis = _load(book_analysis_path) if os.path.exists(book_analysis_path) else {}
    book_type = book_analysis.get("book_type", "mixed")
    endnote_has_printed_number = book_analysis.get(
        "endnote_definition_has_printed_number", True
    )

    body_dir = os.path.join(ai_dir, "edits", "body")
    notes_path = os.path.join(ai_dir, "edits", "notes", f"chapter_{chapter_id}.json")

    # note_pages 是 [start, end] 区间：区间内纯注释页按 D1 决策树不产 body JSON，
    # 缺失属正常（混合页如区间首页有 body JSON 则照常装配）。
    note_range = set()
    np_ = chapter.get("note_pages")
    if isinstance(np_, (list, tuple)) and len(np_) == 2 and all(
        isinstance(x, int) for x in np_
    ):
        note_range = set(range(np_[0], np_[1] + 1))

    body_pages = []
    for page_num in range(chapter["start_page"], chapter["end_page"] + 1):
        page_path = os.path.join(body_dir, f"page_{page_num:03d}.json")
        if not os.path.isfile(page_path) and page_num in note_range:
            continue
        body_pages.append(_load(page_path))

    notes_data = _load(notes_path) if os.path.exists(notes_path) else {"definitions": []}
    by_anchor = {d["anchor"]: d for d in notes_data.get("definitions", [])}

    # 3. Merge paragraphs across pages (evidence-based joins: OCR line-end
    #    hyphen lookup + CJK no-space rule; see decide_join)
    join_ctx = build_join_ctx(book_dir, book_analysis)
    title = _chapter_title(chapter)
    title_variants = {
        _norm_loose(title),
        _norm_loose(_strip_chapter_number(title)),
        _norm_loose(re.sub(r"[\(\[\{（【].*?[\)\]\}）】]", "", title).strip()),
        _norm_loose(re.split(r"[:：·—\-–]\s*", title)[0].strip()),
    }
    for qm in re.findall(r"[«“\"]([^»”\"]+)[»”\"]", title):
        title_variants.add(_norm_loose(qm.strip()))
        title_variants.add(_norm_loose(f"« {qm.strip()} »"))
        title_variants.add(_norm_loose(f"«{qm.strip()}»"))
    book_title = book_analysis.get("title") or ""
    if book_title:
        title_variants.add(_norm_loose(book_title))
        title_variants.add(_norm_loose(re.split(r"[:：·—\-–]\s*", book_title)[0].strip()))
    title_variants.discard("")

    merged = merge_paragraphs(body_pages, join_ctx, title_variants=title_variants)

    # 4. Normalize chapter head (multi-line titles, faux-titre deduping, author bylines)
    title, title_variants = normalize_chapter_head(merged, title, title_variants)

    lines = []
    abstract = chapter.get("abstract")

    # If the model transcribed the chapter title as the first subheading_h2,
    # use that as the heading and inject abstract immediately after it.
    # Otherwise prepend the title from chapters.json metadata.
    # Comparison is NFKC + whitespace/punctuation-insensitive.
    first_is_title = (
        merged
        and merged[0]["kind"] in ("subheading_h2", "subheading_h3")
        and is_title_match(merged[0]["text"], title_variants)
    )
    title_span = 1 if first_is_title else 0
    if first_is_title and len(merged) > 1 and merged[1]["kind"] == "byline":
        title_span = 2

    if (not first_is_title and len(merged) >= 2
            and merged[0]["kind"] == "subheading_h2"
            and merged[1]["kind"] in ("subheading_h2", "subheading_h3")):
        # Two-line title page (number line + title line, e.g. Mad_acts
        # "5" / "“Danxi said…”"): compare the joined text. When it matches,
        # both headings are the chapter title — never inject a third copy.
        if (is_title_match(merged[0]["text"] + " " + merged[1]["text"], title_variants)
                or (re.fullmatch(r"(?:Chapter|Chapitre)\s+(?:\d+|[IVXLCDM]+)[.:]?", merged[0]["text"].strip(), re.I)
                    and is_title_match(merged[1]["text"], title_variants))):
            first_is_title = True
            title_span = 2
    all_paratext_or_blank = (
        bool(body_pages)
        and not merged
        and not notes_data.get("definitions")
        and any("paratext" in (p.get("regions") or []) for p in body_pages)
    )
    if not first_is_title and not all_paratext_or_blank:
        title_already_present = any(
            p.get("kind") in ("subheading_h2", "subheading_h3")
            and is_title_match(p.get("text", ""), title_variants)
            for p in merged[:12]
        )
        if not title_already_present:
            lines.append(f"## {title}")
            lines.append("")
            if abstract:
                lines.append(f"*{abstract}*")
                lines.append("")

    body_has_abstract = (
        first_is_title
        and len(merged) > title_span
        and merged[title_span]["kind"] in ("figure_caption", "abstract")
    )

    rendered_inline_anchors = set()
    for idx, para in enumerate(merged):
        body_line = _render_paragraph(para)
        lines.append(body_line)
        # Inject chapter.abstract right after the title paragraph(s) if the body
        # carries the title but no inline abstract.
        if idx == title_span - 1 and first_is_title and abstract and not body_has_abstract:
            lines.append("")
            lines.append(f"*{abstract}*")
        # Attach editor_symbol (and any inline-rendered) footnotes for this
        # paragraph immediately below it. Use markers[] order so multiple
        # editor notes land in transcription order.
        for m in para["markers"]:
            definition = by_anchor.get(m["anchor"])
            if definition is None:
                continue  # caught by verifier; just defensive
            kind = definition["kind"]
            if kind == "editor_symbol" and m["anchor"] not in rendered_inline_anchors:
                lines.append(_render_footnote_block(definition))
                rendered_inline_anchors.add(m["anchor"])
            elif kind == "page_footnote_num" and book_type != "endnote_only" and m["anchor"] not in rendered_inline_anchors:
                lines.append(_render_footnote_block(definition))
                rendered_inline_anchors.add(m["anchor"])
            # endnote_num → handled in NOTES section
        lines.append("")  # blank line after paragraph (and its footnote blocks)

    # 5. NOTES region for endnote_num definitions (and page_footnote_num on
    #    endnote_only books, or unreferenced editor_symbol chapter-opening notes)
    end_defs = [
        d for d in notes_data.get("definitions", [])
        if d["kind"] == "endnote_num"
        or (d["kind"] == "page_footnote_num" and book_type == "endnote_only")
        or (d["kind"] == "editor_symbol" and d.get("anchor") not in rendered_inline_anchors)
    ]
    if end_defs:
        # Sort by displayed_number numerically when possible, else lexically
        def _num_key(d):
            s = d.get("displayed_number", "")
            if not s:
                return (-1, d.get("anchor", ""))
            try:
                # Handle plain numbers; "1bis" → (1, 1)
                m = re.match(r"^(\d+)(.*)$", s)
                return (int(m.group(1)), m.group(2)) if m else (10**9, s)
            except Exception:
                return (10**9, s)

        end_defs = sorted(end_defs, key=lambda d: (d.get("source_page") or 0, _num_key(d)))
        lines.append("### NOTES")
        lines.append("")
        for d in end_defs:
            lines.append(_render_endnote_definition(d, endnote_has_printed_number))
            lines.append("")

    # 6. Tidy: collapse 3+ blank lines into 2
    if all_paratext_or_blank and not lines:
        text = ""
    else:
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"

    # 7. Write chapter md
    slug = _slugify(_chapter_title(chapter))
    folder = f"{chapter_id}-{slug}"
    out_dir = os.path.join(ai_dir, "chapters", folder)
    os.makedirs(out_dir, exist_ok=True)
    md_path = os.path.join(out_dir, f"{folder}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)

    # 7b. Write FNM Notes sidecar (metadata only; plugin merges with MD)
    sidecar_path = os.path.join(out_dir, f"{folder}.fnm-notes.json")
    sidecar = {
        "schema_version": 1,
        "generator": "fnm-ai-convert",
        "chapter_id": chapter_id,
        "notes": [],
    }
    for d in notes_data.get("definitions", []):
        sidecar["notes"].append({
            "anchor": d.get("anchor", ""),
            "pipeline_kind": d.get("kind", "endnote_num"),
            "displayed_number": d.get("displayed_number", ""),
            "source_page": d.get("source_page"),
            "anchor_page": d.get("anchor_page"),
            "continued_on_page": d.get("continued_on_page"),
            "reclassified_from": d.get("reclassified_from"),
            "ocr_recovered": bool(d.get("ocr_recovered")),
        })
    with open(sidecar_path, "w", encoding="utf-8") as f:
        json.dump(sidecar, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 8. Write page log
    logs_dir = os.path.join(ai_dir, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    log = {
        "chapter_id": chapter_id,
        "start_page": chapter["start_page"],
        "end_page": chapter["end_page"],
        "total_pages": len(body_pages),
        "schema_version": 2,
        "pages": [
            {
                "book_page": pd["book_page"],
                "json_path": f"ai_convert/edits/body/page_{pd['book_page']:03d}.json",
                "mode": pd.get("mode"),
                "paragraphs_count": len(pd.get("paragraphs", [])),
                "markers_count": sum(len(p.get("markers", [])) for p in pd.get("paragraphs", [])),
                "issues": pd.get("metadata", {}).get("issues", []),
            }
            for pd in body_pages
        ],
        "summary": {
            "total_pages": len(body_pages),
            "vision_pages": sum(1 for pd in body_pages if pd.get("mode") == "vision"),
            "ocr_fallback_pages": sum(1 for pd in body_pages if pd.get("mode") == "ocr_fallback"),
            "total_definitions": len(notes_data.get("definitions", [])),
            "endnote_definitions": len(end_defs),
        },
    }
    log_path = os.path.join(logs_dir, f"{chapter_id}_page_log.json")
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)

    return True, [f"wrote {md_path}", f"wrote {sidecar_path}", f"wrote {log_path}"]


def main():
    ap = argparse.ArgumentParser(description="Assemble v2 chapter markdown from body+notes")
    ap.add_argument("book_dir", help="Path to Book/<BookName>")
    ap.add_argument("--chapter", required=True, help="Chapter id (e.g. 002)")
    args = ap.parse_args()

    ok, msgs = assemble(args.book_dir, args.chapter)
    if not ok:
        print(f"\n{'=' * 60}", file=sys.stderr)
        print(f"  ASSEMBLY BLOCKED for chapter {args.chapter}", file=sys.stderr)
        print(f"{'=' * 60}", file=sys.stderr)
        for m in msgs:
            print(f"  ✗ {m}", file=sys.stderr)
        sys.exit(1)
    for m in msgs:
        print(f"✓ {m}")


if __name__ == "__main__":
    main()
