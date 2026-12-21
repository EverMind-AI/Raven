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
from raven.agent.subagent.installer import InstallationService, _acceptance_key, _program_version
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.utils.install_process import target_complete
from tests.integration.install_environment import (
    configuration_snapshot,
    isolated_environment,
    native_host_identity,
    source_snapshot,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("RAVEN_REAL_ADAPTER_ACCEPTANCE") != "1", reason="Real SDK download is opt-in"),
]


@pytest.mark.parametrize("preset", ["claude_code", "codex"])
async def test_real_prepared_adapter_uses_the_original_launch_and_initialize(tmp_path, monkeypatch, preset):
    env, inherited = isolated_environment(tmp_path, monkeypatch)
    service = InstallationService(accepted_targets=frozenset({_acceptance_key(preset)}))
    client = None
    evidence = {
        "preset": preset,
        "scope": "installation and original launch/initialize only",
        "outcome": "failed",
        "sent_methods": [],
        "head": inherited.get("RAVEN_ACCEPT_SOURCE_SHA") or inherited.get("GITHUB_SHA"),
        "runner_label": inherited.get("RAVEN_ACCEPT_RUNNER"),
        "host": {"system": platform.system(), "machine": platform.machine(), "acceptance_key": _acceptance_key(preset)},
        "source_hash_mode": "sha256_text_lf",
        "source_hashes": source_snapshot(),
        "configuration_before": configuration_snapshot(env),
        "runtime": {
            name: {"path": selected, "version": _program_version(selected, env)}
            for name in ("node", "npm")
            if (selected := shutil.which(name, path=env["PATH"]))
        },
    }
    try:
        evidence["native_host"] = native_host_identity(env, inherited.get("RAVEN_ACCEPT_RUNNER"))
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
        evidence["configuration_after"] = configuration_snapshot(env)
        assert evidence["configuration_before"] == evidence["configuration_after"]
        evidence["configuration_unchanged"] = True
        evidence["target_validation_after_initialize"] = True
        evidence["outcome"] = "prepared_and_original_launch_initialize_passed"
    finally:
        try:
            try:
                if client is not None:
                    await client.close()
            finally:
                await service.close()
        except Exception:
            evidence.update(outcome="failed", reason="installation_or_client_cleanup_failed")
            raise
        finally:
            if folder := inherited.get("RAVEN_INSTALL_EVIDENCE_DIR"):
                destination = Path(folder)
                destination.mkdir(parents=True, exist_ok=True)
                (destination / f"{preset}.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
