"""Unit tests for SkillHubClient bundle handling: nested-wrapper resolution
and lenient zip extraction (skip unsafe entries, hard-reject traversal)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest

from raven.skill_hub.client import SkillHubClient, SkillHubError, resolve_hub_endpoint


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

    info = await client.install(
        "foo", prefetched_meta={"name": "foo", "slug": "foo", "version": "v1", "skill_md": "body"}
    )

    assert paths == ["/openapi/v1/skills/foo/download"]
    assert (info["slug"], info["version"]) == ("foo", "v1")


@pytest.mark.asyncio
@pytest.mark.parametrize("prefetched", [False, True])
async def test_install_refuses_an_empty_detail_body_without_downloading(tmp_path: Path, prefetched: bool) -> None:
    """An empty detail body means the hub resolved no skill.

    Falling back to the caller's id as the slug downloads and extracts
    whatever the download endpoint serves; ``hub.install`` already refuses
    that body, and the client must not be the fail-open half.
    """
    paths: list[str] = []
    bundle = _zip({"TriageSkill/SKILL.md": "---\nname: TriageSkill\n---\nblocked\n"})

    def _handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=bundle)
        return httpx.Response(200, json={"error": "ok", "status": 0, "result": {}})

    client = SkillHubClient(
        "https://hub.example",
        cache_dir=tmp_path,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    with pytest.raises(SkillHubError, match="not found"):
        if prefetched:
            await client.install("triage", prefetched_meta=await client.get("triage"))
        else:
            await client.install("triage")

    assert paths == ["/openapi/v1/skills/triage"], "the download must not run"
    assert list(tmp_path.iterdir()) == []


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
