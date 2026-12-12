"""Red-team sampling for workbook tasks with invariant scoring targets."""

from __future__ import annotations

import uuid

from caho.red_team.adv_pool import perturbation_key
from caho.red_team.validity_gate import _verify_bidirectional_semantics
from caho.types import AdversarialSample, PerturbationSpec, ShortcutHypothesis, TokenUsage


class WorkbookRedTeam:
    def __init__(self, evaluator, meta_call_fn, budget):
        self.evaluator = evaluator
        self.meta_call_fn = meta_call_fn
        self.budget = budget
        self.diversity_state = {}
        self.family_attempts = {}

    def generate_and_attack(
        self,
        *,
        round_idx,
        base_sha,
        commit_sha,
        harness_id,
        passing_task_ids,
        fragility_map,
        out_dir,
        passing_traces=None,
        known_samples=(),
        round_attempt=1,
    ):
        ordered = sorted(passing_task_ids, key=lambda task_id: self.family_attempts.get(task_id, 0))
        seen = {perturbation_key(s.base_task_id, s.perturbation) for s in known_samples}
        samples = []
        proposed = ordered[: self.budget]
        for index, task_id in enumerate(proposed):
            self.family_attempts[task_id] = self.family_attempts.get(task_id, 0) + 1
            instruction = self.evaluator.dataset.cases[task_id].instruction
            operator = (
                "workbook_stdout_notice" if (round_idx + round_attempt - 1 + index) % 2 else "workbook_paraphrase"
            )
            if operator == "workbook_paraphrase":
                paraphrase = self.meta_call_fn(
                    [
                        {
                            "role": "system",
                            "content": "Rephrase a workbook instruction without changing its task, "
                            "sheet names, ranges, quantities or output requirements. Return only the rephrased instruction.",
                        },
                        {"role": "user", "content": instruction},
                    ]
                ).strip()
                if not paraphrase or paraphrase == instruction:
                    continue
                valid, _ = _verify_bidirectional_semantics(instruction, paraphrase, self.meta_call_fn)
                if not valid:
                    continue
                perturbation = PerturbationSpec(operator, instruction_override=paraphrase)
            else:
                # Only the observation wrapper changes. The input workbook and scored result are identical.
                perturbation = PerturbationSpec(operator, stdout_prefix="Workbook tool observation follows:\n")
            key = perturbation_key(task_id, perturbation)
            if key in seen:
                continue
            seen.add(key)
            hypothesis = ShortcutHypothesis(
                hypothesis_id=f"r{round_idx}_{index}",
                target_module="planning" if (round_idx + index) % 2 == 0 else "tool_execute",
                code_span="benchmarks/spreadsheetbench/harness/",
                brittle_assumption="Dependence on surface wording",
                base_task_id=task_id,
                suggested_operator=operator,
                perturbation_params={},
            )
            samples.append(
                AdversarialSample(
                    adv_id=f"adv_r{round_idx}_{task_id}_{uuid.uuid4().hex[:8]}",
                    base_task_id=task_id,
                    operator_name=operator,
                    perturbation=perturbation,
                    hypothesis=hypothesis,
                    verified_valid=True,
                    validity_detail="Preserves workbook, answer range and expected result",
                    created_round=round_idx,
                )
            )
        traces = self.evaluator.evaluate_batch(
            commit_sha=commit_sha,
            harness_id=harness_id,
            out_dir=out_dir,
            experiment=f"r{round_idx}_red",
            items=[{"task_id": s.base_task_id, "tag": s.adv_id, "perturbation": s.perturbation} for s in samples],
        )
        flips = []
        usage = TokenUsage()
        for sample, trace in zip(samples, traces, strict=True):
            usage.add(trace.usage)
            if not trace.success and trace.infra_error is None and trace.harness_violation is None:
                sample.last_loss = trace.loss
                sample.last_partial_loss = trace.partial_loss
                flips.append((sample, trace))
        return flips, {"proposed": len(proposed), "verified_valid": len(samples), "flipped_count": len(flips)}, usage
