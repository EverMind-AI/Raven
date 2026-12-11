"""Turn-scoped state the permission gate reads: who can be asked, and what was
already refused this turn.

Bound by an entrance inside the task that runs the turn (the same discipline as
``ToolRegistry.session_scope``): a request handler's context does not reach the
turn's task, so binding anywhere else binds nothing. A background origin binds
``None`` explicitly rather than leaving the previous turn's capability in the
context.

Sub-agent tasks inherit the parent turn's context by asyncio's own rule, so a
responder bound here can be visible inside a spawned agent's task. That is why
interactivity is not decided by this module alone: a registry built for an
unattended surface carries ``allow_ask=False`` on its gate, which outranks
whatever this context holds.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from raven.contracts.asking import ApprovalResponder, CredentialAsker


@dataclass(frozen=True)
class Refusal:
    """One call the gate turned down, as a reader is owed it.

    ``action`` is the same summary line an approval prompt would have shown and
    ``reason`` the sentence the model was given, so a refusal report and a
    prompt describe one call the same way.
    """

    tool_name: str
    action: str
    reason: str
    source: str = ""


# Stored on an assistant entry the runtime wrote, the same way a blocked action
# is. A free string rather than a spine ``NoticeKind``: nothing emits it live,
# because the turn that owes it has no subscriber to emit to.
UNANSWERED_KIND = "question_unanswered"


@dataclass(frozen=True)
class Unanswered:
    """One question nobody was available to answer.

    ``tool_call_id`` links a native question to the result that can report it.
    A relayed question has no result on this turn and names who asked it.
    """

    question: str
    tool_call_id: str = ""


@dataclass
class PermissionTurn:
    """One turn's approval capability and its refusal memory.

    ``denied_digests`` suppresses re-asking about a call already refused in this
    turn; a later user turn binds a fresh object and gets a fresh boundary.

    ``lapsed_digests`` is the subset nobody actually answered -- a transport that
    went away, or a host that set a ceiling of its own. Both suppress the second
    ask, since a request nobody could answer will be unanswerable again, but they
    are not the same fact, and the sentence the model is given about the second
    ask has to be the true one for the first.

    ``refusals`` is the audit those two sets cannot be: the digests say a call
    was refused, this says which one and why. A surface with no human on it --
    the one-shot ``-m`` path is the case -- has nothing else to read them from,
    and a turn whose mutations were all refused otherwise reports success.

    ``unanswered`` is the same audit for a question. The model is told to
    proceed, and that sentence is not a session event: a reader who opens the
    session later has nothing that says a question was asked.
    """

    responder: ApprovalResponder | None = None
    #: Who can take a credential the user types, bound beside the responder and
    #: on the same terms: only where a person is there to type it.
    credentials: CredentialAsker | None = None
    conversation_id: str = ""
    # The conversation this turn belongs to, when the entrance knows it is not
    # ``conversation_id``: a direct chat runs on the instance's lane, and the
    # conversation is that lane's session. Empty for every other turn, whose
    # conversation_id already is the conversation -- see ``session_key``.
    session: str = ""
    turn_id: str = ""
    # Who this turn speaks for, as the approval prompt names it: the request's
    # origin ("user", "subagent", ...) and, for a sub-agent, the agent's name.
    origin: str = ""
    origin_name: str = ""
    denied_digests: set[str] = field(default_factory=set)
    lapsed_digests: set[str] = field(default_factory=set)
    refusals: list[Refusal] = field(default_factory=list)
    unanswered: list[Unanswered] = field(default_factory=list)
    # Purely presentational: lets a watching surface say "the reviewer is
    # looking at this" instead of an unexplained pause. Never load-bearing --
    # the gate swallows its errors and decides identically without it.
    on_review: Callable[[str, str], Awaitable[None]] | None = None

    @property
    def session_key(self) -> str:
        """The conversation this turn belongs to: the entrance's answer, else its own id.

        A direct chat runs on the instance's lane, ``<session>#<agent>/<handle>``
        (``raven.spine.turn.direct_lane``), and everything a *conversation*
        settles -- its permission mode, its session grants -- is settled per
        conversation and written under the bare session key. Keyed by the lane,
        the two id spaces meet nothing: the conversation's mode never reached
        its direct chats, and a grant made in one of them never reached the
        conversation.

        Only the entrance knows a turn is direct (``req.direct_target``), so it
        is the entrance that hands the session over, the way
        ``raven.rpc.spine`` does with ``session_key_for(req)``. Nothing is split
        here: a person may name a conversation whose key contains the lane
        separator -- ``raven agent --session cli:issue#42`` keeps it as typed --
        and splitting it would merge two conversations into one permission
        scope.
        """
        return self.session or self.conversation_id


_TURN: ContextVar[PermissionTurn | None] = ContextVar("permission_turn", default=None)

# Per-call, not per-turn: the provider call id of the tool call being
# dispatched right now. Set by the loop beside its dispatch, inherited by a
# forwarding tool's nested execute, and read by the gate so an approval frame
# names the row the client already drew.
_TOOL_CALL_ID: ContextVar[str] = ContextVar("permission_tool_call_id", default="")


def start_permission_turn(
    responder: ApprovalResponder | None,
    *,
    conversation_id: str,
    turn_id: str,
    session: str = "",
    on_review: Callable[[str, str], Awaitable[None]] | None = None,
    origin: str = "",
    origin_name: str = "",
    credentials: CredentialAsker | None = None,
) -> PermissionTurn:
    """Bind or revoke the asking capability for the current turn's task.

    Returns the bound object. The gate appends to it from inside the turn's own
    task, where a context bound here is visible and the caller's context is not
    (the scheduler builds the turn's task, so an entrance cannot read its own
    ``current_turn()`` back afterwards). Holding the returned object is how a
    surface reads what the turn refused.
    """
    turn = PermissionTurn(
        responder=responder,
        credentials=credentials,
        conversation_id=conversation_id,
        session=session,
        turn_id=turn_id,
        origin=origin,
        origin_name=origin_name,
        on_review=on_review,
    )
    _TURN.set(turn)
    return turn


def current_turn() -> PermissionTurn:
    """This task's binding, or an unattended one when nothing bound."""
    turn = _TURN.get()
    return turn if turn is not None else PermissionTurn()


def set_current_tool_call_id(tool_call_id: str) -> None:
    """Record which provider call is being dispatched, for the approval frame."""
    _TOOL_CALL_ID.set(tool_call_id or "")


def note_refusal(tool_name: str, action: str, reason: str, source: str = "") -> None:
    """Record a refused call on this task's turn, for whoever reports it.

    Written where the decision is made rather than by the caller, because the
    callers that matter are the ones that cannot see it: a refusal replaces a
    tool's result, so the turn continues and ends the same way it would have
    ended had the call been allowed.

    Nothing bound means nobody to tell: a digests-only turn object is discarded
    on the spot, and the append lands on it and is dropped. That is the
    unattended default and not a leak -- a turn that never bound a capability
    also has no reader waiting for this list.
    """
    current_turn().refusals.append(Refusal(tool_name=tool_name, action=action, reason=reason, source=source))


def note_unanswered(question: str, *, turn: PermissionTurn | None = None, tool_call_id: str = "") -> None:
    """Record a question this turn could not put to anyone.

    ``turn`` is the object captured where the asker was captured. The task that
    answers an ACP question belongs to the connection's read loop, and that
    loop's context is a copy from whichever turn first opened the connection,
    so ``current_turn()`` there is the wrong turn or none at all.
    """
    text = question.strip()
    if not text:
        return
    (turn if turn is not None else current_turn()).unanswered.append(Unanswered(text, tool_call_id))


def unanswered_lines(turn: PermissionTurn | None = None, *, reported_by: frozenset[str] = frozenset()) -> list[str]:
    """The questions ``turn`` could not put to anyone, each once, in order.

    ``reported_by`` holds the ``tool_call_id`` of each tool result whose
    metadata already carries the question's outcome. Those questions are left
    out: the result itself is the record a reader sees.
    """
    seen: list[str] = []
    for item in (turn if turn is not None else current_turn()).unanswered:
        text = item.question.strip()
        if text and text not in seen and item.tool_call_id not in reported_by:
            seen.append(text)
    return seen


def unanswered_filing(reported_by: frozenset[str] = frozenset()) -> tuple[str, dict[str, str]] | None:
    """The assistant entry to file for this task's unanswered questions.

    ``reported_by`` is forwarded to :func:`unanswered_lines`, so a question
    already reported on a tool result is not repeated in the notice. ``None``
    when there are none. The text is what the next turn's model reads; the
    notice is what a reopened session draws instead of that prose.
    """
    lines = unanswered_lines(reported_by=reported_by)
    if not lines:
        return None
    detail = "\n".join(lines)
    text = (
        "These questions went unanswered because nobody was available to answer them. "
        "The turn continued with best judgment:\n" + detail
    )
    return text, {"kind": UNANSWERED_KIND, "detail": detail}


def current_tool_call_id() -> str:
    return _TOOL_CALL_ID.get()


__all__ = [
    "PermissionTurn",
    "Refusal",
    "UNANSWERED_KIND",
    "Unanswered",
    "current_tool_call_id",
    "current_turn",
    "note_refusal",
    "note_unanswered",
    "set_current_tool_call_id",
    "start_permission_turn",
    "unanswered_filing",
    "unanswered_lines",
]
