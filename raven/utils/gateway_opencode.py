"""Render the isolated OpenCode profile on the machine executing an ACP process."""

from __future__ import annotations

import json
import os
from pathlib import Path

from raven.utils.model_gateway import RoutePlan

AUTH_VARIABLE = "RAVEN_LOCAL_MODEL_TOKEN"


def private_env(root: Path) -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_STATE_HOME": str(root / "state"),
        "OPENCODE_CONFIG_DIR": str(root / "config" / "opencode"),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
    }


def settings(plan: RoutePlan, model: str, url: str, *, local_tools: tuple[str, ...] | None = None) -> str:
    alias = model.partition("/")[0]
    return json.dumps(
        {
            "model": model,
            "small_model": model,
            "enabled_providers": [alias],
            "autoupdate": False,
            **({"permission": {"*": "deny", **dict.fromkeys(local_tools, "ask")}} if local_tools is not None else {}),
            "provider": {
                alias: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Raven",
                    "options": {"baseURL": url, "apiKey": "{env:" + AUTH_VARIABLE + "}"},
                    "models": {
                        plan.client_model: {
                            "name": plan.client_model,
                            "limit": {"context": plan.context_window_tokens, "output": plan.max_output_tokens},
                        }
                    },
                }
            },
        }
    )
