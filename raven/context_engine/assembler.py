"""ContextAssembler — the single context engine.

Assembles a uniform list of :class:`SegmentBuilder` into the turn's
message array. Two phases:

- **Phase A (parallel)** — every builder with ``needs_prefix=False``
  (seg1–4: identity / bootstrap / active-skills / memory) runs
  concurrently. Their ``text`` joins into the system prefix; their
  ``meta`` merges into the assembled metadata. Under turn scratch (the
  default) the text of a builder that declares ``stable = False`` goes to
  the end of the turn's user message instead (:mod:`.scratch`), so the
  system prompt holds nothing that moves with the query. The scent menu
  opens that scratch whatever the switch says.
- **Phase B (serial)** — builders with ``needs_prefix=True`` (the
  history strategy's builder) run with ``ctx.prefix`` populated (the
  assembled prefix + user message + tool defs), so they size ``*history``
  against the exact fixed overhead. That builder contributes the history
  slot and, when it has one, its own segment 6 text.

Phase B budgets with the whole turn scratch, a ceiling of what is sent. Once
it has built the history, the scratch drops every item a replayed user row
already carries (:func:`.scratch.told_items`), and the envelope is rebuilt
from what is left: that is both what the turn sends and what the session
files.

The user message is a structural built-in (every turn has exactly one),
not a pluggable builder. Tools are a side channel — passed to the LLM
alongside ``messages`` and counted in the budget, never rendered into a
segment.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable

from loguru import logger

from raven.agent.window.parts import ATTACHMENT_NOTES_KEY
from raven.context_engine.history.markers import HISTORY_COMPACTED_META
from raven.context_engine.prompt_baseline import record_prompt_baseline
from raven.context_engine.runtime_context import (
    RUNTIME_CONTEXT_KEY,
    notice_ceiling,
    notice_changes,
    told_notices,
    with_runtime_context,
)
from raven.context_engine.scent import ScentMenu, ScentResult
from raven.context_engine.scratch import mark_turn_scratch, recall_item_key, render_turn_scratch, told_items
from raven.context_engine.segments import render
from raven.contracts.assembled import AssembledContext, TokenBudget
from raven.contracts.context import AssembledPrefix, AssemblyContext, ContextEngine, Segment, SegmentBuilder
from raven.providers.prompt_cache import STABLE_PREFIX_KEY
from raven.utils.wire import RECALLED_ITEMS_KEY, TURN_SCRATCH_PARTS_KEY

if TYPE_CHECKING:
    from raven.contracts.context import OverflowOutcome, SessionRevision, TurnContext
    from raven.contracts.llm_provider import LLMProvider


_SEG_SEP = "\n\n---\n\n"
_CONVERSATION_ORDER = sys.maxsize
"""Sorts the conversation block after every phase-A segment, whatever order a plugin declares."""

# The phase-A segments a reader of the window can tell apart even though they
# are not turn-scoped: the always-on skill digest is stable and rides the
# system prompt, and its bytes answer for the skills part, not the system's.
_WINDOW_SEGMENTS = frozenset({"active_skills"})


def _stable_prefix_chars(parts: list[tuple[int, str, bool]], *, tail_follows: bool = False) -> int:
    """Characters of the system prefix that read the same on the next turn.

    Only the unbroken run of stable segments at the *start* counts. A prompt
    cache keys on everything up to its breakpoint, so the first volatile segment
    ends the run: a stable segment behind it would be cached under a key that
    changes every turn, paying the write and never reading it back.

    The separator that follows the run is counted in, so the boundary falls
    between two segments rather than inside the join.

    ``tail_follows`` says something is appended after these parts -- phase B,
    which is the history builder. It decides the case where the run *is* every
    phase-A part. On its own that boundary would sit at the end of the message
    and cache nothing the end-of-message breakpoint does not, so it is not
    declared. With volatile text appended after it, it is the only breakpoint
    in the message that survives a turn, and declining to declare it gave up
    the whole point of measuring this: identity and bootstrap present, memory
    and both skill segments contributing nothing, history appending -- a
    reachable configuration, and one where the assembled message went out as
    ``IDENTITY<sep>HISTORY`` with no key at all.

    A stable phase-B builder would extend the head further; none exists, and
    treating phase B as volatile only caches less than it could, never wrongly.
    """
    run = 0
    for _, text, stable in parts:
        if not stable:
            break
        run += 1
    if run == 0:
        return 0
    if run < len(parts):
        return len(_SEG_SEP.join(text for _, text, _ in parts[:run])) + len(_SEG_SEP)
    if tail_follows:
        return len(_SEG_SEP.join(text for _, text, _ in parts)) + len(_SEG_SEP)
    return 0


class ContextAssembler(ContextEngine):
    """The one engine. Assembles SegmentBuilders into the turn context."""

    def __init__(
        self,
        builders: list[SegmentBuilder],
        get_tool_definitions: Callable[[], list[dict[str, Any]]],
        now_fn: Callable[[], datetime] | None = None,
        get_tool_notices: Callable[[], list[str]] | None = None,
        scent: "ScentMenu | None" = None,
        *,
        get_session_notices: Callable[[str], list[str]] | None = None,
        owns_compaction: bool = True,
        mints_source_refs: bool = False,
        turn_scratch: bool = True,
    ) -> None:
        # The two are the history strategy's, declared in its registry entry.
        # These are the fallbacks for an assembler built without one (a test, an
        # embedder): "owns compaction" is what the one registered strategy
        # declares, while "mints no refs" is the safe answer -- a builder that
        # never registered cannot promise the text behind a ref, and the
        # factory overwrites both from the resolved entry on every real build.
        self._owns_compaction = owns_compaction
        self._mints_source_refs = mints_source_refs
        self._scent = scent
        self.skills_router = None
        """Set by the factory: the SkillForgeRouter behind find_skill, left
        None when its master switch (``skillForge.router.enabled``) is off."""
        self._builders = sorted(builders, key=lambda b: b.order)
        self._phase_a = [b for b in self._builders if not b.needs_prefix]
        self._phase_b = [b for b in self._builders if b.needs_prefix]
        self.get_tool_definitions = get_tool_definitions
        self.get_tool_notices = get_tool_notices
        self.get_session_notices = get_session_notices
        self._turn_scratch = turn_scratch
        self._now_fn = now_fn or datetime.now

    @property
    def name(self) -> str:
        return "context_assembler"

    @property
    def owns_compaction(self) -> bool:
        return self._owns_compaction

    @property
    def mints_source_refs(self) -> bool:
        return self._mints_source_refs

    def set_provider(self, provider: "LLMProvider", model: str) -> None:
        # Duck-typed on purpose: only the builders that actually call an LLM
        # implement it, and putting it on the SegmentBuilder protocol would
        # force an empty override onto every purely textual builder.
        for builder in self._builders:
            setter = getattr(builder, "set_provider", None)
            if callable(setter):
                setter(provider, model)

    async def assemble(
        self,
        session_key: str,
        session_messages: list[dict[str, Any]],
        budget: TokenBudget,
        *,
        turn: "TurnContext",
    ) -> AssembledContext:
        ctx = AssemblyContext(
            session_key=session_key,
            current_message=turn.current_message,
            media=turn.media,
            can_see_images=turn.can_see_images,
            describe_tool=turn.describe_tool,
            channel=turn.channel,
            chat_id=turn.chat_id,
            surface=turn.surface,
            task_brief=turn.task_brief,
            task_done_when=turn.task_done_when,
            session_messages=session_messages,
            budget=budget,
            session_revision=turn.session_revision,
        )

        # ── Phase A — independent segment builders, concurrent ──────
        # One failing builder degrades its segment, never the turn; the names
        # are recorded in metadata so the loop can surface a Notice.
        a_segs = await asyncio.gather(*[b.build(ctx) for b in self._phase_a], return_exceptions=True)
        degraded: list[str] = []
        for builder, seg in zip(self._phase_a, a_segs):
            if isinstance(seg, Exception):
                degraded.append(builder.name)
                logger.opt(exception=seg).error("segment builder {} failed; assembling without it", builder.name)
        meta: dict[str, Any] = {}
        prefix_parts: list[tuple[int, str, bool]] = []
        scratch_segs: list[tuple[int, str, Segment]] = []
        window_parts: dict[str, str] = {}
        notices: list[str] = []
        prompt_snapshots: dict[str, Any] = {}
        for builder, seg in zip(self._phase_a, a_segs):
            if seg is None or isinstance(seg, Exception):
                continue
            meta |= seg.meta
            notices.extend(seg.runtime_notices)
            prompt_snapshots.update(seg.prompt_snapshots)
            if not seg.text:
                continue
            turn_scoped = self._is_turn_scoped(builder)
            if self._turn_scratch and turn_scoped:
                scratch_segs.append((builder.order, builder.name, seg))
                continue
            prefix_parts.append((builder.order, seg.text, bool(getattr(builder, "stable", False))))
            if turn_scoped or builder.name in _WINDOW_SEGMENTS:
                window_parts[builder.name] = seg.text
        # Channel and surface hold for the whole conversation, so they close the
        # system prompt rather than ride every user message, after everything
        # that every conversation shares.
        if conversation := render.build_conversation_context(ctx.channel, ctx.surface):
            prefix_parts.append((_CONVERSATION_ORDER, conversation, True))
        prefix_parts.sort(key=lambda t: t[0])
        scratch_segs.sort(key=lambda t: t[0])
        system_prefix = _SEG_SEP.join(text for _, text, _ in prefix_parts)

        menu = await self._scent.build(ctx.current_message, ctx.session_messages) if self._scent is not None else None
        slot = [_menu_part(menu)] if menu else []
        slot.extend(_SlotPart.of(name, seg.text, seg.items, seg.render) for _, name, seg in scratch_segs)
        # Runtime notices are sent as changes against what the history this turn
        # replays already says, and recalled items only when it does not carry
        # them yet; that history exists only after phase B, which budgets with
        # this envelope. So phase B gets the ceiling -- every notice the changes
        # can hold and the whole slot -- and the envelope is rebuilt once the
        # history is known: the budget never counts less than is sent.
        if self.get_tool_notices is not None:
            notices.extend(self.get_tool_notices())
        parts = self._user_parts(ctx)
        ceiling = notice_ceiling(notices, ctx.session_messages)
        user_msg = _mark_slot(self._envelope(ctx, parts, ceiling), slot)

        # ── Phase B — prefix-dependent builders (history), serial ───
        ctx_b = replace(
            ctx,
            prefix=AssembledPrefix(
                system_prefix=system_prefix,
                user_message=user_msg,
                tool_defs=self.get_tool_definitions(),
            ),
        )
        # The same rule as Phase A: a failing history builder loses its segment
        # (the turn runs on the prefix and the raw history), never the turn.
        b_segs = await asyncio.gather(*[b.build(ctx_b) for b in self._phase_b], return_exceptions=True)
        for builder, seg in zip(self._phase_b, b_segs):
            if isinstance(seg, Exception):
                degraded.append(builder.name)
                logger.opt(exception=seg).error("segment builder {} failed; assembling without it", builder.name)
        if degraded:
            meta["degraded_segments"] = degraded

        system = system_prefix
        history: list[dict[str, Any]] = []
        seg6_parts: list[tuple[int, str]] = []
        for builder, seg in zip(self._phase_b, b_segs):
            if seg is None or isinstance(seg, Exception):
                continue
            meta |= seg.meta
            if seg.text:
                seg6_parts.append((builder.order, seg.text))
            if seg.history is not None:
                history = seg.history
        seg6_parts.sort(key=lambda t: t[0])
        for _, text in seg6_parts:
            system = system + "\n\n---\n\n" + text
        changes = notice_changes(notices, told_notices(history))
        told = told_items(history)
        deduped: list[_SlotPart] = []
        for part in slot:
            try:
                kept = part.untold(told)
            except Exception:
                logger.exception("recall dedup of {} failed; sending it whole", part.source)
                kept = part
                names = meta.setdefault("degraded_segments", [])
                if part.source not in names:
                    names.append(part.source)
            if kept is not None:
                deduped.append(kept)
        slot = deduped
        user_msg = _mark_slot(self._envelope(ctx, parts, changes), slot)
        generation = meta.get("compaction_generation")
        record_prompt_baseline(
            user_msg,
            ctx.session_revision.log_id if ctx.session_revision is not None else None,
            snapshots=prompt_snapshots,
            compacted=bool(meta.get(HISTORY_COMPACTED_META)),
            generation=generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
            scope=ctx.session_revision.scope if ctx.session_revision is not None else None,
        )
        for part in slot:
            if part.source == "scent" and menu:
                # The menu is the only writer of this key: the after-turn
                # backend feedback receives the skills the model was shown.
                meta["injected_skill_ids"] = _shown_skill_ids(menu, part.items)
        # What rides the system prompt and fills the window under its own name:
        # the always-on skill digest, and the turn-scoped segments when the
        # scratch switch is off. The scratch slot records its own parts on the
        # message, so it is never recorded here as well.
        if window_parts:
            meta["window_parts"] = window_parts

        # Measured now, not after phase A: whether the stable run reaches the end
        # of the message depends on whether phase B appended anything to it.
        stable_chars = _stable_prefix_chars(prefix_parts, tail_follows=bool(seg6_parts))

        system_msg: dict[str, Any] = {"role": "system", "content": system}
        if stable_chars:
            # Phase B only ever appends, so the boundary measured over the phase-A
            # parts still points at the same character of the finished message.
            system_msg[STABLE_PREFIX_KEY] = stable_chars
        messages = [system_msg, *_coalesce_assistant(history), user_msg]
        return AssembledContext(
            messages=messages,
            metadata=meta | {"engine": self.name, "turn_scratch": bool(slot)},
        )

    @staticmethod
    def _is_turn_scoped(builder: SegmentBuilder) -> bool:
        """Whether this builder's text is kept out of the system prompt.

        Only a builder that declares ``stable = False`` moves. An undeclared one
        stays where it has always been: the flag is for new contributors, and
        silently relocating a plugin's segment would change what the model reads.
        """
        return getattr(builder, "stable", None) is False

    async def after_turn(
        self,
        session_key: str,
        outcome: dict[str, Any],
        usage: dict[str, int] | None = None,
    ) -> None:
        # Delegate to any builder that keeps per-turn bookkeeping (the history
        # strategy's builder does).
        for builder in self._builders:
            hook = getattr(builder, "after_turn", None)
            if hook is not None:
                await hook(session_key, outcome, usage)

    def note_request(
        self,
        session_key: str,
        messages: list[dict[str, Any]],
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> None:
        # Duck-typed like ``set_provider``: only a history builder that replays
        # requests keeps them.
        for builder in self._phase_b:
            hook = getattr(builder, "note_request", None)
            if hook is None:
                continue
            try:
                hook(session_key, messages, model=model, tools=tools)
            except Exception:
                # Bookkeeping for a later summary; a failure here must not undo
                # a call that was already answered.
                logger.opt(exception=True).error("{} failed to note a request", builder.name)

    def capture_history_window(
        self, session_key: str, revision: SessionRevision, session: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        for builder in self._phase_b:
            capture = getattr(builder, "capture_history_window", None)
            if callable(capture):
                return capture(session_key, revision, session)
        return None

    async def on_context_overflow(
        self,
        session_key: str,
        messages: list[dict[str, Any]],
        *,
        attempt: int,
        window: int,
    ) -> "OverflowOutcome | None":
        # Asked of the history builder: it is the one that knows which part of
        # the refused prompt it put there and what it can give back. The first
        # builder that answers decides; none answering leaves the loop's own
        # shrink to run.
        for builder in self._phase_b:
            hook = getattr(builder, "on_context_overflow", None)
            if hook is None:
                continue
            try:
                outcome = await hook(session_key, messages, attempt=attempt, window=window)
            except Exception:
                # The assemble rule: a failing builder loses its say, never the
                # turn. The loop's own shrink is what answers instead.
                logger.opt(exception=True).error("{} failed on a refused prompt; leaving it to the loop", builder.name)
                continue
            if outcome is not None:
                return outcome
        return None

    def set_context_window(self, tokens: int) -> None:
        # Delegate to any builder that sized itself against the window at
        # construction (the history builder does; seg1-5 carry no budget).
        for builder in self._builders:
            setter = getattr(builder, "set_context_window", None)
            if setter is not None:
                setter(tokens)

    def _session_notices(self, session_key: str) -> list[str] | None:
        """This conversation's own notices; a reader that fails costs them, never the turn."""
        if self.get_session_notices is None:
            return None
        try:
            return self.get_session_notices(session_key)
        except Exception:
            logger.opt(exception=True).error("Notices for {} failed; assembling without them", session_key)
            return None

    def _build_user(self, ctx: AssemblyContext) -> dict[str, Any]:
        """The single structural user message: runtime context + content.

        The envelope is exactly the runtime-context lines, recorded on the
        message (``RUNTIME_CONTEXT_KEY``). The persist files them beside the
        user's words and the history projection joins them back through the
        same ``with_runtime_context``, so a later turn replays the block this
        turn sent and the provider's cached prefix still matches. The scent
        menu is not part of it: it rides the turn scratch :meth:`assemble`
        appends after the user's words.

        Built with the tool-notice ceiling: the changes against the replayed
        history are worked out in :meth:`assemble`, once phase B has built it.
        """
        notices = self.get_tool_notices() if self.get_tool_notices is not None else []
        return self._envelope(ctx, self._user_parts(ctx), notice_ceiling(notices, ctx.session_messages))

    def _user_parts(self, ctx: AssemblyContext) -> _UserParts:
        """What the envelope is made of besides the tool notices, read once per turn."""
        notes: list[str] = []
        content = render.build_user_content(
            ctx.current_message,
            ctx.media,
            can_see_images=ctx.can_see_images,
            describe_tool=ctx.describe_tool,
            notes_sink=notes,
        )
        return _UserParts(self._now_fn(), self._session_notices(ctx.session_key), content, notes)

    def _envelope(self, ctx: AssemblyContext, parts: _UserParts, tool_notices: list[str]) -> dict[str, Any]:
        lines = render.build_runtime_context(
            lambda: parts.now,
            ctx.channel,
            ctx.chat_id,
            tool_notices=tool_notices,
            session_notices=parts.session_notices,
        )
        message: dict[str, Any] = {
            "role": "user",
            "content": with_runtime_context(lines, parts.content),
            RUNTIME_CONTEXT_KEY: lines,
        }
        # The notes as they ride in the content, recorded the way the turn
        # scratch is: the window measurement takes them out of the conversation
        # and counts them as files by this text, never by the ``[Attachment:``
        # shape a user could paste. The save gate drops the record with the
        # notes whenever it files the user's own words instead.
        if parts.notes:
            message[ATTACHMENT_NOTES_KEY] = "\n".join(parts.notes)
        return message


@dataclass(frozen=True)
class _UserParts:
    now: datetime
    session_notices: list[str] | None
    content: Any
    notes: list[str]


@dataclass(frozen=True)
class _SlotPart:
    """One part of the turn scratch: its source, its text, and the items it is made of.

    ``render`` renders the part from a subset of ``items`` in their original
    order. A part that cannot (a segment that declares no items, a menu with no
    lines) is one item, its whole text, and is sent or left out whole.
    """

    source: str
    text: str
    items: tuple[str, ...]
    render: Callable[[tuple[str, ...]], str] | None = None

    @classmethod
    def of(
        cls, source: str, text: str, items: tuple[str, ...], render: Callable[[tuple[str, ...]], str] | None
    ) -> _SlotPart:
        if items and render is not None:
            return cls(source, text, tuple(items), render)
        return cls(source, text, (text,))

    def untold(self, told: frozenset[str]) -> _SlotPart | None:
        """This part without the items whose key is in ``told``; ``None`` when none is left.

        A part that keeps every item keeps the text phase B was budgeted with.
        """
        kept = tuple(item for item in self.items if recall_item_key(self.source, item) not in told)
        if kept == self.items:
            return self
        if not kept or self.render is None:
            return None
        text = self.render(kept)
        if not isinstance(text, str):
            raise TypeError(f"render of {self.source} returned {type(text).__name__}, not str")
        return _SlotPart(self.source, text, kept, self.render) if text else None


def _menu_part(menu: ScentResult) -> _SlotPart:
    """The scent menu as the slot's part: its lines are its items, re-rendered by ``keep``."""
    return _SlotPart.of("scent", menu.text, menu.lines, lambda kept: menu.keep(kept).text)


def _shown_skill_ids(menu: ScentResult, shown: tuple[str, ...]) -> list[str]:
    """The ids of the menu lines in ``shown``; a menu with no lines is shown whole."""
    if not menu.lines:
        return list(menu.skill_ids)
    return [skill_id for line, skill_id in zip(menu.lines, menu.skill_ids) if line in shown]


def _mark_slot(message: dict[str, Any], slot: list[_SlotPart]) -> dict[str, Any]:
    """Append the turn scratch ``slot`` renders to ``message`` and record what it carries.

    Rendered once per envelope, so the appended text, its record
    (``mark_turn_scratch``: what the session write and every other reader strip)
    and each part recorded as ``[source, text]`` in slot order agree. The key of
    every item the parts send is recorded too: a later turn reads it to know
    what was recalled. An empty slot sends no scratch and leaves no record.
    """
    scratch = render_turn_scratch([part.text for part in slot])
    if not scratch:
        return message
    mark_turn_scratch(message, scratch)
    message[TURN_SCRATCH_PARTS_KEY] = [[part.source, part.text] for part in slot]
    message[RECALLED_ITEMS_KEY] = [recall_item_key(part.source, item) for part in slot for item in part.items]
    return message


def _coalesce_assistant(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge adjacent plain-assistant messages into one.

    A verbatim ``deliver_text`` turn records the bot's answer as an assistant
    message; it can land right after a prior assistant reply (the "on it" ack),
    leaving two adjacent assistant turns. Some providers reject consecutive
    same-role messages and nothing else in the pipeline merges them. Only plain
    assistants (no ``tool_calls``, str content) merge — an assistant carrying
    tool_calls is always followed by its tool result, never another assistant,
    and merging it would break tool-call adjacency. The merged-in message must
    also carry no reasoning fields, so the merge never silently drops the
    reasoning_content / thinking_blocks history projection preserves (deliver_text
    answers have none; this only guards a hypothetical future adjacency source).
    """
    out: list[dict[str, Any]] = []
    for msg in history:
        prev = out[-1] if out else None
        if (
            prev is not None
            and msg.get("role") == "assistant"
            and prev.get("role") == "assistant"
            and not msg.get("tool_calls")
            and not prev.get("tool_calls")
            and not msg.get("reasoning_content")
            and not msg.get("thinking_blocks")
            and isinstance(msg.get("content"), str)
            and isinstance(prev.get("content"), str)
        ):
            merged = dict(prev)
            merged["content"] = f"{prev['content']}\n\n{msg['content']}"
            out[-1] = merged
            continue
        out.append(msg)
    return out


__all__ = ["ContextAssembler"]
