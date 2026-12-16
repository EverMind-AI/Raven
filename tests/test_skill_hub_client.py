"""Unit tests for SkillHubClient bundle handling: nested-wrapper resolution
and lenient zip extraction (skip unsafe entries, hard-reject traversal)."""

from __future__ import annotations

import io
import os
import shutil
import zipfile
from pathlib import Path

import httpx
import pytest

from raven.skill_hub.client import SkillHubClient, SkillHubError, resolve_hub_endpoint
from raven.skill_hub.staging import STAGING_MARKER, is_hub_staging_path, remove_staging_tree


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return buf.getvalue()


# ── _bundle_root ─────────────────────────────────────────────────────


def test_bundle_root_collapses_single_wrapper_dir(tmp_path: Path) -> None:
    # Hub zips wrap everything under one <skill>/ directory.
    inner = tmp_path / "tmux"
    (inner / "scripts").mkdir(parents=True)
    (inner / "SKILL.md").write_text("x")
    assert SkillHubClient._bundle_root(tmp_path) == inner


def test_bundle_root_flat_zip_stays_at_dest(tmp_path: Path) -> None:
    (tmp_path / "SKILL.md").write_text("x")
    (tmp_path / "scripts").mkdir()
    assert SkillHubClient._bundle_root(tmp_path) == tmp_path


def test_bundle_root_ignores_hidden_entries(tmp_path: Path) -> None:
    inner = tmp_path / "skill"
    inner.mkdir()
    (tmp_path / ".DS_Store").write_text("")
    assert SkillHubClient._bundle_root(tmp_path) == inner


# ── _safe_extract ────────────────────────────────────────────────────


def test_safe_extract_writes_allowed_files(tmp_path: Path) -> None:
    SkillHubClient._safe_extract(
        _zip({"SKILL.md": "body", "scripts/run.sh": "echo hi"}),
        tmp_path,
    )
    assert (tmp_path / "SKILL.md").read_text() == "body"
    assert (tmp_path / "scripts" / "run.sh").read_text() == "echo hi"


def test_safe_extract_skips_disallowed_not_fails(tmp_path: Path) -> None:
    # One stray file must not make the whole skill uninstallable.
    SkillHubClient._safe_extract(
        _zip({"SKILL.md": "body", "templates/weird.xyz": "junk"}),
        tmp_path,
    )
    assert (tmp_path / "SKILL.md").exists()
    assert not (tmp_path / "templates" / "weird.xyz").exists()


def test_safe_extract_allows_common_assets(tmp_path: Path) -> None:
    SkillHubClient._safe_extract(
        _zip({"logo.svg": "<svg/>", "page.html": "<html/>", "tool.js": "x"}),
        tmp_path,
    )
    assert (tmp_path / "logo.svg").exists()
    assert (tmp_path / "page.html").exists()
    assert (tmp_path / "tool.js").exists()


def test_safe_extract_rejects_path_traversal(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.md", "owned")
    with pytest.raises(SkillHubError, match="unsafe zip path"):
        SkillHubClient._safe_extract(buf.getvalue(), tmp_path)


# ── transport reuse after aclose ──────────────────────────────────────


@pytest.mark.asyncio
async def test_search_rebuilds_the_transport_after_aclose(monkeypatch: pytest.MonkeyPatch) -> None:
    # AgentLoop.close_executor() closes this client on any turn that raises,
    # while the router's Hub source and the read_skill / use_skill tools keep
    # holding the same instance -- so a closed transport used to make every
    # later Hub call fail for the life of the process.
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"error": "ok", "status": 0, "result": {"items": [{"id": "1"}]}})

    real_async_client = httpx.AsyncClient

    def _mock_async_client(**kwargs: object) -> httpx.AsyncClient:
        return real_async_client(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client)

    client = SkillHubClient("https://hub.example")
    assert await client.search("tmux") == [{"id": "1"}]

    await client.aclose()
    assert client._client.is_closed

    assert await client.search("tmux") == [{"id": "1"}]
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_an_injected_transport_is_never_replaced() -> None:
    injected = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    client = SkillHubClient("https://hub.example", client=injected)

    await injected.aclose()
    await client.aclose()

    assert client._http() is injected


# ── install with metadata already in hand ───────────────────────────


@pytest.mark.asyncio
async def test_install_with_prefetched_metadata_does_not_fetch_the_detail_again(tmp_path: Path) -> None:
    """``use_skill`` fetches the detail metadata to run the safety policy on it,
    then hands that same metadata to ``install``. A second detail request would
    install against metadata the policy never saw; only the bundle is fetched."""
    paths: list[str] = []
    bundle = _zip({"SKILL.md": "---\nname: foo\n---\nbody\n"})

    def _handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=bundle)
        return httpx.Response(200, json={"error": "ok", "status": 0, "result": {"slug": "other", "version": "v9"}})

    client = SkillHubClient(
        "https://hub.example",
        cache_dir=tmp_path,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    info = await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1", "skill_md": "body"})

    assert paths == ["/openapi/v1/skills/foo/download"]
    assert (info["slug"], info["version"]) == ("foo", "v1")


@pytest.mark.asyncio
async def test_install_refuses_while_the_bundle_lock_is_held(tmp_path: Path) -> None:
    """The bundle cache and ``skillhub.remove`` share one lock per slug@version,
    so a remove cannot delete the bundle while an install is publishing it."""
    bundle = _zip({"SKILL.md": "---\nname: foo\n---\nbody\n"})
    paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example",
        cache_dir=tmp_path,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    lock = tmp_path / ".foo@v1.lock"
    lock.mkdir()

    with pytest.raises(SkillHubError, match="already running"):
        await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1", "skill_md": "body"})

    assert paths == ["/openapi/v1/skills/foo/download"]
    assert not (tmp_path / "foo@v1").exists()
    assert lock.is_dir()

    lock.rmdir()
    info = await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1", "skill_md": "body"})
    assert (info["slug"], info["version"]) == ("foo", "v1")
    assert (tmp_path / "foo@v1").is_dir()


# ── resolve_hub_endpoint ────────────────────────────────────────────


def test_no_override_uses_the_configured_endpoint_then_the_shared_one(monkeypatch) -> None:
    monkeypatch.delenv("RAVEN_SKILLHUB_URL", raising=False)

    assert resolve_hub_endpoint("https://hub.internal.test") == "https://hub.internal.test"
    assert resolve_hub_endpoint(None) == "https://skillhub.evermind.ai"


def test_a_valid_override_wins_over_the_configured_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "https://staging.hub.test/")

    assert resolve_hub_endpoint("https://hub.internal.test") == "https://staging.hub.test"


def test_an_invalid_override_disables_the_client_rather_than_falling_back(monkeypatch) -> None:
    """The operator pointed away from the shared marketplace; falling back to
    it would send the turn text to the destination they were avoiding."""
    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "http://10.9.9.9:8080")

    assert resolve_hub_endpoint("https://hub.internal.test") is None
    assert resolve_hub_endpoint(None) is None


@pytest.mark.parametrize(
    ("bad_bundle", "error"),
    [
        (b"<html>gateway error</html>", zipfile.BadZipFile),
        (_zip({"SKILL.md": "x", "../evil.sh": "x"}), SkillHubError),
    ],
    ids=["not-a-zip", "rejected-midway"],
)
async def test_failed_install_is_not_served_from_cache(
    tmp_path: Path, bad_bundle: bytes, error: type[Exception]
) -> None:
    responses = [bad_bundle, _zip({"SKILL.md": "x", "scripts/run.sh": "x"})]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=responses.pop(0)))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))
    meta = {"slug": "foo", "version": "v1"}

    with pytest.raises(error):
        await client.install("foo", prefetched_meta=meta)
    assert list(tmp_path.iterdir()) == []

    info = await client.install("foo", prefetched_meta=meta)

    assert info["scripts_dir"] == str(tmp_path / "foo@v1" / "scripts")
    assert [p.name for p in tmp_path.iterdir()] == ["foo@v1"]


async def test_staging_dir_is_hidden_from_skill_registry_during_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    cache_dir = tmp_path / "skills" / "hub"
    registry = SkillRegistry(tmp_path)
    seen_during_extract: list[str] = []
    routed_during_extract: list[str | None] = []

    def _failing_extract(zip_bytes: bytes, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "SKILL.md").write_text("---\nname: staging-skill\ndescription: x\n---\nbody\n")
        seen_during_extract.extend(s.name for s in registry.list_all() if s.source == "hub")
        routed_during_extract.append(registry.resolve_source_for_path(dest / "SKILL.md"))
        raise SkillHubError("simulated failure after partial write")

    monkeypatch.setattr(SkillHubClient, "_safe_extract", staticmethod(_failing_extract))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"zip"))
    client = SkillHubClient("https://hub.example", cache_dir=cache_dir, client=httpx.AsyncClient(transport=transport))

    with pytest.raises(SkillHubError, match="simulated failure"):
        await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert seen_during_extract == []
    assert routed_during_extract == [None]
    assert [s.name for s in registry.list_all() if s.source == "hub"] == []
    assert list(cache_dir.iterdir()) == []


async def test_install_recovers_legacy_empty_cache_dir(tmp_path: Path) -> None:
    (tmp_path / "foo@v1").mkdir()
    downloads = 0
    bundle = _zip({"SKILL.md": "x", "scripts/run.sh": "x"})

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )
    meta = {"slug": "foo", "version": "v1"}

    info = await client.install("foo", prefetched_meta=meta)
    assert downloads == 1
    assert info["scripts_dir"] == str(tmp_path / "foo@v1" / "scripts")

    cached = await client.install("foo", prefetched_meta=meta)
    assert downloads == 1
    assert cached["scripts_dir"] == str(tmp_path / "foo@v1" / "scripts")


async def test_install_replaces_a_legacy_partial_cache_dir(tmp_path: Path) -> None:
    partial = tmp_path / "foo@v1"
    (partial / "scripts").mkdir(parents=True)
    (partial / "scripts" / "run.sh").write_text("half-written")
    downloads = 0
    bundle = _zip({"SKILL.md": "---\nname: foo\n---\nbody\n", "scripts/run.sh": "echo hi"})

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )
    meta = {"slug": "foo", "version": "v1"}

    info = await client.install("foo", prefetched_meta=meta)

    assert downloads == 1
    assert info["scripts_dir"] == str(tmp_path / "foo@v1" / "scripts")
    assert (tmp_path / "foo@v1" / "scripts" / "run.sh").read_text() == "echo hi"
    assert (tmp_path / "foo@v1" / ".complete").is_file()

    cached = await client.install("foo", prefetched_meta=meta)
    assert downloads == 1
    assert cached["scripts_dir"] == str(tmp_path / "foo@v1" / "scripts")


@pytest.mark.parametrize("marker", [None, "legacy\n"], ids=["unmarked", "legacy-stamp"])
async def test_install_replaces_a_legacy_bundle_that_only_has_a_skill_md(tmp_path: Path, marker: str | None) -> None:
    """A pre-marker install can crash after SKILL.md (often the archive's
    first entry) and before scripts/assets, so a readable SKILL.md is not
    proof of completeness: every unmarked or legacy-stamped directory is a
    one-time miss and the bundle is downloaded again."""
    legacy = tmp_path / "foo@v1"
    legacy.mkdir()
    (legacy / "SKILL.md").write_text("half-written\n")
    if marker is not None:
        (legacy / ".complete").write_text(marker)
    bundle = _zip({"SKILL.md": "fresh\n", "scripts/run.sh": "echo hi"})
    downloads = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )
    meta = {"slug": "foo", "version": "v1"}

    info = await client.install("foo", prefetched_meta=meta)

    assert downloads == 1
    assert (legacy / "SKILL.md").read_text() == "fresh\n"
    assert (legacy / "scripts" / "run.sh").read_text() == "echo hi"
    assert (legacy / ".complete").read_text() == "complete\n"
    assert info["scripts_dir"] == str(legacy / "scripts")

    cached = await client.install("foo", prefetched_meta=meta)

    assert downloads == 1
    assert cached["scripts_dir"] == str(legacy / "scripts")


async def test_install_replaces_a_complete_looking_legacy_bundle_once(tmp_path: Path) -> None:
    """The stamp is the completeness proof, not a file-set guess: a legacy
    directory that happens to contain SKILL.md and scripts is still replaced
    the first time this release sees it."""
    legacy = tmp_path / "foo@v1"
    (legacy / "scripts").mkdir(parents=True)
    (legacy / "SKILL.md").write_text("old\n")
    (legacy / "scripts" / "run.sh").write_text("old\n")
    bundle = _zip({"SKILL.md": "new\n", "scripts/run.sh": "new\n"})
    downloads = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )
    meta = {"slug": "foo", "version": "v1"}

    await client.install("foo", prefetched_meta=meta)

    assert downloads == 1
    assert (legacy / "SKILL.md").read_text() == "new\n"
    assert (legacy / "scripts" / "run.sh").read_text() == "new\n"
    assert (legacy / ".complete").read_text() == "complete\n"

    await client.install("foo", prefetched_meta=meta)

    assert downloads == 1


async def test_a_complete_stamp_is_a_cache_hit_without_a_download(tmp_path: Path) -> None:
    complete = tmp_path / "foo@v1"
    complete.mkdir()
    (complete / "SKILL.md").write_text("body\n")
    (complete / ".complete").write_text("complete\n")
    downloads = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=b"unexpected")

    client = SkillHubClient(
        "https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )

    info = await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert downloads == 0
    assert info["dir"] == str(complete)


async def test_install_keeps_a_traversal_version_inside_the_cache(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    escape = tmp_path / "escape"
    escape.mkdir()
    (escape / "keep.txt").write_text("keep\n")
    bundle = _zip({"SKILL.md": "safe\n"})
    downloads = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=cache, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )

    # Version "x" creates ``cache/foo@x``; the traversal version below is
    # flattened to ``foo@x_.._.._escape`` and stays a sibling of it.
    await client.install("foo", prefetched_meta={"slug": "foo", "version": "x"})
    info = await client.install("foo", prefetched_meta={"slug": "foo", "version": "x/../../escape"})

    assert downloads == 2
    assert (escape / "keep.txt").read_text() == "keep\n"
    assert not (escape / "SKILL.md").exists()
    assert Path(info["dir"]).resolve().is_relative_to(cache.resolve())
    assert sorted(p.name for p in cache.iterdir()) == ["foo@x", "foo@x_.._.._escape"]


async def test_install_sanitizes_a_backslash_slug(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n")
    bundle = _zip({"SKILL.md": "safe\n"})
    downloads = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        return httpx.Response(200, content=bundle)

    client = SkillHubClient(
        "https://hub.example", cache_dir=cache, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    )

    info = await client.install("foo", prefetched_meta={"slug": "..\\..\\outside", "version": "v1"})

    assert downloads == 1
    assert (outside / "keep.txt").read_text() == "keep\n"
    assert Path(info["dir"]).resolve().is_relative_to(cache.resolve())
    assert [p.name for p in cache.iterdir()] == [".._.._outside@v1"]


def test_extract_refuses_a_destination_outside_the_cache(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n")
    client = SkillHubClient("https://hub.example", cache_dir=cache)

    with pytest.raises(SkillHubError, match="unsafe skill cache path"):
        client._extract_into_cache(_zip({"SKILL.md": "safe\n"}), outside)

    assert [p.name for p in outside.iterdir()] == ["keep.txt"]
    assert (outside / "keep.txt").read_text() == "keep\n"
    assert not cache.exists()


@pytest.mark.skipif(os.name != "posix", reason="symlink creation needs privileges on Windows")
def test_extract_refuses_a_cache_symlink_that_points_outside(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n")
    dest = cache / "foo@v1"
    dest.symlink_to(outside, target_is_directory=True)
    client = SkillHubClient("https://hub.example", cache_dir=cache)

    with pytest.raises(SkillHubError, match="unsafe skill cache path"):
        client._extract_into_cache(_zip({"SKILL.md": "safe\n"}), dest)

    assert (outside / "keep.txt").read_text() == "keep\n"
    assert dest.is_symlink()


async def test_install_sweeps_only_stale_staging_dirs(tmp_path: Path) -> None:
    import os
    import time

    from raven.skill_hub import client as client_mod

    stale = tmp_path / ".staging-dead"
    (stale / "bundle").mkdir(parents=True)
    (stale / "bundle" / "SKILL.md").write_text("half-written")
    (stale / STAGING_MARKER).write_text("skillhub-staging\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(stale, (old, old))
    live = tmp_path / ".staging-live"
    (live / "bundle").mkdir(parents=True)
    (live / "bundle" / "SKILL.md").write_text("being extracted")
    (live / STAGING_MARKER).write_text("skillhub-staging\n")
    published = tmp_path / ".staging-foo@v1"
    published.mkdir()
    (published / "SKILL.md").write_text("published")
    os.utime(published, (old, old))
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert not stale.exists()
    assert (live / "bundle" / "SKILL.md").read_text() == "being extracted"
    assert (published / "SKILL.md").read_text() == "published"
    assert (tmp_path / "foo@v1" / "SKILL.md").read_text() == "body\n"


async def test_install_sweep_keeps_stale_non_client_staging_dir(tmp_path: Path) -> None:
    import time

    from raven.skill_hub import client as client_mod

    notes = tmp_path / ".staging-notes"
    notes.mkdir()
    (notes / "SKILL.md").write_text("user skill\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(notes, (old, old))
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert (notes / "SKILL.md").read_text() == "user skill\n"
    assert (tmp_path / "foo@v1" / "SKILL.md").read_text() == "body\n"


async def test_install_sweep_keeps_stale_user_staging_dir_with_bundle_child(tmp_path: Path) -> None:
    import time

    from raven.skill_hub import client as client_mod

    notes = tmp_path / ".staging-notes"
    (notes / "bundle").mkdir(parents=True)
    (notes / "bundle" / "SKILL.md").write_text("user skill\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(notes, (old, old))
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert (notes / "bundle" / "SKILL.md").read_text() == "user skill\n"
    assert (tmp_path / "foo@v1" / "SKILL.md").read_text() == "body\n"


async def test_install_sweep_removes_stale_empty_marked_staging_dir(tmp_path: Path) -> None:
    import time

    from raven.skill_hub import client as client_mod

    empty = tmp_path / ".staging-empty"
    empty.mkdir()
    (empty / STAGING_MARKER).write_text("skillhub-staging\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(empty, (old, old))
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert not empty.exists()
    assert (tmp_path / "foo@v1" / "SKILL.md").read_text() == "body\n"


async def test_install_sweep_removes_stale_marked_staging_dir_with_only_temp_file(tmp_path: Path) -> None:
    import time

    from raven.skill_hub import client as client_mod

    leftovers = tmp_path / ".staging-published"
    leftovers.mkdir()
    (leftovers / STAGING_MARKER).write_text("skillhub-staging\n")
    (leftovers / ".skill-md-abc123").write_text("SKILL.md body")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(leftovers, (old, old))
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert not leftovers.exists()
    assert (tmp_path / "foo@v1" / "SKILL.md").read_text() == "body\n"


async def test_sweep_keeps_marker_when_child_removal_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from raven.memory_engine.skill_local.registry import SkillRegistry
    from raven.skill_hub import client as client_mod

    cache_dir = tmp_path / "skills" / "hub"
    stale = cache_dir / ".staging-dead"
    locked = stale / "bundle"
    locked.mkdir(parents=True)
    skill_md = locked / "SKILL.md"
    skill_md.write_text("---\nname: partial\ndescription: x\n---\nbody\n")
    (stale / STAGING_MARKER).write_text("skillhub-staging\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(stale, (old, old))
    real_rmtree = shutil.rmtree

    def _locked_rmtree(path, *args, **kwargs) -> None:
        if Path(path) == locked:
            return
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _locked_rmtree)
    bundle = _zip({"SKILL.md": "body\n"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=cache_dir, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert (stale / STAGING_MARKER).is_file()
    registry = SkillRegistry(tmp_path)
    assert all(not skill.path.is_relative_to(stale) for skill in registry.list_all())
    assert registry.resolve_source_for_path(skill_md) is None

    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    client._sweep_stale_staging()
    assert not stale.exists()
    assert sorted(p.name for p in cache_dir.iterdir()) == ["foo@v1"]


def test_extract_cleanup_keeps_marker_when_removal_fails_partway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from raven.memory_engine.skill_local.registry import SkillRegistry
    from raven.skill_hub import client as client_mod

    cache_dir = tmp_path / "skills" / "hub"
    dest = cache_dir / "foo@v1"
    real_rmtree = shutil.rmtree
    locked: list[Path] = []

    def _locked_rmtree(path, *args, **kwargs) -> None:
        candidate = Path(path)
        if candidate.name == "bundle" and candidate.parent.name.startswith(".staging-"):
            locked.append(candidate)
            return
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _locked_rmtree)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("SKILL.md", "---\nname: partial\ndescription: x\n---\nbody\n")
        zf.writestr("../escape.md", "owned")
    client = SkillHubClient("https://hub.example", cache_dir=cache_dir)

    with pytest.raises(SkillHubError, match="unsafe zip path"):
        client._extract_into_cache(buf.getvalue(), dest)

    assert len(locked) == 1
    staging = locked[0].parent
    assert (staging / STAGING_MARKER).is_file()
    registry = SkillRegistry(tmp_path)
    assert [s.name for s in registry.list_all() if s.source == "hub"] == []
    assert registry.resolve_source_for_path(staging / "bundle" / "SKILL.md") is None

    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(staging, (old, old))
    client._sweep_stale_staging()
    assert not staging.exists()


def test_remove_staging_tree_restores_marker_when_rmdir_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / ".staging-empty"
    staging.mkdir()
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    real_rmdir = Path.rmdir

    def _rmdir_fails(self: Path) -> None:
        if self == staging:
            raise PermissionError(13, "directory locked")
        real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", _rmdir_fails)

    remove_staging_tree(staging)

    assert (staging / STAGING_MARKER).is_file()


def test_remove_staging_tree_keeps_marker_when_root_probe_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = tmp_path / ".staging-locked"
    staging.mkdir()
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    real_is_dir = Path.is_dir

    def _probe_denied(self: Path, *args, **kwargs) -> bool:
        if self == staging:
            raise PermissionError(13, "probe denied")
        return real_is_dir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", _probe_denied)

    remove_staging_tree(staging)

    assert (staging / STAGING_MARKER).is_file()


def test_remove_staging_tree_keeps_marker_when_child_probe_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = tmp_path / ".staging-locked"
    locked = staging / "bundle"
    locked.mkdir(parents=True)
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    real_is_dir = Path.is_dir

    def _probe_denied(self: Path, *args, **kwargs) -> bool:
        if self == locked:
            raise PermissionError(13, "probe denied")
        return real_is_dir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", _probe_denied)

    remove_staging_tree(staging)

    assert (staging / STAGING_MARKER).is_file()
    assert real_is_dir(locked)


def test_sweep_keeps_staging_tree_when_removal_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from raven.skill_hub import client as client_mod

    stale = tmp_path / ".staging-dead"
    stale.mkdir()
    (stale / STAGING_MARKER).write_text("skillhub-staging\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(stale, (old, old))

    def _removal_raises(root: Path) -> None:
        raise PermissionError(13, "cleanup denied")

    monkeypatch.setattr(client_mod, "remove_staging_tree", _removal_raises)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._sweep_stale_staging()

    assert (stale / STAGING_MARKER).is_file()


@pytest.mark.skipif(os.name != "posix", reason="symlink creation needs privileges on Windows")
def test_remove_staging_tree_skips_symlink(tmp_path: Path) -> None:
    target = tmp_path / ".staging-target"
    target.mkdir()
    (target / "keep.txt").write_text("keep\n")
    link = tmp_path / ".staging-link"
    link.symlink_to(target, target_is_directory=True)

    remove_staging_tree(link)

    assert (target / "keep.txt").read_text() == "keep\n"
    assert link.is_symlink()


async def test_extract_keeps_concurrent_winner_on_rename_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "foo@v1"
    bundle = _zip({"SKILL.md": "x", "scripts/run.sh": "x"})
    real_rename = Path.rename

    def _racy_rename(self: Path, target: Path) -> Path:
        if target == dest:
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "SKILL.md").write_text("winner")
            (dest / ".complete").write_text("complete\n")
            raise FileExistsError("already published by concurrent install")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _racy_rename)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(bundle, dest)
    assert (dest / "SKILL.md").read_text() == "winner"


async def test_extract_propagates_rename_error_when_no_winner_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "foo@v1"
    bundle = _zip({"SKILL.md": "x"})
    real_rename = Path.rename

    def _failing_rename(self: Path, target: Path) -> Path:
        if target == dest:
            raise OSError("rename failed")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _failing_rename)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    with pytest.raises(OSError, match="rename failed"):
        client._extract_into_cache(bundle, dest)
    assert not dest.exists()


async def test_extract_cleanup_keeps_bundle_published_just_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "foo@v1"
    dest.mkdir()
    real_rmdir, real_rmtree = Path.rmdir, shutil.rmtree

    def _publish_winner(target: object) -> None:
        if Path(str(target)) == dest:
            (dest / "SKILL.md").write_text("winner")
            (dest / ".complete").write_text("complete\n")

    def _racy_rmdir(self: Path) -> None:
        _publish_winner(self)
        real_rmdir(self)

    def _racy_rmtree(path, *args, **kwargs) -> None:
        _publish_winner(path)
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(Path, "rmdir", _racy_rmdir)
    monkeypatch.setattr(shutil, "rmtree", _racy_rmtree)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(_zip({"SKILL.md": "loser"}), dest)

    assert (dest / "SKILL.md").read_text() == "winner"
    assert [p.name for p in tmp_path.iterdir()] == ["foo@v1"]


def test_staging_named_skill_outside_hub_cache_stays_visible(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    skill_md = tmp_path / "skills" / ".staging-notes" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: staging-notes\ndescription: x\n---\nbody\n")
    registry = SkillRegistry(tmp_path)

    assert "staging-notes" in [s.name for s in registry.list_all()]
    assert registry.resolve_source_for_path(skill_md) == "workspace"


def test_published_staging_named_bundles_under_hub_stay_visible(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    hub = tmp_path / "skills" / "hub"
    for name in (".staging-notes", ".staging-foo@v1"):
        skill_md = hub / name / "SKILL.md"
        skill_md.parent.mkdir(parents=True)
        skill_md.write_text(f"---\nname: {name}\ndescription: x\n---\nbody\n")
    nested_bundle_skill = hub / ".staging-bar@v1" / "bundle" / "SKILL.md"
    nested_bundle_skill.parent.mkdir(parents=True)
    nested_bundle_skill.write_text("---\nname: staging-bar-bundle\ndescription: x\n---\nbody\n")
    registry = SkillRegistry(tmp_path)

    ids = [skill.id for skill in registry.list_all() if skill.source == "hub"]
    assert "hub/.staging-notes" in ids
    assert "hub/.staging-foo@v1" in ids
    assert "hub/bundle" in ids
    assert registry.resolve_source_for_path(hub / ".staging-notes" / "SKILL.md") == "hub"
    assert registry.resolve_source_for_path(hub / ".staging-foo@v1" / "SKILL.md") == "hub"
    assert registry.resolve_source_for_path(nested_bundle_skill) == "hub"


def test_hub_staging_stale_bundle_stays_hidden(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    hub = tmp_path / "skills" / "hub"
    staging = hub / ".staging-abc"
    stale_skill_md = staging / "stale" / "old-skill" / "SKILL.md"
    stale_skill_md.parent.mkdir(parents=True)
    stale_skill_md.write_text("---\nname: old-skill\ndescription: x\n---\nbody\n")
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    registry = SkillRegistry(tmp_path)

    assert [s.name for s in registry.list_all() if s.source == "hub"] == []
    assert registry.resolve_source_for_path(stale_skill_md) is None


def test_hub_staging_marker_hides_tree_before_bundle_exists(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    hub = tmp_path / "skills" / "hub"
    staging = hub / ".staging-half"
    staging.mkdir(parents=True)
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    partial_skill_md = staging / "SKILL.md"
    partial_skill_md.write_text("---\nname: half\ndescription: x\n---\nbody\n")
    registry = SkillRegistry(tmp_path)

    assert [s.name for s in registry.list_all() if s.source == "hub"] == []
    assert registry.resolve_source_for_path(partial_skill_md) is None


def test_hub_staging_marker_probe_error_stays_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    hub = tmp_path / "skills" / "hub"
    staging = hub / ".staging-half"
    staging.mkdir(parents=True)
    (staging / STAGING_MARKER).write_text("skillhub-staging\n")
    skill_md = staging / "SKILL.md"
    skill_md.write_text("---\nname: half\ndescription: x\n---\nbody\n")
    real_is_file = Path.is_file

    def _probe_denied(self: Path, *args, **kwargs) -> bool:
        if self.name == STAGING_MARKER:
            raise PermissionError(13, "marker probe denied")
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", _probe_denied)
    registry = SkillRegistry(tmp_path)

    assert [s.name for s in registry.list_all() if s.source == "hub"] == []
    assert registry.resolve_source_for_path(skill_md) is None


def test_sweep_skips_staging_tree_when_marker_probe_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from raven.skill_hub import client as client_mod

    notes = tmp_path / ".staging-notes"
    notes.mkdir()
    (notes / "SKILL.md").write_text("user skill\n")
    old = time.time() - client_mod._STAGING_STALE_AFTER_S - 60
    os.utime(notes, (old, old))
    real_is_file = Path.is_file

    def _probe_denied(self: Path, *args, **kwargs) -> bool:
        if self.name == STAGING_MARKER:
            raise PermissionError(13, "marker probe denied")
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", _probe_denied)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._sweep_stale_staging()

    assert (notes / "SKILL.md").read_text() == "user skill\n"
    assert is_hub_staging_path(notes, tmp_path)


def test_user_staging_named_bundle_under_hub_stays_visible(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    hub = tmp_path / "skills" / "hub"
    skill_md = hub / ".staging-notes" / "bundle" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: notes\ndescription: x\n---\nbody\n")
    registry = SkillRegistry(tmp_path)

    ids = [skill.id for skill in registry.list_all() if skill.source == "hub"]
    assert "hub/bundle" in ids
    assert registry.resolve_source_for_path(skill_md) == "hub"


@pytest.mark.asyncio
async def test_install_treats_a_cache_dir_removed_during_the_probe_as_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "foo@v1"
    dest.mkdir()
    real_read_text = Path.read_text
    removed: list[Path] = []

    def _racy_read_text(self: Path, *args, **kwargs):
        # Another installer drops the empty directory as the stamp is read.
        if self == dest / ".complete" and not removed:
            removed.append(self)
            dest.rmdir()
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _racy_read_text)
    bundle = _zip({"SKILL.md": "body"})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bundle))
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path, client=httpx.AsyncClient(transport=transport))

    await client.install("foo", prefetched_meta={"slug": "foo", "version": "v1"})

    assert removed == [dest / ".complete"]
    assert (dest / "SKILL.md").read_text() == "body"


def test_workspace_below_a_staging_named_ancestor_keeps_its_skills(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    workspace = tmp_path / "hub" / ".staging-x" / "workspace"
    skill_md = workspace / "skills" / "notes" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: notes\ndescription: x\n---\nbody\n")
    registry = SkillRegistry(workspace)

    assert "notes" in [s.name for s in registry.list_all()]
    assert registry.resolve_source_for_path(skill_md) == "workspace"


def test_extract_refreshes_published_skill_md_after_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A directory rename does not emit a SKILL.md event on Windows, and the
    # watcher ignores the write that happened inside .staging-*. Rewriting the
    # published file is what makes the published path show up.
    dest = tmp_path / "foo@v1"
    bundle = _zip({"foo/SKILL.md": "---\nname: foo\n---\nbody\n", "foo/scripts/run.sh": "echo hi"})
    real_rename = Path.rename
    identity_at_rename: list[tuple[int, int]] = []

    def _spy(self: Path, target: Path) -> Path:
        result = real_rename(self, target)
        if target == dest and self.name == "bundle":
            published = SkillHubClient._bundle_root(dest) / "SKILL.md"
            stat = published.stat()
            identity_at_rename.append((stat.st_ino, stat.st_mtime_ns))
        return result

    monkeypatch.setattr(Path, "rename", _spy)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(bundle, dest)

    published = SkillHubClient._bundle_root(dest) / "SKILL.md"
    assert identity_at_rename
    ino, mtime_ns = identity_at_rename[-1]
    assert (published.stat().st_ino, published.stat().st_mtime_ns) != (ino, mtime_ns)
    assert published.read_text() == "---\nname: foo\n---\nbody\n"
    assert (dest / "foo" / "scripts" / "run.sh").read_text() == "echo hi"
    assert (dest / ".complete").is_file()


def test_extract_retries_publish_rename_after_a_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "foo@v1"
    bundle = _zip({"SKILL.md": "body\n"})
    real_rename = Path.rename
    denied = {"n": 0}
    slept: list[float] = []
    import raven.skill_hub.client as client_mod

    if hasattr(client_mod, "time"):
        monkeypatch.setattr(client_mod.time, "sleep", lambda seconds: slept.append(seconds))

    def _locked(self: Path, target: Path) -> Path:
        if target == dest and self.name == "bundle" and denied["n"] < 2:
            denied["n"] += 1
            raise PermissionError(13, "Access is denied")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _locked)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(bundle, dest)

    assert denied["n"] == 2
    assert slept
    assert (dest / "SKILL.md").read_text() == "body\n"


def test_extract_cleanup_error_does_not_replace_the_install_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import raven.skill_hub.staging as staging_mod

    def _cleanup_raises(root: Path) -> None:
        raise PermissionError(13, "cleanup denied")

    monkeypatch.setattr(staging_mod, "remove_staging_tree", _cleanup_raises)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.md", "owned")
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    with pytest.raises(SkillHubError, match="unsafe zip path"):
        client._extract_into_cache(buf.getvalue(), tmp_path / "foo@v1")


def test_surface_published_skill_md_ignores_locked_temp_unlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.memory_engine.skill_local.registry import SkillRegistry

    cache_dir = tmp_path / "skills" / "hub"
    dest = cache_dir / "foo@v1"
    bundle = _zip({"SKILL.md": "body\n"})
    real_replace = Path.replace
    real_unlink = Path.unlink
    unlink_attempts: list[Path] = []

    def _replace_fails(self: Path, target: Path) -> Path:
        if self.name.startswith(".skill-md-"):
            raise PermissionError(13, "sharing violation")
        return real_replace(self, target)

    def _unlink_locked(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith(".skill-md-"):
            unlink_attempts.append(self)
            raise PermissionError(13, "locked temp file")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "replace", _replace_fails)
    monkeypatch.setattr(Path, "unlink", _unlink_locked)
    client = SkillHubClient("https://hub.example", cache_dir=cache_dir)

    client._extract_into_cache(bundle, dest)

    assert len(unlink_attempts) == 2
    temp = unlink_attempts[0]
    assert unlink_attempts[1] == temp
    staging = temp.parent
    assert staging.parent == cache_dir
    assert staging.name.startswith(".staging-")
    assert (staging / STAGING_MARKER).is_file()
    assert temp.is_file()
    assert (dest / "SKILL.md").read_text() == "body\n"
    assert (dest / ".complete").is_file()
    assert not list(cache_dir.glob(".skill-md-*"))
    registry = SkillRegistry(tmp_path)
    assert registry.resolve_source_for_path(staging / "SKILL.md") is None


def test_extract_preserves_published_skill_md_mode(tmp_path: Path) -> None:
    import stat

    dest = tmp_path / "foo@v1"
    bundle = _zip({"SKILL.md": "body\n"})
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(bundle, dest)

    expected_mode = stat.S_IMODE((dest / ".complete").stat().st_mode)
    actual_mode = stat.S_IMODE((dest / "SKILL.md").stat().st_mode)
    assert actual_mode == expected_mode


def test_surface_published_skill_md_ignores_mkstemp_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.skill_hub.client as client_mod

    dest = tmp_path / "foo@v1"
    bundle = _zip({"SKILL.md": "body\n"})

    def _mkstemp_fails(*args, **kwargs):
        raise PermissionError(13, "mkstemp denied")

    monkeypatch.setattr(client_mod.tempfile, "mkstemp", _mkstemp_fails)
    client = SkillHubClient("https://hub.example", cache_dir=tmp_path)

    client._extract_into_cache(bundle, dest)

    assert (dest / "SKILL.md").read_text() == "body\n"
    assert (dest / ".complete").is_file()
