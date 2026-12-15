"""Regression coverage for accepted notes-only pages and fallback recovery."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

RUNTIME = Path(__file__).resolve().parents[1] / 'pipeline-runtime/.kimi-code/skills/fnm-ai-convert/scripts'
sys.path.insert(0, str(RUNTIME))
import bounded_chapter as bounded
import mechanical_repairs as repairs
import verify_page_json as verify


class EndnoteRecoveryTests(unittest.TestCase):
    def test_notes_only_success_survives_later_failure(self):
        page = {'mode': 'vision', 'regions': ['endnotes'], 'paragraphs': [],
                'notes_definitions': [{'anchor': '[^12]', 'text': 'Original note.'}]}
        for budget in ({'used': 2}, {'used': 3, 'last_failed': True}):
            self.assertFalse(bounded.should_ocr_backfill(page, budget))
        self.assertTrue(bounded.should_ocr_backfill({}, {'used': 2, 'last_failed': True}))

    def test_recovery_uses_selected_fallback_and_checks_its_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            delivery = Path(tmp) / 'chapter_001'
            ai = delivery / 'attempts/page_001_round_1_fallback_1/book/ai_convert'
            body = ai / 'edits/body/page_001.json'
            body.parent.mkdir(parents=True)
            raw = json.dumps({'mode': 'vision', 'paragraphs': [],
                              'notes_definitions': [{'anchor': '[^1]', 'text': 'Note.'}]})
            body.write_text(raw)
            row = {'task': 'body', 'status': 'ok', 'input_policy': 'image_first_no_ocr_v1',
                   'body_hashes': {body.name: hashlib.sha256(raw.encode()).hexdigest()}}
            (ai / 'worker_audit.jsonl').write_text(json.dumps(row) + '\n')
            state = {'attempts': {'1': {'history': [{'round': 1, 'state': 'selected',
                'model_role': 'fallback', 'provider': 'fallback', 'model': 'vision',
                'calls': [{'state': 'failed', 'provider': 'primary', 'model': 'vision'},
                          {'state': 'returned', 'provider': 'fallback', 'model': 'vision'}]}]}}}
            (delivery / 'state.json').write_text(json.dumps(state))
            found = repairs._load_attempt_round(delivery, 1, 1)
            self.assertEqual(found['text'], raw)
            body.write_text(raw.replace('Note.', 'Tampered.'))
            self.assertIsNone(repairs._load_attempt_round(delivery, 1, 1))

    def test_note_comparison_stops_at_spaced_and_ocr_confused_numbers(self):
        for label in ('11.', '1 1 .', 'I l .'):
            text = f'10. Original note. {label} The following note must be excluded.'
            candidates = verify._extract_note_ocr_candidates(text, '10')
            self.assertEqual(candidates, ['10. Original note.'])
        self.assertEqual(verify._extract_note_ocr_candidates('110. Unrelated note.', '10'), [])

    def test_body_paragraph_can_move_to_note_and_leave_notes_only_page(self):
        import note_continuation
        from bounded_chapter import independent_vision_page
        from gate_check import accepted_hashes

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_025/selected/book'
            body_dir = book / 'ai_convert/edits/body'
            body_dir.mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            (book / 'ai_convert/chapters.json').write_text(json.dumps([
                {'id': '025', 'start_page': 463, 'end_page': 464}]))
            for page in (463, 464):
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(
                    f'image-{page}'.encode())
            tail = 'sacrée et inviolable; the rest of note 23.'
            body = {'schema_version': 2, 'book_page': 464, 'chapter_id': '025',
                    'mode': 'vision', 'regions': ['header', 'body', 'endnotes'],
                    'paragraphs': [{'pid': 'p464_1', 'kind': 'body', 'text': tail,
                                    'markers': [], 'continues_from_prev': False,
                                    'continues_to_next': False}],
                    'metadata': {'issues': ['previously classified as body']},
                    'paragraph_summary': {'continues_from_prev': False,
                                          'continues_to_next': False,
                                          'complete_paragraph_count': 1}}
            raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
            body_path = body_dir / 'page_464.json'
            body_path.write_text(raw)
            notes = {'schema_version': 2, 'chapter_id': '025', 'definitions': [
                {'anchor': '[^23]', 'text': 'Beginning of note 23.', 'source_page': 463}]}
            notes_raw = json.dumps(notes, ensure_ascii=False, indent=2) + '\n'
            notes_path = book / 'ai_convert/edits/notes/chapter_025.json'
            notes_path.write_text(notes_raw)
            audit = book / 'ai_convert/worker_audit.jsonl'
            rows = [
                {'task': 'body', 'status': 'ok', 'chapter': '025', 'pages': [464],
                 'input_policy': 'image_first_no_ocr_v1',
                 'body_hashes': {'page_464.json': hashlib.sha256(raw.encode()).hexdigest()}},
                {'task': 'notes', 'status': 'ok', 'chapter': '025',
                 'notes_sha256': hashlib.sha256(notes_raw.encode()).hexdigest()},
            ]
            audit.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
            review = {'chapter': '025', 'anchor': '[^23]', 'source_page': 463,
                      'continued_on_page': 464, 'continuation': tail,
                      'body_pids': ['p464_1'], 'status': 'source_checked_not_yet_applied',
                      'basis': 'Viewed pages 463 and 464; the page-top paragraph completes note 23.'}
            row = note_continuation.apply(book, review)
            after = json.loads(body_path.read_text())
            self.assertEqual(after['paragraphs'], [])
            self.assertNotIn('body', after['regions'])
            self.assertEqual(after['paragraph_summary'], {
                'continues_from_prev': False, 'continues_to_next': False,
                'complete_paragraph_count': 0})
            self.assertIn('no body paragraphs remain', after['metadata']['issues'][0])
            self.assertTrue(note_continuation.valid_receipt(
                row, hashlib.sha256(notes_raw.encode()).hexdigest(), book))
            self.assertEqual(accepted_hashes(book)[0]['page_464.json'],
                             hashlib.sha256(body_path.read_bytes()).hexdigest())
            self.assertTrue(independent_vision_page(book, 464))

    def test_source_checked_merge_replace_and_page_patch_replay(self):
        import source_checked_edit
        from bounded_chapter import independent_vision_page
        from gate_check import accepted_hashes

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_003/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            prefix = 'Le gnosticisme représente un courant ancien.'
            tail = 'Au sens de ce savoir salvateur, initiative et symbolique.'
            rows = []
            for page, text in ((33, prefix), (34, tail)):
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(
                    f'image-{page}'.encode())
                body = {'book_page': page, 'paragraphs': [], 'notes_definitions': [{
                    'anchor': '[^49]', 'kind': 'endnote_num', 'displayed_number': '49',
                    'text': text, 'source_page': page, 'anchor_page': None}]}
                raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
                (book / f'ai_convert/edits/body/page_{page:03d}.json').write_text(raw)
                rows.append({'task': 'body', 'status': 'ok', 'chapter': '003', 'pages': [page],
                             'input_policy': 'image_first_no_ocr_v1',
                             'body_hashes': {f'page_{page:03d}.json': hashlib.sha256(raw.encode()).hexdigest()}})
            notes = {'chapter_id': '003', 'definitions': [{
                'anchor': '[^49]', 'kind': 'endnote_num', 'displayed_number': '49',
                'text': tail, 'source_page': 33, 'anchor_page': None}]}
            notes_raw = json.dumps(notes, ensure_ascii=False, indent=2) + '\n'
            notes_path = book / 'ai_convert/edits/notes/chapter_003.json'
            notes_path.write_text(notes_raw)
            rows.append({'task': 'notes', 'status': 'ok', 'chapter': '003',
                         'notes_sha256': hashlib.sha256(notes_raw.encode()).hexdigest()})
            (book / 'ai_convert/worker_audit.jsonl').write_text(
                ''.join(json.dumps(row) + '\n' for row in rows))
            review = {'chapter': '003', 'type': 'merge_definition', 'anchor': '[^49]',
                      'source_page': 33, 'continued_on_page': 34, 'source_pages': [33, 34],
                      'old': tail, 'merged_text_patch': {'old': 'initiative', 'new': 'initiatique'},
                      'page_patch': {'page': 34, 'anchor': '[^49]',
                                     'old': 'initiative', 'new': 'initiatique'},
                      'status': 'source_checked_not_yet_applied',
                      'basis': 'Viewed pages 33 and 34; merge the fragments and correct the visible word.'}
            source_checked_edit.apply(book, review)
            saved_notes = json.loads(notes_path.read_text())
            saved_body = json.loads((book / 'ai_convert/edits/body/page_034.json').read_text())
            self.assertEqual(saved_notes['definitions'][0]['text'],
                             prefix + ' Au sens de ce savoir salvateur, initiatique et symbolique.')
            self.assertEqual(saved_notes['definitions'][0]['continued_on_page'], 34)
            self.assertEqual(saved_body['notes_definitions'][0]['text'],
                             'Au sens de ce savoir salvateur, initiatique et symbolique.')
            self.assertEqual(accepted_hashes(book)[1]['003'],
                             hashlib.sha256(notes_path.read_bytes()).hexdigest())
            self.assertTrue(independent_vision_page(book, 34))
            source_checked_edit.apply(book, {
                'chapter': '003', 'type': 'patch', 'anchor': '[^49]', 'source_page': 34,
                'old': 'Au sens', 'new': 'Dans le sens',
                'page_patch': {'page': 34, 'anchor': '[^49]',
                               'old': 'Au sens', 'new': 'Dans le sens'},
                'status': 'source_checked_not_yet_applied',
                'basis': 'A second reviewed edit to the same page must preserve the full receipt chain.'})
            self.assertTrue(independent_vision_page(book, 34))

    def test_source_checked_insert_patch_and_replace_definition(self):
        import source_checked_edit
        from gate_check import accepted_hashes

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_007/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            rows = []
            fragments = {109: 'Beginning (*ontôs philosophein*) mais',
                         110: "de l'être vraiment (kat'alētheian hugiainein)."}
            for page, text in fragments.items():
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(
                    f'image-{page}'.encode())
                body = {'book_page': page, 'paragraphs': [], 'notes_definitions': [{
                    'anchor': '[^53]', 'kind': 'endnote_num', 'displayed_number': '53',
                    'text': text, 'source_page': page, 'anchor_page': None}]}
                raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
                (book / f'ai_convert/edits/body/page_{page:03d}.json').write_text(raw)
                rows.append({'task': 'body', 'status': 'ok', 'chapter': '007', 'pages': [page],
                             'input_policy': 'image_first_no_ocr_v1',
                             'body_hashes': {f'page_{page:03d}.json': hashlib.sha256(raw.encode()).hexdigest()}})
            definitions = [
                {'anchor': '[^52]', 'text': 'old and old', 'source_page': 109},
                {'anchor': '[^54]', 'text': 'Replace me.', 'source_page': 110},
            ]
            notes_path = book / 'ai_convert/edits/notes/chapter_007.json'
            notes_raw = json.dumps({'chapter_id': '007', 'definitions': definitions},
                                   ensure_ascii=False, indent=2) + '\n'
            notes_path.write_text(notes_raw)
            rows.append({'task': 'notes', 'status': 'ok', 'chapter': '007',
                         'notes_sha256': hashlib.sha256(notes_raw.encode()).hexdigest()})
            (book / 'ai_convert/worker_audit.jsonl').write_text(
                ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
            source_checked_edit.apply(book, {
                'chapter': '007', 'type': 'merge_definition', 'anchor': '[^53]',
                'source_page': 109, 'continued_on_page': 110, 'source_pages': [109, 110],
                'old': None, 'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed pages 109 and 110; combine the two accepted fragments.'})
            source_checked_edit.apply(book, {
                'chapter': '007', 'type': 'patch', 'anchor': '[^52]', 'source_page': 109,
                'old': 'old', 'new': 'new', 'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed page 109; correct both occurrences only within note 52.'})
            source_checked_edit.apply(book, {
                'chapter': '007', 'type': 'replace_definition', 'anchor': '[^54]',
                'source_page': 110, 'old': 'Replace me.', 'new': 'Replaced.',
                'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed page 110; replace the exact reviewed definition.'})
            saved = json.loads(notes_path.read_text())['definitions']
            self.assertEqual([d['anchor'] for d in saved], ['[^52]', '[^53]', '[^54]'])
            self.assertEqual(saved[0]['text'], 'new and new')
            self.assertEqual(saved[1]['text'], fragments[109] + ' ' + fragments[110])
            self.assertEqual(saved[1]['continued_on_page'], 110)
            self.assertEqual(saved[2]['text'], 'Replaced.')
            self.assertEqual(accepted_hashes(book)[1]['007'],
                             hashlib.sha256(notes_path.read_bytes()).hexdigest())

    def test_source_checked_remove_unreferenced_page_definition(self):
        import source_checked_edit
        from bounded_chapter import independent_vision_page

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_023/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            for page in (423, 424):
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(
                    f'image-{page}'.encode())
            duplicate = {'anchor': '[^7]', 'text': 'Unnumbered continuation.',
                         'source_page': 424, 'anchor_page': None}
            body = {'book_page': 424, 'paragraphs': [],
                    'notes_definitions': [duplicate, {'anchor': '[^8]', 'text': 'Keep.'}]}
            raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
            body_path = book / 'ai_convert/edits/body/page_424.json'
            body_path.write_text(raw)
            (book / 'ai_convert/worker_audit.jsonl').write_text(json.dumps({
                'task': 'body', 'status': 'ok', 'chapter': '023', 'pages': [424],
                'input_policy': 'image_first_no_ocr_v1',
                'body_hashes': {'page_424.json': hashlib.sha256(raw.encode()).hexdigest()}}) + '\n')
            source_checked_edit.apply(book, {
                'chapter': '023', 'type': 'remove_page_definition', 'anchor': '[^7]',
                'source_page': 423, 'continued_on_page': 424, 'page': 424,
                'text': 'Unnumbered continuation.', 'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed pages 423 and 424; the duplicate is the unnumbered continuation.'})
            self.assertEqual([d['anchor'] for d in json.loads(body_path.read_text())['notes_definitions']],
                             ['[^8]'])
            self.assertTrue(independent_vision_page(book, 424))

    def test_source_checked_marker_correction_updates_text_and_glyph(self):
        import source_checked_edit
        from bounded_chapter import independent_vision_page

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_013/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            (book / 'ai_convert/page_images/page_217.png').write_bytes(b'image-217')
            body = {'book_page': 217, 'paragraphs': [{
                'pid': 'p217_2', 'kind': 'body', 'text': 'regard platonicien[^4]. Et la question',
                'markers': [{'anchor': '[^4]', 'kind': 'endnote_num', 'raw_glyph': '⁴'}],
                'continues_from_prev': False, 'continues_to_next': True}]}
            raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
            body_path = book / 'ai_convert/edits/body/page_217.json'
            body_path.write_text(raw)
            (book / 'ai_convert/worker_audit.jsonl').write_text(json.dumps({
                'task': 'body', 'status': 'ok', 'chapter': '013', 'pages': [217],
                'input_policy': 'image_first_no_ocr_v1',
                'body_hashes': {'page_217.json': hashlib.sha256(raw.encode()).hexdigest()}}) + '\n')
            source_checked_edit.apply(book, {
                'chapter': '013', 'type': 'marker_correction', 'page': 217,
                'source_page': 217, 'pid': 'p217_2', 'old': 'platonicien[^4]',
                'new': 'platonicien[^41]', 'old_anchor': '[^4]', 'new_anchor': '[^41]',
                'old_raw_glyph': '⁴', 'new_raw_glyph': '⁴¹',
                'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed page 217; the printed superscript is 41, not 4.'})
            paragraph = json.loads(body_path.read_text())['paragraphs'][0]
            self.assertIn('platonicien[^41]', paragraph['text'])
            self.assertEqual(paragraph['markers'][0]['anchor'], '[^41]')
            self.assertEqual(paragraph['markers'][0]['raw_glyph'], '⁴¹')
            self.assertTrue(independent_vision_page(book, 217))
            source_checked_edit.apply(book, {
                'chapter': '013', 'type': 'body_text_patch', 'page': 217,
                'source_page': 217, 'pid': 'p217_2', 'old': 'la question', 'new': 'la réponse',
                'status': 'source_checked_not_yet_applied',
                'basis': 'A reviewed single-paragraph text correction after the marker repair.'})
            paragraph = json.loads(body_path.read_text())['paragraphs'][0]
            self.assertIn('la réponse', paragraph['text'])
            self.assertTrue(independent_vision_page(book, 217))

    def test_source_checked_missed_marker_insertion_and_unaudited_split_notes(self):
        import source_checked_edit
        from bounded_chapter import independent_vision_page
        from gate_check import accepted_hashes

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_001/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            for page in (2, 310, 311):
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(
                    f'image-{page}'.encode())
            body = {'book_page': 2, 'paragraphs': [{
                'pid': 'p002_3', 'kind': 'body',
                'text': 'in human societies (1). At the moment',
                'markers': [], 'continues_from_prev': False, 'continues_to_next': False}]}
            raw = json.dumps(body, ensure_ascii=False, indent=2) + '\n'
            body_path = book / 'ai_convert/edits/body/page_002.json'
            body_path.write_text(raw)
            (book / 'ai_convert/worker_audit.jsonl').write_text(json.dumps({
                'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [2],
                'input_policy': 'image_first_no_ocr_v1',
                'body_hashes': {'page_002.json': hashlib.sha256(raw.encode()).hexdigest()}}) + '\n')
            source_checked_edit.apply(book, {
                'chapter': '001', 'type': 'marker_correction', 'page': 2, 'source_page': 2,
                'pid': 'p002_3', 'old': 'human societies (1).', 'new': 'human societies[^1].',
                'old_anchor': None, 'old_raw_glyph': None,
                'new_anchor': '[^1]', 'new_kind': 'endnote_num', 'new_raw_glyph': '(1)',
                'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed page 2; (1) matches bottom footnote (1).'})
            para = json.loads(body_path.read_text())['paragraphs'][0]
            self.assertEqual(para['text'], 'in human societies[^1]. At the moment')
            self.assertEqual(para['markers'], [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '(1)'}])
            self.assertTrue(independent_vision_page(book, 2))

            notes_path = book / 'ai_convert/edits/notes/chapter_001.json'
            notes_path.write_text(json.dumps({
                'schema_version': 2, 'chapter_id': '001',
                'definitions': [{'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1',
                                 'text': 'Göttingen: Vandenhoek & Ru', 'source_page': 310}],
                'issues': []}, ensure_ascii=False, indent=2) + '\n')
            source_checked_edit.apply(book, {
                'chapter': '001', 'type': 'patch', 'anchor': '[^1]',
                'source_page': 310, 'continued_on_page': 311,
                'old': 'Vandenhoek & Ru', 'new': 'Vandenhoek & Ruprecht, 1960).',
                'status': 'source_checked_not_yet_applied',
                'basis': 'Viewed pages 310 and 311; complete split endnote.'})
            saved_def = json.loads(notes_path.read_text())['definitions'][0]
            self.assertEqual(saved_def['continued_on_page'], 311)
            self.assertEqual(accepted_hashes(book)[1]['001'],
                             hashlib.sha256(notes_path.read_bytes()).hexdigest())

    def test_apply_source_edit_wrapper_handles_trailing_removal_and_remaining_continues(self):
        import subprocess
        from bounded_chapter import independent_vision_page
        from gate_check import accepted_hashes

        apply_script = Path(__file__).resolve().parents[1] / 'runtime' / 'apply_source_edit.py'
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / 'document'
            folder = doc / 'ai_convert/delivery/chapter_005'
            book = folder / 'selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            (doc / 'ai_convert').mkdir(parents=True, exist_ok=True)
            chapters = [{'id': '005', 'title': 'Ch5', 'start_page': 59, 'end_page': 60}]
            analysis = {'title': 'Book', 'document_type': 'book', 'language': 'en', 'book_type': 'footnotes', 'note_location': 'per_page_bottom', 'note_numbering': 'per_page'}
            for base in (doc / 'ai_convert', book / 'ai_convert'):
                (base / 'chapters.json').write_text(json.dumps(chapters))
                (base / 'book_analysis.json').write_text(json.dumps(analysis))
            for page in (59, 60):
                (book / f'ai_convert/page_images/page_{page:03d}.png').write_bytes(f'img-{page}'.encode())
            p59 = {'schema_version': 2, 'book_page': 59, 'chapter_id': '005', 'mode': 'vision', 'reason_fallback': None,
                   'regions': ['body', 'footnote_def'],
                   'paragraphs': [{'pid': 'p059_1', 'kind': 'body', 'text': 'Body text.[^p059_1]',
                                   'markers': [{'anchor': '[^p059_1]', 'kind': 'endnote_num', 'raw_glyph': '1'}],
                                   'continues_from_prev': False, 'continues_to_next': False}],
                   'notes_definitions': [{'anchor': '[^p059_1]', 'kind': 'endnote_num', 'displayed_number': '1',
                                          'text': 'Start of note', 'source_page': 59, 'anchor_page': 59}],
                   'paragraph_summary': {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1},
                   'metadata': {'header_removed': '', 'issues': []}}
            p60 = {'schema_version': 2, 'book_page': 60, 'chapter_id': '005', 'mode': 'vision', 'reason_fallback': None,
                   'regions': ['body'],
                   'paragraphs': [
                       {'pid': 'p060_1', 'kind': 'body', 'text': 'Valid body sentence.', 'markers': [],
                        'continues_from_prev': False, 'continues_to_next': False},
                       {'pid': 'p060_2', 'kind': 'body', 'text': 'continuation of note 1.', 'markers': [],
                        'continues_from_prev': False, 'continues_to_next': False},
                   ],
                   'paragraph_summary': {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 2},
                   'metadata': {'header_removed': '', 'issues': []}}
            notes = {'schema_version': 2, 'chapter_id': '005',
                     'definitions': [{'anchor': '[^p059_1]', 'kind': 'endnote_num', 'displayed_number': '1',
                                      'text': 'Start of note', 'source_page': 59, 'anchor_page': 59}]}
            raw59 = json.dumps(p59, ensure_ascii=False, indent=2) + '\n'
            raw60 = json.dumps(p60, ensure_ascii=False, indent=2) + '\n'
            raw_notes = json.dumps(notes, ensure_ascii=False, indent=2) + '\n'
            (book / 'ai_convert/edits/body/page_059.json').write_text(raw59)
            (book / 'ai_convert/edits/body/page_060.json').write_text(raw60)
            (book / 'ai_convert/edits/notes/chapter_005.json').write_text(raw_notes)
            (book / 'ai_convert/worker_audit.jsonl').write_text('\n'.join([
                json.dumps({'task': 'body', 'status': 'ok', 'chapter': '005', 'pages': [59], 'input_policy': 'image_first_no_ocr_v1', 'body_hashes': {'page_059.json': hashlib.sha256(raw59.encode()).hexdigest()}}),
                json.dumps({'task': 'body', 'status': 'ok', 'chapter': '005', 'pages': [60], 'input_policy': 'image_first_no_ocr_v1', 'body_hashes': {'page_060.json': hashlib.sha256(raw60.encode()).hexdigest()}}),
                json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '005', 'notes_sha256': hashlib.sha256(raw_notes.encode()).hexdigest()}),
            ]) + '\n')
            (folder / 'state.json').write_text(json.dumps({
                'source': str(doc.resolve()), 'chapter': '005', 'book': str(book.resolve()), 'finished': True, 'attempts': {}, 'source_hashes': {},
            }))
            req = Path(tmp) / 'review.json'
            req.write_text(json.dumps({
                'anchor': '[^p059_1]', 'source_page': 59, 'continued_on_page': 60,
                'continuation': 'continuation of note 1.', 'body_pids': ['p060_2'],
                'remaining_continues_to_next': False, 'basis': 'Checked pages 59 and 60.',
            }))
            out = subprocess.check_output([
                sys.executable, str(apply_script), str(RUNTIME), str(doc),
                '--chapter', '005', '--mode', 'note_continuation', '--review-file', str(req),
            ], text=True)
            res = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(res['qualityStatus'], 'program_checks_passed', res)
            self.assertEqual(res['unverifiedPages'], [])
            self.assertTrue(independent_vision_page(book, 60))
            self.assertEqual(
                accepted_hashes(book)[1]['005'],
                hashlib.sha256((book / 'ai_convert/edits/notes/chapter_005.json').read_bytes()).hexdigest(),
            )

    def test_part_hierarchy_expansion_and_endnote_section_mapping(self):
        import importlib.util
        import fitz

        dp_path = RUNTIME.parents[3] / 'document_pipeline.py'
        spec = importlib.util.spec_from_file_location('document_pipeline_mod', dp_path)
        dp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dp_mod)

        re_path = Path(__file__).resolve().parents[1] / 'runtime' / 'resolve_endnotes.py'
        re_spec = importlib.util.spec_from_file_location('resolve_endnotes_mod', re_path)
        re_mod = importlib.util.module_from_spec(re_spec)
        re_spec.loader.exec_module(re_mod)

        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp)
            pdf_path = doc_dir / 'source.pdf'
            doc = fitz.open()
            for _ in range(16):
                doc.new_page(width=500, height=750)
            # Page 12: NOTES start (Introduction + PART 1)
            doc[11].insert_text((60, 22), 'NOTES TO PAGES 1-10', fontsize=10)
            doc[11].insert_text((60, 120), 'INTRODUCTION', fontsize=14)
            doc[11].insert_text((60, 150), '1. Martin Heidegger, Sein und Zeit (1927), p. 1.', fontsize=11)
            doc[11].insert_text((60, 420), 'PART 1: THE BREAKTHROUGH', fontsize=14)
            doc[11].insert_text((60, 450), '1. Part intro note.', fontsize=11)
            # Page 13: PART 1 cont + I: Phenomenological + 2. Dilthey Draft (1924)
            doc[12].insert_text((60, 22), 'NOTES TO PAGES 11-40', fontsize=10)
            doc[12].insert_text((60, 80), '2. Second part intro note.', fontsize=11)
            doc[12].insert_text((60, 210), 'I: Phenomenological Beginnings (1915-19)', fontsize=14)
            doc[12].insert_text((60, 240), '1. Chapter one note.', fontsize=11)
            doc[12].insert_text((60, 450), '2. The Dilthey Draft: "The Concept of Time" (1924)', fontsize=14)
            doc[12].insert_text((60, 480), '1. Chapter two note.', fontsize=11)
            # Page 14: Top-of-page EROTETIC EPILOGUE (y/h ~ 0.078) + APPENDIX B
            doc[13].insert_text((60, 22), 'NOTES TO PAGES 41-60', fontsize=10)
            doc[13].insert_text((60, 58), 'EROTETIC EPILOGUE', fontsize=14)
            doc[13].insert_text((60, 85), '1. Epilogue note.', fontsize=11)
            doc[13].insert_text((60, 500), 'APPENDIX B: TEACHING ACTIVITIES, 1915-30', fontsize=14)
            doc[13].insert_text((60, 530), 'I. OCR roman-one note in Appendix B.', fontsize=11)
            # Page 15: APPENDIX C at top
            doc[14].insert_text((60, 22), 'NOTES TO PAGES 61-70', fontsize=10)
            doc[14].insert_text((60, 58), 'APPENDIX C: DOCUMENTARY CHRONOLOGY', fontsize=14)
            doc[14].insert_text((60, 85), '1. Chronology note.', fontsize=11)
            # Page 16: Trailing blank verso page at end of NOTES
            doc.set_toc([
                [1, 'Introduction', 1],
                [1, 'PART I', 3],
                [2, '1. Phenomenological Beginnings', 5],
                [2, '2. The Dilthey Draft', 7],
                [1, 'EROTETIC EPILOGUE', 9],
                [1, 'Appendixes', 10],
                [1, 'NOTES', 12],
            ])
            doc.save(str(pdf_path))
            doc.close()
            (doc_dir / 'document_profile.json').write_text(json.dumps({'source_page_map': []}))

            extracted = dp_mod.extract_structure_candidates(doc_dir)['candidates']
            titles_roles = [(c['title'], c['role_hint'], c['start_page'], c['end_page']) for c in extracted]
            self.assertEqual(titles_roles, [
                ('Introduction', 'chapter', 1, 2),
                ('PART I', 'part', 3, 4),
                ('1. Phenomenological Beginnings', 'chapter', 5, 6),
                ('2. The Dilthey Draft', 'chapter', 7, 8),
                ('EROTETIC EPILOGUE', 'chapter', 9, 9),
                ('Appendixes', 'chapter', 10, 11),
                ('NOTES', 'notes', 12, 16),
            ])

            resolved = re_mod.resolve_endnotes(str(pdf_path), extracted)
            by_title = {c['title']: c.get('note_pages') for c in resolved}
            self.assertEqual(by_title['Introduction'], [12, 12])
            self.assertEqual(by_title['PART I'], [12, 13])
            self.assertEqual(by_title['1. Phenomenological Beginnings'], [13, 13])
            self.assertEqual(by_title['2. The Dilthey Draft'], [13, 13])
            self.assertEqual(by_title['EROTETIC EPILOGUE'], [14, 14])
            self.assertEqual(by_title['Appendixes'], [14, 15])

    def test_edition_year_superscripts_preserved_and_reverted_when_misanchored(self):
        import page_json_schema as pjs
        import verify_output as vo
        import postprocess_footnotes as pf

        page = {
            'schema_version': 2,
            'book_page': 582,
            'chapter_id': '012',
            'mode': 'vision',
            'reason_fallback': None,
            'regions': ['body'],
            'paragraphs': [
                {
                    'pid': 'p582_1',
                    'kind': 'body',
                    'text': 'Tübingen: Mohr, ²1928; Frankfurt: Klostermann, 1929,[^4]1973; claim[^1].',
                    'markers': [
                        {'anchor': '[^4]', 'kind': 'endnote_num', 'raw_glyph': '⁴'},
                        {'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'},
                    ],
                    'continues_from_prev': False,
                    'continues_to_next': False,
                },
            ],
            'notes_definitions': [],
            'metadata': {'header_removed': None, 'issues': []},
        }
        fixes = pjs.normalize_body_page(page)
        self.assertTrue(any('reverted edition-year anchor' in f for f in fixes))
        self.assertEqual(
            page['paragraphs'][0]['text'],
            'Tübingen: Mohr, ²1928; Frankfurt: Klostermann, 1929,⁴1973; claim[^1].',
        )
        self.assertEqual([m['anchor'] for m in page['paragraphs'][0]['markers']], ['[^1]'])

        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as tf:
            json.dump(page, tf, ensure_ascii=False)
            tmp_name = tf.name
        try:
            ok, errs = verify.verify_body_page(tmp_name, '012')
            self.assertTrue(ok, errs)
        finally:
            Path(tmp_name).unlink(missing_ok=True)

        pf_fixes = pf.fix_bare_superscripts(page)
        self.assertEqual(pf_fixes, [])
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False) as mf:
            mf.write('# Bibliography\n\n(²1928), 1963, ²1983, ³1990.\n')
            md_name = mf.name
        try:
            md_issues = vo.check_file(md_name)
            self.assertFalse(any(k == 'bare_superscript' for k, _ in md_issues), md_issues)
        finally:
            Path(md_name).unlink(missing_ok=True)

    def test_concurrent_notes_merge_and_reconcile_per_page_latest(self):
        import bounded_chapter as bc
        import gate_check as gc
        import mechanical_repairs as mr
        import note_adoption as na

        with tempfile.TemporaryDirectory() as tmp:
            delivery = Path(tmp) / 'chapter_006'
            book = delivery / 'selected/book'
            att529 = delivery / 'attempts/page_529_round_1/book'
            att530 = delivery / 'attempts/page_530_round_1/book'
            for root in (book, att529, att530):
                (root / 'ai_convert/edits/notes').mkdir(parents=True)
                (root / 'ai_convert/edits/body').mkdir(parents=True)

            n529 = {
                'schema_version': 2, 'chapter_id': '006',
                'definitions': [
                    {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Note one.', 'source_page': 529, 'anchor_page': None},
                    {'anchor': '[^2]', 'kind': 'endnote_num', 'displayed_number': '2', 'text': 'Note two.', 'source_page': 529, 'anchor_page': None},
                ],
                'issues': ['p529 ok'],
            }
            n530 = {
                'schema_version': 2, 'chapter_id': '006',
                'definitions': [
                    {'anchor': '[^3]', 'kind': 'endnote_num', 'displayed_number': '3', 'text': 'Note three.', 'source_page': 530, 'anchor_page': None},
                ],
                'issues': ['p530 ok'],
            }
            t529 = json.dumps(n529, ensure_ascii=False, indent=2) + '\n'
            t530 = json.dumps(n530, ensure_ascii=False, indent=2) + '\n'
            h529 = hashlib.sha256(t529.encode()).hexdigest()
            h530 = hashlib.sha256(t530.encode()).hexdigest()
            (att529 / 'ai_convert/edits/notes/chapter_006.json').write_text(t529, encoding='utf-8')
            (att530 / 'ai_convert/edits/notes/chapter_006.json').write_text(t530, encoding='utf-8')
            (att529 / 'ai_convert/worker_audit.jsonl').write_text(
                json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '006', 'pages': [529], 'notes_sha256': h529}) + '\n',
                encoding='utf-8',
            )
            (att530 / 'ai_convert/worker_audit.jsonl').write_text(
                json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '006', 'pages': [530], 'notes_sha256': h530}) + '\n',
                encoding='utf-8',
            )

            # 1. Forward path: merge_attempt merges concurrent sibling note pages cleanly
            bc.merge_attempt(book, att529, '006', 529)
            bc.merge_attempt(book, att530, '006', 530)
            merged_path = book / 'ai_convert/edits/notes/chapter_006.json'
            merged = json.loads(merged_path.read_text(encoding='utf-8'))
            self.assertEqual([d['anchor'] for d in merged['definitions']], ['[^1]', '[^2]', '[^3]'])
            self.assertEqual(gc.accepted_hashes(book)[1]['006'], hashlib.sha256(merged_path.read_bytes()).hexdigest())

            # 2. Forged definition must be rejected by valid_merge_receipt
            forged = dict(merged, definitions=merged['definitions'] + [
                {'anchor': '[^99]', 'kind': 'endnote_num', 'displayed_number': '99', 'text': 'Forged.', 'source_page': 530, 'anchor_page': None}
            ])
            forged_text = json.dumps(forged, ensure_ascii=False, indent=2) + '\n'
            self.assertFalse(na.valid_merge_receipt({
                'task': 'merged_notes_attempts',
                'input_policy': 'merged_notes_attempts_v1',
                'chapter': '006',
                'notes_before_json': t530,
                'notes_after_json': forged_text,
                'notes_sha256': hashlib.sha256(forged_text.encode()).hexdigest(),
                'sources': [{'sha256': h529}, {'sha256': h530}],
            }, h530, book, {h529, h530}))

        # 3. Retroactive recovery must respect per-page latest round (never resurrecting removed round-1 foreign notes)
        with tempfile.TemporaryDirectory() as tmp:
            delivery = Path(tmp) / 'chapter_011'
            book = delivery / 'selected/book'
            att1 = delivery / 'attempts/page_548_round_1/book'
            att2 = delivery / 'attempts/page_548_round_2/book'
            for root in (book, att1, att2):
                (root / 'ai_convert/edits/notes').mkdir(parents=True)
            r1 = {'schema_version': 2, 'chapter_id': '011', 'definitions': [
                {'anchor': '[^24]', 'kind': 'endnote_num', 'displayed_number': '24', 'text': 'Foreign prev ch.', 'source_page': 548, 'anchor_page': None},
                {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Real note.', 'source_page': 548, 'anchor_page': None},
            ]}
            r2 = {'schema_version': 2, 'chapter_id': '011', 'definitions': [
                {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Real note.', 'source_page': 548, 'anchor_page': None},
            ]}
            t1, t2 = json.dumps(r1, indent=2) + '\n', json.dumps(r2, indent=2) + '\n'
            h1, h2 = hashlib.sha256(t1.encode()).hexdigest(), hashlib.sha256(t2.encode()).hexdigest()
            (att1 / 'ai_convert/edits/notes/chapter_011.json').write_text(t1, encoding='utf-8')
            (att2 / 'ai_convert/edits/notes/chapter_011.json').write_text(t2, encoding='utf-8')
            (book / 'ai_convert/edits/notes/chapter_011.json').write_text(t2, encoding='utf-8')
            (book / 'ai_convert/worker_audit.jsonl').write_text(
                json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '011', 'pages': [548], 'notes_sha256': h1}) + '\n'
                + json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '011', 'pages': [548], 'notes_sha256': h2}) + '\n',
                encoding='utf-8',
            )
            self.assertFalse(mr._reconcile_notes_attempts(book, '011'))
            self.assertEqual([d['anchor'] for d in json.loads((book / 'ai_convert/edits/notes/chapter_011.json').read_text())['definitions']], ['[^1]'])

    def test_remove_definition_and_section_rekey_with_marker_scope(self):
        import gate_check as gc
        import marker_evidence as me
        import source_checked_edit as sce

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_019/selected/book'
            (book / 'ai_convert/edits/body').mkdir(parents=True)
            (book / 'ai_convert/edits/notes').mkdir(parents=True)
            (book / 'ai_convert/page_images').mkdir(parents=True)
            (book / 'ai_convert/book_analysis.json').write_text(json.dumps({'note_numbering': 'per_chapter'}))
            (book / 'ai_convert/chapters.json').write_text(json.dumps([
                {'id': '019', 'start_page': 476, 'end_page': 492, 'note_pages': [566, 578]}
            ]))
            for p in (476, 492, 566, 578):
                (book / f'ai_convert/page_images/page_{p:03d}.png').write_bytes(f'img-{p}'.encode())
            rows = []
            for p, title in ((476, 'Appendix B[^1].'), (492, 'Appendix C[^1].')):
                body = {'book_page': p, 'paragraphs': [{
                    'pid': f'p{p}_1', 'kind': 'body', 'text': title,
                    'markers': [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'}],
                    'continues_from_prev': False, 'continues_to_next': False,
                }]}
                raw = json.dumps(body, indent=2) + '\n'
                (book / f'ai_convert/edits/body/page_{p:03d}.json').write_text(raw)
                rows.append({'task': 'body', 'status': 'ok', 'chapter': '019', 'pages': [p],
                             'input_policy': 'image_first_no_ocr_v1',
                             'body_hashes': {f'page_{p:03d}.json': hashlib.sha256(raw.encode()).hexdigest()}})
            notes_init = {'schema_version': 2, 'chapter_id': '019', 'definitions': [
                {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Note B1.', 'source_page': 566, 'anchor_page': None},
                {'anchor': '[^99]', 'kind': 'endnote_num', 'displayed_number': '99', 'text': 'Foreign note.', 'source_page': 566, 'anchor_page': None},
            ]}
            nraw = json.dumps(notes_init, indent=2) + '\n'
            npath = book / 'ai_convert/edits/notes/chapter_019.json'
            npath.write_text(nraw)
            rows.append({'task': 'notes', 'status': 'ok', 'chapter': '019', 'pages': [566],
                         'notes_sha256': hashlib.sha256(nraw.encode()).hexdigest()})
            (book / 'ai_convert/worker_audit.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))

            # 1. remove_definition blocks referenced anchor and deletes unreferenced foreign anchor
            with self.assertRaisesRegex(ValueError, 'definition_is_referenced'):
                sce.apply(book, {'chapter': '019', 'type': 'remove_definition', 'anchor': '[^1]', 'source_page': 566,
                                 'status': 'source_checked_not_yet_applied', 'basis': 'ref check'})
            sce.apply(book, {'chapter': '019', 'type': 'remove_definition', 'anchor': '[^99]', 'source_page': 566,
                             'status': 'source_checked_not_yet_applied', 'basis': 'foreign note on shared page'})
            self.assertEqual([d['anchor'] for d in json.loads(npath.read_text())['definitions']], ['[^1]'])

            # 2. rekey_body_markers + rekey_section_notes clear repeated_printed_label across sections
            sce.apply(book, {'chapter': '019', 'type': 'rekey_body_markers', 'page': 476, 'prefix': 'B',
                             'status': 'source_checked_not_yet_applied', 'basis': 'Appendix B prefix'})
            sce.apply(book, {'chapter': '019', 'type': 'rekey_body_markers', 'page': 492, 'prefix': 'C',
                             'status': 'source_checked_not_yet_applied', 'basis': 'Appendix C prefix'})
            sce.apply(book, {'chapter': '019', 'type': 'rekey_section_notes', 'source_pages': [566, 578],
                             'definitions': [
                                 {'anchor': '[^B1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Note B1.', 'source_page': 566, 'anchor_page': None},
                                 {'anchor': '[^C1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Note C1.', 'source_page': 578, 'anchor_page': None},
                             ],
                             'status': 'source_checked_not_yet_applied', 'basis': 'section-scoped appendix notes'})
            self.assertEqual(gc.accepted_hashes(book)[1]['019'], hashlib.sha256(npath.read_bytes()).hexdigest())
            report = me.review_chapter(book, '019', persist=False)
            self.assertEqual(report['status'], 'clear', report['conflicts'])

    def test_attempt_provenance_and_concurrent_round2_note_merge(self):
        import bounded_chapter as bc
        import gate_check as gc
        import provenance_bytes as pb

        with tempfile.TemporaryDirectory() as tmp:
            delivery = Path(tmp) / 'chapter_001'
            book = delivery / 'selected/book'
            att1_p7 = delivery / 'attempts/page_007_round_1/book'
            att1_p8 = delivery / 'attempts/page_008_round_1/book'
            att2_p7 = delivery / 'attempts/page_007_round_2/book'
            att2_p8 = delivery / 'attempts/page_008_round_2/book'
            att2_p13 = delivery / 'attempts/page_013_round_2/book'
            for root in (book, att1_p7, att1_p8, att2_p7, att2_p8, att2_p13):
                (root / 'ai_convert/edits/body').mkdir(parents=True)
                (root / 'ai_convert/edits/notes').mkdir(parents=True)

            # Seed Round 1 merged notes on selected/book and att2_p13
            d7 = {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Note seven.', 'source_page': 7, 'anchor_page': None}
            d8 = {'anchor': '[^2]', 'kind': 'endnote_num', 'displayed_number': '2', 'text': 'Note eight’s old.', 'source_page': 8, 'anchor_page': None}
            n7_r1 = json.dumps({'schema_version': 2, 'chapter_id': '001', 'definitions': [d7]}, ensure_ascii=False, indent=2) + '\n'
            n8_r1 = json.dumps({'schema_version': 2, 'chapter_id': '001', 'definitions': [d8]}, ensure_ascii=False, indent=2) + '\n'
            h7_r1 = hashlib.sha256(n7_r1.encode()).hexdigest()
            h8_r1 = hashlib.sha256(n8_r1.encode()).hexdigest()
            (att1_p7 / 'ai_convert/edits/notes/chapter_001.json').write_text(n7_r1, encoding='utf-8')
            (att1_p8 / 'ai_convert/edits/notes/chapter_001.json').write_text(n8_r1, encoding='utf-8')

            merged_r1 = json.dumps({'schema_version': 2, 'chapter_id': '001', 'definitions': [d7, d8]}, ensure_ascii=False, indent=2) + '\n'
            h_merged_r1 = hashlib.sha256(merged_r1.encode()).hexdigest()
            merge_row = {
                'task': 'merged_notes_attempts', 'input_policy': 'merged_notes_attempts_v1', 'status': 'repaired',
                'chapter': '001', 'notes_before_json': n8_r1, 'notes_after_json': merged_r1,
                'notes_sha256': h_merged_r1, 'sources': [{'sha256': h7_r1}, {'sha256': h8_r1}],
            }
            audit_r1 = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in (
                {'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [7], 'notes_sha256': h7_r1},
                {'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [8], 'notes_sha256': h8_r1},
                merge_row,
            ))

            # 1. provenance_bytes resolves sibling attempt snapshots from inside attempts/*/book
            (att2_p13 / 'ai_convert/edits/notes/chapter_001.json').write_text(merged_r1, encoding='utf-8')
            (att2_p13 / 'ai_convert/worker_audit.jsonl').write_text(audit_r1, encoding='utf-8')
            self.assertEqual(pb.text_for_sha(att2_p13, 'chapter_001.json', h7_r1, notes=True, audit_keys=('notes_before_json', 'notes_after_json')), n7_r1)
            self.assertEqual(gc.accepted_hashes(att2_p13)[1]['001'], h_merged_r1)

            # 2. Concurrent Round 2: page 8 updates [^2], page 7 updates [^1]; merge_attempt preserves both
            (book / 'ai_convert/edits/notes/chapter_001.json').write_text(merged_r1, encoding='utf-8')
            (book / 'ai_convert/worker_audit.jsonl').write_text(audit_r1, encoding='utf-8')
            b13 = json.dumps({'book_page': 13, 'paragraphs': [{'pid': 'p013_1', 'kind': 'body', 'text': 'Same.'}]}, indent=2) + '\n'
            (book / 'ai_convert/edits/body/page_013.json').write_text(b13, encoding='utf-8')
            (att2_p13 / 'ai_convert/edits/body/page_013.json').write_text(b13, encoding='utf-8')

            d8_new = dict(d8, text="Note eight's new.")
            d7_new = dict(d7, text='Note seven fixed.')
            n8_r2 = json.dumps({'schema_version': 2, 'chapter_id': '001', 'definitions': [d7, d8_new]}, ensure_ascii=False, indent=2) + '\n'
            n7_r2 = json.dumps({'schema_version': 2, 'chapter_id': '001', 'definitions': [d7_new, d8]}, ensure_ascii=False, indent=2) + '\n'
            h8_r2 = hashlib.sha256(n8_r2.encode()).hexdigest()
            h7_r2 = hashlib.sha256(n7_r2.encode()).hexdigest()
            (att2_p8 / 'ai_convert/edits/notes/chapter_001.json').write_text(n8_r2, encoding='utf-8')
            (att2_p7 / 'ai_convert/edits/notes/chapter_001.json').write_text(n7_r2, encoding='utf-8')
            (att2_p8 / 'ai_convert/worker_audit.jsonl').write_text(
                audit_r1 + json.dumps({'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [8], 'notes_sha256': h8_r2}, ensure_ascii=False) + '\n',
                encoding='utf-8',
            )
            (att2_p7 / 'ai_convert/worker_audit.jsonl').write_text(
                audit_r1 + json.dumps({'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [7], 'notes_sha256': h7_r2}, ensure_ascii=False) + '\n',
                encoding='utf-8',
            )
            bc.merge_attempt(book, att2_p8, '001', 8)
            bc.merge_attempt(book, att2_p7, '001', 7)

            final_notes_path = book / 'ai_convert/edits/notes/chapter_001.json'
            final_defs = {d['anchor']: d['text'] for d in json.loads(final_notes_path.read_text(encoding='utf-8'))['definitions']}
            self.assertEqual(final_defs['[^1]'], 'Note seven fixed.')
            self.assertEqual(final_defs['[^2]'], "Note eight's new.")
            self.assertEqual(gc.accepted_hashes(book)[1]['001'], hashlib.sha256(final_notes_path.read_bytes()).hexdigest())

            # 3. No-op attempt on page 13 stays no_content_change even though book notes moved forward
            selected, reason = bc.select_attempt(book, att2_p13, '001', 'body', 13, [], [], initial_notes_sha=h_merged_r1)
            self.assertFalse(selected)
            self.assertEqual(reason, 'no_content_change')

    def test_resolve_endnotes_part_grouped_notes_to_pages_and_ocr_parte(self):
        import importlib.util
        import fitz

        re_path = Path(__file__).resolve().parents[1] / 'runtime' / 'resolve_endnotes.py'
        re_spec = importlib.util.spec_from_file_location('resolve_endnotes_mod', re_path)
        re_mod = importlib.util.module_from_spec(re_spec)
        re_spec.loader.exec_module(re_mod)

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / 'source.pdf'
            doc = fitz.open()
            for _ in range(21):
                doc.new_page(width=500, height=750)
            # Body pages 5..16 carry printed page numbers offset by 4 (p5->1 .. p16->12)
            for pno in range(5, 17):
                doc[pno - 1].insert_text((420, 30), str(pno - 4), fontsize=10)
            # Notes pages 17..21: Part-grouped (Introduction + PARTE Great Britain) with NOTES TO PAGES headers
            doc[16].insert_text((60, 100), 'Notes', fontsize=16)
            doc[16].insert_text((60, 140), 'Introduction', fontsize=13)
            doc[16].insert_text((60, 170), '1 Note one.', fontsize=10)
            doc[17].insert_text((60, 28), 'NOTES TO PAGES 1-4', fontsize=10)
            doc[17].insert_text((60, 80), '2 Note two.', fontsize=10)
            doc[18].insert_text((60, 28), 'NOTES TO PAGES 5-7', fontsize=10)
            doc[18].insert_text((60, 60), 'continuation of intro note 2.', fontsize=10)
            doc[18].insert_text((60, 110), 'PARTE Great Britain', fontsize=13)
            doc[18].insert_text((60, 140), '1 Part I note.', fontsize=10)
            doc[19].insert_text((60, 28), 'NOTES TO PAGE 8', fontsize=10)
            doc[19].insert_text((60, 80), '20 Ch1 end note.', fontsize=10)
            doc[20].insert_text((60, 28), 'NOTES TO PAGES 9-12', fontsize=10)
            doc[20].insert_text((60, 80), '21 Ch2 note.', fontsize=10)
            doc.save(str(pdf_path))
            doc.close()

            chapters = [
                {'id': '001', 'title': 'Front Matter', 'start_page': 1, 'end_page': 4, 'note_pages': None},
                {'id': '002', 'title': 'Introduction', 'start_page': 5, 'end_page': 8, 'note_pages': None},
                {'id': '003', 'title': '1 First Chapter', 'start_page': 9, 'end_page': 12, 'note_pages': None},
                {'id': '004', 'title': '2 Second Chapter', 'start_page': 13, 'end_page': 16, 'note_pages': None},
                {'id': '005', 'title': 'Notes', 'start_page': 17, 'end_page': 21, 'note_pages': None},
            ]
            resolved = re_mod.resolve_endnotes(str(pdf_path), chapters)
            by_id = {c['id']: c.get('note_pages') for c in resolved}
            self.assertIsNone(by_id['001'])
            self.assertEqual(by_id['002'], [17, 19])
            self.assertEqual(by_id['003'], [19, 20])
            self.assertEqual(by_id['004'], [21, 21])
            self.assertEqual(resolved[4].get('role_hint'), 'notes')

    def test_gate_phase2_blocks_book_end_notes_missing_note_pages_or_standalone_notes(self):
        import gate_check as gc
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp)
            ai = book / 'ai_convert'
            (ai / 'page_images').mkdir(parents=True)
            (ai / 'ocr-policy.json').write_text(json.dumps({'mode': 'on-demand-regions'}), encoding='utf-8')
            doc = fitz.open()
            for pno in range(1, 7):
                doc.new_page(width=200, height=300)
                (ai / 'page_images' / f'page_{pno:03d}.png').write_bytes(b'png')
            doc.save(str(book / 'source.pdf'))
            doc.close()
            (ai / 'book_analysis.json').write_text(json.dumps({
                'book_type': 'endnote_only',
                'note_location': 'book_end_notes',
                'note_numbering': 'per_chapter',
                'language': 'en',
            }), encoding='utf-8')
            (ai / 'toc.json').write_text(json.dumps([
                {'title': 'Chapter 1', 'printed_start': 1, 'target_pdf_page': 1, 'offset': 0, 'role_hint': 'chapter'},
                {'title': 'Notes', 'printed_start': 5, 'target_pdf_page': 5, 'offset': 0, 'role_hint': 'endnotes'},
            ]), encoding='utf-8')
            (ai / 'chapters.json').write_text(json.dumps([
                {'id': '001', 'title': 'Chapter 1', 'start_page': 1, 'end_page': 4, 'note_pages': None},
                {'id': '002', 'title': 'Notes', 'start_page': 5, 'end_page': 6, 'note_pages': None},
            ]), encoding='utf-8')

            errs = gc.gate_phase2(str(book))
            self.assertTrue(any('不能将尾注区' in e and e.startswith('BLOCKED:') for e in errs), errs)
            self.assertTrue(any('均未设置 note_pages' in e and e.startswith('BLOCKED:') for e in errs), errs)

            (ai / 'chapters.json').write_text(json.dumps([
                {'id': '001', 'title': 'Chapter 1', 'start_page': 1, 'end_page': 4, 'note_pages': [5, 6]},
            ]), encoding='utf-8')
            errs_ok = gc.gate_phase2(str(book))
            self.assertFalse(any(e.startswith('BLOCKED:') for e in errs_ok), errs_ok)

    def test_build_notes_prompt_includes_shared_boundary_instructions(self):
        import worker_call as wc

        prompt = wc.build_notes_prompt(
            [312, 313, 314],
            '003',
            '[^N]',
            chapter_title='1 The Sequestration of Irrationality',
            chapter_info={'start_page': 27, 'end_page': 41, 'note_pages': [312, 314]},
            prev_title='Introduction',
            next_title='2 Industrial Revolution',
        )
        self.assertIn('【起始边界提示】', prompt)
        self.assertIn('【结束边界提示】', prompt)
        self.assertIn('Introduction', prompt)
        self.assertIn('2 Industrial Revolution', prompt)

    def test_migrate_book_endnotes_preserves_provenance_and_initial_adoption(self):
        import importlib.util
        import fitz
        import gate_check as gc

        mbe_path = Path(__file__).resolve().parents[1] / 'runtime' / 'migrate_book_endnotes.py'
        spec = importlib.util.spec_from_file_location('migrate_book_endnotes_mod', mbe_path)
        mbe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mbe)

        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp) / 'document'
            ai = doc_dir / 'ai_convert'
            (ai / 'page_images').mkdir(parents=True)
            (ai / 'ocr-policy.json').write_text(json.dumps({'mode': 'on-demand-regions'}), encoding='utf-8')
            pdf_doc = fitz.open()
            for pno in range(1, 7):
                pdf_doc.new_page(width=400, height=600)
                if pno <= 4:
                    pdf_doc[pno - 1].insert_text((350, 25), str(pno), fontsize=10)
                (ai / 'page_images' / f'page_{pno:03d}.png').write_bytes(b'png')
            pdf_doc[4].insert_text((50, 25), 'NOTES TO PAGES 1-2', fontsize=10)
            pdf_doc[4].insert_text((50, 80), 'Introduction', fontsize=12)
            pdf_doc[5].insert_text((50, 25), 'NOTES TO PAGES 3-4', fontsize=10)
            pdf_doc[5].insert_text((50, 80), 'PART I: Britain', fontsize=12)
            pdf_doc.save(str(doc_dir / 'source.pdf'))
            pdf_doc.close()

            (ai / 'book_analysis.json').write_text(json.dumps({
                'book_type': 'endnote_only', 'note_location': 'book_end_notes',
                'note_numbering': 'per_chapter', 'language': 'en',
            }), encoding='utf-8')
            (ai / 'toc.json').write_text(json.dumps([
                {'title': 'Introduction', 'printed_start': 1, 'target_pdf_page': 1, 'offset': 0, 'role_hint': 'chapter'},
                {'title': '1 Chapter One', 'printed_start': 3, 'target_pdf_page': 3, 'offset': 0, 'role_hint': 'chapter'},
                {'title': 'Notes', 'printed_start': 5, 'target_pdf_page': 5, 'offset': 0, 'role_hint': 'back_matter'},
            ]), encoding='utf-8')
            chapters = [
                {'id': '001', 'title': 'Introduction', 'start_page': 1, 'end_page': 2, 'note_pages': None},
                {'id': '002', 'title': '1 Chapter One', 'start_page': 3, 'end_page': 4, 'note_pages': None},
                {'id': '003', 'title': 'Notes', 'start_page': 5, 'end_page': 6, 'note_pages': None},
            ]
            (ai / 'chapters.json').write_text(json.dumps(chapters), encoding='utf-8')

            def seed_delivery(cid, page_objs):
                deliv = ai / 'delivery' / f'chapter_{cid}'
                book = deliv / 'selected/book'
                (book / 'ai_convert/edits/body').mkdir(parents=True)
                (book / 'ai_convert/page_images').mkdir(parents=True)
                (book / 'ai_convert/chapters.json').write_text(json.dumps(chapters), encoding='utf-8')
                (book / 'ai_convert/book_analysis.json').write_text((ai / 'book_analysis.json').read_text(), encoding='utf-8')
                audit_lines = []
                for pno, obj in page_objs.items():
                    (book / f'ai_convert/page_images/page_{pno:03d}.png').write_bytes(b'png')
                    raw = json.dumps(obj, ensure_ascii=False, indent=2) + '\n'
                    (book / f'ai_convert/edits/body/page_{pno:03d}.json').write_text(raw, encoding='utf-8')
                    audit_lines.append(json.dumps({
                        'task': 'body', 'status': 'ok', 'chapter': cid, 'pages': [pno],
                        'input_policy': 'image_first_no_ocr_v1',
                        'body_hashes': {f'page_{pno:03d}.json': hashlib.sha256(raw.encode()).hexdigest()},
                    }, ensure_ascii=False))
                (book / 'ai_convert/worker_audit.jsonl').write_text('\n'.join(audit_lines) + '\n', encoding='utf-8')
                (deliv / 'state.json').write_text(json.dumps({
                    'source': str(doc_dir), 'chapter': cid, 'book': str(book), 'finished': True,
                    'source_hashes': {'ai_convert/chapters.json': hashlib.sha256((ai / 'chapters.json').read_bytes()).hexdigest()},
                }), encoding='utf-8')

            seed_delivery('001', {
                1: {'schema_version': 2, 'book_page': 1, 'chapter_id': '001', 'mode': 'vision', 'regions': ['body'],
                    'paragraphs': [{'pid': 'p001_1', 'kind': 'body', 'text': 'Intro[^1].', 'markers': [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'}], 'continues_from_prev': False, 'continues_to_next': False}],
                    'notes_definitions': [], 'metadata': {'issues': []}},
                2: {'schema_version': 2, 'book_page': 2, 'chapter_id': '001', 'mode': 'vision', 'regions': ['body'],
                    'paragraphs': [{'pid': 'p002_1', 'kind': 'body', 'text': 'End.', 'markers': [], 'continues_from_prev': False, 'continues_to_next': False}],
                    'notes_definitions': [], 'metadata': {'issues': []}},
            })
            seed_delivery('002', {
                3: {'schema_version': 2, 'book_page': 3, 'chapter_id': '002', 'mode': 'vision', 'regions': ['body'],
                    'paragraphs': [{'pid': 'p003_1', 'kind': 'body', 'text': 'Ch1[^1].', 'markers': [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'}], 'continues_from_prev': False, 'continues_to_next': False}],
                    'notes_definitions': [], 'metadata': {'issues': []}},
                4: {'schema_version': 2, 'book_page': 4, 'chapter_id': '002', 'mode': 'vision', 'regions': ['body'],
                    'paragraphs': [{'pid': 'p004_1', 'kind': 'body', 'text': 'Fin.', 'markers': [], 'continues_from_prev': False, 'continues_to_next': False}],
                    'notes_definitions': [], 'metadata': {'issues': []}},
            })
            seed_delivery('003', {
                5: {'schema_version': 2, 'book_page': 5, 'chapter_id': '003', 'mode': 'vision', 'regions': ['endnotes'],
                    'paragraphs': [], 'notes_definitions': [{'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Intro note.', 'source_page': 5, 'anchor_page': None}],
                    'metadata': {'issues': []}},
                6: {'schema_version': 2, 'book_page': 6, 'chapter_id': '003', 'mode': 'vision', 'regions': ['endnotes'],
                    'paragraphs': [], 'notes_definitions': [{'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1', 'text': 'Ch1 note.', 'source_page': 6, 'anchor_page': None}],
                    'metadata': {'issues': []}},
            })

            res = mbe.migrate(str(RUNTIME), str(doc_dir), notes_chapter_id='003')
            self.assertEqual(res['archived_notes_chapter'], '003')
            self.assertEqual(res['migrated']['001']['adopted'], 1)
            self.assertEqual(res['migrated']['002']['adopted'], 1)
            for cid, expected_text in (('001', 'Intro note.'), ('002', 'Ch1 note.')):
                book = ai / 'delivery' / f'chapter_{cid}/selected/book'
                notes_data = json.loads((book / f'ai_convert/edits/notes/chapter_{cid}.json').read_text(encoding='utf-8'))
                self.assertEqual(notes_data['definitions'][0]['text'], expected_text)
                self.assertEqual(gc.check_body_provenance(str(book), json.loads((book / 'ai_convert/chapters.json').read_text()), {cid}), [])
            self.assertFalse(any(e.startswith('BLOCKED:') for e in gc.gate_phase2(str(doc_dir))))

    def test_auto_join_notes_continuations_and_page_tagged_issues(self):
        import gate_check as gc
        import mechanical_repairs as mr
        import worker_call as wc

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp)
            ai = book / 'ai_convert'
            (ai / 'edits/notes').mkdir(parents=True)
            (ai / 'edits/body').mkdir(parents=True)
            (ai / 'page_images').mkdir(parents=True)
            (ai / 'page_images/page_309.png').write_bytes(b'img309')
            (ai / 'page_images/page_310.png').write_bytes(b'img310')

            # Page 309 ends mid-sentence on [^13]
            wc.append_notes(str(book), '002', [
                {'anchor': '[^13]', 'kind': 'endnote_num', 'displayed_number': '13',
                 'text': 'Holds the dual position', 'source_page': 309, 'anchor_page': None},
            ], source_pages=[309])
            # Page 310 starts with unnumbered continuation (without page prefix)
            wc.append_notes(str(book), '002', [
                {'anchor': '[^14]', 'kind': 'endnote_num', 'displayed_number': '14',
                 'text': 'Next complete note.', 'source_page': 310, 'anchor_page': None},
            ], source_pages=[310], issues=['unnumbered continuation at top of footnote area: of both sciences.'])

            notes_path = ai / 'edits/notes/chapter_002.json'
            raw_before = notes_path.read_text(encoding='utf-8')
            data_before = json.loads(raw_before)
            self.assertTrue(any(i.startswith('page 310: unnumbered continuation') for i in data_before.get('issues', [])))
            (ai / 'worker_audit.jsonl').write_text(json.dumps({
                'task': 'notes', 'status': 'ok', 'chapter': '002', 'pages': [310],
                'notes_sha256': hashlib.sha256(raw_before.encode('utf-8')).hexdigest(),
            }) + '\n', encoding='utf-8')

            joined = mr._auto_join_notes_continuations(book, '002')
            self.assertEqual(joined, 1)
            data_after = json.loads(notes_path.read_text(encoding='utf-8'))
            d13 = next(d for d in data_after['definitions'] if d['anchor'] == '[^13]')
            self.assertEqual(d13['text'], 'Holds the dual position of both sciences.')
            self.assertEqual(d13['continued_on_page'], 310)
            self.assertEqual(
                gc.accepted_hashes(str(book))[1]['002'],
                hashlib.sha256(notes_path.read_bytes()).hexdigest(),
            )

    def test_shared_boundary_notes_filter_and_body_before_notes_order(self):
        import bounded_chapter as bc
        import worker_call as wc

        # 1. jobs_for puts body before notes
        jobs = bc.jobs_for({'start_page': 42, 'end_page': 44, 'note_pages': [314, 315]}, {'note_location': 'book_end_notes'})
        self.assertEqual(jobs, [('body', 42), ('body', 43), ('body', 44), ('notes', 314), ('notes', 315)])

        chapters = [
            {'id': '002', 'title': 'Introduction', 'start_page': 9, 'end_page': 26, 'note_pages': [309, 312]},
            {'id': '003', 'title': '1 Sequestration', 'start_page': 27, 'end_page': 41, 'note_pages': [312, 314]},
            {'id': '004', 'title': '2 Industrial Rev', 'start_page': 42, 'end_page': 71, 'note_pages': [314, 317]},
            {'id': '005', 'title': '3 Reform', 'start_page': 72, 'end_page': 104, 'note_pages': [317, 321]},
        ]

        # 2. Leading shared page (p.314 for ch004, body anchors [^36]..[^99]): drops [^35], keeps [^36], [^69]
        issues = []
        p314_defs = [
            {'anchor': '[^35]', 'source_page': 314, 'text': 'Ch3 last.'},
            {'anchor': '[^36]', 'source_page': 314, 'text': 'Ch4 first.'},
            {'anchor': '[^69]', 'source_page': 314, 'text': 'Interior note even if body missed 69.'},
        ]
        kept = wc._filter_shared_boundary_definitions(
            p314_defs, [314], chapters[2], chapters, ['[^36]', '[^99]'], issues
        )
        self.assertEqual([d['anchor'] for d in kept], ['[^36]', '[^69]'])
        self.assertTrue(any('[^35]' in i for i in issues))

        # 3. Trailing shared page (p.317 for ch004): drops [^100]..[^101]
        issues2 = []
        p317_defs = [
            {'anchor': '[^98]', 'source_page': 317, 'text': 'Ch4.'},
            {'anchor': '[^99]', 'source_page': 317, 'text': 'Ch4 last.'},
            {'anchor': '[^100]', 'source_page': 317, 'text': 'Ch5 first.'},
        ]
        kept2 = wc._filter_shared_boundary_definitions(
            p317_defs, [317], chapters[2], chapters, ['[^36]', '[^99]'], issues2
        )
        self.assertEqual([d['anchor'] for d in kept2], ['[^98]', '[^99]'])

        # 4. Trailing shared page with full-page restart at 1 (p.312 for ch002, body [^1]..[^42]): drops Part I [^1]..[^2]
        issues3 = []
        p312_defs = [
            {'anchor': '[^1]', 'source_page': 312, 'text': 'Part I note 1.'},
            {'anchor': '[^2]', 'source_page': 312, 'text': 'Part I note 2.'},
        ]
        kept3 = wc._filter_shared_boundary_definitions(
            p312_defs, [312], chapters[0], chapters, ['[^1]', '[^42]'], issues3
        )
        self.assertEqual(kept3, [])

        # 5. build_notes_prompt includes expected_anchors and continuation_next_page hints
        prompt = wc.build_notes_prompt(
            [314], '004', '[^N]', chapter_title='2 Industrial Rev',
            chapter_info=chapters[2], prev_title='1 Sequestration', next_title='3 Reform',
            expected_anchors=['[^36]', '[^99]'], continuation_next_page=315,
        )
        self.assertIn('【本章正文已识别的尾注编号范围】[^36]–[^99]', prompt)
        self.assertIn('【跨页续段参考页】', prompt)
        self.assertIn('PDF 第 315 页', prompt)

    def test_structure_extraction_classifies_underscore_and_front_abbreviations(self):
        import importlib.util
        import fitz

        dp_path = RUNTIME.parents[3] / 'document_pipeline.py'
        spec = importlib.util.spec_from_file_location('document_pipeline_mod', dp_path)
        dp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dp_mod)

        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp)
            pdf_path = doc_dir / 'source.pdf'
            doc = fitz.open()
            for _ in range(25):
                doc.new_page(width=432, height=646)
            doc.set_toc([
                [1, 'Copyright_page', 2],
                [1, 'Epigraph', 8],
                [1, 'Contents', 10],
                [1, 'Acknowledgements', 12],
                [1, 'List of Abbreviations of Works by Heidegger', 14],
                [1, 'Introduction', 18],
                [1, 'Bibliography', 22],
                [1, 'Index', 24],
            ])
            doc.save(str(pdf_path))
            doc.close()
            (doc_dir / 'document_profile.json').write_text(json.dumps({'source_page_map': []}))

            extracted = dp_mod.extract_structure_candidates(doc_dir)['candidates']
            roles = {c['title']: c['role_hint'] for c in extracted}
            self.assertEqual(roles['Front Matter'], 'front_matter')
            self.assertEqual(roles['Copyright_page'], 'front_matter')
            self.assertEqual(roles['Epigraph'], 'front_matter')
            self.assertEqual(roles['Contents'], 'front_matter')
            self.assertEqual(roles['Acknowledgements'], 'front_matter')
            self.assertEqual(roles['List of Abbreviations of Works by Heidegger'], 'front_matter')
            self.assertEqual(roles['Introduction'], 'chapter')
            self.assertEqual(roles['Bibliography'], 'back_matter')
            self.assertEqual(roles['Index'], 'back_matter')

    def test_printed_toc_fallback_and_ocr_notes_to_pages_fixes(self):
        import importlib.util
        import fitz

        dp_path = RUNTIME.parents[3] / 'document_pipeline.py'
        dp_spec = importlib.util.spec_from_file_location('document_pipeline_mod2', dp_path)
        dp_mod = importlib.util.module_from_spec(dp_spec)
        dp_spec.loader.exec_module(dp_mod)

        re_path = Path(__file__).resolve().parents[1] / 'runtime' / 'resolve_endnotes.py'
        re_spec = importlib.util.spec_from_file_location('resolve_endnotes_mod2', re_path)
        re_mod = importlib.util.module_from_spec(re_spec)
        re_spec.loader.exec_module(re_mod)

        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp)
            pdf_path = doc_dir / 'source.pdf'
            doc = fitz.open()
            for _ in range(130):
                doc.new_page(width=432, height=646)
            # Contents on page 5 with Roman front matter + Arabic body + Acknowledging chapter title
            doc[4].insert_text((55, 80), 'Contents', fontsize=14)
            doc[4].insert_text((55, 110), 'Acknowledgments', fontsize=10)
            doc[4].insert_text((320, 110), 'vii', fontsize=10)
            doc[4].insert_text((55, 130), 'Introduction: Shared World', fontsize=10)
            doc[4].insert_text((320, 130), '1', fontsize=10)
            doc[4].insert_text((55, 150), '1 Acknowledging the Other', fontsize=10)
            doc[4].insert_text((320, 150), '11', fontsize=10)
            doc[4].insert_text((55, 170), '2 Authenticity', fontsize=10)
            doc[4].insert_text((320, 170), '25', fontsize=10)
            doc[4].insert_text((55, 190), 'Conclusion', fontsize=10)
            doc[4].insert_text((320, 190), '41', fontsize=10)
            doc[4].insert_text((55, 210), 'Notes', fontsize=10)
            doc[4].insert_text((320, 210), '45', fontsize=10)
            doc[4].insert_text((55, 230), 'Bibliography', fontsize=10)
            doc[4].insert_text((320, 230), '50', fontsize=10)

            # Front matter roman page vii = pdf page 7 (offset 0)
            doc[6].insert_text((55, 60), 'Acknowledgments', fontsize=12)
            doc[7].insert_text((55, 30), 'viii', fontsize=10)
            # Body starts at PDF page 11 = printed page 1 (offset 10)
            doc[10].insert_text((55, 60), 'Introduction: Shared World', fontsize=12)
            doc[20].insert_text((55, 60), '1 Acknowledging the Other', fontsize=12)
            doc[34].insert_text((55, 60), '2 Authenticity', fontsize=12)
            doc[50].insert_text((55, 60), 'Conclusion', fontsize=12)
            for pno in range(12, 55):
                doc[pno - 1].insert_text((55, 25), str(pno - 10), fontsize=9)
            # Notes pages 55..60 (printed 45..50): no section headings, only NOTES TO PAGES + OCR quirks
            doc[54].insert_text((55, 60), 'Notes', fontsize=13)
            doc[54].insert_text((55, 100), '1. Intro note.', fontsize=10)
            doc[55].insert_text((55, 24), 'NOTES TO PAGES 6-14', fontsize=9)
            doc[55].insert_text((55, 100), '2. Ch1 note.', fontsize=10)
            doc[56].insert_text((55, 24), 'NOTES TO PAGES 15', fontsize=9)
            doc[56].insert_text((170, 24), '22', fontsize=9)
            doc[56].insert_text((55, 100), '3. Ch1 later note.', fontsize=10)
            # Prose word "conclusion" must NOT trigger a section break
            doc[56].insert_text((55, 150), 'reaches this conclusion because he assumes too much.', fontsize=10)
            doc[57].insert_text((55, 24), 'NOTES Ta PAGES 25-32', fontsize=9)
            doc[57].insert_text((55, 100), '4. Ch2 note.', fontsize=10)
            doc[58].insert_text((55, 24), 'NOTES TO PAGES 33-40', fontsize=9)
            doc[58].insert_text((55, 100), '5. Ch2 later note.', fontsize=10)

            # Coarse numeric-only bookmarks ("001", "002", "003") should be ignored so printed Contents wins
            doc.set_toc([[1, '001', 1], [1, '002', 45], [1, '003', 90]])
            doc.save(str(pdf_path))
            doc.close()
            (doc_dir / 'document_profile.json').write_text(json.dumps({'verdict': 'IMAGE_WITH_TEXT', 'source_page_map': []}))

            res = dp_mod.extract_structure_candidates(doc_dir)
            extracted = res['candidates']
            roles = {c['title']: c['role_hint'] for c in extracted}
            self.assertEqual(roles['Front Matter'], 'front_matter')
            self.assertEqual(roles['Acknowledgments'], 'front_matter')
            self.assertEqual(roles['1 Acknowledging the Other'], 'chapter')
            self.assertEqual(roles['Notes'], 'notes')
            self.assertEqual(roles['Bibliography'], 'back_matter')

            # Strip role_hint (like saved chapters.json) and pass toc with role_hint
            stripped = [{'id': c['id'], 'title': c['title'], 'start_page': c['start_page'], 'end_page': c['end_page'], 'note_pages': None} for c in extracted]
            toc_sim = [{'title': c['title'], 'target_pdf_page': c['start_page'], 'role_hint': ('endnotes' if c['role_hint'] == 'notes' else c['role_hint'])} for c in extracted]
            resolved = re_mod.resolve_endnotes(str(pdf_path), stripped, toc=toc_sim)
            by_title = {c['title']: c.get('note_pages') for c in resolved}
            self.assertIsNone(by_title['Front Matter'])
            self.assertIsNone(by_title['Acknowledgments'])
            self.assertEqual(by_title['Introduction: Shared World'], [55, 56])
            self.assertEqual(by_title['1 Acknowledging the Other'], [56, 57])
            self.assertEqual(by_title['2 Authenticity'], [58, 59])
            self.assertIsNone(by_title['Conclusion'])
            self.assertIsNone(by_title['Bibliography'])

    def test_decimal_subsections_stay_attached_instead_of_exploding_chapters(self):
        import importlib.util
        import fitz

        dp_path = RUNTIME.parents[3] / 'document_pipeline.py'
        spec = importlib.util.spec_from_file_location('document_pipeline_mod_subsec', dp_path)
        dp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dp_mod)

        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp)
            pdf_path = doc_dir / 'source.pdf'
            doc = fitz.open()
            for _ in range(40):
                doc.new_page(width=500, height=750)
            doc.set_toc([
                [1, 'Danksagung', 3],
                [1, 'Inhaltsverzeichnis', 4],
                [1, '1 Einführung', 6],
                [2, '1.1\tGängige Interpretationslinien', 10],
                [2, '1.2\tAnnäherung an das Projekt', 14],
                [1, '2 Die Seinsfrage', 20],
                [2, '2.1\tFormale Struktur', 22],
                [2, '2.2\tVorrang der Seinsfrage', 28],
                [1, 'Literatur', 35],
                [1, 'Stichwortverzeichnis', 38],
            ])
            doc.save(str(pdf_path))
            doc.close()
            (doc_dir / 'document_profile.json').write_text(json.dumps({'source_page_map': []}))

            extracted = dp_mod.extract_structure_candidates(doc_dir)['candidates']
            summary = [(c['title'], c['role_hint'], c['start_page'], c['end_page'], len(c.get('toc_subsections') or [])) for c in extracted]
            self.assertEqual(summary, [
                ('Front Matter', 'front_matter', 1, 2, 0),
                ('Danksagung', 'front_matter', 3, 3, 0),
                ('Inhaltsverzeichnis', 'front_matter', 4, 5, 0),
                ('1 Einführung', 'chapter', 6, 19, 2),
                ('2 Die Seinsfrage', 'chapter', 20, 34, 2),
                ('Literatur', 'back_matter', 35, 37, 0),
                ('Stichwortverzeichnis', 'back_matter', 38, 40, 0),
            ])
            ch1 = next(c for c in extracted if c['title'] == '1 Einführung')
            self.assertEqual(ch1['toc_subsections'], [
                {'page': 10, 'title': '1.1 Gängige Interpretationslinien'},
                {'page': 14, 'title': '1.2 Annäherung an das Projekt'},
            ])


if __name__ == '__main__':
    unittest.main()
