"""How one delegated run ended: the Run Ending record and its classifier.

A run -- a spawn, a direct chat turn, a DAG node attempt, a remote pick-up --
ends in one place, and that place knows the exception or the reply plus what the
run's lane reported on its ``RunActivity``. ``classify_ending`` turns those into
one ``RunEnding``, written once beside the status the run record already carries.
The status values each surface writes do not change; the record says what a
status cannot: whether the task reached the agent, why an answered run may not
be finished, and which kind of failure this was.

A fact a lane cannot report is absent from the record, never ``False``. When
``delivered`` is unknown the classifier names neither ``not_started`` nor
``lost``, and an exception the rules below do not name is ``failed``, never an
answered kind.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

from raven.contracts.subagent_backend import SubagentActionAbortedError, SubagentNoAnswerError

EndingKind = Literal[
    "answered",
    "answered_unsettled",
    "partial",
    "no_answer",
    "agent_error",
    "not_started",
    "lost",
    "timed_out",
    "aborted",
    "cancelled",
    "handed_off",
    "failed",
]

DETAIL_MAX_CHARS = 500

# Matched by class name along the MRO, so loading this module does not load the
# ACP or CLI backends. The tests raise the real classes, so a rename fails them.
_NO_ANSWER = frozenset({"AcpEmptyTurnError"})
_TIMED_OUT = frozenset({"AcpTimeoutError", "CliAgentTimeoutError", "TimeoutError"})
_AGENT_ERROR = frozenset({"AcpRemoteError"})
_CONNECTION = frozenset({"AcpConnectionError"})

# Settle endings that did not see the run's background work end.
_UNSETTLED = frozenset({"ceiling", "deadline", "connection", "error"})


@dataclass(frozen=True)
class RunEnding:
    """How one delegated run ended, and the lane facts that decided it."""

    kind: EndingKind
    cause: str
    delivered: bool | None = None
    detail: str | None = None
    stop_reason: str | None = None
    settle: str | None = None
    still_running: tuple[str, ...] = ()
    exit_code: int | None = None
    output_limited: bool = False

    def as_meta(self) -> dict[str, Any]:
        """The record as ``meta.json`` keeps it, with unreported facts left out."""
        meta: dict[str, Any] = {"kind": self.kind, "cause": self.cause}
        if self.delivered is not None:
            meta["delivered"] = self.delivered
        if self.detail:
            meta["detail"] = self.detail
        if self.stop_reason is not None:
            meta["stop_reason"] = self.stop_reason
        if self.settle is not None:
            meta["settle"] = self.settle
        if self.still_running:
            meta["still_running"] = list(self.still_running)
        if self.exit_code is not None:
            meta["exit_code"] = self.exit_code
        if self.output_limited:
            meta["output_limited"] = True
        return meta


def classify_ending(
    error: BaseException | None,
    run: Any = None,
    *,
    left: bool = False,
    host_interrupted: bool = False,
    dispatched: bool = True,
    reason: str | None = None,
) -> RunEnding:
    """The Run Ending of a run that raised ``error``, or returned a reply when it is None.

    ``run`` is the run's ``RunActivity``, or None when collection never opened.
    ``left`` is a cancel of a run that goes on on its registered machine;
    ``host_interrupted`` an attempt the host interrupted; ``dispatched`` False
    a run whose backend was never called; ``reason`` a cancel's stated reason.
    """
    delivered = getattr(run, "delivered", None)
    if delivered is None and not dispatched:
        delivered = False
    facts: dict[str, Any] = {
        "delivered": delivered,
        "stop_reason": getattr(run, "stop_reason", None),
        "settle": getattr(run, "settle", None),
        "still_running": tuple(getattr(run, "still_running", None) or ()),
        "exit_code": getattr(run, "exit_code", None),
        "output_limited": bool(getattr(run, "output_limited", False)),
    }
    if error is None:
        kind, cause = _answered(facts)
        return RunEnding(kind=kind, cause=cause, **facts)
    kind, cause = _failed(error, facts, left=left, host_interrupted=host_interrupted)
    return RunEnding(kind=kind, cause=cause, detail=_one_line(reason or str(error)), **facts)


def picked_up_ending(ok: bool, reply: str) -> RunEnding:
    """The Run Ending of a run a stopped process left on its machine, as the next start concluded it.

    The task reached the agent before the process stopped. Nothing of the lane's
    facts survives the restart, and the settle is not resumed, so the pick-up's
    own outcome is all the record has.
    """
    if ok:
        return RunEnding(kind="answered", cause="picked_up", delivered=True)
    return RunEnding(kind="failed", cause="picked_up", delivered=True, detail=_one_line(reply))


def _answered(facts: dict[str, Any]) -> tuple[EndingKind, str]:
    stop_reason = facts["stop_reason"]
    # A cut answer outranks an unsettled one: it is the fact a judge needs first.
    if stop_reason not in (None, "end_turn"):
        return "partial", "stop_reason"
    if facts["settle"] in _UNSETTLED:
        return "answered_unsettled", "settle"
    return "answered", "end_turn" if stop_reason == "end_turn" else "returned"


def _failed(
    error: BaseException, facts: dict[str, Any], *, left: bool, host_interrupted: bool
) -> tuple[EndingKind, str]:
    names = {cls.__name__ for cls in type(error).__mro__}
    cause = type(error).__name__
    if isinstance(error, asyncio.CancelledError):
        return ("handed_off", "left_on_machine") if left else ("cancelled", cause)
    if host_interrupted:
        return "cancelled", "host_interrupt"
    if isinstance(error, SubagentActionAbortedError):
        return "aborted", cause
    if facts["delivered"] is False:
        return "not_started", cause
    if isinstance(error, SubagentNoAnswerError) or names & _NO_ANSWER:
        return "no_answer", cause
    # Before the exit code: a timed-out invocation was killed, and the code still
    # on the record is an earlier invocation's.
    if names & _TIMED_OUT:
        return "timed_out", cause
    if names & _AGENT_ERROR:
        return "agent_error", cause
    exit_code = facts["exit_code"]
    if exit_code is not None and exit_code < 0:
        return "lost", cause
    if exit_code:
        return "agent_error", cause
    if names & _CONNECTION and facts["delivered"] is True:
        return "lost", cause
    return "failed", cause


def _one_line(text: str) -> str | None:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return None
    return line if len(line) <= DETAIL_MAX_CHARS else line[: DETAIL_MAX_CHARS - 3] + "..."


__all__ = ["DETAIL_MAX_CHARS", "EndingKind", "RunEnding", "classify_ending", "picked_up_ending"]
