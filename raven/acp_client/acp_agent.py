"""Third-party ACP agent backend: one ``session/prompt`` on a pooled connection.

The counterpart of :mod:`raven.agent.subagent.backends.cli_agent`. Where that one
spawns a process per task and parses whatever the CLI prints, this one keeps a
connection (owned by :mod:`raven.acp_client.pool`) and delivers the task as a
request on it.

Two consequences worth stating, because they are what the transport buys:

- The agent's intermediate work arrives as ``session/update`` notifications while
  the task runs, instead of being reconstructed from stdout afterwards. It is
  recorded on this backend's own tracing span and in the run's own activity
  record (:mod:`raven.agent.subagent.activity`) rather than returned, so neither
  ``spawn`` nor ``run_subagent_dag`` has to change to carry it.
- Those notifications are the run as a reader wants it, not everything that
  crossed the wire. The whole exchange -- the agent's own requests and what raven
  answered, raven's outbound frames, notifications no session was listening for,
  stderr -- is written by :mod:`raven.acp_client.journal` for the life of the
  connection, and each call records the byte range it occupied there.
- Resuming is the agent's own ``session/load``, or ``session/resume`` where that is
  the one it declares, not a second command template, so whether an agent *can*
  resume is read from its handshake instead of inferred from a config field a
  human filled in.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import threading
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.acp_client import background_settle, protocol, remote, remote_runs
from raven.acp_client import client as client_mod
from raven.acp_client.acp_dialects import AcpDialect, ToolCall, agent_info, agent_version, dialect_for
from raven.acp_client.ask_user import AskUserResponder, clarify_responder
from raven.acp_client.background_settle import RAW_MESSAGE_METHOD, BackgroundSettle, wake_marker
from raven.acp_client.capabilities import (
    CapabilitySnapshot,
    close_offered,
    read_session_current_mode,
    read_session_current_model,
    read_session_effort,
    relearn_session_menus,
    reopens_sessions,
    report_now_offered,
    steer_offered,
)
from raven.acp_client.client import is_draining
from raven.acp_client.elicitor import Elicitor
from raven.acp_client.leftovers import process_identity
from raven.acp_client.permissions import PERMISSION_METHOD
from raven.acp_client.pool import (
    get_pool,
    set_session_forget,
    set_session_forget_slot,
    set_session_owner_note,
    set_session_state_empty,
    set_session_state_forget,
)
from raven.acp_client.protocol import (
    REPORT_NOW_PROMPT_KEY,
    REPORTED_EARLY_KEY,
    SESSION_MCP_CAPABILITY,
    STEER_METHOD,
    AcpBusyError,
    AcpConnectionError,
    AcpError,
    AcpRemoteError,
    AcpTimeoutError,
)
from raven.acp_client.turn_events import ANSWER_UPDATES, THOUGHT_UPDATES, USER_UPDATES, TurnEvents
from raven.agent.subagent import activity, github_copilot
from raven.agent.subagent.attachments import attachment_blocks
from raven.agent.subagent.backends import lent_key_env, turn_rows
from raven.agent.subagent.backends.base import bounded_delta, clamp_output
from raven.agent.subagent.backends.env import login_shell_env, merge_env
from raven.agent.subagent.backends.observability import (
    LiveSteps,
    external_agent_span,
    record_events,
    record_frames,
    record_outcome,
    record_session,
)
from raven.agent.subagent.instances import InstanceRegistry, get_registry, instance_generation
from raven.agent.subagent.live_control import stop_requested
from raven.agent.subagent.mcp_grant import McpDispatchError, McpGrant, McpSource, acp_target, resolve_grant
from raven.agent.tools.removals import RemovalWatch
from raven.agent.tools.snapshot import take as take_snapshot
from raven.agent.turn_report import REPORT_INSTRUCTION
from raven.config.agent_names import canonical_agent_name, is_mirasim_preset_name
from raven.contracts.path_policy import CONFIG_FILENAME, HOME_ENV_VAR
from raven.contracts.subagent_backend import SubagentActionAbortedError
from raven.contracts.tool import FileChange
from raven.home import raven_home, subagent_role_env
from raven.mcp.endpoint import McpEndpoints, bridge_command
from raven.ops import remote_path
from raven.providers.usage import reported_cost, token_count
from raven.spine.message import Media
from raven.utils.paths import safe_path_segment
from raven.utils.pid import pid_alive

if TYPE_CHECKING:
    from raven.acp_client.gateway_dispatch import GatewayDispatch
    from raven.acp_client.gateway_runtime import OpenCodeBinding
    from raven.contracts.llm_provider import LLMProvider

# A tool call ends whatever message was being written: an agent that says what
# it is about to do, runs a command and then reports back has sent two messages,
# and the protocol marks the boundary only by what came between them. Thoughts
# and usage updates are deliberately not here -- neither ends a message, and
# breaking on one would split a single reply mid-sentence. An update that says
# its call is pending or in progress is passed over for the same reason.
_BREAKING_UPDATES = ("tool_call", "tool_call_update")
_MESSAGE_BREAK = "\n\n"

_SESSION_CLOSE_S = 10.0
"""How long ``session/close`` may take while a cancelled turn is stopped.

A ceiling, not an expectation: the release cancels and drains the session and
answers ``{}``. Kept apart from the cancel budget because it is a different
operation -- ``session/cancel`` ends the turn, ``session/close`` releases the
session and the work it owns.
"""


def _uploads_root() -> Path | None:
    """The host's agent home, where the page deposits uploads; None when no config loads."""
    try:
        from raven.config import load_config

        return Path(load_config().workspace_path)
    except Exception:
        return None


@dataclass(frozen=True)
class _Lent:
    """A machine row's endpoints, opened here and paired on the link: the stanzas are rendered once the agent's task is known."""

    paths: dict[str, str]
    """By server name, the socket of the endpoint opened for this dispatch."""


@dataclass(frozen=True)
class _OnMachine:
    """One dispatch's place on its machine, resolved through the machine's Raven node."""

    target: remote.Machine
    root: str
    """Where the agent process starts there: the entry's ``remoteCwd`` or the default, as written."""
    session_cwd: str
    """The session's directory under the root, made there and resolved to an absolute path."""
    since: float
    """The machine's clock as the session directory was made: what counts as the session's output comes after."""
    link: Any
    """The machine's node pool, for the files sent there and brought back."""
    launcher: Callable[[], Awaitable[Any]]
    """Starts the agent through the node; what the pool runs the connection over."""
    managed: GatewayDispatch | None = None


class AcpEmptyTurnError(RuntimeError):
    """The agent finished a turn without producing anything usable.

    Its own name because the cause is almost never visible in the protocol:
    measured on ``hermes acp``, a provider ``HTTP 401`` still returned
    ``stopReason: "end_turn"`` and reported the failure only on stderr. So a turn
    with no content is treated as a failure and the stderr tail carried with it.

    Also raised for a turn that DID say something and still answered nothing:
    one that ends on a failed tool call, having narrated only its plan to make
    the call. Same outcome for the caller -- nothing usable came back -- and
    without this it was reported as a completed run whose result was the plan.

    ``tokens`` and ``agent_version`` are what the agent's own answer carried and
    what the handshake reported: the first says whether a model call ran at all
    (a turn that produced nothing and spent nothing never reached the model),
    and the second is the build that was asked. Both are facts the protocol
    does carry, where the reason does not -- and a caller that has to name a
    cause reads them here rather than out of the sentence.
    """

    def __init__(
        self,
        message: str,
        *,
        tokens: int | None = None,
        agent_version: str = "",
    ) -> None:
        super().__init__(message)
        self.tokens = tokens
        """The total tokens the agent's own answer reported, or None when it reported none."""
        self.agent_version = agent_version
        """The build that answered the handshake, as the agent spells its version."""


def _tokens_reported(result: Any) -> int | None:
    """The total tokens the agent's own answer reported, or ``None`` when it reported none.

    Read off the prompt answer's ``usage``, in either spelling of the field the
    contract and the adapters use. An agent that reports no usage is not read
    as one that spent nothing: the absence of a number is not a number. What
    counts as a number is ``token_count``'s rule, the one the same answer's
    ledger counts are read by.
    """
    if not isinstance(result, dict):
        return None
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return None
    for key in ("totalTokens", "total_tokens"):
        if key in usage:
            return token_count(usage[key])
    return None


def _agent_version(connection: Any) -> str:
    """The build that answered the handshake on this connection.

    Read through the shared dialect helper, which reads ``agentInfo.version``
    alone -- not through the full handshake parser, whose ``int()`` of
    ``protocolVersion`` makes the whole read raise when an agent spells it
    "1.0", and the version disappear.

    The live one, not a stored snapshot: a snapshot describes the build that
    was measured last, and a reader told "your agent is too old" out of a stale
    copy would keep hearing it after the upgrade that closed the gap.

    Never fatal, like the mode and the model beside it: a version is a fact to
    add to the sentence, and a connection that cannot be read for one has no
    version to give.
    """
    try:
        return agent_version(connection.initialize) or ""
    except Exception:  # noqa: BLE001 - a version is a fact to add, never a reason to fail a turn
        return ""


class AcpProviderRefusalError(AcpEmptyTurnError):
    """The agent ended its turn normally and its whole reply was its model provider's refusal.

    ``said`` is that reply as the agent wrote it, kept apart from raven's reading
    of it so a caller that explains refusals itself (the connect) reads the
    agent's words rather than this error's.
    """

    def __init__(self, message: str, *, said: str) -> None:
        super().__init__(message)
        self.said = said


def _ledger_counts(counts: Any) -> dict[str, Any] | None:
    """One ACP turn's token counts in the shape the usage ledger reads, or ``None`` without them.

    ``counts`` is the turn's ``usage`` in the field names ACP's draft gives it.
    Its ``inputTokens`` leaves out the cached reads and writes reported beside it
    (claude-agent-acp and codex-acp both), so they are kept apart rather than
    taken out again. ``None`` when the input and output counts are not both
    there: the ledger stores numbers, and a row of zeros would say the turn read
    and wrote nothing.
    """
    if not isinstance(counts, dict):
        return None
    read, wrote = token_count(counts.get("inputTokens")), token_count(counts.get("outputTokens"))
    if read is None or wrote is None:
        return None
    return {
        "prompt_tokens": read,
        "prompt_tokens_include_cache": False,
        "completion_tokens": wrote,
        "cache_read_input_tokens": token_count(counts.get("cachedReadTokens")),
        "cache_creation_input_tokens": token_count(counts.get("cachedWriteTokens")),
        "reasoning_tokens": token_count(counts.get("thoughtTokens")) or 0,
        "total_tokens": token_count(counts.get("totalTokens")),
    }


def _turn_cost(reported: Any, spent_before: float | None) -> tuple[float | None, float | None]:
    """What one turn cost in USD, and the session's cumulative cost to measure the next from.

    ACP's ``usage_update.cost`` is the session's cumulative cost, so a turn
    costs what it added to it. ``spent_before`` is the total at the turn's
    start: 0 for a session this process opened, ``None`` when it is unknown --
    a session resumed after this process started -- and then the turn's cost is
    unknown too, not the whole total charged again. A total that went down says
    the agent counts some other way, and is read as unknown for the same reason.
    """
    cost = reported.get("cost") if isinstance(reported, dict) else None
    amount = reported_cost(cost.get("amount")) if isinstance(cost, dict) and cost.get("currency") == "USD" else None
    if amount is None:
        return None, spent_before
    if spent_before is None or amount < spent_before:
        return None, amount
    return amount - spent_before, amount


def _holds_session(exc: AcpRemoteError) -> bool:
    """Whether the agent refused a reopening call because this process already holds the session.

    Both reopening calls refuse the process that holds the session, and neither
    refusal means the id was pruned: ``session/load`` answers ``-32602`` ``Session
    <id> is already loaded`` (measured on GitHub Copilot CLI 1.0.88), and
    ``session/resume`` answers ``-32602`` ``session is already active`` (measured
    on DeepSeek Harness 0.2.2-rc.1). A second process reopens either one without
    complaint, and the session keeps its context -- so this is a live session,
    not a pruned one, and there is no replay to read.
    """
    if exc.code != -32602:
        return False
    message = exc.message.lower()
    return "already loaded" in message or "already active" in message


@asynccontextmanager
async def _replay_dropped(router: Any, session_id: str) -> AsyncIterator[None]:
    """Hold ``session_id`` with a sink that throws its frames away.

    Attached rather than merely un-routed, because the router's fallback for an
    unclaimed session is the resident sink and that is exactly what must not see
    these. `detach` is identity-checked, so if the body has already handed the
    session to a real sink this leaves it alone.
    """
    if router is None:
        yield
        return

    async def _drop(method: str, params: dict[str, Any]) -> None:
        logger.debug("acp agent: dropped replayed {} for session {!r}", method, session_id)

    router.attach(session_id, _drop)
    try:
        yield
    finally:
        router.detach(session_id, _drop)


#: Workspace listings one turn holds for calls that have not settled. Each is a
#: whole directory, and a call that never reports an end would otherwise keep
#: its own copy for as long as the turn lasts. At the ceiling the oldest listing
#: goes rather than the newest being refused: a call still open after sixty-four
#: others is the one least likely to ever report an end.
_MAX_OPEN_LISTINGS = 64

#: Call kinds a listing would learn nothing from. The pair of walks costs tens of
#: milliseconds of the connection's read loop -- which every session sharing it
#: waits behind -- and none of these can leave a file behind. A frame with no
#: kind is listed: codebuddy announces a call before it knows the kind.
_KINDS_THAT_WRITE_NOTHING = frozenset({"read", "search", "think", "fetch"})


def _diff_blocks(content: Any) -> list[dict[str, Any]]:
    """The ``diff`` entries of a tool call's content, whole enough to record.

    A block without a path or without the text it left is not a change anyone
    can draw, so it is dropped rather than recorded with a guess in its place.
    """
    if not isinstance(content, list):
        return []
    return [
        item
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "diff"
        and isinstance(item.get("path"), str)
        and item["path"]
        and isinstance(item.get("newText"), str)
    ]


def _block_kind(block: dict[str, Any]) -> str | None:
    """What an adapter says its block did, where it says so at all."""
    meta = block.get("_meta")
    kind = meta.get("kind") if isinstance(meta, dict) else None
    return kind if isinstance(kind, str) else None


class _TurnCollector:
    """Accumulates one session's notifications while a prompt is in flight.

    Beside the flat tallies, an ordered event list survives the turn: thoughts,
    tool calls and their results, in the order the agent reported them. That is
    the run's own transcript, and :meth:`messages` renders it in the provider
    shape the main transcript is stored in -- so a delegated run can be read
    back with the same renderer as the conversation that spawned it.

    ``on_delta`` forwards the answer chunks as they arrive, for a caller
    rendering the turn live. It is called from the connection's read loop, which
    already treats a raising notification handler as non-fatal (see
    ``AcpClient._dispatch``) -- so a client that went away mid-turn costs this
    turn its live rendering, not the connection or the answer, which keeps
    accumulating here either way.

    One turn can hold several messages, and the chunks carry no boundary of
    their own: an agent that says what it is about to do, runs a command and
    then reports back sends two, and joined chunk-to-chunk they read as one
    paragraph whose halves do not follow from each other. ``_BREAKING_UPDATES``
    is where the boundary is recovered, and the break is forwarded to
    ``on_delta`` as well so a live view keeps the messages apart too. Only the
    last of them is the run's result (``reply``): the live view shows the work
    as it happens, and the earlier messages stay on the steps they preceded.
    """

    def __init__(
        self,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        dialect: AcpDialect | None = None,
        prompt: str | None = None,
        workspace: Path | None = None,
        limit: int | None = None,
        track_files: bool = True,
        agent_version: str | None = None,
        steps: LiveSteps | None = None,
        agent: str = "",
    ) -> None:
        # The reply's cap, renewed for every message rather than spent across
        # the turn: the reply is one message, and narration spending a shared
        # budget would cut the report short on screen while the reply itself
        # fits whole -- with no notice, since nothing was capped.
        self._deliver = on_delta
        self._limit = limit
        self._on_delta = self._budgeted()
        # The prompt this turn was opened with. A ``user_message_chunk`` that
        # repeats it is an agent echoing the question back (the spec uses the
        # frame for replays), not a steer, and must not become a user row.
        self._prompt = (prompt or "").strip()
        # The spec by default, so a collector built without one (every test that
        # only cares about answer text) still reads tool calls correctly.
        self._dialect = dialect or AcpDialect()
        # What the agent said, thought and ran, reduced by the same code the
        # journal replay uses; ``events`` is its list, read in place.
        self._turn = TurnEvents(self._dialect, prompt)
        # Writes those events as the run's steps while it runs, so the
        # trajectory shows a worker's work before its turn ends.
        self.steps = steps
        self._agent_version = agent_version
        self._tool_ran = False
        self._steered = False
        # Where each message starts in `answer`. Only a step opens one: the
        # stream's per-message budget and `reply` both read this, so the two
        # cannot disagree about where a message ends.
        self._message_starts = [0]
        # The run this collector belongs to, captured here rather than read at
        # publish time. `__call__` is awaited from the connection's read loop,
        # a task created when the *connection* was opened, so the ContextVar it
        # carries predates this run -- and a pooled connection shared by two
        # runs would put this one's steps on the other one's live record.
        self._run = activity.current()
        # Where this turn's files are, for the account of what it wrote. The
        # agent reports a diff block for a file its own tools touched; a file one
        # of its commands produced is only ever visible as a directory that
        # changed around the call, which is what the per-call listings are for.
        self._workspace = workspace
        # Off for an agent on another machine: its paths name that machine's
        # disk, so a listing here would see none of its files, and a path it
        # wrote that is absent here would be recorded as a delete.
        self._track_files = track_files
        self._blocks: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._listings: dict[str, Any] = {}
        self._settled_calls: set[str] = set()
        self._created: set[str] = set()
        self._removals = RemovalWatch()
        self.answer: list[str] = []
        self.thoughts: list[str] = []
        self.kinds: list[str] = []
        self.usage: dict[str, Any] = {}
        self.events = self._turn.events
        self.answer_at: str | None = None
        self._agent = agent
        self.settle = BackgroundSettle(self._is_monitor_call)
        self.settle_changed = asyncio.Event()

    def _is_monitor_call(self, call_id: str) -> bool:
        return any(
            event.get("t") == "call" and event.get("id") == call_id and event["call"].name == "Monitor"
            for event in self.events
        )

    def prompt_answered(self) -> None:
        if self.settle.answered:
            return
        self.settle.prompt_answered()
        # A wake queued behind the prompted turn can run with no `idle` between
        # them, so nothing else would end the answered message.
        self._tool_ran = True
        self._turn.mark_break()

    def _raw_message(self, params: dict[str, Any]) -> None:
        message = params.get("message")
        wake = self.settle.apply(message, time.monotonic())
        if self.settle.answered and isinstance(message, dict) and message.get("type") == "result":
            # Wake turns queued back to back share one `running` and get no
            # marker of their own; each one's text is still its own message.
            self._tool_ran = True
            self._turn.mark_break()
        if wake is not None:
            self.events.append({"t": "user", "text": wake_marker(self._agent, wake), "at": self._now()})
            self._tool_ran = True
            activity.set_transcript(self._run, self.messages(in_flight=True))
        self.settle_changed.set()

    @staticmethod
    def _now() -> str:
        # With its offset: the run's steps are written from these stamps, and a
        # naive one cannot say which 01:30 it was when the clocks fall back.
        return datetime.now().astimezone().isoformat()

    @staticmethod
    @lru_cache(maxsize=4096)
    def _shown(at: str | None) -> str | None:
        """A stamp as the transcript has always carried it: local, without an offset.

        Cached: the transcript is republished on every update, from every event,
        and converting each stamp every time made a long turn's republishing
        quadratic.
        """
        if not at:
            return at
        return datetime.fromisoformat(at).astimezone().replace(tzinfo=None).isoformat()

    @property
    def prompt(self) -> str:
        """The prompt this turn was opened with, as sent."""
        return self._prompt

    def _budgeted(self) -> Callable[[str], Awaitable[None]] | None:
        deliver = self._deliver
        if deliver is None or self._limit is None:
            return deliver
        bounded = bounded_delta(deliver, self._limit)
        if bounded is None:
            return None
        leading = True

        async def emit(text: str) -> None:
            nonlocal leading
            if leading:
                stripped = text.lstrip()
                prefix = text[: len(text) - len(stripped)]
                if prefix:
                    # reply strips this prefix, so it cannot spend its cap.
                    await deliver(prefix)
                text = stripped
                leading = not bool(text)
            await bounded(text)

        return emit

    async def __call__(self, method: str, params: dict[str, Any]) -> None:
        # Any frame from the agent is the run moving, whatever it carries. The
        # transcript republish further down stamps the run too, but only for
        # the kinds it renders; a `usage_update` or a permission request would
        # otherwise leave the stall watcher reading a run that never moved.
        activity.note_alive(self._run)
        if method == RAW_MESSAGE_METHOD:
            self._raw_message(params)
            return
        if method == PERMISSION_METHOD:
            call_id = self._turn.permission(params)
            if self.steps is not None:
                self.steps.touch(self.events)
            tool = params.get("toolCall")
            # The earliest frame that names the call. An agent that asks first
            # and announces the call as it runs it -- raven's own does -- leaves
            # the announce too late for a listing to be a baseline: the file the
            # call writes is already there by then.
            if call_id and call_id not in self._settled_calls:
                await self._open_listing(call_id, tool.get("kind") if isinstance(tool, dict) else None)
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        kind = kind if isinstance(kind, str) else "unknown"
        self.kinds.append(kind)
        applied = self._turn.apply(update, self._now())
        if self.steps is not None:
            self.steps.touch(self.events)
        if kind in ANSWER_UPDATES:
            if not self.answer:
                self.answer_at = self._now()
            texts = applied.texts
            step = bool(texts) and self._tool_ran and bool(self.answer)
            broke = step or (bool(texts) and self._steered and bool(self.answer))
            if broke:
                self.answer.append(_MESSAGE_BREAK)
            if step:
                self._message_starts.append(len(self.answer))
                self._on_delta = self._budgeted()
            if texts:
                self._tool_ran = False
                self._steered = False
            self.answer.extend(texts)
            if broke:
                # Raven's separator, not the agent's words. A step's break comes
                # before the message it opens and is in no reply, so it rides past
                # the budget the way the partial-turn notice does: counted, it
                # would cut the last characters of a reply that fits its cap. A
                # steer's break is inside the message the reply returns, and the
                # reply's cap counts it, so that message's budget does too.
                sink = self._deliver if step else self._on_delta
                if sink is not None:
                    await sink(_MESSAGE_BREAK)
            if self._on_delta is not None:
                for text in texts:
                    await self._on_delta(text)
        elif kind in USER_UPDATES:
            if applied.steered:
                # Set apart by a break, but not the end of the message: raven
                # puts a steer on the wire as it arrives and reads it only before
                # its next model call, so the words after it can finish the
                # message it landed in.
                self._steered = bool(self.answer)
        elif kind in THOUGHT_UPDATES:
            self.thoughts.extend(applied.texts)
        elif kind in _BREAKING_UPDATES:
            # Both tool kinds break the message, and each also contributes its
            # own row to the transcript: the call names what was run, the update
            # carries how it ended. One branch, because the boundary is the same
            # fact for both -- an answer chunk after either starts a new message.
            # Not after a pending or in_progress update: raven's
            # own held prompt beats one on its open wait call every minute, and
            # the wake turn's report may be mid-sentence when it lands. The
            # opening frame says `in_progress` too and still ends the message
            # before the call; a status-less update still ends it, since
            # claude-agent-acp reports a finished call's result on one.
            if kind == "tool_call" or update.get("status") not in ("pending", "in_progress"):
                self._tool_ran = True
            if self._track_files:
                await self._note_files(update)
        elif kind == "plan":
            # Only the opening frame breaks the message. A revision that broke it
            # too would split the narration around a plan that changes four times.
            if applied.opened_plan:
                self._tool_ran = True
        elif kind == "usage_update":
            self.usage = {k: v for k, v in update.items() if k != "sessionUpdate"}
        # Republished on every update rather than once at the end: the live
        # index is how a panel watches the run, and a transcript that only
        # exists after the answer is not a live view of anything.
        if kind in (*ANSWER_UPDATES, *THOUGHT_UPDATES, *USER_UPDATES, "tool_call", "tool_call_update", "plan"):
            activity.set_transcript(self._run, self.messages(in_flight=True))
        # The count beside it, on the same beat: `tasks.list` draws a running
        # node's tool count off the live account, and a tally published only
        # at the end of the turn left the chip blank while the transcript
        # already listed the calls.
        if kind in (*_BREAKING_UPDATES, "plan"):
            activity.set_tool_calls(self._run, self.tool_calls, self.failed_calls)

    async def _note_files(self, update: dict[str, Any]) -> None:
        """Record what one tool call did to the files, once it has settled.

        The account is built from two sources, because neither sees the other's
        changes: the diff blocks the agent attaches to the call, which carry the
        text and so the line counts, and a listing of the workspace taken when
        the call opened against one taken when it completed, which is the only
        sign of a file a command of the agent's wrote. A failed call keeps only
        the second: its blocks are claims about a change that may not have
        landed, while what the listing finds on disk is there whatever the exit
        status said. A call id settles once, however many frames repeat it.

        Written into the run captured at construction, not the ambient one: this
        runs on the connection's read loop, whose ContextVar predates the run.
        """
        call_id = str(update.get("toolCallId") or "")
        if not call_id or call_id in self._settled_calls:
            return
        status = update.get("status")
        settling = status in ("completed", "failed")
        # No listing for a call first seen already over: taken now it would be
        # the state after the call, which is no baseline at all -- it would say
        # every file the call created had been there all along.
        if not settling:
            await self._open_listing(call_id, update.get("kind"))
        blocks_here: dict[str, list[dict[str, Any]]] = {}
        for block in _diff_blocks(update.get("content")):
            blocks_here.setdefault(self._absolute(block["path"]), []).append(block)
        for path, group in blocks_here.items():
            # Keyed by the resolved path, so one file revised twice in a call is
            # one change and the newest frame's blocks for it are the ones that
            # stand. Kept as a group: an adapter sends one block per hunk of a
            # single edit, and only the whole frame describes what it did.
            self._blocks.setdefault(call_id, {})[path] = group
        if not settling:
            return
        self._settled_calls.add(call_id)
        before = self._listings.pop(call_id, None)
        blocks = self._blocks.pop(call_id, {})
        if status == "failed":
            # The blocks describe what the call meant to do, which a failed call
            # may not have done; the disk says what it did do. A command that
            # wrote a file and then exited non-zero left that file behind.
            blocks = {}
        accounted: list[str] = []
        # Settled before this call's own blocks are noted, so a file it just
        # wrote is not stat'ed to say it exists -- the order the in-process lane
        # keeps around its own tool results.
        for removal in self._removals.settle():
            accounted.append(removal.path)
            activity.record_file_change(
                self._run,
                activity.workspace_relative(removal.path, self._workspace),
                "delete",
                0,
                len((removal.before or "").splitlines()),
                None,
            )
        for path, group in blocks.items():
            accounted.append(path)
            self._record_blocks(path, group, before)
        if before is not None:
            after = await self._listing()
            changes = await asyncio.to_thread(
                activity.compute_snapshot_changes,
                before,
                after,
                self._workspace,
                already=accounted,
                seen_created=frozenset(self._created),
            )
            activity.apply_snapshot_changes(changes, run=self._run, seen_created=self._created)

    async def _open_listing(self, call_id: str, kind: Any) -> None:
        """Take the call's baseline listing, once, unless its kind writes nothing."""
        if call_id in self._listings or kind in _KINDS_THAT_WRITE_NOTHING:
            return
        while len(self._listings) >= _MAX_OPEN_LISTINGS:
            self._listings.pop(next(iter(self._listings)))
        self._listings[call_id] = await self._listing()

    def _record_blocks(self, path: str, blocks: list[dict[str, Any]], before: Any) -> None:
        """Record one path's blocks from one call as the single change they are.

        Summed, because an adapter sends one block per hunk: keeping the last
        one would report a two-hunk edit as whichever hunk arrived last.
        """
        add = delete = 0
        edited = False
        for block in blocks:
            # A block that carries no text for what was there says nothing about
            # the file having existed, whether the field is absent, null, or a
            # shape that is not text.
            old_text = block.get("oldText")
            old_text = old_text if isinstance(old_text, str) else None
            edited = edited or old_text is not None
            block_add, block_delete = activity.count_line_changes(old_text, block["newText"])
            add += block_add
            delete += block_delete
        newest = blocks[-1]["newText"]
        try:
            size: int | None = os.stat(path).st_size
        except OSError:
            size = None
        relative = activity.workspace_relative(path, self._workspace)
        if not newest and (size is None or _block_kind(blocks[-1]) == "delete"):
            # codex reports a removal as a block holding the old content and no
            # new one. Recorded as the deletion it is: an edit down to zero bytes
            # would read as a file that is there and empty.
            activity.record_file_change(self._run, relative, "delete", 0, delete, None)
            return
        if edited:
            op = "edit"
        elif self._dialect.missing_old_text_is_creation:
            # The spec's reading, and what codex and raven's own agent send: no
            # `oldText` is a file that was not there.
            op = "add"
        elif before is not None and os.path.realpath(path) in before:
            # claude-agent-acp announces every `Write` without `oldText`,
            # existing file or not, so the listing is the only thing that tells
            # a creation from a rewrite -- and a rewrite recorded as a creation
            # would cancel itself away against a later removal of a file the
            # user had.
            op = "write"
        else:
            op = "add"
        activity.record_file_change(
            self._run, relative, op, add, delete, size if size is not None else len(newest.encode("utf-8"))
        )
        # Only when the block is the whole file: a hunk remembered as the file's
        # text would count the hunk's lines as a later removal's.
        if len(blocks) == 1 and (size is None or size == len(newest.encode("utf-8"))):
            self._removals.note_write(FileChange(path=path, after=newest))

    async def _listing(self) -> Any:
        """A listing of the turn's workspace, taken off the read loop.

        The walk is tens of milliseconds on a working tree, and every frame the
        connection carries -- for every session sharing it -- waits behind it.
        """
        if self._workspace is None:
            return None
        return await asyncio.to_thread(take_snapshot, self._workspace)

    def _absolute(self, path: str) -> str:
        """A diff block's path as the filesystem knows it.

        The spec calls for an absolute path and adapters have been seen to send
        one relative to the session's working directory, which is the only thing
        it could be relative to.
        """
        if os.path.isabs(path) or self._workspace is None:
            return path
        return str(Path(self._workspace) / path)

    def turn_counts(self, answered: Any) -> dict[str, Any]:
        """The turn's token counts, from one source: never both, as ``note_usage`` adds.

        ``answered`` is the prompt response's ``usage``, read where the dialect
        says it counts the whole turn; the ``usage_update`` then carries only the
        window and the cost. Otherwise the update, where an earlier agent was seen
        to send its counts.

        The raw ``result`` counts exist only for the dialect that opens its
        session with ``emitRawSDKMessages``, so they reach every run of that
        adapter -- settling or not, since the raw frames arrive on every turn --
        and no run of any other agent.
        """
        counts_the_turn = self._dialect.prompt_usage_counts_the_turn(self._agent_version)
        raw = self.settle.usage_counts()
        if raw is not None:
            return raw
        if counts_the_turn and isinstance(answered, dict) and answered:
            return answered
        return self.usage

    @property
    def calls(self) -> list[ToolCall]:
        return [ev["call"] for ev in self.events if ev["t"] == "call"]

    @property
    def tool_calls(self) -> list[str]:
        """One label per call, read at the end rather than when each was announced.

        The opening ``tool_call`` frame does not yet carry the arguments, so a
        label built there names the call by its title and can never be corrected
        -- which put "read_file read_file src/a.py" on the span, the title
        pasted under a verb derived from it.
        """
        return [call.label for call in self.calls]

    @property
    def failed_calls(self) -> list[str]:
        """The label of every call whose result reported failure, in order.

        Paired back to the call by id rather than by position: a run interleaves
        calls and results freely, and an agent that opens two before either
        answers would otherwise attribute each outcome to the wrong one. A
        result with no call behind it is dropped -- there is nothing to name.
        """
        labels = {ev["id"]: ev["call"].label for ev in self.events if ev["t"] == "call"}
        return [
            labels[ev["id"]]
            for ev in self.events
            if ev["t"] == "result" and not ev.get("ok") and ev.get("id") in labels
        ]

    @property
    def text(self) -> str:
        return "".join(self.answer).strip()

    @property
    def closing_text(self) -> str:
        """What the agent said after its last tool call -- the transcript's closing row.

        Measured on codex-acp, a turn narrates as it goes: a plan, then a
        progress note before each of three calls, then the report. ``text``
        joins all of it, which is wrong for every reader: the three progress
        notes belong on the steps they preceded, repeating them inside the final
        message is what made a direct chat read as one blob of restated plan,
        and a caller handed them as the result reads a plan as the answer.

        Empty when the turn ended on a tool call and said nothing after it, which
        is a real outcome and not the same as "not reported".

        A steer is a boundary too: what was said before the person's words is
        already on its own row above them, and repeating it here printed the
        first half of the message twice.

        So it is not ``reply``, which is a message as the live view shows it:
        the rows put a steer between the words around it, and they attach text
        to a call only when a call follows it, which is why this walks the
        events rather than the messages.
        """
        said: list[str] = []
        for ev in reversed(self.events):
            if ev["t"] in ("call", "user", "break"):
                break
            if ev["t"] == "say":
                said.append(ev["text"])
        return "".join(reversed(said)).strip()

    @property
    def reply(self) -> str:
        """What the run hands its caller: the last message, never the ones before it.

        A message is what the live view shows between two steps -- a tool call,
        an update whose status is neither pending nor in_progress, or a plan
        opening -- so the caller gets the last one exactly as it streamed. A
        steer inside it stays inside it, set apart by a break that the
        message's stream budget counts the way the reply's cap does. A turn that
        ended on a step said nothing after it, and so did one whose last message
        is blank; either way the message before is the answer: still one
        message rather than every one joined, and still an answer rather than
        an empty result for a run that finished its work.
        """
        ends = [*self._message_starts[1:], len(self.answer)]
        for start, end in zip(reversed(self._message_starts), reversed(ends), strict=True):
            said = "".join(self.answer[start:end]).strip()
            if said:
                return said
        return ""

    @property
    def failed_call_without_answer(self) -> tuple[str, str] | None:
        """The tool call this turn ended on, when it failed and nothing followed.

        A turn can end on a tool call and say nothing after it -- that is what
        ``closing_text`` returns empty for, and when the call SUCCEEDED it is a
        real outcome. When it failed, the run has no answer at all: what
        ``text`` holds is whatever the agent narrated on its way to the call,
        which is a plan, not a result.

        Returns the call's label and its error text, because those are the
        actionable part and nothing else on the path carries them: measured on a
        real dispatch, the whole of what a caller could act on was
        ``update_task_state`` and ``operations should be array``, and both were
        thrown away.

        Walking back rather than reading the last event, and stopping at the
        first thing that settles the question: anything said, or a person's
        words, means the turn did not end on the call. A ``call`` with no
        ``result`` behind it means nobody told us how it went, which is not the
        same as knowing it failed.
        """
        for ev in reversed(self.events):
            if ev["t"] == "say" and str(ev.get("text") or "").strip():
                return None
            if ev["t"] == "user":
                return None
            if ev["t"] == "call":
                return None
            if ev["t"] == "result":
                if ev.get("ok"):
                    return None
                call = next(
                    (e["call"] for e in reversed(self.events) if e["t"] == "call" and e.get("id") == ev.get("id")),
                    None,
                )
                # `name`, not `label`: the label pairs the verb with its target
                # for a flat list, and a call whose only subject is its own
                # title reads as that title twice ("update_task_state
                # update_task_state", which is what `meta.tool_calls` shows).
                named = getattr(call, "name", None) or str(ev.get("id") or "a tool call")
                return str(named), str(ev.get("text") or "")
        return None

    def counts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for kind in self.kinds:
            tally[kind] = tally.get(kind, 0) + 1
        return tally

    def messages(self, *, in_flight: bool = False) -> list[dict[str, Any]]:
        """The ordered events as provider-shaped messages.

        The shape itself lives in
        :mod:`raven.agent.subagent.backends.turn_rows`, shared with the OpenAI
        Step Dialect: one implementation is what keeps the two transports'
        conversations readable by one renderer. This maps ACP's events onto that
        vocabulary and nothing else.
        """
        events: list[dict[str, Any]] = []
        for ev in self.events:
            kind = ev["t"]
            at = self._shown(ev.get("at"))
            if kind == "say":
                events.append(turn_rows.say(ev["text"]))
            elif kind == "thought":
                events.append(turn_rows.thought(ev["text"], at=at))
            elif kind == "user":
                events.append(turn_rows.user(ev["text"], at=at))
            elif kind == "break":
                events.append(turn_rows.message_break(at=at))
            elif kind == "call":
                acp_call: ToolCall = ev["call"]
                events.append(
                    turn_rows.call(
                        id=ev["id"],
                        name=acp_call.name,
                        arguments_json=acp_call.arguments_json(),
                        at=at,
                    )
                )
            elif kind == "result":
                events.append(turn_rows.result(id=ev["id"], text=ev["text"], ok=ev["ok"], at=at))
        return turn_rows.rows(
            events,
            in_flight_answer=self.closing_text if in_flight else None,
            in_flight_answer_at=self._shown(self.answer_at) if in_flight else None,
        )


async def _bridged_auth(name: str, cfg: Any, *, scope: str | None = None) -> Any:
    """The credential the host uses for ``name``, for the endpoint's own upstream.

    The endpoint dials the real server once per downstream connection, so it
    needs what the host's connection manager attaches to its own -- without it
    an OAuth server answers the bridge with 401 and the sub-agent sees a server
    that never finished connecting, while the same server is connected and
    listed on the host.

    Nothing about this crosses the socket: the token is used on the host's side
    of the relay, and the sub-agent still receives only JSON-RPC frames.

    ``can_park=False`` because this connect is a dispatch: a stored token is
    attached and works, and one that needs a browser degrades this server now
    rather than holding the node for the flow timeout.
    """
    if getattr(cfg, "auth", "none") != "oauth":
        return None
    from raven.mcp.oauth import provider_for

    try:
        return await provider_for(name, cfg, can_park=False, scope=scope)
    except Exception as exc:  # noqa: BLE001 - an unusable credential costs this server, not the turn
        logger.warning("acp: no credential for bridged MCP server {!r}: {}", name, exc)
        return None


def _prompt_deadline(configured: int | None) -> int | None:
    """How long this prompt may run: the tighter of the config and the brief.

    Every shipped worker configures ``None`` here, and deliberately -- a long
    job is a long job, and a fixed ceiling would cut the ones this roster exists
    to run. A brief, unlike a config, knows what *this* dispatch is, so it may
    name a deadline the config could not have known to set. It may only tighten.
    """
    try:
        from raven.agent.subagent.charter import narrowed_timeout

        return narrowed_timeout(configured)
    except Exception:  # noqa: BLE001 - a brief that cannot be read sets no deadline
        return configured


def _prompt_meta(skey: Any) -> dict[str, Any]:
    """The ``_meta`` one prompt carries.

    The usage context always; a charter only when this dispatch brought one, so
    a turn with no playbook in play puts exactly the bytes on the wire it put
    before charters existed. The receiving side drops a key it does not know,
    which is what lets a newer host talk to an older worker.
    """
    from raven.agent.subagent.delegate import outbound_charter
    from raven.token_wise import usage_context

    meta: dict[str, Any] = {"raven.usage": usage_context.delegation(skey)}
    charter = outbound_charter()
    if charter:
        meta["raven.playbook"] = dict(charter)
    return meta


@dataclass
class _SessionState:
    """What this host knows about one session, across backend instances.

    Held here rather than on ``AcpAgentBackend`` because a config change hot-applies
    the agent table and replaces every backend instance. A session outlives that
    replacement, and so must what this host recorded about it: the model, effort
    and mode it opened on, and the overrides pushed to it -- otherwise clearing a
    row's value finds an empty ``pushed`` and never sends the session back, leaving
    a live direct chat on the old value while every surface reports the agent's own."""

    instance_generation: str | None = None
    instance_key: tuple[str, str, str] | None = None
    option: str = ""
    baseline: str = ""
    baseline_known: bool = False
    pushed: str = ""
    mode_baseline: str = ""
    mode_pushed: str = ""
    model_baseline: str = ""
    model_menu: Any = None
    model_title_set: bool = False
    model_pushed: str = ""
    efforts: tuple[str, ...] | None = None
    """The rungs this session's own model offers, as its latest response listed them.

    ``None`` until a response lists the session's config options at all; then a
    tuple, empty for a model with no effort option. Per session because an
    instance can be moved to a model other than the row's, whose menu the row's
    effort was never checked against."""

    session_key: str = ""
    """The raven session that opened this id on the slot.

    Stamped when the id is reserved on the connection. The pool keeps the
    routing table, but it has no way back to a slot whose connection closed, and
    this stamp is what tells a forget arriving after an idle close or a relaunch
    that the record still belongs to the raven session it is forgetting. A new
    process numbering an id again replaces the record, and the stamp with it."""


_SESSION_STATE: dict[tuple[str, ...], dict[str, _SessionState]] = {}
"""Pooled connections' session records, by pool slot and then by session id.

The slot is the agent's name, the parent binding, the normalized launch cwd,
and the loop that owns the connection (``AcpClient.session_identity``).
Not the name alone: the pool holds one process per ``(binding, cwd, loop)``
under a name, each numbering its own sessions, so two of them can both hold
``s1``, and a record shared between them let clearing one forget what was
pushed to the other.
Not the binding alone either: two workspaces or two loops hold separate
processes of the same agent and binding -- each workspace runs in its own
launch cwd and each loop's connection has pipes that loop can read -- so the
records of one are not the records of the other. Not the client either: the
pool closes an idle agent that can reload its sessions
and relaunches it into the same slot, where the instance's next turn reloads
the same session -- a record held by the closed client would be gone exactly
when the clear that reads it arrives. A hot apply keeps the slot too, so the
records also survive the backend's replacement.

A session opened fresh starts on an empty record (``_fresh_session_state``), so
a relaunched process handing out an id an earlier one used inherits nothing,
and a record goes when no instance can resume its session (``_forget_session``)."""

_UNPOOLED_STATE: weakref.WeakKeyDictionary[Any, dict[str, _SessionState]] = weakref.WeakKeyDictionary()
"""Records of a client the pool did not hand out, which has no slot: held for that client's life."""


def _records_of(client: Any) -> dict[str, _SessionState]:
    """The session records kept for ``client``'s pool slot, or for the client itself when unpooled."""
    identity = getattr(client, "session_identity", None)
    if identity is not None:
        return _SESSION_STATE.setdefault(identity, {})
    sessions = _UNPOOLED_STATE.get(client)
    if sessions is None:
        sessions = _UNPOOLED_STATE[client] = {}
    return sessions


def _spend_slot(client: Any, session_id: str) -> tuple[tuple[str, ...] | None, str]:
    """The spend baseline's key: the pool slot the connection holds, and the session id in it.

    The slot is ``AcpClient.session_identity`` (agent, binding, cwd, loop). An
    unpooled client has no pool identity, so every such client served by one
    backend shares the ``None`` prefix: the session id still separates different
    ids, but same-id unpooled sessions share a baseline.
    """
    return getattr(client, "session_identity", None), session_id


def _session_state(client: Any, session_id: str) -> _SessionState:
    """The record for ``session_id`` on ``client``'s pool slot, created on first use."""
    sessions = _records_of(client)
    state = sessions.get(session_id)
    if state is None:
        state = sessions[session_id] = _SessionState()
    return state


def _fresh_session_state(client: Any, session_id: str) -> None:
    """Start ``session_id`` on an empty record: a session just opened has had nothing pushed."""
    _records_of(client)[session_id] = _SessionState()


def note_session_owner(identity: tuple[str, ...], session_id: str, session_key: str) -> None:
    """Record which raven session opened ``session_id`` on ``identity``'s slot.

    Registered with the pool, which stamps the id as it is reserved on a
    connection. The stamp outlives the connection: a forget that arrives after
    ``close_idle`` retired it or ``acquire`` replaced it resolves the slot from
    the pool's ownership index and clears the record only while this stamp still
    names the forgotten raven session.
    """
    sessions = _SESSION_STATE.setdefault(identity, {})
    state = sessions.get(session_id)
    if state is None:
        state = sessions[session_id] = _SessionState()
    state.session_key = session_key


def _forget_session(client: Any, session_id: str | None) -> None:
    """Drop the record of a session no route can reach again.

    A pooled connection lives as long as its agent process, so a record left
    for every session a stateless agent ever opened would grow with every spawn.
    A session an instance can still resume keeps its record: the clear on its
    next turn is what reads it.
    """
    if not session_id:
        return
    identity = getattr(client, "session_identity", None)
    sessions = _SESSION_STATE.get(identity) if identity is not None else _UNPOOLED_STATE.get(client)
    if sessions is None:
        return
    sessions.pop(session_id, None)
    if not sessions:
        if identity is None:
            _UNPOOLED_STATE.pop(client, None)
        else:
            _SESSION_STATE.pop(identity, None)


_LIVE_BACKENDS: weakref.WeakSet[Any] = weakref.WeakSet()
"""Every backend this process still holds, so a session's cost baseline can be
dropped from wherever it was recorded.

The baselines live on the backend (``_session_spend``), and the pool -- which is
what learns that an instance was forgotten -- holds no backend. Weak, because a
backend nobody dispatches through any more takes its table with it; registering
one must not be what keeps it alive.
"""


def _drop_spend_of_slot(backend: Any, identity: tuple[str, ...]) -> None:
    """Drop every cost baseline ``backend`` holds for one pool slot."""
    spend = backend._session_spend
    for key in [key for key in spend if key[0] == identity]:
        spend.pop(key, None)


def forget_session_state(identity: tuple[str, ...]) -> None:
    """Drop what this host recorded for a pool slot no connection can resume.

    The pool calls this when the loop that owned the slot has gone: the
    process it owned is gone with it, and a later loop holds its own slot and
    its own session numbers. Kept separate from ``_forget_session`` because it
    drops the slot itself, not one session in it.

    The cost baselines go with the records: they are keyed by the same slot, and
    every backend this process still holds has one entry per session the slot
    ever reported. A gone loop's baseline can never be read again -- the cost of
    a turn is booked against the connection that took it -- so holding it only
    grows the table for the life of the process.
    """
    _SESSION_STATE.pop(identity, None)
    for backend in list(_LIVE_BACKENDS):
        _drop_spend_of_slot(backend, identity)


def forget_session_on(client: Any, session_id: str) -> None:
    """Drop the records of one session whose instance was forgotten.

    Registered with the pool, which reaches it through ``delete_session``: the
    registry row is gone by then, so no route can resume the session and no turn
    will read what was recorded for it. Both the mode/model record and the cost
    baseline are keyed by the pool slot, so they are dropped for exactly this
    session in exactly this slot -- another workspace's ``s1`` is untouched.
    """
    _forget_session(client, session_id)
    identity = getattr(client, "session_identity", None)
    if identity is None:
        # An unpooled client's baseline is keyed by the session id under the
        # shared ``None`` prefix every unpooled client this backend served uses:
        # dropping it would move another caller's next turn onto the wrong baseline.
        return
    for backend in list(_LIVE_BACKENDS):
        backend._session_spend.pop((identity, session_id), None)


def forget_session_on_slot(identity: tuple[str, ...], session_id: str, session_key: str) -> None:
    """Drop one session's records for a slot whose connection is gone.

    Reached through ``delete_session`` when no live or retired connection names
    the id: the pool resolved the slot from the ownership index it kept when the
    id was reserved. The stamp guards an id a relaunched process has since given
    to another raven session -- that record is not the forgotten session's to
    drop, and the cost baseline under it is the new session's.
    """
    sessions = _SESSION_STATE.get(identity)
    state = sessions.get(session_id) if sessions is not None else None
    if state is None or state.session_key != session_key:
        return
    sessions.pop(session_id, None)
    if not sessions:
        _SESSION_STATE.pop(identity, None)
    for backend in list(_LIVE_BACKENDS):
        backend._session_spend.pop((identity, session_id), None)


def _session_state_empty(identity: tuple[str, ...]) -> bool:
    return not _SESSION_STATE.get(identity)


# The pool may not import this module back (the import-cycle budget counts a
# function-local import), so it takes these functions instead.
set_session_state_forget(forget_session_state)
set_session_state_empty(_session_state_empty)
set_session_forget(forget_session_on)
set_session_owner_note(note_session_owner)
set_session_forget_slot(forget_session_on_slot)


def _fallback_scope(agent: str, session_key: str, handle: str) -> str:
    """One directory name per dispatch lane under the subagent scratch root.

    The agent name keeps the tree readable; the digest is what makes two lanes
    of one agent distinct. The identity is ``(session_key, agent, handle)`` --
    the same triple the ACP session registry keys on -- so a turn that resumes
    an instance finds the directory its earlier turn wrote, while a bare spawn
    (whose handle is its task id) and a sibling DAG node get directories of
    their own. Bounded rather than spelled out: ``handle`` is caller-supplied
    and ``session_key`` is a channel key, and neither may reach a filesystem
    name limit.

    The agent is spelled the way the registry spells it, so two spellings of
    one agent cannot land in two directories. The digest carries 64 bits, not
    the 32 that eight hex characters did: the width should not depend on how
    many lanes are currently alive -- a host serving a burst of dispatches, or
    one whose lanes are never reclaimed because it stays up, must not put two
    conversations in one directory, and 64 bits puts a million lanes at 2.7e-11
    where 32 bits put 100k at 0.69. The name stays at most 57 characters
    (40 + 1 + 16), inside the bound above.

    The lane outlives the dispatch: it is where the agent wrote, and a resumed
    instance finds it again, so it is reclaimed once the host that used it is
    gone rather than at the end of the turn.
    """
    canonical = canonical_agent_name(agent) if agent else agent
    name = safe_path_segment(canonical.lower())[:40] or "agent"
    identity = f"{session_key}\x00{canonical}\x00{handle}".encode("utf-8")
    return f"{name}-{hashlib.sha256(identity).hexdigest()[:16]}"


# The host process that last dispatched into a lane, written beside the lane
# itself. A live process is the only proof this code can have that a turn may
# still be running: a turn can run for hours and write nothing for long
# stretches, and a directory's mtime does not move when a file below it does, so
# neither a quiet window nor a parent's stamp can stand in for it. A pid alone
# is not that proof -- the number names a process only inside one boot and one
# PID namespace -- so the record carries the start time and namespace too.
_LANE_OWNER = ".owner"
# A lane quiet for less than this is held back even when its owner is gone: a
# conversation resumed by a process that has since exited may still come back
# to it. A floor, not a proof -- `_LANE_OWNER` is what proves.
_LANE_QUIET_SECONDS = 6 * 3600
# A lane with no owner marker predates the marker: an older build, or a tree
# copied in. Nothing can say whether its process is running, so only a week of
# silence makes it a candidate.
_LANE_UNOWNED_SECONDS = 7 * 24 * 3600
# Where a lane's own record lives: one file per lane, beside the lanes rather
# than inside them. It outlives the lane it names on purpose -- a lane that was
# reclaimed and is created again has to be announced as empty, and the record is
# the only thing that remembers there was one.
_LANE_STATE_DIR = ".lanes"
# What a lane's owner record carries beyond the pid, where the system names it.
# Absent from an older build's record, and from a system that cannot read them.
_OWNER_IDENTITY_FIELDS = ("start", "boot_id", "pid_ns")
# Where a long-lived host's finished lanes are bounded. The bounds are the
# operator's, through the environment, because the trade is theirs: a lane is a
# conversation's scratch directory, so keeping one longer spends disk on the
# chance that conversation comes back.
_LANES_MAX_ENV = "RAVEN_SUBAGENT_LANES_MAX"
_LANES_MAX_DEFAULT = 512
_LANES_MAX_BYTES_ENV = "RAVEN_SUBAGENT_LANES_MAX_BYTES"
_LANES_MAX_BYTES_DEFAULT = 2 * 1024 * 1024 * 1024


@dataclass(frozen=True)
class _LaneRetention:
    """What one sweep may leave of finished lanes, and how much disk it may hold.

    Both bounds apply to lanes whose owner is dead, and to lanes too young for
    the quiet window only when the bounds are exceeded: an uncongested tree
    still waits out ``_LANE_QUIET_SECONDS`` before it deletes anything. A lane
    an owner is still named by is never a candidate, at any size -- that rule
    is what the owner record exists for and it outranks the bound.

    ``RAVEN_SUBAGENT_LANES_MAX`` caps how many finished lanes may remain
    (default 512); ``RAVEN_SUBAGENT_LANES_MAX_BYTES`` caps what they hold
    together (default 2 GiB). A value that is not a number falls back to the
    default; the oldest lanes go first when either bound is exceeded.
    """

    max_dead: int
    max_bytes: int


def _env_size(name: str, default: int) -> int:
    """A non-negative count or byte bound from the environment, else ``default``."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _lane_retention() -> _LaneRetention:
    return _LaneRetention(
        max_dead=_env_size(_LANES_MAX_ENV, _LANES_MAX_DEFAULT),
        max_bytes=_env_size(_LANES_MAX_BYTES_ENV, _LANES_MAX_BYTES_DEFAULT),
    )


def _lane_owner(lane: Path) -> dict[str, Any] | None:
    """The process recorded as using ``lane``, if it recorded one.

    Two spellings are read: the object this version writes, and the bare pid an
    earlier one did. A bare pid is an identity only inside one boot and one PID
    namespace; without the fields below to compare, the pid probe stands in for
    them, as it did before they were recorded.
    """
    try:
        text = (lane / _LANE_OWNER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text.startswith("{"):
        try:
            record = json.loads(text)
        except ValueError:
            return None
        if not isinstance(record, dict):  # pragma: no cover - a body that starts with "{" parses as one
            return None
        pid = record.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        return record
    try:
        pid = int(text)
    except ValueError:
        return None
    return {"pid": pid} if pid > 0 else None


def _write_lane_owner(lane: Path) -> None:
    """Record this process as the lane's user: its pid, start time and PID namespace."""
    record = process_identity(os.getpid()) or {"pid": os.getpid()}
    record["written"] = int(time.time())
    try:
        (lane / _LANE_OWNER).write_text(json.dumps(record) + "\n", encoding="utf-8")
    except OSError:
        logger.debug("acp: could not mark lane {} in use", lane, exc_info=True)


def _lane_state_path(root: Path, name: str) -> Path:
    return root / _LANE_STATE_DIR / f"{name}.json"


def _lane_state(root: Path, name: str) -> dict[str, Any] | None:
    """The record of what this lane has already been told, if there is one.

    Written beside the lanes rather than inside one, because the lane is what
    reclamation removes: a record inside it would go with the files that make a
    recreated lane need announcing.
    """
    try:
        record = json.loads(_lane_state_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _write_lane_state(root: Path, name: str, record: dict[str, Any]) -> None:
    """Record ``record`` for this lane, replacing any earlier one in a single step."""
    path = _lane_state_path(root, name)
    stamp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(json.dumps(record) + "\n", encoding="utf-8")
        os.replace(stamp, path)
    except OSError:
        logger.debug("acp: could not record lane state for {}", name, exc_info=True)


def _prune_lane_state(root: Path, now: float) -> None:
    """Forget the record of a lane that is not coming back.

    A record is what lets a recreated lane say it starts empty, so it outlives
    the lane it names -- but only for as long as an unowned lane would be kept.
    After that the lane's conversation is gone by the same measure.
    """
    state = root / _LANE_STATE_DIR
    try:
        entries = list(state.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        if age < _LANE_UNOWNED_SECONDS or (root / entry.stem).exists():
            continue
        try:
            entry.unlink()
        except OSError:
            continue


def _remember_reclaim(root: Path, name: str) -> None:
    """Keep the record of a lane that was just reclaimed, so the next dispatch knows.

    The record is what tells a recreated lane that it starts empty, and the
    sweep that removed the lane would otherwise forget the record with it: a
    lane announced more than a week before its reclaim is past the age at
    which the record is forgotten, so the next dispatch would tell the reader
    that the files it wrote are there -- on a directory that holds nothing.

    A lane with no record is left without one: nothing announced it, so
    nothing has to be told again.
    """
    record = _lane_state(root, name)
    if record is None:
        return
    record["announced"] = True
    record["reclaimed_at"] = int(time.time())
    _write_lane_state(root, name, record)


def _owner_state(owner: Mapping[str, Any], mine: Mapping[str, Any] | None) -> str:
    """Whether the process ``owner`` names is ``"alive"``, ``"dead"``, or ``"unknown"``.

    A pid reused by an unrelated process is dead: the start time recorded when
    the lane was written is not the one the number carries now. A record from
    another boot is dead too -- its process cannot exist on this one.

    ``"unknown"`` is the answer whenever the two identities cannot be compared:
    another PID namespace, an earlier record that carries no identity, a start
    time this system will not read. Pids mean nothing across namespaces, and a
    live owner mistaken for a gone one loses a running turn's working
    directory, so what cannot be compared is a hold, never a guess.
    """
    pid = int(owner["pid"])
    recorded = {field: owner.get(field) for field in _OWNER_IDENTITY_FIELDS}
    if not all(recorded.values()):
        return "alive" if pid_alive(pid) else "dead"
    if mine is None:
        return "unknown"
    if recorded["boot_id"] != mine["boot_id"]:
        return "dead"
    if recorded["pid_ns"] != mine["pid_ns"]:
        return "unknown"
    if not pid_alive(pid):
        return "dead"
    current = process_identity(pid)
    if current is None:
        return "unknown"
    return "alive" if current["start"] == recorded["start"] else "dead"


def _last_used(lane: Path) -> float:
    """When ``lane`` last took a dispatch: its owner marker, else the directory."""
    stamps: list[float] = []
    for path in (lane / _LANE_OWNER, lane):
        try:
            stamps.append(path.stat().st_mtime)
        except OSError:
            continue
    return max(stamps, default=0.0)


def _drop_lane(lane: Path) -> bool:
    """Remove ``lane`` and answer whether it is gone."""
    shutil.rmtree(lane, ignore_errors=True)
    return not lane.exists()


def _lane_bytes(lane: Path) -> int:
    """How much ``lane`` holds, counted without following a link out of it."""
    total = 0
    stack = [lane]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    # A junction reports as a directory and is not a symlink,
                    # so the no-follow check above lets it through; its target
                    # is outside the lane, and counting it would inflate the
                    # bound by a tree this lane does not hold.
                    if not entry.is_junction():
                        stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def _prune_lanes(root: Path, *, current: Path) -> list[str]:
    """Reclaim every lane whose dispatch is over, never one still in use.

    A lane is in use while the host process named in its ``.owner`` file is
    still running, and that is the only thing that can hold it back: a queue
    position does not say who is working, and a quiet window cannot prove that
    nobody is. A live host keeps its lanes, because they are where its sessions
    resume from and nothing here can tell a conversation it will never see
    again from one it has merely not touched yet. What reclamation does is a
    restart's leftovers, and a second instance sharing the data root does the
    same to the first one's.

    The rest go once they have also been quiet for ``_LANE_QUIET_SECONDS``
    (``_LANE_UNOWNED_SECONDS`` for a lane that never recorded an owner): a lane
    resumed by a process that has since exited must not lose its files the
    moment that process does. A lane whose owner cannot be compared with this
    process -- another PID namespace, an identity this system will not read --
    is held back as if it were alive: what cannot be compared is not evidence
    that the lane is free.

    A long-lived host serves conversations it will never see again, and its
    finished lanes would otherwise pile up until the next restart. So the lanes
    whose owner is dead are also bounded, oldest first, by
    ``_LaneRetention``: past ``max_dead`` lanes or ``max_bytes`` of disk the
    excess goes even inside the quiet window. A lane an owner still names is
    never part of that count. The bound is on the lanes this host finds dead --
    another host's leftovers and its own finished conversations -- not on the
    live lanes of a long-lived host, which only a restart bounds. A lane that
    cannot be read or removed is left for the next dispatch, and nothing here
    raises into the turn.
    """
    try:
        lanes = [
            entry for entry in root.iterdir() if entry.is_dir() and entry != current and not entry.name.startswith(".")
        ]
    except OSError:
        return []

    mine = process_identity(os.getpid())
    retention = _lane_retention()
    now = time.time()
    dropped: list[str] = []
    finished: list[tuple[float, Path]] = []
    for lane in lanes:
        owner = _lane_owner(lane)
        last_used = _last_used(lane)
        if owner is not None:
            if _owner_state(owner, mine) != "dead":
                continue
            quiet = _LANE_QUIET_SECONDS
        else:
            quiet = _LANE_UNOWNED_SECONDS
            if now - last_used < quiet:
                continue
        if now - last_used >= quiet:
            if _drop_lane(lane):
                dropped.append(lane.name)
                _remember_reclaim(root, lane.name)
        else:
            finished.append((last_used, lane))

    if finished:
        finished.sort()
        sizes = {lane: _lane_bytes(lane) for _, lane in finished}
        held = sum(sizes.values())
        while finished and (len(finished) > retention.max_dead or held > retention.max_bytes):
            _, lane = finished.pop(0)
            held -= sizes[lane]
            if _drop_lane(lane):
                dropped.append(lane.name)
                _remember_reclaim(root, lane.name)

    _prune_lane_state(root, now)
    return dropped


# How often a dispatch may start a sweep. A turn never waits for one: the sweep
# runs on its own thread, so a tree with thousands of lanes costs the turn
# nothing, and two dispatches in one minute pay for one sweep rather than two.
_SWEEP_INTERVAL_SECONDS = 60.0
_sweep_lock = threading.Lock()
_sweep_running = False
_last_sweep = 0.0


def _schedule_lane_sweep(root: Path, *, current: Path) -> None:
    """Start one sweep in the background, at most once per interval.

    On the turn path this was a full walk of the lane tree: measured at 10ms
    for 500 lanes, 19ms for 1,000 and 46ms for 2,000, paid by every fallback
    dispatch while the event loop waited. Nothing in a turn needs the answer,
    so the work goes to a daemon thread and the dispatch returns.
    """
    global _last_sweep, _sweep_running
    now = time.monotonic()
    with _sweep_lock:
        if _sweep_running or now - _last_sweep < _SWEEP_INTERVAL_SECONDS:
            return
        _sweep_running = True
        _last_sweep = now

    def sweep() -> None:
        global _sweep_running
        try:
            if reclaimed := _prune_lanes(root, current=current):
                logger.debug("acp: reclaimed {} finished lane(s) under tmp/subagents", len(reclaimed))
        except Exception:  # noqa: BLE001 - a sweep must never reach into a turn
            logger.debug("acp: lane sweep under {} failed", root, exc_info=True)
        finally:
            with _sweep_lock:
                _sweep_running = False

    threading.Thread(target=sweep, name="acp-lane-sweep", daemon=True).start()


def _gate_accepts(workspace: Path, engine_workspace: Path | None = None) -> bool | None:
    """What the engine's own workdir gate answers for ``workspace``.

    ``validate_override`` against the engine's workspace path is the very check
    the engine holds the session's cwd to (:class:`~raven.agent.workdir.
    WorkdirResolver` is built from it), so asking it here is asking the
    authority instead of restating its rule. It refuses that path, any ancestor
    of it, and the trees under it; it accepts everything else, an engine home
    the operator moved out of the data root included.

    ``engine_workspace`` is the path of the engine that will open the session --
    the child's, not this host's, when an ACP row hands it a ``RAVEN_HOME`` of
    its own. ``None`` reads this host's config.

    ``None`` when no answer can be had -- an unreadable config. The caller then
    keeps the narrower containment test this function replaced, so a broken
    config does not turn the move off, and says in its note that the gate could
    not be checked rather than claiming a refusal that never happened.
    """
    from raven.agent.workdir import validate_override
    from raven.config.loader import load_config

    try:
        home = load_config().workspace_path if engine_workspace is None else engine_workspace
        validate_override(workspace, home)
    except ValueError:
        return False
    except Exception:  # noqa: BLE001 - a config that cannot be read answers nothing
        logger.debug("acp: the engine config could not be read to gate {}", workspace, exc_info=True)
        return None
    return True


def _child_home(env: Mapping[str, str]) -> Path:
    """The data root the ACP child runs on, from the ``RAVEN_HOME`` its row hands it.

    Every local row carries one: a seed row has the host's home filled in
    (:func:`raven.agent.subagent.builtin_agents._acp_host_override`), and a row
    may replace it with another instance's. No value means the child inherits
    this process's environment, which ``raven_home`` already answers.
    """
    text = str(env.get(HOME_ENV_VAR, "") or "").strip()
    return Path(text).expanduser() if text else raven_home().expanduser()


def _child_config_path(home: Path, command: str | Sequence[str] | None) -> Path:
    """The config file the child reads: its own ``--config`` if it was given one, else its home's.

    ``--config`` outranks ``RAVEN_HOME`` in the child, and a host started with
    one passes it to the agent it launches, so the row's environment alone does
    not name the file.
    """
    argv: Sequence[str] = ()
    if command:
        try:
            from raven.acp_client.client import command_argv

            argv = command_argv(command) if isinstance(command, str) else command
        except ValueError:
            argv = ()
    for index, word in enumerate(argv):
        if word == "--config" and index + 1 < len(argv):
            return Path(argv[index + 1]).expanduser()
        if word.startswith("--config="):
            return Path(word.split("=", 1)[1]).expanduser()
    return home / CONFIG_FILENAME


def _child_workspace_path(home: Path, command: str | Sequence[str] | None) -> Path | None:
    """The ``workspace_path`` the child's own config resolves, not this host's.

    ``None`` when that config cannot be read: the engine boots on defaults, but
    what its gate will answer is then unknown, and a caller must not present a
    guess as the gate's answer. The dispatch falls back to the containment test
    and says in its note that the gate could not be checked.

    The gate is per engine instance, and the ACP row may hand the child a
    ``RAVEN_HOME`` of its own. Judging the caller's workspace against this
    host's gate leaves the child's refusal in place: with this host's engine
    home moved outside the caller's workspace the host gate accepts a directory
    the child still refuses, and the session dies on the original ``-32602 cwd
    is not usable``.

    The default follows the child's home, exactly as ``Config.workspace_path``
    derives it for the host. That property cannot be used here: it reads this
    process's ``RAVEN_HOME`` and would answer for the wrong instance.
    """
    from raven.config.loader import load_config
    from raven.config.schema import AgentDefaults

    try:
        config = load_config(_child_config_path(home, command))
        raw = config.agents.defaults.workspace
    except Exception:  # noqa: BLE001 - a config the child cannot read answers nothing
        logger.debug("acp: the child config under {} could not be read to gate", home, exc_info=True)
        return None
    if raw == AgentDefaults.model_fields["workspace"].default:
        return home / "workspace"
    return Path(raw).expanduser()


def _reported_workspace(initialize: Any) -> Path | None:
    """The engine workspace the child reported in its handshake, if it reported one.

    A built-in agent is started by a launcher (``agents/<product>/run.py``),
    and the launcher renders the config its child loads: ``agents.defaults.
    workspace`` is a path the launcher computes, not the one in the child's
    ``RAVEN_HOME``. Reading that file here answered for an engine the child
    does not run -- a host config with the engine home outside the caller's
    workspace accepted a directory the rendered config refuses, and the
    session died on the original ``-32602``.

    The child is already running when this is asked (the pool has completed
    its handshake), so the answer costs nothing and cannot drift from the gate
    that will hold the session: the same process reports the same
    ``workspace_path`` its ``_validated_cwd`` reads.
    """
    meta = initialize.get("_meta") if isinstance(initialize, dict) else None
    value = meta.get(protocol.ENGINE_WORKSPACE_KEY) if isinstance(meta, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser()


def _reachable_session_cwd(
    workspace: str | Path,
    agent: str,
    initialize: Any,
    *,
    session_key: str,
    handle: str,
    env: Mapping[str, str] | None = None,
    command: str | Sequence[str] | None = None,
) -> str:
    """The workspace a local session gets, moved off a directory the engine refuses.

    The engine refuses a session whose working directory is its own home, an
    ancestor of it, or inside its protected trees: the per-turn checkpoint
    would commit the data directory into a shadow repository. A caller launched
    from ``$HOME`` names just such an ancestor. The check stays; when the
    workspace is one it refuses, the turn works in a directory under the data
    root's scratch tree instead, which the same check accepts. Those lanes are
    reclaimed once the host that used them is gone (``_prune_lanes``), never
    while it is running.

    Which workspaces those are is the gate's own answer, read from it
    (``_gate_accepts``) rather than restated here. Restating it moved a
    workspace the gate accepted: with ``agents.defaults.workspace`` pointing
    this host's engine home outside the data root, a caller's ``$HOME`` is
    neither the home nor an ancestor nor inside its trees, so the gate takes
    it, and a containment test on the data root moved it anyway. So the
    invariant is exact in both directions: accepted is opened as given, refused
    is moved.

    The engine that matters is the child's, not this host's. An ACP row may hand
    the child a ``RAVEN_HOME`` of its own, and then the child's gate is the one
    the session is held to. The child is asked first (``_reported_workspace``),
    because a launcher renders the config its child loads and the file in its
    home is then only the launcher's source; ``_child_workspace_path`` is the
    fallback for a child that does not report one. Asking this host's gate
    instead would leave a child's refusal, and the original failed handshake,
    in place. ``env`` is the row's environment, ``command`` its command line.

    Only raven's own engine, whose gate this is. A peer engine gates on a tree
    this host does not know, and moving a workspace the caller chose would
    carry its files out from under it, so a workspace is left alone for it.
    """
    if agent_info(initialize).get("name") != "raven":
        return str(workspace)
    resolved = Path(workspace).expanduser().resolve()
    child_home = _child_home(env or {})
    child_workspace = _reported_workspace(initialize)
    if child_workspace is None:
        child_workspace = _child_workspace_path(child_home, command)
    accepted = None if child_workspace is None else _gate_accepts(resolved, child_workspace)
    if accepted is not None:
        if accepted:
            return str(workspace)
    elif not child_home.resolve().is_relative_to(resolved):
        # No answer from the gate: the narrower test this one replaced.
        return str(workspace)
    fallback = child_home.resolve() / "tmp" / "subagents" / _fallback_scope(agent, session_key, handle)
    root = fallback.parent
    record = _lane_state(root, fallback.name)
    was_announced = bool(record and record.get("announced"))
    missing = not fallback.exists()
    try:
        fallback.mkdir(parents=True, exist_ok=True)
    except OSError:
        # The handshake refuses the caller's directory with the reason.
        return str(workspace)
    # A lane created again after a reclaim starts empty, and the reader has to
    # hear that: the earlier note promised files that are no longer there. The
    # record is what tells this host apart from one that has never announced
    # the lane -- it is on disk, so a restart or a second process reads it too.
    reset = missing and was_announced
    announce = reset or not was_announced
    if announce:
        generation = int(record.get("generation", 0)) + (1 if reset else 0) if record else 0
        _write_lane_state(
            root, fallback.name, {"generation": generation, "announced": True, "announced_at": int(time.time())}
        )
    else:
        # The record's age is what the sweep measures a lane's silence by, so
        # a lane still in use keeps its record as fresh as its last dispatch.
        record["seen_at"] = int(time.time())
        _write_lane_state(root, fallback.name, record)
    _write_lane_owner(fallback)
    _schedule_lane_sweep(root, current=fallback)
    gate = "unchecked" if accepted is None else "refused"
    return _SessionCwd(str(fallback), announce=announce, reset=reset, gate=gate)


class _SessionCwd(str):
    """The directory a session opens in, plus what the move decided about it.

    A ``str``, so every caller keeps handing it to ``session/new`` unchanged,
    and the note that explains the move reads the decision from the value it is
    given instead of a second table keyed by lane.
    """

    announce: bool
    reset: bool
    gate: str

    def __new__(cls, value: str, *, announce: bool = True, reset: bool = False, gate: str = "refused") -> "_SessionCwd":
        instance = super().__new__(cls, value)
        instance.announce = announce
        instance.reset = reset
        instance.gate = gate
        return instance

    def __reduce__(self):
        # A copy or a pickle of the cwd is still a cwd: the decisions travel
        # with it, or a reader of the copy would be told the wrong story.
        return (type(self), (str(self),), {"announce": self.announce, "reset": self.reset, "gate": self.gate})


def _workspace_note(workspace: str | Path, session_cwd: str, launched: Any) -> str | None:
    """One line, once per lane, and no host path in it.

    Once per lane, not once per turn: the lane is a property of the dispatch,
    so a conversation's second turn said the same thing again, and a reader
    who saw it once needs no reminder that the turn is still in the same
    directory. A lane that was reclaimed and recreated is the one exception:
    it is announced again, saying that it starts empty, because the earlier
    note promised files that are no longer there.

    What was decided rides on the value the dispatch got from
    ``_reachable_session_cwd``: whether to announce at all, whether the lane
    was reset, and what the gate answered. When the gate could not be read the
    note says so rather than claiming a refusal that never happened.

    No path either. The reply is read by whoever the channel is talking to --
    a group chat, a person who is not the operator -- and ``session_cwd`` is
    inside the host's data root, whose absolute path names the operator's home
    and account. ``tmp/subagents`` is where the files are, relative to a data
    directory the reader already knows by name.
    """
    if launched is not None or session_cwd == str(workspace):
        return None
    if not getattr(session_cwd, "announce", True):
        return None
    logger.debug("acp: session for {} runs in {} instead", workspace, session_cwd)
    if getattr(session_cwd, "gate", "refused") == "unchecked":
        reason = (
            "the engine's workspace setting could not be read, so whether it accepts that directory "
            "could not be checked"
        )
    else:
        reason = "the engine will not let a session work in it"
    head = f"Worked in a scratch directory under raven's data directory (tmp/subagents) instead of the workspace it was given: {reason}"
    if getattr(session_cwd, "reset", False):
        return head + "; the one it used before had been reclaimed, so this is a new empty directory"
    return head + "; the files it wrote are there"


class AcpAgentBackend:
    """Runs a task as one ``session/prompt`` against a pooled ACP connection."""

    streams = True
    kind = "acp"

    def __init__(
        self,
        *,
        name: str,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        ready_timeout_ms: int = 30000,
        timeout: int | None = None,
        max_output_chars: int = 30000,
        snapshot: CapabilitySnapshot | None = None,
        capability_fingerprint: str | None = None,
        registry: InstanceRegistry | None = None,
        mcps: list[str] | None = None,
        allow_mcp_secrets: bool = False,
        session_mcp: bool = True,
        pool: Any = None,
        machine: str | None = None,
        remote_cwd: str | None = None,
        preset: str | None = None,
        raven_model: Any = None,
        lend_keys: tuple[str, ...] = (),
        gateway_binding: OpenCodeBinding | None = None,
        gateway_config: Any = None,
    ) -> None:
        self.name = name
        self.command = command
        self.cwd = cwd
        # The registered machine this agent runs on, or None for this computer;
        # see ``raven.acp_client.remote`` for what changes when it is set.
        self.machine = (machine or "").strip() or None
        self.remote_cwd = remote_cwd
        # Which shipped preset this row is, for the readings measured per agent.
        self.preset = preset
        self.raven_model = raven_model
        if gateway_binding is not None and (self.machine or raven_model or preset != "opencode" or env):
            raise ValueError("A managed OpenCode binding requires a dedicated local agent.")
        self._gateway_binding = gateway_binding
        self._gateway_config = gateway_config
        self.lend_keys = () if self.machine or gateway_binding or gateway_config else lend_keys
        self.env = env or {}
        self._package_env = None
        if self.lend_keys and not self.raven_model:
            self._package_env = self.env
            self.env = merge_env(lent_key_env(self), self.env)
        self.ready_timeout_ms = ready_timeout_ms
        self.timeout = timeout
        self.max_output_chars = max_output_chars
        self._snapshot = snapshot
        # The launch digest a minted row belongs to, when no row exists yet.
        self._capability_fingerprint = capability_fingerprint
        # What each live session's model, effort and mode were before this host
        # touched them, and what this host last set them to, live in
        # `_SESSION_STATE`, held per pool slot: a hot apply replaces this
        # instance, and an idle close the process, while the session it
        # describes continues. It has to survive
        # because the agent takes a value and never an "unset", so the only way
        # back to its own choice is to send that choice again -- and nothing
        # else remembers what it was.
        # Values this agent has refused, so a refusal re-attempted on every
        # route into a session -- and on every fresh session a spawn opens --
        # is said once per value rather than once per turn.
        self._model_refused: set[str] = set()
        self._effort_refused: set[str] = set()
        # An instance whose earlier session the agent could not resume, by
        # (session key, handle): the next reply on that handle has to say it
        # starts over. Held until a turn there answers, not only for the turn
        # that met the refusal -- the binding is dropped at that refusal, so a
        # retry after a failed turn opens a fresh session with nothing of its
        # own to report. For this process's life, as the backend is.
        self._resume_lost: dict[tuple[str, str], str] = {}
        # Each session's cumulative cost as last reported, for the cost of its
        # next turn (`_turn_cost`). Only for sessions this process has seen, and
        # only on an agent that resumes them: no other session has a next turn.
        # Keyed by pool slot as well as id: an agent numbers its sessions per
        # process, so two workspaces' connections can both report ``s1`` and a
        # baseline shared between them would book the wrong delta.
        self._session_spend: dict[tuple[tuple[str, ...] | None, str], float] = {}
        # So the pool can drop a baseline for a session it learns was forgotten,
        # without the pool importing this module back.
        _LIVE_BACKENDS.add(self)
        self._registry = registry or get_registry()
        # Which pool this backend's turns are served from. Almost always the
        # process-wide one, and held unresolved until it is used so that
        # ``close_pool`` still means what it says. A caller passes its own when
        # its turns must not disturb the roster's: the pool keys a connection on
        # its launch arguments, ``cwd`` among them, and a caller whose workspace
        # is a throwaway directory therefore never matches a held connection --
        # so on the shared pool it would retire this agent's live connections
        # before opening its own. ``ping_agent`` is that caller.
        self._pool = pool
        self.mcps = mcps
        self.allow_mcp_secrets = allow_mcp_secrets
        self.session_mcp = session_mcp
        self.mcp_source: McpSource | None = None
        # Set by whichever manager dispatches through this backend; see
        # ``bind_session_dir``. ``None`` until then, which is why the recorder is
        # built lazily rather than in this constructor.
        self._session_dir_for: Any = None
        self._event_sink: Any = None
        self._caps_listener: Any = None
        self._unprompted_announce: Any = None

    def _forget_session_and_spend(self, client: Any, session_id: str | None) -> None:
        _forget_session(client, session_id)
        if session_id:
            self._session_spend.pop(_spend_slot(client, session_id), None)

    @property
    def _follows_parent(self) -> bool:
        """Whether this agent runs on the parent's providers, and so on its model.

        Two conditions, and they are the two the listing draws its model rule
        from (``raven.rpc.methods.subagents._model_rule``) -- deliberately the
        same pair, because a row saying its model is managed elsewhere while
        every dispatch moves it is worse than either answer on its own.

        The handshake names raven: a product built on ``raven acp`` says so
        whatever its row is called here.

        And its folder lends it no chat credential of its own. One that does is
        launched on that key with the provider and model beside it, and pushing
        the host's model at it is not merely pointless: a product keying the
        same vendor the host uses (Raven-Research files its key under
        ``providers.openrouter``) takes the switch and answers on the host's
        model, paid for by its own key -- which is the one thing its folder's
        configuration exists to decide.
        """
        if getattr(self._snapshot, "agent_name", "") != "raven":
            return False
        from raven.agent.subagent.vendored_agents import product_llm_key

        return not product_llm_key(self.name)

    @property
    def pool(self) -> Any:
        """The connection pool this backend's turns are served from.

        Resolved on each read rather than in the constructor: ``close_pool``
        replaces the process-wide pool with a fresh one, and a backend that had
        captured the old object would go on acquiring from a closed pool for the
        rest of its life.
        """
        return self._pool if self._pool is not None else get_pool()

    def _resident_sinks(self) -> tuple[Any, Any]:
        """The two callables a resident recorder routes through, bound to this backend.

        Read through self at call time, not captured: the sinks are re-bound on
        every dispatch, so a capture would freeze whichever manager happened to
        dispatch first. `self` is still this backend, though, and a backend lives
        one generation while the pooled connection lives the process -- which is
        why an existing recorder is re-pointed (``_repoint_resident``) rather
        than kept as it was built.
        """
        emit = lambda session_key, event: (  # noqa: E731 - the same shape twice, bind and rebind
            self._event_sink(session_key, event) if self._event_sink is not None else None
        )
        announce = lambda session_key, handle, text, agent=self.name: (  # noqa: E731
            self._unprompted_announce(session_key, agent, handle, text)
            if self._unprompted_announce is not None
            else None
        )
        return emit, announce

    @staticmethod
    def _repoint_resident(connection: Any, emit: Any, announce: Any) -> bool:
        """Re-point the connection's resident recorder, if it has one. True when it did."""
        existing = getattr(connection, "_raven_unprompted", None)
        if existing is None:
            return False
        rebind = getattr(existing, "rebind", None)
        if callable(rebind):
            rebind(emit=emit, announce=announce)
        return True

    def repoint_pooled_resident(self) -> None:
        """Re-point the live pooled connection's recorder at this backend now.

        Called by the manager at the SWAP boundary (`set_submit`, when the new
        generation is given its scheduler) -- never from the binders, which run
        during BUILD while generation N must keep serving untouched, and never
        from the next dispatch, which may come long after an existing agent has
        woken on its own. The pool is process-lifetime; this is the one place
        the surviving transport is rewired, and only once the generation that
        takes it can actually serve a wake. A candidate that fails to assemble
        never reaches here, so N stays connected.
        """
        try:
            connections = self.pool.live(self.name)
        except Exception:  # noqa: BLE001 - a swap must never fail on a transport that cannot be listed
            return
        if not connections:
            return
        emit, announce = self._resident_sinks()
        # One connection per parent binding and loop under the agent's name;
        # every one of them may hold a recorder, and every one belongs to this
        # generation now.
        for connection in connections:
            self._repoint_resident(connection, emit, announce)

    def _ensure_unprompted_recorder(self, connection: Any) -> None:
        """Give this connection a resident sink, once.

        Idempotent by an attribute on the connection rather than on this backend:
        connections are pooled per agent and outlive any one backend instance, so
        a flag here would stop re-attaching after a reconnect that cleared it.

        Best-effort: a recorder that cannot be built costs the record of an
        unprompted turn, which is what the situation was before it existed, and
        must not cost the turn now being sent.
        """
        emit, announce = self._resident_sinks()
        if self._repoint_resident(connection, emit, announce):
            return
        try:
            from raven.acp_client.unprompted import UnpromptedRecorder

            recorder = UnpromptedRecorder(
                self.name,
                self._registry,
                self._session_dir_for,
                emit=emit,
                announce=announce,
                locate=lambda sid: self._resident_owner(connection, sid),
                flush_background=getattr(getattr(connection, "client", None), "flush_background", None),
            )
            connection.router.set_resident(recorder)
            connection._raven_unprompted = recorder  # noqa: SLF001 - a marker on a pooled object, and the handle to rebind
        except Exception as exc:  # noqa: BLE001 - never at the cost of the turn being sent
            logger.warning("acp agent {!r}: no unprompted-turn recorder: {}", self.name, exc)

    def bind_event_sink(self, sink: Any) -> None:
        """Take the dispatching manager's event emitter.

        Same shape and same reasoning as ``bind_session_dir``: backends are
        shared across managers, both managers' sinks reach the same subscription
        emitter, and last-writer-wins is therefore correct.
        """
        self._event_sink = sink

    def bind_unprompted_announcer(self, announce: Any) -> None:
        """Take the dispatching manager's wake-the-conversation call.

        Same last-writer-wins shape as the binders around it: every manager's
        announce routes by the session key the call itself carries, so which
        manager is held changes nothing about where a wake lands. The pooled
        connection's resident recorder is not touched here: that happens at the
        SWAP boundary (`repoint_pooled_resident`), once the manager can serve.
        """
        self._unprompted_announce = announce

    def bind_caps_listener(self, listener: Any) -> None:
        """Take the dispatching manager's "re-derive the agent table" call.

        Same last-writer-wins shape as the two binders around it, and safe for a
        stronger reason: every manager wants the same rebuild, so which one is
        held makes no difference to what happens.
        """
        self._caps_listener = listener

    def _note_session_model(self, client: Any, session_id: str | None, result: Any) -> None:
        """Remember what a session was on before this host moved it.

        Recorded once per session and never overwritten: on a resumed route the
        reported value already carries whatever this host pushed earlier, so a
        second reading would adopt that as the baseline and clearing would then
        restore the override it was meant to undo.
        """
        if not session_id:
            return
        state = _session_state(client, session_id)
        if getattr(client, "raven_model_ids", None):
            state.model_menu = result
        if state.model_baseline:
            return
        current = read_session_current_model(result)
        if current:
            state.model_baseline = current

    def _note_session_mode(self, client: Any, session_id: str | None, result: Any) -> None:
        """Remember the mode a session opened on, for a menu that is effort."""
        if not session_id:
            return
        state = _session_state(client, session_id)
        if state.mode_baseline:
            return
        current = read_session_current_mode(result)
        if current:
            state.mode_baseline = current

    def _note_session_effort(self, client: Any, session_id: str | None, result: Any) -> None:
        """Remember the effort option's id and what the session opened on.

        Both are read from the session response, because the option's id is the
        agent's to name (``effort`` on OpenCode 1.19.4) and a resumed response
        may omit it. The id is taken from every response that names one: a model
        switch answers with the options the new model has, and that is the id a
        later push goes through. The baseline is recorded once per session, for
        the reason :meth:`_note_session_model` gives: a second reading would
        adopt a value this host pushed as the baseline.
        """
        if not session_id:
            return
        state = _session_state(client, session_id)
        option, current, choices = read_session_effort(result)
        if launch := getattr(client, "raven_model_launch", None):
            choices = launch.filter_efforts(choices)
        if option:
            state.option = option
        reported_empty = (
            any(
                isinstance(entry, dict) and entry.get("id") == option and entry.get("currentValue") == ""
                for entry in result.get("configOptions", [])
            )
            if isinstance(result, dict) and option
            else False
        )
        if not state.baseline_known and not state.baseline and (current or reported_empty):
            # Qwen displays an inferred tier even when its private profile sends no effort.
            state.baseline = "default" if launch and self.preset == "qwen_code" else current
            state.baseline_known = True
        if isinstance(result, dict) and isinstance(result.get("configOptions"), list):
            # A response that lists the session's options names its effort menu
            # even by leaving it out: that model has none.
            state.efforts = tuple(choice.value for choice in choices)

    def _relearn_menus(self, result: Any, *, client: Any = None) -> None:
        """Take the modes and models a session response advertises over the cached ones.

        Or, when a newer measurement has been stored since this backend was
        built, take that record instead, so the next response builds on it.
        With no record at all, the first response carrying a menu mints one:
        a boot probe that ran before the provider was configured wrote nothing,
        and without this no successful dispatch could repair it.

        Best-effort at every step. The menus are what the NEXT dispatch and the
        row's picker read, never something this turn depends on, so neither the
        write nor the table rebuild may cost the turn that happened to carry the
        evidence.
        """
        if getattr(client, "raven_model_ids", None):
            return
        if self.raven_model is not None and isinstance(result, dict) and "modes" in result:
            # On agents such as Pi, native modes are effort levels the bound model may not support.
            result = {key: value for key, value in result.items() if key != "modes"}
        try:
            updated = relearn_session_menus(
                self._snapshot,
                result,
                agent=self.name,
                fingerprint=self._capability_fingerprint or "",
            )
        except Exception as exc:  # noqa: BLE001 - a cache refresh must not sink a turn
            logger.warning("acp agent {!r}: refreshing menus from the session failed: {}", self.name, exc)
            return
        if updated is None:
            return
        self._snapshot = updated
        if callable(self._caps_listener):
            try:
                self._caps_listener()
            except Exception:
                logger.exception("acp agent {!r}: rebuilding the agent table failed", self.name)

    def bind_session_dir(self, resolver: Any) -> None:
        """Take the dispatching manager's session-directory rule.

        Backends are shared -- the registry hands one instance to every manager --
        so this is last-writer-wins, and correct for the same reason it is safe:
        the resolver answers where a *session key* keeps its records, and two
        managers looking at one session key mean the same directory. What differs
        between them is which sessions they have, not where a session lives.
        """
        self._session_dir_for = resolver

    def set_mcp_source(self, source: McpSource | None) -> None:
        """Late-bind the host MCP definition source."""
        self.mcp_source = source

    def _adapter_path(self) -> str | None:
        """The PATH the adapter process will see, which is where raven has to be findable.

        Costly exactly once per process: ``login_shell_env`` runs the user's
        login shell with a 15-second budget and memoizes the result, so the
        first caller pays for a slow profile and every later one reads the memo.
        Which caller that is matters -- see :meth:`resolve_mcp_grant_async`.
        """
        return {**login_shell_env(), **self.env}.get("PATH")

    def resolve_mcp_grant(self, mcps: list[str] | None = None) -> McpGrant:
        """Resolve this dispatch against this entry's export policy.

        The adapter's PATH is captured only when this dispatch actually asked
        for servers. It used to be captured first, to build the target, and that
        put :meth:`_adapter_path` on the path of every ordinary dispatch --
        including the ones requesting no MCP at all, whose grant is empty
        whatever the PATH turns out to be.

        Synchronous, because the preflight callers are. A caller with a loop to
        await on should take :meth:`resolve_mcp_grant_async` instead, which keeps
        the capture off it.
        """
        effective = self.mcps if mcps is None else mcps
        stdio_path = self._adapter_path() if effective else None
        target = acp_target(allow_secrets=self.allow_mcp_secrets, stdio_path=stdio_path)
        return resolve_grant(effective, self.mcp_source, target)

    async def resolve_mcp_grant_async(self, mcps: list[str] | None = None) -> McpGrant:
        """:meth:`resolve_mcp_grant` with the PATH capture off the event loop.

        The capture shells out and can block for real seconds on a slow profile
        (nvm/conda init); ``to_thread`` keeps that off the loop, the same way the
        cli transport and the ACP client spawn do it. It is warmed rather than
        read here because the memo is what the synchronous resolution below then
        hits, so the thread hop costs one dispatch per process and nothing after.
        """
        effective = self.mcps if mcps is None else mcps
        if effective:
            await asyncio.to_thread(login_shell_env)
        return self.resolve_mcp_grant(mcps)

    @property
    def _session_mcp_refused(self) -> bool:
        """Whether this dispatch's ``mcpServers`` must be withheld.

        Two unrelated peers earn it, and the two reasons are worth keeping apart.

        **The agent is configured as not isolating** (``sessionMcp: false``).
        Nothing in ``initialize`` reports isolation -- the three shipped adapters
        report the same ``mcpCapabilities`` and only one of them fails to isolate
        -- so this is a declaration on the agent row and not something to probe;
        see ``ThirdPartyAcpSubagentConfig.session_mcp``. It matters because raven
        pools one connection per agent name: on a peer that does not isolate, two
        concurrent sub-agents see each other's servers, so a node deliberately not
        granted one reaches it through the sibling that was.

        **The peer is a raven build that would refuse the field**, answering a
        non-empty ``mcpServers`` with ``-32602`` instead of connecting it. Such a
        build reports the same ``mcpCapabilities`` object as one that honours the
        field, so the only signal is the absence of the ``_meta`` promise
        (``SESSION_MCP_CAPABILITY``) -- read from the snapshot the way
        ``is_stateful`` and ``can_steer`` are, because the decision has to be made
        before any endpoint is opened.

        Absence of the promise is *not* read as a refusal on its own, and this is
        the load-bearing half: stdio servers are the ACP baseline, so
        claude-agent-acp, codex-acp and opencode all accept a bridge stanza while
        declaring nothing, and per-session lifetime for them is the host socket's
        lifetime rather than anything they agreed to. Requiring the promise from
        them would turn their MCP off. So the peer must also identify as a raven,
        by the same ``agentInfo.name`` substring test ``dialect_for`` uses --
        measured: ``raven``, ``raven-ppt`` and ``raven-x-research`` against
        ``@agentclientprotocol/claude-agent-acp``, ``@agentclientprotocol/codex-acp``
        and ``OpenCode``.

        An unmeasured agent has no snapshot and is therefore never refused by the
        second branch, which leaves the pre-existing ``-32602`` as its failure and
        never silences a peer that would have worked.

        That second branch is transitional by intent: every raven fork is meant to
        serve per-session MCP, so it exists for the window in which a fork has not
        taken the code yet, not as a standing policy about forks. The first is not
        transitional -- it is the peer's own property.
        """
        from raven.agent.subagent.backends import session_mcp_delivered

        return not session_mcp_delivered(session_mcp=self.session_mcp, snapshot=self._snapshot, machine=self.machine)

    def _mcp_note(self, grant: McpGrant, lent: tuple[str, ...] | None = None) -> str:
        """Every secret-free reason this dispatch's MCP is degraded, and on a machine, how it was delivered.

        The withholding decided here is not a ``McpGrant`` reason, so it is
        joined onto ``note_text`` rather than routed through it -- a grant whose
        servers all resolved cleanly still owes the user this sentence, because a
        sub-agent that silently received no servers looks exactly like one nobody
        configured. ``lent`` is what a run on a machine was handed through the
        machine's node (``None`` for a run here): the names, or none when the
        node carries no streams.
        """
        notes = []
        if lent is not None and grant.granted and self.machine:
            names = ", ".join(repr(server.name) for server in grant.granted)
            if lent:
                notes.append(
                    f"MCP servers {names} were lent to acp agent {self.name!r} through the Raven node on machine "
                    f"{self.machine!r}: the servers themselves run here"
                )
            else:
                notes.append(
                    f"MCP servers {names} were not lent to acp agent {self.name!r}: the Raven node on machine "
                    f"{self.machine!r} carries no MCP streams (it serves without a daemon)"
                )
        if self._session_mcp_refused and grant.granted:
            names = ", ".join(repr(server.name) for server in grant.granted)
            if not self.session_mcp and is_mirasim_preset_name(self.preset):
                notes.append(
                    f"MCP servers {names} were withheld because acp agent {self.name!r} runs on Mira's host, "
                    f"which takes no per-session servers: nothing handed over could reach the agent"
                )
            elif not self.session_mcp:
                notes.append(
                    f"MCP servers {names} were withheld because acp agent {self.name!r} is configured as not "
                    f"keeping one session's servers to that session (sessionMcp: false); raven pools one "
                    f"connection per agent, so delivering them would offer this dispatch's servers to every "
                    f"concurrent sub-agent of that agent. Set sessionMcp: true once it isolates"
                )
            else:
                notes.append(
                    f"MCP servers {names} were withheld because acp agent {self.name!r} is a raven build that "
                    f"does not declare per-session MCP support ({SESSION_MCP_CAPABILITY}); sending them would "
                    f"fail the session instead of degrading it. Upgrade that agent's raven to deliver them"
                )
        if note := grant.note_text():
            notes.append(note)
        return "; ".join(notes)

    @contextmanager
    def _annotate_mcp_failure(self, grant: McpGrant) -> Iterator[None]:
        """``mcp_grant.annotate_mcp_failure`` over :meth:`_mcp_note`.

        Same shape and same reason, one note wider: the withholding this backend
        decides is not a ``McpGrant`` reason, so the generic helper cannot see it,
        and a dispatch that failed *because* its tools never arrived would
        otherwise carry no word of why.
        """
        try:
            yield
        except SubagentActionAbortedError:
            raise
        except Exception as exc:
            if note := self._mcp_note(grant):
                raise McpDispatchError(f"{exc}\n\n[raven] {note}.") from exc
            raise

    @asynccontextmanager
    async def _mcp_endpoints(
        self, node_id: str, grant: McpGrant, launched: _OnMachine | None = None
    ) -> AsyncIterator[list[dict[str, Any]] | _Lent]:
        """The bridge stanzas for one dispatch, live for exactly as long as it runs; on a machine, the endpoints to pair.

        ``launched`` is the dispatch's place on its machine, when it has one:
        the endpoints are opened here all the same, and what is yielded is
        :class:`_Lent`; ``_lent_stanzas`` binds the endpoints to the acquired
        agent's task before handing its bridge to the session. A host without
        Unix sockets uses authenticated loopback endpoints for both paths.

        ``node_id`` is this dispatch's identity -- a DAG node's id, a spawn's
        task id -- because reaping is per node and not per run: a graph of a
        dozen nodes would otherwise hold every node's sockets, and the upstream
        server process behind each of them, open until the whole graph finished.

        Empty when raven is not on the adapter's PATH, and empty when the peer
        would refuse the field (:attr:`_session_mcp_refused`). Nothing is withheld
        silently in either case: ``resolve_grant`` records the first as
        ``command_not_found``, :meth:`_mcp_note` names the second, and the
        dispatch closes with both.

        A grant with nothing to bridge leaves without asking for the adapter's
        PATH at all, and the ask itself is a thread hop: :meth:`_adapter_path`
        can run the login shell, and this runs inside the dispatch's own turn.
        """
        # Both of these come off the host's MCP source: the executor so a bridged
        # stdio server is spawned inside the sandbox the host configured rather
        # than on the host, and the deny set so a tool the host switched off is
        # unreachable through the relay too. Without them the endpoint has the
        # mechanism and no policy.
        if (managed := getattr(launched, "managed", None)) is not None:
            if grant.granted or grant.withheld or grant.missing:
                raise AcpConnectionError("A managed remote dispatch cannot depend on Host MCP servers.")
            async with managed.lifecycle():
                yield []
            return
        provider = getattr(self.mcp_source, "executor_provider", None)
        endpoints = McpEndpoints(
            executor_provider=provider() if callable(provider) else None,
            disabled_tools=frozenset(grant.disabled_tools),
        )
        try:
            if not grant.granted:
                yield []
                return
            # On a machine the agent runs the node's bridge, not this
            # computer's: no raven need be on the adapter's PATH there.
            argv = None if launched is not None else bridge_command(path=await asyncio.to_thread(self._adapter_path))
            if (argv is None and launched is None) or self._session_mcp_refused:
                if self._session_mcp_refused:
                    # Two independent reasons reach here and they call for
                    # different actions, so they must not share a sentence: one
                    # is answered by upgrading that agent's raven, the other by
                    # the peer learning to isolate. ``_mcp_note`` already tells
                    # them apart on the reply; this is the operator's copy.
                    logger.warning(
                        "acp agent {!r}: withholding {} MCP server(s); {}",
                        self.name,
                        len(grant.granted),
                        "configured as not keeping a session's servers to that session (sessionMcp: false)"
                        if not self.session_mcp
                        else f"a raven build with no {SESSION_MCP_CAPABILITY} declaration",
                    )
                yield []
                return
            paths = {
                server.name: str(
                    await endpoints.open(
                        node_id,
                        server.name,
                        server.config,
                        http_auth=await _bridged_auth(server.name, server.config, scope=server.scope),
                    )
                )
                for server in grant.granted
            }
            if launched is None:
                yield grant.with_endpoints(paths).for_acp(argv or [])
                return
            try:
                yield _Lent(paths)
            finally:
                await launched.link.unlend(launched.target.id, node_id)
        finally:
            # Through close(), never by closing the listeners here: it also
            # cancels the in-flight relays, and without that wait_closed blocks
            # for as long as the sub-agent keeps its bridge open -- which is
            # exactly this moment.
            await endpoints.close(node_id)

    async def _lent_stanzas(
        self, endpoints: list[dict[str, Any]] | _Lent, launched: _OnMachine | None, client: Any, node_id: str
    ) -> tuple[list[dict[str, Any]], tuple[str, ...] | None]:
        """The stanzas ``session/new`` carries, and on a machine the names lent: the node's bridge, once per server.

        Here, the stanzas as opened. On a machine, each server is one stdio
        stanza running the machine's own bridge (``node/hello`` says its argv),
        named by the agent's task there, this dispatch (what the host pairs
        the stream with) and the server; nothing of the server's definition is
        in it. A node that offers no bridge -- one serving without a daemon --
        gets no stanzas, and the reply says so (``_mcp_note``).
        """
        if not isinstance(endpoints, _Lent):
            return endpoints, None
        if launched is None or not endpoints.paths:
            return [], ()
        argv = await launched.link.bridge_argv(launched.target.id)
        task = getattr(getattr(client, "endpoint", None), "task", None)
        if argv is None or not isinstance(task, str) or not task:
            return [], ()
        launched.link.lend(launched.target.id, node_id, endpoints.paths, task=task)
        return [
            {
                "name": name,
                "command": argv[0],
                "args": [*argv[1:], "--task", task, "--lend", node_id, "--server", name],
                "env": [],
            }
            for name in endpoints.paths
        ], tuple(endpoints.paths)

    @property
    def is_stateful(self) -> bool:
        """Whether reusing a handle continues this agent's session.

        Read from the handshake snapshot, never declared: a cli entry derives this
        from ``resume_command`` because that is the mechanism that would have to
        deliver it, and for acp the equivalent mechanism is whichever reopening
        call the agent declared -- ``session/load`` or ``session/resume``, see
        :func:`~raven.acp_client.capabilities.reopens_sessions`.

        Measured 2026-09-07: github-copilot, codebuddy and pi-acp all report
        ``resume: false`` alongside ``loadSession: true`` and all three resume
        correctly when ``session/load`` is called. Read from ``resume`` alone, they
        were stateless -- which never reached the load call, and cost them their
        strip row and their place among the spawn schema's ``instance`` targets.
        """
        return self._snapshot is not None and reopens_sessions(self._snapshot)

    def _gateway_endpoint(self, client: Any) -> Any:
        # A private endpoint without load support still owns a disposable home.
        if self._gateway_binding is not None or self._gateway_config is not None:
            if hasattr(client.endpoint, "gateway_sessions"):
                return client.endpoint
        return None

    def _gateway_sessions(self, client: Any) -> dict[tuple[str, ...], str] | None:
        return getattr(self._gateway_endpoint(client), "gateway_sessions", None)

    def _stateful_on(self, client: Any) -> bool:
        if self.machine and self._gateway_config is not None:
            return False
        endpoint = self._gateway_endpoint(client)
        return endpoint.gateway_sessions is not None if endpoint is not None else self.is_stateful

    def _direct_profile(self, client: Any) -> str | None:
        if self.raven_model is None or self._gateway_config is not None:
            return None
        launch = getattr(client, "raven_model_launch", None)
        return launch.identity if launch is not None else None

    @staticmethod
    def _gateway_key(skey: str, handle: str, entry: str | None) -> tuple[str, ...]:
        return (skey, entry, handle) if entry else (skey, handle)

    def has_gateway_session(self, skey: str, handle: str, entry: str, generation: str) -> bool:
        if self.machine or (self._gateway_binding is None and self._gateway_config is None):
            return False
        key = self._gateway_key(skey, handle, entry if entry != self.name else None)
        for conn in self.pool.connections(self.name):
            sessions = self._gateway_sessions(conn.client)
            if sessions and conn.alive and (known := sessions.get(key)):
                if _session_state(conn.client, known).instance_generation == generation:
                    return True
        return False

    async def _resident_owner(self, connection: Any, session_id: str) -> tuple[str, str, str, str] | None:
        """Verify this slot's owner against the binding still held by that instance."""
        client = connection.client
        state = _records_of(client).get(session_id)
        if state is None or state.instance_key is None:
            return None
        skey, entry, handle = state.instance_key
        if connection.router.owners.get(session_id) != skey:
            return None
        row = await asyncio.to_thread(self._registry.read_binding, skey, entry, handle)
        if not row or _records_of(client).get(session_id) is not state:
            return None
        generation = instance_generation(row)
        if state.instance_generation and state.instance_generation != generation:
            return None
        profile = self._direct_profile(client)
        sessions = self._gateway_sessions(client)
        if sessions is not None:
            actual = sessions.get(self._gateway_key(skey, handle, entry if entry != self.name else None))
        elif entry != self.name:
            actual = (row.get("routedSessions") or {}).get(self.name, {}).get(profile or "native")
        elif profile:
            actual = (row.get("directSessions") or {}).get(profile)
        else:
            actual = row.get("agentId")
        return (skey, entry, handle, generation) if actual == session_id else None

    async def _bind_session(
        self,
        client: Any,
        skey: str,
        handle: str,
        session_id: str | None,
        *,
        retiring: str | None = None,
        route_entry: str | None = None,
    ) -> None:
        endpoint = self._gateway_endpoint(client)
        if endpoint is not None:
            sessions = endpoint.gateway_sessions
            if sessions is None:
                return
            key = self._gateway_key(skey, handle, route_entry)
            if session_id is None:
                if retiring is None or sessions.get(key) == retiring:
                    sessions.pop(key, None)
            else:
                state = _session_state(client, session_id)
                row = await asyncio.to_thread(self._registry.spawn_entry, skey, route_entry or self.name, handle)
                generation = instance_generation(row)
                if state.instance_generation is None or state.instance_generation == generation:
                    state.instance_generation = generation
                    sessions[key] = session_id
        elif (profile := self._direct_profile(client)) or route_entry:
            identity = session_id or retiring
            generation = _session_state(client, identity).instance_generation if identity else None
            await self._registry.bind_direct(
                skey,
                route_entry or self.name,
                handle,
                profile or "native",
                session_id,
                generation,
                retiring,
                target=self.name if route_entry else None,
            )
        elif session_id is None:
            await self._registry.unbind(skey, self.name, handle)
        else:
            await self._registry.commit(skey, self.name, handle, session_id, kind="acp")
        if session_id:
            _session_state(client, session_id).instance_key = (skey, route_entry or self.name, handle)

    async def _model_options(
        self,
        session_model: str | None,
        binding: dict[str, str],
        workspace: Path,
        cwd: str,
        launched: _OnMachine | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        gateway = self._gateway_binding
        if self._gateway_config is not None and not session_model:
            if launched is not None and launched.managed is not None:
                return launched.managed.model(binding), {}
            from raven.agent.subagent.backends.gateway_host import local_binding

            gateway = await local_binding(self._gateway_config, self.pool)
        if gateway is not None and not session_model:
            managed = await gateway.prepare(binding, cwd)
            return managed.launch, {"launcher": managed.spawn}
        if self.lend_keys and (session_model or self.raven_model is None):
            # Only native sessions may borrow keys. The package fetch sees the configured environment alone.
            native = merge_env(await asyncio.to_thread(lent_key_env, self), self.env) if self.raven_model else self.env
            return None, {"launch_env": native}
        reuse = await self._model_launch(session_model, binding, workspace=workspace)
        return reuse, {"launch_command": reuse.command, "launch_env": reuse.env} if reuse is not None else {}

    async def _model_launch(
        self, session_model: str | None, binding: dict[str, str], *, workspace: Path | None = None
    ) -> Any:
        """Resolve a row's current connection without putting credentials in its pool identity."""
        if self.raven_model is None or session_model:
            return None
        from raven.agent.subagent.backends.model_reuse import prepare_launch
        from raven.config.loader import load_config

        # A connect probe runs before the candidate row is saved. Only the
        # provider settings may come from disk, never the launcher's identity.
        cfg = self._gateway_config or self
        launch = prepare_launch(cfg, self.raven_model, load_config(), workspace=workspace, binding=binding)
        await launch.warm_catalog()
        binding["RAVEN_CONNECTOR_MODEL_BINDING"] = launch.identity
        return launch

    async def run(
        self,
        task: str,
        *,
        task_id: str,
        workspace: Path,
        executor: Any,
        session_key: str | None = None,
        instance: str | None = None,
        provider: LLMProvider | None = None,
        model: str | None = None,
        mcps: list[str] | None = None,
        mcp_grant: McpGrant | None = None,
        mode: str | None = None,
        # Not `model` above, which is the PARENT's and rides out as
        # RAVEN_PARENT_MODEL: this is what this agent should answer with.
        session_model: str | None = None,
        # The row's reasoning effort, a value from its thought_level menu.
        session_effort: str | None = None,
        authored_task: str | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        media: Sequence[Media] = (),
        # Whether the caller reports the reply itself (the manager's announce)
        # and removes the run's record on its machine then
        # (`remote_runs.forget_dispatch`); otherwise the record goes as this
        # returns, as for a caller that takes the reply as its own result.
        reported_by_caller: bool = False,
        route_entry: str | None = None,
    ) -> str:
        # The parent binding is forwarded when the pooled ACP worker launches.
        # Without this, a long-lived worker keeps the provider/model captured
        # during its first startup even after the WebUI session switches.
        skey = session_key or "default"
        handle = instance or task_id
        activity.note_delivered(False)
        # Two directories, deliberately not one. `launch_cwd` is where the server
        # process starts and is part of the pool slot: unpinned entries fall back
        # to each workspace and keep independent pooled processes per workspace
        # without evicting sibling turns, while an entry that pins `cwd` (or runs
        # on a remote machine under `launched.root`) folds `launch_cwd` into
        # `config_key` via `cwd_pinned=True` so editing it retires the old process.
        # `session_cwd` is the working directory of the *turn*: the agent binds it
        # as the session's `workdir` and its tools resolve paths against it, so it
        # must be the caller's workspace whatever the entry pinned.
        # Conflating them sent a pinned entry's own folder to `session/new`, and
        # the agent then edited that tree instead of the caller's.
        # An agent on another machine has neither: its machine's Raven node
        # starts it in the entry's root there, and the session works in a
        # directory made under that root (`_on_machine`), never in this
        # computer's workspace, which does not exist there.
        launched = await self._dispatch_machine(handle, task_id, skey, session_model, mcps)
        if launched is not None:
            launch_cwd = launched.root
            session_cwd = launched.session_cwd
            cwd_pinned = True
        else:
            launch_cwd = self.cwd or str(workspace)
            session_cwd = str(workspace)
            cwd_pinned = bool(self.cwd)
        # Nothing is carried to the machine: the files that come with the
        # task are named to the agent by address, and it looks for them there.
        sent_text = task
        if launched is not None and (note := remote.files_note(media, launched.target)):
            sent_text = f"{task}\n\n{note}"
        started = time.monotonic()
        grant = mcp_grant if mcp_grant is not None else await self.resolve_mcp_grant_async(mcps)
        lent: tuple[str, ...] | None = None
        run_activity = activity.current()
        async with self._mcp_endpoints(task_id, grant, launched) as endpoints, AsyncExitStack() as turn:
            with (
                remote_runs.report_on_return(run_activity.managed_result if run_activity else None) as hold_result,
                external_agent_span(agent=self.name, transport="acp", task_id=task_id, instance=handle) as span,
                self._annotate_mcp_failure(grant),
            ):
                # The entry's own budget, not the pool's default: `readyTimeoutMs` is
                # documented as how long the `initialize` handshake may take, and
                # after the handshake moved into the connection it was the one thing
                # that stopped honouring it -- so an operator who raised it for a
                # slow adapter had `verify` pass at 150s and every dispatch fail at
                # the module constant.
                budget = max(1.0, self.ready_timeout_ms / 1000)
                # Handed to the pool apart from the entry's own env: a binding is
                # not a config edit. Folded into `env` it changed the launch key, and
                # the pool answered a second binding by closing the first binding's
                # connection -- mid-turn, if one was running. Kept separate, each
                # binding gets a connection of its own and the two coexist.

                binding: dict[str, str] = {}
                if model and launched is None:
                    binding["RAVEN_PARENT_MODEL"] = model
                parent_provider = str(getattr(provider, "provider_name", "") or "")
                # Not for an agent on another machine: the binding is launch
                # environment for a process of raven's own, and there it would
                # start a second agent process per parent model for nothing.
                if parent_provider and launched is None:
                    binding["RAVEN_PARENT_PROVIDER"] = parent_provider
                parent_protocol = str(getattr(provider, "api_protocol", "") or "")
                if parent_protocol and launched is None:
                    binding["RAVEN_PARENT_PROTOCOL"] = parent_protocol
                # One of raven's own with no pin of its own follows the parent.
                # The binding above puts a fresh worker on the parent's model at
                # launch; this says the same to the session on every route in,
                # because a resumed session keeps whatever it was last put on --
                # a pin since cleared, kept in the agent's own session record
                # across a host restart that forgot it ever pushed one -- and the
                # page then reads "follows the main Raven" over a session that
                # answers on something else. The value is the child's own
                # spelling, `<slug>/<id>`; a parent whose provider names no slug
                # gives it nothing to route by, so nothing is pushed and the
                # launch binding stands. A third party is left alone: the
                # parent's model is not one of its choices.
                if not session_model and model and parent_provider and self._follows_parent:
                    session_model = model if model.startswith(f"{parent_provider}/") else f"{parent_provider}/{model}"
                reuse, launch_options = await self._model_options(
                    session_model, binding, workspace, launch_cwd, launched
                )
                budget = max(budget, 60.0 if reuse is not None and self.preset in {"hermes", "openclaw"} else 0.0)
                launcher = launched.launcher if launched is not None else launch_options.pop("launcher", None)
                connection = await self.pool.acquire(
                    name=self.name,
                    command=self.command,
                    cwd=launch_cwd,
                    cwd_pinned=cwd_pinned,
                    env=dict(self.env if self._package_env is None else self._package_env),
                    binding=binding or None,
                    **launch_options,
                    ready_timeout_s=budget,
                    # On a machine the node starts the process (`launcher`);
                    # the command, root and env still key the connection.
                    machine=self.machine,
                    launcher=launcher,
                )
                client = connection.client
                if reuse is not None:
                    from raven.acp_client.capabilities import verify_model_agent_build

                    verify_model_agent_build(reuse.agent_version, connection.initialize)
                    client.raven_model_launch = reuse
                    client.raven_model_ids = reuse.models
                    client.raven_model_preset = self.preset
                if launched is None:
                    session_cwd = _reachable_session_cwd(
                        workspace,
                        self.name,
                        connection.initialize,
                        session_key=skey,
                        handle=handle,
                        env=self.env,
                        command=self.command,
                    )
                # On a machine, rendered only now: the stanzas name the
                # agent's task there, which the launch just settled.
                mcp_servers, lent = await self._lent_stanzas(endpoints, launched, client, task_id)
                # Marked after acquire, so a call's range covers its own traffic and
                # not the handshake of a connection it merely inherited. The pool
                # records where that handshake ends, and it is carried alongside so a
                # reader of one call can still find it.
                journal = client.journal
                frames_start = journal.offset if journal is not None else None

                from raven.agent.subagent.backends.model_reuse import model_session_meta

                session_meta = model_session_meta(
                    getattr(client, "raven_model_preset", None),
                    dialect_for(connection.initialize).session_open_meta(),
                )
                async with self._locked_session(
                    connection,
                    turn=turn,
                    route_entry=route_entry,
                    cwd=session_cwd,
                    skey=skey,
                    handle=handle,
                    budget=budget,
                    mcp_servers=mcp_servers,
                    router=connection.router,
                    mode=mode,
                    session_model=session_model,
                    session_effort=session_effort,
                    session_meta=session_meta or None,
                ) as (session_id, resumed):
                    if journal is not None:
                        # Inside the marked range on purpose, so the per-call copy of the
                        # frames carries the line that says whose call they are.
                        journal.bind(
                            {
                                "session": session_id,
                                "agent": self.name,
                                "instance": handle,
                                "task_id": task_id,
                                "session_key": skey,
                                "resumed": resumed,
                            }
                        )
                    record_session(span, session_id=session_id, resumed=resumed)
                    # A run on a machine is remembered here while it is in flight,
                    # so a process after this one can pick it up where this one
                    # left it (remote_runs): removed when the turn ends here, kept
                    # when this process stops and leaves the agent to the machine.
                    tracker = (
                        self._track_on_machine(
                            client,
                            connection,
                            session_id=session_id,
                            skey=skey,
                            handle=handle,
                            task_id=task_id,
                            session_cwd=session_cwd,
                            launch_cwd=launch_cwd,
                        )
                        if launched is not None
                        else None
                    )

                    # Snapshotted before the prompt so the error below names what this
                    # turn ran into rather than what the connection has ever refused.
                    refused_before = client.refusal_count
                    # From the live handshake, not the stored snapshot: this is the
                    # process actually answering, and a snapshot can be stale.
                    # `session_cwd` rather than `workspace`: it is the directory the
                    # agent's own tools resolve against, so it is where a file this
                    # turn writes actually lands.
                    collector = _TurnCollector(
                        on_delta,
                        dialect_for(connection.initialize),
                        prompt=task,
                        workspace=Path(session_cwd) if launched is None else None,
                        limit=self.max_output_chars,
                        track_files=launched is None,
                        agent_version=agent_version(connection.initialize),
                        steps=LiveSteps(span, prompt=task),
                        agent=self.name,
                    )
                    # Built here, in the turn's context, for the reason `_TurnCollector`
                    # documents: the read loop's ContextVars predate this run, and the
                    # asker is bound per turn.
                    elicitor = Elicitor(self.name, handle, dialect_for(connection.initialize))
                    # Built here for the same reason and bound to this connection's
                    # client, because the answer goes back as a request rather than as
                    # this frame's return value.
                    responder = AskUserResponder(self.name, handle, clarify_responder(client))
                    connection.router.reserve(session_id, skey)
                    await connection.router.take_over(session_id, collector)
                    # Once per connection, and here because this is where the pieces
                    # it needs are in hand. What it records is what the agent does
                    # when no run of raven's is attached -- an on-call wake, above
                    # all -- which before this was dropped at the router with a
                    # debug line. After the session's own take_over, so a turn that
                    # is starting owns the session before the resident sink exists.
                    self._ensure_unprompted_recorder(connection)
                    connection.elicitors.attach(session_id, elicitor)
                    connection.responders.attach(session_id, responder)
                    if self.can_steer or steer_offered(connection.initialize):
                        activity.offer_steer(collector._run, self._steerer(client, session_id))
                    answered = False
                    # Whether the prompt went out: a turn that ended before it
                    # did has no step to record, and a prompt step would say the
                    # agent was asked what it never received.
                    prompt_out: list[int] = []
                    control = collector._run.control if collector._run is not None else None
                    prompt_meta = _prompt_meta(skey)
                    if control is not None and report_now_offered(connection.initialize):
                        from uuid import uuid4

                        prompt_token = uuid4().hex
                        prompt_meta[REPORT_NOW_PROMPT_KEY] = prompt_token

                        async def request_report() -> str:
                            if not prompt_out:
                                return "not_running"
                            answer = await client.request(
                                STEER_METHOD,
                                {
                                    "sessionId": session_id,
                                    "intent": "report_now",
                                    "promptId": prompt_token,
                                    "text": REPORT_INSTRUCTION,
                                },
                                timeout=15,
                            )
                            status = answer.get("status") if isinstance(answer, dict) else None
                            return status if status in ("report_requested", "not_running") else "request_failed"

                        control.report_now = request_report

                    def heard_sent(request_id: int) -> None:
                        prompt_out.append(request_id)
                        activity.note_delivered(True)
                        if tracker is not None:
                            tracker.prompt_sent(request_id)

                    deadline_s = _prompt_deadline(self.timeout)
                    prompt_sent_at = time.monotonic()
                    settle_notice: str | None = None
                    try:
                        attachments = (
                            await asyncio.to_thread(lambda: attachment_blocks(media, root=_uploads_root()))
                            if launched is None and media
                            else ()
                        )
                        result = await client.request(
                            "session/prompt",
                            {
                                "sessionId": session_id,
                                "_meta": prompt_meta,
                                # The attachments ride as resource links beside the
                                # text, the block an editor sends for an @-mentioned
                                # file; see raven.agent.subagent.attachments.
                                "prompt": [
                                    {"type": "text", "text": sent_text},
                                    # Links to this computer's files, which an agent
                                    # on another machine cannot open; the manager has
                                    # already told the caller they were not sent.
                                    *attachments,
                                ],
                            },
                            timeout=deadline_s,
                            cancel_session=session_id,
                            sent=heard_sent,
                            answered=collector.prompt_answered,
                        )
                        answered = True
                        # Inside this `try`, so a cancel while the background work
                        # runs takes the cancel arm below: it keeps the first
                        # turn's binding, the frames and the steps of the answered
                        # prompt, all of which the agent did produce.
                        settle_notice = await self._settle(
                            client=client,
                            session_id=session_id,
                            collector=collector,
                            prompt_sent_at=prompt_sent_at,
                            deadline_s=deadline_s,
                            on_machine=launched is not None,
                        )
                    except asyncio.CancelledError:
                        if tracker is not None and remote.leaving():
                            # This process is stopping: the turn goes on under
                            # the machine's daemon, and the manager reads this
                            # dispatch as left, not cancelled.
                            remote_runs.mark_left(task_id)
                        if answered:
                            # The cancel landed in the Background Settle: the
                            # prompt answered and the wake turns ran, and what they
                            # spent is booked here, since the normal path that
                            # books it is not reached. Before the session record
                            # can be forgotten below: the booking reads its model.
                            try:
                                await self._book_usage(
                                    collector,
                                    result.get("usage") if isinstance(result, dict) else None,
                                    client=client,
                                    initialize=connection.initialize,
                                    session_id=session_id,
                                    resumed=resumed,
                                    session_key=session_key,
                                    task_id=task_id,
                                )
                            except Exception:  # noqa: BLE001 - the cancel is what this path raises
                                logger.debug(
                                    "acp agent {!r}: booking a cancelled settle's usage failed",
                                    self.name,
                                    exc_info=True,
                                )
                        unsettled = client.take_unsettled_cancel(session_id)
                        closed = (
                            stop_requested() or (control is not None and control.interrupt_requested)
                        ) and await self._close_stopped_session(
                            client, connection, session_id, prompt_out=prompt_out, tracker=tracker
                        )
                        if not self._stateful_on(client):
                            self._forget_session_and_spend(client, session_id)
                        elif unsettled and not closed:
                            # A turn that outlived the cancel budget can still be
                            # running unless close confirmed it was released.
                            await self._bind_session(
                                client, skey, handle, None, retiring=session_id, route_entry=route_entry
                            )
                            self._forget_session_and_spend(client, session_id)
                        elif not resumed:
                            # The regular commit is unreachable here. Keep the
                            # partial first exchange addressable after a settled
                            # cancel or a successful close.
                            await self._bind_session(client, skey, handle, session_id, route_entry=route_entry)
                        # The frames of a turn that was cut short are the ones worth
                        # having, and this path returns no result to hang them off:
                        # published here or the record of a timed-out call points at
                        # nothing, while the journal holds the whole exchange.
                        cancelled = self._frames(journal, connection, session_id, frames_start)
                        activity.note_frames(cancelled)
                        record_frames(span, cancelled)
                        if prompt_out:
                            await self._write_steps(span, collector, started)
                        raise
                    except Exception:
                        await self._release_failed_session(
                            client, skey, handle, session_id, resumed=resumed, route_entry=route_entry
                        )
                        # The prompt ended with no answer of its own -- its
                        # deadline passed, or the connection went under it. What
                        # the agent said and ran until then is on the collector
                        # and its frames are in the journal; both are kept, as on
                        # a cancel, so the run is not one bar with nothing in it.
                        # Recording must not replace the error being raised; only
                        # a cancel landing while the steps are written does, as a
                        # cancel should.
                        try:
                            failed = self._frames(journal, connection, session_id, frames_start)
                            activity.note_frames(failed)
                            record_frames(span, failed)
                            if prompt_out:
                                await self._write_steps(span, collector, started)
                        except Exception:  # noqa: BLE001 - the turn's own error is the one to raise
                            logger.debug(
                                "acp agent {!r}: recording a failed turn's steps failed", self.name, exc_info=True
                            )
                        raise
                    finally:
                        if tracker is not None:
                            # The record goes with a turn that ended here before
                            # its prompt was out. It stays while this process
                            # leaves the turn running, and, for a caller that
                            # reports the outcome and forgets the record then
                            # (`remote_runs.forget_dispatch`), with the reply or
                            # with the failure of a prompt that went out: a host
                            # that stops between either and its announce has no
                            # other way back to the run, and the machine's record
                            # of the task says how it ended.
                            defer = answered and not reported_by_caller and hold_result(tracker.run)
                            self._untrack(
                                client,
                                tracker,
                                reported_by_caller=reported_by_caller or defer,
                                keep=defer
                                or remote.leaving()
                                or (
                                    tracker.run.grant is not None
                                    and not answered
                                    and tracker.run.prompt_id > 0
                                    and client.endpoint.offline
                                )
                                or (reported_by_caller and (answered or tracker.run.prompt_id > 0)),
                            )
                        activity.offer_steer(collector._run, None)
                        if control is not None:
                            control.report_now = None
                        connection.router.detach(session_id, collector)
                        # Detached, the collector hears nothing more; whatever is
                        # left is settled by `_write_steps`, not by a timer firing
                        # after the turn.
                        if collector.steps is not None:
                            collector.steps.close()
                        connection.elicitors.detach(session_id, elicitor)
                        connection.responders.detach(session_id, responder)
                        # Detaching stops only the *next* request from routing here.
                        # One already put to the user waits on a task of the
                        # connection's, which no part of this teardown reaches --
                        # the pooled connection stays open, so `AcpClient.close`
                        # never cancels it either. Left standing it holds this
                        # conversation's form lock and keeps a sheet up that answers
                        # into a run that is gone.
                        elicitor.cancel()
                        # Same reason, and the same window: a question already put to
                        # the user answers into a run that is gone, and holds this
                        # conversation's lock against the next one while it waits.
                        responder.cancel()

                stop_reason = (result or {}).get("stopReason") if isinstance(result, dict) else None
                activity.note_stop_reason(stop_reason)
                # The agent's own metadata on the response, kept for the run
                # record as sent; the host reads none of it.
                result_meta = result.get("_meta") if isinstance(result, dict) else None
                activity.note_response_meta(result_meta)
                if (
                    collector._run is not None
                    and REPORT_NOW_PROMPT_KEY in prompt_meta
                    and isinstance(result_meta, dict)
                    and result_meta.get(REPORTED_EARLY_KEY) is True
                ):
                    collector._run.reported_early = True
                # The ceiling, from the protocol's own field rather than from the
                # agent's metadata table: every conforming agent reports it here,
                # and the stop reason is a value this design already acts on --
                # where `_meta` is the agent's record the host decides nothing
                # from, which is what the Response Meta term's `_Avoid_` names.
                if stop_reason == "max_tokens":
                    activity.note_output_limit()
                text = collector.text
                frames = self._frames(journal, connection, session_id, frames_start)
                self._record(
                    span,
                    collector,
                    stop_reason=stop_reason,
                    started=started,
                    frames=frames,
                    counted=result.get("usage") if isinstance(result, dict) else None,
                )
                # The steps go to disk last, yielding to the loop as they go, so
                # a cancel landing meanwhile cannot cost the turn its usage or
                # its first-turn binding -- and they go however this ends: a
                # cancel during the booking, or anything the checks raise,
                # since a turn that ended badly is the one worth reading.
                bound = resumed
                try:
                    # Before the checks below: a turn that answered nothing usable
                    # still spent what it spent.
                    await self._book_usage(
                        collector,
                        result.get("usage") if isinstance(result, dict) else None,
                        client=client,
                        initialize=connection.initialize,
                        session_id=session_id,
                        resumed=resumed,
                        session_key=session_key,
                        task_id=task_id,
                    )

                    if not text:
                        tail = client.stderr_tail(1500)
                        span.error(f"empty turn (stopReason={stop_reason})")
                        # An agent that asked raven for something it does not serve --
                        # `fs/read_text_file` and its siblings, permission requests
                        # being answered now -- was told the method does not exist, and
                        # adapters answer that by ending the turn with nothing. The
                        # stderr tail says nothing about it, so name it here or it is
                        # unknowable.
                        refused = client.refusals_since(refused_before, session_id=session_id)
                        # Collapsed: one turn with three tool calls refuses the same
                        # method three times, and naming it three times says no more.
                        asked = f"; refused agent requests: {', '.join(sorted(set(refused)))}" if refused else ""
                        # What the agent's own answer says it spent. A turn that
                        # produced nothing and spent nothing never reached a model:
                        # the turn is empty because the model call was refused, not
                        # because the model had nothing to say. Said here because the
                        # protocol carries it and the reason does not.
                        spent = _tokens_reported(result)
                        quiet = " and reported 0 tokens" if spent == 0 else ""
                        raise AcpEmptyTurnError(
                            f"acp agent {self.name!r} ended its turn with no content{quiet} "
                            f"(stopReason={stop_reason!r}){asked}; stderr tail: {tail or '<empty>'}",
                            tokens=spent,
                            agent_version=_agent_version(connection),
                        )

                    if failed := collector.failed_call_without_answer:
                        label, detail = failed
                        span.error(f"no answer after a failed {label}")
                        # Not `if not text`: this turn said something. What it said
                        # is the plan it had for the call that then failed, and
                        # handing that back made a run that did nothing read as a
                        # completed one whose result was a promise to begin.
                        raise AcpEmptyTurnError(
                            f"acp agent {self.name!r} ended its turn on a failed {label} and answered "
                            f"nothing after it (stopReason={stop_reason!r}); the call reported: "
                            f"{detail.strip() or '<no detail>'}"
                        )

                    if (refused := self._provider_refusal(collector.reply)) is not None:
                        span.error("the reply is the model provider's refusal")
                        raise AcpProviderRefusalError(refused, said=collector.reply)

                    if not resumed and self._stateful_on(client):
                        # Deferred commit, as the cli transport does it: binding a handle
                        # before the first turn succeeded would resume a session that
                        # never produced anything. A settled cancel binds it above
                        # instead -- that session did produce something, and is the one
                        # the next turn has to continue.
                        bound = True
                        await self._bind_session(client, skey, handle, session_id, route_entry=route_entry)
                finally:
                    if not bound:
                        self._forget_session_and_spend(client, session_id)
                    await self._write_steps(span, collector, started)

                reply = await self._finished(collector.reply, stop_reason=stop_reason, span=span, sink=on_delta)
                notes = [self._resume_lost.pop((skey, handle), None), self._mcp_note(grant, lent), settle_notice]
                notes.append(_workspace_note(workspace, session_cwd, launched))
                if launched is not None:
                    # Where to find what it made: the caller's workspace line names
                    # this computer, and what it wrote is there, by address --
                    # nothing is brought back unasked.
                    notes.append(
                        f"Ran on machine {launched.target.label}, in "
                        f"{remote.shown(launched.target, session_cwd)}; the files it wrote are there, "
                        "not on this computer -- read_file, list_dir, find, grep, write_file and edit_file take "
                        "that path as it is, and deliver_files fetches one by it"
                    )
                for note in filter(None, notes):
                    notice = f"\n\n[raven] {note}."
                    activity.append_closing(notice)
                    if on_delta is not None:
                        await on_delta(notice)
                    reply += notice
                return reply

    async def _release_failed_session(
        self, client: Any, skey: str, handle: str, session_id: str, *, resumed: bool, route_entry: str | None = None
    ) -> None:
        unsettled = client.take_unsettled_cancel(session_id)
        if not self._stateful_on(client) or not resumed:
            self._forget_session_and_spend(client, session_id)
        elif unsettled:
            # A timed-out turn that outlived the cancel budget can still be running.
            try:
                await self._bind_session(client, skey, handle, None, retiring=session_id, route_entry=route_entry)
            except Exception:  # noqa: BLE001 - the prompt's own error is the one to raise
                logger.warning(
                    "acp agent {!r}: unbinding failed session {!r} for {} failed",
                    self.name,
                    skey,
                    handle,
                    exc_info=True,
                )
            self._forget_session_and_spend(client, session_id)

    async def _close_stopped_session(
        self,
        client: Any,
        connection: Any,
        session_id: str,
        *,
        prompt_out: Sequence[int],
        tracker: Any,
    ) -> bool:
        """Release the interrupted delegation's session and report whether the agent confirmed it."""
        endpoint = getattr(client, "endpoint", None)
        if (
            not prompt_out
            or not close_offered(connection.initialize)
            or (tracker is not None and remote.leaving())
            or is_draining()
            or getattr(endpoint, "offline", False)
            or getattr(endpoint, "stays", False)
        ):
            return False
        try:
            await client.request("session/close", {"sessionId": session_id}, timeout=_SESSION_CLOSE_S)
        except Exception as exc:  # noqa: BLE001 - the cancel is what this path raises
            logger.warning("acp agent {!r}: session/close for {} failed: {}", self.name, session_id, exc)
            return False
        finally:
            # The agent may release the session before its response is lost
            # or fails. Reopen on the next dispatch, even after a close error.
            connection.router.seen.discard(session_id)
        return True

    async def _settle(
        self,
        *,
        client: Any,
        session_id: str,
        collector: _TurnCollector,
        prompt_sent_at: float,
        deadline_s: float | None,
        on_machine: bool,
    ) -> str | None:
        """Wait, after the prompt answered, for the background work its turn left running.

        The Background Settle: ``None`` once the work has ended, or at once for
        an agent whose stream never reported a session state this run; else the
        closing notice of a run that stopped waiting first -- at the ceiling,
        at the deadline, or with the connection gone. Either way the run then
        returns the reply it has: the agent did answer, and failing the run
        would throw that answer away.
        """
        settle = collector.settle
        collector.prompt_answered()
        if not settle.reporting:
            # Settling needs an idle boundary, and an adapter that reported no
            # session state this run gives none: the answered run ends here, as
            # before. The pinned adapter sends `running` before it answers, so
            # this warning is what makes a change to that frame order visible.
            if collector._dialect.session_open_meta() is not None:
                logger.warning(
                    "acp agent {!r}: session {} answered with no session state frame, "
                    "so its background work is not tracked",
                    self.name,
                    session_id,
                )
            return None
        answered_at = time.monotonic()
        next_alive = answered_at
        why = "cancelled"
        logger.info(
            "acp agent {!r}: session {} settling, background work running: {}",
            self.name,
            session_id,
            settle.running_tasks(),
        )
        try:
            while True:
                now = time.monotonic()
                if settle.done(now):
                    why = "done"
                    return None
                if client.closed or not client.alive:
                    why = "connection"
                    return f"the connection to {self.name} closed before its background work ended"
                tasks = "; ".join(settle.running_tasks())
                left = answered_at + background_settle.SETTLE_CEILING_S - now
                later = "Anything it reports later arrives as its own report"
                if left <= 0:
                    why = "ceiling"
                    minutes = int(background_settle.SETTLE_CEILING_S // 60)
                    if tasks:
                        return f"{self.name} still had background work running after {minutes} min: {tasks}. {later}"
                    return f"{self.name} was still working after {minutes} min. {later}"
                if deadline_s is not None:
                    deadline_left = prompt_sent_at + deadline_s - now
                    if deadline_left <= 0:
                        why = "deadline"
                        if tasks:
                            return f"{self.name} still had background work running at its deadline: {tasks}. {later}"
                        return f"{self.name} was still working at its deadline. {later}"
                    left = min(left, deadline_left)
                wait = min(1.0, left)
                if tasks:
                    # A background command can print nothing for a long time;
                    # without a stamp the DAG would read the quiet as a stall.
                    if now >= next_alive:
                        activity.note_alive(collector._run)
                        next_alive = now + background_settle.ALIVE_EVERY_S
                    wait = min(wait, next_alive - now)
                try:
                    await asyncio.wait_for(collector.settle_changed.wait(), timeout=wait)
                except TimeoutError:
                    pass
                collector.settle_changed.clear()
        except asyncio.CancelledError:
            # A turn that is running or waiting on an action has work to cancel,
            # and a run on a machine this process is leaving goes on there, as on
            # the prompt path.
            if settle.state in ("running", "requires_action") and not (on_machine and remote.leaving()):
                try:
                    await client.notify(
                        "session/cancel", {"sessionId": session_id}, timeout=client_mod._CANCEL_SETTLE_S
                    )
                except Exception:  # noqa: BLE001 - the cancel being raised is what matters
                    logger.debug("acp agent {!r}: session/cancel during the settle failed", self.name, exc_info=True)
            raise
        except Exception as exc:  # noqa: BLE001 - the prompt answered; its reply must not be lost
            why = "error"
            logger.warning("acp agent {!r}: session {} settle failed: {}", self.name, session_id, exc)
            return None
        finally:
            logger.info("acp agent {!r}: session {} settle ended: {}", self.name, session_id, why)
            activity.note_settle(why, [] if why == "done" else settle.running_tasks())

    async def _dispatch_machine(
        self, handle: str, task_id: str, session_key: str, session_model: str | None, mcps: list[str] | None
    ) -> _OnMachine | None:
        if not self.machine:
            return None
        if self._gateway_config is None or session_model:
            return await self._on_machine(handle)
        from raven.acp_client.gateway_dispatch import GatewayDispatch
        from raven.ops.remote_path import gateway_nodes

        if self.mcps or mcps or self.allow_mcp_secrets or remote_path.nodes() is None:
            raise AcpConnectionError("Managed remote execution requires a Node and cannot use Host MCP servers.")
        target = await asyncio.to_thread(remote.machine, self.machine)
        link = gateway_nodes()
        cwd, since = await link.session_dir(target.id, remote.session_root(self.remote_cwd, handle))
        # DAG node names are session-scoped. Each scheduled attempt has its own activity.
        run = activity.current()
        scope = (session_key, task_id, run.uid if run else None)
        dispatch_id = hashlib.sha256(repr(scope).encode()).hexdigest()
        managed = await GatewayDispatch.prepare(self._gateway_config, link, cwd, dispatch_id)
        return _OnMachine(target, remote.root_of(self.remote_cwd), cwd, since, link, managed.launch, managed)

    async def _on_machine(self, handle: str) -> _OnMachine:
        """This dispatch's place on its machine, or a connection error that says why not.

        The session directory is made fresh for every dispatch, never cached:
        one removed on the machine between two dispatches would otherwise be
        named to ``session/new`` and refused there, and the round trip costs
        milliseconds on the link against a turn. The launcher is handed to the
        pool, which calls it only when no connection of this entry is live.
        """
        try:
            target = await asyncio.to_thread(remote.machine, self.machine or "")
        except remote.RemoteMachineError as exc:
            raise AcpConnectionError(f"acp agent {self.name!r}: {exc}") from None
        link = remote_path.nodes()
        if link is None:
            raise AcpConnectionError(
                f"acp agent {self.name!r}: this process does not reach registered machines, so it cannot run on "
                f"machine {target.label}"
            )
        root = remote.root_of(self.remote_cwd)
        try:
            session_cwd, since = await link.session_dir(target.id, remote.session_root(self.remote_cwd, handle))
        except remote_path.NodeCallError as exc:
            raise AcpConnectionError(f"acp agent {self.name!r}: {exc}") from None
        # The role goes on before the entry's own map, as the local launch
        # puts it; the host's identity stays here, where it means something.
        env = {**subagent_role_env(), **self.env}

        async def launcher() -> Any:
            try:
                return await link.open_channel(target.id, name=self.name, command=self.command, cwd=root, env=env)
            except remote_path.NodeCallError as exc:
                raise AcpConnectionError(f"acp agent {self.name!r}: {exc}") from None

        return _OnMachine(target=target, root=root, session_cwd=session_cwd, since=since, link=link, launcher=launcher)

    def _track_on_machine(
        self,
        client: Any,
        connection: Any,
        *,
        session_id: str,
        skey: str,
        handle: str,
        task_id: str,
        session_cwd: str,
        launch_cwd: str = "",
    ) -> remote_runs.Tracker | None:
        """The record of this turn on its machine, kept current until the prompt is out (``remote_runs.Tracker``)."""
        endpoint = client.endpoint
        task = getattr(endpoint, "task", None)
        watchers = getattr(endpoint, "watchers", None)
        if not isinstance(task, str) or watchers is None:
            return None
        run = remote_runs.RemoteRun(
            machine=self.machine or "",
            task=task,
            agent=self.name,
            session_key=skey,
            handle=handle,
            task_id=task_id,
            session_id=session_id,
            prompt_id=0,
            next_id=client.next_request_id,
            initialize=connection.initialize,
            launch_key=connection.launch_key,
            config_key=connection.config_key,
            session_cwd=session_cwd,
            stateful=self._stateful_on(client),
            grant=getattr(endpoint, "grant", None),
            launch_cwd=launch_cwd,
            received=int(getattr(endpoint, "received", 0) or 0),
            stderr_received=int(getattr(endpoint, "stderr_received", 0) or 0),
        )
        current = activity.current()
        owner = current.managed_result if current else None
        if run.grant is not None and owner and owner.attempt and (owner.session_key, owner.task_id) == (skey, task_id):
            run.dag_nodes_root = owner.nodes_root
            run.dag_attempt = owner.attempt
            run.dag_run_id = owner.run_id
        elif run.grant is not None and current and current.control and not owner:
            # The Host may stop before the manager can annotate this dispatch.
            run.origin = {"node_id": current.control.call_id, "agent": current.control.agent}
        elif run.grant is not None and current and current.instance:
            session, entry, instance = current.instance
            if (session or "default", instance) == (skey, handle):
                run.direct_agent = entry
                run.origin = {"agent": entry}
        try:
            tracker = remote_runs.Tracker(run, stderr_count=lambda: getattr(endpoint, "stderr_received", 0))
        except OSError as exc:
            if getattr(endpoint, "grant", None) is not None:
                raise AcpConnectionError("Cannot record this managed dispatch before sending its prompt.") from None
            logger.warning(
                "acp agent {!r}: the run on machine {} could not be recorded: {}", self.name, self.machine, exc
            )
            return None
        if run.grant is not None:
            try:
                endpoint.keys.note_session(run.grant, run.session_key, run.task_id)
            except Exception:
                logger.warning("Managed usage attribution unavailable for {}", run.task)
        watchers.append(tracker.received)
        return tracker

    @staticmethod
    def _untrack(client: Any, tracker: remote_runs.Tracker, *, keep: bool, reported_by_caller: bool = False) -> None:
        watchers = getattr(client.endpoint, "watchers", None)
        if watchers is not None:
            try:
                watchers.remove(tracker.received)
            except ValueError:
                pass
        tracker.close(keep=keep, reported_by_caller=reported_by_caller)

    @property
    def can_steer(self) -> bool:
        """Whether this agent takes text mid-turn (``_raven/session/steer``).

        Read from the handshake snapshot like ``is_stateful``: the agent declares
        the extension in ``agentCapabilities._meta``, and calling an undeclared
        extension gets a method-not-found in the middle of somebody's turn. A
        snapshot measured before the agent learned the extension says no; the
        turn itself also asks the live handshake (``steer_offered``), so a stale
        snapshot delays nothing.
        """
        return bool(self._snapshot and self._snapshot.can_steer)

    def _steerer(self, client: Any, session_id: str) -> Callable[[str], Awaitable[str]]:
        """The steer hook for one prompt: merge text into that session's turn.

        Answers the agent's own status -- ``injected`` or ``no_turn`` -- and
        ``unsupported`` if the agent refuses the method after all. Never raises
        for a refusal: the caller is a person typing, and the honest answer is
        a status they can act on.
        """

        async def steer(text: str) -> str:
            try:
                answer = await client.request(STEER_METHOD, {"sessionId": session_id, "text": text}, timeout=30)
            except AcpRemoteError as exc:
                logger.warning("acp agent {!r} refused a steer: {}", self.name, exc)
                return "unsupported"
            status = answer.get("status") if isinstance(answer, dict) else None
            return status if status in ("injected", "no_turn") else "no_turn"

        return steer

    async def _book_usage(
        self,
        collector: _TurnCollector,
        answered: Any,
        *,
        client: Any,
        initialize: Any,
        session_id: str,
        resumed: bool,
        session_key: str | None,
        task_id: str,
    ) -> None:
        """Book the turn's tokens and cost in the usage ledger, as an in-process sub-agent's calls are.

        Not for a raven agent: it books its own calls under the delegating
        conversation (the prompt's ``raven.usage``), so booking its turn here as
        well would count it twice.
        """
        if agent_info(initialize).get("name") == "raven":
            return
        if self.machine and getattr(getattr(client, "endpoint", None), "grant", None) is not None:
            return
        before = self._session_spend.get(_spend_slot(client, session_id), None if resumed else 0.0)
        cost, spent = _turn_cost(collector.usage, before)
        if spent is not None and self._stateful_on(client):
            self._session_spend[_spend_slot(client, session_id)] = spent
        counts = _ledger_counts(collector.turn_counts(answered))
        if counts is None and cost is None:
            return
        state = _session_state(client, session_id)
        model = state.model_pushed or state.model_baseline or ""
        await activity.note_ledger_usage(
            {**(counts or {}), "cost_usd": cost},
            model=model,
            session_key=session_key,
            task_id=task_id,
            counts_known=counts is not None,
        )

    def _provider_refusal(self, reply: str) -> str | None:
        """Why the run failed, when the whole reply is the agent's model provider refusing the call.

        Copilot ends a refused model call as a finished turn whose message is the
        refusal, so neither an empty-turn check nor a failed-call check sees it,
        and handed back it is a completed run whose output is the error. Read only
        for the agent it was measured on.
        """
        if self.preset != "github_copilot" or (refused := github_copilot.read_reply(reply)) is None:
            return None
        return f"acp agent {self.name!r} answered with its model provider's refusal: {refused[0]}"

    async def _finished(
        self,
        text: str,
        *,
        stop_reason: Any,
        span: Any,
        sink: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """The reply, marked when the agent stopped before it had said everything.

        Only ``end_turn`` means the agent finished. Every other stop reason
        leaves a reply that reads complete and is not, and the reader -- the main
        agent as much as a person in a direct chat -- has no other way to tell:
        the text simply ends, mid-thought, and the run is reported as a success.
        Measured, and the reason this exists: a cancelled codex turn returned its
        opening sentence and nothing else, with the span still green.

        Appended rather than raised. A partial answer is worth having, and the
        turn's record already holds it -- discarding it to signal the truncation
        would trade one kind of silence for another.

        The notice is budgeted *before* the reply is clamped, so the one line
        saying the answer is incomplete cannot be the part that gets cut.

        Pushed through ``sink`` as well as returned, because for a caller that
        streamed there is no other way for it to arrive: the return value is
        deliberately not delivered a second time (``AgentLoop.run_turn``), so a
        notice that only rode on it reached the record and never the screen --
        which is the one reader it exists for.

        The *unbounded* callback, not the reply's ``bounded_delta``: that budget
        exists to cap what the agent says, and a reply which saturates it would
        otherwise swallow the one line explaining that it was cut off -- exactly
        the case the notice is for. This line is raven's own and fixed-length.
        """
        if stop_reason in ("end_turn", None):
            return await clamp_output(text, self.max_output_chars, agent=self.name, sink=sink)
        span.error(f"turn ended early (stopReason={stop_reason})")
        logger.warning("acp agent {!r}: turn ended with stopReason={!r}; reply is partial", self.name, stop_reason)
        notice = f"\n\n[raven] {self.name} stopped before finishing (stopReason={stop_reason}); reply is partial."
        activity.append_closing(notice)
        if sink is not None:
            await sink(notice)
        # Both lines can be owed at once -- a turn that was cut short can still
        # have said more than the cap allows -- and `clamp_output` budgets this
        # one first for the same reason it was budgeted first here.
        return await clamp_output(text, self.max_output_chars, agent=self.name, reserved=notice, sink=sink)

    @asynccontextmanager
    async def _locked_session(
        self, connection: Any, *, turn: AsyncExitStack | None = None, **options: Any
    ) -> AsyncIterator[tuple[str, bool]]:
        """Keep replay, session settings and the prompt under the same session lock."""
        opening = None
        if turn is not None and self._stateful_on(connection.client):
            # The first session ID is published only after the first prompt succeeds.
            opening = (options["skey"], options.get("route_entry") or self.name, options["handle"])
            await turn.enter_async_context(connection.session_lock(opening))
        held: str | None = None
        async with AsyncExitStack() as locks:

            async def acquire(session_id: str) -> bool:
                nonlocal held
                if held is not None:
                    await locks.aclose()
                lock = connection.session_lock(session_id)
                waiting = lock.locked()
                await locks.enter_async_context(lock)
                held = session_id
                return waiting

            session_id, resumed = await self._open_session(
                connection.client,
                before_reopen=acquire,
                in_flight=lambda: connection.holds_a_session(excluding=held, opening=opening),
                **options,
            )
            if not resumed:
                # A rejected reopen can fall back to a different session.
                await acquire(session_id)
            yield session_id, resumed

    async def _open_session(
        self,
        client: Any,
        *,
        cwd: str,
        skey: str,
        handle: str,
        budget: float,
        mcp_servers: list[dict[str, Any]],
        router: Any = None,
        mode: str | None = None,
        session_model: str | None = None,
        session_effort: str | None = None,
        session_meta: dict[str, Any] | None = None,
        in_flight: Callable[[], bool] | None = None,
        before_reopen: Callable[[str], Awaitable[bool]] | None = None,
        route_entry: str | None = None,
    ) -> tuple[str, bool]:
        """The session to prompt, and whether it continues an earlier one."""

        async def request_or_busy(method: str, params: dict[str, Any]) -> Any:
            # Keep the connection while a turn may still be making progress.
            try:
                return await client.request(method, params, timeout=budget)
            except AcpTimeoutError:
                if getattr(client, "prompting", False) or (in_flight is not None and in_flight()):
                    raise AcpBusyError(
                        f"acp agent {self.name!r}: {method} timed out after {budget:.0f}s with a turn "
                        f"still pending on this connection. The agent may be busy. Wait for the turn to end "
                        f"before re-dispatching. If the turn stalls or requests still time out, check the "
                        f"agent logs and connection."
                    ) from None
                # Idle the whole budget and silent: nobody is home on this
                # connection, and a retry against it would wait out the same
                # budget against the same silence -- measured 2026-09-02 on the
                # fork, three session opens in a row died on one wedged
                # process because nothing ever gave up on it. Dropping it here
                # is what turns the judge's retry into a fresh launch.
                await self.pool.drop(self.name, client=client)
                raise AcpTimeoutError(
                    f"acp agent {self.name!r}: {method} timed out after {budget:.0f}s with no turn "
                    f"in flight -- the agent answered nothing the whole wait. Its connection was "
                    f"dropped, so a retry launches a fresh agent process instead of waiting out "
                    f"the same silence again."
                ) from None

        lost: str | None = None
        generation = None
        if self._stateful_on(client):
            sessions = self._gateway_sessions(client)
            profile = self._direct_profile(client)

            async def lookup() -> tuple[str | None, str | None]:
                if sessions is None and not profile and not route_entry:
                    return await self._registry.lookup(skey, self.name, handle, kind="acp"), None
                row = await asyncio.to_thread(self._registry.spawn_entry, skey, route_entry or self.name, handle)
                generation = instance_generation(row)
                if sessions is not None:
                    key = self._gateway_key(skey, handle, route_entry)
                    known = sessions.get(key)
                    if known and _session_state(client, known).instance_generation != generation:
                        sessions.pop(key)
                        self._forget_session_and_spend(client, known)
                        known = None
                elif route_entry:
                    known = (row or {}).get("routedSessions", {}).get(self.name, {}).get(profile or "native")
                else:
                    known = (row or {}).get("directSessions", {}).get(profile)
                return known, generation

            known, generation = await lookup()
            while known is not None and before_reopen is not None and await before_reopen(known):
                # A cancelled turn may have retired the binding while this caller waited.
                current = await lookup()
                if current == (known, generation):
                    break
                known, generation = current
            if known is not None:
                if isinstance(client, client_mod.AcpClient):
                    await client.flush_background(known)
                if profile or route_entry:
                    _session_state(client, known).instance_generation = generation
                reopen = {"sessionId": known, "cwd": cwd, "mcpServers": mcp_servers}
                if session_meta is not None:
                    reopen["_meta"] = session_meta
                try:
                    if sessions is not None or (self._snapshot is not None and self._snapshot.can_load):
                        # `session/load` is not a getter: the agent answers it by
                        # replaying the whole transcript as `session/update` frames
                        # (see the fork's `raven/acp/replay.py`). No run is attached
                        # to this session yet, so those frames would fall through to
                        # the connection's resident sink -- the unprompted recorder --
                        # and every resumed turn would log its own history as work
                        # the agent did on its own account, and stream it to the pane
                        # a second time. A sink that drops them holds the session for
                        # the length of the call; the turn's collector takes it over
                        # immediately after.
                        try:
                            async with _replay_dropped(router, known):
                                reopened = await request_or_busy("session/load", reopen)
                        except AcpRemoteError as exc:
                            if not _holds_session(exc):
                                raise
                            reopened = None
                    elif router is not None and known in router.seen:
                        # `session/resume` reopens a session in a process that
                        # does not hold it, and the one that does refuses it
                        # (DeepSeek Harness: `-32602 session is already active`).
                        # This connection served it, so it is live here as it
                        # is. The refusal below covers an adopted connection,
                        # whose process holds sessions this router never saw
                        # opened.
                        reopened = None
                    else:
                        try:
                            reopened = await request_or_busy("session/resume", reopen)
                        except AcpRemoteError as exc:
                            if not _holds_session(exc):
                                raise
                            # Live in a process this connection is not the
                            # record of -- an adopted one, whose router holds
                            # only the session the pick-up seeded. Reading the
                            # refusal as a pruned id dropped a conversation
                            # that was still there.
                            reopened = None
                except AcpRemoteError as exc:
                    # The agent's own store may have pruned this id, or refused
                    # the reopen for a reason of its own. Either way a fresh
                    # session is a working outcome, so drop the stale binding
                    # rather than fail the task -- the instance itself stays on
                    # the strip, see `unbind`.
                    logger.warning(
                        "acp agent {!r}: resuming {}/{!r} failed ({}); starting a fresh session",
                        self.name,
                        handle,
                        known,
                        exc.message,
                    )
                    await self._bind_session(client, skey, handle, None, retiring=known, route_entry=route_entry)
                    self._forget_session_and_spend(client, known)
                    lost = exc.message
                else:
                    if reopened is not None:
                        self._relearn_menus(reopened, client=client)
                        self._note_session_model(client, known, reopened)
                        self._note_session_effort(client, known, reopened)
                        self._note_session_mode(client, known, reopened)
                    await self._settle_session(
                        client,
                        known,
                        mode=mode,
                        session_model=session_model,
                        session_effort=session_effort,
                        budget=budget,
                    )
                    _session_state(client, known).instance_key = (skey, route_entry or self.name, handle)
                    return known, True

        opened = {"cwd": cwd, "mcpServers": mcp_servers}
        if session_meta is not None:
            opened["_meta"] = session_meta
        result = await request_or_busy("session/new", opened)
        self._relearn_menus(result, client=client)
        session_id = (result or {}).get("sessionId") if isinstance(result, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise AcpEmptyTurnError(f"acp agent {self.name!r}: session/new returned no sessionId")
        _fresh_session_state(client, session_id)
        _session_state(client, session_id).instance_generation = generation
        self._note_session_model(client, session_id, result)
        self._note_session_effort(client, session_id, result)
        self._note_session_mode(client, session_id, result)
        await self._settle_session(
            client,
            session_id,
            mode=mode,
            session_model=session_model,
            session_effort=session_effort,
            budget=budget,
        )
        if lost is not None:
            self._resume_lost[(skey, handle)] = (
                f"Instance {handle!r} could not pick up its earlier conversation ({lost}), "
                "so this reply comes from a fresh session that has none of it"
            )
        return session_id, False

    async def _set_model(self, client: Any, session_id: str, model: str | None, *, budget: float) -> None:
        """Put this session on ``model``, or back on its own when that is cleared.

        On every route into a session, for the reason ``_set_mode`` gives below
        and for the same mechanism: the agent binds the choice to the session id
        it holds in memory, so it survives an engine eviction but not a restart
        of the agent process, and the pool relaunches that process whenever the
        launch key changes. Re-asserting each time is what repairs that without
        anyone noticing.

        The channel is ``session/set_config_option`` with ``configId: "model"``.
        ``session/set_model`` is not in the stable schema, and an agent waiting
        for it would never be asked to switch.

        A cleared override is a request too, and that is the half worth spelling
        out. The option takes a value and has no "unset", so dropping the host's
        record restores nothing: the session keeps answering on whatever it was
        last told, while every surface reports the agent's own. The way back is
        to send the session's own baseline again -- the value it reported before
        this host first moved it -- and only when this host did move it, so an
        untouched session still costs no frame at all.

        Never fatal, like the mode beside it. An agent that offers no such option
        answers invalid-params and one that will not take the value answers with
        its own code; either way the task still runs on the agent's own model,
        and failing the run would be a worse outcome than running it on a model
        the caller did not pick. Said once per value: the push is re-asserted
        on every route in and on every session a spawn opens, so a permanent
        refusal would otherwise be a warning per turn for as long as the row
        keeps the pick.
        """
        state = _session_state(client, session_id)
        expected = getattr(client, "raven_model_ids", None)
        if expected and self.preset == "openclaw":
            from raven.acp_client.openclaw_process import confirm_model

            await confirm_model(session_id, {**self.env, **client.raven_model_launch.env}, expected[0], budget)
            state.model_pushed = expected[0]
            return
        if expected:
            from raven.acp_client.capabilities import select_raven_model

            response = await select_raven_model(client, session_id, state.model_menu, expected, budget=budget)
            # The pinned adapter otherwise invokes its fixed title model on this credential.
            if self.preset == "codex" and not state.model_title_set:
                await client.request("session/set_title", {"sessionId": session_id, "title": self.name}, timeout=budget)
                state.model_title_set = True
            state.model_menu = response
            state.model_pushed = read_session_current_model(response)
            self._note_session_effort(client, session_id, response)
            return
        pushed = state.model_pushed
        if model:
            target = model
        elif not pushed:
            # Nothing asked for and nothing of this host's to undo.
            return
        else:
            target = state.model_baseline
            if not target:
                # Moved, and the agent never said what it was on beforehand. Said
                # out loud rather than left as a silent no-op, because the reader
                # has just asked for something this cannot deliver.
                logger.warning(
                    "acp agent {!r}: session {} was put on {!r} and reported no earlier model; "
                    "cannot restore the agent's own",
                    self.name,
                    session_id,
                    pushed,
                )
                state.model_pushed = ""
                return
        try:
            response = await client.request(
                "session/set_config_option",
                {"sessionId": session_id, "configId": "model", "value": target},
                timeout=budget,
            )
        except AcpRemoteError as exc:
            self._say_model_refused(
                target,
                "acp agent {!r}: session {} would not take model {!r} ({}); running on its default",
                self.name,
                session_id,
                target,
                exc.message,
            )
            return
        except AcpError as exc:
            self._say_model_refused(
                target,
                "acp agent {!r}: could not set model {!r} on session {} ({}); running on its default",
                self.name,
                target,
                session_id,
                exc,
            )
            return
        self._model_refused.discard(target)
        # Reached only when the agent took it, which both refusal arms above
        # return before. That is what keeps this record true in either
        # direction: a refused switch must not leave this host believing it
        # moved a session it did not, and a refused restore must not erase the
        # note that it DID -- without which every later turn with no override
        # returns early and the session is never brought back at all.
        if model:
            state.model_pushed = target
        else:
            state.model_pushed = ""
        # The response carries the config options the model now has. Its
        # thought_level entry names the option the effort push below goes
        # through, so it is noted for this session. Its menu is not relearned
        # as the agent's: it is this model's -- OpenCode 1.19.4 offers effort
        # only for a model that reasons -- and taking it as the row's would
        # rebuild the agent table on every switch whose menu differs, forgetting
        # in each rebuilt backend that this session's model was moved. The row's
        # menu is the probe's, measured on the row's own model.
        self._note_session_effort(client, session_id, response)

    async def _set_effort(
        self,
        client: Any,
        session_id: str,
        effort: str | None,
        *,
        fallback_mode: str | None = None,
        budget: float,
    ) -> None:
        """Put this session on ``effort``, or back on its own when that is cleared.

        Two channels, because agents advertise effort in two ways. A real
        ``thought_level`` option (OpenCode 1.19.4) is set through
        ``session/set_config_option`` with the agent's own option id. An agent
        whose mode menu *is* its effort menu (Pi, Grok, Kimi, DSH) is set through
        ``session/set_mode``; the row's effort then wins over the run-intensity
        tier sent just before it, which is what a per-row setting means. It does
        not win over a person's mode override on the instance: the manager
        resolves the effort away for that case (``session_effort_for``), so
        ``effort`` arrives here empty and the override is the mode that stands.

        Cleared means sending the value the session opened on again -- the
        config option has no unset, and the mode menu has no "agent default" --
        unless a falling-back tier mode is already what the session was put on.
        Refusals on a bound Raven model fail the turn rather than silently
        dropping its requested effort. Native sessions retain their behavior.
        """
        state = _session_state(client, session_id)
        launch = getattr(client, "raven_model_launch", None)
        if launch:
            from raven.agent.subagent.backends.model_reuse import ModelReuseError

            if effort and not launch.accepts_effort(effort):
                raise ModelReuseError("The selected Raven model does not support this reasoning effort.")
            if not effort and state.pushed and self.preset == "openclaw":
                from raven.acp_client.openclaw_process import confirm_model

                await confirm_model(session_id, {**self.env, **launch.env}, launch.models[0], budget, reset_effort=True)
                state.pushed = ""
                return
        option = state.option or str(getattr(self._snapshot, "effort_option", "") or "")
        if not option:
            if self._effort_rides_modes(client, session_id):
                await self._set_mode_effort(client, session_id, effort, fallback_mode=fallback_mode, budget=budget)
            elif effort and launch:
                raise ModelReuseError("The agent offers no reasoning-effort control for the selected Raven model.")
            return
        pushed = state.pushed
        if effort and state.efforts is not None and effort not in state.efforts:
            if launch:
                raise ModelReuseError("The agent does not offer this reasoning effort for the selected Raven model.")
            # The row's effort was checked against the row's model; an instance
            # moved to another one is on that model's menu, which its session
            # response named. Sent anyway, the agent would refuse it every turn.
            self._say_effort_refused(
                effort,
                "acp agent {!r}: session {} is on a model that offers no effort {!r}; running on its default",
                self.name,
                session_id,
                effort,
            )
            return
        if effort:
            target = effort
        elif not pushed:
            return
        else:
            target = state.baseline
            if not target and not state.baseline_known:
                if launch:
                    raise ModelReuseError("The agent did not report a default reasoning effort to restore.")
                logger.warning(
                    "acp agent {!r}: session {} was put on effort {!r} and reported no earlier effort; "
                    "cannot restore the agent's own",
                    self.name,
                    session_id,
                    pushed,
                )
                state.pushed = ""
                return
        try:
            await client.request(
                "session/set_config_option",
                {"sessionId": session_id, "configId": option, "value": target},
                timeout=budget,
            )
        except AcpRemoteError as exc:
            if getattr(client, "raven_model_launch", None):
                raise
            self._say_effort_refused(
                target,
                "acp agent {!r}: session {} would not take effort {!r} ({}); running on its default",
                self.name,
                session_id,
                target,
                exc.message,
            )
            return
        except AcpError as exc:
            if getattr(client, "raven_model_launch", None):
                raise
            self._say_effort_refused(
                target,
                "acp agent {!r}: could not set effort {!r} on session {} ({}); running on its default",
                self.name,
                target,
                session_id,
                exc,
            )
            return
        self._effort_refused.discard(target)
        state.pushed = target if effort else ""

    async def _set_mode_effort(
        self,
        client: Any,
        session_id: str,
        effort: str | None,
        *,
        fallback_mode: str | None,
        budget: float,
    ) -> None:
        """The row's effort for an agent whose mode menu is its effort menu.

        Sent after :meth:`_set_mode`, so a per-row effort wins over the session
        tier; a clear restores the mode already sent -- the tier, or an instance's
        override -- or the mode the session opened on when there is none.
        """
        state = _session_state(client, session_id)
        pushed = state.mode_pushed
        if effort:
            target = effort
        elif not pushed:
            return
        else:
            target = fallback_mode or state.mode_baseline
            if not target:
                if getattr(client, "raven_model_launch", None):
                    from raven.agent.subagent.backends.model_reuse import ModelReuseError

                    raise ModelReuseError("The agent did not report a default reasoning mode to restore.")
                logger.warning(
                    "acp agent {!r}: session {} was put on effort mode {!r} and reported no earlier mode; "
                    "cannot restore the agent's own",
                    self.name,
                    session_id,
                    pushed,
                )
                state.mode_pushed = ""
                return
        try:
            await client.request("session/set_mode", {"sessionId": session_id, "modeId": target}, timeout=budget)
        except AcpRemoteError as exc:
            if getattr(client, "raven_model_launch", None):
                raise
            self._say_effort_refused(
                target,
                "acp agent {!r}: session {} would not take effort mode {!r} ({}); running on its default",
                self.name,
                session_id,
                target,
                exc.message,
            )
            if effort and fallback_mode and fallback_mode != target:
                # The tier was not sent ahead of an effort on this channel, so a
                # refused effort leaves the session where the tier would have.
                await self._set_mode(client, session_id, fallback_mode, budget=budget)
            return
        except AcpError as exc:
            if getattr(client, "raven_model_launch", None):
                raise
            self._say_effort_refused(
                target,
                "acp agent {!r}: could not set effort mode {!r} on session {} ({}); running on its default",
                self.name,
                target,
                session_id,
                exc,
            )
            return
        state.mode_pushed = target if effort else ""

    def _effort_rides_modes(self, client: Any, session_id: str) -> bool:
        """Whether this session's effort goes out as a mode: no ``thought_level``
        option, and a mode menu made of effort levels."""
        if _session_state(client, session_id).option or getattr(self._snapshot, "effort_option", ""):
            return False
        mode_efforts = getattr(self._snapshot, "mode_efforts", None)
        return callable(mode_efforts) and bool(mode_efforts())

    async def _settle_session(
        self,
        client: Any,
        session_id: str,
        *,
        mode: str | None,
        session_model: str | None,
        session_effort: str | None,
        budget: float,
    ) -> None:
        """Put a session on the mode, model and effort this dispatch runs on.

        Where the effort rides the mode channel it is sent instead of the tier,
        not after it: the two are one setting there, so sending both switched
        the session twice a turn. :meth:`_set_mode_effort` falls back to the tier
        when the agent refuses the effort.
        """
        if not (session_effort and self._effort_rides_modes(client, session_id)):
            await self._set_mode(client, session_id, mode, budget=budget)
        await self._set_model(client, session_id, session_model, budget=budget)
        await self._set_effort(client, session_id, session_effort, fallback_mode=mode, budget=budget)

    def _say_effort_refused(self, value: str, message: str, *args: Any) -> None:
        first = value not in self._effort_refused
        self._effort_refused.add(value)
        logger.log("WARNING" if first else "DEBUG", message, *args)

    def _say_model_refused(self, value: str, message: str, *args: Any) -> None:
        first = value not in self._model_refused
        self._model_refused.add(value)
        logger.log("WARNING" if first else "DEBUG", message, *args)

    async def _set_mode(self, client: Any, session_id: str, mode: str | None, *, budget: float) -> None:
        """Put this session in ``mode`` before the prompt, if one was asked for.

        On every route into a session, not only on creation. The agent holds the
        mode in memory keyed by session id, so it survives an engine eviction but
        NOT a restart of the agent process -- and the pool relaunches that process
        whenever the launch key changes. A resumed session would then silently be
        back on the agent's default, which is the failure this exists to prevent:
        the caller asked for a budget and would be billed a different one with
        nothing anywhere saying so.

        Never fatal. An agent with no modes answers method-not-found and one that
        does not know this id answers invalid-params; in both cases the task can
        still run on the agent's default, and failing it would be a worse outcome
        than running it slightly cheaper or dearer than asked.
        """
        if not mode:
            return
        try:
            await client.request("session/set_mode", {"sessionId": session_id, "modeId": mode}, timeout=budget)
        except AcpRemoteError as exc:
            logger.warning(
                "acp agent {!r}: session {} would not take mode {!r} ({}); running on its default",
                self.name,
                session_id,
                mode,
                exc.message,
            )
        except AcpError as exc:
            logger.warning(
                "acp agent {!r}: setting mode {!r} failed ({}); running on its default",
                self.name,
                mode,
                exc,
            )

    @staticmethod
    def _frames(journal: Any, connection: Any, session_id: str, start: int | None) -> dict[str, Any]:
        """Where this call's frames sit in the connection's journal.

        Empty when no journal is being kept, so a disabled journal leaves the
        record saying nothing about frames rather than pointing at a file that
        does not exist.
        """
        if journal is None or start is None:
            return {}
        initialize = getattr(connection, "initialize", None)
        info = agent_info(initialize)
        return {
            "path": str(journal.path),
            "session_id": session_id,
            "start": start,
            "end": journal.offset,
            "handshake_end": getattr(connection, "handshake_bytes", 0),
            # An adopted connection's journal starts at this run, so the
            # initialize exchange is not in the file; the answer the live turn
            # read is the only record of which dialect to replay with. Only the
            # agent info is kept -- it is all ``dialect_for`` reads, and the
            # handshake's capabilities belong to the connection, not this run.
            "initialize": {"agentInfo": info} if info else None,
        }

    def _record(
        self,
        span: Any,
        collector: _TurnCollector,
        *,
        stop_reason: Any,
        started: float,
        frames: dict[str, Any],
        counted: Any = None,
    ) -> None:
        counts = collector.counts()
        record_events(span, transport="acp", kinds=counts)
        thought_chars = sum(len(t) for t in collector.thoughts)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        record_outcome(
            span,
            answer_chars=len(collector.reply),
            elapsed_ms=elapsed_ms,
            stop_reason=stop_reason,
            update_counts=counts,
            tool_calls=collector.tool_calls,
            thought_chars=thought_chars,
            usage=collector.usage or None,
        )
        # The same facts to the run's own record, so a reader sees what the agent
        # did without opening a trace viewer. Once, not per notification: an ACP
        # agent's `usage_update` is cumulative for the turn. The calls were
        # already published as they landed; this is the settled list, with the
        # labels every later frame corrected, written over it rather than added.
        activity.set_tool_calls(activity.current(), collector.tool_calls, collector.failed_calls)
        activity.note_usage(collector.turn_counts(counted))
        activity.note_steps(counts)
        activity.note_thoughts(thought_chars)
        activity.note_transcript(collector.messages())
        # After the transcript, and only here: the live republish inside the
        # collector carries the streaming tail as a message, and this is the
        # settled split -- narration on the steps, the reply on its own.
        activity.note_closing(collector.closing_text)
        activity.note_frames(frames)
        record_frames(span, frames)

    @staticmethod
    async def _write_steps(span: Any, collector: _TurnCollector, started: float) -> None:
        """What the agent said and ran, as the run's own steps, however the turn ended.

        The caller only ever sees the answer, and the wire journal is not a
        timeline. The count on the run is what keeps a later backfill from
        writing them again.
        """
        elapsed_ms = int((time.monotonic() - started) * 1000)
        steps = collector.steps if collector.steps is not None else LiveSteps(span, prompt=collector.prompt)
        await steps.finish(collector.events, elapsed_ms=elapsed_ms)


__all__ = ["AcpAgentBackend", "AcpEmptyTurnError"]
