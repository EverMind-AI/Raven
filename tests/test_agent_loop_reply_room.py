"""Agent request limits and context overflow recovery."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, ToolWiring, TurnPolicy
from raven.agent.window import compaction, shrink
from raven.config.raven import CheckpointConfig, ContextConfig, RuntimeConfig
from raven.context_engine import headroom
from raven.context_engine.history.compacting.runtime import CompactingHistoryBuilder
from raven.context_engine.history.markers import HISTORY_CHECKPOINT_KEY, HISTORY_PINNED_KEY
from raven.context_engine.runtime_context import (
    MCP_NOTICE_HEADER,
    RUNTIME_CONTEXT_KEY,
    mcp_notice,
    retell_notices,
    with_runtime_context,
)
from raven.context_engine.segments.render import RUNTIME_CONTEXT_TAG
from raven.contracts.context import OverflowOutcome
from raven.providers import rates
from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
from raven.providers.base import ChatDelta, GenerationSettings, LLMProvider, LLMResponse, ToolCallRequest

_WINDOW = 16_000
_FILLER = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod " * 20
_BUILDER_WINDOW = 32_768


class _Recording(LLMProvider):
    def __init__(self, script: list[LLMResponse]):
        super().__init__(api_key="test")
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **kw):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, "max_tokens": max_tokens})
        return self._script.pop(0)

    def get_default_model(self) -> str:
        return "stub"


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


@pytest.fixture(autouse=True)
def _forget_learned_headroom():
    headroom.reset()
    yield
    headroom.reset()


def _agent(workspace: Path, provider: LLMProvider, iterations: int = 4, window: int = _WINDOW) -> AgentLoop:
    agent = AgentLoop(
        provider=provider,
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=iterations),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(
            context_window_tokens=window,
            runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never")),
        ),
    )
    return agent


def _prompt(words: int) -> list[dict[str, Any]]:
    return [{"role": "system", "content": "sys"}, {"role": "user", "content": "word " * words}]


@pytest.mark.asyncio
@pytest.mark.parametrize(("window", "words"), [(200_000, 10), (_WINDOW, 10_000)])
async def test_the_agent_leaves_the_api_output_limit_unset(workspace, window, words):
    provider = _Recording([LLMResponse(content="ok", finish_reason="stop")])
    agent = _agent(workspace, provider, window=window)

    await agent._run_agent_loop(_prompt(words))

    assert provider.calls[0]["max_tokens"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("configured", "learned", "sent", "prompt_tokens", "headroom_needed"),
    [(None, None, 96_000, 190_000, 96_000), (4096, None, 4096, 190_000, 18_192), (4096, 2048, 2048, 197_000, 11_192)],
)
async def test_a_context_refusal_teaches_the_limit_the_request_carried(
    workspace, monkeypatch, stream, configured, learned, sent, prompt_tokens, headroom_needed
):
    import raven.agent.harness.memory as memory_module

    requests = []

    def refuse(request):
        requests.append(json.loads(request.content))
        if learned is not None and len(requests) == 1:
            message = f"max_tokens: {configured} > {learned}"
        else:
            message = "This model's maximum context length was exceeded"
        return httpx.Response(400, json={"error": {"message": message}})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(refuse)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: 96_000)
    provider = AnthropicMessagesProvider(api_key="test", api_base="https://example.test", default_model="stub")
    provider.generation = GenerationSettings(max_tokens=configured)
    agent = _agent(workspace, provider, window=200_000)
    monkeypatch.setattr(memory_module, "estimate_prompt_tokens", lambda *args, **kwargs: prompt_tokens)

    async def on_token(_text):
        pass

    _, _, _, outcome = await agent._run_agent_loop(_prompt(1), on_token_delta=on_token if stream else None)

    assert outcome.status == "error"
    assert [request["max_tokens"] for request in requests] == ([sent] if learned is None else [configured, sent])
    assert headroom.required_headroom("stub") == headroom_needed


class _WindowCut(LLMProvider):
    def __init__(self, limit: int):
        super().__init__(api_key="test")
        self.limit = limit
        self.calls: list[int | None] = []

    def _cut(self) -> LLMResponse:
        return LLMResponse(
            content="",
            finish_reason="length",
            truncated=True,
            truncation_reason="context_window",
            max_tokens=self.limit,
            usage={"completion_tokens": 0},
        )

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **kw):
        self.calls.append(max_tokens)
        return self._cut()

    async def chat_stream(self, messages, tools=None, model=None, max_tokens=None, temperature=0.7, **kw):
        self.calls.append(max_tokens)
        yield ChatDelta(
            content="",
            finish_reason="length",
            truncation_reason="context_window",
            max_tokens=self.limit,
            usage={"completion_tokens": 0},
        )

    def get_default_model(self) -> str:
        return "stub"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("sent", "prompt_tokens", "headroom_needed"),
    [(64_000, 197_000, 64_000), (32_768, 190_000, 32_768)],
)
async def test_a_context_window_cut_teaches_the_limit_the_request_carried(
    workspace, monkeypatch, stream, sent, prompt_tokens, headroom_needed
):
    import raven.agent.harness.memory as memory_module

    provider = _WindowCut(sent)
    agent = _agent(workspace, provider, window=200_000)
    monkeypatch.setattr(memory_module, "estimate_prompt_tokens", lambda *args, **kwargs: prompt_tokens)

    async def on_token(_text):
        pass

    await agent._run_agent_loop(_prompt(1), on_token_delta=on_token if stream else None)

    assert headroom.required_headroom("stub") == headroom_needed


@pytest.mark.asyncio
async def test_every_answered_request_is_reported_to_the_engine(workspace, monkeypatch):
    provider = _Recording(
        [
            LLMResponse(content="", tool_calls=[ToolCallRequest(id="c1", name="no_such_tool", arguments={})]),
            LLMResponse(content="done", finish_reason="stop"),
        ]
    )
    agent = _agent(workspace, provider)
    heard: list[tuple[str, int, str, object]] = []
    monkeypatch.setattr(
        agent.context_engine,
        "note_request",
        lambda key, messages, *, model, tools=None: heard.append((key, len(messages), model, tools)),
        raising=False,
    )

    await agent._run_agent_loop(_prompt(10), session_key="s1")

    assert [(k, n) for k, n, _, _ in heard] == [
        ("s1", len(provider.calls[0]["messages"])),
        ("s1", len(provider.calls[1]["messages"])),
    ]
    assert all(model for _, _, model, _ in heard)
    assert [tools for _, _, _, tools in heard] == [provider.calls[0]["tools"], provider.calls[1]["tools"]]


def _overflow() -> LLMResponse:
    return LLMResponse(content="This model's maximum context length (8192 tokens) was exceeded", finish_reason="error")


@pytest.mark.asyncio
async def test_a_refusal_is_learned_and_the_strategys_reclaim_is_retried(workspace, monkeypatch):
    provider = _Recording([_overflow(), LLMResponse(content="answered", finish_reason="stop")])
    agent = _agent(workspace, provider)
    asked: list[tuple[str, int]] = []

    async def reclaim(key, messages, *, attempt, window):
        asked.append((key, attempt))
        return OverflowOutcome(messages=[messages[0], messages[-1]], reclaimed_tokens=100)

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", reclaim)
    initial = [*_prompt(10)[:1], {"role": "user", "content": "old"}, {"role": "assistant", "content": "old answer"}]
    initial.append({"role": "user", "content": "now"})

    final, _, _, _ = await agent._run_agent_loop(initial, session_key="s1")

    assert final == "answered"
    assert asked == [("s1", 1)]
    assert headroom.required_headroom("stub") > 0, "the refusal taught the reply room"
    assert [m["content"] for m in provider.calls[1]["messages"]] == ["sys", "now"]


@pytest.mark.asyncio
async def test_a_strategy_that_declines_leaves_the_refusal_to_the_loops_elision(workspace, monkeypatch):
    provider = _Recording(
        [
            *[
                LLMResponse(content="", tool_calls=[ToolCallRequest(id=f"c{i}", name="no_such_tool", arguments={})])
                for i in range(4)
            ],
            _overflow(),
            LLMResponse(content="answered", finish_reason="stop"),
        ]
    )
    agent = _agent(workspace, provider, iterations=8)
    asked: list[int] = []

    async def decline(key, messages, *, attempt, window):
        asked.append(attempt)
        return None

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", decline)

    final, _, _, _ = await agent._run_agent_loop(_prompt(10), session_key="s1")

    assert final == "answered"
    assert asked == [1]
    assert shrink.ELIDED_TOOL_OUTPUT in [m.get("content") for m in provider.calls[-1]["messages"]]


def test_the_head_summary_never_takes_what_a_strategy_marked():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
        {"role": "user", "content": "the checkpoint", HISTORY_CHECKPOINT_KEY: True},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "p"}], HISTORY_PINNED_KEY: True},
        {"role": "tool", "tool_call_id": "p", "content": "pinned body", HISTORY_PINNED_KEY: True},
        {"role": "assistant", "content": "later"},
    ]
    assert compaction.protected_prefix_end(messages) == 5
    unmarked = [{k: v for k, v in m.items() if not k.startswith("_history")} for m in messages]
    assert compaction.protected_prefix_end(unmarked) == 2


def test_the_overflow_elision_keeps_a_pinned_result():
    messages: list[dict[str, Any]] = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    messages.append({"role": "tool", "tool_call_id": "p", "content": "pinned body", HISTORY_PINNED_KEY: True})
    for i in range(4):
        messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": f"body {i}"})

    shrunk, elided = shrink.emergency_shrink(messages)

    assert elided == 1
    assert shrunk[2]["content"] == "pinned body"
    assert shrunk[3]["content"] == shrink.ELIDED_TOOL_OUTPUT


def test_the_overflow_elision_keeps_a_record_that_carries_a_ref():
    messages: list[dict[str, Any]] = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    messages.append({"role": "tool", "tool_call_id": "r", "content": "[tool:exec 40,000 chars] [[ref session/x@0#3]]"})
    for i in range(4):
        messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": f"body {i}"})

    shrunk, elided = shrink.emergency_shrink(messages)

    assert elided == 1
    assert "[[ref session/x@0#3]]" in shrunk[2]["content"]


@pytest.mark.asyncio
async def test_a_failing_engine_hook_costs_its_say_not_the_turn(workspace, monkeypatch):
    provider = _Recording(
        [
            *[
                LLMResponse(content="", tool_calls=[ToolCallRequest(id=f"c{i}", name="no_such_tool", arguments={})])
                for i in range(4)
            ],
            _overflow(),
            LLMResponse(content="answered", finish_reason="stop"),
        ]
    )
    agent = _agent(workspace, provider, iterations=8)

    async def broken(*a, **k):
        raise RuntimeError("the strategy broke")

    def broken_note(*a, **k):
        raise RuntimeError("the strategy broke")

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", broken)
    monkeypatch.setattr(agent.context_engine, "note_request", broken_note, raising=False)

    final, _, _, _ = await agent._run_agent_loop(_prompt(10), session_key="s1")

    assert final == "answered"


@pytest.mark.asyncio
async def test_a_streamed_overflow_reaches_the_recovery_instead_of_ending_the_turn(workspace, monkeypatch):
    from raven.providers.streaming import stream_llm_call

    class _Streaming(_Recording):
        async def chat_stream(self, messages, tools=None, model=None, **kw):
            self.calls.append(
                {"messages": [dict(m) for m in messages], "tools": tools, "max_tokens": kw.get("max_tokens")}
            )
            step = self._script.pop(0)
            if isinstance(step, Exception):
                raise step
            yield {"type": "content", "delta": step.content}

    provider = _Streaming([RuntimeError("This model's maximum context length (8192 tokens) was exceeded")])
    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="stub")
    assert isinstance(response, LLMResponse)
    assert response.finish_reason == "error"
    assert response.error_classification is not None and response.error_classification.should_compress


def test_a_long_retrieved_body_that_opens_on_a_ref_is_still_given_up():
    messages: list[dict[str, Any]] = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    retrieved = "[[ref session/x@0#3]] role=tool name=read_file chars=40,000\n" + "body " * 2000
    messages.append({"role": "tool", "tool_call_id": "r", "content": retrieved})
    for i in range(3):
        messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": f"body {i}"})

    shrunk, elided = shrink.emergency_shrink(messages)

    assert elided == 1
    assert shrunk[2]["content"] == shrink.ELIDED_TOOL_OUTPUT


@pytest.mark.asyncio
async def test_the_wrap_up_leaves_the_api_output_limit_unset(workspace):
    provider = _Recording([LLMResponse(content="wrapped up", finish_reason="stop")])
    agent = _agent(workspace, provider)

    await agent._synthesize_final_on_exhaustion(_prompt(10_000), "stub", None, fallback="static")

    call = provider.calls[0]
    assert call["max_tokens"] is None


def test_the_after_turn_pipeline_reads_the_envelope_without_its_recall():
    from raven.agent.loop.turn_path import _after_turn_view
    from raven.context_engine.scratch import TURN_SCRATCH_KEY, TURN_SCRATCH_TAG
    from raven.utils.wire import RECALLED_ITEMS_KEY, TURN_SCRATCH_PARTS_KEY

    part = "# Memory\n\n- a recalled fact"
    scratch = f"{TURN_SCRATCH_TAG}\n\n{part}"
    envelope = {
        "role": "user",
        "content": f"the question\n\n{scratch}",
        TURN_SCRATCH_KEY: scratch,
        TURN_SCRATCH_PARTS_KEY: [["memory", part]],
        RECALLED_ITEMS_KEY: ["k1"],
    }

    out = _after_turn_view([envelope, {"role": "assistant", "content": "answer"}])

    assert out[0] == {"role": "user", "content": "the question"}
    assert TURN_SCRATCH_KEY in envelope, "the record itself is left alone"
    assert TURN_SCRATCH_PARTS_KEY in envelope


@pytest.mark.asyncio
async def test_a_reclaim_that_drops_the_turns_question_is_refused(workspace, monkeypatch):
    """Whatever an engine hands back, a retry that no longer carries the turn's
    own question would answer something else; the loop's elision runs instead."""
    provider = _Recording(
        [
            *[
                LLMResponse(content="", tool_calls=[ToolCallRequest(id=f"c{i}", name="no_such_tool", arguments={})])
                for i in range(4)
            ],
            _overflow(),
            LLMResponse(content="answered", finish_reason="stop"),
        ]
    )
    agent = _agent(workspace, provider, iterations=8)

    async def drops_the_question(key, messages, *, attempt, window):
        return OverflowOutcome(messages=[m for m in messages if m.get("role") != "user"], reclaimed_tokens=50)

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", drops_the_question)
    initial = [{"role": "system", "content": "sys"}, {"role": "user", "content": "the turn's question"}]

    final, _, _, _ = await agent._run_agent_loop(initial, session_key="s1")

    assert final == "answered"
    retry = provider.calls[-1]["messages"]
    assert any(m.get("content") == "the turn's question" for m in retry)
    assert shrink.ELIDED_TOOL_OUTPUT in [m.get("content") for m in retry]


@pytest.mark.asyncio
async def test_a_reclaim_that_swaps_the_question_for_another_is_refused(workspace, monkeypatch):
    """Only the lines are left out of the comparison, so a reclaim that carries
    different words is still the wrong turn's question."""
    provider = _Recording(
        [
            *[
                LLMResponse(content="", tool_calls=[ToolCallRequest(id=f"c{i}", name="no_such_tool", arguments={})])
                for i in range(4)
            ],
            _overflow(),
            LLMResponse(content="answered", finish_reason="stop"),
        ]
    )
    agent = _agent(workspace, provider, iterations=8)

    async def swaps(key, messages, *, attempt, window):
        return OverflowOutcome(
            messages=[messages[0], {"role": "user", "content": "another question"}], reclaimed_tokens=50
        )

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", swaps)
    initial = [{"role": "system", "content": "sys"}, {"role": "user", "content": "the turn's question"}]

    final, _, _, _ = await agent._run_agent_loop(initial, session_key="s1")

    assert final == "answered"
    retry = provider.calls[-1]["messages"]
    assert any(m.get("content") == "the turn's question" for m in retry)
    assert shrink.ELIDED_TOOL_OUTPUT in [m.get("content") for m in retry]


@pytest.mark.asyncio
async def test_a_reclaim_that_retells_the_question_is_still_kept(workspace, monkeypatch):
    """Retelling a note into the question's block changes its content but not the
    words it opened with, so the retry still carries the turn's own question."""
    note = mcp_notice("github", "installed, awaiting authorization.")
    lines = f"{RUNTIME_CONTEXT_TAG}\nChat ID: x"
    older = {
        "role": "user",
        "content": with_runtime_context(f"{RUNTIME_CONTEXT_TAG}\n{MCP_NOTICE_HEADER}\n{note}", "q0"),
    }
    question = {"role": "user", "content": with_runtime_context(lines, "and now?"), RUNTIME_CONTEXT_KEY: lines}
    provider = _Recording([_overflow(), LLMResponse(content="answered", finish_reason="stop")])
    agent = _agent(workspace, provider)

    async def reclaim(key, messages, *, attempt, window):
        return OverflowOutcome(messages=retell_notices(messages, [messages[0], messages[-1]]), reclaimed_tokens=100)

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", reclaim)
    initial = [{"role": "system", "content": "sys"}, older, {"role": "assistant", "content": "a0"}, question]

    final, _, _, _ = await agent._run_agent_loop(initial, session_key="s1")

    assert final == "answered"
    retry_question = provider.calls[-1]["messages"][-1]
    assert note in retry_question["content"].split("\n\n", 1)[0]


@pytest.mark.asyncio
async def test_a_reclaim_that_retells_a_question_behind_a_recovery_notice_is_retried(workspace, monkeypatch):
    """Recovery puts its notice in front of a block-list question after assembly,
    so the block the note is retold into is no longer the first one; the loop has
    to recognize the question in that shape too."""
    note = mcp_notice("github", "installed, awaiting authorization.")
    lines = f"{RUNTIME_CONTEXT_TAG}\nChat ID: x"
    older = {
        "role": "user",
        "content": with_runtime_context(f"{RUNTIME_CONTEXT_TAG}\n{MCP_NOTICE_HEADER}\n{note}", "q0"),
    }
    recovery = {"type": "text", "text": "[Recovery - the previous turn was interrupted before finishing]"}
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    question = {
        "role": "user",
        "content": [recovery, *with_runtime_context(lines, [image, {"type": "text", "text": "and now?"}])],
        RUNTIME_CONTEXT_KEY: lines,
    }
    provider = _Recording([_overflow(), LLMResponse(content="answered", finish_reason="stop")])
    agent = _agent(workspace, provider)

    async def reclaim(key, messages, *, attempt, window):
        return OverflowOutcome(messages=retell_notices(messages, [messages[0], messages[-1]]), reclaimed_tokens=100)

    monkeypatch.setattr(agent.context_engine, "on_context_overflow", reclaim)
    initial = [{"role": "system", "content": "sys"}, older, {"role": "assistant", "content": "a0"}, question]

    final, _, _, _ = await agent._run_agent_loop(initial, session_key="s1")

    assert final == "answered"
    retry_question = provider.calls[-1]["messages"][-1]
    parts = [part.get("text", "") for part in retry_question["content"] if part.get("type") == "text"]
    assert any(part.startswith(RUNTIME_CONTEXT_TAG) and note in part for part in parts)


@pytest.mark.asyncio
async def test_a_real_reclaim_that_retells_the_question_is_retried(workspace, monkeypatch):
    """The compacting builder's own reclaim retells a note into the question; the
    loop has to recognize the question and retry instead of ending on the refusal."""
    note = mcp_notice("github", "installed, awaiting authorization.")
    history: list[dict[str, Any]] = []
    for index in range(60):
        history.append({"role": "user", "content": f"question {index} {_FILLER}"})
        history.append({"role": "assistant", "content": f"answer {index} {_FILLER}"})
    history[20] = {
        "role": "user",
        "content": with_runtime_context(f"{RUNTIME_CONTEXT_TAG}\n{MCP_NOTICE_HEADER}\n{note}", history[20]["content"]),
    }
    lines = f"{RUNTIME_CONTEXT_TAG}\nChat ID: x"
    question = {"role": "user", "content": with_runtime_context(lines, "and now?"), RUNTIME_CONTEXT_KEY: lines}
    provider = _Recording([_overflow(), LLMResponse(content="answered", finish_reason="stop")])
    agent = _agent(workspace, provider, window=_BUILDER_WINDOW)
    builder = CompactingHistoryBuilder(
        workspace, ContextConfig(), provider, "stub", _BUILDER_WINDOW, agent.tools.get_definitions
    )
    monkeypatch.setattr(agent.context_engine, "on_context_overflow", builder.on_context_overflow)

    final, _, _, _ = await agent._run_agent_loop(
        [{"role": "system", "content": "system prompt"}, *history, question], session_key="s1"
    )

    assert final == "answered"
    assert len(provider.calls) == 2, "the retry is the point: one refusal, then the answer"
    retry_question = provider.calls[-1]["messages"][-1]
    assert note in retry_question["content"].split("\n\n", 1)[0]
