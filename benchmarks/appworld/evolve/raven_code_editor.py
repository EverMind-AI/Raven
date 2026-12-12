"""Prepare the scoped Raven-Code environment used by CAHO repairs."""
from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from typing import Any, Optional

_OWN_ENV_PREFIX = "CODE_"
DEFAULT_EDITOR_TEMPERATURE = 0.2
DEFAULT_SKILLHUB_TIMEOUT_S = 8.0


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def _resolve_provider_name(model: str, host: dict[str, Any]) -> str:
    from raven.providers.registry import names_same_provider, split_model_id

    providers = host.get("providers") or {}
    defaults = (host.get("agents") or {}).get("defaults") or {}
    head = split_model_id(model)[0]
    explicit = next((name for name in providers if head and names_same_provider(head, name)), None)
    if explicit:
        return explicit
    if defaults.get("model") == model and defaults.get("provider") in providers:
        return str(defaults["provider"])
    for name, block in providers.items():
        if isinstance(block, dict) and model in (block.get("models") or []):
            return str(name)
    return str(defaults.get("provider") or "")


def _prepare_isolated_raven_code(
    scratch_dir: Path,
    *,
    repo_root: Path,
    raven_code_dir: Path,
    design_model_spec: Optional[dict[str, Any]] = None,
    host_config_path: Optional[Path] = None,
    temperature: Optional[float] = None,
    skills_dir: Optional[Path] = None,
    extra_mcp_servers: Optional[dict[str, Any]] = None,
) -> tuple[Path, Path, dict[str, str]]:
    """Build an isolated ``RAVEN_HOME``, fenced ``raven-code`` config, and scrubbed env.

    Returns ``(isolated_home, fenced_agent_config, env)``.
    """
    from raven.ops.harness_models import resolve_host_model
    from raven.config.raven import SKILL_HUB_ENDPOINT
    from raven.home import get_config_path

    host_path = Path(host_config_path) if host_config_path is not None else get_config_path()
    if not host_path.is_file():
        raise RuntimeError(f"host Raven config not found for raven-code editor: {host_path}")
    host = json.loads(host_path.read_text(encoding="utf-8"))
    providers = host.get("providers") or {}
    if not isinstance(providers, dict) or not providers:
        raise RuntimeError(f"host Raven config has no providers: {host_path}")

    spec = dict(design_model_spec or {})
    host_defaults = (host.get("agents") or {}).get("defaults") or {}
    model = str(spec.get("model") or host_defaults.get("model") or "deepseek/deepseek-flash")
    model = resolve_host_model(model, providers)
    provider = _resolve_provider_name(model, host)
    reasoning_effort = spec.get("reasoning_effort") or spec.get("reasoningEffort") or host_defaults.get("reasoningEffort")
    if temperature is not None:
        eff_temp = float(temperature)
    elif spec.get("temperature") is not None:
        eff_temp = float(spec["temperature"])
    else:
        eff_temp = DEFAULT_EDITOR_TEMPERATURE

    iso_home = scratch_dir / "raven_home"
    iso_home.mkdir(parents=True, mode=0o700, exist_ok=True)

    defaults_block: dict[str, Any] = {"model": model, "temperature": eff_temp}
    if provider:
        defaults_block["provider"] = provider
    if reasoning_effort:
        defaults_block["reasoningEffort"] = str(reasoning_effort)

    overrides: dict[str, Any] = {}
    host_ov = host_defaults.get("modelOverrides") or host_defaults.get("model_overrides")
    if isinstance(host_ov, dict):
        overrides.update(copy.deepcopy(host_ov))
    if overrides:
        defaults_block["modelOverrides"] = overrides

    skill_hub_block: dict[str, Any] = {
        "enabled": True,
        "autoInstall": "off",
        "router": {
            "enabled": True,
            "hub": {
                "enabled": True,
                "endpoint": SKILL_HUB_ENDPOINT,
                "timeoutS": DEFAULT_SKILLHUB_TIMEOUT_S,
            },
        },
    }
    iso_cfg: dict[str, Any] = {
        "agents": {"defaults": defaults_block},
        "providers": {provider: providers[provider]},
        "memory": {"backend": None},
        "permissions": {"mode": "full"},
        "skillForge": copy.deepcopy(skill_hub_block),
    }
    _write_private_json(iso_home / "config.json", iso_cfg)

    # Fenced raven-code product config: workspace-restricted, no long-term memory,
    # no web/browser distractions, headless full permissions (no interactive approval prompt).
    src_cfg_path = raven_code_dir / "config.json"
    agent_cfg = json.loads(src_cfg_path.read_text(encoding="utf-8"))
    agent_cfg.setdefault("tools", {})["restrictToWorkspace"] = True
    if extra_mcp_servers:
        agent_cfg["tools"].setdefault("mcpServers", {}).update(extra_mcp_servers)
    agent_cfg.setdefault("memory", {})["backend"] = None
    agent_cfg["permissions"] = {"mode": "full"}
    flow_cfg = agent_cfg.setdefault("plugins", {}).setdefault("config", {}).setdefault("code-flow", {})
    flow_cfg.setdefault("tools", {})["restrictToWorkspace"] = True
    agent_defaults = agent_cfg.setdefault("agents", {}).setdefault("defaults", {})
    agent_defaults["temperature"] = eff_temp
    if reasoning_effort:
        agent_defaults["reasoningEffort"] = str(reasoning_effort)

    sf_cfg = agent_cfg.setdefault("skillForge", {})
    sf_cfg["enabled"] = True
    sf_cfg["autoInstall"] = "off"
    sf_router = sf_cfg.setdefault("router", {})
    sf_router["enabled"] = True
    sf_router["hub"] = copy.deepcopy(skill_hub_block["router"]["hub"])

    src_skills = Path(skills_dir) if skills_dir is not None else (raven_code_dir / "skills")
    if src_skills.is_dir() and any(src_skills.rglob("SKILL.md")):
        mounted_skills = scratch_dir / "skills"
        shutil.copytree(src_skills, mounted_skills, dirs_exist_ok=True)
        os.chmod(mounted_skills, 0o755)
        for dirpath, _dirnames, filenames in os.walk(mounted_skills):
            os.chmod(dirpath, 0o755)
            for fname in filenames:
                os.chmod(os.path.join(dirpath, fname), 0o644)
        local_dirs = list(sf_cfg.get("localDirs") or [])
        local_dirs.append(
            {
                "path": str(mounted_skills.resolve()),
                "name": "harness-evolve",
                "enabled": True,
                "alwaysEnabled": True,
            }
        )
        sf_cfg["localDirs"] = local_dirs

    fenced_cfg_path = scratch_dir / "raven_code_fenced.json"
    _write_private_json(fenced_cfg_path, agent_cfg)

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("RAVEN_") and not k.startswith(_OWN_ENV_PREFIX)
    }
    env["RAVEN_HOME"] = str(iso_home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    py_paths = [str(repo_root.resolve()), *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(py_paths))
    return iso_home, fenced_cfg_path, env
