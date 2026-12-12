"""Apply a retained round to a fresh input, independently of generation history."""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from raven.ops import harness_dataset as dataset
from raven.ops import harness_jobs as jobs
from raven.ops import harness_rounds as rounds


def history(directory):
    results = []
    for path in (directory / "samples").glob("*/result.json"):
        row = rounds.load(path)
        if row["phase"] == "running":
            with (path.parent / "worker.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    row = rounds.load(path)
                    if row["phase"] == "running":
                        row.update(phase="failed", error="The sample worker exited before finishing.")
                        jobs.write(path, row)
        results.append(row)
    return sorted(results, key=lambda row: row["created"], reverse=True)


def start(id, request_id, round_index, task, files, compare):
    from raven.config.loader import load_config

    directory = jobs.lookup(id)
    if not jobs.ID.fullmatch(request_id):
        raise ValueError("Invalid sample request ID.")
    sample = directory / "samples" / request_id
    if (sample / "result.json").is_file():
        return {"id": request_id}
    with jobs._lock() as lock:
        record = rounds.load(directory / "job.json")
        if record["phase"] != "done":
            raise ValueError("Finish generation before testing a new sample.")
        selected = rounds.selected(directory, record, round_index)
        task = task.strip()
        if record.get("dataset") == "files":
            if not (task or files):
                raise ValueError("Supply a new task or upload a new sample.")
            task = task or record["goal"]
        else:
            if (
                files
                or not re.fullmatch(r"[a-f0-9]{7}_[0-9]+", task)
                or not (jobs.environment() / "data/tasks" / task).is_dir()
            ):
                raise ValueError("Enter an installed AppWorld task ID.")
            if task in record["train"] + record["dev"]:
                raise ValueError("Choose a task outside this run's training and held-out sets.")
        sample.parent.mkdir(exist_ok=True, mode=0o700)
        if (sample / "result.json").is_file():
            return {"id": request_id}
        if sample.exists():  # An interrupted submission never published a trial.
            shutil.rmtree(sample)
        sample.mkdir(mode=0o700)
        try:
            if files:
                dataset.snapshot_uploads(Path(load_config().workspace_path), files, sample / "inputs")
            row = dict(
                id=request_id,
                phase="running",
                created=time.time(),
                round_index=round_index,
                version=selected["report"]["version"],
                task=task,
                files=[Path(f).name for f in files],
                compare=compare,
                model=jobs.role_models(record)[1],
            )
            with (sample / "worker.lock").open("a") as worker_lock:
                fcntl.flock(worker_lock, fcntl.LOCK_EX)
                jobs.write(sample / "result.json", row)
                subprocess.Popen(
                    [sys.executable, "-m", __name__, id, request_id],
                    cwd=jobs.ROOT,
                    env={**os.environ, "RAVEN_HARNESS_RUNS": str(directory.parent)},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    pass_fds=(lock.fileno(), worker_lock.fileno()),
                )
        except Exception:
            shutil.rmtree(sample)
            raise
    return {"id": request_id}


def execute(directory, sample):
    from raven.providers.call_record import scrub_credentials

    path = sample / "result.json"
    row = rounds.load(path)
    record = rounds.load(directory / "job.json")

    def run(baseline):
        saved = rounds.selected(directory, record, row["round_index"])
        if record.get("dataset") == "files":
            seed = rounds.load(directory / "seed.json", {})
            instructions = seed.get("instructions", "Complete the user's task.") if baseline else saved["instructions"]
            reader = dataset.read_inputs(sample) if row["files"] else dataset.DatasetReader({})
            task = row["task"]
            if record.get("physics_mcq") or record.get("catalog_dataset"):
                task += "\n" + rounds.load(directory / "physics/protocol.json")["output_contract"]
            return asyncio.run(
                dataset.run_model(
                    row["model"], instructions, task, reader, tool_iterations=record.get("tool_iterations")
                )
            )
        sha = record["base"] if baseline else saved["sha"]
        with tempfile.TemporaryDirectory(dir=sample) as tmp:
            stage = Path(tmp)
            archive = directory / "harness.tar.gz" if sha == record.get("selected") else stage / "harness.tar.gz"
            digest = record["sha256"] if archive.parent == directory else jobs.package(stage, record, sha)
            trial = dict(record, sha256=digest)
            subject = directory / "subject.json"
            jobs.try_package(
                stage, trial, task=row["task"], archive=archive, subject=subject if subject.exists() else None
            )
            return str(trial["trial"]["passed"]).lower()

    for key in ["output", "baseline"] if row["compare"] else ["output"]:
        try:
            row[key] = run(key == "baseline")
        except Exception as exc:
            row[key + "_error"] = scrub_credentials(str(exc))[:400]
        jobs.write(path, row)
    row["phase"] = "failed" if row.get("output_error") or row.get("baseline_error") else "done"
    jobs.write(path, row)


if __name__ == "__main__":
    directory = jobs.lookup(sys.argv[1])
    execute(directory, directory / "samples" / sys.argv[2])
