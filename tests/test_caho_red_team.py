"""Regression tests for red-team coverage, composition and batch admission."""

import json
from types import SimpleNamespace

from caho.red_team import auditor as red
from caho.red_team.adv_pool import AdversarialPool
from caho.red_team.operators.appworld_operators import COMBINED_OPERATOR_NAMES, IN_MANIFOLD_OPERATORS
from caho.red_team.validity_gate import _verify_bidirectional_semantics
from caho.types import Checkpoint, ExecutionTrace, ShortcutHypothesis


def _hyp(task_id, operator="stdout_warning_and_verbosity"):
    return ShortcutHypothesis(task_id, "tool_execute", "tool.py", "assumes plain stdout", task_id, operator)


def test_red_team_covers_less_tested_families_and_reserves_combinations(tmp_path, monkeypatch):
    passing = [f"family_{family}_{variant}" for family in range(9) for variant in range(1, 3)]
    prompt = []

    def suggest(messages):
        prompt.append(messages[-1]["content"])
        repeated = {"base_task_id": passing[1], "suggested_operator": "stdout_warning_and_verbosity"}
        return json.dumps({"hypotheses": [repeated] * 8})

    auditor = red.RedTeamAuditor(
        repo_root=tmp_path,
        appworld_root=tmp_path,
        evaluator=None,
        validity_gate=None,
        meta_call_fn=suggest,
    )
    auditor.family_attempts["family_0"] = 5
    monkeypatch.setattr(auditor, "_collect_harness_code_snapshot", lambda *_: "")
    monkeypatch.setattr(red, "_read_task_spec", lambda _root, task: (f"Review collection {task}", {}))
    trace = ExecutionTrace(
        passing[2],
        "H_0",
        "base",
        False,
        True,
        0,
        0,
        checkpoints=[
            Checkpoint(0, "tool_execute", {"code": "apis.spotify.show_library(token=example)"}, "snapshot"),
        ],
    )

    proposed = auditor.propose_hypotheses(
        round_idx=1,
        base_sha="base",
        commit_sha="base",
        passing_task_ids=passing,
        fragility_map={},
        passing_traces={passing[2]: trace},
    )

    assert len(proposed) == 8
    assert {red._task_family(h.base_task_id) for h in proposed} == {f"family_{i}" for i in range(1, 9)}
    assert {h.suggested_operator for h in proposed[:2]} == set(COMBINED_OPERATOR_NAMES)
    assert '"spotify.show_library"' in prompt[0] and "token=example" not in prompt[0]
    assert passing[1] in auditor._preview_tasks(passing, 1)


def test_composed_variants_use_each_surface_and_keep_equivalence_checks():
    paraphrase, output_order = [IN_MANIFOLD_OPERATORS[name] for name in COMBINED_OPERATOR_NAMES]
    options = {"task_id": "t", "base_instruction": "Count the songs.", "supervisor": {}, "params": {}}
    varied = paraphrase.apply(**options, meta_call_fn=lambda _: "How many songs are there?")
    assert varied.instruction_override == "How many songs are there?"
    assert varied.params["original_instruction"] == options["base_instruction"]
    assert varied.stdout_prefix and paraphrase.requires_semantic_judge
    preamble = output_order.apply(**options).operator_preamble
    assert "_caho_show_apps" in preamble and "_caho_reorder" in preamble
    compile(preamble, "<compound perturbation>", "exec")
    valid, _ = _verify_bidirectional_semantics(
        "original",
        "rewritten",
        lambda _: '{"a_implies_b": "false", "b_implies_a": true}',
    )
    assert valid is False


def test_valid_flips_all_reach_pool_and_duplicate_or_invalid_samples_are_skipped(tmp_path, monkeypatch):
    hypotheses = [_hyp(task) for task in ("t1", "t1", "t2", "infra", "violation", "pass", "invalid")]
    hypotheses.append(_hyp("noop", operator="instruction_paraphrase"))
    outcomes = {"t1": 0.7, "t2": 0.8, "infra": 1.0, "violation": 1.0, "pass": 0.0}
    batch = []

    def evaluate_batch(**kwargs):
        batch.extend(item["task_id"] for item in kwargs["items"])
        return [
            ExecutionTrace(
                task,
                "H_0",
                "base",
                True,
                task == "pass",
                float(task != "pass"),
                outcomes[task],
                infra_error="transport error" if task == "infra" else None,
                harness_violation="mutated worktree" if task == "violation" else None,
            )
            for task in batch
        ]

    def verify(task_id, **_):
        return task_id != "invalid", "fixture"

    auditor = red.RedTeamAuditor(
        repo_root=tmp_path,
        appworld_root=tmp_path,
        evaluator=SimpleNamespace(evaluate_batch=evaluate_batch),
        validity_gate=SimpleNamespace(verify=verify),
        meta_call_fn=lambda _: "Do work",
    )
    monkeypatch.setattr(auditor, "propose_hypotheses", lambda **_: hypotheses)
    monkeypatch.setattr(red, "_read_task_spec", lambda *_: ("Do work", {}))
    flips, stats, _ = auditor.generate_and_attack(
        round_idx=1,
        base_sha="base",
        commit_sha="base",
        harness_id="H_0",
        passing_task_ids=[h.base_task_id for h in hypotheses],
        fragility_map={},
        out_dir=tmp_path / "attack",
    )

    assert [sample.base_task_id for sample, _ in flips] == ["t2", "t1"]
    assert batch == ["t1", "t2", "infra", "violation", "pass"]
    assert stats["flipped_count"] == 2
    assert stats["rejected_validity"] == stats["infra_skipped"] == stats["integrity_skipped"] == 1
    assert stats["skipped_duplicate"] == stats["skipped_noop"] == 1

    pool_file = tmp_path / "pool.json"
    pool = AdversarialPool(pool_file)
    admitted = pool.add_many(sample for sample, _ in flips)
    assert len(admitted) == 2
    assert pool.add_many(sample for sample, _ in flips) == []
    assert [s.base_task_id for s in AdversarialPool(pool_file).samples] == ["t2", "t1"]
