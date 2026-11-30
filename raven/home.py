"""Where raven keeps everything.

One environment variable and one default, and no machinery import -- only
the layout paper this module implements (``contracts/path_policy``): it
answers an address, not a question about configuration. It sits in the
kernel set because the kernel has to find its own settings -- a raven-core wheel
that could not locate ``config.json`` without the config shelf would not be the
closure it claims to be -- and because the answer steers the installer, the node
runtime lookup, the trace directory, the cron store and the serve state file
alike, which is more consumers than any one shelf should own.

``raven.config.loader`` re-exports all three names, so the shelves and the
entrances keep reading them from where they always have.

The sub-agent role flag sits here for the same reason: it says whose home a
process answers for (``raven.ops.connections`` reads it to pick the owner's
machine list), so every shelf has to reach it, and this is the one module they
all may import. ``raven.agent.subagent.role`` re-exports it.
"""

from __future__ import annotations

import os
from pathlib import Path

from raven.contracts.path_policy import CONFIG_FILENAME, DEFAULT_HOME_DIRNAME, HOME_ENV_VAR

__all__ = [
    "SUBAGENT_ENV_VAR",
    "SUBAGENT_NAME_ENV_VAR",
    "get_config_path",
    "is_subagent_process",
    "oauth_home",
    "raven_home",
    "set_config_path",
    "subagent_name",
    "subagent_role_env",
]

#: Set by a caller that runs against a config file of its own (tests, and a
#: second instance). Wins over the environment and the default.
_current_config_path: Path | None = None


def set_config_path(path: Path) -> None:
    """Point every later read at ``path`` instead of the resolved default."""
    global _current_config_path
    _current_config_path = path


def raven_home() -> Path:
    """The directory raven keeps everything in.

    ``RAVEN_HOME`` decides where config.json, the cron store and every runtime
    subdirectory live, the same way it steers the installer, the node runtime
    lookup, the tracing directory and the serve state file.
    """
    home = os.environ.get(HOME_ENV_VAR, "").strip()
    return Path(home).expanduser() if home else Path.home() / DEFAULT_HOME_DIRNAME


def oauth_home() -> Path:
    """Where every OAuth provider's credentials live, without touching the disk.

    The one definition of that path: ``config.paths.oauth_dir`` is the config
    shelf's name for it and the redaction pass asks for it here, so a store
    that moves moves both readers with it. It cannot live in the config shelf
    instead, because the shelf already imports the redaction pass -- a
    definition asked of it would close that pair into a cycle.
    """
    return raven_home() / "oauth"


def get_config_path() -> Path:
    """The configuration file raven reads and writes."""
    if _current_config_path:
        return _current_config_path
    return raven_home() / CONFIG_FILENAME


#: Set by the host on a child it launches to act as a sub-agent; read only for
#: truth, so a config ``env`` entry of "0" is the way back to a full registry
#: (that map is merged after the host's, and so wins).
SUBAGENT_ENV_VAR = "RAVEN_SUBAGENT"


def is_subagent_process() -> bool:
    """Whether the host launched this process to serve as a sub-agent."""
    return os.environ.get(SUBAGENT_ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on")


def subagent_role_env() -> dict[str, str]:
    """What the host overlays on a child it launches to answer as a sub-agent.

    Written next to the reader above rather than beside the other environment
    builders: the two are one contract, and a variable named in two files is one
    rename away from a child that is told nothing and silently keeps the full
    registry -- the failure this exists to close, and one no error reports.
    """
    return {SUBAGENT_ENV_VAR: "1"}


#: The roster row a sub-agent process serves as. Written by ``raven acp
#: --as-subagent``, never by ``subagent_role_env``: the products under
#: ``agents/`` run with the role and no name, and their prompt face is pinned.
SUBAGENT_NAME_ENV_VAR = "RAVEN_SUBAGENT_NAME"


def subagent_name() -> str:
    """The roster name this process serves under, or "" when it serves under none.

    Read only while the role is on. The name says which sub-agent this is, so a
    process handed back its full registry (the role switched off) is not a
    sub-agent and must not introduce itself as one.

    The value is what the environment says, checked against nothing: the write
    path validates it, and ``raven.home`` is part of the kernel, which may not
    import ``raven.config`` to check it again. Each reader resolves it with
    ``canonical_subagent_name``, so an unknown value reads as unnamed instead of
    reaching the prompt or the handshake.
    """
    if not is_subagent_process():
        return ""
    return os.environ.get(SUBAGENT_NAME_ENV_VAR, "").strip()
