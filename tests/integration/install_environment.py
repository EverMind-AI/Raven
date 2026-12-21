"""Build private, credential-free environments for opt-in real installation acceptance."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import certifi

from raven.agent.subagent.backends import env as backend_env

SOURCE_FILES = (
    "raven/acp_client/client.py",
    "raven/acp_client/npx_fetch.py",
    "raven/acp_client/windows.py",
    "raven/agent/subagent/installer.py",
    "raven/agent/subagent/native_assets.py",
    "raven/agent/subagent/adapter_install.py",
    "raven/agent/subagent/backends/env.py",
    "raven/agent/subagent/presets.py",
    "raven/agent/subagent/probe.py",
    "raven/utils/mirrors.py",
    "raven/utils/install_components.py",
    "raven/utils/install_process.py",
    "raven/utils/native_install.py",
    "raven/utils/windows_job.py",
    "tests/integration/install_environment.py",
    "tests/integration/test_agent_install_real_adapters.py",
    "tests/integration/test_agent_install_real_candidates.py",
    ".github/workflows/agent-install-acceptance.yml",
)
NATIVE_RUNNERS = {
    "ubuntu-24.04": ("linux", "x64"),
    "ubuntu-24.04-arm": ("linux", "arm64"),
    "macos-15": ("darwin", "arm64"),
    "windows-2025": ("win32", "x64"),
}


def source_snapshot() -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    return {
        name: hashlib.sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for name in SOURCE_FILES
    }


def configuration_snapshot(env: dict[str, str]) -> dict[str, str | None]:
    paths = {
        "raven": Path(env["RAVEN_HOME"]) / "config.json",
        "npm_user": Path(env["npm_config_userconfig"]),
        "npm_global": Path(env["npm_config_globalconfig"]),
    }
    return {
        key: hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None for key, path in paths.items()
    }


def matches_native_profile(identity: dict, runner: str | None) -> bool:
    if not identity.get("python_platform") or not identity.get("arch") or (runner and runner not in NATIVE_RUNNERS):
        return False
    node = identity.get("node") or {}
    if not isinstance(node, dict):
        return False
    expected = NATIVE_RUNNERS.get(runner, (identity.get("python_platform"), identity.get("arch")))
    return (
        (identity.get("python_platform"), identity.get("arch")) == expected
        and (node.get("platform"), node.get("arch")) == expected
        and (not runner or (identity.get("python") == "3.12.13" and node.get("version") == "v26.13.1"))
    )


def isolated_environment(root: Path, monkeypatch) -> tuple[dict[str, str], dict[str, str]]:
    inherited = dict(os.environ)
    env = {
        key: value
        for key, value in inherited.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG"}
        or key.lower() in {"https_proxy", "http_proxy", "all_proxy", "no_proxy", "ssl_cert_file", "ssl_cert_dir"}
    }
    env = {key: value for key, value in env.items() if not (key.lower().endswith("_proxy") and "@" in value)}
    paths = [str(Path(sys.executable).parent)]
    for name in ("node", "npm", "npx", "git", "bash"):
        if program := shutil.which(name, path=inherited.get("PATH")):
            paths.append(str(Path(program).parent))
    if os.name == "nt":
        system = Path(inherited["SYSTEMROOT"])
        paths.extend((str(system / "System32"), str(system), str(system / "System32/WindowsPowerShell/v1.0")))
    else:
        paths.extend(("/usr/sbin", "/usr/bin", "/sbin", "/bin"))
    env["PATH"] = os.pathsep.join(dict.fromkeys(paths))
    env.setdefault("SSL_CERT_FILE", certifi.where())
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        directory = root / key.lower()
        directory.mkdir()
        env[key] = str(directory)
    for key in ("RAVEN_HOME", "TMP", "TEMP", "TMPDIR"):
        directory = root / key.lower()
        directory.mkdir(exist_ok=True)
        env[key] = str(directory)
    for key in ("npm_config_userconfig", "npm_config_globalconfig"):
        file = root / key
        file.touch()
        env[key] = str(file)
    env.update(
        npm_config_cache=str(root / "npm-cache"),
        npm_config_registry="https://registry.npmjs.org/",
        npm_config_ignore_scripts="true",
        npm_config_audit="false",
        npm_config_fund="false",
        npm_config_update_notifier="false",
        RAVEN_NO_MIRROR="1",
        CI="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
    )
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(backend_env, "_LOGIN_ENV", env)
    monkeypatch.setattr(backend_env, "_LOGIN_ENV_FAILED", False)
    context = {
        key: inherited[key]
        for key in (
            "GITHUB_SHA",
            "RAVEN_INSTALL_EVIDENCE_DIR",
            "RAVEN_INSTALL_ROOT",
            "GITHUB_STEP_SUMMARY",
            "RAVEN_ACCEPT_PRESET",
            "RAVEN_ACCEPT_RUNNER",
            "RAVEN_ACCEPT_SOURCE_SHA",
            "ImageOS",
            "ImageVersion",
            "GITHUB_RUN_ID",
            "GITHUB_RUN_ATTEMPT",
        )
        if key in inherited
    }
    return env, context


def native_host_identity(env: dict[str, str], runner: str | None) -> dict:
    node = shutil.which("node", path=env["PATH"])
    if not node:
        raise ValueError("The acceptance host has no Node.js")
    reply = subprocess.run(
        [
            node,
            "-p",
            "JSON.stringify({platform:process.platform,arch:process.arch,version:process.version,abi:process.versions.modules})",
        ],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    found = json.loads(reply.stdout)
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    administrator = None
    if os.name == "nt":
        import ctypes

        administrator = bool(ctypes.windll.shell32.IsUserAnAdmin())
    identity = {
        "system": platform.system(),
        "machine": platform.machine(),
        "python_platform": sys.platform,
        "arch": arch,
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "node": found,
        "uid": getattr(os, "geteuid", lambda: None)(),
        "administrator": administrator,
    }
    if not matches_native_profile(identity, runner):
        raise ValueError("The acceptance host does not match the selected native runtime profile")
    return identity
