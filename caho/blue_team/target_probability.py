"""Sequential, paired evaluation of a frozen repair on its training target."""

from dataclasses import dataclass
from math import comb
from pathlib import Path

from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.paired_target import TargetPairSampler
from caho.types import ExecutionTrace, RepairCandidate, TokenUsage


@dataclass(frozen=True)
class TargetProbabilityConfig:
    looks: tuple[int, ...] = (3, 5, 9)
    advance_probability: float = 0.8
    reject_probability: float = 0.2

    def __post_init__(self) -> None:
        if (
            not self.looks
            or any(type(n) is not int or n < 1 for n in self.looks)
            or tuple(sorted(set(self.looks))) != self.looks
        ):
            raise ValueError("L1 target looks must be strictly increasing positive integers")
        if not 0 < self.reject_probability < 0.5 < self.advance_probability < 1:
            raise ValueError("L1 target probability thresholds must bracket 0.5")


def _summarize_pairs(sampler: TargetPairSampler) -> dict:
    usable = sampler.valid
    pairs = [(a, b) for _, a, b in sampler.trials]
    wins = sum(not parent.success and child.success for parent, child in usable)
    losses = sum(parent.success and not child.success for parent, child in usable)
    # Conditional on discordance, a uniform prior gives Beta(wins+1, losses+1).
    # An integer beta tail is the corresponding fair-binomial CDF at wins.
    order = wins + losses + 1
    probability = sum(comb(order, i) for i in range(wins + 1)) / (2 ** order)
    return {
        "attempted_pairs": len(pairs),
        "valid_pairs": len(usable),
        "infra_pairs": sum(a.infra_error is not None or b.infra_error is not None for a, b in pairs),
        "invalid_parent_pairs": sum(a.harness_violation is not None for a, _ in pairs),
        "candidate_harness_violation": any(
            b.harness_violation is not None for b in sampler.candidate_observations.values()
        ),
        "parent_passes": sum(a.success for a, _ in usable),
        "candidate_passes": sum(b.success for _, b in usable),
        "wins": wins,
        "losses": losses,
        "delta": (wins - losses) / len(usable) if usable else None,
        "probability_improves": probability if usable else None,
        "activation_observed": sum(b.activated is not None for _, b in usable),
        "activation_fired": sum(b.activated is True for _, b in usable),
        "seeds": [b.rng_seed for _, b in usable],
        "reused_pairs": sampler.reused,
    }


def collect_target_probability(
    *,
    evaluator: AppWorldEvaluator,
    candidate: RepairCandidate,
    target: ExecutionTrace,
    parent_sha: str,
    trials_dir: Path,
    config: TargetProbabilityConfig,
    parent_dir: Path | None = None,
    deadline: float | None = None,
) -> tuple[dict, TargetPairSampler]:
    """Use the same valid-pair estimator for an editor check and formal L1."""
    looks: list[dict] = []
    sampler = TargetPairSampler(
        evaluator, candidate, target, parent_sha, trials_dir,
        max(config.looks[-1], 3 * config.looks[0]), first_tag=1, parent_dir=parent_dir, deadline=deadline,
    )
    for stop in config.looks:
        sampler.collect(stop)
        evidence = _summarize_pairs(sampler)
        p_improves = evidence["probability_improves"]
        outcome = "inconclusive"
        if evidence["candidate_harness_violation"]:
            outcome = "harness_violation"
        elif evidence["valid_pairs"] < config.looks[0]:
            outcome = "insufficient_valid_pairs"
        elif p_improves >= config.advance_probability:
            outcome = "improves"
        elif p_improves <= config.reject_probability:
            outcome = "regresses"
        looks.append({**evidence, "outcome": outcome})
        print(
            f"[caho:l1] {candidate.candidate_id} target={target.task_id} "
            f"parent={evidence['parent_passes']}/{evidence['valid_pairs']} "
            f"candidate={evidence['candidate_passes']}/{evidence['valid_pairs']} "
            f"p_improves={p_improves} outcome={outcome}",
            flush=True,
        )
        if (
            outcome in ("harness_violation", "improves", "regresses")
            or sampler.deadline_reached or len(sampler.trials) >= sampler.max_pairs
        ):
            break
    return {**looks[-1], "looks": looks, "deadline_reached": sampler.deadline_reached}, sampler


def evaluate_l1_target_probability(
    *,
    evaluator: AppWorldEvaluator,
    candidate: RepairCandidate,
    target: ExecutionTrace,
    parent_sha: str,
    out_dir: Path,
    config: TargetProbabilityConfig,
) -> tuple[dict, TokenUsage]:
    evidence, sampler = collect_target_probability(
        evaluator=evaluator, candidate=candidate, target=target, parent_sha=parent_sha, config=config,
        trials_dir=out_dir / "l1" / "target_probability" / candidate.candidate_id,
    )
    return evidence, sampler.usage
