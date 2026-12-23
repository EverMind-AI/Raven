"""Check real npm/npx repair using an inert loopback package, without vendor Agent or model execution."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from raven.agent.subagent.adapter_install import npx_target
from raven.agent.subagent.backends.env import resolve_program
from raven.utils.install_process import start_install_process, target_complete

pytestmark = pytest.mark.integration


def test_real_npx_residual_manifest_and_owned_npm_repair(tmp_path, monkeypatch):
    name, version = "@raven-install-fixture/agent", "1.0.0"
    spec = f"{name}@{version}"
    meta = {"name": name, "version": version, "bin": {"raven-install-fixture": "entry.js"}}
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for path, body in (
            ("package.json", json.dumps(meta).encode()),
            ("entry.js", b"#!/usr/bin/env node\nconsole.log('inert fixture');\n"),
            ("cli-entry.js", b"#!/usr/bin/env node\nconsole.log('inert fixture');\n"),
            ("cli.js", b"#!/usr/bin/env node\nconsole.log('inert fixture');\n"),
        ):
            row = tarfile.TarInfo("package/" + path)
            row.mode, row.size = 0o755, len(body)
            tar.addfile(row, io.BytesIO(body))
    payload = output.getvalue()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode()

    class Registry(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urllib.parse.unquote(self.path)
            if path.endswith("fixture.tgz"):
                body, content = payload, "application/octet-stream"
            elif path.rstrip("/") in ("/" + name, "/" + spec, "/" + name + "/" + version):
                release = {
                    **meta,
                    "dist": {
                        "tarball": f"http://127.0.0.1:{self.server.server_port}/fixture.tgz",
                        "integrity": integrity,
                    },
                }
                data = (
                    release
                    if path.endswith("/" + version)
                    else {"name": name, "dist-tags": {"latest": version}, "versions": {version: release}}
                )
                body, content = json.dumps(data).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Registry)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG"}
    }
    home, cache = tmp_path / "home", tmp_path / "cache"
    home.mkdir()
    userconfig, globalconfig = tmp_path / "npmrc", tmp_path / "npmrc-global"
    userconfig.touch()
    globalconfig.touch()
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "appdata"),
        LOCALAPPDATA=str(home / "local"),
        npm_config_cache=str(cache),
        npm_config_userconfig=str(userconfig),
        npm_config_globalconfig=str(globalconfig),
        npm_config_registry=f"http://127.0.0.1:{server.server_port}",
        npm_config_audit="false",
        npm_config_fund="false",
        npm_config_fetch_retries="0",
        npm_config_yes="true",
        RAVEN_NO_MIRROR="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    npm, npx = shutil.which("npm", path=env["PATH"]), shutil.which("npx", path=env["PATH"])
    if not npm or not npx:
        server.shutdown()
        server.server_close()
        pytest.skip("Real npm/npx are not installed")

    def run(argv):
        return subprocess.run(
            resolve_program(argv, env, batch_files=True),
            env=env,
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=45,
        )

    command = [npx, "--yes", f"--package={spec}", "--", "node", "-e", "0"]
    try:
        cold = run(command)
        assert cold.returncode == 0, cold.stderr
        entry = next(path for path in (cache / "_npx").iterdir() if (path / "package.json").is_file())
        root_manifest = (entry / "package.json").read_bytes()
        (entry / "node_modules").rename(tmp_path / "first-modules")
        restored = run(command)
        assert restored.returncode == 0, restored.stderr
        binary = entry / "node_modules" / name / "entry.js"
        assert binary.is_file()
        assert (entry / "package.json").read_bytes() == root_manifest
        binary.rename(tmp_path / "removed-entry.js")
        shallow = run(command)
        assert shallow.returncode == 0
        npx_repaired_bin = binary.is_file()
        if npx_repaired_bin:
            binary.rename(tmp_path / "removed-entry-after-control.js")
        target = npx_target(entry, spec)
        target.update(boundary=str(entry), repair_tree=str(entry / "node_modules"))
        assert not target_complete(target)

        def install(package):
            argv = resolve_program(
                [npm, "install", "--prefix", str(entry), "--global=false", "--save-exact", "--ignore-scripts", package],
                env,
                batch_files=True,
            )
            job = start_install_process(
                argv,
                env=env,
                cwd=str(tmp_path),
                resource=Path(target["resource"]),
                complete_file=entry / "package.json",
                validation=target,
                timeout=30,
            )
            try:
                job.process.wait(timeout=40)
            except subprocess.TimeoutExpired:
                job.stop()
                job.process.wait(timeout=10)
                raise
            return job

        failed = install("@raven-install-fixture/not-found@1.0.0")
        assert failed.process.returncode != 0 and failed.status()["state"] == "failed"
        assert not target_complete(target)
        repaired = install(spec)
        assert repaired.process.returncode == 0, repaired.status()
        assert repaired.status()["state"] == "succeeded" and target_complete(target)
        assert binary.is_file()
        evidence = {
            "scope": "real npm/npx with inert fixture; not vendor Agent/platform acceptance",
            "node": run(["node", "--version"]).stdout.strip(),
            "npm": run([npm, "--version"]).stdout.strip(),
            "cold": True,
            "residual_root_manifest_restored": True,
            "npx_repaired_missing_bin": npx_repaired_bin,
            "explicit_worker_repair_verified": True,
            "failed_install": True,
            "retry_prepared": True,
            "userconfig_unchanged": userconfig.read_bytes() == b"" and globalconfig.read_bytes() == b"",
        }
        assert evidence["userconfig_unchanged"]
        from dataclasses import replace

        from raven.agent.subagent.installer import INSTALL_RECIPES, InstallationService, _Attempt

        monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
        (tmp_path / "raven").mkdir()
        recipe = replace(
            INSTALL_RECIPES["qwen_code"], package=name, candidate_version=version, executable="raven-install-fixture"
        )
        managed = tmp_path / "raven/tools/npm"
        global_env = {
            **env,
            "PATH": env["PATH"] + os.pathsep + str(managed if os.name == "nt" else managed / "bin"),
            "npm_config_ignore_scripts": "false",
            "npm_config_allow_scripts": name,
            "npm_config_strict_allow_scripts": "true",
        }
        attempt = _Attempt(operation={})
        assert not managed.exists()
        asyncio.run(InstallationService(timeout=30)._install_npm(recipe, attempt, global_env))
        assert len(attempt.targets) == 1 and target_complete(attempt.targets[0])
        assert userconfig.read_bytes() == b"" and globalconfig.read_bytes() == b""
        evidence["cold_global_prefix_with_script_preflight"] = True
        if where := os.environ.get("RAVEN_INSTALL_EVIDENCE_DIR"):
            folder = Path(where)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "real-npm-repair.json").write_text(json.dumps(evidence, indent=2) + "\n")
    finally:
        server.shutdown()
        server.server_close()
