"""Read-only EverMe data for the Memory page, through the installed plugin's client."""

from __future__ import annotations

import asyncio
from importlib import import_module
from typing import TYPE_CHECKING, Any

from raven.config.raven import MEMORY_BACKEND_DISTRIBUTIONS
from raven.core.plugin_stack import named_plugin_roots, plugin_discovery_sources
from raven.rpc.errors import ConfigValidationError, InternalError

if TYPE_CHECKING:
    from raven.config.raven import RavenConfig
    from raven.plugins import DiscoveredPlugin

PLUGIN_ID = MEMORY_BACKEND_DISTRIBUTIONS["everme"]


def installed(cfg: RavenConfig) -> DiscoveredPlugin | None:
    """Find the drop-in without importing its Python code."""
    from raven.plugins.discover import PluginDiscovery

    if PLUGIN_ID in cfg.plugins.disabled:
        return None
    # EverCLI installs a directory. Scanning entry points would also import
    # unrelated plugin packages every time the Memory page opens.
    sources = plugin_discovery_sources()
    sources["entry_points_group"] = None
    discovery = PluginDiscovery(**sources, extra_dirs=named_plugin_roots(cfg))
    for plugin in discovery.discover():
        if plugin.manifest.id == PLUGIN_ID and any(
            entry.name == "everme" for entry in plugin.manifest.contributes.memory_backends
        ):
            return plugin
    return None


def _client(cfg: RavenConfig, plugin: DiscoveredPlugin) -> Any:
    from raven.config.admission import admit_slice
    from raven.plugins import PluginRegistry

    registry = PluginRegistry()
    registry.activate([plugin])
    if "everme" not in registry.memory_backend_names():
        raise RuntimeError("EverMe could not be activated.")

    # Activation makes the user-dir package importable. The plugin resolves
    # the local device route on every request, including after a live switch.
    resolve_config = import_module("everme_raven.config").resolve_config
    slices = cfg.plugins.config
    raw = slices.get(PLUGIN_ID, slices.get("everme", {}))
    manifest = plugin.manifest
    config = resolve_config(admit_slice(manifest.config_schema, raw, plugin_id=PLUGIN_ID))
    if not config.get("agent_token") or not config.get("agent_id"):
        return None
    return import_module("everme_raven.client").EverMeClient(config, version=manifest.version)


def _auth_error(exc: Exception) -> bool:
    return getattr(exc, "http_status", None) in (401, 403) or getattr(exc, "type", None) == "auth"


def status() -> str:
    """Probe the same read as the plugin's health check. Never expose error bodies."""
    from raven.config.raven import load_raven_config

    try:
        cfg = load_raven_config()
        if cfg.memory.backend != "everme":
            return "unavailable"
        if PLUGIN_ID in cfg.plugins.disabled:
            return "disabled"
        plugin = installed(cfg)
        if plugin is None:
            return "missing"
        client = _client(cfg, plugin)
        if client is None:
            return "unconfigured"
        context = client.request("POST", "/mem/context", {}, timeout=3.0)
        if not isinstance(context, dict):
            return "unavailable"
        return "ready"
    except Exception as exc:
        return "unauthorized" if _auth_error(exc) else "unavailable"


def _item(kind: str, row: dict[str, Any]) -> dict[str, Any]:
    # A search hit's server sessionId may be hashed. Only a conversation
    # lookup knows the original Raven session id the reader can reuse.
    item = {"id": row["id"], "kind": kind, "timestamp": row.get("timestamp")}
    if "relevanceScore" in row:
        item["score"] = row["relevanceScore"]
    if kind == "episode":
        text = row.get("episode") or ""
        item.update(subject=row.get("subject") or text[:100], summary=row.get("summary"), body=text)
    elif kind == "agent_case":
        item.update(
            subject=row.get("taskIntent") or "",
            body=row.get("approach") or "",
            key_insight=row.get("keyInsight"),
            quality_score=row.get("qualityScore"),
        )
    else:
        item.update(
            subject=row.get("name") or "",
            summary=row.get("description"),
            body=row.get("content") or "",
            confidence=row.get("confidence"),
            maturity_score=row.get("maturityScore"),
        )
    return item


def _read(kind: str, query: str, conversation: str, page: int, size: int) -> dict:
    from raven.config.raven import load_raven_config

    cfg = load_raven_config()
    if cfg.memory.backend != "everme":
        raise ConfigValidationError("The memory source changed. Reopen the Memory page.")
    plugin = installed(cfg)
    client = _client(cfg, plugin) if plugin else None
    if client is None:
        raise ConfigValidationError("Connect EverMe with evercli plugin install raven.")
    result = {"items": [], "total": 0, "page": 1, "page_size": size, "note": None}
    if conversation:
        body = {"conversationId": conversation, "memoryType": kind, "page": page, "pageSize": size}
        data = client.request("POST", "/mem/agent-memory/get", body, timeout=10.0)
        rows = data["items"]
        next_page = data.get("nextPage")
        if not isinstance(data.get("sessionId"), str) or not data["sessionId"] or not isinstance(rows, list):
            raise ValueError("Invalid EverMe session")
        if next_page is not None and (type(next_page) is not int or next_page != page + 1 or not rows):
            raise ValueError("Invalid EverMe page")
        result.update(page=page, next_page=next_page)
    elif kind == "profile":
        profile = client.request("POST", "/mem/context", {}, timeout=3.0).get("profile")
        if profile:
            result.update(items=[{"id": "profile", "kind": kind, "profile_data": profile}], total=1)
        return result
    elif query:
        bucket = "episodic_memory" if kind == "episode" else "agent_memory"
        body = {"query": query, "memoryTypes": [bucket], "topK": min(size, 50)}
        data = client.request("POST", "/mem/search", body, timeout=10.0)
        if kind == "episode":
            rows = data.get("items") or []
        else:
            rows = (data.get("agentMemory") or {}).get("cases" if kind == "agent_case" else "skills") or []
    else:
        return result
    items = [_item(kind, row) for row in rows]
    if conversation:
        for item in items:
            item["session_id"] = conversation
    result.update(items=items, total=len(items))
    return result


async def list_memories(kind: str, query: str, conversation: str, page: int, size: int) -> dict:
    if conversation and (query or kind not in ("episode", "agent_case")):
        raise ConfigValidationError("A conversation ID requires episodes or cases and no query.")
    try:
        return await asyncio.to_thread(_read, kind, query, conversation, page, size)
    except ConfigValidationError:
        raise
    except Exception as exc:
        if _auth_error(exc):
            raise InternalError("EverMe refused access. Run evercli plugin install raven to reconnect.") from None
        raise InternalError("Could not read EverMe memories. Check the connection and try again.") from None
