"""The asking papers: turn-scoped capabilities a host lends the tools.

A tool that has to put a question to the user, ask approval for one exact
command, or hand a prompt to whoever is driving the session, types against one
of these shapes. The concrete brokers live with the transport that constructs
them (the RPC surface, the gateway's channels, the ACP host) and are injected
at assembly; nothing here imports a machine.

The host side of the same seam is here too: what a tool exposes for an entrance
to lend it a capability for one turn (``SupportsDirectAsk``; approval binds the
turn-scoped permission context instead of any tool). An entrance probes for
that shape, never for the class
-- a shelf may seat another Tool implementation, and the entrance must not care.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from raven.contracts.permissions import ApprovalOutcome


class ApprovalResponder(Protocol):
    """Turn-scoped capability that can approve one exact action.

    ``command`` is the action as the human should read it -- a shell command
    verbatim, any other tool as a short action line. The rest is what a richer
    surface draws the prompt from: ``kind`` picks the layout, ``family`` the
    wording, ``origin`` / ``origin_name`` say who is asking (the main agent or
    a named sub-agent), and ``evidence`` is the tool's own account of the call
    (the command and its directory, a path and a diff, an MCP tool's input). A
    transport may ignore all of them but ``needs_person``, which one answering on
    nobody's behalf refuses. A refusal that continues the turn and the one click that
    ends it are told apart (:class:`~raven.contracts.permissions.ApprovalChoice`); every
    transport failure and timeout must come back as a deny, never as an exception.
    """

    async def await_approval(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        tool_call_id: str,
        command: str,
        description: str,
        suggested_pattern: str = "",
        kind: str = "",
        family: str = "",
        origin: str = "",
        origin_name: str = "",
        evidence: dict[str, Any] | None = None,
        needs_person: bool = False,
    ) -> ApprovalOutcome: ...


class Asker(Protocol):
    async def ask(
        self,
        prompt: str,
        choices: list[str] | None,
        conversation_id: str,
        *,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str | None: ...


class QuestionResponder(Protocol):
    """Turn-scoped capability that can put questions to the user and await
    answers.

    The paper the tools type against -- the concrete broker lives with the
    transport that constructs it and is injected at assembly (mirror of
    ``ApprovalResponder`` in ``shell.py``). Structural: no machine imports
    this, nothing here imports a machine.

    ``await_question`` returns the question's fail-safe default when nobody
    answers, as a :class:`TimedOutAnswer` when the wait itself ran out of time.
    Cancelling the calling task itself raises ``CancelledError`` instead: a
    stopped turn has no loop left to hand a string to.
    """

    async def await_question(
        self,
        conversation_id: str,
        *,
        prompt: str,
        choices: list[str] | None = None,
        default: str = "",
        timeout_s: float | None = None,
        header: str = "",
        recommended: str = "",
        multi_select: bool = False,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str: ...


class TimedOutAnswer(str):
    """The prompt's default, returned because the wait ran out of time.

    A ``str`` subclass on purpose: every caller that fails safe keeps reading a
    string, while the layer that has to tell a real timeout from another empty
    outcome tests for this type instead of reconstructing the reason from a
    clock read -- a comparison the platform's timer resolution can lose.
    """


@runtime_checkable
class SupportsDirectAsk(Protocol):
    """A tool that can put one host-side question to the user outside a model
    tool call.

    What the turn's ``Asker`` is adapted from: the entrance probes whatever sits
    at ``ask_user`` for this shape, and a tool without it leaves the turn with no
    asker, so a sub-agent's question declines rather than reaching a method the
    tool does not have. ``None`` from ``ask_direct`` means the round-trip is
    structurally unavailable; ``""`` is the user's non-answer when the question
    fails safe. Cancelling the calling task raises ``CancelledError`` rather
    than answering it.
    """

    async def ask_direct(
        self,
        prompt: str,
        choices: list[str] | None,
        conversation_id: str,
        timeout_s: float | None = None,
        *,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str | None: ...


class CredentialOutcome(StrEnum):
    """What became of a credential the user was asked to type."""

    SAVED = "saved"
    #: Declined, left empty, timed out, or the request went away unanswered.
    SKIPPED = "skipped"


@dataclass(frozen=True)
class CredentialRequest:
    """One credential for the user to type where the model cannot read it.

    ``target`` names where the value is written, as ``<sink>:<reference>``
    (``config:tools.web.providers.tavily.apiKey``, ``channel:telegram.token``).
    The host resolves it against the sinks it serves; the model never sees the
    value, and the value never reaches a tool result, a log or a transcript.
    """

    target: str
    #: What the card calls it: "Tavily API key".
    label: str
    #: One sentence on what it is for, when the label does not say.
    note: str = ""
    #: A value is already set, so what the user types replaces it.
    replaces: bool = False


class CredentialAsker(Protocol):
    """Turn-scoped capability that asks the user to type a credential.

    Bound only where a surface can show a masked field for it (the page); a turn
    without one must tell the user where to enter it instead. Every failure,
    timeout and dismissal comes back as ``SKIPPED``, never as an exception.
    """

    async def request_credential(
        self, *, conversation_id: str, turn_id: str, request: CredentialRequest
    ) -> CredentialOutcome: ...


__all__ = [
    "ApprovalResponder",
    "Asker",
    "CredentialAsker",
    "CredentialOutcome",
    "CredentialRequest",
    "QuestionResponder",
    "SupportsDirectAsk",
    "TimedOutAnswer",
]
__tier__ = "contract"
