"""Offline checks for the workbench dataset, job lifecycle and installable artifact."""

import hashlib
import json
import os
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
        "config = json.loads(Path(sys.argv[sys.argv.index('--config') + 1]).read_text())\n"
        "model = config['agents']['defaults']['model']\n"
        "out.write_text(json.dumps({'success': Path('selected.txt').read_text() == 'graded' and model == 'custom/runner'}))\n"
    )
    git("add", "selected.txt", "benchmarks")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    sha = git("rev-parse", "HEAD")
    (source / "selected.txt").write_text("ungraded")
    runtime = source / "caho/runtime"
    runtime.mkdir(parents=True)
    for file in ("package_agent.py", "appworld_host.py"):
        shutil.copyfile(jobs.ROOT / "caho/runtime" / file, runtime / file)
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.delenv("RAVEN_HARNESS_SUBJECT", raising=False)
    jobs.write(tmp_path / "config.json", {"providers": {"custom": {"apiKey": "test-key", "models": ["runner"]}}})
    (runtime / "appworld_pool.py").write_text(
        "from contextlib import nullcontext\n"
        "class AppWorldServerPool(nullcontext):\n"
        "    def __init__(self, **kwargs): super().__init__(self)\n"
        "    def lease(self): return nullcontext('http://127.0.0.1')\n"
    )
    monkeypatch.setattr(jobs, "ROOT", source)
    monkeypatch.setattr(jobs, "environment", lambda: tmp_path)
    record = {"id": "b" * 32, "base": sha, "train": ["82e2fac_2"], "weak_model": "custom/runner"}
    digest = jobs.package(tmp_path, record, sha)
    archive = tmp_path / "harness.tar.gz"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    roster = tmp_path / "agents"
    home = roster / ("appworld-" + record["id"][:12])
    with tarfile.open(archive) as fp:
        fp.extractall(home, filter="data")
    assert (home / "selected.txt").read_text() == "graded"
    manifest = json.loads((home / "harness-version.json").read_text())
    assert (manifest["selected"], manifest["strong_model"], manifest["weak_model"]) == (
        sha, "tokrouter/gpt-6.2-sol", "custom/runner")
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
    with pytest.raises(ValueError, match="weak model deepseek/deepseek-flash"):
        freeze_subject(subject_source(checkout), tmp_path / "subject.json")
    host = home / "config.json"
    jobs.write(host, {"providers": {"deepseek": {"apiKey": "test-key"}, "openai": {"apiKey": "other"}},
                      "agents": {"defaults": {"model": "another-model"}}})
    frozen = freeze_subject(subject_source(checkout), tmp_path / "subject.json")
    payload = json.loads(frozen.read_bytes())
    assert payload["agents"]["defaults"]["model"] == "deepseek/deepseek-flash"
    assert set(payload["providers"]) == {"deepseek"}
    assert payload["providers"]["deepseek"]["api_key"] == "test-key"
    assert frozen.stat().st_mode & 0o077 == 0


@pytest.mark.skipif(sys.platform != "linux", reason="Worker uses POSIX advisory locks")
@pytest.mark.parametrize(("params", "strong", "weak"), [
    ({}, "tokrouter/gpt-6.2-sol", "deepseek/deepseek-flash"),
    ({"strong_model": "deepseek/deepseek-flash", "weak_model": "custom/runner"}, "deepseek/deepseek-flash", "custom/runner"),
    ({"strong_model": "custom/runner", "weak_model": "tokrouter/gpt-6.2-sol"}, "custom/runner", "tokrouter/gpt-6.2-sol"),
    ({"model": "deepseek"}, "deepseek/deepseek-flash", "deepseek/deepseek-flash"),
])
def test_selected_roles_reach_native_caho_and_subject(tmp_path, monkeypatch, params, strong, weak):
    from raven.rpc.models import HarnessStartParams

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    monkeypatch.delenv("RAVEN_HARNESS_SUBJECT", raising=False)
    jobs.write(tmp_path / "config.json", {"providers": {
        "custom": {"apiBase": "https://tokrouter.ai/api/v1", "apiKey": "test-key", "models": ["runner"]},
        "deepseek": {"apiKey": "test-key"},
    }})
    monkeypatch.setattr(jobs, "environment", lambda: tmp_path)
    from caho.runtime.appworld_host import subject_source
    monkeypatch.setattr("caho.runtime.appworld_host.subject_source", lambda _, model: subject_source(tmp_path, model))
    (tmp_path / "train.txt").write_text("a")
    (tmp_path / "dev.txt").write_text("b")

    def spawn(*args, env, **kwargs):
        monkeypatch.setenv("RAVEN_HARNESS_SUBJECT", env["RAVEN_HARNESS_SUBJECT"])

    with monkeypatch.context() as patch:
        patch.setattr(jobs.subprocess, "Popen", spawn)
        record = jobs.launch(**HarnessStartParams(mode="smoke", tasks=[], **params).model_dump())
    directory = jobs.lookup(record["id"])
    assert (record["strong_model"], record["weak_model"]) == (strong, weak)
    frozen = json.loads((directory / "subject.json").read_text())
    assert frozen["agents"]["defaults"]["model"] == weak.replace("tokrouter/", "custom/")
    assert list(frozen["providers"]) == [frozen["agents"]["defaults"]["provider"]]

    original = subprocess.Popen
    def stop_at_caho(argv, *args, **kwargs):
        if "caho.run_caho" in argv:
            raise InterruptedError("native config ready")
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", stop_at_caho)
    with pytest.raises(InterruptedError, match="native config ready"):
        jobs.generate(directory, record)
    native = json.loads((directory / "native.json").read_text())
    assert native["editor"]["model"] == native["meta_model"]["model"] == strong
    assert Path(native["subject"]["runtime_config"]) == directory / "subject.json"


def test_history_maps_old_presets_without_changing_their_models(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path))
    monkeypatch.setattr(jobs, "environment", lambda: tmp_path)
    for letter, preset in (("a", "mixed"), ("b", "deepseek")):
        directory = tmp_path / (letter * 32)
        directory.mkdir()
        jobs.write(directory / "job.json", {"model": preset, "phase": "done"})
    rows = {r["model"]: r for r in jobs.history()["runs"]}
    assert rows["mixed"]["strong_model"] == jobs.DEFAULT_STRONG
    assert rows["deepseek"]["strong_model"] == jobs.DEFAULT_WEAK
    assert all(r["weak_model"] == jobs.DEFAULT_WEAK for r in rows.values())


def test_selected_roles_require_their_own_connection_and_matching_subject(tmp_path, monkeypatch):
    from caho.runtime.appworld_host import freeze_subject
    from raven.config.schema import Config

    config = Config.model_validate({"providers": {"deepseek": {"apiKey": "test-key"}}})
    with pytest.raises(ValueError, match="strong model tokrouter/gpt-6.2-sol"):
        jobs.role_connection(config, jobs.DEFAULT_STRONG, "strong")
    routed = Config.model_validate({"providers": {"custom": {"endpoints": [
        {"label": "gateway", "apiBase": "https://tokrouter.ai/api/v1", "apiKey": "test-key"},
    ]}}})
    assert jobs.role_connection(routed, jobs.DEFAULT_STRONG, "weak")[:2] == ("custom/gpt-6.2-sol", "custom")
    pinned = tmp_path / "pinned.json"
    jobs.write(pinned, {"agents": {"defaults": {"model": jobs.DEFAULT_WEAK}}})
    monkeypatch.setenv("RAVEN_HARNESS_SUBJECT", str(pinned))
    with pytest.raises(ValueError, match="selected weak model"):
        freeze_subject(pinned, tmp_path / "subject.json", jobs.DEFAULT_STRONG)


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


@pytest.mark.skipif(sys.platform != "linux" or os.geteuid() != 0, reason="Needs Linux editor UID")
def test_cached_editor_runtime_repairs_a_stale_package_path():
    import sysconfig
    import tempfile

    import pydantic
    from caho.runtime.privsep import PrivSep, ensure_sandbox_python

    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        os.chmod(root, 0o755)
        dependencies = str(Path(pydantic.__file__).parents[1])
        python = ensure_sandbox_python(Path(root), host_purelib=dependencies)
        site_dir = Path(sysconfig.get_path("purelib", vars={"base": str(python.parent.parent)}))
        link = site_dir / "_caho_host_site.pth"
        link.write_text("/expired-build-environment\n")
        assert ensure_sandbox_python(Path(root), host_purelib=dependencies) == python
        subprocess.run(PrivSep().wrap([str(python), "-c", "from pydantic import ValidationError"]), check=True)
