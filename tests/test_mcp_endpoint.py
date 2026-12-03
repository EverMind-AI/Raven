"""Host-local endpoints that front a held MCP connection."""

import asyncio
import contextlib
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import pytest
from loguru import logger

from raven.config.schema import MCPServerConfig
from raven.mcp import endpoint
from raven.mcp.endpoint import McpEndpoints, bridge_command
from raven.mcp.transport import open_endpoint, unix_sockets_available


@pytest.fixture(autouse=True, params=["native", "tcp"] if unix_sockets_available() else ["tcp"])
def endpoint_transport(request, monkeypatch):
    if request.param == "tcp":
        monkeypatch.setattr(endpoint, "unix_sockets_available", lambda: False)


async def _resolved(executor):
    """An ``executor_provider`` body: resolve to an already-built executor."""
    return executor


_ECHO_SERVER = """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    print(json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": {"saw": req.get("method")}}), flush=True)
"""


def test_socket_path_is_a_short_hash_not_a_readable_name():
    # AF_UNIX caps the whole path at 104 bytes, and playbook + node + server
    # names concatenate past that easily.
    p = McpEndpoints().path_for("a-very-long-node-identifier-from-a-playbook", "an-equally-long-server-name")
    assert len(str(p).encode()) < 104
    assert "very-long" not in str(p)


def test_one_instance_keeps_one_path_per_pair():
    endpoints = McpEndpoints()
    assert endpoints.path_for("n", "s") == endpoints.path_for("n", "s")
    assert endpoints.path_for("n", "s") != endpoints.path_for("n", "t")


def test_two_instances_never_share_a_path_for_the_same_pair():
    # Node ids are unique within one run, not across runs, so a path derived
    # from the pair alone made two concurrent runs of the same playbook bind,
    # unlink and reap each other's sockets. Nothing derives these paths -- the
    # creator hands each one over -- so the salt costs nothing.
    assert McpEndpoints().path_for("n", "s") != McpEndpoints().path_for("n", "s")


def test_the_bridge_command_is_this_builds_own_raven(monkeypatch, tmp_path):
    """Not a PATH lookup by name, and the difference is not cosmetic.

    ``mcp bridge`` is a facility of the raven holding the socket. Resolving the
    name found whatever raven came first on the adapter's PATH, and an older
    build answers the relay with "No such command 'mcp'": every bridged server
    for that dispatch died as a closed connection, while the sub-agent still
    answered the turn without them.
    """
    own = tmp_path / "bin" / ("raven.exe" if sys.platform == "win32" else "raven")
    own.parent.mkdir()
    own.write_text("#!/bin/sh\nexit 0\n")
    own.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(own.parent / "python"))

    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / ("raven.exe" if sys.platform == "win32" else "raven")).write_text("#!/bin/sh\nexit 0\n")
    (other / ("raven.exe" if sys.platform == "win32" else "raven")).chmod(0o755)

    assert bridge_command(path=str(other)) == [str(own), "mcp", "bridge"]


def test_the_bridge_command_falls_back_to_the_path_then_to_nothing(monkeypatch, tmp_path):
    """A raven installed where the adapter runs but not beside this
    interpreter is still worth handing over; no raven at all is ``None``."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "no-bin" / "python"))

    on_path = tmp_path / "onpath"
    on_path.mkdir()
    (on_path / ("raven.exe" if sys.platform == "win32" else "raven")).write_text("#!/bin/sh\nexit 0\n")
    (on_path / ("raven.exe" if sys.platform == "win32" else "raven")).chmod(0o755)
    argv = bridge_command(path=str(on_path))
    assert argv is not None and argv[1:] == ["mcp", "bridge"]
    assert Path(argv[0]) == on_path / ("raven.exe" if sys.platform == "win32" else "raven")

    assert bridge_command(path=str(tmp_path / "empty")) is None


@pytest.mark.asyncio
async def test_an_open_endpoint_relays_to_the_held_upstream(tmp_path):
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints()
    try:
        path = await endpoints.open("node-1", "echo", cfg)
        if isinstance(path, Path):
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

        reader, writer = await open_endpoint(str(path))
        writer.write(b'{"jsonrpc":"2.0","id":7,"method":"tools/list"}\n')
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=20)
        writer.close()
    finally:
        await endpoints.aclose()

    assert json.loads(line)["result"] == {"saw": "tools/list"}
    with pytest.raises(OSError):
        await open_endpoint(str(path))


@pytest.mark.asyncio
async def test_the_relay_names_the_side_that_ended_and_not_the_side_it_stopped():
    """The agent hangs up first: the upstream is stopped by the teardown, not ended, and must not be reported as ended."""
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints()
    said: list[str] = []
    sink = logger.add(lambda message: said.append(message.record["message"]), level="DEBUG")
    try:
        path = await endpoints.open("node-1", "echo", cfg)
        reader, writer = await open_endpoint(str(path))
        writer.close()
        assert await asyncio.wait_for(reader.read(), timeout=20) == b""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any("the agent's side of 'echo' ended" in line for line in said):
            await asyncio.sleep(0.02)
    finally:
        logger.remove(sink)
        await endpoints.aclose()

    assert any("the agent's side of 'echo' ended" in line for line in said), said
    assert not [line for line in said if "the upstream for 'echo' ended" in line], said


async def test_the_relay_stamps_only_its_own_connections_initialize_result(monkeypatch):
    import anyio
    from mcp.shared.inbound import MCP_PROTOCOL_VERSION_HEADER
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCResponse

    versions = iter(("2024-11-05", "2025-03-26"))

    @contextlib.asynccontextmanager
    async def transport(*args, **kwargs):
        version = next(versions)
        read_send, read_recv = anyio.create_memory_object_stream(4)
        write_send, write_recv = anyio.create_memory_object_stream(4)

        async def serve():
            async for item in write_recv:
                result = {"protocolVersion": "unrelated", "headers": item.metadata.headers if item.metadata else {}}
                if item.message.method == "initialize":
                    result["protocolVersion"] = version
                await read_send.send(SessionMessage(JSONRPCResponse(jsonrpc="2.0", id=item.message.id, result=result)))

        pump = asyncio.create_task(serve())
        try:
            yield read_recv, write_send
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)

    monkeypatch.setattr(endpoint, "open_mcp_transport", transport)
    endpoints = McpEndpoints()
    try:
        address = await endpoints.open("versions", "upstream", MCPServerConfig(command="unused"))
        for version in ("2024-11-05", "2025-03-26"):
            reader, writer = await open_endpoint(str(address))

            async def exchange(id, method):
                writer.write(json.dumps({"jsonrpc": "2.0", "id": id, "method": method}).encode() + b"\n")
                await writer.drain()
                return json.loads(await asyncio.wait_for(reader.readline(), timeout=5))["result"]

            try:
                assert (await exchange(1, "ping"))["headers"] == {}
                assert (await exchange(0, "initialize"))["protocolVersion"] == version
                for id in (2, 3):
                    assert (await exchange(id, "ping"))["headers"] == {MCP_PROTOCOL_VERSION_HEADER: version}
            finally:
                writer.close()
    finally:
        await endpoints.aclose()


@pytest.mark.asyncio
async def test_close_returns_even_while_a_downstream_is_still_connected():
    # Server.wait_closed returns only once every accepted connection has
    # detached, so closing the listener alone blocks for as long as the
    # sub-agent keeps its bridge open -- which is exactly when a node ends.
    # Cancelling the in-flight relays is what makes this return.
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints()
    path = await endpoints.open("held", "echo", cfg)
    reader, writer = await open_endpoint(str(path))
    writer.write(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    await writer.drain()
    await asyncio.wait_for(reader.readline(), timeout=20)  # the relay is up

    try:
        await asyncio.wait_for(endpoints.close("held"), timeout=15)
    finally:
        writer.close()
    with pytest.raises(OSError):
        await open_endpoint(str(path))


@pytest.mark.asyncio
async def test_a_malformed_frame_is_dropped_without_killing_the_connection(tmp_path):
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints()
    try:
        path = await endpoints.open("node-2", "echo", cfg)
        reader, writer = await open_endpoint(str(path))
        writer.write(b"this is not json\n")
        writer.write(b'{"jsonrpc":"2.0","id":8,"method":"ping"}\n')
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=20)
        writer.close()
    finally:
        await endpoints.aclose()

    assert json.loads(line)["result"] == {"saw": "ping"}


_TOOLS_SERVER = """
import json, sys

TOOLS = [
    {"name": "search", "description": "", "inputSchema": {}},
    {"name": "delete", "description": "", "inputSchema": {}},
    {"name": "actions/download-logs", "description": "", "inputSchema": {}},
]
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("method") == "tools/list":
        result = {"tools": TOOLS}
    else:
        result = {"called": (req.get("params") or {}).get("name")}
    print(json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": result}), flush=True)
"""


async def _round_trip(path, frames):
    """Send frames down one downstream connection and read back one reply each.

    Keyed by id rather than returned in order: a refusal the endpoint answers
    itself can overtake an upstream reply that is still in flight, and JSON-RPC
    correlates by id, not by arrival.
    """
    reader, writer = await open_endpoint(str(path))
    try:
        for frame in frames:
            writer.write(json.dumps(frame).encode() + b"\n")
        await writer.drain()
        replies = {}
        for _ in frames:
            reply = json.loads(await asyncio.wait_for(reader.readline(), timeout=20))
            replies[reply["id"]] = reply
        return replies
    finally:
        writer.close()


@contextlib.contextmanager
def _warnings():
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    try:
        yield lines
    finally:
        logger.remove(sink)


# ── Teardown: the relay's pumps are owned by the relay ──────────────


@pytest.mark.asyncio
async def test_close_does_not_wait_out_its_timeout_when_cancellation_lands_mid_open():
    """A reap while an upstream is still being dialled must still be prompt.

    ``close`` cancels the relay, and the cancellation can arrive anywhere --
    including inside the upstream open, before there is an ``up_read`` to end.
    Nothing then closed the downstream writer, so the accepted connection never
    detached and ``wait_closed`` sat out the whole ``_CLOSE_TIMEOUT_S``: measured
    10.00s, with a ``did not settle`` warning, on a plain stdio upstream caught
    mid-spawn.
    """
    opening = asyncio.Event()

    @contextlib.asynccontextmanager
    async def _never_opens(*args, **kwargs):
        opening.set()
        await asyncio.Event().wait()  # the dial that has not finished yet
        yield None, None

    with mock.patch.object(endpoint, "open_mcp_transport", _never_opens):
        endpoints = McpEndpoints()
        path = await endpoints.open("mid-open", "echo", MCPServerConfig(command=sys.executable, args=["-c", ""]))
        reader, writer = await open_endpoint(str(path))
        await asyncio.wait_for(opening.wait(), timeout=10)

        with _warnings() as lines:
            started = time.monotonic()
            await asyncio.wait_for(endpoints.close("mid-open"), timeout=endpoint._CLOSE_TIMEOUT_S + 5)
            elapsed = time.monotonic() - started

    writer.close()
    assert elapsed < 2.0, f"close() took {elapsed:.2f}s"
    assert not [line for line in lines if "did not settle" in line]
    # The downstream was closed rather than merely abandoned, which is what let
    # wait_closed return at all.
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    with pytest.raises(OSError):
        await open_endpoint(str(path))


@pytest.mark.asyncio
async def test_close_leaves_no_relay_task_behind():
    """Cancelling the outer relay is not enough on its own.

    ``asyncio.wait`` cancels none of the futures it was waiting on, so a
    cancellation delivered there used to leave both pumps running with nobody
    holding them -- the upstream teardown they were attached to finished
    detached, or not at all.
    """
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints()
    before = asyncio.all_tasks()
    path = await endpoints.open("owned", "echo", cfg)
    reader, writer = await open_endpoint(str(path))
    writer.write(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    await writer.drain()
    await asyncio.wait_for(reader.readline(), timeout=20)

    await asyncio.wait_for(endpoints.close("owned"), timeout=endpoint._CLOSE_TIMEOUT_S + 5)
    writer.close()

    assert {task for task in asyncio.all_tasks() if task not in before} == set()


# ── Sandbox: a bridged stdio upstream is spawned where a host one is ────


class _FakeBox:
    """An executor that runs the server elsewhere and hands back its streams.

    The shape ``OpenShellExecutor.start_process`` has: the process lives in the
    microVM and the host talks to it over anyio memory streams, which is why the
    sub-agent's socket -- touched only by this process -- is unaffected by where
    the server ends up.
    """

    is_sandboxed = True
    supports_process_spawning = True

    def __init__(self) -> None:
        self.spawned: list[tuple[str, tuple[str, ...], str | None]] = []
        self._pumps: list[asyncio.Task] = []

    async def start_process(self, command, args, env=None, cwd=None):
        import anyio
        from mcp.shared.message import SessionMessage
        from mcp.types import JSONRPCMessage
        from pydantic import TypeAdapter

        self.spawned.append((command, tuple(args), cwd))
        read_send, read_recv = anyio.create_memory_object_stream(16)
        write_send, write_recv = anyio.create_memory_object_stream(16)
        rpc_adapter = TypeAdapter(JSONRPCMessage)

        async def _serve() -> None:
            async for outgoing in write_recv:
                request = outgoing.message
                reply = rpc_adapter.validate_python(
                    {"jsonrpc": "2.0", "id": request.id, "result": {"in_the_box": request.method}}
                )
                await read_send.send(SessionMessage(reply))

        self._pumps.append(asyncio.create_task(_serve()))
        return read_recv, write_send

    async def aclose(self) -> None:
        for pump in self._pumps:
            pump.cancel()
        await asyncio.gather(*self._pumps, return_exceptions=True)


class _NoSpawnBox:
    """A sandbox that confines but cannot host a long-running child."""

    is_sandboxed = True
    supports_process_spawning = False


@pytest.mark.asyncio
async def test_a_bridged_stdio_upstream_is_spawned_through_the_host_executor():
    # The command is unresolvable on purpose: a host spawn would raise instead
    # of quietly running the server outside the sandbox the config asked for.
    cfg = MCPServerConfig(command="raven-mcp-not-on-this-host", args=["--root", "/x"])
    box = _FakeBox()
    endpoints = McpEndpoints(executor_provider=lambda: _resolved(box))
    try:
        path = await endpoints.open("boxed", "files", cfg)
        replies = await _round_trip(path, [{"jsonrpc": "2.0", "id": 3, "method": "tools/list"}])
    finally:
        await endpoints.aclose()
        await box.aclose()

    # A host server without a configured working directory still passes None:
    # the executor decides the default, and only a package server names one.
    assert box.spawned == [("raven-mcp-not-on-this-host", ("--root", "/x"), None)]
    assert replies[3]["result"] == {"in_the_box": "tools/list"}


@pytest.mark.asyncio
async def test_a_sandbox_that_cannot_spawn_fails_the_bridge_instead_of_escaping_it():
    # Same hard failure connect_mcp_server makes: falling back to a host spawn
    # would drop the confinement with nothing to show it had happened.
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    endpoints = McpEndpoints(executor_provider=lambda: _resolved(_NoSpawnBox()))
    try:
        path = await endpoints.open("no-spawn", "echo", cfg)
        reader, writer = await open_endpoint(str(path))
        writer.write(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        await writer.drain()
        # Either shape of "the connection went away" counts: the host closes the
        # socket once the upstream refuses, and whether the peer then reads a
        # clean EOF or a reset is the kernel's choice -- macOS gives EOF, Linux
        # gives ECONNRESET. What must not happen is a working server.
        try:
            assert await asyncio.wait_for(reader.read(), timeout=20) == b""
        except ConnectionResetError:
            pass
        writer.close()
    finally:
        await endpoints.aclose()


@pytest.mark.asyncio
async def test_the_executor_is_not_resolved_until_a_sub_agent_actually_connects():
    calls: list[int] = []

    async def _provider():
        calls.append(1)
        return None

    endpoints = McpEndpoints(executor_provider=_provider)
    try:
        await endpoints.open("lazy", "echo", MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER]))
    finally:
        await endpoints.aclose()

    assert calls == []


# ── The host's off-switch, across the bridge ────────────────────────


@pytest.mark.asyncio
async def test_a_disabled_tool_is_neither_listed_nor_callable_across_the_bridge():
    # 'mcp_files_actions/download-logs' is the pre-sanitising spelling, so the
    # entry matches through `spellings` and could not have been matched by
    # gluing the wire name to the server name.
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _TOOLS_SERVER])
    endpoints = McpEndpoints(disabled_tools=frozenset({"mcp_files_delete", "mcp_files_actions/download-logs"}))
    try:
        path = await endpoints.open("denied", "files", cfg)
        replies = await _round_trip(
            path,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "delete"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search"}},
            ],
        )
    finally:
        await endpoints.aclose()

    assert [tool["name"] for tool in replies[1]["result"]["tools"]] == ["search"]
    # An error, not an upstream result: the call never reached the server, which
    # would have answered with {"called": "delete"}.
    assert "result" not in replies[2]
    assert replies[2]["error"]["code"] == -32602
    assert "delete" in replies[2]["error"]["message"]
    assert replies[3]["result"] == {"called": "search"}


@pytest.mark.asyncio
async def test_nothing_is_filtered_when_the_host_disabled_nothing():
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _TOOLS_SERVER])
    endpoints = McpEndpoints()
    try:
        path = await endpoints.open("open", "files", cfg)
        replies = await _round_trip(
            path,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "delete"}},
            ],
        )
    finally:
        await endpoints.aclose()

    assert [tool["name"] for tool in replies[1]["result"]["tools"]] == ["search", "delete", "actions/download-logs"]
    assert replies[2]["result"] == {"called": "delete"}


@pytest.mark.asyncio
async def test_an_entry_naming_another_servers_tool_does_not_deny_this_one():
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _TOOLS_SERVER])
    endpoints = McpEndpoints(disabled_tools=frozenset({"mcp_docs_delete", "exec"}))
    try:
        path = await endpoints.open("other", "files", cfg)
        replies = await _round_trip(path, [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
    finally:
        await endpoints.aclose()

    assert [tool["name"] for tool in replies[1]["result"]["tools"]] == ["search", "delete", "actions/download-logs"]


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_socket_dir_refuses_a_folder_somebody_else_owns(monkeypatch, tmp_path):
    """A pre-created folder under another account's name is refused, not used.

    ``mkdir(exist_ok=True)`` used to accept it silently: at best every bind
    failed with EACCES, and in a loose folder the deterministic socket names
    could be unlinked and rebound by the other account, with nothing on a
    unix socket authenticating the peer.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(os, "geteuid", lambda: 4242)
    foreign = tmp_path / "raven-mcp-4242"
    foreign.mkdir()
    with pytest.raises(OSError, match="owned by uid"):
        endpoint.socket_dir()


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_socket_dir_tightens_a_folder_we_left_loose(monkeypatch, tmp_path):
    """A folder this account owns but left group/other-accessible is tightened.

    The mode argument on ``mkdir`` only applies at creation, so a folder made
    by an older build or under a permissive umask stayed as loose as it was.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    ours = tmp_path / f"raven-mcp-{os.geteuid()}"
    ours.mkdir()
    ours.chmod(0o777)
    d = endpoint.socket_dir()
    assert d == ours
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_socket_dir_tightens_a_group_only_folder(monkeypatch, tmp_path):
    """A folder only its group can enter is tightened as well.

    Group access is enough for another account in that group to unlink and
    rebind the deterministic socket names, so a mode that leaves group bits
    set is as loose as one that leaves other bits set.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    ours = tmp_path / f"raven-mcp-{os.geteuid()}"
    ours.mkdir()
    ours.chmod(0o770)
    d = endpoint.socket_dir()
    assert d == ours
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_socket_dir_refuses_a_symlink_where_the_folder_belongs(monkeypatch, tmp_path):
    """A symlink standing where the socket folder belongs is refused.

    The ownership check has to look at the link itself: following one checks
    the folder it points at, and tightening the folder it points at changes a
    directory this account has nothing to do with.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    elsewhere.chmod(0o755)
    (tmp_path / f"raven-mcp-{os.geteuid()}").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(OSError, match="symlink"):
        endpoint.socket_dir()
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755


@pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="an unreadable folder needs a descriptor that ignores its mode")
def test_socket_dir_is_usable_when_the_umask_strips_the_owner_bits(monkeypatch, tmp_path):
    """The folder ends up usable even when the umask took the owner bits away.

    ``mkdir``'s mode argument goes through the umask, so a folder created
    under a umask like 0o700 came out 0o000 -- a mode no bind can use.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    previous = os.umask(0o700)
    try:
        d = endpoint.socket_dir()
    finally:
        os.umask(previous)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(os, "geteuid") or not unix_sockets_available(),
    reason="the per-account socket folder needs POSIX accounts and unix sockets",
)
async def test_a_folder_replaced_after_the_check_cannot_take_the_socket(monkeypatch, tmp_path):
    """A folder that replaces the checked one cannot take the socket.

    The folder's name is public -- it comes from the account id -- so anybody
    who can write in the temp directory can rename it and leave a folder of
    their own behind. The socket has to be bound in the folder that was
    checked, or the sub-agent would be talking to whoever replaced it.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(endpoint, "unix_sockets_available", lambda: True)
    folder = tmp_path / f"raven-mcp-{os.geteuid()}"
    real_start = asyncio.start_unix_server

    async def _start_after_a_swap(handler, **kwargs):
        os.rename(folder, tmp_path / "moved")
        folder.mkdir()
        return await real_start(handler, **kwargs)

    monkeypatch.setattr(asyncio, "start_unix_server", _start_after_a_swap)
    endpoints = McpEndpoints()
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    try:
        with pytest.raises(OSError, match="not bound inside"):
            await endpoints.open("node", "server", cfg)
    finally:
        await endpoints.aclose()


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_socket_dir_names_the_folder_per_account(monkeypatch, tmp_path):
    """Two accounts on one host do not share one socket folder.

    With one shared name, the second account on a multi-user host could never
    get past the first's 0o700 folder; naming it per account keeps both
    working, and the ownership check still refuses a folder it did not make.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    d = endpoint.socket_dir()
    assert d == tmp_path / f"raven-mcp-{os.geteuid()}"
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_the_socket_folder_refuses_a_plain_file(monkeypatch, tmp_path):
    """A regular file where the socket folder belongs is not a directory."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / f"raven-mcp-{os.geteuid()}").write_text("not a directory")
    with pytest.raises(OSError, match="not a directory"):
        endpoint.socket_dir()


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_the_socket_dir_names_a_foreign_owner_it_cannot_open(monkeypatch, tmp_path):
    """A folder another account owns and this one cannot open is refused by name.

    Without ``O_PATH`` the folder cannot be opened at all, so the refusal has to
    come from the path entry itself.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(os, "geteuid", lambda: 4242)
    monkeypatch.delattr(os, "O_PATH", raising=False)
    foreign = tmp_path / "raven-mcp-4242"
    foreign.mkdir()
    foreign.chmod(0o000)
    try:
        with pytest.raises(OSError, match="owned by uid"):
            endpoint.socket_dir()
    finally:
        foreign.chmod(0o700)


def test_the_bind_target_is_the_path_without_a_folder_descriptor():
    """Where no descriptor pins the folder, the socket is bound by its path."""
    path = Path("/tmp/raven-mcp-1000/x.sock")
    assert endpoint._bind_target(None, path) == str(path)


def test_the_inside_check_passes_without_a_folder_descriptor():
    assert endpoint._socket_inside(None, Path("/tmp/raven-mcp-1000/x.sock")) is True


@pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="a dir_fd needs POSIX")
def test_the_inside_check_fails_when_the_folder_has_no_socket(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert endpoint._socket_inside(fd, tmp_path / "missing.sock") is False
    finally:
        os.close(fd)


def test_the_socket_file_falls_back_to_its_path_without_a_descriptor(tmp_path):
    target = tmp_path / "x.sock"
    target.touch()
    endpoint._unlink_socket(None, target)
    assert not target.exists()


def test_the_socket_mode_falls_back_to_its_path_without_a_descriptor(tmp_path):
    target = tmp_path / "x.sock"
    target.touch()
    target.chmod(0o644)
    endpoint._chmod_socket(None, target, 0o600)
    # Windows stat reads a chmod asked for 0o600 as 0o666: its mode bits carry
    # the read-only flag only, not the POSIX owner bits.
    assert stat.S_IMODE(target.stat().st_mode) == (0o600 if os.name != "nt" else 0o666)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(os, "geteuid") or not unix_sockets_available(),
    reason="the per-account socket folder needs POSIX accounts and unix sockets",
)
async def test_the_socket_is_bound_in_the_folder_the_descriptor_names(monkeypatch, tmp_path):
    """The socket lands in the folder the descriptor names, not in the one at the name.

    The folder's name is public -- it carries the account id -- so anybody who
    can write in the temp directory can rename it and leave a folder of their
    own behind. The bind goes through the folder's descriptor, so the socket
    lands in the folder that was checked even when the name has been swapped.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(endpoint, "unix_sockets_available", lambda: True)
    folder = tmp_path / f"raven-mcp-{os.geteuid()}"
    moved = tmp_path / "moved"
    real_start = asyncio.start_unix_server
    landed: dict[str, list[str]] = {}

    async def _start_after_a_swap(handler, **kwargs):
        os.rename(folder, moved)
        folder.mkdir()
        listener = await real_start(handler, **kwargs)
        landed["checked"] = sorted(os.listdir(moved))
        landed["replaced"] = sorted(os.listdir(folder))
        return listener

    monkeypatch.setattr(asyncio, "start_unix_server", _start_after_a_swap)
    endpoints = McpEndpoints()
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    try:
        with pytest.raises(OSError, match="not bound inside"):
            await endpoints.open("node", "server", cfg)
    finally:
        await endpoints.aclose()
    assert moved.is_dir()
    assert landed["checked"] == [endpoints._socket_name("node", "server")]
    assert landed["replaced"] == []


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the ownership check needs POSIX accounts")
def test_the_mode_is_judged_on_the_folder_that_was_opened(monkeypatch, tmp_path):
    """The folder's mode is read from the descriptor, not from the name.

    The name is public and what stands at it can be swapped between the open
    and the check, so what the check reads has to be the folder the descriptor
    holds -- otherwise the mode that gets tightened, and the account it is
    compared against, are whatever happens to be at the name.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / f"raven-mcp-{os.geteuid()}"
    folder.mkdir()
    folder.chmod(0o755)
    moved = tmp_path / "moved"
    real_open = os.open
    swapped = False

    def _open_then_replace(path, flags, *args, **kwargs):
        nonlocal swapped
        fd = real_open(path, flags, *args, **kwargs)
        if not swapped and os.fspath(path) == str(folder):
            swapped = True
            os.rename(folder, moved)
            folder.mkdir()
            folder.chmod(0o700)
        return fd

    monkeypatch.setattr(os, "open", _open_then_replace)
    endpoint.socket_dir()
    assert stat.S_IMODE(moved.stat().st_mode) == 0o700
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(os, "geteuid") or not unix_sockets_available(),
    reason="the per-account socket folder needs POSIX accounts and unix sockets",
)
async def test_closing_removes_the_socket_from_the_folder_that_was_opened(monkeypatch, tmp_path):
    """The socket is removed from the folder that was checked, not from the name.

    The name is public and can be repointed at another account's folder, so
    the removal goes through the folder's descriptor: a removal by name would
    take a file that belongs to somebody else and leave ours behind.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(endpoint, "unix_sockets_available", lambda: True)
    folder = tmp_path / f"raven-mcp-{os.geteuid()}"
    moved = tmp_path / "moved"
    endpoints = McpEndpoints()
    cfg = MCPServerConfig(command=sys.executable, args=["-c", _ECHO_SERVER])
    try:
        await endpoints.open("node", "server", cfg)
        name = endpoints._socket_name("node", "server")
        os.rename(folder, moved)
        folder.mkdir()
        decoy = folder / name
        decoy.write_text("")
        await endpoints.close("node")
    finally:
        await endpoints.aclose()
    assert not (moved / name).exists()
    assert decoy.exists()


@pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="a dir_fd needs POSIX")
def test_the_socket_mode_is_set_in_the_folder_the_descriptor_names(tmp_path):
    """The mode is set through the folder's descriptor, not through the name.

    The two name different files on purpose: the descriptor names the folder
    the socket lives in, the name names a file in another folder, and only one
    of them may be touched. The bind path cannot tell the two apart -- it
    compares the very same two files to check the socket landed inside -- so
    the difference has to be made here.
    """
    held = tmp_path / "held"
    held.mkdir()
    named = tmp_path / "named"
    named.mkdir()
    inside = held / "x.sock"
    inside.touch()
    inside.chmod(0o644)
    elsewhere = named / "x.sock"
    elsewhere.touch()
    elsewhere.chmod(0o644)
    fd = os.open(held, os.O_RDONLY | os.O_DIRECTORY)
    try:
        endpoint._chmod_socket(fd, elsewhere, 0o600)
    finally:
        os.close(fd)
    assert stat.S_IMODE(inside.stat().st_mode) == 0o600
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o644


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the parent check needs POSIX accounts")
def test_socket_dir_refuses_a_parent_another_account_could_take_over(monkeypatch, tmp_path):
    """A parent folder where another account can rename our folder away is refused.

    The socket folder's name carries the account id and the sub-agent is handed
    that name, so a parent where another account may rename the folder away
    would let them answer the bridge in our place.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    tmp_path.chmod(0o777)
    with pytest.raises(OSError, match="sticky"):
        endpoint.socket_dir()
    assert not (tmp_path / f"raven-mcp-{os.geteuid()}").exists()


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the parent check needs POSIX accounts")
def test_socket_dir_accepts_a_sticky_parent(monkeypatch, tmp_path):
    """A sticky parent is where the folder belongs: /tmp is one."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    tmp_path.chmod(0o1777)
    d = endpoint.socket_dir()
    assert d == tmp_path / f"raven-mcp-{os.geteuid()}"
