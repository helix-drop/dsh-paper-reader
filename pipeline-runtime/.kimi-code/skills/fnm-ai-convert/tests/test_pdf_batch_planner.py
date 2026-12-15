"""Tests for book-type-aware hierarchical PDF batch planner & bounded PDF batching."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bounded_chapter as bc
import pdf_batch_planner as planner
import worker_call as worker
from marker_evidence import atomic_json, read_json
from test_marker_evidence import page as valid_page_fixture


class PdfBatchPlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _make_book(self, name, analysis, chapter, ocr_pages=None):
        book = Path(self.tmp.name) / name
        ai = book / "ai_convert"
        atomic_json(ai / "book_analysis.json", analysis)
        atomic_json(ai / "chapters.json", [chapter])
        if ocr_pages is not None:
            atomic_json(book / "raw_pages_mineru.json", {"pages": ocr_pages})
        return book

    def test_subsection_greedy_packing_respects_boundaries(self):
        ch = {
            "id": "004",
            "start_page": 1,
            "end_page": 50,
            "toc_subsections": [
                {"title": "§ 1", "page": 1},
                {"title": "§ 2", "page": 12},
                {"title": "§ 3", "page": 24},
                {"title": "§ 4", "page": 38},
            ],
        }
        ocr = [{"bookPage": p, "markdown": "A " * 400 + "."} for p in range(1, 51)]
        book = self._make_book(
            "de_book",
            {"book_type": "footnote_only", "note_location": "per_page_bottom", "note_numbering": "per_chapter", "text_flow": "latin"},
            ch, ocr_pages=ocr,
        )
        batches = planner.plan_pdf_batches(book, "004", list(range(1, 51)), task="body")
        self.assertEqual([b["pages"][0] for b in batches], [1, 24, 38])
        self.assertEqual([len(b["pages"]) for b in batches], [23, 14, 13])
        self.assertTrue(all(b["split_reason"] in {"subsection_packed", "subsection_single"} for b in batches))
        self.assertTrue(all(b["est_output_tokens"] <= 30000 for b in batches))

    def test_oversize_chapter_without_subsections_balances_and_tracks_blanks(self):
        ch = {"id": "001", "start_page": 1, "end_page": 52, "toc_subsections": []}
        ocr = [
            {"bookPage": p, "markdown": "" if p == 26 else ("Word " * 300 + ".")}
            for p in range(1, 53)
        ]
        book = self._make_book(
            "fr_book",
            {"book_type": "footnote_only", "note_location": "per_page_bottom", "note_numbering": "per_page", "language": "fr"},
            ch, ocr_pages=ocr,
        )
        batches = planner.plan_pdf_batches(book, "001", list(range(1, 53)), task="body")
        self.assertEqual(sum(len(b["pages"]) for b in batches), 52)
        self.assertTrue(all(len(b["pages"]) <= 30 for b in batches))
        self.assertTrue(all(b["split_reason"] == "balanced_split" for b in batches))
        blanks = [p for b in batches for p in b["blank_pages"]]
        self.assertEqual(blanks, [26])

    def test_cjk_vertical_book_tightens_page_budget(self):
        ch = {"id": "010", "start_page": 1, "end_page": 40, "toc_subsections": []}
        ocr = [{"bookPage": p, "markdown": "中文学术正文。" * 80} for p in range(1, 41)]
        book = self._make_book(
            "zh_vert",
            {"book_type": "footnote_only", "note_location": "per_page_bottom", "note_numbering": "continuous",
             "text_flow": "cjk", "writing_direction": "vertical", "language": "zh"},
            ch, ocr_pages=ocr,
        )
        batches = planner.plan_pdf_batches(book, "010", list(range(1, 41)), task="body")
        self.assertTrue(all(len(b["pages"]) <= 10 for b in batches))
        self.assertGreaterEqual(len(batches), 4)

    def test_endnote_book_separates_notes_chunks_and_checks_weighted_combine(self):
        self.assertTrue(planner.should_keep_endnotes_combined(list(range(1, 24)), [24, 25, 26], {"note_location": "chapter_end_notes"}))
        self.assertFalse(planner.should_keep_endnotes_combined(list(range(1, 33)), [273, 274, 275], {"note_location": "book_end_notes"}))
        ch = {"id": "006", "start_page": 1, "end_page": 45, "note_pages": [301, 310]}
        book = self._make_book(
            "en_endnotes",
            {"book_type": "endnote_only", "note_location": "book_end_notes", "note_numbering": "per_chapter"},
            ch,
        )
        note_batches = planner.plan_pdf_batches(book, "006", list(range(301, 311)), task="notes")
        self.assertTrue(all(len(b["pages"]) <= 4 for b in note_batches))
        self.assertEqual(sum(len(b["pages"]) for b in note_batches), 10)

    def test_worker_prompt_injects_blank_pages_and_per_chapter_continuity(self):
        ch = {"id": "002", "start_page": 1, "end_page": 3}
        book = self._make_book(
            "prompt_book",
            {"book_type": "footnote_only", "note_location": "per_page_bottom", "note_numbering": "per_chapter"},
            ch,
        )
        prompt = worker.build_body_prompt(
            [1, 2, 3], "002", str(book), {}, {}, "章首，无衔接",
            "per_page_bottom", "per_chapter: [^N]", vision_only=True,
            blank_pages=[2], note_numbering="per_chapter",
        )
        self.assertIn("【空白页声明】", prompt)
        self.assertIn("2", prompt)
        self.assertIn("【跨批编号连续性】", prompt)

    def test_bounded_chapter_pdf_batch_commits_valid_and_falls_back_for_bad_page(self):
        import pymupdf as fitz
        book = Path(self.tmp.name) / "pdf_chapter_book"
        ai = book / "ai_convert"
        atomic_json(ai / "book_analysis.json", {"book_type": "no_notes", "note_location": "none"})
        atomic_json(ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 2}])
        atomic_json(ai / "edits/notes/chapter_001.json", {"schema_version": 2, "chapter_id": "001", "definitions": [], "issues": []})
        atomic_json(book / "raw_pages_paddle.json", {
            "pages": [
                {"bookPage": 1, "markdown": "Synthetic page one text."},
                {"bookPage": 2, "markdown": "Synthetic page two text."},
            ]
        })
        (ai / "page_images").mkdir(parents=True, exist_ok=True)
        for pno in (1, 2):
            (ai / f"page_images/page_{pno:03d}.png").write_bytes(b"img")
        doc = fitz.open()
        for pno in (1, 2):
            pg = doc.new_page()
            pg.insert_text((72, 72), f"Page {pno} valid synthetic source text.")
        doc.save(book / "source.pdf")
        doc.close()

        out = Path(self.tmp.name) / "delivery_001"
        repair_calls = []

        def fake_batch(batch_pages, chapter_id, cand_dir, *args, **kwargs):
            # Page 1 gets valid structured JSON; Page 2 is intentionally omitted to trigger Round 2 repair.
            p1 = {
                "schema_version": 2,
                "book_page": 1,
                "chapter_id": chapter_id,
                "mode": "vision",
                "reason_fallback": None,
                "regions": ["body"],
                "paragraph_summary": {
                    "continues_from_prev": False,
                    "continues_to_next": False,
                    "complete_paragraph_count": 1,
                },
                "paragraphs": [{
                    "pid": "p001_1", "kind": "body", "text": "Synthetic page one text.",
                    "markers": [], "continues_from_prev": False, "continues_to_next": False,
                }],
                "metadata": {"header_removed": "", "issues": []},
            }
            atomic_json(Path(cand_dir) / "ai_convert/edits/body/page_001.json", p1)
            worker.write_audit(cand_dir, {"chapter": chapter_id, "pages": [1], "status": "ok", "body_hashes": {}})
            return (batch_pages, "verify_failed", {"verify_failed_pages": [2]})

        def fake_run_worker(cand_dir, chapter, task, page_num, *args, **kwargs):
            repair_calls.append(page_num)
            raise RuntimeError("synthetic repair stop")

        with patch.object(worker.harness_worker, "catalog", return_value={"opencode-go": {"request_deadline": 600, "default_model": "muse-ember-1.1-free"}}), \
             patch.object(worker, "get_provider_config", return_value={"model": "muse-ember-1.1-free"}), \
             patch.object(worker, "process_body_batch", side_effect=fake_batch), \
             patch.object(bc, "run_worker", side_effect=fake_run_worker), \
             patch.object(bc, "independent_vision_page", return_value=True):
            # When patching bc.run_worker, test convert_chapter's batch pass + per-page repair routing
            output, report = bc.convert_chapter(
                book, "001", out, provider="opencode-go", model="muse-ember-1.1-free", timeout=600, input_mode="pdf",
            )

        self.assertTrue((out / "pdf_batch_plan.json").is_file())
        self.assertTrue((out / "selected/book/ai_convert/edits/body/page_001.json").is_file())
        # Page 1 should be done in 1 batch attempt; only page 2 should trigger per-page repair
        self.assertEqual(repair_calls, [2])
        self.assertEqual(report["model_attempts"]["1"]["used"], 1)
        self.assertEqual(report["model_attempts"]["2"]["used"], 2)

    def test_non_muse_ember_model_disables_pdf_batching_and_uses_single_png(self):
        self.assertTrue(planner.is_muse_ember_model("muse-ember-1.1-free"))
        self.assertTrue(planner.is_muse_ember_model("opencode-go/muse-ember-1.1-free#low"))
        self.assertFalse(planner.is_muse_ember_model("gemini-2.5-flash"))
        self.assertFalse(planner.is_muse_ember_model("mimo-v2.6-pro"))

        import pymupdf as fitz
        book = Path(self.tmp.name) / "non_muse_book"
        ai = book / "ai_convert"
        atomic_json(ai / "book_analysis.json", {"book_type": "no_notes", "note_location": "none"})
        atomic_json(ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 2}])
        atomic_json(ai / "edits/notes/chapter_001.json", {"schema_version": 2, "chapter_id": "001", "definitions": [], "issues": []})
        atomic_json(book / "raw_pages_paddle.json", {
            "pages": [
                {"bookPage": 1, "markdown": "Synthetic page one text."},
                {"bookPage": 2, "markdown": "Synthetic page two text."},
            ]
        })
        (ai / "page_images").mkdir(parents=True, exist_ok=True)
        for pno in (1, 2):
            (ai / f"page_images/page_{pno:03d}.png").write_bytes(b"img")
        doc = fitz.open()
        for pno in (1, 2):
            pg = doc.new_page()
            pg.insert_text((72, 72), f"Page {pno} valid synthetic source text.")
        doc.save(book / "source.pdf")
        doc.close()

        out = Path(self.tmp.name) / "delivery_non_muse"
        seen_calls = []

        def fake_run_worker(cand_dir, chapter, task, page_num, provider, model, timeout, repair, **kwargs):
            seen_calls.append((page_num, model, kwargs.get("input_mode")))
            raise RuntimeError("stop")

        with patch.object(worker.harness_worker, "catalog", return_value={"gemini": {"request_deadline": 600, "default_model": "gemini-2.5-flash"}}), \
             patch.object(worker, "process_body_batch", side_effect=AssertionError("must not call PDF batch for non-Muse-Ember")), \
             patch.object(bc, "run_worker", side_effect=fake_run_worker), \
             patch.object(bc, "independent_vision_page", return_value=True):
            bc.convert_chapter(
                book, "001", out, provider="gemini", model="gemini-2.5-flash", timeout=600, input_mode="pdf",
            )

        self.assertFalse((out / "pdf_batch_plan.json").exists())
        self.assertEqual(sorted(seen_calls), [
            (1, "gemini-2.5-flash", "images"),
            (2, "gemini-2.5-flash", "images"),
        ])

    def test_extract_json_handles_literal_newlines_and_braces_in_strings(self):
        raw = 'Leading note:\n```json\n{"body_pages": [{"book_page": 1, "paragraphs": [{"text": "line1\nline2 {kept}"}]}]}\n```\nTrailing'
        parsed = worker.extract_json(raw)
        self.assertEqual(parsed["body_pages"][0]["book_page"], 1)
        self.assertIn("{kept}", parsed["body_pages"][0]["paragraphs"][0]["text"])

    def test_process_body_batch_pdf_mode_skips_missing_png_check(self):
        import pymupdf as fitz
        book = Path(self.tmp.name) / "pdf_no_png"
        ai = book / "ai_convert"
        atomic_json(ai / "book_analysis.json", {"book_type": "no_notes", "note_location": "none"})
        atomic_json(ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 1}])
        atomic_json(book / "raw_pages_paddle.json", {"pages": [{"bookPage": 1, "markdown": "Only PDF."}]})
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "PDF-only page text.")
        doc.save(book / "source.pdf")
        doc.close()

        captured = {}
        payload = json.dumps({
            "body_pages": [{
                "book_page": 1, "chapter_id": "001", "mode": "vision", "reason_fallback": None,
                "regions": ["body"],
                "paragraph_summary": {"continues_from_prev": False, "continues_to_next": False, "complete_paragraph_count": 1},
                "paragraphs": [{"pid": "p001_1", "kind": "body", "text": "PDF-only page text.", "markers": [], "continues_from_prev": False, "continues_to_next": False}],
                "metadata": {"header_removed": "", "issues": []},
            }],
            "notes_definitions": [],
        })

        def fake_call_api(cfg, prompt, image_paths, pdf_paths=None):
            captured["images"] = image_paths
            captured["pdfs"] = pdf_paths
            return payload

        with patch.object(worker, "call_api", side_effect=fake_call_api):
            pages, status, info = worker.process_body_batch(
                [1], "001", str(book), {}, {"1": ""}, "none", "无脚注",
                {"model": "muse-ember-1.1-free", "input_mode": "pdf"}, 0,
            )
        self.assertEqual(pages, [1])
        self.assertEqual(status, "ok")
        self.assertEqual(captured["images"], [])
        self.assertTrue(captured["pdfs"] and Path(captured["pdfs"][0]).is_file())

    def test_detect_pdf_batch_page_drift_rejects_merge_and_off_by_one_shift(self):
        cand = Path(self.tmp.name) / "drift_cand"
        p93_txt = "第九十三頁的正文討論了精神醫療與社會控制之間的張力關係，並且回顧了批判理論對現代主體性的深度分析與歷史脈絡。" * 4
        p94_txt = "第九十四頁開始探討薩斯對心理疾病虛構論的核心立場，他認為醫學專業將偏差行為病理化並納入制度管理。" * 4
        p95_txt = "第九十五頁進一步指出激進派心理治療家對外因與社會結構的重視，強調個人痛苦與資本主義現代性密不可分。" * 4
        p96_txt = "第九十六頁轉入建構論與實在論的比較分析，說明心理經驗既具有社會建構層面也具備真實的身心基礎。" * 4
        p97_txt = "第九十七頁總結全節論點並引用多位當代批判精神醫學學者的實證研究來檢視知識生產與權力運作。" * 4
        ocr_map = {93: p93_txt, 94: p94_txt, 95: p95_txt, 96: p96_txt, 97: p97_txt}

        def write_pg(pno, txt):
            atomic_json(cand / f"ai_convert/edits/body/page_{pno:03d}.json", {
                "schema_version": 2, "book_page": pno, "chapter_id": "005", "mode": "vision",
                "paragraphs": ([{"pid": f"p{pno:03d}_1", "kind": "body", "text": txt, "markers": []}] if txt else []),
            })

        # Simulate ch005 drift: p93 ok, p94 merges p94+p95, p95 gets p96, p96 gets p97, p97 false blank
        write_pg(93, p93_txt)
        write_pg(94, p94_txt + p95_txt)
        write_pg(95, p96_txt)
        write_pg(96, p97_txt)
        write_pg(97, "")

        drift = planner.detect_pdf_batch_page_drift([93, 94, 95, 96, 97], cand, ocr_map)
        self.assertEqual(drift["reject_from"], 94)
        self.assertEqual(drift["rejected_pages"], [94, 95, 96, 97])
        self.assertNotIn(93, drift["rejected_pages"])

    def test_r1_pdf_clean_scanned_page_skips_round2_on_routine_ocr_noise(self):
        import pymupdf as fitz
        book = Path(self.tmp.name) / "scanned_r2_gate"
        ai = book / "ai_convert"
        atomic_json(ai / "book_analysis.json", {
            "book_type": "no_notes", "note_location": "none", "text_flow": "cjk", "writing_direction": "vertical",
        })
        atomic_json(ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 2}])
        atomic_json(ai / "edits/notes/chapter_001.json", {"schema_version": 2, "chapter_id": "001", "definitions": [], "issues": []})
        clean_p1 = "現代性與情感社會學的核心命題在於理解個體情緒如何受到社會結構、歷史文化與日常實踐的共同塑造與形塑。" * 3
        noisy_ocr_p1 = clean_p1.replace("塑造", "朔造").replace("理解", "埋解").replace("實踐", "實踐。")
        clean_p2 = (
            "甲段探討批判理論與精神醫學之間的歷史對話並深入分析情感失調背後的制度性根源與當代社會變遷脈絡，"
            "乙段進一步比較社會建構論與實證主義對現代憂鬱症候群的解釋框架與臨床分類標準差異以及歷史爭論，"
            "丙段總結當代文化批判在理解日常情緒政治與主體性形構上所提供的多層次理論資源與反思。"
        )
        # len > 120; keep >=65% aligned blocks (甲+丙) while replacing 乙 -> sim ~0.68 < 0.72
        severe_ocr_p2 = (
            "甲段探討批判理論與精神醫學之間的歷史對話並深入分析情感失調背後的制度性根源與當代社會變遷脈絡，"
            "完全錯誤且嚴重遺漏的失真文字內容取代原頁中段核心論述導致顯著語義偏離與大量脫漏現象，"
            "丙段總結當代文化批判在理解日常情緒政治與主體性形構上所提供的多層次理論資源與反思。"
        )
        atomic_json(book / "raw_pages_paddle.json", {
            "pages": [
                {"bookPage": 1, "markdown": noisy_ocr_p1},
                {"bookPage": 2, "markdown": severe_ocr_p2},
            ]
        })
        (ai / "page_images").mkdir(parents=True, exist_ok=True)
        for pno in (1, 2):
            (ai / f"page_images/page_{pno:03d}.png").write_bytes(b"img")
        doc = fitz.open()
        doc.new_page()
        doc.new_page()
        doc.save(book / "source.pdf")
        doc.close()

        out = Path(self.tmp.name) / "delivery_r2_gate"
        repair_calls = []

        def fake_batch(batch_pages, chapter_id, cand_dir, *args, **kwargs):
            hashes = {}
            for pno, txt in ((1, clean_p1), (2, clean_p2)):
                bp = Path(cand_dir) / f"ai_convert/edits/body/page_{pno:03d}.json"
                atomic_json(bp, {
                    "schema_version": 2, "book_page": pno, "chapter_id": chapter_id,
                    "mode": "vision", "reason_fallback": None, "regions": ["body"],
                    "paragraph_summary": {"continues_from_prev": False, "continues_to_next": False, "complete_paragraph_count": 1},
                    "paragraphs": [{"pid": f"p{pno:03d}_1", "kind": "body", "text": txt, "markers": [], "continues_from_prev": False, "continues_to_next": False}],
                    "metadata": {"header_removed": "", "issues": []},
                })
                hashes[bp.name] = bc.file_hash(bp)
            worker.write_audit(cand_dir, {"task": "body", "chapter": chapter_id, "pages": [1, 2], "status": "ok", "body_hashes": hashes})
            return (batch_pages, "ok", {})

        def fake_run_worker(cand_dir, chapter, task, page_num, provider, model, timeout, repair, **kwargs):
            repair_calls.append((page_num, kwargs.get("input_mode")))
            raise RuntimeError("stop")

        with patch.object(worker.harness_worker, "catalog", return_value={"opencode-go": {"request_deadline": 600, "default_model": "muse-ember-1.1-free"}}), \
             patch.object(worker, "get_provider_config", return_value={"model": "muse-ember-1.1-free"}), \
             patch.object(worker, "process_body_batch", side_effect=fake_batch), \
             patch.object(bc, "run_worker", side_effect=fake_run_worker), \
             patch.object(bc, "independent_vision_page", return_value=True):
            bc.convert_chapter(
                book, "001", out, provider="opencode-go", model="muse-ember-1.1-free", timeout=600, input_mode="pdf",
            )

        # Page 1 (~0.95 vs noisy OCR) must NOT trigger Round 2; Page 2 (<0.72 severe mismatch) triggers single-PNG repair
        self.assertEqual(repair_calls, [(2, "images")])


if __name__ == "__main__":
    unittest.main()
