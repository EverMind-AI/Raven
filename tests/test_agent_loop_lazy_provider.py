"""AgentLoop <-> LazyProvider wiring (SF11).

``LazyProvider`` exists so building the real provider -- which imports
litellm, ~2-7s -- happens on a background prewarm thread instead of stalling
``AgentLoop.__init__``. Construction may hold only a configured window or the
placeholder default: a catalogue hit, cold or warm, must not be adopted there.
The first prompt-assembling turn resolves the window through
``ModelBinding.ensure_context_window``, which moves the blocking LiteLLM
import and Raven's initialisation pass to a worker thread and does it before
the prompt budget, trimming or token compaction reads the binding. A miss is
held as the provisional default for
that turn only; the next prompt turn asks again, so a later local answer can
correct the same binding. A turn that returns before assembling or compacting
(``/help``, a hook short-circuit, a subagent intake reply, a direct chat, a
verbatim delivery) never resolves or waits. A personalization question does
the same when the engine owns compaction, or when a replacement engine's
pre-assembly consolidation has no messages to read.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.contracts.llm_provider import LLMResponse
from raven.providers.base import GenerationSettings, LLMProvider
from raven.providers.binding import ModelBinding, active_binding
from raven.providers.lazy import LazyProvider, RequestRoute
from raven.spine import ChatType, Origin, Source, TurnRequest


class _StubProvider(LLMProvider):
    api_key = "test"

    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, *args, **kwargs):
        raise NotImplementedError

    async def chat_with_retry(self, *args, **kwargs):
        raise NotImplementedError


class _AnswerProvider(_StubProvider):
    def __init__(self) -> None:
        self.calls = 0

    async def chat_with_retry(self, *args, **kwargs):
        self.calls += 1
        return LLMResponse(content="done", finish_reason="stop")


class _RoutedProvider(_AnswerProvider):
    """A provider whose wire id is the one its gateway or driver sends.

    Delegates to ``providers.wire`` rather than re-spelling the rule: the test
    exercises the id a real provider reports for the same route.
    """

    def __init__(self, *, gateway: str | None = None, client_provider: str | None = None) -> None:
        super().__init__()
        self._gateway = gateway
        self._client_provider = client_provider

    def wire_model_id(self, model: str) -> str:
        from raven.providers.registry import find_gateway
        from raven.providers.wire import wire_model

        if self._gateway is not None:
            return wire_model(model, gateway=find_gateway(self._gateway))
        return wire_model(model, client_provider=self._client_provider)

    def wire_route(self, model: str) -> "tuple[str, Any | None]":
        from raven.providers.registry import find_gateway

        gateway = find_gateway(self._gateway) if self._gateway is not None else None
        return self.wire_model_id(model), gateway


class _SwitchingRouteProvider(_AnswerProvider):
    """A provider whose section is re-pointed between two read operations.

    Stands in for the live default resolver rebuilding its adapter after a
    providers edit: the first route is OpenRouter, the second one is the
    vendor direct, and the binding is asked to size a turn on each.
    """

    def __init__(self) -> None:
        super().__init__()
        self.gateway_name = "openrouter"
        self.unknown = False
        self.asked = 0

    def wire_route(self, model: str) -> "tuple[str, Any | None] | None":
        from raven.providers.registry import find_gateway
        from raven.providers.wire import wire_model

        self.asked += 1
        if self.unknown:
            return None
        gateway = find_gateway(self.gateway_name) if self.gateway_name else None
        if gateway is None:
            return model, None
        return wire_model(model, gateway=gateway), gateway


class _NonOwningEngine:
    """A replacement engine that leaves compaction to the memory consolidator."""

    owns_compaction = False


def _req(*, text: str = "hi", origin: Origin = Origin.USER, chat_id: str = "c") -> TurnRequest:
    return TurnRequest(
        origin=origin,
        source=Source(channel="cli", chat_id=chat_id, sender_id="u", chat_type=ChatType.DM),
        text=text,
    )


class _Emit:
    async def __call__(self, event) -> None:
        return None


def _drain() -> list:
    return []


def _make_lazy(factory=None, *, default_model: str = "stub") -> LazyProvider:
    if factory is None:

        def factory():
            raise AssertionError("the factory must not run during AgentLoop construction")

    return LazyProvider(
        factory,
        default_model=default_model,
        generation=GenerationSettings(),
        route=RequestRoute(gateway=None),
    )


def _make_loop(tmp_path: Path, provider, *, model: str = "stub", hooks=None, engine=None) -> AgentLoop:
    host = HostWiring(hooks=hooks) if hooks is not None else None
    return AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model=model,
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
        host=host,
        engine=engine,
    )


def _history_trimmer(agent: AgentLoop):
    for builder in agent.context_engine._builders:
        trimmer = getattr(builder, "trimmer", None)
        if trimmer is not None:
            return trimmer
    raise AssertionError("the context engine carries no history trimmer")


def _seed_history(agent: AgentLoop, session_key: str = "cli:c") -> None:
    session = agent.sessions.get_or_create(session_key)
    session.messages.append({"role": "user", "content": "earlier question"})
    agent.sessions.save(session)


async def _noop_async(**_kwargs) -> None:
    return None


def _cold_litellm(monkeypatch) -> list[None]:
    """Make every import wait visible, without importing or blocking for real."""
    from raven.providers import rates

    called: list[None] = []
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))
    return called


def _personalizer_asks(monkeypatch, question: str = "Which dates?") -> None:
    from raven.agent.personalizer import Personalizer

    monkeypatch.setattr("raven.config.live.personalization_enabled", lambda _live: True)

    async def classify(self, content, history=None):
        return {"needs_clarification": True, "domain": "travel"}

    async def generate_question(self, content, domain=""):
        return question

    monkeypatch.setattr(Personalizer, "classify", classify)
    monkeypatch.setattr(Personalizer, "generate_question", generate_question)


def test_construction_leaves_the_window_unresolved(tmp_path: Path) -> None:
    """Construction holds a placeholder, not a catalogue answer.

    A window computed here would be cached on the binding before the first
    turn; the turn's async resolution is what decides the value instead.
    """
    from raven.providers import rates

    lazy = _make_lazy()
    agent = _make_loop(tmp_path, lazy)

    assert "_context_window" not in agent._default_binding.__dict__
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_construction_does_not_adopt_a_cold_catalog_hit(tmp_path: Path, monkeypatch) -> None:
    """A stale OpenRouter row must not become the binding's window at startup."""
    from raven.providers import rates

    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m2.5": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)

    agent = _make_loop(tmp_path, _make_lazy(), model="minimax-cn-api/MiniMax-M2.5")

    assert "_context_window" not in agent._default_binding.__dict__
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_construction_does_not_adopt_a_warm_catalog_hit(tmp_path: Path, monkeypatch) -> None:
    """A warm LiteLLM must not make construction freeze a stale local row."""
    from raven.providers import rates

    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m2.5": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)

    agent = _make_loop(tmp_path, _make_lazy(), model="minimax/MiniMax-M2.5")

    assert "_context_window" not in agent._default_binding.__dict__
    assert agent._default_binding.construction_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert _history_trimmer(agent).context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert agent.memory_consolidator.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_construction_does_not_call_the_metadata_wait(tmp_path: Path, monkeypatch) -> None:
    """The blocking wait belongs to the first turn, never to construction."""
    from raven.providers import rates

    called: list[None] = []
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))

    _make_loop(tmp_path, _make_lazy())

    assert called == []


def test_configured_window_skips_the_metadata_wait(monkeypatch) -> None:
    """A configured window outranks every catalogue and needs no import wait."""
    from raven.providers import rates

    binding = ModelBinding(_StubProvider(), "minimax-cn-api/MiniMax-M2.5", configured_window=4096)
    called: list[None] = []
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))

    assert asyncio.run(binding.ensure_context_window()) == 4096
    assert binding.context_window == 4096
    assert called == []


def test_ready_without_model_data_falls_back_to_the_default(monkeypatch) -> None:
    """Once LiteLLM is ready a model it lacks still gets the documented default."""
    from raven.providers import rates

    binding = ModelBinding(_StubProvider(), "nobody/no-window")
    called: list[None] = []
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))
    # The binding resolves at the metadata tier; the catalogue stand-in keeps
    # an offline row from standing in for model data this test says is absent.
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__
    assert called == []


def test_a_ready_miss_is_per_turn_and_the_binding_corrects(monkeypatch) -> None:
    """A miss is the turn's provisional default, not the binding's final value."""
    from raven.providers import rates

    calls: list[bool] = []

    def counting_metadata(model, *, allow_fetch=True, **kwargs):
        calls.append(allow_fetch)
        return None

    catalog: dict = {}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", counting_metadata)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE", catalog, raising=False)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: catalog)

    binding = ModelBinding(_StubProvider(), "openrouter/vendor/new-model")

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__
    assert calls == [False]

    catalog["vendor/new-model"] = {"context_length": 1_000_000}
    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.context_window == 1_000_000
    assert calls == [False, False]


def test_an_import_failure_does_not_cache_a_window(monkeypatch) -> None:
    """A failed import leaves the next turn a chance to retry."""
    from raven.providers import rates

    state = {"ready": False}

    def fail() -> None:
        raise RuntimeError("litellm is unavailable")

    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", fail)
    binding = ModelBinding(_StubProvider(), "minimax-cn-api/MiniMax-M2.5")

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__

    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: 1_000_000)
    assert asyncio.run(binding.ensure_context_window()) == 1_000_000


def test_an_import_failure_reuses_the_offline_catalogue_then_corrects(monkeypatch) -> None:
    """The offline row answers this read; a ready retry keeps the real value."""
    from raven.providers import rates

    state = {"ready": False, "fail": True}
    catalogue = {"vendor/model": {"context_length": 65_536}}

    def ensure() -> None:
        if state["fail"]:
            raise RuntimeError("litellm is unavailable")
        state["ready"] = True

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", ensure)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: catalogue)
    monkeypatch.setattr(
        rates,
        "_try_litellm_context_window",
        lambda *args, **kwargs: 1_000_000 if state["ready"] else None,
    )

    binding = ModelBinding(_StubProvider(), "openrouter/vendor/model")

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    assert "_context_window" not in binding.__dict__

    state["fail"] = False

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.__dict__.get("_context_window") == 1_000_000
    assert binding.context_window == 1_000_000


def test_an_unfinished_initialisation_reuses_the_offline_catalogue(monkeypatch) -> None:
    """A wait that returns without readiness still keeps the offline row."""
    from raven.providers import rates

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: None)
    monkeypatch.setattr(
        rates,
        "_cache_only_openrouter_models",
        lambda: {"vendor/model": {"context_length": 65_536}},
    )
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)

    binding = ModelBinding(_StubProvider(), "openrouter/vendor/model")

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    assert "_context_window" not in binding.__dict__


def test_an_import_failure_without_a_catalogue_hit_uses_the_default(monkeypatch) -> None:
    """Neither the import nor the offline catalogue answers: the default does."""
    from raven.providers import rates

    def fail() -> None:
        raise RuntimeError("litellm is unavailable")

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", fail)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    binding = ModelBinding(_StubProvider(), "openrouter/vendor/missing")

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__


def test_a_documented_window_does_not_wait_for_an_import_failure(monkeypatch) -> None:
    """A documented direct route answers before the import, and is not lost to it."""
    from raven.providers import rates

    called: list[None] = []

    def fail() -> None:
        called.append(None)
        raise ImportError("litellm is unavailable")

    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", fail)
    binding = ModelBinding(_StubProvider(), "minimax/MiniMax-M3.1-Flash")

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert called == []
    assert binding.__dict__.get("_context_window") == 1_000_000
    assert binding.context_window == 1_000_000


def test_the_metadata_wait_leaves_the_event_loop_running(monkeypatch) -> None:
    """The blocking import is waited for on a worker thread, not the loop.

    A deterministic gate rather than a sleep: the stand-in import returns only
    after a loop-run task has ticked. If the wait ran inline the loop could not
    tick, the gate would time out, and the elapsed time would give it away.
    """
    from raven.providers import rates

    state = {"ready": False}
    release = threading.Event()
    ticks: list[None] = []

    def wait_for_loop() -> None:
        release.wait(4)
        state["ready"] = True

    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", wait_for_loop)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: 1_000_000)

    binding = ModelBinding(_StubProvider(), "vendor/new-model")

    async def scenario() -> tuple[int, float]:
        async def tick() -> None:
            ticks.append(None)
            release.set()

        task = asyncio.create_task(tick())
        started = time.monotonic()
        window = await binding.ensure_context_window()
        elapsed = time.monotonic() - started
        await task
        return window, elapsed

    window, elapsed = asyncio.run(scenario())

    assert window == 1_000_000
    assert ticks, "the event loop never ran while the import was being waited for"
    assert elapsed < 2.0, f"the window wait blocked the event loop for {elapsed:.1f}s"


def test_a_module_import_still_waits_for_the_initialisation_pass(monkeypatch) -> None:
    """A litellm entry in sys.modules is not Raven's finished pass.

    The pass holds the initialisation lock after the module body returns, so
    ensure_context_window must still move the wait to a worker thread. If it
    trusts the module body, resolve_context_window reaches import_litellm on
    the event loop and can block on that lock.
    """
    from raven.providers import litellm_setup, rates

    imported = SimpleNamespace(__spec__=SimpleNamespace(_initializing=False))
    release = threading.Event()
    ticks: list[None] = []

    def wait_for_loop() -> None:
        release.wait(4)
        litellm_setup._READY = imported

    monkeypatch.setitem(sys.modules, "litellm", imported)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(litellm_setup, "_READY", None)
    monkeypatch.setattr(rates, "ensure_litellm_ready", wait_for_loop)
    monkeypatch.setattr(
        rates,
        "_try_litellm_context_window",
        lambda *args, **kwargs: 1_000_000 if litellm_setup._READY is not None else None,
    )

    binding = ModelBinding(_StubProvider(), "vendor/new-model")

    async def scenario() -> tuple[int, float]:
        async def tick() -> None:
            ticks.append(None)
            release.set()

        task = asyncio.create_task(tick())
        started = time.monotonic()
        window = await binding.ensure_context_window()
        elapsed = time.monotonic() - started
        await task
        return window, elapsed

    window, elapsed = asyncio.run(scenario())

    assert window == 1_000_000
    assert ticks, "the event loop never ran while the initialisation pass was waited for"
    assert elapsed < 2.0, f"the window wait blocked the event loop for {elapsed:.1f}s"


def test_a_module_import_does_not_resolve_the_sync_window(monkeypatch) -> None:
    """A sync read on the event loop must not import while the pass holds the lock.

    ``ModelBinding.context_window`` is read by the trimmer and consolidator; a
    module in sys.modules is not enough to make that read safe.
    """
    from raven.providers import litellm_setup, rates

    imported = SimpleNamespace(__spec__=SimpleNamespace(_initializing=False))
    monkeypatch.setitem(sys.modules, "litellm", imported)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(litellm_setup, "_READY", None)

    def metadata(*args, **kwargs):
        raise AssertionError("the sync window read imported litellm before the pass finished")

    # The metadata tier is what would import; the sync property must not reach
    # it (or anything that imports) while the pass holds the lock.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)
    binding = ModelBinding(_StubProvider(), "vendor/new-model")

    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__


def test_documented_direct_window_wins_over_a_cached_gateway_row(monkeypatch) -> None:
    """The direct route keeps the vendor figure; the gateway row is not read first."""
    from raven.providers import rates

    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)

    binding = ModelBinding(_StubProvider(), "minimax-cn-api/MiniMax-M3.1-Flash")
    gateway = ModelBinding(_StubProvider(), "openrouter/minimax/minimax-m3.1-flash")

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.context_window == 1_000_000
    assert asyncio.run(gateway.ensure_context_window()) == 1_048_576


def test_an_explicit_gateway_resolves_the_window_under_the_id_it_sends(monkeypatch) -> None:
    """An explicit OpenRouter provider outranks the model's own direct prefix.

    The stored ``minimax/...`` name must not answer with MiniMax's documented
    window when the request is sent as ``openrouter/minimax/...``; the gateway
    files its own row, and that is the one a trimming budget may trust.
    """
    from raven.providers import rates

    seen: list[str] = []

    def litellm_lookup(model, **kwargs):
        seen.append(model)
        return None

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", litellm_lookup)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(_RoutedProvider(gateway="openrouter"), "minimax/MiniMax-M3.1-Flash")

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert seen == ["openrouter/minimax/MiniMax-M3.1-Flash"]
    assert binding.context_window == 1_048_576


def test_a_borrowed_driver_keeps_the_vendors_documented_window(monkeypatch) -> None:
    """The wire id is a bare id here, so the stored metadata spelling answers.

    ``minimax-global`` reaches MiniMax through its own driver; the documented
    table is keyed by the vendor's metadata id, which the stored id maps to.
    """
    from raven.providers import rates

    called: list[None] = []

    def litellm_lookup(*args, **kwargs):
        called.append(None)
        return 128_000

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", litellm_lookup)

    binding = ModelBinding(_RoutedProvider(client_provider="minimax-global"), "minimax-global/MiniMax-M3")

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert called == []
    assert binding.context_window == 1_000_000


def test_a_pre_turn_read_does_not_freeze_the_route_dependent_window(monkeypatch) -> None:
    """The sync fallback is a static guess, not the resolved value.

    A read before the turn answers the stored id's documented figure but must
    not write it to the binding: the turn then resolves under the wire id and
    keeps that answer.
    """
    from raven.providers import rates

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(_RoutedProvider(gateway="openrouter"), "minimax/MiniMax-M3.1-Flash")

    assert binding.context_window == 1_000_000
    assert "_context_window" not in binding.__dict__

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert binding.__dict__.get("_context_window") == 1_048_576


def test_a_cold_default_binding_sizes_the_first_turn_by_the_gateway_route(tmp_path: Path, monkeypatch) -> None:
    """An explicit OpenRouter section outranks the model's direct-looking prefix.

    The binding is cold: the lazy provider has not been built when the first
    turn's budget and trimmer read the window. They must use OpenRouter's own
    row, not the vendor figure the stored ``minimax/...`` name would answer.
    """
    from raven.config.schema import Config
    from raven.providers import rates
    from raven.providers.factory import request_route

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": "minimax/MiniMax-M3.1-Flash", "provider": "openrouter"}},
            "providers": {"openrouter": {"apiKey": "sk-or-test", "models": ["minimax/MiniMax-M3.1-Flash"]}},
        }
    )
    route = request_route(config, "minimax/MiniMax-M3.1-Flash")
    assert route is not None and route.gateway is not None
    assert route.gateway.name == "openrouter"

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    answer = _RoutedProvider(gateway="openrouter")
    seen: list[tuple[str, int]] = []

    def factory():
        seen.append(("built", 0))
        return answer

    lazy = LazyProvider(
        factory,
        default_model="minimax/MiniMax-M3.1-Flash",
        generation=GenerationSettings(),
        route=route,
    )
    agent = _make_loop(tmp_path, lazy, model="minimax/MiniMax-M3.1-Flash")
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    assert "_context_window" not in agent.default_binding.__dict__
    _seed_history(agent)

    trimmer = _history_trimmer(agent)
    real_budget = agent.harness.memory.token_budget
    real_trim = type(trimmer).trim

    def token_budget(selected_skills=None):
        budget = real_budget(selected_skills)
        seen.append(("budget", budget.context_length))
        return budget

    def trim(self, *args, **kwargs):
        if self is trimmer:
            seen.append(("trim", self.context_window_tokens))
        return real_trim(self, *args, **kwargs)

    monkeypatch.setattr(agent.harness.memory, "token_budget", token_budget)
    monkeypatch.setattr(type(trimmer), "trim", trim)

    result = asyncio.run(agent.run_turn(_req(), _Emit(), _drain, stream=False))

    assert result is not None
    assert answer.calls == 1
    windows = {value for kind, value in seen if kind in ("budget", "trim")}
    assert windows == {1_048_576}, seen
    assert ("built", 0) in seen, "the turn's model call builds the provider"
    first_consumer = min(i for i, entry in enumerate(seen) if entry[0] in ("budget", "trim"))
    assert first_consumer < seen.index(("built", 0)), "the window must be sized before the build"
    assert agent.default_binding.__dict__.get("_context_window") == 1_048_576
    assert agent.default_binding.__dict__.get("_context_window") != 1_000_000
    assert agent.default_binding.context_window == 1_048_576
    assert rates.documented_context_window("minimax/MiniMax-M3.1-Flash") == 1_000_000


def test_a_cold_direct_section_keeps_the_documented_window(monkeypatch) -> None:
    """A direct section is a route it can state before the build.

    The documented figure answers without the initialisation wait, and it is
    the answer the binding keeps.
    """
    from raven.providers import rates

    called: list[None] = []

    def factory():
        raise AssertionError("resolving the window must not build the provider")

    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))

    lazy = LazyProvider(
        factory,
        default_model="minimax/MiniMax-M3.1-Flash",
        generation=GenerationSettings(),
        route=RequestRoute(gateway=None),
    )
    binding = ModelBinding(lazy, "minimax/MiniMax-M3.1-Flash")

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert called == []
    assert binding.__dict__.get("_context_window") == 1_000_000
    assert binding.context_window == 1_000_000


def test_a_configured_window_outranks_a_cold_gateway_route(monkeypatch) -> None:
    """An explicit number answers immediately, whatever the route is."""
    from raven.providers import rates
    from raven.providers.registry import find_gateway

    def factory():
        raise AssertionError("a configured window must not build the provider")

    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(
        rates, "ensure_litellm_ready", lambda: (_ for _ in ()).throw(AssertionError("waited for LiteLLM"))
    )

    lazy = LazyProvider(
        factory,
        default_model="minimax/MiniMax-M3.1-Flash",
        generation=GenerationSettings(),
        route=RequestRoute(gateway=find_gateway("openrouter")),
    )
    binding = ModelBinding(lazy, "minimax/MiniMax-M3.1-Flash", configured_window=8_192)

    assert asyncio.run(binding.ensure_context_window()) == 8_192
    assert binding.context_window == 8_192


def test_a_cold_route_that_is_not_known_is_not_retained(monkeypatch) -> None:
    """Only a build can name this route, so the first answer is provisional.

    The offline row still sizes the operation; it is not written to the
    binding. Once the provider exists and names its wire, the same answer is
    authoritative and is kept.
    """
    from raven.providers import rates

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_cache_only_openrouter_models",
        lambda: {"vendor/model": {"context_length": 65_536}},
    )

    inner = _AnswerProvider()
    lazy = LazyProvider(lambda: inner, default_model="vendor/model", generation=GenerationSettings())
    binding = ModelBinding(lazy, "vendor/model")

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    assert "_context_window" not in binding.__dict__

    lazy._built()

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    assert binding.__dict__.get("_context_window") == 65_536


def test_a_cold_and_a_built_native_responses_route_name_the_same_window(monkeypatch) -> None:
    """The factory's native Responses client must not change the window's key.

    An explicit OpenRouter section serving a direct-looking model id builds an
    ``OpenAIResponsesProvider``, whose body carries the stripped id. The cold
    declaration and that built client have to ask the same metadata row: a
    client read as direct would size the request from MiniMax's 1,000,000 while
    the request never reaches MiniMax.
    """
    from raven.config.schema import Config
    from raven.providers import rates
    from raven.providers.factory import make_provider, request_route
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider

    model = "minimax/MiniMax-M3.1-Flash"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "openrouter"}},
            "providers": {"openrouter": {"apiKey": "sk-or-test", "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None and cold.gateway.name == "openrouter"

    built = make_provider(config, model)
    assert isinstance(built, OpenAIResponsesProvider)
    assert built.wire_model_id(model) == model, "the native body keeps its own id"
    hot = built.wire_route(model)
    assert hot is not None and hot[1] is not None and hot[1].name == "openrouter"

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    cold_key = binding.__dict__.get("_context_window_route")
    assert cold_key is not None

    lazy._built()
    hot_window, hot_retain, hot_key = rates.resolve_binding_context_window(model, built)
    assert (hot_window, hot_retain) == (1_048_576, True)
    assert hot_key == cold_key, "the built native client names a different window row"


def test_a_cold_and_a_built_chat_route_name_the_same_window(monkeypatch) -> None:
    """The LiteLLM chat client keeps the cold route's row and its retained value."""
    from raven.config.schema import Config
    from raven.providers import rates
    from raven.providers.factory import make_provider, request_route
    from raven.providers.litellm_provider import LiteLLMProvider
    from raven.providers.wire import wire_model

    model = "z-ai/glm-4.5-air"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "openrouter"}},
            "providers": {"openrouter": {"apiKey": "sk-or-test", "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None

    built = make_provider(config, model)
    assert isinstance(built, LiteLLMProvider)
    assert built.wire_route(model) == (wire_model(model, gateway=cold.gateway), cold.gateway)

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"z-ai/glm-4.5-air": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    cold_key = binding.__dict__.get("_context_window_route")

    lazy._built()
    hot_window, hot_retain, hot_key = rates.resolve_binding_context_window(model, built)
    assert (hot_window, hot_retain) == (65_536, True)
    assert hot_key == cold_key


def test_a_cold_and_a_built_native_messages_route_name_the_same_window(monkeypatch) -> None:
    """The native Messages client declares the gateway it sends through too."""
    from raven.config.schema import Config
    from raven.providers import rates
    from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
    from raven.providers.factory import make_provider, request_route

    model = "claude-sonnet-5"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "openrouter"}},
            "providers": {"openrouter": {"apiKey": "sk-or-test", "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None

    built = make_provider(config, model)
    assert isinstance(built, AnthropicMessagesProvider)
    hot = built.wire_route(model)
    assert hot is not None and hot[1] is not None and hot[1].name == "openrouter"

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"claude-sonnet-5": {"context_length": 200_000}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)

    assert asyncio.run(binding.ensure_context_window()) == 200_000
    cold_key = binding.__dict__.get("_context_window_route")

    lazy._built()
    hot_window, hot_retain, hot_key = rates.resolve_binding_context_window(model, built)
    assert (hot_window, hot_retain) == (200_000, True)
    assert hot_key == cold_key


def test_a_rotor_whose_endpoints_share_a_route_keeps_the_window(monkeypatch) -> None:
    """Every endpoint names the same gateway: the section has one answer."""
    from raven.providers import rates
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.endpoints import ResolvedEndpoint

    model = "minimax/MiniMax-M3.1-Flash"
    endpoints = [
        ResolvedEndpoint(label="first", api_key="sk-or-first", api_base=None, extra_headers=None),
        ResolvedEndpoint(label="second", api_key="sk-or-second", api_base=None, extra_headers=None),
    ]
    rotor = EndpointRotorProvider(
        endpoints,
        lambda endpoint: _RoutedProvider(gateway="openrouter"),
        default_model=model,
    )
    route = rotor.wire_route(model)
    assert route is not None and route[1] is not None and route[1].name == "openrouter"

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(rotor, model)

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert binding.__dict__.get("_context_window") == 1_048_576
    assert binding.__dict__.get("_context_window_route") == (
        "openrouter/minimax/MiniMax-M3.1-Flash",
        "openrouter",
    )


def test_a_rotor_with_disagreeing_routes_does_not_keep_a_first_endpoints_window(monkeypatch) -> None:
    """Rotation can pick another gateway, so one retained row would be wrong.

    The two endpoints split between OpenRouter and a direct address. Naming the
    first one's window as the section's would size every later turn after a
    rotation with a row the request does not travel to.
    """
    from raven.providers import rates
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.endpoints import ResolvedEndpoint

    model = "minimax/MiniMax-M3.1-Flash"
    endpoints = [
        ResolvedEndpoint(label="gateway", api_key="sk-or-test", api_base=None, extra_headers=None),
        ResolvedEndpoint(label="direct", api_key="direct-key", api_base=None, extra_headers=None),
    ]
    rotor = EndpointRotorProvider(
        endpoints,
        lambda endpoint: _RoutedProvider(gateway="openrouter" if endpoint.label == "gateway" else None),
        default_model=model,
    )
    assert rotor.wire_route(model) is None

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(rotor, model)

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert "_context_window" not in binding.__dict__
    assert "_context_window_route" not in binding.__dict__


def test_a_hot_route_change_is_not_sized_by_the_previous_row(monkeypatch) -> None:
    """A retained window belongs to the route it was resolved under.

    One route keeps its answer: the second read asks the provider for the route
    but does not repeat the catalogue lookup. Re-pointing the section to a
    direct route must resolve again and replace the value, not keep the
    gateway's 1,048,576 for a request that no longer goes there.
    """
    from raven.providers import rates

    model = "minimax/MiniMax-M3.1-Flash"
    provider = _SwitchingRouteProvider()
    lookups: list[str] = []

    def litellm_lookup(name, **kwargs):
        lookups.append(name)
        return None

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", litellm_lookup)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(provider, model)

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert binding.__dict__.get("_context_window_route") == (
        "openrouter/minimax/MiniMax-M3.1-Flash",
        "openrouter",
    )
    assert lookups == ["openrouter/minimax/MiniMax-M3.1-Flash"]

    assert asyncio.run(binding.ensure_context_window()) == 1_048_576
    assert lookups == ["openrouter/minimax/MiniMax-M3.1-Flash"], "the same route re-asked the catalogue"
    assert provider.asked == 2, "the route is still asked on every read"

    provider.gateway_name = ""
    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.__dict__.get("_context_window") == 1_000_000
    assert binding.__dict__.get("_context_window_route") == ("minimax/MiniMax-M3.1-Flash", "")


def test_a_cold_and_a_built_direct_native_route_keep_one_metadata_id(monkeypatch) -> None:
    """A direct native client posts a stripped id; its window keeps the vendor.

    DeepSeek's ordinary route builds an ``OpenAIResponsesProvider`` and sends
    ``deepseek-v4-pro`` in the body. The catalogue files the routing id, so the
    window lookup must keep that identity in both states: using the body id
    would lose the cold answer the moment the provider is built.
    """
    from raven.config.schema import Config
    from raven.providers import rates
    from raven.providers.factory import make_provider, request_route
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider

    model = "deepseek/deepseek-v4-pro"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {"deepseek": {"apiKey": "sk-deepseek-test", "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is None, "a direct section, stated cold"

    built = make_provider(config, model)
    assert isinstance(built, OpenAIResponsesProvider)
    assert built.wire_model_id(model) == "deepseek-v4-pro", "the request body keeps the stripped id"
    hot = built.wire_route(model)
    assert hot is not None and hot[1] is None

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"deepseek/deepseek-v4-pro": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)

    assert asyncio.run(binding.ensure_context_window()) == 65_536
    cold_key = binding.__dict__.get("_context_window_route")
    assert cold_key == ("deepseek/deepseek-v4-pro", ""), "the cold answer names the catalog row it used"

    lazy._built()
    hot_window, hot_retain, hot_key = rates.resolve_binding_context_window(model, built)
    assert (hot_window, hot_retain) == (65_536, True)
    assert hot_key == cold_key, "the built client must ask the row the cold declaration asked"


def test_a_cold_key_list_matches_the_rotor_it_builds(monkeypatch) -> None:
    """The cold route is judged per endpoint, not by the first listed key."""
    from raven.config.schema import Config
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.factory import make_provider, request_route

    # The build exports section keys into the environment; pin the names so the
    # test does not hand the rest of the run a synthetic credential.
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    model = "gemini/gemini-2.5-pro"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {"gemini": {"apiKeyList": ["AIza-one", "AIza-two"]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is None

    built = make_provider(config, model)
    assert isinstance(built, EndpointRotorProvider)
    route = built.wire_route(model)
    assert route is not None and route[1] is None


def test_a_mixed_key_list_has_no_route_before_the_build(monkeypatch) -> None:
    """One OpenRouter key and one direct key make the section route two ways.

    Reading the first key would report a direct route and let its window be
    retained, while the rotor may send the next request through OpenRouter.
    """
    from raven.config.schema import Config
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.factory import make_provider, request_route

    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    model = "gemini/gemini-2.5-pro"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {"gemini": {"apiKeyList": ["AIza-direct", "sk-or-gateway"]}},
        }
    )
    assert request_route(config, model) is None, "the endpoints disagree"

    built = make_provider(config, model)
    assert isinstance(built, EndpointRotorProvider)
    assert built.wire_route(model) is None, "built, the rotor agrees with the cold answer"


def test_a_cold_endpoints_list_matches_the_native_rotor_it_builds() -> None:
    """A per-endpoint key list is judged by the same rule as its rotor.

    DeepSeek's native Responses client takes the per-endpoint keys without
    exporting any of them, so this exercises the factory's endpoint list end
    to end: agreeing keys state one direct route, and a mixed list states none.
    """
    from raven.config.schema import Config
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.factory import make_provider, request_route

    model = "deepseek/deepseek-v4-pro"
    homogeneous = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {
                "deepseek": {
                    "endpoints": [
                        {"label": "one", "apiKey": "sk-deepseek-one"},
                        {"label": "two", "apiKey": "sk-deepseek-two"},
                    ]
                }
            },
        }
    )
    cold = request_route(homogeneous, model)
    assert cold is not None and cold.gateway is None
    built = make_provider(homogeneous, model)
    assert isinstance(built, EndpointRotorProvider)
    hot = built.wire_route(model)
    assert hot is not None and hot[1] is None

    mixed = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {
                "deepseek": {
                    "endpoints": [
                        {"label": "direct", "apiKey": "sk-deepseek-one"},
                        {"label": "gateway", "apiKey": "sk-or-gateway"},
                    ]
                }
            },
        }
    )
    assert request_route(mixed, model) is None
    mixed_built = make_provider(mixed, model)
    assert isinstance(mixed_built, EndpointRotorProvider)
    assert mixed_built.wire_route(model) is None


def test_a_route_that_becomes_unknown_drops_the_retained_window(tmp_path: Path, monkeypatch) -> None:
    """Sync reads and the out-of-turn fallbacks must not keep an unusable row.

    The route is retained first, then the provider can no longer name one. The
    turn preparation copies ``binding.context_window`` down to the engine and
    the consolidator, so those must see the fallback, not the old row.
    """
    from raven.providers import rates

    # A bare id keeps the two lookups apart: the gateway row is filed under
    # ``model`` and is found by the openrouter/ id, while an unknown route has
    # no vendor half at all and so no catalogue row to fall back to.
    model = "model"
    provider = _SwitchingRouteProvider()

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"model": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    agent = _make_loop(tmp_path, provider, model=model)
    seen: list[int] = []
    real_set_window = agent.context_engine.set_context_window

    def set_window(tokens: int) -> None:
        seen.append(tokens)
        real_set_window(tokens)

    monkeypatch.setattr(agent.context_engine, "set_context_window", set_window)

    assert asyncio.run(agent._ensure_binding_window(agent.default_binding)) == 65_536
    assert agent.default_binding.__dict__.get("_context_window_route") == ("openrouter/model", "openrouter")
    assert seen == [65_536]
    assert agent.memory_consolidator.context_window_tokens == 65_536

    provider.unknown = True

    assert asyncio.run(agent._ensure_binding_window(agent.default_binding)) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in agent.default_binding.__dict__
    assert "_context_window_route" not in agent.default_binding.__dict__
    assert agent.default_binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert seen == [65_536, rates.DEFAULT_CONTEXT_WINDOW_TOKENS]
    assert agent.memory_consolidator.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_a_route_query_failure_drops_the_retained_window(tmp_path: Path, monkeypatch) -> None:
    """A worker that raises cannot confirm the route it retained the row under.

    The retained number must not outlive that failure in the synchronous read
    or in the fallbacks a turn preparation copies down from it.
    """
    from raven.providers import rates

    model = "model"
    provider = _SwitchingRouteProvider()

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"model": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    agent = _make_loop(tmp_path, provider, model=model)
    seen: list[int] = []
    real_set_window = agent.context_engine.set_context_window

    def set_window(tokens: int) -> None:
        seen.append(tokens)
        real_set_window(tokens)

    monkeypatch.setattr(agent.context_engine, "set_context_window", set_window)

    assert asyncio.run(agent._ensure_binding_window(agent.default_binding)) == 65_536
    assert agent.default_binding.__dict__.get("_context_window") == 65_536

    def raise_route(_model: str):
        raise RuntimeError("the route query failed")

    monkeypatch.setattr(provider, "wire_route", raise_route)

    assert asyncio.run(agent._ensure_binding_window(agent.default_binding)) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in agent.default_binding.__dict__
    assert "_context_window_route" not in agent.default_binding.__dict__
    assert agent.default_binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert seen == [65_536, rates.DEFAULT_CONTEXT_WINDOW_TOKENS]
    assert agent.memory_consolidator.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_a_ready_litellm_beats_a_stale_catalogue_row(monkeypatch) -> None:
    """A first-turn wait is for LiteLLM's direct answer, not the local cache."""
    from raven.providers import rates

    state = {"ready": False}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: state.__setitem__("ready", True))
    monkeypatch.setattr(
        rates,
        "_try_litellm_context_window",
        lambda *args, **kwargs: 128_000 if state["ready"] else None,
    )
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"vendor/model": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)

    binding = ModelBinding(_StubProvider(), "vendor/model")

    assert asyncio.run(binding.ensure_context_window()) == 128_000
    assert binding.context_window == 128_000


def test_default_binding_adopts_the_resolved_window_after_construction(tmp_path: Path, monkeypatch) -> None:
    """The first turn updates the default binding and the objects built with it."""
    from raven.providers import rates

    state = {"ready": False}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: state.__setitem__("ready", True))

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return 1_000_000 if state["ready"] else None

    # The binding resolves at the metadata tier; a stand-in on
    # ``resolve_context_window`` would never be reached.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()), model="minimax-cn-api/MiniMax-M2.5")
    assert "_context_window" not in agent._default_binding.__dict__
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS

    seen: list[int] = []
    real_set_window = agent.context_engine.set_context_window

    def set_window(tokens: int) -> None:
        seen.append(tokens)
        real_set_window(tokens)

    monkeypatch.setattr(agent.context_engine, "set_context_window", set_window)

    assert asyncio.run(agent._ensure_binding_window(agent.default_binding)) == 1_000_000
    assert seen == [1_000_000]
    assert agent.memory_consolidator.context_window_tokens == 1_000_000
    assert agent.context_window_tokens == 1_000_000


def test_the_first_real_turn_resolves_before_calling_the_model(tmp_path: Path, monkeypatch) -> None:
    """The turn entry, not a direct helper call, is what adopts the window."""
    from raven.providers import rates

    state = {"ready": False}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: state.__setitem__("ready", True))

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return 1_000_000 if state["ready"] else None

    # A stand-in one level up would not be called: the binding resolves at the
    # metadata tier.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)

    answer = _AnswerProvider()
    lazy = _make_lazy(factory=lambda: answer, default_model="minimax-cn-api/MiniMax-M2.5")
    agent = _make_loop(tmp_path, lazy, model="minimax-cn-api/MiniMax-M2.5")

    async def noop(**kwargs) -> None:
        return None

    agent._start_executor = noop
    agent._connect_mcp = noop

    result = asyncio.run(agent.run_turn(_req(), _Emit(), _drain, stream=False))

    assert result is not None
    assert answer.calls == 1
    assert agent.default_binding.context_window == 1_000_000
    assert agent.context_window_tokens == 1_000_000


def test_first_turn_trimming_uses_the_resolved_window_not_the_old_catalog(tmp_path: Path, monkeypatch) -> None:
    """The first real turn's trimmer must size itself with the resolved window.

    The stale gateway row is on hand first; assembly resolves the real window,
    and the trimmer this turn actually reaches must see that value.
    """
    from raven.providers import rates

    state = {"ready": False}
    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m2.5": {"context_length": 65_536}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: state.__setitem__("ready", True))
    seen_allows: list[bool] = []

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        seen_allows.append(allow_fetch)
        return 1_000_000 if state["ready"] else None

    # The binding resolves at the metadata tier, so the stand-in and the
    # assertion about fetches belong there.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)

    answer = _AnswerProvider()
    lazy = _make_lazy(factory=lambda: answer, default_model="minimax-cn-api/MiniMax-M2.5")
    agent = _make_loop(tmp_path, lazy, model="minimax-cn-api/MiniMax-M2.5")

    async def noop(**kwargs) -> None:
        return None

    agent._start_executor = noop
    agent._connect_mcp = noop
    _seed_history(agent)

    trimmer = _history_trimmer(agent)
    windows: list[int] = []
    budget_windows: list[int] = []
    real_trim = type(trimmer).trim
    real_budget = agent.harness.memory.token_budget

    def token_budget(selected_skills=None):
        budget_windows.append(agent.context_window_tokens)
        return real_budget(selected_skills)

    def trim(self, *args, **kwargs):
        if self is trimmer:
            windows.append(self.context_window_tokens)
        return real_trim(self, *args, **kwargs)

    monkeypatch.setattr(agent.harness.memory, "token_budget", token_budget)
    monkeypatch.setattr(type(trimmer), "trim", trim)

    result = asyncio.run(agent.run_turn(_req(), _Emit(), _drain, stream=False))

    assert result is not None
    assert answer.calls == 1
    assert budget_windows and set(budget_windows) == {1_000_000}
    assert windows, "the first turn never reached the history trimmer"
    assert set(windows) == {1_000_000}
    assert seen_allows and seen_allows[0] is False


def test_a_provisional_miss_is_reasked_at_the_next_prompt_turn(tmp_path: Path, monkeypatch) -> None:
    """The turn that missed keeps the default; the next prompt turn re-asks."""
    from raven.providers import rates

    state = {"window": None}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return state["window"]

    # The binding resolves at the metadata tier; the catalogue stand-in keeps
    # the miss deterministic instead of letting a real row answer it.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)

    answer = _AnswerProvider()
    lazy = _make_lazy(factory=lambda: answer, default_model="vendor/model")
    agent = _make_loop(tmp_path, lazy, model="vendor/model")
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    _seed_history(agent)

    trimmer = _history_trimmer(agent)
    windows: list[int] = []
    real_trim = type(trimmer).trim

    def trim(self, *args, **kwargs):
        if self is trimmer:
            windows.append(self.context_window_tokens)
        return real_trim(self, *args, **kwargs)

    monkeypatch.setattr(type(trimmer), "trim", trim)

    first = asyncio.run(agent.run_turn(_req(), _Emit(), _drain, stream=False))
    assert first is not None
    assert windows == [rates.DEFAULT_CONTEXT_WINDOW_TOKENS]
    assert "_context_window" not in agent.default_binding.__dict__

    state["window"] = 1_000_000
    second = asyncio.run(agent.run_turn(_req(), _Emit(), _drain, stream=False))
    assert second is not None
    assert windows == [rates.DEFAULT_CONTEXT_WINDOW_TOKENS, 1_000_000]
    assert agent.default_binding.context_window == 1_000_000


def test_overlapping_turns_keep_the_windows_they_prepared(tmp_path: Path, monkeypatch) -> None:
    from raven.providers import rates

    state = {"window": None}
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return state["window"]

    # The binding resolves at the metadata tier; the catalogue stand-in keeps
    # a real offline row from answering the miss.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)
    agent = _make_loop(tmp_path, _AnswerProvider(), model="vendor/model")
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    monkeypatch.setattr(agent, "session_reasoning_effort", lambda *args, **kwargs: None)
    _seed_history(agent, "cli:first")
    _seed_history(agent, "cli:second")
    trimmer = _history_trimmer(agent)
    real_assemble = agent.harness.memory.assemble
    observed = {}

    async def scenario() -> None:
        first_budget = asyncio.Event()
        resume_first = asyncio.Event()

        async def assemble(key, messages, budget, *, turn):
            assert active_binding() is agent.default_binding
            if key == "cli:first":
                first_budget.set()
                await resume_first.wait()
            observed[key] = (
                budget.context_length,
                await agent._prepare_turn_window(),
                trimmer.context_window_tokens,
                agent.memory_consolidator.context_window_tokens,
            )
            return await real_assemble(key, messages, budget, turn=turn)

        monkeypatch.setattr(agent.harness.memory, "assemble", assemble)
        first = asyncio.create_task(agent.run_turn(_req(chat_id="first"), _Emit(), _drain, stream=False))
        try:
            await asyncio.wait_for(first_budget.wait(), timeout=5)
            state["window"] = 1_000_000
            assert await agent.run_turn(_req(chat_id="second"), _Emit(), _drain, stream=False) is not None
            resume_first.set()
            assert await first is not None
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)

    asyncio.run(scenario())
    assert observed == {
        "cli:first": (rates.DEFAULT_CONTEXT_WINDOW_TOKENS,) * 4,
        "cli:second": (1_000_000,) * 4,
    }
    assert agent.default_binding.context_window == 1_000_000


def test_a_verbatim_delivery_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """A turn that only persists text never sizes a prompt, so it must not wait."""
    from raven.providers import rates

    called: list[None] = []
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))
    req = TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c", sender_id="u", chat_type=ChatType.DM),
        text="",
        deliver_text="notice",
    )
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(req, emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "notice" for event in events)


def test_a_direct_subagent_turn_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """A direct chat runs on the instance's own provider, not the turn binding."""
    from raven.providers import rates

    called: list[None] = []
    monkeypatch.setattr(rates, "_litellm_ready", lambda: False)
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: called.append(None))

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))

    async def fake_chat(**kwargs):
        return "direct reply", {}

    monkeypatch.setattr(agent.subagents, "chat", fake_chat)
    req = TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c", sender_id="u", chat_type=ChatType.DM),
        text="hi",
        direct_target=("Raven-Code", "handle-1"),
    )
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(req, emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "direct reply" for event in events)


def test_a_help_turn_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """A known slash command answers before assembly and never sizes a prompt."""
    called = _cold_litellm(monkeypatch)

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="/help"), emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any("Raven commands" in (getattr(event, "content", None) or "") for event in events)


def test_a_before_user_inbound_short_circuit_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """The production adapter's short-circuit returns before any prompt work."""
    from raven.agent.hook import CompositeHook, DecisionConsumerAdapter

    called = _cold_litellm(monkeypatch)

    class _Handled:
        content = "picked"
        media: list = []

    async def consumer(_req):
        return _Handled()

    agent = _make_loop(
        tmp_path,
        _make_lazy(factory=lambda: _StubProvider()),
        hooks=CompositeHook([DecisionConsumerAdapter(consumer)]),
    )
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="pick one"), emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "picked" for event in events)


def test_a_subagent_intake_reply_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """An intake decision can end a dispatched turn before it assembles."""
    from raven.agent.subagent.charter import Charter

    called = _cold_litellm(monkeypatch)

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    agent._session_charters["cli:c"] = Charter(
        functions=(("intake", "def intake(text, step):\n    return {'reply': 'intake-reply'}"),)
    )
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="report", origin=Origin.SUBAGENT), emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "intake-reply" for event in events)


def test_a_personalization_question_does_not_wait_for_litellm(tmp_path: Path, monkeypatch) -> None:
    """With the shipped engine, asking for clarification reads no window."""
    called = _cold_litellm(monkeypatch)
    monkeypatch.setattr("raven.config.live.personalization_enabled", lambda _live: True)

    from raven.agent.personalizer import Personalizer

    async def classify(self, content, history=None):
        return {"needs_clarification": True, "domain": "travel"}

    async def generate_question(self, content, domain=""):
        return "Which dates?"

    monkeypatch.setattr(Personalizer, "classify", classify)
    monkeypatch.setattr(Personalizer, "generate_question", generate_question)

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="book a trip"), emit, _drain, stream=False))

    assert result is not None
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "Which dates?" for event in events)


def test_a_non_owning_engine_does_not_wait_on_an_empty_session(tmp_path: Path, monkeypatch) -> None:
    """The pre-assembly consolidation returns before reading an empty session.

    A replacement engine's only consumer on this turn is that consolidation,
    and it has no messages to measure. Waiting for LiteLLM here would not buy a
    window, and the personalization question returns before assembly.
    """
    called = _cold_litellm(monkeypatch)
    _personalizer_asks(monkeypatch)

    agent = _make_loop(
        tmp_path,
        _make_lazy(factory=lambda: _StubProvider()),
        engine=EngineWiring(context_engine=_NonOwningEngine()),
    )
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    consolidator_sizes: list[int] = []
    real_consolidate = agent.memory_consolidator.maybe_consolidate_by_tokens

    async def consolidate(session, *, force=False):
        consolidator_sizes.append(len(session.messages))
        return await real_consolidate(session, force=force)

    monkeypatch.setattr(agent.memory_consolidator, "maybe_consolidate_by_tokens", consolidate)
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="book a trip"), emit, _drain, stream=False))

    assert result is not None
    assert consolidator_sizes == [0]
    assert called == []
    assert "_context_window" not in agent._default_binding.__dict__
    assert any(getattr(event, "content", None) == "Which dates?" for event in events)


def test_a_non_owning_engine_prepares_when_consolidation_reads_the_window(tmp_path: Path, monkeypatch) -> None:
    """A non-empty session is the consumer that still needs the window.

    The consolidation measures that history, so the first turn must resolve
    the binding before entering it; the personalization question that follows
    does not get to skip a consumer that really reads the window.
    """
    from raven.providers import rates

    state = {"ready": False}
    called: list[None] = []

    def ensure() -> None:
        called.append(None)
        state["ready"] = True

    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", ensure)

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return 1_000_000 if state["ready"] else None

    # The binding resolves at the metadata tier, so the stand-in belongs here.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)
    _personalizer_asks(monkeypatch)

    agent = _make_loop(
        tmp_path,
        _make_lazy(factory=lambda: _StubProvider()),
        engine=EngineWiring(context_engine=_NonOwningEngine()),
    )
    agent._start_executor = _noop_async
    agent._connect_mcp = _noop_async
    _seed_history(agent)
    windows: list[int] = []
    real_consolidate = agent.memory_consolidator.maybe_consolidate_by_tokens

    async def consolidate(session, *, force=False):
        windows.append(agent.memory_consolidator.context_window_tokens)
        return await real_consolidate(session, force=force)

    monkeypatch.setattr(agent.memory_consolidator, "maybe_consolidate_by_tokens", consolidate)
    events: list = []

    async def emit(event) -> None:
        events.append(event)

    result = asyncio.run(agent.run_turn(_req(text="book a trip"), emit, _drain, stream=False))

    assert result is not None
    assert called
    assert windows and windows[0] == 1_000_000
    assert agent._default_binding.context_window == 1_000_000
    assert any(getattr(event, "content", None) == "Which dates?" for event in events)


def test_a_switched_session_resolves_its_own_binding(tmp_path: Path, monkeypatch) -> None:
    """A model switch gets a fresh binding and resolves that model's window."""
    from raven.providers import rates

    state = {"ready": False}
    monkeypatch.setattr(rates, "_litellm_ready", lambda: state["ready"])
    monkeypatch.setattr(rates, "ensure_litellm_ready", lambda: state.__setitem__("ready", True))

    def metadata(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        return 1_000_000 if model.endswith("MiniMax-M3.1-Flash") else 200_000

    # The switched binding sizes through the metadata tier; the documented
    # MiniMax row answers before it and agrees, so either tier keeps the test's
    # distinction between the two models.
    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata)

    agent = _make_loop(tmp_path, _make_lazy(factory=lambda: _StubProvider()))
    switched = ModelBinding(_StubProvider(), "minimax/MiniMax-M3.1-Flash")
    agent.set_session_binding("session-1", switched)
    state["ready"] = True

    selected = agent.binding_for_session("session-1")
    assert selected is switched
    assert asyncio.run(agent._ensure_binding_window(selected)) == 1_000_000
    assert selected.context_window == 1_000_000
    assert agent.default_binding.context_window == 200_000


def test_construction_does_not_build_the_lazy_provider(tmp_path: Path) -> None:
    """The factory raises if called -- construction must never invoke it."""
    lazy = _make_lazy()
    _make_loop(tmp_path, lazy)  # must not raise


def test_construction_with_a_plain_provider_skips_the_wiring(tmp_path: Path) -> None:
    """A provider with no lazy build still constructs without a window."""
    _make_loop(tmp_path, _StubProvider())  # must not raise


def test_a_window_missed_while_cold_is_not_remembered(tmp_path: Path, monkeypatch) -> None:
    """End to end for the lazy path: a read before the catalogue is loadable
    answers with the default, and -- crucially -- does not cache it, so the
    first preparation can get the real number for the binding."""
    from raven.providers import rates

    lazy = _make_lazy(factory=lambda: _StubProvider())
    agent = _make_loop(tmp_path, lazy)

    state = {"window": None}
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *a, **k: state["window"])
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})
    assert agent.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS

    lazy._built()  # simulates prewarm's background build completing
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    state["window"] = 4096
    assert asyncio.run(agent._prepare_turn_window()) == 4096
    assert agent.context_window_tokens == 4096


def test_agentloop_construction_with_a_lazy_provider_never_imports_litellm() -> None:
    """The regression this fixes: resolving the construction-time window used
    to import litellm inline (see module docstring). Run in a subprocess for
    a guaranteed-clean ``sys.modules`` -- other test files in this session
    force-import litellm at collection time (see test_provider_rates.py),
    so an in-process check would pass or fail depending on test order.
    """
    script = """
import sys
import tempfile
from pathlib import Path

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import ToolWiring, TurnPolicy
from raven.providers import model_catalog_cache
from raven.providers.base import GenerationSettings, LLMProvider
from raven.providers.lazy import LazyProvider


class _StubProvider(LLMProvider):
    def get_default_model(self):
        return "openrouter/deepseek/deepseek-v4-pro"


assert "litellm" not in sys.modules, "litellm already imported before construction -- test is not isolated"

with tempfile.TemporaryDirectory() as td:
    model_catalog_cache._CACHE_PATH = Path(td) / "model-catalog.json"
    lazy = LazyProvider(
        factory=lambda: _StubProvider(),
        default_model="openrouter/deepseek/deepseek-v4-pro",
        generation=GenerationSettings(),
    )
    AgentLoop(
        provider=lazy,
        workspace=Path(td),
        model="openrouter/deepseek/deepseek-v4-pro",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
    )

ok = "litellm" not in sys.modules
print("LITELLM_NOT_IMPORTED" if ok else "LITELLM_IMPORTED", flush=True)

# The claim under test is the mid-process sys.modules state above; interpreter
# teardown is not part of it, and AgentLoop's construction drags in native
# libraries whose atexit hooks segfault the teardown on Linux (observed as
# returncode -11 in CI while the same script exits 0 on macOS). Skip teardown.
import os

os._exit(0 if ok else 2)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "LITELLM_NOT_IMPORTED" in result.stdout, result.stdout + result.stderr


def test_the_first_turn_s_token_budget_never_imports_litellm() -> None:
    """Construction was guarded; the turn right after it was not.

    ``_make_token_budget`` runs per turn from ``_assemble_context_messages``
    and reserves the model's output ceiling, which reaches the same catalogue
    lookup the construction path takes care to keep cheap -- but with the
    fetching tier left on. The deferred import lands on the first turn instead
    of on construction, which is a different place to stall, not one fewer.

    Only the first call would pay, and a litellm-backed provider has usually
    imported it already -- but azure / codex / everos backends have not.
    """
    script = """
import sys
import tempfile
from pathlib import Path

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import ToolWiring, TurnPolicy
from raven.providers import model_catalog_cache
from raven.providers.base import GenerationSettings, LLMProvider
from raven.providers.lazy import LazyProvider


class _StubProvider(LLMProvider):
    def get_default_model(self):
        return "openrouter/deepseek/deepseek-v4-pro"


assert "litellm" not in sys.modules, "litellm already imported -- test is not isolated"

with tempfile.TemporaryDirectory() as td:
    model_catalog_cache._CACHE_PATH = Path(td) / "model-catalog.json"
    lazy = LazyProvider(
        factory=lambda: _StubProvider(),
        default_model="openrouter/deepseek/deepseek-v4-pro",
        generation=GenerationSettings(),
    )
    agent = AgentLoop(
        provider=lazy,
        workspace=Path(td),
        model="openrouter/deepseek/deepseek-v4-pro",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
    )
    budget = agent._make_token_budget()
    assert budget.reserved_output > 0, "a budget still has to come out of it"

ok = "litellm" not in sys.modules
print("LITELLM_NOT_IMPORTED" if ok else "LITELLM_IMPORTED", flush=True)

import os
os._exit(0 if ok else 2)
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "LITELLM_NOT_IMPORTED" in result.stdout, result.stdout + result.stderr


def test_an_azure_section_is_a_direct_window_route_whatever_its_key_looks_like(monkeypatch) -> None:
    """Fixed clients never consult a gateway, so their window route must not either.

    ``make_provider`` branches on the spec's client before any gateway
    question. A key that happens to carry OpenRouter's prefix is still an
    Azure key, and the window read must follow the client the build takes
    rather than the generic key/base detection.
    """
    from raven.config.schema import Config
    from raven.providers.azure_openai_provider import AzureOpenAIProvider
    from raven.providers.factory import make_provider, request_route

    model = "azure_openai/gpt-5.6-luna"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "azure_openai"}},
            "providers": {
                "azure_openai": {
                    "apiKey": "sk-or-this-is-still-an-azure-key",
                    "apiBase": "https://example.openai.azure.com",
                }
            },
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    cold = request_route(config, model)
    assert cold is not None and cold.gateway is None, "the key prefix must not invent a gateway"

    built = make_provider(config, model)
    assert isinstance(built, AzureOpenAIProvider)
    route = built.wire_route(model)
    assert route is not None and route[1] is None, "the built client and the cold answer must agree"
