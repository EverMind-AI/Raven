"""CAHO's adapter for Evolver's gated semantic archive."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.static_gate import is_mutable_raven_path
from caho.types import (
    AdversarialSample,
    CounterfactualResult,
    ExecutionTrace,
    GateDecision,
    RepairCandidate,
    TokenUsage,
)
from evolver.orchestrator.archive import CellElite, GsmeArchive, bind_where
from evolver.tree import git_ops


@dataclass(frozen=True)
class DonorReference:
    """Full source snapshots for files changed by one archived mechanism."""

    elite: CellElite
    before: dict[str, bytes]
    after: dict[str, bytes]


def _read_donor(repo_root: Path, elite: CellElite, whitelist_prefixes=None) -> DonorReference:
    sha = elite.git_commit_sha
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise ValueError("archive donor is not a full commit SHA")
    parent = f"{sha}^"
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--no-renames", "--name-status", "-z", parent, sha, "--"],
        capture_output=True, check=True, timeout=30,
    )
    fields = proc.stdout.rstrip(b"\0").split(b"\0") if proc.stdout else []
    before: dict[str, bytes] = {}
    after: dict[str, bytes] = {}
    if not fields or len(fields) % 2:
        raise ValueError("donor has no usable source changes")
    for status, encoded in zip(fields[::2], fields[1::2]):
        path = encoded.decode()
        allowed = is_mutable_raven_path(path, whitelist_prefixes) if whitelist_prefixes else is_mutable_raven_path(path)
        if status not in (b"A", b"M", b"D") or not allowed:
            raise ValueError("donor touches paths outside the mutable harness")
        if status != b"A":
            before[path] = git_ops.read_file_at(repo_root, parent, path)
        if status != b"D":
            after[path] = git_ops.read_file_at(repo_root, sha, path)
    return DonorReference(elite, before, after)


def collect_donor_references(
    archive: GsmeArchive,
    *,
    repo_root: Path,
    parent_sha: str,
    clean_traces: dict[str, ExecutionTrace],
    adv_samples: list[AdversarialSample],
    whitelist_prefixes=None,
) -> dict[str, DonorReference]:
    """Expose all eligible donors to the editor, ordered by cell rather than score."""
    references: dict[str, DonorReference] = {}
    active_adv = {f"adv:{sample.adv_id}" for sample in adv_samples if sample.verified_valid}
    eligible = archive.eligible_elites(parent_sha, limit=None, allow_file_overlap=True)
    for elite in sorted(eligible, key=lambda entry: entry.cell):
        if not elite.focused_task_ids:
            continue
        target = elite.focused_task_ids[0]
        trace = clean_traces.get(target)
        if target not in active_adv and (
            trace is None or trace.success or trace.infra_error is not None or trace.harness_violation
        ):
            continue
        try:
            reference = _read_donor(repo_root, elite, whitelist_prefixes) if whitelist_prefixes else _read_donor(repo_root, elite)
        except (subprocess.SubprocessError, git_ops.GitOpError, OSError, ValueError):
            archive.record_pairing(parent_sha, elite.node_id, "donor_source_unavailable")
            continue
        references[f"D{len(references) + 1}"] = reference
    return references


def write_donor_references(directory: Path, references: dict[str, DonorReference]) -> None:
    """Materialize source files as inert reference data inside the editor workspace."""
    catalog = []
    for label, reference in references.items():
        elite = reference.elite
        catalog.append({
            "id": label,
            "commit": elite.git_commit_sha,
            "cell": elite.cell,
            "summary": elite.summary,
            "historical_train_score": elite.score,
            "training_target": elite.focused_task_ids[0],
            "files_before": sorted(reference.before),
            "files_after": sorted(reference.after),
        })
        for side, files in (("before", reference.before), ("after", reference.after)):
            for relative, content in files.items():
                dest = directory / label / side / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
    (directory / "index.json").write_text(json.dumps(catalog, indent=2), encoding="utf-8")


def resolve_recombination_targets(
    candidates: list[RepairCandidate],
    references: dict[str, DonorReference],
    *,
    parent_sha: str,
    parent_id: str,
    clean_traces: dict[str, ExecutionTrace],
    adv_samples: list[AdversarialSample],
    cf: CounterfactualResult,
    evaluator: AppWorldEvaluator,
    out_dir: Path,
) -> tuple[dict[str, tuple[ExecutionTrace, CounterfactualResult]], TokenUsage]:
    """Check the selected donors' targets on the parent and route L1 to those tasks."""
    targets: dict[str, tuple[ExecutionTrace, CounterfactualResult]] = {}
    usage = TokenUsage()
    by_sha = {ref.elite.git_commit_sha: ref.elite for ref in references.values()}
    active_adv = {f"adv:{sample.adv_id}": sample for sample in adv_samples if sample.verified_valid}
    parent_adv_traces: dict[str, ExecutionTrace] = {}
    for candidate in candidates:
        if not candidate.l0_passed or not candidate.recombination_of:
            continue
        elite = by_sha.get(candidate.recombination_of)
        if elite is None:
            continue
        target = elite.focused_task_ids[0]
        sample = active_adv.get(target)
        candidate.target_key = target
        if sample is not None:
            if target not in parent_adv_traces:
                [trace] = evaluator.evaluate_batch(
                    commit_sha=parent_sha, harness_id=parent_id,
                    items=[{"task_id": sample.base_task_id, "tag": candidate.candidate_id, "mode": "normal",
                            "perturbation": sample.perturbation, "rng_seed": 0}],
                    out_dir=out_dir, experiment=candidate.candidate_id, reuse_existing=True,
                )
                usage.add(trace.usage)
                parent_adv_traces[target] = trace
            trace = parent_adv_traces[target]
        else:
            trace = clean_traces.get(target)
        if trace is not None and not (trace.success or trace.harness_violation):
            targets[candidate.candidate_id] = (
                trace, replace(cf, task_id=trace.task_id, target_step_idx=0, target_module=elite.why),
            )
    return targets, usage


def observe_round(
    archive: GsmeArchive,
    *,
    repo_root: Path,
    ref_namespace: str,
    candidates: list[RepairCandidate],
    decision: GateDecision,
    round_idx: int,
    target_module: str,
    target_key: str,
) -> None:
    """Record the search lineage and bank independent patches that beat H0 at L2b."""
    l1_by_id = {row["candidate_id"]: row for row in decision.l1_results}
    evaluated_scores = {result.candidate_id: result.gsme_score for result in decision.l2b_results}
    if not evaluated_scores and decision.l2b_candidate_id is not None:
        evaluated_scores[decision.l2b_candidate_id] = decision.gsme_score
    for candidate in candidates:
        candidate_id = candidate.candidate_id
        l1 = l1_by_id.get(candidate_id, {})
        promoted = decision.accepted and candidate_id == decision.chosen_candidate_id
        status = l1.get("stage")
        if candidate_id in evaluated_scores:
            status = "promoted" if promoted else "l2b_not_promoted"
        if candidate.recombination_of and status and status != "l1_donor_target_infra":
            archive.record_pairing(candidate.parent_sha, candidate.recombination_of, status)

        if candidate_id not in evaluated_scores or candidate.commit_sha is None:
            continue
        module = l1.get("target_module", target_module)
        where = bind_where(candidate.changed_files)
        cell = candidate.archive_cell or f"{where}::{module}"
        if promoted:
            archive.record_promotion(candidate.parent_sha, candidate.commit_sha, cell, tuple(candidate.changed_files))
        score = evaluated_scores[candidate_id]
        if candidate.recombination_of or score is None:
            continue
        elite = CellElite(
            cell=cell, node_id=candidate.commit_sha, git_commit_sha=candidate.commit_sha,
            score=score, round_index=round_idx, why=module, where=where,
            files=tuple(candidate.changed_files), focused_task_ids=(candidate.target_key or target_key,), summary=candidate.summary,
        )
        prior = archive.cells.get(cell)
        if prior is None or elite.score > prior.score:
            git_ops.create_ref(repo_root, f"{ref_namespace}/{elite.git_commit_sha}", elite.git_commit_sha)
            archive.offer(elite)
