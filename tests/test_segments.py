"""The five SegmentBuilders, tested in isolation.

Each builder is fed a fake :class:`AssemblyContext` and asserted to
reproduce the segment its old inline block in ``ContextBuilder`` emitted.
"""

from __future__ import annotations

import types
from pathlib import Path

from raven.agent.context import ContextBuilder
from raven.agent.subagent.builtin_agents import GENERIC_AGENT
from raven.context_engine.segments import (
    ActiveSkillsSegmentBuilder,
    BootstrapSegmentBuilder,
    IdentitySegmentBuilder,
    MemorySegmentBuilder,
    render,
)
from raven.contracts.assembled import TokenBudget
from raven.contracts.context import AssemblyContext
from raven.contracts.memory import Memory
from raven.security.trust import wrap_untrusted


def _ctx(tmp_path: Path, msg: str = "hi", session=None, **over) -> AssemblyContext:
    return AssemblyContext(
        session_key="s",
        current_message=msg,
        media=None,
        channel=None,
        chat_id=None,
        session_messages=session or [],
        budget=TokenBudget(100_000, 4_000, 2_000, 1_000, 93_000),
        **over,
    )


class _Backend:
    def __init__(self, mems):
        self._mems = mems
        self.calls = []

    async def recall(self, query, *, user_id=None, agent_id=None, top_k):
        self.calls.append(
            {
                "query": query,
                "user_id": user_id,
                "agent_id": agent_id,
                "top_k": top_k,
            }
        )
        return list(self._mems)


def _tool_defs(*names: str):
    """A ``get_tool_definitions`` callable in OpenAI function-call shape."""
    return lambda: [{"type": "function", "function": {"name": n, "parameters": {}}} for n in names]


# ---------------------------------------------------------------------------


def _provider_config(model: str, provider: str, api_key: str | None = None, api_base: str | None = None):
    """A config stand-in exposing exactly what _resolved_model_id reads."""
    cfg = types.SimpleNamespace(agents=types.SimpleNamespace(defaults=types.SimpleNamespace(model=model)))
    cfg.get_provider_name = lambda m=None: provider
    cfg.get_api_key = lambda m=None: api_key
    cfg.get_api_base = lambda m=None: api_base
    return cfg


class TestIdentityBootstrap:
    def test_the_soul_template_names_no_role(self) -> None:
        """The template is the soul of the host and of any agent that ships none of its
        own, so it says how Raven talks and leaves what Raven is for to the host's role.
        A soul that was "a personal AI assistant" who reads the file and searches for it
        itself contradicted a role that hands every piece of work over."""
        from importlib.resources import files

        soul = (files("raven.templates") / "SOUL.md").read_text(encoding="utf-8")
        assert "I am Raven" in soul
        for doer in ("personal AI assistant", "I read the file", "I read before I change", "what I checked"):
            assert doer not in soul
        assert "I find out before I ask" in soul

    async def test_identity_matches_legacy(self, tmp_path: Path) -> None:
        seg = await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))
        legacy = ContextBuilder(workspace=tmp_path)._get_identity()
        assert seg.text == legacy

    async def test_identity_names_both_directories(self, tmp_path: Path) -> None:
        """The model is told where it works and where its memory lives, and the
        two are not the same directory."""
        from raven.agent.workdir import bind

        home = tmp_path / "home"
        home.mkdir()
        project = tmp_path / "project"
        project.mkdir()

        with bind(project):
            seg = await IdentitySegmentBuilder(home).build(_ctx(home))

        assert f"Working directory: {project}" in seg.text
        assert f"Agent home: {home}" in seg.text
        assert f"{home}/user_memory/profile/user.md" in seg.text
        assert str(project / "user_memory") not in seg.text

    async def test_identity_without_a_backend_still_names_both_memory_files(self, tmp_path: Path) -> None:
        """No backend, no change.

        Whether an episodic log nothing writes earns a line in the prompt is a
        separate question from where memory lives once a backend owns it, and
        deciding it here would tie the two together.
        """
        seg = await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))
        assert f"{tmp_path}/user_memory/profile/user.md" in seg.text
        assert f"{tmp_path}/user_memory/episodic/episodes.md" in seg.text

    async def test_identity_with_a_backend_names_no_profile_file(self, tmp_path: Path) -> None:
        """A wired backend owns memory, so agent home holds no file for it.

        Told otherwise, the agent treats ``user.md`` as the place a
        "remember this" goes. On a non-interactive turn that ``edit_file``
        is refused at the ask tier, and the agent reports the refusal as the
        memory system having failed -- while the backend has already stored
        the turn and recalls it in the next session.

        The same block forbids the claim in either direction. ``backend.store``
        is dispatched after the turn ends, so neither "saved" nor "not saved"
        is something this side watched happen -- and the claim is extracted
        into memory next turn as if it were an observation of the system.
        """
        seg = await IdentitySegmentBuilder(tmp_path, has_memory_backend=True).build(_ctx(tmp_path))
        assert "profile/user.md" not in seg.text
        assert "# Memory" in seg.text
        assert "never report it to the user as done or as failed" in seg.text

    async def test_identity_with_a_backend_names_the_log_read_only(self, tmp_path: Path) -> None:
        """The log is written by the host and worth a grep, so the agent is told it exists.

        Read-only, in those words: the profile path stays out, because a
        path under "your own memory" is what sent the agent to edit_file.
        """
        seg = await IdentitySegmentBuilder(tmp_path, has_memory_backend=True).build(_ctx(tmp_path))
        assert seg.text.count(f"{tmp_path}/user_memory/episodic/episodes.md") == 1
        log_line = next(line for line in seg.text.splitlines() if "episodes.md" in line)
        assert "read-only" in log_line
        assert "profile/user.md" not in seg.text
        assert "never report it to the user as done or as failed" in seg.text

    async def test_identity_with_a_backend_matches_the_estimation_prompt(self, tmp_path: Path) -> None:
        """``_get_identity`` renders what the turn renders, backend included."""
        seg = await IdentitySegmentBuilder(tmp_path, has_memory_backend=True).build(_ctx(tmp_path))
        legacy = ContextBuilder(workspace=tmp_path, has_memory_backend=True)._get_identity()
        assert seg.text == legacy

    async def test_the_board_on_the_page_takes_the_ask_again_rule_out(self, tmp_path: Path) -> None:
        import dataclasses

        on = IdentitySegmentBuilder(tmp_path, task_board=True)
        page = (await on.build(dataclasses.replace(_ctx(tmp_path), channel="tui"))).text
        terminal = (await on.build(dataclasses.replace(_ctx(tmp_path), channel="tui", surface="tui"))).text
        im = (await on.build(dataclasses.replace(_ctx(tmp_path), channel="weixin"))).text
        off = (await IdentitySegmentBuilder(tmp_path).build(dataclasses.replace(_ctx(tmp_path), channel="tui"))).text

        assert "Ask on every reply" not in page
        assert all("Ask on every reply" in text for text in (terminal, im, off))

    async def test_the_identity_renders_the_task_it_is_handed(self, tmp_path: Path) -> None:
        """The segment owns how the identity reads and nothing about deciding it.

        It used to reach into the dispatch layer's ContextVar itself; Memory
        fills the two strings now, so this hands them over the way the
        assembler does and asserts only on the rendering.
        """
        brief = "Only look at A. Leave B alone."
        plain = (await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))).text
        briefed = (
            await IdentitySegmentBuilder(tmp_path).build(
                _ctx(tmp_path, task_brief=brief, task_done_when="both tables land")
            )
        ).text

        assert "## This task" not in plain, "a turn with no brief reads as it always did"
        assert plain in briefed.replace("\n\n## This task", ""), "the brief is appended, never substituted"
        assert brief in briefed and "both tables land" in briefed

    async def test_memory_is_what_fills_the_turn_from_the_charter(self, tmp_path: Path) -> None:
        """The other half of the split: the role that decides what a turn shows
        its model is the one that reads the dispatch's charter."""
        from raven.agent.harness.memory import DefaultMemory
        from raven.agent.subagent.charter import Charter, charter_scope
        from raven.contracts.context import TurnContext

        brief = "Only look at A. Leave B alone."
        plain = TurnContext(current_message="hi")
        assert DefaultMemory._briefed(plain) is plain, "no charter bound, nothing to add"

        with charter_scope(Charter(prompt=brief, stop_when="both tables land")):
            briefed = DefaultMemory._briefed(plain)

        assert briefed.task_brief == brief
        assert briefed.task_done_when == "both tables land"
        assert plain.task_brief == "", "the turn it was handed is not mutated"

    async def test_identity_falls_back_to_agent_home_when_unbound(self, tmp_path: Path) -> None:
        """No binding means the pre-split single-directory behaviour."""
        seg = await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))
        assert f"Working directory: {tmp_path}" in seg.text

    async def test_bootstrap_none_when_no_files(self, tmp_path: Path) -> None:
        seg = await BootstrapSegmentBuilder(tmp_path).build(_ctx(tmp_path))
        assert seg is None

    async def test_bootstrap_renders_existing(self, tmp_path: Path) -> None:
        (tmp_path / "TOOLS.md").write_text("tool docs", encoding="utf-8")
        seg = await BootstrapSegmentBuilder(tmp_path).build(_ctx(tmp_path))
        assert seg is not None
        assert "## TOOLS.md" in seg.text
        assert "tool docs" in seg.text

    def test_identity_contains_model_id(self, tmp_path: Path) -> None:
        prompt = render.identity_text(tmp_path, model="openrouter/some-model")
        assert "openrouter/some-model" in prompt

    def test_identity_installs_packages_into_a_virtual_environment(self, tmp_path: Path, monkeypatch) -> None:
        """Both platform policies carry the same install rule, inside the policy."""
        import platform

        sentence = "Do not install it into the global environment."

        def policy(system: str) -> str:
            monkeypatch.setattr(platform, "system", lambda: system)
            text = render.identity_text(tmp_path, model="openrouter/some-model")
            assert text.count(sentence) == 1
            return text.split("## Platform Policy", 1)[1].split("## ", 1)[0]

        for system in ("Darwin", "Windows"):
            body = policy(system)
            assert sentence in body, system
            assert "this project's virtual environment" in body
            assert "a temporary one" in body
        assert "GNU tools" in policy("Windows")
        assert "standard shell tools" in policy("Linux")

    def test_identity_default_model_resolved_lazily(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(render, "_resolved_model_id", lambda: "openrouter/acme/lazy-model")
        assert "openrouter/acme/lazy-model" in render.identity_text(tmp_path)

    def test_legacy_identity_contains_model_id(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(render, "_resolved_model_id", lambda: "openrouter/acme/lazy-model")
        legacy = ContextBuilder(workspace=tmp_path)._get_identity()
        assert "openrouter/acme/lazy-model" in legacy

    def test_resolved_model_id_codex_matches_wire_form(self, monkeypatch) -> None:
        """openai_codex bypasses LiteLLM and its client strips the provider
        prefix before sending; the identity line must report that wire form,
        not the stored one."""
        cfg = _provider_config("openai-codex/gpt-5.1-codex", "openai_codex")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)
        assert render._resolved_model_id() == "gpt-5.1-codex"

    def test_resolved_model_id_azure_matches_wire_form(self, monkeypatch) -> None:
        """azure_openai sends the id as a URL deployment name with the prefix
        stripped; the identity line must match."""
        cfg = _provider_config("azure_openai/gpt-4o", "azure_openai")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)
        assert render._resolved_model_id() == "gpt-4o"

    def test_resolved_model_id_gateway_prefix_applied(self, monkeypatch) -> None:
        cfg = _provider_config("acme/some-model", "openrouter", api_key="sk-or-v1-abc")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)
        assert render._resolved_model_id() == "openrouter/acme/some-model"


class TestIdentityNamesTheBoundModel:
    """The identity line names the model the running turn goes out under.

    The loop opens ``use_binding`` around every turn with the session's own
    binding -- its ``/model`` pick, else the default -- so the renderer reads
    the id there instead of from ``agents.defaults.model``. Before, the line
    named the configured default on every turn of a switched conversation, and
    the model, asked what it was, quoted the line back: from the page the
    switch looked like it had never happened (#470).
    """

    def test_a_switched_conversation_is_told_the_model_it_is_bound_to(self, tmp_path: Path, monkeypatch) -> None:
        from raven.providers.binding import ModelBinding, use_binding

        cfg = _provider_config("acme/config-default", "openrouter", api_key="sk-or-v1-abc")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)

        with use_binding(ModelBinding(provider=object(), model="acme/session-pick")):  # type: ignore[arg-type]
            line = render._resolved_model_id()

        assert line == "openrouter/acme/session-pick"
        assert "config-default" not in line, "the configured default must not leak into a switched turn"

    def test_the_bound_id_goes_through_the_same_storage_to_wire_conversion(self, tmp_path: Path, monkeypatch) -> None:
        """A session's pick is stored in the storage spelling, like the default.
        Fed through the binding it must still come out in the wire spelling the
        request carries -- here the codex client's, which strips the prefix --
        or the line names an id no request ever sends."""
        from raven.providers.binding import ModelBinding, use_binding

        cfg = _provider_config("openai-codex/gpt-5.1", "openai_codex")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)

        with use_binding(ModelBinding(provider=object(), model="openai-codex/gpt-5.1-codex")):  # type: ignore[arg-type]
            assert render._resolved_model_id() == "gpt-5.1-codex"

    def test_outside_a_turn_the_configured_default_still_answers(self, monkeypatch) -> None:
        from raven.providers.binding import active_binding

        assert active_binding() is None
        cfg = _provider_config("acme/config-default", "openrouter", api_key="sk-or-v1-abc")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)

        assert render._resolved_model_id() == "openrouter/acme/config-default"

    async def test_the_segment_names_the_bound_model(self, tmp_path: Path, monkeypatch) -> None:
        from raven.providers.binding import ModelBinding, use_binding

        cfg = _provider_config("acme/config-default", "openrouter", api_key="sk-or-v1-abc")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)

        with use_binding(ModelBinding(provider=object(), model="acme/session-pick")):  # type: ignore[arg-type]
            seg = await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))

        assert "You are running on model: openrouter/acme/session-pick." in seg.text
        assert "config-default" not in seg.text

    async def test_the_estimation_prompt_and_the_turn_prompt_agree_on_a_switched_model(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """``ContextBuilder._get_identity`` sizes the system prompt for the token
        budget and promises never to drift from the per-turn renderer. Both
        read the binding, so a switched conversation is sized against the
        line it is actually sent -- a field handed down the assembly path
        would have reached one of the two and not the other."""
        from raven.providers.binding import ModelBinding, use_binding

        cfg = _provider_config("acme/config-default", "openrouter", api_key="sk-or-v1-abc")
        monkeypatch.setattr("raven.config.loader.load_config", lambda: cfg)

        with use_binding(ModelBinding(provider=object(), model="acme/session-pick")):  # type: ignore[arg-type]
            seg = await IdentitySegmentBuilder(tmp_path).build(_ctx(tmp_path))
            estimate = ContextBuilder(workspace=tmp_path)._get_identity()

        assert seg.text == estimate
        assert "openrouter/acme/session-pick" in estimate


class TestMemory:
    async def test_recall_merged_under_memory_heading(self, tmp_path: Path) -> None:
        backend = _Backend([Memory(text="likes espresso")])
        b = MemorySegmentBuilder(
            ContextBuilder(workspace=tmp_path).memory,
            backend=backend,
            user_id="alice",
            memory_top_k=7,
        )
        seg = await b.build(_ctx(tmp_path, "coffee"))
        assert "# Memory" in seg.text
        assert "- likes espresso" in seg.text
        assert "# Recalled memory" not in seg.text
        assert seg.meta["memory_hits"] == 1
        assert backend.calls == [
            {"query": "coffee", "user_id": "alice", "agent_id": None, "top_k": 7},
        ]

    async def test_no_backend_empty_text(self, tmp_path: Path) -> None:
        b = MemorySegmentBuilder(ContextBuilder(workspace=tmp_path).memory, backend=None)
        seg = await b.build(_ctx(tmp_path))
        # Empty workspace + no recall → no memory block.
        assert seg.text == ""
        assert seg.meta["memory_hits"] == 0


def _unnonced(text: str) -> str:
    """The fence nonce is random per render, so compare with it blanked."""
    import re

    return re.sub(r"#[0-9a-f]{8}", "#NONCE", text)


_USER_MD = (
    "# Long-term Memory\n\n## Habits\n\n- Goes to gym Wed\n\n## Preferences\n\n- Uses uv\n\n## Notes\n\n- Terse\n"
)


class TestMemoryDeclaresItems:
    def _builder(self, tmp_path: Path, hits, user_md: str = _USER_MD) -> MemorySegmentBuilder:
        store = ContextBuilder(workspace=tmp_path).memory
        store.write_long_term(user_md)
        return MemorySegmentBuilder(store, backend=_Backend(hits))

    async def test_memory_declares_sections_then_hits_as_items(self, tmp_path: Path) -> None:
        b = self._builder(tmp_path, [Memory(text="likes espresso"), Memory(text="  "), Memory(text="a\nb")])
        seg = await b.build(_ctx(tmp_path, "gym habits"))
        assert seg.items == (
            "## Habits\n\n- Goes to gym Wed",
            "## Notes\n\n- Terse",
            "- likes espresso",
            "- a\n  b",
        )

    async def test_memory_render_of_all_items_is_its_text(self, tmp_path: Path) -> None:
        seg = await self._builder(tmp_path, [Memory(text="likes espresso")]).build(_ctx(tmp_path, "gym habits"))
        assert seg.render is not None
        assert _unnonced(seg.render(seg.items)) == _unnonced(seg.text)
        assert _unnonced(seg.text) == (
            "# Memory\n\n## Long-term Memory\n\n## Habits\n\n- Goes to gym Wed\n\n## Notes\n\n- Terse\n\n"
            + _unnonced(wrap_untrusted("- likes espresso", source="recalled memory"))
        )

    async def test_memory_render_of_a_subset_keeps_order_and_drops_empty_parts(self, tmp_path: Path) -> None:
        seg = await self._builder(tmp_path, [Memory(text="one"), Memory(text="two")]).build(
            _ctx(tmp_path, "gym habits")
        )
        assert seg.render is not None
        only_hits = seg.render(("- one", "- two"))
        assert "## Long-term Memory" not in only_hits
        assert _unnonced(only_hits) == "# Memory\n\n" + _unnonced(
            wrap_untrusted("- one\n- two", source="recalled memory")
        )
        mixed = seg.render((seg.items[1], seg.items[3]))
        assert mixed.index("## Notes") < mixed.index("- two")
        assert "## Habits" not in mixed
        assert "- one" not in mixed

    async def test_memory_render_of_nothing_is_empty(self, tmp_path: Path) -> None:
        seg = await self._builder(tmp_path, [Memory(text="one")]).build(_ctx(tmp_path, "gym habits"))
        assert seg.render is not None
        assert seg.render(()) == ""

    async def test_no_memory_declares_no_items(self, tmp_path: Path) -> None:
        seg = await MemorySegmentBuilder(ContextBuilder(workspace=tmp_path).memory).build(_ctx(tmp_path))
        assert seg.text == ""
        assert seg.items == ()


class TestMemorySections:
    def _store(self, tmp_path: Path, text: str):
        store = ContextBuilder(workspace=tmp_path).memory
        store.write_long_term(text)
        return store

    def test_memory_sections_picked_with_a_query(self, tmp_path: Path) -> None:
        sections = self._store(tmp_path, _USER_MD).memory_sections("gym habits")
        assert sections == ["## Habits\n\n- Goes to gym Wed", "## Notes\n\n- Terse"]

    def test_memory_sections_all_when_nothing_scores(self, tmp_path: Path) -> None:
        sections = self._store(tmp_path, "## A\n\n- one\n\n## B\n\n- two\n").memory_sections("zzzz qqqq")
        assert sections == ["## A\n\n- one", "## B\n\n- two"]

    def test_memory_sections_all_without_a_query(self, tmp_path: Path) -> None:
        assert len(self._store(tmp_path, _USER_MD).memory_sections(None)) == 3

    def test_memory_sections_whole_text_without_h2(self, tmp_path: Path) -> None:
        assert self._store(tmp_path, "# T\n\nsome prose\n").memory_sections("prose") == ["# T\n\nsome prose"]

    def test_memory_sections_empty_for_empty_file(self, tmp_path: Path) -> None:
        assert self._store(tmp_path, "").memory_sections("anything") == []

    def test_memory_sections_fallback_keeps_the_preamble_first(self, tmp_path: Path) -> None:
        got = self._store(tmp_path, "# T\n\nintro line\n\n## A\n\n- one\n").memory_sections(None)
        assert got == ["# T\n\nintro line", "## A\n\n- one"]

    def test_memory_sections_fallback_keeps_duplicate_headings_in_order(self, tmp_path: Path) -> None:
        text = "## A\n\nfirst\n\n## A\n\nsecond\n\n## B\n\nthird\n"
        assert self._store(tmp_path, text).memory_sections(None) == ["## A\n\nfirst", "## A\n\nsecond", "## B\n\nthird"]

    def test_memory_sections_fallback_drops_a_title_only_preamble(self, tmp_path: Path) -> None:
        got = self._store(tmp_path, "# Profile\n\n## A\n\na").memory_sections(None)
        assert got == ["## A\n\na"]

    def test_memory_sections_fallback_keeps_a_preamble_with_text_under_the_title(self, tmp_path: Path) -> None:
        got = self._store(tmp_path, "# Profile\nI like tea.\n\n## A\n\na").memory_sections(None)
        assert got == ["# Profile\nI like tea.", "## A\n\na"]


class TestRecallHasATurnBudget:
    """Memory is an enhancement, not a precondition for answering.

    The recall was awaited with no bound at all, in front of the model call --
    a backend that hung left the turn with nothing to show and no way out but
    the user cancelling it.
    """

    async def test_a_hanging_backend_degrades_to_no_hits(self, monkeypatch, tmp_path) -> None:
        import asyncio

        from raven.context_engine.segments import memory as memory_segment

        monkeypatch.setattr(memory_segment, "_RECALL_BUDGET_S", 0.05)

        class _Hanging:
            async def recall(self, query, *, user_id=None, agent_id=None, top_k):
                await asyncio.sleep(30)

        builder = memory_segment.MemorySegmentBuilder(
            ContextBuilder(workspace=tmp_path).memory,
            backend=_Hanging(),
        )
        assert await builder._recall("hi") == []

    async def test_a_raising_backend_degrades_to_no_hits(self, tmp_path) -> None:
        from raven.context_engine.segments import memory as memory_segment

        class _Broken:
            async def recall(self, query, *, user_id=None, agent_id=None, top_k):
                raise RuntimeError("memory service down")

        builder = memory_segment.MemorySegmentBuilder(
            ContextBuilder(workspace=tmp_path).memory,
            backend=_Broken(),
        )
        assert await builder._recall("hi") == []

    async def test_a_timeout_and_a_programming_error_log_distinguishably(self, monkeypatch, tmp_path, caplog) -> None:
        """A permanent bug (a mismatched ``recall`` signature, an
        ``AttributeError`` in a plugin) must not read the same as a slow-but-
        healthy service: only a timeout should say "budget", and only the
        other should name the exception that actually happened.
        """
        import asyncio
        import logging

        from loguru import logger

        from raven.context_engine.segments import memory as memory_segment

        monkeypatch.setattr(memory_segment, "_RECALL_BUDGET_S", 0.05)

        class _Hanging:
            async def recall(self, query, *, user_id=None, agent_id=None, top_k):
                await asyncio.sleep(30)

        class _WrongSignature:
            async def recall(self, query, *, user_id=None, agent_id=None, top_k):
                raise TypeError("recall() got an unexpected keyword argument 'foo'")

        # Bridge loguru -> stdlib caplog (loguru doesn't write to logging by default)
        handler_id = logger.add(lambda msg: logging.getLogger("loguru.bridge").warning(msg), level="WARNING")
        try:
            with caplog.at_level(logging.WARNING, logger="loguru.bridge"):
                timeout_builder = memory_segment.MemorySegmentBuilder(
                    ContextBuilder(workspace=tmp_path).memory,
                    backend=_Hanging(),
                )
                await timeout_builder._recall("hi")
                timeout_text = caplog.records[-1].message
                caplog.clear()

                error_builder = memory_segment.MemorySegmentBuilder(
                    ContextBuilder(workspace=tmp_path).memory,
                    backend=_WrongSignature(),
                )
                await error_builder._recall("hi")
                error_text = caplog.records[-1].message
        finally:
            logger.remove(handler_id)

        assert timeout_text != error_text
        assert "budget" in timeout_text
        assert "TypeError" in error_text
        assert "unexpected keyword argument" in error_text

    async def test_a_healthy_backend_is_untouched(self, tmp_path) -> None:
        from raven.context_engine.segments import memory as memory_segment

        class _Fine:
            async def recall(self, query, *, user_id=None, agent_id=None, top_k):
                return ["hit"]

        builder = memory_segment.MemorySegmentBuilder(
            ContextBuilder(workspace=tmp_path).memory,
            backend=_Fine(),
        )
        assert await builder._recall("hi") == ["hit"]

    def test_the_plugin_budget_is_strictly_inside_the_framework_one(self) -> None:
        """Equal budgets would let the framework's cancellation pre-empt the
        plugin's own timeout handling, which is what demotes the service and
        makes every later turn cost nothing."""
        from raven.context_engine.segments import memory as memory_segment
        from raven_everos import backend as everos_backend

        assert everos_backend._RECALL_TIMEOUT_S < memory_segment._RECALL_BUDGET_S


class TestCollectToolNames:
    """Read by the always-on skills segment, where a wrong answer loses
    content. ``None`` reads as 'do not gate', so the empty-vs-unknown
    distinction is load bearing and pinned here."""

    def test_reads_openai_and_flat_shapes(self) -> None:
        got = render.collect_tool_names(lambda: [{"function": {"name": "a"}}, {"name": "b"}])
        assert got == ["a", "b"]

    def test_unwired_and_raising_and_empty_are_all_none(self) -> None:
        def _boom():
            raise RuntimeError("x")

        assert render.collect_tool_names(None) is None
        assert render.collect_tool_names(_boom) is None
        # Empty list collapses to None too -- not because zero tools is
        # unreachable (naming every registered tool in tools.disabled_tools
        # reaches it) but because this helper's consumer has no always-skill to
        # withhold when the agent holds nothing. A caller that must tell the two
        # apart reads _tool_names; see live_dispatch_tools.
        assert render.collect_tool_names(lambda: []) is None

    def test_malformed_entries_are_skipped_not_fatal(self) -> None:
        got = render.collect_tool_names(lambda: ["junk", {"function": "notadict"}, {"name": "ok"}])
        assert got == ["ok"]


class TestActiveSkills:
    async def test_none_on_empty_workspace(self, tmp_path: Path) -> None:
        b = ActiveSkillsSegmentBuilder(ContextBuilder(workspace=tmp_path).skills)
        seg = await b.build(_ctx(tmp_path))
        # Built-in always-skills may exist; assert the builder either skips
        # or emits a well-formed # Active Skills block (never malformed).
        if seg is not None:
            assert seg.text.startswith("# Active Skills")

    async def test_dag_skill_is_resident_as_a_digest(self, tmp_path: Path) -> None:
        """With its tool registered, the shipped orchestration skill reaches the
        system prompt every turn — as description + routes only, body on disk."""
        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_tool_defs("read_file", "run_subagent_dag"),
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is not None
        assert "### Skill: subagent-dag-orchestration" in seg.text
        assert "run_subagent_dag" in seg.text  # from the description
        assert 'read_skill("local/subagent-dag-orchestration")' in seg.text
        # A distinctive line from deep in SKILL.md, i.e. the body proper.
        assert "## When to use" not in seg.text

    async def test_skill_withheld_when_its_required_tool_is_absent(self, tmp_path: Path) -> None:
        """``run_subagent_dag`` only registers when third-party sub-agents are
        configured, but the skill advertising it ships always-on. Without this
        gate the agent is told every turn to reach for a tool it cannot call."""
        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_tool_defs("read_file", "spawn", "exec"),
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is None or "subagent-dag-orchestration" not in seg.text

    async def test_coding_skill_is_resident_as_a_digest_beside_spawn(self, tmp_path: Path) -> None:
        """The multi-agent coding skill rides on ``spawn`` alone: a turn that can
        hand code to a coding agent carries its description and route every turn,
        and the body stays on disk until the agent reads it."""
        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_tool_defs("read_file", "spawn", "exec"),
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is not None
        assert "### Skill: multi-agent-coding" in seg.text
        assert 'read_skill("local/multi-agent-coding")' in seg.text
        assert "Create a git worktree of your own" not in seg.text

    async def test_coding_skill_withheld_when_spawn_is(self, tmp_path: Path) -> None:
        """Its procedure continues an instance with ``spawn``'s own fields, so a
        turn whose ``spawn`` is disabled must not be told to follow it, whatever
        else it can dispatch with."""
        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_tool_defs("read_file", "run_subagent_dag", "exec"),
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is None or "multi-agent-coding" not in seg.text

    def test_coding_skill_picks_a_worker_label_when_a_table_is_bound(self, tmp_path: Path) -> None:
        """On such a turn `subagent` takes labels alone, so a coding agent picked from the
        roster -- first pick or a quota takeover -- is a value the enum refuses."""
        body = " ".join(ContextBuilder(workspace=tmp_path).skills.load_skill("multi-agent-coding").split())
        assert "pick the worker whose brief covers the coding work" in body
        assert "another worker whose brief covers it and that runs on a different agent" in body
        assert "outside the enum" in body

    async def test_unwired_tool_lookup_does_not_gate(self, tmp_path: Path) -> None:
        """No callable wired → unknown, not empty. A wiring gap must degrade to
        showing the skill, never to silently blanking the segment."""
        b = ActiveSkillsSegmentBuilder(ContextBuilder(workspace=tmp_path).skills)
        seg = await b.build(_ctx(tmp_path))

        assert seg is not None
        assert "subagent-dag-orchestration" in seg.text

    async def test_malformed_requires_does_not_break_or_hide_a_skill(self, tmp_path: Path) -> None:
        """A hand-authored ``requires`` of the wrong shape must not raise into
        prompt assembly, nor silently withhold the skill."""
        skill_dir = tmp_path / "skills" / "wonky"
        skill_dir.mkdir(parents=True)
        skill_dir.joinpath("SKILL.md").write_text(
            '---\nname: wonky\ndescription: d\nmetadata: {"raven":{"always":true,"requires":{"tools":7}}}\n---\n\nbody\n',
            encoding="utf-8",
        )
        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_tool_defs("read_file"),
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is not None
        assert "### Skill: wonky" in seg.text

    async def test_raising_tool_lookup_does_not_gate(self, tmp_path: Path) -> None:
        def _boom() -> list[dict]:
            raise RuntimeError("registry unavailable")

        b = ActiveSkillsSegmentBuilder(
            ContextBuilder(workspace=tmp_path).skills,
            get_tool_definitions=_boom,
        )
        seg = await b.build(_ctx(tmp_path))

        assert seg is not None
        assert "subagent-dag-orchestration" in seg.text


class TestIdentityDelegationSection:
    """A sub-agent that declares what it owns gets a line in the prompt telling
    the model not to do that work itself. Only declared agents appear, so an
    install with none reads exactly as it did before."""

    @staticmethod
    def _meta(name: str, owns: str = ""):
        from raven.agent.subagent.backends import AgentMeta

        return AgentMeta(name, f"{name} description", True, True, False, owns)

    def test_declared_agents_get_an_ownership_line(self, tmp_path: Path) -> None:
        text = render.identity_text(
            tmp_path,
            specialists=[("Scribe", "owns decks. Do not build the deck yourself.")],
        )
        assert "## Delegation" in text
        assert "`Scribe` owns decks. Do not build the deck yourself." in text

    def test_the_section_is_the_ownership_list_alone(self, tmp_path: Path) -> None:
        """How work is handed over, and what the host's own tools are for, is the
        ``## Your role`` section's to say. Said again here, it told the model its own tools were
        for "work none of them covers" -- the work the role sends to the generic
        agent instead."""
        text = render.identity_text(tmp_path, specialists=[("Scribe", "owns decks.")])
        delegation = text.split("## Delegation", 1)[1].split("\n## ", 1)[0]
        assert "Hand the whole task over" not in delegation
        assert "Your own tools are for work" not in text
        assert "You are an orchestrator first" not in text

    def test_nothing_declared_keeps_the_joint_the_section_took_over(self, tmp_path: Path) -> None:
        """An install with no declaring agent must read exactly as it did before.

        This test used to compare ``identity_text`` against itself -- ``specialists=[]``
        against the default -- which agrees whatever the output is. It passed while
        the section had moved the blank line before ``## Raven Guidelines`` inside
        itself and dropped it on the empty branch, so the prompt every install
        without a specialist renders was one blank line short. The joint is the
        thing to assert; the self-comparison is kept only as the weaker half.
        """
        plain = render.identity_text(tmp_path, specialists=[])
        assert plain == render.identity_text(tmp_path)
        assert "## Delegation" not in plain
        # Three newlines, not two: the platform policy block ends with one of its
        # own, so asserting two passes with the separator dropped as well.
        assert "\n\n\n## Raven Guidelines" in plain

    def test_the_section_sits_above_the_guidelines(self, tmp_path: Path) -> None:
        """A rule about which agent to name has to be read before the general
        guidelines it qualifies, not after them."""
        text = render.identity_text(tmp_path, specialists=[("Scribe", "owns decks.")])
        assert text.index("## Delegation") < text.index("## Raven Guidelines")

    async def test_builder_collects_only_agents_that_declare_ownership(self, tmp_path: Path) -> None:
        roster = [self._meta("Scribe", "owns decks."), self._meta("Nomad")]
        builder = IdentitySegmentBuilder(tmp_path, list_subagents=lambda: roster)
        text = (await builder.build(_ctx(tmp_path))).text
        assert "`Scribe` owns decks." in text
        assert "Nomad" not in text

    async def test_builder_survives_a_roster_lookup_that_raises(self, tmp_path: Path) -> None:
        """Prompt assembly must not fail because the agent table is mid-rebuild."""

        def _boom():
            raise RuntimeError("table is being rebuilt")

        builder = IdentitySegmentBuilder(tmp_path, list_subagents=_boom)
        assert "## Delegation" not in (await builder.build(_ctx(tmp_path))).text

    async def test_the_generic_row_is_never_a_specialist(self, tmp_path: Path) -> None:
        """It carries no capability bias, so it owns no kind of work -- and a row
        that declared some would render a prohibition aimed at the agent reading
        it."""
        builder = IdentitySegmentBuilder(
            tmp_path, list_subagents=lambda: [self._meta(GENERIC_AGENT, "owns everything.")]
        )
        assert "## Delegation" not in (await builder.build(_ctx(tmp_path))).text

    def test_the_generic_agent_closes_the_ownership_list(self, tmp_path: Path) -> None:
        """Lookups, checks and chores had no owner on the list, so they fell back to the
        host. The generic agent's line names them, after every specialist, so a
        specialist's own kind of work still goes to that specialist first."""
        text = render.identity_text(tmp_path, specialists=[("Scribe", "owns decks.")])
        delegation = text.split("## Delegation", 1)[1].split("\n## ", 1)[0]
        lines = [line for line in delegation.splitlines() if line.startswith("- ")]
        assert lines == ["- `Scribe` owns decks.", f"- `{GENERIC_AGENT}` {render.GENERIC_OWNS}"]
        assert "finding things, checking results and state, and small chores" in render.GENERIC_OWNS
        assert "no agent above owns" in render.GENERIC_OWNS

    def test_a_launched_subagent_process_lists_no_generic_line(self, tmp_path: Path, monkeypatch) -> None:
        """A product agent runs as a process the host launched; it renders no role, so the
        role's fallback is not said there either, whatever tools that process holds."""
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        text = render.identity_text(
            tmp_path, specialists=[("Scribe", "owns decks.")], dispatch_tools=render.DISPATCH_TOOLS
        )
        assert render.GENERIC_OWNS not in text
        assert "`Scribe` owns decks." in text, "the section itself still renders; only the generic line goes"

    def test_a_worker_table_turn_lists_no_generic_line(self, tmp_path: Path) -> None:
        """A bound table's enums refuse the generic agent's name, and a generated Persona
        never offers it as a worker, so the line would point at a value nothing accepts."""
        text = render.identity_text(tmp_path, specialists=[("Scribe", "owns decks.")], worker_table=True)
        assert "`Scribe` owns decks." in text
        assert render.GENERIC_OWNS not in text


def _role_of(text: str) -> str:
    assert "## Your role" in text, "baseline: the ``## Your role`` section must be present, or this asserts nothing"
    return text.split("## Your role", 1)[1].split("\n## ", 1)[0]


class TestHostRole:
    """The host is told what it is for: running the user's work through the
    roster, not doing that work itself.

    Replayed on a recorded conversation (glm-5.3-flash): with this section, a
    question about a dispatched task's work went back to that task's instance in
    6 of 6 runs against 0 of 6 without it, and a small script went to an agent in
    6 of 6 instead of being written by the host in 3 of 3. Naming the host
    differently without the section moved nothing (0 of 6).
    """

    def test_the_host_is_the_users_agent_manager(self, tmp_path: Path) -> None:
        text = render.identity_text(tmp_path)
        assert "You are Raven, the user's agent manager." in text
        assert "a helpful AI assistant" not in text
        assert text.index("## Your role") < text.index("## Runtime"), (
            "the role decides how every request is read, so it is read before anything else"
        )

    async def test_resident_dag_guidance_leaves_delegation_to_the_host_role(self, tmp_path: Path) -> None:
        tools = _tool_defs("read_file", "spawn", "run_subagent_dag", "exec")
        catalog = ContextBuilder(workspace=tmp_path).skills
        identity = await IdentitySegmentBuilder(tmp_path, get_tool_definitions=tools).build(_ctx(tmp_path))
        skills = await ActiveSkillsSegmentBuilder(catalog, get_tool_definitions=tools).build(_ctx(tmp_path))
        body = catalog.load_skill("subagent-dag-orchestration")

        assert "any work that needs a tool, however small, goes to an agent" in identity.text
        assert "goes to an agent" in identity.text
        assert "### Skill: subagent-dag-orchestration" in skills.text
        for text in (skills.text, body):
            normalized = " ".join(text.split())
            assert "The host's role decides what to delegate" in normalized
            assert "`subagent` parameter enum" in normalized
            assert "worker labels" in normalized
            assert "do those yourself" not in normalized
            assert "work that never cleared the bound" not in normalized
            assert "nodes reach third-party" not in normalized
        assert "one-node graph" in body

    def test_without_a_dispatch_path_the_host_does_the_work_itself(self, tmp_path: Path) -> None:
        """A role that hands all work over is a prohibition without a way to obey it
        on a turn that holds no dispatch tool -- the same guard the Delegation
        section keeps."""
        text = render.identity_text(tmp_path, dispatch_tools=())
        assert "You are Raven, a helpful AI assistant." in text
        assert "## Your role" not in text
        assert "agent manager" not in text

    def test_the_role_names_only_the_paths_the_turn_holds(self, tmp_path: Path) -> None:
        spawn_only = _role_of(render.identity_text(tmp_path, dispatch_tools=("spawn",)))
        assert "`spawn`" in spawn_only
        assert "run_subagent_dag" not in spawn_only

        dag_only = _role_of(render.identity_text(tmp_path, dispatch_tools=("run_subagent_dag",)))
        assert "`run_subagent_dag`" in dag_only
        assert "`spawn`" not in dag_only

    def test_work_no_agent_fits_goes_to_the_generic_agent(self, tmp_path: Path) -> None:
        """Fit comes first, by ownership or by description. Named bare as where
        unowned work goes, the generic agent took a small script in 4 of 6 replayed
        runs on an install whose coding agents declare no ownership."""
        role = _role_of(render.identity_text(tmp_path))
        assert f"and to `{GENERIC_AGENT}` only when no agent's does" in role
        assert "whose ownership or description fits it" in role

    def test_a_question_about_a_tasks_work_is_its_agents_to_answer(self, tmp_path: Path) -> None:
        """The recorded failure was a question -- "why is it hardcoded?" -- answered by
        the host from its own reading of the code. Only a role that names questions
        among the follow-ups moved it."""
        role = _role_of(render.identity_text(tmp_path))
        assert "to that task's instance" in role
        assert "a question about how or why it was done" in role

    def test_the_production_rule_has_no_size_exception(self, tmp_path: Path) -> None:
        """An earlier wording let the host answer "quick questions" itself, and the
        model stretched that into "small scripts I can do directly": 0 of 4 runs
        delegated one. With "however small" it was 6 of 6."""
        role = _role_of(render.identity_text(tmp_path))
        assert "however small" in role
        assert "quick question" not in role

    def test_lookups_checks_and_chores_are_work_for_an_agent(self, tmp_path: Path) -> None:
        """Recorded live (deepseek-flash, one conversation of 293 turns), the host ran 891
        tool calls of its own against 140 dispatches: lookups before a brief, checks of a
        report, status questions and cleanups. The rule had named only things produced,
        and read none of those as work. Every kind is named now, with the cost of doing
        it in the turn: the conversation waits."""
        for role in (
            _role_of(render.identity_text(tmp_path)),
            _role_of(render.identity_text(tmp_path, worker_table=True)),
        ):
            assert "Your turn holds this conversation" in role
            assert "any work that needs a tool, however small" in role
            for kind in ("finding a file, a PR or a record", "checking a result", "a cleanup or a one-line edit"):
                assert kind in role
            assert "Keep your own tools to managing the work" in role
            assert "keeping your own skills (read a skill file before you edit it)" in role
            assert "where each task stands by your own record" in role
            assert "looking up where things stand" not in role

    def test_a_brief_names_where_things_are_instead_of_looking_them_up(self, tmp_path: Path) -> None:
        """ "What it cannot see: files, links" was read as facts to fetch before briefing:
        in 20 of 28 recorded turns where the user said to send someone, the host first
        looked things up itself. The agent can read a file or a PR; only the conversation
        is out of its sight."""
        role = _role_of(render.identity_text(tmp_path))
        assert "Brief it with what only this conversation holds" in role
        assert "do not look anything up to write a brief" in role
        assert "what it cannot see" not in role

    def test_a_report_that_needs_checking_goes_back_out(self, tmp_path: Path) -> None:
        """After 90 of 138 recorded reports the host re-verified the result with its own
        tools. A check is a task like any other: a fresh instance for an independent one,
        the task's own instance for its follow-up."""
        role = _role_of(render.identity_text(tmp_path))
        assert "A report that needs checking goes back out" in role
        assert "a fresh instance for an independent check" in role
        assert "Do not check it with your own tools." in role
        assert "what a brief or a check needs" not in role

    def test_the_host_role_drops_the_file_editing_guidelines(self, tmp_path: Path, monkeypatch) -> None:
        """How to edit a file is guidance for whoever edits one. Where the role hands all
        work over it read as leave to edit; without a dispatch path, or in a process
        launched to do one task, it is the guidance that applies. The one file work the
        role keeps, its own skills, carries the read-first rule in the role itself."""
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        line = "Before modifying a file, read it first."
        assert line not in render.identity_text(tmp_path)
        assert line in render.identity_text(tmp_path, dispatch_tools=())
        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert line in render.identity_text(tmp_path)

    def test_a_decision_the_user_has_not_made_is_asked_again(self, tmp_path: Path) -> None:
        """Results arrive one turn each, so the decisions they raise are spread over
        several replies, and the user's next message answers one of them. The rest
        stay open on every reply until the user settles each one. Replayed on
        synthetic conversations (glm-5.3-flash): after the user settled one of three,
        the other two were asked again in 6 of 6 runs, against 0 of 6 without it."""
        role = _role_of(render.identity_text(tmp_path))
        assert "stays open until they make it" in role
        assert "end your reply by asking about each one still open" in role
        assert "Ask on every reply until the user decides it, drops it, or says to leave it for later" in role
        assert "do not decide it for them" in role

    def test_on_the_page_the_role_leaves_open_decisions_to_the_board(self, tmp_path: Path) -> None:
        """Where the Task Board is drawn beside the conversation, every question still
        open is in front of the user already: the decision stays theirs, but it is not
        asked again on every reply."""
        role = _role_of(render.identity_text(tmp_path, board_shown=True))
        assert "stays open until they make it" in role
        assert "do not decide it for them" in role
        assert "Ask on every reply" not in role
        assert "end your reply by asking about each one still open" not in role
        assert "on the user's task board, so do not ask it again on later replies" in role

    def test_on_the_page_a_dispatch_receipt_carries_only_the_section_rule(self) -> None:
        note = render.reply_rules_note(board_shown=True)
        assert note.startswith("\n\nNote: ")
        assert "still open" not in note
        assert "gives each task its own `### <task>` section" in note

    def test_the_board_is_on_screen_only_on_the_page(self) -> None:
        """Kept for every host conversation, the board is drawn only by the served page,
        whose conversations ride the `tui` channel; the terminal shares that channel
        and draws none of it, and neither does any other channel."""
        assert render.board_on_page(True, "tui", None)
        assert not render.board_on_page(True, "tui", "tui")
        assert not render.board_on_page(True, "weixin", None)
        assert not render.board_on_page(False, "tui", None)

    def test_a_dispatch_receipt_carries_the_open_decision_rule(self, tmp_path: Path) -> None:
        """The host writes its closing text right after it reads a dispatch's receipt, so
        the rule is said again there, as this system's note after the result's fence --
        the same line the reply rules close every reply with."""
        note = render.reply_rules_note()
        reply_rules = render.identity_text(tmp_path).split("## How you reply", 1)[1]
        assert note.startswith("\n\nNote: ")
        assert "decisions you put to the user that are still open close this reply too, a line each" in note
        assert "Decisions you put to the user that are still open close every reply, a line each" in reply_rules

    def test_a_dispatch_receipt_carries_the_per_task_section_rule(self, tmp_path: Path) -> None:
        """The same note says the per-task section rule again. Replayed on a recorded live
        request (glm-5.3-flash), a 100-message session whose turn ended on a spawn
        receipt, the resident line alone headed each task in 0 of 6 replies and the line
        with this note in 4 of 12."""
        note = render.reply_rules_note()
        reply_rules = render.identity_text(tmp_path).split("## How you reply", 1)[1]
        assert "a reply that covers more than one task gives each task its own `### <task>` section" in note
        assert "even a one-line status" in note
        assert "When a reply covers more than one task" in reply_rules

    def test_a_sub_agent_role_process_gets_no_reply_rules_note(self, tmp_path: Path, monkeypatch) -> None:
        """The note says two of the reply rules again, and a process launched to do one task
        renders none of them, so a dispatch call there, refused or not, earns no note."""
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        assert render.reply_rules_note()
        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert "## How you reply" not in render.identity_text(tmp_path)
        assert render.reply_rules_note() == ""

    def test_an_offer_the_user_passes_over_is_not_asked_again(self, tmp_path: Path) -> None:
        """Only a decision the host put to the user is open; an offer of more work that
        the user moved past is declined, or every reply would repeat it."""
        role = _role_of(render.identity_text(tmp_path))
        assert "An offer of yours that they pass over is declined, not open." in role

    def test_on_a_worker_table_work_goes_to_a_worker_by_label(self, tmp_path: Path) -> None:
        """A bound table narrows `subagent` to its labels, and a generated Persona never
        offers the generic agent as a worker. The role must not name a value the enums
        refuse, nor present the agents behind the labels as values."""
        role = _role_of(render.identity_text(tmp_path, worker_table=True))
        assert GENERIC_AGENT not in role
        assert "whose ownership or description fits it" not in role
        assert "named by its label from the `subagent` enum" in role
        assert "they are not values to pass" in role
        assert "however small" in role

    def test_work_no_worker_covers_is_put_to_the_user(self, tmp_path: Path) -> None:
        """Not done by the host, which the role forbids, and not sent outside the table,
        which the enums refuse."""
        role = _role_of(render.identity_text(tmp_path, worker_table=True))
        assert "When no worker's brief covers a piece of work, do not do it yourself" in role
        assert "tell the user which work no worker covers" in role
        assert "dispatch it only once they have answered" in role

    def test_a_worker_table_moves_only_the_production_rule(self, tmp_path: Path) -> None:
        """The bullets were measured on replays; only the paragraph that says where work goes moves."""
        plain = _role_of(render.identity_text(tmp_path))
        bound = _role_of(render.identity_text(tmp_path, worker_table=True))
        assert plain.split("\n\n", 1)[0] == bound.split("\n\n", 1)[0]
        assert plain != bound

    def test_a_worker_table_role_names_only_the_paths_the_turn_holds(self, tmp_path: Path) -> None:
        dag_only = _role_of(render.identity_text(tmp_path, dispatch_tools=("run_subagent_dag",), worker_table=True))
        assert "`run_subagent_dag`" in dag_only
        assert "`spawn`" not in dag_only

    def test_a_worker_table_adds_no_role_where_there_is_none(self, tmp_path: Path, monkeypatch) -> None:
        """No dispatch path, or a process launched to do one task: nothing is routed, so
        the identity those had stays byte for byte."""
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        assert render.identity_text(tmp_path, dispatch_tools=(), worker_table=True) == render.identity_text(
            tmp_path, dispatch_tools=()
        )
        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert render.identity_text(tmp_path, worker_table=True) == render.identity_text(tmp_path)

    async def test_the_builder_reads_the_table_bound_for_the_turn(self, tmp_path: Path) -> None:
        """Read as the turn is assembled: an empty table and a closed scope read as no table."""
        from raven.agent.subagent.delegate import DelegateTable, Worker, delegate_scope

        builder = IdentitySegmentBuilder(tmp_path, get_tool_definitions=_tool_defs("spawn", "run_subagent_dag"))
        plain = (await builder.build(_ctx(tmp_path))).text
        table = DelegateTable(workers={"research-a": Worker("research-a", "Raven-Research", "competitor A's pricing")})
        with delegate_scope(table):
            bound = (await builder.build(_ctx(tmp_path))).text
        with delegate_scope(DelegateTable(workers={})):
            empty = (await builder.build(_ctx(tmp_path))).text

        assert f"`{GENERIC_AGENT}` only when no agent's does" in _role_of(plain)
        assert "named by its label from the `subagent` enum" in _role_of(bound)
        assert empty == plain
        assert (await builder.build(_ctx(tmp_path))).text == plain

    def test_the_role_names_no_label_so_the_identity_stays_stable(self, tmp_path: Path) -> None:
        """A Worker Table generated in Task mode can change its labels every turn, and the
        identity is a stable segment: the role says how to route and leaves the labels to the enum."""
        from raven.agent.subagent.delegate import DelegateTable, Worker, delegate_scope

        texts = []
        for label in ("research-a", "writer-b"):
            with delegate_scope(DelegateTable(workers={label: Worker(label, "Raven-Research", "one job")})):
                texts.append(render.identity_text(tmp_path))
        assert "named by its label from the `subagent` enum" in _role_of(texts[0])
        assert texts[0] == texts[1]
        assert "research-a" not in texts[0]

    def test_a_table_bound_mid_turn_gets_the_routing_a_bound_turn_has(self, tmp_path: Path) -> None:
        """``load_playbook`` binds a table after the identity was assembled, so the routing a
        table-bound role carries travels on that call's result instead, in the same words."""
        note = render.worker_table_note(("spawn", "run_subagent_dag"))
        role = _role_of(render.identity_text(tmp_path, worker_table=True))
        assert note.startswith("\n\nNote: ")
        assert "takes its worker labels, not agent names" in note
        for rule in (
            "named by its label from the `subagent` enum",
            "When no worker's brief covers a piece of work, do not do it yourself",
        ):
            assert rule in note
            assert rule in role

    def test_the_mid_turn_note_is_absent_where_no_role_routes(self, monkeypatch) -> None:
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        assert render.worker_table_note(()) == ""
        assert "named by its label" in render.worker_table_note(("run_subagent_dag",))
        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert render.worker_table_note(("spawn",)) == ""


class TestWorkToolNote:
    """The host's first task-work result of a turn carries a note to hand the rest over."""

    DISPATCH = ("spawn", "run_subagent_dag")

    def test_task_work_earns_the_note(self) -> None:
        for name, args in (
            ("exec", {"command": "gh pr view 1"}),
            ("read_file", {"path": "/repo/raven/loop.py"}),
            ("grep", {"pattern": "x"}),
            ("web_fetch", {"url": "https://example.com"}),
            ("browser_navigate", {"url": "https://example.com"}),
        ):
            note = render.work_tool_note(name, args, self.DISPATCH)
            assert note.startswith("\n\nNote: that call was task work done with your own tool"), name
            assert "`spawn` or `run_subagent_dag`" in note

    def test_running_the_work_earns_nothing(self) -> None:
        """Reading a skill, by its tool or its file, and the board, question and dispatch
        tools are how the host runs the work."""
        for name, args in (
            ("read_skill", {"skill_id": "local/x"}),
            ("read_file", {"path": "/home/u/.raven/workspace/skills/conventions/SKILL.md"}),
            ("list_dir", {"path": "/home/u/.raven/workspace/skills/conventions/references"}),
            ("read_file", {"path": "C:\\Users\\u\\.raven\\workspace\\Skills\\conventions\\SKILL.md"}),
            ("read_file", {"path": "/home/u/.raven/workspace/SKILLS/conventions/SKILL.md"}),
            ("task_board", {"action": "update"}),
            ("ask_user", {"question": "q"}),
            ("spawn", {"subagent": "Raven-General"}),
            ("cron", {"action": "list"}),
        ):
            assert render.work_tool_note(name, args, self.DISPATCH) == "", name

    def test_the_note_names_only_the_paths_the_turn_holds(self) -> None:
        note = render.work_tool_note("exec", {}, ("run_subagent_dag",))
        assert "`run_subagent_dag`" in note
        assert "`spawn`" not in note

    def test_no_note_where_no_role_routes(self, monkeypatch) -> None:
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        assert render.work_tool_note("exec", {}, ()) == ""
        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert render.work_tool_note("exec", {}, self.DISPATCH) == ""


class TestResultReportRule:
    """An agent's report reaches the host, not the user, and the reply has to say so."""

    def test_the_reply_rules_name_an_agents_report(self, tmp_path: Path) -> None:
        rules = render.identity_text(tmp_path).split("## How you reply", 1)[1]
        assert "has not seen your tool results, an agent's report or your reasoning" in rules
        assert "The user has not read an agent's report; you have." in rules

    def test_both_homes_retell_findings_in_the_same_words(self, tmp_path: Path) -> None:
        """The announce's rule and the reply rules state one rule; worded apart, they
        drifted once already (one kept the labels-alone wording the other dropped)."""
        rules = render.identity_text(tmp_path).split("## How you reply", 1)[1]
        assert render.REPORT_FINDINGS_RULE in rules
        assert render.REPORT_FINDINGS_RULE in render.RESULT_REPORT_RULE

    def test_the_note_is_the_rule_after_a_fence(self) -> None:
        note = render.result_report_note()
        assert note == f"\n\nNote: {render.RESULT_REPORT_RULE}"

    def test_no_note_in_a_process_launched_to_do_one_task(self, monkeypatch) -> None:
        from raven.agent.subagent.role import SUBAGENT_ENV_VAR

        monkeypatch.setenv(SUBAGENT_ENV_VAR, "1")
        assert render.result_report_note() == ""


class TestDelegationNeedsSomewhereToDelegateTo:
    """The section prohibits a specialist's kind of work, so it must not outlive
    the tools that carry the work away. With every dispatch path withheld a
    request has no compliant action left: the model either does the forbidden
    thing or abandons the task."""

    SPEC = [("Scribe", "owns decks. Do not build the deck yourself.")]

    @staticmethod
    def _defs(*names: str) -> list[dict]:
        return [{"function": {"name": n}} for n in names]

    def test_no_live_path_reads_like_an_install_without_specialists(self, tmp_path: Path) -> None:
        assert render.identity_text(tmp_path, specialists=self.SPEC, dispatch_tools=()) == render.identity_text(
            tmp_path, dispatch_tools=()
        )

    def test_only_the_paths_that_exist_are_named(self, tmp_path: Path) -> None:
        spawn_only = render.identity_text(tmp_path, specialists=self.SPEC, dispatch_tools=("spawn",))
        assert "`Scribe` owns decks." in spawn_only
        assert "`spawn`" in spawn_only
        assert "run_subagent_dag" not in spawn_only

    def test_the_guard_is_not_too_tight_either(self, tmp_path: Path) -> None:
        """``spawn`` withheld while the graph tool is live is still a delegable
        install -- suppressing the section there would lose a rule that applies."""
        dag_only = render.identity_text(tmp_path, specialists=self.SPEC, dispatch_tools=("run_subagent_dag",))
        assert "`Scribe` owns decks." in dag_only
        assert "`run_subagent_dag`" in dag_only
        assert "`spawn`" not in dag_only

    def test_an_unknowable_tool_surface_does_not_gate(self) -> None:
        """A wiring gap must degrade to saying too much: the alternative deletes
        the rule on every install that never wired the lookup up."""

        def _boom():
            raise RuntimeError("registry mid-rebuild")

        assert render.live_dispatch_tools(None) == render.DISPATCH_TOOLS
        assert render.live_dispatch_tools(_boom) == render.DISPATCH_TOOLS

    def test_a_readable_but_empty_tool_table_does_gate(self) -> None:
        """This case was asserted the other way round when the gate was added,
        which is how it shipped broken. An empty table is not an unreadable one:
        it is a turn that can delegate nothing, reachable by naming every
        registered tool in ``tools.disabledTools`` -- and a request needing no
        tools at all is exactly the one the prohibition would then strand.

        ``collect_tool_names`` still folds empty into ``None`` for the
        always-skills filter, so both halves of the divergence are pinned here:
        it is a deliberate difference between two questions, not a drift.
        """
        assert render.live_dispatch_tools(lambda: []) == ()
        assert render.collect_tool_names(lambda: []) is None

    def test_a_tool_list_without_any_dispatch_path_gates(self) -> None:
        assert render.live_dispatch_tools(lambda: self._defs("grep", "read_file")) == ()

    async def test_builder_drops_the_section_when_the_turn_offers_no_dispatch_tool(self, tmp_path: Path) -> None:
        from raven.agent.subagent.backends import AgentMeta

        builder = IdentitySegmentBuilder(
            tmp_path,
            list_subagents=lambda: [AgentMeta("Scribe", "d", True, True, False, "owns decks.")],
            get_tool_definitions=lambda: self._defs("grep"),
        )
        assert "## Delegation" not in (await builder.build(_ctx(tmp_path))).text

    async def test_builder_keeps_it_when_the_turn_offers_one(self, tmp_path: Path) -> None:
        from raven.agent.subagent.backends import AgentMeta

        builder = IdentitySegmentBuilder(
            tmp_path,
            list_subagents=lambda: [AgentMeta("Scribe", "d", True, True, False, "owns decks.")],
            get_tool_definitions=lambda: self._defs("spawn"),
        )
        text = (await builder.build(_ctx(tmp_path))).text
        assert "`Scribe` owns decks." in text
        assert "run_subagent_dag" not in text
