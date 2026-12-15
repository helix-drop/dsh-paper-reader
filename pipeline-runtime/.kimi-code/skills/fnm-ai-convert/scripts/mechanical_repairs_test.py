"""Receipts for summary arithmetic and verbatim note adoption."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import mechanical_repairs
from bounded_chapter import authorized_fallback_page, independent_vision_page
from gate_check import BODY_PROVENANCE_TASKS, accepted_hashes, check_body_provenance


def dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.book = self.root / 'chapter_005' / 'selected' / 'book'
        (self.book / 'ai_convert/edits/body').mkdir(parents=True)
        (self.book / 'ai_convert/edits/notes').mkdir(parents=True)
        write(self.book / 'ai_convert/chapters.json', dumps([
            {'id': '005', 'start_page': 1, 'end_page': 2}]))
        self.audit = self.book / 'ai_convert/worker_audit.jsonl'
        self.audit.write_text('', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def body(self, page, text, policy='image_first_no_ocr_v1', task='body', extra=None):
        row = {'task': task, 'status': 'ok', 'chapter': '005', 'pages': [page],
            'input_policy': policy, 'body_hashes': {f'page_{page:03d}.json': sha(text)}}
        if extra:
            row.update(extra)
        with self.audit.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')

    def notes(self, text):
        row = {'task': 'notes', 'status': 'ok', 'chapter': '005', 'notes_sha256': sha(text)}
        with self.audit.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')

    def page(self, n, paragraphs, summary=None, definitions=None, issues=None):
        data = {'paragraphs': paragraphs, 'notes_definitions': definitions or [], 'metadata': {},
            'paragraph_summary': summary or {'continues_from_prev': False, 'continues_to_next': False,
                'complete_paragraph_count': len(paragraphs)}}
        if issues is not None:
            data['metadata']['issues'] = issues
        return dumps(data)

    def put(self, page, text):
        write(self.book / f'ai_convert/edits/body/page_{page:03d}.json', text)

    def mirror(self, attempt, page, text):
        write(self.root / 'chapter_005' / f'attempts/page_{attempt:03d}_round_1/book/ai_convert/edits/body/page_{page:03d}.json', text)

    def errors(self):
        return check_body_provenance(str(self.book), [{'id': '005', 'start_page': 1, 'end_page': 2}])

    def test_rewrite_summary_passes_and_is_idempotent(self):
        paragraphs = [{'text': 'a', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []},
            {'text': 'b', 'continues_from_prev': False, 'continues_to_next': True, 'markers': []}]
        wrong = self.page(1, paragraphs, {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 9})
        self.put(1, wrong)
        self.body(1, wrong)
        notes = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': []})
        write(self.book / 'ai_convert/edits/notes/chapter_005.json', notes)
        self.notes(notes)
        before = (self.book / 'ai_convert/edits/body/page_001.json').read_bytes()
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['summaries'][0]['action'], 'rewrite')
        after = json.loads((self.book / 'ai_convert/edits/body/page_001.json').read_text())
        self.assertEqual(after['paragraphs'], json.loads(wrong)['paragraphs'])
        self.assertEqual(after['paragraph_summary']['complete_paragraph_count'], 1)
        self.assertTrue(after['paragraph_summary']['continues_to_next'])
        self.assertTrue(independent_vision_page(self.book, 1))
        self.assertFalse(any('content hash differs' in e for e in self.errors()))
        lines = self.audit.read_text().splitlines()
        mechanical_repairs.apply(self.book, '005')
        self.assertEqual(self.audit.read_text().splitlines(), lines)
        self.assertNotEqual((self.book / 'ai_convert/edits/body/page_001.json').read_bytes(), before)

    def test_other_body_field_is_not_rewritten(self):
        original = self.page(1, [{'text': 'kept', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}])
        self.body(1, original)
        edited = json.loads(original)
        edited['paragraphs'][0]['text'] = 'changed'
        edited['paragraph_summary']['complete_paragraph_count'] = 0
        self.put(1, dumps(edited))
        self.mirror(2, 1, original)
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['summaries'][0]['action'], 'diverged')
        self.assertEqual(json.loads((self.book / 'ai_convert/edits/body/page_001.json').read_text())['paragraphs'][0]['text'], 'changed')
        self.assertTrue(any('page 1 content hash differs' in e for e in self.errors()))

    def test_hand_normalized_page_binds_without_rewrite(self):
        paragraphs = [{'text': 'only', 'continues_from_prev': True, 'continues_to_next': True, 'markers': []}]
        parent = self.page(1, paragraphs, {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 4})
        current = self.page(1, paragraphs, {'continues_from_prev': True, 'continues_to_next': True, 'complete_paragraph_count': 0})
        self.put(1, current)
        self.body(1, parent)
        self.mirror(2, 1, parent)
        before = (self.book / 'ai_convert/edits/body/page_001.json').read_bytes()
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['summaries'][0]['action'], 'bind')
        self.assertEqual((self.book / 'ai_convert/edits/body/page_001.json').read_bytes(), before)
        self.assertTrue(independent_vision_page(self.book, 1))
        self.assertFalse(any('content hash differs' in e for e in self.errors()))

    def test_old_attempt_is_not_a_summary_parent(self):
        paragraphs = [{'text': 'a', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}]
        first = self.page(1, paragraphs, {'continues_from_prev': True, 'continues_to_next': False, 'complete_paragraph_count': 3})
        latest = self.page(1, [{'text': 'later', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}])
        hand = self.page(1, paragraphs, {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1})
        self.body(1, first)
        self.body(1, latest)
        self.put(1, hand)
        self.mirror(2, 1, first)
        self.mirror(3, 1, latest)
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['summaries'][0]['action'], 'diverged')
        self.assertEqual((self.book / 'ai_convert/edits/body/page_001.json').read_text(), hand)

    def test_fallback_summary_and_issues_only_edit(self):
        paragraphs = [{'text': 'ocr', 'continues_from_prev': False, 'continues_to_next': True, 'markers': []}]
        parent = self.page(1, paragraphs, {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 2})
        self.put(1, parent)
        self.body(1, parent, policy='ocr_fallback_authorized_v1', extra={
            'reason': 'vision_attempts_exhausted: unreadable',
            'fallback_authorization': {'page': 1, 'cause': 'vision_unreadable', 'reason': 'vision_attempts_exhausted: unreadable'}})
        mechanical_repairs.apply(self.book, '005')
        self.assertTrue(authorized_fallback_page(self.book, 1))
        self.assertFalse(independent_vision_page(self.book, 1))
        self.assertFalse(any('content hash differs' in e for e in self.errors()))
        # Issues-only edit of the normalized fallback page stays authorized.
        # Parent bytes live under a different page's attempt, which is where later mirrors put them.
        current = json.loads((self.book / 'ai_convert/edits/body/page_001.json').read_text())
        accepted = dumps(current)
        self.mirror(9, 1, accepted)
        current['metadata']['issues'] = ['similarity_waived: fixture']
        self.put(1, dumps(current))
        self.assertTrue(authorized_fallback_page(self.book, 1))
        self.assertFalse(any('content hash differs' in e for e in self.errors()))
        flags = json.loads((self.book / 'ai_convert/edits/body/page_001.json').read_text())['paragraphs'][0]
        self.assertTrue(flags['continues_to_next'])

    def test_note_adoption_requires_verbatim_referenced_definition(self):
        definition = {'anchor': '[^5]', 'text': 'from the page', 'source_page': 1}
        other = {'anchor': '[^6]', 'text': 'unreferenced', 'source_page': 1}
        ambiguous = {'anchor': '[^7]', 'text': 'one', 'source_page': 1}
        paragraphs = [{'text': 'body', 'continues_from_prev': False, 'continues_to_next': False,
            'markers': [{'anchor': '[^5]'}, {'anchor': '[^7]'}, {'anchor': '[^8]'}]}]
        page = self.page(1, paragraphs, definitions=[definition, other, ambiguous])
        self.put(1, page)
        self.body(1, page)
        second = self.page(2, [{'text': 'tail', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}],
            definitions=[{'anchor': '[^7]', 'text': 'two', 'source_page': 2}])
        self.put(2, second)
        self.body(2, second)
        notes = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': []})
        notes_path = self.book / 'ai_convert/edits/notes/chapter_005.json'
        write(notes_path, notes)
        self.notes(notes)
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['notes']['action'], 'rewrite')
        self.assertEqual(result['notes']['added'], ['[^5]'])
        saved = json.loads(notes_path.read_text())
        self.assertEqual(saved['definitions'], [definition])
        self.assertNotIn('issues', saved)
        self.assertFalse(any('notes hash differs' in e for e in self.errors()))
        row = json.loads(self.audit.read_text().splitlines()[-1])
        self.assertEqual(row['task'], 'adopted_page_definitions')
        self.assertNotIn(row['task'], BODY_PROVENANCE_TASKS | {'notes'})
        lines = self.audit.read_text().splitlines()
        again = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(again['notes']['action'], 'unchanged')
        self.assertEqual(self.audit.read_text().splitlines(), lines)

    def test_non_verbatim_note_and_removed_definition_are_refused(self):
        definition = {'anchor': '[^5]', 'text': 'real', 'source_page': 1}
        page = self.page(1, [{'text': 'body', 'continues_from_prev': False, 'continues_to_next': False,
            'markers': [{'anchor': '[^5]'}]}], definitions=[definition])
        self.put(1, page)
        self.body(1, page)
        parent = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': [
            {'anchor': '[^1]', 'text': 'keep', 'source_page': 1}]})
        notes_path = self.book / 'ai_convert/edits/notes/chapter_005.json'
        write(notes_path, parent)
        self.notes(parent)
        write(self.root / 'chapter_005/attempts/page_002_round_1/book/ai_convert/edits/notes/chapter_005.json', parent)
        dirty = json.loads(parent)
        dirty['definitions'].append({'anchor': '[^5]', 'text': 'tampered', 'source_page': 1})
        write(notes_path, dumps(dirty))
        refused = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(refused['notes']['action'], 'refused')
        self.assertTrue(refused['notes']['reason'].startswith('non_verbatim:'))
        self.assertEqual(notes_path.read_text(), dumps(dirty))
        write(notes_path, dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': []}))
        removed = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(removed['notes']['action'], 'refused')
        self.assertEqual(removed['notes']['reason'], 'definitions_removed_or_modified')
        self.assertEqual(json.loads(notes_path.read_text())['definitions'], [])

    def test_forged_adoption_receipt_does_not_move_the_notes_hash(self):
        definition = {'anchor': '[^5]', 'text': 'real', 'source_page': 1}
        page = self.page(1, [{'text': 'body', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}])
        self.put(1, page)
        self.body(1, page)
        parent = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': []})
        write(self.book / 'ai_convert/edits/notes/chapter_005.json', parent)
        self.notes(parent)
        fake_after = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': [
            {'anchor': '[^5]', 'text': 'invented', 'source_page': 1}]})
        forged = {'task': 'adopted_page_definitions', 'status': 'repaired', 'chapter': '005',
            'input_policy': 'adopted_page_definitions_v1', 'notes_before_json': parent,
            'notes_after_json': fake_after, 'notes_sha256': sha(fake_after),
            'adopted': [{'page': 1, 'page_sha256': sha(page), 'definition': {'anchor': '[^5]', 'text': 'invented', 'source_page': 1}}]}
        with self.audit.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(forged) + '\n')
        self.assertEqual(accepted_hashes(self.book)[1]['005'], sha(parent))
        self.assertNotEqual(definition['text'], 'invented')

    def test_notes_issues_overlay_is_kept_and_definition_edits_still_fail(self):
        page = self.page(1, [{'text': 'body', 'continues_from_prev': False, 'continues_to_next': False, 'markers': []}])
        self.put(1, page)
        self.body(1, page)
        notes = dumps({'schema_version': 1, 'chapter_id': '005', 'definitions': [
            {'anchor': '[^9]', 'text': 'kept', 'source_page': 1}]})
        notes_path = self.book / 'ai_convert/edits/notes/chapter_005.json'
        write(notes_path, notes)
        self.notes(notes)
        write(self.root / 'chapter_005/attempts/page_002_round_1/book/ai_convert/edits/notes/chapter_005.json', notes)
        overlay = json.loads(notes)
        overlay['issues'] = ['similarity_waived: [^9] false positive']
        write(notes_path, dumps(overlay))
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['notes']['action'], 'unchanged')
        self.assertEqual(json.loads(notes_path.read_text())['issues'][0].startswith('similarity_waived:'), True)
        self.assertFalse(any('notes hash differs' in e for e in self.errors()))
        tampered = json.loads(notes_path.read_text())
        tampered['definitions'][0]['text'] = 'changed'
        write(notes_path, dumps(tampered))
        self.assertTrue(any('notes hash differs' in e for e in self.errors()))

    def test_summary_message_does_not_prescribe_a_hand_edit(self):
        source = Path(__file__).with_name('verify_page_json.py').read_text(encoding='utf-8')
        self.assertNotIn('metadata fix', source)
        self.assertIn('Do not edit the summary by hand.', source)

    def test_reconciles_attempt_selection_and_binds_cross_page_note_continuation(self):
        write(self.book / 'ai_convert/page_images/page_001.png', 'img1')
        write(self.book / 'ai_convert/page_images/page_002.png', 'img2')
        def1 = {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1',
            'text': 'First part of citation on page one,', 'source_page': 1, 'anchor_page': 1}
        p1 = self.page(1, [{'pid': 'p001_1', 'kind': 'body', 'text': 'Body one.[^1]',
            'continues_from_prev': False, 'continues_to_next': True, 'markers': [{'anchor': '[^1]', 'kind': 'endnote_num'}]}],
            summary={'continues_from_prev': False, 'continues_to_next': True, 'complete_paragraph_count': 0},
            definitions=[def1])
        self.put(1, p1)
        self.body(1, p1)
        tail = 'continued citation details on page two (London: Press, 1900).'
        p2_good = self.page(2, [{'pid': 'p002_1', 'kind': 'body', 'text': 'continues body from page one.',
            'continues_from_prev': True, 'continues_to_next': False, 'markers': []}],
            summary={'continues_from_prev': True, 'continues_to_next': False, 'complete_paragraph_count': 5},
            issues=[f'unnumbered continuation at top of footnote area: {tail}'])
        p2_regressed = self.page(2, [{'pid': 'p002_1', 'kind': 'body', 'text': 'continues body from page one.',
            'continues_from_prev': False, 'continues_to_next': False, 'markers': []}],
            summary={'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1})
        att1_book = self.root / 'chapter_005/attempts/page_002_round_1/book'
        att2_book = self.root / 'chapter_005/attempts/page_002_round_2/book'
        write(att1_book / 'ai_convert/edits/body/page_002.json', p2_good)
        write(att1_book / 'ai_convert/worker_audit.jsonl', json.dumps({
            'task': 'body', 'status': 'ok', 'chapter': '005', 'pages': [2],
            'input_policy': 'image_first_no_ocr_v1', 'body_hashes': {'page_002.json': sha(p2_good)},
        }) + '\n')
        write(att2_book / 'ai_convert/edits/body/page_002.json', p2_regressed)
        write(att2_book / 'ai_convert/worker_audit.jsonl', json.dumps({
            'task': 'body', 'status': 'ok', 'chapter': '005', 'pages': [2],
            'input_policy': 'image_first_no_ocr_v1', 'body_hashes': {'page_002.json': sha(p2_regressed)},
        }) + '\n')
        self.put(2, p2_regressed)
        self.body(2, p2_regressed)
        write(self.root / 'chapter_005/state.json', dumps({
            'chapter': '005', 'book': str(self.book), 'finished': True,
            'attempts': {'2': {'used': 2, 'history': [
                {'round': 1, 'task': 'body', 'state': 'selected'},
                {'round': 2, 'task': 'body', 'state': 'selected'},
            ]}},
        }))
        parent_notes = dumps({'schema_version': 2, 'chapter_id': '005', 'definitions': []})
        notes_path = self.book / 'ai_convert/edits/notes/chapter_005.json'
        write(notes_path, parent_notes)
        self.notes(parent_notes)
        write(att1_book / 'ai_convert/edits/notes/chapter_005.json', parent_notes)
        merged_def = dict(def1, text=def1['text'] + ' ' + tail)
        write(notes_path, dumps({'schema_version': 2, 'chapter_id': '005',
            'issues': ['similarity_waived: [^1] verified'], 'definitions': [merged_def]}))
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['notes']['action'], 'rewrite')
        self.assertEqual(result['notes']['added'], ['[^1]'])
        p2_after = json.loads((self.book / 'ai_convert/edits/body/page_002.json').read_text())
        self.assertTrue(p2_after['paragraphs'][0]['continues_from_prev'])
        self.assertEqual(p2_after['paragraph_summary']['complete_paragraph_count'], 0)
        notes_after = json.loads(notes_path.read_text())
        self.assertEqual(notes_after['definitions'][0]['continued_on_page'], 2)
        self.assertEqual(notes_after['issues'], ['similarity_waived: [^1] verified'])
        self.assertTrue(independent_vision_page(self.book, 2))
        self.assertEqual(self.errors(), [])
        audit_lines = self.audit.read_text().splitlines()
        again = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(again['notes']['action'], 'unchanged')
        self.assertEqual(self.audit.read_text().splitlines(), audit_lines)

    def test_boundary_continuity_flag_and_unreferenced_stub_disambiguation(self):
        write(self.book / 'ai_convert/page_images/page_001.png', 'img1')
        write(self.book / 'ai_convert/page_images/page_002.png', 'img2')
        def3 = {'anchor': '[^3]', 'kind': 'page_footnote_num', 'displayed_number': '3',
            'text': 'See treatise at pages 13-', 'source_page': 1, 'anchor_page': 1}
        stub14 = {'anchor': '[^14]', 'kind': 'page_footnote_num', 'displayed_number': '14',
            'text': 'For additional remarks on such dynamics, see the Introduction.', 'source_page': 1, 'anchor_page': None}
        real14 = {'anchor': '[^14]', 'kind': 'page_footnote_num', 'displayed_number': '14',
            'text': 'Certificate of Lunacy, patient no. 809, Hospital Archives.', 'source_page': 2, 'anchor_page': 2}
        p1 = self.page(1, [{'pid': 'p001_1', 'kind': 'body', 'text': 'Body one.[^3]',
            'continues_from_prev': False, 'continues_to_next': False, 'markers': [{'anchor': '[^3]', 'kind': 'page_footnote_num'}]}],
            summary={'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1},
            definitions=[def3, stub14])
        self.put(1, p1)
        self.body(1, p1)
        self.mirror(2, 1, p1)
        p1_edited = json.loads(p1)
        p1_edited['paragraphs'][0]['continues_to_next'] = True
        p1_edited['paragraph_summary'] = {'continues_from_prev': False, 'continues_to_next': True, 'complete_paragraph_count': 0}
        self.put(1, dumps(p1_edited))
        p2 = self.page(2, [{'pid': 'p002_1', 'kind': 'body', 'text': 'continues body.[^14]',
            'continues_from_prev': True, 'continues_to_next': False, 'markers': [{'anchor': '[^14]', 'kind': 'page_footnote_num'}]}],
            summary={'continues_from_prev': True, 'continues_to_next': False, 'complete_paragraph_count': 0},
            definitions=[real14, stub14])
        self.put(2, p2)
        self.body(2, p2)
        parent_notes = dumps({'schema_version': 2, 'chapter_id': '005', 'definitions': [def3]})
        notes_path = self.book / 'ai_convert/edits/notes/chapter_005.json'
        write(notes_path, parent_notes)
        self.notes(parent_notes)
        write(self.root / 'chapter_005/attempts/page_002_round_1/book/ai_convert/edits/notes/chapter_005.json', parent_notes)
        merged_def3 = dict(def3, text='See treatise at pages 13-14. For additional remarks on such dynamics, see the Introduction.')
        write(notes_path, dumps({'schema_version': 2, 'chapter_id': '005',
            'definitions': [merged_def3, dict(real14, continued_on_page=None)]}))
        result = mechanical_repairs.apply(self.book, '005')
        self.assertEqual(result['summaries'][0]['action'], 'bind')
        self.assertEqual(result['notes']['action'], 'rewrite')
        self.assertEqual(result['notes']['added'], ['[^14]'])
        self.assertTrue(independent_vision_page(self.book, 1))
        self.assertEqual(self.errors(), [])


if __name__ == '__main__':
    unittest.main()
