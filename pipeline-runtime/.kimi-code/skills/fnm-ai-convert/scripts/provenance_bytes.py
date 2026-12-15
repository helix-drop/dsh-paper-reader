"""Find the exact text whose sha256 is an accepted audit hash.

Attempt mirrors often hold a page under a later page's attempt directory.
A hash match is required, so a wider search does not accept other bytes.
"""
import hashlib
import json
from pathlib import Path

_FILE_CACHE = {}
_AUDIT_CACHE = {}


def _file_sha_and_text(path):
    try:
        st = path.stat()
    except OSError:
        return None, None
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _FILE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        raw = path.read_bytes()
        raw_sha = hashlib.sha256(raw).hexdigest()
        text = raw.decode('utf-8')
        if hashlib.sha256(text.encode()).hexdigest() != raw_sha:
            res = (None, None)
        else:
            res = (raw_sha, text)
    except (OSError, UnicodeError):
        res = (None, None)
    _FILE_CACHE[key] = res
    return res


def _audit_sha_map(audit_path):
    try:
        st = audit_path.stat()
    except OSError:
        return {}
    key = (str(audit_path), st.st_mtime_ns, st.st_size)
    cached = _AUDIT_CACHE.get(key)
    if cached is not None:
        return cached
    mapping = {}
    try:
        for line in audit_path.read_text(encoding='utf-8').splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            for k, value in row.items():
                if isinstance(value, str) and k.endswith('_json'):
                    sha = hashlib.sha256(value.encode()).hexdigest()
                    mapping.setdefault((k, sha), value)
    except OSError:
        return {}
    _AUDIT_CACHE[key] = mapping
    return mapping


def text_for_sha(book, name, sha, notes=False, audit_keys=()):
    if not isinstance(sha, str) or not sha:
        return None
    book = Path(book)
    folder = 'notes' if notes else 'body'
    candidates = [book / 'ai_convert/edits' / folder / name]
    delivery = book.parent.parent
    if delivery.name == 'attempts' and delivery.parent.name.startswith('chapter_'):
        delivery = delivery.parent
    if delivery.name.startswith('chapter_'):
        candidates.extend(delivery.glob(f'attempts/*/book/ai_convert/edits/{folder}/{name}'))
        candidates.append(delivery / 'selected/book/ai_convert/edits' / folder / name)
    candidates.extend((book / 'ai_convert/delivery').glob(
        f'chapter_*/attempts/*/book/ai_convert/edits/{folder}/{name}'))
    candidates.extend((book / 'ai_convert/delivery').glob(
        f'chapter_*/selected/book/ai_convert/edits/{folder}/{name}'))
    for path in candidates:
        f_sha, text = _file_sha_and_text(path)
        if f_sha == sha and text is not None:
            return text
    audit = book / 'ai_convert/worker_audit.jsonl'
    mapping = _audit_sha_map(audit)
    for key in audit_keys:
        val = mapping.get((key, sha))
        if val is not None:
            return val
    return None

