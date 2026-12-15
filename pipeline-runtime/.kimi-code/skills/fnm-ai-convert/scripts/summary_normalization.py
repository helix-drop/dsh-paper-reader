"""Deterministic paragraph-summary correction, preserving model content bytes."""
import copy, hashlib, json
from pathlib import Path

def normalized(data):
    result = copy.deepcopy(data)
    paragraphs = result.get('paragraphs')
    if not isinstance(paragraphs, list) or not paragraphs:
        raise ValueError('no_paragraphs')
    incoming = bool(paragraphs[0].get('continues_from_prev'))
    outgoing = bool(paragraphs[-1].get('continues_to_next'))
    complete = len(paragraphs) - int(incoming) - int(outgoing)
    if len(paragraphs) == 1 and incoming and outgoing:
        complete = 0
    result['paragraph_summary'] = {'continues_from_prev': incoming,
        'continues_to_next': outgoing, 'complete_paragraph_count': complete}
    return result

def _with_boundary_flags(before_data, after_data):
    result = copy.deepcopy(before_data)
    if not isinstance(result, dict) or not isinstance(after_data, dict):
        return normalized(result)
    bp = result.get('paragraphs')
    ap = after_data.get('paragraphs')
    if isinstance(bp, list) and isinstance(ap, list) and bp and len(bp) == len(ap):
        if all(isinstance(b, dict) and isinstance(a, dict)
               and b.get('text') == a.get('text') and b.get('markers') == a.get('markers')
               for b, a in zip(bp, ap)):
            for b, a in zip(bp, ap):
                for key in ('pid', 'kind', 'continues_from_prev', 'continues_to_next'):
                    if key in a:
                        b[key] = copy.deepcopy(a[key])
    if isinstance(after_data.get('regions'), list):
        result['regions'] = copy.deepcopy(after_data['regions'])
    if isinstance(result.get('metadata'), dict) and isinstance(after_data.get('metadata'), dict):
        for key in ('issues', 'header_removed', 'footer_removed'):
            if key in after_data['metadata']:
                result['metadata'][key] = copy.deepcopy(after_data['metadata'][key])
    before_defs = result.get('notes_definitions')
    after_defs = after_data.get('notes_definitions')
    if isinstance(before_defs, list) and isinstance(after_defs, list):
        if all(item in before_defs for item in after_defs):
            result['notes_definitions'] = copy.deepcopy(after_defs)
    return normalized(result)

def valid_receipt(row, known, name):
    try:
        before = row['normalization_before_json']
        after = row['normalization_after_json']
        parent = hashlib.sha256(before.encode()).hexdigest()
        sha = hashlib.sha256(after.encode()).hexdigest()
        before_obj = json.loads(before)
        after_obj = json.loads(after)
        return (parent in known and parent == row['parent_body_sha256']
            and sha == row.get('body_hashes', {}).get(name)
            and after_obj in (normalized(before_obj), _with_boundary_flags(before_obj, after_obj)))
    except (KeyError, TypeError, ValueError):
        return False

def _dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def decision(book, page):
    """Describe a summary bind or rewrite. Does not write.

    The parent is only the latest accepted hash. An older attempt hash is
    not a parent, so a repair cannot roll the page back.
    """
    book = Path(book)
    name = f'page_{page:03d}.json'
    path = book / 'ai_convert/edits/body' / name
    if not path.is_file():
        return {'page': page, 'action': 'missing'}
    raw = path.read_bytes()
    current_sha = hashlib.sha256(raw).hexdigest()
    try:
        current_text = raw.decode('utf-8')
    except UnicodeError:
        return {'page': page, 'action': 'unverified'}
    if hashlib.sha256(current_text.encode()).hexdigest() != current_sha:
        return {'page': page, 'action': 'unverified'}
    from gate_check import accepted_hashes
    parent_sha = accepted_hashes(book)[0].get(name)
    if not parent_sha:
        return {'page': page, 'action': 'unverified'}
    from provenance_bytes import text_for_sha
    parent_text = current_text if current_sha == parent_sha else text_for_sha(
        book, name, parent_sha, audit_keys=('normalization_before_json', 'normalization_after_json'))
    if parent_text is None:
        return {'page': page, 'action': 'unverified'}
    try:
        parent_data = json.loads(parent_text)
        fixed = normalized(parent_data)
        current_data = json.loads(current_text)
        boundary_fixed = _with_boundary_flags(parent_data, current_data)
    except (ValueError, TypeError):
        return {'page': page, 'action': 'unverified'}
    if current_sha == parent_sha or current_data == parent_data:
        if fixed == parent_data:
            return {'page': page, 'action': 'unchanged'}
        action = 'rewrite'
        after_text = _dumps(fixed)
    elif current_data in (fixed, boundary_fixed):
        action = 'bind'
        after_text = current_text
    elif normalized(current_data) == boundary_fixed:
        action = 'rewrite'
        after_text = _dumps(boundary_fixed)
    else:
        return {'page': page, 'action': 'diverged'}
    row = {'task': 'deterministic_summary_normalization', 'page': page,
        'input_policy': 'deterministic_summary_v1',
        'parent_body_sha256': hashlib.sha256(parent_text.encode()).hexdigest(),
        'body_hashes': {name: hashlib.sha256(after_text.encode()).hexdigest()},
        'normalization_before_json': parent_text, 'normalization_after_json': after_text}
    if not valid_receipt(row, {parent_sha}, name):
        return {'page': page, 'action': 'unverified'}
    return {'page': page, 'action': action, 'name': name, 'after_text': after_text,
        'row': row, 'path': path}


def commit(item):
    if item.get('action') not in {'rewrite', 'bind'}:
        return False
    if item['action'] == 'rewrite':
        from bounded_convert import atomic_text
        atomic_text(item['path'], item['after_text'])
    audit = item['path'].parents[2] / 'worker_audit.jsonl'
    with audit.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(item['row'], ensure_ascii=False) + '\n')
    return True


def repair_page(book, page):
    item = decision(book, page)
    if item['action'] == 'unverified':
        return 'unverified'
    if not commit(item):
        return item['action']
    return item['action']


def correct(book, page):
    result = repair_page(book, page)
    if result == 'unverified':
        raise ValueError('unverified_parent_input')
    return result in {'rewrite', 'bind'}
