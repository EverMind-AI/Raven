import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from caho import run_caho as runner
from caho.red_team.adv_pool import AdversarialPool
from caho.round_sampling import pair_cohort_adversarials, pin_training_cohort
from caho.types import (
    AdversarialSample,
    CounterfactualResult,
    ExecutionTrace,
    PerturbationSpec,
    RepairCandidate,
    ShortcutHypothesis,
)


def test_round_cohort_is_reproducible_and_pinned_to_the_parent(tmp_path):
    pool = [f"t{i}" for i in range(298)]
    first = pin_training_cohort(tmp_path, 1, pool, 100, 20261211, "parent")
    assert len(set(first)) == 100
    assert first == pin_training_cohort(tmp_path, 1, pool[::-1], 100, 20261211, "parent")
    assert first != pin_training_cohort(tmp_path, 2, pool, 100, 20261211, "parent")
    with pytest.raises(ValueError, match="cohort or parent"):
        pin_training_cohort(tmp_path, 1, pool, 100, 20261211, "different")


def test_adversarial_pairing_stays_in_cohort_and_uses_current_parent(tmp_path):
    pool = AdversarialPool(tmp_path / "adv.json", max_size=8)
    pert = PerturbationSpec("paraphrase", instruction_override="fixture")
    samples = [
        AdversarialSample(
            tid,
            tid,
            "paraphrase",
            pert,
            ShortcutHypothesis(tid, "action", "tool.py", "fixture", tid, "paraphrase"),
            True,
        )
        for tid in ("fresh", "stale", "infra", "outside")
    ]
    pool.add_many(samples)
    live = ExecutionTrace("fresh", "H_1", "parent", True, False, 1, 1, perturbation=pert)

    def evaluate_batch(*, items, commit_sha, **_):
        assert [i["task_id"] for i in items] == ["stale", "infra"]
        return [
            ExecutionTrace("stale", "H_1", commit_sha, True, True, 0, 0),
            ExecutionTrace("infra", "H_1", commit_sha, True, False, 1, 1, infra_error="fixture"),
        ]

    paired, _ = pair_cohort_adversarials(
        pool,
        SimpleNamespace(evaluate_batch=evaluate_batch),
        training_ids={"fresh", "stale", "infra"},
        parent_sha="parent",
        harness_id="H_1",
        current_flips=[(samples[0], live)],
        out_dir=tmp_path,
    )
    assert [(s.adv_id, s.last_loss) for s in paired] == [("fresh", 1), ("stale", 0)]
    assert pool.get("stale").last_loss == 1


def test_runner_uses_one_cohort_per_round_across_retries_and_into_confirmation(tmp_path, monkeypatch):
    train = tmp_path / "train.txt"
    train.write_text("\n".join(f"train_{i}" for i in range(12)))
    test = tmp_path / "test.txt"
    test.write_text("sealed_1\nsealed_2\n")
    out = tmp_path / "run"
    cfg = {
        "repo_root": str(tmp_path),
        "work_dir": str(out),
        "base_sha": "base",
        "meta_model": {"model": "fixture"},
        "isolation": {"enabled": False},
        "subject": {
            "train_task_file": str(train),
            "test_task_file": str(test),
            "conc": 1,
            "appworld_data_root": str(tmp_path),
            "runtime_config": "unused",
        },
        "editor": {"raven_code_dir": str(tmp_path), "k_candidates": 1},
        "caho": {
            "max_rounds": 2,
            "round_sample_size": 3,
            "round_sample_seed": 123,
            "recombinations_per_round": 0,
            "r_clean_anchors": 0,
            "periodic_k": 1,
            "l1_target_mode": "single_replay",
        },
    }
    from raven.ops import harness_rounds

    coach = tmp_path / "workbench"
    coach.mkdir()
    cfg["caho"]["coach_directory"] = str(coach)
    reported = []

    def record_round(directory, work, index, started, state, before, after, *args):
        assert directory == coach
        reported.append((index, list(before), list(after)))

    monkeypatch.setattr(harness_rounds, "native_round", record_round)
    monkeypatch.setattr(runner, "load_caho_config", lambda _: cfg)
    monkeypatch.setattr(runner, "make_raven_call_fn", lambda *a, **kw: lambda _: "{}")
    monkeypatch.setattr(runner, "AppWorldServerPool", lambda **_: nullcontext(None))
    monkeypatch.setattr(runner.git_ops, "set_ephemeral_root", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "create_ref", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "worktree_at", lambda *_: nullcontext(tmp_path))
    monkeypatch.setattr(runner, "diff_changed_mutable_files", lambda *_: [])
    monkeypatch.setattr(
        runner.CounterfactualLocalizer,
        "localize",
        lambda *a, failing_trace, **kw: CounterfactualResult(
            failing_trace.task_id, 0, "action", None, 0, 0, 1, 1, {}, "fixture"
        ),
    )
    fixed = {"base": set()}
    batches = []

    def evaluate_batch(*, commit_sha, harness_id, experiment, items, **_):
        ids = [item["task_id"] for item in items]
        batches.append((experiment, ids))
        results = []
        for task_id in ids:
            ok = task_id in fixed[commit_sha]
            results.append(ExecutionTrace(task_id, harness_id, commit_sha, False, ok, float(not ok), float(not ok)))
        return results

    monkeypatch.setattr(runner, "AppWorldEvaluator", lambda **_: SimpleNamespace(evaluate_batch=evaluate_batch))
    targets_used = []

    def generate(self, *, round_idx, round_attempt, parent_sha, targets, **_):
        targets_used.append((round_idx, targets[0].trace.task_id))
        tid = targets[0].trace.task_id
        cid = f"r{round_idx}a{round_attempt}_k0_text"
        fixed[cid] = fixed[parent_sha].copy()
        if (round_idx, round_attempt) != (1, 1):
            fixed[cid].add(tid)
        return [RepairCandidate(cid, "text", parent_sha, cid, [], "", "", True, target_key=targets[0].key)]

    monkeypatch.setattr(runner.RavenCodeCausalRepairer, "generate_for_targets", generate)
    assert runner.run_caho(Path("fixture"), ablation="w/o-redteam") == 0
    actual = tmp_path / "run_w_o_redteam"
    cohorts = [json.loads((actual / "cohorts" / f"round_{n:02d}.json").read_bytes())["task_ids"] for n in (1, 2)]
    assert cohorts[0] != cohorts[1]
    assert reported == [(n, ids, ids) for n, ids in enumerate(cohorts, 1)]
    assert [(exp, ids) for exp, ids in batches if exp.startswith("clean_")] == [
        ("clean_H_0", cohorts[0]),
        ("clean_H_1", cohorts[1]),
    ]
    assert len(targets_used) == 3 and all(tid in cohorts[n - 1] for n, tid in targets_used)
    assert [ids for exp, ids in batches if "_l2b_" in exp] == cohorts
    assert [ids for exp, ids in batches if exp.startswith("blind_")] == [["sealed_1", "sealed_2"]]
    summary = [json.loads(line) for line in (actual / "telemetry.jsonl").read_text().splitlines()]
    assert [e["training_count"] for e in summary if e["event"] == "round_summary"] == [3, 3]
