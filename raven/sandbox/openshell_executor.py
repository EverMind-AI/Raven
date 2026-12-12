"""Shared lifecycle and execution for sandboxes on a local OpenShell gateway.

One executor owns one sandbox. The driver grants access to the workspace and
extra volumes, and commands reach the sandbox through the gateway's exec API.

Every call into the OpenShell SDK sits behind ``OpenShellControlPlane`` so the
executor can be exercised without a gateway, and so an SDK change touches one
class.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import queue
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from raven.sandbox.denials import NetworkDenial, parse_denials
from raven.sandbox.interfaces import ExecResult, SandboxExecutor, SandboxInitError
from raven.sandbox.mounts import WORKSPACE_MOUNT, MountTable
from raven.sandbox.network_policy import (
    OPEN_RULE,
    NetworkGrant,
    compile_network_policy,
    grant_rules,
    network_from_allow_net,
)
from raven.utils.pid import pid_alive

logger = logging.getLogger(__name__)

_READ_ONLY_BASELINE = ("/bin", "/usr", "/lib", "/proc", "/dev/urandom", "/etc", "/var/log")
_READ_WRITE_BASELINE = ("/tmp", "/dev/null")
# How long one exec call may take past the command's own budget before the
# transport gives up on it.
_TIMEOUT_GRACE_SECONDS = 10.0
# How long a command that ran out of budget may keep reporting before the
# call is killed. The gateway enforces the same budget and answers with its
# own exit 124, so this only covers the report, not the command.
_KILL_GRACE_SECONDS = 1.0
# A sandbox ships its log lines to the gateway in batches, a quarter second to
# about two seconds after they happen, so a failed command's denials may not be
# readable yet when it ends. The sandbox logs the close of each command's relay
# after everything the command did: once a close at least that late is
# readable, so are the command's denials. A read that does not answer in time
# is given up rather than waited on.
_DENIAL_READ_TIMEOUT = 2.0
_DENIAL_WAIT_SECONDS = 3.0
# A long-lived process (a sandboxed MCP server) has no relay close to wait for,
# and no line of the sandbox's log can be told to be a given call's, so a failed
# call waits a fixed while. Measured on a gateway, a refusal was readable 0.04 to
# 0.51 s after the failed call, also with other commands running; a batch held
# back by heavy sandbox churn (up to 1.85 s) is missed.
_PROCESS_DENIAL_WAIT_SECONDS = 1.0
_DENIAL_POLL_SECONDS = 0.15
_RELAY_CLOSED = "ssh relay closed"
_NOT_NARROWED = (
    "The command was not run: the sandbox has not loaded a network change that allows less than before. "
    "It is retried before the next command; if this repeats, tell the user."
)
_NOT_STARTED = (
    "The process was not started: the sandbox has not loaded a network change that allows less than before. "
    "It is retried before the next start; if this repeats, tell the user."
)
# How much earlier than the caller sees a command end the sandbox may log its close.
_RELAY_CLOSE_SLACK = 0.25
# How long a changed network policy may take to load in a running sandbox:
# about 1 s with the gateway's push delivery, about 11 s with poll.
_POLICY_WAIT_SECONDS = 15.0
# A version already waited on in full is only checked again: commands queued
# behind one that never loads must not each wait the full time.
_POLICY_RECHECK_SECONDS = 1.0
_POLICY_POLL_SECONDS = 0.25
_SERVER_TIMEOUT_EXIT = 124
_OWNER_LABEL = "raven.owner"
_PID_LABEL = "raven.pid"


_reaped = False
_pending_deletes: set[asyncio.Task] = set()
# Deletes still running on each control plane, by id(): a plane its executor
# let go of (in _released) closes when the last of them ends. A counted plane
# is held by its delete tasks, so its id is not reused while it is counted.
_deletes_on: dict[int, int] = {}
_released: set[int] = set()


class ExecStream(Protocol):
    """A running command: iterating yields ``("stdout"|"stderr", bytes)`` and finally ``("exit", int)``."""

    def __iter__(self) -> Iterator[tuple[str, Any]]: ...

    def cancel(self) -> None: ...


class InteractiveStream(ExecStream, Protocol):
    def write(self, data: bytes) -> None: ...

    def close_input(self) -> None: ...


# The fields a plain proposal sets, as OpenShell writes one after a denial (an
# endpoint also carries its own advisor_proposed mark). Anything else on it --
# an address range, credentials, an L7 setting -- may open more than the host
# and port, so such a proposal is never approved in a grant's place.
_PLAIN_RULE = frozenset({"name", "endpoints", "binaries"})
_PLAIN_ENDPOINT = frozenset({"host", "port", "ports", "advisor_proposed"})
_PLAIN_BINARY = frozenset({"path"})


def _widened(rule: Any) -> bool:
    from google.protobuf.json_format import MessageToDict

    shape = MessageToDict(rule, preserving_proto_field_name=True)
    return (
        not set(shape) <= _PLAIN_RULE
        or any(not set(endpoint) <= _PLAIN_ENDPOINT for endpoint in shape.get("endpoints", []))
        or any(not set(binary) <= _PLAIN_BINARY for binary in shape.get("binaries", []))
    )


@dataclass(frozen=True)
class DraftChunk:
    """One rule OpenShell proposed after a denial: the programs, and the hosts and ports it would open.

    ``widened`` marks a rule that sets anything beyond a plain proposal's
    host, ports and programs (``_widened``).
    """

    id: str
    binaries: tuple[str, ...]
    targets: tuple[tuple[str, int], ...]
    review_token: str
    widened: bool = False


class OpenShellControlPlane(Protocol):
    """The gateway operations the executor needs. Implementations are synchronous."""

    def create(
        self,
        *,
        name: str,
        image: str,
        policy: dict,
        driver_config: dict,
        resources: dict,
        labels: dict[str, str],
    ) -> None: ...

    def wait_ready(self, name: str, timeout_seconds: float) -> None: ...

    def exec(
        self, name: str, argv: list[str], *, workdir: str, env: dict[str, str], timeout_seconds: int | None
    ) -> ExecStream: ...

    def interactive(self, name: str, argv: list[str], *, workdir: str, env: dict[str, str]) -> InteractiveStream: ...

    def delete(self, name: str) -> None: ...

    def list_labeled(self, selector: str) -> list[tuple[str, dict[str, str]]]: ...

    def ocsf_lines(self, name: str, since: float) -> list[tuple[float, str]]: ...

    def merge_rules(self, name: str, add: dict[str, dict], remove: list[str]) -> int: ...

    def wait_policy(self, name: str, version: int, timeout: float) -> bool: ...

    def draft_chunks(self, name: str) -> list[DraftChunk]: ...

    def approve_chunk(self, name: str, chunk_id: str, review_token: str) -> int: ...


@dataclass(frozen=True)
class _SandboxLaunch:
    image: str
    policy: dict
    driver_config: dict
    resources: dict


def sandbox_policy(
    *,
    network_policies: dict[str, dict],
    mounts: list[tuple[str, str, bool]],
    uid: int | None,
    gid: int | None = None,
    read_only_paths: Sequence[str] = (),
) -> dict:
    """The OpenShell policy for one sandbox, in the field names of its ``SandboxPolicy`` proto.

    A policy sent with a sandbox replaces OpenShell's default policy rather
    than merging with it, so the default's read-only system paths are
    restated here.
    """
    read_only = [*_READ_ONLY_BASELINE, *read_only_paths]
    read_write = list(_READ_WRITE_BASELINE)
    for _host, guest, is_read_only in mounts:
        (read_only if is_read_only else read_write).append(guest)
    policy: dict = {
        "version": 1,
        "filesystem": {"include_workdir": True, "read_only": read_only, "read_write": read_write},
        "landlock": {"compatibility": "best_effort"},
    }
    if uid is not None and uid > 0:
        # OpenShell refuses a root workload, so a root host keeps the image's
        # user; a non-root host runs as itself so bind-mounted files stay
        # writable. A host without a uid leaves the identity to the driver.
        policy["process"] = {"run_as_user": str(uid), "run_as_group": str(gid if gid else uid)}
    if network_policies:
        policy["network_policies"] = network_policies
    return policy


def _host_uid() -> int | None:
    """The host user's uid, or None on a platform that has none."""
    getter = getattr(os, "getuid", None)
    return getter() if getter is not None else None


def _host_gid() -> int | None:
    """The host user's gid, or None on a platform that has none."""
    getter = getattr(os, "getgid", None)
    return getter() if getter is not None else None


def _owner_digest() -> str:
    return hashlib.sha256(f"{socket.gethostname()}:{_host_uid()}".encode()).hexdigest()[:14]


async def drain_pending_deletes() -> None:
    """Wait for the background sandbox deletions started on the running loop.

    The registry is process-wide; a deletion another loop started can only be
    awaited there, and one stranded on a closed loop never finishes.
    """
    loop = asyncio.get_running_loop()
    while mine := [task for task in _pending_deletes if task.get_loop() is loop]:
        await asyncio.gather(*mine, return_exceptions=True)


def _spawn_delete(control_plane: OpenShellControlPlane, name: str) -> None:
    """Delete ``name`` in the background; a released ``control_plane`` closes after its last delete."""
    key = id(control_plane)
    _deletes_on[key] = _deletes_on.get(key, 0) + 1

    async def run() -> None:
        try:
            await asyncio.to_thread(control_plane.delete, name)
        except Exception as exc:
            logger.warning("Could not delete OpenShell sandbox %s: %s", name, exc)
        finally:
            left = _deletes_on.pop(key) - 1
            if left:
                _deletes_on[key] = left
            elif key in _released:
                _released.discard(key)
                _close_plane(control_plane)

    task = asyncio.get_running_loop().create_task(run())
    _pending_deletes.add(task)
    task.add_done_callback(_pending_deletes.discard)


def _release_plane(control_plane: OpenShellControlPlane) -> None:
    """Close ``control_plane`` once no delete runs on it: now when none does, else after the last."""
    key = id(control_plane)
    if key in _deletes_on:
        _released.add(key)
    else:
        _close_plane(control_plane)


def _close_plane(control_plane: Any) -> None:
    """Release a control plane's client; a failure to is only logged."""
    try:
        control_plane.close()
    except Exception as exc:  # noqa: BLE001 - a channel that will not close is only logged
        logger.debug("Could not close an OpenShell client: %s", exc)


def _drain(stream: ExecStream) -> ExecResult:
    stdout, stderr, exit_code = bytearray(), bytearray(), -1
    for kind, payload in stream:
        if kind == "stdout":
            stdout += payload
        elif kind == "stderr":
            stderr += payload
        elif kind == "exit":
            exit_code = int(payload)
    return ExecResult(
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
        exit_code=exit_code,
    )


async def _drain_to_result(stream: ExecStream) -> ExecResult:
    """Drain a command's output, ending quietly on a stream that broke or was cancelled.

    A command nobody waits for any more -- a timeout, a cancelled caller --
    leaves the stream raising on its way out, and a task that ends on an
    exception nobody reads is reported by asyncio as an unretrieved error.
    """
    try:
        return await asyncio.to_thread(_drain, stream)
    except Exception as exc:
        logger.debug("OpenShell command stream ended with %s", exc)
        return ExecResult(stdout="", stderr="", exit_code=-1)


async def _collect(drain: asyncio.Task, grace: float) -> ExecResult | None:
    """The result of a drain that is already running, or None if it does not land in time."""
    try:
        return await asyncio.wait_for(asyncio.shield(drain), grace)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        return None


class OpenShellExecutor(SandboxExecutor):
    """One OpenShell sandbox whose lifetime is this executor's ``start()`` to ``stop()``."""

    def __init__(
        self,
        image: str,
        workspace: Path,
        cpus: int = 2,
        memory_mib: int = 2048,
        allow_net: bool | list[str] = True,
        extra_volumes: list[list[str]] | None = None,
        default_timeout: int = 120,
        verify_timeout: int = 30,
        create_timeout: int = 300,
        *,
        control_plane: OpenShellControlPlane | None = None,
        gateway: str | None = None,
        gateway_workspace: str = "default",
        network_source: Callable[[], dict[str, dict]] | None = None,
        read_only_paths: Sequence[str] = (),
    ) -> None:
        self._image = image
        # Image paths a caller's own program needs read, beyond the system ones:
        # OpenShell keeps every path a policy does not name unreadable.
        self._read_only_paths = tuple(read_only_paths)
        self._mounts = MountTable(Path(workspace), extra_volumes or [])
        self._cpus = cpus
        self._memory_mib = memory_mib
        # The network policies this sandbox should run under, read when it
        # starts; ``allow_net`` is the fixed policy of a caller that names none.
        if network_source is None:
            fixed = compile_network_policy(network_from_allow_net(allow_net))
            network_source = lambda: fixed  # noqa: E731
        self._network_source = network_source
        self._applied_policies: dict[str, dict] = {}
        self._last_source: dict[str, dict] | None = None
        # Rules granted for this sandbox only ("allow once"), kept across syncs.
        self._local_rules: dict[str, dict] = {}
        self._default_timeout = default_timeout
        self._verify_timeout = verify_timeout
        self._create_timeout = create_timeout
        self._control_plane = control_plane
        # A plane built here is closed at stop(); one handed in is its caller's.
        self._owns_plane = control_plane is None
        self._gateway = gateway
        self._gateway_workspace = gateway_workspace
        self._name: str | None = None
        self._start_lock = asyncio.Lock()
        # One policy change in flight at a time: two commands that each see the
        # same change would otherwise both send it.
        self._policy_lock = asyncio.Lock()
        # A merged version the sandbox has not loaded yet, and what its not
        # loading means ("behind" or "narrower"): the gateway holds it, so it is
        # waited on again rather than sent again.
        self._pending: tuple[int, str] | None = None
        self._processes: list[InteractiveStream] = []
        self._tasks: list[asyncio.Task] = []

    @property
    def supports_process_spawning(self) -> bool:
        return True

    def _plane(self) -> OpenShellControlPlane:
        if self._control_plane is None:
            self._control_plane = self._connect()
        return self._control_plane

    def _connect(self) -> SDKControlPlane:
        return SDKControlPlane(gateway=self._gateway, workspace=self._gateway_workspace)

    async def start(self) -> None:
        async with self._start_lock:
            if self._name is None:
                try:
                    await self._start_locked()
                except BaseException:
                    # A caller whose start raised may never call stop(): ``async
                    # with`` does not, so the plane is let go of here.
                    self._let_go_of_plane()
                    raise

    async def _start_locked(self) -> None:
        try:
            plane = await asyncio.to_thread(self._plane)
            await self._reap_orphans(plane)
            name = f"rv{secrets.token_hex(6)}"
            network_policies = self._network_source()
            launch = self._launch(network_policies)
            try:
                await asyncio.to_thread(
                    plane.create,
                    name=name,
                    image=launch.image,
                    policy=launch.policy,
                    driver_config=launch.driver_config,
                    resources=launch.resources,
                    labels={_OWNER_LABEL: _owner_digest(), _PID_LABEL: str(os.getpid())},
                )
            except BaseException:
                # The gateway may have made it before the call failed (a client
                # deadline, a dropped connection), and its pid label names this
                # live process, so no orphan sweep would collect it.
                _spawn_delete(plane, name)
                raise
        except SandboxInitError:
            raise
        except Exception as exc:
            raise SandboxInitError(
                f"Cannot create an OpenShell sandbox: {exc}\n"
                "  - Check the gateway: openshell status\n"
                "  - The gateway must run as a single replica; raven addresses the replica its "
                "client is bound to\n"
                f"  - {self._gateway_requirements()}"
            ) from exc
        try:
            try:
                await asyncio.to_thread(plane.wait_ready, name, self._create_timeout)
            except Exception as exc:
                raise SandboxInitError(self._not_ready_advice(name, exc)) from exc
            await self._verify(plane, name)
        except BaseException:
            _spawn_delete(plane, name)
            raise
        self._name = name
        self._applied_policies = dict(network_policies)
        self._last_source = network_policies
        # A version the previous sandbox left unloaded is not this one's.
        self._pending = None
        logger.info("OpenShell sandbox %s started (image=%s)", name, launch.image)

    @staticmethod
    def _gateway_requirements() -> str:
        return (
            "The host needs Linux 6.2+ (Landlock ABI 3) and Docker 28+, with the gateway "
            "allowing bind mounts (enable_bind_mounts = true)"
        )

    def _not_ready_advice(self, name: str, exc: Exception) -> str:
        advice = f"OpenShell sandbox {name} did not become ready: {exc}"
        if "bind source path does not exist" in str(exc) and any(
            host == "/tmp" or host.startswith("/tmp/") for host, _guest, _ro in self._mounts.mounts()
        ):
            advice += (
                "\n  - The packaged gateway service runs with systemd PrivateTmp, so it cannot see "
                "directories under /tmp; use a workspace outside /tmp"
            )
        return advice

    async def _startup_probe(
        self, plane: OpenShellControlPlane, name: str, argv: list[str], workdir: str
    ) -> ExecResult:
        try:
            stream = await asyncio.to_thread(
                plane.exec, name, argv, workdir=workdir, env={}, timeout_seconds=self._verify_timeout
            )
        except Exception as exc:
            raise SandboxInitError(f"OpenShell sandbox {name} could not run its startup check: {exc}") from exc
        try:
            return await asyncio.wait_for(asyncio.to_thread(_drain, stream), self._verify_timeout)
        except asyncio.TimeoutError as exc:
            stream.cancel()
            raise SandboxInitError(f"OpenShell sandbox {name} did not answer within {self._verify_timeout}s") from exc
        except Exception as exc:
            raise SandboxInitError(f"OpenShell sandbox {name} broke off its startup check: {exc}") from exc

    async def _verify(self, plane: OpenShellControlPlane, name: str) -> None:
        probe = f"if test -w {WORKSPACE_MOUNT}; then echo ok; else id -u; echo not-writable; fi"
        result = await self._startup_probe(plane, name, self._command_argv(probe), "/")
        lines = result.stdout.split()
        if lines == ["ok"]:
            return
        if "not-writable" in lines:
            uid = lines[0] if lines else "?"
            advice = [
                "  - Run raven as a non-root user that owns the workspace, or",
                f"  - make the workspace writable by uid {uid}",
            ]
            if _host_uid() == 0:
                advice.insert(
                    0,
                    "  - raven is running as root, and OpenShell refuses a root workload, so the "
                    f"sandbox runs as the image's user (uid {uid})",
                )
            raise SandboxInitError(
                f"The sandbox user (uid {uid}) cannot write the workspace {self._mounts.workspace}.\n"
                + "\n".join(advice)
            )
        raise SandboxInitError(
            f"OpenShell sandbox {name} verification failed (exit_code={result.exit_code}, "
            f"stdout={result.stdout!r}, stderr={result.stderr!r})"
        )

    async def _reap_orphans(self, plane: OpenShellControlPlane) -> None:
        """Delete sandboxes this host user created from processes that no longer exist.

        OpenShell has no sandbox expiry, so a raven killed before ``stop()``
        leaves its sandboxes running; the next raven on the host collects them.
        """
        global _reaped
        if _reaped:
            return
        try:
            found = await asyncio.to_thread(plane.list_labeled, f"{_OWNER_LABEL}={_owner_digest()}")
        except Exception as exc:
            logger.warning("Could not list OpenShell sandboxes for cleanup: %s", exc)
            return
        _reaped = True
        for name, labels in found:
            pid = labels.get(_PID_LABEL, "")
            if pid.isdigit() and int(pid) != os.getpid() and not pid_alive(int(pid)):
                logger.info("Deleting OpenShell sandbox %s left by exited process %s", name, pid)
                _spawn_delete(plane, name)

    def _launch(self, network_policies: dict[str, dict]) -> _SandboxLaunch:
        mounts = self._mounts.mounts()
        policy = sandbox_policy(
            network_policies=network_policies,
            mounts=mounts,
            uid=_host_uid(),
            gid=_host_gid(),
            read_only_paths=self._read_only_paths,
        )
        bind_mounts = [
            {"type": "bind", "source": host, "target": guest, "read_only": read_only}
            for host, guest, read_only in mounts
        ]
        return _SandboxLaunch(
            image=self._image,
            policy=policy,
            driver_config={"docker": {"mounts": bind_mounts}},
            resources={"limits": {"cpu": str(self._cpus), "memory": f"{self._memory_mib}Mi"}},
        )

    @staticmethod
    def _gateway_network_rules(rules: dict[str, dict]) -> dict[str, dict]:
        return rules

    def _command_argv(self, command: str) -> list[str]:
        return ["sh", "-c", command]

    async def _running(self) -> tuple[OpenShellControlPlane, str]:
        await self.start()
        if self._name is None:
            raise SandboxInitError("The OpenShell sandbox stopped before the command could run")
        return self._plane(), self._name

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        plane, name = await self._running()
        if await self._sync(plane, name) == "narrower":
            # A change that takes something away has not loaded: running under the
            # old, wider policy would let through what the user has just refused.
            return ExecResult(stdout="", stderr=_NOT_NARROWED, exit_code=1)
        since = time.time()
        result = await self._run(plane, name, command, cwd, timeout, env)
        # The log is the sandbox's, not the command's: a refusal logged after the
        # command ended was some other process's, so the window closes there.
        ended = time.time() + _RELAY_CLOSE_SLACK
        denials = await self._denials(plane, name, since, wait=result.exit_code > 0, until=ended)
        return replace(result, denials=tuple(denials)) if denials else result

    async def sync_network(self) -> bool:
        """Bring the running sandbox's network policy up to its source; False when it is not running or did not load."""
        if self._name is None:
            return False
        return await self._sync_network(self._plane(), self._name)

    async def ready_network(self) -> bool:
        # A sandbox that is not running starts under the source as it stands.
        if self._name is None:
            return True
        return await self._sync(self._plane(), self._name) != "narrower"

    async def grant_network(self, grants: Sequence[NetworkGrant]) -> bool:
        """Open ``grants`` in this sandbox only, until it stops; False when it is not running or did not load.

        In a closed sandbox OpenShell's own proposal for a grant is approved
        where there is one, so the approval lands in OpenShell's history beside
        its prover's review; anything without a proposal yet, or whose approval
        fails, is merged as a rule of Raven's. The open sandbox has no
        proposals worth reading: the prover cannot review its policy.
        """
        if self._name is None:
            return False
        plane, name = self._plane(), self._name
        left = list(grants)
        if OPEN_RULE not in self._applied_policies:
            left = await self._approve_proposals(plane, name, left)
        if not left:
            return True
        # Under the lock: a sync in flight finishes with what it read before
        # these rules, and must not leave its source standing as if it had them.
        async with self._policy_lock:
            self._local_rules.update(grant_rules(left))
            self._last_source = None
            return await self._sync_locked(plane, name) == "loaded"

    async def _approve_proposals(
        self, plane: OpenShellControlPlane, name: str, grants: list[NetworkGrant]
    ) -> list[NetworkGrant]:
        """Approve OpenShell's proposal for each grant that has one; the grants left to merge."""
        try:
            proposals = await asyncio.to_thread(plane.draft_chunks, name)
        except Exception as exc:  # noqa: BLE001 - the merge is always there to fall back on
            logger.debug("Could not read OpenShell's proposals for sandbox %s: %s", name, exc)
            return grants
        left = []
        for grant in grants:
            # Only a proposal that opens exactly what was granted: one approved
            # in its place must not open another port, host, program or range.
            proposal = next(
                (
                    chunk
                    for chunk in proposals
                    if not chunk.widened
                    and chunk.binaries == (grant.binary,)
                    and chunk.targets == ((grant.host, grant.port),)
                ),
                None,
            )
            if proposal is None:
                left.append(grant)
                continue
            try:
                version = await asyncio.to_thread(plane.approve_chunk, name, proposal.id, proposal.review_token)
                loaded = await asyncio.to_thread(plane.wait_policy, name, version, _POLICY_WAIT_SECONDS)
            except Exception as exc:  # noqa: BLE001 - the merge is always there to fall back on
                logger.warning("Could not approve OpenShell's proposal for %s in sandbox %s: %s", grant, name, exc)
                loaded = False
            if not loaded:
                left.append(grant)
        return left

    async def _sync_network(self, plane: OpenShellControlPlane, name: str) -> bool:
        return await self._sync(plane, name) == "loaded"

    async def _sync(self, plane: OpenShellControlPlane, name: str) -> str:
        """Bring the policy up to its source: "loaded", or why not.

        "behind" when what did not load only adds rules, so the policy in force
        is narrower than the source; "narrower" when it removes or changes one,
        or the source cannot be read, so the policy in force may allow what the
        source no longer does. Either is retried before the next command: a
        merge that failed is sent again, and one the gateway took but the
        sandbox did not load in time is waited on again.
        """
        async with self._policy_lock:
            return await self._sync_locked(plane, name)

    async def _sync_locked(self, plane: OpenShellControlPlane, name: str) -> str:
        try:
            source = self._network_source()
        except Exception as exc:  # noqa: BLE001 - nothing is known of what the user allows now
            logger.warning("Could not read the network policy for OpenShell sandbox %s: %s", name, exc)
            return "narrower"
        if source is self._last_source and self._pending is None:
            return "loaded"
        desired = {**source, **self._local_rules}
        # Compared as dicts, not by a digest: the open rule's port list is one
        # shared object, so an unchanged policy compares without walking its
        # 65,535 ports, which serializing it on every command would.
        if desired == self._applied_policies:
            if self._pending is not None:
                version, failed = self._pending
                if not await self._loaded(plane, name, version, _POLICY_RECHECK_SECONDS):
                    return failed
                self._pending = None
            self._last_source = source
            return "loaded"
        add = {rule: body for rule, body in desired.items() if self._applied_policies.get(rule) != body}
        # A rule whose body changed is removed and added again: OpenShell merges
        # an added rule into one of the same name, so a narrowed rule sent as an
        # add alone would keep what it dropped.
        remove = [rule for rule in self._applied_policies if rule not in desired or rule in add]
        # A narrowing still unloaded stays one until a later version loads.
        narrowing = remove or (self._pending is not None and self._pending[1] == "narrower")
        failed = "narrower" if narrowing else "behind"
        try:
            version = await asyncio.to_thread(plane.merge_rules, name, self._gateway_network_rules(add), remove)
        except Exception as exc:  # noqa: BLE001 - retried before the next command
            logger.warning("Could not update the network policy of OpenShell sandbox %s: %s", name, exc)
            return failed
        # The gateway holds it from here; only its loading is left to wait for.
        self._applied_policies = desired
        self._pending = (version, failed)
        if not await self._loaded(plane, name, version, _POLICY_WAIT_SECONDS):
            return failed
        self._pending = None
        self._last_source = source
        return "loaded"

    async def _loaded(self, plane: OpenShellControlPlane, name: str, version: int, wait: float) -> bool:
        """Whether the sandbox loaded policy ``version`` within ``wait`` seconds."""
        try:
            loaded = await asyncio.to_thread(plane.wait_policy, name, version, wait)
        except Exception as exc:  # noqa: BLE001 - waited on again before the next command
            logger.warning("Could not read the network policy status of OpenShell sandbox %s: %s", name, exc)
            return False
        if not loaded:
            logger.warning("OpenShell sandbox %s did not load network policy version %s in time", name, version)
        return bool(loaded)

    async def denials_since(
        self, since: float, *, until: float | None = None, wait: bool = False
    ) -> list[NetworkDenial]:
        """Connections this sandbox refused since ``since``; none when it is not running.

        With ``wait``, the log is read again until each refusal names the
        program and the port, or the wait runs out: a long-lived process has
        no relay close to wait for.
        """
        if self._name is None:
            return []
        plane, name = self._plane(), self._name
        deadline = time.monotonic() + (_PROCESS_DENIAL_WAIT_SECONDS if wait else 0.0)
        denials: list[NetworkDenial] = []
        while True:
            try:
                lines = await asyncio.wait_for(asyncio.to_thread(plane.ocsf_lines, name, since), _DENIAL_READ_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - a missing denial list must not cost the call's result
                logger.debug("Could not read network denials for OpenShell sandbox %s: %s", name, exc)
                return denials
            denials = parse_denials(message for at, message in lines if until is None or at <= until)
            if (denials and all(denial.port is not None for denial in denials)) or time.monotonic() >= deadline:
                return denials
            await asyncio.sleep(_DENIAL_POLL_SECONDS)

    async def _denials(
        self, plane: OpenShellControlPlane, name: str, since: float, *, wait: bool, until: float | None = None
    ) -> list[NetworkDenial]:
        """The network denials logged for this sandbox from ``since`` to ``until``; none when the log cannot be read.

        With ``wait``, the log is read until the close of the command's relay has
        arrived, or until the wait runs out.
        """
        closed_after = time.time() - _RELAY_CLOSE_SLACK
        deadline = time.monotonic() + (_DENIAL_WAIT_SECONDS if wait else 0.0)
        denials: list[NetworkDenial] = []
        while True:
            try:
                lines = await asyncio.wait_for(asyncio.to_thread(plane.ocsf_lines, name, since), _DENIAL_READ_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - a missing denial list must not cost the command's result
                logger.debug("Could not read network denials for OpenShell sandbox %s: %s", name, exc)
                return denials
            denials = parse_denials(message for at, message in lines if until is None or at <= until)
            closed = any(at >= closed_after and _RELAY_CLOSED in message for at, message in lines)
            if closed or time.monotonic() >= deadline:
                return denials
            await asyncio.sleep(_DENIAL_POLL_SECONDS)

    async def _run(
        self,
        plane: OpenShellControlPlane,
        name: str,
        command: str,
        cwd: str | None,
        timeout: int | None,
        env: dict[str, str] | None,
    ) -> ExecResult:
        effective = self._default_timeout if timeout is None else timeout
        stream = await asyncio.to_thread(
            plane.exec,
            name,
            self._command_argv(command),
            workdir=self._mounts.translate_cwd(cwd),
            env=dict(env or {}),
            timeout_seconds=effective or None,
        )
        drain = asyncio.ensure_future(_drain_to_result(stream))
        started = asyncio.get_running_loop().time()
        try:
            # timeout=0 times out at once, as it does for the direct executor.
            result = await asyncio.wait_for(asyncio.shield(drain), effective)
        except asyncio.TimeoutError:
            # The gateway enforces the same budget and reports it as exit 124,
            # so the command is already over; give that report a moment to
            # arrive before the call is killed.
            receipt = await _collect(drain, _KILL_GRACE_SECONDS if effective > 0 else 0)
            stream.cancel()
            note = f"Command timed out after {effective}s"
            if receipt is None:
                return ExecResult(stdout="", stderr=note, exit_code=-1)
            if receipt.exit_code == _SERVER_TIMEOUT_EXIT:
                return ExecResult(
                    stdout=receipt.stdout, stderr=f"{receipt.stderr}\n{note}" if receipt.stderr else note, exit_code=-1
                )
            if receipt.exit_code < 0:
                return ExecResult(stdout=receipt.stdout, stderr=note, exit_code=-1)
            return receipt
        except asyncio.CancelledError:
            stream.cancel()
            drain.cancel()
            raise
        # The gateway enforces the timeout itself and reports it as exit 124;
        # only an exit at the deadline is that, a quick 124 is the command's own.
        if result.exit_code == _SERVER_TIMEOUT_EXIT and asyncio.get_running_loop().time() - started >= effective:
            note = f"Command timed out after {effective}s"
            return ExecResult(
                stdout=result.stdout, stderr=f"{result.stderr}\n{note}" if result.stderr else note, exit_code=-1
            )
        return result

    async def start_process(
        self,
        command: str,
        args: list[str],
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> tuple[Any, Any]:
        """Start a long-running process in the sandbox and bridge it to MCP SDK streams.

        ``command``, ``args``, ``env`` values and ``cwd`` are host paths; they
        are translated to their guest mounts here, and a cwd outside every
        mount is refused.
        """
        import anyio
        from mcp.shared.message import SessionMessage
        from mcp.types import JSONRPCMessage
        from pydantic import TypeAdapter

        workdir = self._mounts.translate_process_cwd(cwd)
        plane, name = await self._running()
        if await self._sync(plane, name) == "narrower":
            raise SandboxInitError(_NOT_STARTED)
        translate = self._mounts.translate_process_path
        argv = [translate(command), *(translate(arg) for arg in args)]
        guest_env = {key: translate(value) for key, value in (env or {}).items()}
        stream = await asyncio.to_thread(plane.interactive, name, argv, workdir=workdir, env=guest_env)
        self._processes.append(stream)

        loop = asyncio.get_running_loop()
        events: asyncio.Queue = asyncio.Queue()

        def pump() -> None:
            try:
                for event in stream:
                    loop.call_soon_threadsafe(events.put_nowait, event)
            except Exception as exc:
                loop.call_soon_threadsafe(events.put_nowait, ("error", exc))
            finally:
                loop.call_soon_threadsafe(events.put_nowait, ("end", None))

        threading.Thread(target=pump, name=f"openshell-{name}-{command}", daemon=True).start()

        rpc = TypeAdapter(JSONRPCMessage)
        read_send, read_recv = anyio.create_memory_object_stream(max_buffer_size=16)
        write_send, write_recv = anyio.create_memory_object_stream(max_buffer_size=16)

        async def reader() -> None:
            buffer = b""
            try:
                while True:
                    kind, payload = await events.get()
                    if kind == "stdout":
                        buffer += payload
                        while b"\n" in buffer:
                            line, buffer = buffer.split(b"\n", 1)
                            await self._forward(line, rpc, read_send, SessionMessage, command)
                    elif kind == "stderr":
                        for line in payload.decode("utf-8", errors="replace").splitlines():
                            if line.strip():
                                logger.warning("MCP server stderr [%s]: %s", command, line.strip())
                    elif kind == "error":
                        logger.error("MCP stream error [%s]: %s", command, payload)
                    elif kind == "end":
                        break
                if buffer.strip():
                    await self._forward(buffer, rpc, read_send, SessionMessage, command)
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                pass
            finally:
                await read_send.aclose()

        async def writer() -> None:
            try:
                async for message in write_recv:
                    rpc_message = message.message if isinstance(message, SessionMessage) else message
                    stream.write((rpc_message.model_dump_json(exclude_none=True, by_alias=True) + "\n").encode("utf-8"))
            except (anyio.ClosedResourceError, anyio.EndOfStream):
                pass
            finally:
                stream.close_input()
                await write_recv.aclose()

        self._tasks.extend([asyncio.create_task(reader()), asyncio.create_task(writer())])
        return read_recv, write_send

    @staticmethod
    async def _forward(line: bytes, rpc, read_send, session_message, command: str) -> None:
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            return
        try:
            message = rpc.validate_json(text)
        except Exception:
            logger.debug("MCP stdout [%s]: skipping non-JSON line %r", command, text[:80])
            return
        await read_send.send(session_message(message=message))

    async def stop(self) -> None:
        """Stop bridged processes and delete the sandbox in the background.

        Deletion blocks for seconds on the gateway, so it is not awaited here;
        ``drain_pending_deletes`` waits for it, and a sandbox orphaned by a
        crash is collected by the next process's ``start()``.
        """
        for stream in self._processes:
            stream.cancel()
        self._processes.clear()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        name, self._name = self._name, None
        plane = self._control_plane
        if name is not None and plane is not None:
            _spawn_delete(plane, name)
            logger.info("OpenShell sandbox %s stopping", name)
        self._let_go_of_plane()

    def _let_go_of_plane(self) -> None:
        """Release a plane this executor built, to close after every delete queued on it; a restart builds a fresh one.

        A plane handed in stays its caller's.
        """
        if self._owns_plane and self._control_plane is not None:
            plane, self._control_plane = self._control_plane, None
            _release_plane(plane)


# The gateway's ``SandboxPolicy`` gained a ``ui`` field the pinned Python SDK's
# ``sandbox.proto`` predates. MXC's Win32k lockdown otherwise kills console
# processes at DLL init, so the Windows launch names the policy and it is
# encoded below as the unknown field the gateway still decodes.
_UI_POLICY_FIELD = 7
_UI_CLIPBOARD_ACCESS = {"none": 1, "read": 2, "write": 3, "all": 4}


def _ui_policy_bytes(ui: dict) -> bytes:
    """Encode ``SandboxPolicy.ui`` (the gateway's ``UiPolicy``) as protobuf."""
    payload = b""
    if ui.get("allow_graphical_ui"):
        payload += b"\x08\x01"
    clipboard = _UI_CLIPBOARD_ACCESS.get(ui.get("clipboard", "none"))
    if clipboard is None:
        raise SandboxInitError(f"Unknown OpenShell UI clipboard policy: {ui.get('clipboard')!r}")
    payload += bytes((0x10, clipboard))
    if ui.get("allow_input_injection"):
        payload += b"\x18\x01"
    if len(payload) > 0x7F:
        raise SandboxInitError("The OpenShell UI policy is too large to encode.")
    return bytes(((_UI_POLICY_FIELD << 3) | 2, len(payload))) + payload


def build_sandbox_spec(*, image: str, policy: dict, driver_config: dict, resources: dict) -> Any:
    """The ``SandboxSpec`` proto for one sandbox; ``ParseDict`` fills the Struct-typed fields from dicts."""
    from google.protobuf.json_format import ParseDict
    from openshell._proto import openshell_pb2

    policy = dict(policy)
    ui = policy.pop("ui", None)
    spec = ParseDict(
        {
            "template": {"image": image, "driver_config": driver_config, "resources": resources},
            "policy": policy,
        },
        openshell_pb2.SandboxSpec(),
    )
    if ui:
        spec.policy.ParseFromString(spec.policy.SerializeToString() + _ui_policy_bytes(ui))
    if mxc := driver_config.get("mxc"):
        # An omitted command makes the gateway request a login TTY.
        spec.command.extend(mxc["command"])
    return spec


class _GrpcStream:
    """Adapts a server-streaming ``ExecSandboxEvent`` call to ``ExecStream``."""

    def __init__(self, call: Any, inputs: queue.Queue | None = None) -> None:
        self._call = call
        self._inputs = inputs

    def __iter__(self) -> Iterator[tuple[str, Any]]:
        for event in self._call:
            payload = event.WhichOneof("payload")
            if payload == "stdout":
                yield "stdout", bytes(event.stdout.data)
            elif payload == "stderr":
                yield "stderr", bytes(event.stderr.data)
            elif payload == "exit":
                yield "exit", int(event.exit.exit_code)

    def cancel(self) -> None:
        self._call.cancel()
        if self._inputs is not None:
            self._inputs.put(None)

    def write(self, data: bytes) -> None:
        if self._inputs is not None:
            self._inputs.put(data)

    def close_input(self) -> None:
        if self._inputs is not None:
            self._inputs.put(None)


class SDKControlPlane:
    """``OpenShellControlPlane`` over the ``openshell`` Python SDK and the CLI's registered gateway."""

    def __init__(self, *, gateway: str | None, workspace: str, client: Any = None) -> None:
        if client is None:
            try:
                from openshell import SandboxClient
                from openshell.sandbox import _resolve_active_cluster
            except ImportError as exc:
                raise SandboxInitError(
                    "The OpenShell SDK is not installed in this raven's environment. "
                    "Install the sandbox extra, then register a gateway with the openshell CLI."
                ) from exc
            from raven.sandbox.openshell_windows_runtime import MANAGED_GATEWAY

            gateway = gateway or _resolve_active_cluster()
            if gateway == MANAGED_GATEWAY:
                raise SandboxInitError(
                    f"This sandbox requires a Docker gateway. {MANAGED_GATEWAY} is a Windows MXC gateway."
                )
            client = SandboxClient.from_active_cluster(cluster=gateway)
        self._client = client
        self._workspace = workspace

    def close(self) -> None:
        """Release the client's gRPC channel and any OIDC refresher it holds."""
        self._client.close()

    def create(self, *, name, image, policy, driver_config, resources, labels) -> None:
        spec = build_sandbox_spec(image=image, policy=policy, driver_config=driver_config, resources=resources)
        self._client.create(workspace=self._workspace, spec=spec, name=name, labels=labels)

    def wait_ready(self, name: str, timeout_seconds: float) -> None:
        try:
            self._client.wait_ready(name, workspace=self._workspace, timeout_seconds=timeout_seconds)
        except Exception as exc:
            reasons = self._failed_conditions(name)
            raise RuntimeError(f"{exc}: {reasons}" if reasons else str(exc)) from exc

    def _failed_conditions(self, name: str) -> str:
        """The gateway's own account of why a sandbox is not ready; the SDK error omits it."""
        from openshell._proto import datamodel_pb2, openshell_pb2

        try:
            response = self._client._stub.GetSandbox(
                openshell_pb2.GetSandboxRequest(
                    workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace), name=name
                ),
                timeout=10,
            )
        except Exception:
            return ""
        return "; ".join(
            f"{c.reason}: {c.message}" for c in response.sandbox.status.conditions if c.status == "False" and c.message
        )

    def _request(self, name: str, argv: list[str], workdir: str, env: dict[str, str], timeout_seconds: int | None):
        from openshell._proto import datamodel_pb2, openshell_pb2

        request = openshell_pb2.ExecSandboxRequest(
            workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
            sandbox=name,
            command=list(argv),
            workdir=workdir,
            environment=dict(env),
            no_login_shell=True,
        )
        if timeout_seconds:
            request.execution_timeout.seconds = int(timeout_seconds)
        return request

    def exec(self, name, argv, *, workdir, env, timeout_seconds) -> ExecStream:
        request = self._request(name, argv, workdir, env, timeout_seconds)
        deadline = timeout_seconds + _TIMEOUT_GRACE_SECONDS if timeout_seconds else None
        # The SDK's own exec wrapper hides the call object; the raw stub keeps
        # ``cancel()``, which is what stops a timed-out or abandoned command.
        # The wrapper also resolves the replica that owns the sandbox and
        # retries an unrouted request there; the raw stub addresses the replica
        # this client is bound to, so the gateway runs as a single replica.
        return _GrpcStream(self._client._stub.ExecSandbox(request, timeout=deadline))

    def interactive(self, name, argv, *, workdir, env) -> InteractiveStream:
        from openshell._proto import openshell_pb2

        inputs: queue.Queue = queue.Queue()
        start = openshell_pb2.ExecSandboxInput(start=self._request(name, argv, workdir, env, None))

        def requests() -> Iterator[Any]:
            yield start
            while (data := inputs.get()) is not None:
                yield openshell_pb2.ExecSandboxInput(stdin=data)

        # The same single replica applies here: the SDK's wrapper would route
        # the session to the replica that owns the sandbox.
        return _GrpcStream(self._client._stub.ExecSandboxInteractive(requests()), inputs)

    def delete(self, name: str) -> None:
        self._client.delete(name, workspace=self._workspace, allow_missing=True)

    def list_labeled(self, selector: str) -> list[tuple[str, dict[str, str]]]:
        refs = self._client.list_all(workspace=self._workspace, label_selector=selector)
        return [(ref.name, dict(ref.labels)) for ref in refs]

    def merge_rules(self, name: str, add: dict[str, dict], remove: list[str]) -> int:
        """Remove, then add, named network rules in one policy update; returns the new policy version."""
        from google.protobuf.json_format import ParseDict
        from openshell._proto import datamodel_pb2, openshell_pb2, sandbox_pb2

        # Removals first, so a rule both removed and added is replaced, not dropped.
        operations = [
            openshell_pb2.PolicyMergeOperation(remove_rule=openshell_pb2.RemoveNetworkRule(rule_name=rule_name))
            for rule_name in remove
        ]
        operations += [
            openshell_pb2.PolicyMergeOperation(
                add_rule=openshell_pb2.AddNetworkRule(
                    rule_name=rule_name, rule=ParseDict(rule, sandbox_pb2.NetworkPolicyRule())
                )
            )
            for rule_name, rule in add.items()
        ]
        response = self._client._stub.UpdateConfig(
            openshell_pb2.UpdateConfigRequest(
                workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
                sandbox=name,
                merge_operations=operations,
            ),
            timeout=_POLICY_WAIT_SECONDS,
        )
        return int(response.version)

    def wait_policy(self, name: str, version: int, timeout: float) -> bool:
        """Whether the sandbox has loaded policy ``version`` within ``timeout``; False at once when it failed to."""
        from openshell._proto import datamodel_pb2, openshell_pb2

        deadline = time.monotonic() + timeout
        while True:
            status = self._client._stub.GetSandboxPolicyStatus(
                openshell_pb2.GetSandboxPolicyStatusRequest(
                    workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
                    sandbox=name,
                    version=version,
                ),
                timeout=_DENIAL_READ_TIMEOUT,
            )
            if status.active_version >= version:
                return True
            if status.revision.status == openshell_pb2.POLICY_STATUS_FAILED or time.monotonic() >= deadline:
                return False
            time.sleep(_POLICY_POLL_SECONDS)

    def draft_chunks(self, name: str) -> list[DraftChunk]:
        """The rules OpenShell has proposed for this sandbox and nobody has decided yet."""
        from openshell._proto import datamodel_pb2, openshell_pb2

        response = self._client._stub.GetDraftPolicy(
            openshell_pb2.GetDraftPolicyRequest(
                workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
                sandbox=name,
                status_filter="pending",
            ),
            timeout=_DENIAL_READ_TIMEOUT,
        )
        return [
            DraftChunk(
                id=chunk.id,
                binaries=tuple(binary.path for binary in chunk.proposed_rule.binaries),
                widened=_widened(chunk.proposed_rule),
                targets=tuple(
                    (endpoint.host, port)
                    for endpoint in chunk.proposed_rule.endpoints
                    for port in (list(endpoint.ports) or [endpoint.port])
                ),
                review_token=chunk.review_token,
            )
            for chunk in response.chunks
        ]

    def approve_chunk(self, name: str, chunk_id: str, review_token: str) -> int:
        """Approve one of OpenShell's proposals; returns the policy version it produced."""
        from openshell._proto import datamodel_pb2, openshell_pb2

        response = self._client._stub.ApproveDraftChunk(
            openshell_pb2.ApproveDraftChunkRequest(
                workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
                sandbox=name,
                chunk_id=chunk_id,
                review_token=review_token,
            ),
            timeout=30,
        )
        return response.policy_version

    def ocsf_lines(self, name: str, since: float) -> list[tuple[float, str]]:
        """The sandbox's OCSF log lines since ``since`` (epoch seconds), as event time and message."""
        from openshell._proto import datamodel_pb2, openshell_pb2

        request = openshell_pb2.GetSandboxLogsRequest(
            workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=self._workspace),
            sandbox=name,
            lines=500,
        )
        request.since_time.seconds = int(since)
        request.since_time.nanos = int((since - int(since)) * 1_000_000_000)
        response = self._client._stub.GetSandboxLogs(request, timeout=_DENIAL_READ_TIMEOUT)
        return [
            (line.event_time.ToMicroseconds() / 1_000_000, line.message)
            for line in response.logs
            if line.target == "ocsf"
        ]
