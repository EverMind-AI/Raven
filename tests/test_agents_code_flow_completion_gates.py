"""Exercise deliverable review and empty-diff checks in the code-flow plugin."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
from raven.contracts.loop_hooks import AgentHookContext

REPO = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO / "agents" / "raven-code" / "plugins" / "code-flow"
sys.path.insert(0, str(PLUGIN_DIR))

from code_flow import completion_gates as cg  # noqa: E402
from code_flow.flow import CodeFlowHook  # noqa: E402
from code_flow.sessions import SessionLedger  # noqa: E402
from code_flow.tools.todo import TodoStore  # noqa: E402


@pytest.fixture(autouse=True)
def _default_review_budget(monkeypatch):
    monkeypatch.delenv(cg.GATE_MAX_ROUNDS_ENV, raising=False)


def _tool_step(ctx, name, **change):
    ctx.response = LLMResponse(content="", tool_calls=[ToolCallRequest(id="tool", name=name, arguments={})])
    ctx.messages = [
        {"role": "assistant", "tool_calls": [{"id": "tool"}]},
        {"role": "tool", "tool_call_id": "tool", **change},
    ]


@pytest.mark.asyncio
async def test_checklist_completion_cannot_discharge_a_file_change():
    todos = TodoStore()
    hook = CodeFlowHook(ledger=SessionLedger(), todos=todos, verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=1)
    await hook.before_user_inbound(ctx)

    _tool_step(ctx, "edit_file", _diff="a file edit")
    assert not (await hook.after_iteration(ctx)).rollback
    todos.replace([{"content": "Check the delivered report", "status": "completed"}])
    _tool_step(ctx, "todo")
    assert not (await hook.after_iteration(ctx)).rollback
    ctx.response = LLMResponse(content="The report is ready.")
    outcome = await hook.after_iteration(ctx)
    assert outcome.rollback
    assert "counterexample" in outcome.rollback_inject[0]["content"]
    assert not (await hook.after_iteration(ctx)).rollback


@pytest.mark.asyncio
@pytest.mark.parametrize(("budget", "reviews"), [(0, 0), (1, 1), (2, 2), (5, 2)])
async def test_review_reopens_only_for_new_changes_within_budget(monkeypatch, budget, reviews):
    monkeypatch.setenv(cg.GATE_MAX_ROUNDS_ENV, str(budget))
    hook = CodeFlowHook(ledger=SessionLedger(), verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=1)
    await hook.before_user_inbound(ctx)
    for i in range(3):
        _tool_step(ctx, "exec", _file_written=[{"path": "report.csv"}])
        assert not (await hook.after_iteration(ctx)).rollback
        _tool_step(ctx, "read_file", content="The report is present.")
        assert not (await hook.after_iteration(ctx)).rollback
        ctx.response = LLMResponse(content="The report is ready.")
        outcome = await hook.after_iteration(ctx)
        assert outcome.rollback is (i < reviews)
        if i == 1 and reviews == 2:
            assert "changed after review" in outcome.rollback_inject[0]["content"]
        assert not (await hook.after_iteration(ctx)).rollback


@pytest.mark.asyncio
async def test_review_of_a_correction_yields_to_the_deadline(monkeypatch):
    from raven.agent import turn_clock

    hook = CodeFlowHook(ledger=SessionLedger(), verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=1)
    await hook.before_user_inbound(ctx)
    for remaining, expected in [(60, True), (59, False)]:
        monkeypatch.setattr(turn_clock, "remaining", lambda left=remaining: left)
        _tool_step(ctx, "edit_file", _diff="correct output")
        assert not (await hook.after_iteration(ctx)).rollback
        ctx.response = LLMResponse(content="Done.")
        assert (await hook.after_iteration(ctx)).rollback is expected


@pytest.mark.asyncio
async def test_completed_checklist_without_edits_does_not_start_a_review():
    todos = TodoStore()
    hook = CodeFlowHook(ledger=SessionLedger(), todos=todos, verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=1)
    await hook.before_user_inbound(ctx)
    todos.replace([{"content": "Inspect the report", "status": "completed"}])
    _tool_step(ctx, "todo")
    assert not (await hook.after_iteration(ctx)).rollback
    ctx.response = LLMResponse(content="The report is present.")
    assert not (await hook.after_iteration(ctx)).rollback


@pytest.mark.asyncio
async def test_a_removed_file_alone_makes_the_deliverable_review_due():
    """A deletion with no diff or write is the third change signal, and counts.

    ``tool_result_changed_files`` has to read ``_file_removed`` on its own, or a
    batch that only deleted stale output finishes without the review the other
    two signals earn.
    """
    todos = TodoStore()
    hook = CodeFlowHook(ledger=SessionLedger(), todos=todos, verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=1)
    await hook.before_user_inbound(ctx)

    _tool_step(ctx, "exec", _file_removed=[{"path": "stale.csv", "del": 2}])
    assert not (await hook.after_iteration(ctx)).rollback
    ctx.response = LLMResponse(content="The stale report is gone.")
    assert (await hook.after_iteration(ctx)).rollback
    assert not (await hook.after_iteration(ctx)).rollback


@pytest.mark.asyncio
@pytest.mark.parametrize(("remaining", "cap", "expected"), [(None, None, True), (59, None, False), (65, 2, False)])
async def test_open_checklist_gets_one_review_when_budget_allows(monkeypatch, remaining, cap, expected):
    from raven.agent import turn_clock

    monkeypatch.setattr(turn_clock, "remaining", lambda: remaining)
    todos = TodoStore()
    hook = CodeFlowHook(ledger=SessionLedger(), todos=todos, verify_deliverables=True)
    ctx = AgentHookContext(session_key="cli:deliverable", iteration=2, max_iterations=cap)
    await hook.before_user_inbound(ctx)
    todos.replace([{"content": "Run the command against two inputs", "status": "pending"}])
    _tool_step(ctx, "todo")
    assert not (await hook.after_iteration(ctx)).rollback
    ctx.response = LLMResponse(content="Done.")
    assert (await hook.after_iteration(ctx)).rollback is expected
    assert not (await hook.after_iteration(ctx)).rollback


@pytest.mark.asyncio
async def test_read_only_answer_ignores_a_checklist_inherited_from_an_earlier_turn(tmp_path):
    session = "cli:deliverable"
    todos = TodoStore(tmp_path)
    todos.bind(session, None)
    todos.replace([{"content": "Verify a previous deliverable", "status": "pending", "priority": "medium"}])
    hook = CodeFlowHook(ledger=SessionLedger(), todos=todos, verify_deliverables=True)
    ctx = AgentHookContext(session_key=session, iteration=1)
    await hook.before_user_inbound(ctx)
    _tool_step(ctx, "read_file", content="A string that looks like an edit result")
    assert not (await hook.after_iteration(ctx)).rollback
    ctx.response = LLMResponse(content="Here is the explanation.")
    assert not (await hook.after_iteration(ctx)).rollback


# ---------------------------------------------------------------- empty-diff gate


def _nudge(**overrides):
    kwargs = dict(
        enabled=True,
        code_edits_observed=False,
        workspace_dirty=None,
        already_nudged=False,
        iteration=3,
        max_iterations=200,
    )
    kwargs.update(overrides)
    return cg.empty_diff_nudge(**kwargs)


def test_empty_diff_disabled_is_silent():
    assert _nudge(enabled=False) is None


def test_empty_diff_fires_once_when_finishing_with_no_edits():
    text = _nudge()
    assert text is not None
    # Strong form: must demand the discriminating evidence -- a symptom
    # reproduction that fails on the current, unmodified code.
    assert "unmodified" in text.lower()
    assert "reproduc" in text.lower()


def test_empty_diff_respects_one_shot():
    assert _nudge(already_nudged=True) is None


def test_empty_diff_silent_when_code_was_edited():
    assert _nudge(code_edits_observed=True) is None


def test_empty_diff_never_fires_on_last_iteration():
    assert _nudge(iteration=200, max_iterations=200) is None


# ------------------------------------------------- workspace state beats turn state

# Regression (2026-08-13): ``code_edits_observed`` is turn-local, but a harness may
# run a second turn to collect a completion token. The edits then live in turn one,
# the second turn edits nothing, and the gate asserted "no repository modification"
# over a workspace holding a 8 KB diff. Measured 12/12 false positives on WorkBuddy
# code; the model rebutted the claim in-trajectory. The workspace's own git is the
# authority whenever it can answer.


def test_empty_diff_silent_when_the_workspace_already_holds_changes():
    assert _nudge(workspace_dirty=True, code_edits_observed=False) is None


def test_empty_diff_fires_when_the_workspace_is_verifiably_clean():
    assert _nudge(workspace_dirty=False, code_edits_observed=False) is not None


def test_empty_diff_needs_both_signals_to_agree_before_firing():
    assert _nudge(workspace_dirty=True, code_edits_observed=False) is None
    assert _nudge(workspace_dirty=False, code_edits_observed=True) is None
    assert _nudge(workspace_dirty=True, code_edits_observed=True) is None
    assert _nudge(workspace_dirty=False, code_edits_observed=False) is not None


def test_empty_diff_falls_back_to_turn_edits_when_git_cannot_answer():
    assert _nudge(workspace_dirty=None, code_edits_observed=True) is None
    assert _nudge(workspace_dirty=None, code_edits_observed=False) is not None


# ------------------------------------------------------------- the git probe itself


@pytest.mark.asyncio
async def test_probe_reports_none_outside_a_git_repository(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    assert await cg.workspace_has_changes(tmp_path) is None


@pytest.mark.asyncio
async def test_probe_reports_false_for_a_clean_checkout(tmp_path):
    _init_repo(tmp_path)
    assert await cg.workspace_has_changes(tmp_path) is False


@pytest.mark.asyncio
async def test_probe_reports_true_for_a_modified_tracked_file(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / "app.py").write_text("x = 2\n", encoding="utf-8")
    assert await cg.workspace_has_changes(tmp_path) is True


@pytest.mark.asyncio
async def test_probe_reports_true_for_a_new_untracked_file(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / "new_module.py").write_text("y = 1\n", encoding="utf-8")
    assert await cg.workspace_has_changes(tmp_path) is True


@pytest.mark.asyncio
async def test_probe_ignores_documentation_and_scratch_paths(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / "NOTES.md").write_text("thinking out loud\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "plan.rst").write_text("plan\n", encoding="utf-8")
    assert await cg.workspace_has_changes(tmp_path) is False


def _init_repo(path: Path) -> None:
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    for args in (
        ("init", "-q"),
        ("add", "-A"),
        ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"),
    ):
        subprocess.run(("git", *args), cwd=path, check=True, env=env, capture_output=True)
