"""Third-party subagent backends + manager wiring + spawn tool."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, NoReturn

import pytest
from aiohttp import web

import raven.agent.subagent.backends.env as env_mod
from raven.agent.subagent import activity
from raven.agent.subagent import instances as instances_mod
from raven.agent.subagent.acp_registry_presets import ACP_REGISTRY_PRESETS
from raven.agent.subagent.backends import (
    AgentMeta,
    CliAgentBackend,
    OpenAIApiBackend,
    build_third_party_backend,
    format_agent_listing,
    third_party_agent_meta,
)
from raven.agent.subagent.backends.cli_agent import CliAgentExitedError
from raven.agent.subagent.backends.env import login_shell_env, refresh_login_shell_env
from raven.agent.subagent.builtin_agents import GENERIC_AGENT
from raven.agent.subagent.manager import SPAWN_REFUSED_PREFIX, SubagentManager
from raven.agent.subagent.mcp_grant import GrantedServer, McpGrant
from raven.agent.subagent.mirasim_presets import mirasim_rows
from raven.agent.subagent.presets import (
    THIRD_PARTY_SUBAGENT_PRESETS,
    third_party_subagent_preset,
    third_party_subagent_presets,
)
from raven.agent.subagent.run_ending import classify_ending
from raven.agent.subagent.spawn_tool import SpawnTool
from raven.config.schema import (
    ACP_UNSUPPORTED_FIELDS,
    MCPServerConfig,
    SubagentMemoryConfig,
    SubagentsConfig,
    ThirdPartyAcpSubagentConfig,
    ThirdPartyCliSubagentConfig,
    ThirdPartyOpenAISubagentConfig,
)
from raven.utils.commands import command_quote
from raven.utils.pid import pid_alive
from tests._windows_kill import PYTHON, windows_kill_path


@pytest.fixture(autouse=True)
def _isolated_instance_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test in this module must never touch the real user registry file.

    `SubagentManager` now writes spawn status through the process-wide
    `get_registry()` singleton (same reasoning as
    `tests/test_subagent_dag_runner.py`'s fixture of the same name): without
    this, any test whose manager spawn carries a session_key and a
    third-party agent name would accumulate junk rows in
    `~/.raven/subagent_instances.json` on every test run, forever.
    """
    monkeypatch.setattr(
        instances_mod, "_registry", instances_mod.InstanceRegistry(path=tmp_path / "_autouse_inst.json")
    )


# --- CLI backend ---------------------------------------------------------


@pytest.fixture
def _clear_login_env_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """The capture is cached per process, so each test needs a cold cache.

    `SHELL` is pinned too: the capture now runs the user's own login shell, so
    without this every test in this group would depend on the shell of whoever
    (or whatever CI runner) started pytest.
    """
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", None)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV_FAILED", False)
    monkeypatch.setenv("SHELL", "/bin/bash")
    # These tests capture from a POSIX login shell. On a Windows host the
    # capture is a registry read instead and their patched `bash -lic ...` would
    # never run, so the platform is pinned too.
    monkeypatch.setattr(env_mod, "_on_windows", lambda: False)


def test_login_shell_env_parses_nul_separated_output(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/usr/local/bin:/usr/bin\0HOME=/root\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    assert login_shell_env() == {"PATH": "/usr/local/bin:/usr/bin", "HOME": "/root"}
    # Cached: a second call must not shell out again.
    login_shell_env()
    assert len(calls) == 1
    assert calls[0][:2] == ["/bin/bash", "-lic"]


def test_login_shell_env_captures_from_the_users_own_shell(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # Hardcoding bash on a zsh host walks ~/.bash_profile and never reads the
    # ~/.zshrc the user's PATH additions live in -- and because bash exists and
    # exits 0, that wrong PATH is cached as a success rather than falling back.
    monkeypatch.setenv("SHELL", "/bin/zsh")
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/opt/homebrew/bin\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    assert login_shell_env() == {"PATH": "/opt/homebrew/bin"}
    assert calls[0][:2] == ["/bin/zsh", "-lic"]


def test_login_shell_env_keeps_a_shell_path_that_is_not_in_bin(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # A homebrew or nix shell is matched on its basename but run by its path.
    monkeypatch.setenv("SHELL", "/opt/homebrew/bin/zsh")
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/x\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    login_shell_env()
    assert calls[0][0] == "/opt/homebrew/bin/zsh"


@pytest.mark.parametrize("shell", ["/usr/bin/fish", "/bin/sh", "", "/usr/bin/nu"])
def test_login_shell_env_refuses_to_stand_in_for_an_undrivable_shell(
    shell: str, monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # Substituting bash for a shell we cannot drive would produce a confidently
    # wrong PATH (and fish prints a greeting under -i that corrupts the parse).
    # Raven's own environment is the honest answer: no better than not
    # capturing, but never wrong about a shell the user does not use.
    monkeypatch.setenv("SHELL", shell)
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    called = False

    def fake_run(argv, **kwargs):  # pragma: no cover - must not run
        nonlocal called
        called = True
        raise AssertionError(f"no shell should have been started, got {argv}")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    assert login_shell_env()["RAVEN_ENV_PROBE"] == "inherited"
    assert called is False


def test_login_shell_env_falls_back_when_capture_fails(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    def boom(argv, **kwargs):
        raise OSError("no bash")

    monkeypatch.setattr(env_mod.subprocess, "run", boom)
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    assert login_shell_env()["RAVEN_ENV_PROBE"] == "inherited"


def test_login_shell_env_falls_back_when_capture_is_empty(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"", b""),
    )
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    assert login_shell_env()["RAVEN_ENV_PROBE"] == "inherited"


def test_login_shell_env_falls_back_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # A profile error can still print something to stdout before failing; a
    # nonzero exit must not be masked by a non-empty capture.
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, 1, b"PATH=/usr/bin\0", b"profile.sh: command not found"
        ),
    )
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    assert login_shell_env()["RAVEN_ENV_PROBE"] == "inherited"


def test_login_shell_env_drops_a_subagent_name_the_profile_exports(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """``RAVEN_SUBAGENT_NAME`` names one roster row, not the user's shell.

    Every child this host launches already carries ``RAVEN_SUBAGENT=1``, so an
    export in the profile would otherwise make each of them adopt that name.
    """
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, 0, b"PATH=/usr/bin\0RAVEN_SUBAGENT_NAME=Raven-General\0", b""
        ),
    )

    assert "RAVEN_SUBAGENT_NAME" not in login_shell_env()
    assert "RAVEN_SUBAGENT_NAME" not in login_shell_env(), "the cached capture is filtered too"
    assert login_shell_env()["PATH"] == "/usr/bin"


def test_login_shell_env_drops_the_name_from_its_fallback_to_raven_s_environment(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    def boom(argv, **kwargs):
        raise OSError("no bash")

    monkeypatch.setattr(env_mod.subprocess, "run", boom)
    monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-General")
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")

    env = login_shell_env()

    assert "RAVEN_SUBAGENT_NAME" not in env
    assert env["RAVEN_ENV_PROBE"] == "inherited"


def test_login_shell_env_cache_hit_returns_a_copy(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin\0", b""),
    )
    first = login_shell_env()
    first["PATH"] = "poisoned"
    second = login_shell_env()
    assert second["PATH"] == "/usr/bin"


def _shell_printing(paths: list[str], calls: list[list[str]]):
    """A `subprocess.run` stand-in whose login shell prints the next PATH each run."""

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, f"PATH={paths[len(calls) - 1]}\0".encode(), b"")

    return fake_run


def test_a_refresh_takes_the_login_env_again_and_swaps_it_in(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """The memo lasts the process; a refresh is the one way to read the shell again.

    What it answers, measured 2026-09-24: Kimi Code's installer appended its PATH
    line to ~/.zshrc after the gateway had started, and every probe and spawn
    went on reading the PATH from before it.
    """
    calls: list[list[str]] = []
    monkeypatch.setattr(env_mod.subprocess, "run", _shell_printing(["/usr/bin", "/opt/kimi/bin:/usr/bin"], calls))
    assert login_shell_env()["PATH"] == "/usr/bin"
    assert login_shell_env()["PATH"] == "/usr/bin", "still one capture per process by default"
    assert len(calls) == 1

    assert refresh_login_shell_env() is True
    assert len(calls) == 2
    assert login_shell_env()["PATH"] == "/opt/kimi/bin:/usr/bin"
    assert len(calls) == 2, "and the new capture is the memo, not a one-off"


def test_a_failed_refresh_keeps_the_capture_it_had(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """A working PATH is not traded for raven's own because one retry failed."""
    calls: list[list[str]] = []
    monkeypatch.setattr(env_mod.subprocess, "run", _shell_printing(["/usr/bin"], calls))
    login_shell_env()

    def boom(argv, **kwargs):
        raise OSError("shell went away")

    monkeypatch.setattr(env_mod.subprocess, "run", boom)
    monkeypatch.setenv("PATH", "/raven/own/bin")
    assert refresh_login_shell_env() is False
    assert login_shell_env()["PATH"] == "/usr/bin"


def test_a_refresh_retries_a_capture_that_failed_at_start(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """A first capture that failed is sticky for the process; a refresh is its second chance."""

    def boom(argv, **kwargs):
        raise OSError("profile timed out")

    monkeypatch.setattr(env_mod.subprocess, "run", boom)
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    assert login_shell_env()["RAVEN_ENV_PROBE"] == "inherited"

    calls: list[list[str]] = []
    monkeypatch.setattr(env_mod.subprocess, "run", _shell_printing(["/opt/kimi/bin"], calls))
    assert refresh_login_shell_env() is True
    assert login_shell_env() == {"PATH": "/opt/kimi/bin"}


def test_a_reader_during_a_refresh_gets_the_old_capture_not_a_second_one(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """The memo is read without a lock by spawns and probes on other threads.

    Emptied first and filled after, a reader in between would capture again
    itself -- and the MCP grant path reads it on the event loop, where that is
    up to fifteen seconds of a stalled gateway. So the old capture stays until
    the new one replaces it whole.
    """
    seen_during: list[str] = []
    calls: list[list[str]] = []
    paths = ["/usr/bin", "/opt/kimi/bin:/usr/bin"]

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 2:
            seen_during.append(login_shell_env()["PATH"])
        return subprocess.CompletedProcess(argv, 0, f"PATH={paths[len(calls) - 1]}\0".encode(), b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    login_shell_env()
    assert refresh_login_shell_env() is True
    assert seen_during == ["/usr/bin"]
    assert len(calls) == 2, "the reader in the middle started no capture of its own"


def test_a_refresh_that_read_the_shell_first_cannot_land_after_a_later_one(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """A key saved while another refresh is still reading the shell, as with a Connect in flight.

    That refresh read ``~/.raven/env`` before the save, and landing after the
    save's own refresh it put the key the save rotated out back in the memo.
    """
    mirror = {"TAVILY_API_KEY": "old"}
    first_read, release, second_read = threading.Event(), threading.Event(), threading.Event()

    def fake_run(argv, **kwargs):
        value = mirror["TAVILY_API_KEY"]
        if threading.current_thread().name == "first":
            first_read.set()
            release.wait(5)
        else:
            second_read.set()
        return subprocess.CompletedProcess(argv, 0, f"TAVILY_API_KEY={value}\0".encode(), b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", {"TAVILY_API_KEY": "old"})
    first = threading.Thread(target=refresh_login_shell_env, name="first")
    first.start()
    assert first_read.wait(5)
    mirror["TAVILY_API_KEY"] = "new"
    second = threading.Thread(target=refresh_login_shell_env, name="second")
    second.start()
    # Run side by side, the second reads the shell and lands here, before the first.
    second_read.wait(0.5)
    release.set()
    first.join(5)
    second.join(5)

    assert login_shell_env()["TAVILY_API_KEY"] == "new"


def test_readers_that_find_no_capture_share_the_one_in_flight(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """Once per process holds for readers that arrive together, too."""
    started, release = threading.Event(), threading.Event()
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        started.set()
        release.wait(5)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    paths: list[str] = []
    first = threading.Thread(target=lambda: paths.append(login_shell_env()["PATH"]))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: paths.append(login_shell_env()["PATH"]))
    second.start()
    # Without waiting, the second reader starts a capture of its own here.
    second.join(0.3)
    release.set()
    first.join(5)
    second.join(5)

    assert paths == ["/usr/bin", "/usr/bin"]
    assert len(calls) == 1


def test_readers_that_wait_on_a_capture_that_fails_do_not_run_the_shell_again(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """The failure is shared the way a capture is: each waiting reader falls back to raven's own environment."""
    started, release = threading.Event(), threading.Event()
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        started.set()
        release.wait(5)
        raise OSError("profile timed out")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    monkeypatch.setenv("RAVEN_ENV_PROBE", "inherited")
    seen: list[str | None] = []
    first = threading.Thread(target=lambda: seen.append(login_shell_env().get("RAVEN_ENV_PROBE")))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: seen.append(login_shell_env().get("RAVEN_ENV_PROBE")))
    second.start()
    second.join(0.3)
    release.set()
    first.join(5)
    second.join(5)

    assert seen == ["inherited", "inherited"]
    assert len(calls) == 1


def test_login_shell_env_capture_starts_from_a_minimal_base_not_ravens_env(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # Inheriting raven's own environment for the `bash -ic` capture would only
    # overlay the profile on top, leaving an editor/launcher-injected variable
    # in place. The capture's own `env=` must exclude it.
    monkeypatch.setenv("RAVEN_ONLY_VAR", "should-not-reach-bash")
    captured_kwargs: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        captured_kwargs.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    login_shell_env()
    assert "RAVEN_ONLY_VAR" not in captured_kwargs["env"]


def test_login_shell_env_capture_runs_in_its_own_session(
    monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # `-i` makes bash set up job control, which it does through /dev/tty even
    # with every stdio stream redirected. Sharing raven's session lets it
    # tcsetpgrp the terminal to itself and exit without restoring it, which
    # leaves `raven tui` in a background process group -- the next keystroke
    # then raises SIGTTIN and stops the whole job.
    captured_kwargs: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        captured_kwargs.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin\0", b"")

    monkeypatch.setattr(env_mod.subprocess, "run", fake_run)
    login_shell_env()
    assert captured_kwargs["start_new_session"] is True


async def test_cli_backend_uses_login_env_and_per_agent_env_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # The login shell's value is the base; the per-agent `env` still overrides it,
    # which is the escape hatch for a machine whose login shell resolves the
    # wrong interpreter.
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, 0, b"FROM_LOGIN=yes\0OVERRIDE_ME=login\0PATH=/usr/bin:/bin\0", b""
        ),
    )
    script = tmp_path / "show_env.sh"
    script.write_text('printf "%s/%s" "$FROM_LOGIN" "$OVERRIDE_ME"\n', encoding="utf-8")
    be = CliAgentBackend(
        name="envcheck",
        command=f"sh {script}",
        env={"OVERRIDE_ME": "agent"},
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("task", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "yes/agent"


async def test_cli_backend_starts_the_way_the_mirror_fallback_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    """A CLI agent started through ``uvx`` or ``npx`` fetches itself first,
    like an ACP agent. The launch asks with the argv it starts, the environment
    the agent gets and the directory it starts in, and starts the argv it is
    answered with."""
    from raven.utils import mirrors

    captured = f"PATH={os.environ['PATH']}\0SYSTEMROOT={os.environ.get('SYSTEMROOT', '')}\0".encode()
    monkeypatch.setattr(
        env_mod.subprocess, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, captured, b"")
    )
    asked: list[tuple[list[str], dict[str, str], str | None]] = []

    def package_launch(
        argv: list[str],
        env: dict[str, str],
        cwd: str | None = None,
        *,
        local: bool = True,
        deadline: float | None = None,
        cache_root: Path | None = None,
        project: bool = True,
    ) -> list[str]:
        asked.append((list(argv), dict(env), cwd))
        return [*argv, "--as-the-answer-says"]

    monkeypatch.setattr(mirrors, "package_launch", package_launch)
    script = tmp_path / "show_args.py"
    script.write_text("import sys\nprint(' '.join(sys.argv[1:]), end='')\n", encoding="utf-8")
    be = CliAgentBackend(
        name="envcheck",
        command=f"{command_quote(sys.executable)} {command_quote(str(script))}",
        env={"FROM_ENTRY": "yes"},
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )

    out = await be.run("task", task_id="t1", workspace=tmp_path, executor=None)

    assert out == "--as-the-answer-says"
    (argv, env, cwd), *_ = asked
    assert argv[0] == sys.executable
    assert env["FROM_ENTRY"] == "yes", "asked with the environment the agent gets"
    assert cwd == str(tmp_path), "and where it starts"


async def test_cli_backend_on_windows_starts_a_bare_program_from_the_childs_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cli launch looks a bare name up on the child's PATH, as the acp launch does.

    CreateProcess searches the gateway's own PATH and never the env block it is
    handed, so an agent installed after raven started would be found by the probe
    and still not start.
    """
    fresh_bin = tmp_path / "fresh-bin"
    fresh_bin.mkdir()
    (fresh_bin / "fresh-agent.exe").write_text("", encoding="utf-8")
    (fresh_bin / "fresh-agent.exe").chmod(0o755)
    monkeypatch.setattr(env_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", {"PATH": str(fresh_bin)})
    started: list[tuple[str, ...]] = []

    async def refuse(*argv: str, **_: Any) -> NoReturn:
        started.append(argv)
        raise FileNotFoundError(2, "not started in a test")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    be = CliAgentBackend(
        name="fresh", command="fresh-agent -p {prompt}", registry=InstanceRegistry(path=tmp_path / "inst.json")
    )

    with pytest.raises(FileNotFoundError):
        await be.run("task", task_id="t1", workspace=tmp_path, executor=None)

    assert started == [(str(fresh_bin / "fresh-agent.exe"), "-p", "task")]


async def test_cli_backend_on_windows_starts_a_relative_launcher_from_the_row_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CreateProcess resolves a directory-named program in the gateway's own directory, never the child's.

    A row that sets a ``cwd`` and names its launcher relatively would have it
    looked for beside raven itself and not start; the launch resolves it in the
    directory the child starts in.
    """
    row = tmp_path / "row"
    row.mkdir()
    (row / "agent-acp.exe").write_text("", encoding="utf-8")
    (row / "agent-acp.exe").chmod(0o755)
    monkeypatch.setattr(env_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", {"PATH": "/nowhere"})
    started: list[tuple[str, ...]] = []

    async def refuse(*argv: str, **_: Any) -> NoReturn:
        started.append(argv)
        raise FileNotFoundError(2, "not started in a test")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    be = CliAgentBackend(
        name="rowagent",
        command="./agent-acp -p {prompt}",
        cwd=str(row),
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )

    with pytest.raises(FileNotFoundError):
        await be.run("task", task_id="t1", workspace=tmp_path, executor=None)

    assert started == [(str(row / "agent-acp.exe"), "-p", "task")]


@pytest.mark.parametrize("legacy", [True, False])
async def test_cli_backend_preserves_stored_windows_path_quotes(tmp_path, monkeypatch, legacy):
    from types import SimpleNamespace

    from raven.utils import commands

    monkeypatch.setattr(commands, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr("raven.agent.subagent.backends.cli_agent.login_shell_env", lambda: dict(os.environ))
    folder = tmp_path / "agent's saved files"
    folder.mkdir()
    script = folder / "echo argv.py"
    script.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    config = folder / "config.json"
    quote = shlex.quote if legacy else commands.command_quote
    command = f"{quote(sys.executable)} {quote(str(script))} --config {quote(str(config))} {{prompt}}"
    backend = CliAgentBackend(
        name="stored-command", command=command, registry=InstanceRegistry(path=tmp_path / "inst.json")
    )
    prompt = "a & O'Brien; keep these characters"

    output = await backend.run(prompt, task_id="stored", workspace=tmp_path, executor=None)

    assert json.loads(output) == ["--config", str(config), prompt]


async def test_cli_backend_on_windows_never_starts_a_batch_file_for_a_bare_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cli agent's prompt is in its argv, and a ``.cmd`` hands its arguments to cmd.exe's parser.

    So the bare name stays bare even with the batch file on the child's PATH; the
    acp launch is the one that lets a batch file stand in.
    """
    npm_bin = tmp_path / "npm"
    npm_bin.mkdir()
    (npm_bin / "codex.cmd").write_text("", encoding="utf-8")
    (npm_bin / "codex.cmd").chmod(0o755)
    monkeypatch.setattr(env_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", {"PATH": str(npm_bin)})
    started: list[tuple[str, ...]] = []

    async def refuse(*argv: str, **_: Any) -> NoReturn:
        started.append(argv)
        raise FileNotFoundError(2, "not started in a test")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    be = CliAgentBackend(
        name="codex", command="codex exec {prompt}", registry=InstanceRegistry(path=tmp_path / "i.json")
    )

    with pytest.raises(FileNotFoundError):
        await be.run("a & b", task_id="t1", workspace=tmp_path, executor=None)

    assert started == [("codex", "exec", "a & b")]


async def test_cli_backend_exposes_parent_model_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _clear_login_env_cache: None,
) -> None:
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin:/bin\0", b""),
    )
    script = tmp_path / "show_parent_model.sh"
    script.write_text(
        'printf "%s/%s" "$RAVEN_PARENT_MODEL" "$RAVEN_PARENT_REASONING_EFFORT"\n',
        encoding="utf-8",
    )

    class Provider:
        generation = type("Generation", (), {"reasoning_effort": "max"})()

    backend = CliAgentBackend(
        name="binding-check",
        command=f"sh {script}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )

    output = await backend.run(
        "task",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        provider=Provider(),
        model="gpt-5.6-sol",
    )

    assert output == "gpt-5.6-sol/max"


async def test_cli_backend_does_not_leak_ravens_own_env_into_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _clear_login_env_cache: None
) -> None:
    # Pins the regression this task fixes: restoring `{**os.environ, **self.env}`
    # as the base would leak RAVEN_ONLY_VAR into the child, since it lives only
    # in raven's own process environment and is deliberately absent from the
    # mocked login-shell capture below.
    monkeypatch.setenv("RAVEN_ONLY_VAR", "leaked")
    monkeypatch.setattr(
        env_mod.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"PATH=/usr/bin:/bin\0", b""),
    )
    script = tmp_path / "check_no_leak.sh"
    script.write_text('printf "%s" "${RAVEN_ONLY_VAR:-absent}"\n', encoding="utf-8")
    be = CliAgentBackend(
        name="noleak",
        command=f"sh {script}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("task", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "absent"


async def test_cli_backend_stdin_delivery(tmp_path: Path) -> None:
    # No placeholder in command -> prompt is delivered on stdin. `cat` echoes it.
    be = CliAgentBackend(name="echo", command="cat")
    out = await be.run("hello via stdin", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "hello via stdin"


async def test_cli_backend_prompt_placeholder(tmp_path: Path) -> None:
    # {prompt} substituted as a single argv token.
    be = CliAgentBackend(name="pf", command="printf %s {prompt}")
    out = await be.run("tok en", task_id="t2", workspace=tmp_path, executor=None)
    assert out == "tok en"


async def test_cli_backend_prompt_file_placeholder(tmp_path: Path) -> None:
    be = CliAgentBackend(name="catfile", command="cat {prompt_file}")
    out = await be.run("from a file", task_id="t3", workspace=tmp_path, executor=None)
    assert out == "from a file"


async def test_cli_backend_nonzero_exit_raises(tmp_path: Path) -> None:
    be = CliAgentBackend(name="boom", command="false")
    with pytest.raises(RuntimeError):
        await be.run("x", task_id="t4", workspace=tmp_path, executor=None)


async def test_a_cli_that_exited_non_zero_ends_as_an_agent_error(tmp_path: Path) -> None:
    be = CliAgentBackend(name="boom", command="false")
    with activity.collecting() as run, pytest.raises(RuntimeError) as raised:
        await be.run("x", task_id="t4", workspace=tmp_path, executor=None)
    assert (run.delivered, run.exit_code) == (True, 1)
    assert classify_ending(raised.value, run).kind == "agent_error"


async def test_a_cli_that_answered_reports_delivery_and_a_clean_exit(tmp_path: Path) -> None:
    be = CliAgentBackend(name="echo", command="cat")
    with activity.collecting() as run:
        await be.run("hello", task_id="t1", workspace=tmp_path, executor=None)
    assert (run.delivered, run.exit_code) == (True, 0)


async def test_a_cli_that_could_not_be_launched_never_received_the_task(tmp_path: Path) -> None:
    be = CliAgentBackend(name="missing", command=str(tmp_path / "no-such-cli"))
    with activity.collecting() as run, pytest.raises(Exception) as raised:
        await be.run("x", task_id="t5", workspace=tmp_path, executor=None)
    assert run.delivered is False
    assert classify_ending(raised.value, run).kind == "not_started"


async def test_cli_failure_says_the_one_line_and_not_the_transcript(tmp_path: Path) -> None:
    """What a failed dispatch says reaches the instance's conversation verbatim,
    and these CLIs answer errors with a whole JSON frame per line. Quoting the
    tail of that put a page of `cache_creation_input_tokens` in front of whoever
    was watching the run; the sentence they need is inside it."""
    said = "Your organization has disabled Claude subscription access for Claude Code"
    frames = (
        '{"type":"assistant","message":{"content":[{"type":"text","text":"%s"}]},'
        '"usage":{"cache_creation_input_tokens":0},"error":"oauth_org_not_allowed"}\n'
        '{"is_error":true,"api_error_status":403,"result":"%s","type":"result",'
        '"usage":{"cache_read_input_tokens":0,"server_tool_use":{"web_search_requests":0}}}\n'
    ) % (said, said)
    frames_file = tmp_path / "frames.jsonl"
    frames_file.write_text(frames, encoding="utf-8")
    script = tmp_path / "fail.sh"
    script.write_text(f"#!/bin/sh\ncat {frames_file}\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)

    be = CliAgentBackend(name="claude_code", command=f"{script} {{prompt}}")
    with pytest.raises(RuntimeError) as caught:
        await be.run("x", task_id="t6", workspace=tmp_path, executor=None)

    message = str(caught.value)
    assert said in message
    # Nothing of the frame itself: not its keys, not its braces, not its length.
    assert "cache_creation_input_tokens" not in message
    assert "{" not in message
    assert len(message) < 400


async def test_a_text_transport_failure_still_says_what_went_wrong(tmp_path: Path) -> None:
    """`transcript_format` defaults to `text`, and such a command puts its whole
    diagnostic on stdout as a plain line. Reading structured frames and then only
    stderr left it saying nothing but that it had exited."""
    script = tmp_path / "expired.sh"
    script.write_text("#!/bin/sh\necho 'token expired'\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)

    be = CliAgentBackend(name="plain", command=f"{script} {{prompt}}")
    with pytest.raises(RuntimeError, match="token expired"):
        await be.run("x", task_id="t7", workspace=tmp_path, executor=None)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85"], ids=["u2028", "u2029", "u0085"])
def test_cli_transcripts_keep_a_unicode_line_separator_inside_a_reply(separator: str) -> None:
    from raven.agent.subagent.backends.cli_agent import _human_failure
    from raven.agent.subagent.backends.transcript import (
        parse_claude_stream_json,
        parse_codex_jsonl,
        parse_opencode_json,
        transcript_lines,
    )

    said = f"first{separator}second"

    assert transcript_lines("a\r\nb\rc\nd") == ["a", "b", "c", "d"]

    def line(event: dict) -> str:
        return json.dumps(event, ensure_ascii=False) + "\n"

    claude = line({"type": "result", "session_id": "s", "is_error": True, "result": said})
    assert parse_claude_stream_json(claude) == ("s", said, True)
    codex = line({"type": "thread.started", "thread_id": "s"}) + line(
        {"type": "item.completed", "item": {"type": "agent_message", "text": said}}
    )
    assert parse_codex_jsonl(codex) == ("s", said)
    opencode = line({"type": "text", "sessionID": "s", "part": {"messageID": "m", "text": said}})
    assert parse_opencode_json(opencode) == ("s", said)
    assert _human_failure(claude, "") == "first second"
    assert _human_failure("", f"first{separator}second") == "first second"


def test_human_failure_falls_back_to_stderr_then_stdout_then_nothing() -> None:
    from raven.agent.subagent.backends.cli_agent import _human_failure

    assert _human_failure("", "boom: no such flag\n") == "boom: no such flag"
    # `transcript_format` defaults to `text`: such a command says what went wrong
    # on stdout and nothing on stderr, and stderr alone left it saying nothing.
    assert _human_failure("token expired\n", "") == "token expired"
    assert _human_failure("out says this\n", "err says this\n") == "err says this"
    # An unparsed frame is the dump this exists to keep out, so it is not a
    # fallback either -- silence is better.
    assert _human_failure('{"noise": "' + "x" * 500 + '"}\n', "") == ""
    assert _human_failure("", "") == ""
    # Capped, so no single enormous line can stand in for the dump.
    assert len(_human_failure("", "x" * 5000)) == 240


def test_a_bracketed_diagnostic_is_prose_not_a_frame() -> None:
    """`[ERROR] token expired` is what a great many CLIs print. Taking every
    leading bracket for a structured frame discarded exactly the sentence this
    module exists to find, on both streams."""
    from raven.agent.subagent.backends.cli_agent import _human_failure

    assert _human_failure("[ERROR] token expired\n", "") == "[ERROR] token expired"
    assert _human_failure("", "[ERROR] token expired\n") == "[ERROR] token expired"
    # A timestamp prefix parses no better, and is no less a sentence.
    assert _human_failure("[2026-08-22T10:11:12] disk full\n", "") == "[2026-08-22T10:11:12] disk full"
    # A real array frame still is one: it parses, and an unread frame is the
    # dump this exists to keep out.
    assert _human_failure('[{"result": "boom"}]\n', "") == ""
    # And the protection that motivated the bracket test in the first place: an
    # object opener is structured output whether or not it parses, because
    # nothing prints prose that starts that way.
    assert _human_failure('{"result": "half a fr\n', "") == ""


def test_human_failure_is_one_line_even_when_the_field_is_not() -> None:
    """A structured field carries whatever the agent put in it. Returned as-is,
    the exception became three conversation lines despite the one-line promise."""
    from raven.agent.subagent.backends.cli_agent import _human_failure

    said = _human_failure('{"result": "first line\\nsecond line\\n\\tthird"}\n', "")
    assert said == "first line second line third"
    assert "\n" not in _human_failure("", "one\ntwo\n")


async def test_cli_backend_timeout_raises(tmp_path: Path) -> None:
    be = CliAgentBackend(name="slow", command="sleep 5", timeout=0.2)
    with pytest.raises(RuntimeError):
        await be.run("x", task_id="t5", workspace=tmp_path, executor=None)


async def test_cli_backend_publishes_stdout_to_the_live_console(tmp_path: Path) -> None:
    """A text-format CLI's stdout is what a human watching it would see, so the
    live console carries it -- that is the only in-flight account this lane has."""
    from raven.agent.subagent import activity

    be = CliAgentBackend(name="echo", command="cat")
    with activity.collecting(live_key="cli-console") as did:
        out = await be.run("watch me work", task_id="t6", workspace=tmp_path, executor=None)

    assert out == "watch me work"
    assert "watch me work" in did.console


async def test_cli_backend_records_the_files_its_child_left_behind(tmp_path: Path) -> None:
    """This lane sees nothing of what the child did -- no tool results, no
    protocol -- so the only account of the files is the directory before the
    process started against the directory after it exited."""
    from raven.agent.subagent import activity

    work = tmp_path / "ws"
    work.mkdir()
    (work / "seed.md").write_text("one\n", encoding="utf-8")
    command = "sh -c \"printf 'a\\nb\\n' > made.txt; rm seed.md; echo done\""
    be = CliAgentBackend(name="maker", command=command)
    with activity.collecting() as did:
        out = await be.run("make it", task_id="t-files", workspace=work, executor=None)

    assert out == "done"
    assert did.files == [
        {"path": "made.txt", "op": "add", "add": 2, "del": 0, "size": 4},
        {"path": "seed.md", "op": "delete", "add": 0, "del": 0, "size": None},
    ]


async def test_cli_backend_publishes_stderr_logs_to_the_live_console(tmp_path: Path) -> None:
    from raven.agent.subagent import activity

    be = CliAgentBackend(name="logs", command="sh -c 'echo progress-line >&2; echo answer'")
    with activity.collecting() as did:
        out = await be.run("x", task_id="t7", workspace=tmp_path, executor=None)

    assert out == "answer", "stderr is a log lane now, not part of the reply"
    assert "progress-line" in did.console
    assert "answer" in did.console


async def test_cli_backend_stderr_stands_in_when_stdout_is_empty(tmp_path: Path) -> None:
    from raven.agent.subagent import activity

    be = CliAgentBackend(name="quiet", command="sh -c 'echo only-logs >&2'")
    with activity.collecting():
        out = await be.run("x", task_id="t7b", workspace=tmp_path, executor=None)

    assert out == "only-logs"


async def test_cli_backend_keeps_machine_stdout_off_the_console(tmp_path: Path) -> None:
    """A format with no delta reader puts nothing readable on stdout mid-run;
    raw JSONL on the console would be noise wearing a transcript's clothes."""
    from raven.agent.subagent import activity

    line = '{"type":"text","sessionID":"ses_1","part":{"messageID":"m1","type":"text","text":"done"}}'
    be = CliAgentBackend(name="machine", command=f"printf %s {shlex.quote(line)}", transcript_format="opencode_json")
    with activity.collecting() as did:
        out = await be.run("task", task_id="t8", workspace=tmp_path, executor=None)

    assert out == "done"
    assert did.console == ""


def test_note_console_keeps_only_the_tail() -> None:
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        activity.note_console("a" * 9000)
        activity.note_console("tail")

    assert len(did.console) <= 8000
    assert did.console.endswith("tail")


# --- OpenAI-API backend (against a local stub) ---------------------------


def _free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_openai_backend_against_stub(tmp_path: Path) -> None:
    async def handler(request: web.Request) -> web.Response:
        body = await request.json()
        assert body["model"] == "mirothinker-1"
        assert body["messages"][-1]["content"] == "solve it"
        return web.json_response({"choices": [{"message": {"content": "stub answer"}}]})

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{port}/v1", model="mirothinker-1")
        out = await be.run("solve it", task_id="t6", workspace=tmp_path, executor=None)
        assert out == "stub answer"
    finally:
        await runner.cleanup()


async def test_openai_backend_requests_non_streaming(tmp_path: Path) -> None:
    # A provider may default to SSE when `stream` is omitted (mirothinker does),
    # which no JSON decoder can read. The request must opt out explicitly.
    async def handler(request: web.Request) -> web.Response:
        body = await request.json()
        if body.get("stream") is not False:
            return web.Response(
                text='data: {"choices":[{"delta":{"content":"chunk"}}]}\n\ndata: [DONE]\n\n',
                content_type="text/event-stream",
            )
        return web.json_response({"choices": [{"message": {"content": "stub answer"}}]})

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{port}/v1", model="mirothinker-1")
        out = await be.run("solve it", task_id="t7", workspace=tmp_path, executor=None)
        assert out == "stub answer"
    finally:
        await runner.cleanup()


async def test_openai_backend_honors_env_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The only route to the target is the proxy: the base_url port is closed, so
    # a direct connection is refused. Reaching the stub proves the backend read
    # http_proxy from the environment -- aiohttp ignores it by default, and on a
    # host whose egress to the provider is blocked that silently becomes an
    # upstream error rather than a connection failure.
    async def handler(request: web.Request) -> web.Response:
        return web.json_response({"choices": [{"message": {"content": "via proxy"}}]})

    proxy_port = _free_port()
    dead_port = _free_port()
    app = web.Application()
    app.router.add_post("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", proxy_port)
    await site.start()
    for var in ("no_proxy", "NO_PROXY", "https_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy_port}")
    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{dead_port}/v1", model="mirothinker-1")
        out = await be.run("solve it", task_id="t8", workspace=tmp_path, executor=None)
        assert out == "via proxy"
    finally:
        await runner.cleanup()


# --- manager wiring ------------------------------------------------------


class _FakeProvider:
    def get_default_model(self) -> str:
        return "fake-model"


def _stub_agents(mgr: SubagentManager, backends: dict[str, Any]) -> None:
    """Put stand-in backends on the manager's table, under real rows.

    A row has to exist for the name to resolve: the manager refuses to dispatch to
    a name the table does not hold rather than substituting the in-process loop, so
    a bare ``registry._backends[name] = stub`` is unreachable. Registering a cli row
    per name and then swapping the backend it built keeps the stub on the same code
    path a configured agent takes. Applied in one call because ``apply_agents``
    rebuilds the whole table, which would discard stubs swapped in earlier.
    """
    mgr.apply_agents([ThirdPartyCliSubagentConfig(name=name, command="cat {prompt}") for name in backends])
    mgr.registry._backends.update(backends)


def _mgr(tmp_path: Path, third_party=None, **kwargs) -> SubagentManager:
    return SubagentManager(
        provider=_FakeProvider(),
        workspace=tmp_path,
        model="fake-model",
        agents=third_party or [],
        **kwargs,
    )


def test_manager_resolves_backends(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(name="claude_code", command="claude -p {prompt}", description="Claude Code")
    oa = ThirdPartyOpenAISubagentConfig(name="mirothinker", base_url="http://x/v1", model="m")
    mgr = _mgr(tmp_path, [cli, oa])

    assert isinstance(mgr._resolve_backend("claude_code"), CliAgentBackend)
    assert isinstance(mgr._resolve_backend("mirothinker"), OpenAIApiBackend)
    # A built-in row resolves to an in-process loop, and it is reached by name
    # like every other agent.
    assert mgr._resolve_backend(GENERIC_AGENT) is not None
    # An unknown name raises rather than falling back. Substituting the in-process
    # loop answered *as* the agent the caller asked for, with none of its history
    # and no sign to anyone that a substitution happened.
    with pytest.raises(RuntimeError, match="not on the agent table"):
        mgr._resolve_backend("nope")
    names = [a.name for a in mgr.list_agents()]
    # The built-in rows lead (package seeds first), then config order.
    assert names[-2:] == ["claude_code", "mirothinker"]
    assert GENERIC_AGENT in names


def test_manager_lists_stateful_flag(tmp_path: Path) -> None:
    stateless = ThirdPartyCliSubagentConfig(name="codex", command="codex exec {prompt}")
    stateful = ThirdPartyCliSubagentConfig(
        name="claude_code",
        command="claude -p {prompt} --session-id {agent_id}",
        resume_command="claude -p {prompt} --resume {agent_id}",
    )
    mgr = _mgr(tmp_path, [stateless, stateful])
    external = [m for m in mgr.list_agents() if m.name in {"codex", "claude_code"}]
    assert external == [
        AgentMeta("codex", "", False, True),
        AgentMeta("claude_code", "", True, True),
    ]


def test_manager_skips_bad_third_party_entry(tmp_path: Path) -> None:
    class _Bad:
        name = "bad"
        kind = "nope"

    mgr = _mgr(tmp_path, [_Bad()])
    # The bad entry is skipped and the manager still builds -- with the package's
    # own rows, which do not come from config and so cannot be sunk by it.
    assert "bad" not in [a.name for a in mgr.list_agents()]
    assert GENERIC_AGENT in [a.name for a in mgr.list_agents()]


class TestSharedRosterHelpers:
    """One definition of the roster, shared by spawn and run_subagent_dag —
    a split one would let the two tools disagree about the same agent."""

    def test_meta_reads_name_description_and_capabilities(self) -> None:
        stateful = ThirdPartyCliSubagentConfig(
            name="claude_code",
            description="Claude Code",
            command="claude -p {prompt} --session-id {agent_id}",
            resume_command="claude -p {prompt} --resume {agent_id}",
        )
        stateless = ThirdPartyCliSubagentConfig(name="codex", command="codex exec {prompt}")
        boxed = ThirdPartyCliSubagentConfig(name="boxed", command="cat", reads_local_files=False)
        remote = ThirdPartyOpenAISubagentConfig(name="custom_http", base_url="http://x", model="m")
        assert third_party_agent_meta(stateful) == AgentMeta("claude_code", "Claude Code", True, True, False)
        assert third_party_agent_meta(stateless) == AgentMeta("codex", "", False, True, False)
        assert third_party_agent_meta(boxed) == AgentMeta("boxed", "", False, False, False)
        # An HTTP endpoint is remote by default, so it reads no local path -- and
        # stateful by default, because raven's own replay backs every endpoint.
        assert third_party_agent_meta(remote) == AgentMeta("custom_http", "", True, False, False)

    def test_listing_degrades_to_the_bare_name_without_a_description(self) -> None:
        listing = format_agent_listing([AgentMeta("a", "does A", False, True), AgentMeta("b", "", True, False)])
        assert listing == (
            "a [stateless, local-files, no-progress] (does A); b [stateful, no-local-files, no-progress]"
        )

    def test_listing_renders_both_capabilities_for_every_agent(self) -> None:
        """A capability the roster leaves out reads the same as one it denies,
        and the DAG pre-check rejects graphs on exactly these two facts."""
        for meta, expected in (
            (AgentMeta("x", "", True, True), "x [stateful, local-files, no-progress]"),
            (AgentMeta("x", "", True, False), "x [stateful, no-local-files, no-progress]"),
            (AgentMeta("x", "", False, True), "x [stateless, local-files, no-progress]"),
            (AgentMeta("x", "", False, False), "x [stateless, no-local-files, no-progress]"),
        ):
            assert format_agent_listing([meta]) == expected

    def test_listing_drops_nameless_entries_and_empties(self) -> None:
        assert format_agent_listing([AgentMeta("", "orphan", False, True)]) == ""
        assert format_agent_listing([]) == ""


def test_enabled_defaults_to_true_on_both_kinds() -> None:
    # The default is what keeps an existing config.json working untouched: every
    # entry already on disk predates this field.
    cli = ThirdPartyCliSubagentConfig(name="c", command="echo {prompt}")
    api = ThirdPartyOpenAISubagentConfig(name="a", base_url="http://x/v1", model="m")
    assert cli.enabled is True
    assert api.enabled is True


def test_enabled_third_party_filters_only_disabled() -> None:
    from raven.agent.subagent.backends import enabled_third_party

    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    assert [c.name for c in enabled_third_party([on, off])] == ["on"]
    assert enabled_third_party([]) == []

    # An object with no `enabled` attribute counts as enabled, so a caller passing
    # something other than a validated config cannot silently lose agents.
    class _Bare:
        name = "bare"

    bare = _Bare()
    assert enabled_third_party([bare]) == [bare]


def test_manager_roster_omits_a_disabled_agent(tmp_path: Path) -> None:
    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    mgr = _mgr(tmp_path, [on, off])
    names = [m.name for m in mgr.list_agents()]
    assert "on" in names and "off" not in names


def test_spawn_tool_listing_omits_a_disabled_agent(tmp_path: Path) -> None:
    # This is the assertion that actually protects the tool description the model
    # reads: a disabled agent must not appear in the roster it chooses from.
    on = ThirdPartyCliSubagentConfig(name="on", description="stays", command="echo {prompt}")
    off = ThirdPartyCliSubagentConfig(name="off", description="goes", command="echo {prompt}", enabled=False)
    mgr = _mgr(tmp_path, [on, off])
    listing = format_agent_listing(mgr.list_agents())
    assert "on" in listing
    assert "off" not in listing


def test_dag_tool_roster_omits_a_disabled_agent(tmp_path: Path) -> None:
    from raven.agent.subagent.dag_tool import SubAgentDagTool

    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    tool = SubAgentDagTool(workspace=tmp_path, agents=[on, off])
    names = tool.registry.names()
    assert "on" in names and "off" not in names


def test_dag_tool_with_every_configured_agent_disabled_keeps_the_built_in_rows(tmp_path: Path) -> None:
    # Switching off every configured agent used to leave the roster empty. It
    # cannot now: the built-in rows are package seeds rather than config, so the
    # graph tool always has something to dispatch to.
    from raven.agent.subagent.dag_tool import SubAgentDagTool

    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    tool = SubAgentDagTool(workspace=tmp_path, agents=[off])
    assert "off" not in tool.registry.names()
    assert GENERIC_AGENT in tool.registry.names()


# --- AgentLoop's run_subagent_dag registration gate -----------------------


class _StubLoopProvider:
    """The bare surface AgentLoop touches during construction; chat is never
    invoked by these registration-gate tests."""

    def get_default_model(self) -> str:
        return "stub"


def _make_agent_loop(tmp_path: Path, third_party: list | None = None):
    from raven.agent.loop import AgentLoop

    return AgentLoop(
        provider=_StubLoopProvider(),
        workspace=tmp_path,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
        subagents=SubagentWiring(agents=third_party),
    )


@pytest.fixture
def agent_loop_factory(tmp_path: Path):
    loops = []

    def make(third_party: list | None = None):
        loop = _make_agent_loop(tmp_path, third_party)
        loops.append(loop)
        return loop

    yield make
    for loop in loops:
        loop.context.skills.stop_file_watcher()


def test_dag_tool_is_registered_even_with_every_configured_agent_disabled(agent_loop_factory) -> None:
    # The old gate withheld the tool when the roster would be empty. The roster is
    # never empty now -- the built-in rows are always on the table -- so the gate
    # would only be withholding graph orchestration from every default install.
    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    loop = agent_loop_factory([off])
    assert loop.tools.get("run_subagent_dag") is not None


def test_dag_tool_registered_when_at_least_one_agent_is_enabled(agent_loop_factory) -> None:
    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    off = ThirdPartyCliSubagentConfig(name="off", command="echo {prompt}", enabled=False)
    loop = agent_loop_factory([on, off])
    assert loop.tools.get("run_subagent_dag") is not None


def test_a_hot_apply_refreshes_one_table_that_both_consumers_read(agent_loop_factory) -> None:
    # The point of the shared registry: applying once cannot leave the spawn
    # manager and the graph tool disagreeing, which two independently-refreshed
    # maps could.
    loop = agent_loop_factory([])
    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    loop.apply_agents([on])
    tool = loop.tools.get("run_subagent_dag")
    assert "on" in [m.name for m in loop.subagents.list_agents()]
    assert "on" in tool.registry.names()
    assert tool.registry is loop.subagents.registry


def test_apply_agents_keeps_the_dag_tool_registered(agent_loop_factory) -> None:
    loop = agent_loop_factory([])
    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    loop.apply_agents([on])
    assert loop.tools.get("run_subagent_dag") is not None


@pytest.mark.parametrize("registered_at", ["construction", "hot_apply"])
def test_the_registered_dag_tool_is_wired_to_the_subagent_lifecycle(
    agent_loop_factory,
    registered_at: str,
) -> None:
    """A backgrounded run is only bounded, stoppable, reportable and pausable
    because the host handed the tool these five hooks. A construction site that
    forgets one loses a guarantee silently -- an unbudgeted run, one `/stop`
    cannot reach, one whose result reaches nobody, or a graph that keeps fanning
    out behind a paused HUD -- and there are two such sites.
    """
    on = ThirdPartyCliSubagentConfig(name="on", command="echo {prompt}")
    if registered_at == "construction":
        loop = agent_loop_factory([on])
    else:
        loop = agent_loop_factory([])
        loop.apply_agents([on])

    tool = loop.tools.get("run_subagent_dag")
    mgr = loop.subagents
    assert tool._gate is mgr.dispatch_gate, "DAG nodes must share the spawn concurrency gate"
    assert tool._charge == mgr.charge_dag_run
    assert tool._adopt == mgr.adopt_background_run
    assert tool._announce == mgr.announce_dag_result
    # The manager's own sandbox builder: a construction site that drops it
    # returns its nodes' exec to the host silently -- the shape of the defect
    # the builder seam was added for, and invisible to every behavior test.
    assert tool._sandbox_for == mgr.sandbox_executor_for
    # A lambda reading through to the manager's flag, so this asserts the read
    # rather than the identity a comparison could not see.
    mgr.set_paused(True)
    assert tool._is_paused is not None and tool._is_paused() is True
    mgr.set_paused(False)
    assert tool._is_paused() is False


# --- spawn tool ----------------------------------------------------------


def test_spawn_tool_exposes_agent_param_when_configured(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(name="claude_code", command="claude -p {prompt}", description="Claude Code")
    tool = SpawnTool(manager=_mgr(tmp_path, [cli]))
    params = tool.parameters
    assert "subagent" in params["properties"]
    # The enum is the whole table: the built-in agents are choices too, which is
    # the point of them being on it.
    assert "claude_code" in params["properties"]["subagent"]["enum"]
    assert GENERIC_AGENT in params["properties"]["subagent"]["enum"]
    # And required, so every spawn names its agent rather than falling into a
    # default the model was never told about.
    assert "subagent" in params["required"]
    assert "claude_code" in tool.description


def test_spawn_tool_offers_the_builtin_rows_with_no_config_at_all(tmp_path: Path) -> None:
    """There is no such thing as an empty roster now.

    The parameter used to be omitted when no third-party agent was configured,
    which left the model unable to name -- or even see -- the built-in agents it
    was in fact dispatching to by omission.
    """
    tool = SpawnTool(manager=_mgr(tmp_path, []))
    params = tool.parameters
    assert GENERIC_AGENT in params["properties"]["subagent"]["enum"]
    assert "subagent" in params["required"]


def test_spawn_tool_points_at_the_dag_when_a_roster_exists(tmp_path: Path) -> None:
    """Repeated spawns for one task are the shape a DAG expresses, and this
    description is where the model is standing when it makes that mistake."""
    cli = ThirdPartyCliSubagentConfig(name="claude_code", command="claude -p {prompt}")
    assert "run_subagent_dag" in SpawnTool(manager=_mgr(tmp_path, [cli])).description


def test_spawn_tool_points_at_the_dag_even_with_no_configured_agent(tmp_path: Path) -> None:
    """The pointer used to be withheld when the roster was empty, because the DAG
    tool was registered off that same roster and would not exist. Both are now
    unconditional -- the built-in rows are always on the table -- so the advice is
    always about a tool the model can actually call."""
    assert "run_subagent_dag" in SpawnTool(manager=_mgr(tmp_path, [])).description


def test_spawn_tool_prefers_a_specialist_over_doing_the_work_itself(tmp_path: Path) -> None:
    """The roster alone does not say when to reach for it, and the observed
    failure is the agent researching or building inline while a specialist that
    does exactly that job sits unused on the table."""
    cli = ThirdPartyCliSubagentConfig(
        name="Scribe",
        command="scribe {prompt}",
        description="turns a source document into a deck",
    )
    desc = SpawnTool(manager=_mgr(tmp_path, [cli])).description
    assert "Prefer delegation over doing it yourself" in desc
    assert "your own tools" in desc
    # The generic row is on the roster too, and counting it as a specialist
    # would satisfy the rule without ever dispatching to one.
    assert f"`{GENERIC_AGENT}` is not a specialist" in desc


def test_spawn_tool_omits_the_delegation_preference_when_no_specialist_exists(tmp_path: Path) -> None:
    """With nothing configured the table still holds the generic row, so the
    sentence would name a specialist the model cannot pick."""
    desc = SpawnTool(manager=_mgr(tmp_path, [])).description
    assert GENERIC_AGENT in desc
    assert "Prefer delegation" not in desc
    assert "is not a specialist" not in desc


def test_spawn_tool_ends_with_the_roster_and_the_rule_that_picks_from_it(tmp_path: Path) -> None:
    """Order is the whole point. The roster is the last thing spawn says, which
    makes it the last thing the tool array says: spawn is listed after every other
    tool and ``run_subagent_dag`` points here rather than repeating it. The rule
    about which agent to name sits right before the roster it applies to, so the
    DAG pointer and the record guidance come first, and nothing comes between."""
    cli = ThirdPartyCliSubagentConfig(name="Scribe", command="scribe {prompt}", description="builds decks")
    mgr = _mgr(tmp_path, [cli])
    desc = SpawnTool(manager=mgr).description
    listing = format_agent_listing(mgr.list_agents())

    assert desc.endswith(
        "Pick the agent for the job with `subagent` -- there is no default, so choose deliberately from "
        f"the roster, which `run_subagent_dag` nodes pick from as well: {listing}."
    )
    assert desc.count(listing) == 1
    assert desc.index("use `run_subagent_dag` instead") < desc.index("The result names a `Record:` path")
    assert desc.index("The result names a `Record:` path") < desc.index("Prefer delegation")
    assert "only when no specialist covers the work. Pick the agent for the job" in desc


async def test_spawn_tool_forwards_agent(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(name="claude_code", command="cat")
    mgr = _mgr(tmp_path, [cli])
    captured = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    # Kept on the old `task=` spelling deliberately: this is the compat path's
    # only coverage against a real third-party backend, not the stub manager.
    await tool.execute(task="do it", task_summary="do it", subagent="claude_code", node_id="s1")
    assert captured["agent"] == "claude_code"
    assert captured["task"] == "do it"


def test_spawn_tool_always_exposes_the_instance_param(tmp_path: Path) -> None:
    """The default sub-agent is resumable per handle whatever the roster holds, so
    the parameter is always offered and the description names who may receive it.
    This assertion used to read `not in` for a roster with nothing stateful, which
    left an empty-roster install minting handles the model was never able to pass
    back.
    """
    for roster in ([], [ThirdPartyCliSubagentConfig(name="codex", command="codex exec {prompt}")]):
        props = SpawnTool(manager=_mgr(tmp_path, roster)).parameters["properties"]
        assert "instance" in props
        assert props["instance"]["type"] == "string"
        # The built-in rows are stateful (raven replays their message list), so a
        # handle is always offered for at least those.
        assert GENERIC_AGENT in props["instance"]["description"]
        # `codex` has no resumeCommand, so it is not among the names offered one.
        assert "codex" not in props["instance"]["description"]

    stateful = ThirdPartyCliSubagentConfig(
        name="claude_code",
        command="claude -p {prompt} --session-id {agent_id}",
        resume_command="claude -p {prompt} --resume {agent_id}",
    )
    props = SpawnTool(manager=_mgr(tmp_path, [stateful])).parameters["properties"]
    assert "instance" in props
    assert props["instance"]["type"] == "string"
    # With a mixed roster the param names who else may receive it, beside the default.
    assert "claude_code" in props["instance"]["description"]


class TestSpawnInstanceGate:
    """`run_subagent_dag` refuses a handle a sub-agent cannot honour; the one-call
    surface has to refuse it too, or the same mistake stays silent here — the
    backend ignores the handle and the reply reads as the sub-agent forgetting."""

    @staticmethod
    def _tool(tmp_path: Path) -> SpawnTool:
        return SpawnTool(
            manager=_mgr(
                tmp_path,
                [
                    ThirdPartyCliSubagentConfig(name="codex", command="codex exec {prompt}"),
                    ThirdPartyCliSubagentConfig(
                        name="claude_code",
                        command="claude -p {prompt} --session-id {agent_id}",
                        resume_command="claude -p {prompt} --resume {agent_id}",
                    ),
                ],
            )
        )

    async def test_handle_on_a_stateless_agent_spawns_nothing(self, tmp_path: Path) -> None:
        tool = self._tool(tmp_path)
        spawned: list[dict] = []
        tool._manager.spawn = lambda **kw: spawned.append(kw)  # type: ignore[method-assign]

        out = await tool.execute(
            prompt_template="do it", task_summary="do it", subagent="codex", instance="author", node_id="s2"
        )

        assert out.startswith("Error:")
        assert "stateless" in out
        assert "claude_code" in out  # who can, not just who cannot
        assert spawned == []

    async def test_handle_without_an_agent_is_forwarded(self, tmp_path: Path) -> None:
        """A default Raven subagent is resumable now (its transcript is
        persisted per handle), so a handle with no `agent` named is
        forwarded like any other, not rejected."""
        tool = self._tool(tmp_path)
        captured: dict = {}

        async def fake_spawn(**kwargs):
            captured.update(kwargs)
            return "started"

        tool._manager.spawn = fake_spawn  # type: ignore[method-assign]
        out = await tool.execute(prompt_template="do it", task_summary="do it", instance="author", node_id="s3")

        assert out == "started"
        assert captured["instance"] == "author"

    async def test_handle_on_a_stateful_agent_is_forwarded(self, tmp_path: Path) -> None:
        tool = self._tool(tmp_path)
        captured: dict = {}

        async def fake_spawn(**kwargs):
            captured.update(kwargs)
            return "started"

        tool._manager.spawn = fake_spawn  # type: ignore[method-assign]
        out = await tool.execute(
            node_id="t1", prompt_template="do it", task_summary="do it", subagent="claude_code", instance="author"
        )

        assert out == "started"
        assert captured["instance"] == "author"

    async def test_no_handle_is_never_gated(self, tmp_path: Path) -> None:
        tool = self._tool(tmp_path)
        captured: dict = {}

        async def fake_spawn(**kwargs):
            captured.update(kwargs)
            return "started"

        tool._manager.spawn = fake_spawn  # type: ignore[method-assign]
        assert (
            await tool.execute(prompt_template="do it", task_summary="do it", subagent="codex", node_id="s4")
            == "started"
        )
        assert captured["instance"] is None


async def test_manager_forwards_instance_to_backend(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    class _Recorder:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            seen["session_key"] = session_key
            seen["instance"] = instance
            return "ok"

    mgr = _mgr(tmp_path, [])
    _stub_agents(mgr, {"rec": _Recorder()})
    mgr.set_submit(lambda req: None)
    await mgr.spawn("t", session_key="web:s1", agent="rec", instance="refactor-auth")
    for task in list(mgr._running_tasks.values()):
        await task
    assert seen == {"session_key": "web:s1", "instance": "refactor-auth"}


async def test_spawn_marks_a_minted_instance_as_automatic(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    mgr = _mgr(tmp_path, [cli])
    captured: dict[str, Any] = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    await tool.execute(prompt_template="do it", task_summary="do it", subagent="claude_code", node_id="s5")
    assert captured["instance_auto"] is True
    await tool.execute(
        prompt_template="do it", task_summary="do it", subagent="claude_code", instance="author", node_id="s6"
    )
    assert captured["instance_auto"] is False


async def test_spawn_hands_the_minted_handle_to_the_turn_stream(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    mgr = _mgr(tmp_path, [cli])

    async def fake_spawn(**kwargs):
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    await tool.execute(prompt_template="do it", task_summary="Refactor Auth", subagent="claude_code", node_id="s7")
    meta = tool.take_metadata()
    assert re.fullmatch(r"refactor-auth-[0-9a-f]{6}", meta["instance"])
    assert meta["instance_auto"] is True
    assert tool.take_metadata() is None


async def test_spawn_publishes_no_metadata_for_a_stateless_agent(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(name="oneshot", command="cat")
    mgr = _mgr(tmp_path, [cli])

    async def fake_spawn(**kwargs):
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    await tool.execute(prompt_template="do it", task_summary="do it", subagent="oneshot", node_id="s8")
    assert tool.take_metadata() is None


async def test_spawn_does_not_leak_an_uncollected_handle_to_a_later_stateless_call(
    tmp_path: Path,
) -> None:
    """A stateless call must not pop and report an earlier stateful call's
    handle just because nobody collected it (e.g. no tool-event sink)."""
    stateful = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    stateless = ThirdPartyCliSubagentConfig(name="oneshot", command="cat")
    mgr = _mgr(tmp_path, [stateful, stateless])

    async def fake_spawn(**kwargs):
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    await tool.execute(prompt_template="do it", task_summary="do it", subagent="claude_code", node_id="s9")
    await tool.execute(prompt_template="do it", task_summary="do it", subagent="oneshot", node_id="s10")
    assert tool.take_metadata() is None


async def test_spawn_publishes_no_handle_for_a_call_the_manager_refused(tmp_path: Path) -> None:
    """A refusal comes back as the result, not as an exception, so publishing the
    handle before the call meant every refused spawn still announced one -- an
    instance row and a `new` badge for a run that never started. Minting is what
    makes that reach unnamed calls too, i.e. every refused spawn.
    """
    mgr = _mgr(tmp_path, [])
    mgr.set_paused(True)
    tool = SpawnTool(manager=mgr)

    result = await tool.execute(prompt_template="summarize the log", task_summary="summarize the log", node_id="s11")

    assert result.startswith(SPAWN_REFUSED_PREFIX)
    assert tool.take_metadata() is None


async def test_spawn_publishes_the_handle_once_the_manager_takes_the_call(tmp_path: Path) -> None:
    """The positive half, so the refusal test above cannot pass by publishing
    nothing at all."""
    mgr = _mgr(tmp_path, [])

    async def fake_spawn(**kwargs):
        return "Spawned task abc12345"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)

    await tool.execute(prompt_template="summarize the log", task_summary="summarize the log", node_id="s12")

    meta = tool.take_metadata()
    assert meta is not None
    assert meta["instance"].startswith("summarize-the-log-")


# --- presets -------------------------------------------------------------


# --- transcript parsing --------------------------------------------------

from raven.agent.subagent.backends.transcript import (
    delta_reader,
    parse_claude_stream_json,
    parse_claude_stream_json_delta,
    parse_codex_jsonl,
    parse_openclaw_json,
    parse_opencode_json,
)


def test_parse_codex_jsonl_extracts_thread_and_last_reply() -> None:
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"th_1"}',
            "not json at all",
            '{"type":"item.completed","item":{"type":"reasoning","text":"ignored"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"first"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"final"}}',
        ]
    )
    assert parse_codex_jsonl(stdout) == ("th_1", "final")


def test_parse_codex_jsonl_empty_is_all_none() -> None:
    assert parse_codex_jsonl("") == (None, None)


def test_parse_claude_stream_json_extracts_result() -> None:
    stdout = "\n".join(
        [
            '{"type":"system","subtype":"hook_started","session_id":"sess-1"}',
            '{"type":"assistant","message":{"content":[]},"session_id":"sess-1"}',
            '{"type":"result","subtype":"success","is_error":false,"result":"OK","session_id":"sess-1"}',
        ]
    )
    assert parse_claude_stream_json(stdout) == ("sess-1", "OK", False)


def test_parse_claude_stream_json_flags_is_error() -> None:
    stdout = '{"type":"result","is_error":true,"result":"boom","session_id":"s"}'
    assert parse_claude_stream_json(stdout) == ("s", "boom", True)


def test_parse_claude_stream_json_without_result_event() -> None:
    # Session id still recoverable; no reply means the caller falls back to raw stdout.
    stdout = '{"type":"system","subtype":"init","session_id":"sess-2"}'
    assert parse_claude_stream_json(stdout) == ("sess-2", None, False)


def test_parse_claude_stream_json_delta_reads_one_text_chunk() -> None:
    line = (
        '{"type":"stream_event","event":{"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"he"}},"session_id":"s","parent_tool_use_id":null}'
    )
    assert parse_claude_stream_json_delta(line) == "he"


@pytest.mark.parametrize(
    "line",
    [
        # The finished text, repeated by the same stream twice more.
        '{"type":"assistant","message":{"content":[{"type":"text","text":"whole"}]}}',
        '{"type":"result","is_error":false,"result":"whole"}',
        # Not reply text.
        '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"h"}}}',
        '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"input_json_delta","text":"{"}}}',
        # A nested agent's output, which `result` does not carry either.
        '{"type":"stream_event","event":{"type":"content_block_delta",'
        '"delta":{"type":"text_delta","text":"x"}},"parent_tool_use_id":"toolu_1"}',
        # Frame kinds with no text at all.
        '{"type":"stream_event","event":{"type":"message_stop"}}',
        '{"type":"system","subtype":"init","session_id":"s"}',
        # This transport interleaves plain diagnostics with its transcript.
        "[plugins] loading",
        "",
    ],
)
def test_parse_claude_stream_json_delta_reads_nothing_else(line: str) -> None:
    assert parse_claude_stream_json_delta(line) == ""


def test_delta_reader_is_absent_for_a_format_with_no_partial_events() -> None:
    """Measured on ``codex exec --json``: a whole reply arrives as one
    ``item.completed``, so there is no partial event to read."""
    assert delta_reader("claude_stream_json") is parse_claude_stream_json_delta
    assert delta_reader("codex_jsonl") is None
    assert delta_reader("opencode_json") is None
    assert delta_reader("text") is None
    assert delta_reader(None) is None


def test_parse_openclaw_json_extracts_reply_and_session_id() -> None:
    stdout = json.dumps(
        {
            "payloads": [{"text": "the answer", "mediaUrl": None}],
            "meta": {
                "agentMeta": {"sessionId": "86287eee-186d-498f-82b5-27875a25ee42"},
                "finalAssistantVisibleText": "the answer",
            },
        }
    )
    assert parse_openclaw_json(stdout) == ("86287eee-186d-498f-82b5-27875a25ee42", "the answer")


def test_parse_openclaw_json_falls_back_to_final_visible_text() -> None:
    # A delivery-only run can come back with no payload; the reply is still in meta.
    stdout = json.dumps({"payloads": [], "meta": {"finalAssistantVisibleText": "delivered"}})
    assert parse_openclaw_json(stdout) == (None, "delivered")


def test_parse_openclaw_json_survives_non_json() -> None:
    # Never raise into the run path: a diagnostic-only stdout yields no reply,
    # and _attempt then falls back to the raw combined output.
    assert parse_openclaw_json("openclaw: something went wrong") == (None, None)


def test_parse_opencode_json_returns_only_the_last_messages_text() -> None:
    # Shape captured from opencode 1.18.4 `run --format json`: every event carries
    # a top-level sessionID, and a run that calls a tool puts the tool under one
    # messageID and the answer under the next. Returning every text part would
    # prepend the earlier message's narration to the answer.
    stdout = "\n".join(
        [
            '{"type":"step_start","sessionID":"ses_1","part":{"messageID":"msg_a","type":"step-start"}}',
            '{"type":"text","sessionID":"ses_1","part":{"messageID":"msg_a","type":"text","text":"let me look"}}',
            '{"type":"tool_use","sessionID":"ses_1","part":{"messageID":"msg_a","type":"tool"}}',
            "not json at all",
            '{"type":"step_start","sessionID":"ses_1","part":{"messageID":"msg_b","type":"step-start"}}',
            '{"type":"text","sessionID":"ses_1","part":{"messageID":"msg_b","type":"text","text":"the answer"}}',
            '{"type":"step_finish","sessionID":"ses_1","part":{"messageID":"msg_b","type":"step-finish"}}',
        ]
    )
    assert parse_opencode_json(stdout) == ("ses_1", "the answer")


def test_parse_opencode_json_joins_text_parts_within_one_message() -> None:
    stdout = "\n".join(
        [
            '{"type":"text","sessionID":"ses_2","part":{"messageID":"m","type":"text","text":"first"}}',
            '{"type":"text","sessionID":"ses_2","part":{"messageID":"m","type":"text","text":"second"}}',
        ]
    )
    assert parse_opencode_json(stdout) == ("ses_2", "first\nsecond")


def test_parse_opencode_json_reads_session_id_off_the_part_too() -> None:
    stdout = '{"type":"text","part":{"sessionID":"ses_3","messageID":"m","type":"text","text":"hi"}}'
    assert parse_opencode_json(stdout) == ("ses_3", "hi")


def test_parse_opencode_json_survives_a_transcript_with_no_text() -> None:
    # A run killed before the model answered: the id is still worth recovering,
    # so the caller can resume rather than orphan the session.
    stdout = '{"type":"step_start","sessionID":"ses_4","part":{"messageID":"m","type":"step-start"}}'
    assert parse_opencode_json(stdout) == ("ses_4", None)


def test_parse_opencode_json_survives_non_json() -> None:
    assert parse_opencode_json("Error: Session not found") == (None, None)


async def test_cli_backend_derived_id_from_opencode_json(tmp_path: Path) -> None:
    cmd = _fixture_cmd(
        tmp_path,
        "opencode.jsonl",
        [
            '{"type":"step_start","sessionID":"ses_9","part":{"messageID":"m1","type":"step-start"}}',
            '{"type":"text","sessionID":"ses_9","part":{"messageID":"m1","type":"text","text":"done"}}',
        ],
    )
    be = CliAgentBackend(
        name="opencodefake",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        transcript_format="opencode_json",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    first = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert first == "done"  # reply extracted, not the raw JSONL
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert second == "resumed-ses_9"  # id was derived from the transcript and reused


async def test_cli_backend_openclaw_json_provisioned_round_trip(tmp_path: Path) -> None:
    # openclaw takes the caller's id, so create and resume are the same command
    # and the reply must come out of the JSON rather than the raw document.
    payload = json.dumps({"payloads": [{"text": "hello"}], "meta": {"agentMeta": {"sessionId": "ignored"}}})
    path = tmp_path / "openclaw.json"
    path.write_text(payload, encoding="utf-8")
    # `sh -c <script> -- {agent_id}` keeps {agent_id} literally in the command,
    # which `provisioned` requires, while making it an inert positional the
    # script never reads. Appending it to `cat` instead would name a second file
    # that does not exist, and cat exits 1 on that.
    cmd = f"sh -c 'cat {path}' -- " + "{agent_id}"
    be = CliAgentBackend(
        name="openclawfake",
        command=cmd,
        resume_command=cmd,
        id_source="provisioned",
        transcript_format="openclaw_json",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert out == "hello"


# --- stateful CLI schema validation ----------

from pydantic import ValidationError


def test_cli_config_stateless_rejects_agent_id() -> None:
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(name="x", command="claude -p {prompt} --session-id {agent_id}")


def test_cli_config_provisioned_requires_agent_id_in_command() -> None:
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(
            name="x",
            command="claude -p {prompt}",
            resume_command="claude -p {prompt} --resume {agent_id}",
            id_source="provisioned",
        )


def test_cli_config_derived_rejects_agent_id_in_command() -> None:
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(
            name="x",
            command="codex exec {prompt} --session {agent_id}",
            resume_command="codex exec resume {agent_id} {prompt}",
            id_source="derived",
        )


def test_cli_config_resume_requires_agent_id() -> None:
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(
            name="x",
            command="claude -p {prompt} --session-id {agent_id}",
            resume_command="claude -p {prompt}",
        )


def test_cli_config_requires_mcp_file_on_both_create_and_resume() -> None:
    with pytest.raises(ValidationError, match="mcps is set"):
        ThirdPartyCliSubagentConfig(name="x", command="agent {prompt}", mcps=["github"])
    with pytest.raises(ValidationError, match="both contain"):
        ThirdPartyCliSubagentConfig(
            name="x",
            command="agent {agent_id} {mcp_file}",
            resume_command="agent --resume {agent_id}",
            mcps=["github"],
        )


def test_cli_config_allows_an_empty_mcp_file_contract() -> None:
    config = ThirdPartyCliSubagentConfig(name="x", command="agent {prompt_file} {mcp_file}")
    assert config.mcps is None


def test_cli_config_valid_stateful_provisioned_round_trips_camel() -> None:
    cfg = ThirdPartyCliSubagentConfig(
        name="claude_code",
        command="claude -p {prompt} --session-id {agent_id}",
        resume_command="claude -p {prompt} --resume {agent_id}",
        transcript_format="claude_stream_json",
    )
    dumped = cfg.model_dump(by_alias=True)
    assert dumped["resumeCommand"] == "claude -p {prompt} --resume {agent_id}"
    assert dumped["idSource"] == "provisioned"
    assert dumped["transcriptFormat"] == "claude_stream_json"
    # camelCase is accepted on the way back in.
    assert ThirdPartyCliSubagentConfig(**dumped).resume_command == cfg.resume_command


# --- declared capabilities ----------


def test_stateful_declaration_must_agree_with_the_resume_mechanism() -> None:
    """The roster advertises statefulness and the DAG pre-check enforces it, so a
    declaration the mechanism cannot honour is rejected at write time rather than
    surfacing as a node that quietly restarts from scratch."""
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(name="x", command="cat {prompt}", stateful=True)
    with pytest.raises(ValidationError):
        ThirdPartyCliSubagentConfig(
            name="x",
            command="claude -p {prompt} --session-id {agent_id}",
            resume_command="claude -p {prompt} --resume {agent_id}",
            stateful=False,
        )


def test_stateful_declaration_that_matches_is_accepted() -> None:
    stateless = ThirdPartyCliSubagentConfig(name="x", command="cat {prompt}", stateful=False)
    stateful = ThirdPartyCliSubagentConfig(
        name="y",
        command="claude -p {prompt} --session-id {agent_id}",
        resume_command="claude -p {prompt} --resume {agent_id}",
        stateful=True,
    )
    assert third_party_agent_meta(stateless).stateful is False
    assert third_party_agent_meta(stateful).stateful is True


def test_http_agent_may_declare_itself_stateful() -> None:
    """Raven replays the message list itself for this kind, so stateful=True is honoured now."""
    cfg = ThirdPartyOpenAISubagentConfig(name="x", base_url="http://x", model="m", stateful=True)
    assert cfg.stateful is True


def test_local_file_access_defaults_by_kind_and_round_trips_camel() -> None:
    """A CLI agent is a local subprocess; an HTTP endpoint is presumed remote."""
    cli = ThirdPartyCliSubagentConfig(name="x", command="cat {prompt}")
    http = ThirdPartyOpenAISubagentConfig(name="y", base_url="http://x", model="m")
    assert cli.reads_local_files is True
    assert http.reads_local_files is False

    boxed = ThirdPartyCliSubagentConfig(name="x", command="cat {prompt}", reads_local_files=False)
    dumped = boxed.model_dump(by_alias=True)
    assert dumped["readsLocalFiles"] is False
    assert ThirdPartyCliSubagentConfig(**dumped).reads_local_files is False


# --- instance registry ---------------------------------------------------

from raven.agent.loop.bundles import SubagentWiring, ToolWiring, TurnPolicy
from raven.agent.subagent.instances import InstanceRegistry


async def test_registry_commit_then_lookup(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    assert await reg.lookup("web:s1", "claude_code", "refactor") is None
    await reg.commit("web:s1", "claude_code", "refactor", "sess-abc")
    assert await reg.lookup("web:s1", "claude_code", "refactor") == "sess-abc"
    # Scoped by session and by agent, not by handle alone.
    assert await reg.lookup("web:s2", "claude_code", "refactor") is None
    assert await reg.lookup("web:s1", "codex", "refactor") is None


async def test_registry_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "inst.json"
    await InstanceRegistry(path=path).commit("web:s1", "codex", "h", "th_9")
    assert await InstanceRegistry(path=path).lookup("web:s1", "codex", "h") == "th_9"


async def test_registry_list_filters_by_session(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("web:s1", "claude_code", "a", "id-a")
    await reg.commit("web:s2", "claude_code", "b", "id-b")
    handles = {r["handle"] for r in reg.list_instances("web:s1")}
    assert handles == {"a"}
    assert len(reg.list_instances()) == 2


async def test_registry_keeps_old_records(tmp_path: Path) -> None:
    # No time-based expiry: an instance stays resumable for as long as its
    # session exists, however long ago it was last used.
    path = tmp_path / "inst.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "instances": [
                    {
                        "sessionKey": "web:s1",
                        "agent": "claude_code",
                        "handle": "old",
                        "agentId": "x",
                        "createdAtMs": 1,
                        "updatedAtMs": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    reg = InstanceRegistry(path=path)
    assert [r["handle"] for r in reg.list_instances()] == ["old"]
    assert await reg.lookup("web:s1", "claude_code", "old") == "x"


async def test_registry_delete_session_removes_only_that_session(tmp_path: Path) -> None:
    path = tmp_path / "inst.json"
    reg = InstanceRegistry(path=path)
    await reg.commit("web:s1", "claude_code", "a", "id-a")
    await reg.commit("web:s1", "codex", "b", "id-b")
    await reg.commit("web:s2", "claude_code", "c", "id-c")

    assert await reg.delete_session("web:s1") == 2
    assert [r["handle"] for r in reg.list_instances()] == ["c"]
    # Deleting an unknown session is a no-op, not an error.
    assert await reg.delete_session("web:nope") == 0
    # The removal is persisted, not just cached.
    assert [r["handle"] for r in InstanceRegistry(path=path).list_instances()] == ["c"]


async def test_registry_tolerates_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "inst.json"
    path.write_text("{ not json", encoding="utf-8")
    reg = InstanceRegistry(path=path)
    assert reg.list_instances() == []
    await reg.commit("web:s1", "codex", "h", "th_1")
    assert await reg.lookup("web:s1", "codex", "h") == "th_1"


async def test_registry_commit_survives_flush_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # On OSError from _flush, commit does not raise; the mapping stays live in-process
    # but persistence is lost (will not survive restart).
    reg = InstanceRegistry(path=tmp_path / "inst.json")

    def failing_flush() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(reg, "_flush", failing_flush)
    # commit does not raise even though _flush raises.
    await reg.commit("web:s1", "claude_code", "h", "agent_123")
    # Mapping is live in-process.
    assert await reg.lookup("web:s1", "claude_code", "h") == "agent_123"


async def test_registry_upsert_dag_node_roundtrip(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.upsert_dag_node("web:s1", "run-1", "analyze", "claude_code", "running")
    rows = reg.list_instances("web:s1")
    assert len(rows) == 1
    assert rows[0]["kind"] == "dag-node"
    assert rows[0]["handle"] == "run-1/analyze"
    assert rows[0]["runId"] == "run-1"
    assert rows[0]["nodeId"] == "analyze"
    assert rows[0]["status"] == "running"

    created = rows[0]["createdAtMs"]
    await reg.upsert_dag_node("web:s1", "run-1", "analyze", "claude_code", "completed")
    rows = reg.list_instances("web:s1")
    # An update, not a second row, and the creation time survives.
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert rows[0]["createdAtMs"] == created


async def test_registry_dag_node_row_carries_a_branch_outcome_until_a_write_without_one(tmp_path: Path) -> None:
    """Until the manifest is written, the row is the only record of what a branch
    decided. Each key is there only when given -- an empty selection is given -- and
    the row is rebuilt on every write, so it says what the latest write said."""
    path = tmp_path / "inst.json"
    reg = InstanceRegistry(path=path)
    await reg.upsert_dag_node(
        "web:s1", "run-1", "triage", "claude_code", "completed", selected_routes=["docs"], route_evidence="asks how"
    )
    await reg.upsert_dag_node("web:s1", "run-1", "scan", "claude_code", "completed", selected_routes=[])
    await reg.upsert_dag_node("web:s1", "run-1", "fix", "claude_code", "not_executed", reason="when_false")

    rows = {r["nodeId"]: r for r in InstanceRegistry(path=path).list_instances("web:s1")}
    assert (rows["triage"]["selectedRoutes"], rows["triage"]["routeEvidence"]) == (["docs"], "asks how")
    assert "reason" not in rows["triage"]
    assert rows["scan"]["selectedRoutes"] == [], "a decision node that chose nothing has still decided"
    assert "routeEvidence" not in rows["scan"]
    assert rows["fix"]["reason"] == "when_false"
    assert not {"selectedRoutes", "routeEvidence"} & set(rows["fix"])

    await reg.upsert_dag_node("web:s1", "run-1", "triage", "claude_code", "running")
    row = next(r for r in reg.list_instances("web:s1") if r["nodeId"] == "triage")
    assert set(row) == {
        "kind",
        "sessionKey",
        "agent",
        "handle",
        "runId",
        "nodeId",
        "status",
        "createdAtMs",
        "updatedAtMs",
    }, "a write without an outcome leaves none behind"


async def test_registry_dag_node_persists_and_coexists_with_cli(tmp_path: Path) -> None:
    path = tmp_path / "inst.json"
    reg = InstanceRegistry(path=path)
    await reg.commit("web:s1", "claude_code", "refactor", "sess-a")
    await reg.upsert_dag_node("web:s1", "run-1", "review", "codex", "running")

    reloaded = InstanceRegistry(path=path)
    kinds = {r["handle"]: r["kind"] for r in reloaded.list_instances("web:s1")}
    assert kinds == {"refactor": "cli", "run-1/review": "dag-node"}
    # The CLI lookup path must not see the DAG row.
    assert await reloaded.lookup("web:s1", "claude_code", "refactor") == "sess-a"


async def test_registry_legacy_record_without_kind_reads_as_cli(tmp_path: Path) -> None:
    path = tmp_path / "inst.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "instances": [
                    {
                        "sessionKey": "web:s1",
                        "agent": "claude_code",
                        "handle": "old",
                        "agentId": "x",
                        "createdAtMs": 1,
                        "updatedAtMs": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    reg = InstanceRegistry(path=path)
    assert reg.list_instances()[0]["kind"] == "cli"
    assert await reg.lookup("web:s1", "claude_code", "old") == "x"


async def test_registry_delete_session_removes_dag_nodes_too(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("web:s1", "claude_code", "h", "sess-a")
    await reg.upsert_dag_node("web:s1", "run-1", "n", "codex", "running")
    await reg.upsert_dag_node("web:s2", "run-2", "n", "codex", "running")
    assert await reg.delete_session("web:s1") == 2
    assert [r["handle"] for r in reg.list_instances()] == ["run-2/n"]


# --- stateful CLI backend ------------------------------------------------


async def test_cli_backend_substitutes_provisioned_agent_id(tmp_path: Path) -> None:
    be = CliAgentBackend(
        name="idecho",
        command="printf %s {agent_id}",
        resume_command="printf resumed-%s {agent_id}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    first = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # Provisioned: raven minted a uuid and passed it through.
    assert first and first != "{agent_id}"
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert second == f"resumed-{first}"


async def test_cli_backend_provisioned_id_is_a_uuid_whatever_the_handle(tmp_path: Path) -> None:
    # The handle is a registry key, never the CLI's session id. It falls back to
    # task_id (8 hex chars) when the caller omits `instance`, and claude rejects
    # a non-UUID --session-id outright, so the minted id must not derive from it.
    be = CliAgentBackend(
        name="idecho",
        command="printf %s {agent_id}",
        resume_command="printf resumed-%s {agent_id}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    minted = await be.run("t", task_id="deadbeef", workspace=tmp_path, executor=None, session_key="s")
    assert uuid.UUID(minted)  # raises ValueError if the handle leaked through
    assert minted != "deadbeef"


async def test_cli_backend_stateless_ignores_instance(tmp_path: Path) -> None:
    be = CliAgentBackend(name="pf", command="printf %s {prompt}")
    out = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert out == "hi"


async def test_one_stateful_handle_admits_one_run_at_a_time(tmp_path: Path) -> None:
    """A handle names one session inside the CLI's own store, so two runs
    resuming it at once interleave or corrupt that session.

    Two backend objects on purpose: the DAG tool and the sub-agent manager each
    build their own from the same config, so a lock held on a backend instance
    would not stop a spawn and a DAG node meeting on one handle. The nodes of a
    single DAG run are already serialized by the runner; this is the case that
    is not.
    """
    script = tmp_path / "slow.sh"
    script.write_text("sleep 0.2\nprintf ok\n", encoding="utf-8")
    live = 0
    peak = 0

    def _backend() -> CliAgentBackend:
        return CliAgentBackend(
            name="agent",
            command=f"sh {script}",
            resume_command=f"sh {script} {{agent_id}}",
            registry=InstanceRegistry(path=tmp_path / "inst.json"),
        )

    async def _run(be: CliAgentBackend, task_id: str) -> None:
        nonlocal live, peak
        original = be._attempt

        async def _counted(*a, **kw):
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            try:
                return await original(*a, **kw)
            finally:
                live -= 1

        be._attempt = _counted
        await be.run("hi", task_id=task_id, workspace=tmp_path, executor=None, session_key="s1", instance="author")

    await asyncio.gather(_run(_backend(), "t1"), _run(_backend(), "t2"))

    assert peak == 1, f"{peak} runs held the handle 'author' at once"


async def test_an_unnamed_handle_does_not_serialize_runs_that_share_nothing(tmp_path: Path) -> None:
    """Without an `instance` there is no session to protect, so no lock.

    The handle falls back to `task_id`, which for a DAG node is its
    author-chosen id -- so two graphs that both contain a node called
    `research` meet on one key while sharing nothing: neither resumes, each
    mints its own agent_id. Serializing them costs more than their own time,
    because a node holds its slot on the shared dispatch gate while it waits,
    so unrelated spawns queue behind a lock that guards nothing.
    """
    script = tmp_path / "slow.sh"
    script.write_text("sleep 0.2\nprintf ok\n", encoding="utf-8")
    live = 0
    peak = 0

    def _backend() -> CliAgentBackend:
        return CliAgentBackend(
            name="agent",
            command=f"sh {script}",
            resume_command=f"sh {script} {{agent_id}}",
            registry=InstanceRegistry(path=tmp_path / "inst.json"),
        )

    async def _run(be: CliAgentBackend) -> None:
        original = be._attempt

        async def _counted(*a: Any, **kw: Any) -> str:
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            try:
                return await original(*a, **kw)
            finally:
                live -= 1

        be._attempt = _counted
        await be.run("hi", task_id="research", workspace=tmp_path, executor=None, session_key="s1")

    await asyncio.gather(_run(_backend()), _run(_backend()))

    assert peak == 2, f"two unnamed runs on the id 'research' serialized (peak {peak})"


def _handle_probe_cmd(tmp_path: Path) -> str:
    """A stateful CLI that logs `<mode> <agent_id>` per invocation."""
    log = tmp_path / "invocations.log"
    script = tmp_path / "probe.sh"
    script.write_text(f'printf "%s %s\\n" "$1" "$2" >> {log}\nprintf ok\n', encoding="utf-8")
    return f"sh {script}"


def _invocations(tmp_path: Path) -> list[tuple[str, str]]:
    lines = (tmp_path / "invocations.log").read_text().strip().splitlines()
    return [(ln.split()[0], ln.split()[1]) for ln in lines]


async def test_a_run_without_a_named_instance_never_resumes_an_earlier_one(tmp_path: Path) -> None:
    """The handle falls back to ``task_id``, which for a DAG node is its
    author-chosen id -- so a second graph with a node called ``n`` would pick up
    the first graph's session having asked for nothing of the sort. Only an
    explicit ``instance`` may resume.
    """
    base = _handle_probe_cmd(tmp_path)
    be = CliAgentBackend(
        name="writer",
        command=f"{base} CREATE {{agent_id}}",
        resume_command=f"{base} RESUME {{agent_id}}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    for _ in range(2):
        await be.run("hi", task_id="n", workspace=tmp_path, executor=None, session_key="web:s1")

    modes = [mode for mode, _ in _invocations(tmp_path)]
    ids = {agent_id for _, agent_id in _invocations(tmp_path)}
    assert modes == ["CREATE", "CREATE"]
    assert len(ids) == 2, "the second run inherited the first run's session"
    # The binding is still recorded: it is what says which session a node ran
    # in, and the web monitor reads it by `<agent>/<node id>`.
    assert await be._registry.lookup("web:s1", "writer", "n") is not None


async def test_a_named_instance_still_resumes(tmp_path: Path) -> None:
    """The other half of the rule: naming a handle is how a caller asks for the
    session to carry over, and that must keep working."""
    base = _handle_probe_cmd(tmp_path)
    be = CliAgentBackend(
        name="writer",
        command=f"{base} CREATE {{agent_id}}",
        resume_command=f"{base} RESUME {{agent_id}}",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    for _ in range(2):
        await be.run("hi", task_id="n", workspace=tmp_path, executor=None, session_key="web:s1", instance="author")

    modes = [mode for mode, _ in _invocations(tmp_path)]
    ids = {agent_id for _, agent_id in _invocations(tmp_path)}
    assert modes == ["CREATE", "RESUME"]
    assert len(ids) == 1


def _fixture_cmd(tmp_path: Path, name: str, lines: list[str]) -> str:
    """A `cat` command that replays a canned transcript.

    The transcript must reach the backend through a file, not inline in the
    command: `command` is parsed with shlex.split, which strips JSON's double
    quotes ('{"type":"x"}' -> '{type:x}') and splits on the newlines, so an
    inline JSONL fixture never survives to the parser.
    """
    path = tmp_path / name
    path.write_text("\n".join(lines), encoding="utf-8")
    return f"cat {path}"


def _split_stream_cmd(tmp_path: Path, stdout_text: str, stderr_text: str) -> str:
    """A script that writes the reply to stdout and the session id to stderr.

    A script file, not an inline command: `command` goes through shlex.split,
    which would eat the redirection and the quoting.
    """
    path = tmp_path / "split_stream.sh"
    path.write_text(f"printf %s {stdout_text!r}\nprintf %s {stderr_text!r} >&2\n", encoding="utf-8")
    return f"sh {path}"


async def test_cli_backend_derived_id_from_stderr(tmp_path: Path) -> None:
    # hermes prints the reply on stdout and `session_id: <id>` on stderr, so the
    # transcript for id recovery has to be both streams.
    be = CliAgentBackend(
        name="hermesfake",
        command=_split_stream_cmd(tmp_path, "the answer", "session_id: 20260805_093449_6486bf"),
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        transcript_format="text",
        session_id_pattern=r"session_id:\s*(\S+)",
        output_pattern=r"(?s)\A(.*?)\s*\Z",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    first = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # output_pattern selects stdout, so the stderr id line stays out of the reply.
    assert first == "the answer"
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert second == "resumed-20260805_093449_6486bf"


async def test_cli_backend_prefers_stdout_id_over_stderr(tmp_path: Path) -> None:
    # stdout stays authoritative: a CLI that prints the id on both streams must
    # not have the stderr copy win.
    be = CliAgentBackend(
        name="bothstreams",
        command=_split_stream_cmd(tmp_path, "session_id: from-stdout", "session_id: from-stderr"),
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        transcript_format="text",
        session_id_pattern=r"session_id:\s*(\S+)",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert second == "resumed-from-stdout"


async def test_cli_backend_derived_id_from_codex_jsonl(tmp_path: Path) -> None:
    cmd = _fixture_cmd(
        tmp_path,
        "codex.jsonl",
        [
            '{"type":"thread.started","thread_id":"th_7"}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"done"}}',
        ],
    )
    be = CliAgentBackend(
        name="codexfake",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        transcript_format="codex_jsonl",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    first = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert first == "done"  # reply extracted, not the raw JSONL
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert second == "resumed-th_7"  # id was derived from the transcript and reused


async def test_cli_backend_claude_stream_json_extracts_result(tmp_path: Path) -> None:
    cmd = _fixture_cmd(
        tmp_path,
        "claude.jsonl",
        [
            '{"type":"system","subtype":"init","session_id":"s1"}',
            '{"type":"result","is_error":false,"result":"the answer","session_id":"s1"}',
        ],
    )
    be = CliAgentBackend(name="claudefake", command=cmd, transcript_format="claude_stream_json")
    assert await be.run("q", task_id="t1", workspace=tmp_path, executor=None) == "the answer"


async def test_cli_backend_claude_is_error_raises_on_zero_exit(tmp_path: Path) -> None:
    # `cat` exits 0; only is_error marks the failure.
    cmd = _fixture_cmd(
        tmp_path,
        "claude-err.jsonl",
        ['{"type":"result","is_error":true,"result":"blew up","session_id":"s1"}'],
    )
    be = CliAgentBackend(name="claudefake", command=cmd, transcript_format="claude_stream_json")
    with pytest.raises(RuntimeError, match="blew up"):
        await be.run("q", task_id="t1", workspace=tmp_path, executor=None)


async def test_cli_backend_failed_create_does_not_bind_handle(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    be = CliAgentBackend(
        name="boom",
        command="false {agent_id}",
        resume_command="printf resumed-%s {agent_id}",
        registry=reg,
    )
    with pytest.raises(RuntimeError):
        await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # Deferred commit: a poisoned handle would resume a session that never existed.
    assert await reg.lookup("s", "boom", "h") is None


async def test_cli_backend_output_pattern_extracts_reply(tmp_path: Path) -> None:
    be = CliAgentBackend(name="pat", command="printf 'noise BEGIN kept END noise'", output_pattern=r"BEGIN (.*?) END")
    assert await be.run("x", task_id="t1", workspace=tmp_path, executor=None) == "kept"


async def test_cli_backend_derived_without_id_warns(tmp_path: Path) -> None:
    be = CliAgentBackend(
        name="noid",
        command="printf %s plain-text-output",
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert out.startswith("plain-text-output")
    assert "not resumable" in out


async def test_cli_backend_truncation_crosses_the_boundary_as_a_stated_fact(tmp_path: Path) -> None:
    """A capped reply says so, and the whole of it survives the cap.

    The defect this covers: the sub-agent's answer was sliced at the process
    boundary and nothing downstream could tell. The reply read as complete, the
    run was recorded completed, and the record advertised as the way back to the
    full result was written from the same sliced string.
    """
    from raven.agent.subagent import activity

    whole = "".join(f"line-{n}\n" for n in range(400))
    be = CliAgentBackend(name="verbose", command=_fixture_cmd(tmp_path, "long.txt", [whole]), max_output_chars=2000)
    with activity.collecting() as did:
        out = await be.run("research", task_id="t1", workspace=tmp_path, executor=None)

    assert len(out) <= 2000
    assert "[raven] Output truncated" in out
    assert f"of {len(whole.strip())} characters" in out
    assert did.full_output == whole.strip(), "the record's copy must be the answer, not the head of it"
    assert did.truncation["output_truncated"] is True
    assert did.truncation["output_chars_returned"] < did.truncation["output_chars_total"]
    assert did.truncation["output_chars_discarded"] > 0
    assert did.as_meta()["output_truncation_reason"] == "max_output_chars"


async def test_cli_backend_says_nothing_about_truncation_when_it_fits(tmp_path: Path) -> None:
    """The notice is a report of a loss, not a disclaimer on every reply."""
    from raven.agent.subagent import activity

    be = CliAgentBackend(name="brief", command="cat", max_output_chars=2000)
    with activity.collecting() as did:
        out = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None)

    assert out == "hi"
    assert did.full_output is None
    assert did.truncation == {}
    assert "output_truncated" not in did.as_meta()


async def test_cli_backend_truncation_preserves_warning(tmp_path: Path) -> None:
    # When base output exceeds max_output_chars and no id is extracted,
    # the warning must still appear in full, not be truncated away.
    large_output = "x" * 500
    cmd = _fixture_cmd(tmp_path, "large.txt", [large_output])
    be = CliAgentBackend(
        name="noid",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        max_output_chars=200,
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    warning_text = "[raven] Warning: no session id could be extracted"
    assert warning_text in out
    assert out.endswith("output, so this instance is not resumable. Use a new handle to recreate.")
    assert len(out) <= 200


async def test_cli_backend_truncation_respects_cap_below_warning_length(
    tmp_path: Path,
) -> None:
    # Edge case: when max_output_chars is smaller than the warning length (140 chars),
    # the returned string must still respect the cap, never exceed it.
    large_output = "x" * 500
    cmd = _fixture_cmd(tmp_path, "large.txt", [large_output])
    be = CliAgentBackend(
        name="noid",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        max_output_chars=50,
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    out = await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert len(out) <= 50


async def test_cli_backend_derived_id_from_regex_pattern(tmp_path: Path) -> None:
    cmd = _fixture_cmd(
        tmp_path,
        "plaintext.txt",
        ["Session started: sess-abc-123"],
    )
    be = CliAgentBackend(
        name="plaintext",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        id_source="derived",
        transcript_format="text",
        session_id_pattern=r"Session started: ([a-z0-9-]+)",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    first = await be.run("task", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert "Session started: sess-abc-123" in first
    second = await be.run("task", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert "resumed-sess-abc-123" in second


async def test_cli_backend_stateful_is_error_does_not_bind_handle(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    cmd = _fixture_cmd(
        tmp_path,
        "error.jsonl",
        ['{"type":"result","is_error":true,"result":"something failed","session_id":"s1"}'],
    )
    be = CliAgentBackend(
        name="claudefake",
        command=cmd,
        resume_command="printf resumed-%s {agent_id}",
        transcript_format="claude_stream_json",
        registry=reg,
    )
    with pytest.raises(RuntimeError, match="something failed"):
        await be.run("q", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert await reg.lookup("s", "claudefake", "h") is None


async def test_cli_backend_resume_failure_forgets_and_retries_as_create(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    be = CliAgentBackend(
        name="flaky",
        command="printf %s {agent_id}",
        resume_command="false {agent_id}",
        registry=reg,
    )
    first = await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert uuid.UUID(first)
    # Every resume of `h` now fails (`false`), as if the CLI's own session
    # store had pruned that id; the backend must drop it and retry as a create
    # rather than wedging the handle.
    second = await be.run("t", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert uuid.UUID(second)
    assert second != first
    assert await reg.lookup("s", "flaky", "h") == second


async def test_resume_fallback_reuses_one_mcp_file_and_deletes_it(tmp_path: Path) -> None:
    paths: list[str] = []
    payloads: list[dict[str, Any]] = []

    class RecordingBackend(CliAgentBackend):
        async def _exec(
            self,
            template: str,
            task: str,
            task_id: str,
            cwd: str,
            agent_id: str | None,
            attempts: list[dict[str, Any]] | None = None,
            on_delta: Any = None,
            runtime_env: dict[str, str] | None = None,
            mcp_file: str | None = None,
        ) -> tuple[str, str]:
            assert mcp_file is not None
            paths.append(mcp_file)
            payloads.append(json.loads(Path(mcp_file).read_text(encoding="utf-8")))
            if template == self.resume_command:
                raise CliAgentExitedError("stale session")
            return "created", ""

    registry = InstanceRegistry(path=tmp_path / "inst.json")
    await registry.commit("s", "handoff", "h", "stale")
    backend = RecordingBackend(
        name="handoff",
        command="agent {agent_id} {mcp_file}",
        resume_command="resume {agent_id} {mcp_file}",
        registry=registry,
    )

    assert (
        await backend.run(
            "task",
            task_id="mcp-resume",
            workspace=tmp_path,
            executor=None,
            session_key="s",
            instance="h",
        )
        == "created"
    )
    assert len(paths) == 2 and paths[0] == paths[1]
    assert payloads[0] == payloads[1] == {"tools": {"mcpServers": {}, "disabledTools": []}}
    assert not Path(paths[0]).exists()


async def test_cli_mcp_file_expands_host_env_and_keeps_carried_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_HANDOFF_SECRET", "s3")
    payloads: list[dict[str, Any]] = []

    class RecordingBackend(CliAgentBackend):
        async def _exec(
            self,
            template: str,
            task: str,
            task_id: str,
            cwd: str,
            agent_id: str | None,
            attempts: list[dict[str, Any]] | None = None,
            on_delta: Any = None,
            runtime_env: dict[str, str] | None = None,
            mcp_file: str | None = None,
        ) -> tuple[str, str]:
            assert mcp_file is not None
            payloads.append(json.loads(Path(mcp_file).read_text(encoding="utf-8")))
            return "ok", ""

    host = MCPServerConfig(command="mcp-files", env={"TOKEN": "${MCP_HANDOFF_SECRET}"})
    carried = MCPServerConfig(command="mcp-carried", env={"TOKEN": "${MCP_HANDOFF_SECRET}"}, source="catalog")
    backend = RecordingBackend(name="handoff", command="agent {mcp_file}")
    grant = McpGrant(granted=(GrantedServer("files", "stdio", host), GrantedServer("carried", "stdio", carried)))

    assert (
        await backend.run(
            "task",
            task_id="mcp-env",
            workspace=tmp_path,
            executor=None,
            session_key="s",
            mcp_grant=grant,
        )
        == "ok"
    )
    assert payloads[0]["tools"]["mcpServers"]["files"]["env"] == {"TOKEN": "s3"}
    assert payloads[0]["tools"]["mcpServers"]["carried"]["env"] == {"TOKEN": "${MCP_HANDOFF_SECRET}"}


async def test_a_transport_error_on_resume_keeps_the_binding(tmp_path: Path) -> None:
    """Only a hard non-zero exit is evidence the CLI's session store pruned the
    bound id. A link that drops -- the transport error the machine lane wraps
    the same way -- says nothing about the id, so unbinding on it made the next
    dispatch silently open a second session where the first was still valid."""
    link_down = True

    class LinkFlaky(CliAgentBackend):
        async def _exec(
            self,
            template: str,
            task: str,
            task_id: str,
            cwd: str,
            agent_id: str | None,
            attempts: list[dict[str, Any]] | None = None,
            on_delta: Any = None,
            runtime_env: dict[str, str] | None = None,
            mcp_file: str | None = None,
        ) -> tuple[str, str]:
            if link_down:
                raise RuntimeError("the machine's link dropped")
            return "fresh-session-reply", ""

    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("s", "flaky", "h", "bound-id")
    be = LinkFlaky(
        name="flaky",
        command="agent {agent_id}",
        resume_command="agent --resume {agent_id}",
        registry=reg,
    )

    with pytest.raises(RuntimeError, match="link dropped"):
        await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    assert await reg.lookup("s", "flaky", "h") == "bound-id", "the drop is not proof the session is gone"

    link_down = False
    assert (
        await be.run("t", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h")
        == "fresh-session-reply"
    )
    assert await reg.lookup("s", "flaky", "h") == "bound-id"


async def test_cli_backend_uses_the_prepared_dispatch_grant_without_resolving_again(tmp_path: Path) -> None:
    class PreparedBackend(CliAgentBackend):
        def resolve_mcp_grant(self, mcps: list[str] | None = None) -> McpGrant:
            raise AssertionError("dispatch grant was resolved twice")

        async def _exec(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            return "ok", ""

    backend = PreparedBackend(name="prepared", command="agent {mcp_file}")

    result = await backend.run(
        "task",
        task_id="prepared-grant",
        workspace=tmp_path,
        executor=None,
        mcp_grant=McpGrant(),
    )

    assert result == "ok"


async def test_cli_backend_create_after_failed_resume_also_fails_leaves_no_record(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("s", "allfail", "h", "stale-id")
    be = CliAgentBackend(
        name="allfail",
        command="false {agent_id}",
        resume_command="false {agent_id}",
        registry=reg,
    )
    with pytest.raises(RuntimeError):
        await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # The failed resume dropped the stale record; the retried create also
    # failed, so the error propagates and no record (stale or new) survives.
    assert await reg.lookup("s", "allfail", "h") is None


def test_only_the_measured_non_isolating_preset_withholds_session_mcp() -> None:
    """``sessionMcp`` is declared per agent because no handshake reports it.

    Measured: claude-agent-acp 0.66.0 and codex-acp 1.1.14 (and 0.81.1 and 1.13.1,
    the pins they moved to) keep one session's MCP servers to that session,
    opencode-ai 1.18.16 does not, and all three report
    the same ``mcpCapabilities``. Pinned as a table because getting it backwards
    is silent both ways -- a wrong ``false`` turns an agent's MCP off, a wrong
    ``true`` offers one dispatch's servers to every concurrent sibling, since
    raven pools one connection per agent name.

    The unmeasured acp presets default to true: withholding from an agent nobody
    has checked would turn off MCP for peers that work, which is the regression
    this field must not cause.
    """
    from raven.agent.subagent.presets import session_mcp_for

    presets = {p["name"]: p for p in third_party_subagent_presets()}
    # The resolved answer, not the raw key: a preset that says nothing resolves to
    # the permissive baseline, and that resolution is what a dispatch reads.
    declared = {
        name: session_mcp_for(ThirdPartyAcpSubagentConfig.model_validate(p))
        for name, p in presets.items()
        if p["kind"] == "acp"
    }
    # The measured three, pinned by value.
    assert declared["Claude Code"] is True
    assert declared["Codex"] is True
    assert declared["OpenCode"] is False
    # And nothing else withholds. Asserted as "the only false" rather than by
    # listing every other preset, so adding one cannot quietly arrive as a false.
    # The Mirasim rows are a measured exception of another kind: the Mirasim host
    # takes no MCP servers for one session, so withholding them is the honest
    # declaration there.
    mirasim = {row["name"] for row in mirasim_rows().values()}
    assert {name for name, isolates in declared.items() if not isolates} == {"OpenCode"} | mirasim


def test_a_row_written_before_the_field_existed_still_gets_the_measured_answer() -> None:
    """The case the shipped preset does not cover.

    A stored row is a full config and is never re-merged from the preset table
    when it loads, so an ``opencode`` row an operator already had carries no
    ``sessionMcp`` key at all. Reading that absence as "isolates" would leave the
    one agent measured not to isolate delivering as if it did -- and the operator
    would have to know that a field they never wrote now needs writing.

    Resolved from the row's ``preset`` instead, with an explicit value winning:
    an operator who answers for their own build is answering, and the answer that
    is merely missing is the one this fills in.
    """
    from raven.agent.subagent.presets import session_mcp_for

    def _cfg(**over):
        return ThirdPartyAcpSubagentConfig.model_validate({"kind": "acp", "command": "npx -y x", **over})

    # absent -> the preset's measured answer
    assert session_mcp_for(_cfg(name="opencode", preset="opencode")) is False
    assert session_mcp_for(_cfg(name="claude", preset="claude_code")) is True
    # absent with no preset at all (a hand-written row) -> the permissive baseline
    assert session_mcp_for(_cfg(name="mine")) is True
    # declared -> the row wins, in both directions
    assert session_mcp_for(_cfg(name="opencode", preset="opencode", sessionMcp=True)) is True
    assert session_mcp_for(_cfg(name="mine", sessionMcp=False)) is False


def test_the_roster_row_advertises_the_verdict_the_dispatch_will_reach() -> None:
    """The registry row, not just the backend, has to carry the effective answer.

    ``injectable.mcps`` was the transport-level fact -- an acp peer takes an
    ``mcpServers`` field -- and the playbook generator reads it to decide whether
    a node may require a server. On the shipped opencode preset that advertised
    injection while the dispatch withholds the servers for isolation, so a
    generated work order could assign a required server to the one agent measured
    not to keep it to the session, and the run would proceed without it.
    """
    from raven.agent.subagent.registry import _row_for

    def _cfg(**over):
        return ThirdPartyAcpSubagentConfig.model_validate({"kind": "acp", "command": "npx -y x", **over})

    assert _row_for(_cfg(name="opencode", preset="opencode")).injectable.mcps is False
    assert _row_for(_cfg(name="claude", preset="claude_code")).injectable.mcps is True
    # And the operator's own answer still wins, in the direction that turns it on.
    assert _row_for(_cfg(name="opencode", preset="opencode", sessionMcp=True)).injectable.mcps is True


def test_the_backend_and_the_roster_cannot_disagree_about_delivery() -> None:
    """One predicate answers both, so a peer is never advertised what it is denied."""
    from raven.agent.subagent.backends import build_third_party_backend, session_mcp_effective
    from raven.agent.subagent.registry import _row_for

    for over in (
        {"name": "opencode", "preset": "opencode"},
        {"name": "claude", "preset": "claude_code"},
        {"name": "opencode", "preset": "opencode", "sessionMcp": True},
        {"name": "mine"},
    ):
        cfg = ThirdPartyAcpSubagentConfig.model_validate({"kind": "acp", "command": "npx -y x", **over})
        backend = build_third_party_backend(cfg)
        assert _row_for(cfg).injectable.mcps is not backend._session_mcp_refused, over
        assert session_mcp_effective(cfg) is not backend._session_mcp_refused, over


def test_the_resolved_answer_is_what_reaches_the_backend() -> None:
    """Through ``build_third_party_backend``, because the resolver is only worth
    anything at the seam the dispatch actually reads."""
    stored_before_the_field = {
        "name": "opencode",
        "preset": "opencode",
        "kind": "acp",
        "command": "npx -y opencode-ai@1.18.16 acp",
        "readyTimeoutMs": 120000,
    }
    backend = build_third_party_backend(ThirdPartyAcpSubagentConfig.model_validate(stored_before_the_field))
    assert backend.session_mcp is False


def test_the_declaration_survives_being_added_from_a_preset() -> None:
    """``subagents_add`` builds the entry from the preset and then overlays only
    presentation and MCP-policy fields, so a preset that withholds keeps
    withholding on a row a user created through the UI. Pinned because the
    overlay is an allowlist: a rewrite that built the entry from that list
    instead would drop this silently, and the gate would stop applying to every
    agent anyone added rather than hand-wrote."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    entry = third_party_subagent_preset("opencode")
    entry["name"] = "my-opencode"
    entry["mcps"] = ["db"]
    cfg = ThirdPartyAcpSubagentConfig.model_validate(entry)
    assert cfg.name == "my-opencode"
    assert cfg.session_mcp is False


def test_presets_are_valid_and_complete() -> None:
    presets = {p["name"]: p for p in third_party_subagent_presets()}
    # Names, so they are the agents' own official spelling and not the table keys.
    assert set(presets) == {
        "Claude Code",
        "Codex",
        "MiniMax Code",
        "MiroThinker",
        "OpenClaw",
        "Hermes Agent",
        "OpenCode",
        "DSH",
    } | {p["name"] for p in ACP_REGISTRY_PRESETS.values()} | {p["name"] for p in mirasim_rows().values()}
    # One row per key: a name collision would silently drop a preset here.
    assert len(presets) == len(THIRD_PARTY_SUBAGENT_PRESETS) + len(mirasim_rows())
    # Every preset validates against the schema (discriminated union), so "Add
    # from preset" can never produce a config the write path would reject ...
    cfg = SubagentsConfig(agents=list(presets.values()))
    assert len(cfg.agents) == len(presets)
    # ... and each one builds into a concrete backend.
    for entry in cfg.agents:
        assert build_third_party_backend(entry) is not None

    # One preset per agent, each already carrying that agent's transport: there is
    # no second preset for the same tool over a different one, because connecting
    # must not have to try two transports (and the cli test dispatch spends the
    # user's own quota to answer a question the repo already knows). A Mirasim row
    # is not that: it is the agent on Mirasim's accounts and routes, a different
    # thing to delegate to, and it speaks acp like the rest.
    assert {name for name, p in presets.items() if p["kind"] == "acp"} == {
        "Claude Code",
        "Codex",
        "MiniMax Code",
        "OpenCode",
        "Hermes Agent",
        "OpenClaw",
        "DSH",
    } | {p["name"] for p in ACP_REGISTRY_PRESETS.values()} | {p["name"] for p in mirasim_rows().values()}
    assert presets["MiroThinker"]["kind"] == "openai"

    for name, acp in ((n, p) for n, p in presets.items() if p["kind"] == "acp"):
        # An acp command starts a server, so it carries no task placeholder, and
        # none of the cli fields that declare what a handshake reports.
        assert not any(ph in acp["command"] for ph in ("{prompt}", "{prompt_file}", "{agent_id}")), name
        assert not (set(acp) & {"resumeCommand", "idSource", "transcriptFormat", "stateful", "readsLocalFiles"}), name

    # Which rows may fetch, and that a fetched one is pinned, is asserted for
    # every preset in test_no_preset_downloads_the_agent_itself.

    # Measured: `openclaw acp` is a gateway-backed bridge and did not answer
    # `initialize` within 20s, so the shared default would report a working
    # install unreachable.
    assert presets["OpenClaw"]["readyTimeoutMs"] > presets["Hermes Agent"]["readyTimeoutMs"]


_VERSION_PIN = re.compile(r"@\d+\.\d+\.\d+|==\d+\.\d+\.\d+")


def _fetched_package(argv: list[str]) -> str:
    """The package an ``npx`` / ``uvx`` command fetches, skipping its flags."""
    return next(tok for tok in argv[1:] if not tok.startswith("-"))


def test_no_preset_downloads_the_agent_itself() -> None:
    """A preset may fetch an ACP shim. It may never fetch the agent.

    Two halves of one rule. A shim is plumbing raven brings along: it carries no
    credential, nobody installs it on purpose, and there is no local build to
    defer to -- so fetching it is right, and pinning it is what keeps ``npx -y``
    from silently changing which shim build runs.

    The agent itself is the opposite on every count. It is what the user
    installed, logged into and configured, so fetching a second copy at a version
    chosen here would run a build they never picked against the login they did.
    It would also report the agent as installed when it is absent, because
    ``_probe_acp`` resolves ``argv[0]`` and ``npx`` always resolves; naming the
    local executable is what makes that probe tell the truth.

    A shim raven ships is fetched by nobody: it is a raven module run on raven's
    own interpreter, so its build is raven's and there is nothing to pin.
    """
    from raven.agent.subagent.presets import SHIM_LAUNCHED_PRESETS
    from raven.config.agent_names import is_bundled_shim_preset_name

    for preset in third_party_subagent_presets():
        if preset["kind"] != "acp":
            continue
        name = preset["name"]
        argv = shlex.split(preset["command"])
        # Membership is keyed by provenance, not by the row's display name: the
        # set says what the package is, and a name is the user's to change.
        if is_bundled_shim_preset_name(preset["preset"]):
            assert Path(argv[0]).is_absolute(), f"{name} runs {argv[0]!r}, not an interpreter"
            assert argv[1:3] == ["-P", "-m"] and argv[3].startswith("raven."), f"{name} runs {argv[1:4]}"
            assert not _VERSION_PIN.search(preset["command"]), name
        elif preset["preset"] in SHIM_LAUNCHED_PRESETS:
            assert argv[0] in ("npx", "uvx"), f"{name} is shim-launched but runs {argv[0]!r}"
            package = _fetched_package(argv)
            assert _VERSION_PIN.search(package), f"{name} fetches {package!r} unpinned"
            assert preset["readyTimeoutMs"] >= 120000, name
        else:
            assert argv[0] not in ("npx", "uvx"), f"{name} fetches the agent itself, not a shim"
            assert not _VERSION_PIN.search(preset["command"]), (
                f"{name} pins a version, but the user's own install decides the build"
            )


def test_no_preset_description_carries_operator_instructions() -> None:
    """The description is the roster line a dispatching model reads, nothing else.

    It renders into `spawn`'s and `run_subagent_dag`'s tool descriptions
    (:func:`raven.agent.subagent.backends.format_agent_listing`), so every word
    in it is prompt the model pays for on every turn, and it can only act on what
    the agent *is*. An install command, a login, an api key or a launch flag is
    addressed to a person, who cannot be reached here.

    This inverts the guard that used to stand here, which required an install
    line for the same field. What it protected is real, and it moved rather than
    being dropped: :func:`raven.agent.subagent.probe._missing_exe_detail` now
    names the package beside the executable, on the surface a person is actually
    reading. ``ACP_REGISTRY_INSTALL_HINTS`` holds those, keyed by provenance, and
    ``tests/test_subagent_probe.py`` pins both directions of it. This test's job
    is the other half: keeping the operator prose from coming back here.
    """
    from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS

    # The vocabulary the operator-facing halves were written in. A word list
    # cannot describe "addressed to a person", but it does catch the shapes this
    # table actually carried.
    operator_words = ("install", "login", "npx", "apikey", "api key", "subscription", "--")
    for key, preset in THIRD_PARTY_SUBAGENT_PRESETS.items():
        description = preset["description"]
        assert description, key
        found = [word for word in operator_words if word in description.lower()]
        assert not found, f"{key}: {found} is addressed to a person, not to the dispatching model"


def test_every_install_hint_names_a_row_that_defers_to_a_local_install() -> None:
    """A hint keyed by a name no preset has would never match, and say nothing.

    Two ways that goes wrong silently, so both are pinned: a key that is not in
    the table at all, and a key belonging to a shim-launched row, whose command
    is an ``npx`` one that always resolves -- the ``argv[0]`` branch these hints
    serve never fires there. The executable such a row needs is declared beside
    its own install in ``SHIM_REQUIRED_EXECUTABLES``, so a hint here would be a
    second spelling of it that nothing reads.
    """
    from raven.agent.subagent.acp_registry_presets import ACP_REGISTRY_INSTALL_HINTS
    from raven.agent.subagent.presets import SHIM_LAUNCHED_PRESETS

    unknown = set(ACP_REGISTRY_INSTALL_HINTS) - set(THIRD_PARTY_SUBAGENT_PRESETS)
    assert not unknown, f"install hints for presets that do not exist: {sorted(unknown)}"
    fetched = set(ACP_REGISTRY_INSTALL_HINTS) & SHIM_LAUNCHED_PRESETS
    assert not fetched, f"shim-launched rows declare their install in SHIM_REQUIRED_EXECUTABLES: {sorted(fetched)}"
    for key, hint in ACP_REGISTRY_INSTALL_HINTS.items():
        assert hint.strip() == hint and hint, key


def test_every_core_install_hint_names_a_row_that_defers_to_a_local_install() -> None:
    """The same invariant for the hints this repo writes for its own presets.

    The registry table above cannot hold these: its provenance is the registry,
    and a core preset added there would make that statement untrue.
    """
    from raven.agent.subagent.presets import INSTALL_HINTS, SHIM_LAUNCHED_PRESETS

    unknown = set(INSTALL_HINTS) - set(THIRD_PARTY_SUBAGENT_PRESETS)
    assert not unknown, f"install hints for presets that do not exist: {sorted(unknown)}"
    fetched = set(INSTALL_HINTS) & SHIM_LAUNCHED_PRESETS
    assert not fetched, f"shim-launched rows declare their install in SHIM_REQUIRED_EXECUTABLES: {sorted(fetched)}"
    for key, hint in INSTALL_HINTS.items():
        assert hint.strip() == hint and hint, key


def test_a_core_install_hint_reaches_its_row() -> None:
    from raven.agent.subagent.presets import install_hint_for
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    cfg = ThirdPartyAcpSubagentConfig(name="MiniMax Code", preset="minimax_code", command="mcode acp")
    assert install_hint_for(cfg) == "npm install -g @minimax-ai/code --allow-scripts=@minimax-ai/code,better-sqlite3"
    assert install_hint_for(ThirdPartyAcpSubagentConfig(name="mine", command="mcode acp")) is None


def test_the_minimax_row_runs_on_node_and_says_so() -> None:
    """MiniMax Code is a Node.js script with a floor its own package declares.

    ``cli.js`` starts with ``#!/usr/bin/env node`` and ``@minimax-ai/code``
    asks for ``>=22.19 <23 || >=24 <27``, so a Node.js that cannot run it dies
    at import -- before the handshake, with nothing that names Node.js. The row
    therefore gets the check ``qwen_code`` gets, and the floor it is compared
    against is the package's own word.
    """
    from raven.agent.subagent.presets import NODE_RUNTIME_PRESETS, runs_on_node
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    assert "minimax_code" in NODE_RUNTIME_PRESETS
    cfg = ThirdPartyAcpSubagentConfig(name="MiniMax Code", preset="minimax_code", command="mcode acp")
    assert runs_on_node(cfg)


def test_the_dsh_row_names_its_install_and_its_upgrade() -> None:
    """A machine without ``dsh``, or with one too old to know ``--profile acp``,
    is told what to run, not only the executable's name: DSH is published on npm
    as ``@deepseek-ai/dsh``, which is what puts ``dsh`` on PATH."""
    from raven.agent.subagent.presets import install_hint_for, upgrade_hint_for
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    cfg = ThirdPartyAcpSubagentConfig(name="DSH", preset="dsh", command="dsh --profile acp")
    assert install_hint_for(cfg) == "npm install -g @deepseek-ai/dsh"
    assert upgrade_hint_for(cfg) == "npm install -g @deepseek-ai/dsh@latest"


def test_the_dsh_row_runs_on_node_and_says_so() -> None:
    """DSH is a Node.js script with a floor its own package declares.

    ``lib/bin.js`` starts with ``#!/usr/bin/env node`` and ``@deepseek-ai/dsh``
    asks for ``>=24.9.0``, so an older Node.js ahead on the launch PATH is named
    as the cause instead of leaving its import error unexplained.
    """
    from raven.agent.subagent.presets import NODE_RUNTIME_PRESETS, runs_on_node
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    assert "dsh" in NODE_RUNTIME_PRESETS
    cfg = ThirdPartyAcpSubagentConfig(name="DSH", preset="dsh", command="dsh --profile acp")
    assert runs_on_node(cfg)


def test_the_minimax_sign_in_note_names_the_region_and_where_the_data_dir_goes() -> None:
    """The two facts the sign-in command alone does not carry.

    ``mcode login`` signs into the cn account site unless ``--region`` says
    otherwise, so a global account has to ask for its own; and the data
    directory reaches the agent through the row's own ``env`` map, which no
    page and no tool writes -- so the note has to name the file it goes in.
    """
    import json
    from pathlib import Path

    catalogue = json.loads(
        (Path(__file__).resolve().parents[1] / "i18n" / "messages.json").read_text(encoding="utf-8")
    )["ui"]
    sign_in = catalogue["gui.agent.minimax_sign_in_note"]
    assert "--region" in sign_in["en"]
    assert "MINIMAX_DATA_DIR" in sign_in["en"]
    assert "config.json" in sign_in["en"]
    assert sign_in["zh"]


def test_the_minimax_install_note_says_what_older_npm_does_with_the_approval() -> None:
    """The command carries a flag only npm 12 needs.

    npm 12 blocks install-time scripts, so the vendor's approval is what
    builds `better-sqlite3`'s binding; npm 11 and older run the scripts
    anyway, and the ones that do not know the flag say so and install all
    the same. A reader on an older npm should not be left expecting the
    warning, and one on npm 12 should know the approval is what they need.
    """
    import json
    from pathlib import Path

    catalogue = json.loads(
        (Path(__file__).resolve().parents[1] / "i18n" / "messages.json").read_text(encoding="utf-8")
    )["ui"]
    install = catalogue["gui.agent.minimax_cli_note"]
    assert "npm 12" in install["en"]
    assert "npm 11" in install["en"]
    assert install["zh"]


def test_every_shim_requirement_names_a_shim_launched_row() -> None:
    """The executable a fetched command needs is only a question for a fetched command.

    A local-executable row is probed by ``argv[0]`` and carries its install in
    ``ACP_REGISTRY_INSTALL_HINTS``; a key here for one would make the probe ask
    after a second executable that row never needed. The two tables split the
    acp presets by launch shape, and this holds the split.
    """
    from raven.agent.subagent.presets import SHIM_LAUNCHED_PRESETS, SHIM_REQUIRED_EXECUTABLES

    misplaced = set(SHIM_REQUIRED_EXECUTABLES) - SHIM_LAUNCHED_PRESETS
    assert not misplaced, f"a local-executable row cannot need a second executable: {sorted(misplaced)}"
    for key, (executable, install) in SHIM_REQUIRED_EXECUTABLES.items():
        assert executable and " " not in executable, key
        assert install.strip() == install and install, key


def test_a_shim_that_brings_its_own_agent_is_not_held_to_a_local_install() -> None:
    """``codex-acp`` ships the agent as its own binary, and ``claude-agent-acp``
    runs the CLI its SDK pin carries as a per-platform optional dependency, so
    a ``claude`` on PATH is neither needed nor the one that answers. A
    requirement for either would report a working adapter as missing on a
    machine that never installed the CLI globally."""
    from raven.agent.subagent.presets import SHIM_REQUIRED_EXECUTABLES

    assert {"claude_code", "codex"}.isdisjoint(SHIM_REQUIRED_EXECUTABLES)


def test_presets_declare_their_own_provenance() -> None:
    # The UI groups by provenance rather than by name, because a configured
    # preset's name is user-editable. A preset that shipped without this would
    # reappear as unconfigured the moment the user renamed it.
    #
    # Provenance is the table's own key, and deliberately not the display name:
    # the name carries the agent's official spelling ("GitHub Copilot"), which is
    # a label, while the key is what config, the already-claimed check and the
    # transport-upgrade hint all read.
    for key, preset in THIRD_PARTY_SUBAGENT_PRESETS.items():
        assert preset["preset"] == key, key
    assert {p["preset"] for p in third_party_subagent_presets()} == set(THIRD_PARTY_SUBAGENT_PRESETS) | set(
        mirasim_rows()
    )


def test_provenance_survives_a_rename() -> None:
    entry = dict(third_party_subagent_preset("claude_code"))
    entry["name"] = "frontend_reviewer"
    cfg = SubagentsConfig(agents=[entry]).agents[0]
    assert cfg.name == "frontend_reviewer"
    assert cfg.preset == "claude_code"
    # Round-trips under the wire alias, which is what the gateway persists.
    assert cfg.model_dump(by_alias=True)["preset"] == "claude_code"


def test_hand_written_entry_has_no_provenance() -> None:
    cfg = SubagentsConfig(agents=[{"name": "mine", "kind": "cli", "command": "echo hi"}])
    assert cfg.agents[0].preset is None


def test_provenance_backfilled_when_name_matches_a_preset_cli() -> None:
    # A preset entry written by an earlier build has no `preset` field yet, so
    # backfilling by name is what lets it be edited and saved again.
    cfg = SubagentsConfig(agents=[{"name": "claude_code", "kind": "cli", "command": "claude -p {prompt}"}]).agents[0]
    assert cfg.preset == "claude_code"


def test_provenance_backfilled_when_name_matches_a_preset_openai() -> None:
    cfg = SubagentsConfig(
        agents=[
            {
                "name": "mirothinker",
                "kind": "openai",
                "baseUrl": "https://api.miromind.ai/v1",
                "model": "mirothinker-1-7-deepresearch",
            }
        ]
    ).agents[0]
    assert cfg.preset == "mirothinker"


def test_a_shipped_name_on_a_hand_written_row_infers_no_provenance() -> None:
    """A row is not a preset for wearing its name.

    Rows carry their agents' official names, so a hand-written one may be called
    ``OpenCode`` while launching something else entirely. `preset` is read at
    runtime -- :func:`session_mcp_for` resolves an undeclared ``sessionMcp`` from
    it, and the opencode preset is the one measured to share MCP servers across a
    connection -- so inferring provenance from the name would hand that row
    opencode's measured policy and withhold the MCP servers a dispatch grants it.

    The name is also the field the overlay lets its owner edit, which is what
    makes it unfit to carry identity at all. The duplicate presentation this
    guards against is handled where it belongs, in
    :func:`raven.rpc.methods.subagents.subagents_list`.
    """
    from raven.agent.subagent.presets import session_mcp_for

    cfg = SubagentsConfig(agents=[{"name": "OpenCode", "kind": "acp", "command": "custom-agent --acp"}]).agents[0]
    assert cfg.preset is None
    # The consequence, not just the field: this is what a wrong provenance costs.
    assert session_mcp_for(cfg) is True


def test_provenance_not_guessed_for_a_renamed_hand_written_entry() -> None:
    # `Coder` is evidently a renamed preset on this machine, but its origin is
    # genuinely unknowable from `command` alone and must not be guessed.
    cfg = SubagentsConfig(agents=[{"name": "Coder", "kind": "cli", "command": "echo hi"}]).agents[0]
    assert cfg.preset is None


def test_explicit_provenance_is_left_untouched() -> None:
    entry = {
        "name": "frontend_reviewer",
        "kind": "cli",
        "command": "echo hi",
        "preset": "claude_code",
    }
    cfg = SubagentsConfig(agents=[entry]).agents[0]
    assert cfg.preset == "claude_code"


def test_unknown_preset_value_is_rejected() -> None:
    from pydantic import ValidationError

    entry = {"name": "mine", "kind": "cli", "command": "echo hi", "preset": "not-a-real-preset"}
    with pytest.raises(ValidationError, match="not-a-real-preset"):
        SubagentsConfig(agents=[entry])


# --- manager: instance registry + one-instance cancellation --------------


async def test_registry_upsert_spawn_preserves_a_committed_agent_id(tmp_path: Path) -> None:
    reg = instances_mod.InstanceRegistry(path=tmp_path / "inst.json")
    await reg.upsert_spawn("web:s1", "claude_code", "h", "running")
    await reg.commit("web:s1", "claude_code", "h", "sess-a")
    await reg.upsert_spawn("web:s1", "claude_code", "h", "completed")
    row = reg.list_instances("web:s1")[0]
    # Status and session id must coexist: the terminal status write must not
    # clobber the id the create committed.
    assert row["status"] == "completed"
    assert row["agentId"] == "sess-a"
    assert await reg.lookup("web:s1", "claude_code", "h") == "sess-a"


async def test_manager_records_and_cancels_one_instance(tmp_path: Path) -> None:
    started = asyncio.Event()

    class _Hang:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            started.set()
            await asyncio.sleep(3600)
            return "never"

    mgr = _mgr(tmp_path, [])
    _stub_agents(mgr, {"hang": _Hang()})
    mgr.set_submit(lambda req: None)
    await mgr.spawn("t", session_key="web:s1", agent="hang", instance="h1")
    await asyncio.wait_for(started.wait(), timeout=5)

    assert ("hang", "h1") in mgr.live_handles("web:s1")
    assert await mgr.cancel_by_instance("web:s1", "hang", "h1") is True
    # A second cancel finds nothing live.
    assert await mgr.cancel_by_instance("web:s1", "hang", "h1") is False
    assert mgr.live_handles("web:s1") == set()


async def test_manager_cancel_releases_the_concurrency_slot(tmp_path: Path) -> None:
    # The point of cancelling rather than marking: the `async with self._gate`
    # must unwind so the slot is reusable. Proven observably rather than by
    # reading the semaphore's private counter: fill every slot, cancel one,
    # and confirm a spawn that was blocked on the full gate then starts.
    # The cap is pinned here rather than taken from the default -- what is
    # under test is that a slot comes back, not how many there are.
    slots = 4
    hang_started = [asyncio.Event() for _ in range(slots)]
    canary_started = asyncio.Event()

    class _Hang:
        def __init__(self, ev: asyncio.Event) -> None:
            self._ev = ev

        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            self._ev.set()
            await asyncio.sleep(3600)
            return "never"

    class _Canary:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            canary_started.set()
            await asyncio.sleep(3600)
            return "never"

    mgr = _mgr(tmp_path, [], max_concurrent=slots)
    _stub_agents(mgr, {f"hang{i}": _Hang(ev) for i, ev in enumerate(hang_started)} | {"canary": _Canary()})
    mgr.set_submit(lambda req: None)

    for i in range(slots):
        await mgr.spawn("t", session_key="web:s1", agent=f"hang{i}", instance=f"h{i}")
    await asyncio.wait_for(asyncio.gather(*(ev.wait() for ev in hang_started)), timeout=5)

    # Every slot is held: the next spawn's coroutine blocks on the gate before
    # its backend ever runs.
    await mgr.spawn("t", session_key="web:s1", agent="canary", instance="c1")
    await asyncio.sleep(0.05)
    assert not canary_started.is_set(), "the canary should still be blocked on a full gate"

    assert await mgr.cancel_by_instance("web:s1", "hang0", "h0") is True
    await asyncio.wait_for(canary_started.wait(), timeout=5)


async def test_manager_two_spawns_on_one_handle_both_cancelled_and_gate_freed(tmp_path: Path) -> None:
    """Two spawns can race onto the same (agent, instance) key before the first
    completes; `_instance_tasks` must hold both task ids rather than letting the
    second overwrite the first, and cancel_by_instance must reach both -- proven
    observably by filling the gate with the pair and confirming a third,
    gate-blocked spawn then starts once the instance is cancelled.

    The second one *queues* rather than running alongside the first: they address
    one handle, and one handle is one conversation. It still holds a gate slot
    while it waits, which is why the canary below stays blocked."""
    hang_started = [asyncio.Event(), asyncio.Event()]
    canary_started = asyncio.Event()

    class _Hang:
        def __init__(self) -> None:
            self._n = 0

        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            hang_started[self._n].set()
            self._n += 1
            await asyncio.sleep(3600)
            return "never"

    class _Canary:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            canary_started.set()
            await asyncio.sleep(3600)
            return "never"

    mgr = SubagentManager(provider=_FakeProvider(), workspace=tmp_path, model="fake-model", max_concurrent=2)
    _stub_agents(mgr, {"hang": _Hang(), "canary": _Canary()})
    mgr.set_submit(lambda req: None)

    await mgr.spawn("t1", session_key="web:s1", agent="hang", instance="reviewer")
    await mgr.spawn("t2", session_key="web:s1", agent="hang", instance="reviewer")
    await asyncio.wait_for(hang_started[0].wait(), timeout=5)
    await asyncio.sleep(0.05)
    assert not hang_started[1].is_set(), "the second spawn on one handle must queue, not interleave"

    assert len(mgr._instance_tasks[("web:s1", "hang", "reviewer")]) == 2
    tasks = list(mgr._running_tasks.values())
    assert len(tasks) == 2

    # Both slots of a gate of 2 are held: a third spawn blocks before its
    # backend ever runs.
    await mgr.spawn("t3", session_key="web:s1", agent="canary", instance="c1")
    await asyncio.sleep(0.05)
    assert not canary_started.is_set(), "the canary should still be blocked on a full gate"

    assert await mgr.cancel_by_instance("web:s1", "hang", "reviewer") is True
    assert all(t.cancelled() for t in tasks)
    assert ("hang", "reviewer") not in mgr.live_handles("web:s1")

    # Both slots are now free: the canary, previously blocked, starts.
    await asyncio.wait_for(canary_started.wait(), timeout=5)


async def test_manager_spawn_writes_pending_row_before_the_gate(tmp_path: Path) -> None:
    """A spawn queued behind a full gate must have a registry row -- and be
    cancellable -- from the moment it's requested, not only once it starts
    running. Also proves cancelling a queued (not yet gate-acquired) spawn
    leaves the gate itself consistent: freeing the real occupant afterwards
    still lets a further spawn through."""
    hang_started = asyncio.Event()
    canary_started = asyncio.Event()

    class _Hang:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            hang_started.set()
            await asyncio.sleep(3600)
            return "never"

    class _Queued:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            raise AssertionError("must never run: cancelled while still queued on the gate")

    class _Canary:
        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            canary_started.set()
            await asyncio.sleep(3600)
            return "never"

    mgr = SubagentManager(provider=_FakeProvider(), workspace=tmp_path, model="fake-model", max_concurrent=1)
    _stub_agents(mgr, {"hang": _Hang(), "queued": _Queued(), "canary": _Canary()})
    mgr.set_submit(lambda req: None)

    await mgr.spawn("t1", session_key="web:s1", agent="hang", instance="h1")
    await asyncio.wait_for(hang_started.wait(), timeout=5)

    # The gate's one slot is held: this spawn's coroutine blocks on
    # `async with self._gate` before its backend ever runs, yet it must
    # already have a row.
    await mgr.spawn("t2", session_key="web:s1", agent="queued", instance="q1")
    await asyncio.sleep(0.05)

    rows = {r["handle"]: r["status"] for r in instances_mod.get_registry().list_instances("web:s1")}
    assert rows["h1"] == "running"
    assert rows["q1"] == "pending"

    assert await mgr.cancel_by_instance("web:s1", "queued", "q1") is True

    # Cancelling the queued spawn must not corrupt the gate: the still-hung
    # occupant, once itself cancelled, must free its slot cleanly for a
    # further spawn to acquire.
    assert await mgr.cancel_by_instance("web:s1", "hang", "h1") is True
    await mgr.spawn("t3", session_key="web:s1", agent="canary", instance="c1")
    await asyncio.wait_for(canary_started.wait(), timeout=5)


async def test_manager_cancel_all_cancels_every_running_spawn(tmp_path: Path) -> None:
    """The helper the gateway's shutdown `finally` calls before `agent.stop()`:
    without it, a CLI child survives the gateway's own exit, since
    `start_new_session=True` (cli_agent.py) detaches it from the gateway's own
    process group."""
    started = [asyncio.Event(), asyncio.Event()]

    class _Hang:
        def __init__(self) -> None:
            self._n = 0

        async def run(self, task, *, task_id, workspace, executor, session_key=None, instance=None, **_):
            started[self._n].set()
            self._n += 1
            await asyncio.sleep(3600)
            return "never"

    mgr = _mgr(tmp_path, [])
    _stub_agents(mgr, {"hang": _Hang()})
    mgr.set_submit(lambda req: None)

    await mgr.spawn("t1", session_key="web:s1", agent="hang", instance="a")
    await mgr.spawn("t2", session_key="web:s1", agent="hang", instance="b")
    await asyncio.wait_for(asyncio.gather(*(e.wait() for e in started)), timeout=5)

    cancelled = await mgr.cancel_all()
    assert cancelled == 2
    assert mgr.get_running_count() == 0
    assert mgr.live_handles("web:s1") == set()

    # A second call is a no-op, not an error, on an already-idle manager.
    assert await mgr.cancel_all() == 0


# --- automatic timeout removal (Task 6) -----------------------------------


async def test_cli_backend_without_timeout_waits(tmp_path: Path) -> None:
    # No timeout configured: a slow child runs to completion instead of being killed.
    be = CliAgentBackend(name="slow", command="sh -c 'sleep 0.3; printf done'", timeout=None)
    assert await be.run("x", task_id="t1", workspace=tmp_path, executor=None) == "done"


async def test_cli_backend_with_timeout_still_kills(tmp_path: Path) -> None:
    # An explicit timeout remains an opt-in backstop.
    be = CliAgentBackend(name="slow", command="sleep 5", timeout=0.2)
    with pytest.raises(RuntimeError, match="timed out"):
        await be.run("x", task_id="t1", workspace=tmp_path, executor=None)


def test_presets_have_no_timeout() -> None:
    for preset in third_party_subagent_presets():
        assert preset.get("timeout") is None, preset["name"]


def test_dag_tool_is_not_timer_killed() -> None:
    from raven.agent.subagent.dag_tool import SubAgentDagTool

    # The registry skips asyncio.wait_for for blocking_interaction tools, which is
    # what lets a long DAG run to completion under manual stop control.
    assert SubAgentDagTool.blocking_interaction is True


async def test_cli_backend_resume_timeout_leaves_registry_record_intact(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("s", "flaky", "h", "existing-id")
    be = CliAgentBackend(
        name="flaky",
        command="printf %s {agent_id}",
        resume_command="sleep 5",
        timeout=0.2,
        registry=reg,
    )
    with pytest.raises(RuntimeError, match="timed out"):
        await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # A timeout is not evidence of a pruned session; forgetting here would
    # discard a perfectly valid handle-to-session binding.
    assert await reg.lookup("s", "flaky", "h") == "existing-id"


async def test_cli_backend_resume_is_error_leaves_registry_record_intact(tmp_path: Path) -> None:
    reg = InstanceRegistry(path=tmp_path / "inst.json")
    await reg.commit("s", "flaky", "h", "existing-id")
    cmd = _fixture_cmd(
        tmp_path, "resume-err.jsonl", ['{"type":"result","is_error":true,"result":"boom","session_id":"s1"}']
    )
    be = CliAgentBackend(
        name="flaky",
        command="printf %s {agent_id}",
        resume_command=cmd,
        transcript_format="claude_stream_json",
        registry=reg,
    )
    with pytest.raises(RuntimeError, match="boom"):
        await be.run("t", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h")
    # Same reasoning as the timeout case: the transcript's own error signal is
    # not proof the CLI's session store pruned the handle.
    assert await reg.lookup("s", "flaky", "h") == "existing-id"


async def test_cli_backend_cancel_kills_the_whole_process_group(tmp_path: Path) -> None:
    # A codex-style child reparents its real worker to a grandchild process, so
    # killing only the launcher would leave the actual work running. Prove the
    # process *group* dies by spawning a shell that forks a detached grandchild
    # and checking that it, not just the launcher, is gone after cancel.
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "spawn.sh"
    script.write_text(f"#!/bin/sh\nsleep 100 &\necho $! > {pid_file}\nwait\n", encoding="utf-8")
    script.chmod(0o755)

    be = CliAgentBackend(name="nested", command=f"sh {script}")
    task = asyncio.create_task(be.run("x", task_id="t1", workspace=tmp_path, executor=None))

    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("grandchild never started")
    grandchild_pid = int(pid_file.read_text().strip())
    os.kill(grandchild_pid, 0)  # still alive before cancel

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    for _ in range(40):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("grandchild survived the process-group kill")


async def test_cli_backend_timeout_kills_reparented_child_after_launcher_already_exited(
    tmp_path: Path,
) -> None:
    """The shape `_kill_process_group` exists for, and the one the previous
    (reverted) `if proc.returncode is not None: return` guard silently
    no-opped on: a codex-style launcher backgrounds its real worker and exits
    immediately, so `proc.returncode` is already set by the time the timeout
    fires -- while the worker, still in the same process group and still
    holding the pipes open (inherited, not closed), is why `communicate()`
    never returned in the first place. `killpg` must fire unconditionally,
    keyed off the pgid captured at spawn, not gated on the launcher's own
    exit status."""
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "reparent.sh"
    script.write_text(f"#!/bin/sh\nsleep 300 &\necho $! > {pid_file}\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)

    be = CliAgentBackend(name="reparented", command=f"sh {script}", timeout=0.2)
    with pytest.raises(RuntimeError, match="timed out"):
        await be.run("x", task_id="t1", workspace=tmp_path, executor=None)

    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("grandchild never started")
    grandchild_pid = int(pid_file.read_text().strip())

    for _ in range(40):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(
            "grandchild survived: the launcher had already exited, so a "
            "returncode-gated killpg would silently no-op here"
        )


#: A launcher that starts one worker, both Python, and notes both pids.
#: The worker inherits the launcher's output pipes, the way a CLI's real worker
#: does. Given ``wait`` the launcher stays; given ``leave`` it exits once noted.
_LAUNCHER = """\
import os, subprocess, sys, time
worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=sys.stdout, stderr=sys.stderr)
with open(sys.argv[1] + ".tmp", "w") as noted:
    noted.write(f"{os.getpid()} {worker.pid}")
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
if sys.argv[2] == "wait":
    time.sleep(30)
"""

_SLEEP = "import time; time.sleep(30)"


def _python_command(*argv: str) -> str:
    """A command line that runs ``PYTHON`` on ``argv``, quoted for this host's parser."""
    return " ".join(command_quote(token) for token in (PYTHON, *argv))


def _launcher(tmp_path: Path, then: str) -> tuple[str, Path]:
    script = tmp_path / "launcher.py"
    script.write_text(_LAUNCHER, encoding="utf-8")
    pids = tmp_path / "pids"
    return _python_command(str(script), str(pids), then), pids


async def _noted(pids: Path) -> tuple[int, int]:
    for _ in range(200):
        if pids.exists():
            launcher, worker = (int(pid) for pid in pids.read_text().split())
            return launcher, worker
        await asyncio.sleep(0.05)
    raise AssertionError("the launcher never noted its pids")


async def _gone(*pids: int) -> None:
    for _ in range(100):
        if not any(pid_alive(pid) for pid in pids):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"still running: {[pid for pid in pids if pid_alive(pid)]}")


def _end(*pids: int) -> None:
    for pid in pids:
        with suppress(OSError):
            os.kill(pid, signal.SIGTERM)


async def test_cli_backend_cancel_without_killpg_ends_the_tree_through_taskkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows has no ``os.killpg``: calling it raised ``AttributeError`` in place of
    the cancel, and the CLI and its worker kept running."""
    calls = windows_kill_path(monkeypatch)
    command, pids = _launcher(tmp_path, "wait")
    be = CliAgentBackend(name="windows", command=command)
    task = asyncio.create_task(be.run("x", task_id="t1", workspace=tmp_path, executor=None))
    launcher, worker = await _noted(pids)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)

        assert calls == [["/T", "/F", "/PID", str(launcher)]]
        await _gone(launcher, worker)
    except BaseException:
        _end(launcher, worker)
        raise


async def test_cli_backend_timeout_without_killpg_still_reports_the_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = windows_kill_path(monkeypatch)
    be = CliAgentBackend(name="windows", command=_python_command("-c", _SLEEP), timeout=0.5)

    with pytest.raises(RuntimeError, match="timed out"):
        await asyncio.wait_for(be.run("x", task_id="t1", workspace=tmp_path, executor=None), 10)

    assert [call[:3] for call in calls] == [["/T", "/F", "/PID"]]
    await _gone(int(calls[0][3]))


async def test_cli_backend_timeout_without_killpg_ends_the_launcher_when_taskkill_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``taskkill`` that hangs past its timeout neither replaces the timeout nor leaves the launcher running."""
    calls = windows_kill_path(monkeypatch, fails=subprocess.TimeoutExpired("taskkill", 5))
    be = CliAgentBackend(name="windows", command=_python_command("-c", _SLEEP), timeout=0.5)

    with pytest.raises(RuntimeError, match="timed out"):
        await asyncio.wait_for(be.run("x", task_id="t1", workspace=tmp_path, executor=None), 10)

    assert [call[:3] for call in calls] == [["/T", "/F", "/PID"]]
    await _gone(int(calls[0][3]))


async def test_cli_backend_without_killpg_kills_nothing_by_the_pid_of_an_exited_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the launcher has exited, its pid may already name another process.

    POSIX still reaches the worker it left holding the pipes, through the group;
    Windows has no group to address, so that worker outlives the timeout there.
    """
    calls = windows_kill_path(monkeypatch)
    command, pids = _launcher(tmp_path, "leave")
    be = CliAgentBackend(name="reparented", command=command, timeout=1.0)
    try:
        with pytest.raises(RuntimeError, match="timed out"):
            await be.run("x", task_id="t1", workspace=tmp_path, executor=None)
        assert calls == []
    finally:
        if pids.exists():
            _end(int(pids.read_text().split()[1]))


# --- kind-aware stateful ---------------------------------------------------


def test_openai_kind_is_stateful_when_declared():
    """A custom endpoint's operator is the only one who knows replay works there."""
    from raven.agent.subagent.backends import third_party_agent_meta
    from raven.config.schema import SubagentsConfig

    cfg = SubagentsConfig(
        agents=[
            {
                "kind": "openai",
                "name": "custom-http",
                "baseUrl": "http://localhost:8000/v1",
                "model": "m",
                "stateful": True,
            }
        ]
    ).agents[0]

    assert third_party_agent_meta(cfg).stateful is True


def test_openai_kind_is_stateful_by_default():
    """No UI surface writes this field, so the default is what a custom entry gets.

    It defaults on because raven's replay is what delivers the capability and it
    works at any endpoint; a false is the endpoint-specific exception below.
    """
    from raven.agent.subagent.backends import third_party_agent_meta
    from raven.config.schema import SubagentsConfig

    cfg = SubagentsConfig(
        agents=[
            {
                "kind": "openai",
                "name": "custom-http",
                "baseUrl": "http://localhost:8000/v1",
                "model": "m",
            }
        ]
    ).agents[0]

    assert third_party_agent_meta(cfg).stateful is True


def test_openai_kind_honours_a_declared_false():
    """The exception has to survive the load path, or the default swallows it."""
    from raven.agent.subagent.backends import third_party_agent_meta
    from raven.config.schema import SubagentsConfig

    cfg = SubagentsConfig(
        agents=[
            {
                "kind": "openai",
                "name": "custom-http",
                "baseUrl": "http://localhost:8000/v1",
                "model": "m",
                "stateful": False,
            }
        ]
    ).agents[0]

    assert cfg.stateful is False
    assert third_party_agent_meta(cfg).stateful is False


def test_a_stored_null_stateful_still_loads():
    """The field was optional until its default became true, so entries written
    then carry an explicit null. Rejecting one fails validation of the whole
    top-level Config -- raven stops starting, and the config that could be fixed
    sits behind the loader that no longer reads it.
    """
    from raven.agent.subagent.backends import third_party_agent_meta
    from raven.config.schema import SubagentsConfig

    cfg = SubagentsConfig(
        agents=[
            {
                "kind": "openai",
                "name": "written-by-the-old-form",
                "baseUrl": "http://localhost:8000/v1",
                "model": "m",
                "stateful": None,
            }
        ]
    ).agents[0]

    assert cfg.stateful is True
    assert third_party_agent_meta(cfg).stateful is True


def test_the_mirothinker_preset_is_pinned_stateless():
    """A preset states replay-suitability for the endpoint it names.

    The default is stateful, so this pin is what makes the roster the model
    reads say otherwise for this one endpoint.
    """
    from raven.agent.subagent.backends import format_agent_listing, third_party_agent_meta
    from raven.agent.subagent.presets import third_party_subagent_presets
    from raven.config.schema import SubagentsConfig

    entry = next(e for e in third_party_subagent_presets() if e.get("preset") == "mirothinker")
    assert entry["stateful"] is False

    cfg = SubagentsConfig(agents=[entry]).agents[0]
    meta = third_party_agent_meta(cfg)
    assert meta.stateful is False
    assert "stateless" in format_agent_listing([meta])


def test_cli_kind_still_derives_stateful_from_resume_command():
    from raven.agent.subagent.backends import third_party_agent_meta
    from raven.config.schema import SubagentsConfig

    entries = SubagentsConfig(
        agents=[
            {"kind": "cli", "name": "plain", "command": "true --prompt {prompt}"},
            {
                "kind": "cli",
                "name": "resumable",
                "command": "true --session {agent_id} --prompt {prompt}",
                "resumeCommand": "true --resume {agent_id} --prompt {prompt}",
                "idSource": "provisioned",
            },
        ]
    ).agents

    assert third_party_agent_meta(entries[0]).stateful is False
    assert third_party_agent_meta(entries[1]).stateful is True


async def test_openai_backend_streams_when_a_delta_hook_is_wired(tmp_path: Path) -> None:
    """The same reply, delivered in frames: the caller renders it as it forms and
    must not render the return value again."""
    seen_body: dict[str, Any] = {}

    async def handler(request: web.Request) -> web.StreamResponse:
        seen_body.update(await request.json())
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for piece in ("stub ", "answer"):
            frame = json.dumps({"choices": [{"delta": {"content": piece}}]})
            await resp.write(f"data: {frame}\n\n".encode())
        await resp.write(b"data: [DONE]\n\n")
        return resp

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{port}/v1", model="mirothinker-1")
        out = await be.run("solve it", task_id="t9", workspace=tmp_path, executor=None, on_delta=on_delta)
    finally:
        await runner.cleanup()

    assert seen == ["stub ", "answer"]
    assert out == "stub answer"
    assert seen_body["stream"] is True


async def test_openai_backend_streams_no_more_than_it_returns(tmp_path: Path) -> None:
    """An uncapped stream would render text the record never stores, and it
    would vanish on the next switch into the instance."""

    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for piece in ("abcd", "efgh"):
            frame = json.dumps({"choices": [{"delta": {"content": piece}}]})
            await resp.write(f"data: {frame}\n\n".encode())
        await resp.write(b"data: [DONE]\n\n")
        return resp

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    try:
        be = OpenAIApiBackend(
            name="mirothinker",
            base_url=f"http://127.0.0.1:{port}/v1",
            model="mirothinker-1",
            max_output_chars=6,
        )
        out = await be.run("solve it", task_id="t10", workspace=tmp_path, executor=None, on_delta=on_delta)
    finally:
        await runner.cleanup()

    assert "".join(seen) == out == "abcdef"


async def test_openai_backend_skips_frames_it_cannot_read(tmp_path: Path) -> None:
    """These endpoints are only nominally OpenAI-compatible; a keep-alive comment
    or an unrecognised frame must not fail a turn that is answering fine."""

    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(b": keep-alive\n\n")
        await resp.write(b"data: {not json}\n\n")
        await resp.write(b'data: {"choices":[{"delta":{}}]}\n\n')
        await resp.write(b'data: {"choices":["not-an-object"]}\n\n')
        await resp.write(b'data: {"choices":[{"delta":null}]}\n\n')
        await resp.write(b'data: {"choices":[{"delta":{"content":"fine"}}]}\n\n')
        await resp.write(b"data: [DONE]\n\n")
        return resp

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()

    async def on_delta(text: str) -> None:
        return None

    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{port}/v1", model="mirothinker-1")
        out = await be.run("solve it", task_id="t11", workspace=tmp_path, executor=None, on_delta=on_delta)
    finally:
        await runner.cleanup()

    assert out == "fine"


def test_streaming_capability_is_read_from_the_transport() -> None:
    """A cli agent cannot be made to stream by declaring that it does: its stdout
    is buffered whole and the reply parsed out of it after exit."""
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.agent.subagent.backends import RavenLoopBackend

    assert RavenLoopBackend.streams is True
    assert OpenAIApiBackend.streams is True
    assert AcpAgentBackend.streams is True
    assert CliAgentBackend.streams is False


def test_every_backend_accepts_the_managers_call_shape() -> None:
    """One keyword set reaches whichever backend the manager resolved, so a
    backend that declares fewer parameters fails the dispatch with a TypeError
    before its agent is ever contacted. Checked over all four rather than per
    backend: the drift is invisible in a test that calls one `run` directly with
    the arguments that backend happens to declare.
    """
    import inspect

    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.agent.subagent.backends import RavenLoopBackend

    passed = {"task_id", "workspace", "executor", "session_key", "instance", "provider", "model"}
    for cls in (RavenLoopBackend, CliAgentBackend, OpenAIApiBackend, AcpAgentBackend):
        params = set(inspect.signature(cls.run).parameters)
        assert passed <= params, f"{cls.__name__}.run cannot be called by the manager: missing {passed - params}"
        # The manager offers the delta hook to any backend that declares it can
        # stream, so every backend has to be able to receive it -- cli included,
        # where whether it *will* stream is decided per instance from the command.
        assert "on_delta" in params, cls.__name__


async def test_openai_backend_streaming_reports_an_upstream_refusal(tmp_path: Path) -> None:
    """A 401 answered as a stream must fail the turn with the endpoint's own
    words, exactly as the buffered path does -- not read as an empty reply."""

    async def handler(request: web.Request) -> web.Response:
        return web.Response(status=401, text="provider rejected the credential")

    port = _free_port()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()

    async def on_delta(text: str) -> None:
        return None

    try:
        be = OpenAIApiBackend(name="mirothinker", base_url=f"http://127.0.0.1:{port}/v1", model="mirothinker-1")
        with pytest.raises(RuntimeError, match="HTTP 401"):
            await be.run("solve it", task_id="t12", workspace=tmp_path, executor=None, on_delta=on_delta)
    finally:
        await runner.cleanup()


# --- cli streaming (claude_stream_json partial messages) ----------------------


def _claude_partial_transcript(pieces: tuple[str, ...], *, session: str = "sess-1") -> list[str]:
    """The frames a real ``claude -p ... --include-partial-messages`` run emits.

    Shapes taken from a live run, not invented: the answer arrives as
    ``stream_event`` / ``content_block_delta`` / ``text_delta`` frames and is
    then repeated whole on ``result``, which is what the buffered parse reads.
    """
    lines = [json.dumps({"type": "system", "subtype": "init", "session_id": session})]
    lines += [
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}},
                "session_id": session,
                "parent_tool_use_id": None,
            }
        )
        for piece in pieces
    ]
    lines.append(json.dumps({"type": "result", "session_id": session, "is_error": False, "result": "".join(pieces)}))
    return lines


def _transcript_command(tmp_path: Path, lines: list[str], *, name: str = "claude_stub") -> str:
    """A command that prints ``lines`` one at a time, as a real CLI would."""
    script = tmp_path / f"{name}.py"
    body = "\n".join(f"print({line!r}, flush=True)" for line in lines)
    script.write_text(body + "\n", encoding="utf-8")
    return f"{sys.executable} {script}"


def _streaming_cli(tmp_path: Path, command: str, **kwargs: Any) -> CliAgentBackend:
    return CliAgentBackend(
        name="Coder",
        command=f"{command} --include-partial-messages",
        transcript_format="claude_stream_json",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
        **kwargs,
    )


def test_cli_streaming_is_read_from_the_command_not_declared() -> None:
    """Only the flag makes claude emit deltas, so only the flag may claim it."""
    base = "claude -p {prompt} --output-format stream-json --verbose"

    assert CliAgentBackend(name="a", command=base, transcript_format="claude_stream_json").streams is False
    assert (
        CliAgentBackend(
            name="a", command=f"{base} --include-partial-messages", transcript_format="claude_stream_json"
        ).streams
        is True
    )
    # codex has no partial event to ask for: the flag would be a wish.
    assert (
        CliAgentBackend(
            name="a", command="codex exec --json --include-partial-messages", transcript_format="codex_jsonl"
        ).streams
        is False
    )


def test_cli_streaming_needs_the_flag_on_the_resume_template_too() -> None:
    """A direct chat is almost entirely resumes. Streaming the first turn and
    nothing afterwards is worse than not claiming the capability at all."""
    create = "claude -p {prompt} --output-format stream-json --verbose --include-partial-messages"

    assert (
        CliAgentBackend(
            name="a",
            command=create,
            resume_command="claude -p {prompt} --resume {agent_id} --output-format stream-json --verbose",
            transcript_format="claude_stream_json",
        ).streams
        is False
    )
    assert (
        CliAgentBackend(
            name="a",
            command=create,
            resume_command=f"{create} --resume {{agent_id}}",
            transcript_format="claude_stream_json",
        ).streams
        is True
    )


async def test_cli_backend_streams_text_deltas_as_the_transcript_arrives(tmp_path: Path) -> None:
    lines = _claude_partial_transcript(("he", "llo ", "there"))
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines))
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert seen == ["he", "llo ", "there"]
    # The reply still comes from the buffered parse of `result`, so the record
    # holds what it always held.
    assert reply == "hello there"


async def test_cli_backend_streams_nothing_without_a_hook(tmp_path: Path) -> None:
    """A spawn keeps the buffered path; the same transcript yields the same reply."""
    lines = _claude_partial_transcript(("he", "llo ", "there"))
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines))

    assert await be.run("hi", task_id="t1", workspace=tmp_path, executor=None) == "hello there"


async def test_cli_backend_streams_only_the_reply_text(tmp_path: Path) -> None:
    """Thinking, a tool call's arguments assembling, and a nested agent's output
    all ride the same delta channel and none of them is the reply."""
    session = "sess-2"
    lines = [
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}},
                "parent_tool_use_id": None,
            }
        ),
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"a'}},
                "parent_tool_use_id": None,
            }
        ),
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "nested"}},
                "parent_tool_use_id": "toolu_1",
            }
        ),
        # An allowed list, not a denied one: a delta type this reader has never
        # seen may still carry a `text` field, and it is not the reply either.
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "some_future_delta", "text": "not it"}},
                "parent_tool_use_id": None,
            }
        ),
        json.dumps(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "real"}},
                "parent_tool_use_id": None,
            }
        ),
        # The finished text repeats here and on `result`; reading either would
        # render the answer twice.
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "real"}]}}),
        json.dumps({"type": "result", "session_id": session, "is_error": False, "result": "real"}),
    ]
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines, name="filtered"))
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert seen == ["real"]
    assert reply == "real"


async def test_cli_backend_streams_past_a_line_longer_than_the_read_chunk(tmp_path: Path) -> None:
    """One transcript line carries a whole tool result. `StreamReader.readline`
    raises above 64 KiB, which the buffered path never had to care about."""
    filler = "x" * 200_000
    lines = [
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": filler}]}}),
        *_claude_partial_transcript(("after the big line",)),
    ]
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines, name="bigline"))
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert seen == ["after the big line"]
    assert reply == "after the big line"


async def test_cli_backend_streams_no_more_than_it_returns(tmp_path: Path) -> None:
    lines = _claude_partial_transcript(("abcd", "efgh"))
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines, name="capped"), max_output_chars=6)
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert "".join(seen) == reply == "abcdef"


async def test_a_streaming_cli_lane_shows_the_truncation_notice_on_screen(tmp_path: Path) -> None:
    """The notice rides the *unbounded* callback, or it reaches nobody.

    A streaming lane is never handed the return value a second time (see
    ``manager.chat``), so for that caller the reply on screen is the only reply
    there is. When the answer saturates the delta budget -- exactly when it is
    about to be cut -- a notice sent through the budgeted wrapper is dropped,
    and the reply simply stops mid-sentence. That is the defect this whole
    change is named after, surviving in the one lane it came from.
    """
    from raven.agent.subagent import activity

    pieces = tuple(f"paragraph-{n:03d} " for n in range(100))
    lines = _claude_partial_transcript(pieces)
    be = _streaming_cli(tmp_path, _transcript_command(tmp_path, lines, name="verbose"), max_output_chars=400)
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    with activity.collecting() as did:
        reply = await be.run("go", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    streamed = "".join(seen)
    assert "[raven] Output truncated" in streamed, "the notice has to survive a saturated delta budget"
    # The budget still bounds the answer's own text: only raven's line is exempt,
    # and it is exempt because it is the one line saying the rest is missing.
    assert len(streamed.replace(_notice_of(streamed), "")) <= 400
    assert "[raven] Output truncated" in reply
    assert did.truncation["output_truncated"] is True
    assert did.full_output == "".join(pieces).strip()


def _notice_of(streamed: str) -> str:
    """The raven line inside a streamed reply, so the answer's own text can be measured."""
    return streamed[streamed.index("\n\n[raven] Output truncated") :]


async def test_cli_backend_ignores_a_delta_hook_it_cannot_honour(tmp_path: Path) -> None:
    """A caller driving the backend directly never consulted `streams`."""
    lines = _claude_partial_transcript(("hi",))
    be = CliAgentBackend(
        name="Writer",
        command=_transcript_command(tmp_path, lines, name="nonstreaming"),
        transcript_format="claude_stream_json",
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    assert be.streams is False
    assert await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta) == "hi"
    assert seen == []


async def test_cli_backend_kills_the_child_when_the_delta_sink_raises(tmp_path: Path) -> None:
    """A sink whose client went away abandons the capture. Without the kill the
    reparented worker keeps running, and its two pump tasks keep reading it.
    """
    script = tmp_path / "slow_stream.py"
    script.write_text(
        "import json, sys, time\n"
        "frame = {'type': 'stream_event', 'parent_tool_use_id': None,\n"
        "         'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'x'}}}\n"
        "print(json.dumps(frame), flush=True)\n"
        "time.sleep(30)\n"
        "print('never', flush=True)\n",
        encoding="utf-8",
    )
    be = _streaming_cli(tmp_path, f"{sys.executable} {script}")

    async def on_delta(text: str) -> None:
        raise RuntimeError("client went away")

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="client went away"):
        await be.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    # Returned on the sink's failure rather than after the child's own sleep.
    assert time.monotonic() - started < 10
    assert not [t for t in asyncio.all_tasks() if "pump" in repr(t.get_coro())]


async def test_the_line_pump_leaves_no_task_behind_when_the_sink_raises(tmp_path: Path) -> None:
    """``asyncio.gather`` leaves its siblings running when one of them raises.

    Tested on the pump directly: through ``run`` the abandoned child is killed,
    which ends the other pumps at EOF anyway, so only this bounds the window
    without depending on that.
    """
    script = tmp_path / "pump_leak.py"
    script.write_text(
        "import json, time\n"
        "frame = {'type': 'stream_event', 'parent_tool_use_id': None,\n"
        "         'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'x'}}}\n"
        "print(json.dumps(frame), flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    be = _streaming_cli(tmp_path, "unused")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def boom(text: str) -> None:
        raise RuntimeError("client went away")

    before = asyncio.all_tasks()
    try:
        with pytest.raises(RuntimeError, match="client went away"):
            await be._communicate_streaming(proc, None, boom)
        assert asyncio.all_tasks() - before - {asyncio.current_task()} == set()
    finally:
        proc.kill()
        await proc.wait()


def test_mint_handle_slugifies_the_seed_and_appends_a_unique_suffix() -> None:
    handle = instances_mod.mint_handle("Refactor Auth!")
    assert handle.startswith("refactor-auth-")
    assert re.fullmatch(r"refactor-auth-[0-9a-f]{6}", handle)


def test_mint_handle_draws_its_suffix_afresh_on_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two mints of one seed differ, because the suffix is drawn and not derived.

    This replaced an assertion that 200 mints are 200 distinct handles. The code
    does not promise that and cannot: the suffix is six hex characters, so 200
    draws collide with probability about ``200**2 / (2 * 16**6)`` -- roughly one
    run in 840, which is a red pipeline every few hundred builds and blocks
    whoever is trying to merge that day. Widening the suffix would only move the
    number; six characters is a deliberate trade for a handle a person reads and
    types, and no caller needs more.

    What a caller does rely on is that a second spawn is not handed the first
    one's handle, and therefore its session. That is a statement about the draw
    rather than about luck, and it is checkable exactly.
    """
    drawn = itertools.count(1)
    monkeypatch.setattr(instances_mod.uuid, "uuid4", lambda: uuid.UUID(int=next(drawn) << 104))

    assert [instances_mod.mint_handle("research") for _ in range(3)] == [
        "research-000001",
        "research-000002",
        "research-000003",
    ]


def test_mint_handle_bounds_the_slug_and_trims_a_dangling_separator() -> None:
    handle = instances_mod.mint_handle("a" * 40)
    slug = handle.rsplit("-", 1)[0]
    assert slug == "a" * 32
    handle = instances_mod.mint_handle("x" * 32 + " tail")
    assert handle.rsplit("-", 1)[0] == "x" * 32


def test_mint_handle_falls_back_when_the_seed_carries_no_usable_characters() -> None:
    assert instances_mod.mint_handle("!!! ???").startswith("agent-")
    assert instances_mod.mint_handle("").startswith("agent-")


def test_mint_handle_falls_back_to_the_agent_name_for_a_non_ascii_seed() -> None:
    handle = instances_mod.mint_handle("рефакторинг", fallback="claude_code")
    assert re.fullmatch(r"claude-code-[0-9a-f]{6}", handle)


def test_mint_handle_falls_back_to_agent_when_the_fallback_is_also_non_ascii() -> None:
    handle = instances_mod.mint_handle("рефакторинг", fallback="рефакторинг")
    assert handle.startswith("agent-")


async def test_spawn_mints_an_instance_for_a_stateful_agent(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    mgr = _mgr(tmp_path, [cli])
    captured: dict[str, Any] = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    await SpawnTool(manager=mgr).execute(
        prompt_template="do it", task_summary="Refactor Auth", subagent="claude_code", node_id="k1"
    )
    assert re.fullmatch(r"refactor-auth-[0-9a-f]{6}", captured["instance"])


async def test_spawn_leaves_a_stateless_agent_without_an_instance(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(name="oneshot", command="cat")
    mgr = _mgr(tmp_path, [cli])
    captured: dict[str, Any] = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    await SpawnTool(manager=mgr).execute(
        prompt_template="do it", task_summary="do it", subagent="oneshot", node_id="k2"
    )
    assert captured["instance"] is None


async def test_spawn_never_overwrites_an_instance_the_model_chose(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    mgr = _mgr(tmp_path, [cli])
    captured: dict[str, Any] = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    await SpawnTool(manager=mgr).execute(
        node_id="m1", prompt_template="do it", task_summary="do it", subagent="claude_code", instance="author"
    )
    assert captured["instance"] == "author"


async def test_spawn_mints_for_the_built_in_sub_agent_too(tmp_path: Path) -> None:
    """`agent=None` is the in-process sub-agent, which resumes per handle.

    The roster is empty, which is the default install -- so this also pins the read
    back: the handle it mints is only worth minting if the same schema offers the
    parameter the announcement then tells the model to pass it back in.
    """
    mgr = _mgr(tmp_path, [])
    captured: dict[str, Any] = {}

    async def fake_spawn(**kwargs):
        captured.update(kwargs)
        return "started"

    mgr.spawn = fake_spawn  # type: ignore[method-assign]
    tool = SpawnTool(manager=mgr)
    await tool.execute(prompt_template="summarize the log", task_summary="summarize the log", node_id="s13")
    assert captured["instance"]
    assert captured["instance"].startswith("summarize-the-log-")
    assert "instance" in tool.parameters["properties"]


def test_spawn_instance_description_states_that_omission_assigns_one(tmp_path: Path) -> None:
    cli = ThirdPartyCliSubagentConfig(
        name="claude_code", command="cat {agent_id}", resume_command="cat --resume {agent_id}"
    )
    desc = SpawnTool(manager=_mgr(tmp_path, [cli])).parameters["properties"]["instance"]["description"]
    assert "assigned automatically" in desc
    assert "start a fresh one" not in desc


async def test_two_spawns_on_one_handle_do_not_lose_each_others_turns(tmp_path: Path) -> None:
    """The reason the second one queues: the instance state is a whole-file
    read-modify-write.

    Interleaved, the second dispatch reads the message list before the first
    appends to it and then writes its own version over the top -- the first
    agent's turn is gone, nothing raises, and the next resume reads a
    conversation that never happened. Reachable without any playbook: an openai
    agent declaring itself stateful is replayed the same way, and so is every
    built-in agent now that a graph can name one.
    """
    order: list[str] = []

    class _Appends:
        async def run(self, task, *, task_id, history=None, on_messages=None, **_):
            order.append(f"start:{task}")
            messages = list(history or [])
            await asyncio.sleep(0.05)  # the window an interleave would land in
            messages.append({"role": "assistant", "content": task})
            if on_messages is not None:
                on_messages(messages)
            order.append(f"end:{task}")
            return task

    from raven.config.schema import ThirdPartyOpenAISubagentConfig

    mgr = SubagentManager(
        provider=_FakeProvider(),
        workspace=tmp_path,
        model="fake-model",
        session_dir=lambda _k: tmp_path,
    )
    mgr.apply_agents([ThirdPartyOpenAISubagentConfig(name="replayed", base_url="http://x", model="m", stateful=True)])
    mgr.registry._backends["replayed"] = _Appends()
    mgr.set_submit(lambda req: None)

    await mgr.spawn("first", session_key="web:s1", agent="replayed", instance="h")
    await mgr.spawn("second", session_key="web:s1", agent="replayed", instance="h")
    await asyncio.gather(*list(mgr._running_tasks.values()), return_exceptions=True)

    # Serialized end to end, not overlapped.
    assert order == ["start:first", "end:first", "start:second", "end:second"]
    state = mgr.instance_state("web:s1", "replayed", "h")
    assert state is not None
    assert [m["content"] for m in state.load()] == ["first", "second"]


def test_the_registered_dag_tool_can_reach_a_human_for_the_confirm_gate(agent_loop_factory) -> None:
    """The gate is only a gate if the tool the *model* calls has an asker.

    It did not: the asker was built as a closure inside the playbook wiring, which
    only runs when `playbooks.enabled`, and only the executor's private tool
    instance got it. So a model-composed graph with `confirm: true` -- the schema
    invites it for "publishing, sending, spending" -- dispatched every node and
    reported that a human had approved something no human saw.
    """
    loop = agent_loop_factory([])
    tool = loop.tools.get("run_subagent_dag")

    assert tool is not None
    assert tool._ask is not None, "the model-facing DAG tool has no route to a human"
    # The same asker the playbook path uses, so one answer means one thing.
    assert tool._ask == loop._confirm_graph


async def test_the_old_agent_keyword_still_names_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pre-rename spelling must not resolve to a different agent in silence.

    ``execute`` takes ``**kwargs``, so ``agent=`` from a stale caller lands there
    and leaves ``subagent`` unset -- which the manager reads as "no name given"
    and answers with the generic built-in row. The task then runs, reports
    success, and was carried out by an agent nobody asked for. Two of this file's
    own call sites did exactly that and stayed green, which is why the case is
    worth a test rather than a comment.
    """
    captured: dict[str, Any] = {}

    class _Mgr:
        # Both read while the prompt is rendered, which every spawn now passes
        # through -- a bare double stops at the first reference root it needs.
        # A real directory, not a sentinel: the tool claims its node id under
        # the session history root, so a shared unwritable path would leak one
        # test's claims into the next and, as root, create the sentinel itself.
        workspace = Path(tempfile.mkdtemp(prefix="raven-spawn-double-"))

        def list_agents(self):
            return [third_party_agent_meta(ThirdPartyCliSubagentConfig(name="claude_code", command="cat"))]

        def session_dir_for(self, session_key: str) -> Path:
            return self.workspace / "sessions" / session_key

        async def spawn(self, **kw):
            captured.update(kw)
            return "started"

    tool = SpawnTool(manager=_Mgr())
    # `task=` kept too, deliberately: both pre-rename spellings land here at once.
    assert await tool.execute(task="do it", task_summary="do it", agent="claude_code", node_id="s14") == "started"
    assert captured["agent"] == "claude_code"


def test_cli_agent_accepts_a_declared_memory_block() -> None:
    cfg = ThirdPartyCliSubagentConfig(
        name="Raven-Code",
        command="run.py --session {agent_id}",
        resume_command="run.py --session {agent_id}",
        memory={"userId": "raven-code", "agentId": "raven-code"},
    )
    assert cfg.memory is not None
    assert cfg.memory.session_prefix == "cli:"
    # The owner ids are the backend's vocabulary and travel to it untouched.
    assert cfg.memory.model_dump(exclude_none=True)["userId"] == "raven-code"


def test_the_old_everos_spelling_still_loads() -> None:
    """Configs written before the block was named for what it addresses."""
    cfg = ThirdPartyCliSubagentConfig(
        name="Raven-Code",
        command="run.py",
        everos={"userId": "raven-code", "agentId": "raven-code"},
    )
    assert cfg.memory is not None
    assert cfg.memory.model_dump(exclude_none=True)["agentId"] == "raven-code"


def test_cli_agent_without_a_memory_block_declares_none() -> None:
    cfg = ThirdPartyCliSubagentConfig(name="Coder", command="claude-acp")
    assert cfg.memory is None


class TestSubagentMemorySource:
    """``memory.source`` says whether the agent writes its own memories."""

    def test_source_defaults_to_agent(self) -> None:
        cfg = SubagentMemoryConfig.model_validate({"agentId": "raven-code"})
        assert cfg.source == "agent"

    def test_trace_source_is_accepted(self) -> None:
        cfg = SubagentMemoryConfig.model_validate({"userId": "liv", "agentId": "coder", "source": "trace"})
        assert cfg.source == "trace"

    def test_unknown_source_rejected(self) -> None:
        """One of the two keys the host reads, so it is still typed here."""
        with pytest.raises(ValidationError):
            SubagentMemoryConfig.model_validate({"agentId": "coder", "source": "guess"})

    def test_owner_keys_pass_through_unvalidated(self) -> None:
        """Which keys identify a memory is the backend's vocabulary, so the
        host stopped judging them. A trace still needs both owners -- extraction
        writes a `user` row and `assistant`/`tool` rows, landing on two
        different owners -- and that is enforced where the write happens; see
        tests/test_subagent_memory.py::TestPrimeFromTurn.
        """
        cfg = SubagentMemoryConfig.model_validate({"source": "trace", "mem0Space": "shared"})

        assert cfg.model_dump(exclude_none=True)["mem0Space"] == "shared"


class TestAcpMemoryBlock:
    """An acp entry may declare an everos identity."""

    def test_acp_accepts_a_memory_block(self) -> None:
        cfg = ThirdPartyAcpSubagentConfig(
            name="Coder",
            command="hermes acp",
            memory={"userId": "liv", "agentId": "coder", "source": "trace"},
        )
        assert cfg.memory is not None
        assert cfg.memory.source == "trace"
        assert cfg.memory.model_dump(exclude_none=True)["agentId"] == "coder"

    def test_acp_memory_defaults_to_none(self) -> None:
        cfg = ThirdPartyAcpSubagentConfig(name="Coder", command="hermes acp")
        assert cfg.memory is None

    def test_everos_is_not_an_unsupported_acp_field(self) -> None:
        # The seven in ACP_UNSUPPORTED_FIELDS are declarations the `initialize`
        # handshake makes instead. An everos identity is host-side addressing,
        # which no handshake reports.
        assert "everos" not in ACP_UNSUPPORTED_FIELDS

    def test_openai_accepts_a_memory_block(self) -> None:
        # The openai backend calls turn_rows.rows on both its streaming and
        # buffered paths, the same builder acp uses, so its turn is as
        # extractable as an acp one.
        cfg = ThirdPartyOpenAISubagentConfig(
            name="Researcher",
            base_url="http://127.0.0.1:8000/v1",
            model="mirothinker",
            memory={"userId": "liv", "agentId": "researcher", "source": "trace"},
        )
        assert cfg.memory is not None
        assert cfg.memory.source == "trace"

    def test_openai_memory_defaults_to_none(self) -> None:
        cfg = ThirdPartyOpenAISubagentConfig(
            name="Researcher", base_url="http://127.0.0.1:8000/v1", model="mirothinker"
        )
        assert cfg.memory is None

    def test_acp_everos_does_not_warn(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level("WARNING"):
            ThirdPartyAcpSubagentConfig(
                name="Coder",
                command="hermes acp",
                everos={"userId": "liv", "agentId": "coder"},
            )
        assert "everos" not in caplog.text


def test_the_spawning_ravens_home_reaches_its_cli_subagent(monkeypatch: pytest.MonkeyPatch) -> None:
    """``RAVEN_HOME`` overrides the login-shell capture, and is absent without one.

    The capture answers "what can this child find" -- nvm, conda, a homebrew
    PATH. It cannot answer "which raven spawned it", because ``RAVEN_HOME`` is
    normally given on the command line rather than exported from a profile, so a
    child that resolves it from the shell resolves the *default* home instead.

    Measured 2026-08-26: a host started as ``RAVEN_HOME=~/.raven-main`` polls
    that home's cron store, while a sub-agent handing a wake back to "the host's
    store" wrote into ``~/.raven``. Both homes exist, so nothing errored -- the
    hand-off simply landed in a file nobody reads and the wake never arrived.
    """
    from raven.agent.subagent.backends.env import host_identity_env

    monkeypatch.delenv("RAVEN_HOME", raising=False)
    assert host_identity_env() == {}, "a raven on the default home must not pin one on its children"

    monkeypatch.setenv("RAVEN_HOME", "/tmp/raven-main")
    assert host_identity_env() == {"RAVEN_HOME": "/tmp/raven-main"}

    # Whitespace-only is how an unset variable often reaches a process through a
    # shell wrapper, and it must read as unset rather than as an empty home.
    monkeypatch.setenv("RAVEN_HOME", "   ")
    assert host_identity_env() == {}


# --- spawn tool: session modes ------------------------------------------


def _acp_with_modes(tmp_path: Path, monkeypatch, modes) -> SpawnTool:
    """A roster carrying one acp agent whose probe measured ``modes``."""
    from raven.acp_client.capabilities import CapabilitySnapshot
    from raven.agent.subagent import backends as backends_mod
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    snapshot = CapabilitySnapshot(
        agent="Researcher",
        fingerprint="f",
        status="ready",
        detail="",
        measured_at_ms=1,
        can_resume=True,
        available_modes=tuple(modes),
    )
    monkeypatch.setattr(backends_mod, "acp_snapshot_for", lambda cfg: snapshot)
    acp = ThirdPartyAcpSubagentConfig(name="Researcher", command="/bin/true", description="researches")
    return SpawnTool(manager=_mgr(tmp_path, [acp]))


def _moded_manager(tmp_path: Path, monkeypatch) -> SubagentManager:
    from raven.acp_client.capabilities import AcpMode, CapabilitySnapshot
    from raven.agent.subagent import backends as backends_mod
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    snapshot = CapabilitySnapshot(
        agent="Researcher",
        fingerprint="f",
        status="ready",
        detail="",
        measured_at_ms=1,
        can_resume=True,
        available_modes=(AcpMode("fast", "Fast", "converges early"), AcpMode("deep", "Deep", "searches longer")),
    )
    monkeypatch.setattr(backends_mod, "acp_snapshot_for", lambda cfg: snapshot)
    acp = ThirdPartyAcpSubagentConfig(name="Researcher", command="/bin/true", description="researches")
    cli = ThirdPartyCliSubagentConfig(name="claude_code", command="claude -p {prompt}")
    return _mgr(tmp_path, [acp, cli])


def test_an_instance_starts_on_the_agents_own_default(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)
    assert mgr.instance_mode("s", "Researcher", "h") is None


def test_a_mode_is_remembered_per_instance(tmp_path: Path, monkeypatch) -> None:
    """Per instance, not per agent: two direct chats with the same agent are two
    conversations, and one being exhaustive says nothing about the other."""
    mgr = _moded_manager(tmp_path, monkeypatch)

    assert mgr.set_instance_mode("s", "Researcher", "h1", "deep") == "deep"

    assert mgr.instance_mode("s", "Researcher", "h1") == "deep"
    assert mgr.instance_mode("s", "Researcher", "h2") is None
    assert mgr.instance_mode("other", "Researcher", "h1") is None


def test_clearing_a_mode_returns_the_instance_to_the_default(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)
    mgr.set_instance_mode("s", "Researcher", "h1", "deep")

    assert mgr.set_instance_mode("s", "Researcher", "h1", None) is None
    assert mgr.instance_mode("s", "Researcher", "h1") is None


def test_a_mode_the_agent_does_not_offer_is_refused_naming_what_it_does(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="fast, deep"):
        mgr.set_instance_mode("s", "Researcher", "h1", "turbo")

    assert mgr.instance_mode("s", "Researcher", "h1") is None


def test_an_agent_with_no_modes_says_so_rather_than_accepting_one(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="offers none"):
        mgr.set_instance_mode("s", "claude_code", "h1", "deep")


def test_a_dispatch_that_names_no_mode_inherits_the_instances(tmp_path: Path, monkeypatch) -> None:
    """What a spawn onto an instance a user has already set gets. Resolving this
    per lane is what made it wrong: a direct chat consulted the override and a
    spawn did not, so the setting was dropped the moment the main agent spawned
    onto that same handle."""
    mgr = _moded_manager(tmp_path, monkeypatch)
    mgr.set_instance_mode("s", "Researcher", "h1", "deep")

    assert mgr.resolve_mode("s", "Researcher", "h1") == "deep"
    assert mgr.resolve_mode("s", "Researcher", "h2") is None


def test_a_dispatch_that_names_no_instance_never_inherits(tmp_path: Path, monkeypatch) -> None:
    """A spawn or node that names no instance falls back to a fresh task or node
    id for its handle. Looking an override up against that asks about a
    conversation nobody named, and the id space is not proof that it misses."""
    mgr = _moded_manager(tmp_path, monkeypatch)
    mgr.set_instance_mode("s", "Researcher", "task-42", "deep")

    assert mgr.resolve_mode("s", "Researcher", None) is None


def test_resolving_for_an_agent_with_no_override_is_its_default(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)

    assert mgr.resolve_mode("s", "claude_code", "h1") is None
    assert mgr.resolve_mode(None, None, "h1") is None


def test_the_spawn_schema_offers_no_mode_at_all(tmp_path: Path, monkeypatch) -> None:
    """A sub-agent's effort is the session's to set, not this call's.

    The tier reaches every dispatch through `resolve_mode`, so a per-call `mode`
    would be a second and higher-priority way to say the same thing -- named by
    the one party that cannot know what the operator chose.
    """
    from raven.acp_client.capabilities import AcpMode

    tool = _acp_with_modes(
        tmp_path, monkeypatch, [AcpMode("medium", "Medium", "cheaper"), AcpMode("high", "High", "the default")]
    )
    params = tool.parameters

    assert "mode" not in params["properties"], "the model must not be offered a per-call mode"
    assert "mode" not in params.get("required", [])
    assert "how much effort the agent spends" not in json.dumps(params), "and its wording is gone"


def test_the_menu_the_tier_is_clamped_against_is_what_the_probe_measured(tmp_path: Path, monkeypatch) -> None:
    """Measured, never declared on the row. The model no longer picks from this
    menu, but two things still read it: the clamp that fits a session tier onto
    one agent, and the list `subagents.instance.set_mode` answers with."""
    from raven.acp_client.capabilities import AcpMode

    tool = _acp_with_modes(
        tmp_path, monkeypatch, [AcpMode("fast", "Fast", "converges early"), AcpMode("deep", "Deep", "searches longer")]
    )

    offered = tool._manager.agent_modes("Researcher")
    assert sorted(m.id for m in offered) == ["deep", "fast"]
    assert {m.id: m.description for m in offered}["deep"] == "searches longer"


def test_the_modes_a_manager_reports_are_the_probes(tmp_path: Path, monkeypatch) -> None:
    mgr = _moded_manager(tmp_path, monkeypatch)

    assert [m.id for m in mgr.agent_modes("Researcher")] == ["fast", "deep"]
    assert mgr.agent_modes("claude_code") == ()
    assert mgr.agent_modes("nobody") == ()


def test_a_credential_refusal_is_named_as_one_with_its_command() -> None:
    """The connect path says what the reader can act on, not only what the agent said.

    The agent's own words arrive as whatever prose its vendor chose inside a
    JSON-RPC code, and the fact a reader needs -- installed, no credential -- is
    never in them. This is the message measured from a live adapter against a
    CLI whose own ``auth status`` reported ``loggedIn: false``.
    """
    from types import SimpleNamespace

    from raven.agent.subagent.probe import _refusal_detail

    said = (
        "request failed: [-32603] Internal error: "
        "Failed to authenticate: OAuth session expired and could not be refreshed."
    )

    known = _refusal_detail(SimpleNamespace(preset="claude_code"), said)
    assert "no usable credential" in known
    assert "auth login" in known, "the command is the whole point for a row that has one"
    assert said in known, "the agent's own words stay as the evidence"

    # A row whose sign-in command this repo does not know still gets the fact.
    unknown = _refusal_detail(SimpleNamespace(preset="openclaw"), said)
    assert "no usable credential" in unknown
    assert "sign in to it" in unknown
    assert "`" not in unknown, "no command is better than a guessed one"

    # One whose command is known gets it, and the command is the point: an
    # agent that names its own way in (measured 2026-10-24, OpenCode 1.14.31's
    # handshake advertises "Run `opencode auth login` in the terminal") is told
    # to run it rather than left to find it.
    named = _refusal_detail(SimpleNamespace(preset="opencode"), said)
    assert "no usable credential" in named
    assert "opencode auth login" in named
    assert said in named, "the agent's own words stay as the evidence"


def test_the_shim_row_that_reported_this_gets_its_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """The failure that prompted this, with the machine it was measured on.

    Measured 2026-09-23 from the shipped preset: the agent answered
    ``[-32000] Authentication required: Your access token could not be
    refreshed. Please log out and sign in again.`` That already read as a
    credential failure -- the fact reached the reader -- but the row had no
    entry, so the sentence ended "sign in to it and connect again" with nothing
    to run. On the same machine ``codex`` was not on the login PATH, because
    the row is shim-launched and the adapter never links its copy: the spelling
    that fires here is the one that needs no install.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import SHIM_LAUNCHED_PRESETS, SIGN_IN_HINTS

    assert "codex" in SHIM_LAUNCHED_PRESETS, "both spellings are only warranted for a shim row"
    said = (
        "request failed: [-32000] Authentication required: "
        "Your access token could not be refreshed. Please log out and sign in again."
    )
    cfg = SimpleNamespace(preset="codex")
    hint = SIGN_IN_HINTS["codex"]

    assert (hint.exe, hint.local, hint.anywhere) == ("codex", "codex login", "npx -y @openai/codex login"), (
        "read from codex's own help"
    )
    assert hint.does == "sign_in", "codex login signs in through a browser"

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    clean = probe_mod._refusal_detail(cfg, said)
    assert "sign in with `npx -y @openai/codex login`" in clean, "the measured machine had no codex on PATH"

    # Backticked, because the local spelling is a substring of the npx one: a
    # bare `codex login` in the text would pass whichever of the two was offered.
    monkeypatch.setattr(
        probe_mod.shutil, "which", lambda exe, path=None: "/opt/homebrew/bin/codex" if exe == "codex" else None
    )
    installed = probe_mod._refusal_detail(cfg, said)
    assert "sign in with `codex login`" in installed
    assert "npx" not in installed


def test_a_row_with_one_spelling_is_not_offered_a_second(monkeypatch: pytest.MonkeyPatch) -> None:
    """A locally installed agent has one command, and it is offered as one.

    The two spellings exist for a shim-launched row, which runs where the
    agent's CLI was never installed globally. ``hermes`` is not such a row --
    its command is a bare ``hermes``, so a reader who has no ``hermes`` stops
    at the absent executable, a different message with a different answer.

    The hazard this pins is the ``None`` half being read as a command: with the
    executable off PATH, the shim row's branch would print "sign in with
    `None`", which is the one thing worse than no command at all.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import SIGN_IN_HINTS

    assert SIGN_IN_HINTS["hermes"].anywhere is None, "a bare-command row has no second spelling"
    said = "Failed to authenticate: OAuth session expired and could not be refreshed."
    cfg = SimpleNamespace(preset="hermes")

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: "/Users/somebody/.local/bin/hermes")
    assert "`hermes model`" in probe_mod._refusal_detail(cfg, said)

    # The same row on a machine where the executable is not resolvable: there
    # is no second spelling to fall back to, so the one command stands.
    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    off_path = probe_mod._refusal_detail(cfg, said)
    assert "`hermes model`" in off_path
    assert "None" not in off_path


def test_grok_login_is_the_one_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grok Build signs in with `grok login`, and has no second spelling.

    Read from `grok login --help` on 1.0.41, which titles that command "Sign in
    to Grok". The row launches `grok agent stdio`, a local install, so a machine
    without `grok` is told the executable is missing rather than handed an `npx`
    command. The binary is native, so an exit is not a Node.js problem, and a
    provider status is not given an in-agent command: none was measured that
    fixes a missing model, a missing credit and a rate limit together.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import NODE_RUNTIME_PRESETS, SHIM_LAUNCHED_PRESETS, SIGN_IN_HINTS
    from raven.agent.subagent.probe_state import Remedy

    assert "grok" not in SHIM_LAUNCHED_PRESETS
    assert "grok" not in NODE_RUNTIME_PRESETS
    hint = SIGN_IN_HINTS["grok"]
    assert (hint.exe, hint.local, hint.anywhere, hint.does, hint.then) == ("grok", "grok login", None, "sign_in", None)
    said = "Failed to authenticate: OAuth session expired and could not be refreshed."
    cfg = SimpleNamespace(preset="grok", kind="acp")

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: "/opt/homebrew/bin/grok")
    signed_in = probe_mod._refusal_detail(cfg, said)
    assert "sign in with `grok login`" in signed_in
    assert "npx" not in signed_in

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    off_path = probe_mod._refusal_detail(cfg, said)
    assert "`grok login`" in off_path
    assert "None" not in off_path

    key = "Incorrect API key provided"
    assert "sign in with `grok login`" in probe_mod._refusal_detail(cfg, key)

    for other in (
        "Your subscription has expired. Please renew to continue.",
        "The model grok-nope does not exist",
        "Rate limit reached. Please slow down.",
    ):
        assert probe_mod._refusal(cfg, other) == (other, None), other

    answer = "Internal error: 404 The model grok-nope does not exist"
    text, remedy = probe_mod._refusal(cfg, f"request failed: [-32603] {answer}", answer)
    assert remedy == Remedy("model")
    assert remedy.command is None
    assert "switch the model it uses" in text


def test_an_endpoint_row_is_told_where_its_key_goes() -> None:
    """A row that is a URL and a key cannot be signed in to, so it is not told to.

    Measured 2026-09-23 against the shipped preset, whose ``apiKey`` is empty on
    purpose: the agent answered ``HTTP 401: {"error":"missing api key"}``. That
    reads as a credential failure to the same rule the roster uses, so before
    this the reader was told to "sign in to it and connect again" -- advice with
    no referent, since nothing was installed and there is no CLI to sign in to.
    """
    from types import SimpleNamespace

    from raven.agent.subagent.probe import _refusal_detail

    said = 'OpenAI-API agent \'MiroThinker\' HTTP 401: {"error":"missing api key"}'
    out = _refusal_detail(SimpleNamespace(preset="mirothinker", kind="openai"), said)

    assert "API key" in out
    assert "settings" in out, "where the key goes is the whole of what this reader can act on"
    assert "sign in" not in out, "there is no CLI here to sign in to"
    assert said in out, "the agent's own words stay as the evidence"

    # Any endpoint row, not the one preset: a hand-written row has no preset at all.
    hand_written = _refusal_detail(SimpleNamespace(preset=None, kind="openai"), said)
    assert "API key" in hand_written and "sign in" not in hand_written

    # And only a credential refusal: an endpoint that is down is not told to find a key.
    down = "OpenAI-API agent 'MiroThinker' HTTP 502: bad gateway"
    assert _refusal_detail(SimpleNamespace(preset="mirothinker", kind="openai"), down) == down


_HERMES_NO_PROVIDER = (
    "Hermes is not connected to any AI provider yet. Run `hermes model` to pick one (the free Nous tier "
    "needs no API key), type `/login` in chat, or add a key with `hermes auth add <provider>`. (Advanced: "
    "put an API key such as OPENROUTER_API_KEY in ~/.hermes/.env.)"
)
"""What hermes answered `session/new` with on 2026-09-23, verbatim, as `data.details`."""


def test_an_agent_that_answers_with_a_placeholder_is_read_from_its_data() -> None:
    """The reason was in the answer all along; only the placeholder was printed.

    Both ACP SDKs turn an unhandled exception into ``[-32603] Internal error``
    and put the exception's own text in ``data.details``. `AcpRemoteError` kept
    the field and printed only the code and message, so hermes's whole answer --
    no provider, and the command that picks one -- reached the page as the placeholder.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent.probe import _refusal_detail, _said

    exc = AcpRemoteError("request", -32603, "Internal error", {"details": _HERMES_NO_PROVIDER})
    assert str(exc) == "request failed: [-32603] Internal error", "the placeholder is all str() carries"

    out = _refusal_detail(SimpleNamespace(preset="hermes"), *_said(exc))
    assert "no usable credential; sign in with `hermes model`" in out, "the advice is ours, not the agent's"
    assert "not connected to any AI provider" in out, "the agent's own reason is the evidence"
    assert "[-32603] Internal error" in out, "and the code it came with is kept"


def test_only_a_reason_is_read_from_data() -> None:
    """``data`` is any JSON; only the fields that carry a reason are read.

    A string, a ``details`` string -- what both SDKs write for an unhandled
    exception -- or, failing that, a ``message`` string, which is where
    codex-acp puts its hand-built turn failures (``createTurnErrorData``).
    Everything else is machine data: invalid params arrive as a validator's
    error list, which is noise to a reader. An adapter that names the reason in
    ``message`` too (the JS SDK's ``internalError(data, additionalMessage)``) is
    not made to say it twice.
    """
    from raven.acp_client.protocol import AcpRemoteError, reason_of

    def reason(data: object, message: str = "Internal error") -> str:
        return reason_of(AcpRemoteError("request", -32603, message, data))

    assert reason({"details": "no provider"}) == "Internal error: no provider"
    assert reason("no provider") == "Internal error: no provider"
    codex = {"message": "unexpected status 401 Unauthorized", "codexErrorInfo": {"type": "unauthorized"}}
    assert reason(codex) == "Internal error: unexpected status 401 Unauthorized"
    assert reason({"details": "the details", "message": "the message"}) == "Internal error: the details"

    validator = {"errors": [{"type": "string_type", "loc": ["sessionId"], "msg": "Input should be a valid string"}]}
    for noise in (validator, ["a", "b"], 42, None, {"details": 7}, {"details": "   "}, {"message": None}, ""):
        assert reason(noise) == "Internal error", f"{noise!r} is not a reason"

    said_twice = reason({"details": "Failed to authenticate"}, message="Internal error: Failed to authenticate")
    assert said_twice == "Internal error: Failed to authenticate"


def test_a_refusal_raised_through_a_wrapper_keeps_its_reason() -> None:
    """A row with an MCP note re-raises the agent's refusal inside raven's own error.

    `_annotate_mcp_failure` wraps any failure as ``McpDispatchError(f"{exc}\\n\\n
    [raven] {note}.") from exc``, so the refusal survives only as ``__cause__``
    and a reader of the outer error alone loses ``data`` again. The reason is
    spliced in after the agent's words and before raven's note. Only
    ``__cause__`` is followed: an implicit ``__context__`` says a refusal was
    being handled when something else broke, not that it is the cause.
    """
    from raven.acp_client.protocol import AcpRemoteError, remote_error_in
    from raven.agent.subagent.mcp_grant import McpDispatchError
    from raven.agent.subagent.probe import _said

    inner = AcpRemoteError("request", -32603, "Internal error", {"details": "no provider"})
    note = "MCP server 'github' was not delivered because it is not connected on the host"
    try:
        try:
            raise inner
        except AcpRemoteError as exc:
            raise McpDispatchError(f"{exc}\n\n[raven] {note}.") from exc
    except McpDispatchError as wrapped:
        shown, answer = _said(wrapped)
    assert shown == f"request failed: [-32603] Internal error: no provider\n\n[raven] {note}."
    assert answer == "Internal error: no provider", "the verdict is read from the agent's answer alone"

    try:
        try:
            raise inner
        except AcpRemoteError:
            raise RuntimeError("the cleanup failed")  # noqa: B904 - the implicit chain is the point
    except RuntimeError as unrelated:
        assert remote_error_in(unrelated) is None
        assert _said(unrelated) == ("the cleanup failed", None)


def test_raven_s_own_note_does_not_decide_the_verdict() -> None:
    """Words raven adds about an MCP server are not the agent reporting its credential.

    The notes name OAuth and authorization ("withheld because OAuth needs user
    interaction"), which the credential rule reads as a sign-in failure. So the
    agent's answer is classified on its own, and the note is only shown.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent.mcp_grant import McpDispatchError
    from raven.agent.subagent.probe import _refusal_detail, _said

    note = "MCP server 'github' was withheld because OAuth needs user interaction"
    cfg = SimpleNamespace(preset="hermes")

    def refused(details: str) -> str:
        inner = AcpRemoteError("request", -32603, "Internal error", {"details": details})
        wrapped = McpDispatchError(f"{inner}\n\n[raven] {note}.")
        wrapped.__cause__ = inner
        return _refusal_detail(cfg, *_said(wrapped))

    other = refused("context window of 4096 tokens is below the 8192 floor")
    assert "credential" not in other and "sign in" not in other
    assert note in other, "the note is still shown"

    assert "sign in with `hermes model`" in refused(_HERMES_NO_PROVIDER)


def test_a_remedy_that_names_a_credential_command_is_not_a_credential_failure() -> None:
    """An agent names its credential commands in remedies for other problems too.

    Reading ``data`` means the rule now sees the agent's whole remedy text, and
    hermes's mentions ``hermes auth`` and "credentials" in failures that are
    about a rate limit or a missing package. All three below are hermes's own
    words, from its source; its comment on the first says a benched key "is not
    a missing credential". The veto sits in the shared rule, so the roster reads
    them the same way.
    """
    from raven.acp_client.capabilities import looks_like_auth

    not_credentials = (
        "Anthropic credentials are rate-limited for claude-opus-4-5; other Claude models remain available "
        "(see `hermes auth list`).",
        "Provider 'openrouter' is set in config.yaml but its only credential is cooling down after a rate "
        "limit / quota error (429); the next one resets at 14:02. Wait for the reset, add another credential "
        "with `hermes auth add openrouter`, or switch to a different provider with `hermes model`.",
        "Azure Foundry Entra ID auth requires the 'azure-identity' package. Install it with: pip install "
        "azure-identity (import failed: No module named 'azure')",
    )
    for text in not_credentials:
        assert not looks_like_auth(text), text

    assert looks_like_auth(f"Internal error: {_HERMES_NO_PROVIDER}")
    assert looks_like_auth("Failed to authenticate: OAuth session expired and could not be refreshed.")


def test_a_reason_that_is_not_about_credentials_is_shown_not_classified() -> None:
    """Reading ``data`` gives every refusal better words, and names none of them.

    A reason the roster's rule does not read as a credential one is passed
    through as the agent said it -- which is still better than the placeholder,
    and still not a guess about what it means.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent.probe import _refusal_detail, _said

    reason = "context window of 4096 tokens is below the 8192 floor"
    exc = AcpRemoteError("request", -32603, "Internal error", {"details": reason})
    out = _refusal_detail(SimpleNamespace(preset="hermes"), *_said(exc))
    assert out == f"request failed: [-32603] Internal error: {reason}"
    assert "credential" not in out


async def test_the_connect_path_reads_the_answer_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ping reports what the agent answered, not what `str()` of it prints.

    Pinned at the caller because that is where the reason was lost: every piece
    below it already had the field. The advice sentence is asserted, not only
    the reason -- hermes's reply names `hermes model` itself, so a caller that
    stopped classifying would still pass on the reply's words alone.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent import probe as probe_mod

    def _refused(*args: object, **kwargs: object) -> object:
        raise AcpRemoteError("request", -32603, "Internal error", {"details": _HERMES_NO_PROVIDER})

    monkeypatch.setattr(probe_mod, "build_third_party_backend", _refused)
    result = await probe_mod.ping_agent(SimpleNamespace(name="Hermes Agent", preset="hermes", kind="acp"))

    assert result.ok is False
    assert "no usable credential; sign in with `hermes model`" in result.detail
    assert "not connected to any AI provider" in result.detail


def test_copilot_login_is_the_one_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub Copilot signs in with `copilot login`, and has no second spelling.

    Read from `copilot login --help` on 1.0.88, which says "Authenticate with
    Copilot via OAuth" and opens a browser by default. The row launches
    `copilot --acp`, a local install, so a machine without `copilot` is told
    the executable is missing rather than handed an `npx` command. A provider
    status is not given an in-agent command: none was measured that fixes a
    missing model, a missing credit and a rate limit together.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import NODE_RUNTIME_PRESETS, SHIM_LAUNCHED_PRESETS, SIGN_IN_HINTS
    from raven.agent.subagent.probe_state import Remedy

    assert "github_copilot" not in SHIM_LAUNCHED_PRESETS
    assert "github_copilot" not in NODE_RUNTIME_PRESETS
    hint = SIGN_IN_HINTS["github_copilot"]
    assert (hint.exe, hint.local, hint.anywhere, hint.does, hint.then) == (
        "copilot",
        "copilot login",
        None,
        "sign_in",
        None,
    )
    said = "request failed: [-32000] Authentication required"
    cfg = SimpleNamespace(preset="github_copilot", kind="acp")

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: "/opt/homebrew/bin/copilot")
    signed_in = probe_mod._refusal_detail(cfg, said)
    assert "sign in with `copilot login`" in signed_in
    assert "npx" not in signed_in
    assert said in signed_in

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    off_path = probe_mod._refusal_detail(cfg, said)
    assert "`copilot login`" in off_path
    assert "None" not in off_path

    expired = "Your Copilot subscription has expired. Please renew to continue."
    text, remedy = probe_mod._refusal(cfg, expired)
    assert remedy == Remedy("plan")
    assert "renew the plan" in text and expired in text

    for other in (
        "The model not-a-model does not exist",
        "Rate limit reached. Please slow down.",
        "Offline mode requires a local model provider. Set COPILOT_PROVIDER_BASE_URL to configure one.",
    ):
        assert probe_mod._refusal(cfg, other) == (other, None), other

    answer = "Internal error: 404 The model not-a-model does not exist"
    text, remedy = probe_mod._refusal(cfg, f"request failed: [-32603] {answer}", answer)
    assert remedy == Remedy("model")
    assert remedy.command is None
    assert "switch the model it uses" in text


def test_antigravity_login_is_the_acp_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Antigravity signs in with `agy acp --login`, the ACP terminal auth its CLI names.

    Its help text on 1.5.17 says "Log in with Google interactively, then exit
    (ACP terminal auth)" and waits for a pasted authorization code -- the only
    sign-in a headless host can complete. The row launches `agy acp`, a local
    install, so a machine without `agy` is told the executable is missing rather
    than handed a command it cannot run.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import SIGN_IN_HINTS, SignIn
    from raven.agent.subagent.probe_state import Remedy

    assert SIGN_IN_HINTS["antigravity"] == SignIn(exe="agy", local="agy acp --login")

    said = "request failed: [-32000] Authentication required"
    cfg = SimpleNamespace(preset="antigravity", kind="acp")
    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    text, remedy = probe_mod._refusal(cfg, said)
    assert remedy == Remedy("sign_in", "agy acp --login")
    assert text == probe_mod._refusal_detail(cfg, said)
    assert "sign in with `agy acp --login`" in text
    assert said in text


def test_kiro_cli_is_a_native_row_with_its_own_device_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiro CLI names the executable its own installer puts on PATH.

    The registry entry carries a platform binary, not an npm package, so the
    row names the user's ``kiro-cli``. Its vendor publishes one one-liner per
    platform family, so the install hint names both. Sign-in is Kiro's own
    device flow, measured on 3.5.0: ``kiro-cli login --use-device-flow`` is the
    spelling a headless host can complete, and ``kiro-cli whoami`` is the check
    beside it.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.acp_registry_presets import ACP_REGISTRY_PRESETS, ACP_REGISTRY_SHIM_PRESETS
    from raven.agent.subagent.presets import SIGN_IN_HINTS, SignIn, install_hint_for, third_party_subagent_presets
    from raven.agent.subagent.probe_state import Remedy

    row = ACP_REGISTRY_PRESETS["kiro"]
    assert row["name"] == "Kiro"
    assert row["description"] == "The Kiro coding agent."
    assert row["kind"] == "acp"
    assert row["command"] == "kiro-cli acp --agent-engine=v3"
    assert row["readyTimeoutMs"] == 60000
    assert "kiro" not in ACP_REGISTRY_SHIM_PRESETS
    assert "Kiro" in {preset["name"] for preset in third_party_subagent_presets()}

    install_hint = install_hint_for(SimpleNamespace(preset="kiro"))
    assert install_hint is not None
    assert "curl -fsSL https://cli.kiro.dev/install | bash" in install_hint
    assert "irm https://cli.kiro.dev/install.ps1 | iex" in install_hint
    assert "install with the Kiro CLI installer" in probe_mod._missing_exe_detail(
        SimpleNamespace(preset="kiro"), "kiro-cli"
    )

    sign_in = SignIn(exe="kiro-cli", local="kiro-cli login --use-device-flow", check="kiro-cli whoami")
    assert SIGN_IN_HINTS["kiro"] == sign_in

    cfg = SimpleNamespace(preset="kiro", kind="acp")
    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    text, remedy = probe_mod._refusal(cfg, "request failed: [-32000] Authentication required")
    assert remedy == Remedy("sign_in", "kiro-cli login --use-device-flow")
    assert "sign in with `kiro-cli login --use-device-flow`" in text


def test_each_agent_s_fix_is_named_as_data_from_the_one_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page's fix and the terminal's sentence come out of the same call.

    For every agent the table knows, and for one it does not: the remedy says
    which kind of fix and the command this machine can run, and the sentence
    returned beside it is exactly the one `_refusal_detail` has always written --
    so the page and a terminal cannot disagree about what one refusal needs.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    said = "Failed to authenticate: OAuth session expired and could not be refreshed."
    on_path = {"claude"}  # measured: claude on PATH, codex not, hermes installed locally
    monkeypatch.setattr(
        probe_mod.shutil, "which", lambda exe, path=None: f"/usr/local/bin/{exe}" if exe in on_path else None
    )
    cases = [
        (SimpleNamespace(preset="claude_code", kind="acp"), Remedy("sign_in", "claude auth login")),
        (SimpleNamespace(preset="codex", kind="acp"), Remedy("sign_in", "npx -y @openai/codex login")),
        (SimpleNamespace(preset="antigravity", kind="acp"), Remedy("sign_in", "agy acp --login")),
        (SimpleNamespace(preset="hermes", kind="acp"), Remedy("setup", "hermes model")),
        (SimpleNamespace(preset="github_copilot", kind="acp"), Remedy("sign_in", "copilot login")),
        (SimpleNamespace(preset="grok", kind="acp"), Remedy("sign_in", "grok login")),
        (SimpleNamespace(preset="opencode", kind="acp"), Remedy("sign_in", "opencode auth login")),
        (SimpleNamespace(preset="openclaw", kind="acp"), Remedy("sign_in")),
        (SimpleNamespace(preset="mirothinker", kind="openai"), Remedy("api_key")),
    ]
    for cfg, expected in cases:
        text, remedy = probe_mod._refusal(cfg, said)
        assert remedy == expected, cfg.preset
        assert text == probe_mod._refusal_detail(cfg, said), f"{cfg.preset}: one decision, one sentence"

    # Not about a credential: no fix, and the words pass through as they came.
    assert probe_mod._refusal(SimpleNamespace(preset="codex", kind="acp"), "connection ended (exit 127)") == (
        "connection ended (exit 127)",
        None,
    )


async def test_the_ping_hands_its_caller_the_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    """The connect path is where the page's refused-add line gets its fix from."""
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    def _refused(*args: object, **kwargs: object) -> object:
        raise AcpRemoteError("request", -32603, "Internal error", {"details": _HERMES_NO_PROVIDER})

    monkeypatch.setattr(probe_mod, "build_third_party_backend", _refused)
    result = await probe_mod.ping_agent(SimpleNamespace(name="Hermes Agent", preset="hermes", kind="acp"))
    assert result.remedy == Remedy("setup", "hermes model")


def test_a_failure_that_is_not_about_credentials_keeps_its_own_words() -> None:
    """Only the refusals that read as credential ones are renamed.

    Everything else is reported as it came: a guess about what an unclassified
    failure means would send a reader to fix the wrong thing.
    """
    from types import SimpleNamespace

    from raven.agent.subagent.probe import _refusal_detail

    for said in ("it started and then answered nothing", "connection ended (exit 127)"):
        out = _refusal_detail(SimpleNamespace(preset="claude_code"), said)
        assert out == said
        assert "credential" not in out


def test_the_connect_path_and_the_roster_ask_one_question() -> None:
    """Both read the same rule, so they cannot disagree about one failure.

    They did: the roster marked such a row "go and sign in" while the connect
    button printed the raw error, because only one of them classified it.
    """
    from raven.acp_client.capabilities import looks_like_auth

    said = "Failed to authenticate: OAuth session expired and could not be refreshed."
    assert looks_like_auth(said)
    assert not looks_like_auth("it started and then answered nothing")


def test_qwen_is_set_up_at_its_own_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """`qwen auth` is gone from 0.24: the fix is `qwen`, then `/auth` typed at its prompt.

    Measured 2026-09-24 on qwen 0.24.4, where `qwen auth` itself answers "run
    qwen and use /auth to configure providers". Told only to run `qwen`, a
    reader lands at a prompt with nothing saying what to type there.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: f"/usr/local/bin/{exe}")
    answer = "Internal error: 401 No auth credentials found"
    text, remedy = probe_mod._refusal(
        SimpleNamespace(preset="qwen_code", kind="acp"), f"request failed: [-32603] {answer}", answer
    )
    assert remedy == Remedy("setup", "qwen", "/auth")
    assert "run `qwen` in a terminal and type `/auth` there, then connect again" in text


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (
            "Internal error: 404 This model is unavailable for free. The paid version is available now - use this "
            "slug instead: <model>",
            "model",
        ),
        ("Internal error: 402 Insufficient credits. Add more using https://provider.example/credits", "billing"),
        ("Internal error: 429 Rate limit exceeded: free-models-per-day", "quota"),
    ],
)
def test_a_refusal_the_provider_made_is_named_by_the_status_it_gave(answer: str, kind: str) -> None:
    """The provider's own status picks among three different fixes, made inside the agent.

    Measured on qwen 0.24.4 against a stand-in endpoint answering each status;
    the first is the connect this was written for, a model withdrawn from a free
    tier. All three came back as the agent's English error and nothing else.

    The step is `/auth`, not `/model`: `/model` picks among the models already
    registered, and qwen's own OpenRouter preset registers two free models
    OpenRouter has since withdrawn, so its list offers only dead ones.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    said = f"request failed: [-32603] {answer}"
    text, remedy = probe_mod._refusal(SimpleNamespace(preset="qwen_code", kind="acp"), said, answer)
    assert remedy == Remedy(kind, "qwen", "/auth")
    assert "run `qwen` in a terminal and type `/auth` there" in text
    assert text.endswith(f"It said: {said}"), "the agent's own words stay in the record"

    # No known way to switch this agent's model: what happened, and no command.
    text, remedy = probe_mod._refusal(SimpleNamespace(preset="codex", kind="acp"), said, answer)
    assert remedy == Remedy(kind)
    assert "switch the model it uses" in text


def test_a_provider_out_of_reach_is_named_with_the_command_that_says_why() -> None:
    """Measured on qwen 0.24.4: a refused port answers "Internal error: Connection error." in five seconds."""
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    answer = "Internal error: Connection error."
    said = f"request failed: [-32603] {answer}"
    text, remedy = probe_mod._refusal(SimpleNamespace(preset="qwen_code", kind="acp"), said, answer)
    assert remedy == Remedy("network", "qwen hi")
    assert "`qwen hi` in a terminal prints the cause" in text
    assert probe_mod._refusal(SimpleNamespace(preset="codex", kind="acp"), said, answer)[1] == Remedy("network")


def test_a_status_is_read_only_where_the_agent_gave_one() -> None:
    """A number in a sentence is not a status, and a launch that died gave none.

    Anchored on the code following ``error:``, so a context window or a frame
    count is not read as a verdict. And read off the agent's answer alone: a
    process's stderr can name a host that is not its provider -- a bridge's own
    gateway -- and calling that "could not reach its model provider" would send
    the reader to the wrong place.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod

    qwen = SimpleNamespace(preset="qwen_code", kind="acp")
    for answer in ("the model has a context window of 404 tokens", "Internal error: 4040 frames dropped"):
        assert probe_mod._refusal(qwen, answer, answer) == (answer, None), answer
    died = "acp agent 'OpenClaw': connection ended (exit 1); stderr tail: connect ECONNREFUSED 127.0.0.1:18789"
    assert probe_mod._refusal(qwen, died) == (died, None)


def test_a_launch_that_quit_is_named_by_what_it_said_on_its_way_out() -> None:
    """An exit that left a reason is an exit, and one refusing its own ACP flag is an old release.

    The flag is the one the preset launches with, so an agent that does not
    know it predates the release the preset was written against. yargs, which
    qwen is built on, answers an unknown option "Unknown argument: acp".
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    qwen = SimpleNamespace(name="Qwen Code", preset="qwen_code", kind="acp", command="qwen --acp")
    old = AcpConnectionError("acp agent 'Qwen Code': connection ended (exit 1); stderr tail: Unknown argument: acp")
    text, remedy = probe_mod._ping_refusal(qwen, old)
    assert remedy == Remedy("upgrade", "npm i -g @qwen-code/qwen-code@latest")
    assert "upgrade it with `npm i -g @qwen-code/qwen-code@latest` and connect again" in text

    crashed = AcpConnectionError(
        "acp agent 'Qwen Code': connection ended (exit 1); stderr tail: Error: Cannot find module 'undici'"
    )
    assert probe_mod._ping_refusal(qwen, crashed) == (str(crashed), Remedy("exited"))

    # Quitting without a word leaves nothing to point the reader at.
    mute = AcpConnectionError("acp agent 'Qwen Code': connection ended (exit 1); stderr tail: <empty>")
    assert probe_mod._ping_refusal(qwen, mute) == (str(mute), None)


def test_the_upgrade_is_the_install_pinned_to_latest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over an old copy a bare package name can leave it where it is; `@latest` moves it.

    Only for an `npm i -g <package>` hint, with or without `--` flags after the
    package: a hint that pins a version already, or installs some
    other way, is not one this can safely rewrite. The flags stay, because a
    hint carries one only when the install needs it -- MiniMax Code's script
    approval is what builds its native binding on npm 12.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import presets as presets_mod

    assert presets_mod.upgrade_hint_for(SimpleNamespace(preset="qwen_code")) == "npm i -g @qwen-code/qwen-code@latest"
    assert presets_mod.upgrade_hint_for(SimpleNamespace(preset="claude_code")) is None, "no install hint, no upgrade"
    assert presets_mod.upgrade_hint_for(SimpleNamespace(preset="pi")) == (
        "npm install -g @earendil-works/pi-coding-agent@latest"
    ), "a shim's upgrade is the agent it drives"
    assert presets_mod.upgrade_hint_for(SimpleNamespace(preset="minimax_code")) == (
        "npm install -g @minimax-ai/code@latest --allow-scripts=@minimax-ai/code,better-sqlite3"
    ), "the package is pinned and the approval it needs travels with it"
    for hint, upgrade in (
        ("npm install -g plain-agent", "npm install -g plain-agent@latest"),
        ("npm i -g agent --allow-scripts=agent", "npm i -g agent@latest --allow-scripts=agent"),
        ("npm i -g @scope/agent@1.2.3", None),
        ("npm i -g agent@2", None),
        ("npm i -g agent@2 --allow-scripts=agent", None),
        ("npm i -g --allow-scripts=agent agent", None),
        ("npm i -g --allow-scripts=agent", None),
        ("npm i -g agent other-agent", None),
        ("npm i -g agent --registry https://registry.example", None),
        ("curl -fsSL https://agent.example/install.sh | sh", None),
    ):
        monkeypatch.setitem(presets_mod.ACP_REGISTRY_INSTALL_HINTS, "stand_in", hint)
        assert presets_mod.upgrade_hint_for(SimpleNamespace(preset="stand_in")) == upgrade, hint


def test_a_minimax_code_too_old_for_acp_is_told_the_upgrade_that_installs_it() -> None:
    """The too-old reading names a command for MiniMax Code as it does for qwen.

    Its install hint carries a flag, and an upgrade that cannot be read off a
    flagged hint leaves the reader told to upgrade with nothing to run.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    mcode = SimpleNamespace(name="MiniMax Code", preset="minimax_code", kind="acp", command="mcode acp")
    old = AcpConnectionError(
        "acp agent 'MiniMax Code': connection ended (exit 1); stderr tail: error: unknown command 'acp'"
    )
    upgrade = "npm install -g @minimax-ai/code@latest --allow-scripts=@minimax-ai/code,better-sqlite3"
    text, remedy = probe_mod._ping_refusal(mcode, old)
    assert remedy == Remedy("upgrade", upgrade)
    assert f"upgrade it with `{upgrade}` and connect again" in text


async def test_a_connect_that_outlasted_its_wait_says_how_to_hear_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """Qwen Code retries a refused call for minutes and says nothing while it does.

    Measured on qwen 0.24.4: 90 s of ACP traffic under a 429 carried no update
    and no stderr, while the same failure run in a terminal printed its reason
    at 91 s. So what a timeout can usefully say is the command that makes the
    agent talk -- for an agent measured to go silent that way, and no other.
    """
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpTimeoutError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    class _Silent:
        async def run(self, *args: object, **kwargs: object) -> str:
            await asyncio.sleep(3600)
            return ""

    monkeypatch.setattr(probe_mod, "build_third_party_backend", lambda *args, **kwargs: _Silent())
    monkeypatch.setattr(probe_mod, "_ping_bounds", lambda cfg: (100, 1, 0.05))
    qwen = SimpleNamespace(name="Qwen Code", preset="qwen_code", kind="acp", command="qwen --acp")
    silent = await probe_mod.ping_agent(qwen)
    assert silent.remedy == Remedy("silent", "qwen hi")
    assert "run `qwen hi` in a terminal" in silent.detail
    other = await probe_mod.ping_agent(SimpleNamespace(name="Codex", preset="codex", kind="acp"))
    assert (other.detail, other.remedy) == ("it did not answer within 0s", None)

    # The prompt's own budget running out is the same silence, seen from inside.
    timed_out = AcpTimeoutError("acp agent 'Qwen Code': session/prompt timed out after 60s", method="session/prompt")
    assert probe_mod._ping_refusal(qwen, timed_out)[1] == Remedy("silent", "qwen hi")


def test_an_empty_turn_from_openclaw_names_the_command_that_prints_why() -> None:
    """Seen live: OpenClaw's provider refused its key with a 401, and its ACP bridge
    relayed that as an empty turn whose stderr held only a plugin warning, so the
    connect reported nothing a reader could act on."""
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    empty = RuntimeError(
        "acp agent 'OpenClaw' ended its turn with no content (stopReason='end_turn'); stderr tail: [config] "
        "warnings: plugins.entries.@everme/openclaw: plugin disabled (disabled in config) but config is present"
    )
    claw = SimpleNamespace(name="OpenClaw", preset="openclaw", kind="acp", command="openclaw acp")
    text, remedy = probe_mod._ping_refusal(claw, empty)
    assert remedy == Remedy("silent", "openclaw agent --agent main -m hi --json")
    assert "run `openclaw agent --agent main -m hi --json`" in text and "usually unrelated" in text
    codex = SimpleNamespace(name="Codex", preset="codex", kind="acp", command="codex-acp")
    assert probe_mod._ping_refusal(codex, empty)[1] is None


def test_an_empty_turn_from_opencode_names_the_command_that_prints_why() -> None:
    """Seen live: OpenCode's inference endpoint refused the call with a 426 ("OpenCode
    1.18.0 or newer is required to use the free tier"), and its ACP session relayed that
    as an empty turn with no content and an empty stderr, so the connect reported nothing
    a reader could act on."""
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    empty = RuntimeError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: <empty>"
    )
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, remedy = probe_mod._ping_refusal(code, empty)
    assert remedy == Remedy("silent", "opencode run hi")
    assert "run `opencode run hi`" in text and "usually unrelated" in text
    codex = SimpleNamespace(name="Codex", preset="codex", kind="acp", command="codex-acp")
    assert probe_mod._ping_refusal(codex, empty)[1] is None


def test_the_diagnose_command_runs_the_model_the_row_is_pinned_to() -> None:
    """A command that runs the agent's default model answers a different question.

    Measured 2026-10-24 on a live opencode: the default model answered 426 ("1.18.0
    or newer is required to use the free tier") while the model the row was pinned to
    answered "ProviderModelNotFound". A command that always runs the default answers
    about a turn the row never made -- and on a machine where the default answers and
    the pinned one does not, it hides the cause.
    """
    from types import SimpleNamespace

    from raven.agent.subagent.presets import diagnose_hint_for

    pinned = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", model="opencode/big-pickle")
    assert shlex.split(diagnose_hint_for(pinned)) == [
        "opencode",
        "run",
        "--model",
        "opencode/big-pickle",
        "hi",
    ]
    plain = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", model=None)
    assert diagnose_hint_for(plain) == "opencode run hi"
    # A model id carrying a space stays one argument once the command is split.
    spaced = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", model="provider/model preview")
    assert shlex.split(diagnose_hint_for(spaced)) == [
        "opencode",
        "run",
        "--model",
        "provider/model preview",
        "hi",
    ]
    # Another agent's command has no slot in it and is left as it was.
    assert diagnose_hint_for(SimpleNamespace(name="Qwen Code", preset="qwen_code", model="x")) == "qwen hi"


def test_a_row_under_a_version_floor_is_told_what_is_too_old() -> None:
    """The build that answered the handshake is a fact, and the floor is a fact about it.

    Measured 2026-10-24 on a live opencode 1.14.31: its inference endpoint answers 426
    ("OpenCode 1.18.0 or newer is required to use the free tier") and the turn comes back
    empty, so the reader is told which build they have and which one the free tier needs.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod

    empty = RuntimeError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: <empty>"
    )
    empty.agent_version = "1.14.31"
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, _ = probe_mod._ping_refusal(code, empty)
    assert "1.14.31" in text
    assert "1.18.0" in text
    assert "opencode upgrade" in text

    # A build at the floor is not a gap: the sentence is about what refused the turn.
    empty.agent_version = "1.18.0"
    at_floor, _ = probe_mod._ping_refusal(code, empty)
    assert "opencode upgrade" not in at_floor
    # And a version nobody can read is not a gap either.
    empty.agent_version = ""
    unreadable, _ = probe_mod._ping_refusal(code, empty)
    assert "opencode upgrade" not in unreadable


def test_a_version_nobody_can_read_is_not_a_gap() -> None:
    """A build raven cannot read is not evidence of an old one.

    The floor is a fact about a build, and an answer that is not a version
    says nothing about which build it is -- so it names no gap.
    """
    from types import SimpleNamespace

    from raven.agent.subagent.presets import version_gap_for

    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp")
    assert version_gap_for(code, "not-a-version") is None
    assert version_gap_for(code, "1.14.31") is not None


def test_the_empty_turn_names_the_credential_check_beside_the_command_that_prints_why() -> None:
    """The one class Raven cannot classify is the credential, and the agent knows it.

    An agent that defers its credential to the first model call opens a session
    happily and fails afterwards, so nothing on the wire says which it was. The
    agent's own command settles it, so the refusal names it.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod

    empty = RuntimeError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: <empty>"
    )
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, _ = probe_mod._ping_refusal(code, empty)
    assert "opencode auth list" in text
    assert "shows whether it is signed in" in text


def test_a_full_stderr_tail_does_not_cut_the_floor_note_and_the_command_out() -> None:
    """The cap is the sentence's budget, and the sentence's tail is what a reader acts on.

    A 1500-character stderr tail is the most an empty turn carries, and the
    composed sentence ends past the cap: truncating the whole thing dropped the
    floor note, the credential check and the run command together.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    empty = RuntimeError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: "
        + "stderr line\n" * 125
    )
    empty.agent_version = "1.14.31"
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, remedy = probe_mod._ping_refusal(code, empty)
    assert len(text) <= 2000
    assert text.endswith("which prints the provider's answer")
    assert "opencode auth list" in text
    assert "opencode upgrade" in text
    assert remedy == Remedy("silent", "opencode run hi")


def test_a_full_prompt_timeout_tail_keeps_the_command_that_prints_the_reason() -> None:
    """A timeout the agent kept retrying through says nothing; the command beside it is the whole remedy."""
    from types import SimpleNamespace

    from raven.acp_client.protocol import AcpTimeoutError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    timed_out = AcpTimeoutError("session/prompt timed out after 60s; " + "x" * 1900, method="session/prompt")
    qwen = SimpleNamespace(name="Qwen Code", preset="qwen_code", kind="acp", command="qwen --acp")
    text, remedy = probe_mod._ping_refusal(qwen, timed_out)
    assert len(text) <= 2000
    assert text.endswith("which prints the reason within a few minutes")
    assert remedy == Remedy("silent", "qwen hi")


def test_a_wrapped_empty_turn_still_names_the_build_under_the_floor() -> None:
    """A wrapper's own text carries no version; the empty-turn error under it does.

    The MCP-grant note re-raises the failure under ``McpDispatchError``, and the
    version lives one level down, so a top-level read found nothing and the
    floor note disappeared for exactly the rows that had an MCP server.
    """
    from types import SimpleNamespace

    from raven.acp_client.acp_agent import AcpEmptyTurnError
    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.mcp_grant import McpDispatchError

    inner = AcpEmptyTurnError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: <empty>",
        agent_version="1.14.31",
    )
    try:
        raise inner
    except AcpEmptyTurnError as exc:
        try:
            raise McpDispatchError(f"{exc}\n\n[raven] session MCP withheld.") from exc
        except McpDispatchError as wrapped:
            outer = wrapped
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, _ = probe_mod._ping_refusal(code, outer)
    assert "1.18.0" in text
    assert "opencode upgrade" in text


async def test_a_test_whose_launch_quit_names_it_the_way_the_connect_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test fails on the handshake first, and that verdict named no fix for a launch that quit.

    So the two buttons named one crash two ways: Connect said to upgrade, Test
    printed the English error.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.probe_state import Remedy

    detail = (
        "handshake failed: acp agent 'Qwen Code': connection ended (exit 1); stderr tail: Unknown argument: acp; "
        "stderr: Unknown argument: acp"
    )

    async def _refused(cfg: object) -> object:
        return SimpleNamespace(
            usable=False,
            needs_auth=False,
            unfetched=False,
            detail=detail,
            available_models=[],
            agent_version="",
        )

    monkeypatch.setattr(probe_mod, "record_capabilities", _refused)
    cfg = SimpleNamespace(name="Qwen Code", preset="qwen_code", kind="acp", command="qwen --acp")
    result = await probe_mod.run_test(cfg, source="config")
    assert not result.ok
    assert result.remedy == Remedy("upgrade", "npm i -g @qwen-code/qwen-code@latest")
    assert detail in result.detail


def test_the_sign_in_command_is_one_the_machine_can_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shim row runs where the agent's CLI was never installed globally.

    That setup is the one ``SHIM_REQUIRED_EXECUTABLES`` deliberately does not
    hold these rows to: the adapter carries its own copy of the CLI as a
    per-platform dependency and never links it onto PATH. Naming the bare
    executable there would answer a credential failure with a second one --
    ``command not found`` -- and leave the reader with no way out of the very
    thing this message exists to explain. Both spellings end at the same
    credential, which is the machine's rather than any one copy's.
    """
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod
    from raven.agent.subagent.presets import SIGN_IN_HINTS

    said = "Failed to authenticate: OAuth session expired and could not be refreshed."
    hint = SIGN_IN_HINTS["claude_code"]
    cfg = SimpleNamespace(preset="claude_code")

    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: "/usr/local/bin/claude")
    assert hint.local in probe_mod._refusal_detail(cfg, said)

    # The supported clean setup: nothing of the agent's on PATH.
    monkeypatch.setattr(probe_mod.shutil, "which", lambda exe, path=None: None)
    clean = probe_mod._refusal_detail(cfg, said)
    assert hint.anywhere in clean
    assert f"`{hint.local}`" not in clean, "a command that is not there to run is no better than a guess"


async def test_a_ping_runs_on_the_model_the_row_is_pinned_to(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seen live: Qwen Code's default model was withdrawn, and adding it with another
    model it lists still failed with the same 404 -- the ping never sent the model,
    so every retry asked the default again."""
    from types import SimpleNamespace

    from raven.agent.subagent import probe as probe_mod

    asked: list[object] = []

    class _Backend:
        async def run(self, prompt, *, task_id, workspace, executor, session_model=None):  # noqa: ANN001
            asked.append(session_model)
            return "PONG"

    monkeypatch.setattr(probe_mod, "build_third_party_backend", lambda *args, **kwargs: _Backend())
    pinned = SimpleNamespace(name="Qwen Code", preset="qwen_code", kind="acp", command="qwen --acp", model="GPT-5.5")
    assert (await probe_mod.ping_agent(pinned)).ok
    unpinned = SimpleNamespace(name="Codex", preset="codex", kind="acp", command="codex-acp", model=None)
    assert (await probe_mod.ping_agent(unpinned)).ok
    assert asked == ["GPT-5.5", None]
