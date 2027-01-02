"""raven.acp_client.remote_resume: the reply a turn left on a machine owes, read off the machine's daemon."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from raven.acp_client import client as client_mod
from raven.acp_client import remote_resume, remote_runs
from raven.acp_client.acp_agent import AcpAgentBackend
from raven.acp_client.pool import close_pool, get_pool
from raven.ops import remote_path
from tests.test_acp_client_resume import _Pipe
from tests.test_node_client import row

HOST, PORT = "203.0.113.7", 58717


@pytest.fixture(autouse=True)
def _machines(tmp_path, monkeypatch):
    registry = tmp_path / "connections.json"
    registry.write_text(json.dumps({"connections": [row()]}), encoding="utf-8")
    monkeypatch.setenv("RAVEN_CONNECTIONS", str(registry))
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(remote_path, "_NODES", None)


@pytest.fixture
async def _pool():
    yield get_pool()
    await close_pool()


class _Link:
    """A node pool with one task, whose attach hands over a pipe the test speaks the agent's part into."""

    def __init__(self, *, tasks: list[dict[str, Any]] | None = None, rc: int | None = None) -> None:
        self.rows = tasks if tasks is not None else [{"task": "stub@box-1", "state": "running"}]
        self.rc = rc
        self.pipe = _Pipe()
        self.attached: list[tuple[str, str, int, int]] = []
        self.refuse: Exception | None = None

    async def tasks(self, machine_id: str) -> list[dict[str, Any]]:
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows

    async def attach(self, machine_id: str, task: str, *, name: str, after: int = 0, stderr_after: int = 0):
        if self.refuse is not None:
            raise self.refuse
        self.attached.append((machine_id, task, after, stderr_after))
        return self.pipe, {"pid": 7, "frames": 9, "replayed": 0, "rc": self.rc}


def _run(**kw) -> remote_runs.RemoteRun:
    fields = dict(
        machine="box",
        task="stub@box-1",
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
        session_cwd="/home/worker/raven-work/t1",
        stateful=False,
        received=5,
    )
    fields.update(kw)
    return remote_runs.RemoteRun(**fields)


def _backend() -> AcpAgentBackend:
    return AcpAgentBackend(name="stub@box", command="stub", machine="box")


def _chunk(text: str, session: str = "sess-1") -> dict[str, Any]:
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": update}}


async def test_the_reply_is_read_off_the_frames_the_other_process_never_saw_and_the_agent_is_the_pool_s(_pool):
    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    assert link.attached == [("box", "stub@box-1", 5, 0)], "from the frame the other process last read"
    link.pipe.says(_chunk("po"))
    link.pipe.says(_chunk("ng"))
    link.pipe.says(_chunk("not mine", session="other"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "ok" and picked.stop_reason == "end_turn"
    assert picked.reply.startswith("pong\n\n[raven] Ran on machine 'Lab box' (box), in scp://worker@")
    assert (
        "picked up after this computer restarted" in picked.reply and "deliver_files fetches one by it" in picked.reply
    )
    (connection,) = _pool.connections("stub@box")
    assert connection.client.endpoint is link.pipe and connection.client.next_request_id == 4 + remote_resume._ID_ROOM
    assert connection.initialize == {} and connection.launch_key == "k"


async def test_a_pick_up_asks_the_stderr_from_the_line_the_record_kept_as_the_prompt_went_out(_pool):
    """An ACP agent is one task across every prompt its process is sent: the earlier prompts' stderr is not
    read again into this turn's tail and journal."""
    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(stderr_received=12), _backend(), pool=link))
    await asyncio.sleep(0.05)
    assert link.attached == [("box", "stub@box-1", 5, 12)]
    link.pipe.says(_chunk("pong"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "ok" and picked.reply.startswith("pong")


async def test_a_turn_cut_short_is_marked_partial_as_a_turn_ended_here_would_be(_pool):
    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("half"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "max_tokens"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "ok" and picked.reply.startswith("half\n\n[raven] stub@box stopped before finishing")


async def test_a_picked_up_copilot_reply_that_is_its_providers_refusal_is_an_error(_pool):
    """The pick-up reports a left run the way the turn would have ended here, and
    a Copilot turn whose whole reply is its provider's refusal fails here."""
    link = _Link()
    backend = AcpAgentBackend(name="stub@box", command="stub", machine="box", preset="github_copilot")
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), backend, pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("Error: 402 Your credit balance is too low. Please add credits."))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "error"
    assert "for want of credit" in picked.reply


async def test_a_picked_up_refusal_after_an_earlier_message_is_an_error(_pool):
    """Read off the reply the pick-up hands back, the last message, as a turn
    ended here is: the turn's text joined opens with the narration."""
    link = _Link()
    backend = AcpAgentBackend(name="stub@box", command="stub", machine="box", preset="github_copilot")
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), backend, pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("I'll read the README."))
    for update in (
        {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "cat README.md", "status": "pending"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"},
    ):
        link.pipe.says(
            {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": update}}
        )
    link.pipe.says(_chunk("Error: 402 Your credit balance is too low. Please add credits."))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "error"
    assert "for want of credit" in picked.reply


async def test_a_machine_that_cannot_be_asked_or_a_link_that_cannot_attach_keeps_the_record(_pool):
    link = _Link(tasks=remote_path.NodeCallError("the Raven node on machine 'Lab box' (box) did not answer"))
    with pytest.raises(remote_resume.UnreachableError, match="did not answer"):
        await remote_resume.pick_up(_run(), _backend(), pool=link)

    link = _Link()
    link.refuse = remote_path.NodeCallError("the Raven node on machine 'Lab box' (box) did not answer agent/attach")
    with pytest.raises(remote_resume.UnreachableError, match="agent/attach"):
        await remote_resume.pick_up(_run(), _backend(), pool=link)

    with pytest.raises(remote_resume.UnreachableError, match="does not reach registered machines"):
        await remote_resume.pick_up(_run(), _backend(), pool=None)


async def test_a_run_the_machine_no_longer_has_or_never_got_a_prompt_for_is_an_error_without_an_attach(_pool):
    link = _Link(tasks=[])
    picked = await remote_resume.pick_up(_run(), _backend(), pool=link)
    assert picked.status == "error" and "no longer has the run of 'stub@box' (task stub@box-1)" in picked.reply

    link = _Link()
    picked = await remote_resume.pick_up(_run(prompt_id=0), _backend(), pool=link)
    assert picked.status == "error" and "ended before its prompt was sent" in picked.reply
    assert link.attached == []

    link = _Link()
    link.refuse = remote_path.NodeCallError("machine 'Lab box' (box) no longer runs 'stub@box' (task stub@box-1): gone")
    picked = await remote_resume.pick_up(_run(), _backend(), pool=link)
    assert picked.status == "error" and picked.reply.startswith("machine 'Lab box' (box) no longer runs")


async def test_an_unregistered_machine_is_an_error_in_one_sentence(_pool):
    picked = await remote_resume.pick_up(_run(machine="nobox"), _backend(), pool=_Link())

    assert picked.status == "error" and "cannot be picked up" in picked.reply and "nobox" in picked.reply


async def test_eof_during_pickup_preserves_the_unknown_prompt_despite_an_attached_exit_code(_pool):
    link = _Link(rc=137)
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("started"))
    await link.pipe.end()

    with pytest.raises(remote_resume.UnreachableError, match="failed before its prompt settled"):
        await asyncio.wait_for(picking, timeout=5)
    assert not _pool.connections("stub@box")


@pytest.mark.parametrize("cancel_result", ["settled", "no_reply", "stalled_write", "connection_drop"])
@pytest.mark.parametrize("pooled", [True, False])
async def test_pickup_timeout_cancels_the_turn_and_evicts_an_unsettled_connection(
    _pool, monkeypatch, cancel_result, pooled
):
    from raven.acp_client import remote

    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    backend = _backend()
    live = None
    if not pooled:
        live, _ = await _pool.adopt(
            name="stub@box",
            endpoint=_Pipe(),
            initialize={},
            launch="k",
            config="c",
            next_id=1,
            cwd=remote.root_of(backend.remote_cwd),
            machine="box",
        )
    link = _Link()
    write = link.pipe.write

    async def cancel(data: bytes) -> None:
        await write(data)
        if cancel_result == "stalled_write":
            await asyncio.Event().wait()
        elif cancel_result == "settled":
            link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "cancelled"}})
        elif cancel_result == "connection_drop":
            await link.pipe.end()

    monkeypatch.setattr(link.pipe, "write", cancel)
    backend.timeout = 0.05
    if cancel_result == "settled":
        picked = await asyncio.wait_for(remote_resume.pick_up(_run(), backend, pool=link), timeout=1)
        assert picked.status == "error" and "was waited out" in picked.reply
    else:
        with pytest.raises(remote_resume.UnreachableError, match="cancel did not settle"):
            await asyncio.wait_for(remote_resume.pick_up(_run(), backend, pool=link), timeout=1)

    assert link.pipe.written == [{"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "sess-1"}}]
    if pooled:
        assert bool(_pool.connections(backend.name)) == (cancel_result == "settled")
    else:
        assert _pool.connections(backend.name) == [live]
        assert live.alive
    assert (link.pipe.returncode is None) == (pooled and cancel_result == "settled")


@pytest.mark.parametrize("connection_drop", [False, True])
async def test_unsettled_pickup_keeps_the_recovery_record_without_retrying_in_the_same_pass(
    _pool, monkeypatch, connection_drop
):
    from raven.agent.subagent import resume_remote

    run = _run()
    remote_runs.record(run)
    link = _Link()
    if connection_drop:
        write = link.pipe.write

        async def cancel(data: bytes) -> None:
            await write(data)
            await link.pipe.end()

        monkeypatch.setattr(link.pipe, "write", cancel)
    backend = _backend()
    backend.timeout = 0.05
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    monkeypatch.setattr(resume_remote, "_backend_of", lambda manager, run: backend)
    monkeypatch.setattr(remote_path, "nodes", lambda: link)
    concluded = []

    async def conclude(*args):
        concluded.append(args)
        return True

    monkeypatch.setattr(resume_remote, "_conclude", conclude)

    assert await asyncio.wait_for(resume_remote.resume_remote_runs(object()), timeout=1) == 0
    assert concluded == []
    assert remote_runs.pending() == [run]
    assert len(link.attached) == 1
    assert not _pool.connections(backend.name)
    assert link.pipe.returncode == 0
    assert remote_runs.claim(run.task), "the failed pickup must release its claim"
    remote_runs.release(run.task)


@pytest.mark.parametrize("cancel_outcome", ["stalled_write", "no_reply", "eof"])
async def test_a_stalled_cancel_preserves_both_recovery_records_on_a_shared_client(_pool, monkeypatch, cancel_outcome):
    first = _run()
    second = _run(task="stub@box-2", session_id="sess-2", prompt_id=4)
    for run in (first, second):
        remote_runs.record(run)
    link = _Link(tasks=[{"task": first.task}, {"task": second.task}])
    connection, _ = await _pool.adopt(
        name=first.agent, endpoint=link.pipe, initialize={}, launch="k", config="c", next_id=1000
    )

    async def adopt(**kwargs):
        return connection, True

    write = link.pipe.write

    async def cancel(data: bytes) -> None:
        await write(data)
        if cancel_outcome == "stalled_write":
            await asyncio.Event().wait()
        elif cancel_outcome == "eof":
            await link.pipe.end()

    monkeypatch.setattr(_pool, "adopt", adopt)
    monkeypatch.setattr(link.pipe, "write", cancel)
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    short = _backend()
    short.timeout = 0.05
    long = _backend()
    long.timeout = 5
    results = await asyncio.wait_for(
        asyncio.gather(
            remote_resume.pick_up(first, short, pool=link),
            remote_resume.pick_up(second, long, pool=link),
            return_exceptions=True,
        ),
        timeout=1,
    )

    assert all(isinstance(result, remote_resume.UnreachableError) for result in results), results
    assert {run.task for run in remote_runs.pending()} == {first.task, second.task}
    assert not _pool.connections(first.agent)
    assert not connection.client.busy
    assert not connection.client.take_unsettled_cancel(first.session_id)
    assert not connection.client.take_unsettled_cancel(second.session_id)
    assert link.pipe.returncode == 0
    assert link.pipe.written == [
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": first.session_id}}
    ]


async def test_a_turn_that_said_nothing_is_an_error_that_names_where_its_frames_are(_pool):
    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "error" and "ended its turn with no content" in picked.reply
    assert "task stub@box-1" in picked.reply


async def test_a_pick_up_beside_a_live_connection_of_the_name_closes_its_own_afterwards(_pool):
    from raven.acp_client import remote

    live, _ = await _pool.adopt(
        name="stub@box",
        endpoint=_Pipe(),
        initialize={},
        launch="k",
        config="c",
        next_id=1,
        cwd=remote.root_of(None),
        machine="box",
    )
    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("pong"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)

    assert picked.status == "ok"
    assert _pool.connections("stub@box") == [live], "the live connection stays the pool's"
    assert link.pipe.returncode == 0, "the pick-up's own connection was closed"


def _pre_fix_launch_key(*, command: str, cwd: str, env: dict[str, str], machine: str) -> str:
    """``launch_key`` as the base revision computed it: over ``cwd`` exactly as written.

    A record left by that revision hashes its raw ``remoteCwd`` spelling, before
    any slot normalization, so a test that reuses today's function to build an
    "old" record is not testing an old record at all.
    """
    import hashlib

    params = {"command": command, "cwd": cwd, "env": env, "binding": {}, "machine": machine}
    return hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


async def test_pre_fix_remote_run_without_launch_cwd_adopts_into_backend_root_slot(_pool):
    """A pre-fix RemoteRun with empty launch_cwd falls back to remote.root_of(backend.remote_cwd)
    so the adopted connection matches the next acquire() slot.

    The record's keys are the real old shape: hashed from the raw ``remoteCwd``
    ``/srv/a/../app``, not from the fallback root computed with today's key.
    """
    from raven.acp_client import remote
    from raven.acp_client.pool import launch_key

    backend = AcpAgentBackend(name="stub@box", command="stub", machine="box", remote_cwd="/srv/a/../app")
    expected_root = remote.root_of(backend.remote_cwd)
    assert expected_root == "/srv/a/../app"
    lkey = _pre_fix_launch_key(command="stub", cwd="/srv/a/../app", env={}, machine="box")
    ckey = lkey
    assert launch_key(command="stub", cwd=expected_root, env={}, machine="box") == lkey, (
        "a parent segment must keep the spelling the old record hashed, or adoption relaunches"
    )
    link = _Link()
    picking = asyncio.ensure_future(
        remote_resume.pick_up(
            _run(launch_cwd="", launch_key=lkey, config_key=ckey),
            backend,
            pool=link,
        )
    )
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("pong"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)
    assert picked.status == "ok"

    launched = False

    async def _unexpected_launcher():
        nonlocal launched
        launched = True
        return _Pipe()

    reused = await _pool.acquire(
        name="stub@box",
        command="stub",
        cwd=expected_root,
        cwd_pinned=True,
        env={},
        machine="box",
        launcher=_unexpected_launcher,
    )
    assert not launched
    assert reused.client.endpoint is link.pipe
    assert len(_pool.connections("stub@box")) == 1


async def test_a_connection_closed_while_this_computer_is_leaving_keeps_the_record(_pool):
    """The stop that closes the pools lands under a pick-up: the run is the next start's, not an error."""
    from raven.acp_client import remote

    link = _Link()
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), _backend(), pool=link))
    await asyncio.sleep(0.05)
    remote.leave_agents_running()
    try:
        await link.pipe.end()
        with pytest.raises(remote_resume.UnreachableError, match="stopped while the run of 'stub@box'"):
            await asyncio.wait_for(picking, timeout=5)
    finally:
        remote.staying()


async def test_a_connection_dead_before_the_prompt_waiter_reports_the_attached_exit_code(_pool, monkeypatch):
    link = _Link(rc=137)
    await link.pipe.end()
    monkeypatch.setattr(client_mod.AcpClient, "alive", property(lambda self: False))

    picked = await asyncio.wait_for(remote_resume.pick_up(_run(), _backend(), pool=link), timeout=5)

    assert picked.status == "error" and "exit 137" in picked.reply


async def test_a_failing_teardown_never_replaces_the_unreachable_outcome_of_an_unpooled_pickup(_pool, monkeypatch):
    from raven.acp_client import remote

    backend = _backend()
    live, _ = await _pool.adopt(
        name="stub@box",
        endpoint=_Pipe(),
        initialize={},
        launch="k",
        config="c",
        next_id=1,
        cwd=remote.root_of(backend.remote_cwd),
        machine="box",
    )
    link = _Link()

    async def broken_end() -> None:
        raise OSError("teardown failed")

    monkeypatch.setattr(link.pipe, "end", broken_end)
    backend.timeout = 0.05
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    monkeypatch.setattr(link.pipe, "write", lambda data: asyncio.Event().wait())

    with pytest.raises(remote_resume.UnreachableError, match="cancel did not settle"):
        await asyncio.wait_for(remote_resume.pick_up(_run(), backend, pool=link), timeout=2)
    assert _pool.connections(backend.name) == [live]
    assert live.alive


async def test_a_failing_teardown_keeps_a_successful_pick_up_outcome(_pool, monkeypatch):
    from raven.acp_client import remote

    backend = _backend()
    live, _ = await _pool.adopt(
        name="stub@box",
        endpoint=_Pipe(),
        initialize={},
        launch="k",
        config="c",
        next_id=1,
        cwd=remote.root_of(backend.remote_cwd),
        machine="box",
    )
    link = _Link()

    async def broken_end() -> None:
        link.pipe.returncode = 0
        raise OSError("teardown failed")

    monkeypatch.setattr(link.pipe, "end", broken_end)
    picking = asyncio.ensure_future(remote_resume.pick_up(_run(), backend, pool=link))
    await asyncio.sleep(0.05)
    link.pipe.says(_chunk("pong"))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})

    picked = await asyncio.wait_for(picking, timeout=5)
    assert picked.status == "ok" and picked.reply.startswith("pong")
    assert _pool.connections(backend.name) == [live]
    assert live.alive


async def test_close_still_fails_pending_waiters_when_the_endpoint_cannot_be_ended(_pool, monkeypatch):
    pipe = _Pipe()
    connection, _ = await _pool.adopt(name="stub@box", endpoint=pipe, initialize={}, launch="k", config="c", next_id=1)
    client = connection.client

    async def broken_end() -> None:
        raise OSError("teardown failed")

    monkeypatch.setattr(pipe, "end", broken_end)
    waiting = asyncio.ensure_future(client.await_response(3, method="session/prompt", session="sess-1"))
    await asyncio.sleep(0.05)
    with pytest.raises(OSError, match="teardown failed"):
        await client.close()

    with pytest.raises(client_mod.AcpConnectionError):
        await asyncio.wait_for(waiting, timeout=1)
    assert client.take_unsettled_cancel("sess-1")


@pytest.mark.parametrize("answered", [True, False])
async def test_failed_tool_requires_a_subsequent_answer_on_replay(_pool, answered):
    link = _Link()
    link.pipe.says(_chunk("I will read the document."))
    for update in (
        {"sessionUpdate": "tool_call", "toolCallId": "read", "title": "Read", "kind": "read"},
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "read",
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Error: no file"}}],
        },
    ):
        link.pipe.says(
            {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": update}}
        )
    if answered:
        link.pipe.says(_chunk("The document was missing."))
    link.pipe.says({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})
    picked = await asyncio.wait_for(remote_resume.pick_up(_run(), _backend(), pool=link), timeout=5)
    if answered:
        assert picked.status == "ok" and picked.reply.startswith("The document was missing.")
    else:
        assert picked.status == "error" and "Error: no file" in picked.reply
