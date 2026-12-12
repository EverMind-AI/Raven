from collections import Counter

import pytest

from caho.blue_team.gatekeeper import CAHOGatekeeper
from caho.blue_team.target_probability import TargetProbabilityConfig, collect_target_probability
from caho.run_caho import _target_probability_policy
from caho.runtime import paired_target
from caho.types import CounterfactualResult, ExecutionTrace, RepairCandidate


class TargetEvaluator:
    def __init__(self, parent, child, infra=()):
        self.outcomes = {"parent": parent, "child": child}
        self.infra = set(infra)
        self.batches = []

    def evaluate_batch(self, *, commit_sha, harness_id, items, **_):
        self.batches.append((commit_sha, items))
        traces = []
        for item in items:
            index = item["rng_seed"] - 1000
            replay = item["mode"] == "fork_replay"
            ok = False if replay else self.outcomes[commit_sha][index]
            traces.append(
                ExecutionTrace(
                    item["task_id"],
                    harness_id,
                    commit_sha,
                    False,
                    ok,
                    float(not ok),
                    float(not ok),
                    rng_seed=item["rng_seed"],
                    infra_error="fixture timeout" if index in self.infra else None,
                    activated=False,
                    activation_source=item.get("activation_source"),
                    mode=item["mode"],
                )
            )
        return traces


def check(tmp_path, parent, child, infra=(), *, fork=True):
    evaluator = TargetEvaluator(parent, child, infra)
    gate = CAHOGatekeeper(
        evaluator=evaluator,
        l1_target_probability=TargetProbabilityConfig(),
        use_fork_replay=fork,
    )
    candidate = RepairCandidate(
        "r1_k0_runtime", "runtime", "parent", "child", [], "", "", True, activation_source="fixture"
    )
    trace = ExecutionTrace("455-35", "parent", "parent", False, False, 1.0, 1.0, rng_seed=0)
    cf = CounterfactualResult("455-35", 31, "action", None, 0, 0, 1, 1, {}, "")
    passed, evidence, _ = gate._run_l1_filter(
        cand=candidate,
        failing_trace=trace,
        cf=cf,
        clean_anchors=[],
        out_dir=tmp_path,
        baseline_commit_sha="parent",
    )
    return passed, evidence, evaluator.batches


def test_probability_screen_passes_even_when_the_diagnostic_replay_fails(tmp_path):
    passed, evidence, batches = check(tmp_path, [False, False, True], [True, True, True])
    assert passed
    result = evidence["target_probability"]
    assert result["outcome"] == "improves"
    assert result["delta"] == pytest.approx(2 / 3) and result["probability_improves"] == 0.875
    assert evidence["target_replay"]["target_success"] is False
    assert evidence["target_replay"]["target_activated"] is False
    assert [c for c, _ in batches] == ["parent", "child", "child"]
    normal_seeds = Counter(it["rng_seed"] for _, batch in batches for it in batch if it["mode"] == "normal")
    assert normal_seeds == {1000: 2, 1001: 2, 1002: 2}


def test_uncertain_l1_uses_the_full_budget_and_can_reach_l2(tmp_path):
    passed, evidence, batches = check(tmp_path, [False] * 9, [False] * 9, fork=False)
    assert passed and evidence["stage"] == "l1_pass_inconclusive"
    result = evidence["target_probability"]
    assert [look["valid_pairs"] for look in result["looks"]] == [3, 5, 9]
    assert result["probability_improves"] == 0.5
    assert [(arm, len(items)) for arm, items in batches] == [
        ("parent", 3),
        ("child", 3),
        ("child", 2),
        ("parent", 2),
        ("parent", 4),
        ("child", 4),
    ]


def test_probability_regression_ends_the_screen_early(tmp_path):
    passed, evidence, batches = check(tmp_path, [True] * 3, [False] * 3)
    assert not passed
    assert evidence["stage"] == "l1_target_probability_regression"
    assert evidence["target_probability"]["probability_improves"] == 0.0625
    assert len(batches) == 2


def test_infrastructure_failures_are_excluded_from_paired_inference(tmp_path):
    passed, evidence, batches = check(
        tmp_path,
        [False] * 9,
        [True] * 9,
        infra=range(8),
    )
    assert not passed and evidence["stage"] == "l1_target_infra"
    result = evidence["target_probability"]
    assert (result["attempted_pairs"], result["valid_pairs"], result["infra_pairs"]) == (9, 1, 8)
    assert len(batches) == 6


def test_target_deadline_returns_complete_pairs_without_starting_refill(tmp_path, monkeypatch):
    evaluator = TargetEvaluator([False] * 3, [True] * 3, infra=(1,))
    clock = [0.0]
    run = evaluator.evaluate_batch

    def evaluate(**kwargs):
        traces = run(**kwargs)
        if kwargs["commit_sha"] == "child":
            clock[0] = 10.0
        return traces

    monkeypatch.setattr(paired_target, "monotonic", lambda: clock[0])
    monkeypatch.setattr(evaluator, "evaluate_batch", evaluate)
    candidate = RepairCandidate("candidate", "text", "parent", "child", [], "", "", True)
    target = ExecutionTrace("455-35", "parent", "parent", False, False, 1, 1)
    evidence, sampler = collect_target_probability(
        evaluator=evaluator,
        candidate=candidate,
        target=target,
        parent_sha="parent",
        trials_dir=tmp_path,
        config=TargetProbabilityConfig((3,)),
        deadline=10.0,
    )
    assert evidence["deadline_reached"] and evidence["outcome"] == "insufficient_valid_pairs"
    assert evidence["valid_pairs"] == 2 and evidence["infra_pairs"] == 1 and len(sampler.trials) == 3
    assert len(evaluator.batches) == 2


def test_standard_launch_uses_the_new_l1_policy():
    assert _target_probability_policy({}) == TargetProbabilityConfig()
    assert _target_probability_policy({"l1_target_mode": "single_replay"}) is None
    with pytest.raises(ValueError, match="strictly increasing"):
        _target_probability_policy({"l1_target_looks": [3, 3, 9]})
