"""One ACP connection: a child process, a read loop, and request correlation.

A connection is not a task. The agent's server is launched once and many tasks
run as ``session/prompt`` requests on it, which is the whole difference from the
cli transport (one process per task). Everything about keeping that process alive
lives here; deciding when to have one lives in the pool.

On POSIX, an agent has its own session, with pgid captured at spawn and
``killpg`` on teardown. On Windows, a gated launcher joins a kill-on-close
Job Object before starting the agent, so the whole tree ends even if the host
dies before teardown. Endpoints supplied without a job retain the
``taskkill /T`` fallback. An ACP server's workers would otherwise survive ``proc.kill()``.

What a connection runs over is an :class:`Endpoint`: the child's pipes and
process group for an agent on this computer (:class:`_ProcessEndpoint`), or one
channel of a machine's Raven node for an agent there
(:class:`raven.node.client.ChannelEndpoint`). Everything above the endpoint --
request correlation, the read loops, cancellation, the journal -- is the same
code either way.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Any, Protocol

from loguru import logger

from raven.acp_client import leftovers, npx_fetch, protocol, windows
from raven.acp_client.journal import FrameJournal, redact_acp_frame
from raven.acp_client.protocol import (
    CANCEL_REQUEST_METHOD,
    AcpConnectionError,
    AcpError,
    AcpProtocolError,
    AcpRemoteError,
    AcpTimeoutError,
)
from raven.utils import mirrors
from raven.utils.commands import command_argv

_STDERR_LINES = 200

# How many refused requests a connection remembers. Only the ones from the
# caller's own turn are ever read, so this is a bound rather than a budget.
_REFUSAL_MEMORY = 64
_STDERR_LINE_CAP = 500

# Line budget for both child pipes. asyncio's default is 64 KiB, which is 128x
# smaller than the 8 MiB frame the ACP stdio protocol lets an agent
# send: a single frame past 64 KiB made `readline` raise and took the read loop
# down with it, and on stderr the same raise stopped the drain and deadlocked the
# child. Matched to that cap so the transport can carry what the protocol allows.
_READER_LIMIT = 8 * 1024 * 1024

_TEARDOWN_DRAIN_S = 1.0
"""How long ``close`` waits out the tasks it just cancelled.

The SIGKILL has already gone out by the time this budget starts, so what is
being waited on is only the unwind: a handler that ignores its cancellation
(one parked on the elicitation broker) would otherwise hold the close, and the
process exit behind it, for as long as its own request runs.
"""

_TEARDOWN_REAP_S = 1.0
"""How long ``close`` waits to reap a child it has already SIGKILLed.

Short because the reap is the one part of the teardown with nothing riding on
it here: the signal is delivered synchronously above, and a caller that is
exiting hands any child it did not collect to init regardless. Measured: an
``openclaw acp`` bridge takes longer than this to be collected and is gone
moments later anyway.
"""

_TEARDOWN_TASKKILL_S = 5.0
"""How long ``close`` waits for ``taskkill`` where there is no ``killpg``.

A bound rather than an estimate: the walk returns well inside a second, and
``close`` has to finish whatever ``taskkill`` does.
"""

_TEARDOWN_GRACE_S = 1.0
"""How long a local agent is given, once its stdin closes, to end on its own before its process tree is.

What an agent that holds work outside its own process -- a turn on a host it is a client of --
needs to call that work off before it goes. One that exits at once costs nothing: the wait
ends when the agent does.
"""

_TEARDOWN_GRACE_MAX_S = 5.0
"""The most grace an agent can ask for (``SHUTDOWN_GRACE_META``).

Callers bound a whole close at ten seconds (the pool's drop, the probe's
handshake), and the drain and the reap after the grace take up to two more.
"""

_GRACE_POLL_S = 0.02


def _kill_group(pgid: int) -> None:
    """End a process group, if it is still there to end."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def _end(pgid: int, proc: Any) -> None:
    """End the server and what it started: the process group where there is one, else the tree by pid.

    Windows ignores ``start_new_session`` and has no ``os.killpg``, which
    raised here before any of the teardown ran. ``taskkill /T /F`` walks the
    launcher's children, which a bare ``Process.kill`` does not reach (the
    same split as ``raven.ops.transport._kill_process_tree``). It runs only
    while the launcher is alive: once it has exited, its pid may already
    name another process. A process already gone is not an error on either
    path.
    """
    if hasattr(os, "killpg"):
        _kill_group(pgid)
        return
    taskkill = shutil.which("taskkill")
    if taskkill and proc.returncode is None:
        try:
            await asyncio.to_thread(
                subprocess.run,
                [taskkill, "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_TEARDOWN_TASKKILL_S,
                check=False,
            )
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


#: What LiteLLM reads from the environment at call time beside the key and base
#: a provider passes explicitly: other endpoints and API versions, cloud
#: credentials, proxies and CA bundles. A relayed call is made in the host, with
#: the host's environment, so an agent configured with its own value for one of
#: these is launched without the relay and makes its calls itself.
_LLM_ENV_SUFFIXES = ("_API_BASE", "_BASE_URL", "_API_VERSION")
_LLM_ENV_PREFIXES = ("AWS_", "AZURE_", "VERTEX", "LITELLM_")
_LLM_ENV_NAMES = frozenset(
    {
        "GOOGLE_APPLICATION_CREDENTIALS",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    }
)


def _own_llm_env(agent_env: dict[str, str]) -> list[str]:
    """The variables LiteLLM would read that this agent's own config sets differently from the host.

    Only the agent's configured map: the login shell's environment differs from a
    host's in ways nobody chose for one agent (a proxy list's casing), and
    reading those would turn the relay off for every agent.
    """
    own = []
    for key, value in agent_env.items():
        upper = key.upper()
        if upper.startswith("RAVEN_"):
            continue
        if upper in _LLM_ENV_NAMES or upper.endswith(_LLM_ENV_SUFFIXES) or upper.startswith(_LLM_ENV_PREFIXES):
            if os.environ.get(key) != value:
                own.append(key)
    return sorted(own)


async def _share_with_raven_agent(
    name: str,
    argv: list[str],
    env: dict[str, str],
    cwd: str | None,
    base_env: dict[str, str],
    agent_env: dict[str, str] | None = None,
) -> Any:
    """What this host shares with a Raven agent it launches: its model calls, and its loaded code.

    Returns the environment to launch with -- the relay's address added when
    the host's ``subagents.runtime.llmRelay`` is on -- or, when the fork
    template started the agent, the endpoint it is already running behind.
    Anything that is not a Raven agent on this interpreter is returned its
    environment unchanged, and every failure here falls back to that.
    """
    from raven.acp_client import fork_template, leftovers
    from raven.agent.subagent.backends.env import host_identity_env
    from raven.agent.subagent.role import subagent_role_env
    from raven.config.live import default_live, subagent_runtime

    if not fork_template.raven_agent_argv(argv):
        return env
    runtime = subagent_runtime(default_live())
    relayed = False
    own = _own_llm_env(agent_env or {})
    if runtime.llm_relay and own:
        logger.info("acp agent {!r}: its own {} would not reach relayed calls; it makes them itself", name, own)
    elif runtime.llm_relay:
        from raven.providers.relay_server import relay_env

        try:
            env = {**env, **(await relay_env())}
            relayed = True
        except Exception as exc:  # noqa: BLE001 - the agent loads LiteLLM itself, as before
            logger.warning("acp agent {!r}: no llm relay for it: {}", name, exc)
    if runtime.fork_template:
        template_env = {**base_env, **host_identity_env(), **subagent_role_env(), **leftovers.launch_env()}
        endpoint = await fork_template.fork_launch(
            argv, env, cwd, base_env=template_env, skip=("litellm",) if relayed else ()
        )
        if endpoint is not None:
            return endpoint
    return env


def _retrieved(task: asyncio.Task) -> None:
    """Read the outcome of a task nobody waits on, so a failure is not reported as never retrieved."""
    if not task.cancelled():
        task.exception()


class Endpoint(Protocol):
    """What a connection runs over: where its frames go and come from, and how it ends.

    ``returncode`` is ``None`` while the far side runs. ``ended`` is the
    endpoint's own sentence for how it ended, when it has a better one than
    an exit code (a link to a machine that went); ``None`` otherwise.
    """

    pid: int | None

    @property
    def returncode(self) -> int | None: ...

    def describe(self) -> str: ...

    async def write(self, data: bytes) -> None: ...

    async def readline(self) -> bytes: ...

    async def readerr(self) -> bytes: ...

    async def end(self) -> None: ...

    async def wait(self) -> int | None: ...

    def ended(self) -> str | None: ...

    def release(self) -> None: ...


class _ProcessEndpoint:
    """A local child's pipes and lifetime, owned by a process group or Windows job."""

    def __init__(self, proc: asyncio.subprocess.Process, pgid: int, job: windows.JobObject | None = None) -> None:
        self.proc = proc
        self._job = job
        self.grace: float | None = None
        """The grace ``end`` gives the agent, when its handshake asked for one; else ``_TEARDOWN_GRACE_S``."""
        # Captured at spawn by the caller, not re-derived here: with
        # start_new_session the launcher's pid doubles as the group's pgid, and
        # once the launcher exits its pid can be recycled onto an unrelated
        # process.
        self._pgid = pgid

    @property
    def pid(self) -> int | None:
        return self.proc.pid

    @property
    def returncode(self) -> int | None:
        return self.proc.returncode

    def describe(self) -> str:
        return f"pid {self.proc.pid}"

    async def write(self, data: bytes) -> None:
        stdin = self.proc.stdin
        if stdin is None or stdin.is_closing():
            raise BrokenPipeError("stdin is closed")
        stdin.write(data)
        await stdin.drain()

    async def readline(self) -> bytes:
        if self.proc.stdout is None:  # pragma: no cover - PIPE is always requested
            return b""
        return await self.proc.stdout.readline()

    async def readerr(self) -> bytes:
        if self.proc.stderr is None:  # pragma: no cover - PIPE is always requested
            return b""
        return await self.proc.stderr.readline()

    async def end(self) -> None:
        try:
            # PID-only cleanup needs a live launcher for taskkill to walk its children.
            owns_tree = self._job is not None or hasattr(os, "killpg")
            if owns_tree and self.proc.returncode is None and self.proc.stdin is not None:
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass
                else:
                    await self._exited_within(_TEARDOWN_GRACE_S if self.grace is None else self.grace)
        finally:
            if self._job is not None:
                self._job.close()
            else:
                await _end(self._pgid, self.proc)

    async def _exited_within(self, grace: float) -> None:
        """Wait up to ``grace`` for the agent itself to exit.

        Polled rather than awaited: ``Process.wait`` settles only once every pipe
        has closed as well, so a descendant that inherited the agent's stdout
        would hold the wait to its end after the agent was long gone.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace
        while self.proc.returncode is None and loop.time() < deadline:
            await asyncio.sleep(_GRACE_POLL_S)

    async def wait(self) -> int | None:
        return await self.proc.wait()

    def ended(self) -> str | None:
        return None

    def end_now(self) -> bool:
        """End the group this endpoint launched, from a thread without its loop."""
        return leftovers.end_group(self._pgid)

    def release(self) -> None:
        """Close the subprocess transport while there is still a loop to close it on.

        ``asyncio.subprocess.Process`` holds its transport until the child is
        reaped, and an unreaped one is left to ``__del__`` -- which runs at
        interpreter shutdown, calls ``call_soon`` on a closed loop, and prints a
        ``RuntimeError`` traceback the user can do nothing about. Closing it
        here is the only point at which that is still a no-op.
        """
        if self._job is not None:
            self._job.close()
        transport = getattr(self.proc, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception as exc:  # noqa: BLE001 - teardown must not raise
                logger.debug("acp endpoint pid {}: releasing the transport failed: {}", self.proc.pid, exc)
        # The group was ended first; its launch record (``leftovers``) goes with it.
        leftovers.forget(self._pgid)


_CANCEL_SETTLE_S = 5.0
"""How long a cancelled turn is given to settle with ``stopReason: cancelled``.

A ceiling, not an expectation. The agent's obligation on ``session/cancel`` is
to stop model requests and abort tool calls "as soon as possible" -- the same
class of work raven's own process-group kill finishes in milliseconds.
Exceeding it is a handled state (the caller unbinds the session instead of
prompting it again), which is what lets the bound stay short.

Measured mid-tool-call, three runs each, all settling with ``cancelled``:
claude-agent-acp@0.66.0 at 0.007s / 0.017s / 0.018s, codex-acp@1.1.14 at
0.089s / 0.144s / 17.060s. The budget deliberately does not stretch to that
last one: it is a lone spike beside two sub-200ms runs on the same adapter,
and widening the bound to cover it would put every interactive stop behind a
half-minute wait to spare one session a quarantine that costs it only a fresh
session id.
"""

_DRAINING = False


def begin_drain() -> None:
    """Stop waiting for cancelled turns to settle: the process is going away.

    The pool teardown that follows kills every server, so the wait buys nothing
    there. The notification is still sent, so an adapter that persists session
    state can record the turn as cancelled rather than have it truncated.

    Process-global because asyncio delivers cancellation as a bare
    ``CancelledError`` into the target task: the canceller cannot hand an
    argument or a contextvar to the code that handles it.
    """
    global _DRAINING
    _DRAINING = True


def end_drain() -> None:
    """Leave drain mode. Called by ``close_pool``, which ends the teardown."""
    global _DRAINING
    _DRAINING = False


def is_draining() -> bool:
    """Whether cancelled turns are currently abandoned rather than awaited."""
    return _DRAINING


UNHANDLED: Any = object()
"""A request handler's way of saying "not mine", answered as ``method not found``.

A sentinel rather than a raise, so a handler that covers one method does not have
to reach the blanket ``except`` below -- which logs a traceback and would report
every unimplemented method as a handler crash."""

RequestHandler = Callable[[str, dict[str, Any]], Awaitable[Any]]
"""Answers an agent-initiated request. Returns the JSON-RPC result, ``UNHANDLED``,
or raises to turn into an error response."""

NotificationHandler = Callable[[str, dict[str, Any]], Awaitable[None]]


def _indexable(request_id: Any) -> bool:
    """Whether a peer's request id can be used as a dict key.

    The schema's `RequestId` is null, an integer or a string, all of which a dict
    can hold, so no conforming peer fails this. It is checked because the peer is
    a third-party binary and the rest of this loop is deliberately built to
    survive whatever one emits: an unhashable id raises `TypeError` from the
    index, `_read_stdout` answers that by leaving its loop, and its `finally`
    then fails every request in flight -- ending the connection mid-turn over a
    notification that should have cost nothing. `_resolve` guards its own id for
    the same reason.
    """
    return request_id is None or isinstance(request_id, (str, int))


class AcpClient:
    """A live JSON-RPC connection to one ACP agent process."""

    def __init__(
        self,
        *,
        name: str,
        endpoint: Endpoint | None = None,
        proc: asyncio.subprocess.Process | None = None,
        pgid: int | None = None,
        on_request: RequestHandler | None = None,
        on_notification: NotificationHandler | None = None,
        journal: FrameJournal | None = None,
    ) -> None:
        self.name = name
        self.session_identity: tuple[str, str, str] | None = None
        """The pool slot this connection fills, as ``(agent name, binding, loop)``, or ``None`` unpooled.

        Set by the pool. It names the process line a session lives on rather than
        this one process: an agent the pool closes while idle is relaunched into
        the same slot and reloads the sessions it held, so what this host
        recorded about those sessions is kept under the slot, not the client.
        The loop is part of it because a slot belongs to one process: two loops
        hold two processes of the same agent and binding, each numbering its
        own sessions."""
        if endpoint is None:
            if proc is None:
                raise ValueError(f"acp agent {name!r}: a connection needs an endpoint or a process")
            endpoint = _ProcessEndpoint(proc, proc.pid if pgid is None else pgid)
        self._endpoint: Endpoint = endpoint
        self._on_request = on_request
        self._on_notification = on_notification
        # Every frame both ways, on disk, for the life of this connection. Held
        # here rather than in the pool because the frames are only visible from
        # inside the send path and the read loop.
        self._journal = journal
        # Which session each outbound request belongs to, so the response -- which
        # carries an id and nothing else -- can be attributed in the journal.
        # Read by the read loop before the awaiting task clears the entry.
        self._request_sessions: dict[int, str | None] = {}
        self._request_answered: dict[int, Callable[[], None]] = {}
        # Keep the method for each outbound request so the client can identify
        # unanswered prompts when deciding whether to keep a quiet connection.
        self._request_methods: dict[int, str] = {}
        # Agent-initiated requests raven had no answer for. Kept because the
        # refusal is invisible from the caller's side: the agent asks, gets
        # "method not found", and whatever it does next usually arrives as a
        # turn with no content and nothing on stderr saying why.
        self._refused: deque[tuple[str | None, str]] = deque(maxlen=_REFUSAL_MEMORY)
        self._refused_seen = 0
        self._refused_logged: set[str] = set()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        # Launch counts as activity: a fresh connection has said nothing yet
        # and must not read as stale before its first frame.
        self._last_frame_at = time.monotonic()
        self._session_last_activity: dict[str, float] = {}
        self._session_activity_wake: dict[str, asyncio.Future[None]] = {}
        self._session_open_tools: dict[str, set[str]] = {}
        self._session_answering: dict[str, int] = {}
        self._unsettled_cancels: set[str] = set()
        self._stderr: deque[str] = deque(maxlen=_STDERR_LINES)
        self._closed = False
        # What the agent's last `initialize` answer asked for under SHUTDOWN_GRACE_META.
        self._asked_grace: float | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        # Answering runs off the read loop: a handler may block on a human
        # (elicitation), and awaiting it here stops every other session on this
        # connection. Requests carry their own id and are independent, so
        # answering out of arrival order is sound.
        self._answer_tasks: set[asyncio.Task] = set()
        # The same tasks, by the agent's request id, so a ``$/cancel_request``
        # can find the one answer it retracts. A set cannot answer that.
        self._answering: dict[Any, asyncio.Task] = {}

    # ---- lifecycle -------------------------------------------------------

    @classmethod
    async def launch(
        cls,
        *,
        name: str,
        command: str | Sequence[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        on_request: RequestHandler | None = None,
        on_notification: NotificationHandler | None = None,
        journal: FrameJournal | None = None,
    ) -> "AcpClient":
        """Start the agent's ACP server on this computer and begin reading it.

        ``command`` is the line a config stores, split the way this host reads
        a line, or an argv a caller split already, taken as it is: a word of
        it that is a command for another machine keeps that machine's
        quoting, which this host's grammar would read apart (a Windows host's
        parser made twelve words of a node's one remote-command word while it
        went as a line).

        Raises :class:`AcpConnectionError` if the process cannot be started; a
        server that starts but never speaks is a per-request timeout, not a
        launch failure, because the two need different operator action.

        An ``npx`` launch first has npx fetch the package it names
        (:func:`npx_fetch.ensure_fetched`), so a caller's handshake budget starts
        once the agent itself does; a fetch npm refuses raises here, in npm's words.
        """
        # Imported here rather than at module level: backends/__init__ pulls in
        # the acp backend, which pulls in this module, so a module-level import
        # back into that package would close the cycle at init time.
        from raven.agent.subagent.backends.env import host_identity_env, login_shell_env, resolve_program
        from raven.agent.subagent.role import subagent_role_env

        if isinstance(command, str):
            try:
                argv = command_argv(command)
            except ValueError as exc:
                raise AcpConnectionError(f"acp agent {name!r}: command cannot be parsed: {exc}") from exc
        else:
            argv = [str(word) for word in command]
        if not argv:
            raise AcpConnectionError(f"acp agent {name!r}: command is empty")

        # Before this launch starts its agent: a dead host's leftover of the same kind
        # may still hold what the new one needs, such as a lock or a port.
        await leftovers.sweep_before_first_launch()

        # The capture shells out and can block for real seconds on a slow
        # profile (nvm/conda init); to_thread keeps that off the event loop.
        # These agents need the login shell's PATH, not raven's -- the same
        # reason the cli transport does it.
        base_env = await asyncio.to_thread(login_shell_env)
        # A ``uvx`` or ``npx`` launch fetches the agent on first run, so a
        # registry that cannot be reached is a launch that never starts. Asked
        # here rather than before the pool: the pool keys on the launch as
        # configured, and a verdict that flips must not restart the agents
        # already running. Asked before the fetch below, for the npx case:
        # that fetch goes to the default registry, the very one this decides
        # about, and would fail before this could answer.
        argv = await mirrors.package_launch_async(argv, {**base_env, **(env or {})}, cwd)
        # The fetch holds what npx would fetch, so that the handshake is not
        # cut off by a download. It is given the answer above: an npx launch
        # the mirror took over is started from what the mirror installed, and
        # there is nothing left for npx to fetch.
        await npx_fetch.ensure_fetched(name, argv, env=env, cwd=cwd)
        # The role goes on before the caller's own map, so a config ``env`` entry
        # is the way to hand one agent back its full registry. The mark goes on
        # last, so no entry can make an agent pass for another host's.
        child_env = {**base_env, **host_identity_env(), **subagent_role_env(), **(env or {}), **leftovers.launch_env()}
        # An acp server's argv is its configuration -- its turns travel over
        # stdio -- so a batch file may stand in for the program here.
        argv = resolve_program(argv, child_env, batch_files=True)
        # The agent's own argv, for what this logs and reports: the spawned one
        # may lead with the wrapper that ties the agent to this host.
        program_argv = argv
        shared = await _share_with_raven_agent(name, argv, child_env, cwd, base_env, env or {})
        if isinstance(shared, dict):
            child_env = shared
        else:
            client = cls(
                name=name, endpoint=shared, on_request=on_request, on_notification=on_notification, journal=journal
            )
            client._start_loops()
            logger.info("acp agent {!r}: forked {} from the template (pid {})", name, program_argv[:2], shared.pid)
            return client
        argv = leftovers.bind_to_host(argv, child_env, cwd)
        job = None
        try:
            spawn_options = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "cwd": cwd,
                "env": child_env,
                "start_new_session": True,
                "limit": _READER_LIMIT,
            }
            if sys.platform == "win32":
                proc, job = await windows.launch(argv, **spawn_options)
            else:
                proc = await asyncio.create_subprocess_exec(*argv, **spawn_options)
        except (OSError, ValueError) as exc:
            raise AcpConnectionError(f"acp agent {name!r}: cannot start {program_argv[0]!r}: {exc}") from exc
        leftovers.record(proc.pid, name)

        client = cls(
            name=name,
            endpoint=_ProcessEndpoint(proc, proc.pid, job),
            on_request=on_request,
            on_notification=on_notification,
            journal=journal,
        )
        client._start_loops()
        logger.info("acp agent {!r}: started {} (pid {})", name, program_argv[:1], proc.pid)
        return client

    @classmethod
    def over(
        cls,
        endpoint: Endpoint,
        *,
        name: str,
        on_request: RequestHandler | None = None,
        on_notification: NotificationHandler | None = None,
        journal: FrameJournal | None = None,
    ) -> "AcpClient":
        """A connection over an endpoint somebody else opened: an agent a machine's Raven node started.

        The agent is already running where the endpoint leads; this only
        begins reading it. Closing the client ends the agent through the
        endpoint, as it kills a child process it launched itself.
        """
        client = cls(
            name=name, endpoint=endpoint, on_request=on_request, on_notification=on_notification, journal=journal
        )
        client._start_loops()
        logger.info("acp agent {!r}: started on {}", name, endpoint.describe())
        return client

    @property
    def _proc(self) -> Any:
        """The child process of an agent on this computer; ``None`` for one reached through a node."""
        return getattr(self._endpoint, "proc", None)

    def _start_loops(self) -> None:
        self._reader_task = asyncio.create_task(self._read_stdout(), name=f"acp-read-{self.name}")
        self._stderr_task = asyncio.create_task(self._read_stderr(), name=f"acp-err-{self.name}")

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def alive(self) -> bool:
        """Whether this connection can still answer a request.

        The read loop is part of the check, not just the process: an agent whose
        stdout has closed can linger as a live pid (an ``npx`` wrapper waiting on
        a dead child does), and a connection nobody is reading answers nothing.
        Without this the pool would hand that connection out forever, failing
        every task in milliseconds while the process table says all is well.
        """
        if self._closed or self._endpoint.returncode is not None:
            return False
        return self._reader_task is None or not self._reader_task.done()

    async def close(self) -> None:
        """End the agent's process tree and stop reading. Idempotent.

        Bounded from the inside, not by its caller: a ``close`` cancelled from
        outside stops before releasing the subprocess transport, whose
        ``__del__`` then runs after the loop is closed and prints
        ``RuntimeError: Event loop is closed`` over whatever the user is looking
        at. So the waits below give up on their own, and a close cancelled
        while the agent is given its grace (``_TEARDOWN_GRACE_S``) still lets
        go of everything it held before the cancellation goes on: the tree is
        ended by then either way, and a retry would find the client closed.

        A close that is cancelled part-way leaves its launch record on disk, which
        is harmless: the group it names was killed first, and the first sweep after
        this host exits drops the file.
        """
        if self._closed:
            return
        self._mark_unsettled_prompts()
        self._closed = True
        if hasattr(self._endpoint, "grace"):
            self._endpoint.grace = self._granted_grace()
        try:
            await self._endpoint.end()
        except asyncio.CancelledError:
            for task in self._stop_tasks():
                task.add_done_callback(_retrieved)
            self._let_go()
            raise
        except Exception as exc:
            # Teardown failing must not skip the cleanup below: pending waiters still fail.
            logger.warning("acp agent {!r}: ending the connection failed: {}", self.name, exc)
        pending_tasks = self._stop_tasks()
        # Awaited, not just cancelled: an un-awaited cancelled task logs a
        # "Task exception was never retrieved" warning on some paths, and the
        # child must be reaped here rather than left as a zombie.
        if pending_tasks:
            done, _ = await asyncio.wait(pending_tasks, timeout=_TEARDOWN_DRAIN_S)
            for task in done:
                if not task.cancelled():
                    task.exception()
        if self._endpoint.returncode is None:
            try:
                await asyncio.wait_for(self._endpoint.wait(), timeout=_TEARDOWN_REAP_S)
            except (asyncio.TimeoutError, ProcessLookupError):
                logger.debug(
                    "acp agent {!r}: not reaped within {}s of being ended; abandoning the wait",
                    self.name,
                    _TEARDOWN_REAP_S,
                )
        self._let_go()

    def abort(self) -> None:
        """End the agent's process tree now, without this connection's loop.

        For a connection whose loop has gone. ``close`` waits on this
        connection's own tasks and on the child's exit, and both belong to a
        loop that is no longer there to answer them -- waiting on them from
        another loop is the cross-loop wait this connection cannot survive.
        The tree is ended here instead, and the reader tasks are left to
        whatever ends them.

        Not a substitute for ``close`` where a loop is still running: it takes
        the agent's grace away, and a turn in flight loses its answer.

        The group is ended only while it is still the group this host
        launched: a number that has gone to another process is left alone,
        the same care the launch-record sweep takes. On Windows the tree ends
        with the job object this connection holds, which is kill-on-close.
        Each endpoint ends its own way: a local child through its launch
        record, a forked child by the group it leads, and a remote agent by
        asking its node over the link, which belongs to a loop of its own.
        """
        endpoint = self._endpoint
        self._mark_unsettled_prompts()
        self._closed = True
        try:
            end_now = getattr(endpoint, "end_now", None)
            if callable(end_now):
                end_now()
            else:
                pgid = getattr(endpoint, "_pgid", None)
                if pgid is not None:
                    leftovers.end_group(pgid)
        except Exception as exc:  # noqa: BLE001 - a check this connection cannot make must not escape
            logger.debug("acp agent {!r}: ending its process failed: {}", self.name, exc)
        try:
            self._let_go()
        except Exception as exc:  # noqa: BLE001 - a teardown that cannot finish must not raise here
            logger.debug("acp agent {!r}: releasing after an abort failed: {}", self.name, exc)

    def _heard_initialize(self, result: Any) -> None:
        caps = result.get("agentCapabilities") if isinstance(result, dict) else None
        meta = caps.get("_meta") if isinstance(caps, dict) else None
        asked = meta.get(protocol.SHUTDOWN_GRACE_META) if isinstance(meta, dict) else None
        self._asked_grace = float(asked) if isinstance(asked, (int, float)) and not isinstance(asked, bool) else None

    def _granted_grace(self) -> float:
        if self._asked_grace is None:
            return _TEARDOWN_GRACE_S
        return max(_TEARDOWN_GRACE_S, min(self._asked_grace, _TEARDOWN_GRACE_MAX_S))

    def _stop_tasks(self) -> list[asyncio.Task]:
        """Cancel the read loops and every answer in progress; the tasks, to wait out."""
        tasks = [t for t in (self._reader_task, self._stderr_task) if t is not None]
        tasks.extend(self._answer_tasks)
        for task in tasks:
            task.cancel()
        return tasks

    def _let_go(self) -> None:
        self._endpoint.release()
        self._fail_pending(AcpConnectionError(f"acp agent {self.name!r}: connection closed"))
        # Last, so the frames the teardown itself produced are in the file.
        if self._journal is not None:
            self._journal.close()

    async def __aenter__(self) -> "AcpClient":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    # ---- diagnostics -----------------------------------------------------

    @property
    def refusal_count(self) -> int:
        """How many agent-initiated requests this connection has refused, ever.

        A count rather than a set, because the caller wants the ones that
        happened during *its* turn: a connection is process-wide and an adapter
        that asks for approval asks on every tool-using turn, so a set-difference
        would name the cause once and never again.
        """
        return self._refused_seen

    def refusals_since(self, count: int, *, session_id: str | None = None) -> list[str]:
        """The methods refused after the caller's ``refusal_count`` reading.

        Filtered to one session when asked, because a connection is shared: two
        turns run concurrently on different session ids, and a refusal in one
        would otherwise be reported to both -- pointing the operator at
        approvals for a turn that never asked for anything. A refusal that
        carries no session is connection-level and reaches every turn.
        """
        fresh = max(0, self._refused_seen - max(0, count))
        recent = list(self._refused)[-fresh:] if fresh else []
        return [m for sid, m in recent if session_id is None or sid in (None, session_id)]

    @property
    def journal(self) -> FrameJournal | None:
        """This connection's wire log, if one is being kept."""
        return self._journal

    def _frame_session(self, frame: dict[str, Any]) -> str | None:
        """Which session a frame belongs to, where the wire says.

        A request or notification names it in ``params``; a response carries an
        id and nothing else, so it is attributed through the request it answers.
        Connection-level frames -- ``initialize`` and its answer -- belong to no
        session and are recorded without one.
        """
        params = frame.get("params")
        if isinstance(params, dict) and isinstance(params.get("sessionId"), str):
            return params["sessionId"]
        if "method" not in frame and isinstance(frame.get("id"), int):
            return self._request_sessions.get(frame["id"])
        return None

    def stderr_tail(self, max_chars: int = 2000) -> str:
        """The most recent stderr, newest last, clamped.

        Kept because an ACP agent can report a fatal condition *only* here while
        the protocol still reports success: measured on ``hermes acp``, a
        provider ``HTTP 401`` produced ``stopReason: "end_turn"`` with the 401
        visible nowhere else. Bounded because a failing run can be verbose --
        one ``openclaw`` failure wrote 35 KB.
        """
        text = "\n".join(self._stderr)
        return text[-max_chars:] if len(text) > max_chars else text

    def take_unsettled_cancel(self, session_id: str) -> bool:
        """Whether this session's cancel went unanswered. Consumes the flag.

        Consumed rather than sticky: the caller acts on it by dropping the
        session binding, and a second reader acting on the same fact would
        unbind a session that has already been replaced.
        """
        if session_id in self._unsettled_cancels:
            self._unsettled_cancels.remove(session_id)
            return True
        return False

    # ---- messaging -------------------------------------------------------

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        idle_timeout: float | None = None,
        tool_timeout: float | None = None,
        cancel_session: str | None = None,
        sent: Callable[[int], None] | None = None,
        answered: Callable[[], None] | None = None,
    ) -> Any:
        """Send a request and await its result.

        ``sent`` hears the request's id as it goes out: what a run on a
        machine records, so a process after this one can await the answer.
        ``answered`` is called from the read loop as a successful answer
        arrives, before any frame read after it is dispatched: the caller
        resumes only some loop hops later, by when the read loop may have
        applied more of the same burst.

        Raises :class:`AcpRemoteError` if the agent answers with an error,
        :class:`AcpTimeoutError` on budget expiry, :class:`AcpConnectionError` if
        the connection is gone.

        ``timeout`` bounds the whole request, including writing the frame to the
        pipe; ``None`` waits without a deadline unless a prompt opts into an
        activity lease via ``idle_timeout`` or ``tool_timeout``.

        ``cancel_session`` names the session to stop if *this* request is
        cancelled. Without it a cancelled prompt is only abandoned locally and
        the agent runs the turn to completion, answering an id nobody is
        waiting on.

        Awaited through :func:`asyncio.shield`: cancelling this call cancels
        only the wait, not ``future`` itself. Without the shield, cancelling
        the caller's task cancels whatever bare future it is suspended on as
        the very mechanism that delivers the ``CancelledError`` -- so by the
        time the handler below ran, ``future`` would already read as done, and
        ``_cancel_turn`` could never tell a real settlement from that.
        """
        if not self.alive:
            if self._closed:
                raise AcpConnectionError(f"acp agent {self.name!r}: connection is not open")
            # The child ended on its own before this request went out. The read
            # loop reports that same death with the exit code and the child's
            # last words, but only to requests already in flight, so which of
            # the two a caller saw came down to how fast the child died: a
            # startup crash raced `initialize` and usually read "not open",
            # the one message that names no reason.
            await self._settle_exit()
            raise self._ended_error()
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        session_id = (params or {}).get("sessionId") if isinstance(params, dict) else None
        self._request_sessions[request_id] = session_id
        self._request_methods[request_id] = method
        lease_session = (
            session_id
            if method == "session/prompt"
            and isinstance(session_id, str)
            and (idle_timeout is not None or tool_timeout is not None)
            else None
        )
        started_at = time.monotonic()
        if lease_session is not None:
            self._session_last_activity[lease_session] = started_at
        if answered is not None:
            self._request_answered[request_id] = answered
        try:
            if sent is not None:
                sent(request_id)
            send_budget = self._send_budget(timeout, idle_timeout, tool_timeout)
            frame = protocol.request(request_id, method, params)
            if send_budget is None:
                await self._send(frame)
            else:
                try:
                    await asyncio.wait_for(self._send(frame), timeout=send_budget)
                except asyncio.TimeoutError:
                    await self.close()
                    raise AcpTimeoutError(
                        f"acp agent {self.name!r}: {method} timed out after {send_budget:g}s while writing request",
                        method=method,
                    ) from None
            if lease_session is not None:
                result = await self._await_prompt(
                    future,
                    lease_session,
                    timeout,
                    started_at=started_at,
                    idle_timeout=idle_timeout,
                    tool_timeout=tool_timeout,
                )
            elif timeout is None:
                result = await asyncio.shield(future)
            else:
                remaining = max(0.0, (started_at + float(timeout)) - time.monotonic())
                result = await asyncio.wait_for(asyncio.shield(future), timeout=remaining)
            if method == "initialize":
                self._heard_initialize(result)
            return result
        except (asyncio.TimeoutError, AcpTimeoutError) as exc:
            if cancel_session is not None:
                await self._cancel_turn(cancel_session, future)
            if isinstance(exc, AcpTimeoutError):
                raise
            raise AcpTimeoutError(
                f"acp agent {self.name!r}: {method} timed out after {timeout}s", method=method
            ) from None
        except asyncio.CancelledError:
            if cancel_session is not None:
                await self._cancel_turn(cancel_session, future)
            raise
        finally:
            if future.done() and not future.cancelled():
                future.exception()
            self._pending.pop(request_id, None)
            self._request_sessions.pop(request_id, None)
            self._request_methods.pop(request_id, None)
            self._request_answered.pop(request_id, None)
            if lease_session is not None:
                self._session_last_activity.pop(lease_session, None)
                self._session_open_tools.pop(lease_session, None)
                self._session_answering.pop(lease_session, None)

    @property
    def endpoint(self) -> Endpoint:
        """What this connection runs over: a child process here, or a channel to an agent on a machine."""
        return self._endpoint

    @property
    def next_request_id(self) -> int:
        """The id the next request from here carries."""
        return self._next_id + 1

    def continue_ids_from(self, next_id: int) -> None:
        """Carry request ids on from ``next_id``: for a connection taken over from a process that used the ones before it."""
        self._next_id = max(self._next_id, int(next_id) - 1)

    async def await_response(
        self,
        request_id: int,
        *,
        method: str,
        session: str | None = None,
        timeout: float | None = None,
        idle_timeout: float | None = None,
        tool_timeout: float | None = None,
        cancel_session: str | None = None,
    ) -> Any:
        """The answer to a request another process of this Raven sent on this connection: awaited, never sent.

        What a run picked up after a restart waits on: the ``session/prompt``
        the process before this one sent, whose answer the agent still owes.
        Raises as :meth:`request` does.
        """
        if not self.alive:
            if self._closed:
                raise AcpConnectionError(f"acp agent {self.name!r}: connection is not open")
            if method == "session/prompt" and isinstance(session, str):
                # Lost before the waiter existed: whether the turn settled is unknown.
                self._unsettled_cancels.add(session)
            await self._settle_exit()
            raise self._ended_error()
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._request_sessions[request_id] = session
        self._request_methods[request_id] = method
        lease_session = (
            session
            if method == "session/prompt"
            and isinstance(session, str)
            and (idle_timeout is not None or tool_timeout is not None)
            else None
        )
        started_at = time.monotonic()
        if lease_session is not None:
            self._session_last_activity[lease_session] = started_at
        try:
            if lease_session is not None:
                return await self._await_prompt(
                    future,
                    lease_session,
                    timeout,
                    started_at=started_at,
                    idle_timeout=idle_timeout,
                    tool_timeout=tool_timeout,
                )
            if timeout is None:
                return await asyncio.shield(future)
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
        except (asyncio.TimeoutError, AcpTimeoutError) as exc:
            if cancel_session is not None:
                await self._cancel_turn(cancel_session, future)
            if isinstance(exc, AcpTimeoutError):
                raise
            raise AcpTimeoutError(
                f"acp agent {self.name!r}: {method} timed out after {timeout}s", method=method
            ) from None
        except asyncio.CancelledError:
            if cancel_session is not None:
                await self._cancel_turn(cancel_session, future)
            raise
        finally:
            self._pending.pop(request_id, None)
            self._request_sessions.pop(request_id, None)
            self._request_methods.pop(request_id, None)
            if lease_session is not None:
                self._session_last_activity.pop(lease_session, None)
                self._session_open_tools.pop(lease_session, None)
                self._session_answering.pop(lease_session, None)

    @property
    def prompting(self) -> bool:
        """Whether any ``session/prompt`` on this connection awaits its answer."""
        return any(method == "session/prompt" for method in self._request_methods.values())

    @property
    def busy(self) -> bool:
        """Whether either side is waiting on the other: a request of raven's own
        unanswered (a turn, a held wake included) or one of the agent's being answered."""
        return bool(self._pending) or bool(self._answer_tasks)

    @property
    def idle_seconds(self) -> float:
        """Seconds since the agent last put any frame on the wire.

        ``alive`` cannot see the failure this measures: a process can hold its
        pipes open with its frame loop wedged, so the pid is live, the reader
        task is parked on ``readline``, and nothing ever answers. Measured
        2026-09-02 on the fork: an agent answered at 18:39 and then logged
        nothing all night, while three session opens each waited out their full
        budget against it. Only silence has a duration; this is it.
        """
        return time.monotonic() - self._last_frame_at

    async def probe(self, timeout: float = 5.0) -> bool:
        """Whether the agent still answers at all, proven by one round trip.

        A repeat ``initialize`` handshake: the agent's dispatcher answers it
        before any business logic and re-initialising is explicitly allowed
        (it only refreshes the capability record), so a healthy agent answers
        in milliseconds and a short timeout convicts nothing that works. Any
        reply counts -- an error frame proves the loop reads and answers just
        as well as a result does.
        """
        if not self.alive:
            return False
        try:
            await self.request("initialize", protocol.initialize_params(), timeout=timeout)
        except AcpRemoteError:
            return True
        except AcpError:
            return False
        return True

    def _mark_unsettled_prompts(self) -> None:
        """Preserve every unanswered turn before shared-transport teardown."""
        for request_id, future in self._pending.items():
            if not future.done() and self._request_methods.get(request_id) == "session/prompt":
                session = self._request_sessions.get(request_id)
                if isinstance(session, str):
                    self._unsettled_cancels.add(session)

    async def _cancel_turn(self, session_id: str, future: asyncio.Future) -> None:
        """Tell the agent to stop this turn, and give it a bounded chance to.

        A missing prompt reply alone does not justify killing the process:
        one connection carries every session of this agent. A bounded cancel
        write that stalls is different: all sessions share the same framed
        stream, whose partially written frame cannot safely be followed by
        another session's write. ``notify`` closes that wedged connection,
        fails every pending request, and marks every unanswered prompt
        unsettled so its caller preserves recovery state.

        Only a prompt result or the agent's protocol-level prompt error
        confirms settlement; a future failed by transport teardown does not.

        Awaiting inside a cancel handler is sound because every canceller in
        this codebase cancels once and then gathers -- the same property
        ``CliAgentBackend._kill_process_group`` relies on to await the child.
        """
        if self._closed:
            self._unsettled_cancels.add(session_id)
            return
        if getattr(self._endpoint, "stays", False):
            # This process is stopping and the agent stays with its machine's
            # daemon: the turn goes on there, and the next process picks it up.
            return
        deadline = time.monotonic() + _CANCEL_SETTLE_S
        try:
            await self.notify("session/cancel", {"sessionId": session_id}, timeout=_CANCEL_SETTLE_S)
        except AcpTimeoutError:
            self._unsettled_cancels.add(session_id)
            logger.warning(
                "acp agent {!r}: writing session/cancel for session {!r} did not finish within {}s",
                self.name,
                session_id,
                _CANCEL_SETTLE_S,
            )
            return
        except Exception as exc:  # noqa: BLE001 - a failed write cannot confirm cancellation
            self._unsettled_cancels.add(session_id)
            logger.warning("acp agent {!r}: session/cancel for {!r} failed: {}", self.name, session_id, exc)
            return
        if is_draining():
            return
        if getattr(self._endpoint, "offline", False):
            # The agent is on a machine whose link is down: the cancel waits
            # with the endpoint for the next link, and no settlement can
            # arrive before then. The budget would only hold the caller; the
            # session is unsettled, as one that outlived the budget is.
            self._unsettled_cancels.add(session_id)
            logger.info(
                "acp agent {!r}: session {!r} was cancelled while its machine's link is down; the cancel goes with "
                "the next link",
                self.name,
                session_id,
            )
            return
        remaining = max(0.0, deadline - time.monotonic())
        done, _ = await asyncio.wait({future}, timeout=remaining)
        if done and not future.cancelled():
            error = future.exception()
            if error is None or isinstance(error, AcpRemoteError):
                return
            self._unsettled_cancels.add(session_id)
            logger.warning(
                "acp agent {!r}: session {!r} lost its connection before the cancel settled: {}",
                self.name,
                session_id,
                error,
            )
            return
        self._unsettled_cancels.add(session_id)
        logger.warning(
            "acp agent {!r}: session {!r} did not settle within {}s of session/cancel",
            self.name,
            session_id,
            _CANCEL_SETTLE_S,
        )

    async def notify(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> None:
        """Send a notification, closing a transport whose bounded write stalls."""
        frame = protocol.notification(method, params)
        if timeout is None:
            await self._send(frame)
            return
        try:
            await asyncio.wait_for(self._send(frame), timeout=timeout)
        except asyncio.TimeoutError:
            session_id = (params or {}).get("sessionId")
            if method == "session/cancel" and isinstance(session_id, str):
                self._unsettled_cancels.add(session_id)
            await self.close()
            raise AcpTimeoutError(
                f"acp agent {self.name!r}: {method} timed out after {timeout}s while writing notification",
                method=method,
            ) from None

    async def _send(self, frame: dict[str, Any], *, session: str | None = None) -> None:
        """Write one frame, recording it first.

        Recorded before the write rather than after: a frame that fails to reach
        a dead process is still what raven tried to say, and the failure is the
        thing an operator reading the journal is looking for.

        ``session`` names the session for a frame whose own shape cannot -- the
        response to an agent-initiated request carries only the id it answers.
        """
        if self._journal is not None:
            self._journal.note("out", frame=redact_acp_frame(frame), session=session or self._frame_session(frame))
        try:
            await self._endpoint.write(protocol.encode(frame))
        except (OSError, RuntimeError) as exc:
            raise AcpConnectionError(f"acp agent {self.name!r}: write failed: {exc}") from exc

    # ---- read loops ------------------------------------------------------

    async def _read_stdout(self) -> None:
        try:
            while True:
                raw = await self._endpoint.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    frame = protocol.decode(line)
                except AcpProtocolError as exc:
                    # A stray non-JSON line is diagnostics leaking onto stdout,
                    # not a fatal condition: openclaw is documented to interleave
                    # plugin chatter, and killing the connection over it would
                    # turn a cosmetic problem into an outage. Journalled all the
                    # same -- it is what the agent said, and a reader asking why
                    # a turn went wrong should not have to guess that something
                    # unparseable came through.
                    if self._journal is not None:
                        self._journal.note("in", text=line)
                    logger.debug("acp agent {!r}: ignoring unparseable stdout line ({})", self.name, exc)
                    continue
                self._last_frame_at = time.monotonic()
                session_of_frame = self._frame_session(frame)
                if session_of_frame is not None:
                    self._note_session_frame(session_of_frame, frame)
                # Before dispatch, so a notification the router has no sink for
                # is recorded rather than dropped with only a debug line.
                if self._journal is not None:
                    self._journal.note("in", frame=frame, session=session_of_frame)
                try:
                    await self._dispatch(frame)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad frame must not end the read loop
                    logger.opt(exception=True).warning(
                        "acp agent {!r}: dropped frame that failed dispatch: {}", self.name, exc
                    )
                # Told after the frame is dealt with, so what an endpoint
                # records as read is what was read: a channel to a machine
                # keeps the count a later attach goes on from.
                consumed = getattr(self._endpoint, "consumed", None)
                if consumed is not None:
                    consumed()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must not die silently
            logger.opt(exception=True).warning("acp agent {!r}: read loop failed: {}", self.name, exc)
        finally:
            # EOF or a dead loop means no answer is ever coming for anything
            # still in flight -- for the callers awaiting a response, and for
            # the tasks composing one. Failing the first is what stops a caller
            # from awaiting a future nobody will resolve; cancelling the second
            # stops a handler (an elicitation parked on the broker) from
            # waiting out its whole budget on a connection that is gone.
            # Cancelled rather than gathered: `close` gathers, but this path
            # must not wait on a handler that ignores its cancellation.
            if not self._closed:
                for task in list(self._answer_tasks):
                    task.cancel()
                await self._settle_exit()
            self._fail_pending(self._ended_error())

    async def _settle_exit(self) -> None:
        """Give a child that is ending on its own a beat to be reaped and to finish writing stderr.

        A dying child closes stdout a beat before it is reaped and before its
        last stderr lines are read, so composing the message immediately
        reports "exit None; stderr: <empty>" for a process that has both -- a
        diagnostic that points nowhere. Bounded waits: a wrapper that keeps
        stderr open forever must not park every caller behind it.
        """
        try:
            await asyncio.wait_for(asyncio.shield(self._endpoint.wait()), timeout=1.5)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
        if self._stderr_task is not None and not self._stderr_task.done():
            await asyncio.wait({self._stderr_task}, timeout=0.5)

    def _ended_error(self) -> AcpConnectionError:
        """How the connection ended: the endpoint's own sentence when it has one, else the exit and stderr."""
        rc = self._endpoint.returncode
        said = self._endpoint.ended()
        if said is None:
            said = f"connection ended (exit {rc}); stderr tail: {self.stderr_tail(400) or '<empty>'}"
        return AcpConnectionError(f"acp agent {self.name!r}: {said}", stderr=self.stderr_tail() or None, returncode=rc)

    async def _read_stderr(self) -> None:
        """Drain the child's stderr for as long as the child is alive.

        Draining is not optional and not merely diagnostic: this is a pipe, and a
        reader that stops emptying it blocks the child at its next write once the
        kernel buffer fills. That write is usually inside
        ``logging.StreamHandler.emit``, which holds the handler lock, so every
        other thread that logs blocks behind it and the child deadlocks with no
        error anywhere. Measured on a stuck sub-agent: litellm's DEBUG request
        dumps reached 146 KiB on a single line, ``readline`` raised past its
        limit, this loop exited, and the agent loop died holding a lock it never
        saw. So the only exits are EOF and cancellation.
        """
        try:
            while True:
                try:
                    raw = await self._endpoint.readerr()
                except ValueError as exc:
                    # A line past the reader's limit. It has already cleared its
                    # buffer and resumed the transport, so the oversized line is
                    # all that is lost and draining continues.
                    logger.debug("acp agent {!r}: dropped an oversized stderr line: {}", self.name, exc)
                    continue
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").rstrip()[:_STDERR_LINE_CAP]
                self._stderr.append(text)
                if self._journal is not None:
                    self._journal.note("err", text=text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - diagnostics must never break the connection
            logger.debug("acp agent {!r}: stderr reader stopped: {}", self.name, exc)

    async def _dispatch(self, frame: dict[str, Any]) -> None:
        method = frame.get("method")
        if method is None:
            self._resolve(frame)
            return
        params = frame.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" in frame:
            request_id = frame["id"]
            task = asyncio.create_task(self._answer_request(request_id, str(method), params))
            self._answer_tasks.add(task)
            if _indexable(request_id):
                self._answering[request_id] = task
                task.add_done_callback(partial(self._forget_answer, request_id))
            else:
                # Answered but not indexed. Still answered because an unanswered
                # request stalls the agent's turn for the life of the session,
                # and nothing is lost by leaving it out: a retraction naming the
                # same id could not be indexed either.
                logger.debug("acp agent {!r}: request id {!r} cannot be indexed", self.name, request_id)
                task.add_done_callback(self._answer_tasks.discard)
            return
        if method == CANCEL_REQUEST_METHOD:
            # Handled here rather than passed on: the notification carries no
            # sessionId, so a router that fans out on one can only log it as
            # unroutable.
            self._retract(params.get("requestId"))
            return
        if self._on_notification is not None:
            try:
                await self._on_notification(str(method), params)
            except Exception as exc:  # noqa: BLE001 - a bad handler must not kill the connection
                logger.opt(exception=True).warning(
                    "acp agent {!r}: notification handler for {} failed: {}", self.name, method, exc
                )

    def _retract(self, request_id: Any) -> None:
        """Stop answering a request the agent has taken back.

        Cancelling the task is the whole of it. What that reaches is whatever the
        handler was waiting on -- for an elicitation, a question standing in front
        of a person -- which is told the question is dead on its way out, the same
        as any other cancelled round trip. Nothing suppresses the response that
        may still follow: answering a retracted request is allowed, and the agent
        drops a response it no longer holds a promise for.
        """
        if not _indexable(request_id):
            logger.debug("acp agent {!r}: retraction names an unusable id {!r}", self.name, request_id)
            return
        task = self._answering.pop(request_id, None)
        if task is None:
            # Already answered, or never ours. Both are ordinary: the retraction
            # races the answer it is trying to beat.
            return
        logger.debug("acp agent {!r}: request {} was retracted, cancelling its answer", self.name, request_id)
        task.cancel()

    def _forget_answer(self, request_id: Any, task: asyncio.Task) -> None:
        """Drop both index entries, unless a later request already replaced one."""
        self._answer_tasks.discard(task)
        if self._answering.get(request_id) is task:
            del self._answering[request_id]

    def _note_session_activity(self, session_id: str) -> None:
        if session_id not in self._session_last_activity:
            return
        self._session_last_activity[session_id] = time.monotonic()
        wake = self._session_activity_wake.get(session_id)
        if wake is not None and not wake.done():
            wake.set_result(None)

    def _note_session_frame(self, session_id: str, frame: dict[str, Any]) -> None:
        if session_id not in self._session_last_activity:
            return
        self._note_session_activity(session_id)
        if frame.get("method") != "session/update":
            return
        params = frame.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind not in ("tool_call", "tool_call_update"):
            return
        call_id = str(update.get("toolCallId") or "")
        if not call_id:
            return
        open_tools = self._session_open_tools.setdefault(session_id, set())
        status = update.get("status")
        if status in ("completed", "failed"):
            open_tools.discard(call_id)
        else:
            open_tools.add(call_id)

    @staticmethod
    def _send_budget(timeout: float | None, idle_timeout: float | None, tool_timeout: float | None) -> float | None:
        budgets = [float(b) for b in (timeout, idle_timeout) if b is not None]
        if not budgets and tool_timeout is not None:
            budgets.append(float(tool_timeout))
        return min(budgets) if budgets else None

    async def _await_prompt(
        self,
        future: asyncio.Future[Any],
        session_id: str,
        timeout: float | None,
        *,
        started_at: float | None = None,
        idle_timeout: float | None = None,
        tool_timeout: float | None = None,
    ) -> Any:
        started_at = time.monotonic() if started_at is None else started_at
        hard_ceiling = None if timeout is None else float(timeout)
        hard_deadline = None if hard_ceiling is None else started_at + hard_ceiling
        idle_budget = None if idle_timeout is None else float(idle_timeout)
        tool_budget = idle_budget if tool_timeout is None else float(tool_timeout)
        if hard_ceiling is not None:
            if idle_budget is not None:
                idle_budget = min(hard_ceiling, idle_budget)
            if tool_budget is not None:
                tool_budget = min(hard_ceiling, tool_budget)
        while True:
            now = time.monotonic()
            remaining_hard = None if hard_deadline is None else hard_deadline - now
            if remaining_hard is not None and remaining_hard <= 0:
                raise AcpTimeoutError(
                    f"acp agent {self.name!r}: session/prompt timed out after {hard_ceiling:g}s "
                    f"(hard ceiling; elapsed {now - started_at:.3f}s)",
                    method="session/prompt",
                )
            if self._session_answering.get(session_id, 0) > 0:
                self._session_last_activity[session_id] = now
                probe = 0.25 if idle_budget is None else max(0.01, min(idle_budget, 0.25))
                step = probe if remaining_hard is None else min(remaining_hard, probe)
            else:
                has_open_tools = bool(self._session_open_tools.get(session_id))
                active_budget = tool_budget if has_open_tools else idle_budget
                if active_budget is None:
                    step = remaining_hard
                else:
                    last_active = self._session_last_activity.get(session_id, started_at)
                    remaining_idle = (last_active + active_budget) - now
                    if remaining_idle <= 0:
                        reason = "tool grace" if has_open_tools else "idle lease"
                        raise AcpTimeoutError(
                            f"acp agent {self.name!r}: session/prompt timed out after {active_budget:g}s "
                            f"({reason}; elapsed {now - started_at:.3f}s)",
                            method="session/prompt",
                        )
                    step = remaining_idle if remaining_hard is None else min(remaining_hard, remaining_idle)
            # A terminal tool update can shorten the lease while a long tool
            # wait is pending; wake it rather than waiting out the old budget.
            wake: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._session_activity_wake[session_id] = wake
            try:
                done, _ = await asyncio.wait({future, wake}, timeout=step, return_when=asyncio.FIRST_COMPLETED)
            finally:
                self._session_activity_wake.pop(session_id, None)
                wake.cancel()
            if future in done:
                return future.result()

    async def _answer_request(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        """Answer an agent-initiated request, always with something.

        An unanswered request stalls the agent's turn, so the no-handler case is
        an explicit ``method not found`` rather than silence.
        """
        session_id = params.get("sessionId")
        asked_by = session_id if isinstance(session_id, str) else None
        answering = asked_by is not None and asked_by in self._session_last_activity
        if asked_by is not None and answering:
            self._session_answering[asked_by] = self._session_answering.get(asked_by, 0) + 1
            self._note_session_activity(asked_by)
        try:
            if self._on_request is None:
                self._note_refusal(method, asked_by)
                await self._send_quietly(
                    protocol.error_response(request_id, protocol.METHOD_NOT_FOUND, method), session=asked_by
                )
                return
            try:
                result = await self._on_request(method, params)
            except Exception as exc:  # noqa: BLE001 - the agent gets an error, raven keeps the connection
                logger.opt(exception=True).warning("acp agent {!r}: handler for {} failed: {}", self.name, method, exc)
                self._note_refusal(method, asked_by)
                await self._send_quietly(
                    protocol.error_response(request_id, protocol.METHOD_NOT_FOUND, str(exc)), session=asked_by
                )
                return
            if result is UNHANDLED:
                self._note_refusal(method, asked_by)
                await self._send_quietly(
                    protocol.error_response(request_id, protocol.METHOD_NOT_FOUND, method), session=asked_by
                )
                return
            await self._send_quietly(protocol.result_response(request_id, result), session=asked_by)
        finally:
            if asked_by is not None and answering:
                self._note_session_activity(asked_by)
                remaining = self._session_answering.get(asked_by, 1) - 1
                if remaining <= 0:
                    self._session_answering.pop(asked_by, None)
                else:
                    self._session_answering[asked_by] = remaining

    def _note_refusal(self, method: str, session_id: str | None = None) -> None:
        """Record one refusal. Deduped in the log only, never in the record."""
        self._refused.append((session_id, method))
        self._refused_seen += 1
        if method not in self._refused_logged:
            self._refused_logged.add(method)
            logger.info("acp agent {!r}: no answer for {}, told it method not found", self.name, method)

    async def _send_quietly(self, frame: dict[str, Any], *, session: str | None = None) -> None:
        """Send from the request's own answer task, where nothing awaits the result.

        Broader than a connection failure on purpose: this task has no caller to
        raise to, so anything that stops the frame reaching the wire -- a dead
        connection, or a handler result `protocol.encode` cannot serialise --
        must be logged and swallowed here, or it escapes as an exception the
        task is never asked for, reported only as "Task exception was never
        retrieved" at GC time, with the request left unanswered either way.
        """
        try:
            await self._send(frame, session=session)
        except Exception as exc:  # noqa: BLE001 - the answer task has no caller to raise to
            logger.debug("acp agent {!r}: could not answer request: {}", self.name, exc)

    def _resolve(self, frame: dict[str, Any]) -> None:
        raw_id = frame.get("id")
        if not isinstance(raw_id, int):
            logger.debug("acp agent {!r}: response with non-integer id {!r}", self.name, raw_id)
            return
        future = self._pending.get(raw_id)
        if future is None or future.done():
            return
        error = frame.get("error")
        if isinstance(error, dict):
            future.set_exception(
                AcpRemoteError(
                    method="request",
                    code=int(error.get("code") or 0),
                    message=str(error.get("message") or ""),
                    data=error.get("data"),
                )
            )
            return
        answered = self._request_answered.pop(raw_id, None)
        if answered is not None:
            try:
                answered()
            except Exception:  # noqa: BLE001 - a caller's hook must not break the read loop
                logger.opt(exception=True).warning(
                    "acp agent {!r}: answered hook for request {} failed", self.name, raw_id
                )
        future.set_result(frame.get("result"))

    def _fail_pending(self, exc: Exception) -> None:
        self._mark_unsettled_prompts()
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()


__all__ = [
    "begin_drain",
    "end_drain",
    "is_draining",
    "UNHANDLED",
    "AcpClient",
    "Endpoint",
    "NotificationHandler",
    "RequestHandler",
]
