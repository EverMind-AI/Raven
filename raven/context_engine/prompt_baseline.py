"""File shared prompt baselines and their next-turn refresh points in the session log."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from uuid import uuid4

PROMPT_BASELINE_FIELD = "_prompt_baseline"
AGENT_ROSTER_SOURCE = "agent_roster"


def _records(
    messages: Sequence[dict[str, Any]], log_id: str | None
) -> Iterator[tuple[int, str | None, Mapping[str, Any], int | None, str | None]]:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "user":
            continue
        record = message.get(PROMPT_BASELINE_FIELD)
        if isinstance(record, dict) and record.get("log_id") == log_id:
            refresh = record.get("refresh")
            snapshots = record.get("snapshots")
            generation = record.get("generation")
            scope = record.get("scope")
            yield (
                index,
                refresh if isinstance(refresh, str) else None,
                snapshots if isinstance(snapshots, dict) else {},
                generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
                scope if isinstance(scope, str) else None,
            )
            continue
        legacy = message.get("_agent_roster")
        if isinstance(legacy, dict) and legacy.get("log_id") == log_id:
            refresh = f"legacy:{message.get('_row_id', index)}" if legacy.get("refresh") is True else None
            snapshots = {AGENT_ROSTER_SOURCE: legacy["agents"]} if "agents" in legacy else {}
            yield index, refresh, snapshots, None, None


def latest_prompt_refresh(messages: Sequence[dict[str, Any]], log_id: str | None) -> str | None:
    """Identity of the last recorded compaction in this log."""
    return next((refresh for _, refresh, _, _, _ in _records(messages, log_id) if refresh is not None), None)


def latest_prompt_generation(
    messages: Sequence[dict[str, Any]], log_id: str | None, scope: str | None = None
) -> int | None:
    """The durable compaction generation the last refresh record was filed
    against, or ``None`` when no record carries one.

    Generations are counted per session revision scope, so with a scope
    only a record filed in that scope counts: an undo starts a new scope
    whose first compaction reuses generation 1 without having recorded it.
    """
    for _, _, _, gen, record_scope in _records(messages, log_id):
        if gen is None or (scope is not None and record_scope != scope):
            continue
        return gen
    return None


def saved_prompt_snapshot(messages: Sequence[dict[str, Any]], log_id: str | None, source: str) -> tuple[Any, bool]:
    """The source's last snapshot and whether it is due for recapture."""
    snapshot, refresh_pending, _index = saved_prompt_snapshot_with_index(messages, log_id, source)
    return snapshot, refresh_pending


def saved_prompt_snapshot_with_index(
    messages: Sequence[dict[str, Any]], log_id: str | None, source: str
) -> tuple[Any, bool, int | None]:
    """The source's last snapshot, its recapture flag, and the row that filed it."""
    refresh_pending = False
    for index, refresh, snapshots, _gen, _scope in _records(messages, log_id):
        # A snapshot on the compaction turn itself describes the old prompt.
        refresh_pending = refresh_pending or refresh is not None
        if source in snapshots:
            return snapshots[source], refresh_pending, index
    return None, refresh_pending, None


def record_prompt_baseline(
    message: dict[str, Any],
    log_id: str | None,
    *,
    snapshots: Mapping[str, Any] | None = None,
    compacted: bool = False,
    generation: int | None = None,
    scope: str | None = None,
) -> bool:
    """File captures and mark compaction for the next assembly, keeping the current turn intact."""
    if message.get("role") != "user" or (not snapshots and not compacted):
        return False
    record = message.get(PROMPT_BASELINE_FIELD)
    if not isinstance(record, dict) or record.get("log_id") != log_id:
        record = {"log_id": log_id}
        message[PROMPT_BASELINE_FIELD] = record
    if snapshots:
        stored = record.get("snapshots")
        record["snapshots"] = {**(stored if isinstance(stored, dict) else {}), **snapshots}
    if compacted and "refresh" not in record:
        record["refresh"] = uuid4().hex
    if generation is not None:
        record["generation"] = generation
    if scope is not None:
        record["scope"] = scope
    return True
