"""Job-local generation controls. Only the supervisor terminates its own children."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from raven.ops.harness_jobs import lookup, save_job, status, write

TERMINAL = {"done", "failed", "paused", "stopped"}


def state(directory):
    try:
        return json.loads((directory / "control.json").read_bytes())
    except FileNotFoundError:
        return {}


@contextmanager
def locked(directory):
    import fcntl

    with (directory / "control.lock").open("a") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX)
        yield


def begin(directory, index):
    with locked(directory):
        control = state(directory)
        if control.get("stop_after", index) < index:
            control["boundary_reached"] = True
            write(directory / "control.json", control)
            return False
        control.update(round=index, started=time.time())
        write(directory / "control.json", control)
    return True


def request(job, action):
    directory = lookup(job)
    with locked(directory):
        record = status(directory)
        if not record.get("controls") or record["phase"] == "trying":
            raise ValueError("This worker does not support generation controls.")
        if record["phase"] == "paused" and action == "stop":
            record.update(phase="stopped", finished=time.time())
            save_job(directory, record)
            return
        if record["phase"] in TERMINAL:
            raise ValueError("This generation is no longer running.")
        control = state(directory)
        if control.get("command") and control["command"] != action:
            raise ValueError("A control request is already in progress.")
        if action == "after_round":
            control["stop_after"] = max(1, control.get("round", 0))
        elif action == "undo_after":
            if control.get("boundary_reached"):
                raise ValueError("The worker has already reached the requested round boundary.")
            control.pop("stop_after", None)
        elif action in ("pause", "stop"):
            control["command"] = action
        else:
            raise ValueError("Unknown generation control.")
        write(directory / "control.json", control)


def _subreaper():
    # AppWorld starts its servers in separate sessions. Reparent descendants
    # here on Linux so even an editor that created a new session can be reaped.
    if sys.platform == "linux":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "Cannot supervise worker descendants")


def _terminate(proc):
    if sys.platform != "linux":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        return
    # Direct children cannot have their PID reused until this process reaps
    # them. Reaping each generation exposes the next as our direct children.
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    while pids := children.read_text().split():
        for token in pids:
            pid = int(token)
            try:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
    proc.returncode = -signal.SIGKILL


def _clean_scratch(directory, record):
    """Remove interrupted editor worktrees and their temporary config after all descendants exit."""
    import shutil

    from raven.ops.harness_jobs import ROOT
    from raven.ops.harness_rounds import work_path

    if record.get("dataset") == "files":
        return
    work = work_path(directory, record)
    roots = (work / "tmp_wt", ROOT / ".caho_sandbox" / "repair" / work.name)
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git")
    listed = subprocess.run(
        [git, "worktree", "list", "--porcelain", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.split(b"\0")
    for line in listed:
        if line.startswith(b"worktree "):
            path = Path(os.fsdecode(line[9:]))
            if any(path.is_relative_to(root) for root in roots):
                subprocess.run([git, "worktree", "remove", "--force", str(path)], cwd=ROOT, check=True)
    for root in roots:
        if root.is_symlink():
            root.unlink()
        elif root.is_dir():
            shutil.rmtree(root)


def supervise(job):
    directory = lookup(job)
    _subreaper()
    with subprocess.Popen(
        [sys.executable, "-m", "raven.ops.harness_jobs", job, "execute"], start_new_session=True
    ) as child:
        while child.poll() is None:
            command = state(directory).get("command")
            if command in ("pause", "stop"):
                _terminate(child)
                with locked(directory):
                    record = json.loads((directory / "job.json").read_bytes())
                    if record["phase"] not in TERMINAL:
                        try:
                            _clean_scratch(directory, record)
                        except (OSError, subprocess.SubprocessError) as exc:
                            print(f"Interrupted scratch cleanup: {exc}", file=sys.stderr)
                        record.update(phase="paused" if command == "pause" else "stopped", finished=time.time())
                        save_job(directory, record)
                    control = state(directory)
                    control.pop("command", None)
                    write(directory / "control.json", control)
                return 0
            time.sleep(0.25)
        return child.returncode
