"""Offline checks for the workbench dataset, job lifecycle and installable artifact."""

import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from raven.ops import harness_jobs as jobs


def test_uploaded_tasks_respect_split_and_preset(tmp_path):
    (tmp_path / "train.txt").write_text("a b c d")
    (tmp_path / "dev.txt").write_text("e f")
    assert jobs.task_ids(tmp_path, [], "smoke") == (["a", "b", "c"], [])
    assert jobs.task_ids(tmp_path, ["d", "a", "d"], "standard") == (["d", "a"], ["e", "f"])
    with pytest.raises(ValueError):
        jobs.task_ids(tmp_path, ["e"], "standard")


@pytest.mark.skipif(sys.platform != "linux", reason="Native worker uses POSIX advisory locks")
def test_abandoned_job_has_a_terminal_state(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path))
    directory = tmp_path / ("a" * 32)
    directory.mkdir()
    jobs.write(directory / "job.json", {"id": directory.name, "phase": "editing"})
    with jobs._lock():
        assert jobs.status(directory)["phase"] == "editing"
    assert jobs.status(directory)["phase"] == "failed"
    with pytest.raises(ValueError):
        jobs.lookup("../private")


def test_selected_source_package_is_discovered_and_dispatched(tmp_path, monkeypatch):
    from raven.agent.subagent.vendored_agents import discover_product_rows
    from raven.utils.commands import command_tokens

    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()

    (source / "selected.txt").write_text("graded")
    benchmark = source / "benchmarks/appworld"
    benchmark.mkdir(parents=True)
    (benchmark.parent / "__init__.py").touch()
    (benchmark / "__init__.py").touch()
    (benchmark / "agent_cli.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "out.write_text(json.dumps({'success': Path('selected.txt').read_text() == 'graded'}))\n"
    )
    git("add", "selected.txt", "benchmarks")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    sha = git("rev-parse", "HEAD")
    (source / "selected.txt").write_text("ungraded")
    runtime = source / "caho/runtime"
    runtime.mkdir(parents=True)
    for file in ("package_agent.py", "appworld_host.py"):
        shutil.copyfile(jobs.ROOT / "caho/runtime" / file, runtime / file)
    (tmp_path / "subject.json").touch()
    (runtime / "appworld_pool.py").write_text(
        "from contextlib import nullcontext\n"
        "class AppWorldServerPool(nullcontext):\n"
        "    def __init__(self, **kwargs): super().__init__(self)\n"
        "    def lease(self): return nullcontext('http://127.0.0.1')\n"
    )
    monkeypatch.setattr(jobs, "ROOT", source)
    monkeypatch.setattr(jobs, "environment", lambda: (tmp_path, tmp_path / "subject.json"))
    record = {"id": "b" * 32, "base": sha, "train": ["82e2fac_2"]}
    digest = jobs.package(tmp_path, record, sha)
    archive = tmp_path / "harness.tar.gz"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    roster = tmp_path / "agents"
    home = roster / ("appworld-" + record["id"][:12])
    with tarfile.open(archive) as fp:
        fp.extractall(home, filter="data")
    assert (home / "selected.txt").read_text() == "graded"
    assert json.loads((home / "harness-version.json").read_text())["selected"] == sha
    row, = discover_product_rows(roster)
    assert row.enabled and row.kind == "cli"
    cmd = [arg if arg != "{prompt}" else "no task ID" for arg in command_tokens(row.command)]
    invalid = subprocess.run(cmd, cwd=home, capture_output=True, text=True)
    assert invalid.returncode and "Supply one AppWorld task ID" in invalid.stderr
    record["sha256"] = digest
    jobs.try_package(tmp_path, record)
    assert record["trial"] == {"task": "82e2fac_2", "passed": True}
    record["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        jobs.try_package(tmp_path, record)


def test_official_splits_and_web_provider_work_on_first_install(tmp_path, monkeypatch):
    from caho.runtime.appworld_host import freeze_subject, subject_source

    checkout = tmp_path / "checkout"
    datasets = tmp_path / "world/data/datasets"
    datasets.mkdir(parents=True)
    (datasets / "train.txt").write_text("a b")
    (datasets / "dev.txt").write_text("c")
    assert jobs.task_ids(tmp_path / "world", [], "standard") == (["a", "b"], ["c"])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.delenv("RAVEN_HARNESS_SUBJECT", raising=False)
    with pytest.raises(ValueError, match="DeepSeek API key"):
        subject_source(checkout)
    host = home / "config.json"
    jobs.write(host, {"providers": {"deepseek": {"apiKey": "test-key"}, "openai": {"apiKey": "other"}},
                      "agents": {"defaults": {"model": "another-model"}}})
    frozen = freeze_subject(subject_source(checkout), tmp_path / "subject.json")
    payload = json.loads(frozen.read_bytes())
    assert payload["agents"]["defaults"]["model"] == "deepseek/deepseek-flash"
    assert set(payload["providers"]) == {"deepseek"}
    assert payload["providers"]["deepseek"]["api_key"] == "test-key"
    assert frozen.stat().st_mode & 0o077 == 0


def test_incomplete_download_can_be_retried(tmp_path, monkeypatch):
    from raven.ops import harness_setup

    def download(argv, **kwargs):
        if "download" in argv:
            (Path(kwargs["cwd"]) / "data").mkdir()
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", download)
    with pytest.raises(FileNotFoundError):
        harness_setup.prepare(tmp_path)
    assert not (tmp_path / "data").exists()
