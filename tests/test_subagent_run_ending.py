"""How a delegated run ended: the Run Ending classifier and the record it returns."""

from __future__ import annotations

import asyncio

import pytest

from raven.acp_client.acp_agent import AcpEmptyTurnError, AcpProviderRefusalError
from raven.acp_client.protocol import AcpConnectionError, AcpRemoteError, AcpTimeoutError
from raven.agent.subagent.activity import RunActivity
from raven.agent.subagent.backends.cli_agent import CliAgentTimeoutError
from raven.agent.subagent.run_ending import classify_ending
from raven.contracts.subagent_backend import SubagentActionAbortedError, SubagentNoAnswerError


def _run(**facts: object) -> RunActivity:
    run = RunActivity()
    for name, value in facts.items():
        setattr(run, name, value)
    return run


def test_a_reply_whose_work_ended_is_answered() -> None:
    ending = classify_ending(None, _run(delivered=True, stop_reason="end_turn", settle="done"))
    assert (ending.kind, ending.cause) == ("answered", "end_turn")


def test_a_reply_from_a_lane_that_reports_nothing_is_answered() -> None:
    ending = classify_ending(None, RunActivity())
    assert (ending.kind, ending.cause) == ("answered", "returned")
    assert ending.as_meta() == {"kind": "answered", "cause": "returned"}


@pytest.mark.parametrize("settle", ["ceiling", "deadline", "connection", "error"])
def test_a_reply_whose_settle_did_not_see_the_work_end_is_unsettled(settle: str) -> None:
    ending = classify_ending(
        None, _run(stop_reason="end_turn", settle=settle, still_running=["Sleep 40s then print marker"])
    )
    assert (ending.kind, ending.cause) == ("answered_unsettled", "settle")
    assert ending.settle == settle
    assert ending.still_running == ("Sleep 40s then print marker",)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "cancelled", "refusal"])
def test_a_reply_cut_before_the_agent_finished_is_partial(stop_reason: str) -> None:
    ending = classify_ending(None, _run(stop_reason=stop_reason))
    assert (ending.kind, ending.cause, ending.stop_reason) == ("partial", "stop_reason", stop_reason)


def test_a_cut_reply_is_partial_even_when_its_settle_was_also_cut() -> None:
    ending = classify_ending(None, _run(stop_reason="max_tokens", settle="ceiling", still_running=["build"]))
    assert ending.kind == "partial"
    assert (ending.settle, ending.still_running) == ("ceiling", ("build",))


@pytest.mark.parametrize(
    "error",
    [
        SubagentNoAnswerError("the model's reply was empty"),
        AcpEmptyTurnError("ended its turn with no content"),
        AcpProviderRefusalError("the provider refused", said="I cannot help"),
    ],
)
def test_a_turn_that_ended_with_nothing_usable_is_no_answer(error: Exception) -> None:
    ending = classify_ending(error, _run(delivered=True))
    assert (ending.kind, ending.cause) == ("no_answer", type(error).__name__)


def test_an_error_response_to_the_prompt_is_an_agent_error() -> None:
    error = AcpRemoteError("session/prompt", -32000, "Authentication required")
    assert classify_ending(error, _run(delivered=True)).kind == "agent_error"


def test_a_cli_that_exited_non_zero_is_an_agent_error() -> None:
    ending = classify_ending(RuntimeError("CLI agent 'codex' exited 2: bad flag"), _run(delivered=True, exit_code=2))
    assert (ending.kind, ending.exit_code) == ("agent_error", 2)


def test_a_cli_killed_by_a_signal_is_lost() -> None:
    ending = classify_ending(RuntimeError("CLI agent 'codex' exited -9"), _run(delivered=True, exit_code=-9))
    assert (ending.kind, ending.exit_code) == ("lost", -9)


def test_a_connection_that_went_away_after_the_task_reached_the_agent_is_lost() -> None:
    assert classify_ending(AcpConnectionError("connection closed"), _run(delivered=True)).kind == "lost"


@pytest.mark.parametrize(
    "error",
    [AcpConnectionError("spawn failed: no such file"), AcpTimeoutError("initialize timed out"), RuntimeError("boom")],
)
def test_any_failure_before_the_task_reached_the_agent_is_not_started(error: Exception) -> None:
    ending = classify_ending(error, _run(delivered=False))
    assert (ending.kind, ending.delivered) == ("not_started", False)


def test_a_run_whose_backend_was_never_called_is_not_started() -> None:
    ending = classify_ending(RuntimeError("the sandbox did not boot"), None, dispatched=False)
    assert (ending.kind, ending.delivered) == ("not_started", False)


def test_a_connection_error_with_unknown_delivery_is_not_guessed() -> None:
    """Neither not_started nor lost: the lane did not say whether the task arrived."""
    ending = classify_ending(AcpConnectionError("connection closed"), RunActivity())
    assert (ending.kind, ending.cause) == ("failed", "AcpConnectionError")
    assert "delivered" not in ending.as_meta()


@pytest.mark.parametrize(
    "error",
    [AcpTimeoutError("session/prompt timed out"), CliAgentTimeoutError("timed out after 600s"), TimeoutError()],
)
def test_a_deadline_that_passed_with_no_answer_is_timed_out(error: Exception) -> None:
    assert classify_ending(error, _run(delivered=True)).kind == "timed_out"


def test_a_timeout_is_not_read_as_an_agent_error_from_an_earlier_attempts_exit_code() -> None:
    error = CliAgentTimeoutError("timed out after 600s")
    assert classify_ending(error, _run(delivered=True, exit_code=1)).kind == "timed_out"


def test_a_safety_decision_is_aborted() -> None:
    assert classify_ending(SubagentActionAbortedError(), _run(delivered=True)).kind == "aborted"


def test_a_cancel_is_cancelled_with_its_reason() -> None:
    ending = classify_ending(asyncio.CancelledError(), _run(delivered=True), reason="the user pressed stop")
    assert (ending.kind, ending.detail) == ("cancelled", "the user pressed stop")


def test_a_host_interrupt_is_cancelled_not_timed_out() -> None:
    ending = classify_ending(TimeoutError(), _run(delivered=True), host_interrupted=True)
    assert (ending.kind, ending.cause) == ("cancelled", "host_interrupt")


def test_a_cancel_of_a_run_left_on_its_machine_is_handed_off() -> None:
    ending = classify_ending(asyncio.CancelledError(), _run(delivered=True), left=True)
    assert ending.kind == "handed_off"


def test_an_exception_the_rules_do_not_name_is_failed_never_answered() -> None:
    ending = classify_ending(ValueError("unexpected"), _run(delivered=True, stop_reason="end_turn", settle="done"))
    assert (ending.kind, ending.cause, ending.detail) == ("failed", "ValueError", "unexpected")


def test_the_detail_is_one_bounded_line() -> None:
    ending = classify_ending(RuntimeError("first line\n" + "x" * 2000), _run(delivered=True))
    assert ending.detail == "first line"
    long = classify_ending(RuntimeError("y" * 2000), _run(delivered=True))
    assert long.detail is not None and len(long.detail) <= 500


def test_the_record_keeps_a_false_delivery_and_drops_what_nobody_reported() -> None:
    meta = classify_ending(RuntimeError("no agent"), _run(delivered=False)).as_meta()
    assert meta == {"kind": "not_started", "cause": "RuntimeError", "delivered": False, "detail": "no agent"}


def test_the_record_carries_the_output_ceiling_only_when_it_was_hit() -> None:
    assert "output_limited" not in classify_ending(None, _run(stop_reason="end_turn")).as_meta()
    meta = classify_ending(None, _run(stop_reason="max_tokens", output_limited=True)).as_meta()
    assert meta["output_limited"] is True
