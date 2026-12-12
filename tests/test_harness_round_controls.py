"""Exercise durable generation checkpoints and controls using isolated runs and a loopback model."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from types import SimpleNamespace

import pytest

from raven.ops import harness_control as control
from raven.ops import harness_jobs as jobs
from raven.ops import harness_rounds as rounds


def eventually(check, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.08)
    raise AssertionError("Timed out waiting for the isolated worker")


def free_worker():
    try:
        with jobs._lock():
            return True
    except ValueError:
        return False


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="Local generation requires POSIX worker isolation")
def test_pause_continue_boundary_fork_and_stop_from_normal_worker(tmp_path, monkeypatch):
    stalled = Queue()
    prompts = []
    gates = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload["messages"]
            editor = "editor" in payload["model"]
            if messages[-1]["role"] != "tool":
                if editor:
                    prompts.append(messages[1]["content"])
                    if "Previous instructions" in messages[1]["content"]:
                        gate = threading.Event()
                        gates.append(gate)
                        stalled.put(gate)
                        gate.wait(35)
                message = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "r",
                            "type": "function",
                            "function": {"name": "read_dataset", "arguments": json.dumps({"name": "sample.dat"})},
                        }
                    ],
                }
                finish = "tool_calls"
            else:
                message = {
                    "role": "assistant",
                    "content": "Read the file." if editor else "The file contains two units.",
                }
                finish = "stop"
            body = json.dumps(
                {
                    "id": "fixture",
                    "model": payload["model"],
                    "object": "chat.completion",
                    "choices": [{"index": 0, "finish_reason": finish, "message": message}],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    workspace = tmp_path / "workspace"
    uploads = workspace / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "sample.dat").write_text("two units")
    jobs.write(
        tmp_path / "config.json",
        {
            "agents": {"defaults": {"workspace": str(workspace)}},
            "providers": {
                "custom": {
                    "apiBase": f"http://127.0.0.1:{server.server_port}/v1",
                    "apiKey": "fixture",
                    "models": ["editor", "worker"],
                    "protocol": "chat",
                }
            },
        },
    )
    try:
        job = jobs.launch(
            strong_model="custom/editor",
            weak_model="custom/worker",
            files=["uploads/sample.dat"],
            goal="Read it",
            max_rounds=3,
        )["id"]
        directory = jobs.lookup(job)
        first_call = stalled.get(timeout=35)
        first = rounds.checkpoint(directory, 1)
        assert first["report"]["outcome"] == "ungraded" and first["report"]["examples"][0]["before"] is None
        details = rounds.inspect(directory, jobs.status(directory))
        assert details["eta"]["basis"] == "observed" and details["eta"]["low"] <= details["eta"]["high"]
        control.request(job, "pause")
        eventually(lambda: jobs.status(directory)["phase"] == "paused" and free_worker())
        first_call.set()
        assert rounds.checkpoint(directory, 2) is None
        assert jobs.launch(resume=job)["id"] == job
        retry = stalled.get(timeout=35)
        control.request(job, "after_round")
        control.request(job, "undo_after")
        assert "stop_after" not in control.state(directory)
        control.request(job, "after_round")
        retry.set()
        eventually(lambda: jobs.status(directory)["phase"] == "done" and free_worker())
        assert rounds.checkpoint(directory, 1) == first
        assert len(rounds.checkpoints(directory)) == 2
        assert rounds.checkpoint(directory, 2)["report"]["examples"][0]["before"] == first["output"]
        (uploads / "sample.dat").write_text("different upload")
        child = jobs.launch(parent=job, start_round=1, max_rounds=2, optimization_goal="Concise")["id"]
        candidate = jobs.lookup(child)
        pending = stalled.get(timeout=35)
        assert jobs.status(candidate)["parent_round"] == 1
        assert (candidate / "inputs/sample.dat").read_text() == "two units"
        assert "Concise" in prompts[-1] and first["output"] in prompts[-1]
        control.request(child, "stop")
        eventually(lambda: jobs.status(candidate)["phase"] == "stopped" and free_worker())
        pending.set()
        with pytest.raises(ValueError, match="paused"):
            jobs.launch(resume=child)
        assert jobs.status(directory)["phase"] == "done"
    finally:
        for gate in gates:
            gate.set()
        server.shutdown()
        server.server_close()


def test_native_reports_keep_observed_outcomes_separate_from_promotion(tmp_path):
    def trace(ok):
        return SimpleNamespace(success=ok, infra_error=None, pass_count=int(ok), num_tests=1, final_response="result")

    work = tmp_path / "native"
    work.mkdir()
    state = SimpleNamespace(current_commit_sha="abc", current_harness_id="H_1", clean_loss=0.5)
    jobs.write(work / "state.json", {"current_round": 2})
    before, after = {"a": trace(False), "b": trace(True)}, {"a": trace(True), "b": trace(False)}
    decision = SimpleNamespace(accepted=True, reason="promoted", l2b_dir=None)
    rounds.native_round(tmp_path, work, 1, time.time() - 12, state, before, after, decision, [1, 2], None, 0.5)
    one = rounds.selected(tmp_path, {}, 1)
    assert one["report"]["before"] == one["report"]["after"] == 0.5
    assert [row["result"] for row in one["report"]["examples"]] == ["regressed", "fixed"]
    decision.accepted = False
    rounds.native_round(tmp_path, work, 2, time.time(), state, before, after, decision, [1], None, 0.5)
    two = rounds.selected(tmp_path, {}, 2)
    assert two["sha"] == one["sha"] and two["report"]["outcome"] == "retained"
    assert all(e["after"] is None for e in two["report"]["examples"])
    legacy = dict(
        round=3,
        event="round_summary",
        harness_id="H_1",
        commit_sha="abc",
        val_acc=0.5,
        gate={"accepted": False, "clean_loss_before": 0.5},
    )
    (work / "telemetry.jsonl").write_text(json.dumps(legacy) + "\n{")
    assert rounds.selected(tmp_path, {"attempt_name": "native"}, 3)["sha"] == "abc"


def test_durable_notes_materialize_once(tmp_path, monkeypatch):
    from raven.ops.harness_chat import sync_reports
    from raven.session.manager import SessionManager

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    manager = SessionManager(tmp_path / "workspace")
    chat = manager.get_or_create("tui:harness-test")
    report = dict(index=1, outcome="retained", version="H_0", candidates=2, before=0.5, after=0.5)
    assert sync_reports(manager, chat, [report])
    restored = SessionManager(tmp_path / "workspace")
    chat = restored.peek(chat.key)
    assert not sync_reports(restored, chat, [report])
    assert len(chat.messages) == 1 and "No candidate was adopted" in chat.messages[0]["content"]


@pytest.mark.skipif(sys.platform != "linux", reason="The simulator creates detached Linux process sessions")
def test_linux_supervisor_reaps_detached_grandchild(tmp_path):
    import subprocess

    # Keep the subreaper in its own new process, just like a real generation.
    script = """
import os, subprocess, sys, time
from pathlib import Path
from raven.ops.harness_control import _subreaper, _terminate
_subreaper()
path = Path(sys.argv[1])
source = "import subprocess,sys,time; from pathlib import Path; child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],start_new_session=True);Path(sys.argv[1]).write_text(str(child.pid));time.sleep(60)"
proc = subprocess.Popen([sys.executable, '-c', source, str(path)], start_new_session=True)
try:
    for _ in range(200):
        if path.exists() and path.read_text(): break
        time.sleep(.025)
    detached = int(path.read_text())
finally:
    _terminate(proc)
assert not Path('/proc',str(detached)).exists()
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path / "pid")], check=True, timeout=15)


def test_native_fork_uses_checkpoint_commit_and_restores_completed_state(tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    primary = tmp_path / "repo"
    primary.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@localhost", *args], cwd=primary, text=True
        ).strip()

    git("init", "-q")
    src = primary / "benchmarks/appworld/agent_cli.py"
    src.parent.mkdir(parents=True)
    src.write_text("first = 1")
    git("add", ".")
    git("commit", "-qm", "first selected version")
    selected_sha = git("rev-parse", "HEAD")
    src.write_text("latest = 2")
    git("commit", "-qam", "later version")
    parent = "f" * 32
    directory = jobs.runs() / parent
    directory.mkdir(parents=True)
    jobs.save_job(
        directory,
        dict(
            id=parent,
            phase="done",
            model="custom",
            strong_model="x/editor",
            weak_model="x/worker",
            created=1,
            train=["a"],
            dev=["b"],
            mode="standard",
            evaluation=dict(
                concurrency=2, task_timeout_s=600, repair_targets_per_round=2, retest_interval=3, retest_trials=4
            ),
        ),
    )
    (directory / "subject.json").write_text("{}")
    rounds.publish(
        directory, 1, time.time(), dict(outcome="retained", candidates=1, version="H_0", examples=[]), sha=selected_sha
    )
    monkeypatch.setattr(jobs, "ROOT", primary)
    monkeypatch.setattr(jobs, "role_connection", lambda *args: None)
    monkeypatch.setattr(jobs, "environment", lambda: tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", lambda *args, **kwargs: None)
        child = jobs.launch(parent=parent, start_round=1, max_rounds=2)
    fork = jobs.lookup(child["id"])
    assert child["base"] == selected_sha != git("rev-parse", "HEAD")
    assert child["train"] == ["a"] and child["dev"] == ["b"]
    assert (fork / "subject.json").read_bytes() == (directory / "subject.json").read_bytes()
    original = subprocess.Popen

    def at_launch(args, *other, **kw):
        if "caho.run_caho" in args:
            raise InterruptedError("Captured native config")
        return original(args, *other, **kw)

    monkeypatch.setattr(subprocess, "Popen", at_launch)
    monkeypatch.setattr("caho.runtime.appworld_host.subject_source", lambda *a: fork / "subject.json")
    monkeypatch.setattr(
        "caho.run_caho.load_caho_config",
        lambda path: {key: {} for key in ("subject", "editor", "meta_model", "isolation", "caho")},
    )
    with pytest.raises(InterruptedError, match="Captured"):
        jobs.generate(fork, child)
    native = rounds.load(fork / "native.json")
    assert native["base_sha"] == selected_sha
    assert native["subject"]["task_timeout_s"] == 600
    assert native["caho"]["periodic_k"] == 4
    work = rounds.work_path(fork, child)
    for version in ("H_0", "H_1"):
        anchor = work / "clean_anchors" / version
        anchor.mkdir(parents=True)
        (anchor / "clean_a_k0.json").write_text('{"success":true}')
    rounds.publish(
        fork,
        1,
        time.time(),
        dict(version="H_1"),
        work=work.name,
        native_state={"current_round": 1},
        pool={"samples": []},
    )
    child.update(previous_attempt=work.name, attempt_name=work.name + "-resume")
    restarted = rounds.work_path(fork, child)
    rounds.restore_native(fork, child, restarted)
    assert rounds.load(restarted / "state.json")["current_round"] == 1
    assert rounds.load(restarted / "adv_pool.json") == {"samples": []}
    assert (restarted / "clean_anchors/H_1/clean_a_k0.json").is_file()


def test_boundary_cannot_be_withdrawn_after_worker_has_committed_to_finishing(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path))
    directory = tmp_path / ("b" * 32)
    directory.mkdir()
    jobs.save_job(directory, dict(phase="evaluating", controls=True))
    with jobs._lock():
        assert control.begin(directory, 1)
        control.request(directory.name, "after_round")
        assert not control.begin(directory, 2)
        with pytest.raises(ValueError, match="already reached"):
            control.request(directory.name, "undo_after")


def test_no_target_checkpoint_preserves_promotion_count_on_resume(tmp_path):
    source = tmp_path / "attempt"
    source.mkdir()
    rounds.publish(
        tmp_path,
        1,
        time.time(),
        dict(version="H_0", outcome="no_target"),
        work=source.name,
        native_state={"current_round": 0, "failed_round_attempts": 1},
        pool={"samples": []},
    )
    destination = tmp_path / "resumed"
    rounds.restore_native(tmp_path, {"previous_attempt": "attempt", "mode": "full"}, destination)
    assert rounds.load(destination / "state.json") == {"current_round": 0, "failed_round_attempts": 1}
