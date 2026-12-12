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


async def dispatch_after_restart(name, task):
    """Fresh process: reload the roster and submit a normal parent-agent spawn."""
    import asyncio

    from raven.agent.subagent.manager import SubagentManager
    from raven.agent.subagent.spawn_tool import SpawnTool
    from raven.config.loader import load_config
    from raven.providers.factory import make_provider
    from raven.sandbox.config import SandboxConfig

    config = load_config()
    manager = SubagentManager(
        provider=make_provider(config, model="custom/runner"),
        workspace=config.workspace_path,
        model="custom/runner",
        agents=config.subagents.agents,
        sandbox_config=SandboxConfig(backend="none"),
    )
    assert name in manager.registry.roster_text()
    tool = SpawnTool(manager)
    key = "tui:harness-reuse-fixture"
    tool.set_context("tui", "harness-reuse-fixture", key)
    receipt = await tool.execute(
        task_summary="Use the installed Harness", prompt_template=task, subagent=name, node_id="reuse"
    )
    assert "started" in receipt, receipt
    async with asyncio.timeout(60):
        while manager.get_running_count():
            await asyncio.sleep(0.05)
    (output,) = manager.session_dir_for(key).rglob("reuse.out.md")
    print(output.read_text())


def install_and_dispatch(record, directory, task):
    import asyncio
    from types import SimpleNamespace

    from raven.agent.subagent.registry import AgentRegistry
    from raven.config.update_subagents import get_agents
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.harness import register_harness_methods
    from raven.rpc.methods.subagents import subagents_list

    registry = AgentRegistry()
    loop = SimpleNamespace(apply_agents=registry.apply)
    dispatcher = Dispatcher()
    register_harness_methods(dispatcher, agent_loop_factory=lambda: loop)
    frame = {"jsonrpc": "2.0", "id": 1, "method": "harness.install", "params": {"id": record["id"]}}
    response = asyncio.run(dispatcher.dispatch(frame))
    assert "result" in response, response
    name = response["result"]["name"]
    assert asyncio.run(dispatcher.dispatch(frame)) == response
    assert sum(agent["name"] == name for agent in get_agents()) == 1
    row = next(r for r in asyncio.run(subagents_list({"probe": False}))["rows"] if r["name"] == name)
    assert row["enabled"] and row["configured"] and row["rook"]
    assert jobs.history()["runs"][0]["installed_agent"] == name
    shutil.rmtree(directory)
    assert registry.backend(name) is not None
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio,sys; from tests.test_harness_workbench import dispatch_after_restart; "
            "asyncio.run(dispatch_after_restart(*sys.argv[1:]))",
            name,
            task,
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_selected_source_package_is_discovered_and_dispatched(tmp_path, monkeypatch):
    from raven.agent.subagent.vendored_agents import discover_product_rows
    from raven.utils.commands import command_tokens

    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()

    (source / "selected.txt").write_text("baseline")
    git("add", "selected.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "baseline")
    base = git("rev-parse", "HEAD")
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
    record = {"id": "b" * 32, "base": base, "train": ["82e2fac_2"], "weak_model": "custom/runner"}
    digest = jobs.package(tmp_path, record, sha)
    archive = tmp_path / "harness.tar.gz"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    roster = tmp_path / "downloaded-agents"
    home = roster / ("appworld-" + record["id"][:12])
    with tarfile.open(archive) as fp:
        fp.extractall(home, filter="data")
    assert (home / "selected.txt").read_text() == "graded"
    manifest = json.loads((home / "harness-version.json").read_text())
    assert (manifest["selected"], manifest["strong_model"], manifest["weak_model"]) == (
        sha,
        "tokrouter/gpt-6.2-sol",
        "custom/runner",
    )
    assert manifest["base"] == base != sha
    (row,) = discover_product_rows(roster)
    assert row.enabled and row.kind == "cli"
    assert row.test_prompt == record["train"][0]
    import asyncio

    from raven.agent.subagent.probe import run_test

    measured = asyncio.run(run_test(row, source="config"))
    assert measured.ok, measured.detail
    assert json.loads(measured.reply) == {"task": "82e2fac_2", "passed": True}
    cmd = [arg if arg != "{prompt}" else "no task ID" for arg in command_tokens(row.command)]
    invalid = subprocess.run(cmd, cwd=home, capture_output=True, text=True)
    assert invalid.returncode and "Supply one AppWorld task ID" in invalid.stderr
    record["sha256"] = digest
    jobs.try_package(tmp_path, record)
    assert record["trial"] == {"task": "82e2fac_2", "passed": True}
    record["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        jobs.try_package(tmp_path, record)
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    directory = jobs.runs() / record["id"]
    directory.mkdir(parents=True)
    shutil.copyfile(archive, directory / "harness.tar.gz")
    record.update(phase="done", sha256=digest, mode="standard", dev=[], model="custom", created=1)
    jobs.write(directory / "job.json", record)
    assert json.loads(install_and_dispatch(record, directory, "82e2fac_3")) == {"task": "82e2fac_3", "passed": True}


def test_legacy_appworld_connection_test_uses_training_data_after_run_cleanup(tmp_path, monkeypatch):
    from raven.agent.subagent.probe import PROBE_PROMPT, _cli_test_input
    from raven.config.schema import ThirdPartyCliSubagentConfig
    from raven.ops.harness_install import install_root

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    job = "b" * 32
    name = "appworld-" + job[:12]
    (tmp_path / "train.txt").write_text("82e2fac_1\n")
    cfg = ThirdPartyCliSubagentConfig(
        name=name,
        command="fixture {prompt}",
        timeout=500,
        cwd=str(install_root(job) / name),
        env={"RAVEN_HARNESS_APPWORLD": str(tmp_path)},
    )
    assert _cli_test_input(cfg, 60) == ("82e2fac_1", 500)
    assert _cli_test_input(cfg.model_copy(update={"cwd": str(tmp_path)}), 60) == (PROBE_PROMPT, 60)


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
    jobs.write(
        host,
        {
            "providers": {"deepseek": {"apiKey": "test-key"}, "openai": {"apiKey": "other"}},
            "agents": {"defaults": {"model": "another-model"}},
        },
    )
    frozen = freeze_subject(subject_source(checkout), tmp_path / "subject.json")
    payload = json.loads(frozen.read_bytes())
    assert payload["agents"]["defaults"]["model"] == "deepseek/deepseek-flash"
    assert set(payload["providers"]) == {"deepseek"}
    assert payload["providers"]["deepseek"]["api_key"] == "test-key"
    assert frozen.stat().st_mode & 0o077 == 0


@pytest.mark.skipif(os.name != "posix", reason="Worker uses POSIX advisory locks")
@pytest.mark.parametrize(
    ("params", "strong", "weak"),
    [
        ({"model": "mixed"}, "tokrouter/gpt-6.2-sol", "deepseek/deepseek-flash"),
        (
            {"strong_model": "deepseek/deepseek-flash", "weak_model": "custom/runner"},
            "deepseek/deepseek-flash",
            "custom/runner",
        ),
        (
            {"strong_model": "custom/runner", "weak_model": "tokrouter/gpt-6.2-sol"},
            "custom/runner",
            "tokrouter/gpt-6.2-sol",
        ),
        (
            {
                "model": "deepseek",
                "evaluation": {
                    "concurrency": 2,
                    "task_timeout_s": 600,
                    "repair_targets_per_round": 1,
                    "retest_interval": 2,
                    "retest_trials": 4,
                },
            },
            "deepseek/deepseek-flash",
            "deepseek/deepseek-flash",
        ),
    ],
)
def test_selected_roles_reach_native_caho_and_subject(tmp_path, monkeypatch, params, strong, weak):
    from raven.rpc.models import HarnessStartParams

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    monkeypatch.delenv("RAVEN_HARNESS_SUBJECT", raising=False)
    jobs.write(
        tmp_path / "config.json",
        {
            "providers": {
                "custom": {"apiBase": "https://tokrouter.ai/api/v1", "apiKey": "test-key", "models": ["runner"]},
                "deepseek": {"apiKey": "test-key"},
            }
        },
    )
    monkeypatch.setattr(jobs, "environment", lambda: tmp_path)
    from caho.runtime.appworld_host import subject_source

    monkeypatch.setattr("caho.runtime.appworld_host.subject_source", lambda _, model: subject_source(tmp_path, model))
    (tmp_path / "train.txt").write_text("a")
    (tmp_path / "dev.txt").write_text("b")

    def spawn(*args, env, **kwargs):
        monkeypatch.setenv("RAVEN_HARNESS_SUBJECT", env["RAVEN_HARNESS_SUBJECT"])

    with monkeypatch.context() as patch:
        patch.setattr(jobs.subprocess, "Popen", spawn)
        mode = "standard" if "evaluation" in params else "smoke"
        record = jobs.launch(**HarnessStartParams(mode=mode, tasks=[], **params).model_dump())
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
    if settings := params.get("evaluation"):
        assert record["evaluation"] == settings
        assert native["subject"]["conc"] == 2
        assert native["subject"]["task_timeout_s"] == 600
        assert native["caho"]["repair_targets_per_round"] == 1
        assert native["caho"]["periodic_k3_every"] == 2
        assert native["caho"]["periodic_k"] == 4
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
    routed = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "endpoints": [
                        {"label": "gateway", "apiBase": "https://tokrouter.ai/api/v1", "apiKey": "test-key"},
                    ]
                }
            }
        }
    )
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


def test_dataset_generation_and_replay_through_model_provider(tmp_path, monkeypatch):
    """Two configured roles read an unknown extension over the tool-call protocol."""
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from raven.ops import harness_dataset

    seen = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model = payload["model"]
            seen.append(model)
            messages = payload["messages"]
            if messages[-1]["role"] == "tool":
                content = messages[-1]["content"]
                assert "sample-material" in content
                new_input = "fresh-reuse-sample-material" in content
                if new_input:
                    assert "Summarize the dataset." in messages[0]["content"]
                message = {
                    "role": "assistant",
                    "content": "Summarize the dataset."
                    if "editor" in model
                    else ("Read fresh input." if new_input else "Read one sample."),
                }
                finish = "stop"
            else:
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "read1",
                            "type": "function",
                            "function": {
                                "name": "read_dataset",
                                "arguments": json.dumps(
                                    {"name": next(iter(json.loads(messages[1]["content"])["files_in_bytes"]))}
                                ),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            response = json.dumps(
                {
                    "id": "fixture",
                    "object": "chat.completion",
                    "created": 1,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
        monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
        workspace = tmp_path / "workspace"
        uploads = workspace / "uploads"
        uploads.mkdir(parents=True)
        (uploads / "sample.records").write_bytes(b"sample-material")
        jobs.write(
            tmp_path / "config.json",
            {
                "agents": {"defaults": {"workspace": str(workspace)}},
                "providers": {
                    "custom": {
                        "apiBase": f"http://127.0.0.1:{server.server_port}/v1",
                        "apiKey": "fixture",
                        "models": ["editor", "runner"],
                        "protocol": "chat",
                    },
                },
            },
        )
        with monkeypatch.context() as patch:
            patch.setattr(jobs.subprocess, "Popen", lambda *a, **kw: None)
            record = jobs.launch(
                strong_model="custom/editor",
                weak_model="custom/runner",
                files=["uploads/sample.records"],
                goal="Read the sample",
                max_rounds=2,
            )
        directory = jobs.lookup(record["id"])
        (uploads / "sample.records").write_text("changed after submission")
        assert jobs.worker(record["id"]) == 0, jobs.status(directory)
        record = jobs.status(directory)
        assert record["output"] == "Read one sample." and record["rounds"] == 2
        with tarfile.open(directory / "harness.tar.gz") as archive:
            assert set(archive.getnames()) == {"subagent.json", "harness-version.json", "run.py"}
            archive.extractall(tmp_path / "agent", filter="data")
        asyncio.run(harness_dataset.replay(directory, record))
        assert record["output"] == "Read one sample."
        (uploads / "sample.records").write_bytes(b"sample-material")
        request = json.dumps({"files": record["files"], "task": record["goal"]})
        result = subprocess.run(
            [sys.executable, str(tmp_path / "agent/run.py"), request], capture_output=True, text=True, timeout=60
        )
        assert result.returncode == 0, result.stderr
        assert "Read one sample." in result.stdout
        assert [m.split("/")[-1] for m in seen] == ["editor", "editor", "runner", "runner"] * 2 + ["runner"] * 4
        from raven.ops import harness_samples
        from tests.test_harness_round_controls import eventually

        original = (directory / "job.json").read_bytes()
        (uploads / "sample.records").write_bytes(b"new sample-material")
        args = (record["id"], "1" * 32, 1, "Read this new file", ["uploads/sample.records"], True)
        receipt = harness_samples.start(*args)
        assert harness_samples.start(*args) == receipt
        eventually(lambda: harness_samples.history(directory)[0]["phase"] != "running")
        (trial,) = harness_samples.history(directory)
        assert trial["phase"] == "done", trial
        assert trial["output"] == trial["baseline"] == "Read one sample."
        assert trial["version"] == "R1"
        assert (directory / "samples" / receipt["id"] / "inputs/sample.records").read_bytes() == b"new sample-material"
        assert (directory / "inputs/sample.records").read_bytes() == b"sample-material"
        assert (directory / "job.json").read_bytes() == original
        (uploads / "sample.records").unlink()
        (uploads / "fresh.records").write_text("fresh-reuse-sample-material")
        fresh_request = json.dumps({"task": "Inspect the fresh input", "files": ["uploads/fresh.records"]})
        assert "Read fresh input." in install_and_dispatch(record, directory, fresh_request)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_dataset_snapshots_only_uploaded_regular_files(tmp_path):
    from raven.ops.harness_dataset import snapshot_uploads

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    secret = tmp_path / "private"
    secret.write_text("outside")
    (uploads / "link").symlink_to(secret)
    for index, ref in enumerate(("uploads/link", "uploads/../private", str(secret))):
        with pytest.raises((ValueError, OSError)):
            snapshot_uploads(tmp_path, [ref], tmp_path / str(index))


@pytest.mark.asyncio
async def test_dataset_views_cover_spreadsheets_pictures_and_unrecognized_bytes(tmp_path):
    from PIL import Image

    from raven.ops.harness_dataset import DatasetReader
    from tests.test_knowledge_parser_excel import _xlsx

    sheet = tmp_path / "table.xlsx"
    sheet.write_bytes(_xlsx({"Samples": [["Category", "Count"], ["widgets", "12"]]}))
    photo = tmp_path / "photo.rawfile"
    Image.new("RGB", (3, 4)).save(photo, format="JPEG")
    binary = tmp_path / "bytes"
    binary.write_bytes(bytes(range(256)))
    note = tmp_path / "encoded.note"
    note.write_text("inventory", encoding="utf-16")
    reader = DatasetReader({p.name: p for p in [sheet, photo, binary, note]})
    assert await reader.read(note.name, 3) == "entory"
    assert "widgets" in await reader.read(sheet.name)
    (image,) = await reader.read(photo.name, view="image")
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert await reader.read(binary.name, 250, view="hex") == "fafbfcfdfeff"


def test_configured_keyless_provider_is_available_to_both_roles(tmp_path, monkeypatch):
    from raven.config.loader import load_config

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    jobs.write(
        tmp_path / "config.json",
        {
            "providers": {"ollama": {"apiBase": "http://localhost:11434", "models": ["runner", "editor"]}},
            "agents": {"defaults": {"provider": "ollama", "model": "ollama/runner"}},
        },
    )
    config = load_config()
    options = jobs.model_options(config)
    assert options[0] == "ollama-chat/runner"
    assert "ollama-chat/editor" in options
    for role in ("strong", "weak"):
        assert jobs.role_connection(config, "runner", role)[:2] == ("ollama-chat/runner", "ollama_chat")


def test_default_editor_is_selectable_for_a_tokrouter_connection_without_a_model_list(tmp_path, monkeypatch):
    from raven.config.loader import load_config

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    jobs.write(
        tmp_path / "config.json", {"providers": {"custom": {"apiBase": "https://tokrouter.ai/v1", "apiKey": "test"}}}
    )
    monkeypatch.setattr("raven.rpc.methods.model._provider_models", lambda *args, **kwargs: [])
    assert "custom/gpt-6.2-sol" in jobs.model_options(load_config())


def test_partial_progress_survives_an_editor_failure_in_an_existing_run(tmp_path):
    from raven.ops.harness_progress import progress

    record = {"phase": "failed", "mode": "standard"}
    jobs.write(tmp_path / "job.json", record)
    (tmp_path / "worker.log").write_text(
        "[caho] baseline H_0: clean_acc=100.0% (K=1, valid=12/12, infra_excluded=0)\n"
        "[caho] ===== ROUND 1/2 (ablation=none, H=H_0) =====\n"
        "[caho:red] flips=1, admitted=1, pool=1\n[caho:blue] target=private-description\n"
        "RuntimeError: All Raven-Code editors exited 1 without a patch: ModuleNotFoundError: pydantic\n"
    )
    snapshot = progress(tmp_path, record)
    assert snapshot.pop("updated") > 0
    assert snapshot == dict(
        stage="editing",
        round_index=1,
        baseline_trials=12,
        baseline_valid=12,
        baseline_score=1,
        pool_size=1,
        missing_dependency="pydantic",
    )


def test_live_baseline_counts_completed_traces_and_keeps_zero_scores(tmp_path):
    from raven.ops.harness_progress import milestone, progress

    record = {"phase": "baseline", "mode": "smoke"}
    jobs.write(tmp_path / "job.json", record)
    anchors = tmp_path / (tmp_path.name + "_smoke") / "clean_anchors/H_0"
    anchors.mkdir(parents=True)
    (anchors / "clean_a_k0.json").touch()
    (anchors / "clean_b_k0.tmp").touch()
    assert progress(tmp_path, record)["baseline_trials"] == 1
    assert milestone("[caho] baseline H_0: clean_acc=0.0% (K=1, valid=1/1)")["baseline_score"] == 0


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


def test_coach_delivers_at_round_boundary_and_reopens_after_completion(tmp_path, monkeypatch):
    import asyncio

    from raven.ops import harness_coach as coach
    from raven.ops import harness_dataset

    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path))
    job = "c" * 32
    directory = tmp_path / job
    directory.mkdir()
    (directory / "inputs").mkdir()
    (directory / "inputs/sample.dat").write_text("example")
    record = dict(
        id=job,
        strong_model="custom/editor",
        weak_model="custom/runner",
        train=[],
        dev=[],
        phase="preparing",
        dataset="files",
        mode="standard",
        max_rounds=2,
        goal="Summarize",
        optimization_goal="Use plain language",
        tool_iterations=5,
        coach_enabled=True,
    )
    jobs.save_job(directory, record)
    requests = []

    async def respond(model, instructions, task, reader, **kwargs):
        if not reader.files:
            assert '"phase": "done"' in task and not kwargs
            return "Two rounds finished."
        assert kwargs["tool_iterations"] == 5
        if model.endswith("editor"):
            requests.append(task)
            if len(requests) == 1:
                first = await coach.send(job, "direction", "Include units", "unique")
                duplicate = await coach.send(job, "direction", "Include units", "unique")
                assert first == duplicate
                assert first["messages"][0]["target_round"] == 2
                assert "read_round" not in first["messages"][0]
            else:
                with pytest.raises(ValueError, match="upcoming"):
                    await coach.send(job, "direction", "Too late", "other")
        return "summary"

    monkeypatch.setattr(harness_dataset, "run_model", respond)
    with jobs._lock():
        asyncio.run(harness_dataset.generate(directory, record))
        jobs.save_job(directory, record)
    assert "Include units" not in requests[0] and "Include units" in requests[1]
    assert all("Use plain language" in request for request in requests)
    result = asyncio.run(coach.send(job, "question", "How did it go?", "question"))
    assert result["messages"][0]["read_round"] == 2
    assert result["messages"][1]["reply"] == "Two rounds finished."
    assert result["next_round"] is None and coach.read(job) == result
    assert [e["phase"] for e in record["timeline"]] == [
        "preparing",
        "editing",
        "evaluating",
        "editing",
        "evaluating",
        "done",
    ]


def test_native_coach_restores_history_and_routes_normal_chat_turns(tmp_path, monkeypatch):
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace

    from raven.agent.loop.turn_path import TurnPathMixin
    from raven.ops import harness_chat, harness_coach, harness_dataset
    from raven.session.manager import SessionManager
    from raven.spine.message import ChatType, Source
    from raven.spine.turn import Origin, TurnRequest

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    job = "a" * 32
    directory = jobs.runs() / job
    directory.mkdir(parents=True)
    jobs.save_job(
        directory,
        dict(
            id=job,
            train=[],
            dev=[],
            phase="editing",
            mode="standard",
            model="custom",
            strong_model="custom/editor",
            weak_model="custom/worker",
            max_rounds=2,
            coach_enabled=True,
        ),
    )
    manager = SessionManager(tmp_path / "workspace")
    runner = SimpleNamespace(sessions=manager, hooks=[], _now_fn=datetime.now)

    async def answer(model, system, prompt, files):
        assert model == "custom/editor" and '"phase": "editing"' in prompt
        return "The editor is working."

    async def turn(text, turn_id):
        req = TurnRequest(
            origin=Origin.USER,
            source=Source("tui", "test", "user", ChatType.DM),
            conversation=key,
            text=text,
            turn_id=turn_id,
        )
        result, _ = await TurnPathMixin._process_message(runner, req, origin=Origin.USER)
        return result

    monkeypatch.setattr(harness_dataset, "run_model", answer)
    with jobs._lock():
        asyncio.run(harness_coach.send(job, "question", "Earlier question", "old"))
        key = harness_chat.open_chat(manager, job)["id"]
        assert key == "tui:harness-" + job
        assert asyncio.run(turn("How is it going?", "ask")) == "The editor is working."
        asyncio.run(turn("Next round: Include units", "direction"))
        assert harness_coach.begin_round(directory, 1) == "Include units"
        restored = SessionManager(tmp_path / "workspace")
        assert harness_chat.open_chat(restored, job)["id"] == key
        users = [m["content"] for m in restored.peek(key).messages if m["role"] == "user"]
        assert users == ["Earlier question", "How is it going?", "Next round: Include units"]


def test_round_goals_replace_at_a_boundary_and_are_frozen_on_retry(tmp_path, monkeypatch):
    import asyncio

    from raven.ops import harness_coach as coach

    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path))
    job = "4" * 32
    run = tmp_path / job
    run.mkdir()
    record = dict(
        id=job, phase="paused", mode="standard", max_rounds=3, coach_enabled=True, optimization_goal="Original priority"
    )
    jobs.write(run / "job.json", record)
    first = coach.round_input(run, 1, record["optimization_goal"])
    for n, goal in enumerate(("Count rows", "Count unique serial numbers")):
        asyncio.run(coach.send(job, "goal", goal, str(n), expected_round=2))
    assert coach.round_input(run, 1, "Something else") == first
    assert coach.round_input(run, 2, "Original priority")["goal"] == "Count unique serial numbers"
    with pytest.raises(ValueError, match="started"):
        asyncio.run(coach.send(job, "goal", "arrived late", "late", expected_round=2))
    assert coach.goal_at(run, record, 1) == "Original priority"
    assert coach.goal_at(run, record, 2) == "Count unique serial numbers"
    assert coach.round_input(run, 3, "Original priority")["goal"] == "Count unique serial numbers"


def test_new_appworld_sample_uses_same_task_and_versioned_packages(tmp_path, monkeypatch):
    from raven.ops import harness_rounds as rounds
    from raven.ops import harness_samples as samples

    directory = tmp_path / "run"
    directory.mkdir()
    row = dict(
        id="f" * 32,
        train=["old"],
        dev=[],
        phase="done",
        base="initial-sha",
        selected="selected-sha",
        sha256="final-digest",
        strong_model="editor",
        weak_model="worker",
    )
    jobs.write(directory / "job.json", row)
    rounds.publish(
        directory, 1, 1, dict(version="H_1", outcome="accepted", examples=[], candidates=1), sha=row["selected"]
    )
    sample = directory / "samples/test"
    sample.mkdir(parents=True)
    jobs.write(
        sample / "result.json",
        dict(
            id="test",
            created=1,
            phase="running",
            task="1abcdef_1",
            round_index=1,
            compare=True,
            files=[],
            model="worker",
        ),
    )
    calls = []
    monkeypatch.setattr(jobs, "package", lambda stage, record, sha: "digest-" + sha)

    def trial(stage, record, *, task, archive, subject):
        calls.append((task, record["sha256"], archive.parent))
        record["trial"] = dict(task=task, passed=len(calls) == 1)

    monkeypatch.setattr(jobs, "try_package", trial)
    samples.execute(directory, sample)
    result = samples.history(directory)[0]
    assert result["phase"] == "done" and result["output"] == "true" and result["baseline"] == "false"
    assert calls[0] == ("1abcdef_1", "final-digest", directory)
    assert calls[1][:2] == ("1abcdef_1", "digest-initial-sha")
    assert rounds.load(directory / "job.json") == row


@pytest.mark.asyncio
async def test_started_run_gets_coach_even_if_client_disconnects(tmp_path, monkeypatch):
    import asyncio
    import threading

    from raven.config.loader import load_config
    from raven.ops import harness_chat
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.harness import register_harness_methods
    from raven.session.resolve import manager_for

    job = "a" * 32
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    jobs.write(tmp_path / "config.json", {"agents": {"defaults": {"workspace": str(tmp_path / "workspace")}}})
    launched, release, bound = threading.Event(), threading.Event(), threading.Event()
    directory = jobs.runs() / job
    directory.mkdir(parents=True)
    record = dict(id=job, mode="smoke", phase="done", model="mixed")
    jobs.write(directory / "job.json", record)

    def launch(**params):
        launched.set()
        assert release.wait(timeout=5)
        return record

    open_chat = harness_chat.open_chat

    def bind(manager, run):
        row = open_chat(manager, run)
        bound.set()
        return row

    monkeypatch.setattr(jobs, "launch", launch)
    monkeypatch.setattr(harness_chat, "open_chat", bind)
    dispatcher = Dispatcher()
    register_harness_methods(dispatcher)
    request = asyncio.create_task(
        dispatcher.dispatch({"jsonrpc": "2.0", "id": 1, "method": "harness.start", "params": {"mode": "smoke"}})
    )
    try:
        assert await asyncio.to_thread(launched.wait, 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    finally:
        release.set()
    assert await asyncio.to_thread(bound.wait, 5)
    session = manager_for(None, load_config()).peek(harness_chat.PREFIX + job)
    assert session.metadata["harness_run"] == job
