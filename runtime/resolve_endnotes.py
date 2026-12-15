#!/usr/bin/env python3
"""Automatically resolve endnotes page boundaries for books with book_end_notes."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz


NOTES_RE = re.compile(r'(?i)(?:^|\b)(?:notes?|anmerkungen|endnotes?|annotations?|注释)(?:\b|$)')
_NOTES_TO_PAGES_RE = re.compile(r'(?i)\bnotes\s+t[oa0]\s+pages?\s+(\d{1,4})\s*[-–—]\s*(\d{1,4})\b')
_NOTES_TO_PAGE_SPACED_RE = re.compile(r'(?i)\bnotes\s+t[oa0]\s+pages?\s+(\d{1,4})(?:\s*[-–—]\s*(\d{1,4})|\s+(\d{1,4}))?\b')
_NON_BODY_TITLE_RE = re.compile(
    r'(?i)\b(?:front\s*matter|title\s*page|half\s*title|copyright(?:\s*page)?|dedication|epigraph|'
    r'contents|table\s+of\s+contents|acknowledg(?:e?ments?)|list\s+of\s+abbreviations|abbreviations|'
    r'bibliography|references|works\s+cited|index|back\s*matter|about\s+the\s+author)\b|'
    r'(?:版权|扉页|目录|致谢|缩略语|参考文献|索引|后记|作者简介)'
)

_WORD_NUMS = {
    'one': '1', 'first': '1', 'two': '2', 'second': '2', 'three': '3', 'third': '3',
    'four': '4', 'fourth': '4', 'five': '5', 'fifth': '5', 'six': '6', 'sixth': '6',
    'seven': '7', 'seventh': '7', 'eight': '8', 'eighth': '8', 'nine': '9', 'ninth': '9',
    'ten': '10', 'tenth': '10', 'eleven': '11', 'eleventh': '11', 'twelve': '12', 'twelfth': '12',
    'thirteen': '13', 'thirteenth': '13', 'fourteen': '14', 'fourteenth': '14',
    'fifteen': '15', 'fifteenth': '15', 'sixteen': '16', 'sixteenth': '16',
    'seventeen': '17', 'seventeenth': '17', 'eighteen': '18', 'eighteenth': '18',
    'nineteen': '19', 'nineteenth': '19', 'twenty': '20', 'twentieth': '20',
}
_ROMAN_NUMS = {
    'i': '1', 'ii': '2', 'iii': '3', 'iv': '4', 'v': '5', 'vi': '6', 'vii': '7',
    'viii': '8', 'ix': '9', 'x': '10', 'xi': '11', 'xii': '12', 'xiii': '13',
    'xiv': '14', 'xv': '15', 'xvi': '16', 'xvii': '17', 'xviii': '18', 'xix': '19', 'xx': '20',
}
_STOPWORDS = {
    'the', 'and', 'for', 'with', 'from', 'into', 'towards', 'toward', 'about',
    'upon', 'over', 'under', 'between', 'through', 'chapter', 'part', 'section',
    'der', 'die', 'das', 'und', 'des', 'dem', 'den', 'von', 'zur', 'zum',
    'les', 'des', 'dans', 'pour', 'sur', 'avec', 'une',
}
_STRUCTURAL_HEAD_RE = re.compile(
    r'^(?:'
    r'(?:[A-Z][A-Za-z\-]+\s+){0,2}(?:introduction|preface|prologue|foreword|epilogue|conclusion|afterword|postscript|einleitung|vorwort|nachwort)(?:\s*[:\-–—].*)?|'
    r'(?:chapter|chapitre|kapitel|part|partie|teil|book|livre|section|appendix|appendices|appendixes|anhang|anhänge|annexe|annexes)(?:\s+(?:[0-9]{1,2}|[ivxlcdm]{1,6}|[a-z]|'
    + '|'.join(_WORD_NUMS.keys())
    + r'))?(?:\b[\s:\-–—.].*)?|'
    r'(?:[0-9]{1,2}|[ivxlcdm]{1,6})\s*:\s+[A-Z\u4e00-\u9fff].*|'
    r'[IVXLCDM]{1,6}\s*[.\-–—]\s+[A-Z\u4e00-\u9fff].*|'
    r'第\s*[一二三四五六七八九十百零0-9]+\s*[章节篇部卷编].*'
    r')$',
    re.IGNORECASE,
)


def clean_text(text):
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', str(text or '').lower())


def _extract_structural_tag(text, allow_dot_number=False):
    s = re.sub(r'\s+', ' ', str(text or '').strip())
    m = re.match(
        r'^(?:([A-Za-z\-]+\s+){0,2}?)(Introduction|Preface|Prologue|Foreword|Epilogue|Conclusion|Afterword|Postscript|Einleitung|Vorwort|Nachwort)(?:\b([\s:\-–—].*)|\s*$)',
        s, re.IGNORECASE,
    )
    if m and not re.search(r'["\'“”‘’()]', s.split(':')[0]):
        prefix_txt = s[:m.start(2)].strip()
        kw = m.group(2)
        tail = (m.group(3) or '').strip()
        prefix_ok = not prefix_txt or all(w[0].isupper() for w in prefix_txt.split() if w)
        kw_ok = bool(kw and kw[0].isupper())
        tail_ok = (
            not tail
            or tail[0] in ':-–—'
            or (len(tail.split()) <= 4 and not re.search(r'\b(?:because|that|which|is|are|was|were|has|have|can|will|would|could|should|order)\b', tail, re.IGNORECASE))
        )
        if prefix_ok and kw_ok and tail_ok:
            return ('front_back', kw.lower())
    m = re.match(
        r'^(appendices|appendixes|anhänge|annexes)\b',
        s, re.IGNORECASE,
    )
    if m:
        return ('appendix_group', '*')
    m = re.match(
        r'^(appendix|anhang|annexe)(?:\s+([a-z0-9]+))?\b',
        s, re.IGNORECASE,
    )
    if m:
        tok = (m.group(2) or '*').lower()
        return ('appendix', tok)
    m = re.match(
        r'^PARTE(?:\s*:|\s+(?=[A-Z\u4e00-\u9fff]))',
        s,
    )
    if m:
        return ('part', '1')
    m = re.match(
        r'^(chapter|chapitre|kapitel|part|partie|teil|book|livre|section)\s+([a-z0-9]+)\b',
        s, re.IGNORECASE,
    )
    if m:
        kind = m.group(1).lower()
        if kind in {'chapitre', 'kapitel'}:
            kind = 'chapter'
        elif kind in {'partie', 'teil'}:
            kind = 'part'
        elif kind == 'livre':
            kind = 'book'
        tok = m.group(2).lower()
        num = tok if tok.isdigit() else (_WORD_NUMS.get(tok) or _ROMAN_NUMS.get(tok))
        if num:
            return (kind, str(int(num)) if num.isdigit() else num)
    # Note definitions in PDF text layers look like "1. Author..." or OCR'd "I. Author...",
    # so dot-delimited bare numbers/numerals are only trusted on known chapter titles, not raw note lines.
    sep_pat = r'(?:[\s:.\-–—]+)' if allow_dot_number else r':+'
    m = re.match(rf'^([0-9]{{1,2}})\s*{sep_pat}\s*[A-Za-z\u4e00-\u9fff]', s)
    if m:
        return ('chapter', str(int(m.group(1))))
    m = re.match(r'^([ivxlcdm]{1,6})\b', s, re.IGNORECASE)
    roman_sep = r'[\s.:—\-]+' if allow_dot_number else r'\s*[:—–\-]+\s*'
    if m and (re.fullmatch(r'[ivxlcdm]{1,6}', s, re.IGNORECASE) or re.match(rf'^[IVXLCDM]{{1,6}}{roman_sep}[A-Z\u4e00-\u9fff]', s)):
        num = _ROMAN_NUMS.get(m.group(1).lower())
        if num:
            return ('chapter', num)
    return None


def _tokens(text):
    words = re.findall(r'[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}', str(text or '').lower())
    normed = set()
    for w in words:
        if w in _STOPWORDS or w in _WORD_NUMS:
            continue
        if w in {'appendixes', 'appendices'}:
            w = 'appendix'
        normed.add(w)
    return normed


def _is_running_head_line(raw, running_heads):
    s = raw.strip()
    if not s:
        return True
    if s.upper() in {'NOTES', 'ENDNOTES', 'ANMERKUNGEN'} or clean_text(s) in running_heads:
        return True
    if re.match(r'^\s*\d+\s*$', s):
        return True
    if re.search(r'(?i)notes to pages|\b\d+\s+[YZ]\s+|\b[YZ]\s+\d+', s):
        return True
    return False


def _is_noise_line(raw, running_heads, body_titles=()):
    s = raw.strip()
    if not s or len(s) > 100:
        return True
    if _is_running_head_line(s, running_heads):
        return True
    is_struct = bool(_STRUCTURAL_HEAD_RE.match(s))
    matches_body_title = any(_match_score(s, bt) >= 85 for bt in body_titles)
    # Numbered note definitions ("1. ...", "24. Ibid.") unless matching an explicit chapter title like "7. The Dilthey Draft..."
    if re.match(r'^\s*\d+\s*[.,)\]]', s):
        return not matches_body_title
    # Citations ("pp. 12-15") are always noise
    if re.search(r'\bpp?\.\s*\d', s):
        return True
    if is_struct or matches_body_title:
        return False
    # Prose fragments ending in clause punctuation or carrying bare years
    if re.search(r'[,;?!)\]"\']\s*$', s) or re.search(r'\b\d{4}\b', s):
        return True
    if s.endswith('.'):
        return True
    return False


def _match_score(h_raw, bc_title):
    h_tag = _extract_structural_tag(h_raw, allow_dot_number=False)
    bc_tag = _extract_structural_tag(bc_title, allow_dot_number=True)
    if h_tag and bc_tag:
        if h_tag == bc_tag:
            return 100
        if h_tag[0] == 'appendix' and bc_tag[0] == 'appendix_group':
            return 95
        if h_tag[0] == bc_tag[0] and h_tag[1] != bc_tag[1]:
            return 0
        if {h_tag[0], bc_tag[0]} <= {'part', 'chapter', 'front_back', 'appendix', 'appendix_group'}:
            return 0
    h_c = clean_text(h_raw)
    bc_c = clean_text(bc_title)
    if not h_c or not bc_c:
        return 0
    if h_c == bc_c:
        return 95
    if len(h_c) >= 6 and len(bc_c) >= 6 and (h_c in bc_c or bc_c in h_c):
        # Guard against e.g. "introduction" matching a prose line containing "Introduction"
        if h_tag and not bc_tag and h_tag[0] == 'front_back' and not bc_c.startswith(h_c):
            return 0
        if bc_tag and not h_tag and bc_tag[0] == 'front_back' and not h_c.startswith(bc_c):
            return 0
        return 80 + min(min(len(h_c), len(bc_c)), 14)
    h_toks = _tokens(h_raw)
    bc_toks = _tokens(bc_title)
    if h_toks and bc_toks:
        common = h_toks & bc_toks
        if len(common) >= 2 or (len(common) == 1 and len(h_toks) == 1 and next(iter(common)) not in {'self', 'time', 'being', 'work', 'life'}):
            return 50 + 10 * len(common)
    return 0


def _is_non_body_role(ch, toc=None):
    role = ch.get('role_hint')
    if role in {'front_matter', 'back_matter', 'notes', 'endnotes'}:
        return True
    if isinstance(toc, list):
        sp = ch.get('start_page')
        title_c = clean_text(ch.get('title', ''))
        for entry in toc:
            if not isinstance(entry, dict):
                continue
            if entry.get('target_pdf_page') == sp or (title_c and clean_text(entry.get('title', '')) == title_c):
                if entry.get('role_hint') in {'front_matter', 'back_matter', 'notes', 'endnotes'}:
                    return True
    if re.match(r'^\s*(?:\d{1,2}|[IVXLCDM]{1,6})(?:[\s:.\-–—]+)\S', str(ch.get('title', '')).strip()):
        return False
    if _NON_BODY_TITLE_RE.search(str(ch.get('title', ''))):
        return True
    return False


def _extract_notes_to_pages(page_lines, ns, ne, header_rows=None):
    raw_ranges = {}
    for pno in range(ns, ne + 1):
        candidates_p = header_rows.get(pno) if header_rows is not None else [
            (y0, raw, h) for y0, _sz, raw, h in page_lines.get(pno, [])
        ]
        for idx, (y0, raw, h) in enumerate(candidates_p):
            if idx >= 4 and y0 >= h * 0.16:
                continue
            m = _NOTES_TO_PAGES_RE.search(raw) or _NOTES_TO_PAGE_SPACED_RE.search(raw)
            if m:
                a_s = re.sub(r'\s+', '', m.group(1))
                b_raw = m.group(2) or (m.group(3) if m.lastindex and m.lastindex >= 3 else None) or m.group(1)
                b_s = re.sub(r'\s+', '', b_raw)
                if not (a_s.isdigit() and b_s.isdigit()):
                    continue
                a, b = int(a_s), int(b_s)
                if 1 <= a <= b <= 9999:
                    raw_ranges[pno] = (a, b)
                    break
    if not raw_ranges:
        return {}
    # Drop isolated non-monotonic OCR outliers (e.g. a split/garbled number)
    ordered = sorted(raw_ranges)
    for pno in ordered:
        prev_vals = [raw_ranges[p][0] for p in ordered if p < pno][-2:]
        next_vals = [raw_ranges[p][1] for p in ordered if p > pno][:2]
        a, b = raw_ranges[pno]
        if prev_vals and next_vals and (b < min(prev_vals) or a > max(next_vals)):
            del raw_ranges[pno]
    for pno in range(ns + 1, ne):
        if pno not in raw_ranges and (pno - 1) in raw_ranges and (pno + 1) in raw_ranges:
            prev_b = raw_ranges[pno - 1][1]
            next_a = raw_ranges[pno + 1][0]
            if prev_b <= next_a:
                raw_ranges[pno] = (prev_b, next_a)
    if ns not in raw_ranges and (ns + 1) in raw_ranges:
        next_a = raw_ranges[ns + 1][0]
        raw_ranges[ns] = (1, next_a) if next_a >= 1 else (next_a, next_a)
    return raw_ranges


def _infer_printed_offset(doc, body_chs, toc=None):
    if isinstance(toc, list):
        toc_offsets = Counter()
        for entry in toc:
            if not isinstance(entry, dict):
                continue
            if entry.get('role_hint') in {'front_matter', 'notes', 'endnotes', 'back_matter'}:
                continue
            tp = entry.get('target_pdf_page')
            ps = entry.get('printed_start')
            if isinstance(tp, int) and isinstance(ps, int) and tp >= ps:
                toc_offsets[tp - ps] += 1
        if toc_offsets:
            return toc_offsets.most_common(1)[0][0]

    votes = Counter()
    sample_pages = []
    for c in body_chs:
        if c.get('role_hint') == 'front_matter':
            continue
        sp, ep = c.get('start_page'), c.get('end_page')
        if not (isinstance(sp, int) and isinstance(ep, int) and 1 <= sp <= ep <= len(doc)):
            continue
        if sp == 1 and ep < 15:
            continue
        step = max(1, (ep - sp + 1) // 4)
        sample_pages.extend(range(sp, ep + 1, step))
    for pno in sample_pages[:50]:
        page = doc[pno - 1]
        h = page.rect.height or 1.0
        for b in page.get_text('dict').get('blocks', []):
            for l in b.get('lines', []):
                y0 = float(l['bbox'][1])
                if y0 < h * 0.12 or y0 > h * 0.88:
                    txt = ''.join(s.get('text', '') for s in l.get('spans', [])).strip()
                    for m in re.finditer(r'\b(\d{1,4})\b', txt):
                        val = int(m.group(1))
                        if 1 <= val <= pno and (pno - val) <= 80:
                            votes[pno - val] += 1
    if not votes:
        return None
    top_off, top_cnt = votes.most_common(1)[0]
    return top_off if top_cnt >= 2 else None


def _resolve_via_notes_to_pages(doc, ns, ne, body_chs, page_lines, running_heads, sec_heads, toc=None, header_rows=None):
    page_ranges = _extract_notes_to_pages(page_lines, ns, ne, header_rows=header_rows)
    if len(page_ranges) < max(2, int((ne - ns + 1) * 0.5)):
        return {}
    offset = _infer_printed_offset(doc, body_chs, toc=toc)
    if offset is None:
        return {}

    sec_breaks = []
    for pno, y0, raw in sec_heads:
        tag = _extract_structural_tag(raw, allow_dot_number=False)
        if tag and tag[0] in {'part', 'front_back', 'appendix'}:
            has_prior = any(
                (h * 0.055) <= ly < (y0 - 4.0) and not _is_running_head_line(lraw, running_heads)
                for ly, _lsz, lraw, h in page_lines.get(pno, [])
            )
            sec_breaks.append((pno, y0, raw, has_prior))

    resolved = {}
    for idx, ch in enumerate(body_chs):
        if _is_non_body_role(ch, toc=toc):
            continue
        sp, ep = ch.get('start_page'), ch.get('end_page')
        if not (isinstance(sp, int) and isinstance(ep, int)):
            continue
        ch_ps, ch_pe = sp - offset, ep - offset
        if ch_pe < 1:
            continue
        if ch.get('role_hint') == 'part' and (ep - sp + 1) <= 2:
            continue
        matched_pages = [
            pno for pno in range(ns, ne + 1)
            if pno in page_ranges and page_ranges[pno][0] <= ch_pe and page_ranges[pno][1] >= max(1, ch_ps)
        ]
        if not matched_pages:
            continue
        p_start, p_end = matched_pages[0], matched_pages[-1]
        # If the page immediately after p_end starts a new section partway down with
        # unnumbered continuation notes above the new heading, include it too.
        nxt_pno = p_end + 1
        if nxt_pno <= ne and any(bp == nxt_pno and has_prior for bp, _y, _r, has_prior in sec_breaks):
            p_end = nxt_pno
        resolved[idx] = [p_start, p_end]
    return resolved


def resolve_endnotes(pdf_path, chapters, toc=None):
    doc = fitz.open(pdf_path)
    notes_ch = next(
        (c for c in chapters if c.get('role_hint') in {'notes', 'endnotes'} or NOTES_RE.search(c.get('title', ''))),
        None,
    )
    if not notes_ch:
        return chapters

    ns = notes_ch.get('start_page')
    ne = notes_ch.get('end_page')
    if not (isinstance(ns, int) and isinstance(ne, int) and 1 <= ns <= ne <= len(doc)):
        return chapters

    sizes = Counter()
    header_Counter = Counter()
    page_lines = {}
    header_rows = {}
    for pno in range(ns, ne + 1):
        page = doc[pno - 1]
        h = page.rect.height or 1.0
        lines_on_page = []
        raw_top = []
        for b in page.get_text('dict').get('blocks', []):
            for l in b.get('lines', []):
                spans = [s for s in l.get('spans', []) if s.get('text', '').strip()]
                if not spans:
                    continue
                raw = re.sub(r'\s+', ' ', ' '.join(s.get('text', '').strip() for s in spans)).strip()
                y0 = float(l['bbox'][1])
                x0 = float(l['bbox'][0])
                sz = max(round(float(s.get('size', 0)), 1) for s in spans)
                for s in spans:
                    t = s.get('text', '').strip()
                    if t:
                        sizes[round(float(s.get('size', 0)), 1)] += len(t)
                if y0 < h * 0.065:
                    cleaned = clean_text(re.sub(r'\b\d+\b', '', raw))
                    if cleaned:
                        header_Counter[cleaned] += 1
                if y0 < h * 0.16:
                    raw_top.append((y0, x0, raw))
                lines_on_page.append((y0, sz, raw, h))
        lines_on_page.sort(key=lambda item: item[0])
        page_lines[pno] = lines_on_page
        raw_top.sort(key=lambda item: (item[0], item[1]))
        merged_top = []
        for y0, x0, txt in raw_top:
            if merged_top and abs(y0 - merged_top[-1][0]) <= 4.5:
                merged_top[-1][1].append((x0, txt))
            else:
                merged_top.append([y0, [(x0, txt)]])
        header_rows[pno] = [
            (y0, re.sub(r'\s+', ' ', ' '.join(t for _, t in sorted(items, key=lambda it: it[0]))).strip(), h)
            for y0, items in merged_top
        ]

    note_sz = sizes.most_common(1)[0][0] if sizes else 9.0
    running_heads = {k for k, cnt in header_Counter.items() if cnt >= 2 and k}
    body_chs = [c for c in chapters if c is not notes_ch and c.get('start_page', 0) < ns]
    body_titles = [c.get('title', '') for c in body_chs if c.get('title')]

    # Extract candidate section headings across notes pages
    sec_heads = []
    for pno in range(ns, ne + 1):
        lines_p = page_lines[pno]
        for y0, sz, raw, h in lines_p:
            if y0 < h * 0.055 or y0 > h * 0.93:
                continue
            if _is_noise_line(raw, running_heads, body_titles):
                continue
            # Reject split inline OCR fragments sharing the same horizontal row with another text box
            if any((ly, lraw) != (y0, raw) and abs(ly - y0) < 4.5 for ly, _lsz, lraw, _lh in lines_p):
                continue
            is_struct = bool(_STRUCTURAL_HEAD_RE.match(raw)) or (_extract_structural_tag(raw, allow_dot_number=False) is not None)
            is_upper_short = raw.isupper() and 4 <= len(clean_text(raw)) <= 55
            matches_body = any(_match_score(raw, bt) >= 85 for bt in body_titles)
            if is_struct or is_upper_short or matches_body or sz >= note_sz + 1.2:
                sec_heads.append((pno, y0, raw))

    mapped = []
    min_bc_idx = 0
    for pno, y0, h_text in sec_heads:
        # Sub-headings for grouped Appendixes (e.g. APPENDIX B -> APPENDIX C) stay inside the Appendixes chapter
        if mapped:
            prev_tag = _extract_structural_tag(mapped[-1][2].get('title', ''), allow_dot_number=True)
            cur_tag = _extract_structural_tag(h_text, allow_dot_number=False)
            if prev_tag and prev_tag[0] == 'appendix_group' and cur_tag and cur_tag[0] == 'appendix':
                continue
        best_idx, best_score = None, 0
        for idx in range(min_bc_idx, len(body_chs)):
            score = _match_score(h_text, body_chs[idx].get('title', ''))
            # Fuzzy token matches cannot leapfrog structural chapters; only exact
            # structural-tag or full-title matches (>=95) may skip zero-note chapters.
            if score < 95 and idx > min_bc_idx:
                continue
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx is not None and best_score >= 60:
            bc = body_chs[best_idx]
            if not mapped or mapped[-1][2] is not bc:
                mapped.append((pno, y0, bc))
                min_bc_idx = best_idx + 1

    has_reliable_text = sum(1 for p in range(ns, ne + 1) if page_lines.get(p)) >= max(1, int((ne - ns + 1) * 0.8))

    mapped_chs = {m[2].get('id') or id(m[2]) for m in mapped}
    has_unmapped_substantive = any(
        (c.get('id') or id(c)) not in mapped_chs
        and not _is_non_body_role(c, toc=toc)
        and c.get('role_hint') != 'part'
        and not (c.get('start_page') == 1 and c.get('end_page', 0) < 15)
        for c in body_chs
    )
    if has_unmapped_substantive:
        ntp_resolved = _resolve_via_notes_to_pages(
            doc, ns, ne, body_chs, page_lines, running_heads, sec_heads, toc=toc, header_rows=header_rows
        )
        if len(ntp_resolved) > len(mapped):
            for idx, span in ntp_resolved.items():
                body_chs[idx]['note_pages'] = span
            notes_ch['role_hint'] = 'notes'
            return chapters

    for idx, (pno, _y0, ch) in enumerate(mapped):
        if idx + 1 < len(mapped):
            next_pno, next_y0, _next_ch = mapped[idx + 1]
            if next_pno == pno:
                end_pno = pno
            else:
                # Check if any note body line exists above next_y0 (and below running head) on next_pno
                has_prior_notes = any(
                    (h * 0.055) <= ly < (next_y0 - 4.0)
                    and not _is_running_head_line(lraw, running_heads)
                    for ly, _lsz, lraw, h in page_lines.get(next_pno, [])
                )
                end_pno = next_pno if has_prior_notes else max(pno, next_pno - 1)
        else:
            end_pno = ne
        if has_reliable_text:
            while end_pno > pno and not page_lines.get(end_pno):
                end_pno -= 1
        ch['note_pages'] = [pno, end_pno]

    notes_ch['role_hint'] = 'notes'
    return chapters


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pdf')
    ap.add_argument('chapters')
    ap.add_argument('--toc', default=None)
    args = ap.parse_args()

    if Path(args.chapters).exists():
        chapters = json.loads(Path(args.chapters).read_text(encoding='utf-8'))
    else:
        chapters = json.loads(args.chapters)

    toc = None
    if args.toc and Path(args.toc).exists():
        toc = json.loads(Path(args.toc).read_text(encoding='utf-8'))
    elif Path(args.chapters).exists():
        adj_toc = Path(args.chapters).with_name('toc.json')
        if adj_toc.exists():
            try:
                toc = json.loads(adj_toc.read_text(encoding='utf-8'))
            except Exception:
                toc = None

    updated = resolve_endnotes(args.pdf, chapters, toc=toc)
    print(json.dumps(updated, ensure_ascii=False))


if __name__ == '__main__':
    main()
