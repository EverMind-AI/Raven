"""Host policy, catalogue verification and local or remote OpenCode gateway bindings."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import stat
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from raven.agent.subagent.backends.model_routes import RouteCapabilities, RoutePolicy, plan_route
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.home import raven_home
from raven.ops.remote_path import NodeCallError
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.gateway_routes import RouteBinding
from raven.utils.model_gateway import ConfigApply, ContractError, Device, Refusal, RoutePlan

_verified: dict[tuple[Path, Device], tuple[ConfigApply, int]] = {}
_UNAVAILABLE = "No verified gateway model is available for this execution device."


@dataclass(frozen=True)
class HostPolicy:
    directory: Path
    subject: str
    catalogue: ConfigApply
    executable: Path | None
    local_tools: tuple[str, ...]

    @property
    def device(self) -> Device:
        return self.catalogue.device

    def keys(self, *, writable: bool = False) -> GatewayKeys:
        path = self.directory / "keys.sqlite3"
        factory = GatewayKeys if writable else GatewayKeys.readonly
        return factory(path, authority_id=self.device.authority_id)

    def policy(self, plan: RoutePlan) -> RoutePolicy:
        binding = RouteBinding(plan.provider, plan.stored_model, plan.wire_model, plan.upstream_protocol, plan.endpoint)
        caps = RouteCapabilities(
            frozenset(plan.capabilities),
            plan.context_window_tokens,
            plan.max_output_tokens,
            "models" in plan.operations,
        )
        return RoutePolicy(
            self.device,
            plan.revision,
            plan.preset,
            plan.build,
            True,
            True,
            {"chat": caps},
            {binding: caps},
            {("chat", "chat"): caps},
            caps,
            required=frozenset({"streaming", "tools"}),
        )

    def identity(self, plan: RoutePlan, key: ProviderKeyPolicy) -> str:
        values = (self.subject, plan.to_wire(), key.key_id, key.key_version, str(self.executable), self.local_tools)
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def host_policy(machine: str | None) -> HostPolicy:
    """Load an explicit Host approval. Missing or ambiguous records never select a default account."""
    directory = raven_home() / "model-gateway"
    path = directory / "host.json"
    try:
        if machine == "local" or path.is_symlink() or directory.is_symlink():
            raise ValueError
        if os.name == "posix":
            for item in (directory, path, directory / "keys.sqlite3"):
                info = item.lstat()
                if info.st_uid != os.getuid() or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
                    raise ValueError
        data = json.loads(path.read_bytes())
        if set(data) != {"subject", "devices"} or not isinstance(data["subject"], str) or not data["subject"]:
            raise ValueError
        found = []
        for row in data["devices"]:
            if not row.keys() <= {"catalogue", "executable", "local_tools"}:
                raise ValueError
            catalogue = ConfigApply.from_wire(row["catalogue"])
            if catalogue.device.machine != (machine or "local"):
                continue
            tools = row.get("local_tools", [])
            if tools not in ([], ["read"]):
                raise ValueError
            executable = None if machine else Path(row["executable"])
            if executable is not None and (
                sys.platform not in ("linux", "darwin")
                or not executable.is_absolute()
                or not executable.is_file()
                or not os.access(executable, os.X_OK)
            ):
                raise ValueError
            found.append(HostPolicy(directory, data["subject"], catalogue, executable, tuple(tools)))
        (matched,) = found
        return matched
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RecursionError):
        raise ContractError(Refusal.DEVICE_UNAUTHORIZED) from None


def _draft(cfg: ThirdPartyAcpSubagentConfig, config: Config) -> tuple[ThirdPartyAcpSubagentConfig, Config]:
    if cfg.preset != "opencode" or cfg.mcps or cfg.allow_mcp_secrets:
        raise ContractError(Refusal.OPERATION_DENIED)
    draft = cfg.model_copy(update={"model": None, "raven_model": None, "raven_model_transport": None})
    rows = [row for row in config.subagents.agents if row.name != cfg.name]
    return draft, config.model_copy(update={"subagents": config.subagents.model_copy(update={"agents": rows})})


def _selected(cfg, config, policy: HostPolicy, plan: RoutePlan) -> bool:
    if plan.preset != "opencode" or plan.agent_protocol != "chat" or plan.upstream_protocol != "chat":
        return False
    if "{" in plan.client_model or "}" in plan.client_model:
        return False
    ref = RavenModelRef(provider=plan.provider, model=plan.stored_model)
    return plan_route(cfg, ref, config, policy.policy(plan)) == replace(
        plan, capabilities=tuple(sorted(plan.capabilities)), operations=tuple(sorted(plan.operations))
    )


def _choice(policy: HostPolicy, plan: RoutePlan, key: ProviderKeyPolicy) -> dict:
    return {
        "provider": plan.provider,
        "model": plan.stored_model,
        "key_id": key.key_id,
        "key_version": key.key_version,
        "agent_protocol": plan.agent_protocol,
        "upstream_protocol": plan.upstream_protocol,
        "revision": plan.revision,
        "capabilities": list(plan.capabilities),
        "binding_id": policy.identity(plan, key),
    }


def gateway_menu(cfg: ThirdPartyAcpSubagentConfig, host: Config) -> dict:
    """Read only local public metadata. A remote catalogue needs a successful explicit sync first."""
    unavailable = {"gateway_choices": [], "gateway_unavailable": _UNAVAILABLE, "gateway_status": None}
    if getattr(cfg, "preset", None) != "opencode":
        return unavailable
    try:
        from raven.ops.remote_path import gateway_nodes

        policy = host_policy(cfg.machine)
        keys = policy.keys()
        status = dict(keys.gateway_status(policy.device))
        status.update(connection="connected", key_id="", key_version=None)
        unavailable["gateway_status"] = status
        verified = True
        if cfg.machine:
            synced = _verified.get((policy.directory, policy.device))
            verified = synced is not None and synced[0] == policy.catalogue
            live = bool(synced and cfg.machine in gateway_nodes().live())
            status["connection"] = "connected" if live else ("disconnected" if synced else "unknown")
            if synced:
                status["last_sync_ms"] = max(status.get("last_sync_ms") or 0, synced[1])
        draft, config = _draft(cfg, host)
        choices = []
        for plan in policy.catalogue.plans:
            try:
                if not _selected(draft, config, policy, plan):
                    continue
                key = keys.select(plan, subject=policy.subject, device=policy.device)
            except (ValueError, TypeError):
                continue
            if cfg.raven_model and (plan.provider, plan.stored_model) == (
                cfg.raven_model.provider,
                cfg.raven_model.model,
            ):
                status.update(key_id=key.key_id, key_version=key.key_version)
            if verified:
                choices.append(_choice(policy, plan, key))
        return {
            "gateway_choices": choices,
            "gateway_unavailable": "" if choices else _UNAVAILABLE,
            "gateway_status": status,
        }
    except (ValueError, OSError, sqlite3.Error, NodeCallError):
        return unavailable


def validate_gateway(
    cfg: ThirdPartyAcpSubagentConfig, ref: RavenModelRef, config: Config, *, binding_id: str | None = None
) -> RoutePlan:
    policy = host_policy(cfg.machine)
    return _validated(cfg, ref, config, policy, binding_id)


def _validated(cfg, ref, config, policy, binding_id=None) -> RoutePlan:
    if binding_id is not None and cfg.machine:
        synced = _verified.get((policy.directory, policy.device))
        if synced is None or synced[0] != policy.catalogue:
            raise ContractError(Refusal.STALE_REVISION)
    draft, public = _draft(cfg, config)
    for plan in policy.catalogue.plans:
        if (plan.provider, plan.stored_model) != (ref.provider, ref.model):
            continue
        if _selected(draft, public, policy, plan):
            try:
                key = policy.keys().select(plan, subject=policy.subject, device=policy.device)
            except (sqlite3.Error, OSError):
                raise ContractError(Refusal.KEY_UNAVAILABLE) from None
            if binding_id is not None and policy.identity(plan, key) != binding_id:
                raise ContractError(Refusal.STALE_REVISION)
            return plan
    raise ContractError(Refusal.MODEL_UNAVAILABLE)


async def synchronize(policy: HostPolicy) -> None:
    from raven.ops.remote_path import gateway_nodes

    device = policy.device
    if device.machine != "local":
        try:
            pool = gateway_nodes()
            await pool.apply_model_config(device.machine, policy.catalogue, device=device)
            await pool.require_managed_gateway(device)
            if await asyncio.to_thread(host_policy, device.machine) != policy:
                raise ContractError(Refusal.STALE_REVISION)
        except BaseException:
            _verified.pop((policy.directory, device), None)
            raise
        _verified[policy.directory, device] = policy.catalogue, int(time.time() * 1000)
        pool.schedule_gateway_sync(device, await asyncio.to_thread(policy.keys, writable=True))


async def refresh_gateway_menu(cfg: ThirdPartyAcpSubagentConfig, host: Config) -> dict:

    try:
        policy = await asyncio.to_thread(host_policy, cfg.machine)
        await synchronize(policy)
    except (ValueError, OSError, sqlite3.Error, NodeCallError):
        menu = await asyncio.to_thread(gateway_menu, cfg, host)
        menu.update(gateway_choices=[], gateway_unavailable=_UNAVAILABLE)
        if cfg.machine and menu["gateway_status"]:
            menu["gateway_status"]["connection"] = "disconnected"
        return menu
    return await asyncio.to_thread(gateway_menu, cfg, host)


def execution(cfg: ThirdPartyAcpSubagentConfig) -> tuple[HostPolicy, RoutePlan, Config, GatewayKeys]:
    """Recheck the live Host binding for a real dispatch, including probes that spend inference."""
    from raven.config.loader import load_config

    config = load_config()
    policy = host_policy(cfg.machine)
    if cfg.raven_model is None or cfg.raven_model_transport != "gateway":
        raise ContractError(Refusal.UNSUPPORTED_TRANSPORT)
    plan = _validated(cfg, cfg.raven_model, config, policy)
    return policy, plan, config, policy.keys(writable=True)


async def local_binding(cfg: ThirdPartyAcpSubagentConfig, pool: Any):
    from raven.acp_client.gateway_runtime import GatewayRuntime, OpenCodeBinding

    policy, plan, config, keys = await asyncio.to_thread(execution, cfg)
    if policy.executable is None or cfg.raven_model is None:
        raise ContractError(Refusal.UNSUPPORTED_BUILD)
    draft, public = _draft(cfg, config)
    endpoints = frozenset(p.endpoint for p in policy.catalogue.plans)
    identity = (asyncio.get_running_loop(), policy.directory, policy.device, endpoints)
    runtime = pool.model_gateways.get(identity)
    if runtime is None:
        runtime = GatewayRuntime(policy.device, keys, local_endpoints=endpoints)
        pool.model_gateways[identity] = runtime
    return OpenCodeBinding(
        runtime, draft, cfg.raven_model, public, policy.policy(plan), policy.subject, policy.executable
    )


async def measure_gateway(cfg: ThirdPartyAcpSubagentConfig):
    """Measure only the public route. A real Test or Connect separately runs the selected Agent."""
    from raven.acp_client.capabilities import CapabilitySnapshot, snapshot_fingerprint
    from raven.config.loader import load_config

    config = await asyncio.to_thread(load_config)
    menu = await refresh_gateway_menu(cfg, config)
    ref = cfg.raven_model
    ready = ref is not None and any(
        (item["provider"], item["model"]) == (ref.provider, ref.model) for item in menu["gateway_choices"]
    )
    return CapabilitySnapshot(
        agent=cfg.name,
        fingerprint=snapshot_fingerprint(cfg),
        launcher_fingerprint=snapshot_fingerprint(cfg, include_model=False),
        status="ready" if ready else "attention",
        detail="Gateway route verified." if ready else _UNAVAILABLE,
        agent_version="1.18.25" if ready else "",
        measured_at_ms=int(time.time() * 1000),
        effort_measured=True,
    )
