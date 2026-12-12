"""Published round evidence and private restart checkpoints, committed together."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import tarfile
import time
from functools import lru_cache
from pathlib import Path

from raven.ops.harness_jobs import write


def load(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def checkpoint(directory, index):
    return load(directory / "checkpoints" / f"{index:04}.json")


def checkpoints(directory):
    return sorted((directory / "checkpoints").glob("[0-9][0-9][0-9][0-9].json"))


@lru_cache(maxsize=160)
def _read_report(path, modified, size):
    return load(path)["report"]


def report_at(path):
    stat = path.stat()
    return _read_report(path, stat.st_mtime_ns, stat.st_size)


def publish(directory, index, started, report, **private):
    dest = directory / "checkpoints"
    dest.mkdir(exist_ok=True, mode=0o700)
    finished = time.time()
    round_settings = load(directory / "coach.json", {}).get("inputs", {}).get(str(index), {})
    if round_settings.get("goal"):
        report["optimization_goal"] = round_settings["goal"]
    report.update(index=index, finished=finished, duration=max(0, finished - started))
    write(dest / f"{index:04}.json", dict(report=report, **private))


def file_round(directory, index, started, goal, previous, instructions, output):
    report = dict(
        outcome="ungraded",
        candidates=1,
        version=f"R{index}",
        examples=[
            dict(
                task=goal,
                before=previous[:1200] if previous is not None else None,
                after=output[:1200],
                result="ungraded",
            )
        ],
    )
    publish(directory, index, started, report, instructions=instructions, output=output)


def _sample(trace):
    if trace is None:
        return None
    if trace.infra_error:
        return None
    result = f"{trace.pass_count}/{trace.num_tests}"
    excerpt = (trace.final_response or "").strip()
    return result + (" · " + excerpt[:300] if excerpt else "")


def graded_report(before, after, decision, candidates, version, previous_score, score, heldout):
    examples = []
    compared_candidate = None
    if decision and not decision.accepted and decision.l2b_dir:
        from caho.types import ExecutionTrace

        compared_candidate = decision.l2b_candidate_id
        after = {}
        for path in Path(decision.l2b_dir).glob("clean_*_k0.json"):
            trace = ExecutionTrace.from_dict(load(path))
            after[trace.task_id] = trace
    for tid, old in before.items():
        new = after.get(tid) if decision and (decision.accepted or compared_candidate) else None
        if old.infra_error or (new and new.infra_error):
            result = "unavailable"
        elif new is None:
            result = "previous_pass" if old.success else "previous_fail"
        elif new.success != old.success:
            result = "fixed" if new.success else "regressed"
        else:
            result = "still_pass" if new.success else "still_fail"
        examples.append(dict(task=tid, before=_sample(old), after=_sample(new), result=result))
    priority = ["regressed", "fixed", "still_fail", "previous_fail", "unavailable", "still_pass", "previous_pass"]
    examples.sort(key=lambda e: priority.index(e["result"]))
    return dict(
        outcome=("accepted" if decision.accepted else "retained") if decision else "no_target",
        candidates=len(candidates),
        version=version,
        before=previous_score,
        after=score,
        heldout=heldout,
        reason=decision.reason if decision else "",
        examples=examples,
        compared_candidate=compared_candidate,
    )


def native_round(directory, work, index, started, state, before, after, decision, candidates, heldout, previous_score):
    report = graded_report(
        before, after, decision, candidates, state.current_harness_id, previous_score, 1 - state.clean_loss, heldout
    )
    publish(
        directory,
        index,
        started,
        report,
        sha=state.current_commit_sha,
        work=work.name,
        native_state=load(work / "state.json"),
        pool=load(work / "adv_pool.json"),
    )


def work_path(directory, record):
    return directory / (
        record.get("attempt_name", directory.name) + ("_smoke" if record.get("mode") == "smoke" else "")
    )


def legacy(directory, record):
    """Old AppWorld telemetry identifies the actual selected commit even for a rejected edit."""
    work = work_path(directory, record)
    path = work / "telemetry.jsonl"
    if record.get("controls"):
        return []
    if record.get("dataset") == "files":
        index = record.get("rounds")
        if index and record.get("sha256") and (directory / "harness.tar.gz").is_file():
            return [
                dict(
                    report=dict(
                        index=index,
                        version=f"R{index}",
                        outcome="ungraded",
                        candidates=1,
                        examples=[
                            dict(task=record.get("goal", ""), result="ungraded", after=record.get("output", "")[:1200])
                        ],
                    )
                )
            ]
        return []
    if not path.exists():
        return []
    stat = path.stat()
    return _legacy_native(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=32)
def _legacy_native(path, modified, size):
    rows = []
    work = path.parent
    previous = "H_0"
    with path.open("rb") as fp:
        for line in fp:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") != "round_summary":
                continue
            gate = event.get("gate") or {}
            report = dict(
                index=event["round"],
                outcome="accepted" if gate.get("accepted") else "retained",
                candidates=len(event.get("selected_strategies", [])),
                version=event["harness_id"],
                after=event.get("val_acc"),
                heldout=event.get("test_acc"),
                reason=gate.get("reason", ""),
                examples=[],
            )
            if gate.get("clean_loss_before") is not None:
                report["before"] = 1 - gate["clean_loss_before"]
            # Recover seed-zero observations when the older worker retained its anchors.
            # Only use task IDs from the recorded repair targets.
            version = report["version"]
            ids = dict.fromkeys(t["task_id"] for t in event.get("repair_targets", []) if t.get("task_id"))
            for task in ids:
                if Path(task).name != task or Path(version).name != version or Path(previous).name != previous:
                    continue

                def observation(which):
                    trace = load(work / "clean_anchors" / which / f"clean_{task}_k0.json")
                    if not trace or trace.get("infra_error"):
                        return None
                    text = f"{trace.get('pass_count', 0)}/{trace.get('num_tests', 0)}"
                    return trace.get("success"), text + " " + str(trace.get("final_response") or "")[:300]

                old = observation(previous)
                new = observation(version) if gate.get("accepted") else None
                if old:
                    result = (
                        ("still_pass" if old[0] else "still_fail")
                        if new and new[0] == old[0]
                        else (
                            ("fixed" if new[0] else "regressed")
                            if new
                            else ("previous_pass" if old[0] else "previous_fail")
                        )
                    )
                    report["examples"].append(
                        dict(task=task, before=old[1], after=new[1] if new else None, result=result)
                    )
            previous = version
            rows.append(dict(report=report, sha=event["commit_sha"]))
    return rows


def selected(directory, record, index):
    snap = checkpoint(directory, index)
    if snap:
        return snap
    for item in legacy(directory, record):
        if item["report"]["index"] == index:
            if record.get("dataset") == "files":
                archive = directory / "harness.tar.gz"
                with archive.open("rb") as fp:
                    if hashlib.file_digest(fp, "sha256").hexdigest() != record["sha256"]:
                        raise ValueError("Checkpoint package checksum mismatch.")
                    fp.seek(0)
                    with tarfile.open(fileobj=fp) as tar:
                        spec = json.load(tar.extractfile("harness-version.json"))
                return dict(**item, instructions=spec["instructions"], output=record.get("output", ""))
            return item
    raise ValueError("This round has no saved version.")


def estimate(record, reports, timing, historical=()):
    if record["phase"] in {"done", "failed", "paused", "stopped", "trying"}:
        return None
    durations = [r["duration"] for r in reports if r.get("duration", 0) > 0]
    limit = record.get("max_rounds", 1 if record.get("mode") == "smoke" else 2)
    remaining = limit - len(reports)
    if remaining <= 0:
        return None
    if durations or historical:
        duration = statistics.median(durations or historical)
        basis = "observed" if durations else "history"
    else:
        duration = 120 if record.get("dataset") == "files" else 90 * max(3, len(record.get("train", [])))
        basis = "rough"
    elapsed = (
        max(0, time.time() - timing["started"])
        if timing.get("round", 0) > len(reports) and timing.get("started")
        else 0
    )
    # Avoid a zero-minute countdown when the current round exceeds earlier runs.
    left = duration * (remaining - 1) + max(duration * 0.25, duration - elapsed)
    return dict(low=max(1, math.floor(left * 0.5 / 60)), high=max(2, math.ceil(left * 2 / 60)), basis=basis)


def inspect(directory, record):
    from raven.ops.harness_control import state

    saved = checkpoints(directory)
    reports = [report_at(p) for p in saved] if saved else [s["report"] for s in legacy(directory, record)]
    timing = state(directory)
    # Prefer this run. For a cold start use completed runs on the same data source, roles and workload.
    history = []
    if record["phase"] not in {"done", "failed", "paused", "stopped", "trying"} and not reports:
        for path in sorted(directory.parent.glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            if path.parent == directory:
                continue
            other = load(path)
            if all(
                record.get(k) == other.get(k)
                for k in ("dataset", "strong_model", "weak_model", "train", "dev", "files", "candidates", "evaluation")
            ):
                history.extend(report_at(p)["duration"] for p in checkpoints(path.parent)[-3:])
                if len(history) >= 3:
                    break
    batch = load(directory / "batch.json")
    if batch and (
        batch.get("round") != timing.get("round", 0)
        or record["phase"] in {"done", "failed", "paused", "stopped", "trying"}
    ):
        batch = None
    return dict(
        rounds=reports,
        eta=estimate(record, reports, timing, history),
        command=timing.get("command"),
        stop_after=timing.get("stop_after"),
        batch=batch,
    )


def restore_native(directory, record, work):
    """Resume in a fresh scratch directory. Only completed state and reusable clean traces cross attempts."""
    import shutil

    work.mkdir(parents=True, exist_ok=True)
    saved = checkpoints(directory)
    snapshot = load(saved[-1]) if saved else {}
    if snapshot.get("native_state"):
        state = snapshot["native_state"]
        if "failed_round_attempts" not in state and snapshot["report"].get("outcome") == "no_target":
            state["current_round"] = snapshot["report"]["index"]
        write(work / "state.json", state)
    if snapshot.get("pool") is not None:
        write(work / "adv_pool.json", snapshot["pool"])
    previous = directory / (record["previous_attempt"] + ("_smoke" if record["mode"] == "smoke" else ""))
    committed = directory / snapshot["work"] if snapshot else previous
    for version in {"H_0", snapshot.get("report", {}).get("version", "H_0")}:
        for source in (committed, previous):
            src = source / "clean_anchors" / version
            if src.is_dir():
                shutil.copytree(src, work / "clean_anchors" / version, dirs_exist_ok=True)
    return snapshot.get("report", {})
