"""Max-iteration exhaustion synthesizes a final answer instead of a canned string.

When the tool-call budget runs out, the loop makes one tools-disabled LLM call
asking the model to wrap up and deliver its best partial result. Covered:

- loop level: hitting max_iterations delivers the synthesized text, not the
  static apology, and the synthesis call is made with tools withheld
- unit level: _synthesize_final_on_exhaustion withholds tools, threads the
  fallback chain, and falls back to the static message on error/empty
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from raven.agent.loop import TURN_SYNTHESIS_KEY, AgentLoop, TurnSynthesisPolicy
from raven.agent.loop._shared import _MAX_ITER_STATIC_FALLBACK, _MAX_ITER_SYNTHESIS_PROMPT
from raven.agent.loop.bundles import EngineWiring, ToolWiring, TurnPolicy
from raven.config.raven import CheckpointConfig, RuntimeConfig
from raven.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from raven.spine.message import ChatType, Source
from raven.spine.turn import Origin, TurnRequest


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


# --------------------------------------------------------------------------- #
# Loop-level: max_iterations reached -> synthesized answer delivered           #
# --------------------------------------------------------------------------- #


class _ToolThenSynthProvider(LLMProvider):
    """Requests a tool while tools are offered; answers once they're withheld.

    The loop passes a tool list every iteration (``tools`` is a list), so this
    keeps requesting a (nonexistent) tool and never finishes on its own. The
    synthesis call passes ``tools=None`` — that branch returns final text.
    """

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.tool_iterations = 0
        self.synth_calls = 0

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
        if tools is None:
            self.synth_calls += 1
            return LLMResponse(
                content="Partial summary: did A and B; C is still pending.",
                finish_reason="stop",
            )
        self.tool_iterations += 1
        return LLMResponse(
            content="",
            tool_calls=[ToolCallRequest(id=f"t{self.tool_iterations}", name="no_such_tool", arguments={})],
            finish_reason="tool_calls",
        )

    def get_default_model(self) -> str:
        return "stub"


def _make_agent(workspace: Path, provider: LLMProvider) -> AgentLoop:
    return AgentLoop(
        provider=provider,
        workspace=workspace,
        model="stub",
        # Exhaustion always synthesizes now, checkpoint or not; checkpoint only
        # adds the recovery snapshot on top. Disable it here so the test stays
        # focused on the synthesize branch without a shadow-git dependency.
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never"))),
    )


@pytest.mark.asyncio
async def test_exhaustion_delivers_synthesized_answer(workspace):
    provider = _ToolThenSynthProvider()
    agent = _make_agent(workspace, provider)

    out = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="do the thing",
        ),
        session_key="s1",
    )

    assert out is not None
    # Synthesis text is delivered, not the canned apology.
    assert out[0] == "Partial summary: did A and B; C is still pending."
    assert "maximum number of tool call iterations" not in out[0]
    # Exactly one tools-disabled synthesis call, after the budget was spent.
    assert provider.synth_calls == 1
    assert provider.tool_iterations == 2


@pytest.mark.asyncio
async def test_synthesized_reply_lands_in_history(workspace):
    """The wrap-up must enter the conversation, not just stream to the user.

    Persistence downstream (session save / after_turn / backend.store) reads
    only the ``messages`` list the loop returns. If the synthesized reply is
    not appended there, the next turn — especially an interrupted-turn resume —
    cannot see what was already summarized.
    """
    provider = _ToolThenSynthProvider()
    agent = _make_agent(workspace, provider)

    final, _used, messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "do the thing"}],
    )

    assert outcome.status == "interrupted"
    assert final == "Partial summary: did A and B; C is still pending."
    # The last message is the synthesized assistant reply, ready to persist.
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["content"] == final
    # The injected synthesis prompt stays local to the helper — it must not
    # leak into the persisted history.
    assert not any("used up the tool-calling budget" in (m.get("content") or "") for m in messages)


@pytest.mark.asyncio
async def test_synthesis_payload_does_not_send_the_tool_ok_marker(workspace):
    synthesis_messages: list[list[dict]] = []

    class Provider(_ToolThenSynthProvider):
        async def chat(self, messages, tools=None, **kwargs):
            if tools is None:
                synthesis_messages.append([dict(message) for message in messages])
            else:
                self.tool_iterations += 1
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"t{self.tool_iterations}",
                            name="list_dir",
                            arguments={"path": "."},
                        )
                    ],
                    finish_reason="tool_calls",
                )
            return await super().chat(messages, tools=tools, **kwargs)

    provider = Provider()
    agent = _make_agent(workspace, provider)

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="do the thing",
        ),
        session_key="s1",
    )

    assert len(synthesis_messages) == 1
    assert any(message.get("role") == "tool" for message in synthesis_messages[0])
    assert not any("_tool_ok" in message for message in synthesis_messages[0])


@pytest.mark.asyncio
async def test_exhaustion_repairs_a_product_report_before_streaming_or_persisting(workspace):
    class Provider(_ToolThenSynthProvider):
        async def chat(self, messages, tools=None, **kwargs):
            if tools is not None:
                return await super().chat(messages, tools=tools, **kwargs)
            self.synth_calls += 1
            content = (
                "Partial summary: did A and B; C is still pending."
                if self.synth_calls == 1
                else "## Answer\nA and B are done.\n\n## Findings\nA and B.\n\n## Limitations\nC is pending."
            )
            return LLMResponse(content=content, finish_reason="stop")

    provider = Provider()
    agent = _make_agent(workspace, provider)
    streamed = []

    async def on_token_delta(delta):
        streamed.append(delta)

    policy = TurnSynthesisPolicy(
        guidance="Write the partial result under Answer, Findings, and Limitations.",
        repair_prompt=lambda text: "Rewrite into three sections." if "## Answer" not in text else None,
    )
    final, _used, messages, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "do the thing"}],
        hook_metadata={TURN_SYNTHESIS_KEY: policy},
        on_token_delta=on_token_delta,
    )

    assert outcome.status == "interrupted"
    assert provider.synth_calls == 2
    assert streamed == [final]
    assert final.startswith("## Answer")
    assert messages[-1]["content"] == final


# --------------------------------------------------------------------------- #
# Unit-level: _synthesize_final_on_exhaustion behavior                         #
# --------------------------------------------------------------------------- #


class _RecordingProvider:
    """Records chat_with_retry kwargs and returns a scripted response."""

    def __init__(self, response=None, raises: Exception | None = None, responses: list | None = None):
        self._response = response
        self._responses = list(responses) if responses is not None else None
        self._raises = raises
        self.calls: list[dict] = []

    async def chat_with_retry(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises
        if self._responses is not None:
            return self._responses.pop(0)
        return self._response


class _OneWireKeyProvider(_RecordingProvider):
    """A provider that puts every effort on the wire the same way."""

    def reasoning_wire_keys(self, model, effort):
        return {"reasoning": "high"}


def _bind_synth(
    provider,
    max_iterations: int = 40,
    reply_room: int | None = None,
    providers: dict | None = None,
):
    fake_self = SimpleNamespace(
        provider=provider,
        max_iterations=max_iterations,
        _strip_think=AgentLoop._strip_think,
        context_window_tokens=200_000 if reply_room is None else reply_room,
        # The live file the turn reads its provider overlays out of.
        _live_config={"providers": providers or {}},
    )
    fake_self._model_effort_levels = MethodType(AgentLoop._model_effort_levels, fake_self)
    return AgentLoop._synthesize_final_on_exhaustion.__get__(fake_self)


@pytest.mark.asyncio
async def test_synthesis_withholds_tools_and_threads_fallback_chain():
    provider = _RecordingProvider(
        response=LLMResponse(content="wrapped up", finish_reason="stop"),
    )
    synth = _bind_synth(provider)

    result = await synth([{"role": "user", "content": "hi"}], "primary", ["backup"])

    assert result == "wrapped up"
    assert len(provider.calls) == 1
    call = provider.calls[0]
    assert call["tools"] is None  # no tools -> no ask_user/tool at the cliff
    assert call["model"] == "primary"
    assert call["fallback_models"] == ["backup"]
    # The synthesis nudge is appended as a trailing user turn.
    assert call["messages"][-1]["role"] == "user"
    assert call["messages"][-1]["content"] == _MAX_ITER_SYNTHESIS_PROMPT


@pytest.mark.asyncio
async def test_the_wrap_up_is_labelled_the_main_line_it_continues():
    """The wrap-up sends the turn's own conversation plus one instruction, so
    the trajectory must read it as a continuation of the main line, not as a
    side question that starts a conversation of its own."""
    from raven.observability.purpose import current

    labels: list[str | None] = []

    class Labelling(_RecordingProvider):
        async def chat_with_retry(self, **kwargs):
            labels.append(current())
            return await super().chat_with_retry(**kwargs)

    response = LLMResponse(content="wrapped up", finish_reason="stop")
    await _bind_synth(Labelling(response=response))([{"role": "user", "content": "hi"}], "primary", None)
    policy = TurnSynthesisPolicy(guidance="Use three sections.", repair_prompt=lambda text: "again")
    await _bind_synth(Labelling(response=response))([], "primary", None, synthesis_policy=policy)

    assert labels == ["main", "main", "main"]
    assert current() is None


@pytest.mark.asyncio
async def test_product_synthesis_formats_the_static_fallback():
    provider = _RecordingProvider(raises=RuntimeError("unavailable"))
    synth = _bind_synth(provider)
    policy = TurnSynthesisPolicy(
        guidance="Use three sections.",
        format_fallback=lambda reason: f"## Answer\n{reason}\n\n## Findings\nNone\n\n## Limitations\nInterrupted",
    )

    result = await synth([], "primary", None, synthesis_policy=policy)

    assert result.startswith("## Answer\n")
    assert "maximum number of tool call iterations" in result
    assert provider.calls[0]["tools"] is None
    assert provider.calls[0]["messages"][-1]["content"].endswith("Use three sections.")


@pytest.mark.asyncio
async def test_a_product_sets_the_wrap_ups_effort_and_caps_its_room():
    """At the turn's high effort one wrap-up reasoned through all of its room and
    shipped the static apology; the product names the wrap-up's own effort and cap."""
    provider = _RecordingProvider(response=LLMResponse(content="wrapped up", finish_reason="stop"))
    synth = _bind_synth(provider)
    policy = TurnSynthesisPolicy(guidance="g", reasoning_effort="low", max_tokens=16384)

    await synth([], "m", None, reasoning_effort="high", synthesis_policy=policy)
    await synth([], "m", None, reasoning_effort="high", synthesis_policy=TurnSynthesisPolicy(guidance="g"))

    assert (provider.calls[0]["reasoning_effort"], provider.calls[0]["max_tokens"]) == ("low", 16384)
    assert provider.calls[1]["reasoning_effort"] == "high"
    assert "max_tokens" not in provider.calls[1]


@pytest.mark.asyncio
async def test_an_empty_wrap_up_asks_the_products_salvage_before_the_static_reply():
    provider = _RecordingProvider(response=LLMResponse(content="", finish_reason="length"))
    synth = _bind_synth(provider, max_iterations=60)
    seen: list[list[dict]] = []

    async def salvage(messages):
        seen.append(messages)
        return "salvaged answer"

    async def nothing(messages):
        return None

    turn = [{"role": "user", "content": "q"}]
    saved = await synth(turn, "m", None, synthesis_policy=TurnSynthesisPolicy(guidance="g", salvage=salvage))
    static = await synth(turn, "m", None, synthesis_policy=TurnSynthesisPolicy(guidance="g", salvage=nothing))

    assert saved == "salvaged answer"
    assert seen == [turn], "the salvage reads the turn, not the wrap-up instruction"
    assert static == _MAX_ITER_STATIC_FALLBACK.format(n=60)


def test_synthesis_prompt_pins_reply_language():
    """The English nudge must not drag a non-English conversation into English.

    The prompt is injected as a trailing user turn, so without an explicit
    instruction the model tends to answer in the prompt's language — producing
    a Chinese-then-English split when the user wrote Chinese. Pin the reply to
    the user's language.
    """
    assert "same language as the user" in _MAX_ITER_SYNTHESIS_PROMPT


@pytest.mark.asyncio
async def test_synthesis_falls_back_to_static_on_error_finish():
    provider = _RecordingProvider(
        response=LLMResponse(content="503 overloaded", finish_reason="error"),
    )
    synth = _bind_synth(provider, max_iterations=40)
    result = await synth([], "m", None)
    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)


@pytest.mark.asyncio
async def test_synthesis_falls_back_to_static_on_empty_content():
    provider = _RecordingProvider(
        response=LLMResponse(content="", finish_reason="stop"),
    )
    synth = _bind_synth(provider, max_iterations=7)
    result = await synth([], "m", None)
    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=7)


@pytest.mark.asyncio
async def test_synthesis_falls_back_to_static_on_exception():
    provider = _RecordingProvider(raises=RuntimeError("boom"))
    synth = _bind_synth(provider, max_iterations=40)
    result = await synth([], "m", None)
    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)


@pytest.fixture(autouse=True)
def _models_declare_the_full_ladder(monkeypatch):
    """The synthesis step-down asks the model which rungs it declares.

    A stub model has no table row, so the real answer is "none"; the tests that
    exercise a step-down declare the ladder here, and the one that pins "no
    lower rung declared" overrides this fixture.
    """
    from raven.providers import effort_levels

    monkeypatch.setattr(
        effort_levels,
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
@pytest.mark.parametrize(
    ("effort", "expected"),
    [("medium", "low"), ("high", "low"), ("xhigh", "high"), ("max", "high")],
)
async def test_synthesis_steps_one_rung_down_when_reply_room_is_tight(effort, expected):
    provider = _RecordingProvider(response=LLMResponse(content="concise wrap-up", finish_reason="stop"))
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort=effort)

    assert result == "concise wrap-up"
    assert len(provider.calls) == 1
    assert "max_tokens" not in provider.calls[0]
    assert provider.calls[0]["reasoning_effort"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("room", "expected"), [(8_191, "low"), (8_192, "low"), (8_193, "high")])
async def test_synthesis_tight_room_boundary_is_pinned(room, expected):
    provider = _RecordingProvider(response=LLMResponse(content="wrapped up", finish_reason="stop"))
    synth = _bind_synth(provider)
    policy = TurnSynthesisPolicy(guidance="g", max_tokens=room)

    await synth([], "m", None, reasoning_effort="high", synthesis_policy=policy)

    assert provider.calls[0]["max_tokens"] == room
    assert provider.calls[0]["reasoning_effort"] == expected


@pytest.mark.asyncio
async def test_synthesis_steps_down_one_rung_on_empty_length():
    provider = _RecordingProvider(
        responses=[
            LLMResponse(content="", finish_reason="length", reasoning_content="burnt budget"),
            LLMResponse(content="recovered summary", finish_reason="stop"),
        ]
    )
    synth = _bind_synth(provider, reply_room=12000)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == "recovered summary"
    assert [call["reasoning_effort"] for call in provider.calls] == ["high", "low"]
    assert len(provider.calls) == 2
    assert "max_tokens" not in provider.calls[0]
    assert "max_tokens" not in provider.calls[1]


@pytest.mark.asyncio
async def test_synthesis_reasks_from_the_effort_the_first_call_sent():
    """The re-ask starts from the effort the call actually carried.

    In a tight room the first call already went out one rung down, so there
    is nothing below it left to ask for: re-asking from the turn's own effort
    would send the rung the call just sent a second time, at full price.
    """
    provider = _RecordingProvider(response=LLMResponse(content="", finish_reason="length"))
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_synthesis_keeps_the_effort_when_the_provider_would_send_the_same_request():
    """A rung the provider serializes like the one in hand is the same request
    at full price, so it is not asked for again."""

    provider = _OneWireKeyProvider(response=LLMResponse(content="concise wrap-up", finish_reason="stop"))
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == "concise wrap-up"
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_synthesis_never_steps_up_from_low():
    """``low`` is the floor: Empty-Response Recovery says there is nothing below
    it, and its None is the provider default (above both rungs), not "off"."""
    provider = _RecordingProvider(
        response=LLMResponse(content="", finish_reason="length", reasoning_content="burnt budget"),
    )
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort="low")

    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "low"


def test_the_synthesis_step_down_only_ever_moves_below_the_current_rung():
    """The owner's ordering is the only ordering the retry may use: every rung
    it can name sits strictly below the one the call just used, and the floor
    (low) names none."""
    from raven.agent.loop.turn_path import _step_down_synthesis_effort
    from raven.contracts.llm_provider import REASONING_EFFORT_LADDER

    provider = SimpleNamespace()
    levels = REASONING_EFFORT_LADDER
    for current in (*REASONING_EFFORT_LADDER, None, "", "bogus", "HIGH", "High", " Low "):
        rung = _step_down_synthesis_effort(provider, "m", current, levels)
        if rung is None:
            continue
        assert isinstance(current, str)
        assert REASONING_EFFORT_LADDER.index(rung) > REASONING_EFFORT_LADDER.index(current.strip().lower())

    assert _step_down_synthesis_effort(provider, "m", "HIGH", levels) == "low"
    assert _step_down_synthesis_effort(provider, "m", "high", levels) == "low"
    assert _step_down_synthesis_effort(provider, "m", "low", levels) is None
    assert _step_down_synthesis_effort(provider, "m", "Low", levels) is None
    assert _step_down_synthesis_effort(provider, "m", "LOW", levels) is None
    assert _step_down_synthesis_effort(provider, "m", None, levels) is None


def test_the_synthesis_step_down_skips_every_rung_the_provider_would_send_unchanged():
    """A provider that serializes every effort to the same wire key has no rung
    worth paying for again, whatever case the effort is written in."""
    from raven.agent.loop.turn_path import _step_down_synthesis_effort
    from raven.contracts.llm_provider import REASONING_EFFORT_LADDER

    provider = _OneWireKeyProvider()
    levels = REASONING_EFFORT_LADDER
    for current in (*REASONING_EFFORT_LADDER, "HIGH", " High ", "Low"):
        assert _step_down_synthesis_effort(provider, "m", current, levels) is None


@pytest.mark.asyncio
async def test_synthesis_keeps_an_unstated_effort():
    provider = _RecordingProvider(response=LLMResponse(content="", finish_reason="length"))
    synth = _bind_synth(provider, reply_room=12000)

    result = await synth([], "m", None)

    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] is None


@pytest.mark.asyncio
async def test_synthesis_keeps_reasoning_effort_when_reply_room_exceeds_8192():
    provider = _RecordingProvider(response=LLMResponse(content="full wrap-up", finish_reason="stop"))
    synth = _bind_synth(provider, reply_room=12000)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == "full wrap-up"
    assert len(provider.calls) == 1
    assert "max_tokens" not in provider.calls[0]
    assert provider.calls[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_synthesis_does_not_retry_a_context_window_cut():
    """A context-window cut is reported as ``length`` too; stepping the effort
    down cannot make the prompt fit, so it must not be re-asked."""
    provider = _RecordingProvider(
        response=LLMResponse(
            content="",
            finish_reason="length",
            truncated=True,
            truncation_reason="context_window",
        )
    )
    synth = _bind_synth(provider, reply_room=12000)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_synthesis_stays_when_the_model_declares_no_lower_rung(monkeypatch):
    """A model that does not declare ``low`` is not sent it; the wrap-up stays
    at the rung it was asked for even when the room is tight."""
    from raven.providers import effort_levels

    monkeypatch.setattr(
        effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: ("medium", "high"),
    )
    provider = _RecordingProvider(response=LLMResponse(content="", finish_reason="length"))
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == _MAX_ITER_STATIC_FALLBACK.format(n=40)
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_synthesis_steps_down_when_the_table_cannot_be_read(monkeypatch):
    """An unreadable table fails open, as every other fallback hop does.

    The step-down goes ahead rather than leaving the wrap-up at an effort that
    may not fit the room it has; only a table that answers is a model that
    refuses a rung.
    """
    from raven.providers import effort_levels

    monkeypatch.setattr(
        effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: None,
    )
    provider = _RecordingProvider(response=LLMResponse(content="concise wrap-up", finish_reason="stop"))
    synth = _bind_synth(provider, reply_room=4096)

    result = await synth([], "m", None, reasoning_effort="high")

    assert result == "concise wrap-up"
    assert len(provider.calls) == 1
    assert provider.calls[0]["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_synthesis_steps_down_for_a_model_only_the_config_declares(monkeypatch):
    """A model LiteLLM's table does not carry still declares its rungs.

    The turn's own overlay is the user's statement about that model, and it
    answers before the table. Without it the wrap-up never steps down for a
    custom or gateway model, and the fix is inert exactly where those models
    live.
    """
    from raven.providers import effort_levels

    def levels_for(model, declared=(), *, provider=None, refresh=False):
        # The table does not carry this model; only the overlay speaks for it.
        if not declared:
            return ()
        known = set(declared)
        return tuple(name for name in ("minimal", "low", "medium", "high", "xhigh", "max") if name in known)

    monkeypatch.setattr(effort_levels, "levels_for", levels_for)
    provider = _RecordingProvider(response=LLMResponse(content="concise wrap-up", finish_reason="stop"))
    provider.provider_name = "openrouter"
    synth = _bind_synth(
        provider,
        reply_room=4096,
        providers={
            "openrouter": {
                "modelOverlay": {"acme/house-reasoner": {"reasoningEfforts": ["low", "high"]}},
            }
        },
    )

    result = await synth([], "acme/house-reasoner", None, reasoning_effort="high")

    assert result == "concise wrap-up"
    assert provider.calls[0]["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_synthesis_stream_steps_down_and_does_not_replay_reasoning():
    stream_calls: list[dict] = []
    responses = [
        LLMResponse(content="", finish_reason="length", reasoning_content="burnt budget"),
        LLMResponse(content="streamed recovery", finish_reason="stop"),
    ]

    async def fake_stream(**kwargs):
        stream_calls.append(kwargs)
        on_reasoning = kwargs.get("on_reasoning_delta")
        if on_reasoning is not None:
            await on_reasoning("thinking")
        return responses.pop(0)

    fake_self = SimpleNamespace(
        provider=_RecordingProvider(),
        max_iterations=40,
        _strip_think=AgentLoop._strip_think,
        context_window_tokens=12_000,
        _llm_call_stream=fake_stream,
        _live_config={"providers": {}},
    )
    fake_self._model_effort_levels = MethodType(AgentLoop._model_effort_levels, fake_self)
    synth = AgentLoop._synthesize_final_on_exhaustion.__get__(fake_self)
    deltas: list[str] = []
    reasoning: list[str] = []

    async def on_delta(chunk: str) -> None:
        deltas.append(chunk)

    async def on_reasoning(chunk: str) -> None:
        reasoning.append(chunk)

    result = await synth(
        [],
        "m",
        None,
        on_token_delta=on_delta,
        on_reasoning_delta=on_reasoning,
        reasoning_effort="high",
    )

    assert result == "streamed recovery"
    assert [call["reasoning_effort"] for call in stream_calls] == ["high", "low"]
    assert stream_calls[0]["on_reasoning_delta"] is on_reasoning
    assert stream_calls[1]["on_reasoning_delta"] is None
    assert reasoning == ["thinking"]
    assert deltas == []


@pytest.mark.asyncio
async def test_synthesis_policy_steps_down_on_empty_length():
    provider = _RecordingProvider(
        responses=[
            LLMResponse(content="", finish_reason="length"),
            LLMResponse(content="policy summary", finish_reason="stop"),
        ]
    )
    synth = _bind_synth(provider, reply_room=12000)
    policy = TurnSynthesisPolicy(guidance="Keep it brief.")

    result = await synth([], "m", None, reasoning_effort="high", synthesis_policy=policy)

    assert result == "policy summary"
    assert [call["reasoning_effort"] for call in provider.calls] == ["high", "low"]
    assert len(provider.calls) == 2


# --------------------------------------------------------------------------- #
# A turn cut by its own budget leaves a turn-scoped marker on the session      #
# --------------------------------------------------------------------------- #


class _AnswersProvider(LLMProvider):
    """Answers at once: a turn that finishes inside its budget."""

    def __init__(self) -> None:
        super().__init__(api_key="test")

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
        return LLMResponse(content="done", finish_reason="stop")

    def get_default_model(self) -> str:
        return "stub"


def _user_turn(text: str) -> TurnRequest:
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
        text=text,
    )


@pytest.mark.asyncio
async def test_a_turn_that_spent_its_tool_budget_is_marked_on_the_session(workspace):
    """The wrap-up reads as an ordinary answer, so the session says the turn was cut.

    Session-level for the reason ``output_limit_turn_at`` is: a surface that
    reports the turn (ACP's stop reason) reads it after the turn, and stamped
    with the index the turn's rows start at so an earlier turn's cut never
    answers a later prompt.
    """
    agent = _make_agent(workspace, _ToolThenSynthProvider())

    out = await agent._process_message(_user_turn("do the thing"), session_key="s1")

    assert out is not None and out[0] == "Partial summary: did A and B; C is still pending."
    assert agent.sessions.get_or_create("s1").metadata.get("budget_stop_turn_at") == 0


@pytest.mark.asyncio
async def test_a_turn_that_finished_clears_a_budget_stop_left_by_an_earlier_one(workspace):
    """Written OR cleared every turn: `/new` and undo move the message index back
    without touching metadata, so an old marker could otherwise answer for a turn
    that finished."""
    agent = _make_agent(workspace, _AnswersProvider())
    agent.sessions.get_or_create("s1").metadata["budget_stop_turn_at"] = 0

    out = await agent._process_message(_user_turn("hi"), session_key="s1")

    assert out is not None and out[0] == "done"
    assert agent.sessions.get_or_create("s1").metadata.get("budget_stop_turn_at") is None
