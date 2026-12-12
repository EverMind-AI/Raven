"""Durable file-dataset and AppWorld runs for the Harness workbench."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from raven.ops import harness_catalog
from raven.ops.harness_models import DEFAULT_STRONG, DEFAULT_WEAK, model_options, role_connection, role_models
from raven.ops.harness_progress import milestone, progress

ROOT = Path(__file__).resolve().parents[2]
ID = re.compile(r"[0-9a-f]{32}")


def runs() -> Path:
    from raven.home import raven_home

    default = ROOT / ".harness-runs" if (ROOT / ".git").exists() else raven_home() / "harness/runs"
    return Path(os.environ.get("RAVEN_HARNESS_RUNS") or default).resolve()


def environment() -> Path:
    if sys.platform != "linux" or os.geteuid() != 0:
        raise ValueError("Generation requires a dedicated Linux AppWorld worker with UID separation.")
    if not (ROOT / ".git").exists() or not (ROOT / "caho/run_caho.py").is_file():
        raise ValueError("Start the Harness workbench from a Raven source checkout.")
    from caho.runtime.appworld_host import appworld_root

    data = appworld_root(ROOT)
    for path in (
        data / "appworld-venv/bin/appworld",
        data / "data/base_dbs/supervisor.db",
        split_path(data, "train"),
        split_path(data, "dev"),
    ):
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


def save_job(directory: Path, record: dict) -> None:
    phase = record["phase"]
    index = record.get("rounds") if record.get("dataset") == "files" else record.get("progress", {}).get("round_index")
    events = record.setdefault("timeline", [])
    if not events or (events[-1]["phase"], events[-1].get("round_index")) != (phase, index):
        events.append(dict(phase=phase, at=time.time(), round_index=index))
    write(directory / "job.json", record)


def lookup(job: str) -> Path:
    if not isinstance(job, str) or not ID.fullmatch(job) or not (runs() / job / "job.json").is_file():
        raise ValueError("Unknown harness run")
    return runs() / job


def task_ids(data: Path, uploaded: list[str], mode: str, train_limit=12, dev_limit=6) -> tuple[list[str], list[str]]:
    train = split_path(data, "train").read_text().split()
    dev = split_path(data, "dev").read_text().split()
    if (
        not isinstance(uploaded, list)
        or len(uploaded) > len(train)
        or any(not isinstance(t, str) or t not in train for t in uploaded)
    ):
        raise ValueError("Upload AppWorld training IDs, one per line")
    chosen = list(dict.fromkeys(uploaded or train))
    if not chosen or not dev or set(chosen).intersection(dev):
        raise ValueError("Expected nonempty, disjoint AppWorld training and held-out splits")
    return (chosen[:3], []) if mode == "smoke" else (chosen[:train_limit], dev[:dev_limit])


def _lock():
    import fcntl

    runs().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (runs() / "worker.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise ValueError("The Harness worker is busy") from None
    return lock


def _launch_models(config, model, strong_model, weak_model, graded):
    if model:
        return role_models(dict(model=model, strong_model=strong_model, weak_model=weak_model))
    if strong_model and weak_model:
        return strong_model, weak_model
    options = model_options(config)
    if not options:
        raise ValueError("Connect a text model in Raven model provider settings.")
    default_strong = next((m for m in options if m in (DEFAULT_STRONG, "custom/gpt-6.2-sol")), options[0])
    return (
        strong_model or (default_strong if graded else options[0]),
        weak_model or (DEFAULT_WEAK if graded and DEFAULT_WEAK in options else options[0]),
    )


def _validate_evaluation(evaluation, dataset: bool, mode: str, candidates: int) -> None:
    if evaluation is None:
        return
    if dataset or mode != "standard":
        raise ValueError("Evaluation settings require AppWorld standard evaluation.")
    if evaluation["repair_targets_per_round"] > candidates:
        raise ValueError("Repair targets per round cannot exceed the candidate limit.")


def launch(
    model=None,
    mode="smoke",
    tasks=None,
    *,
    strong_model=None,
    weak_model=None,
    trial=None,
    files=None,
    goal="",
    physics_mcq=False,
    catalog_dataset=None,
    max_rounds=None,
    train_limit=12,
    dev_limit=6,
    optimization_goal="",
    candidates=3,
    tool_iterations=None,
    evaluation=None,
    resume=None,
    parent=None,
    start_round=None,
) -> dict:
    from raven.config.loader import load_config

    if model not in (None, "deepseek", "mixed") or mode not in ("smoke", "standard"):
        raise ValueError("Unknown model or evaluation preset")
    with _lock() as lock:
        if resume:
            directory = lookup(resume)
            from raven.ops.harness_control import locked, state

            with locked(directory):
                record = status(directory)
                if record["phase"] != "paused":
                    raise ValueError("Only a paused generation can resume.")
                record["previous_attempt"] = record.get("attempt_name", directory.name)
                record["attempt_name"] = f"{directory.name}-{uuid.uuid4().hex[:8]}"
                record.pop("finished", None)
                record.pop("progress", None)
                control = state(directory)
                control.pop("command", None)
                control.pop("started", None)
                write(directory / "control.json", control)
                record["phase"] = "preparing"
                save_job(directory, record)
            _, weak_model = role_models(record)
        elif parent:
            from raven.ops.harness_rounds import selected

            origin = lookup(parent)
            original = status(origin)
            seed = selected(origin, original, start_round)
            strong_model, weak_model = role_models(original)
            config = load_config()
            role_connection(config, strong_model, "strong")
            role_connection(config, weak_model, "weak")
            directory = runs() / uuid.uuid4().hex
            directory.mkdir(mode=0o700)
            record = {
                k: original[k]
                for k in (
                    "model",
                    "mode",
                    "train",
                    "dev",
                    "dataset",
                    "goal",
                    "files",
                    "candidates",
                    "tool_iterations",
                    "optimization_goal",
                    "max_rounds",
                    "evaluation",
                    "physics_mcq",
                    "catalog_dataset",
                )
                if k in original
            }
            record.update(
                id=directory.name,
                created=time.time(),
                parent_run=parent,
                parent_round=start_round,
                parent_version=seed["report"]["version"],
                controls=True,
                coach_enabled=True,
                strong_model=strong_model,
                weak_model=weak_model,
            )
            from raven.ops.harness_coach import goal_at

            record["optimization_goal"] = goal_at(origin, original, start_round)
            record.setdefault("candidates", 1 if record["mode"] == "smoke" else 3)
            if optimization_goal.strip():
                record["optimization_goal"] = optimization_goal.strip()
            if max_rounds:
                record["max_rounds"] = max_rounds
                if max_rounds > 1 and record["mode"] == "smoke":
                    record["mode"] = "standard"
            if "sha" in seed:
                record["base"] = seed["sha"]
        elif trial is None:
            if catalog_dataset is not None:
                spec = harness_catalog.track(catalog_dataset)
                if files or tasks or physics_mcq:
                    raise ValueError("Select a single dataset source.")
                if harness_catalog.cached(catalog_dataset) is None:
                    raise ValueError("Download the selected DeepPrinciple task file before starting.")
                goal = goal.strip() or f"Solve the DeepPrinciple {catalog_dataset} tasks in {spec.filename}."
            graded = physics_mcq or catalog_dataset is not None
            config = load_config()
            strong_model, weak_model = _launch_models(config, model, strong_model, weak_model, graded)
            role_connection(config, strong_model, "strong")
            dataset = bool(files) or catalog_dataset is not None
            if graded and mode == "smoke" and max_rounds not in (None, 1):
                raise ValueError("A graded quick trial allows one round.")
            if physics_mcq and not dataset:
                raise ValueError("Select the physics dataset CSV.")
            _validate_evaluation(evaluation, dataset, mode, candidates)
            if goal.strip() and not dataset:
                raise ValueError("Select at least one file for the dataset.")
            if not dataset and mode == "smoke" and max_rounds not in (None, 1):
                raise ValueError("Quick trial runs one round. Use standard evaluation for more rounds.")
            if dataset:
                role_connection(config, weak_model, "weak")
                if tasks or not goal.strip():
                    raise ValueError("Supply the task goal for the uploaded files.")
                train, dev = [], []
            else:
                train, dev = task_ids(environment(), tasks or [], mode, train_limit, dev_limit)
            directory = runs() / uuid.uuid4().hex
            directory.mkdir(mode=0o700)
            preset = "custom"
            if weak_model == DEFAULT_WEAK:
                preset = {DEFAULT_STRONG: "mixed", DEFAULT_WEAK: "deepseek"}.get(strong_model, "custom")
            record = dict(
                id=directory.name,
                model=preset,
                strong_model=strong_model,
                weak_model=weak_model,
                mode=mode,
                train=train,
                dev=dev,
                created=time.time(),
                coach_enabled=True,
                controls=True,
                optimization_goal=optimization_goal.strip(),
            )
            if evaluation is not None:
                record["evaluation"] = evaluation
            if dataset and tool_iterations is not None:
                record["tool_iterations"] = tool_iterations
            if not dataset:
                record["candidates"] = 1 if mode == "smoke" else candidates
            if max_rounds is not None:
                record["max_rounds"] = max_rounds
            if dataset:
                record.update(
                    dataset="files",
                    files=[spec.filename] if catalog_dataset else files,
                    goal=goal.strip(),
                    max_rounds=max_rounds or 1,
                )
                if catalog_dataset:
                    record.update(catalog_dataset=catalog_dataset, candidates=1)
                if physics_mcq:
                    record.update(physics_mcq=True, candidates=1)
        else:
            directory = lookup(trial)
            record = status(directory)
            if record["phase"] != "done":
                raise ValueError("Finish generation before trying this harness")
            _, weak_model = role_models(record)
        if trial:
            record.pop("error", None)
            record["progress"] = {"stage": "trying"}
            record["attempt_started"] = time.time()
        record["phase"] = "trying" if trial else "preparing"
        save_job(directory, record)
        try:
            env = {**os.environ, "RAVEN_HARNESS_RUNS": str(directory.parent)}
            if record.get("dataset") == "files":
                if parent:
                    snapshot = "physics" if record.get("physics_mcq") or record.get("catalog_dataset") else "inputs"
                    shutil.copytree(origin / snapshot, directory / snapshot)
                    write(directory / "seed.json", {k: seed[k] for k in ("instructions", "output")})
                elif not trial and not resume:
                    from raven.ops.harness_dataset import snapshot_uploads

                    if record.get("catalog_dataset"):
                        from caho.science_tasks import prepare

                        record["train"], record["dev"] = prepare(directory, record["catalog_dataset"])
                        save_job(directory, record)
                    elif record.get("physics_mcq"):
                        from caho.physics_workbench import prepare

                        with tempfile.TemporaryDirectory(dir=directory) as tmp:
                            source = Path(tmp) / "sources"
                            snapshot_uploads(Path(config.workspace_path), files, source)
                            record["train"], record["dev"] = prepare(directory, source)
                        save_job(directory, record)
                    else:
                        snapshot_uploads(Path(config.workspace_path), files, directory / "inputs")
            else:
                from caho.runtime.appworld_host import freeze_subject, subject_source

                subject_path = directory / "subject.json"
                if parent:
                    shutil.copyfile(origin / "subject.json", subject_path)
                    subject_path.chmod(0o600)
                elif not resume:
                    subject_path = freeze_subject(subject_source(ROOT, weak_model), subject_path, weak_model)
                env.update(RAVEN_HARNESS_APPWORLD=str(environment()), RAVEN_HARNESS_SUBJECT=str(subject_path))
            with (directory / "worker.log").open("ab") as log:
                entry = [sys.executable, "-m", "raven.ops.harness_jobs", directory.name]
                if record.get("controls") and not trial:
                    entry.append("supervise")
                subprocess.Popen(
                    entry,
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                )
        except (OSError, ValueError) as exc:
            record.update(phase="done" if trial else "paused" if resume else "failed", error=str(exc))
            save_job(directory, record)
            raise
    return record


def status(directory: Path) -> dict:
    record = json.loads((directory / "job.json").read_bytes())
    if record["phase"] not in ("done", "failed", "paused", "stopped"):
        try:
            lock = _lock()
        except ValueError:
            pass
        else:
            with lock:
                record = json.loads((directory / "job.json").read_bytes())
                if record["phase"] not in ("done", "failed", "paused", "stopped"):
                    record.update(phase="done" if "sha256" in record else "failed", error="Worker interrupted")
                    save_job(directory, record)
    return record


def history() -> dict:
    from raven.config.loader import load_config

    try:
        data = environment()
        counts = {s: len(set(split_path(data, s).read_text().split())) for s in ("train", "dev")}
        setup = ""
    except (OSError, ValueError) as exc:
        counts = None
        setup = str(exc)
    from raven.ops.harness_install import agent_name, install_root

    config = load_config()
    roster = {agent.name: getattr(agent, "cwd", None) for agent in config.subagents.agents}
    entries = sorted(runs().glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    records = []
    for entry in entries:
        if ID.fullmatch(entry.parent.name):
            record = status(entry.parent)
            record["strong_model"], record["weak_model"] = role_models(record)
            record["progress"] = progress(entry.parent, record)
            name = agent_name(record) if record.get("id") else None
            if name and record.get("sha256"):
                folder = install_root(entry.parent.name) / name
                if roster.get(name) == str(folder) and (folder / "subagent.json").is_file():
                    record["installed_agent"] = name
            records.append(record)
    return {
        "setup": setup,
        **({"available": counts} if counts else {}),
        "models": model_options(config),
        "runs": records,
        "catalog": [harness_catalog.describe(name) for name in harness_catalog.TRACKS],
    }


def _git_executable() -> str:
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("Git is required to package an AppWorld harness.")
    return executable


def generate(directory: Path, record: dict) -> None:
    from caho.run_caho import load_caho_config
    from caho.runtime.appworld_host import subject_source
    from evolver.tree import git_ops
    from raven.home import get_config_path

    strong, weak = role_models(record)
    data = environment()
    subject = subject_source(ROOT, weak)
    from raven.config.loader import load_config

    defaults = load_config().agents.defaults
    cfg = load_caho_config(ROOT / "caho/configs/appworld_dsflash_ravengeneral.yaml")
    for role in ("meta_model", "editor"):
        cfg[role]["model"] = strong
        cfg[role]["reasoning_effort"] = defaults.reasoning_effort
    sha = record.get("base") or git_ops.get_current_sha(ROOT)
    # Source checkouts can carry an uncommitted template. Freeze only the named
    # AppWorld entry point, using the same Git snapshot mechanism as CAHO.
    name = "benchmarks/appworld/agent_cli.py"
    code = (ROOT / name).read_bytes()
    if not record.get("base") and git_ops.read_file_at(ROOT, sha, name) != code:
        sha, _ = git_ops.commit_files_as_child(ROOT, sha, {name: code}, "AppWorld workbench template")
    if record.get("controls"):
        git_ops.create_ref(ROOT, f"refs/caho/{record['id']}/base", sha)
    cfg.update(repo_root=str(ROOT), base_sha=sha, work_dir=str(directory / record.get("attempt_name", record["id"])))
    for split in ("train", "dev"):
        (directory / split).write_text("\n".join(record[split]) + "\n")
    cfg["subject"].update(
        appworld_data_root=str(data),
        runtime_config=str(subject),
        conc=3,
        train_task_file=str(directory / "train"),
        test_task_file=str(directory / "dev"),
    )
    cfg["editor"]["raven_code_dir"] = str(ROOT / "agents/raven-code")
    cfg["isolation"]["sealed_paths"] = [str(directory), str(data), str(subject), str(get_config_path())]
    cfg["caho"]["max_rounds"] = record.get("max_rounds", 2 if record["mode"] == "standard" else 1)
    if record.get("coach_enabled"):
        cfg["caho"].update(coach_directory=str(directory), optimization_goal=record["optimization_goal"])
        cfg["editor"]["k_candidates"] = record["candidates"]
    if settings := record.get("evaluation"):
        cfg["subject"].update(conc=settings["concurrency"], task_timeout_s=settings["task_timeout_s"])
        cfg["caho"].update(
            repair_targets_per_round=settings["repair_targets_per_round"],
            periodic_k3_every=settings["retest_interval"],
            periodic_k=settings["retest_trials"],
        )
    config = directory / "native.json"
    smoke = record["mode"] == "smoke"
    from raven.ops.harness_rounds import checkpoints, report_at, restore_native, work_path

    work = work_path(directory, record)
    limit_args = []
    if record.get("previous_attempt"):
        restored = restore_native(directory, record, work)
        if restored.get("outcome") in {"no_target", "retained"}:
            state = json.loads((work / "state.json").read_bytes())
            if "failed_round_attempts" in state or restored["outcome"] == "no_target":
                limit_args = ["--max-rounds", str(state["current_round"])]
    write(config, cfg)
    cmd = [sys.executable, "-u", "-m", "caho.run_caho", "--config", str(config)]
    record.update(phase="baseline", base=sha)
    save_job(directory, record)
    failure = "See the private worker.log for diagnostics."
    with subprocess.Popen(
        cmd + (["--smoke"] if smoke else []) + limit_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as proc:
        for line in proc.stdout:
            print(line.rstrip(), flush=True)
            if re.match(r"^[\w.]+(?:Error|Exception): ", line):
                failure = line.strip()
            update = milestone(line)
            if update:
                record.setdefault("progress", {}).update(update)
                record["phase"] = update.get("stage", record["phase"])
                save_job(directory, record)
        if proc.wait():
            raise RuntimeError(f"CAHO failed. {failure}")
    state = json.loads((work / "state.json").read_bytes())
    baseline = [json.loads(p.read_bytes()) for p in (work / "clean_anchors/H_0").glob("*.json")]
    valid = [tr for tr in baseline if not tr.get("infra_error") and not tr.get("harness_violation")]
    if not valid:
        raise RuntimeError("No valid baseline trials. Check the model and AppWorld environment.")
    selected = state["current_commit_sha"]
    digest = package(directory, record, selected)
    changes = subprocess.check_output([_git_executable(), "diff", "--name-only", sha, selected], cwd=ROOT, text=True)
    record.update(
        phase="done",
        selected=selected,
        sha256=digest,
        changed=changes.splitlines(),
        baseline=sum(bool(t["success"]) for t in valid) / len(valid),
        valid=len(valid),
        score=1 - state["clean_loss"],
        rounds=state["current_round"],
    )
    if "failed_round_attempts" in state:
        record["accepted_rounds"] = state["current_round"]
    saved = checkpoints(directory)
    if saved:
        record["rounds"] = report_at(saved[-1])["index"]
        for path in reversed(saved):
            measured = report_at(path).get("heldout")
            if measured is not None:
                record["heldout"] = measured
                break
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
        write(
            stage / "subagent.json",
            {
                "name": name,
                "kind": "cli",
                "enabled": True,
                "description": "Run one AppWorld task. Supply its task ID and receive the oracle result.",
                "command": "{PYTHON} {SUBAGENT_DIR}/package_agent.py {prompt}",
                "cwd": "{SUBAGENT_DIR}",
                "timeout": 500,
                "testPrompt": record["train"][0],
            },
        )
        strong, weak = role_models(record)
        write(
            stage / "harness-version.json",
            {"agent": name, "base": record["base"], "selected": selected, "strong_model": strong, "weak_model": weak},
        )
        for file in ("package_agent.py", "appworld_pool.py", "appworld_host.py"):
            shutil.copyfile(ROOT / "caho/runtime" / file, stage / file)
        archive = stage / "harness.tar.gz"
        args = [f"--add-file={p}" for p in sorted(stage.iterdir())]
        subprocess.run(
            [_git_executable(), "archive", "--format=tar.gz", "-o", str(archive), *args, selected], cwd=ROOT, check=True
        )
        with archive.open("rb") as fp:
            digest = hashlib.file_digest(fp, "sha256").hexdigest()
        archive.replace(directory / "harness.tar.gz")
        return digest


def try_package(directory: Path, record: dict, *, task=None, archive=None, subject=None) -> None:
    import asyncio
    import tarfile

    from caho.runtime.appworld_host import freeze_subject, subject_source
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.agent.subagent.vendored_agents import discover_product_rows

    _, weak = role_models(record)
    data = environment()
    subject = subject or subject_source(ROOT, weak)
    task = task or record["train"][0]
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        home = Path(tmp) / ("appworld-" + record["id"][:12])
        home.mkdir()
        with (archive or directory / "harness.tar.gz").open("rb") as fp:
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
        if record.get("dataset") == "files":
            import asyncio

            from raven.ops import harness_dataset

            if (record.get("physics_mcq") or record.get("catalog_dataset")) and not trial:
                from caho.physics_workbench import generate as generate_graded

                generate_graded(directory, record)
            else:
                asyncio.run((harness_dataset.replay if trial else harness_dataset.generate)(directory, record))
        else:
            (try_package if trial else generate)(directory, record)
        return 0
    except Exception as exc:
        import traceback

        from raven.providers.call_record import scrub_credentials

        traceback.print_exc()
        record.setdefault("progress", {}).setdefault("stage", record["phase"])
        record.update(phase="done" if trial else "failed", error=scrub_credentials(str(exc))[:300])
        return 1
    finally:
        record["finished"] = time.time()
        save_job(directory, record)


if __name__ == "__main__":
    if sys.argv[2:] == ["supervise"]:
        from raven.ops.harness_control import supervise

        sys.exit(supervise(sys.argv[1]))
    sys.exit(worker(sys.argv[1]))
