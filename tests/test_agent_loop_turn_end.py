"""The record of how a turn ended, and the three places that carry it.

``status`` says only whether a turn completed, was interrupted or errored. ``stopped_by`` and
``failure`` say what did it -- a limit, the host's request, or the name of the failure -- and
the ``LoopOutcome`` its caller reads, the ``turn_end`` record a hook reads and the
``session.turn`` span a trajectory is read from all say the same thing.
"""

from __future__ import annotations

import json

import pytest

from raven.agent.loop import TURN_BUDGETS_KEY, AgentLoop, turn_path
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.recovery import RecoveryLimits
from raven.config.raven import CheckpointConfig, RuntimeConfig
from raven.contracts.loop_hooks import AgentHook, HookDecision
from raven.providers.base import ErrorClassification, LLMProvider, LLMResponse
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnReport, TurnRequest
from raven.tracing import config as tracing_config
from raven.tracing import trace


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


class _Scripted(LLMProvider):
    """Answers from a script of replies; the last one repeats."""

    def __init__(self, *replies: LLMResponse) -> None:
        super().__init__(api_key="test")
        self._replies = list(replies)

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **_kw):
        return self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]

    def get_default_model(self) -> str:
        return "stub"


def _answers(text: str) -> LLMResponse:
    return LLMResponse(content=text, finish_reason="stop")


#: One empty reply for each request recovery spends before it gives up: the call and its three resends.
_DEAD = [LLMResponse(content="", finish_reason="stop")] * 4
#: More thinking-only replies than recovery has prefills and step-downs to spend.
_THINKS = [LLMResponse(content="", reasoning_content="Let me weigh it.", finish_reason="stop")] * 6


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


def _turn_spans() -> list[dict]:
    """Every ``session.turn`` record this test's turn wrote, in write order."""
    log = tracing_config.state_dir() / "logs" / "audit-spans.log"
    if not log.exists():
        return []
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [record for record in records if record.get("name") == "session.turn"]


def _closing_turn_span() -> dict:
    closing = [span for span in _turn_spans() if span["attributes"].get("turn.in_progress") is False]
    assert len(closing) == 1, f"expected the turn's one closing record, got {len(closing)}"
    return closing[0]


_END_KEYS = {"turn.stopped_by", "turn.failure"}


async def test_the_outcome_names_the_clock_the_hook_record_names(tmp_path):
    agent = _loop(tmp_path, _Scripted(LLMResponse(content="", finish_reason="stop")), [_Present()])
    meta: dict = {TURN_BUDGETS_KEY: {"wall_clock_seconds": 0.0001}}

    _final, _used, _messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "interrupted"
    assert outcome.stopped_by == "wall_clock" == meta["turn_end"]["stopped_by"]
    assert outcome.failure is None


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


def test_a_failed_call_that_no_classifier_judged_is_still_named_unknown():
    """No provider in tree hands back no verdict, but the record must not go nameless if one does."""
    assert turn_path._llm_failure_category(None) == "unknown"
    verdict = ErrorClassification("rate_limit", retryable=True, should_fallback=True)
    assert turn_path._llm_failure_category(verdict) == "rate_limit"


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


async def test_the_turn_span_names_what_stopped_the_turn(tmp_path):
    agent = _loop(
        tmp_path, _Scripted(LLMResponse(content="", finish_reason="stop")), [_Budgeted(wall_clock_seconds=0.0001)]
    )

    await agent._process_message(_req(), session_key="s1")

    records = _turn_spans()
    assert [record["attributes"]["turn.in_progress"] for record in records] == [True, False]
    assert not _END_KEYS & records[0]["attributes"].keys(), "the checkpoint is written before anything could stop it"
    assert records[1]["attributes"]["turn.stopped_by"] == "wall_clock"
    assert "turn.failure" not in records[1]["attributes"]


async def test_the_turn_span_names_the_failure_of_a_turn_that_errored(tmp_path):
    agent = _loop(tmp_path, _Scripted(*_DEAD), [_Present()])

    with pytest.raises(AnswerlessTurnError):
        await agent._process_message(_req(), session_key="s1")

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
    assert _closing_turn_span()["attributes"]["turn.failure"] == "empty"


async def test_the_turn_span_of_a_turn_the_model_finished_carries_neither(tmp_path):
    agent = _loop(tmp_path, _Scripted(_answers("Alice Smith won it.")), [_Present()])

    await agent._process_message(_req(), session_key="s1")

    assert not _END_KEYS & _closing_turn_span()["attributes"].keys()


async def test_a_turn_run_with_tracing_off_inside_another_turn_leaves_that_turns_span_alone(tmp_path, monkeypatch):
    """With tracing off the loop opens no span of its own, and the current-span slot still holds
    the turn that dispatched this one. That span is not this turn's to write on."""

    @trace.instrument("session.turn", root=True)
    async def dispatching_turn():
        with monkeypatch.context() as off:
            off.setenv("RAVEN_TRACING", "0")
            agent = _loop(
                tmp_path,
                _Scripted(LLMResponse(content="", finish_reason="stop")),
                [_Budgeted(wall_clock_seconds=0.0001)],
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
