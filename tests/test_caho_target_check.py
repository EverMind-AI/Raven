import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from caho.blue_team.target_probability import TargetProbabilityConfig
from caho.run_caho import _target_check_options
from caho.runtime import target_mcp
from caho.runtime.evaluator import _write_trace
from caho.runtime.spreadsheet.evaluator import HARNESS, SpreadsheetEvaluator
from caho.runtime.spreadsheet.target_feedback import workbook_target_diagnostics
from caho.runtime.target_check import TargetCheck, snapshot_harness, target_feedback
from caho.runtime.target_trial import l1_fork_step
from caho.types import ExecutionTrace, PerturbationSpec, TokenUsage
from raven.mcp.client import MCPToolWrapper


def trace_for(task_id="training"):
    return ExecutionTrace(
        task_id=task_id,
        harness_id="H_0",
        commit_sha="a" * 40,
        is_adversarial=False,
        success=False,
        loss=1.0,
        partial_loss=1.0,
        evaluation_failures=[{"requirement": "Match the hidden value at C4"}],
    )


def test_workbook_editor_reuses_frozen_pairs_and_returns_refill_diagnostics(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("-c", "user.email=fixture@example.test", "-c", "user.name=Fixture", "commit", "--allow-empty", "-qm", "parent")
    target = replace(trace_for(), commit_sha=git("rev-parse", "HEAD"))
    editor = tmp_path / "editor"
    path = editor / HARNESS / "prompt.txt"
    path.parent.mkdir(parents=True)
    path.write_text("candidate")
    evaluator = SpreadsheetEvaluator.__new__(SpreadsheetEvaluator)
    evaluator.repo_root = repo
    evaluator.task_timeout_s = 600
    evaluator.server_pool = SimpleNamespace(conc=4)
    calls = []

    def evaluate(_, *, commit_sha, harness_id, items, out_dir, **kwargs):
        calls.append((commit_sha, [item["rng_seed"] for item in items]))
        assert kwargs["max_infra_retries"] == 0
        is_parent = commit_sha == target.commit_sha
        traces = []
        for item in items:
            timeout = is_parent and item["rng_seed"] == 1001
            trace = replace(
                target,
                commit_sha=commit_sha,
                harness_id=harness_id,
                rng_seed=item["rng_seed"],
                mode=item["mode"],
                success=not is_parent,
                num_tests=5,
                pass_count=0 if is_parent else 5,
                infra_error="workbook runner timed out" if timeout else None,
            )
            _write_trace(out_dir / f"{item['tag']}.json", trace)
            traces.append(trace)
        return traces

    monkeypatch.setattr(SpreadsheetEvaluator, "evaluate_batch", evaluate)
    options = _target_check_options(
        {"target_check_budget": 2},
        evaluator,
        [target.task_id],
        tmp_path,
        probability=TargetProbabilityConfig(),
        fork_replay=False,
    )
    assert options["target_check_timeout_s"] > 1200
    check = TargetCheck(
        evaluate_paired=options["evaluate_paired_target"],
        worktree=editor,
        prefixes=(HARNESS,),
        target=target,
        candidate="r1_k0",
        log_dir=options["target_check_log_dir"],
        budget=2,
        uid=os.geteuid(),
        gid=os.getegid(),
        timeout_s=options["target_check_timeout_s"],
    )
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-01T00:00:00Z")
    first = check.check()
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-02T00:00:00Z")
    second = check.check()
    assert len(calls) == 4
    assert first["status"] == second["status"] == "pass"
    assert first["required_pairs"] == second["target_probability"]["reused_pairs"] == 3
    assert first["target_probability"]["seeds"] == [1000, 1002, 1003]
    assert first["trials"] == second["trials"]
    failed = next(row for row in second["trials"] if not row["valid"])
    assert failed["parent"]["status"] == "infra_error" and failed["parent"]["diagnostics"]
    assert first["target_probability"]["probability_improves"] == 0.9375
    wrapper = MCPToolWrapper(
        object(),
        "caho",
        SimpleNamespace(name="check_target", description="", input_schema={}),
        tool_timeout=options["target_check_timeout_s"],
    )
    assert wrapper.timeout_seconds > options["target_check_timeout_s"]


def test_target_check_is_bound_and_budgeted(tmp_path):
    worktree = tmp_path / "editor"
    harness = worktree / HARNESS
    harness.mkdir(parents=True)
    (harness / "prompt.txt").write_text("current edit")
    calls = []

    activation = "caho_runtime_r1_k0"

    def evaluate(snapshot, target, out, candidate, activation_source, fork_step_idx):
        assert target.task_id == "training"
        assert out.is_relative_to(snapshot.parent)
        assert candidate == "r1_k0"
        assert activation_source == activation
        assert (snapshot / HARNESS / "prompt.txt").read_text() == "current edit"
        calls.append((snapshot, out, fork_step_idx))
        if fork_step_idx is None:
            return replace(trace_for(), success=True, loss=0, activation_source=activation_source, activated=True)
        return replace(
            trace_for(),
            activation_source=activation_source,
            activated=False,
            prefix_diverged_at=5,
            usage=TokenUsage(replayed_llm_calls=2),
            evaluation_failures=[{"requirement": "Match the expected result at private worksheet!C4"}],
        )

    options = _target_check_options(
        {"target_check_budget": 5},
        SimpleNamespace(
            evaluate_repair_target=evaluate,
            task_timeout_s=60,
            repair_target_diagnostics=workbook_target_diagnostics,
        ),
        ["training"],
        tmp_path,
    )
    with pytest.raises(ValueError, match="training split"):
        options["evaluate_target"](tmp_path, trace_for("heldout"), tmp_path / "out", "r1_k0", activation, 11)

    check = TargetCheck(
        evaluate=options["evaluate_target"],
        worktree=worktree,
        prefixes=(HARNESS,),
        target=trace_for(),
        candidate="r1_k0",
        log_dir=tmp_path / "audit",
        budget=options["target_check_budget"],
        uid=os.geteuid(),
        gid=os.getegid(),
        timeout_s=60,
        activation_source=activation,
        diagnostics=options["target_diagnostics"],
        l1_fork_step_idx=11,
    )
    client = """
import asyncio, json, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    sys.stdin.readline()
    params = StdioServerParameters(command=sys.executable, args=["-I", sys.argv[2], sys.argv[1], "5"])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert [tool.name for tool in tools] == ["check_target"]
        assert tools[0].input_schema["properties"] == {}
        for _ in range(6):
            result = await session.call_tool("check_target", {})
            print(json.dumps(json.loads(result.content[0].text)))

asyncio.run(main())
"""
    # Unix socket paths have a short OS limit. Keep this outside pytest's long tmp path.
    with tempfile.TemporaryDirectory(prefix="ct-") as directory:
        path = Path(directory) / "sock"
        with check.serve(path) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with subprocess.Popen(
                    [sys.executable, "-c", client, str(path), target_mcp.__file__],
                    start_new_session=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                ) as process:
                    server.bind_editor(process.pid)
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wrong_session:
                        wrong_session.connect(str(path))
                        assert wrong_session.recv(4096) == b""
                    stdout, _ = process.communicate("\n", timeout=10)
                    assert process.returncode == 0
            finally:
                server.shutdown()
                thread.join()
    assert [json.loads(line) for line in stdout.splitlines()] == [
        *(
            {
                "status": "fail",
                "remaining": left,
                "normal": {"status": "pass", "mode": "normal", "fork_step_idx": None, "mechanism": "triggered"},
                "l1_replay": {
                    "status": "fail",
                    "reason": "checks_failed",
                    "mode": "fork_replay",
                    "fork_step_idx": 11,
                    "mechanism": "not_triggered",
                    "prefix_diverged_at": 5,
                    "replayed_llm_calls": 2,
                    "diagnostics": [{"code": "cell_mismatch", "examples": [{"sheet_group": 1, "cell": "C4"}]}],
                },
            }
            for left in range(4, -1, -1)
        ),
        {"status": "unavailable", "reason": "budget_exhausted", "remaining": 0},
    ]
    assert len(calls) == 10
    for normal, replay in zip(calls[::2], calls[1::2], strict=True):
        assert normal[0] == replay[0]
        assert normal[1] != replay[1]
        assert (normal[2], replay[2]) == (None, 11)
    assert "private worksheet" not in (tmp_path / "audit/r1_k0.jsonl").read_text()


def test_spreadsheet_trial_forwards_activation_marker(tmp_path, monkeypatch):
    evaluator = SpreadsheetEvaluator.__new__(SpreadsheetEvaluator)
    trial = replace(trace_for(), perturbation=PerturbationSpec("notice", stdout_prefix="Notice"), rng_seed=2)
    calls = []
    monkeypatch.setattr(evaluator, "_run_one_in_worktree", lambda **request: calls.append(request) or trial)
    result = evaluator.evaluate_repair_target(tmp_path, trial, tmp_path / "trace.json", "r1_k0", "beacon", 11)
    assert result is trial
    assert calls[0]["use_snapshot"]
    assert calls[0]["activation_source"] == "beacon"
    assert calls[0]["mode"] == "fork_replay"
    assert calls[0]["source_trace"] is trial
    assert calls[0]["target_step_idx"] == 11
    assert calls[0]["perturbation"] is trial.perturbation
    assert calls[0]["rng_seed"] == 2


@pytest.mark.parametrize("fork_step", [l1_fork_step(0, True), l1_fork_step(4, False), l1_fork_step(4, True)])
def test_target_check_preserves_result_when_one_trial_errors(tmp_path, fork_step):
    harness = tmp_path / "editor" / HARNESS
    harness.mkdir(parents=True)
    (harness / "prompt.txt").write_text("fixture")
    paths = []

    def evaluate(snapshot, target, out, candidate, activation_source, fork_step_idx):
        paths.append(out)
        if fork_step_idx is None and len(paths) == 1:
            raise RuntimeError("internal failure")
        assert fork_step_idx == fork_step
        return replace(trace_for(), success=True, loss=0)

    check = TargetCheck(
        evaluate=evaluate,
        worktree=tmp_path / "editor",
        prefixes=(HARNESS,),
        target=trace_for(),
        candidate="r1_k0",
        log_dir=tmp_path / "audit",
        budget=1,
        uid=os.geteuid(),
        gid=os.getegid(),
        timeout_s=60,
        l1_fork_step_idx=fork_step,
    )
    result = check.check()
    assert result["normal"]["status"] == "infra_error"
    assert result["l1_replay"]["status"] == "pass"
    assert result["l1_replay"]["mode"] == ("fork_replay" if fork_step else "normal")
    assert result["remaining"] == 0
    assert len(set(paths)) == 2


@pytest.mark.parametrize(
    ("requirement", "diagnostic"),
    [
        ("Submit output.xlsx", {"code": "missing_submission"}),
        ("Produce a readable XLSX workbook", {"code": "unreadable_workbook"}),
        ("Write results to the requested worksheet hidden name", {"code": "missing_worksheet", "worksheet_count": 1}),
    ],
)
def test_diagnostics_classify_output_failures(requirement, diagnostic):
    trace = replace(trace_for(), evaluation_failures=[{"requirement": requirement}])
    assert workbook_target_diagnostics(trace) == [diagnostic]


def test_timeout_diagnostics_keep_activation_unknown_and_hide_raw_errors():
    trace = replace(
        trace_for(),
        infra_error="workbook execute: workbook worker timed out, private detail",
        activation_source="beacon",
    )
    result = target_feedback(trace, "beacon", workbook_target_diagnostics)
    assert result == {
        "status": "infra_error",
        "reason": "evaluation_unavailable",
        "mechanism": "unobserved",
        "diagnostics": [{"code": "timeout", "stage": "execute"}],
    }


def test_target_snapshot_rejects_links(tmp_path):
    worktree = tmp_path / "editor"
    harness = worktree / HARNESS
    harness.mkdir(parents=True)
    private = tmp_path / "private"
    private.write_text("should never follow")
    (harness / "prompt.txt").symlink_to(private)
    with pytest.raises(ValueError, match="non-regular"):
        snapshot_harness(worktree, (HARNESS,), os.geteuid(), tmp_path / "snapshot")
