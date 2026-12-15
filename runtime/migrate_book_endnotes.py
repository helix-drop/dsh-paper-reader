#!/usr/bin/env python3
"""Losslessly migrate transcribed back-of-book endnote pages from a standalone Notes
chapter into per-chapter edits/notes/chapter_NNN.json with verbatim provenance receipts.
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def _anchor_key(anchor):
    m = re.fullmatch(r'\[\^(\d+)\]', str(anchor or ''))
    return (0, int(m.group(1))) if m else (1, str(anchor or ''))


def _split_endnote_sections(notes_book, start_page, end_page, accepted_body):
    """Split endnote pages into contiguous numbering runs whenever anchor restarts at 1."""
    from provenance_bytes import text_for_sha

    sections = []
    current_defs = []
    current_pages = set()
    prev_num = 0
    for pno in range(start_page, end_page + 1):
        name = f'page_{pno:03d}.json'
        page_sha = accepted_body.get(name)
        if not page_sha:
            continue
        raw = text_for_sha(notes_book, name, page_sha, audit_keys=(
            'normalization_before_json', 'normalization_after_json'))
        if raw is None:
            continue
        data = json.loads(raw)
        defs = data.get('notes_definitions') or []
        for df in defs:
            if not isinstance(df, dict):
                continue
            anchor = df.get('anchor') or ''
            m = re.fullmatch(r'\[\^(\d+)\]', anchor)
            num = int(m.group(1)) if m else None
            if num == 1 and prev_num >= 1 and current_defs:
                sections.append({
                    'pages': sorted(current_pages),
                    'by_anchor': {item[2]['anchor']: item for item in current_defs},
                })
                current_defs = []
                current_pages = set()
            current_defs.append((pno, page_sha, df))
            current_pages.add(pno)
            if num is not None:
                prev_num = num
    if current_defs:
        sections.append({
            'pages': sorted(current_pages),
            'by_anchor': {item[2]['anchor']: item for item in current_defs},
        })
    return sections


def _body_endnote_anchors(book_dir, chapter):
    sp, ep = chapter.get('start_page'), chapter.get('end_page')
    anchors = []
    seen = set()
    for pno in range(int(sp), int(ep) + 1):
        bp = Path(book_dir) / f'ai_convert/edits/body/page_{pno:03d}.json'
        if not bp.is_file():
            continue
        data = json.loads(bp.read_text(encoding='utf-8'))
        for para in data.get('paragraphs') or []:
            for m in para.get('markers') or []:
                if not isinstance(m, dict) or m.get('kind') != 'endnote_num':
                    continue
                a = m.get('anchor')
                if isinstance(a, str) and a not in seen:
                    seen.add(a)
                    anchors.append(a)
    return sorted(anchors, key=_anchor_key)


def _select_section_for_chapter(sections, min_sec_idx, note_pages, body_anchors):
    if not body_anchors or not isinstance(note_pages, list) or len(note_pages) != 2:
        return None
    np_set = set(range(note_pages[0], note_pages[1] + 1))
    anchor_set = set(body_anchors)
    best_idx, best_score = None, (-1, -1, -1)
    for idx in range(min_sec_idx, len(sections)):
        sec = sections[idx]
        overlap_pages = len(np_set & set(sec['pages']))
        if not overlap_pages:
            continue
        in_range_hits = sum(
            1 for a in anchor_set
            if a in sec['by_anchor'] and sec['by_anchor'][a][0] in np_set
        )
        total_hits = len(anchor_set & set(sec['by_anchor']))
        score = (in_range_hits, overlap_pages, total_hits)
        if total_hits > 0 and score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def migrate(scripts_dir, document_dir, notes_chapter_id=None):
    sys.path.insert(0, str(scripts_dir))
    sys.path.insert(0, str(ROOT))
    import gate_check as gc
    import note_adoption as na
    import resolve_endnotes as re_mod

    doc_dir = Path(document_dir).resolve()
    ai_dir = doc_dir / 'ai_convert'
    chapters_path = ai_dir / 'chapters.json'
    toc_path = ai_dir / 'toc.json'
    pdf_path = doc_dir / 'source.pdf'
    prof_path = doc_dir / 'document_profile.json'

    if prof_path.is_file() and pdf_path.is_file():
        prof = json.loads(prof_path.read_text(encoding='utf-8'))
        expected_fp = prof.get('source_fingerprint')
        actual_fp = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if expected_fp and expected_fp != actual_fp:
            raise ValueError('source.pdf fingerprint mismatch; aborting migration')

    chapters = json.loads(chapters_path.read_text(encoding='utf-8'))
    toc = json.loads(toc_path.read_text(encoding='utf-8')) if toc_path.is_file() else []

    if notes_chapter_id is None:
        notes_ch = next(
            (c for c in chapters if c.get('role_hint') in {'notes', 'endnotes'}
             or re_mod.NOTES_RE.search(c.get('title', ''))),
            None,
        )
        if not notes_ch:
            raise ValueError('No standalone Notes chapter found in chapters.json')
        notes_chapter_id = str(notes_ch['id'])
    else:
        notes_ch = next((c for c in chapters if str(c.get('id')) == str(notes_chapter_id)), None)

    notes_delivery = ai_dir / 'delivery' / f'chapter_{notes_chapter_id}'
    if not notes_delivery.exists():
        notes_delivery = ai_dir / '_migrated_notes_delivery' / f'chapter_{notes_chapter_id}'
    notes_state = json.loads((notes_delivery / 'state.json').read_text(encoding='utf-8'))
    notes_book = Path(notes_state['book']).resolve()
    accepted_notes_body, _ = gc.accepted_hashes(str(notes_book))

    notes_audit_rows = {}
    notes_audit_path = notes_book / 'ai_convert/worker_audit.jsonl'
    for line in notes_audit_path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('task') in gc.BODY_PROVENANCE_TASKS and row.get('status') in (None, 'ok', 'repaired'):
            for name in (row.get('body_hashes') or {}):
                notes_audit_rows[name] = line

    if notes_ch is None:
        notes_toc = next(
            (e for e in (toc if isinstance(toc, list) else [])
             if isinstance(e, dict) and e.get('role_hint') in {'notes', 'endnotes'}),
            None,
        )
        notes_pages = sorted(
            int(re.search(r'(\d+)', k).group(1))
            for k in accepted_notes_body if re.match(r'^page_\d+\.json$', k)
        )
        notes_sp = notes_toc['target_pdf_page'] if notes_toc and notes_toc.get('target_pdf_page') else notes_pages[0]
        notes_ep = notes_pages[-1]
    else:
        notes_sp, notes_ep = int(notes_ch['start_page']), int(notes_ch['end_page'])

    sections = _split_endnote_sections(
        notes_book, notes_sp, notes_ep, accepted_notes_body
    )
    if not sections:
        raise ValueError('No verified notes_definitions found in standalone Notes chapter')

    if notes_ch is not None:
        resolved = re_mod.resolve_endnotes(str(pdf_path), json.loads(json.dumps(chapters)), toc=toc)
        body_chapters = [
            {k: v for k, v in c.items() if k != 'role_hint'}
            for c in resolved if str(c.get('id')) != str(notes_chapter_id)
        ]
    else:
        body_chapters = chapters

    # Update toc.json role_hint for Notes -> endnotes
    if isinstance(toc, list):
        for entry in toc:
            if isinstance(entry, dict) and re_mod.NOTES_RE.search(entry.get('title', '')):
                tp = entry.get('target_pdf_page')
                if isinstance(tp, int) and notes_sp <= tp <= notes_ep:
                    entry['role_hint'] = 'endnotes'

    new_chapters_text = _dumps(body_chapters)
    new_chapters_sha = _sha(new_chapters_text)

    # First sync chapters.json and source_hashes across all remaining chapter deliveries
    for ch in body_chapters:
        cid = str(ch['id'])
        ch_deliv = ai_dir / 'delivery' / f'chapter_{cid}'
        if not (ch_deliv / 'state.json').is_file():
            continue
        st_path = ch_deliv / 'state.json'
        st = json.loads(st_path.read_text(encoding='utf-8'))
        ch_book = Path(st['book']).resolve()
        (ch_book / 'ai_convert/chapters.json').write_text(new_chapters_text, encoding='utf-8')
        if isinstance(st.get('source_hashes'), dict) and 'ai_convert/chapters.json' in st['source_hashes']:
            st['source_hashes']['ai_convert/chapters.json'] = new_chapters_sha
            st_path.write_text(_dumps(st), encoding='utf-8')

    chapters_path.write_text(new_chapters_text, encoding='utf-8')
    if toc_path.is_file():
        toc_path.write_text(_dumps(toc), encoding='utf-8')

    migrated = {}
    min_sec_idx = 0
    for ch in body_chapters:
        cid = str(ch['id'])
        ch_deliv = ai_dir / 'delivery' / f'chapter_{cid}'
        if not (ch_deliv / 'state.json').is_file():
            continue
        st = json.loads((ch_deliv / 'state.json').read_text(encoding='utf-8'))
        ch_book = Path(st['book']).resolve()
        body_anchors = _body_endnote_anchors(ch_book, ch)
        if not body_anchors:
            continue
        sec_idx = _select_section_for_chapter(sections, min_sec_idx, ch.get('note_pages'), body_anchors)
        if sec_idx is None:
            raise ValueError(f'Could not match endnote section for chapter {cid}')
        min_sec_idx = sec_idx
        sec = sections[sec_idx]

        # Copy note_pages body JSONs + their original audit birth rows from notes_book
        np_start, np_end = ch['note_pages']
        ch_audit_path = ch_book / 'ai_convert/worker_audit.jsonl'
        existing_lines = set(ch_audit_path.read_text(encoding='utf-8').splitlines()) if ch_audit_path.is_file() else set()
        extra_audit = []
        for pno in range(np_start, np_end + 1):
            name = f'page_{pno:03d}.json'
            src_file = notes_book / 'ai_convert/edits/body' / name
            if not src_file.is_file() or name not in accepted_notes_body:
                continue
            dst_file = ch_book / 'ai_convert/edits/body' / name
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)
            doc_dst = ai_dir / 'edits/body' / name
            doc_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, doc_dst)
            row_line = notes_audit_rows.get(name)
            if row_line and row_line not in existing_lines:
                existing_lines.add(row_line)
                extra_audit.append(row_line)

        if extra_audit:
            old_audit = ch_audit_path.read_text(encoding='utf-8') if ch_audit_path.is_file() else ''
            prefix = '\n' if old_audit and not old_audit.endswith('\n') else ''
            ch_audit_path.write_text(old_audit + prefix + '\n'.join(extra_audit) + '\n', encoding='utf-8')

        notes_rel = f'ai_convert/edits/notes/chapter_{cid}.json'
        notes_file = ch_book / notes_rel
        notes_file.parent.mkdir(parents=True, exist_ok=True)
        _, latest_notes = gc.accepted_hashes(str(ch_book))
        prev_sha = latest_notes.get(cid)
        if notes_file.is_file():
            before_text = notes_file.read_text(encoding='utf-8')
            before_data = json.loads(before_text)
        else:
            before_data = {'schema_version': 2, 'chapter_id': cid, 'definitions': []}
            before_text = _dumps(before_data)

        existing_anchors = {d.get('anchor') for d in before_data.get('definitions') or [] if isinstance(d, dict)}
        adopted_items = []
        missing = []
        for anchor in body_anchors:
            if anchor in existing_anchors:
                continue
            item = sec['by_anchor'].get(anchor)
            if item is None:
                missing.append(anchor)
                continue
            pno, psha, df = item
            adopted_items.append({'page': pno, 'page_sha256': psha, 'definition': df})
        if missing:
            raise ValueError(f'Chapter {cid} missing endnote definitions in matched section: {missing}')

        if adopted_items:
            after_data = json.loads(before_text)
            after_data['definitions'] = list(after_data.get('definitions') or []) + [
                x['definition'] for x in adopted_items
            ]
            after_text = _dumps(after_data)
            after_sha = _sha(after_text)
            row = {
                'task': 'adopted_page_definitions',
                'input_policy': 'adopted_page_definitions_v1',
                'status': 'repaired',
                'chapter': cid,
                'notes_before_json': before_text,
                'notes_after_json': after_text,
                'notes_sha256': after_sha,
                'adopted': adopted_items,
            }
            accepted_body, _ = gc.accepted_hashes(str(ch_book))
            if not na.valid_receipt(row, prev_sha, str(ch_book), accepted_body):
                raise ValueError(f'adopted_page_definitions receipt failed validation for chapter {cid}')
            notes_file.write_text(after_text, encoding='utf-8')
            old_audit = ch_audit_path.read_text(encoding='utf-8')
            prefix = '\n' if old_audit and not old_audit.endswith('\n') else ''
            ch_audit_path.write_text(old_audit + prefix + json.dumps(row, ensure_ascii=False) + '\n', encoding='utf-8')

        migrated[cid] = {'adopted': len(adopted_items), 'note_pages': ch.get('note_pages')}

    # Archive old standalone notes delivery outside delivery/ so delivery/ only holds canonical chapters
    if notes_delivery.parent.name == 'delivery' and notes_delivery.exists():
        archive_dir = ai_dir / '_migrated_notes_delivery'
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive_target = archive_dir / f'chapter_{notes_chapter_id}'
        if archive_target.exists():
            shutil.rmtree(archive_target)
        shutil.move(str(notes_delivery), str(archive_target))

    return {'migrated': migrated, 'archived_notes_chapter': notes_chapter_id}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('scripts')
    ap.add_argument('document')
    ap.add_argument('--notes-chapter', default=None)
    args = ap.parse_args()
    res = migrate(args.scripts, args.document, notes_chapter_id=args.notes_chapter)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == '__main__':
    main()
