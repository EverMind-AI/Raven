"""Tests for PinchBench judge JSON response parsing."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

GRADING_MODULES = [
    pytest.param(
        REPO_ROOT / "benchmarks/pinchbench/direct/grading.py",
        id="direct",
    ),
    pytest.param(
        REPO_ROOT / "benchmarks/pinchbench/bot_runner/grading.py",
        id="bot_runner",
    ),
]


def _load_module(path: Path) -> ModuleType:
    mod_name = f"pinchbench_{path.parent.name}_grading"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    parent = str(path.parent)
    sys.path.insert(0, parent)
    try:
        spec = importlib.util.spec_from_file_location(mod_name, path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    finally:
        if sys.path and sys.path[0] == parent:
            sys.path.pop(0)


@pytest.mark.parametrize("module_path", GRADING_MODULES)
def test_parse_judge_response_handles_braces_in_string_values(module_path: Path) -> None:
    mod = _load_module(module_path)
    raw = (
        '{"scores": {"format": 1.0, "accuracy": 0.8}, "total": 0.9, '
        '"notes": "Output included } and { inside code snippet"}'
    )
    parsed = mod._parse_judge_response_text(raw)
    assert parsed["scores"] == {"format": 1.0, "accuracy": 0.8}
    assert parsed["total"] == 0.9
    assert "}" in parsed["notes"] and "{" in parsed["notes"]


@pytest.mark.parametrize("module_path", GRADING_MODULES)
def test_parse_judge_response_handles_stray_closing_brace_in_prose(module_path: Path) -> None:
    mod = _load_module(module_path)
    raw = (
        "The model emitted a stray } before finishing.\n"
        '{"scores": {"c1": 0.75}, "total": 0.75, "notes": "Recovered cleanly"}'
    )
    parsed = mod._parse_judge_response_text(raw)
    assert parsed == {"scores": {"c1": 0.75}, "total": 0.75, "notes": "Recovered cleanly"}


@pytest.mark.parametrize("module_path", GRADING_MODULES)
def test_parse_judge_response_handles_stray_opening_brace_in_prose(module_path: Path) -> None:
    mod = _load_module(module_path)
    raw = 'Unclosed { in commentary:\n{"scores": {"c1": 0.5}, "total": 0.5, "notes": "Half credit"}'
    parsed = mod._parse_judge_response_text(raw)
    assert parsed == {"scores": {"c1": 0.5}, "total": 0.5, "notes": "Half credit"}


@pytest.mark.parametrize("module_path", GRADING_MODULES)
def test_parse_judge_response_prefers_last_object_with_scores(module_path: Path) -> None:
    mod = _load_module(module_path)
    raw = (
        '{"scores": {"c1": 0.2}, "total": 0.2, "notes": "draft"} '
        '{"scores": {"c1": 0.9}, "total": 0.9, "notes": "final"} '
        '{"meta": "ignored"}'
    )
    parsed = mod._parse_judge_response_text(raw)
    assert parsed == {"scores": {"c1": 0.9}, "total": 0.9, "notes": "final"}


@pytest.mark.parametrize("module_path", GRADING_MODULES)
def test_parse_judge_response_falls_back_to_last_dict_without_scores(module_path: Path) -> None:
    mod = _load_module(module_path)
    raw = '{"first": 1} {"total": 0.6, "notes": "no scores key"}'
    parsed = mod._parse_judge_response_text(raw)
    assert parsed == {"total": 0.6, "notes": "no scores key"}
