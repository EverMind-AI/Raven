"""Presets for the agents Mira runs, one row per agent, each reached through Raven's own shim.

Mira (https://mira.pro) launches third-party coding agents on the accounts
and model routes its user configured, from the Mira host running on the
machine. A row here is that agent as Mira runs it -- its model menu is
Mira's for that agent, the platform's models and the user's own keys beside
the agent's own -- which is a different agent to delegate to than the same
agent's own row in :mod:`raven.agent.subagent.presets`, launched on its own login.
That is why the two coexist: not two transports for one install, which the preset
table rules out, but two ways of paying for and routing one tool.

The command runs :mod:`raven.acp.mirasim` on the interpreter Raven itself runs
on, so ``{PYTHON}`` is expanded when a preset is read (see
:func:`raven.agent.subagent.presets.third_party_subagent_presets`). ``-P`` keeps
the launch directory -- the caller's working directory, which may itself be a
checkout of this repository -- off ``sys.path``, so the adapter that answers is the
installed one.

The roster comes from ``mirasim ui-cli --port <port> clis`` run against the
running Mira host, the list the user configures in Mira, cached and refreshed in
the background. A host reached only over a unix socket, which that command cannot
be pointed at, is listed through the adapter instead, falling back to the agents
earlier releases shipped when that read fails. A local host that is not running
or cannot be read yields no new roster: the previous snapshot is kept, a failed
read backs off before retrying, and unconfigured presets are omitted until a
host answers. Mira's ``echo`` row is a test stub that repeats its prompt, not an
agent to delegate to, and is left out.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from loguru import logger

from raven.agent.subagent.vendored_agents import _resolved_python
from raven.config.agent_names import MIRASIM_PRESET_PREFIX, is_mirasim_preset_name, mirasim_agent_id
from raven.utils.commands import command_argv, resolve_subagent_command

PRESET_PREFIX = MIRASIM_PRESET_PREFIX
CLIS_TIMEOUT_S = 60.0
"""How long ``mirasim ui-cli --port <port> clis`` may take for one refresh."""
AGENTS_TTL_S = 300.0
"""How long a read stands before the next roster read schedules a refresh."""
AGENTS_RETRY_S = 30.0
"""How long a failed read holds off the next attempt, counted from when the read ended."""

_TASKKILL_TIMEOUT_S = 5.0
REFRESH_JOIN_TIMEOUT_S = CLIS_TIMEOUT_S + _TASKKILL_TIMEOUT_S + 5.0
"""How long a caller waits for a refresh thread before serving the last snapshot."""
ENSURE_JOIN_TIMEOUT_S = 10.0
"""How long an ensure call waits for a roster refresh, when it waits at all."""


@dataclass(frozen=True)
class MiraAgent:
    """One agent row as ``mirasim ui-cli --port <port> clis`` reports it."""

    id: str
    label: str
    installed: bool = False


_NON_AGENT_IDS = frozenset({"echo"})
"""Rows Mira includes that are test stubs rather than agents to delegate to: `echo` repeats its prompt."""


MIRASIM_DESCRIPTIONS: dict[str, str] = {
    "claude": "Anthropic's agentic coding tool",
    "codex": "OpenAI's coding agent",
    "kimi": "Moonshot AI's coding assistant",
    "antigravity": "Google's agentic coding tool",
    "qwen": "Alibaba's Qwen coding assistant",
    "grok": "xAI's coding agent",
    "dsh": "DeepSeek Harness, a coding agent on DeepSeek models",
    "pi": "A coding agent CLI with read, bash, edit and write tools",
    "zcode": "Z.ai's ZCode coding agent",
    "minimax": "MiniMax's terminal coding agent",
    "opencode": "The open source coding agent",
}
"""What a known Mira agent is, for the roster line; an unknown agent falls back to its label."""

MIRASIM_FALLBACK_AGENTS: tuple[MiraAgent, ...] = (
    MiraAgent("claude", "Claude Code", True),
    MiraAgent("codex", "Codex", True),
    MiraAgent("kimi", "Kimi Code", True),
    MiraAgent("antigravity", "Antigravity", True),
    MiraAgent("qwen", "Qwen Code", True),
    MiraAgent("grok", "Grok Build", True),
    MiraAgent("dsh", "DSH", True),
    MiraAgent("pi", "Pi", True),
    MiraAgent("zcode", "ZCode CLI", True),
)
"""The agents earlier releases shipped statically, kept for a unix-socket host whose roster cannot be read.

A local host that is not running or whose read fails returns no roster instead; callers
that need a display name while Mira is offline read :func:`mirasim_fallback_row`."""

MIRASIM_LEGACY_NAMES: dict[str, str] = {
    "mirasim_claude": "Claude Code-Mirasim",
    "mirasim_codex": "Codex-Mirasim",
    "mirasim_kimi": "Kimi Code-Mirasim",
    "mirasim_antigravity": "Antigravity-Mirasim",
    "mirasim_qwen": "Qwen Code-Mirasim",
    "mirasim_grok": "Grok Build-Mirasim",
    "mirasim_dsh": "DSH-Mirasim",
    "mirasim_pi": "Pi-Mirasim",
    "mirasim_zcode": "ZCode CLI-Mirasim",
}
"""Preset key -> the display name it shipped under before the Mira rename.

Historical compatibility data for rows written by earlier releases, not the
current agent list -- that list is discovered from Mira."""

MIRASIM_EXECUTABLE = "mirasim"
"""Mira's CLI, as it is named on a PATH the owner put it on; the adapter never runs it (see :func:`presence`)."""
MIRASIM_INSTALL_HINT = "the Mira app from https://mira.pro/download"

_SNAPSHOT_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()
_SNAPSHOT: tuple[MiraAgent, ...] | None = None
_SNAPSHOT_AT = 0.0
_ATTEMPT_AT = 0.0
_REFRESH_THREAD: threading.Thread | None = None


def _row(key: str, agent: str, label: str, what: str | None = None) -> dict[str, Any]:
    description = f"{what}, run through Mira." if what else f"{label}, a coding agent run through Mira."
    return {
        "name": f"{label}-Mira",
        "preset": key,
        "kind": "acp",
        "description": description,
        "command": f"{{PYTHON}} -P -m raven.acp.mirasim --agent {agent}",
        # The first session waits on the host listing its agents, which it
        # answers progressively: measured at about two seconds, with the rows
        # probing every agent CLI on the machine. The budget covers the
        # adapter's own limits instead -- reaching the host (15 s at each place
        # that takes the connection and never answers; a port nothing listens
        # on refuses at once), then the agent list and the menus (60 s), twice
        # when the first list says the agent is not installed -- so a slow host
        # is refused by the adapter, saying why, rather than timed out as an
        # agent that hung.
        "readyTimeoutMs": 150000,
        # The Mira host takes no MCP servers for one session, so nothing
        # handed over could reach the agent. False is the one declaration that
        # withholds them and also tells the roster none arrive, so a DAG node's
        # `mcps` is reported as ignored rather than assumed. The withheld note,
        # which shows only when a row's own `mcps` names servers, gives
        # isolation as its reason: the one the field was written for.
        "sessionMcp": False,
    }


def _agent_key(agent: MiraAgent) -> str:
    return f"{PRESET_PREFIX}{agent.id}"


def _agent_row(agent: MiraAgent) -> dict[str, Any]:
    return _row(_agent_key(agent), agent.id, agent.label, MIRASIM_DESCRIPTIONS.get(agent.id))


def _parse_clis(output: str) -> tuple[MiraAgent, ...] | None:
    try:
        listed = json.loads(output)
    except ValueError:
        return None
    if not isinstance(listed, list):
        return None
    agents: list[MiraAgent] = []
    seen: set[str] = set()
    for row in listed:
        if not isinstance(row, dict):
            continue
        agent_id = row.get("id")
        if not isinstance(agent_id, str) or not is_mirasim_preset_name(f"{PRESET_PREFIX}{agent_id}"):
            continue
        if agent_id in _NON_AGENT_IDS:
            continue
        if agent_id in seen:
            continue
        seen.add(agent_id)
        label = row.get("label")
        label = label.strip() if isinstance(label, str) and label.strip() else agent_id
        agents.append(MiraAgent(agent_id, label, row.get("installed") is True))
    return tuple(agents)


def _mirasim_cli(env: Mapping[str, str], path: str | None) -> str | None:
    if found := shutil.which(MIRASIM_EXECUTABLE, path=path or env.get("PATH")):
        return found
    home = mirasim_home(env)
    if (found := launcher(home)) is not None:
        return str(found)
    return None


def _cli_port(env: Mapping[str, str]) -> int | None:
    named = env.get(HOST_ENV, "").strip()
    if named:
        if named.startswith("unix:"):
            return None
        _, _, port_text = named.rpartition(":")
        if port_text.isdigit() and 0 < int(port_text) < 65536:
            return int(port_text)
        return None
    for port in token_ports(env):
        if _listening(port):
            return port
    return None


def _kill_process_tree(proc: subprocess.Popen[bytes], *, windows: bool) -> None:
    """End the CLI and any descendants that inherited its files."""
    if windows:
        if proc.poll() is None:
            taskkill = shutil.which("taskkill")
            if taskkill:
                try:
                    subprocess.run(
                        [taskkill, "/T", "/F", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=_TASKKILL_TIMEOUT_S,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError):
        with contextlib.suppress(OSError):
            proc.kill()


def _run_cli(argv: list[str], env: Mapping[str, str]) -> tuple[int, str, str] | None:
    """Run one roster read without pipes that a timed-out descendant can hold open."""
    windows = os.name == "nt"
    out = tempfile.TemporaryFile()
    err = tempfile.TemporaryFile()
    try:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": out,
            "stderr": err,
            "env": env,
        }
        if windows:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
        try:
            returncode = proc.wait(timeout=CLIS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc, windows=windows)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=_TASKKILL_TIMEOUT_S)
            logger.debug("Mira did not say which agents it has within {:.0f}s", CLIS_TIMEOUT_S)
            return None
        out.seek(0)
        err.seek(0)
        return returncode, out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")
    finally:
        for stream in (out, err):
            with contextlib.suppress(OSError):
                stream.close()


def _uses_unix_socket(env: Mapping[str, str]) -> bool:
    named = env.get(HOST_ENV, "").strip()
    if named:
        return named.startswith("unix:")
    sock = remote_socket()
    try:
        return sock.is_socket() and _answers(sock)
    except OSError:
        return False


def _fetch_agents_over_socket(env: Mapping[str, str]) -> tuple[MiraAgent, ...]:
    try:
        argv = command_argv(resolve_subagent_command(CLIS_QUERY, python=_resolved_python(), subagent_dir=""))
        completed = _run_cli(argv, env)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.debug("Mira was not asked which agents it has: {}", exc)
        completed = None
    if completed is not None:
        returncode, stdout, stderr = completed
        if returncode == 0:
            agents = _parse_clis(stdout)
            if agents is not None:
                return agents
            logger.debug("Mira did not say which agents it has: unreadable answer")
        else:
            logger.debug("Mira did not say which agents it has: {}", stderr.strip())
    return MIRASIM_FALLBACK_AGENTS


def _fetch_agents() -> tuple[MiraAgent, ...] | None:
    from raven.agent.subagent.backends.env import login_shell_env

    try:
        login = login_shell_env()
    except Exception as exc:  # noqa: BLE001 - an unreadable shell must not sink the roster
        logger.debug("Mira was not asked which agents it has: {}", exc)
        return None
    env = dict(login)
    path = env.get("PATH")
    if _uses_unix_socket(env):
        return _fetch_agents_over_socket(env)
    if (port := _cli_port(env)) is None:
        if _mirasim_cli(env, path) is None:
            logger.debug("Mira was not asked which agents it has: mirasim is not installed")
        else:
            logger.debug("Mira was not asked which agents it has: no host is running")
        return None
    if (cli := _mirasim_cli(env, path)) is None:
        logger.debug("Mira was not asked which agents it has: mirasim is not installed")
        return None
    argv = [cli, "ui-cli", "--port", str(port), "clis"]
    try:
        completed = _run_cli(argv, env)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Mira was not asked which agents it has: {}", exc)
        return None
    if completed is None:
        return None
    returncode, stdout, stderr = completed
    if returncode != 0:
        logger.debug("Mira did not say which agents it has: {}", stderr.strip())
        return None
    agents = _parse_clis(stdout)
    if agents is None:
        logger.debug("Mira did not say which agents it has: unreadable answer")
    return agents


def _start_refresh_locked(*, force: bool = False) -> threading.Thread | None:
    global _REFRESH_THREAD
    thread = _REFRESH_THREAD
    if thread is not None and thread.is_alive():
        return thread
    now = time.monotonic()
    if not force and now - _ATTEMPT_AT < AGENTS_RETRY_S:
        return None
    thread = threading.Thread(target=_refresh_worker, name="mira-agents", daemon=True)
    _REFRESH_THREAD = thread
    thread.start()
    return thread


def _refresh_worker() -> None:
    global _SNAPSHOT, _SNAPSHOT_AT, _ATTEMPT_AT
    try:
        if not _FETCH_LOCK.acquire(blocking=False):
            return
        try:
            agents = _fetch_agents()
        finally:
            _FETCH_LOCK.release()
        with _SNAPSHOT_LOCK:
            if agents is not None:
                _SNAPSHOT = agents
                _SNAPSHOT_AT = time.monotonic()
    except Exception as exc:  # noqa: BLE001 - a background refresh must never escape its thread
        logger.debug("Mira did not say which agents it has: {}", exc)
    finally:
        with _SNAPSHOT_LOCK:
            _ATTEMPT_AT = time.monotonic()


def _settle_refresh(thread: threading.Thread, *, timed_out: bool, timeout: float) -> tuple[MiraAgent, ...]:
    global _REFRESH_THREAD
    if timed_out:
        logger.warning("Mira roster refresh did not finish within {:.0f}s", timeout)
    with _SNAPSHOT_LOCK:
        if timed_out and _REFRESH_THREAD is thread:
            _REFRESH_THREAD = None
        return _SNAPSHOT or ()


def _prepare_ensure(*, force: bool) -> tuple[tuple[MiraAgent, ...] | None, threading.Thread | None]:
    """Either the roster to serve now, or the refresh thread a caller should join."""
    with _SNAPSHOT_LOCK:
        now = time.monotonic()
        snapshot = _SNAPSHOT
        if not force and snapshot is not None:
            if now - _SNAPSHOT_AT >= AGENTS_TTL_S:
                _start_refresh_locked()
            return snapshot, None
        thread = _start_refresh_locked(force=force)
        if thread is None:
            return snapshot or (), None
        return None, thread


def mira_agents() -> tuple[MiraAgent, ...]:
    """The last roster Mira reported, starting a background refresh when it is stale."""
    with _SNAPSHOT_LOCK:
        now = time.monotonic()
        snapshot = _SNAPSHOT
        if snapshot is None or now - _SNAPSHOT_AT >= AGENTS_TTL_S:
            _start_refresh_locked()
        return snapshot or ()


def refresh_agents(*, force: bool = False) -> tuple[MiraAgent, ...]:
    """Read Mira's roster now, returning the snapshot whether or not the read succeeded."""
    with _SNAPSHOT_LOCK:
        now = time.monotonic()
        snapshot = _SNAPSHOT
        if not force and snapshot is not None and now - _SNAPSHOT_AT < AGENTS_TTL_S:
            return snapshot
        thread = _start_refresh_locked(force=force)
        if thread is None:
            return snapshot or ()
    thread.join(timeout=REFRESH_JOIN_TIMEOUT_S)
    return _settle_refresh(thread, timed_out=thread.is_alive(), timeout=REFRESH_JOIN_TIMEOUT_S)


async def ensure_agents(*, force: bool = False) -> tuple[MiraAgent, ...]:
    """Return the roster, serving a stale snapshot while its refresh runs in the background.

    Only a call with no snapshot at all (or an explicit ``force``) waits for the
    read, bounded by :data:`ENSURE_JOIN_TIMEOUT_S`.
    """
    ready, thread = _prepare_ensure(force=force)
    if ready is not None:
        return ready
    if thread is None:
        return ()
    await asyncio.to_thread(thread.join, ENSURE_JOIN_TIMEOUT_S)
    return _settle_refresh(thread, timed_out=thread.is_alive(), timeout=ENSURE_JOIN_TIMEOUT_S)


def ensure_agents_sync(*, force: bool = False) -> tuple[MiraAgent, ...]:
    """Synchronous counterpart of :func:`ensure_agents` for tool-side readers."""
    ready, thread = _prepare_ensure(force=force)
    if ready is not None:
        return ready
    if thread is None:
        return ()
    thread.join(ENSURE_JOIN_TIMEOUT_S)
    return _settle_refresh(thread, timed_out=thread.is_alive(), timeout=ENSURE_JOIN_TIMEOUT_S)


def mirasim_rows() -> dict[str, dict[str, Any]]:
    """The Mira presets as wire-shaped rows, keyed by ``mirasim_<agent-id>``."""
    return {_agent_key(agent): _agent_row(agent) for agent in mira_agents()}


def mirasim_row(preset: str) -> dict[str, Any] | None:
    """One Mira preset row by key, or ``None`` when Mira does not list that agent."""
    agent_id = mirasim_agent_id(preset)
    if not agent_id:
        return None
    agent = next((agent for agent in mira_agents() if agent.id == agent_id), None)
    return _agent_row(agent) if agent is not None else None


def mirasim_fallback_row(preset: object) -> dict[str, Any] | None:
    """The shipped row for one of the nine earlier agents, or ``None`` for another key.

    For a caller that still presents a stored row while no roster is available.
    """
    agent_id = mirasim_agent_id(preset)
    if not agent_id:
        return None
    agent = next((candidate for candidate in MIRASIM_FALLBACK_AGENTS if candidate.id == agent_id), None)
    return _agent_row(agent) if agent is not None else None


def mirasim_fallback_rows() -> dict[str, dict[str, Any]]:
    """The nine earlier shipped rows, keyed like :func:`mirasim_rows`."""
    return {_agent_key(agent): _agent_row(agent) for agent in MIRASIM_FALLBACK_AGENTS}


INSTALLED_QUERY = "{PYTHON} -P -m raven.acp.mirasim --installed"
CLIS_QUERY = "{PYTHON} -P -m raven.acp.mirasim --clis"
"""The adapter's read of the host's agent rows, for a host `mirasim ui-cli --port <port> clis` cannot address."""

INSTALLED_NO_HOST_EXIT = 3
"""The exit status of ``--installed`` when no Mira host could be reached to ask."""

HOST_ENV = "RAVEN_MIRASIM_HOST"
HOST_ENV_KEYS = (HOST_ENV, "MIRASIM_HOME")
"""The variables the adapter finds its host by (``raven.acp.mirasim.host``).

A row whose ``env`` sets one looks for a host of its own, which a question asked
in the login shell's environment says nothing about."""

INSTALLED_TIMEOUT_S = 60.0
"""How long the question may take: the host listing its agents, under the
presets' own ``readyTimeoutMs`` for the same work."""

DESKTOP_PORT = 4970
"""The loopback port the installed desktop app's host listens on, the first port the adapter tries.

Spelled here as well as in ``raven.acp.mirasim.host`` (pinned equal by a test), like :data:`SERVE_PORT`,
:data:`TOKEN_FILE` and the order of :func:`token_ports`: this package may not import the adapter, a served
surface, and the probe that reads these presets has to find the host without it."""

SERVE_PORT = 4939
"""Where ``mirasim serve`` listens unless told another port, the second port the adapter tries."""

TOKEN_FILE = re.compile(r"local-([1-9][0-9]{0,4})\.token")
"""The name a host gives the file it writes its token in, under ``run/``, after the port it bound."""

LAUNCHER = ("bin", "mirasim")
"""Where Mira writes its CLI under its state directory, at every start of its host.

It puts that directory on no PATH (measured on macOS against 0.0.571 to 0.0.585: nothing in the shell rc
files, nothing under ``/etc/paths.d``, no command of its own that would), so the launcher is the sign that
Mira is installed when no host is up, and ``mirasim`` on the login shell's PATH is one the owner made."""

LAUNCHER_SUFFIXES = ("", ".cmd", ".exe")
"""The names the launcher may go by: bare on POSIX, and with the extension a Windows command carries."""

REMOTE_SERVERS = ("servers",)
REMOTE_START = ("current", "start.sh")
"""What a Mira server installed on this machine over ssh leaves under :func:`remote_root` while it is
installed: the versions delivered, and the start script of the one in use. The desktop client that
delivers it (read off its 0.0.587 bundle) runs the server from there, keeps ``run/server.pid``,
``run/server.sock`` and ``run/server.version`` while it is up, and removes those three when it stops it;
a server that is killed, or loses its machine to a reboot, leaves them behind."""

Presence = Literal["running", "installed", "absent"]


def holds_legacy_name(name: str, preset: str | None, key: str) -> bool:
    """Whether a row under ``name`` and ``preset`` holds ``key``'s old shipped name.

    A hand-written row may carry the old name and no ``preset`` at all; a row
    under that name with another preset is a different agent, and this answers
    no for it. The roster withholds a preset by this rule, and the boot's
    capability backfill skips one by the same rule, so a name alone never
    settles whether a row is that preset.
    """
    legacy = MIRASIM_LEGACY_NAMES.get(key)
    if legacy is None or preset not in (None, key):
        return False
    return name == legacy


def mirasim_home(env: Mapping[str, str]) -> Path:
    """Mira's state directory as the adapter reads it: ``MIRASIM_HOME``, else ``~/.mirasim``."""
    named = env.get("MIRASIM_HOME", "").strip()
    return Path(named).expanduser() if named else Path.home() / ".mirasim"


def remote_root() -> Path:
    """Where Mira's desktop client installs and runs its server on a machine it reaches over ssh."""
    return Path.home() / ".mirasim-remote"


def remote_socket() -> Path:
    """Where the host Mira runs on a machine it reaches over ssh listens, as the adapter looks for it."""
    return remote_root() / "run" / "server.sock"


def remote_install() -> Path | None:
    """A sign that a Mira server was installed on this machine over ssh, or ``None``.

    The start script of the server in use, else a delivered version, else what a server that died left
    under ``run/`` (:data:`REMOTE_START`, :data:`REMOTE_SERVERS`); none of it is a host to reach.
    """
    root = remote_root()
    start = root.joinpath(*REMOTE_START)
    if start.is_file():
        return start
    with contextlib.suppress(OSError):
        for versions in (root.joinpath(*REMOTE_SERVERS),):
            if any(versions.iterdir()):
                return versions
    if (root / "run" / "server.sock").exists() or (root / "run" / "server.pid").is_file():
        return root
    return None


def launcher(home: Path) -> Path | None:
    """The CLI Mira wrote under ``home``, by whichever name this platform gives it, or ``None``."""
    base = home.joinpath(*LAUNCHER)
    for suffix in LAUNCHER_SUFFIXES:
        candidate = base.with_name(base.name + suffix)
        if candidate.is_file():
            return candidate
    return None


def token_file(env: Mapping[str, str], port: int | None = None) -> Path:
    """Where the host on ``port`` (the desktop app's by default) writes its access token for local clients."""
    return mirasim_home(env) / "run" / f"local-{DESKTOP_PORT if port is None else port}.token"


def port_token(port: int, env: Mapping[str, str]) -> str | None:
    """The token in that file, read as the adapter reads it: stripped, and a blank file is no token."""
    try:
        token = token_file(env, port).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def _token_files(env: Mapping[str, str]) -> list[str]:
    try:
        return [name for name in os.listdir(mirasim_home(env) / "run") if TOKEN_FILE.fullmatch(name)]
    except OSError:
        return []


def token_ports(env: Mapping[str, str]) -> list[int]:
    """The ports a host wrote its token for, in the order the adapter tries them: the desktop app's,
    ``mirasim serve``'s, then the rest in ascending order; a blank file's port is not one to try."""
    ports = {int(found.group(1)) for name in _token_files(env) if (found := TOKEN_FILE.fullmatch(name))}
    ordered = sorted(
        (port for port in ports if port < 65536), key=lambda port: (port != DESKTOP_PORT, port != SERVE_PORT, port)
    )
    return [port for port in ordered if port_token(port, env) is not None]


def _listening(port: int) -> bool:
    """Whether something answers on this computer's loopback ``port``.

    The token file alone cannot say: the host removes it when it leaves and
    leaves it behind when it is killed (measured against 0.0.571: a SIGTERM
    empties ``run/``, a SIGKILL does not), so the file is evidence of an
    install, and only an open port of a host.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _answers(sock: Path) -> bool:
    """Whether a host answers at the unix socket ``sock``: a bounded connect, as :func:`_listening` for the port.

    The file alone cannot say here either: a server that is killed, or loses its machine to a reboot,
    leaves its socket on disk, and Mira's own start script treats that as the ordinary case -- it
    removes the socket before every start and counts the server running only with its pid alive beside
    one. So the file is evidence of an install, and only a connect that is accepted is a host.
    """
    family = getattr(socket, "AF_UNIX", None)
    if family is None:
        return False
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            probe.connect(str(sock))
            return True
    except OSError:
        return False


def presence(env: Mapping[str, str], *, path: str | None) -> tuple[Presence, str]:
    """Whether Mira is on this computer, as the adapter would find its host, and where.

    ``running`` when there is a host to reach, in the order the adapter looks: one named in
    ``RAVEN_MIRASIM_HOST``, the socket of a server Mira runs here over ssh when it answers, or the
    first port with its token written that something listens on (:func:`token_ports`). ``installed``
    when Mira is here but no host is up: the launcher under its home, ``mirasim`` on ``path`` (the
    login shell's PATH), a server installed over ssh, or token files nothing answers behind. ``absent``
    otherwise.
    The adapter itself runs no executable, so none is asked after: what a row needs is the host, and what
    its reader needs to hear is which of the three this is. ``env`` is the environment the row's adapter
    would be launched in.
    """
    if env.get(HOST_ENV, "").strip():
        return "running", f"the host named in {HOST_ENV}"
    sock = remote_socket()
    with contextlib.suppress(OSError):
        if sock.is_socket() and _answers(sock):
            return "running", str(sock)
    home = mirasim_home(env)
    token_written = bool(_token_files(env))
    for port in token_ports(env):
        if _listening(port):
            return "running", f"127.0.0.1:{port}"
    if (found := launcher(home)) is not None:
        return "installed", str(found)
    if on_path := shutil.which(MIRASIM_EXECUTABLE, path=path or None):
        return "installed", on_path
    if (remote := remote_install()) is not None:
        return "installed", str(remote)
    if token_written:
        return "installed", str(home)
    return "absent", ""


async def installed_agents(*, path: str | None) -> frozenset[str] | None:
    """The agents Mira has installed, asked once through the adapter; ``None`` when it could not say.

    Asked before the boot handshakes the presets nobody has connected yet. One
    whose agent Mira lacks refuses its session, the boot keeps no preset's
    failure, and so it was handshaken again at every start for nothing. With no
    host running at all, none is installed as far as a handshake could tell --
    each would fail on that same missing host -- so the answer is empty. A host
    that does not answer in time is ``None``, which leaves it to the handshake.

    Asked in the environment the presets' adapters are launched in, the login
    shell's, so a ``RAVEN_MIRASIM_HOST`` set there is the one both read (a row
    that sets one in its own ``env`` is answered for by its own handshake).
    ``path`` is the login shell's PATH, the one the presets' own check for
    ``mirasim`` resolves against.
    """
    from raven.agent.subagent.backends.env import login_shell_env

    argv = command_argv(resolve_subagent_command(INSTALLED_QUERY, python=_resolved_python(), subagent_dir=""))
    login = await asyncio.to_thread(login_shell_env)
    env = {**login, "PATH": path} if path else dict(login)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except OSError as exc:
        logger.debug("Mira was not asked which agents it has: {}", exc)
        return None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), INSTALLED_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        logger.debug("Mira did not say which agents it has within {:.0f}s", INSTALLED_TIMEOUT_S)
        return None
    if proc.returncode == INSTALLED_NO_HOST_EXIT:
        logger.debug("Mira lists no agents: {}", err.decode("utf-8", "replace").strip())
        return frozenset()
    if proc.returncode != 0:
        logger.debug("Mira did not say which agents it has: {}", err.decode("utf-8", "replace").strip())
        return None
    try:
        listed = json.loads(out)
    except ValueError:
        return None
    if not isinstance(listed, list) or not all(isinstance(agent, str) for agent in listed):
        return None
    return frozenset(listed)


__all__ = [
    "AGENTS_RETRY_S",
    "AGENTS_TTL_S",
    "CLIS_QUERY",
    "CLIS_TIMEOUT_S",
    "DESKTOP_PORT",
    "ENSURE_JOIN_TIMEOUT_S",
    "HOST_ENV",
    "HOST_ENV_KEYS",
    "INSTALLED_QUERY",
    "LAUNCHER",
    "LAUNCHER_SUFFIXES",
    "MIRASIM_DESCRIPTIONS",
    "MIRASIM_EXECUTABLE",
    "MIRASIM_FALLBACK_AGENTS",
    "MIRASIM_INSTALL_HINT",
    "MIRASIM_LEGACY_NAMES",
    "MiraAgent",
    "PRESET_PREFIX",
    "REMOTE_SERVERS",
    "REMOTE_START",
    "REFRESH_JOIN_TIMEOUT_S",
    "SERVE_PORT",
    "TOKEN_FILE",
    "ensure_agents",
    "ensure_agents_sync",
    "holds_legacy_name",
    "installed_agents",
    "launcher",
    "mira_agents",
    "mirasim_fallback_row",
    "mirasim_fallback_rows",
    "mirasim_home",
    "mirasim_row",
    "mirasim_rows",
    "port_token",
    "presence",
    "refresh_agents",
    "remote_install",
    "remote_root",
    "remote_socket",
    "token_file",
    "token_ports",
]
