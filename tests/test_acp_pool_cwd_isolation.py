"""ACP pool isolates connections per workspace (cwd) without killing active sibling sessions."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from loguru import logger

from raven.acp_client.pool import (
    AcpConnectionPool,
    AcpPoolFullError,
    _Connection,
    _cwd_key,
    _SessionElicitors,
    _SessionRouter,
    launch_key,
)
from raven.utils.commands import command_quote
from tests.test_acp_client_resume import _Pipe

_STUB = Path(__file__).with_name("acp_stub_server.py")


class _InitPipe(_Pipe):
    """Pipe endpoint that immediately answers ``initialize`` requests."""

    async def write(self, data: bytes) -> None:
        await super().write(data)
        frame = self.written[-1]
        if frame.get("method") == "initialize" and "id" in frame:
            self.says({"jsonrpc": "2.0", "id": frame["id"], "result": {"protocolVersion": 1}})


def _command() -> str:
    return f"{command_quote(sys.executable)} {command_quote(str(_STUB))}"


async def test_concurrent_acquires_with_different_cwds_keep_both_sessions_alive(tmp_path: Path) -> None:
    """Two workspaces acquiring the same unpinned ACP agent concurrently must get
    independent pooled clients without killing workspace A's active session.
    """
    workspace_a = tmp_path / "workspace_a"
    workspace_b = tmp_path / "workspace_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}

    messages: list[str] = []
    sink_id = logger.add(lambda msg: messages.append(str(msg)), level="INFO")
    try:
        conn_a = await pool.acquire(name="claude", command=command, cwd=str(workspace_a), env=env)
        session_a = await conn_a.client.request("session/new", {"cwd": str(workspace_a), "mcpServers": []})
        assert session_a.get("sessionId")

        # Simulate workspace A actively holding its session lock (turn in flight)
        # while workspace B acquires the same agent.
        async with conn_a.session_lock(session_a["sessionId"]):
            conn_b = await pool.acquire(name="claude", command=command, cwd=str(workspace_b), env=env)
            assert conn_b is not conn_a
            assert conn_a.alive, "workspace B acquire killed workspace A's active connection"
            assert conn_b.alive
            assert conn_a.client.session_identity != conn_b.client.session_identity

            # Both connections can still serve prompts concurrently.
            prompt_a, session_b = await asyncio.gather(
                conn_a.client.request(
                    "session/prompt",
                    {"sessionId": session_a["sessionId"], "prompt": [{"type": "text", "text": "ping-a"}]},
                ),
                conn_b.client.request("session/new", {"cwd": str(workspace_b), "mcpServers": []}),
            )
            assert prompt_a.get("stopReason") == "end_turn"
            assert session_b.get("sessionId")

        assert len(pool.connections("claude")) == 2
        assert not any("launch config changed" in m for m in messages), messages
    finally:
        logger.remove(sink_id)
        await pool.close_all()


async def test_same_agent_and_same_cwd_reuses_pooled_client(tmp_path: Path) -> None:
    """Same agent and equivalent normalized cwd reuse the pooled connection."""
    workspace = tmp_path / "workspace_same"
    workspace.mkdir()
    alt_spelling = str(workspace) + os.sep
    if os.name == "nt":
        alt_spelling = alt_spelling.replace("\\", "/")

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}
    try:
        first = await pool.acquire(name="codex", command=command, cwd=str(workspace), env=env)
        second = await pool.acquire(name="codex", command=command, cwd=alt_spelling, env=env)
        assert second is first
        assert len(pool.connections("codex")) == 1
    finally:
        await pool.close_all()


async def test_config_change_retires_stale_slots_across_workspaces(tmp_path: Path) -> None:
    """Changing command, env, or machine logs 'launch config changed, relaunching'
    and closes stale slots across every workspace.
    """
    workspace_a = tmp_path / "ws_a"
    workspace_b = tmp_path / "ws_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()

    messages: list[str] = []
    sink_id = logger.add(lambda msg: messages.append(str(msg)), level="INFO")
    try:
        conn_a = await pool.acquire(
            name="agent", command=command, cwd=str(workspace_a), env={"ACP_STUB_MODE": "ok", "K": "1"}
        )
        conn_b = await pool.acquire(
            name="agent", command=command, cwd=str(workspace_b), env={"ACP_STUB_MODE": "ok", "K": "1"}
        )
        assert len(pool.connections("agent")) == 2

        # Env change retires both workspace slots.
        conn_a2 = await pool.acquire(
            name="agent", command=command, cwd=str(workspace_a), env={"ACP_STUB_MODE": "ok", "K": "2"}
        )
        assert not conn_a.alive and not conn_b.alive
        assert conn_a2.alive and conn_a2 is not conn_a
        assert len(pool.connections("agent")) == 1
        assert any("launch config changed, relaunching" in m for m in messages), messages

        # Command change retires existing slot.
        messages.clear()
        conn_b2 = await pool.acquire(
            name="agent",
            command=f"{command} ",
            cwd=str(workspace_b),
            env={"ACP_STUB_MODE": "ok", "K": "2"},
        )
        assert not conn_a2.alive
        assert conn_b2.alive
        assert len(pool.connections("agent")) == 1
        assert any("launch config changed, relaunching" in m for m in messages), messages

        # Machine change retires the live local slot and replaces it on the remote machine.
        messages.clear()
        remote_pipe = _InitPipe()

        async def _remote_launcher() -> _InitPipe:
            return remote_pipe

        conn_remote = await pool.acquire(
            name="agent",
            command=f"{command} ",
            cwd="/srv/app",
            cwd_pinned=True,
            env={"ACP_STUB_MODE": "ok", "K": "2"},
            machine="box",
            launcher=_remote_launcher,
        )
        assert not conn_b2.alive
        assert conn_remote.alive
        assert conn_remote.client.endpoint is remote_pipe
        assert len(pool.connections("agent")) == 1
        assert any("launch config changed, relaunching" in m for m in messages), messages
    finally:
        logger.remove(sink_id)
        await pool.close_all()


async def test_pinned_cwd_edit_evicts_old_workspace_process(tmp_path: Path) -> None:
    """Editing an operator-pinned cwd (cwd_pinned=True) retires the old workspace's live process."""
    workspace_a = tmp_path / "pinned_a"
    workspace_b = tmp_path / "pinned_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}

    messages: list[str] = []
    sink_id = logger.add(lambda msg: messages.append(str(msg)), level="INFO")
    try:
        conn_a = await pool.acquire(
            name="pinned-agent",
            command=command,
            cwd=str(workspace_a),
            cwd_pinned=True,
            env=env,
        )
        assert conn_a.alive
        conn_b = await pool.acquire(
            name="pinned-agent",
            command=command,
            cwd=str(workspace_b),
            cwd_pinned=True,
            env=env,
        )
        assert conn_b is not conn_a
        assert not conn_a.alive, "editing pinned cwd must evict the old pinned process"
        assert conn_b.alive
        assert len(pool.connections("pinned-agent")) == 1
        assert any("launch config changed, relaunching" in m for m in messages), messages
    finally:
        logger.remove(sink_id)
        await pool.close_all()


async def test_close_idle_preserves_busy_workspace_while_reaping_idle_sibling(tmp_path: Path) -> None:
    """close_idle(0.0) reaps only the idle workspace slot while a busy sibling holds a session."""
    workspace_a = tmp_path / "busy_a"
    workspace_b = tmp_path / "idle_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}
    try:
        conn_a = await pool.acquire(name="mixed-agent", command=command, cwd=str(workspace_a), env=env)
        conn_b = await pool.acquire(name="mixed-agent", command=command, cwd=str(workspace_b), env=env)
        assert len(pool.connections("mixed-agent")) == 2

        async with conn_a.session_lock("s-busy"):
            assert conn_a.holds_a_session()
            assert not conn_b.holds_a_session()
            closed = await pool.close_idle(0.0)

        assert closed == ["mixed-agent"]
        assert conn_a.alive, "busy workspace slot must stay alive across close_idle"
        assert not conn_b.alive, "idle sibling workspace slot must be reaped"
        assert pool.connections("mixed-agent") == [conn_a]
    finally:
        await pool.close_all()


async def test_idle_reaper_and_close_all_cleanly_close_multi_workspace_slots(tmp_path: Path) -> None:
    """Idle close and close_all handle multiple workspace slots for one agent cleanly."""
    workspace_a = tmp_path / "idle_a"
    workspace_b = tmp_path / "idle_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}

    # 1) close_idle closes every idle workspace slot and cleans up _connections.
    conn_a = await pool.acquire(name="idle-agent", command=command, cwd=str(workspace_a), env=env)
    conn_b = await pool.acquire(name="idle-agent", command=command, cwd=str(workspace_b), env=env)
    assert len(pool.connections("idle-agent")) == 2
    closed = await pool.close_idle(0.0)
    assert closed == ["idle-agent", "idle-agent"]
    assert not conn_a.alive and not conn_b.alive
    assert pool.connections("idle-agent") == []
    assert pool._connections == {}

    # 2) close_all closes every workspace slot concurrently.
    conn_c = await pool.acquire(name="close-agent", command=command, cwd=str(workspace_a), env=env)
    conn_d = await pool.acquire(name="close-agent", command=command, cwd=str(workspace_b), env=env)
    assert len(pool.connections("close-agent")) == 2
    await pool.close_all()
    assert not conn_c.alive and not conn_d.alive
    assert pool.connections("close-agent") == []
    assert pool._connections == {}


def test_cwd_key_normalization_local_vs_remote() -> None:
    """Local cwds normalize relative/separator/case forms; remote POSIX cwds normalize slashes and preserve case."""
    assert _cwd_key(None) == ""
    assert _cwd_key("") == ""
    assert _cwd_key("   ") == ""
    assert _cwd_key("   ", machine="box") == ""
    assert _cwd_key("/remote/Path/", machine="box") == "/remote/Path"
    assert _cwd_key("/remote/Path//sub/", machine="box") == "/remote/Path/sub"
    assert _cwd_key("/remote/path/", machine="box") == "/remote/path"
    assert _cwd_key("/remote/Path", machine="box") != _cwd_key("/remote/path", machine="box")
    assert _cwd_key(".") == _cwd_key(str(Path.cwd()))
    assert launch_key(command="a", cwd="   ", env=None) == launch_key(command="a", cwd=None, env=None)
    if os.name == "nt":
        assert _cwd_key(r"C:\Repo\Sub\\") == _cwd_key("c:/repo/sub")
    else:
        assert _cwd_key("/tmp/a/b/") == _cwd_key("/tmp/a//b")


async def test_two_workspace_processes_can_both_number_a_session_1(tmp_path: Path) -> None:
    """An agent numbers its sessions per process, so the same id is not a global key.

    This is why ``session/delete`` cannot route on the id alone: these two
    connections are different processes, both holding ``stub-session-1``.
    """
    workspace_a = tmp_path / "same_id_a"
    workspace_b = tmp_path / "same_id_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}
    try:
        conn_a = await pool.acquire(name="claude", command=command, cwd=str(workspace_a), env=env)
        conn_b = await pool.acquire(name="claude", command=command, cwd=str(workspace_b), env=env)
        session_a = await conn_a.client.request("session/new", {"cwd": str(workspace_a), "mcpServers": []})
        session_b = await conn_b.client.request("session/new", {"cwd": str(workspace_b), "mcpServers": []})

        assert conn_a.client.session_identity != conn_b.client.session_identity
        assert session_a["sessionId"] == session_b["sessionId"] == "stub-session-1"
    finally:
        await pool.close_all()


async def test_the_slot_cap_evicts_the_least_recently_used_idle_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long-lived host cannot keep one process per workspace forever."""
    from raven.acp_client.pool import AcpConnectionPool

    monkeypatch.setattr(AcpConnectionPool, "_slot_cap", staticmethod(lambda: 2))
    workspaces = [tmp_path / f"cap_{name}" for name in "abc"]
    for workspace in workspaces:
        workspace.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}
    try:
        conn_a = await pool.acquire(name="cap-agent", command=command, cwd=str(workspaces[0]), env=env)
        conn_b = await pool.acquire(name="cap-agent", command=command, cwd=str(workspaces[1]), env=env)
        assert len(pool.connections("cap-agent")) == 2

        leased = await pool.acquire(name="cap-agent", command=command, cwd=str(workspaces[0]), env=env)
        assert leased is conn_a
        conn_c = await pool.acquire(name="cap-agent", command=command, cwd=str(workspaces[2]), env=env)

        assert not conn_b.alive, "the least recently used idle workspace was not the one evicted"
        assert conn_a.alive and conn_c.alive
        assert len(pool.connections("cap-agent")) == 2
    finally:
        await pool.close_all()


async def test_the_slot_cap_refuses_instead_of_ending_a_busy_workspace_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the cap with every slot busy, a new workspace fails rather than cancelling a turn."""
    from raven.acp_client.pool import AcpConnectionPool, AcpPoolFullError

    monkeypatch.setattr(AcpConnectionPool, "_slot_cap", staticmethod(lambda: 1))
    workspace_a = tmp_path / "busy_cap_a"
    workspace_b = tmp_path / "busy_cap_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {"ACP_STUB_MODE": "ok"}
    try:
        conn_a = await pool.acquire(name="busy-cap-agent", command=command, cwd=str(workspace_a), env=env)
        async with conn_a.session_lock("s-busy"):
            with pytest.raises(AcpPoolFullError):
                await pool.acquire(name="busy-cap-agent", command=command, cwd=str(workspace_b), env=env)

        assert conn_a.alive, "the busy workspace's process must not be closed to make room"
        assert len(pool.connections("busy-cap-agent")) == 1
    finally:
        await pool.close_all()


async def test_the_slot_cap_keeps_an_idle_workspace_that_holds_resident_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An armed wake or a running plugin service is work nobody is asking for yet.

    ``close_idle`` already refuses to close it; the cap must not end it either,
    so a newcomer is refused while the only evictable slot holds resident work.
    """
    from raven.acp_client.pool import AcpConnectionPool, AcpPoolFullError

    monkeypatch.setattr(AcpConnectionPool, "_slot_cap", staticmethod(lambda: 1))
    workspace_a = tmp_path / "resident_cap_a"
    workspace_b = tmp_path / "resident_cap_b"
    workspace_a.mkdir()
    workspace_b.mkdir()

    pool = AcpConnectionPool()
    command = _command()
    env = {
        "ACP_STUB_MODE": "resident",
        "ACP_STUB_WAKE_S": "60",
        "ACP_STUB_WAKE_MARK": str(tmp_path / "wake-fired"),
    }
    try:
        conn_a = await pool.acquire(name="resident-cap-agent", command=command, cwd=str(workspace_a), env=env)
        opened = await conn_a.client.request("session/new", {"cwd": str(workspace_a), "mcpServers": []})
        await conn_a.client.request(
            "session/prompt",
            {"sessionId": opened["sessionId"], "prompt": [{"type": "text", "text": "arm the wake"}]},
        )
        assert not conn_a.holds_a_session(), "the turn ended, so only resident work protects this slot"

        with pytest.raises(AcpPoolFullError, match="no resident work"):
            await pool.acquire(name="resident-cap-agent", command=command, cwd=str(workspace_b), env=env)

        assert conn_a.alive, "a slot holding resident work must not be closed to make room"
        assert len(pool.connections("resident-cap-agent")) == 1
    finally:
        await pool.close_all()


async def test_the_slot_cap_rechecks_a_turn_that_started_during_a_slow_resident_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that starts while resident work is being asked for still owns the slot."""

    class _SlowResidentClient:
        name = "slow-resident"
        alive = True
        busy = False
        prompting = False

        def __init__(self) -> None:
            self.asked = asyncio.Event()
            self.answer = asyncio.Event()

        async def request(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> Any:
            assert method == "_raven/residentWork"
            self.asked.set()
            await self.answer.wait()
            return {"resident": False}

        async def close(self) -> None:
            self.alive = False

    monkeypatch.setattr(AcpConnectionPool, "_slot_cap", staticmethod(lambda: 1))
    pool = AcpConnectionPool()
    loop = asyncio.get_running_loop()
    client = _SlowResidentClient()
    connection = _Connection(
        client,  # type: ignore[arg-type]
        _SessionRouter("cap-agent"),
        _SessionElicitors("cap-agent"),
        initialize={
            "agentCapabilities": {
                "loadSession": True,
                "_meta": {"raven.residentWork": True},
            }
        },
    )
    pool._connections["cap-agent"] = {("{}", "/workspace", "loop"): connection}

    evicting = asyncio.create_task(pool._evict_for_launch("cap-agent", loop, 1))
    try:
        await asyncio.wait_for(client.asked.wait(), timeout=1)

        lock = connection.session_lock("s1")
        async with lock:
            client.answer.set()
            with pytest.raises(AcpPoolFullError):
                await evicting

        assert connection.alive, "the slot cap closed a turn that started while resident work was asked for"
        assert pool.connections("cap-agent") == [connection]
    finally:
        client.answer.set()
        if not evicting.done():
            evicting.cancel()
            await asyncio.gather(evicting, return_exceptions=True)
        await pool.close_all()


def test_cwd_key_keeps_a_parent_segment_instead_of_folding_it(tmp_path: Path) -> None:
    """`<root>/link/../x` and `<root>/x` can name different physical directories.

    Folding the parent lexically put both in one pool slot, so one workspace's
    launch could evict the other's turn. Keeping the spelling over-opens a slot
    in the harmless direction instead.
    """
    root = tmp_path / "root"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    try:
        (root / "link").symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")

    via_link = str(root / "link" / ".." / "x")
    direct = str(root / "x")

    assert _cwd_key(via_link) != _cwd_key(direct)
    assert _cwd_key(via_link) == os.path.normcase(via_link)
    assert _cwd_key("a/../b") == os.path.normcase(os.path.join(os.getcwd(), "a/../b"))
    assert _cwd_key("/srv/a/../app", machine="box") == "/srv/a/../app"
    assert _cwd_key("/srv/a/../app/", machine="box") == "/srv/a/../app"
    assert _cwd_key("/srv/a/../app", machine="box") != _cwd_key("/srv/app", machine="box")


def test_cwd_key_rejects_bytes_and_keeps_documented_over_open_spellings() -> None:
    """A bytes cwd raises on both rules; a leading // and a Windows node's backslashes over-open."""
    with pytest.raises(TypeError):
        _cwd_key(b"/tmp/x")
    with pytest.raises(TypeError):
        _cwd_key(b"/tmp/x", machine="box")
    assert _cwd_key(PurePosixPath("/srv/app"), machine="box") == "/srv/app"
    assert _cwd_key("//srv/app", machine="box") != _cwd_key("/srv/app", machine="box")
    assert _cwd_key(r"C:\repo", machine="box") != _cwd_key("C:/repo", machine="box")
    if os.name != "nt":
        assert _cwd_key("//tmp/x") != _cwd_key("/tmp/x")


async def test_private_model_launch_overlays_do_not_enter_session_identity_or_retire_siblings(tmp_path):
    pool = AcpConnectionPool()
    command = _command()
    try:
        first = await pool.acquire(
            name="routed",
            command=command,
            cwd=str(tmp_path),
            binding={"RAVEN_CONNECTOR_MODEL_BINDING": "opaque-one"},
            launch_env={"RAVEN_CONNECTOR_API_KEY": "synthetic-first-credential", "ACP_STUB_MODE": "ok"},
        )
        second = await pool.acquire(
            name="routed",
            command=command,
            cwd=str(tmp_path),
            binding={"RAVEN_CONNECTOR_MODEL_BINDING": "opaque-two"},
            launch_command=command + " --private-model-option",
            launch_env={"RAVEN_CONNECTOR_API_KEY": "synthetic-second-credential", "ACP_STUB_MODE": "ok"},
        )
        assert first is not second
        assert first.alive and second.alive
        assert "synthetic-first-credential" not in repr(first.client.session_identity)
        assert "synthetic-second-credential" not in repr(second.client.session_identity)
        assert len(pool.connections("routed")) == 2
    finally:
        await pool.close_all()
