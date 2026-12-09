"""Use CAHO's concurrent trial scheduler with a file-based workbook worker."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

from caho.runtime.evaluator import AppWorldEvaluator, _write_trace
from caho.runtime.spreadsheet.container import WorkbookWorker, encode
from caho.types import ExecutionTrace
from evolver.tree import git_ops

HARNESS = "benchmarks/spreadsheetbench/harness/"
METRICS = ("spreadsheet_cells", "spreadsheet_cached_cells")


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
    ):
        case = self.dataset.cases[task_id]
        orchestrator = Path(__file__).resolve().parents[3]
        worker_name = f"caho-workbook-{uuid.uuid4().hex}"
        try:
            assets = {
                key: git_ops.read_file_at(self.repo_root, commit_sha, HARNESS + filename).decode("utf-8")
                for key, filename in (
                    ("prompt", "prompt.txt"),
                    ("description", "description.txt"),
                    ("execute", "execute.py"),
                )
            }
        except (ValueError, git_ops.GitOpError):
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
            "workspace": str(self.workspace_root),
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
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "caho.runtime.spreadsheet.runner", str(path)],
                    cwd=orchestrator,
                    env=env,
                    timeout=self.task_timeout_s,
                    capture_output=True,
                    check=False,
                )
                infra = f"workbook runner exited {result.returncode}"
            except subprocess.TimeoutExpired:
                infra = "workbook runner timed out"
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
