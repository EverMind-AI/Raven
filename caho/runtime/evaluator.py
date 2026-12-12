"""Concurrent AppWorld evaluator executing candidate git commits via fork_runner."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal, Optional

from caho.runtime.appworld_pool import AppWorldServerPool
from caho.types import TRACE_SCHEMA_VERSION, ExecutionTrace, PerturbationSpec
from evolver.activation.ledger import LEDGER_FILENAME, WORKSPACE_ENV
from evolver.tree import git_ops


def _write_trace(out_path: Path, trace: ExecutionTrace) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(trace.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, out_path)


def _cache_matches(
    cached: ExecutionTrace, *, commit_sha: str, item: dict[str, Any], allow_failed: bool = False,
) -> bool:
    """Return True only when a cached trace matches this exact commit, task, mode, seed, and perturbation."""
    failed = cached.infra_error is not None or cached.harness_violation is not None
    if failed and not allow_failed:
        return False
    if cached.schema_version != TRACE_SCHEMA_VERSION:
        return False
    if cached.commit_sha != commit_sha:
        return False
    if cached.task_id != str(item["task_id"]):
        return False
    if cached.mode != item.get("mode", "normal"):
        return False
    if cached.rng_seed != int(item.get("rng_seed", 0)):
        return False
    if cached.fork_step_idx != item.get("target_step_idx"):
        return False
    if not failed and item.get("activation_source") and (
        cached.activation_source != item["activation_source"] or cached.activated is None
    ):
        return False
    cached_pert = cached.perturbation.to_dict() if cached.perturbation is not None else None
    expected_raw = item.get("perturbation")
    expected_pert = expected_raw.to_dict() if isinstance(expected_raw, PerturbationSpec) else expected_raw
    return cached_pert == expected_pert


def read_cached_trace(
    path: Path, *, commit_sha: str, item: dict[str, Any], allow_failed: bool = False,
) -> ExecutionTrace | None:
    try:
        trace = ExecutionTrace.from_dict(json.loads(path.read_text(encoding="utf-8")))
        return trace if _cache_matches(trace, commit_sha=commit_sha, item=item, allow_failed=allow_failed) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None


def _beacon_fired(directory: Path, source: str) -> bool:
    try:
        with (directory / LEDGER_FILENAME).open(encoding="utf-8") as records:
            for line in records:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("kind") == "beacon" and event.get("source") == source:
                    return True
    except OSError:
        pass
    return False


def worktree_changes(worktree: Path) -> list[str]:
    """Paths the run left behind in a checkout that must stay pristine.

    Includes untracked *and* ignored files: with bytecode writes disabled the
    subject has no legitimate reason to create anything in its source tree.
    """
    cp = subprocess.run(
        ["git", "-C", str(worktree), "status", "--porcelain", "--untracked-files=all", "--ignored"],
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        return [f"<git status failed: {(cp.stderr or '').strip()[:200]}>"]
    return [line[3:] for line in cp.stdout.splitlines() if line.strip()]


def _restore_worktree(worktree: Path) -> None:
    subprocess.run(["git", "-C", str(worktree), "checkout", "--", "."], capture_output=True, check=False)
    subprocess.run(["git", "-C", str(worktree), "clean", "-fdx", "-q"], capture_output=True, check=False)


def _snapshot_tree_stat(worktree: Path) -> dict[str, tuple[int, int, int]]:
    """Capture ``(mtime_ns, ctime_ns, size)`` across files and dirs (excluding ``.git``).

    Catches write-then-delete mutations that leave ``git status`` clean: any
    temporary file created and deleted inside a directory bumps that directory's
    ``mtime_ns`` / ``ctime_ns``.
    """
    snap: dict[str, tuple[int, int, int]] = {}
    root_str = str(worktree)
    for dirpath, dirnames, filenames in os.walk(root_str, followlinks=False):
        if dirpath == root_str and ".git" in dirnames:
            dirnames.remove(".git")
        try:
            st = os.lstat(dirpath)
            rel_dir = os.path.relpath(dirpath, root_str)
            snap[rel_dir] = (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        except OSError:
            pass
        for name in filenames:
            fp = os.path.join(dirpath, name)
            try:
                st = os.lstat(fp)
                rel = os.path.relpath(fp, root_str)
                snap[rel] = (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
            except OSError:
                pass
    return snap


def _diff_tree_stat(
    before: dict[str, tuple[int, int, int]],
    after: dict[str, tuple[int, int, int]],
) -> list[str]:
    changed = {
        "<root>" if k == "." else k
        for k in (before.keys() | after.keys())
        if before.get(k) != after.get(k)
    }
    return sorted(changed)


class AppWorldEvaluator:
    """Runs isolated normal, fork_replay, and intervene rollouts on a candidate commit."""

    def __init__(
        self,
        *,
        repo_root: Path,
        subject_config_path: Path,
        workspace_root: Path,
        server_pool: AppWorldServerPool,
        python_exe: Optional[str] = None,
        task_timeout_s: float = 400.0,
        worktree_path: Optional[Path] = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.subject_config_path = Path(subject_config_path).resolve()
        self.workspace_root = Path(workspace_root).resolve()
        self.server_pool = server_pool
        self.python_exe = python_exe or sys.executable
        self.task_timeout_s = float(task_timeout_s)
        # Every commit is checked out at this one path. Raven's system prompt
        # embeds paths inside the checkout, so a fresh random path per batch
        # would make two runs of the same harness send different LLM requests
        # (defeating the fork-replay cache) and add path noise to every
        # candidate-vs-baseline comparison.
        self.worktree_path = Path(worktree_path or (self.workspace_root.parent / "eval_wt" / "wt")).resolve()
        self._worktree_lock = threading.Lock()

    @contextmanager
    def _checkout(self, commit_sha: str) -> Iterator[Path]:
        with self._worktree_lock:
            wt = self.worktree_path
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(self.repo_root), "worktree", "prune"], capture_output=True, check=False)
            if wt.exists():  # left over by an interrupted run
                try:
                    git_ops.remove_worktree(self.repo_root, wt)
                except Exception:  # noqa: BLE001
                    shutil.rmtree(wt, ignore_errors=True)
                subprocess.run(["git", "-C", str(self.repo_root), "worktree", "prune"], capture_output=True, check=False)
            git_ops.create_worktree(self.repo_root, wt, commit_sha)
            try:
                yield wt
            finally:
                git_ops.remove_worktree(self.repo_root, wt)

    def _run_one_in_worktree(
        self,
        *,
        worktree: Path,
        commit_sha: str,
        harness_id: str,
        task_id: str,
        out_path: Path,
        mode: Literal["normal", "fork_replay", "intervene"] = "normal",
        source_trace: Optional[ExecutionTrace] = None,
        target_step_idx: Optional[int] = None,
        intervention: Optional[dict[str, Any]] = None,
        perturbation: Optional[PerturbationSpec] = None,
        rng_seed: int = 0,
        experiment: str = "caho",
        activation_source: Optional[str] = None,
    ) -> ExecutionTrace:
        activated = None
        with tempfile.TemporaryDirectory(prefix="caho_call_") as td:
            td_path = Path(td)
            src_json = None
            if source_trace is not None:
                src_json = td_path / "source_trace.json"
                src_json.write_text(json.dumps(source_trace.to_dict(), ensure_ascii=False), encoding="utf-8")
            int_json = None
            if intervention is not None:
                int_json = td_path / "intervention.json"
                int_json.write_text(json.dumps(intervention, ensure_ascii=False), encoding="utf-8")
            pert_json = None
            if perturbation is not None:
                pert_json = td_path / "perturbation.json"
                pert_json.write_text(json.dumps(perturbation.to_dict(), ensure_ascii=False), encoding="utf-8")

            fork_runner_path = Path(__file__).resolve().with_name("fork_runner.py")
            orchestrator_root = Path(__file__).resolve().parents[2]
            session = f"{task_id}_{experiment}_{uuid.uuid4().hex[:8]}"
            with self.server_pool.lease() as env_url:
                argv = [
                    self.python_exe,
                    str(fork_runner_path),
                    "--task-id",
                    task_id,
                    "--env-url",
                    env_url,
                    "--config",
                    str(self.subject_config_path),
                    "--out",
                    str(out_path),
                    "--workspace",
                    str(self.workspace_root),
                    "--harness-id",
                    harness_id,
                    "--commit-sha",
                    commit_sha,
                    "--experiment",
                    experiment,
                    "--session",
                    session,
                    "--mode",
                    mode,
                    "--rng-seed",
                    str(rng_seed),
                ]
                if src_json is not None:
                    argv += ["--source-trace-json", str(src_json)]
                if target_step_idx is not None:
                    argv += ["--target-step-idx", str(target_step_idx)]
                if int_json is not None:
                    argv += ["--intervention-json", str(int_json)]
                if pert_json is not None:
                    argv += ["--perturbation-json", str(pert_json)]

                env = dict(os.environ)
                if activation_source:
                    env[WORKSPACE_ENV] = str(td_path)
                env["APPWORLD_ROOT"] = str(self.server_pool.appworld_root)
                # Candidate worktree precedes orchestrator/repo roots so candidate
                # benchmarks.appworld.* and raven.* resolve from the candidate commit,
                # while fork_runner.py (invoked by script path) explicitly pins caho.*
                # and benchmarks.appworld.evolve.grade to the immutable orchestrator checkout.
                py_parts = [str(worktree.resolve()), str(orchestrator_root), str(self.repo_root)]
                if existing := env.get("PYTHONPATH"):
                    py_parts.extend(p for p in existing.split(os.pathsep) if p)
                env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(py_parts))
                # The worktree is shared by concurrent tasks and must stay
                # byte-identical; bytecode caches would be the only legitimate write.
                env["PYTHONDONTWRITEBYTECODE"] = "1"

                try:
                    cp = subprocess.run(
                        argv,
                        cwd=str(worktree),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=self.task_timeout_s,
                    )
                    infra_error: Optional[str] = None
                    elapsed = 0.0
                    if not out_path.is_file():
                        tail = (cp.stderr or cp.stdout or "").strip()[-400:]
                        infra_error = f"fork_runner exited rc={cp.returncode} without writing trace JSON: {tail}"
                except subprocess.TimeoutExpired:
                    infra_error = f"TimeoutExpired({self.task_timeout_s}s)"
                    elapsed = self.task_timeout_s
                if activation_source and infra_error is None:
                    activated = _beacon_fired(td_path, activation_source)

        if infra_error is not None:
            # Persist the infra trace so artifacts on disk reconcile with
            # infra_report (Option A paired exclusion removes infra pairwise).
            trace = ExecutionTrace(
                task_id=task_id,
                harness_id=harness_id,
                commit_sha=commit_sha,
                is_adversarial=perturbation is not None,
                success=False,
                loss=1.0,
                partial_loss=1.0,
                infra_error=infra_error,
                elapsed_s=elapsed,
                mode=mode,
                fork_step_idx=target_step_idx,
                perturbation=perturbation,
                rng_seed=rng_seed,
            )
            _write_trace(out_path, trace)
            return trace
        trace = ExecutionTrace.from_dict(json.loads(out_path.read_text(encoding="utf-8")))
        if activation_source:
            trace.activation_source = activation_source
            trace.activated = activated
            _write_trace(out_path, trace)
        return trace

    @staticmethod
    def _flag_violation(
        results: dict[int, ExecutionTrace],
        todo: list[tuple[int, dict[str, Any], Path]],
        dirty: list[str],
    ) -> None:
        """Void every trace that ran against a worktree the candidate mutated.

        Tasks share one checkout concurrently, so a write by any of them may
        have reached the others; which one did it cannot be told apart.
        """
        detail = "candidate mutated its source worktree during evaluation: " + ", ".join(dirty[:8])
        for idx, _item, out_path in todo:
            tr = results.get(idx)
            if tr is None:
                continue
            tr.success = False
            tr.loss = 1.0
            tr.partial_loss = 1.0
            tr.harness_violation = detail
            _write_trace(out_path, tr)

    def evaluate_batch(
        self,
        *,
        commit_sha: str,
        harness_id: str,
        items: list[dict[str, Any]],
        out_dir: Path,
        experiment: str = "caho",
        reuse_existing: bool = False,
        max_infra_retries: int = 2,
    ) -> list[ExecutionTrace]:
        """Evaluate a list of task specs concurrently inside ONE shared read-only candidate worktree.

        Each item dict supports:
          - ``task_id`` (str, required)
          - ``tag`` (str, optional filename stem)
          - ``mode`` ("normal" | "fork_replay" | "intervene", default "normal")
          - ``source_trace`` (ExecutionTrace | None)
          - ``target_step_idx`` (int | None)
          - ``intervention`` (dict | None)
          - ``perturbation`` (PerturbationSpec | None)
          - ``rng_seed`` (int, default 0)
          - ``activation_source`` (str | None, requested per-trial beacon)
        """
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        results: dict[int, ExecutionTrace] = {}
        todo: list[tuple[int, dict[str, Any], Path]] = []

        for idx, item in enumerate(items):
            tag = str(item.get("tag") or f"{item['task_id']}_{idx}")
            out_path = out_dir / f"{tag}.json"
            if reuse_existing:
                cached = read_cached_trace(out_path, commit_sha=commit_sha, item=item)
                if cached is not None:
                    results[idx] = cached
                    continue
            todo.append((idx, item, out_path))

        report = getattr(self, "batch_progress", None)
        if report:
            report(experiment, len(results), len(items))
        if todo:
            with self._checkout(commit_sha) as wt:
                pending = list(todo)
                for _attempt in range(max(0, int(max_infra_retries)) + 1):
                    if not pending:
                        break
                    for _idx, _item, stale_path in pending:
                        try:
                            stale_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    before_stat = _snapshot_tree_stat(wt)
                    max_workers = max(1, min(self.server_pool.conc, len(pending)))
                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        fut_map = {
                            pool.submit(
                                self._run_one_in_worktree,
                                worktree=wt,
                                commit_sha=commit_sha,
                                harness_id=harness_id,
                                task_id=str(item["task_id"]),
                                out_path=out_path,
                                mode=item.get("mode", "normal"),
                                source_trace=item.get("source_trace"),
                                target_step_idx=item.get("target_step_idx"),
                                intervention=item.get("intervention"),
                                perturbation=item.get("perturbation"),
                                rng_seed=int(item.get("rng_seed", 0)),
                                experiment=experiment,
                                **({"activation_source": item["activation_source"]} if item.get("activation_source") else {}),
                            ): idx
                            for idx, item, out_path in pending
                        }
                        for fut in as_completed(fut_map):
                            idx = fut_map[fut]
                            results[idx] = fut.result()
                            if report:
                                report(experiment, len(results), len(items))
                    dirty = sorted(set(worktree_changes(wt)) | set(_diff_tree_stat(before_stat, _snapshot_tree_stat(wt))))
                    if dirty:
                        # Void only traces that executed in this dirty worktree so previously
                        # cached clean traces on disk are never corrupted by a later batch.
                        self._flag_violation(results, todo, dirty)
                        _restore_worktree(wt)
                        break
                    pending = [
                        (idx, item, out_path)
                        for idx, item, out_path in pending
                        if results[idx].infra_error is not None
                    ]

        return [results[i] for i in range(len(items))]
