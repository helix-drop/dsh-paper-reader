#!/usr/bin/env python3
"""Direct API Worker — replaces sub-agent dispatch for P3 transcription.

Calls the task-scoped DSH Harness model service. Provider/model choices,
credentials and transport belong to the live Harness catalog. Launch through
the reading plugin; there is no standalone vendor model table.
"""

import argparse
import base64
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.request
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
PHASE3_FILE = SKILL_DIR / "phases" / "phase3_transcription.md"

import sys as _sys
if str(SCRIPT_DIR) not in _sys.path:
    _sys.path.insert(0, str(SCRIPT_DIR))
from page_json_schema import normalize_body_page  # noqa: E402
from marker_evidence import (load_hints, normalize_hints, format_hints, missing_hints,
                             REVIEW_FLAGS, file_hash)

# The reading plugin supplies a task-scoped Harness transport. No model aliases,
# vendor endpoints or credentials are selected by this worker.
from harness_worker import CatalogProviders, known_provider, get_provider_config
import harness_worker
PROVIDERS = CatalogProviders()
DEFAULT_PROVIDER = os.environ.get('DSH_SELECTED_PROVIDER', '')
FALLBACK_PROVIDER = ''  # Only the task controller may select an approved fallback.
MODERATION_RE = re.compile(r"SensitiveContentDetected|content.{0,20}moderation", re.I)


def _is_fallback(cfg):
    return False  # No worker-owned fallback provider.
MAX_RETRIES = 3
RETRY_BACKOFF = [5, 15, 30]
# Wall-clock cap per attempt, as a multiple of the socket timeout. Generous
# enough that a genuinely slow generation still finishes, tight enough that a
# wedged socket cannot eat the whole budget three times over.
_ATTEMPT_DEADLINE_FACTOR = 1.5
_NET_FAILURES_BEFORE_FALLBACK = 2
BATCH_SIZE = 3
# Dense note pages + thinking models can exceed 300s of generation;
# override per-run via WORKER_REQUEST_TIMEOUT when a batch times out.
REQUEST_TIMEOUT = int(os.environ.get("WORKER_REQUEST_TIMEOUT", "600"))


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_image_b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def image_path(book_dir, page_num):
    return Path(book_dir) / "ai_convert" / "page_images" / f"page_{page_num:03d}.png"


def load_raw_pages(book_dir):
    """Return {bookPage(int): markdown_text} from raw_pages.json."""
    rp = Path(book_dir) / "raw_pages.json"
    if not rp.exists():
        return {}
    with open(rp) as f:
        data = json.load(f)
    return {int(p["bookPage"]): p.get("markdown", "") for p in data["pages"]}


def load_chapters(book_dir):
    cp = Path(book_dir) / "ai_convert" / "chapters.json"
    if not cp.exists():
        return []
    with open(cp) as f:
        return json.load(f)


def load_book_analysis(book_dir):
    ba = Path(book_dir) / "ai_convert" / "book_analysis.json"
    if not ba.exists():
        return {}
    with open(ba) as f:
        return json.load(f)


def load_prescan(book_dir, chapter_id, note_location=None):
    return load_hints(book_dir, chapter_id, note_location)


def load_prev_tail(book_dir, prev_page, ocr_map=None):
    """Load last paragraph info from the previous page's body JSON.

    In parallel mode the previous page may not be transcribed yet; fall back
    to the previous page's OCR tail — a deterministic offline hint that is
    strictly more informative than "无衔接信息" for the batch-first-page
    continuity rule (the worker still decides by the image's indentation).
    """
    if prev_page is None:
        return "章首，无衔接"
    bp = Path(book_dir) / "ai_convert" / "edits" / "body" / f"page_{prev_page:03d}.json"
    if not bp.exists():
        if ocr_map:
            tail = " ".join((ocr_map.get(prev_page) or "").split())[-200:]
            if tail:
                return (f'(OCR 参考，未经视觉核对——上一页尚未转写) '
                        f'上一页 OCR 末尾="…{tail}"')
        return f"page_{prev_page:03d}.json 不存在，无衔接信息"
    with open(bp) as f:
        data = json.load(f)
    paras = data.get("paragraphs", [])
    if not paras:
        return f"page {prev_page} paragraphs 为空"
    last = paras[-1]
    text = last.get("text", "")
    tail = text[-30:] if len(text) > 30 else text
    ctn = last.get("continues_to_next", False)
    return f'text="...{tail}", continues_to_next={ctn}'


# ---------------------------------------------------------------------------
# B面 spec extraction
# ---------------------------------------------------------------------------

def extract_spec(spec_name):
    """Extract B面 spec block from phase3_transcription.md."""
    begin = f"<<<{spec_name} BEGIN>>>"
    end = f"<<<{spec_name} END>>>"
    with open(PHASE3_FILE) as f:
        content = f.read()
    i = content.find(begin)
    j = content.find(end)
    if i < 0 or j < 0:
        raise RuntimeError(f"Cannot find {spec_name} in {PHASE3_FILE}")
    raw = content[i + len(begin):j].strip()
    if spec_name == "WORKER_SPEC_P3_BODY":
        raw = re.sub(r"^#{2,4}[^\n]*段落边界计数[^\n]*\n.*?(?=^#{2,4} |\Z)", "", raw, flags=re.M | re.S)
        raw = re.sub(r'^[ \t]*"paragraph_summary"\s*:\s*\{[^}]*\},?\n?', '', raw, flags=re.M)
        raw += "\nparagraph_summary 由程序计算，输出时省略；正确保留各段 continues_from_prev 和 continues_to_next。"
    return adapt_for_api(raw)


def adapt_for_api(spec):
    """B面 P3 spec is authored API-native (no file/tool instructions to strip).

    Kept as an explicit seam: if sub-agent-only wording ever reappears in the
    spec, strip it here rather than in the prompt builders.
    """
    return spec.strip()


def filter_spec_blocks(spec, note_location=None, has_hints=False,
                       writing_direction=None, language=None):
    """Deterministic spec-block routing — NOT summarizing or rewriting.

    B面 blocks wrapped in <<<SPEC_IF <cond> BEGIN>>> … <<<SPEC_IF END>>> are
    included verbatim when their precondition applies to this call and dropped
    when it provably does not (e.g. 同页封闭约束 only exists for
    per_page_bottom books; hints usage rules only when hints are attached;
    vertical-book layout rules only for writing_direction=vertical).
    Unknown conditions and unknown field values are kept — fail-safe toward
    more instructions.
    """
    pat = re.compile(r"<<<SPEC_IF ([a-z_]+) BEGIN>>>\n?(.*?)<<<SPEC_IF END>>>\n?",
                     re.DOTALL)

    ENDNOTE_LOCATIONS = {"chapter_end_notes", "book_end_notes", "mixed"}

    def rep(m):
        cond, body = m.group(1), m.group(2)
        if cond == "per_page_bottom":
            # Fail-safe direction: only drop when note_location is a KNOWN
            # endnote value; None/unknown/misspelled → keep the block.
            return "" if note_location in ENDNOTE_LOCATIONS else body
        if cond == "hints":
            return body if has_hints else ""
        if cond == "vertical":
            # Drop only when the book is KNOWN to be non-vertical.
            return "" if (writing_direction and writing_direction != "vertical") else body
        if cond == "cjk":
            # Drop only when the book is KNOWN to be non-CJK.
            return "" if (language and language != "zh") else body
        return body

    return pat.sub(rep, spec)


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

OUTPUT_FORMAT_BODY = """
## 输出要求（严格遵守）

仅输出一个 JSON 对象——**紧凑格式，无缩进、无多余空白**（省输出 token）。
不要输出任何其他文字、解释或 markdown 代码块标记。

顶层信封结构（每页对象的字段规则、markers 规则与完整页示例见上方规格的
v2 body schema 完整示例与端到端范例；只判断各段的内容和跨页衔接，
不要输出 paragraph_summary，程序会从 paragraphs[] 计算）：

{"body_pages":[{…每页一个完整 body page 对象…}],"notes_definitions":[{…本批各页页底可见的全部注释定义…}]}

- `regions` 精确枚举：blank, paratext, header, body, subheading, blockquote, poetry,
  table, figure, fn_separator, footnote_def, editorial_note, endnotes, footer。
  整页或半页注释列表用 `endnotes`，不要用 `note`。
  文档首尾整页纯出版/宣传/版权/丛书/作者他书/期刊平台说明页可用 `regions: ["paratext"]`、
  `paragraphs: []` 并在 `metadata.issues` 写 `"paratext_omitted: <类型简述>"` 跳过；
  正文、摘要、前言、致谢、目录、索引与参考文献绝不可跳过。
- paragraphs[] 中 `kind` 枚举：body, subheading_h2, subheading_h3, blockquote,
  poetry, abstract, figure_caption。图版 caption 必须用 `figure_caption`（这是
  **段落 kind**，不是 region）；`regions` 里插图区域只写 `figure`，不要写
  `figure_caption`。图版 caption 不参与跨页正文连续；图版页前后的正文段
  `continues_to_next` / `continues_from_prev` 均置 false。
- `body_pages`：每页必须是数组中一个独立对象，`book_page` 用 PDF 页号。
- `notes_definitions`（顶层数组）**必须始终存在**：普通 body 页 → `[]`；
  transition 页 / 脚注页 → 该页底部全部可见定义，每条含 `anchor`、`kind`、
  `displayed_number`、`text`、`source_page`（当前 PDF 页号）、`anchor_page: null`。
  定义由编排者脚本落盘，你不写文件。
"""

OUTPUT_FORMAT_NOTES = """
## 输出要求（严格遵守）

仅输出一个 JSON 对象——**紧凑格式，无缩进、无多余空白**（省输出 token）。
不要输出任何其他文字、解释或 markdown 代码块标记。
格式：
{
  "definitions": [
    {
      "anchor": "[^N]",
      "kind": "endnote_num",
      "displayed_number": "N",
      "text": "定义全文，逐字完整转写...",
      "source_page": <int>,
      "anchor_page": null
    }
  ],
  "issues": ["page 352 mid-page: numbering reset to 1"]
}

按页面上印刷编号顺序输出，一条不漏、一字不改。
`issues` 仅在有需要报告的情况（如章边界、整页无法读取）时填写，否则输出空数组。
"""

# ---------------------------------------------------------------------------
# Post-transcription auditor + OCR fallback
# ---------------------------------------------------------------------------

TRUNCATION_WORDS = {
    # prepositions / conjunctions / relative words
    "comme", "de", "et", "que", "qui", "dont", "où", "pour", "par", "avec",
    "sans", "sur", "sous", "dans", "en", "mais", "ou", "ni", "car", "ne",
    # articles / determiners
    "un", "une", "le", "la", "les", "du", "des", "au", "aux", "ce", "cette",
    "ces", "mon", "ton", "son", "ma", "ta", "sa", "notre", "votre", "leur",
    "mes", "tes", "ses", "nos", "vos", "leurs", "quel", "quelle", "quels",
    "quelles", "tout", "toute", "tous", "toutes",
    # common adjectives that are almost always followed by a noun
    "grand", "grande", "grands", "grandes", "petit", "petite", "petits", "petites",
    "nouveau", "nouvelle", "nouveaux", "nouvelles", "autre", "autres", "même",
    "mêmes", "tel", "telle", "tels", "telles", "bon", "bonne", "bons", "bonnes",
    # demonstrative / interrogative
    "celui", "celle", "ceux", "celles", "quoi",
}


# Whole-book OCR sources parse in ~10ms/2MB, but re-parsing them for every
# audited page multiplies needlessly — cache per book_dir for the process
# lifetime (chapter-splitting the OCR files was considered and rejected:
# no measurable gain at this scale, and it would add chapters.json-drift
# consistency risk).
_OCR_TEXT_CACHE = {}


def _best_ocr_text_for_page(book_dir, page_num):
    """Return the longest OCR markdown text available for a page (cached)."""
    key = os.path.abspath(book_dir)
    if key not in _OCR_TEXT_CACHE:
        maps = []
        for fname in ("raw_pages_mineru.json", "raw_pages.json", "raw_pages_paddle.json"):
            cp = Path(book_dir) / fname
            if not cp.exists():
                continue
            try:
                with open(cp, encoding="utf-8") as f:
                    data = json.load(f)
                pages = data.get("pages", data if isinstance(data, list) else [])
                maps.append({int(p.get("bookPage", 0)): (p.get("markdown", "") or "")
                             for p in pages if p.get("bookPage") is not None})
            except Exception:
                continue
        _OCR_TEXT_CACHE[key] = maps
    best = ""
    for m in _OCR_TEXT_CACHE[key]:
        text = m.get(page_num, "")
        if len(text) > len(best):
            best = text
    return best


def _is_sentence_terminator(char):
    return char in ".!?»…:;"


def _last_word(text):
    """Return the last word of text, stripped of trailing punctuation."""
    text = text.rstrip()
    text = re.sub(r"[^\wà-ÿœæ']+$", "", text, flags=re.IGNORECASE)
    parts = text.split()
    return parts[-1].lower() if parts else ""


def _is_likely_truncated(text):
    """Heuristic: text ends without a sentence terminator and looks cut off."""
    if not text:
        return False
    text = text.rstrip()
    if _is_sentence_terminator(text[-1]):
        return False
    # Explicit ellipsis / hyphen truncation
    if text.endswith("...") or text.endswith("…") or text.endswith("-"):
        return True
    word = _last_word(text)
    # Known continuation words (prepositions, conjunctions, determiners)
    if word in TRUNCATION_WORDS:
        return True
    return False


def _audit_truncation(page_data, is_last_page_of_chapter=False):
    """Detect paragraphs that end mid-sentence or mid-word.

    For the last page of a chapter, the final paragraph must end cleanly.
    For other pages, we only flag when the paragraph is marked as closed
    (continues_to_next=false) but the text looks truncated.
    """
    paras = page_data.get("paragraphs", [])
    if not paras:
        return False
    last = paras[-1]
    text = last.get("text", "").rstrip()
    if not text:
        return False

    # Paragraph explicitly continues to next page -> not truncated, regardless of ending
    if last.get("continues_to_next", False):
        return False

    # Last page of chapter: must end with sentence terminator
    if is_last_page_of_chapter:
        if _is_sentence_terminator(text[-1]):
            return False
        return True

    return _is_likely_truncated(text)


def _audit_marker_completeness(page_data, prescan_hints):
    return bool(missing_hints(page_data, prescan_hints))


def _audit_transition_page(page_data, chapter):
    """Detect transition-page anomalies around note_pages[0].

    Two failure modes:
    1. The page just before note_pages[0] actually contains endnote content
       (the notes started one page early).
    2. note_pages[0] itself is not a proper transition page: it should have
       both body content (top) and note regions (bottom). If either side is
       missing, the chapter note-page boundary may be wrong.
    """
    note_pages = chapter.get("note_pages")
    if not isinstance(note_pages, (list, tuple)) or len(note_pages) != 2:
        return False
    page_num = page_data.get("book_page")
    regions = set(page_data.get("regions", []))
    note_regions = {"endnotes", "footnote_def", "fn_separator"}

    # Case 1: page immediately preceding the notes still looks like notes
    if page_num == note_pages[0] - 1:
        if regions & note_regions:
            return False  # already marked as notes, OK
        text = " ".join(p.get("text", "") for p in page_data.get("paragraphs", []))
        clues = ["fin du manuscrit", "manuscrit", "(six feuillets", "feuillets non paginés"]
        return any(c in text.lower() for c in clues)

    # Case 2: note_pages[0] itself should be a transition / mixed page
    if page_num == note_pages[0]:
        has_body = "body" in regions
        has_notes = bool(regions & note_regions)
        if has_body and has_notes:
            return False  # proper transition page
        if not has_body:
            return True  # note_pages[0] has no body -> likely pure notes, boundary may be off
        if not has_notes:
            return True  # note_pages[0] has body but no note regions -> may be misclassified
    return False


def _min_ocr_len_for_page(book_dir, page_num):
    """Smallest non-trivial OCR text length across sources for a page.

    Coverage denominators must use the LEANEST source: sources like MineRU
    embed the footnote block in markdown, so on footnote-heavy books the
    longest source inflates the denominator and flags perfect body-only
    transcriptions as low_coverage (observed live: vision/paddle-body = 1.01
    got rebuilt). Paddle keeps footnotes in a separate field → its markdown is
    the body-only baseline.
    """
    key = os.path.abspath(book_dir)
    _best_ocr_text_for_page(book_dir, page_num)  # ensure cache is populated
    lens = [len(m.get(page_num, "")) for m in _OCR_TEXT_CACHE.get(key, [])]
    lens = [n for n in lens if n >= 400]
    return min(lens) if lens else 0


def _audit_coverage(page_data, book_dir, chapter_id=None):
    """Detect pages whose transcription is much shorter than OCR (body-only
    leanest-source denominator; see _min_ocr_len_for_page)."""
    from verify_page_json import has_paratext_omission, paratext_position_allowed_single_page
    if has_paratext_omission(page_data):
        cid = chapter_id if chapter_id is not None else page_data.get("chapter_id")
        if paratext_position_allowed_single_page(page_data, book_dir, cid)[0]:
            return False
    page_num = page_data.get("book_page")
    min_len = _min_ocr_len_for_page(book_dir, page_num)
    if min_len < 400:
        return False
    conv_len = sum(len(p.get("text", "")) for p in page_data.get("paragraphs", []))
    return conv_len < min_len * 0.55


def _audit_severe_under_segmentation(page_data, book_dir):
    """Detect a whole page crammed into a single paragraph (severe merge).

    Uses the same multi-source OCR block counting as verify_page_json so the
    auditor and the verifier can never disagree about the same page.
    """
    body_paras = [p for p in page_data.get("paragraphs", []) if p.get("kind") == "body"]
    if len(body_paras) != 1:
        return False
    total_len = len(body_paras[0].get("text", ""))
    # Threshold: very long single paragraph
    if total_len < 2000:
        return False
    from verify_page_json import _ocr_block_counts
    counts = _ocr_block_counts(book_dir, page_data.get("book_page", 0))
    return bool(counts) and max(counts) >= 3


def _audit_missing_bottom_defs(page_data, note_location, note_range):
    """Page declares a footnote/editorial-note region but returned no
    definitions. For per_page_bottom books (and editorial notes on any body
    page) the definitions belong to the BODY pass itself — the fix is a body
    vision retry on the same page, never an endnotes-spec NOTES call."""
    regions = set(page_data.get("regions", []))
    if not regions & {"footnote_def", "editorial_note"}:
        return False
    if page_data.get("book_page") in note_range and note_location != "per_page_bottom":
        return False  # endnote-book transition page: NOTES delegate handles it
    return not page_data.get("notes_definitions")


def _summary_mismatch(page_data):
    """paragraph_summary arithmetic inconsistency (same rules as verify,
    including the legal single-spanning-paragraph exception). Observed at
    ~8% of pages in production — worth a retry+derive channel instead of a
    manual orchestrator fix each time."""
    ps = page_data.get("paragraph_summary")
    paras = page_data.get("paragraphs", [])
    if ps is None or not paras:
        return False
    cfp = bool(ps.get("continues_from_prev"))
    ctn = bool(ps.get("continues_to_next"))
    complete = ps.get("complete_paragraph_count", 0)
    expected = complete + int(cfp) + int(ctn)
    single_spanning = cfp and ctn and complete == 0 and len(paras) == 1
    if len(paras) != expected and not single_spanning:
        return True
    if bool(paras[0].get("continues_from_prev")) != cfp:
        return True
    if bool(paras[-1].get("continues_to_next")) != ctn:
        return True
    return False


def _audit_body_page(page_data, prescan_hints, chapter, book_dir,
                     is_last_page_of_chapter=False, note_location=None,
                     note_range=frozenset()):
    """Return a list of issue strings for a body page; empty = OK."""
    issues = []
    if _audit_truncation(page_data, is_last_page_of_chapter):
        issues.append("truncated_last_paragraph")
    if _audit_marker_completeness(page_data, prescan_hints):
        issues.append("marker_review_required")
    if any("hint_not_confirmed" in str(i) or "not located in body" in str(i)
           for i in page_data.get("metadata", {}).get("issues", [])):
        if "marker_review_required" not in issues:
            issues.append("marker_review_required")
    if "marker_review_required" in issues:
        from marker_evidence import load_observation, occurrences, compare_observation, read_json
        try:
            observation = load_observation(book_dir, page_data["book_page"])
            if observation and observation["observation"]["complete"]:
                notes = read_json(Path(book_dir) / "ai_convert/edits/notes" /
                                  f"chapter_{page_data.get('chapter_id')}.json", {})
                match = compare_observation(occurrences(page_data, notes.get("definitions", [])),
                                            observation["observation"])
                if not match["missing"] and not match["extra"]:
                    issues.remove("marker_review_required")
        except (ValueError, KeyError, TypeError, OSError):
            pass  # stale/malformed evidence never clears a review flag
    if _audit_transition_page(page_data, chapter):
        issues.append("suspected_transition_page")
    cid = (chapter or {}).get("id") if isinstance(chapter, dict) else page_data.get("chapter_id")
    from verify_page_json import is_paratext_page, paratext_position_allowed_single_page
    if is_paratext_page(page_data):
        meta_issues = (page_data.get("metadata") or {}).get("issues") or []
        if not meta_issues or not paratext_position_allowed_single_page(page_data, book_dir, cid)[0]:
            issues.append("invalid_paratext_skip")
    if _audit_coverage(page_data, book_dir, chapter_id=cid):
        issues.append("low_coverage")
    if _audit_severe_under_segmentation(page_data, book_dir):
        issues.append("severe_under_segmentation")
    if _audit_missing_bottom_defs(page_data, note_location, note_range):
        issues.append("missing_bottom_definitions")
    if page_data.get("paragraph_summary") is None and page_data.get("paragraphs"):
        issues.append("missing_paragraph_summary")
    elif _summary_mismatch(page_data):
        issues.append("paragraph_summary_mismatch")
    return issues


# Repair notes appended to the prompt on the audit-triggered vision retry:
# tell the Worker exactly what the previous attempt got wrong.
REPAIR_NOTES = {
    "truncated_last_paragraph": (
        "上次转写的末段在句中截断。请对照页面图片核对本页最后一段:"
        "完整转写到本页最后一个字符;若该段确实延续到下一页,"
        "continues_to_next 置 true。"
    ),
    "missing_expected_markers": (
        "上次转写缺少【预期 markers】中的部分 marker。逐条在正文中定位;"
        "缺 marker 的高频根因是宿主句子整句漏转——请核对 marker 前后的"
        "完整句子是否都在,缺句连句补回。"
    ),
    "suspected_transition_page": (
        "本页疑似 transition 页(上半页正文、下半页注释列表)。请按判定"
        "决策树 1.5 分支处理:上半页出 paragraphs[],下半页全部定义放入"
        "notes_definitions。"
    ),
    "low_coverage": (
        "上次转写的字数明显低于 OCR 参考,疑似漏转大段内容或概括改写。"
        "请逐段对照页面图片完整转写:禁止概括、禁止省略、禁止改写。"
    ),
    "invalid_paratext_skip": (
        "上次输出将本页标记为 paratext 跳过,但本页不在允许跳过的文档首尾纯出版/宣传页范围"
        "(或缺少 paratext_omitted 说明)。请对照页面图片逐段完整转写本页全部实质内容。"
    ),
    "severe_under_segmentation": (
        "上次转写把整页并成了一段。请按段首缩进/空行重新划分段落边界,"
        "并如实填写 paragraph_summary。"
    ),
    "missing_bottom_definitions": (
        "本页 regions 声明了脚注/编者注区,但 notes_definitions 是空的。"
        "请从 fn_separator 向下逐行扫描到页面最底部(编者注字号极小、紧贴页缘),"
        "把每条定义(数字编号或 * † ‡ 符号开头)完整收入 notes_definitions,"
        "一条不漏、逐字转写到最后一个字符。"
    ),
    "missing_paragraph_summary": (
        "上次输出缺少 paragraph_summary。请先按图数段落(段首缩进/空行为准),"
        "输出 paragraph_summary(continues_from_prev / continues_to_next / "
        "complete_paragraph_count),且 paragraphs[] 数量必须等于 "
        "complete_paragraph_count + 跨页延续段数。"
    ),
    "paragraph_summary_mismatch": (
        "上次输出的 paragraph_summary 与 paragraphs[] 数量不一致。计数规则:"
        "complete_paragraph_count 只数**起止都在本页内**的段落;承接上页或延续"
        "下页的段落不计入。特例:整页只有一段且首尾都跨页 → complete=0、"
        "paragraphs[] 为 1(不是 2)。请重新按图数清后输出。"
    ),
}


def _derive_paragraph_summary(page_data):
    """Mechanically derive paragraph_summary from paragraphs[] (last-resort
    metadata fix when the worker omitted it twice; segmentation itself is
    independently checked against OCR block counts)."""
    paras = page_data.get("paragraphs", [])
    cfp = bool(paras and paras[0].get("continues_from_prev"))
    ctn = bool(paras and paras[-1].get("continues_to_next"))
    page_data["paragraph_summary"] = {
        "continues_from_prev": cfp,
        "continues_to_next": ctn,
        "complete_paragraph_count": max(0, len(paras) - int(cfp) - int(ctn)),
    }
    page_data.setdefault("metadata", {}).setdefault("issues", []).append(
        "paragraph_summary_derived: worker omitted it twice; derived from "
        "paragraphs[] (segmentation independently cross-checked vs OCR)")


def _pick_crosscheck_provider(provider_cfg):
    raise RuntimeError('DSH_TASK_FALLBACK_REQUIRED: 仅任务配置的兜底链可以选择模型')


def _run_subprocess(cmd, timeout=300):
    import subprocess
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return result.returncode == 0, result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        return False, "TIMEOUT"


def _run_ocr_rebuild(book_dir, chapter_id, page_num, reason):
    script = Path(__file__).resolve().parent / "ocr_rebuild_page.py"
    return _run_subprocess([
        sys.executable, str(script),
        book_dir, chapter_id, str(page_num),
        "--reason", reason,
    ])


def _run_spotcheck(book_dir, chapter_id, page_num, provider=None, model=None):
    script = Path(__file__).resolve().parent / "spotcheck_page.py"
    cmd = [
        sys.executable, str(script),
        book_dir, chapter_id, str(page_num),
        "--provider", provider,
    ]
    if model:
        cmd += ["--model", model]
    return _run_subprocess(cmd)


_SUP_RE = re.compile(r"\$\s*\^\s*\{?\s*\d+\s*\}?\s*\$|[⁰¹²³⁴⁵⁶⁷⁸⁹]|<sup>\s*\d+\s*</sup>")


def _ocr_rebuild_viable(book_dir, page_num):
    """Can this page legitimately be rebuilt from OCR? → (bool, reason).

    ocr_rebuild_page.py works by turning OCR superscripts into [^N] anchors and
    by trusting the engine's footnote separation. On a page-bottom footnote book
    whose OCR carries **neither** (no superscripts anywhere, and empty
    `footnotes`/`fnBlocks`), the rebuild cannot produce a single marker and it
    re-merges the footnote text into the body — i.e. it reproduces the exact
    defect it was invoked to fix. Observed live 2026-07-19 (民困愁城 ch001):
    a rebuild of p37 merged the footnote continuation into body *and dropped the
    page's entire body block*. Endnote books are unaffected (their definitions
    live on separate pages), so the guard is scoped to per_page_bottom.
    """
    ba = load_book_analysis(book_dir)
    if ba.get("note_location") != "per_page_bottom":
        return True, ""
    for src in ("raw_pages_mineru.json", "raw_pages_paddle.json", "raw_pages.json"):
        p = Path(book_dir) / src
        if not p.exists():
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for page in data.get("pages", []):
            if int(page.get("bookPage", -1)) != page_num:
                continue
            if page.get("footnotes") or page.get("fnBlocks"):
                return True, ""
            if _SUP_RE.search(page.get("markdown", "") or ""):
                return True, ""
    return False, (
        "page-bottom footnote book, but this page's OCR has no superscripts and "
        "no separated footnote block — a rebuild would drop every marker and "
        "merge the footnote into the body")


def _apply_fallback_for_pages(book_dir, chapter_id, flagged, provider=None,
                              model=None):
    """For each still-flagged page: OCR rebuild then Worker spot-check.

    Per the OCR 重建协议, this must only be called AFTER a vision retry has
    failed to clear the flag (see _vision_retry_flagged) — never as the first
    response to an audit flag. Pages whose OCR cannot support a rebuild are
    left flagged for the orchestrator (see _ocr_rebuild_viable).
    """
    if not (Path(book_dir) / ".candidate.json").exists():
        from candidate_workflow import create, adopt
        outcomes = {}
        for page_num, reasons in flagged.items():
            if set(reasons) & (REVIEW_FLAGS | {"candidate_pending"}):
                outcomes[page_num] = "marker_review_required"
                continue
            stage = create(book_dir, chapter_id, [page_num])
            result = _apply_fallback_for_pages(str(stage), chapter_id, {page_num: reasons}, provider, model)
            if result.get(page_num) == "repaired":
                accepted, _ = adopt(stage)
                outcomes[page_num] = "repaired" if accepted else "candidate_pending"
            else:
                outcomes[page_num] = result.get(page_num, "candidate_pending")
        return outcomes
    results = {}
    for page_num, reasons in flagged.items():
        reason = ", ".join(reasons)
        if set(reasons) & (REVIEW_FLAGS | {"candidate_pending"}):
            results[page_num] = "marker_review_required"
            continue
        viable, why = _ocr_rebuild_viable(book_dir, page_num)
        if not viable:
            print(f"  [audit] page {page_num} still flagged ({reason}) but OCR "
                  f"rebuild REFUSED: {why}. Leaving flagged — re-dispatch this "
                  f"page visually, or if the footnote text is present in body "
                  f"but misclassified, use reclassify_footnote.py.", file=sys.stderr)
            results[page_num] = "ocr_rebuild_refused"
            continue
        print(f"  [audit] page {page_num} still flagged after vision retry: "
              f"{reason}; running OCR fallback + spotcheck...")
        # Preserve vision sidecar if it exists
        body_path = Path(book_dir) / "ai_convert" / "edits" / "body" / f"page_{page_num:03d}.json"
        vision_path = body_path.with_suffix(".json.vision")
        if body_path.exists() and not vision_path.exists():
            try:
                existing = json.load(open(body_path, encoding="utf-8"))
                if existing.get("mode") == "vision":
                    with open(vision_path, "w", encoding="utf-8") as f:
                        json.dump(existing, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
        ok, out = _run_ocr_rebuild(book_dir, chapter_id, page_num, reason)
        if not ok:
            print(f"  [audit] OCR rebuild failed for page {page_num}: {out[:200]}", file=sys.stderr)
            results[page_num] = "ocr_failed"
            continue
        ok, out = _run_spotcheck(book_dir, chapter_id, page_num,
                                 provider=provider, model=model)
        if not ok:
            print(f"  [audit] spotcheck failed for page {page_num}: {out[:200]}", file=sys.stderr)
            results[page_num] = "spotcheck_failed"
            # OCR 重建协议 #3 requires the rebuild to be visually confirmed —
            # a failed spotcheck must be visible to chapter verify and the
            # orchestrator, not buried in the audit log (observed live: two
            # 401s left unconfirmed rebuilds flowing silently downstream).
            try:
                bp_path = (Path(book_dir) / "ai_convert" / "edits" / "body"
                           / f"page_{page_num:03d}.json")
                with open(bp_path, encoding="utf-8") as f:
                    pd = json.load(f)
                pd.setdefault("metadata", {}).setdefault("issues", []).append(
                    "spotcheck_failed: OCR rebuild is UNCONFIRMED (protocol #3 "
                    "unsatisfied) — orchestrator must re-run spotcheck or "
                    "restore the .vision sidecar")
                with open(bp_path, "w", encoding="utf-8") as f:
                    json.dump(pd, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
            # An unconfirmed rebuild is invalid under protocol #3, and leaving it
            # in place is the more damaging option: OCR rebuilds on footnote-heavy
            # CJK pages drop whole body paragraphs together with their superscript
            # anchors (observed p191: the rebuild lost the paragraph carrying
            # [^117][^118] and pasted three note definitions in as body text).
            # When we still hold the pre-rebuild vision transcription, fall back
            # to it automatically rather than shipping an unverified rebuild.
            if vision_path.exists():
                import subprocess
                r = subprocess.run(
                    [sys.executable, str(Path(__file__).parent / "restore_vision_sidecar.py"),
                     str(book_dir), str(chapter_id), str(page_num), "--evidence",
                     f"spotcheck failed after OCR rebuild ({reason}); "
                     f"auto-restored by worker_call.py"],
                    capture_output=True, text=True)
                if r.returncode == 0:
                    print(f"  [audit] page {page_num}: unconfirmed rebuild reverted to "
                          f"vision sidecar")
                    results[page_num] = "reverted_to_vision"
                else:
                    print(f"  [audit] page {page_num}: sidecar restore failed: "
                          f"{r.stdout.strip()[:150]}", file=sys.stderr)
            continue
        results[page_num] = "repaired"
    return results


def _vision_retry_flagged(flagged, chapter_id, book_dir, ocr_map, prescan_hints,
                          note_location, anchor_scheme, provider_cfg, chapter,
                          chapter_end, parent_batch_idx, note_range=frozenset()):
    """铁律执行点:audit flag 后先原样重派视觉一次(附修复附注),
    仍 flag 才允许进入 OCR 重建通道(《OCR 重建协议》前置条件)。

    Returns the dict of pages still flagged after the retry.
    """
    still = {}
    for i, (page_num, reasons) in enumerate(sorted(flagged.items())):
        if set(reasons) & REVIEW_FLAGS:
            still[page_num] = list(reasons)
            continue
        note = " ".join(REPAIR_NOTES.get(r, r) for r in reasons)
        print(f"  [audit] page {page_num} flagged: {', '.join(reasons)}; "
              f"vision retry before any OCR fallback...")
        res = process_body_batch(
            [page_num], chapter_id, book_dir, ocr_map, prescan_hints,
            note_location, anchor_scheme, provider_cfg,
            batch_idx=800 + parent_batch_idx * 10 + i,
            enable_audit=False, repair_note=note,
        )
        if res[1] != "ok":
            still[page_num] = list(reasons) + [res[1], "vision_retry_error"]
            continue
        body_path = (Path(book_dir) / "ai_convert" / "edits" / "body"
                     / f"page_{page_num:03d}.json")
        try:
            with open(body_path, encoding="utf-8") as f:
                page_data = json.load(f)
        except Exception:
            still[page_num] = list(reasons) + ["retry_output_unreadable"]
            continue
        is_last = page_data.get("book_page") == chapter_end
        issues = _audit_body_page(page_data, prescan_hints, chapter, book_dir,
                                  is_last, note_location, note_range)
        if issues and set(issues) <= {"missing_paragraph_summary",
                                      "paragraph_summary_mismatch"}:
            # Only the summary field is still wrong/missing after a retry:
            # derive it mechanically instead of escalating a metadata defect
            # into an OCR rebuild of perfectly good vision content
            # (segmentation itself is independently OCR-cross-checked).
            _derive_paragraph_summary(page_data)
            with open(body_path, "w", encoding="utf-8") as f:
                json.dump(page_data, f, ensure_ascii=False, indent=2)
            print(f"  [audit] page {page_num}: paragraph_summary derived "
                  f"mechanically (worker omitted twice)")
        elif issues:
            still[page_num] = issues
        else:
            print(f"  [audit] page {page_num} cleared by vision retry")
    return still


def build_body_prompt(pages, chapter_id, book_dir, ocr_map, prescan_hints, prev_tail,
                      note_location, anchor_scheme, chapter_offset=None,
                      repair_note=None, vision_only=False,
                      blank_pages=None, note_numbering=None):
    if vision_only:
        # Independent vision must not see this page's OCR text or OCR-derived
        # marker snippets. Both OCR references remain available to the later
        # deterministic comparison and explicitly scoped repair stage.
        ocr_map, prescan_hints = {}, {}
    ocr_section = "\n".join(
        f"--- page {p} ---\n{ocr_map.get(p, '（OCR 不可用）')}" for p in pages
    )
    prescan_hints = normalize_hints(prescan_hints or {})
    hints_section = "无候选——请自行扫描全部 marker"
    has_hints = False
    if prescan_hints:
        lines = []
        for p in pages:
            h = prescan_hints.get(str(p), "")
            if h:
                lines.append(f"page {p}: {format_hints(h)}")
        if lines:
            hints_section = "\n".join(lines)
            has_hints = True
    spec = filter_spec_blocks(
        extract_spec("WORKER_SPEC_P3_BODY"),
        note_location=note_location, has_hints=has_hints,
        writing_direction=load_book_analysis(book_dir).get("writing_direction"),
        language=load_book_analysis(book_dir).get("language"),
    )
    # BOOK_PROFILE: 书级特殊体例注入点（内容来自 book_analysis.worker_profile，
    # phase1 产出并经人工确认）。空则占位符整块消失；非空则原样注入到
    # 零容忍禁忌清单之后的最显著位置。这是数据不是规格分叉——全局规则仍在 skill。
    profile = (load_book_analysis(book_dir).get("worker_profile") or "").strip()
    spec = spec.replace(
        "<<<BOOK_PROFILE>>>",
        "\n## 【本书特殊体例——与全局规则冲突时以本节为准】\n\n" + profile + "\n"
        if profile else ""
    )

    offset_note = ""
    if chapter_offset is not None:
        offset_note = (
            f"\n【页码提醒】绝对规则：`book_page` 一律 = 文件名 page_NNN 里的 NNN"
            f"（本批页面列表中的 PDF 页号），**绝不填页眉中印刷的页码**——填错会导致"
            f"文件顺序错乱。本章 offset 约为 {chapter_offset}"
            f"（页眉印刷页码 ≈ book_page - {chapter_offset}，仅供核对参考；"
            f"章内可能因插图版块插入而漂移，以文件名页号为准）。"
        )

    batch_guards = ""
    if blank_pages:
        blanks_str = ", ".join(str(p) for p in blank_pages)
        batch_guards += (
            f"\n【空白页声明】本批中以下页码为空白页（无印刷正文与脚注）：{blanks_str}。"
            "必须为这些页保留空段落条目（paragraphs: [], regions: [\"blank\"]），严禁跳过空白页导致后续页码顺移。"
        )
    if (len(pages) > 1 and note_location == "per_page_bottom"
            and note_numbering in {"per_chapter", "per_chapter_sequential", "continuous"}):
        batch_guards += (
            f"\n【跨批编号连续性】本书脚注编号模式为 `{note_numbering}`，严禁在分批起始页重置为 [^1]！"
            "必须严格按照页面印刷的上标数字与页底注号输出（例如本页印 32 即写 [^32]）。"
        )

    template = f"""
【任务类型】P3-BODY — 逐页正文转写
【章 ID】{chapter_id}
【本批页面】{', '.join(str(p) for p in pages)}
【note_location】{note_location}
【anchor 方案】{anchor_scheme}
【上一页衔接】{prev_tail}{offset_note}{batch_guards}
【每页 OCR 参考】
{ocr_section}
【OCR 注号候选】{hints_section}
"""
    if vision_only:
        template = template[:template.index('【每页 OCR 参考】')]
        template += ('【本次执行模式】Vision Direct，独立视觉转写。当前页 OCR 文本和注号候选不提供给本次请求。'
                     '规格中的 OCR 取底及交叉验证步骤由后台在视觉候选生成后执行；不得猜测 OCR 内容。'
                     '只依据所附当前页图像转写，mode 必须为 vision，reason_fallback 必须为 null。'
                     '注意区分“有文字但模糊不可读”与“物理无字页”：若页面为深色/纯色布面书衣、空白衬页、空白页或无印刷文字的扫描封皮/护封，'
                     '严禁返回 image_unreadable，必须正常输出空 paragraphs: []（首尾边界封皮/衬页可用 regions: ["paratext"] 并在 metadata.issues 写明 paratext_omitted: ...，纯空白页用 regions: ["blank"]）。'
                     '仅当页面确有正文或注释文字但因严重模糊、残损无法辨读时返回 error.code=image_unreadable；'
                     '内容拒答时返回 error.code=content_refusal；'
                     '没有收到图像时返回 error.code=no_images_received。error 返回须附 reason 说明，不生成正文。本请求未授权 OCR Fallback。\n')
    if repair_note:
        template += f"【修复附注】上一次转写被审计器标记,本次为定向重转。{repair_note}\n"
    return spec + "\n\n---\n" + template + "\n" + OUTPUT_FORMAT_BODY


def _chapter_body_endnote_anchors(book_dir, chapter_info):
    if not chapter_info:
        return []
    sp, ep = chapter_info.get("start_page"), chapter_info.get("end_page")
    if not (isinstance(sp, int) and isinstance(ep, int)):
        return []
    anchors = []
    seen = set()
    body_dir = Path(book_dir) / "ai_convert" / "edits" / "body"
    for pno in range(sp, ep + 1):
        bp = body_dir / f"page_{pno:03d}.json"
        if not bp.is_file():
            continue
        try:
            data = json.loads(bp.read_text(encoding="utf-8"))
        except Exception:
            continue
        for para in data.get("paragraphs") or []:
            for m in para.get("markers") or []:
                if not isinstance(m, dict) or m.get("kind") != "endnote_num":
                    continue
                a = m.get("anchor")
                if isinstance(a, str) and a not in seen:
                    seen.add(a)
                    anchors.append(a)
    anchors.sort(key=lambda a: (0, int(a[2:-1])) if re.fullmatch(r"\[\^(\d+)\]", a) else (1, a))
    return anchors


def _filter_shared_boundary_definitions(definitions, batch_pages, chapter_info, all_chapters, body_anchors, issues_out):
    """Filter adjacent-chapter definitions on shared note_pages boundary pages using observed body anchor bounds."""
    if not definitions or not body_anchors or not chapter_info:
        return definitions
    np_ = chapter_info.get("note_pages")
    if not (isinstance(np_, (list, tuple)) and len(np_) == 2):
        return definitions
    np_start, np_end = int(np_[0]), int(np_[1])
    body_nums = sorted(
        int(m.group(1))
        for a in body_anchors
        for m in [re.fullmatch(r"\[\^(\d+)\]", str(a or ""))]
        if m
    )
    if not body_nums:
        return definitions
    min_n, max_n = body_nums[0], body_nums[-1]
    cid = str(chapter_info.get("id"))
    idx = next((i for i, c in enumerate(all_chapters or []) if str(c.get("id")) == cid), None)
    if idx is None:
        return definitions

    def _has_page(ch, pno):
        cnp = ch.get("note_pages")
        return isinstance(cnp, (list, tuple)) and len(cnp) == 2 and int(cnp[0]) <= pno <= int(cnp[1])

    leading_shared = any(_has_page(c, np_start) for c in all_chapters[:idx])
    trailing_shared = any(_has_page(c, np_end) for c in all_chapters[idx + 1:])
    if not leading_shared and not trailing_shared:
        return definitions

    by_page = {}
    for d in definitions:
        p = d.get("source_page")
        by_page.setdefault(p, []).append(d)

    kept = []
    for p, page_defs in by_page.items():
        if not isinstance(p, int) or p not in set(batch_pages):
            kept.extend(page_defs)
            continue
        nums = [
            int(m.group(1)) if (m := re.fullmatch(r"\[\^(\d+)\]", str(d.get("anchor") or ""))) else None
            for d in page_defs
        ]
        # Handle leading shared boundary page (np_start shared with an earlier chapter)
        start_cut = 0
        if p == np_start and leading_shared:
            if min_n == 1:
                # If a prior section finishes on this page and this chapter restarts at [^1],
                # keep from the restart at [^1] onward.
                restart_positions = [i for i, n in enumerate(nums) if n == 1 and i > 0 and any(x and x > 1 for x in nums[:i])]
                if restart_positions:
                    start_cut = restart_positions[-1]
            else:
                while start_cut < len(page_defs) and nums[start_cut] is not None and nums[start_cut] < min_n:
                    start_cut += 1

        # Handle trailing shared boundary page (np_end shared with a later chapter)
        end_cut = len(page_defs)
        if p == np_end and trailing_shared:
            if p > np_start and start_cut < end_cut and nums[start_cut] == 1 and min_n == 1 and max_n > 1:
                # Entire numbered list on trailing boundary page restarted at 1 for the next chapter/part
                end_cut = start_cut
            else:
                for i in range(start_cut, len(page_defs)):
                    n = nums[i]
                    if n is None:
                        continue
                    if n > max_n:
                        end_cut = i
                        break
                    if n == 1 and i > start_cut and any(x and x > 1 for x in nums[start_cut:i]):
                        end_cut = i
                        break
                    if min_n > 1 and n < min_n:
                        end_cut = i
                        break

        selected_slice = page_defs[start_cut:end_cut]
        skipped_slice = page_defs[:start_cut] + page_defs[end_cut:]
        if skipped_slice:
            skipped_anchors = [str(d.get("anchor")) for d in skipped_slice if d.get("anchor")]
            msg = (
                f"page {p}: skipped adjacent-chapter boundary definitions outside body range "
                f"[^{min_n}]..[^{max_n}]: {', '.join(skipped_anchors[:12])}"
                + ("..." if len(skipped_anchors) > 12 else "")
            )
            if msg not in issues_out:
                issues_out.append(msg)
        kept.extend(selected_slice)
    return kept


def build_notes_prompt(pages, chapter_id, anchor_format, chapter_title=None,
                       chapter_info=None, prev_title=None, next_title=None,
                       expected_anchors=None, continuation_next_page=None):
    spec = extract_spec("WORKER_SPEC_P3_NOTES")
    boundary_lines = ""
    if chapter_info:
        sp = chapter_info.get("start_page")
        ep = chapter_info.get("end_page")
        np_ = chapter_info.get("note_pages")
        if sp and ep:
            boundary_lines += f"【本章正文页范围】PDF 第 {sp}–{ep} 页\n"
        if isinstance(np_, (list, tuple)) and len(np_) == 2:
            boundary_lines += f"【本章注释页范围】PDF 第 {np_[0]}–{np_[1]} 页\n"
            if pages and pages[0] == np_[0]:
                prev_hint = f"（上一章：{prev_title}）" if prev_title else ""
                boundary_lines += (
                    f"【起始边界提示】第 {pages[0]} 页可能是与上一章共享的注释边界页{prev_hint}。"
                    "若页首出现上一章末尾的无编号续段、或在本章标题/对应页码之前仍有上一章的注释条目，"
                    "切勿收入本章 definitions（页首无编号续段请按 `page <页码>: unnumbered continuation at top of footnote area: <原文>` 记入 issues）；仅提取属于本章的注释定义。\n"
                )
            if pages and pages[-1] == np_[1]:
                next_hint = f"（下一章：{next_title}）" if next_title else ""
                boundary_lines += (
                    f"【结束边界提示】第 {pages[-1]} 页可能是与下一章共享的注释边界页{next_hint}。"
                    "若页中出现下一章/下一部标题或编号重新从 1 开始，立即停止收集后续条目并记入 issues。\n"
                )
    if expected_anchors:
        boundary_lines += (
            f"【本章正文已识别的尾注编号范围】{expected_anchors[0]}–{expected_anchors[-1]}（共 {len(expected_anchors)} 条）。"
            "在共享边界页上，切勿将属于相邻章节（明显早于起始编号或晚于末尾编号、或另起 1 编号）的注释条目写入 definitions。\n"
        )
    if continuation_next_page is not None:
        boundary_lines += (
            f"【跨页续段参考页】随本批同时附带了下一页（PDF 第 {continuation_next_page} 页）图像，**仅用于补全本页末尾被页底截断的那条注释定义**（拼入该条 text 并标注 continued_on_page={continuation_next_page}）。"
            f"严禁将第 {continuation_next_page} 页上新起编号的注释定义写入本批 definitions！\n"
        )
    template = f"""
【任务类型】P3-NOTES — 尾注定义预收集
【章 ID】{chapter_id}
【章标题】{chapter_title or "未知"}
{boundary_lines}【本批页面】{', '.join(str(p) for p in pages)}
【anchor 格式】{anchor_format}
"""
    return spec + "\n\n---\n" + template + "\n" + OUTPUT_FORMAT_NOTES


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------

def _record_bounded_response(cfg, prompt, images, response=None, error=None):
    directory=cfg.get('_trace_directory')
    if not cfg.get('bounded_workflow') or not directory:return
    import hashlib
    target=Path(directory);target.mkdir(parents=True,exist_ok=True)
    record={'schema_version':1,'requested_model':cfg['model'],'prompt':prompt,
            'images':[{'path':str(p),'sha256':hashlib.sha256(Path(p).read_bytes()).hexdigest()} for p in images],
            'response':response,'error':error,'input_policy':cfg.get('input_policy')}
    file=target/f'request_{time.time_ns()}.json'
    file.write_text(json.dumps(record,ensure_ascii=False,indent=2));file.chmod(0o600)


def bounded_moderation_response(status, body):
    if status not in {400, 422}:
        return False
    try:
        error = json.loads(body).get('error', {})
    except (ValueError, AttributeError):
        return False
    if not isinstance(error, dict):
        return False
    # A generic mention of moderation in an authentication/parameter error is
    # insufficient. Only a typed service rejection authorizes OCR fallback.
    return str(error.get('code') or error.get('type') or '').lower() in {
        'content_filter', 'content_policy_violation', 'content_moderation',
        'safety_violation', 'moderation_blocked', 'contentfilter'}


def resolve_source_pdf(book_dir):
    cur = Path(book_dir)
    for _ in range(5):
        direct = cur / "source.pdf"
        if direct.exists():
            return direct
        cand = cur / ".candidate.json"
        if not cand.is_file():
            break
        try:
            mf = Path(json.loads(cand.read_text(encoding="utf-8"))["manifest"])
            cur = Path(json.loads(mf.read_text(encoding="utf-8"))["source"])
        except Exception:
            break
    return None


def slice_pdf_pages(book_dir, pages):
    src_pdf = resolve_source_pdf(book_dir)
    if not src_pdf:
        return None
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    out_dir = Path(book_dir) / "ai_convert" / "page_pdfs"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "_".join(f"{int(p):03d}" for p in pages)
    out_pdf = out_dir / f"pages_{tag}.pdf"
    if out_pdf.is_file() and out_pdf.stat().st_size > 0:
        return str(out_pdf)
    tmp_pdf = out_dir / f"pages_{tag}.{os.getpid()}.tmp.pdf"
    with fitz.open(src_pdf) as doc, fitz.open() as dst:
        for p in pages:
            idx = int(p) - 1
            if idx < 0 or idx >= len(doc):
                raise ValueError(f"Page {p} out of range for {src_pdf} (1-{len(doc)})")
            dst.insert_pdf(doc, from_page=idx, to_page=idx)
        dst.save(tmp_pdf)
    os.replace(tmp_pdf, out_pdf)
    return str(out_pdf)


def call_api(provider_cfg, prompt, image_paths, pdf_paths=None):
    if provider_cfg.get('rescue_book'):
        from conditional_rescue import attach_evidence
        prompt, image_paths = attach_evidence(provider_cfg['rescue_book'], prompt, image_paths)
    try:
        result = harness_worker.call_api(provider_cfg, prompt, image_paths, pdfs=pdf_paths)
        _record_bounded_response(provider_cfg, prompt, image_paths, response=result)
        return result
    except Exception as error:
        _record_bounded_response(provider_cfg, prompt, image_paths, error={'type': type(error).__name__})
        raise


def _extract_json_candidates(text):
    """Yield string slices for top-level JSON objects using string-aware brace matching."""
    i = 0
    n = len(text)
    while i < n:
        start = text.find("{", i)
        if start < 0:
            break
        depth = 0
        in_str = False
        esc = False
        for j in range(start, n):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    yield text[start:j + 1]
                    i = j + 1
                    break
        else:
            break
        if depth != 0:
            i = start + 1


def extract_json(text):
    """Extract JSON object from API response text."""
    text = text.strip()
    # Strip reasoning blocks (MiniMax-M3 / some DeepSeek variants)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = text.strip()
    # Strip markdown code block markers
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()

    # Try direct parse (standard first, then control-character tolerant strict=False)
    for strict in (True, False):
        try:
            obj = json.loads(text, strict=strict)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # Try string-aware outermost { } extraction
    for candidate in _extract_json_candidates(text):
        for strict in (True, False):
            try:
                obj = json.loads(candidate, strict=strict)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass

    # Optional json_repair fallback for unescaped quotes or trailing commas
    try:
        import json_repair  # type: ignore
        obj = json_repair.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    raise ValueError(f"Cannot extract JSON from response:\n{text[:500]}")


# ---------------------------------------------------------------------------
# Output writing
# ---------------------------------------------------------------------------

def _correct_page_number(page_data, expected_page):
    """Fix a Worker-returned page number when it confused printed page with PDF page."""
    old_bp = page_data.get("book_page")
    if old_bp == expected_page:
        return
    page_data["book_page"] = expected_page
    old_prefix = f"p{old_bp:03d}_"
    new_prefix = f"p{expected_page:03d}_"
    for para in page_data.get("paragraphs", []):
        pid = para.get("pid", "")
        if pid.startswith(old_prefix):
            para["pid"] = new_prefix + pid[len(old_prefix):]
    for d in page_data.get("notes_definitions", []):
        if d.get("source_page") == old_bp:
            d["source_page"] = expected_page


def write_body_pages(book_dir, body_pages):
    """Write each body page JSON to edits/body/page_NNN.json.

    Write-time normalization (deterministic format rule from the B面):
    a continues_to_next paragraph must not end with '-' — the hyphen of a
    cross-page word break is dropped here so assembly can join the halves.
    """
    out_dir = Path(book_dir) / "ai_convert" / "edits" / "body"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for page_data in body_pages:
        # Schema 归一化闸门（重建/抽验链降级产物的机械修复：pid 前缀、
        # markers 字符串→对象、regions 非法枚举、paragraph_summary 派生）
        for fix in normalize_body_page(page_data):
            print(f"  [normalize] p{page_data.get('book_page')}: {fix}", flush=True)
        for para in page_data.get("paragraphs", []):
            if para.get("continues_to_next"):
                t = (para.get("text") or "").rstrip()
                if t.endswith("-"):
                    para["text"] = t.rstrip("-").rstrip()
                    print(f"  [normalize] p{page_data.get('book_page')} "
                          f"{para.get('pid')}: stripped cross-page hyphen",
                          flush=True)
        bp = page_data.get("book_page", 0)
        path = out_dir / f"page_{bp:03d}.json"
        # 覆盖前留一份。重派是**不可逆覆盖**，而它引入的退化——丢斜体、把直引号
        # 改成弯引号、丢上标——**没有任何门禁会报**，只能靠与旧版逐字比对发现。
        # notes 一直有 .bak，body 却没有；实测重派 Mad_acts 时才发现这个不对称，
        # 当时已有 5 页被无基线覆盖。
        if path.exists():
            try:
                shutil.copy2(path, str(path) + ".bak")
            except Exception as e:
                print(f"  [warn] p{bp} 备份失败（仍将写入）: {e}", flush=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(page_data, f, ensure_ascii=False, indent=2)
        written.append(str(path))
    return written


def append_notes(book_dir, chapter_id, definitions, source_pages=None,
                 issues=None):
    """Append note definitions to edits/notes/chapter_NNN.json.

    When source_pages is provided, existing definitions whose source_page
    belongs to the re-run pages are removed first, so that re-running a
    notes/body page actually replaces stale or truncated definitions rather
    than being silently ignored because the anchor already exists.

    Worker-reported issues (chapter boundary notes etc.) are merged into the
    notes file's top-level issues array (deduplicated).
    """
    if not definitions and not issues:
        return None
    notes_dir = Path(book_dir) / "ai_convert" / "edits" / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    notes_path = notes_dir / f"chapter_{chapter_id}.json"

    if notes_path.exists():
        # Auto-snapshot before every write: a bad re-run replacing good
        # definitions is recoverable from the .bak without any manual backup
        # discipline (the old "备份必须跟随更新" ritual was an observed
        # human-error source and is now retired).
        import shutil
        shutil.copyfile(notes_path, str(notes_path) + ".bak")
        with open(notes_path) as f:
            data = json.load(f)
    else:
        data = {"schema_version": 2, "chapter_id": chapter_id, "definitions": []}

    source_pages_set = set()
    if source_pages:
        source_pages_set = {int(p) for p in source_pages}
        # Remove stale definitions from re-run pages.
        data["definitions"] = [
            d for d in data["definitions"]
            if int(d.get("source_page", -1)) not in source_pages_set
        ]

    if issues:
        merged = data.get("issues", [])
        single_page = next(iter(source_pages_set)) if len(source_pages_set) == 1 else None
        for i in issues:
            if not isinstance(i, str):
                continue
            item = i
            if (single_page is not None
                    and "unnumbered continuation" in item.lower()
                    and not re.match(r"^\s*page\s+\d+\b", item, re.I)):
                item = f"page {single_page}: {item}"
            if item not in merged:
                merged.append(item)
        data["issues"] = merged

    existing_by_anchor = {d["anchor"]: i for i, d in enumerate(data["definitions"])}
    added = 0
    replaced = 0
    conflicts = 0
    for defn in definitions:
        anchor = defn.get("anchor")
        if anchor in existing_by_anchor:
            idx = existing_by_anchor[anchor]
            old = data["definitions"][idx]
            old_sp = old.get("source_page")
            new_sp = defn.get("source_page")
            if (source_pages_set and isinstance(old_sp, int)
                    and old_sp not in source_pages_set and old_sp != new_sp):
                # 保护非重跑页的已有定义：重跑 page X 却返回了 anchor 已存在于
                # page Y 的定义——典型幻视捏造（实测 p201 捏造 [^1] 覆盖
                # p154 真实定义）。保留旧定义、拒绝写入并告警,人工核对。
                msg = (f"anchor_source_conflict: {anchor} 已有定义在 page {old_sp}, "
                       f"重跑批新定义自称在 page {new_sp} — 已保留旧定义、拒绝新定义; "
                       f"请人工核对该 anchor 的真实归属页")
                iss = data.setdefault("issues", [])
                if msg not in iss:
                    iss.append(msg)
                print(f"  [notes] ⚠ {msg}", file=sys.stderr)
                conflicts += 1
                continue
            data["definitions"][idx] = defn
            existing_by_anchor[anchor] = idx
            replaced += 1
        else:
            data["definitions"].append(defn)
            existing_by_anchor[anchor] = len(data["definitions"]) - 1
            added += 1

    with open(notes_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    return str(notes_path), added, replaced


def _post_with_deadline(req, socket_timeout, deadline):
    """urlopen + read under a wall-clock deadline; returns the response bytes.

    urlopen's `timeout` is per-operation, so a socket that keeps making *some*
    progress outlives it indefinitely — and the stall we actually hit was in the
    **upload** phase, before urlopen ever returns, so there is no response object
    to close from a timer. Running the call on a daemon thread and abandoning it
    is the only thing that reliably bounds it: the caller gets TimeoutError and
    retries on a fresh connection, while the orphaned thread dies on its own
    socket timeout (or with the process).
    """
    import queue
    import threading

    q = queue.Queue(1)

    def run():
        try:
            with urllib.request.urlopen(req, timeout=socket_timeout) as resp:
                q.put(("ok", resp.read()))
        except BaseException as e:  # noqa: BLE001 — re-raised in the caller
            q.put(("err", e))

    threading.Thread(target=run, daemon=True).start()
    try:
        kind, value = q.get(timeout=deadline)
    except queue.Empty:
        raise TimeoutError(
            f"attempt exceeded {deadline:.0f}s wall clock while the socket was still "
            f"trickling; connection abandoned") from None
    if kind == "err":
        raise value
    return value


def _record_moderation(provider_cfg, image_paths, body):
    """Write a durable record of a content-moderation refusal.

    审核拒答与其它失败有本质区别：网络中断、限额、超时**重派就能解决**，而拒答
    重派多少次都是同一个结果。OCR 重建只对后者开放，所以"确实是拒答"必须能被
    事后查证——只打 stderr 不够，进程一结束证据就没了。
    """
    for p in image_paths or []:
        m = re.search(r"page[_-]?(\d+)", str(p))
        if not m:
            continue
        book = Path(p).resolve()
        for parent in book.parents:
            if (parent / "ai_convert").is_dir():
                try:
                    write_audit(parent, {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "task": "moderation_refusal",
                        "page": int(m.group(1)),
                        "provider": provider_cfg.get("key_name", "").replace("_API_KEY", "").lower(),
                        "model": provider_cfg.get("model"),
                        "is_fallback_channel": _is_fallback(provider_cfg),
                        "response_excerpt": body[:200],
                    })
                except Exception:
                    pass
                break


def write_audit(book_dir, entry):
    entry = dict(entry)
    if entry.get("body_files"):
        entry["body_hashes"] = {
            Path(p).name: file_hash(p) for p in entry["body_files"] if Path(p).is_file()
        }
    if entry.get("chapter") and (entry.get("task") == "notes" or entry.get("notes_added") or entry.get("notes_replaced")):
        np = Path(book_dir) / "ai_convert" / "edits" / "notes" / f"chapter_{entry['chapter']}.json"
        if np.is_file():
            entry["notes_sha256"] = file_hash(np)
    """Append an entry to worker_audit.jsonl."""
    audit_path = Path(book_dir) / "ai_convert" / "worker_audit.jsonl"
    with open(audit_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Batch processing
# ---------------------------------------------------------------------------

def parse_pages(pages_str):
    """Parse page spec: '092,093,094' or '089-108' or '089-094,097-100'."""
    pages = []
    for part in pages_str.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return sorted(set(pages))


def split_batches(pages, batch_size=BATCH_SIZE):
    for i in range(0, len(pages), batch_size):
        yield pages[i:i + batch_size]


def provider_batch_size(provider_cfg):
    return provider_cfg.get("batch_size", BATCH_SIZE)


def process_body_batch(batch_pages, chapter_id, book_dir, ocr_map, prescan_hints,
                       note_location, anchor_scheme, provider_cfg, batch_idx,
                       enable_audit=True, repair_note=None, verify_each_batch=False,
                       blank_pages=None):
    # Repairs to existing pages are written to an isolated candidate first.
    # Initial transcription keeps the existing direct path; nested calls in a
    # candidate remain in that candidate and cannot overwrite the parent book.
    if (not (Path(book_dir) / ".candidate.json").exists()
            and any((Path(book_dir) / f"ai_convert/edits/body/page_{p:03d}.json").exists()
                    for p in batch_pages)):
        from candidate_workflow import create, adopt
        stage = create(book_dir, chapter_id, batch_pages)
        result = process_body_batch(batch_pages, chapter_id, str(stage), ocr_map, prescan_hints,
                                    note_location, anchor_scheme, provider_cfg, batch_idx,
                                    enable_audit, repair_note, verify_each_batch)
        if result[1] != "ok":
            return (batch_pages, "candidate_pending", {"candidate": str(stage), "result": result[1]})
        accepted, manifest = adopt(stage)
        print(f"  candidate {manifest['status']}: {stage}", flush=True)
        return (batch_pages, "ok" if accepted else "candidate_pending",
                {"candidate": str(stage), "reasons": manifest.get("reasons", [])})
    tag = f"ch{chapter_id}_body_b{batch_idx:02d}"
    fallback = provider_cfg.get('ocr_fallback_authorization')
    if fallback and (not provider_cfg.get('bounded_workflow') or len(batch_pages) != 1
                     or fallback.get('page') != batch_pages[0] or fallback.get('previous_round') != 1
                     or fallback.get('cause') not in {'vision_refusal', 'vision_unreadable'}
                     or not fallback.get('reason')):
        return (batch_pages, 'error', 'invalid_ocr_fallback_authorization')
    if fallback:
        # Keep the engine identity and both texts visible in the authorized
        # fallback; neither agreement nor the preferred engine is truth.
        sources = {}
        for name in ('raw_pages_mineru.json', 'raw_pages_paddle.json'):
            try:
                data = json.loads((Path(book_dir) / name).read_text())
            except (OSError, ValueError):
                continue
            sources[name] = {int(p['bookPage']): p.get('markdown', '') for p in data.get('pages', [])}
        ocr_map = {p: '\n'.join(f'--- {name} ---\n{pages.get(p, "")}' for name, pages in sources.items()) for p in batch_pages}
        if not sources:
            return (batch_pages, 'error', 'authorized_ocr_fallback_sources_missing')
    provider_label = f"{provider_cfg['model']}"
    print(f"  [{tag}] pages {batch_pages} — sending to {provider_label}...")

    first_page = batch_pages[0]
    chapter_info = load_chapters(book_dir)
    chapter = next((c for c in chapter_info if str(c.get("id")) == chapter_id), None)
    chapter_start = (chapter or {}).get("start_page")
    chapter_offset = (chapter or {}).get("offset")
    note_range = set()
    np_ = (chapter or {}).get("note_pages")
    if isinstance(np_, (list, tuple)) and len(np_) == 2 and all(
            isinstance(x, int) for x in np_):
        note_range = set(range(np_[0], np_[1] + 1))

    if first_page == chapter_start:
        prev_tail = "章首，无衔接"
    else:
        prev_page = first_page - 1
        prev_tail = load_prev_tail(book_dir, prev_page, ocr_map=None if provider_cfg.get('bounded_workflow') else ocr_map)

    ba_meta = load_book_analysis(book_dir)
    prompt = build_body_prompt(
        batch_pages, chapter_id, book_dir, ocr_map, prescan_hints,
        prev_tail, note_location, anchor_scheme, chapter_offset=chapter_offset,
        repair_note=repair_note, vision_only=bool(provider_cfg.get('bounded_workflow') and not fallback),
        blank_pages=blank_pages,
        note_numbering=ba_meta.get("note_numbering"),
    )
    if fallback:
        prompt += ('\n【程序授权的 OCR 降级】上轮视觉失败原因：' + fallback['reason'] +
                   '\n本轮明确以有来源标签的 OCR 为底本，对照图片修正。两种 OCR 均可能有错误，分歧不能用多数表决。'
                   '每页 mode 必须为 ocr_fallback，reason_fallback 记录上述视觉失败原因，不得写成 vision。')
    img_paths = [str(image_path(book_dir, p)) for p in batch_pages]
    use_pdf = provider_cfg.get('input_mode') == 'pdf' and not fallback
    pdf_slice = slice_pdf_pages(book_dir, batch_pages) if use_pdf else None
    if not pdf_slice:
        for p in img_paths:
            if not os.path.exists(p):
                return (batch_pages, "error", f"Image not found: {p}")

    t0 = time.time()
    try:
        provider_cfg=dict(provider_cfg)
        provider_cfg['_trace_directory']=str(Path(book_dir)/'ai_convert/requests')
        if provider_cfg.get('bounded_workflow'):
            provider_cfg['input_policy']='ocr_fallback_authorized_v1' if fallback else 'image_first_no_ocr_v1'
        if pdf_slice:
            raw = call_api(provider_cfg, prompt, [], pdf_paths=[pdf_slice])
        else:
            raw = call_api(provider_cfg, prompt, img_paths)
        data = extract_json(raw)
    except Exception as e:
        return (batch_pages, "error", str(e))
    elapsed = time.time() - t0

    body_pages = data.get("body_pages", [])
    notes_defs = data.get("notes_definitions", [])
    error = data.get('error')
    if provider_cfg.get('bounded_workflow') and error:
        code = error.get('code') if isinstance(error, dict) else str(error)
        detail = str(error.get('reason', code) if isinstance(error, dict) else data.get('reason', code))[:400]
        if not fallback and code in {'content_refusal', 'image_unreadable'}:
            return (batch_pages, 'error', ('vision_refusal:' if code == 'content_refusal' else 'vision_unreadable:') + detail)
        return (batch_pages, 'error', 'vision_processing_error:' + detail)
    if provider_cfg.get('bounded_workflow') and not fallback and any(p.get('mode')!='vision' or p.get('reason_fallback') is not None for p in body_pages):
        return (batch_pages, 'error', 'unauthorized_ocr_fallback: independent vision request cannot adopt OCR-backed output')
    if fallback and any(p.get('mode') != 'ocr_fallback' or not isinstance(p.get('reason_fallback'), str) or not p['reason_fallback'].strip() for p in body_pages):
        return (batch_pages, 'error', 'authorized_ocr_fallback_output_mode_mismatch')

    # --- page number guard: Worker sometimes fills book_page with the printed page ---
    expected_pages = set(batch_pages)
    if len(body_pages) != len(batch_pages):
        if (len(body_pages) == 0 and len(batch_pages) == 1 and len(notes_defs) > 0
                and any(d.get("source_page") == batch_pages[0] for d in notes_defs)):
            p = batch_pages[0]
            body_pages = [{
                "schema_version": 2,
                "book_page": p,
                "chapter_id": chapter_id,
                "mode": "vision",
                "reason_fallback": None,
                "regions": ["endnotes"],
                "paragraph_summary": {
                    "continues_from_prev": False,
                    "continues_to_next": False,
                    "complete_paragraph_count": 0
                },
                "paragraphs": [],
                "metadata": {
                    "issues": [f"page {p:03d} treated as pure endnotes page"]
                }
            }]
        else:
            return (batch_pages, "error",
                    f"Expected {len(batch_pages)} body page(s), got {len(body_pages)}")
    for page_data in body_pages:
        bp = page_data.get("book_page")
        if bp not in expected_pages:
            if len(batch_pages) == 1:
                expected = batch_pages[0]
                print(f"  [{tag}] WARNING: returned book_page={bp}, expected {expected}; "
                      "auto-correcting...", file=sys.stderr)
                _correct_page_number(page_data, expected)
            else:
                return (batch_pages, "error",
                        f"Returned book_page {bp} not in expected {batch_pages}")

    # Workers deliver definitions in the TOP-LEVEL notes_definitions array
    # (per OUTPUT_FORMAT); backfill each page's own field from it so the
    # missing-definitions audit reads the authoritative channel — otherwise a
    # correct delivery still audits as "missing" and burns a needless
    # retry + OCR rebuild (observed live on pages 207/214).
    for page_data in body_pages:
        bp = page_data.get("book_page")
        if not page_data.get("notes_definitions"):
            own = [d for d in notes_defs if d.get("source_page") == bp]
            if own:
                page_data["notes_definitions"] = own
        else:
            existing_anchors = {d.get("anchor") for d in notes_defs if isinstance(d, dict)}
            for d in page_data.get("notes_definitions") or []:
                if isinstance(d, dict) and d.get("anchor") not in existing_anchors:
                    notes_defs.append(d)
                    existing_anchors.add(d.get("anchor"))

    written = write_body_pages(book_dir, body_pages)
    notes_info = append_notes(book_dir, chapter_id, notes_defs, source_pages=batch_pages)

    # --- note_location misclassification detector (book-level signal) ---
    # Spec routing (SPEC_IF) now depends on note_location, so a Phase-1
    # misclassification is costlier than before. Numbered definitions coming
    # from body-page bottoms of a supposedly-endnote book are the telltale.
    config_suspects = []
    if note_location != "per_page_bottom":
        for page_data in body_pages:
            p = page_data.get("book_page")
            if p in note_range:
                continue
            numbered = [d for d in (page_data.get("notes_definitions") or [])
                        if str(d.get("displayed_number", "")).strip().isdigit()]
            if len(numbered) >= 2:
                msg = (f"note_location_suspect: page {p} (非脚注书的正文页) 返回了 "
                       f"{len(numbered)} 条编号定义 — book_analysis.note_location="
                       f"'{note_location}' 可能误判,请人工核对 Phase 1 判定")
                config_suspects.append(msg)
                print(f"  [{tag}] ⚠ {msg}", file=sys.stderr)

    # --- numbering-rewind suspect (per_chapter 编号只增不倒退) ---
    # 幻视捏造 marker 的典型信号：页 N 的定义编号远小于前面页的编号
    # (实测: 重建链在 p201 捏造 [^1], 邻页编号已到 127)。per_chapter 编号
    # 随页序单调递增, 任何倒退都值得人工复核。
    if note_location == "per_page_bottom" and str(anchor_scheme).startswith("per_chapter"):
        try:
            _np = Path(book_dir) / "ai_convert" / "edits" / "notes" / f"chapter_{chapter_id}.json"
            if _np.is_file():
                _all = json.load(open(_np, encoding="utf-8")).get("definitions", [])
                page_max = {}
                for d in _all:
                    sp = d.get("source_page")
                    num = str(d.get("displayed_number", "")).strip()
                    if isinstance(sp, int) and num.isdigit():
                        page_max[sp] = max(page_max.get(sp, 0), int(num))
                running = 0
                for sp in sorted(page_max):
                    if page_max[sp] < running:
                        msg = (f"numbering_rewind_suspect: page {sp} 定义最大编号 "
                               f"{page_max[sp]} 小于前序页已达编号 {running} — "
                               f"疑似幻视捏造 marker 或编号误读, 请人工核对该页 markers")
                        config_suspects.append(msg)
                        print(f"  [{tag}] ⚠ {msg}", file=sys.stderr)
                        break
                    running = page_max[sp]
        except Exception:
            pass

    # --- transition-page definition safety net (endnote books only) ---
    # An endnote-book transition page inside note_pages that returned no
    # definitions is a genuine notes-list page → the NOTES spec fits.
    # For per_page_bottom books (and editorial notes on body pages) the NOTES
    # spec ("整页注释列表") is a mismatch: those omissions are flagged by the
    # auditor below and repaired by a BODY vision retry on the same page,
    # which yields body + definitions in one pass.
    note_region_tags = {"endnotes", "footnote_def", "editorial_note", "note"}
    for i, page_data in enumerate(body_pages):
        regions = set(page_data.get("regions", []))
        p = page_data.get("book_page")
        if (regions & note_region_tags and not page_data.get("notes_definitions")
                and note_location != "per_page_bottom" and p in note_range
                and not provider_cfg.get("bounded_workflow")):
            fb_idx = 900 + batch_idx * 10 + i
            process_notes_batch(
                [p], chapter_id, book_dir, "[^N]", provider_cfg,
                batch_idx=fb_idx
            )

    # --- post-transcription auditor ---
    # Flag → 1 targeted vision retry → only still-flagged pages enter the
    # OCR-rebuild channel (OCR 重建协议: rebuild requires a failed visual
    # attempt first; never divert to OCR construction on the first flag).
    flagged = {}
    still_flagged = {}
    if enable_audit:
        chapter_end = (chapter or {}).get("end_page")
        for page_data in body_pages:
            is_last = (page_data.get("book_page") == chapter_end)
            issues = _audit_body_page(page_data, prescan_hints, chapter, book_dir,
                                      is_last, note_location, note_range)
            if issues:
                flagged[page_data["book_page"]] = issues
        if flagged and provider_cfg.get("bounded_workflow"):
            # The chapter controller owns the only repair round. Keep all
            # diagnostics, but never dispatch hidden retries or OCR spotchecks.
            still_flagged = flagged
        elif flagged:
            still_flagged = _vision_retry_flagged(
                flagged, chapter_id, book_dir, ocr_map, prescan_hints,
                note_location, anchor_scheme, provider_cfg, chapter,
                chapter_end, batch_idx, note_range=note_range,
            )
    retry_cleared = sorted(set(flagged) - set(still_flagged))
    fallback_results = {}
    if still_flagged and not provider_cfg.get("bounded_workflow"):
        fallback_provider, fallback_model = _pick_crosscheck_provider(provider_cfg)
        fallback_results = _apply_fallback_for_pages(
            book_dir, chapter_id, still_flagged,
            provider=fallback_provider, model=fallback_model,
        )
        audit_notes = [f"page {p}: {','.join(r)}" for p, r in still_flagged.items()]
        audit_notes.append(f"fallback_results: {fallback_results}")
    else:
        audit_notes = []
    if retry_cleared:
        audit_notes.append(f"vision_retry_cleared: {retry_cleared}")

    # --- per-batch verify (same checks the orchestrator would run between
    # batches, executed in-process so a whole chapter is one dispatch; the
    # Worker never sees the verifier — role separation is unchanged) ---
    verify_results = {}
    verify_failed_pages = []
    if verify_each_batch:
        from verify_page_json import verify_body_page
        for page_data in body_pages:
            bp = page_data.get("book_page")
            path = Path(book_dir) / "ai_convert" / "edits" / "body" / f"page_{bp:03d}.json"
            ok, errs = verify_body_page(str(path), chapter_id, book_dir=book_dir)
            for e in errs:
                mark = "⚠" if e.startswith("WARNING") else "✗"
                print(f"  [{tag}] verify p{bp}: {mark} {e}", file=sys.stderr)
            verify_results[str(bp)] = "ok" if ok else "fail"
            if not ok:
                verify_failed_pages.append(bp)

    write_audit(book_dir, {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "body",
        "batch_id": tag,
        "chapter": chapter_id,
        "pages": batch_pages,
        "provider": provider_cfg.get("key_name", "").replace("_API_KEY", "").lower(),
        "model": provider_cfg["model"],
        "elapsed_s": round(elapsed, 1),
        "body_files": written,
        "input_policy": provider_cfg.get('input_policy'),
        "fallback_authorization": fallback,
        "notes_added": notes_info[1] if notes_info else 0,
        "notes_replaced": notes_info[2] if notes_info else 0,
        "audit_issues": flagged,
        "audit_retry_cleared": retry_cleared,
        "audit_still_flagged": {str(p): r for p, r in still_flagged.items()},
        "audit_notes": audit_notes,
        "config_suspects": config_suspects,
        "verify": verify_results,
        "status": "ok",
    })

    notes_changed = (notes_info[1] + notes_info[2]) if notes_info else 0
    audit_summary = ""
    if flagged:
        # Report what actually happened per page — labelling every still-flagged
        # page "ocr-rebuilt" misreported guard refusals as rebuilds and sent the
        # operator hunting for damage that never occurred (observed 2026-07-19 p60).
        outcome = {}
        for pg in sorted(still_flagged):
            outcome.setdefault(fallback_results.get(pg, "unresolved"), []).append(pg)
        detail = ", ".join(f"{k} {v}" for k, v in sorted(outcome.items())) or "none"
        audit_summary = (f", audit flagged {sorted(flagged.keys())}"
                         f" (retry cleared {retry_cleared}; fallback: {detail})")
    verify_summary = ""
    if verify_each_batch:
        verify_summary = (f", verify FAILED on {verify_failed_pages}"
                          if verify_failed_pages else ", verify ok")
    print(f"  [{tag}] done in {elapsed:.0f}s — {len(written)} body files, "
          f"{notes_changed} notes changed{audit_summary}{verify_summary}")
    review_pages = [p for p, reasons in still_flagged.items() if set(reasons) & REVIEW_FLAGS]
    if review_pages:
        from marker_evidence import review_chapter
        review_chapter(book_dir, chapter_id)
        return (batch_pages, "marker_review_required", {"pages": review_pages})
    if verify_failed_pages:
        return (batch_pages, "verify_failed",
                {"body_files": written, "failed_pages": verify_failed_pages})
    unresolved = [p for p in still_flagged if fallback_results.get(p) != "repaired"]
    if unresolved:
        return (batch_pages, "review_pending", {"pages": unresolved})
    return (batch_pages, "ok", {"body_files": written, "elapsed": elapsed})


def process_notes_batch(batch_pages, chapter_id, book_dir, anchor_format,
                        provider_cfg, batch_idx, verify_each_batch=False,
                        continuation_next_page=None):
    """Process one notes batch. Returns (batch_pages, status, details)."""
    if (not (Path(book_dir) / ".candidate.json").exists()
            and (Path(book_dir) / f"ai_convert/edits/notes/chapter_{chapter_id}.json").exists()):
        from candidate_workflow import create, adopt
        stage = create(book_dir, chapter_id, batch_pages)
        result = process_notes_batch(batch_pages, chapter_id, str(stage), anchor_format,
                                     provider_cfg, batch_idx, verify_each_batch,
                                     continuation_next_page=continuation_next_page)
        if result[1] != "ok":
            return (batch_pages, "candidate_pending", {"candidate": str(stage)})
        accepted, manifest = adopt(stage)
        return (batch_pages, "ok" if accepted else "candidate_pending",
                {"candidate": str(stage), "reasons": manifest.get("reasons", [])})
    tag = f"ch{chapter_id}_notes_b{batch_idx:02d}"
    provider_label = f"{provider_cfg['model']}"
    print(f"  [{tag}] pages {batch_pages} — sending to {provider_label}...")

    _chs = load_chapters(book_dir)
    _idx = next((i for i, c in enumerate(_chs) if str(c.get("id")) == chapter_id), None)
    _ch = _chs[_idx] if _idx is not None else None
    _prev_title = _chs[_idx - 1].get("title") if (_idx is not None and _idx > 0) else None
    _next_title = _chs[_idx + 1].get("title") if (_idx is not None and _idx + 1 < len(_chs)) else None
    _body_anchors = _chapter_body_endnote_anchors(book_dir, _ch)
    _next_ctx = continuation_next_page if (
        isinstance(continuation_next_page, int)
        and continuation_next_page not in batch_pages
        and os.path.exists(str(image_path(book_dir, continuation_next_page)))
    ) else None
    prompt = build_notes_prompt(
        batch_pages, chapter_id, anchor_format,
        chapter_title=(_ch or {}).get("title"),
        chapter_info=_ch, prev_title=_prev_title, next_title=_next_title,
        expected_anchors=_body_anchors or None,
        continuation_next_page=_next_ctx,
    )
    img_pages = list(batch_pages) + ([_next_ctx] if _next_ctx is not None else [])
    img_paths = [str(image_path(book_dir, p)) for p in img_pages]
    use_pdf = provider_cfg.get('input_mode') == 'pdf'
    pdf_slice = slice_pdf_pages(book_dir, img_pages) if use_pdf else None
    if not pdf_slice:
        for p in img_paths:
            if not os.path.exists(p):
                return (batch_pages, "error", f"Image not found: {p}")

    t0 = time.time()
    try:
        provider_cfg=dict(provider_cfg)
        provider_cfg['_trace_directory']=str(Path(book_dir)/'ai_convert/requests')
        if pdf_slice:
            raw = call_api(provider_cfg, prompt, [], pdf_paths=[pdf_slice])
        else:
            raw = call_api(provider_cfg, prompt, img_paths)
        data = extract_json(raw)
    except Exception as e:
        return (batch_pages, "error", str(e))
    elapsed = time.time() - t0

    raw_definitions = data.get("definitions", [])
    # Never let read-only continuation_next_page definitions leak into this batch
    if _next_ctx is not None:
        raw_definitions = [d for d in raw_definitions if d.get("source_page") != _next_ctx]
    raw_issues = list(data.get("issues") or [])
    definitions = _filter_shared_boundary_definitions(
        raw_definitions, batch_pages, _ch, _chs, _body_anchors, raw_issues
    )
    notes_info = append_notes(book_dir, chapter_id, definitions,
                              source_pages=batch_pages,
                              issues=raw_issues)

    notes_verify = None
    if verify_each_batch and notes_info:
        from verify_page_json import verify_chapter_notes
        ok, errs = verify_chapter_notes(notes_info[0], chapter_id)
        for e in errs:
            mark = "⚠" if e.startswith("WARNING") else "✗"
            print(f"  [{tag}] verify notes: {mark} {e}", file=sys.stderr)
        notes_verify = "ok" if ok else "fail"

    write_audit(book_dir, {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "notes",
        "batch_id": tag,
        "chapter": chapter_id,
        "pages": batch_pages,
        "provider": provider_cfg.get("key_name", "").replace("_API_KEY", "").lower(),
        "model": provider_cfg["model"],
        "elapsed_s": round(elapsed, 1),
        "notes_added": notes_info[1] if notes_info else 0,
        "notes_replaced": notes_info[2] if notes_info else 0,
        "verify": notes_verify,
        "status": "ok",
    })

    notes_changed = (notes_info[1] + notes_info[2]) if notes_info else 0
    print(f"  [{tag}] done in {elapsed:.0f}s — {notes_changed} definitions changed")
    if notes_verify == "fail":
        return (batch_pages, "verify_failed", {"definitions": len(definitions)})
    return (batch_pages, "ok", {"elapsed": elapsed, "definitions": len(definitions)})


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Direct API Worker for P3 transcription")
    parser.add_argument("task", choices=["body", "notes"])
    parser.add_argument("book_dir", help="Book directory (e.g. Book/Biopolitics)")
    parser.add_argument("chapter_id", help="Chapter ID (e.g. 004)")
    parser.add_argument("--pages", required=True, help="Page range: 092,093,094 or 089-108")
    parser.add_argument("--parallel", type=int, default=1, help="Parallel batches (default: 1)")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER,
                        choices=list(PROVIDERS.keys()),
                        help=f"API provider (default: {DEFAULT_PROVIDER})")
    parser.add_argument("--model", default=None, help="Override model name")
    parser.add_argument("--batch-size", type=int, default=None,
                        help="Override per-batch page count (default: provider default)")
    parser.add_argument("--note-location", default=None,
                        help="Note location type (default: read from book_analysis.json)")
    parser.add_argument("--anchor-scheme", default=None,
                        help="Anchor scheme (default: derived from "
                             "book_analysis.note_numbering)")
    parser.add_argument("--anchor-format", default="[^N]",
                        help="Anchor format for notes tasks")
    parser.add_argument("--no-audit", action="store_true",
                        help="Disable post-transcription auditor/fallback")
    parser.add_argument("--no-batch-verify", action="store_true",
                        help="Disable in-process per-batch verification")
    parser.add_argument("--resume", action="store_true",
                        help="Body task: skip pages whose JSON exists, passes "
                             "single-page verify AND has an audit record")
    parser.add_argument("--repair-note", default=None,
                        help="Body task: 定向修复附注，原样注入本批每次调用的 "
                             "prompt（如 '本页应有上标 23，请在正文中定位'）")
    parser.add_argument("--input-mode", choices=["images", "pdf"], default="images",
                        help="Worker attachment format: images (default) or pdf")
    args = parser.parse_args()

    # note_location / anchor_scheme 的权威来源是 book_analysis.json;
    # CLI 显式传参才覆盖。(硬编码默认值曾使脚注书拿到尾注规格;per_page 书
    # 漏传 anchor-scheme 曾导致裸 [^N] 章内撞号——实测于生产首跑第一轮)
    _ba = load_book_analysis(args.book_dir)
    if args.note_location is None:
        args.note_location = _ba.get("note_location") or "chapter_end_notes"
    if args.anchor_scheme is None:
        _ANCHOR_SCHEMES = {
            "per_page": "per_page: [^pNNN_k]（每页编号重置,必须页码前缀,裸 [^N] 会章内撞号）",
            "per_chapter": "per_chapter: [^N]",
            "continuous": "continuous: [^N]（全书连续编号）",
            "symbols": "符号注: [^*] 序列（页码前缀 [^pNNN_*],章末 resymbol 统一）",
        }
        args.anchor_scheme = _ANCHOR_SCHEMES.get(
            _ba.get("note_numbering"), "per_chapter: [^N]")
        print(f"  anchor-scheme (from book_analysis.note_numbering="
              f"{_ba.get('note_numbering')!r}): {args.anchor_scheme}")

    provider_cfg = get_provider_config(args.provider, args.model)
    pages = parse_pages(args.pages)
    batch_meta = []
    if args.input_mode == "pdf":
        from pdf_batch_planner import is_muse_ember_model, plan_pdf_batches
        if is_muse_ember_model(provider_cfg.get("model"), provider_cfg):
            provider_cfg['input_mode'] = 'pdf'
            if args.batch_size:
                batch_size = args.batch_size
                batches = list(split_batches(pages, batch_size=batch_size))
            elif args.task in ("body", "notes"):
                batch_meta = plan_pdf_batches(args.book_dir, args.chapter_id, pages, task=args.task)
                batches = [b["pages"] for b in batch_meta]
            else:
                batch_size = provider_batch_size(provider_cfg)
                batches = list(split_batches(pages, batch_size=batch_size))
        else:
            print(
                f"  WARNING: PDF 分批策略仅对 Muse Ember 模型启用；"
                f"模型 {provider_cfg.get('model')!r} 自动使用单页 PNG 模式 (images, batch_size=1)",
                file=sys.stderr,
            )
            provider_cfg['input_mode'] = 'images'
            batch_size = args.batch_size or 1
            batches = list(split_batches(pages, batch_size=batch_size))
    else:
        provider_cfg['input_mode'] = 'images'
        batch_size = args.batch_size or provider_batch_size(provider_cfg)
        batches = list(split_batches(pages, batch_size=batch_size))

    print(f"worker_call.py — task={args.task} chapter={args.chapter_id} "
          f"pages={pages[0]}-{pages[-1]} batches={len(batches)} parallel={args.parallel}")
    print(f"  provider={args.provider} model={provider_cfg['model']} book_dir={args.book_dir}")

    verify_each = not args.no_batch_verify

    if args.task == "body":
        ocr_map = load_raw_pages(args.book_dir)
        prescan_hints = load_prescan(args.book_dir, args.chapter_id, args.note_location)

        if args.resume:
            from gate_check import load_audited_body_pages
            from verify_page_json import verify_body_page
            audited = load_audited_body_pages(args.book_dir) or set()
            keep, skipped = [], []
            for p in pages:
                path = (Path(args.book_dir) / "ai_convert" / "edits" / "body"
                        / f"page_{p:03d}.json")
                if path.exists() and p in audited:
                    ok_p, _ = verify_body_page(str(path), args.chapter_id,
                                               book_dir=args.book_dir)
                    if ok_p:
                        skipped.append(p)
                        continue
                keep.append(p)
            if skipped:
                print(f"  --resume: skipping {len(skipped)} verified+audited "
                      f"page(s): {skipped}")
            pages = keep
            if not pages:
                print("  --resume: nothing left to do")
                return
            if not args.batch_size and provider_cfg.get('input_mode') == "pdf":
                from pdf_batch_planner import plan_pdf_batches
                batch_meta = plan_pdf_batches(args.book_dir, args.chapter_id, pages, task="body")
                batches = [b["pages"] for b in batch_meta]
            else:
                batches = list(split_batches(pages, batch_size=batch_size))

        blank_map = {i: (batch_meta[i].get("blank_pages") if i < len(batch_meta) else None)
                     for i in range(len(batches))}
        if args.parallel > 1:
            results = []
            with ThreadPoolExecutor(max_workers=args.parallel) as pool:
                futures = {
                    pool.submit(
                        process_body_batch, batch, args.chapter_id, args.book_dir,
                        ocr_map, prescan_hints, args.note_location, args.anchor_scheme,
                        provider_cfg, i, enable_audit=not args.no_audit,
                        verify_each_batch=verify_each,
                        repair_note=args.repair_note,
                        blank_pages=blank_map.get(i),
                    ): i for i, batch in enumerate(batches)
                }
                for f in as_completed(futures):
                    results.append(f.result())
        else:
            results = []
            for i, batch in enumerate(batches):
                r = process_body_batch(
                    batch, args.chapter_id, args.book_dir, ocr_map, prescan_hints,
                    args.note_location, args.anchor_scheme, provider_cfg, i,
                    enable_audit=not args.no_audit, verify_each_batch=verify_each,
                    repair_note=args.repair_note,
                    blank_pages=blank_map.get(i),
                )
                results.append(r)
                if r[1] == "verify_failed":
                    remaining = [b for b in batches[i + 1:]]
                    if remaining:
                        rem_pages = [p for b in remaining for p in b]
                        print(f"\n  ✗ batch verify FAILED — stopping dispatch. "
                              f"未派发页面: {rem_pages}（修复后用 --resume 续跑）",
                              file=sys.stderr)
                    break

    elif args.task == "notes":
        if args.parallel > 1:
            print("  WARNING: notes tasks run serially (append semantics)")
        if args.resume:
            print("  WARNING: --resume only applies to body tasks; ignored")
        results = []
        for i, batch in enumerate(batches):
            r = process_notes_batch(
                batch, args.chapter_id, args.book_dir, args.anchor_format,
                provider_cfg, i, verify_each_batch=verify_each,
            )
            results.append(r)

    # Summary
    ok = sum(1 for _, s, _ in results if s == "ok")
    fail = sum(1 for _, s, _ in results if s != "ok")
    print(f"\n{'='*60}")
    print(f"Done: {ok} ok, {fail} failed out of {len(results)} batches")
    for pages_r, status, detail in results:
        if status != "ok":
            print(f"  FAILED ({status}) pages {pages_r}: {detail}")
    if fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
