"""HTTP client for the Skill Hub OpenAPI surface.

Endpoints (uniform envelope ``{error, requestId, status, result}``; a
response is successful only when ``error == "ok"`` and ``status == 0``):

- ``GET /openapi/v1/skills`` — semantic search; ``result.items[]`` metadata.
- ``GET /openapi/v1/skills/{id}`` — full metadata **+ ``skill_md``** (body).
- ``GET /openapi/v1/skills/{id}/download`` — raw zip bytes (NOT enveloped).

Design split (see docs/skill-hub-integration-design.md):

- :meth:`search` → discovery (catalog metadata, no body).
- :meth:`get` → read the body (``skill_md``) for fine-selection / pure-
  instruction execution — a cheap GET, **no download**.
- :meth:`download` / :meth:`install` → fetch the zip (bundled scripts /
  assets) and extract locally — only for skills that ship runnable files.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import stat
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urlencode

import httpx

from raven.skill_hub import usage
from raven.skill_hub.locking import InstallLockError, install_lock
from raven.skill_hub.staging import (
    is_owned_staging_tree,
    remove_staging_tree,
    staged_directory,
)
from raven.utils.paths import safe_path_segment

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S = 2.0
_CACHE_COMPLETE_MARKER = ".complete"
_CACHE_COMPLETE_CONTENT = "complete\n"
_STAGING_STALE_AFTER_S = 24 * 60 * 60
# A Windows sharing violation (an indexer still has a file open) clears if the
# rename is retried. Two waits, then a last attempt. Other errors are not retried.
_PUBLISH_RENAME_ATTEMPTS = 3
_PUBLISH_RENAME_BACKOFF_S = 0.02


def resolve_hub_endpoint(configured: str | None) -> str | None:
    """The base URL for a Hub client: env override, else the configured URL,
    else the shared marketplace; ``None`` when the override is refused.

    Falling back after a refused override would send the turn's text to the
    marketplace the operator was pointing away from, so a bad value disables
    the conversational client for this process instead. The page path refuses
    it outright; here the loop still starts.
    """
    from raven.config.raven import SKILL_HUB_ENDPOINT
    from raven.security.urls import HubTrustError, hub_endpoint

    fallback = (configured or SKILL_HUB_ENDPOINT).rstrip("/")
    try:
        return hub_endpoint(os.environ.get("RAVEN_SKILLHUB_URL"), fallback, what="RAVEN_SKILLHUB_URL")
    except HubTrustError as exc:
        logger.warning("refusing RAVEN_SKILLHUB_URL; Skill Hub retrieval is off for this process: %s", exc)
        return None


def hub_api_key(config: Any) -> str | None:
    """The Bearer token, only when the config also names its endpoint.

    ``endpoint`` carries the shared marketplace as a schema default, so a
    truthy value does not mean the operator chose one. A key written without
    an endpoint belongs to another Hub; carrying it to the fallback would
    disclose it to the marketplace instead.
    """
    if "endpoint" not in getattr(config, "model_fields_set", frozenset()):
        return None
    return getattr(config, "api_key", None)


_MAX_QUERY_STRING_BYTES = 2048
"""Hard cap on the whole query string of a catalog search.

The hub is fronted by a load balancer that answers ``403 Forbidden`` -- not
``414`` -- once the query string passes this many bytes, and ``q`` carries a
retrieval query that can be as long as a user's whole message. Measured against
the deployed hub: 2048 bytes are served, 2049 are refused. Without the cap a
long query does not search on a prefix, it loses discovery outright.
"""
# Defensive limits for untrusted zip extraction. Public because the skillhub RPC
# install path unpacks the same archives and must not drift to a laxer policy.
MAX_ZIP_ENTRY_BYTES = 8 * 1024 * 1024  # 8 MiB per file
MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024  # 64 MiB uncompressed total
ALLOWED_SUFFIXES = {
    # docs / data / config
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".csv",
    ".tsv",
    ".cfg",
    ".ini",
    ".xml",
    ".html",
    ".htm",
    ".sql",
    ".env",
    "",
    # scripts
    ".sh",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".rb",
    ".pl",
    ".lua",
    ".ps1",
    ".bat",
    # inert assets
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".pdf",
}


class SkillHubError(RuntimeError):
    """Hub returned a non-ok envelope or a malformed/unsafe payload."""


def _fit_encoded(text: str, budget: int) -> str:
    """The longest prefix of ``text`` whose URL encoding fits ``budget`` bytes.

    Measured in encoded width rather than characters because the two diverge by
    up to 9x: a CJK character is three UTF-8 bytes and each becomes a three-byte
    ``%XX`` escape, so a character cap sized for ASCII still overruns, and one
    sized for CJK discards most of an ASCII query that would have fit. Cutting
    per character also keeps the result valid UTF-8, which slicing the encoded
    form would not.
    """
    if budget <= 0:
        return ""
    if len(quote_plus(text)) <= budget:
        return text
    kept: list[str] = []
    used = 0
    for ch in text:
        used += len(quote_plus(ch))
        if used > budget:
            break
        kept.append(ch)
    return "".join(kept)


class SkillHubClient:
    def __init__(
        self,
        endpoint: str,
        *,
        api_key: str | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        source: str = "raven",
        cache_dir: Path | None = None,
        usage_root: Path | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = endpoint.rstrip("/")
        self._api_key = api_key
        self._source = source
        self._cache_dir = cache_dir or (Path.home() / ".raven" / "skills" / "hub")
        self._usage_root = usage_root
        self._owns_client = client is None
        self._timeout = httpx.Timeout(timeout_s)
        self._client = client or httpx.AsyncClient(timeout=self._timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _http(self) -> httpx.AsyncClient:
        """The transport, rebuilt if a previous ``aclose`` retired it.

        One instance is shared by the router's Hub source and the read_skill /
        use_skill tools, and ``AgentLoop.close_executor`` closes it on any turn
        that raises -- which the loop then recovers from. Without this the
        holders keep a permanently closed transport and every later Hub call
        fails for the life of the process. An injected client belongs to its
        owner, so it is never replaced.
        """
        if self._owns_client and self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    def _headers(self) -> dict[str, str]:
        h = {"X-Request-ID": uuid.uuid4().hex}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        return h

    # Success markers seen across Hub deployments: ``"ok"`` (per the
    # original spec) and ``"success"`` (dev/aws). ``status == 0`` is the
    # authoritative signal; the string is accepted leniently.
    _OK_TOKENS = frozenset({"ok", "success"})

    @classmethod
    def _result(cls, payload: dict[str, Any]) -> Any:
        """Unwrap the uniform envelope; raise on a non-ok response."""
        if payload.get("error") not in cls._OK_TOKENS or payload.get("status") != 0:
            raise SkillHubError(
                f"hub error={payload.get('error')!r} status={payload.get('status')!r}",
            )
        return payload.get("result", {})

    # ── Discovery (catalog metadata) ────────────────────────────────
    async def search(
        self,
        q: str,
        *,
        category: str | None = None,
        sort: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if category:
            params["category"] = category
        if sort:
            params["sort"] = sort
        # ``q`` last so the budget it gets is what the other params leave over.
        if q:
            budget = _MAX_QUERY_STRING_BYTES - len(urlencode(params)) - len("&q=")
            fitted = _fit_encoded(q, budget)
            if fitted != q:
                logger.debug(
                    "hub search query trimmed to fit the %d-byte query-string cap (%d of %d characters kept)",
                    _MAX_QUERY_STRING_BYTES,
                    len(fitted),
                    len(q),
                )
            if fitted:
                params["q"] = fitted
        r = await self._http().get(
            f"{self._base}/openapi/v1/skills",
            params=params,
            headers=self._headers(),
        )
        r.raise_for_status()
        result = self._result(r.json() or {})
        items = list(result.get("items", []))
        if self._usage_root is not None:
            ids = [str(item.get("id") or item.get("skill_id") or "") for item in items if isinstance(item, dict)]
            await asyncio.to_thread(usage.record_searched, ids, root=self._usage_root)
        return items

    @staticmethod
    def _id_segment(skill_id: str) -> str:
        """A skill id as one path segment.

        Hub ids carry slashes (``openclaw/skills/tag-memory``), which
        interpolate into a URL as extra path segments and reach the server as a
        different route than the one intended.
        """
        return quote(str(skill_id), safe="")

    # ── Read body (skill_md) — no download ──────────────────────────
    async def get(self, skill_id: str) -> dict[str, Any]:
        r = await self._http().get(
            f"{self._base}/openapi/v1/skills/{self._id_segment(skill_id)}",
            headers=self._headers(),
        )
        r.raise_for_status()
        return dict(self._result(r.json() or {}))

    # ── Bundle (zip with scripts/assets) ────────────────────────────
    async def download(self, skill_id: str) -> bytes:
        r = await self._http().get(
            f"{self._base}/openapi/v1/skills/{self._id_segment(skill_id)}/download",
            params={"source": self._source},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.content

    async def install(
        self,
        skill_id: str,
        *,
        prefetched_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Download + safely extract the zip into the local cache.

        Returns ``{slug, version, dir, scripts_dir, skill_md}``. Cache hit
        on ``<slug>@<version>`` skips the re-download.

        ``prefetched_meta`` skips the internal ``self.get(skill_id)``
        round-trip when the caller already has the metadata (``use_skill``
        fetches it first to run the policy on it).
        """
        meta = prefetched_meta if prefetched_meta is not None else await self.get(skill_id)
        slug = meta.get("slug") or meta.get("skill_id") or skill_id
        slug = safe_path_segment(str(slug))
        version = safe_path_segment(str(meta.get("version") or "v0"))
        dest = self._cache_dir / f"{slug}@{version}"
        self._require_cache_dest(dest)
        self._sweep_stale_staging()
        if not self._is_usable_cache_dir(dest):
            data = await self.download(skill_id)
            lock_root = self._cache_dir.resolve(strict=False)
            try:
                with install_lock(lock_root, dest.name):
                    if not self._is_usable_cache_dir(dest):
                        self._extract_into_cache(data, dest)
            except InstallLockError as exc:
                raise SkillHubError(str(exc)) from exc
        root = self._bundle_root(dest)
        scripts = root / "scripts"
        return {
            "slug": slug,
            "version": version,
            "dir": str(root),
            "scripts_dir": str(scripts) if scripts.is_dir() else None,
            "skill_md": meta.get("skill_md", ""),
        }

    @staticmethod
    def _is_usable_cache_dir(dest: Path) -> bool:
        """Whether an already-published directory can serve an install.

        Only the ``complete`` stamp counts. A pre-marker directory, or one
        stamped by a release that accepted a readable ``SKILL.md`` as proof,
        may have crashed after writing that file (often the archive's first
        entry) and before the scripts and assets, so it is a one-time miss:
        the caller downloads the bundle again and replaces it.
        """
        try:
            return (dest / _CACHE_COMPLETE_MARKER).read_text(encoding="utf-8") == _CACHE_COMPLETE_CONTENT
        except (OSError, UnicodeDecodeError):
            return False

    def _sweep_stale_staging(self) -> None:
        """Remove staging trees a crashed install left behind.

        Only a tree carrying the client's marker is owned by the client, so a
        user's own ``.staging-*`` directory is kept whatever it holds. A
        marked tree is removed even when it has no ``bundle`` child, covering
        a crash before extraction and leftovers after the bundle was renamed
        out. The registry already ignores marked staging trees, so an
        abandoned tree only occupies disk. Only trees older than
        ``_STAGING_STALE_AFTER_S`` are removed, which keeps a tree another
        process is still extracting. A locked tree is left for a later pass
        with its marker intact, and an unconfirmed marker probe never
        deletes the tree.
        """
        try:
            entries = list(self._cache_dir.iterdir())
        except OSError:
            return
        cutoff = time.time() - _STAGING_STALE_AFTER_S
        for entry in entries:
            if not is_owned_staging_tree(entry, self._cache_dir):
                continue
            try:
                if entry.is_symlink() or not entry.is_dir() or entry.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            with contextlib.suppress(OSError):
                remove_staging_tree(entry)

    @staticmethod
    def _rename_when_free(src: Path, dst: Path) -> None:
        """Rename a directory, waiting out a Windows sharing violation.

        ``Path.rename`` raises ``PermissionError`` while any file under the
        directory is open. Retrying at once does not give an indexer time to
        drop that handle. Any other ``OSError`` (the destination already
        exists) is left to the caller.
        """
        delay = _PUBLISH_RENAME_BACKOFF_S
        for attempt in range(_PUBLISH_RENAME_ATTEMPTS):
            try:
                src.rename(dst)
                return
            except PermissionError:
                if attempt + 1 == _PUBLISH_RENAME_ATTEMPTS:
                    raise
                time.sleep(delay)
                delay *= 2

    def _surface_published_skill_md(self, dest: Path, *, temp_dir: Path | None = None) -> None:
        """Rewrite the published SKILL.md so a SKILL.md-only watcher sees it.

        The file is written under ``.staging-*`` and the directory is then
        renamed into place. On Windows that rename reports the directory, not
        ``SKILL.md``, and the registry ignores the staging path, so ``hub``
        is never invalidated. Replacing the file with the same bytes emits a
        ``SKILL.md`` event at the published path. A sharing violation must
        not fail an install that has already published the bundle.
        """
        skill_md = self._bundle_root(dest) / "SKILL.md"
        try:
            mode = stat.S_IMODE(skill_md.stat().st_mode)
            data = skill_md.read_bytes()
        except OSError:
            return
        refreshed: Path | None = None
        try:
            fd, name = tempfile.mkstemp(prefix=".skill-md-", dir=temp_dir or self._cache_dir)
            refreshed = Path(name)
            os.close(fd)
            refreshed.write_bytes(data)
            with contextlib.suppress(OSError):
                os.chmod(refreshed, mode)
            refreshed.replace(skill_md)
        except OSError:
            if refreshed is not None:
                with contextlib.suppress(OSError):
                    refreshed.unlink(missing_ok=True)

    def _require_cache_dest(self, dest: Path) -> None:
        """Refuse a destination that resolves outside the Hub cache.

        ``dest`` is built from hub-supplied ``slug`` and ``version``, and a
        replacement moves whatever is already there aside and deletes it with
        the staging tree. Containment is checked on the resolved path so a
        symlink planted inside the cache cannot redirect that deletion.
        """
        try:
            resolved = dest.resolve(strict=False)
            cache = self._cache_dir.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise SkillHubError(f"unsafe skill cache path: {dest!r}") from exc
        if not resolved.is_relative_to(cache):
            raise SkillHubError(f"unsafe skill cache path: {dest!r}")

    def _extract_into_cache(self, zip_bytes: bytes, dest: Path) -> None:
        """Extract aside and rename into place, so a failed extraction never
        reaches ``dest``. The staging tree is marked complete before the
        rename. A ``dest`` that another install completed is kept; anything
        else in the way is moved aside and replaced."""
        self._require_cache_dest(dest)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        with staged_directory(self._cache_dir) as tmp:
            staging = tmp / "bundle"
            self._safe_extract(zip_bytes, staging)
            (staging / _CACHE_COMPLETE_MARKER).write_text(_CACHE_COMPLETE_CONTENT, encoding="utf-8")
            # ``rmdir`` only removes an empty directory, so it cannot delete a
            # bundle that a concurrent install has just published.
            with contextlib.suppress(OSError):
                dest.rmdir()
            try:
                self._rename_when_free(staging, dest)
            except OSError:
                # A concurrent install got there first, or an incomplete
                # directory is in the way.
                if self._is_usable_cache_dir(dest):
                    return
                stale = tmp / "stale"
                with contextlib.suppress(OSError):
                    self._rename_when_free(dest, stale)
                try:
                    self._rename_when_free(staging, dest)
                except OSError:
                    if not self._is_usable_cache_dir(dest):
                        raise
                    return
            self._surface_published_skill_md(dest, temp_dir=tmp)

    @staticmethod
    def _bundle_root(dest: Path) -> Path:
        """Resolve the real skill directory inside the extracted bundle.

        Hub zips wrap the whole skill in a single ``<skill>/`` directory, so
        ``SKILL.md`` / ``scripts/`` live one level below ``dest``. Collapse
        that lone wrapper; a flat zip (multiple top-level entries, or any
        top-level file) keeps ``dest`` as the root.
        """
        try:
            entries = [p for p in dest.iterdir() if not p.name.startswith(".")]
        except OSError:
            return dest
        if len(entries) == 1 and entries[0].is_dir():
            return entries[0]
        return dest

    @staticmethod
    def _safe_extract(zip_bytes: bytes, dest: Path) -> None:
        """Extract a zip, hard-rejecting path traversal and skipping
        otherwise-unsafe entries (disallowed type / oversized) rather than
        failing the whole bundle — one stray asset shouldn't make an entire
        skill uninstallable."""
        dest.mkdir(parents=True, exist_ok=True)
        total = 0
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                name = info.filename
                if name.endswith("/"):
                    continue
                target = (dest / name).resolve()
                # Path traversal is a security boundary, never tolerated.
                # Use Path containment (not string prefix + "/"): on Windows the
                # separator is "\\", so a hardcoded "/" never matches and every
                # entry would be wrongly rejected as unsafe.
                if not target.is_relative_to(dest.resolve()):
                    raise SkillHubError(f"unsafe zip path: {name!r}")
                if Path(name).suffix.lower() not in ALLOWED_SUFFIXES:
                    logger.warning("skipping disallowed file in skill zip: %r", name)
                    continue
                if info.file_size > MAX_ZIP_ENTRY_BYTES:
                    logger.warning("skipping oversized file in skill zip: %r", name)
                    continue
                if total + info.file_size > MAX_ZIP_TOTAL_BYTES:
                    raise SkillHubError("zip uncompressed total too large")
                total += info.file_size
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info))


__all__ = [
    "ALLOWED_SUFFIXES",
    "MAX_ZIP_ENTRY_BYTES",
    "MAX_ZIP_TOTAL_BYTES",
    "SkillHubClient",
    "SkillHubError",
]
