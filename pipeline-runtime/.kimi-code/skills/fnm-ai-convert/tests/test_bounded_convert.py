"""Synthetic failure fixtures for the two-round delivery contract."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bounded_convert as bc
import worker_call as worker
from marker_evidence import atomic_json, read_json


class TwoRoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = Path(self.tmp.name)
        self.image = self.book / "ai_convert/page_images/page_001.png"
        self.image.parent.mkdir(parents=True)
        self.image.write_bytes(b"synthetic-image")
        self.text = "A complete source paragraph with a note 31."
        self.source("raw_pages_paddle.json", self.text)

    def source(self, name, text):
        atomic_json(self.book / name, {"pages": [{"bookPage": 1, "markdown": text}]})

    def test_ocr_is_saved_before_refusal_and_no_third_round(self):
        def refusal(*args):
            output = self.book / "ai_convert/delivery/output.md"
            self.assertIn(self.text, output.read_text())
            raise RuntimeError("synthetic moderation refusal")
        model = Mock(side_effect=refusal)
        output, report = bc.convert(self.book, [1], model_call=model)
        self.assertIn(self.text, output.read_text())
        self.assertEqual(report["pages"][0]["rounds_used"], 2)
        self.assertEqual(report["pages"][0]["round2_state"], "failed")
        bc.convert(self.book, [1], model_call=model)
        self.assertEqual(model.call_count, 1)

    def test_matching_ocr_finishes_in_first_round(self):
        self.source("raw_pages_mineru.json", self.text)
        model = Mock(side_effect=AssertionError("model must not run"))
        _, report = bc.convert(self.book, [1], model_call=model)
        model.assert_not_called()
        self.assertEqual(report["pages"][0]["rounds_used"], 1)

    def test_usable_model_result_selected_without_review(self):
        corrected = self.text.replace("31", "32")
        model = Mock(return_value=({"markdown": corrected, "complete": True, "unresolved": []}, "test-model"))
        output, report = bc.convert(self.book, [1], model_call=model)
        self.assertIn(corrected, output.read_text())
        self.assertEqual(report["pages"][0]["selected_source"], "model")
        self.assertEqual(model.call_count, 1)

    def test_truncated_model_keeps_ocr_and_candidate(self):
        model = Mock(return_value=({"markdown": "A", "complete": True, "unresolved": []}, "test-model"))
        output, report = bc.convert(self.book, [1], model_call=model)
        self.assertIn(self.text, output.read_text())
        self.assertIn("model_length_change", report["pages"][0]["issues"])
        data = read_json(output.parent / "pages/page_001.json")
        self.assertEqual(data["model_candidate"]["markdown"], "A")

    def test_both_empty_still_produce_output(self):
        self.source("raw_pages_paddle.json", "")
        output, report = bc.convert(self.book, [1], model_call=Mock(return_value=(None, "test-model")))
        self.assertIn("暂无可用识别文本", output.read_text())
        self.assertIn(str(self.image), output.read_text())
        self.assertEqual(report["delivery_status"], "produced")

    def test_partial_model_is_preserved_when_ocr_empty(self):
        self.source("raw_pages_paddle.json", "")
        output, report = bc.convert(self.book, [1], model_call=Mock(return_value=(
            {"markdown": "Readable text [?]", "complete": False, "unresolved": ["blurred bottom"]}, "test-model")))
        self.assertIn("Readable text [?]", output.read_text())
        self.assertEqual(report["quality_status"], "unresolved")

    def test_interrupted_attempt_does_not_restart(self):
        output, _ = bc.convert(self.book, [1], ocr_only=True)
        path = output.parent / "pages/page_001.json"
        data = read_json(path)
        data.update(rounds_used=2, round2_state="started")
        atomic_json(path, data)
        model = Mock()
        _, report = bc.convert(self.book, [1], model_call=model)
        model.assert_not_called()
        self.assertEqual(report["pages"][0]["round2_state"], "interrupted")

    def test_missing_image_never_blocks_ocr_output(self):
        self.image.unlink()
        model = Mock()
        output, report = bc.convert(self.book, [1], model_call=model)
        self.assertIn(self.text, output.read_text())
        model.assert_not_called()
        self.assertIn("page_image_missing", report["pages"][0]["issues"])

    def test_bounded_api_refusal_has_no_retry_or_provider_fallback(self):
        config = {"model": "fixture", "api_base": "https://example.invalid/v1", "api_key": "fixture",
                  "temperature": 0, "bounded_attempt": True}
        error = urllib.error.HTTPError("https://example.invalid", 400, "fixture", {}, io.BytesIO(b"content moderation"))
        with patch.object(worker, "_post_with_deadline", side_effect=error) as post, \
             patch.object(worker, "get_provider_config") as fallback, patch.object(worker.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                worker.call_api(config, "fixture prompt", [])
            self.assertEqual(post.call_count, 1)
            fallback.assert_not_called()
            sleep.assert_not_called()

    def test_bounded_api_timeout_has_no_retry(self):
        config = {"model": "fixture", "api_base": "https://example.invalid/v1", "api_key": "fixture",
                  "temperature": 0, "bounded_attempt": True}
        with patch.object(worker, "_post_with_deadline", side_effect=TimeoutError()) as post, \
             patch.object(worker, "get_provider_config") as fallback, patch.object(worker.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                worker.call_api(config, "fixture prompt", [])
            self.assertEqual(post.call_count, 1)
            fallback.assert_not_called()
            sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
