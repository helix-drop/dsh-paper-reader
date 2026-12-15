#!/usr/bin/env python3
"""Per-page / per-chapter JSON hard validation (schema v2).

Usage:
  python verify_page_json.py <body_page_json>             # single body page
  python verify_page_json.py --notes <chapter_notes_json> # single notes file
  python verify_page_json.py --chapter <book_dir> <NNN>   # all pages + notes for a chapter
  python verify_page_json.py --all <book_dir>             # entire book

What v2 enforces beyond plain JSON Schema:
  - schema_version=2 mandatory on every JSON
  - body paragraphs: no bare Unicode superscript in text unless declared in markers[].raw_glyph
  - body paragraphs: every inline [^…] anchor that appears in text must be
    listed in markers[]; every markers[].anchor must appear in text exactly once
  - chapter-wide: every anchor referenced by any body page must have exactly
    one definition in notes/chapter_NNN.json
  - chapter-wide: every notes anchor must be referenced by exactly one body
    paragraph in the chapter
  - cross-page hyphenation: if a paragraph has continues_to_next=true and its
    text ends with a '-' character, BLOCKED — hyphen must be cleaned at write time
  - cross-page continuity pairing: prev page last paragraph continues_to_next ↔
    next page first paragraph continues_from_prev must match
  - first paragraph of a chapter must have continues_from_prev=false; last must
    have continues_to_next=false (the chapter is self-contained)
"""

import argparse
import difflib
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from marker_evidence import review_chapter, review_errors
from datetime import datetime, timezone

from page_json_schema import (
    BODY_PAGE_SCHEMA,
    CHAPTER_NOTES_SCHEMA,
    PAGE_JSON_SCHEMA_LEGACY,
    BARE_SUPERSCRIPT_CHARS,
    strip_edition_year_superscripts,
)

try:
    import jsonschema
    from jsonschema import validate
    HAS_JSONSCHEMA = True
except ImportError:
    HAS_JSONSCHEMA = False


# Pattern matching inline anchors like [^1], [^*], [^p18_2]
ANCHOR_PATTERN = re.compile(r"\[\^[^\]\s]+\]")
BARE_SUPERSCRIPT_RE = re.compile(f"[{re.escape(BARE_SUPERSCRIPT_CHARS)}]")

# Paragraph kinds that may participate in cross-page paragraph continuation.
# figure_caption / abstract / subheading_* are standalone and never merge
# across pages; they are ignored by continuity checks.
_CONTINUABLE_KINDS = {"body", "blockquote", "poetry"}

def _first_continuable_para(page_data):
    """First paragraph that may continue from a previous page."""
    for p in page_data.get("paragraphs", []):
        if p.get("kind") in _CONTINUABLE_KINDS:
            return p
    return None


def _last_continuable_para(page_data):
    """Last paragraph that may continue to the next page."""
    for p in reversed(page_data.get("paragraphs", [])):
        if p.get("kind") in _CONTINUABLE_KINDS:
            return p
    return None


def _is_closed_publication_metadata(paragraph):
    # Copyright/DOI colophons are standalone metadata, even when the worker
    # uses the schema's body kind. This affects the punctuation heuristic only;
    # explicit continuation pairing, page validation and source audits remain.
    text = (paragraph.get("text") or "").strip()
    if (paragraph.get("markers") or paragraph.get("continues_from_prev")
            or paragraph.get("continues_to_next") or len(text) > 800):
        return False
    colophon = (bool(re.match(r"^(?:©|Copyright\b)", text, re.I))
                and bool(re.search(r"\b(?:19|20)\d{2}\b", text))
                and bool(re.search(r"https?://(?:dx\.)?doi\.org/10\.\d{4,9}/\S+\s*$", text)))
    # A standalone French correspondence address is not an unfinished sentence.
    # Require the entire three-line block, including street and postal locality.
    address = bool(re.fullmatch(
        r"[A-ZÀ-ÖØ-Ý][^\n.!?]{1,80}\n\d{1,5},? +(?:rue|avenue|boulevard|place|chemin) +[^\n]{2,100}\n(?:F-)?\d{5} +[^\n.!?]{2,100}", text))
    return colophon or address


def _is_figure_page(page_data):
    """A page whose primary content is a figure caption, not running body text.

    Such pages legitimately interrupt body paragraphs, so continuity gap
    heuristics must not be applied across them.

    Treat any page that contains a figure region and at least one
    figure_caption paragraph as a figure page. This covers:
      - dedicated plate pages whose first paragraph is the caption
      - mixed pages where a caption follows a short block (e.g. poetry) or
        precedes running body text.
    """
    regions = set(page_data.get("regions", []))
    if "figure" not in regions:
        return False
    paras = page_data.get("paragraphs", [])
    if not paras:
        return True  # empty plate page
    if any(p.get("kind") == "figure_caption" for p in paras):
        return True
    # Fallback: no continuable paragraph at all (e.g. caption omitted).
    return all(p.get("kind") not in _CONTINUABLE_KINDS for p in paras)


_FRONT_BACK_ROLE_HINTS = {"front_matter", "back_matter"}
_FRONT_BACK_TITLE_RE = re.compile(
    r"(?i)\b(?:front\s*matter|back\s*matter|cover|couverture|title\s*page|half\s*title|copyright|"
    r"colophon|imprint|preliminar\w*|about\s+the\s+(?:author|publisher|journal|series)|"
    r"publisher|advertisement|catalog\w*|other\s+books|du\s+m[êe]me\s+auteur)\b|"
    r"(?:版权页?|扉页|半扉页|封面|封底|丛书|宣传|出版说明)"
)


def is_paratext_page(page_data):
    """True when a page is intentionally skipped as pure publisher/promotional paratext."""
    if not isinstance(page_data, dict):
        return False
    regions = page_data.get("regions") or []
    return "paratext" in regions and "body" not in regions and not page_data.get("paragraphs")


def has_paratext_omission(page_data):
    """True when a page is either a whole-page paratext skip or omits a paratext block."""
    if not isinstance(page_data, dict):
        return False
    if is_paratext_page(page_data):
        return True
    regions = page_data.get("regions") or []
    issues = (page_data.get("metadata") or {}).get("issues") or []
    return "paratext" in regions or any(
        isinstance(i, str) and i.startswith("paratext_omitted:") for i in issues
    )


def has_paratext_waiver(page_data):
    if not isinstance(page_data, dict):
        return False
    issues = (page_data.get("metadata") or {}).get("issues") or []
    return any(isinstance(i, str) and i.startswith("paratext_waived:") for i in issues)


def _chapter_edge_context(book_dir, chapter_id):
    if not book_dir:
        return None
    ai_dir = os.path.join(book_dir, "ai_convert")
    chapters_path = os.path.join(ai_dir, "chapters.json")
    if not os.path.isfile(chapters_path):
        return None
    try:
        with open(chapters_path, encoding="utf-8") as f:
            chapters = json.load(f)
    except Exception:
        return None
    if not isinstance(chapters, list) or not chapters:
        return None
    cid = str(chapter_id) if chapter_id is not None else None
    idx = next((i for i, c in enumerate(chapters) if str(c.get("id")) == cid), None)
    if idx is None:
        return None
    chapter = chapters[idx]
    toc_role = None
    toc_path = os.path.join(ai_dir, "toc.json")
    if os.path.isfile(toc_path):
        try:
            with open(toc_path, encoding="utf-8") as f:
                toc_raw = json.load(f)
            entries = toc_raw if isinstance(toc_raw, list) else (toc_raw.get("entries") if isinstance(toc_raw, dict) else [])
            for item in entries or []:
                if isinstance(item, dict) and item.get("target_pdf_page") == chapter.get("start_page"):
                    toc_role = item.get("role_hint")
                    break
        except Exception:
            pass
    title = re.sub(r"[_-]+", " ", str(chapter.get("title") or ""))
    is_front_back = (toc_role in _FRONT_BACK_ROLE_HINTS) or bool(_FRONT_BACK_TITLE_RE.search(title))
    return {
        "chapter": chapter,
        "is_first_chapter": idx == 0,
        "is_last_chapter": idx == len(chapters) - 1,
        "is_front_back_chapter": is_front_back,
        "start_page": chapter.get("start_page"),
        "end_page": chapter.get("end_page"),
    }


def paratext_position_allowed_single_page(page_data, book_dir, chapter_id=None):
    """Per-page guardrail before sibling pages exist.

    Blocks whole-page or partial paratext omissions in interior chapters or deep
    inside long edge chapters so a lazy worker cannot abuse `paratext` mid-body.
    """
    if has_paratext_waiver(page_data):
        return True, ""
    if not book_dir:
        return True, ""
    cid = chapter_id if chapter_id is not None else page_data.get("chapter_id")
    ctx = _chapter_edge_context(book_dir, cid)
    if not ctx:
        return True, ""
    if ctx["is_front_back_chapter"]:
        return True, ""
    if not ctx["is_first_chapter"] and not ctx["is_last_chapter"]:
        return False, f"chapter {cid} is an interior chapter (neither first/last nor front/back matter)"
    bp = page_data.get("book_page")
    start_page = ctx.get("start_page")
    end_page = ctx.get("end_page")
    if isinstance(bp, int) and isinstance(start_page, int) and isinstance(end_page, int):
        near_start = ctx["is_first_chapter"] and bp <= start_page + 19
        near_end = ctx["is_last_chapter"] and bp >= end_page - 14
        if not (near_start or near_end):
            return False, f"page {bp} is outside the document front/back edge window"
    return True, ""


def paratext_position_allowed_chapter(body_pages_data, page_data, book_dir, chapter_id):
    """Chapter-level guardrail using all transcribed pages in the chapter.

    Whole-page paratext skips (and mixed-page paratext exemptions) are allowed only:
      - inside a front_matter / back_matter chapter (without breaking continuation), OR
      - on the contiguous leading edge of the first chapter, OR
      - on the contiguous trailing edge of the last chapter.
    """
    if has_paratext_waiver(page_data):
        return True, ""
    bp = page_data.get("book_page")
    idx = next((i for i, pd in enumerate(body_pages_data) if pd is not None and pd.get("book_page") == bp), None)
    if idx is not None and is_paratext_page(page_data):
        prev_pd = body_pages_data[idx - 1] if idx > 0 else None
        next_pd = body_pages_data[idx + 1] if idx + 1 < len(body_pages_data) else None
        prev_last = _last_continuable_para(prev_pd) if prev_pd is not None else None
        next_first = _first_continuable_para(next_pd) if next_pd is not None else None
        if prev_last and prev_last.get("continues_to_next"):
            return False, f"preceding page {prev_pd.get('book_page')} continues a paragraph into page {bp}"
        if next_first and next_first.get("continues_from_prev"):
            return False, f"following page {next_pd.get('book_page')} continues a paragraph from page {bp}"
    ctx = _chapter_edge_context(book_dir, chapter_id)
    if not ctx:
        return True, ""
    if ctx["is_front_back_chapter"]:
        return True, ""
    if not ctx["is_first_chapter"] and not ctx["is_last_chapter"]:
        return False, f"chapter {chapter_id} is an interior chapter (neither first/last nor front/back matter)"
    if idx is None:
        return paratext_position_allowed_single_page(page_data, book_dir, chapter_id)

    def _is_skip_like(pd):
        if pd is None:
            return True
        if pd.get("paragraphs"):
            return False
        regs = pd.get("regions") or []
        return is_paratext_page(pd) or "blank" in regs

    on_leading = ctx["is_first_chapter"] and all(_is_skip_like(p) for p in body_pages_data[:idx])
    on_trailing = ctx["is_last_chapter"] and all(_is_skip_like(p) for p in body_pages_data[idx + 1:])
    if on_leading or on_trailing:
        return True, ""
    return False, f"page {bp} is between body pages rather than on the document front/back edge"


# Hallucinated footnote placeholder patterns: model knows it's a footnote marker
# but can't see the actual definition content, so it describes the marker itself.
# Catch this at the notes JSON level. Multilingual patterns (EN/FR/DE).
_NOT_FOUND_RE = re.compile(
    r"(definition|note|footnote|text)?\s*(not found|missing|unavailable|unreadable"
    r"|not (?:legible|visible|present)|n/?a)"
    r"|未找到|找不到|無法辨識|无法辨识|缺(?:失|漏)|無定義|无定义|待補|待补",
    re.IGNORECASE)


def _is_content_free_def(text):
    """True when a definition carries no actual note content, only filler.

    Two shapes: nothing but illegibility markers/punctuation (`[?]`, `…`, `—`),
    or an announcement that the definition is absent (`Definition not found`,
    `未找到`). Both mean the same thing — the worker did not transcribe it — and
    both must block rather than warn, since downstream they read as real text.
    """
    stripped = re.sub(r"[\[\]\(\)?？…\-—–\s　.。，,;；:：]+", "", text or "")
    if not stripped:
        return True
    core = re.sub(r"\[\?\]|\(\?\)|[?？]", " ", text or "").strip()
    return bool(core) and bool(_NOT_FOUND_RE.fullmatch(core.strip(" .。")))


HALLUCINATED_DEF_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        # English
        r"^The footnote marker is (?:a )?superscript",
        r"^superscript footnote marker",
        r"^The (?:this )?footnote marker (?:appears as a|\(?\d+\)? is)",
        r"^The (?:following )?footnote marker (?:\S+ )?is in the original text",
        r"^This is a footnote marker",
        r"^Footnote marker \d+ (?:is|in the) original",
        r"^This (?:note )?marker appears as",
        r"^The (?:footnote|marker) (?:is|was|appears)",
        r"^Superscript (?:note|marker|footnote)",
        r"^Indicates? (?:a )?footnote",
        r"^Refers? to footnote",
        r"^The (?:number|symbol) indicates? a footnote",
        # French
        r"^Ceci est une note de bas de page",
        r"^L'appel de note",
        r"^Indique une note",
        r"^Marqueur de note",
        # German
        r"^Dies ist eine Fußnote",
        r"^Fussnote markiert",
        r"^Markiert eine Fussnote",
    ]
]
MIN_REAL_DEF_LENGTH = 25  # Real footnotes have author/page refs, not just descriptions

# Footnote completeness heuristics: if page visually shows a footnote separator
# line with N definitions below it, we expect at least N definitions in notes.json
# This threshold catches "I see footnotes but didn't transcribe any" failures.
EXPECTED_FOOTNOTE_MIN_THRESHOLD = 0.5  # At least half of visible footnotes must be captured


# -----------------------------------------------------------------------------
# JSON loaders
# -----------------------------------------------------------------------------
def _load_json(path):
    if not os.path.isfile(path):
        return None, f"FILE NOT FOUND: {path}"
    if os.path.getsize(path) < 10:
        return None, f"FILE EMPTY: {path}"
    duplicates = []

    def _no_duplicate_keys(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                duplicates.append(k)
            obj[k] = v
        return obj

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as e:
        return None, f"INVALID JSON: {e}"
    if duplicates:
        uniq = ", ".join(dict.fromkeys(duplicates))
        return None, (
            f"DUPLICATE JSON KEY(S) ({uniq}) in {path} — "
            f"duplicate keys silently shadow earlier fields (e.g. metadata.issues waivers); "
            f"merge them into a single object or use source_edit"
        )
    return data, None


def _validate_against(data, schema, label):
    if not HAS_JSONSCHEMA:
        return None
    try:
        validate(instance=data, schema=schema)
        return None
    except jsonschema.exceptions.ValidationError as e:
        path = " -> ".join(str(p) for p in e.absolute_path) or "(root)"
        return f"SCHEMA VALIDATION FAILED ({label} at {path}): {e.message}"


# -----------------------------------------------------------------------------
# Similarity report helpers (for orchestrator consumption)
# -----------------------------------------------------------------------------
def _normt(s):
    """Normalize text for similarity comparison: lowercase, strip punctuation.

    Keeps CJK chars (a mostly-Chinese book would otherwise be compared on an
    empty string) and folds OCR-systematic glyph variants observed in
    production (paddle 偏 癎/U+764E，印刷体为 癇/U+7647) so cross-source
    similarity isn't depressed by glyph noise. NFKC folds fullwidth forms.
    Applied to BOTH sides, so fidelity judgment is unaffected.
    """
    s = unicodedata.normalize("NFKC", s.lower())
    # Drop HTML markup first. paddle renders tables as raw
    # `<td style='text-align:center;word-wrap:break-word'>` soup, and since the
    # punctuation strip below keeps Latin letters, every attribute name survives
    # as comparison text — p69's table page carried 1767 OCR chars of which most
    # were markup, dragging its measured coverage to 0.30 with nothing missing.
    s = re.sub(r"<[^<>]{0,400}>", " ", s)
    for a, b in _GLYPH_VARIANT_EQUIV:
        s = s.replace(a, b)
    return re.sub(r"[^0-9a-zà-ÿœæ㐀-䶿一-鿿 ]", "", s)


# OCR 系统性字形异体对照（相似度比较专用，绝不用于内容修改）
_GLYPH_VARIANT_EQUIV = [
    ("癎", "癇"),
]


def _load_ocr_pages(book_dir):
    """Load all available OCR sources and return (body_maps, fn_maps).

    Loads raw_pages.json (primary), raw_pages_paddle.json, raw_pages_mineru.json.
    body_maps: list of {bookPage: markdown_text}
    fn_maps:   list of {bookPage: footnotes_text}
    Cross-validation uses the best match across all sources.
    """
    candidates = ["raw_pages.json", "raw_pages_paddle.json", "raw_pages_mineru.json"]
    body_maps = []
    fn_maps = []
    for fname in candidates:
        path = os.path.join(book_dir, fname)
        if not os.path.isfile(path):
            continue
        try:
            bm = {}
            fm = {}
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            pages = data.get("pages", data if isinstance(data, list) else [])
            for p in pages:
                bp = p.get("bookPage")
                if bp is None:
                    continue
                md = " ".join((p.get("markdown") or "").split())
                if md:
                    bm[bp] = md
                fn = " ".join((p.get("footnotes") or "").split())
                if fn:
                    fm[bp] = fn
            if bm or fm:
                body_maps.append(bm)
                fn_maps.append(fm)
        except Exception:
            continue
    return body_maps, fn_maps


def _best_ocr_text(maps, page, default=""):
    """Return the longest OCR text for a page across all loaded sources."""
    best = default
    for m in maps:
        t = m.get(page, "")
        if len(t) > len(best):
            best = t
    return best


def _extract_note_ocr_excerpt(ocr_text, displayed_number):
    """Extract the OCR text for a single note from the page's footnotes field.

    Searches for 'N.' pattern. Uses the LAST match (footnotes at page bottom
    may be preceded by body text where chapter/section numbering produces
    earlier false matches). Returns the excerpt or empty string.
    """
    if not ocr_text or not displayed_number:
        return ""
    num = r"\s*".join("[1Il]" if c == "1" else re.escape(c) for c in displayed_number.strip()) if displayed_number.strip().isdigit() else re.escape(displayed_number.strip())
    pat = re.compile(rf"(?:^|\s){num}\s*\.\s", re.MULTILINE)
    matches = list(pat.finditer(ocr_text))
    if not matches:
        return ""
    m = matches[-1]
    start = m.start()
    try:
        next_num = r"\s*".join("[1Il]" if c == "1" else c for c in str(int(displayed_number.strip()) + 1))
        next_pat = re.compile(rf"(?:^|\s){next_num}\s*\.?\s+", re.MULTILINE)
        m2 = next_pat.search(ocr_text, m.end())
        end = m2.start() if m2 else min(len(ocr_text), start + 2000)
    except (ValueError, TypeError):
        end = min(len(ocr_text), start + 2000)
    return ocr_text[start:end].strip()


def _extract_note_ocr_candidates(ocr_text, displayed_number):
    if not ocr_text or not displayed_number:
        return []
    num = r"\s*".join("[1Il]" if c == "1" else re.escape(c) for c in displayed_number.strip()) if displayed_number.strip().isdigit() else re.escape(displayed_number.strip())
    if not re.search(rf"(?:^|\s){num}\s*\.\s", ocr_text, re.MULTILINE):
        return []
    pat = re.compile(rf"(?:^|\s){num}\s*\.?\s+", re.MULTILINE)
    matches = list(pat.finditer(ocr_text))
    try:
        next_num = r"\s*".join("[1Il]" if c == "1" else c for c in str(int(displayed_number.strip()) + 1))
        next_pat = re.compile(rf"(?:^|\s){next_num}\s*\.?\s+", re.MULTILINE)
    except (ValueError, TypeError):
        next_pat = None
    out = []
    for m in matches:
        start = m.start()
        m2 = next_pat.search(ocr_text, m.end()) if next_pat else None
        end = m2.start() if m2 else min(len(ocr_text), start + 2000)
        cand = ocr_text[start:end].strip()
        if cand:
            out.append(cand)
    return out


NGRAM_K = 8


def _ngram_coverage(ocr, conv, k=NGRAM_K):
    """Fraction of the OCR text's character k-grams that also occur in `conv`.

    Order-insensitive and surplus-tolerant by construction — see the call site
    for why both properties are required. Residual misses on a clean page are
    seam artifacts: the OCR runs a footnote block straight into the next body
    block with no separator, so k-grams straddling that join exist only on the
    OCR side. That floor is small (~0.9 measured) and stable, well clear of the
    0.10–0.20 a genuine rewrite scores.
    """
    if len(ocr) < k:
        return 1.0
    g_ocr = {ocr[i:i + k] for i in range(len(ocr) - k + 1)}
    g_conv = {conv[i:i + k] for i in range(len(conv) - k + 1)}
    return len(g_ocr & g_conv) / len(g_ocr)


def _best_note_similarity(fn_maps, body_maps, source_page, displayed_number,
                          def_text_normed, continued_on_page=None):
    """Cross-validate a note definition against all OCR sources.

    Tries each source's footnotes field, then body markdown as fallback.
    Returns (best_ratio, best_excerpt) — the highest similarity found.
    """
    best_ratio = 0.0
    best_excerpt = ""
    for maps in [fn_maps, body_maps]:
        for m in maps:
            ocr = m.get(source_page, "")
            if continued_on_page:
                ocr = (ocr + " " + m.get(continued_on_page, "")).strip()
            if len(ocr) < 30:
                continue
            for excerpt in _extract_note_ocr_candidates(ocr, displayed_number):
                if len(excerpt) < 15:
                    continue
                e_n = _normt(excerpt)
                if len(e_n) < 15:
                    continue
                r = difflib.SequenceMatcher(
                    None, e_n, def_text_normed, autojunk=False).ratio()
                if r > best_ratio:
                    best_ratio = r
                    best_excerpt = excerpt
    return best_ratio, best_excerpt


def _build_similarity_report(book_dir, chapter_id, body_pages_data, notes_data,
                             ocr_body_maps, ocr_fn_maps):
    """Build and write a structured similarity report for the orchestrator.

    Uses dual OCR cross-validation: tries all available OCR sources and takes
    the best match. Only flags when content is genuinely unmatched (massive
    rewrite / hallucination fill), not OCR noise or formatting differences.

    Returns (report_path, flagged_page_warnings, flagged_note_warnings).
    """
    report = {
        "chapter_id": chapter_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "flagged_pages": [],
        "flagged_notes": [],
    }
    page_warnings = []
    note_warnings = []

    # --- Body page similarity (cross-validate across OCR sources) ---
    # Per-page text of everything we transcribed, used to lend a page its
    # neighbours' content below.
    _by_page = {}
    for pd in body_pages_data:
        if pd is None:
            continue
        _bp = pd.get("book_page")
        _t = [p.get("text", "") for p in pd.get("paragraphs", [])]
        if notes_data:
            _t += [d.get("text", "") for d in notes_data.get("definitions", [])
                   if _bp in (d.get("source_page"), d.get("continued_on_page"))]
        _by_page[_bp] = " ".join(_t)

    sims = []
    for pd in body_pages_data:
        if pd is None:
            continue
        if has_paratext_omission(pd) and paratext_position_allowed_chapter(body_pages_data, pd, book_dir, chapter_id)[0]:
            continue
        bp = pd.get("book_page")
        # Compare against the page's FULL transcribed content: body + the note
        # definitions living on this page. The OCR side is whole-page text with
        # the footnote block merged in, so body-only would score a correctly
        # separated page as a rewrite (p38 measured 0.47 right after its footnote
        # was moved to notes where it belongs).
        # …plus the neighbouring pages'. These engines mis-attribute text across
        # the page boundary: mineru filed p22's opening paragraph under p21, so
        # p21 measured 0.68 with nothing whatsoever missing — the passage sits in
        # p022_1 exactly as it should. The gate asks whether OCR content is absent
        # from the *product*, and content parked one page over is not absent.
        # A wholly dropped page still fails, since its text is in no neighbour.
        c = _normt(" ".join(x for x in (_by_page.get(bp - 1, ""),
                                        _by_page.get(bp, ""),
                                        _by_page.get(bp + 1, "")) if x))
        if len(c) < 100:
            continue
        best_r = 0.0
        best_ocr = ""
        for bm in ocr_body_maps:
            o_raw = bm.get(bp, "")
            o = _normt(o_raw)
            if len(o) < 400:
                continue
            # n-gram coverage of the OCR side, not a symmetric ratio, and not a
            # SequenceMatcher alignment. Two distinct effects wrecked the old
            # metric on correctly-transcribed pages:
            #   · surplus — a note spanning two pages is counted in full on both
            #     (we record source_page/continued_on_page, not the per-page
            #     split), which a symmetric ratio reads as rewriting (p197: 0.61)
            #   · order — these OCR engines emit the footnote block and the body
            #     in page-image order, not reading order, so a monotonic
            #     alignment cannot match blocks it had to skip past (p238: 0.55
            #     by alignment, 0.88 by n-gram, with nothing actually missing)
            # Set containment is immune to both while still answering the
            # question the gate exists to ask: is OCR content missing here?
            r = _ngram_coverage(o, c)
            if r > best_r:
                best_r = r
                best_ocr = o_raw
        if best_r > 0:
            sims.append((bp, best_r, pd, best_ocr))

    if sims:
        vals = sorted(s for _, s, _, _ in sims)
        median = vals[len(vals) // 2]
        # Short chapters (<5 comparable pages) lack a stable median; use a
        # lower absolute floor instead of leaving them without any
        # anti-rewrite protection. Genuine fabrication measures 0.10-0.20.
        thresh = 0.70 if len(sims) >= 5 else 0.60
        for bp, s, pd, ocr_raw in sims:
            if any("similarity_waived" in str(i)
                   for i in pd.get("metadata", {}).get("issues", [])):
                continue
            if s < thresh:
                worker_text = " ".join(
                    p.get("text", "") for p in pd.get("paragraphs", []))
                report["flagged_pages"].append({
                    "book_page": bp,
                    "similarity": round(s, 3),
                    "chapter_median": round(median, 3),
                    "threshold": round(thresh, 3),
                    "ocr_text": ocr_raw,
                    "worker_text": worker_text,
                })
                page_warnings.append(
                    f"WARNING: page {bp} covers only {s:.2f} of the OCR text "
                    f"(best of {len(ocr_body_maps)} OCR source(s), "
                    f"chapter median {median:.2f}) — OCR content missing from the "
                    f"transcription, or paraphrase/rewrite; orchestrator should "
                    f"compare texts in similarity_report/chapter_{chapter_id}.json "
                    f"(waive via source_edit type=similarity_waive or edits/body/page_{bp:03d}.json metadata.issues)"
                )

    # Notes-side waiver channel: a confirmed false positive is recorded in the
    # notes file's top-level issues[] as "similarity_waived: [^N] <reason>".
    # Without this, an adjudicated note re-flags on every verify run and the
    # report-must-be-cleared gate can never pass.
    waived_note_anchors = set()
    for i in (notes_data or {}).get("issues", []):
        if isinstance(i, str) and i.startswith("similarity_waived:"):
            m = ANCHOR_PATTERN.search(i)
            if m:
                waived_note_anchors.add(m.group(0))

    defs = (notes_data or {}).get("definitions", [])
    for d in defs:
        if d.get("anchor") in waived_note_anchors:
            continue
        source_page = d.get("source_page")
        if source_page is None:
            continue
        def_text = d.get("text", "")
        if len(def_text) < 20:
            continue
        d_n = _normt(def_text)
        if len(d_n) < 20:
            continue
        best_r, best_excerpt = _best_note_similarity(
            ocr_fn_maps, ocr_body_maps, source_page,
            d.get("displayed_number", ""), d_n, d.get("continued_on_page"))
        if best_r >= 0.70:
            continue
        if not best_excerpt:
            continue
        report["flagged_notes"].append({
            "anchor": d.get("anchor", ""),
            "source_page": source_page,
            "similarity": round(best_r, 3),
            "definition_text": def_text,
            "ocr_excerpt": best_excerpt,
        })
        note_warnings.append(
            f"WARNING: note {d.get('anchor', '?')} (source page {source_page}) "
            f"best similarity across {len(ocr_fn_maps)+len(ocr_body_maps)} OCR "
            f"source(s) is {best_r:.2f} — content may be fabricated; orchestrator "
            f"should compare texts in similarity_report/chapter_{chapter_id}.json "
            f"(waive via source_edit type=similarity_waive or edits/notes/chapter_{chapter_id}.json top-level issues[])"
        )

    # Write report only if there's something to flag
    report_path = None
    if report["flagged_pages"] or report["flagged_notes"]:
        report_dir = os.path.join(book_dir, "ai_convert", "similarity_report")
        os.makedirs(report_dir, exist_ok=True)
        report_path = os.path.join(report_dir, f"chapter_{chapter_id}.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
    else:
        # Clean up stale report if a previous run left one
        report_dir = os.path.join(book_dir, "ai_convert", "similarity_report")
        stale = os.path.join(report_dir, f"chapter_{chapter_id}.json")
        if os.path.isfile(stale):
            os.remove(stale)

    return report_path, page_warnings, note_warnings


# -----------------------------------------------------------------------------
# Body page checks (single-page scope)
# -----------------------------------------------------------------------------
_OCR_BLOCK_CACHE = {}


def _ocr_block_counts(book_dir, page):
    """Per-OCR-source paragraph-block counts for a page (blank-line blocks,
    header/page-number lines stripped). Used as deterministic evidence to
    distinguish genuine single long paragraphs from Worker merge failures."""
    key = os.path.abspath(book_dir)
    if key not in _OCR_BLOCK_CACHE:
        if len(_OCR_BLOCK_CACHE) >= 4:
            _OCR_BLOCK_CACHE.clear()
        maps = []
        for fname in ("raw_pages_mineru.json", "raw_pages_paddle.json", "raw_pages.json"):
            path = os.path.join(book_dir, fname)
            if not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                pages = data.get("pages", data if isinstance(data, list) else [])
                maps.append({int(p.get("bookPage", 0)): p.get("markdown", "") or ""
                             for p in pages if p.get("bookPage") is not None})
            except Exception:
                continue
        _OCR_BLOCK_CACHE[key] = maps
    counts = []
    for m in _OCR_BLOCK_CACHE[key]:
        t = m.get(page, "")
        if len(t) < 200:
            continue
        lines = [l for l in t.splitlines()
                 if not re.match(r"^\d+\s*\|", l.strip())
                 and not re.match(r"^\d+$", l.strip())]
        blocks = [b for b in "\n".join(lines).split("\n\n") if b.strip()]
        counts.append(len(blocks))
    return counts


def _max_ocr_len(book_dir, page):
    """Longest OCR text length across sources for a page (shares the block
    cache). Returns (max_len, sources_usable) where sources_usable indicates
    the OCR corpus as a whole is populated (guards books with no OCR at all
    from mass false positives)."""
    key = os.path.abspath(book_dir)
    _ocr_block_counts(book_dir, page)  # populate cache
    maps = _OCR_BLOCK_CACHE.get(key, [])
    usable = any(sum(1 for t in m.values() if len(t) > 200) >= 5 for m in maps)
    max_len = max((len(m.get(page, "")) for m in maps), default=0)
    return max_len, usable


def _infer_book_dir(json_path):
    """<book>/ai_convert/edits/body/page_NNN.json → <book> (fixed layout)."""
    p = os.path.abspath(json_path)
    parts = p.split(os.sep)
    if len(parts) >= 5 and parts[-4] == "ai_convert":
        return os.sep.join(parts[:-4])
    return None


def verify_body_page(json_path, chapter_id=None, book_dir=None):
    """Check a single body/page_NNN.json. Returns (ok, [errors])."""
    errors = []
    data, err = _load_json(json_path)
    if err:
        return False, [err]

    if book_dir is None:
        book_dir = _infer_book_dir(json_path)

    version = data.get("schema_version")
    if version == 2:
        # v2 schema validation
        e = _validate_against(data, BODY_PAGE_SCHEMA, "body page v2")
        if e:
            errors.append(e)
            return False, errors
        errors.extend(_check_body_page_v2(data, json_path, chapter_id, book_dir))
    elif version is None or version == 1:
        # v1 legacy — schema validate only, warn user that this is read-only
        e = _validate_against(data, PAGE_JSON_SCHEMA_LEGACY, "body page LEGACY v1")
        if e:
            errors.append(e)
        errors.append(
            f"WARNING: {os.path.basename(json_path)} is schema v1. "
            f"v1 data is read-only; new transcription must produce v2 "
            f"(paragraphs[] structure). See plan: split body/notes."
        )
    else:
        errors.append(f"UNKNOWN schema_version: {version}")

    return len([e for e in errors if not e.startswith("WARNING")]) == 0, errors


def _check_body_page_v2(data, json_path, expected_chapter_id, book_dir=None):
    """v2-specific business rules for a single body page."""
    errors = []

    if expected_chapter_id is not None and data.get("chapter_id") != expected_chapter_id:
        errors.append(
            f"chapter_id mismatch: expected {expected_chapter_id}, "
            f"got {data.get('chapter_id')}"
        )

    paragraphs = data.get("paragraphs", [])
    book_page = data.get("book_page", "?")

    # body region present → must have at least one body paragraph
    if "body" in data.get("regions", []) and not paragraphs:
        errors.append("regions contains 'body' but paragraphs[] is empty")

    # Whole-page paratext skip must carry an audit reason and stay on front/back edge
    if is_paratext_page(data):
        issues = (data.get("metadata") or {}).get("issues") or []
        if not issues:
            errors.append(
                f"BLOCKED: page {book_page} marked as paratext with no explanation in metadata.issues"
            )
        else:
            allowed, why = paratext_position_allowed_single_page(
                data, book_dir, expected_chapter_id or data.get("chapter_id")
            )
            if not allowed:
                errors.append(
                    f"BLOCKED: page {book_page} marked as paratext in disallowed position ({why}) — "
                    f"paratext skipping is only allowed on front/back boilerplate pages; "
                    f"re-run body page {book_page} to transcribe substantive content, "
                    f"or add 'paratext_waived: <evidence>' to metadata.issues."
                )

    seen_pids = set()
    for i, p in enumerate(paragraphs):
        pid = p.get("pid", f"<para[{i}]>")

        # Unique pids within page
        if pid in seen_pids:
            errors.append(f"duplicate paragraph pid: {pid}")
        seen_pids.add(pid)

        text = p.get("text", "")
        markers = p.get("markers", [])

        # 1. inline anchors in text vs markers[]
        inline_anchors = ANCHOR_PATTERN.findall(text)
        marker_anchors = [m.get("anchor") for m in markers]
        if Counter(inline_anchors) != Counter(marker_anchors):
            errors.append(
                f"{pid}: inline anchors {inline_anchors} do not match markers[] "
                f"{marker_anchors}. Every anchor in text must appear once in markers[]."
            )

        # 1b. editor_symbol anchor position: a note mark always trails the text
        # it annotates, so an anchor at offset 0 of a paragraph is never a
        # faithful transcription — the worker saw the note (usually printed at
        # this page's bottom) but not its in-text glyph (usually on a previous
        # page) and parked the anchor at the paragraph start. Observed live:
        # Napoleon ch004 p209, [^p209_◆] prefixed to the wrong paragraph (the ◆
        # belongs to "il moule son masque mortuaire," on p208).
        for m in markers:
            if m.get("kind") != "editor_symbol":
                continue
            anchor = m.get("anchor", "")
            if anchor and text.find(anchor) == 0:
                errors.append(
                    f"BLOCKED: {pid}: editor_symbol anchor {anchor} sits at "
                    f"paragraph start — the in-text glyph was almost certainly "
                    f"missed on an earlier page and the anchor parked here. "
                    f"Re-dispatch or repair the anchor position with visual evidence."
                )

        # 2. raw_glyph residue scan
        # Walk through text (excluding edition superscripts prefixing 4-digit years like ²1928);
        # any superscript char that wasn't already accounted for in some marker's raw_glyph is a residue → BLOCKED.
        residues = BARE_SUPERSCRIPT_RE.findall(strip_edition_year_superscripts(text))
        if residues:
            recorded = [m.get("raw_glyph") for m in markers if m.get("raw_glyph")]
            # Allow superscripts that are listed as raw_glyph in markers
            # (rare: e.g. someone wants to keep ²⁰⁰⁰ as a year)
            leftover = [r for r in residues if r not in recorded]
            if leftover:
                # Show a short context excerpt for each residue
                for r in leftover[:3]:
                    idx = text.find(r)
                    ctx = text[max(0, idx - 20):min(len(text), idx + 20)]
                    errors.append(
                        f"{pid}: bare Unicode superscript '{r}' in text "
                        f"(…{ctx}…). Convert to [^N] anchor and record raw_glyph."
                    )

        # 3. cross-page hyphenation
        if p.get("continues_to_next"):
            stripped = text.rstrip()
            if stripped.endswith("-"):
                errors.append(
                    f"{pid}: text ends with '-' AND continues_to_next=true "
                    f"(book_page={book_page}). Hyphen must be removed here; "
                    f"next page's first paragraph picks up the continuation."
                )

    # Intra-page continuity pairing: only adjacent continuable paragraphs
    # participate. Standalone captions/headings can interrupt the visual flow
    # and must not be treated as a broken body-to-body seam.
    for i in range(len(paragraphs) - 1):
        if (paragraphs[i].get("kind") not in _CONTINUABLE_KINDS
                or paragraphs[i + 1].get("kind") not in _CONTINUABLE_KINDS):
            continue
        pid_a = paragraphs[i].get("pid", f"#{i + 1}")
        pid_b = paragraphs[i + 1].get("pid", f"#{i + 2}")
        if paragraphs[i].get("continues_to_next") and not paragraphs[i + 1].get("continues_from_prev"):
            errors.append(
                f"BLOCKED: page {book_page} continuity pairing: {pid_a} "
                f"continues_to_next=true but {pid_b} continues_from_prev=false "
                f"(intra-page seam)"
            )
        if paragraphs[i + 1].get("continues_from_prev") and not paragraphs[i].get("continues_to_next"):
            errors.append(
                f"BLOCKED: page {book_page} continuity pairing: {pid_b} "
                f"continues_from_prev=true but {pid_a} continues_to_next=false "
                f"(intra-page seam)"
            )

    # paragraph_summary arithmetic consistency ("先数后写" mechanism).
    # Missing summary → WARNING (pages transcribed before the field existed);
    # present but inconsistent → BLOCKED (the count discipline was not applied,
    # or the summary was fabricated to look compliant).
    ps = data.get("paragraph_summary")
    if ps is None:
        errors.append(
            f"WARNING: page {book_page} missing paragraph_summary — "
            f"boundary-count self-check was not performed on this page"
        )
    else:
        expected_count = (
            ps.get("complete_paragraph_count", 0)
            + (1 if ps.get("continues_from_prev") else 0)
            + (1 if ps.get("continues_to_next") else 0)
        )
        # Edge case (observed live): ONE paragraph spanning the whole page is
        # simultaneously the continuing-in AND continuing-out paragraph — the
        # additive formula double-counts it. cfp+ctn+complete==0+len==1 is the
        # only geometrically coherent overlap.
        single_spanning = (
            ps.get("continues_from_prev") and ps.get("continues_to_next")
            and ps.get("complete_paragraph_count", 0) == 0
            and len(paragraphs) == 1
        )
        if len(paragraphs) != expected_count and not single_spanning:
            errors.append(
                f"BLOCKED: page {book_page} paragraph_summary mismatch — "
                f"paragraphs[] has {len(paragraphs)} entries but summary implies "
                f"{expected_count} (complete={ps.get('complete_paragraph_count')}, "
                f"from_prev={ps.get('continues_from_prev')}, "
                f"to_next={ps.get('continues_to_next')}). The pipeline recomputes "
                f"paragraph_summary from paragraphs[] and binds a "
                f"deterministic_summary_v1 receipt. Do not edit the summary by hand."
            )
        if paragraphs:
            if bool(paragraphs[0].get("continues_from_prev")) != bool(ps.get("continues_from_prev")):
                errors.append(
                    f"BLOCKED: page {book_page} paragraph_summary.continues_from_prev="
                    f"{ps.get('continues_from_prev')} but first paragraph has "
                    f"continues_from_prev={paragraphs[0].get('continues_from_prev')}"
                )
            if bool(paragraphs[-1].get("continues_to_next")) != bool(ps.get("continues_to_next")):
                errors.append(
                    f"BLOCKED: page {book_page} paragraph_summary.continues_to_next="
                    f"{ps.get('continues_to_next')} but last paragraph has "
                    f"continues_to_next={paragraphs[-1].get('continues_to_next')}"
                )

    # Content on an OCR-blank page: every OCR engine saw (near-)nothing but
    # the Worker produced substantial text. Volume/similarity checks both
    # skip OCR-poor pages, so cross-book hallucination on a blank/plate page
    # sailed through every automated net (observed live: a blank verso was
    # twice filled with content from a DIFFERENT book; only the orchestrator's
    # eye caught it). Requires visual adjudication → BLOCK with waiver.
    if book_dir:
        conv_len = sum(len(p.get("text", "")) for p in paragraphs)
        if conv_len >= 300:
            max_ocr, ocr_usable = _max_ocr_len(book_dir, book_page)
            waived = any(
                isinstance(i, str) and i.startswith("ocr_blank_waived:")
                for i in data.get("metadata", {}).get("issues", [])
            )
            if ocr_usable and max_ocr < 100 and not waived:
                errors.append(
                    f"BLOCKED: page {book_page} has {conv_len} chars of "
                    f"transcription but ALL OCR sources are (near-)empty "
                    f"(max {max_ocr} chars) — possible cross-book hallucination "
                    f"on a blank/plate page, or total OCR failure. Visually "
                    f"verify the page image (SPOTCHECK/observation dispatch); "
                    f"if the content is genuinely on the page, add "
                    f"'ocr_blank_waived: <evidence>' to metadata.issues."
                )

    # Paragraph density: single body paragraph with large text volume
    # strongly suggests the Worker failed to segment paragraph boundaries.
    body_paras = [p for p in paragraphs if p.get("kind") == "body"]
    if len(body_paras) == 1:
        total_text = len(body_paras[0].get("text", ""))
        metadata = data.get("metadata", {})
        issues = metadata.get("issues", [])
        waived = any(
            isinstance(i, str) and i.startswith("under_segmentation_waived:")
            for i in issues
        )
        if total_text > 2000:
            if waived:
                # Orchestrator confirmed (e.g. by OCR) this is a genuine single paragraph
                errors.append(
                    f"WARNING: page {book_page} has only 1 body paragraph with "
                    f"{total_text} chars — waiver present; orchestrator confirmed "
                    f"genuine single paragraph from OCR"
                )
            else:
                # Deterministic dual-OCR evidence (same criterion as the
                # worker_call auditor): OCR showing 3+ paragraph blocks means a
                # real merge → BLOCK; OCR itself showing a single block means a
                # genuine long lecture paragraph → WARNING with evidence, so
                # false positives stop costing re-runs/waiver rounds.
                counts = _ocr_block_counts(book_dir, book_page) if book_dir else []
                if counts and max(counts) < 3:
                    errors.append(
                        f"WARNING: page {book_page} has only 1 body paragraph with "
                        f"{total_text} chars, but OCR sources show ≤{max(counts)} "
                        f"text block(s) — likely a genuine single long paragraph; "
                        f"confirm and add under_segmentation_waived if correct"
                    )
                else:
                    evidence = (f" (OCR block counts {counts})" if counts
                                else " (no OCR evidence available)")
                    errors.append(
                        f"BLOCKED: page {book_page} has only 1 body paragraph with "
                        f"{total_text} chars — severe under-segmentation{evidence}; "
                        f"re-run body page {book_page} with explicit paragraph-boundary instructions"
                    )
        elif total_text > 1000:
            errors.append(
                f"WARNING: page {book_page} has only 1 body paragraph with "
                f"{total_text} chars — likely under-segmented; "
                f"typical pages of this length have 2+ paragraphs"
            )

    return errors


# -----------------------------------------------------------------------------
# Chapter notes checks
# -----------------------------------------------------------------------------
def verify_chapter_notes(json_path, chapter_id=None, body_pages_data=None, book_dir=None):
    """Check a single notes/chapter_NNN.json. Returns (ok, [errors])."""
    errors = []
    data, err = _load_json(json_path)
    if err:
        return False, [err]

    version = data.get("schema_version")
    if version != 2:
        errors.append(
            f"WARNING: {os.path.basename(json_path)} has schema_version="
            f"{version}. Notes files must be v2."
        )
        return False, errors

    e = _validate_against(data, CHAPTER_NOTES_SCHEMA, "chapter notes v2")
    if e:
        return False, [e]

    if chapter_id is not None and data.get("chapter_id") != chapter_id:
        errors.append(
            f"chapter_id mismatch: expected {chapter_id}, "
            f"got {data.get('chapter_id')}"
        )

    # Anchor uniqueness within the notes file
    defs = data.get("definitions", [])
    anchors = [d["anchor"] for d in defs]
    dup = [a for a, c in Counter(anchors).items() if c > 1]
    if dup:
        errors.append(f"duplicate anchors in definitions: {dup}")

    # Editor symbol kind must use one of the canonical symbols
    for d in defs:
        if d["kind"] == "editor_symbol":
            disp = d.get("displayed_number", "")
            # Allow the symbol itself or repeated glyphs like [^*] / [^**] / [^##],
            # plus one-off publisher marks outside the canonical sequence (◆ ◇),
            # or unnumbered chapter-opening notes (e.g. [^p204_unnum] with disp="").
            if disp == "" and "unnum" in d.get("anchor", ""):
                continue
            if not re.match(r"^[*†‡§¶|#◆◇]+$", disp):
                errors.append(
                    f"editor_symbol definition '{d['anchor']}': "
                    f"displayed_number='{disp}' is not a valid editor symbol "
                    f"(expected one of * ** † ‡ § ¶ || # ## ◆ ◇ ...)"
                )

    # Hallucination detection: definition text describes what the marker looks like
    # rather than actual footnote content — model saw the superscript but couldn't
    # see the body (e.g. body on page X, definition on page X+1)
    for d in defs:
        text = d.get("text", "").strip()
        if not text:
            continue
        # Pattern 1: explicit hallucination phrasing
        for pat in HALLUCINATED_DEF_PATTERNS:
            if pat.match(text):
                errors.append(
                    f"HALLUCINATED: definition '{d['anchor']}' appears to be a model "
                    f"placeholder (no real content): {text[:80]}"
                )
                break
        # Pattern 1b: the worker gave up and wrote filler where the definition
        # belongs. Distinct from Pattern 1 (which describes the *marker*): these
        # announce absence — "[?] Definition not found", "未找到", "N/A". Observed
        # live: ch010 [^151] carried "[?] Definition not found" through every gate,
        # because the only thing that fired was the soft too-short WARNING. Filler
        # is worse than a gap — a gap is visible, filler reads like content.
        if _is_content_free_def(text):
            errors.append(
                f"HALLUCINATED: definition '{d['anchor']}' is filler standing in for a "
                f"missing definition, not content: {text[:80]}"
            )
        # Pattern 2: too-short definition lacking any real citation keywords
        if len(text) < MIN_REAL_DEF_LENGTH:
            # Allow very short editor symbol notes like "Ibid." or abbreviations
            if d["kind"] != "editor_symbol":
                # For numbered endnotes/footnotes, a proper citation needs keywords
                # 前置补空格并剥掉 markdown 强调符，使 "*Ibid*." / "Ibid." 这类
                # 以引用词开头的定义能命中带前导空格的关键词
                probe = " " + text.lower().replace("*", "").replace("_", "")
                kw_in = any(kw in probe for kw in [" p. ", " pp. ", " ibid",
                    " op. ", " cit.", " see ", " cf. ", " loc. ", " trans.",
                    " par ", " trad.", " éd.", " vol. ", " tome ", " (", ").", " 19", " 20",
                    " id.", " supra", " infra", " voir ", " n. "])
                if not kw_in:
                    errors.append(
                        f"WARNING: definition '{d['anchor']}' is only "
                        f"{len(text)} chars and has no citation keywords: {text[:80]}"
                    )

    # page_footnote_num is only legitimate when the printed numbering resets per
    # page (e.g. page N has 1,2,3 then page N+1 restarts at 1,2,3) — that shows up
    # as the same displayed_number recurring across different source_pages. If a
    # chapter tags notes page_footnote_num but every displayed_number is unique,
    # the numbering is actually chapter-continuous and this was almost certainly
    # meant to be endnote_num (a real, previously-shipped defect: an entire chapter
    # mistagged this way renders as dead inline text instead of clickable [^N]:
    # footnotes, since assemble_chapter.py's render table keys off kind, not book_type).
    pfn_defs = [d for d in defs if d["kind"] == "page_footnote_num"]
    if pfn_defs:
        nums = [d.get("displayed_number", "") for d in pfn_defs]
        if len(set(nums)) == len(nums):
            errors.append(
                f"WARNING: {len(pfn_defs)} definition(s) use kind='page_footnote_num' "
                f"but no displayed_number repeats across pages in this chapter — "
                f"page_footnote_num is only for numbering that resets per page; "
                f"chapter-continuous numbering should be kind='endnote_num'. "
                f"Affected anchors: {[d['anchor'] for d in pfn_defs][:10]}"
            )

    # Cross-page truncation detection: long notes can span two pages. When a
    # model is given only the first page, it may stop mid-sentence or mid-quote.
    errors.extend(_check_note_truncation(defs, data.get("issues", []),
                                         body_pages_data=body_pages_data, book_dir=book_dir))

    # WARNING-level findings must not mark the notes file as failed: a failed
    # notes file is skipped by the chapter-level anchor-alignment and
    # similarity checks, so treating warnings as failure silently disabled
    # those safety nets for any chapter with a single truncation warning.
    blocking = [e for e in errors if not e.startswith("WARNING")]
    return len(blocking) == 0, errors


# Words that strongly suggest a French sentence/quote is about to continue.
_TRUNCATION_CONTINUATION_WORDS = {
    "qui", "que", "quoi", "dont", "où", "et", "ou", "mais", "car", "comme",
    "pour", "par", "de", "du", "des", "à", "au", "aux", "en", "dans", "sur",
    "sous", "vers", "avec", "sans", "chez", "entre", "parmi", "contre", "vers",
    "tandis", "lorsque", "puisque", "bien", "tout", "toute", "tous", "toutes",
    "un", "une", "le", "la", "les", "ce", "cet", "cette", "ces", "mon", "ton",
    "son", "notre", "votre", "leur", "ma", "ta", "sa", "mes", "tes", "ses",
    "nos", "vos", "leurs", "ainsi", "alors", "donc", "or", "ni", "ne", "n'",
    "je", "tu", "il", "elle", "on", "nous", "vous", "ils", "elles", "y", "a",
}


# Sentence-final terminators across languages (census-calibrated): CJK full
# stop/exclamation/question/closing quotes and brackets + ASCII sentence enders.
_DEF_TERMINATORS = set("。！？；：”’」』】》〉…—）.!?»\"')”’")


def _next_page_has_note_continuation(d, defs, body_pages_data=None, book_dir=None):
    """Return True when d is the last definition on source_page sp (with no
    continued_on_page recorded yet) and page sp + 1 shows concrete evidence of
    an unnumbered continuation fragment at page top."""
    sp = d.get("source_page")
    if type(sp) is not int or d.get("continued_on_page") is not None:
        return False
    same_page = [x for x in defs if isinstance(x, dict) and x.get("source_page") == sp]
    if same_page and same_page[-1] is not d:
        return False
    next_page = sp + 1
    for pd in body_pages_data or []:
        if isinstance(pd, dict) and pd.get("book_page") == next_page:
            for iss in (pd.get("metadata") or {}).get("issues", []) or []:
                if isinstance(iss, str) and "continu" in iss.lower():
                    return True
    if not book_dir:
        return False
    body_next = os.path.join(book_dir, "ai_convert", "edits", "body", f"page_{next_page:03d}.json")
    if os.path.isfile(body_next):
        try:
            with open(body_next, encoding="utf-8") as f:
                pd = json.load(f)
            for iss in (pd.get("metadata") or {}).get("issues", []) or []:
                if isinstance(iss, str) and "continu" in iss.lower():
                    return True
        except Exception:
            pass
    ocr_body_maps, _ = _load_ocr_pages(book_dir)
    for m in ocr_body_maps or []:
        raw = (m.get(next_page) or "").strip()
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        # Skip short running headers / page numbers at top of OCR markdown
        idx = 0
        while idx < min(len(lines), 3) and (
            lines[idx].isdigit()
            or len(lines[idx]) <= 32 and (
                "notes" in lines[idx].lower()
                or re.fullmatch(r"\d+\s+\S.*|\S.*\s+\d+", lines[idx])
            )
        ):
            idx += 1
        if idx >= len(lines):
            continue
        first = re.sub(r"^[#>*_\s]+", "", lines[idx]).strip()
        if not first:
            continue
        if re.match(r"^(?:\d+\s*[.,)\]]|\(\d+\)|[*†‡§¶]|(?:chapter|part|section|introduction|bibliography|index|notes)\b)", first, re.I):
            continue
        disp = str(d.get("displayed_number") or "").strip("() ")
        if disp.isdigit():
            nxt_num = int(disp) + 1
            rest = "\n".join(lines[idx + 1:])
            if re.search(rf"(?:^|\n)\s*{nxt_num}\s*[.,)\]]", rest) or any(
                isinstance(x, dict) and x.get("source_page") == next_page for x in defs
            ):
                return True
        elif first[0].islower():
            return True
    return False


def _check_note_truncation(defs, issues=None, body_pages_data=None, book_dir=None):
    """Detect note definitions that look cut off because the note spans pages.

    Returns warning strings by default, escalating to BLOCKED when explicit
    continuation markers, word-break hyphens, or next-page continuation prose
    prove cross-page truncation.
    """
    waived = set()
    for i in issues or []:
        if isinstance(i, str) and "waived" in i:
            waived.update(re.findall(r"\[\^[^\]]+\]", i))
    warnings = []
    for d in defs:
        if d.get("anchor") in waived:
            continue
        text = d.get("text", "").strip()
        if not text:
            continue
        anchor = d.get("anchor", "?")
        # Explicit continuation marker added by some models.
        if text.lower().endswith("[continues on next page]"):
            warnings.append(
                f"BLOCKED: definition '{anchor}' explicitly marks continuation "
                f"to next page — re-run or merge notes with this page and the next page."
            )
            continue
        # Unclosed French guillemet quote.
        open_guillemet = text.count("«")
        close_guillemet = text.count("»")
        if open_guillemet > close_guillemet:
            sev = "BLOCKED" if _next_page_has_note_continuation(d, defs, body_pages_data, book_dir) else "WARNING"
            warnings.append(
                f"{sev}: definition '{anchor}' has unclosed French quote "
                f"(« without matching ») — likely truncated across pages."
            )
            continue
        # Truncation ellipsis or bracket placeholder.
        if text.endswith("...") or text.endswith("[...]") or text.endswith("[ … ]"):
            warnings.append(
                f"WARNING: definition '{anchor}' ends with ellipsis '[...]' — "
                f"check whether the original note continues on the next page."
            )
            continue
        stripped = text.rstrip("*_`~ ")
        if d.get("kind") != "editor_symbol" and re.search(r"[A-Za-z\u00C0-\u024F]-$", stripped):
            warnings.append(
                f"BLOCKED: definition '{anchor}' ends with a line-break hyphen "
                f"(…{stripped[-30:]!r}) — truncated across page break; supply continuation from next page."
            )
            continue
        # If the final token is a continuation word and there is no terminal
        # punctuation, the sentence is probably incomplete.
        cleaned = re.sub(r"[\s\n]+", " ", text)
        continuation_word_hit = False
        if cleaned and cleaned[-1] not in ".!?;:":
            last_word = cleaned.split()[-1].rstrip(".,;:!?»'") if cleaned.split() else ""
            # Strip leading apostrophe for words like "n'" / "d'" / "l'".
            last_word_core = last_word.lstrip("'").lower()
            if last_word_core in _TRUNCATION_CONTINUATION_WORDS:
                continuation_word_hit = True
                sev = "BLOCKED" if _next_page_has_note_continuation(d, defs, body_pages_data, book_dir) else "WARNING"
                warnings.append(
                    f"{sev}: definition '{anchor}' ends with '{last_word}' "
                    f"and lacks terminal punctuation — possible cross-page "
                    f"truncation; verify against next page."
                )
        # No sentence-final punctuation at all (census-calibrated: caught 46
        # real truncated definitions across 民困愁城/Mad_acts/Biopolitics).
        # Numbered notes only — symbol editorial notes are legitimately terse
        # ('* Lapsus manifeste. M. F. : brume' has no period in print).
        # Strip markdown emphasis first ('*Ibid.*' ends with '.'), and exempt
        # citation-style endings (digits, closing brackets/parens, URLs).
        if not continuation_word_hit and d.get("kind") != "editor_symbol" \
                and stripped \
                and stripped[-1] not in _DEF_TERMINATORS \
                and not re.search(r"[\d\]\)）】》」』»]$", stripped) \
                and not re.search(r"https?://\S+$", stripped):
            sev = "BLOCKED" if _next_page_has_note_continuation(d, defs, body_pages_data, book_dir) else "WARNING"
            warnings.append(
                f"{sev}: definition '{anchor}' lacks sentence-final "
                f"punctuation (…{stripped[-30:]!r}) — possible cross-page "
                f"truncation or merge with the next definition; verify against "
                f"page image. If the printed note genuinely ends here (printing "
                f"defect), add 'truncated_in_print_waived: {anchor} <evidence>' "
                f"to the chapter issues."
            )
    return warnings


# -----------------------------------------------------------------------------
# Chapter-wide checks (cross-page + body↔notes alignment)
# -----------------------------------------------------------------------------
def verify_chapter(book_dir, chapter_id):
    """Verify entire chapter: all body pages + chapter notes + cross-document
    consistency. Returns (errors, failed_count)."""
    errors = []
    journal = os.path.join(book_dir, "ai_convert", "candidate_commit.json")
    if os.path.exists(journal):
        try:
            with open(journal, encoding="utf-8") as f:
                transaction = json.load(f)
            if transaction.get("status") == "pending":
                return ["BLOCKED: candidate transaction is incomplete"], 1
        except (OSError, ValueError, AttributeError):
            return ["BLOCKED: candidate transaction journal is unreadable"], 1
    # Load chapters.json
    chapters_path = os.path.join(book_dir, "ai_convert", "chapters.json")
    if not os.path.exists(chapters_path):
        return [f"BLOCKED: chapters.json not found at {chapters_path}"], 1

    with open(chapters_path, encoding="utf-8") as f:
        chapters = json.load(f)

    chapter = next((c for c in chapters if c.get("id") == chapter_id), None)
    if not chapter:
        return [f"BLOCKED: chapter id '{chapter_id}' not in chapters.json"], 1

    start_page = chapter.get("start_page")
    end_page = chapter.get("end_page")
    if start_page is None or end_page is None:
        return [f"BLOCKED: chapter {chapter_id} missing start_page/end_page"], 1

    body_dir = os.path.join(book_dir, "ai_convert", "edits", "body")
    notes_path = os.path.join(
        book_dir, "ai_convert", "edits", "notes", f"chapter_{chapter_id}.json"
    )
    # note_numbering drives the anchor-contiguity check (continuous books only).
    note_numbering = None
    document_type = None
    ba_path = os.path.join(book_dir, "ai_convert", "book_analysis.json")
    if os.path.isfile(ba_path):
        try:
            with open(ba_path, encoding="utf-8") as f:
                ba_data = json.load(f)
                note_numbering = ba_data.get("note_numbering")
                document_type = ba_data.get("document_type")
        except Exception:
            pass
    # note_pages 是 [start, end] 区间：区间内的纯注释页按 D1 决策树不产 body JSON，
    # 缺失是正常的（混合页如区间首页若有 body JSON 则照常校验）。
    note_range = set()
    np_ = chapter.get("note_pages")
    if isinstance(np_, (list, tuple)) and len(np_) == 2 and all(
        isinstance(x, int) for x in np_
    ):
        note_range = set(range(np_[0], np_[1] + 1))

    # 1. Per-page validation
    body_pages_data = []
    body_edge_slots = []
    failed = 0
    for page_num in range(start_page, end_page + 1):
        page_path = os.path.join(body_dir, f"page_{page_num:03d}.json")
        if not os.path.isfile(page_path):
            if page_num in note_range:
                body_pages_data.append(None)  # 纯注释页，无 body JSON 属正常
                continue
            errors.append(f"BLOCKED: body page {page_num} missing → {page_path}")
            failed += 1
            body_pages_data.append(None)
            body_edge_slots.append(None)
            continue
        ok, errs = verify_body_page(page_path, chapter_id, book_dir=book_dir)
        if not ok:
            failed += 1
            for e in errs:
                errors.append(f"page {page_num}: {e}")
            body_pages_data.append(None)
            body_edge_slots.append(None)
        else:
            for e in errs:  # WARNING-level
                errors.append(f"page {page_num}: {e}")
            with open(page_path, encoding="utf-8") as f:
                loaded_page = json.load(f)
                body_pages_data.append(loaded_page)
                body_edge_slots.append(loaded_page)

    # Collapse per-page "missing paragraph_summary" warnings (legacy pages)
    # into one chapter-level line to keep the report readable.
    ps_missing = [e for e in errors if "missing paragraph_summary" in e]
    if len(ps_missing) > 1:
        for e in ps_missing:
            errors.remove(e)
        errors.append(
            f"WARNING: {len(ps_missing)} page(s) missing paragraph_summary — "
            f"boundary-count self-check not performed on those pages "
            f"(legacy pages or Worker omission)"
        )

    # 2. Notes file validation
    notes_data = None
    if not os.path.isfile(notes_path):
        # Allowed only if the chapter has zero anchors anywhere in body
        has_any_marker = any(
            any(p.get("markers") for p in (pd or {}).get("paragraphs", []))
            for pd in body_pages_data
        )
        if has_any_marker:
            errors.append(
                f"BLOCKED: notes file missing → {notes_path} "
                f"(body pages reference markers; notes file is mandatory)"
            )
            failed += 1
    else:
        ok, errs = verify_chapter_notes(
            notes_path, chapter_id, body_pages_data=body_pages_data, book_dir=book_dir
        )
        if not ok:
            failed += 1
        for e in errs:
            errors.append(f"notes: {e}")
        try:
            with open(notes_path, encoding="utf-8") as f:
                loaded_notes = json.load(f)
            if isinstance(loaded_notes, dict) and isinstance(loaded_notes.get("definitions"), list):
                notes_data = loaded_notes
        except Exception:
            pass

    # 2.4 空页条件校验：paragraphs 为空仅当 metadata.issues 说明了原因（图版页/空白页/合法首尾 paratext 页）
    # 才合法；无说明的空页 = Worker 空壳交付（实测发生过），BLOCK。
    for pd in body_pages_data:
        if pd is None:
            continue
        if not pd.get("paragraphs"):
            bp = pd.get("book_page")
            issues = pd.get("metadata", {}).get("issues") or []
            if is_paratext_page(pd):
                if not issues:
                    errors.append(
                        f"BLOCKED: page {bp} marked as paratext with no explanation in "
                        f"metadata.issues — empty-shell delivery"
                    )
                else:
                    allowed, why = paratext_position_allowed_chapter(
                        body_pages_data, pd, book_dir, chapter_id
                    )
                    if not allowed:
                        errors.append(
                            f"BLOCKED: page {bp} marked as paratext outside allowed front/back edge "
                            f"({why}) — re-run body page {bp} to transcribe substantive content, "
                            f"or add 'paratext_waived: <evidence>' to metadata.issues."
                        )
                    else:
                        errors.append(
                            f"WARNING: page {bp} omitted as paratext ({str(issues[0])[:60]})"
                        )
            elif issues:
                errors.append(
                    f"WARNING: page {bp} has empty paragraphs "
                    f"(claimed: {issues[0][:60]}) — spot-check the page image"
                )
            else:
                errors.append(
                    f"BLOCKED: page {bp} has empty paragraphs with no "
                    f"explanation in metadata.issues — empty-shell delivery"
                )

    # 2.5 页内容量 vs OCR 对账：半页漏转/概括改写会穿透 schema 校验
    # （实测：Worker 把满页改写成 1/3 长度的概括版，其余检查全部通过）。
    # 分母用**最瘦的非平凡源**：MineRU 的 markdown 内嵌脚注区，脚注密集书上
    # 用最长源做分母会把 1:1 的正文转写误判为漏转（实测发生并触发误重建）。
    ocr_body_maps, ocr_fn_maps = _load_ocr_pages(book_dir)
    if ocr_body_maps:
        try:
            for pd in body_pages_data:
                if pd is None:
                    continue
                bp = pd.get("book_page")
                cand_lens = []
                for m in ocr_body_maps:
                    t = re.sub(r"\s+", "", m.get(bp, ""))
                    if len(t) >= 400:
                        cand_lens.append(len(t))
                if not cand_lens:
                    continue
                # The OCR denominator is the WHOLE page — on a page-bottom footnote
                # book the engines merge the footnote block into that same markdown.
                # So the numerator must be body + the note definitions sourced from
                # this page, otherwise every correctly-separated page looks like a
                # half-page omission (seen after reclassify_footnote.py moved the
                # footnote text where it belongs: p36 scored 0.05).
                conv_text = " ".join(p.get("text", "") for p in pd.get("paragraphs", []))
                if notes_data:
                    # source_page = where the definition starts; continued_on_page =
                    # a later page carrying its spill-over. Both occupy OCR text on
                    # the page being measured.
                    conv_text += " " + " ".join(
                        d.get("text", "") for d in notes_data.get("definitions", [])
                        if bp in (d.get("source_page"), d.get("continued_on_page")))
                conv_len = len(re.sub(r"\s+", "", conv_text))
                ocr_len_norm = min(cand_lens)
                volume_waived = any(
                    isinstance(i, str) and i.startswith("volume_waived:")
                    for i in pd.get("metadata", {}).get("issues", [])
                ) or (
                    has_paratext_omission(pd)
                    and paratext_position_allowed_chapter(body_pages_data, pd, book_dir, chapter_id)[0]
                )
                if conv_len < ocr_len_norm * 0.55 and not volume_waived:
                    errors.append(
                        f"WARNING: page {bp} transcription volume suspiciously low "
                        f"({conv_len} chars vs OCR {ocr_len_norm}, ratio {conv_len/ocr_len_norm:.2f}) — "
                        f"possible half-page omission or paraphrase; re-check page image"
                    )
        except Exception as e:
            # A crashed safety net must never look like a passed one.
            errors.append(
                f"BLOCKED: volume cross-check crashed ({type(e).__name__}: {e}) — "
                f"anti-omission safety net did not run for chapter {chapter_id}; "
                f"this is a script bug: stop and report to the user"
            )

    # 2.6 Similarity report: body text vs OCR + notes definitions vs OCR.
    # Script only flags and writes a structured report; the orchestrator reads
    # the report and does the real semantic comparison (2026-07-04 refactor).
    if ocr_body_maps:
        try:
            report_path, page_warns, note_warns = _build_similarity_report(
                book_dir, chapter_id, body_pages_data, notes_data,
                ocr_body_maps, ocr_fn_maps)
            errors.extend(page_warns)
            errors.extend(note_warns)
            if report_path:
                errors.append(
                    f"WARNING: similarity report written to {report_path} — "
                    f"orchestrator must read and compare before finalizing"
                )
        except Exception as e:
            # A crashed safety net must never look like a passed one.
            errors.append(
                f"BLOCKED: similarity cross-check crashed ({type(e).__name__}: {e}) — "
                f"anti-fabrication safety net did not run for chapter {chapter_id}; "
                f"this is a script bug: stop and report to the user"
            )

    # 3. Cross-page continuity pairing + chapter-edge rules
    pages = [pd for pd in body_pages_data if pd is not None]
    if failed:
        errors.append(
            f"WARNING: {failed} page(s)/notes failed per-page validation — "
            f"cross-page continuity and body↔notes alignment results are "
            f"partial until they pass (orphan-anchor errors may be artifacts)"
        )
    for i in range(len(pages) - 1):
        cur = pages[i]
        nxt = pages[i + 1]
        # Only pair physically adjacent pages: a failed/missing page in
        # between must not cause 178→180-style spurious mismatches.
        if nxt.get("book_page") != (cur.get("book_page") or 0) + 1:
            continue
        cur_last = _last_continuable_para(cur)
        nxt_first = _first_continuable_para(nxt)
        if cur_last is None or nxt_first is None:
            continue
        to_next = cur_last.get("continues_to_next", False)
        from_prev = nxt_first.get("continues_from_prev", False)
        if to_next != from_prev:
            errors.append(
                f"BLOCKED: continuity mismatch at page "
                f"{cur.get('book_page')}→{nxt.get('book_page')}: "
                f"{cur_last['pid']}.continues_to_next={to_next} but "
                f"{nxt_first['pid']}.continues_from_prev={from_prev}"
            )
        elif not to_next and not from_prev:
            # 启发式（跨页漏合并高发形态）：两侧都标 False，但上页末段无句末标点收尾
            # 且下页首段以小写开头 → 疑似同段被硬切。WARNING 级，提请编排者按图复核。
            # 图版页/图文混排页中的 caption 与索引/参考文献章不参与此检查。
            if _is_figure_page(nxt):
                continue
            ch_role = str(chapter.get("role_hint") or "").lower() if isinstance(chapter, dict) else ""
            ch_title = str(chapter.get("title") or "") if isinstance(chapter, dict) else ""
            if ch_role in {"index", "bibliography"} or re.match(
                r"^\s*(?:index\b|索引|bibliography\b|references\b|引用書目|参考文献)", ch_title, re.I
            ):
                continue
            cur_text = (cur_last.get("text") or "").rstrip().rstrip("*_")
            nxt_text = (nxt_first.get("text") or "").lstrip().lstrip("*_")
            if (
                cur_text
                and nxt_text
                and nxt_text[0].islower()
                and cur_text[-1] not in ".!?»…:;\"'）)]"
            ):
                errors.append(
                    f"WARNING: suspected unmerged cross-page paragraph "
                    f"{cur.get('book_page')}→{nxt.get('book_page')}: "
                    f"…'{cur_text[-25:]}' → '{nxt_text[:25]}'… — "
                    f"both continues flags false but text looks continuous; re-check page images"
                )

    # Chapter-wide segmentation. The per-page under-segmentation check is
    # threshold-based (1 paragraph AND >2000 chars AND OCR showing 3+ blocks),
    # which only catches the extreme tail. A worker that simply never segments
    # produces pages of 1700–2000 chars that each slip under the bar while the
    # chapter as a whole is plainly broken — Heidegger ch015 shipped with 34 of
    # 42 pages single-paragraph (28 with OCR evidence of more), and only 4 were
    # blocked. One page at a time this is invisible; in aggregate it is obvious.
    if book_dir and pages:
        seg_total = seg_suspect = 0
        for pd in pages:
            n = len(pd.get("paragraphs", []) or [])
            if n == 0:
                continue
            seg_total += 1
            if n == 1:
                counts = [c for c in (_ocr_block_counts(book_dir, pd.get("book_page")) or []) if c]
                if counts and sorted(counts)[len(counts) // 2] >= 2:
                    seg_suspect += 1
        if seg_total >= 8 and seg_suspect >= 5 and seg_suspect / seg_total >= 0.4:
            errors.append(
                f"BLOCKED: chapter {chapter_id} is under-segmented as a whole — "
                f"{seg_suspect}/{seg_total} pages have a single body paragraph while "
                f"OCR reports 2+ blocks on them. Individually most fall under the "
                f"per-page threshold, so they pass one by one. Re-run the chapter's "
                f"body with explicit paragraph-boundary instructions, or add "
                f"'chapter_segmentation_waived' to notes issues if the chapter really "
                f"is one paragraph per page."
            )

    # Chapter-edge: first paragraph of first page, last paragraph of last page.
    # `pages` drops entries that failed per-page validation, so its ends are the
    # chapter's true edges only when both edge pages validated. Otherwise this
    # silently inspects a neighbour: ch020 p312 failed on an unregistered marker,
    # pages[-1] slid back to p311, and the gate invented a "chapter does not end
    # closed" blocker. The same slide can hide a real one — an unclosed final page
    # excluded from the list leaves a closed neighbour to pass in its place — so
    # report the edge as indeterminate rather than judging the wrong page.
    edge_ok = (body_edge_slots
               and body_edge_slots[0] is not None and body_edge_slots[-1] is not None)
    if pages and not edge_ok:
        errors.append(
            f"WARNING: chapter {chapter_id} edge continuity not checked — an edge page "
            f"failed per-page validation, so the chapter's true first/last page is not "
            f"available. Fix the page errors above and re-run; do not read the absence "
            f"of an edge blocker as a pass."
        )
    if pages and edge_ok:
        is_collection = document_type in ("collection", "paper", "mixed")
        first_non_empty = next((p for p in pages if p.get("paragraphs")), None)
        last_non_empty = next((p for p in reversed(pages) if p.get("paragraphs")), None)
        first_paras = first_non_empty.get("paragraphs", []) if first_non_empty else []
        if first_paras and first_paras[0].get("continues_from_prev") and not is_collection:
            errors.append(
                f"BLOCKED: chapter {chapter_id} first paragraph has "
                f"continues_from_prev=true. A chapter must start with a fresh "
                f"paragraph (chapters.json defines the chapter cut)."
            )
        last_paras = last_non_empty.get("paragraphs", []) if last_non_empty else []
        if last_paras and last_paras[-1].get("continues_to_next") and not is_collection:
            errors.append(
                f"BLOCKED: chapter {chapter_id} last paragraph has "
                f"continues_to_next=true. A chapter must end with a closed "
                f"paragraph."
            )

    # 4. Body↔notes anchor alignment (only run when both sides are valid)
    if pages and notes_data is not None:
        errors.extend(_check_anchor_alignment(
            pages, notes_data, chapter_id, note_numbering=note_numbering,
            book_dir=book_dir))

    # OCR/vision differences require occurrence-level independent adjudication.
    try:
        errors.extend(review_errors(review_chapter(book_dir, chapter_id)))
    except Exception as e:
        errors.append(f"BLOCKED: marker_review failed ({type(e).__name__}: {e})")

    # 6. Transition-page detector
    if notes_data:
        note_source_pages = {
            d.get("source_page")
            for d in notes_data.get("definitions", [])
            if d.get("source_page")
        }
        note_pages_start = np_[0] if np_ else None
        for pd in body_pages_data:
            if pd is None:
                continue
            bp = pd.get("book_page")
            if bp in note_range and bp in note_source_pages:
                regions = set(pd.get("regions", []))
                has_body = "body" in regions
                has_note_region = bool(
                    regions & {"endnotes", "footnote_def", "fn_separator", "editorial_note"}
                )
                # note_pages[0] may be a legitimate transition page: body on top,
                # notes at the bottom. As long as both sides are present, accept it.
                if bp == note_pages_start and has_body and has_note_region:
                    continue
                if not has_note_region:
                    errors.append(
                        f"BLOCKED: page {bp} is inside note_pages but regions={sorted(regions)} "
                        f"lack endnotes/footnote_def/fn_separator/editorial_note; "
                        f"definitions exist with source_page={bp}. "
                        f"Likely transition page misclassified. Re-run body page {bp}."
                    )

    # 7. Content-gap detector (merged / skipped paragraph)
    # Operate only on continuable paragraphs and skip figure pages, which may
    # legitimately interrupt a body paragraph (the continuation resumes after
    # the plate page).
    for i in range(len(pages) - 1):
        nxt = pages[i + 1]
        if nxt.get("book_page") != (pages[i].get("book_page") or 0) + 1:
            continue
        if _is_figure_page(nxt):
            continue
        cur_last = _last_continuable_para(pages[i])
        nxt_first = _first_continuable_para(nxt)
        if cur_last is None or nxt_first is None:
            continue
        if cur_last.get("continues_to_next") or nxt_first.get("continues_from_prev"):
            continue
        ct = (cur_last.get("text") or "").rstrip().rstrip("*_")
        nt = (nxt_first.get("text") or "").lstrip().lstrip("*_")
        if not ct or not nt:
            continue
        if _is_closed_publication_metadata(cur_last):
            continue
        is_index_chapter = (
            str(chapter.get("role_hint") or "").lower() == "index"
            or bool(re.match(r"^\s*(?:index\b|索引)", str(chapter.get("title") or ""), re.I))
        )
        if is_index_chapter:
            continue
        # Terminal punctuation incl. CJK sentence-final marks (classical
        # Chinese quotes may end a paragraph; unpunctuated CJK endings like
        # 也 still fall through to the overlap test / waiver below).
        if ct[-1] in ".!?»…:;\"'）)]。！？；：”’」』】》":
            continue
        # Waiver channel (same convention as similarity_waived/volume_waived):
        # orchestrator confirms the boundary against dual-OCR/spotcheck and
        # records "gap_waived: <evidence>" in either page's metadata.issues.
        gap_waived = any(
            isinstance(i, str) and i.startswith("gap_waived:")
            for pg in (pages[i], nxt)
            for i in (pg.get("metadata") or {}).get("issues", [])
        )
        if gap_waived:
            continue
        # cur_last ends mid-sentence and is not explicitly continued
        # If next page does not contain the tail, flag a possible gap.
        if ct[-60:] not in nt and nt[:60] not in ct:
            errors.append(
                f"SUSPICIOUS: possible skipped/merged paragraph between page "
                f"{pages[i]['book_page']} and {nxt['book_page']}: "
                f"last ends '...{ct[-40:]}', next starts '{nt[:40]}...' "
                f"If boundary is exact (e.g. unpunctuated classical Chinese), "
                f"confirm and add 'gap_waived: <evidence>' to metadata.issues."
            )

    # 8. Write machine-readable action file for repair_chapter.py
    action_pages = set()
    valid_action_pages = set(range(start_page, end_page + 1)) | set(note_range)
    for e in errors:
        if "marker_review" in e:
            continue
        if "BLOCKED" not in e and "SUSPICIOUS" not in e:
            continue
        unquoted = re.sub(r": last ends '.*?(?:If boundary is exact|$)", "", e)
        unquoted = re.sub(r"'[^']*'", "", unquoted)
        for m in re.finditer(r"between page (\d+) and (\d+)", unquoted):
            action_pages.update({int(m.group(1)), int(m.group(2))} & valid_action_pages)
        for m in re.finditer(r"at page (\d+)→(\d+)", unquoted):
            action_pages.update({int(m.group(1)), int(m.group(2))} & valid_action_pages)
        for m in re.finditer(r"(?:page\s+|page_)(\d+)", unquoted):
            try:
                p = int(m.group(1))
                if p in valid_action_pages:
                    action_pages.add(p)
            except ValueError:
                pass
    if action_pages:
        actions_dir = os.path.join(book_dir, "ai_convert", "actions")
        os.makedirs(actions_dir, exist_ok=True)
        action_path = os.path.join(actions_dir, f"chapter_{chapter_id}.json")
        with open(action_path, "w", encoding="utf-8") as f:
            json.dump({
                "chapter_id": chapter_id,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "pages": sorted(action_pages),
                "reasons": [e for e in errors if "BLOCKED" in e or "SUSPICIOUS" in e],
            }, f, ensure_ascii=False, indent=2)
    else:
        # Clean stale action file if previous run left one
        stale = os.path.join(book_dir, "ai_convert", "actions", f"chapter_{chapter_id}.json")
        if os.path.exists(stale):
            os.remove(stale)

    return errors, failed


def _check_anchor_alignment(pages, notes_data, chapter_id, note_numbering=None,
                            book_dir=None):
    """Body markers and notes definitions must match 1-1 by anchor string.

    Also: each non-editor_symbol anchor in body must appear in exactly one
    paragraph (chapter-wide unique), so the assembler can attach notes
    unambiguously. Editor symbol anchors are allowed to repeat across pages
    during transcription (they use per-page prefixes like [^p030_*]); their
    final uniqueness is enforced after the chapter-end resymbol step.

    Heuristic: check "I saw footnotes but didn't transcribe any" failure mode
    (regions says fn_separator + footnote_def exists, but definitions=[]).
    """
    errors = []
    body_anchor_locations = defaultdict(list)  # anchor → [pid…]
    body_anchor_kinds = {}  # anchor → kind
    footnote_def_count_visible = 0
    for page in pages:
        regions = page.get("regions", [])
        if "footnote_def" in regions or "fn_separator" in regions:
            # This page claims to have footnote definitions visible
            # Count paragraph markers on this page to estimate expected defs
            para_markers = sum(len(p.get("markers", [])) for p in page.get("paragraphs", []))
            footnote_def_count_visible += max(para_markers, 1)  # At least 1

    for page in pages:
        for p in page.get("paragraphs", []):
            for m in p.get("markers", []):
                anchor = m["anchor"]
                body_anchor_locations[anchor].append(
                    f"{page.get('book_page')}:{p['pid']}"
                )
                body_anchor_kinds[anchor] = m.get("kind", "")

    body_anchors = set(body_anchor_locations.keys())
    note_anchors = {d["anchor"] for d in notes_data.get("definitions", [])}

    # Heuristic: Model SAW footnote separator line + def area but transcribed ZERO
    # definitions → it ignored them. Force BLOCKED, not just missing anchor warning.
    if footnote_def_count_visible > 0 and len(note_anchors) == 0:
        errors.append(
            f"BLOCKED: Pages declare footnote_def region with ~{footnote_def_count_visible} "
            f"footnote markers in body but notes/chapter_{chapter_id}.json has 0 definitions. "
            "Model likely ignored footnotes area - re-read and extract."
        )
    # Partial capture: saw many markers but few definitions
    elif footnote_def_count_visible >= 2 and len(note_anchors) < footnote_def_count_visible * EXPECTED_FOOTNOTE_MIN_THRESHOLD:
        errors.append(
            f"WARNING: ~{footnote_def_count_visible} footnote markers visible but "
            f"only {len(note_anchors)} definitions captured. Check for missing entries."
        )

    # 1. Every body anchor must have exactly one definition
    for a in sorted(body_anchors - note_anchors):
        locs = ", ".join(body_anchor_locations[a])
        errors.append(
            f"BLOCKED: anchor {a} referenced in body ({locs}) but no definition "
            f"in notes/chapter_{chapter_id}.json"
        )

    # 2. Every notes definition must be referenced in body.
    # Name the likely cause when we can see it: the Worker sometimes leaves the
    # printed superscript as a raw Unicode glyph ("引子⁴⁰") instead of emitting a
    # [^40] anchor + marker object, which reads here as a missing reference and
    # sends the operator hunting for a lost marker that is in fact right there.
    #
    # Waiver channel: "source_marker_missing: [^N] ..." in notes issues[] skips
    # the BLOCKED for anchors confirmed missing from the source text (editor
    # error in the original book, not a transcription error).
    source_missing = set()
    for i in (notes_data or {}).get("issues", []):
        if isinstance(i, str) and i.startswith("source_marker_missing:"):
            source_missing.update(re.findall(r"\[\^[^\]]+\]", i))
    unnum_editor_anchors = {
        d.get("anchor")
        for d in (notes_data or {}).get("definitions", [])
        if isinstance(d, dict)
        and d.get("kind") == "editor_symbol"
        and d.get("displayed_number", "") == ""
        and "unnum" in d.get("anchor", "")
    }
    _SUP = {"0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
            "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹"}
    for a in sorted(note_anchors - body_anchors):
        if a in source_missing or a in unnum_editor_anchors:
            continue
        hint = ""
        digits = re.sub(r"\D", "", a)
        if digits:
            glyph = "".join(_SUP.get(c, c) for c in digits)
            for page in pages:
                for p in page.get("paragraphs", []):
                    if glyph in p.get("text", ""):
                        hint = (f" — found the raw superscript '{glyph}' in "
                                f"{page.get('book_page')}:{p['pid']} text; the Worker kept the "
                                f"printed glyph instead of emitting the {a} anchor. Mechanical "
                                f"fix: replace it with {a} and add the marker object.")
                        break
                if hint:
                    break
        errors.append(
            f"BLOCKED: anchor {a} defined in notes but never referenced in body{hint}"
        )

    # 3. Each non-editor_symbol body anchor must be unique chapter-wide.
    # Editor symbol anchors use per-page prefixes during transcription and are
    # resequenced to unique canonical anchors after resymbol_chapter.py.
    # Genuine source-book duplicate printed numbers may be waived via
    # "duplicate_anchor_waived: [^N] <evidence>" ONLY when marker_review has
    # independently visually confirmed all occurrence pages with zero conflicts.
    dup_waived = set()
    for it in (notes_data or {}).get("issues", []) or []:
        if isinstance(it, str) and it.startswith("duplicate_anchor_waived:"):
            dup_waived.update(re.findall(r"\[\^[^\]]+\]", it))
    confirmed_dup_pages = set()
    if dup_waived and book_dir:
        try:
            mr = review_chapter(book_dir, chapter_id, persist=False)
            if mr.get("status") == "clear" and not mr.get("conflicts"):
                confirmed_dup_pages = set(mr.get("visually_confirmed_pages") or [])
        except Exception:
            confirmed_dup_pages = set()
    for a, locs in body_anchor_locations.items():
        if body_anchor_kinds.get(a) == "editor_symbol":
            continue
        if len(locs) > 1:
            loc_pages = {int(l.split(":", 1)[0]) for l in locs if l.split(":", 1)[0].isdigit()}
            if a in dup_waived and loc_pages and loc_pages <= confirmed_dup_pages:
                continue
            errors.append(
                f"BLOCKED: anchor {a} appears in {len(locs)} paragraphs "
                f"({', '.join(locs)}). Anchors must be chapter-wide unique."
            )

    # 4. Contiguity of within-chapter note numbering. When a footnote is dropped
    # by BOTH body (no marker) and notes (no definition), checks 1-2 stay silent
    # — exactly how 民困愁城 ch001 lost notes 9/16/17 (both OCR engines merge the
    # page-bottom footnote into body text and drop the superscript, so the vision
    # worker had no ground-truth backstop). Any scheme that numbers notes as a
    # contiguous run within a chapter (book-wide continuous, or per-chapter
    # restarting at 1) makes an interior gap in the observed numbers a dropped
    # footnote. per_page uses page-prefixed anchors (not plain [^N]) so it is
    # excluded. Waive a genuine source gap by adding "note_gap_waived: N" to
    # notes top-level "issues".
    if note_numbering in ("continuous", "per_chapter", "per_chapter_sequential"):
        nums = sorted(
            int(m.group(1))
            for m in (re.fullmatch(r"\[\^(\d+)\]", a)
                      for a in (body_anchors | note_anchors))
            if m
        )
        if len(nums) >= 2:
            waived = set()
            for it in notes_data.get("issues", []) or []:
                if isinstance(it, str) and it.startswith("note_gap_waived:"):
                    waived.update(int(n) for n in re.findall(r"\d+", it))
            missing = [n for n in range(nums[0], nums[-1] + 1)
                       if n not in nums and n not in waived]
            if missing:
                anchors = ", ".join(f"[^{n}]" for n in missing)
                # Dozens of consecutive "missing" numbers are not dozens of dropped
                # footnotes — it is almost always ONE spurious anchor holding the
                # observed range open. ch007: a parenthesised citation "（24）" was
                # transcribed as [^24] while the chapter really runs 79–98, which
                # made 54 numbers look missing. Point at the outlier first.
                hint = ""
                if len(missing) >= 10:
                    edge = ("[^%d]" % nums[0] if missing[0] == nums[0] + 1 else
                            "[^%d]" % nums[-1] if missing[-1] == nums[-1] - 1 else "")
                    hint = (f" ⚠ {len(missing)} consecutive numbers missing is far more "
                            f"likely ONE spurious anchor than {len(missing)} dropped notes")
                    hint += (f" — check {edge} first: a parenthesised citation like （24）"
                             f" or a cross-reference 參見註腳N transcribed as an anchor "
                             f"does exactly this." if edge else ".")
                errors.append(
                    f"BLOCKED: continuous note numbering has interior gap(s): "
                    f"{anchors} absent from BOTH body and notes (observed "
                    f"[^{nums[0]}]…[^{nums[-1]}]). Likely dropped footnote(s) — "
                    f"re-dispatch the page(s) via worker_call.py, or if genuinely "
                    f"absent in the source add 'note_gap_waived: N' to notes issues."
                    + hint
                )

        # 5. The chapter *seam*. Under book-wide continuous numbering the run does
        # not restart, so a note dropped right at a chapter boundary leaves no
        # interior gap in either neighbour and check 4 stays silent in both.
        # 民困愁城 note 212 went missing exactly this way: ch021 ended at 211,
        # ch022 began at 213, both chapters verified clean, and the definition sat
        # misclassified as body across p321/p322 until a continuity mismatch two
        # pages later happened to expose it. Compare against the previous
        # chapter's high-water mark to close the seam.
        if note_numbering == "continuous" and nums and book_dir:
            prev_max = _prev_chapter_max_note(book_dir, chapter_id)
            if prev_max is not None and nums[0] > prev_max + 1:
                gap = ", ".join(f"[^{n}]" for n in range(prev_max + 1, nums[0]))
                errors.append(
                    f"BLOCKED: note numbering gap at the chapter seam: {gap} absent "
                    f"from both this chapter and the previous one (previous chapter "
                    f"ends at [^{prev_max}], this one starts at [^{nums[0]}]). "
                    f"Per-chapter contiguity cannot see this — check the first pages "
                    f"of this chapter for a footnote transcribed as body, or add "
                    f"'note_gap_waived: N' if genuinely absent in the source."
                )

    return errors


def _prev_chapter_max_note(book_dir, chapter_id):
    """Highest note number defined in the numerically-previous chapter, or None."""
    try:
        cur = int(re.sub(r"\D", "", str(chapter_id)))
    except (TypeError, ValueError):
        return None
    notes_dir = os.path.join(book_dir, "ai_convert", "edits", "notes")
    for prev in range(cur - 1, 0, -1):
        path = os.path.join(notes_dir, f"chapter_{prev:03d}.json")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return None
        nums = [int(m.group(1))
                for m in (re.fullmatch(r"\[\^(\d+)\]", d.get("anchor", ""))
                          for d in data.get("definitions", []))
                if m]
        if nums:
            return max(nums)
        # A chapter with no numbered notes is transparent: keep walking back.
    return None


def verify_all(book_dir):
    """Verify every chapter in the book."""
    errors = []
    total_failed = 0
    chapters_path = os.path.join(book_dir, "ai_convert", "chapters.json")
    if not os.path.exists(chapters_path):
        return [f"BLOCKED: chapters.json not found at {chapters_path}"], 1
    with open(chapters_path, encoding="utf-8") as f:
        chapters = json.load(f)
    for c in chapters:
        cid = c.get("id")
        if not cid:
            continue
        errs, failed = verify_chapter(book_dir, cid)
        for e in errs:
            errors.append(f"[{cid}] {e}")
        total_failed += failed
    return errors, total_failed


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Per-page / per-chapter v2 JSON validation")
    ap.add_argument("path", help="JSON file path, or book_dir if --chapter/--all")
    ap.add_argument("--notes", action="store_true",
                    help="path argument is a chapter notes JSON")
    ap.add_argument("--chapter", help="Verify entire chapter (path = book_dir)")
    ap.add_argument("--all", action="store_true",
                    help="Verify entire book (path = book_dir)")
    args = ap.parse_args()

    if not HAS_JSONSCHEMA:
        print("⚠ jsonschema not installed; pip install jsonschema", file=sys.stderr)

    if args.chapter:
        errors, failed = verify_chapter(args.path, args.chapter)
    elif args.all:
        errors, failed = verify_all(args.path)
    elif args.notes:
        ok, errors = verify_chapter_notes(args.path)
        failed = 0 if ok else 1
    else:
        ok, errors = verify_body_page(args.path)
        failed = 0 if ok else 1

    warnings = [e for e in errors if e.startswith("WARNING") or "WARNING" in e[:30]]
    blocks = [e for e in errors if e not in warnings]

    for w in warnings:
        print(f"⚠ {w}", file=sys.stderr)

    if blocks:
        print(f"\n{'=' * 60}", file=sys.stderr)
        print("  VERIFICATION FAILED — fix before continuing", file=sys.stderr)
        print(f"{'=' * 60}", file=sys.stderr)
        for b in blocks:
            print(f"  ✗ {b}", file=sys.stderr)
        sys.exit(1)

    if args.chapter or args.all:
        print(f"✓ All checks passed ({failed} failure(s))")
    else:
        print(f"✓ {os.path.basename(args.path)} passed verification")
    sys.exit(0)


if __name__ == "__main__":
    main()
