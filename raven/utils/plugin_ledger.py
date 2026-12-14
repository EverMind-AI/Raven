"""Read the PlugHub install ledger without importing the plugin market."""

from __future__ import annotations

import json
import re
from pathlib import Path

from loguru import logger

from raven.home import get_config_path


def _plugins_dir() -> Path:
    return get_config_path().parent / "plugins"


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class LedgerIdError(ValueError):
    """The catalogue id could not be used as a filename."""


def validate_catalog_id(catalog_id: str) -> str:
    """Return the id unchanged, or raise :class:`LedgerIdError`."""
    if not _ID_RE.match(catalog_id or ""):
        raise LedgerIdError(f"not a usable catalog id: {catalog_id!r}")
    return catalog_id


def ledger_path(catalog_id: str, root: Path | None = None) -> Path:
    validate_catalog_id(catalog_id)
    root = _plugins_dir() if root is None else root
    path = root / f"{catalog_id}.json"
    if path.resolve().parent != root.resolve():
        raise LedgerIdError(f"catalog id escapes the ledger directory: {catalog_id!r}")
    return path


def read_ledger(catalog_id: str, root: Path | None = None) -> dict | None:
    """The ledger for ``catalog_id``, or None when there is not one."""
    try:
        data = json.loads(ledger_path(catalog_id, root).read_text(encoding="utf-8"))
    except LedgerIdError:
        return None
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.warning("plughub: unreadable ledger for '{}' ({})", catalog_id, e)
        return None
    if not isinstance(data, dict):
        logger.warning("plughub: malformed ledger for '{}' (expected object)", catalog_id)
        return None
    return data


def read_ledgers(root: Path | None = None) -> dict[str, dict]:
    """All ledgers, keyed by catalog id."""
    out: dict[str, dict] = {}
    root = _plugins_dir() if root is None else root
    if not root.is_dir():
        return out
    for p in sorted(root.glob("*.json")):
        led = read_ledger(p.stem, root)
        if isinstance(led, dict):
            out[p.stem] = led
    return out


def stamp_catalog_sources(servers: dict, root: Path | None = None) -> dict:
    """Copy of raw ``mcpServers`` with ``source="catalog"`` recovered from the ledgers."""
    owned = set()
    for catalog_id, led in read_ledgers(root).items():
        if not isinstance(led, dict):
            continue
        pieces = led.get("pieces")
        if not isinstance(pieces, list):
            if pieces is not None:
                logger.warning("plughub: malformed ledger pieces for '{}' (expected list)", catalog_id)
            continue
        for record in pieces:
            if not isinstance(record, dict) or record.get("kind") != "mcp":
                continue
            server = record.get("server")
            if isinstance(server, str) and server:
                owned.add(server)
                continue
            config_key = record.get("config_key")
            if isinstance(config_key, str):
                for prefix in ("tools.mcpServers.", "tools.mcp_servers."):
                    if config_key.startswith(prefix):
                        server_name = config_key[len(prefix) :]
                        if server_name:
                            owned.add(server_name)
                        break
    return {
        n: {**c, "source": "catalog"} if n in owned and isinstance(c, dict) else c
        for n, c in servers.items()
    }


__all__ = [
    "LedgerIdError",
    "ledger_path",
    "read_ledger",
    "read_ledgers",
    "stamp_catalog_sources",
    "validate_catalog_id",
]
