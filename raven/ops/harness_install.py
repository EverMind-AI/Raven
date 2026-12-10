"""Install a completed workbench artifact as a configured CLI sub-agent."""

import hashlib
import re
import tarfile
import tempfile
from pathlib import Path

from raven.agent.subagent.vendored_agents import discover_product_rows
from raven.config.update_subagents import add_agent, get_agents
from raven.home import raven_home
from raven.ops import harness_jobs as jobs
from raven.ops.harness_control import locked


def agent_name(record: dict) -> str:
    prefix = "dataset" if record.get("dataset") == "files" else "appworld"
    return f"{prefix}-{record['id'][:12]}"


def install_root(job: str) -> Path:
    return raven_home().resolve() / "harness" / "installed" / job


def is_installed_rook(cfg) -> bool:
    if cfg.kind != "cli" or getattr(cfg, "machine", None):
        return False
    folder = Path(cfg.cwd or ".")
    job = folder.parent.name
    if not jobs.ID.fullmatch(job) or folder.parent != install_root(job):
        return False
    return (folder / "harness-version.json").is_file()


def prepare(job: str) -> dict:
    directory = jobs.lookup(job)
    with locked(directory):
        record = jobs.status(directory)
        if record["phase"] != "done" or not record.get("sha256"):
            raise ValueError("Finish generation before adding this Harness as a sub-agent.")
        name = agent_name(record)
        root = install_root(job)
        root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = record["sha256"]
        if not root.exists():
            # Publish the whole verified package at once. It must remain usable
            # when the source run and its download are cleared.
            with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
                stage = Path(tmp) / "install"
                folder = stage / name
                folder.mkdir(parents=True)
                with (directory / "harness.tar.gz").open("rb") as fp:
                    if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
                        raise ValueError("Package checksum mismatch")
                    fp.seek(0)
                    with tarfile.open(fileobj=fp) as archive:
                        archive.extractall(folder, filter="data")
                _package_row(stage, name)
                (stage / "sha256").write_text(digest)
                stage.rename(root)
        if (root / "sha256").read_text() != digest:
            raise ValueError("A different Harness version is already installed for this run.")
        row = _package_row(root, name).model_dump(by_alias=True, exclude_none=True)
        row["env"] = {**row.get("env", {}), "RAVEN_HOME": str(raven_home().resolve())}
        if record.get("dataset") == "files":
            from raven.ops.harness_dataset import agent_description

            if record.get("goal"):
                row["description"] = agent_description(record["goal"])
        else:
            row.setdefault("testPrompt", record["train"][0])
            row["env"]["RAVEN_HARNESS_APPWORLD"] = str(jobs.environment())
        return row


def _package_row(root: Path, name: str):
    rows = discover_product_rows(root)
    if len(rows) != 1 or rows[0].name != name or rows[0].kind != "cli" or not rows[0].enabled:
        raise ValueError("This Harness package has no usable Raven CLI sub-agent.")
    return rows[0]


def register(row: dict) -> None:
    # Run on the gateway event loop with the other roster writes. On retry
    # preserve changes made in Connections, including a disabled switch.
    name = row["name"]
    existing = next((agent for agent in get_agents() if agent["name"] == name), None)
    if existing and existing.get("kind") == "cli" and existing.get("cwd") == row["cwd"]:
        return
    if existing or any(agent.name == name for agent in discover_product_rows()):
        raise ValueError(f"A different sub-agent already uses the name {name}.")
    add_agent(row)


def legacy_appworld_test_task(cfg) -> str | None:
    """Find a training input for an installed AppWorld CLI predating testPrompt."""
    folder = Path(getattr(cfg, "cwd", None) or ".")
    name = getattr(cfg, "name", "")
    if not re.fullmatch(r"appworld-[0-9a-f]{12}", name) or getattr(cfg, "machine", None):
        return None
    job = folder.parent.name
    if not jobs.ID.fullmatch(job) or folder != install_root(job) / name:
        return None
    data = getattr(cfg, "env", {}).get("RAVEN_HARNESS_APPWORLD")
    if not data:
        return None
    split = jobs.split_path(Path(data), "train")
    for task in split.read_text().split():
        if re.fullmatch(r"[0-9a-f]{7}_\d+", task):
            return task
    raise ValueError("The AppWorld training split has no task ID for the connection test.")
