"""Describe installation-owned adapter targets without changing ordinary Connect preparation."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from raven.acp_client import npx_fetch
from raven.acp_client.npx_fetch import cache_key
from raven.utils.install_process import resource_busy, target_complete


def cache_status(command: str | Sequence[str], *, env: Mapping[str, str] | None, cwd: str | None) -> dict:
    from raven.utils.commands import command_argv

    argv = command_argv(command) if isinstance(command, str) else list(command)
    spec = npx_fetch.fetchable_package(argv)
    root = npx_fetch._npm_cache_root(npx_fetch._fetch_env(env), cwd) if spec else None
    entry = root / "_npx" / cache_key(spec) if root is not None and spec else None
    target = npx_target(entry, spec) if entry is not None and spec else None
    busy = resource_busy(resource_for(root, spec)) if entry else False
    return {
        "entry": entry,
        "target": target,
        "complete": bool(target and target_complete(target) and not busy),
        "running": busy,
    }


def npx_target(entry: Path, spec: str) -> dict:
    from raven.utils.install_components import adapter_components

    name, separator, version = spec.rpartition("@")
    if not separator or not name:
        name, version = spec, ""
    exact = version if re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?", version) else None
    target = {
        "manifest": str(entry / "node_modules" / name / "package.json"),
        "name": name,
        "version": exact,
        "require_bins": True,
        "entry_manifest": str(entry / "package.json"),
        "pending_file": str(entry.parents[1] / "_raven_locks" / f"{cache_key(spec)}.pending"),
        "resource": str(resource_for(entry.parents[1], spec)),
    }
    components = adapter_components(spec)
    if components or spec == "pi-acp@0.0.36":
        target.update(components=components, boundary=str(entry), repair_tree=str(entry / "node_modules"))
    return target


def resource_for(root: Path, spec: str) -> Path:
    return root / "_raven_locks" / f"{cache_key(spec)}.lock"


def mirror_target(prefix: Path, manifest: dict) -> dict:
    from raven.utils.install_components import adapter_components

    components = {name: adapter_components(f"{name}@{version}") for name, version in manifest["dependencies"].items()}
    target = {
        "manifest": str(prefix / "package.json"),
        "project": manifest,
        "packages": [str(prefix / "node_modules" / name / "package.json") for name in manifest["dependencies"]],
        "pending_file": str(prefix / ".download.pending"),
        "resource": str(prefix / ".lock"),
    }
    if any(components.values()) or manifest["dependencies"].get("pi-acp") == "0.0.36":
        target.update(package_components=components, boundary=str(prefix), repair_tree=str(prefix / "node_modules"))
    return target
