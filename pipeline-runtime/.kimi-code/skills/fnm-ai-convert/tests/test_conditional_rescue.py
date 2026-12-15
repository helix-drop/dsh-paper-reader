"""Budget, evidence and interruption tests; synthetic content, no network."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bounded_chapter as bc
import conditional_rescue as rescue
import worker_call
from marker_evidence import atomic_json, read_json
from test_marker_evidence import page


class RescueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name) / "book"
        self.ai = self.book / "ai_convert"
        self.out = Path(self.tmp.name) / "delivery"
        self.plan = Path(self.tmp.name) / "plan.json"
        atomic_json(self.ai / "chapters.json", [{"id": "001", "start_page": 1, "end_page": 2}])
        atomic_json(self.ai / "book_analysis.json", {"note_location": "per_page_bottom"})
        atomic_json(self.ai / "edits/notes/chapter_001.json", {"definitions": []})
        atomic_json(self.book / "raw_pages_paddle.json", {"pages": [{"bookPage": 1, "markdown": "OCR sample"}]})
        for p in (1, 2):
            data = page(); data["book_page"] = p; data["paragraphs"][0]["pid"] = f"p{p:03d}_1"
            atomic_json(self.ai / f"edits/body/page_{p:03d}.json", data)
            image = self.ai / f"page_images/page_{p:03d}.png"
            image.parent.mkdir(exist_ok=True); image.write_bytes(f"synthetic image {p}".encode())
        self.model = Mock(return_value=([], "review_pending"))
        bc.convert_chapter(self.book, "001", self.out, pages=[1], worker_fn=self.model)
        self.assertEqual(self.model.call_count, 1)
        offer = next(o for o in read_json(self.out / "rescue-inputs.json") if o["page"] == 1)
        self.data = {"schema_version": 1, "chapter": "001", "page": 1, "input_hashes": offer["input_hashes"],
                     "issue_ids": [offer["issues"][0]["id"]], "evidence": [offer["available_evidence"][0]],
                     "reason": "Check the specific boundary using the adjacent source page."}
        atomic_json(self.plan, self.data)

    def call(self, **kwargs):
        return bc.convert_chapter(self.book, "001", self.out, pages=[1], worker_fn=self.model,
                                  rescue_plan=self.plan, **kwargs)

    def test_default_stops_at_two_without_extra_request(self):
        bc.convert_chapter(self.book, "001", self.out, pages=[1], worker_fn=self.model)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(read_json(self.out / "state.json")["attempts"]["1"]["used"], 2)

    def test_failure_spends_final_slot_and_context_budget_and_keeps_output(self):
        before = (self.out / "output/chapter_001.pending.md").read_bytes()
        self.model.side_effect = TimeoutError("synthetic timeout")
        output, report = self.call()
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(report["model_attempts"]["1"]["used"], 3)
        self.assertEqual(report["model_attempts"]["2"]["used"], 2)
        self.assertEqual((output / "chapter_001.pending.md").read_bytes(), before)
        self.assertEqual((self.out / "before-rescue/page_001/chapter_001.pending.md").read_bytes(), before)
        self.data["reason"] = "Reworded objective must not reset the budget"
        atomic_json(self.plan, self.data)
        self.call()
        self.assertEqual(self.model.call_count, 2)

    def test_crash_reserves_slot_before_request(self):
        self.model.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.call()
        self.assertEqual(read_json(self.out / "state.json")["attempts"]["1"]["used"], 3)
        self.model.side_effect = None
        self.call()
        self.assertEqual(self.model.call_count, 2)
        self.assertTrue((self.out / "output/chapter_001.pending.md").exists())

    def test_same_image_or_missing_problem_or_stale_input_cannot_trigger(self):
        for field, value in (("evidence", []), ("issue_ids", []), ("input_hashes", {}),
                             ("evidence", [{"page": 1, "sha256": self.data["input_hashes"]["ai_convert/page_images/page_001.png"]}])):
            data = copy.deepcopy(self.data); data[field] = value; atomic_json(self.plan, data)
            self.call()
            self.assertEqual(self.model.call_count, 1)
        self.assertEqual(read_json(self.out / "state.json")["attempts"]["1"]["used"], 2)

    def test_changed_image_or_original_source_rejected(self):
        (self.ai / "page_images/page_002.png").write_bytes(b"new version")
        self.call()
        self.assertEqual(self.model.call_count, 1)

    def test_exhausted_context_page_cannot_be_used_again(self):
        state = read_json(self.out / "state.json"); state["attempts"]["2"]["used"] = 3
        atomic_json(self.out / "state.json", state)
        self.call()
        self.assertEqual(self.model.call_count, 1)

    def test_checks_only_never_starts_rescue(self):
        self.call(checks_only=True)
        self.assertEqual(self.model.call_count, 1)

    def test_refusal_does_not_trigger_another_request(self):
        state = read_json(self.out / "state.json")
        state["attempts"]["1"]["history"][-1].update(state="failed", failure_kind="refusal")
        atomic_json(self.out / "state.json", state)
        self.call()
        self.assertEqual(self.model.call_count, 1)

    def test_service_failure_alone_is_not_a_repair_problem(self):
        state = read_json(self.out / "state.json")
        state["attempts"]["1"]["history"][-1].update(state="failed")
        stage = Path(state["book"])
        self.assertEqual(rescue.options(stage, "001", [("body", 1), ("body", 2)], self.out, state, [], []), [])

    def test_full_worker_receives_actual_supplemental_image(self):
        stage = Path(read_json(self.out / "state.json")["book"])
        atomic_json(stage / ".rescue.json", self.data)
        image = str(stage / "ai_convert/page_images/page_001.png")
        cfg = {"wire": "codex_responses", "rescue_book": str(stage)}
        with patch.object(worker_call, "_call_codex_responses", return_value="{}") as call:
            worker_call.call_api(cfg, "complete original worker specification", [image])
        _, prompt, images = call.call_args.args
        self.assertTrue(prompt.startswith("complete original worker specification"))
        self.assertEqual(len(images), 2)
        self.assertTrue(images[-1].endswith("page_002.png"))

    def test_third_round_completed_commit_restores_status_and_context_without_request(self):
        stage = Path(read_json(self.out / 'state.json')['book'])
        target = stage / 'ai_convert/edits/body/page_001.json'
        old = target.read_bytes()
        original = rescue.atomic_json
        def merge(*args):
            target.write_bytes(old + b'\n')
        def write(path, data):
            if Path(path).name == 'state.json' and data.get('rescue_decision', {}).get('status') == 'finished':
                raise KeyboardInterrupt('synthetic crash after completed third-round commit')
            original(path, data)
        with patch.object(bc, 'select_attempt', return_value=(True, 'selected_with_checks')), \
             patch.object(bc, 'merge_attempt', side_effect=merge), patch.object(rescue, 'atomic_json', side_effect=write):
            with self.assertRaises(KeyboardInterrupt):
                self.call()
        _, report = self.call()
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(target.read_bytes(), old + b'\n')
        final = report['model_attempts']['1']['history'][-1]
        self.assertEqual(final['state'], 'selected')
        self.assertEqual(final['outcome'], 'recovered_commit')
        self.assertFalse(report['model_attempts']['1']['last_failed'])
        self.assertEqual(report['model_attempts']['2']['history'][-1]['request_outcome'], 'selected')

    def test_partial_commit_restores_previous_content_on_failure_or_restart(self):
        stage = Path(read_json(self.out / "state.json")["book"])
        target = stage / "ai_convert/edits/body/page_001.json"
        before = target.read_bytes()
        candidate = self.out / "fake-attempt/book"
        candidate.mkdir(parents=True)
        def broken(*args):
            target.write_bytes(b"partially written synthetic content")
            raise OSError("synthetic disk failure")
        with self.assertRaises(OSError):
            rescue.commit_selection(stage, candidate, "001", 1, self.out, broken)
        self.assertEqual(target.read_bytes(), before)
        def interrupted(*args):
            target.write_bytes(b"synthetic interrupted write")
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            rescue.commit_selection(stage, candidate, "001", 1, self.out, interrupted)
        rescue.recover_selection(stage, self.out)
        self.assertEqual(target.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
