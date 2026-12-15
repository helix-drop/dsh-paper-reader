#!/usr/bin/env python3

import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("opencode_subscription_adapter.py")
SPEC = importlib.util.spec_from_file_location("opencode_subscription_adapter", MODULE_PATH)
assert SPEC and SPEC.loader
adapter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = adapter
SPEC.loader.exec_module(adapter)


class OpenCodeAdapterTests(unittest.TestCase):
    def test_high_alias(self):
        self.assertEqual(
            adapter.resolve_model({"model": "gpt-5.6-luna-high"}),
            ("gpt-5.6-luna-high", "openai/gpt-5.6-luna", "high"),
        )

    def test_xhigh_alias(self):
        self.assertEqual(
            adapter.resolve_model({"model": "gpt-5.6-luna-xhigh"}),
            ("gpt-5.6-luna-xhigh", "openai/gpt-5.6-luna", "xhigh"),
        )

    def test_usage_includes_reasoning_in_completion(self):
        usage = adapter.usage_from_tokens(
            {"total": 1001, "input": 440, "output": 202, "reasoning": 359, "cache": {"read": 0}}
        )
        self.assertEqual(usage["prompt_tokens"], 440)
        self.assertEqual(usage["completion_tokens"], 561)
        self.assertEqual(usage["total_tokens"], 1001)
        self.assertEqual(usage["completion_tokens_details"]["reasoning_tokens"], 359)

    def test_messages_preserve_system_and_user_text(self):
        prompt = adapter.convert_messages(
            [{"role": "system", "content": "Translate."}, {"role": "user", "content": "Hello"}]
        )
        self.assertIn("Translate.", prompt)
        self.assertIn("Hello", prompt)

    def test_jsonline_targets_are_explicit_and_keep_markdown(self):
        prompt=adapter.convert_messages([{"role":"system","content":"Translate into Chinese."},{"role":"user","content":'Control character examples: Markdown\nInput:\n```jsonline\n{"id":0,"text":"# Title"}\n{"id":1,"text":"A paragraph\\nwraps.[^1]"}\n```'}])
        self.assertIn("Do not translate prompt labels",prompt)
        self.assertIn("authoritative translation targets",prompt)
        self.assertIn('"text": "# Title"',prompt)
        self.assertIn("heading prefixes and footnote markers",prompt)

    def test_malformed_jsonline_does_not_override_generic_prompt(self):
        prompt=adapter.convert_messages([{"role":"user","content":"```jsonline\nnot json\n```"}])
        self.assertNotIn("authoritative translation targets",prompt)


if __name__ == "__main__":
    unittest.main()
