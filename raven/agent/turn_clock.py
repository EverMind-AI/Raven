"""The wall-clock deadline of the turn running in this task, for tools that must fit inside it.

The loop reads a turn's own budgets once, at turn start, and checks that
deadline between iterations -- never mid-call, because cancelling a call in
flight throws away a finished generation. A tool that can run for minutes is
the one place that overrun is actually spent, so it needs the same deadline.
A one-shot budget is the exception its launcher docs describe: the wrap-up
moment ends the model call in flight, and the phase deadlines bound the tools
and the wrap-up judgement, because the time reserved for reporting and
persistence cannot be spent waiting on a generation.

Set once per turn, the way the tool registry records the turn's channel: a turn
with no clock sets ``None``, so a value cannot survive into the next turn of the
same task. Each turn runs in its own task, and a task starts from the value its
creator held -- the scheduler, which never runs a turn body -- so a turn never
inherits another's clock.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from raven.token_wise import usage_context
from raven.utils.atomic_io import locked_append

_DEADLINE: ContextVar[float | None] = ContextVar("raven_turn_deadline", default=None)
_SESSION: ContextVar[str] = ContextVar("raven_turn_session", default="")
_EXECUTION: ContextVar[str | None] = ContextVar("raven_turn_execution", default=None)
ONE_SHOT_BUDGET_ENV = "RAVEN_ONE_SHOT_BUDGET"
ONE_SHOT_USAGE_DIR_ENV = "RAVEN_ONE_SHOT_USAGE_DIR"


@dataclass(frozen=True)
class OneShotBudget:
    """Absolute monotonic times shared by the launcher and its CLI subprocess."""

    wrap_up_at: float
    work_until: float
    report_until: float

    @classmethod
    def for_timeout(cls, started: float, seconds: float, wrap_up_margin: float) -> OneShotBudget:
        end = started + seconds
        wrap_up = min(wrap_up_margin, seconds * 0.4)
        finalize = min(30, wrap_up / 2)
        persist = min(10, finalize * 2 / 3)
        return cls(end - wrap_up, end - finalize, end - persist)

    def encode(self) -> str:
        return json.dumps([self.wrap_up_at, self.work_until, self.report_until])

    @classmethod
    def decode(cls, raw: str) -> OneShotBudget:
        if len(raw) > 200:
            raise ValueError("Invalid one-shot deadline")
        values = json.loads(raw)
        if (
            not isinstance(values, list)
            or len(values) != 3
            or not all(type(value) in (int, float) and math.isfinite(value) for value in values)
            or not 0 < values[0] < values[1] < values[2]
        ):
            raise ValueError("Invalid one-shot deadline")
        return cls(*values)


_ONE_SHOT: ContextVar[OneShotBudget | None] = ContextVar("raven_one_shot_budget", default=None)


@contextmanager
def one_shot_budget_scope(budget: OneShotBudget | None) -> Iterator[None]:
    token = _ONE_SHOT.set(budget)
    try:
        yield
    finally:
        _ONE_SHOT.reset(token)


def one_shot_budget() -> OneShotBudget | None:
    return _ONE_SHOT.get()


async def record_phase(phase: str, turn_started_at: float) -> None:
    directory = usage_context.telemetry_dir()
    if directory is None:
        return
    # One file serves every turn of the process, sub-agents included, so a row
    # names the turn it measured: elapsed milliseconds alone would not say which.
    row = json.dumps(
        {
            "phase": phase,
            "elapsed_ms": int((time.monotonic() - turn_started_at) * 1000),
            "session_key": session_key() or None,
            "execution_id": execution_id(),
        }
    )
    path = Path(directory) / "one-shot-timing.jsonl"

    def append() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        locked_append(path, [row])

    try:
        async with asyncio.timeout(0.25):
            await asyncio.to_thread(append)
    except (OSError, TimeoutError):
        logger.debug("Could not record one-shot deadline timing")


def set_deadline(deadline: float | None) -> None:
    """Record when this turn must be finished, as a ``time.monotonic()`` value."""
    _DEADLINE.set(deadline)


def set_session(session_key: str) -> None:
    """Record which session this turn serves, for work that outlives the call."""
    _SESSION.set(session_key)


def session_key() -> str:
    """The session this turn serves, or "" outside a turn."""
    return _SESSION.get()


def execution_id() -> str | None:
    """The delegation whose commands this turn owns, when it has one."""
    return _EXECUTION.get()


def set_execution_id(value: str | None) -> None:
    """Bind this turn's delegated execution for background command custody."""
    _EXECUTION.set(value)


@contextmanager
def execution_scope(session: str, value: str | None) -> Iterator[None]:
    """Bind a nested backend's command ownership until its own call returns."""
    session_token = _SESSION.set(session)
    execution_token = _EXECUTION.set(value)
    try:
        yield
    finally:
        _EXECUTION.reset(execution_token)
        _SESSION.reset(session_token)


def remaining() -> float | None:
    """Seconds left in this turn, or ``None`` when it has no clock."""
    deadline = _DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())
