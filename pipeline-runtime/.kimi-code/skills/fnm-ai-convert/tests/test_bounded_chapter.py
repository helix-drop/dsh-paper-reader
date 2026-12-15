"""Preserve v2 checks/rendering while bounding model work; synthetic fixtures."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bounded_chapter as bc
import worker_call as worker
from marker_evidence import atomic_json, read_json
from test_marker_evidence import page


class ReliableBoundedTests(unittest.TestCase):
    def test_mimo_deadline_and_explicit_override(self):
        for explicit, expected in [(None, 600), (75, 75)]:
            model = Mock(side_effect=RuntimeError("synthetic request failure"))
            bc.convert_chapter(self.book, "001", self.out / str(expected),
                               provider="mimo", timeout=explicit, worker_fn=model)
            self.assertEqual(model.call_count, 1)
            self.assertTrue(all(c.args[6] == expected for c in model.call_args_list))

    def test_mimo_payload_and_model_override(self):
        for name in ["mimo-v2.6-flash", "mimo-v2.6-pro"]:
            with patch.object(worker, "load_api_key", return_value="synthetic-key"):
                cfg = worker.get_provider_config("mimo", name)
            cfg["bounded_attempt"] = True
            with patch.object(worker, "_post_with_deadline", return_value=b'{"choices":[{"message":{"content":"OK"}}]}') as post:
                self.assertEqual(worker.call_api(cfg, "fixture", []), "OK")
            payload = json.loads(post.call_args.args[0].data)
            self.assertEqual(payload["model"], name)
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertNotIn("temperature", payload)
            self.assertNotIn("top_p", payload)
            self.assertEqual(post.call_args.args[1:], (600, 600))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name) / "book"
        self.ai = self.book / "ai_convert"
        self.out = Path(self.tmp.name) / "delivery"
        atomic_json(self.ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 1}])
        atomic_json(self.ai / "book_analysis.json", {"book_type": "footnote_only", "note_location": "per_page_bottom"})
        atomic_json(self.ai / "edits/notes/chapter_001.json", {"schema_version": 2, "chapter_id": "001", "definitions": [], "issues": []})
        atomic_json(self.book / "raw_pages_paddle.json", {"pages": [{"bookPage": 1, "markdown": "Synthetic OCR recovery text."}]})
        image = self.ai / "page_images/page_001.png"
        image.parent.mkdir(); image.write_bytes(b"synthetic-image")

    def test_two_failures_keep_checks_and_deliver_ocr(self):
        def failed(*args):
            self.assertTrue((self.out / "ocr-backup/output.md").exists())
            raise RuntimeError("synthetic model failure")
        model = Mock(side_effect=failed)
        output, report = bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(worker.DEFAULT_PROVIDER, "mimo")
        self.assertTrue(all(c.args[4] == "mimo" and c.args[6] == 600
                            for c in model.call_args_list))
        selected = Path(read_json(self.out / "state.json")["book"])
        body = read_json(selected / "ai_convert/edits/body/page_001.json")
        self.assertEqual(body["mode"], "ocr_fallback")
        self.assertEqual(body["paragraphs"][0]["text"], "Synthetic OCR recovery text.")
        self.assertNotIn("notes_definitions", body)
        self.assertEqual(report["quality_status"], "program_checks_passed")
        bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertFalse((self.ai / "edits/body/page_001.json").exists())
        self.assertIsNotNone(output)

    def test_existing_result_counts_as_first_round(self):
        atomic_json(self.ai / "edits/body/page_001.json", page())
        model = Mock(side_effect=RuntimeError("synthetic failure"))
        output, report = bc.convert_chapter(self.book, "001", self.out, pages=[1], worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(report["model_attempts"]["1"]["used"], 2)
        self.assertIn("A sentence.[^31]", (output / "chapter_001.pending.md").read_text())
        self.assertEqual(read_json(self.ai / "edits/body/page_001.json"), page())

    def test_no_ocr_or_model_text_delivers_page_image(self):
        (self.book / "raw_pages_paddle.json").unlink()
        model = Mock(side_effect=RuntimeError("synthetic refusal"))
        output, report = bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual((output / "images/page_001.png").read_bytes(), b"synthetic-image")
        self.assertIn("images/page_001.png", (output / "chapter_001.pending.md").read_text())
        self.assertEqual(report["model_attempts"]["1"]["history"][-1]["failure_kind"], "refusal")

    def test_unchanged_failed_candidate_is_not_new_content(self):
        atomic_json(self.ai / "edits/body/page_001.json", page())
        selected, reason = bc.select_attempt(self.book, self.book, "001", "body", 1, [], [])
        self.assertFalse(selected)
        self.assertEqual(reason, "no_content_change")

    def test_pending_export_keeps_orphan_and_duplicate_definitions(self):
        atomic_json(self.ai / "edits/body/page_001.json", page())
        definitions = [{"anchor": "[^99]", "kind": "page_footnote_num", "displayed_number": "99",
                        "source_page": 1, "text": text} for text in ("First unreferenced note.", "Second conflicting definition.")]
        atomic_json(self.ai / "edits/notes/chapter_001.json", {"definitions": definitions})
        output, report = bc.convert_chapter(self.book, "001", self.out, checks_only=True)
        md = (output / "chapter_001.pending.md").read_text()
        self.assertIn(definitions[0]["text"], md)
        self.assertIn(definitions[1]["text"], md)
        self.assertEqual(len(read_json(output / "structured/notes/chapter_001.json")["definitions"]), 2)
        self.assertEqual(report["quality_status"], "pending")

    def test_body_worker_keeps_audit_without_hidden_calls(self):
        atomic_json(self.book / ".candidate.json", {"fixture": True})
        body = page()
        body["mode"] = "vision"
        body["reason_fallback"] = None
        response = {"body_pages": [body], "notes_definitions": []}
        cfg = {"model": "fixture", "bounded_workflow": True, "bounded_attempt": True}
        with patch.object(worker, "call_api", return_value=json.dumps(response)) as call, \
             patch.object(worker, "_audit_body_page", return_value=["paragraph_summary_mismatch"]) as audit, \
             patch.object(worker, "_vision_retry_flagged") as retry, \
             patch.object(worker, "_apply_fallback_for_pages") as fallback:
            result = worker.process_body_batch([1], "001", str(self.book), {}, {}, "per_page_bottom", "per_chapter: [^N]", cfg, 0)
            self.assertEqual(call.call_count, 1)
            audit.assert_called_once()
            retry.assert_not_called()
            fallback.assert_not_called()
            self.assertEqual(result[1], "review_pending")

    def test_mixed_page_uses_body_worker_for_body_and_notes(self):
        jobs = bc.jobs_for({"start_page": 1, "end_page": 4, "note_pages": [3, 4]}, {"note_location": "chapter_end_notes"})
        self.assertIn(("body", 3), jobs)
        self.assertNotIn(("notes", 3), jobs)
        self.assertIn(("notes", 4), jobs)
        self.assertNotIn(("body", 4), jobs)

    def test_structural_repairs_keep_full_worker_route(self):
        self.assertTrue(bc.needs_full_worker("notes", 4, []))
        self.assertTrue(bc.needs_full_worker("body", 1, ["BLOCKED: page 1 coverage missing text"]))
        self.assertTrue(bc.needs_full_worker("body", 1, ["BLOCKED: anchor [^1] referenced but no definition"]))
        self.assertFalse(bc.needs_full_worker("body", 1, ["BLOCKED: page 2 coverage missing text"]))
        self.assertFalse(bc.needs_full_worker("body", 1, ["BLOCKED: marker_review page 1 visual_reference_mismatch"]))

    def test_source_disagreement_triggers_repair_even_when_old_checks_pass(self):
        data = page()
        data["paragraphs"][0]["text"] = "This is a disputed synthetic word.[^31]"
        atomic_json(self.ai / "edits/body/page_001.json", data)
        atomic_json(self.book / "raw_pages_paddle.json", {"pages": [
            {"bookPage": 1, "markdown": "This is a dispuled synthetic word.31"}]})
        model = Mock(side_effect=RuntimeError("synthetic timeout"))
        with patch.object(bc, "chapter_checks", return_value=[]):
            _, report = bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(report["model_attempts"]["1"]["used"], 2)
        self.assertGreater(report["source_comparison"]["different_regions"], 0)

    def test_source_change_keeps_old_snapshot_pending(self):
        model = Mock(side_effect=RuntimeError("synthetic failure"))
        bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        atomic_json(self.book / "raw_pages_paddle.json", {"pages": []})
        _, report = bc.convert_chapter(self.book, "001", self.out, worker_fn=model)
        self.assertEqual(model.call_count, 1)
        self.assertTrue(any("source changed" in e for e in report["errors"]))

    def test_fallback_chain_and_ocr_only_after_every_model_fails(self):
        seen = []

        def worker(candidate, chapter, task, page_no, provider, model, timeout, repair):
            seen.append(model)
            if model != "kimi-fallback" or seen.count("kimi-fallback") > 1:
                raise RuntimeError("synthetic model failure")
            body = page()
            body["mode"] = "vision"
            body["reason_fallback"] = None
            atomic_json(Path(candidate) / "ai_convert/edits/body/page_001.json", body)
            return ([page_no], "ok")

        def accept(before, after, chapter, task, page, old_errors, new_errors):
            data = read_json(Path(after) / "ai_convert/edits/body/page_001.json", {})
            if data.get("mode") == "vision":
                return True, "selected_with_checks"
            return False, "no_content_change"

        with patch.object(bc, "select_attempt", side_effect=accept):
            bc.convert_chapter(self.book, "001", self.out, worker_fn=worker, fallbacks=[
                {"provider": "kimi", "model": "kimi-fallback"}])
        selected = Path(read_json(self.out / "state.json")["book"])
        body = read_json(selected / "ai_convert/edits/body/page_001.json")
        self.assertEqual(body["mode"], "vision")
        self.assertIn("A sentence.[^31]", body["paragraphs"][0]["text"])
        self.assertIn(None, seen)
        self.assertIn("kimi-fallback", seen)
        self.assertEqual(seen.count(None), seen.count("kimi-fallback"))

    def test_all_configured_models_fail_before_ocr(self):
        model = Mock(side_effect=RuntimeError("synthetic model failure"))
        bc.convert_chapter(self.book, "001", self.out, worker_fn=model, fallbacks=[
            {"provider": "kimi", "model": "kimi-a"},
            {"provider": "gemini", "model": "gemini-a"},
            {"provider": "minimax", "model": "dropped"},
        ])
        counts = {}
        for call in model.call_args_list:
            counts[call.args[5]] = counts.get(call.args[5], 0) + 1
        self.assertEqual(set(counts), {None, "kimi-a", "gemini-a"})
        self.assertEqual(set(counts.values()), {1})
        selected = Path(read_json(self.out / "state.json")["book"])
        body = read_json(selected / "ai_convert/edits/body/page_001.json")
        self.assertEqual(body["mode"], "ocr_fallback")
        self.assertEqual(body["paragraphs"][0]["text"], "Synthetic OCR recovery text.")
        audit = (selected / "ai_convert/worker_audit.jsonl").read_text()
        self.assertIn("vision_attempts_exhausted", audit)

    def test_later_failure_keeps_selected_vision_page(self):
        original = page()
        original["mode"] = "vision"
        original["reason_fallback"] = None
        atomic_json(self.ai / "edits/body/page_001.json", original)
        model = Mock(side_effect=RuntimeError("IncompleteRead(71 bytes read)"))
        _, report = bc.convert_chapter(self.book, "001", self.out, pages=[1], worker_fn=model)
        selected = Path(read_json(self.out / "state.json")["book"])
        body = read_json(selected / "ai_convert/edits/body/page_001.json")
        self.assertEqual(body, original)
        self.assertEqual(report["model_attempts"]["1"]["used"], 2)
        self.assertTrue(report["model_attempts"]["1"]["last_failed"])
        self.assertFalse(report["model_attempts"]["1"].get("fallback_applied"))

    def test_bounded_timeout_does_not_repeat_billable_request(self):
        cfg = {"api_key":"fixture", "api_base":"https://invalid.example", "model":"fixture",
               "temperature":0, "bounded_attempt":True}
        with patch.object(worker, "_post_with_deadline", side_effect=TimeoutError("fixture")) as post:
            with self.assertRaisesRegex(RuntimeError, "TimeoutError"):
                worker.call_api(cfg, "fixture", [])
        self.assertEqual(post.call_count, 1)


    def test_vision_chain_keeps_two_distinct_fallbacks(self):
        chain = bc.vision_chain("mimo", "mimo-v2.6-flash", [
            {"provider": "mimo", "model": "mimo-v2.6-flash"},
            {"provider": "kimi", "model": "kimi-a"},
            {"provider": "gemini", "model": "gemini-a"},
            {"provider": "minimax", "model": "extra"},
        ])
        self.assertEqual([(item["provider"], item["model"], item["role"]) for item in chain], [
            ("mimo", "mimo-v2.6-flash", "primary"),
            ("kimi", "kimi-a", "fallback"),
            ("gemini", "gemini-a", "fallback"),
        ])
        harness = bc.vision_chain("xiaomi", "mimo-v2.6-flash", [{"provider": "kimi-coding", "model": "k3"}])
        self.assertEqual([(item["provider"], item["model"]) for item in harness], [
            ("xiaomi", "mimo-v2.6-flash"),
            ("kimi-coding", "k3"),
        ])
        with self.assertRaises(ValueError):
            bc.vision_chain("mimo", "mimo-v2.6-flash", [{"provider": "missing", "model": "x"}])
        self.assertEqual(bc.parse_fallback_args(["kimi:kimi-a", "gemini:gemini-a"]), [
            {"provider": "kimi", "model": "kimi-a"},
            {"provider": "gemini", "model": "gemini-a"},
        ])
        with self.assertRaises(ValueError):
            bc.parse_fallback_args(["kimi:a", "gemini:b", "minimax:c"])
        with self.assertRaises(ValueError):
            bc.parse_fallback_args(["kimi"])

    def test_ocr_split_keeps_body_and_marks_recovered_notes(self):
        body, notes = bc.split_body_and_notes(["Synthetic OCR recovery text."], 1)
        self.assertEqual(body, ["Synthetic OCR recovery text."])
        self.assertEqual(notes, [])
        body, notes = bc.split_body_and_notes(["c. 96 remains a citation."], 1)
        self.assertEqual(notes, [])
        self.assertIn("c. 96", body[0])
        body, notes = bc.split_body_and_notes(["found to be in 128 6 Geo. IV, c. 78."], 66)
        self.assertEqual(body, ["found to be in"])
        self.assertEqual(notes[0]["anchor"], "[^128]")
        self.assertTrue(notes[0]["text"].startswith("6 Geo. IV"))
        body, notes = bc.split_body_and_notes([
            "The Isles.80 still apply.",
            "80 37 Geo. III, c. 118, s. 3.",
        ], 66)
        self.assertEqual(body, ["The Isles.[^80] still apply."])
        self.assertEqual(notes[0]["text"], "37 Geo. III, c. 118, s. 3.")
        body, notes = bc.split_body_and_notes(["1 Tasmanian Archives, Royal Derwent Hospital."], 13)
        self.assertEqual(notes, [])
        self.assertTrue(body[0].startswith("1 Tasmanian"))

    def test_select_attempt_keeps_definitions_and_rejects_continuity_regression(self):
        old = page("our prejudices continue from the previous page.")
        old["paragraphs"][0]["continues_from_prev"] = True
        new = page("our prejudices continue from the previous page.")
        new["paragraphs"][0]["continues_from_prev"] = False
        self.assertTrue(bc.continuity_regressed(old, new))
        atomic_json(self.ai / "edits/body/page_001.json", old)
        after = Path(self.tmp.name) / "after"
        atomic_json(after / "ai_convert/edits/body/page_001.json", new)
        atomic_json(after / "ai_convert/edits/notes/chapter_001.json", {"definitions": []})
        with patch("native_text_evidence.check_changes", return_value=[]), \
             patch("verify_page_json.verify_body_page", return_value=(True, [])):
            selected, reason = bc.select_attempt(self.book, after, "001", "body", 1, [], [])
        self.assertFalse(selected)
        self.assertEqual(reason, "continuity_regression")

        defined = page("Archive line.[^1]", markers=[{"anchor": "[^1]"}])
        completed = page("Archive line.[^1]", markers=[{"anchor": "[^1]"}])
        completed["notes_definitions"] = [{
            "anchor": "[^1]", "text": "Tasmanian Archives, Royal Derwent Hospital.",
            "displayed_number": "1"}]
        self.assertTrue(bc.supplies_missing_bottom_definitions(defined, completed))
        atomic_json(self.ai / "edits/body/page_001.json", defined)
        atomic_json(after / "ai_convert/edits/body/page_001.json", completed)
        with patch("native_text_evidence.check_changes", return_value=[]), \
             patch("verify_page_json.verify_body_page", return_value=(True, [])):
            selected, reason = bc.select_attempt(self.book, after, "001", "body", 1, [], [])
        self.assertTrue(selected)
        self.assertEqual(reason, "selected_with_checks")
        hollow = page("x " * 80, markers=[{"anchor": "[^1]"}])
        hollow["notes_definitions"] = completed["notes_definitions"]
        atomic_json(after / "ai_convert/edits/body/page_001.json", hollow)
        with patch("native_text_evidence.check_changes", return_value=[]), \
             patch("verify_page_json.verify_body_page", return_value=(False, ["BLOCKED: page 1 schema"])):
            selected, reason = bc.select_attempt(self.book, after, "001", "body", 1, [], ["BLOCKED: page 1 schema"])
        self.assertFalse(selected)
        self.assertEqual(reason, "new_structural_or_evidence_failure")


if __name__ == "__main__":
    unittest.main()
