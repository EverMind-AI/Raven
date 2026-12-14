"""Prove slow live-config reads leave the Windows gateway loop responsive."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

import raven.home
from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import ToolWiring, TurnPolicy
from raven.agent.subagent.backends.raven_loop import RavenLoopBackend
from raven.agent.subagent.delegate import DelegateTable, Worker, bind_delegate_for_turn, delegate_scope
from raven.agent.subagent.mcp_grant import LiveMcpSource
from raven.agent.tools.registry import ToolRegistry
from raven.config import live
from raven.config.schema import PermissionsConfig, ToolSearchConfig
from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
from raven.providers.base import LLMProvider


class _Provider(LLMProvider):
    def __init__(self, *answers: LLMResponse) -> None:
        super().__init__(api_key="test")
        self.answers = iter(answers)
        self.calls: list[dict[str, Any]] = []

    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, messages, tools=None, **kwargs):
        return await self.chat_with_retry(messages, tools, **kwargs)

    async def chat_with_retry(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": list(messages), "tools": tools or []})
        return next(self.answers)


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    path = tmp_path / "config.json"
    monkeypatch.setattr(raven.home, "_current_config_path", path)
    return path


def _host(workspace: Path, provider: _Provider) -> AgentLoop:
    return AgentLoop(
        provider=provider,
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(tool_search_config=ToolSearchConfig(enabled=True)),
    )


async def _during_read(
    config: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    operation: Callable[[], Awaitable[Any]],
    *,
    check_on_loop: Callable[[], bool] | None = None,
    match_on_loop_caller: bool = True,
) -> Any:
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    started = asyncio.Event()
    release = threading.Event()
    read_bytes = Path.read_bytes
    ticks = 0
    on_loop_reads: list[str] = []

    def gated(path: Path) -> bytes:
        if path == config:
            frame = sys._getframe(1)
            while frame is not None and frame.f_code.co_name != caller:
                frame = frame.f_back
            if threading.get_ident() == owner:
                if (match_on_loop_caller and frame is not None) or (check_on_loop is not None and check_on_loop()):
                    on_loop_reads.append(
                        " -> ".join(f"{entry.name}:{entry.lineno}" for entry in traceback.extract_stack(limit=12)[:-1])
                    )
            elif frame is not None:
                loop.call_soon_threadsafe(started.set)
                assert release.wait(10), "config gate was never released"
        return read_bytes(path)

    async def heartbeat() -> None:
        nonlocal ticks
        await started.wait()
        while not release.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    with monkeypatch.context() as patches:
        patches.setattr(Path, "read_bytes", gated)
        task = asyncio.ensure_future(operation())
        pulse = asyncio.create_task(heartbeat())
        ready = asyncio.create_task(started.wait())
        try:
            done, _ = await asyncio.wait({task, ready}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                await task
                assert not on_loop_reads, f"config reads on event loop: {sorted(set(on_loop_reads))}"
            assert ready in done, f"{caller} did not reach the config read"
            for _ in range(4):
                await asyncio.sleep(0.02)
            assert ticks >= 3 and not task.done()
            print(f"{caller}: heartbeat_ticks={ticks}; config_read=blocked; operation=pending")
        finally:
            release.set()
            for pending in (pulse, ready):
                pending.cancel()
            await asyncio.gather(pulse, ready, return_exceptions=True)
        result = await asyncio.wait_for(task, timeout=10)
        assert not on_loop_reads, f"config reads on event loop: {sorted(set(on_loop_reads))}"
        print(f"{caller}: config_reads_on_loop={len(on_loop_reads)}")
        return result


async def test_subagent_prompt_reads_live_skill_blocklist_off_loop(config, monkeypatch) -> None:
    for name in ("test-alpha", "test-bravo"):
        skill = config.parent / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: Test {name}\n---\nBody.\n", encoding="utf-8")
    config.write_text('{"skillForge":{"blocklist":["test-alpha"]}}', encoding="utf-8")
    provider = _Provider(LLMResponse(content="done"))
    backend = RavenLoopBackend(provider=provider, model="stub", agent_home=config.parent, tools_allow={"read_file"})

    async def run() -> str:
        return await backend.run("test", task_id="prompt", workspace=config.parent, executor=None)

    assert await _during_read(config, monkeypatch, "build_subagent_prompt", run) == "done"
    system = provider.calls[0]["messages"][0]["content"]
    assert "<name>test-alpha</name>" not in system
    assert "<name>test-bravo</name>" in system


async def test_tool_search_reads_fresh_config_off_loop(config, monkeypatch) -> None:
    config.write_bytes(b'{"tools":{"disabledTools":["read_file"]}}')
    host = _host(config.parent, _Provider())
    search = host.tools.get("tool_search")
    assert search is not None
    host.tool_search_controller.refresh()

    async def search_names() -> set[str]:
        result = await search.execute(query="read file", limit=10)
        return {hit["name"] for hit in json.loads(result)} if result.startswith("[") else set()

    assert "read_file" not in await _during_read(
        config, monkeypatch, "_read_uncached", search_names, check_on_loop=lambda: True
    )
    previous = config.stat()
    config.write_bytes(b'{"tools":{"disabledTools":["list_dirx"]}}')
    os.utime(config, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert config.stat().st_mtime_ns == previous.st_mtime_ns
    assert config.stat().st_size == previous.st_size
    assert "read_file" in await search_names()
    config.write_bytes(b'{"tools":')
    assert "read_file" in await search_names()
    config.write_bytes(b'{"tools":{"disabledTools":["read_file"]}}')
    assert "read_file" not in await search_names()
    config.write_bytes(b'{"tools":')
    assert "read_file" not in await search_names()
    config.unlink()
    assert "read_file" in await search_names()


@pytest.mark.parametrize(
    ("path", "bind_worker_table"),
    [
        pytest.param("example.txt", False, id="metadata-owner"),
        pytest.param("skills/example.txt", True, id="worker-table-note"),
    ],
)
async def test_tool_call_metadata_resolution_reads_live_config_off_loop(
    config, monkeypatch, path, bind_worker_table
) -> None:
    """Check dispatch with fixed permissions and no session definition snapshot."""
    config.write_bytes(b"{}")
    monkeypatch.delenv(raven.home.SUBAGENT_ENV_VAR, raising=False)
    monkeypatch.setattr(live, "permissions_config", lambda _live: PermissionsConfig())
    target = config.parent / path
    target.parent.mkdir(exist_ok=True)
    target.write_text("fixture contents", encoding="utf-8")
    provider = _Provider(
        LLMResponse(
            content=None,
            tool_calls=[
                ToolCallRequest(
                    id="first",
                    name="tool_call",
                    arguments={"name": "read_file", "arguments": {"path": path}},
                )
            ],
        ),
        LLMResponse(content="done"),
    )
    host = _host(config.parent, provider)
    episode = 0
    dispatch_active = False
    tool_events = []
    if bind_worker_table:
        execute = host.tools.execute

        async def execute_and_bind(*args, **kwargs):
            result = await execute(*args, **kwargs)
            bind_delegate_for_turn(DelegateTable({"reader": Worker("reader", "fixture-agent")}))
            return result

        monkeypatch.setattr(host.tools, "execute", execute_and_bind)

    def on_step() -> None:
        nonlocal dispatch_active
        dispatch_active = episode == 0 and len(provider.calls) == 1

    async def on_episode_start(index: int) -> None:
        nonlocal episode, dispatch_active
        episode = index
        dispatch_active = False

    async def on_tool_event(kind: str, _data: dict[str, Any]) -> None:
        tool_events.append(kind)

    async def run():
        with delegate_scope(None):
            return await host._run_agent_loop(
                [{"role": "user", "content": f"read {path}"}],
                on_step=on_step,
                on_episode_start=on_episode_start,
                on_tool_event=on_tool_event,
            )

    final, _, messages, _ = await _during_read(
        config,
        monkeypatch,
        "_read_uncached",
        run,
        check_on_loop=lambda: dispatch_active,
        match_on_loop_caller=False,
    )
    assert final == "done"
    assert tool_events == ["start", "complete"]
    tool_message = next(message for message in messages if message["role"] == "tool")
    assert tool_message["name"] == "read_file"
    assert "fixture contents" in tool_message["content"]


async def test_subagent_mcp_wiring_reads_live_tool_switches_off_loop(config, monkeypatch) -> None:
    config.write_bytes(b'{"tools":{"disabledTools":["read_file"]}}')
    host = _host(config.parent, _Provider())
    provider = _Provider(LLMResponse(content="done"))
    backend = RavenLoopBackend(
        provider=provider, model="stub", agent_home=config.parent, tools_allow={"read_file", "list_dir"}
    )
    backend.set_mcp_source(LiveMcpSource(dict, lambda: None, host.tools, host.tools.withheld_names))

    async def run() -> str:
        return await backend.run("test", task_id="mcp", workspace=config.parent, executor=None)

    assert await _during_read(config, monkeypatch, "_read_uncached", run, check_on_loop=lambda: True) == "done"
    names = {tool["function"]["name"] for tool in provider.calls[0]["tools"]}
    assert "read_file" not in names
    assert "list_dir" in names


@pytest.mark.parametrize("plain_mcp_source", [False, True], ids=["no-source", "plain-registry"])
async def test_subagent_without_host_refresher_checks_permissions_off_loop(
    config, monkeypatch, plain_mcp_source
) -> None:
    config.write_bytes(b'{"permissions":{"tools":{"list_dir":"deny"}}}')
    provider = _Provider(
        LLMResponse(content="", tool_calls=[ToolCallRequest(id="listing", name="list_dir", arguments={"path": "."})]),
        LLMResponse(content="done"),
    )
    backend = RavenLoopBackend(provider=provider, model="stub", agent_home=config.parent, tools_allow={"list_dir"})
    if plain_mcp_source:
        registry = ToolRegistry()
        backend.set_mcp_source(LiveMcpSource(dict, lambda: None, registry, registry.withheld_names))

    async def run() -> str:
        return await backend.run("test", task_id="permission", workspace=config.parent, executor=None)

    assert await _during_read(config, monkeypatch, "_read_uncached", run, check_on_loop=lambda: True) == "done"
    tool_reply = next(message for message in provider.calls[1]["messages"] if message["role"] == "tool")
    assert "blocked by a deny rule in your permissions config" in tool_reply["content"]


async def test_registry_withheld_check_stays_on_event_loop_thread(config, monkeypatch) -> None:
    """Withheld/configured callbacks run on the owning event loop thread, not a worker thread."""
    config.write_bytes(b'{"tools":{"disabledTools":["read_file"]}}')
    host = _host(config.parent, _Provider())
    owner_tid = threading.get_ident()
    seen_tids: list[int] = []
    orig = host._withheld_tool_names

    def tracked_withheld() -> frozenset[str]:
        seen_tids.append(threading.get_ident())
        return orig()

    host.tools.set_withheld_source(tracked_withheld)
    search = host.tools.get("tool_search")
    assert search is not None
    host.tool_search_controller.refresh()
    await search.execute(query="read file", limit=10)
    assert seen_tids and all(tid == owner_tid for tid in seen_tids)


async def test_registry_permission_check_runs_while_worker_read_is_blocked(config, monkeypatch) -> None:
    config.write_bytes(b'{"permissions":{"tools":{"list_dir":"deny"}}}')
    host = _host(config.parent, _Provider())
    assert host.tools.get("list_dir") is not None
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    reading = asyncio.Event()
    release = threading.Event()
    started = threading.Event()
    claim = threading.Lock()
    read_bytes = Path.read_bytes
    on_loop_reads = []

    def gate_first_read(path: Path) -> bytes:
        if path == config:
            if threading.get_ident() == owner:
                on_loop_reads.append(path)
            else:
                with claim:
                    first = not started.is_set()
                    started.set()
                if first:
                    loop.call_soon_threadsafe(reading.set)
                    assert release.wait(5), "worker read was never released"
        return read_bytes(path)

    async def heartbeat() -> None:
        for _ in range(3):
            assert not release.is_set()
            await asyncio.sleep(0)

    monkeypatch.setattr(Path, "read_bytes", gate_first_read)
    refresh = asyncio.create_task(host.tools.refresh_live_config())
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        result, _ = await asyncio.wait_for(
            asyncio.gather(host.tools.execute("list_dir", {"path": "."}), heartbeat()), timeout=2
        )
        assert "blocked by a deny rule in your permissions config" in result
        assert not on_loop_reads
        assert not refresh.done()
    finally:
        release.set()
        await refresh


async def test_host_config_refresh_retries_when_active_path_switches(config, monkeypatch) -> None:
    config.write_bytes(b"{}")
    new_config = config.with_name("new-config.json")
    new_config.write_bytes(b'{"permissions":{"tools":{"list_dir":"deny"}}}')
    host = _host(config.parent, _Provider())
    reader = live.LiveConfig()
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    reading = asyncio.Event()
    release = threading.Event()
    read_bytes = Path.read_bytes
    config_reads: list[tuple[Path, int]] = []

    def track_read(path: Path) -> bytes:
        if path in (config, new_config):
            thread_id = threading.get_ident()
            config_reads.append((path, thread_id))
            if path == config and thread_id != owner:
                loop.call_soon_threadsafe(reading.set)
                assert release.wait(5), "worker read was never released"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", track_read)
    refresh = asyncio.create_task(host.tools.refresh_live_config())
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        monkeypatch.setattr(raven.home, "_current_config_path", new_config)
    finally:
        release.set()
        scope = await asyncio.wait_for(refresh, timeout=5)

    with scope:
        assert live.permissions_config(reader).tools == {"list_dir": "deny"}
        assert reader.pinned_snapshot(new_config) is not None
    assert [path for path, _ in config_reads] == [config, new_config]
    assert all(thread_id != owner for _, thread_id in config_reads)


async def test_snapshot_changes_applied_on_event_loop_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_TurnCollector._note_files computes snapshot diffs off-loop and mutates RunActivity on-loop."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    owner_tid = threading.get_ident()
    compute_tids: list[int] = []
    apply_tids: list[int] = []
    orig_compute = activity.compute_snapshot_changes
    orig_apply = activity.apply_snapshot_changes

    def tracked_compute(*args: Any, **kwargs: Any):
        compute_tids.append(threading.get_ident())
        return orig_compute(*args, **kwargs)

    def tracked_apply(*args: Any, **kwargs: Any) -> None:
        apply_tids.append(threading.get_ident())
        orig_apply(*args, **kwargs)

    monkeypatch.setattr(activity, "compute_snapshot_changes", tracked_compute)
    monkeypatch.setattr(activity, "apply_snapshot_changes", tracked_apply)

    with activity.collecting() as run:
        collector = _TurnCollector(workspace=tmp_path, track_files=True)
        await collector(
            "session/update",
            {"update": {"sessionUpdate": "tool_call", "toolCallId": "c1", "status": "in_progress", "kind": "execute"}},
        )
        new_file = tmp_path / "created.txt"
        new_file.write_text("line1\nline2\n", encoding="utf-8")
        await collector(
            "session/update",
            {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "c1",
                    "status": "completed",
                    "kind": "execute",
                }
            },
        )

    assert compute_tids and all(tid != owner_tid for tid in compute_tids)
    assert apply_tids and all(tid == owner_tid for tid in apply_tids)
    assert len(collector._created) == 1
    assert any(fc["path"] == "created.txt" and fc["op"] == "add" and fc["add"] == 2 for fc in run.files)


async def test_turn_entry_and_assembly_read_live_config_off_loop(config, monkeypatch) -> None:
    """A full turn reads live config off-loop and its entry pin covers the run."""
    from raven.spine.message import ChatType, Source
    from raven.spine.turn import Origin, TurnRequest

    config.write_bytes(b'{"tools":{"disabledTools":["grep"]}}')
    provider = _Provider(LLMResponse(content="done", finish_reason="stop"))
    host = _host(config.parent, provider)

    async def _emit(*args: Any, **kwargs: Any) -> None:
        return None

    request = TurnRequest(
        origin=Origin.USER,
        source=Source(channel="tui", chat_id="chat1", sender_id="user", chat_type=ChatType.DM),
        text="hi",
    )

    async def run():
        return await host.run_turn(request, _emit, lambda: [], stream=False)

    await _during_read(config, monkeypatch, "_read_uncached", run, check_on_loop=lambda: True)
    assert provider.calls, "the turn never reached the model"
    offered = {entry["function"]["name"] for entry in provider.calls[0]["tools"]}
    assert "grep" not in offered


async def test_turn_entry_snapshot_covers_binding_and_playbook_resolution(config, monkeypatch) -> None:
    from raven.playbook.agent_generator import HarnessResolution
    from raven.spine.message import ChatType, Source
    from raven.spine.turn import Origin, TurnRequest

    config.write_bytes(b"{}")
    provider = _Provider(LLMResponse(content="done", finish_reason="stop"))
    host = _host(config.parent, provider)

    async def rewrite_during_resolution(req, session_key, binding):
        config.write_bytes(b'{"tools":{"disabledTools":["grep"]}}')
        return HarnessResolution()

    monkeypatch.setattr(host, "_resolve_playbook_turn", rewrite_during_resolution)

    async def _emit(*args: Any, **kwargs: Any) -> None:
        return None

    request = TurnRequest(
        origin=Origin.USER,
        source=Source(channel="tui", chat_id="chat1", sender_id="user", chat_type=ChatType.DM),
        text="hi",
    )
    await host.run_turn(request, _emit, lambda: [], stream=False)
    assert provider.calls, "the turn never reached the model"
    offered = {entry["function"]["name"] for entry in provider.calls[0]["tools"]}
    assert "grep" in offered


async def test_subagent_refresh_reuses_outer_pin_and_force_updates_it(config: Path) -> None:
    import contextlib

    class _NullSource:
        def __init__(self) -> None:
            self.forces: list[bool] = []

        async def refresh_live_config(self, *, force: bool = False):
            self.forces.append(force)
            return contextlib.nullcontext()

    config.write_bytes(b'{"value": "old"}')
    reader = live.LiveConfig(config)
    path, old_snapshot = await reader.refresh_async()
    config.write_bytes(b'{"value": "new"}')
    backend = RavenLoopBackend(provider=_Provider(), model="stub", agent_home=config.parent)
    source = _NullSource()
    backend.set_mcp_source(source)

    with reader.use_snapshot(path, old_snapshot):
        reused = await backend._refresh_live_config(reader)
        assert isinstance(reused, contextlib.nullcontext)
        assert source.forces == []
        forced = await backend._refresh_live_config(reader, force=True)
        with forced:
            assert reader.get("value") == "new"
        assert source.forces == [True]
        assert reader.get("value") == "new"

    assert reader.pinned_snapshot(path) is None
    fresh = await backend._refresh_live_config(reader)
    assert not isinstance(fresh, contextlib.nullcontext)
    with fresh:
        assert reader.get("value") == "new"
    assert source.forces == [True, False]


async def test_allow_always_force_refresh_keeps_rule_for_the_rest_of_the_pin(config, monkeypatch) -> None:
    from raven.contracts.permissions import ApprovalChoice, ApprovalOutcome
    from raven.permissions import gate as gate_module
    from raven.permissions.turn import start_permission_turn

    config.write_bytes(b'{"permissions":{"mode":"ask"}}')
    host = _host(config.parent, _Provider())
    gate = host.tools._permission_gate
    assert gate is not None
    calls: list[dict[str, Any]] = []

    class _Responder:
        async def await_approval(self, **kwargs: Any) -> ApprovalOutcome:
            calls.append(kwargs)
            return ApprovalOutcome(ApprovalChoice.ALLOW_ALWAYS, pattern="git push *")

    def write_allow(pattern: str) -> bool:
        config.write_bytes(json.dumps({"permissions": {"tools": {"exec": {pattern: "allow"}}}}).encode("utf-8"))
        return True

    monkeypatch.setattr(gate_module, "allow_exec_pattern", write_allow)
    start_permission_turn(_Responder(), conversation_id="conv-pr1602-force", turn_id="turn-1")
    params = {"command": "git push origin HEAD"}
    with await host.tools.refresh_live_config():
        assert await gate.enforce("exec", params, refresh_config=host.tools.refresh_live_config) is None
        assert len(calls) == 1
        assert host._live_config.get("permissions.tools.exec") == {"git push *": "allow"}
        assert await gate.enforce("exec", params, refresh_config=host.tools.refresh_live_config) is None
        assert len(calls) == 1


async def test_subagent_tool_body_reads_live_config_off_loop(config, monkeypatch) -> None:
    skill = config.parent / "skills" / "test-alpha" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: test-alpha\ndescription: Test blocklist\n---\nBody.\n", encoding="utf-8")
    config.write_bytes(b'{"skillForge":{"blocklist":["test-alpha"]}}')
    provider = _Provider(
        LLMResponse(
            content="",
            tool_calls=[ToolCallRequest(id="rs1", name="read_skill", arguments={"skill_id": "local/test-alpha"})],
        ),
        LLMResponse(content="done", finish_reason="stop"),
    )
    backend = RavenLoopBackend(provider=provider, model="stub", agent_home=config.parent, tools_allow={"read_skill"})

    async def run() -> str:
        return await backend.run("read skill", task_id="tool-body", workspace=config.parent, executor=None)

    assert await _during_read(config, monkeypatch, "_read_uncached", run, check_on_loop=lambda: True) == "done"
    tool_reply = next(message for message in provider.calls[1]["messages"] if message["role"] == "tool")
    assert "blocklist" in tool_reply["content"]


async def test_live_config_concurrent_readers_are_serialized(config: Path) -> None:
    """Concurrent sync and worker-thread readers on the same LiveConfig never tear or race."""
    payload_a = b'{"tools":{"disabledTools":["read_file"]},"playbooks":{"disabled":["alpha"]}}'
    payload_b = b'{"tools":{"disabledTools":["list_dir"]},"playbooks":{"disabled":["beta"]}}'
    config.write_bytes(payload_a)
    reader = live.LiveConfig(config)
    assert reader.raw() == {"tools": {"disabledTools": ["read_file"]}, "playbooks": {"disabled": ["alpha"]}}
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for step in range(25):
                payload = payload_a if (idx + step) % 2 == 0 else payload_b
                tmp = config.with_name(f".{config.name}.{idx}.{step}.tmp")
                tmp.write_bytes(payload)
                try:
                    tmp.replace(config)
                except PermissionError:
                    tmp.unlink(missing_ok=True)
                raw = reader.raw()
                assert isinstance(raw, dict)
                tools = live.disabled_tool_names(reader)
                assert tools in (frozenset({"read_file"}), frozenset({"list_dir"}))
                playbooks = live.disabled_playbook_names(reader)
                assert playbooks in (frozenset({"alpha"}), frozenset({"beta"}))
                assert reader.readable() is True
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    await asyncio.gather(*(asyncio.to_thread(worker, i) for i in range(4)))
    assert errors == []


async def test_cli_backend_preserves_launch_error_when_snapshot_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception in CliAgentBackend._launch is never masked by snapshot accounting failure in finally."""
    from raven.agent.subagent.backends import cli_agent

    backend = cli_agent.CliAgentBackend(name="boom", command="false")
    calls = 0

    def exploding_snapshot(_cwd: str):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise OSError("snapshot disk failure during cleanup")
        return {}

    async def failing_launch(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("primary launch failure")

    monkeypatch.setattr(cli_agent, "take_snapshot", exploding_snapshot)
    monkeypatch.setattr(backend, "_launch", failing_launch)

    with pytest.raises(RuntimeError, match="primary launch failure"):
        await backend.run("x", task_id="t-cleanup", workspace=tmp_path, executor=None)
    assert calls == 2
