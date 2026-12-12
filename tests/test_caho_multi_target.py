"""Coverage and attribution across independent targets in a CAHO round."""

import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from caho import run_caho as runner
from caho.blue_team.repairer import RavenCodeCausalRepairer
from caho.blue_team.targets import localize_targets, recheck_pool_failures, select_failures
from caho.red_team.adv_pool import AdversarialPool
from caho.types import (
    AdversarialSample,
    CounterfactualResult,
    ExecutionTrace,
    PerturbationSpec,
    RepairCandidate,
    ShortcutHypothesis,
    TokenUsage,
)


def trace(task, success=False, *, infra=None):
    return ExecutionTrace(
        task, "H_0", "base", False, success, float(not success), float(not success), infra_error=infra
    )


def flip(task, name):
    spec = PerturbationSpec("stdout", stdout_prefix=name)
    hypothesis = ShortcutHypothesis(name, "memory", "x.py", "format", task, "stdout")
    sample = AdversarialSample(name, task, "stdout", spec, hypothesis, True)
    tr = trace(task)
    tr.is_adversarial, tr.perturbation = True, spec
    return sample, tr


def test_selection_reserves_both_sources_prefers_distinct_families_and_rotates_clean_tasks():
    flips = [flip("music_1", "fmt"), flip("music_1", "fmt2"), flip("music_2", "sort")]
    clean = [trace("music_3"), trace("files_1"), trace("mail_2"), trace("broken", infra="timeout")]
    picked = select_failures(flips, clean, cursor=0, limit=3)
    assert [tr.task_id for _, tr in picked] == ["music_1", "files_1", "mail_2"]
    assert select_failures(flips, clean, cursor=0, limit=1) == [flips[0]]
    assert select_failures(flips[:2], [], cursor=0, limit=3) == [flips[0]]
    assert select_failures([], clean, cursor=2, limit=1)[0][1].task_id == "mail_2"
    assert not select_failures([], [trace("ok", True), trace("infra", infra="timeout")], cursor=0, limit=3)
    attempts = {"music_1": 4, "music_2": 1, "files_1": 3}
    picked = select_failures(flips, clean, cursor=0, limit=2, attempts=attempts)
    assert [tr.task_id for _, tr in picked] == ["music_2", "mail_2"]


def test_weak_evidence_limits_adaptive_localizations_and_separates_replay_outputs(tmp_path):
    inputs = [(None, trace(f"task_{i}")) for i in range(5)]
    folders = []

    def localize(**kw):
        folders.append(kw["out_dir"])
        tr = kw["failing_trace"]
        return CounterfactualResult(tr.task_id, 0, "action", None, 0, 0, 1, 1, {}, "weak")

    localized = localize_targets(
        inputs,
        localizer=SimpleNamespace(localize=localize),
        parent_sha="base",
        harness_id="H_0",
        out_dir=tmp_path,
        adaptive_slots=True,
        fragility_map={},
    )
    assert len(localized) == len(set(folders)) == 3
    assert [t.key for t in localized] == ["task_0", "task_1", "task_2"]


def test_one_strong_target_expands_the_shared_budget_and_gets_the_alternate_boundary(tmp_path, monkeypatch):
    inputs = [(None, trace(name)) for name in ("a", "b", "c")]

    def localize(**kw):
        name = kw["failing_trace"].task_id
        full = float(name == "b")
        return CounterfactualResult(
            name,
            2,
            "action",
            None,
            full,
            full,
            1,
            1 - full,
            {},
            "",
            probed_steps=[
                {
                    "module_name": "memory",
                    "step_idx": 7,
                    "cte": full,
                    "partial_cte": full,
                    "orig_loss": 1,
                    "intervened_loss": 1 - full,
                    "intervention": {},
                    "rationale": "other",
                }
            ],
        )

    targets = localize_targets(
        inputs,
        localizer=SimpleNamespace(localize=localize),
        parent_sha="base",
        harness_id="H_0",
        out_dir=tmp_path,
        adaptive_slots=True,
        fragility_map={},
    )
    editor = RavenCodeCausalRepairer(
        repo_root=tmp_path,
        raven_code_dir=tmp_path,
        design_model_spec={},
        k_candidates=5,
        parallel=True,
        mechanism_slots=True,
        adaptive_slots=True,
    )
    monkeypatch.setattr(editor, "_prepare_candidate_sandbox", lambda **kw: kw)
    monkeypatch.setattr(editor, "_execute_prepared", lambda prep: prep)
    monkeypatch.setattr(editor, "_finalize_candidate", lambda prep: SimpleNamespace(cf=prep["cf"]))
    result = editor.generate_for_targets(
        targets=targets,
        round_idx=1,
        parent_sha="base",
        work_tmp_dir=tmp_path,
        clean_anchor_summaries=[],
        recombination_donors={"D1": object()},
        recombinations_per_round=1,
    )
    assert [c.target_key for c in result] == ["a", "b", "c", "b", "b", None]
    assert result[3].edit_slot == "runtime_alternative"
    assert result[3].cf.task_id == "b" and result[3].cf.target_step_idx == 7


def test_pool_targets_are_reverified_on_current_parent(tmp_path):
    pool = AdversarialPool(tmp_path / "pool.json")
    for task in ("already_fixed_1", "still_wrong_1", "outside_training", "covered_2"):
        pool.add(flip(task, task)[0])
    tried = []

    def evaluate_batch(*, commit_sha, items, **_):
        assert commit_sha == "current"
        tried.extend(item["task_id"] for item in items)
        return [trace(item["task_id"], item["task_id"] == "already_fixed_1") for item in items]

    found, _ = recheck_pool_failures(
        pool,
        SimpleNamespace(evaluate_batch=evaluate_batch),
        parent_sha="current",
        harness_id="H_2",
        limit=1,
        covered={"covered_2"},
        training_ids={"already_fixed_1", "still_wrong_1", "covered_2"},
        out_dir=tmp_path,
        round_idx=1,
    )
    assert tried == ["already_fixed_1", "still_wrong_1"]
    assert [s.base_task_id for s, _ in found] == ["still_wrong_1"]
    assert pool.get("already_fixed_1").last_loss == 0


def test_round_can_promote_second_target_and_archive_its_own_evidence(tmp_path, monkeypatch):
    # Drive the real main loop, scheduler, L1, L2b and archive with deterministic offline outcomes.
    clean_ids = ["music_1", "files_1", "mail_1", "ok_1"]
    train = tmp_path / "train.txt"
    train.write_text("\n".join(clean_ids))
    out = tmp_path / "run"
    cfg = {
        "repo_root": str(tmp_path),
        "work_dir": str(out),
        "base_sha": "base",
        "meta_model": {"model": "fixture"},
        "isolation": {"enabled": False},
        "subject": {
            "train_task_file": str(train),
            "base_port": 1,
            "conc": 1,
            "appworld_data_root": str(tmp_path),
            "runtime_config": "unused",
        },
        "editor": {"raven_code_dir": str(tmp_path), "adaptive_slots": True, "k_candidates": 5},
        "caho": {"max_rounds": 1, "periodic_k": 1, "r_clean_anchors": 0, "l1_target_mode": "single_replay"},
    }
    monkeypatch.setattr(runner, "load_caho_config", lambda _: cfg)
    monkeypatch.setattr(runner, "make_raven_call_fn", lambda *a, **kw: lambda _: "{}")
    monkeypatch.setattr(runner, "AppWorldServerPool", lambda **_: nullcontext(None))
    monkeypatch.setattr(runner.git_ops, "set_ephemeral_root", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "create_ref", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "worktree_at", lambda *_: nullcontext(tmp_path))
    monkeypatch.setattr(runner, "diff_changed_mutable_files", lambda *_: [])

    def evaluate_batch(*, commit_sha, items, **_):
        results = []
        for item in items:
            task = item["task_id"]
            # The best red flip is unfixable. Only an edit targeting the clean task helps.
            ok = task == "ok_1" or (task == "music_1" and not item.get("perturbation"))
            if commit_sha == "files_1" and task == "files_1":
                ok = True
            tr = trace(task, ok)
            tr.commit_sha = commit_sha
            tr.activated = True
            tr.rng_seed = item.get("rng_seed", 0)
            tr.perturbation = item.get("perturbation")
            results.append(tr)
        return results

    monkeypatch.setattr(runner, "AppWorldEvaluator", lambda **_: SimpleNamespace(evaluate_batch=evaluate_batch))
    monkeypatch.setattr(
        runner.RedTeamAuditor,
        "generate_and_attack",
        lambda *a, **kw: (
            [flip("music_1", "fmt"), flip("music_1", "sort")],
            {},
            TokenUsage(),
        ),
    )
    localized = []

    def localize(self, *, failing_trace, **_):
        task = failing_trace.task_id
        localized.append(task)
        module = "action" if task == "files_1" else "memory"
        return CounterfactualResult(task, 0, module, None, 0, 0, 1, 1, {}, "fixture")

    monkeypatch.setattr(runner.CounterfactualLocalizer, "localize", localize)
    repairer = runner.RavenCodeCausalRepairer
    monkeypatch.setattr(repairer, "_prepare_candidate_sandbox", lambda self, **kw: kw)
    monkeypatch.setattr(repairer, "_execute_prepared", lambda self, prep: prep)

    def finalize(self, prep):
        task = prep["failing_trace"].task_id
        return RepairCandidate(
            f"candidate_{task}", prep["strategy_name"], "base", task, ["benchmarks/appworld/tool.py"], "", "", True
        )

    monkeypatch.setattr(repairer, "_finalize_candidate", finalize)
    assert runner.run_caho(Path("fixture")) == 0
    state = json.loads((out / "state.json").read_text())
    summary = json.loads((out / "telemetry.jsonl").read_text().splitlines()[-1])
    assert localized == ["music_1", "files_1", "mail_1"]
    assert len(summary["selected_strategies"]) == 3
    assert [(t["target_key"], t["candidate_ids"]) for t in summary["repair_targets"]] == [
        ("adv:fmt", ["candidate_music_1"]),
        ("files_1", ["candidate_files_1"]),
        ("mail_1", ["candidate_mail_1"]),
    ]
    assert [(l["target_key"], l["stage"]) for l in summary["gate"]["l1_results"]] == [
        ("adv:fmt", "l1_target_fail"),
        ("files_1", "l1_pass"),
        ("mail_1", "l1_target_fail"),
    ]
    result_path = out / "round_01/gatekeeper/l2b/candidate_files_1/l2b_result.json"
    result = json.loads(result_path.read_bytes())
    assert result["commit_sha"] == "files_1"
    assert result["passed"] is True
    assert result["clean_loss_after"] == 0.25
    assert state["current_commit_sha"] == "files_1"
    assert state["gsme_archive"]["cells"]["runtime::action"]["focused_task_ids"] == ["files_1"]
    assert state["fragility_map"]["action"]["recent_modified_round"] == 1
    assert state["fragility_map"]["memory"]["repair_fail_count"] == 2
    assert state["failed_task_cursor"] == 2
    assert runner.CAHOState(out / "state.json", "base").repair_task_attempts == dict.fromkeys(localized, 1)


def test_round_retries_after_l1_and_l2b_rejections_and_resumes_same_parent(tmp_path, monkeypatch):
    train = tmp_path / "train.txt"
    train.write_text("healthy_1\nbroken_1\n")
    test = tmp_path / "test.txt"
    test.write_text("sealed_1\n")
    out = tmp_path / "run_w_o_forking"
    cfg = {
        "repo_root": str(tmp_path),
        "work_dir": str(tmp_path / "run"),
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
            "max_rounds": 1,
            "max_round_attempts": 2,
            "r_clean_anchors": 0,
            "recombinations_per_round": 0,
            "l1_target_mode": "single_replay",
        },
    }
    coach = tmp_path / "workshop"
    coach.mkdir()
    cfg["caho"]["coach_directory"] = str(coach)
    cfg["caho"]["optimization_goal"] = "Repair this training failure."
    monkeypatch.setattr(runner, "load_caho_config", lambda _: cfg)
    monkeypatch.setattr(runner, "make_raven_call_fn", lambda *a, **kw: lambda _: "{}")
    monkeypatch.setattr(runner, "AppWorldServerPool", lambda **_: nullcontext(None))
    monkeypatch.setattr(runner.git_ops, "set_ephemeral_root", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "create_ref", lambda *_: None)
    monkeypatch.setattr(runner.git_ops, "worktree_at", lambda *_: nullcontext(tmp_path))
    monkeypatch.setattr(runner, "diff_changed_mutable_files", lambda *_: [])

    measured = []
    cached = {}

    def evaluate_batch(*, commit_sha, out_dir, items, reuse_existing=False, **_):
        results = []
        for item in items:
            key = (commit_sha, out_dir, item["tag"])
            if reuse_existing and key in cached:
                results.append(cached[key])
                continue
            task = item["task_id"]
            seed = item.get("rng_seed", 0)
            measured.append((commit_sha, task, seed, out_dir.name))
            success = (
                task == "healthy_1"
                and commit_sha != "regression"
                or task == "broken_1"
                and commit_sha in ("regression", "repair")
                or task == "sealed_1"
                and commit_sha == "repair"
            )
            result = trace(task, success)
            result.commit_sha = commit_sha
            result.rng_seed = seed
            cached[key] = result
            results.append(result)
        return results

    monkeypatch.setattr(runner, "AppWorldEvaluator", lambda **_: SimpleNamespace(evaluate_batch=evaluate_batch))
    red_calls = []

    def attack(self, *, round_idx, round_attempt, commit_sha, passing_task_ids, out_dir, **_):
        assert passing_task_ids == ["healthy_1"]
        assert runner.CAHOState(out / "state.json", "base").current_round == 0
        red_calls.append((round_idx, round_attempt, commit_sha, out_dir.relative_to(out)))
        return [], {}, TokenUsage()

    monkeypatch.setattr(runner.RedTeamAuditor, "generate_and_attack", attack)
    repairer = runner.RavenCodeCausalRepairer
    monkeypatch.setattr(repairer, "_prepare_candidate_sandbox", lambda self, **kw: kw)
    monkeypatch.setattr(repairer, "_execute_prepared", lambda self, prep: prep)
    prepared = []

    def finalize(self, prep):
        attempt = prep["round_attempt"]
        assert self.user_requirements == "Repair this training failure."
        prepared.append(attempt)
        sha = ("ineffective", "regression", "repair")[attempt - 1]
        return RepairCandidate(
            f"fixture_{attempt}", prep["strategy_name"], "base", sha, ["benchmarks/appworld/tool.py"], "", "", True
        )

    monkeypatch.setattr(repairer, "_finalize_candidate", finalize)
    assert runner.run_caho(Path("fixture"), ablation="w/o-forking") == 0
    state = runner.CAHOState(out / "state.json", "base")
    assert state.current_round == 0
    assert state.current_commit_sha == "base"
    assert state.failed_round_attempts == 2
    checkpoint = json.loads((coach / "checkpoints/0001.json").read_bytes())
    assert checkpoint["native_state"]["current_round"] == 0
    assert checkpoint["report"]["outcome"] == "retained"
    assert checkpoint["report"]["heldout"] is None
    assert not any(task == "sealed_1" for _, task, _, _ in measured)

    cfg["caho"]["max_round_attempts"] = 3
    assert runner.run_caho(Path("fixture"), ablation="w/o-forking") == 0
    state = runner.CAHOState(out / "state.json", "base")
    assert state.current_round == 1
    assert state.failed_round_attempts == 0
    assert state.current_commit_sha == "repair"
    checkpoint = json.loads((coach / "checkpoints/0001.json").read_bytes())
    assert checkpoint["report"]["outcome"] == "accepted"
    assert checkpoint["native_state"]["current_round"] == 1
    assert prepared == [1, 2, 3]
    assert red_calls == [
        (1, 1, "base", Path("round_01/red_team")),
        (1, 2, "base", Path("round_01/attempt_02/red_team")),
        (1, 3, "base", Path("round_01/attempt_03/red_team")),
    ]
    events = [json.loads(line) for line in (out / "telemetry.jsonl").read_text().splitlines()]
    assert [(row["event"], row["round"], row["attempt"]) for row in events] == [
        ("round_attempt_rejected", 1, 1),
        ("round_attempt_rejected", 1, 2),
        ("round_summary", 1, 3),
    ]
    assert events[0]["gate"]["l1_results"][0]["stage"] == "l1_target_fail"
    assert events[1]["gate"]["l2b_results"][0]["passed"] is False
    assert events[2]["test_acc"] == 1.0
    assert sorted((task, seed) for sha, task, seed, _ in measured if sha == "base") == [
        (task, seed) for task in ("broken_1", "healthy_1") for seed in range(3)
    ]
