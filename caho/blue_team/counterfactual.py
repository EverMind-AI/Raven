"""Counterfactual trajectory forking and CTE causal root-cause localization (Outer Min Step 1)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.instrumentation import MODULE_SOURCE_HINTS, format_trace_summary
from caho.types import (
    Checkpoint,
    CounterfactualResult,
    ExecutionTrace,
    ShortcutHypothesis,
    TokenUsage,
)

CallFn = Callable[[list[dict[str, str]]], str]

# Every Raven harness role plus the tool layer can be the causal boundary.
INTERVENABLE_MODULES: tuple[str, ...] = ("planning", "memory", "capability", "action", "tool_execute")

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json_obj(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    m = _JSON_BLOCK_RE.search(text)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return {}


def _format_eval_failures(failures: list[dict[str, Any]], *, max_chars: int = 2500) -> str:
    if not failures:
        return "(no unit-test failure details recorded)"
    parts: list[str] = []
    for i, f in enumerate(failures[:6]):
        req = str(f.get("requirement") or "").strip()
        trace = str(f.get("trace") or "").strip()
        if len(trace) > 500:
            trace = trace[:500] + " ..."
        parts.append(f"Failure #{i + 1}: {req}\n{trace}")
    joined = "\n\n".join(parts)
    return joined[:max_chars]


class CounterfactualLocalizer:
    """Finds the causal root-cause boundary (k*, m*) via counterfactual suffix replay."""

    def __init__(
        self,
        *,
        evaluator: AppWorldEvaluator,
        meta_call_fn: CallFn,
        c_max: int = 4,
        r_crn_seeds: int = 1,
        tau_cte: float = 0.33,
        workbook: bool = False,
    ) -> None:
        self.evaluator = evaluator
        self.meta_call_fn = meta_call_fn
        self.c_max = max(1, int(c_max))
        self.r_crn_seeds = max(1, int(r_crn_seeds))
        self.tau_cte = float(tau_cte)
        self.environment = "an XLSX workbook" if workbook else "AppWorld"
        self.inspection = "valid Python/openpyxl operations on input.xlsx" if workbook else "valid AppWorld API discovery/inspection/execution code"

    def _effective_tau(self) -> float:
        return 1.0 if self.r_crn_seeds == 1 else self.tau_cte

    def select_candidate_boundaries(
        self,
        trace: ExecutionTrace,
        *,
        hypothesis: Optional[ShortcutHypothesis] = None,
    ) -> list[int]:
        """Compress an L-step trace to at most ``c_max`` high-suspicion step indices."""
        cps = trace.checkpoints
        if not cps:
            return []
        intervenable = [cp.step_idx for cp in cps if cp.module_name in INTERVENABLE_MODULES]
        if len(intervenable) <= self.c_max:
            return intervenable

        summary = format_trace_summary(cps, max_chars=10000)
        failures_txt = _format_eval_failures(trace.evaluation_failures)
        hyp_txt = (
            f"\nRed-team hint: module={hypothesis.target_module}, brittle_assumption={hypothesis.brittle_assumption}\n"
            if hypothesis is not None
            else ""
        )
        prompt = (
            f"You are performing causal boundary compression on a failed agent trace from {self.environment}.\n"
            f"Select at most {self.c_max} step_idx values from {intervenable} where a single-step "
            "counterfactual correction is most likely to flip this failed task to PASS.\n"
            "Prioritize decision-making (`action`) or observation-processing (`tool_execute`) boundaries "
            "where the trajectory first went wrong or missed a critical check.\n"
            f"{hyp_txt}\n"
            f"Evaluation failure details (ground truth code is NOT shown):\n{failures_txt}\n\n"
            f"Execution trace summary:\n{summary}\n\n"
            'Output strictly JSON: {"candidate_steps": [<int>, ...], "reasons": {"<step_idx>": "<short reason>"}}'
        )
        raw = self.meta_call_fn(
            [
                {
                    "role": "system",
                    "content": "You are a precise causal trace diagnostician. Keep reasoning concise and output valid JSON only.",
                },
                {"role": "user", "content": prompt},
            ]
        )
        parsed = _extract_json_obj(raw)
        valid_set = set(intervenable)
        picked: list[int] = []
        for s in parsed.get("candidate_steps") or []:
            try:
                si = int(s)
            except (TypeError, ValueError):
                continue
            if si in valid_set and si not in picked:
                picked.append(si)
            if len(picked) >= self.c_max:
                break

        # Enforce midpoint probe for long traces (L > 8) as specified in CAHO §5.1.
        if len(cps) > 8:
            mid_target = len(cps) // 2
            nearest_mid = min(intervenable, key=lambda idx: abs(idx - mid_target))
            if nearest_mid not in picked:
                if len(picked) < self.c_max:
                    picked.append(nearest_mid)
                elif picked:
                    picked[-1] = nearest_mid

        if not picked:
            # Deterministic fallback: evenly spaced action/tool_execute boundaries.
            actions = [cp.step_idx for cp in cps if cp.module_name == "action"] or intervenable
            stride = max(1, len(actions) // self.c_max)
            picked = actions[::stride][: self.c_max]

        return picked[: self.c_max]

    def propose_intervention(
        self,
        trace: ExecutionTrace,
        step_idx: int,
        *,
        hypothesis: Optional[ShortcutHypothesis] = None,
    ) -> tuple[dict[str, Any], str]:
        """Ask M_meta for a single-step counterfactual output a_k* at ``step_idx`` (strictly no ground truth)."""
        cp: Checkpoint = trace.checkpoints[step_idx]
        summary = format_trace_summary(trace.checkpoints, max_chars=9000)
        failures_txt = _format_eval_failures(trace.evaluation_failures)
        hyp_txt = (
            f"\nRed-team note (brittle assumption): {hypothesis.brittle_assumption}\n"
            if hypothesis is not None
            else ""
        )

        if cp.module_name == "action":
            schema_hint = (
                'Return JSON: {"intervention": {"code": "<replacement python code for execute tool>", '
                '"content": "<short thought>"}, "rationale": "<1 sentence why this fixes step k>"}'
                '\nOr if the model should emit a final answer with no tool call: '
                '{"intervention": {"content": "<final text>"}, "rationale": "..."}'
            )
        elif cp.module_name == "tool_execute":
            schema_hint = (
                'Return JSON: {"intervention": {"override_code": "<optional corrected python code or null>", '
                '"output": "<cleaned/corrected observation returned to the agent>"}, "rationale": "<1 sentence>"}'
            )
        elif cp.module_name == "capability":
            schema_hint = (
                'Return JSON: {"intervention": {"descriptions": {"<tool name>": "<revised tool description shown '
                'to the model for this one iteration>"}}, "rationale": "<1 sentence>"}'
                "\nThe capability role decides which tool definitions (and their descriptions) the model sees; "
                "revise only the description text, keeping it general (no task-specific answers)."
            )
        elif cp.module_name == "planning":
            schema_hint = (
                'Return JSON: {"intervention": {"add_instruction": "<concise general planning guidance appended before iteration 1>"}, '
                '"rationale": "<1 sentence>"}'
            )
        else:
            schema_hint = (
                'Return JSON: {"intervention": {"add_note": "<concise recovery note preserving dropped context>"}, '
                '"rationale": "<1 sentence>"}'
            )

        orig_out_str = json.dumps(cp.module_output, ensure_ascii=False)[:3500]
        prompt = (
            f"Construct a SINGLE-STEP counterfactual intervention a_k* at step_idx={step_idx} "
            f"(module='{cp.module_name}').\n"
            "STRICT RULES:\n"
            "- Replace ONLY the output of this single step; downstream steps will run the UNMODIFIED harness.\n"
            "- Do NOT fabricate impossible hidden information; use only facts visible in the trace up to step k-1 "
            f"or {self.inspection}.\n"
            f"{hyp_txt}\n"
            f"Original output at step {step_idx}:\n{orig_out_str}\n\n"
            f"Downstream evaluation failures:\n{failures_txt}\n\n"
            f"Full trace summary:\n{summary}\n\n"
            f"{schema_hint}"
        )
        raw = self.meta_call_fn(
            [
                {
                    "role": "system",
                    "content": "You construct minimal, realistic single-step counterfactual interventions. Keep reasoning concise and output strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ]
        )
        parsed = _extract_json_obj(raw)
        intervention = parsed.get("intervention")
        if not isinstance(intervention, dict):
            # Fallback: accept top-level keys if the model omitted the wrapper.
            intervention = {k: v for k, v in parsed.items() if k in ("code", "content", "output", "override_code", "add_instruction", "add_note", "tool_calls", "descriptions", "tools")}
        rationale = str(parsed.get("rationale") or "counterfactual single-step intervention")
        return intervention, rationale

    def _probe_steps(
        self,
        *,
        commit_sha: str,
        harness_id: str,
        trace: ExecutionTrace,
        step_indices: list[int],
        out_dir: Path,
        hypothesis: Optional[ShortcutHypothesis],
        tag_prefix: str,
    ) -> tuple[list[dict[str, Any]], TokenUsage]:
        proposals: list[tuple[int, str, dict[str, Any], str]] = []
        for idx in step_indices:
            cp = trace.checkpoints[idx]
            inter, rationale = self.propose_intervention(trace, idx, hypothesis=hypothesis)
            if not inter:
                continue
            proposals.append((idx, cp.module_name, inter, rationale))

        if not proposals:
            return [], TokenUsage()

        batch_items: list[dict[str, Any]] = []
        index_map: list[tuple[int, int]] = []  # (proposal_i, seed_i)
        for pi, (step_idx, _mod, inter, _rat) in enumerate(proposals):
            for si in range(self.r_crn_seeds):
                seed = trace.rng_seed + si + 1 if self.r_crn_seeds > 1 else trace.rng_seed
                batch_items.append(
                    {
                        "task_id": trace.task_id,
                        "tag": f"{tag_prefix}_s{step_idx}_r{si}",
                        "mode": "intervene",
                        "source_trace": trace,
                        "target_step_idx": step_idx,
                        "intervention": inter,
                        "perturbation": trace.perturbation,
                        "rng_seed": seed,
                    }
                )
                index_map.append((pi, si))

        cf_traces = self.evaluator.evaluate_batch(
            commit_sha=commit_sha,
            harness_id=harness_id,
            items=batch_items,
            out_dir=out_dir,
            experiment=tag_prefix,
        )

        frozen_usage = TokenUsage()
        grouped: dict[int, list[ExecutionTrace]] = {pi: [] for pi in range(len(proposals))}
        for (pi, _si), tr in zip(index_map, cf_traces):
            grouped[pi].append(tr)
            frozen_usage.add(tr.usage)

        probed: list[dict[str, Any]] = []
        for pi, (step_idx, mod_name, inter, rationale) in enumerate(proposals):
            runs = grouped[pi]
            valid_runs = [r for r in runs if r.infra_error is None]
            if not valid_runs:
                continue
            mean_loss = sum(r.loss for r in valid_runs) / len(valid_runs)
            mean_partial = sum(r.partial_loss for r in valid_runs) / len(valid_runs)
            cte = trace.loss - mean_loss
            partial_cte = trace.partial_loss - mean_partial
            probed.append(
                {
                    "step_idx": step_idx,
                    "module_name": mod_name,
                    "cte": round(cte, 4),
                    "partial_cte": round(partial_cte, 4),
                    "orig_loss": trace.loss,
                    "intervened_loss": round(mean_loss, 4),
                    "intervention": inter,
                    "rationale": rationale,
                }
            )
        return probed, frozen_usage

    def localize(
        self,
        *,
        commit_sha: str,
        harness_id: str,
        failing_trace: ExecutionTrace,
        out_dir: Path,
        hypothesis: Optional[ShortcutHypothesis] = None,
    ) -> CounterfactualResult:
        """Run boundary compression -> concurrent CTE probing -> reverse & coupled fallbacks."""
        effective_tau = self._effective_tau()
        cand_steps = self.select_candidate_boundaries(failing_trace, hypothesis=hypothesis)
        probed, frozen_usage = self._probe_steps(
            commit_sha=commit_sha,
            harness_id=harness_id,
            trace=failing_trace,
            step_indices=cand_steps,
            out_dir=out_dir,
            hypothesis=hypothesis,
            tag_prefix="cf_fwd",
        )

        best = max(probed, key=lambda p: (p["cte"], p["partial_cte"], -p["step_idx"]), default=None)
        used_reverse = False
        used_coupled = False
        coupled_module: Optional[str] = None

        # Troubleshooting fallback (§7): reverse-order probe from L-1 back to 1 when forward CTE == 0.
        if best is None or best["cte"] < effective_tau:
            already = {p["step_idx"] for p in probed}
            rev_pool = [
                cp.step_idx
                for cp in reversed(failing_trace.checkpoints)
                if cp.module_name in ("action", "tool_execute") and cp.step_idx not in already
            ][:2]
            if rev_pool:
                used_reverse = True
                rev_probed, rev_usage = self._probe_steps(
                    commit_sha=commit_sha,
                    harness_id=harness_id,
                    trace=failing_trace,
                    step_indices=rev_pool,
                    out_dir=out_dir,
                    hypothesis=hypothesis,
                    tag_prefix="cf_rev",
                )
                frozen_usage.add(rev_usage)
                probed.extend(rev_probed)
                best = max(probed, key=lambda p: (p["cte"], p["partial_cte"], -p["step_idx"]), default=None)

        if best is None:
            # Degenerate trace with 0 usable steps -> default to planning step 0.
            return CounterfactualResult(
                task_id=failing_trace.task_id,
                target_step_idx=0,
                target_module="planning",
                coupled_module="action",
                cte=0.0,
                partial_cte=0.0,
                orig_loss=failing_trace.loss,
                intervened_loss=failing_trace.loss,
                intervention_payload={},
                rationale="no intervenable boundary succeeded; falling back to planning+action",
                probed_steps=probed,
                used_reverse_probe=used_reverse,
                used_coupled_fallback=True,
                frozen_usage=frozen_usage,
            )

        if best["cte"] < effective_tau:
            # Multi-module coupled failure fallback (§5.1): pick earliest anomalous boundary + adjacent module.
            used_coupled = True
            earliest = min(probed, key=lambda p: p["step_idx"])
            best = earliest
            nxt_idx = best["step_idx"] + 1
            if nxt_idx < len(failing_trace.checkpoints):
                nxt_mod = failing_trace.checkpoints[nxt_idx].module_name
                if nxt_mod != best["module_name"]:
                    coupled_module = nxt_mod
            if coupled_module is None:
                coupled_module = "tool_execute" if best["module_name"] == "action" else "action"

        return CounterfactualResult(
            task_id=failing_trace.task_id,
            target_step_idx=int(best["step_idx"]),
            target_module=str(best["module_name"]),
            coupled_module=coupled_module,
            cte=float(best["cte"]),
            partial_cte=float(best["partial_cte"]),
            orig_loss=float(best["orig_loss"]),
            intervened_loss=float(best["intervened_loss"]),
            intervention_payload=dict(best["intervention"]),
            rationale=str(best["rationale"]),
            probed_steps=probed,
            used_reverse_probe=used_reverse,
            used_coupled_fallback=used_coupled,
            frozen_usage=frozen_usage,
        )


def source_hints_for_module(module_name: str, coupled_module: Optional[str] = None) -> list[str]:
    hints = list(MODULE_SOURCE_HINTS.get(module_name, ()))
    if coupled_module:
        for h in MODULE_SOURCE_HINTS.get(coupled_module, ()):
            if h not in hints:
                hints.append(h)
    return hints
