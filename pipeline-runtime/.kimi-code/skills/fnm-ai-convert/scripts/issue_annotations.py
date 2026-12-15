"""Portable loader forwarding to runtime/issue_annotations.py without absolute paths."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


def _locate_target() -> Path:
    here = Path(__file__).resolve()
    candidates: list[Path] = []
    env_dir = os.environ.get("DSH_PAPER_READER_RUNTIME", "").strip()
    if env_dir:
        candidates.append(Path(env_dir) / "issue_annotations.py")
    for idx in (4, 5):
        if len(here.parents) > idx:
            candidates.append(here.parents[idx] / "runtime" / "issue_annotations.py")
    for entry in sys.path:
        if entry:
            candidates.append(Path(entry) / "issue_annotations.py")
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved != here and resolved.is_file():
            return resolved
    raise ImportError(
        "Cannot locate runtime/issue_annotations.py. Set DSH_PAPER_READER_RUNTIME or add the plugin runtime/ directory to PYTHONPATH."
    )


_target = _locate_target()
_spec = importlib.util.spec_from_file_location("_dsh_runtime_issue_annotations", _target)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Unable to load {_target}")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
sys.modules[__name__] = _mod
