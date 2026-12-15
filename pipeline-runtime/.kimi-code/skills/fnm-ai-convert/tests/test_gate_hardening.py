"""Native-source contradictions, result semantics and ordinary-round recovery."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import bounded_chapter as bc
import conditional_rescue as rescue
import native_text_evidence as native
import regional_resolution as rr
import test_bounded_chapter as fixtures
from candidate_workflow import create
from marker_evidence import atomic_json, digest, read_json
from test_marker_evidence import page


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name) / 'source'
        self.book.mkdir()
        self.image = self.book / 'ai_convert/page_images/page_001.png'
        self.image.parent.mkdir(parents=True)
        self.pdf = self.book / 'source.pdf'
        self.old = 'A sufficiently detailed sentence contains TPP-based observation and reliable scientific evidence.'
        import fitz
        with fitz.open() as doc:
            p = doc.new_page()
            p.insert_text((40, 80), self.old, fontsize=9)
            doc.save(self.pdf)
        self.render()
        native.bind_source(self.book, self.book)

    def render(self):
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(self.pdf) as doc:
            p = doc[0]
            bitmap = p.render(scale=2)
            bitmap.to_pil().save(self.image)
            bitmap.close(); p.close()

    def test_native_verifies_exact_image_and_rejects_semantic_change(self):
        evidence = native.page_evidence(self.book, 1)
        self.assertEqual(evidence['status'], 'verified_native')
        check = native.compare(self.old, self.old.replace('TPP', 'FPP'), evidence)
        self.assertEqual(check['status'], 'contradiction')
        check = native.compare(self.old.replace('TPP', 'FPP'), self.old, evidence)
        self.assertEqual(check['status'], 'supported')

    def test_line_wrap_hyphen_does_not_hide_lexical_contradiction(self):
        e = dict(native.page_evidence(self.book, 1), text=native.canonical(self.old.replace('TPP-based', 'TPP-\nbased')))
        self.assertEqual(native.compare(self.old, self.old.replace('TPP', 'FPP'), e)['status'], 'contradiction')

    def test_ambiguous_evidence_never_vetoes(self):
        e = native.page_evidence(self.book, 1)
        e = dict(e, text=e['text'] * 2)
        self.assertEqual(native.compare(self.old, self.old.replace('TPP', 'FPP'), e)['status'], 'ambiguous')
        self.assertEqual(native.compare('TPP', 'FPP', e)['status'], 'ambiguous')

    def test_wrong_image_and_missing_pdf_do_not_become_native_evidence(self):
        from PIL import Image
        with Image.open(self.image) as im:
            im.putpixel((0, 0), (0, 0, 0)); im.save(self.image)
        self.assertEqual(native.page_evidence(self.book, 1)['reason'], 'source_image_mismatch')
        self.pdf.unlink()
        self.assertEqual(native.page_evidence(self.book, 1)['status'], 'unavailable')

    def test_visible_ocr_metadata_and_hidden_text_are_unavailable(self):
        import fitz
        for hidden in (False, True):
            with fitz.open() as doc:
                p = doc.new_page(); p.insert_text((40, 80), self.old, fontsize=9, render_mode=3 if hidden else 0)
                if not hidden:
                    doc.set_metadata({'producer': 'ABBYY FineReader'})
                doc.save(self.book / 'replacement.pdf')
            (self.book / 'replacement.pdf').replace(self.pdf)
            (self.book / '.native-source.json').unlink()
            native.bind_source(self.book, self.book); self.render()
            self.assertEqual(native.page_evidence(self.book, 1)['status'], 'unavailable')

    def test_changed_pdf_version_and_missing_runtime_are_unavailable(self):
        with patch.dict(sys.modules, {'fitz': None}):
            native._page.cache_clear()
            self.assertEqual(native.page_evidence(self.book, 1)['status'], 'unavailable')
        native._page.cache_clear()
        with self.pdf.open('ab') as stream:
            stream.write(b'\n% changed source')
        self.assertEqual(native.page_evidence(self.book, 1)['status'], 'unavailable')

    def test_malformed_optional_source_manifest_is_unavailable(self):
        (self.book / '.native-source.json').write_text('{broken')
        self.assertEqual(native.page_evidence(self.book, 1)['status'], 'unavailable')
        other = self.book.parent / 'other'; other.mkdir()
        native.bind_source(self.book, other)
        self.assertFalse((other / '.native-source.json').exists())

    def test_native_source_follows_nested_candidates(self):
        atomic_json(self.book / 'ai_convert/edits/body/page_001.json', page())
        with patch('candidate_workflow.chapter_blocks', return_value=set()):
            one = create(self.book, '001', [1], Path(self.tmp.name) / 'one')
            two = create(one, '001', [1], Path(self.tmp.name) / 'two')
        self.assertEqual(native.page_evidence(two, 1)['status'], 'verified_native')

    def test_full_worker_cannot_bypass_guard_by_changing_paragraph_id(self):
        old = {'paragraphs': [{'pid': 'p1', 'text': self.old}]}
        new = {'paragraphs': [{'pid': 'p2', 'text': self.old.replace('TPP', 'FPP')}]}
        self.assertTrue(any(c['status'] == 'contradiction' for c in native.check_changes(self.book, 1, old, new, {}, {})))

    def test_regional_and_whole_candidate_both_reject_contradiction(self):
        bp = self.book / 'ai_convert/edits/body/page_001.json'
        body = {'paragraphs': [{'pid': 'p1', 'text': self.old, 'kind': 'body'}]}
        atomic_json(bp, body)
        atomic_json(self.book / 'ai_convert/edits/notes/chapter_001.json', {'definitions': []})
        region = rr.inventory(self.book, '001', 1)['regions'][0]
        new = dict(body['paragraphs'][0], text=self.old.replace('TPP', 'FPP'))
        response = {'groups': [{'basis': 'Explicit synthetic incorrect candidate', 'operations': [
            {'action': 'replace', 'region_id': region['id'], 'expected_sha256': region['expected_sha256'], 'value': new}]}], 'decisions': []}
        with patch('bounded_chapter.chapter_checks', return_value=[]), \
             patch('bounded_chapter.independent_vision_page', return_value=True), \
             patch('worker_call.get_provider_config', return_value={'model': 'synthetic'}):
            rr.repair(self.book, '001', 'body', 1, 'fixture', None, 1, ['page 1: synthetic finding'], model_call=lambda *a: json.dumps(response))
        report = read_json(self.book.parent / 'regional/result.json')
        self.assertEqual(report['groups'][0]['reason'], 'native_text_contradiction')
        self.assertEqual(read_json(bp), body)
        with patch('candidate_workflow.chapter_blocks', return_value=set()):
            candidate = create(self.book, '001', [1], Path(self.tmp.name) / 'whole')
        atomic_json(candidate / 'ai_convert/edits/body/page_001.json', {'paragraphs': [new]})
        self.assertEqual(bc.select_attempt(self.book, candidate, '001', 'body', 1, [], []), (False, 'native_text_contradiction'))


class OutcomeAndRecoveryTests(unittest.TestCase):
    setUp = fixtures.ReliableBoundedTests.setUp

    def test_keep_uncertain_and_returned_request_error_are_distinct(self):
        atomic_json(self.ai / 'edits/body/page_001.json', page())
        for status, outcome, failed in [('kept', 'kept', False), ('review_pending', 'uncertain', False), ('error', 'failed', True)]:
            model = Mock(return_value=([], status, 'synthetic timeout'))
            out = self.out / status
            _, report = bc.convert_chapter(self.book, '001', out, pages=[1], worker_fn=model)
            budget = report['model_attempts']['1']
            self.assertEqual(budget['history'][0]['outcome'], outcome)
            self.assertEqual(budget['last_failed'], failed)
            self.assertEqual(model.call_count, 1)

    def test_regional_all_valid_keep_is_not_request_failure(self):
        data = page(); data['paragraphs'][0]['text'] = 'A sufficiently detailed synthetic sentence.'
        data['paragraphs'][0]['markers'] = []
        atomic_json(self.ai / 'edits/body/page_001.json', data)
        rid = 'paragraph:' + data['paragraphs'][0]['pid']
        response = {'groups': [], 'decisions': [{'region_id': rid, 'status': 'keep', 'basis': 'Synthetic image supports the current text.'}]}
        with patch('bounded_chapter.independent_vision_page', return_value=True), \
             patch('worker_call.get_provider_config', return_value={'model': 'synthetic'}):
            result = rr.repair(self.book, '001', 'body', 1, 'fixture', None, 1, ['page 1: synthetic finding'], model_call=lambda *a: json.dumps(response))
        self.assertEqual(result[1], 'kept')
        report = read_json(self.book.parent / 'regional/result.json')
        self.assertEqual(report['decisions'][0]['expected_sha256'], digest(data['paragraphs'][0]))

    def test_keep_settles_only_same_version_ocr_disagreement(self):
        region = {'id': 'paragraph:p1', 'page': 1, 'expected_sha256': 'version-a', 'status': 'disagreement'}
        state = {'attempts': {'1': {'used': 2, 'history': []}}}
        image = self.ai / 'page_images/page_002.png'; image.write_bytes(b'new synthetic context')
        atomic_json(self.out / 'attempts/page_001_round_2/regional/result.json', {
            'decisions': [{'region_id': region['id'], 'status': 'keep', 'expected_sha256': 'version-a'}], 'unresolved_regions': []})
        def offers(errors=[]):
            return rescue.options(self.book, '001', [('body', 1), ('body', 2)], self.out, state, errors, [{'page': 1, 'regions': [region]}])
        self.assertEqual(offers(), [])
        self.assertTrue(offers(['BLOCKED page 1 missing reference']))
        region['expected_sha256'] = 'version-b'
        self.assertTrue(offers())

    def transaction_case(self, exception, complete=False):
        atomic_json(self.ai / 'edits/body/page_001.json', page())
        old = (self.ai / 'edits/body/page_001.json').read_bytes()
        model = Mock(return_value=([], 'ok'))
        def merge(book, *args):
            (book / 'ai_convert/edits/body/page_001.json').write_bytes(old + b'\n')
            if not complete:
                raise exception('synthetic interrupted merge')
        original = bc.atomic_json
        def write(path, data):
            if complete and Path(path).name == 'state.json' and any(e.get('state') == 'selected' for b in data.get('attempts', {}).values() for e in b.get('history', [])):
                raise KeyboardInterrupt('synthetic crash after completed commit')
            return original(path, data)
        with patch.object(bc, 'select_attempt', return_value=(True, 'selected_with_checks')), \
             patch.object(bc, 'merge_attempt', side_effect=merge), patch.object(bc, 'atomic_json', side_effect=write):
            if exception is KeyboardInterrupt or complete:
                with self.assertRaises(KeyboardInterrupt):
                    bc.convert_chapter(self.book, '001', self.out, pages=[1], worker_fn=model)
            else:
                bc.convert_chapter(self.book, '001', self.out, pages=[1], worker_fn=model)
        self.assertTrue((self.out / 'output/chapter_001.pending.md').exists())
        _, report = bc.convert_chapter(self.book, '001', self.out, pages=[1], worker_fn=model)
        target = self.out / 'selected/book/ai_convert/edits/body/page_001.json'
        self.assertEqual(target.read_bytes(), old + b'\n' if complete else old)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(report['model_attempts']['1']['used'], 2)
        if complete:
            self.assertEqual(report['model_attempts']['1']['history'][0]['outcome'], 'recovered_commit')

    def test_second_round_partial_write_failure_rolls_back(self):
        self.transaction_case(OSError)

    def test_second_round_interruption_rolls_back_without_extra_request(self):
        self.transaction_case(KeyboardInterrupt)

    def test_second_round_completed_commit_recovers_without_extra_request(self):
        self.transaction_case(KeyboardInterrupt, complete=True)


if __name__ == '__main__':
    unittest.main()
