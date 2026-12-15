"""Bind note definitions copied verbatim from an accepted page record.

The receipt task is adopted_page_definitions, not notes. A notes task would
replace the accepted notes hash without checking the definition bytes.
A notes file may also carry an issues list. That list is the existing waiver
channel (similarity_waived, note_gap_waived, source_marker_missing). It is
not part of the definition receipt, and it cannot change a definition.
"""
import copy
import hashlib
import json

from provenance_bytes import text_for_sha


def without_issues(value):
    result = copy.deepcopy(value)
    if isinstance(result, dict):
        result.pop('issues', None)
    return result


def matches_verified_notes(book, chapter, accepted_sha):
    from pathlib import Path
    path = Path(book) / f'ai_convert/edits/notes/chapter_{chapter}.json'
    try:
        current = json.loads(path.read_text(encoding='utf-8'))
        text = text_for_sha(book, path.name, accepted_sha, notes=True, audit_keys=(
            'notes_before_json', 'notes_after_json'))
        if text is None:
            return False
        return without_issues(current) == without_issues(json.loads(text))
    except (OSError, UnicodeError, ValueError, TypeError):
        return False


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def valid_receipt(row, previous, book, accepted_body, page_text=None):
    try:
        if row.get('task') != 'adopted_page_definitions':
            return False
        if row.get('input_policy') != 'adopted_page_definitions_v1':
            return False
        before = row['notes_before_json']
        after = row['notes_after_json']
        adopted = row['adopted']
        before_data = json.loads(before)
        after_data = json.loads(after)
        if previous is None:
            if not (
                isinstance(before_data, dict)
                and before_data.get('definitions') == []
                and before_data.get('schema_version') == 2
                and str(before_data.get('chapter_id') or '') == str(row.get('chapter') or '')
                and set(before_data.keys()) <= {'schema_version', 'chapter_id', 'definitions'}
            ):
                return False
        elif _sha(before) != previous:
            return False
        if not adopted or _sha(after) != row['notes_sha256']:
            return False
        if {k: v for k, v in before_data.items() if k != 'definitions'} != {
                k: v for k, v in after_data.items() if k != 'definitions'}:
            return False
        added = [item['definition'] for item in adopted]
        if list(before_data.get('definitions') or []) + added != list(after_data.get('definitions') or []):
            return False
        seen = set()
        for item in adopted:
            anchor = item['definition'].get('anchor')
            if not isinstance(anchor, str) or anchor in seen:
                return False
            seen.add(anchor)
            if any(d.get('anchor') == anchor for d in before_data.get('definitions') or []):
                return False
            page = int(item['page'])
            name = f'page_{page:03d}.json'
            page_sha = item['page_sha256']
            if page_sha != (accepted_body or {}).get(name):
                return False
            text = page_text(name, page_sha) if page_text else None
            if text is None:
                text = text_for_sha(book, name, page_sha, audit_keys=(
                    'normalization_before_json', 'normalization_after_json'))
            if text is None:
                return False
            definitions = json.loads(text).get('notes_definitions') or []
            if item['definition'] not in definitions:
                return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _canonical_def(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def valid_merge_receipt(row, previous, book, accepted_notes_shas):
    """Verify a byte-bound merge of previously accepted notes snapshots.

    Every definition in notes_after_json must appear verbatim in either
    notes_before_json or one of the listed source snapshots whose sha256 was
    already accepted in worker_audit.jsonl for this chapter.
    """
    try:
        if row.get('task') != 'merged_notes_attempts':
            return False
        if row.get('input_policy') != 'merged_notes_attempts_v1':
            return False
        chapter = str(row.get('chapter') or '')
        if not chapter:
            return False
        before = row['notes_before_json']
        after = row['notes_after_json']
        sources = row['sources']
        if not isinstance(sources, list) or not sources:
            return False
        if _sha(before) != previous or _sha(after) != row['notes_sha256']:
            return False
        before_data = json.loads(before)
        after_data = json.loads(after)
        if not isinstance(before_data.get('definitions'), list) or not isinstance(after_data.get('definitions'), list):
            return False
        if {k: v for k, v in before_data.items() if k not in ('definitions', 'issues')} != {
                k: v for k, v in after_data.items() if k not in ('definitions', 'issues')}:
            return False
        allowed_pool = {_canonical_def(d) for d in before_data['definitions'] if isinstance(d, dict)}
        notes_name = f'chapter_{chapter}.json'
        for src in sources:
            src_sha = src.get('sha256') if isinstance(src, dict) else None
            if not isinstance(src_sha, str) or src_sha not in (accepted_notes_shas or set()):
                return False
            src_text = text_for_sha(book, notes_name, src_sha, notes=True, audit_keys=(
                'notes_before_json', 'notes_after_json'))
            if src_text is None:
                return False
            src_data = json.loads(src_text)
            for d in src_data.get('definitions') or []:
                if isinstance(d, dict):
                    allowed_pool.add(_canonical_def(d))
        before_anchors = {d.get('anchor') for d in before_data['definitions']
                          if isinstance(d, dict) and isinstance(d.get('anchor'), str)}
        seen_anchors = set()
        for d in after_data['definitions']:
            if not isinstance(d, dict):
                return False
            anchor = d.get('anchor')
            if not isinstance(anchor, str) or anchor in seen_anchors:
                return False
            seen_anchors.add(anchor)
            if _canonical_def(d) not in allowed_pool:
                return False
        if not before_anchors <= seen_anchors:
            return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
