"""The runtime-context block is filed with its user message and replayed as it was sent.

Covers the whole round trip through the default history strategy, the record
the assembler leaves on the envelope, the session write that files the lines
beside the user's own words, the history projection that puts them back (with
the turn scratch filed beside them, under them), and the token estimate that
has to count them.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from raven.agent.context import ContextBuilder
from raven.agent.subagent.backends import AgentMeta
from raven.config.raven import ContextCompactionConfig, ContextConfig, ContextHistoryConfig, ContextSummaryConfig
from raven.context_engine import ContextAssembler, TurnContext, headroom
from raven.context_engine.history.compacting import CompactingHistoryBuilder
from raven.context_engine.history_trimmer import HistoryTrimmer
from raven.context_engine.prompt_baseline import PROMPT_BASELINE_FIELD, latest_prompt_refresh
from raven.context_engine.runtime_context import (
    AGENT_ROSTER_NOTICE_KEY,
    PROVIDER_MESSAGE_KEYS,
    RUNTIME_CONTEXT_FIELD,
    RUNTIME_CONTEXT_KEY,
    agent_roster_notice,
    replayed_content,
    retell_notices,
    told_notices,
    with_runtime_context,
)
from raven.context_engine.scent import ScentResult
from raven.context_engine.scratch import TURN_SCRATCH_KEY, recall_item_key, render_turn_scratch
from raven.context_engine.segments import IdentitySegmentBuilder, render
from raven.contracts.assembled import TokenBudget
from raven.providers.litellm_provider import LiteLLMProvider
from raven.session.manager import SessionManager
from raven.utils.tokens import estimate_message_tokens
from raven.utils.wire import (
    RECALLED_ITEMS_KEY,
    TURN_SCRATCH_FIELD,
    TURN_SCRATCH_PARTS_KEY,
    TURN_SCRATCH_TAIL_FIELD,
    WIRE_REPLAYED_MARK,
)

WINDOW = 32_768
_TAG = ContextBuilder._RUNTIME_CONTEXT_TAG
_LINES = f"{_TAG}\nCurrent Time: 2026-11-12 09:00 (Thursday) (UTC)\nChannel: cli\nChat ID: x"


class _StubProvider:
    api_key = "test"

    def get_default_model(self) -> str:
        return "stub"

    def wire_model_id(self, model: str) -> str:
        return model


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 12, 9, 0)

    def __call__(self) -> datetime:
        return self.now


def _budget() -> TokenBudget:
    reserved = headroom.reply_headroom("stub", window=WINDOW)
    return TokenBudget(
        context_length=WINDOW,
        reserved_output=reserved,
        reserved_tools=0,
        reserved_system=200,
        available_history=WINDOW - reserved - 200,
    )


def _loop_stub():
    from raven.agent.loop.main import AgentLoop

    loop = object.__new__(AgentLoop)
    loop._now_fn = lambda: datetime(2026, 11, 12, 9, 0)
    return loop


def _save(session: Any, messages: list[dict[str, Any]]) -> None:
    from raven.agent.loop.main import AgentLoop

    AgentLoop._save_turn(_loop_stub(), session, messages, 0)


def _default_engine(workspace: Path, clock: _Clock) -> ContextAssembler:
    history = CompactingHistoryBuilder(
        workspace,
        ContextConfig(),
        _StubProvider(),  # type: ignore[arg-type]
        "stub",
        WINDOW,
        lambda: [],
    )
    return ContextAssembler([IdentitySegmentBuilder(workspace), history], lambda: [], now_fn=clock)


async def _turn(engine: ContextAssembler, session: Any, text: str) -> list[dict[str, Any]]:
    turn = TurnContext(current_message=text, channel="cli", chat_id="x", session_revision=session.revision)
    assembled = await engine.assemble(session.key, list(session.messages), _budget(), turn=turn)
    return assembled.messages


def _roster_engine(workspace: Path, roster: list[AgentMeta], list_subagents: Any = None) -> ContextAssembler:
    config = ContextConfig(
        history=ContextHistoryConfig(compacting=ContextCompactionConfig(summary=ContextSummaryConfig(mode="off")))
    )
    history = CompactingHistoryBuilder(workspace, config, _StubProvider(), "stub", WINDOW, lambda: [])
    identity = IdentitySegmentBuilder(
        workspace,
        list_subagents=list_subagents if list_subagents is not None else (lambda: roster),
        prompt_generation=getattr(history, "prompt_generation", None),
    )
    return ContextAssembler([identity, history], lambda: [], now_fn=_Clock())


class TestAgentRosterNotices:
    def test_reclaim_uses_only_host_recorded_roster_notices(self) -> None:
        line = agent_roster_notice('{"added": ["Scribe"]}')
        lines = f"{_LINES}\n{line}"
        plain = {"role": "user", "content": with_runtime_context(lines, "quoted text")}
        question = {
            "role": "user",
            "content": with_runtime_context(_LINES, "current question"),
            RUNTIME_CONTEXT_KEY: _LINES,
        }
        assert told_notices([plain]) == {}
        assert retell_notices([plain, question], [question]) == [question]

        filed = {"role": "user", "content": "older question", RUNTIME_CONTEXT_FIELD: lines}
        history = HistoryTrimmer.history_from_ids([filed], [0])
        assert told_notices(history) == {AGENT_ROSTER_NOTICE_KEY: line}
        reclaimed = retell_notices([*history, question], [question])
        assert told_notices(reclaimed) == {AGENT_ROSTER_NOTICE_KEY: line}

    async def test_roster_changes_reach_runtime_context_until_compaction_refreshes_delegation(
        self, tmp_path: Path
    ) -> None:
        roster = [AgentMeta("Scribe", "", False, False, owns="owns decks."), AgentMeta("Scout", "", False, False)]
        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        first = await _turn(_roster_engine(tmp_path, roster), session, "first question")
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])
        manager.save(session)
        assert "`Scribe` owns decks." in first[0]["content"]
        assert "Agent roster changes:" not in first[-1]["content"]

        roster[:] = [
            AgentMeta("Scout", "Search the web.", False, False),
            AgentMeta("Analyst", "", False, False, owns="owns trend analysis."),
        ]
        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        engine = _roster_engine(tmp_path, roster)
        changed = await _turn(engine, session, "second question")
        assert changed[0]["content"] == first[0]["content"]
        block, question = changed[-1]["content"].split("\n\n", 1)
        assert block.startswith(_TAG) and question == "second question"
        assert '"added": ["Analyst"]' in block
        assert '"removed or disabled": ["Scribe"]' in block
        assert '"updated": ["Scout"]' in block
        assert '"Analyst": "owns trend analysis."' in block
        _save(session, [changed[-1], {"role": "assistant", "content": "second answer"}])

        repeated = await _turn(engine, session, "same roster")
        assert repeated[0]["content"] == first[0]["content"]
        assert "Agent roster changes:" not in repeated[-1]["content"]

        for i in range(80):
            for role in ("user", "assistant"):
                content = f"{i} " + "A separate discussion of the delivery schedule. " * 40
                session.record({"role": role, "content": content})
        compacted = await _turn(engine, session, "compact the larger history")
        assert compacted[-1][PROMPT_BASELINE_FIELD]["refresh"]
        assert compacted[0]["content"] == first[0]["content"]
        _save(session, [compacted[-1], {"role": "assistant", "content": "after compaction"}])
        manager.save(session)

        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        engine = _roster_engine(tmp_path, roster)
        refreshed = await _turn(engine, session, "next after compaction")
        assert "`Analyst` owns trend analysis." in refreshed[0]["content"]
        assert "`Scribe` owns decks." not in refreshed[0]["content"]
        assert '"removed or disabled": ["Scribe"]' not in refreshed[-1]["content"]
        _save(session, [refreshed[-1], {"role": "assistant", "content": "refreshed"}])

        roster.pop()
        next_change = await _turn(engine, session, "another roster change")
        assert next_change[0]["content"] == refreshed[0]["content"]
        assert '"removed or disabled": ["Analyst"]' in next_change[-1]["content"]

    async def test_reverting_to_the_baseline_clears_the_notice(self, tmp_path: Path) -> None:
        scribe = AgentMeta("Scribe", "", False, False, owns="owns decks.")
        roster = [scribe]
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        engine = _roster_engine(tmp_path, roster)
        first = await _turn(engine, session, "first")
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])
        roster.clear()
        removed = await _turn(engine, session, "removed")
        assert '"removed or disabled": ["Scribe"]' in removed[-1]["content"]
        _save(session, [removed[-1], {"role": "assistant", "content": "second answer"}])

        roster.append(scribe)
        restored = await _turn(engine, session, "restored")
        assert restored[0]["content"] == first[0]["content"]
        assert "earlier roster changes no longer apply." in restored[-1]["content"].lower()

    async def test_an_old_roster_baseline_and_compaction_are_still_read(self, tmp_path: Path) -> None:
        scribe = AgentMeta("Scribe", "", False, False, owns="owns decks.")
        roster = [scribe]
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        session.record(
            {
                "role": "user",
                "content": "older turn",
                "_agent_roster": {"log_id": session.log_id, "agents": {"Scout": ["owns research.", "old"]}},
            }
        )
        engine = _roster_engine(tmp_path, roster)
        before = await _turn(engine, session, "before compaction")
        assert "`Scout` owns research." in before[0]["content"]
        assert '"added": ["Scribe"]' in before[-1]["content"]

        session.record(
            {
                "role": "user",
                "content": "compacted turn",
                "_agent_roster": {"log_id": session.log_id, "refresh": True},
            }
        )
        assert latest_prompt_refresh(session.messages, session.log_id) is not None
        after = await _turn(engine, session, "after compaction")
        assert "`Scribe` owns decks." in after[0]["content"]

    async def test_a_roster_read_failure_after_compaction_does_not_resurrect_the_old_delta(
        self, tmp_path: Path
    ) -> None:
        scribe = AgentMeta("Scribe", "", False, False, owns="owns decks.")
        analyst = AgentMeta("Analyst", "", False, False, owns="owns analysis.")
        roster = [scribe]
        boom = {"on": False}

        def list_subagents() -> list[AgentMeta]:
            if boom["on"]:
                raise RuntimeError("roster read failed")
            return list(roster)

        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        engine = lambda: _roster_engine(tmp_path, roster, list_subagents=list_subagents)  # noqa: E731
        first = await _turn(engine(), session, "first")
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])

        roster[:] = [analyst]
        changed = await _turn(engine(), session, "changed")
        assert '"added": ["Analyst"]' in changed[-1]["content"]
        _save(session, [changed[-1], {"role": "assistant", "content": "second answer"}])

        for i in range(80):
            for role in ("user", "assistant"):
                content = f"{i} " + "A separate discussion of the delivery schedule. " * 40
                session.record({"role": role, "content": content})
        roster[:] = [scribe]
        compacted = await _turn(engine(), session, "compact the larger history")
        _save(session, [compacted[-1], {"role": "assistant", "content": "after compaction"}])

        roster[:] = [analyst]
        refreshed = await _turn(engine(), session, "next after compaction")
        assert "`Analyst` owns analysis." in refreshed[0]["content"]
        assert "Agent roster changes:" not in refreshed[-1]["content"]
        _save(session, [refreshed[-1], {"role": "assistant", "content": "refreshed"}])

        boom["on"] = True
        failed = await _turn(engine(), session, "roster read fails")
        assert "`Analyst` owns analysis." in failed[0]["content"]
        block = failed[-1]["content"].split("\n\n", 1)[0]
        assert '"added": ["Analyst"]' not in block, "the pre-refresh delta must not come back"
        boom["on"] = False

        roster[:] = [scribe]
        removed = await _turn(engine(), session, "changed again")
        assert '"added": ["Scribe"]' in removed[-1]["content"]
        _save(session, [removed[-1], {"role": "assistant", "content": "changed again answer"}])

        boom["on"] = True
        failed_again = await _turn(engine(), session, "roster read fails again")
        assert "`Analyst` owns analysis." in failed_again[0]["content"]
        assert any('"added": ["Scribe"]' in str(message.get("content")) for message in failed_again[1:-1]), (
            "the current baseline's notice still reaches the model through history"
        )

    async def test_a_compaction_whose_turn_row_is_not_saved_still_refreshes_delegation(self, tmp_path: Path) -> None:
        scribe = AgentMeta("Scribe", "", False, False, owns="owns decks.")
        analyst = AgentMeta("Analyst", "", False, False, owns="owns analysis.")
        roster = [scribe]
        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        first = await _turn(_roster_engine(tmp_path, roster), session, "first")
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])
        manager.save(session)

        roster[:] = [analyst]
        for i in range(80):
            for role in ("user", "assistant"):
                content = f"{i} " + "A separate discussion of the delivery schedule. " * 40
                session.record({"role": role, "content": content})
        manager.save(session)

        # The compaction is committed to the checkpoint store; its outgoing
        # user row (which carries the refresh flag) is never saved.
        await _turn(_roster_engine(tmp_path, roster), session, "compact the larger history")

        reopened = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        refreshed = await _turn(_roster_engine(tmp_path, roster), reopened, "next after compaction")
        assert "`Analyst` owns analysis." in refreshed[0]["content"]
        assert "`Scribe` owns decks." not in refreshed[0]["content"]

    async def test_a_recovered_compaction_after_undo_still_refreshes_delegation(self, tmp_path: Path) -> None:
        scribe = AgentMeta("Scribe", "", False, False, owns="owns decks.")
        analyst = AgentMeta("Analyst", "", False, False, owns="owns analysis.")
        roster = [scribe]
        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        first = await _turn(_roster_engine(tmp_path, roster), session, "first")
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])
        manager.save(session)

        for i in range(80):
            for role in ("user", "assistant"):
                content = f"{i} " + "A separate discussion of the delivery schedule. " * 40
                session.record({"role": role, "content": content})
        manager.save(session)

        # A first compaction in this scope, its row saved, and the recapture
        # turn saved: the filed baseline now carries generation 1 for this
        # scope.
        compacted = await _turn(_roster_engine(tmp_path, roster), session, "compact the larger history")
        _save(session, [compacted[-1], {"role": "assistant", "content": "after compaction"}])
        recaptured = await _turn(_roster_engine(tmp_path, roster), session, "recapture turn")
        _save(session, [recaptured[-1], {"role": "assistant", "content": "recaptured"}])
        manager.save(session)

        # Undoing a later turn bumps the log generation (a new revision
        # scope) without removing the baseline rows above or changing the
        # log id.
        extra = await _turn(_roster_engine(tmp_path, roster), session, "unrelated later turn")
        _save(session, [extra[-1], {"role": "assistant", "content": "unrelated answer"}])
        manager.save(session)
        session.undo_last_turn()
        manager.save(session)

        # The next compaction is generation 1 again, now in the new scope,
        # and its outgoing row is never saved. Comparing bare generations
        # would read 1 == 1 and leave the old roster in Delegation.
        roster[:] = [analyst]
        await _turn(_roster_engine(tmp_path, roster), session, "compact again - row never saved")

        reopened = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        refreshed = await _turn(_roster_engine(tmp_path, roster), reopened, "next after compaction")
        assert "`Analyst` owns analysis." in refreshed[0]["content"]
        assert "`Scribe` owns decks." not in refreshed[0]["content"]


def _user_contents(messages: list[dict[str, Any]]) -> list[Any]:
    return [m.get("content") for m in messages if m.get("role") == "user"]


class TestTheNextTurnReplaysWhatWasSent:
    async def test_the_first_turns_message_comes_back_byte_identical(self, tmp_path: Path) -> None:
        clock = _Clock()
        engine = _default_engine(tmp_path, clock)
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")

        first = await _turn(engine, session, "first question")
        sent = first[-1]["content"]
        assert isinstance(sent, str) and sent.startswith(_TAG)
        _save(session, [first[-1], {"role": "assistant", "content": "first answer"}])

        clock.now = datetime(2026, 11, 12, 9, 7)
        second = await _turn(engine, session, "second question")

        replayed = _user_contents(second)[:-1]
        assert replayed == [sent]
        assert second[-1]["content"] != sent
        assert session.messages[0]["content"] == "first question"


_MENU = "Possibly relevant skills:\n- one: d"


class _Scent:
    async def build(self, message: str, session_messages: list[dict[str, Any]]) -> ScentResult:
        return ScentResult(text=_MENU, skill_ids=["one"], lines=("- one: d",))


def _plain_engine(workspace: Path, clock: _Clock, **kw: Any) -> ContextAssembler:
    return ContextAssembler([IdentitySegmentBuilder(workspace)], lambda: [], now_fn=clock, **kw)


async def _envelope(engine: ContextAssembler, text: str = "hello", **turn: Any) -> dict[str, Any]:
    assembled = await engine.assemble(
        "cli:x", [], _budget(), turn=TurnContext(current_message=text, channel="cli", chat_id="x", **turn)
    )
    return assembled.messages[-1]


class TestTheJoin:
    def test_a_string_gets_the_lines_and_a_blank_line_in_front(self) -> None:
        assert with_runtime_context(_LINES, "hi") == f"{_LINES}\n\nhi"

    def test_a_block_list_gets_one_leading_text_block(self) -> None:
        blocks = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:,"}}]

        assert with_runtime_context(_LINES, blocks) == [{"type": "text", "text": _LINES}, *blocks]


class TestTheEnvelopeRecordsItsLines:
    async def test_the_record_is_what_build_runtime_context_returned(self, tmp_path: Path) -> None:
        clock = _Clock()
        message = await _envelope(_plain_engine(tmp_path, clock))

        assert message[RUNTIME_CONTEXT_KEY] == render.build_runtime_context(clock, "cli", "x")
        assert message["content"] == with_runtime_context(message[RUNTIME_CONTEXT_KEY], "hello")

    async def test_the_scent_menu_rides_the_scratch_and_not_the_runtime_context_record(self, tmp_path: Path) -> None:
        """The menu rides the turn scratch after the user's words; the runtime-context
        record holds only the lines that open the content."""
        clock = _Clock()
        message = await _envelope(_plain_engine(tmp_path, clock, scent=_Scent()))

        lines = render.build_runtime_context(clock, "cli", "x")
        assert message[RUNTIME_CONTEXT_KEY] == lines
        assert message[TURN_SCRATCH_KEY] == render_turn_scratch([_MENU])
        assert message["content"] == f"{with_runtime_context(lines, 'hello')}\n\n{message[TURN_SCRATCH_KEY]}"

    async def test_a_block_list_envelope_records_the_same_lines(self, tmp_path: Path) -> None:
        from PIL import Image

        picture = tmp_path / "p.png"
        Image.new("RGB", (8, 8), "red").save(picture)
        clock = _Clock()
        message = await _envelope(_plain_engine(tmp_path, clock), media=[str(picture)], can_see_images=True)

        assert isinstance(message["content"], list)
        assert message["content"][0] == {"type": "text", "text": message[RUNTIME_CONTEXT_KEY]}

    async def test_the_record_never_reaches_the_chat_payload(self, tmp_path: Path) -> None:
        message = await _envelope(_plain_engine(tmp_path, _Clock()))

        [sent] = LiteLLMProvider._sanitize_messages([message])

        assert RUNTIME_CONTEXT_KEY not in sent
        assert RUNTIME_CONTEXT_FIELD not in sent


class TestTheSessionFilesTheLines:
    def _save(self, tmp_path: Path, messages: list[dict[str, Any]], **kw: Any) -> tuple[list[dict], str]:
        from raven.agent.loop.main import AgentLoop

        manager = SessionManager(tmp_path)
        session = manager.get_or_create("cli:x")
        AgentLoop._save_turn(_loop_stub(), session, messages, 0, **kw)
        manager.save(session)
        return session.messages, manager.session_path("cli:x").read_text(encoding="utf-8")

    @staticmethod
    def _sent(content: Any) -> dict[str, Any]:
        return {"role": "user", "content": with_runtime_context(_LINES, content), RUNTIME_CONTEXT_KEY: _LINES}

    def test_a_string_keeps_its_words_and_files_the_lines_beside_them(self, tmp_path: Path) -> None:
        stored, on_disk = self._save(tmp_path, [self._sent("what did I say?")])

        assert stored[0]["content"] == "what did I say?"
        assert stored[0][RUNTIME_CONTEXT_FIELD] == _LINES
        assert RUNTIME_CONTEXT_KEY not in on_disk

    def test_a_block_list_keeps_its_blocks_and_files_the_lines(self, tmp_path: Path) -> None:
        stored, _ = self._save(tmp_path, [self._sent([{"type": "text", "text": "and this?"}])])

        assert stored[0]["content"] == [{"type": "text", "text": "and this?"}]
        assert stored[0][RUNTIME_CONTEXT_FIELD] == _LINES

    def test_the_inbound_original_path_files_the_lines_too(self, tmp_path: Path) -> None:
        stored, _ = self._save(tmp_path, [self._sent("hello")], inbound_original="hello")

        assert stored[0]["content"] == "hello"
        assert stored[0][RUNTIME_CONTEXT_FIELD] == _LINES

    def test_the_users_own_text_quoting_the_tag_is_filed_whole(self, tmp_path: Path) -> None:
        pasted = f"{_TAG}\nCurrent Time: yesterday\n\nwhy does my log say this?"

        stored, _ = self._save(tmp_path, [self._sent(pasted)])

        assert stored[0]["content"] == pasted
        assert stored[0][RUNTIME_CONTEXT_FIELD] == _LINES

    def test_lines_still_in_the_content_are_not_filed_a_second_time(self, tmp_path: Path) -> None:
        sent = self._sent("hi")
        sent["content"] = f"[Recovery -- the previous turn was interrupted]\n\n{sent['content']}"

        stored, _ = self._save(tmp_path, [sent])

        assert _LINES in stored[0]["content"]
        assert RUNTIME_CONTEXT_FIELD not in stored[0]

    def test_a_block_still_holding_the_lines_is_not_filed_a_second_time(self, tmp_path: Path) -> None:
        sent = self._sent([{"type": "text", "text": "q"}])
        sent["content"] = [{"type": "text", "text": f"[Recovery]\n\n{_LINES}"}, {"type": "text", "text": "q"}]

        stored, _ = self._save(tmp_path, [sent])

        assert RUNTIME_CONTEXT_FIELD not in stored[0]

    def test_only_a_user_message_files_the_lines(self, tmp_path: Path) -> None:
        stray = {"role": "assistant", "content": "answer", RUNTIME_CONTEXT_KEY: _LINES}

        stored, on_disk = self._save(tmp_path, [self._sent("q"), stray])

        assert RUNTIME_CONTEXT_FIELD not in stored[1]
        assert RUNTIME_CONTEXT_KEY not in on_disk


class TestTheHistoryPutsTheLinesBack:
    def test_a_filed_string_is_replayed_as_it_was_sent(self) -> None:
        stored = [{"role": "user", "content": "hi", RUNTIME_CONTEXT_FIELD: _LINES, "timestamp": "t"}]

        [replayed] = HistoryTrimmer.history_from_ids(stored, [0])

        assert replayed == {"role": "user", "content": with_runtime_context(_LINES, "hi")}

    def test_a_filed_block_list_is_replayed_as_it_was_sent(self) -> None:
        blocks = [{"type": "text", "text": "look"}]
        stored = [{"role": "user", "content": blocks, RUNTIME_CONTEXT_FIELD: _LINES}]

        [replayed] = HistoryTrimmer.history_from_ids(stored, [0])

        assert replayed["content"] == with_runtime_context(_LINES, blocks)

    def test_only_a_user_message_has_lines_joined_back(self) -> None:
        stored = [{"role": "assistant", "content": "answer", RUNTIME_CONTEXT_FIELD: _LINES}]

        assert HistoryTrimmer.history_from_ids(stored, [0]) == [{"role": "assistant", "content": "answer"}]

    def test_an_entry_filed_before_the_field_existed_is_replayed_unchanged(self) -> None:
        stored = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]

        assert HistoryTrimmer.history_from_ids(stored, [0, 1]) == stored

    def test_replay_inserts_the_scratch_at_its_tail(self) -> None:
        scratch = render_turn_scratch(["# Memory\n\n- A"])
        filed = {
            "role": "user",
            "content": "q\n\n[hook note]",
            RUNTIME_CONTEXT_FIELD: _LINES,
            TURN_SCRATCH_FIELD: scratch,
            TURN_SCRATCH_TAIL_FIELD: len("\n\n[hook note]"),
        }

        assert replayed_content(filed) == with_runtime_context(_LINES, f"q\n\n{scratch}\n\n[hook note]")

    def test_a_boolean_tail_is_ignored(self) -> None:
        scratch = render_turn_scratch(["# Memory\n\n- A"])
        filed = {
            "role": "user",
            "content": "q",
            RUNTIME_CONTEXT_FIELD: _LINES,
            TURN_SCRATCH_FIELD: scratch,
            TURN_SCRATCH_TAIL_FIELD: True,
        }

        assert replayed_content(filed) == with_runtime_context(_LINES, f"q\n\n{scratch}")

    def test_a_row_filed_before_the_fields_replays_as_before(self) -> None:
        filed = {"role": "user", "content": "q", RUNTIME_CONTEXT_FIELD: _LINES}

        [replayed] = HistoryTrimmer.history_from_ids([filed], [0])

        assert replayed_content(filed) == with_runtime_context(_LINES, "q")
        assert replayed == {"role": "user", "content": with_runtime_context(_LINES, "q")}


class TestMemoryReadsTheWordsOnly:
    def test_the_annotators_transcript_leaves_the_lines_out(self) -> None:
        from raven.memory_engine.consolidate.consolidator import MemoryStore

        filed = {"role": "user", "content": "hi", RUNTIME_CONTEXT_FIELD: _LINES, "timestamp": "2026-11-12T09:00"}

        transcript = MemoryStore._format_messages([filed])

        assert "hi" in transcript
        assert "Current Time" not in transcript


class TestTheEstimateCountsTheLines:
    def test_a_filed_message_costs_what_its_replay_costs(self) -> None:
        bare = {"role": "user", "content": "hi"}
        filed = {**bare, RUNTIME_CONTEXT_FIELD: _LINES}
        replayed = {"role": "user", "content": with_runtime_context(_LINES, "hi")}

        assert estimate_message_tokens(filed) > estimate_message_tokens(bare)
        assert abs(estimate_message_tokens(filed) - estimate_message_tokens(replayed)) <= 2


_HEADER = "MCP plugin changes since the last note (an earlier note stands until one here replaces it):"
TOOL_HEADER = "Tool availability changes since the last note (an earlier note stands until one here replaces it):"
_AUTH = "MCP plugin 'github': installed, awaiting authorization."
_CONNECTING = "MCP plugin 'notion': installed, still connecting."
_FOLDED = "MCP plugin 'notion': connected, offering 3 tool(s)."
_GITHUB_CLEARED = (
    "MCP plugin 'github': the earlier note about it no longer applies; "
    "this turn's tool definitions show what it offers."
)


class _Recording:
    """A history builder that records the user message it budgets with, then defers to ``inner``."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.name = inner.name
        self.order = inner.order
        self.needs_prefix = True
        self.stable = False
        self.seen: list[Any] = []

    async def build(self, ctx: Any) -> Any:
        self.seen.append(ctx.prefix.user_message["content"])
        return await self.inner.build(ctx)


class _Forgetful:
    """A history builder whose history keeps none of the session, the way a compaction can."""

    name = "forgetful"
    order = 6
    needs_prefix = True
    stable = False

    async def build(self, ctx: Any) -> Any:
        from raven.contracts.context import Segment

        return Segment(text="", history=[])


def _noticing_engine(workspace: Path, clock: _Clock, notices: list[str], history: Any = None) -> ContextAssembler:
    history = history or CompactingHistoryBuilder(
        workspace,
        ContextConfig(),
        _StubProvider(),  # type: ignore[arg-type]
        "stub",
        WINDOW,
        lambda: [],
    )
    return ContextAssembler(
        [IdentitySegmentBuilder(workspace), history],
        lambda: [],
        now_fn=clock,
        get_tool_notices=lambda: list(notices),
    )


def _block_lines(content: Any) -> list[str]:
    text = content if isinstance(content, str) else content[0]["text"]
    return text.split("\n\n", 1)[0].splitlines()


def _mcp_lines(message: dict[str, Any]) -> list[str]:
    return [line for line in _block_lines(message["content"]) if line.startswith("MCP plugin")]


class TestToolNoticesAreSentWhenTheyChange:
    async def _turns(self, tmp_path: Path, *rounds: list[str]) -> list[list[dict[str, Any]]]:
        clock = _Clock()
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        sent = []
        for i, notices in enumerate(rounds):
            # A fresh engine every turn: what the model was told is read back from
            # the session, so a restart in between changes nothing.
            messages = await _turn(_noticing_engine(tmp_path, clock, notices), session, f"q{i}")
            sent.append(messages)
            _save(session, [messages[-1], {"role": "assistant", "content": f"a{i}"}])
            clock.now = datetime(2026, 11, 12, 9, 1 + i)
        return sent

    async def test_a_notice_is_said_once_while_nothing_changes(self, tmp_path: Path) -> None:
        first, second, third = await self._turns(tmp_path, [_AUTH], [_AUTH], [_AUTH])

        assert _mcp_lines(first[-1]) == [_HEADER, _AUTH]
        assert _mcp_lines(second[-1]) == []
        assert _mcp_lines(third[-1]) == []
        assert _mcp_lines([m for m in third if m["role"] == "user"][0]) == [_HEADER, _AUTH]

    async def test_a_changed_notice_is_said_again(self, tmp_path: Path) -> None:
        _, second = await self._turns(tmp_path, [_CONNECTING], [_FOLDED])

        assert _mcp_lines(second[-1]) == [_HEADER, _FOLDED]

    async def test_only_the_plugin_that_changed_is_said(self, tmp_path: Path) -> None:
        _, second = await self._turns(tmp_path, [_AUTH, _CONNECTING], [_AUTH, _FOLDED])

        assert _mcp_lines(second[-1]) == [_HEADER, _FOLDED]

    async def test_a_notice_that_no_longer_holds_is_cleared_once(self, tmp_path: Path) -> None:
        _, second, third = await self._turns(tmp_path, [_AUTH], [], [])

        assert _mcp_lines(second[-1]) == [_HEADER, _GITHUB_CLEARED]
        assert _mcp_lines(third[-1]) == []

    async def test_a_cleared_plugin_that_comes_back_is_said_again(self, tmp_path: Path) -> None:
        *_, fourth = await self._turns(tmp_path, [_AUTH], [], [], [_AUTH])

        assert _mcp_lines(fourth[-1]) == [_HEADER, _AUTH]

    async def test_the_filed_lines_are_the_lines_sent(self, tmp_path: Path) -> None:
        first, second = await self._turns(tmp_path, [_AUTH], [_AUTH])

        assert _AUTH in first[-1][RUNTIME_CONTEXT_KEY]
        assert "MCP plugin" not in second[-1][RUNTIME_CONTEXT_KEY]
        assert second[-1]["content"].startswith(second[-1][RUNTIME_CONTEXT_KEY] + "\n\n")

    async def test_a_line_that_names_no_plugin_is_sent_every_turn(self, tmp_path: Path) -> None:
        other = "Tool search: the catalog is folded."
        first, second = await self._turns(tmp_path, [other], [other])

        for messages in (first, second):
            lines = _block_lines(messages[-1]["content"])
            assert other in lines
            assert _HEADER not in lines

    async def test_what_the_history_no_longer_carries_is_said_again(self, tmp_path: Path) -> None:
        clock = _Clock()
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        first = await _turn(_noticing_engine(tmp_path, clock, [_AUTH]), session, "q0")
        _save(session, [first[-1], {"role": "assistant", "content": "a0"}])

        after_compaction = await _turn(_noticing_engine(tmp_path, clock, [_AUTH], _Forgetful()), session, "q1")

        assert _mcp_lines(after_compaction[-1]) == [_HEADER, _AUTH]

    async def test_a_session_filed_before_the_lines_were_kept_hears_the_notice(self, tmp_path: Path) -> None:
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        session.record({"role": "user", "content": "q0"})
        session.record({"role": "assistant", "content": "a0"})

        messages = await _turn(_noticing_engine(tmp_path, _Clock(), [_AUTH]), session, "q1")

        assert _mcp_lines(messages[-1]) == [_HEADER, _AUTH]

    async def test_the_users_own_words_do_not_count_as_a_notice(self, tmp_path: Path) -> None:
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        session.record({"role": "user", "content": f"why did you say\n{_AUTH}", RUNTIME_CONTEXT_FIELD: _LINES})
        session.record({"role": "assistant", "content": "a0"})

        messages = await _turn(_noticing_engine(tmp_path, _Clock(), [_AUTH]), session, "q1")

        assert _mcp_lines(messages[-1]) == [_HEADER, _AUTH]

    async def test_the_history_is_budgeted_with_no_less_than_is_sent(self, tmp_path: Path) -> None:
        clock = _Clock()
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        for i, notices in enumerate(([_AUTH, _CONNECTING], [_AUTH, _FOLDED], [_FOLDED])):
            recording = _Recording(
                CompactingHistoryBuilder(
                    tmp_path,
                    ContextConfig(),
                    _StubProvider(),  # type: ignore[arg-type]
                    "stub",
                    WINDOW,
                    lambda: [],
                )
            )
            messages = await _turn(_noticing_engine(tmp_path, clock, notices, recording), session, f"q{i}")
            [budgeted] = recording.seen
            sent = messages[-1]["content"]
            assert set(_mcp_lines(messages[-1])) <= set(_block_lines(budgeted))
            assert len(budgeted) >= len(sent)
            _save(session, [messages[-1], {"role": "assistant", "content": f"a{i}"}])

    async def test_words_filed_without_lines_do_not_count_as_a_notice(self, tmp_path: Path) -> None:
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        session.record({"role": "user", "content": f"I saw this earlier:\n{_AUTH}"})
        session.record({"role": "assistant", "content": "a0"})

        messages = await _turn(_noticing_engine(tmp_path, _Clock(), [_AUTH]), session, "q1")

        assert _mcp_lines(messages[-1]) == [_HEADER, _AUTH]

    async def test_a_notice_sent_with_a_picture_is_read_back(self, tmp_path: Path) -> None:
        from PIL import Image

        picture = tmp_path / "p.png"
        Image.new("RGB", (8, 8), "red").save(picture)
        clock = _Clock()
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        engine = _noticing_engine(tmp_path, clock, [_AUTH])
        turn = TurnContext(
            current_message="look", channel="cli", chat_id="x", media=[str(picture)], can_see_images=True
        )
        first = (await engine.assemble(session.key, [], _budget(), turn=turn)).messages
        assert isinstance(first[-1]["content"], list)
        _save(session, [first[-1], {"role": "assistant", "content": "a red square"}])

        second = await _turn(engine, session, "and now?")

        assert isinstance([m for m in second if m["role"] == "user"][0]["content"], list)
        assert _mcp_lines(second[-1]) == []

    async def test_only_a_user_message_is_read_for_notices(self, tmp_path: Path) -> None:
        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        session.record({"role": "user", "content": "read my log", RUNTIME_CONTEXT_FIELD: _LINES})
        session.record({"role": "assistant", "content": f"{_TAG}\n{_AUTH}\n\nthat is what the log says"})

        messages = await _turn(_noticing_engine(tmp_path, _Clock(), [_AUTH]), session, "q1")

        assert _mcp_lines(messages[-1]) == [_HEADER, _AUTH]

    async def test_the_envelope_rebuilt_with_the_changes_keeps_its_turn_scratch(self, tmp_path: Path) -> None:
        class _Recall:
            name = "recall"
            order = 4
            needs_prefix = False
            stable = False

            async def build(self, ctx: Any) -> Any:
                from raven.contracts.context import Segment

                # Moves with the question: the replayed first turn already
                # carries what it recalled, and that would not be sent again.
                return Segment(text=f"the user likes tea ({ctx.current_message})")

        def engine() -> ContextAssembler:
            history = CompactingHistoryBuilder(
                tmp_path,
                ContextConfig(),
                _StubProvider(),  # type: ignore[arg-type]
                "stub",
                WINDOW,
                lambda: [],
            )
            return ContextAssembler(
                [IdentitySegmentBuilder(tmp_path), _Recall(), history],
                lambda: [],
                now_fn=_Clock(),
                get_tool_notices=lambda: [_AUTH],
            )

        session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
        first = await _turn(engine(), session, "q0")
        _save(session, [first[-1], {"role": "assistant", "content": "a0"}])

        second = await _turn(engine(), session, "q1")

        assert _mcp_lines(second[-1]) == []
        assert "the user likes tea (q1)" in second[-1][TURN_SCRATCH_KEY]
        assert second[-1]["content"].endswith(second[-1][TURN_SCRATCH_KEY])
        assert second[-1][TURN_SCRATCH_PARTS_KEY] == [["recall", "the user likes tea (q1)"]]
        assert second[-1][RECALLED_ITEMS_KEY] == [recall_item_key("recall", "the user likes tea (q1)")]


class TestNotesAReclaimTookAwayAreToldAgain:
    """An overflow reclaim trims the history after the question was built, so the
    question's block may have left out a note only a reclaimed message carried."""

    @staticmethod
    def _envelope(lines: str, words: Any = "and now?") -> dict[str, Any]:
        return {"role": "user", "content": with_runtime_context(lines, words), RUNTIME_CONTEXT_KEY: lines}

    def test_a_note_only_a_reclaimed_message_carried_is_put_back(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x")

        [kept] = retell_notices([older, question], [question])

        block = kept["content"].split("\n\n", 1)[0]
        assert block.splitlines()[-2:] == [_HEADER, _AUTH]
        assert kept[RUNTIME_CONTEXT_KEY] == block
        assert kept["content"].endswith("\n\nand now?")

    def test_a_clearing_only_a_reclaimed_message_carried_is_put_back(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        noted = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        cleared = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_GITHUB_CLEARED}", "q1")}
        question = self._envelope(f"{_TAG}\nChat ID: x")

        [*_, kept] = retell_notices([noted, cleared, question], [noted, question])

        assert _GITHUB_CLEARED in kept[RUNTIME_CONTEXT_KEY]

    def test_a_block_list_question_gets_the_note_in_its_first_block(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x", [{"type": "text", "text": "look"}])

        [kept] = retell_notices([older, question], [question])

        assert kept["content"][0]["text"].endswith(_AUTH)
        assert kept["content"][1:] == [{"type": "text", "text": "look"}]

    _RECOVERY = "[Recovery - the previous turn was interrupted before finishing]"
    _IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}

    def test_a_question_behind_a_recovery_notice_gets_the_note_in_its_own_block(self) -> None:
        """Recovery puts its notice in front of the question after assembly; the
        note still goes into the block that holds the question's lines."""
        from raven.context_engine.runtime_context import retell_notices, told_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x", [self._IMAGE, {"type": "text", "text": "look"}])
        question["content"] = [{"type": "text", "text": self._RECOVERY}, *question["content"]]

        [kept] = retell_notices([older, question], [question])

        recovery, block, *rest = kept["content"]
        assert recovery == {"type": "text", "text": self._RECOVERY}
        assert block["text"] == kept[RUNTIME_CONTEXT_KEY]
        assert block["text"].endswith(f"{_HEADER}\n{_AUTH}")
        assert rest == [self._IMAGE, {"type": "text", "text": "look"}]
        assert told_notices([kept]) == {("mcp", "github"): _AUTH}

    def test_a_note_the_question_changed_behind_a_recovery_notice_is_not_put_back(self) -> None:
        """The question's own block is read wherever it sits, so a reclaim does
        not add back an older note the question had already replaced."""
        from raven.context_engine.runtime_context import retell_notices, told_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_CONNECTING}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x\n{_HEADER}\n{_FOLDED}")
        question["content"] = f"{self._RECOVERY}\n\n{question['content']}"

        [kept] = retell_notices([older, question], [question])

        assert kept["content"] == question["content"]
        assert told_notices([kept]) == {("mcp", "notion"): _FOLDED}

    @pytest.mark.parametrize("words", ["q1", [{"type": "text", "text": "q1"}]], ids=["string", "block-list"])
    def test_a_recorded_block_the_content_no_longer_holds_is_neither_read_nor_retold(self, words: Any) -> None:
        """What counts as told is what was sent, so a record whose block is gone
        from the content is not read, and no note is written into the record alone."""
        from raven.context_engine.runtime_context import retell_notices, told_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        rewritten = {"role": "user", "content": words, RUNTIME_CONTEXT_KEY: f"{_TAG}\n{_HEADER}\n{_FOLDED}"}
        after = [rewritten]

        assert told_notices([rewritten]) == {}
        assert retell_notices([older, rewritten], after) is after

    def test_a_question_that_already_has_the_header_is_not_given_a_second(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x\n{_HEADER}\n{_FOLDED}")

        [kept] = retell_notices([older, question], [question])

        assert kept[RUNTIME_CONTEXT_KEY].splitlines().count(_HEADER) == 1
        assert _AUTH in kept[RUNTIME_CONTEXT_KEY]

    def test_the_question_is_found_behind_the_turns_own_tool_calls(self) -> None:
        """A reclaim's history ends with this turn's calls and results, after the question."""
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x")
        call = {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function"}]}
        result = {"role": "tool", "tool_call_id": "c1", "content": "done"}

        kept = retell_notices([older, question, call, result], [question, call, result])

        assert _AUTH in kept[0][RUNTIME_CONTEXT_KEY]
        assert kept[1:] == [call, result]

    def test_no_envelope_with_its_lines_recorded_leaves_the_messages_alone(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        bare = {"role": "user", "content": "q1"}
        after = [bare]

        assert retell_notices([older, bare], after) is after

    def test_nothing_lost_leaves_the_messages_alone(self) -> None:
        from raven.context_engine.runtime_context import retell_notices

        older = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{_AUTH}", "q0")}
        question = self._envelope(f"{_TAG}\nChat ID: x")
        after = [older, question]

        assert retell_notices([older, question], after) is after

    def test_a_summary_brief_quoting_a_note_does_not_count_as_told(self) -> None:
        """The brief that replaces a summarized head is prose, not a notice
        block: it may quote a note line verbatim, and that must not read as the
        turn having told it, or the repair would skip what it owes."""
        from raven.agent.window.compaction import SUMMARY_MARKER
        from raven.context_engine.runtime_context import told_notices

        brief = {"role": "user", "content": f"{SUMMARY_MARKER}\n\n[{_HEADER}\n{_AUTH}]\n{_AUTH}"}

        assert told_notices([brief]) == {}


class TestTheQuestionWithoutItsLines:
    """A reclaim may retell a note into the question's block without touching the
    words it opened with, so a comparison has to read the words, not the block."""

    def test_a_string_question_loses_the_lines_it_recorded(self) -> None:
        from raven.context_engine.runtime_context import without_runtime_context

        question = {"role": "user", "content": with_runtime_context(_LINES, "hi"), RUNTIME_CONTEXT_KEY: _LINES}

        assert without_runtime_context(question) == "\n\nhi"

    def test_a_block_list_question_loses_the_block_it_recorded(self) -> None:
        from raven.context_engine.runtime_context import without_runtime_context

        question = {
            "role": "user",
            "content": with_runtime_context(_LINES, [{"type": "text", "text": "look"}]),
            RUNTIME_CONTEXT_KEY: _LINES,
        }

        assert without_runtime_context(question) == [{"type": "text", "text": ""}, {"type": "text", "text": "look"}]


class TestAPluginNameKeysItsOwnLine:
    """A line is keyed by the plugin name it carries, so the name has to read back
    exactly, whatever it contains."""

    def test_any_name_reads_back_from_its_line(self) -> None:
        from raven.context_engine.runtime_context import mcp_notice, notice_subject

        for name in ("github", "a': b", "it's", "back\\slash'", "x': y': z"):
            assert notice_subject(mcp_notice(name, "connected, offering 1 tool(s).")) == name

    def test_two_plugins_whose_names_share_a_prefix_keep_their_own_lines(self) -> None:
        from raven.context_engine.runtime_context import mcp_notice, notice_changes

        lines = [mcp_notice("a", "connected, offering 1 tool(s)."), mcp_notice("a': b", "still connecting.")]

        assert notice_changes(lines, {}) == [_HEADER, *lines]

    def test_a_cleared_name_with_a_quote_is_read_as_cleared(self) -> None:
        from raven.context_engine.runtime_context import mcp_notice, notice_changes, told_notices

        told = {("mcp", "a': b"): mcp_notice("a': b", "still connecting.")}
        [_, cleared] = notice_changes([], told)
        replay = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{cleared}", "q")}

        assert told_notices([replay]) == {}

    @pytest.mark.parametrize(
        ("line", "name"),
        [
            ("MCP plugin 'a'b': still connecting.", "a'b"),
            ("MCP plugin 'c\\d': still connecting.", "c\\d"),
            ("MCP plugin 'c\\d'e': still connecting.", "c\\d'e"),
        ],
        ids=["quote", "backslash", "both"],
    )
    def test_a_line_filed_before_the_escaping_reads_back_the_way_it_was_written(self, line: str, name: str) -> None:
        """A session filed before ``mcp_notice`` escaped its names holds the raw
        name, up to the first ``': ``; the reader recovers it as far as that format allows."""
        from raven.context_engine.runtime_context import notice_subject

        assert notice_subject(line) == name

    def test_a_name_written_escaped_is_not_read_as_a_raw_one(self) -> None:
        """A raw name can look escaped; the escaped reading still wins, so every
        line ``mcp_notice`` writes keeps reading back exactly."""
        from raven.context_engine.runtime_context import mcp_notice, notice_subject

        assert notice_subject(mcp_notice("c\\d", "still connecting.")) == "c\\d"

    def test_a_note_filed_before_the_escaping_keys_its_plugin(self) -> None:
        from raven.context_engine.runtime_context import told_notices

        legacy = "MCP plugin 'a'b': installed, still connecting."
        replay = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{legacy}", "q")}

        assert told_notices([replay]) == {("mcp", "a'b"): legacy}

    def test_a_cleared_line_filed_before_the_escaping_still_clears(self) -> None:
        """The line that clears a plugin was written raw too; it has to be read as
        the clearing, not as one more note."""
        from raven.context_engine.runtime_context import _CLEARED, mcp_notice, told_notices

        noted = mcp_notice("a'b", "installed, still connecting.")
        legacy = f"MCP plugin 'a'b': {_CLEARED}"
        replay = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{_HEADER}\n{noted}\n{legacy}", "q")}

        assert told_notices([replay]) == {}

    def test_a_tool_line_keys_itself(self) -> None:
        from raven.context_engine.runtime_context import notice_key, tool_notice

        assert notice_key(tool_notice("web_search", "currently unavailable.")) == ("tool", "web_search")

    def test_a_tool_and_a_plugin_with_the_same_name_keep_their_own_lines(self) -> None:
        from raven.context_engine.runtime_context import mcp_notice, notice_changes, tool_notice

        plugin = mcp_notice("web_search", "still connecting.")
        tool = tool_notice("web_search", "currently unavailable.")

        assert notice_changes([plugin, tool], {}) == [_HEADER, plugin, TOOL_HEADER, tool]

    def test_an_unchanged_tool_line_is_not_resent(self) -> None:
        from raven.context_engine.runtime_context import notice_changes, told_notices, tool_notice

        line = tool_notice("web_search", "currently unavailable.")
        replay = {"role": "user", "content": with_runtime_context(f"{_TAG}\n{TOOL_HEADER}\n{line}", "q")}

        assert notice_changes([line], told_notices([replay])) == []

    def test_a_tool_that_returns_gets_a_cleared_line(self) -> None:
        from raven.context_engine.runtime_context import notice_changes, notice_key, tool_notice

        told = {("tool", "web_search"): tool_notice("web_search", "currently unavailable.")}
        [header, cleared] = notice_changes([], told)

        assert header == TOOL_HEADER
        assert notice_key(cleared) == ("tool", "web_search")
        assert "available again" in cleared


class TestTheWireForm:
    """The form a row was sent in, filed beside the form a reader sees."""

    def test_a_wire_content_is_replayed_instead_of_the_display_words(self) -> None:
        stored = [
            {
                "role": "user",
                "content": "the user's words",
                "wire_content": "the user's words\n\n[Attachment: notes.txt]",
                RUNTIME_CONTEXT_FIELD: _LINES,
            }
        ]

        [replayed] = HistoryTrimmer.history_from_ids(stored, [0])

        assert replayed["content"] == with_runtime_context(_LINES, "the user's words\n\n[Attachment: notes.txt]")

    def test_a_wire_form_that_carries_the_block_is_not_opened_again(self) -> None:
        """A rewrite that moved the envelope into the body is replayed once.

        The save files the whole sent body when the live string does not start
        with the tag; the replay must not prepend a second copy of the lines.
        """
        stored = [
            {
                "role": "user",
                "content": "the user's words",
                "wire_content": f"a memo\n\n{_LINES}\n\nthe user's words",
                RUNTIME_CONTEXT_FIELD: _LINES,
            }
        ]

        [replayed] = HistoryTrimmer.history_from_ids(stored, [0])

        assert replayed["content"].count(_LINES) == 1
        assert replayed["content"].startswith("a memo")

    def test_wire_after_rows_follow_the_row_that_carried_them(self) -> None:
        stored = [
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "t",
                "content": "result",
                "wire_after": [
                    {"role": "assistant", "content": "(empty)"},
                    {"role": "user", "content": "nudge"},
                ],
            }
        ]

        replayed = HistoryTrimmer.history_from_ids(stored, [0])

        assert [message["content"] for message in replayed] == ["result", "(empty)", "nudge"]

    def test_the_token_estimate_counts_the_wire_content(self) -> None:
        plain = {"role": "user", "content": "short", RUNTIME_CONTEXT_FIELD: _LINES}
        wire = {**plain, "wire_content": "a longer body " * 50}

        assert estimate_message_tokens(wire) > estimate_message_tokens(plain)

    def test_the_token_estimate_counts_wire_after_rows(self) -> None:
        plain = {"role": "tool", "content": "result"}
        wire = {**plain, "wire_after": [{"role": "user", "content": "nudge " * 50}]}

        assert estimate_message_tokens(wire) > estimate_message_tokens(plain)

    def test_a_replayed_scaffolding_row_carries_only_provider_keys(self) -> None:
        from raven.context_engine.history_trimmer import _replayed_wire_row

        stored = [
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "t",
                "content": "result",
                "wire_after": [
                    {"role": "assistant", "content": "(empty)", "_recovery_synthetic": True},
                ],
            }
        ]

        history, _ = HistoryTrimmer.history_from_ids_with_sources(stored, [0])
        replayed = history[1]

        assert set(replayed) <= set(PROVIDER_MESSAGE_KEYS) | {WIRE_REPLAYED_MARK}
        assert "_recovery_synthetic" not in replayed
        filtered = _replayed_wire_row(
            {"role": "assistant", "content": "(empty)", "_recovery_synthetic": True},
            can_see_images=True,
            tool_images_ok=True,
        )
        assert filtered is not None and set(filtered) <= set(PROVIDER_MESSAGE_KEYS)

    def test_a_replayed_carrier_keeps_no_archived_bytes_or_provenance(self) -> None:
        from raven.agent.window.images import ATTACHED_IMAGE_KEY, IMAGE_SOURCES_KEY

        extra = {
            "role": "user",
            "content": [{"type": "text", "text": "[image]"}],
            "attached_image": True,
            "_image_refs": [{"url": "data:image/png;base64,AAAA", "tokens": 1, "at": 0}],
            "image_provenance": [{"tool": "read_file", "iteration": 1, "caption": "a.png"}],
        }
        stored = [
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "t",
                "content": "result",
                "wire_after": [extra],
            }
        ]

        history, _ = HistoryTrimmer.history_from_ids_with_sources(
            stored, [0], can_see_images=True, tool_images_ok=False
        )
        replayed = history[1]

        assert replayed[ATTACHED_IMAGE_KEY] is True
        assert "_image_refs" not in replayed
        assert "attached_image" not in replayed
        assert "image_provenance" not in replayed
        assert set(replayed) <= set(PROVIDER_MESSAGE_KEYS) | {
            ATTACHED_IMAGE_KEY,
            IMAGE_SOURCES_KEY,
            WIRE_REPLAYED_MARK,
        }

    def test_a_stale_notice_mark_rewrites_nothing(self) -> None:
        """The replay checks the filed offset against the text before rewriting it."""
        from raven.providers.capabilities import attached_image_notice

        notice = attached_image_notice(1)
        body = f"the tool's text {notice}"
        stored = [
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "t",
                "content": body,
                "attached_notice": {"at": 2, "images": 1},
            }
        ]

        [replayed] = HistoryTrimmer.history_from_ids(stored, [0], can_see_images=False)

        assert replayed["content"] == body
