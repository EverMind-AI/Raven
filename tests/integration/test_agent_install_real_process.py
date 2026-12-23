"""Installation lock ownership and failure recovery using local fake downloaders only."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from raven.agent.subagent import adapter_install, installer
from raven.agent.subagent.backends import env as agent_env
from raven.utils.install_process import resource_busy, start_install_process
from tests.integration import install_fixtures

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.name == "nt", reason="POSIX lock inheritance proof")]

FAKE = '''"""A local stand-in that writes one completion marker without downloading anything."""
import os, pathlib, subprocess, sys, time
marker, log = map(pathlib.Path, sys.argv[1:3])
with log.open('a') as f: f.write('start ' + str(os.getpid()) + '\\n')
if os.environ.get('FAIL'):
    sys.stderr.write(os.environ.get('TEST_API_KEY', 'failed'))
    raise SystemExit(3)
if os.environ.get('TREE'):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    marker.with_suffix('.pid').write_text(str(child.pid))
time.sleep(float(os.environ.get('DELAY', '0.5')))
marker.write_text('{}')
'''


def wait_until(check, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.02)
    raise AssertionError("fake installation did not reach its expected state")


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake.py"
    script.write_text(FAKE)
    marker, log = tmp_path / "complete.json", tmp_path / "starts.log"
    return {
        "argv": [sys.executable, str(script), str(marker), str(log)],
        "env": dict(os.environ),
        "cwd": str(tmp_path),
        "resource": tmp_path / "cache.lock",
        "complete_file": marker,
    }, log


def test_two_workers_recheck_completion_under_the_same_lock(fake):
    spec, log = fake
    first = start_install_process(**spec)
    second = start_install_process(**spec)
    assert first.process.wait(timeout=15) == 0
    assert second.process.wait(timeout=15) == 0
    assert len(log.read_text().splitlines()) == 1
    assert not resource_busy(spec["resource"])


def test_a_killed_lock_owner_leaves_the_live_downloader_holding_the_lock(fake):
    spec, log = fake
    spec["env"]["DELAY"] = "1"
    first = start_install_process(**spec)
    wait_until(lambda: first.status().get("pid"))
    os.kill(first.process.pid, signal.SIGKILL)
    first.process.wait(timeout=5)
    assert resource_busy(spec["resource"])
    second = start_install_process(**spec)
    assert second.process.wait(timeout=15) == 0
    assert len(log.read_text().splitlines()) == 1


def test_node_keeps_the_inherited_lock_after_its_worker_dies(fake):
    spec, log = fake
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed only to verify the real Node process descriptor policy")
    script = (
        "const fs=require('fs'); const [marker,log]=process.argv.slice(1); "
        "fs.appendFileSync(log,'start\\n'); setTimeout(()=>fs.writeFileSync(marker,'{}'),1200)"
    )
    spec["argv"] = [node, "-e", script, str(spec["complete_file"]), str(log)]
    first = start_install_process(**spec)
    wait_until(lambda: log.exists())
    first.process.kill()
    first.process.wait(timeout=5)
    assert resource_busy(spec["resource"])
    second = start_install_process(**spec)
    assert second.process.wait(timeout=15) == 0
    assert log.read_text().splitlines() == ["start"]


def test_a_killed_requesting_backend_cannot_release_a_downloaders_lock(fake):
    spec, log = fake
    spec["env"]["DELAY"] = "1"
    root = str(Path(__file__).resolve().parents[2])
    request = Path(spec["cwd"]) / "request.json"
    request.write_text(
        json.dumps(
            {
                **{key: value for key, value in spec.items() if key != "env"},
                "resource": str(spec["resource"]),
                "complete_file": str(spec["complete_file"]),
            }
        )
    )
    code = (
        "import json,sys,time,os; from pathlib import Path; "
        "from raven.utils.install_process import start_install_process; "
        "s=json.load(open(sys.argv[1])); s['env']=dict(os.environ); s['resource']=Path(s['resource']); "
        "s['complete_file']=Path(s['complete_file']); p=start_install_process(**s); time.sleep(60)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", code, str(request)],
        env={**spec["env"], "PYTHONPATH": root},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_until(lambda: log.exists())
        parent.kill()
        parent.wait(timeout=5)
        assert resource_busy(spec["resource"])
        second = start_install_process(**spec)
        assert second.process.wait(timeout=15) == 0
        assert len(log.read_text().splitlines()) == 1
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


def test_failure_is_redacted_and_a_real_failure_can_be_retried(fake):
    spec, log = fake
    secret = "local-only-test-credential-123456"
    first = start_install_process(**{**spec, "env": {**spec["env"], "FAIL": "1", "TEST_API_KEY": secret}})
    assert first.process.wait(timeout=15) == 3
    assert secret not in first.status()["detail"]
    assert not spec["complete_file"].exists()
    second = start_install_process(**spec)
    assert second.process.wait(timeout=15) == 0
    assert len(log.read_text().splitlines()) == 2


def test_timeout_kills_the_owned_process_tree(fake):
    spec, _ = fake
    spec["env"].update(TREE="1", DELAY="60")
    job = start_install_process(**spec, timeout=1)
    pid_file = spec["complete_file"].with_suffix(".pid")
    wait_until(pid_file.exists)
    child = int(pid_file.read_text())
    assert job.process.wait(timeout=15) == 124

    def ended():
        try:
            return Path(f"/proc/{child}/stat").read_text().split()[2] == "Z"
        except FileNotFoundError:
            return True

    wait_until(ended)
    assert not resource_busy(spec["resource"])


NPM = '''"""A fake npm that installs a local test entry and package identity only."""
import json, os, pathlib, sys, time
args = sys.argv[1:]
if args == ['--version']:
    print('10.9.9')
    raise SystemExit(0)
prefix = pathlib.Path(args[args.index('--prefix')+1])
spec = next(a for a in args if a.startswith('@qwen-code/'))
name, version = spec.rsplit('@', 1)
with pathlib.Path(os.environ['CALL_LOG']).open('a') as f: f.write('install\\n')
time.sleep(float(os.environ.get('DELAY', '0.1')))
if os.environ.get('EMPTY_INSTALL'): raise SystemExit(0)
package = prefix / 'lib/node_modules' / name
package.mkdir(parents=True, exist_ok=True)
(package / 'package.json').write_text(json.dumps({'name':name,'version':version}))
(package/'cli-entry.js').write_text('fixture')
(package/'cli.js').write_text('fixture')
if os.environ.get('PARTIAL_INSTALL'): raise SystemExit(3)
bindir = prefix / 'bin'
bindir.mkdir(exist_ok=True)
entry = bindir / 'qwen'
entry.write_text('#!/bin/sh\\nexit 0\\n')
entry.chmod(0o755)
if os.environ.get('POST_INSTALL_FAIL'): raise SystemExit(3)
'''


@pytest.fixture
def service_env(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    node = bindir / "node"
    node.write_text("#!/bin/sh\necho v22.24.0\n")
    node.chmod(0o755)
    npm = bindir / "npm"
    npm.write_text(f"#!{sys.executable}\n" + NPM)
    npm.chmod(0o755)
    home = tmp_path / "raven"
    monkeypatch.setenv("RAVEN_HOME", str(home))
    shell = {"HOME": str(tmp_path), "PATH": f"{bindir}:/usr/bin:/bin", "CALL_LOG": str(tmp_path / "calls")}
    monkeypatch.setattr(agent_env, "_LOGIN_ENV", shell)
    monkeypatch.setattr(agent_env, "refresh_login_shell_env", lambda: True)
    service = installer.InstallationService(accepted_targets=frozenset({installer._acceptance_key("qwen_code")}))
    return service, shell, home


async def finish(service):
    tasks = [entry.task for entry in service.attempts.values() if entry.task]
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=15)
    return service.status("qwen_code")


async def test_coordinator_deduplicates_verifies_and_rechecks_removed_artifacts(service_env):
    service, shell, home = service_env
    first = await service.start("qwen_code")
    second = await service.start("qwen_code")
    assert first["started"] is True and second["started"] is False
    assert first["installation"]["operation"]["id"] == second["installation"]["operation"]["id"]
    status = await finish(service)
    assert status["operation"]["state"] == "succeeded", status
    assert status["prepared"] is True
    assert Path(shell["CALL_LOG"]).read_text() == "install\n"
    executable = home / "tools/npm/bin/qwen"
    assert str(executable.parent) in agent_env.login_shell_env()["PATH"].split(os.pathsep)
    executable.unlink()
    assert service.status("qwen_code")["prepared"] is False
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True
    assert executable.is_file()
    assert Path(shell["CALL_LOG"]).read_text() == "install\ninstall\n"


async def test_same_version_partial_install_can_be_retried_and_a_nonexecutable_entry_repaired(service_env):
    service, shell, home = service_env
    shell["PARTIAL_INSTALL"] = "1"
    await service.start("qwen_code")
    assert (await finish(service))["operation"]["state"] == "failed"
    manifest = home / "tools/npm/lib/node_modules/@qwen-code/qwen-code/package.json"
    assert json.loads(manifest.read_text())["version"] == "0.30.5"
    shell.pop("PARTIAL_INSTALL")
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True
    entry = home / "tools/npm/bin/qwen"
    entry.chmod(0o644)
    assert service.status("qwen_code")["prepared"] is False
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True
    assert len(Path(shell["CALL_LOG"]).read_text().splitlines()) == 3


async def test_failed_same_version_repair_cannot_reuse_an_old_success_receipt(service_env):
    service, shell, home = service_env
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True
    entry = home / "tools/npm/bin/qwen"
    entry.unlink()
    shell["POST_INSTALL_FAIL"] = "1"
    await service.start("qwen_code")
    failed = await finish(service)
    assert failed["operation"]["state"] == "failed"
    assert entry.exists()
    assert failed["prepared"] is not True
    shell.pop("POST_INSTALL_FAIL")
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True
    assert len(Path(shell["CALL_LOG"]).read_text().splitlines()) == 3


@pytest.mark.parametrize("identity", [("other-package", "0.30.5"), ("@qwen-code/qwen-code", "0.30.4"), (None, None)])
async def test_missing_entry_with_an_unknown_or_different_package_identity_is_still_a_conflict(service_env, identity):
    service, shell, home = service_env
    manifest = home / "tools/npm/lib/node_modules/@qwen-code/qwen-code/package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"name": identity[0], "version": identity[1]}))
    await service.start("qwen_code")
    assert (await finish(service))["operation"]["error_code"] == "version_conflict"
    assert not Path(shell["CALL_LOG"]).exists()


async def test_coordinator_blocks_explicit_path_before_any_install(service_env):
    from types import SimpleNamespace

    from raven.agent.subagent.presets import third_party_subagent_preset

    service, shell, _ = service_env
    row = third_party_subagent_preset("qwen_code")
    row["env"] = {"PATH": shell["PATH"]}
    await service.start("qwen_code", configurations=(SimpleNamespace(**row),))
    status = await finish(service)
    assert status["operation"]["error_code"] == "path_unreachable"
    assert not Path(shell["CALL_LOG"]).exists()


async def test_coordinator_rejects_zero_exit_without_the_actual_entry(service_env):
    service, shell, _ = service_env
    shell["EMPTY_INSTALL"] = "1"
    await service.start("qwen_code")
    status = await finish(service)
    assert status["operation"]["state"] == "failed"
    assert status["prepared"] is False
    shell.pop("EMPTY_INSTALL")
    await service.start("qwen_code")
    assert (await finish(service))["prepared"] is True


async def test_coordinator_close_stops_owned_installers(service_env):
    service, shell, _ = service_env
    shell["DELAY"] = "60"
    await service.start("qwen_code")
    for _ in range(200):
        if Path(shell["CALL_LOG"]).exists():
            break
        await asyncio.sleep(0.01)
    assert Path(shell["CALL_LOG"]).exists()
    await service.close()
    status = service.status("qwen_code")
    assert status["operation"]["error_code"] == "interrupted"
    assert all(attempt.process.process.poll() is not None for attempt in service.attempts.values())


async def test_path_priority_conflict_never_overwrites_the_existing_program(service_env):
    service, shell, _ = service_env
    existing = Path(shell["PATH"].split(os.pathsep)[0]) / "qwen"
    existing.write_text("#!/bin/sh\nexit 0\n")
    existing.chmod(0o755)
    await service.start("qwen_code")
    assert (await finish(service))["operation"]["error_code"] == "existing_installation"
    assert not Path(shell["CALL_LOG"]).exists()


async def test_close_during_spawn_still_reaps_the_owned_installer(service_env, monkeypatch):
    import threading

    service, shell, _ = service_env
    entered = threading.Event()
    original = installer.start_install_process

    def slow_spawn(*args, **kwargs):
        entered.set()
        time.sleep(0.3)
        return original(*args, **kwargs)

    monkeypatch.setattr(installer, "start_install_process", slow_spawn)
    await service.start("qwen_code")
    for _ in range(200):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    await service.close()
    assert service.status("qwen_code")["operation"]["error_code"] == "interrupted"
    assert all(attempt.process.process.poll() is not None for attempt in service.attempts.values())


async def test_two_candidate_versions_cannot_overwrite_each_other_after_preflight(service_env, monkeypatch):
    import threading
    from dataclasses import replace

    first, shell, _ = service_env
    second = installer.InstallationService(accepted_targets=first.accepted_targets)
    original = installer.start_install_process
    barrier = threading.Barrier(2)

    def simultaneous(*args, **kwargs):
        barrier.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(installer, "start_install_process", simultaneous)
    recipes = dict(installer.INSTALL_RECIPES)
    recipes["qwen_code"] = replace(recipes["qwen_code"], candidate_version="0.30.4")
    monkeypatch.setattr(installer, "INSTALL_RECIPES", recipes)
    await first.start("qwen_code")
    recipes = {**recipes, "qwen_code": replace(recipes["qwen_code"], candidate_version="0.30.5")}
    monkeypatch.setattr(installer, "INSTALL_RECIPES", recipes)
    await second.start("qwen_code")
    outcomes = await asyncio.gather(finish(first), finish(second))
    assert sorted(item["operation"]["state"] for item in outcomes) == ["failed", "succeeded"]
    assert (
        next(item for item in outcomes if item["operation"]["state"] == "failed")["operation"]["error_code"]
        == "version_conflict"
    )
    assert Path(shell["CALL_LOG"]).read_text() == "install\n"


MIRROR_NPM = '''"""A mirror installer stand-in that never contacts a registry."""
import json, os, pathlib, sys, time
prefix = pathlib.Path.cwd()
manifest = prefix / 'package.json'
before = manifest.stat().st_mtime_ns
data = json.loads(manifest.read_text())
log = pathlib.Path(os.environ['MIRROR_LOG'])
with log.open('a') as f: f.write(json.dumps({'start':os.getpid(),'verb':sys.argv[1]})+'\\n')
if os.environ.get('MIRROR_MUTATE'):
    for name in data['dependencies']:
        (prefix/'node_modules'/name/'dep.js').unlink(missing_ok=True)
    pathlib.Path(os.environ['MUTATION_MARKER']).write_text('mutated')
time.sleep(float(os.environ.get('DELAY','0.4')))
if before != manifest.stat().st_mtime_ns:
    with log.open('a') as f: f.write(json.dumps({'overlap':True})+'\\n')
if os.environ.get('MIRROR_FAIL'): raise SystemExit(3)
for name, version in data['dependencies'].items():
    package = prefix / 'node_modules' / name
    package.mkdir(parents=True, exist_ok=True)
    (package/'package.json').write_text(json.dumps({'name':name,'version':version if version[0].isdigit() else '1.0.0','bin':{'adapter':'cli.js'}}))
    (package/'dep.js').write_text('module.exports=1;\\n')
    (package/'cli.js').write_text("require('./dep.js');\\n")
'''


@pytest.fixture
def mirror(tmp_path):
    binary = tmp_path / "bin"
    binary.mkdir()
    npm = binary / "npm"
    npm.write_text(f"#!{sys.executable}\n" + MIRROR_NPM)
    npm.chmod(0o755)
    cache = tmp_path / "cache"
    log = tmp_path / "mirror.log"
    env = {**os.environ, "PATH": f"{binary}:/usr/bin:/bin", "MIRROR_LOG": str(log), "RAVEN_NO_MIRROR": "1"}
    return cache, log, env


@pytest.mark.parametrize("kill", ["backend", "worker"])
def test_mirror_transaction_survives_backend_or_worker_death_without_another_writer(mirror, tmp_path, kill):
    import hashlib

    from raven.utils import mirrors

    cache, log, env = mirror
    env["DELAY"] = "1"
    root = str(Path(__file__).resolve().parents[2])
    code = (
        "import os,sys; from pathlib import Path; from raven.utils import mirrors; from tests.integration import install_fixtures; "
        "r=mirrors._npx_request(['@local/adapter@1.0.0']); "
        "install_fixtures.install(r,dict(os.environ),None,Path(sys.argv[1]))"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", code, str(cache)],
        env={**env, "PYTHONPATH": root},
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    prefix = cache / hashlib.sha256(b"@local/adapter@1.0.0").hexdigest()[:16]
    try:
        wait_until(log.exists)
        if kill == "backend":
            parent.kill()
            parent.wait(timeout=5)
        else:
            receipts = list(prefix.glob(".install-*/result.json"))
            assert len(receipts) == 1
            worker = next(iter(prefix.glob(".install-*/spec.json"))).parent
            child = json.loads((worker / "result.json").read_text())["pid"]
            stat = Path(f"/proc/{child}/stat").read_text().split()
            worker_pid = int(stat[3])
            os.kill(worker_pid, signal.SIGKILL)
            parent.wait(timeout=5)
        assert resource_busy(prefix / ".lock")
        request = mirrors._npx_request(["@local/adapter@1.0.0"])
        assert install_fixtures.install(request, env, None, cache) == prefix
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        # If the worker dies, its child finishes without a receipt, so the next writer may repair sequentially.
        assert not any(call.get("overlap") for call in calls)
        assert len(calls) == (1 if kill == "backend" else 2)
        assert (prefix / ".installed").is_file()
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


def test_mirror_exact_cache_reuses_and_failed_in_place_update_requires_repair(mirror, tmp_path):
    from raven.utils import mirrors

    cache, log, env = mirror
    exact = mirrors._npx_request(["@local/adapter@1.0.0"])
    prefix = install_fixtures.install(exact, env, None, cache)
    assert install_fixtures.install(exact, env, None, cache) == prefix
    assert len(log.read_text().splitlines()) == 1
    tagged = mirrors._npx_request(["@local/adapter@latest"])
    tagged_prefix = install_fixtures.install(tagged, env, None, cache)
    assert (
        install_fixtures.install(tagged, {**env, "PATH": str(tmp_path / "missing-bin")}, None, cache) == tagged_prefix
    )
    assert not (tagged_prefix / ".download.pending").exists()
    assert install_fixtures.install(tagged, {**env, "MIRROR_FAIL": "1"}, None, cache) is None
    assert not install_fixtures.complete(tagged_prefix, {"private": True, "dependencies": {"@local/adapter": "latest"}})
    assert install_fixtures.install(tagged, env, None, cache) == tagged_prefix
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [call["verb"] for call in calls] == ["install", "install", "update", "install"]


def test_mirror_write_then_failure_cannot_reuse_a_broken_dependency_tree(mirror, tmp_path):
    from raven.utils import mirrors

    cache, _, env = mirror
    request = mirrors._npx_request(["@local/adapter@latest"])
    prefix = install_fixtures.install(request, env, None, cache)
    mutated = tmp_path / "mutated"
    assert (
        install_fixtures.install(
            request, {**env, "MIRROR_MUTATE": "1", "MUTATION_MARKER": str(mutated), "MIRROR_FAIL": "1"}, None, cache
        )
        is None
    )
    assert mutated.exists()
    assert (prefix / ".installed").exists()
    assert (prefix / ".download.pending").exists()
    assert not install_fixtures.complete(prefix, {"private": True, "dependencies": {"@local/adapter": "latest"}})
    node = shutil.which("node")
    if node:
        cli = prefix / "node_modules/@local/adapter/cli.js"
        assert subprocess.run([node, str(cli)], capture_output=True).returncode != 0
    assert install_fixtures.install(request, env, None, cache) == prefix
    assert not (prefix / ".download.pending").exists()
    if node:
        assert subprocess.run([node, str(cli)], capture_output=True).returncode == 0


@pytest.mark.parametrize("kill", ["backend", "worker"])
def test_mirror_write_then_crash_keeps_taint_until_a_locked_repair(mirror, tmp_path, kill):
    from raven.utils import mirrors

    cache, log, env = mirror
    request = mirrors._npx_request(["@local/adapter@latest"])
    prefix = install_fixtures.install(request, env, None, cache)
    mutated = tmp_path / "mutated"
    root = str(Path(__file__).resolve().parents[2])
    code = (
        "import os,sys; from pathlib import Path; from raven.utils import mirrors; from tests.integration import install_fixtures; "
        "r=mirrors._npx_request(['@local/adapter@latest']); install_fixtures.install(r,dict(os.environ),None,Path(sys.argv[1]))"
    )
    childenv = {
        **env,
        "MIRROR_MUTATE": "1",
        "MIRROR_FAIL": "1",
        "MUTATION_MARKER": str(mutated),
        "DELAY": "1",
        "PYTHONPATH": root,
    }
    parent = subprocess.Popen(
        [sys.executable, "-c", code, str(cache)], env=childenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        wait_until(mutated.exists)
        if kill == "backend":
            parent.kill()
        else:
            receipt = next(
                data
                for file in prefix.glob(".install-*/result.json")
                if (data := json.loads(file.read_text())).get("state") == "running"
            )
            owner = int(Path(f"/proc/{receipt['pid']}/stat").read_text().split()[3])
            os.kill(owner, signal.SIGKILL)
        parent.wait(timeout=5)
        assert resource_busy(prefix / ".lock")
        assert not install_fixtures.complete(prefix, {"private": True, "dependencies": {"@local/adapter": "latest"}})
        assert install_fixtures.install(request, env, None, cache) == prefix
        assert not (prefix / ".download.pending").exists()
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        assert len(calls) == 3
        assert not any(call.get("overlap") for call in calls)
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


NPX = '''"""A fake npx with an environment-relative cache, without any network access."""
import hashlib, json, os, pathlib, sys, time
spec = next(a.split('=',1)[1] for a in sys.argv[1:] if a.startswith('--package='))
name,version = spec.rsplit('@',1)
entry = pathlib.Path(os.environ['npm_config_cache']) / '_npx' / hashlib.sha512(spec.encode()).hexdigest()[:16]
with pathlib.Path(os.environ['NPX_LOG']).open('a') as f: f.write(str(entry.resolve())+'\\n')
time.sleep(0.7)
package = entry / 'node_modules' / name
package.mkdir(parents=True,exist_ok=True)
(package/'package.json').write_text(json.dumps({'name':name,'version':version,'bin':{'adapter':'cli.js'}}))
(package/'cli.js').write_text('// Fake local entry.\\n')
(entry/'package.json').write_text(json.dumps({'dependencies':{name:version}}))
'''


def test_different_backend_directories_share_one_launch_relative_npx_cache(tmp_path):
    root = str(Path(__file__).resolve().parents[2])
    project = tmp_path / "project"
    project.mkdir()
    binary = tmp_path / "bin"
    binary.mkdir()
    npx = binary / "npx"
    npx.write_text(f"#!{sys.executable}\n" + NPX)
    npx.chmod(0o755)
    log = tmp_path / "writers"
    env = {
        **os.environ,
        "PATH": f"{binary}:/usr/bin:/bin",
        "PYTHONPATH": root,
        "NPX_LOG": str(log),
        "RAVEN_NO_MIRROR": "1",
    }
    code = (
        "import os,sys; from pathlib import Path; from raven.acp_client.npx_fetch import _npm_cache_root,cache_key; "
        "from raven.agent.subagent.adapter_install import npx_target; from raven.utils.install_process import start_install_process; "
        "spec='@local/adapter@1.0.0'; env=dict(os.environ); root=_npm_cache_root({'npm_config_cache':'cache'},sys.argv[1]); "
        "env['npm_config_cache']=str(root); target=npx_target(root/'_npx'/cache_key(spec),spec); "
        "job=start_install_process(['npx','--package='+spec,'--','node','-e','0'],env=env,cwd=sys.argv[1],resource=Path(target['resource']),complete_file=Path(target['entry_manifest']),validation=target); "
        "sys.exit(job.process.wait(timeout=15))"
    )
    parents = []
    try:
        for name in ("one", "two"):
            folder = tmp_path / name
            folder.mkdir()
            parents.append(
                subprocess.Popen(
                    [sys.executable, "-c", code, str(project)],
                    cwd=folder,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        for parent in parents:
            assert parent.wait(timeout=20) == 0
        assert len(log.read_text().splitlines()) == 1
        assert log.read_text().startswith(str(project / "cache"))
        assert not (tmp_path / "one/cache").exists()
        assert not (tmp_path / "two/cache").exists()
    finally:
        for parent in parents:
            if parent.poll() is None:
                parent.kill()
                parent.wait()


RUNTIME_FAKE = '''"""Populate a disposable adapter tree with inert fixture artifacts."""
import json, os, pathlib, sys, time
validation, log = map(pathlib.Path, sys.argv[1:3])
target = json.loads(validation.read_text())
active=log.with_suffix('.active')
try:
    active.mkdir()
except FileExistsError:
    log.with_suffix('.overlap').write_text('overlapping writer')
    raise SystemExit(9)
try:
    with log.open('a') as stream: stream.write('start\\n')
    time.sleep(float(os.environ.get('DELAY','0.05')))
    def write_package(package,meta):
        package.mkdir(parents=True,exist_ok=True)
        (package/'package.json').write_text(json.dumps({'name':meta.get('identity',meta['name']),'version':meta['version'],'bin':{'adapter':'entry.js'}}))
        for name in ['entry.js']+meta.get('files',[])+meta.get('executables',[]):
            path=package/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('inert fixture')
            path.chmod(0o755)
        for component in meta.get('components',[]):
            write_package(package/'node_modules'/component['name'],component)
    write_package(pathlib.Path(target['manifest']).parent,target)
    pathlib.Path(target['entry_manifest']).write_text('{}')
    if os.environ.get('WRITE_THEN_FAIL'): raise SystemExit(3)
finally:
    active.rmdir()
'''


@pytest.fixture
def runtime_cache(tmp_path):
    from raven.acp_client.npx_fetch import cache_key
    from raven.agent.subagent.adapter_install import npx_target

    spec = "@agentclientprotocol/claude-agent-acp@0.117.1"
    entry = tmp_path / "cache" / "_npx" / cache_key(spec)
    target = npx_target(entry, spec)
    package = Path(target["manifest"]).parent
    package.mkdir(parents=True, exist_ok=True)
    (package / "package.json").write_text(
        json.dumps({"name": target["name"], "version": target["version"], "bin": {"adapter": "entry.js"}})
    )
    (package / "entry.js").write_text("fixture wrapper without its runtime")
    Path(target["entry_manifest"]).write_text("{}")
    request = tmp_path / "validation.json"
    request.write_text(json.dumps(target))
    script = tmp_path / "fake-runtime.py"
    script.write_text(RUNTIME_FAKE)
    log = tmp_path / "starts.log"
    return {
        "argv": [sys.executable, str(script), str(request), str(log)],
        "env": dict(os.environ),
        "cwd": str(tmp_path),
        "resource": Path(target["resource"]),
        "complete_file": Path(target["entry_manifest"]),
        "validation": target,
    }, log


def test_adapter_runtime_repair_cannot_reuse_the_wrapper_after_a_written_failure(runtime_cache):
    from raven.utils.install_process import target_complete

    spec, log = runtime_cache
    spec["env"]["WRITE_THEN_FAIL"] = "1"
    failed = start_install_process(**spec)
    assert failed.process.wait(timeout=15) == 3
    assert not target_complete(spec["validation"])
    assert (Path(spec["validation"]["manifest"]).parent / "entry.js").exists()
    assert (failed.directory / "previous_modules").is_dir()
    spec["env"].pop("WRITE_THEN_FAIL")
    repaired = start_install_process(**spec)
    assert repaired.process.wait(timeout=15) == 0, repaired.status()
    assert target_complete(spec["validation"])
    assert log.read_text().splitlines() == ["start", "start"]
    assert not log.with_suffix(".overlap").exists()


def test_adapter_repair_downloader_holds_its_lock_after_worker_death(runtime_cache):
    from raven.utils.install_process import target_complete

    spec, log = runtime_cache
    spec["env"]["DELAY"] = "0.7"
    first = start_install_process(**spec)
    wait_until(lambda: log.exists())
    first.process.kill()
    first.process.wait(timeout=5)
    assert resource_busy(spec["resource"])
    second = start_install_process(**spec)
    assert second.process.wait(timeout=15) == 0, second.status()
    assert target_complete(spec["validation"])
    assert log.read_text().splitlines() == ["start", "start"]
    assert not log.with_suffix(".overlap").exists()


def test_adapter_repair_does_not_replace_an_unknown_cache_package(runtime_cache):
    spec, log = runtime_cache
    manifest = Path(spec["validation"]["manifest"])
    data = json.loads(manifest.read_text())
    data["name"] = "unrelated-package"
    manifest.write_text(json.dumps(data))
    job = start_install_process(**spec)
    assert job.process.wait(timeout=15) != 0
    assert job.status()["detail"].startswith("cache_conflict:")
    assert json.loads(manifest.read_text())["name"] == "unrelated-package"
    assert not log.exists()


@pytest.fixture
async def slow_adapter(tmp_path, monkeypatch, runtime_cache):
    from types import SimpleNamespace

    from raven.acp_client import npx_fetch
    from raven.utils import mirrors

    spec, log = runtime_cache
    bindir = tmp_path / "runtime-bin"
    bindir.mkdir()
    (bindir / "node").write_text("#!/bin/sh\necho v22.24.0\n")
    npm = """import os,pathlib,sys
if sys.argv[1:]==['--version']:
    print('10.9.9')
elif sys.argv[1:]==['config','get','cache']:
    file=pathlib.Path.cwd()/'.npmrc'
    settings=dict(line.split('=',1) for line in file.read_text().splitlines() if '=' in line) if file.exists() else {}
    print(settings.get('cache',str(pathlib.Path(os.environ['HOME'])/'.npm')))
else:
    import runpy
    sys.argv=FAKE_ARGUMENTS
    runpy.run_path(sys.argv[0],run_name='__main__')
"""
    (bindir / "npm").write_text(f"#!{sys.executable}\n" + npm.replace("FAKE_ARGUMENTS", repr(spec["argv"][1:])))
    (bindir / "npx").write_text(
        f'#!{sys.executable}\nimport runpy,sys\nsys.argv={spec["argv"][1:]!r}\nrunpy.run_path(sys.argv[0],run_name="__main__")\n'
    )
    for path in bindir.iterdir():
        path.chmod(0o755)
    home = tmp_path / "raven"
    home.mkdir()
    shell = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{bindir}:/usr/bin:/bin",
        "npm_config_cache": str(tmp_path / "cache"),
        "DELAY": "1.2",
    }
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(agent_env, "_LOGIN_ENV", shell)
    monkeypatch.setattr(agent_env, "refresh_login_shell_env", lambda: True)

    async def passthrough(command, env, cwd):
        return command

    monkeypatch.setattr(mirrors, "package_launch_async", passthrough)
    monkeypatch.setattr(mirrors, "npm_registry_env", lambda *args: {})
    service = installer.InstallationService(
        accepted_targets=frozenset({installer._acceptance_key("claude_code")}), timeout=2
    )
    env = SimpleNamespace(service=service, shell=shell, home=home, log=log, spec=spec, jobs=[], tmp_path=tmp_path)
    yield env
    await service.close()
    owned = [job for key, job in npx_fetch._fetches.items() if key.startswith(str(tmp_path))]
    if owned:
        await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), timeout=10)
    for job in env.jobs:
        await asyncio.to_thread(job.process.wait, timeout=10)


@pytest.mark.parametrize("source", ["npx", "mirror_thread"])
@pytest.mark.parametrize("fails", [False, True])
async def test_owned_adapter_download_remains_running_and_deduplicated_until_its_real_terminal(
    slow_adapter, monkeypatch, source, fails
):
    from raven.utils import mirrors

    env = slow_adapter
    if fails:
        env.shell["WRITE_THEN_FAIL"] = "1"
    if source == "mirror_thread":

        def select(*args):
            import time

            time.sleep(0.1)
            return {}

        monkeypatch.setattr(mirrors, "npm_registry_env", select)
    first = await env.service.start("claude_code")
    await asyncio.to_thread(wait_until, lambda: env.log.exists())
    await asyncio.sleep(0.3)
    status = env.service.status("claude_code")
    assert status["operation"]["state"] == "running"
    assert status["operation"]["error_code"] is None
    assert not status["operation"]["retryable"]
    assert resource_busy(env.spec["resource"])
    repeated = await env.service.start("claude_code")
    assert repeated["started"] is False
    assert repeated["installation"]["operation"]["id"] == first["installation"]["operation"]["id"]
    await asyncio.wait_for(env.service.attempts[env.service._key("claude_code")].task, timeout=10)
    final = env.service.status("claude_code")
    assert final["operation"]["state"] == ("failed" if fails else "succeeded"), final
    assert final["prepared"] is (not fails)
    assert not resource_busy(env.spec["resource"])
    assert env.log.read_text().splitlines() == ["start"]
    if fails:
        assert final["operation"]["retryable"]
        env.shell.pop("WRITE_THEN_FAIL")
        retried = await env.service.start("claude_code")
        assert retried["started"]
        await asyncio.wait_for(env.service.attempts[env.service._key("claude_code")].task, timeout=10)
        assert env.service.status("claude_code")["prepared"] is True
        assert env.log.read_text().splitlines() == ["start", "start"]


@pytest.mark.parametrize("kind", ["relative_environment", "project_config"])
async def test_workspace_cache_disagreement_is_blocked_instead_of_claimed_prepared(slow_adapter, kind):

    env = slow_adapter
    workspace = env.tmp_path / "scratch/workspace"
    workspace.mkdir(parents=True)
    if kind == "relative_environment":
        env.shell["npm_config_cache"] = "cache"
    else:
        env.shell.pop("npm_config_cache")
        (env.home / ".npmrc").write_text("cache=./install-cache\n")
        (workspace / ".npmrc").write_text("cache=./workspace-cache\n")
    install = adapter_install.cache_status(
        ["npx", "-y", "@agentclientprotocol/claude-agent-acp@0.117.1"], env=env.shell, cwd=str(env.home)
    )
    launch = adapter_install.cache_status(
        ["npx", "-y", "@agentclientprotocol/claude-agent-acp@0.117.1"], env=env.shell, cwd=str(workspace)
    )
    assert install["entry"] != launch["entry"]
    refused = await env.service.start("claude_code")
    assert refused["started"] is False
    assert refused["installation"]["availability"] == "blocked"
    assert refused["installation"]["reason"] == "cache_identity_unproven"
    assert refused["installation"]["prepared"] is None
    assert not env.log.exists()


async def test_explicit_absolute_cache_remains_the_actual_launch_cache_across_project_configuration(slow_adapter):

    env = slow_adapter
    workspace = env.tmp_path / "scratch/workspace"
    workspace.mkdir(parents=True)
    (env.home / ".npmrc").write_text("cache=./install-cache\n")
    (workspace / ".npmrc").write_text("cache=./workspace-cache\n")
    await env.service.start("claude_code")
    await asyncio.wait_for(env.service.attempts[env.service._key("claude_code")].task, timeout=10)
    assert env.service.status("claude_code")["prepared"] is True
    command = ["npx", "-y", "@agentclientprotocol/claude-agent-acp@0.117.1"]
    install = adapter_install.cache_status(command, env=env.shell, cwd=str(env.home))
    launch = adapter_install.cache_status(command, env=env.shell, cwd=str(workspace))
    assert install["entry"] == launch["entry"]
    assert install["complete"] and launch["complete"]


@pytest.fixture
async def native_service(tmp_path, monkeypatch, request):
    import hashlib
    import io
    import zipfile
    from dataclasses import replace
    from types import SimpleNamespace

    from raven.agent.subagent.native_assets import NATIVE_ASSETS

    preset = getattr(request, "param", "antigravity")
    target = {
        "antigravity": ("linux", "x64", "glibc"),
        "kiro": ("linux", "x64", "glibc"),
        "hermes": ("darwin", "arm64", ""),
    }[preset]
    original = next(row for row in NATIVE_ASSETS if row.preset == preset and (row.system, row.arch, row.libc) == target)
    entry = {"antigravity": "antigravity", "kiro": "kirocli/bin/kiro-cli", "hermes": "bin/hermes"}[preset]
    prefix = "Hermes Agent.app/Contents/Resources/agent-payload/" if preset == "hermes" else ""
    rows = [
        (entry, b"#!/bin/sh\nexit 97\n", 0o100755),
        ("install.sh", b'raise SystemExit("vendor installer must not run")', 0o100755),
    ]
    required = ()
    if preset == "hermes":
        manifest = {
            "target": "darwin-arm64",
            "runtime": {
                "commands": {"hermes": "bin/hermes"},
                "storePython": "tools/python/bin/python3.14",
                "sitePackages": "venv/lib/python3.14/site-packages",
            },
        }
        rows += [
            ("manifest.json", json.dumps(manifest).encode(), 0o100644),
            ("hermes-agent/pyproject.toml", b"[project]", 0o100644),
            ("hermes-agent/acp_adapter/entry.py", b"fixture ACP adapter", 0o100644),
            ("tools/python/bin/python3.14", b"inert Python artifact", 0o100755),
            ("venv/lib/python3.14/site-packages/acp/__init__.py", b"inert SDK", 0o100644),
        ]
        required = ("manifest.json", "hermes-agent/pyproject.toml", "hermes-agent/acp_adapter/entry.py")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for name, data, mode in rows:
            info = zipfile.ZipInfo(prefix + name)
            info.create_system = 3
            info.external_attr = mode << 16
            zipped.writestr(info, data)
    body = buffer.getvalue()
    payload = tmp_path / "fake-asset.zip"
    payload.write_bytes(body)
    pin = replace(
        original,
        url="https://native.example.test/fixed/asset.zip",
        algorithm="sha256",
        digest=hashlib.sha256(body).hexdigest(),
        format="zip",
        entry=entry,
        size=len(body),
        max_download=len(body) + 1024,
        max_expanded=1024 * 1024,
        strip_prefix=prefix,
        required=required,
    )
    home = tmp_path / "raven"
    shell = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "NATIVE_FIXTURE": str(payload),
        "NATIVE_LOG": str(tmp_path / "downloads"),
    }
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(agent_env, "_LOGIN_ENV", shell)
    monkeypatch.setattr(agent_env, "refresh_login_shell_env", lambda: True)
    monkeypatch.setattr(installer, "_native_candidate", lambda _: pin)
    monkeypatch.setattr(
        installer, "_program_version", lambda *_: pytest.fail("native install must not launch an Agent/version command")
    )
    loader = tmp_path / "local-native-loader.py"
    source_root = str(Path(__file__).resolve().parents[2])
    loader.write_text(f"""import sys,os,pathlib,time
sys.path.insert(0,{source_root!r})
from raven.utils import native_install as native
original_link=pathlib.Path.symlink_to
def guarded_link(self,target,*args,**kwargs):
    if os.environ.get('NATIVE_PUBLISH_DENIED') and self.name=='agy':
        raise PermissionError('Permission denied by local fixture')
    return original_link(self,target,*args,**kwargs)
pathlib.Path.symlink_to=guarded_link
class Body:
    def __init__(self,url):
        self.file=open(os.environ['NATIVE_FIXTURE'],'rb')
        self.url=url
        self.headers={{'Content-Length':str(pathlib.Path(os.environ['NATIVE_FIXTURE']).stat().st_size)}}
        with open(os.environ['NATIVE_LOG'],'a') as log:log.write('download\\n')
    def geturl(self):return self.url
    def read(self,size):
        time.sleep(float(os.environ.get('NATIVE_DELAY','0')))
        return self.file.read(size)
    def __enter__(self):return self
    def __exit__(self,*_):self.file.close()
native._open=Body
raise SystemExit(native.main())
""")
    start = installer.start_install_process
    jobs = []

    def local(argv, **kwargs):
        assert argv[0] == sys.executable and argv[1] == "-I" and argv[2].endswith("native_install.py")
        job = start([sys.executable, "-I", str(loader), argv[3]], **kwargs)
        jobs.append(job)
        return job

    monkeypatch.setattr(installer, "start_install_process", local)
    service = installer.InstallationService(accepted_targets=frozenset({installer._acceptance_key(preset)}))
    yield SimpleNamespace(service=service, home=home, shell=shell, pin=pin, preset=preset, jobs=jobs, payload=payload)
    await service.close()
    for job in jobs:
        if job.process.poll() is None:
            await asyncio.to_thread(job.process.wait, timeout=15)


async def finish_native(env):
    await asyncio.wait_for(env.service.attempts[env.service._key(env.preset)].task, timeout=15)
    return env.service.status(env.preset)


@pytest.mark.parametrize("native_service", ["antigravity", "kiro", "hermes"], indirect=True)
async def test_native_candidates_use_the_common_worker_and_only_activate_validated_local_fixtures(native_service):
    env = native_service
    first = await env.service.start(env.preset)
    second = await env.service.start(env.preset)
    assert first["started"] and not second["started"]
    assert first["installation"]["operation"]["id"] == second["installation"]["operation"]["id"]
    status = await finish_native(env)
    assert status["prepared"] is True, status
    alias = agent_env.managed_native_bin() / installer.INSTALL_RECIPES[env.preset].executable
    assert alias.is_symlink() and alias.is_file()
    assert env.service.status(env.preset)["operation"]["state"] == "succeeded"
    assert not resource_busy(env.home / "tools/native" / env.preset / ".installation.lock")
    alias.unlink()
    assert env.service.status(env.preset)["prepared"] is False
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True
    assert Path(env.shell["NATIVE_LOG"]).read_text().splitlines() == ["download"]


async def test_native_bad_digest_can_retry_without_changing_user_config_or_running_a_vendor_script(native_service):
    env = native_service
    user = Path(env.shell["HOME"]) / "user-config"
    user.write_text("preserved credentials and model settings fixture")
    original = env.payload.read_bytes()
    env.payload.write_bytes(b"x" * len(original))
    await env.service.start(env.preset)
    status = await finish_native(env)
    assert status["operation"]["state"] == "failed"
    assert status["operation"]["error_code"] == "checksum_mismatch"
    assert status["prepared"] is False
    assert not os.path.lexists(agent_env.managed_native_bin() / "agy")
    env.payload.write_bytes(original)
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True
    assert user.read_text() == "preserved credentials and model settings fixture"


async def test_native_shutdown_kills_only_the_owned_fake_download_and_releases_its_resource(native_service):
    env = native_service
    env.shell["NATIVE_DELAY"] = "1"
    await env.service.start(env.preset)
    await asyncio.to_thread(wait_until, lambda: Path(env.shell["NATIVE_LOG"]).exists())
    await env.service.close()
    status = env.service.status(env.preset)
    assert status["operation"]["error_code"] == "interrupted"
    assert not resource_busy(env.home / "tools/native" / env.preset / ".installation.lock")
    env.shell["NATIVE_DELAY"] = "0"
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True


async def test_native_external_path_owner_is_never_overwritten(native_service, tmp_path):
    env = native_service
    user_bin = tmp_path / "user-bin"
    user_bin.mkdir()
    user = user_bin / "agy"
    user.write_text("#!/bin/sh\nexit 97\n")
    user.chmod(0o755)
    env.shell["PATH"] = str(user_bin) + ":" + env.shell["PATH"]
    await env.service.start(env.preset)
    status = await finish_native(env)
    assert status["operation"]["error_code"] == "existing_installation"
    assert not env.jobs
    assert user.read_text() == "#!/bin/sh\nexit 97\n"


async def test_native_publication_permission_failure_recovers_without_redownloading(native_service):
    env = native_service
    env.shell["NATIVE_PUBLISH_DENIED"] = "1"
    await env.service.start(env.preset)
    status = await finish_native(env)
    assert status["operation"]["error_code"] == "permission_denied"
    assert not os.path.lexists(agent_env.managed_native_bin() / "agy")
    assert (env.home / "tools/native/antigravity/install.json").is_file()
    env.shell.pop("NATIVE_PUBLISH_DENIED")
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True
    assert Path(env.shell["NATIVE_LOG"]).read_text().splitlines() == ["download"]


async def test_native_worker_death_preserves_the_child_resource_until_validated_retry(native_service):
    env = native_service
    env.shell["NATIVE_DELAY"] = "0.7"
    await env.service.start(env.preset)
    await asyncio.to_thread(wait_until, lambda: Path(env.shell["NATIVE_LOG"]).exists())
    env.jobs[0].process.kill()
    env.jobs[0].process.wait(timeout=5)
    lock = env.home / "tools/native/antigravity/.installation.lock"
    assert resource_busy(lock)
    await asyncio.gather(env.service.attempts[env.service._key(env.preset)].task)
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True
    assert not resource_busy(lock)
    assert Path(env.shell["NATIVE_LOG"]).read_text().splitlines() == ["download"]


async def test_native_unwritable_entry_directory_blocks_before_downloading(native_service):
    env = native_service
    bindir = agent_env.managed_native_bin()
    bindir.mkdir(parents=True, exist_ok=True)
    bindir.chmod(0o500)
    if os.access(bindir, os.W_OK):
        bindir.chmod(0o755)
        pytest.skip("Run without DAC override capabilities to verify this permission boundary")
    try:
        await env.service.start(env.preset)
        status = await finish_native(env)
        assert status["operation"]["error_code"] == "permission_denied"
        assert not env.jobs
        assert not Path(env.shell["NATIVE_LOG"]).exists()
    finally:
        bindir.chmod(0o755)
    await env.service.start(env.preset)
    assert (await finish_native(env))["prepared"] is True


def test_pending_marker_does_not_modify_a_hard_linked_external_file(fake, tmp_path):
    spec, _ = fake
    user = tmp_path / "user-data"
    user.write_text("preserve this data")
    pending = tmp_path / "pending"
    os.link(user, pending)
    spec["validation"] = {
        "manifest": str(tmp_path / "unused"),
        "name": "fixture",
        "version": "1",
        "executable": str(tmp_path / "unused-entry"),
        "pending_file": str(pending),
    }
    job = start_install_process(**spec)
    assert job.process.wait(timeout=15) != 0
    assert user.read_text() == "preserve this data"
    assert pending.read_text() == "incomplete"


def test_pending_marker_refuses_a_symbolic_link_before_mutation(fake, tmp_path):
    spec, log = fake
    user = tmp_path / "user-data"
    user.write_text("preserve this data")
    pending = tmp_path / "pending"
    pending.symlink_to(user)
    spec["validation"] = {
        "manifest": str(tmp_path / "unused"),
        "name": "fixture",
        "version": "1",
        "executable": str(tmp_path / "unused-entry"),
        "pending_file": str(pending),
    }
    job = start_install_process(**spec)
    assert job.process.wait(timeout=15) != 0
    assert user.read_text() == "preserve this data"
    assert pending.is_symlink() and not log.exists()
