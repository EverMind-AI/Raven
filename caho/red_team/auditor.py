"""White-Box Shortcut Auditor + Anti-Collapse Diversity Weighting (Inner Max)."""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from caho.red_team.adv_pool import perturbation_key
from caho.red_team.operators.appworld_operators import (
    COMBINED_OPERATOR_NAMES,
    IN_MANIFOLD_OPERATORS,
    OffManifoldNoiseOperator,
)
from caho.red_team.validity_gate import AppWorldValidityGate
from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.instrumentation import MODULE_SOURCE_HINTS
from caho.telemetry.analyzer import diff_changed_mutable_files
from caho.types import (
    AdversarialSample,
    ExecutionTrace,
    FragilityEntry,
    ShortcutHypothesis,
    TokenUsage,
    task_family as _task_family,
)
from evolver.tree import git_ops

CallFn = Callable[[list[dict[str, str]]], str]

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_API_CALL_RE = re.compile(r"\bapis\.([a-zA-Z_]\w*\.[a-zA-Z_]\w*)\s*\(")


def _observed_apis(trace: ExecutionTrace) -> list[str]:
    names = dict.fromkeys(
        name
        for checkpoint in trace.checkpoints if checkpoint.module_name == "tool_execute"
        for name in _API_CALL_RE.findall(str(checkpoint.agent_state.get("code") or ""))
    )
    return list(names)[:8]


def _extract_json(raw: str) -> dict[str, Any]:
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


def _read_task_spec(appworld_root: Path, task_id: str) -> tuple[str, dict[str, Any]]:
    spec_path = appworld_root / "data" / "tasks" / task_id / "specs.json"
    data = json.loads(spec_path.read_text(encoding="utf-8"))
    return str(data.get("instruction") or ""), dict(data.get("supervisor") or {})


class RedTeamAuditor:
    """Audits current Raven harness source for brittle shortcuts and generates verified adversarial flips."""

    def __init__(
        self,
        *,
        repo_root: Path,
        appworld_root: Path,
        evaluator: AppWorldEvaluator,
        validity_gate: AppWorldValidityGate,
        meta_call_fn: CallFn,
        b_red: int = 8,
        off_manifold: bool = False,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.appworld_root = Path(appworld_root).resolve()
        self.evaluator = evaluator
        self.validity_gate = validity_gate
        self.meta_call_fn = meta_call_fn
        self.b_red = max(1, int(b_red))
        self.off_manifold = bool(off_manifold)
        # Anti-collapse history: (target_module, operator_name) -> {"weight": float, "miss_streak": int}
        self.diversity_state: dict[str, dict[str, Any]] = {}
        self.family_attempts: dict[str, int] = {}

    def _pair_key(self, target_module: str, operator_name: str) -> str:
        return f"{target_module}::{operator_name}"

    def _weight_of(self, target_module: str, operator_name: str) -> float:
        return float((self.diversity_state.get(self._pair_key(target_module, operator_name)) or {}).get("weight", 1.0))

    def record_pair_outcome(self, target_module: str, operator_name: str, *, broke_blue_team: bool) -> None:
        key = self._pair_key(target_module, operator_name)
        entry = self.diversity_state.setdefault(key, {"weight": 1.0, "miss_streak": 0})
        if broke_blue_team:
            entry["miss_streak"] = 0
        else:
            entry["miss_streak"] = int(entry["miss_streak"]) + 1
            if entry["miss_streak"] >= 3:
                entry["weight"] = max(0.0625, float(entry["weight"]) * 0.5)
                entry["miss_streak"] = 0

    def _preview_tasks(self, passing_task_ids: list[str], round_idx: int) -> list[str]:
        families: dict[str, list[str]] = {}
        for task_id in passing_task_ids:
            families.setdefault(_task_family(task_id), []).append(task_id)
        if not families:
            return []
        family_ids = list(families)
        offset = (round_idx - 1) % len(family_ids)
        family_ids = family_ids[offset:] + family_ids[:offset]
        family_ids.sort(key=lambda family: self.family_attempts.get(family, 0))
        return [
            families[key][self.family_attempts.get(key, 0) % len(families[key])]
            for key in family_ids[:max(25, self.b_red)]
        ]

    def _schedule_hypotheses(
        self, proposed: list[ShortcutHypothesis], task_ids: list[str], round_idx: int,
    ) -> list[ShortcutHypothesis]:
        operators = tuple(IN_MANIFOLD_OPERATORS)
        if not task_ids or not operators:
            return []
        fallback = []
        for shift in range(len(operators)):
            for index, task_id in enumerate(task_ids):
                op_name = operators[(index + shift + round_idx - 1) % len(operators)]
                fallback.append(ShortcutHypothesis(
                    hypothesis_id=f"r{round_idx}_fallback_{shift}_{index}",
                    target_module="planning" if IN_MANIFOLD_OPERATORS[op_name].requires_semantic_judge else "tool_execute",
                    code_span="benchmarks/appworld/agent_cli.py",
                    brittle_assumption=f"Check invariance under {op_name}",
                    base_task_id=task_id,
                    suggested_operator=op_name,
                    perturbation_params={},
                ))
        candidates = sorted(
            proposed + fallback,
            key=lambda hyp: self.family_attempts.get(_task_family(hyp.base_task_id), 0),
        )
        scheduled: list[ShortcutHypothesis] = []
        seen_pairs: set[tuple[str, str]] = set()
        seen_families: set[str] = set()

        def fill(options: list[ShortcutHypothesis], limit: int, *, unique_family: bool) -> None:
            for hyp in options:
                if len(scheduled) >= limit:
                    return
                key = (hyp.base_task_id, hyp.suggested_operator)
                family = _task_family(hyp.base_task_id)
                if key in seen_pairs or (unique_family and family in seen_families):
                    continue
                seen_pairs.add(key)
                seen_families.add(family)
                scheduled.append(hyp)

        for offset in range(self.b_red // 4):
            name = COMBINED_OPERATOR_NAMES[(round_idx - 1 + offset) % len(COMBINED_OPERATOR_NAMES)]
            fill([hyp for hyp in candidates if hyp.suggested_operator == name], len(scheduled) + 1,
                 unique_family=True)
        fill(candidates, self.b_red, unique_family=True)
        fill(candidates, self.b_red, unique_family=False)
        return scheduled

    def _collect_harness_code_snapshot(self, base_sha: str, commit_sha: str, fragility_map: dict[str, FragilityEntry]) -> str:
        """Read prioritized mutable harness source files + cumulative diff from H_0."""
        changed = diff_changed_mutable_files(self.repo_root, base_sha, commit_sha)
        ordered_mods = sorted(
            fragility_map.values(),
            key=lambda e: (e.score, e.recent_modified_round),
            reverse=True,
        )
        priority_files: list[str] = list(changed)
        for entry in ordered_mods:
            for hint in MODULE_SOURCE_HINTS.get(entry.module_name, ()):
                if hint not in priority_files:
                    priority_files.append(hint)
        for core in ("benchmarks/appworld/agent_cli.py", "benchmarks/appworld/tool.py"):
            if core not in priority_files:
                priority_files.append(core)

        sections: list[str] = []
        if base_sha and commit_sha and base_sha != commit_sha:
            diff_cp = subprocess.run(
                ["git", "-C", str(self.repo_root), "diff", base_sha, commit_sha, "--", *changed],
                capture_output=True,
                text=True,
                check=False,
            )
            if diff_cp.stdout.strip():
                sections.append("## Cumulative Diff Since H_0\n```diff\n" + diff_cp.stdout[:8000] + "\n```")

        total_chars = 0
        with git_ops.worktree_at(self.repo_root, commit_sha) as wt:
            for rel in priority_files[:8]:
                p = wt / rel
                if not p.is_file():
                    continue
                src = p.read_text(encoding="utf-8", errors="replace")
                chunk = src[:4500]
                if total_chars + len(chunk) > 22000:
                    break
                sections.append(f"## File: `{rel}`\n```python\n{chunk}\n```")
                total_chars += len(chunk)
        return "\n\n".join(sections)

    def propose_hypotheses(
        self,
        *,
        round_idx: int,
        base_sha: str,
        commit_sha: str,
        passing_task_ids: list[str],
        fragility_map: dict[str, FragilityEntry],
        passing_traces: Optional[dict[str, ExecutionTrace]] = None,
    ) -> list[ShortcutHypothesis]:
        if self.off_manifold:
            # Ablation C: off-manifold synthetic noise without white-box fidelity constraints.
            hyps: list[ShortcutHypothesis] = []
            for i, tid in enumerate(passing_task_ids[: self.b_red]):
                hyps.append(
                    ShortcutHypothesis(
                        hypothesis_id=f"r{round_idx}_off_{i}",
                        target_module="tool_execute",
                        code_span="benchmarks/appworld/tool.py",
                        brittle_assumption="off-manifold ablation noise",
                        base_task_id=tid,
                        suggested_operator=OffManifoldNoiseOperator.name,
                        perturbation_params={"noise_level": (i % 3) + 1},
                    )
                )
            return hyps

        code_snap = self._collect_harness_code_snapshot(base_sha, commit_sha, fragility_map)
        frag_summary = [
            {
                "module": e.module_name,
                "score": round(e.score, 2),
                "cte_hits": e.cte_hit_count,
                "repair_fails": e.repair_fail_count,
                "recent_modified_round": e.recent_modified_round,
            }
            for e in sorted(fragility_map.values(), key=lambda x: x.score, reverse=True)
        ]
        op_catalog = {
            name: {
                "description": op.description,
                "param_schema": op.param_schema,
            }
            for name, op in IN_MANIFOLD_OPERATORS.items()
        }
        weights_view = {k: round(v["weight"], 3) for k, v in self.diversity_state.items() if v.get("weight", 1.0) < 1.0}

        # Show one passing variant per family, prioritizing less-tested families.
        task_preview: list[dict[str, Any]] = []
        for tid in self._preview_tasks(passing_task_ids, round_idx):
            try:
                instr, _sup = _read_task_spec(self.appworld_root, tid)
            except OSError:
                continue
            trace = passing_traces.get(tid) if passing_traces else None
            preview: dict[str, Any] = {"task_id": tid, "instruction": instr[:320]}
            if trace is not None:
                preview["api_calls_in_passing_trace"] = _observed_apis(trace)
            task_preview.append(preview)
        preview_ids = [entry["task_id"] for entry in task_preview]
        if not preview_ids:
            return []

        prompt = (
            "You are auditing a Raven AppWorld Agent Harness for brittle overfitting shortcuts.\n"
            "STRICT IDEAL-PROVIDER ASSUMPTION: Assume the LLM provider, network transport, and AppWorld API interfaces "
            "are 100% ideal, stable, and bug-free. NEVER target LLM API instability, rate limits, timeouts, HTTP/network errors, "
            "malformed transport responses, or broken tool/API interfaces. Focus strictly on harness-side "
            "cognitive/parsing/context/workflow shortcuts under realistic, fully-valid in-manifold task/data variations.\n"
            "Your goal is NOT to create unsolvable tasks or server crashes.\n"
            "Your goal is to identify concrete implicit assumptions in the harness code/prompts that hold on "
            "clean dev tasks by coincidence but break under realistic in-manifold perturbations.\n\n"
            f"Generate {self.b_red} hypotheses targeting distinct task families and concrete assumptions. "
            "Use the observed API calls to choose a perturbation that the passing trace actually encounters. "
            "Use combined operators when both surfaces matter. Prioritize high-fragility modules "
            "and avoid decayed pairs.\n\n"
            f"FragilityMap (sorted desc):\n{json.dumps(frag_summary, indent=2)}\n\n"
            f"Decayed (module::operator) weights (avoid low weights):\n{json.dumps(weights_view, indent=2)}\n\n"
            f"ALLOWED_OPERATORS:\n{json.dumps(op_catalog, indent=2)}\n\n"
            f"Currently Passing Clean Tasks (pick base_task_id ONLY from this list):\n{json.dumps(task_preview, indent=2)}\n\n"
            f"Current Harness Source:\n{code_snap}\n\n"
            "Output strictly JSON:\n"
            '{"hypotheses": [{"target_module": "planning|memory|capability|action|tool_execute", '
            '"code_span": "<file:lines or snippet>", "brittle_assumption": "<concrete assumption>", '
            '"base_task_id": "<id from list>", "suggested_operator": "<key in ALLOWED_OPERATORS>", '
            '"perturbation_params": {...}}]}'
        )
        raw = self.meta_call_fn(
            [
                {"role": "system", "content": "You are a White-Box Shortcut Auditor. Output strict JSON only."},
                {"role": "user", "content": prompt},
            ]
        )
        parsed = _extract_json(raw)
        valid_tasks = set(preview_ids)
        hyps = []
        raw_hyps = parsed.get("hypotheses")
        for i, item in enumerate(raw_hyps if isinstance(raw_hyps, list) else []):
            if not isinstance(item, dict):
                continue
            op_name = str(item.get("suggested_operator") or "")
            tid = str(item.get("base_task_id") or "")
            if op_name not in IN_MANIFOLD_OPERATORS or tid not in valid_tasks:
                continue
            mod = str(item.get("target_module") or "action")
            if mod not in MODULE_SOURCE_HINTS:
                mod = "action"
            raw_params = item.get("perturbation_params")
            safe_params = dict(raw_params) if isinstance(raw_params, dict) else {}
            hyps.append(
                ShortcutHypothesis(
                    hypothesis_id=f"r{round_idx}_h{i}_{uuid.uuid4().hex[:6]}",
                    target_module=mod,
                    code_span=str(item.get("code_span") or ""),
                    brittle_assumption=str(item.get("brittle_assumption") or ""),
                    base_task_id=tid,
                    suggested_operator=op_name,
                    perturbation_params=safe_params,
                )
            )
        return self._schedule_hypotheses(hyps, preview_ids, round_idx)

    def generate_and_attack(
        self,
        *,
        round_idx: int,
        base_sha: str,
        commit_sha: str,
        harness_id: str,
        passing_task_ids: list[str],
        fragility_map: dict[str, FragilityEntry],
        out_dir: Path,
        passing_traces: Optional[dict[str, ExecutionTrace]] = None,
        known_samples: tuple[AdversarialSample, ...] = (),
        round_attempt: int = 1,
    ) -> tuple[list[tuple[AdversarialSample, ExecutionTrace]], dict[str, Any], TokenUsage]:
        """Return distinct valid flips ranked for the blue team's next repair."""
        hyps = self.propose_hypotheses(
            round_idx=round_idx + round_attempt - 1,
            base_sha=base_sha,
            commit_sha=commit_sha,
            passing_task_ids=passing_task_ids,
            fragility_map=fragility_map,
            passing_traces=passing_traces,
        )
        verified_samples: list[AdversarialSample] = []
        rejected_validity = 0
        skipped_apply_error = 0
        skipped_duplicate = 0
        skipped_noop = 0
        seen = {perturbation_key(s.base_task_id, s.perturbation) for s in known_samples}

        for hyp in hyps:
            op = (
                OffManifoldNoiseOperator()
                if self.off_manifold
                else IN_MANIFOLD_OPERATORS.get(hyp.suggested_operator)
            )
            if op is None:
                continue
            family = _task_family(hyp.base_task_id)
            self.family_attempts[family] = self.family_attempts.get(family, 0) + 1
            try:
                base_instr, supervisor = _read_task_spec(self.appworld_root, hyp.base_task_id)
            except OSError:
                continue
            try:
                pert = op.apply(
                    task_id=hyp.base_task_id,
                    base_instruction=base_instr,
                    supervisor=supervisor,
                    params=hyp.perturbation_params,
                    meta_call_fn=self.meta_call_fn if op.requires_semantic_judge else None,
                )
            except Exception as exc:  # noqa: BLE001
                print(
                    f"[caho:red] warning: operator {op.name} failed for {hyp.base_task_id} "
                    f"({type(exc).__name__}: {exc}); skipping hypothesis",
                    flush=True,
                )
                skipped_apply_error += 1
                continue

            if op.requires_semantic_judge and (
                not pert.instruction_override or pert.instruction_override.strip() == base_instr.strip()
            ):
                skipped_noop += 1
                continue
            key = perturbation_key(hyp.base_task_id, pert)
            if key in seen:
                skipped_duplicate += 1
                continue
            seen.add(key)
            if self.off_manifold:
                valid, detail = True, "off-manifold ablation (validity gate bypassed)"
            else:
                valid, detail = self.validity_gate.verify(
                    task_id=hyp.base_task_id,
                    perturbation=pert,
                    require_semantic_judge=op.requires_semantic_judge,
                )

            if not valid:
                rejected_validity += 1
                continue

            verified_samples.append(
                AdversarialSample(
                    adv_id=f"adv_r{round_idx}_{hyp.base_task_id}_{op.name}_{uuid.uuid4().hex[:4]}",
                    base_task_id=hyp.base_task_id,
                    operator_name=op.name,
                    perturbation=pert,
                    hypothesis=hyp,
                    verified_valid=True,
                    validity_detail=detail,
                    created_round=round_idx,
                )
            )

        stats: dict[str, Any] = {
            "proposed": len(hyps),
            "verified_valid": len(verified_samples),
            "rejected_validity": rejected_validity,
            "skipped_apply_error": skipped_apply_error,
            "skipped_duplicate": skipped_duplicate,
            "skipped_noop": skipped_noop,
            "proposed_task_families": len({_task_family(h.base_task_id) for h in hyps}),
            "proposed_combined": sum(h.suggested_operator in COMBINED_OPERATOR_NAMES for h in hyps),
            "validity_pass_rate": round(len(verified_samples) / len(hyps), 3) if hyps else 0.0,
            "flipped_count": 0,
        }
        if not verified_samples:
            return [], stats, TokenUsage()

        # Evaluate verified variants on current H_{t-1}
        eval_items = [
            {
                "task_id": s.base_task_id,
                "tag": s.adv_id,
                "mode": "normal",
                "perturbation": s.perturbation,
                "rng_seed": 0,
            }
            for s in verified_samples
        ]
        traces = self.evaluator.evaluate_batch(
            commit_sha=commit_sha,
            harness_id=harness_id,
            items=eval_items,
            out_dir=out_dir,
            experiment=f"r{round_idx}_red",
        )
        frozen_usage = TokenUsage()
        flips: list[tuple[AdversarialSample, ExecutionTrace]] = []
        infra_skipped = 0
        integrity_skipped = 0
        for sample, tr in zip(verified_samples, traces):
            frozen_usage.add(tr.usage)
            if tr.infra_error is not None:
                infra_skipped += 1
                continue
            if tr.harness_violation is not None:
                integrity_skipped += 1
                continue
            sample.last_loss = tr.loss
            sample.last_partial_loss = tr.partial_loss
            broke = not tr.success
            self.record_pair_outcome(sample.hypothesis.target_module, sample.operator_name, broke_blue_team=broke)
            if broke:
                flips.append((sample, tr))

        valid_eval_count = len(verified_samples) - infra_skipped - integrity_skipped
        stats["infra_skipped"] = infra_skipped
        stats["integrity_skipped"] = integrity_skipped
        stats["flipped_count"] = len(flips)
        stats["flip_rate"] = round(len(flips) / valid_eval_count, 3) if valid_eval_count > 0 else 0.0

        # Rank the blue team's primary target while preserving the remaining flips.
        flips.sort(
            key=lambda pair: (
                pair[1].loss,
                pair[1].partial_loss * self._weight_of(pair[0].hypothesis.target_module, pair[0].operator_name),
            ),
            reverse=True,
        )
        return flips, stats, frozen_usage
