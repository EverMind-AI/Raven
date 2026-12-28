"""Tests for the usage_sink populated by AgentLoop and surfaced to the TUI.

Pins the wire shape that ``turn.send`` relays as ``message.complete.payload.usage``:
per-turn token counts plus the live context-window gauge (used / max / percent)
and the provider-reported cost. Before this, only the token counts were populated, so the
TUI context bar stayed frozen at 0% and never showed cost.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from litellm.llms.ollama.common_utils import OllamaModelInfo as _OllamaModelInfo

import raven.agent.loop.turn_path as agent_loop_main
import raven.rpc.methods.session as session_methods
from raven.agent.harness.action import DefaultAction
from raven.agent.hook import AgentHook, HookDecision
from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.recovery import RecoveryLimits
from raven.config.loader import load_config
from raven.config.raven import ContextConfig
from raven.contracts.llm_provider import ToolCallRequest
from raven.contracts.token_strategy import TokenStrategy, UsageSnapshot
from raven.contracts.tool import Tool
from raven.providers import rates, usage_record
from raven.providers.base import ErrorClassification, LLMProvider, LLMResponse
from raven.providers.binding import ModelBinding, use_binding
from raven.rpc.models import TurnUsage
from raven.rpc.spine import reported_usage
from raven.session.manager import SessionManager
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnRequest
from raven.token_wise import usage_context
from raven.token_wise.registry import StrategyRegistry
from raven.token_wise.usage_tracker import UsageTracker

# The real fetch, captured before conftest's autouse guard stubs it to {}.
_REAL_FETCH = rates._fetch_openrouter_models

# The real Ollama driver call, captured for the same reason: the suite's autouse
# guard replaces it with an offline stub, and ``litellm.utils`` reads the class
# at call time, so a test that wants the request path has to put it back.
_REAL_OLLAMA_INFO = _OllamaModelInfo.get_model_info
_REAL_OLLAMA_LOOKUP_INFO = getattr(_OllamaModelInfo, "look_up_model_info", None)


def _hide_litellm_entry(monkeypatch, *models: str) -> None:
    """Make LiteLLM's table miss these ids.

    The OpenRouter catalogue tier is only reached after LiteLLM reports no row,
    so a dependency bump that adds one would let tier 1 answer and leave the
    tier these tests pin unread.
    """
    import litellm

    table = {key: value for key, value in litellm.model_cost.items() if key not in models}
    monkeypatch.setattr(litellm, "model_cost", table)


class UsageProvider(LLMProvider):
    """Returns a fixed reply with a known usage snapshot. No tool calls."""

    def __init__(self, model: str, prompt_tokens: int, completion_tokens: int, extra: dict | None = None):
        super().__init__(api_key="test")
        self._model = model
        self._usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            **(extra or {}),
        }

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
        return LLMResponse(content="ok", finish_reason="stop", usage=self._usage)

    def get_default_model(self) -> str:
        return self._model


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


@pytest.fixture(autouse=True)
def _reset_openrouter_cache():
    rates.reset_openrouter_cache()
    yield
    rates.reset_openrouter_cache()


def _make_agent(
    workspace: Path,
    provider: LLMProvider,
    model: str,
    window: int | None,
    *,
    strategies: StrategyRegistry | None = None,
    context_config: ContextConfig | None = None,
    hooks: list[AgentHook] | None = None,
) -> AgentLoop:
    kwargs: dict = {}
    if window is not None or strategies is not None or context_config is not None:
        kwargs["engine"] = EngineWiring(
            context_window_tokens=window,
            strategies=strategies,
            context_config=context_config,
        )
    if hooks is not None:
        kwargs["host"] = HostWiring(hooks=hooks)
    return AgentLoop(
        provider=provider,
        workspace=workspace,
        model=model,
        **kwargs,
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
    )


@pytest.mark.asyncio
async def test_usage_sink_carries_context_gauge_and_cost(workspace):
    """A non-openrouter model fills used/percent against the configured window."""
    provider = UsageProvider("stub", prompt_tokens=6000, completion_tokens=2000)
    agent = _make_agent(workspace, provider, model="stub", window=40000)
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    assert sink["context_max"] == 40000
    assert sink["context_used"] == 8000
    assert sink["context_percent"] == 20
    assert sink["cost_usd"] is None
    assert sink["cost_missing_calls"] == 1


@pytest.mark.asyncio
async def test_usage_sink_carries_the_window_divided(workspace):
    """The window is divided as well as counted, so a page can say what fills it.

    The parts are the request the turn sent: the system prompt, the tool
    schemas, the conversation with the files it carried, and the memory and
    skills this turn recalled. The recalled segments reach ``measure_parts``
    only through the stash the assembler fills (``_last_window_parts``);
    without it ``memory`` is always zero, and a key-set assertion would pass
    on a window nobody divided. So the profile on disk has to be counted
    here.
    """
    profile = workspace / "user_memory" / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "user.md").write_text(
        "# User profile\n\n## Preferences\n\nThe user prefers short answers.\n",
        encoding="utf-8",
    )
    provider = UsageProvider("stub", prompt_tokens=6000, completion_tokens=2000)
    agent = _make_agent(workspace, provider, model="stub", window=40000)
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    parts = sink["context_parts"]
    assert set(parts) == {
        "system",
        "reasoning",
        "tools",
        "tool_calls",
        "conversation",
        "files",
        "memory",
        "skills",
    }
    assert parts["system"] > 0
    assert parts["conversation"] > 0
    assert parts["memory"] > 0
    assert parts["memory"] + parts["skills"] > 0


@pytest.mark.asyncio
async def test_a_turn_run_without_a_stream_fills_the_usage_sink_too(workspace):
    """A cron or wake turn runs without a stream; its ``message.complete``
    reports what it spent from the same sink a streamed turn fills."""
    provider = UsageProvider("stub", prompt_tokens=6000, completion_tokens=2000)
    agent = _make_agent(workspace, provider, model="stub", window=40000)
    sink: dict = {}
    source = Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM)

    async def emit(_event) -> None:
        return None

    await agent.run_turn(
        TurnRequest(origin=Origin.CRON, source=source, text="wake", conversation="test:c1"),
        emit,
        lambda: [],
        stream=False,
        usage_sink=sink,
        text_sink={},
    )

    assert (sink["prompt_tokens"], sink["completion_tokens"], sink["context_used"]) == (6000, 2000, 8000)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "used", "percent"),
    [
        ({"cache_read_input_tokens": 30000, "total_tokens": 38000, "prompt_tokens_include_cache": False}, 38000, 95),
        ({"cache_read_input_tokens": 30000}, 8000, 20),
    ],
    ids=["cache_reported_apart_from_prompt_tokens", "cache_already_inside_prompt_tokens"],
)
async def test_the_gauge_measures_the_window_not_the_bill(workspace, extra, used, percent):
    """A warm cache bills a fraction of the prompt and occupies all of it.

    The gauge divides by the context window, so it must count the cached prompt
    the provider reports apart from ``prompt_tokens`` -- and must not count it
    twice where ``prompt_tokens`` already contains it, which is why the
    add-back reads the provider's own ``prompt_tokens_include_cache``. The
    billed counts on the wire are untouched either way.
    """
    provider = UsageProvider("stub", prompt_tokens=6000, completion_tokens=2000, extra=extra)
    agent = _make_agent(workspace, provider, model="stub", window=40000)
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    assert sink["context_used"] == used
    assert sink["context_percent"] == percent
    assert sink["prompt_tokens"] == 6000
    assert sink["completion_tokens"] == 2000


def _patch_live_openrouter_window(monkeypatch, window: int) -> None:
    """Route the OpenRouter models fetch to report ``window`` for deepseek-v4-pro."""
    _hide_litellm_entry(monkeypatch, "openrouter/deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-pro")
    models = [
        {
            "id": "deepseek/deepseek-v4-pro",
            "context_length": window,
            "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
        }
    ]

    def handler(_req):
        return httpx.Response(200, content=json.dumps({"data": models}))

    real_client = httpx.Client

    def client_factory(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(rates, "_fetch_openrouter_models", _REAL_FETCH)
    monkeypatch.setattr(rates.httpx, "Client", client_factory)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)


@pytest.mark.asyncio
async def test_usage_sink_reuses_the_turns_window_without_a_live_lookup(workspace, monkeypatch, tmp_path):
    """The gauge divides by the window this turn was sized with.

    The report used to resolve the model id again with ``allow_fetch=True``,
    which could answer a different figure than the trimmer used (a daemon at
    the default address, or a live catalogue row). The turn's binding holds its
    window at the first consumer, so the report reads that.

    The probe is the resolver itself, not a count of HTTP clients: a turn
    legitimately touches the catalogue -- the trimmer's vision gate warms it in
    the background for an OpenRouter id -- so a client count measures that warm
    as well as a window read and cannot tell them apart. A spy on
    ``resolve_context_window`` names the read the report would have to make, in
    the three spellings that lookup has had.
    """
    import raven.agent.loop._shared as loop_shared
    from raven.providers import model_catalog_cache

    monkeypatch.setattr(model_catalog_cache, "_CACHE_PATH", tmp_path / "model-catalog.json", raising=False)
    _hide_litellm_entry(monkeypatch, "openrouter/deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-pro")

    calls: list[str] = []

    def spy(model, *args, **kwargs):
        calls.append(model)
        return 0

    monkeypatch.setattr(rates, "resolve_context_window", spy)
    monkeypatch.setattr(loop_shared, "resolve_context_window", spy, raising=False)
    monkeypatch.setattr(agent_loop_main, "resolve_context_window", spy, raising=False)

    provider = UsageProvider("openrouter/deepseek/deepseek-v4-pro", 1000, 500)
    agent = _make_agent(
        workspace,
        provider,
        model="openrouter/deepseek/deepseek-v4-pro",
        window=None,
    )
    monkeypatch.setattr(agent, "_supports_vision", lambda model=None: False)
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    assert sink["context_max"] == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert sink["context_max"] == agent.default_binding.context_window
    assert sink["context_used"] == 1500
    assert calls == [], "the report resolved a second window"


@pytest.mark.asyncio
async def test_usage_sink_context_max_stays_explicit_over_live_openrouter(workspace, monkeypatch):
    """An explicitly configured window wins even when the model's live window disagrees."""
    _patch_live_openrouter_window(monkeypatch, 163840)

    provider = UsageProvider("openrouter/deepseek/deepseek-v4-pro", 1000, 500)
    agent = _make_agent(
        workspace,
        provider,
        model="openrouter/deepseek/deepseek-v4-pro",
        window=8192,
    )
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    assert sink["context_max"] == 8192
    assert sink["context_used"] == 1500


@pytest.mark.asyncio
async def test_usage_sink_does_not_resolve_a_second_window(workspace, monkeypatch):
    """The report reads the held window; it does not ask the model id again.

    A second lookup can answer another figure -- a daemon at the default
    address, a live catalogue row -- which is how the gauge came to disagree
    with the window the trimmer used. The spy covers every spelling that lookup
    has had: the module that owns the function, the loop's shared namespace that
    re-exported it, and the turn module that imported it. A regression of the
    shape this fix removed therefore trips the assertion instead of passing on a
    name the module no longer defines.
    """
    import raven.agent.loop._shared as loop_shared

    calls: list[str] = []

    def spy(model, *args, **kwargs):
        calls.append(model)
        return 0

    monkeypatch.setattr(rates, "resolve_context_window", spy)
    monkeypatch.setattr(loop_shared, "resolve_context_window", spy, raising=False)
    monkeypatch.setattr(agent_loop_main, "resolve_context_window", spy, raising=False)

    provider = UsageProvider("stub", 1000, 500)
    agent = _make_agent(workspace, provider, model="stub", window=40000)
    monkeypatch.setattr(agent, "_supports_vision", lambda model=None: False)
    sink: dict = {}

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
        usage_sink=sink,
    )

    assert sink["context_max"] == 40000
    assert sink["context_used"] == 1500
    assert calls == [], "the report resolved a second window"


# --------------------------------------------------------------------------- #
# construction-time ladder: _context_window_explicit + refresh_context_window   #
# --------------------------------------------------------------------------- #


def test_no_configured_window_resolves_via_the_ladder_and_is_not_explicit(workspace):
    """An unresolvable model falls back to the documented default, not explicit."""
    provider = UsageProvider("stub", 0, 0)
    agent = _make_agent(workspace, provider, model="stub", window=None)

    assert agent.default_binding.configured_window is None
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_a_configured_window_is_explicit_at_construction(workspace):
    provider = UsageProvider("stub", 0, 0)
    agent = _make_agent(workspace, provider, model="stub", window=8192)

    assert agent.default_binding.configured_window == 8192
    assert agent.context_window_tokens == 8192


def test_a_pinned_window_outranks_the_model_a_session_switched_to(workspace, monkeypatch):
    """A pin is a deliberate override; the model a session runs on cannot discard it."""
    _patch_live_openrouter_window(monkeypatch, 163840)

    provider = UsageProvider("stub", 0, 0)
    agent = _make_agent(workspace, provider, model="stub", window=8192)

    switched = ModelBinding(provider, "openrouter/deepseek/deepseek-v4-pro", agent.default_binding.configured_window)
    with use_binding(switched):
        assert agent.context_window_tokens == 8192


def test_the_window_follows_the_model_the_turn_is_bound_to(workspace, monkeypatch):
    """Without an explicit pin, the window is whatever the turn's own model holds.

    Preparing the switched binding reads the in-process catalogue if an
    initialised LiteLLM has no answer for the model.
    """
    provider = UsageProvider("stub", 0, 0)
    agent = _make_agent(workspace, provider, model="stub", window=None)
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    rates._OPENROUTER_CACHE["deepseek/deepseek-v4-pro"] = {
        "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
        "context_length": 163840,
    }
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", time.time() - rates._OPENROUTER_CACHE_TTL - 1000)
    switched = ModelBinding(provider, "openrouter/deepseek/deepseek-v4-pro")
    window = asyncio.run(switched.ensure_context_window())
    with use_binding(switched, context_window=window):
        assert agent.context_window_tokens == 163840


# --------------------------------------------------------------------------- #
# allow_fetch=False: construction and refresh never touch the network        #
# --------------------------------------------------------------------------- #


def _forbid_network_client(monkeypatch):
    """Restore the real fetch, then count real ``httpx.Client`` builds.

    Not a raise: ``_fetch_openrouter_models`` wraps the fetch in
    ``except Exception`` to degrade on a network failure, so a raise from here
    would be swallowed as "the network failed" and the test would pass for the
    wrong reason. A counter the caller asserts is 0 actually distinguishes
    "never touched the network" from "touched it and degraded".
    """
    counter = {"calls": 0}
    real_client = rates.httpx.Client

    def _counting_client(*args, **kwargs):
        counter["calls"] += 1
        return real_client(*args, **kwargs)

    monkeypatch.setattr(rates, "_fetch_openrouter_models", _REAL_FETCH)
    monkeypatch.setattr(rates.httpx, "Client", _counting_client)
    return counter


def test_construction_on_an_openrouter_model_never_touches_the_network(workspace, monkeypatch, tmp_path):
    """The regression this fixes: constructing on an unmapped OpenRouter model
    used to fetch synchronously, blocking startup for up to 10s."""
    from raven.providers import model_catalog_cache

    monkeypatch.setattr(model_catalog_cache, "_CACHE_PATH", tmp_path / "model-catalog.json", raising=False)
    counter = _forbid_network_client(monkeypatch)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    reads = []
    monkeypatch.setattr(rates, "resolve_context_window", lambda *args, **kwargs: reads.append(args))

    provider = UsageProvider("openrouter/deepseek/deepseek-v4-pro", 0, 0)
    agent = _make_agent(workspace, provider, model="openrouter/deepseek/deepseek-v4-pro", window=None)

    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert not reads
    assert counter["calls"] == 0


@pytest.mark.asyncio
async def test_preparing_an_openrouter_window_reads_the_disk_cache_off_loop(workspace, monkeypatch, tmp_path):
    """Exercise the offline catalogue tier with explicit readiness."""
    from raven.providers import model_catalog_cache

    monkeypatch.setattr(model_catalog_cache, "_CACHE_PATH", tmp_path / "model-catalog.json", raising=False)

    provider = UsageProvider("stub", 0, 0)
    agent = _make_agent(workspace, provider, model="stub", window=None)

    counter = _forbid_network_client(monkeypatch)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    model_catalog_cache.save({"deepseek/deepseek-v4-pro": {"context_length": 163840}})
    reads = []
    load = model_catalog_cache.load

    def load_catalogue():
        reads.append(threading.get_ident())
        return load()

    monkeypatch.setattr(model_catalog_cache, "load", load_catalogue)
    switched = ModelBinding(provider, "openrouter/deepseek/deepseek-v4-pro")
    with use_binding(switched):
        assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        assert not reads
        assert await agent._prepare_turn_window() == 163840
        assert agent.context_window_tokens == 163840
    assert len(reads) == 1
    assert reads[0] != threading.get_ident()
    assert counter["calls"] == 0


class EffortProvider(UsageProvider):
    """Records the effort each call was sent at."""

    def __init__(self, model: str):
        super().__init__(model, 10, 5)
        self.efforts: list = []

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):  # noqa: E501
        self.efforts.append(reasoning_effort)
        return await super().chat(messages, tools, model, max_tokens, temperature, reasoning_effort, tool_choice)


def _point_config(tmp_path: Path, monkeypatch, payload: dict) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)


@pytest.mark.asyncio
async def test_a_call_runs_at_the_configured_effort(workspace, monkeypatch):
    """`agents.defaults.reasoningEffort` reaches the wire.

    The provider holds a configured default of its own, but it is frozen when
    the provider is constructed -- deliberately, so a credentials refresh
    cannot import a live `agents` section -- so an edit reached it only at a
    restart. The loop sends it explicitly instead.
    """
    _point_config(workspace, monkeypatch, {"agents": {"defaults": {"reasoningEffort": "high"}}})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert provider.efforts == ["high"]


@pytest.mark.asyncio
async def test_no_configured_effort_sends_none(workspace, monkeypatch):
    """Nothing passed, so the provider's own default stands. Sending an
    explicit None would switch that default off instead."""
    _point_config(workspace, monkeypatch, {})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="s1",
    )

    assert provider.efforts == [None]


async def _one_turn(agent: AgentLoop, session_key: str = "s1") -> None:
    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key=session_key,
    )


@pytest.mark.asyncio
async def test_the_sessions_own_pick_outranks_the_configured_effort(workspace, monkeypatch):
    """`session.set_effort` keeps the pick on the session's record, and the
    turn reads it there, where it reads the model: over the file's default."""
    _point_config(workspace, monkeypatch, {"agents": {"defaults": {"reasoningEffort": "high"}}})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)
    agent.sessions.get_or_create("s1").metadata["reasoning_effort"] = "low"

    await _one_turn(agent)

    assert provider.efforts == ["low"]


@pytest.mark.asyncio
async def test_the_sessions_own_pick_outranks_its_modes_effort(workspace, monkeypatch):
    """A mode's effort is the catalogue's word for every conversation in that
    mode; the pick is a person's word for this one, so it wins -- and without a
    pick the mode's effort stands, as before."""
    _point_config(workspace, monkeypatch, {})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)
    agent.set_session_policy("s1", mode="deep", reasoning_effort="medium")

    await _one_turn(agent)
    agent.sessions.get_or_create("s1").metadata["reasoning_effort"] = "minimal"
    await _one_turn(agent)

    assert provider.efforts == ["medium", "minimal"]


@pytest.mark.asyncio
async def test_a_pick_this_raven_does_not_know_is_ignored(workspace, monkeypatch):
    """A record written by a later raven may carry a word this one cannot
    send; the turn runs at the default rather than being refused."""
    _point_config(workspace, monkeypatch, {"agents": {"defaults": {"reasoningEffort": "high"}}})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)
    agent.sessions.get_or_create("s1").metadata["reasoning_effort"] = "turbo"

    await _one_turn(agent)

    assert provider.efforts == ["high"]


@pytest.mark.asyncio
async def test_a_cleared_pick_is_the_default_again(workspace, monkeypatch):
    """Cleared is null on the record, not absent (a metadata patch sets keys);
    both read as no pick."""
    _point_config(workspace, monkeypatch, {"agents": {"defaults": {"reasoningEffort": "medium"}}})
    provider = EffortProvider("stub")
    agent = _make_agent(workspace, provider, model="stub", window=None)
    agent.sessions.get_or_create("s1").metadata["reasoning_effort"] = None

    await _one_turn(agent)

    assert provider.efforts == ["medium"]


# --------------------------------------------------------------------------- #
# the cost is the turn's: every iteration, and every call it delegated          #
# --------------------------------------------------------------------------- #


def _usage(cost: float | None) -> dict:
    usage: dict = {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200}
    if cost is not None:
        usage["cost_usd"] = cost
    return usage


def _says(text: str, cost: float | None) -> LLMResponse:
    return LLMResponse(content=text, finish_reason="stop", usage=_usage(cost))


def _asks_for(tool: str, cost: float | None, **arguments) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCallRequest(id="c1", name=tool, arguments=arguments)],
        usage=_usage(cost),
    )


class ScriptedProvider(LLMProvider):
    """One scripted reply per call; the last entry answers any call after it."""

    def __init__(self, model: str, script: list[LLMResponse]):
        super().__init__(api_key="test")
        self._model = model
        self._script = script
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
        reply = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        return reply

    def get_default_model(self) -> str:
        return self._model


class DelegatingTool(Tool):
    """Spends the way a dispatched sub-agent does: in a session of its own,
    naming the delegating turn's session as its root (``usage_owner``, which
    is what the ACP prompt carries over and the sub-agent's turn binds)."""

    def __init__(self, tracker: UsageTracker, root: str, cost: float | None):
        self._tracker = tracker
        self._root = root
        self._cost = cost

    @property
    def name(self) -> str:
        return "delegate"

    @property
    def description(self) -> str:
        return "Hand the task to a sub-agent."

    @property
    def parameters(self) -> dict:
        return {"type": "object", "properties": {}}

    async def execute(self, **_kwargs) -> str:
        with usage_context.bind("acp:child", {"root_session_key": self._root}):
            await self._tracker.after_llm_call({}, UsageSnapshot(model="child/model", cost_usd=self._cost))
        return "the sub-agent answered"


def _costing_agent(
    workspace: Path,
    script: list[LLMResponse],
    *,
    strategies: StrategyRegistry | None = None,
    hooks: list[AgentHook] | None = None,
) -> AgentLoop:
    """An agent whose every billed call is the loop's own.

    The history builder is dropped because a summarising compaction is a model
    call of its own on the same provider, and a scripted provider cannot tell
    its calls from the turn's. Its calls, like the watch-work judgement's,
    reach the usage recorder only through the provider seam
    (``raven.providers.usage_record``), which a test here installs only when the
    seam is what it pins.
    """
    return _make_agent(
        workspace,
        ScriptedProvider("stub", script),
        model="stub",
        window=40000,
        strategies=strategies,
        context_config=ContextConfig(drop_segments=["compacting"]),
        hooks=hooks,
    )


async def _turn(agent: AgentLoop, sink: dict, session_key: str = "s1", *, streamed: bool = False) -> None:
    """One user turn. ``streamed`` drives it the way the RPC runner does every
    turn a gauge is shown for: through the streaming exit."""

    async def _watch(_text: str) -> None:
        return None

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key=session_key,
        usage_sink=sink,
        on_token_delta=_watch if streamed else None,
    )


@pytest.mark.asyncio
async def test_a_turn_costs_every_iteration_it_ran(workspace):
    """Two model calls, two prices, one turn: the bar shows their sum.

    The sink used to carry the final iteration's cost, so a turn that called a
    tool and then answered reported only the answer.
    """
    agent = _costing_agent(workspace, [_asks_for("list_dir", 0.002, path="."), _says("done", 0.003)])
    sink: dict = {}

    await _turn(agent, sink)

    assert sink["cost_usd"] == pytest.approx(0.005), "the tool-calling iteration, plus the one that answered"
    assert sink["cost_missing_calls"] == 0


@pytest.mark.asyncio
async def test_a_delegating_turn_costs_what_it_delegated(workspace):
    """The sub-agent's spend is the turn's spend.

    A sub-agent bills in its own session, so nothing on the delegating turn's
    own calls can see it; it names this turn's session as its root, and the
    recorder every billed call passes bills it here as well.
    """
    tracker = UsageTracker(persist=False)
    agent = _costing_agent(
        workspace,
        [_asks_for("delegate", 0.002), _says("done", 0.003)],
        strategies=StrategyRegistry([tracker]),
    )
    agent.tools.register(DelegatingTool(tracker, root="s1", cost=0.02))
    sink: dict = {}

    await _turn(agent, sink)

    assert sink["cost_usd"] == pytest.approx(0.025), "0.002 + 0.003 of its own, plus the 0.02 it delegated"
    assert sink["cost_missing_calls"] == 0


@pytest.mark.asyncio
async def test_a_turn_is_billed_once_while_the_provider_seam_listens_too(workspace):
    """Production installs the loop's own registry at the provider seam as well
    as binding it for the turn, so the seam and the loop hear the same call. The
    seam's row is the one kept, under the turn's session, and the loop adds
    none."""
    tracker = UsageTracker(persist=False)
    registry = StrategyRegistry([tracker])
    usage_record.install(registry.after_llm_call)
    agent = _costing_agent(
        workspace,
        [_asks_for("list_dir", 0.002, path="."), _says("done", 0.003)],
        strategies=registry,
    )
    sink: dict = {}

    await _turn(agent, sink)

    assert agent.provider.calls == 2
    billed = tracker.snapshot("s1")
    assert billed.calls == 2, "one row per model call, not one from the loop and one from the seam"
    assert billed.cost_usd == pytest.approx(0.005)
    assert tracker.total.calls == 2
    assert sink["cost_usd"] == pytest.approx(0.005)


@pytest.mark.asyncio
async def test_a_serving_generation_is_billed_alone_after_a_candidate_installs(workspace):
    """A candidate generation's assembly installs its registry process-wide
    before it is known to be usable, and the generation it would replace goes
    on serving. That generation's turn is billed to its own registry only: the
    seam used to record it into the candidate's, and the loop, no longer
    matching the installed sink, recorded it again into its own."""
    serving_tracker = UsageTracker(persist=False)
    serving = StrategyRegistry([serving_tracker])
    candidate_tracker = UsageTracker(persist=False)
    usage_record.install(StrategyRegistry([candidate_tracker]).after_llm_call)
    agent = _costing_agent(
        workspace,
        [_asks_for("list_dir", 0.002, path="."), _says("done", 0.003)],
        strategies=serving,
    )
    sink: dict = {}

    await _turn(agent, sink)

    assert agent.provider.calls == 2
    assert serving_tracker.total.calls == 2, "each call once, to the generation that made it"
    assert candidate_tracker.total.calls == 0, "the candidate billed nothing it did not make"


class _BestOfTwoAction(DefaultAction):
    """An Action that asks twice and keeps the second answer -- the shape
    ``ActionRequest`` names (best-of-n, a critic pass): one decision, two
    requests, one response handed back to the loop."""

    async def decide(self, request):
        await super().decide(request)
        return await super().decide(request)


@pytest.mark.asyncio
async def test_every_call_a_multi_call_action_makes_is_billed(workspace):
    """The loop records the one response ``decide`` returns. A claim over the
    whole decision would bill that one and lose the other request; the seam
    records both, under the turn's session, and the loop adds nothing."""
    tracker = UsageTracker(persist=False)
    registry = StrategyRegistry([tracker])
    usage_record.install(registry.after_llm_call)
    agent = _costing_agent(workspace, [_says("draft", 0.002), _says("final", 0.003)], strategies=registry)
    agent.harness = replace(agent.harness, action=_BestOfTwoAction())
    sink: dict = {}

    await _turn(agent, sink)

    assert agent.provider.calls == 2
    billed = tracker.snapshot("s1")
    assert billed.calls == 2, "both requests of the one decision, each once"
    assert billed.cost_usd == pytest.approx(0.005)
    assert tracker.total.calls == 2


@pytest.mark.asyncio
async def test_a_turn_that_ends_unpriced_still_reports_what_it_knows(workspace):
    """An unpriced call is unknown cost, not free, and it does not erase the
    price of the calls beside it -- theirs is a sum, its own is a count."""
    agent = _costing_agent(workspace, [_asks_for("list_dir", 0.002, path="."), _says("done", None)])
    sink: dict = {}

    await _turn(agent, sink)

    assert sink["cost_usd"] == pytest.approx(0.002)
    assert sink["cost_missing_calls"] == 1


@pytest.mark.asyncio
async def test_a_delegation_that_reports_no_price_is_counted_not_dropped(workspace):
    """The sub-agent ran on a model with no published price: the turn says how
    many calls it cannot price rather than billing them as zero."""
    tracker = UsageTracker(persist=False)
    agent = _costing_agent(
        workspace,
        [_asks_for("delegate", 0.002), _says("done", 0.003)],
        strategies=StrategyRegistry([tracker]),
    )
    agent.tools.register(DelegatingTool(tracker, root="s1", cost=None))
    sink: dict = {}

    await _turn(agent, sink)

    assert sink["cost_usd"] == pytest.approx(0.005)
    assert sink["cost_missing_calls"] == 1


@pytest.mark.asyncio
async def test_a_turn_is_not_billed_for_a_delegation_of_another_session(workspace):
    """The scope is found by root session key, so a sub-agent working for a
    turn in another conversation bills that one and not this one."""
    tracker = UsageTracker(persist=False)
    agent = _costing_agent(
        workspace,
        [_asks_for("delegate", 0.002), _says("done", 0.003)],
        strategies=StrategyRegistry([tracker]),
    )
    agent.tools.register(DelegatingTool(tracker, root="another-session", cost=0.02))
    sink: dict = {}

    await _turn(agent, sink)

    assert sink["cost_usd"] == pytest.approx(0.005)


# --------------------------------------------------------------------------- #
# the reading outlives the turn: stored on the reply, read back on a resume     #
# --------------------------------------------------------------------------- #


def _measured(prompt_tokens: int, completion_tokens: int, **extra) -> dict:
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        **extra,
    }


async def _resumed_usage(workspace: Path, monkeypatch, session_key: str) -> dict:
    cfg = load_config()
    cfg.agents.defaults.workspace = str(workspace)
    cfg.agents.defaults.context_window_tokens = 40000
    monkeypatch.setattr(session_methods, "load_config", lambda: cfg)
    result = await session_methods.session_resume({"session_id": session_key})
    return result["info"]["usage"]


def _stored_replies(workspace: Path, session_key: str) -> list[dict]:
    session = SessionManager(workspace).peek(session_key)
    assert session is not None, "the turn was not persisted"
    return [m for m in session.messages if m.get("role") == "assistant"]


@pytest.mark.asyncio
async def test_each_reply_is_stored_with_the_window_its_call_measured(workspace):
    """The gauge's reading is kept on the reply its call produced.

    Live, the reading reaches the meter through the stream caller's sink and is
    gone once ``message.complete`` is sent. A reload has nothing to redraw it
    from but the stored log, which is not what the model was sent: the context
    engine compacts on its own. So every reply carries the reading of the call
    that wrote it -- the tool-calling one as well as the answer -- with no sink
    asked for, since a conversation held on a channel is opened in the browser
    too.
    """
    agent = _costing_agent(
        workspace,
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="c1", name="list_dir", arguments={"path": "."})],
                usage=_measured(6000, 200),
            ),
            LLMResponse(content="done", finish_reason="stop", usage=_measured(6500, 300)),
        ],
    )

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="tui:c1",
    )

    replies = _stored_replies(workspace, "tui:c1")
    assert [r.get("context_used") for r in replies] == [6200, 6800]
    assert all("_context_used" not in r for r in replies), f"the in-flight private key was stored: {replies}"


@pytest.mark.asyncio
async def test_each_reply_is_stored_with_the_breakdown_its_call_measured(workspace):
    """The divided window is kept on the reply its call produced, sink or not.

    The live card reads the breakdown off ``message.complete``; a page that
    reloads onto the conversation has only the stored rows. The parts cannot be
    re-measured from the log afterwards -- the remembered segments are not in
    it -- so each reply carries its own, the way it carries the window reading.
    """
    agent = _costing_agent(
        workspace,
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="c1", name="list_dir", arguments={"path": "."})],
                usage=_measured(6000, 200),
            ),
            LLMResponse(content="done", finish_reason="stop", usage=_measured(6500, 300)),
        ],
    )

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="tui:c1",
    )

    replies = _stored_replies(workspace, "tui:c1")
    keys = {
        "system",
        "reasoning",
        "tools",
        "tool_calls",
        "conversation",
        "files",
        "memory",
        "skills",
    }
    assert [set(r.get("context_parts") or {}) for r in replies] == [keys, keys]
    assert all("_context_parts" not in r for r in replies), f"the in-flight private key was stored: {replies}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "used"),
    [
        ({"cache_read_input_tokens": 30000, "prompt_tokens_include_cache": False}, 38000),
        ({"cache_read_input_tokens": 30000}, 8000),
    ],
    ids=["cache_reported_apart_from_prompt_tokens", "cache_already_inside_prompt_tokens"],
)
async def test_a_resumed_session_shows_the_reading_the_live_turn_showed(workspace, monkeypatch, extra, used):
    """The meter must not move when the page reloads or the reader switches back."""
    agent = _costing_agent(
        workspace, [LLMResponse(content="ok", finish_reason="stop", usage=_measured(6000, 2000, **extra))]
    )
    sink: dict = {}
    await _turn(agent, sink, session_key="tui:c1")

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == used
    assert (usage["context_used"], usage["context_percent"]) == (sink["context_used"], sink["context_percent"])
    assert usage["context_parts"] == sink["context_parts"]
    assert usage["context_estimated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [{}, _measured(0, 0)], ids=["no_usage_reported", "zero_tokens_reported"])
async def test_a_reply_whose_call_reported_no_usage_carries_no_reading(workspace, usage):
    """Absent means unknown, so a resume reads past it to an earlier reading
    rather than drawing an empty window."""
    agent = _costing_agent(workspace, [LLMResponse(content="ok", finish_reason="stop", usage=usage)])

    await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text="hi",
        ),
        session_key="tui:c1",
    )

    (reply,) = _stored_replies(workspace, "tui:c1")
    assert "context_used" not in reply and "_context_used" not in reply, reply
    assert "context_parts" not in reply and "_context_parts" not in reply, reply


class _ReviseTheAnswer(AgentHook):
    async def after_iteration(self, ctx):
        if ctx.response is not None and not ctx.response.has_tool_calls:
            return HookDecision(short_circuit_result="reviewed answer")
        return HookDecision()


class _RefuseTheTools(AgentHook):
    async def before_execute_tools(self, ctx):
        return HookDecision(short_circuit_result="tools refused")


class _EndAfterTheTools(AgentHook):
    async def after_iteration(self, ctx):
        if ctx.response is not None and ctx.response.has_tool_calls:
            return HookDecision(short_circuit_result="stopped after the tools")
        return HookDecision()


_CALLS_A_TOOL = LLMResponse(
    content="",
    tool_calls=[ToolCallRequest(id="c1", name="list_dir", arguments={"path": "."})],
    usage=_measured(6000, 2000),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hook", "reply", "put_in_place"),
    [
        (
            _ReviseTheAnswer(),
            LLMResponse(content="first draft", finish_reason="stop", usage=_measured(6000, 2000)),
            "reviewed answer",
        ),
        (_RefuseTheTools(), _CALLS_A_TOOL, "tools refused"),
        (_EndAfterTheTools(), _CALLS_A_TOOL, "stopped after the tools"),
    ],
    ids=[
        "after_iteration_replaces_the_answer",
        "before_execute_tools_replaces_a_tool_call",
        "after_iteration_ends_after_the_tools",
    ],
)
async def test_a_reply_a_hook_put_in_place_of_the_calls_keeps_that_calls_reading(
    workspace, monkeypatch, hook, reply, put_in_place
):
    """A hook's text stands in for what the model said, not for the call: the
    live meter already showed that call's window, so a resume must show it too.
    After a tool call, the call's own row carries the reading, so the text a
    hook ends the turn with there needs none."""
    agent = _costing_agent(workspace, [reply], hooks=[hook])
    sink: dict = {}
    await _turn(agent, sink, session_key="tui:c1")

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert put_in_place in [r.get("content") for r in _stored_replies(workspace, "tui:c1")], "the hook's text was filed"
    assert sink["context_used"] == 8000
    assert (usage["context_used"], usage["context_percent"]) == (sink["context_used"], sink["context_percent"])
    assert usage["context_estimated"] is False


_ANSWERS_THROUGH_THE_MESSAGE_TOOL = LLMResponse(
    content="",
    tool_calls=[ToolCallRequest(id="c1", name="message", arguments={"content": "here it is"})],
    usage=_measured(6000, 200),
)


def _says_nothing(usage: dict) -> LLMResponse:
    return LLMResponse(content="", finish_reason="stop", usage=usage)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "empty_replies", "live"),
    [
        (
            RecoveryLimits(llm_error_retry_delays=()),
            [_says_nothing(_measured(7000, 0)), _says_nothing(_measured(7400, 0))],
            7400,
        ),
        (RecoveryLimits(enabled=False), [_says_nothing(_measured(7000, 0))], 7000),
        (RecoveryLimits(llm_error_retry_delays=()), [_says_nothing(_measured(7000, 0)), _says_nothing({})], 7000),
    ],
    ids=["recovery_spent", "recovery_off", "last_empty_reply_unreported"],
)
async def test_a_turn_that_ends_on_an_empty_reply_keeps_that_calls_reading(
    workspace, monkeypatch, limits, empty_replies, live
):
    """The model answered through the message tool and then said nothing more,
    so the turn completes on a call whose reply is not filed. The live meter
    showed the last window reported, which ends at the newest row the turn
    kept, so a resume must show it too: recovery's scaffolding is dropped, and
    a call that reported nothing leaves the reading before it standing."""
    agent = AgentLoop(
        provider=ScriptedProvider("stub", [_ANSWERS_THROUGH_THE_MESSAGE_TOOL, *empty_replies]),
        workspace=workspace,
        model="stub",
        engine=EngineWiring(context_window_tokens=40000, context_config=ContextConfig(drop_segments=["compacting"])),
        policy=TurnPolicy(max_iterations=6, empty_recovery=limits),
        tools=ToolWiring(restrict_to_workspace=True),
    )

    async def _delivered(_content: str, _media: list[str]) -> None:
        return None

    agent.tools.get("message").set_send_callback(_delivered)
    sink: dict = {}
    await _turn(agent, sink, session_key="tui:c1")

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == live
    assert (usage["context_used"], usage["context_percent"]) == (sink["context_used"], sink["context_percent"])
    assert usage["context_estimated"] is False


def _fails_to_answer(usage: dict) -> LLMResponse:
    return LLMResponse(
        content="Error calling LLM (network@stub): connection reset",
        finish_reason="error",
        usage=usage,
        error_classification=ErrorClassification("network", retryable=False),
    )


@pytest.mark.asyncio
async def test_an_answered_turn_that_ends_on_a_provider_error_keeps_that_calls_reading(workspace, monkeypatch):
    """The answer went out through the message tool, so the provider error
    that follows ends the turn without failing it, and its reply is not filed
    either. The live meter showed that call's window, which ends at the newest
    row the turn kept."""
    agent = AgentLoop(
        provider=ScriptedProvider("stub", [_ANSWERS_THROUGH_THE_MESSAGE_TOOL, _fails_to_answer(_measured(7100, 0))]),
        workspace=workspace,
        model="stub",
        engine=EngineWiring(context_window_tokens=40000, context_config=ContextConfig(drop_segments=["compacting"])),
        policy=TurnPolicy(max_iterations=6, empty_recovery=RecoveryLimits(llm_error_retry_delays=())),
        tools=ToolWiring(restrict_to_workspace=True),
    )

    async def _delivered(_content: str, _media: list[str]) -> None:
        return None

    agent.tools.get("message").set_send_callback(_delivered)
    sink: dict = {}
    await _turn(agent, sink, session_key="tui:c1")

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == 7100
    assert (usage["context_used"], usage["context_percent"]) == (sink["context_used"], sink["context_percent"])
    assert usage["context_estimated"] is False


def _failing_agent(workspace: Path, limits: RecoveryLimits, script: list[LLMResponse]) -> AgentLoop:
    return AgentLoop(
        provider=ScriptedProvider("stub", script),
        workspace=workspace,
        model="stub",
        engine=EngineWiring(context_window_tokens=40000, context_config=ContextConfig(drop_segments=["compacting"])),
        policy=TurnPolicy(max_iterations=6, empty_recovery=limits),
        tools=ToolWiring(restrict_to_workspace=True),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "script", "live"),
    [
        (RecoveryLimits(enabled=False), [_says_nothing(_measured(7000, 0))], 7000),
        (
            RecoveryLimits(llm_error_retry_delays=()),
            [_says_nothing(_measured(7000, 0)), _says_nothing(_measured(7400, 0))],
            7400,
        ),
        (RecoveryLimits(llm_error_retry_delays=()), [_says_nothing(_measured(7000, 0)), _says_nothing({})], 7000),
        (RecoveryLimits(llm_error_retry_delays=()), [_fails_to_answer(_measured(7100, 0))], 7100),
    ],
    ids=["first_reply_empty", "every_retry_empty", "last_retry_unreported", "provider_error"],
)
async def test_a_failed_turn_that_filed_no_reply_keeps_its_reading_on_the_failure(
    workspace, monkeypatch, limits, script, live
):
    """No call of the turn left a row behind: each reply was empty or an error,
    and the question was filed before the first call. The failure the turn
    files is then the only row it adds, so that is where the live meter's last
    reading has to go for a resume to show it."""
    agent = _failing_agent(workspace, limits, script)
    sink: dict = {}

    with pytest.raises(AnswerlessTurnError):
        await _turn(agent, sink, session_key="tui:c1")

    failure = _stored_replies(workspace, "tui:c1")[-1]
    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == live
    assert failure["turn_ended"]["status"] == "failed"
    assert failure["context_used"] == live
    assert sink["context_parts"]
    assert failure["context_parts"] == sink["context_parts"]
    assert (usage["context_used"], usage["context_percent"]) == (sink["context_used"], sink["context_percent"])
    assert usage["context_parts"] == sink["context_parts"]
    assert usage["context_estimated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cut", "status"),
    [(asyncio.CancelledError, "cancelled"), (RuntimeError, "failed")],
    ids=["cancelled", "crashed"],
)
async def test_a_turn_cut_short_after_a_call_keeps_that_calls_reading_on_its_marker(
    workspace, monkeypatch, cut, status
):
    """A stop or a crash files the same marker an answerless turn does, and it
    can come right after a call whose empty reply left no row behind."""
    agent = _failing_agent(workspace, RecoveryLimits(llm_error_retry_delays=()), [_says_nothing(_measured(7000, 0))])
    strip = agent._strip_think
    seen: list[str | None] = []

    def _cut_on_the_retry(text):
        seen.append(text)
        if len(seen) > 1:
            raise cut("the turn was cut short")
        return strip(text)

    monkeypatch.setattr(agent, "_strip_think", _cut_on_the_retry)

    sink: dict = {}
    with pytest.raises(cut):
        await _turn(agent, sink, session_key="tui:c1")

    marker = _stored_replies(workspace, "tui:c1")[-1]
    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert marker["turn_ended"]["status"] == status
    assert marker["context_used"] == 7000
    assert sink["context_parts"]
    assert marker["context_parts"] == sink["context_parts"]
    assert (usage["context_used"], usage["context_estimated"]) == (7000, False)
    assert usage["context_parts"] == sink["context_parts"]


@pytest.mark.asyncio
async def test_a_failed_turn_that_measured_nothing_files_no_reading(workspace):
    """Nothing measured means nothing to file, so a resume falls back to its estimate."""
    agent = _failing_agent(workspace, RecoveryLimits(llm_error_retry_delays=()), [_fails_to_answer({})])

    with pytest.raises(AnswerlessTurnError):
        await _turn(agent, {}, session_key="tui:c1")

    assert "context_used" not in _stored_replies(workspace, "tui:c1")[-1]


def _fails_in_transport(usage: dict) -> LLMResponse:
    return LLMResponse(
        content="The upstream reported a failed call instead of an answer.",
        finish_reason="error",
        usage=usage,
        error_classification=ErrorClassification("upstream_transport_failure", retryable=False),
    )


_LISTS_THE_WORKSPACE = LLMResponse(
    content="",
    tool_calls=[ToolCallRequest(id="c1", name="list_dir", arguments={"path": "."})],
    usage=_measured(6000, 200),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True], ids=["failed", "answered"])
async def test_a_call_that_failed_in_transport_reads_no_window(workspace, monkeypatch, answered):
    """The upstream's account of a call it failed is no reading of the window:
    it may be the very accounting that flagged the call, billed at a size the
    request cannot have been. Neither the live meter nor the stored record takes
    it, so both stay on the call before."""
    first = _ANSWERS_THROUGH_THE_MESSAGE_TOOL if answered else _LISTS_THE_WORKSPACE
    agent = _failing_agent(
        workspace,
        RecoveryLimits(llm_error_retry_delays=()),
        [first, _fails_in_transport(_measured(5, 0, cost_usd=0.002))],
    )

    async def _delivered(_content: str, _media: list[str]) -> None:
        return None

    agent.tools.get("message").set_send_callback(_delivered)
    sink: dict = {}
    if answered:
        await _turn(agent, sink, session_key="tui:c1")
    else:
        with pytest.raises(AnswerlessTurnError):
            await _turn(agent, sink, session_key="tui:c1")

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == 6200
    # The cost is the turn's, a flow, and the failed call was still billed.
    assert sink["cost_usd"] == pytest.approx(0.002)
    assert (usage["context_used"], usage["context_estimated"]) == (6200, False)


# What the incident's upstream returned: an empty reply to a prompt of thousands
# of tokens, billed as one. Through the streaming exit it reaches the transport
# verdict on its accounting alone.
_A_CALL_THE_UPSTREAM_NEVER_READ = LLMResponse(
    content="", finish_reason="stop", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
)


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True], ids=["failed", "answered"])
async def test_a_streamed_call_that_failed_in_transport_reads_no_window(workspace, monkeypatch, answered):
    """The pairing production makes: a streamed turn with a usage sink. The
    streaming exit returns the call the upstream failed with the verdict the
    other exit gives it, and its one-token account must not become the window
    on the live meter, the kept row or the failure marker."""
    first = _ANSWERS_THROUGH_THE_MESSAGE_TOOL if answered else _LISTS_THE_WORKSPACE
    agent = _failing_agent(
        workspace, RecoveryLimits(enabled=False, llm_error_retry_delays=()), [first, _A_CALL_THE_UPSTREAM_NEVER_READ]
    )

    async def _delivered(_content: str, _media: list[str]) -> None:
        return None

    agent.tools.get("message").set_send_callback(_delivered)
    sink: dict = {}
    if answered:
        await _turn(agent, sink, session_key="tui:c1", streamed=True)
    else:
        with pytest.raises(AnswerlessTurnError):
            await _turn(agent, sink, session_key="tui:c1", streamed=True)

    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == 6200
    assert (usage["context_used"], usage["context_estimated"]) == (6200, False)


@pytest.mark.asyncio
async def test_a_last_call_that_read_no_window_leaves_the_live_reading_where_the_record_is(workspace, monkeypatch):
    """A usage block of zeros is no reading, so the record keeps the call
    before it. The live meter has to keep it too: emptied, the failure's error
    carries no usage at all and the ring stays a turn behind the record."""
    agent = _failing_agent(
        workspace, RecoveryLimits(enabled=False), [_LISTS_THE_WORKSPACE, _says_nothing(_measured(0, 0))]
    )
    sink: dict = {}

    with pytest.raises(AnswerlessTurnError):
        await _turn(agent, sink, session_key="tui:c1", streamed=True)

    failure = _stored_replies(workspace, "tui:c1")[-1]
    usage = await _resumed_usage(workspace, monkeypatch, "tui:c1")

    assert sink["context_used"] == 6200
    assert (reported_usage(sink) or {}).get("context_used") == 6200
    assert failure["context_used"] == 6200
    assert (usage["context_used"], usage["context_estimated"]) == (6200, False)


@pytest.mark.asyncio
async def test_a_turn_whose_calls_read_no_window_still_reports_a_whole_usage(workspace):
    """With no earlier reading to keep, a call that reads none still fills the
    sink: an answered turn's ``message.complete`` sends it as it is, and the
    counts are what make it a ``TurnUsage``."""
    agent = _failing_agent(
        workspace,
        RecoveryLimits(enabled=False),
        [LLMResponse(content="done", finish_reason="stop", usage=_measured(0, 0))],
    )
    sink: dict = {}

    await _turn(agent, sink, session_key="tui:c1", streamed=True)

    assert TurnUsage.model_validate(sink).context_used == 0
    assert reported_usage(sink) is None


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


# --------------------------------------------------------------------------- #
# an auto-routed turn is sized, trimmed and reported for the model it sends to #
# --------------------------------------------------------------------------- #

#: The model the session starts on: a direct vendor route whose window this
#: module's static table documents, so the default answer needs no daemon.
_ROUTE_DEFAULT_MODEL = "minimax/MiniMax-M3.1-Flash"
#: The model the router picks: a synthetic local id the stand-in daemon reports
#: a small window for, so the two answers are distinguishable by magnitude.
_ROUTE_PICKED_MODEL = "ollama-chat/raven-routed"
_ROUTE_PICKED_WINDOW = 8192
#: A second picked model at the same daemon, with its own figure: the pair is
#: what proves alternating routes leave nothing behind.
_ROUTE_OTHER_MODEL = "ollama-chat/raven-other"
_ROUTE_OTHER_WINDOW = 4096


class _ChainRouter:
    """A stable router: the test decides which model (if any) each turn picks."""

    def __init__(self) -> None:
        self.answer: str | None = None
        self.chain: list[str] = []
        self.prompts: list[str] = []

    async def select_model_chain(self, prompt: str) -> tuple[str | None, list[str]]:
        self.prompts.append(prompt)
        return self.answer, list(self.chain)


def _stub_turn_edges(loop: AgentLoop) -> None:
    """No-op the sandbox/MCP bring-up so a text-only turn runs without a VM."""

    async def _noop(**_kw) -> None:
        return None

    loop._start_executor = _noop
    loop._connect_mcp = _noop


def _serve_ollama_window(monkeypatch, window: "int | dict[str, int]") -> list[str]:
    """Point LiteLLM's Ollama driver at a loopback stand-in and count the asks.

    ``window`` is one figure for every model, or a mapping from the name the
    driver posts to the figure that model's daemon reported -- the latter lets
    two routed models be told apart by magnitude at one address.

    Lifted out of the suite's offline guard the same way ``test_provider_rates``
    does: ``litellm.utils`` reads ``OllamaModelInfo`` at call time, so a socket
    alone would still be answered by the stub. The answer is what the probe
    files in the endpoint memo, which is the figure the turn must adopt for a
    fixed single-endpoint section.
    """
    import http.server

    hits: list[str] = []

    class _Daemon(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 -- the name http.server dispatches on
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length)
            hits.append(self.path)
            value = window
            if isinstance(window, dict):
                try:
                    name = str(json.loads(raw or b"{}").get("name") or "")
                except Exception:
                    name = ""
                value = window.get(name, window.get(name.split("/")[-1], None))
                if value is None:
                    value = next(iter(window.values()))
            body = json.dumps({"model_info": {"llama.context_length": value}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the suite's output clean
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_API_BASE", f"http://127.0.0.1:{server.server_address[1]}")

    import litellm

    litellm.get_model_info.cache_clear()
    rates.reset_openrouter_cache()
    monkeypatch.setattr(_OllamaModelInfo, "get_model_info", _REAL_OLLAMA_INFO)
    if _REAL_OLLAMA_LOOKUP_INFO is not None:
        monkeypatch.setattr(_OllamaModelInfo, "look_up_model_info", _REAL_OLLAMA_LOOKUP_INFO)
    return hits


def _capture_acompletion(
    monkeypatch, *, fail_first: int = 0, error: str = "maximum context length exceeded"
) -> list[dict]:
    """Record what the production resolver hands LiteLLM, with a billable usage.

    The turn's report is only filled for a call that reports usage, so the fake
    reply carries a reading; every field the adapter reads is given an explicit
    value so a mock attribute cannot be mistaken for one (a truthy
    ``reasoning_content`` would be filed as thinking).

    ``fail_first`` raises that many times before answering, with a message the
    provider's own classifier reads as a context overflow: one ordinary refusal
    through the real retry/recovery path, without a second fake seam.
    """
    from unittest.mock import MagicMock

    seen: list[dict] = []
    failures = {"left": fail_first}

    async def fake_acompletion(**kwargs):
        seen.append(kwargs)
        if failures["left"] > 0:
            failures["left"] -= 1
            raise RuntimeError(error)
        # A real dict, not a mock: the adapter and the loop both call ``.get``
        # on the protocol usage, and a mock method would answer with a mock.
        usage = {
            "prompt_tokens": 1200,
            "completion_tokens": 40,
            "total_tokens": 1240,
            "prompt_tokens_include_cache": True,
        }
        message = MagicMock(
            content="ok",
            tool_calls=None,
            reasoning_content=None,
            thinking_blocks=None,
            refusal=None,
            provider_specific_fields=None,
        )
        return MagicMock(
            choices=[MagicMock(message=message, finish_reason="stop", index=0)],
            usage=usage,
            model=None,
            provider=None,
            id="turn-reply",
            _hidden_params={},
        )

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    return seen


def _routed_gateway_loop(
    workspace: Path, monkeypatch, base: str, *, strategies: StrategyRegistry | None = None
) -> tuple[AgentLoop, _ChainRouter]:
    """A gateway-shaped loop: the production resolver, plus this test's router.

    ``make_resolving_provider`` is what ``raven gateway`` builds, and the router
    is the auto-routing decision under test. The session's binding starts on the
    default model while the router can pick another, which is the production
    shape the budget used to size by the binding alone.
    """
    from raven.config.schema import Config
    from raven.providers.factory import make_resolving_provider

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": _ROUTE_DEFAULT_MODEL}},
            "providers": {
                # ``chat`` keeps the default route on the LiteLLM path the test
                # fakes, exactly as a configured section without a protocol in
                # another family could otherwise infer a native client.
                "minimax": {"apiKey": "test", "protocol": "chat"},
                "ollama_chat": {"apiBase": base, "models": [_ROUTE_PICKED_MODEL, _ROUTE_OTHER_MODEL]},
            },
        }
    )
    provider = make_resolving_provider(config, allow_unconfigured=True)
    router = _ChainRouter()
    kwargs: dict = {}
    if strategies is not None:
        kwargs["engine"] = EngineWiring(strategies=strategies)
    loop = AgentLoop(provider=provider, workspace=workspace, model=_ROUTE_DEFAULT_MODEL, router=router, **kwargs)
    _stub_turn_edges(loop)
    monkeypatch.setattr(loop, "_supports_vision", lambda model=None: False)
    return loop, router


async def _spine_turn(loop: AgentLoop, sink: dict, text: str = "hi", *, stream: bool = False):
    """One turn through the real ``run_turn`` entry, not ``_process_message``."""

    async def emit(_event) -> None:
        return None

    def drain() -> list:
        return []

    return await loop.run_turn(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="test", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
            text=text,
            conversation="test:auto-route",
        ),
        emit,
        drain,
        stream=stream,
        usage_sink=sink,
    )


@pytest.mark.asyncio
async def test_an_auto_routed_turn_is_sized_and_reported_for_the_picked_model(workspace, monkeypatch):
    """The budget, trimmer and gauge follow the model the router actually sends to.

    The session binding names the documented 1,000,000-token model; the router
    picks a local id whose stand-in daemon reports 8,192. Before this, assembly
    resolved the binding's window (the number passed to ``_prepare_turn_window``
    was used only for the vision verdict), so the prompt was trimmed against
    1,000,000 while the request went to an 8k model, and the turn's
    ``context_max`` reported the window it never divided. This runs the real
    ``run_turn`` entry: the production gateway resolver, the real assembler and
    budget, the real send path, with LiteLLM's client faked at its boundary.
    """
    import os

    hits = _serve_ollama_window(monkeypatch, _ROUTE_PICKED_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]

    # Both facts are on hand before the turn, so the assertions below are not
    # vacuous: the pick's daemon answer exists, and the default's documented row
    # is a different magnitude.
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROUTE_PICKED_WINDOW
    assert rates._endpoint_memo(_ROUTE_PICKED_MODEL) == (_ROUTE_PICKED_WINDOW, None)
    assert rates.documented_context_window(_ROUTE_DEFAULT_MODEL) == 1_000_000
    assert hits == ["/api/show"]

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    router.answer = _ROUTE_PICKED_MODEL
    seen = _capture_acompletion(monkeypatch)
    budgets: list = []
    real_budget = loop.harness.memory.token_budget

    def capture_budget(selected_skills=None):
        budget = real_budget(selected_skills)
        budgets.append(budget)
        return budget

    monkeypatch.setattr(loop.harness.memory, "token_budget", capture_budget)

    # What the engine's own readers see at the moment of assembly: the loop
    # property the budget is built from, and the shared ``active_window`` the
    # history trimmer and consolidator size themselves with. Both must answer
    # with the routed model's window, not the binding's.
    from raven.providers.binding import active_window

    real_assemble = loop.harness.memory.assemble
    sizes: list[tuple[int, int]] = []

    async def capture_assemble(*args, **kwargs):
        sizes.append((loop.context_window_tokens, active_window(0)))
        return await real_assemble(*args, **kwargs)

    monkeypatch.setattr(loop.harness.memory, "assemble", capture_assemble)
    sink: dict = {}

    outcome = await _spine_turn(loop, sink)

    assert router.prompts == ["hi"], "the router saw this turn's question"
    assert budgets and budgets[-1].context_length == _ROUTE_PICKED_WINDOW, "the prompt budget is the picked model's"
    assert sizes and sizes[0] == (_ROUTE_PICKED_WINDOW, _ROUTE_PICKED_WINDOW), "the engine sized assembly by it too"
    assert seen[-1]["model"] == loop.provider.wire_model_id(_ROUTE_PICKED_MODEL), "the request went to the picked model"
    assert outcome.model == _ROUTE_PICKED_MODEL, "the turn reports the model it called"
    assert sink["context_max"] == _ROUTE_PICKED_WINDOW, "the gauge divides by the window it was sized with"
    assert sink["context_used"] == 1240
    assert sink["context_percent"] == round(100 * 1240 / _ROUTE_PICKED_WINDOW)
    # The routed answer was never written to the session's retained route.
    assert loop.default_binding.__dict__.get("_context_window") is None


@pytest.mark.asyncio
async def test_a_turn_that_returns_to_the_default_does_not_reuse_the_routed_window(workspace, monkeypatch):
    """Alternating routes leave no residue: the next turn resolves its own binding.

    The routed window was held on the previous turn's context, not on the
    binding, so a turn the router leaves on the default must assemble, trim and
    report against the default's documented figure. A second picked model in
    between proves the hold is model-keyed rather than "whatever ran last".
    """
    import os

    _serve_ollama_window(
        monkeypatch,
        {"raven-routed": _ROUTE_PICKED_WINDOW, "raven-other": _ROUTE_OTHER_WINDOW},
    )
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROUTE_PICKED_WINDOW
    assert rates.resolve_context_window(_ROUTE_OTHER_MODEL, allow_fetch=True) == _ROUTE_OTHER_WINDOW
    assert rates._endpoint_memo(_ROUTE_PICKED_MODEL) == (_ROUTE_PICKED_WINDOW, None)
    assert rates._endpoint_memo(_ROUTE_OTHER_MODEL) == (_ROUTE_OTHER_WINDOW, None)

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    seen = _capture_acompletion(monkeypatch)
    budgets: list = []
    real_budget = loop.harness.memory.token_budget

    def capture_budget(selected_skills=None):
        budget = real_budget(selected_skills)
        budgets.append(budget)
        return budget

    monkeypatch.setattr(loop.harness.memory, "token_budget", capture_budget)

    router.answer = _ROUTE_PICKED_MODEL
    routed_sink: dict = {}
    await _spine_turn(loop, routed_sink)
    assert routed_sink["context_max"] == _ROUTE_PICKED_WINDOW

    router.answer = _ROUTE_OTHER_MODEL
    other_sink: dict = {}
    await _spine_turn(loop, other_sink)
    assert budgets[-1].context_length == _ROUTE_OTHER_WINDOW, "the second pick is sized by its own figure"
    assert other_sink["context_max"] == _ROUTE_OTHER_WINDOW
    assert loop.default_binding.__dict__.get("_context_window") is None, "neither pick reached the binding"

    router.answer = None
    default_sink: dict = {}
    outcome = await _spine_turn(loop, default_sink)

    assert budgets[-1].context_length == 1_000_000, "the default turn is sized by the default's window"
    assert seen[-1]["model"] == loop.provider.wire_model_id(_ROUTE_DEFAULT_MODEL)
    assert outcome.model == _ROUTE_DEFAULT_MODEL
    assert default_sink["context_max"] == 1_000_000, "no routed figure survived into the next turn"
    assert loop.default_binding.__dict__.get("_context_window") == 1_000_000, "the default resolved its own row"
    assert "test:auto-route" not in loop._session_bindings, "routing wrote no session binding"


@pytest.mark.asyncio
async def test_an_explicit_window_outranks_the_picked_models_route(workspace, monkeypatch):
    """A user-pinned ``contextWindowTokens`` is still the turn's window.

    The pin rides on the binding and is copied to the routed binding the turn
    sizes with, so a smaller auto-routed model does not overwrite a number the
    user meant for whatever runs.
    """
    import os

    from raven.home import get_config_path

    _serve_ollama_window(monkeypatch, _ROUTE_PICKED_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROUTE_PICKED_WINDOW

    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # The pin goes beside the suite's own baseline switches (permissions and the
    # Hub opt-out), so this writes the one setting under test and leaves the
    # rest of the file the run started with.
    payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    payload.setdefault("agents", {}).setdefault("defaults", {})["contextWindowTokens"] = 50_000
    path.write_text(json.dumps(payload), encoding="utf-8")

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    router.answer = _ROUTE_PICKED_MODEL
    seen = _capture_acompletion(monkeypatch)
    budgets: list = []
    real_budget = loop.harness.memory.token_budget

    def capture_budget(selected_skills=None):
        budget = real_budget(selected_skills)
        budgets.append(budget)
        return budget

    monkeypatch.setattr(loop.harness.memory, "token_budget", capture_budget)
    sink: dict = {}

    await _spine_turn(loop, sink)

    assert budgets and budgets[-1].context_length == 50_000, "the pin sizes the prompt budget too"
    assert seen[-1]["model"] == loop.provider.wire_model_id(_ROUTE_PICKED_MODEL)
    assert sink["context_max"] == 50_000, "the explicit pin wins over the picked model's 8,192"
    assert sink["context_percent"] == round(100 * 1240 / 50_000)


@pytest.mark.asyncio
async def test_a_renaming_override_keeps_the_picked_models_row_provisional(workspace, monkeypatch):
    """An override that may rename the request leaves no confirmed window.

    The stored id's daemon memo exists (8,192), but the request the turn sends
    is renamed by its own ``modelOverrides`` entry, so the memo is not that
    request's window, nothing is retained, and the turn is sized by the
    id-keyed provisional answer. The actual request still carries the renamed
    id -- the routing and send parameters are not changed by the sizing fix.
    """
    import os

    from raven.config.schema import Config
    from raven.providers.factory import make_resolving_provider

    _serve_ollama_window(monkeypatch, _ROUTE_PICKED_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROUTE_PICKED_WINDOW

    renamed = "raven-routed-renamed"
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": _ROUTE_DEFAULT_MODEL,
                    "modelOverrides": {"raven-routed": {"model": renamed}},
                }
            },
            "providers": {
                "minimax": {"apiKey": "test", "protocol": "chat"},
                "ollama_chat": {"apiBase": base, "models": [_ROUTE_PICKED_MODEL, _ROUTE_OTHER_MODEL]},
            },
        }
    )
    provider = make_resolving_provider(config, allow_unconfigured=True)
    router = _ChainRouter()
    router.answer = _ROUTE_PICKED_MODEL
    loop = AgentLoop(provider=provider, workspace=workspace, model=_ROUTE_DEFAULT_MODEL, router=router)
    _stub_turn_edges(loop)
    monkeypatch.setattr(loop, "_supports_vision", lambda model=None: False)
    seen = _capture_acompletion(monkeypatch)
    sink: dict = {}

    await _spine_turn(loop, sink)

    assert seen[-1]["model"] == renamed, "the request path still sends what the override names"
    assert sink["context_max"] == rates.DEFAULT_CONTEXT_WINDOW_TOKENS, (
        "the stored id's memo is not this request's window"
    )
    assert sink["context_max"] != _ROUTE_PICKED_WINDOW
    assert loop.default_binding.__dict__.get("_context_window") is None, "the provisional answer was not retained"


# --------------------------------------------------------------------------- #
# the reply reserve follows the turn's model, and stays with it               #
# --------------------------------------------------------------------------- #

#: A routed window roomy enough that half of it -- the most one refusal can
#: teach -- sits far above the shipped 4,096 floor, so a learned reserve is
#: readable in the budget instead of hidden under the floor.
_ROOMY_WINDOW = 100_000
_ROOMY_HALF = _ROOMY_WINDOW // 2


def _seed_history(loop: AgentLoop, turns: int, needles: int, *, key: str = "test:auto-route") -> list[str]:
    """Put ``turns`` distinctive exchanges in the session before any turn runs.

    Each marker opens one exchange, and the filler's tokens are what a budget
    can choose to keep or drop, so a send boundary shows which history was
    selected rather than only which budget was computed. Written through the
    session manager the turn itself reads, so assembly sees an ordinary
    multi-turn transcript.
    """
    session = loop.sessions.get_or_create(key)
    markers: list[str] = []
    for index in range(1, turns + 1):
        marker = f"MARK-{index:02d}"
        markers.append(marker)
        session.record({"role": "user", "content": f"{marker} " + "needle " * needles})
        session.record({"role": "assistant", "content": "noted"})
    loop.sessions.save(session)
    return markers


def _sent_text(call: dict) -> str:
    return "\n".join(str(message.get("content")) for message in call["messages"])


def _capture_budgets(loop: AgentLoop, monkeypatch) -> list:
    budgets: list = []
    real_budget = loop.harness.memory.token_budget

    def capture_budget(selected_skills=None):
        budget = real_budget(selected_skills)
        budgets.append(budget)
        return budget

    monkeypatch.setattr(loop.harness.memory, "token_budget", capture_budget)
    return budgets


def _capture_builder_headroom(monkeypatch) -> list[tuple[str, str | None, int]]:
    """What the compacting history builder held back, and the model it named."""
    from raven.context_engine.history.compacting.runtime import CompactingHistoryBuilder

    calls: list[tuple[str, str | None, int]] = []
    real = CompactingHistoryBuilder._reply_headroom

    def capture(self, binding, window):
        value = real(self, binding, window)
        calls.append((binding.model, getattr(binding, "held_window_model", None), value))
        return value

    monkeypatch.setattr(CompactingHistoryBuilder, "_reply_headroom", capture)
    return calls


@pytest.mark.asyncio
async def test_a_refusal_teaches_the_picked_models_room_and_only_that_model_spends_it(workspace, monkeypatch):
    """One ordinary overflow raises B's reserve, and the next turn on B uses it.

    The room a model learned to need is read under the wire id of the model the
    turn will send to. Before this, assembly asked the session binding's model
    while the refusal taught the routed one, so B's larger reserve never reached
    B's next first packet and A's room could be spent on B. The default model
    must keep its own floor afterwards: the table is keyed by the wire id, not
    by the session.

    The refusal itself is the production classifier's -- a provider error whose
    text names the context window -- fed through the real retry and recovery
    path. Whether that turn then recovered or ended is not what this test
    asserts; the learning is.
    """
    import os

    from raven.context_engine import headroom
    from raven.spine.turn import AnswerlessTurnError

    _serve_ollama_window(monkeypatch, _ROOMY_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROOMY_WINDOW

    # The headroom table is process state; start from nothing so the floor's
    # answer below is the shipped one and not a row an earlier test left.
    headroom.reset()
    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    _seed_history(loop, 40, 800)
    router.answer = _ROUTE_PICKED_MODEL
    seen = _capture_acompletion(monkeypatch, fail_first=1)
    budgets = _capture_budgets(loop, monkeypatch)
    builder = _capture_builder_headroom(monkeypatch)

    try:
        await _spine_turn(loop, {})
    except AnswerlessTurnError:
        pass

    wire = loop.provider.wire_model_id(_ROUTE_PICKED_MODEL)
    assert any(call["model"] == wire for call in seen), "the refused call went to the picked model"
    learned = headroom.required_headroom(wire)
    assert 4096 < learned <= _ROOMY_HALF, "the refusal raised the room this model's wire key needs"
    assert budgets[0].reserved_output == 4096, "the first turn assembled on the floor"

    sink: dict = {}
    await _spine_turn(loop, sink)

    assert budgets[-1].context_length == _ROOMY_WINDOW
    assert budgets[-1].reserved_output == learned, "the room B learned is B's on its next turn"
    assert builder[-1][0] == _ROUTE_DEFAULT_MODEL, "the session binding is still the default's model"
    assert builder[-1][1] == _ROUTE_PICKED_MODEL, "the history builder sized itself for the model it sends to"
    assert builder[-1][2] == learned
    assert sink["context_max"] == _ROOMY_WINDOW

    router.answer = None
    default_sink: dict = {}
    await _spine_turn(loop, default_sink)
    assert budgets[-1].reserved_output == 4096, "the default model does not spend the routed model's room"
    assert default_sink["context_max"] == 1_000_000
    headroom.reset()


@pytest.mark.asyncio
async def test_a_long_history_is_cut_for_the_picked_model_and_kept_for_the_default(workspace, monkeypatch):
    """The two budgets select different history, asserted where the model reads it.

    Both windows are known before the turns run, and the transcript is long
    enough that the default model's million-token window carries all of it while
    the picked model's hundred-thousand-token window cannot. The assertions are
    on the messages handed to the adapter -- which exchange is gone, which ones
    are still there, and that the current question always is -- rather than on a
    computed ``available_history``.

    The oldest exchange is deliberately *not* the one asserted to disappear: the
    default compacting strategy protects the head of the session on its first
    compaction (``context.history.compacting.headKeepMessages``), so that
    exchange survives the narrow window too. What the narrow budget gives up is
    the middle of the transcript, while both ends stay: the head by policy, the
    newest exchange and the current question by being the thing the request is
    for.
    """
    import os

    from raven.context_engine import headroom

    headroom.reset()
    _serve_ollama_window(monkeypatch, _ROOMY_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.documented_context_window(_ROUTE_DEFAULT_MODEL) == 1_000_000
    assert rates.resolve_context_window(_ROUTE_PICKED_MODEL, allow_fetch=True) == _ROOMY_WINDOW

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    markers = _seed_history(loop, 60, 1600)
    seen = _capture_acompletion(monkeypatch)
    budgets = _capture_budgets(loop, monkeypatch)
    question = "what does the tail of this conversation say"

    default_sink: dict = {}
    await _spine_turn(loop, default_sink, question)
    default_sent = _sent_text(seen[-1])
    assert budgets[-1].context_length == 1_000_000
    assert budgets[-1].reserved_output == 4096
    assert markers[0] in default_sent, "the default window carries the oldest exchange"
    assert markers[10] in default_sent, "and the middle of the transcript"
    assert markers[-1] in default_sent
    assert question in default_sent
    assert default_sink["context_max"] == 1_000_000
    assert default_sink["context_used"] == 1240

    router.answer = _ROUTE_PICKED_MODEL
    routed_sink: dict = {}
    await _spine_turn(loop, routed_sink, question)
    routed_sent = _sent_text(seen[-1])
    assert budgets[-1].context_length == _ROOMY_WINDOW
    assert budgets[-1].reserved_output == 4096
    assert markers[0] in routed_sent, "the first compaction protects the head of the session"
    assert markers[10] not in routed_sent, "what the smaller window gives up is the middle"
    assert markers[-1] in routed_sent, "the newest history exchange is still sent"
    assert question in routed_sent, "the current question is never the thing dropped"
    assert routed_sink["context_max"] == _ROOMY_WINDOW
    assert routed_sink["context_used"] == 1240
    headroom.reset()


@pytest.mark.asyncio
async def test_a_chained_non_streaming_call_states_no_window(workspace, monkeypatch):
    """A call handed a fallback chain has no confirmed denominator.

    ``chat_with_retry`` walks that chain itself, so a success here is either the
    model this loop asked for or a later hop, and nothing at this seam can tell
    them apart. The reading is not attributed: the sink keeps the wire's
    existing "unknown" value of zero. The request itself is unchanged -- the
    adapter still receives the model the loop asked for.
    """
    import os

    _serve_ollama_window(monkeypatch, _ROOMY_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    router.answer = _ROUTE_PICKED_MODEL
    router.chain = [_ROUTE_OTHER_MODEL]
    seen = _capture_acompletion(monkeypatch)
    sink: dict = {}

    await _spine_turn(loop, sink)

    assert seen[-1]["model"] == loop.provider.wire_model_id(_ROUTE_PICKED_MODEL)
    assert sink["context_max"] == 0, "a hop inside the chain cannot be attributed to the model asked"
    assert sink["context_percent"] == 0


@pytest.mark.asyncio
async def test_an_explicit_pin_still_states_its_budget_through_a_chain(workspace, monkeypatch):
    """The user's own window is a budget, not a claim about the answering model.

    It sizes the prompt whatever hop serves it, so a chain does not take it
    away -- the contrast that keeps the previous case from silencing every
    non-streaming call.
    """
    import os

    from raven.home import get_config_path

    _serve_ollama_window(monkeypatch, _ROOMY_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]

    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    payload.setdefault("agents", {}).setdefault("defaults", {})["contextWindowTokens"] = 50_000
    path.write_text(json.dumps(payload), encoding="utf-8")

    loop, router = _routed_gateway_loop(workspace, monkeypatch, base)
    router.answer = _ROUTE_PICKED_MODEL
    router.chain = [_ROUTE_OTHER_MODEL]
    seen = _capture_acompletion(monkeypatch)
    sink: dict = {}

    await _spine_turn(loop, sink)

    assert seen[-1]["model"] == loop.provider.wire_model_id(_ROUTE_PICKED_MODEL)
    assert sink["context_max"] == 50_000, "the pin is the budget the prompt was cut to"


class _HeldWindowLog(TokenStrategy):
    """Records the window in force and the reply reserve at every provider call."""

    name = "held_window_log"

    def __init__(self) -> None:
        self.loop: AgentLoop | None = None
        self.calls: list[tuple[str, str | None, int, int]] = []

    async def before_llm_call(self, messages, tools, model):
        loop = self.loop
        if loop is not None:
            budget = loop.harness.memory.token_budget()
            self.calls.append((model, loop.context_window_model, loop.context_window_tokens, budget.reserved_output))
        return messages, tools, model

    async def after_llm_call(self, response, usage) -> None:
        return None


# --------------------------------------------------------------------------- #
# a streamed fallback answers a prompt the previous model sized               #
# --------------------------------------------------------------------------- #

#: Two models whose windows differ by an order of magnitude. The wide one is the
#: turn's own model; the narrow one is the fallback the loop switches to.
_WIDE_MODEL = "vendor/wide"
_NARROW_MODEL = "vendor/narrow"
_WIDE_WINDOW = 1_000_000
_NARROW_WINDOW = 100_000
#: The reply usage every fake call reports: a positive window reading.
_STREAM_USAGE = {"prompt_tokens": 1200, "completion_tokens": 40, "total_tokens": 1240}


class _StreamFallbackProvider(LLMProvider):
    """Answers with a fixed reply, and refuses one named model with a retryable error.

    The refusal is a plain rate-limit failure, which the provider's own
    classifier reads as ``should_fallback``: exactly what makes the loop switch
    models mid-turn instead of waiting the same model out. Streaming rides the
    base class's own non-streaming fallback, which emits this ``chat`` reply as
    a single terminal delta -- so the error reaches the loop the way a streamed
    provider's refusal does, with its classification attached. A named
    ``truncates`` model answers with an empty context-window cut instead, the
    shape the loop's textless truncation recovery reads. Every call is kept
    with the messages it carried, so a test can say what the fallback model
    actually received.
    """

    def __init__(self, model: str, *, refuses: str, truncates: str | None = None) -> None:
        super().__init__(api_key="test")
        self._model = model
        self._refuses = refuses
        self._truncates = truncates
        self.calls: list[tuple[str | None, list]] = []

    def get_default_model(self) -> str:
        return self._model

    async def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append((model, messages))
        if model == self._refuses:
            return LLMResponse(
                content="429 rate limit exceeded",
                finish_reason="error",
                error_classification=ErrorClassification("rate_limit", retryable=True, should_fallback=True),
            )
        if model == self._truncates:
            return LLMResponse(
                content=None,
                finish_reason="length",
                truncated=True,
                truncation_reason="context_window",
                max_tokens=4096,
            )
        return LLMResponse(content="ok", finish_reason="stop", usage=dict(_STREAM_USAGE))


def _text_of(messages: list) -> str:
    return "\n".join(str(message.get("content")) for message in messages)


@pytest.mark.asyncio
async def test_a_streamed_fallback_does_not_report_a_window_it_never_trimmed_for(workspace, monkeypatch):
    """The model switched in mid-turn answers the prompt the first one sized.

    The turn's own model has a million-token window, so its assembly keeps the
    whole transcript; the fallback's is a tenth of that. The first streamed call
    fails with a fallback-worthy verdict, the loop switches and re-sends the
    same messages -- it does not re-assemble them, no proactive compaction can
    run (no billed reading exists yet), and no explicit window is configured.
    The fallback therefore receives the oldest exchange, which is what proves
    the prompt was never cut for it.

    The report must say so: an unknown denominator (the wire's zero, which the
    Web live entry clears the ring on) rather than the switch's newly resolved
    figure presented as the budget these messages were trimmed to.
    """
    from raven.context_engine import headroom

    headroom.reset()
    windows = {_WIDE_MODEL: _WIDE_WINDOW, _NARROW_MODEL: _NARROW_WINDOW}

    def window_for(model, provider, *, remembered=None):
        # The one seam a binding resolves through (``ensure_context_window``),
        # so the turn's own preparation and the mid-turn switch read this map.
        return windows.get(model), False, None

    monkeypatch.setattr(rates, "resolve_binding_context_window", window_for)

    provider = _StreamFallbackProvider(_WIDE_MODEL, refuses=_WIDE_MODEL)
    wide_wire = provider.wire_model_id(_WIDE_MODEL)
    narrow_wire = provider.wire_model_id(_NARROW_MODEL)
    headroom.learn_from_overflow(wide_wire, window=_WIDE_WINDOW, prompt_tokens=_WIDE_WINDOW - 10_000)
    wide_room = headroom.reply_headroom(wide_wire, window=_WIDE_WINDOW)
    assert wide_room > headroom.reply_headroom(narrow_wire, window=_NARROW_WINDOW)
    recorder = _HeldWindowLog()
    router = _ChainRouter()
    router.chain = [_NARROW_MODEL]
    loop = AgentLoop(
        provider=provider,
        workspace=workspace,
        model=_WIDE_MODEL,
        router=router,
        engine=EngineWiring(strategies=StrategyRegistry([recorder])),
    )
    recorder.loop = loop
    _stub_turn_edges(loop)
    monkeypatch.setattr(loop, "_supports_vision", lambda model=None: False)
    markers = _seed_history(loop, 60, 1600)
    sink: dict = {}

    await _spine_turn(loop, sink, "what does the tail of this conversation say", stream=True)

    models = [model for model, _ in provider.calls]
    assert models[:2] == [_WIDE_MODEL, _NARROW_MODEL], "one refusal, then the fallback"
    narrow_calls = [messages for model, messages in provider.calls if model == _NARROW_MODEL]
    assert len(narrow_calls) == 1, "the fallback answered on its first attempt"
    narrow_sent = _text_of(narrow_calls[0])
    assert markers[0] in narrow_sent, "the fallback received the prompt the wide model assembled"
    assert markers[-1] in narrow_sent
    assert "what does the tail of this conversation say" in narrow_sent
    assert sink["context_used"] == 1240, "the reading is this call's"
    assert sink["context_max"] == 0, "a window the request was never trimmed to is not a denominator"
    assert sink["context_percent"] == 0
    assert [entry[0] for entry in recorder.calls] == [_WIDE_MODEL, _NARROW_MODEL]
    assert all(entry[1] == _WIDE_MODEL for entry in recorder.calls), "the window stays the assembled model's"
    assert all(entry[2] == _WIDE_WINDOW for entry in recorder.calls)
    assert all(entry[3] == wide_room for entry in recorder.calls), "the reserve is the held window's"
    assert headroom.required_headroom(narrow_wire) == 0, "the fallback's key was not taught"
    headroom.reset()


@pytest.mark.asyncio
async def test_an_explicit_pin_still_sizes_a_streamed_fallback(workspace, monkeypatch):
    """The user's own window is the budget for both models, so it is reported.

    The pin is not a claim about which model answered: it sized the prompt
    before the switch and the fallback asks for the same number, so a streamed
    switch does not make it unknown.
    """
    from raven.home import get_config_path

    windows = {_WIDE_MODEL: _WIDE_WINDOW, _NARROW_MODEL: _NARROW_WINDOW}

    def window_for(model, provider, *, remembered=None):
        return windows.get(model), False, None

    monkeypatch.setattr(rates, "resolve_binding_context_window", window_for)
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    payload.setdefault("agents", {}).setdefault("defaults", {})["contextWindowTokens"] = 50_000
    path.write_text(json.dumps(payload), encoding="utf-8")

    provider = _StreamFallbackProvider(_WIDE_MODEL, refuses=_WIDE_MODEL)
    router = _ChainRouter()
    router.chain = [_NARROW_MODEL]
    loop = AgentLoop(provider=provider, workspace=workspace, model=_WIDE_MODEL, router=router)
    _stub_turn_edges(loop)
    monkeypatch.setattr(loop, "_supports_vision", lambda model=None: False)
    sink: dict = {}

    await _spine_turn(loop, sink, stream=True)

    models = [model for model, _ in provider.calls]
    assert models[:2] == [_WIDE_MODEL, _NARROW_MODEL]
    assert sink["context_max"] == 50_000, "the pin sizes both models, so it is attributable"
    assert sink["context_used"] == 1240


# --------------------------------------------------------------------------- #
# a streamed fallback cut at the window does not teach a model a room         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_streamed_fallback_cut_at_the_window_does_not_learn_under_either_model(workspace, monkeypatch):
    """The fallback refused the prompt the wide model assembled; no model-level room is taught."""
    from raven.context_engine import headroom

    headroom.reset()
    windows = {_WIDE_MODEL: _WIDE_WINDOW, _NARROW_MODEL: _NARROW_WINDOW}

    def window_for(model, provider, *, remembered=None):
        return windows.get(model), False, None

    monkeypatch.setattr(rates, "resolve_binding_context_window", window_for)

    provider = _StreamFallbackProvider(_WIDE_MODEL, refuses=_WIDE_MODEL, truncates=_NARROW_MODEL)
    recorder = _HeldWindowLog()
    router = _ChainRouter()
    router.chain = [_NARROW_MODEL]
    loop = AgentLoop(
        provider=provider,
        workspace=workspace,
        model=_WIDE_MODEL,
        router=router,
        engine=EngineWiring(strategies=StrategyRegistry([recorder])),
    )
    recorder.loop = loop
    _stub_turn_edges(loop)
    monkeypatch.setattr(loop, "_supports_vision", lambda model=None: False)
    markers = _seed_history(loop, 60, 1600)
    sink: dict = {}

    try:
        await _spine_turn(loop, sink, "what does the tail of this conversation say", stream=True)
    except AnswerlessTurnError:
        pass

    models = [model for model, _ in provider.calls]
    assert models[0] == _WIDE_MODEL and models[1] == _NARROW_MODEL, "one refusal, then the fallback"
    assert all(model in (_WIDE_MODEL, _NARROW_MODEL) for model in models)
    narrow_sent = _text_of([messages for model, messages in provider.calls if model == _NARROW_MODEL][0])
    assert markers[0] in narrow_sent, "the fallback carried the wide model's prompt"
    assert recorder.calls[0][0] == _WIDE_MODEL and recorder.calls[1][0] == _NARROW_MODEL
    assert all(entry[1] == _WIDE_MODEL for entry in recorder.calls), "the window stays the wide model's"
    assert all(entry[2] == _WIDE_WINDOW for entry in recorder.calls)
    assert headroom.required_headroom(provider.wire_model_id(_WIDE_MODEL)) == 0
    assert headroom.required_headroom(provider.wire_model_id(_NARROW_MODEL)) == 0
    headroom.reset()


# --------------------------------------------------------------------------- #
# a before_llm_call model moves the call; the window stays with the prompt    #
# --------------------------------------------------------------------------- #


class _SwitchModel(TokenStrategy):
    """A before_llm_call strategy that routes every call to one model."""

    name = "switch_model"

    def __init__(self, model: str) -> None:
        self._model = model

    async def before_llm_call(self, messages, tools, model):
        return messages, tools, self._model

    async def after_llm_call(self, response, usage) -> None:
        return None


@pytest.mark.asyncio
async def test_a_before_llm_call_model_does_not_learn_against_the_held_window(workspace, monkeypatch):
    """The send follows the strategy's model; the reserve and the learning stay the window's.

    The router picks the roomy model, so assembly resolves and holds its window.
    A before_llm_call strategy then sends the request to the other model, whose
    own learned room is larger. The prompt was still trimmed for the held
    window, so the reserve read here is the held model's, not the call model's,
    and the overflow the other model reports is measured against that window:
    it must not be filed under the other model's key.
    """
    import os

    from raven.context_engine import headroom
    from raven.providers.registry import find_by_name
    from raven.providers.wire import wire_model

    headroom.reset()
    _serve_ollama_window(monkeypatch, _ROOMY_WINDOW)
    base = os.environ["OLLAMA_API_BASE"]

    policy_model = _ROUTE_OTHER_MODEL
    switch = _SwitchModel(policy_model)
    recorder = _HeldWindowLog()
    loop, router = _routed_gateway_loop(
        workspace,
        monkeypatch,
        base,
        strategies=StrategyRegistry([switch, recorder]),
    )
    recorder.loop = loop
    router.answer = _ROUTE_PICKED_MODEL
    seen = _capture_acompletion(monkeypatch, fail_first=1)
    sink: dict = {}

    # The wire spelling comes from the mapping the built adapter uses, not from
    # the cold lazy wrapper (which answers the stored id before a turn builds it).
    gateway = find_by_name("ollama_chat")
    held_wire = wire_model(_ROUTE_PICKED_MODEL, gateway=gateway)
    policy_wire = wire_model(policy_model, gateway=gateway)
    headroom.learn_from_overflow(policy_wire, window=_ROOMY_WINDOW, prompt_tokens=_ROOMY_WINDOW - 10_000)
    policy_room = headroom.required_headroom(policy_wire)
    assert policy_room > 4096

    try:
        await _spine_turn(loop, sink)
    except AnswerlessTurnError:
        pass

    assert all(call["model"] == policy_wire for call in seen), "the send follows the strategy's model"
    assert headroom.required_headroom(policy_wire) == policy_room, "a mismatched sample is not filed"
    assert headroom.required_headroom(held_wire) == 0
    assert recorder.calls, "the turn reached the provider"
    assert all(entry[0] == policy_model for entry in recorder.calls)
    assert all(entry[1] == _ROUTE_PICKED_MODEL for entry in recorder.calls), "the window stays the held model's"
    applied = {entry[2] for entry in recorder.calls}
    assert len(applied) == 1 and next(iter(applied)) > 0, "the applied budget did not move"
    assert all(entry[3] == 4096 for entry in recorder.calls), "the reserve is the held window's, not the call model's"
    headroom.reset()
