"""Opt-in physical-host acceptance for all local installation candidates, without model requests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import ntpath
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

import pytest

from raven.agent.subagent.backends.env import login_shell_env
from raven.agent.subagent.installer import INSTALL_RECIPES, InstallationService, _acceptance_key
from raven.agent.subagent.probe import probe_one
from raven.utils.install_components import _matches_version
from raven.utils.install_process import resource_busy, target_complete
from raven.utils.native_install import _WINDOWS_PACKAGES
from tests.integration.install_environment import (
    NATIVE_RUNNERS,
    configuration_snapshot,
    configured_launch,
    consistent_launch_profile,
    isolated_environment,
    matches_native_profile,
    native_host_identity,
    selected_programs,
    source_snapshot,
    windows_process_images,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("RAVEN_REAL_CANDIDATE_ACCEPTANCE") != "1", reason="Real candidate downloads are opt-in"
    ),
]

RUNNERS = tuple(NATIVE_RUNNERS)


def _preparation_evidence(data: dict, runner: str | None, sources: dict) -> bool:
    if not all(
        isinstance(data.get(key), dict)
        for key in (
            "installation",
            "warm_repeat",
            "duplicate_request",
            "after_probe",
            "native_host",
            "manifests",
            "warm_manifest_hashes",
            "configuration_before",
            "configuration_after",
        )
    ):
        return False
    operation = (data.get("installation") or {}).get("operation") or {}
    warm = data.get("warm_repeat") or {}
    if not all(
        isinstance(value, dict)
        and isinstance(value.get("sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", value["sha256"])
        for value in data["manifests"].values()
    ):
        return False
    if not isinstance(data.get("targets"), list) or not all(
        isinstance(target, dict) and target.get("manifest") in data["manifests"] for target in data["targets"]
    ):
        return False
    return (
        data.get("configuration_unchanged") is True
        and (data.get("installation") or {}).get("prepared") is True
        and operation.get("state") == "succeeded"
        and (data.get("duplicate_request") or {}).get("started") is False
        and (data.get("after_probe") or {}).get("status") in ("ready", "attention")
        and warm.get("prepared") is True
        and (warm.get("operation") or {}).get("state") == "succeeded"
        and bool(data.get("targets"))
        and bool(data.get("manifests"))
        and data.get("source_hash_mode") == "sha256_text_lf"
        and data.get("source_hashes") == sources
        and matches_native_profile(data["native_host"], runner)
        and consistent_launch_profile(data)
        and (data.get("launch_profile") or {}).get("effective_after_warm")
        == (data.get("launch_profile") or {}).get("initial")
        and data.get("warm_reused") is True
        and data.get("targets_valid_after_warm") is True
        and (data.get("warm_worker") or {}).get("detail") == "installation target already complete"
        and (data.get("warm_worker") or {}).get("state") == "succeeded"
        and (data.get("warm_worker") or {}).get("returncode") == 0
        and data.get("configuration_before") == data.get("configuration_after")
        and set(data.get("configuration_before") or {}) == {"raven", "npm_user", "npm_global"}
        and data.get("warm_manifest_hashes") == {key: value.get("sha256") for key, value in data["manifests"].items()}
    )


def _sdk_evidence(data: dict, preset: str, runner: str, sources: dict) -> bool:
    if (
        data.get("source_hash_mode") != "sha256_text_lf"
        or data.get("source_hashes") != sources
        or not isinstance(data.get("native_host"), dict)
        or not matches_native_profile(data["native_host"], runner)
        or not consistent_launch_profile(data)
        or (data.get("launch_profile") or {}).get("effective_after_initialize")
        != (data.get("launch_profile") or {}).get("initial")
        or not isinstance(data.get("installation"), dict)
        or data["installation"].get("prepared") is not True
        or (data["installation"].get("operation") or {}).get("state") != "succeeded"
        or (data.get("initialize") or {}).get("protocolVersion") != 1
        or not isinstance(data.get("resolved_manifests"), dict)
        or not data.get("targets")
        or data.get("configuration_unchanged") is not True
        or data.get("target_validation_after_initialize") is not True
        or data.get("configuration_before") != data.get("configuration_after")
        or set(data.get("configuration_before") or {}) != {"raven", "npm_user", "npm_global"}
    ):
        return False
    records = list(data["resolved_manifests"].values())
    if not all(
        isinstance(row, dict) and isinstance(row.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        for row in records
    ):
        return False
    recipe = INSTALL_RECIPES[preset]
    if not any(row.get("name") == recipe.package and row.get("version") == recipe.candidate_version for row in records):
        return False
    name = "@anthropic-ai/claude-agent-sdk" if preset == "claude_code" else "@openai/codex"
    version = "0.3.341" if preset == "claude_code" else "^0.177.3"
    sdk = next(
        (row for row in records if row.get("name") == name and _matches_version(row.get("version"), version)), None
    )
    if sdk is None:
        return False
    system, arch = NATIVE_RUNNERS[runner]
    native_name = f"{name}-{system}-{arch}" if preset == "claude_code" else name
    native_version = sdk["version"] if preset == "claude_code" else f"{sdk['version']}-{system}-{arch}"
    return any(row.get("name") == native_name and row.get("version") == native_version for row in records)


def _reported_agent_version(response: dict) -> str:
    info, metadata = response.get("agentInfo"), response.get("_meta")
    version = info.get("version") if isinstance(info, dict) else None
    if not version:
        version = metadata.get("agentVersion") if isinstance(metadata, dict) else None
    return version.split(" ", 1)[0].removeprefix("v") if isinstance(version, str) else ""


async def _initialize_original_windows_native(
    cfg, env: dict[str, str], workspace: Path, target: dict, proof: dict
) -> None:
    """Prove the original native command works without a vendor setup invocation."""
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import initialize_params

    asset, expected = target["native"], Path(target["executable"])
    client = None
    try:
        workspace.mkdir()
        client = await asyncio.wait_for(
            AcpClient.launch(name=cfg.name, command=cfg.command, cwd=str(workspace), env=env), timeout=60
        )
        proof["sent_methods"].append("initialize")
        response = await client.request("initialize", initialize_params(), timeout=30)
        proof["initialize"] = response
        assert isinstance(response, dict) and response.get("protocolVersion") == 1
        assert _reported_agent_version(response) == asset["version"]
        proof["images"] = windows_process_images(client)
        images = [row for row in proof["images"] if Path(row["path"]).name.lower() == expected.name.lower()]
        assert len(images) == 1
        actual = Path(images[0]["path"])
        assert actual.samefile(expected)
        with actual.open("rb") as stream:
            digest = hashlib.file_digest(stream, asset["algorithm"]).hexdigest()
        assert digest == (
            _WINDOWS_PACKAGES[asset["preset"]][2] if asset.get("preset") in _WINDOWS_PACKAGES else asset["digest"]
        )
        proof.update(native_image=str(actual), native_image_digest=digest)
    finally:
        if client is not None:
            await client.close()
    proof["passed"] = True


def _native_launch_evidence(data: dict) -> bool:
    from dataclasses import asdict

    from raven.agent.subagent.native_assets import native_asset

    proof = data.get("native_launch") or {}
    preset = data["preset"]
    expected = json.loads(json.dumps(asdict(native_asset(preset, "win32", "x64", ""))))
    expected_digest = _WINDOWS_PACKAGES[preset][2] if preset in _WINDOWS_PACKAGES else expected["digest"]
    target = next((row for row in data.get("targets", []) if row.get("native") == expected), None)
    return (
        proof.get("passed") is True
        and proof.get("sent_methods") == ["initialize"]
        and target is not None
        and (proof.get("initialize") or {}).get("protocolVersion") == 1
        and _reported_agent_version(proof.get("initialize") or {}) == expected["version"]
        and proof.get("native_image_digest") == expected_digest
        and isinstance(proof.get("images"), list)
        and any(
            isinstance(row, dict)
            and row.get("path") == proof.get("native_image")
            and ntpath.basename(row.get("path", "")).lower() == ntpath.basename(expected["entry"])
            for row in proof["images"]
        )
        and proof.get("targets_unchanged") is True
        and proof.get("configuration_after_initialize") == data.get("configuration_before")
    )


def _grok_failure_observation(client, canonical: Path, started: float, env: dict[str, str]) -> dict:
    from raven.security.redact import redact

    def bootstrap_files():
        rows = []
        for path in islice(canonical.parent.glob("grok*"), 16):
            if path.is_file():
                info = path.stat()
                rows.append({"name": path.name, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns})
        return rows

    def entry_script():
        if not env.get("RAVEN_HOME"):
            return {"available": False}
        home = Path(env["RAVEN_HOME"]).resolve()
        path = home / "tools/npm/grok.cmd"
        if not path.resolve().is_relative_to(home) or path.is_symlink() or path.stat().st_nlink != 1:
            raise ValueError("The diagnostic entry is not an owned regular script")
        with path.open("rb") as stream:
            body = stream.read(8193)
        if len(body) > 8192:
            raise ValueError("The diagnostic script exceeds its size budget")
        return {
            "path": str(path),
            "sha256": hashlib.sha256(body).hexdigest(),
            "text": redact(body.decode("utf-8", errors="replace"), truncated=True),
        }

    failure: dict[str, object] = {"elapsed_ms": max(0, int((time.monotonic() - started) * 1000))}
    for key, read in (
        ("stderr_tail", lambda: client.stderr_tail(4096) if client is not None else ""),
        ("images", lambda: windows_process_images(client) if client is not None else []),
        ("bootstrap_files", bootstrap_files),
        ("entry_script", entry_script),
    ):
        try:
            value = read()
            failure[key] = redact(value, truncated=True) if isinstance(value, str) else value
        except Exception as diagnostic_error:
            failure[key + "_error"] = redact(str(diagnostic_error)[:4096], truncated=True)
    return failure


async def _initialize_original_windows_grok(cfg, env: dict[str, str], workspace: Path, proof: dict) -> None:
    """Observe the vendor's original bootstrap separately from installation success."""
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import initialize_params
    from raven.agent.subagent.installer import _grok_runtime_home
    from raven.security.redact import redact

    native_home = _grok_runtime_home()
    package = native_home.parent.parent.parent
    node = shutil.which("node", path=env["PATH"])
    assert node
    script = (
        "const fs=require('fs'),os=require('os'),path=require('path');"
        "process.stdout.write(JSON.stringify({package:require.resolve('@xai-official/grok-win32-x64/package.json',"
        "{paths:[process.argv[1]]}),home:process.env.GROK_HOME??path.join(fs.realpathSync(os.homedir()),'.grok')}))"
    )
    result = subprocess.run(
        [node, "-e", script, str(package)], env=env, capture_output=True, text=True, timeout=10, check=True
    )
    resolved = json.loads(result.stdout)
    assert Path(resolved["package"]).parent.resolve() == native_home.resolve()
    canonical = Path(resolved["home"]) / "bin/grok.exe"
    assert not canonical.exists(), "This acceptance profile requires a fresh private vendor home"
    native = native_home / "bin/grok.exe"
    with native.open("rb") as stream:
        expected_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    metadata = json.loads(Path(resolved["package"]).read_text(encoding="utf-8"))
    assert metadata["name"] == "@xai-official/grok-win32-x64" and metadata["version"] == "1.0.112"
    proof.update(
        package_manifest=resolved["package"],
        package_version=metadata["version"],
        native_sha256=expected_hash,
        bootstrap_home=resolved["home"],
        command=cfg.command,
        started_at_ms=int(time.time() * 1000),
    )
    client = None
    failed = False
    started = time.monotonic()
    try:
        workspace.mkdir()
        client = await asyncio.wait_for(
            AcpClient.launch(name=cfg.name, command=cfg.command, cwd=str(workspace), env=env), timeout=60
        )
        proof["sent_methods"].append("initialize")
        response = await client.request("initialize", initialize_params(), timeout=30)
        proof["initialize"] = response
        assert isinstance(response, dict) and response.get("protocolVersion") == 1
        assert _reported_agent_version(response) == metadata["version"]
        proof["images"] = windows_process_images(client)
        images = [row for row in proof["images"] if Path(row["path"]).name.lower() == "grok.exe"]
        assert len(images) == 1
        actual = Path(images[0]["path"])
        assert any(path.is_file() and actual.samefile(path) for path in (canonical, native))
        with actual.open("rb") as stream:
            actual_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        assert actual_hash == expected_hash
        proof.update(native_image=str(actual), native_image_sha256=actual_hash)
    except Exception:
        failed = True
        proof["failure"] = _grok_failure_observation(client, canonical, started, env)
        raise
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception as close_error:
                proof["close_error"] = redact(str(close_error)[:4096], truncated=True)
                if not failed:
                    raise
            else:
                proof["client_closed"] = True
    proof["passed"] = True


async def _grok_direct_native_control(cfg, env: dict[str, str], workspace: Path, proof: dict) -> dict:
    """Observe one warm native control without approving the failed original command."""
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import initialize_params
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.security.redact import redact
    from raven.utils.commands import command_argv

    control: dict = {"kind": "warm_direct_native", "outcome": "not_run", "sent_methods": [], "warm_state": True}
    if proof.get("client_closed") is not True:
        control["reason"] = "The original client was not confirmed closed"
        return control
    client = None
    canonical = None
    started = time.monotonic()
    try:
        home = proof.get("bootstrap_home")
        expected = proof.get("native_sha256")
        if not isinstance(home, str) or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("The control has no proven native input")
        if proof.get("package_version") != INSTALL_RECIPES["grok"].candidate_version:
            raise ValueError("The control has no proven candidate version")
        canonical = Path(home) / "bin/grok.exe"
        if not canonical.is_absolute() or not canonical.resolve().is_relative_to(Path(env["USERPROFILE"]).resolve()):
            raise ValueError("The control entry is outside its private user profile")
        with canonical.open("rb") as stream:
            control["observed_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            if control["observed_sha256"] != expected:
                raise ValueError("The control entry does not match the prepared candidate")
        argv = command_argv(cfg.command)
        if argv != command_argv(third_party_subagent_preset("grok")["command"]):
            raise ValueError("The control requires the complete canonical arguments")
        control.update(
            outcome="failed",
            command=[str(canonical), *argv[1:]],
            native_sha256=expected,
            started_at_ms=int(time.time() * 1000),
        )
        client = await asyncio.wait_for(
            AcpClient.launch(
                name=cfg.name + " native control",
                command=control["command"],
                cwd=str(workspace),
                env={**env, "GROK_MANAGED_BY_NPM": "1"},
            ),
            timeout=60,
        )
        control["sent_methods"].append("initialize")
        response = await client.request("initialize", initialize_params(), timeout=30)
        control["initialize"] = response
        assert isinstance(response, dict) and response.get("protocolVersion") == 1, (
            "The control did not return protocol1"
        )
        assert _reported_agent_version(response) == proof.get("package_version"), "The control reported another version"
        control["images"] = windows_process_images(client)
        images = [row for row in control["images"] if Path(row["path"]).name.lower() == "grok.exe"]
        assert len(images) == 1 and Path(images[0]["path"]).samefile(canonical), (
            "The control image is not the proven entry"
        )
        actual = Path(images[0]["path"])
        with actual.open("rb") as stream:
            observed = hashlib.file_digest(stream, "sha256").hexdigest()
        assert observed == expected, "The control image changed after initialization"
        control.update(outcome="initialized", native_image=str(actual), native_image_sha256=observed)
    except Exception as control_error:
        control["reason"] = redact(f"{type(control_error).__name__}: {control_error}"[:4096], truncated=True)
        if canonical is not None:
            control["failure"] = _grok_failure_observation(client, canonical, started, env)
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception as close_error:
                control.update(outcome="failed", close_error=redact(str(close_error)[:4096], truncated=True))
    return control


def _grok_base_control(base: Path, sha: str, env: dict[str, str], workspace: Path, proof: dict) -> dict:
    """Replay the original command with the base checkout in a fresh interpreter."""
    result = {"kind": "warm_base", "base": sha, "outcome": "not_run"}
    if not proof.get("client_closed") or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return result
    resolved = subprocess.run(
        ["git", "-C", str(base), "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=10
    )
    if resolved.stdout.strip() != sha:
        return result
    canonical = Path(proof["bootstrap_home"]) / "bin/grok.exe"
    if not canonical.resolve().is_relative_to(Path(env["USERPROFILE"]).resolve()):
        return result
    with canonical.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != proof["native_sha256"]:
        return result
    script = """
import asyncio, json, os, sys, time
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from raven.acp_client import client
from raven.acp_client.protocol import initialize_params
assert Path(client.__file__).resolve() == root / "raven/acp_client/client.py"
async def compare():
    acp = await asyncio.wait_for(client.AcpClient.launch(
        name="Grok Build", command="grok agent stdio", cwd=os.getcwd(), env=dict(os.environ)), 60)
    start = time.monotonic()
    try:
        response = await acp.request("initialize", initialize_params(), timeout=30)
        result = {"outcome": "responded", "protocol": response.get("protocolVersion")}
    except Exception as exc:
        result = {"outcome": "failed", "error": type(exc).__name__}
    finally:
        elapsed = int((time.monotonic()-start)*1000)
        await acp.close()
    print(json.dumps(dict(result, elapsed_ms=elapsed)))
asyncio.run(compare())
"""
    done = subprocess.run(
        [sys.executable, "-I", "-c", script, str(base.resolve())],
        cwd=workspace,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=110,
    )
    return {**result, **json.loads(done.stdout), "native_sha256": digest}


async def _observe_windows_grok(
    cfg, env: dict[str, str], workspace: Path, proof: dict, *, diagnostic: bool, context: dict | None = None
) -> None:
    try:
        await _initialize_original_windows_grok(cfg, env, workspace, proof)
    except Exception:
        if diagnostic:
            if context and context.get("RAVEN_ACCEPT_BASE_DIR"):
                try:
                    proof["base_control"] = await asyncio.to_thread(
                        _grok_base_control,
                        Path(context["RAVEN_ACCEPT_BASE_DIR"]),
                        context["RAVEN_ACCEPT_BASE_SHA"],
                        env,
                        workspace,
                        proof,
                    )
                except Exception as exc:
                    proof["base_control"] = {"outcome": "inconclusive", "error": type(exc).__name__}
            try:
                proof["direct_native_control"] = await _grok_direct_native_control(cfg, env, workspace, proof)
            except Exception as control_error:
                from raven.security.redact import redact

                proof["direct_native_control"] = {
                    "kind": "warm_direct_native",
                    "outcome": "failed",
                    "warm_state": True,
                    "reason": redact(f"{type(control_error).__name__}: {control_error}"[:4096], truncated=True),
                }
        raise


def _grok_launch_evidence(data: dict) -> bool:
    proof = data.get("grok_launch") or {}
    digest = proof.get("native_sha256")
    images = [
        row
        for row in proof.get("images", [])
        if isinstance(row, dict)
        and isinstance(row.get("path"), str)
        and ntpath.basename(row["path"]).lower() == "grok.exe"
    ]
    return (
        proof.get("passed") is True
        and proof.get("sent_methods") == ["initialize"]
        and proof.get("package_version") == INSTALL_RECIPES["grok"].candidate_version
        and (proof.get("initialize") or {}).get("protocolVersion") == 1
        and _reported_agent_version(proof.get("initialize") or {}) == proof.get("package_version")
        and len(images) == 1
        and images[0]["path"] == proof.get("native_image")
        and isinstance(digest, str)
        and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
        and digest == proof.get("native_image_sha256")
        and proof.get("targets_unchanged") is True
        and data.get("vendor_config_preserved_during_installation") is True
        and (data.get("repair") or {}).get("before", {}).get("prepared") is False
        and (data.get("repair") or {}).get("after", {}).get("prepared") is True
        and (data.get("repair") or {}).get("after", {}).get("operation", {}).get("state") == "succeeded"
        and (data.get("repair") or {}).get("vendor_config_preserved") is True
        and (data.get("repair") or {}).get("restored_sha256") == digest
        and proof.get("configuration_after_initialize") == data.get("configuration_before")
    )


@pytest.mark.parametrize("preset", sorted(INSTALL_RECIPES))
async def test_real_candidate_preparation_and_detection(tmp_path, monkeypatch, preset):
    if parent := os.environ.get("RAVEN_INSTALL_ROOT"):
        Path(parent).mkdir(parents=True, exist_ok=True)
        tmp_path = Path(tempfile.mkdtemp(prefix=f"{preset}-", dir=parent))
    env, context = isolated_environment(tmp_path, monkeypatch)
    cfg = configured_launch(preset, env)
    effective = {**env, **cfg.env}
    vendor_config = None
    if preset == "grok" and sys.platform == "win32":
        vendor_config = Path(env["USERPROFILE"]) / ".grok/config.toml"
        vendor_config.parent.mkdir()
        vendor_config.write_text("# Existing private acceptance configuration\n", encoding="utf-8")
    config = Path(env["RAVEN_HOME"]) / "config.json"
    original_config = config.read_bytes()
    service = InstallationService(accepted_targets=frozenset({_acceptance_key(preset)}))
    evidence = {
        "preset": preset,
        "head": context.get("RAVEN_ACCEPT_SOURCE_SHA") or context.get("GITHUB_SHA"),
        "runner_label": context.get("RAVEN_ACCEPT_RUNNER"),
        "outcome": "failed",
        "diagnostic_only": context.get("RAVEN_ACCEPT_DIAGNOSTIC") == "1",
        "scope": "installation, passive detection and warm repeat; no login, session or model requests",
        "agent_startup": "not_run; SDK launch evidence is separate",
        "started_at": datetime.now(UTC).isoformat(),
        "host": {"system": platform.system(), "machine": platform.machine(), "acceptance_key": _acceptance_key(preset)},
        "source_hash_mode": "sha256_text_lf",
        "source_hashes": source_snapshot(),
        "configuration_before": configuration_snapshot(env),
        "launch_profile": {"name": "configured_canonical_path"},
    }
    try:
        evidence["native_host"] = native_host_identity(effective, context.get("RAVEN_ACCEPT_RUNNER"))
        evidence["runner_image"] = {
            key: context.get(key) for key in ("ImageOS", "ImageVersion", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")
        }
        recipe = INSTALL_RECIPES[preset]
        if getattr(os, "geteuid", lambda: None)() == 0 and not recipe.ignore_scripts:
            evidence.update(outcome="blocked", reason="script_enabled_installation_requires_nonroot_acceptance")
            pytest.skip(evidence["reason"])
        evidence["runtime"] = selected_programs(effective)
        evidence["launch_profile"]["initial"] = evidence["runtime"]
        evidence["before_probe"] = asdict(await probe_one(cfg, source="config", path=env["PATH"]))
        first = await service.start(preset, configurations=(cfg,))
        evidence["initial_reply"] = first
        if not first["started"]:
            evidence.update(outcome="blocked", reason=first["installation"]["reason"])
            pytest.skip(evidence["reason"])
        second = await service.start(preset, configurations=(cfg,))
        assert not second["started"]
        assert first["installation"]["operation"]["id"] == second["installation"]["operation"]["id"]
        evidence["duplicate_request"] = second
        attempt = service.attempts[service._key(preset)]
        evidence["operations"] = []

        async def observe():
            previous = None
            while not attempt.task.done():
                current = service.status(preset, configuration=cfg)["operation"]
                identity = (current["id"], current["state"], current["phase"])
                if identity != previous:
                    evidence["operations"].append(current)
                    del evidence["operations"][1:-63]
                    previous = identity
                await asyncio.sleep(0.2)
            await asyncio.shield(attempt.task)

        await asyncio.wait_for(observe(), timeout=630)
        status = service.status(preset, configuration=cfg)
        evidence["installation"] = status
        refreshed = login_shell_env()
        evidence["launch_profile"].update(
            base_after_refresh=selected_programs(refreshed),
            effective_after_refresh=selected_programs({**refreshed, **cfg.env}),
        )
        assert consistent_launch_profile(evidence)
        assert status["prepared"] is True and status["operation"]["state"] == "succeeded", status
        assert attempt.targets and all(target_complete(target) for target in attempt.targets)
        assert all(not resource_busy(Path(target["resource"])) for target in attempt.targets)
        evidence["targets"] = attempt.targets
        evidence["manifests"] = {
            target["manifest"]: {
                "sha256": hashlib.sha256(Path(target["manifest"]).read_bytes()).hexdigest(),
                "metadata": {
                    key: value
                    for key, value in json.loads(Path(target["manifest"]).read_text(encoding="utf-8")).items()
                    if key in {"name", "version", "bin", "dependencies", "optionalDependencies", "engines", "native"}
                },
            }
            for target in attempt.targets
        }
        detected = await probe_one(cfg, source="config", path=login_shell_env()["PATH"])
        evidence["after_probe"] = asdict(detected)
        assert detected.status in ("ready", "attention"), detected
        assert config.read_bytes() == original_config
        assert Path(env["npm_config_userconfig"]).read_bytes() == b""
        assert Path(env["npm_config_globalconfig"]).read_bytes() == b""
        before_warm = {name: Path(name).read_bytes() for name in evidence["manifests"]}
        await service.start(preset, configurations=(cfg,))
        warm_attempt = service.attempts[service._key(preset)]
        await asyncio.wait_for(asyncio.shield(warm_attempt.task), timeout=630)
        evidence["warm_repeat"] = service.status(preset, configuration=cfg)
        evidence["launch_profile"]["effective_after_warm"] = selected_programs({**login_shell_env(), **cfg.env})
        assert evidence["launch_profile"]["initial"] == evidence["launch_profile"]["effective_after_warm"]
        assert evidence["warm_repeat"]["prepared"] is True
        assert evidence["warm_repeat"]["operation"]["state"] == "succeeded"
        assert warm_attempt.process is not None
        evidence["warm_worker"] = warm_attempt.process.status()
        assert evidence["warm_worker"].get("detail") == "installation target already complete"
        assert all(Path(name).read_bytes() == content for name, content in before_warm.items())
        evidence["warm_manifest_hashes"] = {
            name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in before_warm
        }
        assert all(
            target_complete(target) and not resource_busy(Path(target["resource"])) for target in attempt.targets
        )
        assert config.read_bytes() == original_config
        assert Path(env["npm_config_userconfig"]).read_bytes() == b""
        assert Path(env["npm_config_globalconfig"]).read_bytes() == b""
        evidence.update(warm_reused=True, targets_valid_after_warm=True)
        evidence["configuration_after"] = configuration_snapshot(env)
        assert evidence["configuration_before"] == evidence["configuration_after"]
        evidence.update(outcome="prepared", configuration_unchanged=True)
        if preset == "grok" and sys.platform == "win32":
            assert vendor_config.read_text(encoding="utf-8") == "# Existing private acceptance configuration\n"
            evidence["vendor_config_preserved_during_installation"] = True
            from raven.agent.subagent.installer import _grok_runtime_home

            generated = _grok_runtime_home() / "bin/grok.exe"
            with generated.open("rb") as stream:
                before = hashlib.file_digest(stream, "sha256").hexdigest()
            generated.rename(tmp_path / "retained-grok-generated.exe")
            evidence["outcome"] = "failed"
            evidence["repair"] = {"before": service.status(preset, configuration=cfg)}
            assert evidence["repair"]["before"]["prepared"] is False
            await service.start(preset, configurations=(cfg,))
            repair = service.attempts[service._key(preset)]
            await asyncio.wait_for(asyncio.shield(repair.task), timeout=630)
            evidence["repair"]["after"] = service.status(preset, configuration=cfg)
            assert evidence["repair"]["after"]["prepared"] is True
            with generated.open("rb") as stream:
                assert hashlib.file_digest(stream, "sha256").hexdigest() == before
            assert vendor_config.read_text(encoding="utf-8") == "# Existing private acceptance configuration\n"
            evidence["repair"].update(restored_sha256=before, vendor_config_preserved=True)
            assert {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in before_warm} == evidence[
                "warm_manifest_hashes"
            ]
            evidence["outcome"] = "prepared"
            evidence["agent_startup"] = "original Windows Grok initialize only; separate from installation success"
            evidence["grok_launch"] = {"passed": False, "sent_methods": []}
            await _observe_windows_grok(
                cfg,
                {**login_shell_env(), **cfg.env},
                tmp_path / "workspace",
                evidence["grok_launch"],
                diagnostic=evidence["diagnostic_only"],
                context=context,
            )
            proof = evidence["grok_launch"]
            proof["configuration_after_initialize"] = configuration_snapshot(env)
            proof["targets_unchanged"] = all(target_complete(target) for target in attempt.targets)
            assert _grok_launch_evidence(evidence)
        if preset in ("antigravity", "kiro", "hermes") and sys.platform == "win32":
            evidence["agent_startup"] = "original Windows native initialize only; no vendor setup"
            evidence["native_launch"] = {"passed": False, "sent_methods": []}
            await _initialize_original_windows_native(
                cfg,
                {**login_shell_env(), **cfg.env},
                tmp_path / "workspace",
                attempt.targets[0],
                evidence["native_launch"],
            )
            proof = evidence["native_launch"]
            proof["configuration_after_initialize"] = configuration_snapshot(env)
            proof["targets_unchanged"] = all(target_complete(target) for target in attempt.targets)
            assert _native_launch_evidence(evidence)
    except Exception as exc:
        from raven.security.redact import redact

        evidence["reason"] = redact(f"{type(exc).__name__}: {exc}", truncated=True)
        if "grok_launch" in evidence:
            evidence["grok_launch"].update(passed=False, reason=evidence["reason"])
        if "native_launch" in evidence:
            evidence["native_launch"].update(passed=False, reason=evidence["reason"])
        raise
    finally:
        try:
            await service.close()
        except Exception:
            evidence.update(outcome="failed", reason="installation_cleanup_failed")
            raise
        finally:
            evidence["finished_at"] = datetime.now(UTC).isoformat()
            if directory := context.get("RAVEN_INSTALL_EVIDENCE_DIR"):
                folder = Path(directory)
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"{preset}.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


def _read_evidence(path: Path, preset: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Expected an evidence object")
        return value
    except FileNotFoundError:
        return {"preset": preset, "outcome": "not_run"}
    except (OSError, ValueError):
        return {"preset": preset, "outcome": "inconclusive", "reason": "invalid_evidence"}


def summarize(directory: Path, *, matrix: bool = False) -> int:
    rows = []
    vendor_launch = []
    sources = source_snapshot()
    expected_head = os.environ.get("RAVEN_ACCEPT_SOURCE_SHA") or os.environ.get("GITHUB_SHA")
    selected = os.environ.get("RAVEN_ACCEPT_PRESET")
    if selected and selected not in INSTALL_RECIPES:
        raise ValueError("Unknown acceptance preset")
    cases = (
        [(runner, preset) for runner in RUNNERS for preset in sorted(INSTALL_RECIPES)]
        if matrix
        else [
            (os.environ.get("RAVEN_ACCEPT_RUNNER"), preset)
            for preset in ([selected] if selected else sorted(INSTALL_RECIPES))
        ]
    )
    for runner, preset in cases:
        path = (directory / runner / preset if matrix else directory) / f"{preset}.json"
        data = _read_evidence(path, preset)
        if data.get("outcome") != "not_run" and (
            data.get("preset") != preset
            or (expected_head and data.get("head") != expected_head)
            or (runner and data.get("runner_label") != runner and data.get("outcome") != "not_run")
        ):
            data = {"preset": preset, "outcome": "inconclusive", "reason": "source_identity_mismatch"}
        elif matrix and data.get("diagnostic_only") is True:
            data = {"preset": preset, "outcome": "inconclusive", "reason": "diagnostic_not_full_matrix"}
        elif data.get("outcome") == "prepared":
            try:
                valid = _preparation_evidence(data, runner, sources)
            except (AttributeError, KeyError, TypeError, ValueError):
                valid = False
            if not valid:
                data = {"preset": preset, "outcome": "inconclusive", "reason": "incomplete_preparation_evidence"}
        rows.append(
            {
                **{key: data.get(key) for key in ("preset", "outcome", "reason", "head", "host", "diagnostic_only")},
                "runner": runner,
            }
        )
        if preset == "grok" and (
            runner == "windows-2025" or (isinstance(data.get("host"), dict) and data["host"].get("system") == "Windows")
        ):
            try:
                passed = data.get("outcome") == "prepared" and _grok_launch_evidence(data)
            except (AttributeError, KeyError, TypeError, ValueError):
                passed = False
            vendor_launch.append({"preset": preset, "runner": runner, "initialize_passed": passed})
        if preset in ("antigravity", "kiro", "hermes") and (
            runner == "windows-2025" or (isinstance(data.get("host"), dict) and data["host"].get("system") == "Windows")
        ):
            try:
                passed = data.get("outcome") == "prepared" and _native_launch_evidence(data)
            except (AttributeError, KeyError, TypeError, ValueError):
                passed = False
            vendor_launch.append({"preset": preset, "runner": runner, "initialize_passed": passed})
    sdk_rows = []
    if matrix:
        for runner in RUNNERS:
            for preset in ("claude_code", "codex"):
                path = directory / runner / "codex" / "sdk" / f"{preset}.json"
                data = _read_evidence(path, preset)
                try:
                    passed = (
                        data.get("outcome") == "prepared_and_original_launch_initialize_passed"
                        and data.get("head") == expected_head
                        and data.get("preset") == preset
                        and data.get("runner_label") == runner
                        and data.get("sent_methods") == ["initialize"]
                        and _sdk_evidence(data, preset, runner, sources)
                    )
                except (AttributeError, KeyError, TypeError, ValueError):
                    passed = False
                sdk_rows.append({"runner": runner, "preset": preset, "initialize_passed": passed})
    prepared = all(row["outcome"] == "prepared" for row in rows)
    sdk_passed = all(row["initialize_passed"] for row in sdk_rows)
    vendor_passed = all(row["initialize_passed"] for row in vendor_launch)
    complete = prepared and sdk_passed and vendor_passed
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "summary.json").write_text(
        json.dumps(
            {
                "all_selected_prepared": prepared,
                "sdk_launch_checks_passed": sdk_passed,
                "vendor_launch_checks_passed": vendor_passed,
                "all_required_checks_passed": complete,
                "release_approved": False,
                "matrix": matrix,
                "rows": rows,
                "sdk": sdk_rows,
                "vendor_launch": vendor_launch,
            },
            indent=2,
        )
        + "\n"
    )
    text = "# Real Agent installation acceptance\n\n| Runner | Agent | Outcome | Reason |\n| --- | --- | --- | --- |\n"
    text += "".join(
        f"| {row['runner'] or 'local'} | {row['preset']} | {row['outcome']} | {row['reason'] or ''} |\n" for row in rows
    )
    text += (
        f"\nAll {len(rows)} selected cells prepared: {str(prepared).lower()}. "
        f"SDK launch checks passed: {str(sdk_passed).lower()}. "
        f"Vendor launch checks passed: {str(vendor_passed).lower()}. Independent approval is still required.\n"
    )
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(text)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(
        summarize(Path(sys.argv[2]), matrix=sys.argv[1] == "--summarize-matrix")
        if len(sys.argv) == 3 and sys.argv[1] in ("--summarize", "--summarize-matrix")
        else 2
    )
