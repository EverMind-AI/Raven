"""The built-in launcher's child, asked for real: what it reports is the gate it applies.

The five built-in agents start through ``agents/<product>/run.py``, and that
launcher renders the config its child loads. The rendered ``agents.defaults.
workspace`` is the product's ACP home, not the workspace in the child's
``RAVEN_HOME``, so a host that reads that file asks about an engine the child
does not run. This is the end-to-end check the unit tests cannot give: the real
row command is spawned, its real handshake is asked for the workspace, and the
same child is then seen refusing the caller's directory and accepting the lane
the dispatch picks from that answer.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import raven
from raven.acp_client.acp_agent import _reachable_session_cwd
from raven.acp_client.client import command_argv
from raven.agent.workdir import validate_override
from tests._home import point_home

# The unit shards leave tests/integration out, so this file runs only where a
# job names it: the ACP job, which asks the real launcher for the workspace
# its child holds a session to.
pytestmark = pytest.mark.integration

# The launcher renders, then serves; on a loaded machine that is seconds, and a
# hung child must fail the test rather than hang the run.
_HANDSHAKE_TIMEOUT_S = 180


def _row(product: str = "raven-code") -> tuple[list[str], Path]:
    """The real command a roster row for a built-in agent spawns, placeholders resolved."""
    root = Path(raven.__file__).resolve().parent.parent
    folder = root / "agents" / product
    if not (folder / "subagent.json").is_file():
        pytest.skip(f"the {product} product tree is not in this install")
    row = json.loads((folder / "subagent.json").read_text(encoding="utf-8"))
    command = row["command"].replace("{PYTHON}", sys.executable).replace("{SUBAGENT_DIR}", str(folder))
    return command_argv(command), folder


class _Child:
    """One line-framed ACP conversation with a spawned agent, with the door held open."""

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]) -> None:
        self._proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._watchdog = threading.Timer(_HANDSHAKE_TIMEOUT_S, self._proc.kill)
        self._watchdog.daemon = True
        self._watchdog.start()

    def _send(self, frame: dict[str, Any]) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(frame) + "\n")
        self._proc.stdin.flush()

    def _next(self) -> dict[str, Any]:
        assert self._proc.stdout is not None
        line = self._proc.stdout.readline()
        assert line, f"the agent closed its stdout before answering: {self._stderr()}"
        return json.loads(line)

    def answer(self, request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """The response with this id, skipping the notifications a method emits on the way."""
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        for _ in range(200):
            frame = self._next()
            if frame.get("id") == request_id and "method" not in frame:
                return frame
        raise AssertionError(f"no answer to {method} within 200 frames")

    def _stderr(self) -> str:
        self.close()
        try:
            assert self._proc.stderr is not None
            return self._proc.stderr.read()[-4000:]
        except OSError:
            return ""

    def close(self) -> None:
        self._watchdog.cancel()
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=30)


def test_the_builtin_launcher_reports_the_workspace_its_child_gates_on(tmp_path, monkeypatch):
    """Reproduced at the head before the fix: this host's engine home sits outside
    the caller's ``$HOME``, the host's config accepts ``$HOME``, and the dispatch
    left the session there -- while the launcher's child refused it with the
    original ``-32602 cwd is not usable``.

    Here the child is the real one. It reports the workspace it gates on, the
    dispatch moves the session from that answer, and the same process that
    refused ``$HOME`` accepts the lane.
    """
    from raven.config.loader import load_config

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    host_engine = tmp_path / "srv" / "host-engine"
    host_engine.mkdir(parents=True)
    (data_root / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(host_engine)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    monkeypatch.setenv("CODE_API_KEY", "synthetic-own-key")
    point_home(monkeypatch, home)

    assert validate_override(home, load_config().workspace_path) == home, "the host's gate accepts $HOME"

    argv, folder = _row()
    child_env = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    child_env["PYTHONPATH"] = str(Path(raven.__file__).resolve().parent.parent)
    child = _Child(argv, folder, child_env)
    try:
        handshake = child.answer(1, "initialize", {"protocolVersion": 1})
        workspace = handshake["result"]["_meta"]["raven.workspace"]
        assert Path(workspace).name == "acp", "the launcher's rendered engine home, not the host's workspace"
        with pytest.raises(ValueError, match="must not contain the agent home"):
            validate_override(home, Path(workspace))

        refused = child.answer(2, "session/new", {"cwd": str(home), "mcpServers": []})
        assert refused["error"]["code"] == -32602, "the child refuses the caller's directory"

        lane = _reachable_session_cwd(
            home,
            "Raven-Code",
            handshake["result"],
            session_key="default",
            handle="t1",
            env={"RAVEN_HOME": str(data_root)},
            command=" ".join(argv),
        )
        assert Path(lane).parent == data_root / "tmp" / "subagents"

        opened = child.answer(3, "session/new", {"cwd": lane, "mcpServers": []})
        assert "result" in opened and opened["result"]["sessionId"], opened
    finally:
        child.close()
