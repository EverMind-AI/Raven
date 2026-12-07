"""The record of how a turn ended, and the three places that carry it.

``status`` says only whether a turn completed, was interrupted or errored. ``stopped_by`` and
``failure`` say what did it -- a limit, the host's request, or the name of the failure -- and
the ``LoopOutcome`` its caller reads, the ``turn_end`` record a hook reads and the
``session.turn`` span a trajectory is read from all say the same thing.
"""

from __future__ import annotations

import asyncio
import json
from itertools import count

import pytest

from raven.agent.loop import TURN_BUDGETS_KEY, AgentLoop, turn_path
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.recovery import RecoveryLimits
from raven.config.raven import CheckpointConfig, RuntimeConfig
from raven.contracts.loop_hooks import AgentHook, HookDecision
from raven.contracts.tool import Tool, ToolResult
from raven.providers.base import ChatDelta, ErrorClassification, LLMProvider, LLMResponse, ToolCallRequest
from raven.rpc.methods.trajectory_export import _turn_row
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnReport, TurnRequest
from raven.tracing import config as tracing_config
from raven.tracing import trace
from raven.trajectory import entries as tent
from raven.trajectory import selection


class _Present(AgentHook):
    """Registered and does nothing: the ``turn_end`` record is written for hooks to read."""

    @property
    def name(self) -> str:
        return "Present"


class _Budgeted(_Present):
    """A product asking the loop for a bound, the way the research flow does."""

    def __init__(self, **budgets) -> None:
        self._budgets = budgets

    async def before_user_inbound(self, ctx) -> HookDecision:
        ctx.metadata[TURN_BUDGETS_KEY] = dict(self._budgets)
        return HookDecision()


class _Salvages(_Present):
    """A product's terminal gate, which manufactures an answer for a turn that ended with none."""

    async def terminal_answerless(self, ctx) -> HookDecision:
        return HookDecision(short_circuit_result="Here is what I managed to gather.")


class _StallsInSend(AgentHook):
    """A product's ``after_send`` that never returns, so the turn can be cancelled while its reply is sent."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()

    @property
    def name(self) -> str:
        return "StallsInSend"

    async def after_send(self, ctx) -> HookDecision:
        self.reached.set()
        await asyncio.Event().wait()
        return HookDecision()


class _Scripted(LLMProvider):
    """Answers from a script of replies; the last one repeats. Given a ``report``, the host asks for
    it while each call is being answered."""

    def __init__(self, *replies: LLMResponse, report: TurnReport | None = None) -> None:
        super().__init__(api_key="test")
        self._replies = list(replies)
        self._report = report

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **_kw):
        if self._report is not None:
            self._report.requested.set()
        return self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]

    def get_default_model(self) -> str:
        return "stub"


class _Dies(LLMProvider):
    """A model call that raises what it was given, so the turn ends inside its loop."""

    def __init__(self, death: BaseException) -> None:
        super().__init__(api_key="test")
        self._death = death

    async def chat(self, messages, **_kwargs):
        raise self._death

    def get_default_model(self) -> str:
        return "stub"


class _NoClassifier:
    """A provider with no ``classify_error``: its failed call reaches the loop with no verdict at all."""

    def __init__(self) -> None:
        self.calls = 0

    async def chat_with_retry(self, **_kwargs) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content="upstream failed", finish_reason="error")

    def get_default_model(self) -> str:
        return "stub"


class _Delivers(Tool):
    """A tool that hands the reader a file, which answers the turn the way ``deliver_files`` does."""

    @property
    def name(self) -> str:
        return "delivers"

    @property
    def description(self) -> str:
        return "hands the reader one file"

    @property
    def parameters(self) -> dict:
        return {"type": "object", "properties": {}}

    async def execute(self, **_kwargs) -> str:
        return "Delivered report.txt (1 KB)"

    def take_metadata(self) -> dict:
        return {"raven_delivery": {"message": "", "files": [{"name": "report.txt", "size": 1024}], "invalid": []}}


class _Board:
    """The least a turn's task board must answer: nothing shown, so nothing moves on."""

    async def ack_turn_notes(self, _key: str) -> list:
        return []


def _answers(text: str) -> LLMResponse:
    return LLMResponse(content=text, finish_reason="stop")


class _Noop(Tool):
    """A tool that answers in one line, so a turn can spend an iteration on a call."""

    @property
    def name(self) -> str:
        return "noop"

    @property
    def description(self) -> str:
        return "notes the request and does nothing"

    @property
    def parameters(self) -> dict:
        return {"type": "object", "properties": {}}

    async def execute(self, **_kwargs) -> ToolResult:
        return ToolResult(model_text="noted")


#: One empty reply for each request recovery spends before it gives up: the call and its three resends.
_DEAD = [LLMResponse(content="", finish_reason="stop")] * 4
#: More thinking-only replies than recovery has prefills and step-downs to spend.
_THINKS = [LLMResponse(content="", reasoning_content="Let me weigh it.", finish_reason="stop")] * 6
_EMPTY = LLMResponse(content="", finish_reason="stop")
_WRAP_UP = LLMResponse(content="Here is what I have.", finish_reason="stop")
_ASKS = LLMResponse(
    content="", tool_calls=[ToolCallRequest(id="c1", name="noop", arguments={})], finish_reason="tool_calls"
)
_DELIVERS = LLMResponse(
    content="", tool_calls=[ToolCallRequest(id="c2", name="delivers", arguments={})], finish_reason="tool_calls"
)


def _loop(
    tmp_path, provider, hooks=(), *, max_iterations: int = 10, recovery: RecoveryLimits | None = None
) -> AgentLoop:
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="stub",
        policy=TurnPolicy(max_iterations=max_iterations, empty_recovery=recovery),
        host=HostWiring(hooks=list(hooks)),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never"))),
    )

    async def _noop(**_kw) -> None:
        return None

    loop._start_executor = _noop
    loop._connect_mcp = _noop
    return loop


def _req(text: str = "who won?") -> TurnRequest:
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c1", sender_id="u", chat_type=ChatType.DM),
        text=text,
    )


def _span_records() -> list[dict]:
    """Every span record this test wrote, in write order."""
    log = tracing_config.state_dir() / "logs" / "audit-spans.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _turn_spans() -> list[dict]:
    """Every ``session.turn`` record this test's turn wrote, in write order."""
    return [record for record in _span_records() if record.get("name") == "session.turn"]


def _closing_turn_span() -> dict:
    closing = [span for span in _turn_spans() if span["attributes"].get("turn.in_progress") is False]
    assert len(closing) == 1, f"expected the turn's one closing record, got {len(closing)}"
    return closing[0]


_END_KEYS = {"turn.stopped_by", "turn.failure"}


@pytest.fixture
def expired_turn_clock(monkeypatch):
    ticks = count()
    monkeypatch.setattr(turn_path, "monotonic", lambda: float(next(ticks)))


async def test_the_outcome_names_the_clock_the_hook_record_names(tmp_path, expired_turn_clock):
    agent = _loop(tmp_path, _Scripted(LLMResponse(content="", finish_reason="stop")), [_Present()])
    meta: dict = {TURN_BUDGETS_KEY: {"wall_clock_seconds": 0.5}}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "interrupted"
    assert outcome.stopped_by == "wall_clock" == meta["turn_end"]["stopped_by"]
    assert outcome.failure is None


@pytest.mark.parametrize("elapsed", [0.0, 1.0])
async def test_spine_outcome_preserves_the_wall_clock_stop(tmp_path, monkeypatch, elapsed):
    ticks = count(step=elapsed)
    monkeypatch.setattr(turn_path, "monotonic", lambda: float(next(ticks)))
    agent = _loop(tmp_path, _Scripted(_answers("Partial answer.")), [_Budgeted(wall_clock_seconds=0.5)])

    async def emit(_event):
        pass

    outcome = await agent.run_turn(_req(), emit, list, stream=False)

    expected = ("interrupted", "wall_clock", None) if elapsed else ("completed", None, None)
    assert (outcome.status, outcome.stopped_by, outcome.failure) == expected
    assert outcome.explicit_reply
    assert outcome.iterations is not None


async def test_the_outcome_names_the_cap_the_hook_record_names(tmp_path):
    thinks = LLMResponse(content="", reasoning_content="thinking it over", finish_reason="stop")
    agent = _loop(tmp_path, _Scripted(thinks), [_Present()], max_iterations=2)
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "interrupted"
    assert outcome.stopped_by == "iteration_cap" == meta["turn_end"]["stopped_by"]


async def test_a_turn_the_model_finished_names_no_stop(tmp_path):
    agent = _loop(tmp_path, _Scripted(_answers("Alice Smith won it.")), [_Present()])
    meta: dict = {}

    final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert final == "Alice Smith won it."
    assert outcome.status == "completed"
    assert outcome.stopped_by is None
    assert outcome.failure is None


async def test_a_turn_the_host_cut_short_for_its_report_completed_and_says_why(tmp_path):
    """``completed`` is not "the model finished on its own": the host asked for a final reply
    and got a synthesized one. Only ``stopped_by`` tells that turn from an ordinary one."""
    report = TurnReport(execution_id="exec-1")
    report.requested.set()
    agent = _loop(tmp_path, _Scripted(_answers("Report: done.")), [_Present()])
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta, report=report
    )

    assert report.applied is True
    assert (outcome.status, outcome.stopped_by) == ("completed", "report_now")
    assert meta["turn_end"]["stopped_by"] == "report_now"


async def test_a_model_call_the_loop_gave_up_on_is_named_by_its_category(tmp_path):
    """A timeout and a backend error end the same way -- ``status`` is ``error`` and ``error``
    is a sentence -- and only the category tells them apart."""
    failing = LLMResponse(
        content="nothing came",
        finish_reason="error",
        error_classification=ErrorClassification("first_byte_timeout", retryable=False, should_fallback=False),
    )
    agent = _loop(tmp_path, _Scripted(failing), [_Present()])
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "error"
    assert outcome.failure == "first_byte_timeout" == meta["turn_end"]["failure"]


async def test_a_failure_nobody_classified_is_still_named(tmp_path):
    failing = LLMResponse(
        content="upstream failed",
        finish_reason="error",
        error_classification=ErrorClassification("unknown", retryable=False, should_fallback=False),
    )
    agent = _loop(tmp_path, _Scripted(failing), [_Present()])
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "error"
    assert outcome.failure == "unknown" == meta["turn_end"]["failure"]


async def test_a_failed_call_that_no_classifier_judged_is_still_named_unknown(tmp_path):
    """No provider in tree hands back no verdict, but the record must not go nameless if one does."""
    agent = _loop(tmp_path, _NoClassifier(), [_Present()])
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "error"
    assert outcome.failure == "unknown" == meta["turn_end"]["failure"]


@pytest.mark.parametrize(
    "replies,failure", [(_DEAD, "empty"), (_THINKS, "thinking_only")], ids=["empty", "thinking-only"]
)
async def test_a_reply_recovery_could_not_mend_is_named_by_its_kind(tmp_path, replies, failure):
    agent = _loop(tmp_path, _Scripted(*replies), [_Present()])
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "error"
    assert outcome.failure == failure == meta["turn_end"]["failure"]


async def test_a_turn_a_terminal_gate_salvaged_keeps_the_name_of_what_it_failed_on(tmp_path):
    """The answer is the gate's; the failure is still the turn's. ``status`` stays ``error``
    with ``error`` cleared, so ``failure`` is what says which failure was salvaged."""
    agent = _loop(tmp_path, _Scripted(*_DEAD), [_Salvages()])
    meta: dict = {}

    final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert final == "Here is what I managed to gather."
    assert (outcome.status, outcome.error, outcome.failure) == ("error", None, "empty")
    assert meta["turn_end"]["salvaged"] is True


async def test_the_turn_span_names_what_stopped_the_turn(tmp_path, expired_turn_clock):
    agent = _loop(
        tmp_path, _Scripted(LLMResponse(content="", finish_reason="stop")), [_Budgeted(wall_clock_seconds=0.5)]
    )

    await agent._process_message(_req(), session_key="s1")

    records = _turn_spans()
    assert [record["attributes"]["turn.in_progress"] for record in records] == [True, False]
    assert not _END_KEYS & records[0]["attributes"].keys(), "the checkpoint is written before anything could stop it"
    assert records[1]["attributes"]["turn.stopped_by"] == "wall_clock"
    assert "turn.failure" not in records[1]["attributes"]


async def test_the_turn_span_names_the_failure_of_a_turn_that_errored(tmp_path):
    agent = _loop(tmp_path, _Scripted(*_DEAD), [_Present()])

    with pytest.raises(AnswerlessTurnError) as failure:
        await agent._process_message(_req(), session_key="s1")

    assert failure.value.failure == "empty"
    assert failure.value.iterations is not None
    closing = _closing_turn_span()
    assert closing["attributes"]["turn.failure"] == "empty"
    assert closing["status"]["code"] == "ERROR"


async def test_the_turn_span_tells_how_the_turn_ended_not_how_a_discarded_attempt_did(tmp_path):
    """A rerun's first attempt failed and the second answered. The span is the turn's, so it
    carries the answer's end -- nothing -- and not the failure a reader would take for the turn's."""
    agent = _loop(tmp_path, _Scripted(*_DEAD, _answers("Alice Smith won it.")), [_Budgeted(dead_end_retries=1)])

    out = await agent._process_message(_req(), session_key="s1")

    assert out[0] == "Alice Smith won it."
    assert not _END_KEYS & _closing_turn_span()["attributes"].keys()


async def test_the_turn_span_still_names_the_failure_of_a_turn_a_gate_salvaged(tmp_path):
    agent = _loop(tmp_path, _Scripted(*_DEAD), [_Salvages()])

    out = await agent._process_message(_req(), session_key="s1")

    assert out[0] == "Here is what I managed to gather."
    salvaged = _closing_turn_span()
    assert salvaged["attributes"]["turn.failure"] == "empty"
    assert salvaged["status"]["code"] == "OK", "the gate's answer went out, so the span is not an error"
    rows = agent.sessions.get_or_create("s1").messages
    assert [row["content"] for row in rows if row.get("role") == "assistant"] == ["Here is what I managed to gather."]
    assert not any(row.get("turn_ended") for row in rows), "the answer went out, so no marker is filed"


@pytest.mark.parametrize(
    "recovery", [RecoveryLimits(), RecoveryLimits(enabled=False)], ids=["recovery-on", "recovery-off"]
)
async def test_a_turn_a_terminal_gate_salvaged_parks_its_task_board_however_recovery_is_set(
    tmp_path, monkeypatch, recovery
):
    """The gate's answer goes out and the turn keeps ``status = "error"``. The task board's call after a
    turn runs only for a completed turn, so what this turn dispatched waits in unassigned instead."""
    parked: list[tuple] = []
    agent = _loop(tmp_path, _Scripted(*_DEAD), [_Salvages()], recovery=recovery)
    agent.task_board = _Board()
    monkeypatch.setattr(agent, "_park_task_board", lambda *args: parked.append(args))

    out = await agent._process_message(_req(), session_key="s1")

    assert out is not None and out[0] == "Here is what I managed to gather."
    assert len(parked) == 1


async def test_the_turn_span_of_a_turn_the_model_finished_carries_neither(tmp_path):
    agent = _loop(tmp_path, _Scripted(_answers("Alice Smith won it.")), [_Present()])

    await agent._process_message(_req(), session_key="s1")

    assert not _END_KEYS & _closing_turn_span()["attributes"].keys()


async def test_a_turn_run_with_tracing_off_inside_another_turn_leaves_that_turns_span_alone(
    tmp_path, monkeypatch, expired_turn_clock
):
    """With tracing off the loop opens no span of its own, and the current-span slot still holds
    the turn that dispatched this one. That span is not this turn's to write on."""

    @trace.instrument("session.turn", root=True)
    async def dispatching_turn():
        with monkeypatch.context() as off:
            off.setenv("RAVEN_TRACING", "0")
            agent = _loop(
                tmp_path,
                _Scripted(LLMResponse(content="", finish_reason="stop")),
                [_Budgeted(wall_clock_seconds=0.5)],
            )
            return await agent._process_message(_req(), session_key="inner")

    out = await dispatching_turn()

    assert out is not None and out[0]
    records = _turn_spans()
    assert len(records) == 1, "the dispatching turn's own record, and nothing the inner turn wrote"
    assert not _END_KEYS & records[0]["attributes"].keys()


async def test_an_empty_reply_taken_at_its_word_with_recovery_off_is_named_as_the_failure_it_is(tmp_path):
    """Recovery switched off: the loop takes an empty reply at its word and the caller fails the
    turn on it. The record names that failure as it does when recovery was spent reaching the same
    nothing -- the name is the failure's, not the configuration's."""
    agent = _loop(
        tmp_path,
        _Scripted(LLMResponse(content="", finish_reason="stop")),
        [_Present()],
        recovery=RecoveryLimits(enabled=False),
    )
    meta: dict = {}

    final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert final is None
    assert (outcome.status, outcome.failure, outcome.error) == ("error", "empty", None)
    assert outcome.no_output is True
    assert meta["turn_end"]["failure"] == "empty"


async def test_an_empty_reply_on_the_last_iteration_with_recovery_off_is_the_budget_s_stop(tmp_path):
    """The cap, not the reply, ended this turn: the wrap-up path records ``iteration_cap``, as it
    does with recovery on. Nothing may be named as failed, or a turn that delivered its wrap-up
    reads as ``Failed: empty`` on the export page."""
    asks = LLMResponse(
        content="", tool_calls=[ToolCallRequest(id="c1", name="noop", arguments={})], finish_reason="tool_calls"
    )
    agent = _loop(
        tmp_path,
        _Scripted(asks, LLMResponse(content="", finish_reason="stop"), _answers("Here is what I have.")),
        [_Present()],
        max_iterations=2,
        recovery=RecoveryLimits(enabled=False),
    )
    agent.tools.register(_Noop())
    meta: dict = {}

    final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert final == "Here is what I have."
    assert (outcome.status, outcome.stopped_by, outcome.failure) == ("interrupted", "iteration_cap", None)
    assert (meta["turn_end"]["status"], meta["turn_end"]["stopped_by"], meta["turn_end"]["failure"]) == (
        "interrupted",
        "iteration_cap",
        None,
    )


async def test_an_empty_reply_the_host_s_report_cut_short_with_recovery_off_is_the_host_s_doing(tmp_path):
    """The host asked for its report while the model was answering nothing. The reader gets the
    report, as with recovery on, so the record names the request and no failure: a turn that
    delivered its report must not read as ``Failed: empty`` on the export page."""
    report = TurnReport(execution_id="exec-1")
    agent = _loop(tmp_path, _Scripted(_EMPTY, report=report), [_Present()], recovery=RecoveryLimits(enabled=False))
    meta: dict = {}

    final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta, report=report
    )

    assert final, "the report, or the host's own fallback for it, went out"
    assert report.applied is True
    assert (outcome.status, outcome.stopped_by, outcome.failure) == ("completed", "report_now", None)
    assert (meta["turn_end"]["status"], meta["turn_end"]["stopped_by"], meta["turn_end"]["failure"]) == (
        "completed",
        "report_now",
        None,
    )


@pytest.mark.parametrize(
    ("replies", "cap", "asked", "expected"),
    [
        ((_EMPTY,), 10, False, ("error", None, "empty")),
        ((_EMPTY, _WRAP_UP), 1, False, ("interrupted", "iteration_cap", None)),
        ((_EMPTY,), 10, True, ("completed", "report_now", None)),
        ((_EMPTY,), 1, True, ("completed", "report_now", None)),
        ((_DELIVERS, _EMPTY), 10, False, ("completed", None, None)),
        ((_ASKS,), 100, False, ("interrupted", "stalled_tool", None)),
    ],
    ids=[
        "unanswered",
        "cap-spent",
        "host-report",
        "host-report-on-the-last-iteration",
        "tool-answered",
        "stalled-tool",
    ],
)
async def test_every_way_a_turn_with_recovery_off_ends_keeps_its_record_consistent(
    tmp_path, replies, cap, asked, expected
):
    """``failure`` is set exactly when ``status`` is ``error``, whatever else was true of the turn:
    which reply came back, whether the cap was spent, whether the host asked for its report,
    whether a tool had already answered, and whether the model kept repeating one call. The cap
    and the host's report both rewrite the status after the reply was named, so this table walks
    every combination of them."""
    report = TurnReport(execution_id="exec-1")
    agent = _loop(
        tmp_path,
        _Scripted(*replies, report=report if asked else None),
        [_Present()],
        max_iterations=cap,
        recovery=RecoveryLimits(enabled=False),
    )
    if replies[0] is _DELIVERS:
        agent.tools.register(_Delivers())
    elif replies[0] is _ASKS:
        agent.tools.register(_Noop())
    meta: dict = {}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta, report=report if asked else None
    )

    assert (outcome.status, outcome.stopped_by, outcome.failure) == expected
    assert (meta["turn_end"]["status"], meta["turn_end"]["stopped_by"], meta["turn_end"]["failure"]) == expected


async def test_the_turn_span_names_the_failure_of_an_empty_reply_taken_at_its_word(tmp_path):
    agent = _loop(
        tmp_path,
        _Scripted(LLMResponse(content="", finish_reason="stop")),
        [_Present()],
        recovery=RecoveryLimits(enabled=False),
    )

    with pytest.raises(AnswerlessTurnError):
        await agent._process_message(_req(), session_key="s1")

    assert _closing_turn_span()["attributes"]["turn.failure"] == "empty"


@pytest.mark.parametrize("ended", ["cancelled", "raised"], ids=["cancelled", "raised"])
async def test_a_turn_that_ended_inside_its_loop_leaves_no_end_on_its_span(tmp_path, monkeypatch, ended):
    """The loop never returned, so it named nothing: the closing span carries neither attribute,
    and the session's marker alone says how the turn ended.

    A model call that raises is caught and classified as a failed call, which is the error turn
    the other tests cover. So the crash is placed in the loop's own path, after the model answered."""
    provider = _Dies(asyncio.CancelledError()) if ended == "cancelled" else _Scripted(_answers("done"))
    agent = _loop(tmp_path, provider, [_Present()])
    if ended == "raised":

        def crash(*_args, **_kwargs):
            raise RuntimeError("the loop's own bug")

        monkeypatch.setattr(agent.context, "add_assistant_message", crash)

    with pytest.raises(asyncio.CancelledError if ended == "cancelled" else RuntimeError):
        await agent._process_message(_req(), session_key="s1")

    assert not _END_KEYS & _closing_turn_span()["attributes"].keys()
    last_row = agent.sessions.get_or_create("s1").messages[-1]
    assert last_row["turn_ended"]["status"] == ("cancelled" if ended == "cancelled" else "failed")


async def test_a_turn_cancelled_after_its_loop_returned_keeps_what_the_loop_recorded(tmp_path, expired_turn_clock):
    """The span says how the loop's last attempt ended. A cancel that lands later, while the reply
    is being sent, does not reach back into that record."""
    stalls = _StallsInSend()
    replies = [LLMResponse(content="", finish_reason="stop")]
    agent = _loop(tmp_path, _Scripted(*replies), [_Budgeted(wall_clock_seconds=0.5), stalls])
    task = asyncio.create_task(agent._process_message(_req(), session_key="s1"))
    await asyncio.wait_for(stalls.reached.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    closing = _closing_turn_span()
    assert closing["attributes"]["turn.stopped_by"] == "wall_clock"
    assert "turn.failure" not in closing["attributes"]
    rows = agent.sessions.get_or_create("s1").messages
    assert not any(row.get("turn_ended") for row in rows), "this cancel lands outside the path that files the marker"


async def test_turns_run_inside_another_turn_with_tracing_on_each_record_on_their_own_span(
    tmp_path, expired_turn_clock
):
    """With tracing on a turn run inside another has a span of its own, so each record lands on the
    span of the turn that wrote it and the enclosing span is left alone."""
    empty = [LLMResponse(content="", finish_reason="stop")]

    @trace.instrument("session.turn", root=True)
    async def dispatching_turn():
        failing = _loop(tmp_path, _Scripted(*empty), [_Present()], recovery=RecoveryLimits(enabled=False))
        with pytest.raises(AnswerlessTurnError):
            await failing._process_message(_req("why?"), session_key="failing")
        clocked = _loop(tmp_path, _Scripted(*empty), [_Budgeted(wall_clock_seconds=0.5)])
        return await clocked._process_message(_req("and now?"), session_key="clocked")

    assert (await dispatching_turn()) is not None
    closing = {
        span["attributes"].get("session.key"): span
        for span in _turn_spans()
        if not span["attributes"].get("turn.in_progress")
    }
    assert set(closing) == {None, "failing", "clocked"}, "the enclosing span and one per turn"
    assert closing["failing"]["attributes"]["turn.failure"] == "empty"
    assert "turn.stopped_by" not in closing["failing"]["attributes"]
    assert closing["clocked"]["attributes"]["turn.stopped_by"] == "wall_clock"
    assert "turn.failure" not in closing["clocked"]["attributes"]
    assert not _END_KEYS & closing[None]["attributes"].keys()


async def test_the_export_page_reads_why_the_turn_ended_off_the_turn_s_own_trace(tmp_path):
    """Nothing is written by hand here: a real turn records its trace, and the readers behind the
    export page's rows and the trajectory answer from that. The turn is the one a last-iteration
    empty reply ends with recovery off, which is the cap's doing and not a failure."""
    asks = LLMResponse(
        content="", tool_calls=[ToolCallRequest(id="c1", name="noop", arguments={})], finish_reason="tool_calls"
    )
    agent = _loop(
        tmp_path,
        _Scripted(asks, LLMResponse(content="", finish_reason="stop"), _answers("Here is what I have.")),
        [_Present()],
        max_iterations=2,
        recovery=RecoveryLimits(enabled=False),
    )
    agent.tools.register(_Noop())

    out = await agent._process_message(_req(), session_key="s1")

    assert out is not None and out[0] == "Here is what I have."
    closing = _closing_turn_span()
    assert closing["attributes"]["turn.stopped_by"] == "iteration_cap"
    assert "turn.failure" not in closing["attributes"]
    [turn] = selection.session_turns("s1", answering=False)
    assert _turn_row(turn) == {
        "trace_id": closing["traceId"],
        "number": 1,
        "start": turn.start,
        "input_preview": "who won?",
        "in_progress": False,
        "stopped_by": "iteration_cap",
    }
    entries = tent.project_entries(_span_records(), state=tracing_config.state_dir()).entries
    turns_entries = [entry for entry in entries if entry.span_id == closing["spanId"]]
    assert turns_entries and all(entry.meta.get("stopped_by") == "iteration_cap" for entry in turns_entries)
    assert not any("failure" in entry.meta for entry in turns_entries)


async def test_the_export_page_reads_a_stalled_tool_end_off_the_turn_s_own_trace(tmp_path):
    """The cap's test reads the span, the row and the entries for one end; this reads them for the
    end the loop names when the model repeats one tool call with recovery off. The cap is far, so
    the stall is the only exhaustion, and a stall is not a failure -- none of the three names one."""
    asks = LLMResponse(
        content="", tool_calls=[ToolCallRequest(id="c1", name="noop", arguments={})], finish_reason="tool_calls"
    )
    agent = _loop(tmp_path, _Scripted(asks), [_Present()], max_iterations=100, recovery=RecoveryLimits(enabled=False))
    agent.tools.register(_Noop())

    await agent._process_message(_req(), session_key="s1")

    closing = _closing_turn_span()
    assert closing["attributes"]["turn.stopped_by"] == "stalled_tool"
    assert "turn.failure" not in closing["attributes"]
    [turn] = selection.session_turns("s1", answering=False)
    assert _turn_row(turn) == {
        "trace_id": closing["traceId"],
        "number": 1,
        "start": turn.start,
        "input_preview": "who won?",
        "in_progress": False,
        "stopped_by": "stalled_tool",
    }
    entries = tent.project_entries(_span_records(), state=tracing_config.state_dir()).entries
    turns_entries = [entry for entry in entries if entry.span_id == closing["spanId"]]
    assert turns_entries and all(entry.meta.get("stopped_by") == "stalled_tool" for entry in turns_entries)
    assert not any("failure" in entry.meta for entry in turns_entries)


class _Refused(LLMProvider):
    """Every call is refused with a 401: the plain call answers with an error response, the streamed one raises."""

    def __init__(self) -> None:
        super().__init__(api_key="test")

    @classmethod
    def classify_error(cls, exc=None, content=None):
        return ErrorClassification("auth", retryable=False, should_fallback=False)

    async def chat(self, messages, **_kwargs) -> LLMResponse:
        return LLMResponse(
            content="Error calling LLM (auth): the key was refused",
            finish_reason="error",
            error_classification=ErrorClassification("auth", retryable=False, should_fallback=False),
        )

    async def chat_stream(self, **_kwargs):
        raise PermissionError("401 invalid api key")
        yield ChatDelta(content="")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.parametrize("streamed", [False, True], ids=["unstreamed", "streamed"])
async def test_a_refused_model_call_is_named_only_when_the_loop_can_return(tmp_path, streamed):
    """The same refusal is recorded differently by transport. Unstreamed, the loop gets an error response and
    names ``auth``. Streamed, the call raises and the loop re-raises it, so it builds no outcome and names
    nothing: the span is an error and the marker says ``failed``, with no ``turn.failure`` on the span and no
    ``failure`` on the row the export page lists -- absent, not null. The ``failure`` description on the wire
    carves that out the way ``stopped_by``'s does: absent when the turn did not fail, and when it left the loop
    by an exception."""
    agent = _loop(tmp_path, _Refused(), [_Present()])

    async def _sink(_delta: str) -> None:
        return None

    with pytest.raises(AnswerlessTurnError if not streamed else PermissionError):
        await agent._process_message(_req(), session_key="s1", on_token_delta=_sink if streamed else None)

    closing = _closing_turn_span()
    assert closing["status"]["code"] == "ERROR"
    [turn] = selection.session_turns("s1", answering=False)
    row = _turn_row(turn)
    if streamed:
        assert "turn.failure" not in closing["attributes"]
        assert "failure" not in row
    else:
        assert closing["attributes"]["turn.failure"] == "auth"
        assert row["failure"] == "auth"
    assert agent.sessions.get_or_create("s1").messages[-1]["turn_ended"]["status"] == "failed"
