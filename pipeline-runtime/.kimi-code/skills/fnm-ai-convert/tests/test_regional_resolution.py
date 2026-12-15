"""Synthetic adversarial local repairs; no book text or network requests."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import regional_resolution as rr
from marker_evidence import atomic_json, read_json


class RegionalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name) / "book"
        self.bp = self.book / "ai_convert/edits/body/page_001.json"
        self.np = self.book / "ai_convert/edits/notes/chapter_001.json"
        self.body = {"paragraphs": [{"pid": "p1", "text": "A sufficiently long synthetic sentence.[^1b]", "kind": "BODY"},
                                    {"pid": "p2", "text": "This other paragraph must remain unchanged.", "kind": "BODY"}]}
        self.notes = {"definitions": [{"anchor": a, "text": "Identical synthetic note.", "source_page": 4}
                                     for a in ("[^1]", "[^1b]")]}
        atomic_json(self.bp, self.body)
        atomic_json(self.np, self.notes)
        image = self.book / "ai_convert/page_images/page_001.png"
        image.parent.mkdir(); image.write_bytes(b"synthetic-only")
        self.regions = {r["id"]: r for r in rr.inventory(self.book, "001", 1)["regions"]}

    def op(self, rid, action="replace", **values):
        return {"region_id": rid, "expected_sha256": self.regions[rid]["expected_sha256"], "action": action, **values}

    def test_atomic_alias_correction_preserves_other_paragraph(self):
        # Both anchors must be available to scope the duplicate for this fixture.
        new = dict(self.body["paragraphs"][0], text="A sufficiently long synthetic sentence.[^1]")
        ops = [self.op("definition:[^1b]", "delete_duplicate", keep_anchor="[^1]"),
               self.op("paragraph:p1", value=new)]
        body, notes = rr.apply_operations(self.body, self.notes, ops, self.regions, 1, set())
        self.assertEqual(body["paragraphs"][1], self.body["paragraphs"][1])
        self.assertEqual(notes["definitions"], [self.notes["definitions"][0]])
        self.assertEqual(self.body["paragraphs"][0]["text"], "A sufficiently long synthetic sentence.[^1b]")

    def test_cannot_delete_unique_note_or_live_cross_page_reference(self):
        op = self.op("definition:[^1b]", "delete_duplicate", keep_anchor="[^1]")
        with self.assertRaisesRegex(ValueError, "still_referenced"):
            rr.apply_operations(self.body, self.notes, [op], self.regions, 1, {"[^1b]"})
        notes = copy.deepcopy(self.notes)
        notes["definitions"][0]["text"] = "Different note."
        with self.assertRaisesRegex(ValueError, "not_exact_duplicate"):
            rr.apply_operations(self.body, notes, [op], self.regions, 1, set())

    def test_stale_or_unscoped_changes_rejected(self):
        op = self.op("paragraph:p1", value=self.body["paragraphs"][0])
        op.pop("expected_sha256")
        changed = copy.deepcopy(self.body)
        changed["paragraphs"][0]["text"] += " changed"
        with self.assertRaisesRegex(ValueError, "stale_region"):
            rr.apply_operations(changed, self.notes, [op], self.regions, 1, set())
        op["region_id"] = "paragraph:outside"
        with self.assertRaisesRegex(ValueError, "unknown"):
            rr.apply_operations(self.body, self.notes, [op], self.regions, 1, set())

    def test_cannot_rewrite_definition_without_its_image(self):
        op = self.op("definition:[^1b]", value=dict(self.notes["definitions"][1], text="Different synthetic note."))
        with self.assertRaisesRegex(ValueError, "image_not"):
            rr.apply_operations(self.body, self.notes, [op], self.regions, 1, set())

    def test_unaligned_is_not_disagreement_and_copied_ocr_is_not_vote(self):
        source = "A sufficiently long synthetic sentense.1b"
        atomic_json(self.book / "raw_pages_paddle.json", {"pages": [{"bookPage": 1, "markdown": source}]})
        atomic_json(self.book / "raw_pages.json", {"pages": [{"bookPage": 1, "markdown": source}]})
        region = rr.inventory(self.book, "001", 1)["regions"][0]
        self.assertEqual(region["status"], "disagreement")
        self.assertEqual(region["ocr"]["raw_pages.json"]["status"], "same_text_as")
        self.assertEqual(rr.aligned(source, "完全无关的一段内容，不应当判定为同一区域。"), {"status": "unaligned"})

    def test_hash_change_does_not_hide_extra_same_type_failure(self):
        old = ["BLOCKED page 1 (" + "a" * 24 + ")"]
        new = ["BLOCKED page 1 (" + "b" * 24 + ")"]
        self.assertFalse(rr.blocker_counts(new) - rr.blocker_counts(old))
        self.assertTrue(rr.blocker_counts(new * 2) - rr.blocker_counts(old))

    def test_equal_number_of_marker_errors_cannot_hide_new_wrong_location(self):
        path = self.book / "ai_convert/marker_review/chapter_001.json"
        def report(pid):
            return {"conflicts": [{"page": 1, "kind": "visual_reference_mismatch", "detail": {
                "missing": [], "extra": [{"pid": pid, "anchor": "[^1]", "before": "a specific context"}]}}]}
        atomic_json(path, report("p1"))
        before = rr.marker_blockers(self.book, "001")
        atomic_json(path, report("p2"))
        self.assertTrue(rr.marker_blockers(self.book, "001") - before)

    def test_good_group_survives_bad_group_and_uses_one_request(self):
        first = dict(self.body["paragraphs"][0], text="A sufficiently long synthetic sentence.[^1]")
        second = dict(self.body["paragraphs"][1], kind="INVALID")
        response = {"groups": [
            {"basis": "synthetic evidence", "operations": [self.op("paragraph:p1", value=first)]},
            {"basis": "synthetic evidence", "operations": [self.op("paragraph:p2", value=second)]}],
            "decisions": []}
        def checks(book, chapter):
            return ["BLOCKED invalid kind"] if read_json(self.bp)["paragraphs"][1]["kind"] == "INVALID" else []
        with patch("bounded_chapter.independent_vision_page", return_value=True), \
             patch("worker_call.get_provider_config", return_value={"model": "synthetic"}), \
             patch("bounded_chapter.chapter_checks", side_effect=checks), \
             patch("worker_call.call_api", return_value=json.dumps(response)) as call:
            rr.repair(self.book, "001", "body", 1, "fixture", None, 1, ["page 1: synthetic finding"])
        self.assertEqual(call.call_count, 1)
        self.assertEqual(read_json(self.bp)["paragraphs"], [first, self.body["paragraphs"][1]])
        result = read_json(Path(self.tmp.name) / "regional/result.json")
        self.assertEqual([g["status"] for g in result["groups"]], ["selected", "retained_previous"])

    def test_model_cannot_clear_uncertainty_without_the_definition_image(self):
        response = {"groups": [], "decisions": [
            {"region_id": "definition:[^1b]", "status": "keep", "basis": "unsupported model claim"},
            {"region_id": "paragraph:p2", "status": "keep", "basis": "first decision"},
            {"region_id": "paragraph:p2", "status": "uncertain", "basis": "conflicting decision"}]}
        with patch("bounded_chapter.independent_vision_page", return_value=True), \
             patch("worker_call.get_provider_config", return_value={"model": "synthetic"}), \
             patch("worker_call.call_api", return_value=json.dumps(response)):
            rr.repair(self.book, "001", "body", 1, "fixture", None, 1, ["page 1: synthetic finding"])
        report = read_json(Path(self.tmp.name) / "regional/result.json")
        self.assertIn("definition:[^1b]", report["unresolved_regions"])
        self.assertIn("paragraph:p2", report["unresolved_regions"])
        self.assertTrue(all(d["status"] == "uncertain" for d in report["decisions"]))

    def test_replace_paragraph_infers_missing_marker_kind(self):
        new = {
            "pid": "p1",
            "kind": "body",
            "text": "A sufficiently long synthetic sentence.[^1]",
            "markers": [{"anchor": "[^1]", "raw_glyph": "¹"}],
        }
        notes = {"definitions": [{"anchor": "[^1]", "kind": "endnote_num", "text": "Identical synthetic note.", "source_page": 4}]}
        regions = {r["id"]: r for r in rr.inventory(self.book, "001", 1)["regions"]}
        body, _ = rr.apply_operations(self.body, notes, [self.op("paragraph:p1", value=new)], regions, 1, set())
        self.assertEqual(body["paragraphs"][0]["markers"][0]["kind"], "endnote_num")


if __name__ == "__main__":
    unittest.main()
