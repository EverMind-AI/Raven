"""Empty / thinking-only response recovery.

A turn that ends with no visible text is usually a weak-model dud, not a real
"done". The loop recovers the turn (bounded per turn) before it fails, and the
synthetic scaffolding never reaches persisted history.

The decision lives in ``raven.agent.loop.recovery`` as pure functions
(``reply_kind``, ``decide``) and is unit-tested in isolation; the loop tests
cover the side effects (what each request carries, which model and effort it
asks for, what a failure says). Most of them run the real ``LiteLLMProvider``
over a scripted ``acompletion``, so the facts the decision reads -- the finish,
the usage, the reasoning -- are made by the adapter and not by the test.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from litellm.exceptions import MidStreamFallbackError

from raven.agent.context.silence import SILENCE_INSTRUCTION
from raven.agent.hook import AgentHook
from raven.agent.loop import AgentLoop, recovery, turn_path
from raven.agent.loop._shared import _MAX_ITER_STATIC_FALLBACK
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.recovery import (
    EMPTY_REPLY_FAILURE,
    MAX_CONTINUATIONS,
    NETWORK_CUT_CONTINUATION,
    OUTPUT_LIMIT_CONTINUATION,
    PARTIAL_STREAM_NOTE,
    POST_TOOL_NUDGE,
    REASONING_EXCERPT_MAX,
    REFUSAL_EXPLANATION,
    REFUSAL_FAILURE,
    REFUSAL_NO_EXPLANATION,
    THINKING_ONLY_FAILURE,
    THINKING_ONLY_UNRETRIED_FAILURE,
    TRUNCATED_FAILURE,
    TRUNCATED_UNCONTINUED_FAILURE,
    EmptyAttempt,
    RecoveryAction,
    RecoveryLimits,
    RecoveryState,
    ReplyKind,
    SilenceGate,
    decide,
    deterministic_empty,
    empty_retry_delay,
    has_inline_thinking,
    has_thinking,
    limits_from_defaults,
    next_step_down,
    reasoning_excerpt,
    reply_kind,
    resend_budget,
    strip_think_blocks,
)
from raven.agent.window import shrink
from raven.config.schema import CompactionConfig
from raven.contracts.llm_provider import REASONING_EFFORT_LADDER
from raven.contracts.token_strategy import TokenStrategy
from raven.contracts.tool import Tool
from raven.providers import rates, streaming
from raven.providers.base import (
    ChatDelta,
    ErrorClassification,
    LLMProvider,
    LLMResponse,
    ToolCallRequest,
)
from raven.providers.litellm_provider import LiteLLMProvider
from raven.providers.reasoning_loop import LOOP_REDIRECT_NOTE, REASONING_LOOP
from raven.providers.streaming import STREAM_CUT
from raven.spine.events import NoticeKind
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnRequest
from raven.token_wise.registry import StrategyRegistry


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


# A prompt that teaches the marker, as the cron reminder's does: only such a proactive turn reads the loose rule.
_TAUGHT = f"[Scheduled Task] Timer finished.\n\n{SILENCE_INSTRUCTION}"


def _turn(text: str = "hi", origin: Origin = Origin.USER) -> TurnRequest:
    return TurnRequest(
        origin=origin,
        source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
        text=text,
    )


async def _run_answerless(agent: AgentLoop, text: str = "hi", **kwargs) -> str:
    """Run a turn that ends with no answer, and return the failure it reports.

    A turn the model never answered fails rather than returning a reply, so every
    test below whose provider stays empty to the end asks for its work through
    here: the assertions about what the ladder sent are unchanged, and the exit
    they are reached through is held in one place.
    """
    with pytest.raises(AnswerlessTurnError) as failed:
        await agent._process_message(_turn(text), session_key="s1", **kwargs)
    return str(failed.value)


def _make_agent(
    workspace: Path,
    provider: LLMProvider,
    limits: RecoveryLimits | None = None,
    *,
    max_iterations: int = 10,
    hooks=(),
    strategies: StrategyRegistry | None = None,
) -> AgentLoop:
    kwargs: dict = {}
    if strategies is not None:
        kwargs["engine"] = EngineWiring(strategies=strategies)
    return AgentLoop(
        provider=provider,
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=max_iterations, empty_recovery=limits),
        host=HostWiring(hooks=list(hooks)),
        tools=ToolWiring(restrict_to_workspace=True),
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# unit: thinking detection                                                     #
# --------------------------------------------------------------------------- #


def test_has_inline_thinking():
    assert has_inline_thinking("<think>...</think>") is True
    assert has_inline_thinking("<THINKING>x") is True
    assert has_inline_thinking("plain text") is False
    assert has_inline_thinking(None) is False
    assert has_inline_thinking("") is False


def test_has_thinking():
    assert has_thinking(LLMResponse(content=None, reasoning_content="hmm")) is True
    assert has_thinking(LLMResponse(content=None, thinking_blocks=[{"x": 1}])) is True
    assert has_thinking(LLMResponse(content="<think>...</think>")) is True
    assert has_thinking(LLMResponse(content="real answer")) is False
    assert has_thinking(LLMResponse(content=None)) is False


def test_only_reasoning_text_or_thinking_blocks_give_a_prefill_something_to_refeed():
    """A prefill re-feeds the reply's thought. An empty think block, a reasoning field of whitespace
    and a bare token count all read as thinking, and none has anything in it to re-feed."""
    from raven.agent.loop.recovery import has_thinking_to_refeed

    assert has_thinking_to_refeed(LLMResponse(content=None, reasoning_content="hmm")) is True
    assert has_thinking_to_refeed(LLMResponse(content="<think>let me see</think>")) is True
    redacted = [{"type": "redacted_thinking", "data": "x"}]
    assert has_thinking_to_refeed(LLMResponse(content=None, thinking_blocks=redacted)) is True
    assert has_thinking_to_refeed(LLMResponse(content="<think>\n\n</think>")) is False
    assert has_thinking_to_refeed(LLMResponse(content=None, reasoning_content=" \n")) is False
    assert has_thinking_to_refeed(LLMResponse(content=None, usage={"reasoning_tokens": 300})) is False


def test_limits_from_defaults_maps_fields():
    class _D:
        empty_recovery_enabled = False
        post_tool_empty_max_nudges = 5
        thinking_prefill_max_retries = 6
        empty_content_max_retries = 7

    limits = limits_from_defaults(_D())
    assert limits == RecoveryLimits(
        enabled=False,
        post_tool_empty_max_nudges=5,
        thinking_prefill_max_retries=6,
        empty_content_max_retries=7,
    )


def test_limits_from_defaults_uses_defaults_for_missing_attrs():
    assert limits_from_defaults(object()) == RecoveryLimits()


# --------------------------------------------------------------------------- #
# unit: reply kind and the recovery decision                                   #
# --------------------------------------------------------------------------- #


def _kind(
    content, finish="stop", *, origin=Origin.USER, streamed=False, prev_had_tool_calls=False, taught=True, **fields
):
    """``reply_kind`` asked the way the loop asks it, of the text left once think blocks are out, on a
    turn whose prompt taught the marker unless ``taught`` says otherwise."""
    response = LLMResponse(content=content or None, finish_reason=finish, **fields)
    visible = (strip_think_blocks(content) or None) if content else None
    return reply_kind(
        response,
        visible,
        origin=origin,
        prev_had_tool_calls=prev_had_tool_calls,
        streamed=streamed,
        silence_taught=taught,
    )


@pytest.mark.parametrize(
    "content,finish,extra,origin,streamed,kind",
    [
        ("[SILENT]", "stop", {}, Origin.USER, False, ReplyKind.SILENT),
        ("[SILENT] nothing new", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("[SILENT] nothing new", "stop", {}, Origin.CRON, False, ReplyKind.SILENT),
        # A marker is read before a declined finish: whatever a filter stamped on it, it is the model's
        # choice, and read as a refusal it would fail the turn quoting itself as the explanation.
        ("[SILENT]", "content_filter", {}, Origin.USER, False, ReplyKind.SILENT),
        ("NO_REPLY", "refusal", {}, Origin.CRON, True, ReplyKind.SILENT),
        # A person's turn is never taught a marker, so it honours only the bracketed spelling the
        # runtime teaches, as the whole reply with nothing but whitespace around it. A one-word answer
        # that spells a marker loosely is the person's answer.
        ("  [SILENT]\n", "stop", {}, Origin.USER, False, ReplyKind.SILENT),
        ("[SILENT]", "stop", {}, None, False, ReplyKind.SILENT),
        ("Silent.", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("silent", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("No reply.", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ('"No reply"', "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("NO_REPLY", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("NO_REPLY", "stop", {}, None, False, ReplyKind.TEXT),
        ("**[SILENT]**", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("[silent]", "stop", {}, Origin.USER, False, ReplyKind.TEXT),
        ("NO_REPLY", "refusal", {}, Origin.USER, True, ReplyKind.REFUSAL),
        # A proactive turn keeps its forgiving rules.
        ("Silent.", "stop", {}, Origin.CRON, False, ReplyKind.SILENT),
        ("No reply.", "stop", {}, Origin.SENTINEL, False, ReplyKind.SILENT),
        ('"No reply"', "stop", {}, Origin.HEARTBEAT, False, ReplyKind.SILENT),
        ("NO_REPLY", "stop", {}, Origin.SUBAGENT, False, ReplyKind.SILENT),
        ("**[SILENT]**", "stop", {}, Origin.CRON, False, ReplyKind.SILENT),
        ("nothing new\n\n[SILENT]", "content_filter", {}, Origin.CRON, True, ReplyKind.SILENT),
        ("", "content_filter", {}, Origin.USER, False, ReplyKind.REFUSAL),
        ("I can't", "refusal", {}, Origin.USER, False, ReplyKind.REFUSAL),
        ("partial", STREAM_CUT, {}, Origin.USER, True, ReplyKind.NETWORK_CUT),
        # A cut stream's text is a fragment, never a whole reply, so it is not read as a marker: the
        # model may have been going on past it.
        ("[SILENT]", STREAM_CUT, {}, Origin.USER, True, ReplyKind.NETWORK_CUT),
        ("No reply", STREAM_CUT, {}, Origin.CRON, True, ReplyKind.NETWORK_CUT),
        ("nothing new\n\n[SILENT]", STREAM_CUT, {}, Origin.CRON, True, ReplyKind.NETWORK_CUT),
        ("[SILENT]", STREAM_CUT, {}, Origin.USER, False, ReplyKind.SILENT),
        # A cut is a stream that ended early: on litellm's OpenAI route a clean close after
        # text reads ``stream_cut``. A whole body that names no finish -- and a stream on a
        # route still ended by the wrapper's made-up ``stop`` -- read ``unknown`` and are
        # whole answers.
        ("partial", "unknown", {}, Origin.USER, True, ReplyKind.TEXT),
        ("partial", "unknown", {}, Origin.USER, False, ReplyKind.TEXT),
        ("partial", STREAM_CUT, {}, Origin.USER, False, ReplyKind.TEXT),
        ("", "stop", {"reasoning_content": "hmm"}, Origin.USER, False, ReplyKind.THINKING_ONLY),
        ("", "stop", {"usage": {"reasoning_tokens": 5}}, Origin.USER, False, ReplyKind.THINKING_ONLY),
        # One reasoning token is thinking; none is not.
        ("", "stop", {"usage": {"reasoning_tokens": 1}}, Origin.USER, False, ReplyKind.THINKING_ONLY),
        ("", "stop", {"usage": {"reasoning_tokens": 0}}, Origin.USER, False, ReplyKind.EMPTY),
        ("", "length", {"truncated": True}, Origin.USER, False, ReplyKind.TRUNCATED),
        ("", "stop", {}, Origin.USER, False, ReplyKind.EMPTY),
        # A refusal outranks the text that came with it: the text is the model's explanation.
        ("I can't help with that", "content_filter", {}, Origin.CRON, True, ReplyKind.REFUSAL),
        # A cut stream needs something to have streamed.
        ("", "unknown", {}, Origin.USER, True, ReplyKind.EMPTY),
        ("", STREAM_CUT, {}, Origin.USER, True, ReplyKind.EMPTY),
        ("<think>hmm</think>", "stop", {}, Origin.USER, False, ReplyKind.THINKING_ONLY),
        (
            "",
            "stop",
            {"thinking_blocks": [{"type": "redacted_thinking", "data": "x"}]},
            Origin.USER,
            False,
            ReplyKind.THINKING_ONLY,
        ),
        # Thinking says why a cut reply is empty, so it is named before the cut.
        ("", "length", {"truncated": True, "reasoning_content": "hmm"}, Origin.USER, False, ReplyKind.THINKING_ONLY),
        # Except at the context window: thinking or not, only a smaller prompt makes room.
        (
            "",
            "length",
            {"truncated": True, "truncation_reason": "context_window", "reasoning_content": "hmm"},
            Origin.USER,
            False,
            ReplyKind.TRUNCATED,
        ),
        # A count the providers' reader does not accept is no evidence of thinking.
        ("", "stop", {"usage": {"reasoning_tokens": "n/a"}}, Origin.USER, False, ReplyKind.EMPTY),
        ("", "stop", {"usage": {"reasoning_tokens": True}}, Origin.USER, False, ReplyKind.EMPTY),
    ],
)
def test_reply_kind(content, finish, extra, origin, streamed, kind):
    assert _kind(content, finish, origin=origin, streamed=streamed, **extra) is kind


def test_a_looped_finish_is_thinking_only_whatever_the_leftover_inline_text():
    """The loop stop's finish is our verdict, not the model's: the unpaired inline
    thought left in the content is the dropped thought, so the reply reads
    thinking-only instead of the text it would otherwise classify as."""
    loop = "Need maybe mention X.\n" * 800
    assert _kind(f"<think>\n{loop}", REASONING_LOOP) is ReplyKind.THINKING_ONLY
    assert _kind("", REASONING_LOOP) is ReplyKind.THINKING_ONLY
    assert _kind("<think>\n" + loop, REASONING_LOOP, prev_had_tool_calls=True) is ReplyKind.THINKING_ONLY


@pytest.mark.parametrize("origin", [Origin.CRON, Origin.HEARTBEAT, Origin.SENTINEL, Origin.SUBAGENT])
def test_reply_kind_reads_a_loose_marker_as_text_on_a_turn_never_taught_it(origin):
    assert _kind("No reply.", origin=origin, taught=False) is ReplyKind.TEXT
    assert _kind("nothing new\n\n[SILENT]", origin=origin, taught=False) is ReplyKind.TEXT
    assert _kind("[SILENT]", origin=origin, taught=False) is ReplyKind.SILENT


def test_an_empty_reply_after_tools_is_its_own_kind():
    assert _kind("", prev_had_tool_calls=True) is ReplyKind.POST_TOOL_EMPTY
    assert _kind("", prev_had_tool_calls=True, reasoning_content="hmm") is ReplyKind.THINKING_ONLY
    assert _kind("", "length", prev_had_tool_calls=True, truncated=True) is ReplyKind.TRUNCATED
    assert _kind("done", prev_had_tool_calls=True) is ReplyKind.TEXT


def test_blank_visible_text_is_no_text():
    response = LLMResponse(content="  \n ")
    assert (
        reply_kind(response, "  \n ", origin=Origin.USER, prev_had_tool_calls=False, streamed=True) is ReplyKind.EMPTY
    )


def _state(**fields) -> RecoveryState:
    return RecoveryState(rungs_used=set(), **fields)


_ON = RecoveryLimits()
_OFF = RecoveryLimits(enabled=False)
_ZERO_OUTPUT = EmptyAttempt(model="m", finish_reason="stop", usage_present=True, zero_output=True)
_PARTIAL = ["The answer is "]
_K = ReplyKind
_A = RecoveryAction
# Every other move open, so a wrong answer cannot hide behind a closed one.
_ROOM = {"fallback_left": True, "next_rung": "high"}


def _row(case, kind, action, *, state=None, limits=_ON, **asked):
    """One table row; the facts the loop supplies default to a prefill-taking provider, a reply whose
    thinking a prefill can re-feed, and nothing left to try."""
    asked = {
        "prefill_supported": True,
        "thinking_to_refeed": True,
        "next_rung": None,
        "fallback_left": False,
        "resend_budget": 3,
        **asked,
    }
    return pytest.param(kind, state or _state(), limits, asked, action, id=case)


_DECIDE_TABLE = [
    # Recovery off: a marker is still silence and a refusal still fails; every other reply completes the turn as it stands.
    _row("off-silent", _K.SILENT, _A.SILENT, limits=_OFF, **_ROOM),
    _row("off-refusal", _K.REFUSAL, _A.FAIL, limits=_OFF, **_ROOM),
    *(
        _row(f"off-{kind.name}", kind, _A.COMPLETE, limits=_OFF, **_ROOM)
        for kind in (_K.TEXT, _K.NETWORK_CUT, _K.THINKING_ONLY, _K.TRUNCATED, _K.POST_TOOL_EMPTY, _K.EMPTY)
    ),
    _row("text", _K.TEXT, _A.COMPLETE),
    _row("silent", _K.SILENT, _A.SILENT),
    # A continuation that came back with nothing delivers what had already streamed.
    *(
        _row(f"parts-{kind.name}", kind, _A.COMPLETE, state=_state(parts=list(_PARTIAL)), **_ROOM)
        for kind in (_K.EMPTY, _K.POST_TOOL_EMPTY, _K.THINKING_ONLY, _K.TRUNCATED)
    ),
    _row("parts-NETWORK_CUT", _K.NETWORK_CUT, _A.CONTINUE, state=_state(parts=list(_PARTIAL), continuations=1)),
    _row("parts-REFUSAL", _K.REFUSAL, _A.FALLBACK, state=_state(parts=list(_PARTIAL)), fallback_left=True),
    _row("refusal-falls-back", _K.REFUSAL, _A.FALLBACK, fallback_left=True),
    _row(
        "refusal-falls-back-once",
        _K.REFUSAL,
        _A.FAIL,
        state=_state(refusal_fell_back=True, fallbacks_used=1),
        fallback_left=True,
    ),
    _row("refusal-without-fallback", _K.REFUSAL, _A.FAIL),
    # What a refusal has spent is its own flag, not the count of fallbacks the turn used for other reasons.
    _row("refusal-after-another-fallback", _K.REFUSAL, _A.FALLBACK, state=_state(fallbacks_used=1), fallback_left=True),
    _row("cut-continues", _K.NETWORK_CUT, _A.CONTINUE, state=_state(continuations=MAX_CONTINUATIONS - 1)),
    _row("cut-spent", _K.NETWORK_CUT, _A.COMPLETE, state=_state(continuations=MAX_CONTINUATIONS), **_ROOM),
    _row("truncated-continues", _K.TRUNCATED, _A.CONTINUE),
    _row("truncated-spent", _K.TRUNCATED, _A.FAIL, state=_state(continuations=MAX_CONTINUATIONS), **_ROOM),
    _row("thinking-prefills", _K.THINKING_ONLY, _A.PREFILL, next_rung="high"),
    _row("thinking-prefills-twice", _K.THINKING_ONLY, _A.PREFILL, state=_state(prefills=1), next_rung="high"),
    _row("thinking-steps-down", _K.THINKING_ONLY, _A.STEP_DOWN, state=_state(prefills=2), **_ROOM),
    # A thought the stream stopped as a loop is dropped, never re-fed: a prefill continues the loop.
    _row("thinking-loop-redirects", _K.THINKING_ONLY, _A.REDIRECT, looping=True, **_ROOM),
    _row(
        "thinking-loop-again-steps-down",
        _K.THINKING_ONLY,
        _A.STEP_DOWN,
        state=_state(redirects=1),
        looping=True,
        **_ROOM,
    ),
    _row("thinking-loop-again-fails", _K.THINKING_ONLY, _A.FAIL, state=_state(redirects=1), looping=True),
    _row(
        "thinking-loop-on-fallback-moves-on",
        _K.THINKING_ONLY,
        _A.FALLBACK,
        state=_state(fallbacks_used=1),
        looping=True,
        **_ROOM,
    ),
    _row("thinking-no-prefill-steps-down", _K.THINKING_ONLY, _A.STEP_DOWN, prefill_supported=False, next_rung="high"),
    _row(
        "thinking-no-prefill-budget-steps-down",
        _K.THINKING_ONLY,
        _A.STEP_DOWN,
        limits=RecoveryLimits(thinking_prefill_max_retries=0),
        next_rung="high",
    ),
    # Thinking known only by its token count (the provider hid the text) gives a prefill nothing to re-feed.
    _row("thinking-count-only-steps-down", _K.THINKING_ONLY, _A.STEP_DOWN, thinking_to_refeed=False, next_rung="high"),
    _row("thinking-count-only-falls-back", _K.THINKING_ONLY, _A.FALLBACK, thinking_to_refeed=False, fallback_left=True),
    _row("thinking-count-only-fails", _K.THINKING_ONLY, _A.FAIL, thinking_to_refeed=False),
    _row("thinking-falls-back", _K.THINKING_ONLY, _A.FALLBACK, state=_state(prefills=2), fallback_left=True),
    _row("thinking-fails", _K.THINKING_ONLY, _A.FAIL, state=_state(prefills=2)),
    # A fallback model is tried once: no prefill, no step-down, no resend on it.
    _row("thinking-on-fallback-moves-on", _K.THINKING_ONLY, _A.FALLBACK, state=_state(fallbacks_used=1), **_ROOM),
    _row(
        "thinking-on-last-fallback-fails", _K.THINKING_ONLY, _A.FAIL, state=_state(fallbacks_used=1), next_rung="high"
    ),
    _row("post-tool-nudges", _K.POST_TOOL_EMPTY, _A.NUDGE),
    _row("post-tool-nudges-on-fallback", _K.POST_TOOL_EMPTY, _A.NUDGE, state=_state(fallbacks_used=1), **_ROOM),
    _row("post-tool-then-resends", _K.POST_TOOL_EMPTY, _A.RETRY, state=_state(nudges=1)),
    _row("post-tool-then-falls-back", _K.POST_TOOL_EMPTY, _A.FALLBACK, state=_state(nudges=1, resends=3), **_ROOM),
    _row("post-tool-then-fails", _K.POST_TOOL_EMPTY, _A.FAIL, state=_state(nudges=1, resends=3)),
    _row("post-tool-then-moves-on", _K.POST_TOOL_EMPTY, _A.FALLBACK, state=_state(nudges=1, fallbacks_used=1), **_ROOM),
    _row(
        "post-tool-no-nudge-budget",
        _K.POST_TOOL_EMPTY,
        _A.RETRY,
        limits=RecoveryLimits(post_tool_empty_max_nudges=0),
    ),
    _row("empty-resends", _K.EMPTY, _A.RETRY),
    _row("empty-resends-a-third-time", _K.EMPTY, _A.RETRY, state=_state(resends=2)),
    _row("empty-falls-back", _K.EMPTY, _A.FALLBACK, state=_state(resends=3), fallback_left=True),
    _row("empty-fails", _K.EMPTY, _A.FAIL, state=_state(resends=3)),
    _row("empty-expensive-resent-once", _K.EMPTY, _A.FAIL, state=_state(resends=1), resend_budget=1),
    _row("empty-no-resend-budget", _K.EMPTY, _A.FALLBACK, resend_budget=0, fallback_left=True),
    # Two zero-output empties of one signature: the resends are skipped, the fallback is not.
    _row(
        "empty-deterministic-skips-resends",
        _K.EMPTY,
        _A.FALLBACK,
        state=_state(resends=1, empty_streak=[_ZERO_OUTPUT, _ZERO_OUTPUT]),
        fallback_left=True,
    ),
    _row(
        "empty-deterministic-fails",
        _K.EMPTY,
        _A.FAIL,
        state=_state(resends=1, empty_streak=[_ZERO_OUTPUT, _ZERO_OUTPUT]),
    ),
    _row("empty-one-zero-output-is-not-deterministic", _K.EMPTY, _A.RETRY, state=_state(empty_streak=[_ZERO_OUTPUT])),
    _row("empty-on-fallback-moves-on", _K.EMPTY, _A.FALLBACK, state=_state(fallbacks_used=1), fallback_left=True),
    _row("empty-on-last-fallback-fails", _K.EMPTY, _A.FAIL, state=_state(fallbacks_used=1)),
]


@pytest.mark.parametrize("kind,state,limits,asked,action", _DECIDE_TABLE)
def test_decide_table(kind, state, limits, asked, action):
    assert decide(kind, state, limits, **asked) is action


@pytest.mark.parametrize(
    "current,used,rung",
    [
        (None, (), "high"),
        (None, ("high",), "low"),
        ("max", (), "high"),
        ("xhigh", (), "high"),
        ("high", (), "low"),
        ("medium", (), "low"),
        ("low", (), None),
        ("minimal", (), None),
        ("bogus", (), None),
        ("high", ("low",), None),
        (None, ("high", "low"), None),
        ("max", ("high",), "low"),
        ("HIGH", (), "low"),
        (" Max ", (), "high"),
    ],
)
def test_next_step_down(current, used, rung):
    assert next_step_down(current, used=used) == rung


def test_a_rung_the_wire_cannot_tell_apart_is_skipped():
    assert next_step_down(None, lambda e: {"effort": "high"} if e in (None, "high") else {"effort": e}) == "low"
    assert next_step_down("max", lambda e: {}) is None


def test_the_step_down_never_leaves_high_and_low():
    wires = (None, lambda effort: {"effort": effort}, lambda effort: {}, lambda effort: {"effort": "low"})
    for current in (*REASONING_EFFORT_LADDER, None, "bogus", "", "HIGH", " Max "):
        for used in ((), ("high",), ("low",), ("high", "low")):
            for wire in wires:
                rung = next_step_down(current, wire, used=used)
                assert rung in {"high", "low", None}, (current, used, rung)
                assert rung not in used, (current, used, rung)


@pytest.mark.production_timing
def test_empty_retry_delay_is_hermes_jittered_backoff():
    assert empty_retry_delay(1, rand=lambda: 0.0) == 5.0 and empty_retry_delay(1, rand=lambda: 1.0) == 7.5
    assert empty_retry_delay(2, rand=lambda: 0.0) == 10.0 and empty_retry_delay(5, rand=lambda: 0.0) == 60.0
    assert empty_retry_delay(9, rand=lambda: 1.0) == 90.0
    assert 60.0 <= empty_retry_delay(10_000) <= 90.0
    assert empty_retry_delay(0, rand=lambda: 0.0) == 5.0


def test_the_backoff_reads_its_bounds_when_called(monkeypatch):
    """The suite shrinks the bounds to a millisecond, which works only while they are read per call."""
    monkeypatch.setattr(recovery, "EMPTY_RETRY_BASE_DELAY_S", 1.0)
    monkeypatch.setattr(recovery, "EMPTY_RETRY_MAX_DELAY_S", 3.0)
    assert [empty_retry_delay(n, rand=lambda: 0.0) for n in (1, 2, 3)] == [1.0, 2.0, 3.0]


def _attempt(model="m", finish="stop", **usage) -> EmptyAttempt:
    usage = {"prompt_tokens": 50_000, "completion_tokens": 0, **usage}
    return EmptyAttempt.of(LLMResponse(content=None, finish_reason=finish, usage=usage), model)


def test_two_zero_output_empties_of_one_signature_are_deterministic():
    zero = _attempt()
    assert zero == EmptyAttempt(model="m", finish_reason="stop", usage_present=True, zero_output=True)
    assert deterministic_empty([zero, _attempt()]) is True
    assert deterministic_empty([zero, _attempt(), _attempt()]) is True
    assert deterministic_empty([]) is False
    assert deterministic_empty([zero]) is False
    # Usage that is no evidence fails open: missing, no prompt counted, no completion reported.
    assert deterministic_empty([zero, EmptyAttempt.of(LLMResponse(content=None), "m")]) is False
    assert deterministic_empty([zero, _attempt(prompt_tokens=0)]) is False
    assert deterministic_empty([zero, _attempt(completion_tokens=None)]) is False
    assert deterministic_empty([zero, _attempt(finish="unknown")]) is False
    assert deterministic_empty([zero, _attempt(model="other")]) is False
    assert deterministic_empty([zero, _attempt(completion_tokens=3)]) is False
    assert deterministic_empty([zero, _attempt(reasoning_tokens=12)]) is False
    # Zero output claimed without usage behind it is no evidence either.
    unproven = EmptyAttempt(model="m", finish_reason="stop", usage_present=False, zero_output=True)
    assert deterministic_empty([zero, unproven]) is False


def test_an_empty_attempt_reads_usage_the_way_the_providers_report_it():
    assert _attempt(completion_tokens="n/a").usage_present is False
    assert _attempt(prompt_tokens=True).usage_present is False
    assert _attempt(prompt_tokens=50_000.0).usage_present is False
    assert _attempt(reasoning_tokens="n/a").zero_output is True
    # An adapter that counts the cache apart (Anthropic) still counts a prompt read wholly from it.
    cached = _attempt(prompt_tokens=0, cache_read_input_tokens=50_000, prompt_tokens_include_cache=False)
    assert cached.usage_present is True and cached.zero_output is True


def test_an_expensive_empty_gets_one_resend():
    def budget(cost=None, **limits):
        usage = {} if cost is None else {"cost_usd": cost}
        return resend_budget(LLMResponse(content=None, usage=usage), RecoveryLimits(**limits))

    assert budget(0.30) == 1
    assert budget(0.25) == 1
    assert budget(0.10) == 3
    assert budget() == 3
    assert budget(0.10, empty_retry_cost_threshold_usd=0.05) == 1
    assert budget(0.30, empty_content_max_retries=0) == 0
    assert budget("0.30") == 3
    assert budget(True) == 3


def test_the_excerpt_keeps_the_first_500_characters():
    excerpt = reasoning_excerpt(LLMResponse(content=None, reasoning_content="x" * 900))
    assert len(excerpt) == REASONING_EXCERPT_MAX + 3 == 503
    assert excerpt == "x" * 500 + "..."
    assert reasoning_excerpt(LLMResponse(content=None, reasoning_content="y" * 500)) == "y" * 500
    assert reasoning_excerpt(LLMResponse(content=None)) == ""
    assert reasoning_excerpt(LLMResponse(content="the answer")) == ""


def test_the_excerpt_reads_the_reasoning_field_then_thinking_blocks_then_inline_tags():
    blocks = [
        {"type": "thinking", "thinking": "from ", "signature": "s"},
        {"type": "redacted_thinking", "data": "zz"},
        {"type": "thinking", "thinking": "blocks"},
    ]
    both = LLMResponse(content="<think>inline</think>", reasoning_content="field", thinking_blocks=blocks)
    assert reasoning_excerpt(both) == "field"
    assert reasoning_excerpt(LLMResponse(content="<think>inline</think>", thinking_blocks=blocks)) == "from blocks"
    inline = LLMResponse(content="<think> inline </think>answer<mm:thinking>more</mm:thinking>")
    assert reasoning_excerpt(inline) == "inline\n\nmore"
    assert reasoning_excerpt(LLMResponse(content="</think>", reasoning_content="  ")) == ""
    assert reasoning_excerpt(LLMResponse(content=None, reasoning_content="\n  hmm \n")) == "hmm"
    assert reasoning_excerpt(LLMResponse(content=None, reasoning_content="  ", thinking_blocks=blocks)) == "from blocks"


def test_the_wording_is_copied_verbatim():
    """Hermes' texts, except where Raven's narrower trigger would make them false (see recovery.py)."""
    assert MAX_CONTINUATIONS == 3
    assert REASONING_EXCERPT_MAX == 500
    assert (
        POST_TOOL_NUDGE
        == "You just executed tool calls but returned an empty response. Please process the tool results above and continue with the task, or give your final answer now."
    )
    assert (
        OUTPUT_LIMIT_CONTINUATION
        == "[System: Your previous response was cut off by the output length limit before it produced any text or tool call, so nothing from it was kept. Keep this response short: answer briefly, or make the tool call the task needs. If a payload you were writing is too large for one response, send it across several smaller calls.]"
    )
    assert (
        NETWORK_CUT_CONTINUATION
        == "[System: The previous response was cut off by a network error mid-stream. Continue exactly where you left off. Do not restart or repeat prior text. Finish the answer directly.]"
    )
    assert (
        EMPTY_REPLY_FAILURE
        == "No reply: the model returned empty content after retries and any fallback models. Try `continue`, switch the model, or check the tool output above."
    )
    assert (
        THINKING_ONLY_FAILURE
        == "The model produced only internal reasoning and no final answer, despite retries. Its last reasoning, which may contain the answer:"
    )
    assert (
        THINKING_ONLY_UNRETRIED_FAILURE
        == "The model produced only internal reasoning and no final answer. Its last reasoning, which may contain the answer:"
    )
    assert (
        TRUNCATED_FAILURE
        == "Processing stopped: the response remained truncated after {n} continuation attempt{s}. Try again."
    )
    assert (
        TRUNCATED_FAILURE.format(n=MAX_CONTINUATIONS, s="s")
        == "Processing stopped: the response remained truncated after 3 continuation attempts. Try again."
    )
    assert (
        TRUNCATED_UNCONTINUED_FAILURE
        == "Processing stopped: the response was cut off at the output length limit, and this turn has no continuation attempts left. Try again."
    )
    assert REFUSAL_FAILURE == "The model declined to respond to this request (a safety refusal, not a Raven failure)."
    assert REFUSAL_EXPLANATION == " The model's explanation: {text}"
    assert REFUSAL_EXPLANATION.format(text="I can't.") == " The model's explanation: I can't."
    assert REFUSAL_NO_EXPLANATION == " The model returned no explanation."
    assert (
        PARTIAL_STREAM_NOTE
        == "No reply: streaming stopped early and only a partial response was recovered. Send `continue` to resume."
    )


# --------------------------------------------------------------------------- #
# loop: each reply kind, through the real adapter                              #
# --------------------------------------------------------------------------- #

_MODEL = "stub"


def _reply(
    content=None,
    *,
    finish="stop",
    reasoning=None,
    prompt=50_000,
    completion=1,
    reasoning_tokens=0,
    cost=None,
    tool_calls=None,
    refusal=None,
):
    """A ``ModelResponse`` as the library builds one.

    The prompt is billed at a size the request cannot be mistaken for a failed
    call by: ``transport_failure`` reads an empty reply whose prompt was billed
    as a handful of tokens as an upstream failure, and the loop would then never
    see the reply this module is about.
    """
    from litellm.types.utils import Choices, CompletionTokensDetailsWrapper, Message, ModelResponse, Usage

    details = CompletionTokensDetailsWrapper(reasoning_tokens=reasoning_tokens) if reasoning_tokens else None
    usage = Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        completion_tokens_details=details,
    )
    if cost is not None:
        usage.cost = cost
    message = Message(content=content, role="assistant", reasoning_content=reasoning, tool_calls=tool_calls)
    if refusal is not None:
        message.refusal = refusal
    return ModelResponse(choices=[Choices(finish_reason=finish, index=0, message=message)], usage=usage)


def _tool_reply(name="list_dir", arguments='{"path": "."}'):
    from litellm.types.utils import ChatCompletionMessageToolCall, Function

    call = ChatCompletionMessageToolCall(id="c1", type="function", function=Function(name=name, arguments=arguments))
    return _reply(finish="tool_calls", tool_calls=[call])


def _served(monkeypatch, replies) -> list[dict]:
    """Answer the adapter's calls from ``replies`` in order.

    Returns the list that gains each call's keyword arguments as it is made, so
    a test reads off what every request carried: the model, the effort, the
    ceiling and the messages. A call past the script fails on the spot.
    """
    queue = list(replies)
    calls: list[dict] = []

    async def acompletion(**kwargs):
        calls.append(copy.deepcopy(kwargs))
        assert queue, f"call {len(calls)} had no scripted reply"
        return queue.pop(0)

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", acompletion)
    return calls


def _litellm_agent(
    workspace: Path,
    *,
    limits: RecoveryLimits | None = None,
    max_tokens: int | None = None,
    max_iterations: int = 10,
    hooks=(),
) -> AgentLoop:
    provider = LiteLLMProvider(api_key=None, default_model=_MODEL)
    if max_tokens is not None:
        provider.generation = dataclasses.replace(provider.generation, max_tokens=max_tokens)
    return _make_agent(workspace, provider, limits, max_iterations=max_iterations, hooks=hooks)


async def _fail(agent: AgentLoop, text: str = "hi", origin: Origin = Origin.USER) -> AnswerlessTurnError:
    """The failure a turn ends in, for a test that reads more than its text."""
    with pytest.raises(AnswerlessTurnError) as failed:
        await agent._process_message(_turn(text, origin), session_key="s1")
    return failed.value


def _efforts(calls: list[dict]) -> list[str | None]:
    return [call.get("reasoning_effort") for call in calls]


def _recorded_sleeps(monkeypatch, timeline: list | None = None, *, module=turn_path) -> list[float]:
    """Make the waits instant and recorded by replacing the selected module's ``asyncio.sleep``.

    A ``timeline``, when given, also gets ``("sleep", seconds)`` in the order the waits happen
    among whatever else it collects.
    """
    slept: list[float] = []

    class _Asyncio:
        """``asyncio`` as the loop module sees it, with only the sleep recorded."""

        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay, *_args, **_kwargs):
            slept.append(delay)
            if timeline is not None:
                timeline.append(("sleep", delay))

    monkeypatch.setattr(module, "asyncio", _Asyncio())
    return slept


_ORIGINS = pytest.mark.parametrize("origin", [Origin.USER, Origin.CRON])


@pytest.mark.asyncio
@_ORIGINS
async def test_a_plain_empty_reply_is_resent_unchanged_then_answers(workspace, monkeypatch, origin):
    calls = _served(monkeypatch, [_reply(""), _reply(""), _reply("the answer")])
    agent = _litellm_agent(workspace)

    out = await agent._process_message(_turn(origin=origin), session_key="s1")

    assert out is not None and out[0] == "the answer"
    assert len(calls) == 3
    # The whole request, not the parts a test thought to compare: messages, model, effort, ceiling.
    assert calls[1] == calls[0] and calls[2] == calls[0]


@pytest.mark.asyncio
@_ORIGINS
async def test_a_plain_empty_reply_fails_after_three_resends_with_hermes_wording(workspace, monkeypatch, origin):
    calls = _served(monkeypatch, [_reply("")] * 4)
    agent = _litellm_agent(workspace)

    failed = await _fail(agent, origin=origin)

    assert len(calls) == 4, "the call and the three resends the budget allows"
    assert str(failed) == EMPTY_REPLY_FAILURE
    assert failed.no_output is True
    assert all(call == calls[0] for call in calls)


@pytest.mark.asyncio
async def test_two_zero_output_empties_stop_the_resends(workspace, monkeypatch):
    """Hermes's guard: two replies that each prove nothing was generated say a third would be the same."""
    calls = _served(monkeypatch, [_reply("", completion=0)] * 4)

    failed = await _fail(_litellm_agent(workspace))

    assert len(calls) == 2
    assert str(failed) == EMPTY_REPLY_FAILURE


@pytest.mark.asyncio
async def test_one_zero_output_empty_does_not_stop_the_resends(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("", completion=0), _reply("", completion=1), _reply("", completion=0)] * 2)

    await _fail(_litellm_agent(workspace))

    assert len(calls) == 4


@pytest.mark.asyncio
async def test_an_expensive_empty_is_resent_once(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("", cost=0.30)] * 4)

    failed = await _fail(_litellm_agent(workspace))

    assert len(calls) == 2
    assert str(failed) == EMPTY_REPLY_FAILURE


@pytest.mark.asyncio
async def test_resends_back_off_between_attempts(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("")] * 4)
    monkeypatch.setattr(turn_path, "empty_retry_delay", lambda n, **_: float(n))
    slept = _recorded_sleeps(monkeypatch)

    await _fail(_litellm_agent(workspace))

    assert len(calls) == 4
    assert slept == [1.0, 2.0, 3.0]


@pytest.mark.asyncio
async def test_an_empty_reply_after_tools_is_nudged_once_with_hermes_words(workspace, monkeypatch):
    calls = _served(monkeypatch, [_tool_reply(), _reply(""), _reply("done")])
    agent = _litellm_agent(workspace)

    out = await agent._process_message(_turn(), session_key="s1")

    assert out is not None and out[0] == "done"
    assert len(calls) == 3
    placeholder, nudge = calls[2]["messages"][-2:]
    assert (placeholder["role"], placeholder["content"]) == ("assistant", "(empty)")
    assert (nudge["role"], nudge["content"]) == ("user", POST_TOOL_NUDGE)
    assert nudge["content"].startswith("You just executed tool calls but returned an empty response.")
    # Scaffolding: neither of the two becomes a display row, but both ride the
    # kept row they followed so the next turn replays them in place.
    stored = agent.sessions.get_or_create("s1").messages
    assert not any(m.get("content") in (POST_TOOL_NUDGE, "(empty)") or m.get("_recovery_synthetic") for m in stored)
    wire = [row for m in stored for row in m.get("wire_after", [])]
    assert [row["content"] for row in wire] == ["(empty)", POST_TOOL_NUDGE]


@pytest.mark.asyncio
async def test_an_empty_reply_after_the_nudge_takes_the_resend_path(workspace, monkeypatch):
    calls = _served(monkeypatch, [_tool_reply(), _reply(""), _reply(""), _reply("done")])

    out = await _litellm_agent(workspace)._process_message(_turn(), session_key="s1")

    assert out is not None and out[0] == "done"
    assert len(calls) == 4
    assert calls[3] == calls[2], "the nudge is spent: the next empty reply is resent as it stood"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turn_effort,expected",
    [
        (None, [None, None, None, "high", "low"]),
        ("max", ["max", "max", "max", "high", "low"]),
        ("medium", ["medium", "medium", "medium", "low"]),
    ],
)
async def test_a_thinking_only_reply_is_prefilled_twice_then_stepped_down(
    workspace, monkeypatch, turn_effort, expected
):
    thought = "let me think about the whole design at length. " * 25
    calls = _served(monkeypatch, [_reply("", reasoning=thought)] * 5)
    agent = _litellm_agent(workspace)
    if turn_effort:
        agent.set_session_policy("s1", reasoning_effort=turn_effort)

    failed = await _fail(agent)

    assert _efforts(calls) == expected
    assert len(calls) == len(expected)
    assert failed.no_output is False
    assert len(str(failed)) <= 200
    assert str(failed).startswith(THINKING_ONLY_FAILURE.partition(" Its last")[0])
    assert failed.full_detail is not None
    assert failed.full_detail.startswith(THINKING_ONLY_FAILURE)
    assert failed.full_detail.endswith(thought.strip()[:500] + "...")


@pytest.mark.asyncio
async def test_a_step_down_request_does_not_end_on_the_prefill(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("", reasoning="hmm, let me think")] * 5)

    await _fail(_litellm_agent(workspace))

    tails = [call["messages"][-1]["role"] for call in calls]
    assert tails == ["user", "assistant", "assistant", "user", "user"]
    assert calls[3]["messages"] == calls[0]["messages"], "the step-down asks the original question again"


@pytest.mark.asyncio
async def test_a_thinking_only_failure_without_reasoning_text_ends_on_its_first_sentence(workspace, monkeypatch):
    """Usage that counts reasoning tokens and a reply that carries no text of it: nothing to quote."""
    _served(monkeypatch, [_reply("", reasoning_tokens=800)] * 5)

    failed = await _fail(_litellm_agent(workspace))

    assert str(failed) == "The model produced only internal reasoning and no final answer, despite retries."
    assert failed.full_detail is None


@pytest.mark.asyncio
async def test_a_thinking_only_reply_known_only_by_its_count_is_stepped_down_at_once(workspace, monkeypatch):
    """OpenAI and Azure hide the reasoning and report only how many tokens it took. A prefill would
    re-feed nothing -- an empty assistant row, billed at full price -- so the effort steps down at once."""
    hidden = _reply("", finish="length", completion=4096, reasoning_tokens=4096)
    calls = _served(monkeypatch, [hidden, hidden, _reply("the answer")])

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(_seed())

    assert final == "the answer" and outcome.status == "completed"
    assert _efforts(calls) == [None, "high", "low"]
    assert [call["messages"][-1]["role"] for call in calls] == ["user"] * 3, "no request ended on a prefill"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param({"content": "<think>\n\n</think>"}, id="empty_think_block"),
        pytest.param({"content": None, "reasoning": " \n", "reasoning_tokens": 300}, id="blank_reasoning"),
    ],
)
async def test_a_thinking_only_reply_with_nothing_in_its_thought_is_stepped_down_at_once(workspace, monkeypatch, reply):
    """An empty think block, or a reasoning field of whitespace, is thinking with nothing in it: a
    prefill would re-feed nothing and be billed in full, so the effort steps down at once."""
    calls = _served(monkeypatch, [_reply(**reply), _reply(**reply), _reply("the answer")])

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(_seed())

    assert final == "the answer" and outcome.status == "completed"
    assert _efforts(calls) == [None, "high", "low"]
    assert [call["messages"][-1]["role"] for call in calls] == ["user"] * 3, "no request ended on a prefill"


@pytest.mark.asyncio
async def test_a_step_down_answer_is_not_cut_like_a_continuation_of_the_thought_it_dropped(workspace, monkeypatch):
    """A prefill after reasoning cut at the ceiling makes the answer that follows it open on the rest
    of that thought, so its head is cut. The step-down drops the prefills, and an answer to the
    original question has no such head."""
    cut_thought = _reply("", reasoning="deciding how to lay out the file", finish="length")
    calls = _served(monkeypatch, [cut_thought] * 3 + [_reply(" lowercase start. Then the rest.")])

    out = await _litellm_agent(workspace)._process_message(_turn(), session_key="s1")

    assert out is not None and out[0] == "lowercase start. Then the rest."
    assert _efforts(calls) == [None, None, None, "high"]


@pytest.mark.asyncio
async def test_the_rungs_a_turn_has_used_are_kept_in_the_set_it_is_given(workspace, monkeypatch):
    """The set is the turn's record of what thinking-only replies have been stepped down to: filled
    by a run, honoured by the next run it is handed to, and never shared by runs that were given none."""
    thinking = _reply("", reasoning="hmm, let me think")
    calls = _served(monkeypatch, [thinking] * 5 + [thinking] * 3 + [thinking] * 5)
    agent = _litellm_agent(workspace)
    used: set[str] = set()

    await agent._run_agent_loop(_seed(), rungs_used=used)
    assert used == {"high", "low"} and _efforts(calls) == [None, None, None, "high", "low"]

    # The same turn run again: both rungs are spent, so after its prefills there is nothing to step down to.
    await agent._run_agent_loop(_seed(), rungs_used=used)
    assert _efforts(calls[5:]) == [None, None, None]

    # A run given no set keeps its own, so nothing leaks from the one before.
    await agent._run_agent_loop(_seed())
    assert _efforts(calls[8:]) == [None, None, None, "high", "low"]


@pytest.mark.asyncio
async def test_a_step_down_that_comes_back_plain_empty_is_resent_at_that_effort(workspace, monkeypatch):
    """An unchanged resend repeats the request the empty call carried, effort included."""
    thinking = _reply("", reasoning="hmm, let me think")
    calls = _served(monkeypatch, [thinking, thinking, thinking, _reply(""), _reply("the answer")])

    out = await _litellm_agent(workspace)._process_message(_turn(), session_key="s1")

    assert out is not None and out[0] == "the answer"
    assert _efforts(calls) == [None, None, None, "high", "high"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,turn_effort",
    [
        pytest.param(lambda: [_reply("")] * 4, None, id="empty_spent"),
        pytest.param(lambda: [_reply("", reasoning="hmm, let me think")] * 5, None, id="thinking_only_unstated"),
        pytest.param(lambda: [_reply("", reasoning="hmm, let me think")] * 3, "low", id="thinking_only_low"),
        pytest.param(lambda: [_reply("", reasoning="hmm, let me think")] * 5, "max", id="thinking_only_max"),
        pytest.param(lambda: [_reply("", finish="length")] * 4, None, id="cut_spent"),
    ],
)
async def test_no_request_asks_minimal(workspace, monkeypatch, script, turn_effort):
    """Codex refuses ``minimal`` with an HTTP 400, so no move recovery makes may ask for it.

    Each script runs a turn to the end of what recovery has to try, and every request it made is read.
    A session that pins ``minimal`` itself still sends it -- that is the user's choice, and none of
    these does.
    """
    replies = script()
    calls = _served(monkeypatch, replies)
    agent = _litellm_agent(workspace)
    if turn_effort:
        agent.set_session_policy("s1", reasoning_effort=turn_effort)

    await _fail(agent)

    assert len(calls) == len(replies), "the turn went through every move recovery had"
    assert "minimal" not in _efforts(calls)


@pytest.mark.asyncio
async def test_no_request_asks_minimal_when_a_head_is_summarized(monkeypatch):
    """The other request whose effort the runtime picks rather than the session: the head summary."""
    calls = _served(monkeypatch, [_reply("Compacted handoff brief. " * 60)])
    head = [{"role": "system", "content": "sys prompt"}, {"role": "user", "content": "the task statement"}]
    for i in range(6):
        call = {"id": f"s{i}", "type": "function", "function": {"name": "no_such_tool", "arguments": "{}"}}
        head.append({"role": "assistant", "content": "", "tool_calls": [call]})
        head.append({"role": "tool", "tool_call_id": f"s{i}", "content": f"seed evidence {i} " * 40})

    _messages, verdict = await shrink.summarize_head(
        head,
        provider=LiteLLMProvider(api_key=None, default_model=_MODEL),
        model=_MODEL,
        window=16_000,
        ceiling=4096,
        cfg=CompactionConfig(enabled=True, reserved_tokens=15_100, preserve_recent_tokens=300),
    )

    assert verdict == "changed" and len(calls) == 1, "a summary was asked for"
    assert "minimal" not in _efforts(calls)


@pytest.mark.asyncio
async def test_a_cut_reply_with_nothing_in_it_is_continued_with_more_room(workspace, monkeypatch):
    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *_a, **_k: 32_768)
    calls = _served(monkeypatch, [_reply("", finish="length")] * 4)
    agent = _litellm_agent(workspace, max_tokens=4096)
    agent.set_session_policy("s1", reasoning_effort="medium")

    failed = await _fail(agent)

    assert [call["max_tokens"] for call in calls] == [4096, 8192, 16384, 32768]
    assert [call["messages"][-1]["content"] for call in calls[1:]] == [OUTPUT_LIMIT_CONTINUATION] * 3
    assert _efforts(calls) == ["medium"] * 4, "there was no reasoning to blame, so the effort is left alone"
    assert str(failed) == TRUNCATED_FAILURE.format(n=3, s="s")
    assert failed.no_output is False


@pytest.mark.asyncio
async def test_context_window_cut_shrinks_prompt_without_doubling_max_tokens(workspace, monkeypatch):
    from raven.agent.loop.recovery import CONTEXT_WINDOW_CONTINUATION, CONTEXT_WINDOW_FAILURE
    from raven.contracts.llm_provider import LLMResponse

    calls: list[dict] = []
    responses = [
        LLMResponse(
            content=None,
            finish_reason="length",
            truncated=True,
            truncation_reason="context_window",
            max_tokens=4096,
        ),
        LLMResponse(content="recovered after shrinking", finish_reason="stop"),
    ]

    class StubProvider:
        default_model = _MODEL
        generation = None

        async def chat_with_retry(self, *, messages, tools=None, model=None, max_tokens=None, **_kwargs):
            calls.append({"messages": list(messages), "max_tokens": max_tokens})
            return responses.pop(0)

    agent = _make_agent(workspace, StubProvider())

    async def fake_shrink(messages, *, pressure, state, model):
        from raven.contracts.harness import ShrinkResult, WindowPressure

        if pressure is WindowPressure.OVERFLOW:
            return ShrinkResult(messages=messages[:1], changed=True)
        return ShrinkResult(messages=messages, changed=False)

    monkeypatch.setattr(agent.harness.memory, "shrink", fake_shrink)

    out = await agent._process_message(_turn("hi"), session_key="s1")

    assert out is not None and out[0] == "recovered after shrinking"
    assert len(calls) == 2
    assert calls[1]["messages"][-1]["content"] == CONTEXT_WINDOW_CONTINUATION
    assert calls[1]["max_tokens"] != 8192

    # When nothing can be shrunk, stop immediately instead of wasting continuation turns.
    calls.clear()
    responses = [
        LLMResponse(
            content=None,
            finish_reason="length",
            truncated=True,
            truncation_reason="context_window",
            max_tokens=4096,
        )
    ] * 4

    async def noop_shrink(messages, *, pressure, state, model):
        from raven.contracts.harness import ShrinkResult

        return ShrinkResult(messages=messages, changed=False)

    monkeypatch.setattr(agent.harness.memory, "shrink", noop_shrink)

    failed = await _run_answerless(agent, "hi")
    assert len(calls) == 1
    assert CONTEXT_WINDOW_FAILURE in failed


class _SwitchToOther(TokenStrategy):
    """A before_llm_call strategy that sends every call to another model."""

    name = "switch_to_other"

    async def before_llm_call(self, messages, tools, model):
        return messages, tools, "other"

    async def after_llm_call(self, response, usage) -> None:
        return None


@pytest.mark.asyncio
async def test_a_context_window_cut_learns_under_the_model_that_answered(workspace):
    """An empty cut at the window is an overflow sample for the model that sent it."""
    from raven.context_engine import headroom

    headroom.reset()
    response = LLMResponse(
        content=None,
        finish_reason="length",
        truncated=True,
        truncation_reason="context_window",
        max_tokens=4096,
    )

    class CutAtTheWindow:
        default_model = "stub"
        generation = None

        async def chat_with_retry(self, *, messages, tools=None, model=None, max_tokens=None, **_kwargs):
            return response

    agent = _make_agent(workspace, CutAtTheWindow())

    with pytest.raises(AnswerlessTurnError):
        await agent._process_message(_turn("hi"), session_key="s1")

    assert headroom.required_headroom("stub") > headroom.DEFAULT_MIN_REPLY_HEADROOM_TOKENS
    headroom.reset()


@pytest.mark.asyncio
async def test_a_context_window_cut_after_a_model_switch_does_not_learn_under_the_held_model(workspace):
    """The empty cut was the call model's refusal; the held window is another model's."""
    from raven.context_engine import headroom

    headroom.reset()
    response = LLMResponse(
        content=None,
        finish_reason="length",
        truncated=True,
        truncation_reason="context_window",
        max_tokens=4096,
    )

    class CutAtTheWindow:
        default_model = "stub"
        generation = None

        async def chat_with_retry(self, *, messages, tools=None, model=None, max_tokens=None, **_kwargs):
            return response

    agent = _make_agent(workspace, CutAtTheWindow(), strategies=StrategyRegistry([_SwitchToOther()]))

    with pytest.raises(AnswerlessTurnError):
        await agent._process_message(_turn("hi"), session_key="s1")

    assert headroom.required_headroom("stub") == 0
    assert headroom.required_headroom("other") == 0
    headroom.reset()


@pytest.mark.asyncio
async def test_a_cut_reply_names_its_cut_once_recovery_is_spent(workspace, monkeypatch):
    """``failure`` is the word a program branches on where ``error`` is the sentence a reader is shown."""
    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *_a, **_k: 32_768)
    _served(monkeypatch, [_reply("", finish="length")] * 4)
    agent = _litellm_agent(workspace, max_tokens=4096)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed())

    assert outcome.status == "error"
    assert outcome.failure == "truncated"


@pytest.mark.asyncio
async def test_a_window_cut_that_cannot_be_shrunk_names_the_cut(workspace, monkeypatch):
    from raven.contracts.harness import ShrinkResult

    class CutAtTheWindow:
        default_model = _MODEL
        generation = None

        async def chat_with_retry(self, *, messages, tools=None, model=None, max_tokens=None, **_kwargs):
            return LLMResponse(
                content=None,
                finish_reason="length",
                truncated=True,
                truncation_reason="context_window",
                max_tokens=4096,
            )

    agent = _make_agent(workspace, CutAtTheWindow())

    async def nothing_to_shrink(messages, *, pressure, state, model):
        return ShrinkResult(messages=messages, changed=False)

    monkeypatch.setattr(agent.harness.memory, "shrink", nothing_to_shrink)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed())

    assert outcome.status == "error"
    assert outcome.failure == "truncated"


@pytest.mark.asyncio
async def test_a_window_cut_that_thought_shrinks_the_prompt_instead_of_refeeding_the_thought(workspace, monkeypatch):
    """Re-feeding the thought, or asking again at a lower effort, sends the same full window back."""
    from raven.agent.loop.recovery import CONTEXT_WINDOW_CONTINUATION
    from raven.contracts.harness import ShrinkResult, WindowPressure
    from raven.contracts.llm_provider import LLMResponse

    calls: list[dict] = []
    pressures: list[WindowPressure] = []
    responses = [
        LLMResponse(
            content=None,
            reasoning_content="a long thought that ran into the window",
            finish_reason="length",
            truncated=True,
            truncation_reason="context_window",
            max_tokens=4096,
        ),
        LLMResponse(content="recovered after shrinking", finish_reason="stop"),
    ]

    class StubProvider:
        default_model = _MODEL
        generation = None

        async def chat_with_retry(self, *, messages, tools=None, model=None, **kwargs):
            calls.append({"messages": list(messages), "reasoning_effort": kwargs.get("reasoning_effort")})
            return responses.pop(0)

    agent = _make_agent(workspace, StubProvider())

    async def fake_shrink(messages, *, pressure, state, model):
        pressures.append(pressure)
        if pressure is WindowPressure.OVERFLOW:
            return ShrinkResult(messages=messages[:1], changed=True)
        return ShrinkResult(messages=messages, changed=False)

    monkeypatch.setattr(agent.harness.memory, "shrink", fake_shrink)

    out = await agent._process_message(_turn("hi"), session_key="s1")

    assert out is not None and out[0] == "recovered after shrinking"
    assert WindowPressure.OVERFLOW in pressures
    assert len(calls) == 2
    assert calls[1]["messages"][-1]["content"] == CONTEXT_WINDOW_CONTINUATION
    assert not any(m.get("reasoning_content") for m in calls[1]["messages"]), "the cut thought is not re-fed"
    assert calls[1]["reasoning_effort"] == calls[0]["reasoning_effort"], "the effort is not stepped down"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("default_limit", "reported_output", "window", "retry_limit"),
    [(24_576, 24_576, None, 49_152), (16_384, 0, None, 32_768), (16_384, 16_384, 30_000, 25_000)],
)
async def test_a_server_limited_reply_retries_with_more_output_room(
    workspace, monkeypatch, stream, default_limit, reported_output, window, retry_limit
):
    calls = []

    async def completion(**kwargs):
        limit = kwargs.get("max_tokens")
        calls.append(limit)
        if (limit or default_limit) <= default_limit:
            reply = _reply("", finish="length", completion=reported_output)
            if not stream:
                return reply
            terminal = _chunk(finish_reason="length")
            terminal.usage = reply.usage
            return _Stream([terminal], received_finish_reason="length")
        return _finished_stream("completed") if stream else _reply("completed")

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", completion)
    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: 64_000)

    sink = _Sink()
    agent = _litellm_agent(workspace)
    if window is not None:
        agent._default_binding = dataclasses.replace(agent._default_binding, configured_window=window)
        monkeypatch.setattr(turn_path, "estimate_prompt_tokens", lambda *args, **kwargs: 5_000)
    final, _, _, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta if stream else None)

    assert outcome.status == "completed" and final == "completed"
    assert calls == [None, retry_limit]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cuts_before_the_tool,attempts",
    [
        pytest.param(1, "2 continuation attempts", id="two_after_the_tool"),
        pytest.param(2, "1 continuation attempt", id="one_after_the_tool"),
    ],
)
async def test_a_truncation_failure_counts_the_continuations_its_answer_had(
    workspace, monkeypatch, cuts_before_the_tool, attempts
):
    """The continuations are a budget for the turn, and a step that ended in a tool call spent some of
    it. The answer that fails after the tool had only what was left, and the failure says that number,
    not the budget's size."""
    cut = _reply("", finish="length")
    _served(monkeypatch, [cut] * cuts_before_the_tool + [_tool_reply()] + [cut] * (4 - cuts_before_the_tool))

    failed = await _fail(_litellm_agent(workspace), "write the report")

    assert str(failed) == f"Processing stopped: the response remained truncated after {attempts}. Try again."


@pytest.mark.asyncio
async def test_a_cut_after_the_turn_spent_its_continuations_says_none_were_left(workspace, monkeypatch):
    """An earlier step spent every continuation the turn had, so the cut after the tool call got none:
    the failure says so, rather than that the response stayed cut after zero attempts."""
    cut = _reply("", finish="length")
    calls = _served(monkeypatch, [cut, cut, cut, _tool_reply(), cut])

    failed = await _fail(_litellm_agent(workspace), "write the report")

    assert len(calls) == 5
    assert str(failed) == (
        "Processing stopped: the response was cut off at the output length limit, "
        "and this turn has no continuation attempts left. Try again."
    )


@pytest.mark.asyncio
async def test_the_output_limit_nudge_does_not_presume_a_tool_call_was_owed(workspace, monkeypatch):
    """The continuation follows a cut that left no text, no reasoning and no tool call, and that says
    nothing about what the turn owed: a plain question reaches it as well as a file write. Wording that
    told such a turn to emit a call would point it at a tool the task never needed, and wording that
    told it to go on from where it left off would point it at text that does not exist."""
    calls = _served(monkeypatch, [_reply("", finish="length")] * 4)

    await _fail(_litellm_agent(workspace), "which year did the timezone database begin")

    delivered = [m for call in calls for m in call["messages"] if m.get("content") == OUTPUT_LIMIT_CONTINUATION]
    assert delivered, "an answer-only turn never reached the continuation"
    text = str(delivered[0]["content"])
    assert "answer" in text, "the continuation offers the answer-only turn no valid recovery"
    assert "tool call" in text, "the continuation no longer names the call recovery"
    assert "left off" not in text and "repeat" not in text, "there is nothing from the cut reply to go on from"


@pytest.mark.asyncio
async def test_a_cut_reply_that_thought_is_stepped_down_not_continued(workspace, monkeypatch):
    """Reasoning behind a cut is the reason for it, so the thinking is what shrinks."""
    calls = _served(monkeypatch, [_reply("", reasoning="thinking, thinking", finish="length")] * 5)

    failed = await _fail(_litellm_agent(workspace))

    assert not any(OUTPUT_LIMIT_CONTINUATION in str(call["messages"]) for call in calls)
    assert _efforts(calls) == [None, None, None, "high", "low"]
    assert str(failed).startswith("The model produced only internal reasoning")


@pytest.mark.asyncio
async def test_a_continuation_never_follows_a_tool_message(workspace, monkeypatch):
    """A bare tool->user pair is a 400 on most APIs, which is why a synthetic assistant sits between them.

    Reached after a tool call with the nudge switched off, so the cut reply is the first thing
    after the tool result and nothing has been appended since.
    """
    calls = _served(monkeypatch, [_tool_reply()] + [_reply("", finish="length")] * 4)
    agent = _litellm_agent(workspace, limits=RecoveryLimits(post_tool_empty_max_nudges=0))

    await _fail(agent, "use the tool")

    checked = 0
    for call in calls:
        roles = [m["role"] for m in call["messages"]]
        for i, message in enumerate(call["messages"]):
            if message.get("content") == OUTPUT_LIMIT_CONTINUATION:
                assert roles[i - 1] == "assistant", roles[max(0, i - 3) : i + 1]
                checked += 1
    assert checked


@pytest.mark.asyncio
async def test_with_recovery_off_an_empty_reply_fails_at_once(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply(""), _reply("never asked")])

    failed = await _fail(_litellm_agent(workspace, limits=RecoveryLimits(enabled=False)))

    assert len(calls) == 1
    assert str(failed) == turn_path._NO_CONTENT_UNRECOVERED
    assert failed.no_output is True


@pytest.mark.asyncio
async def test_an_empty_reply_on_a_model_reached_by_a_refusal_is_not_resent(workspace, monkeypatch):
    """A fallback model gets one try, however it was reached: the resends are the first model's."""
    calls = _served(monkeypatch, [_reply("no", finish="content_filter")] + [_reply("")] * 3)
    agent = _litellm_agent(workspace)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert _models(calls) == [_MODEL, "fb"]
    assert outcome.error == EMPTY_REPLY_FAILURE


@pytest.mark.asyncio
async def test_a_switch_to_a_fallback_is_not_billed_an_iteration(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("")] * 4 + [_reply("fb's answer")])
    agent = _litellm_agent(workspace, max_iterations=1)

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "fb's answer"
    assert outcome.status == "completed"
    assert _models(calls) == [_MODEL] * 4 + ["fb"]


@pytest.mark.asyncio
async def test_a_fallback_after_prefills_is_not_asked_on_an_assistant_row(workspace, monkeypatch):
    """Two prefills, then replies with nothing in them until the resends are spent. The model the
    turn switches to is asked the original question, not the thought the first one left."""
    thinking = _reply("", reasoning="hmm, let me think")
    calls = _served(monkeypatch, [thinking, thinking] + [_reply("")] * 4 + [_reply("fb's answer")])
    agent = _litellm_agent(workspace)

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "fb's answer"
    assert _models(calls) == [_MODEL] * 6 + ["fb"]
    assert calls[5]["messages"][-1]["role"] == "assistant", "the resends before it did end on the prefill"
    assert calls[6]["messages"] == calls[0]["messages"]


@pytest.mark.asyncio
async def test_the_nudge_is_spent_once_a_turn(workspace, monkeypatch):
    """A second step that ends empty after tools is past the one nudge: it is resent as it stood."""
    calls = _served(monkeypatch, [_tool_reply(), _reply(""), _tool_reply(), _reply(""), _reply("done")])

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(_seed())

    assert final == "done"
    assert len(calls) == 5
    assert calls[4] == calls[3]


@pytest.mark.asyncio
async def test_a_reply_that_thought_ends_the_run_of_zero_output_empties(workspace, monkeypatch):
    """Zero output twice running is the guard; a reply with thinking in it between the two is not zero output."""
    calls = _served(
        monkeypatch,
        [
            _reply("", completion=0),
            _reply("", reasoning="hmm, let me think"),
            _reply("", completion=0),
            _reply("the answer"),
        ],
    )

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(_seed())

    assert final == "the answer"
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_with_recovery_off_the_loop_says_the_model_gave_nothing_back(workspace, monkeypatch):
    _served(monkeypatch, [_reply("")])

    final, _used, _messages, outcome = await _litellm_agent(
        workspace, limits=RecoveryLimits(enabled=False)
    )._run_agent_loop(_seed())

    assert final is None
    assert outcome.no_output is True and outcome.error is None


@pytest.mark.asyncio
async def test_a_rung_the_wire_cannot_tell_apart_is_not_asked_for(workspace):
    """On a wire where an unstated effort is already ``high``, asking for ``high`` is the same request again."""

    class _Collapsed(LLMProvider):
        def __init__(self):
            super().__init__(api_key="test")
            self.efforts: list[str | None] = []

        def reasoning_wire_keys(self, model, effort):
            return {"effort": "high" if effort in (None, "high") else effort}

        async def chat(self, messages, tools=None, model=None, reasoning_effort=None, **_kw):
            self.efforts.append(reasoning_effort)
            return LLMResponse(content="", reasoning_content="hmm", finish_reason="stop")

        def get_default_model(self) -> str:
            return "stub"

    provider = _Collapsed()

    await _make_agent(workspace, provider)._run_agent_loop(_seed())

    assert provider.efforts == [None, None, None, "low"]


@pytest.mark.asyncio
async def test_the_wrap_up_after_a_switch_goes_to_the_model_the_turn_is_on(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("")] * 4 + [_tool_reply(), _tool_reply(), _reply("where it got to")])
    agent = _litellm_agent(workspace, max_iterations=2)

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert outcome.status == "interrupted" and final == "where it got to"
    assert _models(calls) == [_MODEL] * 4 + ["fb"] * 3


def _wire_message_tool(agent: AgentLoop) -> list[str]:
    """Point the loop's message tool at a recorder, on this turn's own target, so a send reaches it and counts as the reply."""
    sent: list[str] = []

    async def send(content: str, media: list[str]) -> None:
        sent.append(content)

    message = agent.tools.get("message")
    message.set_context("test", "c1")
    message.set_send_callback(send)
    return sent


_SEND = '{"content": "here is your answer"}'


@pytest.mark.asyncio
async def test_an_empty_reply_after_the_message_tool_sent_ends_the_turn_answered(workspace, monkeypatch):
    """The reader has the answer. The nudge is instant and still asked; the backed-off resends are not."""
    calls = _served(monkeypatch, [_tool_reply("message", _SEND), _reply(""), _reply(""), _reply("never asked")])
    slept = _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    sent = _wire_message_tool(agent)

    out = await agent._process_message(_turn(), session_key="s1")

    assert sent == ["here is your answer"]
    assert out is None, "the message tool answered, so the turn has no reply of its own to send"
    assert len(calls) == 3, "the send, the empty reply, and the reply the nudge asked for"
    assert calls[2]["messages"][-1]["content"] == POST_TOOL_NUDGE
    assert slept == []


@pytest.mark.asyncio
async def test_an_answered_turn_that_ends_on_the_last_iteration_is_not_wrapped_up(workspace, monkeypatch):
    """The wrap-up is for a turn that ran out of budget. This one ended because the reader already has
    its answer, and a summary asked for now would be a second reply and a call nobody needed."""
    calls = _served(
        monkeypatch, [_tool_reply("message", _SEND), _reply(""), _reply(""), _reply("a wrap-up nobody asked for")]
    )
    agent = _litellm_agent(workspace, max_iterations=3)
    _wire_message_tool(agent)

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed())

    assert len(calls) == 3, "the send, the empty reply, and the nudged one: the third iteration is the cap"
    assert final is None and outcome.status == "completed"


@pytest.mark.asyncio
async def test_the_same_script_without_the_send_takes_the_resend_ladder(workspace, monkeypatch):
    """The control: the message tool was never wired, so it sent nothing, and the empty replies are the turn's to recover."""
    calls = _served(monkeypatch, [_tool_reply("message", _SEND)] + [_reply("")] * 5 + [_reply("never asked")])
    slept = _recorded_sleeps(monkeypatch)

    failed = await _fail(_litellm_agent(workspace))

    assert str(failed) == EMPTY_REPLY_FAILURE
    assert len(calls) == 6, "the call that sent nothing, the nudge, and three resends"
    assert len(slept) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,fallbacks,asked",
    [
        pytest.param(lambda: [_reply("", reasoning="hmm, let me think")] * 5, [], 4, id="step_down"),
        pytest.param(lambda: [_reply("no", finish="content_filter"), _reply("fb's answer")], ["fb"], 2, id="fallback"),
        pytest.param(lambda: [_reply("", finish="length")] * 6, [], 5, id="failure"),
    ],
)
async def test_the_paid_moves_and_the_failure_give_way_once_the_message_tool_sent(
    workspace, monkeypatch, script, fallbacks, asked
):
    """A step-down and a fallback are re-asks behind a backoff, and a failure is a verdict on a turn the
    reader already has an answer to. The instant moves before them still run: two prefills, three continuations."""
    calls = _served(monkeypatch, [_tool_reply("message", _SEND), *script()])
    slept = _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    _wire_message_tool(agent)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=fallbacks)

    assert outcome.status == "completed" and outcome.error is None
    assert len(calls) == asked
    assert _models(calls) == [_MODEL] * asked and _efforts(calls) == [None] * asked
    assert slept == []


@pytest.mark.asyncio
async def test_a_failure_on_the_last_iteration_is_not_wrapped_up(workspace, monkeypatch):
    """Two prefills and two step-downs take the three iterations there are. The turn that
    fails on the third has nothing to wrap up: a wrap-up would answer for a model that never did."""
    calls = _served(monkeypatch, [_reply("", reasoning="hmm, let me think")] * 6)
    agent = _litellm_agent(workspace, max_iterations=3)

    final, _used, _messages, outcome = await agent._run_agent_loop([{"role": "user", "content": "hi"}])

    assert len(calls) == 5
    assert outcome.status == "error"
    assert final == outcome.error and final.startswith("The model produced only internal reasoning")


@pytest.mark.asyncio
async def test_a_tool_call_ends_the_run_of_zero_output_empties(workspace, monkeypatch):
    """The guard reads consecutive replies. One that did something in between is a different
    run, and the empty reply after it is the first of its own."""
    calls = _served(
        monkeypatch,
        [_reply("", completion=0), _tool_reply(), _reply("", completion=0), _reply("the answer")],
    )
    agent = _litellm_agent(workspace, limits=RecoveryLimits(post_tool_empty_max_nudges=0))

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed())

    assert final == "the answer"
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_a_resend_on_the_last_iteration_is_not_wrapped_up(workspace, monkeypatch):
    """A resend is the same step asked again: it must not use up the iteration that would deliver its answer.

    The wrap-up is told apart by what it is not: a turn that ends ``interrupted``, asking
    with the tools withheld and one more instruction than the call it follows.
    """
    calls = _served(monkeypatch, [_reply(""), _reply("ok")])
    agent = _litellm_agent(workspace, max_iterations=1)

    final, _used, _messages, outcome = await agent._run_agent_loop([{"role": "user", "content": "hi"}])

    assert final == "ok"
    assert outcome.status == "completed"
    assert len(calls) == 2 and calls[1] == calls[0]


def _seed(text: str = "hi") -> list[dict]:
    return [{"role": "user", "content": text}]


def _models(calls: list[dict]) -> list[str]:
    return [call["model"] for call in calls]


class _Stream:
    """A stand-in for LiteLLM's stream wrapper over scripted chunks.

    ``received_finish_reason`` is what the wrapper kept of the finish the upstream
    sent: None for a stream that closed without one, which is how the provider
    tells a ``stop`` the library made up from a real one.
    """

    def __init__(self, chunks, received_finish_reason=None):
        self._chunks = iter(chunks)
        self.received_finish_reason = received_finish_reason

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration from None

    async def aclose(self):
        return None


def _chunk(content=None, finish_reason=None):
    delta = SimpleNamespace(content=content, tool_calls=None, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], usage=None)


def _finished_stream(*texts: str) -> _Stream:
    """A stream that ends the way the upstream meant it to: the text, then its own ``stop``."""
    return _Stream([*(_chunk(text) for text in texts), _chunk(finish_reason="stop")], received_finish_reason="stop")


class _Sink:
    """The turn's delta and notice outlets, collecting what reaches them."""

    def __init__(self, timeline: list | None = None) -> None:
        self.text: list[str] = []
        self.notices: list[tuple[object, str]] = []
        self._timeline = timeline

    async def delta(self, text: str) -> None:
        self.text.append(text)

    async def notice(self, kind, detail: str) -> None:
        self.notices.append((kind, detail))
        if self._timeline is not None:
            self._timeline.append(("notice", detail))


def _thought_chunk(text):
    delta = SimpleNamespace(content=None, tool_calls=None, reasoning_content=text)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


@pytest.mark.asyncio
async def test_a_looping_thought_is_dropped_and_the_step_asked_again_with_a_note(workspace, monkeypatch):
    """Measured on one turn: a thought repeating one line ran to the 32768-token ceiling four times, twice
    re-fed and continued. The stream stops it, and the loop asks the step again without it."""
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))
    looping = _Stream(
        [*(_thought_chunk(loop[i : i + 200]) for i in range(0, len(loop), 200)), _chunk(finish_reason="length")],
        received_finish_reason="length",
    )
    calls = _served(monkeypatch, [looping, _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "the answer" and outcome.status == "completed"
    assert next(looping._chunks, None) is not None, "the looping stream was stopped before its end"
    assert len(calls) == 2
    placeholder, note = calls[1]["messages"][-2:]
    assert (placeholder["role"], placeholder["content"]) == ("assistant", "(empty)")
    assert (note["role"], note["content"]) == ("user", LOOP_REDIRECT_NOTE)
    assert "shattered.io" not in str(calls[1]["messages"]), "the looping thought was carried into the re-ask"


@pytest.mark.asyncio
async def test_an_inline_looping_thought_is_dropped_and_the_step_asked_again_with_a_note(workspace, monkeypatch):
    """The same loop stop for a model that thinks inline: the `<think>` half it
    streamed before the stop must not read as the answer (an unpaired block
    survives the strip), so the loop redirect asks the step again without it."""
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))
    body = "<think>\n" + loop
    looping = _Stream(
        [*(_chunk(body[i : i + 200]) for i in range(0, len(body), 200)), _chunk(finish_reason="length")],
        received_finish_reason="length",
    )
    calls = _served(monkeypatch, [looping, _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "the answer" and outcome.status == "completed"
    assert next(looping._chunks, None) is not None, "the looping stream was stopped before its end"
    assert len(calls) == 2
    placeholder, note = calls[1]["messages"][-2:]
    assert (placeholder["role"], placeholder["content"]) == ("assistant", "(empty)")
    assert (note["role"], note["content"]) == ("user", LOOP_REDIRECT_NOTE)
    assert "shattered.io" not in str(calls[1]["messages"]), "the looping thought was carried into the re-ask"


@pytest.mark.asyncio
async def test_a_thought_that_loops_in_the_next_step_gets_its_own_redirect(workspace, monkeypatch):
    """The redirect note is owed per step, not once per turn: a tool call round ends the step
    that spent it, and a thought that loops in the next step is asked again with the note at
    the effort it had, not pushed down a rung it did not need."""
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))

    def _looping() -> _Stream:
        return _Stream(
            [*(_thought_chunk(loop[i : i + 200]) for i in range(0, len(loop), 200)), _chunk(finish_reason="length")],
            received_finish_reason="length",
        )

    def _calling() -> _Stream:
        return _Stream(
            [_call_chunk("web_search", '{"query": "q"}'), _chunk(finish_reason="tool_calls")],
            received_finish_reason="tool_calls",
        )

    calls = _served(monkeypatch, [_looping(), _calling(), _looping(), _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert search.queries == ["q"], "the tool round between the two steps never ran"
    assert final == "the answer" and outcome.status == "completed"
    assert len(calls) == 4
    placeholder, note = calls[3]["messages"][-2:]
    assert (placeholder["role"], placeholder["content"]) == ("assistant", "(empty)")
    assert (note["role"], note["content"]) == ("user", LOOP_REDIRECT_NOTE)
    assert _efforts(calls)[3] == _efforts(calls)[0], "the second step's loop lowered the reasoning effort"


@pytest.mark.asyncio
async def test_a_hook_rollback_does_not_refund_the_steps_redirect(workspace, monkeypatch):
    """A tool-call proposal a hook sends back ran no tools, so the step did not end: a
    thought that loops again is stepped down instead of redirecting a second time."""
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))

    def _looping() -> _Stream:
        return _Stream(
            [*(_thought_chunk(loop[i : i + 200]) for i in range(0, len(loop), 200)), _chunk(finish_reason="length")],
            received_finish_reason="length",
        )

    def _calling() -> _Stream:
        return _Stream(
            [_call_chunk("web_search", '{"query": "q"}'), _chunk(finish_reason="tool_calls")],
            received_finish_reason="tool_calls",
        )

    calls = _served(monkeypatch, [_looping(), _calling(), _looping(), _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, hooks=[_RollsBackTheFirstCall()])
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert search.queries == [], "the rolled-back proposal's call ran"
    assert final == "the answer" and outcome.status == "completed"
    assert len(calls) == 4
    notes = [sum(m.get("content") == LOOP_REDIRECT_NOTE for m in call["messages"]) for call in calls]
    assert notes == [0, 1, 1, 1], "the rolled-back tool call refunded the redirect"
    assert _efforts(calls) == [None, None, None, "high"]


@pytest.mark.asyncio
async def test_a_second_loop_in_the_same_step_steps_down_instead_of_redirecting(workspace, monkeypatch):
    """A step gets one redirect note: after it, the next loop steps the effort down to
    high and then low without adding another note."""
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))

    def _looping() -> _Stream:
        return _Stream(
            [*(_thought_chunk(loop[i : i + 200]) for i in range(0, len(loop), 200)), _chunk(finish_reason="length")],
            received_finish_reason="length",
        )

    calls = _served(monkeypatch, [_looping(), _looping(), _looping(), _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "the answer" and outcome.status == "completed"
    assert len(calls) == 4
    notes = [sum(m.get("content") == LOOP_REDIRECT_NOTE for m in call["messages"]) for call in calls]
    assert notes == [0, 1, 1, 1], "a loop in the same step added a second redirect note"
    assert _efforts(calls) == [None, None, "high", "low"]


def _streamed(calls: list[dict]) -> list[bool]:
    """Which of the adapter's calls asked for a stream."""
    return [bool(call.get("stream")) for call in calls]


@pytest.mark.asyncio
async def test_the_first_resend_of_an_empty_streamed_reply_goes_out_unstreamed(workspace, monkeypatch):
    """A stream can come back empty where the plain call would not -- a refusal the stream wrapper
    dropped, a gateway whose streams fail -- so the first resend asks without streaming. What it
    answers reaches the reader once, in the step a streamed resend would have opened: the thought
    through the reasoning sink, then the words through the delta sink."""
    calls = _served(monkeypatch, [_empty_finish(), _reply("the answer", reasoning="hmm")])
    _recorded_sleeps(monkeypatch)
    timeline: list[tuple[str, object]] = []

    async def delta(text: str) -> None:
        timeline.append(("delta", text))

    async def thought(text: str) -> None:
        timeline.append(("thought", text))

    async def step(_index: int) -> None:
        timeline.append(("step", None))

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=delta, on_reasoning_delta=thought, on_episode_start=step
    )

    assert _streamed(calls) == [True, False]
    assert final == "the answer" and outcome.status == "completed"
    assert timeline == [("step", None), ("step", None), ("thought", "hmm"), ("delta", "the answer")]
    assert messages[-1]["content"] == "the answer"


class _HoldsDrafts(AgentHook):
    """Declares it may send a response back, so the loop holds drafts; never does."""

    rolls_back_iterations = True

    @property
    def name(self) -> str:
        return "holding_probe"


class _Search(Tool):
    name = "web_search"
    description = "search"
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}}

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def execute(self, **kwargs):
        self.queries.append(kwargs["query"])
        return "results"


@pytest.mark.asyncio
async def test_an_unstreamed_resend_that_writes_its_call_as_text_shows_its_words_once(workspace, monkeypatch):
    """The unstreamed resend reaches a held draft only once the whole reply is in, so the words
    around a call written as text go to the reader once, with the thought left out."""
    block = (
        "<use_mcp_tool>\n<server_name>s</server_name>\n<tool_name>web_search</tool_name>\n"
        '<arguments>\n{"query": "q"}\n</arguments>\n</use_mcp_tool>'
    )
    _served(
        monkeypatch,
        [
            _empty_finish(),
            _reply("<think>secret plan</think>\nSearching first.\n" + block),
            _finished_stream("the answer"),
        ],
    )
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, hooks=[_HoldsDrafts()])
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert search.queries == ["q"], "the block was never read as a call, so this proves nothing"
    shown = "".join(sink.text)
    assert shown.count("Searching first.") == 1, shown
    assert "secret plan" not in shown and "use_mcp_tool" not in shown
    assert final == "the answer"


@pytest.mark.asyncio
async def test_a_looping_inline_thought_does_not_recover_its_text_tool_call(workspace, monkeypatch):
    """A looping inline thought that holds a valid text-form tool block is dropped as thought;
    the text tool-call reader does not turn the dropped thought into a call."""
    block = (
        "<use_mcp_tool>\n<server_name>s</server_name>\n<tool_name>web_search</tool_name>\n"
        '<arguments>\n{"query": "q"}\n</arguments>\n</use_mcp_tool>'
    )
    loop = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))
    body = "<think>\n" + block + "\n" + loop
    looping = _Stream(
        [*(_chunk(body[i : i + 200]) for i in range(0, len(body), 200)), _chunk(finish_reason="length")],
        received_finish_reason="length",
    )
    calls = _served(monkeypatch, [looping, _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert final == "the answer" and outcome.status == "completed"
    assert search.queries == [], "the dropped thought's block was run as a call"
    assert len(calls) == 2
    placeholder, note = calls[1]["messages"][-2:]
    assert (placeholder["role"], placeholder["content"]) == ("assistant", "(empty)")
    assert (note["role"], note["content"]) == ("user", LOOP_REDIRECT_NOTE)
    assert "shattered.io" not in str(calls[1]["messages"]), "the looping thought was carried into the re-ask"


class _ReplacesHeld(_HoldsDrafts):
    """Ends the turn on a reply of its own in place of the one the model wrote."""

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(short_circuit_result="the **answer**")


@pytest.mark.asyncio
async def test_a_reply_a_hook_replaced_reaches_the_reader_as_replaced(workspace, monkeypatch):
    """A streamed turn sends no closing text, so the held draft is all the reader gets: it carries
    the reply the turn keeps, not the one the hook replaced."""
    _served(monkeypatch, [_finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, messages, _outcome = await _litellm_agent(workspace, hooks=[_ReplacesHeld()])._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "the **answer**" and messages[-1]["content"] == "the **answer**"
    assert "".join(sink.text) == "the **answer**"


class _ReplacesWithLowerHead(_HoldsDrafts):
    """Ends the turn on a reply whose first sentence the continuation cut would take for a fragment."""

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(short_circuit_result="and so it ends. The replaced answer.")


@pytest.mark.asyncio
async def test_a_reply_a_hook_replaced_after_a_cut_thought_reaches_the_reader_whole(workspace, monkeypatch):
    """The step after a thought cut at the ceiling holds its draft with the head cut armed, because the
    model continues mid-sentence. A hook's own reply is not that continuation: it reaches the reader
    whole, as the turn files it."""
    cut = _Stream(
        [_thought_chunk("weighing the two sources"), _chunk(finish_reason="length")], received_finish_reason="length"
    )
    calls = _served(monkeypatch, [cut, _finished_stream("the answer")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, messages, _outcome = await _litellm_agent(
        workspace, hooks=[_ReplacesWithLowerHead()]
    )._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert len(calls) == 2, "the cut thought was never continued, so no head cut was armed"
    assert final == "and so it ends. The replaced answer." == messages[-1]["content"]
    assert "".join(sink.text) == final


def _call_chunk(name: str = "web_search", arguments: str = '{"query": "q"}'):
    function = SimpleNamespace(name=name, arguments=arguments)
    call = SimpleNamespace(index=0, id="c1", type="function", function=function)
    delta = SimpleNamespace(content=None, tool_calls=[call], reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


def _said_then_called(words: str = "Let me ask you first.") -> _Stream:
    """A streamed step that says something, then calls a tool."""
    return _Stream(
        [_chunk(words), _call_chunk(), _chunk(finish_reason="tool_calls")], received_finish_reason="tool_calls"
    )


_HANDOFF = "Which period do you mean?"


class _HandsBackBeforeTools(_HoldsDrafts):
    """Ends the turn on a reply of its own instead of running the step's calls."""

    async def before_execute_tools(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(short_circuit_result=_HANDOFF)


class _HandsBackAfterTools(_HoldsDrafts):
    """Ends the turn on a reply of its own once the step's calls have run."""

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        if ctx.response is not None and ctx.response.tool_calls:
            return HookDecision(short_circuit_result=_HANDOFF)
        return HookDecision()


class _HandsBackWithoutHolding(AgentHook):
    """Replaces a step before its calls run, without declaring it may send one back."""

    @property
    def name(self) -> str:
        return "handing_back_probe"

    async def before_execute_tools(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(short_circuit_result=_HANDOFF)


@pytest.mark.asyncio
async def test_a_step_a_hook_replaced_before_its_calls_reaches_the_reader_as_replaced(workspace, monkeypatch):
    """The words beside a call are held until the hooks have read the call, so a hook that ends the
    turn there replaces them for the reader as it does for the turn's record."""
    _served(monkeypatch, [_said_then_called()])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, hooks=[_HandsBackBeforeTools()])
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, messages, _outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert search.queries == [], "the replaced step's call ran"
    assert final == _HANDOFF == messages[-1]["content"]
    assert "".join(sink.text) == _HANDOFF


@pytest.mark.asyncio
async def test_a_step_a_hook_replaced_after_its_calls_reaches_the_reader_after_its_words(workspace, monkeypatch):
    """Once the calls have run, the words beside them are the reader's and the record's both, so the
    hook's reply follows them as a reply of its own."""
    _served(monkeypatch, [_said_then_called()])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, hooks=[_HandsBackAfterTools()])
    search = _Search()
    agent.tools.register(search)
    sink = _Sink()

    final, _used, messages, _outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert search.queries == ["q"]
    assert final == _HANDOFF == messages[-1]["content"]
    assert "".join(sink.text) == "Let me ask you first.\n\n" + _HANDOFF


@pytest.mark.asyncio
async def test_a_step_replaced_by_a_hook_that_holds_nothing_still_reaches_the_reader(workspace, monkeypatch):
    """With no hook declaring it may send a step back, the words beside a call are not held and have
    already streamed; the reply that replaced the step follows them rather than going missing."""
    _served(monkeypatch, [_said_then_called()])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, hooks=[_HandsBackWithoutHolding()])
    agent.tools.register(_Search())
    sink = _Sink()

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert final == _HANDOFF
    assert "".join(sink.text) == "Let me ask you first.\n\n" + _HANDOFF


class _RollsBackTheFirstCall(_HoldsDrafts):
    """Sends the first step that calls a tool back before its call runs."""

    def __init__(self) -> None:
        self.sent_back = False

    async def before_execute_tools(self, ctx):
        from raven.agent.hook import HookDecision

        if self.sent_back:
            return HookDecision()
        self.sent_back = True
        return HookDecision(rollback=True)


@pytest.mark.asyncio
async def test_a_step_a_hook_sent_back_before_its_calls_takes_its_held_words_with_it(workspace, monkeypatch):
    """The words of a step a hook sends back before its calls run are held until the hook has read
    them, so they go with the step: the reader ends with the reply the turn keeps, here not even the
    held start of the cut answer that step continued."""
    _served(monkeypatch, [_DyingStream("[SIL"), _tool_stream(), _finished_stream("done")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, _outcome = await _litellm_agent(
        workspace, hooks=[_RollsBackTheFirstCall()]
    )._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert final == "done"
    assert "".join(sink.text) == final


def test_a_call_the_stream_stopped_for_looping_books_its_counts_as_unknown():
    """A looping thought is stopped by closing the stream, before the upstream's usage frame
    arrives, so what the call read and wrote is unknown: booked as missing, not as a zero."""
    from raven.providers.reasoning_loop import REASONING_LOOP

    stopped = LLMResponse(content="", finish_reason=REASONING_LOOP, usage={}, reasoning_content="loop")
    answered_without_usage = LLMResponse(content="hi", finish_reason="stop", usage={})

    snapshot = AgentLoop._build_usage_snapshot(stopped, "stub", "s1")
    assert (snapshot.input_tokens, snapshot.output_tokens, snapshot.cost_usd) == (None, None, None)
    unchanged = AgentLoop._build_usage_snapshot(answered_without_usage, "stub", "s1")
    assert (unchanged.input_tokens, unchanged.output_tokens) == (0, 0)


@pytest.mark.asyncio
async def test_the_unstreamed_resend_leaves_the_model_switch_to_the_loop(workspace, monkeypatch):
    """The provider's own chain walks the fallbacks on an error; the streamed turn's switch is the loop's,
    which knows the model it is on. The unstreamed resend hands the provider no chain to walk."""
    _served(monkeypatch, [_empty_finish(), _reply("the answer")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    chains: list[list[str] | None] = []
    real = agent.provider.chat_with_retry

    async def chat_with_retry(*args, **kwargs):
        chains.append(kwargs.get("fallback_models"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(agent.provider, "chat_with_retry", chat_with_retry)

    final, _used, _messages, _outcome = await agent._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta, fallback_models=["fb"]
    )

    assert final == "the answer"
    assert chains == [[]]


@pytest.mark.asyncio
async def test_an_unstreamed_resend_that_fails_shows_the_reader_none_of_its_error(workspace, monkeypatch):
    """A failed call's content is the account of the failure, not a reply: nothing of it is replayed
    through the reader's sinks, and the turn goes on as an error does."""
    _served(monkeypatch, [_empty_finish()])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace, limits=RecoveryLimits(llm_error_retry_delays=()))
    failure = "Error calling LLM (auth): the key was refused"

    async def chat_with_retry(*_args, **_kwargs):
        return LLMResponse(
            content=failure,
            finish_reason="error",
            error_classification=ErrorClassification("auth", retryable=False, should_fallback=False),
        )

    monkeypatch.setattr(agent.provider, "chat_with_retry", chat_with_retry)
    sink = _Sink()

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert outcome.status == "error" and outcome.error
    assert outcome.failure == "auth"
    assert sink.text == []


@pytest.mark.asyncio
async def test_an_unstreamed_resend_on_a_streamed_turn_is_streamed_once_and_not_sent_again(workspace, monkeypatch):
    """``run_turn`` sends a closing Text only when nothing streamed, so the words the unstreamed resend
    answered with go out once, as a delta, and no Text follows them."""
    from raven.spine.events import StreamDelta, Text

    _served(monkeypatch, [_empty_finish(), _reply("the answer")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)

    async def _noop(**_kw) -> None:
        return None

    agent._start_executor = _noop
    agent._connect_mcp = _noop
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    await agent.run_turn(_turn("anything?"), emit, lambda: [])

    assert [e.delta for e in events if isinstance(e, StreamDelta)] == ["the answer"]
    assert not any(isinstance(e, Text) for e in events)


@pytest.mark.asyncio
async def test_a_marker_on_the_unstreamed_resend_ends_a_persons_turn_silent(workspace, monkeypatch):
    _served(monkeypatch, [_empty_finish(), _reply("[SILENT]")])
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.USER
    )

    assert final == "[SILENT]" and outcome.silent is True
    assert messages[-1].get("_silent") is True
    assert sink.text == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,streamed,final",
    [
        pytest.param(
            lambda: [_empty_finish(), _reply(""), _empty_finish(), _finished_stream("the answer")],
            [True, False, True, True],
            "the answer",
            id="later_resends_stream_again",
        ),
        pytest.param(
            lambda: [_empty_finish(), _tool_reply(), _finished_stream("done")],
            [True, False, True],
            "done",
            id="a_tool_call_on_the_unstreamed_resend_runs",
        ),
        pytest.param(
            lambda: [_a_streamed_thought(), _finished_stream("the answer")],
            [True, True],
            "the answer",
            id="a_thinking_only_reply_is_not_resent_unstreamed",
        ),
        pytest.param(
            # The first empty after tools is nudged; the second, its nudge spent, is resent as it was.
            lambda: [_tool_stream(), _empty_finish(), _tool_stream(), _empty_finish(), _finished_stream("done")],
            [True, True, True, True, True],
            "done",
            id="an_empty_reply_after_tools_is_resent_streamed",
        ),
    ],
)
async def test_only_the_first_resend_of_an_empty_reply_goes_out_unstreamed(
    workspace, monkeypatch, script, streamed, final
):
    calls = _served(monkeypatch, script())
    _recorded_sleeps(monkeypatch)

    out, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta
    )

    assert _streamed(calls) == streamed
    assert out == final


def _a_streamed_thought() -> _Stream:
    """A streamed reply that only thought: stepped down or prefilled, never resent as an empty one."""
    return _finished_stream("<think>hmm</think>")


@pytest.mark.asyncio
async def test_a_resend_says_when_it_waits(workspace, monkeypatch):
    """One notice per backoff, each ahead of its wait: the status is for the seconds it names."""
    _served(monkeypatch, [_reply(""), _reply(""), _reply("the answer")])
    timeline: list = []
    _recorded_sleeps(monkeypatch, timeline)
    sink = _Sink(timeline)

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(_seed(), on_notice=sink.notice)

    assert final == "the answer"
    assert sink.notices == [(NoticeKind.LLM_RETRY, "empty_reply")] * 2
    assert [step[0] for step in timeline] == ["notice", "sleep", "notice", "sleep"]


@pytest.mark.asyncio
async def test_a_step_down_says_when_it_waits(workspace, monkeypatch):
    """The prefills before it are instant and announce nothing; the step-down is the wait."""
    _served(monkeypatch, [_reply("", reasoning="hmm, let me think")] * 3 + [_reply("the answer")])
    timeline: list = []
    _recorded_sleeps(monkeypatch, timeline)
    sink = _Sink(timeline)

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(_seed(), on_notice=sink.notice)

    assert final == "the answer"
    assert sink.notices == [(NoticeKind.LLM_RETRY, "thinking_only")]
    assert [step[0] for step in timeline] == ["notice", "sleep"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,fallbacks",
    [
        pytest.param(lambda: [_reply("the answer")], [], id="answers_at_once"),
        pytest.param(lambda: [_tool_reply(), _reply(""), _reply("the answer")], [], id="nudged"),
        pytest.param(lambda: [_reply("", reasoning="hmm, let me think"), _reply("the answer")], [], id="prefilled"),
        pytest.param(lambda: [_reply("no", finish="content_filter"), _reply("the answer")], ["fb"], id="fell_back"),
        pytest.param(lambda: [_reply("", finish="length"), _reply("the answer")], [], id="continued"),
    ],
)
async def test_a_turn_that_does_not_wait_announces_nothing(workspace, monkeypatch, script, fallbacks):
    _served(monkeypatch, script())
    sink = _Sink()

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), fallback_models=fallbacks, on_notice=sink.notice
    )

    assert final == "the answer"
    assert sink.notices == []


@pytest.mark.asyncio
async def test_a_wedged_notice_outlet_does_not_park_a_resend(workspace, monkeypatch):
    """The notice is a status hint, staged like the ladder's: an outlet that never returns costs the hint, not the turn."""
    _served(monkeypatch, [_reply(""), _reply("the answer")])
    agent = _litellm_agent(workspace)
    agent.provider.generation = dataclasses.replace(agent.provider.generation, first_byte_timeout=0.05)

    async def wedged(kind, detail: str) -> None:
        await asyncio.sleep(30)

    final, _used, _messages, _outcome = await asyncio.wait_for(
        agent._run_agent_loop(_seed(), on_notice=wedged), timeout=10
    )

    assert final == "the answer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(lambda: _reply("I can't help with that", finish="content_filter"), id="content_filter"),
        pytest.param(lambda: _reply(None, refusal="I can't help with that"), id="refusal_field"),
    ],
)
async def test_a_refusal_is_not_retried_and_fails_with_the_explanation(workspace, monkeypatch, reply):
    calls = _served(monkeypatch, [reply(), _reply("never asked")])

    failed = await _fail(_litellm_agent(workspace))

    assert len(calls) == 1
    assert str(failed) == REFUSAL_FAILURE + " The model's explanation: I can't help with that"
    assert failed.no_output is False


@pytest.mark.asyncio
async def test_a_refusal_that_explains_nothing_says_so(workspace, monkeypatch):
    _served(monkeypatch, [_reply("", finish="content_filter")])

    failed = await _fail(_litellm_agent(workspace))

    assert str(failed) == REFUSAL_FAILURE + REFUSAL_NO_EXPLANATION


@pytest.mark.asyncio
async def test_a_refusal_with_no_text_quotes_its_reasoning_as_the_explanation(workspace, monkeypatch):
    """A filter can end a reply before any text, after the model reasoned about the request. That
    reasoning is the only account of the refusal there is, so the failure quotes it rather than
    saying the model gave no explanation."""
    thought = "This asks for something the policy does not allow, so I should decline."
    _served(monkeypatch, [_reply(None, finish="content_filter", reasoning=thought)])

    failed = await _fail(_litellm_agent(workspace))

    assert str(failed) == REFUSAL_FAILURE + REFUSAL_EXPLANATION.format(text=thought)


@pytest.mark.asyncio
async def test_a_refusal_switches_to_one_fallback_model(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("I can't help with that", finish="content_filter"), _reply("fb's answer")])
    agent = _litellm_agent(workspace)

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "fb's answer"
    assert outcome.status == "completed"
    assert _models(calls) == [_MODEL, "fb"]


@pytest.mark.asyncio
async def test_a_fallbacks_answer_after_a_streamed_refusal_opens_a_step_of_its_own(workspace, monkeypatch):
    """The refusal has already streamed when the turn switches models. The fallback's answer is another
    model's call, so it opens a step of its own rather than running on under the refusal."""
    refusal = _Stream([_chunk("I can't help with that."), _chunk(finish_reason="content_filter")], "content_filter")
    calls = _served(monkeypatch, [refusal, _finished_stream("Here it is.")])
    timeline: list[tuple[str, object]] = []

    async def delta(text: str) -> None:
        timeline.append(("delta", text))

    async def episode(index: int) -> None:
        timeline.append(("step", None))

    final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=delta, on_episode_start=episode, fallback_models=["fb"]
    )

    assert final == "Here it is." and _models(calls) == [_MODEL, "fb"]
    assert timeline == [
        ("step", None),
        ("delta", "I can't help with that."),
        ("step", None),
        ("delta", "Here it is."),
    ]


class _DiesAfter(_Stream):
    """A stream that sent ``chunks`` and then broke, as a dropped connection does: the wrapper raises."""

    def __init__(self, *chunks, received_finish_reason=None) -> None:
        super().__init__(chunks, received_finish_reason)

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration:
            raise ConnectionError("connection reset by peer") from None


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["content_filter", "refusal"])
@pytest.mark.parametrize("fallbacks", [["fb"], []], ids=["a_fallback_left", "none_left"])
async def test_a_stream_that_dies_after_its_refusal_is_read_as_the_refusal(workspace, monkeypatch, finish, fallbacks):
    """The upstream's refusal had arrived when the connection dropped, so the words are the model's
    explanation of a refusal, not the start of an answer to ask it to go on with: the refusal's one
    switch to a fallback is taken, or the turn fails on it, and no continuation is asked for."""
    refusal = _DiesAfter(_chunk("I can't help with that."), _chunk(finish_reason=finish), received_finish_reason=finish)
    calls = _served(monkeypatch, [refusal, _finished_stream("fb's answer")])

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta, fallback_models=fallbacks
    )

    assert not any(m["content"] == NETWORK_CUT_CONTINUATION for call in calls for m in call["messages"])
    if fallbacks:
        assert _models(calls) == [_MODEL, "fb"] and final == "fb's answer"
    else:
        assert len(calls) == 1 and outcome.status == "error"
        assert outcome.error.startswith(REFUSAL_FAILURE)


@pytest.mark.asyncio
async def test_a_refusal_falls_back_only_once(workspace, monkeypatch):
    """The second refusal ends the turn with a model still unused: a refusal is the upstream's
    verdict on the request, and asking every model in turn is shopping for a yes."""
    calls = _served(
        monkeypatch,
        [_reply("no", finish="content_filter"), _reply("still no", finish="content_filter"), _reply("fb2's answer")],
    )
    agent = _litellm_agent(workspace)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb1", "fb2"])

    assert _models(calls) == [_MODEL, "fb1"]
    assert outcome.status == "error"
    assert outcome.error == REFUSAL_FAILURE + " The model's explanation: still no"
    assert outcome.failure == "refusal"


@pytest.mark.asyncio
async def test_a_refusal_after_another_fallback_still_gets_its_one_switch(workspace, monkeypatch):
    """The refusal's one switch is its own: a model reached because an empty reply spent the
    resends has not used it."""
    calls = _served(
        monkeypatch,
        [_reply("")] * 4 + [_reply("no", finish="content_filter"), _reply("fb2's answer")],
    )
    agent = _litellm_agent(workspace)

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb1", "fb2"])

    assert final == "fb2's answer"
    assert _models(calls) == [_MODEL] * 4 + ["fb1", "fb2"]


@pytest.mark.asyncio
async def test_an_empty_reply_walks_each_fallback_model_once(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("")] * 5 + [_reply("fb2's answer")])
    agent = _litellm_agent(workspace)

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb1", "fb2"])

    assert final == "fb2's answer"
    assert outcome.status == "completed"
    assert _models(calls) == [_MODEL] * 4 + ["fb1", "fb2"]


@pytest.mark.asyncio
async def test_an_empty_fallback_model_ends_the_turn_when_none_is_left(workspace, monkeypatch):
    calls = _served(monkeypatch, [_reply("")] * 5)
    agent = _litellm_agent(workspace)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert _models(calls) == [_MODEL] * 4 + ["fb"]
    assert outcome.error == EMPTY_REPLY_FAILURE
    assert outcome.no_output is True


@pytest.mark.asyncio
async def test_a_thinking_only_reply_falls_back_after_the_step_downs(workspace, monkeypatch):
    thinking = _reply("", reasoning="hmm, let me think")
    calls = _served(monkeypatch, [thinking] * 5 + [_reply("fb's answer")])
    agent = _litellm_agent(workspace)

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "fb's answer"
    assert _models(calls) == [_MODEL] * 5 + ["fb"]
    # The fallback is asked as the turn asked its first model: no prefill left on it, no stepped-down effort.
    assert _efforts(calls) == [None, None, None, "high", "low", None]
    assert calls[5]["messages"] == calls[0]["messages"]


@pytest.mark.asyncio
async def test_the_fallback_chain_handed_to_the_provider_shrinks_as_models_are_spent():
    """Handed the whole list again after a switch, the provider would try the model the loop just left."""
    seen: list[tuple[str, list[str]]] = []

    class _Provider:
        async def chat_with_retry(self, messages, tools=None, model=None, fallback_models=None, **_kw):
            seen.append((model, list(fallback_models or [])))
            return LLMResponse(content="" if len(seen) < 6 else "done", finish_reason="stop")

        def get_default_model(self):
            return "primary"

    with tempfile.TemporaryDirectory() as td:
        agent = AgentLoop(
            provider=_Provider(),
            workspace=Path(td),
            model="primary",
            policy=TurnPolicy(max_iterations=10),
            tools=ToolWiring(restrict_to_workspace=True),
        )
        await agent._run_agent_loop(_seed(), fallback_models=["fb1", "fb2"])

    assert seen == [("primary", ["fb1", "fb2"])] * 4 + [("fb1", ["fb2"]), ("fb2", [])]


@pytest.mark.asyncio
async def test_the_rest_of_the_turn_stays_on_the_fallback_model(workspace, monkeypatch):
    """A switch is for the turn, not for the one call: the next step does not go back to the model that failed."""
    calls = _served(monkeypatch, [_reply("")] * 4 + [_tool_reply(), _reply("done")])
    agent = _litellm_agent(workspace)

    final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "done"
    assert _models(calls) == [_MODEL] * 4 + ["fb", "fb"]


@pytest.mark.asyncio
async def test_an_upstream_error_on_a_stream_tries_the_fallback_first(workspace, monkeypatch):
    """The stream path walks no chain of its own, so the loop switches: with a model left to try, the
    wait ladder is for when there is none."""
    calls = _served(monkeypatch, [_Stream([_chunk(finish_reason="stop")]), _finished_stream("fb's answer")])
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=sink.delta, on_notice=sink.notice
    )

    assert final == "fb's answer"
    assert outcome.status == "completed"
    assert _models(calls) == [_MODEL, "fb"]
    assert sink.notices == [], "no wait was announced: the fallback went first"


@pytest.mark.asyncio
async def test_a_switch_after_a_streamed_error_is_not_billed_an_iteration(workspace, monkeypatch):
    """The failed call did no work, so the fallback gets the iteration the turn had."""
    _served(monkeypatch, [_Stream([_chunk(finish_reason="stop")]), _finished_stream("fb's answer")])
    agent = _litellm_agent(workspace, max_iterations=1)

    final, _used, _messages, outcome = await agent._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=_Sink().delta
    )

    assert final == "fb's answer"
    assert outcome.status == "completed"


@pytest.mark.asyncio
async def test_an_upstream_error_on_a_stream_reconnects_before_waiting(workspace, monkeypatch):
    calls = _served(monkeypatch, [_Stream([_chunk(finish_reason="stop")]), _finished_stream("the answer")])
    stream_waits = _recorded_sleeps(monkeypatch, module=streaming)
    turn_waits = _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(
        _seed(), on_token_delta=sink.delta, on_notice=sink.notice
    )

    assert final == "the answer" and outcome.status == "completed"
    assert _models(calls) == [_MODEL, _MODEL]
    assert stream_waits == turn_waits == []
    assert sink.notices == []


class _StreamRaisesThenReplies(LLMProvider):
    """Fail the first few calls with a 500 before streaming an answer."""

    class _ServerFailure(Exception):
        status_code = 500

    def __init__(self, failures: int) -> None:
        super().__init__(api_key="test")
        self.models: list[str | None] = []
        self.failures = failures

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.models.append(model)
        if len(self.models) <= self.failures:
            raise self._ServerFailure("APIError: the server failed before the first chunk")
        yield ChatDelta(content=f"{model}'s answer")
        yield ChatDelta(content=None, finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_an_exception_before_any_output_switches_to_the_fallback(workspace, monkeypatch):
    """The accumulator hands a raised, fallback-worthy failure back without spending its
    reconnect on the failed model; the loop's fallback branch reads that response and
    switches, so the model that just failed is not asked again."""
    provider = _StreamRaisesThenReplies(failures=1)
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, outcome = await _make_agent(workspace, provider)._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=sink.delta, on_notice=sink.notice
    )

    assert final == "fb's answer" and outcome.status == "completed"
    assert provider.models == ["stub", "fb"]
    assert sink.notices == [], "the fallback went first; no wait was announced"


@pytest.mark.parametrize(
    "fallback_models, expected_models",
    [
        pytest.param([], ["stub"] * 5, id="no-fallback"),
        pytest.param(["fb"], ["stub"] + ["fb"] * 5, id="fallback-exhausted"),
    ],
)
async def test_stream_reconnect_and_ladder_run_when_no_fallback_remains(
    workspace, monkeypatch, fallback_models, expected_models
):
    provider = _StreamRaisesThenReplies(failures=len(expected_models) - 1)
    turn_waits = _recorded_sleeps(monkeypatch)
    limits = RecoveryLimits(llm_error_retry_delays=(0.0, 0.0, 0.0))
    sink = _Sink()

    final, _used, _messages, outcome = await _make_agent(workspace, provider, limits)._run_agent_loop(
        _seed(), fallback_models=fallback_models, on_token_delta=sink.delta, on_notice=sink.notice
    )

    assert outcome.status == "completed"
    assert final == f"{expected_models[-1]}'s answer"
    assert provider.models == expected_models
    assert turn_waits == []
    assert sink.notices == []


class _PrefilledCallErrors(LLMProvider):
    """Thinks without answering, then fails the prefilled call with an error a fallback model can answer.

    ``stub`` takes a prefill and ``fb`` refuses one, as an Anthropic model with thinking on does.
    """

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.requests: list[tuple[str | None, list[dict]]] = []

    def supports_assistant_prefill(self, model: str | None = None) -> bool:
        return model != "fb"

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.requests.append((model, [dict(m) for m in messages]))
        if len(self.requests) == 1:
            yield ChatDelta(content=None, reasoning_content="let me think about this at length")
            yield ChatDelta(content=None, finish_reason="stop", usage={"prompt_tokens": 100, "completion_tokens": 50})
            return
        if model == "stub":
            yield ChatDelta(
                content="Error calling LLM (server@stub): overloaded",
                finish_reason="error",
                error_classification=ErrorClassification("server", retryable=True, should_fallback=True),
            )
            return
        yield ChatDelta(content="fb's answer")
        yield ChatDelta(content=None, finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


def _as_sent(messages: list[dict]) -> list[dict]:
    """A request as the wire carries it: a provider sends only its allowed keys, so the loop's own
    underscore bookkeeping -- a window reading stamped on the question, say -- is not what was asked."""
    return [{key: value for key, value in message.items() if not key.startswith("_")} for message in messages]


@pytest.mark.asyncio
async def test_a_switch_after_a_streamed_error_asks_the_fallback_the_original_question(workspace, monkeypatch):
    """The prefill is the thought of the model being left. A streamed error switches models in the loop
    as an empty reply's fallback does, and the model it moves to is asked what the turn first asked:
    a request ending on the prefill is one a prefill-refusing model rejects."""
    provider = _PrefilledCallErrors()
    _recorded_sleeps(monkeypatch)

    final, _used, _messages, outcome = await _make_agent(workspace, provider)._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=_Sink().delta
    )

    assert final == "fb's answer" and outcome.status == "completed"
    asked = [(model, messages[-1]["role"]) for model, messages in provider.requests]
    assert asked == [("stub", "user"), ("stub", "assistant"), ("fb", "user")]
    assert _as_sent(provider.requests[2][1]) == _as_sent(provider.requests[0][1])


class _StreamErrorsThenFallbackReplies(LLMProvider):
    """``stub`` fails each call with an error a fallback model can answer; ``fb`` answers with ``reply``."""

    def __init__(self, reply: list[ChatDelta]) -> None:
        super().__init__(api_key="test")
        self.models: list[str | None] = []
        self._reply = reply

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.models.append(model)
        if model == "stub":
            yield ChatDelta(
                content="Error calling LLM (server@stub): overloaded",
                finish_reason="error",
                error_classification=ErrorClassification("server", retryable=True, should_fallback=True),
            )
            return
        for delta in self._reply:
            yield delta

    def get_default_model(self) -> str:
        return "stub"


_BILLED = {"prompt_tokens": 5000, "completion_tokens": 40}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply,failure",
    [
        pytest.param([ChatDelta(content=None, finish_reason="stop", usage=_BILLED)], EMPTY_REPLY_FAILURE, id="empty"),
        pytest.param(
            [
                ChatDelta(content=None, reasoning_content="hmm, let me think"),
                ChatDelta(content=None, finish_reason="stop", usage=_BILLED),
            ],
            # The switch answered an error, so nothing was asked again about the thinking-only reply.
            THINKING_ONLY_UNRETRIED_FAILURE + "\n\nhmm, let me think",
            id="thinking_only",
        ),
    ],
)
async def test_a_fallback_a_streamed_error_switched_to_gets_one_try(workspace, monkeypatch, reply, failure):
    """A model the turn switched to is tried once, whatever the switch answered: the resends, prefills
    and step-downs are the first model's. Not counted as a fallback, the one a streamed error reached
    took the whole ladder again -- three more paid calls for an empty reply."""
    provider = _StreamErrorsThenFallbackReplies(reply)
    slept = _recorded_sleeps(monkeypatch)

    _final, _used, _messages, outcome = await _make_agent(workspace, provider)._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=_Sink().delta
    )

    assert provider.models == ["stub", "fb"], "the fallback was asked once, and nothing after it"
    assert slept == []
    assert outcome.status == "error" and outcome.error == failure


@pytest.mark.asyncio
async def test_an_upstream_error_on_a_plain_call_is_left_to_the_providers_chain():
    """A non-streamed call already walks ``[model, *fallbacks]`` inside the provider, so the loop
    does not switch models for an error it has not seen the end of."""
    seen: list[tuple[str, list[str]]] = []
    answers = [
        LLMResponse(
            content="Error calling LLM (network): boom",
            finish_reason="error",
            error_classification=ErrorClassification("network", retryable=True, should_fallback=True),
        ),
        LLMResponse(content="done", finish_reason="stop"),
    ]

    class _Provider:
        async def chat_with_retry(self, messages, tools=None, model=None, fallback_models=None, **_kw):
            seen.append((model, list(fallback_models or [])))
            return answers.pop(0)

        def get_default_model(self):
            return "primary"

    with tempfile.TemporaryDirectory() as td:
        agent = AgentLoop(
            provider=_Provider(),
            workspace=Path(td),
            model="primary",
            policy=TurnPolicy(max_iterations=10, empty_recovery=RecoveryLimits(llm_error_retry_delays=(0.0,))),
            tools=ToolWiring(restrict_to_workspace=True),
        )
        final, _used, _messages, _outcome = await agent._run_agent_loop(_seed(), fallback_models=["fb"])

    assert final == "done"
    assert seen == [("primary", ["fb"]), ("primary", ["fb"])]


def _unterminated_stream(text: str) -> _Stream:
    """A stream that closed cleanly after ``text`` without the upstream's terminal chunk.

    This stub ends with no finish chunk and raises nothing, which is the route the wrapper
    leaves on a made-up ``stop`` rather than the OpenAI chat branch that raises
    ``MidStreamFallbackError`` (see ``test_litellm_provider_stream_end``): the fall-through
    these loop tests pin.
    """
    return _Stream([_chunk(text)], received_finish_reason=None)


class _DyingStream(_Stream):
    """A stream that said ``text`` and then broke, as a dropped connection does: the wrapper raises."""

    def __init__(self, text: str) -> None:
        super().__init__([_chunk(text)])

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration:
            raise ConnectionError("connection reset by peer") from None


def _looping_inline_body() -> str:
    return "<think>\n" + "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(1600))


def _looping_inline_stream() -> _Stream:
    """A stream that thinks inline past the loop window, so ``stop_looping_thought`` stops it."""
    body = _looping_inline_body()
    return _Stream(
        [*(_chunk(body[i : i + 200]) for i in range(0, len(body), 200)), _chunk(finish_reason="length")],
        received_finish_reason="length",
    )


def _tool_stream(name: str = "list_dir", arguments: str = '{"path": "."}') -> _Stream:
    call = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name=name, arguments=arguments))
    delta = SimpleNamespace(content=None, tool_calls=[call], reasoning_content=None)
    calling = SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)
    return _Stream([calling, _chunk(finish_reason="tool_calls")], received_finish_reason="tool_calls")


class _Holds(AgentHook):
    """A hook that can send a response back, which is what makes the loop hold a reply's deltas."""

    rolls_back_iterations = True

    @property
    def name(self) -> str:
        return "Holds"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        pytest.param("The answer is ", "42.", id="space_at_the_cut"),
        pytest.param("The answer is", " 42.", id="space_at_the_head_of_the_continuation"),
    ],
)
async def test_a_stream_that_died_mid_answer_is_continued_and_stitched(workspace, monkeypatch, first, second):
    """The space between two words survives the join, whichever side of the cut it fell on."""
    calls = _served(monkeypatch, [_DyingStream(first), _finished_stream(second)])
    agent = _litellm_agent(workspace)
    sink = _Sink()

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta)

    assert out is not None and out[0] == "The answer is 42."
    assert len(calls) == 2
    partial, ask = calls[1]["messages"][-2:]
    assert (partial["role"], partial["content"]) == ("assistant", first.strip())
    assert (ask["role"], ask["content"]) == ("user", NETWORK_CUT_CONTINUATION)
    # The reader saw each word once, and the session keeps the stitched answer and none of the scaffolding.
    assert "".join(sink.text) == "The answer is 42."
    stored = agent.sessions.get_or_create("s1").messages
    assert [m["content"] for m in stored if m["role"] == "assistant"] == ["The answer is 42."]
    assert not any(m.get("_recovery_synthetic") or m.get("content") == NETWORK_CUT_CONTINUATION for m in stored)
    wire = [row for m in stored for row in m.get("wire_after", [])]
    assert [row["content"] for row in wire] == [first.strip(), NETWORK_CUT_CONTINUATION]


class _RejectsTheJoinedCutAnswer(_Holds):
    """Sends the first joined cut answer back, as a deliverable review can, then accepts."""

    def __init__(self) -> None:
        self.bounced = False

    @property
    def name(self) -> str:
        return "RejectsTheJoinedCutAnswer"

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        if self.bounced:
            return HookDecision()
        self.bounced = True
        return HookDecision(
            rollback=True,
            rollback_inject=[{"role": "user", "content": "review the deliverables again"}],
        )


@pytest.mark.asyncio
async def test_a_rejected_cut_answer_takes_its_prefix_out_of_the_re_sample(workspace, monkeypatch):
    """A hook that rejects a continued cut answer takes the rejected prefix with it.

    The re-sample request, the stream and the stored turn all carry only the
    answer the turn keeps: the cut scaffolding is dropped rather than read
    back, and a prefix the silence gate never released is not handed to the
    next stream.
    """
    prefix = "REJECTED-DRAFT "
    calls = _served(
        monkeypatch,
        [_DyingStream(prefix), _finished_stream("still the rejected draft"), _finished_stream("clean answer")],
    )
    # The taught prompt makes this proactive turn read the loose silence rule,
    # which holds the whole call -- the path a never-released prefix rides.
    question = f"Prepare the report.\n\n{SILENCE_INSTRUCTION}"
    agent = _litellm_agent(workspace, hooks=[_RejectsTheJoinedCutAnswer()])
    sink = _Sink()

    out = await agent._process_message(
        _turn(question, origin=Origin.CRON), session_key="s1", origin=Origin.CRON, on_token_delta=sink.delta
    )

    assert out is not None and out[0] == "clean answer"
    assert len(calls) == 3
    assert calls[1]["messages"][-1]["content"] == NETWORK_CUT_CONTINUATION
    resample = calls[2]["messages"]
    assert not any(prefix.strip() in str(m.get("content") or "") for m in resample)
    assert not any(m.get("content") == NETWORK_CUT_CONTINUATION for m in resample)
    assert resample[-1]["content"] == "review the deliverables again", "the rollback's own injection survives"
    assert "".join(sink.text) == "clean answer", "a prefix the gate never released is not handed to the re-sample"
    stored = agent.sessions.get_or_create("s1").messages
    assert [m["content"] for m in stored if m["role"] == "assistant"] == ["clean answer"]
    assert not any(prefix.strip() in str(m.get("content") or "") for m in stored)
    wire = [row for m in stored for row in m.get("wire_after", [])]
    assert not any(prefix.strip() in str(row.get("content") or "") for row in wire)
    assert not any(row.get("content") == NETWORK_CUT_CONTINUATION for row in wire)


class _RewritesTheScaffoldRow(_RejectsTheJoinedCutAnswer):
    """Replaces the cut scaffolding with a copy, as a window pass rewrites a row."""

    def __init__(self) -> None:
        super().__init__()
        self.copied = False

    @property
    def name(self) -> str:
        return "RewritesTheScaffoldRow"

    async def before_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        for index, message in enumerate(ctx.messages):
            if message.get("_recovery_synthetic") and message.get("role") == "assistant":
                ctx.messages[index] = dict(message)
                self.copied = True
        return HookDecision()


@pytest.mark.asyncio
async def test_a_rewritten_scaffold_row_leaves_no_rejected_prefix_behind(workspace, monkeypatch):
    """A rollback still finds the scaffolding after a pass rewrote its row as a copy.

    The row is located by its own mark rather than by object identity, so the
    rejected prefix and the continuation prompt leave the re-sample request even
    when the window replaced the row with a ``dict(m)`` copy.
    """
    prefix = "REJECTED-DRAFT "
    calls = _served(
        monkeypatch,
        [_DyingStream(prefix), _finished_stream("still the rejected draft"), _finished_stream("clean answer")],
    )
    question = f"Prepare the report.\n\n{SILENCE_INSTRUCTION}"
    hook = _RewritesTheScaffoldRow()
    agent = _litellm_agent(workspace, hooks=[hook])
    sink = _Sink()

    out = await agent._process_message(
        _turn(question, origin=Origin.CRON), session_key="s1", origin=Origin.CRON, on_token_delta=sink.delta
    )

    assert hook.copied, "the scaffolding row was rewritten as a copy, which is what this covers"
    assert out is not None and out[0] == "clean answer"
    assert len(calls) == 3
    resample = calls[2]["messages"]
    assert not any(prefix.strip() in str(m.get("content") or "") for m in resample)
    assert not any(m.get("content") == NETWORK_CUT_CONTINUATION for m in resample)
    assert resample[-1]["content"] == "review the deliverables again", "the rollback's own injection survives"
    stored = agent.sessions.get_or_create("s1").messages
    assert [m["content"] for m in stored if m["role"] == "assistant"] == ["clean answer"]
    assert not any(prefix.strip() in str(m.get("content") or "") for m in stored)


class _InjectsAtTheContinuation:
    """Hands one correction to the running turn when it continues a cut answer."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._gaps = 0

    def __call__(self) -> list[TurnRequest]:
        self._gaps += 1
        return [_turn(self._text)] if self._gaps == 2 else []


@pytest.mark.asyncio
async def test_a_rolled_back_cut_keeps_a_mid_turn_correction(workspace, monkeypatch):
    """The rollback drops the cut scaffolding, not a correction injected between the parts.

    The correction is drained before the continuation call, so it sits inside the
    range the rollback sweeps; it must survive in the re-sample request, the
    answer that request produces, and the stored turn, while the rejected prefix
    and the continuation prompt do not.
    """
    prefix = "REJECTED-DRAFT "
    correction = "Also keep the header row."
    calls = _served(
        monkeypatch,
        [_DyingStream(prefix), _finished_stream("still the rejected draft"), _finished_stream("clean answer")],
    )
    question = f"Prepare the report.\n\n{SILENCE_INSTRUCTION}"
    agent = _litellm_agent(workspace, hooks=[_RejectsTheJoinedCutAnswer()])
    sink = _Sink()

    out = await agent._process_message(
        _turn(question, origin=Origin.CRON),
        session_key="s1",
        origin=Origin.CRON,
        on_token_delta=sink.delta,
        drain=_InjectsAtTheContinuation(correction),
    )

    assert out is not None and out[0] == "clean answer"
    assert len(calls) == 3
    assert correction in str(calls[1]["messages"][-1]["content"]), "the correction joins the continuation call"
    resample = calls[2]["messages"]
    assert any(correction in str(m.get("content") or "") for m in resample), "the re-sample keeps the correction"
    assert not any(prefix.strip() in str(m.get("content") or "") for m in resample)
    assert not any(m.get("content") == NETWORK_CUT_CONTINUATION for m in resample)
    assert resample[-1]["content"] == "review the deliverables again", "the rollback's own injection survives"
    stored = agent.sessions.get_or_create("s1").messages
    assert any(m.get("role") == "user" and m.get("content") == correction and m.get("mid_turn") is True for m in stored)
    assert [m["content"] for m in stored if m["role"] == "assistant"] == ["clean answer"]
    assert not any(prefix.strip() in str(m.get("content") or "") for m in stored)
    assert not any(m.get("content") == NETWORK_CUT_CONTINUATION for m in stored)


class _RejectsTheSecondCutChain(_Holds):
    """Sends back the second cut chain's joined answer, after the model acted on the first."""

    def __init__(self) -> None:
        self.rejected = False

    @property
    def name(self) -> str:
        return "RejectsTheSecondCutChain"

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        content = str(getattr(ctx.response, "content", "") or "")
        if self.rejected or "SECOND-DRAFT" not in content or getattr(ctx.response, "tool_calls", None):
            return HookDecision()
        self.rejected = True
        return HookDecision(
            rollback=True,
            rollback_inject=[{"role": "user", "content": "review the deliverables again"}],
        )


@pytest.mark.asyncio
async def test_a_rollback_keeps_a_cut_chain_the_model_already_acted_on(workspace, monkeypatch):
    """Only the chain a rollback rejects comes out, not an earlier chain the model acted on.

    The first cut pair is continued into a tool call, which clears the active mark. A
    later cut pair gets its own mark, and its joined answer is rejected: the rollback
    finds that chain by the mark, so the first chain's synthetic rows are still in the
    re-sample request.
    """
    calls = _served(
        monkeypatch,
        [
            _DyingStream("OLD-DRAFT "),
            _tool_stream(),
            _DyingStream("SECOND-DRAFT "),
            _finished_stream("still the rejected draft"),
            _finished_stream("clean answer"),
        ],
    )
    hook = _RejectsTheSecondCutChain()
    agent = _litellm_agent(workspace, hooks=[hook])
    sink = _Sink()

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta)

    assert hook.rejected, "the second chain's joined answer was sent back, which is what this covers"
    assert out is not None and out[0] == "clean answer"
    assert len(calls) == 5
    resample = calls[4]["messages"]
    kept = [
        (m.get("role"), m.get("content"))
        for m in resample
        if m.get("content") in ("OLD-DRAFT", NETWORK_CUT_CONTINUATION)
    ]
    assert kept == [
        ("assistant", "OLD-DRAFT"),
        ("user", NETWORK_CUT_CONTINUATION),
    ], "the acted-on chain's rows survive the rollback"
    assert not any("SECOND-DRAFT" in str(m.get("content") or "") for m in resample)
    assert resample[-1]["content"] == "review the deliverables again", "the rollback's own injection survives"


@pytest.mark.asyncio
async def test_a_continuation_that_comes_back_empty_delivers_what_streamed(workspace, monkeypatch):
    """The continuation answers with a finish and no words: the model is saying it had nothing to
    add, so what streamed is the whole answer and nothing is made of the cut."""
    calls = _served(monkeypatch, [_DyingStream("The answer is 42."), _Stream([_chunk(finish_reason="stop")], "stop")])
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert final == "The answer is 42."
    assert outcome.status == "completed" and outcome.error is None
    assert len(calls) == 2
    assert "".join(sink.text) == "The answer is 42."


@pytest.mark.asyncio
async def test_a_stream_that_closed_without_a_terminal_chunk_is_delivered_as_it_stands(workspace, monkeypatch):
    """On a route the wrapper still ends on a made-up ``stop``, a clean close is not a cut: the
    words are the answer, with no continuation and no note. Litellm's OpenAI chat branch raises
    ``MidStreamFallbackError`` for the same close instead and is a cut; see
    ``test_litellm_provider_stream_end``."""
    calls = _served(monkeypatch, [_unterminated_stream("The answer is 42."), _unterminated_stream(" nobody asked.")])
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(
        _seed(), on_token_delta=sink.delta, on_notice=sink.notice
    )

    assert len(calls) == 1
    assert final == "The answer is 42."
    assert outcome.status == "completed" and outcome.error is None
    assert "".join(sink.text) == "The answer is 42."
    assert sink.notices == []
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", "The answer is 42.")


@pytest.mark.asyncio
async def test_a_continuation_that_closes_without_a_terminal_chunk_is_not_cut_again(workspace, monkeypatch):
    """On the same route, a continuation that says more and closes cleanly is finished: it is not
    asked to go on a second time, so the answer is not repeated and no call is wasted."""
    calls = _served(
        monkeypatch,
        [_DyingStream("The answer is 42."), _unterminated_stream(" That is all."), _unterminated_stream(" More.")],
    )
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert len(calls) == 2
    assert final == "The answer is 42. That is all."
    assert outcome.status == "completed" and outcome.error is None
    assert "".join(sink.text) == final


def _unfinished_empty_stream() -> _Stream:
    """A stream that closed with nothing in it and no terminal chunk: the library's made-up ``stop`` is all there is."""
    return _Stream([_chunk(finish_reason="stop")], received_finish_reason=None)


@pytest.mark.asyncio
async def test_a_continuation_cut_before_any_new_text_delivers_what_streamed_with_the_note(workspace, monkeypatch):
    """The provider reads a stream that closed with nothing in it as the connection cutting the reply
    off before any content arrived. For the call that was to finish a cut answer that is a second cut,
    and the reader already has the answer so far: the turn ends there with the note, with no wait for
    a retry that would ask for more of it and no second model."""
    calls = _served(monkeypatch, [_DyingStream("The answer is 42."), *[_unfinished_empty_stream() for _ in range(6)]])
    slept = _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=sink.delta, on_notice=sink.notice
    )

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert _models(calls) == [_MODEL, _MODEL], "the cut call and its continuation"
    assert slept == [] and sink.notices == [], "nothing waited, so nothing was announced"
    assert final == "The answer is 42." + note
    assert outcome.status == "interrupted" and outcome.error is None and outcome.no_output is False
    assert outcome.stopped_by is None and outcome.failure is None, "the stream was cut; no budget stopped it"
    assert "".join(sink.text) == final
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


@pytest.mark.asyncio
async def test_a_turn_whose_continuation_was_cut_replies_instead_of_failing(workspace, monkeypatch):
    """The same script through the turn's own exit: a reply to deliver, no failure to report, and the
    row the session keeps is the answer with its note."""
    _served(monkeypatch, [_DyingStream("The answer is 42."), *[_unfinished_empty_stream() for _ in range(6)]])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)
    sink = _Sink()

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta)

    reply = "The answer is 42.\n\n" + PARTIAL_STREAM_NOTE
    assert out == (reply, [])
    stored = agent.sessions.get_or_create("s1").messages
    assert [(m["role"], m["content"]) for m in stored] == [("user", "hi"), ("assistant", reply)]
    assert not any(m.get("turn_ended") for m in stored), "no failure marker was filed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "streams",
    [
        pytest.param(
            lambda: [_DyingStream("The answer is 42."), *[_unfinished_empty_stream() for _ in range(6)]],
            id="continuation_cut_before_new_text",
        ),
        pytest.param(
            lambda: [_DyingStream(text) for text in ("The ", "answer ", "is ", "42.")], id="continuations_spent"
        ),
    ],
)
async def test_a_turn_that_ends_on_a_cut_answer_is_not_marked_as_one_its_budget_stopped(
    workspace, monkeypatch, streams
):
    """A cut answer delivered with the note ends ``interrupted`` as a spent budget does, but nothing
    of the turn's budget was spent: the stream was cut. The session's budget-stop marker is what ACP
    reports ``max_turn_requests`` from, so it stays clear."""
    _served(monkeypatch, streams())
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=_Sink().delta)

    assert out is not None and out[0] == "The answer is 42.\n\n" + PARTIAL_STREAM_NOTE
    assert agent.sessions.get_or_create("s1").metadata.get("budget_stop_turn_at") is None


@pytest.mark.asyncio
async def test_a_cut_answer_the_last_iteration_left_no_room_for_is_marked_as_a_budget_stop(workspace, monkeypatch):
    """The control: a cut answer that ends the turn because no iteration is left for its continuation
    is a turn its budget stopped, so the marker is written."""
    _served(monkeypatch, [_DyingStream("The answer is 4"), _finished_stream("Wrap-up: here.")])
    agent = _litellm_agent(workspace, max_iterations=1)

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=_Sink().delta)

    assert out is not None and out[0] == "The answer is 4\n\n" + PARTIAL_STREAM_NOTE
    assert agent.sessions.get_or_create("s1").metadata.get("budget_stop_turn_at") == 0


@pytest.mark.asyncio
async def test_a_cut_answer_the_last_iteration_left_no_room_for_is_named_as_a_budget_stop(workspace, monkeypatch):
    """The other half of that distinction, on the outcome: the same cut answer, ended because the
    turn's budget left no room for its continuation, is named for the budget -- where one the stream
    cut on its own leaves ``stopped_by`` None."""
    _served(monkeypatch, [_DyingStream("The answer is 4"), _finished_stream("Wrap-up: here.")])
    agent = _litellm_agent(workspace, max_iterations=1)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=_Sink().delta)

    assert outcome.status == "interrupted"
    assert outcome.stopped_by == "iteration_cap"


@pytest.mark.asyncio
async def test_a_cut_answer_whose_continuations_ran_out_is_not_named_as_a_budget_stop_either(workspace, monkeypatch):
    """The other way a turn ends on a cut answer: every continuation was cut too. Interrupted as a
    spent budget leaves it, and named by nothing, because no budget of the turn's was spent."""
    _served(monkeypatch, [_DyingStream(text) for text in ("The ", "answer ", "is ", "42.")])
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)

    _final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=_Sink().delta)

    assert outcome.status == "interrupted"
    assert outcome.stopped_by is None and outcome.failure is None


class _ContinuationErrors(LLMProvider):
    """Streams its words and dies; the continuation it is then asked for fails outright, with the
    kind of error a wait or another model could mend."""

    def __init__(self, first: str = "The answer is 42.") -> None:
        super().__init__(api_key="test")
        self.models: list[str | None] = []
        self.first = first

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.models.append(model)
        if len(self.models) == 1:
            yield ChatDelta(content=self.first)
            raise ConnectionError("connection reset by peer")
        yield ChatDelta(
            content="Error calling LLM (network@stub): connection reset",
            finish_reason="error",
            error_classification=ErrorClassification("network", retryable=True, should_fallback=True),
        )

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_continuation_that_errors_outright_delivers_what_streamed_with_the_note(workspace, monkeypatch):
    provider = _ContinuationErrors()
    agent = _make_agent(workspace, provider)
    slept = _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(
        _seed(), fallback_models=["fb"], on_token_delta=sink.delta, on_notice=sink.notice
    )

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert provider.models == ["stub", "stub"], "the error was neither waited out nor answered with another model"
    assert slept == [] and sink.notices == []
    assert final == "The answer is 42." + note
    assert outcome.status == "interrupted" and outcome.error is None
    assert "".join(sink.text) == final, "the note reached the reader once, after the words"


class _ContinuationRaises(LLMProvider):
    """Streams its words and dies; every call asked to continue them then raises, as
    ``LiteLLMProvider.chat_stream`` does with an HTTP error, instead of answering with an error."""

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.calls += 1
        if self.calls == 1:
            yield ChatDelta(content="The answer is 42.")
            raise ConnectionError("connection reset by peer")
        raise RuntimeError("the gateway refused the request")
        yield  # pragma: no cover - makes this an async generator

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_continuation_that_raises_delivers_what_streamed_with_the_note(workspace, monkeypatch):
    """A continuation can fail by raising rather than by answering with an error; the reader holds the
    answer so far either way, so either way the turn ends on it, said to be partial, not as a failure."""
    provider = _ContinuationRaises()
    agent = _make_agent(workspace, provider)
    _recorded_sleeps(monkeypatch)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert final == "The answer is 42." + note
    assert outcome.status == "interrupted" and outcome.error is None
    assert "".join(sink.text) == final
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


class _ToolThenRaises(LLMProvider):
    """Calls a tool, then raises on the call after it, with no cut answer behind that call."""

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        self.calls += 1
        if self.calls == 1:
            call = {"index": 0, "id": "t1", "function": {"name": "no_such_tool", "arguments": "{}"}}
            yield ChatDelta(content=None, tool_call_delta={"tool_calls": [call]})
            yield ChatDelta(content=None, finish_reason="tool_calls")
            return
        raise RuntimeError("the gateway refused the request")
        yield  # pragma: no cover - makes this an async generator

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_call_that_raises_with_no_cut_behind_it_still_fails_the_turn(workspace, monkeypatch):
    """The control: only a continuation ends on what streamed. A call with no cut answer behind it has
    nothing to end on, so its error is the turn's, as it always was."""
    agent = _make_agent(workspace, _ToolThenRaises())
    _recorded_sleeps(monkeypatch)

    with pytest.raises(RuntimeError, match="the gateway refused the request"):
        await agent._run_agent_loop(_seed(), on_token_delta=_Sink().delta)


@pytest.mark.asyncio
async def test_an_error_before_any_cut_raises_after_the_stream_ladder(workspace, monkeypatch):
    calls = _served(monkeypatch, [_unfinished_empty_stream() for _ in range(5)])
    stream_waits = _recorded_sleeps(monkeypatch, module=streaming)
    turn_waits = _recorded_sleeps(monkeypatch)
    sink = _Sink()

    with pytest.raises(MidStreamFallbackError, match="Stream ended before a finish_reason was received"):
        await _litellm_agent(workspace)._run_agent_loop(_seed(), on_token_delta=sink.delta, on_notice=sink.notice)

    assert _models(calls) == [_MODEL] * 5
    assert len(stream_waits) == 3
    assert turn_waits == []
    assert sink.notices == sink.text == []


@pytest.mark.asyncio
async def test_three_cut_continuations_deliver_the_partial_with_the_note(workspace, monkeypatch):
    calls = _served(monkeypatch, [_DyingStream(text) for text in ("The ", "answer ", "is ", "42")])
    agent = _litellm_agent(workspace)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert len(calls) == 4, "the call and the three continuations"
    assert final == "The answer is 42" + note
    assert outcome.status == "interrupted" and outcome.error is None
    # Said on the stream too: the closing text is not sent again once anything has streamed.
    assert "".join(sink.text) == final
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "streams,max_iterations",
    [
        pytest.param(("The answer is 4",), 1, id="cut_on_the_only_iteration"),
        pytest.param(("The answer ", "is 4"), 2, id="continuation_cut_on_the_last_iteration"),
    ],
)
async def test_a_stream_cut_on_the_last_iteration_ends_on_what_streamed_with_the_note(
    workspace, monkeypatch, streams, max_iterations
):
    """A continuation is a step, and the turn's last iteration leaves none for it. Handed to the
    exhaustion wrap-up instead, the cut answer had a summary streamed straight onto it and only the
    summary filed. It ends as a spent continuation budget does: what streamed, then the note, as an
    ``interrupted`` turn, with no wrap-up asked for."""
    calls = _served(monkeypatch, [*(_DyingStream(text) for text in streams), _finished_stream("Wrap-up: here.")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace, max_iterations=max_iterations)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert len(calls) == len(streams), "no wrap-up was asked for"
    assert final == "The answer is 4" + note
    assert outcome.status == "interrupted" and outcome.error is None
    assert "".join(sink.text) == final
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


@pytest.mark.asyncio
async def test_a_spent_wall_clock_ends_a_cut_answer_on_what_streamed_with_the_note(workspace, monkeypatch):
    """The wall clock is read between iterations, which is where a cut answer waits for its
    continuation. Spent there, it stops the turn as the iteration cap does: what streamed, then the
    note, as an ``interrupted`` turn -- not a wrap-up streamed straight onto the partial."""
    from raven.agent.loop import TURN_BUDGETS_KEY
    from raven.providers import litellm_provider

    clock = [1000.0]
    monkeypatch.setattr(turn_path, "monotonic", lambda: clock[0])
    calls = _served(monkeypatch, [_DyingStream("The answer is 4"), _finished_stream("Wrap-up: here.")])
    served = litellm_provider.acompletion

    async def a_minute_per_call(**kwargs):
        clock[0] += 60
        return await served(**kwargs)

    monkeypatch.setattr(litellm_provider, "acompletion", a_minute_per_call)
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, hook_metadata={TURN_BUDGETS_KEY: {"wall_clock_seconds": 30}}
    )

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert len(calls) == 1, "neither the continuation nor a wrap-up was asked for"
    assert final == "The answer is 4" + note
    assert outcome.status == "interrupted" and outcome.error is None
    assert "".join(sink.text) == final
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


def _empty_finish() -> _Stream:
    return _Stream([_chunk(finish_reason="stop")], "stop")


# --------------------------------------------------------------------------- #
# a cut is continued, and the reply the turn ends on is what is read for silence #
# --------------------------------------------------------------------------- #


async def _ends_on(agent: AgentLoop, origin: Origin, **kwargs):
    """Run the loop on a streamed turn whose prompt taught the marker, and return what it ended on,
    what was filed and what streamed."""
    sink = _Sink()
    final, _used, messages, outcome = await agent._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin, silence_taught=True, **kwargs
    )
    return final, outcome, messages[-1], sink.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,continuation,silent,shown",
    [
        pytest.param(Origin.CRON, "[SILENT]", True, "", id="proactive_note_then_marker"),
        pytest.param(Origin.CRON, "nothing new\n\n[SILENT]", True, "", id="proactive_note_then_a_noted_marker"),
        pytest.param(
            Origin.CRON,
            " Two files changed.",
            False,
            "Here is the update: Two files changed.",
            id="proactive_note_then_more",
        ),
        pytest.param(Origin.USER, "[SILENT]", False, "Here is the update:", id="person_note_then_marker"),
    ],
)
async def test_a_marker_continuing_a_held_note_is_read_with_it(
    workspace, monkeypatch, origin, continuation, silent, shown
):
    """A proactive turn holds its whole call, so nothing of a cut note was shown, and a continuation that
    is only the marker is read together with the note, as the same reply uncut ("note", then the marker on
    its own line) is: silent. A person's turn saw the note already, and only a whole ``[SILENT]`` is silence
    there, so the note stays its answer."""
    _served(monkeypatch, [_DyingStream("Here is the update:"), _finished_stream(continuation)])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), origin)

    assert outcome.silent is silent
    assert "".join(streamed).replace("\n\n" + PARTIAL_STREAM_NOTE, "") == shown
    assert bool(last.get("_silent")) is silent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,cuts,continuation",
    [
        pytest.param(Origin.USER, ["[SILENT]"], _empty_finish, id="person_marker_then_empty"),
        pytest.param(Origin.USER, ["[SILENT]"], lambda: _finished_stream("[SILENT]"), id="person_marker_then_marker"),
        pytest.param(Origin.USER, ["[SIL"], lambda: _finished_stream("ENT]"), id="person_marker_cut_in_two"),
        pytest.param(Origin.CRON, ["No reply"], _empty_finish, id="proactive_no_reply_then_empty"),
        pytest.param(Origin.CRON, ["[SILENT]"], _empty_finish, id="proactive_marker_then_empty"),
        pytest.param(
            Origin.CRON, ["[SILENT]"], lambda: _finished_stream("[SILENT]"), id="proactive_marker_then_marker"
        ),
    ],
)
async def test_a_marker_a_cut_stream_carried_ends_the_turn_silent(workspace, monkeypatch, origin, cuts, continuation):
    """The cut is continued and never judged on its fragment; the reply the turn ends on is, and when that
    is the model's marker the turn ends as any marker does: nothing shown, the row filed silent, no note."""
    calls = _served(monkeypatch, [*(_DyingStream(cut) for cut in cuts), continuation()])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), origin)

    assert len(calls) == len(cuts) + 1, "the cut was continued"
    assert outcome.silent is True and outcome.status == "completed"
    assert last.get("_silent") is True and PARTIAL_STREAM_NOTE not in final
    assert streamed == [], "none of the marker reached the reader"


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,first", [(Origin.USER, "[SILENT]"), (Origin.CRON, "No reply")])
async def test_a_marker_a_failed_continuation_leaves_ends_the_turn_silent(workspace, monkeypatch, origin, first):
    provider = _ContinuationErrors(first=first)
    _recorded_sleeps(monkeypatch)

    final, outcome, last, streamed = await _ends_on(_make_agent(workspace, provider), origin)

    assert provider.models == ["stub", "stub"]
    assert final == first and outcome.silent is True and outcome.status == "completed"
    assert last.get("_silent") is True
    assert streamed == []


@pytest.mark.asyncio
async def test_a_marker_the_spent_continuations_leave_ends_the_turn_silent(workspace, monkeypatch):
    calls = _served(monkeypatch, [_DyingStream(text) for text in ("[S", "IL", "EN", "T]")])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER)

    assert len(calls) == 1 + MAX_CONTINUATIONS
    assert final == "[SILENT]" and outcome.silent is True and outcome.status == "completed"
    assert last.get("_silent") is True
    assert streamed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,cut", [(Origin.USER, "[SILENT]"), (Origin.CRON, "No reply")])
async def test_a_marker_cut_on_the_last_iteration_ends_the_turn_silent(workspace, monkeypatch, origin, cut):
    """The budget stopped the turn, so it is ``interrupted`` as a silent wrap-up is; its reply is the marker."""
    calls = _served(monkeypatch, [_DyingStream(cut)])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace, max_iterations=1), origin)

    assert len(calls) == 1
    assert final == cut and outcome.silent is True and outcome.status == "interrupted"
    assert last.get("_silent") is True
    assert streamed == []


@pytest.mark.asyncio
async def test_a_no_reply_cut_that_goes_on_to_a_summary_is_delivered_whole(workspace, monkeypatch):
    """The control: the words after the cut make the reply a summary, and a proactive turn delivers it whole."""
    _served(monkeypatch, [_DyingStream("No reply"), _finished_stream(" was needed; here is the summary")])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.CRON)

    assert final == "No reply was needed; here is the summary" and outcome.silent is False
    assert "_silent" not in last
    assert "".join(streamed) == final


@pytest.mark.asyncio
async def test_a_proactive_marker_cut_and_started_over_ends_silent(workspace, monkeypatch):
    """A proactive turn cut inside its marker, whose continuation starts the marker over, said nothing:
    the fragment and the marker are read together, and neither reaches the reader."""
    _served(monkeypatch, [_DyingStream("[SIL"), _finished_stream("[SILENT]")])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.CRON)

    assert outcome.silent is True and last.get("_silent") is True
    assert streamed == []


@pytest.mark.asyncio
async def test_a_marker_after_a_held_cut_shows_what_streamed_and_drops_the_marker(workspace, monkeypatch):
    """On a person's turn a continuation that is a marker adds nothing, so what streamed is the answer: a
    start that was held across the cut goes out, and the marker after it does not. A proactive turn reads
    the two together instead (``test_a_marker_continuing_a_held_note_is_read_with_it``)."""
    _served(monkeypatch, [_DyingStream("[SIL"), _finished_stream("[SILENT]")])

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER)

    assert final == "[SIL" and outcome.silent is False
    assert "_silent" not in last
    assert "".join(streamed) == "[SIL"


@pytest.mark.asyncio
async def test_a_held_cut_a_refused_continuation_let_out_is_not_shown_twice(workspace, monkeypatch):
    """The refusal's words showed what was held across the cut; the fallback's continuation starts on
    from it, and does not show it again."""
    refusal = _Stream([_chunk("I can't."), _chunk(finish_reason="content_filter")], "content_filter")
    _served(monkeypatch, [_DyingStream("[SIL"), refusal, _finished_stream("VER] tier is on.")])

    final, outcome, _last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER, fallback_models=["fb"])

    assert final == "[SILVER] tier is on." and outcome.silent is False
    assert "".join(streamed).count("[SIL") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,script,final,silent",
    [
        pytest.param(
            Origin.USER,
            lambda: [_DyingStream("<think>abc"), _finished_stream("def</think>[SILENT]")],
            "[SILENT]",
            True,
            id="person_marker_after_a_thought_cut_in_two",
        ),
        pytest.param(
            Origin.CRON,
            lambda: [_DyingStream("<think>abc"), _finished_stream("def</think>\n[SILENT]")],
            "[SILENT]",
            True,
            id="proactive_marker_after_a_thought_cut_in_two",
        ),
        pytest.param(
            Origin.USER,
            lambda: [_DyingStream("<think>abc"), _finished_stream("def</think>Four.")],
            "Four.",
            False,
            id="an_answer_after_a_thought_cut_in_two",
        ),
        pytest.param(
            Origin.USER,
            lambda: [_finished_stream("<think>abc", "def</think>[SILENT]")],
            "[SILENT]",
            True,
            id="control_the_same_reply_uncut",
        ),
    ],
)
async def test_a_reply_cut_inside_its_thinking_is_read_with_the_whole_thought_out(
    workspace, monkeypatch, origin, script, final, silent
):
    """The reply the turn ends on is the joined text with its think blocks taken out, read as a reply with
    no cut is: a block the cut split is still a block, so neither the reasoning nor a marker after it is
    delivered as the answer, and a continuation is not read on its own when it only makes sense joined."""
    _served(monkeypatch, script())

    out, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), origin)

    assert out == final and outcome.silent is silent
    assert bool(last.get("_silent")) is silent
    assert last["content"] == final
    if silent:
        assert "[SIL" not in "".join(streamed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,max_iterations,final,silent",
    [
        pytest.param(
            lambda: [_DyingStream("<think>abc"), _DyingStream("def</think>[SILENT]"), _unfinished_empty_stream()],
            10,
            "[SILENT]",
            True,
            id="a_failed_continuation",
        ),
        pytest.param(
            lambda: [_DyingStream("<think>abc"), _DyingStream("def</think>Four"), _unfinished_empty_stream()],
            10,
            "Four\n\n" + PARTIAL_STREAM_NOTE,
            False,
            id="a_failed_continuation_after_an_answer",
        ),
        pytest.param(
            lambda: [_DyingStream(text) for text in ("<think>a", "b</think>[S", "ILEN", "T]")],
            10,
            "[SILENT]",
            True,
            id="the_spent_continuations",
        ),
        pytest.param(
            lambda: [_DyingStream("<think>abc"), _DyingStream("def</think>[SILENT]")],
            2,
            "[SILENT]",
            True,
            id="a_budget_that_stops_the_turn",
        ),
    ],
)
async def test_every_exit_on_a_cut_thought_reads_the_reply_with_the_thought_out(
    workspace, monkeypatch, script, max_iterations, final, silent
):
    _served(monkeypatch, script())
    _recorded_sleeps(monkeypatch)

    out, outcome, last, streamed = await _ends_on(_litellm_agent(workspace, max_iterations=max_iterations), Origin.USER)

    assert out == final and outcome.silent is silent
    assert bool(last.get("_silent")) is silent
    assert "<think>" not in out


_A_THOUGHT_UNCUT = [lambda: _finished_stream("<think>abc", "def</think>")]
_A_THOUGHT_CUT = [lambda: _DyingStream("<think>abc"), lambda: _finished_stream("def</think>")]
# The continuation only closes the thought: on its own, the debris of one.
_A_THOUGHT_CUT_AT_ITS_CLOSE = [lambda: _DyingStream("<think>abc"), lambda: _finished_stream("</think>")]
_THOUGHTS = pytest.mark.parametrize(
    "thought", [_A_THOUGHT_UNCUT, _A_THOUGHT_CUT, _A_THOUGHT_CUT_AT_ITS_CLOSE], ids=["uncut", "cut", "cut_at_its_close"]
)


@pytest.mark.asyncio
@_THOUGHTS
async def test_a_reply_that_is_only_a_thought_is_prefilled_whether_or_not_a_cut_split_it(
    workspace, monkeypatch, thought
):
    """Joined, the cut reply is the uncut one: a thought and no answer. It takes the thinking-only path
    -- the thought re-fed so the model goes on into the answer -- and not the end of the turn."""
    calls = _served(monkeypatch, [*(make() for make in thought), _finished_stream("Four.")])

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta
    )

    assert final == "Four." and outcome.status == "completed" and outcome.no_output is False
    prefill = calls[-1]["messages"][-1]
    assert prefill["role"] == "assistant" and prefill["content"].startswith("<think>abc")


@pytest.mark.asyncio
@_THOUGHTS
async def test_a_proactive_turn_shows_only_the_answer_a_thought_was_prefilled_into(workspace, monkeypatch, thought):
    """A proactive turn holds its whole call, and what a cut held is dropped with the cut once the thought
    is read as the uncut one: only the answer the prefill draws goes out, as when no cut split it."""
    _served(monkeypatch, [*(make() for make in thought), _finished_stream("Report.")])

    final, outcome, _last, streamed = await _ends_on(_litellm_agent(workspace), Origin.CRON)

    assert final == "Report." and outcome.status == "completed"
    assert "".join(streamed) == "Report."


@pytest.mark.asyncio
async def test_a_marker_its_continuation_finished_reports_the_thought_its_step_showed(workspace, monkeypatch):
    """A cut answer's continuation is drawn in the step the cut call opened, so what that step showed
    before the marker -- here the thought, ahead of a marker the cut split -- counts across both calls."""
    _served(monkeypatch, [_DyingStream("<think>a</think> [SIL"), _finished_stream("ENT]")])
    started: list[int] = []

    async def _step(index: int) -> None:
        started.append(index)

    final, outcome, _last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER, on_episode_start=_step)

    assert outcome.silent is True and len(started) == 1
    assert "".join(streamed) == outcome.shown == "<think>a</think>"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,shown,steps",
    [
        pytest.param(
            lambda: [_finished_stream("<think>a", "b</think>", "[SILENT]")], "<think>ab</think>", 1, id="uncut"
        ),
        pytest.param(
            lambda: [_DyingStream("<think>a"), _DyingStream("b</think>"), _finished_stream("[SILENT]")], "", 2, id="cut"
        ),
    ],
)
async def test_a_marker_after_a_thought_the_cuts_closed_is_the_reply(workspace, monkeypatch, script, shown, steps):
    """With nothing but a thought before it, the marker that continues it is the whole reply, not a
    continuation that adds nothing: the turn ends silent as the uncut reply does. What the reply
    reports having shown is its own step's: uncut, the thought it opened with; cut, nothing, since a
    thought the cuts closed is answered as a thinking-only reply, and the marker comes in a call and
    a step of its own."""
    _served(monkeypatch, script())
    started: list[int] = []

    async def _step(index: int) -> None:
        started.append(index)

    final, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER, on_episode_start=_step)

    assert final == "[SILENT]" and outcome.silent is True
    assert last.get("_silent") is True
    assert "".join(streamed) == "<think>ab</think>"
    assert len(started) == steps
    assert outcome.shown == shown


@pytest.mark.asyncio
@_THOUGHTS
async def test_a_reply_that_stays_only_a_thought_fails_whether_or_not_a_cut_split_it(workspace, monkeypatch, thought):
    """Every move spent on a thought with no answer fails the turn the same way, cut or not: never a
    success with no text."""
    calls = _served(
        monkeypatch, [*(make() for make in thought), *(_finished_stream("<think>more</think>") for _ in range(4))]
    )
    _recorded_sleeps(monkeypatch)
    agent = _litellm_agent(workspace)

    with pytest.raises(AnswerlessTurnError) as failed:
        await agent._process_message(_turn(), session_key="s1", on_token_delta=_Sink().delta)

    assert str(failed.value).startswith(THINKING_ONLY_FAILURE)
    moves = calls[len(thought) :]
    assert [(c["messages"][-1]["role"], c.get("reasoning_effort")) for c in moves] == [
        ("assistant", None),
        ("assistant", None),
        ("user", "high"),
        ("user", "low"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,said",
    [
        pytest.param(
            lambda: [_preamble_then_tool_stream("<think>abcdef</think>Let me look.")],
            "<think>abcdef</think>Let me look.",
            id="thought_uncut",
        ),
        pytest.param(
            lambda: [_DyingStream("<think>abc"), _preamble_then_tool_stream("def</think>Let me look.")],
            "<think>abcdef</think>Let me look.",
            id="thought_cut",
        ),
        pytest.param(lambda: [_preamble_then_tool_stream("Let me look. ")], "Let me look. ", id="words_uncut"),
        pytest.param(lambda: [_DyingStream("Let me look. "), _tool_stream()], "Let me look. ", id="words_cut"),
    ],
)
async def test_a_call_after_a_cut_files_its_row_as_the_uncut_call_does(workspace, monkeypatch, script, said):
    """The row a tool call is filed on keeps the words beside the call as they came, inline thought and
    all, and a cut that split them makes no difference to what history keeps."""
    calls = _served(monkeypatch, [*script(), _finished_stream("There is one file.")])

    final, _used, messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta
    )

    assert final == "There is one file."
    assert [m.get("content") for m in messages if m.get("tool_calls")] == [said]


@pytest.mark.asyncio
async def test_a_stray_closing_think_tag_after_a_cut_marker_shows_none_of_it(workspace, monkeypatch):
    """A continuation that is only a closing think tag with no block open adds nothing, as the loop reads
    it, so the marker the cut carried ends the turn silent and the gate shows none of it."""
    _served(monkeypatch, [_DyingStream("[SILENT]"), _finished_stream("</think>")])

    out, outcome, last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER)

    assert out == "[SILENT]" and outcome.silent is True
    assert streamed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,final",
    [
        pytest.param(lambda: [_finished_stream("<think>abc")], "<think>abc", id="uncut"),
        pytest.param(
            lambda: [_DyingStream("<think>abc"), _unfinished_empty_stream()],
            "<think>abc\n\n" + PARTIAL_STREAM_NOTE,
            id="cut_then_a_failed_continuation",
        ),
    ],
)
async def test_a_thought_never_closed_is_read_as_text_cut_or_not(workspace, monkeypatch, script, final):
    """Only a closed think block comes out of a reply; one never closed is its text, with no cut as after
    one."""
    _served(monkeypatch, script())
    _recorded_sleeps(monkeypatch)

    out, outcome, _last, _streamed = await _ends_on(_litellm_agent(workspace), Origin.USER)

    assert out == final and outcome.silent is False


@pytest.mark.asyncio
async def test_an_ordinary_cut_answer_streams_as_it_did(workspace, monkeypatch):
    """The control: a person's answer is out from its first letter, and its continuation follows as it comes."""
    _served(monkeypatch, [_DyingStream("The answer is "), _finished_stream("42", ".")])

    final, outcome, _last, streamed = await _ends_on(_litellm_agent(workspace), Origin.USER)

    assert final == "The answer is 42." and outcome.silent is False
    assert streamed == ["The answer is ", "42", "."]


class _DiesAfterItsUsage(LLMProvider):
    """Streams an answer with the usage a provider can report before the end, then the connection drops."""

    def __init__(self) -> None:
        super().__init__(api_key="test")

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, model=None, **_kw):
        yield ChatDelta(content="The answer is 4", usage={"prompt_tokens": 6000, "completion_tokens": 7})
        raise ConnectionError("connection reset by peer")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_turn_that_ends_on_a_cut_answer_keeps_the_window_its_call_measured(workspace):
    """A resume reads the window from the newest reply that carries a reading, so the reply a cut
    answer ends on carries the reading its call reported, as every other reply does."""
    from raven.agent.loop._shared import _CONTEXT_USED_KEY

    sink = _Sink()
    final, _used, messages, outcome = await _make_agent(
        workspace, _DiesAfterItsUsage(), max_iterations=1
    )._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert outcome.status == "interrupted"
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)
    assert messages[-1].get(_CONTEXT_USED_KEY) == 6007


class _ReadsTheReply(AgentHook):
    """An ``after_iteration`` hook that writes down the reply it is handed, as one that checks it does."""

    def __init__(self) -> None:
        self.read: list[str | None] = []

    @property
    def name(self) -> str:
        return "ReadsTheReply"

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        self.read.append(getattr(ctx.response, "content", None))
        return HookDecision()


@pytest.mark.asyncio
async def test_after_iteration_hooks_read_the_whole_answer_after_a_continuation(workspace, monkeypatch):
    """A hook reads the reply the turn keeps -- a deck engine looks in it for the path it wrote. After
    a cut answer was continued, that is the answer joined, not the continuation's fragment of it."""
    _served(monkeypatch, [_DyingStream("The deck is at out/deck.pptx and "), _finished_stream("it has 12 slides.")])
    reads = _ReadsTheReply()

    final, _used, _messages, _outcome = await _litellm_agent(workspace, hooks=[reads])._run_agent_loop(
        _seed(), on_token_delta=_Sink().delta
    )

    assert final == "The deck is at out/deck.pptx and it has 12 slides."
    assert reads.read == [final]


@pytest.mark.asyncio
async def test_a_cut_answer_is_called_partial_when_recovery_is_switched_off(workspace, monkeypatch):
    """With recovery off nothing asks the model to go on, which is the exhausted case with its
    continuations spent at zero: the reader gets what streamed and the note says it is not the whole
    of it. Delivered as an ordinary turn, a cut answer would pass for a finished one."""
    calls = _served(monkeypatch, [_DyingStream("Hello "), _finished_stream("world.")])
    agent = _litellm_agent(workspace, limits=RecoveryLimits(enabled=False))
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    note = "\n\n" + PARTIAL_STREAM_NOTE
    assert len(calls) == 1, "nothing asked the model to go on"
    assert final == "Hello" + note, "trimmed the way the exhausted path trims it, then the note"
    assert outcome.status == "interrupted" and outcome.error is None
    assert sink.text == ["Hello ", note], "the reader saw the words once and the note once"
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", final)


@pytest.mark.asyncio
async def test_a_whole_body_that_lacks_a_finish_is_delivered_as_it_stands(workspace):
    """Only a stream can be cut: a plain call hands back the whole body, finish or none."""

    class _NoFinish(LLMProvider):
        def __init__(self):
            super().__init__(api_key="test")
            self.calls = 0

        async def chat(self, messages, tools=None, model=None, **_kw):
            self.calls += 1
            return LLMResponse(content="the whole thing", finish_reason="unknown")

        def get_default_model(self) -> str:
            return "stub"

    provider = _NoFinish()

    final, _used, _messages, outcome = await _make_agent(workspace, provider)._run_agent_loop(_seed())

    assert final == "the whole thing" and outcome.status == "completed"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_a_cut_answer_that_goes_on_to_call_a_tool_keeps_its_partial_on_that_step(workspace, monkeypatch):
    """The partial belongs to the step that was cut: once the model acts instead of finishing it, it is
    not the start of the answer, but it is what that step said beside its call. The reader saw it there,
    so the session files it there, and a reload shows the words above the call rather than an empty row."""
    from raven.rpc.methods.session import _map_to_wire

    calls = _served(
        monkeypatch, [_DyingStream("Let me look. "), _tool_stream(), _finished_stream("There is one file.")]
    )
    agent = _litellm_agent(workspace)
    sink = _Sink()

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta)

    assert len(calls) == 3
    assert out == ("There is one file.", [])
    assert "".join(sink.text) == "Let me look. There is one file."
    rows = agent.sessions.get_or_create("s1").messages
    assert [(m["role"], m.get("content"), bool(m.get("tool_calls"))) for m in rows] == [
        ("user", "hi", False),
        ("assistant", "Let me look. ", True),
        ("tool", rows[2]["content"], False),
        ("assistant", "There is one file.", False),
    ]
    assert _map_to_wire(rows, "s1")[1]["text"] == "Let me look. "


@pytest.mark.asyncio
async def test_a_held_reply_is_released_before_its_continuation_and_the_note_follows_it(workspace, monkeypatch):
    """With a hook that can send a reply back, a reply's deltas are held until it is kept. The
    partial is the answer so far, so it goes out before the call that continues it -- and the note
    after everything, once."""
    _served(monkeypatch, [_DyingStream(text) for text in ("The ", "answer ", "is ", "42")])
    agent = _litellm_agent(workspace, hooks=[_Holds()])
    sink = _Sink()

    final, _used, _messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert outcome.status == "interrupted"
    assert "".join(sink.text) == "The answer is 42" + "\n\n" + PARTIAL_STREAM_NOTE == final


class _WrapUpDiesAfterWords(LLMProvider):
    """Calls a tool while tools are offered; the wrap-up that follows streams a few words and dies.

    ``death`` is raised after the words, or None for a stream that reports its failure as the
    terminal delta, which is what the Anthropic adapter does with one.
    """

    def __init__(self, death: Exception | None) -> None:
        super().__init__(api_key="test")
        self.death = death
        self.calls = 0

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, **_kw):
        self.calls += 1
        if tools:
            call = {"index": 0, "id": "t1", "function": {"name": "no_such_tool", "arguments": "{}"}}
            yield ChatDelta(content=None, tool_call_delta={"tool_calls": [call]})
            yield ChatDelta(content=None, finish_reason="tool_calls")
            return
        yield ChatDelta(content="Summary so far: I looked at")
        if self.death is not None:
            raise self.death
        yield ChatDelta(
            content="Error calling LLM (network@stub): connection reset",
            finish_reason="error",
            error_classification=ErrorClassification("network", retryable=True, should_fallback=True),
        )

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "death",
    [ConnectionError("connection reset by peer"), TimeoutError(), None],
    ids=["raised", "stalled", "error-delta"],
)
async def test_a_wrap_up_cut_after_its_words_ends_on_the_static_line(workspace, death):
    """The wrap-up is one call with no continuation behind it, so its words are the reply or
    nothing. A stream that died after showing some of them came back as the answer so far, and
    the wrap-up delivered the fragment as the turn's final word and saved it: the recovery of
    the answering call, in a place that has none. It fails as it always did, and the turn ends
    on the static line."""
    provider = _WrapUpDiesAfterWords(death)
    agent = _make_agent(workspace, provider, max_iterations=1)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    fallback = _MAX_ITER_STATIC_FALLBACK.format(n=1)
    assert provider.calls == 2, "the step that spent the budget and the wrap-up: nothing asked the model to go on"
    assert outcome.status == "interrupted"
    assert final == fallback
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", fallback)
    assert sink.text[-1] == fallback, "the static line reaches a reader whose stream already showed the cut words"


class _WrapUpLoopsInlineProvider(LLMProvider):
    """Spends the tool budget, then streams a looping inline thought as its wrap-up."""

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(self, *args, **kwargs):  # pragma: no cover - the streaming path is under test
        raise AssertionError("the streaming path is the one under test")

    async def chat_stream(self, messages, tools=None, **_kw):
        self.calls += 1
        if tools:
            call = {"index": 0, "id": "t1", "function": {"name": "no_such_tool", "arguments": "{}"}}
            yield ChatDelta(content=None, tool_call_delta={"tool_calls": [call]})
            yield ChatDelta(content=None, finish_reason="tool_calls")
            return
        body = _looping_inline_body()
        for i in range(0, len(body), 200):
            yield ChatDelta(content=body[i : i + 200])
        yield ChatDelta(content=None, finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_wrap_up_that_loops_its_inline_thought_ends_on_the_static_line(workspace):
    """A streaming wrap-up stopped on a repeating inline thought leaves its unclosed
    ``<think>`` text in content. That is the dropped thought, not the wrap-up, so the
    turn ends on the static line instead of delivering the thought as its answer."""
    provider = _WrapUpLoopsInlineProvider()
    agent = _make_agent(workspace, provider, max_iterations=1)
    sink = _Sink()

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=sink.delta)

    fallback = _MAX_ITER_STATIC_FALLBACK.format(n=1)
    assert provider.calls == 2, "the step that spent the budget and the wrap-up"
    assert outcome.status == "interrupted"
    assert final == fallback
    assert "shattered.io" not in final
    assert "shattered.io" not in str(messages)
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", fallback)
    assert sink.text[-1] == fallback


@pytest.mark.asyncio
async def test_a_cut_answer_continued_by_a_looping_inline_thought_keeps_its_partial(workspace, monkeypatch):
    """A continuation whose thought loops inline leaves unclosed ``<think>`` text in
    content. The cut answer already streamed stays the reply: the dropped thought is
    neither joined to it nor persisted as the answer."""
    calls = _served(monkeypatch, [_DyingStream("The answer is 42"), _looping_inline_stream()])
    agent = _litellm_agent(workspace)

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=_Sink().delta)

    assert len(calls) == 2, "the cut call and its continuation"
    assert final == "The answer is 42"
    assert "shattered.io" not in final
    assert "shattered.io" not in str(messages)
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", "The answer is 42")
    assert outcome.status == "completed" and outcome.error is None


@pytest.mark.asyncio
async def test_with_recovery_off_a_looping_inline_thought_delivers_nothing(workspace, monkeypatch):
    """With recovery off the looped reply is taken at its word, and its word is no
    visible answer: the unclosed inline thought is not delivered or persisted."""
    calls = _served(monkeypatch, [_looping_inline_stream()])
    agent = _litellm_agent(workspace, limits=RecoveryLimits(enabled=False))

    final, _used, messages, outcome = await agent._run_agent_loop(_seed(), on_token_delta=_Sink().delta)

    assert len(calls) == 1
    assert final is None
    assert outcome.no_output is True and outcome.error is None
    assert outcome.failure == "thinking_only"
    assert "shattered.io" not in str(messages)


# --------------------------------------------------------------------------- #
# loop: plain empty -> retry -> recover                                        #
# --------------------------------------------------------------------------- #


class _EmptyThenAnswerProvider(LLMProvider):
    def __init__(self, empties: int = 2):
        super().__init__(api_key="test")
        self._empties = empties
        self.calls = 0

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        if self.calls <= self._empties:
            return LLMResponse(content="", finish_reason="stop")
        return LLMResponse(content="real answer", finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_empty_then_recovers_and_does_not_persist_scaffolding(workspace):
    provider = _EmptyThenAnswerProvider(empties=2)
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert out is not None
    assert out[0] == "real answer"  # recovered, not the canned dud reply
    assert provider.calls == 3  # 2 empty retries + the recovered call
    # synthetic scaffolding must not be persisted into session history
    session = agent.sessions.get_or_create("s1")
    for m in session.messages:
        assert not m.get("_recovery_synthetic")


# --------------------------------------------------------------------------- #
# loop: thinking-only -> prefill -> recover                                    #
# --------------------------------------------------------------------------- #


class _ThinkingThenAnswerProvider(LLMProvider):
    def __init__(self):
        super().__init__(api_key="test")
        self.calls = 0
        self.saw_reasoning_replay = False

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(content="", reasoning_content="let me think", finish_reason="stop")
        # the prefill re-feeds the prior reasoning as a synthetic assistant turn
        if any(m.get("_recovery_synthetic") for m in messages):
            self.saw_reasoning_replay = True
        return LLMResponse(content="final answer", finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_thinking_only_recovers_via_prefill(workspace):
    provider = _ThinkingThenAnswerProvider()
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert out is not None
    assert out[0] == "final answer"
    assert provider.saw_reasoning_replay is True
    session = agent.sessions.get_or_create("s1")
    for m in session.messages:
        assert not m.get("_recovery_synthetic")


# --------------------------------------------------------------------------- #
# loop: reasoning cut at the ceiling -> prefill -> the continuation's head      #
# --------------------------------------------------------------------------- #


def test_a_mid_sentence_head_is_cut_and_an_answer_opening_is_kept():
    from raven.agent.loop.recovery import cut_reasoning_head

    junk = " Lägg in an token. Let me start researching.\n\n## Answer\nfinal"
    assert cut_reasoning_head(junk) == "Let me start researching.\n\n## Answer\nfinal"
    assert cut_reasoning_head("so the answer is\n## Answer\nfinal") == "## Answer\nfinal"
    # Openings that read as content are left whole: a heading, a list, a sentence.
    for whole in ("## Answer\nfinal", "- first\n- second", "Yes. It does.", "1. step one\n2. step two"):
        assert cut_reasoning_head(whole) == whole
    # A fragment with nothing after it, or one longer than a fragment could be, stays.
    assert cut_reasoning_head(" trailing thought.") == " trailing thought."
    assert cut_reasoning_head(" " + "x" * 300 + ". rest") == " " + "x" * 300 + ". rest"
    assert cut_reasoning_head("") == "" and cut_reasoning_head(None) is None
    # CJK has no case, so a continuation opening directly on it is left whole; the
    # CJK stops end a fragment the gate did admit (leading whitespace, or a lowercase
    # Latin word running into CJK text) instead of letting it run to a Latin period.
    han_answer = "\u597d\u7684\u3002\u6211\u5f00\u59cb\u7814\u7a76\u3002"
    assert cut_reasoning_head(han_answer) == han_answer
    assert cut_reasoning_head(" " + han_answer) == han_answer[3:]
    assert cut_reasoning_head("so \u7b54\u6848\u662f\u3002\n## \u7b54\u6848") == "## \u7b54\u6848"


@pytest.mark.asyncio
async def test_the_gate_streams_what_the_stored_content_keeps():
    """The reader must see exactly what the session keeps: deltas are held until
    the head rule can be decided, then released with the fragment removed."""
    from raven.agent.loop.recovery import ContinuationGate, cut_reasoning_head

    async def run(deltas: list[str]) -> str:
        seen: list[str] = []

        async def deliver(text: str) -> None:
            seen.append(text)

        gate = ContinuationGate(deliver)
        for d in deltas:
            await gate(d)
        await gate.finish()
        return "".join(seen)

    deltas = [" Lägg in", " an token.", " Let me", " start.\n\n## Answer\nfinal"]
    assert await run(deltas) == cut_reasoning_head("".join(deltas)) == "Let me start.\n\n## Answer\nfinal"
    # Nothing is released before the rule can be decided.
    seen: list[str] = []

    async def deliver(text: str) -> None:
        seen.append(text)

    gate = ContinuationGate(deliver)
    await gate(" Lägg in")
    await gate(" an token.")
    assert seen == [], "a boundary with nothing after it is not yet decidable"
    await gate(" Let")
    assert seen == ["Let"]
    await gate(" me")
    assert seen == ["Let", " me"]
    # A continuation that never reaches a boundary is delivered whole at the end.
    assert await run([" a fragment with no end"]) == " a fragment with no end"
    assert await run(["## Answer\n", "final"]) == "## Answer\nfinal"


class _CutThinkingThenAnswerProvider(LLMProvider):
    def __init__(self):
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(content="", reasoning_content="let me think about the tok", finish_reason="length")
        return LLMResponse(
            content=" Lägg in an token. Let me start researching.\n\n## Answer\nfinal", finish_reason="stop"
        )

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_continuation_after_cut_reasoning_loses_its_mid_thought_head(workspace):
    """2026-09-08: a 131072-token reasoning run hit the ceiling, the prefill fed
    it back, and the continuation's first clause reached the reader as the head
    of the answer."""
    provider = _CutThinkingThenAnswerProvider()
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert out is not None
    assert out[0] == "Let me start researching.\n\n## Answer\nfinal"
    session = agent.sessions.get_or_create("s1")
    stored = [m for m in session.messages if m.get("role") == "assistant"]
    assert stored and stored[-1]["content"] == "Let me start researching.\n\n## Answer\nfinal"


@pytest.mark.asyncio
async def test_a_continuation_after_complete_reasoning_is_left_whole(workspace):
    """Reasoning that ended on its own (``stop``) was not cut, so the continuation
    opens where the model meant it to; the head rule is for the ceiling case."""

    class _Whole(_CutThinkingThenAnswerProvider):
        async def chat(
            self,
            messages,
            tools=None,
            model=None,
            max_tokens=4096,
            temperature=0.7,
            reasoning_effort=None,
            tool_choice=None,
        ):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content="", reasoning_content="let me think", finish_reason="stop")
            return LLMResponse(content=" lowercase start. Then the rest.", finish_reason="stop")

    agent = _make_agent(workspace, _Whole())
    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )
    assert out is not None and out[0] == "lowercase start. Then the rest."


# --------------------------------------------------------------------------- #
# loop: persistently empty is bounded then falls back                          #
# --------------------------------------------------------------------------- #


class _AlwaysEmptyProvider(LLMProvider):
    def __init__(self):
        super().__init__(api_key="test")
        self.calls = 0
        self.efforts: list[str | None] = []

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        self.efforts.append(reasoning_effort)
        return LLMResponse(content="", finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_an_exhausted_recovery_ends_the_turn_with_error_status(workspace):
    """The status the caller reads, which used to say ``completed``.

    ``LoopOutcome.status`` is the loop's own word on whether the turn produced
    anything; the neighbouring provider-error exit sets ``"error"`` and this one
    used to leave the initialised ``"completed"`` in place.
    """
    provider = _AlwaysEmptyProvider()
    agent = _make_agent(workspace, provider, limits=RecoveryLimits())

    _final, _used, messages, outcome = await agent._run_agent_loop([{"role": "user", "content": "hi"}])

    assert provider.calls == 4, "one call and the three resends the budget allows"
    assert outcome.status == "error"
    # And the words the caller fails the turn on, beside the status: without them
    # the caller reads an errored turn as one that simply had nothing to say.
    assert outcome.error == EMPTY_REPLY_FAILURE
    assert outcome.no_output is True
    # Like the provider-error exit beside it, the failure text is not persisted
    # into history: an error reply in the transcript poisons the next request.
    assert not any(m.get("role") == "assistant" for m in messages)


def test_the_anthropic_wire_tells_the_step_down_rungs_apart():
    """A step-down only pays for itself if the request it sends differs from the one that came back.

    On the Anthropic Messages wire ``minimal`` and ``low`` serialize to one request, which is why a
    step-down asks the provider what a rung sends. It lands only on ``high`` and ``low``, and those
    are two requests there, neither of them the unstated one a turn starts from.
    """
    from raven.agent.loop.turn_path import _reasoning_wire_keys
    from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider

    for model in ("claude-opus-4-5", "claude-opus-5"):
        provider = AnthropicMessagesProvider(api_key="k", default_model=model)
        wire = _reasoning_wire_keys(provider, model)
        assert wire is not None
        assert len({wire(None), wire("high"), wire("low")}) == 3, f"{model}: every rung sent is its own request"
        assert next_step_down(None, wire) == "high"
        assert next_step_down("high", wire) == "low"
        assert next_step_down("low", wire) is None


def test_a_wire_that_sends_the_label_verbatim_skips_no_rung():
    """The chat and responses wires send the effort as the caller named it, so
    the labels stand on their own and nothing is skipped."""
    wire = LLMProvider.reasoning_wire_keys
    shape = lambda effort: repr(wire(None, "m", effort))  # noqa: E731 - one expression, read once

    assert shape("high") != shape("low")
    assert next_step_down(None, shape) == "high"
    assert next_step_down("high", shape) == "low"


def test_a_provider_that_cannot_answer_leaves_the_descent_on_the_labels():
    """A test double or an older adapter: no method, no shape, previous behaviour."""
    from raven.agent.loop.turn_path import _reasoning_wire_keys

    assert _reasoning_wire_keys(SimpleNamespace(), "m") is None
    assert next_step_down("max", None) == "high"

    def raises(_effort):
        raise RuntimeError("no")

    broken = _reasoning_wire_keys(SimpleNamespace(reasoning_wire_keys=lambda *a: raises(a)), "m")
    assert broken is not None
    assert next_step_down("max", broken) == "high", "an unanswerable question is not a same request"


@pytest.mark.asyncio
async def test_the_plain_empty_retry_leaves_the_effort_alone(workspace):
    """A retry that changes the effort is a guess, and the guesses were the harm.

    The ladder this replaced lowered the effort on every plain empty reply, one
    rung per retry down to ``minimal``, which Codex refuses with an HTTP 400. A
    plain empty reply carries no reasoning to blame, so nothing in it says the
    effort is at fault: the request goes back as it was.
    """
    provider = _AlwaysEmptyProvider()
    agent = _make_agent(workspace, provider, limits=RecoveryLimits())

    await _run_answerless(agent)

    assert provider.efforts == [None, None, None, None]


@pytest.mark.asyncio
async def test_recovery_disabled_fails_the_turn_without_asking_again(workspace):
    """Switching the recovery off buys fewer calls, not a manufactured answer.

    The turn still has nothing to say, and the canned "no response to give" line
    it used to return is what let a dead turn be filed as a finished one. So this
    exit fails too -- with a sentence of its own, because there are no budgets
    here to count.
    """
    provider = _AlwaysEmptyProvider()
    agent = _make_agent(workspace, provider, limits=RecoveryLimits(enabled=False))

    failure = await _run_answerless(agent)

    assert provider.calls == 1  # no retries when disabled
    assert failure == "The model returned no content, and this turn's empty-response recovery is switched off."


# ---------------------------------------------------------------------------
# Tag debris counts as empty, so recovery still runs
# ---------------------------------------------------------------------------


def test_lone_closing_think_tag_reads_as_empty() -> None:
    """A cut-off inline reasoning block leaves an opener-less closing tag.

    The paired-block substitution finds nothing to remove, so an
    eleven-character string reaches the recovery check looking like a real
    answer -- recovery is skipped and the tag is what the user sees.
    """
    for debris in ("</mm:think>", "</think>", "</thinking>", "</mm:think></mm:think>"):
        assert AgentLoop._strip_think(debris) is None, debris


def test_paired_namespaced_block_reads_as_empty() -> None:
    """A complete but empty namespaced block is debris too."""
    assert AgentLoop._strip_think("<mm:think></mm:think>") is None


def test_text_mentioning_a_tag_is_left_alone() -> None:
    """Debris detection must not eat an answer that talks about tags.

    The check asks whether anything survives removing the tags, and does not
    rewrite the text it returns.
    """
    said = "The model emits </think> at the end of its reasoning."
    assert AgentLoop._strip_think(said) == said


def test_real_content_after_a_think_block_survives() -> None:
    """The existing paired-block behaviour is unchanged."""
    assert AgentLoop._strip_think("<think>reasoning</think>the answer") == "the answer"


# ---------------------------------------------------------------------------
# Inline-thinking detection: namespaced and orphan spellings
# ---------------------------------------------------------------------------


def test_inline_thinking_detects_namespaced_and_orphan_tags() -> None:
    """The scan decides whether a turn produced reasoning at all.

    An opener-only pattern misses both shapes a truncated turn actually
    produces: a vendor-namespaced tag, and a closing tag whose opener the
    backend swallowed. Missing them classifies a reasoning-only turn as a real
    answer, which is exactly the recovery this module exists to trigger.
    """
    from raven.agent.loop.recovery import has_inline_thinking

    assert has_inline_thinking("<mm:think>weighing options</mm:think>")
    assert has_inline_thinking("weighing options</think>")
    assert has_inline_thinking("<think>weighing options</think>")


def test_inline_thinking_ignores_prose_about_thinking() -> None:
    """No tag, no detection -- the word alone must not trigger recovery."""
    from raven.agent.loop.recovery import has_inline_thinking

    assert not has_inline_thinking("I was thinking about the reasoning behind it")
    assert not has_inline_thinking("")
    assert not has_inline_thinking(None)


def test_paired_namespaced_block_is_stripped_not_shown() -> None:
    """A complete block must not reach the user because of its prefix.

    Debris detection and the orphan split both match tags by shape, so a
    literal-only pattern here was the one place a vendor spelling still got
    through -- and it got through in the worst form: a whole reasoning block
    rendered as if it were the answer.
    """
    assert AgentLoop._strip_think("<mm:think>weighing options</mm:think>the answer") == "the answer"
    assert AgentLoop._strip_think("<thinking>weighing</thinking>the answer") == "the answer"


def test_a_mismatched_pair_is_not_treated_as_a_block() -> None:
    """Deleting between two unrelated tags would take real content with it."""
    text = "<think>weighing</thinking>the answer"

    assert AgentLoop._strip_think(text) == text


def test_one_end_namespaced_is_still_one_block() -> None:
    """A backend that stamps only one end still wrote a single block."""
    assert AgentLoop._strip_think("<mm:think>weighing</think>the answer") == "the answer"


# --------------------------------------------------------------------------- #
# the transport verdict must not pre-empt this recovery                        #
# --------------------------------------------------------------------------- #
#
# The loop breaks the turn on `finish_reason == "error"` *before*
# `reply_kind` runs, so anything that reports an empty response as
# an error takes every mode in this file out of service. The tests above stub
# `chat` directly and so never reach the provider's response exit, which is
# where such a verdict is reached -- these go through it on purpose.


class _SilentAfterToolProvider(LiteLLMProvider):
    """Calls a tool, comes back with nothing, and answers once nudged.

    The shape `recovery.py` documents as the common weak-model dud: honest
    usage, no text. Built through the real `_parse_response` so a verdict at
    that exit is in the path.
    """

    def __init__(self) -> None:
        with (
            patch("raven.providers.litellm_provider.litellm"),
            patch.object(LiteLLMProvider, "_setup_env"),
        ):
            super().__init__(api_key="sk-test", provider_name="openrouter")
        self.calls = 0
        self.nudged = False

    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, messages, tools=None, model=None, **kw):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                content="",
                finish_reason="tool_calls",
                tool_calls=[ToolCallRequest(id="c1", name="list_dir", arguments={"path": "."})],
                usage={"prompt_tokens": 900, "total_tokens": 910},
            )
        if any(m.get("content") == POST_TOOL_NUDGE for m in messages):
            self.nudged = True
            return LLMResponse(content="here are the files", finish_reason="stop")
        # Empty, and billed truthfully: a model that said nothing, not a
        # request that never arrived.
        return self._parse_response(
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=None, tool_calls=None, reasoning_content=None),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=2900, completion_tokens=1, total_tokens=2901),
            ),
            sent_chars=12000,
        )


@pytest.mark.asyncio
async def test_a_silent_model_after_a_tool_still_reaches_the_nudge(workspace):
    """Honest usage means the loop keeps ownership of the silence.

    Reported as an error instead, this turn would end on the spot -- and the
    error would claim a transport failure, which for this response is simply
    untrue.
    """
    provider = _SilentAfterToolProvider()
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="list the files",
        ),
        session_key="s1",
    )

    assert out is not None
    assert provider.nudged is True, "the nudge never happened; the empty turn was taken as an error"
    assert out[0] == "here are the files"


# --------------------------------------------------------------------------- #
# unit: which providers accept an assistant prefill                            #
# --------------------------------------------------------------------------- #


def test_base_provider_accepts_an_assistant_prefill_by_default():
    provider = _AlwaysEmptyProvider()
    assert provider.supports_assistant_prefill("some/model") is True
    assert provider.supports_assistant_prefill(None) is True


def test_litellm_provider_refuses_an_assistant_prefill_for_anthropic_models():
    """Same judgement that decides whether thinking_blocks go on the wire.

    The illegal request is exactly "trailing assistant message + thinking
    blocks", so the two must be decided by one rule or they drift apart.
    """
    provider = LiteLLMProvider(api_key="test-key", default_model="openai/gpt-4o")
    assert provider.supports_assistant_prefill("anthropic/claude-opus-5") is False
    assert provider.supports_assistant_prefill("claude-opus-4-5") is False
    assert provider.supports_assistant_prefill("openrouter/anthropic/claude-opus-5") is False


def test_litellm_provider_accepts_an_assistant_prefill_for_other_models():
    provider = LiteLLMProvider(api_key="test-key", default_model="openai/gpt-4o")
    assert provider.supports_assistant_prefill("openai/gpt-4o") is True
    assert provider.supports_assistant_prefill("deepseek/deepseek-chat") is True
    assert provider.supports_assistant_prefill(None) is True


def test_litellm_provider_answers_for_its_default_model_when_none_is_named():
    provider = LiteLLMProvider(api_key="test-key", default_model="anthropic/claude-opus-5")
    assert provider.supports_assistant_prefill() is False


def test_delegating_providers_answer_for_the_provider_they_wrap():
    """LazyProvider / PerModelProvider are the shapes the factory actually
    builds; answering from the base default would leave the guard dead in
    production."""
    from raven.providers.base import GenerationSettings
    from raven.providers.lazy import LazyProvider
    from raven.providers.per_model_provider import PerModelProvider

    inner = LiteLLMProvider(api_key="test-key", default_model="anthropic/claude-opus-5")
    lazy = LazyProvider(factory=lambda: inner, default_model="anthropic/claude-opus-5", generation=GenerationSettings())
    assert lazy.supports_assistant_prefill("anthropic/claude-opus-5") is False
    assert lazy.supports_assistant_prefill("openai/gpt-4o") is True

    routed = PerModelProvider(models=[], fallback=inner)
    assert routed.supports_assistant_prefill("anthropic/claude-opus-5") is False
    assert routed.supports_assistant_prefill("openai/gpt-4o") is True


# --------------------------------------------------------------------------- #
# loop: no request may end on an assistant message when prefill is refused     #
# --------------------------------------------------------------------------- #


class _PrefillRefusingThinkingProvider(LLMProvider):
    """Thinking-only for its first ``thinking_calls`` calls, then an answer; refuses assistant prefills."""

    def __init__(self, thinking_calls: int = 1):
        super().__init__(api_key="test")
        self.calls = 0
        self.thinking_calls = thinking_calls
        self.last_roles: list[str] = []
        self.efforts: list[str | None] = []

    def supports_assistant_prefill(self, model: str | None = None) -> bool:
        return False

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        self.last_roles.append(str(messages[-1].get("role")))
        self.efforts.append(reasoning_effort)
        if self.calls <= self.thinking_calls:
            return LLMResponse(content="", reasoning_content="let me think", finish_reason="stop")
        return LLMResponse(content="real answer", finish_reason="stop")

    def get_default_model(self) -> str:
        return "anthropic/claude-opus-5"


@pytest.mark.asyncio
async def test_no_request_ends_on_an_assistant_message_when_prefill_is_refused(workspace):
    """Protocol invariant, not just a classification: whatever the recovery
    picks, the transcript handed to a prefill-refusing provider must never end
    with an assistant turn, and the turn must still recover its answer."""
    provider = _PrefillRefusingThinkingProvider()
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert out is not None
    assert out[0] == "real answer"
    assert provider.calls == 2
    assert "assistant" not in provider.last_roles, f"a prefill went to the provider: {provider.last_roles}"


@pytest.mark.asyncio
async def test_a_prefill_refusing_provider_goes_straight_to_the_step_down(workspace):
    """It is never prefilled, so its thinking-only replies are stepped down at once -- ``high`` and
    then ``low`` -- and every request it is sent ends on a user message."""
    provider = _PrefillRefusingThinkingProvider(thinking_calls=2)
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(_turn(), session_key="s1")

    assert out is not None and out[0] == "real answer"
    assert provider.efforts == [None, "high", "low"]
    assert provider.last_roles == ["user"] * 3, f"a prefill went to the provider: {provider.last_roles}"


@pytest.mark.asyncio
async def test_a_thinking_only_failure_with_nothing_to_ask_again_claims_no_retries(workspace):
    """No prefill the provider takes, no rung below the turn's effort, no fallback model: the first
    thinking-only reply is the last, and the failure says what it was without claiming retries."""
    provider = _PrefillRefusingThinkingProvider(thinking_calls=5)
    agent = _make_agent(workspace, provider)
    agent.set_session_policy("s1", reasoning_effort="low")

    failed = await _fail(agent)

    assert provider.calls == 1, "nothing was asked again"
    assert str(failed) == (
        "The model produced only internal reasoning and no final answer. "
        "Its last reasoning, which may contain the answer:\n\nlet me think"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_between", [False, True], ids=["same_step", "after_a_tool_call"])
async def test_a_resend_of_another_empty_reply_is_not_a_retry_of_the_thinking_only_one(
    workspace, monkeypatch, tool_between
):
    """The retries a thinking-only failure claims are the ones made for it. An empty reply earlier in
    the turn was resent, and the thinking-only reply that ends the turn had nothing to ask again with
    -- its reasoning is a bare count and the effort has no rung below it -- so none was made for it."""
    hidden = _reply("", completion=4096, reasoning_tokens=4096)
    calls = _served(monkeypatch, [_reply(""), *([_tool_reply()] if tool_between else []), hidden])
    agent = _litellm_agent(workspace)
    agent.set_session_policy("s1", reasoning_effort="low")

    failed = await _fail(agent)

    assert len(calls) == (3 if tool_between else 2)
    assert str(failed) == "The model produced only internal reasoning and no final answer."


class _AlwaysCutProvider(LLMProvider):
    """Every call ends on the output ceiling having produced nothing at all."""

    def __init__(self):
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        return LLMResponse(content="", finish_reason="length")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_turn_cut_at_the_ceiling_records_it_on_the_session(workspace):
    """Recorded on the session, not on a message: this turn persists no
    assistant row at all, so a message-seated record has nowhere to land."""
    agent = _make_agent(workspace, _AlwaysCutProvider(), limits=RecoveryLimits())

    await _run_answerless(agent)

    # Recorded although the turn failed: a turn cut at the ceiling is the one
    # most likely to come back with nothing, so a marker written only on the way
    # out of a successful turn would never see the case it exists for.
    session = agent.sessions.get_or_create("s1")
    assert session.metadata.get("output_limit_turn_at") == 0


@pytest.mark.asyncio
async def test_an_answerless_turn_that_was_not_cut_records_no_output_limit(workspace):
    agent = _make_agent(workspace, _AlwaysEmptyProvider(), limits=RecoveryLimits())

    await _run_answerless(agent)

    # Said rather than left unsaid: a save merges over the record on disk, so
    # the marker is cleared by writing None. Its reader asks for an int.
    assert agent.sessions.get_or_create("s1").metadata.get("output_limit_turn_at") is None


class _CutThenAnswersProvider(LLMProvider):
    """Cut on the first call, whole on the second -- a turn that recovered."""

    def __init__(self):
        super().__init__(api_key="test")
        self.calls = 0

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(content="", finish_reason="length")
        return LLMResponse(content="the whole answer", finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_a_turn_that_recovered_from_a_cut_records_no_output_limit(workspace):
    """The fact says the run's own last word was cut, so a turn that went on to
    deliver must not carry it -- a reader told otherwise would weigh a
    completed answer as a truncated one."""
    agent = _make_agent(workspace, _CutThenAnswersProvider(), limits=RecoveryLimits())

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert out is not None and out[0] == "the whole answer"
    # Said rather than left unsaid: a save merges over the record on disk, so
    # the marker is cleared by writing None. Its reader asks for an int.
    assert agent.sessions.get_or_create("s1").metadata.get("output_limit_turn_at") is None


@pytest.mark.asyncio
async def test_a_turn_that_was_not_cut_clears_a_marker_left_by_an_earlier_one(workspace):
    """The slot has to be turn-scoped by being written OR cleared every turn.

    Scoping it by the message index alone assumes that index only grows, and
    `Session.clear()` (what `/new` calls) and `undo_last_turn` both move it
    back without touching metadata -- so an old marker can sit at an index a
    later turn's own start satisfies, and that turn gets reported as cut.
    """
    agent = _make_agent(workspace, _AlwaysEmptyProvider(), limits=RecoveryLimits())
    agent.sessions.get_or_create("s1").metadata["output_limit_turn_at"] = 0

    # And a turn that fails clears it too: the failing turn is the likeliest one
    # to be reported as cut by a marker it did not write.
    await _run_answerless(agent)

    # Said rather than left unsaid: a save merges over the record on disk, so
    # the marker is cleared by writing None. Its reader asks for an int.
    assert agent.sessions.get_or_create("s1").metadata.get("output_limit_turn_at") is None


# --------------------------------------------------------------------------- #
# the silence gate: a marker never reaches a reader                            #
# --------------------------------------------------------------------------- #


def _collecting() -> tuple[list[str], object]:
    seen: list[str] = []

    async def deliver(text: str) -> None:
        seen.append(text)

    return seen, deliver


@pytest.mark.asyncio
async def test_the_gate_lets_a_reply_through_once_it_cannot_be_a_marker():
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate("He")

    assert seen == ["He"], "a start that is no marker prefix is not held at all"
    await gate("llo")
    assert seen == ["He", "llo"], "and what follows goes straight out"


@pytest.mark.asyncio
async def test_the_gate_holds_a_marker_and_drops_it():
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in ("[SI", "LEN", "T]"):
        await gate(delta)
    assert seen == [], "every prefix of the marker is held, the whole marker included"
    gate.discard()
    await gate("!")
    await gate.release()

    assert seen == [], "nothing is delivered once the gate is discarded"


@pytest.mark.asyncio
async def test_a_held_prefix_that_was_not_a_marker_goes_out_at_the_end():
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate("[SIL")
    assert seen == []
    await gate.release()
    assert seen == ["[SIL"]
    await gate("VER]")
    assert seen == ["[SIL", "VER]"], "a released gate is open for the rest of the call"


@pytest.mark.asyncio
async def test_a_held_prefix_goes_out_whole_when_the_reply_turns_out_to_be_prose():
    """The cache and what came after leave together, so the reader sees the reply once and in order."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate("[SILENT]")
    await gate(" nothing")
    assert seen == ["[SILENT] nothing"]
    await gate(" new here")
    assert seen == ["[SILENT] nothing", " new here"]


@pytest.mark.asyncio
async def test_the_gate_holds_leading_whitespace_until_the_reply_shows_what_it_is():
    """A newline before the marker says nothing about the reply, so it is not the point of no return."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate("\n")
    await gate("[SILENT]")
    assert seen == []
    gate.discard()
    assert seen == []

    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)
    await gate("\n")
    await gate("Hello")
    assert seen == ["\nHello"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas,held",
    [
        pytest.param(["  ", "[SIL", "ENT]", "\n"], ["  ", "[SIL", "ENT]", "\n"], id="whitespace_around_the_marker"),
        pytest.param(["[SILENT]", "\n", "x"], ["[SILENT]", "\n"], id="prose_after_the_marker"),
        pytest.param(["[SIL", " ENT]"], ["[SIL"], id="whitespace_inside_the_marker"),
    ],
)
async def test_the_gate_holds_only_what_can_still_be_the_taught_marker(deltas, held):
    """A person's turn honours only ``[SILENT]`` with whitespace around it, so that is all the gate holds:
    the delta that makes the text anything else lets everything held go out with it."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in held:
        await gate(delta)
    assert seen == []
    for delta in deltas[len(held) :]:
        await gate(delta)

    assert seen == ([] if deltas == held else ["".join(deltas)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas",
    [
        pytest.param(["Sil", "ent."], id="a_word"),
        pytest.param(["No", " reply."], id="two_words"),
        pytest.param(['"No', ' reply"'], id="quoted"),
        pytest.param(["NO", "_REPLY"], id="an_untaught_marker"),
        pytest.param(["*", "NO_REPLY", "*"], id="bold_marker"),
        pytest.param(["**", "[SILENT]", "**"], id="bold_bracketed_marker"),
        pytest.param([".", "NO_REPLY"], id="stray_full_stop"),
        pytest.param(["\n\n", "-", " SILENT"], id="whitespace_and_a_dash"),
    ],
)
async def test_a_reply_that_cannot_become_the_taught_marker_is_not_held(deltas):
    """No spelling but the bracketed one ends a person's turn silent, so a reply that opens on anything
    else is shown as it arrives -- a one-word ``Silent.`` included."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in deltas:
        await gate(delta)

    assert "".join(seen) == "".join(deltas)
    assert seen[0] == deltas[0] or deltas[0].isspace(), "out at the first delta that is not whitespace"


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["42", "1.", "\u4f60", "caf\u00e9"])
async def test_a_reply_that_opens_on_a_letter_or_a_digit_is_not_held(first):
    """The taught marker opens on its bracket, so the first letter or digit already shows what the reply is."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate(first)

    assert seen == [first]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first",
    [
        pytest.param("\U0001f680", id="emoji"),
        pytest.param("╔══", id="box_drawing"),
        pytest.param("→", id="arrow"),
    ],
)
async def test_a_reply_that_opens_on_a_symbol_goes_out_at_its_first_delta(first):
    """The taught marker opens on its bracket and is forgiven only whitespace around it, so a reply
    that opens on an emoji, a box-drawing line or an arrow shows at its first delta that it is not one."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    await gate(first)
    assert seen == [first]
    await gate(" Launched")
    assert seen == [first, " Launched"]


@pytest.mark.asyncio
@pytest.mark.production_timing
async def test_a_long_hold_costs_each_delta_only_its_own_length():
    """Held text was read again whole on every delta until a letter came: 40,000 one-character
    newlines took 23 seconds of the event loop. Each delta is read on its own now, so the run is
    quick and still held -- blank lines before a marker, and after it."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    started = time.thread_time()
    for _ in range(40_000):
        await gate("\n")
    await gate("[SILENT]")
    for _ in range(40_000):
        await gate("\n")
    elapsed = time.thread_time() - started

    assert seen == [], "blank lines and a marker are all still held"
    assert elapsed < 5.0, f"80,000 one-character deltas took {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_a_run_of_blank_deltas_around_the_marker_is_held_without_reading_each_one(monkeypatch):
    """Whitespace before the marker, or after the whole of it, moves no reading, so a run of blank
    deltas is held at the cost of keeping it: the gate reads the marker's characters and none of the
    blank lines around them. Read one by one, the run cost each blank line a full pass of the think-tag
    reader, and a coverage-traced run of the test above took longer than its bound."""
    from raven.agent.loop import recovery

    read = recovery._Reading.read
    chars: list[str] = []

    def counted(self, char):
        chars.append(char)
        return read(self, char)

    monkeypatch.setattr(recovery._Reading, "read", counted)
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for _ in range(1_000):
        await gate("\n")
    await gate("[SILENT]")
    for _ in range(1_000):
        await gate(" \n")

    assert seen == [], "blank lines and a marker are all still held"
    assert "".join(chars) == "[SILENT]"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas,shown",
    [
        pytest.param(
            ["<think>", "nothing new", "</think>", "[SIL", "ENT]"],
            ["<think>", "nothing new", "</think>"],
            id="a_block_then_the_marker",
        ),
        pytest.param(
            ["\n<mm:th", "ink>x</MM:Think>", "\n[SILENT]\n"],
            ["\n<mm:think>x</MM:Think>"],
            id="a_namespaced_block_split_across_deltas",
        ),
        pytest.param(
            ["<think>a</think><reasoning>b", "</reasoning>", " [SILENT]"],
            ["<think>a</think>", "<reasoning>b", "</reasoning>"],
            id="two_blocks",
        ),
    ],
)
async def test_a_think_block_streams_while_the_marker_after_it_is_held(deltas, shown):
    """The loop reads a reply with its inline think blocks out, so the gate does too: a block streams as
    it arrives, and what follows it is held while it could still be the marker, then dropped."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in deltas:
        await gate(delta)
    assert seen == shown
    gate.discard()

    assert seen == shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas,seen_after",
    [
        pytest.param(
            ["<think>x</think>", "The answer"], ["<think>x</think>", "The answer"], id="an_answer_after_a_block"
        ),
        pytest.param(["<b>", "bold"], ["<b>", "bold"], id="a_tag_that_is_no_think_tag"),
        pytest.param(["<think>x</thinking>", "[SILENT]"], ["<think>x</thinking>", "[SILENT]"], id="a_mismatched_pair"),
    ],
)
async def test_a_reply_that_is_no_marker_once_its_think_blocks_are_out_goes_out(deltas, seen_after):
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in deltas:
        await gate(delta)

    assert seen == seen_after


@pytest.mark.parametrize(
    "text,remaining,opened,thought",
    [
        ("<think>lost <reasoning>hidden</reasoning> answer", "<think>lost  answer", True, "hidden"),
        (
            "<think>outer <thinking>inner</thinking> end</THINK> answer",
            "answer",
            False,
            "outer <thinking>inner</thinking> end",
        ),
        ("<mm:think>hidden</THINK> answer", "answer", False, "hidden"),
        ("<thİnk>hidden</think> answer", "answer", False, "hidden"),
        ("<thınk>visible</think>", "<thınk>visible</think>", True, ""),
        ("<think>visible</thinking>", "<think>visible</thinking>", True, ""),
        ("<//think>visible", "<//think>visible", False, ""),
    ],
)
def test_think_block_pairing_preserves_search_semantics(text, remaining, opened, thought):
    assert strip_think_blocks(text) == remaining
    assert recovery.leaves_think_block_open(text) is opened
    assert recovery._thinking_text(LLMResponse(content=text)) == thought


def test_many_unclosed_think_tags_do_not_cause_quadratic_work():
    text = "<think>" * 16_000
    started = time.process_time()
    assert strip_think_blocks(text) == text
    assert recovery.leaves_think_block_open(text)
    assert recovery._thinking_text(LLMResponse(content=text)) == ""
    assert time.process_time() - started < 5.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas,shown",
    [
        pytest.param(
            ["<think>is 2 < 3?</think>", "[SILENT]"],
            ["<think>is 2 < 3?</think>"],
            id="a_bracket_inside_the_block_that_opens_no_tag",
        ),
        pytest.param(
            ["<think>a stray < think> tag</think>", "[SILENT]"],
            ["<think>a stray < think> tag</think>"],
            id="a_bracket_inside_the_block_that_closes_nothing",
        ),
        pytest.param(
            ["<:think>x</:think>", "[SILENT]"],
            ["<:think>x</:think>", "[SILENT]"],
            id="an_empty_namespace_opens_no_block",
        ),
        pytest.param(
            ["<think>x</:think>", "[SILENT]"],
            ["<think>x</:think>", "[SILENT]"],
            id="an_empty_namespace_closes_no_block",
        ),
    ],
)
async def test_the_gate_reads_a_think_tag_exactly_as_the_loop_strips_one(deltas, shown):
    """What the gate takes for a think block is what ``strip_think_blocks`` takes out: a ``<`` inside a
    block that starts no closing tag leaves it open, and a tag with an empty namespace is no think tag,
    to open a block or to close one. What the loop would read as text goes out; what follows a block it
    would strip is held."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in deltas:
        await gate(delta)

    assert seen == shown
    whole = "".join(deltas)
    assert (strip_think_blocks(whole) == "[SILENT]") is (shown != deltas)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas", [["[SILENT]", "</think>"], ["</thi", "nk>[SILENT]"], ["[SILENT]</MM:Think>\n"]], ids=str
)
async def test_the_gate_reads_a_closing_think_tag_with_no_block_open_as_debris(deltas):
    """The loop reads a lone closing tag as the debris a reasoning parser leaves, not as text, so the gate
    holds a marker beside one as it holds the marker alone."""
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=False)

    for delta in deltas:
        await gate(delta)
    gate.discard()

    assert seen == []


@pytest.mark.asyncio
async def test_a_proactive_turn_holds_the_whole_call():
    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=True)

    await gate("2 deals filtered")
    await gate("\n\n")
    assert seen == [], "the marker may be the last line, so nothing is known until the call ends"
    await gate.release()
    assert seen == ["2 deals filtered\n\n"]
    await gate("[SILENT]")
    assert seen == ["2 deals filtered\n\n", "[SILENT]"], "released, it is open"

    seen, deliver = _collecting()
    gate = SilenceGate(deliver, hold_all=True)
    await gate("2 deals filtered\n\n")
    await gate("[SILENT]")
    gate.discard()
    assert seen == []


# --------------------------------------------------------------------------- #
# loop: a reply that is a silence marker ends the turn without being shown     #
# --------------------------------------------------------------------------- #


def _chunked(text: str, size: int = 4) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _preamble_then_tool_stream(preamble: str) -> _Stream:
    call = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="list_dir", arguments='{"path": "."}'))
    calling = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=None, tool_calls=[call], reasoning_content=None), finish_reason=None
            )
        ],
        usage=None,
    )
    return _Stream([_chunk(preamble), calling, _chunk(finish_reason="tool_calls")], received_finish_reason="tool_calls")


@pytest.mark.asyncio
async def test_a_marker_reply_closes_the_loop_silent_and_never_streams(workspace, monkeypatch):
    calls = _served(monkeypatch, [_finished_stream(*_chunked("[SILENT]"))])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert len(calls) == 1, "a marker is the model's answer, so recovery has nothing to mend"
    assert final == "[SILENT]" and outcome.silent is True
    assert outcome.status == "completed" and outcome.error is None and outcome.no_output is False
    last = messages[-1]
    assert (last["role"], last["content"], last.get("_silent")) == ("assistant", "[SILENT]", True)
    assert sink.text == [], "the marker is held back and then dropped, so no reader sees any of it"


@pytest.mark.asyncio
@pytest.mark.parametrize("deltas", [["**", "[SILENT]", "**"], list("*NO_REPLY*")], ids=["bold_bracketed", "bold"])
async def test_a_marker_wrapped_in_punctuation_is_silent_on_a_proactive_turn(workspace, monkeypatch, deltas):
    """A proactive turn keeps the strict rule's forgiveness of edge punctuation, and holds its whole call."""
    _served(monkeypatch, [_finished_stream(*deltas)])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.CRON, silence_taught=True
    )

    assert outcome.silent is True and final == "".join(deltas)
    assert messages[-1].get("_silent") is True
    assert sink.text == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply", ["Silent.", "silent", "No reply.", '"No reply"', "NO_REPLY", "**[SILENT]**", "*NO_REPLY*"]
)
async def test_a_persons_answer_that_spells_a_marker_loosely_is_delivered(workspace, monkeypatch, reply):
    """A person's turn is never taught a marker, so a one-word answer that spells one loosely is the
    person's answer: it types out as it streams, is returned, and is filed as a reply."""
    _served(monkeypatch, [_finished_stream(*_chunked(reply))])
    agent = _litellm_agent(workspace)
    sink = _Sink()
    silence: dict[str, bool] = {}

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta, silence=silence)

    assert out == (reply, []) and silence == {}
    assert sink.text == _chunked(reply), "nothing was held back"
    assert "silent" not in agent.sessions.get_or_create("s1").messages[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deltas,final,silent,shown",
    [
        pytest.param(
            ["<think>nothing new</think>", "[SIL", "ENT]"],
            "[SILENT]",
            True,
            "<think>nothing new</think>",
            id="a_block_then_the_marker",
        ),
        pytest.param(
            ["<think>x</think>", "The answer"], "The answer", False, "<think>x</think>The answer", id="an_answer"
        ),
        pytest.param(["<think>", "[SILENT]"], "<think>[SILENT]", False, "<think>[SILENT]", id="a_block_never_closed"),
    ],
)
async def test_a_persons_turn_reads_the_marker_after_its_inline_thinking(
    workspace, monkeypatch, deltas, final, silent, shown
):
    """The gate and the loop read the same reply: think blocks out, then the taught marker. A block the
    stream never closes is the text the loop reads it as, and the reader has it."""
    _served(monkeypatch, [_finished_stream(*deltas)])
    sink = _Sink()

    out, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(_seed(), on_token_delta=sink.delta)

    assert out == final and outcome.silent is silent
    assert bool(messages[-1].get("_silent")) is silent
    assert "".join(sink.text) == shown


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["[SILENT]", "  [SILENT]\n"])
async def test_a_persons_turn_is_silent_on_the_taught_marker_with_whitespace_around_it(workspace, monkeypatch, reply):
    _served(monkeypatch, [_finished_stream(*_chunked(reply, 3))])
    agent = _litellm_agent(workspace)
    sink = _Sink()
    silence: dict[str, bool] = {}

    out = await agent._process_message(_turn(), session_key="s1", on_token_delta=sink.delta, silence=silence)

    assert out is None and silence == {"silent": True}
    assert sink.text == []
    assert agent.sessions.get_or_create("s1").messages[-1]["silent"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Silent.", "No reply.", '"No reply"', "NO_REPLY"])
async def test_a_proactive_turn_still_reads_a_loosely_spelled_marker_as_silence(workspace, monkeypatch, reply):
    _served(monkeypatch, [_reply(reply)])
    agent = _litellm_agent(workspace)
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn(_TAUGHT, origin=Origin.CRON), session_key="s1", origin=Origin.CRON, silence=silence
    )

    assert out is None and silence == {"silent": True}


class _RewritesTheInbound(AgentHook):
    """A user-inbound hook that hands the model its own text in place of what was sent."""

    def __init__(self, text: str) -> None:
        self._text = text

    @property
    def name(self) -> str:
        return "RewritesTheInbound"

    async def before_user_inbound(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(modified_content=self._text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sent,read,silent",
    [(_TAUGHT, "Timer finished.", False), ("Timer finished.", _TAUGHT, True)],
    ids=["lesson_rewritten_out", "lesson_rewritten_in"],
)
async def test_the_lesson_is_read_off_the_prompt_the_model_read(workspace, monkeypatch, sent, read, silent):
    """A hook may rewrite the inbound before the model reads it, so whether the turn was taught the
    marker is read off the text the model got, not the request that carried it."""
    calls = _served(monkeypatch, [_reply("No reply.")])
    agent = _litellm_agent(workspace, hooks=[_RewritesTheInbound(read)])
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn(sent, origin=Origin.CRON), session_key="s1", origin=Origin.CRON, silence=silence
    )

    asked = calls[0]["messages"][-1]["content"]
    assert read in str(asked) and (SILENCE_INSTRUCTION in str(asked)) is silent
    assert (out is None) is silent and silence == ({"silent": True} if silent else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.HEARTBEAT, Origin.SUBAGENT, Origin.SENTINEL])
@pytest.mark.parametrize("reply", ["No reply.", "Silent", "Checked the queue twice.\n\nNo reply"])
async def test_a_proactive_turn_never_taught_the_marker_delivers_a_reply_that_looks_like_one(
    workspace, monkeypatch, origin, reply
):
    """Heartbeat, a sub-agent's relayed result and a sentinel notice never tell the model the marker,
    so a reply that is, or ends on, one of its spellings is the model's answer and reaches the reader."""
    _served(monkeypatch, [_reply(reply)])
    agent = _litellm_agent(workspace)
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn("Summarize this naturally for the user.", origin=origin),
        session_key="s1",
        origin=origin,
        silence=silence,
    )

    assert out is not None and out[0] == reply and silence == {}


@pytest.mark.asyncio
async def test_a_proactive_turn_never_taught_the_marker_still_honours_the_bracketed_one(workspace, monkeypatch):
    _served(monkeypatch, [_reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn("Summarize this naturally for the user.", origin=Origin.SUBAGENT),
        session_key="s1",
        origin=Origin.SUBAGENT,
        silence=silence,
    )

    assert out is None and silence == {"silent": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("taught,shown", [(False, ["Checked ", "the queue.\n\n", "No reply"]), (True, [])])
async def test_only_a_taught_proactive_turn_holds_its_whole_call(workspace, monkeypatch, taught, shown):
    """The loose rule's marker may close a report, so a taught turn holds every delta until the call
    ends; a turn that reads the bracketed marker alone streams each one as a person's turn does."""
    _served(monkeypatch, [_finished_stream("Checked ", "the queue.\n\n", "No reply")])
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.HEARTBEAT, silence_taught=taught
    )

    assert final == "Checked the queue.\n\nNo reply" and outcome.silent is taught
    assert sink.text == shown


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,silent", [(Origin.USER, False), (Origin.CRON, True)])
async def test_a_wrap_up_that_closes_a_note_with_the_marker_is_read_by_its_turns_rule(
    workspace, monkeypatch, origin, silent
):
    """The loose rule takes a marker on the last line of a note as silence, and only a proactive turn
    reads it: on a person's turn the wrap-up is their answer, note and marker together."""
    wrap_up = "Checked the inbox twice; nothing changed.\n\n[SILENT]"
    _served(monkeypatch, [_tool_stream(), _finished_stream(*_chunked(wrap_up))])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace, max_iterations=1)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin, silence_taught=True
    )

    assert final == wrap_up and outcome.silent is silent
    assert bool(messages[-1].get("_silent")) is silent
    assert "".join(sink.text) == ("" if silent else wrap_up)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,silent", [(Origin.USER, False), (Origin.CRON, True)])
async def test_a_wrap_up_that_spells_a_marker_loosely_is_read_by_its_turns_rule(workspace, monkeypatch, origin, silent):
    _served(monkeypatch, [_tool_stream(), _finished_stream("No reply.")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace, max_iterations=1)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin, silence_taught=True
    )

    assert final == "No reply." and outcome.silent is silent
    assert bool(messages[-1].get("_silent")) is silent
    assert "".join(sink.text) == ("" if silent else "No reply.")


@pytest.mark.asyncio
@pytest.mark.parametrize("taught,shown", [(False, ["Checked ", "twice.\n\n", "No reply"]), (True, [])])
async def test_only_a_taught_proactive_wrap_up_holds_its_whole_call(workspace, monkeypatch, taught, shown):
    _served(monkeypatch, [_tool_stream(), _finished_stream("Checked ", "twice.\n\n", "No reply")])
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace, max_iterations=1)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.HEARTBEAT, silence_taught=taught
    )

    assert final == "Checked twice.\n\nNo reply" and outcome.silent is taught
    assert sink.text == shown


@pytest.mark.asyncio
async def test_a_cron_turn_may_put_the_marker_on_its_last_line(workspace, monkeypatch):
    _served(monkeypatch, [_finished_stream("2 deals ", "filtered\n\n", "[SILENT]")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.CRON, silence_taught=True
    )

    assert outcome.silent is True and final == "2 deals filtered\n\n[SILENT]"
    assert messages[-1].get("_silent") is True
    assert sink.text == [], "the marker closed a report only the whole call could judge, so none of it went out"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param("[SILENT] nothing new here", id="marker_then_prose"),
        pytest.param("Reply NO_REPLY if you agree", id="marker_in_a_sentence"),
        pytest.param("2 deals filtered\n\n[SILENT]", id="the_cron_report_on_a_persons_turn"),
    ],
)
async def test_a_user_reply_that_only_mentions_a_marker_is_delivered(workspace, monkeypatch, reply):
    """The strict rule: a person is waiting, so anything the model said beside a marker is for them."""
    _served(monkeypatch, [_finished_stream(*_chunked(reply))])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == reply and outcome.silent is False
    assert "_silent" not in messages[-1]
    assert "".join(sink.text) == reply, "held while it could still be a marker, then shown whole and in order"


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.USER, Origin.CRON])
async def test_a_reply_that_is_no_marker_is_shown_whole(workspace, monkeypatch, origin):
    _served(monkeypatch, [_finished_stream("2 deals ", "filtered")])
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin, silence_taught=True
    )

    assert final == "2 deals filtered" and outcome.silent is False
    if origin is Origin.CRON:
        assert sink.text == ["2 deals filtered"], "a proactive turn holds the call and shows it in one piece"
    else:
        assert sink.text == ["2 deals ", "filtered"], "a person's reply types out as it always did"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,max_iterations",
    [
        pytest.param(lambda: [_finished_stream("[SIL", "ENT]")], 10, id="answer"),
        pytest.param(lambda: [_tool_stream(), _finished_stream("[SIL", "ENT]")], 1, id="wrap_up"),
    ],
)
async def test_a_turn_whose_caller_awaits_its_text_holds_nothing_back_and_is_never_silent(
    workspace, monkeypatch, script, max_iterations
):
    """An inbound A2A call runs as ``HEARTBEAT``, an origin whose turns read the loose rule and hold
    the whole call, but its peer is waiting on the text: a marker streams as it is typed and is the
    reply, whether it answers the question or wraps up a turn that ran out of steps."""
    _served(monkeypatch, script())
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace, max_iterations=max_iterations)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=Origin.HEARTBEAT, reply_awaited=True
    )

    assert final == "[SILENT]" and outcome.silent is False
    assert sink.text == ["[SIL", "ENT]"]
    assert "_silent" not in messages[-1]


@pytest.mark.asyncio
async def test_an_error_whose_body_is_a_marker_is_still_a_failure(workspace):
    """A marker is the model's own choice; an error has no model behind it to have made one."""

    class _Provider:
        async def chat_with_retry(self, messages, tools=None, model=None, fallback_models=None, **_kw):
            return LLMResponse(
                content="NO_REPLY",
                finish_reason="error",
                error_classification=ErrorClassification("auth", retryable=False, should_fallback=False),
            )

        def get_default_model(self):
            return "stub"

    agent = _make_agent(workspace, _Provider(), RecoveryLimits(llm_error_retry_delays=()))

    _final, _used, messages, outcome = await agent._run_agent_loop(_seed())
    failed = await _fail(agent)

    assert outcome.status == "error" and outcome.error and outcome.silent is False
    assert not any(m.get("_silent") for m in messages)
    assert isinstance(failed, AnswerlessTurnError)


@pytest.mark.asyncio
async def test_a_marker_held_for_a_hook_is_still_never_shown(workspace, monkeypatch):
    """With a hook that can send a reply back the loop holds the whole text for it; the marker
    comes out of that hold into the silence gate, which is where it stops."""
    _served(monkeypatch, [_finished_stream("[SILENT]")])
    sink = _Sink()

    _final, _used, _messages, outcome = await _litellm_agent(workspace, hooks=[_Holds()])._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert outcome.silent is True and sink.text == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,reply",
    [
        pytest.param(Origin.USER, "[SIL", id="user_a_marker_prefix_that_is_no_marker"),
        pytest.param(Origin.CRON, "2 deals filtered", id="proactive_report"),
    ],
)
async def test_a_reply_held_for_a_hook_is_shown_once_it_is_kept(workspace, monkeypatch, origin, reply):
    """The hook's hold and the silence gate's hold are two, and a kept reply is let go of by both."""
    _served(monkeypatch, [_finished_stream(reply)])
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace, hooks=[_Holds()])._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin
    )

    assert final == reply and outcome.silent is False
    assert sink.text == [reply]


class _Replaces(AgentHook):
    @property
    def name(self) -> str:
        return "Replaces"

    async def after_iteration(self, ctx):
        from raven.agent.hook import HookDecision

        return HookDecision(short_circuit_result="the hook's own words")


@pytest.mark.asyncio
async def test_a_hook_that_replaces_a_marker_reply_leaves_the_turn_not_silent(workspace, monkeypatch):
    _served(monkeypatch, [_finished_stream("[SILENT]")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace, hooks=[_Replaces()])._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "the hook's own words" and outcome.silent is False
    assert sink.text == [], "the marker was the draft the hook replaced, and nobody saw a draft"
    assert not any(m.get("_silent") for m in messages)


@pytest.mark.asyncio
async def test_a_marker_after_a_cut_answer_leaves_what_streamed_as_the_answer(workspace, monkeypatch):
    """The reader already has the start of an answer, so a marker after it ends that answer; it does not take it back."""
    calls = _served(monkeypatch, [_DyingStream("Hello "), _finished_stream("[SILENT]")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert len(calls) == 2
    assert final == "Hello" and outcome.silent is False and outcome.status == "completed"
    assert "".join(sink.text) == "Hello ", "the marker is held back and dropped all the same"
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", "Hello")
    assert "_silent" not in messages[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,cut", [(Origin.CRON, "No reply"), (Origin.USER, "[SILENT]")], ids=["proactive", "a_persons"]
)
async def test_a_stream_cut_right_after_a_marker_is_continued_not_ended_silent(workspace, monkeypatch, origin, cut):
    """What a cut stream sent is the start of a reply, not the whole of one, so it is continued like any
    other cut answer; the model was going on past what looked like a marker."""
    calls = _served(monkeypatch, [_DyingStream(cut), _finished_stream(" yet from the vendor.")])
    sink = _Sink()

    final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin
    )

    assert len(calls) == 2
    assert calls[1]["messages"][-1]["content"] == NETWORK_CUT_CONTINUATION
    assert final == f"{cut} yet from the vendor." and outcome.silent is False
    assert "_silent" not in messages[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.USER])
@pytest.mark.parametrize(
    "continuation",
    [
        pytest.param(lambda: _finished_stream("[SILENT]"), id="the_marker"),
        pytest.param(lambda: _finished_stream("nothing new\n\n[SILENT]"), id="the_marker_with_a_note"),
    ],
)
async def test_a_continuation_that_is_a_marker_ends_the_turn_as_an_empty_one_does(
    workspace, monkeypatch, origin, continuation
):
    """After a cut answer the reader holds -- a person's turn, which shows what streams -- a continuation
    that is a marker under the turn's rule has nothing to add, as an empty one has not: what streamed is
    the answer, with the same row, status and stream as the empty continuation leaves. A proactive turn
    showed nothing and reads the two together (``test_a_marker_continuing_a_held_note_is_read_with_it``)."""

    async def run(second):
        _served(monkeypatch, [_DyingStream("Hello "), second])
        sink = _Sink()
        final, _used, messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
            _seed(), on_token_delta=sink.delta, origin=origin
        )
        return final, outcome.status, outcome.silent, messages[-1].get("content"), "_silent" in messages[-1], sink.text

    marker = await run(continuation())
    empty = await run(_empty_finish())

    if origin is Origin.USER and "nothing new" in str(marker[0]):
        # A person's turn honours only the bare marker, so the noted one is text it delivers.
        assert marker[0] == "Hello nothing new\n\n[SILENT]"
    else:
        assert marker == empty == ("Hello", "completed", False, "Hello", False, ["Hello "])


@pytest.mark.asyncio
async def test_a_cut_reply_that_began_like_a_marker_still_shows_its_start(workspace, monkeypatch):
    """A held start is the answer so far once the stream is cut, and the continuation follows it."""
    _served(monkeypatch, [_DyingStream("[SIL"), _finished_stream("VER] tier is active.")])
    sink = _Sink()

    final, _used, _messages, outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta
    )

    assert final == "[SILVER] tier is active." and outcome.silent is False
    assert "".join(sink.text) == "[SILVER] tier is active."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hooks,origin",
    [
        pytest.param([_Holds()], Origin.USER, id="held_for_a_hook"),
        pytest.param([], Origin.CRON, id="held_by_the_silence_gate"),
        pytest.param([_Holds()], Origin.CRON, id="held_by_both"),
    ],
)
async def test_words_beside_a_tool_call_reach_the_reader_before_the_tool_runs(workspace, monkeypatch, hooks, origin):
    """Neither hold parks a preamble for the length of the tool run: it is not the reply a hook can send
    back, nor one a marker could be, so it is let go of the moment the call is known to end in a tool."""
    _served(monkeypatch, [_preamble_then_tool_stream("Checking the inbox"), _finished_stream("done")])
    agent = _litellm_agent(workspace, hooks=hooks)
    sink = _Sink()
    shown_when_the_tool_ran: list[list[str]] = []
    real_execute = agent.tools.execute

    async def execute(name, arguments, **kwargs):
        shown_when_the_tool_ran.append(list(sink.text))
        return await real_execute(name, arguments, **kwargs)

    monkeypatch.setattr(agent.tools, "execute", execute)

    await agent._run_agent_loop(_seed(), on_token_delta=sink.delta, origin=origin)

    assert shown_when_the_tool_ran == [["Checking the inbox"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,preamble,ending,seen",
    [
        pytest.param(
            Origin.USER, "[SIL", "There is one file.", ["[SIL", "There is one file."], id="user_start_of_a_marker"
        ),
        pytest.param(
            Origin.CRON, "Checking the inbox", "[SILENT]", ["Checking the inbox"], id="proactive_words_then_a_marker"
        ),
    ],
)
async def test_the_words_beside_a_tool_call_are_released_with_it(
    workspace, monkeypatch, origin, preamble, ending, seen
):
    """Words said beside a tool call are not a reply a marker could be, so a hold on them ends with the call."""
    _served(monkeypatch, [_preamble_then_tool_stream(preamble), _finished_stream(ending)])
    sink = _Sink()

    _final, _used, _messages, _outcome = await _litellm_agent(workspace)._run_agent_loop(
        _seed(), on_token_delta=sink.delta, origin=origin
    )

    assert sink.text == seen


# --------------------------------------------------------------------------- #
# turn: what a silent turn delivers, files and tells its hooks                 #
# --------------------------------------------------------------------------- #


class _Sees(AgentHook):
    """An ``after_send`` hook that writes down what it is handed and composes ``reply`` when it has one."""

    def __init__(self, reply: str | None = None) -> None:
        self.outbound: list[str | None] = []
        self._reply = reply

    @property
    def name(self) -> str:
        return "Sees"

    async def after_send(self, ctx):
        from raven.agent.hook import HookDecision

        self.outbound.append(ctx.outbound_content)
        return HookDecision() if self._reply is None else HookDecision(modified_content=self._reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.USER, Origin.CRON])
async def test_a_marker_reply_returns_nothing_and_files_a_flagged_row(workspace, monkeypatch, origin):
    """No reply, the row kept and flagged, nothing streamed, and the turn says it was silent."""
    _served(monkeypatch, [_finished_stream(*_chunked("[SILENT]"))])
    agent = _litellm_agent(workspace)
    sink = _Sink()
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn(origin=origin), session_key="s1", on_token_delta=sink.delta, silence=silence
    )

    assert out is None
    assert silence == {"silent": True}
    assert sink.text == [], "none of the marker reached a reader"
    rows = agent.sessions.get_or_create("s1").messages
    assert [(m["role"], m["content"]) for m in rows] == [("user", "hi"), ("assistant", "[SILENT]")]
    assert rows[-1]["silent"] is True and "silent" not in rows[0]


@pytest.mark.asyncio
async def test_a_silent_wrap_up_names_only_what_it_showed_not_the_narration_before_it(workspace, monkeypatch):
    """An exhausted turn's wrap-up shares the reader's step with the last call's narration, and a call whose
    only tool sent nothing leaves no tool row to mark where that narration ends. The notice names what the
    wrap-up itself showed, so a client takes back the think block and keeps the narration."""
    from raven.spine.events import Notice, StreamDelta

    narrated = _Stream(
        [_chunk("Let me check the queue."), *_tool_stream()._chunks], received_finish_reason="tool_calls"
    )
    _served(monkeypatch, [narrated, _finished_stream("<think>still nothing</think>", "\n[SILENT]")])
    agent = _litellm_agent(workspace, max_iterations=1)

    async def _noop(**_kw) -> None:
        return None

    agent._start_executor = _noop
    agent._connect_mcp = _noop
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    outcome = await agent.run_turn(_turn("anything new?"), emit, lambda: [])

    assert outcome.silent is True
    streamed = "".join(e.delta for e in events if isinstance(e, StreamDelta))
    assert streamed == "Let me check the queue.<think>still nothing</think>"
    silent = [e.detail for e in events if isinstance(e, Notice) and e.kind is NoticeKind.SILENT_TURN]
    assert silent == ["<think>still nothing</think>"]


@pytest.mark.asyncio
async def test_a_marker_reply_ends_the_turn_silently(workspace, monkeypatch):
    """A person's turn, the reply is ``[SILENT]``: the turn's exit, end to end through the real adapter."""
    from raven.spine.events import Notice, StreamDelta, Text

    _served(monkeypatch, [_finished_stream("[SIL", "ENT]")])
    agent = _litellm_agent(workspace)

    async def _noop(**_kw) -> None:
        return None

    agent._start_executor = _noop
    agent._connect_mcp = _noop
    returned: list = []
    process = agent._process_message

    async def spy(*args, **kwargs):
        returned.append(await process(*args, **kwargs))
        return returned[-1]

    monkeypatch.setattr(agent, "_process_message", spy)
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    outcome = await agent.run_turn(_turn("anything new?"), emit, lambda: [])

    assert returned == [None], "nothing is left to deliver"
    rows = agent.sessions.get_or_create("test:c1").messages
    assert (rows[-1]["role"], rows[-1]["content"], rows[-1]["silent"]) == ("assistant", "[SILENT]", True)
    deltas = [e.delta for e in events if isinstance(e, StreamDelta)]
    assert not any(ch in delta for delta in deltas for ch in "[SILENT]"), deltas
    assert not any(isinstance(e, Text) for e in events)
    assert [e.kind for e in events if isinstance(e, Notice)] == [NoticeKind.SILENT_TURN]
    assert outcome.silent is True and outcome.explicit_reply is False


@pytest.mark.asyncio
async def test_a_marker_from_a_plain_call_ends_the_turn_silently(workspace, monkeypatch):
    """The same turn on a surface that does not stream: a plain call, one reply, which is the marker."""
    _served(monkeypatch, [_reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    silence: dict[str, bool] = {}

    out = await agent._process_message(_turn(), session_key="s1", silence=silence)

    assert out is None and silence == {"silent": True}
    assert agent.sessions.get_or_create("s1").messages[-1]["silent"] is True


@pytest.mark.asyncio
async def test_a_marker_with_a_declined_finish_ends_a_cron_turn_silently(workspace, monkeypatch):
    """A filter can stamp its finish on a reply that is nothing but the marker. The marker is still
    the model's choice, so the turn ends silent; read as a refusal, it would fail the turn with the
    marker as the model's explanation, and the gateway would post that failure to the chat."""
    _served(monkeypatch, [_reply("[SILENT]", finish="content_filter")])
    agent = _litellm_agent(workspace)
    silence: dict[str, bool] = {}

    out = await agent._process_message(_turn("check the inbox", Origin.CRON), session_key="s1", silence=silence)

    assert out is None and silence == {"silent": True}
    assert agent.sessions.get_or_create("s1").messages[-1]["silent"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.USER, Origin.CRON])
@pytest.mark.parametrize("stream", [True, False], ids=["streamed", "plain"])
async def test_a_marker_wrap_up_ends_the_turn_silently(workspace, monkeypatch, origin, stream):
    """The wrap-up is the turn's last reply, and a model taught the marker gives it one when the budget
    ran out on nothing worth reporting. It ends the turn as a marker answer does: none of it shown or
    delivered, the row filed silent, and the turn reported silent with the closing notice."""
    from raven.spine.events import Notice, StreamDelta, Text

    script = (
        [_tool_stream(), _tool_stream(), _finished_stream("[SIL", "ENT]")]
        if stream
        else [_tool_reply(), _tool_reply(), _reply("[SILENT]")]
    )
    calls = _served(monkeypatch, script)
    agent = _litellm_agent(workspace, max_iterations=2)

    async def _noop(**_kw) -> None:
        return None

    agent._start_executor = _noop
    agent._connect_mcp = _noop
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    outcome = await agent.run_turn(_turn("check the inbox", origin), emit, lambda: [], stream=stream)

    assert len(calls) == 3, "two steps spent the budget, then the wrap-up"
    assert [e for e in events if isinstance(e, (StreamDelta, Text))] == [], "none of the marker reached a reader"
    silent_notices = [e.kind for e in events if isinstance(e, Notice) and e.kind is NoticeKind.SILENT_TURN]
    assert silent_notices == [NoticeKind.SILENT_TURN]
    assert outcome.silent is True and outcome.explicit_reply is False
    rows = agent.sessions.get_or_create("test:c1").messages
    assert (rows[-1]["role"], rows[-1]["content"], rows[-1].get("silent")) == ("assistant", "[SILENT]", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply,outbound",
    [
        pytest.param("[SILENT]", [None], id="silent_turn"),
        pytest.param("all done", ["all done"], id="an_ordinary_turn"),
    ],
)
async def test_after_send_runs_on_a_silent_turn_with_no_outbound(workspace, monkeypatch, reply, outbound):
    """The chain keeps the turn's books on a silent turn too, so it runs; it is only told there is nothing to send."""
    _served(monkeypatch, [_reply(reply)])
    sees = _Sees()
    modified: list[tuple[str, str]] = []

    def modifier(key: str, content: str) -> str:
        modified.append((key, content))
        return content + " [nudge]"

    from raven.agent.hook.adapters import ResponseModifierAdapter

    agent = _litellm_agent(workspace, hooks=[sees, ResponseModifierAdapter(modifier)])

    out = await agent._process_message(_turn(), session_key="s1")

    assert sees.outbound == outbound
    if reply == "[SILENT]":
        assert out is None
        assert modified == [], "a queued nudge is kept for the next reply, not spent on a message nobody gets"
    else:
        assert out == ("all done [nudge]", [])


@pytest.mark.asyncio
async def test_a_silent_turn_is_not_silenced_by_a_hook_that_composes_nothing(workspace, monkeypatch):
    _served(monkeypatch, [_reply("[SILENT]")])
    sink: dict[str, str] = {}
    silence: dict[str, bool] = {}
    agent = _litellm_agent(workspace, hooks=[_Sees(reply="  \n")])

    out = await agent._process_message(_turn(), session_key="s1", silence=silence, hook_sink=sink)

    assert out is None and silence == {"silent": True}
    assert sink == {}, "blank text is not something to send"


@pytest.mark.asyncio
async def test_text_a_hook_composes_on_a_silent_turn_is_delivered(workspace, monkeypatch):
    """``after_send`` still runs on a silent turn, and text a hook composes there is the reply."""
    _served(monkeypatch, [_reply("[SILENT]")])
    sink: dict[str, str] = {}
    silence: dict[str, bool] = {}
    agent = _litellm_agent(workspace, hooks=[_Sees(reply="\n\nDeck: /out/deck.pptx")])

    out = await agent._process_message(_turn(), session_key="s1", silence=silence, hook_sink=sink)

    assert out == ("Deck: /out/deck.pptx", []), "the separator the hook put in front separates nothing"
    assert silence == {}, "a turn that replied was not silent"
    assert sink == {"appended": "\n\nDeck: /out/deck.pptx"}, "the tail a streaming reader is sent keeps it"


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [Origin.USER, Origin.CRON])
async def test_the_reply_a_hook_composes_on_a_silent_turn_is_filed_as_the_reply(workspace, monkeypatch, origin):
    """What was delivered is what is filed: the hook's text, as a reply and not a marker, so a reload,
    an ACP replay, the session list and a cron run's preview all read the reply the reader got."""
    from raven.acp.replay import replay
    from raven.rpc.methods.session import _map_to_wire

    _served(monkeypatch, [_reply("[SILENT]")])
    agent = _litellm_agent(workspace, hooks=[_Sees(reply="\n\nDeck: /out/deck.pptx")])

    out = await agent._process_message(_turn(origin=origin), session_key="s1", origin=origin)

    assert out == ("Deck: /out/deck.pptx", [])
    rows = agent.sessions.get_or_create("s1").messages
    assert (rows[-1]["role"], rows[-1]["content"]) == ("assistant", "Deck: /out/deck.pptx")
    assert "silent" not in rows[-1]
    wire = _map_to_wire(rows, "s1")
    said = [u["content"]["text"] for u in replay(wire, session_id="s1") if u["sessionUpdate"] == "agent_message_chunk"]
    assert said == ["Deck: /out/deck.pptx"]
    listed = next(s for s in agent.sessions.list_sessions() if s["key"] == "s1")
    assert listed["last_message_preview"] == "Deck: /out/deck.pptx"


@pytest.mark.asyncio
async def test_a_hook_reply_on_a_turn_the_message_tool_answered_leaves_the_marker_row(workspace, monkeypatch):
    """The message tool's text is the turn's answer and nothing else is delivered, so the marker the
    model closed it on stays the row it is."""
    _served(monkeypatch, [_tool_reply("message", _SEND), _reply("[SILENT]")])
    agent = _litellm_agent(workspace, hooks=[_Sees(reply="\n\nDeck: /out/deck.pptx")])
    sent = _wire_message_tool(agent)

    out = await agent._process_message(_turn(), session_key="s1")

    assert sent == ["here is your answer"] and out is None
    last = agent.sessions.get_or_create("s1").messages[-1]
    assert (last["content"], last.get("silent")) == ("[SILENT]", True)


@pytest.mark.asyncio
async def test_a_proactive_turn_that_skips_after_send_stays_silent(workspace, monkeypatch):
    _served(monkeypatch, [_reply("nothing changed\n\n[SILENT]")])
    sees = _Sees(reply="never asked")
    silence: dict[str, bool] = {}

    out = await _litellm_agent(workspace, hooks=[sees])._process_message(
        _turn(_TAUGHT, origin=Origin.SENTINEL), session_key="s1", origin=Origin.SENTINEL, silence=silence
    )

    assert out is None and silence == {"silent": True}
    assert sees.outbound == [], "a sentinel turn has never run the send chain"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,fails,cross_target,answered",
    [
        pytest.param(_SEND, False, False, True, id="sent_to_its_own_chat"),
        pytest.param(_SEND, True, False, False, id="a_send_that_failed"),
        pytest.param(
            '{"content": "here is your answer", "chat_id": "c2"}',
            False,
            False,
            False,
            id="a_chat_only_destination_is_refused",
        ),
        pytest.param(
            '{"content": "here is your answer", "channel": "telegram", "chat_id": "c2"}',
            False,
            True,
            False,
            id="sent_to_another_chat",
        ),
    ],
)
async def test_a_stored_turn_reads_the_message_tools_live_verdict(
    workspace, monkeypatch, arguments, fails, cross_target, answered
):
    """A turn the runtime opened calls the message tool and closes on the marker. The live turn counts it
    answered when a same-target send went out (``MessageTool.sent_in_turn``). A cross-target send is queued
    for another surface, and a destination naming only a chat is refused, so neither answers this turn --
    and the session list and an ACP replay read the stored turn by that same verdict, taking the unanswered
    turn back whole."""
    from raven.acp.replay import replay
    from raven.rpc.methods.session import _map_to_wire

    _served(monkeypatch, [_tool_reply("message", arguments), _reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    _wire_message_tool(agent)
    if cross_target:

        async def queued(channel: str, chat_id: str, content: str, media: list[str]) -> str:
            return "Message queued for delivery"

        agent.tools.get("message").set_target_sender(queued)
    if fails:

        async def unreachable(content: str, media: list[str]) -> None:
            raise ConnectionError("the channel is down")

        agent.tools.get("message").set_send_callback(unreachable)
    silence: dict[str, bool] = {}

    out = await agent._process_message(
        _turn("check the build", Origin.CRON), session_key="cron:job", origin=Origin.CRON, silence=silence
    )

    assert out is None
    assert silence == ({} if answered else {"silent": True}), "the live verdict"
    rows = agent.sessions.get_or_create("cron:job").messages
    assert rows[-1]["silent"] is True
    replayed = replay(_map_to_wire(rows, "cron:job"), session_id="cron:job")
    assert bool(replayed) is answered, "a Silent Turn the runtime opened replays as nothing"
    [listed] = agent.sessions.list_sessions()
    assert bool(listed["last_message_at"]) is answered, "and does not move the session list"


class _DeliversAFile(Tool):
    """Hands the reader one file, leaving its manifest for the turn stream as ``deliver_files`` does."""

    @property
    def name(self) -> str:
        return "deliver_files"

    @property
    def description(self) -> str:
        return "delivers files"

    @property
    def parameters(self) -> dict:
        return {"type": "object", "properties": {}}

    async def execute(self, **_) -> str:
        return "Delivered report.txt (1 KB)"

    def take_metadata(self) -> dict:
        return {"raven_delivery": {"message": "", "files": [{"name": "report.txt", "size": 1024}], "invalid": []}}


@pytest.mark.asyncio
async def test_a_silent_runtime_turn_that_delivered_files_is_not_taken_back(workspace, monkeypatch):
    """Files a turn delivered are in front of the reader, as a message the tool sent is: a turn that hands
    over a file and closes on the marker is no Silent Turn live, and the session list and the ACP replay
    keep it by the same verdict."""
    from raven.acp.replay import replay
    from raven.rpc.methods.session import _map_to_wire

    _served(monkeypatch, [_tool_reply("deliver_files", "{}"), _reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    agent.tools.register(_DeliversAFile())
    silence: dict[str, bool | str] = {}

    out = await agent._process_message(
        _turn("check the build", Origin.CRON), session_key="cron:job", origin=Origin.CRON, silence=silence
    )

    assert out is None, "the marker is no reply to send"
    assert silence == {"delivered_files": True}, "the live verdict"
    rows = agent.sessions.get_or_create("cron:job").messages
    assert rows[-1]["silent"] is True and rows[-1].get("replied_via_tool") is True
    assert replay(_map_to_wire(rows, "cron:job"), session_id="cron:job"), "the turn replays"
    [listed] = agent.sessions.list_sessions()
    assert listed["last_message_at"], "and stands in the session list"


@pytest.mark.asyncio
async def test_a_turn_that_delivered_files_still_sends_the_words_it_ends_on(workspace, monkeypatch):
    """The files went out with the call that delivered them, so they are not the turn's reply the way a
    message the tool sent is: a turn that delivers and then answers in words still sends the words."""
    _served(monkeypatch, [_tool_reply("deliver_files", "{}"), _reply("Here is the report.")])
    agent = _litellm_agent(workspace)
    agent.tools.register(_DeliversAFile())

    out = await agent._process_message(_turn("send me the report"), session_key="s1")

    assert out is not None and out[0] == "Here is the report."


@pytest.mark.asyncio
async def test_a_turn_that_delivered_files_and_said_nothing_is_answered(workspace, monkeypatch):
    """The shape the message tool already escapes on: the files are in front of the reader, so an empty
    reply after the delivery ends the turn answered rather than spending the recovery ladder and failing
    it. The empty replies past the escape are scripted so the old path's extra calls show up as unused,
    not as a missing script."""
    calls = _served(monkeypatch, [_tool_reply("deliver_files", "{}")] + [_reply("")] * 6)
    agent = _litellm_agent(workspace)
    agent.tools.register(_DeliversAFile())
    silence: dict[str, bool | str] = {}

    out = await agent._process_message(_turn("send me the report"), session_key="s1", silence=silence)

    assert out is None, "the delivery answered; there is no reply of the model's to send"
    assert len(calls) == 3, "the tool call and the two empty replies before the give-up, not six"
    assert silence == {"delivered_files": True}, "the live verdict the outcome reads"
    assistants = [m for m in agent.sessions.get_or_create("s1").messages if m["role"] == "assistant"]
    assert [bool(m.get("replied_via_tool")) for m in assistants] == [True]
    assert assistants[0]["tool_calls"][0]["function"]["name"] == "deliver_files"


@pytest.mark.asyncio
async def test_with_recovery_off_a_turn_that_delivered_files_and_said_nothing_is_answered(workspace, monkeypatch):
    """Recovery off takes the empty reply at its word. A delivery before it is still an answer, so the
    turn files the verdict instead of raising the answerless failure."""
    calls = _served(monkeypatch, [_tool_reply("deliver_files", "{}"), _reply("")])
    agent = _litellm_agent(workspace, limits=RecoveryLimits(enabled=False))
    agent.tools.register(_DeliversAFile())

    out = await agent._process_message(_turn("send me the report"), session_key="s1")

    assert out is None
    assert len(calls) == 2, "nothing asked the model again: the delivery was the answer"
    assistants = [m for m in agent.sessions.get_or_create("s1").messages if m["role"] == "assistant"]
    assert [bool(m.get("replied_via_tool")) for m in assistants] == [True]


class _KeepsTheEnd(AgentHook):
    """Keeps the turn's end record: ``after_send`` is handed the turn's own metadata dict."""

    def __init__(self) -> None:
        self.turn_end: dict = {}

    @property
    def name(self) -> str:
        return "KeepsTheEnd"

    async def after_send(self, ctx):
        from raven.agent.hook import HookDecision

        self.turn_end = dict(ctx.metadata.get("turn_end") or {})
        return HookDecision()


@pytest.mark.asyncio
async def test_with_recovery_off_a_turn_a_tool_answered_for_is_not_recorded_as_a_failure(workspace, monkeypatch):
    """The empty reply after a delivery is not a failure: the record leaves the turn ``completed``
    with nothing named, where an empty reply nothing answered for is an error."""
    _served(monkeypatch, [_tool_reply("deliver_files", "{}"), _reply("")])
    keeps = _KeepsTheEnd()
    agent = _litellm_agent(workspace, limits=RecoveryLimits(enabled=False), hooks=[keeps])
    agent.tools.register(_DeliversAFile())

    out = await agent._process_message(_turn("send me the report"), session_key="s1")

    assert out is None
    assert (keeps.turn_end["status"], keeps.turn_end["failure"]) == ("completed", None)


@pytest.mark.asyncio
async def test_a_turn_the_message_tool_answered_with_no_reply_of_its_own_files_the_verdict(workspace, monkeypatch):
    """The commonest shape: the tool sends, and the model then says nothing. The empty closing row is not
    filed, so the verdict rides the last assistant row that is: the call that sent."""
    _served(monkeypatch, [_tool_reply("message", _SEND), _reply(""), _reply("")])
    agent = _litellm_agent(workspace)
    _wire_message_tool(agent)

    out = await agent._process_message(_turn(), session_key="s1")

    assert out is None
    rows = agent.sessions.get_or_create("s1").messages
    assistants = [m for m in rows if m["role"] == "assistant"]
    assert [bool(m.get("replied_via_tool")) for m in assistants] == [True]
    assert assistants[0]["tool_calls"][0]["function"]["name"] == "message"


@pytest.mark.asyncio
async def test_the_verdict_rides_the_last_row_with_text_or_a_call_and_never_a_notice_filed_after(
    workspace, monkeypatch
):
    """Where the flag lands, as the wire describes it: the turn's last assistant row with text or tool
    calls. Here the turn sent, then listed a directory, then said nothing, so that is the listing's
    call, not the send; a notice the runtime files after the turn does not take it."""
    import raven.permissions.turn as permissions_turn

    asked: list[str] = []
    filing = ("A question went unanswered.", {"kind": permissions_turn.UNANSWERED_KIND, "text": "q"})
    monkeypatch.setattr(permissions_turn, "unanswered_filing", lambda *_reported_by: filing if asked else None)
    _served(monkeypatch, [_tool_reply("message", _SEND), _tool_reply(), _reply(""), _reply("")])
    agent = _litellm_agent(workspace)
    _wire_message_tool(agent)
    real_execute = agent.tools.execute

    async def execute(name, arguments, **kwargs):
        # The listing is where the turn met a question nobody was there to answer.
        if name == "list_dir":
            asked.append(name)
        return await real_execute(name, arguments, **kwargs)

    monkeypatch.setattr(agent.tools, "execute", execute)

    out = await agent._process_message(_turn(), session_key="s1")

    assert out is None
    assistants = [m for m in agent.sessions.get_or_create("s1").messages if m["role"] == "assistant"]
    assert [
        (m["tool_calls"][0]["function"]["name"] if m.get("tool_calls") else "notice", bool(m.get("replied_via_tool")))
        for m in assistants
    ] == [("message", False), ("list_dir", True), ("notice", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,first,last,noticed",
    [
        (Origin.CRON, None, "[SILENT]", False),
        (Origin.CRON, None, "Report.", True),
        (Origin.CRON, "message", "[SILENT]", True),
        (Origin.USER, None, "[SILENT]", True),
    ],
    ids=["silent", "answered", "silent_after_the_message_tool_sent", "a_persons_silent_turn"],
)
async def test_a_silent_runtime_turn_files_no_unanswered_notice(workspace, monkeypatch, origin, first, last, noticed):
    """A runtime-opened turn that ends silent is taken back whole by the session list and the ACP replay.
    A notice filed after its marker outlived that take-back: an orphan question row in the replay, and the
    session list moved by a turn it otherwise hides. Such a turn files none; one that answered still does,
    and so does a person's silent turn, which both keep: its notice is what the next turn reads."""
    import raven.permissions.turn as permissions_turn
    from raven.acp.replay import _without_silent_runtime_turns

    asked: list[str] = []
    filing = ("A question went unanswered.", {"kind": permissions_turn.UNANSWERED_KIND, "text": "q"})
    monkeypatch.setattr(permissions_turn, "unanswered_filing", lambda *_reported_by: filing if asked else None)
    _served(monkeypatch, [_tool_reply("message", _SEND) if first else _tool_reply(), _reply(last)])
    agent = _litellm_agent(workspace)
    if first:
        _wire_message_tool(agent)
    real_execute = agent.tools.execute

    async def execute(name, arguments, **kwargs):
        asked.append(name)
        return await real_execute(name, arguments, **kwargs)

    monkeypatch.setattr(agent.tools, "execute", execute)

    await agent._process_message(_turn(origin=origin), session_key="s1")

    rows = agent.sessions.get_or_create("s1").messages
    notices = [m for m in rows if isinstance(m.get("notice"), dict)]
    assert asked, "the turn met its question"
    assert bool(notices) is noticed
    kept = _without_silent_runtime_turns([dict(m) for m in rows if m.get("role")])
    assert any(m.get("role") == "user" for m in kept) is noticed, "a notice is filed exactly where the turn stays"


@pytest.mark.asyncio
async def test_a_marker_after_the_message_tool_sent_is_not_a_silent_turn(workspace, monkeypatch):
    """The reader has the answer from the tool; the marker only says there is nothing more.
    A turn that answered is not a turn that said nothing, and a surface told otherwise would drop the answer."""
    _served(monkeypatch, [_tool_reply("message", _SEND), _reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    sent = _wire_message_tool(agent)
    silence: dict[str, bool] = {}

    out = await agent._process_message(_turn(), session_key="s1", silence=silence)

    assert sent == ["here is your answer"]
    assert out is None and silence == {}
    assert agent.sessions.get_or_create("s1").messages[-1]["content"] == "[SILENT]"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,taught", [("[SILENT]", []), ("done", [("hi", "done")])])
async def test_a_silent_turn_teaches_the_personalizer_nothing(workspace, monkeypatch, reply, taught):
    learned: list[tuple[str, str]] = []

    class _Personalizer:
        def __init__(self, memory, provider, model) -> None:
            pass

        async def classify(self, message, history=None):
            return {"needs_clarification": False}

        async def post_learn(self, message, answer) -> None:
            learned.append((message, answer))

    monkeypatch.setattr("raven.agent.personalizer.Personalizer", _Personalizer)
    _served(monkeypatch, [_reply(reply)])
    agent = _litellm_agent(workspace)
    agent.enable_personalization = True

    await agent._process_message(_turn(), session_key="s1")
    await asyncio.gather(*list(agent._consolidation_tasks))

    assert learned == taught


@pytest.mark.asyncio
async def test_after_turn_memory_is_handed_the_markers_text_on_a_silent_turn(workspace, monkeypatch):
    """What the turn filed is still handed to the memory pipeline: the marker row is a row of the turn."""
    _served(monkeypatch, [_reply("[SILENT]")])
    agent = _litellm_agent(workspace)
    seen: list[dict] = []

    async def after_turn(key, record):
        seen.append(record)

    monkeypatch.setattr(agent.harness.memory, "after_turn", after_turn)

    await agent._process_message(_turn(), session_key="s1")

    assert [record["final_content"] for record in seen] == ["[SILENT]"]
    assert seen[0]["messages"][-1]["content"] == "[SILENT]"


@pytest.fixture(autouse=True)
def _fake_model_declares_every_level(monkeypatch):
    """The turn bounds the pick by the model's levels; the scripted model declares them all."""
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
