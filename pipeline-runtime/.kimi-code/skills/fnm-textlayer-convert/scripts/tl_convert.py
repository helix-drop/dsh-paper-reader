#!/usr/bin/env python3
"""tl_convert.py — deterministic born-digital text-layer → fnm-ai-convert v2 artifacts.

Branch of fnm-ai-convert for PDFs with a reliable embedded text layer (NOT
scans): no vision transcription. Extraction is deterministic (PyMuPDF span
geometry + font metrics); every downstream gate of fnm-ai-convert
(gate_check / verify_page_json / assemble_chapter / verify_output /
assemble_book) runs unchanged.

Subcommands:
  prepare  — font metrics, toc.json, book_analysis.json, chapters.json
  extract  — edits/body/page_NNN.json + edits/notes/chapter_NNN.json
             + raw_pages{,_paddle,_mineru}.json + worker_audit.jsonl records
  all      — prepare + extract

Usage:
  python3 tl_convert.py <book_dir> prepare [--force]
  python3 tl_convert.py <book_dir> extract [--force]

Provenance: body/notes JSON are written only by this script and are bound to
worker_audit.jsonl records (task="textlayer_extract", whitelisted in
gate_check.py) written AFTER the files land, so body_hashes/notes_sha256
match. Any later content change must re-run extract (deterministic), never
hand-edit — same discipline as the vision path.
"""

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import fitz  # PyMuPDF

FNM_SCRIPTS = Path(__file__).resolve().parents[1].parent / "fnm-ai-convert" / "scripts"
if str(FNM_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(FNM_SCRIPTS))
from worker_call import write_audit              # noqa: E402
from marker_evidence import file_hash            # noqa: E402
from page_json_schema import normalize_body_page  # noqa: E402

SOFT_HYPHEN = "­"
# Sentence terminators for the cross-page continuation heuristic
# (German + English essays; « closes German guillemet quotes).
TERMINATORS = tuple('.!?:;…»«”"\'’)]')

# PyMuPDF span flags
F_SUP = 1
F_ITALIC = 2
F_BOLD = 16


# ---------------------------------------------------------------------------
# Font metrics (auto-detected in prepare, stored in book_analysis.json)
# ---------------------------------------------------------------------------

def detect_metrics(doc):
    """Histogram-based font metric detection. Returns a metrics dict that
    `extract` later consumes from book_analysis.json (auditable, overridable).
    """
    sizes = Counter()
    bold_sizes = Counter()
    fonts_at_body = Counter()
    for page in doc:
        ph = page.rect.height
        d = page.get_text("dict")
        for b in d["blocks"]:
            if b["type"] != 0:
                continue
            for l in b["lines"]:
                for s in l["spans"]:
                    t = s["text"].strip()
                    if not t:
                        continue
                    # exclude header/footer zones — running heads and DOI
                    # boilerplate fonts must not compete in the histogram
                    if s["bbox"][1] < 0.07 * ph or s["bbox"][1] > 0.90 * ph:
                        continue
                    sz = round(s["size"], 1)
                    sizes[sz] += len(t)
                    if s["flags"] & F_BOLD:
                        bold_sizes[sz] += len(t)
    if not sizes:
        raise RuntimeError("no text layer found — this PDF needs the vision pipeline")
    body = sizes.most_common(1)[0][0]
    for page in doc:
        ph = page.rect.height
        for b in page.get_text("dict")["blocks"]:
            if b["type"] != 0:
                continue
            for l in b["lines"]:
                for s in l["spans"]:
                    if (s["text"].strip() and round(s["size"], 1) == body
                            and 0.07 * ph <= s["bbox"][1] <= 0.90 * ph):
                        fonts_at_body[s["font"].split("-")[0]] += len(s["text"])
    body_font = fonts_at_body.most_common(1)[0][0] if fonts_at_body else None

    def modal_in(lo, hi):
        cands = [(sz, n) for sz, n in sizes.items() if lo <= sz / body <= hi]
        return max(cands, key=lambda x: x[1])[0] if cands else None

    def_num_cand = modal_in(0.40, 0.70)  # 0.674 for Neuropsycho (6.4/9.5)
    footnote_size = None
    if def_num_cand is not None:
        # digit purity: real def-number sizes are ~all digits; hyphenation
        # fragments (Dialogue's 5.2pt "edron"/"ant") are not
        digit_chars = total_chars = 0
        fn_line_sizes = Counter()
        for page in doc:
            ph = page.rect.height
            for b in page.get_text("dict")["blocks"]:
                if b["type"] != 0:
                    continue
                for l in b["lines"]:
                    has_defnum = False
                    for s in l["spans"]:
                        t = s["text"].strip()
                        if t and round(s["size"], 1) == def_num_cand \
                                and 0.07 * ph <= s["bbox"][1] <= 0.90 * ph:
                            total_chars += len(t)
                            digit_chars += sum(ch.isdigit() for ch in t)
                            if t.isdigit() and s["bbox"][0] < 70:
                                has_defnum = True
                    if has_defnum:
                        # the footnote TEXT size co-occurs with def numbers
                        for s in l["spans"]:
                            if s["text"].strip() and round(s["size"], 1) != def_num_cand:
                                fn_line_sizes[round(s["size"], 1)] += len(s["text"])
        if total_chars == 0 or digit_chars / total_chars < 0.6:
            def_num_cand = None
        elif fn_line_sizes:
            # co-occurrence beats the histogram: Neuropsycho's footnote text
            # (8.5pt, 213k chars) loses to an unrelated 8.0pt class otherwise
            footnote_size = fn_line_sizes.most_common(1)[0][0]
    if footnote_size is None:
        footnote_size = modal_in(0.70, 0.88)

    metrics = {
        "body_size": body,
        "body_font": body_font,                    # family prefix, e.g. "AldusNovaPro"
        "footnote_size": footnote_size,
        "def_num_size": def_num_cand,                  # footnote def number (5.3)
        "blockquote_size": (lambda bq: None if bq == footnote_size else bq)(
            modal_in(0.88, 0.97)),                     # block quotes (9.5)
        "h3_min_ratio": 1.02,                        # bold && size > body*1.02 → h3
        "h2_min_ratio": 1.20,                        # bold && size >= body*1.20 → h2
        "header_max_y_ratio": 0.07,                  # running head zone
        "footer_min_y_ratio": 0.90,                  # page number / boilerplate zone
    }
    return metrics, sizes, bold_sizes


# ---------------------------------------------------------------------------
# Span/line machinery
# ---------------------------------------------------------------------------

class Line:
    __slots__ = ("y0", "x0", "spans")

    def __init__(self, y0, x0, spans):
        self.y0, self.x0, self.spans = y0, x0, spans


def page_lines(page):
    """All text lines of a page, merging line objects that share a baseline
    (PyMuPDF splits differently-styled fragments — e.g. a heading number —
    into separate blocks). Sorted top-down, left-right. Line x0 is measured
    over NON-BLANK spans only: publishers pad closing/address lines with a
    whitespace span at the flush margin (p32), which would fake flushness."""
    raw = []
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for l in b["lines"]:
            direction = l.get("dir", (1.0, 0.0))
            if abs(direction[0]) < 0.5:
                # Skip vertically rotated margin watermarks / spine labels (e.g. Cairn.info).
                continue
            spans = [s for s in l["spans"] if s["text"]]
            if not spans:
                continue
            visible = [s for s in spans if s["text"].strip()]
            if not visible:
                continue
            # y0 from the DOMINANT-size spans (most characters): a 30pt
            # drop cap or a raised 6.5pt superscript marker must not lift
            # the line's effective top — the prose's own y0 is the real one
            sz_chars = {}
            for s in visible:
                sz = round(s["size"], 1)
                sz_chars[sz] = sz_chars.get(sz, 0) + len(s["text"].strip())
            dom = max(sz_chars.items(), key=lambda kv: kv[1])[0]
            y0 = min(s["bbox"][1] for s in visible
                     if round(s["size"], 1) == dom)
            x0 = min(s["bbox"][0] for s in visible)
            raw.append(Line(y0, x0, sorted(spans, key=lambda s: s["bbox"][0])))
    raw.sort(key=lambda ln: (ln.y0, ln.x0))
    merged = []
    for ln in raw:
        # Merge adjacent style fragments only; a large gutter separates columns.
        previous_right = max((s["bbox"][2] for s in merged[-1].spans), default=0) if merged else 0
        join_gap = max((s["size"] for s in ln.spans), default=10) * 1.5
        if merged and abs(ln.y0 - merged[-1].y0) <= 2.0 and 0 <= ln.x0 - previous_right <= join_gap:
            prev = merged[-1]
            prev.spans = sorted(prev.spans + ln.spans, key=lambda s: s["bbox"][0])
            prev.x0 = min(prev.x0, ln.x0)
            prev.y0 = min(prev.y0, ln.y0)
        else:
            merged.append(ln)
    return merged


def _line_x1(ln):
    vis = [s for s in ln.spans if s["text"].strip()]
    return max((s["bbox"][2] for s in vis), default=ln.x0)


def order_reading_columns(lines, page_width):
    """Reorder horizontal lines into column reading order on two-column pages/bands.

    Single-column pages and full-width bands are preserved verbatim. Large vertical
    section breaks (e.g. bibliography followed by NOTES) split bands first so each
    two-column band reads left-column top-to-bottom, then right-column top-to-bottom.
    """
    if len(lines) < 6 or not page_width:
        return list(lines)
    deltas = [b.y0 - a.y0 for a, b in zip(lines, lines[1:]) if 3.0 < (b.y0 - a.y0) < 30.0]
    step = statistics.median(deltas) if deltas else 12.0
    gap_thresh = max(26.0, step * 2.5)

    sections = []
    cur = [lines[0]]
    max_y = lines[0].y0
    for ln in lines[1:]:
        if ln.y0 - max_y > gap_thresh:
            sections.append(cur)
            cur = [ln]
            max_y = ln.y0
        else:
            cur.append(ln)
            if ln.y0 > max_y:
                max_y = ln.y0
    sections.append(cur)

    def reorder_section(sec):
        if len(sec) < 6:
            return sec
        lo = page_width * 0.35
        hi = page_width * 0.65
        step_x = max(2.0, page_width / 200.0)
        best = None
        x = lo
        while x <= hi:
            left_n = right_n = cross_n = 0
            for ln in sec:
                x0, x1 = ln.x0, _line_x1(ln)
                if x1 <= x - 2.0:
                    left_n += 1
                elif x0 >= x + 2.0:
                    right_n += 1
                else:
                    cross_n += 1
            if left_n >= 3 and right_n >= 3:
                score = (min(left_n, right_n), -cross_n, -abs(x - page_width * 0.5))
                if best is None or score > best[0]:
                    best = (score, x)
            x += step_x
        if best is None:
            return sec
        split_x = best[1]
        out = []
        run = []

        def flush(group):
            if not group:
                return
            left = [ln for ln in group if _line_x1(ln) <= split_x - 2.0]
            right = [ln for ln in group if ln.x0 >= split_x + 2.0]
            if len(left) >= 3 and len(right) >= 3:
                ly0, ly1 = min(ln.y0 for ln in left), max(ln.y0 for ln in left)
                ry0, ry1 = min(ln.y0 for ln in right), max(ln.y0 for ln in right)
                overlap = min(ly1, ry1) - max(ly0, ry0)
                paired = sum(1 for rln in right if any(abs(rln.y0 - lln.y0) <= step * 1.6 for lln in left))
                lw = max(_line_x1(ln) for ln in left) - min(ln.x0 for ln in left)
                rw = max(_line_x1(ln) for ln in right) - min(ln.x0 for ln in right)
                if overlap > step and paired >= 3 and lw >= page_width * 0.15 and rw >= page_width * 0.15:
                    out.extend(sorted(left, key=lambda l: (l.y0, l.x0)))
                    out.extend(sorted(right, key=lambda l: (l.y0, l.x0)))
                    return
            out.extend(group)

        for ln in sec:
            x0, x1 = ln.x0, _line_x1(ln)
            if x1 <= split_x - 2.0 or x0 >= split_x + 2.0:
                run.append(ln)
            else:
                flush(run)
                run = []
                out.append(ln)
        flush(run)
        return out

    ordered = []
    for sec in sections:
        ordered.extend(reorder_section(sec))
    return ordered


def extend_fn_zone(content, metrics, page_height=None):
    """Bottom-up footnote zone model. The zone = the CONTIGUOUS run of
    band-size lines ending at the page's last content line, family-agnostic
    (real zones mix families — Dialogue p125's TimesNewRoman entries among
    BookmanOldStyle). Two guards:
    - the zone must start below 45% of the page height, else the page is a
      small-print page (Nomos p3's editorial board) and NOTHING is a footnote;
    - stray fn-classified lines above the zone (e.g. a small diagram fragment
      mid-page, p238's y=255 line) are not footnote content → body.
    """
    fs = metrics.get("footnote_size")
    if fs is None:
        return content
    bs0 = metrics.get("blockquote_size")

    def in_band(ln):
        # dominant size by CHARACTERS, not span count — a def-start line is
        # (one tiny digit span + one long text span), a span-count tie picks
        # the number and the walk stops dead (Nomos p23). The upper cap must
        # stay below body size even when no separate blockquote size exists
        # (Neuropsycho: fn text 8.5, body 9.5 — an uncapped band swallows
        # body lines at the page bottom)
        upper = (bs0 - 0.3) if bs0 is not None else metrics["body_size"] * 0.96
        szc = Counter()
        for s in ln.spans:
            if s["text"].strip():
                szc[round(s["size"], 1)] += len(s["text"])
        dom_sz = szc.most_common(1)[0][0] if szc else 99.0
        return abs(dom_sz - fs) < 1.2 and dom_sz < upper

    out = list(content)
    n = len(out)
    zone_start = n
    i = n - 1
    while i >= 0:
        kind, ln = out[i]
        if not in_band(ln):
            # tolerate ONE short non-band tail line (a def's last line set at
            # blockquote size by sloppy typesetting — "p. 35.", "1891.") if
            # band lines follow above
            if i == n - 1 and i > 0 and in_band(out[i - 1][1]) \
                    and len("".join(s["text"] for s in ln.spans).strip()) < 30:
                out[i] = ("fn_text", ln)
                zone_start = i
                i -= 1
                continue
            break
        if kind in ("body", "blockquote"):
            out[i] = ("fn_text", ln)   # pull band lines into the zone
        zone_start = i
        i -= 1
    if zone_start == n:
        # no band lines at the bottom → no footnote zone at all
        return [("body" if k in ("fn_def_start", "fn_text") else k, ln)
                for k, ln in out]
    if page_height and out[zone_start][1].y0 < 0.45 * page_height:
        # zone implausibly tall: a small-print page (Nomos p3 editorial
        # board), not footnotes — UNLESS it carries a numbered def start
        # (p99's zone legitimately covers half the page, "1. Article…" inside)
        has_def_start = any(
            re.match(r"^\s*(\d{1,2}|[IVXl!])(?:\s?[.)]\s?|\s+(?=[A-ZÀ-Þ«»*]))",
                     "".join(s["text"] for s in ln.spans if s["text"].strip()))
            for _k, ln in out[zone_start:])
        if not has_def_start:
            return [("body" if k in ("fn_def_start", "fn_text") else k, ln)
                    for k, ln in out]
    # family anchor: a zone with NO body-family line at all is a small-print
    # block, not a footnote zone (Nomos p3 board and p5 imprint — both Rotis;
    # the family-agnostic walk exists to pull MIXED-family lines into zones
    # anchored by at least one body-family line, e.g. Dialogue p125)
    bf = metrics.get("body_font")
    if bf:
        def _fam_ok(ln):
            szc = Counter()
            for s in ln.spans:
                if s["text"].strip():
                    szc[round(s["size"], 1)] += len(s["text"])
            dom_sz = szc.most_common(1)[0][0] if szc else 99.0
            main = next((s for s in ln.spans
                         if s["text"].strip() and round(s["size"], 1) == dom_sz),
                        None)
            return main is not None and main["font"].split("-")[0] == bf
        if not any(_fam_ok(ln) for _k, ln in out[zone_start:]):
            return [("body" if k in ("fn_def_start", "fn_text") else k, ln)
                    for k, ln in out]
    for j in range(zone_start):
        kind, ln = out[j]
        if kind in ("fn_def_start", "fn_text"):
            out[j] = ("body", ln)  # stray above the zone
    return out



def _norm_head(txt):
    """Normalize a header/footer-zone line for recurrence matching:
    lowercase, fold apostrophe variants (French typographers mix l’/l'),
    collapse whitespace, strip a LEADING or TRAILING standalone foliation
    token (arabic or roman). The token must be space-bounded so real words
    are never eaten ('miles' and 'dokumententeil' stay intact)."""
    t = txt.lower()
    t = re.sub(r"[’‘ʼ`´]", "'", t)
    t = re.sub(r"\s+'", "'", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(\d{1,4}|[ivxlcdm]{2,7})\s+", "", t)
    t = re.sub(r"\s(\d{1,4}|[ivxlcdm]{2,7})$", "", t)
    return t.strip()


def _norm_head_strict(txt):
    """Recurrence key WITHOUT numeral stripping (see _norm_head): opener
    labels must stay distinct from one another ('c h a p t e r vii' vs
    '…viii') while title-echo running heads keep matching exactly."""
    t = txt.lower()
    t = re.sub(r"[’‘ʼ`´]", "'", t)
    t = re.sub(r"\s+'", "'", t)
    return re.sub(r"\s+", " ", t).strip()


def _spaced_caps(txt):
    """True for spaced-caps running heads and opener labels: every token a
    single capital letter or a separator ("V . T H E"), tolerating ONE
    multi-char all-caps/numeral token ("C H A P T E R VII")."""
    toks = txt.split()
    if len(toks) < 4:
        return False
    multi = 0
    for t in toks:
        if re.fullmatch(r"[A-ZÀ-Þ0-9][.:]?|[.:;/–—]", t):
            continue
        if re.fullmatch(r"[A-ZÀ-Þ0-9]{2,4}[.:]?", t):
            multi += 1
            continue
        return False
    return multi <= 1


_ROMAN_RE = re.compile(r"[ivxlcdm]{1,7}\.?")


def _unspace_caps(txt):
    """Collapse a spaced-caps heading to normal words. Letter runs collapse
    first ('CHAPTER', 'PARTTWO'), then every collapsed all-caps unit is
    segmented against the book's own vocabulary (greedy longest match,
    roman numerals kept whole) — the spacing style carries no reliable
    word-boundary signal, the vocabulary does:
    'C H A P T E R VII' → 'CHAPTER VII', 'P A R T O N E' → 'PART ONE',
    'I X . M O R A L' → 'IX. MORAL'."""

    def segment(s):
        """Vocab-segment a collapsed all-caps string; None when it stalls
        (caller keeps the raw string)."""
        low = s.lower()
        out, i = [], 0
        while i < len(low):
            best = None
            for j in range(len(low), i, -1):
                cand = low[i:j]
                if _ROMAN_RE.fullmatch(cand) \
                        or _WRAP_VOCAB.get(cand, 0) >= 1:
                    best = cand
                    break
            if best is None:
                return None
            out.append(s[i:i + len(best)])
            i += len(best)
        return out

    units, buf = [], ""
    for t in txt.split():
        if re.fullmatch(r"[A-ZÀ-Þ0-9]", t):
            buf += t
        elif t in (".", ":"):
            if buf:
                units.append(buf + t)
                buf = ""
            elif units:
                units[-1] += t
            else:
                units.append(t)
        else:
            if buf:
                units.append(buf)
                buf = ""
            units.append(t)
    if buf:
        units.append(buf)
    out = []
    for u in units:
        core = u.rstrip(".:")
        trail = u[len(core):]
        if re.fullmatch(r"[A-ZÀ-Þ0-9]{2,}", core):
            seg = segment(core)
            out.append((" ".join(seg) if seg else core) + trail)
        else:
            out.append(u)
    return " ".join(out)


def line_kind(line, metrics, page_height):
    """Classify a merged line: header / footer / fn_def_start / fn_text /
    h2 / h3 / blockquote / body."""
    body = metrics["body_size"]
    spans = line.spans
    max_sz = max(round(s["size"], 1) for s in spans)
    # dominant style = the size carrying the most CHARACTERS on the line —
    # the longest single span is fragile when hyphenation fragments
    # ("éjerine" at 5.2pt) outweigh the real text size (p314 footnotes)
    sz_chars = Counter()
    for s in spans:
        if s["text"].strip():
            sz_chars[round(s["size"], 1)] += len(s["text"])
    dom_sz = max(sz_chars.items(), key=lambda kv: kv[1])[0] if sz_chars else max_sz
    main = max((s for s in spans if round(s["size"], 1) == dom_sz),
               key=lambda s: len(s["text"]), default=max(spans, key=lambda s: len(s["text"])))
    main_sz = dom_sz
    txt_joined = " ".join(s["text"] for s in line.spans).strip()
    if line.y0 < metrics["header_max_y_ratio"] * page_height:
        # A top-zone line is a running header only when its text RECURS
        # across the book (computed in a global pre-pass) or it is a bare
        # foliation number — a page's first body line sits just as high on
        # books whose running head floats at the very top (Dialogue: body
        # starts at y≈29, header at y≈10) and must not be eaten.
        txt = " ".join(s["text"] for s in line.spans).strip()
        norm = _norm_head(txt)
        if re.fullmatch(r"\d{1,4}|[ivxlcdm]{1,6}\.?", norm):
            return "header"
        hmap = metrics.get("_header_texts")
        if hmap is not None:
            if norm in hmap:
                return "header"
            # not a recurring header → fall through to normal classification
            # (a unique first body line at the top is NOT forced to "body" —
            # it may be a blockquote, p239's quote-opener taught this)
        else:
            # no recurrence map (single-page debug): old zone behavior
            return "header"
    elif line.y0 < 0.12 * page_height:
        # the 7–12% band handles ONLY spaced-caps lines (everything else
        # classifies exactly as if the band did not exist — before this
        # band was added, lines here were never headers, and opener TITLE
        # BLOCKS that coincide with the running head's text must keep
        # their footnote markers: Nomos p140 "Pain and Time 1"). A
        # spaced-caps line is a header when its EXACT spaced form recurs
        # (title echoes "I X . M O R A L…"); a non-recurrent one is a
        # chapter/part opener label ("C H A P T E R VII") → heading.
        if _spaced_caps(txt_joined):
            smap = metrics.get("_header_texts_strict")
            if smap is not None and _norm_head_strict(txt_joined) in smap:
                return "header"
            return "h3"
    # a standalone spaced-caps line anywhere else ("P A R T O N E" on a part
    # divider) is a label, never prose — heading, not body
    if _spaced_caps(txt_joined):
        return "h3"
    # Footnote classification additionally requires the BODY FONT FAMILY:
    # front-matter pages set whole lists (editorial board, imprint) in a
    # small sans that coincides with the footnote size — without the family
    # check they are silently swallowed as "footnote text". fn checks come
    # BEFORE the footer zone: on some books the footnote block extends into
    # the bottom 10% of the page (Dialogue), and zone-first classification
    # would eat the footnote tail as footer.
    bf = metrics.get("body_font")

    def _body_family(span):
        return bf is None or span["font"].split("-")[0] == bf

    # footnote candidates only below the top quarter of the page — a lone
    # symbol at running-head height (Dialogue p65's "*" at y=38) must never
    # be treated as footnote content
    ds = (metrics["def_num_size"] if line.y0 > 0.25 * page_height else None)
    # footnote definition start: tiny digit span at left edge of the line
    if ds is not None:
        first = spans[0]
        if (abs(round(first["size"], 1) - ds) < 0.3
                and first["text"].strip().isdigit()
                and first["bbox"][0] < 70
                and _body_family(first)):
            return "fn_def_start"
    fs = metrics["footnote_size"] if line.y0 > 0.25 * page_height else None
    bs0 = metrics.get("blockquote_size")
    # fn band: the zone can MIX sizes (Dialogue: 6.5-8.0pt in one zone) —
    # point tolerance around fs is not enough; accept anything clearly
    # below blockquote size and within 1.2pt of the footnote anchor size.
    upper = (bs0 - 0.3) if bs0 is not None else body * 0.96
    if fs is not None and _body_family(main) \
            and abs(main_sz - fs) < 1.2 \
            and main_sz < upper:
        return "fn_text"
    if line.y0 > metrics["footer_min_y_ratio"] * page_height:
        # Same recurrence discipline as the header: a bottom-zone line is a
        # footer only if it's a bare foliation or recurring boilerplate —
        # on books whose body runs to y≈505 of 540 (Dialogue) the last body
        # lines land in the bottom 10% and must not be eaten.
        txt = " ".join(s["text"] for s in line.spans).strip()
        norm = _norm_head(txt)
        if re.fullmatch(r"\d{1,4}|[ivxlcdm]{1,6}\.?", norm):
            return "footer"
        fmap = metrics.get("_footer_texts")
        if fmap is not None:
            if norm in fmap:
                return "footer"
            # not recurring boilerplate → fall through to normal
            # classification (last body lines can land in the bottom 10%)
        else:
            return "footer"
    # bare foliation sitting just above the positional footer zone — some
    # books place the page number at ~87-88% page height (post-revolutionary
    # y=579/666), the 90% cut misses it and a lone digit becomes a fake
    # body line / fake notes-section heading
    if line.y0 > 0.85 * page_height:
        txt_fol = " ".join(s["text"] for s in line.spans).strip()
        if re.fullmatch(r"\d{1,4}|[ivxlcdm]{1,6}\.?", txt_fol):
            return "footer"
    # Headings: bold AND (different font family from body at near-body size
    # — e.g. TheSansC5 SemiBold 10.1pt "4.2." headings vs AldusNovaPro body —
    # or simply larger). The size floor keeps bold sans boilerplate (imprint
    # URLs like "verlag-alber.de" at 8.5pt) from becoming fake headings,
    # while fully-bold body-family lines (Abstracts bylines) stay body text.
    bold = bool(main["flags"] & F_BOLD) or bool(
        re.search(r"Bold|Black|Heavy|SemiBold|Demi", main["font"]))
    nonbody_font = (bf is not None and main["font"].split("-")[0] != bf
                    and max_sz >= body * 0.95)
    if bold and (nonbody_font or max_sz > body * metrics["h3_min_ratio"]):
        if max_sz >= body * metrics["h2_min_ratio"]:
            return "h2"
        return "h3"
    if not bold and main_sz >= body * metrics["h2_min_ratio"] \
            and line.y0 < 0.35 * page_height:
        # large non-bold opener display lines (Madness's 16/18pt roman
        # chapter/part titles). DOMINANT size, not max span size — a 36pt
        # drop cap inside a prose line must not turn the line into a heading.
        return "h2"
    if not bold and main_sz > body * metrics["h3_min_ratio"] \
            and main_sz > body * 1.05:
        # non-bold section heading (post-revolutionary's 12pt Berkeley-Medium
        # heads — "Medium" is this family's REGULAR weight, the bold-name
        # rule can't see them). Dominant size, so drop caps and stray
        # large spans inside prose lines don't qualify.
        return "h3"
    bs = metrics["blockquote_size"]
    if bs is not None and abs(main_sz - bs) < 0.3:
        return "blockquote"
    return "body"


_SUP_GLYPH_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+")
_SUP_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def anchor_fmt(metrics, pno, num):
    """Anchor scheme: per_page-numbered books use page-scoped anchors
    ([^p008_1], the vision pipeline's convention for those books) because
    numbering restarts on every page; per_chapter books use plain [^N]."""
    if metrics.get("note_numbering") == "per_page":
        return f"[^p{pno:03d}_{num}]"
    return f"[^{num}]"


def marker_kind(metrics):
    return ("page_footnote_num" if metrics.get("note_numbering") == "per_page"
            else "endnote_num")


def span_md(span, body_size, in_note=False, issues=None, emphasis=True,
            metrics=None, pno=None):
    """Render one span as markdown. Returns (text, marks) with
    marks = [(digits, raw_glyph)]. Two marker styles are recognized:
    font-flag superscript spans (Nomos) and Unicode superscript glyphs
    (¹²³…) inside ordinary text spans (Dialogue/Mad_acts). Superscripts
    inside footnote definitions are cross-references and stay plain.
    emphasis=False for heading paragraphs (heading level carries the style;
    a fully bold heading font must not become ** noise)."""
    t = span["text"]
    if not t:
        return "", []
    stripped = t.strip()

    def fmt(num):
        return anchor_fmt(metrics or {}, pno or 0, num)

    if (span["flags"] & F_SUP) and round(span["size"], 1) < 0.95 * body_size:
        if in_note:
            return t, []
        if stripped.isdigit():
            lead = t[: len(t) - len(t.lstrip())]
            trail = t[len(t.rstrip()):]
            return lead + fmt(stripped) + trail, [(stripped, stripped)]
        if stripped:
            if issues is not None:
                issues.append(f"non-numeric superscript {stripped!r} rendered as plain text")
            return t, []
        return "", []
    # Unicode superscript glyph runs inside the text
    if not in_note and _SUP_GLYPH_RE.search(t):
        marks = []

        def _rep(m):
            num = m.group(0).translate(_SUP_TRANS)
            marks.append((num, m.group(0)))
            return fmt(num)

        t = _SUP_GLYPH_RE.sub(_rep, t)
        stripped = t.strip()
        if not stripped:
            return t, marks
        italic = bool(span["flags"] & F_ITALIC) or "Italic" in span["font"]
        bold = bool(span["flags"] & F_BOLD)
        lead = t[: len(t) - len(t.lstrip())]
        trail = t[len(t.rstrip()):]
        core = t.strip()
        if emphasis:
            if italic and bold:
                core = f"***{core}***"
            elif italic:
                core = f"*{core}*"
            elif bold:
                core = f"**{core}**"
        return lead + core + trail, marks
    if not emphasis:
        return t, []
    italic = bool(span["flags"] & F_ITALIC) or "Italic" in span["font"]
    bold = bool(span["flags"] & F_BOLD)
    if not stripped:
        return t, []
    lead = t[: len(t) - len(t.lstrip())]
    trail = t[len(t.rstrip()):]
    core = t.strip()
    # A line-final soft hyphen must stay at the very END of the rendered line
    # so join_lines can see and resolve it — even when the word is emphasised
    # ("*Psycho­* / *analyse*" would otherwise keep an invisible U+00AD inside
    # the asterisks and break the join).
    shy = ""
    if core.endswith(SOFT_HYPHEN):
        core = core[:-1]
        shy = SOFT_HYPHEN
        trail = ""
    if italic and bold:
        core = f"***{core}***"
    elif italic:
        core = f"*{core}*"
    elif bold:
        core = f"**{core}**"
    return lead + core + shy + trail, []


def baseline_gap(gaps):
    """Robust per-page line pitch: mean of the LARGEST cluster of mutually
    close vertical gaps. min() is poisoned by phantom tight pairs (p238's
    5.8pt, p5's 8.0pt from a side note), the median breaks when half the
    gaps are paragraph spacing (p22), and count≥3-rounded fails on pages
    whose line pitch jitters (p5: 10.0/10.2/10.4/10.6 each twice)."""
    if not gaps:
        return 13.0
    gs = sorted(gaps)
    best = [gs[0]]
    cur = [gs[0]]
    for g in gs[1:]:
        if g - cur[-1] <= 0.7:
            cur.append(g)
        else:
            if len(cur) > len(best):
                best = cur
            cur = [g]
    if len(cur) > len(best):
        best = cur
    return sum(best) / len(best)


# Book-level vocabulary for wrap-hyphen resolution (textlayer branch only).
# Populated by run_extract/run_prepare from the document's own text; empty
# means legacy behavior (every line-end "-" before a lowercase letter is
# treated as lexical).
_WRAP_VOCAB = {}
_WRAP_STRIP = "-’'.,;:!?()[]}\"”“*"
_WRAP_SUFFIX = re.compile(
    r"(ing|tion|sion|ment|ness|ity|ies|ism|ist|ence|ance|ious|ous|ical|ic|al"
    r"|ed|er|est|ors|age|ude|acy|ery|ory|ive|ure|dom|ship|hood|ward|less|ful"
    r"|ly|es|s)$")
_WRAP_PREFIXES = frozenset(
    "under over re de pre post anti non sub super inter counter mis dis un "
    "in im en em be out fore mid semi multi pseudo quasi trans cross co pro "
    "ex sur para extra ultra infra up down".split())


def _wrap_join(x, y):
    """Decide how to join a line ending "X-" with a lowercase-starting next
    line. A line-final "-" in a born-digital text layer is ambiguous: break
    hyphen ("pa-" / "tient") or lexical compound at the break ("time-" /
    "honored"). Resolve against the book's OWN vocabulary:
      - the dehyphenated form (internal hyphens of x preserved) seen
        elsewhere → dehyphenate;
      - x already contains a hyphen → the trailing one is the break hyphen,
        dehyphenate ("self-understand-" / "ing" → "self-understanding");
      - the hyphenated form seen mid-line elsewhere → keep;
      - unknown + word-like suffix → dehyphenate; else keep (conservative).
    """
    ytok = y.split(" ", 1)[0]
    joined = (x[:-1] + ytok).strip(_WRAP_STRIP).lower()
    hyph = (x + ytok).strip(_WRAP_STRIP).lower()
    if not _WRAP_VOCAB:
        return x + y
    if _WRAP_VOCAB.get(joined, 0) >= 1:
        return x[:-1] + y
    if _WRAP_VOCAB.get(hyph, 0) >= 1:
        return x + y
    yc = ytok.strip(_WRAP_STRIP).lower()
    if "-" in x[:-1]:
        # compound already carrying a lexical hyphen: the trailing hyphen is
        # lexical too when the continuation is a full word ("Being-toward-"
        # / "death" → "Being-toward-death"), a break hyphen when it is a
        # suffix fragment ("self-understand-" / "ing" → "self-understanding")
        if len(yc) >= 4 and _WRAP_VOCAB.get(yc, 0) >= 2:
            return x + y
        return x[:-1] + y
    x_clean = x[:-1].strip(_WRAP_STRIP).lower()
    yv = _WRAP_VOCAB.get(yc, 0)
    if yv >= 1 and (len(x_clean) <= 2 or x_clean in _WRAP_PREFIXES):
        # fragment ≤2 letters is no word ("ap-/point" → "appoint"); the
        # wrap fragments themselves pollute the vocabulary, so a raw
        # vocab-membership test on x is useless. Prefix roots (under-, re-)
        # count as fragments ("under-/standings" → "understandings").
        # "time-/honored" (both real words) keeps its hyphen.
        return x[:-1] + y
    if joined and _WRAP_SUFFIX.search(joined):
        return x[:-1] + y
    return x + y


def join_lines(parts):
    """Join line texts within one paragraph: soft hyphen at EOL → strip and
    join directly; hard hyphen + lowercase continuation → _wrap_join decides
    (book-vocabulary evidence; legacy: keep hyphen, join directly);
    otherwise single space. Adjacent same-level emphasis fragments produced
    by a line-break split (*Psycho*­/*analyse*) are collapsed back into one
    span."""
    out = ""
    for part in parts:
        if not out:
            out = part
            continue
        if out.endswith(SOFT_HYPHEN):
            out = out[: -len(SOFT_HYPHEN)] + part
        elif out.endswith("-") and part[:1].islower():
            x = out.split(" ")[-1]
            out = out[: -len(x)] + _wrap_join(x, part)
        elif out.endswith("-*") and part.startswith("*") \
                and part[1:2].islower():
            # same-word italic split with a break hyphen: "*médico-psycho-*"
            # + "*giques*" — the emphasis closer hides the hyphen from the
            # plain branch. _wrap_join decides; on dehyphenation the "*"
            # seam drops and the two emphasis fragments re-seam into one.
            head = out[:-2]
            core = head.split(" ")[-1].split("*")[-1] + "-"
            ytok = part[1:].split(" ", 1)[0].rstrip("*")
            if _wrap_join(core, ytok) == core[:-1] + ytok:
                out = head + part[1:]
            else:
                out += " " + part
        else:
            out += " " + part
    out = re.sub(r"\*([^*\n]+)\*\*([^*\n]+)\*", r"*\1\2*", out)
    return out


# ---------------------------------------------------------------------------
# Table detection (clean column gap across ≥3 body lines)
# ---------------------------------------------------------------------------

def _detect_tables(content, body_size, issues, line_gap, metrics=None, pno=None):
    """Detect a 2-column table zone among body lines and collapse it into a
    ("table", markdown_text) entry. A genuine table line has a CLEAN vertical
    whitespace channel at the column boundary: a span starts right of it and
    no span crosses it. Justified prose with inline glosses has spans covering
    every internal x (false positive on p90 taught this), so an x0 histogram
    alone is not enough — the no-crossing test is the real gate."""
    body_lines = [ln for k, ln in content if k == "body"]
    if len(body_lines) < 3:
        return content
    left = min(ln.x0 for ln in body_lines)
    xcount = {}
    for ln in body_lines:
        for s in ln.spans:
            if s["text"].strip():
                x = round(s["bbox"][0] / 5) * 5
                if x > left + 80:
                    xcount[x] = xcount.get(x, 0) + 1
    if not xcount:
        return content
    page_right = max((s["bbox"][2] for ln in body_lines for s in ln.spans
                      if s["text"].strip()), default=0)

    def split_at(ln, colx):
        c1, c2, bad = [], [], []
        for s in ln.spans:
            if not s["text"].strip():
                continue
            x0, x1 = s["bbox"][0], s["bbox"][2]
            if x0 >= colx - 5:
                c2.append(s)
            elif x1 <= colx - 1:
                c1.append(s)
            else:
                bad.append(s)  # crosses the column channel
        return c1, c2, bad

    colx = None
    for cand, _cnt in sorted(xcount.items(), key=lambda kv: -kv[1]):
        qualifying = [ln for ln in body_lines
                      if (lambda t: t[1] and not t[2])(split_at(ln, cand))]
        if len(qualifying) >= 3:
            # refine to the actual median span start inside the bucket
            raw = sorted(s["bbox"][0] for ln in qualifying for s in ln.spans
                         if s["text"].strip()
                         and abs(round(s["bbox"][0] / 5) * 5 - cand) < 3
                         and s["bbox"][0] > left + 80)
            colx = raw[len(raw) // 2] if raw else cand
            break
    if colx is None:
        return content

    # row gaps inside the table: visual row step vs intra-cell wrap step
    def is_table_line(ln):
        c1, c2, bad = split_at(ln, colx)
        return bool(c2) and not bad

    out = []
    i, n = 0, len(content)
    while i < n:
        kind, ln = content[i]
        if kind != "body" or not is_table_line(ln):
            out.append((kind, ln))
            i += 1
            continue
        run = []
        j = i
        while j < n:
            k2, ln2 = content[j]
            if k2 != "body":
                break
            # figure diagrams scatter labels at off-body sizes (11.0/9.0pt on
            # p200) — table rows are set at body size
            if abs(max(round(s["size"], 1) for s in ln2.spans if s["text"].strip())
                   - body_size) > 0.35:
                break
            c1, c2, bad = split_at(ln2, colx)
            if bad or (not c1 and not c2):
                break
            if not c2:
                # col1-only wrap line: part of the table only when it hugs the
                # previous row line (else it's prose after the table)
                if not run or ln2.y0 - run[-1].y0 > 1.28 * line_gap:
                    break
            run.append(ln2)
            j += 1
        two_sided = [ln2 for ln2 in run
                     if split_at(ln2, colx)[0] and split_at(ln2, colx)[1]]
        # Real tables have ragged cells: at least two rows whose right cell
        # stops well short of the PAGE's right text margin. Justified prose
        # that happens to respect the channel (italic title starting mid-line
        # — p165) fills the measure to the right edge on EVERY line.
        ragged = sum(1 for ln2 in two_sided
                     if max(s["bbox"][2] for s in split_at(ln2, colx)[1])
                     < page_right - 40)
        if len(run) >= 3 and len(two_sided) >= 3 and ragged >= 2:
            out.append(("table", _build_table(run, colx, body_size, issues, metrics, pno)))
            i = j
        else:
            out.append((kind, ln))
            i += 1
    return out


def _build_table(run, colx, body_size, issues, metrics=None, pno=None):
    """run = table lines. A new visual row starts after a larger vertical gap;
    otherwise the line's cells continue the current row's cells (per column).
    """
    marks = []

    def cell_text(spans):
        parts = []
        for s in spans:
            md, mks = span_md(s, body_size, issues=issues,
                              metrics=metrics, pno=pno)
            parts.append(md)
            marks.extend(mks)
        return "".join(parts).strip()

    ys = [ln.y0 for ln in run]
    steps = [b - a for a, b in zip(ys, ys[1:]) if b - a > 3]
    line_step = min(steps) if steps else 10.0

    rows = []  # [ [col1_text, col2_text], ... ]
    prev_y = None
    for ln in run:
        c1 = [s for s in ln.spans
              if s["text"].strip() and s["bbox"][2] <= colx - 1
              and s["bbox"][0] < colx - 5]
        c2 = [s for s in ln.spans
              if s["text"].strip() and s["bbox"][0] >= colx - 5]
        new_row = (not rows) or (prev_y is not None
                                 and ln.y0 - prev_y > 1.28 * line_step)
        if new_row:
            rows.append([cell_text(c1), cell_text(c2)])
        else:
            if c1:
                rows[-1][0] = join_lines([rows[-1][0], cell_text(c1)])
            if c2:
                rows[-1][1] = join_lines([rows[-1][1], cell_text(c2)])
        prev_y = ln.y0
    md = ["| " + " | ".join(r) + " |" for r in rows]
    md.insert(1, "| --- | --- |")
    return "\n".join(md), marks


# ---------------------------------------------------------------------------
# Page extraction
# ---------------------------------------------------------------------------

CONTINUABLE = {"body", "blockquote", "poetry"}
ENDNOTE_LOCS = ("chapter_end_notes", "book_end_notes", "mixed")


_INLINE_AFTER = "a-zà-ÿ»”’)\\]"
_INLINE_DELIM = ".,;:!?»”’)\\]"


def apply_inline_markers(out_paras, defs, metrics, pno, issues,
                         def_nums=None, existing_nums=None):
    """Recover anchors when the text layer drops marker position info and
    markers survive only as plain inline digits ("d’elle1."). Two modes:
    per_page books validate against the page's own def set; endnote books
    (def_nums=chapter's numbers) validate against the chapter's def set.
    A digit run directly after a letter (word-final position) whose value
    equals a known def number, accepted only when unambiguous. Anything else
    is an honest issue — better an unanchored def than a guessed anchor.

    existing_nums: numbers whose anchor was already recovered on this page
    by a stronger channel (e.g. a real superscript span). Those numbers are
    skipped outright, and no candidate is accepted within 3 chars of an
    anchor already present in the paragraph text — a book mixing true sup
    spans and dropped-marker digits must not get the same number anchored
    twice."""
    if def_nums is None:
        if metrics.get("note_numbering") != "per_page" or not defs:
            return
        def_nums = [d["displayed_number"] for d in defs]
    existing_nums = existing_nums or frozenset()
    anchor_spans = {}
    for para in out_paras:
        anchor_spans[id(para)] = [
            (m.start(), m.end())
            for m in re.finditer(r"\[\^[^\]]+\]", para["text"])]
    for num in def_nums:
        if num in existing_nums:
            continue
        # candidate glyphs for this def number: the digit itself, plus "!"
        # for 1 — this book's text layer encodes superscript-one as "!"
        # both in the zone ("!. RÉGIS") and in body markers ("valables!.").
        glyphs = [num] + (["!"] if num == "1" else [])
        hits = []
        for para in out_paras:
            if para["kind"] not in ("body", "blockquote"):
                continue
            taken = anchor_spans[id(para)]
            for g in glyphs:
                pat = re.compile(r"(?<=[" + _INLINE_AFTER + "])" + re.escape(g)
                                 + r"(?=\s*[" + _INLINE_DELIM + r"]|\s|$)")
                for m in pat.finditer(para["text"]):
                    if any(m.start() <= e + 3 and m.end() >= s - 3
                           for s, e in taken):
                        continue
                    hits.append((para, m, g))
        if len(hits) == 1:
            para, m, g = hits[0]
            anchor = anchor_fmt(metrics, pno, num)
            para["text"] = (para["text"][: m.start()] + anchor
                            + para["text"][m.end():])
            para["markers"].append({"anchor": anchor,
                                    "kind": marker_kind(metrics),
                                    "raw_glyph": g})
        elif not hits:
            issues.append(
                f"inline_marker_missing: def {num} found no candidate marker "
                "in body text (text layer carries no marker position info)")
        else:
            issues.append(
                f"inline_marker_ambiguous: def {num} has {len(hits)} "
                "candidate positions; left unanchored")


def apply_inline_markers_chapter(page_objs, pages, all_defs, metrics,
                                 chapter_issues):
    """Chapter-wide inline-marker recovery for endnote books (chapter_end
    and book_end). A def's anchor lives on ONE of the chapter's pages —
    searching each page in isolation floods issues with per-page "missing"
    reports and cannot see cross-page ambiguity. Numbers already anchored
    by a stronger channel (real superscript span) are skipped; candidates
    within 3 chars of an existing anchor are ignored. Exactly one
    chapter-wide hit → place; zero → missing; many → ambiguous. Honest
    issues either way — better an unanchored def than a guessed anchor."""
    anchored = set()
    for pno in pages:
        for para in page_objs[pno]["paragraphs"]:
            for mk in para.get("markers", []):
                m = re.fullmatch(r"\[\^(\d+)\]", mk.get("anchor", ""))
                if m:
                    anchored.add(m.group(1))
    for d in all_defs:
        num = d["displayed_number"]
        if num in anchored:
            continue
        # candidate glyphs: the digit itself, plus "!" for 1 — some text
        # layers encode superscript-one as "!" (font codepoint quirk,
        # confirmed against the printed page on Madness & Biopolitics)
        glyphs = [num] + (["!"] if num == "1" else [])
        hits = []
        for pno in pages:
            obj = page_objs[pno]
            if obj.get("_pure_note"):
                continue
            for para in obj["paragraphs"]:
                if para["kind"] not in ("body", "blockquote"):
                    continue
                taken = [(m.start(), m.end()) for m in
                         re.finditer(r"\[\^[^\]]+\]", para["text"])]
                for g in glyphs:
                    pat = re.compile(
                        r"(?<=[" + _INLINE_AFTER + "])" + re.escape(g)
                        + r"(?=\s*[" + _INLINE_DELIM + r"]|\s|$)")
                    for m in pat.finditer(para["text"]):
                        if any(m.start() <= e + 3 and m.end() >= s - 3
                               for s, e in taken):
                            continue
                        hits.append((pno, para, m, g))
        if len(hits) == 1:
            pno, para, m, g = hits[0]
            anchor = anchor_fmt(metrics, pno, num)
            para["text"] = (para["text"][: m.start()] + anchor
                            + para["text"][m.end():])
            para["markers"].append({"anchor": anchor,
                                    "kind": marker_kind(metrics),
                                    "raw_glyph": g})
        elif not hits:
            chapter_issues.append(
                f"inline_marker_missing: def {num} found no candidate "
                "marker anywhere in the chapter's body pages")
        else:
            chapter_issues.append(
                f"inline_marker_ambiguous: def {num} has {len(hits)} "
                "candidate positions chapter-wide; left unanchored")


def figure_page(pno, chapter_id, content, header_txt, footer_txt, metrics):
    """Render a full-page diagram (non-body-font text on curved/free paths)
    without fake structure: caption line as figure_caption if present, all
    label fragments preserved in reading order as one non-continuable body
    paragraph. The 2D layout itself is not representable in markdown."""
    caption, labels = [], []
    for _k, ln in content:
        txt = " ".join(s["text"] for s in ln.spans).strip()
        if not txt:
            continue
        if re.match(r"^(Abbildung|Abb\.|Figure|Fig\.|Table)\s*\d+", txt):
            caption.append(txt)
        else:
            labels.append(txt)
    paragraphs = []
    if caption:
        paragraphs.append({
            "pid": f"p{pno:03d}_1", "kind": "figure_caption",
            "text": " ".join(caption), "markers": [],
            "continues_from_prev": False, "continues_to_next": False,
            "_flush_start": False, "_continuable": False, "_hanging": False,
            "_n_lines": len(caption)})
    if labels:
        paragraphs.append({
            "pid": f"p{pno:03d}_{len(paragraphs) + 1}", "kind": "body",
            "text": " | ".join(labels), "markers": [],
            "continues_from_prev": False, "continues_to_next": False,
            "_flush_start": False, "_continuable": False, "_hanging": False,
            "_n_lines": len(labels)})
    regions = []
    if header_txt:
        regions.append("header")
    regions.append("figure")
    if caption:
        regions.append("figure_caption")
    if footer_txt:
        regions.append("footer")
    return {
        "schema_version": 2,
        "book_page": pno,
        "chapter_id": chapter_id,
        "mode": "text_layer",
        "reason_fallback": None,
        "regions": regions,
        "paragraphs": paragraphs,
        "metadata": {
            "header_removed": " | ".join(t for t in header_txt if t) or None,
            "footer_removed": " | ".join(footer_txt) or None,
            "issues": ["figure_page: non-linear diagram (labels in reading "
                       "order; 2D layout not representable — see page image)",
                       "gap_waived: figure page — diagram label paragraph "
                       "ends without sentence terminator by nature"],
        },
    }


def extract_page(doc, pno, chapter_id, metrics, note_range=frozenset(),
                 note_state=None):
    """Build the v2 body page object (pre-normalization) + footnote defs.

    Endnote books (note_location chapter_end/book_end): pages whose number is
    in note_range carry the chapter's endnote section — the NOTES heading
    splits the page into a body part (processed normally) and a notes part
    (definitions only). note_state carries the next expected def number
    across the chapter's note pages."""
    page = doc[pno - 1]
    ph = page.rect.height
    lines = page_lines(page)
    issues = []

    header_txt, footer_txt = [], []
    content = []   # (kind, Line)
    for ln in lines:
        kind = line_kind(ln, metrics, ph)
        if kind == "header":
            header_txt.append("".join(s["text"] for s in ln.spans).strip())
        elif kind == "footer":
            t = "".join(s["text"] for s in ln.spans).strip()
            if t:
                footer_txt.append(t)
        else:
            content.append((kind, ln))
    content = extend_fn_zone(content, metrics, ph)
    # endnote books have NO page-bottom footnotes on body pages — small-print
    # lines there are captions/placeholders/quoted matter, not a footnote
    # zone. Remap fn kinds to blockquote so the content survives as
    # paragraphs (post-revolutionary p66's figure placeholder + caption
    # were silently dropped as phantom "zone" lines)
    if metrics.get("note_location") in ENDNOTE_LOCS and pno not in note_range:
        content = [("blockquote" if k in ("fn_def_start", "fn_text") else k,
                    ln) for k, ln in content]

    body = metrics["body_size"]

    def render_line(ln, in_note=False, emphasis=True):
        """Line spans → (markdown text, [marker glyphs]). Inserts a space
        across wide horizontal gaps (tab/column breaks in address blocks —
        the text layer often carries no space character there); span splits
        from font changes abut (gap≈0) and are unaffected."""
        parts, marks = [], []
        prev_span = None
        for s in ln.spans:
            if (prev_span is not None
                    and s["bbox"][0] - prev_span["bbox"][2] > 4.0
                    and parts and not "".join(parts).endswith(" ")):
                parts.append(" ")
            md, mks = span_md(s, body, in_note=in_note, issues=issues,
                              emphasis=emphasis, metrics=metrics, pno=pno)
            parts.append(md)
            marks.extend(mks)
            prev_span = s
        return "".join(parts), marks

    # --- illustration plate -------------------------------------------------
    # A large raster image dominates the page and every remaining text line
    # is small print → the text is the plate's caption, never a footnote
    # zone (Porter's ~30 plate pages: caption at 9pt, plate number bold).
    img_area = 0.0
    for _x in page.get_images(full=True):
        try:
            _r = page.get_image_bbox(_x)
            img_area += _r.width * _r.height
        except Exception:
            continue
    if (content and img_area > 0.4 * page.rect.width * page.rect.height
            and all(max((round(s["size"], 1) for s in ln.spans
                         if s["text"].strip()), default=0.0) < body * 0.95
                    for _k, ln in content)):
        cap_parts, cap_marks = [], []
        for _k, ln in content:
            t, mks = render_line(ln)
            if t.strip():
                cap_parts.append(t.strip())
                cap_marks.extend(mks)
        regions = []
        if header_txt:
            regions.append("header")
        regions.append("figure")
        if footer_txt:
            regions.append("footer")
        paragraphs = []
        if cap_parts:
            regions.append("figure_caption")
            paragraphs.append({
                "pid": f"p{pno:03d}_1", "kind": "figure_caption",
                "text": join_lines(cap_parts),
                "markers": [{"anchor": anchor_fmt(metrics, pno, mk[0]),
                             "kind": marker_kind(metrics),
                             "raw_glyph": mk[1]} for mk in cap_marks],
                "continues_from_prev": False, "continues_to_next": False,
                "_flush_start": True, "_continuable": False,
                "_hanging": False, "_n_lines": len(cap_parts)})
        plate_obj = {
            "schema_version": 2,
            "book_page": pno,
            "chapter_id": chapter_id,
            "mode": "text_layer",
            "reason_fallback": None,
            "regions": regions,
            "paragraphs": paragraphs,
            "metadata": {
                "header_removed": " | ".join(t for t in header_txt if t) or None,
                "footer_removed": " | ".join(footer_txt) or None,
                "issues": ["figure_plate: illustration page — caption kept "
                           "as figure_caption; does not participate in "
                           "cross-page continuity"],
            },
        }
        plate_raw = "\n".join("".join(s["text"] for s in ln.spans)
                              for _k, ln in content)
        return plate_obj, [], [], plate_raw, ""

    # --- endnote pages: split at the NOTES heading -------------------------
    # Everything below the NOTES line is the chapter's endnote section:
    # sequential inline "N. " definitions with continuation lines. Pure note
    # pages (NOTES at top) produce no body paragraphs and no body JSON (the
    # vision pipeline's convention: note-range pages without body are normal).
    endnote_defs = []
    pure_note_page = False
    if pno in note_range:
        notes_idx = None
        for i, (k, ln) in enumerate(content):
            txt = "".join(s["text"] for s in ln.spans).strip()
            if re.fullmatch(r"(?i)notes\.?", txt):
                notes_idx = i
                break
        if notes_idx is None:
            notes_idx = 0  # pure note page (continuation of the notes section)
            note_part = content
        else:
            note_part = content[notes_idx + 1:]
        content = content[:notes_idx]
        pure_note_page = not content
        expected = (note_state or {}).get("expected", 1)
        open_def = (note_state or {}).get("open_def")  # def continuing from
        cur_def = None                                # the previous note page
        for k, ln in note_part:
            m = re.match(r"^\s*(\d{1,2})\s?[.)]\s+",
                         "".join(s["text"] for s in ln.spans if s["text"].strip()))
            if m and int(m.group(1)) == expected:
                if cur_def:
                    cur_def["text"] = join_lines(
                        [p for p in cur_def["_parts"] if p])
                    endnote_defs.append(cur_def)
                if open_def is not None:
                    # the carried def is already in the chapter's defs —
                    # appending it again would duplicate it
                    open_def = None
                num = m.group(1)
                txt_first, _ = render_line(ln, in_note=True)
                txt_first = re.sub(r"^\s*" + re.escape(num) + r"\s?[.)]\s+",
                                   "", txt_first.strip()).strip()
                cur_def = {"anchor": f"[^{num}]", "kind": "endnote_num",
                           "displayed_number": num, "text": "",
                           "source_page": pno, "anchor_page": None,
                           "_parts": [txt_first]}
                expected += 1
            else:
                t, _ = render_line(ln, in_note=True)
                t = t.strip()
                if not t:
                    continue
                if cur_def is not None:
                    cur_def["_parts"].append(t)
                elif open_def is not None:
                    open_def["_parts"].append(t)  # continuation on next page
        if cur_def:
            cur_def["text"] = join_lines([p for p in cur_def["_parts"] if p])
            endnote_defs.append(cur_def)
        if open_def is not None:
            # carried def saw no new def-start on this page: it stays open
            open_def["text"] = join_lines([p for p in open_def["_parts"] if p])
        if note_state is not None:
            note_state["expected"] = expected
            # keep the LAST def open when its text ends mid-sentence so the
            # next note page's leading lines continue it
            last = endnote_defs[-1] if endnote_defs else open_def
            note_state["open_def"] = (last if last and ends_open(last["text"])
                                      else None)
        note_raw = "\n".join("".join(s["text"] for s in ln.spans)
                             for _k, ln in note_part)
    else:
        note_raw = ""



    # Raw per-page text for the OCR-底本 files, captured from the classified
    # lines BEFORE any paragraph/table re-shaping: header/footer excluded
    # (they would corrupt decide_join's page-boundary hyphen evidence, which
    # needs the body text to actually END the page — p202 "somato-psycho-").
    # raw_pages.json gets the body only (that is the file build_join_ctx
    # reads); footnote-zone lines go to the mineru/paddle variants.
    body_raw = "\n".join("".join(s["text"] for s in ln.spans)
                         for k, ln in content if k not in ("fn_def_start", "fn_text"))
    fn_raw = "\n".join("".join(s["text"] for s in ln.spans)
                       for k, ln in content if k in ("fn_def_start", "fn_text"))
    if note_raw:
        fn_raw = (fn_raw + "\n" + note_raw).strip()

    # Figure-page detection (p236: a full-page spiral diagram set in
    # TimesNewRoman with a rotated caption). Two conditions, both needed:
    # a non-body/non-heading font family dominates the text (so front-matter
    # pages set in a second typeface, like the Rotis editorial-board list on
    # p3, are NOT caught), and the page carries heavy vector curves (so a
    # text page with a small embedded chart, like p200's 24-curve figure,
    # keeps its normal structure).
    if content:
        bf = metrics.get("body_font")
        fam = Counter()
        for _k, ln in content:
            for s in ln.spans:
                t = s["text"].strip()
                if t:
                    fam[s["font"].split("-")[0]] += len(t)
        total = sum(fam.values())
        heading_fams = {ln.spans[0]["font"].split("-")[0]
                        for k, ln in content if k in ("h2", "h3") and ln.spans
                        and max(round(s["size"], 1) for s in ln.spans)
                        >= body * metrics["h3_min_ratio"]}
        other = sum(n for f, n in fam.items()
                    if f != bf and f not in heading_fams)
        curve_items = sum(1 for d in page.get_drawings()
                          for it in d["items"] if it[0] in ("c", "v", "y"))
        if total > 100 and other / total > 0.5 and curve_items > 100:
            return figure_page(pno, chapter_id, content, header_txt,
                               footer_txt, metrics), [], [], body_raw, fn_raw

    # --- paragraphs -------------------------------------------------------
    # per-page baseline line gap, PER FONT-SIZE CLASS: the smallest recurrent
    # pitch of each class. A single page-wide baseline breaks whenever two
    # type sizes share the flow — a small-type quotation reclassified to body
    # (Biopolitics p36, 9.7pt pitch) poisons a page-wide baseline so the main
    # text's own 13.2pt pitch exceeds 1.28×baseline and EVERY line splits.
    # (Plain min() breaks on phantom tight pairs, the median breaks on letter
    # pages where half the gaps are paragraph gaps — smallest-recurrent
    # survives both, per class.)
    def _size_class(ln):
        sizes = [round(s["size"], 1) for s in ln.spans if s["text"].strip()]
        return max(sizes) if sizes else body
    class_gaps = {}
    cls_lines = [ln for k, ln in content if k in ("body", "blockquote")]
    for a, b in zip(cls_lines, cls_lines[1:]):
        ca, cb = _size_class(a), _size_class(b)
        if ca == cb and b.y0 - a.y0 > 3:
            class_gaps.setdefault(ca, []).append(b.y0 - a.y0)
    class_base = {c: baseline_gap(gs) for c, gs in class_gaps.items()}

    def line_pitch(prev_ln, ln):
        """Gap threshold baseline for a prev→current transition: the pitch of
        their shared class; across classes, the larger pitch (class changes
        are caught by the indent rules, the gap rule must not fire on the
        smaller class's tighter pitch)."""
        if prev_ln is None:
            return body * 1.3
        ca, cb = _size_class(prev_ln), _size_class(ln)
        if ca == cb:
            return class_base.get(ca, body * 1.3)
        return max(class_base.get(ca, body * 1.3),
                   class_base.get(cb, body * 1.3))

    med_gap = max(class_base.values(), default=body * 1.3)
    # Collapse table runs before paragraph logic.
    content = _detect_tables(content, body, issues, med_gap, metrics, pno)
    # Embedded figure region, anchored by its caption: a "Fig. N.N …" style
    # caption line, with the non-body-font label lines directly above it
    # (diagram grids set in a label font — Neuropsycho p206's Fig. 8.1).
    # Without this the 2D labels flatten into fake prose paragraphs and trip
    # the over-split gate. Labels are kept in reading order, one
    # non-continuable paragraph, honestly marked as flattened figure labels.
    bf = metrics.get("body_font")
    if bf:
        for i, (k, ln) in enumerate(content):
            if k not in ("body", "blockquote"):
                continue
            ctxt = "".join(s["text"] for s in ln.spans).strip()
            if not re.match(r"^(Fig\.?|Figure|Abb\.?|Abbildung)\s*\d", ctxt):
                continue
            labels = []
            j = i - 1
            while j >= 0:
                k2, ln2 = content[j]
                if k2 in ("h2", "h3", "table"):
                    break
                fams = {s["font"].split("-")[0]
                        for s in ln2.spans if s["text"].strip()}
                if not fams or any(f == bf for f in fams):
                    break
                labels.append(j)
                j -= 1
            if labels:
                block = ("figure_block", (ln, [content[j2][1]
                                               for j2 in reversed(labels)]))
                content[i] = block
                for j2 in labels:
                    content[j2] = ("figure_consumed", content[j2][1])
            break
    # per-kind left margins: blockquotes sit at the same absolute x as a body
    # first-line indent, so indentation must be measured per kind, else every
    # blockquote line looks indented and splits into one-line paragraphs.
    lefts = {}
    for k in ("body", "blockquote"):
        xs = [ln.x0 for kk, ln in content if kk == k]
        lefts[k] = min(xs) if xs else 48.0

    paragraphs = []       # dicts being built
    cur = None            # current open paragraph accumulator
    prev_ln = None

    def flush():
        nonlocal cur
        if cur is not None:
            paragraphs.append(cur)
            cur = None


    heading_open = None  # merge consecutive same-level heading lines
    has_figure_block = False
    dropcap_zone = False  # inside a drop cap's indentation zone
    prev_gap = None      # gap between the last two body-flow lines (wobble
                         # detection for superscript-marker line pairs)
    for kind, ln in content:
        if kind in ("fn_def_start", "fn_text", "figure_consumed"):
            continue  # footnotes handled below; a stray fn-sized line must
                      # not truncate the prose flow. figure_consumed lines
                      # were folded into the figure_block at the caption.
        if kind == "figure_block":
            flush()
            heading_open = None
            has_figure_block = True
            cap_ln, label_lns = ln
            cap_txt, cap_marks = render_line(cap_ln)
            paragraphs.append({
                "kind": "figure_caption", "parts": [cap_txt.strip()],
                "markers": [{"anchor": anchor_fmt(metrics, pno, mk[0]),
                             "kind": marker_kind(metrics),
                             "raw_glyph": mk[1]} for mk in cap_marks],
                "first_x0": 0.0, "continuable": False, "flush_start": False})
            label_txts = []
            for ll in label_lns:
                t, _m = render_line(ll)
                if t.strip():
                    label_txts.append(t.strip())
            if label_txts:
                paragraphs.append({
                    "kind": "body", "parts": [" | ".join(label_txts)],
                    "markers": [], "first_x0": 0.0, "continuable": False,
                    "flush_start": False})
                issues.append(
                    "figure_labels_flattened: diagram labels above the "
                    "caption kept in reading order; 2D layout not "
                    "representable — see page image")
            prev_ln = None
            continue
        if kind == "table":
            flush()
            heading_open = None
            md_text, tmarks = ln
            paragraphs.append({
                "kind": "table", "parts": [md_text],
                "markers": [{"anchor": anchor_fmt(metrics, pno, mk[0]),
                             "kind": marker_kind(metrics),
                             "raw_glyph": mk[1]} for mk in tmarks],
                "first_x0": 0.0, "continuable": False, "flush_start": False})
            prev_ln = None
            continue
        if kind in ("h2", "h3"):
            pk = "subheading_h2" if kind == "h2" else "subheading_h3"
            if (heading_open is not None and heading_open["kind"] == pk
                    and prev_ln is not None and ln.y0 - prev_ln.y0 < 2.2 * med_gap):
                txt, marks = render_line(ln, emphasis=False)
                if _spaced_caps(txt.strip()):
                    txt = _unspace_caps(txt.strip())
                heading_open["parts"].append(txt.strip())
                for mk in marks:
                    heading_open["markers"].append(
                        {"anchor": anchor_fmt(metrics, pno, mk[0]),
                         "kind": marker_kind(metrics), "raw_glyph": mk[1]})
                prev_ln = ln
                continue
            flush()
            cur = {"kind": pk, "parts": [], "markers": [], "first_x0": ln.x0,
                   "continuable": False, "flush_start": False}
            heading_open = cur
            txt, marks = render_line(ln, emphasis=False)
            if _spaced_caps(txt.strip()):
                txt = _unspace_caps(txt.strip())
            for mk in marks:
                cur["markers"].append(
                    {"anchor": anchor_fmt(metrics, pno, mk[0]),
                     "kind": marker_kind(metrics), "raw_glyph": mk[1]})
            cur["parts"].append(txt.strip())
            prev_ln = ln
            continue
        heading_open = None
        # body / blockquote — paragraph breaks. Three layout families collide
        # here, so the decision tracks the current paragraph's own geometry
        # (x0s / has_flush) instead of a single page margin:
        #  - essay style: first line indented (left+19.6), continuation flush;
        #  - hanging-indent list items ("a)" at flush margin, text indented):
        #    ALL lines sit at the text margin — the same x as an essay
        #    first-line indent (p218–222 taught this);
        #  - letter closings: progressive deeper indents, each its own para,
        #    but a closing line may WRAP at the same x (p32 "ein­/mal sehen.").
        nonblank = [s for s in ln.spans if s["text"].strip()]
        is_list_item = (kind == "body" and len(nonblank) >= 2
                        and re.fullmatch(r"[a-z][.)]|\d{1,2}[.)]",
                                         nonblank[0]["text"].strip())
                        and ln.x0 <= lefts[kind] + 12
                        # hanging indent required: the item TEXT starts
                        # noticeably right of the marker — a German date line
                        # ("11. Juni, …") fails this and stays prose
                        and nonblank[1]["bbox"][0] >= ln.x0 + 15)
        flush_now = ln.x0 <= lefts[kind] + 12
        huge_here = any(round(s["size"], 1) > 2.5 * body for s in nonblank)
        new_para = False
        # vertical gap evidence, evaluated OUTSIDE the if-chain: a wobble
        # exemption must neutralize only the gap evidence, never suppress
        # the indent rules that follow (Nomos p59: indented "Ihr" closing
        # after a marked line was wrongly merged when the exemption
        # short-circuited the elif chain)
        gap_split = False
        if prev_ln is not None and ln.y0 - prev_ln.y0 > 1.28 * line_pitch(prev_ln, ln):
            # superscript-marker wobble: a footnote-marker line lifts the
            # following line, producing a (tight, loose) gap pair that sums
            # to ~2×pitch (Madness p188: 8.5+15.5 around pitch 12). The loose
            # half alone must not split — check the pair before deciding.
            pitch = line_pitch(prev_ln, ln)
            dy = ln.y0 - prev_ln.y0
            # the marked line itself is lifted: its y0 comes from the raised
            # superscript span, so the OUTGOING gap is inflated by the sup
            # height (~3.5pt) — covers the page-top case where the marked
            # line is the first content line (no incoming gap to pair with)
            marked_prev = any(
                s["text"].strip()
                and round(s["size"], 1) < 0.75 * _size_class(prev_ln)
                for s in prev_ln.spans)
            if (prev_gap is not None and prev_gap < 0.92 * pitch
                    and prev_gap + dy <= 2.15 * pitch) \
                    or (marked_prev and dy <= 1.35 * pitch):
                pass                             # wobble half-pair, not a gap
            else:
                gap_split = True                 # vertical paragraph gap
        if cur is None or cur["kind"] != kind:
            new_para = True
        elif is_list_item:
            new_para = True
        elif gap_split:
            new_para = True
        elif dropcap_zone and not huge_here:
            # lines beside/after a drop cap: the cap's indentation zone is
            # page geometry, not paragraph evidence (Porter p011: 51pt "T"
            # pushed 3 lines to x=76, then text returns to flush — both
            # transitions fake a paragraph break without this)
            if flush_now:
                dropcap_zone = False         # back at the flush margin: zone ends
        elif prev_ln is not None and prev_ln.x0 > lefts[kind] + 150 and flush_now:
            new_para = True                      # right-aligned closing fragment
        elif flush_now:
            if cur["has_flush"] or len(cur["x0s"]) == 1:
                pass                             # essay: indent → flush joins
            else:
                new_para = True                  # hanging block → flush prose
        else:
            if cur["has_flush"]:
                new_para = True                  # essay: indented first line
            elif ln.x0 > max(cur["x0s"]) + 12:
                new_para = True                  # progressive closing line
            # else: uniform indented block (list-item text) → continue
        if huge_here:
            dropcap_zone = True

        if new_para:
            flush()
            text_margin = (min(s["bbox"][0] for s in nonblank[1:])
                           if is_list_item else ln.x0)
            cur = {"kind": kind, "parts": [], "markers": [],
                   "x0s": [text_margin],
                   "szs": [_size_class(ln)],
                   "has_flush": False if is_list_item else flush_now,
                   "first_x0": ln.x0, "continuable": True,
                   "hanging": is_list_item,
                   "flush_start": flush_now}
            prev_gap = None
        else:
            cur["x0s"].append(ln.x0)
            cur["szs"].append(_size_class(ln))
            cur["has_flush"] = cur["has_flush"] or flush_now
            prev_gap = (ln.y0 - prev_ln.y0) if prev_ln is not None else None
        txt, marks = render_line(ln)
        for mk in marks:
            cur["markers"].append(
                {"anchor": anchor_fmt(metrics, pno, mk[0]),
                 "kind": marker_kind(metrics), "raw_glyph": mk[1]})
        cur["parts"].append(txt)
        prev_ln = ln
    flush()

    # indented quotation block: uniform deeper margin + slightly smaller
    # dominant size than body + ≥2 lines → blockquote. blockquote_size only
    # catches size-distinct quotes; same-size-indented ones (post-
    # revolutionary p132, 10.0pt quote vs 10.5pt body at x+11) were body.
    for p in paragraphs:
        if (p["kind"] == "body" and not p.get("hanging")
                and len(p.get("x0s") or []) >= 2
                and min(p["x0s"]) >= lefts.get("body", 48.0) + 8
                and p.get("szs")
                and max(p["szs"], key=p["szs"].count) < body * 0.98):
            p["kind"] = "blockquote"

    # --- footnote definitions --------------------------------------------
    # (skipped on note-range pages: their bottom zone IS the endnote section,
    # already handled above — running both would duplicate every definition.
    # And skipped entirely on endnote books' body pages: they have no
    # page-bottom footnotes, so any "zone" there is an enumerated list.)
    fn_lines = [] if (pno in note_range
                      or metrics.get("note_location") in ENDNOTE_LOCS) else [
        (k, ln) for k, ln in content if k in ("fn_def_start", "fn_text")]
    defs = []
    orphans = []
    cur_def = None
    expected = None  # next sequential def number (for inline "N. " def starts)
    for kind, ln in fn_lines:
        inline_num = None
        if kind == "fn_text" and metrics.get("def_num_size") is None:
            # No tiny def-number spans in this book (e.g. Dialogue): defs open
            # with an inline "N. " at footnote size. Accept only the next
            # sequential number, so a year ("1972, p. 484") at line start
            # can never fake a definition.
            m = re.match(r"^\s*(\d{1,2}|[IVXl!])(?:\s?[.)]\s?|\s+(?=[A-ZÀ-Þ«»*]))",
                         "".join(s["text"] for s in ln.spans if s["text"].strip()))
            if m and m.group(1) in ("I", "V", "X", "l", "!"):
                # roman numeral used for 1 (text-layer quirk); only valid as
                # a page's first definition
                if expected is None:
                    inline_num = "1"
            elif m and (expected is None and int(m.group(1)) == 1
                        or expected is not None and int(m.group(1)) == expected):
                inline_num = m.group(1)
        if kind == "fn_def_start" or inline_num is not None:
            if kind == "fn_def_start":
                first = ln.spans[0]
                num = first["text"].strip()
                rest_line = Line(ln.y0, ln.x0, ln.spans[1:])
                txt, _ = render_line(rest_line, in_note=True)
                txt = txt.strip()
            else:
                num = inline_num
                txt, _ = render_line(ln, in_note=True)
                txt = re.sub(r"^\s*" + re.escape(num) + r"(?:\s?[.)]\s?|\s+)",
                             "", txt.strip(), count=1).strip()
            cur_def = {"anchor": anchor_fmt(metrics, pno, num),
                       "kind": marker_kind(metrics),
                       "displayed_number": num, "text": txt,
                       "source_page": pno, "anchor_page": None, "_parts": [txt]}
            defs.append(cur_def)
            expected = int(num) + 1 if num.isdigit() else expected
        elif kind == "fn_text":
            txt, _ = render_line(ln, in_note=True)
            txt = txt.strip()
            if cur_def is None:
                # Footnote continued from the previous page: typesetters place
                # the overflow lines at the TOP of the next page's footnote
                # zone, before any numbered definition. Caller reattaches them
                # to the previous page's last definition.
                orphans.append(txt)
                continue
            cur_def["_parts"].append(txt)
    for dfn in defs:
        dfn["text"] = join_lines([p for p in dfn["_parts"] if p])
        del dfn["_parts"]

    # --- assemble page object ---------------------------------------------
    out_paras = []
    for p in paragraphs:
        if p["kind"] == "table":
            text = p["parts"][0]  # markdown table: newlines are structural
        else:
            text = re.sub(r"\s+", " ", join_lines(p["parts"])).strip()
        if not text:
            continue
        kind = p["kind"]
        if kind == "body" and re.match(
                r"^(Abbildung|Figure|Fig\.|Table)\s*\d+\s*[:.]", text):
            kind = "figure_caption"
            p["continuable"] = False  # captions never continue across pages
        out_paras.append({
            "pid": f"p{pno:03d}_{len(out_paras) + 1}",
            "kind": kind,
            "text": text,
            "markers": p["markers"],
            "continues_from_prev": False,
            "continues_to_next": False,
            "_flush_start": p["flush_start"],
            "_continuable": p["continuable"],
            "_hanging": p.get("hanging", False),
            "_n_lines": len(p["parts"]),
        })

    apply_inline_markers(out_paras, defs, metrics, pno, issues)
    regions = []
    if header_txt:
        regions.append("header")
    if not out_paras:
        regions.append("blank")
        issues.append("blank_page: no body content (cover/divider/blank page)")
    else:
        seen = set()
        for p in out_paras:
            r = {"subheading_h2": "subheading", "subheading_h3": "subheading"}.get(p["kind"], p["kind"])
            if r not in seen:
                seen.add(r)
                regions.append(r)
    if defs:
        # fn_separator: short horizontal rule above the footnote block
        for dr in page.get_drawings():
            r = dr["rect"]
            if 30 <= r.width <= 90 and r.height <= 2 and r.y0 > ph * 0.5:
                regions.append("fn_separator")
                break
        regions.append("footnote_def")
    if footer_txt:
        regions.append("footer")
    if has_figure_block and "figure" not in regions:
        regions.append("figure")

    page_obj = {
        "schema_version": 2,
        "book_page": pno,
        "chapter_id": chapter_id,
        "mode": "text_layer",
        "reason_fallback": None,
        "regions": regions,
        "paragraphs": out_paras,
        "metadata": {
            "header_removed": " | ".join(t for t in header_txt if t) or None,
            "footer_removed": " | ".join(footer_txt) or None,
            "issues": issues,
        },
    }
    if not out_paras:
        # blank page: explicit zero summary (normalize_body_page only derives
        # one when paragraphs exist; a missing summary fails page validation
        # and degrades the chapter-level checks to PARTIAL — observed live:
        # blank p209 made verify report ch021's [^1]-[^3] as orphan artifacts)
        page_obj["paragraph_summary"] = {
            "continues_from_prev": False,
            "continues_to_next": False,
            "complete_paragraph_count": 0,
        }
    page_obj["_pure_note"] = pure_note_page
    return page_obj, defs + endnote_defs, orphans, body_raw, fn_raw


def content_all_after(lines, metrics, ph):
    """Re-classify all lines, keeping only footnote-zone entries in order."""
    return [(line_kind(ln, metrics, ph), ln) for ln in lines
            if line_kind(ln, metrics, ph) in ("fn_def_start", "fn_text")]


# ---------------------------------------------------------------------------
# Chapter-level: cross-page continuity + writes + audit
# ---------------------------------------------------------------------------

def _norm_title(s):
    """Loose title comparison, mirroring assemble_chapter._norm_loose:
    drop footnote anchors, NFKC, case-fold, strip all non-alphanumerics."""
    import unicodedata
    s = re.sub(r"\[\^[^\]]+\]", "", s)
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"[^0-9a-zà-ÿœæ]+", "", s)


def ends_open(text):
    """True when the paragraph text does NOT end with a sentence terminator
    (soft hyphen at page end counts as open — mid-word break). Trailing
    footnote anchors and markdown emphasis markers are stripped first:
    '…überhaupt[^17]' ends open, '…Wort.[^3]' does not. Trailing CLOSING
    quotes/brackets are also stripped to reach the governing character —
    '…des »Für-alles-Seins«' is mid-sentence (the verb follows on the next
    page), only '…davon.«' is closed."""
    t = re.sub(r"(\[\^[^\]]+\])+$", "", text.rstrip())
    t = t.rstrip().rstrip("*_").rstrip()
    t = re.sub(r"[«»\"'”’)\]]+$", "", t)
    if not t:
        return False
    if t.endswith(SOFT_HYPHEN):
        return True
    return not t.endswith(TERMINATORS)


def run_extract(book_dir, force=False, raw_only=False):
    book_dir = Path(book_dir)
    pdf_path = next(book_dir.glob("*.pdf"))
    ai = book_dir / "ai_convert"
    ba_file = ai / "book_analysis.json"
    if ba_file.exists():
        ba = json.load(open(ba_file, encoding="utf-8"))
        metrics = dict(ba.get("text_layer_metrics") or {})
        metrics["note_numbering"] = ba.get("note_numbering", "per_chapter")
        metrics["note_location"] = ba.get("note_location", "per_page_bottom")
    else:
        doc = fitz.open(pdf_path)
        metrics, _, _ = detect_metrics(doc)
        metrics["note_numbering"] = "per_chapter"
        metrics["note_location"] = "per_page_bottom"
        doc.close()
        ba = {}

    ch_file = ai / "chapters.json"
    chapters = json.load(open(ch_file, encoding="utf-8")) if ch_file.exists() else []
    body_dir = ai / "edits" / "body"
    notes_dir = ai / "edits" / "notes"
    if not raw_only:
        if not force and body_dir.exists() and any(body_dir.glob("page_*.json")):
            raise SystemExit(
                f"{body_dir} already has page JSON — re-run with --force to regenerate "
                "(deterministic rebuild; also rewrites notes + audit).")
        body_dir.mkdir(parents=True, exist_ok=True)
        notes_dir.mkdir(parents=True, exist_ok=True)

    # Human-reviewed waivers (e.g. similarity_waived entries after the
    # orchestrator has inspected a flagged note against the PDF text layer).
    # Read at generation time so the audit's notes_sha256 always covers the
    # waivers — never edit a notes file behind the audit's back.
    waivers_path = ai / "textlayer_waivers.json"
    waivers = {}
    if waivers_path.exists():
        with open(waivers_path, encoding="utf-8") as f:
            waivers = json.load(f)
    # sidecar format: {"<chapter_id>": [notes-level waiver strings],
    #                  "pages": {"<page>": [page-level waiver strings]}}
    page_waivers = waivers.pop("pages", {})

    doc = fitz.open(pdf_path)
    # book-level vocabulary for wrap-hyphen resolution in join_lines
    _WRAP_VOCAB.clear()
    for page in doc:
        for w in re.findall(r"[A-Za-zÀ-ÿ’'-]+", page.get_text()):
            k = w.lower().strip(_WRAP_STRIP)
            _WRAP_VOCAB[k] = _WRAP_VOCAB.get(k, 0) + 1
    # global running-head recurrence map: top-zone line texts appearing on
    # ≥3 pages are running headers; unique first body lines are not
    head_counts = Counter()
    head_counts_strict = Counter()
    for page in doc:
        ph = page.rect.height
        seen_on_page = set()
        seen_strict = set()
        for ln in page_lines(page):
            if ln.y0 >= 0.12 * ph:
                break
            txt = " ".join(s["text"] for s in ln.spans).strip()
            if txt:
                seen_strict.add(_norm_head_strict(txt))
                if ln.y0 < 0.07 * ph:
                    # stripped map stays on the narrow zone: widening it
                    # eats opener TITLE BLOCKS that coincide with the
                    # running head's text (Nomos p140 "Pain and Time 1" —
                    # the footnote marker on the title was lost as
                    # "header"). The strict map needs the wide zone for
                    # floating spaced-caps heads (Madness y=44.8).
                    seen_on_page.add(_norm_head(txt))
        for t in seen_on_page:
            head_counts[t] += 1
        for t in seen_strict:
            head_counts_strict[t] += 1
    metrics["_header_texts"] = frozenset(
        t for t, n in head_counts.items() if n >= 3 and not t.isdigit())
    metrics["_header_texts_strict"] = frozenset(
        t for t, n in head_counts_strict.items() if n >= 3)
    # same recurrence map for the FOOTER zone (bottom 10%)
    foot_counts = Counter()
    for page in doc:
        ph = page.rect.height
        seen_on_page = set()
        for ln in page_lines(page):
            if ln.y0 <= 0.9 * ph:
                continue
            txt = " ".join(s["text"] for s in ln.spans).strip()
            if txt:
                seen_on_page.add(_norm_head(txt))
        for t in seen_on_page:
            foot_counts[t] += 1
    metrics["_footer_texts"] = frozenset(
        t for t, n in foot_counts.items() if n >= 3 and not t.isdigit())
    raw_full, raw_paddle, raw_mineru = [], [], []
    raw_by_page = {}

    if raw_only:
        for pno in range(1, len(doc) + 1):
            page = doc[pno - 1]
            ph = page.rect.height
            pw = page.rect.width
            content_lines = []
            kinds = {}
            for ln in page_lines(page):
                k = line_kind(ln, metrics, ph)
                if k in ("header", "footer"):
                    continue
                content_lines.append(ln)
                kinds[id(ln)] = k
            all_parts, body_parts, fn_parts = [], [], []
            for ln in order_reading_columns(content_lines, pw):
                k = kinds[id(ln)]
                txt = "".join(s["text"] for s in ln.spans)
                all_parts.append(txt)
                if k in ("fn_def_start", "fn_text"):
                    fn_parts.append(txt)
                else:
                    body_parts.append(txt)
            raw_by_page[pno] = ("\n".join(all_parts), "\n".join(body_parts), "\n".join(fn_parts))

        for pno in sorted(raw_by_page):
            all_raw, body_raw, fn_raw = raw_by_page[pno]
            raw_full.append({"bookPage": pno, "markdown": body_raw or all_raw})
            raw_paddle.append({"bookPage": pno, "markdown": body_raw,
                               "footnotes": fn_raw.replace("\n", " ")})
            raw_mineru.append({"bookPage": pno, "markdown": all_raw})
        for name, payload in (("raw_pages.json", raw_full),
                              ("raw_pages_mineru.json", raw_mineru),
                              ("raw_pages_paddle.json", raw_paddle)):
            with open(book_dir / name, "w", encoding="utf-8") as f:
                json.dump({"pages": payload}, f, ensure_ascii=False)
        print(f"  raw_pages{{,_paddle,_mineru}}.json written ({len(raw_full)} pages)")
        return

    # --- book-end notes section (pre-pass) --------------------------------
    # note_location=book_end: all notes live in one back section organized
    # by small-caps per-chapter headings ("chapter i / la salpêtrière…"),
    # numbering restarting at 1 per section. Sections map POSITIONALLY to
    # chapters carrying note_pages — heading text itself can misprint
    # (Madness p313 repeats "foreword" over the Introduction's note), so a
    # section/chapter count mismatch is a hard failure, never a guess.
    bookend_defs = {}    # chapter_id -> [def, ...]
    bookend_note_issues = {}  # chapter_id -> unnumbered-note issue strings
    if metrics["note_location"] == "book_end_notes":
        noted_chs = [ch for ch in chapters if ch.get("note_pages")]
        if not noted_chs:
            s = ba.get("note_start_page")
            e = ba.get("note_end_page")
            if s and e and isinstance(s, int) and isinstance(e, int):
                union = list(range(s, e + 1))
            else:
                union = []
        else:
            union = sorted({p for ch in noted_chs
                            for p in range(ch["note_pages"][0],
                                           ch["note_pages"][-1] + 1)})
        sec_lines = []   # (pno, Line)
        sizes = Counter()
        for pno in union:
            page = doc[pno - 1]
            ph = page.rect.height
            for ln in page_lines(page):
                if line_kind(ln, metrics, ph) in ("header", "footer"):
                    continue
                spans = [s for s in ln.spans if s["text"].strip()]
                if not spans:
                    continue
                raw_t = "".join(s["text"] for s in ln.spans).strip()
                if re.fullmatch(r"[A-ZÀ-Þ]( [A-ZÀ-Þ])+", raw_t):
                    continue  # spaced-caps running head ("N O T E S T O …")
                              # sitting below the positional header zone
                if re.fullmatch(r"\d{1,4}", raw_t):
                    continue  # stray foliation the footer zone missed
                if re.match(r"(?i)^\d{0,4}\s*notes to pages\b", raw_t):
                    continue  # notes-section running head, sometimes fused
                              # with the foliation on one line ("332Notes
                              # to Pages 2–4"); per-page ranges make it
                              # non-recurrent by design
                sec_lines.append((pno, ln))
                for s in spans:
                    sizes[round(s["size"], 1)] += len(s["text"].strip())
        if not sec_lines:
            raise SystemExit("book_end notes section is empty — check "
                             "chapters.json note_pages ranges")
        note_size = sizes.most_common(1)[0][0]

        def be_heading(ln):
            spans = [s for s in ln.spans if s["text"].strip()]
            raw = "".join(s["text"] for s in ln.spans).strip()
            if not raw:
                return False
            mx = max(round(s["size"], 1) for s in spans)
            if mx != note_size:
                # a non-note-size line is a heading even when it starts
                # with digits — section titles here are numbered chapters
                # ("1. The Perils of Imagination…"), defs are note-sized
                return True
            if len(raw) > 90:
                return False
            if re.match(r"^\d{1,3}\s?[.)]\s", raw):
                return False  # a definition line is never a heading
            # small caps INSIDE a citation line mark author names — a heading
            # line is small caps across EVERY word span
            return all(s["font"].upper().endswith("SC")
                       or s["font"].split("-")[-1].upper().startswith("SC")
                       for s in spans)

        def be_render(ln):
            parts, prev = [], None
            for s in ln.spans:
                if (prev is not None
                        and s["bbox"][0] - prev["bbox"][2] > 4.0
                        and parts and not "".join(parts).endswith(" ")):
                    parts.append(" ")
                md, _ = span_md(s, metrics["body_size"], in_note=True,
                                metrics=metrics)
                parts.append(md)
                prev = s
            return "".join(parts)

        sections = []    # {"heading": str, "defs": [...]}
        cur_sec, cur_def, expected = None, None, 1

        def be_close_def():
            nonlocal cur_def
            if cur_def is not None:
                cur_def["text"] = join_lines(
                    [p for p in cur_def.pop("_parts") if p])
                if cur_sec is not None:
                    cur_sec["defs"].append(cur_def)
                cur_def = None

        for pno, ln in sec_lines:
            raw = "".join(s["text"] for s in ln.spans)
            if be_heading(ln):
                be_close_def()
                h = raw.strip()
                if cur_sec is not None and not cur_sec["defs"]:
                    # multi-line heading ("chapter i" / "la salpêtrière…"):
                    # fold the continuation line into the open heading
                    cur_sec["heading"] = (cur_sec["heading"] + " " + h).strip()
                else:
                    cur_sec = {"heading": h, "defs": []}
                    sections.append(cur_sec)
                expected = 1
                continue
            m = re.match(r"^\s*(\d{1,3})\s?[.)]\s+", raw)
            if m and int(m.group(1)) == expected:
                be_close_def()
                num = m.group(1)
                txt = re.sub(r"^\s*" + re.escape(num) + r"\s?[.)]\s+", "",
                             be_render(ln).strip()).strip()
                cur_def = {"anchor": f"[^{num}]", "kind": "endnote_num",
                           "displayed_number": num, "text": "",
                           "source_page": pno, "anchor_page": None,
                           "_parts": [txt]}
                expected += 1
            else:
                t = be_render(ln).strip()
                if t and cur_def is not None:
                    cur_def["_parts"].append(t)
                elif t and cur_sec is not None:
                    # unnumbered note line before the first def (epigraph
                    # source notes) — no marker exists; preserve as an
                    # issue, never glue onto a definition
                    cur_sec.setdefault("orphans", []).append(f"p{pno}: {t}")
        be_close_def()
        sections = [s for s in sections if s["defs"]]
        if len(sections) != len(noted_chs):
            raise SystemExit(
                f"book-end notes: {len(sections)} sections with defs vs "
                f"{len(noted_chs)} chapters with note_pages — fix "
                f"chapters.json note_pages or the section split first "
                f"(sections: {[s['heading'][:40] for s in sections]})")

        def match_sec_to_ch(heading, chs):
            h_clean = re.sub(r"[^a-z0-9]", "", heading.lower())
            best_ch, best_score = None, 0
            for c in chs:
                c_clean = re.sub(r"[^a-z0-9]", "", c.get("title", "").lower())
                if h_clean in c_clean or c_clean in h_clean:
                    score = len(set(h_clean) & set(c_clean))
                    if score > best_score:
                        best_score = score
                        best_ch = c
            return best_ch

        matched_mapping = {}
        used_ch_ids = set()
        for sec in sections:
            m = match_sec_to_ch(sec["heading"], [c for c in noted_chs if c["id"] not in used_ch_ids])
            if m:
                matched_mapping[m["id"]] = sec
                used_ch_ids.add(m["id"])

        if len(matched_mapping) == len(noted_chs):
            for ch in noted_chs:
                sec = matched_mapping[ch["id"]]
                bookend_defs[ch["id"]] = sec["defs"]
                bookend_note_issues[ch["id"]] = [
                    f"unnumbered_note_line: {o} — kept out of the definitions "
                    "(no marker exists)" for o in sec.get("orphans", [])]
        else:
            for ch, sec in zip(noted_chs, sections):
                bookend_defs[ch["id"]] = sec["defs"]
                bookend_note_issues[ch["id"]] = [
                    f"unnumbered_note_line: {o} — kept out of the definitions "
                    "(no marker exists)" for o in sec.get("orphans", [])]

    last_def_global = None   # last def seen, for CROSS-chapter continuation
    chapter_results = []     # (ch, pages, all_defs, body_files) — notes files
                             # and audits are written after ALL chapters so a
                             # continuation can still reach back across a
                             # chapter boundary before hashes are sealed
    for ch in chapters:
        cid, pages = ch["id"], list(range(ch["start_page"], ch["end_page"] + 1))
        # chapter_end books: the chapter's note_pages carry the endnote
        # section. book_end books: notes were resolved in the pre-pass;
        # their note pages sit outside every chapter's body range.
        note_range = (frozenset(range(ch["note_pages"][0],
                                      ch["note_pages"][-1] + 1))
                      if ch.get("note_pages")
                      and metrics["note_location"] != "book_end_notes"
                      else frozenset())
        note_state = {"expected": 1, "open_def": None}
        page_objs, all_defs = {}, list(bookend_defs.get(cid, []))
        for pno in pages:
            obj, defs, orphans, body_raw, fn_raw = extract_page(
                doc, pno, cid, metrics, note_range=note_range,
                note_state=note_state)
            raw_by_page[pno] = (body_raw, fn_raw)
            if orphans:
                if metrics["note_location"] == "book_end_notes":
                    # book-end books have NO page-bottom footnotes: a "zone"
                    # orphan on a body page is small-print main content
                    # (caption, trialogue) — never glue it onto an endnote
                    obj["paragraphs"].append({
                        "pid": f"p{pno:03d}_{len(obj['paragraphs']) + 1}",
                        "kind": "body",
                        "text": join_lines(orphans),
                        "markers": [],
                        "continues_from_prev": False,
                        "continues_to_next": False,
                        "_flush_start": True, "_continuable": False,
                        "_hanging": False, "_n_lines": len(orphans),
                    })
                    obj["metadata"]["issues"].append(
                        "orphan_zone_as_body: small-print block on a body "
                        "page of a book-end-notes book (no page footnotes "
                        "exist) — kept as body text, review against the "
                        "page image")
                    orphans = []
                else:
                    attach_to = all_defs[-1] if all_defs else last_def_global
                    first = orphans[0].lstrip()
                    prev_open = attach_to is not None and ends_open(attach_to["text"])
                    if first.startswith("*"):
                        # editor-symbol note ("* Lapsus manifeste…"): the marker
                        # position is invisible in the text layer — keep the note
                        # text as a flagged body paragraph rather than gluing it
                        # onto the last endnote (silent pollution)
                        obj["paragraphs"].append({
                            "pid": f"p{pno:03d}_{len(obj['paragraphs']) + 1}",
                            "kind": "body",
                            "text": join_lines(orphans),
                            "markers": [],
                            "continues_from_prev": False,
                            "continues_to_next": False,
                            "_flush_start": True, "_continuable": False,
                            "_hanging": False, "_n_lines": len(orphans),
                        })
                        obj["metadata"]["issues"].append(
                            "editor_symbol_note_as_body: editor note (symbol-marked) "
                            "has no recoverable marker position in the text layer — "
                            "kept as body text, review against the page image")
                    elif attach_to is not None and prev_open:
                        # genuine continuation: the previous def ends mid-sentence
                        attach_to["text"] = join_lines([attach_to["text"]] + orphans)
                        attach_to["continued_on_page"] = pno
                    elif metrics.get("note_numbering") == "per_page" \
                            and not all_defs and first and not first[0].islower() \
                            and len(orphans) <= 5:
                        # The zone's first block carries no number — the text
                        # layer dropped it (same defect class as the inline body
                        # markers). Infer number 1 for the page's first def and
                        # flag it; lowercase-starts stay citation continuations.
                        txt = join_lines(orphans)
                        inferred = {"anchor": anchor_fmt(metrics, pno, "1"),
                                    "kind": marker_kind(metrics),
                                    "displayed_number": "1", "text": txt,
                                    "source_page": pno, "anchor_page": None}
                        defs.append(inferred)
                        apply_inline_markers(obj["paragraphs"], [inferred],
                                             metrics, pno,
                                             obj["metadata"]["issues"])
                        obj["metadata"]["issues"].append(
                            f"inferred_def_number: [^1] — zone block has no "
                            f"printed number in the text layer: {txt[:50]!r}")
                    elif attach_to is not None and len(orphans) <= 5:
                        attach_to["text"] = join_lines([attach_to["text"]] + orphans)
                        attach_to["continued_on_page"] = pno
                        obj["metadata"]["issues"].append(
                            "continuation_attached_after_closed_def: previous def "
                            "ends with a terminator; attachment is a guess — review")
                    elif attach_to is not None:
                        # a LARGE unnumbered block after a closed def is not a
                        # footnote continuation — it's small-print main content
                        # (Neuropsycho's trialogue pages set at footnote size).
                        # Gluing it onto the def would pollute the note; keep it
                        # as a body paragraph in reading position instead.
                        obj["paragraphs"].append({
                            "pid": f"p{pno:03d}_{len(obj['paragraphs']) + 1}",
                            "kind": "body",
                            "text": join_lines(orphans),
                            "markers": [],
                            "continues_from_prev": False,
                            "continues_to_next": False,
                            "_flush_start": True, "_continuable": False,
                            "_hanging": False, "_n_lines": len(orphans),
                        })
                        obj["metadata"]["issues"].append(
                            "orphan_zone_as_body: large unnumbered small-print "
                            "block (no def number; previous def closed) — kept as "
                            "body text, review against the page image")
                    else:
                        obj["metadata"]["issues"].append(
                            "footnote zone lines with no definition and no "
                            f"preceding def: {orphans[0][:60]!r} — review required")
            page_objs[pno] = obj
            for w in page_waivers.get(str(pno), []):
                obj["metadata"]["issues"].append(w)
            all_defs.extend(defs)

        # endnote books: recover in-body anchors chapter-wide — plain inline
        # digits ("Schmidt18") validated against the chapter's def set.
        # book_end_notes: defs came from the pre-pass; body markers are
        # usually real sup spans (already anchored), inline recovery only
        # mops up numbers the text layer dropped (or encoded as "!").
        chapter_issues = list(bookend_note_issues.get(cid, []))
        if (note_range or cid in bookend_defs) and all_defs:
            apply_inline_markers_chapter(page_objs, pages, all_defs,
                                         metrics, chapter_issues)

        # Chapter opener convention in this layout: an italic author byline
        # sits ABOVE the chapter title. assemble_chapter only recognizes the
        # title when it is the chapter's first subheading_h2 — a preceding
        # byline makes it inject a duplicate. Swap byline below the title
        # (the rendered result is "## Title / *Author*" either way).
        first_page = page_objs[pages[0]]["paragraphs"]
        if (len(first_page) >= 2
                and first_page[0]["kind"] == "body"
                and first_page[0]["text"].startswith("*")
                and len(first_page[0]["text"]) < 120
                and first_page[1]["kind"] == "subheading_h2"
                and _norm_title(first_page[1]["text"]) == _norm_title(ch["title"])):
            first_page[0], first_page[1] = first_page[1], first_page[0]
            for i, p in enumerate(first_page, 1):
                p["pid"] = f"p{pages[0]:03d}_{i}"

        # cross-page continuity: link prev page's last continuable para to
        # next page's first para when (a) prev ends mid-sentence, (b) the next
        # page starts flush against its kind's left margin. A mid-word split
        # (soft hyphen at page end) always links. An indented single-line
        # page-final block (letter closing/signature) never does.
        # On linking, the page-end soft hyphen is dropped (the word resumes on
        # the next page) and a same-word italic split (*Psycho*­ / *analyse*)
        # is re-seamed into one emphasis span.
        prev_para, prev_pno = None, None
        for pno in pages:
            paras = page_objs[pno]["paragraphs"]
            if paras and prev_para is not None:
                first = paras[0]
                prev_text = prev_para["text"].rstrip()
                prev_shy = prev_text.endswith(SOFT_HYPHEN)
                prev_indented_single = (not prev_para["_flush_start"]
                                        and prev_para["_n_lines"] <= 1)
                linkable = first["_flush_start"] or (
                    prev_para.get("_hanging") and not first["_flush_start"])
                if prev_para.get("_hanging") and not first["_flush_start"]:
                    first["_hanging"] = True  # hanging block continues
                if (prev_para["_continuable"] and first["_continuable"]
                        and linkable
                        and ends_open(prev_para["text"])
                        and not (prev_indented_single and not prev_shy)):
                    prev_para["continues_to_next"] = True
                    first["continues_from_prev"] = True
                    if prev_shy:
                        prev_para["text"] = prev_text[:-1]
                        if (prev_para["text"].endswith("*")
                                and not prev_para["text"].endswith("**")
                                and first["text"].startswith("*")
                                and not first["text"].startswith("**")):
                            prev_para["text"] = prev_para["text"][:-1]
                            first["text"] = first["text"][1:]
                    elif prev_text.endswith("-"):
                        # lexical hyphen at the page break ("somato-psycho-"
                        # / "sozialen"): verify forbids a trailing '-' on a
                        # continued paragraph; assemble's decide_join restores
                        # it from the raw page-boundary evidence.
                        prev_para["text"] = prev_text[:-1]
            continuable = [p for p in paras if p["_continuable"]]
            if continuable:
                prev_para, prev_pno = continuable[-1], pno
            elif paras:
                prev_para, prev_pno = None, None  # heading-only page breaks the chain
        for pno in pages[:-1]:
            paras = page_objs[pno]["paragraphs"]
            if not paras:
                continue
            last_c = [p for p in paras if p["_continuable"]]
            if not last_c:
                continue
            last = last_c[-1]
            if not last["continues_to_next"] and ends_open(last["text"]):
                if last["text"].rstrip().endswith(SOFT_HYPHEN):
                    continue  # mid-word split that failed to link: a REAL
                    # extraction gap — leave it for verify to flag
                page_objs[pno]["metadata"]["issues"].append(
                    f"gap_waived: text-layer layout evidence — page-final "
                    f"paragraph ends without terminator but is not a split "
                    f"paragraph (indented closing/signature block or followed "
                    f"by new heading/indented paragraph on p{pno + 1})")

        # strip helper fields, derive paragraph_summary, normalize, write.
        # Pure note pages carry no body JSON (vision-pipeline convention:
        # note-range pages without body are normal and skipped downstream).
        body_files = []
        for pno in pages:
            obj = page_objs[pno]
            if obj.pop("_pure_note", False):
                continue
            obj.pop("_left", None)
            for p in obj["paragraphs"]:
                p.pop("_flush_start", None)
                p.pop("_continuable", None)
                p.pop("_hanging", None)
                p.pop("_n_lines", None)
            # always recompute: orphan-attach (editor-symbol / small-print
            # blocks) can append paragraphs after extract_page stamped a
            # zero summary on an empty page (Porter p16 stale-summary
            # BLOCKED)
            paras = obj["paragraphs"]
            cfp = bool(paras and paras[0].get("continues_from_prev"))
            ctn = bool(paras and paras[-1].get("continues_to_next"))
            obj["paragraph_summary"] = {
                "continues_from_prev": cfp,
                "continues_to_next": ctn,
                "complete_paragraph_count":
                    max(0, len(paras) - int(cfp) - int(ctn)),
            }
            normalize_body_page(obj)
            fp = body_dir / f"page_{pno:03d}.json"
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            body_files.append(str(fp))

        # chapter notes file + audit are deferred to the post-loop pass
        chapter_results.append((ch, pages, all_defs, body_files,
                                chapter_issues))
        if all_defs:
            last_def_global = all_defs[-1]
        print(f"  ch{cid}: pages {pages[0]}-{pages[-1]} "
              f"({len(pages)} pages, {len(all_defs)} footnotes)")

        # raw_pages material (per page; raw line texts captured at extraction):
        # raw_pages.json = body only (build_join_ctx reads it for page-boundary
        # hyphen evidence — the body must actually end the page); mineru = body
        # + footnote zone (like a real engine); paddle = body + footnotes field.
        pass  # deferred to the post-loop pass (needs uncovered pages too)

    for ch, pages, all_defs, body_files, chapter_issues in chapter_results:
        cid = ch["id"]
        seen = Counter(d["anchor"] for d in all_defs)
        dups = [a for a, n in seen.items() if n > 1]
        if dups:
            raise SystemExit(
                f"duplicate footnote anchors in chapter {cid}: {dups} — "
                "chapter boundaries do not match the book's numbering restarts; "
                "fix chapters.json before proceeding.")
        notes_obj = {"schema_version": 2, "chapter_id": cid,
                     "definitions": all_defs,
                     "issues": (list(waivers.get(cid, []))
                                + chapter_issues)}
        with open(notes_dir / f"chapter_{cid}.json", "w", encoding="utf-8") as f:
            json.dump(notes_obj, f, ensure_ascii=False, indent=2)

        write_audit(str(book_dir), {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "task": "textlayer_extract",
            "batch_id": f"ch{cid}_textlayer",
            "chapter": cid,
            "pages": pages,
            "provider": "none",
            "model": "pymupdf-textlayer",
            "body_files": body_files,
            "notes_added": len(all_defs),
            "notes_replaced": 0,
            # bind the notes file's hash even when zero defs were added —
            # worker_call.write_audit only hashes on notes_added/replaced,
            # leaving 0-def chapters with a stale prior hash (gate blocked
            # ch001 on exactly this)
            "notes_sha256": file_hash(notes_dir / f"chapter_{cid}.json"),
            "status": "ok",
        })

    # cover ALL PDF pages in raw_pages (gates require raw count == PDF count)
    covered = set(raw_by_page)
    for pno in range(1, len(doc) + 1):
        if pno not in covered:
            raw_by_page[pno] = (doc[pno - 1].get_text("text"), "")
    for pno in sorted(raw_by_page):
        body_raw, fn_raw = raw_by_page[pno]
        raw_full.append({"bookPage": pno, "markdown": body_raw})
        raw_paddle.append({"bookPage": pno, "markdown": body_raw,
                           "footnotes": fn_raw.replace("\n", " ")})
        raw_mineru.append({"bookPage": pno,
                           "markdown": body_raw + ("\n" + fn_raw if fn_raw else "")})
    for name, payload in (("raw_pages.json", raw_full),
                          ("raw_pages_mineru.json", raw_mineru),
                          ("raw_pages_paddle.json", raw_paddle)):
        with open(book_dir / name, "w", encoding="utf-8") as f:
            json.dump({"pages": payload}, f, ensure_ascii=False)
    print(f"  raw_pages{{,_paddle,_mineru}}.json written ({len(raw_full)} pages)")


# ---------------------------------------------------------------------------
# prepare: toc.json / book_analysis.json / chapters.json
# ---------------------------------------------------------------------------

def build_chapters(doc, document_type="book", title=None):
    """Outline is structural evidence, never an unchecked page-range authority."""
    total = len(doc)
    if not total:
        raise ValueError("empty PDF")
    toc = [(level, label, page) for level, label, page in doc.get_toc()
           if isinstance(page, int) and 1 <= page <= total]
    if document_type in ("paper", "chapter"):
        return [(title or doc.metadata.get("title") or "Document", 1, total, "chapter")]
    if not toc:
        return [(title or doc.metadata.get("title") or "Document", 1, total, "chapter")]
    starts = []
    i = 0
    while i < len(toc):
        level, label, page = toc[i]
        j = i + 1
        while j < len(toc) and toc[j][0] > level:
            j += 1
        child = next((toc[k][2] for k in range(i + 1, j) if toc[k][0] == level + 1), None)
        starts.append((label, page, "chapter"))
        i = i + 1 if level == 1 and child is not None and child > page else j
    # Co-located headings remain internal; monotonically increasing starts only.
    unique = []
    for entry in starts:
        if not unique or entry[1] > unique[-1][1]:
            unique.append(entry)
    if unique[0][1] > 1:
        unique.insert(0, ("Front Matter", 1, "front_matter"))
    elif len(unique) > 1 and re.fullmatch(r"(?i)(cover|front matter|title page|umschlag|封面)", unique[0][0].strip()):
        unique[0] = ("Front Matter", 1, "front_matter")
    return [(label, start, unique[k + 1][1] - 1 if k + 1 < len(unique) else total, role)
            for k, (label, start, role) in enumerate(unique)]


def run_prepare(book_dir, force=False, metrics_only=False, profile_path=None):
    book_dir = Path(book_dir)
    pdf_path = next(book_dir.glob("*.pdf"))
    ai = book_dir / "ai_convert"
    ai.mkdir(parents=True, exist_ok=True)

    doc = fitz.open(pdf_path)
    metrics, sizes, bold_sizes = detect_metrics(doc)
    print("font sizes (pt: chars):", dict(sizes.most_common(8)))
    print("detected metrics:", json.dumps(metrics))
    if metrics["footnote_size"] is None or metrics["def_num_size"] is None:
        print("NOTE: no tiny def-number size detected — inline 'N. ' def-start "
              "detection with sequential validation will be used instead.")

    if metrics_only:
        # Merge font metrics into an EXISTING book_analysis.json (e.g. one
        # curated by the vision pipeline) without touching toc/chapters.
        ba_path = ai / "book_analysis.json"
        if not ba_path.exists():
            raise SystemExit(f"{ba_path} missing — --metrics-only requires an "
                             "existing book_analysis.json")
        ba = json.load(open(ba_path, encoding="utf-8"))
        ba["text_layer_metrics"] = metrics
        with open(ba_path, "w", encoding="utf-8") as f:
            json.dump(ba, f, ensure_ascii=False, indent=2)
        print(f"  text_layer_metrics merged into {ba_path}")
        return

    for name in ("toc.json", "book_analysis.json", "chapters.json"):
        if (ai / name).exists() and not force:
            raise SystemExit(f"{ai / name} exists — re-run with --force to regenerate.")

    profile_file = Path(profile_path) if profile_path else book_dir / "document_profile.json"
    if not profile_file.exists():
        raise SystemExit("新建结构配置需要 document_profile.json 或 --profile；语言与注释体例不能使用固定默认值")
    profile = json.loads(profile_file.read_text(encoding="utf-8"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
    from document_pipeline import validate_profile
    validate_profile(profile, len(doc))
    if profile.get("layout") != "single" or profile.get("regions") or profile.get("start_page", 1) != 1 or profile.get("end_page", len(doc)) != len(doc):
        raise SystemExit("先运行 document_pipeline normalize，文字层提取只处理已确定范围与阅读顺序的底本")
    chapters = build_chapters(doc, profile["document_type"], profile.get("title"))
    ch_json = [
        {"id": f"{k + 1:03d}", "title": title,
         "start_page": start, "end_page": end}
        for k, (title, start, end, _role) in enumerate(chapters)
    ]
    with open(ai / "chapters.json", "w", encoding="utf-8") as f:
        json.dump(ch_json, f, ensure_ascii=False, indent=2)

    toc_entries = [
        {"title": title, "printed_start": next((m.get("printed_page") for m in profile.get("source_page_map", []) if m.get("logical_page") == start), None), "offset": None,
         "target_pdf_page": start, "role_hint": role}
        for title, start, _end, role in chapters
    ]
    with open(ai / "toc.json", "w", encoding="utf-8") as f:
        json.dump({"entries": toc_entries}, f, ensure_ascii=False, indent=2)

    ba = {
        **profile,
        "chapter_title_case": "preserve",
        "text_flow": "cjk" if profile["language"] in ("zh", "ja", "ko") else "latin",
        "writing_direction": profile.get("writing_direction", "horizontal"),
        "total_pages": len(doc),
        "source_type": "born_digital_text_layer",
        "ocr_footnote_quality": "n/a (born-digital text layer)",
        "text_layer_metrics": metrics,
        "worker_profile": ("Reliable PDF text layer is verification reference only; transcribe the page image visually. " if profile.get("transcription_method")=="vision" else "Reliable PDF text layer; deterministic extraction. ") + profile.get("worker_profile", ""),
    }
    with open(ai / "book_analysis.json", "w", encoding="utf-8") as f:
        json.dump(ba, f, ensure_ascii=False, indent=2)

    print(f"\n{len(ch_json)} chapters:")
    for c in ch_json:
        print(f"  {c['id']}: p{c['start_page']:>3}-{c['end_page']:>3}  {c['title'][:70]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("book_dir")
    ap.add_argument("command", choices=["prepare", "extract", "all"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--profile", help="Verified document structure profile")
    ap.add_argument("--metrics-only", action="store_true",
                    help="prepare: only merge detected font metrics into an "
                         "existing book_analysis.json (keeps curated "
                         "toc/chapters/book_analysis)")
    ap.add_argument("--raw-only", action="store_true",
                    help="extract: only generate raw_pages{,_paddle,_mineru}.json without body/notes extraction")
    args = ap.parse_args()
    if args.command in ("prepare", "all"):
        run_prepare(args.book_dir, force=args.force,
                    metrics_only=args.metrics_only, profile_path=args.profile)
    if args.command in ("extract", "all"):
        run_extract(args.book_dir, force=args.force, raw_only=args.raw_only)


if __name__ == "__main__":
    main()
