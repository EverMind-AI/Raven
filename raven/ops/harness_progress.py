"""Project worker milestones into the workbench without exposing private logs."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_STAGE = {
    "[caho] bootstrapping clean": "baseline",
    "[caho:red]": "analyzing",
    "[caho:blue]": "editing",
    "[caho:repair]": "evaluating",
    "[caho:gate]": "evaluating",
    "[caho:blind]": "heldout",
}


def milestone(line: str) -> dict:
    if line.startswith("[caho] ===== ROUND"):
        match = re.match(r"\[caho\] ===== ROUND (\d+)/(\d+)", line)
        if match:
            return {"stage": "analyzing", "round_index": int(match[1])}
    if line.startswith("[caho] baseline H_0:"):
        match = re.search(r"clean_acc=([\d.]+)% .*?valid=(\d+)/(\d+)", line)
        if match:
            values = {"baseline_trials": int(match[3]), "baseline_valid": int(match[2])}
            if values["baseline_valid"]:
                values["baseline_score"] = float(match[1]) / 100
            return values
    if line.startswith("[caho:red]"):
        match = re.search(r"\bpool=(\d+)", line)
        if match:
            return {"stage": "analyzing", "pool_size": int(match[1])}
    if (
        "Raven-Code editor" in line
        and "pydantic" in line
        and ("ModuleNotFoundError" in line or "cannot import pydantic" in line)
    ):
        return {"missing_dependency": "pydantic"}
    for prefix, stage in _STAGE.items():
        if line.startswith(prefix):
            return {"stage": stage}
    return {}


@lru_cache(maxsize=64)
def _legacy_log(path: Path, modified_ns: int, size: int) -> dict:
    # Older workers only saved a phase. Bound the fallback read even for verbose editor failures.
    limit = 65536
    with path.open("rb") as fp:
        data = fp.read(limit)
        if size > limit:
            fp.seek(max(limit, size - limit))
            data += b"\n" + fp.read(limit)
    result = {}
    for line in data.decode(errors="replace").splitlines():
        result.update(milestone(line))
    return result


@lru_cache(maxsize=64)
def _round_scores(path: Path, modified_ns: int, size: int) -> list[dict]:
    scores = []
    with path.open("rb") as fp:
        for line in fp:
            try:
                event = json.loads(line)
            except ValueError:
                continue  # A writer may still be appending its latest event.
            if event.get("event") == "round_summary" and isinstance(event.get("val_acc"), (float, int)):
                scores.append({"round_index": event["round"], "score": event["val_acc"]})
    return scores


def progress(directory: Path, record: dict) -> dict:
    snapshot = dict(record.get("progress") or {})
    updated = (directory / "job.json").stat().st_mtime
    log = directory / "worker.log"
    try:
        stat = log.stat()
        updated = max(updated, stat.st_mtime)
        if not snapshot and record.get("dataset") != "files" and record["phase"] != "trying":
            snapshot.update(_legacy_log(log, stat.st_mtime_ns, stat.st_size))
    except FileNotFoundError:
        pass
    phase = record["phase"]
    if phase not in ("done", "failed", "paused", "stopped"):
        snapshot["stage"] = phase
    if record.get("dataset") != "files":
        path = (
            directory
            / (record.get("attempt_name", directory.name) + ("_smoke" if record.get("mode") == "smoke" else ""))
            / "telemetry.jsonl"
        )
        if path.is_file():
            stat = path.stat()
            snapshot["round_scores"] = _round_scores(path, stat.st_mtime_ns, stat.st_size)
    if phase == "baseline" and "baseline_trials" not in snapshot:
        work = directory / (
            record.get("attempt_name", directory.name) + ("_smoke" if record.get("mode") == "smoke" else "")
        )
        anchors = (
            directory / "graded/baseline"
            if record.get("physics_mcq") or record.get("catalog_dataset")
            else work / "clean_anchors/H_0"
        )
        snapshot["baseline_trials"] = sum(1 for _ in anchors.glob("clean_*_k0.json"))
    snapshot["updated"] = updated
    return snapshot
