"""The environment a spawned CLI subagent runs under.

A third-party CLI agent is a program the user also runs from their own terminal,
so it should see that terminal's environment rather than raven's. Raven's own
process environment carries its launcher's PATH ordering and whatever the editor
injected, which is enough to make a child resolve the wrong interpreter: raven's
PATH can list a conda bin ahead of /usr/local/bin, and openclaw hard-exits on an
unsupported node with no way to override the check. The capture runs the user's
own login shell from a minimal base (not raven's environment) so both leaks
close: the profile's PATH wins, and an editor-injected variable like
CLAUDE_CODE_SSE_PORT is actually absent rather than merely overlaid.

*Which* shell is `$SHELL`, not a hardcoded one, and that choice is load-bearing.
Running `bash` on a host whose login shell is zsh walks `~/.bash_profile` and
never reads the `~/.zshrc` where that user's PATH additions live -- yet `bash`
exists, `env -0` prints, and the exit status is 0, so the capture is not treated
as a failure and the fallbacks below never fire. The result is a PATH that
resolves nothing the user installed, which reads downstream as "agent not
installed" for agents that work fine in their terminal.

Only shells this module knows how to drive are driven: `bash` and `zsh` both
read profile-then-rc under `-lic`. For anything else -- fish, which prints a
greeting under `-i` that would corrupt the first parsed variable, or an unset
`$SHELL` -- raven's own environment is returned instead. Substituting a shell
the user does not use would produce a confidently wrong PATH; falling back is
merely no better than not capturing at all.

The shell is both login (`-l`) and interactive (`-i`), and neither flag alone
is enough. `-l` is what walks the profile chain (`/etc/profile`,
`~/.bash_profile`, `~/.zprofile`, `~/.profile`) where installers for bun, nvm,
and cargo write their PATH exports; `-ic` alone skips that chain entirely and
only reads `/etc/bash.bashrc` and `~/.bashrc`. `-i` is needed on top because
most distro `~/.bashrc` files open with a `[ -z "$PS1" ] && return` guard that a
non-interactive shell never gets past, so anything placed below it -- proxy
settings, nvm/conda init -- never runs either. Only `-lic` together runs the
same profile + rc chain the user's own terminal does.

Known limitation: if the login shell's profile prints a banner to stdout, that
banner corrupts the first parsed variable. This is not worked around here.

Windows has no login shell to ask: explorer.exe holds the interactive
environment, and installers refresh a terminal opened afterwards by
broadcasting WM_SETTINGCHANGE. `_capture_windows` rebuilds PATH from the
persisted User and Machine stores that broadcast refreshes and keeps every
other value of raven's own environment. A launch finds a bare program name
differently there too, so `resolve_program` lives beside the capture whose
PATH it reads.
"""

from __future__ import annotations

import json
import ntpath
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Mapping
from pathlib import Path

from loguru import logger

from raven.utils.paths import resolve_directory_program

# Held for the length of every capture, so they run one at a time and the one
# that lands last is the one that read the shell last.
_CAPTURE_LOCK = threading.Lock()
_LOGIN_ENV: dict[str, str] | None = None
_LOGIN_ENV_FAILED = False
_MAX_EXPANDED_ENV_CHARS = 32767
_MAX_ENV_REFERENCE_DEPTH = 16

# bash -lic is given a deliberately minimal base rather than raven's environment:
# inheriting it would only overlay the profile on top, leaving the very variables
# this exists to drop (an editor's CLAUDE_CODE_SSE_PORT, a launcher's NODE_OPTIONS)
# in place. HOME is what lets bash find the profile at all; the bootstrap PATH only
# has to be good enough to resolve `env`, since the profile rewrites PATH anyway.
_CAPTURE_BASE_KEYS = ("HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "LC_ALL")
_BOOTSTRAP_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Shells whose `-lic` reads the same profile + rc chain an interactive session
# does, and which print nothing of their own on the way. Keyed by basename so a
# homebrew or nix `$SHELL` path still matches; the path itself is what gets run.
_DRIVABLE_SHELLS = frozenset({"bash", "zsh"})

# The batch-file kinds CreateProcess also starts, through cmd.exe, in PATHEXT's order.
_BATCH_SUFFIXES = (".bat", ".cmd")


def _on_windows() -> bool:
    """Whether this is Windows, the one switch the capture and the launch lookup below read."""
    return sys.platform == "win32"


def env_name(name: str) -> str:
    """Match the host's environment-name comparison rules."""
    return name.upper() if _on_windows() else name


def merge_env(*sources: Mapping[str, str]) -> dict[str, str]:
    """Merge overrides without duplicate Windows environment names."""
    return {env_name(name): value for source in sources for name, value in source.items()}


def resolve_program(
    argv: list[str], env: Mapping[str, str], *, batch_files: bool = False, cwd: str | None = None
) -> list[str]:
    r"""``argv`` with the program name resolved the way the child's platform starts it.

    POSIX needs nothing here: its exec resolves the name on that PATH itself.
    CreateProcess searches the gateway's own PATH instead and never the block it is
    handed, so on Windows an agent installed after raven started -- found by the
    refreshed capture and by the probe -- would still not start. The lookup follows
    CreateProcess's own rule that a name with no extension means ``.exe``, and by
    default only a program CreateProcess runs natively is put in its place:
    CreateProcess never turns a bare name into a ``.cmd`` or ``.bat`` shim, and doing
    it here would put the shim's arguments, a cli agent's prompt among them, through
    cmd.exe's parser.

    ``batch_files`` lets a ``.bat`` or ``.cmd`` stand in as well, for a caller whose
    argv is configuration rather than turn content: an acp server takes its turns
    over stdio, and an npm-installed one (``npx``) has no ``.exe`` to find at all.
    The PATH directories are searched in order and ``.exe`` first within each, the
    order a terminal finds the name in, so the program that starts is the one the
    user runs there.

    A program that names a directory (``./agent-acp``, ``bin/agent``) is on no PATH,
    and CreateProcess resolves it in the *caller's* directory rather than the child's
    -- so on Windows a row that sets a ``cwd`` would have its launcher looked for in
    the gateway's own directory and not start. ``cwd`` names the directory the child
    starts in; the program is made absolute against it there, with ``.exe`` added for
    a name that has no extension, exactly as the lookup below does, and whether or
    not the file exists -- a missing launcher then fails naming the path that was
    searched rather than a bare name CreateProcess looked for somewhere else.
    Without a ``cwd`` the child starts in this process's own directory, which is
    where CreateProcess looks anyway, and ``argv`` is left as it is.

    The path is built by :func:`raven.utils.paths.resolve_directory_program`,
    which the acp lane's own launcher resolution and the parent-death wrapper's
    build it with as well, so the three cannot answer "which file does this
    relative launcher name" differently.
    """
    if not _on_windows() or not argv:
        return argv
    if ntpath.dirname(argv[0]):
        if not cwd:
            return argv
        return [resolve_directory_program(argv[0], cwd, platform="nt"), *argv[1:]]
    batch = _BATCH_SUFFIXES if batch_files else ()
    suffix = ntpath.splitext(argv[0])[1].lower()
    if suffix:
        programs = [argv[0]] if suffix in (".exe", ".com", *batch) else []
    else:
        programs = [f"{argv[0]}{ext}" for ext in (".exe", *batch)]
    search = env.get("PATH")
    if search is None:
        search = os.environ.get("PATH", os.defpath)
    for directory in search.split(os.pathsep):
        for program in programs:
            found = directory and shutil.which(program, path=directory)
            if found:
                return [found, *argv[1:]]
    return argv


def _login_shell() -> str | None:
    """The user's login shell if this module can drive it, else ``None``."""
    shell = os.environ.get("SHELL", "").strip()

    return shell if shell and os.path.basename(shell) in _DRIVABLE_SHELLS else None


def _without_inherited_role_name(source: Mapping[str, str]) -> dict[str, str]:
    """``source`` without a ``RAVEN_SUBAGENT_NAME`` the shell happens to export.

    The name says which roster row one process serves as, not what the user's
    shell is. Left in the capture, a profile export (or raven's own environment,
    which the fallback hands over) would reach every launched child that already
    carries ``RAVEN_SUBAGENT=1`` and make it adopt that name. A row's own ``env``
    is merged after this capture, so a name the row sets still reaches its child.
    """
    from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR

    inherited = dict(source)
    inherited.pop(SUBAGENT_NAME_ENV_VAR, None)
    for managed in _installed_bins():
        if managed.is_dir():
            path = inherited.get("PATH", "")
            if str(managed) not in path.split(os.pathsep):
                inherited["PATH"] = path + os.pathsep + str(managed) if path else str(managed)
    return inherited


def _receipt(path: Path) -> dict:
    try:
        if path.is_symlink() or path.stat().st_size > 65536:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _installed_bins():
    prefix = managed_agent_prefix()
    home = prefix.parent.parent.resolve()
    try:
        if (
            prefix.resolve().is_relative_to(home)
            and not prefix.is_symlink()
            and not (prefix / ".receipts").is_symlink()
        ):
            for receipt in (prefix / ".receipts").glob("*.json"):
                data = _receipt(receipt)
                if not isinstance(data.get("executable"), str):
                    continue
                entry = Path(data["executable"])
                if (
                    data.get("name")
                    and data.get("version")
                    and entry.is_file()
                    and entry.resolve().is_relative_to(prefix.resolve())
                ):
                    yield managed_agent_bin()
                    break
        native = managed_native_bin().parent
        if not native.resolve().is_relative_to(home) or managed_native_bin().is_symlink():
            return
        for receipt in native.glob("*/install.json"):
            if not receipt.parent.resolve().is_relative_to(native.resolve()):
                continue
            data = _receipt(receipt)
            asset = data.get("native")
            if not isinstance(asset, dict):
                continue
            relative = asset.get("entry")
            if not isinstance(relative, str):
                continue
            entry = receipt.parent / "current" / relative
            if _on_windows() and receipt.parent.name in ("kiro", "hermes"):
                from dataclasses import asdict

                from raven.agent.subagent.native_assets import native_asset
                from raven.utils.native_install import ready

                expected = asdict(native_asset(receipt.parent.name, "win32", "x64", ""))
                expected["required"] = list(expected["required"])
                if asset == expected and ready(receipt.parent, asset, entry):
                    yield entry.parent
                continue
            if (
                entry.is_file()
                and entry.resolve().is_relative_to(receipt.parent.resolve())
                and any(
                    alias.is_symlink() and alias.resolve() == entry.resolve()
                    for alias in managed_native_bin().iterdir()
                )
            ):
                yield managed_native_bin()
                break
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        return


def managed_agent_prefix():
    """The user-owned npm target for this Raven home; querying it creates nothing."""
    from raven.home import raven_home

    return raven_home() / "tools" / "npm"


def managed_agent_bin():
    """The platform's executable directory inside the managed npm prefix."""
    prefix = managed_agent_prefix()
    return prefix if _on_windows() else prefix / "bin"


def managed_native_bin():
    """The native executable links appended after the user's existing launch PATH."""
    from raven.home import raven_home

    return raven_home() / "tools" / "native" / "bin"


def captured_login_env() -> dict[str, str] | None:
    """Read the last launch environment without starting a login shell."""
    if _LOGIN_ENV is not None:
        return _without_inherited_role_name(_LOGIN_ENV)
    return _without_inherited_role_name(os.environ) if _LOGIN_ENV_FAILED else None


def login_shell_env() -> dict[str, str]:
    """Return the login shell's environment, captured once per process.

    Falls back to raven's own environment when the capture fails, comes back
    empty, or ``$SHELL`` names a shell this module cannot drive, so an unusual
    login shell degrades to the previous behaviour instead of making every spawn
    fail -- or, worse, succeeding with a PATH from a shell the user never uses.

    ``RAVEN_SUBAGENT_NAME`` is dropped from either source: an identity a shell
    exports is not a decision about the child being launched.

    Once per process is what makes it cheap, and also what makes it go stale;
    `refresh_login_shell_env` is the way to take it again without a restart.
    Readers that arrive while the first capture runs wait for it rather than
    each running the shell.
    """
    global _LOGIN_ENV, _LOGIN_ENV_FAILED
    if _LOGIN_ENV is not None:
        return _without_inherited_role_name(_LOGIN_ENV)
    if _LOGIN_ENV_FAILED:
        return _without_inherited_role_name(os.environ)
    with _CAPTURE_LOCK:
        if _LOGIN_ENV is not None:
            return _without_inherited_role_name(_LOGIN_ENV)
        if _LOGIN_ENV_FAILED:
            return _without_inherited_role_name(os.environ)
        captured = _capture_now(consequence="subagents inherit raven's environment")
        if captured is None:
            _LOGIN_ENV_FAILED = True
            _remember_launch_path(os.environ)
            return _without_inherited_role_name(os.environ)
        _LOGIN_ENV = captured
        _remember_launch_path(captured)
        return _without_inherited_role_name(captured)


def refresh_login_shell_env() -> bool:
    """Capture the login shell's environment again, and swap it in if that worked.

    The memo in `login_shell_env` lasts as long as the process, so an agent
    installed after the gateway started stays invisible to every probe and every
    spawn until a restart: its installer appends a PATH line to ``~/.zshrc``
    (Kimi Code's does, measured 2026-09-24), the user's own terminal runs the
    agent, and the page's "Check again" kept answering "still not found" from
    the PATH the gateway read at start. This is what that button calls.

    Swapped in whole, and only on success. The memo is read without a lock by
    probes and spawns on other threads, so it must never be empty in between: a
    reader that found it empty would capture again itself, and the MCP grant
    path does that read on the event loop. A failed refresh keeps what was
    there rather than trading a working capture for raven's own environment,
    and a process whose earlier capture failed gets another try: the memo is
    read before the failure flag, so a landed capture is what every later read
    returns. Returns whether a capture landed.

    Refreshes run one at a time. ``settings.set`` refreshes after writing a key
    to ``~/.raven/env``, and a refresh still reading the shell from before that
    write would otherwise land after it and put back the key it replaced.
    """
    global _LOGIN_ENV
    with _CAPTURE_LOCK:
        captured = _capture_now(consequence="keeping the environment captured earlier")
        if captured is None:
            return False
        _LOGIN_ENV = captured
        _remember_launch_path(captured)
        return True


def _remember_launch_path(env: Mapping[str, str]) -> None:
    """Leave the PATH a launch here gets where config, which starts no shell, can read it.

    Config moves a row onto an adapter build only beside the local agent that build
    needs (``raven.config.loader._SHIM_COMMAND_NEEDS``), so it has to read that agent
    on this PATH and not on its own process's.
    """
    from raven.config import login_path

    login_path.remember(_without_inherited_role_name(env).get("PATH", ""))


def _capture_now(*, consequence: str) -> dict[str, str] | None:
    """This platform's capture: the registry's PATH on Windows, the login shell elsewhere.

    The first capture and every refresh both come here, so a refresh cannot go
    looking for a login shell on a host whose first capture never had one.
    """
    if _on_windows():
        return _capture_windows(consequence=consequence)
    return _capture(consequence=consequence)


def _capture_windows(*, consequence: str) -> dict[str, str] | None:
    r"""Raven's environment with persisted PATH entries prepended to its launch PATH.

    Windows has no login shell to ask: explorer.exe holds the interactive
    environment, and installers refresh a terminal opened afterwards by
    broadcasting WM_SETTINGCHANGE (measured 2026-10-08: a `uv tool install`
    made an agent resolvable from every new terminal minutes before the
    running gateway, a service with a frozen `os.environ`, could see it --
    and the WebUI probe answered "not on the login shell PATH" while the
    file sat on disk).

    Rather than round-trip a PowerShell (which needs quoting, base64, and
    a WM broadcast), read the persisted stores the shell itself reassembles
    a terminal from: HKCU\Environment for the user's own variables and
    HKLM\...\Environment for the machine's.

    Only PATH is taken from them. The rest of a store is what Windows builds an
    environment *from*, not what it hands a process: ``ComSpec`` and ``TEMP``
    sit there unexpanded, and the machine's ``USERNAME`` is ``SYSTEM`` until a
    logon replaces it. Raven's own values are those, already resolved, so the
    child keeps them -- proxy, temp, SystemRoot and conda included -- under the
    upper-case names ``os.environ`` gives them on Windows, which is the spelling
    every reader of this capture asks for.

    ``None`` when neither store can be read, or when a stored Path cannot be
    expanded (a cyclic, too deeply nested or oversized reference): either is
    the "capture failed" signal the caller falls back on.
    """
    import winreg

    def _read_store(hive: int, subkey: str) -> dict[str, str]:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                entries = {}
                for i in range(winreg.QueryInfoKey(key)[1]):
                    name, value, _vtype = winreg.EnumValue(key, i)
                    if name and isinstance(value, str):
                        entries[name.upper()] = value
                return entries
        except OSError as exc:
            logger.warning(
                "Windows login environment capture could not read {} ({}); {}",
                subkey,
                exc,
                consequence,
            )
            return {}

    machine = _read_store(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")
    user = _read_store(winreg.HKEY_CURRENT_USER, r"Environment")
    if not machine and not user:
        return None

    captured = dict(os.environ)
    # Raven's own values outrank the stores' in a stored Path's references: they
    # are what this logon resolved, and the child carries them beside the result.
    # A variable an installer added after raven started is only in the stores,
    # where the user's shadows the machine's, the order Windows layers them in.
    context = {**machine, **user, **{name.upper(): value for name, value in captured.items()}}
    context.pop("PATH", None)
    try:
        stored = [path for entries in (machine, user) if (path := _expand_windows(entries.get("PATH", ""), context))]
    except ValueError as exc:
        logger.warning("Windows PATH expansion failed ({}); {}", exc, consequence)
        return None
    if stored:
        # Union rather than replace: the machine+user stores are the PATH a
        # *new* terminal gets, but raven's own launcher's bin (MinGit/usr/bin,
        # conda) reached this process's PATH without touching the stores, and
        # a child spawned from the gateway needs every one of them. An entry
        # already listed is not listed again: the live PATH repeats most of the
        # stores' own, and the doubled tail has measured past what npm's bin
        # spawn carries, leaving the child cmd unable to resolve its own shims.
        #
        # An entry is compared the way Windows resolves one: case-insensitively,
        # both separators as the same separator, a trailing one or an inner `..`
        # as nothing. ``ntpath`` does that without a platform, and it keeps
        # `C:\` apart from the drive-relative `C:` that names another
        # directory entirely. An empty segment is dropped rather than kept: it
        # means "the current directory" on Windows, which is raven's own and no
        # part of the PATH a user's terminal has.
        live = captured.get("PATH", "")
        union: list[str] = []
        seen: set[str] = set()
        for part in [*stored, live] if live else stored:
            for entry in part.split(";"):
                if not entry:
                    continue
                key = ntpath.normcase(ntpath.normpath(entry))
                if key in seen:
                    continue
                seen.add(key)
                union.append(entry)
        captured["PATH"] = ";".join(union)
    return captured


def _expand_windows(value: str, context: dict[str, str]) -> str:
    r"""``%VAR%`` references in a stored value, resolved against ``context`` whatever their case.

    Stored Path entries hold unexpanded references, and passed on raw they hand
    the child a PATH whose entries never existed (the gateway's own measured log
    shows a launcher script dying on `%USERPROFILE%/go/bin`). A reference whose
    value holds another is resolved again; an unknown name stays as written.
    Cycles, excessive nesting and oversized results fail the capture rather
    than publishing a truncated PATH. Resolved names are reused so a branching
    reference graph cannot multiply the work on every level.
    """
    resolved: dict[str, str] = {}

    def expand(text: str, active: frozenset[str]) -> str:
        if len(text) > _MAX_EXPANDED_ENV_CHARS:
            raise ValueError("stored value exceeds the expansion limit")
        parts: list[str] = []
        size = 0
        pos = 0
        while pos < len(text):
            start = text.find("%", pos)
            end = text.find("%", start + 1) if start >= 0 else -1
            name = text[start + 1 : end].upper() if end >= 0 else ""
            if name and name in context:
                if name in active or len(active) >= _MAX_ENV_REFERENCE_DEPTH:
                    raise ValueError("cyclic or too deeply nested environment reference")
                if name not in resolved:
                    resolved[name] = expand(context[name], active | {name})
                literal, replacement = text[pos:start], resolved[name]
                pos = end + 1
            elif start >= 0:
                # An unknown or literal percent must not consume the opening
                # percent of the next valid reference (for example, after ;).
                literal, replacement = text[pos : start + 1], ""
                pos = start + 1
            else:
                literal, replacement = text[pos:], ""
                pos = len(text)
            size += len(literal) + len(replacement)
            if size > _MAX_EXPANDED_ENV_CHARS:
                raise ValueError("expanded value exceeds the expansion limit")
            parts.extend((literal, replacement))
        return "".join(parts)

    return expand(value, frozenset())


def _capture(*, consequence: str) -> dict[str, str] | None:
    """One run of the login shell, parsed; ``None`` when it did not work, after saying why.

    ``consequence`` is what the caller does about a failure, for the log line:
    the first capture falls back to raven's own environment, a refresh keeps the
    one it already had.
    """
    shell = _login_shell()
    if shell is None:
        logger.warning(
            "SHELL={} is unset or not one this build can drive ({}); {} rather than a capture from the wrong shell",
            os.environ.get("SHELL", "") or "<unset>",
            ", ".join(sorted(_DRIVABLE_SHELLS)),
            consequence,
        )
        return None
    capture_base = {key: os.environ[key] for key in _CAPTURE_BASE_KEYS if key in os.environ}
    capture_base["PATH"] = _BOOTSTRAP_PATH
    try:
        proc = subprocess.run(
            [shell, "-lic", "env -0"],
            env=capture_base,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            # `-i` makes the shell initialize job control, and it reaches
            # /dev/tty for that even with all three stdio streams redirected away
            # from the terminal. It then tcsetpgrp's the terminal to its own
            # process group and exits without restoring it, leaving raven in a
            # background group: the next keystroke in `raven tui` raises SIGTTIN
            # and stops the whole job. A new session gives it no controlling
            # terminal to take.
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Login shell environment capture failed ({}); {}", exc, consequence)
        return None
    captured = {
        key: value
        for key, _, value in (entry.partition("=") for entry in proc.stdout.decode("utf-8", "replace").split("\0"))
        if key and _
    }
    if not captured or proc.returncode != 0:
        # `-i` on a non-tty always writes the shell's own job-control notices
        # ("cannot set terminal process group", "no job control in this
        # shell") to stderr; those are expected and not diagnostic of the
        # failure, so they are dropped before taking the tail. The prefix is
        # the shell's own name, so it is derived rather than hardcoded.
        noise = f"{os.path.basename(shell)}: "
        stderr_lines = proc.stderr.decode("utf-8", "replace").splitlines()
        stderr_tail = "\n".join(line for line in stderr_lines if not line.startswith(noise))[-500:].strip()
        logger.warning(
            "Login shell environment capture failed (exit {}): {}; {}",
            proc.returncode,
            stderr_tail or "<no stderr beyond expected job-control notices>",
            consequence,
        )
        return None
    return captured


def host_identity_env() -> dict[str, str]:
    """Return the custom raven home that identifies the spawning host.

    Read at spawn time because tests and ``raven serve`` may point one process
    at different homes between child launches.
    """
    from raven.contracts.path_policy import HOME_ENV_VAR

    home = os.environ.get(HOME_ENV_VAR, "").strip()
    return {HOME_ENV_VAR: home} if home else {}


__all__ = ["host_identity_env", "login_shell_env", "refresh_login_shell_env", "resolve_program"]
