"""ContextAssembler — factory wiring + SkillForgeRouter assembly.

The factory no longer dispatches on ``context.engine`` — it always
builds the single :class:`ContextAssembler` from a flat SegmentBuilder
list, and the SkillForgeRouter its scent menu and ``find_skill`` share from:

- Local (always),
- the memory backend (when one is supplied),
- Hub (when ``hub.endpoint`` is set),
- Project (always; it gates itself on the live switch and the turn's
  working directory).

With no backend the engine still constructs (recall lane yields [],
router mounts Local and Project). ``skillForge.router.enabled`` is the one
switch that removes the router itself: off, the engine carries neither a
router nor a scent menu. AgentLoop always delegates skill
selection to the engine (``_uses_default_engine`` is always True), and
``_collect_injected_skill_ids`` prefers the assembled-metadata stash.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from raven.agent.context import ContextBuilder
from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, SubagentWiring, ToolWiring, TurnPolicy
from raven.agent.subagent.builtin_agents import GENERIC_AGENT
from raven.config.raven import (
    ContextConfig,
    HubSourceConfig,
    MemoryConfig,
    SkillForgeConfig,
    SkillForgeRouterConfig,
)
from raven.config.schema import SubagentsConfig
from raven.context_engine import ContextAssembler
from raven.context_engine.factory import _build_router, build_context_engine
from raven.context_engine.history.compacting import CompactingHistoryBuilder
from raven.context_engine.segments import (
    IdentitySegmentBuilder,
    MemorySegmentBuilder,
)
from raven.contracts.assembled import TokenBudget
from raven.contracts.context import AssemblyContext
from raven.memory_engine.skill_forge import (
    BackendSkillSource,
    HubSkillSource,
    LocalSkillSource,
)
from raven.providers.binding import ModelBinding, use_binding

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeBackend:
    async def start(self):
        pass

    async def stop(self):
        pass

    async def feedback(self, signals):
        pass

    async def store(self, session_id, messages, *, metadata=None):
        pass

    async def recall(self, query, *, user_id=None, agent_id=None, top_k):
        return []


class _StubProvider:
    api_key = "test"

    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, *args, **kwargs):
        raise NotImplementedError

    async def chat_with_retry(self, *args, **kwargs):
        raise NotImplementedError


def _stub_get_defs() -> list[dict]:
    return []


def _point_live_config(tmp_path: Path, monkeypatch, payload: dict) -> Path:
    """Point ``LiveConfig``'s default path at a file this test owns."""
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: cfg)
    return cfg


def _build_engine(
    tmp_path: Path,
    *,
    backend=None,
    hub_endpoint: str | None = None,
    hub_config: HubSourceConfig | None = None,
    memory_config: MemoryConfig | None = None,
    model: str = "stub",
    skill_forge_config: SkillForgeConfig | None = None,
    router_enabled: bool = True,
    rrf_k: int | None = None,
) -> ContextAssembler:
    builder = ContextBuilder(workspace=tmp_path)
    engine = build_context_engine(
        workspace=tmp_path,
        config=ContextConfig(),
        builder=builder,
        provider=_StubProvider(),
        model=model,
        context_window_tokens=8192,
        get_tool_definitions=_stub_get_defs,
        backend=backend,
        memory_config=memory_config or MemoryConfig(),
        skill_forge_router_config=SkillForgeRouterConfig(
            hub=hub_config or HubSourceConfig(endpoint=hub_endpoint),
            enabled=router_enabled,
            **({} if rrf_k is None else {"rrf_k": rrf_k}),
        ),
        skill_forge_config=skill_forge_config or SkillForgeConfig(),
    )
    assert isinstance(engine, ContextAssembler)
    return engine


def _router_sources(engine: ContextAssembler):
    return [type(s) for s in engine.skills_router._sources], engine.skills_router._sources


def _memory_builder(engine: ContextAssembler) -> MemorySegmentBuilder:
    return next(b for b in engine._builders if isinstance(b, MemorySegmentBuilder))


def _history_builder(engine: ContextAssembler) -> CompactingHistoryBuilder:
    return next(b for b in engine._builders if isinstance(b, CompactingHistoryBuilder))


# ---------------------------------------------------------------------------
# Factory — always builds the assembler
# ---------------------------------------------------------------------------


class TestFactory:
    def test_returns_assembler_with_backend(self, tmp_path: Path) -> None:
        assert isinstance(_build_engine(tmp_path, backend=_FakeBackend()), ContextAssembler)

    def test_returns_assembler_without_backend(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path, backend=None)
        assert isinstance(engine, ContextAssembler)
        assert _memory_builder(engine)._backend is None


# ---------------------------------------------------------------------------
# SF6: set_context_window cascades down to the history strategy's trimmer -- a
# /model switch must not leave it budgeting against the pre-switch window.
# ---------------------------------------------------------------------------


class TestSetContextWindow:
    def test_engine_cascades_into_the_history_trimmer(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path)
        history = _history_builder(engine)
        assert history.context_window_tokens == 8192
        assert history.trimmer.context_window_tokens == 8192

        engine.set_context_window(4096)

        assert history.context_window_tokens == 4096
        assert history.trimmer.context_window_tokens == 4096

    def test_engine_cascade_does_not_raise_for_builders_without_the_hook(self, tmp_path: Path) -> None:
        """seg1-5 carry no budget and have no ``set_context_window`` -- the
        cascade must skip them rather than assume every builder has it."""
        engine = _build_engine(tmp_path)
        non_history = [b for b in engine._builders if not isinstance(b, CompactingHistoryBuilder)]
        assert non_history, "fixture should include builders other than the history strategy's"

        engine.set_context_window(4096)  # must not raise


# ---------------------------------------------------------------------------
# SkillForgeRouter assembly — which sources are present
# ---------------------------------------------------------------------------


class TestSkillForgeRouterAssembly:
    def test_local_source_always_present(self, tmp_path: Path) -> None:
        types, _ = _router_sources(_build_engine(tmp_path, backend=_FakeBackend()))
        assert LocalSkillSource in types

    def test_backend_source_present_when_backend(self, tmp_path: Path) -> None:
        types, _ = _router_sources(_build_engine(tmp_path, backend=_FakeBackend()))
        assert BackendSkillSource in types

    def test_backend_source_absent_without_backend(self, tmp_path: Path) -> None:
        types, _ = _router_sources(_build_engine(tmp_path, backend=None))
        assert BackendSkillSource not in types

    def test_hub_source_mounted_whatever_the_config_names(self, tmp_path: Path) -> None:
        """The source is part of the router from the start; the per-search
        reader decides whether it may run, and the URL falls back to the
        shared marketplace."""
        types, sources = _router_sources(_build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint=None))
        assert HubSkillSource in types
        hub = next(source for source in sources if isinstance(source, HubSkillSource))
        assert hub._client._base == "https://skillhub.evermind.ai"

    def test_hub_client_records_usage_in_the_workspace(self, tmp_path: Path) -> None:
        _, sources = _router_sources(_build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint=None))
        hub = next(source for source in sources if isinstance(source, HubSkillSource))

        assert hub._client._usage_root == tmp_path

    def test_hub_source_present_when_endpoint_set(self, tmp_path: Path) -> None:
        types, _ = _router_sources(_build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint="http://hub.test"))
        assert HubSkillSource in types

    def test_hub_source_built_while_switched_off(self, tmp_path: Path, monkeypatch) -> None:
        """The source exists while the switch is off -- so turning it back on
        needs no loop rebuild -- and the live reader is what gates the call."""
        _point_live_config(
            tmp_path,
            monkeypatch,
            {"skillForge": {"router": {"hub": {"endpoint": "http://hub.test", "enabled": False}}}},
        )

        types, sources = _router_sources(
            _build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint="http://hub.test")
        )

        assert HubSkillSource in types
        hub = next(source for source in sources if isinstance(source, HubSkillSource))
        assert hub._enabled_reader is not None
        assert hub._enabled_reader() is False

    def test_a_key_without_a_configured_endpoint_is_not_attached(self, tmp_path: Path) -> None:
        """The endpoint has a schema default; a key written without one belongs
        to another Hub and must not ride the marketplace fallback."""
        _, sources = _router_sources(
            _build_engine(tmp_path, backend=_FakeBackend(), hub_config=HubSourceConfig(api_key="legacy-secret"))
        )
        hub = next(source for source in sources if isinstance(source, HubSkillSource))
        assert hub._client._base == "https://skillhub.evermind.ai"
        assert hub._client._api_key is None

    def test_a_key_follows_an_explicitly_configured_endpoint(self, tmp_path: Path) -> None:
        _, sources = _router_sources(
            _build_engine(
                tmp_path,
                backend=_FakeBackend(),
                hub_config=HubSourceConfig(endpoint="https://hub.internal.test", api_key="k"),
            )
        )
        hub = next(source for source in sources if isinstance(source, HubSkillSource))
        assert (hub._client._base, hub._client._api_key) == ("https://hub.internal.test", "k")

    def test_a_refused_env_override_mounts_no_hub_source(self, tmp_path: Path, monkeypatch) -> None:
        """A warning-and-continue fallback would point the source at the
        marketplace the operator was overriding; the router must not carry it."""
        monkeypatch.setenv("RAVEN_SKILLHUB_URL", "http://hub.test")

        types, _ = _router_sources(
            _build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint="https://hub.internal.test")
        )

        assert HubSkillSource not in types

    def test_a_valid_env_override_wins_over_a_configured_endpoint(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("RAVEN_SKILLHUB_URL", "https://staging.hub.test")

        _, sources = _router_sources(
            _build_engine(
                tmp_path,
                backend=_FakeBackend(),
                hub_config=HubSourceConfig(endpoint="https://hub.internal.test"),
            )
        )
        hub = next(source for source in sources if isinstance(source, HubSkillSource))
        assert hub._client._base == "https://staging.hub.test"

    def test_rrf_k_forwarded_from_config(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path, backend=_FakeBackend(), rrf_k=25)
        assert engine.skills_router._rrf_k == 25

    def test_rrf_k_defaults_to_config_default(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path, backend=_FakeBackend())
        assert engine.skills_router._rrf_k == SkillForgeRouterConfig().rrf_k

    def test_track_ids_from_memory_config(self, tmp_path: Path) -> None:
        engine = _build_engine(
            tmp_path,
            backend=_FakeBackend(),
            memory_config=MemoryConfig(
                user_id="alice",
                agent_id="robo",
            ),
        )
        assert _memory_builder(engine)._user_id == "alice"
        _, sources = _router_sources(engine)
        everos = next(s for s in sources if isinstance(s, BackendSkillSource))
        assert everos._agent_id == "robo"

    def test_router_names_the_backend_source_after_memory_backend(self, tmp_path: Path) -> None:
        router = _build_router(
            builder=ContextBuilder(workspace=tmp_path),
            backend=_FakeBackend(),
            memory_config=MemoryConfig(backend="acme", agent_id="a"),
            skill_forge_router_config=SkillForgeRouterConfig(weights={"local": 1.0, "acme": 0.7}),
        )
        names = {s.name: s.weight for s in router._sources}
        assert names["acme"] == 0.7

    def test_router_mounts_the_project_source_at_its_default_weight(self, tmp_path: Path) -> None:
        """A weights dict written before this source existed still gets 0.96."""
        router = _build_router(
            builder=ContextBuilder(workspace=tmp_path),
            backend=None,
            memory_config=MemoryConfig(),
            skill_forge_router_config=SkillForgeRouterConfig(weights={"local": 1.0}),
        )
        assert {s.name: s.weight for s in router._sources}["project"] == 0.96

    def test_router_project_weight_follows_config(self, tmp_path: Path) -> None:
        router = _build_router(
            builder=ContextBuilder(workspace=tmp_path),
            backend=None,
            memory_config=MemoryConfig(),
            skill_forge_router_config=SkillForgeRouterConfig(weights={"project": 0.5}),
        )
        assert {s.name: s.weight for s in router._sources}["project"] == 0.5


class TestRouterMasterSwitch:
    """``skillForge.router.enabled``, read where the router is built.

    Off leaves the engine with no router and no scent menu, which is what the
    field's docstring has promised since it was added; on is the default every
    other test in this file already exercises.
    """

    def test_off_leaves_no_router_and_no_scent_menu(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path, backend=_FakeBackend(), router_enabled=False)

        assert engine.skills_router is None
        assert engine._scent is None

    def test_off_never_builds_the_router(self, tmp_path: Path, monkeypatch) -> None:
        """Not built and then dropped: constructing it would already have
        opened a Hub client and mounted a project source."""
        built: list[dict] = []
        monkeypatch.setattr(
            "raven.context_engine.factory._build_router",
            lambda **kwargs: built.append(kwargs) or None,
        )

        _build_engine(tmp_path, backend=_FakeBackend(), hub_endpoint="http://hub.test", router_enabled=False)

        assert built == []

    def test_on_builds_the_router_and_the_menu_over_it(self, tmp_path: Path) -> None:
        engine = _build_engine(tmp_path, backend=_FakeBackend())

        assert engine.skills_router is not None
        assert engine._scent._router is engine.skills_router


# ---------------------------------------------------------------------------
# AgentLoop helpers
# ---------------------------------------------------------------------------


def _make_loop(tmp_path: Path, *, backend=None, agents=None, skill_forge_config=None) -> AgentLoop:
    return AgentLoop(
        provider=_StubProvider(),
        workspace=tmp_path,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(
            backend=backend,
            context_config=ContextConfig(),
            memory_config=MemoryConfig(),
            skill_forge_router_config=SkillForgeRouterConfig(),
            skill_forge_config=skill_forge_config,
        ),
        subagents=SubagentWiring(agents=agents),
    )


class TestAgentLoopEngineDetection:
    def test_uses_default_engine_always_true(self, tmp_path: Path) -> None:
        assert _make_loop(tmp_path, backend=_FakeBackend())._uses_default_engine() is True

    def test_uses_default_engine_true_without_backend(self, tmp_path: Path) -> None:
        assert _make_loop(tmp_path, backend=None)._uses_default_engine() is True


class TestSelectSkillsGating:
    async def test_skill_selection_short_circuits_to_none(self, tmp_path: Path) -> None:
        agent = _make_loop(tmp_path, backend=_FakeBackend())
        assert await agent._select_skills_for_turn("hi", []) is None


# ---------------------------------------------------------------------------
# Metadata-stash path for _collect_injected_skill_ids
# ---------------------------------------------------------------------------


class TestInjectedIdsFromMetadata:
    def test_returns_qualified_ids_when_stash_populated(self, tmp_path: Path) -> None:
        agent = _make_loop(tmp_path, backend=_FakeBackend())
        agent._last_injected_skill_ids = ["local/x", "everos/y"]
        ids = agent._collect_injected_skill_ids(None)
        assert "local/x" in ids
        assert "everos/y" in ids

    def test_falls_back_to_legacy_when_stash_none(self, tmp_path: Path) -> None:
        agent = _make_loop(tmp_path, backend=None)
        agent._last_injected_skill_ids = None
        fake_meta = MagicMock(spec_set=["source", "id"])
        fake_meta.source = "local"
        fake_meta.id = "git-resolver"
        ids = agent._collect_injected_skill_ids([fake_meta])
        assert "local/git-resolver" in ids


# ---------------------------------------------------------------------------
# SF6: the window every holder reads must be the bound model's, not a copy
# taken when the holder was built.
# ---------------------------------------------------------------------------


class TestTheWindowFollowsTheTurnsBinding:
    """The window is a fact about the model, so every holder has to read the
    one the running turn is bound to. Held as a copy taken at construction, the
    trimmer and the consolidator would size a 1M session against whatever the
    session that built them happened to run on."""

    def test_every_holder_reads_the_window_of_the_bound_model(self, tmp_path: Path, monkeypatch) -> None:
        from raven.providers import rates

        windows = {"stub": 8192, "other-model": 4096}
        monkeypatch.setattr(rates, "relay_active", lambda: False)
        monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
        # The turn's window resolves through `resolve_binding_context_window`
        # and its `_window_tiers`; a stand-in on `resolve_context_window` would
        # never be reached and this test would prove nothing.
        monkeypatch.setattr(rates, "_window_tiers", lambda model, **kw: windows.get(model))

        agent = _make_loop(tmp_path, backend=None)
        history = _history_builder(agent.context_engine)

        # Construction holds the placeholder; the assembly path resolves the
        # model window and copies it to every holder built with the binding.
        assert history.context_window_tokens == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        asyncio.run(agent._prepare_turn_window())

        assert agent.context_window_tokens == 8192
        assert history.context_window_tokens == 8192
        assert history.trimmer.context_window_tokens == 8192
        assert agent.memory_consolidator.context_window_tokens == 8192

        async def check_switched_window() -> None:
            with use_binding(ModelBinding(_StubProvider(), "other-model")):
                await agent._prepare_turn_window()
                assert agent.context_window_tokens == 4096
                assert history.context_window_tokens == 4096
                assert history.trimmer.context_window_tokens == 4096
                assert agent.memory_consolidator.context_window_tokens == 4096

        asyncio.run(check_switched_window())

        # And back: leaving the turn leaves nothing behind on the holders.
        assert agent.context_window_tokens == 8192
        assert history.trimmer.context_window_tokens == 8192

    def test_a_pinned_window_answers_for_every_model(self, tmp_path: Path, monkeypatch) -> None:
        """An explicit ``context_window_tokens`` is a deliberate override -- the
        model a session switched to does not get to discard it."""
        from raven.providers import rates

        monkeypatch.setattr(
            rates,
            "_window_tiers",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be asked when pinned")),
        )

        agent = AgentLoop(
            provider=_StubProvider(),
            workspace=tmp_path,
            model="stub",
            policy=TurnPolicy(max_iterations=2),
            tools=ToolWiring(restrict_to_workspace=True),
            engine=EngineWiring(
                context_window_tokens=8192,
                context_config=ContextConfig(),
                memory_config=MemoryConfig(),
                skill_forge_router_config=SkillForgeRouterConfig(),
            ),
        )
        history = _history_builder(agent.context_engine)

        with use_binding(ModelBinding(_StubProvider(), "other-model", agent.default_binding.configured_window)):
            assert agent.context_window_tokens == 8192
            assert history.context_window_tokens == 8192
            assert history.trimmer.context_window_tokens == 8192
            assert agent.memory_consolidator.context_window_tokens == 8192


# ---------------------------------------------------------------------------
# Skills reach the model through the scent menu and the skill tools only
# ---------------------------------------------------------------------------


def test_the_engine_offers_skills_through_the_scent_menu_and_no_segment(tmp_path):
    engine = _build_engine(tmp_path, skill_forge_config=SkillForgeConfig())
    assert [b.name for b in engine._builders if "skill" in b.name] == ["active_skills"]
    assert engine._scent is not None
    assert engine._scent._router is engine.skills_router


# ---------------------------------------------------------------------------
# Ownership reaching the identity prompt, and the paths it depends on
# ---------------------------------------------------------------------------


class TestTheEngineTellsItsIdentityWhoOwnsMemory:
    """The turn's half of the flag, held where the engine decides it.

    Handing ``IdentitySegmentBuilder`` the flag directly pins how it renders,
    not who told it. This builds the engine the way the loop does and reads
    the builder it chose, so deleting the argument at the factory's call site
    reddens here -- the suite was otherwise green with the request path naming
    both memory files again.
    """

    @staticmethod
    async def _identity_text(engine) -> str:
        builder = next(b for b in engine._builders if isinstance(b, IdentitySegmentBuilder))
        return (await builder.build(_assembly_ctx())).text

    async def test_without_a_backend_the_turn_still_names_the_memory_files(self, tmp_path: Path) -> None:
        text = await self._identity_text(_build_engine(tmp_path))
        assert f"{tmp_path}/user_memory/profile/user.md" in text

    async def test_with_a_backend_the_turn_names_no_memory_file(self, tmp_path: Path) -> None:
        text = await self._identity_text(_build_engine(tmp_path, backend=_FakeBackend()))
        assert "profile/user.md" not in text
        assert "# Memory" in text


def _assembly_ctx() -> AssemblyContext:
    return AssemblyContext(
        session_key="s",
        current_message="hi",
        media=None,
        channel=None,
        chat_id=None,
        session_messages=[],
        budget=TokenBudget(100_000, 4_000, 2_000, 1_000, 93_000),
    )


class TestOwnershipReachesTheIdentityPrompt:
    """The join no stub can make: a real config row, through the real registry,
    into the assembled prompt -- and a real tool table deciding whether the
    prohibition it carries is one the model can act on."""

    OWNS = "owns decks. Do not build the deck yourself."

    @pytest.fixture(autouse=True)
    def _isolated_switches(self, tmp_path: Path, monkeypatch) -> None:
        """Point the live off-switch read at a file of our own.

        Every case here goes through the real tool table, which reads
        ``tools.disabledTools`` from whatever config file is current -- so without
        this they consult the developer's own ``~/.raven/config.json``, and a
        locally disabled ``spawn`` makes them red on one machine and green in CI.
        """
        self._switches = tmp_path / "config.json"
        self._disable()
        monkeypatch.setattr("raven.home._current_config_path", self._switches)

    def _disable(self, *names: str) -> None:
        self._switches.write_text(json.dumps({"tools": {"disabledTools": list(names)}}), encoding="utf-8")

    @staticmethod
    def _identity(agent: AgentLoop) -> IdentitySegmentBuilder:
        return next(b for b in agent.context_engine._builders if isinstance(b, IdentitySegmentBuilder))

    async def _text(self, agent: AgentLoop) -> str:
        return (await self._identity(agent).build(_assembly_ctx())).text

    def _scribe(self, kind: str = "cli") -> list:
        row = {"name": "Scribe", "kind": kind, "owns": self.OWNS}
        if kind == "cli":
            row["command"] = "echo hi"
        return SubagentsConfig(agents=[row]).agents

    async def test_a_custom_builtin_specialist_gets_its_line(self, tmp_path: Path) -> None:
        """A built-in row is on the same dispatchable table as an external one, so
        narrowing one into a specialist has to be declarable the same way."""
        assert f"`Scribe` {self.OWNS}" in await self._text(_make_loop(tmp_path, agents=self._scribe("builtin")))

    async def test_an_external_specialist_gets_its_line(self, tmp_path: Path) -> None:
        """Regression guard for the path that already worked, not a proof of the
        fix: this one is green on either side of it."""
        assert f"`Scribe` {self.OWNS}" in await self._text(_make_loop(tmp_path, agents=self._scribe()))

    async def test_ownership_on_the_generic_row_claims_nothing(self, tmp_path: Path) -> None:
        """Paired with a real specialist so the absence is selective: asserting
        only that the claim is missing would also pass on an install where the
        whole section failed to render."""
        agents = SubagentsConfig(
            agents=[
                {"name": GENERIC_AGENT, "kind": "builtin", "owns": "owns everything. Do not do anything yourself."},
                {"name": "Scribe", "kind": "cli", "command": "echo hi", "owns": self.OWNS},
            ]
        ).agents
        text = await self._text(_make_loop(tmp_path, agents=agents))
        assert f"`Scribe` {self.OWNS}" in text
        assert "owns everything" not in text

    async def test_withholding_every_dispatch_path_retires_the_prohibition(self, tmp_path: Path) -> None:
        """Read from the file per turn, so a switch flipped on the settings page
        takes the section away and putting it back brings it back -- without which
        the prompt forbids work the turn has no way to hand off."""
        agent = _make_loop(tmp_path, agents=self._scribe())
        offered = {d["function"]["name"] for d in agent.tools.get_definitions()}
        assert {"spawn", "run_subagent_dag"} <= offered

        assert "## Delegation" in await self._text(agent)

        self._disable("spawn", "run_subagent_dag")
        assert "## Delegation" not in await self._text(agent)

        self._disable()
        assert "## Delegation" in await self._text(agent)

    async def test_withholding_the_whole_tool_table_retires_it_too(self, tmp_path: Path) -> None:
        """Naming the two dispatch tools is not the only way to reach zero live
        paths. Withholding every registered tool reaches it through a successful
        but empty lookup, which the gate first shipped reporting as both paths
        live -- so the prohibition survived on a turn offering no tools at all.
        """
        agent = _make_loop(tmp_path, agents=self._scribe())
        every = sorted({d["function"]["name"] for d in agent.tools.get_definitions()})
        assert {"spawn", "run_subagent_dag"} <= set(every)
        assert "## Delegation" in await self._text(agent)

        self._disable(*every)
        # Not empty any more: raven reserves the tool-search meta-pair from the
        # off switch, so what an operator can withhold is everything else. Zero
        # live delegation paths is what retires the section, and that is reached.
        from raven.agent.tools.tool_search import META_TOOL_NAMES

        assert {d["function"]["name"] for d in agent.tools.get_definitions()} == set(META_TOOL_NAMES)
        assert "## Delegation" not in await self._text(agent)

    async def test_withholding_one_path_keeps_the_other_named(self, tmp_path: Path) -> None:
        self._disable("spawn")
        text = await self._text(_make_loop(tmp_path, agents=self._scribe()))
        assert f"`Scribe` {self.OWNS}" in text
        assert "`run_subagent_dag`" in text
        assert "`spawn`" not in text


# ---------------------------------------------------------------------------
# context.dropSegments
# ---------------------------------------------------------------------------


def _engine_with(tmp_path: Path, config: ContextConfig) -> ContextAssembler:
    return build_context_engine(
        workspace=tmp_path,
        config=config,
        builder=ContextBuilder(workspace=tmp_path),
        provider=_StubProvider(),
        model="stub",
        context_window_tokens=8192,
        get_tool_definitions=_stub_get_defs,
        memory_config=MemoryConfig(),
        skill_forge_router_config=SkillForgeRouterConfig(hub=HubSourceConfig(endpoint=None)),
        skill_forge_config=SkillForgeConfig(),
    )


def test_a_product_drops_the_host_segments_it_names(tmp_path: Path) -> None:
    full = [b.name for b in _engine_with(tmp_path, ContextConfig())._builders]
    assert full[:2] == ["identity", "bootstrap"] and "memory" in full and "compacting" in full

    slim = [b.name for b in _engine_with(tmp_path, ContextConfig(drop_segments=["identity", "memory"]))._builders]
    assert "identity" not in slim and "memory" not in slim
    assert slim == [n for n in full if n not in ("identity", "memory")], "order and the rest untouched"


def test_an_unknown_segment_name_drops_nothing(tmp_path: Path) -> None:
    full = [b.name for b in _engine_with(tmp_path, ContextConfig())._builders]
    assert [b.name for b in _engine_with(tmp_path, ContextConfig(drop_segments=["nope"]))._builders] == full


def test_dropping_the_history_slot_also_withdraws_the_refs_it_would_mint(tmp_path: Path) -> None:
    """An engine with no history builder cannot vouch for refs it never wrote.

    ``AgentLoop`` registers ``context_retrieve`` on ``mints_source_refs``, so a
    product that drops the history slot while still claiming the capability
    gets a tool that answers "found nothing" every time the model reaches for
    text it was told it could read back.
    """
    engine = _engine_with(tmp_path, ContextConfig(drop_segments=["compacting"]))

    assert engine._phase_b == []
    assert engine.mints_source_refs is False
    assert _engine_with(tmp_path, ContextConfig(drop_segments=["identity"])).mints_source_refs is True
