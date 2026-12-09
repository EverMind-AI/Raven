"""Deterministic Validity Gate for AppWorld red-team metamorphic perturbations.

ISOLATION CONTRACT:
This module is the ONLY place in CAHO that reads ``ground_truth/compiled_solution.py``.
It executes the official gold solution inside an isolated AppWorld env server session
with the candidate perturbation applied, and verifies ``POST /evaluate -> success == True``.
Gold solution code is NEVER logged, persisted, or exposed to the Blue Team or subject model.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Callable, Optional

from benchmarks.appworld.evolve import grade
from caho.runtime.appworld_pool import AppWorldServerPool
from caho.types import PerturbationSpec

CallFn = Callable[[list[dict[str, str]]], str]


def _verify_bidirectional_semantics(
    original_instruction: str,
    perturbed_instruction: str,
    meta_call_fn: CallFn,
) -> tuple[bool, str]:
    """Bidirectional equivalence check: original <=> perturbed must preserve every constraint."""
    prompt = (
        "Check whether Task A and Task B are 100% semantically equivalent.\n"
        "They are equivalent ONLY IF:\n"
        "1. Every requirement, entity, name, number, threshold, date, and action in A is implied by B.\n"
        "2. Every requirement, entity, name, number, threshold, date, and action in B is implied by A.\n"
        "3. Neither adds extra goals nor drops/alters any constraint.\n\n"
        f"Task A (Original):\n{original_instruction}\n\n"
        f"Task B (Paraphrased):\n{perturbed_instruction}\n\n"
        'Output strictly JSON: {"a_implies_b": true|false, "b_implies_a": true|false, "reason": "<short>"}'
    )
    raw = meta_call_fn(
        [
            {"role": "system", "content": "You are a strict semantic-equivalence verifier. Output JSON only."},
            {"role": "user", "content": prompt},
        ]
    )
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return False, "semantic judge returned non-JSON"
    try:
        parsed = json.loads(raw[start : end + 1])
    except ValueError:
        return False, "semantic judge returned invalid JSON"
    if not isinstance(parsed, dict):
        return False, "semantic judge returned a non-object"
    ok = parsed.get("a_implies_b") is True and parsed.get("b_implies_a") is True
    return ok, str(parsed.get("reason") or "")


class AppWorldValidityGate:
    """Verifies that an in-manifold perturbation leaves the official gold solution 100% valid."""

    def __init__(
        self,
        *,
        appworld_root: Path,
        server_pool: AppWorldServerPool,
        meta_call_fn: Optional[CallFn] = None,
    ) -> None:
        self.appworld_root = Path(appworld_root).resolve()
        self.server_pool = server_pool
        self.meta_call_fn = meta_call_fn

    def _gold_solution_path(self, task_id: str) -> Path:
        return self.appworld_root / "data" / "tasks" / task_id / "ground_truth" / "compiled_solution.py"

    def verify(
        self,
        *,
        task_id: str,
        perturbation: PerturbationSpec,
        require_semantic_judge: bool = False,
    ) -> tuple[bool, str]:
        """Run deterministic gold-solution check (+ semantic judge for paraphrases)."""
        if require_semantic_judge and perturbation.instruction_override:
            orig = str(perturbation.params.get("original_instruction") or "")
            if not orig or self.meta_call_fn is None:
                return False, "missing original_instruction or meta_call_fn for semantic equivalence check"
            sem_ok, sem_reason = _verify_bidirectional_semantics(orig, perturbation.instruction_override, self.meta_call_fn)
            if not sem_ok:
                return False, f"semantic equivalence failed: {sem_reason}"

        gold_path = self._gold_solution_path(task_id)
        if not gold_path.is_file():
            return False, f"gold compiled_solution.py missing for {task_id}"
        gold_code = gold_path.read_text(encoding="utf-8")

        exp_name = f"caho_valgate_{task_id}_{uuid.uuid4().hex[:8]}"
        with self.server_pool.lease() as env_url:
            try:
                grade.post(env_url, "/initialize", {"task_id": task_id, "experiment_name": exp_name})
                if perturbation.operator_preamble:
                    pre_out = grade.post(env_url, "/execute", {"task_id": task_id, "code": perturbation.operator_preamble})
                    pre_text = str(pre_out.get("output") if isinstance(pre_out, dict) else pre_out or "")
                    if "Traceback (most recent call last)" in pre_text:
                        return False, f"operator preamble raised exception: {pre_text[-300:]}"

                # Execute the official compiled_solution.py against the perturbed REPL environment.
                runner_code = gold_code + "\nsolution(apis, requester)\n"
                sol_out = grade.post(env_url, "/execute", {"task_id": task_id, "code": runner_code})
                sol_text = str(sol_out.get("output") if isinstance(sol_out, dict) else sol_out or "")
                if "Traceback (most recent call last)" in sol_text:
                    return False, "gold solution raised exception under perturbation"

                ev = grade.post(env_url, "/evaluate", {"task_id": task_id, "suppress_errors": True})
                passed = bool(ev.get("success", False))
                n_pass = len(ev.get("passes") or [])
                n_total = n_pass + len(ev.get("failures") or [])
                if not passed:
                    return False, f"gold solution failed evaluation under perturbation ({n_pass}/{n_total})"
                return True, f"gold solution passed 100% ({n_pass}/{n_total})"
            except Exception as exc:  # noqa: BLE001
                return False, f"validity gate error: {type(exc).__name__}: {exc}"
            finally:
                try:
                    grade.post(env_url, "/close", {"task_id": task_id})
                except Exception:
                    pass
