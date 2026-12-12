"""Durable run conversations and atomic delivery of editor guidance at round boundaries."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

from raven.ops.harness_jobs import lookup, status, write
from raven.ops.harness_models import role_models
from raven.ops.harness_progress import progress


@contextmanager
def _locked(directory):
    import fcntl

    with (directory / "coach.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "coach.json"
        state = json.loads(path.read_bytes()) if path.exists() else {"round": 0, "messages": []}
        yield state


def goal_at(directory, record, index=None):
    with _locked(directory) as state:
        if index is None:
            index = state["round"]
        return state.get("inputs", {}).get(str(index), {}).get("goal", record.get("optimization_goal", ""))


def round_input(directory: Path, index: int, initial_goal: str) -> dict:
    with _locked(directory) as state:
        frozen = state.setdefault("inputs", {})
        if str(index) in frozen:
            return frozen[str(index)]
        goal = initial_goal
        state["round"] = index
        requirements = []
        for message in state["messages"]:
            if message["kind"] == "direction" and message["target_round"] <= index:
                message.setdefault("read_round", index)
                requirements.append(message["text"])
            if message["kind"] == "goal" and message["target_round"] <= index:
                message.setdefault("read_round", index)
                goal = message["text"]
        frozen[str(index)] = {"goal": goal, "direction": "\n".join(requirements)}
        write(directory / "coach.json", state)
        return frozen[str(index)]


def begin_round(directory: Path, index: int) -> str:
    return round_input(directory, index, "")["direction"]


def _next(record, state):
    limit = record.get("max_rounds", 1 if record["mode"] == "smoke" else 2)
    index = state["round"] + 1
    if (
        record.get("coach_enabled")
        and record["phase"] not in ("done", "failed", "trying", "stopped")
        and index <= limit
    ):
        return index
    return None


def read(job):
    directory = lookup(job)
    with _locked(directory) as state:
        return {"messages": state["messages"], "next_round": _next(status(directory), state)}


async def send(job, kind, text, request_id, *, model=None, expected_round=None):
    import fcntl

    from raven.ops.harness_dataset import DatasetReader, run_model
    from raven.providers.call_record import scrub_credentials

    directory = lookup(job)
    text = text.strip()
    if len(text) > 4000:
        raise ValueError("Coach messages can contain up to 4000 characters.")
    if not text:
        raise ValueError("Enter a message.")
    with _locked(directory) as state:
        record = status(directory)
        messages = state["messages"]
        if any(m["id"] == request_id for m in messages):
            return {"messages": messages, "next_round": _next(record, state)}
        message = dict(id=request_id, kind=kind, text=text)
        if kind in ("direction", "goal"):
            target = _next(record, state)
            if target is None:
                raise ValueError("There is no upcoming generation round for this run.")
            if expected_round is not None and target != expected_round:
                raise ValueError("The round has started. Review the next available round.")
            message["target_round"] = target
            messages.append(message)
            write(directory / "coach.json", state)
            return {"messages": messages, "next_round": target}
    # A long provider call must never hold the worker's round-boundary lock.
    with (directory / "coach-question.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Coach is answering another question. Try again shortly.") from None
        snapshot = read(job)
        if any(m["id"] == request_id for m in snapshot["messages"]):
            return snapshot
        evidence = {
            k: record[k]
            for k in (
                "phase",
                "mode",
                "goal",
                "optimization_goal",
                "max_rounds",
                "rounds",
                "baseline",
                "score",
                "heldout",
                "timeline",
                "error",
            )
            if k in record
        }
        evidence["optimization_goal"] = goal_at(directory, record)
        evidence.update(
            progress=progress(directory, record),
            training=len(record["train"]),
            held_out=len(record["dev"]),
            files=len(record.get("files", [])),
        )
        from raven.ops.harness_rounds import inspect

        details = inspect(directory, record)
        evidence["round_reports"] = [{**r, "examples": r["examples"][:3]} for r in details["rounds"][-4:]]
        evidence["eta_minutes"] = details["eta"]
        if record.get("output"):
            evidence["worker_output_excerpt"] = record["output"][:8000]
        prompt = json.dumps(dict(run=evidence, history=snapshot["messages"][-12:], question=text), ensure_ascii=False)
        try:
            message["reply"] = await run_model(
                model or role_models(record)[0],
                "You are the Coach for this Harness run. Answer in the user's language, using the supplied "
                "run evidence. Distinguish measured results from suggestions. Explain unknowns. "
                "Questions cannot change the run. Only a separately submitted direction reaches the editor.",
                prompt,
                DatasetReader({}),
            )
        except Exception as exc:
            raise ValueError(scrub_credentials(str(exc))[:300]) from None
        with _locked(directory) as state:
            state["messages"].append(message)
            write(directory / "coach.json", state)
            return {"messages": state["messages"], "next_round": _next(status(directory), state)}


async def preview_goal(model, task, goal, files):
    from raven.ops.harness_dataset import DatasetReader, run_model
    from raven.providers.call_record import scrub_credentials

    if not task.strip() and not goal.strip():
        raise ValueError("Describe the task or goal first.")
    try:
        result = await run_model(
            model,
            "Help the user clarify their Harness goal before generation. In the user's "
            "language, restate their intended outcome as a short editable goal. Preserve "
            "their priorities. Only use the supplied task, goal and filenames. Do not claim "
            "to have inspected files or verified answers. Return only the proposed goal.",
            json.dumps(dict(task=task, goal=goal, files=files), ensure_ascii=False),
            DatasetReader({}),
        )
        return {"goal": result[:4000]}
    except Exception as exc:
        raise ValueError(scrub_credentials(str(exc))[:300]) from None
