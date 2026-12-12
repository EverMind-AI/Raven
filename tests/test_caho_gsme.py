"""Regression tests for CAHO archive admission and cross-cell patch reuse."""

import subprocess
from pathlib import Path

import pytest

from caho.blue_team import gsme, repairer
from caho.blue_team.gatekeeper import CAHOGatekeeper
from caho.run_caho import CAHOState
from caho.types import CounterfactualResult, ExecutionTrace, GateDecision, RepairCandidate, TokenUsage
from evolver.orchestrator.archive import CellElite, GsmeArchive
from evolver.tree import git_ops

_SUBJECT = "benchmarks/appworld/agent_cli.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def _setup(repo: Path, tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setattr(git_ops, "_EPHEMERAL_ROOT", tmp_path / "worktrees", raising=False)
    git_ops.set_ephemeral_root(tmp_path / "worktrees")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "CAHO test")
    path = repo / _SUBJECT
    path.parent.mkdir(parents=True)
    path.write_text("a = 0\n" + "\n" * 12 + "b = 0\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return _git(repo, "rev-parse", "HEAD")


def test_raven_code_selects_donor_and_adapts_source(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    base = _setup(repo, tmp_path, monkeypatch)
    content = (repo / _SUBJECT).read_bytes()
    donor, _ = git_ops.commit_files_as_child(repo, base, {_SUBJECT: content.replace(b"b = 0", b"b = 1")}, "donor")
    other, _ = git_ops.commit_files_as_child(repo, base, {_SUBJECT: content.replace(b"a = 0", b"a = 9")}, "other")
    # The parent and donor edit the same line. The editor must reconcile them.
    parent, _ = git_ops.commit_files_as_child(repo, base, {_SUBJECT: content.replace(b"b = 0", b"b = 2")}, "parent")
    archive = GsmeArchive()
    archive.record_promotion(base, parent, "runtime::memory", (_SUBJECT,))
    archive.offer(
        CellElite(
            "knowledge::planning", other, other, 0.99, 1, "planning", "knowledge", focused_task_ids=("other_task",)
        )
    )
    candidate = RepairCandidate("donor", "structural", base, donor, [_SUBJECT], "donor", "change b", True)
    decision = GateDecision(
        False, None, None, "worse than parent", 0.1, 0.2, 0, 0, 1, 1, 0.1, 0.2, l2b_candidate_id="donor", gsme_score=0.8
    )
    gsme.observe_round(
        archive,
        repo_root=repo,
        ref_namespace="refs/caho/test/gsme",
        candidates=[candidate],
        decision=decision,
        round_idx=2,
        target_module="action",
        target_key="old_task",
    )
    saved = CAHOState(tmp_path / "state.json", base)
    saved.gsme_archive = archive
    saved.gsme_h0_outcomes = {"old_task": False}
    saved.save()
    restored = CAHOState(saved.path, base)
    assert restored.gsme_h0_outcomes == {"old_task": False}
    assert _git(repo, "rev-parse", f"refs/caho/test/gsme/{donor}") == donor

    cf = CounterfactualResult("new_task", 2, "memory", None, 1, 1, 1, 0, {}, "")
    trace = ExecutionTrace("old_task", "H_1", parent, False, False, 1, 1)
    other_trace = ExecutionTrace("other_task", "H_1", parent, False, False, 1, 1)
    clean = {"old_task": trace, "other_task": other_trace}
    references = gsme.collect_donor_references(
        restored.gsme_archive,
        repo_root=repo,
        parent_sha=parent,
        clean_traces=clean,
        adv_samples=[],
    )
    assert [(key, value.elite.git_commit_sha) for key, value in references.items()] == [
        ("D1", other),
        ("D2", donor),
    ]
    install_stub_editor(monkeypatch, "D2")
    [ordinary, combined] = design_recombinations(repo, tmp_path, parent, cf, trace, references)
    assert ordinary.commit_sha is None
    assert combined.recombination_of == donor
    assert combined.archive_cell == "runtime::action"
    assert _git(repo, "rev-parse", f"{combined.commit_sha}^") == parent
    assert git_ops.read_file_at(repo, combined.commit_sha, _SUBJECT) == content.replace(b"b = 0", b"b = 3")

    targets, _ = gsme.resolve_recombination_targets(
        [combined],
        references,
        parent_sha=parent,
        parent_id="H_1",
        clean_traces=clean,
        adv_samples=[],
        cf=cf,
        evaluator=None,
        out_dir=tmp_path,
    )
    assert targets[combined.candidate_id][0] is trace
    assert targets[combined.candidate_id][1].target_module == "action"
    assert targets[combined.candidate_id][1].target_step_idx == 0


def install_stub_editor(monkeypatch, donor: str):
    monkeypatch.setattr(
        repairer, "_prepare_isolated_raven_code", lambda scratch, **_: (scratch, scratch / "config.json", {})
    )
    monkeypatch.setattr(repairer, "run_l0_static_gate", lambda *_args, **_kw: (True, []))

    def edit(_self, argv, *, cwd, **_kwargs):
        directory = cwd / ".caho_context" / "gsme_donors"
        if not directory.exists():
            return (0, "", "", False)
        text = Path(argv[argv.index("--prompt-file") + 1]).read_text()
        assert "You may decline every donor" in text
        assert "Do not apply patches" in text
        selected = directory / ("D2" if (directory / "D2").exists() else "D1")
        before = (selected / "before" / _SUBJECT).read_text()
        after = (selected / "after" / _SUBJECT).read_text()
        current = (cwd / _SUBJECT).read_text()
        assert (before.splitlines()[-1], after.splitlines()[-1], current.splitlines()[-1]) == (
            "b = 0",
            "b = 1",
            "b = 2",
        )
        (cwd / _SUBJECT).write_text(current.replace("b = 2", "b = 3"))
        return 0, f"DONOR: {donor}\nSUMMARY: Adapt b\nMECHANISM: Combine both meanings", "", False

    monkeypatch.setattr(repairer.Sandbox, "run_guarded", edit)


def design_recombinations(repo, tmp_path, parent, cf, trace, references):
    editor = repairer.RavenCodeCausalRepairer(
        repo_root=repo,
        raven_code_dir=repo,
        design_model_spec={},
        k_candidates=1,
        parallel=False,
    )
    return editor.generate_candidates(
        round_idx=3,
        parent_sha=parent,
        failing_trace=trace,
        cf=cf,
        hypothesis=None,
        fragility=None,
        clean_anchor_summaries=[],
        work_tmp_dir=tmp_path / "edit",
        recombination_donors=references,
        recombinations_per_round=1,
    )


@pytest.mark.parametrize("selection", ["D99", "NONE"])
def test_unlisted_or_declined_donor_does_not_commit(tmp_path, monkeypatch, selection):
    repo = tmp_path / "repo"
    repo.mkdir()
    base = _setup(repo, tmp_path, monkeypatch)
    content = (repo / _SUBJECT).read_bytes()
    donor, _ = git_ops.commit_files_as_child(repo, base, {_SUBJECT: content.replace(b"b = 0", b"b = 1")}, "donor")
    parent, _ = git_ops.commit_files_as_child(repo, base, {_SUBJECT: content.replace(b"b = 0", b"b = 2")}, "parent")
    archive = GsmeArchive()
    archive.offer(
        CellElite("runtime::action", donor, donor, 1.0, 1, "action", "runtime", focused_task_ids=("old_task",))
    )
    cf = CounterfactualResult("new_task", 2, "memory", None, 1, 1, 1, 0, {}, "")
    trace = ExecutionTrace("old_task", "H_1", parent, False, False, 1, 1)
    references = gsme.collect_donor_references(
        archive,
        repo_root=repo,
        parent_sha=parent,
        clean_traces={"old_task": trace},
        adv_samples=[],
    )
    install_stub_editor(monkeypatch, selection)
    [_, combined] = design_recombinations(repo, tmp_path, parent, cf, trace, references)
    assert combined.commit_sha is None and not combined.l0_passed
    assert _git(repo, "status", "--short") == ""
    assert git_ops.read_file_at(repo, parent, _SUBJECT).endswith(b"b = 2\n")


def test_recombinant_uses_donor_target_and_keeps_normal_promotion_gate(tmp_path, monkeypatch):
    gate = CAHOGatekeeper(evaluator=None)
    failing_trace = ExecutionTrace("day", "H_4", "parent", False, False, 1, 1)
    donor_trace = ExecutionTrace("old_task", "H_4", "parent", False, False, 1, 1)
    cf = CounterfactualResult("day", 7, "memory", None, 1, 1, 1, 0, {}, "")
    donor_cf = CounterfactualResult("old_task", 0, "action", None, 1, 1, 1, 0, {}, "")
    c = RepairCandidate(
        "r5_gsme",
        "gsme_recombination",
        "parent",
        "child",
        [_SUBJECT],
        "reuse old patch",
        "reuse",
        True,
        recombination_of="donor",
    )
    base_good = ExecutionTrace("old_task", "H_4", "parent", False, False, 1, 1)
    new_good = ExecutionTrace("old_task", "r5_gsme", "child", False, True, 0, 0)
    new_bad = ExecutionTrace("day", "r5_gsme", "child", False, False, 1, 1)
    parent_day = ExecutionTrace("day", "H_4", "parent", False, True, 0, 0)

    def l1(**kwargs):
        assert kwargs["failing_trace"] is donor_trace
        assert kwargs["cf"] is donor_cf
        return True, {"candidate_id": c.candidate_id, "stage": "l1_pass"}, TokenUsage()

    monkeypatch.setattr(gate, "_run_l1_filter", l1)
    monkeypatch.setattr(
        gate, "_baseline_trials", lambda **_: ({"old_task": [base_good], "day": [parent_day]}, TokenUsage())
    )
    monkeypatch.setattr(
        gate,
        "_eval_clean_and_adv",
        lambda **_: (
            {"old_task": new_good, "day": new_bad},
            {"old_task": [new_good], "day": [new_bad]},
            [],
            TokenUsage(),
        ),
    )
    decision, traces, _ = gate.evaluate_and_decide(
        round_idx=5,
        candidates=[c],
        failing_trace=failing_trace,
        cf=cf,
        clean_task_ids=["old_task", "day"],
        baseline_clean_traces={"day": parent_day, "old_task": base_good},
        adv_samples=[],
        baseline_clean_loss=0.5,
        baseline_adv_loss=0,
        baseline_cost=0,
        ref_cost_h0=1,
        out_dir=tmp_path,
        l1_target_overrides={c.candidate_id: (donor_trace, donor_cf)},
        gsme_h0_outcomes={"old_task": False, "day": False},
    )
    assert decision.l1_results[0]["target_task_id"] == "old_task"
    assert decision.l2b_candidate_id == c.candidate_id
    assert decision.gsme_score == 0.5
    assert not decision.accepted and traces is None
