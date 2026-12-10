"""Resolve a local AppWorld installation and freeze the subject's Raven model settings."""

import json
import os
from pathlib import Path

from raven.home import get_config_path, raven_home
from raven.ops.harness_models import DEFAULT_WEAK, role_connection


def appworld_root(checkout: Path) -> Path:
    override = os.environ.get("RAVEN_HARNESS_APPWORLD")
    if override:
        return Path(override).expanduser().resolve()
    local = checkout / "appworld_env"
    return local.resolve() if local.is_dir() else (raven_home() / "harness/appworld").resolve()


def subject_source(checkout: Path, model: str = DEFAULT_WEAK) -> Path:
    override = os.environ.get("RAVEN_HARNESS_SUBJECT")
    if override:
        path = Path(override).expanduser().resolve()
        if not path.is_file():
            raise ValueError("The configured RAVEN_HARNESS_SUBJECT file is missing.")
        return path
    legacy = checkout / "state/appworld_subject_deepseek_flash.json"
    if model == DEFAULT_WEAK and legacy.is_file():
        return legacy.resolve()
    return get_config_path().resolve()


def freeze_subject(source: Path, path: Path, model: str = DEFAULT_WEAK) -> Path:
    from raven.ops.harness_models import resolve_host_model
    from raven.config.loader import load_config

    config = load_config(source)
    if source != get_config_path().resolve() or os.environ.get("RAVEN_HARNESS_SUBJECT"):
        expected = resolve_host_model(model, config.providers.model_dump(exclude_unset=True))
        if config.agents.defaults.model != expected:
            raise ValueError(f"The subject configuration must use the selected weak model {model}.")
        return source
    routed, name, section = role_connection(config, model, "weak")
    defaults = config.agents.defaults.model_dump(exclude_defaults=True, include={
        "model_overrides", "reasoning_effort", "context_window_tokens", "max_tool_iterations",
    })
    defaults.update(provider=name, model=routed, temperature=0.0)
    defaults.setdefault("max_tool_iterations", 40)
    payload = {
        "providers": {name: section.model_dump(exclude_defaults=True)}, "skill_forge": {"enabled": False},
        "memory": {"backend": None}, "permissions": {"mode": "full", "tools": {"execute": "allow"}},
        "agents": {"defaults": defaults},
    }
    with open(path, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as fp:
        json.dump(payload, fp)
    return path
