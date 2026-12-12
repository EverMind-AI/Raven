"""Screen a frozen Raven Works physics prompt on one failed development question."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

from caho.blue_team.target_probability import TargetProbabilityConfig, evaluate_l1_target_probability
from caho.runtime.evaluator import read_cached_trace
from caho.types import Checkpoint, ExecutionTrace, RepairCandidate
from raven.ops import harness_dataset
from raven.ops.harness_jobs import write


def option_set(answer: str) -> set[str] | None:
    text = answer.strip().upper()
    if re.fullmatch(r"[A-D](?:[\s,;]*[A-D])*", text):
        return set(re.findall(r"[A-D]", text))
    return None


def grade(trace: ExecutionTrace, response: str, expected: set[str]) -> None:
    actual = option_set(response)
    trace.final_response = response
    trace.num_tests = 4
    if actual is None:
        trace.pass_count = 0
        trace.evaluation_failures = [{"code": "invalid_format"}]
    else:
        trace.pass_count = 4 - len(actual ^ expected)
        trace.evaluation_failures = [
            {"code": label, "count": len(letters)}
            for label, letters in (("missed_options", expected - actual), ("extra_options", actual - expected))
            if letters
        ]
    trace.success = actual == expected
    trace.loss = float(not trace.success)
    trace.partial_loss = 1 - trace.pass_count / trace.num_tests


class PhysicsEvaluator:
    def __init__(self, cases, model, prompts, concurrency=4, *, infra_retries=0, progress=None, grader=grade):
        self.grader = grader
        self.cases = cases
        self.model = model
        self.prompts = prompts
        self.concurrency = concurrency
        self.infra_retries = infra_retries
        self.progress = progress

    async def _trial(self, item, commit_sha, harness_id):
        task = item["task_id"]
        if task not in self.cases or item["mode"] != "normal" or item.get("perturbation") is not None:
            raise ValueError("Physics evaluation requires an unperturbed question in the active split.")
        request, expected = self.cases[task]
        trace = ExecutionTrace(task, harness_id, commit_sha, False, False, 1.0, 1.0, rng_seed=item["rng_seed"])
        started = time.monotonic()
        try:
            response = await asyncio.wait_for(
                harness_dataset.run_model(
                    self.model,
                    self.prompts[commit_sha],
                    request,
                    harness_dataset.DatasetReader({}),
                ),
                timeout=420,
            )
        except harness_dataset.EmptyModelResponseError:
            self.grader(trace, "", expected)
        except (TimeoutError, ConnectionError, RuntimeError) as exc:
            trace.infra_error = type(exc).__name__
        else:
            self.grader(trace, response, expected)
        trace.elapsed_s = time.monotonic() - started
        if trace.infra_error is None:
            trace.checkpoints.append(
                Checkpoint(
                    step_idx=0,
                    module_name="action",
                    agent_state={"task_id": task},
                    env_snapshot_id=hashlib.sha256(request.encode()).hexdigest(),
                    module_output={"answer": trace.final_response},
                    rng_seed=trace.rng_seed,
                )
            )
        return trace

    def evaluate_batch(
        self, *, commit_sha, harness_id, items, out_dir, experiment, reuse_existing=False, max_infra_retries=None,
    ):
        retries = self.infra_retries if max_infra_retries is None else max_infra_retries
        out_dir.mkdir(parents=True, exist_ok=True)

        async def evaluate():
            slots = asyncio.Semaphore(self.concurrency)

            completed = 0

            def advance(trace):
                nonlocal completed
                completed += 1
                if self.progress:
                    self.progress(experiment, completed, len(items))
                return trace

            if self.progress:
                self.progress(experiment, 0, len(items))

            async def run(item):
                path = out_dir / (item["tag"] + ".json")
                if reuse_existing:
                    trace = read_cached_trace(path, commit_sha=commit_sha, item=item)
                    if trace is not None:
                        return advance(trace)
                async with slots:
                    for _ in range(retries + 1):
                        trace = await self._trial(item, commit_sha, harness_id)
                        if trace.infra_error is None:
                            break
                    write(path, trace.to_dict())
                    return advance(trace)

            return await asyncio.gather(*(run(item) for item in items))

        return asyncio.run(evaluate())


def screen(pilot: Path, task: str, parent_arm: str, candidate_prompt: str, out: Path) -> dict:
    protocol = json.loads((pilot / "protocol.json").read_bytes())
    development = json.loads((pilot / "development-questions.json").read_bytes())
    keys = json.loads((pilot / "development-scoring-key.json").read_bytes())
    rows = [row for row in development if row["id"] == task]
    if (
        not re.fullmatch(r"P[0-9]+", task)
        or len(rows) != 1
        or set(rows[0]["options"]) != set("ABCD")
        or int(task[1:]) not in protocol["split_row_numbers"]["development"]
        or int(task[1:]) in protocol["split_row_numbers"]["heldout"]
    ):
        raise ValueError("Select one question from the registered development split.")
    expected = option_set(keys[task]["gold"])
    if expected is None:
        raise ValueError("Invalid development scoring key.")
    parent_prompt = protocol[{"raw": "baseline", "manual": "manual"}[parent_arm]]
    parent, child = (hashlib.sha256(text.encode()).hexdigest() for text in (parent_prompt, candidate_prompt))
    if not candidate_prompt.strip() or parent == child:
        raise ValueError("Provide a nonempty candidate distinct from the parent.")
    observation = json.loads((pilot / "answers" / "development" / parent_arm / f"{task}.json").read_bytes())
    if observation["id"] != task or observation["instructions_sha256"] != parent or observation.get("infra_error"):
        raise ValueError("The discovery observation must come from this parent and development task.")
    target = ExecutionTrace(task, parent_arm, parent, False, False, 1.0, 1.0)
    grade(target, observation["response"], expected)
    if target.success:
        raise ValueError("Select a development task the frozen parent failed.")
    question = rows[0]
    request = "\n".join(
        [question["question"], *(f"{k}. {question['options'][k]}" for k in "ABCD"), protocol["output_contract"]]
    )
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    write(
        out / "manifest.json",
        dict(
            task=task,
            model=protocol["weak"],
            source_revision=protocol["source_revision"],
            source_sha256=protocol["source_sha256"],
            parent_sha256=parent,
            candidate_sha256=child,
            parent_instructions=parent_prompt,
            candidate_instructions=candidate_prompt,
            request=request,
            metric="exact_option_set",
            pair_ids="independent provider calls without a provider RNG seed",
        ),
    )
    write(out / "discovery.json", target.to_dict())
    evaluator = PhysicsEvaluator(
        {task: (request, expected)}, protocol["weak"], {parent: parent_prompt, child: candidate_prompt}
    )
    candidate = RepairCandidate("candidate", "prompt", parent, child, [], "", "", True)
    evidence, _ = evaluate_l1_target_probability(
        evaluator=evaluator,
        candidate=candidate,
        target=target,
        parent_sha=parent,
        out_dir=out,
        config=TargetProbabilityConfig(),
    )
    write(out / "result.json", evidence)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--parent-arm", choices=("manual", "raw"), default="manual")
    parser.add_argument(
        "--candidate", type=Path, required=True, help="UTF-8 file containing only the candidate instructions"
    )
    parser.add_argument("--out", type=Path, required=True, help="New private directory for this screen")
    args = parser.parse_args()
    evidence = screen(args.pilot, args.task, args.parent_arm, args.candidate.read_text(encoding="utf-8"), args.out)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
