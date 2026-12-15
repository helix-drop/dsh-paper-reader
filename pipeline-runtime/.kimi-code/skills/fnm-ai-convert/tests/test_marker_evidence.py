"""Offline protocol regressions. Synthetic cases are explicitly fixtures.

Run: python3 -m unittest discover -s .kimi-code/skills/fnm-ai-convert/tests -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import marker_evidence as me
import worker_call as worker
import marker_review
import candidate_workflow as cw
import candidate_review as cr
import gate_check
import repair_chapter


def page(text="A sentence.[^31]", markers=None):
    return {"book_page": 1, "chapter_id": "001", "paragraphs": [
        {"pid": "p001_1", "kind": "body", "text": text,
         "markers": markers if markers is not None else [{"anchor": "[^31]", "raw_glyph": "31", "kind": "endnote_num"}]}],
        "metadata": {"issues": []}}


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name)
        self.ai = self.book / "ai_convert"
        me.atomic_json(self.ai / "book_analysis.json", {"note_location": "chapter_end_notes"})
        me.atomic_json(self.ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 1}])
        me.atomic_json(self.ai / "edits/body/page_001.json", page())
        me.atomic_json(self.ai / "edits/notes/chapter_001.json", {"definitions": []})

    def prescan(self, hints):
        me.atomic_json(self.ai / "edits/prescan/chapter_001.json", {"verdict": "PASS", "hints": hints})

    def observe_fixture(self, refs, complete=True):
        # Synthetic bytes and model response test record integrity, not vision.
        img = self.ai / "page_images/page_001.png"
        img.parent.mkdir(exist_ok=True)
        img.write_bytes(b"synthetic-image-fixture")
        with patch.object(marker_review, "get_provider_config", return_value={"model": "test-reviewer"}), \
             patch.object(marker_review, "call_api", return_value=json.dumps({"complete": complete,
                 "uncertain_regions": [] if complete else ["blurred"], "references": refs})), \
             patch.object(marker_review, "extract_spec", return_value="image-only test specification"):
            return marker_review.observe(self.book, "001", 1, "kimi")

    def test_hints_remain_structured_and_preserve_duplicates(self):
        for value in ["[^31]、[^31]", ["[^31]", "[^31]"], [{"anchor": "[^31]"}, {"anchor": "[^31]"}]]:
            self.assertEqual(len(me.normalize_hints({"1": value})["1"]), 2)

    def test_missing_loaded_hint_is_detected(self):
        self.prescan({"1": [{"anchor": "[^99]", "context": "test"}]})
        hints = worker.load_prescan(self.book, "001")
        self.assertIsInstance(hints["1"], list)
        self.assertTrue(worker._audit_marker_completeness(page(), hints))

    def test_existing_hint_does_not_flag(self):
        self.assertFalse(worker._audit_marker_completeness(page(), {"1": "[^31]"}))

    def test_malformed_hints_fail_closed(self):
        for bad in [{"1": 42}, {"1": [None]}, {"1": "no anchor"}]:
            with self.assertRaises(ValueError):
                me.normalize_hints(bad)

    def test_page_bottom_cannot_be_enabled_by_cli(self):
        self.prescan({"1": "[^99]"})
        me.atomic_json(self.ai / "book_analysis.json", {"note_location": "per_page_bottom"})
        self.assertEqual(worker.load_prescan(self.book, "001", "chapter_end_notes"), {})

    def test_poor_ocr_policy(self):
        self.prescan({"1": "[^99]"})
        me.atomic_json(self.ai / "book_analysis.json", {"note_location": "mixed", "ocr_footnote_quality": "poor"})
        self.assertEqual(worker.load_prescan(self.book, "001"), {})

    def test_source_hash_change_rejects_stale_prescan(self):
        self.prescan({"1": "[^99]"})
        p = self.ai / "edits/prescan/chapter_001.json"
        d = me.read_json(p)
        d["source_hashes"] = {"raw_pages_mineru.json": "old"}
        me.atomic_json(p, d)
        with self.assertRaises(ValueError):
            worker.load_prescan(self.book, "001")

    def test_marker_conflict_never_calls_ocr(self):
        with patch.object(worker, "_run_ocr_rebuild") as rebuild:
            result = worker._apply_fallback_for_pages(str(self.book), "001", {1: ["marker_review_required"]})
            rebuild.assert_not_called()
            self.assertEqual(result[1], "marker_review_required")

    def test_note_change_rejects_stale_prescan(self):
        self.prescan({"1": "[^31]"})
        path = self.ai / "edits/prescan/chapter_001.json"
        data = me.read_json(path)
        data["notes_sha256"] = me.file_hash(self.ai / "edits/notes/chapter_001.json")
        me.atomic_json(path, data)
        self.assertTrue(worker.load_prescan(self.book, "001"))
        me.atomic_json(self.ai / "edits/notes/chapter_001.json", {"definitions": [], "changed": True})
        with self.assertRaises(ValueError):
            worker.load_prescan(self.book, "001")

    def test_marker_conflict_does_not_repeat_biased_body_prompt(self):
        with patch.object(worker, "process_body_batch") as body:
            result = worker._vision_retry_flagged({1: ["marker_review_required"]}, "001", str(self.book),
                {}, {}, "chapter_end_notes", "[^N]", {}, {}, 1, 0)
            body.assert_not_called()
            self.assertIn(1, result)

    def test_generic_repair_has_no_unguarded_ocr_branch(self):
        with patch.object(repair_chapter, "run_cmd", return_value=(False, "candidate_pending")) as run:
            self.assertFalse(repair_chapter.repair_page(str(self.book), "001", 1))
            self.assertEqual(run.call_count, 1)
            self.assertIn("worker_call.py", run.call_args.args[0][1])

    def test_duplicate_occurrences_are_not_deduplicated(self):
        p = page("A sentence.[^31] Another sentence.[^31b]", [
            {"anchor": "[^31]", "raw_glyph": "31"}, {"anchor": "[^31b]", "raw_glyph": "31"}])
        items = me.occurrences(p)
        comparison = me.compare_observation(items, {"references": [{"label": "31", "before": "A sentence.", "after": ""}]})
        self.assertEqual(comparison["matched"], 1)
        self.assertEqual(len(comparison["extra"]), 1)
        self.assertNotEqual(items[0]["occurrence_id"], items[1]["occurrence_id"])

    def test_same_digit_wrong_location_is_not_a_match(self):
        result = me.compare_observation(me.occurrences(page()), {"references": [
            {"label": "31", "before": "A different passage.", "after": ""}]})
        self.assertEqual(result["matched"], 0)

    def test_non_contiguous_printed_number_is_preserved(self):
        self.assertEqual(me.occurrences(page("Source.[^80]", [{"anchor": "[^80]", "raw_glyph": "⁸⁰"}]))[0]["printed_label"], "80")

    def test_uncertainty_cannot_claim_complete(self):
        with self.assertRaises(ValueError):
            me.validate_observation({"complete": True, "uncertain_regions": ["unreadable"], "references": []})

    def test_audited_observation_confirms_current_occurrence(self):
        self.observe_fixture([{"label": "31", "before": "A sentence.", "after": ""}])
        report = me.review_chapter(self.book, "001")
        self.assertEqual(report["visually_confirmed_pages"], [1])

    def test_observation_does_not_auto_accept_changed_body(self):
        self.observe_fixture([{"label": "31", "before": "A sentence.", "after": ""}])
        me.atomic_json(self.ai / "edits/body/page_001.json", page("A sentence.[^99]", [{"anchor": "[^99]"}]))
        self.assertIn("visual_reference_mismatch", {c["kind"] for c in me.review_chapter(self.book, "001")["conflicts"]})

    def test_modified_observation_is_rejected(self):
        self.observe_fixture([])
        index = me.read_json(self.ai / "marker_review/observations/page_001.json")
        path = self.ai / "marker_review/observations" / index["record"]
        path.write_text("{}")
        with self.assertRaises(ValueError):
            me.load_observation(self.book, 1)

    def test_modified_image_invalidates_observation(self):
        self.observe_fixture([])
        (self.ai / "page_images/page_001.png").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            me.load_observation(self.book, 1)

    def test_no_reference_page_is_valid_negative_sample(self):
        self.observe_fixture([])
        me.atomic_json(self.ai / "edits/body/page_001.json", page("A sentence.", []))
        self.assertEqual(me.review_chapter(self.book, "001")["status"], "clear")

    def test_unconfirmed_issue_requires_observation(self):
        p = page()
        p["metadata"]["issues"] = ["hint_not_confirmed: [^99]"]
        me.atomic_json(self.ai / "edits/body/page_001.json", p)
        self.assertIn("worker_unconfirmed", {c["kind"] for c in me.review_chapter(self.book, "001")["conflicts"]})

    def test_source_mismatch_is_not_silently_adopted(self):
        me.atomic_json(self.book / "raw_pages_mineru.json", {"pages": [{"bookPage": 1, "markdown": "A sentence. $^{1}$"}]})
        self.prescan({"1": [{"anchor": "[^31]", "context": "A sentence. $^{31}$"}]})
        p = self.ai / "edits/prescan/chapter_001.json"
        d = me.read_json(p); d["hint_engine"] = "mineru"; me.atomic_json(p, d)
        self.assertIn("prescan_source_conflict", {c["kind"] for c in me.review_chapter(self.book, "001")["conflicts"]})

    def test_observation_wrong_chapter_rejected_before_api(self):
        with patch.object(marker_review, "call_api") as api:
            with self.assertRaises(ValueError):
                marker_review.observe(self.book, "001", 2)
            api.assert_not_called()

    def test_candidate_text_regression_is_not_marker_only(self):
        self.assertFalse(cw.marker_only(page(), page("Rewritten sentence.[^31]")))
        self.assertTrue(cw.marker_only(page(), page("A sentence.[^32]")))

    def test_new_writer_hash_detects_later_tampering(self):
        p = self.ai / "edits/body/page_001.json"
        worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "status": "ok", "body_files": [str(p)]})
        p.write_text(p.read_text() + " ")
        errors = gate_check.check_body_provenance(str(self.book), [{"id": "001", "start_page": 1, "end_page": 1}])
        self.assertTrue(any("content hash differs" in e for e in errors))

    def test_pending_commit_blocks_gate(self):
        me.atomic_json(self.ai / "candidate_commit.json", {"status": "pending"})
        self.assertTrue(any("transaction is incomplete" in e for e in gate_check.check_unresolved_reports(str(self.book), ["001"])))
        from verify_page_json import verify_chapter
        self.assertIn("transaction is incomplete", verify_chapter(str(self.book), "001")[0][0])

    def test_candidate_cannot_adopt_unlogged_content(self):
        with patch.object(cw, "chapter_blocks", return_value=set()), patch.object(cw, "review_chapter", return_value={"conflicts": [], "visually_confirmed_pages": [1]}):
            # create fixture birth record; subsequent manual candidate change
            # intentionally lacks a corresponding writer record.
            original = self.ai / "edits/body/page_001.json"
            worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "status": "ok", "body_files": [str(original)]})
            stage = cw.create(self.book, "001", [1])
            me.atomic_json(stage / "ai_convert/edits/body/page_001.json", page("A sentence.[^32]", [{"anchor": "[^32]"}]))
            accepted, manifest = cw.adopt(stage)
            self.assertFalse(accepted)
            self.assertTrue(any("writer hash" in e for e in manifest["reasons"]))
            self.assertIn("[^31]", original.read_text())

    def test_candidate_metadata_adoption_binds_new_version(self):
        with patch.object(cw, "chapter_blocks", return_value=set()), patch.object(cw, "review_chapter", return_value={"conflicts": [], "visually_confirmed_pages": []}):
            original = self.ai / "edits/body/page_001.json"
            worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "status": "ok", "body_files": [str(original)]})
            stage = cw.create(self.book, "001", [1])
            path = stage / "ai_convert/edits/body/page_001.json"
            p = me.read_json(path); p["metadata"]["issues"].append("fixture metadata correction")
            me.atomic_json(path, p)
            worker.write_audit(stage, {"task": "body", "chapter": "001", "pages": [1], "status": "ok", "body_files": [str(path)]})
            accepted, manifest = cw.adopt(stage)
            self.assertTrue(accepted, manifest.get("reasons"))
            self.assertEqual(me.file_hash(path), me.file_hash(original))
            self.assertFalse(gate_check.check_body_provenance(str(self.book), [{"id": "001", "start_page": 1, "end_page": 1}]))

    def test_candidate_source_change_prevents_adoption(self):
        with patch.object(cw, "chapter_blocks", return_value=set()), patch.object(cw, "review_chapter", return_value={"conflicts": [], "visually_confirmed_pages": []}):
            original = self.ai / "edits/body/page_001.json"
            worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "status": "ok", "body_files": [str(original)]})
            stage = cw.create(self.book, "001", [1])
            original.write_text(original.read_text() + " ")
            accepted, manifest = cw.adopt(stage)
            self.assertFalse(accepted)
            self.assertTrue(any("source changed" in e for e in manifest["reasons"]))

    def test_candidate_adoption_promotes_visual_evidence(self):
        with patch.object(cw, "chapter_blocks", return_value=set()), patch.object(cw, "review_chapter", return_value={"conflicts": [], "visually_confirmed_pages": [1]}):
            original = self.ai / "edits/body/page_001.json"
            worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "model": "writer", "status": "ok", "body_files": [str(original)]})
            image = self.ai / "page_images/page_001.png"
            image.parent.mkdir(); image.write_bytes(b"synthetic-image-fixture")
            stage = cw.create(self.book, "001", [1])
            path = stage / "ai_convert/edits/body/page_001.json"
            me.atomic_json(path, page("A sentence.[^32]", [{"anchor": "[^32]", "raw_glyph": "32"}]))
            worker.write_audit(stage, {"task": "body", "chapter": "001", "pages": [1], "model": "writer", "status": "ok", "body_files": [str(path)]})
            with patch.object(marker_review, "get_provider_config", return_value={"model": "reviewer"}), \
                 patch.object(marker_review, "call_api", return_value=json.dumps({"complete": True, "uncertain_regions": [], "references": [{"label": "32", "before": "A sentence.", "after": ""}]})), \
                 patch.object(marker_review, "extract_spec", return_value="image-only test specification"):
                marker_review.observe(stage, "001", 1)
            accepted, manifest = cw.adopt(stage)
            self.assertTrue(accepted, manifest.get("reasons"))
            observation = me.load_observation(self.book, 1)
            self.assertEqual(observation["observation"]["references"][0]["label"], "32")
            self.assertEqual(me.file_hash(original), me.file_hash(path))

    def test_content_review_requires_current_candidate_hashes(self):
        with patch.object(cw, "chapter_blocks", return_value=set()):
            original = self.ai / "edits/body/page_001.json"
            worker.write_audit(self.book, {"task": "body", "chapter": "001", "pages": [1], "model": "writer", "status": "ok", "body_files": [str(original)]})
            img = self.ai / "page_images/page_001.png"
            img.parent.mkdir(); img.write_bytes(b"image fixture")
            stage = cw.create(self.book, "001", [1])
            path = stage / "ai_convert/edits/body/page_001.json"
            me.atomic_json(path, page("A changed sentence.[^31]"))
            worker.write_audit(stage, {"task": "body", "chapter": "001", "pages": [1], "model": "writer", "status": "ok", "body_files": [str(path)]})
            manifest, changed, images, payload = cr.inputs(stage)
            record = {"model": "independent-reviewer", "candidate_hashes": changed,
                      "image_hashes": images, "baseline_digest": me.digest(manifest["baseline_hashes"]),
                      "context_digest": me.digest(payload),
                      "verdict": {"checks": {k: True for k in cr.CHECKS}, "discrepancies": []}}
            review_path = stage.parent / "content_review.json"
            me.atomic_json(review_path, record)
            worker.write_audit(stage, {"task": "candidate_content_review", "status": "ok", "review_sha256": me.file_hash(review_path)})
            self.assertTrue(cr.valid_review(stage))
            path.write_text(path.read_text() + " ")
            self.assertFalse(cr.valid_review(stage))

    def test_content_review_includes_unchanged_notes(self):
        me.atomic_json(self.ai / "edits/notes/chapter_001.json", {"definitions": [
            {"anchor": "[^31]", "source_page": 1, "text": "Unchanged note fixture"}]})
        with patch.object(cw, "chapter_blocks", return_value=set()):
            stage = cw.create(self.book, "001", [1])
            me.atomic_json(stage / "ai_convert/edits/body/page_001.json", page("Changed sentence.[^31]"))
            context = cr.inputs(stage)[3][-1]
            self.assertEqual(context["kind"], "notes_context")
            self.assertEqual(context["original"], context["candidate"])
            self.assertEqual(context["candidate"][0]["text"], "Unchanged note fixture")

    def test_content_review_cannot_be_its_own_writer(self):
        with patch.object(cr, "inputs", return_value=({"baseline_hashes": {}}, {"file": "hash"}, {"1": "image"}, [])), \
             patch.object(cr, "read_json", return_value={"model": "same", "candidate_hashes": {"file": "hash"},
                 "image_hashes": {"1": "image"}, "baseline_digest": me.digest({})}), \
             patch.object(cr, "current_writer_models", return_value={"1": "same"}):
            self.assertFalse(cr.valid_review(self.book))


if __name__ == "__main__":
    unittest.main()
