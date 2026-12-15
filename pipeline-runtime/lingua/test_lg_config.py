#!/usr/bin/env python3

import importlib.util
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("lg-config")
SPEC = importlib.util.spec_from_loader(
    "lg_config", SourceFileLoader("lg_config", str(MODULE_PATH))
)
assert SPEC and SPEC.loader
lg_config = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lg_config)


class ConfigCompatibilityTests(unittest.TestCase):
    def test_new_schema_selects_model_for_every_role(self):
        cfg = {
            "model_selection": {
                "translation": "old",
                "analysis": "old",
                "agent": "old",
            },
            "activate_model_id": "legacy",
        }
        lg_config.activate_model(cfg, "new")
        self.assertEqual(
            cfg["model_selection"],
            {"translation": "new", "analysis": "new", "agent": "new"},
        )
        self.assertNotIn("activate_model_id", cfg)

    def test_old_schema_keeps_legacy_field(self):
        cfg = {"activate_model_id": "old"}
        lg_config.activate_model(cfg, "new")
        self.assertEqual(cfg["activate_model_id"], "new")


if __name__ == "__main__":
    unittest.main()
