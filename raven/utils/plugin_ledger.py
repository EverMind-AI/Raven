"""Read the PlugHub install ledger without importing the plugin market."""

from __future__ import annotations

import json
import re
from pathlib import Path

from loguru import logger

from raven.home import get_config_path

_WARNED: set[tuple[str, ...]] = set()
_MAX_WARNED = 256
_LedgerSnapshot = tuple[tuple[str, int, int, int, int], ...]
_OWNED_CACHE: dict[tuple[str, _LedgerSnapshot], frozenset[str]] = {}
_MAX_OWNED_CACHE = 8


def _warn_once(key: tuple[str, ...], message: str, *args: object) -> None:
    if key in _WARNED:
        return
    if len(_WARNED) >= _MAX_WARNED:
        _WARNED.clear()
    _WARNED.add(key)
    logger.warning(message, *args)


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
    path: Path | None = None
    try:
        path = ledger_path(catalog_id, root)
        data = json.loads(path.read_text(encoding="utf-8"))
    except LedgerIdError:
        return None
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        where = str(path) if path is not None else catalog_id
        _warn_once(
            ("unreadable", where, type(e).__name__, str(e)),
            "plughub: unreadable ledger for '{}' ({})",
            catalog_id,
            e,
        )
        return None
    if not isinstance(data, dict):
        where = str(path) if path is not None else catalog_id
        _warn_once(("malformed", where), "plughub: malformed ledger for '{}' (expected object)", catalog_id)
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


def _ledger_snapshot(root: Path) -> _LedgerSnapshot:
    if not root.is_dir():
        return ()
    try:
        paths = sorted(root.glob("*.json"))
    except OSError:
        return ()
    snapshot: list[tuple[str, int, int, int, int]] = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            snapshot.append((path.name, -1, -1, -1, -1))
            continue
        snapshot.append((path.name, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino))
    return tuple(snapshot)


def _owned_servers_for(root: Path, expected: set[str]) -> tuple[frozenset[str], bool]:
    ledgers = read_ledgers(root)
    owned: set[str] = set()
    for catalog_id, led in ledgers.items():
        pieces = led.get("pieces")
        if not isinstance(pieces, list):
            if pieces is not None:
                _warn_once(
                    ("pieces", str(root), catalog_id),
                    "plughub: malformed ledger pieces for '{}' (expected list)",
                    catalog_id,
                )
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
    return frozenset(owned), set(ledgers) == expected


def _owned_servers(root: Path) -> frozenset[str]:
    snapshot = _ledger_snapshot(root)
    key = (str(root), snapshot)
    cached = _OWNED_CACHE.get(key)
    if cached is not None:
        return cached
    expected = {Path(name).stem for name, *_ in snapshot}
    owned, complete = _owned_servers_for(root, expected)
    if not complete:
        return owned
    if len(_OWNED_CACHE) >= _MAX_OWNED_CACHE:
        _OWNED_CACHE.clear()
    _OWNED_CACHE[key] = owned
    return owned


def stamp_catalog_sources(servers: dict, root: Path | None = None) -> dict:
    """Copy of raw ``mcpServers`` with ``source="catalog"`` recovered from the ledgers."""
    root = _plugins_dir() if root is None else root
    owned = _owned_servers(root)
    return {n: {**c, "source": "catalog"} if n in owned and isinstance(c, dict) else c for n, c in servers.items()}


__all__ = [
    "LedgerIdError",
    "ledger_path",
    "read_ledger",
    "read_ledgers",
    "stamp_catalog_sources",
    "validate_catalog_id",
]
