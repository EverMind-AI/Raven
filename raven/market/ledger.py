"""Install ledger — one JSON file per PlugHub-installed plugin.

The ledger is what makes a multi-piece install reversible: it records the
exact pieces the transaction landed (config key, credentials path, skill
directory), so uninstall replays it in reverse and never guesses. It is
also the provenance oracle: a PlugHub install writes a ledger, so a config
entry with a ledger -> "market", without -> "manual".

Layout (``~/.raven/plugins/<catalog_id>.json``):

    {
      "catalog_id": "notion", "catalog_version": "1.2.0",
      "installed_at": "2026-08-05T12:00:00Z",
      "pieces": [
        {"kind": "mcp", "server": "notion"},
        {"kind": "skill", "name": "notion-usage"}
      ]
    }
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from raven.utils import plugin_ledger as _ledger
from raven.utils.atomic_io import atomic_replace
from raven.utils.plugin_ledger import LedgerIdError, validate_catalog_id


def _plugins_dir() -> Path:
    from raven.config.paths import get_runtime_subdir

    return get_runtime_subdir("plugins")


def ledger_path(catalog_id: str) -> Path:
    return _ledger.ledger_path(catalog_id, _plugins_dir())


def read_ledger(catalog_id: str) -> dict | None:
    """The ledger for ``catalog_id``, or None when there is not one.

    An id that cannot name a file provably has no ledger, so it answers None
    rather than raising: a ledger read is a question ("did PlugHub install
    this?"), and the answer for a hand-written server name -- which is never
    used as a filename -- is no, not an error about a term the user never used.
    """
    return _ledger.read_ledger(catalog_id, _plugins_dir())


def read_ledgers() -> dict[str, dict]:
    """All ledgers, keyed by catalog id."""
    return _ledger.read_ledgers(_plugins_dir())


def stamp_catalog_sources(servers: dict) -> dict:
    """Copy of raw ``mcpServers`` with ``source="catalog"`` recovered from the ledgers.

    A PlugHub install made before the ``source`` marker existed has a ledger but
    no marker; without this it would load as "host" and expand host env.
    """
    return _ledger.stamp_catalog_sources(servers, _plugins_dir())


def write_ledger(catalog_id: str, catalog_version: str, pieces: list[dict]) -> None:
    path = ledger_path(catalog_id)
    data = {
        "catalog_id": catalog_id,
        "catalog_version": catalog_version,
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pieces": pieces,
    }
    atomic_replace(path, json.dumps(data, ensure_ascii=False, indent=2))


def delete_ledger(catalog_id: str) -> None:
    ledger_path(catalog_id).unlink(missing_ok=True)


__all__ = [
    "LedgerIdError",
    "delete_ledger",
    "ledger_path",
    "read_ledger",
    "read_ledgers",
    "stamp_catalog_sources",
    "validate_catalog_id",
    "write_ledger",
]
