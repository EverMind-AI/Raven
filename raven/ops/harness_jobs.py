"""Durable Coach runs for the AppWorld harness workbench."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from raven.ops.harness_models import DEFAULT_STRONG, DEFAULT_WEAK, model_options, role_connection, role_models

ROOT = Path(__file__).resolve().parents[2]
ID = re.compile(r"[0-9a-f]{32}")
def runs() -> Path:
    return Path(os.environ.get("RAVEN_HARNESS_RUNS") or ROOT / ".harness-runs").resolve()


def environment() -> Path:
    if sys.platform != "linux" or os.geteuid() != 0:
        raise ValueError("Generation requires a dedicated Linux AppWorld worker with UID separation.")
    if not (ROOT / ".git").exists() or not (ROOT / "caho/run_caho.py").is_file():
        raise ValueError("Start the Harness workbench from a Raven source checkout.")
    from caho.runtime.appworld_host import appworld_root

    data = appworld_root(ROOT)
    for path in (data / "appworld-venv/bin/appworld",
                 data / "data/base_dbs/supervisor.db", split_path(data, "train"), split_path(data, "dev")):
        if not path.exists():
            raise ValueError("Prepare AppWorld with scripts/prepare-harness.sh or start the Docker workbench.")
    return data


def split_path(data: Path, split: str) -> Path:
    override = data / f"{split}.txt"
    return override if override.is_file() else data / "data/datasets" / f"{split}.txt"


def write(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as fp:
        json.dump(value, fp)
    os.replace(fp.name, path)


def lookup(job: str) -> Path:
    if not isinstance(job, str) or not ID.fullmatch(job) or not (runs() / job / "job.json").is_file():
        raise ValueError("Unknown harness run")
    return runs() / job


def task_ids(data: Path, uploaded: list[str], mode: str) -> tuple[list[str], list[str]]:
    train = split_path(data, "train").read_text().split()
    dev = split_path(data, "dev").read_text().split()
    if (not isinstance(uploaded, list) or len(uploaded) > len(train)
            or any(not isinstance(t, str) or t not in train for t in uploaded)):
        raise ValueError("Upload AppWorld training IDs, one per line")
    chosen = list(dict.fromkeys(uploaded or train))
    if not chosen or not dev or set(chosen).intersection(dev):
        raise ValueError("Expected nonempty, disjoint AppWorld training and held-out splits")
    return (chosen[:3], []) if mode == "smoke" else (chosen[:12], dev[:6])


def _lock():
    import fcntl

    runs().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (runs() / "worker.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise ValueError("The AppWorld worker is busy") from None
    return lock


def launch(model=None, mode="smoke", tasks=None, *, strong_model=None, weak_model=None, trial=None) -> dict:
    from raven.config.loader import load_config

    data = environment()
    from caho.runtime.appworld_host import freeze_subject, subject_source

    if model not in (None, "deepseek", "mixed") or mode not in ("smoke", "standard"):
        raise ValueError("Unknown model or evaluation preset")
    with _lock() as lock:
        if trial is None:
            strong_model, weak_model = role_models(dict(model=model, strong_model=strong_model, weak_model=weak_model))
            config = load_config()
            options = model_options(config)
            if strong_model not in options or weak_model not in options:
                raise ValueError("Select a configured text model for each harness role.")
            role_connection(config, strong_model, "strong")
            train, dev = task_ids(data, [] if tasks is None else tasks, mode)
            directory = runs() / uuid.uuid4().hex
            directory.mkdir(mode=0o700)
            preset = "custom"
            if weak_model == DEFAULT_WEAK:
                preset = {DEFAULT_STRONG: "mixed", DEFAULT_WEAK: "deepseek"}.get(strong_model, "custom")
            record = dict(id=directory.name, model=preset, strong_model=strong_model, weak_model=weak_model,
                          mode=mode, train=train, dev=dev, created=time.time())
        else:
            directory = lookup(trial)
            record = status(directory)
            if record["phase"] != "done":
                raise ValueError("Finish generation before trying this harness")
            _, weak_model = role_models(record)
        record["phase"] = "trying" if trial else "preparing"
        write(directory / "job.json", record)
        try:
            subject_path = freeze_subject(subject_source(ROOT, weak_model), directory / "subject.json", weak_model)
            with (directory / "worker.log").open("ab") as log:
                env = {**os.environ, "RAVEN_HARNESS_RUNS": str(directory.parent),
                       "RAVEN_HARNESS_APPWORLD": str(data), "RAVEN_HARNESS_SUBJECT": str(subject_path)}
                subprocess.Popen([sys.executable, "-m", "raven.ops.harness_jobs", directory.name],
                                 cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 start_new_session=True, pass_fds=(lock.fileno(),))
        except (OSError, ValueError) as exc:
            record.update(phase="done" if trial else "failed", error=str(exc))
            write(directory / "job.json", record)
            raise
    return record


def status(directory: Path) -> dict:
    record = json.loads((directory / "job.json").read_bytes())
    if record["phase"] not in ("done", "failed"):
        try:
            lock = _lock()
        except ValueError:
            pass
        else:
            with lock:
                record = json.loads((directory / "job.json").read_bytes())
                if record["phase"] not in ("done", "failed"):
                    record.update(phase="done" if "sha256" in record else "failed", error="Worker interrupted")
                    write(directory / "job.json", record)
    return record


def history() -> dict:
    from raven.config.loader import load_config

    try:
        environment()
        setup = ""
    except ValueError as exc:
        setup = str(exc)
    entries = sorted(runs().glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    records = [status(p.parent) for p in entries if ID.fullmatch(p.parent.name)]
    for record in records:
        record["strong_model"], record["weak_model"] = role_models(record)
    return {"setup": setup, "models": model_options(load_config()), "runs": records}


def generate(directory: Path, record: dict) -> None:
    from caho.runtime.appworld_host import subject_source
    from caho.run_caho import load_caho_config
    from evolver.tree import git_ops
    from raven.home import get_config_path

    strong, weak = role_models(record)
    data, subject = environment(), subject_source(ROOT, weak)
    template = "appworld_dsflash_ravengeneral" if strong == DEFAULT_WEAK else "appworld_dsflash_gpt62_ravengeneral"
    cfg = load_caho_config(ROOT / f"caho/configs/{template}.yaml")
    for role in ("meta_model", "editor"):
        cfg[role]["model"] = strong
        if strong not in (DEFAULT_STRONG, DEFAULT_WEAK):
            cfg[role].pop("reasoning_effort", None)
    sha = git_ops.get_current_sha(ROOT)
    # Source checkouts can carry an uncommitted template. Freeze only the named
    # AppWorld entry point, using the same Git snapshot mechanism as CAHO.
    name = "benchmarks/appworld/agent_cli.py"
    code = (ROOT / name).read_bytes()
    if git_ops.read_file_at(ROOT, sha, name) != code:
        sha, _ = git_ops.commit_files_as_child(ROOT, sha, {name: code}, "AppWorld workbench template")
    cfg.update(repo_root=str(ROOT), base_sha=sha, work_dir=str(directory / record["id"]))
    for split in ("train", "dev"):
        (directory / split).write_text("\n".join(record[split]) + "\n")
    cfg["subject"].update(appworld_data_root=str(data), runtime_config=str(subject), conc=3,
                          train_task_file=str(directory / "train"), test_task_file=str(directory / "dev"))
    cfg["editor"]["raven_code_dir"] = str(ROOT / "agents/raven-code")
    cfg["isolation"]["sealed_paths"] = [str(directory), str(data), str(subject), str(get_config_path())]
    cfg["caho"]["max_rounds"] = 2 if record["mode"] == "standard" else 1
    config = directory / "native.json"
    write(config, cfg)
    smoke = record["mode"] == "smoke"
    work = directory / (record["id"] + ("_smoke" if smoke else ""))
    cmd = [sys.executable, "-u", "-m", "caho.run_caho", "--config", str(config)]
    stages = {"[caho] baseline": "analyzing", "[caho:red]": "analyzing", "[caho:repair]": "evaluating",
              "[caho:gate]": "evaluating", "[caho:blind]": "heldout", "[caho:blue]": "editing"}
    record.update(phase="baseline", base=sha)
    write(directory / "job.json", record)
    failure = "See the private worker.log for diagnostics."
    with subprocess.Popen(cmd + (["--smoke"] if smoke else []), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as proc:
        for line in proc.stdout:
            print(line.rstrip(), flush=True)
            if re.match(r"^[\w.]+(?:Error|Exception): ", line):
                failure = line.strip()
            for marker, stage in stages.items():
                if line.startswith(marker) and stage != record["phase"]:
                    record["phase"] = stage
                    write(directory / "job.json", record)
        if proc.wait():
            raise RuntimeError(f"CAHO failed. {failure}")
    state = json.loads((work / "state.json").read_bytes())
    baseline = [json.loads(p.read_bytes()) for p in (work / "clean_anchors/H_0").glob("*.json")]
    valid = [tr for tr in baseline if not tr.get("infra_error") and not tr.get("harness_violation")]
    if not valid:
        raise RuntimeError("No valid baseline trials. Check the model and AppWorld environment.")
    selected = state["current_commit_sha"]
    digest = package(directory, record, selected)
    changes = subprocess.check_output(["git", "diff", "--name-only", sha, selected], cwd=ROOT, text=True)
    record.update(phase="done", selected=selected, sha256=digest, changed=changes.splitlines(),
                  baseline=sum(bool(t["success"]) for t in valid) / len(valid), valid=len(valid),
                  score=1-state["clean_loss"], rounds=state["current_round"])
    telemetry = work / "telemetry.jsonl"
    if telemetry.exists():
        summaries = [json.loads(line) for line in telemetry.read_text().splitlines()]
        for event in reversed(summaries):
            if event.get("test_acc") is not None:
                record["heldout"] = event["test_acc"]
                break


def package(directory: Path, record: dict, selected: str) -> str:
    import shutil

    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        name = "appworld-" + record["id"][:12]
        write(stage / "subagent.json", {
            "name": name, "kind": "cli", "enabled": True,
            "description": "Run one AppWorld task. Supply its task ID and receive the oracle result.",
            "command": "{PYTHON} {SUBAGENT_DIR}/package_agent.py {prompt}",
            "cwd": "{SUBAGENT_DIR}", "timeout": 500,
        })
        strong, weak = role_models(record)
        write(stage / "harness-version.json", {"agent": name, "base": record["base"], "selected": selected,
                                              "strong_model": strong, "weak_model": weak})
        for file in ("package_agent.py", "appworld_pool.py", "appworld_host.py"):
            shutil.copyfile(ROOT / "caho/runtime" / file, stage / file)
        archive = stage / "harness.tar.gz"
        args = [f"--add-file={p}" for p in sorted(stage.iterdir())]
        subprocess.run(["git", "archive", "--format=tar.gz", "-o", str(archive), *args, selected], cwd=ROOT, check=True)
        with archive.open("rb") as fp:
            digest = hashlib.file_digest(fp, "sha256").hexdigest()
        archive.replace(directory / "harness.tar.gz")
        return digest


def try_package(directory: Path, record: dict) -> None:
    import asyncio
    import tarfile
    from caho.runtime.appworld_host import freeze_subject, subject_source
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.agent.subagent.vendored_agents import discover_product_rows

    _, weak = role_models(record)
    data, subject = environment(), subject_source(ROOT, weak)
    task = record["train"][0]
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        home = Path(tmp) / ("appworld-" + record["id"][:12])
        home.mkdir()
        with (directory / "harness.tar.gz").open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != record["sha256"]:
                raise ValueError("Package checksum mismatch")
            fp.seek(0)
            with tarfile.open(fileobj=fp) as tar:
                tar.extractall(home, filter="data")
        rows = discover_product_rows(Path(tmp))
        if len(rows) != 1 or rows[0].name != home.name or not rows[0].enabled:
            raise RuntimeError("Raven could not discover the packaged AppWorld agent")
        frozen = freeze_subject(subject, Path(tmp) / "subject.json", weak)
        env = {**rows[0].env, "RAVEN_HARNESS_APPWORLD": str(data), "RAVEN_HARNESS_SUBJECT": str(frozen)}
        backend = build_third_party_backend(rows[0].model_copy(update={"env": env}))
        output = asyncio.run(backend.run(task, task_id=record["id"], workspace=home, executor=None))
        record.update(trial=json.loads(output), phase="done")


def worker(job: str) -> int:
    directory = lookup(job)
    record = json.loads((directory / "job.json").read_bytes())
    trial = record["phase"] == "trying"
    record.pop("error", None)
    try:
        (try_package if trial else generate)(directory, record)
        return 0
    except Exception as exc:
        import traceback
        from raven.providers.call_record import scrub_credentials

        traceback.print_exc()
        record.update(phase="done" if trial else "failed", error=scrub_credentials(str(exc))[:300])
        return 1
    finally:
        record["finished"] = time.time()
        write(directory / "job.json", record)


if __name__ == "__main__":
    sys.exit(worker(sys.argv[1]))
