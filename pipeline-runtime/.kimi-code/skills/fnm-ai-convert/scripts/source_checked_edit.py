"""Apply narrowly scoped, source-reviewed note and page-definition edits."""
import copy
import hashlib
import json
import re
from pathlib import Path

from provenance_bytes import text_for_sha


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def _anchor_key(anchor):
    match = re.fullmatch(r'\[\^(\d+)\]', anchor or '')
    return (0, int(match.group(1))) if match else (1, anchor or '')


def _definition(data, anchor):
    matches = [d for d in data.get('definitions', []) if d.get('anchor') == anchor]
    if len(matches) != 1:
        raise ValueError('ambiguous_anchor')
    return matches[0]


def _page_definition(data, anchor):
    matches = [d for d in data.get('notes_definitions', []) if d.get('anchor') == anchor]
    if len(matches) != 1:
        raise ValueError('ambiguous_page_anchor')
    return matches[0]


def _patched(text, old, new):
    if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
        raise ValueError('invalid_patch')
    if old not in text:
        raise ValueError('patch_source_missing')
    return text.replace(old, new)


def _review_pages(review):
    pages = []
    for key in ('source_page', 'continued_on_page', 'page'):
        if review.get(key) is not None:
            pages.append(review[key])
    pages.extend(review.get('source_pages') or [])
    if review.get('page_patch'):
        pages.append(review['page_patch']['page'])
    if any(type(page) is not int for page in pages):
        raise ValueError('invalid_review_pages')
    return sorted(set(pages))


def _image_hashes(book, review):
    pages = _review_pages(review)
    if not pages:
        raise ValueError('source_image_required')
    result = {}
    for page in pages:
        image = Path(book) / f'ai_convert/page_images/page_{page:03d}.png'
        result[str(page)] = hashlib.sha256(image.read_bytes()).hexdigest()
    return result


def _source_body(book, page, accepted_body, override):
    if override and override['book_page'] == page:
        return override
    name = f'page_{page:03d}.json'
    page_sha = (accepted_body or {}).get(name)
    text = text_for_sha(book, name, page_sha, audit_keys=(
        'normalization_before_json', 'normalization_after_json'))
    if text is None:
        raise ValueError('unaccepted_source_page')
    return json.loads(text)


def _merged_definition(book, review, accepted_body, override):
    pages = review.get('source_pages') or []
    if len(pages) < 2 or any(b != a + 1 for a, b in zip(pages, pages[1:])):
        raise ValueError('invalid_merge_pages')
    fragments = []
    for page in pages:
        body = _source_body(book, page, accepted_body, override)
        if body.get('book_page') != page:
            raise ValueError('source_page_mismatch')
        definition = _page_definition(body, review['anchor'])
        if definition.get('source_page') != page:
            raise ValueError('definition_source_mismatch')
        fragments.append(definition)
    merged = copy.deepcopy(fragments[0])
    text = fragments[0]['text']
    for fragment in fragments[1:]:
        text = (text[:-1] if text.endswith('-') else text + ' ') + fragment['text']
    merged['text'] = text
    merged['continued_on_page'] = pages[-1]
    if review.get('merged_text_patch'):
        patch = review['merged_text_patch']
        merged['text'] = _patched(merged['text'], patch['old'], patch['new'])
    return merged


def _is_notes_waive(review):
    return review.get('type') == 'similarity_waive' and (
        review.get('anchor') is not None or review.get('anchors') is not None
    )


def _is_body_waive(review):
    return review.get('type') == 'similarity_waive' and not _is_notes_waive(review)


def _waive_anchors(review):
    if review.get('anchors') is not None:
        raw = review.get('anchors')
        if not isinstance(raw, list) or not raw:
            raise ValueError('invalid_waive_anchors')
    elif review.get('anchor') is not None:
        raw = [review.get('anchor')]
    else:
        raise ValueError('invalid_waive_anchors')
    anchors = []
    for a in raw:
        if not isinstance(a, str) or not re.fullmatch(r'\[\^[^\]]+\]', a):
            raise ValueError('invalid_waive_anchors')
        if a not in anchors:
            anchors.append(a)
    return anchors


def _waive_body_text(basis):
    text = str(basis or '').strip()
    if not text:
        raise ValueError('source_review_required')
    if text.startswith('similarity_waived:'):
        return text
    return f'similarity_waived: {text}'


def _notes_after(book, before, review, accepted_body, override):
    result = copy.deepcopy(before)
    kind = review['type']
    if kind == 'merge_definition':
        merged = _merged_definition(book, review, accepted_body, override)
        definitions = result.get('definitions') or []
        matches = [d for d in definitions if d.get('anchor') == review['anchor']]
        if review.get('old') is None:
            if matches:
                raise ValueError('definition_already_exists')
            definitions.append(merged)
            definitions.sort(key=lambda d: _anchor_key(d.get('anchor')))
        else:
            if len(matches) != 1 or matches[0].get('text') != review['old']:
                raise ValueError('definition_source_mismatch')
            definitions[definitions.index(matches[0])] = merged
        result['definitions'] = definitions
    elif kind in {'patch', 'replace_definition'}:
        definition = _definition(result, review['anchor'])
        if kind == 'patch':
            definition['text'] = _patched(definition['text'], review['old'], review['new'])
        else:
            if definition.get('text') != review['old']:
                raise ValueError('definition_source_mismatch')
            definition['text'] = review['new']
        if type(review.get('continued_on_page')) is int:
            definition['continued_on_page'] = review['continued_on_page']
    elif kind == 'remove_definition':
        definition = _definition(result, review['anchor'])
        if review.get('source_page') is not None and definition.get('source_page') != review['source_page']:
            raise ValueError('definition_source_mismatch')
        if review.get('old') is not None and definition.get('text') != review['old']:
            raise ValueError('definition_source_mismatch')
        chapters_path = Path(book) / 'ai_convert/chapters.json'
        ch_id = str(review.get('chapter') or result.get('chapter_id') or '')
        if chapters_path.is_file() and ch_id:
            ch_list = json.loads(chapters_path.read_text(encoding='utf-8'))
            ch_info = next((c for c in ch_list if str(c.get('id')) == ch_id), None)
            if ch_info and ch_info.get('start_page') is not None and ch_info.get('end_page') is not None:
                for p_num in range(int(ch_info['start_page']), int(ch_info['end_page']) + 1):
                    bp = Path(book) / f'ai_convert/edits/body/page_{p_num:03d}.json'
                    if not bp.is_file():
                        continue
                    bdata = json.loads(bp.read_text(encoding='utf-8'))
                    if any(
                        review['anchor'] in (para.get('text') or '')
                        or any(m.get('anchor') == review['anchor'] for m in (para.get('markers') or []))
                        for para in (bdata.get('paragraphs') or [])
                    ):
                        raise ValueError('definition_is_referenced')
        result['definitions'].remove(definition)
    elif kind == 'rekey_section_notes':
        defs = review.get('definitions')
        if not isinstance(defs, list) or not defs:
            raise ValueError('invalid_rekey_definitions')
        seen = set()
        cleaned = []
        for d in defs:
            if not isinstance(d, dict):
                raise ValueError('invalid_rekey_definitions')
            anchor = d.get('anchor')
            if not isinstance(anchor, str) or not re.fullmatch(r'\[\^[^\]]+\]', anchor) or anchor in seen:
                raise ValueError('invalid_rekey_anchor')
            if not isinstance(d.get('text'), str) or not d['text'].strip():
                raise ValueError('invalid_rekey_text')
            seen.add(anchor)
            cleaned.append(copy.deepcopy(d))
        result['definitions'] = cleaned
        if isinstance(review.get('issues'), list):
            result['issues'] = list(review['issues'])
    elif kind == 'similarity_waive':
        anchors = _waive_anchors(review)
        def_anchors = {d.get('anchor') for d in result.get('definitions', []) if isinstance(d, dict)}
        if any(a not in def_anchors for a in anchors):
            raise ValueError('ambiguous_anchor')
        issues = list(result.get('issues') or [])
        existing_waived = set()
        for entry in issues:
            if isinstance(entry, str) and entry.startswith('similarity_waived:'):
                for m in re.finditer(r'\[\^[^\]]+\]', entry):
                    existing_waived.add(m.group(0))
        basis = str(review.get('basis') or '').strip()
        if basis.startswith('similarity_waived:'):
            basis = basis[len('similarity_waived:'):].strip()
        if not basis:
            raise ValueError('source_review_required')
        for anchor in anchors:
            if anchor not in existing_waived:
                issues.append(f'similarity_waived: {anchor} {basis}')
        result['issues'] = issues
    else:
        raise ValueError('unsupported_notes_operation')
    return result


def _body_after(before, review):
    if review['type'] == 'adopt_page':
        # The accepted bytes stay the parent. page_after is the whole checked
        # page, used when a block patch cannot rebuild the page.
        if before.get('book_page') != review['page']:
            raise ValueError('body_page_mismatch')
        replacement = review.get('page_after')
        if (not isinstance(replacement, dict) or replacement.get('book_page') != review['page']
                or not replacement.get('paragraphs')):
            raise ValueError('page_after_mismatch')
        return copy.deepcopy(replacement)
    result = copy.deepcopy(before)
    if review['type'] == 'remove_page_definition':
        if result.get('book_page') != review['page']:
            raise ValueError('body_page_mismatch')
        definition = _page_definition(result, review['anchor'])
        if definition.get('text') != review['text']:
            raise ValueError('duplicate_definition_mismatch')
        if any(review['anchor'] in p.get('text', '') or
               any(m.get('anchor') == review['anchor'] for m in p.get('markers', []))
               for p in result.get('paragraphs', [])):
            raise ValueError('definition_is_referenced')
        result['notes_definitions'].remove(definition)
    if review['type'] == 'marker_correction':
        if result.get('book_page') != review['page']:
            raise ValueError('body_page_mismatch')
        paragraphs = [p for p in result.get('paragraphs', []) if p.get('pid') == review['pid']]
        if len(paragraphs) != 1:
            raise ValueError('ambiguous_paragraph')
        paragraph = paragraphs[0]
        if paragraph['text'].count(review['old']) != 1:
            raise ValueError('marker_text_mismatch')
        if any(m.get('anchor') == review['new_anchor'] for m in paragraph.get('markers', [])):
            raise ValueError('marker_target_already_exists')
        if review.get('old_anchor') is None and review.get('old_raw_glyph') is None:
            if (review.get('new_kind') not in {'endnote_num', 'page_footnote_num', 'editor_symbol'}
                    or not isinstance(review.get('new_anchor'), str)
                    or review['new_anchor'] not in str(review.get('new', ''))
                    or not isinstance(review.get('new_raw_glyph'), str)
                    or not review['new_raw_glyph']):
                raise ValueError('marker_source_mismatch')
            paragraph['text'] = paragraph['text'].replace(review['old'], review['new'])
            new_markers = list(paragraph.get('markers') or [])
            new_markers.append({
                'anchor': review['new_anchor'],
                'kind': review['new_kind'],
                'raw_glyph': review['new_raw_glyph'],
            })
            new_markers.sort(key=lambda m: paragraph['text'].find(m.get('anchor', ''))
                             if m.get('anchor', '') in paragraph['text'] else len(paragraph['text']))
            paragraph['markers'] = new_markers
        else:
            markers = [m for m in paragraph.get('markers', [])
                       if m.get('anchor') == review['old_anchor']]
            if len(markers) != 1 or markers[0].get('raw_glyph') != review['old_raw_glyph']:
                raise ValueError('marker_source_mismatch')
            paragraph['text'] = paragraph['text'].replace(review['old'], review['new'])
            markers[0]['anchor'] = review['new_anchor']
            markers[0]['raw_glyph'] = review['new_raw_glyph']
    if review['type'] == 'body_text_patch':
        if result.get('book_page') != review['page']:
            raise ValueError('body_page_mismatch')
        if review.get('remove_trailing_pids'):
            pids = review['remove_trailing_pids']
            if not isinstance(pids, list) or not pids:
                raise ValueError('invalid_trailing_pids')
            trailing = result.get('paragraphs', [])[-len(pids):]
            if [p.get('pid') for p in trailing] != pids or any(p.get('markers') for p in trailing):
                raise ValueError('trailing_pids_mismatch')
            result['paragraphs'] = result['paragraphs'][:-len(pids)]
        paragraphs = [p for p in result.get('paragraphs', []) if p.get('pid') == review['pid']]
        if len(paragraphs) != 1:
            raise ValueError('ambiguous_paragraph')
        paragraph = paragraphs[0]
        if paragraph['text'].count(review['old']) != 1:
            raise ValueError('body_text_mismatch')
        paragraph['text'] = paragraph['text'].replace(review['old'], review['new'])
        for flag in ('continues_from_prev', 'continues_to_next'):
            if isinstance(review.get(flag), bool):
                paragraph[flag] = review[flag]
    if review['type'] == 'rekey_body_markers':
        if result.get('book_page') != review['page']:
            raise ValueError('body_page_mismatch')
        prefix = review.get('prefix')
        if not isinstance(prefix, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,12}', prefix):
            raise ValueError('invalid_anchor_prefix')
        changed = False
        for para in result.get('paragraphs', []):
            if not isinstance(para, dict):
                continue
            markers = para.get('markers') or []
            if not markers:
                continue
            text = para.get('text') or ''
            for m in markers:
                if not isinstance(m, dict):
                    continue
                old_a = m.get('anchor') or ''
                match = re.fullmatch(r'\[\^(\d+)\]', old_a)
                if not match:
                    continue
                new_a = f'[^{prefix}{match.group(1)}]'
                if old_a in text:
                    text = text.replace(old_a, new_a)
                m['anchor'] = new_a
                changed = True
            para['text'] = text
        if not changed:
            raise ValueError('no_content_change')
    if review['type'] == 'similarity_waive':
        target_page = _body_page(review)
        if result.get('book_page') != target_page:
            raise ValueError('body_page_mismatch')
        metadata = result.setdefault('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('invalid_body_metadata')
        issues = list(metadata.get('issues') or [])
        entry = _waive_body_text(review.get('basis'))
        if entry not in issues:
            issues.append(entry)
        metadata['issues'] = issues
    if review['type'] in {'marker_correction', 'body_text_patch'} and 'paragraph_summary' in result and result.get('paragraphs'):
        import summary_normalization
        result['paragraph_summary'] = summary_normalization.normalized(result)['paragraph_summary']
    if review.get('page_patch'):
        patch = review['page_patch']
        if result.get('book_page') != patch['page']:
            raise ValueError('body_page_mismatch')
        definition = _page_definition(result, patch['anchor'])
        definition['text'] = _patched(definition['text'], patch['old'], patch['new'])
    return result


def _body_page(review):
    if review['type'] in {'remove_page_definition', 'marker_correction', 'body_text_patch', 'adopt_page', 'rekey_body_markers'}:
        return review['page']
    if _is_body_waive(review):
        page = review.get('page') if review.get('page') is not None else review.get('source_page')
        if type(page) is not int:
            raise ValueError('invalid_review_pages')
        return page
    if review.get('page_patch'):
        return review['page_patch']['page']
    return None


def _validate_review(review):
    if review.get('status') != 'source_checked_not_yet_applied' or not review.get('basis'):
        raise ValueError('source_review_required')
    if review.get('type') not in {
            'patch', 'replace_definition', 'merge_definition', 'remove_definition',
            'rekey_section_notes', 'rekey_body_markers', 'similarity_waive',
            'remove_page_definition', 'marker_correction', 'body_text_patch', 'adopt_page'}:
        raise ValueError('unsupported_operation')


def apply(book, review):
    book = Path(book)
    _validate_review(review)
    from gate_check import accepted_hashes
    accepted_body, accepted_notes = accepted_hashes(book)
    chapter = str(review['chapter'])
    notes_path = book / f'ai_convert/edits/notes/chapter_{chapter}.json'
    body_page = _body_page(review)
    body_path = (book / f'ai_convert/edits/body/page_{body_page:03d}.json'
                 if body_page is not None else None)
    notes_before = (notes_path.read_text(encoding='utf-8')
                    if (review['type'] in {'patch', 'replace_definition', 'merge_definition', 'remove_definition', 'rekey_section_notes'}
                        or _is_notes_waive(review)) else None)
    body_before = body_path.read_text(encoding='utf-8') if body_path else None
    expected_notes = accepted_notes.get(chapter)
    if notes_before is not None and expected_notes is not None and expected_notes != sha(notes_before):
        raise ValueError('unaccepted_notes')
    if body_before is not None and accepted_body.get(body_path.name) != sha(body_before):
        raise ValueError('unaccepted_body')
    notes_data = json.loads(notes_before) if notes_before is not None else None
    body_data = json.loads(body_before) if body_before is not None else None
    notes_result = (_notes_after(book, notes_data, review, accepted_body, body_data)
                    if notes_data is not None else None)
    body_result = _body_after(body_data, review) if body_data is not None else None
    if notes_result == notes_data and body_result == body_data:
        raise ValueError('no_content_change')
    notes_after = dumps(notes_result) if notes_result is not None else None
    body_after = dumps(body_result) if body_result is not None else None
    row = {
        'task': 'source_checked_edit',
        'input_policy': 'source_checked_edit_v1',
        'status': 'repaired',
        'chapter': chapter,
        'source_review': review,
        'image_hashes': _image_hashes(book, review),
    }
    if notes_after is not None:
        row.update(notes_before_json=notes_before, notes_after_json=notes_after,
                   notes_sha256=sha(notes_after))
    if body_after is not None:
        row.update(normalization_before_json=body_before, normalization_after_json=body_after,
                   parent_body_sha256=sha(body_before),
                   body_hashes={body_path.name: sha(body_after)})
    if not valid_receipt(row, accepted_notes.get(chapter), accepted_body, book):
        raise ValueError('receipt_would_not_validate')
    delivery = book.parent.parent
    receipt_sha = row['notes_sha256'] if notes_after is not None else sha(body_after)
    backup = delivery / 'source-checked-edits' / receipt_sha[:16]
    from bounded_convert import atomic_text
    if notes_before is not None:
        atomic_text(backup / 'notes-before.json', notes_before)
        atomic_text(notes_path, notes_after)
    if body_before is not None:
        atomic_text(backup / f'{body_path.name}.before.json', body_before)
        atomic_text(body_path, body_after)
    with (book / 'ai_convert/worker_audit.jsonl').open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row


def valid_receipt(row, previous_notes, accepted_body, book):
    try:
        if (row.get('task') != 'source_checked_edit'
                or row.get('input_policy') != 'source_checked_edit_v1'
                or row.get('status') != 'repaired'):
            return False
        review = row['source_review']
        _validate_review(review)
        if row['image_hashes'] != _image_hashes(book, review):
            return False
        notes_before = row.get('notes_before_json')
        notes_after = row.get('notes_after_json')
        body_before = row.get('normalization_before_json')
        body_after = row.get('normalization_after_json')
        if (notes_before is None) != (notes_after is None):
            return False
        if (body_before is None) != (body_after is None):
            return False
        notes_data = json.loads(notes_before) if notes_before is not None else None
        body_data = json.loads(body_before) if body_before is not None else None
        if notes_before is not None:
            if (previous_notes is not None and sha(notes_before) != previous_notes) or sha(notes_after) != row['notes_sha256']:
                return False
        elif (review['type'] not in {'remove_page_definition', 'marker_correction', 'body_text_patch', 'adopt_page', 'rekey_body_markers'}
              and not _is_body_waive(review)) or 'notes_sha256' in row:
            return False
        if body_before is not None:
            name = f"page_{body_data['book_page']:03d}.json"
            if sha(body_before) != row['parent_body_sha256']:
                return False
            if row['body_hashes'] != {name: sha(body_after)}:
                return False
        elif row.get('body_hashes'):
            return False
        notes_result = (_notes_after(book, notes_data, review, accepted_body, body_data)
                        if notes_data is not None else None)
        body_result = _body_after(body_data, review) if body_data is not None else None
        if notes_result is not None and json.loads(notes_after) != notes_result:
            return False
        if body_result is not None and json.loads(body_after) != body_result:
            return False
        return notes_result != notes_data or body_result != body_data
    except (KeyError, TypeError, ValueError, OSError, StopIteration):
        return False
