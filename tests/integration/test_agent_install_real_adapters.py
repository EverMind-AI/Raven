"""Opt-in real SDK installation and original ACP launch, without authentication or model requests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import shutil
from pathlib import Path

import pytest

from raven.acp_client.client import AcpClient
from raven.acp_client.protocol import initialize_params
from raven.agent.subagent.backends import env as backend_env
from raven.agent.subagent.installer import InstallationService, _acceptance_key, _program_version
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.utils.install_process import target_complete

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("RAVEN_REAL_ADAPTER_ACCEPTANCE") != "1", reason="Real SDK download is opt-in"),
]


@pytest.mark.parametrize("preset", ["claude_code", "codex"])
async def test_real_prepared_adapter_uses_the_original_launch_and_initialize(tmp_path, monkeypatch, preset):
    inherited = dict(os.environ)
    env = {
        key: value
        for key, value in inherited.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG"}
        or key.lower() in {"https_proxy", "http_proxy", "all_proxy", "no_proxy", "ssl_cert_file", "ssl_cert_dir"}
    }
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        directory = tmp_path / key.lower()
        directory.mkdir()
        env[key] = str(directory)
    for key in ("RAVEN_HOME", "TMP", "TEMP", "TMPDIR"):
        directory = tmp_path / key.lower()
        directory.mkdir(exist_ok=True)
        env[key] = str(directory)
    for key in ("npm_config_userconfig", "npm_config_globalconfig"):
        file = tmp_path / key
        file.touch()
        env[key] = str(file)
    env.update(
        npm_config_cache=str(tmp_path / "npm-cache"),
        npm_config_registry="https://registry.npmjs.org/",
        npm_config_ignore_scripts="true",
        npm_config_audit="false",
        npm_config_fund="false",
        npm_config_update_notifier="false",
        RAVEN_NO_MIRROR="1",
        CI="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(backend_env, "_LOGIN_ENV", env)
    monkeypatch.setattr(backend_env, "_LOGIN_ENV_FAILED", False)
    service = InstallationService(accepted_targets=frozenset({_acceptance_key(preset)}))
    client = None
    root = Path(__file__).resolve().parents[2]
    evidence = {
        "preset": preset,
        "scope": "installation and original launch/initialize only",
        "outcome": "failed",
        "sent_methods": [],
        "head": inherited.get("GITHUB_SHA"),
        "host": {"system": platform.system(), "machine": platform.machine(), "acceptance_key": _acceptance_key(preset)},
        "source_hashes": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in (
                "raven/agent/subagent/installer.py",
                "raven/agent/subagent/backends/env.py",
                "raven/acp_client/client.py",
                "raven/acp_client/npx_fetch.py",
                "raven/utils/mirrors.py",
                "raven/utils/install_components.py",
                "raven/utils/install_process.py",
                "raven/utils/windows_job.py",
            )
        },
        "runtime": {
            name: {"path": selected, "version": _program_version(selected, env)}
            for name in ("node", "npm")
            if (selected := shutil.which(name, path=env["PATH"]))
        },
    }
    try:
        first = await service.start(preset)
        second = await service.start(preset)
        assert first["started"] and not second["started"]
        assert first["installation"]["operation"]["id"] == second["installation"]["operation"]["id"]
        attempt = service.attempts[service._key(preset)]
        await asyncio.wait_for(asyncio.shield(attempt.task), timeout=630)
        status = service.status(preset)
        evidence["installation"] = status
        assert status["prepared"] is True, status
        manifests = {}

        def record(path, components, boundary):
            metadata = json.loads(path.read_text(encoding="utf-8"))
            manifests[str(path)] = {
                "name": metadata["name"],
                "version": metadata["version"],
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for component in components:
                dependency = next(
                    parent / "node_modules" / component["name"] / "package.json"
                    for parent in (path.parent, *path.parent.parents)
                    if parent.resolve().is_relative_to(boundary.resolve())
                    and (parent / "node_modules" / component["name"] / "package.json").is_file()
                )
                assert dependency.resolve().is_relative_to(boundary.resolve())
                record(dependency, component.get("components", []), boundary)

        for target in attempt.targets:
            record(Path(target["manifest"]), target.get("components", []), Path(target["boundary"]))
        evidence["resolved_manifests"] = manifests
        evidence["targets"] = attempt.targets
        command = third_party_subagent_preset(preset)["command"]
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        launch_env = dict(env)
        evidence["registry_lookup_allowed"] = True
        client = await asyncio.wait_for(
            AcpClient.launch(name=preset, command=command, cwd=str(workspace), env=launch_env), timeout=60
        )
        evidence["sent_methods"].append("initialize")
        response = await client.request("initialize", initialize_params(), timeout=30)
        assert isinstance(response, dict) and response.get("protocolVersion"), response
        evidence["initialize"] = response
        assert all(
            hashlib.sha256(Path(path).read_bytes()).hexdigest() == data["sha256"] for path, data in manifests.items()
        )
        assert all(target_complete(target) for target in attempt.targets)
        assert all(Path(env[key]).read_bytes() == b"" for key in ("npm_config_userconfig", "npm_config_globalconfig"))
        assert not (Path(env["RAVEN_HOME"]) / "config.json").exists()
        evidence["outcome"] = "prepared_and_original_launch_initialize_passed"
    finally:
        try:
            if client is not None:
                await client.close()
        finally:
            await service.close()
            if folder := inherited.get("RAVEN_INSTALL_EVIDENCE_DIR"):
                destination = Path(folder)
                destination.mkdir(parents=True, exist_ok=True)
                (destination / f"{preset}.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
