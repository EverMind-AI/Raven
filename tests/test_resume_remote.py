"""raven.agent.subagent.resume_remote: the runs a process before this one left on machines, concluded here."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raven.acp_client import remote_resume, remote_runs
from raven.acp_client.acp_agent import AcpAgentBackend
from raven.agent.subagent import resume_remote
from raven.agent.subagent.direct_chat import DirectChatRecord
from raven.agent.subagent.history import SpawnRecord, nodes_root


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(resume_remote, "_SCHEDULED", False)
    return tmp_path / "home"


@pytest.fixture
def logs():
    """What raven logged while the test ran, as loguru's sink hears it."""
    from loguru import logger

    records: list[str] = []
    sink = logger.add(lambda message: records.append(message.record["message"]), level="INFO")
    try:
        yield records
    finally:
        logger.remove(sink)


class _Registry:
    def __init__(self, bound: str | None = None) -> None:
        self.bound = bound
        self.committed: list[tuple[str, str, str, str, str]] = []
        self.statuses: list[tuple[str, str, str, str]] = []

    async def bind_if_absent(self, session_key, agent, handle, agent_id, *, kind="cli"):
        if self.bound is not None:
            return self.bound
        self.committed.append((session_key, agent, handle, agent_id, kind))
        self.bound = agent_id
        return agent_id

    async def commit(self, session_key, agent, handle, agent_id, *, kind="cli"):
        raise AssertionError("a pick-up binds where nothing is bound; it never commits over a binding")

    async def upsert_spawn(self, session_key, agent, handle, status, agent_id=None):
        self.statuses.append((session_key, agent, handle, status))


class _Manager:
    def __init__(self, backend: Any, session_dir: Path) -> None:
        self.registry = SimpleNamespace(
            backend=lambda name: backend if backend is not None and name == backend.name else None
        )
        self._session_dir = session_dir
        self.announced: list[dict[str, Any]] = []
        self.finalized: list[str] = []
        self.remembered: list[str] = []

    def session_dir_for(self, session_key: str) -> Path:
        return self._session_dir

    async def _finalize_node_claim(self, session_key, record) -> None:
        self.finalized.append(record.node_id)

    def remember_session(self, session_key: str) -> None:
        self.remembered.append(session_key)

    async def _announce_result(self, task_id, summary, task, result, origin, status, record_path=None):
        self.announced.append(
            {
                "task_id": task_id,
                "summary": summary,
                "task": task,
                "result": result,
                "origin": origin,
                "status": status,
                "record": record_path,
            }
        )


def _backend(name: str = "stub@box", machine: str = "box") -> AcpAgentBackend:
    return AcpAgentBackend(name=name, command="stub", machine=machine)


def _run(**kw) -> remote_runs.RemoteRun:
    fields = dict(
        machine="box",
        task="stub@box-1a2b3c4d",
        agent="stub@box",
        session_key="tui:s1",
        handle="t1",
        task_id="t1",
        session_id="sess-1",
        prompt_id=3,
        next_id=4,
        initialize={},
        launch_key="k",
        config_key="c",
        session_cwd="/root/raven-work/t1",
        stateful=False,
    )
    fields.update(kw)
    run = remote_runs.RemoteRun(**fields)
    remote_runs.record(run)
    return run


def _open_record(session_dir: Path, *, agent: str = "stub@box", handle: str = "t1", node_id: str = "n1") -> SpawnRecord:
    meta = {"call_id": node_id, "session_key": "tui:s1", "agent": agent, "handle": handle, "task_summary": "say hi"}
    return SpawnRecord.open(session_dir, task_id="t1", task="say hi to the machine", meta=meta, node_id=node_id)


@pytest.mark.parametrize(
    ("status", "expected", "filename", "ending"),
    [
        ("ok", "completed", "out.md", {"kind": "answered", "cause": "picked_up", "delivered": True}),
        (
            "error",
            "failed",
            "error.md",
            {"kind": "failed", "cause": "picked_up", "delivered": True, "detail": "recovered"},
        ),
    ],
)
async def test_pickup_finishes_the_matching_direct_chat_without_touching_other_records(
    tmp_path, monkeypatch, status, expected, filename, ending
):
    session_dir = tmp_path / "s1"
    manager = _Manager(_backend(), session_dir)
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    direct = DirectChatRecord.open(session_dir, agent="stub@box", handle="t1", task_id="direct1", task="hello")
    other = DirectChatRecord.open(session_dir, agent="stub@box", handle="t1", task_id="direct2", task="later")
    spawn = _open_record(session_dir)
    run = _run(task_id="direct1")

    async def picked(got_run, backend, *, pool=None):
        return remote_resume.PickedUp(status, "recovered")

    monkeypatch.setattr(remote_resume, "pick_up", picked)
    assert await resume_remote.resume_remote_runs(manager) == 1
    direct_meta = json.loads((direct.dir / "meta.json").read_text())
    assert direct_meta["status"] == expected
    assert direct_meta["ending"] == ending
    assert (direct.dir / filename).read_text() == ("recovered" if status == "ok" else "Error: recovered")
    assert json.loads((other.dir / "meta.json").read_text())["status"] == "running"
    assert json.loads(spawn.file("meta.json").read_text())["status"] == "running"
    assert manager.finalized == []
    assert manager.announced[0]["record"] == str(direct.dir / filename)
    assert remote_runs.pending() == []

    assert await resume_remote._conclude(manager, run, status, "recovered again")
    assert (direct.dir / filename).read_text() == ("recovered" if status == "ok" else "Error: recovered")
    assert json.loads(spawn.file("meta.json").read_text())["status"] == "running"
    assert manager.finalized == []

    second_run = _run(task_id="direct2", task="stub@box-second")
    assert await resume_remote._conclude(manager, second_run, "ok", "second reply")
    assert json.loads((direct.dir / "meta.json").read_text())["status"] == expected
    assert json.loads((other.dir / "meta.json").read_text())["status"] == "completed"
    assert (other.dir / "out.md").read_text(encoding="utf-8") == "second reply"
    assert json.loads(spawn.file("meta.json").read_text())["status"] == "running"


async def test_a_spawn_run_and_unreadable_direct_metadata_fall_back_to_the_spawn_record(tmp_path, monkeypatch):
    session_dir = tmp_path / "s1"
    manager = _Manager(_backend(), session_dir)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    direct = DirectChatRecord.open(session_dir, agent="stub@box", handle="t1", task_id="direct1", task="hello")
    spawn = _open_record(session_dir)
    (direct.dir / "meta.json").write_text("not json", encoding="utf-8")
    (direct.dir / "prompt.md").unlink()
    run = _run(task_id="direct1")
    monkeypatch.setattr(remote_runs, "pending", lambda: [])

    assert await resume_remote._conclude(manager, run, "ok", "pong")
    assert json.loads(spawn.file("meta.json").read_text())["status"] == "completed"
    assert manager.finalized == ["n1"]


async def test_direct_record_lookup_ignores_incomplete_metadata_and_matches_the_dispatch(tmp_path):
    from raven.agent.subagent.direct_chat import direct_root

    session_dir = tmp_path / "s1"
    direct = DirectChatRecord.open(session_dir, agent="stub@box", handle="t1", task_id="direct1", task="hello")
    root = direct_root(session_dir, "stub@box", "t1")
    wrong = root / "20000101T000000000000Z-wrong"
    wrong.mkdir()
    (wrong / "meta.json").write_text(
        json.dumps({"agent": "other", "handle": "t1", "status": "running"}), encoding="utf-8"
    )
    run = _run(task_id="direct1")
    run.task_id = ""
    assert resume_remote._direct_record(session_dir, run) == (None, False)
    run.task_id = "direct1"
    found, matched = resume_remote._direct_record(session_dir, run)
    assert matched and found is not None and found.dir == direct.dir
    assert found.task == "hello"

    (direct.dir / "meta.json").unlink()
    assert resume_remote._direct_record(session_dir, run) == (None, False)
    (direct.dir / "meta.json").write_text(
        json.dumps({"agent": "stub@box", "handle": "t1", "status": "running"}), encoding="utf-8"
    )
    (direct.dir / "prompt.md").unlink()
    found, matched = resume_remote._direct_record(session_dir, run)
    assert matched and found is not None and found.task == ""


async def test_a_picked_up_reply_finishes_the_dispatch_s_record_and_is_announced_to_its_conversation(
    tmp_path, monkeypatch
):
    backend = _backend()
    manager = _Manager(backend, tmp_path / "s1")
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    _open_record(tmp_path / "s1")
    run = _run(stateful=True)

    async def picked(got_run, got_backend, *, pool=None):
        assert got_run == run and got_backend is backend
        return remote_resume.PickedUp(
            "ok", "pong\n\n[raven] Ran on machine 'Lab box' (box), picked up after this computer restarted."
        )

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    assert await resume_remote.resume_remote_runs(manager) == 1

    meta = json.loads((nodes_root(tmp_path / "s1") / "n1.meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "completed" and meta["agent"] == "stub@box"
    assert meta["ending"] == {"kind": "answered", "cause": "picked_up", "delivered": True}
    assert (nodes_root(tmp_path / "s1") / "n1.out.md").read_text(encoding="utf-8").startswith("pong")
    assert manager.finalized == ["n1"] and manager.remembered == ["tui:s1"]
    assert registry.committed == [("tui:s1", "stub@box", "t1", "sess-1", "acp")]
    (said,) = manager.announced
    # The summary stands for the task: nothing authored was recorded, and the prompt file is never quoted.
    assert said["status"] == "ok" and said["result"].startswith("pong") and said["task"] == "say hi"
    assert said["origin"] == {
        "session_key": "tui:s1",
        "channel": "tui",
        "chat_id": "s1",
        "agent": "stub@box",
        "handle": "t1",
        "instance": None,
        "node_id": "n1",
    }
    assert said["summary"] == "say hi"
    assert said["record"].endswith("n1.out.md")
    assert remote_runs.pending() == []


async def test_a_run_that_could_not_be_picked_up_is_announced_as_an_error_and_its_record_closed(tmp_path, monkeypatch):
    backend = _backend()
    manager = _Manager(backend, tmp_path / "s1")
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    _open_record(tmp_path / "s1")
    _run()

    async def picked(run, backend, *, pool=None):
        return remote_resume.PickedUp("error", "machine 'Lab box' (box) no longer has the run")

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    await resume_remote.resume_remote_runs(manager)

    meta = json.loads((nodes_root(tmp_path / "s1") / "n1.meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "failed"
    assert meta["ending"] == {
        "kind": "failed",
        "cause": "picked_up",
        "delivered": True,
        "detail": "machine 'Lab box' (box) no longer has the run",
    }
    assert (nodes_root(tmp_path / "s1") / "n1.error.md").read_text(encoding="utf-8").startswith("Error: machine")
    assert registry.statuses == [("tui:s1", "stub@box", "t1", "failed")] and registry.committed == []
    (said,) = manager.announced
    assert said["status"] == "error" and said["result"].startswith("Error: machine")
    assert remote_runs.pending() == []


async def test_a_machine_that_cannot_be_asked_keeps_the_record_for_a_later_start(tmp_path, monkeypatch, logs):
    manager = _Manager(_backend(), tmp_path / "s1")
    _run()

    async def picked(run, backend, *, pool=None):
        raise remote_resume.UnreachableError("the Raven node on machine 'Lab box' (box) did not answer")

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    assert await resume_remote.resume_remote_runs(manager) == 0

    assert [run.task for run in remote_runs.pending()] == ["stub@box-1a2b3c4d"]
    assert manager.announced == [] and "waits for a later start" in "\n".join(logs)


async def test_a_run_whose_agent_left_the_table_is_concluded_as_an_error_without_the_machine(tmp_path, monkeypatch):
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    asked: list[Any] = []

    async def picked(run, backend, *, pool=None):
        asked.append(run)
        return remote_resume.PickedUp("ok", "never")

    monkeypatch.setattr(remote_resume, "pick_up", picked)
    _run()
    for manager in (_Manager(None, tmp_path / "s1"), _Manager(_backend(machine="other"), tmp_path / "s1")):
        remote_runs.record(_run())
        await resume_remote.resume_remote_runs(manager)
        (said,) = manager.announced
        assert (
            said["status"] == "error"
            and "no longer on the agent table as an acp agent on that machine" in said["result"]
        )
    assert asked == [] and remote_runs.pending() == []


async def test_a_failure_inside_the_pick_up_is_the_run_s_own_and_the_next_run_is_tried(tmp_path, monkeypatch):
    backend = _backend()
    manager = _Manager(backend, tmp_path / "s1")
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    _run(task="first", started=1.0)
    _run(task="second", started=2.0)

    async def picked(run, backend, *, pool=None):
        if run.task == "first":
            raise RuntimeError("boom")
        return remote_resume.PickedUp("ok", "pong")

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    assert await resume_remote.resume_remote_runs(manager) == 2

    assert [said["status"] for said in manager.announced] == ["error", "ok"]
    assert "could not be picked up: boom" in manager.announced[0]["result"]


async def test_a_run_with_no_conversation_to_report_to_is_closed_quietly(tmp_path, monkeypatch, logs):
    backend = _backend()
    manager = _Manager(backend, tmp_path / "s1")
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    _run(session_key="default")

    async def picked(run, backend, *, pool=None):
        return remote_resume.PickedUp("ok", "pong")

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    await resume_remote.resume_remote_runs(manager)

    assert manager.announced == [] and "has no conversation to report to" in "\n".join(logs)


@pytest.mark.parametrize("state", ["pending", "revoked"])
async def test_startup_schedules_controls_even_without_a_run_or_result(tmp_path, monkeypatch, state):
    from unittest.mock import Mock

    from raven.providers.gateway_keys import GatewayKeys
    from tests.test_provider_gateway_keys import DEVICE, PLAN, POLICY, config

    keys = GatewayKeys(tmp_path / "home" / "model-gateway" / "keys.sqlite3", authority_id=DEVICE.authority_id)
    keys.add(POLICY)
    grant = keys.issue(
        PLAN,
        config=config(apiKey="synthetic"),
        subject=POLICY.subject,
        device=DEVICE,
        task="task",
        dispatch_id="dispatch",
        grant_id="grant",
        workspace="/work",
        track_install=True,
    ).grant
    if state == "revoked":
        keys.finish_install(grant)
        keys.request_revoke(grant.target)
    assert not remote_runs.pending() and not keys.pending_results(DEVICE)
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    await resume_remote.schedule_remote_resume(_Manager(_backend(), tmp_path), delay_s=0)
    pool.schedule_gateway_sync.assert_called_once()
    device, reopened = pool.schedule_gateway_sync.call_args.args
    assert device == DEVICE and reopened.has_pending_sync(device)


async def test_reported_turn_retries_ledger_write_without_another_announcement(tmp_path, managed_grant, monkeypatch):
    import sqlite3
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    _run(grant=grant, result_reported=True)
    keys.note_result(grant, counts=(4, 2))
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    monkeypatch.setattr(resume_remote, "_RETRY_DELAYS_S", (0,))
    pick = AsyncMock()
    monkeypatch.setattr(remote_resume, "pick_up", pick)
    original = type(keys).note_result

    def once(self, *args, **kwargs):
        monkeypatch.setattr(type(keys), "note_result", original)
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(type(keys), "note_result", once)
    manager = _Manager(_backend(), tmp_path)
    await resume_remote.schedule_remote_resume(manager, delay_s=0)
    await asyncio.wait_for(asyncio.gather(*resume_remote._TASKS), 3)
    assert keys.pending_results(grant.plan.device) == ((grant, 4, 2),)
    assert not remote_runs.pending() and not manager.announced
    pick.assert_not_awaited()
    pool.schedule_gateway_sync.assert_called_once()


async def test_live_result_retries_only_the_ledger_write(managed_grant, monkeypatch):
    import sqlite3
    from unittest.mock import Mock

    grant, keys = managed_grant
    run = _run(grant=grant)
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    monkeypatch.setattr(remote_runs, "_RECEIPT_RETRY_S", 0)
    original = type(keys).note_result
    failures = [True, True]

    def busy(self, *args, **kwargs):
        if failures:
            failures.pop()
            raise sqlite3.OperationalError("busy")
        original(self, *args, **kwargs)

    monkeypatch.setattr(type(keys), "note_result", busy)
    assert not remote_runs.conclude(run)
    assert remote_runs.pending()[0].result_reported
    await asyncio.wait_for(asyncio.gather(*remote_runs._DELIVERY_RETRIES), 3)
    assert keys.result_delivered(grant) and not remote_runs.pending()
    assert not remote_runs.claim_path(run.task).exists()
    pool.schedule_gateway_sync.assert_called_once()


async def test_locked_ack_queue_retries_without_blocking_run_recovery(tmp_path, monkeypatch):
    import sqlite3
    from unittest.mock import AsyncMock, Mock

    read = Mock(side_effect=[sqlite3.OperationalError("locked"), []])
    recover = AsyncMock()
    monkeypatch.setattr(remote_runs, "pending_gateway_syncs", read)
    monkeypatch.setattr(resume_remote, "resume_remote_runs", recover)
    monkeypatch.setattr(resume_remote, "_RETRY_DELAYS_S", (0,))
    manager = _Manager(_backend(), tmp_path)
    await resume_remote.schedule_remote_resume(manager, delay_s=0)
    await asyncio.wait_for(asyncio.gather(*resume_remote._TASKS), 3)
    assert read.call_count == 2
    recover.assert_awaited_once_with(manager, retry_managed=True)


async def test_startup_resends_unacknowledged_results_without_replaying_turns(tmp_path, managed_grant, monkeypatch):
    from unittest.mock import Mock

    grant, keys = managed_grant
    keys.note_result(grant, counts=(4, 2))
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    remote_runs.conclude(_run(grant=grant))
    pool.schedule_gateway_sync.assert_called_once()
    assert not remote_runs.pending()

    pool.reset_mock()
    manager = _Manager(_backend(), tmp_path)
    await resume_remote.schedule_remote_resume(manager, delay_s=0)
    pool.schedule_gateway_sync.assert_called_once()
    device, reopened = pool.schedule_gateway_sync.call_args.args
    assert device == grant.plan.device
    assert reopened.pending_results(device) == ((grant, 4, 2),)
    assert not manager.announced
    reopened.note_result(grant, acked=True)
    assert not remote_runs.pending_gateway_syncs()


async def test_the_pick_up_is_scheduled_once_per_process_after_a_delay_and_not_for_a_stand_in_manager(
    tmp_path, monkeypatch
):
    ran: list[Any] = []

    async def fake(manager, *, retry_managed):
        assert retry_managed
        ran.append(manager)
        return 0

    monkeypatch.setattr(resume_remote, "resume_remote_runs", fake)
    manager = _Manager(_backend(), tmp_path / "s1")

    assert resume_remote.schedule_remote_resume(SimpleNamespace()) is None, (
        "a stand-in without sessions schedules nothing"
    )
    task = resume_remote.schedule_remote_resume(manager, delay_s=0.01)
    assert task is not None and resume_remote.schedule_remote_resume(manager, delay_s=0.01) is None
    await asyncio.wait_for(task, timeout=5)

    assert ran == [manager]


async def test_a_pick_up_that_raises_in_the_background_is_logged_not_raised(tmp_path, monkeypatch, logs):
    async def fail(manager, *, retry_managed):
        raise RuntimeError("no machines today")

    monkeypatch.setattr(resume_remote, "resume_remote_runs", fail)
    task = resume_remote.schedule_remote_resume(_Manager(_backend(), tmp_path / "s1"), delay_s=0.01)

    await asyncio.wait_for(task, timeout=5)

    assert "picking up the runs left on machines failed" in "\n".join(logs)


async def test_two_processes_starting_together_pick_a_run_up_once(tmp_path, monkeypatch, logs):
    """A gateway and a page stack of one home start at once: the run is picked up by one and reported once."""
    backend = _backend()
    managers = [_Manager(backend, tmp_path / "s1"), _Manager(backend, tmp_path / "s1")]
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    _open_record(tmp_path / "s1")
    _run()
    picked_by: list[str] = []

    async def picked(run, backend, *, pool=None):
        picked_by.append(run.task)
        await asyncio.sleep(0.1)
        return remote_resume.PickedUp("ok", "pong")

    monkeypatch.setattr(remote_resume, "pick_up", picked)

    counts = await asyncio.gather(*(resume_remote.resume_remote_runs(manager) for manager in managers))

    assert sorted(counts) == [0, 1] and picked_by == ["stub@box-1a2b3c4d"]
    assert sum(len(manager.announced) for manager in managers) == 1
    assert "is being picked up by another process of this computer" in "\n".join(logs)
    assert remote_runs.pending() == [] and not remote_runs.claim_path("stub@box-1a2b3c4d").exists()


async def test_a_stop_during_a_pick_up_keeps_that_record_and_the_ones_after_it(tmp_path, monkeypatch, logs):
    from raven.acp_client import remote

    manager = _Manager(_backend(), tmp_path / "s1")
    _run(task="first", started=1.0)
    _run(task="second", started=2.0)
    asked: list[str] = []

    async def picked(run, backend, *, pool=None):
        asked.append(run.task)
        remote.leave_agents_running()
        raise remote_resume.UnreachableError("this computer stopped while the run was being picked up")

    monkeypatch.setattr(remote_resume, "pick_up", picked)
    try:
        assert await resume_remote.resume_remote_runs(manager) == 0
    finally:
        remote.staying()

    assert asked == ["first"] and manager.announced == []
    assert [run.task for run in remote_runs.pending()] == ["first", "second"]
    assert remote_runs.claim("first") and remote_runs.claim("second"), "nothing is left claimed"
    assert "wait for the next start" in "\n".join(logs)


def _picked(status: str, reply: str):
    async def pick_up(run, backend, *, pool=None):
        return remote_resume.PickedUp(status, reply)

    return pick_up


async def test_a_resumed_announce_carries_the_dispatch_s_origin_and_quotes_the_task_as_authored(tmp_path, monkeypatch):
    """What the announce here would have said: instance, handle, node and the task as the model wrote it, never the rendered prompt."""
    backend = _backend()
    session_dir = tmp_path / "s1"
    record = _open_record(session_dir, handle="r1")
    record.file("prompt.md").write_text(
        "say hi to the machine\n\n<the whole referenced file, rendered>", encoding="utf-8"
    )
    origin = {
        "channel": "tui",
        "chat_id": "s1",
        "session_key": "tui:s1",
        "agent": "stub@box",
        "instance": "r1",
        "instance_auto": False,
        "handle": "r1",
        "workspace": "/w",
        "authored_task": "say hi {{ ref:notes.md }}",
        "tool_call_id": "call-9",
        "node_id": "n1",
    }
    run = _run(handle="r1", authored_task="say hi {{ ref:notes.md }}", task_summary="say hi", origin=origin)
    manager = _Manager(backend, session_dir)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    monkeypatch.setattr(remote_resume, "pick_up", _picked("ok", "pong"))

    assert await resume_remote.resume_remote_runs(manager) == 1

    (said,) = manager.announced
    assert said["task"] == "say hi {{ ref:notes.md }}" and said["summary"] == "say hi"
    assert said["origin"]["instance"] == "r1" and said["origin"]["node_id"] == "n1"
    assert said["origin"]["tool_call_id"] == "call-9" and said["origin"]["authored_task"] == "say hi {{ ref:notes.md }}"
    assert said["origin"]["chat_id"] == "s1" and said["task_id"] == run.task_id


async def test_without_the_manager_s_fields_the_origin_comes_from_the_record_and_the_prompt_file_is_never_quoted(
    tmp_path, monkeypatch
):
    """A host killed outright never annotated the record: the spawn record names the node, the handle is the instance, the summary stands for the task."""
    backend = _backend()
    session_dir = tmp_path / "s1"
    record = _open_record(session_dir, handle="r1", node_id="n7")
    record.file("prompt.md").write_text("say hi\n\n<the whole referenced file, rendered>", encoding="utf-8")
    _run(handle="r1")
    manager = _Manager(backend, session_dir)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    monkeypatch.setattr(remote_resume, "pick_up", _picked("ok", "pong"))

    assert await resume_remote.resume_remote_runs(manager) == 1

    (said,) = manager.announced
    assert said["task"] == "say hi" and "rendered" not in said["task"]
    assert said["origin"]["node_id"] == "n7" and said["origin"]["instance"] == "r1" and said["origin"]["handle"] == "r1"
    assert said["origin"]["agent"] == "stub@box" and said["origin"]["session_key"] == "tui:s1"


async def test_the_record_goes_only_once_the_announce_is_taken_and_stays_when_the_scheduler_refuses_it(
    tmp_path, monkeypatch
):
    backend = _backend()
    session_dir = tmp_path / "s1"
    _open_record(session_dir)
    run = _run()
    manager = _Manager(backend, session_dir)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    monkeypatch.setattr(remote_resume, "pick_up", _picked("ok", "pong"))
    seen: list[list[str]] = []

    async def refused(*args, **kwargs):
        seen.append([kept.task for kept in remote_runs.pending()])
        return False

    manager._announce_result = refused

    assert await resume_remote.resume_remote_runs(manager) == 0

    assert seen == [[run.task]], "the record is still there while the announce runs"
    assert [kept.task for kept in remote_runs.pending()] == [run.task], "and stays for the next start"
    assert remote_runs.claim(run.task), "with its claim released"


async def test_a_conclusion_that_fails_keeps_the_record_and_releases_the_claim(tmp_path, monkeypatch, logs):
    backend = _backend()
    session_dir = tmp_path / "s1"
    _open_record(session_dir)
    run = _run()
    manager = _Manager(backend, session_dir)

    async def boom(session_key, record):
        raise RuntimeError("the index is locked")

    manager._finalize_node_claim = boom
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    monkeypatch.setattr(remote_resume, "pick_up", _picked("ok", "pong"))

    assert await resume_remote.resume_remote_runs(manager) == 0

    assert [kept.task for kept in remote_runs.pending()] == [run.task] and manager.announced == []
    assert remote_runs.claim(run.task)
    assert any("its record stays for the next start" in line for line in logs)


async def test_a_cli_run_is_picked_up_by_its_cli_entry_and_an_acp_record_is_not_a_cli_entry_s(tmp_path, monkeypatch):
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.config.schema import ThirdPartyCliSubagentConfig

    cli = build_third_party_backend(
        ThirdPartyCliSubagentConfig(name="sh@box", command="cat", machine="box", remote_cwd="~/raven-work")
    )
    picked: list[str] = []

    async def pick_up(run, *, pool=None):
        picked.append(run.task)
        return remote_resume.PickedUp("ok", "one\ntwo")

    monkeypatch.setattr(cli, "pick_up", pick_up)
    session_dir = tmp_path / "s1"
    _open_record(session_dir, agent="sh@box")
    run = _run(
        kind="cli", agent="sh@box", session_id="", prompt_id=0, next_id=0, initialize=None, launch_key="", config_key=""
    )
    manager = _Manager(cli, session_dir)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())

    assert await resume_remote.resume_remote_runs(manager) == 1
    assert picked == [run.task] and manager.announced[0]["result"] == "one\ntwo"

    _run(task="stub@box-2", agent="sh@box")
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert "no longer on the agent table as an acp agent" in manager.announced[-1]["result"]


@pytest.mark.parametrize("kind", ["acp", "cli"])
@pytest.mark.parametrize("value", [None, "0"])
async def test_pending_machine_runs_resume_without_a_debug_switch(tmp_path, monkeypatch, kind, value):
    from raven.agent.subagent.registry import AgentRegistry
    from raven.config.schema import ThirdPartyAcpSubagentConfig, ThirdPartyCliSubagentConfig

    if value is None:
        monkeypatch.delenv("RAVEN_DEBUG_MACHINES", raising=False)
    else:
        monkeypatch.setenv("RAVEN_DEBUG_MACHINES", value)
    cls = ThirdPartyAcpSubagentConfig if kind == "acp" else ThirdPartyCliSubagentConfig
    cfg = cls(name="stub@box", command="cat", machine="box")
    registry = AgentRegistry(build_builtin=lambda row, narrowed: ("backend", row.name))
    registry.apply([cfg])
    manager = _Manager(None, tmp_path / "s1")
    manager.registry = registry
    run = _run(kind=kind)
    picked = []

    async def pick_up(saved, backend):
        picked.append(saved.task)
        assert backend.machine == "box"
        return remote_resume.PickedUp("ok", "recovered answer")

    monkeypatch.setattr(resume_remote, "_pick_up", pick_up)
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert picked == [run.task]
    assert manager.announced[0]["status"] == "ok"
    assert manager.announced[0]["result"] == "recovered answer"
    assert remote_runs.pending() == []


async def test_a_minted_id_is_bound_only_where_nothing_is_bound_so_a_newer_turn_s_binding_is_kept(
    tmp_path, monkeypatch
):
    """The provisioned twin of the cli pick-up's rule: `_conclude` binds the record's session id where the handle is
    unbound, and keeps the binding a dispatch made while the pick-up waited on the machine."""
    kept = _Registry(bound="newer-turn")
    monkeypatch.setattr(resume_remote, "get_registry", lambda: kept)
    manager = _Manager(_backend(), tmp_path / "s1")
    _open_record(tmp_path / "s1")

    assert (
        await resume_remote._conclude(manager, _run(stateful=True, session_id="minted-X"), "ok", "the answer") is True
    )

    assert kept.committed == [] and kept.bound == "newer-turn", "the newer binding stays"
    assert manager.announced[0]["status"] == "ok"

    fresh = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: fresh)
    _open_record(tmp_path / "s2")
    assert (
        await resume_remote._conclude(
            _Manager(_backend(), tmp_path / "s2"), _run(stateful=True, session_id="minted-X"), "ok", "x"
        )
        is True
    )
    assert fresh.committed == [("tui:s1", "stub@box", "t1", "minted-X", "acp")], "unbound: the minted id binds"


async def test_a_left_turn_that_resumed_the_session_its_handle_is_bound_to_closes_the_instance_s_row(
    tmp_path, monkeypatch
):
    """The manager wrote ``running`` on the row when the turn began, and nothing wrote it since; the pick-up's bind,
    which finds the handle bound to this very session, is what closes the row -- or the instance reads as interrupted
    after its reply was announced."""
    from raven.agent.subagent.instances import InstanceRegistry

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    await registry.commit("tui:s1", "stub@box", "t1", "X", kind="acp")
    await registry.upsert_spawn("tui:s1", "stub@box", "t1", "running")
    manager = _Manager(_backend(), tmp_path / "s1")
    _open_record(tmp_path / "s1")

    assert await resume_remote._conclude(manager, _run(stateful=True, session_id="X"), "ok", "the answer") is True

    row = registry._load()[("tui:s1", "stub@box", "t1")]
    assert row["agentId"] == "X" and row["kind"] == "acp" and "status" not in row
    assert manager.announced[0]["status"] == "ok"


async def test_a_pick_up_concludes_the_record_the_run_s_origin_names_not_the_newest_running_one_of_the_handle(
    tmp_path, monkeypatch
):
    """A newer turn to the same named instance opens its own record, ``running`` and under the handle, as its dispatch
    starts; the left run's reply goes to the record the manager named when it left the run, and the newer turn's stays
    open for that turn to finish. With no origin -- a host killed outright annotated nothing -- the latest left running
    is the best guess, as before."""
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    session_dir = tmp_path / "s1"
    _open_record(session_dir, node_id="n-left")
    time.sleep(0.02)
    _open_record(session_dir, node_id="n-newer")
    manager = _Manager(_backend(), session_dir)

    assert (
        await resume_remote._conclude(manager, _run(origin={"node_id": "n-left"}), "ok", "THE LEFT RUN'S REPLY") is True
    )

    root = nodes_root(session_dir)

    def meta(node_id: str) -> dict[str, Any]:
        return json.loads((root / f"{node_id}.meta.json").read_text(encoding="utf-8"))

    assert meta("n-left")["status"] == "completed" and meta("n-newer")["status"] == "running"
    assert "THE LEFT RUN'S REPLY" in (root / "n-left.out.md").read_text(encoding="utf-8")
    assert manager.finalized == ["n-left"] and str(manager.announced[0]["record"]).endswith("n-left.out.md")

    _open_record(tmp_path / "s2", node_id="n-old")
    time.sleep(0.02)
    _open_record(tmp_path / "s2", node_id="n-new")
    later = _Manager(_backend(), tmp_path / "s2")
    assert await resume_remote._conclude(later, _run(), "ok", "x") is True
    assert later.finalized == ["n-new"], "no origin: the latest left running"


async def test_a_picked_up_run_s_announce_claims_no_dispatch_link(tmp_path, monkeypatch):
    """The span that dispatched the run belongs to the process before this one; the
    span the pick-up happens to run under is not where the run came from."""
    from raven.agent.subagent.manager import SubagentManager
    from raven.tracing import spans as _spans
    from raven.tracing import trace

    monkeypatch.setenv("RAVEN_TRACING", "1")
    monkeypatch.setenv("RAVEN_TRACING_DIR", str(tmp_path / "traces"))
    _spans._store = None
    monkeypatch.setattr(resume_remote, "get_registry", lambda: _Registry())
    session_dir = tmp_path / "s1"
    _open_record(session_dir)
    manager = SubagentManager(
        provider=SimpleNamespace(get_default_model=lambda: "stub"),
        workspace=tmp_path,
        session_dir=lambda _key: session_dir,
    )
    submitted: list[Any] = []
    manager.set_submit(submitted.append)

    with trace.span("unrelated.op"):
        assert await resume_remote._conclude(manager, _run(), "ok", "pong") is True

    (report,) = submitted
    assert "pong" in report.text
    assert report.dispatch_link is None


async def test_a_cancelled_pick_up_releases_its_claim(tmp_path, monkeypatch):
    manager = _Manager(_backend(), tmp_path / "s1")
    run = _run()
    entered = asyncio.Event()

    async def picked(got_run, backend, *, pool=None):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(remote_resume, "pick_up", picked)
    task = asyncio.ensure_future(resume_remote.resume_remote_runs(manager))
    await asyncio.wait_for(entered.wait(), timeout=5)
    assert not remote_runs.claim(run.task), "the pick-up holds the claim while it runs"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager.announced == []
    assert remote_runs.claim(run.task), "a cancelled pick-up must release its claim"
    remote_runs.release(run.task)


@pytest.fixture
def managed_grant():
    from dataclasses import replace

    from raven.node.model_gateway import Grant
    from tests.test_provider_gateway_keys import DEVICE, PLAN, POLICY, config

    device = replace(DEVICE, machine="box")
    plan = replace(PLAN, device=device)
    grant = Grant(plan, "dispatch", "stub@box-1a2b3c4d", "grant", POLICY.key_id, 1)
    keys = remote_runs.gateway_keys(grant)
    keys.add(replace(POLICY, devices=(device,)))
    delivery = keys.issue(
        plan,
        device=device,
        subject=POLICY.subject,
        dispatch_id=grant.dispatch_id,
        task=grant.task,
        config=config(apiKey="synthetic-recovery-key"),
        grant_id=grant.grant_id,
        workspace="/workspace",
    )
    assert delivery.grant == grant
    keys.rotate(POLICY.key_id)
    return grant, keys


@pytest.mark.parametrize("prompt_received", [True, False])
async def test_managed_pickup_after_terminal_exit_and_lost_result_ack_announces_once(
    tmp_path, monkeypatch, prompt_received, managed_grant
):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.node.client import ChannelEndpoint

    grant, keys = managed_grant
    device = grant.plan.device
    run = _run(grant=grant, received=2, stderr_received=1, stateful=True)
    assert "synthetic-recovery-key" not in remote_runs.path_of(run.task).read_text()
    assert remote_runs.pending() == [run]
    manager = _Manager(_backend(), tmp_path / "s1")
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    target = remote.Machine("box", "box", {"user": "test", "host": "example.test"})
    monkeypatch.setattr(remote, "machine", lambda machine: target)
    _open_record(tmp_path / "s1")
    pool = Mock()
    pool.tasks = AsyncMock(return_value=[{"task": grant.task}])
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    client = Mock()

    async def attach(machine, task, **kwargs):
        assert kwargs["grant"] == grant
        assert (kwargs["after"], kwargs["stderr_after"]) == (2, 1)
        endpoint = ChannelEndpoint(client, 1, target=target, agent=run.agent, task=grant.task)
        endpoint.received, endpoint.stderr_received = 2, 1
        endpoint.grant = grant
        if not prompt_received:
            endpoint.exited(1)
            return endpoint, {"rc": 1, "prompt_received": False}
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Recovered."}}
        params = {"sessionId": run.session_id, "update": update}
        endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": params}), 3)
        endpoint.feed_frame(
            json.dumps({"jsonrpc": "2.0", "id": run.prompt_id, "result": {"stopReason": "end_turn"}}), 4
        )
        endpoint.feed_stderr("line", 2)
        endpoint.exited(0)
        keys.note_result(grant, counts=(endpoint.received, endpoint.stderr_received))
        return endpoint, {"rc": 0}

    pool.attach = AsyncMock(side_effect=attach)
    assert await resume_remote.resume_remote_runs(manager) == 1
    remote_runs.record(run)
    assert await resume_remote.resume_remote_runs(manager) == 0
    assert len(manager.announced) == 1
    if prompt_received:
        assert manager.announced[0]["result"].startswith("Recovered.")
        assert keys.pending_results(device) == ((grant, 4, 2),)
    else:
        assert "ended before receiving its prompt" in manager.announced[0]["result"]
        assert keys.pending_results(device) == ((grant, None, None),)
    pool.attach.assert_awaited_once()
    assert pool.schedule_gateway_sync.call_count == 2
    client.request.assert_not_called()
    client.notify.assert_not_called()
    assert not registry.committed and not remote_runs.pending()


async def test_live_managed_dispatch_owns_record_through_caller_announcement(tmp_path, managed_grant):
    grant, keys = managed_grant
    manager = _Manager(_backend(), tmp_path)
    run = _run(grant=grant, prompt_id=0)
    remote_runs.forget(run.task)
    tracker = remote_runs.Tracker(run)
    assert await resume_remote.resume_remote_runs(manager) == 0
    with pytest.raises(OSError, match="Another Host"):
        remote_runs.Tracker(run)
    tracker.prompt_sent(4)
    assert await resume_remote.resume_remote_runs(manager) == 0
    tracker.close(keep=True, reported_by_caller=True)
    assert await resume_remote.resume_remote_runs(manager) == 0
    assert not manager.announced and not keys.result_delivered(grant)
    assert remote_runs.annotate(run.task_id, task_summary="deferred")
    assert remote_runs.claim(run.task)
    remote_runs.release(run.task)


def test_managed_tracker_releases_claim_on_initial_write_failure(managed_grant, monkeypatch):
    from unittest.mock import Mock

    grant, _ = managed_grant
    run = _run(grant=grant)
    monkeypatch.setattr(remote_runs, "record", Mock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError, match="disk unavailable"):
        remote_runs.Tracker(run)
    assert remote_runs.claim(run.task)


@pytest.mark.parametrize("removed", [False, True])
async def test_managed_pickup_rechecks_record_after_claim(tmp_path, managed_grant, monkeypatch, removed):
    from unittest.mock import AsyncMock

    grant, _ = managed_grant
    run = _run(grant=grant, prompt_id=0)
    tracker = remote_runs.Tracker(run)
    stale = remote_runs.pending()
    tracker.prompt_sent(4)
    tracker.close(keep=True)
    if removed:
        remote_runs.forget(run.task)
    monkeypatch.setattr(remote_runs, "pending", lambda: stale)
    pick = AsyncMock(side_effect=remote_resume.UnreachableError("offline"))
    monkeypatch.setattr(remote_resume, "pick_up", pick)
    assert await resume_remote.resume_remote_runs(_Manager(_backend(), tmp_path)) == 0
    assert not remote_runs.claim_path(run.task).exists()
    if removed:
        pick.assert_not_awaited()
    else:
        assert pick.await_args.args[0].prompt_id == 4


@pytest.mark.parametrize("unavailable", ["row", "machine", "reader"])
async def test_unread_managed_result_is_never_acknowledged(tmp_path, managed_grant, monkeypatch, unavailable):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote

    grant, keys = managed_grant
    run = _run(grant=grant)
    keys.note_result(grant, counts=(4, 1))
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    manager = _Manager(None if unavailable == "row" else _backend(), tmp_path)
    if unavailable == "machine":
        monkeypatch.setattr(remote, "machine", Mock(side_effect=remote.RemoteMachineError("removed")))
    elif unavailable == "reader":
        monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(side_effect=ValueError("unreadable")))
    assert await resume_remote.resume_remote_runs(manager) == 0
    assert not manager.announced and remote_runs.pending() == [run]
    assert not keys.result_delivered(grant)
    assert not keys.pending_results(grant.plan.device)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    pick = AsyncMock(return_value=remote_resume.PickedUp("ok", "original result"))
    monkeypatch.setattr(remote_resume, "pick_up", pick)
    recovered = _Manager(_backend(), tmp_path)
    assert await resume_remote.resume_remote_runs(recovered) == 1
    assert [entry["result"] for entry in recovered.announced] == ["original result"]
    assert keys.pending_results(grant.plan.device) == ((grant, 4, 1),)


@pytest.mark.parametrize("restart", [False, True])
async def test_delivery_recovers_from_locked_ledger_without_redisplay(tmp_path, managed_grant, monkeypatch, restart):
    import sqlite3
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    device = grant.plan.device
    run = _run(grant=grant)
    keys.note_result(grant, counts=(5, 2))
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    pick = AsyncMock(return_value=remote_resume.PickedUp("ok", "once"))
    monkeypatch.setattr(remote_resume, "pick_up", pick)
    manager = _Manager(_backend(), tmp_path)
    with monkeypatch.context() as locked:
        locked.setattr(type(keys), "note_result", Mock(side_effect=sqlite3.OperationalError("database is locked")))
        assert await resume_remote.resume_remote_runs(manager) == 1
        assert remote_runs.pending()[0].result_reported
        assert not keys.result_delivered(grant)
        assert not remote_runs.claim_path(run.task).exists()
    reopened = remote_runs.gateway_keys(grant)
    if restart:
        assert await resume_remote.resume_remote_runs(manager) == 0
    else:
        assert remote_runs.claim(run.task)
        remote_runs.retry_deliveries(device, reopened)
        assert not keys.result_delivered(grant)
        remote_runs.release(run.task)
        remote_runs.retry_deliveries(device, reopened)
    assert reopened.pending_results(device) == ((grant, 5, 2),)
    assert not remote_runs.pending() and not remote_runs.claim_path(run.task).exists()
    assert [entry["result"] for entry in manager.announced] == ["once"]
    pick.assert_awaited_once()


@pytest.mark.parametrize("failure", ["registry", "binding", "link", "startup", "transport", "storage"])
async def test_managed_pickup_waits_for_original_grant_and_node(tmp_path, managed_grant, monkeypatch, failure):
    import sqlite3
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.ops import remote_path

    grant, keys = managed_grant
    run = _run(grant=grant, prompt_id=0 if failure == "startup" else 3)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(remote, "machine", lambda _: remote.Machine("box", "box", {}))
    link = Mock()
    offline = remote_path.NodeCallError("offline")
    link.attach = AsyncMock(side_effect=OSError("busy") if failure == "storage" else offline)
    link.revoke_model_grant = AsyncMock(side_effect=offline)
    monkeypatch.setattr(
        remote_path, "gateway_nodes", Mock(side_effect=offline if failure == "link" else None, return_value=link)
    )
    if failure == "registry":
        monkeypatch.setattr(remote_runs, "gateway_keys", Mock(side_effect=sqlite3.OperationalError("busy")))
    if failure == "binding":
        monkeypatch.setattr(type(keys), "issued", Mock(return_value=None))
    assert await resume_remote.resume_remote_runs(manager) == 0
    assert link.attach.await_count == int(failure in ("transport", "storage"))
    assert link.revoke_model_grant.await_count == int(failure == "startup")
    assert not manager.announced and remote_runs.pending() == [run]
    assert not remote_runs.claim_path(run.task).exists() and not keys.result_delivered(grant)


def test_unreadable_managed_marker_never_counts_as_delivered(managed_grant):
    grant, _ = managed_grant
    run = _run(grant=grant)
    for field, value in (("result_reported", "false"), ("task", "other"), ("machine", "other")):
        edited = {**run.as_json(), field: value}
        remote_runs.path_of(run.task).write_text(json.dumps(edited))
        assert remote_runs.refresh(run) is None


def test_managed_prompt_identity_must_persist_before_send(managed_grant, monkeypatch):
    from unittest.mock import Mock

    grant, _ = managed_grant
    run = _run(grant=grant, prompt_id=0)
    tracker = remote_runs.Tracker(run)
    monkeypatch.setattr(remote_runs, "record", Mock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError, match="managed prompt identity"):
        tracker.prompt_sent(5)
    tracker.close(keep=True)
    assert remote_runs.pending()[0].prompt_id == 0
    assert not remote_runs.claim_path(run.task).exists()


def test_managed_delivery_survives_marker_write_failure_if_ledger_is_writable(managed_grant, monkeypatch):
    from unittest.mock import Mock

    grant, keys = managed_grant
    tracker = remote_runs.Tracker(_run(grant=grant))
    keys.note_result(grant, counts=(2, 1))
    monkeypatch.setattr(remote_runs, "record", Mock(side_effect=OSError("disk unavailable")))
    tracker.close(keep=False)
    assert not remote_runs.pending()
    assert keys.pending_results(grant.plan.device) == ((grant, 2, 1),)


async def test_startup_retries_offline_managed_dispatch_until_delivery(tmp_path, managed_grant, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    run = _run(grant=grant)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    monkeypatch.setattr(resume_remote, "_RETRY_DELAYS_S", (0, 0))
    reader = AsyncMock(
        side_effect=[remote_resume.UnreachableError("offline")] * 3 + [remote_resume.PickedUp("ok", "done")]
    )
    monkeypatch.setattr(remote_resume, "pick_up", reader)
    scheduled = resume_remote.schedule_remote_resume(manager, delay_s=0)
    await asyncio.wait_for(scheduled, 2)
    await asyncio.wait_for(asyncio.gather(*resume_remote._TASKS), 2)
    assert resume_remote.schedule_remote_resume(manager, delay_s=0) is None
    assert reader.await_count == 4
    assert [r["result"] for r in manager.announced] == ["done"]
    assert not remote_runs.pending() and not remote_runs.claim_path(run.task).exists()
    assert keys.result_delivered(grant)


@pytest.mark.parametrize("session_key", ["default", "tui:s1"])
@pytest.mark.parametrize("later", [True, False])
async def test_managed_dag_recovery_waits_for_both_outputs(tmp_path, managed_grant, monkeypatch, session_key, later):
    from unittest.mock import Mock

    grant, keys = managed_grant
    root = nodes_root(tmp_path)
    root.mkdir(parents=True)
    (root / "t1.attempt-2.prompt.md").write_text("again")
    latest = root / "t1.out.md"
    archive = root / "t1.attempt-2.out.md"
    if later:
        (root / "t1.attempt-3.prompt.md").write_text("continue")
        latest.write_text("newer")
    run = _run(grant=grant, session_key=session_key, dag_nodes_root=str(root), dag_attempt=2)
    assert not remote_runs.forget_dispatch(run.task_id)
    assert not remote_runs.annotate(run.task_id, task_summary="unrelated spawn")
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())

    async def recover(*args):
        from raven.agent.subagent import activity

        activity.note_output_truncation("recovered", returned=3, reason="max_output_chars")
        return remote_resume.PickedUp("ok", "rec")

    monkeypatch.setattr(remote_resume, "pick_up", recover)
    save = resume_remote.atomic_replace
    writes = []

    def write(path, *args, **kwargs):
        assert not keys.result_delivered(grant)
        writes.append(path)
        if path == (archive if later else latest):
            raise OSError("disk full")
        save(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(resume_remote, "atomic_replace", write)
        assert await resume_remote.resume_remote_runs(manager) == 0
    assert writes == ([archive] if later else [archive, latest])
    assert not manager.announced and remote_runs.pending() == [run] and not keys.result_delivered(grant)
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert archive.read_text() == "recovered"
    assert latest.read_text() == ("newer" if later else "recovered")
    assert keys.result_delivered(grant) and not remote_runs.pending()
    if session_key == "default":
        assert not manager.announced
    else:
        assert [item["record"] for item in manager.announced] == [str(archive)]


@pytest.mark.parametrize(
    "attempt,root,managed", [(True, "nodes", True), (-1, "nodes", True), (1, "", True), (1, "nodes", False)]
)
def test_invalid_dag_recovery_metadata_is_rejected(managed_grant, attempt, root, managed):
    grant, _ = managed_grant
    run = _run(grant=grant if managed else None, dag_attempt=attempt, dag_nodes_root=root)
    assert remote_runs.RemoteRun.from_json(run.as_json()) is None


@pytest.mark.parametrize("issue", ["missing_prompt", "different_root", "invalid_id", "no_destination"])
async def test_managed_result_without_verified_destination_stays_pending(tmp_path, managed_grant, monkeypatch, issue):
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    root = nodes_root(tmp_path)
    root.mkdir(parents=True)
    if issue != "missing_prompt":
        (root / "t1.attempt-1.prompt.md").write_text("question")
    destination = str(tmp_path if issue == "different_root" else root)
    run = _run(
        grant=grant,
        session_key="default",
        task_id="../t1" if issue == "invalid_id" else "t1",
        dag_nodes_root="" if issue == "no_destination" else destination,
        dag_attempt=0 if issue == "no_destination" else 1,
    )
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(return_value=remote_resume.PickedUp("ok", "recovered")))
    assert await resume_remote.resume_remote_runs(manager) == 0
    assert not manager.announced and remote_runs.pending() == [run] and not keys.result_delivered(grant)
    assert not list(tmp_path.rglob("*.out.md"))


async def test_managed_delivery_retries_after_transient_announcement_error(tmp_path, managed_grant, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    _run(grant=grant)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    monkeypatch.setattr(resume_remote, "_RETRY_DELAYS_S", (0,))
    done = remote_resume.PickedUp("ok", "done")
    reader = AsyncMock(side_effect=[remote_resume.UnreachableError("offline"), done, done])
    monkeypatch.setattr(remote_resume, "pick_up", reader)
    announce = AsyncMock(side_effect=[OSError("temporary"), True])
    monkeypatch.setattr(manager, "_announce_result", announce)
    await resume_remote.resume_remote_runs(manager, retry_managed=True)
    await asyncio.wait_for(asyncio.gather(*resume_remote._TASKS), 2)
    assert announce.await_count == 2
    assert keys.result_delivered(grant) and not remote_runs.pending()


@pytest.mark.parametrize("stop", ["shutdown", "taken", "claimed"])
async def test_retry_respects_shutdown_and_other_owners(tmp_path, managed_grant, monkeypatch, stop):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote

    grant, _ = managed_grant
    run = _run(grant=grant)
    manager = _Manager(_backend(), tmp_path)
    reader = AsyncMock(side_effect=remote_resume.UnreachableError("offline"))
    monkeypatch.setattr(remote_resume, "pick_up", reader)
    proceed = asyncio.Event()

    async def backoff(delay):
        assert delay == resume_remote._RETRY_DELAYS_S[0]
        await proceed.wait()

    monkeypatch.setattr(asyncio, "sleep", backoff)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    await resume_remote.resume_remote_runs(manager, retry_managed=True)
    if stop == "shutdown":
        monkeypatch.setattr(remote, "leaving", lambda: True)
    elif stop == "taken":
        remote_runs.forget(run.task)
    else:
        assert remote_runs.claim(run.task)
    proceed.set()
    await asyncio.wait_for(asyncio.gather(*resume_remote._TASKS), 2)
    assert not manager.announced
    reader.assert_awaited_once()
    assert remote_runs.claim_path(run.task).exists() == (stop == "claimed")


async def test_ready_managed_turn_is_delivered_while_another_is_still_running(tmp_path, monkeypatch, managed_grant):
    from unittest.mock import Mock

    from tests.test_provider_gateway_keys import POLICY, config

    grant, keys = managed_grant
    slow = _run(grant=grant, started=1)
    next_grant = keys.issue(
        grant.plan,
        device=grant.plan.device,
        subject=POLICY.subject,
        dispatch_id="next",
        task="next",
        config=config(apiKey="synthetic-recovery-key"),
        grant_id="next",
        workspace="/workspace",
    ).grant
    ready = _run(grant=next_grant, task="next", task_id="next", handle="other", started=2)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    delivered = asyncio.Event()

    async def pick(run, backend):
        if run == slow:
            await delivered.wait()
        return remote_resume.PickedUp("ok", run.task)

    announce = manager._announce_result

    async def on_answer(*args, **kwargs):
        await announce(*args, **kwargs)
        delivered.set()

    monkeypatch.setattr(manager, "_announce_result", on_answer)
    monkeypatch.setattr(remote_resume, "pick_up", pick)
    assert await asyncio.wait_for(resume_remote.resume_remote_runs(manager), 2) == 2
    assert [r["result"] for r in manager.announced] == [ready.task, slow.task]
    assert not remote_runs.pending()


async def test_managed_prompt_error_is_reported_once_and_acked(tmp_path, monkeypatch, managed_grant):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.node.client import ChannelEndpoint

    grant, keys = managed_grant
    run = _run(grant=grant, received=2, stderr_received=1)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    target = remote.Machine("box", "box", {"user": "test", "host": "example.test"})
    monkeypatch.setattr(remote, "machine", lambda machine: target)
    pool = Mock()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    client = Mock()

    async def attach(machine, task, **kwargs):
        endpoint = ChannelEndpoint(client, 1, target=target, agent=run.agent, task=grant.task)
        endpoint.received, endpoint.stderr_received = 2, 1
        endpoint.grant = grant
        failure = {"code": -32603, "message": "private provider detail", "data": {"payload": "hidden"}}
        endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "id": run.prompt_id, "error": failure}), 3)
        endpoint.exited(1)
        keys.note_result(grant, counts=(endpoint.received, endpoint.stderr_received))
        return endpoint, {"rc": 1}

    pool.attach = AsyncMock(side_effect=attach)
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert await resume_remote.resume_remote_runs(manager) == 0
    pool.attach.assert_awaited_once()
    client.request.assert_not_called()
    (notice,) = manager.announced
    assert notice["status"] == "error" and "-32603" in notice["result"]
    assert "private provider detail" not in notice["result"] and "hidden" not in notice["result"]
    assert not remote_runs.pending()
    assert keys.pending_results(grant.plan.device) == ((grant, 3, 1),)


@pytest.mark.parametrize("outcome", ["exited", "restarted", "missing_stdout", "missing_stderr", "link_lost"])
async def test_managed_exit_without_prompt_reply_requires_complete_streams(
    tmp_path, monkeypatch, managed_grant, outcome
):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.node import protocol
    from raven.node.client import ChannelEndpoint, NodePool

    grant, keys = managed_grant
    run = _run(grant=grant, received=2, stderr_received=1)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    target = remote.Machine("box", "box", {})
    monkeypatch.setattr(remote, "machine", lambda _: target)
    pool = NodePool(strict_host_key=True)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    monkeypatch.setattr(pool, "sync_model_gateway", AsyncMock())

    async def attach(machine, task, **kwargs):
        endpoint = ChannelEndpoint(Mock(), 1, target=target, agent=run.agent, task=task)
        endpoint.received, endpoint.stderr_received = 2, 1
        endpoint.grant, endpoint.keys = grant, keys
        if outcome == "link_lost":
            endpoint.lost("transport closed")
            return endpoint, {"rc": None}
        params = {"channel": 1, "rc": 137, "frames": 2, "stderr_lines": 1}
        if outcome == "restarted":
            params.update(rc=-1, reason="Node restarted")
        if outcome == "missing_stdout":
            params["frames"] = 3
        if outcome == "missing_stderr":
            params["stderr_lines"] = 2
        await pool._notified({1: endpoint}, machine, protocol.AGENT_EXIT, params)
        return endpoint, {"rc": params["rc"]}

    monkeypatch.setattr(pool, "attach", AsyncMock(side_effect=attach))
    terminal = outcome in ("exited", "restarted")
    assert await resume_remote.resume_remote_runs(manager) == int(terminal)
    await asyncio.gather(*pool._sync_tasks)
    assert await resume_remote.resume_remote_runs(manager) == 0
    if terminal:
        pool.attach.assert_awaited_once()
        (notice,) = manager.announced
        assert notice["status"] == "error"
        assert ("exit 137" if outcome == "exited" else "exit -1") in notice["result"]
        assert keys.pending_results(grant.plan.device) == ((grant, 2, 1),)
        assert not remote_runs.pending()
    else:
        assert pool.attach.await_count == 2
        assert not manager.announced and not keys.pending_results(grant.plan.device)
        assert remote_runs.pending() == [run]


async def test_recovery_timeout_change_cannot_cancel_an_accepted_prompt(tmp_path, monkeypatch, managed_grant):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.node.client import ChannelEndpoint

    grant, keys = managed_grant
    run = _run(grant=grant, received=2, stderr_received=1)
    backend = _backend()
    backend.timeout = 1
    manager = _Manager(backend, tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    target = remote.Machine("box", "box", {})
    monkeypatch.setattr(remote, "machine", lambda _: target)
    link = Mock(alive=True, notify=AsyncMock(), request=AsyncMock())
    endpoint = ChannelEndpoint(link, 1, target=target, agent=run.agent, task=run.task)
    endpoint.grant, endpoint.keys = grant, keys
    endpoint.received, endpoint.stderr_received = 2, 1
    pool = Mock(attach=AsyncMock(return_value=(endpoint, {"rc": None})))
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: pool)
    deadline = Mock(return_value=0)
    monkeypatch.setattr(remote_resume, "_prompt_deadline", deadline)
    waiting = asyncio.Event()
    read = endpoint.readline

    async def reading():
        waiting.set()
        return await read()

    monkeypatch.setattr(endpoint, "readline", reading)
    task = asyncio.create_task(resume_remote.resume_remote_runs(manager))
    await asyncio.wait_for(waiting.wait(), timeout=3)
    endpoint.detach("offline")
    await asyncio.sleep(0)
    await endpoint.reattach(link, 2)
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Returned."}}
    params = {"sessionId": run.session_id, "update": update}
    endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": params}), 3)
    endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "id": run.prompt_id, "result": {"stopReason": "end_turn"}}), 4)
    endpoint.exited(0)
    assert await asyncio.wait_for(task, timeout=3) == 1
    deadline.assert_not_called()
    link.notify.assert_not_called()
    link.request.assert_not_called()
    assert manager.announced[0]["result"].startswith("Returned.")


@pytest.mark.parametrize("named", [False, True])
async def test_managed_announcement_retry_never_finishes_a_newer_spawn(tmp_path, monkeypatch, managed_grant, named):
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    _run(grant=grant, origin={"node_id": "old"} if named else None)
    old = _open_record(tmp_path, node_id="old")
    manager = _Manager(_backend(), tmp_path)
    registry = _Registry()
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(return_value=remote_resume.PickedUp("ok", "old answer")))
    monkeypatch.setattr(manager, "_announce_result", AsyncMock(side_effect=[OSError("temporary"), True]))

    assert not await resume_remote.resume_remote_runs(manager)
    assert old.file("out.md").read_text() == "old answer"
    assert not keys.result_delivered(grant)
    assert remote_runs.pending()[0].origin["node_id"] == "old"
    new = _open_record(tmp_path, node_id="new")
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert not new.file("out.md").exists()
    assert new.read_meta()["status"] == "running"
    assert manager.finalized == ["old"]
    assert manager._announce_result.await_args.kwargs["record_path"] == str(old.file("out.md"))
    assert len(registry.statuses) == 1
    assert keys.result_delivered(grant)


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("status", ["ok", "error"])
async def test_managed_record_write_failure_keeps_result_pending(tmp_path, monkeypatch, managed_grant, direct, status):
    from unittest.mock import AsyncMock, Mock

    grant, keys = managed_grant
    run = _run(grant=grant, session_key="default")
    suffix = "out.md" if status == "ok" else "error.md"
    if direct:
        record = DirectChatRecord.open(tmp_path, agent=run.agent, handle=run.handle, task_id=run.task_id, task="hi")
        output = record.dir / suffix
    else:
        output = _open_record(tmp_path).file(suffix)
    manager = _Manager(_backend(), tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(return_value=remote_resume.PickedUp(status, "answer")))
    write = Path.write_text

    def blocked(path, *args, **kwargs):
        if path == output:
            raise OSError("disk full")
        return write(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "write_text", blocked)
        assert not await resume_remote.resume_remote_runs(manager)
    assert not output.exists() and not keys.result_delivered(grant) and remote_runs.pending()
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert output.read_text() == ("answer" if status == "ok" else "Error: answer")
    assert not manager.announced and keys.result_delivered(grant)


@pytest.mark.parametrize("direct", [True, False])
async def test_managed_recovery_saves_uncapped_output_and_announces_short_reply(
    tmp_path, managed_grant, monkeypatch, direct
):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import remote
    from raven.node.client import ChannelEndpoint

    grant, keys = managed_grant
    run = _run(grant=grant)
    if direct:
        record = DirectChatRecord.open(tmp_path, agent=run.agent, handle=run.handle, task_id=run.task_id, task="hi")
        output = record.dir / "out.md"
    else:
        output = _open_record(tmp_path).file("out.md")
    backend = _backend()
    backend.max_output_chars = 256
    manager = _Manager(backend, tmp_path)
    monkeypatch.setattr(resume_remote, "get_registry", _Registry)
    target = remote.Machine("box", "box", {})
    monkeypatch.setattr(remote, "machine", lambda _: target)
    endpoint = ChannelEndpoint(Mock(), 1, target=target, agent=run.agent, task=run.task)
    endpoint.grant = grant
    reply = "a" * 5000 + "TAIL"
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}}
    params = {"sessionId": run.session_id, "update": update}
    endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": params}), 1)
    endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "id": run.prompt_id, "result": {"stopReason": "end_turn"}}), 2)
    endpoint.exited(0)
    keys.note_result(grant, counts=(2, 0))
    link = Mock(attach=AsyncMock(return_value=(endpoint, {"rc": 0})))
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", lambda: link)
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert output.read_text() == reply
    assert "Output truncated" in manager.announced[0]["result"]
    assert "TAIL" not in manager.announced[0]["result"]
    assert keys.result_delivered(grant)


@pytest.mark.parametrize("scenario", ["success", "failure", "new_attempt", "new_owner", "unreadable", "retry"])
async def test_managed_dag_recovery_publishes_the_current_attempt_before_ack(
    tmp_path, managed_grant, monkeypatch, scenario
):
    from unittest.mock import AsyncMock, Mock

    from raven.agent.subagent.dag_store import REGISTRY_FILENAME, DagRunStore, index_guard, read_session_nodes
    from raven.agent.subagent.history import session_history_root
    from raven.agent.subagent.instances import InstanceRegistry
    from raven.agent.subagent.prompt_backend import LocalFileBackend

    grant, keys = managed_grant
    root = nodes_root(tmp_path)
    history = str(session_history_root(tmp_path))
    backend = LocalFileBackend()
    store = DagRunStore(backend, history + "/mas_dag", "owner", str(root), history)
    async with index_guard(history):
        await store.record_nodes(["t1", "t2"])
    await store.write_text(store.attempt_prompt_path("t1", 1), "question")
    if scenario == "new_attempt":
        await store.write_text(store.attempt_prompt_path("t1", 2), "again")
    if scenario == "unreadable":
        (Path(history) / REGISTRY_FILENAME).write_text("broken")
    owner = "original" if scenario == "new_owner" else "owner"
    run = _run(grant=grant, dag_nodes_root=str(root), dag_attempt=1, dag_run_id=owner)
    manager = _Manager(_backend(), tmp_path)
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.upsert_dag_node(run.session_key, "owner", "t1", run.agent, "running", attempt_agents=[run.agent])
    monkeypatch.setattr(resume_remote, "get_registry", lambda: registry)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    status = "error" if scenario == "failure" else "ok"
    monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(return_value=remote_resume.PickedUp(status, "answer")))
    if scenario in {"new_owner", "unreadable"}:
        assert not await resume_remote.resume_remote_runs(manager)
        assert not keys.result_delivered(grant) and not manager.announced and remote_runs.pending()
        assert not list(root.glob("*.out.md"))
        return
    if scenario == "retry":
        with monkeypatch.context() as mp:
            mp.setattr(registry, "upsert_dag_nodes", AsyncMock(return_value=False))
            assert not await resume_remote.resume_remote_runs(manager)
        assert not keys.result_delivered(grant) and not manager.announced
    assert await resume_remote.resume_remote_runs(manager) == 1
    nodes = await read_session_nodes(backend, history)
    expected = {"new_attempt": "running", "failure": "failed"}.get(scenario, "completed")
    assert nodes.state == {"t1": expected, "t2": "running"}
    assert nodes.is_readable("t1") == (expected == "completed")
    (row,) = registry.list_instances(run.session_key)
    assert row["status"] == expected and row["attemptAgents"] == [run.agent]
    assert keys.result_delivered(grant)


@pytest.mark.parametrize("dag", [False, True])
def test_managed_tracker_persists_identity_before_prompt(tmp_path, managed_grant, dag):
    from raven.agent.subagent import activity
    from raven.agent.subagent.live_control import LiveDelegation, controlling

    grant, keys = managed_grant
    endpoint = SimpleNamespace(task=grant.task, watchers=[], grant=grant, keys=keys)
    client = SimpleNamespace(endpoint=endpoint, next_request_id=2)
    connection = SimpleNamespace(initialize={}, launch_key="k", config_key="c")
    backend = _backend()
    with activity.collecting() as did, controlling(did, LiveDelegation("original", backend.name, "h", lambda: None)):
        if dag:
            did.managed_result = activity.DeferredResult("tui:s1", "t1", str(nodes_root(tmp_path)), 2, "the-run")
        tracker = backend._track_on_machine(
            client, connection, session_id="s", skey="tui:s1", handle="h", task_id="t1", session_cwd="/work"
        )
        assert tracker is not None
        backend._untrack(client, tracker, keep=True)
    (run,) = remote_runs.pending()
    assert run.prompt_id == 0
    if dag:
        assert (run.dag_run_id, run.dag_attempt) == ("the-run", 2)
        assert run.origin is None
    else:
        assert run.origin == {"agent": backend.name, "node_id": "original"}
        assert run.dag_run_id == ""


@pytest.mark.parametrize("failure", ["archive", "index"])
async def test_managed_spawn_repairs_failed_persistence_without_repeating_its_announcement(
    tmp_path, managed_grant, monkeypatch, failure
):
    from unittest.mock import Mock

    from raven.agent.subagent import manager as manager_mod
    from raven.agent.subagent.backends.base import clamp_output
    from raven.agent.subagent.dag_store import read_session_nodes
    from raven.agent.subagent.history import session_history_root
    from raven.agent.subagent.prompt_backend import LocalFileBackend

    grant, keys = managed_grant
    manager = manager_mod.SubagentManager(provider=SimpleNamespace(), workspace=tmp_path, model="test")
    output = "A" * 5000 + "TAIL"
    origin = {"channel": "tui", "chat_id": "s1", "session_key": "tui:s1", "agent": "stub@box"}
    session_dir = manager.session_dir_for("tui:s1")
    saved = nodes_root(session_dir) / "t1.out.md"
    submitted = []
    manager.set_submit(submitted.append)
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())

    class Managed:
        streams = False

        async def run(self, task, *, task_id, reported_by_caller=False, **kwargs):
            assert reported_by_caller
            _run(grant=grant, task_id=task_id, origin={"node_id": task_id})
            keys.note_result(grant, counts=(4, 2))
            return await clamp_output(output, 256, agent="stub@box")

    monkeypatch.setattr(manager, "_resolve_backend", lambda agent: Managed())
    write = Path.write_text

    def disk(path, *args, **kwargs):
        if path == saved:
            raise OSError("disk full")
        return write(path, *args, **kwargs)

    with monkeypatch.context() as blocked:
        if failure == "archive":
            blocked.setattr(Path, "write_text", disk)
        else:
            blocked.setattr(manager_mod, "publish_spawn_outcome", Mock(side_effect=OSError("disk full")))
        await manager._run_subagent_inner("t1", "find", "find", origin, object(), manager.provider, manager.model)
    assert len(submitted) == 1 and "Output truncated" in submitted[0].text
    assert not keys.result_delivered(grant) and remote_runs.pending()[0].announcement_sent

    async def recover(*args):
        return remote_resume.PickedUp("ok", await clamp_output(output, 256, agent="stub@box"))

    recovered = _Manager(_backend(), session_dir)
    recovered._finalize_node_claim = manager._finalize_node_claim
    monkeypatch.setattr(remote_resume, "pick_up", recover)
    assert await resume_remote.resume_remote_runs(recovered) == 1
    assert not recovered.announced and keys.result_delivered(grant)
    assert saved.read_text() == output
    nodes = await read_session_nodes(LocalFileBackend(), str(session_history_root(session_dir)))
    assert nodes.is_readable("t1")


@pytest.mark.parametrize("fault", ["manifest", "index", "none"])
async def test_managed_dag_ack_waits_for_the_node_index(tmp_path, managed_grant, monkeypatch, fault):
    from unittest.mock import AsyncMock, Mock

    from raven.agent.subagent import activity, dag_runner
    from raven.agent.subagent.dag_graph import parse_dag_spec
    from raven.agent.subagent.dag_store import DagRunStore, read_session_nodes
    from raven.agent.subagent.history import session_history_root
    from raven.agent.subagent.prompt_backend import LocalFileBackend

    grant, keys = managed_grant
    root = nodes_root(tmp_path)
    history = str(session_history_root(tmp_path))
    backend = LocalFileBackend()
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())

    class Managed:
        async def run(self, prompt, **kwargs):
            owner = activity.current().managed_result
            run = _run(grant=grant, dag_nodes_root=str(root), dag_attempt=owner.attempt, dag_run_id=owner.run_id)
            assert remote_runs.claim(run.task)
            with remote_runs.report_on_return(owner) as hold:
                assert hold(run)
                return "saved"

    graph = parse_dag_spec(
        {
            "task_summary": "test",
            "nodes": [{"id": "t1", "subagent": "agent", "node_summary": "test", "prompt_template": "go"}],
        }
    )
    run = dag_runner.run_dag(
        graph,
        resolve=lambda node: Managed(),
        backend=backend,
        workdir=str(tmp_path),
        run_root=history + "/mas_dag",
        nodes_root=str(root),
        history_root=history,
        session_key="tui:s1",
    )
    if fault == "none":
        await run
    else:
        method = "write_manifest" if fault == "manifest" else "record_outcome"
        monkeypatch.setattr(DagRunStore, method, AsyncMock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            await run
        assert not keys.result_delivered(grant) and remote_runs.pending()
        assert not remote_runs.claim_path(grant.task).exists()
        monkeypatch.setattr(remote_resume, "pick_up", AsyncMock(return_value=remote_resume.PickedUp("ok", "saved")))
        assert await resume_remote.resume_remote_runs(_Manager(_backend(), tmp_path)) == 1
    nodes = await read_session_nodes(backend, history)
    assert nodes.is_readable("t1")
    assert keys.result_delivered(grant) and not remote_runs.pending()


@pytest.mark.parametrize("missing", [True, False])
async def test_managed_routed_direct_turn_waits_for_its_entry(tmp_path, managed_grant, monkeypatch, missing):
    from unittest.mock import AsyncMock, Mock

    from raven.agent.subagent import activity

    grant, keys = managed_grant
    runtime = _backend()
    endpoint = SimpleNamespace(task=grant.task, watchers=[], grant=grant, keys=keys)
    client = SimpleNamespace(endpoint=endpoint, next_request_id=3)
    connection = SimpleNamespace(initialize={}, launch_key="k", config_key="c")
    with activity.collecting(live_key="direct", instance=("tui:s1", "Design", "h"), prompt="hello") as did:
        did.managed_result = activity.DeferredResult("tui:s1", "t1")
        tracker = runtime._track_on_machine(
            client, connection, session_id="s", skey="tui:s1", handle="h", task_id="t1", session_cwd="/work"
        )
        tracker.prompt_sent(3)
        runtime._untrack(client, tracker, keep=True)
    (run,) = remote_runs.pending()
    assert run.direct_agent == "Design" and run.agent == runtime.name
    manager = _Manager(runtime, tmp_path)
    wrong = DirectChatRecord.open(tmp_path, agent=runtime.name, handle="h", task_id="t1", task="other")
    monkeypatch.setattr(resume_remote, "_pick_up", AsyncMock(return_value=remote_resume.PickedUp("ok", "result")))
    monkeypatch.setattr("raven.ops.remote_path.gateway_nodes", Mock())
    if missing:
        assert not await resume_remote.resume_remote_runs(manager)
        assert not keys.result_delivered(grant) and not manager.announced
    right = DirectChatRecord.open(tmp_path, agent="Design", handle="h", task_id="t1", task="hello")
    assert await resume_remote.resume_remote_runs(manager) == 1
    assert keys.result_delivered(grant) and not remote_runs.pending()
    assert right.meta().status == "completed" and (right.dir / "out.md").read_text() == "result"
    assert wrong.meta().status == "running" and not (wrong.dir / "out.md").exists()
    assert manager.announced[0]["origin"]["agent"] == "Design"
