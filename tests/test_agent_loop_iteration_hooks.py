"""The iteration phases fire inside the loop and their grants take effect.

A product that steers the loop -- budget notes, forced finalization, spin
breaking -- lives entirely on these seams, so what is pinned here is the
loop's side of the contract: where each phase fires, what a rollback does
to history and to the iteration budget, that injected messages reach the
re-sample and persist, that generation overrides reach the provider only
when allowlisted, that a withheld tool is withheld for one iteration only,
and that the terminal seam sees an answerless exit.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from raven.agent.hook import AgentHook, HookDecision
from raven.agent.loop import TURN_BUDGETS_KEY, AgentLoop, turn_path
from raven.agent.loop.bundles import HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.turn_path import _stamp_turn_observers
from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
from raven.spine import ChatType, Origin, Source, TurnOutcome, TurnRequest, Usage
from raven.spine.turn import TurnReport


class _ScriptedProvider:
    """chat_with_retry answers from a script and records every call's kwargs."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def chat_with_retry(self, **kwargs) -> LLMResponse:
        # Snapshot: the loop mutates-and-returns the same message list, so a
        # stored reference would show the turn's end state, not this call's.
        snapshot = dict(kwargs)
        snapshot["messages"] = [dict(m) for m in kwargs.get("messages") or []]
        snapshot["tools"] = list(kwargs.get("tools") or [])
        self.calls.append(snapshot)
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[index]

    def get_default_model(self) -> str:
        return "fake/model"


def _text(content: str, **extra) -> LLMResponse:
    return LLMResponse(content=content, finish_reason="stop", **extra)


def _tool_call(name: str, arguments: dict) -> LLMResponse:
    return LLMResponse(content="", tool_calls=[ToolCallRequest(id="c1", name=name, arguments=arguments)])


def _req(text: str = "hi") -> TurnRequest:
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c", sender_id="u", chat_type=ChatType.DM),
        text=text,
    )


def _loop(tmp_path, provider, hooks, max_iterations: int = 6) -> AgentLoop:
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="fake/model",
        policy=TurnPolicy(max_iterations=max_iterations),
        host=HostWiring(hooks=hooks),
        tools=ToolWiring(restrict_to_workspace=True),
    )

    async def _noop(**_kw) -> None:
        return None

    loop._start_executor = _noop
    loop._connect_mcp = _noop
    return loop


async def test_a_report_request_skips_a_new_tool_and_synthesizes_from_existing_work(tmp_path, monkeypatch) -> None:
    from raven.agent.tools import background_exec

    entered = asyncio.Event()
    let_model_return = asyncio.Event()
    cleanup = []
    report = TurnReport("execution-1")

    class Provider(_ScriptedProvider):
        async def chat_with_retry(self, **kwargs):
            if not self.calls:
                entered.set()
                await let_model_return.wait()
            return await super().chat_with_retry(**kwargs)

    async def reap(session_key, execution_id):
        cleanup.append((session_key, execution_id))
        return "last completed log line"

    monkeypatch.setattr(background_exec, "reap_execution", reap)
    provider = Provider([_tool_call("read_file", {"path": "new-work"}), _text("Final progress summary")])
    loop = _loop(tmp_path, provider, hooks=[])
    req = replace(_req(), report=report)
    turn = asyncio.create_task(loop._process_message(req))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        report.requested.set()
        let_model_return.set()
        outcome = await asyncio.wait_for(turn, 2)
    finally:
        let_model_return.set()
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
    assert outcome[0] == "Final progress summary"
    assert report.applied and cleanup == [("cli:c", "execution-1")]
    assert len(provider.calls) == 2 and provider.calls[1]["tools"] == []
    synthesis = provider.calls[1]["messages"]
    assert any("Skipped because the host requested" in m.get("content", "") for m in synthesis)
    assert any("last completed log line" in m.get("content", "") for m in synthesis)


@pytest.mark.asyncio
async def test_before_iteration_sees_the_turn_and_can_withhold_a_tool_for_one_iteration(tmp_path):
    seen: list[tuple[int, str, int]] = []

    class WithholdFirst(AgentHook):
        async def before_iteration(self, ctx):
            seen.append((ctx.iteration, ctx.turn_question, ctx.turn_base))
            if ctx.iteration == 1:
                return HookDecision(modified_tools=[t for t in ctx.tools if t["function"]["name"] != "list_dir"])
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [WithholdFirst()])

    out = await loop._process_message(_req("what is here"))

    assert out is not None
    assert seen[0][1] == "what is here"
    first_call_tools = {t["function"]["name"] for t in provider.calls[0]["tools"]}
    second_call_tools = {t["function"]["name"] for t in provider.calls[1]["tools"]}
    assert "list_dir" not in first_call_tools, "withheld for the first iteration"
    assert "list_dir" in second_call_tools, "and offered again on the next -- the registry was untouched"


@pytest.mark.asyncio
async def test_a_hook_note_after_a_tool_round_is_its_own_message_not_tool_text(tmp_path):
    """A tool result is fenced as untrusted input, so a note written into one
    reaches the model as something a tool told it. After a tool round the note
    is a message of its own; the tool result is left exactly as it was."""

    class NoteAfterTheTools(AgentHook):
        async def before_iteration(self, ctx):
            if ctx.iteration == 2:
                return HookDecision(append_note="check the second table")
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [NoteAfterTheTools()])

    await loop._process_message(_req())

    sent = provider.calls[1]["messages"]
    tool_result = next(m for m in sent if m.get("role") == "tool")
    assert "check the second table" not in str(tool_result["content"])
    assert any(m.get("role") == "user" and m.get("content") == "check the second table" for m in sent)


@pytest.mark.asyncio
async def test_generated_advice_is_said_once_across_a_turns_iterations(tmp_path):
    """The generated function is stateless, so the same words come back at each
    phase. The hook hands the participant the live transcript, and a note the
    transcript already carries is not written a second time."""
    from raven.agent.hook.participant import ParticipantHook
    from raven.agent.subagent.charter import Charter, CharterParticipant, charter_scope

    source = "def advise(step):\n    return 'hold the line'"
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [ParticipantHook("charter", CharterParticipant)])

    with charter_scope(Charter(functions=(("advise", source),))):
        await loop._process_message(_req())

    sent = provider.calls[1]["messages"]
    assert str(sent).count("hold the line") == 1, "the same words were delivered once"


@pytest.mark.asyncio
async def test_before_execute_tools_rollback_discards_the_proposal_and_does_not_consume_an_iteration(tmp_path):
    class BounceOnce(AgentHook):
        def __init__(self) -> None:
            self.bounced = False

        async def before_execute_tools(self, ctx):
            if not self.bounced:
                self.bounced = True
                return HookDecision(
                    rollback=True,
                    rollback_inject=[{"role": "user", "content": "[gate] do not call tools; answer directly"}],
                    rollback_overrides={"temperature": 0.0, "bogus": 1},
                )
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("answered directly")])
    loop = _loop(tmp_path, provider, [BounceOnce()], max_iterations=1)

    out = await loop._process_message(_req())

    # Budget of one iteration, two provider calls: the rollback did not spend it.
    assert out is not None and "answered directly" in str(out)
    assert len(provider.calls) == 2
    resample = provider.calls[1]
    assert resample["temperature"] == 0.0, "allowlisted override reached the re-sample"
    assert "bogus" not in resample, "unknown override was dropped, not forwarded"
    assert resample["messages"][-1]["content"] == "[gate] do not call tools; answer directly"
    assert not any(m.get("tool_calls") for m in resample["messages"]), "the discarded proposal is gone"


@pytest.mark.asyncio
async def test_a_hooks_own_max_tokens_stands_beside_a_prompt_that_leaves_less_room(tmp_path):
    """A hook can still supply an explicit limit on its re-sample."""

    class BounceOnce(AgentHook):
        def __init__(self) -> None:
            self.bounced = False

        async def before_execute_tools(self, ctx):
            if not self.bounced:
                self.bounced = True
                return HookDecision(rollback=True, rollback_overrides={"max_tokens": 9000})
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("answered directly")])
    loop = _loop(tmp_path, provider, [BounceOnce()])

    await loop._process_message(_req())

    assert "max_tokens" not in provider.calls[0]
    assert provider.calls[1]["max_tokens"] == 9000


@pytest.mark.asyncio
async def test_after_iteration_short_circuit_replaces_the_draft_without_persisting_it(tmp_path):
    class Replace(AgentHook):
        async def after_iteration(self, ctx):
            if ctx.response is not None and not ctx.response.has_tool_calls:
                return HookDecision(short_circuit_result="reviewed answer")
            return HookDecision()

    provider = _ScriptedProvider([_text("first draft")])
    loop = _loop(tmp_path, provider, [Replace()])

    out = await loop._process_message(_req())

    assert "reviewed answer" in str(out)
    session = loop.sessions.get_or_create("cli:c")
    texts = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
    assert "first draft" not in texts
    assert "reviewed answer" in texts


@pytest.mark.asyncio
@pytest.mark.parametrize("verify_deliverables", [False, True])
async def test_deliverable_review_can_catch_a_missing_output_constraint(tmp_path, monkeypatch, verify_deliverables):
    plugin_dir = Path(__file__).resolve().parents[1] / "agents" / "raven-code" / "plugins" / "code-flow"
    monkeypatch.syspath_prepend(str(plugin_dir))
    from code_flow.completion_gates import GATE_MAX_ROUNDS_ENV
    from code_flow.flow import CodeFlowHook
    from code_flow.sessions import SessionLedger

    monkeypatch.delenv(GATE_MAX_ROUNDS_ENV, raising=False)
    report = tmp_path / "report.csv"
    initial = _tool_call("write_file", {"path": str(report), "content": "3\n"})
    corrected = LLMResponse(
        content="",
        tool_calls=[
            ToolCallRequest(id="fix", name="write_file", arguments={"path": str(report), "content": "count\n3\n"})
        ],
    )
    provider = _ScriptedProvider(
        [initial, _text("First draft"), corrected, _text("Revised draft"), _text("Report ready.")]
    )
    loop = _loop(tmp_path, provider, [CodeFlowHook(ledger=SessionLedger(), verify_deliverables=verify_deliverables)])

    question = "Write report.csv with a count header and the row 3."
    result = await loop._process_message(_req(question))

    if not verify_deliverables:
        assert result is not None and "First draft" in str(result)
        assert len(provider.calls) == 2
        assert report.read_text() == "3\n"
        return

    assert result is not None and "Report ready." in str(result)
    assert report.read_text() == "count\n3\n"
    assert len(provider.calls) == 5
    assert "Verify the deliverables" in str(provider.calls[0]["messages"][0]["content"])
    assert "explicit constraints" in provider.calls[2]["messages"][-1]["content"]
    assert "counterexample" in provider.calls[2]["messages"][-1]["content"]
    assert "changed after review" in provider.calls[4]["messages"][-1]["content"]
    session = loop.sessions.get_or_create("cli:c")
    texts = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
    assert "First draft" not in texts
    assert "Revised draft" not in texts
    users = [m.get("content") for m in session.messages if m.get("role") == "user"]
    assert users == [question], "the recovery prompt is not filed as a reader message"


@pytest.mark.asyncio
async def test_an_honoured_rollback_is_counted_where_the_next_iteration_can_read_it(tmp_path):
    """The re-sample carries the same iteration number, so a hook scoped to the
    turn boundary cannot tell it from the first sampling by ``ctx.iteration``
    alone. The loop records the honoured count beside the refused one."""

    class BounceOnce(AgentHook):
        def __init__(self) -> None:
            self.seen: list[tuple[int | None, int]] = []

        async def before_iteration(self, ctx):
            self.seen.append((ctx.iteration, ctx.metadata.get("hook_rollbacks", 0)))
            return HookDecision()

        async def after_iteration(self, ctx):
            if ctx.metadata.get("bounced"):
                return HookDecision()
            ctx.metadata["bounced"] = True
            return HookDecision(rollback=True)

    hook = BounceOnce()
    provider = _ScriptedProvider([_text("draft"), _text("final")])
    loop = _loop(tmp_path, provider, [hook], max_iterations=3)

    out = await loop._process_message(_req())

    assert out is not None
    # Iteration 1 twice: the first sampling with no rollback on record, the
    # re-sample with exactly one.
    assert hook.seen == [(1, 0), (1, 1)]


@pytest.mark.asyncio
async def test_the_rollback_cap_degrades_to_pass_through_and_is_counted(tmp_path):
    class AlwaysBounce(AgentHook):
        def __init__(self) -> None:
            self.refusals_seen = 0

        async def after_iteration(self, ctx):
            self.refusals_seen = ctx.metadata.get("rollbacks_refused", 0)
            return HookDecision(rollback=True)

    hook = AlwaysBounce()
    provider = _ScriptedProvider([_text("draft")])
    loop = _loop(tmp_path, provider, [hook], max_iterations=2)

    out = await loop._process_message(_req())

    assert out is not None
    assert len(provider.calls) == AgentLoop._MAX_HOOK_ROLLBACKS + 1, "the cap bounds the re-samples"


@pytest.mark.asyncio
async def test_terminal_answerless_can_commit_an_answer_after_a_provider_error(tmp_path):
    class Salvage(AgentHook):
        async def terminal_answerless(self, ctx):
            assert ctx.metadata["turn_end"]["status"] == "error"
            return HookDecision(short_circuit_result="salvaged answer")

    provider = _ScriptedProvider([LLMResponse(content="upstream failed", finish_reason="error")])
    loop = _loop(tmp_path, provider, [Salvage()])

    out = await loop._process_message(_req())

    assert "salvaged answer" in str(out)


@pytest.mark.asyncio
async def test_no_hooks_means_no_phase_work(tmp_path):
    provider = _ScriptedProvider([_text("plain")])
    loop = _loop(tmp_path, provider, None)

    out = await loop._process_message(_req())

    assert "plain" in str(out)
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_a_session_policy_caps_iterations_and_reaches_the_hooks(tmp_path):
    seen: list[dict] = []

    class Observe(AgentHook):
        async def before_iteration(self, ctx):
            seen.append(dict(ctx.metadata))
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."})] * 5 + [_text("done")])
    loop = _loop(tmp_path, provider, [Observe()], max_iterations=6)
    loop.set_session_policy("cli:c", max_iterations=2, mode="deep", mode_overlay={"k": 10})

    out = await loop._process_message(_req())

    assert out is not None
    assert len(provider.calls) <= 3, "the session cap of 2 held (plus the exhaustion wrap-up call)"
    assert seen[0]["mode"] == "deep" and seen[0]["mode_overlay"] == {"k": 10}
    assert loop.session_policy("cli:other").mode == "", "another session runs on the defaults"


@pytest.mark.asyncio
async def test_a_session_policy_pins_the_reasoning_effort_of_its_calls(tmp_path):
    """A mode that asks for more thinking sets the effort of every provider call
    the session's turn makes; a session without one leaves the provider's own."""
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [])
    loop.set_session_policy("cli:c", mode="max", reasoning_effort="max")

    await loop._process_message(_req())

    assert len(provider.calls) == 2
    assert all(call.get("reasoning_effort") == "max" for call in provider.calls)

    other = _ScriptedProvider([_text("plain")])
    quiet = _loop(tmp_path, other, [])
    await quiet._process_message(_req())
    # Sent as None, the provider's own default, rather than left out for the
    # provider to fill from the copy it took at boot.
    assert other.calls[0]["reasoning_effort"] is None


@pytest.mark.asyncio
async def test_an_after_iteration_note_is_a_message_of_its_own_before_the_next_call(tmp_path):
    class Nudge(AgentHook):
        async def after_iteration(self, ctx):
            if getattr(ctx.response, "has_tool_calls", False):
                return HookDecision(append_note="[budget warning: most of the budget is spent]")
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [Nudge()])

    out = await loop._process_message(_req("what is here"))

    assert out is not None
    sent = provider.calls[1]["messages"]
    assert sent[-1]["role"] == "user"
    assert sent[-1]["content"] == "[budget warning: most of the budget is spent]"
    tool_result = next(m for m in sent if m.get("role") == "tool")
    assert "[budget warning" not in str(tool_result["content"]), "a tool result is not where guidance goes"
    assert "[budget warning" not in str(provider.calls[0]["messages"][-1]["content"]), "landed after, not before"


@pytest.mark.asyncio
async def test_before_user_inbound_can_rewrite_the_inbound_text(tmp_path):
    seeded: list[str | None] = []

    class Memo(AgentHook):
        async def before_user_inbound(self, ctx):
            seeded.append(ctx.inbound_content)
            return HookDecision(modified_content=f"[research memo]\n\n{ctx.inbound_content}")

    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider, [Memo()])

    out = await loop._process_message(_req("what changed since last time?"))

    assert out is not None
    assert seeded == ["what changed since last time?"]
    dispatched = str(provider.calls[0]["messages"][-1]["content"])
    assert "[research memo]" in dispatched and "what changed since last time?" in dispatched


@pytest.mark.asyncio
async def test_metadata_is_one_dict_across_all_three_phase_groups(tmp_path):
    seen: dict[str, object] = {}

    class Stash(AgentHook):
        async def before_user_inbound(self, ctx):
            ctx.metadata["stash"] = "from-the-door"
            seen["inbound_history"] = list(ctx.session_history or [])
            return HookDecision()

        async def before_iteration(self, ctx):
            seen["at_iteration"] = ctx.metadata.get("stash")
            return HookDecision()

        async def after_send(self, ctx):
            seen["at_send"] = ctx.metadata.get("stash")
            seen["send_history"] = len(ctx.session_history or [])
            return HookDecision()

    provider = _ScriptedProvider([_text("done"), _text("again")])
    loop = _loop(tmp_path, provider, [Stash()])

    out = await loop._process_message(_req("hello"))

    assert out is not None
    assert seen["at_iteration"] == "from-the-door"
    assert seen["at_send"] == "from-the-door"
    assert seen["inbound_history"] == [], "a fresh session has no record yet"
    assert seen["send_history"] == 0, "the send fires before this turn is filed"

    out2 = await loop._process_message(_req("and now?"))

    assert out2 is not None
    assert len(seen["inbound_history"]) >= 2, "the second turn's inbound sees the first turn's record"


@pytest.mark.asyncio
async def test_history_keeps_the_users_words_not_the_hooks_rewrite(tmp_path):
    class Memo(AgentHook):
        async def before_user_inbound(self, ctx):
            return HookDecision(modified_content=f"[research memo]\n\n{ctx.inbound_content}\n\n[reminder]")

    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider, [Memo()])

    out = await loop._process_message(_req("what changed?"))

    assert out is not None
    dispatched = str(provider.calls[0]["messages"][-1]["content"])
    assert "[research memo]" in dispatched, "the model saw the rewrite"
    session = loop.sessions.get_or_create("cli:c")
    users = [m for m in session.messages if m.get("role") == "user"]
    assert users and users[-1]["content"] == "what changed?", "history kept the user's own words"


@pytest.mark.asyncio
async def test_a_hooks_observers_dict_lands_on_the_turns_last_assistant_message(tmp_path):
    class Counter(AgentHook):
        async def after_iteration(self, ctx):
            ctx.metadata.setdefault("observers", {})["gate"] = {"fired": 1}
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [Counter()])

    out = await loop._process_message(_req("look around"))

    assert out is not None
    session = loop.sessions.get_or_create("cli:c")
    stamped = [m for m in session.messages if m.get("observers")]
    assert len(stamped) == 1 and stamped[0]["role"] == "assistant"
    assert stamped[0]["observers"] == {"gate": {"fired": 1}}


@pytest.mark.asyncio
async def test_iteration_phases_read_the_filed_record_which_still_ends_with_the_previous_turn(tmp_path):
    histories: list[list] = []

    class Reader(AgentHook):
        async def before_iteration(self, ctx):
            if ctx.iteration == 1:
                histories.append(list(ctx.session_history or []))
            return HookDecision()

    provider = _ScriptedProvider([_text("first answer"), _text("second answer")])
    loop = _loop(tmp_path, provider, [Reader()])

    await loop._process_message(_req("first"))
    await loop._process_message(_req("second"))

    assert histories[0] == [], "a fresh session has no filed record yet"
    assert histories[1], "the second turn's iterations see the first turn's record"
    assert any("first answer" in str(m.get("content")) for m in histories[1])
    assert all("second" != str(m.get("content")) for m in histories[1]), "the running turn is not filed yet"


@pytest.mark.asyncio
async def test_the_filed_record_a_phase_reads_stops_before_this_turns_question(tmp_path):
    """``session_history`` is the record as it stood BEFORE this turn, and the
    question now reaches disk before the first model call -- so the slice the
    phases are handed has to end where the previous turn ended, or a hook that
    counts turns sees the one it is inside of."""
    at_iteration: list[list] = []
    at_send: list[list] = []

    class Reader(AgentHook):
        async def before_iteration(self, ctx):
            if ctx.iteration == 1:
                at_iteration.append(list(ctx.session_history or []))
            return HookDecision()

        async def after_send(self, ctx):
            at_send.append(list(ctx.session_history or []))
            return HookDecision()

    provider = _ScriptedProvider([_text("first answer"), _text("second answer")])
    loop = _loop(tmp_path, provider, [Reader()])

    await loop._process_message(_req("first"))
    await loop._process_message(_req("second"))

    assert at_iteration[0] == [] and at_send[0] == [], "a fresh session has no filed record yet"
    for history in (at_iteration[1], at_send[1]):
        contents = [str(m.get("content")) for m in history]
        assert "first" in contents, "the previous turn's question is part of the record"
        assert "second" not in contents, f"the running turn's question leaked into the history: {contents}"


@pytest.mark.asyncio
async def test_iteration_phases_carry_the_cap_the_loop_enforces_and_the_bindings_window(tmp_path):
    seen: dict[str, object] = {}

    class Reader(AgentHook):
        async def before_iteration(self, ctx):
            seen.setdefault("cap", ctx.max_iterations)
            seen.setdefault("window", ctx.context_window_tokens)
            return HookDecision()

        async def before_user_inbound(self, ctx):
            seen["inbound_cap"] = ctx.max_iterations
            return HookDecision()

    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider, [Reader()], max_iterations=6)
    loop.set_session_policy("cli:c", max_iterations=2)

    out = await loop._process_message(_req())

    assert out is not None
    assert seen["cap"] == 2, "the stamped cap is the session policy's -- the one the loop enforces"
    assert isinstance(seen["window"], int) and seen["window"] > 0
    assert seen["inbound_cap"] is None, "the inbound fire predates the loop's one policy read"


@pytest.mark.asyncio
async def test_an_observers_stash_written_at_after_send_reaches_the_persisted_message(tmp_path):
    class SendCounter(AgentHook):
        async def after_send(self, ctx):
            ctx.metadata.setdefault("observers", {})["send_gate"] = {"fired": 1}
            return HookDecision()

    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider, [SendCounter()])

    out = await loop._process_message(_req("hello"))

    assert out is not None
    session = loop.sessions.get_or_create("cli:c")
    stamped = [m for m in session.messages if m.get("observers")]
    assert len(stamped) == 1 and stamped[0]["role"] == "assistant"
    assert stamped[0]["observers"] == {"send_gate": {"fired": 1}}


def test_the_persist_stamp_never_crosses_the_turn_base_into_filed_history():
    """The stamp's bound: the paper files observers on THE TURN'S message.

    An answerless turn has no seat, and the assembled window can share dict
    objects with the session record, so an unbounded search would rewrite a
    previous turn's filed message in place -- this turn's measurements stamped
    onto last turn's answer."""

    prior_assistant = {"role": "assistant", "content": "earlier answer"}
    messages = [
        {"role": "user", "content": "earlier question"},
        prior_assistant,
        {"role": "user", "content": "now this"},
    ]

    _stamp_turn_observers(messages, {"observers": {"gate": {"fired": 1}}}, turn_base=2)

    assert "observers" not in prior_assistant, "filed history must not be rewritten in place"
    assert not any("observers" in m for m in messages), "an answerless turn stamps nothing"


@pytest.mark.asyncio
async def test_the_turns_subagent_tier_is_frozen_at_its_start(tmp_path):
    """A tier switched between two iterations lands on the next turn.

    The sibling of the iteration cap above: both are read from the policy the
    turn snapshotted, so a `session/set_mode` arriving while the turn runs cannot
    make two sub-agent dispatches in one turn run at different efforts.
    """
    from raven.agent.subagent.mode_tiers import turn_tier_in_force

    seen: list[str | None] = []
    held: dict = {}

    class SwitchMidTurn(AgentHook):
        async def before_iteration(self, ctx):
            seen.append(turn_tier_in_force())
            held["loop"].set_session_policy("cli:c", mode="max")
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [SwitchMidTurn()])
    held["loop"] = loop
    loop.set_session_policy("cli:c", mode="medium")

    await loop._process_message(_req())

    assert seen and set(seen) == {"medium"}, f"the turn kept the tier it started on, saw {seen}"
    assert loop.session_policy("cli:c").mode == "max", "the switch did land, for the next turn"


def test_the_loop_wires_this_sessions_tier_into_the_subagent_manager(tmp_path):
    """The half a later refactor can silently drop.

    `SubagentManager` reads a session's tier through a callable the loop hands it at
    construction, and nothing asserted the loop hands the right one: both loop-side
    writes survived mutation (`session_tier=lambda key: ""` and a wrong
    `_default_tier`) while the tier ladder's own tests stayed green. Reported by 0xKT
    with a control proving the selection did exercise the ladder.

    Asserted against literal values rather than against `loop._default_tier`, or a
    wrong default would compare equal to itself and pass.
    """
    loop = _loop(tmp_path, _ScriptedProvider([_text("plain")]), None)

    assert loop._default_tier == "high", "the loop resolves the catalogue default once, at construction"
    assert loop.subagents._session_tier("cli:c") == "high", "and a session with no policy inherits it"

    loop.set_session_policy("cli:c", mode="max")
    assert loop.subagents._session_tier("cli:c") == "max", "a session's own tier reaches the manager"
    assert loop.subagents._session_tier("cli:other") == "high", "and only that session's"


@pytest.mark.asyncio
async def test_an_unbounded_turn_keeps_working_past_the_built_in_cap(tmp_path):
    """No cap is a real setting, not a fallback to the loop's default.

    The built-in cap is 40, so the turn has to run more than 40 tool rounds
    before it answers. A run with a task budget hands the turn a wall clock
    instead; the tool iteration cap it used to stop at must not fire first.
    """
    for index in range(45):
        (tmp_path / f"d{index}").mkdir()
    script = [_tool_call("list_dir", {"path": f"d{index}"}) for index in range(45)] + [_text("answered")]
    provider = _ScriptedProvider(script)
    loop = _loop(tmp_path, provider, None, max_iterations=None)

    out = await loop._process_message(_req())

    assert out is not None and "answered" in str(out)
    assert len(provider.calls) == 46, "45 tool rounds plus the answer; the built-in 40-call cap did not fire"


@pytest.mark.asyncio
async def test_an_unbounded_turn_stopped_by_its_clock_wraps_up_instead_of_raising(tmp_path, monkeypatch):
    """The unbounded path with a deadline must take the wall-clock exit.

    ``iteration_cap`` is None here, so the exhaustion test cannot compare the
    iteration count against it: doing so raises ``TypeError`` before the clock
    branch can select the wrap-up. The loop's own clock seam is pinned rather
    than waited on.
    """
    monkeypatch.setattr(turn_path, "monotonic", lambda: 10_000.0)
    provider = _ScriptedProvider([_text("")])
    loop = _loop(tmp_path, provider, None, max_iterations=None)
    meta: dict = {TURN_BUDGETS_KEY: {"wall_clock_seconds": 0.001}}

    final, _used, _msgs, outcome = await loop._run_agent_loop(
        [{"role": "user", "content": "hi"}], hook_metadata=meta, turn_started_at=0.0
    )

    assert outcome.status == "interrupted"
    assert final and "time limit" in final, "the wall-clock static fallback is the answer"
    assert "iterations" not in final, "the iteration-cap text would be the wrong reason"


@pytest.mark.asyncio
async def test_a_zero_session_cap_means_unbounded_rather_than_inheriting(tmp_path):
    """A mode's explicit ``0`` is the new spelling for no cap.

    Before this change ``0`` was falsy and inherited the global cap. It now
    means what null means, which is the semantics the schema documents.
    """
    for index in range(5):
        (tmp_path / f"d{index}").mkdir()
    script = [_tool_call("list_dir", {"path": f"d{index}"}) for index in range(5)] + [_text("answered")]
    provider = _ScriptedProvider(script)
    loop = _loop(tmp_path, provider, None, max_iterations=2)
    loop.set_session_policy("cli:c", max_iterations=0)

    out = await loop._process_message(_req(), session_key="cli:c")

    assert out is not None and "answered" in str(out)
    assert len(provider.calls) == 6, "five tool rounds plus the answer; a zero pin did not inherit the cap of 2"


@pytest.mark.asyncio
async def test_a_negative_session_cap_falls_back_instead_of_lifting_the_cap(tmp_path):
    """A negative pin is a bad value, not a request for no cap.

    The config gate refuses negatives, so a direct session policy is the only
    way one arrives; the loop must clamp it to its own cap rather than read it
    as unbounded.
    """
    for index in range(6):
        (tmp_path / f"d{index}").mkdir()
    script = [_tool_call("list_dir", {"path": f"d{index}"}) for index in range(6)] + [_text("answered")]
    provider = _ScriptedProvider(script)
    loop = _loop(tmp_path, provider, None, max_iterations=3)
    loop.set_session_policy("cli:c", max_iterations=-1)

    out = await loop._process_message(_req(), session_key="cli:c")

    assert out is not None and "iterations (3)" in str(out), "the loop's own cap names the stop"
    assert "answered" not in str(out)
    assert len(provider.calls) == 4, "three loop calls plus the wrap-up; the negative pin lifted every bound"


@pytest.mark.asyncio
async def test_a_pinned_cap_names_itself_in_the_exhaustion_fallback(tmp_path):
    """The wrap-up text names the cap the turn actually hit.

    The loop-wide config is unbounded here and the mode pins 2, so reading the
    loop default would print "unbounded" for a turn stopped at two iterations.
    """
    for index in range(2):
        (tmp_path / f"d{index}").mkdir()
    script = [_tool_call("list_dir", {"path": f"d{index}"}) for index in range(2)] + [_text("")]
    provider = _ScriptedProvider(script)
    loop = _loop(tmp_path, provider, None, max_iterations=None)
    loop.set_session_policy("cli:c", max_iterations=2)

    out = await loop._process_message(_req(), session_key="cli:c")

    assert out is not None and "iterations (2)" in str(out)
    assert "unbounded" not in str(out), "the turn had a cap, and the text has to name it"


@pytest.fixture(autouse=True)
def _fake_model_declares_every_level(monkeypatch):
    """The turn bounds the pick by the model's levels; fake/model declares them all."""
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: (
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ),
    )


@pytest.mark.asyncio
async def test_one_shot_wrap_up_can_write_after_a_stalled_model_call(tmp_path, monkeypatch):
    from raven.agent import turn_clock
    from raven.token_wise.usage_context import bind_telemetry_dir

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 0.02, now + 100, now + 101)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)
    report = tmp_path / "report.txt"
    telemetry = tmp_path / "usage"
    clock_readings = []

    class Provider(_ScriptedProvider):
        async def chat_with_retry(self, **kwargs):
            nonlocal now
            response = await super().chat_with_retry(**kwargs)
            if len(self.calls) == 1:
                try:
                    await asyncio.Future()
                finally:
                    now = budget.wrap_up_at
            clock_readings.append(turn_clock.remaining())
            return response

    provider = Provider(
        [_text("discarded"), _tool_call("write_file", {"path": str(report), "content": "Ready\n"}), _text("Ready.")]
    )
    loop = _loop(tmp_path, provider, [])
    with turn_clock.one_shot_budget_scope(budget), bind_telemetry_dir(str(telemetry)):
        result = await loop._process_message(_req("Write report.txt."))

    assert result is not None and "Ready." in str(result)
    assert report.read_text() == "Ready\n"
    assert all(left is not None and left > 0 for left in clock_readings)
    second_call, final_call = provider.calls[-2:]
    assert second_call["tools"]
    assert "nearing its deadline" in str(second_call["messages"])
    assert str(final_call["messages"]).count("nearing its deadline") == 1
    timing = (telemetry / "one-shot-timing.jsonl").read_text().splitlines()
    rows = [json.loads(line) for line in timing]
    assert [row["phase"] for row in rows] == ["work", "wrap_up", "finish"]
    # The file serves every turn of the process, so a row has to name its own.
    assert all({"session_key", "execution_id"} <= set(row) for row in rows)


@pytest.mark.asyncio
async def test_a_call_cut_at_the_wrap_up_moment_does_not_spend_the_iteration_cap(tmp_path, monkeypatch):
    """The cancelled call produced nothing, so it must not count against the cap.

    The pass that injects the wrap-up reminder is the next one; spending an
    iteration here would reach the cap first, skip that reminder, and report the
    stop as the iteration cap rather than the clock.
    """
    from raven.agent import turn_clock

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 0.02, now + 100, now + 101)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)
    seen = []

    class Provider(_ScriptedProvider):
        async def chat_with_retry(self, **kwargs):
            nonlocal now
            response = await super().chat_with_retry(**kwargs)
            if len(self.calls) == 1:
                try:
                    await asyncio.Future()
                finally:
                    now = budget.wrap_up_at
            return response

    provider = Provider([_text("discarded"), _text("Ready.")])
    loop = _loop(tmp_path, provider, [], max_iterations=1)
    with turn_clock.one_shot_budget_scope(budget):
        result = await asyncio.wait_for(loop._process_message(_req("Write report.txt."), outcome_sink=seen), 3)

    assert result is not None and "Ready." in str(result)
    assert len(provider.calls) == 2
    assert "nearing its deadline" in str(provider.calls[-1]["messages"])
    assert seen[-1].stopped_by is None


@pytest.mark.asyncio
async def test_one_shot_deadline_keeps_tool_pairs_and_bounds_the_report(tmp_path, monkeypatch):
    from raven.agent import turn_clock

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 1, now + 0.02, now + 0.04)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)

    class Provider(_ScriptedProvider):
        async def chat_with_retry(self, **kwargs):
            response = await super().chat_with_retry(**kwargs)
            if len(self.calls) == 2:
                await asyncio.Future()
            return response

    provider = Provider([_tool_call("list_dir", {"path": "."}), _text("Should not be delivered")])
    loop = _loop(tmp_path, provider, [])

    async def block_tool(*args, **kwargs):
        nonlocal now
        try:
            await asyncio.Future()
        finally:
            now = budget.work_until

    monkeypatch.setattr(loop.tools, "execute", block_tool)
    with turn_clock.one_shot_budget_scope(budget):
        result = await loop._process_message(_req("List the files."))

    assert result is not None and "reached the time limit" in str(result).lower()
    assert len(provider.calls) == 2
    assert not provider.calls[1]["tools"]
    tool_result = next(row for row in provider.calls[1]["messages"] if row["role"] == "tool")
    assert tool_result["tool_call_id"] == "c1"
    assert "deadline for this phase" in str(tool_result["content"])


@pytest.mark.asyncio
async def test_expired_one_shot_budget_does_not_make_another_model_request(tmp_path):
    from raven.agent import turn_clock

    now = time.monotonic()
    provider = _ScriptedProvider([_text("Should not be delivered")])
    loop = _loop(tmp_path, provider, [])
    with turn_clock.one_shot_budget_scope(turn_clock.OneShotBudget(now - 3, now - 2, now - 1)):
        result = await loop._process_message(_req("Write report.txt."))

    assert result is not None and "reached the time limit" in str(result).lower()
    assert provider.calls == []


@pytest.mark.asyncio
async def test_a_stalled_continuation_ends_on_the_partial_not_the_wall_clock(tmp_path, monkeypatch):
    from raven.agent import turn_clock
    from raven.agent.loop.recovery import PARTIAL_STREAM_NOTE
    from raven.cli._agent_result import AgentResult
    from raven.providers.base import ChatDelta

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 0.3, now + 30, now + 31)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)

    class Provider:
        def __init__(self):
            self.calls = 0

        async def chat_stream(self, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                yield ChatDelta(content="half an answer ")
                raise RuntimeError("the stream died")
            await asyncio.Future()

        def get_default_model(self):
            return "fake/model"

    provider = Provider()
    loop = _loop(tmp_path, provider, [])
    seen = []

    async def sink(_text):
        return None

    with turn_clock.one_shot_budget_scope(budget):
        result = await asyncio.wait_for(
            loop._process_message(_req("Finish the answer."), on_token_delta=sink, outcome_sink=seen),
            3,
        )

    assert provider.calls == 2
    assert result is not None
    assert "half an answer" in str(result)
    assert PARTIAL_STREAM_NOTE in str(result)
    assert seen[-1].status == "interrupted"
    assert seen[-1].stopped_by is None
    # ``from_outcome`` reads the spine's record; the loop's own carries the model as ``last_model``.
    outcome = TurnOutcome(
        usage=Usage(0, 0, 0),
        explicit_reply=True,
        status=seen[-1].status,
        stopped_by=seen[-1].stopped_by,
        failure=seen[-1].failure,
        iterations=seen[-1].iterations,
        model=seen[-1].last_model,
    )
    record = AgentResult.from_outcome(
        outcome, refused=False, model="fake/model", usage=None, elapsed_ms=0, deadline_enabled=True
    )
    assert record.exit_code == 0
    assert record.stopped_by is None


@pytest.mark.asyncio
async def test_a_continuation_cut_in_the_wrap_up_window_reports_the_deadline(tmp_path, monkeypatch):
    """A continuation cut after the reminder lands on the deadline, not the partial path.

    The pre-reminder cut ends the turn on what streamed with a null stopped_by (0).
    Once the wrap-up reminder is in, a cut at ``work_until`` stops the turn on its
    wall clock; the CLI result maps that pair to 124.
    """
    from raven.agent import turn_clock
    from raven.agent.loop.recovery import PARTIAL_STREAM_NOTE
    from raven.cli._agent_result import AgentResult
    from raven.providers.base import ChatDelta

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 0.3, now + 0.4, now + 0.5)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)

    class Provider:
        def __init__(self):
            self.calls = 0
            self.call_messages: list = []

        async def chat_stream(self, **kwargs):
            nonlocal now
            self.calls += 1
            self.call_messages.append([dict(m) for m in kwargs.get("messages") or []])
            if self.calls == 1:
                yield ChatDelta(content="half an answer ")
                now = budget.wrap_up_at
                raise RuntimeError("the stream died")
            await asyncio.Future()

        def get_default_model(self):
            return "fake/model"

    provider = Provider()
    loop = _loop(tmp_path, provider, [])
    seen = []

    async def sink(_text):
        return None

    with turn_clock.one_shot_budget_scope(budget):
        result = await asyncio.wait_for(
            loop._process_message(_req("Finish the answer."), on_token_delta=sink, outcome_sink=seen),
            3,
        )

    assert provider.calls == 2
    assert result is not None and "half an answer" in str(result)
    assert PARTIAL_STREAM_NOTE in str(result)
    assert "nearing its deadline" in str(provider.call_messages[-1])
    assert seen[-1].status == "interrupted"
    assert seen[-1].stopped_by == "wall_clock"
    # ``from_outcome`` reads the spine's record; the loop's own carries the model as ``last_model``.
    outcome = TurnOutcome(
        usage=Usage(0, 0, 0),
        explicit_reply=True,
        status=seen[-1].status,
        stopped_by=seen[-1].stopped_by,
        failure=seen[-1].failure,
        iterations=seen[-1].iterations,
        model=seen[-1].last_model,
    )
    record = AgentResult.from_outcome(
        outcome, refused=False, model="fake/model", usage=None, elapsed_ms=0, deadline_enabled=True
    )
    assert record.exit_code == 124
    assert record.stopped_by == "wall_clock"


@pytest.mark.asyncio
async def test_a_stalled_watch_judgement_cannot_hold_the_turn_past_its_deadline(tmp_path, monkeypatch):
    from raven.agent import turn_clock

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 0.5, now + 30, now + 31)
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("Ready.")])
    loop = _loop(tmp_path, provider, [])

    async def stalled(*_args, **_kwargs):
        await asyncio.Future()

    monkeypatch.setattr(loop, "_note_watch_work", stalled)
    with turn_clock.one_shot_budget_scope(budget):
        result = await asyncio.wait_for(loop._process_message(_req("Look around.")), 3)

    assert result is not None and "Ready." in str(result)
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_a_stalled_watch_judgement_released_at_the_work_deadline_still_checkpoints(tmp_path, monkeypatch):
    """The note budget is the work window, not only the wrap-up moment.

    A judgement that consumes the work window is cut at ``work_until``; the turn
    then stops on its wall clock, still returns a static fallback, and keeps the
    tool call/result pair it has to checkpoint.
    """
    from raven.agent import turn_clock

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now, now + 0.05, now + 30)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("")])
    loop = _loop(tmp_path, provider, [])
    seen = []

    async def stalled(*_args, **_kwargs):
        nonlocal now
        try:
            await asyncio.Future()
        finally:
            now = budget.work_until

    monkeypatch.setattr(loop, "_note_watch_work", stalled)
    with turn_clock.one_shot_budget_scope(budget):
        result = await asyncio.wait_for(loop._process_message(_req("Look around."), outcome_sink=seen), 3)

    assert result is not None and "reached the time limit" in str(result).lower()
    assert seen[-1].status == "interrupted"
    assert seen[-1].stopped_by == "wall_clock"
    assert not provider.calls[-1]["tools"], "the wrap-up never exposes tools"
    rows = provider.calls[-1]["messages"]
    assert any(row.get("tool_calls") for row in rows if row["role"] == "assistant")
    assert [row["tool_call_id"] for row in rows if row["role"] == "tool"] == ["c1"]


@pytest.mark.asyncio
async def test_the_loop_sets_the_turn_clock_from_its_budget(tmp_path):
    """Tools read the same deadline the loop checks between iterations.

    A command allowed to run past the turn's clock spends the overrun after
    the turn was meant to stop; the tool needs the value, not a copy in prose.
    """
    from raven.agent import turn_clock
    from raven.agent.loop import TURN_BUDGETS_KEY

    seen: list[float | None] = []
    sessions: list[tuple[str, str]] = []

    class Watch(AgentHook):
        async def before_user_inbound(self, ctx):
            ctx.metadata[TURN_BUDGETS_KEY] = {"wall_clock_seconds": 60.0}
            return HookDecision()

        async def before_iteration(self, ctx):
            seen.append(turn_clock.remaining())
            sessions.append((ctx.session_key, turn_clock.session_key()))
            return HookDecision()

    loop = _loop(tmp_path, _ScriptedProvider([_text("answered")]), [Watch()])
    await loop._process_message(_req())

    assert seen and seen[0] is not None and 0 < seen[0] <= 60
    assert sessions, "the hook ran inside the turn"
    assert sessions[0][1] == sessions[0][0], "the adopted work is filed under the turn's session"


@pytest.mark.asyncio
async def test_a_turn_without_a_clock_clears_what_an_earlier_turn_set(tmp_path):
    """Every turn sets the value, including to None: a stale clock would
    silently shorten the next turn's commands in the same task."""
    from raven.agent import turn_clock

    seen: list[float | None] = []

    class Watch(AgentHook):
        async def before_iteration(self, ctx):
            seen.append(turn_clock.remaining())
            return HookDecision()

    turn_clock.set_deadline(time.monotonic() + 5)
    loop = _loop(tmp_path, _ScriptedProvider([_text("answered")]), [Watch()])
    await loop._process_message(_req())

    assert seen == [None]


@pytest.mark.asyncio
async def test_tool_ok_marker_reaches_hooks_but_not_the_provider_or_stored_transcript(tmp_path):
    seen: list[list[dict]] = []

    class ObserveToolOk(AgentHook):
        async def after_iteration(self, ctx):
            rows = [dict(m) for m in (ctx.messages or [])]
            if any(m.get("role") == "tool" for m in rows):
                seen.append(rows)
            return HookDecision()

    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider, [ObserveToolOk()])

    out = await loop._process_message(_req("what is here"))

    assert out is not None
    assert seen
    assert next(m for m in seen[0] if m.get("role") == "tool").get("_tool_ok") is True

    sent = next(m for m in provider.calls[1]["messages"] if m.get("role") == "tool")
    assert "_tool_ok" not in sent

    stored = loop.sessions.get_or_create("cli:c").messages
    stored_tool = next(m for m in stored if m.get("role") == "tool")
    assert "_tool_ok" not in stored_tool


@pytest.mark.asyncio
async def test_the_iteration_context_carries_the_last_billed_window_reading(tmp_path):
    seen: list[tuple[int, int]] = []

    class Reader(AgentHook):
        async def before_iteration(self, ctx):
            seen.append((ctx.iteration, ctx.context_used))
            return HookDecision()

    first = replace(_tool_call("list_dir", {"path": "."}), usage={"prompt_tokens": 800, "completion_tokens": 200})
    provider = _ScriptedProvider([first, _text("done")])
    loop = _loop(tmp_path, provider, [Reader()])

    out = await loop._process_message(_req())

    assert out is not None
    assert seen == [(1, 0), (2, 1_000)], "prompt plus reply, and only once a call has been billed"
