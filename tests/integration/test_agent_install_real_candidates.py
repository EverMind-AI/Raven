"""Opt-in physical-host acceptance for all local installation candidates, without model requests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pytest

from raven.agent.subagent.backends.env import login_shell_env
from raven.agent.subagent.installer import INSTALL_RECIPES, InstallationService, _acceptance_key
from raven.agent.subagent.probe import probe_one
from raven.utils.install_components import _matches_version
from raven.utils.install_process import resource_busy, target_complete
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


@pytest.mark.parametrize("preset", sorted(INSTALL_RECIPES))
async def test_real_candidate_preparation_and_detection(tmp_path, monkeypatch, preset):
    if parent := os.environ.get("RAVEN_INSTALL_ROOT"):
        Path(parent).mkdir(parents=True, exist_ok=True)
        tmp_path = Path(tempfile.mkdtemp(prefix=f"{preset}-", dir=parent))
    env, context = isolated_environment(tmp_path, monkeypatch)
    cfg = configured_launch(preset, env)
    effective = {**env, **cfg.env}
    config = Path(env["RAVEN_HOME"]) / "config.json"
    original_config = config.read_bytes()
    service = InstallationService(accepted_targets=frozenset({_acceptance_key(preset)}))
    evidence = {
        "preset": preset,
        "head": context.get("RAVEN_ACCEPT_SOURCE_SHA") or context.get("GITHUB_SHA"),
        "runner_label": context.get("RAVEN_ACCEPT_RUNNER"),
        "outcome": "failed",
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
    except Exception as exc:
        from raven.security.redact import redact

        evidence["reason"] = redact(f"{type(exc).__name__}: {exc}", truncated=True)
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
        elif data.get("outcome") == "prepared":
            try:
                valid = _preparation_evidence(data, runner, sources)
            except (AttributeError, KeyError, TypeError, ValueError):
                valid = False
            if not valid:
                data = {"preset": preset, "outcome": "inconclusive", "reason": "incomplete_preparation_evidence"}
        rows.append(
            {**{key: data.get(key) for key in ("preset", "outcome", "reason", "head", "host")}, "runner": runner}
        )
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
    complete = prepared and sdk_passed
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "summary.json").write_text(
        json.dumps(
            {
                "all_selected_prepared": prepared,
                "sdk_launch_checks_passed": sdk_passed,
                "all_required_checks_passed": complete,
                "release_approved": False,
                "matrix": matrix,
                "rows": rows,
                "sdk": sdk_rows,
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
        f"SDK launch checks passed: {str(sdk_passed).lower()}. Independent approval is still required.\n"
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
