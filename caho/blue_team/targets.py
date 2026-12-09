"""Selection, localization and feedback for a round's training repair targets."""

from collections import Counter
from pathlib import Path
from typing import Optional

from caho.blue_team.counterfactual import CounterfactualLocalizer
from caho.blue_team.slots import alternative_runtime_evidence, expanded_slots_supported
from caho.red_team.adv_pool import AdversarialPool
from caho.runtime.evaluator import AppWorldEvaluator
from caho.types import (
    AdversarialSample,
    CounterfactualResult,
    ExecutionTrace,
    FragilityEntry,
    GateDecision,
    RepairCandidate,
    RepairTarget,
    TokenUsage,
    task_family,
)


def select_failures(
    flips: list[tuple[AdversarialSample, ExecutionTrace]],
    clean_failures: list[ExecutionTrace],
    *,
    cursor: int,
    limit: int,
    attempts: Optional[dict[str, int]] = None,
) -> list[tuple[Optional[AdversarialSample], ExecutionTrace]]:
    """Cover both sources and prefer different families before taking siblings."""
    start = cursor % len(clean_failures) if clean_failures else 0
    options: list[tuple[Optional[AdversarialSample], ExecutionTrace]] = [
        (sample, trace) for sample, trace in flips if sample.verified_valid and sample.base_task_id == trace.task_id
    ]
    options.extend((None, trace) for trace in clean_failures[start:] + clean_failures[:start])
    eligible = [
        (sample, trace) for sample, trace in options
        if not trace.success and trace.infra_error is None and not trace.harness_violation
    ]
    counts: Counter[bool] = Counter()
    families: set[str] = set()
    history = attempts or {}
    selected = []

    def priority(option: tuple[Optional[AdversarialSample], ExecutionTrace]):
        sample, trace = option
        source_count = counts[sample is not None]
        return (not selected and sample is None, source_count > 0, task_family(trace.task_id) in families, source_count,
                history.get(trace.task_id, 0) if limit > 1 else 0)

    while eligible and len(selected) < limit:
        sample, trace = min(eligible, key=priority)
        selected.append((sample, trace))
        counts[sample is not None] += 1
        families.add(task_family(trace.task_id))
        eligible = [option for option in eligible if option[1].task_id != trace.task_id]
    return selected


def recheck_pool_failures(
    pool: AdversarialPool, evaluator: AppWorldEvaluator, *, parent_sha: str, harness_id: str,
    covered: set[str], limit: int, out_dir: Path, training_ids: set[str], round_idx: int,
) -> tuple[list[tuple[AdversarialSample, ExecutionTrace]], TokenUsage]:
    """Fill spare places from the pool only after verifying failure on this parent."""
    failures = []
    usage = TokenUsage()
    pending = [
        s for s in pool.samples
        if s.verified_valid and s.last_loss > 0 and s.base_task_id in training_ids and s.base_task_id not in covered
    ]
    if not pending:
        return failures, usage
    offset = (round_idx - 1) % len(pending)
    pending = pending[offset:] + pending[:offset]
    observed: dict[str, tuple[float, float]] = {}
    for offset in range(0, len(pending), limit):
        batch = pending[offset:offset + limit]
        traces = evaluator.evaluate_batch(
            commit_sha=parent_sha, harness_id=harness_id,
            items=[{"task_id": s.base_task_id, "tag": s.adv_id, "mode": "normal",
                    "perturbation": s.perturbation, "rng_seed": 0} for s in batch],
            out_dir=out_dir, experiment="repair_pool_targets", reuse_existing=True,
        )
        for sample, trace in zip(batch, traces, strict=True):
            usage.add(trace.usage)
            if trace.infra_error is not None or trace.harness_violation:
                continue
            observed[sample.adv_id] = (trace.loss, trace.partial_loss)
            if not trace.success:
                failures.append((sample, trace))
        if len({trace.task_id for _, trace in failures}) >= limit:
            break
    if observed:
        pool.update_losses(observed)
    return failures, usage


def localize_targets(
    failures: list[tuple[Optional[AdversarialSample], ExecutionTrace]],
    *,
    localizer: Optional[CounterfactualLocalizer],
    parent_sha: str,
    harness_id: str,
    out_dir: Path,
    adaptive_slots: bool,
    fragility_map: dict[str, FragilityEntry],
) -> list[RepairTarget]:
    targets: list[RepairTarget] = []
    for index, (sample, trace) in enumerate(failures):
        if adaptive_slots and index >= 3 and not any(expanded_slots_supported(t.cf) for t in targets):
            break  # Weak evidence leaves just the three base edit slots.
        key = f"adv:{sample.adv_id}" if sample else trace.task_id
        hypothesis = sample.hypothesis if sample else None
        if localizer is None:
            cf = CounterfactualResult(
                task_id=trace.task_id, target_step_idx=0, target_module=hypothesis.target_module if hypothesis else "action",
                coupled_module=None, cte=0.0, partial_cte=0.0, orig_loss=trace.loss, intervened_loss=trace.loss,
                intervention_payload={}, rationale="w/o-forking ablation: full-trace observation reflection from step 0",
            )
        else:
            cf = localizer.localize(
                commit_sha=parent_sha, harness_id=harness_id, failing_trace=trace, hypothesis=hypothesis,
                out_dir=out_dir / f"target_{index + 1:02d}" if len(failures) > 1 else out_dir,
            )
        entry = fragility_map.setdefault(cf.target_module, FragilityEntry(module_name=cf.target_module))
        if cf.cte > 0:
            entry.cte_hit_count += 1
        targets.append(RepairTarget(key, trace, cf, hypothesis, entry))
        print(f"[caho:blue] target={key} module={cf.target_module} step={cf.target_step_idx} CTE={cf.cte:.2f}", flush=True)
    return targets


def record_repair_feedback(
    fragility_map: dict[str, FragilityEntry], targets: dict[str, RepairTarget],
    candidates: list[RepairCandidate], decision: GateDecision, round_idx: int,
) -> None:
    """Apply credit and rejection notes only to the modules actually attempted."""
    l1 = {row["candidate_id"]: row for row in decision.l1_results}
    l2a = {row["candidate_id"]: row for row in decision.l2a_results}
    l2b = {r.candidate_id: r for r in decision.l2b_results}
    failures: dict[tuple[str, str], list[tuple[str, str]]] = {}
    qualified: set[tuple[str, str]] = set()
    for cand in candidates:
        local = l1.get(cand.candidate_id, {})
        module = local.get("target_module")
        if module is None and cand.target_key in targets:
            cf = targets[cand.target_key].cf
            module = alternative_runtime_evidence(cf).target_module if cand.edit_slot == "runtime_alternative" else cf.target_module
        if module is None:
            continue
        entry = fragility_map.setdefault(module, FragilityEntry(module_name=module))
        pair = (module, cand.target_key or local.get("target_task_id", ""))
        if decision.accepted and cand.candidate_id == decision.chosen_candidate_id:
            entry.recent_modified_round = round_idx
            entry.clear_rejected_strategies()
            qualified.add(pair)
        elif cand.candidate_id in l2b and l2b[cand.candidate_id].passed:
            qualified.add(pair)
        elif cand.strategy_name != "gsme_recombination":
            outcome = l2b.get(cand.candidate_id)
            reason = outcome.reason if outcome else cand.l0_reason or local.get("stage", "not confirmed")
            if cand.candidate_id in l2a and not l2a[cand.candidate_id]["passed"]:
                reason = "rejected at L2a"
            failures.setdefault(pair, []).append((cand.strategy_name, reason))
    for (module, key), attempts in failures.items():
        if (module, key) not in qualified:
            entry = fragility_map[module]
            entry.repair_fail_count += 1
            entry.record_rejected_strategies([strategy for strategy, _ in attempts])
            entry.add_avoid_note(f"round {round_idx}, target {key}: " + "; ".join(dict.fromkeys(note for _, note in attempts)))
