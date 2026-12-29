"""The skill hub as an engine: search and detail against the hub; install into and remove from the local pool.

The four operations behind the ``skillhub.*`` RPC methods and behind a plugin
install that carries a skill (``raven.market.install``), together with the
archive safety rules -- member allow-list, size caps, staging directory and
lock -- that make a hub download safe to unpack. Failures are
:class:`SkillHubRequestError` (a request the caller can correct, or a hub answer
that names the problem) and :class:`SkillHubUnavailableError` (raven's own fault or an
unreachable hub); the RPC surface translates them into its own vocabulary.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tempfile
import time
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from loguru import logger

from raven.config.loader import load_config
from raven.config.raven import SKILL_HUB_ENDPOINT
from raven.skill_hub import usage
from raven.skill_hub.audit import INSTALL_META, write_install_meta
from raven.skill_hub.client import ALLOWED_SUFFIXES, MAX_ZIP_ENTRY_BYTES, MAX_ZIP_TOTAL_BYTES
from raven.skill_hub.locking import InstallLockError, install_lock
from raven.utils.paths import safe_path_segment


class SkillHubError(Exception):
    """A hub operation that did not complete; ``data`` names what, for the caller's report."""

    def __init__(self, message: str, *, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.data = data or {}


class SkillHubRequestError(SkillHubError):
    """The request or the hub's answer is at fault, and the caller can act on it (-32602 on the wire)."""


class SkillHubUnavailableError(SkillHubError):
    """Raven's own failure, or a hub that could not be reached (-32603 on the wire)."""


MARKER = ".skillhub.json"


_TIMEOUT = 20.0


# A skill is documentation plus a few scripts. The caps are what separates that
# from a zip bomb: refuse rather than fill the user's disk.
_MAX_ZIP_BYTES = 20 * 1024 * 1024


_MAX_UNPACKED_BYTES = MAX_ZIP_TOTAL_BYTES


_MAX_MEMBERS = 2000


# A metadata response is a page of records; a hub that answers with 400 MB of
# JSON would otherwise be buffered whole into the gateway process.
_MAX_JSON_BYTES = 8 * 1024 * 1024


# Total wall clock for one download. httpx's timeout is per-read, so without this
# a hub can hold the transaction open one byte at a time.
_DOWNLOAD_DEADLINE = 180.0


# An install lock older than this outlived any download the deadline allows, so
# its holder is gone rather than slow.
_LOCK_STALE_S = 2 * _DOWNLOAD_DEADLINE


def _base_url() -> str:
    from raven.security.urls import HubTrustError, hub_endpoint

    try:
        return hub_endpoint(
            os.environ.get("RAVEN_SKILLHUB_URL"),
            SKILL_HUB_ENDPOINT,
            what="RAVEN_SKILLHUB_URL",
        )
    except HubTrustError as exc:
        raise SkillHubRequestError(str(exc)) from exc


def _skills_dir() -> Path:
    return Path(load_config().workspace_path) / "skills"


def _usage_root() -> Path:
    """Where the cumulative searched/used counts live: beside the pool."""
    return _skills_dir().parent


def _assert_inside(path: Path, boundary: Path, *, what: str) -> None:
    """Refuse a path that is a symbolic link or leaves the boundary it was built from.

    A project can hold a link where a skill directory belongs, and following
    one would write into -- or delete from -- a directory the caller never
    named. Re-checked at the point of use, because the link can appear after
    the first check.
    """
    if path.is_symlink():
        raise SkillHubRequestError(
            f"{what} is a symbolic link; project skills must be real directories inside the project",
            data={"path": str(path), "boundary": str(boundary)},
        )
    try:
        real = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise SkillHubRequestError(f"{what} could not be resolved: {exc}", data={"path": str(path)}) from exc
    if not real.is_relative_to(boundary):
        raise SkillHubRequestError(
            f"{what} points outside {boundary}",
            data={"path": str(path), "boundary": str(boundary)},
        )


def _project_skills_root(project_dir: str) -> tuple[Path, Path]:
    """The .agents/skills directory of a project the caller named, and its boundary.

    Absolute and existing, for the reason fs.dirs requires it: a relative path
    would resolve against the gateway's own working directory and pick a project
    nobody chose. The user-level ~/.agents tree is refused because project
    skills are never read from it -- an install there would look like it
    worked and never load. Neither level under the project may be a symbolic
    link or resolve outside it: an install unpacks beside this directory and a
    removal deletes from it.
    """
    raw = (project_dir or "").strip()
    if not raw:
        raise SkillHubRequestError("project_dir is required to install into a project", data={"scope": "project"})
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise SkillHubRequestError(f"project_dir must be absolute, got {raw!r}", data={"scope": "project"})
    try:
        if not p.is_dir():
            raise SkillHubRequestError(f"project_dir is not an existing directory: {raw}", data={"scope": "project"})
        resolved = p.resolve()
    except OSError as exc:
        raise SkillHubRequestError(f"project_dir unreadable: {exc}", data={"scope": "project"}) from exc
    if resolved == Path.home().resolve():
        raise SkillHubRequestError(
            "the user-level ~/.agents tree is not a project; name a repository directory instead",
            data={"project_dir": str(resolved)},
        )
    agents = resolved / ".agents"
    skills = agents / "skills"
    _assert_inside(agents, resolved, what="the project's .agents directory")
    _assert_inside(skills, resolved, what="the project's .agents/skills directory")
    return skills, resolved


def _install_root(scope: str, project_dir: str) -> tuple[Path, Path | None]:
    """The directory one install lands in, and the boundary it may not leave."""
    if scope == "project":
        return _project_skills_root(project_dir)
    if scope == "global":
        return _skills_dir(), None
    raise SkillHubRequestError(f"unknown install scope {scope!r}", data={"scope": scope})


def _refresh_pool(agent_loop_factory) -> None:
    """Drop the running loop's skill cache so the new directory is visible now.

    The registry has a file watcher, but it is not guaranteed to have fired by
    the time the client re-reads ``ext.list`` right after an install -- which
    would show the user an install that apparently did nothing.
    """
    if agent_loop_factory is None:
        return
    try:
        loop = agent_loop_factory()
        catalog = getattr(getattr(loop, "context", None), "skills", None)
        if catalog is not None:
            catalog.invalidate_skill_cache()
    except Exception:  # best effort: a stale cache is not worth failing the install
        pass


def _bundle_skill_dir(bundle: Path) -> Path | None:
    """The stamped skill directory inside a cached ``<slug>@<version>`` bundle."""
    if bundle.is_symlink():
        return None
    try:
        if (bundle / INSTALL_META).is_file():
            return bundle
        entries = [p for p in bundle.iterdir() if not p.name.startswith(".")]
    except OSError:
        return None
    if (
        len(entries) == 1
        and entries[0].is_dir()
        and not entries[0].is_symlink()
        and (entries[0] / INSTALL_META).is_file()
    ):
        return entries[0]
    return None


def _bundle_skill_name(skill_dir: Path) -> str | None:
    """The catalog name a bundle's ``SKILL.md`` gives it, or None when it has none."""
    try:
        from raven.memory_engine import build_skill_meta

        meta = build_skill_meta(skill_dir, "hub", always_enabled=False)
    except Exception:
        return None
    return meta.name if meta is not None and meta.name else None


def _index_bundles(root: Path, out: dict[str, dict]) -> None:
    """Add use_skill's bundle cache to the installed index."""
    hub_root = root / "hub"
    try:
        bundles = sorted(hub_root.iterdir(), key=lambda path: path.name)
    except OSError:
        return
    for bundle in bundles:
        if bundle.name.startswith(".") or "@" not in bundle.name or not bundle.is_dir():
            continue
        skill_dir = _bundle_skill_dir(bundle)
        if skill_dir is None:
            continue
        name = _bundle_skill_name(skill_dir)
        if name is None:
            continue
        try:
            data = json.loads((skill_dir / INSTALL_META).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        entry = {"name": name, "path": str(skill_dir)}
        keys = [
            data.get("hub_id"),
            data.get("id"),
            data.get("skill_id"),
            data.get("slug"),
            bundle.name.split("@", 1)[0],
        ]
        for value in keys:
            if isinstance(value, str) and value:
                out[value] = entry


def _installed_hit(raw: dict, installed: dict[str, dict]) -> dict | None:
    candidates: list[str] = []
    for value in (raw.get("id"), raw.get("skill_id"), raw.get("slug")):
        text = str(value or "").strip()
        if text:
            candidates.extend((text, safe_path_segment(text)))
    for candidate in candidates:
        hit = installed.get(candidate)
        if hit is not None:
            return hit
    return None


def _installed_index() -> dict[str, dict]:
    """Map hub id, skill_id and slug to the local directory that came from it."""
    out: dict[str, dict] = {}
    root = _skills_dir()
    if not root.is_dir():
        return out
    for child in sorted(root.iterdir()):
        marker = child / MARKER
        # A dotted directory is never a skill, and an install in flight has a
        # staging directory here whose marker is already written -- indexing that
        # would answer a concurrent search with a name about to stop existing.
        if child.name.startswith(".") or not child.is_dir() or not marker.is_file():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entry = {"name": child.name, "path": str(child)}
        for key in ("id", "skill_id"):
            value = data.get(key)
            if value:
                out[str(value)] = entry
    _index_bundles(root, out)
    return out


async def _hub_json(path: str, params: dict | None = None) -> Any:
    """One metadata GET against the configured hub, unwrapped.

    Capped and non-redirecting: the endpoint is the operator's own URL, so it has
    no business pointing raven somewhere else, and a metadata body has no reason
    to be larger than a page of records.
    """
    url = f"{_base_url()}{path}"
    try:
        async with asyncio.timeout(_DOWNLOAD_DEADLINE):
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
                async with client.stream("GET", url, params=params) as resp:
                    if 300 <= resp.status_code < 400:
                        raise SkillHubRequestError(
                            "the skill hub redirected a metadata request; point RAVEN_SKILLHUB_URL at the hub itself",
                            data={"url": url},
                        )
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf += chunk
                        if len(buf) > _MAX_JSON_BYTES:
                            raise SkillHubUnavailableError(
                                f"the skill hub sent more than {_MAX_JSON_BYTES} bytes of metadata",
                                data={"url": url},
                            )
                    return _unwrap_body(resp.status_code, bytes(buf))
    except TimeoutError as exc:
        raise SkillHubUnavailableError(
            f"the skill hub did not answer within {_DOWNLOAD_DEADLINE:.0f}s", data={"url": url}
        ) from exc
    except httpx.HTTPError as exc:
        raise SkillHubUnavailableError(f"skill hub unreachable: {exc}", data={"url": url}) from exc


def _unwrap_body(status_code: int, raw: bytes) -> Any:
    """Unwrap the hub's envelope, turning its error codes into RPC errors."""
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise SkillHubUnavailableError("skill hub returned a non-JSON body", data={"status": status_code}) from exc
    if not isinstance(body, dict):
        raise SkillHubUnavailableError("skill hub returned an unexpected body")
    status = body.get("status")
    if status not in (0, None):
        raise SkillHubRequestError(
            str(body.get("error") or "skill hub rejected the request"),
            data={"hub_status": status, "request_id": body.get("requestId")},
        )
    if status_code >= 400:
        raise SkillHubUnavailableError(f"skill hub HTTP {status_code}", data={"body": str(body)[:400]})
    return body.get("result")


def _item(raw: dict, installed: dict[str, dict]) -> dict:
    hit = _installed_hit(raw, installed)
    tags = raw.get("tags")
    return {
        "id": str(raw.get("id") or ""),
        "skill_id": str(raw.get("skill_id") or ""),
        "name": str(raw.get("name") or ""),
        "description": str(raw.get("description") or "")[:400],
        "source": str(raw.get("source") or ""),
        "source_url": str(raw.get("source_url") or ""),
        "category": str(raw.get("category") or ""),
        "quality_score": float(raw.get("quality_score") or 0.0),
        "install_count": int(raw.get("install_count") or 0),
        "github_star": int(raw.get("github_star") or 0),
        "license": str(raw.get("license") or ""),
        "tags": [str(t) for t in tags][:12] if isinstance(tags, list) else [],
        "installed": bool(hit),
        "installed_name": hit["name"] if hit else "",
    }


def _safe_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Members that are safe to extract, with the wrapper directory stripped.

    Rejects absolute paths and ``..`` segments (zip slip) and refuses a zip
    whose uncompressed size or member count is out of proportion to a skill.
    """
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if not infos:
        raise SkillHubRequestError("the downloaded skill archive is empty")
    if len(infos) > _MAX_MEMBERS:
        raise SkillHubRequestError(f"the skill archive has too many files ({len(infos)})")
    total = sum(max(0, i.file_size) for i in infos)
    if total > _MAX_UNPACKED_BYTES:
        raise SkillHubRequestError(f"the skill archive unpacks to {total} bytes, which is too large")
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in Path(name).parts:
            raise SkillHubRequestError(f"the skill archive contains an unsafe path: {info.filename}")
        # zipfile raises a bare RuntimeError for an encrypted member, which would
        # reach the caller as internal_error. A skill nobody can read is a bad
        # answer from the hub, and it is refused as one.
        if info.flag_bits & 0x1:
            raise SkillHubRequestError(f"the skill archive is encrypted: {info.filename}")
    return infos


def _allowed_member(rel: str, info: zipfile.ZipInfo) -> bool:
    """Whether one member is the kind of file a skill is made of.

    Same policy as :mod:`raven.skill_hub.client`, including its choice to skip
    rather than refuse: a stray binary asset should not make an entire skill
    uninstallable. What is skipped is reported back to the caller, so the gap
    between "the archive had 12 files" and "9 landed" is visible rather than
    silent.
    """
    if Path(rel).suffix.lower() not in ALLOWED_SUFFIXES:
        return False
    return info.file_size <= MAX_ZIP_ENTRY_BYTES


def _strip_root(names: list[str]) -> str:
    """The single wrapper directory every hub zip has, or '' when it has none."""
    tops = {n.split("/", 1)[0] for n in names if "/" in n}
    if len(tops) == 1 and all("/" in n for n in names):
        return tops.pop()
    return ""


def _extract(data: bytes, target: Path) -> tuple[list[str], list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = _safe_members(zf)
        names = [i.filename.replace("\\", "/") for i in infos]
        root = _strip_root(names)
        written: list[str] = []
        skipped: list[str] = []
        for info, name in zip(infos, names, strict=True):
            rel = name[len(root) + 1 :] if root else name
            if not rel:
                continue
            dest = (target / rel).resolve()
            if not dest.is_relative_to(target.resolve()):
                raise SkillHubRequestError(f"the skill archive contains an unsafe path: {name}")
            if not _allowed_member(rel, info):
                skipped.append(rel)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            written.append(rel)
    if not any(r.split("/")[-1] == "SKILL.md" for r in written):
        raise SkillHubRequestError("the downloaded archive has no SKILL.md, so it is not a skill")
    return sorted(written), sorted(skipped)


def _safe_name(name: str) -> str:
    cleaned = "".join(c for c in name.strip() if c.isalnum() or c in "-_.")
    cleaned = cleaned.lstrip(".") or "skill"
    return cleaned[:80]


async def _fetch_capped(url: str, *, check, params: dict | None = None, what: str = "the download") -> tuple:
    """GET with a hard ceiling on bytes and on elapsed time.

    Three properties a plain ``client.get`` does not have:

    * streamed, so the size cap is a refusal rather than a measurement taken
      once the oversized body is already in memory;
    * a total deadline, because ``httpx.Timeout`` is per-operation -- a hub
      trickling one byte per read holds the handler (and, through a plugin's
      skill piece, the whole install transaction) open indefinitely;
    * redirects followed by hand. With ``follow_redirects=True`` a URL that
      passed ``check`` can 302 anywhere, which erases the check; each hop is
      validated first.
    """
    from raven.security.urls import MAX_REDIRECTS, HubTrustError, redirect_target

    buf = bytearray()
    target = url
    try:
        async with asyncio.timeout(_DOWNLOAD_DEADLINE):
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
                for _ in range(MAX_REDIRECTS + 1):
                    async with client.stream("GET", target, params=params) as resp:
                        location = resp.headers.get("location") if 300 <= resp.status_code < 400 else None
                        if location is None:
                            ctype = resp.headers.get("content-type", "")
                            if resp.status_code < 400:
                                async for chunk in resp.aiter_bytes():
                                    buf += chunk
                                    if len(buf) > _MAX_ZIP_BYTES:
                                        raise SkillHubRequestError(
                                            f"{what} exceeded {_MAX_ZIP_BYTES} bytes and was stopped",
                                            data={"url": target},
                                        )
                            return resp.status_code, ctype, bytes(buf)
                    target = redirect_target(target, location, check=check, what=what)
                    params = None
        raise SkillHubRequestError(f"{what} redirected more than {MAX_REDIRECTS} times")
    except HubTrustError as exc:
        raise SkillHubRequestError(str(exc)) from exc
    except TimeoutError as exc:
        raise SkillHubUnavailableError(
            f"{what} did not finish within {_DOWNLOAD_DEADLINE:.0f}s", data={"url": url}
        ) from exc
    except httpx.InvalidURL as exc:
        # Not an HTTPError, so it would otherwise escape as internal_error: the
        # hub handed back something that is not a usable URL at all.
        raise SkillHubRequestError(f"{what} is not a usable URL: {exc}", data={"url": target}) from exc
    except httpx.HTTPError as exc:
        raise SkillHubUnavailableError(f"skill download failed: {exc}", data={"url": target}) from exc


def _marker_owner(marker: Path) -> str:
    try:
        return str(json.loads(marker.read_text(encoding="utf-8")).get("id") or "")
    except (OSError, ValueError):
        return ""


@contextmanager
def _install_lock(root: Path, name: str, *, guard=None):
    """Serialise installs and removals of one skill name across processes."""
    try:
        with install_lock(root, name, stale_s=_LOCK_STALE_S, guard=guard):
            yield
    except InstallLockError as exc:
        raise SkillHubRequestError(str(exc), data={"name": name}) from exc


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def search(
    *,
    text: str = "",
    category: str = "",
    tags: str = "",
    min_score: float | None = None,
    page: int = 1,
    limit: int = 24,
) -> dict:
    # ``/skills/search``, not ``/skills``: the latter is a fixed semantic top-10
    # that ignores every filter, while this one paginates the whole corpus and
    # honours category / tags / min_score.
    query: dict[str, Any] = {"page": page, "limit": limit}
    if text:
        query["q"] = text
    if category:
        query["category"] = category
    if tags:
        query["tags"] = tags
    if min_score is not None:
        query["min_score"] = min_score
    result = await _hub_json("/openapi/v1/skills/search", query)
    if not isinstance(result, dict):
        result = {}
    raw_items = result.get("items")
    installed = await asyncio.to_thread(_installed_index)
    items = [_item(r, installed) for r in (raw_items or []) if isinstance(r, dict)]
    # The hub ranks query results by relevance and ignores sort params, so
    # order each page by score here; the stable sort keeps relevance as the
    # tiebreak.
    items.sort(key=lambda i: i.get("quality_score") or 0.0, reverse=True)
    await asyncio.to_thread(usage.record_searched, [i["id"] or i["skill_id"] for i in items], root=_usage_root())
    return {
        "items": items,
        "total": int(result.get("total") or len(items)),
        "page": int(result.get("page") or page),
        "limit": int(result.get("limit") or limit),
        "base_url": _base_url(),
    }


async def detail(skill_id: str) -> dict:
    raw = await _hub_json(f"/openapi/v1/skills/{quote(skill_id, safe='')}") or {}
    if not isinstance(raw, dict):
        raise SkillHubUnavailableError("skill hub returned an unexpected detail body")
    installed = await asyncio.to_thread(_installed_index)
    out = _item(raw, installed)
    files = raw.get("files")
    sub = raw.get("subscores") if isinstance(raw.get("subscores"), dict) else {}
    flags = sub.get("flags")
    out.update(
        {
            "files": [str(f) for f in files][:200] if isinstance(files, list) else [],
            "skill_md": str(raw.get("skill_md") or "")[:20000],
            "body_tokens": int(raw.get("body_tokens") or 0),
            "subscores": {
                "utility": int(sub.get("utility") or 0),
                "robustness": int(sub.get("robustness") or 0),
                "safety": int(sub.get("safety") or 0),
                "flags": [str(f) for f in flags][:12] if isinstance(flags, list) else [],
            },
        }
    )
    return out


async def install(
    skill_id: str,
    *,
    scope: str = "global",
    project_dir: str = "",
    overwrite: bool = False,
    agent_loop_factory=None,
    if_absent: bool = False,
) -> dict:
    """Download one hub skill and unpack it into the pool the scope names.

    ``scope`` picks the pool: ``global`` is the workspace pool every session
    reads, ``project`` is ``<project_dir>/.agents/skills``. ``overwrite`` allows
    replacing a directory this entry does not own -- a hand-written skill, or
    another hub entry under the same name -- which the caller sets only when the
    user asked for it.

    ``if_absent`` refuses when the directory already exists instead of upgrading
    it. The plugin transaction passes it: a rollback there deletes the skill
    directory, so the transaction must only ever be undoing something it created
    -- otherwise a hostile catalogue entry naming a skill the user already had
    turns a failed install into deletion of their work.
    """
    hub_id = quote(skill_id, safe="")
    detail = await _hub_json(f"/openapi/v1/skills/{hub_id}") or {}
    if not isinstance(detail, dict) or not detail.get("name"):
        raise SkillHubRequestError("skill not found on the hub", data={"id": skill_id})

    from raven.security.urls import HubTrustError, require_public_https

    url = f"{_base_url()}/openapi/v1/skills/{hub_id}/download"
    # Redirects are expected here (the hub hands the bytes to a CDN), so they are
    # followed -- but every hop has to pass the same check as a zip_url would.
    status, ctype, data = await _fetch_capped(
        url, params={"source": "raven"}, check=require_public_https, what="the skill download"
    )
    if status >= 400:
        raise SkillHubUnavailableError(f"skill download failed with HTTP {status}")
    if "json" in ctype:
        # Contract per the hub's OpenAPI: a presigned URL instead of the bytes.
        # The hub picks that URL, so it is checked before raven follows it.
        meta = _unwrap_body(status, data) or {}
        zip_url = meta.get("zip_url") if isinstance(meta, dict) else None
        if not zip_url:
            raise SkillHubUnavailableError("skill download returned neither a zip nor a zip_url")
        try:
            require_public_https(str(zip_url), what="the hub's zip_url")
        except HubTrustError as exc:
            raise SkillHubRequestError(str(exc)) from exc
        status, _, data = await _fetch_capped(str(zip_url), check=require_public_https, what="the skill download")
        if status >= 400:
            raise SkillHubUnavailableError(f"skill download failed with HTTP {status}")

    entry_id = str(detail.get("id") or skill_id)
    name = _safe_name(str(detail.get("name")))
    root, boundary = _install_root(scope, project_dir)
    target = root / name
    marker_text = json.dumps(
        {
            "id": entry_id,
            "skill_id": str(detail.get("skill_id") or ""),
            "name": name,
            "source": str(detail.get("source") or ""),
            "hub": _base_url(),
            "installed_at": int(time.time() * 1000),
        },
        ensure_ascii=False,
        indent=1,
    )

    def _write() -> tuple[list[str], list[str], bool]:
        """Check the target, unpack beside it, then swap -- all under the lock.

        Extracting in place would mean deleting a working skill before knowing
        whether its replacement unpacks, so a corrupt download would take the
        installed copy with it. The checks live in here rather than at the caller
        because a check the lock does not cover is a check another install can
        invalidate.
        """

        def _check_boundary() -> None:
            if boundary is None:
                return
            _assert_inside(root, boundary, what="the project skill directory")
            _assert_inside(target, boundary, what=f"the skill directory {name}")

        with _install_lock(root, name, guard=_check_boundary):
            replaced = target.exists()
            if replaced:
                if if_absent:
                    raise SkillHubRequestError(
                        f"a skill named {name} is already installed; remove it before installing this plugin",
                        data={"path": str(target)},
                    )
                # The directory name comes from the hub's `name`, so two entries
                # can claim it, and either pool can already hold a hand-written
                # skill under it. Reinstalling the same entry is an upgrade;
                # anything else is a replacement only the caller may ask for.
                owner = _marker_owner(target / MARKER)
                if owner != entry_id and not overwrite:
                    if not owner:
                        raise SkillHubRequestError(
                            f"a local skill named {name} already exists; enable overwrite to replace it",
                            data={"path": str(target), "name": name, "conflict": True},
                        )
                    raise SkillHubRequestError(
                        f"the skill directory {name} already holds hub entry {owner}; enable overwrite to replace it",
                        data={"path": str(target), "owner": owner, "conflict": True},
                    )

            staging = Path(tempfile.mkdtemp(prefix=f".{name}.new.", dir=root))
            backup: Path | None = None
            try:
                files, skipped = _extract(data, staging)
                (staging / MARKER).write_text(marker_text, encoding="utf-8")
                if target.exists():
                    backup = Path(tempfile.mkdtemp(prefix=f".{name}.old.", dir=root)) / name
                    target.rename(backup)
                try:
                    staging.rename(target)
                except BaseException:
                    if backup is not None:
                        backup.rename(target)
                    raise
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            finally:
                # Only once something is in place. If the swap failed *and* the
                # restore failed too, that backup is the user's only copy of the
                # skill, and deleting it turns a failed upgrade into data loss.
                if backup is not None and target.exists():
                    shutil.rmtree(backup.parent, ignore_errors=True)
                elif backup is not None:
                    logger.error(
                        "skillhub: {} could not be restored after a failed swap; its files are in {}",
                        name,
                        backup,
                    )
            return files, skipped, replaced

    try:
        files, skipped, replaced = await asyncio.to_thread(_write)
    except zipfile.BadZipFile as exc:
        # A hub serving an error page, or a truncated body, is a bad answer -- not
        # a raven fault to report with a traceback.
        raise SkillHubRequestError(f"the download is not a usable zip archive ({exc})", data={"id": skill_id}) from exc
    except OSError as exc:
        raise SkillHubUnavailableError(f"the skill could not be written: {exc}", data={"path": str(target)}) from exc
    await asyncio.to_thread(_refresh_pool, agent_loop_factory)
    write_install_meta(
        target,
        slug=entry_id,
        version=str(detail.get("version") or ""),
        trigger="rpc",
        hub_id=entry_id,
        skill_id=str(detail.get("skill_id") or ""),
    )
    skill_name = _bundle_skill_name(target) or name
    return {
        "name": name,
        "skill_name": skill_name,
        "path": str(target),
        "files": files[:200],
        "skipped": skipped[:200],
        "replaced": replaced,
        "size_bytes": len(data),
        "install_count": int(detail.get("install_count") or 0) + 1,
        "scope": scope,
    }


def _catalogue(root: Path, agent_loop_factory):
    """The skill table the page listed a name from, or None when none can be had.

    The running loop's table first -- that is the one ``ext.list`` read when it
    drew the name the caller is now asking to remove -- else a cold table over
    the same workspace, built the way ``ext.list`` builds its own fallback. The
    point is to answer "which directory is this name" from the same source
    that produced the name, so a lookup here cannot disagree with the listing.
    """
    if agent_loop_factory is not None:
        try:
            loop = agent_loop_factory()
            catalog = getattr(getattr(loop, "context", None), "skills", None)
            if catalog is not None:
                return catalog
        except Exception:  # a broken loop should not make a removal impossible
            pass
    try:
        from raven.memory_engine import LocalSkillCatalog

        return LocalSkillCatalog(root.parent, start_watcher=False)
    except Exception:
        return None


def _bundle_for(root: Path, name: str, agent_loop_factory=None) -> Path | None:
    """The ``<root>/hub/<slug>@<version>`` bundle whose skill is ``name``, or None.

    The skill hub reaches the workspace by two installers with two layouts. The
    one this module drives puts a skill at ``<root>/<name>/`` under ``MARKER``.
    The one the context engine and the ``use_skill`` tool drive caches a whole
    bundle at ``<root>/hub/<slug>@<version>/`` and stamps ``INSTALL_META`` in
    the skill directory inside it.

    The bundle is found from the name's own ``SKILL.md`` path, as the skill
    table records it, not from any directory name: a skill's name is what its
    frontmatter says, and the table keys on that regardless of the folder it
    sits in. That matters twice here. A zip wrapped in a lone ``<skill>/``
    folder is collapsed at install time, so the skill directory carries the
    folder's name; a flat zip is not, so the skill directory *is* the bundle
    and carries ``<slug>@<version>``. Comparing either to the name would miss
    the other. The table's path is right for both.

    Only a stamped directory counts. A folder someone placed under ``hub/`` by
    hand carries no stamp and is left alone, which is the rule ``MARKER``
    already enforces on the other layout.
    """
    hub_root = (root / "hub").resolve()
    catalog = _catalogue(root, agent_loop_factory)
    if catalog is None:
        return None
    try:
        metas = catalog.gather_all_skills()
    except Exception:
        return None
    for meta in metas:
        path = getattr(meta, "path", None)
        if not path:
            continue
        skill_dir = Path(path).parent.resolve()
        if getattr(meta, "name", None) != name and skill_dir.name != name:
            continue
        try:
            top = skill_dir.relative_to(hub_root).parts[0]
        except (ValueError, IndexError):
            continue
        if "@" not in top or not (skill_dir / INSTALL_META).is_file():
            continue
        return hub_root / top
    return None


def _read_json_dict(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _marker_ids(skill_dir: Path) -> set[str]:
    data = _read_json_dict(skill_dir / MARKER)
    values = {str(data.get(key) or "").strip() for key in ("id", "skill_id", "slug")}
    return {value for value in values if value}


def _bundle_ids(bundle: Path) -> set[str]:
    skill_dir = _bundle_skill_dir(bundle)
    if skill_dir is None:
        return set()
    data = _read_json_dict(skill_dir / INSTALL_META)
    values = {str(data.get(key) or "").strip() for key in ("hub_id", "id", "skill_id", "slug")}
    slug = bundle.name.split("@", 1)[0]
    if slug:
        values.add(slug)
    return {value for value in values if value}


def _owned_market_dirs(root: Path, ids: set[str]) -> list[Path]:
    if not ids:
        return []
    try:
        children = sorted(root.iterdir())
    except OSError:
        return []
    owned: list[Path] = []
    seen: set[Path] = set()
    for child in children:
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir() or not (child / MARKER).is_file():
            continue
        try:
            resolved = child.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved.parent != root or resolved in seen:
            continue
        if _marker_ids(resolved) & ids:
            seen.add(resolved)
            owned.append(resolved)
    return owned


async def remove(
    skill_name: str,
    *,
    scope: str = "global",
    project_dir: str = "",
    agent_loop_factory=None,
    include_bundles: bool = True,
) -> dict:
    """Delete one hub-installed skill, whichever installer put it there.

    ``scope`` names the pool the skill is removed from: the workspace pool,
    or one project's ``.agents/skills``. ``include_bundles`` lets the plugin
    rollback delete only the market directory it created, without also removing
    a cached ``use_skill`` bundle that happens to declare the same name.

    A bundle is removed whole, not just its skill directory: the bundle *is*
    the install unit (one zip, one ``<slug>@<version>`` folder, one skill
    inside), and the CLI's ``skill remove`` deletes the same folder. Removal
    does not stop the context engine re-installing the skill on its next
    catalogue hit; that is what ``skill block`` is for, on either surface.
    """
    # Two spellings of the name, one per branch. The market-module layout builds
    # a path from it, so it is sanitised to what a path may hold. The bundle
    # layout is found through the skill table, which keys on the name as the
    # skill declares it -- and a flat bundle with no declared name is keyed by
    # its directory, ``<slug>@<version>``, which the path sanitiser would strip
    # the ``@`` from and never match. That branch is asked with the name as sent.
    name = _safe_name(skill_name)
    if scope == "project":
        root, boundary = _project_skills_root(project_dir)
        target = root / name

        def _delete() -> None:
            # Asked before the lock: taking it creates the pool directory, and a
            # project that never had one must not gain an empty .agents/skills
            # because somebody asked to remove a skill it does not hold.
            if not target.is_dir():
                raise SkillHubRequestError("no such installed skill", data={"name": skill_name, "scope": scope})

            # The lock an install of this name takes, so a swap in flight cannot
            # be deleted underneath it. Every check runs again inside it: the
            # directory the checks above described may have been swapped for a
            # link since, and a check the lock does not cover is a check another
            # install can invalidate.
            def _check_boundary() -> None:
                _assert_inside(root, boundary, what="the project skill directory")
                _assert_inside(target, boundary, what=f"the skill directory {name}")

            with _install_lock(root, name, guard=_check_boundary):
                if not target.is_dir():
                    raise SkillHubRequestError("no such installed skill", data={"name": skill_name, "scope": scope})
                if not (target / MARKER).is_file():
                    raise SkillHubRequestError(
                        "that skill was not installed from the hub, so it is not removed here",
                        data={"name": name, "scope": scope},
                    )
                shutil.rmtree(target)

        await asyncio.to_thread(_delete)
        await asyncio.to_thread(_refresh_pool, agent_loop_factory)
        return {"removed": True, "name": name, "scope": scope}
    if scope != "global":
        raise SkillHubRequestError(f"unknown remove scope {scope!r}", data={"scope": scope})
    root = _skills_dir().resolve()
    target = (root / name).resolve()
    target_is_dir = target.parent == root and target.is_dir()
    bundle = _bundle_for(root, skill_name, agent_loop_factory) if include_bundles and (root / "hub").is_dir() else None
    market_dirs: list[Path] = []
    owner_ids: set[str] = set()
    if bundle is not None:
        owner_ids = _bundle_ids(bundle)
        market_dirs = _owned_market_dirs(root, owner_ids)
    elif target_is_dir and (target / MARKER).is_file():
        market_dirs = [target]
        owner_ids = _marker_ids(target)
    if bundle is None and not market_dirs:
        if target_is_dir:
            raise SkillHubRequestError(
                "that skill was not installed from the hub, so it is not removed here",
                data={"name": name},
            )
        raise SkillHubRequestError("no such installed skill", data={"name": skill_name})

    def _delete_bundle() -> None:
        lock_entries: dict[str, tuple[Path, str]] = {}
        for lock_root, lock_name in [(root, path.name) for path in market_dirs] + (
            [(bundle.parent, bundle.name)] if bundle is not None else []
        ):
            lock_entries.setdefault(str(lock_root / f".{lock_name}.lock"), (lock_root, lock_name))
        with ExitStack() as stack:
            for lock_path in sorted(lock_entries):
                lock_root, lock_name = lock_entries[lock_path]
                stack.enter_context(_install_lock(lock_root, lock_name))
            for path in market_dirs:
                if not (path / MARKER).is_file():
                    raise SkillHubRequestError(
                        "that skill was not installed from the hub, so it is not removed here",
                        data={"name": path.name},
                    )
                if owner_ids and not (_marker_ids(path) & owner_ids):
                    raise SkillHubRequestError(
                        "the skill directory was replaced by a different hub entry before removal",
                        data={"name": path.name},
                    )
            if bundle is not None:
                if not bundle.is_dir():
                    raise SkillHubRequestError("no such installed skill", data={"name": skill_name})
                if owner_ids and not (_bundle_ids(bundle) & owner_ids):
                    raise SkillHubRequestError(
                        "the skill bundle was replaced by a different hub entry before removal",
                        data={"name": bundle.name},
                    )
            for path in market_dirs:
                shutil.rmtree(path)
            if bundle is not None:
                shutil.rmtree(bundle)

    await asyncio.to_thread(_delete_bundle)
    await asyncio.to_thread(_refresh_pool, agent_loop_factory)
    return {"removed": True, "name": skill_name if bundle is not None else name, "scope": scope}


def stats() -> dict:
    """How many distinct hub skills this machine has searched and used."""
    return usage.counts(root=_usage_root())


__all__ = [
    "MARKER",
    "SkillHubError",
    "SkillHubUnavailableError",
    "SkillHubRequestError",
    "detail",
    "install",
    "remove",
    "search",
    "stats",
]
