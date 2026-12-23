"""Installation candidate coverage, exclusions and complete runtime version intervals."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from raven.agent.subagent import adapter_install
from raven.agent.subagent.installer import INSTALL_RECIPES, installation_status, matches_launch
from raven.agent.subagent.mirasim_presets import MIRASIM_PRESETS
from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS, third_party_subagent_preset


def test_recipes_cover_every_local_preset_and_no_other_agent() -> None:
    local = set(THIRD_PARTY_SUBAGENT_PRESETS) - set(MIRASIM_PRESETS) - {"mirothinker"}
    assert len(local) == 16
    assert set(INSTALL_RECIPES) == local
    for key, recipe in INSTALL_RECIPES.items():
        assert recipe.preset == key
        assert recipe.sources and all(source.startswith("https://") for source in recipe.sources)
        assert recipe.executable
        assert recipe.candidate_platforms and recipe.candidate_architectures
        assert recipe.ignore_scripts or recipe.scripts
        if recipe.method == "native":
            assert recipe.candidate_version in {"1.0.6", "1.5.32", "3.11.1"}
            assert recipe.blockers
        else:
            assert recipe.package and recipe.candidate_version


def test_ci_keeps_vendor_downloads_out_of_agent_installation_checks():
    from pathlib import Path

    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    for path in workflows.iterdir():
        if path.suffix in {".yml", ".yaml"}:
            workflow = path.read_text(encoding="utf-8")
            for flag in ("RAVEN_REAL_CANDIDATE_ACCEPTANCE", "RAVEN_REAL_ADAPTER_ACCEPTANCE"):
                assert flag not in workflow, f"{path.name} references the manual download flag {flag}"


def test_acceptance_environment_does_not_forward_credentials_or_user_configuration(tmp_path, monkeypatch):
    from pathlib import Path

    from tests.integration.install_environment import isolated_environment

    secrets = (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
        "RAVEN_CONFIG_FILE",
        "NODE_OPTIONS",
    )
    for key in secrets:
        monkeypatch.setenv(key, "fixture-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://fixture:secret@example.invalid")
    monkeypatch.setenv("RAVEN_ACCEPT_DIAGNOSTIC", "1")
    env, context = isolated_environment(tmp_path, monkeypatch)
    assert not set(secrets) & (set(env) | set(context))
    assert "HTTPS_PROXY" not in env
    assert "RAVEN_ACCEPT_DIAGNOSTIC" not in env
    assert context["RAVEN_ACCEPT_DIAGNOSTIC"] == "1"
    for key in (
        "HOME",
        "USERPROFILE",
        "RAVEN_HOME",
        "npm_config_cache",
        "npm_config_userconfig",
        "npm_config_globalconfig",
    ):
        assert Path(env[key]).is_relative_to(tmp_path)
    assert Path(env["SSL_CERT_FILE"]).is_file()


@pytest.mark.parametrize("preset", sorted(INSTALL_RECIPES))
@pytest.mark.parametrize("windows", [False, True])
def test_configured_acceptance_profile_is_a_disabled_canonical_row(tmp_path, monkeypatch, preset, windows):
    import json

    from tests.integration import install_environment

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(install_environment.backend_env, "_on_windows", lambda: windows)
    monkeypatch.setattr(
        install_environment, "os", SimpleNamespace(name="nt" if windows else "posix", pathsep=os.pathsep)
    )
    cfg = install_environment.configured_launch(
        preset, {"RAVEN_HOME": str(tmp_path), "PATH": str(tmp_path / "runtime")}
    )
    original = third_party_subagent_preset(preset)
    assert matches_launch(cfg)
    assert cfg.enabled is False and cfg.command == original["command"]
    assert {key: value for key, value in cfg.env.items() if key != "PATH"} == original.get("env", {})
    expected = [
        tmp_path / "runtime",
        tmp_path / ("tools/npm" if windows else "tools/npm/bin"),
        tmp_path / "tools/native/bin",
    ]
    if windows and preset in ("hermes", "kiro"):
        expected.append(tmp_path / "tools/native" / preset / "current/bin")
    assert cfg.env["PATH"].split(os.pathsep) == [str(path) for path in expected]
    stored = json.loads((tmp_path / "config.json").read_text())["subagents"]["agents"][0]
    assert stored["enabled"] is False and stored["env"] == cfg.env


@pytest.mark.parametrize("change", [None, "different_runtime", "missing_role", "bad_version", "missing_base"])
def test_acceptance_profile_records_effective_runtime_without_ignoring_drift(change):
    import copy

    from tests.integration.install_environment import consistent_launch_profile

    initial = {role: {"path": f"/private/{role}", "version": [26, 13, 1]} for role in ("node", "npm", "npx")}
    profile = {
        "name": "configured_canonical_path",
        "initial": initial,
        "base_after_refresh": {"node": {"path": "/registry/node", "version": [22, 24, 0]}},
        "effective_after_refresh": copy.deepcopy(initial),
    }
    if change == "different_runtime":
        profile["effective_after_refresh"]["node"]["path"] = "/other/node"
    elif change == "missing_role":
        del profile["initial"]["npx"]
    elif change == "bad_version":
        profile["initial"]["npm"]["version"] = "11.20.0"
    elif change == "missing_base":
        del profile["base_after_refresh"]
    evidence = {"launch_profile": profile, "runtime": initial, "native_host": {"node": {"version": "v26.13.1"}}}
    assert consistent_launch_profile(evidence) is (change is None)


def test_acceptance_runtime_diagnostics_keep_role_failures_without_exposing_environment(monkeypatch):
    from raven.agent.subagent import installer
    from tests.integration import install_environment

    monkeypatch.setattr(
        install_environment.shutil, "which", lambda role, **kwargs: None if role == "npx" else f"/fixture/{role}"
    )

    def version(path, env):
        if path.endswith("npm"):
            raise TimeoutError("fixture runtime timeout")
        return (26, 13, 1)

    monkeypatch.setattr(installer, "_program_version", version)
    result = install_environment.selected_programs({"PATH": "/fixture", "OPENAI_API_KEY": "fixture-private"})
    assert result["node"] == {"path": "/fixture/node", "version": [26, 13, 1]}
    assert result["npm"]["error"] == "TimeoutError: fixture runtime timeout"
    assert result["npx"]["path"] is None and "error" in result["npx"]
    assert "fixture-private" not in str(result)


@pytest.mark.parametrize("error,exception", [(234, ValueError), (5, OSError)])
def test_windows_image_observer_distinguishes_budget_and_other_api_errors(monkeypatch, error, exception):
    import ctypes
    from unittest.mock import Mock

    from tests.integration import install_environment

    api = SimpleNamespace(
        **{
            name: Mock(return_value=0)
            for name in ("QueryInformationJobObject", "OpenProcess", "QueryFullProcessImageNameW", "CloseHandle")
        }
    )
    monkeypatch.setattr(install_environment, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: api, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda code: OSError(f"Windows fixture error {code}"), raising=False)
    client = SimpleNamespace(_endpoint=SimpleNamespace(_job=SimpleNamespace(_handle=123)))
    with pytest.raises(exception):
        install_environment.windows_process_images(client)
    api.OpenProcess.assert_not_called()


@pytest.mark.parametrize("condition", ["native", "node_arch", "node_version"])
def test_acceptance_host_requires_the_selected_native_architecture_and_runtime(monkeypatch, condition):
    import json
    import subprocess

    from tests.integration import install_environment

    monkeypatch.setattr(install_environment, "sys", SimpleNamespace(platform="linux", version="3.12.13 fixture"))
    monkeypatch.setattr(install_environment.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(install_environment.platform, "system", lambda: "Linux")
    monkeypatch.setattr(install_environment.platform, "platform", lambda: "Linux fixture")
    monkeypatch.setattr(install_environment.shutil, "which", lambda *args, **kwargs: "/fixture/node")
    data = {
        "platform": "linux",
        "arch": "x64" if condition == "node_arch" else "arm64",
        "version": "v22.24.0" if condition == "node_version" else "v26.13.1",
        "abi": "fixture",
    }
    monkeypatch.setattr(
        install_environment.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, json.dumps(data), ""),
    )
    if condition == "native":
        assert install_environment.native_host_identity({"PATH": "/fixture"}, "ubuntu-24.04-arm")["node"] == data
    else:
        with pytest.raises(ValueError):
            install_environment.native_host_identity({"PATH": "/fixture"}, "ubuntu-24.04-arm")


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "stale",
        "blocked",
        "corrupt",
        "source_hash",
        "native_profile",
        "warm_missing",
        "sdk_prompt",
        "sdk_sparse",
        "sdk_source_hash",
        "sdk_native_profile",
        "sdk_version",
        "nested_operation",
        "diagnostic",
        "sdk_nested_initialize",
        "runtime_profile",
        "sdk_runtime_profile",
        "grok_launch_missing",
        "grok_prompt",
        "grok_other_image",
        "grok_hash",
        "grok_auth_refused",
        "grok_control_only",
        "native_launch_missing",
        "native_launch_hash",
        "native_launch_prompt",
        "native_launch_local",
    ],
)
def test_matrix_summary_refuses_missing_stale_blocked_or_prompt_evidence(tmp_path, monkeypatch, change):
    import json

    from tests.integration.install_environment import NATIVE_RUNNERS, source_snapshot
    from tests.integration.test_agent_install_real_candidates import RUNNERS, summarize

    monkeypatch.setenv("RAVEN_ACCEPT_SOURCE_SHA", "current-head")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    sources = source_snapshot()
    programs = {role: {"path": f"/private/{role}", "version": [26, 13, 1]} for role in ("node", "npm", "npx")}
    profile = {
        "name": "configured_canonical_path",
        "initial": programs,
        "base_after_refresh": programs,
        "effective_after_refresh": programs,
        "effective_after_warm": programs,
        "effective_after_initialize": programs,
    }
    for runner in RUNNERS:
        system, arch = NATIVE_RUNNERS[runner]
        identity = {
            "python_platform": system,
            "arch": arch,
            "python": "3.12.13",
            "node": {"platform": system, "arch": arch, "version": "v26.13.1"},
        }
        for preset in INSTALL_RECIPES:
            case = tmp_path / runner / preset
            case.mkdir(parents=True)
            data = {"preset": preset, "head": "current-head", "runner_label": runner, "outcome": "prepared"}
            data.update(
                configuration_unchanged=True,
                installation={"prepared": True, "operation": {"state": "succeeded"}},
                duplicate_request={"started": False},
                after_probe={"status": "attention"},
                warm_repeat={"prepared": True, "operation": {"state": "succeeded"}},
                targets=[{"manifest": "fixture"}],
                manifests={"fixture": {"sha256": "0" * 64}},
                source_hash_mode="sha256_text_lf",
                source_hashes=sources,
                native_host=identity,
                launch_profile=profile,
                runtime=programs,
                warm_reused=True,
                targets_valid_after_warm=True,
                warm_worker={"state": "succeeded", "returncode": 0, "detail": "installation target already complete"},
                warm_manifest_hashes={"fixture": "0" * 64},
                configuration_before={"raven": "0" * 64, "npm_user": "0" * 64, "npm_global": "0" * 64},
                configuration_after={"raven": "0" * 64, "npm_user": "0" * 64, "npm_global": "0" * 64},
            )
            if runner == "windows-2025" and preset == "grok":
                data["vendor_config_preserved_during_installation"] = True
                data["repair"] = {
                    "before": {"prepared": False},
                    "after": {"prepared": True, "operation": {"state": "succeeded"}},
                    "vendor_config_preserved": True,
                    "restored_sha256": "0" * 64,
                }
                data["grok_launch"] = {
                    "passed": True,
                    "sent_methods": ["initialize"],
                    "package_version": "1.0.112",
                    "initialize": {"protocolVersion": 1, "agentInfo": {"version": "1.0.112"}},
                    "images": [{"pid": 123, "path": "C:/private/grok.exe"}],
                    "native_image": "C:/private/grok.exe",
                    "native_sha256": "0" * 64,
                    "native_image_sha256": "0" * 64,
                    "targets_unchanged": True,
                    "configuration_after_initialize": data["configuration_before"],
                }
            if runner == "windows-2025" and preset in ("antigravity", "hermes", "kiro"):
                from dataclasses import asdict

                from raven.agent.subagent.native_assets import native_asset

                pin = json.loads(json.dumps(asdict(native_asset(preset, "win32", "x64", ""))))
                from raven.utils.native_install import _WINDOWS_PACKAGES

                path = "C:/private/" + pin["entry"].split("/")[-1]
                data["targets"][0]["native"] = pin
                data["native_launch"] = {
                    "passed": True,
                    "sent_methods": ["initialize"],
                    "initialize": {"protocolVersion": 1, "agentInfo": {"version": pin["version"]}},
                    "images": [{"pid": 123, "path": path}],
                    "native_image": path,
                    "native_image_digest": _WINDOWS_PACKAGES[preset][2]
                    if preset in _WINDOWS_PACKAGES
                    else pin["digest"],
                    "targets_unchanged": True,
                    "configuration_after_initialize": data["configuration_before"],
                }
            (case / f"{preset}.json").write_text(json.dumps(data))
        sdk = tmp_path / runner / "codex/sdk"
        sdk.mkdir()
        for preset in ("claude_code", "codex"):
            recipe = INSTALL_RECIPES[preset]
            name = "@anthropic-ai/claude-agent-sdk" if preset == "claude_code" else "@openai/codex"
            version = "0.3.341" if preset == "claude_code" else "0.177.4"
            native = f"{name}-{system}-{arch}" if preset == "claude_code" else name
            native_version = version if preset == "claude_code" else f"{version}-{system}-{arch}"
            manifests = {
                str(i): {"name": package, "version": value, "sha256": "0" * 64}
                for i, (package, value) in enumerate(
                    ((recipe.package, recipe.candidate_version), (name, version), (native, native_version))
                )
            }
            (sdk / f"{preset}.json").write_text(
                json.dumps(
                    {
                        "preset": preset,
                        "head": "current-head",
                        "runner_label": runner,
                        "sent_methods": ["initialize"],
                        "outcome": "prepared_and_original_launch_initialize_passed",
                        "source_hash_mode": "sha256_text_lf",
                        "source_hashes": sources,
                        "native_host": identity,
                        "launch_profile": profile,
                        "runtime": programs,
                        "installation": {"prepared": True, "operation": {"state": "succeeded"}},
                        "initialize": {"protocolVersion": 1},
                        "configuration_unchanged": True,
                        "configuration_before": {"raven": None, "npm_user": "0" * 64, "npm_global": "0" * 64},
                        "configuration_after": {"raven": None, "npm_user": "0" * 64, "npm_global": "0" * 64},
                        "target_validation_after_initialize": True,
                        "targets": [{}],
                        "resolved_manifests": manifests,
                    }
                )
            )
    assert summarize(tmp_path, matrix=True) == 0
    if change == "native_launch_local":
        data = json.loads((tmp_path / "windows-2025/antigravity/antigravity.json").read_text())
        data["host"] = {"system": "Windows"}
        data["native_launch"]["passed"] = False
        (tmp_path / "antigravity.json").write_text(json.dumps(data))
        monkeypatch.setenv("RAVEN_ACCEPT_PRESET", "antigravity")
        monkeypatch.delenv("RAVEN_ACCEPT_RUNNER", raising=False)
        assert summarize(tmp_path) == 1
        summary = json.loads((tmp_path / "summary.json").read_text())
        assert summary["all_selected_prepared"] is True
        assert summary["vendor_launch_checks_passed"] is False
        assert len(summary["rows"]) == 1
        return
    target = tmp_path / RUNNERS[0] / "qwen_code/qwen_code.json"
    if change.startswith("native_launch_"):
        target = tmp_path / "windows-2025/antigravity/antigravity.json"
        data = json.loads(target.read_text())
        if change == "native_launch_missing":
            del data["native_launch"]
        elif change == "native_launch_hash":
            data["native_launch"]["native_image_digest"] = "0" * 128
        else:
            data["native_launch"]["sent_methods"].append("session/prompt")
        target.write_text(json.dumps(data))
    elif change.startswith("grok_"):
        target = tmp_path / "windows-2025/grok/grok.json"
        data = json.loads(target.read_text())
        if change == "grok_launch_missing":
            del data["grok_launch"]
        elif change == "grok_prompt":
            data["grok_launch"]["sent_methods"].append("session/prompt")
        elif change == "grok_other_image":
            data["grok_launch"]["images"][0]["path"] = "C:/other/grok.exe"
        elif change == "grok_auth_refused":
            data["grok_launch"].update(passed=False, initialize={"error": "Authentication required"})
        elif change == "grok_control_only":
            data["grok_launch"].update(passed=False, direct_native_control={"outcome": "initialized"})
        else:
            data["grok_launch"]["native_image_sha256"] = "f" * 64
        target.write_text(json.dumps(data))
    elif change == "missing":
        target.unlink()
    elif change == "corrupt":
        target.write_text("{")
    elif change.startswith("sdk_"):
        target = tmp_path / RUNNERS[0] / "codex/sdk/codex.json"
        data = json.loads(target.read_text())
        if change == "sdk_prompt":
            data["sent_methods"].append("session/prompt")
        elif change == "sdk_sparse":
            data = {key: data[key] for key in ("preset", "head", "runner_label", "sent_methods", "outcome")}
        elif change == "sdk_source_hash":
            data["source_hashes"]["tests/integration/test_agent_install_real_adapters.py"] = "f" * 64
        elif change == "sdk_native_profile":
            data["native_host"]["python"] = "3.12.1"
        elif change == "sdk_nested_initialize":
            data["initialize"] = ["unexpected"]
        elif change == "sdk_runtime_profile":
            data.pop("launch_profile")
        else:
            data["resolved_manifests"]["2"]["version"] = "0.177.5-linux-x64"
        target.write_text(json.dumps(data))
    else:
        data = json.loads(target.read_text())
        if change == "source_hash":
            data["source_hashes"]["raven/agent/subagent/installer.py"] = "f" * 64
        elif change == "native_profile":
            data["native_host"]["node"]["arch"] = "arm64"
        elif change == "warm_missing":
            data["warm_reused"] = False
        elif change == "nested_operation":
            data["installation"]["operation"] = ["unexpected"]
        elif change == "runtime_profile":
            data["launch_profile"]["effective_after_refresh"]["node"]["path"] = "/registry/node"
        elif change == "diagnostic":
            data["diagnostic_only"] = True
        else:
            data["head" if change == "stale" else "outcome"] = "old-head" if change == "stale" else "blocked"
        target.write_text(json.dumps(data))
    if change == "diagnostic":
        monkeypatch.setenv("RAVEN_ACCEPT_PRESET", "qwen_code")
        monkeypatch.setenv("RAVEN_ACCEPT_RUNNER", RUNNERS[0])
        assert summarize(target.parent) == 0
        local = json.loads((target.parent / "summary.json").read_text())
        assert local["matrix"] is False and local["release_approved"] is False
        assert local["rows"][0]["diagnostic_only"] is True
    assert summarize(tmp_path, matrix=True) == 1
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["all_required_checks_passed"] is False
    assert summary["all_selected_prepared"] is (change.startswith(("sdk_", "grok_", "native_launch_")))
    assert summary["release_approved"] is False
    assert len(summary["rows"]) == 64


@pytest.mark.parametrize("preset", sorted(INSTALL_RECIPES))
def test_unapproved_recipe_never_claims_to_have_started_or_prepared_an_agent(preset: str) -> None:
    status = installation_status(preset)
    assert status["availability"] == "blocked"
    assert status["reason"] == "execution_unavailable"
    assert status["prepared"] is None
    assert status["operation"] is None


@pytest.mark.parametrize("preset", [*MIRASIM_PRESETS, "mirothinker", "custom-agent", None])
def test_excluded_agents_have_no_executable_installation_target(preset: str | None) -> None:
    status = installation_status(preset)
    assert status["availability"] == "excluded"
    assert status["method"] is None
    assert status["candidate_version"] is None


def test_remote_and_raven_owned_rows_cannot_borrow_a_local_installation_recipe() -> None:
    assert installation_status("qwen_code", machine="box")["reason"] == "remote_machine"
    assert installation_status("qwen_code", own=True)["reason"] == "raven_agent"


@pytest.mark.parametrize(
    ("preset", "version", "accepted"),
    [
        ("qwen_code", (21, 9, 0), False),
        ("qwen_code", (22, 0, 0), True),
        ("minimax_code", (22, 18, 9), False),
        ("minimax_code", (22, 19, 0), True),
        ("minimax_code", (23, 9, 0), False),
        ("minimax_code", (24, 1, 0), False),
        ("minimax_code", (24, 2, 0), True),
        ("minimax_code", (26, 9, 0), True),
        ("minimax_code", (27, 0, 0), False),
        ("dsh", (24, 22, 2), False),
        ("dsh", (24, 22, 3), True),
        ("dsh", (25, 0, 0), False),
        ("dsh", (26, 13, 0), False),
        ("dsh", (26, 13, 1), True),
        ("openclaw", (24, 15, 9), False),
        ("openclaw", (24, 16, 0), True),
        ("openclaw", (25, 9, 0), False),
        ("openclaw", (26, 1, 0), True),
        ("kimi_code", (24, 14, 9), False),
        ("kimi_code", (24, 15, 0), True),
        ("qoder", (20, 8, 9), False),
        ("qoder", (20, 9, 0), True),
    ],
)
def test_runtime_ranges_preserve_unions_upper_bounds_and_documented_floors(preset, version, accepted) -> None:
    assert INSTALL_RECIPES[preset].accepts_node(version) is accepted


def test_an_undeclared_runtime_is_unknown_instead_of_accepted() -> None:
    assert INSTALL_RECIPES["hermes"].accepts_node((18, 0, 0)) is None


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_musl_platform_packages_do_not_depend_on_libc_ver_recognizing_musl(monkeypatch, arch):
    import io

    from raven.utils import install_components as components

    monkeypatch.setattr(components.sys, "platform", "linux")
    monkeypatch.setattr(components.platform, "machine", lambda: arch)
    monkeypatch.setattr(components.platform, "libc_ver", lambda: ("", ""))
    monkeypatch.setattr(components.os, "confstr", lambda *_: None, raising=False)
    monkeypatch.setattr(components.sysconfig, "get_config_var", lambda *_: "linux-musl")
    monkeypatch.setattr(components, "open", lambda *args, **kwargs: io.StringIO(""), raising=False)
    assert components.platform_libc()[0] == "musl"
    target = components.adapter_components("@agentclientprotocol/claude-agent-acp@0.117.1")
    assert target[0]["components"][0]["name"].endswith("-musl")


def test_unknown_libc_never_falls_back_to_a_glibc_installation(monkeypatch):
    import io

    from raven.agent.subagent import installer
    from raven.utils import install_components as components

    monkeypatch.setattr(components.sys, "platform", "linux")
    monkeypatch.setattr(components.platform, "libc_ver", lambda: ("", ""))
    monkeypatch.setattr(components.os, "confstr", lambda *_: None, raising=False)
    monkeypatch.setattr(components.sysconfig, "get_config_var", lambda *_: "unknown")
    monkeypatch.setattr(components, "open", lambda *args, **kwargs: io.StringIO(""), raising=False)
    with pytest.raises(ValueError, match="platform_unverified"):
        components.adapter_components("@agentclientprotocol/claude-agent-acp@0.117.1")
    assert "unknown" in installer._acceptance_key("claude_code")[-1]


@pytest.mark.parametrize("unavailable", [False, True])
def test_loaded_musl_runtime_reports_its_version_or_remains_unknown(monkeypatch, unavailable):
    import io
    import subprocess
    from pathlib import PurePosixPath

    from raven.utils import install_components as components

    monkeypatch.setattr(components, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(components, "Path", PurePosixPath)
    monkeypatch.setattr(components.platform, "libc_ver", lambda: ("", ""))
    monkeypatch.setattr(components.os, "confstr", lambda *_: None, raising=False)
    monkeypatch.setattr(components.sysconfig, "get_config_var", lambda *_: "linux-musl")
    monkeypatch.setattr(
        components, "open", lambda *_, **__: io.StringIO("0-1 r-xp 0 0:0 1 /lib/ld-musl-x86_64.so.1\n"), raising=False
    )
    calls = []

    def version(argv, **kwargs):
        calls.append((argv, kwargs))
        if unavailable:
            raise subprocess.TimeoutExpired(argv, 2)
        return subprocess.CompletedProcess(argv, 1, "", "musl libc (x86_64)\nVersion 1.2.5\n")

    monkeypatch.setattr(components.subprocess, "run", version)
    components._musl_version.cache_clear()
    try:
        expected = ("musl", "" if unavailable else "1.2.5")
        assert components.platform_libc() == expected
        assert components.platform_libc() == expected
        assert len(calls) == 1
        assert calls[0][0] == ["/lib/ld-musl-x86_64.so.1"] and calls[0][1]["timeout"] == 2
    finally:
        components._musl_version.cache_clear()


def test_linux_confstr_identifies_glibc_when_python_has_no_version(monkeypatch):
    from raven.utils import install_components as components

    monkeypatch.setattr(components, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(components.platform, "libc_ver", lambda: ("", ""))
    monkeypatch.setattr(components.os, "confstr", lambda *_: "glibc 2.39", raising=False)
    assert components.platform_libc() == ("glibc", "2.39")


def test_launch_paths_follow_the_hosts_case_rules(tmp_path):
    import os

    from raven.agent.subagent.installer import _same_path

    selected = str(tmp_path / "qwen.cmd")
    assert _same_path(selected, selected)
    assert _same_path(str(tmp_path / "qwen.CMD"), selected) is (os.name == "nt")
    assert not _same_path(str(tmp_path / "other/qwen.cmd"), selected)
    assert not _same_path(None, selected)


def test_pi_requires_its_external_cli_and_the_preset_adapter() -> None:
    recipe = INSTALL_RECIPES["pi"]
    assert recipe.package == "@earendil-works/pi-coding-agent"
    assert recipe.executable == "pi"
    assert recipe.adapter == "pi-acp@0.0.36"


@pytest.mark.parametrize("preset", sorted(INSTALL_RECIPES))
def test_renaming_a_canonical_row_preserves_its_target(preset):
    row = third_party_subagent_preset(preset)
    row["name"] = "my renamed agent"
    assert matches_launch(SimpleNamespace(**row))


@pytest.mark.parametrize(
    "change",
    [
        {"command": "npx -y @agentclientprotocol/claude-agent-acp@0.81.1"},
        {"command": "custom-agent acp"},
        {"cwd": "/custom/project"},
        {"env": {"CODEX_PATH": "/custom/codex"}},
        {"machine": "box"},
        {"kind": "cli"},
    ],
)
def test_an_actual_entry_cannot_borrow_another_installations_prepared_verdict(change):
    row = third_party_subagent_preset("claude_code")
    cfg = SimpleNamespace(**{**row, **change})
    assert not matches_launch(cfg)
    assert installation_status("claude_code", configuration=cfg)["prepared"] is None
    assert installation_status("claude_code", configuration=cfg)["reason"] == "launch_mismatch"


async def test_overlapping_web_generations_only_close_the_last_service_owner():
    from raven.agent.subagent.installer import InstallationService

    closed = []

    class Observed(InstallationService):
        async def close(self):
            closed.append(True)

    service = Observed()
    old, new = object(), object()
    service.attach(old)
    service.attach(new)
    await service.detach(old)
    assert not closed
    await service.detach(new)
    assert closed == [True]


async def test_shutdown_before_a_queued_attempt_starts_still_records_interruption():
    from raven.agent.subagent.installer import InstallationService, _acceptance_key

    service = InstallationService(accepted_targets=frozenset({_acceptance_key("qwen_code")}))
    await service.start("qwen_code")
    await service.close()
    operation = service.status("qwen_code")["operation"]
    assert operation["state"] == "failed"
    assert operation["error_code"] == "interrupted"
    assert operation["finished_at_ms"] is not None


def _write_target(target):
    import json
    from pathlib import Path

    package = Path(target["manifest"]).parent
    package.mkdir(parents=True, exist_ok=True)
    metadata = {"name": target["name"], "version": target["version"], "bin": {"adapter": "entry.js"}}
    (package / "package.json").write_text(json.dumps(metadata))
    (package / "entry.js").write_text("fixture")
    for relative in target.get("files", []):
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")

    def components(owner, rows, parent_version=None):
        for row in rows:
            version = row["version"]
            version = "0.177.4" if version.startswith("^") else version.replace("{parent}", parent_version or "")
            child = owner / "node_modules" / row["name"]
            child.mkdir(parents=True, exist_ok=True)
            (child / "package.json").write_text(
                json.dumps({"name": row.get("identity", row["name"]), "version": version})
            )
            for relative in row.get("files", []) + row.get("executables", []):
                path = child / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
                path.chmod(0o755)
            components(child, row.get("components", []), version)

    components(package, target.get("components", []))
    if target.get("entry_manifest"):
        Path(target["entry_manifest"]).write_text("{}")
    if target.get("executable"):
        executable = Path(target["executable"])
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)


@pytest.fixture
def recipes_env(tmp_path, monkeypatch):
    import os
    import subprocess
    from pathlib import Path

    from raven.acp_client import npx_fetch
    from raven.agent.subagent import installer
    from raven.agent.subagent.backends import env as agent_env
    from raven.utils import mirrors

    if os.name == "nt":
        pytest.skip("POSIX fake executables; native Windows lifecycle acceptance remains pending")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ["node", "npm", "npx"]:
        path = bindir / name
        path.write_text("#!/bin/sh\nexit 97\n")
        path.chmod(0o755)
    home = tmp_path / "raven"
    home.mkdir()
    shell = {"HOME": str(tmp_path), "PATH": f"{bindir}:/usr/bin:/bin", "npm_config_cache": str(tmp_path / "cache")}
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(agent_env, "_LOGIN_ENV", shell)
    monkeypatch.setattr(agent_env, "refresh_login_shell_env", lambda: True)
    versions = {"node": "v26.13.1", "npm": "11.16.0", "pi": "1.10.0"}
    queries = []

    def version(argv, **kwargs):
        assert argv[1:] == ["--version"]
        name = Path(argv[0]).name
        assert name in versions
        queries.append(name)
        return subprocess.CompletedProcess(argv, 0, versions[name] + "\n", "")

    monkeypatch.setattr(installer.subprocess, "run", version)
    installs = []
    adapters = []
    targets = {}

    def install(argv, **kwargs):
        target = kwargs["validation"]
        if target.get("require_bins"):
            spec = f"{target['name']}@{target['version']}"
            adapters.append(spec)
            targets[spec] = target
        else:
            installs.append((argv, kwargs))
        if kwargs["validation"]["name"] == "@xai-official/grok":
            _write_official_grok_layout(kwargs["validation"], kwargs["env"]["GROK_HOME"])
        else:
            _write_target(kwargs["validation"])
        if kwargs.get("complete_file") and not target.get("require_bins"):
            from pathlib import Path

            marker = Path(kwargs["complete_file"])
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(__import__("json").dumps(target))
        return SimpleNamespace(
            process=SimpleNamespace(poll=lambda: 0, wait=lambda timeout: 0),
            status=lambda: {"returncode": 0, "state": "succeeded", "detail": "fixture"},
            stop=lambda: None,
        )

    monkeypatch.setattr(installer, "start_install_process", install)

    async def forbidden_shared_download(*args, **kwargs):
        raise AssertionError("Explicit installation must not download through the shared Connect path")

    monkeypatch.setattr(mirrors, "package_launch_async", forbidden_shared_download)
    monkeypatch.setattr(mirrors, "npm_registry_env", lambda *args: {})
    monkeypatch.setattr(npx_fetch, "ensure_fetched", forbidden_shared_download)

    accepted = frozenset(installer._acceptance_key(k) for k, r in INSTALL_RECIPES.items() if r.method != "native")
    service = installer.InstallationService(accepted_targets=accepted)
    return SimpleNamespace(
        service=service,
        shell=shell,
        installs=installs,
        adapters=adapters,
        targets=targets,
        versions=versions,
        queries=queries,
        bindir=bindir,
        home=home,
    )


async def _finished(env, preset):
    import asyncio

    await asyncio.gather(*(attempt.task for attempt in env.service.attempts.values() if attempt.task))
    return env.service.status(preset)


async def test_remote_only_configurations_never_start_a_local_installation(recipes_env):
    remote = SimpleNamespace(**{**third_party_subagent_preset("qwen_code"), "machine": "registered-box"})
    result = await recipes_env.service.start("qwen_code", configurations=(remote,))
    assert not result["started"]
    assert result["installation"]["reason"] == "remote_machine"
    assert not recipes_env.queries and not recipes_env.installs and not recipes_env.adapters
    assert not recipes_env.service.attempts


@pytest.mark.parametrize("part", ["tools", "tools/npm", "tools/npm/.receipts", "tools/npm/.installation.lock"])
async def test_redirected_npm_control_paths_are_refused_before_start(recipes_env, part):
    import json

    env = recipes_env
    outside = env.home.parent / "unrelated"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("unchanged")
    controlled = env.home / part
    controlled.parent.mkdir(parents=True, exist_ok=True)
    controlled.symlink_to(
        sentinel if part.endswith(".lock") else outside, target_is_directory=not part.endswith(".lock")
    )
    await env.service.start("qwen_code")
    status = await _finished(env, "qwen_code")
    assert status["operation"]["error_code"] == "path_conflict", json.dumps(status)
    assert sentinel.read_text() == "unchanged"
    assert not env.installs


async def test_an_installed_adapter_missing_its_sdk_can_be_repaired(recipes_env):
    import json
    from pathlib import Path

    from raven.acp_client.npx_fetch import cache_key

    spec = "@agentclientprotocol/claude-agent-acp@0.117.1"
    entry = Path(recipes_env.shell["npm_config_cache"]) / "_npx" / cache_key(spec)
    package = entry / "node_modules/@agentclientprotocol/claude-agent-acp"
    package.mkdir(parents=True)
    (entry / "package.json").write_text("{}")
    (package / "package.json").write_text(
        json.dumps({"name": "@agentclientprotocol/claude-agent-acp", "version": "0.117.1", "bin": "entry.js"})
    )
    (package / "entry.js").write_text("inert existing wrapper")
    await recipes_env.service.start("claude_code")
    status = await _finished(recipes_env, "claude_code")
    assert status["prepared"] is True, status
    assert recipes_env.adapters == [spec]


async def test_a_different_existing_sdk_version_is_not_quarantined(recipes_env):
    import json
    from pathlib import Path

    from raven.acp_client.npx_fetch import cache_key

    spec = "@agentclientprotocol/claude-agent-acp@0.117.1"
    entry = Path(recipes_env.shell["npm_config_cache"]) / "_npx" / cache_key(spec)
    target = adapter_install.npx_target(entry, spec)
    _write_target(target)
    sdk = Path(target["manifest"]).parent / "node_modules/@anthropic-ai/claude-agent-sdk/package.json"
    metadata = json.loads(sdk.read_text())
    metadata["version"] = "0.3.340"
    sdk.write_text(json.dumps(metadata))
    before = sdk.read_bytes()
    await recipes_env.service.start("claude_code")
    status = await _finished(recipes_env, "claude_code")
    assert status["operation"]["error_code"] == "version_conflict"
    assert sdk.read_bytes() == before
    assert not recipes_env.adapters


@pytest.mark.parametrize(
    "case,error",
    [
        ("relative_path", "path_unreachable"),
        ("missing_npm", "dependency_missing"),
        ("node_floor", "runtime_incompatible"),
        ("npm_node_floor", "runtime_incompatible"),
        ("unstable_version", "dependency_version"),
        ("conflicting_paths", "path_conflict"),
    ],
)
async def test_runtime_preflight_refusals_do_not_start_an_installation(recipes_env, case, error):
    env = recipes_env
    configurations = ()
    if case == "relative_path":
        env.shell["PATH"] = "relative"
    elif case == "missing_npm":
        env.shell["PATH"] = str(env.bindir)
        (env.bindir / "npm").unlink()
    elif case == "node_floor":
        env.versions["node"] = "v18.0.0"
    elif case == "npm_node_floor":
        env.versions.update(node="v22.0.0", npm="11.16.0")
    elif case == "unstable_version":
        env.versions["npm"] = "unknown version"
    else:
        configurations = tuple(
            SimpleNamespace(**{**third_party_subagent_preset("qwen_code"), "env": {"PATH": path}})
            for path in (str(env.bindir), str(env.home))
        )
    await env.service.start("qwen_code", configurations=configurations)
    status = await _finished(env, "qwen_code")
    assert status["operation"]["state"] == "failed"
    assert status["operation"]["error_code"] == error
    assert not env.installs and not env.adapters


@pytest.mark.parametrize("ownership", ["external", "other_managed_version"])
async def test_an_existing_owner_refusal_yields_to_the_original_installed_probe(recipes_env, ownership):
    import json
    from pathlib import Path

    from raven.agent.subagent.installer import _npm_target
    from raven.agent.subagent.probe import probe_one
    from raven.rpc.methods.subagents import _as_configs

    env = recipes_env
    if ownership == "external":
        entry = env.bindir / "qwen"
        entry.write_text("#!/bin/sh\nexit 0\n")
        entry.chmod(0o755)
    else:
        target = _npm_target(INSTALL_RECIPES["qwen_code"])
        _write_target(target)
        manifest = Path(target["manifest"])
        data = json.loads(manifest.read_text())
        data["version"] = "0.29.0"
        manifest.write_text(json.dumps(data))
        entry = Path(target["executable"])
    before = entry.read_bytes()
    await env.service.start("qwen_code")
    status = await _finished(env, "qwen_code")
    cfg = _as_configs([third_party_subagent_preset("qwen_code")])[0]
    path = env.shell["PATH"] + __import__("os").pathsep + str(entry.parent)
    probe = await probe_one(cfg, source="preset", path=path)
    assert probe.status in ("ready", "attention")
    assert status["operation"]["state"] == "failed"
    assert status["operation"]["error_code"] == (
        "existing_installation" if ownership == "external" else "version_conflict"
    )
    assert status["prepared"] is None
    assert status["operation"]["retryable"] is False
    assert not env.installs and entry.read_bytes() == before
    if ownership == "external":
        entry.unlink()
        await env.service.start("qwen_code")
        repaired = await _finished(env, "qwen_code")
        assert repaired["prepared"] is True
        assert repaired["operation"]["state"] == "succeeded"


async def test_selected_mirror_prepares_through_the_owned_worker_only(recipes_env, monkeypatch):
    import json
    from pathlib import Path

    from raven.agent.subagent import installer
    from raven.utils import mirrors

    env = recipes_env
    monkeypatch.setattr(
        mirrors, "npm_registry_env", lambda *_: {"npm_config_registry": "https://registry.npmmirror.com"}
    )
    monkeypatch.setattr(mirrors, "_default_cache_root", lambda: env.home / "mirror-cache")
    calls = []

    def prepare(argv, **kwargs):
        target = kwargs["validation"]
        assert kwargs["env"]["npm_config_registry"] == "https://registry.npmmirror.com"
        assert "--global=false" in argv and "--prefix" in argv
        prefix = Path(target["manifest"]).parent
        for name, version in target["project"]["dependencies"].items():
            _write_target(
                {
                    "name": name,
                    "version": version,
                    "manifest": str(prefix / "node_modules" / name / "package.json"),
                    "components": target["package_components"][name],
                }
            )
        Path(target["manifest"]).write_text(json.dumps(target["project"]))
        Path(kwargs["complete_file"]).touch()
        calls.append(target)
        return SimpleNamespace(process=SimpleNamespace(poll=lambda: 0), status=lambda: {"returncode": 0})

    monkeypatch.setattr(installer, "start_install_process", prepare)
    await env.service.start("claude_code")
    status = await _finished(env, "claude_code")
    assert status["prepared"] is True
    assert status["operation"]["state"] == "succeeded"
    assert len(calls) == 1 and Path(calls[0]["resource"]).name == ".lock"


def test_unavailable_runtime_identity_and_policy_remain_explicit(tmp_path):
    import asyncio

    from raven.agent.subagent.installer import _failure_detail, _file_identity, _install_environment

    assert _file_identity(tmp_path / "missing") == (0, 0, 0, 0)
    assert _failure_detail(asyncio.TimeoutError()).startswith("timeout:")
    with pytest.raises(ValueError, match="dependency_version"):
        _install_environment(INSTALL_RECIPES["qwen_code"], {}, (99, 0, 0))


@pytest.mark.parametrize("preset", [k for k, r in INSTALL_RECIPES.items() if r.method != "native"])
async def test_each_non_native_recipe_prepares_its_actual_stages_without_connecting(recipes_env, preset):
    env = recipes_env
    if INSTALL_RECIPES[preset].ignore_scripts:
        env.versions["npm"] = "10.9.9"
    await env.service.start(preset)
    status = await _finished(env, preset)
    assert status["operation"]["state"] == "succeeded", status
    assert status["prepared"] is True
    recipe = INSTALL_RECIPES[preset]
    if recipe.method == "npx":
        assert not env.installs
        assert env.adapters == [f"{recipe.package}@{recipe.candidate_version}"]
    elif recipe.adapter:
        assert len(env.installs) == 1
        assert env.adapters == [recipe.adapter]
    else:
        assert len(env.installs) == 1
        assert not env.adapters
    assert set(env.queries) <= {"node", "npm"}
    assert all(call[1]["env"]["npm_config_engine_strict"] == "true" for call in env.installs)


async def test_existing_compatible_user_pi_is_preserved_and_only_the_adapter_is_prepared(recipes_env):
    env = recipes_env
    pi = env.bindir / "pi"
    pi.write_text("#!/bin/sh\nexit 97\n")
    pi.chmod(0o755)
    before = pi.read_bytes()
    env.versions["pi"] = "0.99.0"
    await env.service.start("pi")
    status = await _finished(env, "pi")
    assert status["prepared"] is True, status
    assert not env.installs
    assert env.adapters == ["pi-acp@0.0.36"]
    assert pi.read_bytes() == before
    pi.unlink()
    assert env.service.status("pi")["prepared"] is False


async def test_old_user_pi_is_not_upgraded_or_replaced(recipes_env):
    env = recipes_env
    pi = env.bindir / "pi"
    pi.write_text("#!/bin/sh\nexit 97\n")
    pi.chmod(0o755)
    env.versions["pi"] = "0.98.9"
    await env.service.start("pi")
    status = await _finished(env, "pi")
    assert status["operation"]["error_code"] == "version_conflict"
    assert not env.installs and not env.adapters


@pytest.mark.parametrize("preset", ["claude_code", "codex"])
async def test_an_adapter_does_not_remain_prepared_when_its_real_runtime_disappears(recipes_env, preset):
    from pathlib import Path

    env = recipes_env
    await env.service.start(preset)
    assert (await _finished(env, preset))["prepared"] is True
    target = next(iter(env.targets.values()))
    first = target["components"][0]
    package = Path(target["manifest"]).parent / "node_modules" / first["name"]
    (package / "package.json").unlink()
    assert env.service.status(preset)["prepared"] is False


@pytest.mark.parametrize("preset", ["claude_code", "codex", "pi"])
async def test_direct_adapter_install_captures_a_cold_launch_environment(recipes_env, monkeypatch, preset):
    from raven.agent.subagent.backends import env as agent_env

    shell = dict(agent_env._LOGIN_ENV)
    captures = []

    def capture(**kwargs):
        captures.append(kwargs)
        return shell

    monkeypatch.setattr(agent_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(agent_env, "_LOGIN_ENV_FAILED", False)
    monkeypatch.setattr(agent_env, "_capture_now", capture)
    assert recipes_env.service.status(preset)["reason"] == "cache_identity_unproven"
    assert (await recipes_env.service.start(preset))["started"] is True
    assert (await _finished(recipes_env, preset))["prepared"] is True
    assert len(captures) == 1


@pytest.mark.parametrize("target", ["custom", "unaccepted"])
async def test_cold_environment_capture_does_not_bypass_install_guards(recipes_env, monkeypatch, target):
    from raven.agent.subagent.backends import env as agent_env
    from raven.agent.subagent.installer import InstallationService

    monkeypatch.setattr(agent_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(agent_env, "_LOGIN_ENV_FAILED", False)
    monkeypatch.setattr(agent_env, "_capture_now", lambda **_: pytest.fail("blocked target must not capture a shell"))
    if target == "custom":
        service = recipes_env.service
        rows = (SimpleNamespace(preset="pi", kind="acp", command="custom", cwd=None, env={}, machine=None),)
    else:
        service = InstallationService()
        rows = ()
    assert (await service.start("pi", configurations=rows))["started"] is False
    assert not service.attempts


@pytest.mark.parametrize("libc", [("musl", "1.2.5"), ("glibc", "2.38"), ("glibc", "2.40")])
def test_acceptance_does_not_spread_to_a_different_linux_abi(monkeypatch, libc):
    from raven.agent.subagent import installer
    from raven.utils import install_components

    monkeypatch.setattr(installer, "_target_key", lambda preset: (preset, "linux", "x64"))
    monkeypatch.setattr(install_components, "platform_libc", lambda: ("glibc", "2.39"))
    accepted = installer._acceptance_key("qwen_code")
    service = installer.InstallationService(accepted_targets=frozenset({accepted}))
    assert service.status("qwen_code")["availability"] == "auto"
    monkeypatch.setattr(install_components, "platform_libc", lambda: libc)
    assert service.status("qwen_code")["reason"] == "execution_unavailable"


def test_native_acceptance_is_bound_to_the_selected_publisher_bytes(monkeypatch):
    from raven.agent.subagent import installer

    asset = SimpleNamespace(algorithm="sha256", digest="a" * 64, version="1.5.32")
    monkeypatch.setattr(installer, "_native_candidate", lambda _: asset)
    accepted = installer._acceptance_key("antigravity")
    service = installer.InstallationService(accepted_targets=frozenset({accepted}))
    assert service.status("antigravity")["availability"] == "auto"
    asset.digest = "b" * 64
    assert service.status("antigravity")["reason"] == "execution_unavailable"


def test_native_status_reports_the_selected_tuple_version_without_a_new_rpc_field(monkeypatch):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "_target_key", lambda preset: (preset, "win32", "x64"))
    status = installer.installation_status("antigravity")
    assert status["candidate_version"] == "1.6.1"
    assert status["availability"] == "blocked" and status["prepared"] is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "install.json",
        ".publication.json",
        ".pending",
        ".complete.json",
        ".complete.partial",
        "receipt",
        "resource",
        "alias",
        "receipt_owner",
    ],
)
async def test_windows_native_known_write_endpoints_are_checked_before_the_worker(tmp_path, monkeypatch, endpoint):
    import os
    from unittest.mock import AsyncMock

    from raven.agent.subagent import installer
    from raven.agent.subagent.native_assets import native_asset

    home = tmp_path / "home"
    home.mkdir()
    prefix, root = home / "tools/npm", home / "tools/native/antigravity"
    guarded = {
        "receipt": prefix / ".receipts/native-antigravity.json",
        "resource": prefix / ".installation.lock",
        "alias": prefix / "agy.exe",
    }.get(endpoint, root / endpoint)
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(
        installer,
        "os",
        SimpleNamespace(name="nt", W_OK=os.W_OK, X_OK=os.X_OK, access=os.access, pathsep=os.pathsep, path=os.path),
    )
    monkeypatch.setattr(installer, "managed_agent_bin", lambda: prefix)
    monkeypatch.setattr(installer, "_native_candidate", lambda _: native_asset("antigravity", "win32", "x64", ""))
    monkeypatch.setattr(installer, "login_shell_env", lambda: {"PATH": str(prefix)})
    original = installer._control_path

    def check(path, boundary, **kwargs):
        if path == guarded:
            raise ValueError("path_conflict: controlled write endpoint refusal")
        original(path, boundary, **kwargs)

    monkeypatch.setattr(installer, "_control_path", check)
    if endpoint == "receipt_owner":
        from raven.utils import native_install

        def refuse_owner(*args):
            raise ValueError("controlled write endpoint owner refusal")

        monkeypatch.setattr(native_install, "_check_path_receipt", refuse_owner)
    service = installer.InstallationService()
    execute = AsyncMock(side_effect=AssertionError("A refused endpoint must not start a worker"))
    monkeypatch.setattr(service, "_execute", execute)
    with pytest.raises(ValueError, match="existing_installation") as refusal:
        await service._install_native(INSTALL_RECIPES["antigravity"], installer._Attempt({}), [])
    assert "controlled write endpoint" in str(refusal.value.__cause__)
    execute.assert_not_awaited()


@pytest.mark.parametrize(
    "search,expected",
    [
        (r"c:\raven\TOOLS\NPM" + "\\", True),
        ("c:/raven/tools/npm/;C:/Windows/System32", True),
        (r"C:\raven\tools\part\..\npm", True),
        (r"C:\raven\tools\npm-other", False),
        (r".\tools\npm", False),
        ("", False),
    ],
)
def test_managed_windows_path_membership_accepts_equivalent_absolute_spellings(search, expected):
    from pathlib import Path

    from raven.agent.subagent.installer import _search_contains

    assert _search_contains(Path(r"C:\raven\tools\npm"), search, windows=True) is expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX host PATH uses case-sensitive colon-separated entries")
def test_managed_posix_path_membership_keeps_case_sensitive_selection():
    from pathlib import Path

    from raven.agent.subagent.installer import _search_contains

    assert _search_contains(Path("/private/npm"), "/usr/bin:/private/npm/", windows=False)
    assert not _search_contains(Path("/private/npm"), "/usr/bin:/private/NPM", windows=False)


@pytest.mark.parametrize("variant", ["exact", "trailing", "case", "parent_home", "implicit_case", "excluded"])
async def test_windows_native_service_normalizes_paths_without_rewriting_the_selected_path(
    tmp_path, monkeypatch, variant
):
    import json
    import os
    from unittest.mock import AsyncMock

    from raven.agent.subagent import installer
    from raven.agent.subagent.native_assets import native_asset

    home = tmp_path / "home"
    raw_home = home
    if variant == "parent_home":
        segment = tmp_path / "segment"
        segment.mkdir()
        raw_home = segment / ".." / "home"
    prefix = home / "tools/npm"
    search = str(prefix)
    if variant == "trailing":
        search += os.sep
    if variant in ("case", "implicit_case"):
        search = search.swapcase()
    if variant == "excluded":
        search = str(tmp_path / "unrelated")
    monkeypatch.setenv("RAVEN_HOME", str(raw_home))
    monkeypatch.setattr(
        installer,
        "os",
        SimpleNamespace(name="nt", W_OK=os.W_OK, X_OK=os.X_OK, access=os.access, pathsep=";", path=os.path),
    )
    monkeypatch.setattr(installer, "managed_agent_bin", lambda: raw_home / "tools/npm")
    monkeypatch.setattr(installer, "_native_candidate", lambda _: native_asset("antigravity", "win32", "x64", ""))
    monkeypatch.setattr(installer, "login_shell_env", lambda: {"PATH": search})
    seen = {}

    async def observe(argv, attempt, env, target, *args):
        seen.update(request=json.loads(argv[-1]), env=env, target=target)
        raise ValueError("controlled worker boundary reached")

    service = installer.InstallationService()
    execute = AsyncMock(side_effect=observe)
    monkeypatch.setattr(service, "_execute", execute)
    configurations = [] if variant == "implicit_case" else [SimpleNamespace(env={"PATH": search})]
    with pytest.raises(ValueError, match="path_unreachable" if variant == "excluded" else "controlled worker boundary"):
        await service._install_native(INSTALL_RECIPES["antigravity"], installer._Attempt({}), configurations)
    if variant == "excluded":
        execute.assert_not_awaited()
    else:
        execute.assert_awaited_once()
        assert seen["env"]["PATH"] == search
        assert seen["request"]["root"] == str(home / "tools/native/antigravity")
        assert seen["request"]["alias"] == str(prefix / "agy.exe")
        assert seen["target"]["native_root"] == str(home / "tools/native/antigravity")


def test_legacy_platform_only_acceptance_cannot_enable_execution():
    from raven.agent.subagent import installer

    service = installer.InstallationService(accepted_targets=frozenset({installer._target_key("qwen_code")}))
    assert service.status("qwen_code")["reason"] == "execution_unavailable"


@pytest.mark.parametrize(
    ("runtime_version", "native_version", "accepted"),
    [
        ("0.177.4", "0.177.4", True),
        ("0.177.3", "0.177.3", True),
        ("0.177.5", "0.177.5", True),
        ("0.177.4", "0.177.3", False),
        ("0.177.3", "0.177.4", False),
        ("0.177.5", "0.177.4", False),
        ("0.177.2", "0.177.2", False),
        ("0.178.0", "0.178.0", False),
    ],
)
def test_codex_runtime_follows_the_declared_range_and_matching_platform_package(
    tmp_path, runtime_version, native_version, accepted
):
    import json

    from raven.utils.install_components import adapter_components
    from raven.utils.install_process import target_complete

    components = adapter_components("@agentclientprotocol/codex-acp@2.14.1")
    assert components[0]["version"] == "^0.177.3"
    target = {
        "manifest": str(tmp_path / "adapter/package.json"),
        "name": "@agentclientprotocol/codex-acp",
        "version": "2.14.1",
        "components": components,
        "executable": str(tmp_path / "bin/codex-acp"),
    }
    _write_target(target)
    runtime = tmp_path / "adapter/node_modules/@openai/codex"
    native = runtime / "node_modules" / components[0]["components"][0]["name"]
    suffix = components[0]["components"][0]["version"].removeprefix("{parent}")
    for directory, version in ((runtime, runtime_version), (native, native_version + suffix)):
        manifest = directory / "package.json"
        metadata = json.loads(manifest.read_text())
        metadata["version"] = version
        manifest.write_text(json.dumps(metadata))
    assert target_complete(target) is accepted


@pytest.mark.parametrize("runtime_version", ["0.177.3", "0.177.4", "0.177.5"])
def test_existing_compatible_codex_cache_retains_connect_without_a_new_install(recipes_env, runtime_version):
    import json
    from pathlib import Path

    from raven.acp_client.npx_fetch import cache_key

    spec = "@agentclientprotocol/codex-acp@2.14.1"
    entry = Path(recipes_env.shell["npm_config_cache"]) / "_npx" / cache_key(spec)
    target = adapter_install.npx_target(entry, spec)
    _write_target(target)
    runtime = Path(target["manifest"]).parent / "node_modules/@openai/codex"
    native_spec = target["components"][0]["components"][0]
    native = runtime / "node_modules" / native_spec["name"]
    for folder, version in (
        (runtime, runtime_version),
        (native, native_spec["version"].replace("{parent}", runtime_version)),
    ):
        path = folder / "package.json"
        data = json.loads(path.read_text())
        data["version"] = version
        path.write_text(json.dumps(data))
    before = {path: path.read_bytes() for path in entry.rglob("*") if path.is_file()}
    status = recipes_env.service.status("codex")
    assert status["prepared"] is True and status["operation"] is None
    assert not recipes_env.installs and not recipes_env.adapters
    assert {path: path.read_bytes() for path in before} == before


_SCRIPT_PRESETS = ("opencode", "openclaw", "minimax_code", "dsh", "grok")


@pytest.mark.parametrize("npm", [(9, 9, 4), (10, 9, 9), (11, 15, 99), (11, 16, 0), (12, 2, 3)])
def test_script_policy_is_explicit_without_changing_shared_configuration(npm):
    from raven.agent.subagent.installer import _install_environment

    incoming = {
        "PATH": "/fixture",
        "npm_config_ignore_scripts": "false",
        "NPM_CONFIG_DANGEROUSLY_ALLOW_ALL_SCRIPTS": "true",
        "npm_config_allow_scripts": "unreviewed",
        "npm_config_strict_allow_scripts": "false",
    }
    original = incoming.copy()
    assert {r.preset for r in INSTALL_RECIPES.values() if not r.ignore_scripts} == set(_SCRIPT_PRESETS)
    for recipe in INSTALL_RECIPES.values():
        if recipe.method == "native":
            continue
        if not recipe.ignore_scripts and npm < (11, 16, 0):
            with pytest.raises(ValueError, match=r"npm_upgrade_required:.*11\.16\.0"):
                _install_environment(recipe, incoming, npm)
            continue
        result = _install_environment(recipe, incoming, npm)
        assert "NPM_CONFIG_DANGEROUSLY_ALLOW_ALL_SCRIPTS" not in result
        if recipe.ignore_scripts:
            assert result["npm_config_ignore_scripts"] == "true"
            assert "npm_config_allow_scripts" not in result
        else:
            assert result["npm_config_ignore_scripts"] == "false"
            assert result["npm_config_allow_scripts"] == ",".join(recipe.scripts)
            assert result["npm_config_strict_allow_scripts"] == "true"
            assert result["npm_config_dangerously_allow_all_scripts"] == "false"
    assert incoming == original


@pytest.mark.parametrize("preset", _SCRIPT_PRESETS)
async def test_script_installation_refuses_old_npm_before_writes_and_retries_after_upgrade(recipes_env, preset):
    env = recipes_env
    env.versions["npm"] = "11.15.0"
    await env.service.start(preset)
    status = await _finished(env, preset)
    operation = status["operation"]
    assert operation["state"] == "failed" and operation["phase"] == "preflight"
    assert operation["error_code"] == "npm_upgrade_required"
    assert "11.16.0" in operation["detail"] and "upgrade" in operation["detail"].lower()
    assert status["prepared"] is None and operation["retryable"]
    assert not env.installs and not env.adapters and not (env.home / "tools").exists()
    env.versions["npm"] = "11.16.0"
    await env.service.start(preset)
    assert (await _finished(env, preset))["prepared"] is True
    assert len(env.installs) == 1
    child = env.installs[0][1]["env"]
    assert child["npm_config_strict_allow_scripts"] == "true"
    assert child["npm_config_allow_scripts"] == ",".join(INSTALL_RECIPES[preset].scripts)


@pytest.mark.parametrize(
    "preset,reviewed",
    [
        ("openclaw", {"@google/genai@2.32.0", "protobufjs@7.6.6"}),
        (
            "dsh",
            {"@deepseek-ai/dsh-subprocess-local@0.3.0-rc.3", "node-pty@1.2.0-beta.15", "protobufjs@7.6.6"},
        ),
    ],
)
def test_newly_reviewed_dependency_scripts_keep_their_exact_versions(preset, reviewed):
    from raven.agent.subagent.installer import _install_environment

    env = _install_environment(INSTALL_RECIPES[preset], {}, (11, 20, 0))
    assert reviewed <= set(env["npm_config_allow_scripts"].split(","))
    assert not {entry.rpartition("@")[0] for entry in reviewed} & set(env["npm_config_allow_scripts"].split(","))
    assert env["npm_config_strict_allow_scripts"] == "true"
    assert env["npm_config_dangerously_allow_all_scripts"] == "false"


@pytest.mark.parametrize(
    ("npm", "node", "expected"),
    [
        ((10, 9, 9), (18, 16, 9), False),
        ((10, 9, 9), (18, 17, 0), True),
        ((11, 16, 0), (20, 16, 9), False),
        ((11, 16, 0), (20, 17, 0), True),
        ((11, 16, 0), (21, 9, 0), False),
        ((11, 16, 0), (22, 8, 9), False),
        ((11, 16, 0), (22, 9, 0), True),
        ((12, 2, 3), (22, 22, 1), False),
        ((12, 2, 3), (22, 22, 2), True),
        ((12, 2, 3), (23, 9, 0), False),
        ((12, 2, 3), (24, 14, 9), False),
        ((12, 2, 3), (24, 15, 0), True),
        ((12, 2, 3), (25, 9, 0), False),
        ((12, 2, 3), (26, 0, 0), True),
        ((13, 0, 0), (26, 0, 0), False),
    ],
)
def test_npm_own_runtime_intervals_are_checked_independently(npm, node, expected):
    from raven.agent.subagent.installer import _npm_accepts_node

    assert _npm_accepts_node(npm, node) is expected


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("npm error EBADENGINE", "runtime_incompatible"),
        ("npm error EACCES", "permission_denied"),
        ("npm error ENOSPC", "disk_full"),
        ("npm error ENOTFOUND", "network"),
        ("npm error ESTRICTALLOWSCRIPTS", "script_policy"),
    ],
)
def test_adapter_errors_have_the_same_classification_as_npm_steps(message, code):
    from raven.agent.subagent.installer import _failure_detail

    assert _failure_detail(RuntimeError(message)).startswith(code + ":")


async def test_pi_partial_adapter_failure_is_retryable_without_reinstalling_the_preserved_body(
    recipes_env, monkeypatch
):

    env = recipes_env
    pi = env.bindir / "pi"
    pi.write_text("fixture")
    pi.chmod(0o755)
    original = env.service._execute

    async def failed(*args, **kwargs):
        raise RuntimeError("npm error ENOSPC")

    monkeypatch.setattr(env.service, "_execute", failed)
    await env.service.start("pi")
    status = await _finished(env, "pi")
    assert status["prepared"] is False
    assert status["operation"]["error_code"] == "disk_full"
    assert status["operation"]["retryable"]
    monkeypatch.setattr(env.service, "_execute", original)
    await env.service.start("pi")
    assert (await _finished(env, "pi"))["prepared"] is True
    assert not env.installs


async def test_a_canonical_preparation_cannot_mark_an_old_pin_or_custom_entry_as_prepared(recipes_env):
    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    canonical = third_party_subagent_preset("claude_code")
    for change in [
        {"command": "npx -y @agentclientprotocol/claude-agent-acp@0.81.1"},
        {"command": "custom acp"},
        {"env": {"SDK_PATH": "/custom"}},
        {"cwd": "/custom"},
    ]:
        cfg = SimpleNamespace(**{**canonical, **change})
        status = env.service.status("claude_code", configuration=cfg)
        assert status["availability"] == "blocked"
        assert status["prepared"] is None
        assert status["operation"] is None
        started = await env.service.start("claude_code", configurations=(cfg,))
        assert started["started"] is False
    assert len(env.adapters) == 1


async def test_explicit_path_can_reuse_external_pi_without_requiring_the_managed_bin(recipes_env):
    env = recipes_env
    pi = env.bindir / "pi"
    pi.write_text("fixture")
    pi.chmod(0o755)
    cfg = SimpleNamespace(**{**third_party_subagent_preset("pi"), "env": {"PATH": env.shell["PATH"]}})
    await env.service.start("pi", configurations=(cfg,))
    assert (await _finished(env, "pi"))["prepared"] is True
    assert not env.installs


@pytest.mark.parametrize(
    ("system", "arch", "preset", "libc"),
    [
        ("linux", "riscv64", "qwen_code", ("glibc", "2.39")),
        ("win32", "arm64", "qoder", ("", "")),
        ("linux", "x64", "grok", ("musl", "1.2.5")),
        ("linux", "x64", "grok", ("glibc", "2.27")),
    ],
)
def test_known_unsupported_platforms_fail_before_any_installer(system, arch, preset, libc, monkeypatch):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "_target_key", lambda _: (preset, system, arch))
    monkeypatch.setattr(installer.platform, "libc_ver", lambda: libc)
    with pytest.raises(ValueError, match="platform_unsupported"):
        installer._platform_preflight(INSTALL_RECIPES[preset])


async def test_another_cache_writer_prevents_prepared_even_before_it_marks_pending(recipes_env):
    from pathlib import Path

    import portalocker

    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    resource = Path(next(iter(env.targets.values()))["resource"])
    resource.parent.mkdir(parents=True, exist_ok=True)
    with resource.open("a+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        assert env.service.status("claude_code")["prepared"] is None
    assert env.service.status("claude_code")["prepared"] is True


@pytest.mark.parametrize("missing", [False, True])
async def test_shared_prefix_writer_is_unknown_until_idle_not_a_healthy_agent_repair(recipes_env, missing):
    from pathlib import Path

    import portalocker

    env = recipes_env
    for preset in ("qwen_code", "codebuddy"):
        await env.service.start(preset)
        assert (await _finished(env, preset))["prepared"] is True
    attempt = env.service.attempts[env.service._key("qwen_code")]
    other = env.service.attempts[env.service._key("codebuddy")]
    resource = Path(attempt.targets[0]["resource"])
    assert str(resource) == other.targets[0]["resource"]
    entry = Path(attempt.entry)
    retained = entry.with_name(entry.name + ".retained")
    before = len(env.queries)
    with resource.open("a+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        if missing:
            entry.rename(retained)
        for preset in ("qwen_code", "codebuddy"):
            status = env.service.status(preset)
            assert status["prepared"] is None
            assert status["operation"]["state"] == "succeeded"
    assert env.service.status("qwen_code")["prepared"] is (not missing)
    assert env.service.status("codebuddy")["prepared"] is True
    if missing:
        retained.rename(entry)
        assert env.service.status("qwen_code")["prepared"] is True
    assert len(env.queries) == before


async def test_cache_inspection_without_a_local_attempt_does_not_trust_an_active_writer(recipes_env):
    from pathlib import Path

    import portalocker

    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    attempt = env.service.attempts.pop(env.service._key("claude_code"))
    assert env.service.status("claude_code")["prepared"] is True
    resource = Path(attempt.targets[0]["resource"])
    resource.parent.mkdir(parents=True, exist_ok=True)
    with resource.open("a+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        status = env.service.status("claude_code")
        assert status["prepared"] is None and status["operation"] is None
    assert env.service.status("claude_code")["prepared"] is True


def test_mirror_inspection_without_an_attempt_is_unknown_while_the_mirror_writer_is_active(
    recipes_env, tmp_path, monkeypatch
):
    import hashlib
    import json

    import portalocker

    from raven.utils import mirrors

    spec = "@agentclientprotocol/claude-agent-acp@0.117.1"
    prefix = tmp_path / "mirror" / hashlib.sha256(spec.encode()).hexdigest()[:16]
    manifest = {"private": True, "dependencies": {"@agentclientprotocol/claude-agent-acp": "0.117.1"}}
    _write_target(adapter_install.npx_target(prefix, spec))
    (prefix / "package.json").write_text(json.dumps(manifest))
    (prefix / ".installed").write_text("fixture")
    monkeypatch.setattr(mirrors, "_default_cache_root", lambda: tmp_path / "mirror")
    assert recipes_env.service.status("claude_code")["prepared"] is True
    with (prefix / ".lock").open("a+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        status = recipes_env.service.status("claude_code")
        assert status["prepared"] is None and status["operation"] is None
    assert recipes_env.service.status("claude_code")["prepared"] is True
    assert not recipes_env.installs and not recipes_env.adapters and not recipes_env.queries


@pytest.mark.parametrize("character", list("&^%|<>!()"))
@pytest.mark.parametrize("suffix", [".cmd", ".CMD", ".bat", ".BAT"])
def test_windows_batch_installation_guard_refuses_unsupported_arguments_without_execution(
    monkeypatch, character, suffix
):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._validate_installation_argv(
            [f"C:/Node/npm{suffix}", "install", "--prefix", f"C:/private/{character}/cache"]
        )
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._validate_installation_argv([f"C:/Node/{character}/npm{suffix}", "--version"])


@pytest.mark.parametrize(
    "system,program", [("posix", "/usr/bin/npm"), ("nt", "C:/Node/npm.exe"), ("nt", "C:/Node/npm.cmd")]
)
def test_batch_installation_guard_preserves_native_and_normal_space_arguments(monkeypatch, system, program):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "os", SimpleNamespace(name=system))
    prefix = "C:/private/normal space/cache" if program.endswith(".cmd") else "C:/private/&%/cache"
    installer._validate_installation_argv([program, "install", "--prefix", prefix])
    installer._validate_installation_argv([program, "install", "--prefix", "C:/private/\u2603 unicode/cache"])


@pytest.mark.parametrize("character", list("&^|<>(),;="))
def test_windows_batch_guard_distinguishes_quoted_launchers_and_literal_data(monkeypatch, character):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._validate_installation_argv([f"C:/unquoted{character}/npm.CMD", "--version"])
    installer._validate_installation_argv([f"C:/quoted {character}/npm.CMD", "--version"])
    installer._validate_installation_argv([f"C:/quoted\t{character}/npm.CMD", "--version"])
    if character in ",;=":
        installer._validate_installation_argv(["C:/Node/npm.cmd", "--prefix", f"C:/literal{character}/cache"])


@pytest.mark.parametrize("character", ["%", "!"])
def test_windows_batch_guard_does_not_treat_quoted_expansion_characters_as_safe(monkeypatch, character):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._validate_installation_argv([f"C:/quoted {character}/npm.cmd", "--version"])
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._validate_installation_argv(["C:/Node/npm.cmd", "--prefix", f"C:/quoted {character}/cache"])


async def test_resolved_batch_guard_runs_before_worker_or_version_process(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from raven.agent.subagent import installer

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(installer, "resolve_program", lambda *args, **kwargs: ["C:/unsupported/%/npm.CMD", "--version"])
    process = Mock(side_effect=AssertionError("A refused runtime must not start a process"))
    monkeypatch.setattr(installer.subprocess, "run", process)
    monkeypatch.setattr(installer, "start_install_process", process)
    with pytest.raises(ValueError, match="path_unreachable"):
        installer._program_version("npm", {})
    service = installer.InstallationService()
    with pytest.raises(ValueError, match="path_unreachable"):
        await service._execute(["npm", "install"], None, {}, {}, tmp_path / "lock", tmp_path / "receipt")
    process.assert_not_called()


async def test_partial_pi_target_still_retries_after_an_adapter_path_refusal(recipes_env, monkeypatch):
    env = recipes_env
    original = env.service._execute

    async def refuse(argv, attempt, environment, validation, resource, stamp):
        if validation.get("name") == "pi-acp":
            raise ValueError("path_unreachable: unsupported private adapter path")
        await original(argv, attempt, environment, validation, resource, stamp)

    monkeypatch.setattr(env.service, "_execute", refuse)
    await env.service.start("pi")
    failed = await _finished(env, "pi")
    assert len(env.installs) == 1
    assert failed["prepared"] is False
    assert failed["operation"]["retryable"] is True
    assert failed["operation"]["error_code"] == "path_unreachable"
    monkeypatch.setattr(env.service, "_execute", original)
    await env.service.start("pi")
    assert (await _finished(env, "pi"))["prepared"] is True
    assert len(env.installs) == 1


async def test_an_installation_path_refusal_without_completed_targets_preserves_connect(recipes_env, monkeypatch):
    env = recipes_env

    async def refuse(*args, **kwargs):
        raise ValueError("path_unreachable: unsupported Windows batch path")

    monkeypatch.setattr(env.service, "_execute", refuse)
    await env.service.start("qwen_code")
    status = await _finished(env, "qwen_code")
    assert status["prepared"] is None
    assert status["operation"]["error_code"] == "path_unreachable"
    assert status["operation"]["retryable"] is False
    assert not env.installs and not env.adapters


@pytest.mark.parametrize(
    ("node", "glibc", "accepted"),
    [
        ((22, 19, 0), "2.28", False),
        ((22, 19, 0), "2.29", True),
        ((24, 2, 0), "2.29", True),
        ((25, 0, 0), "2.33", False),
        ((25, 0, 0), "2.34", True),
        ((26, 1, 0), "2.33", False),
        ((26, 1, 0), "2.34", True),
    ],
)
def test_minimax_sqlite_prebuild_requirements_depend_on_the_node_abi(node, glibc, accepted, monkeypatch):
    from raven.agent.subagent import installer

    monkeypatch.setattr(installer.os.sys, "platform", "linux")
    monkeypatch.setattr(installer.platform, "libc_ver", lambda: ("glibc", glibc))
    if accepted:
        installer._runtime_preflight(INSTALL_RECIPES["minimax_code"], node)
    else:
        with pytest.raises(ValueError, match="platform_unverified"):
            installer._runtime_preflight(INSTALL_RECIPES["minimax_code"], node)


async def test_status_handles_an_inaccessible_resource_lock_without_running_a_program(recipes_env, monkeypatch):
    from raven.agent.subagent import installer

    env = recipes_env
    await env.service.start("qwen_code")
    assert (await _finished(env, "qwen_code"))["prepared"] is True
    before = len(env.queries)

    def denied(_):
        raise PermissionError("fixture lock cannot be read")

    monkeypatch.setattr(installer, "resource_busy", denied)
    assert env.service.status("qwen_code")["prepared"] is None
    assert len(env.queries) == before


def _write_official_grok_layout(target, grok_home):
    import json
    from pathlib import Path

    from raven.agent.subagent.installer import _target_key

    """Model published paths independently of the validation descriptor."""
    package = Path(target["manifest"]).parent
    package.mkdir(parents=True, exist_ok=True)
    (package / "package.json").write_text(
        json.dumps({"name": "@xai-official/grok", "version": "1.0.112", "bin": {"grok": "bin/grok"}})
    )
    bindir = package / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "grok-bootstrap.js").write_text("inert bootstrap fixture")
    native = bindir / "grok-native"
    native.write_text("#!/bin/sh\nexit 97\n")
    native.chmod(0o755)
    (bindir / "grok").symlink_to("grok-native")
    _, system, arch = _target_key("grok")
    optional = package / "node_modules" / f"@xai-official/grok-{system}-{arch}"
    (optional / "bin").mkdir(parents=True)
    (optional / "package.json").write_text(
        json.dumps({"name": f"@xai-official/grok-{system}-{arch}", "version": "1.0.112"})
    )
    (optional / "bin/grok.br").write_bytes(b"inert compressed-input fixture")
    native_home = Path(grok_home) / "bin"
    native_home.mkdir(parents=True, exist_ok=True)
    produced = native_home / "grok-1.0.112"
    produced.write_text("#!/bin/sh\nexit 97\n")
    produced.chmod(0o755)
    (native_home / "grok").symlink_to(produced.name)
    entry = Path(target["executable"])
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.symlink_to(bindir / "grok")
    assert not (optional / "bin/grok").exists()


@pytest.mark.parametrize("cache", ["", "cache", "../cache", "~/cache"])
@pytest.mark.parametrize("preset", ["claude_code", "codex", "pi"])
async def test_adapter_preparation_refuses_workspace_dependent_cache_before_download(recipes_env, cache, preset):
    env = recipes_env
    env.shell["npm_config_cache"] = cache
    status = env.service.status(preset)
    assert status["availability"] == "blocked"
    assert status["reason"] == "cache_identity_unproven"
    result = await env.service.start(preset)
    assert result["started"] is False
    assert result["installation"]["operation"] is None
    assert not env.adapters and not env.installs and not env.queries


async def test_cache_identity_is_rechecked_without_a_version_process(recipes_env, tmp_path):
    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    before = len(env.queries)
    env.shell["npm_config_cache"] = "cache"
    status = env.service.status("claude_code")
    assert status["prepared"] is None
    assert status["availability"] == "blocked"
    env.shell["npm_config_cache"] = str(tmp_path / "different-absolute-cache")
    assert env.service.status("claude_code")["prepared"] is None
    assert len(env.queries) == before


@pytest.mark.parametrize("role", ["node", "npm", "npx"])
@pytest.mark.parametrize("explicit", [False, True])
async def test_new_path_priority_invalidates_preparation_without_running_versions(
    recipes_env, tmp_path, role, explicit
):
    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    original = env.bindir / role
    previous = original.read_bytes()
    another = tmp_path / "alternate"
    another.mkdir()
    executable = another / role
    executable.write_text("#!/bin/sh\necho v18.0.0\n")
    executable.chmod(0o755)
    path = str(another) + ":" + env.shell["PATH"]
    cfg = None
    if explicit:
        cfg = SimpleNamespace(**{**third_party_subagent_preset("claude_code"), "env": {"PATH": path}})
    else:
        env.shell["PATH"] = path
    before = len(env.queries)
    status = env.service.status("claude_code", configuration=cfg)
    assert status["prepared"] is None
    assert status["reason"] == "runtime_changed"
    assert original.read_bytes() == previous
    assert len(env.queries) == before


@pytest.mark.parametrize("configured", [False, True])
async def test_real_refresh_runtime_selection_requires_the_same_effective_profile(
    recipes_env, tmp_path, monkeypatch, configured
):
    from raven.agent.subagent.backends import env as agent_env
    from raven.agent.subagent.backends.env import managed_agent_bin

    env = recipes_env
    selected = env.shell["PATH"] + ":" + str(managed_agent_bin())
    cfg = SimpleNamespace(**{**third_party_subagent_preset("claude_code"), "env": {"PATH": selected}})
    other = tmp_path / "registry-runtime"
    other.mkdir()
    for role in ("node", "npm", "npx"):
        program = other / role
        program.write_text("#!/bin/sh\nexit 99\n")
        program.chmod(0o755)

    def refresh():
        env.shell["PATH"] = str(other) + ":" + env.shell["PATH"]
        return True

    monkeypatch.setattr(agent_env, "refresh_login_shell_env", refresh)
    await env.service.start("claude_code", configurations=(cfg,) if configured else ())
    await env.service.attempts[env.service._key("claude_code")].task
    status = env.service.status("claude_code", configuration=cfg if configured else None)
    assert status["prepared"] is configured
    assert status["operation"]["state"] == ("succeeded" if configured else "failed")
    if not configured:
        assert status["operation"]["error_code"] == "runtime_changed"


@pytest.mark.parametrize("role", ["node", "npm", "npx"])
async def test_removed_or_replaced_selected_runtime_is_read_only_unknown(recipes_env, role):
    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    executable = env.bindir / role
    before = len(env.queries)
    executable.unlink()
    assert env.service.status("claude_code")["prepared"] is None
    executable.write_text("#!/bin/sh\necho modified fixture runtime\n")
    executable.chmod(0o755)
    assert env.service.status("claude_code")["prepared"] is None
    assert len(env.queries) == before


async def test_official_grok_layout_needs_extracted_outputs_not_a_fake_raw_optional_file(recipes_env):
    from pathlib import Path

    from raven.agent.subagent.installer import _npm_target
    from raven.utils.install_process import target_complete

    env = recipes_env
    await env.service.start("grok")
    status = await _finished(env, "grok")
    assert status["prepared"] is True, status
    target = _npm_target(INSTALL_RECIPES["grok"])
    package = Path(target["manifest"]).parent
    optional = next((package / "node_modules/@xai-official").iterdir())
    assert (optional / "bin/grok.br").is_file()
    assert not (optional / "bin/grok").exists()
    extracted = package / "bin/grok-native"
    extracted.unlink()
    assert not target_complete(target)
    (optional / "bin/grok").write_text("inventing this file must not make the target prepared")
    (optional / "bin/grok").chmod(0o755)
    assert not target_complete(target)
    extracted.symlink_to("grok-native")
    assert not target_complete(target)


@pytest.mark.parametrize("system", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("arch", ["x64", "arm64"])
def test_grok_input_paths_match_the_published_platform_package_lists(system, arch, monkeypatch):
    from raven.utils import install_components

    monkeypatch.setattr(install_components.sys, "platform", system)
    monkeypatch.setattr(install_components.platform, "machine", lambda: arch)
    rows = install_components.native_components("grok", "1.0.112")
    suffix = ".exe" if system == "win32" else ""
    expected = {"name": f"@xai-official/grok-{system}-{arch}", "version": "1.0.112", "files": [f"bin/grok{suffix}.br"]}
    if system == "win32":
        expected["executables"] = ["bin/grok-1.0.112.exe", "bin/grok.exe"]
    assert rows == [expected]


@pytest.mark.parametrize("system,arch", [("linux", "x64"), ("darwin", "arm64"), ("win32", "x64")])
def test_grok_installation_home_never_overrides_the_original_launch_home(tmp_path, monkeypatch, system, arch):
    from raven.agent.subagent import installer

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(installer, "_target_key", lambda _: ("grok", system, arch))
    incoming = {"GROK_HOME": str(tmp_path / "original-user-home")}
    result = installer._install_environment(INSTALL_RECIPES["grok"], incoming, (11, 20, 0))
    prefix = installer.managed_agent_prefix()
    expected = (
        prefix / "node_modules/@xai-official/grok/node_modules/@xai-official/grok-win32-x64"
        if system == "win32"
        else prefix / "grok-runtime"
    )
    assert result["GROK_HOME"] == str(expected)
    assert incoming == {"GROK_HOME": str(tmp_path / "original-user-home")}
    assert result["GROK_INSTALL_COMPLETIONS"] == "0"
    assert not (tmp_path / "original-user-home").exists()
    assert installer.InstallationService().accepted_targets == frozenset()


@pytest.mark.parametrize("missing", ["bin/grok.exe.br", "bin/grok.exe", "bin/grok-1.0.112.exe"])
@pytest.mark.parametrize("damage", ["missing", "empty"])
def test_windows_grok_cannot_borrow_outputs_from_another_platform_package(tmp_path, monkeypatch, missing, damage):
    import json

    from raven.agent.subagent import installer
    from raven.utils import install_components
    from raven.utils.install_process import target_complete

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(installer, "_target_key", lambda _: ("grok", "win32", "x64"))
    monkeypatch.setattr(install_components, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(install_components.platform, "machine", lambda: "x64")
    target = installer._npm_target(INSTALL_RECIPES["grok"])
    _write_target(target)
    runtime = installer._grok_runtime_home()
    assert target_complete(target)
    assert all(str(runtime / "bin") in entry for entry in target["executables"])
    original = (runtime / missing).read_bytes()
    if damage == "missing":
        (runtime / missing).unlink()
    else:
        (runtime / missing).write_bytes(b"")
    other = installer.managed_agent_prefix() / "node_modules/@xai-official/grok-win32-x64"
    (other / "bin").mkdir(parents=True)
    (other / "package.json").write_text(json.dumps({"name": "@xai-official/grok-win32-x64", "version": "1.0.112"}))
    (other / missing).write_bytes(original)
    assert not target_complete(target)
    (runtime / missing).write_bytes(original)
    (runtime / missing).chmod(0o755)
    assert target_complete(target)


@pytest.mark.parametrize("name", ["bin", "config.toml"])
async def test_grok_refuses_redirected_installation_outputs_before_starting_npm(recipes_env, tmp_path, name):
    from raven.agent.subagent.installer import _grok_runtime_home

    env = recipes_env
    home = _grok_runtime_home()
    home.mkdir(parents=True)
    other = tmp_path / "retained-original"
    if name == "bin":
        other.mkdir()
        sentinel = other / "retained.txt"
    else:
        sentinel = other
    sentinel.write_text("retained original content")
    (home / name).symlink_to(other, target_is_directory=name == "bin")
    await env.service.start("grok")
    status = await _finished(env, "grok")
    assert status["prepared"] is None
    assert status["operation"]["error_code"] == "existing_installation"
    assert status["operation"]["retryable"] is False
    assert not env.installs and not env.adapters
    assert sentinel.read_text() == "retained original content"


@pytest.mark.parametrize(
    "scenario",
    [
        "initialize",
        "initialize_meta_version",
        "auth_refusal",
        "old_canonical",
        "wrong_image",
        "wrong_version",
        "initialize_timeout",
        "diagnostic_failure",
        "bootstrap_progress",
        "close_failure",
        "success_close_failure",
    ],
)
async def test_grok_original_launch_proof_requires_the_observed_candidate_and_never_authenticates(
    tmp_path, monkeypatch, scenario
):
    import json
    import subprocess
    from unittest.mock import AsyncMock

    from raven.acp_client.client import AcpClient
    from raven.agent.subagent import installer
    from tests.integration import test_agent_install_real_candidates as acceptance

    package = tmp_path / "main/node_modules/@xai-official/grok-win32-x64"
    (package / "bin").mkdir(parents=True)
    native = package / "bin/grok.exe"
    native.write_bytes(b"inert candidate fixture")
    (package / "package.json").write_text(json.dumps({"name": "@xai-official/grok-win32-x64", "version": "1.0.112"}))
    home = tmp_path / "original-vendor-home"
    home.mkdir()
    config = home / "config.toml"
    config.write_bytes(b"# Retained user fixture\n")
    if scenario == "old_canonical":
        (home / "bin").mkdir()
        (home / "bin/grok.exe").write_bytes(b"retained original fixture")
    other = tmp_path / "grok.exe"
    other.write_bytes(b"another inert owner")
    monkeypatch.setattr(installer, "_grok_runtime_home", lambda: package)
    monkeypatch.setattr(acceptance.shutil, "which", lambda *args, **kwargs: "/fixture/node")
    monkeypatch.setattr(
        acceptance.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            [], 0, json.dumps({"package": str(package / "package.json"), "home": str(home)}), ""
        ),
    )
    response = {"protocolVersion": 1, "agentInfo": {"version": "1.0.113" if scenario == "wrong_version" else "1.0.112"}}
    if scenario == "initialize_meta_version":
        response = {"protocolVersion": 1, "_meta": {"agentVersion": "1.0.112"}}
    secret = "fictional-credential-" + "x" * 24
    client = SimpleNamespace(
        request=AsyncMock(return_value=response),
        close=AsyncMock(),
        stderr_tail=lambda cap: "Authorization: Bearer " + secret,
    )
    if scenario == "auth_refusal":
        client.request.side_effect = RuntimeError("Authentication required")
    if scenario in ("initialize_timeout", "diagnostic_failure", "bootstrap_progress", "close_failure"):
        client.request.side_effect = RuntimeError("initialize timed out after 30s")
    if scenario in ("close_failure", "success_close_failure"):
        client.close.side_effect = RuntimeError("client cleanup unavailable")
    if scenario == "bootstrap_progress":
        (home / "bin").mkdir()
        for index in range(20):
            (home / "bin" / f"grok-{index}.tmp.123").write_bytes(b"inert")
    launch = AsyncMock(return_value=client)
    monkeypatch.setattr(AcpClient, "launch", launch)

    def images(client):
        assert client.close.await_count == 0
        if scenario == "diagnostic_failure":
            raise ValueError("owned image observation unavailable")
        return [{"pid": 123, "path": str(other if scenario == "wrong_image" else native)}]

    monkeypatch.setattr(acceptance, "windows_process_images", images)
    cfg = SimpleNamespace(name="Grok", command="grok agent stdio")
    proof = {"passed": False, "sent_methods": []}
    call = acceptance._initialize_original_windows_grok(cfg, {"PATH": "/fixture"}, tmp_path / "workspace", proof)
    if scenario in ("initialize", "initialize_meta_version"):
        await call
        assert proof["passed"] is True
    else:
        with pytest.raises(
            (AssertionError, RuntimeError),
            match="initialize timed out after 30s" if scenario == "close_failure" else None,
        ):
            await call
        assert proof["passed"] is False
    if scenario == "old_canonical":
        launch.assert_not_awaited()
        assert (home / "bin/grok.exe").read_bytes() == b"retained original fixture"
    else:
        assert proof["sent_methods"] == ["initialize"]
        assert [args.args[0] for args in client.request.await_args_list] == ["initialize"]
        client.close.assert_awaited_once()
        assert launch.await_args.kwargs["command"] == cfg.command
        assert client.request.await_args.kwargs["timeout"] == 30
        assert proof["command"] == cfg.command
    if scenario in ("initialize_timeout", "diagnostic_failure", "bootstrap_progress", "close_failure"):
        assert "failure" in proof
        assert proof["failure"]["elapsed_ms"] >= 0
        assert secret not in proof["failure"]["stderr_tail"]
        assert "[redacted]" in proof["failure"]["stderr_tail"]
        if scenario == "bootstrap_progress":
            assert len(proof["failure"]["bootstrap_files"]) == 16
            assert all(item["bytes"] == 5 for item in proof["failure"]["bootstrap_files"])
            assert all(isinstance(item["mtime_ns"], int) for item in proof["failure"]["bootstrap_files"])
        else:
            assert proof["failure"]["bootstrap_files"] == []
        assert proof["bootstrap_home"] == str(home)
        if scenario == "diagnostic_failure":
            assert proof["failure"]["images_error"] == "owned image observation unavailable"
        else:
            assert proof["failure"]["images"][0]["path"] == str(native)
    if scenario in ("close_failure", "success_close_failure"):
        assert proof["close_error"] == "client cleanup unavailable"
        assert proof.get("client_closed") is not True
    elif scenario != "old_canonical":
        assert proof["client_closed"] is True
    assert config.read_bytes() == b"# Retained user fixture\n"


@pytest.mark.parametrize("scenario", ["owned", "oversized", "unavailable"])
def test_grok_failure_script_observation_is_bounded_and_redacted(tmp_path, scenario):
    import hashlib
    import time

    from tests.integration import test_agent_install_real_candidates as acceptance

    home = tmp_path / "raven"
    script = home / "tools/npm/grok.cmd"
    script.parent.mkdir(parents=True)
    secret = "fictional-observer-credential-" + "x" * 24
    body = ("@echo off\nset token=" + secret).encode() if scenario != "oversized" else b"x" * 8193
    script.write_bytes(body)
    result = acceptance._grok_failure_observation(
        None,
        tmp_path / "profile/bin/grok.exe",
        time.monotonic(),
        {} if scenario == "unavailable" else {"RAVEN_HOME": str(home)},
    )
    if scenario == "owned":
        assert result["entry_script"]["sha256"] == hashlib.sha256(body).hexdigest()
        assert secret not in result["entry_script"]["text"]
        assert "[redacted]" in result["entry_script"]["text"]
    elif scenario == "oversized":
        assert "size budget" in result["entry_script_error"]
        assert "entry_script" not in result
    else:
        assert result["entry_script"] == {"available": False}


@pytest.mark.parametrize(
    "scenario",
    ["initialized", "timeout", "hash_mismatch", "open_original", "close_failure", "wrong_version", "wrong_image"],
)
async def test_grok_native_control_keeps_the_candidate_arguments_and_never_approves_the_original(
    tmp_path, monkeypatch, scenario
):
    import hashlib
    from unittest.mock import AsyncMock

    from raven.acp_client.client import AcpClient
    from tests.integration import test_agent_install_real_candidates as acceptance

    profile = tmp_path / "profile"
    canonical = profile / ".grok/bin/grok.exe"
    canonical.parent.mkdir(parents=True)
    canonical.write_bytes(b"inert native candidate")
    digest = hashlib.sha256(canonical.read_bytes()).hexdigest()
    other = tmp_path / "other/grok.exe"
    other.parent.mkdir()
    other.write_bytes(b"other inert owner")
    env = {"PATH": "/fixture", "USERPROFILE": str(profile)}
    proof = {
        "passed": False,
        "client_closed": scenario != "open_original",
        "bootstrap_home": str(canonical.parent.parent),
        "package_version": "1.0.112",
        "native_sha256": "0" * 64 if scenario == "hash_mismatch" else digest,
    }
    response = {
        "protocolVersion": 1,
        "_meta": {"agentVersion": "1.0.113" if scenario == "wrong_version" else "1.0.112"},
    }
    client = SimpleNamespace(
        request=AsyncMock(return_value=response), close=AsyncMock(), stderr_tail=lambda cap: "controlled diagnostic"
    )
    if scenario == "timeout":
        client.request.side_effect = RuntimeError("initialize control timeout")
    if scenario == "close_failure":
        client.close.side_effect = RuntimeError("control cleanup unavailable")
    launch = AsyncMock(return_value=client)
    monkeypatch.setattr(AcpClient, "launch", launch)
    monkeypatch.setattr(
        acceptance,
        "windows_process_images",
        lambda client: [{"pid": 1, "path": str(other if scenario == "wrong_image" else canonical)}],
    )
    cfg = SimpleNamespace(name="Grok", command="grok agent stdio")
    control = await acceptance._grok_direct_native_control(cfg, env, tmp_path, proof)
    assert control["kind"] == "warm_direct_native" and control["warm_state"] is True
    assert proof["passed"] is False
    assert "GROK_MANAGED_BY_NPM" not in env
    if scenario in ("hash_mismatch", "open_original"):
        assert control["outcome"] == "not_run"
        launch.assert_not_awaited()
        return
    assert launch.await_args.kwargs["command"] == [str(canonical), "agent", "stdio"]
    assert launch.await_args.kwargs["env"] == {**env, "GROK_MANAGED_BY_NPM": "1"}
    assert control["sent_methods"] == ["initialize"]
    assert client.request.await_args.kwargs["timeout"] == 30
    client.close.assert_awaited_once()
    if scenario == "initialized":
        assert control["outcome"] == "initialized"
        assert control["observed_sha256"] == control["native_image_sha256"] == digest
        assert control["native_image"] == str(canonical)
    else:
        assert control["outcome"] == "failed"


@pytest.mark.parametrize("diagnostic,original_passes", [(False, False), (True, False), (True, True)])
async def test_grok_control_stays_diagnostic_and_preserves_the_original_error(monkeypatch, diagnostic, original_passes):
    from unittest.mock import AsyncMock

    from tests.integration import test_agent_install_real_candidates as acceptance

    error = RuntimeError("original initialize timed out")
    proof = {"passed": False}

    async def original(*args):
        proof["client_closed"] = True
        if not original_passes:
            raise error
        proof["passed"] = True

    control = AsyncMock(return_value={"outcome": "initialized", "warm_state": True})
    monkeypatch.setattr(acceptance, "_initialize_original_windows_grok", original)
    monkeypatch.setattr(acceptance, "_grok_direct_native_control", control)
    if original_passes:
        await acceptance._observe_windows_grok(None, {}, None, proof, diagnostic=diagnostic)
    else:
        with pytest.raises(RuntimeError) as failure:
            await acceptance._observe_windows_grok(None, {}, None, proof, diagnostic=diagnostic)
        assert failure.value is error
        assert proof["passed"] is False
    if diagnostic and not original_passes:
        control.assert_awaited_once()
        assert proof["direct_native_control"]["outcome"] == "initialized"
    else:
        control.assert_not_awaited()


@pytest.mark.parametrize("cancelled", [False, True])
async def test_grok_unexpected_control_error_cannot_mask_original_but_cancellation_propagates(monkeypatch, cancelled):
    import asyncio
    from unittest.mock import AsyncMock

    from tests.integration import test_agent_install_real_candidates as acceptance

    original_error = RuntimeError("original initialize timeout")
    secret = "fictional-control-credential-" + "x" * 24
    control_error = asyncio.CancelledError() if cancelled else ValueError("token=" + secret)
    monkeypatch.setattr(acceptance, "_initialize_original_windows_grok", AsyncMock(side_effect=original_error))
    monkeypatch.setattr(acceptance, "_grok_direct_native_control", AsyncMock(side_effect=control_error))
    proof = {"passed": False, "client_closed": True}
    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            await acceptance._observe_windows_grok(None, {}, None, proof, diagnostic=True)
        assert "direct_native_control" not in proof
    else:
        with pytest.raises(RuntimeError) as failure:
            await acceptance._observe_windows_grok(None, {}, None, proof, diagnostic=True)
        assert failure.value is original_error
        assert proof["direct_native_control"]["outcome"] == "failed"
        assert secret not in proof["direct_native_control"]["reason"]
        assert "[redacted]" in proof["direct_native_control"]["reason"]
    assert proof["passed"] is False


@pytest.mark.parametrize(
    "response,version",
    [
        ({"_meta": {"agentVersion": "1.0.112"}}, "1.0.112"),
        ({"agentInfo": {"version": "1.0.113"}, "_meta": {"agentVersion": "1.0.112"}}, "1.0.113"),
        ({"agentInfo": None, "_meta": None}, ""),
    ],
)
def test_grok_version_uses_actual_metadata_without_hiding_a_conflicting_identity(response, version):
    from tests.integration.test_agent_install_real_candidates import _reported_agent_version

    assert _reported_agent_version(response) == version


@pytest.mark.parametrize("scenario", ["initialize", "wrong_image", "wrong_version", "wrong_digest", "auth_refusal"])
async def test_windows_raw_original_launch_requires_the_owned_pinned_image_and_only_initialize(
    tmp_path, monkeypatch, scenario
):
    import hashlib
    from unittest.mock import AsyncMock

    from raven.acp_client.client import AcpClient
    from tests.integration import test_agent_install_real_candidates as acceptance

    expected = tmp_path / "owned/agy.exe"
    expected.parent.mkdir()
    expected.write_bytes(b"inert raw native fixture")
    other = tmp_path / "other/agy.exe"
    other.parent.mkdir()
    other.write_bytes(expected.read_bytes())
    digest = hashlib.sha512(expected.read_bytes()).hexdigest()
    target = {
        "executable": str(expected),
        "native": {
            "algorithm": "sha512",
            "digest": "0" * 128 if scenario == "wrong_digest" else digest,
            "version": "1.6.1",
        },
    }
    response = {"protocolVersion": 1, "agentInfo": {"version": "1.6.2" if scenario == "wrong_version" else "1.6.1"}}
    client = SimpleNamespace(request=AsyncMock(return_value=response), close=AsyncMock())
    if scenario == "auth_refusal":
        client.request.side_effect = RuntimeError("Authentication required")
    launch = AsyncMock(return_value=client)
    monkeypatch.setattr(AcpClient, "launch", launch)
    monkeypatch.setattr(
        acceptance,
        "windows_process_images",
        lambda _: [{"pid": 123, "path": str(other if scenario == "wrong_image" else expected)}],
    )
    cfg = SimpleNamespace(**third_party_subagent_preset("antigravity"))
    proof = {"passed": False, "sent_methods": []}
    call = acceptance._initialize_original_windows_native(cfg, {}, tmp_path / "workspace", target, proof)
    if scenario == "initialize":
        await call
        assert proof["passed"] is True
    else:
        with pytest.raises((AssertionError, RuntimeError)):
            await call
        assert proof["passed"] is False
    assert [args.args[0] for args in client.request.await_args_list] == ["initialize"]
    assert launch.await_args.kwargs["command"] == cfg.command
    client.close.assert_awaited_once()


async def test_runtime_file_replacement_is_detected_even_with_preserved_size_and_timestamp(recipes_env):
    import os

    env = recipes_env
    await env.service.start("claude_code")
    assert (await _finished(env, "claude_code"))["prepared"] is True
    program = env.bindir / "node"
    previous = program.stat()
    replacement = env.bindir / "replacement-node"
    replacement.write_bytes(program.read_bytes())
    replacement.chmod(0o755)
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(program)
    before = len(env.queries)
    assert env.service.status("claude_code")["prepared"] is None
    assert len(env.queries) == before


@pytest.mark.parametrize("preset", ["kiro", "hermes"])
async def test_windows_package_uses_private_bin_without_creating_unowned_tree(tmp_path, monkeypatch, preset):
    from unittest.mock import AsyncMock

    from raven.agent.subagent import installer
    from raven.agent.subagent.native_assets import native_asset

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(
        installer,
        "os",
        SimpleNamespace(name="nt", W_OK=os.W_OK, X_OK=os.X_OK, path=os.path, access=os.access, pathsep=";"),
    )
    pin = native_asset(preset, "win32", "x64", "")
    monkeypatch.setattr(installer, "_native_candidate", lambda _: pin)
    monkeypatch.setattr(installer, "login_shell_env", lambda: {"PATH": str(tmp_path / "external")})
    service = installer.InstallationService()
    execute = AsyncMock(side_effect=ValueError("worker reached"))
    monkeypatch.setattr(service, "_execute", execute)
    with pytest.raises(ValueError, match="worker reached"):
        await service._install_native(INSTALL_RECIPES[preset], installer._Attempt({}), [])
    _, _, env, target, resource, _ = execute.await_args.args
    root = tmp_path / "tools/native" / preset
    assert resource == root / ".installation.lock"
    assert target["executable"] == str(root / "current" / pin.entry)
    assert env["PATH"].endswith(str(root / "current/bin"))
    assert not (root / "current").exists()


@pytest.mark.parametrize("case", ["no_close", "wrong_base", "outside", "changed", "response"])
def test_windows_grok_comparison_requires_closed_client_and_same_native_bytes(tmp_path, monkeypatch, case):
    import hashlib
    import subprocess

    from tests.integration import test_agent_install_real_candidates as acceptance

    home = tmp_path / "profile/.grok"
    (home / "bin").mkdir(parents=True)
    (home / "bin/grok.exe").write_bytes(b"candidate")
    env = {"USERPROFILE": str(tmp_path / ("other" if case == "outside" else "profile"))}
    sha = "a" * 40
    proof = {
        "client_closed": case != "no_close",
        "bootstrap_home": str(home),
        "native_sha256": hashlib.sha256(b"other" if case == "changed" else b"candidate").hexdigest(),
    }
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "git":
            return SimpleNamespace(stdout="b" * 40 if case == "wrong_base" else sha)
        assert argv[1:3] == ["-I", "-c"] and kwargs["env"] == env
        assert kwargs["stdin"] == subprocess.DEVNULL
        compile(argv[3], "<comparison>", "exec")
        return SimpleNamespace(stdout='{"outcome":"responded","protocol":1}')

    monkeypatch.setattr(acceptance.subprocess, "run", fake_run)
    result = acceptance._grok_base_control(tmp_path, sha, env, tmp_path, proof)
    assert result["outcome"] == ("responded" if case == "response" else "not_run")
    assert (len(calls) == 2) == (case == "response")


@pytest.mark.parametrize(
    "system,arch,libc,count",
    [
        ("linux", "x64", "2.39", 16),
        ("linux", "arm64", "2.39", 16),
        ("darwin", "arm64", "", 16),
        ("win32", "x64", "", 15),
        ("linux", "x64", "2.38", 0),
        ("linux", "arm64", "2.40", 0),
        ("win32", "arm64", "", 0),
        ("darwin", "x64", "", 0),
    ],
)
def test_production_installation_targets_follow_the_measured_matrix(monkeypatch, tmp_path, system, arch, libc, count):
    from raven.agent.subagent import installer
    from raven.utils import install_components

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(installer, "_target_key", lambda key: (key, system, arch))
    monkeypatch.setattr(install_components, "platform_libc", lambda: ("glibc", libc))
    monkeypatch.setattr(installer.platform, "mac_ver", lambda: ("15.0", "", ""))
    monkeypatch.setattr(installer, "captured_login_env", lambda: {"npm_config_cache": str(tmp_path / "cache")})
    allowed = {key for key in INSTALL_RECIPES if installer.INSTALLATIONS.status(key)["availability"] == "auto"}
    assert len(allowed) == count
    if count:
        assert allowed == set(INSTALL_RECIPES) - ({"kiro"} if system == "win32" else set())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("preset", ["claude_code", "codex", "pi"])
async def test_default_adapter_cache_is_proven_at_install_and_rechecked_after_refresh(recipes_env, monkeypatch, preset):
    from raven.acp_client import npx_fetch

    env = recipes_env
    env.shell.pop("npm_config_cache")
    cache = env.home.parent / ".npm"
    calls = []

    def lookup(settings, cwd):
        calls.append(cwd)
        return cache

    monkeypatch.setattr(npx_fetch, "_ask_npm_for_its_cache", lookup)
    assert env.service.status(preset)["availability"] == "auto"
    assert not calls
    assert (await env.service.start(preset))["started"]
    assert (await _finished(env, preset))["prepared"] is True
    assert len(calls) == 2
    assert env.service.attempts[env.service._key(preset)].cache_root == cache
    assert "npm_config_cache" not in env.shell
    (env.home / ".npmrc").write_text("cache=./local")
    assert env.service.status(preset)["prepared"] is None
    assert len(calls) == 2


@pytest.mark.parametrize("answer", [None, "relative", "other"])
async def test_unproven_npm_default_cache_cannot_start_a_writer(recipes_env, monkeypatch, answer):
    from pathlib import Path

    from raven.acp_client import npx_fetch

    env = recipes_env
    env.shell.pop("npm_config_cache")
    monkeypatch.setattr(
        npx_fetch,
        "_ask_npm_for_its_cache",
        lambda *_: None if not answer else Path("relative") if answer == "relative" else env.home / "custom",
    )
    await env.service.start("pi")
    assert (await _finished(env, "pi"))["operation"]["error_code"] == "cache_identity_unproven"
    assert not env.installs and not env.adapters


@pytest.mark.parametrize(
    "system,overrides,expected",
    [
        ("win32", {}, 60000),
        ("linux", {}, 30000),
        ("win32", {"readyTimeoutMs": 30000}, 30000),
        ("win32", {"ready_timeout_ms": 42000}, 42000),
        ("win32", {"machine": "other"}, 30000),
        ("win32", {"command": "custom"}, 30000),
    ],
)
def test_windows_grok_bootstrap_preserves_explicit_and_remote_budgets(monkeypatch, system, overrides, expected):
    from raven.config import schema

    monkeypatch.setattr(schema, "sys", SimpleNamespace(platform=system))
    cfg = schema.ThirdPartyAcpSubagentConfig.model_validate(
        {"name": "Grok Build", "preset": "grok", "kind": "acp", "command": "grok agent stdio", **overrides}
    )
    assert cfg.ready_timeout_ms == expected


def test_updating_a_pin_does_not_inherit_the_old_release_targets(monkeypatch):
    from dataclasses import replace

    from raven.agent.subagent import installer

    recipes = dict(INSTALL_RECIPES)
    recipes["qwen_code"] = replace(recipes["qwen_code"], candidate_version="99.0.0")
    recipes["pi"] = replace(recipes["pi"], adapter="pi-acp@9.0.0")
    monkeypatch.setattr(installer, "INSTALL_RECIPES", recipes)
    assert {key[0] for key in installer._release_targets()} == set(recipes) - {"qwen_code", "pi"}


@pytest.mark.parametrize("setting", ["npm_config_userconfig", "NPM_CONFIG_GLOBALCONFIG"])
def test_status_detects_cache_overrides_without_spawning_npm(recipes_env, setting, tmp_path):
    env = recipes_env
    env.shell.pop("npm_config_cache")
    config = tmp_path / "override.npmrc"
    env.shell[setting] = str(config)
    config.write_text("registry=https://example.invalid/\n")
    assert env.service.status("codex")["availability"] == "auto"
    config.write_text("  Cache = ./workspace\n")
    assert env.service.status("codex")["reason"] == "cache_identity_unproven"
    config.write_bytes(b"#" * 65537)
    assert env.service.status("codex")["availability"] == "blocked"
    env.shell[setting] = "relative"
    assert env.service.status("codex")["availability"] == "blocked"
    assert env.queries == []


async def test_default_cache_drift_after_refresh_does_not_claim_prepared(recipes_env, monkeypatch):
    from raven.acp_client import npx_fetch

    env = recipes_env
    env.shell.pop("npm_config_cache")
    answers = iter([env.home.parent / ".npm", env.home / "changed"])
    monkeypatch.setattr(npx_fetch, "_ask_npm_for_its_cache", lambda *_: next(answers))
    assert (await env.service.start("codex"))["started"]
    status = await _finished(env, "codex")
    assert status["prepared"] is False
    assert status["operation"]["error_code"] == "cache_identity_unproven"
