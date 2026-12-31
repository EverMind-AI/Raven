"""AcpClient: what a connection taken over from a process before this one needs -- ids to go on from, an answer to await, the id of what goes out."""

from __future__ import annotations

import asyncio
import gc
import json
from typing import Any

import pytest

from raven.acp_client import client as client_mod
from raven.acp_client import remote
from raven.acp_client.client import AcpClient
from raven.acp_client.protocol import AcpConnectionError, AcpRemoteError, AcpTimeoutError


class _Pipe:
    """An endpoint fed by the test: what the agent says goes in, what raven says comes out."""

    pid = 1

    def __init__(self) -> None:
        self._in: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._err: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.written: list[dict[str, Any]] = []
        self.returncode: int | None = None
        self._done = asyncio.Event()

    def describe(self) -> str:
        return "a pipe"

    async def write(self, data: bytes) -> None:
        self.written.append(json.loads(data.decode().strip()))

    async def readline(self) -> bytes:
        item = await self._in.get()
        return b"" if item is None else item

    async def readerr(self) -> bytes:
        item = await self._err.get()
        return b"" if item is None else item

    async def end(self) -> None:
        self.returncode = 0
        self._in.put_nowait(None)
        self._err.put_nowait(None)
        self._done.set()

    async def wait(self) -> int | None:
        await self._done.wait()
        return self.returncode

    def ended(self) -> str | None:
        return None

    def release(self) -> None:
        pass

    def says(self, frame: dict[str, Any]) -> None:
        self._in.put_nowait(json.dumps(frame).encode() + b"\n")


@pytest.fixture
async def pipe():
    endpoint = _Pipe()
    client = AcpClient.over(endpoint, name="taken-over")
    yield endpoint, client
    await client.close()


async def test_a_prompt_without_timeout_waits_indefinitely_until_answered(pipe):
    endpoint, client = pipe
    waiting = asyncio.create_task(client.request("session/prompt", {"sessionId": "s1"}))
    await asyncio.sleep(0.15)
    assert not waiting.done()
    endpoint.says({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}})
    assert await waiting == {"stopReason": "end_turn"}
    assert not client.prompting


@pytest.mark.parametrize("response", ["result", "error", "connection_drop"])
async def test_cancel_settlement_requires_an_agent_prompt_response(pipe, monkeypatch, response):
    endpoint, client = pipe
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    write = endpoint.write

    async def cancel(data: bytes) -> None:
        await write(data)
        frame = json.loads(data)
        if frame["method"] != "session/cancel":
            return
        if response == "connection_drop":
            await endpoint.end()
        elif response == "error":
            endpoint.says({"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "cancelled"}})
        else:
            endpoint.says({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "cancelled"}})

    monkeypatch.setattr(endpoint, "write", cancel)
    with pytest.raises(AcpTimeoutError):
        await asyncio.wait_for(
            client.request("session/prompt", {"sessionId": "s1"}, timeout=0.05, cancel_session="s1"),
            timeout=1,
        )
    assert client.take_unsettled_cancel("s1") == (response == "connection_drop")
    assert not client.busy


async def test_a_stalled_cancel_write_fails_all_active_prompts_on_the_shared_stream(pipe, monkeypatch):
    endpoint, client = pipe
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    write = endpoint.write

    async def cancel(data: bytes) -> None:
        await write(data)
        if json.loads(data)["method"] == "session/cancel":
            await asyncio.Event().wait()

    monkeypatch.setattr(endpoint, "write", cancel)
    results = await asyncio.wait_for(
        asyncio.gather(
            client.request("session/prompt", {"sessionId": "s1"}, timeout=0.05, cancel_session="s1"),
            client.request("session/prompt", {"sessionId": "s2"}, cancel_session="s2"),
            return_exceptions=True,
        ),
        timeout=1,
    )

    assert isinstance(results[0], AcpTimeoutError)
    assert isinstance(results[1], AcpConnectionError)
    assert client.take_unsettled_cancel("s1")
    assert client.take_unsettled_cancel("s2")
    assert not client.busy
    assert not client.prompting
    assert endpoint.returncode == 0


async def test_unexpected_eof_marks_all_pending_prompts_unsettled(pipe):
    endpoint, client = pipe
    sent = asyncio.Event()
    count = 0

    def sending(request_id):
        nonlocal count
        count += 1
        if count == 2:
            sent.set()

    prompts = [
        asyncio.create_task(client.request("session/prompt", {"sessionId": session}, sent=sending))
        for session in ("s1", "s2")
    ]
    try:
        await asyncio.wait_for(sent.wait(), timeout=1)
        await endpoint.end()
        results = await asyncio.wait_for(asyncio.gather(*prompts, return_exceptions=True), timeout=1)
        assert all(isinstance(result, AcpConnectionError) for result in results), results
        assert client.take_unsettled_cancel("s1")
        assert client.take_unsettled_cancel("s2")
        assert not client.busy
        assert not client.prompting
    finally:
        for prompt in prompts:
            prompt.cancel()
        await asyncio.gather(*prompts, return_exceptions=True)


@pytest.mark.parametrize("cancel_session", [None, "s1"])
async def test_a_request_drain_timeout_invalidates_the_shared_stream_and_preserves_active_turns(
    pipe, monkeypatch, cancel_session
):
    endpoint, client = pipe
    write = endpoint.write
    queued = asyncio.Event()

    async def drain(data: bytes) -> None:
        await write(data)
        if json.loads(data).get("params", {}).get("sessionId") == "s1":
            queued.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(endpoint, "write", drain)
    sibling = asyncio.create_task(client.request("session/prompt", {"sessionId": "s2"}))
    try:
        with pytest.raises(AcpTimeoutError, match="writing request"):
            await asyncio.wait_for(
                client.request("session/prompt", {"sessionId": "s1"}, timeout=0.05, cancel_session=cancel_session),
                timeout=1,
            )
        assert queued.is_set(), "bytes were queued before drain stalled"
        assert endpoint.returncode == 0
        with pytest.raises(AcpConnectionError):
            await asyncio.wait_for(sibling, timeout=1)
        assert client.take_unsettled_cancel("s1")
        assert client.take_unsettled_cancel("s2")
        assert not client.busy
        assert not client.prompting
        with pytest.raises(AcpConnectionError):
            await client.request("session/prompt", {"sessionId": "s3"})
    finally:
        sibling.cancel()
        await asyncio.gather(sibling, return_exceptions=True)


async def test_stalled_writer_drain_is_bounded_on_request_and_cancel(pipe, monkeypatch):
    endpoint, client = pipe
    release_write = asyncio.Event()

    async def stalled_write(_data: bytes) -> None:
        await release_write.wait()

    monkeypatch.setattr(endpoint, "write", stalled_write)
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.08)
    try:
        with pytest.raises(AcpTimeoutError, match="while writing request"):
            await asyncio.wait_for(
                client.request("session/prompt", {"sessionId": "s1"}, timeout=0.08, cancel_session="s1"),
                timeout=0.5,
            )
        assert client.take_unsettled_cancel("s1") is True
    finally:
        release_write.set()


async def test_a_failed_close_after_a_stalled_request_write_keeps_the_timeout(pipe, monkeypatch):
    endpoint, client = pipe
    release_write = asyncio.Event()

    async def stalled_write(_data: bytes) -> None:
        await release_write.wait()

    async def broken_end() -> None:
        endpoint.returncode = 0
        raise OSError("teardown failed")

    monkeypatch.setattr(endpoint, "write", stalled_write)
    monkeypatch.setattr(endpoint, "end", broken_end)
    try:
        with pytest.raises(AcpTimeoutError, match="while writing request"):
            await asyncio.wait_for(
                client.request("session/prompt", {"sessionId": "s1"}, timeout=0.05, cancel_session="s1"),
                timeout=1,
            )
        assert client.closed
    finally:
        release_write.set()


async def test_a_failed_cancel_write_marks_the_session_unsettled(pipe, monkeypatch):
    endpoint, client = pipe
    write = endpoint.write

    async def broken_cancel(data: bytes) -> None:
        if json.loads(data)["method"] == "session/cancel":
            raise OSError("pipe closed")
        await write(data)

    monkeypatch.setattr(endpoint, "write", broken_cancel)
    with pytest.raises(AcpTimeoutError):
        await asyncio.wait_for(
            client.request("session/prompt", {"sessionId": "s1"}, timeout=0.05, cancel_session="s1"),
            timeout=1,
        )
    assert client.take_unsettled_cancel("s1") is True


async def test_a_failed_frame_dispatch_does_not_lose_the_next_response(pipe, monkeypatch):
    endpoint, client = pipe
    dispatch = client._dispatch

    seen = []
    write = endpoint.write

    async def broken(frame):
        seen.append(frame.get("method", frame.get("id")))
        if frame.get("method") == "broken":
            raise RuntimeError("invalid notification")
        await dispatch(frame)

    async def respond(data):
        await write(data)
        endpoint.says({"jsonrpc": "2.0", "method": "broken", "params": {}})
        endpoint.says({"jsonrpc": "2.0", "id": endpoint.written[-1]["id"], "result": {"ok": True}})

    monkeypatch.setattr(client, "_dispatch", broken)
    monkeypatch.setattr(endpoint, "write", respond)
    assert await asyncio.wait_for(client.request("ping"), timeout=5) == {"ok": True}
    assert seen == ["broken", endpoint.written[0]["id"]]


async def test_an_answer_to_a_request_another_process_sent_is_awaited_here(pipe):
    endpoint, client = pipe
    waiting = asyncio.ensure_future(client.await_response(7, method="session/prompt", session="s1", timeout=5))
    await asyncio.sleep(0.01)
    assert client.prompting, "the awaited prompt is the turn in flight"

    endpoint.says({"jsonrpc": "2.0", "id": 7, "result": {"stopReason": "end_turn"}})

    assert await waiting == {"stopReason": "end_turn"}
    assert endpoint.written == [], "nothing was sent to get it"
    assert not client.prompting


async def test_an_answer_that_does_not_come_in_time_is_a_timeout_and_a_closed_connection_is_said_so(pipe):
    endpoint, client = pipe
    with pytest.raises(AcpTimeoutError, match="session/prompt timed out"):
        await client.await_response(8, method="session/prompt", timeout=0.05)

    await client.close()
    with pytest.raises(AcpConnectionError, match="connection is not open"):
        await client.await_response(9, method="session/prompt")


async def test_an_awaited_answer_that_times_out_cancels_its_session(pipe, monkeypatch):
    endpoint, client = pipe
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    with pytest.raises(AcpTimeoutError, match="session/prompt timed out"):
        await asyncio.wait_for(
            client.await_response(7, method="session/prompt", session="s1", timeout=0.05, cancel_session="s1"),
            timeout=1,
        )
    assert endpoint.written == [{"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}]
    assert client.take_unsettled_cancel("s1") is True


async def test_a_timed_out_awaited_answer_retrieves_the_failure_its_cancel_raised(pipe, monkeypatch):
    endpoint, client = pipe
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    write = endpoint.write

    async def stalled_cancel(data: bytes) -> None:
        await write(data)
        if json.loads(data)["method"] == "session/cancel":
            await asyncio.Event().wait()

    monkeypatch.setattr(endpoint, "write", stalled_cancel)
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    unretrieved: list[str] = []
    loop.set_exception_handler(lambda _loop, context: unretrieved.append(str(context.get("message", ""))))
    try:
        with pytest.raises(AcpTimeoutError, match="session/prompt timed out"):
            await asyncio.wait_for(
                client.await_response(7, method="session/prompt", session="s1", timeout=0.05, cancel_session="s1"),
                timeout=1,
            )
        gc.collect()
    finally:
        loop.set_exception_handler(previous_handler)

    assert client.closed
    assert client.take_unsettled_cancel("s1") is True
    assert [message for message in unretrieved if "never retrieved" in message] == []


async def test_cancelling_an_awaited_answer_cancels_its_session(pipe, monkeypatch):
    endpoint, client = pipe
    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.05)
    waiting = asyncio.create_task(client.await_response(7, method="session/prompt", session="s1", cancel_session="s1"))
    await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert endpoint.written == [{"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}]
    assert client.take_unsettled_cancel("s1") is True


async def test_closing_the_client_cancels_a_dispatch_in_progress():
    endpoint = _Pipe()
    entered = asyncio.Event()

    async def hanging(_method: str, _params: dict[str, Any]) -> None:
        entered.set()
        await asyncio.Event().wait()

    client = AcpClient.over(endpoint, name="dispatch-cancel", on_notification=hanging)
    try:
        endpoint.says({"jsonrpc": "2.0", "method": "session/update", "params": {}})
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.wait_for(client.close(), timeout=2)
        assert client.closed
    finally:
        await client.close()


async def test_request_ids_go_on_from_where_the_other_process_left_them(pipe):
    endpoint, client = pipe
    assert client.next_request_id == 1
    client.continue_ids_from(41)
    assert client.next_request_id == 41
    client.continue_ids_from(3)
    assert client.next_request_id == 41, "never back"
    gone_out: list[int] = []

    asked = asyncio.ensure_future(client.request("ping", {}, timeout=5, sent=gone_out.append))
    await asyncio.sleep(0.01)
    endpoint.says({"jsonrpc": "2.0", "id": 41, "result": {}})

    assert await asked == {} and gone_out == [41] and endpoint.written[0]["id"] == 41


async def test_answered_is_heard_before_the_frames_read_after_the_answer():
    endpoint = _Pipe()
    order: list[str] = []

    async def heard(method: str, params: dict[str, Any]) -> None:
        order.append(method)

    client = AcpClient.over(endpoint, name="burst", on_notification=heard)
    try:
        asked = asyncio.ensure_future(
            client.request("session/prompt", {"sessionId": "s1"}, timeout=5, answered=lambda: order.append("answered"))
        )
        await asyncio.sleep(0.01)
        endpoint.says({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}})
        endpoint.says({"jsonrpc": "2.0", "method": "after", "params": {}})

        assert await asked == {"stopReason": "end_turn"}
        await asyncio.sleep(0.01)
        assert order == ["answered", "after"]
    finally:
        await client.close()


async def test_a_failing_answered_hook_neither_loses_the_answer_nor_stops_the_read_loop(pipe):
    endpoint, client = pipe
    hooked: list[str] = []

    def broken() -> None:
        hooked.append("called")
        raise RuntimeError("hook broke")

    asked = asyncio.ensure_future(client.request("ping", {}, timeout=5, answered=broken))
    await asyncio.sleep(0.01)
    endpoint.says({"jsonrpc": "2.0", "id": 1, "result": {"n": 1}})
    assert await asked == {"n": 1} and hooked == ["called"]

    refused = asyncio.ensure_future(client.request("ping", {}, timeout=5, answered=broken))
    await asyncio.sleep(0.01)
    endpoint.says({"jsonrpc": "2.0", "id": 2, "error": {"code": -1, "message": "no"}})
    with pytest.raises(AcpRemoteError):
        await refused
    assert hooked == ["called"], "an error answer is not an answer"


async def test_a_cancelled_prompt_is_not_cancelled_on_the_agent_while_this_process_is_leaving(pipe):
    endpoint, client = pipe
    endpoint.stays = True
    asked = asyncio.ensure_future(client.request("session/prompt", {"sessionId": "s1"}, timeout=5, cancel_session="s1"))
    await asyncio.sleep(0.01)

    asked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asked

    assert [frame["method"] for frame in endpoint.written] == ["session/prompt"], "no session/cancel went out"


def test_leaving_is_said_once_and_can_be_unsaid():
    assert remote.leaving() is False
    remote.leave_agents_running()
    try:
        assert remote.leaving() is True
    finally:
        remote.staying()
    assert remote.leaving() is False


async def test_an_answer_awaited_on_a_connection_whose_far_side_ended_is_said_so():
    endpoint = _Pipe()
    client = AcpClient.over(endpoint, name="ended")
    await endpoint.end()
    await asyncio.sleep(0.05)

    with pytest.raises(AcpConnectionError, match="connection ended"):
        await client.await_response(3, method="session/prompt")
    await client.close()


async def test_a_connection_dead_before_the_waiter_does_not_mark_its_prompt_unsettled():
    endpoint = _Pipe()
    client = AcpClient.over(endpoint, name="ended")
    await endpoint.end()
    await asyncio.sleep(0.05)

    with pytest.raises(AcpConnectionError, match="connection ended"):
        await client.await_response(4, method="session/prompt", session="s1")
    assert client.take_unsettled_cancel("s1") is False
    await client.close()


async def test_a_second_adopted_connection_of_a_name_serves_its_pick_up_only():
    from raven.acp_client.pool import close_pool, get_pool

    pool = get_pool()
    try:
        first, held = await pool.adopt(
            name="adopted", endpoint=_Pipe(), initialize={}, launch="k", config="c", next_id=50
        )
        second, held_too = await pool.adopt(
            name="adopted", endpoint=_Pipe(), initialize={}, launch="k", config="c", next_id=50
        )

        assert held is True and held_too is False
        assert pool.connections("adopted") == [first] and first.client.next_request_id == 50
        await second.client.close()
    finally:
        await close_pool()


async def test_a_pick_up_may_take_a_slot_beyond_the_cap(monkeypatch) -> None:
    """A process already running on a machine is picked up even at the cap.

    Refusing would abandon a turn that process is holding while leaving the
    process running, so an adopted connection counts against the cap only
    after the fact; the next launch sees it and makes room.
    """
    from raven.acp_client.pool import AcpConnectionPool

    monkeypatch.setattr(AcpConnectionPool, "_slot_cap", staticmethod(lambda: 1))
    pool = AcpConnectionPool()
    try:
        first, first_held = await pool.adopt(
            name="adopted-cap", endpoint=_Pipe(), initialize={}, launch="k", config="c", next_id=1, cwd="/w/a"
        )
        second, second_held = await pool.adopt(
            name="adopted-cap", endpoint=_Pipe(), initialize={}, launch="k", config="c", next_id=1, cwd="/w/b"
        )

        assert first_held is True and second_held is True
        assert pool.connections("adopted-cap") == [first, second]
        assert len(pool.live("adopted-cap")) == 2, "the cap must not refuse a pick-up"
    finally:
        await pool.close_all()


def test_a_run_is_tracked_only_over_a_channel_to_a_machine_and_a_record_that_cannot_be_written_is_named(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from loguru import logger

    from raven.acp_client import remote_runs
    from raven.acp_client.acp_agent import AcpAgentBackend

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    backend = AcpAgentBackend(name="stub@box", command="stub", machine="box")
    connection = SimpleNamespace(initialize={}, launch_key="k", config_key="c")
    track = dict(session_id="s", skey="tui:s1", handle="h", task_id="t", session_cwd="/w")

    local = SimpleNamespace(endpoint=SimpleNamespace(pid=1), next_request_id=1)
    assert backend._track_on_machine(local, connection, **track) is None, "a child process here is no run on a machine"

    channel = SimpleNamespace(task="stub@box-1", watchers=[], received=0, stderr_received=5)
    over_channel = SimpleNamespace(endpoint=channel, next_request_id=1)
    tracker = backend._track_on_machine(over_channel, connection, **track)
    assert tracker is not None and channel.watchers == [tracker.received]
    assert [run.task for run in remote_runs.pending()] == ["stub@box-1"]
    assert tracker.run.stderr_received == 5
    channel.stderr_received = 9
    tracker.prompt_sent(1)
    assert tracker.run.stderr_received == 9, "the endpoint's stderr count, read as the prompt goes out"
    backend._untrack(over_channel, tracker, keep=False)
    assert channel.watchers == [] and remote_runs.pending() == []
    backend._untrack(over_channel, tracker, keep=False)  # a watcher already gone is not an error

    def refuse(run, **_kw):
        raise OSError("read-only home")

    records: list[str] = []
    sink = logger.add(lambda message: records.append(message.record["message"]), level="WARNING")
    try:
        monkeypatch.setattr(remote_runs, "Tracker", refuse)
        assert backend._track_on_machine(over_channel, connection, **track) is None
    finally:
        logger.remove(sink)
    assert any("could not be recorded: read-only home" in message for message in records)
