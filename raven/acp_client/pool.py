"""One live ACP connection per agent and parent binding, shared by every caller in this process.

Why a singleton rather than a field on the backend: ``SubagentManager`` and
``SubAgentDagTool`` each build their own backend object from the same config
(``loop/main.py`` hands the list to both setters), so a pool owned by a backend
instance would start two server processes for one agent -- one for ``spawn``, one
for ``run_subagent_dag`` -- neither aware of the other. Backends are also rebuilt
on every hot config apply, which would leak a process each time.

So the pool is module state keyed by agent name, and a backend is only its
client. That also matches the transport: ACP sessions live *inside* a
connection, so sharing the connection is what makes two sessions of the same
agent possible at all.

Under one name, one connection per parent binding. The binding (the model,
provider and protocol the invoking session runs on) reaches the worker as
launch environment, so two bindings are two processes -- but they are not two
configs, and a second binding must not close the first binding's connection
the way an operator's config edit does: a turn was running on it.

Under one binding, one connection per event loop. A connection's pipes and
its reader task belong to the loop it was made on, so a connection handed to
another loop answers nothing: the frames arrive on a reader that loop is not
running, and the request that is waiting on them is waiting on a future
another thread will settle. More than one loop does use this pool -- the RPC
server runs a CLI command such as `raven agent -m` on a worker thread under
its own ``asyncio.run``, beside the host's loop -- so a loop that holds
nothing launches its own, and every connection the pool holds is the one its
own loop can use.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import itertools
import json
import os
import posixpath
import threading
import time
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from loguru import logger

from raven.acp_client import npx_fetch, protocol
from raven.acp_client.ask_user import notification_dispatcher
from raven.acp_client.capabilities import handshake_of, reopens_sessions
from raven.acp_client.client import AcpClient, end_drain
from raven.acp_client.journal import open_journal
from raven.acp_client.permissions import request_dispatcher
from raven.acp_client.protocol import AcpError

# Budget for the one `initialize` a new connection owes, when the caller does
# not say. Generous because an adapter fetched by `npx` may be downloading
# itself on the first connect -- on a registered machine, whose Raven node starts
# it, or under a command the fetch ahead of a launch here leaves alone
# (`npx_fetch`) -- but an entry's own `readyTimeoutMs` is documented as exactly
# this budget, so a caller that has one passes it.
_HANDSHAKE_TIMEOUT_S = 120.0

# How long a best-effort `session/delete` may take before its caller moves on.
# The caller (instance forget) has already dropped its own record, so the
# agent-side cleanup must not hold it up past a moment.
_DELETE_TIMEOUT_S = 10.0

# Backstop only: `AcpClient.close` bounds its own waits -- the agent's grace (five
# seconds at most), the drain and the reap -- so reaching this is pathology rather
# than a slow child. The budget stays well clear of the internal one instead of
# racing it: a close cancelled from out here ends the tree and lets go of its
# transport, but no longer reaps the child.
_CLOSE_TIMEOUT_S = 10.0

# How often the idle check runs, as a share of the idle budget and within
# bounds: often enough that a closed agent's memory comes back close to the
# budget the operator set, rarely enough that the check itself is free.
_IDLE_CHECK_SHARE = 4
_IDLE_CHECK_MIN_S = 1.0
_IDLE_CHECK_MAX_S = 60.0

# How long a connection may sit silent before a reuse pays for a probe. Under
# this, the connection spoke recently and is handed out on that evidence alone;
# past it, one round trip settles the question a 120s session open would
# otherwise ask the slow way. Generous against real gaps between rounds (a
# watching agent goes quiet for minutes between wakes) and tiny against the
# failure it guards (a wedged process sat silent for a whole night, measured
# 2026-09-02 on the fork, and cost three full session-open budgets before
# anyone gave up on it).
_STALE_AFTER_S = 300.0

# The probe's budget. The probe is answered by the agent's dispatcher before
# any business logic, so a healthy agent answers in milliseconds; five seconds
# convicts nothing that works, and is 24x cheaper than the session-open budget
# the caller would otherwise spend finding out.
_PROBE_TIMEOUT_S = 5.0

# How long an agent about to be closed for idleness has to say it holds resident
# work. Answered from the agent's dispatcher like the probe, so the same budget.
_RESIDENT_ASK_TIMEOUT_S = _PROBE_TIMEOUT_S

SessionSink = Callable[[str, dict[str, Any]], Awaitable[None]]
"""Receives ``(method, params)`` for one session's notifications."""


class AcpPoolFullError(RuntimeError):
    """An agent is at its per-agent slot cap and no slot can be closed for a newcomer.

    The pool never ends an in-flight turn and never drops resident work to make
    room, so a launch that would exceed the cap fails instead. See
    ``SubagentRuntimeConfig.max_slots_per_agent``.
    """


# The parameters of `acquire` that decide what process gets launched. Named here
# rather than inlined so `test_the_launch_key_covers_every_launch_parameter` can
# hold the two in step: a parameter added to `acquire` and not to the key would
# be silently discarded for the life of the process, which is the exact bug this
# key exists to prevent.
LAUNCH_PARAMS = ("command", "cwd", "env", "binding", "machine", "launch_command", "launch_env")


def _names_parent(path: str) -> bool:
    """Whether ``path`` spells a ``..`` segment, read with either platform's separator.

    A backslash is a legal filename character on POSIX, so treating one as a
    separator here only ever over-opens a slot. That is the safe direction.
    """
    return ".." in path.replace("\\", "/").split("/")


def _cwd_key(cwd: str | None, *, machine: str | None = None) -> str:
    """Canonical slot key for ``cwd``.

    Empty and whitespace-only values collapse to ``""``. Local paths resolve to
    an absolute, separator- and case-normalized path (``os.path.normcase`` is an
    identity on POSIX, so case variants stay apart on a case-insensitive macOS
    volume) so ``"."``, ``str(Path.cwd())``, ``C:/repo`` and ``c:\\repo\\``
    share a slot. On Windows, ``normcase`` lowercases: that is correct on the
    usual case-insensitive volumes, but on a case-sensitive Windows volume two
    distinct directories whose names differ only by case share a slot. That
    narrow direction is a known limit. Remote POSIX paths collapse repeated
    inner separators, ``.`` and trailing slashes while preserving case. A
    leading ``//`` is kept on both sides, as ``posixpath.normpath`` and
    ``os.path.abspath`` keep it, so ``//tmp/x`` and ``/tmp/x`` take two slots
    even where they name one directory. A remote path is read as POSIX text,
    so a Windows node's ``C:\\repo`` and ``C:/repo`` also take two slots. Both
    over-open, which is the safe direction.

    A path that spells ``..`` is kept as written, not collapsed lexically: with
    ``/tmp/link`` a symlink to another directory, ``/tmp/link/../x`` and
    ``/tmp/x`` can name different physical directories, and folding them
    together would put two workspaces in one slot -- the dangerous direction
    (two processes' turns would evict each other). A relative path is anchored
    to the process cwd and left otherwise unnormalized, so the same directory
    reached through two spellings takes two slots, which is only over-opening.

    ``cwd`` must be text or a path whose ``os.fspath`` is text: a ``bytes``
    path raises ``TypeError`` instead of becoming a key that matches no
    ``str`` spelling of the same directory.

    ``machine`` selects the remote rule only and is not part of the returned
    key: a machine change is a launch-config change that retires the process,
    not a separate slot.

    The normalization is lexical, deliberately not ``os.path.realpath``: a
    remote machine has no local path to resolve, and resolving only local
    paths would make one logical workspace key differently on the two sides.
    A symlink and its target still take two slots, which is the safe
    direction.
    """
    if cwd is None:
        return ""
    raw = os.fspath(cwd)
    if not isinstance(raw, str):
        raise TypeError(f"cwd must be a str path, not {type(raw).__name__}")
    if not raw.strip():
        return ""
    if machine:
        if _names_parent(raw):
            return raw.rstrip("/") or "/"
        return posixpath.normpath(raw)
    if _names_parent(raw):
        anchored = raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw)
        return os.path.normcase(anchored)
    return os.path.normcase(os.path.abspath(raw))


def launch_key(
    *,
    command: str,
    cwd: str | None,
    env: dict[str, str] | None,
    binding: dict[str, str] | None = None,
    machine: str | None = None,
    launch_command: str | None = None,
    launch_env: dict[str, str] | None = None,
) -> str:
    """A digest of what a connection was launched from.

    Deliberately over the *effective* arguments rather than over the agent's
    config: unpinned `cwd` falls back to the calling task's workspace, so two
    workspaces with identical agent config still need two processes (isolated
    by pool slot rather than replacing one another; pinned config `cwd` is
    folded into `config_key` so editing it retires the old process).
    `ready_timeout_ms` is absent for the opposite reason -- it is how long the
    caller waits for the handshake, not something the process is launched with,
    so changing it must not throw away a working connection.

    `binding` is launch environment too, so it is in the key; the pool keeps it
    apart from `env` because the two are answered differently (see `acquire`).
    `machine` is where the process runs: a row moved to another machine, or
    back to this computer, is another process. Folded in only when set, so no
    key of a local agent changes.
    """
    norm_cwd = _cwd_key(cwd, machine=machine) or None
    params: dict[str, Any] = {
        "command": launch_command or command,
        "cwd": norm_cwd,
        "env": {**(env or {}), **(launch_env or {})},
        "binding": binding or {},
    }
    if machine:
        params["machine"] = machine
    raw = json.dumps(params, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _binding_key(binding: dict[str, str] | None) -> str:
    return json.dumps(binding or {}, sort_keys=True, default=str)


_LOOP_TOKENS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, str] = weakref.WeakKeyDictionary()
_LOOP_REFS: dict[str, weakref.ref[asyncio.AbstractEventLoop]] = {}
_LOOP_TOKEN_SEQ = itertools.count(1)
_LOOP_TOKEN_LOCK = threading.Lock()


def _loop_token(loop: asyncio.AbstractEventLoop) -> str:
    """A name for ``loop``, the same one for as long as the loop lives.

    A slot names the loop that owns it, so that the records keyed by a slot --
    what an agent was pushed to, per session -- belong to one process and not
    to two that happen to share a binding. The name outlives the call that
    made it, and a loop that is gone takes its name with it: a new loop is a
    new process and a new set of records.
    """
    with _LOOP_TOKEN_LOCK:
        token = _LOOP_TOKENS.get(loop)
        if token is None:
            token = f"loop-{next(_LOOP_TOKEN_SEQ)}"
            _LOOP_TOKENS[loop] = token
            _LOOP_REFS[token] = weakref.ref(loop)
        return token


def _gone_loop_tokens() -> list[str]:
    """The tokens of loops that have closed or been collected.

    The records kept under a slot are only useful to the loop that owns it, so
    the token is held strongly here (a record names the string, not a loop)
    while the loop is held weakly. A closed loop's token is reported until the
    loop object itself is collected: another pool instance may still hold
    slots to forget under it.
    """
    with _LOOP_TOKEN_LOCK:
        gone: list[str] = []
        collected: list[str] = []
        for token, ref in _LOOP_REFS.items():
            loop = ref()
            if loop is None:
                collected.append(token)
                gone.append(token)
            elif loop.is_closed():
                gone.append(token)
        for token in collected:
            _LOOP_REFS.pop(token, None)
        return gone


def _usable_by(connection: _Connection, loop: asyncio.AbstractEventLoop) -> bool:
    """Whether this connection's streams belong to ``loop``.

    A connection made outside any loop belongs to every one, the way ``_on``
    already reads it. A connection made on another loop does not: its reader
    task and its pipes are that loop's, and a request answered on them from
    here would wait on a future nobody settles.
    """
    return connection.loop is None or connection.loop is loop


SessionStateForget = Callable[[tuple[str, ...]], None]
"""Drops what an agent recorded for a pool slot whose loop has gone."""

_session_state_forget: SessionStateForget | None = None

SessionForget = Callable[[Any, str], None]
"""Drops what an agent recorded for one session in a pool slot.

The record and the cost baseline both hang off the slot, and both are read by
the session's next turn, so a session nobody can reach again -- its instance
was forgotten -- has to give both back or the pool keeps growing one slot at a
time. Registered from :mod:`raven.acp_client.acp_agent` for the same reason as
the slot-wide forget below: the pool may not import it back.
"""

_session_forget: SessionForget | None = None
SessionOwnerNote = Callable[[tuple[str, ...], str, str], None]
"""Stamps a session id with the raven session that opened it on a pool slot."""

_session_owner_note: SessionOwnerNote | None = None

SessionForgetSlot = Callable[[tuple[str, ...], str, str], None]
"""Drops one session's records for a pool slot whose connection is gone.

Reached with the slot identity the ownership index kept, and with the raven
session that opened the id: the module that owns the records drops them only
while its stamp still names that session, because a relaunched process can
number an id again for another one.
"""

_session_forget_slot: SessionForgetSlot | None = None
SessionStateEmpty = Callable[[tuple[str, ...]], bool]
"""Whether an agent has no session records left for a pool slot."""

_session_state_empty: SessionStateEmpty | None = None


def set_session_state_forget(forget: SessionStateForget) -> None:
    """Take the module that can drop a slot's session records.

    The records live in :mod:`raven.acp_client.acp_agent`, which already
    imports this module. Importing it back would close one more pair in the
    tree's import-cycle budget, and that budget counts a function-local import
    the same as a top-level one, so the dependency points this way instead:
    the module that owns the records registers the one function needed here.
    """
    global _session_state_forget
    _session_state_forget = forget


def set_session_state_empty(is_empty: SessionStateEmpty) -> None:
    """Take the module's answer to whether a slot still has session records."""
    global _session_state_empty
    _session_state_empty = is_empty


def set_session_forget(forget: SessionForget) -> None:
    """Take the module's way to drop one session's records and cost baseline."""
    global _session_forget
    _session_forget = forget


def set_session_owner_note(note: SessionOwnerNote) -> None:
    """Take the module's way to stamp a session id with its raven session."""
    global _session_owner_note
    _session_owner_note = note


def set_session_forget_slot(forget: SessionForgetSlot) -> None:
    """Take the module's way to drop one session's records for a named slot."""
    global _session_forget_slot
    _session_forget_slot = forget


def _forget_one_session(connection: _Connection, session_id: str) -> None:
    """Release what the host recorded for one session of ``connection``'s slot.

    Called when the instance holding the session is forgotten: the row is gone,
    so nothing can resume it, and its record and cost baseline would otherwise
    outlive every use of them. ``connection.client`` rather than the slot
    identity because an unpooled client has no slot, and the module that owns
    the records knows how to find them either way.
    """
    forget = _session_forget
    if forget is None:
        return
    try:
        forget(connection.client, session_id)
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a forget
        logger.debug("acp agent {!r}: cannot forget session records: {}", connection.client.name, exc)


def _stamp_session_owner(identity: tuple[str, ...], session_id: str, session_key: str) -> None:
    """Stamp a reserved session id with its raven session on its pool slot."""
    note = _session_owner_note
    if note is None:
        return
    try:
        note(identity, session_id, session_key)
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a reserve
        logger.debug("acp agent {!r}: cannot record session owner: {}", identity[0], exc)


def _forget_one_session_of_slot(identity: tuple[str, ...], session_id: str, session_key: str) -> None:
    """Release one session's records on a slot whose connection is already gone."""
    forget = _session_forget_slot
    if forget is None:
        return
    try:
        forget(identity, session_id, session_key)
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a forget
        logger.debug("acp agent {!r}: cannot forget session records: {}", identity[0], exc)


def _session_state_is_empty(identity: tuple[str, ...]) -> bool:
    is_empty = _session_state_empty
    if is_empty is None:
        return True
    try:
        return is_empty(identity)
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a close
        logger.debug("acp agent {!r}: cannot read session records: {}", identity[0], exc)
        return False


def _forget_identity(identity: tuple[str, ...]) -> None:
    """Drop what this host recorded for one pool slot."""
    forget = _session_state_forget
    if forget is None:
        return
    try:
        forget(identity)
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a reap
        logger.debug("acp agent {!r}: no session records to forget: {}", identity[0], exc)


def _forget_session_state(connection: _Connection) -> None:
    """Drop the records kept for a slot whose loop is gone.

    Session records outlive an idle close on purpose: the same loop relaunches
    into the same slot and reloads the sessions it held. A loop that has
    closed never relaunches on its slot's name, so what it recorded can only
    grow -- and no process on that slot can resume it either.
    """
    identity = getattr(connection.client, "session_identity", None)
    if identity is not None:
        _forget_identity(identity)


class _SessionRouter:
    """Fans one connection's notifications out to the session that owns them.

    A connection is shared, so ``session/update`` for two concurrent tasks
    arrives interleaved on one stream. Routing on ``params.sessionId`` is what
    keeps one task's tool calls out of another's transcript.
    """

    def __init__(self, agent: str, on_owner: Callable[[str, str], None] | None = None) -> None:
        self._agent = agent
        self._on_owner = on_owner
        self._sinks: dict[str, SessionSink] = {}
        self._resident: SessionSink | None = None
        self._reserved: set[str] = set()
        self._pending: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        # Every session ever reserved or attached here, kept for the life of the
        # connection: one connection per name, binding and cwd, so this is how a
        # `session/delete` finds the process that holds the session.
        self.seen: set[str] = set()
        # Which raven session opened each id here. Session ids are numbered per
        # agent process, so two pooled connections of one name can both hold
        # ``s1``; this is what tells their deletes apart (see `_holder_of`).
        self.owners: dict[str, str] = {}

    def reserve(self, session_id: str, session_key: str = "") -> None:
        """Reserve a session before its turn sink is attached.

        ACP agents may emit an update immediately after ``session/new``,
        ``session/load`` or ``session/resume`` returns. Keeping that short handoff window explicit
        prevents the first progress frame from being dropped as unrouted.
        """
        self._reserved.add(session_id)
        self.seen.add(session_id)
        if session_key:
            self.owners[session_id] = session_key
            if self._on_owner is not None:
                self._on_owner(session_id, session_key)

    def set_resident(self, sink: SessionSink | None) -> None:
        """The sink for updates that belong to no run of raven's own.

        Every sink above is attached for one run and detached when it ends, which
        reads the stream as request/response: a session is only spoken about while
        raven is waiting to be answered. An agent that acts between prompts breaks
        that -- an on-call loop wakes on its own schedule, works, and says what it
        did with nobody having asked. Those updates arrived, found no sink, and
        were dropped as a late usage report.
        """
        self._resident = sink

    def attach(self, session_id: str, sink: SessionSink) -> None:
        self._sinks[session_id] = sink
        self.seen.add(session_id)

    async def take_over(self, session_id: str, sink: SessionSink) -> None:
        """Attach ``sink``, after letting the resident one finish what it holds.

        A run taking a session over ends whatever the agent was saying on its own
        account. Left buffered, that would be spliced onto the *next* unprompted
        turn -- two rounds in one row, with a prompted turn sitting between them
        in the log and neither reading as what happened.
        """
        resident = self._resident
        flush = getattr(resident, "flush", None) if resident is not None else None
        if callable(flush):
            try:
                await flush(session_id)
            except Exception as exc:  # noqa: BLE001 - a record must not block the turn
                logger.warning("acp agent {!r}: could not flush before takeover: {}", self._agent, exc)
        self.attach(session_id, sink)
        self._reserved.discard(session_id)
        pending = self._pending.pop(session_id, [])
        for method, params in pending:
            await sink(method, params)

    def detach(self, session_id: str, sink: SessionSink) -> None:
        """Remove ``sink`` only if it is still the one attached.

        Identity-checked for the same reason the spawn test registry checks it:
        an unconditional ``pop`` would let a finishing task tear down a *later*
        task's routing, and the symptom would be that task silently receiving no
        updates and being reported as an empty turn.
        """
        if self._sinks.get(session_id) is sink:
            del self._sinks[session_id]
        self._reserved.discard(session_id)
        self._pending.pop(session_id, None)

    async def dispatch(self, method: str, params: dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        sink = self._sinks.get(session_id) if isinstance(session_id, str) else None
        if sink is None and isinstance(session_id, str) and self._resident is not None:
            # A run of raven's own always wins: while one is attached these
            # updates are its turn's, and handing them to both would transcribe
            # the same work twice.
            sink = self._resident
        if sink is None:
            if isinstance(session_id, str) and session_id in self._reserved:
                pending = self._pending.setdefault(session_id, [])
                if len(pending) < 128:
                    pending.append((method, params))
                return
            # Not an error: an agent may notify about a session raven has already
            # finished with (a late usage_update), and a connection-level
            # notification carries no sessionId at all.
            logger.debug("acp agent {!r}: unrouted {} for session {!r}", self._agent, method, session_id)
            return
        await sink(method, params)


class _SessionElicitors:
    """Which run answers an `elicitation/create` for a given session.

    A separate registry rather than a second job for `_SessionRouter`, because a
    router sink returns nothing and an elicitation needs an answer. Same
    attach/detach discipline, including the identity check, for the same reason.
    """

    def __init__(self, agent: str) -> None:
        self._agent = agent
        self._elicitors: dict[str, Any] = {}

    def attach(self, session_id: str, elicitor: Any) -> None:
        self._elicitors[session_id] = elicitor

    def detach(self, session_id: str, elicitor: Any) -> None:
        # Identity-checked for the reason `_SessionRouter.detach` documents: an
        # unconditional pop lets a finishing run tear down a later run's
        # answering path, and the symptom is that run's questions declining.
        if self._elicitors.get(session_id) is elicitor:
            del self._elicitors[session_id]

    def current(self, session_id: str) -> Any:
        return self._elicitors.get(session_id)

    async def answer(self, params: dict[str, Any]) -> dict[str, Any] | None:
        """The answer for one request, or `None` when no run owns it."""
        session_id = params.get("sessionId")
        elicitor = self._elicitors.get(session_id) if isinstance(session_id, str) else None
        if elicitor is None:
            # Not an error: a request-scoped elicitation carries no sessionId at
            # all, and a session's run may already have finished by the time this
            # arrives. `request_dispatcher` declines either way.
            logger.debug("acp agent {!r}: no elicitor for session {!r}, declining", self._agent, session_id)
            return None
        return await elicitor.elicit(params)


class _SessionResponders:
    """Which run answers an `ask_user_request` for a given session.

    A third registry rather than a second job for `_SessionElicitors`, because
    an elicitation is a request answered by its return value while this is a
    notification answered by a request of raven's own -- so this one hands the
    frame on and returns, and nothing awaits it. Same attach/detach discipline,
    including the identity check, for the same reason.
    """

    def __init__(self, agent: str) -> None:
        self._agent = agent
        self._responders: dict[str, Any] = {}

    def attach(self, session_id: str, responder: Any) -> None:
        self._responders[session_id] = responder

    def detach(self, session_id: str, responder: Any) -> None:
        if self._responders.get(session_id) is responder:
            del self._responders[session_id]

    def current(self, session_id: str) -> Any:
        return self._responders.get(session_id)

    def dispatch(self, params: dict[str, Any]) -> bool:
        """Hand one question to the run that owns its session.

        `False` means nobody did, and the caller cannot answer for them: the
        agent falls back to its own timeout. Not an error -- a question can
        arrive for a session whose run has just finished.
        """
        session_id = params.get("sessionId")
        responder = self._responders.get(session_id) if isinstance(session_id, str) else None
        if responder is None:
            logger.debug("acp agent {!r}: no responder for session {!r}", self._agent, session_id)
            return False
        responder.dispatch(params)
        return True


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _on(connections: Any, loop: asyncio.AbstractEventLoop) -> bool:
    """Whether any of ``connections`` belongs to ``loop`` (one made outside any loop belongs to every one)."""
    return any(connection.loop is None or connection.loop is loop for connection in connections)


_LEASE_SEQ = itertools.count(1)
"""Strictly increasing order of handouts, for the slot cap's LRU eviction.

``leased_at`` cannot order two handouts that landed in the same clock tick --
on Windows ``time.monotonic`` steps in 15.6 ms -- and a stable sort then falls
back to creation order, making the slot that was just handed out the first
victim. The counter is what the eviction order reads; ``leased_at`` stays for
the idle-time math.
"""


class _Connection:
    """A client, the router whose lifetime is tied to it, and one lock per session."""

    def __init__(
        self,
        client: AcpClient,
        router: _SessionRouter,
        elicitors: _SessionElicitors,
        responders: _SessionResponders | None = None,
        launch: str = "",
        initialize: Any = None,
        handshake_bytes: int = 0,
        config: str = "",
    ) -> None:
        self.client = client
        self.router = router
        self.elicitors = elicitors
        self.responders = responders if responders is not None else _SessionResponders(client.name)
        self.handshake_bytes = handshake_bytes
        """Where the ``initialize`` exchange ends in the journal.

        A call records the range it occupied, which starts after this; naming
        the boundary is what lets a reader of one call still see the handshake
        that established the connection it ran on."""
        # What this process was launched from, so a later dispatch can tell
        # whether the connection it is about to reuse still matches its config.
        self.launch_key = launch
        # The same, without the binding: what the operator configured. A
        # connection whose config half moved is stale whatever its binding.
        self.config_key = config
        self.initialize = initialize
        """What the agent answered to ``initialize`` on this connection.

        Kept because it is the authoritative capability report for the process
        actually serving requests, where a stored snapshot only describes the one
        that was verified."""
        self._session_locks: weakref.WeakValueDictionary[str | tuple[str, ...], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self.loop = _running_loop()
        """The loop this connection was made on. Its client's pipes are that loop's,
        so only that loop's idle check may close it."""
        self.leased_at = time.monotonic()
        """When the pool last handed this connection out. A caller sends its
        request right after taking it, so the idle check leaves a connection
        alone for a full budget after a lease even if the agent has said nothing."""
        self.lease_seq = next(_LEASE_SEQ)
        """The lease's place in the handout order (see ``_LEASE_SEQ``)."""

    @property
    def alive(self) -> bool:
        return self.client.alive

    def idle_for(self, now: float) -> float:
        """How long nothing has happened here: no frame from the agent and no lease, as of ``now``."""
        return min(self.client.idle_seconds, now - self.leased_at)

    def holds_a_session(self, *, excluding: str | None = None, opening: tuple[str, ...] | None = None) -> bool:
        """Whether a run holds one of this connection's sessions right now."""
        return any(lock.locked() for sid, lock in self._session_locks.items() if sid != excluding and sid != opening)

    def session_lock(self, session_id: str | tuple[str, ...]) -> asyncio.Lock:
        """Serialises turns on one session id.

        Necessary, not defensive. ACP's ``session/update`` notifications carry a
        session id and nothing that identifies which request they belong to, so
        two prompts in flight on one session produce a single interleaved stream
        that cannot be split back apart. Two tasks *can* land on one session: a
        stateful agent resolves the same ``instance`` handle to the same id, and
        ``spawn`` -- unlike the DAG, which already serialises same-instance nodes
        -- puts no ordering on that.

        Sequential turns are also what a conversation means, so waiting is the
        correct behaviour rather than a limitation. Tuple keys hold a logical
        handle across session creation and its deferred first commit.
        """
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock


class AcpConnectionPool:
    """Process-wide registry of live ACP connections, one per agent name, binding, cwd and loop."""

    def __init__(self) -> None:
        self.model_gateways: dict[tuple, Any] = {}
        self._connections: dict[str, dict[tuple[str, str, str], _Connection]] = {}
        self._loop_slots: dict[str, set[tuple[str, str, str]]] = {}
        """The slots registered under each loop token, so their records can be
        forgotten when that loop is gone.

        A slot's session records outlive an idle close on purpose -- the same
        loop relaunches into the same slot and reloads them -- so they may only
        go when the loop itself has. By then the connection may already have
        been retired, by ``drop``, an idle close, or a replacement whose launch
        failed, and nothing is left in ``_connections`` to carry the identity
        into the reap."""
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
            weakref.WeakKeyDictionary()
        )
        self._session_owners: dict[tuple[str, str, str], set[tuple[str, ...]]] = {}
        """Every slot a raven session's id was opened on, kept after its connection goes.

        A forget can arrive after ``close_idle`` retired the connection, after
        ``drop`` removed the name, or after ``acquire`` replaced the dead
        connection with a new process in the same slot. None of those leave a
        connection that names the slot, and the record and cost baseline still
        belong to it. The agent name scopes the key so one agent's id never
        resolves to another agent's slot: two agents that share a parent and
        number their sessions the same way would otherwise collide. The pair
        within one name is what a reserved id resolves to; the set rather than
        one slot is what catches the same id and raven session naming two
        workspaces, where clearing either would guess (see ``_owner_slot_of``)."""
        self._idle_tasks: dict[asyncio.AbstractEventLoop, asyncio.Task] = {}
        self._launching: dict[str, set[int]] = {}
        """Ids of the launches in flight per agent name, counted with the live connections.

        A launch takes one from just before it looks for room until it
        registers its connection, so the slot cap holds across loops: the
        per-agent lock only serialises launches on one loop, and two loops that
        read the same live count would both start a process. The id orders the
        reservations, so an earlier launch is counted once -- either still
        reserved or already live -- and a later one is what refuses.
        """
        self._launch_seq = itertools.count(1)
        self._registry_lock = threading.Lock()
        """Guards the tables above, because more than one thread writes them.

        ``_lock_for`` is per loop: it keeps two launches on one loop from
        stacking, and it cannot serialise a change made by another loop's
        thread (a CLI command runs under its own ``asyncio.run``). So the
        registry itself needs a lock the threads share. It is taken only around
        dict reads and writes -- never across an ``await`` -- so a launch
        waiting seconds for a handshake holds nothing here, and another loop's
        idle check is free to run meanwhile.
        """

    def connections(self, name: str) -> list[_Connection]:
        """Every connection held under ``name``, live or not."""
        with self._registry_lock:
            return list(self._connections.get(name, {}).values())

    def _note_session_owner(self, identity: tuple[str, ...], session_id: str, session_key: str) -> None:
        """Remember the slot ``session_id`` was opened on for ``session_key``."""
        _stamp_session_owner(identity, session_id, session_key)
        with self._registry_lock:
            self._session_owners.setdefault((identity[0], session_key, session_id), set()).add(identity)

    def _forget_session_owner(self, name: str, session_id: str, session_key: str) -> None:
        """Drop the slot remembered for a session whose instance was forgotten."""
        if not session_key:
            return
        with self._registry_lock:
            self._session_owners.pop((name, session_key, session_id), None)

    def _owner_slots_of(self, name: str, session_id: str, session_key: str) -> set[tuple[str, ...]]:
        """Every slot the ownership index names for this id and raven session, possibly none.

        Unlike ``_owner_slot_of`` this keeps the empty answer apart from the
        ambiguous one: a caller that is about to act on one slot -- send a
        delete, clear a record -- has to refuse when more than one slot names
        the id, and fall back to the connections when none does.
        """
        if not session_key:
            return set()
        with self._registry_lock:
            return set(self._session_owners.get((name, session_key, session_id), ()))

    def _owner_slot_of(self, name: str, session_id: str, session_key: str) -> tuple[str, ...] | None:
        """The slot a forgotten session's id was opened on, when exactly one matches."""
        if not session_key:
            return None
        with self._registry_lock:
            owners = self._session_owners.get((name, session_key, session_id))
            count = len(owners) if owners is not None else 0
            identity = next(iter(owners)) if count == 1 and owners is not None else None
        if count > 1:
            logger.warning(
                "acp agent {!r}: session {!r} was opened on {} slots for {!r}; not guessing which slot's records "
                "to clear",
                name,
                session_id,
                count,
                session_key,
            )
        return identity

    def _prune_retired_slot(self, connection: _Connection) -> None:
        """Forget a loop slot with no live connection and no session records left."""
        identity = getattr(connection.client, "session_identity", None)
        if not identity or len(identity) != 4:
            return
        if hasattr(getattr(connection.client, "endpoint", None), "gateway_sessions"):
            # The gateway's private home dies with its process, even on a reusable pool slot.
            with self._registry_lock:
                name, *slot = identity
                if self._connections.get(name, {}).get(tuple(slot)) is None:
                    _forget_identity(identity)
        self._prune_retired_identity(identity)

    def _prune_retired_identity(self, identity: tuple[str, ...]) -> None:
        """Drop a slot name once no live connection and no session records hold it."""
        name, bkey, ckey, token = identity
        with self._registry_lock:
            held = self._connections.get(name)
            registered = held.get((bkey, ckey, token)) if held is not None else None
            if registered is not None and registered.alive:
                return
            if not _session_state_is_empty(identity):
                return
            slots = self._loop_slots.get(token)
            if slots is not None:
                slots.discard((name, bkey, ckey))
                if not slots:
                    self._loop_slots.pop(token, None)
            for key, owners in list(self._session_owners.items()):
                owners.discard(identity)
                if not owners:
                    self._session_owners.pop(key, None)

    def _lock_for(self, name: str) -> asyncio.Lock:
        """The running loop's lock for ``name``.

        One table per loop, as ``dag_store`` keeps its own: ``asyncio.Lock`` binds
        to the loop of its first waiter, so a lock shared with a loop on another
        thread (a CLI command the RPC server runs) could be bound there, and every
        later wait on this loop would raise. A finished loop's table goes with it.
        """
        with self._registry_lock:
            per_loop = self._locks.setdefault(asyncio.get_running_loop(), {})
            lock = per_loop.get(name)
            if lock is None:
                lock = per_loop[name] = asyncio.Lock()
            return lock

    def live(self, name: str) -> "list[_Connection]":
        """The live connections held for ``name`` (one per parent binding, cwd and loop). Never launches one.

        For a caller that has something to hand each connection's resident state
        -- a new generation re-pointing the unprompted recorders at its own
        manager -- and must not pay a process start to find out there is nothing
        to hand it to.
        """
        return [conn for conn in self.connections(name) if conn.alive]

    async def model_gateway(self, key: tuple, create: Callable[[], Any]) -> Any:
        """Share a gateway only within the event loop that owns its listener."""
        self._reap_gone_loops()
        with self._registry_lock:
            if existing := self.model_gateways.get(key):
                return existing[0]

        # asyncio.run closes async generators before destroying a temporary RPC loop.
        async def lifetime(gateway: Any) -> AsyncGenerator[None]:
            try:
                yield
            finally:
                with self._registry_lock:
                    current = self.model_gateways.get(key)
                    owned = current is not None and current[0] is gateway
                    if owned:
                        self.model_gateways.pop(key)
                if owned:
                    await gateway.close()

        gateway = create()
        scope = lifetime(gateway)
        await anext(scope)
        with self._registry_lock:
            self.model_gateways[key] = gateway, scope
        return gateway

    def _reap_gone_loops(self) -> None:
        """End the agents of loops that have gone, and forget them.

        A connection's pipes belong to the loop that made them, and a loop
        that has closed cannot read them: the agent it was speaking to would
        go on running with nobody on the other end, holding its memory until
        this host exits. There is nothing left to wait on, so the process is
        ended directly.

        The name's own entry is left where it is, empty or not: another loop
        may be halfway through an acquire of that name, and dropping the entry
        under it would leave the connection it is about to make outside the
        pool's bookkeeping.
        """
        gone: list[tuple[str, _Connection]] = []
        with self._registry_lock:
            for name, held in list(self._connections.items()):
                for slot, connection in list(held.items()):
                    loop = connection.loop
                    if loop is None or not loop.is_closed():
                        continue
                    held.pop(slot, None)
                    gone.append((name, connection))
            abandoned = [self.model_gateways.pop(key)[0] for key in list(self.model_gateways) if key[0].is_closed()]
        for gateway in abandoned:
            gateway.abort()
        for name, connection in gone:
            logger.info("acp agent {!r}: the loop that owned it is gone, ending its process", name)
            connection.client.abort()
            _forget_session_state(connection)
        self._forget_gone_loops()

    def _forget_gone_loops(self) -> None:
        """Drop the session records of loops that have gone, connection or not.

        The reap above catches a loop whose connection is still registered. One
        whose connection was retired first -- by ``drop``, an idle close, or a
        replacement whose launch failed -- has nothing left to walk, so the
        slots each token was registered in are kept for this.
        """
        tokens = _gone_loop_tokens()
        if not tokens:
            return
        with self._registry_lock:
            identities = [
                (name, bkey, ckey, token) for token in tokens for name, bkey, ckey in self._loop_slots.pop(token, ())
            ]
        for identity in identities:
            _forget_identity(identity)
        if identities:
            gone = set(identities)
            with self._registry_lock:
                for key, owners in list(self._session_owners.items()):
                    owners.difference_update(gone)
                    if not owners:
                        self._session_owners.pop(key, None)

    async def acquire(
        self,
        *,
        name: str,
        command: str,
        cwd: str | None = None,
        cwd_pinned: bool = False,
        env: dict[str, str] | None = None,
        binding: dict[str, str] | None = None,
        launch_command: str | None = None,
        launch_env: dict[str, str] | None = None,
        on_request: Any = None,
        ready_timeout_s: float | None = None,
        machine: str | None = None,
        launcher: Callable[[], Awaitable[Any]] | None = None,
    ) -> _Connection:
        """The live connection for ``name`` under ``(binding, cwd, loop)``, starting or restarting it if needed.

        Serialised per agent so two concurrent first tasks cannot each launch a
        server. A connection whose process has exited is replaced rather than
        handed out: the caller would otherwise get a client whose every request
        fails before it is sent.

        A connection launched from arguments this call does not share is
        replaced for the same reason. Keyed on the name alone, the `command`,
        pinned `cwd` and `env` handed in here were read once and then discarded,
        so an operator who edited an agent's command -- and confirmed it with
        Test, which launches its own un-pooled client and therefore handshakes
        the new one -- kept dispatching to the process launched from the old
        config for the life of the raven process.

        ``binding`` and unpinned ``cwd`` do NOT replace sibling slots:
        ``binding`` is the invoking session's model/provider/protocol and an
        unpinned ``cwd`` falls back to the calling session's workspace, so two
        concurrent sessions on two bindings or workspaces each hold their own
        connection under the name without closing the other's in-flight turn.
        A change to the shared config half (`command`, `env`, `machine`, plus
        `cwd` when `cwd_pinned=True`) still retires every connection of the
        name this loop holds, as it always did.

        The running loop is part of the slot too. A connection's pipes and its
        reader task belong to the loop that made them, so a connection made on
        another loop cannot answer from this one: this loop gets its own
        connection for the same binding, and the pool keeps both. A connection
        of another loop is that loop's to retire -- it cannot be closed from
        here, and the next acquire on the loop that owns it retires its own.

        ``launcher`` opens the endpoint the connection runs over when the
        process is not started here: an agent on a registered machine is
        started by that machine's Raven node, and the launcher is the call
        that asks it to (``NodePool.open_channel``). The launch arguments
        still describe the process, so the key covers them as it covers a
        local one's; ``machine`` says where.
        """
        config = launch_key(command=command, cwd=cwd if cwd_pinned else None, env=env, machine=machine)
        effective_command = launch_command or command
        private_env = {**(env or {}), **(launch_env or {})}
        key = launch_key(command=effective_command, cwd=cwd, env=private_env, binding=binding, machine=machine)
        bkey = _binding_key(binding)
        ckey = _cwd_key(cwd, machine=machine)
        loop = asyncio.get_running_loop()
        token = _loop_token(loop)
        # `machine` stays out of the slot only because it is per-backend config:
        # one name runs on one machine at a time, so a machine edit is a config
        # edit that `config` retires. A per-dispatch `machine` would put two
        # machines of one name in a single slot to evict each other.
        slot = (bkey, ckey, token)
        launch_env = {**private_env, **binding} if binding else private_env
        # Before the lock: a loop that has gone leaves an agent running with
        # nobody on the other end, and this is where that is noticed.
        self._reap_gone_loops()
        if launcher is None:
            # Ahead of the lock, which `drop` waits on too: a first fetch can run for
            # minutes. Launches that overlap still share the one fetch (`npx_fetch`).
            await npx_fetch.ensure_fetched(name, effective_command, env=env, cwd=cwd)
        async with self._lock_for(name):
            with self._registry_lock:
                held = self._connections.setdefault(name, {})
                existing = held.get(slot)
            if existing is not None:
                if existing.alive and existing.launch_key == key and _usable_by(existing, loop):
                    if await self._responsive(existing):
                        existing.leased_at = time.monotonic()
                        existing.lease_seq = next(_LEASE_SEQ)
                        return existing
                    # Alive by its process and unchanged by its key, yet not answering:
                    # a wedged worker is replaced rather than hit again (see _responsive).
                    logger.info("acp agent {!r}: connection is unresponsive, relaunching", name)
                else:
                    reason = "connection is dead" if not existing.alive else "launch config changed"
                    logger.info("acp agent {!r}: {}, relaunching", name, reason)
                # The slot's own connection, replaced here: it is the one this
                # call would otherwise hand out, and it no longer answers.
                with self._registry_lock:
                    if held.get(slot) is existing:
                        held.pop(slot, None)
                self._prune_retired_slot(existing)
                await existing.client.close()
            replacing: list[_Connection] = []
            with self._registry_lock:
                for other_slot, other in list(held.items()):
                    if other_slot == slot or not _usable_by(other, loop):
                        # Another loop's connection is that loop's to retire.
                        continue
                    if other.alive and other.config_key == config:
                        continue
                    held.pop(other_slot, None)
                    replacing.append(other)
            for other in replacing:
                self._prune_retired_slot(other)
                reason = "connection is dead" if not other.alive else "launch config changed"
                logger.info("acp agent {!r}: {}, relaunching", name, reason)
                await other.client.close()

            reservation = await self._make_room(name, loop)
            released = False
            try:
                router = _SessionRouter(
                    name, on_owner=functools.partial(self._note_session_owner, (name, bkey, ckey, token))
                )
                elicitors = _SessionElicitors(name)
                responders = _SessionResponders(name)
                # Opened before launch so the handshake is the head of the file: the
                # `initialize` exchange belongs to the connection, not to whichever
                # call happened to be the one that started it.
                journal = open_journal(name)
                # Defaulted here rather than at the caller: answering a
                # permission request is a property of raven-as-an-ACP-client,
                # not of whichever backend happens to hold the turn, and every
                # caller leaving it unset is how an unanswered request came to
                # cancel turns.
                answering = (
                    on_request
                    if on_request is not None
                    else request_dispatcher(name, router.dispatch, elicitors=elicitors)
                )
                # Wrapped rather than routed straight through: an
                # `ask_user_request` is a question raven has to answer with a
                # request of its own, and a sink returns nothing. See
                # `ask_user.notification_dispatcher` -- everything still routes.
                notifying = notification_dispatcher(name, router.dispatch, responders=responders)
                if launcher is not None:
                    try:
                        endpoint = await launcher()
                    except BaseException:
                        if journal is not None:
                            journal.close()
                        raise
                    client = AcpClient.over(
                        endpoint, name=name, on_request=answering, on_notification=notifying, journal=journal
                    )
                else:
                    client = await AcpClient.launch(
                        name=name,
                        command=effective_command,
                        cwd=cwd,
                        env=launch_env,
                        package_env=env or {},
                        on_request=answering,
                        on_notification=notifying,
                        journal=journal,
                    )
                # The handshake belongs to establishing the connection, not to the
                # first caller: ACP has no usable state before `initialize`, and an
                # agent is entitled to reject anything sent ahead of it. Two of the
                # three servers measured here tolerate a `session/new` without one
                # and simply work; `codex-acp` answers `-32603 Internal error`, which
                # is the correct reading of the protocol and the one to build against.
                try:
                    initialize = await client.request(
                        "initialize",
                        protocol.initialize_params(),
                        timeout=ready_timeout_s or _HANDSHAKE_TIMEOUT_S,
                    )
                    if launcher is not None and (verify := getattr(endpoint, "verify_gateway_build", None)):
                        verify(initialize)
                except BaseException:
                    # A connection that never handshook is unusable, and leaving the
                    # process running would leak it behind a failed acquire. Catching
                    # BaseException rather than Exception because cancellation is the
                    # likeliest way out of this await -- an adapter fetched by `npx`
                    # can sit here for a minute -- and a connection abandoned here is
                    # in nobody's bookkeeping: it never reached `_connections`, so
                    # shutdown cannot find it either.
                    await client.close()
                    raise
                client.session_identity = (name, bkey, ckey, token)
                # After the handshake, so a call's own range starts where its own
                # work does and a reader can still find the handshake at [0, here).
                connection = _Connection(
                    client,
                    router,
                    elicitors,
                    responders,
                    key,
                    initialize,
                    handshake_bytes=journal.offset if journal is not None else 0,
                    config=config,
                )
                with self._registry_lock:
                    # The name's entry is read again, not reused: an idle check on
                    # another loop may have emptied it while this launch handshook,
                    # and writing into that dropped dict would leave the connection
                    # outside the pool's bookkeeping.
                    self._connections.setdefault(name, {})[slot] = connection
                    # The loop's token is what can still name this slot after the
                    # connection is gone; its session records are dropped then.
                    self._loop_slots.setdefault(token, set()).add((name, bkey, ckey))
                    # Same lock as the registration: a connection is never counted
                    # both live and reserved, which would make the next launch
                    # believe it has less room than it does.
                    self._release_launch_locked(name, reservation)
                released = True
                self._watch_idle()
                return connection
            finally:
                if not released:
                    self._release_launch(name, reservation)

    @staticmethod
    def _slot_cap() -> int | None:
        """``subagents.runtime.maxSlotsPerAgent`` as the host's config has it now; ``None`` when unbounded."""
        from raven.config.live import default_live, subagent_runtime

        cap = subagent_runtime(default_live()).max_slots_per_agent
        return cap if cap is not None and cap > 0 else None

    def _reserve_launch(self, name: str) -> int:
        """Take a reservation for one launch under ``name``; its id orders it against the others."""
        reservation = next(self._launch_seq)
        with self._registry_lock:
            self._launching.setdefault(name, set()).add(reservation)
        return reservation

    def _release_launch(self, name: str, reservation: int) -> None:
        with self._registry_lock:
            self._release_launch_locked(name, reservation)

    def _release_launch_locked(self, name: str, reservation: int) -> None:
        pending = self._launching.get(name)
        if pending is None:
            return
        pending.discard(reservation)
        if not pending:
            self._launching.pop(name, None)

    async def _make_room(self, name: str, loop: asyncio.AbstractEventLoop) -> int:
        """Reserve a slot for a launch that is about to start, keeping the agent under its cap.

        The cap is per agent name, over every loop: a long-lived host otherwise
        grows one process for every workspace and binding it has ever served,
        because a slot's records -- and an agent that cannot reload a session --
        keep an idle connection around. Live connections on every loop and the
        launches that reserved before this one are counted together, so two
        loops starting at the same moment cannot both pass the cap: the first
        reservation fits and the later one sees it, whether it has launched yet
        or already registered. A launch counts only the reservations ahead of
        it, so a later launch's refusal never makes this one wait.

        Only the asking loop's connections are candidates -- a connection's
        pipes belong to the loop that made them, so another loop's slot is that
        loop's to close. The least recently used of them with no turn in flight
        and no resident work is closed, even when its agent cannot reopen what
        the session held: at the cap, the oldest workspace is the one to lose
        its process. A worked-on turn is never ended for a newcomer, and a slot
        that reports an armed wake or a running plugin service is not closed
        either, so when no slot of this loop can be closed the launch fails with
        :class:`AcpPoolFullError` instead of growing past the cap.

        The caller holds the reservation until it calls
        :meth:`_release_launch`, whether its launch registered a connection or
        failed; the registration path releases it under the registry lock so a
        connection is never counted both live and reserved.
        """
        reservation = self._reserve_launch(name)
        try:
            await self._evict_for_launch(name, loop, reservation)
        except BaseException:
            self._release_launch(name, reservation)
            raise
        return reservation

    async def _evict_for_launch(self, name: str, loop: asyncio.AbstractEventLoop, reservation: int) -> None:
        """Close this loop's least recently used idle slots until one more fits under the cap."""
        cap = self._slot_cap()
        with self._registry_lock:
            current = self._connections.get(name)
            live = [(slot, conn) for slot, conn in (current or {}).items() if conn.alive]
            ahead = sum(1 for other in self._launching.get(name, ()) if other < reservation)
        if cap is None:
            return
        overflow = len(live) + ahead + 1 - cap
        if overflow <= 0:
            return
        candidates = sorted(
            ((slot, conn) for slot, conn in live if _usable_by(conn, loop)),
            key=lambda item: item[1].lease_seq,
        )
        closed = 0
        for slot, connection in candidates:
            if closed >= overflow:
                break
            if (
                connection.holds_a_session()
                or getattr(connection.client, "prompting", False)
                or getattr(connection.client, "busy", True)
                or await self._holds_resident_work(connection)
            ):
                continue
            if (
                connection.holds_a_session()
                or getattr(connection.client, "prompting", False)
                or getattr(connection.client, "busy", True)
            ):
                continue
            with self._registry_lock:
                current = self._connections.get(name)
                if current is None or current.get(slot) is not connection:
                    continue
                current.pop(slot, None)
            closed += 1
            self._prune_retired_slot(connection)
            logger.info(
                "acp agent {!r}: at its cap of {} pooled processes, closing its least recently used slot",
                name,
                cap,
            )
            await connection.client.close()
        if closed < overflow:
            raise AcpPoolFullError(
                f"acp agent {name!r}: this launch would make {len(live) + ahead + 1} live or launching "
                f"processes, past its cap of {cap}, and no slot of this loop is idle with no resident "
                "work; refusing to start another rather than ending a turn or losing work nobody is "
                "asking for (subagents.runtime.maxSlotsPerAgent)"
            )

    async def adopt(
        self,
        *,
        name: str,
        endpoint: Any,
        initialize: Any,
        launch: str,
        config: str,
        next_id: int,
        cwd: str | None = None,
        machine: str | None = None,
    ) -> tuple[_Connection, bool]:
        """A connection over an agent a process before this one started on a machine and left running there.

        No handshake: the agent answered ``initialize`` to that process, and
        its answer comes with the run's record. Request ids go on from
        ``next_id``, past the ones that process used, so a frame the daemon
        replays answers nothing sent from here. Held under the name for later
        dispatches, as a connection started here would be -- unless one of
        the name is already live, in which case this one serves the pick-up
        only and the second value says so.

        Counted against the slot cap only after the fact: the process is
        already running on the machine, so refusing the pick-up would leave
        its turn unrecoverable and the process running anyway. An adopted
        connection may therefore take the name past the cap. The next launch's
        ``_make_room`` counts it like any other live slot and closes idle slots
        in LRU order until the name is back under the cap. Because the adopted
        slot is the newest, that launch can close several older idle slots
        while retaining the adopted one.
        """
        async with self._lock_for(name):
            bkey = _binding_key(None)
            ckey = _cwd_key(cwd, machine=machine)
            token = _loop_token(asyncio.get_running_loop())
            router = _SessionRouter(
                name, on_owner=functools.partial(self._note_session_owner, (name, bkey, ckey, token))
            )
            elicitors = _SessionElicitors(name)
            responders = _SessionResponders(name)
            journal = open_journal(name)
            answering = request_dispatcher(name, router.dispatch, elicitors=elicitors)
            notifying = notification_dispatcher(name, router.dispatch, responders=responders)
            managed = getattr(endpoint, "grant", None) is not None
            if managed:
                # Register the pending prompt before reading even a fully buffered terminal replay.
                client = AcpClient(endpoint=endpoint, name=name, on_notification=notifying, journal=journal)
            else:
                client = AcpClient.over(
                    endpoint, name=name, on_request=answering, on_notification=notifying, journal=journal
                )
            client.continue_ids_from(next_id)
            connection = _Connection(
                client,
                router,
                elicitors,
                responders,
                launch,
                initialize,
                handshake_bytes=journal.offset if journal is not None else 0,
                config=config,
            )
            if managed:
                return connection, False
            slot = (bkey, ckey, token)
            # The slot this connection fills, as a launched one records it: the
            # next dispatch of a machine's agent acquires with no binding, so it
            # lands on this same key, and the session records written here are
            # what that dispatch -- after an idle close -- has to read back.
            client.session_identity = (name, bkey, ckey, token)
            with self._registry_lock:
                held = self._connections.setdefault(name, {})
                # The pick-up run below writes the slot's records too, so the
                # token has to name it even when this connection only serves it.
                self._loop_slots.setdefault(token, set()).add((name, bkey, ckey))
                existing = held.get(slot)
                if existing is not None and existing.alive:
                    return connection, False
                held[slot] = connection
            self._watch_idle()
            return connection, True

    async def drop(self, name: str, *, client: AcpClient | None = None) -> None:
        """Close an agent's connections, or only the slot still holding the given client."""
        async with self._lock_for(name):
            with self._registry_lock:
                held = self._connections.get(name, {})
                slots = [slot for slot, connection in held.items() if client is None or connection.client is client]
                connections = [held.pop(slot) for slot in slots]
                if not held:
                    self._connections.pop(name, None)
        if not connections:
            return
        for connection in connections:
            self._prune_retired_slot(connection)
        # Started together, not one after another: a close handed to another
        # loop can use the whole timeout, and the connections behind it would
        # never be started at all. `close_all` bounds the wait around this.
        results = await asyncio.gather(*(self._end(connection) for connection in connections), return_exceptions=True)
        for outcome in results:
            if isinstance(outcome, Exception):
                logger.warning("acp agent {!r}: a close in a drop did not finish: {}", name, outcome)

    @staticmethod
    async def _end(connection: _Connection) -> None:
        """Close one connection, wherever the loop that owns it is.

        A connection's reader task and its pipes belong to the loop it was made
        on, and closing it waits on both. Handed to another loop, that wait is
        a wait on tasks this loop is not running, so the close is given to the
        loop that owns the connection. A connection whose loop has gone has
        nothing left to wait on: its process is ended directly, so the agent
        does not outlive the loop that was speaking to it.

        A wait this call does not get to finish -- timed out, or cancelled
        from outside -- also ends the process directly. The close handed to the
        other loop is still running at that point, and nothing after this would
        end it: ``close_all`` bounds a drop with the same budget this wait
        gives the close, so its timer expires first and this is the last
        moment the process can be ended.
        """
        owner = connection.loop
        if owner is None or owner is asyncio.get_running_loop():
            await connection.client.close()
            return
        if not owner.is_running():
            connection.client.abort()
            _forget_session_state(connection)
            return
        try:
            closing = asyncio.run_coroutine_threadsafe(connection.client.close(), owner)
            await asyncio.wait_for(asyncio.wrap_future(closing), timeout=_CLOSE_TIMEOUT_S)
        except asyncio.CancelledError:
            connection.client.abort()
            raise
        except Exception as exc:  # noqa: BLE001 - a close that cannot be handed over must not skip the rest
            logger.warning(
                "acp agent {!r}: closing its connection on another loop failed: {}",
                connection.client.name,
                exc,
            )
            connection.client.abort()

    @staticmethod
    async def _responsive(existing: _Connection) -> bool:
        """Whether a pooled connection is worth handing out again.

        ``alive`` sees a dead process or a closed pipe; it cannot see the
        failure measured 2026-09-02 on the fork -- a process whose pipes stay
        open with nobody home, which the pool then handed out all night while
        every session open waited its full budget against it. Three tiers,
        cheapest first: a turn in flight is busy, not broken (the open path
        already queues behind it, and probing a busy agent would misread its
        queue as silence); recent frames are proof enough; only a connection
        both idle and long silent pays for one probe round trip.
        """
        client = existing.client
        holds = getattr(existing, "holds_a_session", None)
        if getattr(client, "prompting", False) or (callable(holds) and holds()):
            return True
        if client.idle_seconds < _STALE_AFTER_S:
            return True
        ok = await client.probe(_PROBE_TIMEOUT_S)
        if not ok:
            logger.warning(
                "acp agent {!r}: silent for {:.0f}s and did not answer a {:.0f}s probe",
                client.name,
                client.idle_seconds,
                _PROBE_TIMEOUT_S,
            )
        return ok

    @staticmethod
    def _idle_budget() -> float | None:
        """``subagents.runtime.idleCloseS`` as the host's config has it now; ``None`` when closing is off."""
        from raven.config.live import default_live, subagent_runtime

        budget = subagent_runtime(default_live()).idle_close_s
        return budget if budget is not None and budget > 0 else None

    @staticmethod
    def _closable(connection: _Connection, budget: float, now: float) -> bool:
        """Whether closing this connection now loses nothing a later turn could want.

        Nothing in flight either way, quiet for the whole budget, and an agent
        that can reopen what it held: a session this connection served is
        reopened in the next process with ``session/load`` or ``session/resume``,
        so only an agent that advertises one of them, or one that never opened a
        session, is closed.

        A held session lock is in flight too: a run holds it for its whole turn,
        and in a Background Settle that turn has no request pending while the
        agent's background command can stay silent for many minutes. Closing
        then would end the run early and kill the command it is waiting for.
        """
        client = connection.client
        if not connection.alive or getattr(client, "busy", True):
            return False
        if connection.holds_a_session():
            return False
        if connection.idle_for(now) < budget:
            return False
        return reopens_sessions(handshake_of(connection.initialize)) or not connection.router.seen

    @staticmethod
    async def _holds_resident_work(connection: _Connection) -> bool:
        """Whether the agent says it holds work that runs with nobody asking.

        An armed cron wake or a running plugin service lives in the agent's
        process and puts nothing on the wire, so a connection quiet for the
        whole budget can still be holding one, and closing it loses it. Asked
        only of an agent that declared it answers, and only once closing it is
        otherwise settled, so the answer is the one at the moment of closing.
        An agent that does not answer in time is closed as before.
        """
        if not handshake_of(connection.initialize).reports_resident_work:
            return False
        try:
            answer = await connection.client.request(protocol.RESIDENT_WORK_METHOD, {}, timeout=_RESIDENT_ASK_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - an agent that cannot answer is closed as before
            logger.debug("acp agent {!r}: no resident-work answer: {}", connection.client.name, exc)
            return False
        return isinstance(answer, dict) and bool(answer.get("resident"))

    async def close_idle(self, budget: float | None = None) -> list[str]:
        """Close every connection idle for ``budget`` seconds; the names closed.

        ``budget`` defaults to the host's live setting. Each candidate is
        judged again under its agent's lock, the one ``acquire`` holds while it
        hands a connection out, so a connection being reused is never closed
        underneath its caller. Only the running loop's connections are
        considered: another loop's are that loop's to close. Every selected
        connection is closed even when one close fails; afterwards the first
        failure is raised, except that a non-``Exception`` ``BaseException``
        takes priority over any ordinary exception.
        """
        budget = self._idle_budget() if budget is None else budget
        if budget is None:
            return []
        loop = asyncio.get_running_loop()
        self._reap_gone_loops()
        closing: list[tuple[str, _Connection]] = []
        with self._registry_lock:
            names = [name for name, held in self._connections.items() if _on(held.values(), loop)]
        for name in names:
            async with self._lock_for(name):
                with self._registry_lock:
                    held = self._connections.get(name)
                    candidates = list(held.items()) if held is not None else []
                now = time.monotonic()
                closing_here: list[_Connection] = []
                for slot, connection in candidates:
                    if not _on((connection,), loop):
                        continue
                    # A connection whose agent already ended goes too: nothing
                    # would hand it out again, and holding it keeps this check running.
                    if connection.alive and not self._closable(connection, budget, now):
                        continue
                    if connection.alive and await self._holds_resident_work(connection):
                        continue
                    if connection.alive and (getattr(connection.client, "busy", True) or connection.holds_a_session()):
                        continue
                    with self._registry_lock:
                        current = self._connections.get(name)
                        if current is None or current.get(slot) is not connection:
                            # Another thread dropped the name or replaced the
                            # slot while the resident-work answer was awaited.
                            continue
                        current.pop(slot, None)
                    self._prune_retired_slot(connection)
                    closing_here.append(connection)
                with self._registry_lock:
                    current = self._connections.get(name)
                    if current is not None and not current:
                        # The entry goes only while it is the one that was read:
                        # a launch that registered meanwhile keeps its name.
                        self._connections.pop(name, None)
                closing.extend((name, connection) for connection in closing_here)
        for name, connection in closing:
            if connection.alive:
                logger.info("acp agent {!r}: idle for {:.0f}s, closing its process", name, budget)
        outcomes = await asyncio.gather(
            *(connection.client.close() for _, connection in closing), return_exceptions=True
        )
        failure: BaseException | None = None
        for (name, _), outcome in zip(closing, outcomes):
            if not isinstance(outcome, BaseException):
                continue
            logger.warning("acp agent {!r}: an idle close did not finish: {!r}", name, outcome)
            if failure is None or (isinstance(failure, Exception) and not isinstance(outcome, Exception)):
                failure = outcome
        if failure is not None:
            raise failure
        return [name for name, _ in closing]

    def _watch_idle(self) -> None:
        """Start this loop's idle check if it is not running; it ends once the loop holds nothing."""
        loop = asyncio.get_running_loop()
        with self._registry_lock:
            # Two loops may prune the same closed loop's task at once; a pop
            # that finds it gone is the other thread having done it.
            for other in [other for other in self._idle_tasks if other is not loop and other.is_closed()]:
                self._idle_tasks.pop(other, None)
            task = self._idle_tasks.get(loop)
            if task is not None and not task.done():
                return
            self._idle_tasks[loop] = loop.create_task(self._idle_loop(), name="acp-idle-close")

    async def _idle_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            with self._registry_lock:
                holding = any(_on(held.values(), loop) for held in list(self._connections.values()))
            if not holding:
                return
            budget = self._idle_budget()
            share = budget / _IDLE_CHECK_SHARE if budget is not None else _IDLE_CHECK_MAX_S
            await asyncio.sleep(min(max(share, _IDLE_CHECK_MIN_S), _IDLE_CHECK_MAX_S))
            try:
                await self.close_idle(budget)
            except Exception as exc:  # noqa: BLE001 - a failed check must not end the next one
                logger.warning("acp idle check failed: {}", exc)

    async def close_all(self) -> None:
        """Close every connection. For process shutdown and for tests.

        Concurrent and individually bounded, because this is the shutdown path
        and `AcpClient.close` gathers the connection's answer tasks: a handler
        that ignores its cancellation blocks that gather for as long as its own
        request runs. Serially and unbounded, one such connection held every
        other one -- and the exit waiting behind them -- for that whole time.
        """
        with self._registry_lock:
            tasks, self._idle_tasks = self._idle_tasks, {}
            names = list(self._connections)
        running = asyncio.get_running_loop()
        for loop, task in tasks.items():
            if loop is running:
                task.cancel()
            elif not loop.is_closed():
                # Another thread's loop: its task is cancelled from that loop.
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(task.cancel)
        await asyncio.gather(*(self._drop_bounded(name) for name in names))
        self._reap_gone_loops()
        with self._registry_lock:
            gateways = list(self.model_gateways.items())
        for key, (gateway, scope) in gateways:
            owner = key[0]
            if owner is running:
                await scope.aclose()
                continue
            if owner.is_running():
                try:
                    closing = asyncio.run_coroutine_threadsafe(scope.aclose(), owner)
                    await asyncio.wait_for(asyncio.wrap_future(closing), timeout=_CLOSE_TIMEOUT_S)
                    continue
                except (TimeoutError, RuntimeError):
                    logger.warning("Closing a gateway on another loop failed; releasing its listener")
            # A stopped loop can be resumed, so retire this scope before a new one takes its key.
            with self._registry_lock:
                if self.model_gateways.get(key) != (gateway, scope):
                    continue
                self.model_gateways.pop(key)
            gateway.abort()

    async def _drop_bounded(self, name: str) -> None:
        """`drop` that gives up rather than raising or waiting out a stuck close."""
        try:
            await asyncio.wait_for(self.drop(name), timeout=_CLOSE_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.warning(
                "acp agent {!r}: close did not finish within {}s; abandoning the wait",
                name,
                _CLOSE_TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001 - a failed close must not sink the rest
            logger.warning("acp agent {!r}: close failed: {}", name, exc)

    def live_agents(self) -> list[str]:
        with self._registry_lock:
            return [name for name, held in self._connections.items() if any(conn.alive for conn in held.values())]

    def _holder_of(
        self, name: str, session_id: str, loop: asyncio.AbstractEventLoop, session_key: str = ""
    ) -> _Connection | None:
        """The live connection of ``loop`` that holds ``session_id``, else its only live one.

        A connection is answered on the loop that made it, so a connection of
        another loop is not a holder: sending its ``session/delete`` from here
        would wait on a future that loop's reader settles, and a router that
        records the session for a process this loop cannot read is not a
        route to that session either.

        A session id alone does not identify a holder when the name has more
        than one pooled connection: an agent numbers its sessions per process,
        so two workspaces can both hold ``stub-session-1``. ``session_key`` is
        the raven session that opened the id, and wins over the id alone. When
        it names no live holder the delete is refused rather than sent to the
        first match -- a delete is a cancel, and the wrong process is another
        workspace's turn.
        """
        live = [conn for conn in self.connections(name) if conn.alive and (conn.loop is None or conn.loop is loop)]
        if session_key:
            owned = [
                connection
                for connection in live
                if getattr(connection.router, "owners", {}).get(session_id) == session_key
            ]
            if len(owned) == 1:
                return owned[0]
            logger.warning(
                "acp agent {!r}: session {!r} is not held for {!r} by a live connection; not sending session/delete",
                name,
                session_id,
                session_key,
            )
            return None
        holders = [connection for connection in live if session_id in connection.router.seen]
        if len(holders) == 1:
            return holders[0]
        if len(holders) > 1:
            logger.warning(
                "acp agent {!r}: {!r} was seen by {} live connections and none names its session; "
                "not guessing where session/delete belongs",
                name,
                session_id,
                len(holders),
            )
            return None
        return live[0] if len(live) == 1 else None

    def _retired_holder_of(self, name: str, session_id: str, session_key: str) -> _Connection | None:
        """The dead connection whose slot recorded ``session_id`` for ``session_key``.

        A dead connection cannot deliver the wire delete, but it still names the
        slot whose record and cost baseline the session left. The raven session
        is required for the same reason it routes a live delete: one id can name
        a session in two workspaces, and only this one's row was forgotten.
        """
        if not session_key:
            return None
        candidates = [
            connection
            for connection in self.connections(name)
            if not connection.alive and getattr(connection.router, "owners", {}).get(session_id) == session_key
        ]
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            logger.warning(
                "acp agent {!r}: session {!r} is held by {} dead connections for {!r}; not guessing which slot's "
                "records to clear",
                name,
                session_id,
                len(candidates),
                session_key,
            )
        return None

    def _release_retired_session(self, name: str, session_id: str, session_key: str) -> None:
        """Drop what the host recorded for a session whose last holder has died.

        The registry row is already gone, so nothing can resume the session and
        no turn can read its record or cost baseline again. Leaving them behind
        also keeps ``_session_state_is_empty`` false, which pins the dead slot's
        name in ``_loop_slots`` -- ``close_idle`` could retire the connection but
        never the slot.

        The connection is the first place to look because it names its slot
        directly. It may also be gone already -- retired by an idle close or
        ``drop``, or replaced in place by a relaunch -- and then the ownership
        index kept when the id was reserved is the only thing that still names
        the slot.
        """
        connection = self._retired_holder_of(name, session_id, session_key)
        if connection is not None:
            _forget_one_session(connection, session_id)
            self._prune_retired_slot(connection)
            return
        identity = self._owner_slot_of(name, session_id, session_key)
        if identity is None:
            return
        _forget_one_session_of_slot(identity, session_id, session_key)
        self._prune_retired_identity(identity)

    async def delete_session(
        self, name: str, session_id: str, *, session_key: str = "", timeout: float = _DELETE_TIMEOUT_S
    ) -> bool:
        """Best-effort ``session/delete`` on the connection that holds ``session_id``.

        ``session_key`` is the raven session whose instance is being forgotten.
        It routes the delete when the name has pooled connections that each
        hold a session with this id -- an agent's ids restart per process, so
        the id alone can name another workspace's session. Without it the
        delete is sent only when a single live connection can be the holder;
        an ambiguous id is skipped rather than sent to the wrong process.

        For instance forget: dropping the registry record must also release the
        session on the agent, or the agent keeps it -- and any work in it -- for
        the life of the connection. Gated on the agent's own advertisement
        (``sessionCapabilities.delete``): sending the method to a server that
        does not implement it would only earn a method-not-found, so the skip
        is logged and the session rides out the connection's retirement
        instead. Never launches a process: a forget with no live server has no
        channel to deliver the delete on, and starting one just to delete a
        session would be worse than the leak.

        The host's own record of the session goes either way. When a live
        connection holds the id, it goes in the ``finally`` around a delete that
        may fail. When the agent has already ended there is no wire send: a dead
        registered connection names the slot, and after an idle close or a
        relaunch the ownership index does, so the record and its cost baseline
        are dropped before returning. Either way this is the only call that says
        the session is unreachable: the registry row is already gone, so no turn
        can resume it and no clear will ever read its record or its cost
        baseline again. Left behind they keep the slot's bookkeeping non-empty,
        which is what holds a closed slot in ``_loop_slots`` for the life of the
        process.

        The ownership index is consulted before either action: an id the same
        raven session opened on two slots cannot be attributed to the forgotten
        instance's one, and a live owner outside the indexed slots is a sibling
        instance numbering its id alike, so neither the delete nor the record
        clearing may go ahead on a guess.
        """
        known = self._owner_slots_of(name, session_id, session_key)
        if len(known) > 1:
            logger.warning(
                "acp agent {!r}: session {!r} was opened on {} slots for {!r}; not sending session/delete or "
                "clearing any slot's records, because the forgotten instance cannot be told from its siblings",
                name,
                session_id,
                len(known),
                session_key,
            )
            return False
        connection = self._holder_of(name, session_id, asyncio.get_running_loop(), session_key)
        if connection is not None and known:
            holder = getattr(connection.client, "session_identity", None)
            if holder is not None and holder not in known:
                logger.warning(
                    "acp agent {!r}: session {!r} is held live for {!r} by a slot the forgotten instance never "
                    "opened it on; not sending session/delete",
                    name,
                    session_id,
                    session_key,
                )
                connection = None
        if connection is None:
            self._release_retired_session(name, session_id, session_key)
            self._forget_session_owner(name, session_id, session_key)
            return False
        try:
            return await self._send_delete(connection, name, session_id, timeout)
        finally:
            _forget_one_session(connection, session_id)
            self._forget_session_owner(name, session_id, session_key)

    async def _send_delete(self, connection: _Connection, name: str, session_id: str, timeout: float) -> bool:
        """Deliver one ``session/delete`` to the connection that holds it."""
        if not handshake_of(connection.initialize).can_delete:
            logger.debug(
                "acp agent {!r}: not sending session/delete for {!r}: the agent does not advertise it",
                name,
                session_id,
            )
            return False
        try:
            await connection.client.request("session/delete", {"sessionId": session_id}, timeout=timeout)
        except AcpError as exc:
            logger.warning("acp agent {!r}: session/delete for {!r} failed: {}", name, session_id, exc)
            return False
        return True


_POOL: AcpConnectionPool | None = None


def get_pool() -> AcpConnectionPool:
    """The process-wide pool. Created on first use."""
    global _POOL
    if _POOL is None:
        _POOL = AcpConnectionPool()
    return _POOL


async def close_pool() -> None:
    """Close every pooled connection and forget the pool.

    Separate from ``close_all`` so a test can return the process to a clean
    state, rather than leaving a pool whose connections are all dead. Leaving
    drain mode is part of that clean state: the flag is process-global, so a
    test that set it would otherwise change how the next one cancels.
    """
    global _POOL
    end_drain()
    if _POOL is not None:
        await _POOL.close_all()
        _POOL = None
    # What the pool's agents shared, started with the first of them and of no
    # use once they are gone.
    from raven.acp_client.fork_template import close_template
    from raven.providers.relay_server import close_relay

    await close_template()
    await close_relay()


__all__ = ["AcpConnectionPool", "SessionSink", "close_pool", "get_pool"]
