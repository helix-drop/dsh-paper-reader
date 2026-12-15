#!/usr/bin/env python3
"""verify_textlayer_structure.py — structural gates for the textlayer branch.

The fnm-ai-convert gate suite was built for the vision pipeline, whose risk
is CONTENT error (hallucination, misreads). The textlayer branch's content is
verbatim from the PDF by construction; its risk is STRUCTURE (segmentation,
classification, cross-page linking). This gate checks structure against the
PDF geometry directly — independent of tl_convert's paragraph logic:

  G1 segmentation consistency (per page):
     - paragraph-final soft hyphen → BLOCKED (an unlinked mid-word split)
     - possible over-split: para A's last line is justified-full AND ends
       without a sentence terminator, and para B starts flush at the same
       margin with a normal line gap → BLOCKED
     - possible over-merge: a paragraph whose internal line transitions
       contain a first-line indent or a paragraph-sized vertical gap
       → WARNING
  G2 footnote zone reconciliation (per page):
     every footnote-zone line must be accounted for: each definition's number
     must exist as a def-number span, its text must match the zone text
     following that number, and continuation lines before the first number
     must match the tail of the previous page's last definition
  G3 census assertions (whole book):
     - superscript digit spans in body area == markers in body JSON (per page)
     - zero U+00AD in any body/notes JSON

Usage: verify_textlayer_structure.py <book_dir>   (exit 1 on any BLOCKED)
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

import fitz  # PyMuPDF

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import tl_convert as tl  # noqa: E402

ENDNOTE_LOCS = ("chapter_end_notes", "book_end_notes", "mixed")

BLOCKED, WARNINGS = [], []


def _norm(s):
    """Loose comparison: strip markdown emphasis/anchors, case-fold,
    drop all non-alphanumerics."""
    s = re.sub(r"\[\^[^\]]+\]", "", s)
    return re.sub(r"[^0-9a-zà-ÿœæ]+", "", s.lower())


def _norm_keep_space(s):
    s = re.sub(r"\[\^[^\]]+\]", "", s)
    s = re.sub(r"[*_]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# G1 segmentation consistency
# ---------------------------------------------------------------------------

def check_g1(doc, page_obj, content, metrics, right_edge):
    pno = page_obj["book_page"]
    paras = [p for p in page_obj["paragraphs"]
             if p["kind"] in ("body", "blockquote")]
    if not paras:
        return
    lefts = {}
    for k in ("body", "blockquote"):
        xs = [ln.x0 for kk, ln in content if kk == k]
        lefts[k] = min(xs) if xs else 48.0
    ys = sorted(ln.y0 for k, ln in content if k in ("body", "blockquote"))
    gaps = [b - a for a, b in zip(ys, ys[1:]) if b - a > 3]
    line_gap = tl.baseline_gap(gaps) if gaps else 13.0

    # y-position each paragraph's first/last line via text prefix/suffix
    def find_line_y(text_head, text_tail):
        head_n = _norm(text_head)[:24]
        tail_n = _norm(text_tail)[-24:]
        first_y = last_y = None
        for k, ln in content:
            if k in ("fn_def_start", "fn_text"):
                break
            ln_n = _norm("".join(s["text"] for s in ln.spans))
            # short probes ("Ihr") must match the whole line, else they hit
            # any line containing "ihr*"; long probes match by prefix
            head_hit = bool(head_n) and (
                ln_n == head_n if len(head_n) < 20 else ln_n.startswith(head_n[:20]))
            tail_hit = bool(tail_n) and (
                ln_n == tail_n if len(tail_n) < 20 else tail_n[-20:] in ln_n)
            if first_y is None and head_hit:
                first_y = ln.y0
            if tail_hit:
                last_y = ln.y0
        return first_y, last_y

    for i, para in enumerate(paras):
        text = para["text"]
        if text.rstrip().endswith(tl.SOFT_HYPHEN):
            BLOCKED.append(f"G1 p{pno} {para['pid']}: paragraph-final soft "
                           "hyphen (unlinked mid-word split)")
        if i + 1 >= len(paras):
            break
        nxt = paras[i + 1]
        if para["kind"] != nxt["kind"]:
            # kind-change boundary (blockquote → body): the "quote sandwich"
            # (prose continues mid-sentence after an indented quote) is a
            # legitimate two-paragraph structure; the gap arithmetic of the
            # over-split test only means anything within one kind's pitch
            continue
        a_open = tl.ends_open(text)
        if not a_open:
            continue
        # short fully-italic line (abstract sub-title, "*Esquirol at La
        # Salpêtrière*"): its boundary with the following prose is a title
        # edge, not a prose split
        if (len(text) < 80 and text.lstrip().startswith("*")
                and text.rstrip().endswith("*")):
            continue
        # flattened figure-label paragraph (" | "-joined cells, flagged in
        # issues): its boundary with the following prose is a figure edge,
        # not a prose split
        if " | " in text and any(
                "figure_labels_flattened" in iss
                for iss in page_obj.get("metadata", {}).get("issues", [])):
            continue
        # over-split candidate: A justified-full + open ending, B flush at
        # the same margin, normal vertical gap
        kind = para["kind"]
        a_first_y, a_last_y = find_line_y(text[:60], text[-60:])
        b_first_y, _ = find_line_y(nxt["text"][:60], nxt["text"][-60:])
        if a_last_y is None or b_first_y is None:
            continue
        a_last_ln = next((ln for k, ln in content
                          if k in ("body", "blockquote")
                          and abs(ln.y0 - a_last_y) < 0.5), None)
        if a_last_ln is None:
            continue
        a_x1 = max(s["bbox"][2] for s in a_last_ln.spans if s["text"].strip())
        a_x0 = a_last_ln.x0
        b_first_ln = next((ln for k, ln in content
                           if k in ("body", "blockquote")
                           and abs(ln.y0 - b_first_y) < 0.5), None)
        b_x0 = b_first_ln.x0 if b_first_ln is not None else 0.0
        b_x1 = (max((s["bbox"][2] for s in b_first_ln.spans if s["text"].strip()),
                    default=0.0) if b_first_ln is not None else 0.0)
        b_head = nxt["text"].lstrip()
        # A wrap continuation is flush AND full-width-ish. Exempt: indented B
        # (deliberate new paragraph, e.g. em-dash parenthetical on p108),
        # short B line (hard-set closing/address line), and lines that open
        # a new block (P.S. / salutation / list marker).
        if b_x0 > lefts.get(kind, 48.0) + 12:
            continue
        if b_x1 and b_x1 < lefts.get(kind, 48.0) + 0.6 * (right_edge - lefts.get(kind, 48.0)):
            continue
        if re.match(r"^(P\.?\s?S\.?|Sehr\b|Verehrter|Verehrte|Lieber|Liebe\b"
                    r"|[a-z]\)\s|\d{1,2}[.)]\s)", b_head):
            continue
        full_width = a_x1 > right_edge - 30
        same_margin = abs(a_x0 - lefts.get(kind, 48.0)) <= 5
        normal_gap = b_first_y - a_last_y <= 1.35 * line_gap
        if full_width and same_margin and normal_gap:
            BLOCKED.append(
                f"G1 p{pno} {para['pid']}→{nxt['pid']}: possible over-split — "
                f"justified-full line ends open {text[-40:]!r}, next paragraph "
                f"starts flush {nxt['text'][:40]!r} at the same margin")

    # over-merge: internal indent or paragraph gap inside one paragraph.
    # Exempt: list items (their text margin IS an apparent indent), figure
    # pages (label paragraph). Paragraphs are aligned to their source lines
    # by GREEDY TILING in reading order over ALL paragraph kinds (short
    # prefix probes misfire on duplicated phrases; superscript spans are
    # dropped from the line side — they became [^N] anchors in paragraph
    # text, which _norm removes).
    if "figure" in page_obj.get("regions", []):
        return

    def ln_text(ln):
        return "".join(s["text"] for s in ln.spans
                       if not (s["flags"] & 1
                               and round(s["size"], 1) < 0.95 * metrics["body_size"]))

    flow = []
    for k, ln in content:
        if k in ("fn_def_start", "fn_text"):
            break
        if k == "table":
            flow.append((ln, _norm(ln[0] if isinstance(ln, tuple) else "")))
        else:
            flow.append((ln, _norm(ln_text(ln))))
    li = 0
    for para in page_obj["paragraphs"]:
        para_n = _norm(para["text"])
        lines_of_para = []
        acc = ""
        tail = para_n[-16:] if len(para_n) >= 16 else para_n
        # Chapter-opener byline swap: the extractor moves an italic author
        # byline BELOW the title heading in the JSON, so the byline's source
        # line sits BEFORE the cursor. Detect and consume nothing. EXACT
        # match required — a substring check false-fires when a heading
        # merely shares words with a previous line ("…und Ludwig Binswanger"
        # in the title vs the letter heading on p18).
        if li > 0 and para_n and any(para_n == flow[k][1]
                                     for k in range(max(0, li - 3), li)):
            continue
        # consume until the accumulated text ENDS WITH the paragraph tail —
        # endswith, not `in`: a repeated phrase ("human sciences" on p116)
        # must not terminate consumption early. A 2-3 char widow line
        # ("phy.") must be consumed; a short para (date line) must not eat
        # its neighbour. The cap only localizes genuine text/stream drift.
        while li < len(flow):
            if acc and (not tail or acc.endswith(tail)):
                break
            if len(acc) > len(para_n) * 1.3 + 30:
                break
            entry = flow[li]
            if isinstance(entry[0], tuple):  # table payload
                lines_of_para.append(None)
            else:
                lines_of_para.append(entry[0])
            acc += entry[1]
            li += 1
        if para["kind"] not in ("body", "blockquote"):
            continue
        if re.match(r"^([a-z][.)]|\d{1,2}[.)])\s", para["text"]):
            continue
        geo = [l for l in lines_of_para if l is not None]
        margin = min((l.x0 for l in geo), default=48.0)
        for a, b in zip(geo, geo[1:]):
            if b.x0 > margin + 12:
                WARNINGS.append(
                    f"G1 p{pno} {para['pid']}: possible over-merge — internal "
                    f"first-line indent before {''.join(s['text'] for s in b.spans)[:40]!r}")
                break
            if b.y0 - a.y0 > 1.35 * line_gap:
                WARNINGS.append(
                    f"G1 p{pno} {para['pid']}: possible over-merge — internal "
                    f"paragraph gap before {''.join(s['text'] for s in b.spans)[:40]!r}")
                break


# ---------------------------------------------------------------------------
# G2 footnote zone reconciliation
# ---------------------------------------------------------------------------

def check_g2(page_obj, content, defs_here, prev_last_def, metrics):
    pno = page_obj["book_page"]
    # only FULL figure pages (figure_page()/figure plate pages) carry no
    # footnote zone; an embedded figure block on a text page must NOT skip
    # reconciliation — returning early here would leave prev_last_def stale
    # and break the continuation chain on the following page (Neuropsycho
    # p76→p77)
    if any(str(i).startswith(("figure_page:", "figure_plate:"))
           for i in page_obj.get("metadata", {}).get("issues", [])):
        return prev_last_def
    zone = [(k, ln) for k, ln in content if k in ("fn_def_start", "fn_text")]
    if not zone and not defs_here:
        return prev_last_def
    ds = None
    # split zone into: continuation lines (before first def number) + per-def
    # raw segments keyed by displayed number
    continuation, segments = [], {}
    cur = None
    expected = None
    for k, ln in zone:
        # inline "N. " def starts (books without tiny def-number spans):
        # sequential validation, same rule as the extractor
        if k == "fn_text" and metrics.get("def_num_size") is None:
            m = re.match(r"^\s*(\d{1,2}|[IVXl!])(?:\s?[.)]\s?|\s+(?=[A-ZÀ-Þ«»*]))",
                         "".join(s["text"] for s in ln.spans if s["text"].strip()))
            if m and (m.group(1) in ("I", "V", "X", "l", "!") and expected is None
                      or expected is None and m.group(1).isdigit() and int(m.group(1)) == 1
                      or expected is not None and m.group(1).isdigit() and int(m.group(1)) == expected):
                k = "fn_def_start"
        if k == "fn_def_start":
            if metrics.get("def_num_size") is None:
                # inline style: the number lives inside the first text span
                m2 = re.match(r"^\s*(\d{1,2}|[IVXl!])(?:\s?[.)]\s?|\s+)",
                              "".join(s["text"] for s in ln.spans))
                cur = m2.group(1) if m2 else ln.spans[0]["text"].strip()
                if cur in ("I", "V", "X", "l", "!"):
                    cur = "1"
                first_txt = re.sub(r"^\s*" + re.escape(m2.group(1)) + r"(?:\s?[.)]\s?|\s+)",
                                   "", "".join(s["text"] for s in ln.spans)) if m2 else ""
            else:
                cur = ln.spans[0]["text"].strip()
                first_txt = "".join(s["text"] for s in ln.spans[1:])
            segments[cur] = [first_txt]
            if cur.isdigit():
                expected = int(cur) + 1
        elif cur is None:
            continuation.append("".join(s["text"] for s in ln.spans))
        else:
            segments[cur].append("".join(s["text"] for s in ln.spans))
    # resolve zone-first unnumbered lines BEFORE the segment checks
    if continuation:
        cont_n = _norm("".join(continuation))
        # the extractor keeps a large unnumbered block after a closed def as
        # BODY text (small-print main content like Neuropsycho's trialogue) —
        # the page carries an explicit orphan_zone_as_body issue
        if any("orphan_zone_as_body" in str(i)
               or "editor_symbol_note_as_body" in str(i)
               for i in page_obj.get("metadata", {}).get("issues", [])):
            return prev_last_def
        # an unnumbered zone-first block can be the page's own first def
        # (text layer dropped the printed number — the extractor infers it):
        # accept when this page's first def starts with the block's content
        first_def = defs_here[0] if defs_here else None
        inferred = (first_def is not None
                    and first_def["displayed_number"] == "1"
                    and len(cont_n) >= 8
                    and _norm(first_def["text"]).startswith(cont_n[:30]))
        if inferred:
            # treat the unnumbered block as that def's zone segment
            segments[first_def["displayed_number"]] = list(continuation)
        elif prev_last_def is None or \
                prev_last_def.get("continued_on_page") != pno:
            BLOCKED.append(
                f"G2 p{pno}: {len(continuation)} continuation line(s) before "
                f"first def number but previous def lacks continued_on_page: "
                f"{''.join(continuation)[:60]!r}")
        else:
            tail_n = _norm(prev_last_def["text"])[-len(cont_n):]
            import difflib
            if cont_n and difflib.SequenceMatcher(
                    None, tail_n, cont_n).ratio() < 0.85:
                BLOCKED.append(
                    f"G2 p{pno}: continuation lines do not match previous "
                    f"def tail: cont={cont_n[:50]!r} tail={tail_n[-50:]!r}")
    # each def: number span exists (guaranteed by fn_def_start) and text matches
    by_num = {d["displayed_number"]: d for d in defs_here}
    for num, raw_lines in segments.items():
        d = by_num.get(num)
        raw_n = _norm("".join(raw_lines))
        if d is None:
            BLOCKED.append(f"G2 p{pno}: footnote {num} in zone but missing "
                           "from notes definitions")
            continue
        def_n = _norm(d["text"])
        if raw_n and def_n:
            # the zone segment must match the definition's BEGINNING (same
            # source; join noise only). A def continued on later pages has
            # more text after the segment; a short segment vs a long def
            # must not be penalized for length difference.
            import difflib
            r = difflib.SequenceMatcher(None, raw_n, def_n[: len(raw_n)]).ratio()
            if r < 0.85:
                BLOCKED.append(
                    f"G2 p{pno} [^{num}]: definition/zone mismatch (r={r:.2f}) "
                    f"raw={raw_n[:50]!r} def={def_n[:50]!r}")
        if not raw_n:
            BLOCKED.append(f"G2 p{pno} [^{num}]: empty zone segment")
    for num in by_num:
        if num not in segments:
            BLOCKED.append(f"G2 p{pno} [^{num}]: definition has no zone segment")
    last = defs_here[-1] if defs_here else prev_last_def
    return last


# ---------------------------------------------------------------------------
# G3 census assertions
# ---------------------------------------------------------------------------

def check_g3(doc, page_obj, content, metrics):
    pno = page_obj["book_page"]
    body_size = metrics["body_size"]
    sup = 0
    for k, ln in content:
        if k in ("header", "footer", "fn_def_start", "fn_text"):
            continue
        for s in ln.spans:
            if (s["flags"] & 1 and s["text"].strip().isdigit()
                    and round(s["size"], 1) < 0.95 * body_size):
                sup += 1
            elif not (s["flags"] & 1):
                # Unicode superscript glyph markers (¹²³…) — the other
                # marker style this branch recognizes
                sup += len(tl._SUP_GLYPH_RE.findall(s["text"]))
    marks = sum(len(p["markers"]) for p in page_obj["paragraphs"])
    if sup == 0 and marks > 0:
        return  # inline-recovered markers: no geometric census possible
    if sup != marks:
        # some text layers encode the marker glyph as a plain "!" in marker
        # position (font codepoint quirk, no superscript span) — count those
        # too when the span census alone cannot explain the markers
        bang = 0
        if marks > sup:
            for k, ln in content:
                if k in ("header", "footer", "fn_def_start", "fn_text"):
                    continue
                txt = "".join(s["text"] for s in ln.spans)
                bang += len(re.findall(
                    r"(?<=[" + tl._INLINE_AFTER + r"])!(?=\s*["
                    + tl._INLINE_DELIM + r"]|\s|$)", txt))
        if sup + bang != marks:
            BLOCKED.append(f"G3 p{pno}: superscript census {sup}"
                           + (f"+{bang} bang-glyphs" if bang else "")
                           + f" != markers {marks}")


# ---------------------------------------------------------------------------
# G4 running-head leakage
# ---------------------------------------------------------------------------

def check_g4(page_obj):
    """Spaced-caps running heads ("I X . M O R A L   T R E A T M E N T")
    embedded in body text. The extractor classifies them as header; any
    survivor inside a body/blockquote paragraph is a leak. The heads glue
    INTO paragraphs, so scan token runs inside the text, not whole lines."""
    pno = page_obj["book_page"]
    for p in page_obj["paragraphs"]:
        if p["kind"] not in ("body", "blockquote", "poetry"):
            continue
        plain = re.sub(r"\[\^[^\]]+\]", " ", p["text"])
        plain = re.sub(r"[*_~]", " ", plain)
        toks = plain.split()
        run = []
        for t in toks + [" "]:
            if re.fullmatch(r"[A-ZÀ-Þ0-9][.:]?|[.:;/–—]", t):
                run.append(t)
            else:
                # ≥4 tokens AND ≥3 of them letters — spaced ellipses in
                # quotations (". . . A") must not trip this
                if (len(run) >= 4
                        and sum(1 for x in run if x[0].isalpha()) >= 3):
                    BLOCKED.append(
                        f"G4 p{pno} {p['pid']}: spaced-caps running head "
                        f"leaked into body text: {' '.join(run)[:60]!r}")
                    break
                run = []


# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) != 2:
        sys.exit("usage: verify_textlayer_structure.py <book_dir>")
    book_dir = Path(sys.argv[1])
    ai = book_dir / "ai_convert"
    ba = json.load(open(ai / "book_analysis.json", encoding="utf-8"))
    metrics = dict(ba["text_layer_metrics"])
    metrics["note_numbering"] = ba.get("note_numbering", "per_chapter")
    metrics["note_location"] = ba.get("note_location", "per_page_bottom")
    chapters = json.load(open(ai / "chapters.json", encoding="utf-8"))
    pdf_path = next(book_dir.glob("*.pdf"))
    doc = fitz.open(pdf_path)
    # same running-head recurrence map as the extractor (see tl_convert)
    head_counts = Counter()
    head_counts_strict = Counter()
    for page in doc:
        ph = page.rect.height
        seen_on_page = set()
        seen_strict = set()
        for ln in tl.page_lines(page):
            if ln.y0 >= 0.12 * ph:
                break
            txt = " ".join(s["text"] for s in ln.spans).strip()
            if txt:
                seen_strict.add(tl._norm_head_strict(txt))
                if ln.y0 < 0.07 * ph:
                    # stripped map stays on the narrow zone — see tl_convert
                    seen_on_page.add(tl._norm_head(txt))
        for t in seen_on_page:
            head_counts[t] += 1
        for t in seen_strict:
            head_counts_strict[t] += 1
    metrics["_header_texts"] = frozenset(
        t for t, n in head_counts.items() if n >= 3 and not t.isdigit())
    metrics["_header_texts_strict"] = frozenset(
        t for t, n in head_counts_strict.items() if n >= 3)
    # and the footer-zone recurrence map (bottom 10%) — same discipline
    foot_counts = Counter()
    for page in doc:
        ph = page.rect.height
        seen_on_page = set()
        for ln in tl.page_lines(page):
            if ln.y0 <= 0.9 * ph:
                continue
            txt = " ".join(s["text"] for s in ln.spans).strip()
            if txt:
                seen_on_page.add(tl._norm_head(txt))
        for t in seen_on_page:
            foot_counts[t] += 1
    metrics["_footer_texts"] = frozenset(
        t for t, n in foot_counts.items() if n >= 3 and not t.isdigit())

    u00ad = 0
    prev_last_def = None  # threaded across chapters: continuations can span
                          # a chapter boundary (extractor attaches globally)
    for ch in chapters:
        cid = ch["id"]
        notes = json.load(open(ai / "edits" / "notes" / f"chapter_{cid}.json",
                               encoding="utf-8"))
        defs_by_page = {}
        for d in notes["definitions"]:
            defs_by_page.setdefault(d["source_page"], []).append(d)
        # endnote books: note-range pages are checked against the notes
        # section's line content (no page-bottom zone); body pages that lack
        # a body JSON are pure note pages
        note_range = (set(range(ch["note_pages"][0], ch["note_pages"][-1] + 1))
                      if ch.get("note_pages") else set())
        for pno in range(ch["start_page"], ch["end_page"] + 1):
            bp_path = ai / "edits" / "body" / f"page_{pno:03d}.json"
            if not bp_path.exists():
                if pno in note_range:
                    continue  # pure note page — no body JSON by design
                BLOCKED.append(f"G0 p{pno}: body JSON missing "
                               "(not a note-range page)")
                continue
            page_obj = json.load(open(bp_path, encoding="utf-8"))
            lines = tl.page_lines(doc[pno - 1])
            content = [(tl.line_kind(ln, metrics, doc[pno - 1].rect.height), ln)
                       for ln in lines]
            # header/footer lines are not content — if they leak into the
            # tiling they get consumed into the first paragraph and fake an
            # "internal gap" on every page with a running head
            content = [(k, ln) for k, ln in content
                       if k not in ("header", "footer")]
            content = tl.extend_fn_zone(content, metrics, doc[pno - 1].rect.height)
            right_edge = max((s["bbox"][2] for _k, ln in content
                              for s in ln.spans if s["text"].strip()),
                             default=434.0)
            check_g1(doc, page_obj, content, metrics, right_edge)
            if metrics.get("note_location") in ENDNOTE_LOCS \
                    and pno not in note_range:
                pass  # endnote books carry no page-bottom footnotes — a
                      # "zone" on a body page is an enumerated list or an
                      # editor-symbol note block, not a numeric footnote
            else:
                prev_last_def = check_g2(page_obj, content,
                                         defs_by_page.get(pno, []),
                                         prev_last_def, metrics)
            check_g3(doc, page_obj, content, metrics)
            check_g4(page_obj)
            for p in page_obj["paragraphs"]:
                if tl.SOFT_HYPHEN in p["text"]:
                    u00ad += 1
        for d in notes["definitions"]:
            if tl.SOFT_HYPHEN in d["text"]:
                u00ad += 1
    if u00ad:
        BLOCKED.append(f"G3: {u00ad} paragraph(s)/definition(s) still contain U+00AD")

    for w in WARNINGS:
        print(f"⚠ {w}")
    for b in BLOCKED:
        print(f"✗ {b}")
    print(f"\nG1/G2/G3: {len(BLOCKED)} BLOCKED, {len(WARNINGS)} WARNING")
    sys.exit(1 if BLOCKED else 0)


if __name__ == "__main__":
    main()
