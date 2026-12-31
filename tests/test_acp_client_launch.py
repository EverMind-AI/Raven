"""AcpClient.launch: a command line is split the way this host reads one; an argv is taken as it is."""

from __future__ import annotations

import os
import sys

import pytest

from raven.acp_client import client as acp_client
from raven.agent.subagent.backends import env as backends_env


async def test_windows_environment_merge_keeps_the_last_override_in_the_real_child(monkeypatch):
    import asyncio

    base = {**os.environ, "OPENAI_API_KEY": "synthetic-host-key"}
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: base)
    monkeypatch.setattr(backends_env, "_on_windows", lambda: True)
    monkeypatch.setattr(backends_env, "resolve_program", lambda argv, env, **kw: argv)
    seen = asyncio.Event()
    values = []

    async def notify(method, params):
        if method == "review/environment":
            values.append(params)
            seen.set()

    script = (
        "import json,os,sys; "
        "print(json.dumps({'jsonrpc':'2.0','method':'review/environment','params':"
        "{'key':os.environ.get('OPENAI_API_KEY'),'lower': 'openai_api_key' in dict(os.environ)}}),flush=True); "
        "sys.stdin.read()"
    )
    client = await acp_client.AcpClient.launch(
        name="environment-merge",
        command=[sys.executable, "-c", script],
        env={"openai_api_key": "synthetic-row-key", "OPENAI_API_KEY": "synthetic-selected-key"},
        on_notification=notify,
    )
    try:
        await asyncio.wait_for(seen.wait(), 5)
        assert values == [{"key": "synthetic-selected-key", "lower": False}]
    finally:
        await client.close()


async def test_an_argv_is_started_as_it_is_and_no_host_grammar_reads_it_again(monkeypatch):
    monkeypatch.setattr(acp_client, "command_argv", lambda command: pytest.fail("an argv is not split again"))
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    started: list[list[str]] = []

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.append(list(argv))
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    # The last word is a command for another machine's shell: one word here, whatever this host would make of it.
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()", "--", "exec /bin/sh -c 'echo; node --attach'"]

    client = await acp_client.AcpClient.launch(name="argv", command=argv, env={})
    try:
        assert started == [argv]
    finally:
        await client.close()


async def test_an_empty_argv_is_refused_like_an_empty_line():
    with pytest.raises(acp_client.AcpConnectionError, match="command is empty"):
        await acp_client.AcpClient.launch(name="none", command=[], env={})


async def test_an_inherited_role_name_never_reaches_the_child(monkeypatch):
    """A name exported for this shell is not the identity of a process this host
    starts. Every launched child already carries ``RAVEN_SUBAGENT=1``, so the
    capture's value would otherwise be adopted as the row it serves."""
    monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-General")
    monkeypatch.setattr(backends_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(backends_env, "_LOGIN_ENV_FAILED", True)
    started: dict[str, str] = {}

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.update(child_env)
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()"]

    client = await acp_client.AcpClient.launch(name="inherited-env", command=argv, env={})
    try:
        assert "RAVEN_SUBAGENT_NAME" not in started
    finally:
        await client.close()


async def test_a_row_s_own_role_name_still_reaches_the_child(monkeypatch):
    """A row's ``env`` is merged after the capture, so scrubbing the inherited
    name must not touch the one the row names for itself."""
    monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-General")
    monkeypatch.setattr(backends_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(backends_env, "_LOGIN_ENV_FAILED", True)
    started: dict[str, str] = {}

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.update(child_env)
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()"]

    client = await acp_client.AcpClient.launch(name="row-env", command=argv, env={"RAVEN_SUBAGENT_NAME": "raven"})
    try:
        assert started["RAVEN_SUBAGENT_NAME"] == "raven"
    finally:
        await client.close()


async def test_private_launch_redacts_diagnostics_before_journaling_and_clipping(monkeypatch):
    from unittest.mock import Mock

    from raven.acp_client.protocol import AcpRemoteError, reason_of

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    journal = Mock()
    env = {"RAVEN_CONNECTOR_API_KEY": "private-credential", "RAVEN_CONNECTOR_HEADER_0": "private-header"}
    script = """
import json, os, sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
for line in sys.stdin:
    req = json.loads(line)
    print("x"*495 + key, file=sys.stderr, flush=True)
    print("malformed " + header, flush=True)
    error = {"code": -32000, "message": "invalid key " + key, "data": {"details": header, "items": [key]}}
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "error": error}), flush=True)
"""
    client = await acp_client.AcpClient.launch(
        name="private", command=[sys.executable, "-c", script], env=env, journal=journal
    )
    try:
        with pytest.raises(AcpRemoteError) as raised:
            await client.request("session/new", {}, timeout=5)
        assert reason_of(raised.value) == "invalid key <redacted>"
        assert raised.value.data["items"] == ["<redacted>"]
    finally:
        await client.close()
    assert client.stderr_tail().endswith("<reda")
    assert "private-" not in repr(journal.note.call_args_list)


async def test_private_probe_does_not_persist_credentials(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from raven.acp_client.capabilities import default_snapshot_path
    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent.probe import record_capabilities
    from tests.test_subagent_model_reuse import configured

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: tmp_path / "config.json")
    row, host, ref = configured("codex", "responses")
    row.raven_model = ref
    host.providers.custom.extra_headers = {"X-Example": "private-header"}
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)

    async def launch(**kwargs):
        env = kwargs["env"]
        client = AsyncMock()
        client.request.side_effect = [
            {"protocolVersion": 1, "agentInfo": {"name": "codex", "version": "2.14.1"}},
            AcpRemoteError(
                "session/new",
                -1,
                "Invalid API key: " + env["RAVEN_CONNECTOR_API_KEY"],
                data={"details": "Header: " + env["RAVEN_CONNECTOR_HEADER_0"]},
            ),
        ]
        return client

    monkeypatch.setattr(acp_client.AcpClient, "launch", launch)
    snapshot = await record_capabilities(row)
    assert "Invalid API key: <redacted>: Header: <redacted>" in snapshot.detail
    persisted = default_snapshot_path().read_text()
    assert "private-header" not in persisted and "synthetic-private-credential" not in persisted
