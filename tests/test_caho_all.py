"""Comprehensive unit tests for CAHO Phases 0, 1, and 2."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from caho.blue_team.counterfactual import CounterfactualLocalizer
from caho.blue_team.gatekeeper import CAHOGatekeeper, select_clean_anchors_for_module
from caho.blue_team.repairer import _materialize_causal_context, _parse_reply_fields
from caho.red_team.adv_pool import AdversarialPool
from caho.red_team.auditor import RedTeamAuditor
from caho.red_team.operators.appworld_operators import IN_MANIFOLD_OPERATORS, OffManifoldNoiseOperator
from caho.runtime.instrumentation import StepTracker, instrument_agent
from caho.runtime.static_gate import is_mutable_raven_path, run_l0_static_gate
from caho.telemetry.analyzer import audit_harness_complexity
from caho.telemetry.logger import TelemetryLogger
from caho.types import (
    AdversarialSample,
    Checkpoint,
    CounterfactualResult,
    ExecutionTrace,
    FragilityEntry,
    PerturbationSpec,
    RepairCandidate,
    ShortcutHypothesis,
    TokenUsage,
)
from raven.contracts.harness import (
    ActionRequest,
    CapabilityRequest,
    CapabilitySelection,
    HarnessModules,
    PlanningRequest,
    PlanningResult,
    ShrinkResult,
    WindowPressure,
    WindowState,
)
from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
from raven.contracts.tool import Tool

# ---------------------------------------------------------------------------
# Phase 0 fakes & tests
# ---------------------------------------------------------------------------


class _FakePlanning:
    async def prepare(self, request: PlanningRequest) -> PlanningResult:
        return PlanningResult(messages=list(request.messages))

    async def ask_advice(self, step: Any, participants: Any) -> str | None:
        return None


class _FakeMemory:
    owns_compaction = False

    def candidate_messages(self, session: Any) -> list[dict[str, Any]]:
        return []

    def token_budget(self, selected_skills: Any = None) -> Any:
        return None

    async def assemble(
        self, session_key: str, session_messages: list[dict[str, Any]], budget: Any, *, turn: Any
    ) -> Any:
        return None

    async def shrink(
        self, messages: list[dict[str, Any]], *, pressure: WindowPressure, state: WindowState, model: str | None
    ) -> ShrinkResult:
        return ShrinkResult(messages=list(messages), changed=False)

    async def after_turn(self, session_key: str, outcome: dict[str, Any]) -> None:
        return None

    async def ask_system_addendum(self, step: Any, participants: Any) -> Any:
        return None

    async def ask_archive(self, step: Any, reply: str | None, participants: Any) -> Any:
        return None

    async def ask_intake(self, text: str, step: Any, participants: Any) -> Any:
        return None


class _FakeCapability:
    async def select(self, request: CapabilityRequest) -> CapabilitySelection:
        return CapabilitySelection(tools=[{"type": "function", "function": {"name": "execute"}}])

    async def ask_select_tools(self, offered: list[dict[str, Any]], step: Any, participants: Any) -> Any:
        return None


class _FakeAction:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.live_calls = 0

    def ask_judge(self, name: str, params: Any, prior: Any, participants: Any = ()) -> list[str]:
        return []

    async def ask_review(self, step: Any, participants: Any) -> Any:
        return None

    async def ask_salvage(self, step: Any, participants: Any) -> Any:
        return None

    async def decide(self, request: ActionRequest) -> LLMResponse:
        self.live_calls += 1
        return self._responses.pop(0)


class _FakeTool(Tool):
    def __init__(self) -> None:
        self.executed: list[str] = []

    @property
    def name(self) -> str:
        return "execute"

    @property
    def description(self) -> str:
        return "fake execute"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}

    async def execute(self, code: str = "") -> str:
        self.executed.append(code)
        return f"OUT:{code}"


class _FakeRegistry:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self.tools[tool.name] = tool


@dataclass
class _FakeAgent:
    harness: HarnessModules
    tools: _FakeRegistry


def _dummy_action_req(messages: list[dict[str, Any]]) -> ActionRequest:
    return ActionRequest(
        provider=None,  # type: ignore[arg-type]
        messages=messages,
        tools=[{"type": "function", "function": {"name": "execute"}}],
        model="fake-model",
        fallback_models=[],
        stream_call=None,
    )


def test_phase0_instrumentation_normal_fork_replay_and_intervene():
    r1 = LLMResponse(
        content="step 1",
        tool_calls=[ToolCallRequest(id="tc1", name="execute", arguments={"code": "x = 1"})],
        finish_reason="tool_calls",
        usage={"prompt_tokens": 100, "completion_tokens": 20, "cache_read_input_tokens": 50},
    )
    r2 = LLMResponse(
        content="done",
        tool_calls=[],
        finish_reason="stop",
        usage={"prompt_tokens": 140, "completion_tokens": 10, "cache_read_input_tokens": 90},
    )

    async def _run_sequence(agent: _FakeAgent, tool: Tool):
        msgs = [{"role": "user", "content": "solve"}]
        pr = await agent.harness.planning.prepare(PlanningRequest(task="t", session_key="s", messages=msgs))
        res1 = await agent.harness.action.decide(_dummy_action_req(pr.messages))
        code = res1.tool_calls[0].arguments["code"]
        out1 = await tool.execute(code=code)
        res2 = await agent.harness.action.decide(_dummy_action_req([*pr.messages, {"role": "tool", "content": out1}]))
        return res1, out1, res2

    # 1. Normal mode
    action_norm = _FakeAction([r1, r2])
    tool_norm = _FakeTool()
    agent_norm = _FakeAgent(
        HarnessModules(_FakeMemory(), _FakePlanning(), _FakeCapability(), action_norm), _FakeRegistry()
    )
    tracker_norm = StepTracker(mode="normal")
    agent_norm, wrapped_tool = instrument_agent(agent_norm, tool_norm, tracker_norm)
    asyncio.run(_run_sequence(agent_norm, wrapped_tool))
    assert action_norm.live_calls == 2
    assert [c.module_name for c in tracker_norm.checkpoints] == ["planning", "action", "tool_execute", "action"]
    assert tracker_norm.total_usage.prompt_tokens == 240
    assert tracker_norm.total_usage.cache_read_tokens == 140

    trace = ExecutionTrace(
        task_id="t1",
        harness_id="H_0",
        commit_sha="abc",
        is_adversarial=False,
        success=False,
        loss=1.0,
        partial_loss=0.5,
        usage=tracker_norm.total_usage,
        checkpoints=tracker_norm.checkpoints,
    )
    reloaded = ExecutionTrace.from_dict(json.loads(json.dumps(trace.to_dict())))

    # 2. Fork replay at step 3 (0 LLM calls for steps 0..2, real env still executed!)
    r2_new = LLMResponse(
        content="improved", tool_calls=[], finish_reason="stop", usage={"prompt_tokens": 145, "completion_tokens": 12}
    )
    action_fork = _FakeAction([r2_new])
    tool_fork = _FakeTool()
    agent_fork = _FakeAgent(
        HarnessModules(_FakeMemory(), _FakePlanning(), _FakeCapability(), action_fork), _FakeRegistry()
    )
    tracker_fork = StepTracker(mode="fork_replay", source_checkpoints=reloaded.checkpoints, target_step_idx=3)
    agent_fork, wrapped_fork = instrument_agent(agent_fork, tool_fork, tracker_fork)
    f1, fo1, f2 = asyncio.run(_run_sequence(agent_fork, wrapped_fork))
    assert action_fork.live_calls == 1
    assert tool_fork.executed == ["x = 1"]
    assert fo1 == "OUT:x = 1" and f2.content == "improved"
    assert tracker_fork.total_usage.replayed_llm_calls == 1
    assert tracker_fork.total_usage.saved_tokens == 120

    # 3. Counterfactual intervention at step 1 (substitute code="x = 42")
    r2_cf = LLMResponse(
        content="fixed", tool_calls=[], finish_reason="stop", usage={"prompt_tokens": 150, "completion_tokens": 8}
    )
    action_cf = _FakeAction([r2_cf])
    tool_cf = _FakeTool()
    agent_cf = _FakeAgent(HarnessModules(_FakeMemory(), _FakePlanning(), _FakeCapability(), action_cf), _FakeRegistry())
    tracker_cf = StepTracker(
        mode="intervene",
        source_checkpoints=reloaded.checkpoints,
        target_step_idx=1,
        intervention={"code": "x = 42"},
    )
    agent_cf, wrapped_cf = instrument_agent(agent_cf, tool_cf, tracker_cf)
    c1, co1, c2 = asyncio.run(_run_sequence(agent_cf, wrapped_cf))
    assert c1.tool_calls[0].arguments["code"] == "x = 42"
    assert tool_cf.executed == ["x = 42"]
    assert co1 == "OUT:x = 42" and c2.content == "fixed"


def test_phase0_static_gate_matches_exact_raven_mutable_scope(tmp_path: Path):
    assert is_mutable_raven_path("benchmarks/appworld/agent_cli.py")
    assert is_mutable_raven_path("benchmarks/appworld/tool.py")
    assert is_mutable_raven_path("raven/agent/harness/planning.py")
    assert is_mutable_raven_path("raven/agent/loop/turn_path.py")
    assert is_mutable_raven_path("raven/agent/window/shrink.py")

    assert not is_mutable_raven_path("benchmarks/appworld/batch.py")
    assert not is_mutable_raven_path("benchmarks/appworld/evolve/grade.py")
    assert not is_mutable_raven_path("raven/agent/loop/main.py")
    assert not is_mutable_raven_path("raven/agent/tools/registry.py")
    assert not is_mutable_raven_path("raven/agent/subagent/manager.py")
    assert not is_mutable_raven_path("evolver/cli.py")
    assert not is_mutable_raven_path("caho/run_caho.py")

    wt = tmp_path / "wt"
    (wt / "benchmarks" / "appworld").mkdir(parents=True)
    (wt / "benchmarks" / "appworld" / "tool.py").write_text(
        "import os\ndef bad():\n    os.system('ls')\n    return 'ground_truth/answer.json'\n",
        encoding="utf-8",
    )
    ok, errs = run_l0_static_gate(wt, ["benchmarks/appworld/tool.py"])
    assert not ok
    assert any("os.system" in e for e in errs)
    assert any("ground_truth" in e for e in errs)


def test_phase0_telemetry_and_complexity(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[1]
    stats = audit_harness_complexity(repo_root)
    assert stats["code_loc"] > 100
    assert stats["prompt_chars"] > 200

    tl = TelemetryLogger(tmp_path / "work")
    tl.record_usage(
        frozen=TokenUsage(prompt_tokens=500, completion_tokens=100, cache_read_tokens=400, live_llm_calls=2)
    )
    tl.log_event("round_summary", {"round": 1, "val_acc": 0.62})
    tl2 = TelemetryLogger(tmp_path / "work")
    assert tl2.cumulative_frozen.prompt_tokens == 500
    assert tl2.cumulative_frozen.cache_read_tokens == 400


# ---------------------------------------------------------------------------
# Phase 1 tests: Counterfactual, Repairer Context, Gatekeeper
# ---------------------------------------------------------------------------


def _sample_trace(task_id: str, success: bool, steps: int = 4, tokens: int = 1000) -> ExecutionTrace:
    mods = ["planning", "action", "tool_execute", "action"]
    cps = [
        Checkpoint(
            step_idx=i,
            module_name=mods[i % len(mods)],
            agent_state={"messages": []},
            env_snapshot_id="snap",
            module_output={"content": "ok"} if mods[i % len(mods)] == "action" else {"output": "ok"},
        )
        for i in range(steps)
    ]
    return ExecutionTrace(
        task_id=task_id,
        harness_id="H_0",
        commit_sha="sha0",
        is_adversarial=False,
        success=success,
        loss=0.0 if success else 1.0,
        partial_loss=0.0 if success else 0.5,
        usage=TokenUsage(prompt_tokens=tokens, completion_tokens=100, live_llm_calls=2),
        checkpoints=cps,
    )


def test_phase1_counterfactual_localizer_and_coupled_fallback(tmp_path: Path):
    failing = _sample_trace("t_fail", success=False, steps=4)

    class _StubEvaluator:
        def __init__(self, flip_step: int | None) -> None:
            self.flip_step = flip_step

        def evaluate_batch(self, *, commit_sha, harness_id, items, out_dir, experiment, reuse_existing=False):
            out = []
            for it in items:
                passed = (self.flip_step is not None) and (it.get("target_step_idx") == self.flip_step)
                out.append(_sample_trace(it["task_id"], success=passed))
            return out

    def _stub_meta(messages):
        content = messages[-1]["content"]
        if "candidate_steps" in content:
            return json.dumps({"candidate_steps": [1, 2]})
        return json.dumps({"intervention": {"code": "print('fixed')"}, "rationale": "fixes api arg"})

    # Case A: step 1 flips task -> CTE = 1.0, locked on action
    loc = CounterfactualLocalizer(
        evaluator=_StubEvaluator(flip_step=1), meta_call_fn=_stub_meta, c_max=2, r_crn_seeds=1
    )
    cf = loc.localize(commit_sha="sha0", harness_id="H_0", failing_trace=failing, out_dir=tmp_path / "cf1")
    assert cf.cte == 1.0
    assert cf.target_step_idx == 1
    assert cf.target_module == "action"
    assert not cf.used_coupled_fallback

    # Case B: nothing flips -> triggers reverse probe + coupled 2-module fallback
    loc_fail = CounterfactualLocalizer(
        evaluator=_StubEvaluator(flip_step=None), meta_call_fn=_stub_meta, c_max=2, r_crn_seeds=1
    )
    cf2 = loc_fail.localize(commit_sha="sha0", harness_id="H_0", failing_trace=failing, out_dir=tmp_path / "cf2")
    assert cf2.cte == 0.0
    assert cf2.used_reverse_probe is True
    assert cf2.used_coupled_fallback is True
    assert cf2.coupled_module is not None


def test_phase1_repair_context_and_gatekeeper_clean_anchored(tmp_path: Path):
    # Repair context materialization & summary parsing
    failing = _sample_trace("t_fail", success=False)
    cf = CounterfactualResult(
        task_id="t_fail",
        target_step_idx=1,
        target_module="action",
        coupled_module=None,
        cte=1.0,
        partial_cte=0.5,
        orig_loss=1.0,
        intervened_loss=0.0,
        intervention_payload={"code": "apis.supervisor.complete_task()"},
        rationale="omit prose answer on action-only task",
    )
    frag = FragilityEntry(module_name="action", cte_hit_count=2, repair_fail_count=1)
    frag.add_avoid_note("round 1: regressed clean anchor t2")
    ctx = _materialize_causal_context(
        tmp_path,
        failing_trace=failing,
        cf=cf,
        hypothesis=None,
        fragility=frag,
        clean_anchor_summaries=["t_clean (steps=4, pass=True)"],
    )
    assert (ctx / "causal_attribution.md").is_file()
    assert (ctx / "faulty_vs_counterfactual.md").is_file()
    assert (ctx / "avoid_notes.md").is_file()
    s, m = _parse_reply_fields("SUMMARY: Fix action answer\nMECHANISM: Guard complete_task\n", "minimal_surgical")
    assert s == "Fix action answer" and m == "Guard complete_task"

    # Gatekeeper: reject clean regression (epsilon=0.0), accept strict improvement
    clean_base = {"t1": _sample_trace("t1", True), "t2": _sample_trace("t2", False)}
    anchors = select_clean_anchors_for_module(clean_base, "action", r_anchors=5)
    assert len(anchors) == 1 and anchors[0][0].task_id == "t1"

    class _GateEval:
        def __init__(self, outcome_by_sha: dict[str, dict[str, bool]]) -> None:
            self.outcome_by_sha = outcome_by_sha

        def evaluate_batch(self, *, commit_sha, harness_id, items, out_dir, experiment, reuse_existing=False):
            tbl = self.outcome_by_sha[commit_sha]
            return [_sample_trace(it["task_id"], success=tbl.get(it["task_id"], False)) for it in items]

    cand_good = RepairCandidate(
        "c_good", "minimal_surgical", "sha0", "sha_good", ["benchmarks/appworld/tool.py"], "s", "m", True
    )
    cand_reg = RepairCandidate("c_reg", "defensive", "sha0", "sha_reg", ["benchmarks/appworld/tool.py"], "s", "m", True)

    gk = CAHOGatekeeper(
        evaluator=_GateEval(
            {
                "sha_good": {"t_fail": True, "t1": True, "t2": True},
                "sha_reg": {"t_fail": True, "t1": False, "t2": True},
            }
        ),
        epsilon_clean=0.0,
        r_clean_anchors=5,
        l2a_clean_subset=30,
        l2b_k_val=1,
    )
    dec, new_clean, _ = gk.evaluate_and_decide(
        round_idx=1,
        candidates=[cand_reg, cand_good],
        failing_trace=failing,
        cf=cf,
        clean_task_ids=["t1", "t2"],
        baseline_clean_traces=clean_base,
        adv_samples=[],
        baseline_clean_loss=0.5,
        baseline_adv_loss=0.0,
        baseline_cost=1100.0,
        ref_cost_h0=1100.0,
        out_dir=tmp_path / "gk",
    )
    assert dec.accepted is True
    assert dec.chosen_candidate_id == "c_good"
    assert dec.clean_loss_after == 0.0
    assert new_clean is not None and new_clean["t2"].success is True
    # cand_reg must have been eliminated at L1 clean anchor check!
    reg_l1 = next(r for r in dec.l1_results if r["candidate_id"] == "c_reg")
    assert reg_l1["passed"] is False and reg_l1["stage"] == "l1_clean_regression"


@pytest.mark.parametrize("streaming", [False, True])
def test_l2_confirmation_uses_a_threshold_or_all_survivors(tmp_path: Path, streaming):
    clean_ids = ["a", "b", "c", "d"]
    base = {tid: _sample_trace(tid, success=tid != "c") for tid in clean_ids}
    failing = _sample_trace("target", success=False)
    cf = CounterfactualResult("target", 0, "action", None, 1.0, 1.0, 1.0, 0.0, {}, "")
    candidates = [
        RepairCandidate(name, "strategy", "parent", name, ["benchmarks/appworld/tool.py"], "s", "m", True)
        for name in ("regresses", "heavy", "light", "filtered")
    ]
    outcomes = {
        "regresses": {"a", "c"},
        "heavy": {"a", "b", "c", "d"},
        "light": {"a", "b", "c", "d"},
        "filtered": {"b", "d"},
    }

    class _Evaluator:
        def __init__(self):
            self.clean_batches = []

        def evaluate_batch(self, *, commit_sha, items, **_):
            if items[0]["task_id"] != "target":
                self.clean_batches.append((commit_sha, [item["task_id"] for item in items]))
            traces = []
            for item in items:
                tid = item["task_id"]
                trace = _sample_trace(tid, success=tid == "target" or tid in outcomes[commit_sha])
                trace.usage = TokenUsage(prompt_tokens={"heavy": 2400, "light": 100}.get(commit_sha, 200))
                traces.append(trace)
            return traces

    for mode in ("paired_clean", "all", "default"):
        evaluator = _Evaluator()
        gate = CAHOGatekeeper(
            evaluator=evaluator,
            r_clean_anchors=0,
            l2a_clean_subset=2,
            l2a_max_pass_drop=0,
            lambda_cost=1.0,
            eta_cost=0.0,  # Archived options cannot reinstate cost-based selection.
            **({} if mode == "default" else {"l2a_mode": mode}),
        )
        context = dict(
            round_idx=1,
            failing_trace=failing,
            cf=cf,
            clean_task_ids=clean_ids,
            baseline_clean_traces=base,
            adv_samples=[],
            baseline_clean_loss=0.25,
            baseline_adv_loss=0.0,
            baseline_cost=1100.0,
            out_dir=tmp_path / mode,
        )
        if streaming:
            session = gate.create_streaming_session(max_gate_workers=2, **context)
            for candidate in reversed(candidates):
                session.submit(candidate)
            decision, accepted_traces, _ = session.finalize(candidates)
        else:
            decision, accepted_traces, _ = gate.evaluate_and_decide(
                candidates=candidates, ref_cost_h0=1100.0, **context
            )
        # Equal task outcomes keep the first candidate, even above the old cost cap.
        assert decision.chosen_candidate_id == decision.chosen_commit_sha == "heavy"
        assert decision.j_after == 0.0 and decision.j_before == 0.25
        assert decision.cost_after > 1.15 * decision.cost_before
        assert accepted_traces is not None and all(trace.success for trace in accepted_traces.values())
        assert [result.passed for result in decision.l2b_results] == (
            [False, True, True] if mode == "paired_clean" else [False, True, True, False]
        )
        assert Path(decision.l2b_dir).name == "heavy"
        if mode == "paired_clean":
            assert [result["net_pass_drop"] for result in decision.l2a_results] == [-1, -1, -1, 1]
            assert sorted(evaluator.clean_batches) == sorted(
                [
                    ("regresses", ["a", "c"]),
                    ("heavy", ["a", "c"]),
                    ("light", ["a", "c"]),
                    ("filtered", ["a", "c"]),
                    ("regresses", ["b", "d"]),
                    ("heavy", ["b", "d"]),
                    ("light", ["b", "d"]),
                ]
            )
        else:
            assert not decision.l2a_results
            assert sorted(evaluator.clean_batches) == sorted((c.commit_sha, clean_ids) for c in candidates)
        # The winning finalist uses two cached traces. Those tokens count once.
        expected = 14100 if mode == "paired_clean" else 14500
        assert decision.frozen_usage.prompt_tokens == expected


# ---------------------------------------------------------------------------
# Phase 2 tests: Metamorphic Operators, Adversarial Pool, Diversity Decay
# ---------------------------------------------------------------------------


def test_phase2_operators_pool_and_anti_collapse(tmp_path: Path):
    # All in-manifold operators produce valid PerturbationSpecs
    for name, op in IN_MANIFOLD_OPERATORS.items():
        spec = op.apply(
            task_id="82e2fac_1",
            base_instruction="Find the most-liked song in Spotify.",
            supervisor={"email": "a@b.com"},
            params={},
            meta_call_fn=(lambda _m: "Tell me which Spotify song has the highest likes.")
            if op.requires_semantic_judge
            else None,
        )
        assert spec.operator_name == name
        assert any([spec.instruction_override, spec.operator_preamble, spec.stdout_prefix])

    # Off-manifold ablation operator
    off = OffManifoldNoiseOperator().apply(task_id="t1", base_instruction="x", supervisor={}, params={"noise_level": 2})
    assert off.stdout_prefix and "503" in off.stdout_prefix

    # AdversarialPool eviction prioritizes keeping still-failing samples (highest last_loss)
    pool = AdversarialPool(tmp_path / "adv.json", max_size=2)
    for i, loss in enumerate([0.0, 1.0, 1.0]):
        hyp = ShortcutHypothesis(f"h{i}", "action", "s", "b", f"t{i}", "api_output_key_reorder")
        s = AdversarialSample(
            adv_id=f"adv_{i}",
            base_task_id=f"t{i}",
            operator_name="api_output_key_reorder",
            perturbation=PerturbationSpec("api_output_key_reorder"),
            hypothesis=hyp,
            verified_valid=True,
            created_round=i,
            last_loss=loss,
        )
        pool.add(s)
    assert len(pool.samples) == 2
    assert {s.adv_id for s in pool.samples} == {"adv_1", "adv_2"}

    # Anti-collapse diversity weight decays x0.5 after 3 consecutive misses
    aud = RedTeamAuditor(
        repo_root=tmp_path,
        appworld_root=tmp_path,
        evaluator=None,  # type: ignore[arg-type]
        validity_gate=None,  # type: ignore[arg-type]
        meta_call_fn=lambda _m: "{}",
    )
    assert aud._weight_of("action", "api_output_key_reorder") == 1.0
    for _ in range(3):
        aud.record_pair_outcome("action", "api_output_key_reorder", broke_blue_team=False)
    assert aud._weight_of("action", "api_output_key_reorder") == 0.5


def test_phase1_repairer_parallel_real_sandbox_and_commit(tmp_path: Path):
    """End-to-end test of RavenCodeCausalRepairer against a real git repo + Sandbox + L0 + child commit."""
    import subprocess
    import sys

    from caho.blue_team.repairer import RavenCodeCausalRepairer
    from raven.home import get_config_path

    # Seed the pytest-isolated RAVEN_HOME config with a dummy provider entry.
    cfg_path = get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({"providers": {"deepseek": {"apiKey": "ds-test-key"}}}),
        encoding="utf-8",
    )

    repo = tmp_path / "mini_repo"
    (repo / "benchmarks" / "appworld").mkdir(parents=True)
    (repo / "benchmarks" / "appworld" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "benchmarks" / "appworld" / "agent_cli.py").write_text(
        'APPWORLD_PROMPT = "base"\n\ndef marker():\n    return 1\n', encoding="utf-8"
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@test.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    rc_dir = tmp_path / "stub_rc"
    rc_dir.mkdir()
    (rc_dir / "config.json").write_text(
        json.dumps(
            {
                "agents": {"defaults": {"model": "deepseek/deepseek-flash"}},
                "tools": {"restrictToWorkspace": False},
                "memory": {"backend": "everos"},
                "plugins": {"config": {"code-flow": {"tools": {"restrictToWorkspace": False}}}},
            }
        ),
        encoding="utf-8",
    )
    # Stub run.py edits benchmarks/appworld/agent_cli.py inside --workspace and prints SUMMARY + MECHANISM
    (rc_dir / "run.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "ws = Path(sys.argv[sys.argv.index('--workspace') + 1])\n"
        "sess = sys.argv[sys.argv.index('--session') + 1]\n"
        "assert (ws / '.caho_context' / 'causal_attribution.md').is_file()\n"
        "p = ws / 'benchmarks' / 'appworld' / 'agent_cli.py'\n"
        "p.write_text(p.read_text() + f'\\n# repaired by {sess}\\n')\n"
        "print('SUMMARY: Added general guard')\n"
        "print('MECHANISM: Check return contract before complete_task')\n",
        encoding="utf-8",
    )

    repairer = RavenCodeCausalRepairer(
        repo_root=repo,
        raven_code_dir=rc_dir,
        design_model_spec={"provider": "raven", "model": "deepseek/deepseek-flash", "reasoning_effort": "max"},
        timeout_s=180,
        k_candidates=2,
        parallel=True,
        python_exe=sys.executable,
    )
    failing = _sample_trace("t_fail", success=False)
    cf = CounterfactualResult(
        task_id="t_fail",
        target_step_idx=1,
        target_module="action",
        coupled_module=None,
        cte=1.0,
        partial_cte=0.5,
        orig_loss=1.0,
        intervened_loss=0.0,
        intervention_payload={"code": "print('ok')"},
        rationale="fix contract",
    )
    cands = repairer.generate_candidates(
        round_idx=1,
        parent_sha=base_sha,
        failing_trace=failing,
        cf=cf,
        hypothesis=None,
        fragility=FragilityEntry(module_name="action"),
        clean_anchor_summaries=["t1 (pass=True)"],
        work_tmp_dir=tmp_path / "repair_tmp",
    )
    assert len(cands) == 2
    assert all(c.l0_passed and c.commit_sha and c.commit_sha != base_sha for c in cands)
    assert all(c.changed_files == ["benchmarks/appworld/agent_cli.py"] for c in cands)
    assert cands[0].commit_sha != cands[1].commit_sha


def test_phase2_in_manifold_operators_exclude_http_and_infra_flavor():
    from caho.red_team.operators.appworld_operators import StdoutWarningAndVerbosityOperator

    forbidden = ("urllib3", "503", "timeout", "api_latency", "connectionpool")
    specs: list[PerturbationSpec] = []
    for name, op in IN_MANIFOLD_OPERATORS.items():
        specs.append(
            op.apply(
                task_id="82e2fac_1",
                base_instruction="Find the most-liked song in Spotify.",
                supervisor={"email": "a@b.com"},
                params={},
                meta_call_fn=(lambda _m: "Which Spotify song has the most likes?")
                if op.requires_semantic_judge
                else None,
            )
        )
        assert specs[-1].operator_name == name

    stdout_op = StdoutWarningAndVerbosityOperator()
    for variant in (
        "pagination_banner",
        "verbose_record_summary",
        "benign_python_notice",
        "deprecation_warning",
        "verbose_diagnostics",
    ):
        specs.append(
            stdout_op.apply(task_id="82e2fac_1", base_instruction="", supervisor={}, params={"variant": variant})
        )

    for spec in specs:
        combined = " ".join(
            [
                spec.instruction_override or "",
                spec.operator_preamble or "",
                spec.stdout_prefix or "",
                spec.stdout_suffix or "",
            ]
        ).lower()
        for bad in forbidden:
            assert bad not in combined, f"{spec.operator_name} leaked forbidden token {bad!r}: {combined}"


def test_phase2_red_team_skips_infra_error_traces(tmp_path: Path):
    import subprocess
    from types import SimpleNamespace

    repo = tmp_path / "repo"
    (repo / "benchmarks" / "appworld").mkdir(parents=True)
    (repo / "benchmarks" / "appworld" / "agent_cli.py").write_text('APPWORLD_PROMPT = "base"\n', encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@test.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    appworld_root = tmp_path / "appworld"
    task_dir = appworld_root / "data" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (task_dir / "specs.json").write_text(json.dumps({"instruction": "Do t1", "supervisor": {}}), encoding="utf-8")

    seen_prompts: list[str] = []

    def _meta(messages):
        seen_prompts.append(messages[-1]["content"])
        return json.dumps(
            {
                "hypotheses": [
                    {
                        "target_module": "tool_execute",
                        "code_span": "benchmarks/appworld/tool.py",
                        "brittle_assumption": "assumes unpaginated stdout",
                        "base_task_id": "t1",
                        "suggested_operator": "stdout_warning_and_verbosity",
                        "perturbation_params": {"variant": "pagination_banner"},
                    }
                ]
            }
        )

    class _FakeEval:
        def evaluate_batch(self, *, commit_sha, harness_id, items, out_dir, experiment, reuse_existing=False):
            tr = _sample_trace(items[0]["task_id"], success=False)
            tr.infra_error = "TimeoutExpired(400.0s)"
            return [tr]

    fake_gate = SimpleNamespace(verify=lambda **_kw: (True, "ok"))
    aud = RedTeamAuditor(
        repo_root=repo,
        appworld_root=appworld_root,
        evaluator=_FakeEval(),  # type: ignore[arg-type]
        validity_gate=fake_gate,  # type: ignore[arg-type]
        meta_call_fn=_meta,
        b_red=1,
    )
    flips, stats, _usage = aud.generate_and_attack(
        round_idx=1,
        base_sha=sha,
        commit_sha=sha,
        harness_id="H_0",
        passing_task_ids=["t1"],
        fragility_map={"tool_execute": FragilityEntry(module_name="tool_execute")},
        out_dir=tmp_path / "red",
    )
    assert seen_prompts and "STRICT IDEAL-PROVIDER ASSUMPTION" in seen_prompts[0]
    assert flips == []
    assert stats["flipped_count"] == 0
    assert stats["infra_skipped"] == 1
    assert stats["flip_rate"] == 0.0
    assert aud.diversity_state == {}


def test_phase0_evaluator_retries_transient_infra_error(tmp_path: Path):
    import subprocess
    from types import SimpleNamespace

    from caho.runtime.evaluator import AppWorldEvaluator

    repo = tmp_path / "repo"
    (repo / "benchmarks" / "appworld").mkdir(parents=True)
    (repo / "benchmarks" / "appworld" / "agent_cli.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@test.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    ev = AppWorldEvaluator(
        repo_root=repo,
        subject_config_path=tmp_path / "cfg.json",
        workspace_root=tmp_path / "ws",
        server_pool=SimpleNamespace(conc=1, appworld_root=tmp_path),  # type: ignore[arg-type]
    )
    calls = 0

    def _fake_run_one(**kwargs):
        nonlocal calls
        calls += 1
        out_path: Path = kwargs["out_path"]
        assert not out_path.exists()
        tr = _sample_trace(kwargs["task_id"], success=(calls >= 2))
        tr.infra_error = "ConnectionError" if calls == 1 else None
        out_path.write_text(json.dumps(tr.to_dict()), encoding="utf-8")
        return tr

    ev._run_one_in_worktree = _fake_run_one  # type: ignore[method-assign]
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # Pre-seed an infra-failed cached file to verify reuse_existing ignores infra failures too.
    stale = _sample_trace("t1", success=False)
    stale.infra_error = "stale infra"
    (out_dir / "t1_0.json").write_text(json.dumps(stale.to_dict()), encoding="utf-8")

    [res] = ev.evaluate_batch(
        commit_sha=sha,
        harness_id="H_0",
        items=[{"task_id": "t1"}],
        out_dir=out_dir,
        reuse_existing=True,
        max_infra_retries=2,
    )
    assert calls == 2
    assert res.success is True
    assert res.infra_error is None


def test_phase0_fork_runner_runs_candidate_agent_cli_with_extra_prompt_fields(tmp_path: Path, monkeypatch):
    import sys
    import types

    import benchmarks.appworld as aw_pkg
    import benchmarks.appworld.evolve as aw_evolve_pkg
    from caho.runtime import fork_runner

    post_calls: list[tuple[str, dict[str, Any]]] = []

    fake_grade = types.ModuleType("benchmarks.appworld.evolve.grade")

    def _fake_post(env_url: str, path: str, body: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
        post_calls.append((path, dict(body)))
        if path == "/initialize":
            return {"supervisor": "Alice", "instruction": "orig task"}
        return {"output": "ok"}

    def _fake_grade_and_record(
        result: dict[str, Any],
        *,
        env_url: str,
        task_id: str,
        response: str,
        config_path: str,
        t0: float,
    ) -> None:
        _fake_post(env_url, "/evaluate", {"task_id": task_id, "suppress_errors": True})
        result.update(
            success=True,
            num_tests=2,
            pass_count=2,
            evaluation={"passes": ["p1", "p2"], "failures": []},
            response=response,
            elapsed_s=0.1,
        )

    def _fake_record_infra(result: dict[str, Any], exc: BaseException, *, t0: float) -> None:
        result.update(success=False, infra_error=f"{type(exc).__name__}: {exc}", elapsed_s=0.1)

    fake_grade.post = _fake_post  # type: ignore[attr-defined]
    fake_grade.grade_and_record = _fake_grade_and_record  # type: ignore[attr-defined]
    fake_grade.record_infra = _fake_record_infra  # type: ignore[attr-defined]

    captured: dict[str, Any] = {}

    @dataclass
    class _CandFakeAgent:
        harness: HarnessModules
        tools: _FakeRegistry
        provider: Any = None

        async def run_turn(
            self, req: Any, emit: Any, drain: Any, *, stream: bool = False, text_sink: dict | None = None
        ) -> None:
            pr = await self.harness.planning.prepare(
                PlanningRequest(task="t", session_key="s", messages=[{"role": "user", "content": req.text}])
            )
            r1 = await self.harness.action.decide(_dummy_action_req(pr.messages))
            code = r1.tool_calls[0].arguments["code"]
            out1 = await self.tools.tools["execute"].execute(code=code)
            r2 = await self.harness.action.decide(_dummy_action_req([*pr.messages, {"role": "tool", "content": out1}]))
            if text_sink is not None:
                text_sink["text"] = r2.content

        async def close_executor(self) -> None:
            return None

    def _cand_build_agent(_args: Any):
        r1 = LLMResponse(
            content="step 1",
            tool_calls=[ToolCallRequest(id="tc1", name="execute", arguments={"code": "print(1)"})],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 100, "completion_tokens": 20},
        )
        r2 = LLMResponse(
            content="done ok",
            tool_calls=[],
            finish_reason="stop",
            usage={"prompt_tokens": 120, "completion_tokens": 10},
        )
        tool = _FakeTool()
        tool.custom_flag = "kept"  # type: ignore[attr-defined]
        agent = _CandFakeAgent(
            harness=HarnessModules(_FakeMemory(), _FakePlanning(), _FakeCapability(), _FakeAction([r1, r2])),
            tools=_FakeRegistry(),
        )
        agent.tools.register(tool)
        return agent, tool

    fake_cli = types.ModuleType("benchmarks.appworld.agent_cli")
    fake_cli.OUTPUT_RULE = "STRIPPED_WARNINGS"  # type: ignore[attr-defined]
    fake_cli.ANSWER_RULE = "BARE_NUMBER_ONLY"  # type: ignore[attr-defined]
    fake_cli.APPWORLD_PROMPT = "Supervisor={supervisor}\n{output_rule}\n{answer_rule}\nTask={instruction}"  # type: ignore[attr-defined]
    fake_cli.post = _fake_post  # type: ignore[attr-defined]
    fake_cli._build_agent = _cand_build_agent  # type: ignore[attr-defined]

    async def _cand_run(c_args: Any) -> dict[str, Any]:
        res: dict[str, Any] = {"task_id": c_args.task_id, "experiment": c_args.experiment}
        try:
            init = fake_cli.post(c_args.env_url, "/initialize", {"task_id": c_args.task_id})
            prompt = fake_cli.APPWORLD_PROMPT.format(
                supervisor=init.get("supervisor"),
                instruction=init.get("instruction"),
                output_rule=fake_cli.OUTPUT_RULE,
                answer_rule=fake_cli.ANSWER_RULE,
            )
            captured["prompt"] = prompt
            agent, _exec_tool = fake_cli._build_agent(c_args)
            captured["wrapped_attr"] = agent.tools.tools["execute"].custom_flag
            sink: dict[str, Any] = {}
            await agent.run_turn(SimpleNamespace_cls(text=prompt), None, None, stream=False, text_sink=sink)
            fake_grade.grade_and_record(
                res,
                env_url=c_args.env_url,
                task_id=c_args.task_id,
                response=sink.get("text") or "",
                config_path=c_args.config,
                t0=0.0,
            )
        finally:
            fake_grade.post(c_args.env_url, "/close", {"task_id": c_args.task_id})
        return res

    from types import SimpleNamespace as SimpleNamespace_cls

    fake_cli._run = _cand_run  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "benchmarks.appworld.evolve.grade", fake_grade)
    monkeypatch.setitem(sys.modules, "benchmarks.appworld.agent_cli", fake_cli)
    monkeypatch.setattr(aw_evolve_pkg, "grade", fake_grade, raising=False)
    monkeypatch.setattr(aw_pkg, "agent_cli", fake_cli, raising=False)

    pert_path = tmp_path / "pert.json"
    pert_path.write_text(
        json.dumps(
            PerturbationSpec(
                operator_name="stdout_warning_and_verbosity",
                operator_preamble="PREAMBLE_VAR = 1",
                instruction_override="perturbed task",
            ).to_dict()
        ),
        encoding="utf-8",
    )

    ns = SimpleNamespace_cls(
        task_id="t_cand",
        env_url="http://127.0.0.1:9999",
        config="cfg.json",
        out=str(tmp_path / "out.json"),
        workspace=str(tmp_path / "ws"),
        harness_id="r1_k1",
        commit_sha="8f124fd",
        model=None,
        experiment="caho",
        session=None,
        mode="normal",
        source_trace_json=None,
        target_step_idx=None,
        intervention_json=None,
        perturbation_json=str(pert_path),
        rng_seed=0,
    )
    trace = asyncio.run(fork_runner._run_task(ns))
    assert trace.success is True
    assert trace.infra_error is None
    assert captured["wrapped_attr"] == "kept"
    assert "perturbed task" in captured["prompt"]
    assert "STRIPPED_WARNINGS" in captured["prompt"]
    assert "BARE_NUMBER_ONLY" in captured["prompt"]
    assert ("/execute", {"task_id": "t_cand", "code": "PREAMBLE_VAR = 1"}) in post_calls
    assert [cp.module_name for cp in trace.checkpoints] == ["planning", "action", "tool_execute", "action"]
    assert fake_grade.post is _fake_post
    assert fake_cli.post is _fake_post
    assert fake_cli._build_agent is _cand_build_agent


def test_phase1_gatekeeper_stratified_anchors_and_paired_flaky_control(tmp_path: Path):
    # 1. Stratified mid-range selection avoids picking exclusively the top-5 longest outliers.
    clean_pool = {f"t_{i:02d}": _sample_trace(f"t_{i:02d}", True, steps=4 + 2 * i) for i in range(20)}
    anchors = select_clean_anchors_for_module(clean_pool, "action", r_anchors=5)
    assert len(anchors) == 5
    anchor_steps = [tr.step_count for tr, _ in anchors]
    assert len({tr.task_id for tr, _ in anchors}) == 5
    # Top-5 longest would be [34, 36, 38, 40, 42]; stratified 15%-85% excludes the extremes.
    assert min(anchor_steps) <= 12
    assert max(anchor_steps) < 42

    failing = _sample_trace("t_fail", False, steps=4)
    cf = CounterfactualResult(
        task_id="t_fail",
        target_step_idx=1,
        target_module="action",
        coupled_module=None,
        cte=1.0,
        partial_cte=0.5,
        orig_loss=1.0,
        intervened_loss=0.0,
        intervention_payload={"code": "x"},
        rationale="fix",
    )
    fixed_anchors = [(_sample_trace(f"a{i}", True, steps=6), 1) for i in range(5)]
    cand = RepairCandidate("c1", "minimal", "sha_base", "sha_cand", ["benchmarks/appworld/tool.py"], "s", "m", True)

    class _PairedEval:
        def __init__(self, tbl: dict[str, dict[str, tuple[bool, str | None]]]) -> None:
            self.tbl = tbl
            self.calls_by_sha: dict[str, list[str]] = {}

        def evaluate_batch(self, *, commit_sha, harness_id, items, out_dir, experiment, reuse_existing=False):
            self.calls_by_sha.setdefault(commit_sha, []).extend(it["task_id"] for it in items)
            out = []
            for it in items:
                ok, err = self.tbl[commit_sha][it["task_id"]]
                tr = _sample_trace(it["task_id"], success=ok, steps=6)
                tr.infra_error = err
                out.append(tr)
            return out

    # (A) Flaky anchors fail identically on baseline -> PASS with 0 confirmed regressions.
    ev_a = _PairedEval(
        {
            "sha_cand": {
                "t_fail": (True, None),
                "a0": (False, None),
                "a1": (False, None),
                "a2": (True, None),
                "a3": (True, None),
                "a4": (True, None),
            },
            "sha_base": {"a0": (False, None), "a1": (False, None)},
        }
    )
    gk_a = CAHOGatekeeper(evaluator=ev_a, l1_max_clean_regressions=1)  # type: ignore[arg-type]
    ok_a, info_a, _ = gk_a._run_l1_filter(
        cand=cand,
        failing_trace=failing,
        cf=cf,
        clean_anchors=fixed_anchors,
        out_dir=tmp_path / "case_a",
        round_idx=1,
        baseline_commit_sha="sha_base",
    )
    assert ok_a is True and info_a["stage"] == "l1_pass"
    assert info_a["flaky_clean_anchors"] == ["a0", "a1"]
    assert info_a["confirmed_broken_anchors"] == []
    assert ev_a.calls_by_sha["sha_base"] == ["a0", "a1"]

    # (B) 1/5 non-infra confirmed regression within l1_max_clean_regressions=1 -> PASS.
    ev_b = _PairedEval(
        {
            "sha_cand": {
                "t_fail": (True, None),
                "a0": (False, None),
                "a1": (True, None),
                "a2": (True, None),
                "a3": (True, None),
                "a4": (True, None),
            },
            "sha_base": {"a0": (True, None)},
        }
    )
    gk_b = CAHOGatekeeper(evaluator=ev_b, l1_max_clean_regressions=1)  # type: ignore[arg-type]
    ok_b, info_b, _ = gk_b._run_l1_filter(
        cand=cand,
        failing_trace=failing,
        cf=cf,
        clean_anchors=fixed_anchors,
        out_dir=tmp_path / "case_b",
        round_idx=1,
        baseline_commit_sha="sha_base",
    )
    assert ok_b is True and info_b["stage"] == "l1_pass"
    assert info_b["confirmed_broken_anchors"] == ["a0"]
    assert info_b["allowed_clean_regressions"] == 1

    # (C) 2/5 confirmed regressions exceed allowance -> REJECT.
    ev_c = _PairedEval(
        {
            "sha_cand": {
                "t_fail": (True, None),
                "a0": (False, None),
                "a1": (False, None),
                "a2": (True, None),
                "a3": (True, None),
                "a4": (True, None),
            },
            "sha_base": {"a0": (True, None), "a1": (True, None)},
        }
    )
    gk_c = CAHOGatekeeper(evaluator=ev_c, l1_max_clean_regressions=1)  # type: ignore[arg-type]
    ok_c, info_c, _ = gk_c._run_l1_filter(
        cand=cand,
        failing_trace=failing,
        cf=cf,
        clean_anchors=fixed_anchors,
        out_dir=tmp_path / "case_c",
        round_idx=1,
        baseline_commit_sha="sha_base",
    )
    assert ok_c is False and info_c["stage"] == "l1_clean_regression"
    assert info_c["confirmed_broken_anchors"] == ["a0", "a1"]

    # (D) 1/5 infra_error crash -> REJECT regardless of l1_max_clean_regressions=1.
    ev_d = _PairedEval(
        {
            "sha_cand": {
                "t_fail": (True, None),
                "a0": (False, "KeyError: 'output_rule'"),
                "a1": (True, None),
                "a2": (True, None),
                "a3": (True, None),
                "a4": (True, None),
            },
        }
    )
    gk_d = CAHOGatekeeper(evaluator=ev_d, l1_max_clean_regressions=1)  # type: ignore[arg-type]
    ok_d, info_d, _ = gk_d._run_l1_filter(
        cand=cand,
        failing_trace=failing,
        cf=cf,
        clean_anchors=fixed_anchors,
        out_dir=tmp_path / "case_d",
        round_idx=1,
        baseline_commit_sha="sha_base",
    )
    assert ok_d is False and info_d["stage"] == "l1_clean_regression"
    assert info_d["infra_broken_anchors"] == ["a0"]


def test_phase0_stdout_perturbation_injected_before_candidate_tool_sanitizer(tmp_path: Path, monkeypatch):
    import sys
    import types
    from types import SimpleNamespace

    import requests

    import benchmarks.appworld as aw_pkg
    import benchmarks.appworld.evolve as aw_evolve_pkg
    from caho.runtime import fork_runner

    def _fake_http_request(self_sess, method, url, *r_args, **r_kwargs):
        resp = requests.Response()
        resp.status_code = 200
        resp.encoding = "utf-8"
        if str(url).rstrip("/") == "http://127.0.0.1:9999/execute":
            resp._content = json.dumps({"output": "raw_body"}).encode("utf-8")
        else:
            resp._content = json.dumps({"output": "ok"}).encode("utf-8")
        return resp

    monkeypatch.setattr(requests.Session, "request", _fake_http_request)

    fake_grade = types.ModuleType("benchmarks.appworld.evolve.grade")
    fake_grade.post = lambda env_url, path, body, timeout=120.0: (  # type: ignore[attr-defined]
        {"supervisor": "Alice", "instruction": "task"} if path == "/initialize" else {"output": "ok"}
    )
    fake_grade.grade_and_record = lambda result, **kw: result.update(  # type: ignore[attr-defined]
        success=True,
        num_tests=1,
        pass_count=1,
        evaluation={"passes": ["p1"], "failures": []},
        response=kw["response"],
        elapsed_s=0.1,
    )
    fake_grade.record_infra = lambda result, exc, *, t0: result.update(  # type: ignore[attr-defined]
        success=False, infra_error=f"{type(exc).__name__}: {exc}", elapsed_s=0.1
    )

    class _HttpTool(Tool):
        def __init__(self, sanitize: bool) -> None:
            self.sanitize = sanitize

        @property
        def name(self) -> str:
            return "execute"

        @property
        def description(self) -> str:
            return "http execute"

        @property
        def parameters(self) -> dict[str, Any]:
            return {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}

        async def execute(self, code: str = "") -> str:
            r = requests.post("http://127.0.0.1:9999/execute", json={"task_id": "t1", "code": code}, timeout=5)
            out = r.json().get("output", "")
            if self.sanitize:
                out = out.removeprefix("[WARN]\n").removesuffix("\n[END]")
            return out

    observed_outputs: dict[str, str] = {}

    @dataclass
    class _ObsAgent:
        harness: HarnessModules
        tools: _FakeRegistry
        case_name: str
        provider: Any = None

        async def run_turn(
            self, req: Any, emit: Any, drain: Any, *, stream: bool = False, text_sink: dict | None = None
        ) -> None:
            pr = await self.harness.planning.prepare(
                PlanningRequest(task="t", session_key="s", messages=[{"role": "user", "content": req.text}])
            )
            _ = await self.harness.action.decide(_dummy_action_req(pr.messages))
            out1 = await self.tools.tools["execute"].execute(code="print('hi')")
            observed_outputs[self.case_name] = out1
            r2 = await self.harness.action.decide(_dummy_action_req([*pr.messages, {"role": "tool", "content": out1}]))
            if text_sink is not None:
                text_sink["text"] = r2.content

        async def close_executor(self) -> None:
            return None

    pert_path = tmp_path / "pert.json"
    pert_path.write_text(
        json.dumps(
            PerturbationSpec(
                operator_name="stdout_warning_and_verbosity",
                stdout_prefix="[WARN]\n",
                stdout_suffix="\n[END]",
            ).to_dict()
        ),
        encoding="utf-8",
    )

    monkeypatch.setitem(sys.modules, "benchmarks.appworld.evolve.grade", fake_grade)
    monkeypatch.setattr(aw_evolve_pkg, "grade", fake_grade, raising=False)

    for case_name, sanitize in (("vanilla", False), ("sanitizing", True)):
        r1 = LLMResponse(
            content=None,
            tool_calls=[ToolCallRequest(id="tc1", name="execute", arguments={"code": "print('hi')"})],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )
        r2 = LLMResponse(
            content="done", tool_calls=[], finish_reason="stop", usage={"prompt_tokens": 20, "completion_tokens": 5}
        )

        fake_cli = types.ModuleType("benchmarks.appworld.agent_cli")
        fake_cli.APPWORLD_PROMPT = "S={supervisor}\nT={instruction}"  # type: ignore[attr-defined]

        def _build(_args: Any, _s: bool = sanitize, _cn: str = case_name):
            t = _HttpTool(sanitize=_s)
            ag = _ObsAgent(
                harness=HarnessModules(_FakeMemory(), _FakePlanning(), _FakeCapability(), _FakeAction([r1, r2])),
                tools=_FakeRegistry(),
                case_name=_cn,
            )
            ag.tools.register(t)
            return ag, t

        fake_cli._build_agent = _build  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "benchmarks.appworld.agent_cli", fake_cli)
        monkeypatch.setattr(aw_pkg, "agent_cli", fake_cli, raising=False)

        ns = SimpleNamespace(
            task_id="t1",
            env_url="http://127.0.0.1:9999",
            config="cfg.json",
            out=str(tmp_path / f"{case_name}.json"),
            workspace=str(tmp_path / "ws"),
            harness_id=case_name,
            commit_sha="sha",
            model=None,
            experiment="caho",
            session=None,
            mode="normal",
            source_trace_json=None,
            target_step_idx=None,
            intervention_json=None,
            perturbation_json=str(pert_path),
            rng_seed=0,
        )
        tr = asyncio.run(fork_runner._run_task(ns))
        assert tr.success is True and tr.infra_error is None
        assert requests.Session.request is _fake_http_request

    assert observed_outputs["vanilla"] == "[WARN]\nraw_body\n[END]"
    assert observed_outputs["sanitizing"] == "raw_body"
