"""Fetch the package an ``npx`` launch names before its handshake, in a process nothing here ends.

``npx -y <spec>`` downloads ``<spec>`` into npm's npx cache on first use and only
then starts it, so the first launch of an npx-run adapter spends what should be its
handshake downloading -- 288 MB for the Claude Code adapter. npm writes the cache
entry's own ``package.json`` last, after every package is unpacked, and an agent is
ended with SIGKILL, which npm cannot catch to roll its install back. A launch ended
in between leaves the entry holding the package and no ``package.json``, and from
npm 11.2 every later ``npx`` of an exact-version spec finds the package, skips the
install, fails to read that ``package.json`` and exits 254 (measured on npm 11.18.0,
2026-10-23). The entry never recovers on its own; `incomplete_entry` reads npm's
report of one.

So a launch fetches first, with an ``npx`` of its own that installs the package and
runs nothing (``node -e 0``), and starts the agent once that has finished. Nothing
here ever signals the fetch: it runs in a session of its own, without the host's
mark or the wrapper that ties an agent to its host (`leftovers`), writes to an
anonymous file rather than to a pipe a dying host would close under it, and is a
plain ``Popen`` because an asyncio subprocess transport kills a child it still holds
when it closes. A caller that stops waiting -- a timeout, a cancelled connect, Raven
exiting -- leaves it to finish, and the next launch finds the package complete.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import IO, NamedTuple

from loguru import logger

from raven.acp_client import leftovers
from raven.acp_client.protocol import AcpConnectionError
from raven.utils import mirrors
from raven.utils.commands import command_argv
from raven.utils.install_process import resource_busy, start_install_process, target_complete

_NPX_NAMES = frozenset({"npx", "npx.cmd", "npx.exe"})
_YES = frozenset({"-y", "--yes"})

# A registry package by its npm name, `name` or `@scope/name`, with an optional exact
# version or tag. npx names anything else by something other than the word itself (a
# directory or tarball by its resolved path, a git or GitHub spec by what it resolves
# to), and a range or a word no npm name spells is left to the launch as it stands.
_REGISTRY_SPEC = re.compile(
    r"^(?!.*\.(?:tgz|tar|tar\.gz)$)(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*(?:@[a-z0-9][a-z0-9.+_-]*)?$",
    re.IGNORECASE,
)

# npm 11.2+ reading the package.json of an npx entry that has none.
_INCOMPLETE_ENTRY = re.compile(
    r"Could not read package\.json: Error: ENOENT: no such file or directory, open "
    r"'(?P<directory>[^'\n]*[\\/]_npx[\\/](?P<key>[0-9a-f]{16}))[\\/]package\.json'"
)

# npm's own report of a failed fetch, as npm prints it before exiting: the code
# on a line of its own, then (for a network failure) lines headed "network".
# `npm error` is npm 10, `npm ERR!` npm 9 and older; both measured 2026-09-23
# against an unreachable and an unresolvable registry, npm 10.9.8 and 9.9.4.
# A line that follows Raven's own "stderr tail: " marker counts too: that is the
# shape a registered machine's node relays the report in, where the code line is
# no longer first on its line.
_NPM_CODE = re.compile(r"(?:^|(?<=stderr tail: ))npm (?:ERR!|error) code (\S+)", re.MULTILINE)
_NPM_NETWORK = re.compile(r"^npm (?:ERR!|error) network ", re.MULTILINE)
# The codes that mean the registry could not be reached or would not serve the
# package: the network, TLS in front of it, or the registry's own answer (the
# E<status> codes, and ETARGET for a mirror that lacks the pinned version). A
# local failure -- EACCES on the cache, ENOSPC -- is deliberately not here: no
# network, registry or proxy setting fixes it, and a mirror is not tried for it.
_NPM_FETCH_CODES = frozenset(
    {
        "ECONNREFUSED",
        "ECONNRESET",
        "FETCH_ERROR",
        "ECONNABORTED",
        "ENOTFOUND",
        "EAI_AGAIN",
        "ETIMEDOUT",
        "EHOSTUNREACH",
        "ENETUNREACH",
        "ENETDOWN",
        "EPROTO",
        "ERR_SOCKET_TIMEOUT",
        "ETARGET",
        "EINTEGRITY",
        "CERT_HAS_EXPIRED",
        "SELF_SIGNED_CERT_IN_CHAIN",
        "DEPTH_ZERO_SELF_SIGNED_CERT",
        "UNABLE_TO_GET_ISSUER_CERT",
        "UNABLE_TO_GET_ISSUER_CERT_LOCALLY",
        "UNABLE_TO_VERIFY_LEAF_SIGNATURE",
        "ERR_TLS_CERT_ALTNAME_INVALID",
    }
)
_NPM_STATUS_CODE = re.compile(r"E\d{3}")

_POLL_S = 0.1
_NPM_CONFIG_TIMEOUT_S = 15.0
_STDERR_TAIL = 400

_fetches: dict[str, asyncio.Task[None]] = {}


class IncompleteEntry(NamedTuple):
    """An npx cache entry left holding its package and no ``package.json``."""

    directory: str
    key: str

    @property
    def clear_command(self) -> str:
        """npm's own command for removing this one entry, which npm 11.2 brought with the failure it fixes."""
        return f"npm cache npx rm {self.key}"


def fetchable_package(argv: Sequence[str]) -> str | None:
    """The one registry package ``argv`` has npx fetch and run, or ``None`` when the fetch is npx's own.

    Only ``npx [-y|--yes]... <spec> [args...]``, the shape every preset uses. Any
    other option before the spec can change what npx resolves (``--registry``,
    ``--package``), and the fetch has to resolve exactly what the launch will, so a
    launch carrying one keeps fetching inside its handshake as it always has.
    """
    if len(argv) < 2 or os.path.basename(argv[0]).lower() not in _NPX_NAMES:
        return None
    for word in argv[1:]:
        if word in _YES:
            continue
        if word.startswith("-"):
            return None
        return word if _REGISTRY_SPEC.match(word) else None
    return None


def cache_key(spec: str) -> str:
    """The name npx gives the cache entry of a launch of ``spec`` alone: its sha512, cut to 16 hex digits."""
    return hashlib.sha512(spec.encode("utf-8")).hexdigest()[:16]


def incomplete_entry(text: str) -> IncompleteEntry | None:
    """The npx entry npm reports holding a package and no ``package.json``, if ``text`` is that report."""
    match = _INCOMPLETE_ENTRY.search(text or "")
    return IncompleteEntry(match["directory"], match["key"]) if match else None


def fetch_failure_code(stderr: str) -> str | None:
    """npm's own error code when the registry would not serve the package, else ``None``.

    ``"network"`` stands for a report that named no code but said the network
    was what failed. Evidence rather than inference: only npm's own line counts,
    so a registry that answered with a version it does not have (``ETARGET``) is
    included and a local failure (``EACCES`` on the cache) is not.
    """
    text = stderr or ""
    for match in _NPM_CODE.finditer(text):
        code = match.group(1)
        if code in _NPM_FETCH_CODES or _NPM_STATUS_CODE.fullmatch(code):
            return code
    if _NPM_NETWORK.search(text):
        return "network"
    return None


async def ensure_fetched(
    name: str, command: str | Sequence[str], *, env: Mapping[str, str] | None, cwd: str | None
) -> None:
    """Have npx hold the package a launch of ``command`` names, fetching it first when it does not.

    Returns at once for a command that is not a plain npx launch
    (`fetchable_package`) and for a package whose npx entry is complete. Otherwise
    it waits for the fetch -- the one already running for that entry, if any -- and
    raises :class:`AcpConnectionError` carrying npm's own words when the fetch fails.
    ``env`` is the launch's own, laid over the login shell's as the launch lays it.
    A caller cancelled while it waits stops waiting; the fetch goes on.

    The mirror is asked before the fetch, in the same order the launch asks it:
    the fetch goes to the default registry, the very one the decision is about,
    and would fail before the decision could answer. An npx launch the mirror
    took over is started from what the mirror installed, and there is nothing
    left for npx to fetch. The question is asked only where a fetch is about to
    happen, so a warm cache costs nothing.
    """
    try:
        argv = command_argv(command) if isinstance(command, str) else [str(word) for word in command]
    except ValueError:
        return
    spec = fetchable_package(argv)
    if spec is None:
        return
    fetch_env = await asyncio.to_thread(_fetch_env, env)
    root = await asyncio.to_thread(_npm_cache_root, fetch_env, cwd)
    entry = root / "_npx" / cache_key(spec) if root is not None else None
    if entry is not None and _complete(entry, spec) and not resource_busy(_resource(root, spec)):
        return
    decided = await mirrors.package_launch_async(argv, fetch_env, cwd)
    if fetchable_package(decided) is None:
        return
    argv = decided
    loop = asyncio.get_running_loop()
    key = str(entry) if entry is not None else f"{spec}\0{fetch_env.get('PATH', '')}"
    job = _fetches.get(key)
    if job is None or job.done() or job.get_loop() is not loop:
        job = loop.create_task(_fetch(name, argv[0], spec, env=fetch_env, cwd=cwd), name=f"npx-fetch-{spec}")
        _fetches[key] = job
        job.add_done_callback(partial(_forget, key))
    await asyncio.shield(job)


def _npx_target(entry: Path, spec: str) -> dict:
    from raven.utils.install_components import adapter_components

    name, separator, version = spec.rpartition("@")
    if not separator or not name:
        name, version = spec, ""
    exact = version if re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?", version) else None
    target = {
        "manifest": str(entry / "node_modules" / name / "package.json"),
        "name": name,
        "version": exact,
        "require_bins": True,
        "entry_manifest": str(entry / "package.json"),
        "pending_file": str(entry.parents[1] / "_raven_locks" / f"{cache_key(spec)}.pending"),
        "resource": str(_resource(entry.parents[1], spec)),
    }
    components = adapter_components(spec)
    if components or spec == "pi-acp@0.0.36":
        target.update(components=components, boundary=str(entry), repair_tree=str(entry / "node_modules"))
    return target


def _resource(root: Path, spec: str) -> Path:
    return root / "_raven_locks" / f"{cache_key(spec)}.lock"


def _complete(entry: Path, spec: str) -> bool:
    return target_complete(_npx_target(entry, spec))


def cache_status(command: str | Sequence[str], *, env: Mapping[str, str] | None, cwd: str | None) -> dict:
    """Read the actual launch cache and shared downloader lock without fetching a package."""
    argv = command_argv(command) if isinstance(command, str) else list(command)
    spec = fetchable_package(argv)
    root = _npm_cache_root(_fetch_env(env), cwd) if spec else None
    entry = root / "_npx" / cache_key(spec) if root is not None and spec else None
    busy = resource_busy(_resource(root, spec)) if entry else False
    return {
        "entry": entry,
        "target": _npx_target(entry, spec) if entry is not None and spec else None,
        "complete": _complete(entry, spec) and not busy if entry else False,
        "running": busy,
    }


def _forget(key: str, job: asyncio.Task[None]) -> None:
    if _fetches.get(key) is job:
        del _fetches[key]
    if not job.cancelled():
        job.exception()


def _fetch_env(env: Mapping[str, str] | None) -> dict[str, str]:
    from raven.agent.subagent.backends.env import login_shell_env

    return leftovers.unmarked({**login_shell_env(), **(env or {})})


def _npm_cache_root(env: Mapping[str, str], cwd: str | None = None) -> Path | None:
    """The cache npm uses for a process started with ``env``: ``npm_config_cache``, else npm's own answer.

    npm also reads the setting from its config files, so short of the variable the
    answer is asked of npm in the launch directory, and the platform's default stands
    in when npm cannot say.
    """
    settings = {key.lower(): value for key, value in env.items() if key.lower().startswith("npm_config_")}
    if settings.get("npm_config_cache"):
        return _absolute_cache(settings["npm_config_cache"], env, cwd)
    root = _ask_npm_for_its_cache(env, cwd) or _default_cache_root(env)
    return _absolute_cache(str(root), env, cwd) if root is not None else None


def _absolute_cache(value: str, env: Mapping[str, str], cwd: str | None) -> Path:
    if value == "~" or value.startswith("~/") or value.startswith("~\\"):
        home = env.get("USERPROFILE") if os.name == "nt" else env.get("HOME")
        if not home:
            raise ValueError("the launch environment has no home for its npm cache")
        value = str(Path(home) / value[2:]) if value != "~" else home
    path = Path(value)
    return (path if path.is_absolute() else Path(cwd or os.getcwd()) / path).resolve()


def _ask_npm_for_its_cache(env: Mapping[str, str], cwd: str | None = None) -> Path | None:
    from raven.agent.subagent.backends.env import resolve_program

    npm = shutil.which("npm", path=env.get("PATH"))
    if npm is None:
        return None
    query = {**env, "npm_config_update_notifier": "false"}
    try:
        done = subprocess.run(
            resolve_program([npm, "config", "get", "cache"], query, batch_files=True),
            env=query,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_NPM_CONFIG_TIMEOUT_S,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.debug("npx fetch: `npm config get cache` did not answer: {}", exc)
        return None
    answer = done.stdout.strip().splitlines()
    return Path(answer[-1].strip()) if done.returncode == 0 and answer and answer[-1].strip() else None


def _default_cache_root(env: Mapping[str, str]) -> Path | None:
    if sys.platform == "win32":
        local = env.get("LOCALAPPDATA")
        return Path(local) / "npm-cache" if local else None
    home = env.get("HOME")
    return Path(home) / ".npm" if home else None


async def _fetch(name: str, npx: str, spec: str, *, env: dict[str, str], cwd: str | None) -> None:
    from raven.agent.subagent.backends.env import resolve_program

    argv = resolve_program([npx, "-y", f"--package={spec}", "--", "node", "-e", "0"], env, batch_files=True)
    try:
        log = tempfile.TemporaryFile()
    except OSError as exc:
        logger.warning(
            "acp agent {!r}: cannot fetch {} ahead of its start, so npx fetches it there: {}", name, spec, exc
        )
        return
    try:
        attempt = argv
        refused: str | None = None
        while True:
            try:
                proc = await asyncio.to_thread(_spawn, attempt, env, cwd, log)
            except (OSError, ValueError) as exc:
                raise AcpConnectionError(f"acp agent {name!r}: cannot start {npx!r}: {exc}") from exc
            logger.info("acp agent {!r}: fetching {} with npx before its first start (pid {})", name, spec, proc.pid)
            try:
                while (returncode := proc.poll()) is None:
                    await asyncio.sleep(_POLL_S)
            except BaseException:
                # Nobody is waiting any more, and the fetch must still finish: a thread
                # of its own reaps it, so it is neither killed nor left a zombie.
                threading.Thread(target=proc.wait, name=f"npx-fetch-{proc.pid}", daemon=True).start()
                raise
            log.seek(0)
            said = log.read().decode("utf-8", errors="replace")
            if returncode == 0:
                logger.info("acp agent {!r}: fetched {}", name, spec)
                return
            if refused is None:
                refused = said
            attempt = _mirror_retry(name, attempt, spec, said, env, cwd)
            if attempt is None:
                # The first attempt's words: that registry is the one the launch
                # itself will ask, so its reason is the one the reader can act on.
                tail = (refused or said).strip()[-_STDERR_TAIL:] or "<empty>"
                raise AcpConnectionError(
                    f"acp agent {name!r}: npx could not fetch {spec} (exit {returncode}); stderr tail: {tail}",
                    stderr=refused or said,
                    returncode=returncode,
                )
            # The next attempt's report is its own: a truncated file keeps what
            # was written to it, and a stale code line would be read as this one.
            log.seek(0)
            log.truncate()
    finally:
        log.close()


def _mirror_retry(
    name: str, argv: Sequence[str], spec: str, said: str, env: Mapping[str, str], cwd: str | None
) -> list[str] | None:
    """The same fetch from the mirror, when npm says the registry would not serve it.

    A registry that answers slowly is not moved by `mirrors.package_launch`: its
    probe sees an answer, and the fetch then dies on a connection that is only
    intermittent. The npx entry is named by the specs alone (``cache_key``), so
    what the mirror installs here is the entry the launch afterwards finds.

    One retry, never a loop: an ``argv`` that already names a registry is the
    retry itself, and a mirror that fails the same way is reported to the reader
    rather than attempted again.
    """
    code = fetch_failure_code(said)
    if code is None or not mirrors.enabled(env) or mirrors.npm_registry_chosen(env, cwd):
        return None
    if any(str(word).startswith("--registry=") for word in argv):
        return None
    logger.info("acp agent {!r}: npx could not fetch {} ({}); retrying from {}", name, spec, code, mirrors.NPM_REGISTRY)
    return [argv[0], "-y", f"--registry={mirrors.NPM_REGISTRY}", f"--package={spec}", "--", "node", "-e", "0"]


def _spawn(argv: list[str], env: dict[str, str], cwd: str | None, log: IO[bytes]) -> subprocess.Popen[bytes]:
    if shutil.which(argv[0], path=env.get("PATH")) is None:
        raise FileNotFoundError(f"program does not exist: {argv[0]}")
    spec = next(word.removeprefix("--package=") for word in argv if word.startswith("--package="))
    root = _npm_cache_root(env, cwd)
    if root is None:
        raise OSError("cannot determine the npm cache for a locked download")
    locked_env = {key: value for key, value in env.items() if key.lower() != "npm_config_cache"}
    locked_env["npm_config_cache"] = str(root)
    job = start_install_process(
        argv,
        env=locked_env,
        cwd=cwd,
        resource=_resource(root, spec),
        complete_file=root / "_npx" / cache_key(spec) / "package.json",
        validation=_npx_target(root / "_npx" / cache_key(spec), spec),
        timeout=None,
        output=log,
    )
    return job.process


__all__ = [
    "IncompleteEntry",
    "cache_key",
    "cache_status",
    "ensure_fetched",
    "fetch_failure_code",
    "fetchable_package",
    "incomplete_entry",
]
