"""The saved history window and the preceding request available for prefix reuse."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from raven.context_engine.history.compacting.writer import MessageKey, RequestRecord
from raven.context_engine.history_trimmer import HistoryTrimmer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from raven.context_engine.history_trimmer import TrimOutcome


@dataclass(frozen=True)
class HistoryWindow:
    message_count: int
    gates: tuple[bool, bool]
    call_args_limit: int
    rows: dict[int, list[dict[str, Any]]]
    pruned: frozenset[int] = frozenset()
    checkpoint_id: str | None = None
    checkpoint_message: dict[str, Any] | None = None
    inline_refs: bool = False

    @classmethod
    def from_trim(
        cls,
        outcome: TrimOutcome,
        *,
        message_count: int,
        gates: tuple[bool, bool],
        call_args_limit: int,
        rewritten: frozenset[int],
        checkpoint_id: str | None,
        checkpoint_message: dict[str, Any] | None,
        inline_refs: bool,
    ) -> HistoryWindow:
        rows = _group_rows(outcome.history, outcome.row_sources, outcome.included_ids)
        return cls(
            message_count,
            gates,
            call_args_limit,
            rows,
            rewritten & rows.keys(),
            checkpoint_id,
            checkpoint_message,
            inline_refs,
        )

    def append(self, session: list[dict[str, Any]]) -> HistoryWindow:
        if len(session) == self.message_count:
            return self
        ids = range(self.message_count, len(session))
        messages, sources = HistoryTrimmer.history_from_ids_with_sources(
            session, list(ids), can_see_images=self.gates[0], tool_images_ok=self.gates[1]
        )
        return replace(self, message_count=len(session), rows={**self.rows, **_group_rows(messages, sources, ids)})

    def projected(
        self, gates: tuple[bool, bool], call_args_limit: int, rewritten: frozenset[int]
    ) -> dict[int, list[dict[str, Any]]]:
        if gates != self.gates:
            return {}
        changed = self.pruned ^ rewritten
        if call_args_limit != self.call_args_limit:
            changed |= self.pruned
        return {index: rows for index, rows in self.rows.items() if index not in changed}

    def to_payload(self) -> dict[str, Any]:
        return {
            "message_count": self.message_count,
            "gates": list(self.gates),
            "call_args_limit": self.call_args_limit,
            "rows": list(self.rows.items()),
            "pruned": sorted(self.pruned),
            "checkpoint_id": self.checkpoint_id,
            "checkpoint_message": self.checkpoint_message,
            "inline_refs": self.inline_refs,
        }

    @classmethod
    def from_payload(cls, raw: Any, *, message_count: int) -> HistoryWindow | None:
        if not isinstance(raw, dict):
            return None
        count = raw.get("message_count")
        gates = raw.get("gates")
        call_args_limit = raw.get("call_args_limit")
        rows = raw.get("rows")
        pruned = raw.get("pruned")
        if (
            type(count) is not int
            or not 0 <= count <= message_count
            or not isinstance(gates, list)
            or len(gates) != 2
            or not all(isinstance(value, bool) for value in gates)
            or type(call_args_limit) is not int
            or not isinstance(rows, list)
            or not isinstance(pruned, list)
            or not all(type(index) is int and 0 <= index < count for index in pruned)
        ):
            return None
        projected: dict[int, list[dict[str, Any]]] = {}
        for entry in rows:
            if not isinstance(entry, list) or len(entry) != 2:
                return None
            index, group = entry
            if type(index) is not int or not 0 <= index < count or not _messages(group):
                return None
            projected[index] = group
        checkpoint_id = raw.get("checkpoint_id")
        checkpoint = raw.get("checkpoint_message")
        return cls(
            count,
            (gates[0], gates[1]),
            call_args_limit,
            projected,
            frozenset(pruned),
            checkpoint_id if isinstance(checkpoint_id, str) else None,
            checkpoint if isinstance(checkpoint, dict) and checkpoint.get("role") == "user" else None,
            raw.get("inline_refs") is True,
        )


def _group_rows(
    messages: Sequence[dict[str, Any]], sources: Sequence[int], ids: Sequence[int]
) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for message, source in zip(messages, sources, strict=True):
        grouped.setdefault(ids[source], []).append(deepcopy(message))
    return grouped


def request_payload(record: RequestRecord) -> dict[str, Any]:
    return {
        "messages": list(record.messages),
        "keys": list(record.keys),
        "model": record.model,
        "tools": None if record.tools is None else list(record.tools),
    }


def request_from_payload(raw: Any, *, message_count: int) -> RequestRecord | None:
    if not isinstance(raw, dict):
        return None
    messages, keys, model, tools = (raw.get(field) for field in ("messages", "keys", "model", "tools"))
    if (
        not _messages(messages)
        or not isinstance(keys, list)
        or len(keys) != len(messages)
        or not isinstance(model, str)
    ):
        return None
    if tools is not None and (not isinstance(tools, list) or not all(isinstance(tool, dict) for tool in tools)):
        return None
    restored = []
    for key in keys:
        parsed = _message_key(key, message_count)
        if parsed is None:
            return None
        restored.append(parsed)
    return RequestRecord(tuple(messages), tuple(restored), model, None if tools is None else tuple(tools))


def _message_key(key: Any, message_count: int) -> MessageKey | None:
    if not isinstance(key, list) or len(key) != 2:
        return None
    kind, value = key
    if kind in ("system", "user", "checkpoint") and isinstance(value, str):
        return kind, value
    if kind == "session" and type(value) is int and 0 <= value < message_count:
        return kind, value
    return None


def _messages(rows: Any) -> bool:
    """Whether ``rows`` is a non-empty list of dicts that each carry a string role.

    One predicate guards both the window's projection groups and the preceding
    request's message list, so requiring a non-empty list also makes
    ``request_from_payload`` refuse an empty one: neither can project anything.
    """
    return (
        isinstance(rows, list)
        and bool(rows)
        and all(isinstance(row, dict) and isinstance(row.get("role"), str) for row in rows)
    )
