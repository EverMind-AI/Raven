"""A session's mode may move the reasoning effort of its turns' model calls.

The loop reads its per-session policy once at the turn's start; when the policy
names a reasoning effort, every model call of that turn -- the ReAct steps, the
wrap-up after an exhausted budget and the head summary a compaction pays for --
carries it as an explicit argument.
A policy that names none sends the configured default as the file has it now,
None included: an unset key is the provider's own default, and the provider's
own copy of the key -- frozen at boot -- is never what a call falls back to.
Another session's turns are untouched.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from raven.agent import session_effort
from raven.providers import effort_levels as effort_levels_module

_REAL_LEVELS_FOR = effort_levels_module.levels_for
from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, ToolWiring, TurnPolicy
from raven.agent.window import compaction
from raven.config.live import LiveConfig
from raven.config.raven import CheckpointConfig, RuntimeConfig
from raven.config.schema import CompactionConfig
from raven.contracts.llm_provider import GenerationSettings, LLMResponse, ToolCallRequest
from raven.providers.base import LLMProvider
from raven.spine import ChatType, Origin, Source, TurnRequest


class _ScriptedProvider:
    """chat_with_retry answers from a script and records every call's kwargs."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def chat_with_retry(self, **kwargs) -> LLMResponse:
        snapshot = dict(kwargs)
        snapshot["messages"] = [dict(m) for m in kwargs.get("messages") or []]
        self.calls.append(snapshot)
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[index]

    def get_default_model(self) -> str:
        return "fake/model"


def _text(content: str) -> LLMResponse:
    return LLMResponse(content=content, finish_reason="stop")


def _tool_call(name: str, arguments: dict) -> LLMResponse:
    return LLMResponse(content="", tool_calls=[ToolCallRequest(id="c1", name=name, arguments=arguments)])


def _req(chat_id: str = "c") -> TurnRequest:
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id=chat_id, sender_id="u", chat_type=ChatType.DM),
        text="hi",
    )


def _loop(tmp_path, provider, max_iterations: int = 6) -> AgentLoop:
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="fake/model",
        policy=TurnPolicy(max_iterations=max_iterations),
        tools=ToolWiring(restrict_to_workspace=True),
    )

    async def _noop(**_kw) -> None:
        return None

    loop._start_executor = _noop
    loop._connect_mcp = _noop
    return loop


@pytest.mark.asyncio
async def test_a_session_policys_effort_reaches_every_model_call(tmp_path):
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider)
    loop.set_session_policy("cli:c", mode="medium", reasoning_effort="medium")

    out = await loop._process_message(_req())

    assert out is not None
    assert len(provider.calls) == 2
    assert [call["reasoning_effort"] for call in provider.calls] == ["medium", "medium"]


@pytest.mark.asyncio
async def test_a_policy_naming_no_effort_sends_the_configured_default_none_included(tmp_path):
    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider)
    loop.set_session_policy("cli:c", mode="high")

    await loop._process_message(_req())

    assert "reasoning_effort" in provider.calls[0], "the key is never left to the provider's own boot copy"
    assert provider.calls[0]["reasoning_effort"] is None, "an unset key is the provider's own default"


@pytest.mark.asyncio
async def test_another_session_runs_on_the_defaults(tmp_path):
    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider)
    loop.set_session_policy("cli:c", mode="max", reasoning_effort="max")

    await loop._process_message(_req(chat_id="d"))

    assert provider.calls[0]["reasoning_effort"] is None


class _BootedProvider(LLMProvider):
    """A real provider booted with a configured effort, which ``chat_with_retry``
    and ``chat_stream`` resolve through their sentinel when a call leaves the
    argument out. Answers from ``responses`` in order, the last one repeating."""

    def __init__(self, booted: str, responses: list[LLMResponse] | None = None) -> None:
        super().__init__(api_key="test")
        self.generation = GenerationSettings(reasoning_effort=booted)
        self.efforts: list[str | None] = []
        self._responses = list(responses or [_text("done")])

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
        self.efforts.append(reasoning_effort)
        return self._responses[min(len(self.efforts) - 1, len(self._responses) - 1)]

    def get_default_model(self) -> str:
        return "fake/model"


def _live_default(tmp_path, effort: str | None) -> LiveConfig:
    """The config file as a settings edit leaves it: the key held to ``effort``."""
    import json

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"agents": {"defaults": {"reasoningEffort": effort}}}), encoding="utf-8")
    return LiveConfig(path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("live", "sent"),
    [
        pytest.param(None, None, id="cleared-to-provider-default"),
        pytest.param("low", "low", id="control-a-word-reaches-the-call"),
    ],
)
async def test_a_default_cleared_on_a_running_gateway_reaches_the_next_turn(tmp_path, live, sent):
    """The provider's copy of ``agents.defaults.reasoningEffort`` is frozen at
    boot. A key cleared afterwards (the picker's *Provider default*) used to
    leave the call's argument out, which the provider filled from that copy:
    the gateway kept calling at the word it booted with while ``session.info``
    reported the clear. The turn now sends the effort in force, None included,
    so the clear is on the wire from the next turn."""
    provider = _BootedProvider(booted="high")
    loop = _loop(tmp_path, provider)
    loop._live_config = _live_default(tmp_path, live)

    await loop._process_message(_req())

    assert provider.efforts == [sent]
    # The one rule the RPC reports from answers the same.
    assert loop.session_reasoning_effort("cli:c", None) == sent


# The effort in force, under three readings the turn's side calls must agree
# with: the configured default where the policy names no word, the session's
# own pick over it, and a cleared key -- which is sent as an explicit None, not
# left out. The provider is booted at ``high`` in every case, so a call that
# leaves the argument out is caught: the provider fills it from the copy it
# took at boot, and ``high`` is a word no case asks for.
_SIDE_CALL_CASES = [
    pytest.param("low", None, "low", id="configured-default-where-the-policy-names-none"),
    pytest.param("low", "high", "high", id="the-sessions-own-pick"),
    pytest.param(None, None, None, id="cleared-is-sent-as-none-not-left-out"),
]


def _picked(loop: AgentLoop, pick: str | None) -> None:
    """The session's own pick, on the record the turn entrance reads it off."""
    if pick is not None:
        session_effort.write(loop.sessions, "cli:c", pick)


@pytest.mark.asyncio
@pytest.mark.parametrize(("live", "pick", "sent"), _SIDE_CALL_CASES)
async def test_the_wrap_up_runs_at_the_effort_in_force_not_the_policys_word(tmp_path, live, pick, sent):
    """The exhaustion wrap-up asks for the effort the turn froze -- the pick,
    else the configured default as the file has it -- and sends it the way the
    turn's other calls do, None included. The policy names no word here, so a
    wrap-up handed the policy's effort instead of the turn's sends None where a
    word is due; and one that leaves the key out on None lets the provider
    fill it from the copy it took at boot, which is the clear never reaching
    the wire."""
    provider = _BootedProvider("high", [_tool_call("list_dir", {"path": "."})] * 3 + [_text("summary")])
    loop = _loop(tmp_path, provider, max_iterations=1)
    loop._live_config = _live_default(tmp_path, live)
    _picked(loop, pick)

    out = await loop._process_message(_req())

    assert out is not None
    # The one ReAct step, then the wrap-up: both at the effort in force.
    assert provider.efforts == [sent, sent]


def _with_oncall_roster(monkeypatch) -> None:
    """The ``spawn`` tool's roster names an on-call agent, so a look at a path
    earns the judgement. On the class: the tool keeps slots."""
    from raven.agent.subagent.backends import AgentMeta
    from raven.agent.subagent.spawn_tool import SpawnTool

    roster = [AgentMeta("Raven-Oncall", "", False, False, owns_watched_work=True)]
    monkeypatch.setattr(SpawnTool, "_agents", lambda self: roster)


@pytest.mark.asyncio
@pytest.mark.parametrize(("live", "pick", "sent"), _SIDE_CALL_CASES)
async def test_the_watch_work_judgement_is_paid_at_the_effort_in_force(tmp_path, monkeypatch, live, pick, sent):
    """The judgement a look at a path earns is a model call of the turn, made
    through ``chat_stream``: the turn hands the helper the effort it froze and
    the provider sees that word -- or an explicit None -- never the copy it
    booted with. Pinned at the provider rather than at the helper's door, so
    the call site handing the policy's word, or the helper dropping the key,
    both show up here."""
    verdict = _text('{"watched": true, "paths": ["/tmp/arena"]}')
    provider = _BootedProvider("high", [_tool_call("list_dir", {"path": "."}), verdict, _text("done")])
    loop = _loop(tmp_path, provider)
    loop._live_config = _live_default(tmp_path, live)
    _with_oncall_roster(monkeypatch)
    _picked(loop, pick)

    out = await loop._process_message(_req())

    assert out is not None
    # The ReAct step, the judgement the look earned, and the step after it.
    assert provider.efforts == [sent, sent, sent]


@pytest.mark.asyncio
async def test_the_exhaustion_wrap_up_call_runs_at_the_sessions_effort(tmp_path):
    """The wrap-up after an exhausted iteration budget is a model call of the
    same turn, so it pays the turn's effort too."""
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."})] * 3 + [_text("summary")])
    loop = _loop(tmp_path, provider, max_iterations=1)
    loop.set_session_policy("cli:c", mode="max", reasoning_effort="max")

    out = await loop._process_message(_req())

    assert out is not None
    wrap_up = provider.calls[-1]
    assert wrap_up["tools"] is None, "the wrap-up withholds the tools"
    assert wrap_up["reasoning_effort"] == "max"


class _CompactingProvider(LLMProvider):
    """A main loop that blows past the compaction line, and a summary desk that
    records the effort every head summary was asked for."""

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.main_efforts: list[str | None] = []
        self.summary_efforts: list[str | None] = []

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
        if messages and messages[0].get("content") == compaction.SUMMARY_INSTRUCTIONS:
            self.summary_efforts.append(reasoning_effort)
            return LLMResponse(content="Compacted handoff brief. " * 60, finish_reason="stop")
        self.main_efforts.append(reasoning_effort)
        if len(self.main_efforts) == 1:
            return LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="c1", name="no_such_tool", arguments={})],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 4990, "completion_tokens": 10},
            )
        return LLMResponse(content="answer after compaction", finish_reason="stop")

    def get_default_model(self) -> str:
        return "fake/model"


def _seeded_transcript(rounds: int = 6) -> list[dict]:
    messages: list[dict] = [
        {"role": "system", "content": "sys prompt"},
        {"role": "user", "content": "the task statement"},
    ]
    for i in range(rounds):
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": f"s{i}", "type": "function", "function": {"name": "no_such_tool", "arguments": "{}"}}
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"s{i}", "content": f"seed evidence {i} " * 40})
    return messages


@pytest.mark.asyncio
async def test_the_compaction_summary_opts_out_of_the_sessions_effort(tmp_path):
    """The one model call of a turn that does not take the session's effort.

    It used to, on the reasoning that a head summary is a model call of the
    same turn like the ReAct steps around it. They are not alike: a step thinks
    in order to decide, a handoff brief is a transcript read back, and a
    reasoning model pays for thinking out of the same budget as the brief.
    Measured, two summary calls at the session's effort came back with an empty
    body having spent the whole budget before the brief began, and compaction
    degraded to blind elision for the rest of that run.

    Deliberately narrow: the ReAct steps still run at the session's effort, and
    so does the watch-work judgement below, which is a judgement rather than a
    transcription.
    """
    provider = _CompactingProvider()
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="fake/model",
        policy=TurnPolicy(max_iterations=12),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(
            context_window_tokens=1000,
            compaction_config=CompactionConfig(enabled=True, reserved_tokens=100, preserve_recent_tokens=300),
            runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never")),
        ),
    )
    loop.set_session_policy("acp:s1", mode="max", reasoning_effort="max")

    final, _used, _messages, outcome = await loop._run_agent_loop(_seeded_transcript(), session_key="acp:s1")

    assert final == "answer after compaction" and outcome.status == "completed"
    assert provider.summary_efforts == ["low"], "a max session must not spend the summary's budget on thinking"
    assert set(provider.main_efforts) == {"max"}, "only the summary opts out"


@pytest.mark.asyncio
async def test_the_compaction_summary_names_its_effort_even_with_no_policy_effort(tmp_path):
    """Unstated is not the same as little. The run this fix comes from named no
    effort at all, so the backend picked -- and what it picked spent the whole
    summary budget. Low is stated outright rather than left open, which does
    override a provider default configured for the turn's own calls.
    """
    provider = _CompactingProvider()
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="fake/model",
        policy=TurnPolicy(max_iterations=12),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(
            context_window_tokens=1000,
            compaction_config=CompactionConfig(enabled=True, reserved_tokens=100, preserve_recent_tokens=300),
            runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never")),
        ),
    )
    loop.set_session_policy("acp:s1", mode="high")

    await loop._run_agent_loop(_seeded_transcript(), session_key="acp:s1")

    assert provider.summary_efforts == ["low"]


@pytest.mark.asyncio
async def test_the_watch_work_judgement_is_handed_the_sessions_effort(tmp_path):
    """The turn path hands the pinned effort to the watch-work helper for
    every tool result it judges, so the in-turn classifier is not the one
    model call of a max session that runs at the default."""
    provider = _ScriptedProvider([_tool_call("list_dir", {"path": "."}), _text("done")])
    loop = _loop(tmp_path, provider)
    loop.set_session_policy("cli:c", mode="max", reasoning_effort="max")
    handed: list[str | None] = []

    async def spy(state, name, args, result, message, reasoning_effort=None):
        handed.append(reasoning_effort)
        return ""

    loop._note_watch_work = spy

    out = await loop._process_message(_req())

    assert out is not None
    assert handed == ["max"], handed


@pytest.fixture(autouse=True)
def _fake_model_declares_every_level(monkeypatch):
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


async def test_a_pick_the_model_does_not_declare_runs_at_the_highest_it_declares_below(tmp_path, monkeypatch):
    """The pick is the person's ask for that much thinking; a model that stops
    short of the word gives as much as it takes, the way a fallback hop runs the
    primary's word. A word below the whole ladder runs at its lowest rung; only
    a model that declares no level drops it."""
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: ("medium", "high"),
    )
    loop = _loop(tmp_path, _ScriptedProvider([_text("ok")]))
    assert loop.session_reasoning_effort("cli:c", "max") == "high"
    assert loop.session_reasoning_effort("cli:c", "xhigh") == "high"
    assert loop.session_reasoning_effort("cli:c", "high") == "high"
    assert loop.session_reasoning_effort("cli:c", "minimal") == "medium"


def _live_with_effort(tmp_path, effort: str) -> LiveConfig:
    import json

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"agents": {"defaults": {"reasoningEffort": effort}}}), encoding="utf-8")
    return LiveConfig(path)


async def test_a_model_with_no_row_still_gets_the_configured_effort(tmp_path, monkeypatch):
    """Only a pick is bounded by what the model declares; the configured
    default was sent on main and keeps being sent for models the table lacks."""
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels, "levels_for", lambda model, declared=(), *, provider=None, refresh=False: ()
    )
    loop = _loop(tmp_path, _ScriptedProvider([_text("ok")]))
    loop._live_config = _live_with_effort(tmp_path, "high")
    assert loop.session_reasoning_effort("cli:c") == "high"


async def test_a_pick_below_the_ladder_runs_at_its_floor_ahead_of_the_mode_or_configured_word(tmp_path, monkeypatch):
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: ("medium", "high"),
    )
    loop = _loop(tmp_path, _ScriptedProvider([_text("ok")]))
    loop._live_config = _live_with_effort(tmp_path, "medium")
    assert loop.session_reasoning_effort("cli:c", "minimal") == "medium"
    loop.set_session_policy("cli:c", reasoning_effort="high")
    assert loop.session_reasoning_effort("cli:c", "minimal") == "medium"
    # A pick the model stops short of still outranks both: it runs at the
    # highest rung the model declares below it, not at the mode's word.
    loop.set_session_policy("cli:c", reasoning_effort="medium")
    assert loop.session_reasoning_effort("cli:c", "max") == "high"


async def test_minimal_runs_at_low_on_a_model_whose_ladder_starts_at_low(tmp_path, monkeypatch):
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: ("low", "medium", "high", "xhigh", "max"),
    )
    provider = _ScriptedProvider([_text("ok"), _text("ok")])
    loop = _loop(tmp_path, provider)
    loop._live_config = _live_with_effort(tmp_path, "minimal")

    await loop._process_message(_req())
    assert provider.calls[0]["reasoning_effort"] == "low"

    session = loop.sessions.get_or_create("cli:c")
    session.metadata["reasoning_effort"] = "minimal"
    await loop._process_message(_req())
    assert provider.calls[1]["reasoning_effort"] == "low"


async def test_the_bundle_reports_minimal_as_low_where_the_turn_runs_low(tmp_path, monkeypatch):
    """One word in three places: the status bar's bundle, the default report and
    the turn. M4 declares no minimal, so an install-wide minimal runs at its
    floor in all three. The bundle used to report the configured word untouched
    while the next turn sent low, so the bar showed minimal until a set."""
    from raven.agent.loop import wiring
    from raven.config.loader import load_config
    from raven.rpc.methods import session as session_module

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: ("low", "medium", "high", "xhigh", "max"),
    )
    provider = _ScriptedProvider([_text("ok")])
    loop = _loop(tmp_path, provider)
    binding = replace(loop.binding_for_session("cli:c"), model="minimax-cn-api/MiniMax-M4")
    loop.set_session_binding("cli:c", binding)
    loop._live_config = _live_with_effort(tmp_path, "minimal")
    cfg = load_config()
    cfg.agents.defaults.reasoning_effort = "minimal"
    cfg.agents.defaults.model = "minimax-cn-api/MiniMax-M4"
    monkeypatch.setattr(session_module, "load_config", lambda: cfg)

    async def no_usage(*_args, **_kwargs):
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "context_max": 0, "cost": 0.0}

    monkeypatch.setattr(session_module, "_baseline_usage", no_usage)
    monkeypatch.setattr(session_module, "_enumerate_skills", lambda *_args: {})
    monkeypatch.setattr(session_module, "_enumerate_tools", lambda *_args: {})

    await loop._process_message(_req())
    info = await session_module._default_session_info(loop, cfg, "cli:c")
    report = await session_module.session_set_effort({"session_key": "cli:c"}, agent_loop_factory=lambda: loop)

    assert info["model"] == "minimax-cn-api/MiniMax-M4"
    assert info["reasoning_effort"] == "low"
    assert report["default"] == "low"
    assert provider.calls[0]["reasoning_effort"] == "low"
    assert loop.session_reasoning_effort("cli:c") == "low"


async def test_a_routed_model_bounds_the_effort_the_turn_sends(tmp_path, monkeypatch):
    """A router can hand the turn a model other than the session's binding; the
    bound must follow the model the calls actually name. The binding declares
    the pick and the routed model stops at medium: the call carries medium."""
    from raven.agent.loop import wiring

    def levels(model, declared=(), *, provider=None, refresh=False):
        return ("low", "medium") if model == "router/model-b" else ("high",)

    monkeypatch.setattr(wiring.effort_levels, "levels_for", levels)
    provider = _ScriptedProvider([_text("done")])
    loop = _loop(tmp_path, provider)
    session = loop.sessions.get_or_create("cli:c")
    session.metadata["model"] = "router/model-b"
    session.metadata["reasoning_effort"] = "high"

    await loop._process_message(_req())

    assert provider.calls[0]["reasoning_effort"] == "medium"


async def test_a_model_that_declares_no_reasoning_drops_the_pick(tmp_path, monkeypatch):
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels, "levels_for", lambda model, declared=(), *, provider=None, refresh=False: ()
    )
    loop = _loop(tmp_path, _ScriptedProvider([_text("ok")]))
    assert loop.session_reasoning_effort("cli:c", "high") is None


async def test_an_unreadable_table_keeps_the_pick(tmp_path, monkeypatch):
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels, "levels_for", lambda model, declared=(), *, provider=None, refresh=False: None
    )
    loop = _loop(tmp_path, _ScriptedProvider([_text("ok")]))
    assert loop.session_reasoning_effort("cli:c", "high") == "high"


async def test_the_pick_is_bounded_by_the_section_that_serves_the_turn(tmp_path, monkeypatch):
    """A forced gateway can serve a bare vendor id; the ladder and the overlay
    follow the section the binding sends through, not the id's prefix."""
    from raven.agent.loop import wiring

    seen: dict[str, str | None] = {}

    def levels(model, declared=(), *, provider=None, refresh=False):
        seen["provider"] = provider
        return ("minimal", "low", "medium", "high")

    monkeypatch.setattr(wiring.effort_levels, "levels_for", levels)
    provider = _ScriptedProvider([_text("ok")])
    provider.provider_name = "openrouter"
    loop = _loop(tmp_path, provider)
    assert loop.session_reasoning_effort("cli:c", "medium") == "medium"
    assert seen["provider"] == "openrouter"


def _live_with_legacy_overlay(tmp_path) -> LiveConfig:
    import json

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "zhipu": {
                        "modelOverlay": {
                            "zai/glm-5": {"reasoningEfforts": ["high"]},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return LiveConfig(path)


async def test_a_legacy_provider_spelling_reaches_the_overlay(tmp_path, monkeypatch):
    """The file kept its former provider name; the turn must read the overlay
    the same way the RPC's parsed config does, or the status bar and the turn
    disagree."""
    from raven.agent.loop import wiring

    monkeypatch.setattr(
        wiring.effort_levels,
        "levels_for",
        lambda model, declared=(), *, provider=None, refresh=False: tuple(declared) if declared else ("minimal", "low"),
    )
    loop = AgentLoop(
        provider=_ScriptedProvider([_text("ok")]),
        workspace=tmp_path,
        model="zai/glm-5",
        policy=TurnPolicy(max_iterations=6),
        tools=ToolWiring(restrict_to_workspace=True),
    )
    loop._live_config = _live_with_legacy_overlay(tmp_path)
    assert loop.session_reasoning_effort("cli:c", "high") == "high"


async def test_the_turn_reads_a_codex_accounts_levels_from_the_cache(tmp_path, monkeypatch):
    """The turn must never fetch the account catalogue; the RPC warms it."""
    from raven.agent.loop import wiring
    from raven.providers import codex_catalog

    monkeypatch.setattr(wiring.effort_levels, "levels_for", _REAL_LEVELS_FOR)
    calls = []

    def efforts(slug, *, refresh=False):
        calls.append((slug, refresh))
        return ("high",)

    monkeypatch.setattr(codex_catalog, "account_efforts", efforts)
    loop = AgentLoop(
        provider=_ScriptedProvider([_text("ok")]),
        workspace=tmp_path,
        model="openai-codex/gpt-5.6-sol",
        policy=TurnPolicy(max_iterations=6),
        tools=ToolWiring(restrict_to_workspace=True),
    )
    assert loop.session_reasoning_effort("cli:c", "high") == "high"
    assert calls == [("gpt-5.6-sol", False)]
