"""Local installation candidates, guarded execution and independent preparation state."""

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
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from raven.agent.subagent.backends.env import (
    captured_login_env,
    login_shell_env,
    managed_agent_bin,
    managed_agent_prefix,
    managed_native_bin,
    resolve_program,
)
from raven.home import raven_home
from raven.utils.commands import command_argv
from raven.utils.install_process import (
    InstallProcess,
    _same_executable,
    resource_busy,
    start_install_process,
    target_complete,
    target_identity_matches,
)

Version = tuple[int, int, int]
InstallMethod = Literal["npm", "npx", "native"]


@dataclass(frozen=True)
class NodeRange:
    """One inclusive lower and exclusive upper bound on a stable Node.js version."""

    minimum: Version
    maximum: Version | None = None

    def accepts(self, version: Version) -> bool:
        return version >= self.minimum and (self.maximum is None or version < self.maximum)


@dataclass(frozen=True)
class InstallRecipe:
    """A reviewed installation candidate, with outstanding platform acceptance gates."""

    preset: str
    method: InstallMethod
    package: str | None
    candidate_version: str | None
    executable: str
    node_requirement: str | None
    node_ranges: tuple[NodeRange, ...]
    sources: tuple[str, ...]
    requirements: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    candidate_platforms: tuple[str, ...] = ("darwin", "linux", "win32")
    candidate_architectures: tuple[str, ...] = ("x64", "arm64")
    adapter: str | None = None
    scripts: tuple[str, ...] = ()
    ignore_scripts: bool = True

    def accepts_node(self, version: Version) -> bool | None:
        if not self.node_ranges:
            return None
        return any(bound.accepts(version) for bound in self.node_ranges)


_RECIPES = (
    InstallRecipe(
        "claude_code",
        "npx",
        "@agentclientprotocol/claude-agent-acp",
        "0.117.1",
        "claude-agent-acp",
        ">=22",
        (NodeRange((22, 0, 0)),),
        ("https://github.com/agentclientprotocol/claude-agent-acp",),
        requirements=("Prepare the preset's adapter and SDK runtime, not a separate global Claude CLI.",),
        blockers=("New SDK and platform combinations require separate acceptance.",),
    ),
    InstallRecipe(
        "codex",
        "npx",
        "@agentclientprotocol/codex-acp",
        "2.14.1",
        "codex-acp",
        ">=20",
        (NodeRange((20, 0, 0)),),
        ("https://github.com/agentclientprotocol/codex-acp",),
        requirements=("The adapter depends on @openai/codex; record its resolved version.",),
        blockers=("Accept the resolved ^0.177.3 runtime and its matching native artifact on each platform.",),
    ),
    InstallRecipe(
        "opencode",
        "npm",
        "opencode-ai",
        "1.18.25",
        "opencode",
        ">=20",
        (NodeRange((20, 0, 0)),),
        ("https://opencode.ai/v1/docs/", "https://opencode.ai/docs/"),
        scripts=("opencode-ai",),
        ignore_scripts=False,
        requirements=("Preserve an existing OpenCode installation and its chosen release series.",),
        blockers=(
            "Accept the V1 candidate before enabling it; V2 uses @opencode/cli.",
            "Windows V2 requires a standalone asset rather than a package manager.",
        ),
    ),
    InstallRecipe(
        "hermes",
        "native",
        None,
        "1.0.6",
        "hermes",
        None,
        (),
        (
            "https://hermesagent.com/docs/getting-started/installation",
            "https://hermesagent.com/docs/user-guide/features/acp",
        ),
        requirements=(
            "Use only the reviewed relocatable bundle CLI payload with packaged Python and ACP.",
            "POSIX requires Bash and Git. Linux also requires unsquashfs with zstd support.",
        ),
        blockers=("Only measured bundle layouts can be used for automatic installation.",),
    ),
    InstallRecipe(
        "openclaw",
        "npm",
        "openclaw",
        "2026.12.13",
        "openclaw",
        ">=24.16.0 <25 || >=26.1.0",
        (NodeRange((24, 16, 0), (25, 0, 0)), NodeRange((26, 1, 0))),
        ("https://docs.openclaw.ai/install", "https://docs.openclaw.ai/install/node"),
        scripts=(
            "openclaw",
            "@lydell/node-pty",
            "better-sqlite3",
            "sharp",
            "esbuild",
            "@google/genai@2.32.0",
            "protobufjs@7.6.6",
        ),
        ignore_scripts=False,
        requirements=(
            "Select lifecycle-script approval flags for the installed npm version.",
            "Check runtime SQLite compatibility; do not onboard or start the gateway.",
        ),
    ),
    InstallRecipe(
        "minimax_code",
        "npm",
        "@minimax-ai/code",
        "0.8.8",
        "mcode",
        ">=22.19 <23 || >=24.2 <27",
        (NodeRange((22, 19, 0), (23, 0, 0)), NodeRange((24, 2, 0), (27, 0, 0))),
        ("https://github.com/MiniMax-AI/minimax-code/blob/main/docs/installation.md",),
        scripts=("@minimax-ai/code", "better-sqlite3", "@vscode/ripgrep"),
        ignore_scripts=False,
        requirements=(
            "Keep optional dependencies and required code/better-sqlite3 install scripts.",
            "The documented Node 24 runtime needs 24.2 or later; check native SQLite artifacts.",
        ),
        blockers=("Validate native Windows installation and any required compiler toolchain.",),
    ),
    InstallRecipe(
        "dsh",
        "npm",
        "@deepseek-ai/dsh",
        "0.3.0-rc.3",
        "dsh",
        "^24.22.3 || >=26.13.1",
        (NodeRange((24, 22, 3), (25, 0, 0)), NodeRange((26, 13, 1))),
        ("https://github.com/deepseek-ai/deepseek-harness", "https://registry.npmjs.org/@deepseek-ai/dsh/0.3.0-rc.3"),
        scripts=(
            "koffi",
            "@deepseek-ai/node-addon-system",
            "@deepseek-ai/dsh-subprocess-local@0.3.0-rc.3",
            "node-pty@1.2.0-beta.15",
            "protobufjs@7.6.6",
        ),
        ignore_scripts=False,
        requirements=("Preserve the dsh --profile acp launch shape.",),
        blockers=("Approve the release-candidate channel and validate native dependencies per platform.",),
    ),
    InstallRecipe(
        "antigravity",
        "native",
        None,
        "1.5.32",
        "agy",
        None,
        (),
        ("https://antigravity.google/docs/getting-started/?tab=cli",),
        requirements=("Extract fixed publisher bytes without calling agy install or changing shell profiles.",),
        blockers=("Windows ARM64 activation remains unverified.",),
    ),
    InstallRecipe(
        "github_copilot",
        "npm",
        "@github/copilot",
        "1.0.128",
        "copilot",
        ">=22",
        (NodeRange((22, 0, 0)),),
        ("https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli",),
        requirements=("Allow required package lifecycle scripts; authorization remains separate.",),
    ),
    InstallRecipe(
        "qwen_code",
        "npm",
        "@qwen-code/qwen-code",
        "0.30.5",
        "qwen",
        ">=22.0.0",
        (NodeRange((22, 0, 0)),),
        ("https://github.com/QwenLM/qwen-code",),
    ),
    InstallRecipe(
        "codebuddy",
        "npm",
        "@tencent-ai/codebuddy-code",
        "2.191.3",
        "codebuddy",
        ">=18.20",
        (NodeRange((18, 20, 0)),),
        ("https://www.codebuddy.ai/docs/cli/installation", "https://www.codebuddy.ai/docs/cli/acp"),
        blockers=("Verify the candidate's runtime requirements and ACP working-directory behavior.",),
    ),
    InstallRecipe(
        "qoder",
        "npm",
        "@qoder-ai/qodercli",
        "1.1.114",
        "qodercli",
        ">=20.9.0",
        (NodeRange((20, 9, 0)),),
        ("https://docs.qoder.com/cli/installation",),
        requirements=("Use the npm compatibility package that publishes qodercli as well as qoder.",),
        blockers=("Native installer qodercli compatibility is unverified; Windows ARM64 is unsupported.",),
    ),
    InstallRecipe(
        "grok",
        "npm",
        "@xai-official/grok",
        "1.0.112",
        "grok",
        ">=20",
        (NodeRange((20, 0, 0)),),
        ("https://docs.x.ai/build/overview", "https://unpkg.com/@xai-official/grok@1.0.112/bin/postinstall.js"),
        scripts=("@xai-official/grok",),
        ignore_scripts=False,
        requirements=("Enable required postinstall scripts; Linux requires glibc >=2.28, not musl.",),
    ),
    InstallRecipe(
        "kimi_code",
        "npm",
        "@moonshot-ai/kimi-code",
        "2.10.1",
        "kimi",
        ">=24.15.0",
        (NodeRange((24, 15, 0)),),
        (
            "https://www.kimi.com/code/docs/en/kimi-code-cli/guides/getting-started.html",
            "https://registry.npmjs.org/@moonshot-ai/kimi-code/2.10.1",
        ),
        requirements=("Install the current distribution, not the legacy Python kimi-cli.",),
        blockers=("Verify Windows terminal dependencies and non-interactive failure paths.",),
    ),
    InstallRecipe(
        "kiro",
        "native",
        None,
        "3.11.1",
        "kiro-cli",
        None,
        (),
        ("https://kiro.dev/docs/getting-started/installation/", "https://cli.kiro.dev/install.ps1"),
        requirements=(
            "Extract the fixed ZIP or embedded Windows cabinet without running vendor setup.",
            "GNU Linux needs glibc >=2.34 on x64 or >=2.39 on ARM64; reviewed musl fallback is available.",
        ),
        blockers=("Windows x64 installation passed, but ACP initialization failed in the isolated Windows profile.",),
    ),
    InstallRecipe(
        "pi",
        "npm",
        "@earendil-works/pi-coding-agent",
        "1.10.0",
        "pi",
        ">=22.19.0",
        (NodeRange((22, 19, 0)),),
        (
            "https://docs.pi.dev/latest/quickstart",
            "https://github.com/svkozak/pi-acp/blob/v0.0.36/src/pi-rpc/process.ts",
        ),
        requirements=(
            "Install the external Pi CLI before preparing the pinned adapter.",
            "Pi must satisfy the adapter's >=0.99.0 floor; its npm install permits --ignore-scripts.",
        ),
        blockers=("Real nested Pi/adapter launch acceptance remains required on each platform.",),
        adapter="pi-acp@0.0.36",
    ),
)

INSTALL_RECIPES = MappingProxyType({recipe.preset: recipe for recipe in _RECIPES})


def installation_status(
    preset: str | None, *, machine: str | None = None, own: bool = False, configuration: Any = None
) -> dict[str, Any]:
    """Report installation capability separately from availability and authentication."""
    recipe = INSTALL_RECIPES.get(preset or "")
    reason = "execution_unavailable"
    if machine:
        reason = "remote_machine"
    elif own:
        reason = "raven_agent"
    elif preset == "mirothinker" or (preset or "").startswith("mirasim_"):
        reason = "excluded_preset"
    elif recipe is None:
        reason = "unknown_preset"
    elif configuration is not None and not matches_launch(configuration):
        reason = "launch_mismatch"
    excluded = reason not in ("execution_unavailable", "launch_mismatch")
    version = recipe.candidate_version if recipe and not excluded else None
    if recipe and recipe.method == "native" and not excluded:
        try:
            version = _native_candidate(recipe).version
        except ValueError:
            pass
    return {
        "availability": "excluded" if excluded else "blocked",
        "reason": reason,
        "method": recipe.method if recipe and not excluded else None,
        "candidate_version": version,
        "prepared": None,
        "operation": None,
    }


def matches_launch(cfg: Any) -> bool:
    """Only canonical execution fields may share a canonical installation verdict."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    preset = getattr(cfg, "preset", None)
    if preset not in INSTALL_RECIPES or getattr(cfg, "machine", None) or getattr(cfg, "cwd", None):
        return False
    canonical = third_party_subagent_preset(preset)
    try:
        if getattr(cfg, "kind", None) != canonical["kind"]:
            return False
        if command_argv(getattr(cfg, "command", "") or "") != command_argv(canonical["command"]):
            return False
    except ValueError:
        return False
    custom_env = dict(getattr(cfg, "env", None) or {})
    custom_env.pop("PATH", None)
    return custom_env == canonical.get("env", {})


def _target_key(preset: str) -> tuple[str, str, str]:
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    return preset, os.sys.platform, arch


def _acceptance_key(preset: str) -> tuple[str, str, str, str]:
    """Keep accepted execution specific to the host ABI and selected native bytes."""
    target = _target_key(preset)
    from raven.utils.install_components import platform_libc

    try:
        libc, version = platform_libc() if target[1] == "linux" else ("", "")
    except ValueError:
        libc, version = "unknown", "unknown"
    variant = f"{libc or 'unknown'}@{version or 'unknown'}" if target[1] == "linux" else ""
    recipe = INSTALL_RECIPES.get(preset)
    if recipe is not None and recipe.method == "native":
        try:
            asset = _native_candidate(recipe)
        except ValueError:
            variant += ":native-unavailable"
        else:
            variant += f":{asset.algorithm}:{asset.digest}"
    return (*target, variant)


@dataclass
class _Attempt:
    operation: dict[str, Any]
    task: asyncio.Task | None = None
    process: InstallProcess | None = None
    prepared: bool | None = None
    targets: list[dict[str, Any]] = field(default_factory=list)
    entry: str | None = None
    runtime: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    programs: dict[str, str] = field(default_factory=dict)
    cache_environment: dict[str, str] = field(default_factory=dict)
    cache_root: Path | None = None


@dataclass
class InstallationService:
    """An in-memory coordinator; unaccepted platform tuples never execute an installer."""

    accepted_targets: frozenset[tuple[str, str, str, str]] = frozenset()
    timeout: float = 600
    attempts: dict[tuple[str, str], _Attempt] = field(default_factory=dict)
    _owners: set[object] = field(default_factory=set, repr=False)

    def attach(self, owner: object) -> None:
        """Keep generation swaps from retiring a service still used by another web host."""
        self._owners.add(owner)

    async def detach(self, owner: object) -> None:
        self._owners.discard(owner)
        if not self._owners:
            await self.close()

    def _key(self, preset: str) -> tuple[str, str]:
        return str(raven_home().resolve()), preset

    def status(
        self, preset: str | None, *, configuration: Any = None, machine: str | None = None, own: bool = False
    ) -> dict[str, Any]:
        status = installation_status(preset, configuration=configuration, machine=machine, own=own)
        if status["availability"] == "excluded" or status["reason"] == "launch_mismatch":
            return status
        key = _acceptance_key(preset)
        if key not in self.accepted_targets:
            if key[:3] == ("kiro", "win32", "x64"):
                status.update(availability="manual", reason="platform_unverified")
            return status
        status.update(availability="auto", reason="")
        recipe = INSTALL_RECIPES[preset]
        try:
            _platform_preflight(recipe)
        except ValueError as exc:
            status.update(availability="blocked", reason=str(exc).split(":", 1)[0])
        cached = captured_login_env()
        effective = {**(cached or {}), **(getattr(configuration, "env", None) or {})}
        current_cache = None
        if recipe.method == "npx" or recipe.adapter:
            try:
                current_cache = _adapter_cache(effective)
            except ValueError:
                status.update(availability="blocked", reason="cache_identity_unproven")
        attempt = self.attempts.get(self._key(preset))
        if attempt is None and current_cache is not None:
            from raven.acp_client.npx_fetch import cache_key
            from raven.agent.subagent.adapter_install import mirror_target, npx_target
            from raven.utils import mirrors

            spec = recipe.adapter or f"{recipe.package}@{recipe.candidate_version}"
            name, _, version = spec.rpartition("@")
            mirror = mirrors._default_cache_root() / hashlib.sha256(spec.encode()).hexdigest()[:16]
            try:
                standard = npx_target(current_cache / "_npx" / cache_key(spec), spec)
                mirrored = mirror_target(mirror, {"private": True, "dependencies": {name: version}})
                present = (not resource_busy(Path(standard["resource"])) and target_complete(standard)) or (
                    (mirror / ".installed").is_file()
                    and not resource_busy(Path(mirrored["resource"]))
                    and target_complete(mirrored)
                )
                body = not recipe.adapter or bool(shutil.which(recipe.executable, path=effective.get("PATH")))
                if present and body:
                    status["prepared"] = True
            except (OSError, ValueError, RuntimeError):
                pass
        if attempt is not None:
            prepared = attempt.prepared
            if prepared:
                try:
                    uncertain = any(resource_busy(Path(target["resource"])) for target in attempt.targets)
                except OSError:
                    uncertain = True
                if uncertain:
                    status.update(operation=dict(attempt.operation), prepared=None)
                    return status
                try:
                    prepared = bool(attempt.targets) and all(target_complete(target) for target in attempt.targets)
                except OSError:
                    prepared = None
                if not effective.get("PATH"):
                    prepared = None
                elif not _same_programs(attempt, effective):
                    status.update(reason="runtime_changed")
                    prepared = None
                elif attempt.cache_root is not None and (
                    status["availability"] == "blocked" or current_cache != attempt.cache_root
                ):
                    status.update(availability="blocked", reason="cache_identity_unproven")
                    prepared = None
                elif attempt.entry and (
                    not Path(attempt.entry).is_file() or (os.name != "nt" and not os.access(attempt.entry, os.X_OK))
                ):
                    prepared = False
                elif attempt.entry and not _same_path(
                    shutil.which(INSTALL_RECIPES[preset].executable, path=effective["PATH"]), attempt.entry
                ):
                    status.update(availability="blocked", reason="path_conflict")
                    prepared = None
                elif prepared and any(
                    _file_identity(Path(path)) != identity for path, identity in attempt.runtime.items()
                ):
                    prepared = None
                elif prepared and _cache_environment(effective) != attempt.cache_environment:
                    prepared = None
            if recipe.method == "native" and attempt.targets and attempt.prepared:
                from raven.utils.native_install import entry_changed

                target = attempt.targets[0]
                if entry_changed(Path(target["native_root"]), target["native"]):
                    status.update(availability="blocked", reason="native_entry_changed")
                    prepared = None
            status.update(operation=dict(attempt.operation), prepared=prepared)
        return status

    async def start(self, preset: str, *, configurations: tuple[Any, ...] = ()) -> dict[str, Any]:
        if configurations and all(getattr(cfg, "machine", None) for cfg in configurations):
            return {"started": False, "installation": self.status(preset, machine=configurations[0].machine)}
        status = self.status(preset)
        if status["reason"] == "cache_identity_unproven" and captured_login_env() is None:
            local = [cfg for cfg in configurations if not getattr(cfg, "machine", None)]
            if all(matches_launch(cfg) for cfg in local):
                # A direct install can precede the page probe that first captures the launch environment.
                await asyncio.to_thread(login_shell_env)
                status = self.status(preset)
        if status["availability"] != "auto":
            return {"started": False, "installation": status}
        local = [cfg for cfg in configurations if not getattr(cfg, "machine", None)]
        if any(not matches_launch(cfg) for cfg in local):
            status.update(availability="blocked", reason="launch_mismatch")
            return {"started": False, "installation": status}
        key = self._key(preset)
        previous = self.attempts.get(key)
        if previous and previous.task and not previous.task.done():
            return {"started": False, "installation": self.status(preset)}
        attempt = _Attempt(
            {
                "id": uuid.uuid4().hex,
                "state": "queued",
                "phase": "preflight",
                "detail": "checking installation prerequisites",
                "error_code": None,
                "retryable": False,
                "started_at_ms": int(time.time() * 1000),
                "finished_at_ms": None,
            }
        )
        self.attempts[key] = attempt
        attempt.task = asyncio.create_task(self._run(INSTALL_RECIPES[preset], attempt, local))
        return {"started": True, "installation": self.status(preset)}

    async def _run(self, recipe: InstallRecipe, attempt: _Attempt, configurations: list[Any]) -> None:
        op = attempt.operation
        try:
            if recipe.method == "native":
                await self._install_native(recipe, attempt, configurations)
                return
            if not recipe.package or not recipe.candidate_version:
                raise ValueError("recipe_pending: native installation needs its separate acceptance checks")
            _platform_preflight(recipe)
            env = dict(await asyncio.to_thread(login_shell_env))
            explicit = {
                str(cfg.env["PATH"]) for cfg in configurations if getattr(cfg, "env", None) and "PATH" in cfg.env
            }
            if len(explicit) > 1:
                raise ValueError("path_conflict: local rows use different explicit PATH values")
            if explicit:
                env["PATH"] = next(iter(explicit))
            elif not _search_contains(managed_agent_bin(), env.get("PATH", "")):
                env["PATH"] = env.get("PATH", "") + os.pathsep + str(managed_agent_bin())
            if any(not part or not Path(part).is_absolute() for part in env["PATH"].split(os.pathsep)):
                raise ValueError(
                    "path_unreachable: relative PATH entries cannot identify an installation runtime safely"
                )
            node, npm = shutil.which("node", path=env["PATH"]), shutil.which("npm", path=env["PATH"])
            if not node or not npm:
                raise ValueError("dependency_missing: Node.js and npm must already be available")
            version = await asyncio.to_thread(_program_version, node, env)
            if recipe.accepts_node(version) is not True:
                raise ValueError(
                    "runtime_incompatible: the selected Node.js does not satisfy the reviewed runtime range"
                )
            _runtime_preflight(recipe, version)
            npm_version = await asyncio.to_thread(_program_version, npm, env)
            install_env = _install_environment(recipe, env, npm_version)
            if not _npm_accepts_node(npm_version, version):
                raise ValueError("runtime_incompatible: Node.js does not satisfy the selected npm runtime range")
            if recipe.method == "npx" or recipe.adapter:
                attempt.cache_root = await asyncio.to_thread(_verified_adapter_cache, env)
            env = install_env
            attempt.runtime[node] = _file_identity(Path(node))
            attempt.runtime[npm] = _file_identity(Path(npm))
            attempt.programs.update(node=node, npm=npm)
            attempt.prepared = False
            attempt.cache_environment = _cache_environment(env)
            if recipe.adapter:
                found = shutil.which(recipe.executable, path=env["PATH"])
                if found:
                    if await asyncio.to_thread(_program_version, found, env) < (0, 99, 0):
                        raise ValueError(
                            "version_conflict: existing Pi is older than the adapter floor and will not be replaced"
                        )
                    attempt.entry = found
                    attempt.runtime[found] = _file_identity(Path(found))
                else:
                    await self._install_npm(recipe, attempt, env)
                await self._prepare_adapter(recipe.adapter, attempt, env)
            elif recipe.method == "npx":
                await self._prepare_adapter(f"{recipe.package}@{recipe.candidate_version}", attempt, env)
            else:
                await self._install_npm(recipe, attempt, env)
            op.update(phase="detect", detail="checking the installed runtime components")
            from raven.agent.subagent.backends.env import refresh_login_shell_env

            await asyncio.to_thread(refresh_login_shell_env)
            current = {**dict(await asyncio.to_thread(login_shell_env)), **({"PATH": env["PATH"]} if explicit else {})}
            if (
                attempt.cache_root is not None
                and await asyncio.to_thread(_verified_adapter_cache, current) != attempt.cache_root
            ):
                raise ValueError("cache_identity_unproven: npm cache changed during preparation")
            if not _same_programs(attempt, current):
                raise ValueError("runtime_changed: the refreshed PATH selects a different Node/npm/npx runtime")
            if attempt.entry and not _same_path(
                shutil.which(recipe.executable, path=current.get("PATH")), attempt.entry
            ):
                raise ValueError("path_conflict: refreshed launch environment resolves a different executable")
            if not attempt.targets or not all(target_complete(target) for target in attempt.targets):
                raise ValueError("target_missing: expected runtime components are incomplete")
            attempt.prepared = True
            op.update(state="succeeded", detail="installation target prepared")

        except asyncio.CancelledError:
            if attempt.process is not None:
                attempt.process.stop()
                await asyncio.to_thread(attempt.process.process.wait, timeout=15)
            op.update(state="failed", detail="installation was interrupted", error_code="interrupted", retryable=True)
            raise
        except Exception as exc:  # noqa: BLE001 - every background attempt must reach a terminal state
            from raven.security.redact import redact

            detail = redact(_failure_detail(exc), truncated=True)
            code = detail.split(":", 1)[0]
            refused = code in {"existing_installation", "version_conflict", "path_unreachable"} and not attempt.targets
            if refused:
                attempt.prepared = None
            op.update(state="failed", detail=detail, error_code=code, retryable=not refused)
        finally:
            op["finished_at_ms"] = int(time.time() * 1000)

    async def _install_npm(self, recipe: InstallRecipe, attempt: _Attempt, env: dict[str, str]) -> None:
        if not _search_contains(managed_agent_bin(), env["PATH"]):
            raise ValueError("path_unreachable: explicit PATH excludes the managed installation")
        npm = shutil.which("npm", path=env["PATH"])
        if npm is None:
            raise ValueError("dependency_missing: npm is no longer available")
        prefix = managed_agent_prefix()
        validation = _npm_target(recipe)
        validation.update(reject_conflict=True, command=recipe.executable)
        executable = Path(validation["executable"])
        found = shutil.which(recipe.executable, path=env["PATH"])
        if found and not _same_path(found, str(executable)):
            raise ValueError("existing_installation: another executable has PATH priority; it will not be overwritten")
        if found and not target_identity_matches(validation):
            raise ValueError(
                "version_conflict: the existing managed entry is not this candidate; it will not be overwritten"
            )
        resource = prefix / ".installation.lock"
        stamp = (
            prefix
            / ".receipts"
            / (hashlib.sha256(f"{recipe.package}@{recipe.candidate_version}".encode()).hexdigest() + ".json")
        )
        for controlled in (prefix, Path(validation["manifest"]), resource, stamp, stamp.with_suffix(".partial")):
            _control_path(controlled, raven_home())
        _control_path(executable, raven_home(), leaf_link=True)
        if not executable.resolve().is_relative_to(prefix.resolve()):
            raise ValueError("path_conflict: managed executable leaves the installation prefix")
        if recipe.preset == "grok":
            try:
                for path in (_grok_runtime_home() / "bin", _grok_runtime_home() / "config.toml"):
                    _control_path(path, raven_home())
            except ValueError as exc:
                raise ValueError("existing_installation: Grok installation outputs have an external owner") from exc
        modules = prefix / ("node_modules" if os.name == "nt" else "lib/node_modules")
        _control_path(modules, raven_home())
        modules.mkdir(parents=True, exist_ok=True)
        argv = resolve_program(
            [
                npm,
                "install",
                "--global",
                "--prefix",
                str(prefix),
                f"{recipe.package}@{recipe.candidate_version}",
                "--no-audit",
                "--no-fund",
            ],
            env,
            batch_files=True,
        )
        attempt.operation.update(state="running", phase="install", detail="installing the reviewed package")
        await self._execute(argv, attempt, env, validation, resource, stamp)
        attempt.targets.append(validation)
        attempt.entry = str(executable)

    async def _execute(
        self,
        argv: list[str],
        attempt: _Attempt,
        env: dict[str, str],
        validation: dict[str, Any],
        resource: Path,
        stamp: Path,
    ) -> None:
        argv = resolve_program(argv, env, batch_files=True, cwd=str(raven_home()))
        _validate_installation_argv(argv)
        spawning = asyncio.create_task(
            asyncio.to_thread(
                start_install_process,
                argv,
                env=env,
                cwd=str(raven_home()),
                resource=resource,
                complete_file=stamp,
                validation=validation,
                timeout=self.timeout,
            )
        )
        try:
            attempt.process = await asyncio.shield(spawning)
        except asyncio.CancelledError:
            attempt.process = await spawning
            raise
        while attempt.process.process.poll() is None:
            progress = attempt.process.status()
            attempt.operation.update(
                state="queued" if progress["state"] == "queued" else "running", detail=progress["detail"]
            )
            await asyncio.sleep(0.05)
        result = attempt.process.status()
        if result.get("returncode") != 0:
            detail = result.get("detail", "installation worker failed")
            if result.get("returncode") == 124:
                detail = "timeout: " + detail
            raise ValueError(_failure_detail(RuntimeError(detail)))

    async def _install_native(self, recipe: InstallRecipe, attempt: _Attempt, configurations: list[Any]) -> None:
        from dataclasses import asdict

        from raven.utils import native_install

        asset = _native_candidate(recipe)
        pin = json.loads(json.dumps(asdict(asset)))
        env = dict(await asyncio.to_thread(login_shell_env))
        explicit = {str(cfg.env["PATH"]) for cfg in configurations if getattr(cfg, "env", None) and "PATH" in cfg.env}
        if len(explicit) > 1:
            raise ValueError("path_conflict: local rows use different explicit PATH values")
        windows = os.name == "nt"
        native_bin = (managed_agent_bin() if windows else managed_native_bin()).absolute()
        bundled = asset.format in ("msi", "msix")
        if bundled:
            native_bin = managed_native_bin().parent / recipe.preset / "current/bin"
        if windows:
            native_bin = Path(os.path.abspath(native_bin))
        if explicit:
            env["PATH"] = next(iter(explicit))
            if not _search_contains(native_bin, env["PATH"]):
                raise ValueError("path_unreachable: explicit PATH excludes native managed entries")
        elif not _search_contains(native_bin, env.get("PATH", "")):
            env["PATH"] = env.get("PATH", "") + os.pathsep + str(native_bin)
        if (
            recipe.preset == "hermes"
            and not windows
            and (not shutil.which("bash", path=env["PATH"]) or not shutil.which("git", path=env["PATH"]))
        ):
            raise ValueError("dependency_missing: Hermes bundle needs existing bash and Git; neither will be installed")
        if asset.format == "appimage" and not shutil.which("unsquashfs", path=env["PATH"]):
            raise ValueError("dependency_missing: Hermes requires unsquashfs with zstd support")
        root = raven_home().absolute() / "tools" / "native" / recipe.preset
        if windows:
            root = Path(os.path.abspath(root))
        alias = native_bin / (recipe.executable + (".exe" if windows else ""))
        conflict = "existing_installation" if windows else "path_conflict"
        if not root.resolve().is_relative_to(raven_home().resolve()) or not native_bin.resolve().is_relative_to(
            raven_home().resolve()
        ):
            raise ValueError(f"{conflict}: native managed directories leave Raven home")
        if any(
            path.is_symlink()
            for path in (
                root,
                root / ".installation.lock",
                root / ".pending",
                root / "install.json",
                root / "generations",
                root / ".publication.json",
            )
        ):
            raise ValueError(f"{conflict}: native control paths must not be redirected")
        resource = (native_bin if windows and not bundled else root) / ".installation.lock"
        if windows:
            try:
                for path in (
                    root,
                    alias,
                    resource,
                    root / "current/.raven-native.json"
                    if bundled
                    else native_bin / ".receipts/native-antigravity.json",
                    root / "install.json",
                    root / ".publication.json",
                    root / ".pending",
                    root / ".complete.json",
                    root / ".complete.partial",
                ):
                    _control_path(path, raven_home())
            except ValueError as exc:
                raise ValueError("existing_installation: Windows native outputs have an unknown owner") from exc
            try:
                if not bundled:
                    native_install._check_path_receipt(pin, alias)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                raise ValueError("existing_installation: Windows native PATH receipt has an unknown owner") from exc
        found = shutil.which(recipe.executable, path=env.get("PATH"))
        if found and not _same_path(found, str(alias)):
            raise ValueError("existing_installation: native entry has an external PATH owner")
        writable = root if bundled else native_bin
        writable.mkdir(parents=True, exist_ok=True)
        if not os.access(writable, os.W_OK | os.X_OK):
            raise ValueError("permission_denied: native executable directory is not writable")
        target = {
            "manifest": str(root / "install.json"),
            "name": recipe.preset,
            "version": asset.version,
            "executable": str(alias),
            "command": recipe.executable,
            "reject_conflict": True,
            "native_root": str(root),
            "native": pin,
            "resource": str(resource),
            "pending_file": str(root / ".pending"),
        }
        attempt.prepared = False
        attempt.operation.update(
            state="running", phase="install", detail="downloading and validating the pinned native payload"
        )
        attempt.cache_environment = _cache_environment(env)
        request = json.dumps({"asset": pin, "root": str(root), "alias": str(alias)})
        await self._execute(
            [sys.executable, "-I", str(Path(native_install.__file__).resolve()), request],
            attempt,
            env,
            target,
            Path(target["resource"]),
            root / ".complete.json",
        )
        attempt.targets.append(target)
        attempt.entry = str(alias)
        attempt.operation.update(phase="detect", detail="checking the native launch entry")
        from raven.agent.subagent.backends.env import refresh_login_shell_env

        await asyncio.to_thread(refresh_login_shell_env)
        current = {**dict(await asyncio.to_thread(login_shell_env)), **({"PATH": env["PATH"]} if explicit else {})}
        if not target_complete(target) or not _same_path(
            shutil.which(recipe.executable, path=current.get("PATH")), str(alias)
        ):
            raise ValueError("path_conflict: prepared native entry is not the actual launch entry")
        attempt.prepared = True
        attempt.operation.update(state="succeeded", detail="native installation target prepared")

    async def _prepare_adapter(self, spec: str, attempt: _Attempt, env: dict[str, str]) -> None:
        from raven.acp_client import npx_fetch
        from raven.agent.subagent.adapter_install import mirror_target, npx_target
        from raven.utils import mirrors
        from raven.utils.install_components import component_version_conflict

        npx = shutil.which("npx", path=env["PATH"])
        npm = shutil.which("npm", path=env["PATH"])
        if not npx or not npm:
            raise ValueError("dependency_missing: npm and npx must already be available")
        cache = _adapter_cache(env)
        if cache != attempt.cache_root:
            raise ValueError("cache_identity_unproven: npm cache changed before preparation")
        if not any(key.lower() == "npm_config_cache" for key in env):
            env = {**env, "npm_config_cache": str(cache)}
        attempt.programs["npx"] = npx
        attempt.runtime[npx] = _file_identity(Path(npx))
        raven_home().mkdir(parents=True, exist_ok=True)
        cwd = str(raven_home())
        attempt.operation.update(
            state="running", phase="install", detail="preparing the pinned adapter and its runtime"
        )
        selected = await asyncio.to_thread(mirrors.npm_registry_env, env, cwd)
        name, _, version = spec.rpartition("@")
        if selected:
            key = hashlib.sha256(spec.encode()).hexdigest()[:16]
            prefix = mirrors._default_cache_root() / key
            target = mirror_target(prefix, {"private": True, "dependencies": {name: version}})
            stamp = prefix / ".installed"
        else:
            prefix = cache / "_npx" / npx_fetch.cache_key(spec)
            target = npx_target(prefix, spec)
            stamp = prefix / "package.json"
        boundary = raven_home() if selected else cache
        for key in ("manifest", "resource", "pending_file", "entry_manifest"):
            if target.get(key):
                _control_path(Path(target[key]), boundary)
        _control_path(stamp, boundary)
        basic = dict(target)
        for target_field in ("components", "package_components", "pending_file"):
            basic.pop(target_field, None)
        if target_complete(basic):
            owner = Path(target["manifest"]).parent
            conflict = component_version_conflict(owner, target.get("components", []), prefix)
            for package, components in target.get("package_components", {}).items():
                conflict |= component_version_conflict(prefix / "node_modules" / package, components, prefix)
            if conflict:
                raise ValueError("version_conflict: an existing adapter runtime is outside the reviewed candidate")
            if target_complete({key: value for key, value in target.items() if key != "pending_file"}):
                target.pop("repair_tree", None)
        argv = resolve_program(
            [
                npm,
                "install",
                "--prefix",
                str(prefix),
                "--global=false",
                "--save=true",
                "--save-exact",
                "--package-lock-only=false",
                "--dry-run=false",
                "--include=optional",
                spec,
            ],
            {**env, **selected},
            batch_files=True,
        )
        await self._execute(argv, attempt, {**env, **selected}, target, Path(target["resource"]), stamp)
        if not target_complete(target):
            raise ValueError("target_missing: actual adapter runtime components are incomplete")
        attempt.targets.append(target)

    async def close(self) -> None:
        tasks = [attempt.task for attempt in self.attempts.values() if attempt.task and not attempt.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for attempt in self.attempts.values():
            if attempt.operation["state"] in ("queued", "running") and (not attempt.task or attempt.task.done()):
                attempt.operation.update(
                    state="failed",
                    error_code="interrupted",
                    detail="installation was interrupted",
                    retryable=True,
                    finished_at_ms=int(time.time() * 1000),
                )


def _control_path(path: Path, root: Path, *, leaf_link: bool = False) -> None:
    try:
        if os.name == "nt":
            path, root = Path(os.path.abspath(path)), Path(os.path.abspath(root))
        relative = path.absolute().relative_to(root.absolute())
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("controlled path leaves its owner")
        current = root
        for index, part in enumerate(relative.parts):
            current = current / part
            if current.is_junction():
                raise ValueError("controlled directory is redirected")
            if current.is_symlink():
                if leaf_link and index == len(relative.parts) - 1:
                    continue
                raise ValueError("controlled path is redirected")
            if current.is_file() and current.stat().st_nlink != 1:
                raise ValueError("controlled file has another owner link")
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("path_conflict: managed installation control path is not owned") from exc


def _file_identity(path: Path) -> tuple[int, int, int, int]:
    try:
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size
    except OSError:
        return 0, 0, 0, 0


def _search_contains(path: Path, search: str, *, windows: bool | None = None) -> bool:
    flavor = ntpath if (os.name == "nt" if windows is None else windows) else os.path
    expected = flavor.normcase(flavor.normpath(str(path)))
    return any(part and flavor.normcase(flavor.normpath(part)) == expected for part in search.split(flavor.pathsep))


def _same_path(found: str | None, expected: str, *, windows: bool | None = None) -> bool:
    return found is not None and _same_executable(
        found, expected, windows=os.name == "nt" if windows is None else windows
    )


def _same_programs(attempt: _Attempt, env: dict[str, str]) -> bool:
    return all(
        _same_path(shutil.which(role, path=env.get("PATH")), selected)
        and _file_identity(Path(selected)) == attempt.runtime[selected]
        for role, selected in attempt.programs.items()
    )


def _adapter_cache(env: dict[str, str]) -> Path:
    """Resolve the explicit or default cache without launching npm during status reads."""
    from raven.acp_client.npx_fetch import _default_cache_root

    values = {value for key, value in env.items() if key.lower() == "npm_config_cache"}
    try:
        if values:
            if len(values) == 1 and (path := Path(next(iter(values)))).is_absolute():
                return path.resolve()
            raise ValueError("cache_identity_unproven: npm_config_cache must be one absolute path")
        root = _default_cache_root(env)
        if not root or not root.is_absolute() or root.is_symlink() or root.is_junction():
            raise ValueError("cache_identity_unproven: the default npm cache has no stable location")
        home = raven_home().resolve()
        settings = {k.lower(): v for k, v in env.items() if k.lower().startswith("npm_config_")}
        configs = {directory / ".npmrc" for directory in (home, *home.parents)}
        user_home = env.get("USERPROFILE" if os.name == "nt" else "HOME")
        if user_home and not settings.get("npm_config_userconfig"):
            configs.add(Path(user_home) / ".npmrc")
        for key in ("npm_config_userconfig", "npm_config_globalconfig"):
            if settings.get(key):
                configs.add(Path(settings[key]))
        for config in configs:
            if not config.is_absolute():
                raise ValueError("cache_identity_unproven: relative npm configuration")
            if config.exists():
                if not config.is_file() or config.stat().st_size > 65536:
                    raise ValueError("cache_identity_unproven: cannot inspect npm configuration")
                with config.open("rb") as stream:
                    contents = stream.read(65537)
                if len(contents) > 65536 or re.search(rb"(?im)^\s*cache\s*=", contents):
                    raise ValueError("cache_identity_unproven: npm configuration overrides the default cache")
        return root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("cache_identity_unproven: npm cache cannot be resolved") from exc


def _verified_adapter_cache(env: dict[str, str]) -> Path:
    from raven.acp_client.npx_fetch import _ask_npm_for_its_cache

    candidate = _adapter_cache(env)
    if not any(key.lower() == "npm_config_cache" for key in env):
        raven_home().mkdir(parents=True, exist_ok=True)
        actual = _ask_npm_for_its_cache(env, str(raven_home()))
        if not actual or not actual.is_absolute() or actual.resolve() != candidate:
            raise ValueError("cache_identity_unproven: npm did not confirm the default cache")
    return candidate


def _cache_environment(env: dict[str, str]) -> dict[str, str]:
    return {
        key.lower(): value
        for key, value in env.items()
        if key.lower() in ("npm_config_cache", "home", "userprofile", "localappdata")
    }


def _program_version(program: str, env: dict[str, str]) -> Version:
    argv = resolve_program([program, "--version"], env, batch_files=True)
    _validate_installation_argv(argv)
    done = subprocess.run(
        argv,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    found = re.search(r"(?:^|\s)v?(\d+)\.(\d+)\.(\d+)\s*$", done.stdout if isinstance(done.stdout, str) else "")
    if done.returncode or not found:
        raise ValueError("dependency_version: an existing runtime did not report a stable version")
    return int(found[1]), int(found[2]), int(found[3])


def _validate_installation_argv(argv: list[str]) -> None:
    if os.name == "nt" and argv and Path(argv[0]).suffix.lower() in {".cmd", ".bat"}:
        for index, value in enumerate(argv):
            quoted = not value or " " in value or "\t" in value
            unquoted = "&^|<>()" + (",;=" if index == 0 else "")
            if any(character in value for character in "%!") or (
                not quoted and any(character in value for character in unquoted)
            ):
                raise ValueError(
                    "path_unreachable: this Windows batch runtime cannot safely use the selected installation path"
                )


def _platform_preflight(recipe: InstallRecipe) -> None:
    if recipe.method == "native":
        _native_candidate(recipe)
        return
    _, system, arch = _target_key(recipe.preset)
    if system not in recipe.candidate_platforms or arch not in recipe.candidate_architectures:
        raise ValueError("platform_unsupported: no candidate artifact for this operating system or architecture")
    if recipe.preset == "qoder" and (system, arch) == ("win32", "arm64"):
        raise ValueError("platform_unsupported: the reviewed Qoder candidate does not support Windows ARM64")
    if recipe.preset == "grok" and system == "linux":
        from raven.utils.install_components import platform_libc

        libc, version = platform_libc()
        digits = tuple(map(int, re.findall(r"\d+", version)[:2]))
        if libc != "glibc" or digits < (2, 28):
            raise ValueError("platform_unsupported: Grok requires Linux glibc >=2.28")


def _native_candidate(recipe: InstallRecipe):
    from raven.agent.subagent.native_assets import native_asset

    _, system, arch = _target_key(recipe.preset)
    from raven.utils.install_components import platform_libc

    libc, version = platform_libc() if system == "linux" else ("", "")
    if system == "darwin":
        mac = tuple(map(int, re.findall(r"\d+", platform.mac_ver()[0])[:2]))
        if mac < (13, 0):
            raise ValueError("platform_unverified: native macOS policy requires macOS 13 or newer")
    return native_asset(recipe.preset, system, arch, libc, tuple(map(int, re.findall(r"\d+", version)[:2])))


def _runtime_preflight(recipe: InstallRecipe, node: Version) -> None:
    if recipe.preset == "minimax_code" and os.sys.platform == "linux":
        from raven.utils.install_components import platform_libc

        libc, version = platform_libc()
        minimum = (2, 34) if node[0] in (25, 26) else (2, 29)
        found = tuple(map(int, re.findall(r"\d+", version)[:2]))
        if libc != "glibc" or found < minimum:
            raise ValueError(
                "platform_unverified: the reviewed MiniMax SQLite prebuild requires glibc "
                + ".".join(map(str, minimum))
            )


def _npm_accepts_node(npm: Version, node: Version) -> bool:
    if npm[0] == 12:
        return (22, 22, 2) <= node < (23, 0, 0) or (24, 15, 0) <= node < (25, 0, 0) or node >= (26, 0, 0)
    if npm[0] == 11:
        return (20, 17, 0) <= node < (21, 0, 0) or node >= (22, 9, 0)
    if npm[0] == 10:
        return (18, 17, 0) <= node < (19, 0, 0) or node >= (20, 0, 0)
    return npm[0] == 9 and node >= (18, 0, 0)


def _failure_detail(exc: Exception) -> str:
    text = str(exc)
    if isinstance(exc, TimeoutError):
        return "timeout: installation preparation timed out"
    if re.match(r"^[a-z][a-z_]+:", text):
        return text
    code = (
        "permission_denied"
        if "EACCES" in text or "Permission denied" in text
        else (
            "disk_full"
            if "ENOSPC" in text or "No space left on device" in text
            else "runtime_incompatible"
            if "EBADENGINE" in text
            else "script_policy"
            if "ALLOWSCRIPTS" in text
            else "network"
            if any(word in text for word in ("ENOTFOUND", "ECONN", "ETIMEDOUT", "CERT_"))
            else "install_failed"
        )
    )
    return code + ": " + text


def _install_environment(recipe: InstallRecipe, env: dict[str, str], npm: Version) -> dict[str, str]:
    if not recipe.ignore_scripts and npm < (11, 16, 0):
        raise ValueError(
            "npm_upgrade_required: upgrade npm to 11.16.0 or later and retry to enforce the installation script allowlist"
        )
    if npm[0] not in (9, 10, 11, 12):
        raise ValueError("dependency_version: this npm major has no reviewed installation policy")
    policy = {
        "npm_config_ignore_scripts",
        "npm_config_allow_scripts",
        "npm_config_dangerously_allow_all_scripts",
        "npm_config_strict_allow_scripts",
        "npm_config_omit",
    }
    result = {key: value for key, value in env.items() if key.lower().replace("-", "_") not in policy}
    result.update(
        npm_config_ignore_scripts="true" if recipe.ignore_scripts else "false",
        npm_config_engine_strict="true",
        npm_config_include="optional",
        npm_config_yes="true",
        npm_config_update_notifier="false",
        npm_config_audit="false",
        npm_config_fund="false",
    )
    if not recipe.ignore_scripts:
        result.update(
            npm_config_allow_scripts=",".join(recipe.scripts),
            npm_config_strict_allow_scripts="true",
            npm_config_dangerously_allow_all_scripts="false",
        )
    if recipe.preset == "openclaw":
        for key in ("OPENCLAW_UPDATE_IN_PROGRESS", "OPENCLAW_PACKAGE_BUN_LAUNCHER"):
            result.pop(key, None)
    if recipe.preset == "grok":
        result.update(GROK_HOME=str(_grok_runtime_home()), GROK_INSTALL_COMPLETIONS="0")
    return result


def _grok_runtime_home() -> Path:
    _, system, arch = _target_key("grok")
    prefix = managed_agent_prefix()
    if system == "win32":
        return prefix / "node_modules/@xai-official/grok/node_modules" / f"@xai-official/grok-{system}-{arch}"
    return prefix / "grok-runtime"


def _npm_target(recipe: InstallRecipe) -> dict[str, Any]:
    from raven.utils.install_components import native_components

    prefix = managed_agent_prefix()
    package = prefix / ("node_modules" if os.name == "nt" else "lib/node_modules") / (recipe.package or "")
    executable = managed_agent_bin() / (recipe.executable + (".cmd" if os.name == "nt" else ""))
    target = {
        "manifest": str(package / "package.json"),
        "name": recipe.package or "",
        "version": recipe.candidate_version or "",
        "executable": str(executable),
        "resource": str(prefix / ".installation.lock"),
        "boundary": str(prefix),
        "components": native_components(recipe.preset, recipe.candidate_version or ""),
        "files": {
            "qwen_code": ["cli-entry.js", "cli.js"],
            "kimi_code": ["dist/main.mjs"],
            "qoder": ["bundle/qodercli.js", "bundle/qoder-npm-dispatcher.cjs"],
            "opencode": ["bin/opencode.exe"],
            "openclaw": ["openclaw.mjs"],
            "minimax_code": ["cli.js"],
            "dsh": ["lib/bin.js"],
            "github_copilot": ["npm-loader.js"],
            "codebuddy": ["bin/codebuddy"],
            "grok": ["bin/grok"],
            "pi": ["dist/bundle/cli.js"],
        }.get(recipe.preset, []),
        "pending_file": str(
            prefix
            / ".receipts"
            / (hashlib.sha256(f"{recipe.package}@{recipe.candidate_version}".encode()).hexdigest() + ".pending")
        ),
    }

    if recipe.preset == "grok":
        windows = os.name == "nt"
        suffix = ".exe" if windows else ""
        native_home = _grok_runtime_home() / "bin"
        target["executables"] = [
            str(native_home / f"grok-{recipe.candidate_version}{suffix}"),
            str(native_home / f"grok{suffix}"),
        ]
        if not windows:
            target["executables"].append(str(package / "bin/grok-native"))
            target["resolved_entry"] = str(package / "bin/grok-native")
        else:
            target["files"].append("bin/grok-bootstrap.js")
    return target


def _release_targets() -> frozenset[tuple[str, str, str, str]]:
    """Only the measured combinations. New recipes, package versions and native digests need fresh evidence."""
    hosts = (
        ("darwin", "arm64", ""),
        ("linux", "arm64", "glibc@2.39"),
        ("linux", "x64", "glibc@2.39"),
        ("win32", "x64", ""),
    )
    packages = {
        "claude_code": ("@agentclientprotocol/claude-agent-acp", "0.117.1", None),
        "codex": ("@agentclientprotocol/codex-acp", "2.14.1", None),
        "opencode": ("opencode-ai", "1.18.25", None),
        "openclaw": ("openclaw", "2026.12.13", None),
        "minimax_code": ("@minimax-ai/code", "0.8.8", None),
        "dsh": ("@deepseek-ai/dsh", "0.3.0-rc.3", None),
        "github_copilot": ("@github/copilot", "1.0.128", None),
        "qwen_code": ("@qwen-code/qwen-code", "0.30.5", None),
        "codebuddy": ("@tencent-ai/codebuddy-code", "2.191.3", None),
        "qoder": ("@qoder-ai/qodercli", "1.1.114", None),
        "grok": ("@xai-official/grok", "1.0.112", None),
        "kimi_code": ("@moonshot-ai/kimi-code", "2.10.1", None),
        "pi": ("@earendil-works/pi-coding-agent", "1.10.0", "pi-acp@0.0.36"),
    }
    targets = {
        (key, *host)
        for key, pin in packages.items()
        if (recipe := INSTALL_RECIPES.get(key)) and (recipe.package, recipe.candidate_version, recipe.adapter) == pin
        for host in hosts
    }
    targets.update(
        {
            (
                "antigravity",
                "linux",
                "x64",
                "glibc@2.39:sha512:f6ad9a71eaedf44327e9923336b5997566d2c42a960871b7dc900b38fd6a8087b37f5d2a69d155ef885292c76de655cd70d0c4c29c9e0f5592bb7f6895125545",
            ),
            (
                "hermes",
                "linux",
                "x64",
                "glibc@2.39:sha512:0f6f8b2299a1310df5f6eecbc5e2c0ed72a6895bd8aed535233bb9b92b209443c07396f0f2148685872ad56297fbf92e704fc66c07ac2d68fa5fe6da73949c54",
            ),
            (
                "kiro",
                "linux",
                "x64",
                "glibc@2.39:sha256:9600ed7d296461452a401481e54ad725d76db3286ff8100de61c3f3cf781e3d6",
            ),
            (
                "antigravity",
                "linux",
                "arm64",
                "glibc@2.39:sha512:b70c88fcc428517080a2b3978b517a85bcbded6ce90d72feb7b377ee3561536fcb58a18e4a250cc853ca2ee06a338a592541c940ae51c905bf6beec41232ee16",
            ),
            (
                "hermes",
                "linux",
                "arm64",
                "glibc@2.39:sha512:54a8a0f8e1cad7480970115e059056ddd1fa68d99bd3a07e92aaaa981e09cefd29f2bb7ca917cc8bdfb0943b2830e9cb9f0d774621d8b94bb0345e35ae3dd09e",
            ),
            (
                "kiro",
                "linux",
                "arm64",
                "glibc@2.39:sha256:a0d3dbb52995f6ce9fb472f615b8dddcce68f532acab7e54b9112f06b5b52f2d",
            ),
            (
                "antigravity",
                "darwin",
                "arm64",
                ":sha512:deb377d78df310c2a03dfa93092bc56f20db4152a14d9eda9f81615334a2808f3869e27b4ddc63985dcabc23e88169f5b4a73db9aa26f9b93a3a3069dca09ec6",
            ),
            (
                "hermes",
                "darwin",
                "arm64",
                ":sha512:14e2f504b47c9bdd6661f978190bb2350d0f64d7f3dfe69bbc48fd1ce867b7e9c693a29f829f6f387b660064909608defdf0f9394436a9933a31e803780bdbf0",
            ),
            ("kiro", "darwin", "arm64", ":sha256:11f6217f62b3e0d4b60a510ba85cf2ece5c5f081c4fb206da454d1ff18eb8b2f"),
            (
                "antigravity",
                "win32",
                "x64",
                ":sha512:1bc7d46da13a31c3520b108b31409274403a8dcb54266cd72e83e7415d5803d2542364e1880f0ddb51aa8de537a6e989bc4f0265a854c127e3ef2d5cfa31c410",
            ),
            ("hermes", "win32", "x64", ":sha256:579b5eb36f17863a7403b6337a058b3563efb3438bcd74e9f9e21c8a1e398f07"),
            ("kiro", "win32", "x64", ":sha256:3a81b85d42756e24c17e6781bdf5639f3ca6fbd55d740e0c215c032d12cffed7"),
        }
    )
    return frozenset(targets)


INSTALLATIONS = InstallationService(accepted_targets=_release_targets())
