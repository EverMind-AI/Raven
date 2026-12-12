"""Use CAHO's concurrent trial scheduler with a file-based workbook worker."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

from caho.blue_team.target_probability import TargetProbabilityConfig, collect_target_probability
from caho.runtime.evaluator import AppWorldEvaluator, _write_trace
from caho.runtime.spreadsheet.container import WorkbookWorker, encode
from caho.runtime.spreadsheet.target_feedback import workbook_target_diagnostics
from caho.runtime.static_gate import is_mutable_raven_path
from caho.runtime.target_check import target_feedback
from caho.runtime.target_trial import target_trial_args
from caho.types import ExecutionTrace, RepairCandidate
from evolver.tree import git_ops

HARNESS = "benchmarks/spreadsheetbench/harness/"
METRICS = ("spreadsheet_cells", "spreadsheet_cached_cells")
WORKBOOK_ASSETS = {
    "prompt": "prompt.txt",
    "description": "description.txt",
    "execute": "execute.py",
}


class SpreadsheetEvaluator(AppWorldEvaluator):
    def __init__(self, *, repo_root, subject_config_path, workspace_root, dataset, image, metric, conc, task_timeout_s):
        super().__init__(
            repo_root=repo_root,
            subject_config_path=subject_config_path,
            workspace_root=workspace_root,
            server_pool=SimpleNamespace(conc=conc),
            task_timeout_s=task_timeout_s,
        )
        if metric not in METRICS:
            raise ValueError(f"unknown workbook metric {metric!r}; supported: {', '.join(METRICS)}")
        self.dataset = dataset
        self.worker = WorkbookWorker(image)
        self.image = self.worker.image
        self.metric = metric
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        with self.subject_config_path.open("rb") as stream:
            runtime_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        binding = [dataset.digest, self.image, metric, runtime_digest]
        path = self.workspace_root / "evaluation_binding.json"
        if path.exists():
            if json.loads(path.read_text()) != binding:
                raise ValueError("workbook inputs or metric changed; use a new work_dir")
        else:
            path.write_text(json.dumps(binding), encoding="utf-8")

    repair_target_diagnostics = staticmethod(workbook_target_diagnostics)

    def evaluate_repair_target(
        self, snapshot: Path, target: ExecutionTrace, out_path: Path, candidate: str,
        activation_source: str | None = None, fork_step_idx: int | None = None,
    ) -> ExecutionTrace:
        """Run a diagnostic trial with the same runner and grader as L1."""
        (out_path.parent / "ws").mkdir(mode=0o700, parents=True, exist_ok=True)
        return self._run_one_in_worktree(
            worktree=snapshot, commit_sha=target.commit_sha, harness_id=candidate,
            out_path=out_path, experiment="editor_target_check", use_snapshot=True,
            **target_trial_args(target, fork_step_idx, activation_source),
        )

    def evaluate_paired_repair_target(
        self, snapshot: Path, target: ExecutionTrace, trials_dir: Path, candidate: str,
        activation_source: str | None, fork_step_idx: int | None, deadline: float,
        *, config: TargetProbabilityConfig,
    ) -> dict:
        files = {f.relative_to(snapshot).as_posix(): f.read_bytes() for f in (snapshot / HARNESS).rglob("*")
                 if f.is_file()}
        parent_listing = subprocess.check_output(
            ["git", "-C", str(self.repo_root), "ls-tree", "-rz", "--name-only", target.commit_sha, "--", HARNESS],
            timeout=30,
        )
        deletions = tuple(
            rel for raw in parent_listing.split(b"\0") if raw
            for rel in (os.fsdecode(raw),) if rel not in files and is_mutable_raven_path(rel, (HARNESS,))
        )
        sha, _ = git_ops.commit_files_as_child(
            self.repo_root, target.commit_sha, files, f"Editor target check {candidate}",
            deletions=deletions, deterministic=True,
        )
        patch = RepairCandidate(candidate, "editor_check", target.commit_sha, sha, [], "", "", True,
                                activation_source=activation_source)
        work = trials_dir / "snapshots" / sha
        replay = None
        with tempfile.TemporaryDirectory(prefix="workbook-editor-trial-") as directory:
            evaluator = copy.copy(self)
            evaluator.worktree_path = Path(directory) / "checkout"
            evaluator.workspace_root = Path(directory) / "ws"
            evaluator.workspace_root.mkdir()
            evaluator._worktree_lock = threading.Lock()
            evaluator._target_deadline = deadline
            evidence, sampler = collect_target_probability(
                evaluator=evaluator, candidate=patch, target=target, parent_sha=target.commit_sha, config=config,
                trials_dir=work, parent_dir=trials_dir / "parent", deadline=deadline,
            )
            if fork_step_idx is not None and not sampler.deadline_reached and evidence["outcome"] in (
                "improves", "inconclusive",
            ):
                [trace] = evaluator.evaluate_batch(
                    commit_sha=sha, harness_id=candidate, out_dir=work / "replay", experiment="editor_l1_replay",
                    items=[{**target_trial_args(target, fork_step_idx, activation_source), "tag": "replay"}],
                    reuse_existing=True, max_infra_retries=0,
                )
                replay = {
                    **target_feedback(trace, activation_source, workbook_target_diagnostics),
                    "fork_step_idx": fork_step_idx, "prefix_diverged_at": trace.prefix_diverged_at,
                    "replayed_llm_calls": trace.usage.replayed_llm_calls,
                }
                if trace.harness_violation is not None:
                    evidence["outcome"] = "harness_violation"
        options = {
            "improves": ("pass", "positive_evidence"),
            "inconclusive": ("inconclusive", "uncertain_probability"),
            "regresses": ("fail", "probability_regression"),
            "harness_violation": ("fail", "harness_violation"),
            "insufficient_valid_pairs": (
                "infra_error", "target_check_deadline" if evidence["deadline_reached"] else "insufficient_valid_pairs",
            ),
        }
        status, reason = options[evidence["outcome"]]
        seeds = set(evidence["seeds"])
        return {
            "status": status, "reason": reason, "mode": "paired_normal", "target_probability": evidence,
            "required_pairs": config.looks[0],
            "trials": [{
                "seed": seed, "valid": seed in seeds,
                "parent": target_feedback(parent, None, workbook_target_diagnostics),
                "candidate": target_feedback(child, activation_source, workbook_target_diagnostics),
            } for seed, parent, child in sampler.trials],
            **({"l1_replay": replay} if replay is not None else {}),
        }

    def _run_one_in_worktree(
        self,
        *,
        worktree,
        commit_sha,
        harness_id,
        task_id,
        out_path,
        mode="normal",
        source_trace=None,
        target_step_idx=None,
        intervention=None,
        perturbation=None,
        rng_seed=0,
        experiment="caho",
        activation_source=None,
        use_snapshot=False,
    ):
        case = self.dataset.cases[task_id]
        orchestrator = Path(__file__).resolve().parents[3]
        worker_name = f"caho-workbook-{uuid.uuid4().hex}"
        try:
            if use_snapshot:
                assets = {
                    key: (worktree / HARNESS / filename).read_text(encoding="utf-8")
                    for key, filename in WORKBOOK_ASSETS.items()
                }
            else:
                assets = {
                    key: git_ops.read_file_at(self.repo_root, commit_sha, HARNESS + filename).decode("utf-8")
                    for key, filename in WORKBOOK_ASSETS.items()
                }
        except (OSError, ValueError, git_ops.GitOpError):
            trace = ExecutionTrace(
                task_id=task_id,
                harness_id=harness_id,
                commit_sha=commit_sha,
                is_adversarial=perturbation is not None,
                success=False,
                loss=1.0,
                partial_loss=1.0,
                harness_violation="required workbook harness file is missing or invalid",
                mode=mode,
                fork_step_idx=target_step_idx,
                rng_seed=rng_seed,
                perturbation=perturbation,
            )
            _write_trace(out_path, trace)
            return trace
        request = {
            **assets,
            "worker": worker_name,
            "out": str(out_path),
            "session": f"{task_id}_{experiment}_{uuid.uuid4().hex[:8]}",
            "task_id": task_id,
            "harness_id": harness_id,
            "commit_sha": commit_sha,
            "config": str(self.subject_config_path),
            "workspace": str(out_path.parent / "ws" if use_snapshot else self.workspace_root),
            "skills": str(worktree / HARNESS / "skills"),
            "mode": mode,
            "fork_step_idx": target_step_idx,
            "intervention": intervention,
            "rng_seed": rng_seed,
            "activation_source": activation_source,
            "perturbation": perturbation.to_dict() if perturbation else None,
            "checkpoints": [row.to_dict() for row in source_trace.checkpoints] if source_trace else [],
            "initial": encode(self.dataset.read(case.initial)),
            "golden": encode(self.dataset.read(case.golden)),
            "instruction": case.instruction,
            "answer_range": case.answer_range,
            "answer_sheet": case.answer_sheet,
            "image": self.image,
            "metric": self.metric,
        }
        with tempfile.TemporaryDirectory(prefix="caho-workbook-request-") as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": str(orchestrator), "PYTHONDONTWRITEBYTECODE": "1"}
            deadline = getattr(self, "_target_deadline", None)
            limit = min(self.task_timeout_s, max(0.05, deadline - monotonic())) if deadline else self.task_timeout_s
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "caho.runtime.spreadsheet.runner", str(path)],
                    cwd=orchestrator,
                    env=env,
                    timeout=limit,
                    capture_output=True,
                    check=False,
                )
                infra = f"workbook runner exited {result.returncode}"
            except subprocess.TimeoutExpired:
                infra = "workbook runner timed out"
                try:
                    subprocess.run(
                        [
                            self.worker.docker,
                            "rm",
                            "-f",
                            *(f"{worker_name}-{phase}" for phase in ("execute", "reference", "candidate", "grade")),
                        ],
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if out_path.is_file():
            return ExecutionTrace.from_dict(json.loads(out_path.read_text(encoding="utf-8")))
        trace = ExecutionTrace(
            task_id=task_id,
            harness_id=harness_id,
            commit_sha=commit_sha,
            is_adversarial=perturbation is not None,
            success=False,
            loss=1.0,
            partial_loss=1.0,
            infra_error=infra,
            mode=mode,
            fork_step_idx=target_step_idx,
            rng_seed=rng_seed,
            perturbation=perturbation,
        )
        _write_trace(out_path, trace)
        return trace
