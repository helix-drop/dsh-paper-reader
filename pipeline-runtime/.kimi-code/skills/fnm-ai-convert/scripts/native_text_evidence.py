"""Conservative, deterministic evidence for local changes; no model requests.

Only visible readable native text whose PDF render exactly matches the supplied
page image can veto a change. Missing/ambiguous evidence never overrides OCR or
vision. This module never generates or rewrites transcription content.
"""
import ctypes
import gc
import re
import sys
import threading
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from marker_evidence import atomic_json, file_hash, read_json

_RENDER_LOCK = threading.Lock()
_LIBC = None
if sys.platform.startswith('linux'):
    try:
        _LIBC = ctypes.CDLL('libc.so.6')
    except Exception:
        _LIBC = None


def _reclaim_memory():
    try:
        import fitz
        fitz.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()
    if _LIBC is not None:
        try:
            _LIBC.malloc_trim(0)
        except Exception:
            pass


def binding(book):
    try:
        record = read_json(Path(book) / '.native-source.json', {})
        return record if isinstance(record, dict) and isinstance(record.get('path'), str) and isinstance(record.get('sha256'), str) else {}
    except (OSError, ValueError, TypeError):
        return {}


def bind_source(source, stage):
    source, stage = Path(source), Path(stage)
    manifest = source / '.native-source.json'
    record = binding(source)
    if manifest.exists():
        if record:
            atomic_json(stage / manifest.name, record)
        return
    pdfs = [p for p in source.iterdir() if p.suffix.lower() == '.pdf' and p.is_file()]
    if len(pdfs) == 1:
        try:
            sha = file_hash(pdfs[0])
        except OSError:
            return
        atomic_json(stage / '.native-source.json', {'path': str(pdfs[0].resolve()), 'sha256': sha})


def source_version(book):
    from marker_evidence import digest
    record = binding(book)
    try:
        sha = file_hash(record['path']) if record.get('path') else None
    except (OSError, TypeError, ValueError):
        sha = None
    return digest([record, sha])


def canonical(text):
    text = re.sub(r'\[\^(\d+)\]', r'\1', text)
    text = re.sub(r'(?<=\w)-\s*\n\s*(?=\w)', '', text)
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).replace('\u00ad', '')


@lru_cache(maxsize=128)
def _page(pdf_path, pdf_sha, image_path, image_sha, page):
    with _RENDER_LOCK:
        supplied = None
        rendered = None
        try:
            import fitz
            import pypdfium2 as pdfium
            from PIL import Image
            with fitz.open(pdf_path) as doc:
                p = doc[page - 1]
                metadata = ' '.join(str(v) for v in doc.metadata.values()).lower()
                if any(word in metadata for word in ('ocr', 'finereader', 'papercapture', 'abbyy')):
                    return {'status': 'unavailable', 'reason': 'ocr_derived_pdf'}
                # Deliberately conservative: even visible OCR text can be wrong.
                if p.get_images(full=True) or any(t['type'] != 0 for t in p.get_texttrace()):
                    return {'status': 'unavailable', 'reason': 'raster_or_hidden_text'}
                text = p.get_text(sort=True)
                chars = [c for c in text if not c.isspace()]
                bad = sum(unicodedata.category(c).startswith('C') or c == '\ufffd' for c in chars)
                if len(chars) < 40 or bad / max(1, len(chars)) > .005 or sum(c.isalpha() for c in chars) / len(chars) < .4:
                    return {'status': 'unavailable', 'reason': 'unreadable_text_layer'}
            # Match actual pixels, not just page count, dimensions, filename or text.
            with Image.open(image_path) as img:
                supplied = img.convert('RGB')
            matched = False
            with pdfium.PdfDocument(pdf_path) as doc:
                p = doc[page - 1]
                width, height = p.get_size()
                # Existing extractor uses integer DPI. Rounding recovers it from
                # ceil-rounded raster dimensions without accepting approximate pixels.
                dpi = round(min(supplied.width / width, supplied.height / height) * 72)
                if not 36 <= dpi <= 600:
                    return {'status': 'unavailable', 'reason': 'unsupported_render_scale'}
                bitmap = p.render(scale=dpi / 72)
                try:
                    rendered = bitmap.to_pil().convert('RGB')
                    matched = rendered.size == supplied.size and rendered.tobytes() == supplied.tobytes()
                finally:
                    bitmap.close()
                    p.close()
            if not matched:
                return {'status': 'unavailable', 'reason': 'source_image_mismatch'}
            if file_hash(pdf_path) != pdf_sha or file_hash(image_path) != image_sha:
                return {'status': 'unavailable', 'reason': 'source_changed'}
            return {'status': 'verified_native', 'text': canonical(text), 'pdf_sha256': pdf_sha, 'image_sha256': image_sha}
        except Exception as exc:
            return {'status': 'unavailable', 'reason': 'source_unreadable', 'error_type': type(exc).__name__}
        finally:
            try:
                if rendered is not None:
                    rendered.close()
            except Exception:
                pass
            try:
                if supplied is not None:
                    supplied.close()
            except Exception:
                pass
            _reclaim_memory()


def page_evidence(book, page):
    book = Path(book)
    record = binding(book)
    path = record.get('path')
    if not path:
        return {'status': 'unavailable', 'reason': 'no_bound_pdf'}
    try:
        sha = file_hash(path)
        image = book / f'ai_convert/page_images/page_{page:03d}.png'
        image_sha = file_hash(image)
        if not sha or sha != record.get('sha256') or not image_sha:
            return {'status': 'unavailable', 'reason': 'source_changed_or_missing'}
        return _page(path, sha, str(image.resolve()), image_sha, page)
    except (OSError, TypeError, ValueError):
        return {'status': 'unavailable', 'reason': 'source_unreadable'}


def compare(old, new, evidence):
    if evidence['status'] != 'verified_native':
        return {'status': 'unavailable', 'reason': evidence.get('reason')}
    a, b, source = canonical(old), canonical(new), evidence['text']
    hunks = []
    for op, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == 'equal':
            continue
        # Require unchanged context on BOTH sides of a hunk. At a paragraph
        # edge or with adjacent edits too close together, evidence is ambiguous.
        left = 0
        while left < min(i, k, 12) and a[i-left-1] == b[k-left-1]:
            left += 1
        right = 0
        while right < min(len(a)-j, len(b)-l, 12) and a[j+right] == b[l+right]:
            right += 1
        oldctx, newctx = a[i-left:j+right], b[k-left:l+right]
        old_count, new_count = source.count(oldctx), source.count(newctx)
        # Line-wrap hyphens and typographic quotes elsewhere in the context
        # must not hide a lexical contradiction. Never use this folded match
        # to judge a change that folding itself erases.
        def fold(t):
            return t.translate(str.maketrans({'’': "'", '‘': "'", '“': chr(34), '”': chr(34), '-': '', '‐': '', '‑': ''}))
        if old_count == new_count == 0 and fold(oldctx) != fold(newctx):
            old_count, new_count = fold(source).count(fold(oldctx)), fold(source).count(fold(newctx))
        status = 'ambiguous'
        if left >= 6 and right >= 6 and fold(a[i:j]) != fold(b[k:l]):
            if old_count == 1 and new_count == 0:
                status = 'contradiction'
            elif new_count == 1 and old_count == 0:
                status = 'supported'
        hunks.append({'before': a[i:j], 'after': b[k:l], 'status': status})
    return {'status': 'contradiction' if any(h['status'] == 'contradiction' for h in hunks)
            else 'supported' if hunks and all(h['status'] == 'supported' for h in hunks) else 'ambiguous',
            'hunks': hunks, 'pdf_sha256': evidence['pdf_sha256'], 'image_sha256': evidence['image_sha256']}


def check_changes(book, page, old_body, body, old_notes, notes):
    results = []
    for kind, key, old_items, new_items in (
        ('paragraph', 'pid', old_body.get('paragraphs', []), body.get('paragraphs', [])),
        ('definition', 'anchor', old_notes.get('definitions', []), notes.get('definitions', []))):
        for old in old_items:
            matches = [n for n in new_items if n.get(key) == old.get(key)]
            # Deletions/resegmentation remain under existing structural gates.
            if len(matches) != 1 or old.get('text') == matches[0].get('text'):
                continue
            new = matches[0]
            p = page if kind == 'paragraph' else old.get('source_page')
            if type(p) is not int:
                evidence = {'status': 'unavailable', 'reason': 'unknown_source_page'}
            else:
                evidence = page_evidence(book, p)
            results.append(dict(compare(old.get('text', ''), new.get('text', ''), evidence),
                                region_id=f'{kind}:{old.get(key)}', page=p))
        if {o.get(key) for o in old_items if kind == 'paragraph' or o.get('source_page') == page} != {
                n.get(key) for n in new_items if kind == 'paragraph' or n.get('source_page') == page}:
            before = '\n'.join(o.get('text', '') for o in old_items if kind == 'paragraph' or o.get('source_page') == page)
            after = '\n'.join(n.get('text', '') for n in new_items if kind == 'paragraph' or n.get('source_page') == page)
            if before and after and before != after:
                results.append(dict(compare(before, after, page_evidence(book, page)), region_id=f'{kind}:changed_identifiers', page=page))
    return results
