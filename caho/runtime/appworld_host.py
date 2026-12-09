"""Resolve a local AppWorld installation and freeze the subject's Raven model settings."""

import json
import os
from pathlib import Path

from raven.home import get_config_path, raven_home


def appworld_root(checkout: Path) -> Path:
    override = os.environ.get("RAVEN_HARNESS_APPWORLD")
    if override:
        return Path(override).expanduser().resolve()
    local = checkout / "appworld_env"
    return local.resolve() if local.is_dir() else (raven_home() / "harness/appworld").resolve()


def subject_source(checkout: Path) -> Path:
    override = os.environ.get("RAVEN_HARNESS_SUBJECT")
    if override:
        path = Path(override).expanduser().resolve()
        if not path.is_file():
            raise ValueError("The configured RAVEN_HARNESS_SUBJECT file is missing.")
        return path
    legacy = checkout / "state/appworld_subject_deepseek_flash.json"
    if legacy.is_file():
        return legacy.resolve()
    from raven.config.update_providers import resolve_provider_credentials
    if not resolve_provider_credentials("deepseek"):
        raise ValueError("Add a DeepSeek API key in Raven Settings > Models to generate a harness.")
    return get_config_path().resolve()


def freeze_subject(source: Path, path: Path) -> Path:
    if source != get_config_path().resolve() or os.environ.get("RAVEN_HARNESS_SUBJECT"):
        return source
    from raven.config.loader import load_config

    provider = load_config(source).providers.deepseek.model_dump(exclude_defaults=True)
    payload = {
        "providers": {"deepseek": provider}, "skill_forge": {"enabled": False},
        "memory": {"backend": None}, "permissions": {"mode": "full", "tools": {"execute": "allow"}},
        "agents": {"defaults": {"provider": "deepseek", "model": "deepseek/deepseek-flash",
                                "temperature": 0.0, "max_tool_iterations": 40, "context_window_tokens": 131072}},
    }
    with open(path, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as fp:
        json.dump(payload, fp)
    return path
