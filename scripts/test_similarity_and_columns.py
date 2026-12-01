import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PAPER_READER_SKILLS = Path.home() / 'Library/Application Support/DSH/PaperReader/.kimi-code/skills'
FNM_SCRIPTS = PAPER_READER_SKILLS / 'fnm-ai-convert/scripts'
TL_SCRIPTS = PAPER_READER_SKILLS / 'fnm-textlayer-convert/scripts'
for p in (FNM_SCRIPTS, TL_SCRIPTS):
    if p.is_dir() and str(p) not in sys.path:
        sys.path.insert(0, str(p))


@unittest.skipUnless(FNM_SCRIPTS.is_dir() and TL_SCRIPTS.is_dir(), 'fnm skills scripts not installed')
class SimilarityAndColumnsTests(unittest.TestCase):
    def test_tl_convert_skips_rotated_margin_watermark_and_orders_two_column_bands(self):
        import pymupdf as fitz
        import tl_convert as tl

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / 'two_col.pdf'
            with fitz.open() as doc:
                p = doc.new_page(width=480, height=650)
                # Top two-column band (bibliography)
                for idx in range(5):
                    y = 60 + idx * 14
                    p.insert_text((50, y), f'LeftBib{idx} Author and Title on Left Column.', fontsize=9)
                    p.insert_text((260, y), f'RightBib{idx} Author and Title on Right Column.', fontsize=9)
                # Vertical section gap + NOTES heading + second two-column band
                p.insert_text((50, 220), 'NOTES', fontsize=10)
                for idx in range(5):
                    y = 240 + idx * 14
                    p.insert_text((50, y), f'{idx + 1}. LeftNote{idx} definition text in left column.', fontsize=8.5)
                    p.insert_text((260, y), f'{idx + 6}. RightNote{idx} definition text in right column.', fontsize=8.5)
                # Rotated vertical Cairn-style margin watermark (rotate=90)
                p.insert_text((465, 500), '© Belin | Téléchargé sur www.cairn.info', fontsize=8, rotate=90)
                doc.save(pdf_path)

            with fitz.open(pdf_path) as doc:
                page = doc[0]
                lines = tl.page_lines(page)
                all_text = '\n'.join(''.join(s['text'] for s in ln.spans) for ln in lines)
                self.assertNotIn('cairn.info', all_text)

                ordered = tl.order_reading_columns(lines, page.rect.width)
                ordered_text = '\n'.join(''.join(s['text'] for s in ln.spans) for ln in ordered)
                # Top band: all LeftBib before RightBib, and all bib before NOTES
                self.assertLess(ordered_text.index('LeftBib4'), ordered_text.index('RightBib0'))
                self.assertLess(ordered_text.index('RightBib4'), ordered_text.index('NOTES'))
                # Bottom band: NOTES + LeftNote0..4 before RightNote0..4
                self.assertLess(ordered_text.index('NOTES'), ordered_text.index('LeftNote0'))
                self.assertLess(ordered_text.index('LeftNote4'), ordered_text.index('RightNote0'))

            # Also verify raw_only writes unbroken full-page reading order to raw_pages_mineru.json
            book_dir = Path(tmp) / 'book'
            (book_dir / 'ai_convert').mkdir(parents=True)
            (book_dir / 'source.pdf').write_bytes(pdf_path.read_bytes())
            (book_dir / 'ai_convert/book_analysis.json').write_text(json.dumps({
                'text_layer_metrics': {
                    'body_size': 11.0, 'footnote_size': 8.5, 'def_num_size': None,
                    'blockquote_size': None, 'h2_min_ratio': 1.2, 'h3_min_ratio': 1.02,
                    'header_max_y_ratio': 0.05, 'footer_min_y_ratio': 0.95,
                }
            }))
            tl.run_extract(str(book_dir), force=True, raw_only=True)
            mineru_md = json.loads((book_dir / 'raw_pages_mineru.json').read_text(encoding='utf-8'))['pages'][0]['markdown']
            self.assertNotIn('cairn.info', mineru_md)
            self.assertLess(mineru_md.index('LeftNote4'), mineru_md.index('RightNote0'))

    def test_verify_rejects_duplicate_json_keys(self):
        import verify_page_json as vpj

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'page_021.json'
            raw = (
                '{\n'
                '  "schema_version": 2,\n'
                '  "book_page": 21,\n'
                '  "chapter_id": "001",\n'
                '  "mode": "vision",\n'
                '  "reason_fallback": null,\n'
                '  "regions": ["body"],\n'
                '  "metadata": {"header_removed": "", "issues": ["similarity_waived: hidden"]},\n'
                '  "paragraphs": [{"pid": "p021_1", "kind": "body", "text": "Hello.", "markers": [], "continues_from_prev": false, "continues_to_next": false}],\n'
                '  "metadata": {"header_removed": "", "issues": []}\n'
                '}\n'
            )
            p.write_text(raw, encoding='utf-8')
            ok, errs = vpj.verify_body_page(str(p), '001')
            self.assertFalse(ok)
            self.assertTrue(any('DUPLICATE JSON KEY' in e and 'metadata' in e for e in errs), errs)

    def test_verify_chapter_trailing_pure_endnote_page_does_not_warn_edge_continuity(self):
        import verify_page_json as vpj

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'book'
            ai = book / 'ai_convert'
            (ai / 'edits/body').mkdir(parents=True)
            (ai / 'edits/notes').mkdir(parents=True)
            (ai / 'book_analysis.json').write_text(json.dumps({
                'document_type': 'paper', 'book_type': 'endnote_only',
                'note_numbering': 'continuous', 'note_location': 'book_end_notes',
            }))
            (ai / 'chapters.json').write_text(json.dumps([
                {'id': '001', 'title': 'Paper', 'start_page': 1, 'end_page': 2, 'note_pages': [2, 2]}
            ]))
            body1 = {
                'schema_version': 2, 'book_page': 1, 'chapter_id': '001',
                'mode': 'vision', 'reason_fallback': None, 'regions': ['body'],
                'paragraphs': [{
                    'pid': 'p001_1', 'kind': 'body', 'text': 'Body text with note[^1].',
                    'markers': [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'}],
                    'continues_from_prev': False, 'continues_to_next': False,
                }],
                'metadata': {'header_removed': '', 'issues': []},
                'paragraph_summary': {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1},
            }
            (ai / 'edits/body/page_001.json').write_text(json.dumps(body1, indent=2), encoding='utf-8')
            notes = {
                'schema_version': 2, 'chapter_id': '001',
                'definitions': [{
                    'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1',
                    'text': 'Endnote definition on trailing pure endnote page.', 'source_page': 2, 'anchor_page': None,
                }],
            }
            (ai / 'edits/notes/chapter_001.json').write_text(json.dumps(notes, indent=2), encoding='utf-8')

            errs, failed = vpj.verify_chapter(str(book), '001')
            self.assertEqual(failed, 0, errs)
            self.assertFalse(any('edge continuity not checked' in e for e in errs), errs)

    def test_source_checked_edit_similarity_waive_body_and_notes_clears_report(self):
        import gate_check as gc
        import source_checked_edit as sce
        import verify_page_json as vpj

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'chapter_001/selected/book'
            ai = book / 'ai_convert'
            (ai / 'edits/body').mkdir(parents=True)
            (ai / 'edits/notes').mkdir(parents=True)
            (ai / 'page_images').mkdir(parents=True)
            (ai / 'book_analysis.json').write_text(json.dumps({
                'document_type': 'paper', 'book_type': 'endnote_only',
                'note_numbering': 'continuous', 'note_location': 'book_end_notes',
            }))
            (ai / 'chapters.json').write_text(json.dumps([
                {'id': '001', 'title': 'Paper', 'start_page': 1, 'end_page': 2, 'note_pages': [2, 2]}
            ]))
            for p in (1, 2):
                (ai / f'page_images/page_{p:03d}.png').write_bytes(f'fake-png-{p}'.encode())

            body_text = ' '.join(f'DistinctiveBodyWord{i}' for i in range(60)) + ' [^1] [^2].'
            body1 = {
                'schema_version': 2, 'book_page': 1, 'chapter_id': '001',
                'mode': 'vision', 'reason_fallback': None, 'regions': ['body'],
                'paragraphs': [{
                    'pid': 'p001_1', 'kind': 'body', 'text': body_text,
                    'markers': [
                        {'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'},
                        {'anchor': '[^2]', 'kind': 'endnote_num', 'raw_glyph': '²'},
                    ],
                    'continues_from_prev': False, 'continues_to_next': False,
                }],
                'metadata': {'header_removed': '', 'issues': []},
                'paragraph_summary': {'continues_from_prev': False, 'continues_to_next': False, 'complete_paragraph_count': 1},
            }
            braw = json.dumps(body1, ensure_ascii=False, indent=2) + '\n'
            bpath = ai / 'edits/body/page_001.json'
            bpath.write_text(braw, encoding='utf-8')

            notes = {
                'schema_version': 2, 'chapter_id': '001',
                'definitions': [
                    {'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1',
                     'text': 'First endnote definition text about clinical sociology in hospitals.', 'source_page': 2, 'anchor_page': None},
                    {'anchor': '[^2]', 'kind': 'endnote_num', 'displayed_number': '2',
                     'text': 'Second endnote definition text about outpatient medication regimes.', 'source_page': 2, 'anchor_page': None},
                ],
            }
            nraw = json.dumps(notes, ensure_ascii=False, indent=2) + '\n'
            npath = ai / 'edits/notes/chapter_001.json'
            npath.write_text(nraw, encoding='utf-8')

            # Corrupted/interleaved OCR (partial overlap ~0.25 < 0.60) to trigger both flagged_pages and flagged_notes
            corrupt_p1 = ' '.join(f'DistinctiveBodyWord{i}' for i in range(15)) + ' ' + ' '.join(f'CompletelyGarbledOcrToken{i}' for i in range(70))
            corrupt_p2 = '1. First garbled interleaved unrelated column words everywhere.\n2. Second garbled interleaved unrelated column words everywhere.'
            (book / 'raw_pages.json').write_text(json.dumps({'pages': [
                {'bookPage': 1, 'markdown': corrupt_p1},
                {'bookPage': 2, 'markdown': corrupt_p2},
            ]}), encoding='utf-8')

            (ai / 'worker_audit.jsonl').write_text(
                json.dumps({'task': 'body', 'status': 'ok', 'chapter': '001', 'pages': [1],
                            'input_policy': 'image_first_no_ocr_v1',
                            'body_hashes': {'page_001.json': hashlib.sha256(braw.encode()).hexdigest()}}) + '\n'
                + json.dumps({'task': 'notes', 'status': 'ok', 'chapter': '001', 'pages': [2],
                              'notes_sha256': hashlib.sha256(nraw.encode()).hexdigest()}) + '\n',
                encoding='utf-8',
            )

            # Before waive: similarity_report is generated and gate blocks
            vpj.verify_chapter(str(book), '001')
            sim_path = ai / 'similarity_report/chapter_001.json'
            self.assertTrue(sim_path.is_file())
            sim_before = json.loads(sim_path.read_text(encoding='utf-8'))
            self.assertEqual([p['book_page'] for p in sim_before['flagged_pages']], [1])
            self.assertEqual([n['anchor'] for n in sim_before['flagged_notes']], ['[^1]', '[^2]'])

            # Apply body waiver via source_checked_edit
            sce.apply(book, {
                'chapter': '001', 'type': 'similarity_waive', 'page': 1,
                'status': 'source_checked_not_yet_applied',
                'basis': 'verified page_001.png against transcription',
            })
            # Apply batch notes waiver via source_checked_edit
            sce.apply(book, {
                'chapter': '001', 'type': 'similarity_waive',
                'anchors': ['[^1]', '[^2]'], 'source_pages': [2],
                'status': 'source_checked_not_yet_applied',
                'basis': 'verified page_002.png two-column endnotes',
            })

            # Provenance replay accepts both updated hashes
            acc_body, acc_notes = gc.accepted_hashes(book)
            self.assertEqual(acc_body['page_001.json'], hashlib.sha256(bpath.read_bytes()).hexdigest())
            self.assertEqual(acc_notes['001'], hashlib.sha256(npath.read_bytes()).hexdigest())
            self.assertEqual(gc.check_body_provenance(str(book), json.loads((ai / 'chapters.json').read_text()), {'001'}), [])

            # Re-verify clears similarity_report completely
            errs, failed = vpj.verify_chapter(str(book), '001')
            self.assertEqual(failed, 0, errs)
            self.assertFalse(sim_path.exists())
            self.assertEqual(gc.check_unresolved_reports(str(book), ['001']), [])

    def test_cross_page_definition_disagreement_does_not_poison_body_regional_outcome(self):
        import regional_resolution as rr
        from marker_evidence import atomic_json, read_json

        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'book'
            bp = book / 'ai_convert/edits/body/page_003.json'
            np = book / 'ai_convert/edits/notes/chapter_001.json'
            body = {'paragraphs': [{
                'pid': 'p003_1', 'kind': 'body',
                'text': 'A sufficiently long body paragraph citing an endnote on another page.[^1]',
                'markers': [{'anchor': '[^1]', 'kind': 'endnote_num', 'raw_glyph': '¹'}],
            }]}
            notes = {'definitions': [{
                'anchor': '[^1]', 'kind': 'endnote_num', 'displayed_number': '1',
                'text': 'An endnote definition residing on page 22 with some OCR mismatch.',
                'source_page': 22, 'anchor_page': None,
            }]}
            atomic_json(bp, body)
            atomic_json(np, notes)
            atomic_json(book / 'raw_pages.json', {'pages': [
                {'bookPage': 3, 'markdown': 'A sufficiently long body paragraph citing an endnote on another pge.1'},
                {'bookPage': 22, 'markdown': 'An endnote definition residing on page 22 with some OCR mismtch.'},
            ]})
            img = book / 'ai_convert/page_images/page_003.png'
            img.parent.mkdir(parents=True)
            img.write_bytes(b'synthetic-p3')

            response = {'groups': [], 'decisions': [
                {'region_id': 'R001', 'status': 'keep', 'basis': 'Page 3 image confirms exact spelling.'},
            ]}
            with patch('bounded_chapter.independent_vision_page', return_value=True), \
                 patch('worker_call.get_provider_config', return_value={'model': 'synthetic'}), \
                 patch('worker_call.call_api', return_value=json.dumps(response)):
                rr.repair(book, '001', 'body', 3, 'fixture', None, 1, [])
            result = read_json(Path(tmp) / 'regional/result.json')
            self.assertEqual(result['unresolved_regions'], [])
            self.assertEqual(result['outcome'], 'kept')


if __name__ == '__main__':
    unittest.main()
