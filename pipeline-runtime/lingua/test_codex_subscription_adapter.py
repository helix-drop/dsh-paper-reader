#!/usr/bin/env python3

import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("codex_subscription_adapter.py")
SPEC = importlib.util.spec_from_file_location("codex_subscription_adapter", MODULE_PATH)
assert SPEC and SPEC.loader
adapter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = adapter
SPEC.loader.exec_module(adapter)


class AdapterUnitTests(unittest.TestCase):
    def test_alias_selects_luna_max(self):
        self.assertEqual(
            adapter.resolve_model_and_effort({"model": "gpt-5.6-luna-max"}),
            ("gpt-5.6-luna", "max"),
        )

    def test_explicit_effort_overrides_alias(self):
        self.assertEqual(
            adapter.resolve_model_and_effort(
                {"model": "gpt-5.6-luna-max", "reasoning_effort": "high"}
            ),
            ("gpt-5.6-luna", "high"),
        )

    def test_high_alias_selects_luna_high(self):
        self.assertEqual(
            adapter.resolve_model_and_effort({"model": "gpt-5.6-luna-high"}),
            ("gpt-5.6-luna", "high"),
        )

    def test_system_message_becomes_developer_instruction(self):
        instructions, prompt = adapter.convert_messages(
            [
                {"role": "system", "content": "Translate into Chinese."},
                {"role": "user", "content": "Bonjour"},
            ]
        )
        self.assertEqual(instructions, "Translate into Chinese.")
        self.assertIn("Bonjour", prompt)
        self.assertNotIn("Translate into Chinese.", prompt)

    def test_generation_emits_heartbeat_while_waiting(self):
        session = adapter.CompletionSession(thread_id="thread-test")
        events = adapter.completion_events(
            session,
            timeout=0.2,
            heartbeat_interval=0.01,
        )
        self.assertEqual(next(events), ("heartbeat", None))
        session.events.put(
            {
                "method": "turn/completed",
                "params": {"turn": {"status": "completed"}},
            }
        )
        self.assertEqual(next(events), ("done", None))


if __name__ == "__main__":
    unittest.main()
