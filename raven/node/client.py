"""The host's side of a Raven node: one live link per registered machine.

A node is reached over ssh (:func:`raven.acp_client.remote.ssh_command`): the
relay the ssh runs bridges it to the daemon on the machine, starting one when
none is up. It is
spoken to with the client an ACP agent is (:class:`raven.acp_client.client.AcpClient`),
because the framing is the same. The link is kept for as long as the machine
is in use: every file call to it, every agent started there and every probe
of it travels on that one connection. A link that has carried nothing past
:data:`IDLE_CLOSE_S` and runs no agent is closed the next time any node is
asked for, and its ssh goes with it.

The link is watched from here, not by ssh: a ``node/ping`` every
:data:`HEARTBEAT_S` seconds, and one unanswered for :data:`HEARTBEAT_LOST_S`
means the link is gone -- not the agents. They run on under the machine's
daemon, which keeps their frames and their stderr; each agent's endpoint here
waits, holding what the host writes meanwhile, and the link is tried again on
a backoff (:data:`RECONNECT_BACKOFF_S`) for as long as any agent is waiting. A
link that comes back attaches each agent again by its task id, from the frame
and the stderr line the host last read, and the turn goes on as if nothing had
happened. Only a task the machine no longer knows ends an endpoint with the
sentence that says so.

An MCP server the host lends an agent on the machine is carried on the link
too: the agent runs the node's bridge as a stdio server, the daemon tells this
side a stream opened (``mcp/open``). This side checks the authenticated task
against the task bound to the dispatch's grant (:meth:`NodePool.lend`), then
connects to its endpoint here and pumps the frames both ways in pieces (``mcp/frame``),
and the stream ends with the dispatch, the link or either end.

Before a node is used, ``node/hello`` has to show the same protocol and the
same code as this Raven (:func:`raven.node.bundle.digest`): a node that differs
would answer a file call differently from the tool it stands in for. Every
failure here is one sentence that names the machine, never its address, and
says what to do.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.acp_client import protocol as acp_protocol
from raven.acp_client import remote
from raven.acp_client.client import AcpClient
from raven.acp_client.protocol import AcpConnectionError, AcpError, AcpRemoteError, AcpTimeoutError
from raven.mcp.bridge import iter_raw_frames
from raven.mcp.transport import open_endpoint
from raven.node import bundle, protocol
from raven.node.model_gateway import (
    ConfigApplied,
    ConfigApply,
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    Refusal,
    RoutePlan,
    UsageAck,
    UsageBatch,
    UsageEvent,
)
from raven.ops import remote_path
from raven.utils import mirrors

if TYPE_CHECKING:
    from raven.config.schema import Config
    from raven.providers.gateway_keys import GatewayKeys

#: Where a machine keeps its nodes when its registry row names nowhere else
#: (``node_dir``). ``~`` is the registered user's home there.
DEFAULT_NODE_DIR = "~/.raven-node"

#: How long a link may carry nothing, with no agent on it, before the next acquire closes it.
IDLE_CLOSE_S = 600.0

#: How often the host pings a node it holds a link to.
HEARTBEAT_S = 5.0
#: A ping unanswered this long means the link is lost: three heartbeats.
HEARTBEAT_LOST_S = 15.0
#: The waits before each try at a lost link, in order; after the last, the next call tries again.
RECONNECT_BACKOFF_S = (2.0, 4.0, 8.0, 16.0)

#: What an agent's connection reads as its exit code when its link went, not the agent.
LOST_RC = -1

_HELLO_TIMEOUT_S = 60.0
_CALL_TIMEOUT_S = 120.0
_ATTACH_TIMEOUT_S = 30.0
#: How many frames an endpoint holds for a link that is down before it gives up on it.
_PENDING_FRAMES = 1000
_CANCEL_TIMEOUT_S = 5.0

#: The node's own refusal codes, as the file tools hear of them (``NodeCallError.reason``).
_REASONS = {
    protocol.CHANGED: "changed",
    protocol.NOT_FOUND: "not-found",
    protocol.BUSY: "busy",
    protocol.UNKNOWN_TASK: "unknown-task",
}

#: How the machine's shell ends when the node's Python is not there: 127 from
#: dash and bash 5, 126 from bash 3.2 (macOS's ``/bin/sh``), which reports an
#: ``exec`` of a missing path as "cannot execute" (measured 2026-10-10).
_MISSING_RCS = frozenset({remote.NOT_FOUND_RC, 126})


class NodeError(remote_path.NodeCallError):
    """A call to a machine that could not be made. The message is safe to show."""


def _retryable_recovery(exc: Exception) -> bool:
    if isinstance(exc, NodeError):
        return exc.reason in ("busy", Refusal.GATEWAY_UNAVAILABLE)
    if isinstance(exc, ContractError):
        return exc.code == Refusal.GATEWAY_UNAVAILABLE
    if isinstance(exc, AcpRemoteError):
        return exc.code == protocol.BUSY or exc.message == Refusal.GATEWAY_UNAVAILABLE
    return isinstance(exc, (sqlite3.Error, OSError)) and not isinstance(exc, BrokenPipeError)


def node_dir(target: remote.Machine) -> str:
    """The directory on ``target`` that holds its nodes."""
    return str(target.field("node_dir") or "").strip().rstrip("/") or DEFAULT_NODE_DIR


def node_python(target: remote.Machine, install_name: str) -> str:
    """The Python of the node of ``install_name`` on ``target``."""
    return f"{node_dir(target)}/{install_name}/bin/python"


def install_hint(target: remote.Machine) -> str:
    """The command that puts this Raven's node on ``target``."""
    return f"raven ops connection install-node {target.id}"


_TASK_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._@-")


def task_id(name: str) -> str:
    """A task id for an agent called ``name``: its spelling the machine accepts, and a tail nobody repeats."""
    safe = "".join(ch if ch in _TASK_CHARS else "-" for ch in name.strip())[:40].strip("-.") or "agent"
    return f"{safe}-{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class MachineStatus:
    """What the listing says about a machine's link, with no round trip."""

    state: str
    """``connected`` (agents running), ``idle`` (a link, no agent), ``lost`` (the link is down, agents
    wait for it), ``off`` (no link), or ``error``."""
    detail: str = ""
    """The one sentence for ``error`` and ``lost``."""
    agents: int = 0
    version: str = ""
    """The node's Raven version, when a link is up."""

    def said(self) -> str:
        """The parenthetical a listing shows, or ``""`` for a machine nothing has reached yet."""
        if self.state == "connected":
            return f"connected, {self.agents} agent{'s' if self.agents != 1 else ''} running"
        if self.state == "idle":
            return "connected, idle"
        if self.state == "lost":
            tasks = f"{self.agents} task{'s continue' if self.agents != 1 else ' continues'}"
            return f"link lost: {self.detail}; {tasks} on the machine; reconnecting"
        if self.state == "error":
            return f"connection error: {self.detail}"
        return ""


class ChannelEndpoint:
    """An agent a node started, as the far end of an :class:`AcpClient`.

    The client reads and writes it as it would a child process's pipes; what
    it gets are the ``agent/frame`` and ``agent/stderr`` notifications of one
    channel, each read back as a pipe gives a line, with its line break (a
    blank line is a frame too: a CLI agent's answer is its lines as printed),
    and what it writes goes back the same way -- a frame per line
    (``write``), or a CLI agent's whole prompt and the end of its stdin
    (``send_input``, ``agent/stdin``). ``end`` is
    ``agent/cancel``: the node ends the agent's whole process tree, and the
    ``agent/exit`` that follows is what settles ``wait``. A link that goes
    before the agent does leaves the endpoint waiting (``detach``): the agent
    runs on under the machine's daemon, what the client writes meanwhile is
    held, and once the pool has the link back it attaches the task again
    (``reattach``) and the held frames go out. Only a task the machine no
    longer knows ends the endpoint with the sentence that says so, which the
    client then raises instead of an exit code.
    """

    def __init__(
        self, link: AcpClient, channel: int, *, target: remote.Machine, agent: str, task: str | None = None
    ) -> None:
        self._link = link
        self.channel = channel
        self.target = target
        self.agent = agent
        self.task = task or task_id(agent)
        self.grant: Grant | None = None
        self.keys: GatewayKeys | None = None
        self.pid: int | None = None
        self.received = 0
        """How many of the agent's frames reached here: where an attach goes on from."""
        self.stderr_received = 0
        """How many of the agent's stderr lines reached here: where an attach goes on from for those. What a CLI
        agent says only there -- a session id, the reason it failed -- is replayed past it, not lost with a link."""
        self.watchers: list[Callable[[int], None]] = []
        """Told, after each frame the connection has dealt with, how many it has read: what a record of the
        run keeps until its prompt is out, so a process that comes after this one attaches from there and reads
        the turn whole (:mod:`raven.acp_client.remote_runs`)."""
        self._handing = 0
        self._frames: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue()
        self._stderr: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._rc: int | None = None
        self._lost: str | None = None
        self._detached: str | None = None
        self._pending: list[tuple[str, dict[str, Any]]] = []
        """What was written while the link was down, by method, to go out on the next link in order."""
        self._cancel_wanted = False
        self._prompt_uncertain = False
        self._replay_timeout: asyncio.Timeout | None = None
        self._grant_pool: NodePool | None = None
        self._done = asyncio.Event()
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - a test may build one outside a loop
            self._loop = None
        """The loop the link was made on, where an end asked from another thread runs."""

    @property
    def returncode(self) -> int | None:
        if self._rc is not None:
            return self._rc
        return LOST_RC if self._lost is not None else None

    @property
    def confirmed_exit(self) -> int | None:
        """Only an exit received from the Node counts, never a locally lost link."""
        return self._rc

    @property
    def incomplete_replay(self) -> bool:
        return self._done.is_set() and self._rc is None

    async def request_attach(self, link: AcpClient, params: dict[str, Any]) -> Any:
        """Bound managed replay by silence, since the reply follows the entire journal."""
        if self.grant is None:
            return await link.request(protocol.AGENT_ATTACH, params, timeout=_ATTACH_TIMEOUT_S)
        try:
            async with asyncio.timeout(_ATTACH_TIMEOUT_S) as timer:
                self._replay_timeout = timer
                return await link.request(protocol.AGENT_ATTACH, params, timeout=None)
        except TimeoutError:
            raise AcpTimeoutError("Managed replay stopped making progress.", method=protocol.AGENT_ATTACH) from None
        finally:
            self._replay_timeout = None

    def _replay_progress(self) -> None:
        if (timer := self._replay_timeout) is not None and not timer.expired():
            timer.reschedule(asyncio.get_running_loop().time() + _ATTACH_TIMEOUT_S)

    def describe(self) -> str:
        pid = f", pid {self.pid}" if self.pid else ""
        return f"task {self.task} on machine {self.target.label}{pid}"

    @property
    def detached(self) -> str | None:
        """Why the endpoint is waiting for its link, or ``None`` while it has one."""
        return self._detached

    @property
    def stays(self) -> bool:
        """Whether the agent stays with its machine when this endpoint is ended: this process is stopping."""
        return remote.leaving()

    def consumed(self) -> None:
        """The connection has dealt with the frame last handed over: the watchers hear how many it has read."""
        for watcher in list(self.watchers):
            try:
                watcher(self._handing)
            except Exception as exc:  # noqa: BLE001 - a record that cannot be kept must not stop the frames
                logger.warning("raven node: a watcher of {} failed: {}", self.describe(), exc)

    async def write(self, data: bytes) -> None:
        if self.returncode is not None:
            raise BrokenPipeError(f"the agent on {self.describe()} has ended")
        line = data.decode("utf-8", "replace").rstrip("\r\n")
        if self._grant_pool is not None and json.loads(line).get("method") == "session/prompt":
            await self._send_prompt(line)
            return
        await self._send(protocol.AGENT_FRAME, {"line": line})

    def confirm_prompt(self, status: DispatchStatus) -> None:
        if (
            self.grant is None
            or status.target != self.grant.target
            or status.task != self.task
            or status.status not in ("accepted", "completed", "failed", "cancelled")
        ):
            raise BrokenPipeError("The Node did not confirm dispatch acceptance. Do not resend the prompt.")
        self._prompt_uncertain = False

    async def _send_prompt(self, line: str) -> None:
        if self.offline or self.grant is None or self._grant_pool is None:
            raise BrokenPipeError("The managed Agent disconnected before accepting the prompt.")
        self._prompt_uncertain = True
        try:
            result = await self._link.request(
                protocol.AGENT_FRAME, {"channel": self.channel, "line": line}, timeout=_CALL_TIMEOUT_S
            )
            self.confirm_prompt(DispatchStatus.from_wire(result))
        except (AcpRemoteError, ContractError):
            raise BrokenPipeError("Invalid managed prompt acknowledgement.") from None
        except (AcpTimeoutError, AcpConnectionError):
            # Never put a possibly committed prompt on the replay queue.
            try:
                status = await self._grant_pool.dispatch_status(
                    self.target.id, self.grant.target, device=self.grant.plan.device
                )
            except NodeError as exc:
                if self.offline or self.returncode is not None or not self._prompt_uncertain:
                    return
                if _retryable_recovery(exc):
                    self._grant_pool._defer_recovery(self)
                    return
                raise BrokenPipeError("Unable to confirm the managed dispatch.") from None
            if status.status == "pending" and self._prompt_uncertain:
                self._grant_pool._defer_recovery(self)
                return
            self.confirm_prompt(status)

    async def send_input(self, text: str, *, eof: bool = False) -> None:
        """``text`` to the agent's stdin as it is, and the end of its stdin when ``eof``.

        For an agent that reads a prompt rather than frames: a CLI agent takes
        its task this way when its command names no placeholder for it, and
        every CLI agent is told where its stdin ends, since the node opens one
        for each agent it starts and a command that reads to the end would
        otherwise wait for it.
        """
        if self.returncode is not None:
            raise BrokenPipeError(f"the agent on {self.describe()} has ended")
        await self._send(protocol.AGENT_STDIN, {"data": text, "eof": eof})

    async def _send(self, method: str, params: dict[str, Any]) -> None:
        if self._detached is not None or not self._link.alive:
            # Down, or gone and not yet said so by the heartbeat: it waits for the next link.
            self._hold(method, params)
            return
        try:
            await self._link.notify(method, {"channel": self.channel, **params})
        except AcpConnectionError:
            # The pool's heartbeat will say the link is lost; it waits for the next one.
            self._hold(method, params)

    def _hold(self, method: str, params: dict[str, Any]) -> None:
        if len(self._pending) >= _PENDING_FRAMES:
            raise BrokenPipeError(
                f"the link to machine {self.target.label} has been down too long: {len(self._pending)} frames wait"
            )
        self._pending.append((method, params))

    async def readline(self) -> bytes:
        """The next line the agent wrote, with its line break, as a pipe gives it; ``b""`` once the agent is gone."""
        item = await self._frames.get()
        if item is None:
            return b""
        self._handing, line = item
        return line

    async def readerr(self) -> bytes:
        item = await self._stderr.get()
        return b"" if item is None else item

    async def end(self) -> None:
        """End the agent and what it started, through the node; while the link is down, as soon as it is back.

        Not while this process is stopping (:func:`raven.acp_client.remote.leave_agents_running`):
        then the agent stays with the machine's daemon, this end is only the
        endpoint's, and the run is picked up by the next process.

        Wanted until delivered: a link that dies under the request, or that
        has died and not been said so yet, keeps the cancel for the next
        link, and only the node's answer settles it -- the cancel taken, or
        nothing there to cancel.
        """
        if self.returncode is not None:
            return
        if self.stays:
            self._lost = f"left running on {self.describe()}: this computer stopped"
            self._settle()
            return
        self._cancel_wanted = True
        if self._detached is not None or not self._link.alive:
            return
        try:
            await self._link.request(protocol.AGENT_CANCEL, {"channel": self.channel}, timeout=_CANCEL_TIMEOUT_S)
        except AcpRemoteError:
            # The node answered: no such channel or task there, so nothing is left to cancel.
            self._cancel_wanted = False
        except AcpError:
            # The link is going (the pool parks this endpoint) or slow: the cancel goes with the next link.
            return
        else:
            self._cancel_wanted = False

    async def wait(self) -> int | None:
        await self._done.wait()
        return self.returncode

    def ended(self) -> str | None:
        return self._lost

    def release(self) -> None:
        """Nothing is held: the link is the pool's."""

    def end_now(self) -> bool:
        """Ask the node to end the agent from a thread without this endpoint's loop.

        ``end`` is the only way to tell the node, and it runs on the loop the
        link was made on -- which may not be the loop being reaped. The request
        is handed there and not awaited. False when that loop is gone too: the
        agent then stays with the machine's daemon, as a detached run does.
        """
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return False
        coro = self.end()
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return False
        return True

    # --- fed by the pool, off the link's notifications ---------------------------

    def feed_frame(self, line: Any, n: Any = None) -> None:
        if isinstance(line, str) and not self._done.is_set():
            if self.grant is not None:
                if type(n) is int and n <= self.received:
                    return
                if type(n) is not int or n != self.received + 1:
                    self.lost("Incomplete managed output replay")
                    return
                self._replay_progress()
            self.received = n if isinstance(n, int) and not isinstance(n, bool) else self.received + 1
            self._frames.put_nowait((self.received, line.encode("utf-8") + b"\n"))

    def feed_stderr(self, text: Any, n: Any = None) -> None:
        if isinstance(text, str) and not self._done.is_set():
            if self.grant is not None:
                if type(n) is int and n <= self.stderr_received:
                    return
                if type(n) is not int or n != self.stderr_received + 1:
                    self.lost("Incomplete managed stderr replay")
                    return
                self._replay_progress()
            self.stderr_received = n if isinstance(n, int) and not isinstance(n, bool) else self.stderr_received + 1
            self._stderr.put_nowait(text.encode("utf-8") + b"\n")

    def exited(self, rc: Any, reason: Any = None) -> None:
        if self._done.is_set():
            return
        self._rc = rc if isinstance(rc, int) and not isinstance(rc, bool) else LOST_RC
        if isinstance(reason, str) and reason:
            # The node's own sentence for an end it did not watch -- a daemon
            # restarted under the agent (``raven.node.server.Daemon.recover``)
            # -- handed on in place of the bare exit code, as a lost link's is.
            self._lost = reason
        self._settle()

    @property
    def offline(self) -> bool:
        """Whether nothing sent now reaches the agent: its link is known to be gone, or this endpoint is parked
        for the next one. What a caller that would wait for the agent's answer reads first."""
        return self._detached is not None or not self._link.alive

    def lost(self, reason: str) -> None:
        if self._done.is_set():
            return
        self._lost = reason
        self._settle()

    def detach(self, reason: str) -> None:
        """The link went; the agent did not. Wait for the pool to bring a link back."""
        if not self._done.is_set():
            self._detached = reason

    async def reattach(self, link: AcpClient, channel: int) -> None:
        """The task is on ``channel`` of ``link`` again: send what waited, and the cancel if one was asked.

        A frame leaves the held list only once the link took it: a link that
        goes under the replay leaves the rest held for the next one, and the
        pool parks the endpoint again with them.
        """
        self._link, self.channel = link, channel
        self._detached = None
        while self._pending:
            method, params = self._pending[0]
            await self._link.notify(method, {"channel": channel, **params})
            self._pending.pop(0)
        if self._cancel_wanted:
            await self.end()

    def _settle(self) -> None:
        self._frames.put_nowait(None)
        self._stderr.put_nowait(None)
        self._done.set()


class _HostStream:
    """The host's end of one MCP stream: the connection into the endpoint it opened for the server, and the pump out of it.

    What the bridge on the machine is to the agent, this is to the endpoint:
    the pieces off the link are put together and written into the socket,
    and every frame the socket yields goes out as pieces. A stream is the
    dispatch's (``lend``), so it ends with the dispatch's endpoints.
    """

    def __init__(self, stream_id: int, lend: str, server: str, writer: asyncio.StreamWriter) -> None:
        self.id = stream_id
        self.lend = lend
        self.server = server
        self.writer = writer
        self.pump: asyncio.Task[None] | None = None
        self.parts: list[str] = []
        self.size = 0


@dataclass
class _LentServers:
    """Host endpoints granted by one dispatch to one daemon-authenticated agent task."""

    task: str
    paths: dict[str, str]


@dataclass
class _Node:
    client: AcpClient
    target: remote.Machine
    log: Path
    """The ssh log of this link, where ssh's own words go."""
    hello: dict[str, Any]
    channels: dict[int, ChannelEndpoint]
    used: float = field(default_factory=time.monotonic)
    calls: int = 0
    """Requests on their way to the node, not yet answered: use, to the idle close, as much as an answer is."""
    heartbeat: asyncio.Task[None] | None = None
    next_channel: int = 1
    streams: dict[int, _HostStream] = field(default_factory=dict)
    """The MCP streams open on this link, by the daemon's id for them."""

    @property
    def home(self) -> str:
        """The login home on the machine, as the node reported it at its handshake."""
        return str(self.hello.get("home") or "")


class _GatewayClient(AcpClient):
    """Only strict SSH links to Raven nodes can carry a sensitive install."""

    async def install_grant(self, delivery: GrantInstall, *, timeout: float) -> GrantReceipt:
        """Use only request correlation on an unjournaled, authenticated Node link."""
        if type(delivery) is not GrantInstall or self._journal is not None:
            raise ContractError(Refusal.OPERATION_DENIED)
        if not self.alive:
            raise AcpConnectionError("model gateway connection closed")
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        grant = delivery.grant
        refusal: Refusal | None = None
        try:
            async with asyncio.timeout(timeout):
                await self._endpoint.write(
                    acp_protocol.encode(
                        acp_protocol.request(
                            request_id,
                            protocol.MODEL_GRANT_INSTALL,
                            {**grant.to_wire(), "api_key": delivery.upstream_key()},
                        )
                    )
                )
                receipt = GrantReceipt.from_wire(await future)
                if receipt != GrantReceipt(grant.task, grant.grant_id, grant.key_version, "installed"):
                    raise ContractError()
                return receipt
        except AcpRemoteError as exc:
            refusal = Refusal(exc.message) if exc.message in Refusal else Refusal.GATEWAY_UNAVAILABLE
        except ContractError:
            refusal = Refusal.INVALID_MESSAGE
        except Exception:
            # A broken endpoint may include the failed write verbatim, even in the exception context.
            pass
        finally:
            if future.done() and not future.cancelled():
                future.exception()
            self._pending.pop(request_id, None)
        if refusal is not None:
            raise ContractError(refusal)
        raise AcpConnectionError("model gateway install outcome unknown")


class NodePool:
    """Live links, at most one per machine, shared by every caller in this process."""

    def __init__(
        self,
        *,
        strict_host_key: bool = False,
        idle_close_s: float = IDLE_CLOSE_S,
        heartbeat_s: float = HEARTBEAT_S,
        lost_after_s: float = HEARTBEAT_LOST_S,
        backoff_s: tuple[float, ...] = RECONNECT_BACKOFF_S,
    ) -> None:
        self._strict_host_key = strict_host_key is True
        self._grant_locks: dict[str, asyncio.Lock] = {}
        self._sync_locks: dict[Device, asyncio.Lock] = {}
        self._sync_tasks: set[asyncio.Task[None]] = set()
        self._control_retries: dict[Device, asyncio.TimerHandle] = {}
        self._sync_retry: dict[str, tuple[Device, GatewayKeys]] = {}
        self._nodes: dict[str, _Node] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._errors: dict[str, str] = {}
        self._lent: dict[str, dict[str, _LentServers]] = {}
        """Per machine and dispatch, endpoints bound to the agent task the host actually launched."""
        self._reconnects: dict[str, asyncio.Task[None]] = {}
        self._parked: dict[str, list[ChannelEndpoint]] = {}
        """The endpoints waiting for a machine's link to come back, by machine."""
        self._ending: set[asyncio.Task[None]] = set()
        """The ends of agents whose launch's caller was cancelled before the answer, held until they are done."""
        self._idle_close_s = idle_close_s
        self._heartbeat_s = heartbeat_s
        self._lost_after_s = lost_after_s
        self._backoff_s = tuple(backoff_s)
        self._closing = False

    # --- what a caller asks of a machine -------------------------------------------

    async def call(
        self, machine_id: str, method: str, params: dict[str, Any], *, timeout: float = _CALL_TIMEOUT_S
    ) -> dict[str, Any]:
        """``method`` on the node of ``machine_id``, starting one if none is live."""
        if method in (
            protocol.MODEL_GRANT_INSTALL,
            protocol.USAGE_ACK,
            protocol.RESULT_ACK,
            protocol.DISPATCH_RECONCILE,
        ):
            raise NodeError(Refusal.OPERATION_DENIED.value)
        node = await self._acquire(machine_id)
        return await self._call_node(machine_id, node, method, params, timeout=timeout)

    async def _call_node(
        self, machine_id: str, node: _Node, method: str, params: dict[str, Any], *, timeout: float = _CALL_TIMEOUT_S
    ) -> dict[str, Any]:
        label = node.target.label
        node.calls += 1
        try:
            result = await node.client.request(method, params, timeout=timeout)
        except AcpRemoteError as exc:
            if method in protocol.MODEL_CONTROL:
                refused = exc.message if exc.message in Refusal else Refusal.GATEWAY_UNAVAILABLE.value
                raise NodeError(refused, reason=refused) from None
            raise NodeError(
                f"the Raven node on machine {label} refused {method}: {exc.message}", reason=_REASONS.get(exc.code)
            ) from None
        except AcpTimeoutError:
            await self._lost(
                machine_id, node, f"the Raven node on machine {label} did not answer {method} within {timeout:.0f}s"
            )
            raise NodeError(
                f"the Raven node on machine {label} did not answer {method} within {timeout:.0f}s"
            ) from None
        except AcpConnectionError as exc:
            said = self._ended(node.target, node.log, exc)
            await self._lost(machine_id, node, said)
            raise NodeError(said) from None
        finally:
            node.calls -= 1
            node.used = time.monotonic()
        return result if isinstance(result, dict) else {}

    async def hello(self, machine_id: str) -> dict[str, Any]:
        """The handshake of the node of ``machine_id``: its protocol, digest, Python and home."""
        return await self.call(machine_id, protocol.HELLO, {"protocol": protocol.PROTOCOL})

    def gateway_pool(self) -> NodePool:
        return self if self._strict_host_key else get_gateway_pool()

    async def model_gateway_available(self, machine_id: str) -> bool:
        """Check component readiness only. This never authorizes a dispatch."""
        hello = await self.call(machine_id, protocol.HELLO, self._gateway_hello())
        return self._gateway_ready(hello)

    @staticmethod
    def _gateway_hello() -> dict[str, Any]:
        return {
            "protocol": protocol.MODEL_GATEWAY_PROTOCOL,
            "digest": bundle.digest(),
            "capabilities": [protocol.MODEL_GATEWAY_CAPABILITY],
        }

    @staticmethod
    def _gateway_ready(hello: dict[str, Any]) -> bool:
        capabilities = hello.get("capabilities")
        if (
            type(hello.get("protocol")) is not int
            or hello.get("protocol") != protocol.MODEL_GATEWAY_PROTOCOL
            or hello.get("digest") != bundle.digest()
            or not isinstance(capabilities, dict)
        ):
            raise NodeError("Model gateway handshake mismatch. Upgrade the Raven node.")
        if protocol.MODEL_GATEWAY_CAPABILITY not in capabilities:
            return False
        if capabilities[protocol.MODEL_GATEWAY_CAPABILITY] != bundle.gateway_identity():
            raise NodeError("Model gateway component mismatch. Upgrade the gateway installation.")
        return True

    async def apply_model_config(self, machine_id: str, config: ConfigApply, *, device: Device) -> ConfigApplied:
        """Apply a complete public catalogue on the same link that verified the component and trusted device."""
        if type(config) is not ConfigApply or type(device) is not Device:
            raise NodeError(Refusal.INVALID_MESSAGE.value)
        if device.machine != machine_id or config.device != device:
            raise NodeError(Refusal.DEVICE_MISMATCH.value)
        node = await self._gateway_node(machine_id, device, grants=False)
        result = await self._call_node(machine_id, node, protocol.MODEL_CONFIG_APPLY, config.to_wire())
        try:
            receipt = ConfigApplied.from_wire(result)
        except ContractError:
            raise NodeError(Refusal.INVALID_MESSAGE.value) from None
        if receipt.device != device or receipt.revision != config.revision:
            raise NodeError(Refusal.INVALID_MESSAGE.value)
        return receipt

    async def require_managed_gateway(self, device: Device) -> None:
        await self._gateway_node(device.machine, device, managed=True)

    async def _gateway_node(
        self,
        machine_id: str,
        device: Device,
        *,
        grants: bool = True,
        managed: bool = False,
        existing: _Node | None = None,
    ) -> _Node:
        if type(device) is not Device or device.machine != machine_id or machine_id == "local":
            raise NodeError(Refusal.DEVICE_MISMATCH.value)
        if grants and not self._strict_host_key:
            raise NodeError(Refusal.DEVICE_UNAUTHORIZED.value)
        node = existing or await self._acquire(machine_id)
        params = {**self._gateway_hello(), "component": bundle.gateway_identity()}
        hello = await self._call_node(machine_id, node, protocol.HELLO, params)
        if not self._gateway_ready(hello):
            raise NodeError(Refusal.GATEWAY_UNAVAILABLE.value, reason=Refusal.GATEWAY_UNAVAILABLE.value)
        if "device" not in hello:
            raise NodeError(Refusal.DEVICE_UNAUTHORIZED.value)
        if hello["device"] != device.to_wire():
            raise NodeError(Refusal.DEVICE_MISMATCH.value)
        if managed and hello.get("managed_launch") is not True:
            raise NodeError(Refusal.UNSUPPORTED_CAPABILITY.value)
        if grants and hello.get("grant_install") is not True:
            raise NodeError(Refusal.UNSUPPORTED_CAPABILITY.value)
        return node

    async def dispatch_status(self, machine_id: str, target: GrantTarget, *, device: Device) -> DispatchStatus:
        """Reconcile an issued grant on a newly verified link, without resending the credential."""
        if type(target) is not GrantTarget or target.device != device:
            raise NodeError(Refusal.DEVICE_MISMATCH.value)
        node = await self._gateway_node(machine_id, device)
        result = await self._call_node(machine_id, node, protocol.DISPATCH_STATUS, target.to_wire())
        try:
            status = DispatchStatus.from_wire(result)
        except ContractError:
            raise NodeError(Refusal.INVALID_MESSAGE.value) from None
        if status.target != target:
            raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        return status

    async def revoke_model_grant(
        self, machine_id: str, target: GrantTarget, *, device: Device, keys: GatewayKeys | None = None
    ) -> GrantReceipt:
        """Retain a pending revocation across link loss when the issuance registry is supplied."""
        if type(target) is not GrantTarget or target.device != device or device.machine != machine_id:
            raise NodeError(Refusal.DEVICE_MISMATCH.value)
        if keys is not None:
            await asyncio.to_thread(keys.request_revoke, target)
        try:
            node = await self._gateway_node(machine_id, device)
            return await self._release_grant(node, target, keys)
        except NodeError:
            if keys is not None:
                self._sync_retry[machine_id] = (device, keys)
                self._retry_gateway_sync(device, keys)
            raise

    async def _release_grant(self, node: _Node, target: GrantTarget, keys: GatewayKeys | None) -> GrantReceipt:
        result = await self._call_node(target.device.machine, node, protocol.MODEL_GRANT_REVOKE, target.to_wire())
        try:
            receipt = GrantReceipt.from_wire(result)
            if receipt.grant_id != target.grant_id or receipt.status != "released":
                raise ContractError(Refusal.GRANT_CONFLICT)
            if keys is not None:
                await asyncio.to_thread(keys.confirm_revoke, target, receipt)
            return receipt
        except ContractError as exc:
            raise NodeError(exc.code.value) from None

    async def _send_revocations(self, node: _Node, device: Device, keys: GatewayKeys) -> None:
        for grant in await asyncio.to_thread(keys.pending_revocations, device):
            await self._release_grant(node, grant.target, keys)
        for grant in await asyncio.to_thread(keys.abandoned_installs, device):
            result = await self._call_node(device.machine, node, protocol.DISPATCH_RECONCILE, grant.target.to_wire())
            status = DispatchStatus.from_wire(result)
            if status.target != grant.target:
                raise NodeError(Refusal.DISPATCH_CONFLICT.value)
            if status != DispatchStatus(grant.target, None, "unknown", "unknown"):
                if status.task != grant.task:
                    raise NodeError(Refusal.DISPATCH_CONFLICT.value)
                if status.status != "accepted" and status.grant_status != "released":
                    raise NodeError(Refusal.GATEWAY_UNAVAILABLE.value, reason=Refusal.GATEWAY_UNAVAILABLE.value)
            await asyncio.to_thread(keys.finish_install, grant)

    async def _recover_gateway(self, machine_id: str, endpoint: ChannelEndpoint, node: _Node) -> None:
        grant, keys = endpoint.grant, endpoint.keys
        if grant is None or keys is None or endpoint.task != grant.task:
            raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        device = grant.plan.device
        if await asyncio.to_thread(keys.issued, device, grant.dispatch_id) != grant:
            raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        await self._gateway_node(machine_id, device, existing=node, managed=True)
        result = await self._call_node(machine_id, node, protocol.DISPATCH_STATUS, grant.target.to_wire())
        status = DispatchStatus.from_wire(result)
        if status.target != grant.target or status.task != endpoint.task or status.status == "unknown":
            raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        await self._send_revocations(node, device, keys)
        if endpoint._prompt_uncertain and status.status == "pending":
            result = await self._call_node(machine_id, node, protocol.DISPATCH_RECONCILE, grant.target.to_wire())
            status = DispatchStatus.from_wire(result)
            if status.target != grant.target or status.task != endpoint.task:
                raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        if endpoint._prompt_uncertain and status.status != "interrupted":
            endpoint.confirm_prompt(status)
        self.schedule_gateway_sync(device, keys)

    def _retry_gateway_sync(self, device: Device, keys: GatewayKeys, attempt: int = 0) -> None:
        if self._closing or not self._backoff_s or device in self._control_retries:
            return

        def retry() -> None:
            self._control_retries.pop(device, None)
            self.schedule_gateway_sync(device, keys, _attempt=attempt + 1)

        delay = self._backoff_s[min(attempt, len(self._backoff_s) - 1)]
        self._control_retries[device] = asyncio.get_running_loop().call_later(delay, retry)

    def schedule_gateway_sync(
        self, device: Device, keys: GatewayKeys, *, exited: ChannelEndpoint | None = None, _attempt: int = 0
    ) -> None:
        """Keep accounting off the Agent reader and inference paths."""
        if self._closing:
            return

        async def sync() -> None:
            try:
                if exited is not None and exited.grant is not None:
                    counts = (exited.received, exited.stderr_received)
                    await asyncio.to_thread(keys.note_result, exited.grant, counts=counts)
                await self.sync_model_gateway(device.machine, keys=keys, device=device)
            except Exception:
                logger.warning("Model gateway synchronization pending for {}", device.machine)
            if self._closing or not self._backoff_s:
                return
            # A failed control request can leave the link alive with no future dispatch.
            try:
                pending = await asyncio.to_thread(keys.has_pending_sync, device)
            except (OSError, sqlite3.Error, ValueError):
                pending = True
            if not pending:
                if timer := self._control_retries.pop(device, None):
                    timer.cancel()
            else:
                self._retry_gateway_sync(device, keys, _attempt)

        task = asyncio.create_task(sync(), name=f"gateway-sync-{device.machine}")
        self._sync_tasks.add(task)
        task.add_done_callback(self._sync_tasks.discard)

    async def sync_model_gateway(self, machine_id: str, *, keys: GatewayKeys, device: Device) -> UsageAck:
        """Deliver outstanding releases before replay. Never advance the Node past a committed Host cursor."""
        from raven.acp_client import remote_runs

        async with self._sync_locks.setdefault(device, asyncio.Lock()):
            try:
                node = await self._gateway_node(machine_id, device)
            except NodeError:
                if device.machine == machine_id:
                    self._sync_retry[machine_id] = (device, keys)
                raise
            self._sync_retry[machine_id] = (device, keys)
            try:
                await self._send_revocations(node, device, keys)
                await asyncio.to_thread(remote_runs.retry_deliveries, device, keys)
                results_pending = False
                for grant, after, stderr_after in await asyncio.to_thread(keys.pending_results, device):
                    try:
                        if after is None or stderr_after is None:
                            if any(channel.grant == grant for channel in node.channels.values()):
                                results_pending = True
                                continue
                            # The answer was delivered but the Host missed AGENT_EXIT. Never replay the answer.
                            query = {"grant": grant.to_wire()}
                            terminal = await self._call_node(machine_id, node, protocol.RESULT_STATUS, query)
                            after, stderr_after = terminal.get("after"), terminal.get("stderr_after")
                            if (
                                terminal.get("grant") != query["grant"]
                                or type(after) is not int
                                or type(stderr_after) is not int
                                or min(after, stderr_after) < 0
                            ):
                                raise NodeError(Refusal.INVALID_MESSAGE.value)
                            await asyncio.to_thread(keys.note_result, grant, counts=(after, stderr_after))
                        params = {"grant": grant.to_wire(), "after": after, "stderr_after": stderr_after}
                        result = await self._call_node(machine_id, node, protocol.RESULT_ACK, params)
                        if result != params:
                            raise NodeError(Refusal.INVALID_MESSAGE.value)
                        await asyncio.to_thread(keys.note_result, grant, acked=True)
                    except NodeError:
                        results_pending = True
                        logger.warning("Model gateway result acknowledgement pending for {}", machine_id)
                acknowledged = False
                while True:
                    pull = await asyncio.to_thread(keys.usage_pull, device)
                    result = await self._call_node(machine_id, node, protocol.USAGE_PULL, pull.to_wire())
                    batch = UsageBatch.from_wire(result)
                    bookings: list[tuple[UsageEvent, str, str]] = []
                    ack = await asyncio.to_thread(keys.ingest, pull, batch, bookings=bookings)
                    if bookings:
                        from raven.token_wise.usage_tracker import record_delegated_usage

                        for event, root, task_id in bookings:
                            try:
                                await record_delegated_usage(
                                    event.usage.to_wire() if event.usage else None,
                                    model=event.wire_model,
                                    root=root,
                                    task_id=task_id,
                                    counts_known=event.usage is not None,
                                    finish_reason=event.status,
                                )
                            except Exception:
                                logger.warning("Model gateway telemetry unavailable for {}", machine_id)
                    if ack.through and (batch.events or not acknowledged):
                        result = await self._call_node(machine_id, node, protocol.USAGE_ACK, ack.to_wire())
                        acknowledged = True
                        if UsageAck.from_wire(result) != ack:
                            raise ContractError()
                    if not batch.events:
                        if not results_pending:
                            self._sync_retry.pop(machine_id, None)
                        return ack
            except ContractError as exc:
                raise NodeError(exc.code.value, reason=exc.code.value) from None
            except (OSError, sqlite3.Error, OverflowError):
                raise NodeError(Refusal.GATEWAY_UNAVAILABLE.value) from None

    async def require_gateway_downgrade_ready(
        self, machine_id: str, *, keys: GatewayKeys, device: Device, config: Config
    ) -> None:
        """Fail closed before replacing a Node or using a reader without managed transport support."""
        if device.machine != machine_id or not await asyncio.to_thread(keys.paused, device):
            raise NodeError("Pause new gateway grants on this installation first.")
        async with self._grant_locks.setdefault(machine_id, asyncio.Lock()):
            await self.sync_model_gateway(machine_id, keys=keys, device=device)
            if await asyncio.to_thread(keys.pending_revocations, device) or await asyncio.to_thread(
                keys.pending_results, device
            ):
                raise NodeError("Gateway revocations or results are still pending.")
            node = await self._gateway_node(machine_id, device)
            cursor = await asyncio.to_thread(keys.usage_pull, device)
            answer = await self._call_node(machine_id, node, protocol.MODEL_DRAIN_CHECK, cursor.to_wire())
            if answer != cursor.to_wire() or not await asyncio.to_thread(keys.paused, device):
                raise NodeError("The Node has not confirmed the gateway drain.")
            if any(getattr(row, "raven_model_transport", None) == "gateway" for row in config.subagents.agents):
                raise NodeError("Explicitly migrate all gateway rows before using an older configuration reader.")

    async def _confirm_install(self, machine_id: str, grant: Grant) -> GrantReceipt:
        status = await self.dispatch_status(machine_id, grant.target, device=grant.plan.device)
        if status.grant_status == "released":
            raise NodeError(Refusal.GRANT_CLOSED.value)
        if status.grant_status != "installed" or status.status not in ("pending", "accepted"):
            raise NodeError(Refusal.GATEWAY_UNAVAILABLE.value, reason=Refusal.GATEWAY_UNAVAILABLE.value)
        if status.task != grant.task:
            raise NodeError(Refusal.DISPATCH_CONFLICT.value)
        return GrantReceipt(grant.task, grant.grant_id, grant.key_version, "installed")

    async def install_model_grant(
        self,
        machine_id: str,
        plan: RoutePlan,
        *,
        keys: GatewayKeys,
        config: Config | Callable[[], Config],
        subject: str,
        device: Device,
        workspace: str,
        dispatch_id: str,
        task: str,
        local_tools: tuple[str, ...] = (),
        new_dispatch: bool = False,
    ) -> GrantReceipt:
        """Prepare one actual dispatch after preflight. Repeated calls can only reconcile."""
        if type(plan) is not RoutePlan or plan.device != device or type(workspace) is not str:
            raise NodeError(Refusal.INVALID_MESSAGE.value)
        async with self._grant_locks.setdefault(machine_id, asyncio.Lock()):
            try:
                policy = await asyncio.to_thread(keys.select, plan, subject=subject, device=device)
                previous = await asyncio.to_thread(keys.issued, device, dispatch_id, workspace=workspace)
                grant = Grant(
                    plan,
                    dispatch_id,
                    task,
                    previous.grant_id if previous else secrets.token_urlsafe(24),
                    policy.key_id,
                    policy.key_version,
                )
                if previous is not None:
                    if new_dispatch or previous != grant:
                        raise ContractError(Refusal.DISPATCH_CONFLICT)
                    return await self._confirm_install(machine_id, grant)
                node = await self._gateway_node(machine_id, device)
                await self._send_revocations(node, device, keys)
                if not isinstance(node.client, _GatewayClient) or node.client.journal is not None:
                    raise ContractError(Refusal.OPERATION_DENIED)
                params = {"grant": grant.to_wire(), "workspace": workspace}
                if local_tools:
                    params["local_tools"] = list(local_tools)
                result = await self._call_node(machine_id, node, protocol.MODEL_GRANT_PREFLIGHT, params)
                if Grant.from_wire(result) != grant:
                    raise ContractError(Refusal.DISPATCH_CONFLICT)
                delivery = await asyncio.to_thread(
                    keys.issue,
                    plan,
                    # Read the source after selection. The issue transaction rechecks this version.
                    config=await asyncio.to_thread(config) if callable(config) else config,
                    subject=subject,
                    device=device,
                    dispatch_id=dispatch_id,
                    task=task,
                    grant_id=grant.grant_id,
                    expected=policy,
                    workspace=workspace,
                    track_install=new_dispatch,
                )
                node.calls += 1
                try:
                    return await node.client.install_grant(delivery, timeout=_CALL_TIMEOUT_S)
                except (AcpConnectionError, AcpTimeoutError):
                    pass
                finally:
                    del delivery
                    node.calls -= 1
                    node.used = time.monotonic()
                await self._lost(machine_id, node, "model gateway install outcome unknown")
                return await self._confirm_install(machine_id, grant)
            except ContractError as exc:
                raise NodeError(exc.code.value, reason=exc.code.value) from None

    async def home(self, machine_id: str) -> str:
        """The login home on ``machine_id``, as its node reported it; starts the node if none is live."""
        node = await self._acquire(machine_id)
        return node.home

    async def session_dir(self, machine_id: str, path: str) -> tuple[str, float]:
        """Make ``path`` on the machine and return it resolved there, with the machine's clock as it was made."""
        got = await self.call(machine_id, protocol.SESSION_DIR, {"path": path})
        resolved = str(got.get("path") or "")
        if not resolved.startswith("/"):
            label = (await self._acquire(machine_id)).target.label
            raise NodeError(f"the Raven node on machine {label} did not say where it made {path}")
        since = got.get("since")
        return resolved, float(since) if isinstance(since, (int, float)) else 0.0

    async def probe_machine(self, machine_id: str) -> dict[str, Any]:
        """One look at the machine: free disk, Python, shell, uv, load."""
        return await self.call(machine_id, protocol.PROBE_MACHINE, {})

    async def probe_agent(self, machine_id: str, command: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        """Whether ``command`` is on the machine, on the PATH an agent there gets (``env`` may override it)."""
        params: dict[str, Any] = {"command": command}
        if env and isinstance(env.get("PATH"), str):
            params["env"] = {"PATH": env["PATH"]}
        return await self.call(machine_id, protocol.PROBE_AGENT, params)

    async def stat(self, machine_id: str, path: str, *, roots: Sequence[str], hash: bool = False) -> dict[str, Any]:
        """What is at ``path`` on the machine: exists, kind, size, mtime, and its digest when asked."""
        return await self.call(machine_id, protocol.STAT, {"path": path, "roots": list(roots), "hash": hash})

    async def write_file(self, machine_id: str, path: str, content: str, *, roots: Sequence[str]) -> None:
        """Write ``content`` to ``path`` on the machine, whole, inside ``roots``; the directories above it are made."""
        params = {"path": path, "content": content, "roots": list(roots)}
        answer = await self.call(machine_id, protocol.WRITE, params)
        said = str(answer.get("text") or "")
        # A refusal is the tool's own sentence ("Error: ...", "Error writing file: ..."), never an exception.
        if answer.get("ok") is False or said.startswith("Error"):
            label = (await self._acquire(machine_id)).target.label
            reason = said.split(": ", 1)[1] if ": " in said else said
            raise NodeError(f"{path} could not be written on machine {label}: {reason.strip() or 'refused'}")

    async def tasks(self, machine_id: str) -> list[dict[str, Any]]:
        """Every task the machine's daemon runs or remembers: id, state, exit code, times, frames."""
        answer = await self.call(machine_id, protocol.TASK_LIST, {})
        rows = answer.get("tasks")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    async def pull_file(self, machine_id: str, remote_file: str, local: Path, *, roots: Sequence[str]) -> int:
        """Bring ``remote_file`` from the machine to ``local``, in chunks, checked whole; the bytes received.

        Written beside its destination first and moved into place only when
        the digest the node gave with the first chunk matches, so a file that
        did not arrive whole is never left looking as if it had.
        """
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_name(local.name + ".raven-part")
        hasher = hashlib.sha256()
        expected: str | None = None
        offset = 0
        try:
            with part.open("wb") as handle:
                while True:
                    params = {"path": remote_file, "offset": offset, "length": protocol.CHUNK, "roots": list(roots)}
                    got = await self.call(machine_id, protocol.PULL, params)
                    data = base64.b64decode(str(got.get("data") or ""))
                    if offset == 0 and isinstance(got.get("sha256"), str):
                        expected = got["sha256"]
                    handle.write(data)
                    hasher.update(data)
                    offset += len(data)
                    if got.get("eof") or not data:
                        break
            if expected is not None and hasher.hexdigest() != expected:
                label = (await self._acquire(machine_id)).target.label
                raise NodeError(f"{remote_file} on machine {label} did not arrive whole; what arrived was removed")
            os.replace(part, local)
        finally:
            part.unlink(missing_ok=True)
        return offset

    async def open_channel(
        self,
        machine_id: str,
        *,
        name: str,
        command: str,
        cwd: str,
        env: Mapping[str, str],
        task: str | None = None,
        grant: Grant | None = None,
        keys: GatewayKeys | None = None,
        local_tools: tuple[str, ...] = (),
    ) -> ChannelEndpoint:
        """Start ``command`` on the machine, in ``cwd`` with ``env`` over its login environment.

        The endpoint returned is what an :class:`AcpClient` runs over
        (``AcpClient.over``). ``env`` travels on the link, never on a command
        line, and the link is not journaled. ``task`` names the run on the
        machine, where its record outlives this link; one is made up from
        ``name`` when the caller has none.
        """
        if grant is not None:
            if not keys or command or env or task != grant.task or grant.plan.device.machine != machine_id:
                raise NodeError(Refusal.OPERATION_DENIED.value)
            node = await self._gateway_node(machine_id, grant.plan.device, managed=True)
        else:
            node = await self._acquire(machine_id)
        channel = node.next_channel
        node.next_channel += 1
        task = task or task_id(name)
        endpoint = ChannelEndpoint(node.client, channel, target=node.target, agent=name, task=task)
        # Registered before the launch, so a frame the agent writes at once has somewhere to go.
        node.channels[channel] = endpoint
        params = {"channel": channel, "task": task, "command": command, "cwd": cwd, "env": dict(env)}
        # The host's own switch travels with the launch: the daemon decides
        # the mirror on the machine it runs on, and it cannot read the host's
        # environment. The launch's own environment keeps its own value, which
        # the daemon reads as well.
        if grant is not None:
            endpoint.grant, endpoint.keys = grant, keys
            endpoint._grant_pool = self
            params = {
                "channel": channel,
                "task": task,
                "cwd": cwd,
                "target": grant.target.to_wire(),
                "local_tools": list(local_tools),
            }
        elif mirrors.opt_out():
            params["no_mirror"] = True
        launch = asyncio.ensure_future(self._launch_agent(machine_id, node, channel, endpoint, name, params))
        try:
            started = await asyncio.shield(launch)
        except asyncio.CancelledError:
            # The Raven node starts the agent before it answers, and a caller
            # cancelled in between never holds the endpoint that ends it: the
            # pool reads the answer and ends the agent it started, and the
            # caller returns at once, out of reach of a second cancel.
            ending = asyncio.create_task(self._end_once_launched(launch, endpoint), name=f"node-end-{task}")
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)
            raise
        if isinstance(started, dict) and isinstance(started.get("pid"), int):
            endpoint.pid = started["pid"]
        node.used = time.monotonic()
        logger.info("acp agent {!r}: started on {}", name, endpoint.describe())
        return endpoint

    @staticmethod
    async def _end_once_launched(launch: asyncio.Future[Any], endpoint: ChannelEndpoint) -> None:
        """End the agent ``launch`` started once the node has answered it; nothing for a launch it refused."""
        with contextlib.suppress(NodeError):
            await launch
            await endpoint.end()

    async def _launch_agent(
        self, machine_id: str, node: _Node, channel: int, endpoint: ChannelEndpoint, name: str, params: dict[str, Any]
    ) -> Any:
        """The Raven node's answer to ``agent/launch`` on ``channel``, or :class:`NodeError` saying why there is none."""
        label = node.target.label
        try:
            return await node.client.request(protocol.AGENT_LAUNCH, params, timeout=protocol.AGENT_LAUNCH_TIMEOUT_S)
        except AcpRemoteError as exc:
            node.channels.pop(channel, None)
            raise NodeError(self._refused_launch(node, name, exc)) from None
        except AcpTimeoutError:
            said = (
                f"the Raven node on machine {label} did not answer {protocol.AGENT_LAUNCH} "
                f"within {protocol.AGENT_LAUNCH_TIMEOUT_S:.0f}s"
            )
            await self._lost_launch(machine_id, node, channel, endpoint, said)
            raise NodeError(said) from None
        except AcpConnectionError as exc:
            said = self._ended(node.target, node.log, exc)
            await self._lost_launch(machine_id, node, channel, endpoint, said)
            raise NodeError(said) from None

    async def _lost_launch(
        self, machine_id: str, node: _Node, channel: int, endpoint: ChannelEndpoint, said: str
    ) -> None:
        """Drop a link lost under ``agent/launch`` and ensure any started agent is ended.

        The daemon may have started the agent before the link broke, so the
        caller gets :class:`NodeError` without ever holding the endpoint.
        Keeping the endpoint parked with ``end`` already wanted means the next
        link attaches to ``endpoint.task`` and cancels it if it is running (or
        learns it never started and drops it), rather than leaving an orphan on
        the machine. If another path already dropped ``node`` -- and even
        already reattached ``endpoint`` onto a replacement link -- ``end()``
        cancels it directly or queues the cancel on the parked endpoint.
        """
        node.channels.pop(channel, None)
        if not endpoint.stays and endpoint.returncode is None:
            already_parked = endpoint in self._parked.get(machine_id, ())
            current = self._nodes.get(machine_id)
            reattached = current is not None and current is not node and endpoint in current.channels.values()
            if not reattached:
                endpoint.detach(said)
                if not already_parked:
                    self._parked.setdefault(machine_id, []).append(endpoint)
            await endpoint.end()
        await self._lost(machine_id, node, said)
        if self._parked.get(machine_id):
            self._retry_later(machine_id)

    async def attach(
        self,
        machine_id: str,
        task: str,
        *,
        name: str,
        after: int = 0,
        stderr_after: int = 0,
        grant: Grant | None = None,
        keys: GatewayKeys | None = None,
    ) -> tuple[ChannelEndpoint, dict[str, Any]]:
        """``task`` on the machine, onto a channel of its link, from the frame past the ``after``-th and the
        stderr line past the ``stderr_after``-th.

        What a process that comes after the one that started the agent uses
        to pick the run up: the daemon replays the frames past the record's
        count -- the turn whole, from where its prompt went out -- and the
        agent's stderr past ``stderr_after``: from its first line for a cli
        run, whose task is the command's own and none of whose stderr this
        process has read, and from the line the run's record kept as the
        prompt went out for an acp agent, which is one task across every
        prompt its process is sent; and hands the rest over as it comes, or,
        for a task that has ended, replays its record and says so. The endpoint returned is what an
        :class:`AcpClient` runs over; the answer says the pid, the frames
        and the exit code (``None`` while the agent runs).
        """
        node = await self._acquire(machine_id)
        label = node.target.label
        channel = node.next_channel
        node.next_channel += 1
        endpoint = ChannelEndpoint(node.client, channel, target=node.target, agent=name, task=task)
        if grant is not None:
            endpoint.grant, endpoint.keys = grant, keys
            endpoint._grant_pool = self
            endpoint._prompt_uncertain = True
            await self._recover_gateway(machine_id, endpoint, node)
        endpoint.received = after
        endpoint.stderr_received = stderr_after
        node.channels[channel] = endpoint
        params: dict[str, Any] = {"channel": channel, "task": task, "after": after, "stderr_after": stderr_after}
        if grant is not None:
            params["target"] = grant.target.to_wire()
        try:
            answer = await endpoint.request_attach(node.client, params)
        except AcpRemoteError as exc:
            node.channels.pop(channel, None)
            raise NodeError(
                f"machine {label} no longer runs {name!r} (task {task}): {exc.message}", reason=_REASONS.get(exc.code)
            ) from None
        except AcpTimeoutError:
            node.channels.pop(channel, None)
            said = f"the Raven node on machine {label} did not answer {protocol.AGENT_ATTACH}"
            await self._lost(machine_id, node, said)
            raise NodeError(said) from None
        except AcpConnectionError as exc:
            node.channels.pop(channel, None)
            said = self._ended(node.target, node.log, exc)
            await self._lost(machine_id, node, said)
            raise NodeError(said) from None
        answer = answer if isinstance(answer, dict) else {}
        if isinstance(answer.get("pid"), int):
            endpoint.pid = answer["pid"]
        node.used = time.monotonic()
        logger.info(
            "acp agent {!r}: picked up on {} from frame {} and stderr line {}",
            name,
            endpoint.describe(),
            after,
            stderr_after,
        )
        return endpoint, answer

    def status(self, machine_id: str) -> MachineStatus:
        """The link's state, with no round trip: for a listing."""
        node = self._nodes.get(machine_id)
        if node is not None and node.client.alive:
            agents = len(node.channels)
            version = str(node.hello.get("version") or "")
            return MachineStatus("connected" if agents else "idle", agents=agents, version=version)
        if waiting := self._parked.get(machine_id):
            said = self._errors.get(machine_id, "").removesuffix("; reconnecting")
            return MachineStatus("lost", said, agents=len(waiting))
        if said := self._errors.get(machine_id):
            return MachineStatus("error", said)
        return MachineStatus("off")

    def waiting(self, machine_id: str) -> int:
        """How many agents wait for the machine's link to come back."""
        return len(self._parked.get(machine_id, ()))

    def live(self) -> list[str]:
        """The machines that have a node running for this process."""
        return [machine_id for machine_id, node in self._nodes.items() if node.client.alive]

    async def close(self, machine_id: str) -> None:
        self._stop_reconnect(machine_id)
        await self._drop(machine_id)

    # --- MCP lent across the link -----------------------------------------------------

    def lend(self, machine_id: str, lend: str, paths: Mapping[str, str], *, task: str) -> None:
        """The host's endpoints for dispatch ``lend`` on the machine: by server name, the socket a stream of it pumps into.

        Said before the agent is handed the bridge stanzas, so a bridge that
        opens at once finds its server. The endpoints themselves are the
        caller's (``raven.mcp.endpoint``); this is the pairing table. ``task``
        is taken from the acquired agent's endpoint, never from its bridge.
        """
        if not isinstance(task, str) or not task:
            raise ValueError("an MCP grant must name its agent task")
        self._lent.setdefault(machine_id, {})[lend] = _LentServers(task, dict(paths))

    async def unlend(self, machine_id: str, lend: str) -> None:
        """The dispatch is over: its pairing is forgotten, and the streams on it ended, the bridges told."""
        self._lent.get(machine_id, {}).pop(lend, None)
        node = self._nodes.get(machine_id)
        if node is None:
            return
        for stream in [s for s in node.streams.values() if s.lend == lend]:
            await self._end_stream(node, stream, "the dispatch ended", tell=True)

    async def bridge_argv(self, machine_id: str) -> list[str] | None:
        """What an agent on the machine runs as a stdio MCP server to reach a host endpoint; ``None`` from a node with no daemon."""
        node = await self._acquire(machine_id)
        argv = node.hello.get("bridge")
        return [str(part) for part in argv] if isinstance(argv, list) and argv else None

    async def _on_stream(self, machine_id: str, method: str, params: dict[str, Any]) -> None:
        """One ``mcp/*`` notification off the link: a stream opened, a piece of a frame, or a stream over."""
        node = self._nodes.get(machine_id)
        stream_id = params.get("stream")
        if node is None or not isinstance(stream_id, int) or isinstance(stream_id, bool):
            return
        if method == protocol.MCP_OPEN:
            await self._open_stream(node, stream_id, params)
            return
        stream = node.streams.get(stream_id)
        if stream is None:
            return
        if method == protocol.MCP_CLOSE:
            await self._end_stream(node, stream, "closed by the machine", tell=False)
            return
        text = params.get("text")
        if not isinstance(text, str):
            return
        stream.parts.append(text)
        stream.size += len(text)
        if stream.size > protocol.MCP_MAX_FRAME:
            await self._end_stream(node, stream, f"a frame exceeds {protocol.MCP_MAX_FRAME} bytes", tell=True)
            return
        if not params.get("end", True):
            return
        frame = "".join(stream.parts).encode("utf-8")
        stream.parts, stream.size = [], 0
        try:
            stream.writer.write(frame + b"\n")
            await stream.writer.drain()
        except (ConnectionError, OSError):
            await self._end_stream(node, stream, "the host's endpoint closed", tell=True)

    async def _open_stream(self, node: _Node, stream_id: int, params: dict[str, Any]) -> None:
        lend, server, task = params.get("lend"), params.get("server"), params.get("task")
        granted = self._lent.get(node.target.id, {}).get(str(lend))
        # The daemon authenticates the task; the bridge chooses lend/server.
        # Those names cannot authorize access to another task's host endpoint.
        path = granted.paths.get(str(server)) if granted is not None and granted.task == task else None
        if path is None:
            await self._refuse(node, stream_id, server, task, f"server {server!r} is not lent to that run")
            return
        try:
            reader, writer = await open_endpoint(path)
        except OSError as exc:
            await self._refuse(node, stream_id, server, task, f"the host's endpoint for {server!r} is gone: {exc}")
            return
        # An unlend or a replaced link can run while the socket is opening.
        # Never register a stream under an authorization that ended meanwhile.
        if (
            self._lent.get(node.target.id, {}).get(str(lend)) is not granted
            or self._nodes.get(node.target.id) is not node
            or not node.client.alive
        ):
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
            await self._refuse(node, stream_id, server, task, "the dispatch or link ended", expected=True)
            return
        stream = _HostStream(stream_id, str(lend), str(server), writer)
        node.streams[stream_id] = stream
        stream.pump = asyncio.create_task(self._pump_out(node, stream, reader), name=f"mcp-stream-{stream_id}")

    async def _refuse(
        self, node: _Node, stream_id: int, server: Any, task: Any, reason: str, *, expected: bool = False
    ) -> None:
        """Close a stream this host will not carry, and say why here as well as down the pipe.

        The agent's side of a refused stream is a closed pipe: an MCP client
        reads that as the server having ended, and the reason never reaches
        the person whose server it is. ``expected`` marks the refusal that is a
        normal race -- an unlend or a replaced link while the endpoint opens --
        so it is said without a warning.
        """
        log = logger.info if expected else logger.warning
        log(
            "raven node on machine {}: no stream for {!r} on task {!r}: {!r}",
            node.target.id,
            server,
            task,
            reason,
        )
        await self._tell(node, protocol.MCP_CLOSE, {"stream": stream_id, "reason": reason})

    async def _pump_out(self, node: _Node, stream: _HostStream, reader: asyncio.StreamReader) -> None:
        """Every frame the endpoint yields, out on the link in pieces; its end, or a frame too large, ends the stream."""
        reason = "the host's endpoint closed"
        try:
            async for frame in iter_raw_frames(reader, max_frame_bytes=protocol.MCP_MAX_FRAME):
                for text, end in protocol.pieces(frame):
                    await node.client.notify(protocol.MCP_FRAME, {"stream": stream.id, "text": text, "end": end})
        except ValueError as exc:
            reason = str(exc)
        except (AcpConnectionError, ConnectionError, OSError):
            # The link is gone: its streams go with it, and nothing can be told.
            node.streams.pop(stream.id, None)
            stream.writer.close()
            return
        if node.streams.get(stream.id) is stream:
            await self._end_stream(node, stream, reason, tell=True)

    async def _end_stream(self, node: _Node, stream: _HostStream, reason: str, *, tell: bool) -> None:
        node.streams.pop(stream.id, None)
        if stream.pump is not None and stream.pump is not asyncio.current_task():
            stream.pump.cancel()
        with contextlib.suppress(OSError, ConnectionError):
            stream.writer.close()
        if tell:
            await self._tell(node, protocol.MCP_CLOSE, {"stream": stream.id, "reason": reason})

    @staticmethod
    async def _tell(node: _Node, method: str, params: dict[str, Any]) -> None:
        with contextlib.suppress(AcpConnectionError, ConnectionError, OSError, ValueError):
            await node.client.notify(method, params)

    async def close_all(self) -> None:
        """Close every link. The agents on the machines run on under their daemons."""
        self._closing = True
        try:
            for timer in self._control_retries.values():
                timer.cancel()
            self._control_retries.clear()
            if self._sync_tasks:
                await asyncio.wait(self._sync_tasks, timeout=1)
            for task in self._sync_tasks:
                task.cancel()
            if self._sync_tasks:
                await asyncio.gather(*self._sync_tasks, return_exceptions=True)
            for machine_id in list(self._reconnects):
                self._stop_reconnect(machine_id)
            for machine_id in list(self._nodes):
                await self._drop(machine_id)
        finally:
            self._closing = False

    # --- the link ------------------------------------------------------------------

    async def _acquire(self, machine_id: str) -> _Node:
        await self._close_idle(keep=machine_id)
        lock = self._locks.setdefault(machine_id, asyncio.Lock())
        async with lock:
            node = self._nodes.get(machine_id)
            if node is not None and node.client.alive:
                return node
            if node is not None:
                # Gone before the heartbeat said so: its agents wait, as they
                # would have for the heartbeat, and the new link brings them.
                await self._drop(machine_id, f"the Raven node on machine {node.target.label} stopped")
            try:
                node = await self._launch(machine_id)
            except NodeError as exc:
                self._errors[machine_id] = str(exc)
                if self._parked.get(machine_id):
                    # Agents wait for this machine: the link is tried again
                    # on the backoff, as after a heartbeat loss, and not only
                    # by whatever call comes next.
                    self._errors[machine_id] = f"{exc}; reconnecting"
                    self._retry_later(machine_id)
                raise
            self._nodes[machine_id] = node
            self._errors.pop(machine_id, None)
            if pending := self._sync_retry.get(machine_id):
                self.schedule_gateway_sync(*pending)
            node.heartbeat = asyncio.create_task(self._heartbeat(machine_id, node), name=f"node-heartbeat-{machine_id}")
            if self._parked.get(machine_id) and self._reconnects.get(machine_id) is not asyncio.current_task():
                # Whichever path made this link, the agents parked for the
                # machine ride on it; a link that goes under the attach is
                # dropped again, and the call that asked for it hears why.
                await self._reattach(machine_id)
                if self._nodes.get(machine_id) is not node:
                    said = self._errors.get(machine_id, "").removesuffix("; reconnecting")
                    raise NodeError(said or f"the link to machine {node.target.label} was lost")
        return node

    def _prepare(self, machine_id: str) -> tuple[remote.Machine, Path, list[str], dict[str, str], str]:
        """The machine, its ssh log (emptied), the ssh argv, its environment and the install name. Blocking."""
        target = remote.machine(machine_id)
        install_name = bundle.install_name()
        log = remote.ssh_log_path(f"raven-node@{target.id}")
        try:
            # Emptied per launch, so a failure is read from this launch's lines.
            log.write_text("", encoding="utf-8")
        except OSError:
            pass
        # ``-I``: the login shell's PYTHONPATH or PYTHONHOME would otherwise
        # reach the node, and a shadow ``raven`` on the former answers the
        # handshake with another digest that no reinstall cures. Started from
        # the home directory, which the ssh login lands in: the node makes no
        # directory of its own.
        # ``exec``: the shell that reads the line becomes the node, so the ssh
        # session has one process at its far end and a signal to it reaches
        # the node, not a wrapper.
        # ``--attach``: the relay, which bridges this ssh to the machine's
        # daemon and starts one when none is up; the daemon, not the ssh,
        # owns the agents.
        command = (
            f"exec {remote.shell_path(node_python(target, install_name))} -I -m raven.node --attach "
            f"--dir {remote.shell_path(node_dir(target))}"
        )
        try:
            argv = remote.ssh_command(target, command, ssh_log=log)
            if self._strict_host_key:
                option = "StrictHostKeyChecking=accept-new"
                if argv.count(option) != 1:
                    raise ValueError("cannot enforce strict SSH host key verification")
                argv[argv.index(option)] = "StrictHostKeyChecking=yes"
                argv[1:1] = ["-o", "ControlPath=none"]
        except ValueError as exc:
            raise remote.RemoteMachineError(f"machine {target.label}: {exc}") from None
        # A password machine's ssh asks askpass; the environment names the
        # helper and the file, never the password (``remote.ssh_environment``).
        return target, log, argv, remote.ssh_environment(target), install_name

    async def _launch(self, machine_id: str) -> _Node:
        try:
            target, log, argv, env, install_name = await asyncio.to_thread(self._prepare, machine_id)
        except remote.RemoteMachineError as exc:
            raise NodeError(str(exc)) from None
        channels: dict[int, ChannelEndpoint] = {}
        try:
            client_type = _GatewayClient if self._strict_host_key else AcpClient
            client = await client_type.launch(
                name=f"raven-node@{target.id}",
                # The argv itself: a line would be read by this host's own
                # grammar, which is not the far shell's (a Windows host's is not).
                command=argv,
                # Fixed rather than any caller's workspace: the ssh needs none.
                cwd=str(Path.home()),
                env=env,
                on_notification=partial(self._notified, channels, machine_id),
            )
        except AcpConnectionError as exc:
            raise NodeError(f"could not start ssh to machine {target.label}: {exc}") from None
        try:
            hello = await client.request(protocol.HELLO, {"protocol": protocol.PROTOCOL}, timeout=_HELLO_TIMEOUT_S)
        except AcpConnectionError as exc:
            await client.close()
            raise NodeError(self._ended(target, log, exc, install_name)) from None
        except AcpError as exc:
            await client.close()
            reason = exc.message if isinstance(exc, AcpRemoteError) else str(exc)
            raise NodeError(
                f"the Raven node on machine {target.label} did not complete its handshake: {reason}"
            ) from None
        digest = hello.get("digest") if isinstance(hello, dict) else None
        if not isinstance(hello, dict) or hello.get("protocol") != protocol.PROTOCOL or digest != bundle.digest():
            await client.close()
            raise NodeError(
                f"the Raven node on machine {target.label} runs different code from this Raven; "
                f"update it with `{install_hint(target)}`"
            )
        node = _Node(client, target, log, hello, channels)
        remote_path.remember_home(target.id, node.home)
        return node

    async def _notified(
        self, channels: dict[int, ChannelEndpoint], machine_id: str, method: str, params: dict[str, Any]
    ) -> None:
        """One notification off the link, handed to the channel it names -- or to the stream, for ``mcp/*``."""
        if method in (protocol.MCP_OPEN, protocol.MCP_FRAME, protocol.MCP_CLOSE):
            await self._on_stream(machine_id, method, params)
            return
        channel = params.get("channel")
        endpoint = channels.get(channel) if isinstance(channel, int) and not isinstance(channel, bool) else None
        if endpoint is None:
            logger.debug("raven node: {} for channel {!r}, which is not open", method, channel)
            return
        if method == protocol.AGENT_FRAME:
            endpoint.feed_frame(params.get("line"), params.get("n"))
        elif method == protocol.AGENT_STDERR:
            endpoint.feed_stderr(params.get("text"), params.get("n"))
        elif method == protocol.AGENT_EXIT:
            channels.pop(channel, None)
            if endpoint.grant is not None:
                if endpoint.returncode is not None:
                    return
                if type(params.get("rc")) is not int or any(
                    name in params and (type(params[name]) is not int or params[name] != count)
                    for name, count in (("frames", endpoint.received), ("stderr_lines", endpoint.stderr_received))
                ):
                    endpoint.lost("Incomplete managed terminal replay")
                    return
                if endpoint.keys is not None:
                    self.schedule_gateway_sync(endpoint.grant.plan.device, endpoint.keys, exited=endpoint)
            endpoint.exited(params.get("rc"), params.get("reason"))

    async def _heartbeat(self, machine_id: str, node: _Node) -> None:
        """Ping the node until one ping goes unanswered; then the link is lost."""
        while True:
            await asyncio.sleep(self._heartbeat_s)
            try:
                await node.client.request(protocol.PING, {"t": time.time()}, timeout=self._lost_after_s)
            except AcpTimeoutError:
                said = f"machine {node.target.label} did not answer a heartbeat within {self._lost_after_s:.0f}s"
            except AcpConnectionError as exc:
                said = self._ended(node.target, node.log, exc)
            except AcpError:
                # A refusal is an answer: the node is there.
                continue
            else:
                continue
            await self._lost(machine_id, node, said)
            return

    async def _lost(self, machine_id: str, node: _Node, said: str) -> None:
        """The link to ``node`` is gone: park its agents, close it, and try again on the backoff."""
        if self._nodes.get(machine_id) is not node:
            # Already replaced or closed by another path.
            return
        logger.warning("raven node on machine {}: link lost: {}", node.target.id, said)
        self._errors[machine_id] = f"{said}; reconnecting"
        await self._drop(machine_id, said)
        self._retry_later(machine_id)

    def _retry_later(self, machine_id: str) -> None:
        """Try the link again on the backoff, unless a try is under way already or the pool is closing."""
        if not self._closing and machine_id not in self._reconnects:
            self._reconnects[machine_id] = asyncio.create_task(
                self._reconnect(machine_id), name=f"node-reconnect-{machine_id}"
            )

    async def _reconnect(self, machine_id: str) -> None:
        """Try the link again on the backoff; for as long as agents wait for it, keep trying at the last delay."""
        tried = 0
        try:
            if not self._backoff_s:
                # No backoff at all: the link is tried again by the next call only.
                self._errors[machine_id] = self._errors.get(machine_id, "").removesuffix("; reconnecting")
                return
            while True:
                delay = self._backoff_s[min(tried, len(self._backoff_s) - 1)]
                tried += 1
                await asyncio.sleep(delay)
                try:
                    await self._acquire(machine_id)
                except NodeError as exc:
                    self._errors[machine_id] = f"{exc}; reconnecting"
                else:
                    logger.info("raven node on machine {}: link restored", machine_id)
                    await self._reattach(machine_id)
                    if not self._parked.get(machine_id):
                        return
                    continue
                if tried >= len(self._backoff_s) and not self._parked.get(machine_id):
                    # Given up for now: the sentence stands until the next call tries again.
                    self._errors[machine_id] = self._errors.get(machine_id, "").removesuffix("; reconnecting")
                    return
        finally:
            self._reconnects.pop(machine_id, None)

    def _defer_recovery(self, endpoint: ChannelEndpoint) -> None:
        """Retry verification on the backoff without disrupting other channels or replaying the prompt."""
        machine_id = endpoint.target.id
        if endpoint.returncode is not None:
            return
        node = self._nodes.get(machine_id)
        if node is not None and node.channels.get(endpoint.channel) is endpoint:
            node.channels.pop(endpoint.channel)
        endpoint.detach("Managed dispatch verification pending")
        waiting = self._parked.setdefault(machine_id, [])
        if endpoint not in waiting:
            waiting.append(endpoint)
        self._retry_later(machine_id)

    async def _reattach(self, machine_id: str) -> None:
        """Every endpoint parked for the machine onto a channel of its new link, from the frame and the stderr line
        it last read.

        A link that goes while this runs -- under the attach, or under the
        replay of what an endpoint held -- parks that endpoint and every one
        not yet reached again, with everything they still hold, and the link
        is tried again: nothing that waited is dropped on the way.
        """
        node = self._nodes.get(machine_id)
        waiting = self._parked.pop(machine_id, [])
        if node is None or not node.client.alive:
            if waiting:
                self._parked[machine_id] = waiting
            return
        for i, endpoint in enumerate(waiting):
            if endpoint.returncode is not None:
                continue
            channel = node.next_channel
            node.next_channel += 1
            node.channels[channel] = endpoint
            params: dict[str, Any] = {
                "channel": channel,
                "task": endpoint.task,
                "after": endpoint.received,
                "stderr_after": endpoint.stderr_received,
            }
            try:
                if endpoint.grant is not None:
                    await self._recover_gateway(machine_id, endpoint, node)
                    params["target"] = endpoint.grant.target.to_wire()
                await endpoint.request_attach(node.client, params)
                if endpoint.returncode is None:
                    await endpoint.reattach(node.client, channel)
            except (NodeError, ContractError, OSError, sqlite3.Error, AcpRemoteError) as exc:
                node.channels.pop(channel, None)
                if self._nodes.get(machine_id) is not node:
                    # _drop already parked the current endpoint while checking the grant.
                    self._parked.setdefault(machine_id, []).extend(waiting[i + 1 :])
                    return
                if endpoint.grant is not None and _retryable_recovery(exc):
                    self._defer_recovery(endpoint)
                elif isinstance(exc, AcpRemoteError):
                    endpoint.lost(
                        f"machine {node.target.label} no longer runs {endpoint.agent!r} (task {endpoint.task}): {exc.message}"
                    )
                else:
                    endpoint.lost(f"Managed dispatch recovery refused: {exc}")
                continue
            except (AcpTimeoutError, AcpConnectionError) as exc:
                # This link is gone too: this endpoint and every one not yet
                # reached wait for the next one, with what they still hold.
                node.channels.pop(channel, None)
                said = (
                    self._ended(node.target, node.log, exc)
                    if isinstance(exc, AcpConnectionError)
                    else f"the Raven node on machine {node.target.label} did not answer {protocol.AGENT_ATTACH}"
                )
                rest = [e for e in waiting[i:] if e.returncode is None]
                for e in rest:
                    e.detach(said)
                self._parked.setdefault(machine_id, []).extend(rest)
                await self._lost(machine_id, node, said)
                return
            logger.info("acp agent {!r}: attached again on {}", endpoint.agent, endpoint.describe())

    def _stop_reconnect(self, machine_id: str) -> None:
        task = self._reconnects.pop(machine_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _refused_launch(self, node: _Node, name: str, exc: AcpRemoteError) -> str:
        if exc.code == protocol.NOT_FOUND:
            return remote.agent_missing(node.target)
        if exc.code == protocol.BUSY:
            limits = node.hello.get("limits") if isinstance(node.hello.get("limits"), dict) else {}
            limit = limits.get("agents") or protocol.MAX_AGENTS
            return f"machine {node.target.label} already runs {limit} agents; wait for one to finish"
        return f"the Raven node on machine {node.target.label} could not start {name!r}: {exc.message}"

    def _ended(
        self, target: remote.Machine, log: Path, exc: AcpConnectionError, install_name: str | None = None
    ) -> str:
        """``exc`` in one sentence: not installed, an ssh failure, or the node's own last word."""
        if exc.returncode in _MISSING_RCS:
            installed = f"Raven node {install_name}" if install_name else "this Raven's node"
            return f"{installed} is not installed on machine {target.label}; install it with `{install_hint(target)}`"
        if (said := remote.failure(target, log, exc)) is not None:
            return said
        lines = [line.strip() for line in (exc.stderr or "").splitlines() if line.strip()]
        # The node's own reason, a traceback's last line, closes its stderr.
        last = lines[-1][:200] if lines else ""
        return f"the Raven node on machine {target.label} stopped" + (f": {last}" if last else "")

    async def _drop(self, machine_id: str, reason: str | None = None) -> None:
        """Forget the link and close it.

        With a ``reason`` the link was lost: its agents are parked to wait for
        the next one. Without, it was closed on purpose, and the agents on it
        are told so; they run on under the machine's daemon, which a later
        link can list (``tasks``).
        """
        node = self._nodes.pop(machine_id, None)
        if node is None:
            return
        if node.heartbeat is not None and node.heartbeat is not asyncio.current_task():
            node.heartbeat.cancel()
        for endpoint in list(node.channels.values()):
            if reason is None:
                endpoint.lost(f"the link to machine {node.target.label} was closed")
            else:
                endpoint.detach(reason)
                self._parked.setdefault(machine_id, []).append(endpoint)
        node.channels.clear()
        # The streams go with the link: the daemon hangs the bridges up on
        # its side, and the endpoints here see their connections end.
        for stream in list(node.streams.values()):
            await self._end_stream(node, stream, "the link ended", tell=False)
        await node.client.close()

    async def _close_idle(self, *, keep: str) -> None:
        """Close the links to other machines that nothing uses: no agent on them, no call on its way to them."""
        now = time.monotonic()
        for machine_id, node in list(self._nodes.items()):
            idle = not node.channels and not node.calls and now - node.used > self._idle_close_s
            if machine_id != keep and idle:
                await self._drop(machine_id)


_POOL: NodePool | None = None
_GATEWAY_POOL: NodePool | None = None


def get_gateway_pool() -> NodePool:
    """Keep authenticated gateway connections separate from first-contact links."""
    global _GATEWAY_POOL
    if _GATEWAY_POOL is None:
        _GATEWAY_POOL = NodePool(strict_host_key=True)
    return _GATEWAY_POOL


def get_node_pool() -> NodePool:
    """The process-wide pool."""
    global _POOL
    if _POOL is None:
        _POOL = NodePool()
    return _POOL


async def close_node_pool() -> None:
    """Close every node this process started, and forget the pool."""
    global _POOL, _GATEWAY_POOL
    pools = (_POOL, _GATEWAY_POOL)
    _POOL = _GATEWAY_POOL = None
    await asyncio.gather(*(pool.close_all() for pool in pools if pool is not None))


__all__ = [
    "DEFAULT_NODE_DIR",
    "HEARTBEAT_LOST_S",
    "HEARTBEAT_S",
    "IDLE_CLOSE_S",
    "LOST_RC",
    "RECONNECT_BACKOFF_S",
    "ChannelEndpoint",
    "MachineStatus",
    "NodeError",
    "NodePool",
    "close_node_pool",
    "get_gateway_pool",
    "get_node_pool",
    "install_hint",
    "node_dir",
    "node_python",
]
