"""CAHO static, fork replay, and clean-anchored evaluation gates."""

from __future__ import annotations

import json
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, Optional

from caho.blue_team.slots import alternative_runtime_evidence, rotating_family_subset
from caho.blue_team.target_probability import TargetProbabilityConfig, evaluate_l1_target_probability
from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.target_trial import l1_fork_step, target_trial_args
from caho.types import (
    AdversarialSample,
    CounterfactualResult,
    ExecutionTrace,
    GateDecision,
    L2bResult,
    RepairCandidate,
    TokenUsage,
)


def _write_gate_artifact(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _mean_loss(traces: list[ExecutionTrace]) -> float:
    if not traces:
        return 0.0
    return sum(t.loss for t in traces) / len(traces)


def _mean_cost(traces: list[ExecutionTrace]) -> float:
    if not traces:
        return 0.0
    return sum(t.token_cost for t in traces) / len(traces)


def _flatten(trials: dict[str, list[ExecutionTrace]], task_ids: list[str]) -> list[ExecutionTrace]:
    return [tr for tid in dict.fromkeys(task_ids) for tr in trials.get(tid, [])]


def _infra_tasks(trials: dict[str, list[ExecutionTrace]]) -> list[str]:
    return sorted(tid for tid, runs in trials.items() if any(t.infra_error is not None for t in runs))


def _valid_traces(traces: list[ExecutionTrace]) -> list[ExecutionTrace]:
    return [t for t in traces if t.infra_error is None]


def _can_compare_finalist(
    trials: dict[str, list[ExecutionTrace]], clean_task_ids: list[str],
    adv_traces: list[ExecutionTrace], adv_samples: list[AdversarialSample],
) -> bool:
    clean_traces = _flatten(trials, clean_task_ids)
    return (
        (not clean_task_ids or any(t.infra_error is None for t in clean_traces))
        and (not adv_samples or any(t.infra_error is None for t in adv_traces))
        and all(t.harness_violation is None for t in (*clean_traces, *adv_traces))
    )


def _paired_clean_trials(
    base_trials: dict[str, list[ExecutionTrace]],
    cand_trials: dict[str, list[ExecutionTrace]],
    task_ids: list[str],
) -> tuple[list[ExecutionTrace], list[ExecutionTrace], list[str]]:
    """Pair baseline & candidate clean trials per (task_id, trial_idx), excluding infra errors pairwise."""
    paired_base: list[ExecutionTrace] = []
    paired_cand: list[ExecutionTrace] = []
    excluded: set[str] = set()
    for tid in dict.fromkeys(task_ids):
        b_runs = base_trials.get(tid, [])
        c_runs = cand_trials.get(tid, [])
        n_pairs = min(len(b_runs), len(c_runs))
        for idx in range(n_pairs):
            b_tr, c_tr = b_runs[idx], c_runs[idx]
            if b_tr.infra_error is None and c_tr.infra_error is None:
                paired_base.append(b_tr)
                paired_cand.append(c_tr)
            else:
                excluded.add(tid)
        if len(b_runs) != len(c_runs):
            excluded.add(tid)
    return paired_base, paired_cand, sorted(excluded)


def compute_objective(
    *,
    clean_loss: float,
    adv_loss: float,
    beta_adv: float,
    # Compatibility with callers supplying the old experiment parameters.
    cost: Optional[float] = None,
    ref_cost: Optional[float] = None,
    lambda_cost: Optional[float] = None,
) -> float:
    """J(H) = L_clean + beta * L_adv. Legacy cost arguments are ignored."""
    return clean_loss + beta_adv * adv_loss


def select_clean_anchors_for_module(
    clean_traces: dict[str, ExecutionTrace],
    module_name: str,
    *,
    r_anchors: int = 5,
) -> list[tuple[ExecutionTrace, int]]:
    """Select up to ``r_anchors`` representative passing clean traces that invoke ``module_name``.

    Uses stratified mid-range quantile sampling over ``step_count`` so L1 avoids
    clustering purely on extreme longest-horizon outliers, returning
    ``(trace, target_step_idx)`` pairs. When ``module_name == 'planning'``,
    the fork point is step 0 (full prompt/planning check); otherwise we pick a
    representative invocation step (median invocation) of ``module_name``.
    """
    if r_anchors <= 0:
        return []

    candidates: list[tuple[int, ExecutionTrace, int]] = []
    for tid in sorted(clean_traces):
        tr = clean_traces[tid]
        if not tr.success or not tr.checkpoints:
            continue
        matching_steps = [cp.step_idx for cp in tr.checkpoints if cp.module_name == module_name]
        if not matching_steps:
            continue
        step_k = 0 if module_name == "planning" else matching_steps[len(matching_steps) // 2]
        candidates.append((tr.step_count, tr, step_k))

    candidates.sort(key=lambda item: (item[0], item[1].task_id))
    n = len(candidates)
    if n <= r_anchors:
        return [(tr, step_k) for _, tr, step_k in candidates]
    if r_anchors == 1:
        mid = n // 2
        return [(candidates[mid][1], candidates[mid][2])]

    lo = int(0.15 * (n - 1))
    hi = int(0.85 * (n - 1))
    if hi - lo + 1 < r_anchors:
        lo, hi = 0, n - 1

    chosen_indices: list[int] = []
    used: set[int] = set()
    for i in range(r_anchors):
        target = lo + round(i * (hi - lo) / (r_anchors - 1))
        picked = None
        for delta in range(n):
            for cand_idx in (target + delta, target - delta):
                if lo <= cand_idx <= hi and cand_idx not in used:
                    picked = cand_idx
                    break
            if picked is not None:
                break
        if picked is None:
            for delta in range(n):
                for cand_idx in (target + delta, target - delta):
                    if 0 <= cand_idx < n and cand_idx not in used:
                        picked = cand_idx
                        break
                if picked is not None:
                    break
        assert picked is not None
        used.add(picked)
        chosen_indices.append(picked)

    chosen_indices.sort()
    return [(candidates[idx][1], candidates[idx][2]) for idx in chosen_indices]


class CAHOGatekeeper:
    """Four-stage acceptance funnel: L0 -> L1 target and anchors -> L2a -> L2b."""

    def __init__(
        self,
        *,
        evaluator: AppWorldEvaluator,
        beta_adv: float = 0.5,
        epsilon_clean: float = 0.0,
        r_clean_anchors: int = 5,
        l1_max_clean_regressions: int = 1,
        l1_target_probability: TargetProbabilityConfig | None = None,
        l2a_clean_subset: int = 30,
        l2a_mode: Literal["all", "paired_clean"] = "all",
        l2a_max_pass_drop: int = 1,
        l2b_k_val: int = 1,
        use_fork_replay: bool = True,
        rotate_screen_variants: bool = False,
        gsme_score_uses_h0_lift: bool = False,
        # Older launchers may still supply these obsolete keywords.
        lambda_cost: Optional[float] = None,
        eta_cost: Optional[float] = None,
    ) -> None:
        self.evaluator = evaluator
        self.beta_adv = float(beta_adv)
        self.epsilon_clean = float(epsilon_clean)
        self.r_clean_anchors = int(r_clean_anchors)
        self.l1_max_clean_regressions = max(0, int(l1_max_clean_regressions))
        self.l1_target_probability = l1_target_probability
        self.l2a_clean_subset = int(l2a_clean_subset)
        if l2a_mode not in ("all", "paired_clean"):
            raise ValueError("l2a_mode must be 'all' or 'paired_clean'")
        if self.l2a_clean_subset < 1 or l2a_max_pass_drop < 0:
            raise ValueError("l2a_clean_subset must be positive and l2a_max_pass_drop must be nonnegative")
        self.l2a_mode = l2a_mode
        self.l2a_max_pass_drop = l2a_max_pass_drop
        self.l2b_k_val = max(1, int(l2b_k_val))
        self.use_fork_replay = bool(use_fork_replay)
        self.rotate_screen_variants = bool(rotate_screen_variants)
        self.gsme_score_uses_h0_lift = gsme_score_uses_h0_lift

    def _run_l1_target(
        self,
        *,
        cand: RepairCandidate,
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        out_dir: Path,
        baseline_commit_sha: Optional[str],
    ) -> tuple[bool, dict[str, Any], TokenUsage]:
        """Screen the frozen patch on the chosen target before checking anchors."""
        if cand.commit_sha is None:
            raise ValueError("L1 target candidate has no commit")
        target_k = l1_fork_step(cf.target_step_idx, self.use_fork_replay)
        info: dict[str, Any] = {"candidate_id": cand.candidate_id}
        usage = TokenUsage()
        probability = self.l1_target_probability
        if probability:
            if not baseline_commit_sha:
                raise ValueError("probability L1 requires a parent commit")
            evidence, usage = evaluate_l1_target_probability(
                evaluator=self.evaluator, candidate=cand, target=failing_trace,
                parent_sha=baseline_commit_sha, out_dir=out_dir, config=probability,
            )
            observed = evidence["activation_observed"]
            info.update(
                mode="normal", target_probability=evidence, target_success=evidence["candidate_passes"] > 0,
                target_activated=bool(evidence["activation_fired"]) if observed else None,
            )
            rejection_stages = {
                "regresses": "l1_target_probability_regression",
                "insufficient_valid_pairs": "l1_target_infra",
                "harness_violation": "l1_harness_violation",
            }
            if stage := rejection_stages.get(evidence["outcome"]):
                return False, {**info, "passed": False, "stage": stage}, usage
            if target_k is None:
                return True, info, usage

        target_item = target_trial_args(failing_trace, target_k, cand.activation_source)
        [fail_replay] = self.evaluator.evaluate_batch(
            commit_sha=cand.commit_sha,
            harness_id=cand.candidate_id,
            items=[{**target_item, "tag": f"{cand.candidate_id}_l1_target"}],
            out_dir=out_dir / "l1",
            experiment=f"{cand.candidate_id}_l1t",
            **({"reuse_existing": True} if probability else {}),
        )
        usage.add(fail_replay.usage)
        replay = {
            "target_success": fail_replay.success,
            "target_partial_loss": fail_replay.partial_loss,
            "target_infra_error": fail_replay.infra_error,
            "target_activated": fail_replay.activated,
            "prefix_diverged_at": fail_replay.prefix_diverged_at,
            "mode": target_item["mode"],
        }
        if probability:
            info["target_replay"] = {
                **replay, "fork_step_idx": target_k, "replayed_llm_calls": fail_replay.usage.replayed_llm_calls,
                "checks_passed": fail_replay.pass_count, "checks_total": fail_replay.num_tests,
            }
            if fail_replay.harness_violation is not None:
                return False, {**info, "passed": False, "stage": "l1_harness_violation"}, usage
            return True, info, usage

        info.update(replay)
        if not fail_replay.success:
            if fail_replay.harness_violation is not None:
                stage = "l1_harness_violation"
            elif fail_replay.infra_error is not None:
                stage = "l1_target_infra"
            else:
                stage = "l1_target_fail"
            return False, {**info, "passed": False, "stage": stage}, usage

        if cand.activation_source and fail_replay.activated is not True:
            return False, {**info, "passed": False, "stage": "l1_runtime_not_activated"}, usage
        return True, info, usage

    def _run_l1_filter(
        self,
        *,
        cand: RepairCandidate,
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        clean_anchors: list[tuple[ExecutionTrace, int]],
        out_dir: Path,
        round_idx: int = 0,
        baseline_commit_sha: Optional[str] = None,
    ) -> tuple[bool, dict[str, Any], TokenUsage]:
        target_ok, info, usage = self._run_l1_target(
            cand=cand, failing_trace=failing_trace, cf=cf, out_dir=out_dir,
            baseline_commit_sha=baseline_commit_sha,
        )
        if not target_ok:
            return False, info, usage
        pass_stage = (
            "l1_pass_inconclusive"
            if info.get("target_probability", {}).get("outcome") == "inconclusive"
            else "l1_pass"
        )

        # Clean anchor regression check (r = 5 snapshots touching m*)
        if not clean_anchors:
            return True, {**info, "passed": True, "stage": pass_stage, "clean_anchors_checked": 0}, usage

        anchor_items: list[dict[str, Any]] = []
        anchor_meta: list[tuple[ExecutionTrace, int, str]] = []
        for idx, (atr, a_step_k) in enumerate(clean_anchors):
            a_mode = "fork_replay" if (self.use_fork_replay and a_step_k > 0) else "normal"
            anchor_meta.append((atr, a_step_k, a_mode))
            anchor_items.append(
                {
                    "task_id": atr.task_id,
                    "tag": f"{cand.candidate_id}_l1_clean_{idx}_{atr.task_id}",
                    "mode": a_mode,
                    "source_trace": atr if a_mode == "fork_replay" else None,
                    "target_step_idx": None if a_mode == "normal" else a_step_k,
                    "rng_seed": atr.rng_seed,
                    **({"activation_source": cand.activation_source} if cand.activation_source else {}),
                }
            )
        anchor_traces = self.evaluator.evaluate_batch(
            commit_sha=cand.commit_sha,
            harness_id=cand.candidate_id,
            items=anchor_items,
            out_dir=out_dir / "l1",
            experiment=f"{cand.candidate_id}_l1c",
        )
        for tr in anchor_traces:
            usage.add(tr.usage)

        violation_anchors = [tr.task_id for tr in anchor_traces if tr.harness_violation is not None]
        if violation_anchors:
            return (
                False,
                {
                    **info,
                    "passed": False,
                    "stage": "l1_harness_violation",
                    "clean_anchors_checked": len(anchor_traces),
                    "broken_clean_anchors": [tr.task_id for tr in anchor_traces if not tr.success],
                    "violation_clean_anchors": violation_anchors,
                    "confirmed_broken_anchors": violation_anchors,
                    "flaky_clean_anchors": [],
                    "infra_broken_anchors": [],
                    "allowed_clean_regressions": min(self.l1_max_clean_regressions, len(anchor_traces) // 3),
                },
                usage,
            )

        broken = [tr.task_id for tr in anchor_traces if not tr.success]
        infra_broken_idx = [i for i, tr in enumerate(anchor_traces) if (not tr.success) and (tr.infra_error is not None)]
        non_infra_failed_idx = [i for i, tr in enumerate(anchor_traces) if (not tr.success) and (tr.infra_error is None)]
        infra_broken = [anchor_traces[i].task_id for i in infra_broken_idx]

        confirmed_broken: list[str] = []
        flaky_clean: list[str] = []
        if non_infra_failed_idx and baseline_commit_sha and baseline_commit_sha != cand.commit_sha:
            base_items: list[dict[str, Any]] = []
            for i in non_infra_failed_idx:
                atr, a_step_k, a_mode = anchor_meta[i]
                fork_tag = a_step_k if a_mode == "fork_replay" else 0
                base_items.append(
                    {
                        "task_id": atr.task_id,
                        "tag": f"base_l1_clean_{atr.task_id}_k{fork_tag}",
                        "mode": a_mode,
                        "source_trace": atr if a_mode == "fork_replay" else None,
                        "target_step_idx": None if a_mode == "normal" else a_step_k,
                        "rng_seed": atr.rng_seed,
                    }
                )
            base_traces = self.evaluator.evaluate_batch(
                commit_sha=baseline_commit_sha,
                harness_id="baseline_l1_ctrl",
                items=base_items,
                out_dir=out_dir / "l1" / "baseline_anchors",
                experiment=f"r{round_idx}_l1base",
                reuse_existing=True,
            )
            for base_tr in base_traces:
                usage.add(base_tr.usage)
            for i, base_tr in zip(non_infra_failed_idx, base_traces):
                tid = anchor_traces[i].task_id
                if (not base_tr.success) and (base_tr.infra_error is None):
                    flaky_clean.append(tid)
                else:
                    confirmed_broken.append(tid)
        else:
            confirmed_broken = [anchor_traces[i].task_id for i in non_infra_failed_idx]

        allowed_regressions = min(self.l1_max_clean_regressions, len(anchor_traces) // 3)
        passed = (len(infra_broken) == 0) and (len(confirmed_broken) <= allowed_regressions)
        return (
            passed,
            {
                **info,
                "passed": passed,
                "stage": pass_stage if passed else "l1_clean_regression",
                "clean_anchors_checked": len(anchor_traces),
                "broken_clean_anchors": broken,
                "confirmed_broken_anchors": confirmed_broken,
                "flaky_clean_anchors": flaky_clean,
                "infra_broken_anchors": infra_broken,
                "allowed_clean_regressions": allowed_regressions,
                "activated_clean_anchors": sum(tr.activated is True for tr in anchor_traces),
            },
            usage,
        )

    def _eval_clean_and_adv(
        self,
        *,
        commit_sha: str,
        harness_id: str,
        clean_task_ids: list[str],
        adv_samples: list[AdversarialSample],
        k_val: int,
        out_dir: Path,
        tag_prefix: str,
        activation_source: Optional[str] = None,
        cached_traces: Optional[dict[str, ExecutionTrace]] = None,
    ) -> tuple[dict[str, ExecutionTrace], dict[str, list[ExecutionTrace]], list[ExecutionTrace], TokenUsage]:
        """Return (k=0 trace per task, all K trials per task, adversarial traces, usage)."""
        items: list[dict[str, Any]] = []
        keys: list[str] = []
        for tid in clean_task_ids:
            for k in range(k_val):
                items.append({"task_id": tid, "tag": f"clean_{tid}_k{k}", "mode": "normal", "rng_seed": k})
                keys.append(tid)
        for sample in adv_samples:
            items.append(
                {
                    "task_id": sample.base_task_id,
                    "tag": f"adv_{sample.adv_id}",
                    "mode": "normal",
                    "perturbation": sample.perturbation,
                    "rng_seed": 0,
                }
            )

        if activation_source:
            for item in items:
                item["activation_source"] = activation_source
        cached = cached_traces or {}
        traces = self.evaluator.evaluate_batch(
            commit_sha=commit_sha,
            harness_id=harness_id,
            items=[item for item in items if item["tag"] not in cached],
            out_dir=out_dir,
            experiment=tag_prefix,
            reuse_existing=True,
        )
        usage = TokenUsage()
        for tr in traces:
            usage.add(tr.usage)

        fresh = iter(traces)
        traces = [cached[item["tag"]] if item["tag"] in cached else next(fresh) for item in items]
        trials: dict[str, list[ExecutionTrace]] = {}
        for tid, tr in zip(keys, traces):
            trials.setdefault(tid, []).append(tr)
        primary = {tid: runs[0] for tid, runs in trials.items()}
        return primary, trials, list(traces[len(keys):]), usage

    def _l2a_subset_ids(self, clean_task_ids: list[str], round_idx: int) -> list[str]:
        if self.l2a_mode == "all" or len(clean_task_ids) <= self.l2a_clean_subset:
            return []
        if self.rotate_screen_variants:
            return rotating_family_subset(clean_task_ids, self.l2a_clean_subset, round_idx)
        stride = max(1, len(clean_task_ids) // self.l2a_clean_subset)
        return clean_task_ids[::stride][: self.l2a_clean_subset]

    def _screen_one_candidate(
        self,
        candidate: RepairCandidate,
        *,
        round_idx: int,
        subset_ids: list[str],
        base: dict[str, list[ExecutionTrace]],
        out_dir: Path,
    ) -> tuple[bool, dict[str, Any], Optional[dict[str, ExecutionTrace]], TokenUsage]:
        if candidate.commit_sha is None:
            raise ValueError(f"L2a candidate {candidate.candidate_id} has no commit")
        primary, trials, _, cost = self._eval_clean_and_adv(
            commit_sha=candidate.commit_sha,
            harness_id=candidate.candidate_id,
            clean_task_ids=subset_ids,
            adv_samples=[],
            k_val=1,
            out_dir=out_dir / "l2b" / candidate.candidate_id,
            tag_prefix=f"r{round_idx}_l2b_{candidate.candidate_id}",
            activation_source=candidate.activation_source,
        )
        paired_base, paired_cand, _ = _paired_clean_trials(base, trials, subset_ids)
        has_violation = any(tr.harness_violation is not None for tr in primary.values())
        pass_drop = sum(tr.success for tr in paired_base) - sum(tr.success for tr in paired_cand)
        # Without a usable pair the coarse screen has no evidence to reject.
        passed = not has_violation and (not paired_cand or pass_drop <= self.l2a_max_pass_drop)
        info = {
            "candidate_id": candidate.candidate_id,
            "clean_subset_loss": round(_mean_loss(paired_cand), 4) if paired_cand else None,
            "valid_clean_count": len(paired_cand),
            "net_pass_drop": pass_drop if paired_cand else None,
            "harness_violation": has_violation,
            "passed": passed,
        }
        cached = (
            {f"clean_{tid}_k0": trace for tid, trace in primary.items() if trace.infra_error is None}
            if passed
            else None
        )
        return passed, info, cached, cost

    def _screen_candidates(
        self,
        candidates: list[RepairCandidate],
        *,
        round_idx: int,
        clean_task_ids: list[str],
        baseline_clean_traces: dict[str, ExecutionTrace],
        out_dir: Path,
    ) -> tuple[list[RepairCandidate], list[dict[str, Any]], dict[str, dict[str, ExecutionTrace]], TokenUsage]:
        subset_ids = self._l2a_subset_ids(clean_task_ids, round_idx)
        if not subset_ids:
            return candidates, [], {}, TokenUsage()
        base = {tid: [baseline_clean_traces[tid]] for tid in subset_ids if tid in baseline_clean_traces}
        finalists: list[RepairCandidate] = []
        results: list[dict[str, Any]] = []
        cached: dict[str, dict[str, ExecutionTrace]] = {}
        usage = TokenUsage()
        for candidate in candidates:
            passed, info, cand_cached, cost = self._screen_one_candidate(
                candidate,
                round_idx=round_idx,
                subset_ids=subset_ids,
                base=base,
                out_dir=out_dir,
            )
            usage.add(cost)
            results.append(info)
            if passed and cand_cached is not None:
                finalists.append(candidate)
                cached[candidate.candidate_id] = cand_cached
        return finalists, results, cached, usage

    def _baseline_trials(
        self,
        *,
        baseline_clean_traces: dict[str, ExecutionTrace],
        baseline_commit_sha: Optional[str],
        clean_task_ids: list[str],
        k_val: int,
        out_dir: Path,
        experiment: str,
    ) -> tuple[dict[str, list[ExecutionTrace]], TokenUsage]:
        """The baseline's first ``k_val`` trials per task, measuring seeds 1..K-1 if needed.

        Comparing a K=3 candidate mean against a K=1 baseline would mix two
        estimators of different variance, so the baseline is always measured
        at the candidate's K. Results are cached under ``out_dir``.
        """
        trials = {tid: [baseline_clean_traces[tid]] for tid in clean_task_ids if tid in baseline_clean_traces}
        if k_val <= 1:
            return trials, TokenUsage()
        if not baseline_commit_sha:
            raise ValueError("an L2b confirm with K>1 needs baseline_commit_sha to measure the baseline at the same K")
        items = [
            {"task_id": tid, "tag": f"clean_{tid}_k{k}", "mode": "normal", "rng_seed": k}
            for tid in clean_task_ids
            for k in range(1, k_val)
        ]
        traces = self.evaluator.evaluate_batch(
            commit_sha=baseline_commit_sha,
            harness_id="baseline",
            items=items,
            out_dir=out_dir,
            experiment=experiment,
            reuse_existing=True,
        )
        usage = TokenUsage()
        for item, tr in zip(items, traces):
            trials.setdefault(item["task_id"], []).append(tr)
            usage.add(tr.usage)
        return trials, usage

    def evaluate_and_decide(
        self,
        *,
        round_idx: int,
        candidates: list[RepairCandidate],
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        clean_task_ids: list[str],
        baseline_clean_traces: dict[str, ExecutionTrace],
        adv_samples: list[AdversarialSample],
        baseline_clean_loss: float,
        baseline_adv_loss: float,
        baseline_cost: float,
        ref_cost_h0: Optional[float] = None,  # legacy call signature
        out_dir: Path,
        baseline_commit_sha: Optional[str] = None,
        k_val: Optional[int] = None,
        baseline_trials_dir: Optional[Path] = None,
        l1_target_overrides: Optional[dict[str, tuple[ExecutionTrace, CounterfactualResult]]] = None,
        gsme_h0_outcomes: Optional[dict[str, bool]] = None,
    ) -> tuple[GateDecision, Optional[dict[str, ExecutionTrace]], Optional[list[ExecutionTrace]]]:
        """Confirm every L2a qualifier and return the best promotion and its traces.

        ``k_val`` overrides ``l2b_k_val`` for this round (periodic K=3 confirm).
        ``new_clean_traces`` holds the k=0 trial per task; all K trials are
        written under ``GateDecision.l2b_dir``.
        """
        frozen_usage = TokenUsage()
        j_before = compute_objective(
            clean_loss=baseline_clean_loss,
            adv_loss=baseline_adv_loss,
            beta_adv=self.beta_adv,
        )

        valid_l0 = [c for c in candidates if c.l0_passed and c.commit_sha]
        if not valid_l0:
            reasons = "; ".join(f"{c.candidate_id}: {c.l0_reason}" for c in candidates)
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason=f"all candidates failed L0 static gate ({reasons})",
                    clean_loss_before=baseline_clean_loss,
                    clean_loss_after=baseline_clean_loss,
                    adv_loss_before=baseline_adv_loss,
                    adv_loss_after=baseline_adv_loss,
                    cost_before=baseline_cost,
                    cost_after=baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    frozen_usage=frozen_usage,
                ),
                None,
                None,
            )

        # L1: Fork-replay filter
        l1_results: list[dict[str, Any]] = []
        l1_survivors: list[RepairCandidate] = []
        target_overrides = l1_target_overrides or {}
        for cand in valid_l0:
            ok, info, u = self._run_l1_for_candidate(
                cand, round_idx=round_idx, failing_trace=failing_trace, cf=cf,
                baseline_clean_traces=baseline_clean_traces, out_dir=out_dir,
                baseline_commit_sha=baseline_commit_sha, target_overrides=target_overrides,
            )
            frozen_usage.add(u)
            l1_results.append(info)
            if ok:
                l1_survivors.append(cand)

        if not l1_survivors:
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason="all L0 candidates eliminated by L1 target or anchor checks",
                    clean_loss_before=baseline_clean_loss,
                    clean_loss_after=baseline_clean_loss,
                    adv_loss_before=baseline_adv_loss,
                    adv_loss_after=baseline_adv_loss,
                    cost_before=baseline_cost,
                    cost_after=baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    l1_results=l1_results,
                    frozen_usage=frozen_usage,
                ),
                None,
                None,
            )

        finalists, l2a_results, screened_traces, screen_usage = self._screen_candidates(
            l1_survivors, round_idx=round_idx, clean_task_ids=clean_task_ids,
            baseline_clean_traces=baseline_clean_traces, out_dir=out_dir,
        )
        frozen_usage.add(screen_usage)
        if not finalists:
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason="no candidate met the L2a clean threshold and integrity check",
                    clean_loss_before=baseline_clean_loss,
                    clean_loss_after=baseline_clean_loss,
                    adv_loss_before=baseline_adv_loss,
                    adv_loss_after=baseline_adv_loss,
                    cost_before=baseline_cost,
                    cost_after=baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    l1_results=l1_results,
                    l2a_results=l2a_results,
                    frozen_usage=frozen_usage,
                ),
                None,
                None,
            )

        # Confirm every finalist against the same parent and keep the best promotion.
        k = self.l2b_k_val if k_val is None else max(1, int(k_val))
        base_trials: Optional[dict[str, list[ExecutionTrace]]] = None
        seed_zero = {tid: [baseline_clean_traces[tid]] for tid in clean_task_ids if tid in baseline_clean_traces}

        l2b_results: list[L2bResult] = []
        best_result: Optional[L2bResult] = None
        best_clean: Optional[dict[str, ExecutionTrace]] = None
        best_adv: Optional[list[ExecutionTrace]] = None
        candidate_shas: dict[str, str] = {}
        for candidate in finalists:
            if candidate.commit_sha is None:
                raise ValueError(f"L2b candidate {candidate.candidate_id} has no commit")
            candidate_id = candidate.candidate_id
            candidate_shas[candidate_id] = candidate.commit_sha
            l2b_dir = out_dir / "l2b" / candidate_id
            new_clean, new_trials, new_adv, usage = self._eval_clean_and_adv(
                commit_sha=candidate.commit_sha,
                harness_id=candidate_id,
                clean_task_ids=clean_task_ids,
                adv_samples=adv_samples,
                k_val=k,
                out_dir=l2b_dir,
                tag_prefix=f"r{round_idx}_l2b_{candidate_id}",
                activation_source=candidate.activation_source,
                cached_traces=screened_traces.pop(candidate_id, None),
            )
            frozen_usage.add(usage)
            # An invalid candidate cannot be promoted regardless of the parent score.
            if base_trials is None and _can_compare_finalist(new_trials, clean_task_ids, new_adv, adv_samples):
                base_trials, parent_usage = self._baseline_trials(
                    baseline_clean_traces=baseline_clean_traces,
                    baseline_commit_sha=baseline_commit_sha,
                    clean_task_ids=clean_task_ids,
                    k_val=k,
                    out_dir=baseline_trials_dir or (out_dir / "l2b" / "_baseline"),
                    experiment=f"r{round_idx}_l2b_base_k{k}",
                )
                frozen_usage.add(parent_usage)
            result = self._score_finalist(
                candidate, l2b_dir=l2b_dir, clean_task_ids=clean_task_ids,
                base_trials=base_trials if base_trials is not None else seed_zero,
                new_trials=new_trials, new_clean_map=new_clean, new_adv_traces=new_adv, adv_samples=adv_samples,
                baseline_clean_loss=baseline_clean_loss, baseline_adv_loss=baseline_adv_loss,
                baseline_cost=baseline_cost, gsme_h0_outcomes=gsme_h0_outcomes,
            )
            payload = {**asdict(result), "commit_sha": candidate.commit_sha}
            _write_gate_artifact(l2b_dir / "l2b_result.json", payload)
            l2b_results.append(result)
            # Gains are paired against each candidate's available parent trials.
            rank = (not result.passed, result.j_after - result.j_before)
            if best_result is None or rank < (not best_result.passed, best_result.j_after - best_result.j_before):
                best_result = result
                best_clean = new_clean if result.passed else None
                best_adv = new_adv if result.passed else None

        if best_result is None:
            raise RuntimeError("L2b finished without a result")
        best = best_result
        decision = GateDecision(
            accepted=best.passed,
            chosen_candidate_id=best.candidate_id if best.passed else None,
            chosen_commit_sha=candidate_shas[best.candidate_id] if best.passed else None,
            reason=best.reason,
            clean_loss_before=round(best.clean_loss_before, 4),
            clean_loss_after=round(best.clean_loss_after, 4),
            adv_loss_before=round(best.adv_loss_before, 4),
            adv_loss_after=round(best.adv_loss_after, 4),
            cost_before=round(best.cost_before, 1),
            cost_after=round(best.cost_after, 1),
            j_before=round(best.j_before, 4),
            j_after=round(best.j_after, 4),
            l1_results=l1_results,
            l2a_results=l2a_results,
            frozen_usage=frozen_usage,
            k_val=k,
            infra_report=best.infra_report,
            l2b_dir=best.l2b_dir,
            l2b_candidate_id=best.candidate_id,
            gsme_score=best.gsme_score,
            activated_clean_trials=best.activated_clean_trials,
            l2b_results=l2b_results,
        )
        return decision, best_clean, best_adv

    def _run_l1_for_candidate(
        self,
        cand: RepairCandidate,
        *,
        round_idx: int,
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        baseline_clean_traces: dict[str, ExecutionTrace],
        out_dir: Path,
        baseline_commit_sha: Optional[str],
        target_overrides: dict[str, tuple[ExecutionTrace, CounterfactualResult]],
    ) -> tuple[bool, dict[str, Any], TokenUsage]:
        override = target_overrides.get(cand.candidate_id)
        if cand.recombination_of and (override is None or override[0].infra_error is not None):
            return (
                False,
                {
                    "candidate_id": cand.candidate_id,
                    "passed": False,
                    "stage": "l1_donor_target_unavailable" if override is None else "l1_donor_target_infra",
                },
                TokenUsage(),
            )
        target_trace, target_cf = override or (failing_trace, cf)
        if cand.edit_slot == "runtime_alternative":
            target_cf = alternative_runtime_evidence(target_cf)
        clean_anchors = select_clean_anchors_for_module(
            baseline_clean_traces, target_cf.target_module, r_anchors=self.r_clean_anchors
        )
        if self.l1_target_probability is not None:
            _write_gate_artifact(out_dir / "l1" / f"{cand.candidate_id}_l1_plan.json", {
                "candidate_id": cand.candidate_id,
                "commit_sha": cand.commit_sha,
                "target_task_id": target_trace.task_id,
            })
        ok, info, u = self._run_l1_filter(
            cand=cand,
            failing_trace=target_trace,
            cf=target_cf,
            clean_anchors=clean_anchors,
            out_dir=out_dir,
            round_idx=round_idx,
            baseline_commit_sha=baseline_commit_sha,
        )
        info["target_task_id"] = target_trace.task_id
        info["target_key"] = cand.target_key or target_trace.task_id
        info["target_module"] = target_cf.target_module
        info["target_step_idx"] = target_cf.target_step_idx
        if self.l1_target_probability is not None:
            _write_gate_artifact(
                out_dir / "l1" / f"{cand.candidate_id}_l1_result.json",
                {**info, "commit_sha": cand.commit_sha},
            )
        return ok, info, u

    def create_streaming_session(
        self,
        *,
        round_idx: int,
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        clean_task_ids: list[str],
        baseline_clean_traces: dict[str, ExecutionTrace],
        adv_samples: list[AdversarialSample],
        baseline_clean_loss: float,
        baseline_adv_loss: float,
        baseline_cost: float,
        out_dir: Path,
        baseline_commit_sha: Optional[str] = None,
        k_val: Optional[int] = None,
        baseline_trials_dir: Optional[Path] = None,
        gsme_h0_outcomes: Optional[dict[str, bool]] = None,
        max_gate_workers: int = 2,
    ) -> "StreamingGateSession":
        """Create a per-candidate streaming L0 -> L1 -> L2a -> L2b pipeline."""
        return StreamingGateSession(
            gatekeeper=self,
            round_idx=round_idx,
            failing_trace=failing_trace,
            cf=cf,
            clean_task_ids=clean_task_ids,
            baseline_clean_traces=baseline_clean_traces,
            adv_samples=adv_samples,
            baseline_clean_loss=baseline_clean_loss,
            baseline_adv_loss=baseline_adv_loss,
            baseline_cost=baseline_cost,
            out_dir=out_dir,
            baseline_commit_sha=baseline_commit_sha,
            k_val=k_val,
            baseline_trials_dir=baseline_trials_dir,
            gsme_h0_outcomes=gsme_h0_outcomes,
            max_gate_workers=max_gate_workers,
        )

    def _score_finalist(
        self,
        chosen: RepairCandidate,
        *,
        l2b_dir: Path,
        clean_task_ids: list[str],
        base_trials: dict[str, list[ExecutionTrace]],
        new_trials: dict[str, list[ExecutionTrace]],
        new_clean_map: dict[str, ExecutionTrace],
        new_adv_traces: list[ExecutionTrace],
        adv_samples: list[AdversarialSample],
        baseline_clean_loss: float,
        baseline_adv_loss: float,
        baseline_cost: float,
        gsme_h0_outcomes: Optional[dict[str, bool]],
    ) -> L2bResult:

        cand_flat = _flatten(new_trials, clean_task_ids)
        paired_base, paired_cand, excluded_paired_clean_tasks = _paired_clean_trials(
            base_trials, new_trials, clean_task_ids
        )
        full_base_present = bool(clean_task_ids) and (len(base_trials) == len(set(clean_task_ids)))
        if full_base_present and paired_base:
            baseline_clean_loss = _mean_loss(paired_base)
            baseline_cost = _mean_cost(paired_base)
            clean_after = _mean_loss(paired_cand)
            cost_after = _mean_cost(paired_cand)
        else:
            valid_cand = _valid_traces(cand_flat)
            clean_after = _mean_loss(valid_cand) if valid_cand else (0.0 if not clean_task_ids else 1.0)
            cost_after = _mean_cost(valid_cand) if valid_cand else 0.0

        valid_adv_pairs = [(s, tr) for s, tr in zip(adv_samples, new_adv_traces) if tr.infra_error is None]
        excluded_adv = [s.adv_id for s, tr in zip(adv_samples, new_adv_traces) if tr.infra_error is not None]
        if valid_adv_pairs:
            paired_adv_before = sum(s.last_loss for s, _ in valid_adv_pairs) / len(valid_adv_pairs)
            adv_after = _mean_loss([tr for _, tr in valid_adv_pairs])
        else:
            paired_adv_before = 0.0 if not adv_samples else baseline_adv_loss
            adv_after = paired_adv_before

        j_before = compute_objective(
            clean_loss=baseline_clean_loss,
            adv_loss=paired_adv_before,
            beta_adv=self.beta_adv,
        )
        j_after = compute_objective(
            clean_loss=clean_after,
            adv_loss=adv_after,
            beta_adv=self.beta_adv,
        )

        has_violation = any(t.harness_violation is not None for t in (*cand_flat, *new_adv_traces))
        cond_integrity = not has_violation
        has_valid_clean = (not clean_task_ids) or (
            len(paired_cand) > 0 if full_base_present else len(_valid_traces(cand_flat)) > 0
        )
        has_valid_adv = (not adv_samples) or (len(valid_adv_pairs) > 0)
        cond_valid_sample = has_valid_clean and has_valid_adv

        infra_report = {
            "policy": "option_a_paired_exclusion: persistent infra excluded pairwise from clean and adv metrics",
            "baseline_infra_tasks": _infra_tasks(base_trials),
            "candidate_infra_tasks": _infra_tasks(new_trials),
            "adv_infra": excluded_adv,
            "excluded_paired_clean_tasks": excluded_paired_clean_tasks,
            "valid_paired_clean_trials": len(paired_cand),
            "valid_paired_adv_trials": len(valid_adv_pairs),
            "total_clean_trials": len(cand_flat),
            "candidate_harness_violation": has_violation,
        }

        cond_clean = clean_after <= baseline_clean_loss + self.epsilon_clean + 1e-9
        cond_j = j_after < j_before - 1e-9

        accepted = cond_clean and cond_j and cond_integrity and cond_valid_sample
        # Archive on the frozen H0 seed-0 cohort, even when L2b used K=3 for promotion.
        gsme_score = None
        if gsme_h0_outcomes and cond_integrity and cond_valid_sample:
            cohort = [new_clean_map.get(tid) for tid in gsme_h0_outcomes]
            if all(tr is not None and tr.infra_error is None for tr in cohort):
                passes = sum(tr.success for tr in cohort if tr is not None)
                gain = passes - sum(gsme_h0_outcomes.values())
                if gain > 0:
                    gsme_score = (gain if self.gsme_score_uses_h0_lift else passes) / len(cohort)
        if accepted:
            reason = (
                f"accepted {chosen.candidate_id}: clean_loss {baseline_clean_loss:.4f}->{clean_after:.4f}, "
                f"adv_loss {paired_adv_before:.4f}->{adv_after:.4f}, J {j_before:.4f}->{j_after:.4f}"
            )
        else:
            fails = []
            if not cond_integrity:
                fails.append("candidate mutated its source worktree (harness_violation)")
            if not cond_valid_sample:
                fails.append("no valid non-infra paired trials left to evaluate")
            if not cond_clean:
                fails.append(f"clean regression ({clean_after:.4f} > {baseline_clean_loss + self.epsilon_clean:.4f})")
            if not cond_j:
                fails.append(f"J did not improve ({j_after:.4f} >= {j_before:.4f})")
            reason = f"rejected {chosen.candidate_id} at L2b: " + "; ".join(fails)

        return L2bResult(
            candidate_id=chosen.candidate_id,
            passed=accepted,
            reason=reason,
            clean_loss_before=baseline_clean_loss,
            clean_loss_after=clean_after,
            adv_loss_before=paired_adv_before,
            adv_loss_after=adv_after,
            cost_before=baseline_cost,
            cost_after=cost_after,
            j_before=j_before,
            j_after=j_after,
            infra_report=infra_report,
            l2b_dir=str(l2b_dir),
            gsme_score=gsme_score,
            activated_clean_trials=sum(tr.activated is True for tr in paired_cand) if chosen.activation_source else None,
        )


class StreamingGateSession:
    """Per-candidate streaming pipeline: each candidate advances L0 -> L1 -> L2a -> L2b independently."""

    def __init__(
        self,
        *,
        gatekeeper: CAHOGatekeeper,
        round_idx: int,
        failing_trace: ExecutionTrace,
        cf: CounterfactualResult,
        clean_task_ids: list[str],
        baseline_clean_traces: dict[str, ExecutionTrace],
        adv_samples: list[AdversarialSample],
        baseline_clean_loss: float,
        baseline_adv_loss: float,
        baseline_cost: float,
        out_dir: Path,
        baseline_commit_sha: Optional[str] = None,
        k_val: Optional[int] = None,
        baseline_trials_dir: Optional[Path] = None,
        gsme_h0_outcomes: Optional[dict[str, bool]] = None,
        max_gate_workers: int = 2,
    ) -> None:
        self.gk = gatekeeper
        self.round_idx = round_idx
        self.failing_trace = failing_trace
        self.cf = cf
        self.clean_task_ids = clean_task_ids
        self.baseline_clean_traces = baseline_clean_traces
        self.adv_samples = adv_samples
        self.baseline_clean_loss = baseline_clean_loss
        self.baseline_adv_loss = baseline_adv_loss
        self.baseline_cost = baseline_cost
        self.out_dir = out_dir
        self.baseline_commit_sha = baseline_commit_sha
        self.k_val = gatekeeper.l2b_k_val if k_val is None else max(1, int(k_val))
        self.baseline_trials_dir = baseline_trials_dir
        self.gsme_h0_outcomes = gsme_h0_outcomes

        self._subset_ids = gatekeeper._l2a_subset_ids(clean_task_ids, round_idx)
        self._l2a_base = {
            tid: [baseline_clean_traces[tid]] for tid in self._subset_ids if tid in baseline_clean_traces
        }
        self._seed_zero = {
            tid: [baseline_clean_traces[tid]] for tid in clean_task_ids if tid in baseline_clean_traces
        }

        self._lock = threading.Lock()
        self._base_trials_lock = threading.Lock()
        self._base_trials: Optional[dict[str, list[ExecutionTrace]]] = None

        self._pool = ThreadPoolExecutor(max_workers=max(1, max_gate_workers))
        self._futures: list[Future[None]] = []
        self._all_candidates: list[RepairCandidate] = []
        self._valid_l0: list[RepairCandidate] = []
        self._l1_results: list[dict[str, Any]] = []
        self._l1_survivors: list[RepairCandidate] = []
        self._l2a_results: list[dict[str, Any]] = []
        self._finalists: list[RepairCandidate] = []
        self._l2b_results: list[L2bResult] = []
        self._candidate_shas: dict[str, str] = {}
        self._best_rank: Optional[tuple[bool, float]] = None
        self._winning_traces: dict[str, tuple[dict[str, ExecutionTrace], list[ExecutionTrace]]] = {}
        self._frozen_usage = TokenUsage()

    def submit(
        self,
        cand: RepairCandidate,
        target_overrides: Optional[dict[str, tuple[ExecutionTrace, CounterfactualResult]]] = None,
    ) -> None:
        with self._lock:
            self._all_candidates.append(cand)
            if not (cand.l0_passed and cand.commit_sha):
                return
            self._valid_l0.append(cand)
            self._candidate_shas[cand.candidate_id] = cand.commit_sha
        fut = self._pool.submit(self._run_candidate_pipeline, cand, target_overrides or {})
        with self._lock:
            self._futures.append(fut)

    def _get_base_trials(self) -> tuple[dict[str, list[ExecutionTrace]], TokenUsage]:
        with self._base_trials_lock:
            if self._base_trials is not None:
                return self._base_trials, TokenUsage()
            trials, parent_usage = self.gk._baseline_trials(
                baseline_clean_traces=self.baseline_clean_traces,
                baseline_commit_sha=self.baseline_commit_sha,
                clean_task_ids=self.clean_task_ids,
                k_val=self.k_val,
                out_dir=self.baseline_trials_dir or (self.out_dir / "l2b" / "_baseline"),
                experiment=f"r{self.round_idx}_l2b_base_k{self.k_val}",
            )
            self._base_trials = trials
            return trials, parent_usage

    def _run_candidate_pipeline(
        self,
        cand: RepairCandidate,
        target_overrides: dict[str, tuple[ExecutionTrace, CounterfactualResult]],
    ) -> None:
        # Stage L1
        ok_l1, l1_info, l1_usage = self.gk._run_l1_for_candidate(
            cand,
            round_idx=self.round_idx,
            failing_trace=self.failing_trace,
            cf=self.cf,
            baseline_clean_traces=self.baseline_clean_traces,
            out_dir=self.out_dir,
            baseline_commit_sha=self.baseline_commit_sha,
            target_overrides=target_overrides,
        )
        with self._lock:
            self._frozen_usage.add(l1_usage)
            self._l1_results.append(l1_info)
            if ok_l1:
                self._l1_survivors.append(cand)
        if not ok_l1:
            return

        # The default policy and small training splits bypass the coarse screen.
        cand_cached = None
        if self._subset_ids:
            passed, info, cand_cached, usage = self.gk._screen_one_candidate(
                cand, round_idx=self.round_idx, subset_ids=self._subset_ids,
                base=self._l2a_base, out_dir=self.out_dir,
            )
            with self._lock:
                self._frozen_usage.add(usage)
                self._l2a_results.append(info)
            if not passed:
                return
        with self._lock:
            self._finalists.append(cand)

        # Stage L2b
        if cand.commit_sha is None:
            raise ValueError(f"L2b candidate {cand.candidate_id} has no commit")
        l2b_dir = self.out_dir / "l2b" / cand.candidate_id
        new_clean, new_trials, new_adv, l2b_usage = self.gk._eval_clean_and_adv(
            commit_sha=cand.commit_sha,
            harness_id=cand.candidate_id,
            clean_task_ids=self.clean_task_ids,
            adv_samples=self.adv_samples,
            k_val=self.k_val,
            out_dir=l2b_dir,
            tag_prefix=f"r{self.round_idx}_l2b_{cand.candidate_id}",
            activation_source=cand.activation_source,
            cached_traces=cand_cached,
        )
        parent_usage = TokenUsage()
        base_trials: Optional[dict[str, list[ExecutionTrace]]] = None
        if _can_compare_finalist(new_trials, self.clean_task_ids, new_adv, self.adv_samples):
            base_trials, parent_usage = self._get_base_trials()

        result = self.gk._score_finalist(
            cand,
            l2b_dir=l2b_dir,
            clean_task_ids=self.clean_task_ids,
            base_trials=base_trials if base_trials is not None else self._seed_zero,
            new_trials=new_trials,
            new_clean_map=new_clean,
            new_adv_traces=new_adv,
            adv_samples=self.adv_samples,
            baseline_clean_loss=self.baseline_clean_loss,
            baseline_adv_loss=self.baseline_adv_loss,
            baseline_cost=self.baseline_cost,
            gsme_h0_outcomes=self.gsme_h0_outcomes,
        )
        payload = {**asdict(result), "commit_sha": cand.commit_sha}
        _write_gate_artifact(l2b_dir / "l2b_result.json", payload)

        with self._lock:
            self._frozen_usage.add(l2b_usage)
            self._frozen_usage.add(parent_usage)
            self._l2b_results.append(result)
            rank = (not result.passed, result.j_after - result.j_before)
            if self._best_rank is None or rank < self._best_rank:
                self._best_rank = rank
                self._winning_traces.clear()
            if result.passed and rank == self._best_rank:
                self._winning_traces[result.candidate_id] = new_clean, new_adv

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)

    def finalize(
        self, candidates: Optional[list[RepairCandidate]] = None,
    ) -> tuple[GateDecision, Optional[dict[str, ExecutionTrace]], Optional[list[ExecutionTrace]]]:
        try:
            for fut in self._futures:
                fut.result()
        finally:
            self.close()

        # Preserve the planned order for equal gains even if edits and trials finish out of order.
        order = {c.candidate_id: i for i, c in enumerate(candidates or self._all_candidates)}
        self._all_candidates.sort(key=lambda c: order[c.candidate_id])
        self._l1_results.sort(key=lambda row: order[row["candidate_id"]])
        self._l2a_results.sort(key=lambda row: order[row["candidate_id"]])
        self._l2b_results.sort(key=lambda result: order[result.candidate_id])
        j_before = compute_objective(
            clean_loss=self.baseline_clean_loss,
            adv_loss=self.baseline_adv_loss,
            beta_adv=self.gk.beta_adv,
        )
        if not self._valid_l0:
            reasons = "; ".join(f"{c.candidate_id}: {c.l0_reason}" for c in self._all_candidates)
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason=f"all candidates failed L0 static gate ({reasons})",
                    clean_loss_before=self.baseline_clean_loss,
                    clean_loss_after=self.baseline_clean_loss,
                    adv_loss_before=self.baseline_adv_loss,
                    adv_loss_after=self.baseline_adv_loss,
                    cost_before=self.baseline_cost,
                    cost_after=self.baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    frozen_usage=self._frozen_usage,
                ),
                None,
                None,
            )
        if not self._l1_survivors:
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason="all L0 candidates eliminated by L1 target or anchor checks",
                    clean_loss_before=self.baseline_clean_loss,
                    clean_loss_after=self.baseline_clean_loss,
                    adv_loss_before=self.baseline_adv_loss,
                    adv_loss_after=self.baseline_adv_loss,
                    cost_before=self.baseline_cost,
                    cost_after=self.baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    l1_results=self._l1_results,
                    frozen_usage=self._frozen_usage,
                ),
                None,
                None,
            )
        if not self._finalists:
            return (
                GateDecision(
                    accepted=False,
                    chosen_candidate_id=None,
                    chosen_commit_sha=None,
                    reason="no candidate met the L2a clean threshold and integrity check",
                    clean_loss_before=self.baseline_clean_loss,
                    clean_loss_after=self.baseline_clean_loss,
                    adv_loss_before=self.baseline_adv_loss,
                    adv_loss_after=self.baseline_adv_loss,
                    cost_before=self.baseline_cost,
                    cost_after=self.baseline_cost,
                    j_before=j_before,
                    j_after=j_before,
                    l1_results=self._l1_results,
                    l2a_results=self._l2a_results,
                    frozen_usage=self._frozen_usage,
                ),
                None,
                None,
            )
        best = min(self._l2b_results, key=lambda result: (not result.passed, result.j_after - result.j_before))
        decision = GateDecision(
            accepted=best.passed,
            chosen_candidate_id=best.candidate_id if best.passed else None,
            chosen_commit_sha=self._candidate_shas[best.candidate_id] if best.passed else None,
            reason=best.reason,
            clean_loss_before=round(best.clean_loss_before, 4),
            clean_loss_after=round(best.clean_loss_after, 4),
            adv_loss_before=round(best.adv_loss_before, 4),
            adv_loss_after=round(best.adv_loss_after, 4),
            cost_before=round(best.cost_before, 1),
            cost_after=round(best.cost_after, 1),
            j_before=round(best.j_before, 4),
            j_after=round(best.j_after, 4),
            l1_results=self._l1_results,
            l2a_results=self._l2a_results,
            frozen_usage=self._frozen_usage,
            k_val=self.k_val,
            infra_report=best.infra_report,
            l2b_dir=best.l2b_dir,
            l2b_candidate_id=best.candidate_id,
            gsme_score=best.gsme_score,
            activated_clean_trials=best.activated_clean_trials,
            l2b_results=self._l2b_results,
        )
        clean, adversarial = self._winning_traces.get(best.candidate_id, (None, None))
        return decision, clean, adversarial
