"""Deterministic training cohorts shared by every attempt of a CAHO round."""

import json
import random
from dataclasses import replace
from pathlib import Path

from caho.red_team.adv_pool import AdversarialPool
from caho.runtime.evaluator import AppWorldEvaluator
from caho.types import AdversarialSample, ExecutionTrace, TokenUsage


def pin_training_cohort(
    work_dir: Path, round_idx: int, pool: list[str], size: int, seed: int, parent: str,
) -> list[str]:
    rng = random.Random(f"{seed}:{round_idx}")
    task_ids = rng.sample(sorted(set(pool)), size)
    path = work_dir / "cohorts" / f"round_{round_idx:02d}.json"
    record = {"round": round_idx, "seed": seed, "parent_commit_sha": parent, "task_ids": task_ids}
    if path.exists():
        if json.loads(path.read_bytes()) != record:
            raise ValueError("saved training cohort or parent differs from the requested round")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    return task_ids


def pair_cohort_adversarials(
    pool: AdversarialPool, evaluator: AppWorldEvaluator, *, training_ids: set[str],
    parent_sha: str, harness_id: str, current_flips: list[tuple[AdversarialSample, ExecutionTrace]],
    out_dir: Path,
) -> tuple[list[AdversarialSample], TokenUsage]:
    """Compare only attacks from this cohort whose score is known on the current parent."""
    candidates = [s for s in pool.samples if s.verified_valid and s.base_task_id in training_ids]
    observed = {s.adv_id: t for s, t in current_flips if t.commit_sha == parent_sha}
    pending = [s for s in candidates if s.adv_id not in observed]
    usage = TokenUsage()
    if pending:
        traces = evaluator.evaluate_batch(
            commit_sha=parent_sha, harness_id=harness_id,
            items=[{"task_id": s.base_task_id, "tag": s.adv_id, "mode": "normal",
                    "rng_seed": 0, "perturbation": s.perturbation} for s in pending],
            out_dir=out_dir, experiment="round_adv_parent", reuse_existing=True,
        )
        for s, trace in zip(pending, traces, strict=True):
            observed[s.adv_id] = trace
            usage.add(trace.usage)
    paired = []
    for sample in candidates:
        trace = observed[sample.adv_id]
        if trace.commit_sha == parent_sha and trace.infra_error is None and trace.harness_violation is None:
            paired.append(replace(sample, last_loss=trace.loss, last_partial_loss=trace.partial_loss))
    return paired, usage
