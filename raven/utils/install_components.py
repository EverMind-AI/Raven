"""Check adapter runtime components without starting an Agent or trusting only its wrapper."""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
from functools import lru_cache
from pathlib import Path
from typing import Any


@lru_cache(maxsize=4)
def _musl_version(loader: str) -> str:
    try:
        result = subprocess.run(
            [loader], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2, check=False
        )
        match = re.search(r"Version ([0-9]+(?:\.[0-9]+)+)", result.stdout + result.stderr)
        return match.group(1) if match else ""
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def platform_libc() -> tuple[str, str]:
    """Identify the loaded Linux C runtime rather than assuming an empty probe means glibc."""
    if sys.platform != "linux":
        return "", ""
    name, version = platform.libc_ver()
    if name == "glibc" or (name == "musl" and version):
        return name, version
    try:
        value = os.confstr("CS_GNU_LIBC_VERSION")
        if value and value.startswith("glibc "):
            return "glibc", value.split()[-1]
    except (OSError, ValueError, AttributeError):
        pass
    tags = " ".join(str(sysconfig.get_config_var(key) or "") for key in ("MULTIARCH", "HOST_GNU_TYPE"))
    try:
        with open("/proc/self/maps", encoding="utf-8") as stream:
            maps = stream.read(1024 * 1024)
    except OSError:
        maps = ""
    loaders = [line.split()[-1] for line in maps.splitlines() if "/ld-musl-" in line or "/libc.musl-" in line]
    if name == "musl" or "musl" in tags or loaders:
        loader = next(
            (
                path
                for path in loaders
                if Path(path).is_absolute() and Path(path).parent in (Path("/lib"), Path("/usr/lib"))
            ),
            None,
        )
        return "musl", _musl_version(loader) if loader else ""
    raise ValueError("platform_unverified: the active Linux C runtime could not be identified")


def adapter_components(spec: str) -> list[dict[str, Any]]:
    """Reviewed runtime artifacts for the exact adapters Raven currently launches."""
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine())
    system = sys.platform
    suffix = ".exe" if system == "win32" else ""
    if spec == "@agentclientprotocol/claude-agent-acp@0.117.1":
        libc = "-musl" if system == "linux" and platform_libc()[0] == "musl" else ""
        return [
            {
                "name": "@anthropic-ai/claude-agent-sdk",
                "version": "0.3.341",
                "files": ["sdk.mjs", "manifest.json"],
                "components": [
                    {
                        "name": f"@anthropic-ai/claude-agent-sdk-{system}-{arch}{libc}",
                        "version": "0.3.341",
                        "executables": [f"claude{suffix}"],
                    }
                ],
            }
        ]
    if spec == "@agentclientprotocol/codex-acp@2.14.1":
        triple = {"linux": "unknown-linux-musl", "darwin": "apple-darwin", "win32": "pc-windows-msvc"}.get(system)
        cpu = {"x64": "x86_64", "arm64": "aarch64"}.get(arch)
        return [
            {
                "name": "@openai/codex",
                "version": "^0.177.3",
                "files": ["bin/codex.js"],
                "components": [
                    {
                        "name": f"@openai/codex-{system}-{arch}",
                        "identity": "@openai/codex",
                        "version": f"{{parent}}-{system}-{arch}",
                        "executables": [f"vendor/{cpu}-{triple}/bin/codex{suffix}"],
                    }
                ],
            }
        ]
    return []


def _matches_version(actual: Any, expected: str, parent_version: str | None = None) -> bool:
    if not isinstance(actual, str):
        return False
    if "{parent}" in expected:
        return parent_version is not None and actual == expected.replace("{parent}", parent_version)
    caret = re.fullmatch(r"\^0\.(\d+)\.(\d+)", expected)
    if caret:
        selected = re.fullmatch(r"0\.(\d+)\.(\d+)", actual)
        return bool(selected and selected[1] == caret[1] and int(selected[2]) >= int(caret[2]))
    return actual == expected


def components_complete(
    owner: Path, components: list[dict[str, Any]], boundary: Path, parent_version: str | None = None
) -> bool:
    """Resolve nested dependencies as Node does, bounded to this installation tree."""
    try:
        boundary = boundary.resolve()
        for component in components:
            name = component["name"]
            if not isinstance(name, str) or ".." in name or name.startswith("/"):
                return False
            dependency = None
            for parent in (owner, *owner.parents):
                if not parent.resolve().is_relative_to(boundary):
                    break
                candidate = parent / "node_modules" / name
                if (candidate / "package.json").is_file():
                    dependency = candidate.resolve()
                    break
            if dependency is None or not dependency.is_relative_to(boundary):
                return False
            metadata = json.loads((dependency / "package.json").read_text(encoding="utf-8"))
            if metadata.get("name") != component.get("identity", name) or not _matches_version(
                metadata.get("version"), component["version"], parent_version
            ):
                return False
            for kind in ("files", "executables"):
                for relative in component.get(kind, []):
                    path = dependency / relative
                    if not path.resolve().is_relative_to(dependency) or not path.is_file() or not path.stat().st_size:
                        return False
                    if kind == "executables" and os.name != "nt" and not os.access(path, os.X_OK):
                        return False
            if not components_complete(dependency, component.get("components", []), boundary, metadata.get("version")):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return False


def component_version_conflict(
    owner: Path, components: list[dict[str, Any]], boundary: Path, parent_version: str | None = None
) -> bool:
    """Distinguish a different installed runtime from missing files that installation may repair."""
    try:
        for component in components:
            dependency = next(
                (
                    parent / "node_modules" / component["name"]
                    for parent in (owner, *owner.parents)
                    if parent.resolve().is_relative_to(boundary.resolve())
                    and (parent / "node_modules" / component["name"] / "package.json").is_file()
                ),
                None,
            )
            if dependency is None:
                continue
            if not dependency.resolve().is_relative_to(boundary.resolve()):
                return True
            metadata = json.loads((dependency / "package.json").read_text(encoding="utf-8"))
            if metadata.get("name") != component.get("identity", component["name"]) or not _matches_version(
                metadata.get("version"), component["version"], parent_version
            ):
                return True
            if component_version_conflict(
                dependency, component.get("components", []), boundary, metadata.get("version")
            ):
                return True
        return False
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return True


def files_complete(root: Path, files: list[str], *, executable: bool = False, boundary: Path | None = None) -> bool:
    """Require nonempty artifacts inside their owning package directory."""
    try:
        for relative in files:
            path = root / relative
            if (
                not path.resolve().is_relative_to((boundary or root).resolve())
                or not path.is_file()
                or not path.stat().st_size
            ):
                return False
            if executable and os.name != "nt" and not os.access(path, os.X_OK):
                return False
        return True
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def native_components(preset: str, version: str) -> list[dict[str, Any]]:
    """Prebuilt runtime packages required by the selected direct npm entry."""
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine())
    system = sys.platform
    suffix = ".exe" if system == "win32" else ""
    if preset == "github_copilot":
        target = "linuxmusl" if system == "linux" and platform_libc()[0] == "musl" else system
        return [{"name": f"@github/copilot-{target}-{arch}", "version": version, "executables": [f"copilot{suffix}"]}]
    if preset == "grok":
        result = {"name": f"@xai-official/grok-{system}-{arch}", "version": version, "files": [f"bin/grok{suffix}.br"]}
        if system == "win32":
            result["executables"] = [f"bin/grok-{version}.exe", "bin/grok.exe"]
        return [result]
    if preset == "qoder":
        target = "linuxmusl" if system == "linux" and platform_libc()[0] == "musl" else system
        return [
            {
                "name": "koffi",
                "version": "3.5.0",
                "components": [
                    {
                        "name": f"@koromix/koffi-{system}-{arch}",
                        "version": "3.5.0",
                        "files": ["index.js", f"{'musl' if target == 'linuxmusl' else system}_{arch}/koffi.node"],
                    }
                ],
            },
            {
                "name": "sharp",
                "version": "0.35.5",
                "components": [
                    {
                        "name": f"@img/sharp-{target}-{arch}",
                        "version": "0.35.5",
                        "files": [f"lib/sharp-{target}-{arch}-0.35.5.node"],
                    }
                ],
            },
        ]
    return []


__all__ = ["adapter_components", "components_complete", "files_complete", "native_components"]
