"""Program-owned repairs that can be bound to an existing receipt shape.

paragraph_summary is recomputed from paragraphs[]. A missing note definition
is copied only when the same object is already in an accepted page's
notes_definitions and the anchor is referenced by that accepted page.
Continuity flags and fallback-page markers are left unchanged.
"""
import argparse
import copy
import fcntl
import hashlib
import json
import re
from pathlib import Path

from marker_evidence import read_json
from provenance_bytes import text_for_sha


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _anchor_key(anchor):
    match = re.fullmatch(r'\[\^(\d+)\]', anchor or '')
    return (0, int(match.group(1))) if match else (1, anchor or '')


def _chapter_pages(book, chapter):
    chapters = read_json(Path(book) / 'ai_convert/chapters.json', [])
    info = next((item for item in chapters if str(item.get('id')) == str(chapter)), None)
    if not info or info.get('start_page') is None or info.get('end_page') is None:
        return []
    return list(range(int(info['start_page']), int(info['end_page']) + 1))


def _split_additions(before, after):
    additions = []
    index = 0
    for item in after:
        if index < len(before) and item == before[index]:
            index += 1
        else:
            additions.append(item)
    if index == len(before):
        return additions
    remaining_before = list(before)
    reordered_additions = []
    for item in after:
        if item in remaining_before:
            remaining_before.remove(item)
        else:
            reordered_additions.append(item)
    if not remaining_before:
        return reordered_additions
    return None


def _accepted_pages(book, pages, overrides):
    from gate_check import accepted_hashes
    latest = accepted_hashes(book)[0]
    for page in pages:
        if page in overrides:
            item = overrides[page]
            yield page, item['sha'], item['data']
            continue
        name = f'page_{page:03d}.json'
        page_sha = latest.get(name)
        text = text_for_sha(book, name, page_sha, audit_keys=(
            'normalization_before_json', 'normalization_after_json'))
        if text is None:
            continue
        try:
            yield page, page_sha, json.loads(text)
        except ValueError:
            continue


def _collect(book, parent_definitions, pages, overrides):
    referenced = set()
    page_refs = {}
    page_issues = {}
    found = {}
    for page, page_sha, data in _accepted_pages(book, pages, overrides):
        refs = page_refs.setdefault(page, set())
        page_issues[page] = ' '.join(str(x) for x in (data.get('metadata', {}).get('issues') or [])).lower()
        for paragraph in data.get('paragraphs') or []:
            if not isinstance(paragraph, dict):
                continue
            for marker in paragraph.get('markers') or []:
                anchor = marker.get('anchor') if isinstance(marker, dict) else None
                if isinstance(anchor, str):
                    referenced.add(anchor)
                    refs.add(anchor)
        for definition in data.get('notes_definitions') or []:
            anchor = definition.get('anchor') if isinstance(definition, dict) else None
            if isinstance(anchor, str):
                found.setdefault(anchor, []).append((page, page_sha, definition))
    existing = {item.get('anchor') for item in parent_definitions if isinstance(item, dict)}
    additions = []
    skipped = []
    for anchor in sorted(referenced - existing, key=_anchor_key):
        unique = []
        seen = set()
        for page, page_sha, definition in found.get(anchor, []):
            blob = _canonical(definition)
            if blob in seen:
                continue
            seen.add(blob)
            unique.append((page, page_sha, definition))
        if len(unique) > 1:
            anchored = [
                item for item in unique
                if anchor in page_refs.get(item[0], set()) and all(
                    anchor not in page_refs.get(other[0], set()) and (
                        item[2].get('anchor_page') == item[0]
                        or 'no matching marker' in page_issues.get(other[0], '')
                        or 'continuation' in page_issues.get(other[0], '')
                    )
                    for other in unique if other is not item
                )
            ]
            if len(anchored) == 1:
                unique = anchored
        if len(unique) != 1:
            skipped.append({'anchor': anchor, 'reason': 'ambiguous' if unique else 'absent_from_accepted_pages'})
            continue
        page, page_sha, definition = unique[0]
        additions.append({'page': page, 'page_sha256': page_sha, 'definition': definition})
    return additions, skipped


def _norm_alnum(text):
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', text or '').lower()


def _load_attempt_round(delivery, page, round_num):
    from marker_evidence import file_hash
    name = f'page_{page:03d}.json'
    attempt_name = f'page_{page:03d}_round_{round_num}'
    state = read_json(delivery / 'state.json', {})
    history = (state.get('attempts', {}).get(str(page), {}) or {}).get('history', [])
    event = next((h for h in history if h.get('round') == round_num), {})
    if event.get('model_role') == 'fallback':
        calls = event.get('calls') or []
        index = next((i for i, call in enumerate(calls) if call.get('state') == 'returned'
                      and call.get('provider') == event.get('provider')
                      and call.get('model') == event.get('model')), None)
        if index is None or index < 1:
            return None
        attempt_name += f'_fallback_{index}'
    att_book = delivery / 'attempts' / attempt_name / 'book'
    body_path = att_book / 'ai_convert/edits/body' / name
    audit_path = att_book / 'ai_convert/worker_audit.jsonl'
    if not body_path.is_file() or not audit_path.is_file():
        return None
    sha = file_hash(body_path)
    if not sha:
        return None
    rows = []
    for line in audit_path.read_text(encoding='utf-8').splitlines():
        if name not in line or sha not in line or 'image_first_no_ocr_v1' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (row.get('body_hashes') or {}).get(name) == sha and row.get('input_policy') == 'image_first_no_ocr_v1':
            rows.append(row)
    if not rows:
        return None
    text = body_path.read_text(encoding='utf-8')
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return {'round': round_num, 'sha': sha, 'text': text, 'data': data, 'row': rows[-1]}


def _reconcile_attempts(book, chapter):
    book = Path(book)
    delivery = book.parent.parent
    state_path = delivery / 'state.json'
    if not delivery.name.startswith('chapter_') or not state_path.is_file():
        return []
    state = read_json(state_path, {}) or {}
    attempts_state = state.get('attempts')
    if not isinstance(attempts_state, dict) or not attempts_state:
        return []
    from bounded_chapter import (
        _anchors, _defined, authorized_fallback_page, blocks, chapter_checks,
        continuity_regressed, independent_vision_page, supplies_missing_bottom_definitions,
    )
    from gate_check import accepted_hashes
    from marker_evidence import file_hash
    from native_text_evidence import check_changes
    import summary_normalization
    latest_body, latest_notes = accepted_hashes(book)
    notes_name = f'chapter_{chapter}.json'
    parent_notes_text = text_for_sha(book, notes_name, latest_notes.get(str(chapter)), notes=True, audit_keys=(
        'notes_before_json', 'notes_after_json'))
    defined_in_notes = set()
    if parent_notes_text:
        try:
            defined_in_notes = {
                d.get('anchor') for d in (json.loads(parent_notes_text).get('definitions') or [])
                if isinstance(d, dict) and isinstance(d.get('anchor'), str)
            }
        except ValueError:
            pass
    chapter_Clean = None
    reconciled = []
    for page in _chapter_pages(book, chapter):
        budget = attempts_state.get(str(page)) or {}
        history = budget.get('history') or []
        if not history:
            continue
        rounds = {r: att for r in (1, 2, 3) if (att := _load_attempt_round(delivery, page, r))}
        if not rounds:
            continue
        selected_rounds = [h.get('round') for h in history if h.get('state') == 'selected' and h.get('round') in rounds]
        if not selected_rounds:
            continue
        chosen = rounds[selected_rounds[0]]
        regressed = False
        for r in selected_rounds[1:]:
            cand = rounds[r]
            if continuity_regressed(chosen['data'], cand['data']):
                regressed = True
            else:
                chosen = cand
        missing_anchors = (_anchors(chosen['data']) - _defined(chosen['data'])) - defined_in_notes
        supplied = False
        for h in history:
            r = h.get('round')
            if h.get('state') != 'retained_previous' or r not in rounds:
                continue
            cand = rounds[r]
            if continuity_regressed(chosen['data'], cand['data']):
                continue
            if missing_anchors and supplies_missing_bottom_definitions(chosen['data'], cand['data']):
                chosen = cand
                supplied = True
                missing_anchors = (_anchors(chosen['data']) - _defined(chosen['data'])) - defined_in_notes
            elif h.get('outcome') == 'native_text_contradiction':
                checks = check_changes(book, page, chosen['data'], cand['data'], {}, {})
                if not any(c.get('status') == 'contradiction' for c in checks):
                    chosen_p = chosen['data'].get('paragraphs') or []
                    cand_p = cand['data'].get('paragraphs') or []
                    if (chosen_p and cand_p and (
                            bool(chosen_p[0].get('continues_from_prev')) != bool(cand_p[0].get('continues_from_prev'))
                            or bool(chosen_p[-1].get('continues_to_next')) != bool(cand_p[-1].get('continues_to_next')))):
                        chosen = cand
                        supplied = True
        name = f'page_{page:03d}.json'
        cur_path = book / 'ai_convert/edits/body' / name
        if not cur_path.is_file():
            continue
        try:
            cur_data = json.loads(cur_path.read_text(encoding='utf-8'))
            norm_chosen = (summary_normalization.normalized(chosen['data'])
                           if chosen['data'].get('paragraphs') else chosen['data'])
        except ValueError:
            continue
        cur_sha = file_hash(cur_path)
        unverified_diverged = (
            not independent_vision_page(book, page)
            and not authorized_fallback_page(book, page)
            and (
                summary_normalization.decision(book, page).get('action') in {'diverged', 'unverified'}
                or summary_normalization.normalized(cur_data) == norm_chosen
            )
        )
        clobbered_by_fallback = (budget.get('fallback_applied') == 'ocr_layout_cleaned'
                                 and cur_data.get('mode') == 'ocr_fallback')
        if not (clobbered_by_fallback or regressed or supplied or unverified_diverged):
            continue
        if (independent_vision_page(book, page)
                and cur_sha == latest_body.get(name)
                and cur_data in (chosen['data'], norm_chosen)):
            continue
        if chapter_Clean is None:
            chapter_Clean = not blocks(chapter_checks(book, str(chapter)))
        if chapter_Clean and (independent_vision_page(book, page) or authorized_fallback_page(book, page)):
            continue
        from bounded_convert import atomic_text
        atomic_text(cur_path, chosen['text'])
        row = copy.deepcopy(chosen['row'])
        row.pop('notes_sha256', None)
        with (book / 'ai_convert/worker_audit.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
        reconciled.append({'page': page, 'round': chosen['round'], 'sha': chosen['sha']})
    # OCR backfill used to overwrite successful notes-only vision pages.
    # Restore the last byte-bound, previously accepted vision notes snapshot.
    # Later page-local definitions can then use the normal adoption checks.
    if any(b.get('fallback_applied') == 'ocr_layout_cleaned' for b in attempts_state.values()):
        audit = book / 'ai_convert/worker_audit.jsonl'
        rows = [json.loads(line) for line in audit.read_text().splitlines() if line.strip()]
        notes_rows = [row for row in rows if row.get('notes_sha256') and str(row.get('chapter')) == str(chapter)]
        if (notes_rows and not (delivery / 'recovery-before-notes.json').exists()
                and any(row.get('input_policy') == 'ocr_fallback_authorized_v1' for row in notes_rows)):
            accepted = accepted_hashes(book)[0]
            for row in reversed(notes_rows):
                if row.get('input_policy') != 'image_first_no_ocr_v1':
                    continue
                text = text_for_sha(book, notes_name, row['notes_sha256'], notes=True)
                if text is None:
                    continue
                original = json.loads(text).get('definitions') or []
                if not original:
                    continue
                # Replaying the original row must not regress any body page.
                if any(accepted.get(n) != h for n, h in (row.get('body_hashes') or {}).items()):
                    continue
                from bounded_convert import atomic_text
                target = book / 'ai_convert/edits/notes' / notes_name
                backup = delivery / 'recovery-before-notes.json'
                if not backup.exists():
                    atomic_text(backup, target.read_text())
                atomic_text(target, text)
                with audit.open('a', encoding='utf-8') as handle:
                    handle.write(json.dumps(row, ensure_ascii=False) + '\n')
                break
    return reconciled


def _continuation_steps(book, chapter, parent, parent_text, current_definitions, pages, overrides):
    from note_continuation import valid_receipt as valid_continuation
    accepted_map = {page: data for page, _, data in _accepted_pages(book, pages, overrides)}
    raw_pages_map = {}
    for raw_cand in (Path(book) / 'raw_pages.json', Path(book).parent.parent.parent.parent / 'raw_pages.json'):
        if raw_cand.is_file():
            raw_obj = read_json(raw_cand, {}) or {}
            for p_entry in (raw_obj.get('pages') if isinstance(raw_obj, dict) else raw_obj) or []:
                if isinstance(p_entry, dict) and isinstance(p_entry.get('bookPage'), int):
                    raw_pages_map.setdefault(p_entry['bookPage'], str(p_entry.get('markdown') or ''))
    cur_by_anchor = {
        d.get('anchor'): d for d in current_definitions
        if isinstance(d, dict) and isinstance(d.get('anchor'), str)
    }
    working = copy.deepcopy(parent)
    working_text = parent_text
    rows = []
    normalized_current = copy.deepcopy(current_definitions)
    norm_by_anchor = {
        d.get('anchor'): d for d in normalized_current
        if isinstance(d, dict) and isinstance(d.get('anchor'), str)
    }
    for d in working.get('definitions') or []:
        if not isinstance(d, dict):
            continue
        anchor = d.get('anchor')
        cd = cur_by_anchor.get(anchor)
        if not cd or cd == d:
            continue
        sp = d.get('source_page')
        next_page = sp + 1 if isinstance(sp, int) else None
        if not next_page or next_page not in accepted_map:
            continue
        if ({k: v for k, v in cd.items() if k not in ('text', 'continued_on_page') and v is not None}
                != {k: v for k, v in d.items() if k not in ('text', 'continued_on_page') and v is not None}):
            continue
        if cd.get('continued_on_page') not in (None, next_page):
            continue
        prefix = (d['text'][:-1] if d.get('text', '').endswith('-') else d.get('text', '') + ' ')
        if not isinstance(cd.get('text'), str) or not cd['text'].startswith(prefix):
            continue
        tail = cd['text'][len(prefix):]
        next_data = accepted_map[next_page]
        next_refs = {
            m.get('anchor')
            for p in (next_data.get('paragraphs') or []) if isinstance(p, dict)
            for m in (p.get('markers') or []) if isinstance(m, dict) and isinstance(m.get('anchor'), str)
        }
        unreferenced_defs = [
            f"{nd.get('displayed_number', '')}. {nd.get('text', '')} {nd.get('text', '')}"
            for nd in (next_data.get('notes_definitions') or [])
            if isinstance(nd, dict) and (nd.get('anchor') not in next_refs or nd.get('anchor_page') is None)
        ]
        issues_blob = ' '.join(
            [str(x) for x in (next_data.get('metadata', {}).get('issues') or [])]
            + unreferenced_defs
            + ([raw_pages_map[next_page]] if next_page in raw_pages_map else [])
        )
        if len(_norm_alnum(tail)) < 15 or _norm_alnum(tail) not in _norm_alnum(issues_blob):
            continue
        img_sp = Path(book) / f'ai_convert/page_images/page_{sp:03d}.png'
        img_next = Path(book) / f'ai_convert/page_images/page_{next_page:03d}.png'
        if not img_sp.is_file() or not img_next.is_file():
            continue
        d['text'] = prefix + tail
        d['continued_on_page'] = next_page
        if anchor in norm_by_anchor:
            norm_by_anchor[anchor]['continued_on_page'] = next_page
        after_step = _dumps(working)
        review = {
            'chapter': str(chapter),
            'anchor': anchor,
            'source_page': sp,
            'continued_on_page': next_page,
            'continuation': tail,
            'status': 'source_checked_not_yet_applied',
            'basis': f'page_{next_page:03d}.json metadata.issues cross-page continuation',
        }
        row = {
            'task': 'source_checked_note_continuation',
            'status': 'repaired',
            'chapter': str(chapter),
            'notes_before_json': working_text,
            'notes_after_json': after_step,
            'notes_sha256': _sha(after_step),
            'source_review': review,
            'image_hashes': {
                str(sp): hashlib.sha256(img_sp.read_bytes()).hexdigest(),
                str(next_page): hashlib.sha256(img_next.read_bytes()).hexdigest(),
            },
        }
        if not valid_continuation(row, _sha(working_text), book):
            continue
        rows.append(row)
        working_text = after_step
    return working, working_text, _sha(working_text), rows, normalized_current


def _note_decision(book, chapter, overrides=None):
    book = Path(book)
    path = book / f'ai_convert/edits/notes/chapter_{chapter}.json'
    if not path.is_file():
        return {'action': 'unchanged', 'reason': 'no_notes_file', 'added': [], 'skipped': []}
    from gate_check import accepted_hashes
    latest_notes = accepted_hashes(book)[1]
    parent_sha = latest_notes.get(str(chapter))
    parent_text = text_for_sha(book, path.name, parent_sha, notes=True, audit_keys=(
        'notes_before_json', 'notes_after_json'))
    if parent_text is None:
        return {'action': 'unchanged', 'reason': 'no_accepted_notes', 'added': [], 'skipped': []}
    try:
        parent = json.loads(parent_text)
        raw = path.read_bytes()
        current_text = raw.decode('utf-8')
        current = json.loads(current_text)
    except (UnicodeError, ValueError):
        return {'action': 'refused', 'reason': 'unreadable_notes', 'added': [], 'skipped': []}
    if hashlib.sha256(raw).hexdigest() != _sha(current_text):
        return {'action': 'refused', 'reason': 'notes_newline_translation', 'added': [], 'skipped': []}
    if not isinstance(parent.get('definitions'), list):
        return {'action': 'refused', 'reason': 'notes_definitions_not_a_list', 'added': [], 'skipped': []}
    if not isinstance(current.get('definitions'), list):
        return {'action': 'refused', 'reason': 'current_definitions_not_a_list', 'added': [], 'skipped': []}
    pages = _chapter_pages(book, chapter)
    parent_definitions = list(parent.get('definitions') or [])
    additions, skipped = _collect(book, parent_definitions, pages, overrides or {})
    adopted_parent = copy.deepcopy(parent)
    adopted_parent['definitions'] = parent_definitions + [item['definition'] for item in additions]
    adopted_text = parent_text if not additions else _dumps(adopted_parent)
    adopted_sha = parent_sha if not additions else _sha(adopted_text)
    rows = []
    if additions:
        from note_adoption import valid_receipt
        adopt_row = {'task': 'adopted_page_definitions', 'input_policy': 'adopted_page_definitions_v1',
            'status': 'repaired', 'chapter': str(chapter), 'notes_before_json': parent_text,
            'notes_after_json': adopted_text, 'notes_sha256': adopted_sha, 'adopted': additions}
        body, _ = accepted_hashes(book)
        if overrides:
            body = dict(body)
            body.update({f'page_{page:03d}.json': item['sha'] for page, item in overrides.items()})

        def page_text(name, page_sha):
            for page, item in (overrides or {}).items():
                if name == f'page_{page:03d}.json' and item['sha'] == page_sha:
                    return item['text']
            return None

        if not valid_receipt(adopt_row, parent_sha, book, body, page_text=page_text if overrides else None):
            return {'action': 'refused', 'reason': 'receipt_would_not_validate', 'added': [], 'skipped': skipped}
        rows.append(adopt_row)
    expected, after_text, _, cont_rows, current_defs = _continuation_steps(
        book, chapter, adopted_parent, adopted_text, current['definitions'], pages, overrides or {})
    rows.extend(cont_rows)
    expected_by_anchor = {
        d.get('anchor'): d for d in (expected.get('definitions') or [])
        if isinstance(d, dict) and isinstance(d.get('anchor'), str)
    }
    base_anchors = {d.get('anchor') for d in parent_definitions if isinstance(d, dict)}
    base_expected = [expected_by_anchor.get(d.get('anchor'), d) for d in parent_definitions if isinstance(d, dict)]
    added_expected = {
        item['definition']['anchor']: expected_by_anchor.get(item['definition']['anchor'], item['definition'])
        for item in additions
    }
    current_sha = hashlib.sha256(raw).hexdigest()
    present = _split_additions(base_expected, current_defs)
    allowed = {_canonical(defn) for defn in added_expected.values()}
    if present is None:
        reason = 'definitions_removed_or_modified'
    else:
        bad = []
        for item in present:
            anchor = item.get('anchor') if isinstance(item, dict) else None
            target = added_expected.get(anchor)
            if _canonical(item) in allowed:
                continue
            if (target and ({k: v for k, v in item.items() if k != 'text' and v is not None}
                    == {k: v for k, v in target.items() if k != 'text' and v is not None})
                    and _norm_alnum(item.get('text')) == _norm_alnum(target.get('text'))):
                continue
            bad.append(anchor)
        reason = 'safe' if not bad else 'non_verbatim:' + ','.join(str(anchor) for anchor in bad)
    if not rows and current_sha == parent_sha:
        return {'action': 'unchanged', 'reason': 'already_bound', 'added': [], 'skipped': skipped, 'path': path}
    if not rows and reason == 'safe':
        from note_adoption import without_issues
        if without_issues(current) == without_issues(parent):
            return {'action': 'unchanged', 'reason': 'issues_overlay', 'added': [], 'skipped': skipped, 'path': path}
        return {'action': 'restore', 'reason': 'restore_accepted_notes', 'added': [], 'skipped': skipped,
            'path': path, 'after_text': parent_text}
    if reason != 'safe':
        return {'action': 'refused', 'reason': reason, 'added': [], 'skipped': skipped, 'path': path}
    disk_expected = copy.deepcopy(expected)
    if 'issues' in current:
        disk_expected['issues'] = current['issues']
    if current == expected and len(rows) == 1 and rows[0].get('task') == 'adopted_page_definitions':
        rows[0]['notes_after_json'] = current_text
        rows[0]['notes_sha256'] = _sha(current_text)
    disk_text = current_text if current == disk_expected else _dumps(disk_expected)
    action = 'bind' if current == disk_expected else 'rewrite'
    reason_label = 'verbatim_page_definitions' if additions else 'source_checked_note_continuation'
    return {'action': action, 'reason': reason_label, 'added': [item['definition']['anchor'] for item in additions],
        'skipped': skipped, 'path': path, 'after_text': disk_text, 'row': rows[-1], 'rows': rows}


def _summary_overrides(book, pages):
    import summary_normalization
    overrides = {}
    described = []
    for page in pages:
        item = summary_normalization.decision(book, page)
        described.append({k: item[k] for k in ('page', 'action')})
        if item['action'] in {'rewrite', 'bind'}:
            overrides[page] = {'sha': _sha(item['after_text']), 'text': item['after_text'],
                'data': json.loads(item['after_text'])}
    return described, overrides


def plan(book, chapter):
    pages = _chapter_pages(book, chapter)
    summaries, overrides = _summary_overrides(book, pages)
    notes = _note_decision(book, chapter, overrides)
    return {'summaries': summaries, 'notes': {k: notes[k] for k in ('action', 'reason', 'added', 'skipped')}}


def _reconcile_notes_attempts(book, chapter):
    """Merge byte-bound notes definitions lost to parallel attempt overwrites.

    Only uses snapshots whose exact sha256 was already accepted in
    worker_audit.jsonl for this chapter. Emits a merged_notes_attempts_v1
    receipt validated by note_adoption.valid_merge_receipt before writing.
    """
    book = Path(book)
    notes_name = f'chapter_{chapter}.json'
    notes_path = book / 'ai_convert/edits/notes' / notes_name
    audit_path = book / 'ai_convert/worker_audit.jsonl'
    if not notes_path.is_file() or not audit_path.is_file():
        return False
    from gate_check import BODY_PROVENANCE_TASKS, accepted_hashes
    from note_adoption import valid_merge_receipt
    _, latest_notes = accepted_hashes(book)
    parent_sha = latest_notes.get(str(chapter))
    if not parent_sha:
        return False
    parent_text = text_for_sha(book, notes_name, parent_sha, notes=True, audit_keys=(
        'notes_before_json', 'notes_after_json'))
    if parent_text is None:
        return False
    try:
        parent_data = json.loads(parent_text)
        parent_defs = list(parent_data.get('definitions') or [])
    except ValueError:
        return False

    latest_sha_by_page = {}
    seen_shas = set()
    removed_anchors = set()
    rekeyed = False
    for line in audit_path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if str(row.get('chapter')) != str(chapter):
            continue
        sha = row.get('notes_sha256')
        if not isinstance(sha, str) or not sha:
            continue
        task = row.get('task')
        if task == 'source_checked_edit':
            sr = row.get('source_review') or {}
            if sr.get('type') == 'remove_definition' and isinstance(sr.get('anchor'), str):
                removed_anchors.add(sr['anchor'])
            elif sr.get('type') == 'rekey_section_notes':
                rekeyed = True
        if (task in BODY_PROVENANCE_TASKS | {'notes'} and row.get('status') in ('ok', 'repaired')) or task in {
                'merged_notes_attempts', 'adopted_page_definitions',
                'source_checked_note_continuation', 'source_checked_edit'}:
            seen_shas.add(sha)
        if task in BODY_PROVENANCE_TASKS | {'notes'} and row.get('status') in ('ok', 'repaired'):
            for p in row.get('pages') or []:
                try:
                    latest_sha_by_page[int(p)] = sha
                except (TypeError, ValueError):
                    pass
    if rekeyed or len(latest_sha_by_page) < 2:
        return False

    existing_anchors = {d.get('anchor') for d in parent_defs if isinstance(d, dict) and isinstance(d.get('anchor'), str)}
    parent_source_pages = {d.get('source_page') for d in parent_defs if isinstance(d, dict) and isinstance(d.get('source_page'), int)}
    recovered_by_anchor = {}
    used_sources = []
    used_source_set = set()
    merged_issues = list(parent_data.get('issues') or [])

    for page_num in sorted(latest_sha_by_page):
        sha = latest_sha_by_page[page_num]
        if sha == parent_sha or page_num in parent_source_pages:
            continue
        snap_text = text_for_sha(book, notes_name, sha, notes=True, audit_keys=(
            'notes_before_json', 'notes_after_json'))
        if snap_text is None:
            continue
        try:
            snap_data = json.loads(snap_text)
        except ValueError:
            continue
        snap_defs = snap_data.get('definitions') or []
        added_here = False
        for d in snap_defs:
            if not isinstance(d, dict):
                continue
            sp = d.get('source_page')
            if isinstance(sp, int) and sp != page_num:
                continue
            anchor = d.get('anchor')
            if not isinstance(anchor, str) or anchor in existing_anchors or anchor in removed_anchors:
                continue
            recovered_by_anchor[anchor] = d
            added_here = True
        if added_here:
            if sha not in used_source_set:
                used_source_set.add(sha)
                used_sources.append({'sha256': sha})
            for iss in snap_data.get('issues') or []:
                if isinstance(iss, str) and iss not in merged_issues:
                    merged_issues.append(iss)

    if not recovered_by_anchor:
        return False

    merged_defs = parent_defs + list(recovered_by_anchor.values())
    merged_defs.sort(key=lambda d: (
        int(d.get('source_page')) if isinstance(d.get('source_page'), int) else 10**9,
        _anchor_key(d.get('anchor')),
    ))
    merged_data = copy.deepcopy(parent_data)
    merged_data['definitions'] = merged_defs
    if merged_issues or 'issues' in parent_data:
        merged_data['issues'] = merged_issues
    after_text = _dumps(merged_data)
    row = {
        'task': 'merged_notes_attempts',
        'input_policy': 'merged_notes_attempts_v1',
        'status': 'repaired',
        'chapter': str(chapter),
        'notes_before_json': parent_text,
        'notes_after_json': after_text,
        'notes_sha256': _sha(after_text),
        'sources': used_sources,
    }
    if not valid_merge_receipt(row, parent_sha, book, seen_shas):
        return False
    from bounded_convert import atomic_text
    atomic_text(notes_path, after_text)
    with audit_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    return True


_PAGE_CONT_ISSUE_RE = re.compile(
    r'^\s*page\s+(\d+)\s*[:\-–—]?\s*unnumbered\s+continuation[^:]*:\s*(.+)$',
    re.I | re.S,
)


def _auto_join_notes_continuations(book, chapter):
    """Auto-join cross-page truncated definitions in edits/notes/chapter_NNN.json
    using page-tagged 'unnumbered continuation' entries recorded in notes issues[]
    (or edits/body/page_{N+1}.json metadata.issues), emitting verified
    source_checked_note_continuation receipts."""
    book = Path(book)
    notes_path = book / f'ai_convert/edits/notes/chapter_{chapter}.json'
    audit_path = book / 'ai_convert/worker_audit.jsonl'
    if not notes_path.is_file() or not audit_path.is_file():
        return 0
    from gate_check import accepted_hashes
    from note_continuation import valid_receipt as valid_continuation
    latest_notes = accepted_hashes(book)[1]
    parent_sha = latest_notes.get(str(chapter))
    if not parent_sha:
        return 0
    try:
        raw_bytes = notes_path.read_bytes()
        working_text = raw_bytes.decode('utf-8')
        if _sha(working_text) != parent_sha:
            return 0
        working = json.loads(working_text)
    except (OSError, UnicodeError, ValueError):
        return 0
    defs = working.get('definitions')
    if not isinstance(defs, list) or not defs:
        return 0

    cont_by_page = {}
    for iss in working.get('issues') or []:
        if not isinstance(iss, str):
            continue
        m = _PAGE_CONT_ISSUE_RE.match(iss)
        if m:
            pno = int(m.group(1))
            tail = m.group(2).strip()
            if tail:
                cont_by_page.setdefault(pno, []).append(tail)

    # Also check edits/body/page_{sp+1}.json metadata.issues if present
    source_pages = {d.get('source_page') for d in defs if isinstance(d, dict) and isinstance(d.get('source_page'), int)}
    for sp in sorted(source_pages):
        nxt_p = sp + 1
        if nxt_p in cont_by_page:
            continue
        bp = book / f'ai_convert/edits/body/page_{nxt_p:03d}.json'
        if not bp.is_file():
            continue
        try:
            bdata = json.loads(bp.read_text(encoding='utf-8'))
        except Exception:
            continue
        for iss in (bdata.get('metadata') or {}).get('issues') or []:
            if not isinstance(iss, str):
                continue
            m = re.match(r'^\s*(?:page\s+\d+\s*[:\-–—]?\s*)?unnumbered\s+continuation[^:]*:\s*(.+)$', iss, re.I | re.S)
            if m and m.group(1).strip():
                cont_by_page.setdefault(nxt_p, []).append(m.group(1).strip())

    if not cont_by_page:
        return 0

    # Identify last definition index per source_page
    last_idx_by_page = {}
    for idx, d in enumerate(defs):
        if isinstance(d, dict) and isinstance(d.get('source_page'), int):
            last_idx_by_page[d['source_page']] = idx

    rows = []
    for sp in sorted(last_idx_by_page):
        idx = last_idx_by_page[sp]
        d = defs[idx]
        if d.get('continued_on_page') is not None:
            continue
        nxt_p = sp + 1
        tails = cont_by_page.get(nxt_p) or []
        if len(tails) != 1:
            continue
        tail = tails[0]
        raw_text = str(d.get('text') or '')
        cur_text = raw_text.rstrip()
        if not cur_text or cur_text[-1] in '.!?"\')»…]':
            continue
        img_sp = book / f'ai_convert/page_images/page_{sp:03d}.png'
        img_nxt = book / f'ai_convert/page_images/page_{nxt_p:03d}.png'
        if not img_sp.is_file() or not img_nxt.is_file():
            continue
        d['text'] = (raw_text[:-1] if raw_text.endswith('-') else raw_text + ' ') + tail
        d['continued_on_page'] = nxt_p
        after_text = _dumps(working)
        review = {
            'chapter': str(chapter),
            'anchor': d.get('anchor'),
            'source_page': sp,
            'continued_on_page': nxt_p,
            'continuation': tail,
            'status': 'source_checked_not_yet_applied',
            'basis': f'auto-joined page {nxt_p} unnumbered continuation recorded by notes worker',
        }
        row = {
            'task': 'source_checked_note_continuation',
            'status': 'repaired',
            'chapter': str(chapter),
            'notes_before_json': working_text,
            'notes_after_json': after_text,
            'notes_sha256': _sha(after_text),
            'source_review': review,
            'image_hashes': {
                str(sp): hashlib.sha256(img_sp.read_bytes()).hexdigest(),
                str(nxt_p): hashlib.sha256(img_nxt.read_bytes()).hexdigest(),
            },
        }
        if not valid_continuation(row, _sha(working_text), book):
            # Roll back in-memory mutation if receipt fails
            working = json.loads(working_text)
            defs = working['definitions']
            continue
        rows.append(row)
        working_text = after_text

    if not rows:
        return 0
    from bounded_convert import atomic_text
    atomic_text(notes_path, working_text)
    with audit_path.open('a', encoding='utf-8') as handle:
        for r in rows:
            handle.write(json.dumps(r, ensure_ascii=False) + '\n')
    return len(rows)


def apply(book, chapter):
    import summary_normalization
    _reconcile_attempts(book, chapter)
    _reconcile_notes_attempts(book, chapter)
    _auto_join_notes_continuations(book, chapter)
    pages = _chapter_pages(book, chapter)
    summaries = []
    for page in pages:
        item = summary_normalization.decision(book, page)
        if summary_normalization.commit(item):
            summaries.append({'page': page, 'action': item['action']})
        else:
            summaries.append({'page': page, 'action': item['action']})
    notes = _note_decision(book, chapter)
    if notes['action'] in {'rewrite', 'bind', 'restore'}:
        if notes['action'] in {'rewrite', 'restore'}:
            from bounded_convert import atomic_text
            atomic_text(notes['path'], notes['after_text'])
        if notes['action'] != 'restore':
            rows = notes.get('rows') or ([notes['row']] if 'row' in notes else [])
            with (Path(book) / 'ai_convert/worker_audit.jsonl').open('a', encoding='utf-8') as handle:
                for r in rows:
                    handle.write(json.dumps(r, ensure_ascii=False) + '\n')
    return {'summaries': summaries, 'notes': {k: notes[k] for k in ('action', 'reason', 'added', 'skipped')}}


def apply_locked(book, chapter):
    book = Path(book)
    delivery = book.parent.parent
    if not delivery.name.startswith('chapter_'):
        return apply(book, chapter)
    with (delivery / '.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('chapter lock held') from exc
        return apply(book, chapter)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('book')
    parser.add_argument('--chapter', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = apply_locked(args.book, args.chapter) if args.apply else plan(args.book, args.chapter)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    raise SystemExit(main())
