"""PinchBench keeps a run the LLM judge could not grade apart from a run that scored 0."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import litellm
import pytest

PINCHBENCH = Path(__file__).resolve().parent.parent / "benchmarks" / "pinchbench"
SHARED_NAMES = ("benchmark", "grading", "task_loader", "raven_executor", "bot_executor")
GOOD_REPLY = '{"scores": {"accuracy": 0.8}, "total": 0.8, "notes": "ok"}'
ZERO_REPLY = '{"scores": {"accuracy": 0.0}, "total": 0.0, "notes": "wrong"}'


@pytest.fixture(params=["direct", "bot_runner"])
def bench(request, monkeypatch):
    """Load one copy of the benchmark; both copies use the same module names."""
    saved = {name: sys.modules.pop(name) for name in SHARED_NAMES if name in sys.modules}
    monkeypatch.setattr(sys, "path", [str(PINCHBENCH / request.param), *sys.path])
    monkeypatch.setattr(logging, "FileHandler", lambda *args, **kwargs: logging.NullHandler())
    yield importlib.import_module("benchmark")
    for name in SHARED_NAMES:
        sys.modules.pop(name, None)
    sys.modules.update(saved)


def _task(bench, task_id: str, grading_type: str):
    return bench.Task(
        task_id=task_id,
        name=task_id,
        category="test",
        grading_type=grading_type,
        timeout_seconds=1,
        workspace_files=[],
        prompt="p",
        expected_behavior="e",
        grading_criteria=["accuracy"],
        automated_checks="```python\ndef grade(transcript, workspace):\n    return {'file': 1.0}\n```",
    )


def _run(bench, monkeypatch, tmp_path, tasks, replies, runs=1):
    """Run the whole benchmark with a fake agent and a fake judge; return the saved results."""
    answers = iter(replies)

    async def execute(*, task, **kwargs):
        return {"task_id": task.task_id, "status": "success", "transcript": [], "workspace": "", "timed_out": False}

    def judge(**kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

    monkeypatch.setattr(bench, "BENCHMARK_ROOT", tmp_path)
    monkeypatch.setattr(bench, "load_all_tasks", lambda _: tasks)
    monkeypatch.setattr(bench, "execute_task", execute)
    monkeypatch.setattr(litellm, "completion", judge)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    args = argparse.Namespace(
        model="m",
        api_key="test",
        api_base="",
        provider="custom",
        suite="all",
        timeout_multiplier=1.0,
        runs=runs,
        verbose=False,
        output_dir=str(tmp_path / "out"),
        judge_model="j",
        routing_profile=None,
    )
    asyncio.run(bench.run_benchmark(args))
    (saved,) = (tmp_path / "out").glob("*.json")
    return json.loads(saved.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("rate limited"),
        "",
        "I cannot grade this.",
        '{"scores": {}, "notes": "unsure"}',
        '{"scores": {"accuracy": 0.8}, "total": "high"}',
        '{"scores": {"accuracy": {"score": null}}}',
    ],
)
def test_run_without_a_judge_score_is_reported(bench, monkeypatch, tmp_path, caplog, reply):
    tasks = [_task(bench, "a", "llm_judge"), _task(bench, "b", "llm_judge")]
    with caplog.at_level(logging.INFO):
        out = _run(bench, monkeypatch, tmp_path, tasks, [GOOD_REPLY, reply])

    assert out["overall_score"] == 0.4
    assert out["graded_score"] == 0.8
    assert out["ungraded_runs"] == 1
    good, bad = (t["grading"]["runs"][0] for t in out["tasks"])
    assert (good["graded"], good["notes"]) == (True, "ok")
    assert (bad["graded"], bad["score"]) == (False, 0.0)
    assert bad["notes"].startswith(("Judge error", "Judge gave no score"))
    assert "UNGRADED b" in caplog.text
    assert "Runs without a judge score: 1, counted as 0" in caplog.text
    assert "Mean score without them: 0.80 (80.0%)" in caplog.text


def test_zero_from_the_judge_is_a_grade(bench, monkeypatch, tmp_path, caplog):
    tasks = [_task(bench, "a", "llm_judge"), _task(bench, "b", "llm_judge")]
    with caplog.at_level(logging.INFO):
        out = _run(bench, monkeypatch, tmp_path, tasks, [GOOD_REPLY, ZERO_REPLY])

    assert (out["overall_score"], out["graded_score"], out["ungraded_runs"]) == (0.4, 0.4, 0)
    assert "FAIL b" in caplog.text
    assert "without a judge score" not in caplog.text


def test_hybrid_run_needs_its_judge_half(bench, monkeypatch, tmp_path):
    tasks = [_task(bench, "a", "automated"), _task(bench, "b", "hybrid"), _task(bench, "c", "hybrid")]
    out = _run(bench, monkeypatch, tmp_path, tasks, [RuntimeError("down"), GOOD_REPLY])

    assert [t["grading"]["runs"][0]["graded"] for t in out["tasks"]] == [True, False, True]
    assert out["overall_score"] == 0.8  # (1.0 + 0.5 + 0.9) / 3
    assert out["graded_score"] == 0.95  # (1.0 + 0.9) / 2


def test_each_task_counts_once_when_only_some_runs_are_graded(bench, monkeypatch, tmp_path):
    tasks = [_task(bench, "a", "llm_judge"), _task(bench, "b", "automated")]
    out = _run(bench, monkeypatch, tmp_path, tasks, [GOOD_REPLY, "no"], runs=2)

    assert out["graded_score"] == 0.9  # (0.8 + 1.0) / 2, not (0.8 + 1.0 + 1.0) / 3
    assert out["overall_score"] == 0.7  # (0.4 + 1.0) / 2


def test_no_graded_score_when_the_judge_never_answers(bench, monkeypatch, tmp_path, caplog):
    out = _run(bench, monkeypatch, tmp_path, [_task(bench, "a", "llm_judge")], [RuntimeError("down")])

    assert (out["overall_score"], out["graded_score"], out["ungraded_runs"]) == (0.0, None, 1)
    assert "Mean score without them" not in caplog.text
