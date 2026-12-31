"""History trimming — the shared projection from session messages to ``*history``.

Called by the history strategy that needs it -- the compacting strategy calls
these operations to decide which session messages reach the model:

- **adjacency closure** (:meth:`canonical_ids`) — if a tool call is
  selected its result messages come along, and vice versa, so the
  provider never sees a dangling tool call / orphan result;
- **clean extraction** (:meth:`history_from_ids`) — project the selected
  session messages down to the provider-safe key set;
- **structural validation** (:meth:`structural_errors`) — verify every
  tool result has a parent assistant ``tool_calls`` and every call has a
  result;
- **budget trimming** (:meth:`trim`) — build the prompt, estimate its
  token cost, and drop the lowest-priority non-protected messages until
  it fits -- a tool call and its results as one unit (:meth:`tool_group`),
  so what fits is also what the provider accepts.

This is the *only* code path that selects ``*history``. Any segment 6 text is
the strategy builder's own concern, not this module's.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

from raven.agent.window.images import ATTACHED_IMAGE_KEY, IMAGE_SOURCES_KEY, attached_notice_in
from raven.context_engine.runtime_context import (
    PROVIDER_MESSAGE_KEYS,
    RUNTIME_CONTEXT_FIELD,
    WIRE_AFTER_FIELD,
    carries_runtime_context,
    has_agent_roster_notice,
    replayed_content,
)
from raven.context_engine.scratch import split_turn_scratch
from raven.contracts.llm_provider import LLMProvider
from raven.providers.binding import ModelBinding, active_window, resolve
from raven.providers.capabilities import attached_image_notice, blind_image_note, replay_gates
from raven.utils.tokens import estimate_prompt_tokens_chain, reuse_prompt_tokenization
from raven.utils.wire import (
    RECALLED_ITEMS_FIELD,
    RECALLED_ITEMS_KEY,
    TURN_SCRATCH_FIELD,
    TURN_SCRATCH_KEY,
    TURN_SCRATCH_PARTS_FIELD,
    TURN_SCRATCH_PARTS_KEY,
    WIRE_ATTACHED_IMAGE_FIELD,
    WIRE_ATTACHED_NOTICE_FIELD,
    WIRE_IMAGE_PROVENANCE_FIELD,
    WIRE_REPLAYED_MARK,
)

# Provider-safe message keys. Anything else on a session message
# (timestamps, internal ids, manifest annotations) is dropped before
# the dict reaches the LLM. reasoning_content / thinking_blocks must survive
# so multi-turn reasoning contracts (e.g. DeepSeek thinking mode) hold; the
# provider gate strips thinking_blocks for non-Anthropic targets downstream.
_ALLOWED_KEYS = set(PROVIDER_MESSAGE_KEYS)

STORED_MID_TURN_KEY = "mid_turn"
"""The mark the session write leaves on an arrival the reader typed mid-turn.

Spelled here rather than imported because a history strategy must not load the
loop (``raven.agent.loop._shared`` owns the private spelling); the merge test
pins the two against each other.
"""


def _replayed_wire_row(
    extra: Any,
    *,
    can_see_images: bool,
    tool_images_ok: bool,
) -> dict[str, Any] | None:
    """One ``wire_after`` row as the request carries it, or ``None`` when it is not sent.

    The message that carried a tool result's pictures is rebuilt from its
    archived refs under the receiving model's gates. A model that cannot see
    a picture was never sent one, so it gets no such message: a user turn
    holding only a placeholder would read as something the user said. The live
    mark comes back with it: the image window tells a tool's picture from the
    user's own by that mark and withdraws the user's first, and compaction
    tells the reader's question from a picture carrier by it. Its provenance
    comes back too, so a later withdrawal can still name the tool and the round.
    """
    if not isinstance(extra, dict) or not extra.get("role"):
        return None
    row = {key: value for key, value in extra.items() if key in _ALLOWED_KEYS}
    if extra.get(WIRE_ATTACHED_IMAGE_FIELD):
        if not can_see_images:
            return None
        row["content"] = replayed_content(extra, can_see_images=can_see_images, tool_images_ok=tool_images_ok)
        row[ATTACHED_IMAGE_KEY] = True
        if isinstance(sources := extra.get(WIRE_IMAGE_PROVENANCE_FIELD), list):
            row[IMAGE_SOURCES_KEY] = list(sources)
    return row


def _mark_replayed_scratch(row: dict[str, Any], filed: dict[str, Any]) -> None:
    """Put the live turn-scratch marks on a rebuilt user row whose filed scratch it replays.

    The same marks the assembler leaves on the envelope it sends, so every reader
    that strips the scratch by its private key, or reads what was recalled, does
    so on history rows too. Added after the row is reduced to provider keys:
    every transport's allowlist drops them, like :data:`WIRE_REPLAYED_MARK`.
    """
    scratch = filed.get(TURN_SCRATCH_FIELD)
    if row.get("role") != "user" or "content" not in row or not isinstance(scratch, str) or not scratch:
        return
    lengths = filed.get(TURN_SCRATCH_PARTS_FIELD)
    row[TURN_SCRATCH_KEY] = scratch
    row[TURN_SCRATCH_PARTS_KEY] = split_turn_scratch(scratch, lengths if isinstance(lengths, list) else [])
    row[RECALLED_ITEMS_KEY] = list(filed.get(RECALLED_ITEMS_FIELD) or ())


def _blind_carrier_text(text: str, mark: Any) -> str:
    """A tool body whose carrier will not be sent, with the loop's notice replaced.

    ``mark`` is the row's ``WIRE_ATTACHED_NOTICE_FIELD``: the offset of the notice
    the loop wrote when it moved the result's pictures to a carrier, and how many
    it named. A model that cannot see pictures is not sent that carrier, so the
    notice would have it look for something that is not there. Only that one
    notice is rewritten, and only while it is still at that offset word for word.
    Nothing is found by reading the text: the same words in a file the tool read,
    in a user's message or in an answer are not the loop's, and a row filed
    without the field -- every row written before it existed -- replays as sent.
    """
    found = attached_notice_in(text, mark)
    if found is None:
        return text
    at, images = found
    return text[:at] + blind_image_note(images) + text[at + len(attached_image_notice(images)) :]


def _tool_parents(messages: list[dict[str, Any]], *, protect_idless: bool = False) -> dict[int, int]:
    """Each tool result's index mapped to the index of the call it answers.

    A result answers the nearest earlier assistant that declared its id. That
    is a position, not an id lookup, because nothing makes an id unique across
    a session -- the streaming path keeps whatever id the upstream sent.
    :meth:`HistoryTrimmer.canonical_ids` and :meth:`HistoryTrimmer.tool_group`
    both pair through here: if closure could pair a result differently from the
    group a budget drop removed, re-closing would put that group back and the
    drop loop would never shrink the selection.

    An idless result can protect the preceding batch by position alone.
    Replaying it also requires an available call with the same stored key,
    as in the provider's request conversion. Missing and empty share a key.
    """
    declared: dict[str, int] = {}
    parents: dict[int, int] = {}
    batch: int | None = None
    idless: Counter[str] = Counter()
    for idx, message in enumerate(messages):
        if message.get("role") == "assistant" and message.get("tool_calls"):
            batch = idx
            idless.clear()
            for tc in message.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                key = str(tc.get("id") or "")
                if key.strip():
                    declared[key] = idx
                else:
                    idless[key] += 1
        elif message.get("role") == "tool":
            key = str(message.get("tool_call_id") or "")
            if key.strip():
                if key in declared:
                    parents[idx] = declared[key]
            elif batch is not None and (protect_idless or idless[key]):
                parents[idx] = batch
                if not protect_idless:
                    idless[key] -= 1
        else:
            batch = None
    return parents


def _group_index(messages: list[dict[str, Any]]) -> dict[int, frozenset[int]]:
    """Every paired call and result mapped to the whole group it belongs to.

    One :func:`_tool_parents` pass builds it; a message that pairs with nothing
    has no entry. Pairing walks the whole session, so ``trim`` builds this once
    and every group lookup reads it, rather than each lookup walking again.
    Each group is frozen once and shared by its members, so the index stays
    linear in memory however many results one parallel call has.
    """
    members: dict[int, set[int]] = {}
    for rid, pid in _tool_parents(messages).items():
        members.setdefault(pid, {pid}).add(rid)
    return {mid: group for group in map(frozenset, members.values()) for mid in group}


@dataclass
class TrimOutcome:
    """Result of a :meth:`HistoryTrimmer.trim` call."""

    history: list[dict[str, Any]]
    included_ids: list[int]
    estimated_tokens: int
    max_prompt_tokens: int
    source: str
    warnings: list[str] = field(default_factory=list)
    row_sources: list[int] = field(default_factory=list)
    """For each row of ``history``, the index in ``included_ids`` it came from.

    A row replayed from an id's ``wire_after`` scaffolding names the row it rode,
    so id-based bookkeeping stays one-to-one with what it accounts for while the
    shipped history keeps every row the model was sent.
    """

    @property
    def rows_aligned(self) -> bool:
        """Whether every row of ``history`` names a row of ``included_ids``."""
        return len(self.row_sources) == len(self.history) and all(
            0 <= position < len(self.included_ids) for position in self.row_sources
        )

    @property
    def ok(self) -> bool:
        return self.estimated_tokens <= self.max_prompt_tokens


class HistoryTrimmer:
    """Shapes and budget-trims the session history into ``*history``."""

    def __init__(
        self,
        provider: LLMProvider,
        model: str,
        get_tool_definitions: Callable[[], list[dict[str, Any]]],
        context_window_tokens: int,
    ) -> None:
        self._fallback = ModelBinding(provider, model)
        self.get_tool_definitions = get_tool_definitions
        self._fallback_window = int(context_window_tokens)

    @property
    def provider(self) -> "LLMProvider":
        """The provider of the turn's binding; the build-time one outside a turn."""
        return resolve(None, self._fallback).provider

    @property
    def model(self) -> str:
        """The model of the turn's binding; the build-time one outside a turn."""
        return resolve(None, self._fallback).model

    def set_provider(self, provider: LLMProvider, model: str) -> None:
        """Adopt the provider a live ``/model`` switch just built, so token
        estimates keep matching the model actually being called."""
        self._fallback = ModelBinding(provider, model)

    # ------------------------------------------------------------------
    # Pure history-shaping helpers (no token estimation / no I/O)
    # ------------------------------------------------------------------

    @staticmethod
    def canonical_ids(messages: list[dict[str, Any]], ids: list[int]) -> list[int]:
        """Close ``ids`` over tool-call / tool-result adjacency.

        Returns the selected indices in order, trimmed so the sequence
        begins at a ``user`` message (so history never starts mid
        tool-exchange). Returns ``[]`` if no user message survives.
        """
        selected = {mid for mid in ids if isinstance(mid, int) and 0 <= mid < len(messages)}
        parents = _tool_parents(messages)
        # Calls first: a result's sibling results come in only once its call is selected.
        selected |= {parents[mid] for mid in selected if mid in parents}
        selected |= {rid for rid, pid in parents.items() if pid in selected}

        ordered = sorted(selected)
        for pos, mid in enumerate(ordered):
            if messages[mid].get("role") == "user":
                return ordered[pos:]
        return []

    @staticmethod
    def history_from_ids(
        messages: list[dict[str, Any]],
        ids: list[int],
        *,
        can_see_images: bool = True,
        tool_images_ok: bool = True,
    ) -> list[dict[str, Any]]:
        """Project the selected messages down to provider-safe keys.

        A user message is replayed with the runtime-context lines and the turn
        scratch it was sent with (:mod:`raven.context_engine.runtime_context`):
        the session keeps the user's words, the lines and the scratch apart, and
        the request has to carry them joined as they were sent for the
        provider's cached prefix to match. A row that replays a scratch carries
        the live marks the envelope did (``TURN_SCRATCH_KEY`` and its parts and
        item keys), never the runtime-context one, which marks the turn's own
        question.

        Archived pictures are expanded only when the receiving model and
        transport can take them; a false gate leaves the archived placeholder.

        An arrival the reader typed mid-turn keeps its mark, so the call seam
        folds the run into the one message the turn was sent with.

        The result is not one row per id: a row carrying scaffolding the model
        was shown (``wire_after``) replays it in place, so one id can project
        more rows than itself. This is a public one-to-many projection; a caller
        outside this package must not pair the result with ``ids`` by position.
        Use :meth:`history_from_ids_with_sources` for the id each shipped row
        came from, or :func:`retention.project_with_sources` for the
        adjacency-closed form.
        """
        return HistoryTrimmer.history_from_ids_with_sources(
            messages,
            ids,
            can_see_images=can_see_images,
            tool_images_ok=tool_images_ok,
        )[0]

    @staticmethod
    def history_from_ids_with_sources(
        messages: list[dict[str, Any]],
        ids: list[int],
        *,
        can_see_images: bool = True,
        tool_images_ok: bool = True,
        projected: dict[int, list[dict[str, Any]]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        """``history_from_ids``, with the index in ``ids`` each row came from.

        A ``wire_after`` row names the row it rode, so accounting that works by
        id still sees each id once however many rows it replayed. Each replayed
        row carries :data:`WIRE_REPLAYED_MARK`, which the in-turn head summary
        reads to keep a cut out of the middle of the group.
        """
        history: list[dict[str, Any]] = []
        row_sources: list[int] = []
        for position, mid in enumerate(ids):
            if projected is not None and mid in projected:
                rows = projected[mid]
                history.extend(rows)
                row_sources.extend([position] * len(rows))
                continue
            clean = {k: v for k, v in messages[mid].items() if k in _ALLOWED_KEYS}
            if clean.get("role"):
                if "content" in clean:
                    clean["content"] = replayed_content(
                        messages[mid],
                        can_see_images=can_see_images,
                        tool_images_ok=tool_images_ok,
                    )
                    if not can_see_images and isinstance(clean["content"], str):
                        clean["content"] = _blind_carrier_text(
                            clean["content"], messages[mid].get(WIRE_ATTACHED_NOTICE_FIELD)
                        )
                    if (
                        isinstance(runtime_block := messages[mid].get(RUNTIME_CONTEXT_FIELD), str)
                        and has_agent_roster_notice(runtime_block)
                        and carries_runtime_context(clean["content"], runtime_block)
                    ):
                        clean[RUNTIME_CONTEXT_FIELD] = runtime_block
                if messages[mid].get(STORED_MID_TURN_KEY):
                    clean[STORED_MID_TURN_KEY] = True
                _mark_replayed_scratch(clean, messages[mid])
                history.append(clean)
                row_sources.append(position)
                for extra in messages[mid].get(WIRE_AFTER_FIELD) or ():
                    row = _replayed_wire_row(extra, can_see_images=can_see_images, tool_images_ok=tool_images_ok)
                    if row is not None:
                        row[WIRE_REPLAYED_MARK] = True
                        history.append(row)
                        row_sources.append(position)
        return history, row_sources

    @staticmethod
    def tool_group(
        messages: list[dict[str, Any]], mid: int, index: dict[int, frozenset[int]] | None = None
    ) -> set[int]:
        """The ids that stand or fall with ``mid``.

        An assistant carrying ``tool_calls`` goes with every result answering
        it; a tool result goes with its parent and the parent's other results;
        any other message stands alone. Dropping one member without the rest
        leaves the provider a dangling call or an orphan result, which a strict
        backend refuses outright -- measured 2026-09-11 on DeepSeek's API,
        where one such request failed every turn until the history was
        re-selected.

        ``index`` is :func:`_group_index` of ``messages``; a caller asking
        about many ids passes it, since building it is a pass over the session.
        """
        if index is None:
            index = _group_index(messages)
        return set(index.get(mid, (mid,)))

    @staticmethod
    def exchange_starts(messages: list[dict[str, Any]]) -> list[int]:
        """Where each tool exchange begins, oldest first.

        A parallel batch counts once. A result without an id protects the
        contiguous preceding call batch even if it cannot be replayed.
        """
        return sorted(set(_tool_parents(messages, protect_idless=True).values()))

    @staticmethod
    def exchange_floor(messages: list[dict[str, Any]], keep: int) -> int:
        """Index where the newest ``keep`` tool exchanges begin.

        Exchanges are counted by :meth:`exchange_starts`.
        With ``keep`` or fewer exchanges, everything from the first one on is
        protected; with none, or ``keep`` not positive, the floor is
        ``len(messages)`` and nothing is.
        """
        if keep <= 0:
            return len(messages)
        starts = HistoryTrimmer.exchange_starts(messages)
        if not starts:
            return len(messages)
        return starts[-keep] if len(starts) > keep else starts[0]

    @classmethod
    def _offenders(cls, messages: list[dict[str, Any]], ids: list[int], index: dict[int, frozenset[int]]) -> set[int]:
        """Selected ids whose tool pairing is broken *within the selection*:
        a parent missing any of its results, or a result whose parent is not
        selected. Empty when the selection is provider-safe."""
        selected = set(ids)
        offenders: set[int] = set()
        seen: set[int] = set()
        for mid in ids:
            # Every member answers ``tool_group`` with the same group, so one look covers it.
            if mid in seen:
                continue
            group = cls.tool_group(messages, mid, index)
            seen |= group
            if len(group) > 1 and not group <= selected:
                offenders |= group & selected
            elif messages[mid].get("role") == "tool" and group == {mid}:
                offenders.add(mid)  # a result whose parent the session no longer holds
            elif messages[mid].get("role") == "assistant" and (calls := messages[mid].get("tool_calls")):
                keys = [str(tc.get("id") or "") for tc in calls if isinstance(tc, dict)]
                if any(not key.strip() for key in keys):
                    answered = Counter(str(messages[rid].get("tool_call_id") or "") for rid in group if rid != mid)
                    if not Counter(keys) <= answered:
                        offenders |= group
        return offenders

    @staticmethod
    def structural_errors(messages: list[dict[str, Any]]) -> list[str]:
        """Tool-call closure validation over a built message list.

        Also refuses a conversation that opens on a row the history projection
        replayed from a parent's ``wire_after`` (``WIRE_REPLAYED_MARK``): that row
        was sent after its parent, so a request starting on it has lost the
        first half of a sent turn. The opening is the only place the loss shows
        -- further in, whatever row precedes the run reads as its parent.
        """
        errors: list[str] = []
        open_calls: set[str] = set()
        parents = _tool_parents(messages)
        pending_idless = 0
        opening = next((msg for msg in messages if msg.get("role") != "system"), None)
        if opening is not None and opening.get(WIRE_REPLAYED_MARK):
            errors.append("the conversation opens on a replayed row whose parent is not in it")
        for index, msg in enumerate(messages):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                for tc in msg.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    call_id = str(tc.get("id") or "")
                    if call_id.strip():
                        open_calls.add(call_id)
                    else:
                        pending_idless += 1
            if msg.get("role") == "tool":
                call_id = str(msg.get("tool_call_id") or "")
                if not call_id.strip() and index in parents:
                    pending_idless -= 1
                elif call_id not in open_calls:
                    errors.append(f"tool result {call_id} has no parent assistant tool_call")
                else:
                    open_calls.remove(call_id)
        if pending_idless:
            errors.append(f"idless assistant tool_calls missing results: {pending_idless}")
        if open_calls:
            errors.append(f"assistant tool_calls missing results: {sorted(open_calls)}")
        return errors

    @classmethod
    def _choose_drop(
        cls,
        messages: list[dict[str, Any]],
        ids: list[int],
        protected_ids: set[int],
        index: dict[int, frozenset[int]],
    ) -> tuple[set[int], list[int], list[int]] | None:
        """The next drop: ``(group, remaining, reclosed)`` or None when ``ids`` is empty.

        Whole group, not one id: the closure that selected these ids kept every
        call beside its results, and a drop has to undo it the same way or the
        next request carries an orphan. Re-closing afterwards adds nothing back
        (neither parent nor results are selected any more) and re-anchors the
        history on a user message.

        Ranked by the group a candidate would remove, not by the candidate:
        a group with any protected member is a protected group, so a
        protection boundary that falls inside a parallel-call exchange
        cannot be used to take the protected call out through an unprotected
        result.
        Unprotected groups go first, in selection order,
        skipping one whose removal would re-anchor a protected id out of the
        history; protected groups go only after that, under the same rule;
        when nothing goes cleanly the first candidate goes anyway -- the last
        resort trimming has always had, so a prompt that cannot fit still
        shrinks.
        """
        if not ids:
            return None

        def option(group: set[int]) -> tuple[set[int], list[int], list[int]]:
            remaining = [mid for mid in ids if mid not in group]
            return group, remaining, cls.canonical_ids(messages, remaining)

        def anchored(choice: tuple[set[int], list[int], list[int]]) -> bool:
            _group, remaining, reclosed = choice
            return not (protected_ids & set(remaining)) - set(reclosed)

        # Unprotected groups first, then protected ones, each only if it leaves
        # every other protected id anchored; when nothing goes cleanly the first
        # candidate goes anyway, so a prompt that cannot fit still shrinks.
        # Re-closing walks the whole session, so a group is re-closed only when
        # it is the next that could go, and the search stops at the first clean one.
        seen: set[int] = set()
        protected: list[set[int]] = []
        first: tuple[set[int], list[int], list[int]] | None = None
        for candidate in ids:
            if candidate in seen:
                continue
            group = cls.tool_group(messages, candidate, index)
            seen |= group
            if group & protected_ids:
                protected.append(group)
                continue
            choice = option(group)
            if anchored(choice):
                return choice
            if first is None:
                first = choice
        for group in protected:
            choice = option(group)
            if anchored(choice):
                return choice
            if first is None:
                first = choice
        return first

    # ------------------------------------------------------------------
    # Budget-driven trimming
    # ------------------------------------------------------------------

    @property
    def context_window_tokens(self) -> int:
        """The running turn's window; the one built with, outside a turn.

        A property because this object outlives any number of turns and two
        sessions can be on models of different sizes at once -- an int copied
        at construction answers for whichever session happened to build it.
        """
        return active_window(self._fallback_window)

    @context_window_tokens.setter
    def context_window_tokens(self, tokens: int) -> None:
        self._fallback_window = int(tokens)

    @reuse_prompt_tokenization()
    def trim(
        self,
        *,
        session_messages: list[dict[str, Any]],
        ids: list[int],
        protected_ids: set[int],
        reserved_output: int,
        build_messages: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
        projected: dict[int, list[dict[str, Any]]] | None = None,
    ) -> tuple[list[dict[str, Any]], TrimOutcome]:
        """Close ``ids``, build, and drop until under budget.

        ``build_messages`` maps a history list to the full message list
        (system + history + user) — the caller owns prompt composition
        (segments, working state, router skills), the trimmer only owns
        history selection. Returns the final ``messages`` and a
        :class:`TrimOutcome`.
        """
        canon = self.canonical_ids(session_messages, ids)
        can_see_images, tool_images_ok = replay_gates(self.provider, self.model)
        project = partial(
            self.history_from_ids_with_sources,
            session_messages,
            can_see_images=can_see_images,
            tool_images_ok=tool_images_ok,
            projected=projected,
        )
        history, row_sources = project(canon)
        messages = build_messages(history)

        estimated, source = estimate_prompt_tokens_chain(
            self.provider,
            self.model,
            messages,
            self.get_tool_definitions(),
        )
        max_prompt = max(1, self.context_window_tokens - reserved_output)
        warnings: list[str] = []
        trimmed_ids = list(canon)
        index = _group_index(session_messages)
        while estimated > max_prompt and trimmed_ids:
            choice = self._choose_drop(session_messages, trimmed_ids, protected_ids, index)
            if choice is None:
                break
            group, remaining, reclosed = choice
            for mid in sorted(group):
                label = "protected message" if mid in protected_ids else "message"
                warnings.append(f"dropped {label} {mid} to fit budget")
            for mid in sorted(set(remaining) - set(reclosed)):
                warnings.append(f"dropped message {mid}: nothing before the first remaining user message is kept")
            trimmed_ids = reclosed
            history, row_sources = project(trimmed_ids)
            messages = build_messages(history)
            estimated, source = estimate_prompt_tokens_chain(
                self.provider,
                self.model,
                messages,
                self.get_tool_definitions(),
            )

        # A selection that arrived broken -- a plan naming a result whose parent
        # the session no longer holds -- is not shipped either; each pass drops
        # at least one id, so this ends.
        offenders = self._offenders(session_messages, trimmed_ids, index)
        while offenders:
            trimmed_ids = [mid for mid in trimmed_ids if mid not in offenders]
            for mid in sorted(offenders):
                warnings.append(f"dropped message {mid}: its tool call or result is not in the selection")
            history, row_sources = project(trimmed_ids)
            messages = build_messages(history)
            estimated, source = estimate_prompt_tokens_chain(
                self.provider,
                self.model,
                messages,
                self.get_tool_definitions(),
            )
            offenders = self._offenders(session_messages, trimmed_ids, index)

        return messages, TrimOutcome(
            history=history,
            included_ids=trimmed_ids,
            estimated_tokens=estimated,
            max_prompt_tokens=max_prompt,
            source=source,
            warnings=warnings,
            row_sources=row_sources,
        )


__all__ = ["HistoryTrimmer", "TrimOutcome"]
