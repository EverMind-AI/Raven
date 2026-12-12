import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from caho.blue_team.gatekeeper import CAHOGatekeeper
from caho.blue_team.repairer import RavenCodeCausalRepairer
from caho.blue_team.slots import rotating_family_subset, validate_slot
from caho.run_caho import load_caho_config
from caho.runtime import evaluator as runtime
from caho.types import CounterfactualResult, ExecutionTrace, RepairCandidate, TokenUsage
from evolver.activation.ledger import LEDGER_FILENAME, WORKSPACE_ENV
from evolver.tree import git_ops

_FILE = "benchmarks/appworld/agent_cli.py"
_SOURCE = "test-runtime-slot"
_PARENT = b'APPWORLD_PROMPT = "before"\n\ndef run():\n    return 1\n'


def _cf(cte, *, coupled=False):
    return CounterfactualResult(
        "t",
        3,
        "action",
        None,
        cte,
        cte,
        1.0,
        1.0 - cte,
        {},
        "",
        probed_steps=[
            {
                "step_idx": 4,
                "module_name": "tool_execute",
                "cte": cte,
                "partial_cte": cte,
                "orig_loss": 1.0,
                "intervened_loss": 1.0 - cte,
                "intervention": {"output": "changed"},
                "rationale": "separate boundary",
            }
        ],
        used_coupled_fallback=coupled,
    )


def test_runtime_slot_rejects_text_and_beacon_only(monkeypatch, tmp_path):
    monkeypatch.setattr(git_ops, "read_file_at", lambda *_: _PARENT)
    text = _PARENT.replace(b"before", b"after")
    assert validate_slot("text", None, tmp_path, "parent", {_FILE: text}, ()) is None
    beacon = b'    activation_beacon("test-runtime-slot", "execute")\n'
    observed = text.replace(b"    return 1", beacon + b"    return 1")
    observed = b"from evolver.activation.ledger import activation_beacon\n" + observed
    assert "no executable behavior change" in validate_slot(
        "runtime", _SOURCE, tmp_path, "parent", {_FILE: observed}, ()
    )
    real_change = observed.replace(b"return 1", b"return 2")
    assert validate_slot("runtime", _SOURCE, tmp_path, "parent", {_FILE: real_change}, ()) is None
    assert "changed executable code" in validate_slot("text", None, tmp_path, "parent", {_FILE: real_change}, ())
    assert "missing its activation beacon" in validate_slot(
        "runtime", _SOURCE, tmp_path, "parent", {_FILE: text.replace(b"return 1", b"return 2")}, ()
    )


def test_reserved_slots_do_not_change_candidate_budget(monkeypatch, tmp_path):
    editor = RavenCodeCausalRepairer(
        repo_root=tmp_path,
        raven_code_dir=tmp_path,
        design_model_spec={},
        parallel=False,
        k_candidates=8,
        mechanism_slots=True,
    )
    monkeypatch.setattr(editor, "_prepare_candidate_sandbox", lambda **kwargs: kwargs)
    monkeypatch.setattr(editor, "_execute_prepared", lambda prep: prep)
    monkeypatch.setattr(editor, "_finalize_candidate", lambda res: SimpleNamespace(edit_slot=None))
    cf = CounterfactualResult("t", 1, "action", None, 1, 1, 1, 0, {}, "")
    trace = ExecutionTrace("t", "H_0", "parent", False, False, 1, 1)
    candidates = editor.generate_candidates(
        round_idx=1,
        parent_sha="parent",
        failing_trace=trace,
        cf=cf,
        hypothesis=None,
        fragility=None,
        clean_anchor_summaries=[],
        work_tmp_dir=tmp_path / "edit",
    )
    assert [c.edit_slot for c in candidates] == ["text", "runtime", "alternative"] + [None] * 5


@pytest.mark.parametrize(
    ("cte", "coupled", "count"), [(0.0, False, 3), (0.5, False, 3), (1.0, True, 3), (1.0, False, 5)]
)
def test_adaptive_budget_uses_full_flip_and_independent_evidence(monkeypatch, tmp_path, cte, coupled, count):
    editor = RavenCodeCausalRepairer(
        repo_root=tmp_path,
        raven_code_dir=tmp_path,
        design_model_spec={},
        parallel=False,
        k_candidates=5,
        mechanism_slots=True,
        adaptive_slots=True,
    )
    monkeypatch.setattr(editor, "_prepare_candidate_sandbox", lambda **kwargs: kwargs)
    monkeypatch.setattr(editor, "_execute_prepared", lambda prep: prep)
    monkeypatch.setattr(editor, "_finalize_candidate", lambda res: SimpleNamespace(cf=res["cf"]))
    cf = _cf(cte, coupled=coupled)
    trace = ExecutionTrace("t", "H_0", "parent", False, False, 1, 1)
    candidates = editor.generate_candidates(
        round_idx=1,
        parent_sha="parent",
        failing_trace=trace,
        cf=cf,
        hypothesis=None,
        fragility=None,
        clean_anchor_summaries=[],
        work_tmp_dir=tmp_path / "edit",
    )
    expected = ["text", "runtime", "alternative", "runtime_alternative", "simplification"]
    assert [c.edit_slot for c in candidates] == expected[:count]
    assert candidates[1].cf is cf
    if count == 5:
        assert candidates[3].cf.target_module == "tool_execute"
        assert candidates[3].cf.target_step_idx == 4
        assert candidates[3].cf.intervention_payload == {"output": "changed"}


def test_alternate_runtime_l1_uses_same_boundary_as_editor(monkeypatch, tmp_path):
    gate = CAHOGatekeeper(evaluator=None)
    cf = _cf(1.0)
    trace = ExecutionTrace("t", "H_0", "parent", False, False, 1, 1)
    candidate = RepairCandidate(
        "alternate",
        "runtime_alternative",
        "parent",
        "child",
        [_FILE],
        "",
        "",
        True,
        edit_slot="runtime_alternative",
        activation_source=_SOURCE,
    )

    def verify(**kwargs):
        assert kwargs["cf"].target_module == "tool_execute"
        assert kwargs["cf"].target_step_idx == 4
        assert kwargs["cand"].activation_source == _SOURCE
        return False, {"candidate_id": "alternate", "stage": "l1_target_fail"}, TokenUsage()

    monkeypatch.setattr(gate, "_run_l1_filter", verify)
    decision, _, _ = gate.evaluate_and_decide(
        round_idx=1,
        candidates=[candidate],
        failing_trace=trace,
        cf=cf,
        clean_task_ids=["t"],
        baseline_clean_traces={"t": trace},
        adv_samples=[],
        baseline_clean_loss=1,
        baseline_adv_loss=0,
        baseline_cost=1,
        ref_cost_h0=1,
        out_dir=tmp_path,
    )
    assert decision.l1_results[0]["target_step_idx"] == 4


def test_simplification_requires_reducing_content(monkeypatch, tmp_path):
    monkeypatch.setattr(git_ops, "read_file_at", lambda *_: _PARENT)
    assert validate_slot("simplification", None, tmp_path, "parent", {_FILE: _PARENT + b"\n"}, ())
    assert (
        validate_slot("simplification", None, tmp_path, "parent", {_FILE: _PARENT.replace(b"before", b"")}, ()) is None
    )


def test_glm_adaptive_profile_preserves_subject_and_gates():
    directory = Path(__file__).resolve().parents[1] / "caho" / "configs"
    original = load_caho_config(directory / "appworld_glm53.yaml")
    adaptive = load_caho_config(directory / "appworld_glm53_adaptive_slots.yaml")
    assert adaptive["base_sha"] == original["base_sha"]
    assert adaptive["meta_model"] == original["meta_model"]
    assert adaptive["caho"] == original["caho"]
    assert adaptive["work_dir"] != original["work_dir"]
    assert adaptive["subject"]["base_port"] != original["subject"]["base_port"]
    assert adaptive["editor"]["adaptive_slots"] and adaptive["editor"]["k_candidates"] == 5


@pytest.mark.parametrize("activated", [False, True])
def test_l1_requires_runtime_activation_even_when_target_passes(tmp_path, activated):
    success = ExecutionTrace("t", "H_1", "child", False, True, 0, 0, activated=activated)

    def evaluate_batch(**kwargs):
        assert kwargs["items"][0]["activation_source"] == _SOURCE
        return [success]

    gate = CAHOGatekeeper(evaluator=SimpleNamespace(evaluate_batch=evaluate_batch))
    candidate = RepairCandidate(
        "candidate",
        "capability",
        "parent",
        "child",
        [_FILE],
        "",
        "",
        True,
        activation_source=_SOURCE,
    )
    original = ExecutionTrace("t", "H_0", "parent", False, False, 1, 1)
    cf = CounterfactualResult("t", 1, "action", None, 1, 1, 1, 0, {}, "")
    passed, evidence, _ = gate._run_l1_filter(
        cand=candidate,
        failing_trace=original,
        cf=cf,
        clean_anchors=[],
        out_dir=tmp_path,
    )
    assert passed is activated
    assert evidence["target_activated"] is activated
    assert evidence["stage"] == ("l1_pass" if activated else "l1_runtime_not_activated")


def test_evaluator_saves_beacon_and_matches_cache(tmp_path, monkeypatch):
    @contextmanager
    def lease():
        yield "http://127.0.0.1:1"

    pool = SimpleNamespace(appworld_root=tmp_path, lease=lease)
    evaluator = runtime.AppWorldEvaluator(
        repo_root=tmp_path,
        subject_config_path=tmp_path / "local.json",
        workspace_root=tmp_path / "ws",
        server_pool=pool,
    )
    original = ExecutionTrace("t", "H_1", "child", False, True, 0, 0)
    out = tmp_path / "test.json"

    def fake_runner(argv, *, env, **_):
        root = Path(env[WORKSPACE_ENV])
        (root / LEDGER_FILENAME).write_text(json.dumps({"kind": "beacon", "source": _SOURCE}) + "\n")
        runtime._write_trace(out, original)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runtime.subprocess, "run", fake_runner)
    trace = evaluator._run_one_in_worktree(
        worktree=tmp_path,
        commit_sha="child",
        harness_id="H_1",
        task_id="t",
        out_path=out,
        activation_source=_SOURCE,
    )
    assert trace.activated is True
    cached = ExecutionTrace.from_dict(json.loads(out.read_text()))
    assert runtime._cache_matches(cached, commit_sha="child", item={"task_id": "t", "activation_source": _SOURCE})
    assert not runtime._cache_matches(
        cached,
        commit_sha="child",
        item={"task_id": "t", "activation_source": "different-beacon"},
    )


def test_screen_rotates_sibling_variants_without_losing_family_coverage():
    ids = [f"{key}_{n}" for key in "abc" for n in (1, 2, 3)]
    rounds = [rotating_family_subset(ids, 3, round_idx) for round_idx in (1, 2, 3)]
    assert all({item.split("_")[0] for item in one_round} == {"a", "b", "c"} for one_round in rounds)
    assert set().union(*map(set, rounds)) == set(ids)
