"""Turn scratch: the query-conditioned segments ride in the user tail, never in its words.

Covers the block helpers and the mark the assembler leaves on the envelope,
where the assembler puts ``stable = False`` segments with the switch on and off
and the scent menu that opens the scratch either way, the parts and item keys
the envelope records, the normalised segment order, the session write that
files the block beside the user's words and never inside them, the history
projection that replays it as it was sent, the replay comparison that must not
read it as a divergence, the hook-facing question that must not include it, the
cache-breakpoint budget with the block in place, the loop paths that copy or
re-file the envelope, and the dedup that sends only what the replayed history
does not already carry.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raven.agent.context import ContextBuilder
from raven.agent.window.parts import ATTACHMENT_NOTES_KEY, CONVERSATION, FILES, measure_parts
from raven.context_engine import ContextAssembler, TurnContext
from raven.context_engine.history_trimmer import HistoryTrimmer
from raven.context_engine.runtime_context import RUNTIME_CONTEXT_FIELD, RUNTIME_CONTEXT_KEY, with_runtime_context
from raven.context_engine.scent import ScentMenu, ScentResult
from raven.context_engine.scratch import (
    LEGACY_TURN_SCRATCH_TAGS,
    TURN_SCRATCH_KEY,
    TURN_SCRATCH_TAG,
    append_turn_scratch,
    cut_turn_scratch,
    insert_turn_scratch,
    mark_turn_scratch,
    recall_item_key,
    render_turn_scratch,
    split_turn_scratch,
    strip_turn_scratch,
    strip_turn_scratch_by_tag,
    told_items,
    turn_scratch_tail,
)
from raven.context_engine.segments import (
    ActiveSkillsSegmentBuilder,
    BootstrapSegmentBuilder,
    IdentitySegmentBuilder,
    MemorySegmentBuilder,
)
from raven.contracts.assembled import TokenBudget
from raven.contracts.context import AssemblyContext, Segment
from raven.contracts.memory import Memory
from raven.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from raven.providers.litellm_provider import LiteLLMProvider
from raven.providers.prompt_cache import STABLE_PREFIX_KEY
from raven.utils.tokens import estimate_prompt_tokens
from raven.utils.wire import (
    RECALLED_ITEMS_FIELD,
    RECALLED_ITEMS_KEY,
    TURN_SCRATCH_FIELD,
    TURN_SCRATCH_PARTS_FIELD,
    TURN_SCRATCH_PARTS_KEY,
    TURN_SCRATCH_TAIL_FIELD,
    WIRE_CONTENT_FIELD,
)

_SEP = "\n\n---\n\n"
_MEMORY_HEADING = re.compile(r"(?m)^# Memory$")
_RUNTIME = f"{ContextBuilder._RUNTIME_CONTEXT_TAG}\nCurrent Time: now"
_SCRATCH = render_turn_scratch(["# Memory\n\nrecalled: espresso"])
_PASTED = f"the log says\n\n{TURN_SCRATCH_TAG}\n\nwhat does that mean?"


def _budget() -> TokenBudget:
    return TokenBudget(100_000, 4_000, 2_000, 1_000, 93_000)


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    return [str(b.get("text", "")) for b in content or [] if isinstance(b, dict)]


def _whole_prompt(messages: list[dict[str, Any]]) -> str:
    return "\n".join(t for m in messages for t in _texts(m.get("content")))


def _envelope(content: Any, scratch: str = _SCRATCH) -> dict[str, Any]:
    return mark_turn_scratch({"role": "user", "content": content}, scratch)


def _without_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    """The stored message with one recorded text cut out of its text blocks."""
    content = message.get("content")
    if isinstance(content, str):
        return {**message, "content": content.replace(text, "")}
    return {
        **message,
        "content": [
            {**block, "text": block["text"].replace(text, "")}
            if isinstance(block, dict) and isinstance(block.get("text"), str)
            else block
            for block in content
        ],
    }


class _EchoBackend:
    """Recall that moves with the query, and a record of what was stored."""

    def __init__(self) -> None:
        self.stored: list[list[dict]] = []

    async def start(self):
        pass

    async def stop(self):
        pass

    async def store(self, session_id, messages, *, metadata=None):
        self.stored.append(json.loads(json.dumps(messages, default=str)))

    async def feedback(self, signals):
        pass

    async def recall(self, query, *, user_id=None, agent_id=None, top_k):
        if user_id is None:
            return []
        return [Memory(text=f"RECALL<{query}>", score=1.0)]


class _HistoryReplayer:
    name = "compacting"
    order = 6
    needs_prefix = True
    stable = False

    def __init__(self, text: str = "") -> None:
        self._text = text

    async def build(self, ctx: AssemblyContext) -> Segment:
        assert ctx.prefix is not None
        return Segment(text=self._text, history=list(ctx.session_messages))


@pytest.fixture
def builder(tmp_path: Path) -> ContextBuilder:
    (tmp_path / "TOOLS.md").write_text("bootstrap rules", encoding="utf-8")
    always = tmp_path / "skills" / "always-on"
    always.mkdir(parents=True)
    (always / "SKILL.md").write_text(
        '---\nname: always-on\ndescription: d\nmetadata: {"raven": {"always": true}}\n---\nalways body\n',
        encoding="utf-8",
    )
    return ContextBuilder(workspace=tmp_path)


def _builders(builder: ContextBuilder, history_text: str = "", backend: Any = None) -> list[Any]:
    return [
        IdentitySegmentBuilder(builder.workspace),
        BootstrapSegmentBuilder(builder.workspace),
        MemorySegmentBuilder(builder.memory, backend or _EchoBackend()),
        ActiveSkillsSegmentBuilder(builder.skills),
        _HistoryReplayer(history_text),
    ]


def _engine(builder: ContextBuilder, history_text: str = "", **kw) -> ContextAssembler:
    return ContextAssembler(_builders(builder, history_text), lambda: [], **kw)


# Long enough, and carrying a task verb, for the scent menu to look skills up.
_MENU_QUESTION = "please review how we rebase a git branch"
_MENU_HITS = (("local/a", "first"), ("hub/b", "second"))
_MENU_LINES = ("- local/a: first", "- hub/b: second")
_NOTES_TEXT = "# Notes\n\nnoted for this turn"


class _MenuRouter:
    """The same two skill hits for every query."""

    async def select(self, query, history, k):
        return [SimpleNamespace(qualified_id=qid, content="", meta={"description": d}) for qid, d in _MENU_HITS][:k]


class _TwoHits(_EchoBackend):
    """Recall that answers every query with the same two hits."""

    async def recall(self, query, *, user_id=None, agent_id=None, top_k):
        return [Memory(text="A", score=1.0), Memory(text="B", score=0.9)]


class _Notes:
    """A turn-scoped builder that declares no items."""

    name, order, needs_prefix, stable = "notes", 9, False, False

    async def build(self, ctx: AssemblyContext) -> Segment:
        return Segment(text=_NOTES_TEXT)


def _menu_engine(builder: ContextBuilder, *extra: Any, backend: Any = None, **kw) -> ContextAssembler:
    return ContextAssembler(
        [*_builders(builder, backend=backend), *extra], lambda: [], scent=ScentMenu(_MenuRouter()), **kw
    )


async def _menu_turn(engine: ContextAssembler) -> Any:
    return await engine.assemble("s", [], _budget(), turn=TurnContext(current_message=_MENU_QUESTION))


# ---------------------------------------------------------------------------
# The block helpers and the mark
# ---------------------------------------------------------------------------


class TestBlockHelpers:
    def test_nothing_to_render_is_the_empty_string(self) -> None:
        assert render_turn_scratch([]) == ""
        assert render_turn_scratch(["", ""]) == ""

    def test_parts_join_under_one_tag(self) -> None:
        block = render_turn_scratch(["# Memory\n\na", "", "# Notes\n\nb"])
        assert block == f"{TURN_SCRATCH_TAG}\n\n# Memory\n\na{_SEP}# Notes\n\nb"

    def test_a_string_stays_a_string(self) -> None:
        assert append_turn_scratch("hi", "S") == "hi\n\nS"

    def test_a_block_list_gains_exactly_one_text_block(self) -> None:
        content = [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "x"}}]
        out = append_turn_scratch(content, "S")
        assert out[:-1] == content
        assert out[-1] == {"type": "text", "text": "S"}

    def test_the_mark_records_exactly_what_was_appended(self) -> None:
        message = _envelope("hi")
        assert message["content"] == f"hi\n\n{_SCRATCH}"
        assert message[TURN_SCRATCH_KEY] == _SCRATCH

    def test_nothing_appended_leaves_no_mark(self) -> None:
        message = mark_turn_scratch({"role": "user", "content": "hi"}, "")
        assert message == {"role": "user", "content": "hi"}

    def test_strip_undoes_the_mark_for_both_shapes(self) -> None:
        assert strip_turn_scratch(_envelope("hi")) == "hi"
        content = [{"type": "text", "text": "hi"}]
        assert strip_turn_scratch(_envelope(content)) == content

    def test_an_unmarked_message_is_returned_as_it_is(self) -> None:
        content = [{"type": "text", "text": _PASTED}]
        assert strip_turn_scratch({"role": "user", "content": content}) is content
        assert strip_turn_scratch({"role": "user", "content": _PASTED}) == _PASTED

    def test_a_pasted_tag_survives_the_cut(self) -> None:
        """Only the recorded text goes: a user quoting the tag keeps every word."""
        assert strip_turn_scratch(_envelope(_PASTED)) == _PASTED
        assert strip_turn_scratch(_envelope([{"type": "text", "text": _PASTED}])) == [{"type": "text", "text": _PASTED}]

    def test_a_note_appended_after_the_scratch_stays(self) -> None:
        """A hook note lands on the last message, which at turn start is the envelope."""
        message = _envelope("hi")
        message["content"] += "\n\n[hook note]"
        assert strip_turn_scratch(message) == "hi\n\n[hook note]"

    def test_a_cache_marked_string_is_cut_inside_its_one_block(self) -> None:
        content = [{"type": "text", "text": f"hi\n\n{_SCRATCH}", "cache_control": {"type": "ephemeral"}}]
        assert cut_turn_scratch(content, _SCRATCH) == [
            {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}
        ]

    def test_scratch_alone_is_none(self) -> None:
        assert cut_turn_scratch(_SCRATCH, _SCRATCH) is None
        assert cut_turn_scratch([{"type": "text", "text": _SCRATCH}], _SCRATCH) is None

    def test_the_tag_fallback_is_only_for_recordings(self) -> None:
        assert strip_turn_scratch_by_tag(f"hi\n\n{_SCRATCH}") == "hi"
        assert strip_turn_scratch_by_tag([{"type": "text", "text": "hi"}, {"type": "text", "text": _SCRATCH}]) == [
            {"type": "text", "text": "hi"}
        ]
        assert strip_turn_scratch_by_tag("hi") == "hi"


# ---------------------------------------------------------------------------
# Where the assembler puts the segments
# ---------------------------------------------------------------------------


class TestPlacement:
    async def test_memory_is_in_the_user_tail_exactly_once(self, builder: ContextBuilder) -> None:
        ac = await _engine(builder).assemble("s", [], _budget(), turn=TurnContext(current_message="espresso"))

        system = ac.messages[0]["content"]
        user = ac.messages[-1]["content"]
        assert not _MEMORY_HEADING.search(system)
        assert "espresso" not in system
        assert isinstance(user, str)
        tail = user[user.index(TURN_SCRATCH_TAG) :]
        assert len(_MEMORY_HEADING.findall(_whole_prompt(ac.messages))) == 1
        assert len(_MEMORY_HEADING.findall(tail)) == 1
        assert "RECALL<espresso>" in tail
        assert user.count(TURN_SCRATCH_TAG) == 1

    async def test_the_stable_segments_stay_in_system(self, builder: ContextBuilder) -> None:
        ac = await _engine(builder).assemble("s", [], _budget(), turn=TurnContext(current_message="espresso"))

        system = ac.messages[0]["content"]
        assert "bootstrap rules" in system
        assert "# Active Skills" in system
        assert "always body" in system

    async def test_a_block_list_message_gains_one_scratch_block(self, builder: ContextBuilder, tmp_path: Path) -> None:
        from PIL import Image

        picture = tmp_path / "p.png"
        Image.new("RGB", (8, 8), "red").save(picture)
        turn = TurnContext(current_message="espresso", media=[str(picture)], can_see_images=True)
        plain = await _engine(builder, turn_scratch=False).assemble("s", [], _budget(), turn=turn)
        ac = await _engine(builder).assemble("s", [], _budget(), turn=turn)

        content = ac.messages[-1]["content"]
        assert isinstance(content, list)
        assert len(content) == len(plain.messages[-1]["content"]) + 1
        assert content[-1]["type"] == "text"
        assert content[-1]["text"].startswith(TURN_SCRATCH_TAG)
        assert sum(TURN_SCRATCH_TAG in t for t in _texts(content)) == 1
        assert len(_MEMORY_HEADING.findall(_whole_prompt(ac.messages))) == 1

    async def test_system_is_byte_identical_across_two_turns(self, builder: ContextBuilder) -> None:
        eng = _engine(builder)
        history = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "sure"}]

        first = await eng.assemble("s", history, _budget(), turn=TurnContext(current_message="one"))
        second = await eng.assemble("s", history, _budget(), turn=TurnContext(current_message="two"))

        assert first.messages[0] == second.messages[0]
        assert first.messages[:-1] == second.messages[:-1]
        assert "RECALL<one>" in _whole_prompt(first.messages[-1:])
        assert "RECALL<two>" in _whole_prompt(second.messages[-1:])

    async def test_an_undeclared_builder_stays_in_system(self, builder: ContextBuilder) -> None:
        class _Plugin:
            name, order, needs_prefix = "plugin", 7, False

            async def build(self, ctx: AssemblyContext) -> Segment:
                return Segment(text="# Plugin\n\nplugin text")

        eng = ContextAssembler([*_builders(builder), _Plugin()], lambda: [])
        ac = await eng.assemble("s", [], _budget(), turn=TurnContext(current_message="hi"))

        assert "plugin text" in ac.messages[0]["content"]
        assert "plugin text" not in _whole_prompt(ac.messages[-1:])

    async def test_the_envelope_holds_only_the_runtime_lines(self, builder: ContextBuilder) -> None:
        ac = await _menu_turn(_menu_engine(builder))

        message = ac.messages[-1]
        head = message["content"].split("\n\n", 1)[0]
        assert head == message[RUNTIME_CONTEXT_KEY]
        assert "skill catalog" not in head
        assert "skill catalog" in message[TURN_SCRATCH_KEY]

    async def test_the_menu_is_the_first_part_of_the_scratch(self, builder: ContextBuilder) -> None:
        ac = await _menu_turn(_menu_engine(builder))

        message = ac.messages[-1]
        (_, menu), (_, memory) = message[TURN_SCRATCH_PARTS_KEY]
        assert not {"scent", "memory"} & set(ac.metadata.get("window_parts", {}))
        assert "skill catalog" in menu
        assert _MEMORY_HEADING.match(memory)
        assert message[TURN_SCRATCH_KEY] == f"{TURN_SCRATCH_TAG}\n\n{menu}{_SEP}{memory}"
        assert message["content"].endswith(message[TURN_SCRATCH_KEY])
        assert message[TURN_SCRATCH_PARTS_KEY] == [["scent", menu], ["memory", memory]]

    async def test_with_the_switch_off_the_scratch_holds_the_menu_alone(self, builder: ContextBuilder) -> None:
        ac = await _menu_turn(_menu_engine(builder, turn_scratch=False))

        message = ac.messages[-1]
        [[_, menu]] = message[TURN_SCRATCH_PARTS_KEY]
        assert _MEMORY_HEADING.search(ac.messages[0]["content"])
        assert "scent" not in ac.metadata["window_parts"]
        assert _MEMORY_HEADING.match(ac.metadata["window_parts"]["memory"])
        assert "skill catalog" not in ac.messages[0]["content"]
        assert message[TURN_SCRATCH_KEY] == render_turn_scratch([menu])
        assert message["content"].endswith(message[TURN_SCRATCH_KEY])
        assert message[TURN_SCRATCH_PARTS_KEY] == [["scent", menu]]
        assert not _MEMORY_HEADING.search(_whole_prompt([message]))

    async def test_the_envelope_records_a_key_per_item_sent(self, builder: ContextBuilder) -> None:
        menu_keys = [recall_item_key("scent", line) for line in _MENU_LINES]
        memory_keys = [recall_item_key("memory", item) for item in ("- A", "- B")]

        ac = await _menu_turn(_menu_engine(builder, backend=_TwoHits()))
        noted = await _menu_turn(_menu_engine(builder, _Notes(), backend=_TwoHits()))

        assert ac.messages[-1][RECALLED_ITEMS_KEY] == [*menu_keys, *memory_keys]
        assert noted.messages[-1][RECALLED_ITEMS_KEY] == [
            *menu_keys,
            *memory_keys,
            recall_item_key("notes", _NOTES_TEXT),
        ]

    async def test_a_second_turn_scoped_builder_joins_after_memory(self, builder: ContextBuilder) -> None:
        ac = await _menu_turn(_menu_engine(builder, _Notes()))

        message = ac.messages[-1]
        scratch = message[TURN_SCRATCH_KEY]
        assert [source for source, _ in message[TURN_SCRATCH_PARTS_KEY]] == ["scent", "memory", "notes"]
        assert message[TURN_SCRATCH_PARTS_KEY][-1] == ["notes", _NOTES_TEXT]
        assert scratch.endswith(f"{_SEP}{_NOTES_TEXT}")
        assert _NOTES_TEXT not in ac.messages[0]["content"]


class TestTurnScratchOff:
    async def test_the_system_prompt_is_the_segments_in_the_new_order(self, builder: ContextBuilder) -> None:
        """Off means the pre-scratch layout, but in the normalised order:
        identity, bootstrap, active skills, memory."""
        ac = await _engine(builder, turn_scratch=False).assemble(
            "s", [], _budget(), turn=TurnContext(current_message="espresso")
        )

        ctx = AssemblyContext(
            session_key="s",
            current_message="espresso",
            media=None,
            channel=None,
            chat_id=None,
            session_messages=[],
            budget=_budget(),
        )
        expected = []
        for b in sorted(_builders(builder)[:4], key=lambda b: b.order):
            seg = await b.build(ctx)
            expected.append(seg.text if seg is not None else "")
        assert [b.name for b in sorted(_builders(builder)[:4], key=lambda b: b.order)] == [
            "identity",
            "bootstrap",
            "active_skills",
            "memory",
        ]
        # The recall fence carries a fresh nonce per render.
        nonce = re.compile(r"#[0-9a-f]{8}\b")
        assert nonce.sub("#N", ac.messages[0]["content"]) == nonce.sub("#N", _SEP.join(t for t in expected if t))
        assert TURN_SCRATCH_TAG not in _whole_prompt(ac.messages)
        assert ac.metadata["turn_scratch"] is False

    def test_the_factory_reads_the_switch(self, tmp_path: Path) -> None:
        from raven.config.raven import ContextCacheConfig, ContextConfig
        from raven.context_engine import build_context_engine

        class _Provider:
            def get_default_model(self) -> str:
                return "stub"

        def _build(turn_scratch: bool) -> ContextAssembler:
            return build_context_engine(
                workspace=tmp_path,
                builder=ContextBuilder(workspace=tmp_path),
                config=ContextConfig(cache=ContextCacheConfig(turn_scratch=turn_scratch)),
                provider=_Provider(),
                model="stub",
                context_window_tokens=100_000,
                get_tool_definitions=lambda: [],
            )

        assert _build(True)._turn_scratch is True
        assert _build(False)._turn_scratch is False


class TestStableHead:
    async def test_the_declared_head_is_the_three_stable_segments(self, builder: ContextBuilder) -> None:
        """With the scratch on and the history builder appending text, the head a
        provider may cache across turns is identity, bootstrap and active skills,
        separator included, and nothing that moves with the query."""
        ac = await _engine(builder, history_text="# Working State\n\nws").assemble(
            "s", [], _budget(), turn=TurnContext(current_message="espresso")
        )

        ctx = AssemblyContext(
            session_key="s",
            current_message="espresso",
            media=None,
            channel=None,
            chat_id=None,
            session_messages=[],
            budget=_budget(),
        )
        identity, bootstrap, _memory, active, _history = _builders(builder)
        head = _SEP.join([(await b.build(ctx)).text for b in (identity, bootstrap, active)])
        system = ac.messages[0]
        assert system[STABLE_PREFIX_KEY] == len(head) + len(_SEP)
        assert system["content"][: system[STABLE_PREFIX_KEY]] == head + _SEP
        assert system["content"][system[STABLE_PREFIX_KEY] :] == "# Working State\n\nws"


# ---------------------------------------------------------------------------
# The session write
# ---------------------------------------------------------------------------


def _loop_stub():
    from datetime import datetime

    from raven.agent.loop.main import AgentLoop

    loop = object.__new__(AgentLoop)
    loop._now_fn = lambda: datetime(2026, 10, 20, 12, 0)
    return loop


def _words(row: dict[str, Any]) -> str:
    """What a reader of the filed row sees as its words: the display and the sent body."""
    return json.dumps([row.get("content"), row.get(WIRE_CONTENT_FIELD)], ensure_ascii=False)


class TestTheSessionFilesTheScratchBesideTheWords:
    def _save(self, tmp_path: Path, messages: list[dict], **kw) -> tuple[list[dict], str]:
        from raven.agent.loop.main import AgentLoop
        from raven.session.manager import SessionManager

        manager = SessionManager(tmp_path)
        session = manager.get_or_create("cli:x")
        AgentLoop._save_turn(_loop_stub(), session, messages, 0, **kw)
        manager.save(session)
        return session.messages, manager.session_path("cli:x").read_text(encoding="utf-8")

    def test_both_shapes_file_the_words_and_the_scratch_apart(self, tmp_path: Path) -> None:
        plain = _envelope(f"{_RUNTIME}\n\nwhat did I say?")
        blocks = _envelope([{"type": "text", "text": _RUNTIME}, {"type": "text", "text": "and this?"}])

        stored, on_disk = self._save(tmp_path, [plain, blocks, {"role": "assistant", "content": "answer"}])

        assert f'"{TURN_SCRATCH_KEY}"' not in on_disk
        assert [m["content"] for m in stored] == ["what did I say?", [{"type": "text", "text": "and this?"}], "answer"]
        assert [m.get(TURN_SCRATCH_FIELD) for m in stored] == [_SCRATCH, _SCRATCH, None]
        for row in stored:
            assert TURN_SCRATCH_TAG not in _words(row)
            assert "recalled: espresso" not in _words(row)

    def test_the_inbound_original_path_records_the_words_sent(self, tmp_path: Path) -> None:
        stored, on_disk = self._save(
            tmp_path,
            [_envelope(f"{_RUNTIME}\n\nhello")],
            inbound_original="hello",
            received_at="2026-10-20T11:59:00",
        )

        assert f'"{TURN_SCRATCH_KEY}"' not in on_disk
        assert stored[0]["content"] == "hello"
        assert TURN_SCRATCH_TAG not in _words(stored[0])
        assert stored[0][TURN_SCRATCH_FIELD] == _SCRATCH

    def test_the_inbound_revert_takes_the_attachment_note_record_with_it(self, tmp_path: Path) -> None:
        """The revert files the user's own words; a mark whose text is gone would
        count files the next request never carried."""
        from raven.agent.window.parts import ATTACHMENT_NOTES_KEY

        note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
        message = _envelope(f"{_RUNTIME}\n\nlook at this\n\n{note}")
        message[ATTACHMENT_NOTES_KEY] = note

        stored, on_disk = self._save(tmp_path, [message], inbound_original="look at this")

        assert stored[0]["content"] == "look at this"
        assert ATTACHMENT_NOTES_KEY not in stored[0]
        assert ATTACHMENT_NOTES_KEY not in on_disk

    def test_a_block_list_keeps_the_note_record_with_the_notes(self, tmp_path: Path) -> None:
        """Blocks are not reverted to the inbound words, so the notes (and their
        record) stay: the request really carried them."""
        from raven.agent.window.parts import ATTACHMENT_NOTES_KEY

        note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
        content = [
            {"type": "text", "text": _RUNTIME},
            {"type": "text", "text": f"look at this\n\n{note}"},
        ]
        message = _envelope(content)
        message[ATTACHMENT_NOTES_KEY] = note

        stored, _ = self._save(tmp_path, [message], inbound_original="look at this")

        texts = _texts(stored[0]["content"])
        assert any(note in t for t in texts)
        assert stored[0].get(ATTACHMENT_NOTES_KEY) == note

    def test_a_block_list_inbound_drops_only_the_scratch_block(self, tmp_path: Path) -> None:
        content = [
            {"type": "text", "text": _RUNTIME},
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ]

        stored, _ = self._save(tmp_path, [_envelope(content)], inbound_original="look")

        assert TURN_SCRATCH_TAG not in _words(stored[0])
        assert "recalled: espresso" not in _words(stored[0])
        assert stored[0][TURN_SCRATCH_FIELD] == _SCRATCH
        texts = [b.get("text") for b in stored[0]["content"] if b.get("type") == "text"]
        assert "look" in texts

    def test_a_mid_turn_message_quoting_the_tag_is_filed_whole(self, tmp_path: Path) -> None:
        from raven.agent.loop._shared import _MID_TURN_USER_KEY

        stored, _ = self._save(
            tmp_path,
            [
                _envelope(f"{_RUNTIME}\n\nstart"),
                {"role": "assistant", "content": "working"},
                {"role": "user", "content": _PASTED, _MID_TURN_USER_KEY: True},
            ],
        )

        assert stored[0]["content"] == "start"
        assert stored[-1]["content"] == _PASTED

    def test_the_users_own_question_quoting_the_tag_is_filed_whole(self, tmp_path: Path) -> None:
        stored, _ = self._save(tmp_path, [_envelope(f"{_RUNTIME}\n\n{_PASTED}")])

        assert stored[0]["content"] == _PASTED

    async def test_the_slot_records_reach_the_session_only_as_fields(
        self, builder: ContextBuilder, tmp_path: Path
    ) -> None:
        ac = await _menu_turn(_menu_engine(builder))
        envelope = ac.messages[-1]
        assert envelope[TURN_SCRATCH_PARTS_KEY] and envelope[RECALLED_ITEMS_KEY]

        stored, on_disk = self._save(tmp_path / "sessions", [envelope, {"role": "assistant", "content": "answer"}])

        assert [m["content"] for m in stored] == [_MENU_QUESTION, "answer"]
        for row in stored:
            assert TURN_SCRATCH_PARTS_KEY not in row
            assert RECALLED_ITEMS_KEY not in row
            assert "skill catalog" not in _words(row)
        assert f'"{TURN_SCRATCH_PARTS_KEY}"' not in on_disk
        assert f'"{RECALLED_ITEMS_KEY}"' not in on_disk
        assert "skill catalog" in stored[0][TURN_SCRATCH_FIELD]
        assert stored[0][RECALLED_ITEMS_FIELD] == envelope[RECALLED_ITEMS_KEY]


# ---------------------------------------------------------------------------
# The attachment note record: written by the assembler, carried by the message
# ---------------------------------------------------------------------------


class TestTheAttachmentNoteRecord:
    def _save(self, tmp_path: Path, messages: list[dict], **kw) -> None:
        from raven.agent.loop.main import AgentLoop
        from raven.session.manager import SessionManager

        manager = SessionManager(tmp_path)
        session = manager.get_or_create("cli:x")
        AgentLoop._save_turn(_loop_stub(), session, messages, 0, **kw)
        manager.save(session)

    def _reload(self, tmp_path: Path) -> list[dict]:
        from raven.session.manager import SessionManager

        return SessionManager(tmp_path).get_or_create("cli:x").messages

    async def test_the_assembler_records_the_notes_it_appended(self, builder: ContextBuilder, tmp_path: Path) -> None:
        """The measure cuts the notes by this record, so the assembler must put
        it on the message it appended them to."""
        report = tmp_path / "report.pdf"
        report.write_bytes(b"%PDF-1.4 not really a pdf")
        note = f"[Attachment: report.pdf (path: {report})]"

        ac = await _engine(builder).assemble(
            "s", [], _budget(), turn=TurnContext(current_message="summarize this", media=[str(report)])
        )
        message = ac.messages[-1]

        assert message[ATTACHMENT_NOTES_KEY] == note
        assert note in message["content"]

    async def test_a_saved_string_message_reverts_the_note_and_drops_the_record(
        self, builder: ContextBuilder, tmp_path: Path
    ) -> None:
        """The string path files the user's own words, so the note is not in the
        stored message and its record must not outlive it."""
        report = tmp_path / "report.pdf"
        report.write_bytes(b"%PDF-1.4 not really a pdf")
        note = f"[Attachment: report.pdf (path: {report})]"
        ac = await _engine(builder).assemble(
            "s", [], _budget(), turn=TurnContext(current_message="look at this", media=[str(report)])
        )
        assert ac.messages[-1][ATTACHMENT_NOTES_KEY] == note

        self._save(tmp_path, [ac.messages[-1]], inbound_original="look at this")
        stored = self._reload(tmp_path)[0]
        parts = measure_parts([stored])

        assert stored["content"] == "look at this"
        assert ATTACHMENT_NOTES_KEY not in stored
        assert parts[FILES] == 0
        assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": "look at this"}])
        assert sum(parts.values()) == estimate_prompt_tokens([stored])

    async def test_a_saved_block_message_keeps_the_record_and_the_files(
        self, builder: ContextBuilder, tmp_path: Path
    ) -> None:
        """The block path keeps the notes it really carried, so a reloaded turn
        still counts them as files and takes them out of the conversation."""
        from PIL import Image

        picture = tmp_path / "cat.png"
        Image.new("RGB", (8, 8), "red").save(picture)
        report = tmp_path / "report.pdf"
        report.write_bytes(b"%PDF-1.4 not really a pdf")
        ac = await _engine(builder).assemble(
            "s", [], _budget(), turn=TurnContext(current_message="look at this", media=[str(report), str(picture)])
        )
        message = ac.messages[-1]
        record = message[ATTACHMENT_NOTES_KEY]
        assert isinstance(record, str) and record
        assert isinstance(message["content"], list)

        self._save(tmp_path, [message], inbound_original="look at this")
        stored = self._reload(tmp_path)[0]
        parts = measure_parts([stored])

        assert stored[ATTACHMENT_NOTES_KEY] == record
        assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": record}])
        assert parts[CONVERSATION] == estimate_prompt_tokens([_without_text(stored, record)])
        assert sum(parts.values()) == estimate_prompt_tokens([stored])


# ---------------------------------------------------------------------------
# Replay and the hook-facing question
# ---------------------------------------------------------------------------


class TestReplayIgnoresTheScratch:
    def _recorded(self, user_content: Any) -> dict[str, Any]:
        return {
            "model": "m",
            "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": user_content}],
            "tools": [],
        }

    def _live(self, message: dict) -> list[dict]:
        return [{"role": "system", "content": "sys"}, message]

    def test_a_string_message_matches_a_recording_without_the_scratch(self) -> None:
        from raven.trajectory.replay import compare_llm_request

        assert compare_llm_request(self._recorded("hi"), self._live(_envelope("hi")), [], "m") is None

    def test_a_block_list_message_matches_a_recording_without_the_scratch(self) -> None:
        from raven.trajectory.replay import compare_llm_request

        content = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
        assert compare_llm_request(self._recorded(content), self._live(_envelope(content)), [], "m") is None

    def test_a_recording_that_carried_other_recall_still_matches(self) -> None:
        """A recorded request went through the trace without the mark; its scratch
        is cut by the tag, and the live one by the mark."""
        from raven.trajectory.replay import compare_llm_request

        recorded = append_turn_scratch("hi", render_turn_scratch(["# Memory\n\nwhat the recording recalled"]))
        assert compare_llm_request(self._recorded(recorded), self._live(_envelope("hi")), [], "m") is None

    def test_a_pasted_tag_inside_the_envelope_still_counts(self) -> None:
        """The recorded twin is cut at its last tag, which is its own scratch, so
        what the user wrote around a pasted one is still compared."""
        from raven.trajectory.replay import compare_llm_request

        recorded = append_turn_scratch(_PASTED, render_turn_scratch(["# Memory\n\nold recall"]))
        assert compare_llm_request(self._recorded(recorded), self._live(_envelope(_PASTED)), [], "m") is None
        edited = _envelope(_PASTED.replace("what does that mean?", "why?"))
        assert compare_llm_request(self._recorded(recorded), self._live(edited), [], "m") is not None

    def test_a_different_question_still_diverges(self) -> None:
        from raven.trajectory.replay import compare_llm_request

        mismatch = compare_llm_request(self._recorded("hi"), self._live(_envelope("bye")), [], "m")
        assert mismatch is not None and mismatch.field == "messages[1]"

    def test_the_words_before_a_pasted_tag_are_still_compared(self) -> None:
        """Both sides of every user pair pass through the same tag cut, so a pasted
        tag takes what follows it out of the comparison, never what precedes it."""
        from raven.trajectory.replay import compare_llm_request

        live = self._live({"role": "user", "content": f"hi\n\n{TURN_SCRATCH_TAG} one"})
        mismatch = compare_llm_request(self._recorded(f"bye\n\n{TURN_SCRATCH_TAG} two"), live, [], "m")
        assert mismatch is not None and mismatch.field == "messages[1]"


def test_the_turn_question_leaves_the_scratch_out_and_keeps_a_pasted_tag() -> None:
    from raven.agent.loop._shared import turn_question

    assert turn_question([_envelope(f"{_RUNTIME}\n\nwhy?")]) == "why?"
    assert turn_question([_envelope([{"type": "text", "text": "why?"}])]) == "why?"
    assert turn_question([_envelope(f"{_RUNTIME}\n\n{_PASTED}")]) == _PASTED


# ---------------------------------------------------------------------------
# Cache breakpoints with the scratch in place
# ---------------------------------------------------------------------------


def _marks(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> int:
    def count(value: Any) -> int:
        if isinstance(value, dict):
            return ("cache_control" in value) + sum(count(v) for v in value.values())
        if isinstance(value, list):
            return sum(count(v) for v in value)
        return 0

    return count(messages) + count(tools or [])


_TOOLS = [{"type": "function", "function": {"name": "exec", "parameters": {}}}]


class TestCacheOptimizerBudget:
    async def test_at_most_four_breakpoints_on_the_first_and_second_iteration(self, builder: ContextBuilder) -> None:
        from raven.token_wise.cache_optimizer import CacheOptimizer

        optimizer = CacheOptimizer(supports_caching=lambda _model: True)
        history = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "sure"}]
        ac = await _engine(builder).assemble("s", history, _budget(), turn=TurnContext(current_message="espresso"))

        first, first_tools, _ = await optimizer.before_llm_call(list(ac.messages), _TOOLS, "m")
        assert _marks(first, first_tools) <= 4
        assert "cache_control" in str(first[0])

        second_in = [
            *ac.messages,
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "exec", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "name": "exec", "content": "ok"},
        ]
        second, second_tools, _ = await optimizer.before_llm_call(second_in, _TOOLS, "m")
        assert _marks(second, second_tools) <= 4
        assert second[0] == first[0]

    async def test_across_turns_the_replayed_envelope_reads_as_it_was_sent(self, builder: ContextBuilder) -> None:
        """Turn N+1 opens on turn N's filed history as the projection replays it.
        The tools and system marks read the same, and the envelope turn N sent
        comes back with its scratch, so the prefix turn N wrote runs through it."""
        from raven.agent.loop.main import AgentLoop
        from raven.session.manager import Session
        from raven.token_wise.cache_optimizer import CacheOptimizer

        optimizer = CacheOptimizer(supports_caching=lambda _model: True)
        eng = _engine(builder)
        history = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "sure"}]
        one = await eng.assemble("s", history, _budget(), turn=TurnContext(current_message="one"))
        session = Session(key="cli:x")
        AgentLoop._save_turn(_loop_stub(), session, [one.messages[-1], {"role": "assistant", "content": "ok"}], 0)
        replayed = HistoryTrimmer.history_from_ids(session.messages, list(range(len(session.messages))))
        two = await eng.assemble("s", [*history, *replayed], _budget(), turn=TurnContext(current_message="two"))

        sent_one, tools_one, _ = await optimizer.before_llm_call(list(one.messages), _TOOLS, "m")
        sent_two, tools_two, _ = await optimizer.before_llm_call(list(two.messages), _TOOLS, "m")

        assert tools_one == tools_two
        assert sent_one[0] == sent_two[0]
        assert _whole_prompt([sent_one[-1]]) == _whole_prompt([sent_two[-3]])
        assert TURN_SCRATCH_TAG in _whole_prompt([sent_two[-3]])


# ---------------------------------------------------------------------------
# The loop paths that copy or re-file the envelope
# ---------------------------------------------------------------------------


class _ScriptedProvider(LLMProvider):
    """Answers from a script and keeps each request's messages."""

    def __init__(self, script: list[Any] | None = None) -> None:
        super().__init__(api_key="test")
        self.requests: list[list[dict]] = []
        self._script = list(script or [])

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **_kw):
        self.requests.append(json.loads(json.dumps(messages, default=str)))
        step = self._script.pop(0) if self._script else LLMResponse(content="ok", finish_reason="stop")
        if isinstance(step, BaseException):
            raise step
        return step

    def get_default_model(self) -> str:
        return "stub"


def _tool_call() -> LLMResponse:
    return LLMResponse(
        content="", tool_calls=[ToolCallRequest(id="t1", name="faketool", arguments={})], finish_reason="tool_calls"
    )


def _agent(workspace: Path, *, turn_scratch: bool = True, script: list[Any] | None = None, hooks=(), backend=None):
    from raven.agent.loop import AgentLoop
    from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
    from raven.config.raven import CheckpointConfig, ContextCacheConfig, ContextConfig, RuntimeConfig
    from raven.contracts.tool import Tool

    class _FakeTool(Tool):
        @property
        def name(self) -> str:
            return "faketool"

        @property
        def description(self) -> str:
            return "fake"

        @property
        def parameters(self) -> dict:
            return {"type": "object", "properties": {}, "required": []}

        async def execute(self, **kwargs) -> str:
            return "tool-ran"

    agent = AgentLoop(
        provider=_ScriptedProvider(script),
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=6),
        host=HostWiring(hooks=list(hooks)),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(
            backend=backend or _EchoBackend(),
            context_config=ContextConfig(cache=ContextCacheConfig(turn_scratch=turn_scratch)),
            runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never")),
        ),
    )

    async def _noop(**_kw) -> None:
        return None

    agent._start_executor = _noop
    agent._connect_mcp = _noop
    agent.tools.register(_FakeTool())
    return agent


def _request(text: str):
    from raven.spine.message import ChatType, Source
    from raven.spine.turn import Origin, TurnRequest

    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="mock", chat_id="c1", sender_id="user", chat_type=ChatType.DM),
        text=text,
    )


def _on_disk(agent) -> str:
    return agent.sessions.session_path("mock:c1").read_text(encoding="utf-8")


def _assert_clean(text: str) -> None:
    """Nothing recalled, and no record of it, under any spelling."""
    assert TURN_SCRATCH_TAG not in text
    assert "turn_scratch" not in text
    assert "recalled_items" not in text
    assert "RECALL<" not in text


def _assert_filed_apart(on_disk: str) -> list[dict[str, Any]]:
    """The session file keeps the recall only in the fields beside the words.

    No row's words carry it and no live key reaches the file. Returns the rows
    that filed a scratch.
    """
    rows = [row for line in on_disk.splitlines() if line.strip() and (row := json.loads(line)).get("role")]
    assert rows
    for row in rows:
        assert TURN_SCRATCH_TAG not in _words(row)
        assert "RECALL<" not in _words(row)
    for key in (TURN_SCRATCH_KEY, TURN_SCRATCH_PARTS_KEY, RECALLED_ITEMS_KEY):
        assert f'"{key}"' not in on_disk
    return [row for row in rows if row.get(TURN_SCRATCH_FIELD)]


async def _collect(_event) -> None:
    return None


class TestTheLoopFilesTheScratchBesideTheWords:
    async def test_two_turns_share_a_system_prompt_and_the_first_replays_as_sent(self, tmp_path: Path) -> None:
        backend = _EchoBackend()
        agent = _agent(tmp_path, backend=backend)

        await agent._process_message(_request("first question about espresso"))
        await agent._process_message(_request("second question about tea"))

        first, second = agent.provider.requests[0], agent.provider.requests[-1]
        assert len(agent.provider.requests) == 2
        assert first[0]["role"] == "system"
        assert first[0] == second[0]
        for request, query in ((first, "espresso"), (second, "tea")):
            assert not _MEMORY_HEADING.search(_whole_prompt(request[:1]))
            tail = _whole_prompt(request[-1:])
            assert len(_MEMORY_HEADING.findall(tail)) == 1
            assert query in tail[tail.index(TURN_SCRATCH_TAG) :]
        assert "RECALL<" not in _whole_prompt(first[:-1])
        [replayed] = [m for m in second[1:-1] if m.get("role") == "user"]
        assert _whole_prompt([replayed]) == _whole_prompt(first[-1:])

        await agent.drain_backend_stores(timeout=5.0)
        filed = _assert_filed_apart(_on_disk(agent))
        assert ["espresso" in row[TURN_SCRATCH_FIELD] for row in filed] == [True, False]
        assert "first question about espresso" in _on_disk(agent)
        assert backend.stored, "the backend was handed the turns"
        _assert_clean(json.dumps(backend.stored, ensure_ascii=False))

    async def test_the_after_turn_pipeline_receives_no_recall(self, tmp_path: Path, monkeypatch) -> None:
        """What ``harness.memory.after_turn`` is handed must not carry the recalled
        text, neither in the envelope's content nor in the records beside it."""
        agent = _agent(tmp_path)
        received: list[dict[str, Any]] = []
        real = agent.harness.memory.after_turn

        async def recording(session_key: str, outcome: dict[str, Any]) -> None:
            received.append(outcome)
            await real(session_key, outcome)

        monkeypatch.setattr(agent.harness.memory, "after_turn", recording)

        await agent._process_message(_request("question about espresso"))

        assert TURN_SCRATCH_TAG in _whole_prompt(agent.provider.requests[0][-1:]), "the turn sent a scratch"
        [outcome] = received
        messages = outcome["messages"]
        assert any(m.get("role") == "user" for m in messages)
        for message in messages:
            assert TURN_SCRATCH_KEY not in message
            assert TURN_SCRATCH_PARTS_KEY not in message
            assert RECALLED_ITEMS_KEY not in message
        payload = json.dumps(messages, ensure_ascii=False, default=str)
        assert TURN_SCRATCH_TAG not in payload
        assert "RECALL<" not in payload

    async def test_a_mid_turn_inject_is_filed_whole_beside_a_clean_envelope(self, tmp_path: Path) -> None:
        agent = _agent(tmp_path, script=[_tool_call(), LLMResponse(content="done", finish_reason="stop")])
        drains = [[], [_request(_PASTED)]]

        def _drain() -> list:
            return drains.pop(0) if drains else []

        await agent.run_turn(_request("start the job"), _collect, _drain, stream=False)

        second = agent.provider.requests[1]
        assert any(_PASTED in t for m in second if m.get("role") == "user" for t in _texts(m.get("content")))
        on_disk = _on_disk(agent)
        assert f'"{TURN_SCRATCH_KEY}"' not in on_disk
        users = [
            json.loads(line) for line in on_disk.splitlines() if '"role": "user"' in line or '"role":"user"' in line
        ]
        contents = [u.get("content") for u in users]
        assert "start the job" in contents
        assert any(isinstance(c, str) and c.endswith(_PASTED) for c in contents), contents
        assert all("RECALL<" not in _words(u) for u in users)
        assert ["RECALL<" in u.get(TURN_SCRATCH_FIELD, "") for u in users] == [True, False]

    async def test_a_broken_turn_files_its_work_beside_the_scratch(self, tmp_path: Path) -> None:
        import asyncio

        agent = _agent(tmp_path, script=[_tool_call(), asyncio.CancelledError()])

        with pytest.raises(asyncio.CancelledError):
            await agent._process_message(_request("do the thing"))

        on_disk = _on_disk(agent)
        [filed] = _assert_filed_apart(on_disk)
        assert "RECALL<" in filed[TURN_SCRATCH_FIELD]
        assert "do the thing" in on_disk
        assert "tool-ran" in on_disk

    async def test_a_rerun_opens_on_the_marked_envelope_and_files_it_once(self, tmp_path: Path) -> None:
        from raven.agent.loop import TURN_BUDGETS_KEY
        from raven.contracts.loop_hooks import AgentHook, HookDecision

        class _Budgeted(AgentHook):
            @property
            def name(self) -> str:
                return "Budgeted"

            async def before_user_inbound(self, ctx) -> HookDecision:
                ctx.metadata[TURN_BUDGETS_KEY] = {"dead_end_retries": 1}
                return HookDecision()

        dead = [LLMResponse(content="", finish_reason="stop")] * 3
        agent = _agent(
            tmp_path, script=[*dead, LLMResponse(content="Alice won.", finish_reason="stop")], hooks=[_Budgeted()]
        )

        out = await agent._process_message(_request("who won?"))

        assert out[0] == "Alice won."
        opening, rerun = agent.provider.requests[0], agent.provider.requests[3]
        assert rerun[-1]["content"] == opening[-1]["content"]
        assert _whole_prompt(rerun[-1:]).count(TURN_SCRATCH_TAG) == 1
        [filed] = _assert_filed_apart(_on_disk(agent))
        assert _whole_prompt(opening[-1:]).endswith(filed[TURN_SCRATCH_FIELD])

    async def test_turn_scratch_off_keeps_memory_in_system(self, tmp_path: Path) -> None:
        agent = _agent(tmp_path, turn_scratch=False)

        await agent._process_message(_request("question about espresso"))

        request = agent.provider.requests[0]
        assert _MEMORY_HEADING.search(request[0]["content"])
        assert TURN_SCRATCH_TAG not in _whole_prompt(request)


# ---------------------------------------------------------------------------
# A filed turn replays as it was sent
# ---------------------------------------------------------------------------


_FIXED_LINES = ("- local/a: first", "- hub/b: second")
_FIXED_ITEMS = ("- A", "- B")
_SLOT_RECORDS = (TURN_SCRATCH_KEY, TURN_SCRATCH_PARTS_KEY, RECALLED_ITEMS_KEY)


class _FixedMenu:
    """A scent menu that shows the same two lines for every question."""

    async def build(self, message: str, session_messages: list[dict[str, Any]]) -> ScentResult:
        return ScentResult(
            text="\n".join(["Possibly relevant skills:", *_FIXED_LINES]),
            skill_ids=["local/a", "hub/b"],
            lines=_FIXED_LINES,
        )


def _memory_text(items: tuple[str, ...]) -> str:
    return "# Memory\n\n" + "\n".join(items) if items else ""


class _FixedMemory:
    """A turn-scoped memory builder that recalls the same two items for every question."""

    name, order, needs_prefix, stable = "memory", 4, False, False

    async def build(self, ctx: AssemblyContext) -> Segment:
        return Segment(text=_memory_text(_FIXED_ITEMS), items=_FIXED_ITEMS, render=_memory_text)


class TestFiledTurnReplaysAsSent:
    """A turn assembled, filed by the real save and projected back by the real
    history projection: the copy a later turn sends is the message this one sent."""

    @staticmethod
    async def _sent(question: str = "q", *extra: Any, **turn: Any) -> dict[str, Any]:
        engine = ContextAssembler(
            [_FixedMemory(), *extra], lambda: [], scent=_FixedMenu(), now_fn=lambda: datetime(2026, 12, 1, 9, 0)
        )
        ac = await engine.assemble(
            "cli:x", [], _budget(), turn=TurnContext(current_message=question, channel="cli", chat_id="x", **turn)
        )
        return ac.messages[-1]

    @staticmethod
    def _file(tmp_path: Path, sent: dict[str, Any], **kw: Any) -> tuple[list[dict[str, Any]], str]:
        """The turn's rows as a reload reads them back from disk, and the file itself."""
        from raven.agent.loop.main import AgentLoop
        from raven.session.manager import SessionManager

        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        AgentLoop._save_turn(_loop_stub(), session, [sent, {"role": "assistant", "content": "answer"}], 0, **kw)
        manager.save(session)
        on_disk = manager.session_path("cli:x").read_text(encoding="utf-8")
        return SessionManager(tmp_path / "sessions").get_or_create("cli:x").messages, on_disk

    def _replayed(self, tmp_path: Path, sent: dict[str, Any], **kw: Any) -> dict[str, Any]:
        stored, _ = self._file(tmp_path, sent, **kw)
        return HistoryTrimmer.history_from_ids(stored, list(range(len(stored))))[0]

    async def test_a_string_question_replays_identically(self, tmp_path: Path) -> None:
        sent = await self._sent()
        assert sent["content"].endswith(sent[TURN_SCRATCH_KEY])
        wire = json.dumps(sent["content"])

        row = self._replayed(tmp_path, sent, inbound_original="q")

        assert json.dumps(row["content"]) == wire

    async def test_a_hook_note_after_the_scratch_replays_in_place(self, tmp_path: Path) -> None:
        from raven.agent.loop._shared import append_hook_note

        sent = await self._sent()
        assert append_hook_note([sent], "[hook note]")
        assert sent["content"].endswith(f"{sent[TURN_SCRATCH_KEY]}\n\n[hook note]")
        wire = json.dumps(sent["content"])

        stored, _ = self._file(tmp_path, sent, inbound_original="q")
        row = HistoryTrimmer.history_from_ids(stored, [0, 1])[0]

        assert stored[0][TURN_SCRATCH_TAIL_FIELD] == len("\n\n[hook note]")
        assert json.dumps(row["content"]) == wire

    async def test_a_block_list_question_replays_identically(self, tmp_path: Path) -> None:
        from PIL import Image

        picture = tmp_path / "p.png"
        Image.new("RGB", (8, 8), "red").save(picture)
        sent = await self._sent("q", media=[str(picture)], can_see_images=True)
        assert isinstance(sent["content"], list)
        assert sent["content"][-1] == {"type": "text", "text": sent[TURN_SCRATCH_KEY]}
        wire = json.dumps(sent["content"])
        assert "data:image/" in wire

        stored, _ = self._file(tmp_path, sent, inbound_original="q")
        row = HistoryTrimmer.history_from_ids(stored, [0, 1], can_see_images=True)[0]

        assert "data:image/" not in _words(stored[0])
        assert json.dumps(row["content"]) == wire

    async def test_a_recovery_notice_in_front_keeps_the_replay_identical(self, tmp_path: Path) -> None:
        from raven.agent.loop.main import AgentLoop

        sent = await self._sent()
        loop = _loop_stub()
        loop._pending_recovery = {"cli:x": {"files": ["a.py"], "checkpoint_id": "c1"}}
        AgentLoop._inject_recovery_block(loop, "cli:x", [sent])
        assert sent["content"].startswith("[Recovery")
        wire = json.dumps(sent["content"])

        stored, _ = self._file(tmp_path, sent, inbound_original="q")
        row = HistoryTrimmer.history_from_ids(stored, [0, 1])[0]

        assert stored[0]["content"] == "q"
        assert stored[0][TURN_SCRATCH_FIELD] == sent[TURN_SCRATCH_KEY]
        assert TURN_SCRATCH_TAIL_FIELD not in stored[0]
        assert json.dumps(row["content"]) == wire

    async def test_a_hook_rewritten_inbound_replays_identically(self, tmp_path: Path) -> None:
        sent = await self._sent("[memo a hook prepended]\n\nq")
        wire = json.dumps(sent["content"])

        stored, _ = self._file(tmp_path, sent, inbound_original="q")
        row = HistoryTrimmer.history_from_ids(stored, [0, 1])[0]

        assert stored[0]["content"] == "q"
        assert json.dumps(row["content"]) == wire

    async def test_a_second_turn_scoped_builder_replays_identically(self, tmp_path: Path) -> None:
        sent = await self._sent("q", _Notes())
        assert [source for source, _ in sent[TURN_SCRATCH_PARTS_KEY]] == ["scent", "memory", "notes"]
        wire = json.dumps(sent["content"])

        row = self._replayed(tmp_path, sent, inbound_original="q")

        assert json.dumps(row["content"]) == wire
        assert row[TURN_SCRATCH_PARTS_KEY] == sent[TURN_SCRATCH_PARTS_KEY]

    async def test_the_save_files_the_scratch_beside_the_words(self, tmp_path: Path) -> None:
        sent = await self._sent()

        stored, on_disk = self._file(tmp_path, sent, inbound_original="q")
        row = stored[0]

        assert row["content"] == "q"
        assert row[TURN_SCRATCH_FIELD] == sent[TURN_SCRATCH_KEY]
        assert TURN_SCRATCH_TAIL_FIELD not in row
        assert [source for source, _ in row[TURN_SCRATCH_PARTS_FIELD]] == ["scent", "memory"]
        assert row[TURN_SCRATCH_PARTS_FIELD] == [[source, len(text)] for source, text in sent[TURN_SCRATCH_PARTS_KEY]]
        assert row[RECALLED_ITEMS_FIELD] == sent[RECALLED_ITEMS_KEY]
        assert [key for key in row if key.startswith("_")] == []
        for key in (*_SLOT_RECORDS, RUNTIME_CONTEXT_KEY):
            assert f'"{key}"' not in on_disk

    async def test_projection_marks_rebuilt_rows_and_transports_drop_the_marks(self, tmp_path: Path) -> None:
        sent = await self._sent()
        stored, _ = self._file(tmp_path, sent, inbound_original="q")

        question, answer = HistoryTrimmer.history_from_ids(stored, [0, 1])

        assert question[TURN_SCRATCH_KEY] == sent[TURN_SCRATCH_KEY]
        assert question[TURN_SCRATCH_PARTS_KEY] == sent[TURN_SCRATCH_PARTS_KEY]
        assert question[RECALLED_ITEMS_KEY] == sent[RECALLED_ITEMS_KEY]
        assert RUNTIME_CONTEXT_KEY not in question
        assert strip_turn_scratch(question) == with_runtime_context(sent[RUNTIME_CONTEXT_KEY], "q")
        assert answer == {"role": "assistant", "content": "answer"}
        [wire] = LiteLLMProvider._sanitize_messages([question])
        assert wire["content"] == question["content"]
        assert not set(_SLOT_RECORDS) & set(wire)

    async def test_the_in_turn_summary_transcript_reads_no_recall(self, tmp_path: Path) -> None:
        """The head summary is a new request, not a cached prefix: a replayed
        row's scratch stays out of what the summarizer is asked to restate."""
        from raven.agent.window import compaction

        sent = await self._sent()
        stored, _ = self._file(tmp_path, sent, inbound_original="q")
        projected = HistoryTrimmer.history_from_ids(stored, [0, 1])
        assert TURN_SCRATCH_TAG in projected[0]["content"]

        transcript = compaction.render_transcript(projected)

        assert TURN_SCRATCH_TAG not in transcript
        assert _FIXED_LINES[0] not in transcript
        assert _FIXED_ITEMS[0] not in transcript
        assert transcript == f"[user] {with_runtime_context(sent[RUNTIME_CONTEXT_KEY], 'q')}\n\n[assistant] answer"

    async def test_the_after_turn_store_receives_no_recall(self, tmp_path: Path, monkeypatch) -> None:
        backend = _EchoBackend()
        agent = _agent(tmp_path, backend=backend)
        monkeypatch.setattr(agent.context_engine, "_scent", _FixedMenu())

        await agent._process_message(_request("question about espresso"))
        await agent.drain_backend_stores(timeout=5.0)

        sent = _whole_prompt(agent.provider.requests[0][-1:])
        assert TURN_SCRATCH_TAG in sent and _FIXED_LINES[0] in sent and "RECALL<" in sent, "the turn recalled"
        [filed] = _assert_filed_apart(_on_disk(agent))
        assert _FIXED_LINES[0] in filed[TURN_SCRATCH_FIELD], "the session filed what was recalled"
        stored = [message for payload in backend.stored for message in payload]
        questions = [message for message in stored if message.get("role") == "user"]
        assert questions, "the store was handed the turn's question"
        for message in questions:
            assert "question about espresso" in json.dumps(message.get("content"))
            assert not {TURN_SCRATCH_FIELD, TURN_SCRATCH_TAIL_FIELD, TURN_SCRATCH_PARTS_FIELD} & set(message)
            assert RECALLED_ITEMS_FIELD not in message
        payload = json.dumps(stored, ensure_ascii=False)
        _assert_clean(payload)
        assert _FIXED_LINES[0] not in payload


_SLOT_SCRATCH = render_turn_scratch(["menu text", "# Memory\n\nm"])
_HOOK_NOTE = {"type": "text", "text": "[hook note]"}


class TestSlotPrimitives:
    def test_the_tag_says_earlier_recall_still_applies(self) -> None:
        assert TURN_SCRATCH_TAG == (
            "[Turn Scratch \u2014 recalled for the turn it was asked in; "
            "what earlier turns recalled still applies and is not repeated]"
        )
        assert render_turn_scratch(["a"]).startswith(TURN_SCRATCH_TAG + "\n\n")

    def test_item_keys_are_sixteen_hex_and_namespaced(self) -> None:
        assert len(recall_item_key("memory", "x")) == 16
        assert recall_item_key("memory", "x") != recall_item_key("scent", "x")
        assert recall_item_key("memory", "x") != recall_item_key("memory", "y")

    def test_told_items_reads_only_the_key(self) -> None:
        rows = [
            {"role": "user", "content": "a", RECALLED_ITEMS_KEY: ["k1"]},
            {"role": "user", "content": f"q\n\n{_SLOT_SCRATCH}"},
            {"role": "assistant", "content": "b", RECALLED_ITEMS_KEY: ["k2"]},
        ]
        assert told_items(rows) == frozenset({"k1"})

    @pytest.mark.parametrize(
        "content",
        [
            "q\n\n{S}",
            "q\n\n{S}\n\n[hook note]",
            [{"type": "text", "text": "q"}, {"type": "text", "text": "{S}"}],
            [{"type": "text", "text": "q"}, {"type": "text", "text": "{S}"}, _HOOK_NOTE],
        ],
    )
    def test_cut_tail_insert_round_trip(self, content: Any) -> None:
        if isinstance(content, str):
            content = content.replace("{S}", _SLOT_SCRATCH)
        else:
            content = [{**b, "text": _SLOT_SCRATCH} if b["text"] == "{S}" else b for b in content]
        cut = cut_turn_scratch(content, _SLOT_SCRATCH)
        tail = turn_scratch_tail(content, _SLOT_SCRATCH)
        assert insert_turn_scratch(cut, _SLOT_SCRATCH, tail) == content

    def test_split_rebuilds_the_parts(self) -> None:
        lengths = [["scent", len("menu text")], ["memory", len("# Memory\n\nm")]]
        assert split_turn_scratch(_SLOT_SCRATCH, lengths) == [
            ["scent", "menu text"],
            ["memory", "# Memory\n\nm"],
        ]
        assert split_turn_scratch(_SLOT_SCRATCH, [["scent", 9], ["memory", 3]]) == []

    def test_split_rebuilds_a_legacy_tagged_scratch(self) -> None:
        scratch = f"{LEGACY_TURN_SCRATCH_TAGS[0]}\n\nmenu text\n\n---\n\n# Memory\n\nm"
        lengths = [["scent", len("menu text")], ["memory", len("# Memory\n\nm")]]
        assert split_turn_scratch(scratch, lengths) == [["scent", "menu text"], ["memory", "# Memory\n\nm"]]

    def test_the_display_price_ignores_a_filed_scratch(self) -> None:
        from raven.agent.loop.turn_path import _display_tokens

        plain = {"role": "user", "content": "q"}
        filed = {**plain, TURN_SCRATCH_FIELD: render_turn_scratch(["# Memory\n\n" + "word " * 200])}
        assert _display_tokens(filed) == _display_tokens(plain)

    def test_the_tag_cut_knows_the_legacy_tag(self) -> None:
        content = "q\n\n" + LEGACY_TURN_SCRATCH_TAGS[0] + "\n\nold"
        assert strip_turn_scratch_by_tag(content) == "q"


# ---------------------------------------------------------------------------
# Dedup against the replayed history
# ---------------------------------------------------------------------------


_NONCE = re.compile(r"#[0-9a-f]{8}\b")


def _skills(*ids: str) -> ScentResult:
    """A hand-built menu with one line per skill id."""
    lines = tuple(f"- {sid}: the {sid} skill" for sid in ids)
    return ScentResult(
        text="\n".join(["Possibly relevant skills:", *lines]), skill_ids=list(ids), lines=lines, query="q"
    )


def _line_key(sid: str) -> str:
    return recall_item_key("scent", f"- {sid}: the {sid} skill")


def _memory_key(item: str) -> str:
    return recall_item_key("memory", item)


def _told(*keys: str) -> list[dict[str, Any]]:
    """An earlier turn whose question carried ``keys``."""
    return [
        {"role": "user", "content": "earlier", RECALLED_ITEMS_KEY: list(keys)},
        {"role": "assistant", "content": "earlier answer"},
    ]


class _GivenMenu:
    """A scent menu that shows the given result, or the one keyed by the question."""

    def __init__(self, menu: ScentResult | dict[str, ScentResult]) -> None:
        self._menu = menu

    async def build(self, message: str, session_messages: list[dict[str, Any]]) -> ScentResult:
        return self._menu[message] if isinstance(self._menu, dict) else self._menu


class _Recalls:
    """A turn-scoped memory builder that recalls the given items, or the ones keyed by the question."""

    name, order, needs_prefix, stable = "memory", 4, False, False

    def __init__(self, *items: str, by_question: dict[str, tuple[str, ...]] | None = None) -> None:
        self._items = items
        self._by_question = by_question

    async def build(self, ctx: AssemblyContext) -> Segment:
        items = self._by_question[ctx.current_message] if self._by_question else self._items
        return Segment(text=_memory_text(items), items=items, render=_memory_text)


class _GivenHistory:
    """A history builder that replays the given rows and keeps the message phase B was budgeted with."""

    name, order, needs_prefix = "history", 6, True

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.budgeted: dict[str, Any] | None = None

    async def build(self, ctx: AssemblyContext) -> Segment:
        assert ctx.prefix is not None
        self.budgeted = ctx.prefix.user_message
        return Segment(history=list(self._rows))


async def _dedup_turn(
    history: Any,
    *builders: Any,
    menu: ScentResult | None = None,
    session: list[dict[str, Any]] | None = None,
    question: str = "q",
    **kw: Any,
) -> Any:
    engine = ContextAssembler(
        [*builders, history], lambda: [], scent=_GivenMenu(menu) if menu is not None else None, **kw
    )
    turn = TurnContext(current_message=question, channel="cli", chat_id="x")
    return await engine.assemble("cli:x", session or [], _budget(), turn=turn)


def _sent_with(message: dict[str, Any], *parts: str) -> Any:
    """What ``message`` sends for the question ``q`` when its scratch holds ``parts``."""
    return f"{with_runtime_context(message[RUNTIME_CONTEXT_KEY], 'q')}\n\n{render_turn_scratch(list(parts))}"


class _BrokenRender:
    """A turn-scoped builder whose ``render`` raises, so it cannot drop a told item."""

    name, order, needs_prefix, stable = "broken", 5, False, False

    def __init__(self, render: Any) -> None:
        self._render = render

    async def build(self, ctx: AssemblyContext) -> Segment:
        items = ("- A", "- B")
        return Segment(text="\n".join(items), items=items, render=self._render)


def _raise(_items: tuple[str, ...]) -> str:
    raise RuntimeError("render failed")


class TestRecallDedup:
    """Phase B is budgeted with the whole slot; the envelope then sends, and
    records, only the items the replayed history does not already carry."""

    async def test_an_item_already_in_the_history_is_not_sent_again(self) -> None:
        ac = await _dedup_turn(_GivenHistory(_told(_memory_key("- A"))), _Recalls("- A", "- B"))

        message = ac.messages[-1]
        kept = _memory_text(("- B",))
        assert message[TURN_SCRATCH_PARTS_KEY] == [["memory", kept]]
        assert message[TURN_SCRATCH_KEY] == render_turn_scratch([kept])
        assert message["content"] == _sent_with(message, kept)
        assert message[RECALLED_ITEMS_KEY] == [_memory_key("- B")]
        assert "window_parts" not in ac.metadata

    @pytest.mark.parametrize("render", [_raise, lambda items: 42], ids=["raises", "non_str"])
    async def test_a_failing_render_sends_the_part_whole(self, render: Any) -> None:
        keys = [recall_item_key("broken", item) for item in ("- A", "- B")]

        ac = await _dedup_turn(_GivenHistory(_told(keys[0])), _BrokenRender(render))

        message = ac.messages[-1]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["broken", "- A\n- B"]]
        assert message[RECALLED_ITEMS_KEY] == keys
        assert ac.metadata["degraded_segments"] == ["broken"]

    async def test_nothing_new_sends_no_scratch(self) -> None:
        told = _told(_memory_key("- A"), _memory_key("- B"), _line_key("a"))

        ac = await _dedup_turn(_GivenHistory(told), _Recalls("- A", "- B"), menu=_skills("a"))

        message = ac.messages[-1]
        assert message["content"] == with_runtime_context(message[RUNTIME_CONTEXT_KEY], "q")
        assert TURN_SCRATCH_TAG not in message["content"]
        assert not set(_SLOT_RECORDS) & set(message)
        assert ac.metadata["turn_scratch"] is False
        assert "injected_skill_ids" not in ac.metadata
        assert "window_parts" not in ac.metadata

    async def test_a_changed_text_is_sent(self) -> None:
        ac = await _dedup_turn(_GivenHistory(_told(_memory_key("- port 8471"))), _Recalls("- port 8472"))

        message = ac.messages[-1]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["memory", _memory_text(("- port 8472",))]]
        assert message[RECALLED_ITEMS_KEY] == [_memory_key("- port 8472")]

    async def test_a_compacted_turn_is_recalled_again(self) -> None:
        """The session still holds the row that carried A; the history this turn
        replays does not, so the model is not holding A and is told it again."""
        summary = [
            {"role": "user", "content": "[summary of the earlier turns]"},
            {"role": "assistant", "content": "noted"},
        ]

        ac = await _dedup_turn(
            _GivenHistory(summary), _Recalls("- A", "- B"), session=[*_told(_memory_key("- A")), *summary]
        )

        message = ac.messages[-1]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["memory", _memory_text(("- A", "- B"))]]
        assert message[RECALLED_ITEMS_KEY] == [_memory_key("- A"), _memory_key("- B")]

    async def test_menu_lines_already_shown_are_dropped_and_ids_follow(self) -> None:
        menu = _skills("a", "b")

        ac = await _dedup_turn(_GivenHistory(_told(_line_key("a"))), menu=menu)

        message = ac.messages[-1]
        [[source, text]] = message[TURN_SCRATCH_PARTS_KEY]
        assert source == "scent"
        assert _NONCE.sub("#N", text) == _NONCE.sub("#N", menu.keep((menu.lines[1],)).text)
        assert menu.lines[0] not in text
        assert message[TURN_SCRATCH_KEY] == render_turn_scratch([text])
        assert message[RECALLED_ITEMS_KEY] == [_line_key("b")]
        assert ac.metadata["injected_skill_ids"] == ["b"]
        assert "window_parts" not in ac.metadata

    async def test_a_part_without_items_dedups_whole(self) -> None:
        told = await _dedup_turn(_GivenHistory(_told(recall_item_key("notes", _NOTES_TEXT))), _Recalls("- A"), _Notes())
        changed = await _dedup_turn(
            _GivenHistory(_told(recall_item_key("notes", "# Notes\n\nan older note"))), _Recalls("- A"), _Notes()
        )

        memory = _memory_text(("- A",))
        assert told.messages[-1][TURN_SCRATCH_PARTS_KEY] == [["memory", memory]]
        assert told.messages[-1][RECALLED_ITEMS_KEY] == [_memory_key("- A")]
        assert "window_parts" not in told.metadata
        assert changed.messages[-1][TURN_SCRATCH_PARTS_KEY] == [["memory", memory], ["notes", _NOTES_TEXT]]
        assert changed.messages[-1][RECALLED_ITEMS_KEY] == [_memory_key("- A"), recall_item_key("notes", _NOTES_TEXT)]

    async def test_a_menu_without_lines_is_one_item(self) -> None:
        menu = ScentResult(text="menu line one\n\nmenu line two", skill_ids=["local/deck"])

        sent = await _dedup_turn(_GivenHistory([]), menu=menu)
        told = await _dedup_turn(_GivenHistory(_told(recall_item_key("scent", menu.text))), menu=menu)

        assert sent.messages[-1][TURN_SCRATCH_PARTS_KEY] == [["scent", menu.text]]
        assert sent.messages[-1][RECALLED_ITEMS_KEY] == [recall_item_key("scent", menu.text)]
        assert sent.metadata["injected_skill_ids"] == ["local/deck"]
        assert not set(_SLOT_RECORDS) & set(told.messages[-1])
        assert "injected_skill_ids" not in told.metadata

    async def test_the_budget_ceiling_holds_the_full_slot(self) -> None:
        history = _GivenHistory(_told(_memory_key("- A")))

        ac = await _dedup_turn(history, _Recalls("- A", "- B"))

        assert history.budgeted is not None
        whole = _memory_text(("- A", "- B"))
        assert history.budgeted[TURN_SCRATCH_PARTS_KEY] == [["memory", whole]]
        assert history.budgeted["content"] == _sent_with(history.budgeted, whole)
        assert ac.messages[-1][TURN_SCRATCH_PARTS_KEY] == [["memory", _memory_text(("- B",))]]
        assert ac.messages[-1]["content"] == _sent_with(ac.messages[-1], _memory_text(("- B",)))

    async def test_with_the_switch_off_only_the_menu_is_recorded(self) -> None:
        """Memory in the system prompt is rebuilt every turn and never counts as
        recalled; the menu still rides the slot and is the only thing recorded."""
        menu = _skills("a")

        ac = await _dedup_turn(
            _GivenHistory(_told(_memory_key("- A"))), _Recalls("- A", "- B"), menu=menu, turn_scratch=False
        )

        message = ac.messages[-1]
        assert _memory_text(("- A", "- B")) in ac.messages[0]["content"]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["scent", menu.text]]
        assert message[RECALLED_ITEMS_KEY] == [_line_key("a")]

    async def test_text_quoted_in_the_users_words_is_not_counted_as_recalled(self, tmp_path: Path) -> None:
        """A user who pastes a scratch, its tag or a menu line suppresses no real
        recall, and the save keeps their words whole."""
        menu = _skills("a", "b")
        whole = _memory_text(("- A", "- B"))
        pasted = f"what is this?\n\n{render_turn_scratch([menu.text, whole])}\n\n{menu.lines[0]}"
        quoted = [{"role": "user", "content": pasted}, {"role": "assistant", "content": "a turn scratch"}]

        ac = await _dedup_turn(_GivenHistory(quoted), _Recalls("- A", "- B"), menu=menu)

        message = ac.messages[-1]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["scent", menu.text], ["memory", whole]]
        assert message[RECALLED_ITEMS_KEY] == [_line_key("a"), _line_key("b"), _memory_key("- A"), _memory_key("- B")]
        assert ac.metadata["injected_skill_ids"] == ["a", "b"]

        question = f"the log says\n\n{TURN_SCRATCH_TAG}\n\n{_skills('z').lines[0]}\n\nwhat does that mean?"
        sent = (await _dedup_turn(_GivenHistory([]), _Recalls("- A"), menu=menu, question=question)).messages[-1]
        stored, _ = TestFiledTurnReplaysAsSent._file(tmp_path, sent)
        projected = HistoryTrimmer.history_from_ids(stored, [0, 1])
        then = await _dedup_turn(_GivenHistory(projected), _Recalls("- A"), menu=_skills("z"))

        assert stored[0]["content"] == question
        assert stored[0][TURN_SCRATCH_FIELD] == sent[TURN_SCRATCH_KEY]
        assert told_items(projected) == frozenset(sent[RECALLED_ITEMS_KEY])
        assert then.messages[-1][TURN_SCRATCH_PARTS_KEY] == [["scent", _skills("z").text]]
        assert then.metadata["injected_skill_ids"] == ["z"]

    async def test_rows_filed_before_the_change_count_nothing(self, tmp_path: Path) -> None:
        """A resumed session's old rows replay as they always did, carry no keys,
        and the first new turn sends everything it recalls."""
        from raven.session.manager import SessionManager

        lines = f"{ContextBuilder._RUNTIME_CONTEXT_TAG}\nCurrent Time: then"
        manager = SessionManager(tmp_path / "sessions")
        session = manager.get_or_create("cli:x")
        for row in (
            {"role": "user", "content": "first question", RUNTIME_CONTEXT_FIELD: lines},
            {"role": "assistant", "content": "first answer"},
            {"role": "user", "content": "second question"},
            {"role": "assistant", "content": "second answer"},
        ):
            session.record(row)
        manager.save(session)
        stored = SessionManager(tmp_path / "sessions").get_or_create("cli:x").messages
        projected = HistoryTrimmer.history_from_ids(stored, list(range(len(stored))))
        menu = _skills("a", "b")

        ac = await _dedup_turn(_GivenHistory(projected), _Recalls("- A", "- B"), menu=menu)

        assert [row["content"] for row in projected] == [
            with_runtime_context(lines, "first question"),
            "first answer",
            "second question",
            "second answer",
        ]
        for row in projected:
            assert not set(_SLOT_RECORDS) & set(row)
        message = ac.messages[-1]
        assert message[TURN_SCRATCH_PARTS_KEY] == [["scent", menu.text], ["memory", _memory_text(("- A", "- B"))]]
        assert message[RECALLED_ITEMS_KEY] == [_line_key("a"), _line_key("b"), _memory_key("- A"), _memory_key("- B")]

    async def test_two_turns_end_to_end(self, tmp_path: Path) -> None:
        """The real history strategy, save and projection: turn 2 replays turn 1's
        question as it was sent and recalls only what turn 1 did not send."""
        from raven.agent.loop.main import AgentLoop
        from raven.config.raven import ContextConfig
        from raven.context_engine.history.compacting import CompactingHistoryBuilder
        from raven.session.manager import SessionManager

        class _Provider:
            api_key = "test"

            def get_default_model(self) -> str:
                return "stub"

            def wire_model_id(self, model: str) -> str:
                return model

        menus = {"q1": _skills("a", "b"), "q2": _skills("b", "c")}
        recalls = {"q1": ("- A", "- B"), "q2": ("- B", "- C")}
        engine = ContextAssembler(
            [
                _Recalls(by_question=recalls),
                CompactingHistoryBuilder(tmp_path, ContextConfig(), _Provider(), "stub", 100_000, lambda: []),
            ],
            lambda: [],
            scent=_GivenMenu(menus),
            now_fn=lambda: datetime(2026, 12, 1, 9, 0),
        )
        manager = SessionManager(tmp_path / "sessions")

        async def turn(question: str) -> Any:
            session = SessionManager(tmp_path / "sessions").get_or_create("cli:x")
            context = TurnContext(
                current_message=question, channel="cli", chat_id="x", session_revision=session.revision
            )
            return await engine.assemble(session.key, list(session.messages), _budget(), turn=context)

        first = (await turn("q1")).messages[-1]
        session = manager.get_or_create("cli:x")
        AgentLoop._save_turn(
            _loop_stub(), session, [first, {"role": "assistant", "content": "answer"}], 0, inbound_original="q1"
        )
        manager.save(session)
        second = await turn("q2")

        [replayed] = [m for m in second.messages[1:-1] if m.get("role") == "user"]
        assert json.dumps(replayed["content"]) == json.dumps(first["content"])
        assert first[RECALLED_ITEMS_KEY] == [_line_key("a"), _line_key("b"), _memory_key("- A"), _memory_key("- B")]
        message = second.messages[-1]
        [[menu_source, menu_text], [memory_source, memory_text]] = message[TURN_SCRATCH_PARTS_KEY]
        assert (menu_source, memory_source) == ("scent", "memory")
        assert _NONCE.sub("#N", menu_text) == _NONCE.sub("#N", menus["q2"].keep((menus["q2"].lines[1],)).text)
        assert memory_text == _memory_text(("- C",))
        assert message[RECALLED_ITEMS_KEY] == [_line_key("c"), _memory_key("- C")]
        assert second.metadata["injected_skill_ids"] == ["c"]
