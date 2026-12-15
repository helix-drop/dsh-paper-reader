#!/usr/bin/env python3
"""Cheap, local genre and structure suggestion, distinct from full-page transcription census."""
import json, os, re, sys
from pathlib import Path
import pymupdf as fitz

# Multi-lingual collection patterns (anthologies, edited volumes with distinct essays, correspondence)
COLLECTION_PATTERNS = [
    re.compile(r'\b(?:collected\s+(?:papers|works|writings|essays)|anthology|recueil|m[ée]langes|dits\s+et\s+[ée]crits)\b|(?:文集|合集|论文集|文选|汇编)', re.I),
    re.compile(r'\b(?:correspondance|briefwechsel|briefe|lettres|letters)\b|(?:书信|通信)', re.I),
    re.compile(r'(?:\([Ee]ds?\.?\)|\b(?:edited\s+by|herausgegeben\s+von|a\s+cura\s+di)\b|主编|编著|研讨班)', re.I),
]

# Paper-specific signals (abstract, journal metadata, DOI, distributor tags)
PAPER_PATTERNS = [
    re.compile(r'\bdoi\s*:\s*10\.\d{4,9}/[-._;()/:A-Z0-9]+', re.I),
    re.compile(r'\b(?:abstract|keywords|摘要|关键词|r[ée]sum[ée]|zusammenfassung)\b', re.I),
    re.compile(r'\b(?:issn\s*[:\d]|vol\.\s*\d+,\s*no\.\s*\d+|jstor\.org|cairn\.info|persee\.fr)\b', re.I),
]

# Single chapter extraction signals
CHAPTER_PATTERNS = [
    re.compile(r'\b(?:chapter\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)|chapitre\s+\d+|kapitel\s+\d+|第.{1,6}章)\b', re.I),
    re.compile(r'(?:[_\-\s]|^)(?:ch\d{1,2}|s\d{2,4}[-\u2010-\u2015]\d{2,4}|p\d{2,4}[-\u2010-\u2015]\d{2,4})[_\-\.\s]', re.I),
]

MATTER_PATTERNS = re.compile(r'(?i)\b(?:notes?|anmerkungen|contents|table|sommaire|inhalt|index|bibliograph\w*|references|acknowledg\w*|remerciements|vorwort|foreword|preface)\b')
PAGE_NO_RE = re.compile(r'^(?:p(?:age)?\.?\s*\d+|\d+[-_/\w]*\d+|\d+)$', re.I)

def detect(file):
    file = Path(file)
    text = ''
    pages = 0
    toc_chapters = 0
    clean_stem = re.sub(r'^[0-9a-f-]{36}-', '', file.stem, flags=re.I)

    if file.suffix.lower() in ('.md', '.markdown'):
        text = file.read_text(errors='replace')[:100000]
        headings = re.findall(r'^#{1,2}\s+(.+)$', text, re.M)
        toc_chapters = len([h for h in headings if re.search(r'chapter|chapitre|kapitel|第.{1,6}章', h, re.I) and not MATTER_PATTERNS.search(h)])
    else:
        with fitz.open(file) as doc:
            pages = len(doc)
            sample_count = min(pages, 8)
            text = '\n'.join(doc[i].get_text()[:12000] for i in range(sample_count))
            text += '\n' + str(doc.metadata.get('title') or '')
            text += '\n' + str(doc.metadata.get('subject') or '')
            text += '\n' + str(doc.metadata.get('author') or '')
            toc = doc.get_toc()
            # Count only top-level chapters, excluding front/back matter, notes, and dummy page number bookmarks
            min_lvl = min((t[0] for t in toc), default=1)
            toc_chapters = len([t for t in toc if t[0] == min_lvl and not MATTER_PATTERNS.search(t[1]) and not PAGE_NO_RE.match(t[1].strip())])

    signals = text + '\n' + clean_stem

    # Filter out author contact correspondence headers
    signals_for_collection = re.sub(r'(?i)\b(?:address\s+)?correspondence\s+to\b[^\n]*', '', signals)
    signals_for_collection = re.sub(r'(?i)\bcorresponding\s+author\b[^\n]*', '', signals_for_collection)

    # 1. Structural axis: multi vs single
    if pages >= 100:
        structure = 'multi'
        structure_confidence = 'high'
    elif pages > 0 and pages <= 30:
        # A document with <= 30 pages is always single piece in reading workflow
        structure = 'single'
        structure_confidence = 'high'
    elif pages > 30 and pages <= 60:
        # 30 < pages <= 60: multi only if at least 3 distinct chapters and adequate length per chapter
        if toc_chapters >= 3 and (pages / max(toc_chapters, 1)) >= 6:
            structure = 'multi'
            structure_confidence = 'medium'
        else:
            structure = 'single'
            structure_confidence = 'high'
    else:
        # 60 < pages < 100
        structure = 'multi' if toc_chapters >= 2 or pages >= 80 else 'single'
        structure_confidence = 'medium'

    # 2. Genre determination
    is_collection = any(p.search(signals_for_collection) for p in COLLECTION_PATTERNS)
    is_paper = any(p.search(signals) for p in PAPER_PATTERNS)
    is_chapter = any(p.search(clean_stem) for p in CHAPTER_PATTERNS) or any(p.search(signals) for p in CHAPTER_PATTERNS)

    if structure == 'multi':
        if is_collection and not re.search(r'\b(?:cours|monograph|roman|novel)\b', signals, re.I):
            kind = 'collection'
            confidence = 'high' if any(p.search(clean_stem) for p in COLLECTION_PATTERNS) else 'medium'
            reason = '检测到论文集、多作者编集或书信通信标记'
        else:
            kind = 'book'
            confidence = 'high' if pages >= 100 else 'medium'
            reason = '篇幅较长或包含多章节结构'
    else:
        # Single piece: paper vs chapter
        if is_chapter and (not is_paper or any(p.search(clean_stem) for p in CHAPTER_PATTERNS)):
            kind = 'chapter'
            confidence = 'high' if any(p.search(clean_stem) for p in CHAPTER_PATTERNS) else 'medium'
            reason = '检测到单章节选标记、跨页码文件名或章级标题'
        elif is_paper:
            kind = 'paper'
            confidence = 'high'
            reason = '检测到论文摘要、关键词、DOI 或学术期刊标识'
        elif len(text.strip()) < 50:
            kind = 'paper'
            confidence = 'low'
            reason = '纯图像扫描件未提取到文字摘要，按单篇论文建议；请在面板核对确认'
        else:
            kind = 'paper'
            confidence = 'low'
            reason = '单篇篇幅但未提取到明确期刊或章节标记；请在面板核对确认'

    return {
        'structure': structure,
        'structureConfidence': structure_confidence,
        'kind': kind,
        'confidence': confidence,
        'reason': reason,
        'suggestedName': clean_stem,
        'pages': pages,
        'modelCalls': 0
    }

if __name__ == '__main__':
    print(json.dumps(detect(sys.argv[1]), ensure_ascii=False))
