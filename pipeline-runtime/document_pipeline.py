#!/usr/bin/env python3
"""Shared document structure inspection and scope normalization. No model calls."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import fitz

ROOT = Path(__file__).resolve().parent

def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''): h.update(b)
    return h.hexdigest()

def inspect(source):
    spec = importlib.util.spec_from_file_location('census', ROOT / 'census_borndigital.py')
    census = importlib.util.module_from_spec(spec); spec.loader.exec_module(census)
    result = census.classify(str(source))
    with fitz.open(source) as doc:
        result.update(fingerprint=digest(source), outlines=[{'level': a, 'title': b, 'page': c} for a,b,c in doc.get_toc()],
                      pageSizes=[{'page': i+1, 'width': round(p.rect.width,2), 'height': round(p.rect.height,2)} for i,p in enumerate(doc)],
                      metadata={k: doc.metadata.get(k,'') for k in ('title','author','subject')})
    return result

def validate_profile(profile, total):
    if not isinstance(profile, dict) or profile.get('document_type') not in ('book','paper','chapter','collection'): raise ValueError('文档类型无效')
    if not re.fullmatch(r'[a-z]{2,3}', str(profile.get('language',''))): raise ValueError('必须明确原文语言代码')
    if profile.get('book_type') not in ('footnote_only','endnote_only','mixed','no_notes'): raise ValueError('必须确认脚注或尾注体例')
    if profile.get('book_type') == 'no_notes' and profile.get('note_numbering') in (None, '', 'none'):
        profile['note_numbering'] = 'per_chapter'
    if profile.get('note_numbering') not in ('per_page','per_chapter','continuous'): raise ValueError('注释编号方式无效')
    if profile.get('note_location') not in ('per_page_bottom','chapter_end_notes','book_end_notes','none','mixed'): raise ValueError('注释位置无效')
    if profile.get('layout') not in ('single','spread','columns'): raise ValueError('页面布局无效')
    start, end = profile.get('start_page',1), profile.get('end_page',total)
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= total: raise ValueError('正文范围必须位于有效 PDF 页内')
    if profile.get('transcription_method','auto') not in ('auto','vision'): raise ValueError('转写方式无效')
    regions = profile.get('regions',[])
    if not isinstance(regions,list): raise ValueError('区域映射必须为数组')
    if profile['layout'] != 'single' and not regions: raise ValueError('双页或多栏必须明确逐页区域与阅读顺序')
    seen=set(); last=0
    for region in regions:
        if not isinstance(region, dict): raise ValueError('逐页区域条目必须为对象，格式示例：{"page": 1, "rect": [0, 0, 0.5, 1]}')
        page=region.get('page'); box=region.get('rect')
        if type(page) is not int or not start <= page <= end or page < last: raise ValueError('区域页码或顺序无效')
        last=page
        if not isinstance(box,list) or len(box)!=4 or any(type(v) not in (int,float) for v in box) or not 0<=box[0]<box[2]<=1 or not 0<=box[1]<box[3]<=1: raise ValueError('区域使用0至1归一化坐标，且不能为空')
        key=(page,tuple(box))
        if key in seen: raise ValueError('区域重复')
        seen.add(key)
        for prev in regions[:regions.index(region)]:
            if prev['page']==page:
                a=prev['rect']; overlap=max(0,min(a[2],box[2])-max(a[0],box[0]))*max(0,min(a[3],box[3])-max(a[1],box[1]))
                if overlap>1e-8: raise ValueError('同页目标区域不能重叠')
    if profile.get('confirmed') is not True: raise ValueError('文档范围与体例尚未确认')
    if profile.get('note_start_page') is not None or profile.get('note_end_page') is not None:
        nsp, nep = profile.get('note_start_page'), profile.get('note_end_page')
        if type(nsp) is not int or type(nep) is not int or not 1 <= nsp <= nep <= total:
            raise ValueError('尾注起止页必须是有效 PDF 页码且起 <= 止')
    return regions or [{'page':p,'rect':[0,0,1,1]} for p in range(start,end+1)]

def normalize(source, profile, out):
    info=inspect(source)
    if profile.get('source_fingerprint')!=info['fingerprint']: raise ValueError('源文件变化，请重新检查和确认结构')
    regions=validate_profile(profile,info['pages'])
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    target=out/'source.pdf'
    if target.exists(): raise ValueError('已有范围底本，禁止覆盖；请建立新任务')
    dest=fitz.open(); mapping=[]
    with fitz.open(source) as doc:
        for idx,r in enumerate(regions):
            p=doc[r['page']-1]; rect=p.rect
            clip=fitz.Rect(rect.x0+r['rect'][0]*rect.width,rect.y0+r['rect'][1]*rect.height,rect.x0+r['rect'][2]*rect.width,rect.y0+r['rect'][3]*rect.height)
            # Preserve fonts and images; resetting page coordinates also prevents off-crop text extraction.
            q=dest.new_page(width=clip.width,height=clip.height)
            if p.get_contents(): q.show_pdf_page(q.rect,doc,r['page']-1,clip=clip)
            mapping.append({'logical_page':idx+1,'source_page':r['page'],'rect':r['rect'],'printed_page':r.get('printed_page')})
        if all(r['rect']==[0,0,1,1] for r in regions):
            outlines=[]; lookup={r['page']:i+1 for i,r in enumerate(regions)}
            for lvl,title,p in doc.get_toc():
                if p in lookup: outlines.append([lvl,title,lookup[p]])
            # Retain valid relative hierarchy after removing excluded front/back matter.
            previous=0
            for row in outlines: row[0]=min(row[0],previous+1); previous=row[0]
            if outlines: dest.set_toc(outlines)
    temporary=out/'source.tmp.pdf'; dest.save(temporary); dest.close(); os.replace(temporary,target)
    effective={**profile,'start_page':1,'end_page':len(mapping),'regions':[], 'layout':'single','original_layout':profile['layout'],
               'source_page_map':mapping,'original_path':str(Path(source).resolve()),'original_total_pages':info['pages'],'original_start_page':profile.get('start_page',1),'original_end_page':profile.get('end_page',info['pages']),'original_fingerprint':info['fingerprint'],'source_fingerprint':digest(target),'total_pages':len(mapping)}
    (out/'document_profile.json').write_text(json.dumps(effective,ensure_ascii=False,indent=2)+'\n')
    return {'pages':len(mapping),'profile':effective,'verdict':info['verdict']}

def validate_normalized_scope(directory):
    directory=Path(directory); file=directory/'document_profile.json'
    if not file.exists(): return []
    try:
        profile=json.loads(file.read_text()); target=directory/'source.pdf'
        if digest(target)!=profile['source_fingerprint']: raise ValueError('规范化底本指纹变化')
        if digest(profile['original_path'])!=profile['original_fingerprint']: raise ValueError('原始输入指纹变化')
        with fitz.open(target) as doc: total=len(doc)
        mapping=profile['source_page_map']
        if [r.get('logical_page') for r in mapping]!=list(range(1,total+1)): raise ValueError('逻辑页映射不完整或重复')
        original={**profile,'layout':profile['original_layout'],'start_page':profile['original_start_page'],'end_page':profile['original_end_page'],'regions':[{'page':r['source_page'],'rect':r['rect']} for r in mapping]}
        validate_profile(original,profile['original_total_pages'])
        return []
    except (ValueError,KeyError,TypeError,OSError) as e: return ['BLOCKED: 文档范围映射校验失败: '+str(e)]

def _parse_roman_page(tok):
    s = re.sub(r'[^ivxlc]', '', str(tok or '').lower())
    if not s or not re.fullmatch(r'[ivxlc]{1,8}', s):
        return None
    vals = {'i': 1, 'v': 5, 'x': 10, 'l': 50, 'c': 100}
    total = 0
    for i, ch in enumerate(s):
        cur = vals[ch]
        nxt = vals[s[i + 1]] if i + 1 < len(s) else 0
        total += -cur if cur < nxt else cur
    return total if 1 <= total <= 100 else None


def _toc_page_rows(page):
    """Group PyMuPDF text lines into horizontal reading rows ordered by y0, then x0."""
    raw_lines = []
    for b in page.get_text('dict').get('blocks', []):
        for l in b.get('lines', []):
            txt = ''.join(s.get('text', '') for s in l.get('spans', [])).strip()
            if txt:
                raw_lines.append((float(l['bbox'][1]), float(l['bbox'][0]), txt))
    raw_lines.sort(key=lambda item: (item[0], item[1]))
    rows = []
    for y0, x0, txt in raw_lines:
        if rows and abs(y0 - rows[-1][0]) <= 5.0:
            rows[-1][1].append((x0, txt))
        else:
            rows.append([y0, [(x0, txt)]])
    out = []
    for y0, items in rows:
        items.sort(key=lambda it: it[0])
        out.append((y0, items, re.sub(r'\s+', ' ', ' '.join(t for _, t in items)).strip()))
    return out


def _extract_candidates_from_printed_toc(doc, total, front_re, back_re, abbrev_re, notes_re, part_re, part_container_re):
    """Fallback for books without usable PDF outlines: parse a printed Contents page."""
    heading_re = re.compile(
        r'^(?:contents|table\s+of\s+contents|sommaire|table\s+des\s+mati[èe]res|inhaltsverzeichnis|inhalt|目錄|目录)\s*:?\s*$',
        re.IGNORECASE,
    )
    scan_limit = min(30, total)
    toc_start = None
    for p_idx in range(scan_limit):
        rows = _toc_page_rows(doc[p_idx])
        h = doc[p_idx].rect.height or 1.0
        for row_idx, (y0, _items, txt) in enumerate(rows[:6]):
            if y0 < h * 0.45 and heading_re.match(txt):
                toc_start = (p_idx, row_idx)
                break
        if toc_start is not None:
            break
    if toc_start is None:
        return []

    def _split_entry_row(items, combined):
        # Trailing standalone token at the right side (or after dot leaders) is the printed page number.
        cleaned_items = [(x0, re.sub(r'[\.\u2024\u2026·•_]{2,}', ' ', t).strip()) for x0, t in items]
        cleaned_items = [(x0, t) for x0, t in cleaned_items if t]
        if not cleaned_items:
            return None
        last_txt = cleaned_items[-1][1]
        m_last = re.match(r'^(.+?)\s+(\d{1,4}|[ivxlcIVXLC]{1,8})$', last_txt)
        if len(cleaned_items) >= 2 and (re.fullmatch(r'\d{1,4}', last_txt) or _parse_roman_page(last_txt) is not None):
            title = re.sub(r'\s+', ' ', ' '.join(t for _, t in cleaned_items[:-1])).strip()
            tok = last_txt
        elif m_last:
            prefix = ' '.join(t for _, t in cleaned_items[:-1])
            title = re.sub(r'\s+', ' ', f'{prefix} {m_last.group(1)}').strip()
            tok = m_last.group(2)
        else:
            return None
        title = re.sub(r'[\.\u2024\u2026·•_]+$', '', title).strip()
        if not title or re.fullmatch(r'[\divxlcIVXLC.]+', title):
            return None
        if re.fullmatch(r'\d{1,4}', tok):
            num = int(tok)
            if 1 <= num <= total + 30:
                return (title, num, False, tok)
            return None
        rnum = _parse_roman_page(tok)
        if rnum is not None and not re.fullmatch(r'[ivx]{1,4}', title.lower()):
            return (title, rnum, True, tok)
        return None

    raw_entries = []
    start_p, start_row = toc_start
    toc_last_p = start_p
    for p_idx in range(start_p, min(total, start_p + 4)):
        rows = _toc_page_rows(doc[p_idx])
        begin = start_row + 1 if p_idx == start_p else 0
        page_entries = []
        pending_title = ''
        for row_idx in range(begin, len(rows)):
            _y0, items, combined = rows[row_idx]
            if p_idx > start_p and row_idx == 0 and (re.fullmatch(r'\d{1,4}|[ivxlcIVXLC]{1,8}', combined) or 'contents' in combined.lower()):
                continue
            parsed = _split_entry_row(items, combined)
            if parsed:
                title, num, is_roman, tok = parsed
                if pending_title and len(pending_title) < 60:
                    title = f'{pending_title} {title}'.strip()
                pending_title = ''
                page_entries.append((title, num, is_roman, tok))
            elif p_idx > start_p and len(page_entries) == 0 and len(combined) > 75:
                # Prose page -> end of multi-page Contents
                break
            elif re.fullmatch(r'\d{1,4}', combined) and pending_title:
                num = int(combined)
                if 1 <= num <= total + 30:
                    page_entries.append((pending_title, num, False, combined))
                pending_title = ''
            elif len(combined) <= 80 and not combined.endswith('.'):
                pending_title = f'{pending_title} {combined}'.strip() if pending_title else combined
            else:
                pending_title = ''
        if not page_entries:
            break
        if p_idx > start_p and len(page_entries) < 2:
            break
        raw_entries.extend(page_entries)
        toc_last_p = p_idx

    arabic_entries = [e for e in raw_entries if not e[2]]
    if len(raw_entries) < 3 or len(arabic_entries) < 2:
        return []

    # Infer arabic printed-to-PDF offset from header/footer page numbers and title verification.
    from collections import Counter
    votes = Counter()
    body_sample_start = toc_last_p + 2
    step = max(1, (total - body_sample_start) // 35)
    for pno in range(body_sample_start, total + 1, step):
        page = doc[pno - 1]
        h = page.rect.height or 1.0
        for y0, _items, txt in _toc_page_rows(page):
            if y0 < h * 0.12 or y0 > h * 0.88:
                for m in re.finditer(r'\b(\d{1,4})\b', txt):
                    val = int(m.group(1))
                    if 1 <= val <= pno and (pno - val) <= 80:
                        votes[pno - val] += 1

    def _title_match_on_page(title, pno):
        if not (1 <= pno <= total):
            return False
        head_txt = ' '.join(t for _y, _it, t in _toc_page_rows(doc[pno - 1])[:8])
        h_clean = re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', head_txt.lower())
        t_clean = re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', re.sub(r'^(?:\d+|[IVXLCDM]+)\s+', '', title).lower())
        if len(t_clean) >= 6 and t_clean[:12] in h_clean:
            return True
        words = [
            w for w in re.findall(r'[a-z]{4,}|[\u4e00-\u9fff]{2,}', title.lower())
            if w not in {'with', 'from', 'into', 'that', 'this', 'and', 'the', 'for', 'list', 'table', 'part', 'book'}
        ]
        if any(len(w) >= 8 and w in h_clean for w in words):
            return True
        return bool(words) and sum(1 for w in words if w in h_clean) >= min(2, len(words))

    cand_offsets = [off for off, _ in votes.most_common(5)]
    if not cand_offsets:
        # Fallback: locate first arabic entry by title scan
        first_title, first_num, _, _ = arabic_entries[0]
        for pno in range(toc_last_p + 2, min(total, toc_last_p + 45) + 1):
            if _title_match_on_page(first_title, pno):
                cand_offsets.append(pno - first_num)
    best_offset = None
    best_score = (-1, -1)
    for off in cand_offsets:
        hits = sum(1 for title, pnum, _, _ in arabic_entries if 1 <= pnum + off <= total and _title_match_on_page(title, pnum + off))
        score = (hits, votes.get(off, 0))
        if score > best_score:
            best_score = score
            best_offset = off
    if best_offset is None or (best_score[0] == 0 and best_score[1] < 2):
        return []

    first_arabic_pdf = max(toc_last_p + 2, arabic_entries[0][1] + best_offset)
    roman_votes = Counter()
    for pno in range(toc_last_p + 2, min(total, first_arabic_pdf)):
        page = doc[pno - 1]
        h = page.rect.height or 1.0
        for y0, items, txt in _toc_page_rows(page):
            if y0 < h * 0.12 or y0 > h * 0.88:
                for _x0, part_txt in items:
                    rval = _parse_roman_page(part_txt.strip())
                    if rval is not None and -5 <= (pno - rval) <= 25:
                        roman_votes[pno - rval] += 1
    roman_offset = roman_votes.most_common(1)[0][0] if roman_votes else None

    resolved_rows = []
    for idx, (title, pnum, is_roman, _tok) in enumerate(raw_entries):
        if is_roman:
            # Match roman front matter between Contents and first arabic chapter
            pdf_page = None
            if roman_offset is not None and (toc_last_p + 1) <= pnum + roman_offset < first_arabic_pdf:
                pdf_page = pnum + roman_offset
            else:
                for pno in range(toc_last_p + 2, min(total, first_arabic_pdf)):
                    if _title_match_on_page(title, pno):
                        pdf_page = pno
                        break
            if pdf_page is None:
                continue
        else:
            pdf_page = pnum + best_offset
            if not (1 <= pdf_page <= total):
                continue
            if not _title_match_on_page(title, pdf_page):
                for alt in (pdf_page - 1, pdf_page + 1):
                    if 1 <= alt <= total and _title_match_on_page(title, alt):
                        pdf_page = alt
                        break
        if not resolved_rows or pdf_page > resolved_rows[-1][1]:
            resolved_rows.append((title, pdf_page, pnum if not is_roman else pdf_page))

    if len(resolved_rows) < 2:
        return []
    if resolved_rows[0][1] > 1:
        resolved_rows.insert(0, ('Front Matter', 1, 1))

    candidates = []
    for i, (title, start, printed_start) in enumerate(resolved_rows):
        end = resolved_rows[i + 1][1] - 1 if i + 1 < len(resolved_rows) else total
        norm_title = re.sub(r'[_-]+', ' ', title)
        seen_body = any(c['role_hint'] in ('chapter', 'part') for c in candidates)
        is_numbered = bool(re.match(r'^(?:\d{1,2}|[IVXLCDM]{1,6})\s+\S', norm_title))
        role = 'chapter'
        if not seen_body and not is_numbered and (
            front_re.search(norm_title)
            or (i == 0 and start == 1 and end < 20 and 'front' in norm_title.lower())
        ):
            role = 'front_matter'
        elif abbrev_re.search(norm_title):
            role = 'back_matter' if seen_body else 'front_matter'
        elif notes_re.search(norm_title):
            role = 'notes'
        elif back_re.search(norm_title) or (seen_body and front_re.search(norm_title)) or (i == len(resolved_rows) - 1 and norm_title.lower() in ('table', 'index')):
            role = 'back_matter'
        elif bool(part_container_re.search(title) and (end - start + 1) <= 2):
            role = 'part'
        is_part = role == 'part' or bool(part_re.search(title) and (end - start + 1) <= 2)
        candidates.append({
            'id': f'{i+1:03d}',
            'title': title,
            'start_page': start,
            'end_page': end,
            'printed_start': printed_start,
            'role_hint': role,
            'part_hint': is_part,
            'source': 'printed_toc',
        })
    return candidates


def extract_structure_candidates(directory):
    directory = Path(directory)
    pdf_path = directory / 'source.pdf'
    prof_path = directory / 'document_profile.json'
    if not pdf_path.exists() or not prof_path.exists():
        raise ValueError('缺少规范化底本 source.pdf 或 document_profile.json')
    profile = json.loads(prof_path.read_text())
    doc = fitz.open(pdf_path)
    total = len(doc)
    toc = doc.get_toc()

    candidates = []
    FRONT_RE = re.compile(
        r'(?i)\b(?:cover|couverture|title\s*page|half\s*title|front\s*matter|copyright(?:\s*page)?|'
        r'colophon|imprint|epigraph|dedication|contents|table\s*des\s*mati[èe]res|inhalt(?:sverzeichnis)?|sommaire|'
        r'acknowledg(?:e?ments?)|remerciements|preface|foreword|vorwort|danksagung)\b|'
        r'(?:版权\w*|扉页|半扉页|封面|献词|题词|目录|致谢)'
    )
    BACK_RE = re.compile(
        r'(?i)\b(?:index|bibliograph\w*|references|works\s*cited|further\s*reading|literatur\w*|'
        r'stichwortverzeichnis|sachregister|personenregister|namenregister|back\s*matter|about\s+the\s+author)\b|'
        r'(?:索引|参考文献|书目|后记|封底)'
    )
    ABBREV_RE = re.compile(r'(?i)\b(?:abbreviations|sigles)\b|缩略语')
    NOTES_RE = re.compile(r'(?i)\b(?:notes?|anmerkungen|endnotes?|annotations?|注释)\b')
    PART_RE = re.compile(r'(?i)^(?:part\b|teil\b|partie\b|[IVXLCDM]+\b|第[一二三四五六七八九十]+[部分篇])')
    PART_CONTAINER_RE = re.compile(
        r'(?i)^(?:part|teil|partie|livre|book|volume|tome|band|abteilung)\b'
        r'|^第\s*[一二三四五六七八九十百零0-9]+\s*[部编卷篇]'
    )
    APPENDIX_CONTAINER_RE = re.compile(r'(?i)^(?:appendices|appendixes|anhänge|annexes)\b')
    SUBSECTION_NUM_RE = re.compile(r'^(?:[0-9]{1,2}|[IVXLCDM]{1,6})\.[0-9]+(?:\.[0-9]+)*\b')
    NUMBERED_CHAPTER_RE = re.compile(
        r'(?i)^(?:chapter|chapitre|kapitel|appendix|anhang|annexe)\b'
        r'|^第\s*[一二三四五六七八九十百零0-9]+\s*章'
        r'|^(?:[0-9]{1,2}|[IVXLCDM]{1,6})\s*(?:\.(?!\s*[0-9])|[:—–\-])\s*\S'
        r'|^[0-9]{1,2}\s+[^\d\s]'
    )

    def _is_numbered_chapter(text):
        return bool(NUMBERED_CHAPTER_RE.search(text)) and not bool(SUBSECTION_NUM_RE.search(text))

    valid_toc = []
    top_indices = []
    if toc:
        valid_toc = [
            (lvl, str(title).strip(), page)
            for lvl, title, page in toc
            if isinstance(lvl, int) and isinstance(page, int) and 1 <= page <= total and str(title).strip()
        ]
        min_lvl = min((t[0] for t in valid_toc), default=1)
        top_indices = [idx for idx, t in enumerate(valid_toc) if t[0] == min_lvl]
        # Ignore coarse numeric-only scan chunk bookmarks (e.g. "001", "002", "003" spanning 80-100p each)
        # so they never produce fake chapters.json entries that break resolve_endnotes / prepare.
        if (
            top_indices
            and len(top_indices) <= 6
            and all(re.fullmatch(r"\d{1,4}", valid_toc[idx][1]) for idx in top_indices)
            and (total / len(top_indices)) >= 40
        ):
            valid_toc = []
            top_indices = []

    if valid_toc:
        expanded = []
        for pos, idx in enumerate(top_indices):
            lvl, title, page = valid_toc[idx]
            norm_title = re.sub(r'[_-]+', ' ', title)
            next_idx = top_indices[pos + 1] if pos + 1 < len(top_indices) else len(valid_toc)
            child_entries = [
                (c_idx, valid_toc[c_idx])
                for c_idx in range(idx + 1, next_idx)
                if valid_toc[c_idx][0] == min_lvl + 1
            ]
            children = [entry for _, entry in child_entries]
            is_container = bool(children) and (
                bool(PART_CONTAINER_RE.search(title))
                or (bool(APPENDIX_CONTAINER_RE.search(title)) and any(_is_numbered_chapter(c[1]) for c in children))
                or (len(children) >= 2 and all(_is_numbered_chapter(c[1]) for c in children)
                    and not FRONT_RE.search(norm_title) and not BACK_RE.search(norm_title)
                    and not ABBREV_RE.search(norm_title) and not NOTES_RE.search(norm_title)
                    and not _is_numbered_chapter(title))
            )
            if is_container:
                expanded.append((title, page, True, []))
                for c_pos, (c_idx, (_clvl, ctitle, cpage)) in enumerate(child_entries):
                    c_next_idx = child_entries[c_pos + 1][0] if c_pos + 1 < len(child_entries) else next_idx
                    grand_subs = [
                        {'page': valid_toc[g_idx][2], 'title': re.sub(r'\s+', ' ', valid_toc[g_idx][1]).strip()}
                        for g_idx in range(c_idx + 1, c_next_idx)
                        if valid_toc[g_idx][0] == min_lvl + 2
                    ]
                    expanded.append((ctitle, cpage, False, grand_subs))
            else:
                subs = [
                    {'page': cpage, 'title': re.sub(r'\s+', ' ', ctitle).strip()}
                    for _clvl, ctitle, cpage in children
                ]
                expanded.append((title, page, False, subs))

        unique = []
        for title, page, is_container, subs in expanded:
            if not unique or page > unique[-1][1]:
                unique.append((title, page, is_container, subs))
            elif page == unique[-1][1] and unique[-1][2] and not is_container:
                # Part container shares the exact start page with its first chapter
                unique[-1] = (f'{unique[-1][0]} · {title}', page, False, subs)
        if unique:
            if unique[0][1] > 1:
                unique.insert(0, ('Front Matter', 1, False, []))
            for i, (title, start, is_container, subs) in enumerate(unique):
                end = unique[i + 1][1] - 1 if i + 1 < len(unique) else total
                norm_title = re.sub(r'[_-]+', ' ', title)
                role = 'chapter'
                if FRONT_RE.search(norm_title) or (i == 0 and start == 1 and end < 15 and ('front' in norm_title.lower() or 'cover' in norm_title.lower())):
                    role = 'front_matter'
                elif ABBREV_RE.search(norm_title):
                    seen_body = any(c['role_hint'] in ('chapter', 'part') for c in candidates)
                    role = 'back_matter' if seen_body else 'front_matter'
                elif NOTES_RE.search(norm_title):
                    role = 'notes'
                elif BACK_RE.search(norm_title) or (i == len(unique) - 1 and norm_title.lower() in ('table', 'index')):
                    role = 'back_matter'
                elif is_container or bool(PART_CONTAINER_RE.search(title) and (end - start + 1) <= 2):
                    role = 'part'
                is_part = role == 'part' or bool(PART_RE.search(title) and (end - start + 1) <= 2)
                cand = {
                    'id': f'{i+1:03d}',
                    'title': title,
                    'start_page': start,
                    'end_page': end,
                    'role_hint': role,
                    'part_hint': is_part,
                    'source': 'toc'
                }
                valid_subs = [s for s in subs if isinstance(s.get('page'), int) and start <= s['page'] <= end and s.get('title')]
                if valid_subs:
                    cand['toc_subsections'] = valid_subs
                candidates.append(cand)
    else:
        candidates = _extract_candidates_from_printed_toc(
            doc, total, FRONT_RE, BACK_RE, ABBREV_RE, NOTES_RE, PART_RE, PART_CONTAINER_RE
        )
        if not candidates and profile.get('verdict') == 'BORN-DIGITAL':
            from collections import Counter
            sizes = Counter()
            for p in doc:
                for b in p.get_text('dict')['blocks']:
                    for l in b.get('lines', []):
                        for s in l['spans']:
                            if s['text'].strip(): sizes[round(s['size'], 1)] += len(s['text'])
            body_size = sizes.most_common(1)[0][0] if sizes else 10.0
            raw_heads = []
            for i, p in enumerate(doc):
                h = p.rect.height
                lines = []
                for b in p.get_text('dict')['blocks']:
                    for l in b.get('lines', []):
                        txt = ''.join(s['text'] for s in l['spans']).strip()
                        if not txt: continue
                        size = max(s['size'] for s in l['spans'] if s['text'].strip())
                        lines.append((l['bbox'][1], size, txt))
                if not lines: continue
                big = [x for x in lines if x[1] >= body_size * 1.35 and x[0] < h * 0.45 and len(x[2]) < 120]
                if big:
                    raw_heads.append((i + 1, round(max(x[1] for x in big), 1), ' / '.join(x[2] for x in sorted(big))[:100]))
            if raw_heads:
                filt = []
                for page, sz, txt in raw_heads:
                    if not filt or page > filt[-1][0]:
                        filt.append((page, sz, txt))
                if filt and filt[0][0] > 1:
                    filt.insert(0, (1, body_size, 'Front Matter'))
                for i, (page, sz, txt) in enumerate(filt):
                    end = filt[i + 1][0] - 1 if i + 1 < len(filt) else total
                    norm_txt = re.sub(r'[_-]+', ' ', txt)
                    role = 'chapter'
                    if FRONT_RE.search(norm_txt) or (i == 0 and page == 1): role = 'front_matter'
                    elif ABBREV_RE.search(norm_txt):
                        seen_body = any(c['role_hint'] in ('chapter', 'part') for c in candidates)
                        role = 'back_matter' if seen_body else 'front_matter'
                    elif NOTES_RE.search(norm_txt): role = 'notes'
                    elif BACK_RE.search(norm_txt): role = 'back_matter'
                    is_part = bool(PART_RE.search(txt) and (end - page + 1) <= 2)
                    candidates.append({
                        'id': f'{i+1:03d}',
                        'title': txt,
                        'start_page': page,
                        'end_page': end,
                        'role_hint': role,
                        'part_hint': is_part,
                        'source': 'font_metrics'
                    })
    doc.close()
    return {
        'total_pages': total,
        'has_toc': bool(valid_toc or candidates),
        'candidates': candidates,
        'source_page_map': profile.get('source_page_map', [])
    }

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('action',choices=['inspect','validate','normalize','structure']); ap.add_argument('source'); ap.add_argument('--profile'); ap.add_argument('--out'); args=ap.parse_args()
    try:
        if args.action=='inspect': result=inspect(args.source)
        elif args.action=='validate':
            info=inspect(args.source); profile=json.loads(Path(args.profile).read_text()); regions=validate_profile(profile,info['pages'])
            if profile.get('source_fingerprint')!=info['fingerprint']: raise ValueError('源文件变化，请重新确认')
            result={'valid':True,'logical_pages':len(regions)}
        elif args.action=='structure':
            result=extract_structure_candidates(args.source)
        else: result=normalize(args.source,json.loads(Path(args.profile).read_text()),args.out)
        print(json.dumps(result,ensure_ascii=False))
    except (ValueError,KeyError,TypeError) as e:
        print(json.dumps({'error':str(e)},ensure_ascii=False)); sys.exit(2)
if __name__=='__main__': main()
