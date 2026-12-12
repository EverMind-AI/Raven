"""Bound, editor-only checks of a training target on a snapshot of a candidate."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import socketserver
import stat
import struct
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from caho.runtime.paired_target import RESPONSE_RESERVE_S
from caho.runtime.static_gate import is_mutable_raven_path, run_l0_static_gate
from caho.types import ExecutionTrace

EvaluateTarget = Callable[[Path, ExecutionTrace, Path, str, str | None, int | None], ExecutionTrace]
EvaluatePairedTarget = Callable[[Path, ExecutionTrace, Path, str, str | None, int | None, float], dict]
TargetDiagnostics = Callable[[ExecutionTrace], list[dict]]
TOOL_NAME = "mcp_caho_check_target"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MAX_FILES = 128
_MAX_BYTES = 2 * 1024 * 1024


def snapshot_harness(worktree: Path, prefixes: tuple[str, ...], owner: int, snapshot: Path) -> dict[str, bytes]:
    """Copy regular mutable files without following links in the editor's tree."""
    files: dict[str, bytes] = {}
    entries = size = 0

    def visit(fd: int, path: Path) -> None:
        nonlocal entries, size
        for name in os.listdir(fd):
            entries += 1
            if entries > _MAX_FILES:
                raise ValueError("too many harness entries")
            rel = path / name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if name in {"__pycache__", ".git"}:
                    continue
                child = os.open(name, _DIR_FLAGS, dir_fd=fd)
                try:
                    visit(child, rel)
                finally:
                    os.close(child)
                continue
            if name.endswith(".pyc") or not is_mutable_raven_path(rel.as_posix(), prefixes):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("candidate includes a non-regular harness entry")
            leaf = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(leaf, "rb") as stream:
                actual = os.fstat(stream.fileno())
                if not stat.S_ISREG(actual.st_mode) or actual.st_uid != owner or actual.st_nlink != 1:
                    raise ValueError("candidate includes a non-owned or linked harness file")
                content = stream.read(_MAX_BYTES - size + 1)
            size += len(content)
            if size > _MAX_BYTES:
                raise ValueError("harness snapshot exceeds the size limit")
            files[rel.as_posix()] = content

    def open_prefix(fd: int, parts: tuple[str, ...], prefix: Path) -> None:
        if not parts:
            visit(fd, prefix)
            return
        child = os.open(parts[0], _DIR_FLAGS, dir_fd=fd)
        try:
            open_prefix(child, parts[1:], prefix)
        finally:
            os.close(child)

    root = os.open(worktree, _DIR_FLAGS)
    try:
        for prefix in prefixes:
            path = Path(prefix)
            if path.is_absolute() or not path.parts or ".." in path.parts:
                raise ValueError("invalid harness prefix")
            open_prefix(root, path.parts, path)
    finally:
        os.close(root)
    for rel, data in files.items():
        path = snapshot / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def target_feedback(trace: ExecutionTrace, activation_source: str | None, diagnostics: TargetDiagnostics | None) -> dict:
    """Expose task-level observations without raw traces, values, or grader strings."""
    if trace.infra_error is not None:
        feedback = {"status": "infra_error", "reason": "evaluation_unavailable"}
    elif trace.harness_violation is not None:
        feedback = {"status": "fail", "reason": "invalid_candidate"}
    elif trace.success:
        feedback = {"status": "pass"}
    else:
        feedback = {"status": "fail", "reason": "checks_failed"}
    if trace.num_tests > 0:
        feedback.update(checks_passed=trace.pass_count, checks_total=trace.num_tests)
    if activation_source is not None:
        if trace.activation_source == activation_source and type(trace.activated) is bool:
            feedback["mechanism"] = "triggered" if trace.activated else "not_triggered"
        else:
            feedback["mechanism"] = "unobserved"
    if diagnostics is not None and not trace.success:
        if details := diagnostics(trace):
            feedback["diagnostics"] = details
    return feedback


class _TargetServer(socketserver.UnixStreamServer):
    def __init__(self, path: Path, uid: int, check: Callable[[], dict]):
        self.uid = uid
        self.check = check
        self.editor_pid = 0
        self.started = threading.Event()
        super().__init__(str(path), _TargetRequest)

    def bind_editor(self, pid: int) -> None:
        self.editor_pid = pid
        self.started.set()

    def verify_request(self, request: socket.socket, address: object) -> bool:
        pid, uid, _ = struct.unpack("3i", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != self.uid or not self.started.wait(3):
            return False
        try:
            # MCP stdio launches its child in a new session. The kernel's
            # parent chain still binds it to the specific editor we spawned.
            while pid > 1 and pid != self.editor_pid:
                fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                pid = int(fields[1])
            return pid == self.editor_pid
        except (OSError, IndexError, ValueError):
            return False


class _TargetRequest(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(2)
        try:
            if self.request.recv(2) == b"\n":
                self.request.sendall(json.dumps(self.server.check()).encode() + b"\n")
        except OSError:
            pass


class TargetCheck:
    def __init__(
        self, *, evaluate: EvaluateTarget | None = None, evaluate_paired: EvaluatePairedTarget | None = None,
        worktree: Path, prefixes: tuple[str, ...],
        target: ExecutionTrace, candidate: str, log_dir: Path, budget: int, uid: int, gid: int,
        timeout_s: int,
        activation_source: str | None = None, diagnostics: TargetDiagnostics | None = None,
        l1_fork_step_idx: int | None = None,
    ):
        if (evaluate is None) == (evaluate_paired is None):
            raise ValueError("target check requires one evaluator")
        self.evaluate = evaluate
        self.evaluate_paired = evaluate_paired
        self.worktree = worktree
        self.prefixes = prefixes
        self.target = target
        self.candidate = candidate
        self.log_dir = log_dir
        self.budget = budget
        self.uid = uid
        self.gid = gid
        self.timeout_s = timeout_s
        self.activation_source = activation_source
        self.diagnostics = diagnostics
        self.l1_fork_step_idx = l1_fork_step_idx
        self.calls = 0

    def _run_trial(self, snapshot: Path, out_path: Path, fork_step_idx: int | None) -> dict:
        mode = "fork_replay" if fork_step_idx is not None else "normal"
        assert self.evaluate is not None
        try:
            trace = self.evaluate(
                snapshot, self.target, out_path, self.candidate, self.activation_source, fork_step_idx,
            )
            feedback = target_feedback(trace, self.activation_source, self.diagnostics)
            if fork_step_idx is not None:
                feedback.update(
                    prefix_diverged_at=trace.prefix_diverged_at,
                    replayed_llm_calls=trace.usage.replayed_llm_calls,
                )
        except Exception as error:  # noqa: BLE001 - preserve the result from the other mode
            feedback = {"status": "infra_error", "reason": "evaluation_unavailable"}
            if self.activation_source is not None:
                feedback["mechanism"] = "unobserved"
            print(f"[caho:target-check] {self.candidate} {mode} failed: {type(error).__name__}", flush=True)
        return {"mode": mode, "fork_step_idx": fork_step_idx, **feedback}

    def check(self) -> dict:
        if self.calls >= self.budget:
            return {"status": "unavailable", "reason": "budget_exhausted", "remaining": 0}
        self.calls += 1
        deadline = monotonic() + max(1, self.timeout_s - RESPONSE_RESERVE_S)
        digest = None
        try:
            with tempfile.TemporaryDirectory(prefix="caho-target-eval-") as private:
                root = Path(private)
                snapshot = root / "snapshot"
                try:
                    files = snapshot_harness(self.worktree, self.prefixes, self.uid, snapshot)
                    valid, _ = run_l0_static_gate(snapshot, files, whitelist_prefixes=self.prefixes, import_module=None)
                except (OSError, ValueError):
                    valid = False
                if valid:
                    hashes = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
                    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
                    if self.evaluate_paired is not None:
                        result = self.evaluate_paired(
                            snapshot, self.target, self.log_dir / "trials" / self.candidate, self.candidate,
                            self.activation_source, self.l1_fork_step_idx, deadline,
                        )
                    else:
                        normal = self._run_trial(snapshot, root / "normal/trace.json", None)
                        replay = self._run_trial(snapshot, root / "l1_replay/trace.json", self.l1_fork_step_idx)
                        statuses = {normal["status"], replay["status"]}
                        status = next(status for status in ("fail", "infra_error", "pass") if status in statuses)
                        result = {"status": status, "normal": normal, "l1_replay": replay}
                else:
                    result = {
                        "status": "fail", "reason": "invalid_candidate",
                        "diagnostics": [{"code": "snapshot_validation_failed"}],
                    }
        except Exception as error:  # noqa: BLE001 - editor receives only the stable failure type
            result = {"status": "infra_error", "reason": "evaluation_unavailable"}
            print(f"[caho:target-check] {self.candidate} failed: {type(error).__name__}", flush=True)
        result["remaining"] = self.budget - self.calls
        if self.activation_source is not None and digest is None:
            result.setdefault("mechanism", "unobserved")
        self.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.log_dir / f"{self.candidate}.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "target": self.target.task_id, "try": self.calls, "snapshot_sha256": digest, **result,
            }) + "\n")
        return result

    def configuration(self, python: str, socket_path: Path) -> dict:
        return {
            "type": "stdio", "command": python, "toolTimeout": self.timeout_s,
            "args": ["-I", str(Path(__file__).with_name("target_mcp.py")), str(socket_path), str(self.timeout_s - 5)],
        }

    def serve(self, path: Path) -> _TargetServer:
        server = _TargetServer(path, self.uid, self.check)
        try:
            os.chown(path, os.geteuid(), self.gid)
            path.chmod(0o660)
        except OSError:
            server.server_close()
            raise
        return server
