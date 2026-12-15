#!/usr/bin/env python3
"""JSON Schemas for fnm-ai-convert per-page / per-chapter output.

Schema v2 (current):
- BODY_PAGE_SCHEMA       — per-page body content, in edits/body/page_NNN.json
- CHAPTER_NOTES_SCHEMA   — per-chapter note definitions, in edits/notes/chapter_NNN.json

Schema v1 (legacy, read-only for already-converted books):
- PAGE_JSON_SCHEMA_LEGACY — old per-page combined schema; verify_page_json reads
                            JSON's schema_version to decide which to apply.

The v1 → v2 redesign is documented in
.claude/plans/luminous-sparking-pebble.md. Tl;dr: v1 packed body, footnotes,
editorial_notes and 8-field continuity_state into one document; small models
drift on the long-range "marker count must equal definition count" constraint.
v2 splits body and notes into separate documents with chapter-wide anchor
strings (the marker itself, e.g. "[^*]") as the only cross-document key.
"""

# Allowed marker kinds, shared by both schemas
MARKER_KINDS = ["endnote_num", "editor_symbol", "page_footnote_num"]

# Allowed paragraph kinds
PARAGRAPH_KINDS = [
    "body", "subheading_h2", "subheading_h3",
    "abstract", "blockquote", "poetry", "figure_caption",
    "table",
]

# Page region labels (carried over from v1 for continuity)
REGION_KINDS = [
    "blank",  # 空白页/整页图版（配合空 paragraphs + metadata.issues 说明使用）
    "paratext",  # 文档首尾纯出版/宣传/平台说明等非正文副文本（配合 paratext_omitted 说明使用）
    "header", "body", "subheading", "blockquote", "poetry",
    "table", "figure", "figure_caption", "fn_separator", "footnote_def",
    "editorial_note", "endnotes", "note", "footer",
]


BODY_PAGE_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version",
        "book_page",
        "chapter_id",
        "mode",
        "regions",
        "paragraphs",
        "metadata",
    ],
    "additionalProperties": False,
    "properties": {
        "schema_version": {
            "type": "integer",
            "enum": [2],
            "description": "Must be 2; older v1 JSON falls through to legacy schema",
        },
        "book_page": {
            "type": "integer",
            "minimum": 1,
            "description": "PDF page number (1-based)",
        },
        "chapter_id": {
            "type": "string",
            "description": "Chapter identifier like '001'",
        },
        "mode": {
            "type": "string",
            "enum": ["vision", "ocr_fallback", "text_layer"],
        },
        "reason_fallback": {
            "type": ["string", "null"],
            "description": "Reason for OCR fallback if mode=ocr_fallback",
        },
        "regions": {
            "type": "array",
            "items": {"type": "string", "enum": REGION_KINDS},
            "description": "Visually identified regions on this page",
        },
        "paragraph_summary": {
            "type": "object",
            "description": "Pre-counted paragraph boundary summary used to guide the model",
            "required": [
                "continues_from_prev",
                "continues_to_next",
                "complete_paragraph_count",
            ],
            "additionalProperties": False,
            "properties": {
                "continues_from_prev": {
                    "type": "boolean",
                    "description": "First paragraph continues from previous page",
                },
                "continues_to_next": {
                    "type": "boolean",
                    "description": "Last paragraph continues to next page",
                },
                "complete_paragraph_count": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of complete paragraphs on this page excluding cross-page continuations",
                },
            },
        },
        "notes_definitions": {
            "type": "array",
            "description": "Note definitions visible on this page (transition or footnote pages).",
            "items": {
                "type": "object",
                "required": ["anchor", "kind", "displayed_number", "text", "source_page"],
                "additionalProperties": False,
                "properties": {
                    "anchor": {
                        "type": "string",
                        "pattern": r"^\[\^[^\]]+\]$",
                        "description": "Same anchor string as appears in body markers",
                    },
                    "kind": {"type": "string", "enum": MARKER_KINDS},
                    "displayed_number": {
                        "type": "string",
                        "description": "Printed marker as shown in book",
                    },
                    "text": {"type": "string", "minLength": 1},
                    "source_page": {"type": "integer", "minimum": 1},
                    "anchor_page": {"type": ["integer", "null"]},
                },
            },
        },
        "paragraphs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "pid", "kind", "text",
                    "markers",
                    "continues_from_prev",
                    "continues_to_next",
                ],
                "additionalProperties": False,
                "properties": {
                    "pid": {
                        "type": "string",
                        "pattern": "^p[0-9]{3}_[0-9]+$",
                        "description": "Per-page paragraph id, zero-padded page, e.g. 'p018_1'. Page-local only.",
                    },
                    # Last resort, operator-authorised (same contract as the notes-side
                    # field): the page image contradicts the transcription and no OCR
                    # source carries the passage, so no verbatim channel can supply the
                    # fix. Recording it keeps the edit from being invisible.
                    "operator_visual_correction": {
                        "type": "string",
                        "description": "what the operator corrected from the page image, and why",
                    },
                    "kind": {
                        "type": "string",
                        "enum": PARAGRAPH_KINDS,
                    },
                    "text": {
                        "type": "string",
                        "minLength": 1,
                        "description": (
                            "Paragraph text with inline anchors like [^1] / [^*]. "
                            "No bare Unicode superscripts allowed; convert to [^N] + record raw_glyph."
                        ),
                    },
                    "markers": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["anchor", "kind"],
                            "additionalProperties": False,
                            "properties": {
                                "anchor": {
                                    "type": "string",
                                    "pattern": r"^\[\^[^\]]+\]$",
                                    "description": "Inline marker string, e.g. '[^1]' or '[^*]'. Chapter-wide unique.",
                                },
                                "kind": {
                                    "type": "string",
                                    "enum": MARKER_KINDS,
                                },
                                "raw_glyph": {
                                    "type": ["string", "null"],
                                    "description": (
                                        "Original glyph seen on page (e.g. '¹', '*'). "
                                        "Verifier uses this to detect untranscribed superscripts."
                                    ),
                                },
                            },
                        },
                        "description": "Markers appearing in this paragraph, in order",
                    },
                    "continues_from_prev": {
                        "type": "boolean",
                        "description": "Same paragraph as last paragraph of previous page",
                    },
                    "continues_to_next": {
                        "type": "boolean",
                        "description": "Same paragraph as first paragraph of next page",
                    },
                },
            },
        },
        "metadata": {
            "type": "object",
            "required": ["header_removed", "issues"],
            "additionalProperties": False,
            "properties": {
                "header_removed": {
                    "type": ["string", "null"],
                    "description": "Header text removed (for auditing)",
                },
                # footer 和 header 一样是"识别但不转写"的区域（见 phase3 区域表），
                # Worker 记下移除内容供审计天经地义——schema 却只认 header，
                # 于是一页正常转写会因为多记了一个对称字段而整页校验失败
                # （实测 Mad_acts p190）。补齐对称项。
                "footer_removed": {
                    "type": ["string", "null"],
                    "description": "Footer text removed (for auditing)",
                },
                "issues": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Free-form notes about uncertain pieces on this page",
                },
                "ocr_discrepancies": {
                    "type": "array",
                    "description": "Optional: OCR cross-validation discrepancies",
                },
            },
        },
    },
}


CHAPTER_NOTES_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "chapter_id", "definitions"],
    "additionalProperties": False,
    "properties": {
        "schema_version": {"type": "integer", "enum": [2]},
        "issues": {"type": "array", "items": {"type": "string"}},
        "chapter_id": {"type": "string"},
        "definitions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["anchor", "kind", "displayed_number", "text", "source_page"],
                "additionalProperties": False,
                "properties": {
                    "anchor": {
                        "type": "string",
                        "pattern": r"^\[\^[^\]]+\]$",
                        "description": "Same anchor string as appears in body markers; chapter-wide unique",
                    },
                    "kind": {
                        "type": "string",
                        "enum": MARKER_KINDS,
                    },
                    "displayed_number": {
                        "type": "string",
                        "description": "Printed marker as shown in book: '1', '1bis', '*', '**', '†', …",
                    },
                    "text": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Definition text",
                    },
                    "source_page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "PDF page where the definition appears (foot/endnote region)",
                    },
                    "anchor_page": {
                        "type": ["integer", "null"],
                        "description": "PDF page where the anchor appears in body (may differ from source_page)",
                    },
                    # Provenance stamped by reclassify_footnote.py when this definition was
                    # recovered from a body paragraph the Worker had misclassified as text.
                    "reclassified_from": {
                        "type": "string",
                        "description": "pid (optionally p<page>:pid[offset:]) the text was moved from",
                    },
                    "continued_on_page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "page whose misclassified paragraph was appended as this note's continuation",
                    },
                    "duplicate_dropped_from": {
                        "type": "string",
                        "description": "pid of a body duplicate of this definition that was dropped",
                    },
                    "ocr_recovered": {
                        "type": "boolean",
                        "description": "text (or its continuation) was recovered from OCR under the OCR 重建协议",
                    },
                    # Stamped by renumber_note.py: the text was right but the number was
                    # wrong (OCR mis-pairs number↔block on multi-footnote CJK vertical pages).
                    "renumbered_from": {
                        "type": "string",
                        "description": "the previous (incorrect) anchor this definition carried",
                    },
                    # Stamped by recover_note_from_ocr.py --replace-illegible: the
                    # Worker's own reading was flagged illegible ([?]) and was replaced
                    # from OCR. Keeps the discarded reading for after-the-fact review.
                    "replaced_illegible": {
                        "type": "string",
                        "description": "the discarded illegible reading this text replaced",
                    },
                    # Last resort, operator-authorised: the page image contradicts the
                    # transcription and no OCR source carries the passage at all, so no
                    # verbatim channel can supply the fix. Records what was changed so
                    # the edit is never invisible. Observed cause: a vision model's
                    # collocation prior overriding the pixels (社會教化→社會教育).
                    "operator_visual_correction": {
                        "type": "string",
                        "description": "what the operator corrected from the page image, and why",
                    },
                },
            },
        },
    },
}


# -----------------------------------------------------------------------------
# Legacy v1 schema — kept for already-converted books to remain readable.
# verify_page_json.py picks this when JSON lacks schema_version or has
# schema_version != 2.
# -----------------------------------------------------------------------------
PAGE_JSON_SCHEMA_LEGACY = {
    "type": "object",
    "required": [
        "book_page", "chapter_id", "mode",
        "regions", "content", "continuity_state", "metadata",
    ],
    "additionalProperties": False,
    "properties": {
        "book_page": {"type": "integer", "minimum": 1},
        "chapter_id": {"type": "string"},
        "mode": {"type": "string", "enum": ["vision", "ocr_fallback"]},
        "reason_fallback": {"type": ["string", "null"]},
        "regions": {
            "type": "array",
            "items": {"type": "string", "enum": REGION_KINDS},
        },
        "content": {
            "type": "object",
            "required": ["text_markdown", "footnotes"],
            "additionalProperties": False,
            "properties": {
                "text_markdown": {"type": "string"},
                "footnotes": {
                    "type": "array",
                    "items": {"type": "string", "pattern": r"^\[\^.*\]:"},
                },
                "editorial_notes": {
                    "type": "array",
                    "items": {"type": "string", "pattern": r"^\[\^.*\]:"},
                },
            },
        },
        "continuity_state": {
            "type": "object",
            "required": [
                "open_paragraph", "pending_hyphen", "pending_word",
                "open_footnote_def", "open_blockquote", "open_poetry", "last_marker",
            ],
            "additionalProperties": False,
            "properties": {
                "open_paragraph": {"type": "boolean"},
                "pending_hyphen": {"type": "boolean"},
                "pending_word": {"type": ["string", "null"]},
                "open_footnote_def": {"type": "boolean"},
                "open_blockquote": {"type": "boolean"},
                "open_poetry": {"type": "boolean"},
                "last_marker": {"type": ["string", "null"]},
                "last_endnote_num": {"type": ["integer", "null"]},
            },
        },
        "metadata": {
            "type": "object",
            "required": ["header_removed", "footnotes_found", "continues_from_prev"],
            "additionalProperties": False,
            "properties": {
                "header_removed": {"type": ["string", "null"]},
                "footnotes_found": {"type": "array", "items": {"type": "string"}},
                "continues_from_prev": {"type": "boolean"},
                "ocr_discrepancies": {"type": "array"},
                "issues": {"type": "array"},
            },
        },
    },
}


# Backwards-compat alias — some external code may still `from page_json_schema
# import PAGE_JSON_SCHEMA`. Point it at the legacy schema so old data still
# validates if anything outside this skill consumes it.
PAGE_JSON_SCHEMA = PAGE_JSON_SCHEMA_LEGACY


# Pattern used by the verifier to flag bare Unicode superscripts left in body
BARE_SUPERSCRIPT_CHARS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
import re as _re

# Academic bibliographic edition superscripts prefixing a 4-digit year (e.g. "²1928", "(²1928)", "1963, ²1983, ³1990")
EDITION_YEAR_SUPERSCRIPT_RE = _re.compile(
    r'(?:^|(?<=[\s(\[«"“‘/,;:]))[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2}(?=(?:1[4-9]\d{2}|20\d{2})\b)'
)
_EDITION_ANCHOR_BEFORE_YEAR_RE = _re.compile(
    r'(?:^|(?<=[\s(\[«"“‘/,;:]))\[\^([1-9][0-9]?)\](?=(?:1[4-9]\d{2}|20\d{2})\b)'
)
_DIGIT_TO_SUP = str.maketrans("0123456789", BARE_SUPERSCRIPT_CHARS)


def strip_edition_year_superscripts(text):
    return EDITION_YEAR_SUPERSCRIPT_RE.sub("", str(text or ""))

# Editor symbol order (chapter-scoped, not page-scoped)
EDITOR_SYMBOL_SEQUENCE = ["*", "**", "†", "‡", "§", "||", "¶"]


# ---------------------------------------------------------------------------
# Write-time normalization gate (rebuild/spotcheck chain hardening)
# ---------------------------------------------------------------------------

# Known invalid region spellings seen from rebuild/spotcheck chains → canonical
_REGION_ALIAS = {
    "footnote": "footnote_def",
    "footnotes": "footnote_def",
    "footnote_definition": "footnote_def",
    "footnote_defs": "footnote_def",
    "boilerplate": "paratext",
    "front_matter": "paratext",
    "back_matter": "paratext",
    "copyright": "paratext",
    "colophon": "paratext",
    "promo": "paratext",
    "advertisement": "paratext",
}

_PARA_KIND_ALIAS = {
    # H1 belongs to the chapter title, which assemble_chapter.py emits from
    # chapters.json — a body paragraph can never legitimately be one. Workers
    # still reach for it on part-divider pages (实测 p257：下篇／沒來由的情緒／
    # 情緒的認知主義… 三级)，so demote rather than fail the page.
    "subheading_h1": "subheading_h2",
    "h1": "subheading_h2",
    "h2": "subheading_h2",
    "h3": "subheading_h3",
    "section_title": "subheading_h2",
    "section_heading": "subheading_h2",
    "heading": "subheading_h2",
    "title": "subheading_h2",
    "subheading": "subheading_h2",
    "subsection_title": "subheading_h3",
    "subheading_h4": "subheading_h3",
    "quote": "blockquote",
    "caption": "figure_caption",
    "verse": "poetry",
}

_SYMBOL_MARKERS = set("*†‡§¶|")


def normalize_body_page(page_data):
    """Normalize a body page JSON in place; returns the list of fixes applied.

    Mechanical repairs only — text content is never touched. Targets the
    degradation pattern observed from OCR-rebuild / spotcheck chains:
    wrong pid prefixes (p107_ on page 125), markers as bare strings,
    invalid region enums, missing paragraph_summary.

    Fixes:
      - pid: re-derive from book_page when the prefix mismatches
      - markers: coerce string entries to objects; drop non-spec fields;
        infer missing kind (digits → endnote_num, symbols → editor_symbol)
      - regions: map alias spellings, drop unknown values, dedupe
      - paragraph_summary: derive from paragraphs[] when missing/invalid
    """
    fixes = []
    bp = page_data.get("book_page")
    paras = page_data.get("paragraphs")
    defined_anchors = {
        nd.get("anchor") for nd in (page_data.get("notes_definitions") or [])
        if isinstance(nd, dict) and isinstance(nd.get("anchor"), str)
    }
    if isinstance(bp, int) and isinstance(paras, list):
        prefix = f"p{bp:03d}_"
        for i, para in enumerate(paras, 1):
            if not isinstance(para, dict):
                continue
            pid = para.get("pid")
            if not (isinstance(pid, str) and pid.startswith(prefix)):
                old = pid
                para["pid"] = f"{prefix}{i}"
                fixes.append(f"pid {old!r}→{para['pid']!r}")
            txt = para.get("text")
            if isinstance(txt, str) and _EDITION_ANCHOR_BEFORE_YEAR_RE.search(txt):
                reverted_anchors = set()
                def _revert_edition_anchor(m):
                    anc = f"[^{m.group(1)}]"
                    if anc in defined_anchors:
                        return m.group(0)
                    reverted_anchors.add(anc)
                    return m.group(1).translate(_DIGIT_TO_SUP)
                new_txt = _EDITION_ANCHOR_BEFORE_YEAR_RE.sub(_revert_edition_anchor, txt)
                if new_txt != txt:
                    para["text"] = new_txt
                    fixes.append(f"reverted edition-year anchor(s) {sorted(reverted_anchors)} in {para['pid']}")
                    if isinstance(para.get("markers"), list):
                        para["markers"] = [
                            m for m in para["markers"]
                            if not (isinstance(m, dict) and m.get("anchor") in reverted_anchors and m.get("anchor") not in new_txt)
                        ]
            mk = para.get("markers")
            if isinstance(mk, list):
                new_mk = []
                for m in mk:
                    # 更老的页面把 marker 写成**裸整数**（4）。字符串分支处理不到
                    # 它，页面就一直 schema 不过 → 被剔除出章级对账 → 该页的定义
                    # 全部显示为"孤儿"（实测 Biopolitics ch001：p17 上三个整数
                    # marker 造出三条假的 orphan BLOCKED）。按字符串同规则收编。
                    if isinstance(m, int):
                        fixes.append(f"marker int→obj [^{m}]")
                        m = str(m)
                    if isinstance(m, str):
                        anchor = m if m.startswith("[^") else f"[^{m}]"
                        num = anchor.strip("[]^")
                        kind = ("endnote_num" if num.isdigit()
                                else "editor_symbol")
                        glyph = m.lstrip("[^").rstrip("]")
                        new_mk.append({"anchor": anchor, "kind": kind,
                                       "raw_glyph": glyph})
                        fixes.append(f"marker str→obj {anchor}")
                    elif isinstance(m, dict):
                        cleaned = {k: m[k] for k in ("anchor", "kind", "raw_glyph")
                                   if k in m}
                        # An anchor-less marker carries no information, but it is
                        # schema-invalid, so keeping it fails the whole page and
                        # cascades: the page drops out of the chapter-level
                        # body↔notes reconciliation, whose definitions then look
                        # orphaned (observed ch003: one `{}` marker on p69/p72
                        # produced three unrelated-looking BLOCKEDs). Drop it and
                        # say so — the genuinely missing reference still surfaces
                        # through the normal missing-anchor check.
                        if not cleaned.get("anchor"):
                            fixes.append("dropped anchor-less marker object "
                                         "(Worker emitted an empty marker; the "
                                         "reference itself is still missing)")
                            continue
                        # 缺 kind、或 kind 取了非法值（实测 Worker 会拿区域名
                        # "footnote_def" 当 kind 用）都按 anchor 形态推断。
                        if "anchor" in cleaned and cleaned.get("kind") not in MARKER_KINDS:
                            old_kind = cleaned.get("kind")
                            num = str(cleaned["anchor"]).strip("[]^")
                            cleaned["kind"] = ("endnote_num" if num.isdigit()
                                               else "editor_symbol")
                            fixes.append(
                                f"marker kind {old_kind!r}→{cleaned['kind']!r} "
                                f"for {cleaned['anchor']}" if old_kind
                                else f"marker kind inferred {cleaned['anchor']}")
                        if cleaned != m:
                            fixes.append(f"marker fields pruned {m.get('anchor')}")
                        new_mk.append(cleaned)
                    else:
                        new_mk.append(m)
                # 同一锚点只保留一条：verify 要求正文里的每个锚点在 markers[] 中
                # 恰好出现一次。重复的来路很实在——旧格式的裸整数被收编成对象时，
                # 修复流程可能已经为同一锚点补过一条（实测 Biopolitics p17）。
                seen, deduped = set(), []
                for mk_obj in new_mk:
                    a = mk_obj.get("anchor")
                    if a in seen:
                        fixes.append(f"dropped duplicate marker {a}")
                        continue
                    seen.add(a)
                    deduped.append(mk_obj)
                para["markers"] = deduped

    regions = page_data.get("regions")
    if isinstance(regions, list):
        seen, out = set(), []
        for r in regions:
            r2 = _REGION_ALIAS.get(r, r)
            if r2 != r:
                fixes.append(f"region {r!r}→{r2!r}")
            if r2 in REGION_KINDS and r2 not in seen:
                seen.add(r2)
                out.append(r2)
            elif r2 not in REGION_KINDS:
                fixes.append(f"region dropped {r!r}")
        if out != regions:
            page_data["regions"] = out

    if isinstance(paras, list) and paras:
        cfp = bool(paras[0].get("continues_from_prev"))
        ctn = bool(paras[-1].get("continues_to_next"))
        summary = {"continues_from_prev": cfp, "continues_to_next": ctn,
                   "complete_paragraph_count": max(0, len(paras) - int(cfp) - int(ctn))}
        if page_data.get("paragraph_summary") != summary:
            page_data["paragraph_summary"] = summary
            fixes.append("paragraph_summary derived from paragraphs[]")
    elif (isinstance(paras, list) and not paras
          and page_data.get("paragraph_summary") is None
          and set(page_data.get("regions") or []) & {"blank", "paratext"}):
        page_data["paragraph_summary"] = {
            "continues_from_prev": False,
            "continues_to_next": False,
            "complete_paragraph_count": 0,
        }
        fixes.append("paragraph_summary zero-initialized for empty blank/paratext page")

    # schema_version: a v2-shaped page that simply omits the field gets validated
    # against the LEGACY v1 schema and fails on a field v2 never had (observed
    # ch010 p239/p240: "'content' is a required property"). Stamp it when the
    # page is unmistakably v2-shaped — paragraphs[] with pid/kind entries.
    if page_data.get("schema_version") != 2 and isinstance(paras, list) and paras \
            and all(isinstance(p, dict) and "pid" in p and "kind" in p for p in paras):
        page_data["schema_version"] = 2
        fixes.append("schema_version stamped 2 (v2-shaped page was missing it)")

    # Paragraph kind: the Worker invents plausible-but-unlisted names
    # (observed ch010 p230: "section_title"). Map the known synonyms onto the
    # canonical enum rather than failing the whole page.
    if isinstance(paras, list):
        for p in paras:
            if not isinstance(p, dict):
                continue
            k = p.get("kind")
            if k in PARAGRAPH_KINDS or k is None:
                continue
            k2 = _PARA_KIND_ALIAS.get(k)
            if k2:
                p["kind"] = k2
                fixes.append(f"paragraph kind {k!r}→{k2!r} for {p.get('pid')}")

    # Note-definition kind: the Worker sometimes borrows a REGION name for it
    # (observed ch006 p116: kind="footnote_def", which is a legal region but not
    # a legal kind). Coerce with the same rule used for markers — numeric anchor
    # → endnote_num, symbol anchor → editor_symbol — so one vocabulary slip does
    # not fail the page and cascade into the chapter-level reconciliation.
    nds = page_data.get("notes_definitions")
    if isinstance(nds, list):
        for nd in nds:
            if not isinstance(nd, dict):
                continue
            k = nd.get("kind")
            if k in MARKER_KINDS:
                continue
            num = str(nd.get("anchor", "")).strip("[]^")
            nd["kind"] = "endnote_num" if num.isdigit() else "editor_symbol"
            fixes.append(f"note kind {k!r}→{nd['kind']!r} for {nd.get('anchor')}")

    # displayed_number is the PRINTED marker, so it is a string ("1", "1bis", "*").
    # A Worker that emits it as a bare int (observed ch010: 134) fails the schema
    # and takes the whole notes file down with it.
    for nd in (nds if isinstance(nds, list) else []):
        if isinstance(nd, dict) and isinstance(nd.get("displayed_number"), (int, float)):
            old = nd["displayed_number"]
            nd["displayed_number"] = str(int(old))
            fixes.append(f"displayed_number {old!r}→{nd['displayed_number']!r}")

    return fixes
