"""Cumulative counts of the hub skills this machine has searched and used.

The Skill Hub routing box answers "how many skills have I searched / used",
which no hub endpoint reports: both are local facts about this machine, kept
as two de-duplicated id sets in one small JSON file beside the workspace skill
pool. Counting is by skill rather than by call, so a skill that came back on
twenty searches still reads as one.

Recording is best effort and never raises into the caller: a counter that
cannot be written must not fail a search or a skill use.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path

from raven.utils.atomic_io import atomic_read_text, atomic_update

logger = logging.getLogger(__name__)

USAGE_FILE = "skillhub-usage.json"

_KEYS = ("searched", "used")


def _path(root: Path) -> Path:
    return Path(root) / USAGE_FILE


def _parse(raw: str | None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {key: set() for key in _KEYS}
    if not raw:
        return out
    try:
        data = json.loads(raw)
    except ValueError:
        return out
    if not isinstance(data, dict):
        return out
    for key in _KEYS:
        values = data.get(key)
        if isinstance(values, list):
            out[key] = {v for v in values if isinstance(v, str) and v}
    return out


def _record(root: Path, key: str, names: Iterable[str]) -> None:
    wanted = {name for name in (str(n).strip() for n in names) if name}
    if not wanted:
        return

    def _update(current: str | None) -> tuple[str | None, None]:
        sets = _parse(current)
        before = len(sets[key])
        sets[key] |= wanted
        if len(sets[key]) == before:
            return None, None
        return json.dumps({k: sorted(v) for k, v in sets.items()}, ensure_ascii=False, indent=1), None

    try:
        atomic_update(_path(root), _update)
    except OSError:
        logger.warning("failed to record skillhub usage in %s", _path(root), exc_info=True)


def record_searched(ids: Iterable[str], *, root: Path) -> None:
    """Count every hub skill one search answered with, once each."""
    _record(root, "searched", ids)


def record_used(name: str, *, root: Path) -> None:
    """Count one skill the agent actually used, once."""
    _record(root, "used", [name])


def counts(*, root: Path) -> dict[str, int]:
    """How many distinct skills this machine has searched and used so far."""
    try:
        raw = atomic_read_text(_path(root))
    except OSError:
        logger.warning("failed to read skillhub usage from %s", _path(root), exc_info=True)
        return {key: 0 for key in _KEYS}
    sets = _parse(raw)
    return {key: len(sets[key]) for key in _KEYS}


__all__ = ["USAGE_FILE", "counts", "record_searched", "record_used"]
