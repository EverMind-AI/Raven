"""The exec tool's background lane: harness custody for long local commands.

What separates this from ``nohup`` in the command string is everything the
tests below pin: the task has a handle, the log has a managed path the result
names, the child is tracked and reapable, and the lane changes none of the
rules -- the permission gate (which rules on the call before either lane is
chosen) and the sandbox boundary still have the last word.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.agent import turn_clock
from raven.agent.tools import background_exec
from raven.agent.tools.shell import ExecTool


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


# ---- the module: custody itself ----


def _task_id_from(out: str) -> str:
    """The handle out of whichever note the launch produced.

    Both notes name it the same way, but the ended one puts the command after
    it, so slicing on a trailing space would take part of the command too.
    """
    return out.split(" as ", 1)[1].split(" ", 1)[0].rstrip(",.")


def test_a_started_task_runs_detached_and_its_log_is_managed(home):
    task = background_exec.start("echo hello-from-behind")

    assert task.task_id.startswith("bg-")
    assert Path(task.log_path).parent == home / "background"
    assert _wait_for(lambda: "hello-from-behind" in background_exec.tail(task.task_id))
    record = json.loads((home / "background" / f"{task.task_id}.json").read_text())
    assert record["pid"] == task.pid and record["command"] == "echo hello-from-behind"


def test_status_reports_liveness_and_reap_ends_the_group(home):
    task = background_exec.start("sleep 30")

    live = background_exec.status(task.task_id)
    assert live is not None and live["running"] is True
    assert any(t["task_id"] == task.task_id for t in background_exec.running())

    assert background_exec.reap(task.task_id) is True
    assert _wait_for(lambda: not background_exec.status(task.task_id)["running"])
    assert background_exec.reap(task.task_id) is False, "a dead task is not signalled again"


def test_an_unknown_task_is_none_not_a_traceback(home):
    assert background_exec.status("bg-nope") is None
    assert background_exec.tail("bg-nope") == ""


def test_a_record_rewrite_is_atomic(home, monkeypatch):
    """A reader scanning ``bg-*.json`` off the loop must never catch a record
    half written: a rewrite goes to a temp file and is renamed into place."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        task = background_exec.adopt("original", proc.pid, session_key="cli:c")
        path = home / "background" / f"{task.task_id}.json"
        changed = background_exec.BackgroundTask(
            task.task_id, "changed", task.pid, task.log_path, task.started_at, task.session_key, task.execution_id
        )
        original_replace = os.replace

        def interrupted_replace(src, dst):
            raise OSError("disk full")

        monkeypatch.setattr(background_exec.os, "replace", interrupted_replace)
        with pytest.raises(OSError):
            background_exec._record(changed)
        monkeypatch.setattr(background_exec.os, "replace", original_replace)

        assert json.loads(path.read_text())["command"] == "original"
        assert not list(path.parent.glob("*.tmp")), "the interrupted temp file is removed"
        assert any(record["task_id"] == task.task_id for record in background_exec.running())
    finally:
        background_exec.reap(task.task_id)
        proc.wait(timeout=5)


async def test_reap_execution_only_stops_its_own_tasks(home):
    with turn_clock.execution_scope("same-session", "earlier"):
        unrelated = background_exec.start("sleep 30")
    with turn_clock.execution_scope("same-session", "current"):
        current = background_exec.start("sleep 30")
    try:
        assert current.task_id != unrelated.task_id
        assert background_exec.status(current.task_id)["session_key"] == "same-session"
        await background_exec.reap_execution("same-session", "current")
        assert not background_exec.status(current.task_id)["running"]
        assert background_exec.status(unrelated.task_id)["running"]
    finally:
        background_exec.reap(current.task_id)
        background_exec.reap(unrelated.task_id)


async def test_reap_execution_slow_metadata_leaves_event_loop_responsive(home, monkeypatch):
    root = home / "background"
    root.mkdir(parents=True)
    log = root / "bg-test.log"
    log.write_text("last words\n", encoding="utf-8", newline="\n")
    meta = root / "bg-test.json"
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original_read = Path.read_text

    def slow_read(path, *args, **kwargs):
        if path == meta and not finished.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=10)
            finished.set()
        return original_read(path, *args, **kwargs)

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True) as proc:
        try:
            record = background_exec.BackgroundTask("bg-test", "test", proc.pid, str(log), time.time(), "s", "e")
            background_exec._record(record)
            monkeypatch.setitem(background_exec._PROCS, record.task_id, proc)
            monkeypatch.setattr(Path, "read_text", slow_read)
            cleanup = asyncio.create_task(background_exec.reap_execution("s", "e"))
            try:
                await asyncio.wait_for(started.wait(), timeout=15)
                await asyncio.sleep(0.01)
                assert not finished.is_set()
            finally:
                release.set()
                tails = await cleanup

            assert proc.poll() is not None
            assert tails == "bg-test:\nlast words\n"
        finally:
            if proc.poll() is None:
                proc.kill()


@pytest.mark.parametrize("force", [False, True], ids=["graceful", "forced"])
async def test_reap_execution_never_reads_metadata_on_the_event_loop(home, monkeypatch, force):
    loop_thread = threading.get_ident()
    log = home / "background" / "bg-test.log"
    log.parent.mkdir(parents=True)
    log.write_text("last words", encoding="utf-8")
    meta = log.with_suffix(".json")
    record = background_exec.BackgroundTask("bg-test", "test", 12345, str(log), time.time(), "s", "e")
    background_exec._record(record)

    original_exists = Path.exists
    original_read = Path.read_text

    def check_exists(path, *args, **kwargs):
        if path == meta:
            assert threading.get_ident() != loop_thread, "metadata existence checked on the event loop"
        return original_exists(path, *args, **kwargs)

    def check_read(path, *args, **kwargs):
        if path == meta:
            assert threading.get_ident() != loop_thread, "metadata read on the event loop"
        return original_read(path, *args, **kwargs)

    expected_signals = [signal.SIGTERM]
    if force:
        expected_signals.append(getattr(signal, "SIGKILL", signal.SIGTERM))
    sent_signals = []

    def send_signal(pid, sig):
        assert pid == record.pid
        sent_signals.append(sig)

    proc = SimpleNamespace(poll=lambda: 0 if sent_signals == expected_signals else None)
    monkeypatch.setitem(background_exec._PROCS, record.task_id, proc)
    monkeypatch.setattr(background_exec.os, "killpg" if hasattr(os, "killpg") else "kill", send_signal)
    monkeypatch.setattr(Path, "exists", check_exists)
    monkeypatch.setattr(Path, "read_text", check_read)

    assert await background_exec.reap_execution("s", "e") == "bg-test:\nlast words"
    assert sent_signals == expected_signals


async def test_live_records_scan_leaves_event_loop_responsive(home, monkeypatch):
    """The turn-end hold reads the record directory through ``live_records``."""
    root = home / "background"
    root.mkdir(parents=True)
    log = root / "bg-test.log"
    log.write_text("last words\n", encoding="utf-8", newline="\n")
    meta = root / "bg-test.json"
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original_read = Path.read_text

    def slow_read(path, *args, **kwargs):
        if path == meta and not finished.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=10)
            finished.set()
        return original_read(path, *args, **kwargs)

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True) as proc:
        try:
            record = background_exec.BackgroundTask("bg-test", "test", proc.pid, str(log), time.time(), "s", "e")
            background_exec._record(record)
            monkeypatch.setitem(background_exec._PROCS, record.task_id, proc)
            monkeypatch.setattr(Path, "read_text", slow_read)
            scan = asyncio.create_task(background_exec.live_records("s", execution_id="e"))
            try:
                await asyncio.wait_for(started.wait(), timeout=15)
                await asyncio.sleep(0.01)
                assert not finished.is_set()
            finally:
                release.set()
                tasks = await scan

            assert [task["task_id"] for task in tasks] == ["bg-test"]
        finally:
            if proc.poll() is None:
                proc.kill()


async def test_dead_record_retirement_leaves_event_loop_responsive(home, monkeypatch):
    """A first scan can retire an unbounded backlog of dead records."""
    root = home / "background"
    root.mkdir(parents=True)
    meta = root / "bg-dead.json"
    meta.write_text(json.dumps({"task_id": "bg-dead", "pid": 0}), encoding="utf-8")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original_unlink = Path.unlink

    def slow_unlink(path, *args, **kwargs):
        if path == meta and not finished.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=5)
            finished.set()
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", slow_unlink)
    scan = asyncio.create_task(background_exec.live_records())
    try:
        await asyncio.wait_for(started.wait(), timeout=15)
        await asyncio.sleep(0.01)
        assert not finished.is_set()
    finally:
        release.set()
        tasks = await scan

    assert tasks == []
    assert not meta.exists()


async def test_a_session_scan_does_not_return_a_detached_record(home, monkeypatch):
    """A command whose record has no session_key is another turn's work."""
    root = home / "background"
    root.mkdir(parents=True)
    (root / "bg-detached.json").write_text(
        json.dumps({"task_id": "bg-detached", "pid": os.getpid(), "command": "c"}),
        encoding="utf-8",
    )
    monkeypatch.setitem(background_exec._PROCS, "bg-detached", SimpleNamespace(poll=lambda: None))

    assert [task["task_id"] for task in await background_exec.live_records()] == ["bg-detached"]
    assert await background_exec.live_records("acp:s1") == []


async def test_a_read_scan_does_not_create_the_record_directory(home):
    assert not (home / "background").exists()
    assert await background_exec.live_records("s", execution_id="e") == []
    assert not (home / "background").exists()


async def test_reap_execution_poll_reads_leave_event_loop_responsive(home, monkeypatch):
    """The wait loop's every-50ms scan is a disk read too, not just the first."""
    root = home / "background"
    root.mkdir(parents=True)
    log = root / "bg-test.log"
    log.write_text("last words\n", encoding="utf-8", newline="\n")
    meta = root / "bg-test.json"
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original_read = Path.read_text
    reads = 0

    def slow_read(path, *args, **kwargs):
        nonlocal reads
        if path == meta and not finished.is_set():
            reads += 1
            if reads > 1:
                loop.call_soon_threadsafe(started.set)
                release.wait(timeout=10)
                finished.set()
        return original_read(path, *args, **kwargs)

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True) as proc:
        try:
            record = background_exec.BackgroundTask("bg-test", "test", proc.pid, str(log), time.time(), "s", "e")
            background_exec._record(record)
            monkeypatch.setitem(background_exec._PROCS, record.task_id, proc)
            monkeypatch.setattr(Path, "read_text", slow_read)
            cleanup = asyncio.create_task(background_exec.reap_execution("s", "e"))
            try:
                await asyncio.wait_for(started.wait(), timeout=15)
                await asyncio.sleep(0.01)
                assert not finished.is_set()
            finally:
                release.set()
                tails = await cleanup

            assert proc.poll() is not None
            assert tails == "bg-test:\nlast words\n"
        finally:
            if proc.poll() is None:
                proc.kill()


async def test_reap_execution_slow_log_tail_leaves_event_loop_responsive(home, monkeypatch):
    """Reading up to eight log tails is disk work like the metadata scan."""
    root = home / "background"
    root.mkdir(parents=True)
    log = root / "bg-test.log"
    log.write_text("last words\n", encoding="utf-8", newline="\n")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original_open = Path.open

    def slow_open(path, *args, **kwargs):
        if path == log and not finished.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=10)
            finished.set()
        return original_open(path, *args, **kwargs)

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True) as proc:
        try:
            record = background_exec.BackgroundTask("bg-test", "test", proc.pid, str(log), time.time(), "s", "e")
            background_exec._record(record)
            monkeypatch.setitem(background_exec._PROCS, record.task_id, proc)
            monkeypatch.setattr(Path, "open", slow_open)
            cleanup = asyncio.create_task(background_exec.reap_execution("s", "e"))
            try:
                await asyncio.wait_for(started.wait(), timeout=15)
                await asyncio.sleep(0.01)
                assert not finished.is_set()
            finally:
                release.set()
                tails = await cleanup

            assert proc.poll() is not None
            assert tails == "bg-test:\nlast words\n"
        finally:
            if proc.poll() is None:
                proc.kill()


def test_log_tails_names_at_most_eight_tasks(tmp_path: Path) -> None:
    """The closing turn carries at most eight tails; a longer list is dropped."""
    tasks = []
    for i in range(10):
        log = tmp_path / f"bg-{i}.log"
        log.write_text(f"tail {i}\n", encoding="utf-8")
        tasks.append({"task_id": f"bg-{i}", "command": "c", "log_path": str(log)})

    tails = background_exec._log_tails(tasks)

    assert [tail.split(":", 1)[0] for tail in tails] == [f"bg-{i}" for i in range(8)]


async def test_reap_execution_returns_tails_when_a_command_survives_the_force_kill(home, monkeypatch, tmp_path):
    """A process that cannot be killed must not fail the turn that asked for
    its final answer: the log tail is still the best account it can give."""
    log = tmp_path / "survivor.log"
    log.write_text("last words\n", encoding="utf-8")
    task = {"task_id": "bg-survivor", "command": "stuck", "log_path": str(log)}
    missing = {"task_id": "bg-missing", "command": "gone", "log_path": str(tmp_path / "missing.log")}
    reaped: list[tuple[str, bool]] = []

    class _ImmediateTimeout:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            raise TimeoutError

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(background_exec, "_live_records", lambda records: [task, missing])
    monkeypatch.setattr(
        background_exec,
        "reap",
        lambda task_id, *, force=False, data=None: reaped.append((task_id, force)) or True,
    )
    monkeypatch.setattr(
        background_exec,
        "asyncio",
        SimpleNamespace(timeout=_ImmediateTimeout, sleep=asyncio.sleep, to_thread=asyncio.to_thread),
    )

    tails = await background_exec.reap_execution("s", "e")

    assert "last words" in tails
    assert ("bg-survivor", False) in reaped and ("bg-survivor", True) in reaped


def test_the_start_note_hands_over_the_handle_and_the_log(home):
    task = background_exec.start("sleep 30")
    note = background_exec.start_note(task)

    assert task.task_id in note
    assert task.log_path in note
    assert "later one" in note, "the model is told how completion becomes visible"
    assert "reminder" in note, "the road back without holding the turn is named"

    background_exec.reap(task.task_id)


def test_a_command_that_exits_at_once_is_reported_as_ended_not_started(home):
    """The bug this file grew the check for: `start` returns when `Popen` does,
    so a command that never ran -- a port taken, a binary missing -- was handed
    back as running, and the model went looking for its own bug in a server that
    had never bound (measured 2026-09-22, session 692e5c)."""
    task = background_exec.start("echo one-line-then-out; exit 3")
    note = background_exec.start_note(task)

    assert "ended immediately" in note
    assert "exited with code 3" in note
    assert "one-line-then-out" in note, "the log's tail is the diagnosis and comes with it"
    assert "not running now" in note
    assert "This turn is not held open" not in note, "nothing is running to read a log of"


def test_a_command_killed_by_a_signal_is_named_by_that_signal(home):
    task = background_exec.start("kill -TERM $$")
    note = background_exec.start_note(task)

    assert "killed by SIGTERM" in note
    assert "ended immediately" in note


def test_a_command_that_wrote_nothing_says_so_rather_than_showing_an_empty_log(home):
    task = background_exec.start("exit 1")
    note = background_exec.start_note(task)

    assert "It wrote nothing to its log." in note
    assert "exited with code 1" in note


def test_a_binary_that_is_not_there_ends_the_launch_rather_than_hanging_around(home):
    task = background_exec.start("raven-test-no-such-binary --serve")
    note = background_exec.start_note(task)

    assert "ended immediately" in note
    assert "not found" in note, "the shell's own words are the whole explanation"


def test_a_command_that_keeps_running_is_not_claimed_to_have_ended(home):
    """The check may not become a guess in the other direction: a task still up
    after the window is reported as running, which is all the window shows."""
    task = background_exec.start("sleep 30")
    note = background_exec.start_note(task)

    assert "Started in the background" in note
    assert "ended immediately" not in note
    assert background_exec.status(task.task_id)["running"] is True

    background_exec.reap(task.task_id)


def test_an_ended_launch_leaves_nothing_to_reap(home):
    task = background_exec.start("exit 7")
    note = background_exec.start_note(task)

    assert "nothing will be reaped later" in note
    assert background_exec.status(task.task_id)["running"] is False
    assert background_exec.reap(task.task_id) is False


# ---- the tool wiring: the lane changes custody, never the rules ----


@pytest.mark.asyncio
async def test_exec_background_returns_the_note_without_holding_the_turn(home, tmp_path):
    tool = ExecTool(working_dir=str(tmp_path))
    t0 = time.monotonic()

    out = await tool.execute(command="sleep 10", run_in_background=True)

    assert time.monotonic() - t0 < 5, "the turn is not held for the command"
    assert "Started in the background as bg-" in out
    task_id = _task_id_from(out)
    assert background_exec.reap(task_id) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "failed"), [("exit 7", True), ("exit 0", False), ("sleep 30", False)])
async def test_the_registry_reads_an_early_exit_as_the_call_s_verdict(home, tmp_path, command, failed):
    """An exit the launch saw is the call's result, as it is on the synchronous
    lane: nonzero is a failed call, zero and still-running are not."""
    from raven.agent.tools.registry import ToolRegistry, call_failed

    registry = ToolRegistry()
    registry.register(ExecTool(working_dir=str(tmp_path)))

    out = await registry.execute("exec", {"command": command, "run_in_background": True})

    assert call_failed(out) is failed
    if command.startswith("sleep"):
        assert background_exec.reap(_task_id_from(out)) is True


@pytest.mark.asyncio
async def test_the_launch_check_waits_off_the_event_loop(home, tmp_path):
    """The note waits up to a second for the command to contradict it. A launch
    that keeps running spends that whole second, and on the loop's own thread
    every other turn in the process would stall for it."""
    tool = ExecTool(working_dir=str(tmp_path))
    beats = [time.monotonic()]

    async def ticker():
        while True:
            await asyncio.sleep(0.05)
            beats.append(time.monotonic())

    beat = asyncio.create_task(ticker())
    try:
        out = await tool.execute(command="sleep 30", run_in_background=True)
        await asyncio.sleep(0.1)
    finally:
        beat.cancel()

    gaps = [later - earlier for earlier, later in zip(beats, beats[1:])]
    assert "Started in the background as bg-" in out
    assert max(gaps) < 0.5, f"the loop stalled for {max(gaps):.2f}s while the launch was confirmed"
    assert background_exec.reap(_task_id_from(out)) is True


@pytest.mark.asyncio
async def test_machine_and_background_never_combine(home, tmp_path, monkeypatch):
    monkeypatch.setattr("raven.ops.connections.load", lambda: [{"id": "conn_gpu"}])
    tool = ExecTool(working_dir=str(tmp_path))

    out = await tool.execute(command="rsync a b:", machine="conn_gpu", run_in_background=True)

    assert "do not combine" in out
    assert "ops_submit" in out, "background work on a registered machine is a job"
    assert "Nothing was run" in out


@pytest.mark.asyncio
async def test_a_sandboxed_session_refuses_the_lane(home, tmp_path):
    class _Sandboxed:
        is_sandboxed = True

        async def exec(self, *a, **kw):
            raise AssertionError("the refusal must come before any execution")

    tool = ExecTool(working_dir=str(tmp_path), executor=_Sandboxed())

    out = await tool.execute(command="echo hi", run_in_background=True)

    assert "not available in a sandboxed session" in out
    assert "outside the sandbox" in out


@pytest.mark.asyncio
async def test_the_deny_list_still_has_the_last_word(home, tmp_path):
    """The refusal comes from the permission gate at the registry door, which is
    upstream of both lanes, so the background one is not a way around it."""
    from raven.agent.tools.registry import ToolRegistry
    from raven.config.schema import PermissionsConfig
    from raven.permissions import BuiltinRulings, PermissionGate

    registry = ToolRegistry(
        permission_gate=PermissionGate(
            config_source=lambda: PermissionsConfig(mode="full"),
            builtin=BuiltinRulings(),
        )
    )
    registry.register(ExecTool(working_dir=str(tmp_path)))

    out = await registry.execute("exec", {"command": "mkfs /dev/sda", "run_in_background": True})

    assert "safety guard" in str(out)
    assert not background_exec.running(), "a blocked command must not start in the background either"


@pytest.mark.asyncio
async def test_the_background_child_gets_the_baseline_env_not_the_host_env(home, tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "must-not-leak")
    tool = ExecTool(working_dir=str(tmp_path))

    out = await tool.execute(command="env", run_in_background=True)

    assert "PATH=" in out, "the child got an allowlisted environment and its output came back"
    assert "must-not-leak" not in out, "the detached child keeps the executor's allowlist hygiene"
    assert not background_exec.running(), "the command is over; nothing is left to reap"


def test_session_exit_reaps_only_its_own_tasks(home, monkeypatch):
    task = background_exec.start("sleep 30")
    monkeypatch.setattr(background_exec, "_OWN", [])

    background_exec._reap_own()

    assert background_exec.status(task.task_id)["running"] is True, (
        "a survivor from another session is the operator's to keep or broom (reap_all)"
    )
    background_exec.reap(task.task_id)


def test_a_recorded_pid_this_process_did_not_start_is_believed_only_while_it_leads_its_own_group(home):
    """Reviewer 2026-09-07: a record naming a pid this process never started
    was reported running, listed, and reaped -- and nothing ever retired it, so
    once the kernel reused the number that was an unrelated process group.
    A task launched by ``start`` leads its own session; a recycled pid does
    not, so the probe asks for that, and a record found dead is retired."""
    import subprocess

    bystander = subprocess.Popen(["sleep", "30"])  # in OUR group: what a recycled pid looks like
    try:
        record = {
            "task_id": "bg-stale-0",
            "command": "sleep 30",
            "pid": bystander.pid,
            "log_path": str(home / "background" / "bg-stale-0.log"),
            "started_at": 0.0,
        }
        (home / "background").mkdir(parents=True, exist_ok=True)
        (home / "background" / "bg-stale-0.json").write_text(json.dumps(record))

        assert background_exec.status("bg-stale-0")["running"] is False
        assert background_exec.reap("bg-stale-0") is False
        assert bystander.poll() is None, "a bare pid from a stale record is not signalled"
        assert all(t["task_id"] != "bg-stale-0" for t in background_exec.running())
        assert not (home / "background" / "bg-stale-0.json").exists(), "a record found dead is retired"
    finally:
        bystander.kill()
        bystander.wait()


def test_a_task_from_another_session_is_still_seen_and_reaped_through_its_group(home, monkeypatch):
    """The other half: a real survivor -- leading its own session, as start()
    launches it -- is still reported, listed and stopped when this process
    holds no handle for it."""
    task = background_exec.start("sleep 30")
    handle = background_exec._PROCS[task.task_id]  # kept so the reaped child can be waited on below
    monkeypatch.setattr(background_exec, "_PROCS", {})
    monkeypatch.setattr(background_exec, "_OWN", [])

    assert background_exec.status(task.task_id)["running"] is True
    assert any(t["task_id"] == task.task_id for t in background_exec.running())
    assert background_exec.reap(task.task_id) is True
    # This process is still its parent, so until it is waited on the child is
    # a zombie, and a zombie still answers getpgid on Linux. Another session's
    # real survivor has another parent (or init) to do this.
    assert handle.wait(timeout=5) < 0 or handle.returncode != 0
    assert not background_exec._leads_its_own_group(task.pid)


def test_the_schema_advertises_the_lane(home, tmp_path):
    prop = ExecTool(working_dir=str(tmp_path)).parameters["properties"]["run_in_background"]
    assert prop["type"] == "boolean"
    assert "ops_submit" in prop["description"], "the boundary is taught where the parameter is read"
    assert "timeout" in prop["description"], "that the lane reads no timeout is said where the model can see it"


def test_adopted_work_is_listed_under_its_session(monkeypatch, tmp_path):
    """A command that outlived its call is still that session's work.

    Nothing about adopting it starts a process: the adopter keeps writing the
    log, and this registry only has to see it, cap it and reap it like the rest.
    """
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        log = tmp_path / "adopted.log"
        log.write_text("started\n", encoding="utf-8")
        task = background_exec.adopt("sleep 30", proc.pid, log_path=str(log), session_key="cli:a")

        mine = background_exec.running(session_key="cli:a")
        assert [t["task_id"] for t in mine] == [task.task_id]
        assert background_exec.running(session_key="cli:b") == []
        assert "started" in background_exec.tail(task.task_id)
        assert background_exec.reap(task.task_id) is True
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_tail_reads_only_the_end_of_a_large_log(home):
    """A log's tail is read from the end, not by loading the whole file first."""
    log = home / "background" / "large.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("HEAD-MARKER\n" + "padding line\n" * 20_000 + "TAIL-MARKER\n", encoding="utf-8")
    task = background_exec.adopt("chatty", 4_000_002, log_path=str(log))

    text = background_exec.tail(task.task_id, max_bytes=128)

    assert "TAIL-MARKER" in text
    assert "HEAD-MARKER" not in text
    assert len(text.encode()) <= 128


def test_two_adoptions_in_one_millisecond_get_distinct_ids(home, monkeypatch):
    """The ids are how the record and the log are found; a collision overwrites
    the first command's record while both keep running."""
    # Replace the module's own reference, not an attribute of the shared ``time``
    # module, which would freeze every caller's clock while the test runs.
    monkeypatch.setattr(background_exec, "time", SimpleNamespace(time=lambda: 1_700_000_000.0))
    first = background_exec.adopt("first", 4_000_003)
    second = background_exec.adopt("second", 4_000_004)

    assert first.task_id != second.task_id
    assert background_exec.status(first.task_id)["command"] == "first"
    assert background_exec.status(second.task_id)["command"] == "second"
    assert first.log_path != second.log_path
