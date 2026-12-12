"""Run prompt-only physics evolution through the shared CAHO promotion gates."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import time
from pathlib import Path

from caho.blue_team.gatekeeper import CAHOGatekeeper
from caho.blue_team.target_probability import TargetProbabilityConfig
from caho.blue_team.targets import localize_targets
from caho.eval_physics import PhysicsEvaluator, option_set
from caho.run_caho import _run_trials, l2b_k_for_round
from caho.types import ExecutionTrace, RepairCandidate
from raven.ops import harness_coach, harness_control, harness_dataset, harness_rounds
from raven.ops.harness_jobs import save_job, write


def physics_protocol():
    return json.loads((Path(__file__).with_name("configs") / "physics_mcq_split.json").read_bytes())


def prepare(directory: Path, uploads: Path) -> tuple[list[str], list[str]]:
    files = list(uploads.iterdir())
    tables = [p for p in files if p.suffix.lower() == ".csv"]
    manifests = [p for p in files if p.suffix.lower() == ".json"]
    if len(tables) != 1 or len(manifests) > 1 or len(files) != len(tables) + len(manifests):
        raise ValueError("Select a physics CSV and optionally one split protocol JSON.")
    protocol = json.loads(manifests[0].read_bytes()) if manifests else physics_protocol()
    return prepare_physics(directory, tables[0].read_bytes(), protocol)


def prepare_physics(directory, data, protocol):
    if not isinstance(protocol, dict) or hashlib.sha256(data).hexdigest() != protocol.get("source_sha256"):
        raise ValueError("The CSV digest must match the frozen split protocol. Supply its protocol JSON.")
    parent = protocol.get("manual") or protocol.get("baseline")
    contract = protocol.get("output_contract")
    if not all(isinstance(text, str) and text.strip() for text in (parent, contract)):
        raise ValueError("The split protocol needs baseline instructions and an output_contract.")
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    splits = protocol.get("split_row_numbers")
    if not isinstance(splits, dict):
        raise ValueError("Missing split_row_numbers in the physics protocol.")
    seen = set()
    questions = {}
    result = {}
    for split in ("development", "heldout"):
        numbers = splits.get(split)
        if not isinstance(numbers, list) or not numbers:
            raise ValueError(f"Provide a nonempty {split} split.")
        cases = {}
        for n in numbers:
            if type(n) is not int or not 1 <= n <= len(rows) or n in seen:
                raise ValueError("Physics splits require disjoint, unique, one-based CSV row numbers.")
            row = rows[n - 1]
            fields = [row.get("Question"), *(row.get("Option_" + k) for k in "ABCD")]
            gold = option_set(row.get("Answer") or "")
            if not all(isinstance(field, str) and field.strip() for field in fields) or not gold:
                raise ValueError(f"Invalid question, options or gold answer at row {n}.")
            ident = " ".join(fields[0].casefold().split())
            if ident in questions and questions[ident] != split:
                raise ValueError("A question occurs on both sides of the physics split.")
            questions[ident] = split
            seen.add(n)
            request = "\n".join([fields[0], *(f"{k}. {v}" for k, v in zip("ABCD", fields[1:])), contract])
            cases[f"P{n:03}"] = {"request": request, "gold": "".join(sorted(gold))}
        result[split] = cases
    return freeze(directory, result, protocol, parent)


def freeze(directory, result, protocol, parent):
    private = directory / "physics"
    private.mkdir(mode=0o700)
    for split, cases in result.items():
        write(private / f"{split}.json", cases)
    write(private / "protocol.json", protocol)
    write(directory / "seed.json", {"instructions": parent, "output": ""})
    return list(result["development"]), list(result["heldout"])


def read_cases(directory, split):
    data = harness_rounds.load(directory / "physics" / f"{split}.json")
    return {
        task: (case["request"], case["answer"] if "answer" in case else set(case["gold"]))
        for task, case in data.items()
    }


def digest(instructions):
    return hashlib.sha256(instructions.encode()).hexdigest()


def measure(evaluator, sha, where, k=1):
    trials, _ = _run_trials(
        evaluator=evaluator,
        commit_sha=sha,
        harness_id=sha,
        task_ids=list(evaluator.cases),
        k=k,
        out_dir=where,
        experiment=where.name,
    )
    valid = [t for runs in trials.values() for t in runs if t.infra_error is None]
    score = sum(t.success for t in valid) / len(valid) if valid else None
    return {tid: runs[0] for tid, runs in trials.items()}, score, len(valid)


def edit(record, attempt_dir, target, request, instructions, settings, feedback):
    path = attempt_dir / "candidate.json"
    if not path.exists():
        subject = record.get("catalog_dataset", "science_physics").removeprefix("science_").partition(".")[0]
        evidence = dict(
            goal=record["goal"],
            preferences=settings,
            parent=instructions,
            question=request,
            worker_answer=target.final_response,
            errors=target.evaluation_failures,
            previous_attempts=feedback,
        )
        result = asyncio.run(
            harness_dataset.run_model(
                record["strong_model"],
                "Revise the parent operating instructions to repair the training failure. "
                f"Return only reusable instructions for the {subject} worker. Avoid question IDs and instance-specific answers.",
                json.dumps(evidence, ensure_ascii=False),
                harness_dataset.DatasetReader({}),
                tool_iterations=record.get("tool_iterations"),
            )
        )
        write(path, dict(instructions=result, parent=digest(instructions), target=target.task_id))
    frozen = harness_rounds.load(path)
    if frozen["parent"] != digest(instructions) or frozen["target"] != target.task_id:
        raise ValueError("The frozen edit belongs to another parent or task.")
    return frozen["instructions"]


def attempt(directory, record, index, number, root, state, before, evaluator, gate, settings, feedback, k):
    saved = harness_rounds.load(root / "outcome.json")
    if saved:
        return saved
    parent = state["instructions"]
    parent_sha = digest(parent)
    failures = [t for t in before.values() if t.infra_error is None and not t.success]
    target = failures[(index + number - 2) % len(failures)] if failures else None
    decision = None
    candidates = []
    after = {}
    instructions, version, score, anchors = parent, state["version"], state["score"], state["anchors"]
    previous_score = score
    if target:
        record.update(phase="editing", rounds=index)
        save_job(directory, record)
        child = edit(record, root, target, evaluator.cases[target.task_id][0], parent, settings, feedback)
        sha = digest(child)
        evaluator.prompts[sha] = child
        valid = bool(child.strip()) and sha != parent_sha
        candidate = RepairCandidate(
            f"r{index}_a{number}",
            "prompt",
            parent_sha,
            sha,
            ["instructions"],
            "",
            "",
            valid,
            "" if valid else "empty or unchanged prompt",
        )
        candidates = [candidate]
        cf = localize_targets(
            [(None, target)],
            localizer=None,
            parent_sha=parent_sha,
            harness_id=version,
            out_dir=root,
            adaptive_slots=False,
            fragility_map={},
        )[0].cf
        record["phase"] = "evaluating"
        save_job(directory, record)
        decision, new, _ = gate.evaluate_and_decide(
            round_idx=index,
            candidates=candidates,
            failing_trace=target,
            cf=cf,
            clean_task_ids=list(evaluator.cases),
            baseline_clean_traces=before,
            adv_samples=[],
            baseline_clean_loss=1 - score,
            baseline_adv_loss=0,
            baseline_cost=0,
            out_dir=root / "gatekeeper",
            baseline_commit_sha=parent_sha,
            baseline_trials_dir=directory / anchors,
            k_val=k,
        )
        write(root / "decision.json", decision.to_dict())
        if decision.accepted:
            instructions, version, after = child, f"H_{index}", new
            score, previous_score = 1 - decision.clean_loss_after, 1 - decision.clean_loss_before
            anchors = str(Path(decision.l2b_dir).relative_to(directory))
    report = harness_rounds.graded_report(before, after, decision, candidates, version, previous_score, score, None)
    sample = next(iter(after.values() if after else before.values()))
    saved = dict(
        instructions=instructions,
        output=sample.final_response,
        anchors=anchors,
        version=version,
        score=score,
        report=report,
    )
    write(root / "outcome.json", saved)
    return saved


def generate(directory: Path, record: dict):
    from caho.science_tasks import grader_for

    grade_science = grader_for(record.get("catalog_dataset"))
    train = read_cases(directory, "development")
    protocol = harness_rounds.load(directory / "physics/protocol.json")
    seed = harness_rounds.load(directory / "seed.json")
    parent_sha = digest(seed["instructions"])

    def progress(name, completed, total):
        write(
            directory / "batch.json",
            dict(
                name=name,
                completed=completed,
                total=total,
                updated=time.time(),
                round=harness_control.state(directory).get("round", 0),
            ),
        )

    evaluator = PhysicsEvaluator(
        train,
        record["weak_model"],
        {parent_sha: seed["instructions"]},
        infra_retries=2,
        progress=progress,
        grader=grade_science,
    )
    work = directory / "graded"
    smoke = record["mode"] == "smoke"
    gate = CAHOGatekeeper(
        evaluator=evaluator,
        use_fork_replay=False,
        r_clean_anchors=1 if smoke else 5,
        l1_target_probability=TargetProbabilityConfig(),
    )
    baseline = work / "baseline"
    record["phase"] = "baseline"
    save_job(directory, record)
    initial_path = work / "initial.json"
    initial = harness_rounds.load(initial_path)
    if initial is None:
        traces, score, count = measure(evaluator, parent_sha, baseline)
        if score is None:
            raise RuntimeError("No valid development trials; check the execution model.")
        initial = dict(score=score, valid=count, traces={t: trace.to_dict() for t, trace in traces.items()})
        write(initial_path, initial)
    score, count = initial["score"], initial["valid"]
    record.update(base=parent_sha, baseline=score, valid=count)
    state = dict(**seed, report={}, anchors=str(baseline.relative_to(directory)), version="H_0", score=score)
    saved = harness_rounds.checkpoints(directory)
    if saved:
        state = harness_rounds.load(saved[-1])
    rounds = record["max_rounds"]
    for index in range(len(saved) + 1, rounds + 1):
        if state["report"].get("outcome") in {"retained", "no_target"} or not harness_control.begin(directory, index):
            break
        started = time.time()
        parent = digest(state["instructions"])
        evaluator.prompts[parent] = state["instructions"]
        round_dir = work / f"round_{index:02}"
        round_dir.mkdir(exist_ok=True)
        discovery = round_dir / "discovery.json"
        frozen = harness_rounds.load(discovery)
        if frozen is None:
            if state["anchors"] == str(baseline.relative_to(directory)):
                frozen = initial["traces"]
            else:
                traces, _, _ = measure(evaluator, parent, directory / state["anchors"])
                frozen = {tid: trace.to_dict() for tid, trace in traces.items()}
            write(discovery, frozen)
        before = {tid: ExecutionTrace.from_dict(trace) for tid, trace in frozen.items()}
        settings = harness_coach.round_input(directory, index, record.get("optimization_goal", ""))
        k = l2b_k_for_round(index, max_rounds=rounds, every=5, k_default=1, k_periodic=1 if smoke else 3)
        feedback = []
        for number in range(1, (1 if smoke else 3) + 1):
            root = round_dir / f"attempt_{number:02}"
            root.mkdir(parents=True, exist_ok=True)
            result = attempt(
                directory, record, index, number, root, state, before, evaluator, gate, settings, feedback, k
            )
            report = result["report"]
            if report["outcome"] != "retained":
                break
            feedback.append(report["reason"])
        state = result
        if report["outcome"] == "accepted" and not smoke and (index % 5 == 0 or index == rounds):
            record["phase"] = "heldout"
            save_job(directory, record)
            sha = digest(state["instructions"])
            blind = PhysicsEvaluator(
                read_cases(directory, "heldout"),
                record["weak_model"],
                {sha: state["instructions"]},
                infra_retries=2,
                progress=progress,
                grader=grade_science,
            )
            _, report["heldout"], n = measure(blind, sha, root / "heldout", k)
            write(
                root / "heldout_summary.json",
                dict(sha256=sha, score=report["heldout"], valid=n, total=k * len(blind.cases)),
            )
        harness_rounds.publish(directory, index, started, **state)
    record.update(
        rounds=len(harness_rounds.checkpoints(directory)), score=state["score"], selected=digest(state["instructions"])
    )
    record.pop("heldout", None)
    for checkpoint in reversed(harness_rounds.checkpoints(directory)):
        saved = harness_rounds.load(checkpoint)
        if saved["version"] != state["version"]:
            break
        if saved["report"].get("heldout") is not None:
            record["heldout"] = saved["report"]["heldout"]
            break
    harness_dataset.package(
        directory, record, state["instructions"], state["output"], output_contract=protocol["output_contract"]
    )
