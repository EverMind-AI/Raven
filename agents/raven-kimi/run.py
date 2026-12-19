#!/usr/bin/env python
"""Host-side launcher for the Kimi ACP server.

Kimi is Raven's own maintenance agent: it diagnoses, debugs, fixes, refines
and configures Raven itself, in a process of its own that survives the host
Raven being stopped or restarted. It renders this folder's config.json (host
LLM inheritance, state root pinned, the agent's identity seeded into the
workspace) and serves the installed raven's own ``raven acp``, so every turn
runs through the same assembly door as the host's TUI and gateway. stdout
belongs to the protocol; every diagnostic goes to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from raven.config import product_render as render
from raven.contracts.path_policy import WORKSPACE_DEFAULT_SENTINEL

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "config.json"
SOUL = HERE / "soul.md"
SOUL_RELATIVE = Path("agent_memory") / "profile" / "soul.md"

PRODUCT = "raven-kimi"


def env_value(name: str) -> str | None:
    """This product's settings lookup: the process environment, then ``.env``."""
    return render.env_value(name, env_file=HERE / ".env")


def state_root() -> Path:
    """Everything this product persists lands here, never in this folder."""
    return render.product_state_root(PRODUCT, override=env_value("KIMI_STATE_ROOT"))


def log(message: str) -> None:
    """Record a diagnostic without contaminating the protocol stream."""
    print(message, file=sys.stderr, flush=True)


def seed_soul(workspace: Path) -> None:
    """Write this product's identity as the workspace's ``soul.md``.

    Kimi replaces the host identity: its work is on Raven itself, from
    outside the host's own turn, and the identity says so. Regenerated on
    every launch; an operator's own lines go in ``soul.local.md``.
    """
    generate = getattr(render, "write_generated", None)
    text = SOUL.read_text(encoding="utf-8")
    if generate is None:
        render.seed_once(workspace / SOUL_RELATIVE, lambda: text)
        log("[run] soul.md: this raven predates regenerated prompts; seeded once, never refreshed")
        return
    try:
        generate(
            workspace / SOUL_RELATIVE,
            text,
            owner=PRODUCT,
            notify=lambda message: log(f"[run] {message}"),
        )
    except (OSError, UnicodeDecodeError) as exc:
        raise SystemExit(f"error: cannot regenerate soul.md: {exc}") from exc


def render_config(source: Path) -> Path:
    """Write a copy of ``source`` with the host LLM inherited, under the state root."""
    config = json.loads(source.read_text(encoding="utf-8"))
    host = render.host_config()

    if inherit_web := getattr(render, "inherit_web_vendors", None):
        if carried := inherit_web(config, host, lookup=env_value):
            log(f"[run] web: vendor keys from the host ({', '.join(carried)})")

    defaults = config.setdefault("agents", {}).setdefault("defaults", {})
    for key in ("model", "provider", "reasoningEffort"):
        defaults.pop(key, None)
    config.pop("providers", None)
    config.pop("routing", None)
    taken = render.inherit_llm(config, host)
    if not taken:
        explain = getattr(render, "inherit_refusal", None)
        reason = f" ({explain(config, host)})" if explain else ""
        raise SystemExit(
            f"error: configure a model provider in the host Raven settings before starting Kimi{reason}"
        )
    log(f"[run] llm: inherited from the host ({taken})")

    root = state_root()
    configured = str(defaults.get("workspace") or "").strip()
    if configured and configured != WORKSPACE_DEFAULT_SENTINEL:
        # An explicit path is the operator's own placement call, honoured
        # verbatim (relative paths resolve under the state root).
        workspace = Path(configured).expanduser()
        if not workspace.is_absolute():
            workspace = (root / workspace).resolve()
    else:
        # The engine's Agent home must sit OUTSIDE the host Agent home; the
        # shared placement helper answers that. KIMI_ACP_HOME overrides.
        workspace = render.product_acp_home(PRODUCT, override=env_value("KIMI_ACP_HOME"))
    defaults["workspace"] = str(workspace)

    root.mkdir(parents=True, exist_ok=True)
    seed_soul(workspace)
    render.sweep_stale_renders(root)
    return render.write_rendered(config, root)


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve Kimi over ACP on stdio.")
    parser.add_argument("--acp", action="store_true", help="serve ACP on stdio (the only hosting)")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args()

    rendered = render_config(Path(args.config).resolve())
    log(f"[run] serve {sys.executable} -m raven acp (config {rendered})")
    argv = [sys.executable, "-m", "raven", "acp", "--config", str(rendered)]
    if sys.platform == "win32":
        raise SystemExit(subprocess.call(argv))
    os.execv(sys.executable, argv)
    raise AssertionError("unreachable: execv does not return")


if __name__ == "__main__":
    sys.exit(main())
