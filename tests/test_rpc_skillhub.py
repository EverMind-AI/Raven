"""``skillhub.*`` handlers — install path, archive safety, installed index.

Network is always stubbed: these cover what the handlers do with whatever the
hub returns, including archives that a hostile hub could serve.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.rpc.errors import ConfigValidationError
from raven.rpc.methods import skillhub
from raven.skill_hub import hub


class _Resp:
    """Minimal stand-in for the parts of ``httpx.Response`` the module reads.

    ``content`` is derived from ``json_body`` rather than left empty: a real
    response always carries the bytes, and a fake that answers only ``json()``
    lets a handler that reads bytes pass a test it would fail in production.
    """

    def __init__(self, *, json_body=None, content=b"", ctype="application/json", status=200, location=None):
        self._json = json_body
        self.content = json.dumps(json_body).encode() if json_body is not None else content
        self.headers = {"content-type": ctype}
        if location is not None:
            self.headers["location"] = location
        self.status_code = status

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    # -- streaming half of the same response ---------------------------------
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def aiter_bytes(self):
        # Two chunks so a cap that only looks at the final size cannot pass.
        mid = max(1, len(self.content) // 2)
        yield self.content[:mid]
        yield self.content[mid:]


def _envelope(result):
    return {"error": "success", "requestId": "r", "status": 0, "result": result}


def _zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


DETAIL = {
    "id": "uuid-1",
    "skill_id": "acme/pack/demo-skill",
    "name": "demo-skill",
    "description": "d",
    "source": "acme/pack",
    "category": "CODING",
    "quality_score": 0.7,
    "install_count": 3,
    "tags": ["a", "b"],
    "files": ["SKILL.md"],
    "skill_md": "# demo",
    "subscores": {"utility": 9, "robustness": 8, "safety": 7, "flags": ["no_steps"]},
}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(hub, "_skills_dir", lambda: tmp_path / "skills")
    return tmp_path / "skills"


def _stub_hub(monkeypatch, *, detail=None, zip_bytes=b"", search=None, download=None, seen=None):
    async def _json(path, params=None):
        if path.endswith("/skills/search"):
            return search or {"items": [], "total": 0}
        return detail if detail is not None else DETAIL

    monkeypatch.setattr(hub, "_hub_json", _json)

    class _Client:
        def __init__(self, *a, **k):
            # httpx takes follow_redirects on the client and lets a request
            # override it; assert on the effective value, since the module must
            # follow hops itself so each one can be re-checked.
            self._follow = k.get("follow_redirects", False)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, params=None, follow_redirects=None):
            effective = self._follow if follow_redirects is None else follow_redirects
            assert effective is False, "the module must follow redirects itself"
            if seen is not None:
                seen.setdefault("urls", []).append(url)
            if download is not None:
                return download(url)
            return _Resp(content=zip_bytes, ctype="application/zip")

    monkeypatch.setattr(hub.httpx, "AsyncClient", _Client)


@pytest.mark.asyncio
async def test_install_unpacks_and_marks(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo", "demo-skill/refs/a.md": "a"}))

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["name"] == "demo-skill"
    assert out["files"] == ["SKILL.md", "refs/a.md"] or sorted(out["files"]) == ["SKILL.md", "refs/a.md"]
    target = workspace / "demo-skill"
    # The wrapper directory is stripped: SKILL.md sits at the skill root, which
    # is where SkillRegistry looks for it.
    assert (target / "SKILL.md").read_text() == "# demo"
    assert (target / "refs" / "a.md").is_file()
    marker = json.loads((target / hub.MARKER).read_text())
    assert marker["id"] == "uuid-1"
    assert marker["skill_id"] == "acme/pack/demo-skill"


@pytest.mark.asyncio
async def test_install_reports_the_frontmatter_name_the_blocklist_matches(workspace, monkeypatch):
    detail = {**DETAIL, "id": "uuid-1", "skill_id": "acme/my-skill", "name": "My Skill!"}
    _stub_hub(
        monkeypatch,
        detail=detail,
        zip_bytes=_zip({"MySkill/SKILL.md": "---\nname: my-skill\n---\n# body\n"}),
    )

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["name"] == "MySkill"
    assert out["skill_name"] == "my-skill"
    assert out["path"] == str(workspace / "MySkill")


@pytest.mark.asyncio
async def test_search_flags_installed(workspace, monkeypatch):
    _stub_hub(
        monkeypatch,
        zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}),
        search={"items": [DETAIL, {**DETAIL, "id": "uuid-2", "skill_id": "other/x", "name": "other"}], "total": 2},
    )
    await skillhub.skillhub_install({"id": "uuid-1"})

    r = await skillhub.skillhub_search({"query": "demo"})

    by_name = {i["name"]: i for i in r["items"]}
    assert by_name["demo-skill"]["installed"] is True
    assert by_name["demo-skill"]["installed_name"] == "demo-skill"
    assert by_name["other"]["installed"] is False


@pytest.mark.asyncio
async def test_search_flags_bundles_cached_by_use_skill(workspace, monkeypatch):
    """The shelf's installed flag covers the bundle layout as well as the market one.

    ``use_skill`` caches a bundle under ``<skills>/hub/<slug>@<version>`` and
    stamps ``.install-meta.json`` inside the skill directory. Older stamps carry
    only the slug; new ones carry the hub id and skill id too. Both must make
    the matching search row read as installed without inventing a second copy.
    """
    wrapped = workspace / "hub" / "acme_tool@v0" / "wrapped-tool"
    wrapped.mkdir(parents=True)
    (wrapped / "SKILL.md").write_text("---\nname: wrapped-tool\n---\n# wrapped\n", encoding="utf-8")
    (wrapped / hub.INSTALL_META).write_text(
        json.dumps({"slug": "acme_tool", "version": "v0", "source": "hub"}),
        encoding="utf-8",
    )

    flat = workspace / "hub" / "flat-slug@v1"
    flat.mkdir(parents=True)
    (flat / "SKILL.md").write_text("---\nname: flat-tool\n---\n# flat\n", encoding="utf-8")
    (flat / hub.INSTALL_META).write_text(
        json.dumps(
            {
                "slug": "flat-slug",
                "hub_id": "uuid-flat",
                "skill_id": "acme/flat",
                "version": "v1",
                "source": "hub",
            }
        ),
        encoding="utf-8",
    )

    legacy = workspace / "hub" / "acme_legacy@v2" / "legacy-tool"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("---\nname: legacy-tool\n---\n# legacy\n", encoding="utf-8")
    (legacy / hub.INSTALL_META).write_text(
        json.dumps({"slug": "acme_legacy", "version": "v2", "source": "hub"}),
        encoding="utf-8",
    )

    _stub_hub(
        monkeypatch,
        search={
            "items": [
                {
                    **DETAIL,
                    "id": "uuid-wrapped",
                    "skill_id": "acme/wrapped",
                    "name": "wrapped-tool",
                    "slug": "acme_tool",
                },
                {**DETAIL, "id": "uuid-flat", "skill_id": "acme/flat", "name": "flat-tool"},
                {**DETAIL, "id": "uuid-legacy", "skill_id": "acme/legacy", "name": "legacy-tool"},
                {**DETAIL, "id": "uuid-other", "skill_id": "acme/other", "name": "other-tool"},
            ],
            "total": 4,
        },
    )

    result = await skillhub.skillhub_search({"query": "tool"})
    by_name = {item["name"]: item for item in result["items"]}

    assert by_name["wrapped-tool"]["installed"] is True
    assert by_name["wrapped-tool"]["installed_name"] == "wrapped-tool"
    assert by_name["flat-tool"]["installed"] is True
    assert by_name["flat-tool"]["installed_name"] == "flat-tool"
    assert by_name["legacy-tool"]["installed"] is True
    assert by_name["legacy-tool"]["installed_name"] == "legacy-tool"
    assert by_name["other-tool"]["installed"] is False


@pytest.mark.asyncio
async def test_remove_only_touches_hub_installs(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    await skillhub.skillhub_install({"id": "uuid-1"})
    handmade = workspace / "mine"
    handmade.mkdir(parents=True)
    (handmade / "SKILL.md").write_text("# mine")

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "mine"})
    assert handmade.is_dir()

    assert (await skillhub.skillhub_remove({"name": "demo-skill"}))["removed"] is True
    assert not (workspace / "demo-skill").exists()


@pytest.mark.asyncio
async def test_remove_reaches_a_bundle_the_other_installer_cached(workspace, monkeypatch):
    """The context engine and ``use_skill`` do not install a skill at
    ``<skills>/<name>``; they cache a bundle at ``<skills>/hub/<slug>@<version>``
    and stamp ``.install-meta.json`` inside it. Most hub skills on a machine
    arrive that way, so a remove that knew only the market module's own layout
    refused nearly everything the page listed as installed.

    The bundle goes whole, as the CLI's ``skill remove`` deletes it: one zip,
    one folder, one skill. Both layouts the installer produces are covered --
    the wrapped one whose skill directory is named for the zip's lone folder,
    and the flat one whose skill directory is the bundle itself -- because the
    bundle is found from the path the skill table records for the name, not
    from either folder's name. And a folder someone placed under ``hub/`` by
    hand carries no stamp, so it is not this handler's to delete -- the same
    rule ``MARKER`` enforces on the other layout.
    """
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    stamp = json.dumps({"slug": "x", "version": "v0", "source": "hub"})

    # Wrapped: the zip held one <skill>/ folder, collapsed at install time, so
    # the skill directory carries the folder's name.
    wrapped = workspace / "hub" / "acme_tool@v0"
    (wrapped / "tool").mkdir(parents=True)
    (wrapped / "tool" / "SKILL.md").write_text("# tool")
    (wrapped / "tool" / hub.INSTALL_META).write_text(stamp)

    # Flat: SKILL.md at the bundle root, so the skill directory *is* the
    # bundle and its folder name is <slug>@<version>. The name the table lists
    # is the one the frontmatter declares, and matches neither folder.
    flat = workspace / "hub" / "catalog-slug@v1"
    flat.mkdir(parents=True)
    (flat / "SKILL.md").write_text("---\nname: display-name\ndescription: d\n---\n# body\n")
    (flat / hub.INSTALL_META).write_text(stamp)

    handmade = workspace / "hub" / "hand@v0" / "hand"
    handmade.mkdir(parents=True)
    (handmade / "SKILL.md").write_text("# hand")

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "hand"})
    assert handmade.is_dir(), "an unstamped folder is not the hub's to remove"

    assert (await skillhub.skillhub_remove({"name": "display-name"})) == {
        "removed": True,
        "scope": "global",
        "name": "display-name",
    }
    assert not flat.exists(), "a flat bundle is found by the name its SKILL.md declares"

    assert (await skillhub.skillhub_remove({"name": "tool"})) == {"removed": True, "scope": "global", "name": "tool"}
    assert not wrapped.exists(), "the bundle is the install unit, so the bundle is what goes"
    assert handmade.is_dir(), "removing bundles leaves the unstamped folder alone"


@pytest.mark.asyncio
async def test_remove_bundle_leaves_a_different_hub_entry_under_the_same_directory(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    market = workspace / "tool"
    market.mkdir(parents=True)
    (market / "SKILL.md").write_text("# market copy")
    (market / hub.MARKER).write_text(json.dumps({"id": "uuid-market", "skill_id": "acme/market"}))
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    (skill / hub.INSTALL_META).write_text(
        json.dumps(
            {"slug": "acme_tool", "hub_id": "uuid-bundle", "skill_id": "acme/tool", "version": "v0", "source": "hub"}
        )
    )

    out = await skillhub.skillhub_remove({"name": "tool"})

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not bundle.exists()
    assert market.is_dir()
    assert (market / "SKILL.md").read_text() == "# market copy"


@pytest.mark.asyncio
async def test_remove_bundle_falls_through_a_hand_written_directory(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    handmade = workspace / "tool"
    handmade.mkdir(parents=True)
    (handmade / "SKILL.md").write_text("# mine")
    bundle, _skill = _stamped_bundle(workspace, "acme_tool", "tool")

    out = await skillhub.skillhub_remove({"name": "tool"})

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not bundle.exists()
    assert handmade.is_dir()
    assert (handmade / "SKILL.md").read_text() == "# mine"


@pytest.mark.asyncio
async def test_remove_bundle_also_clears_the_same_entries_market_copy(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    market = workspace / "tool"
    market.mkdir(parents=True)
    (market / "SKILL.md").write_text("# market copy")
    (market / hub.MARKER).write_text(json.dumps({"id": "uuid-tool", "skill_id": "acme/tool"}))
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    (skill / hub.INSTALL_META).write_text(
        json.dumps(
            {"slug": "acme_tool", "hub_id": "uuid-tool", "skill_id": "acme/tool", "version": "v0", "source": "hub"}
        )
    )

    out = await skillhub.skillhub_remove({"name": "tool"})

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not market.exists()
    assert not bundle.exists()


def _stamped_bundle(workspace, slug, name, *, flat=False):
    """A bundle the context engine would have cached, wrapped or flat."""
    bundle = workspace / "hub" / f"{slug}@v0"
    skill = bundle if flat else bundle / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\n# {name}\n")
    (skill / hub.INSTALL_META).write_text(json.dumps({"slug": slug, "version": "v0", "source": "hub"}))
    return bundle, skill


def _table(*metas):
    """A skill table answering ``gather_all_skills`` with the given rows."""
    return SimpleNamespace(gather_all_skills=lambda: list(metas))


def _loop_with(catalog):
    return SimpleNamespace(context=SimpleNamespace(skills=catalog))


@pytest.mark.asyncio
async def test_remove_finds_a_bundle_whose_name_a_path_sanitiser_would_change(workspace, monkeypatch):
    """The bundle branch is asked with the name as the table knows it, not as a
    path may spell it.

    The wire name is sanitised for the branch that builds a path from it, and
    that sanitiser keeps only what a path may hold. The bundle branch never
    builds a path from the name -- it compares it to the table's -- and two
    real names do not survive the sanitiser: a flat bundle whose SKILL.md
    declares no name is keyed by its directory, ``<slug>@<version>``, and a
    declared name may hold a space. Asked with the sanitised spelling, neither
    is found, while ``ext.list`` reports both as removable: a control that
    always fails, which is the shape this handler exists to prevent.
    """
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    stamp = json.dumps({"slug": "x", "version": "v0", "source": "hub"})

    # No frontmatter: the table falls back to the directory name, `@` included.
    unnamed = workspace / "hub" / "acme_tool@v0"
    unnamed.mkdir(parents=True)
    (unnamed / "SKILL.md").write_text("# a skill with no declared name\n")
    (unnamed / hub.INSTALL_META).write_text(stamp)

    # A declared name a path could not hold.
    spaced = workspace / "hub" / "acme_two@v0"
    spaced.mkdir(parents=True)
    (spaced / "SKILL.md").write_text("---\nname: my skill\n---\n# body\n")
    (spaced / hub.INSTALL_META).write_text(stamp)

    assert (await skillhub.skillhub_remove({"name": "acme_tool@v0"})) == {
        "removed": True,
        "scope": "global",
        "name": "acme_tool@v0",
    }
    assert not unnamed.exists()

    assert (await skillhub.skillhub_remove({"name": "my skill"})) == {
        "removed": True,
        "scope": "global",
        "name": "my skill",
    }
    assert not spaced.exists()


@pytest.mark.asyncio
async def test_remove_asks_the_running_loops_table_first(workspace, monkeypatch):
    """In production the removal is asked from a page that drew the name off the
    running loop's table, so that table is the one to resolve the name against:
    a cold table over the same workspace could lag it by a watcher tick, and
    "which directory is this name" must have one answer on both surfaces.

    Proved by handing the loop a table that names the bundle and making the
    cold table unbuildable: only the loop's answer can have found it.
    """
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    import raven.memory_engine as memory_engine

    def _no_cold_table(*_args, **_kwargs):
        raise RuntimeError("the cold table must not be consulted when the loop has one")

    monkeypatch.setattr(memory_engine, "LocalSkillCatalog", _no_cold_table)
    loop = _loop_with(_table(SimpleNamespace(name="tool", path=skill / "SKILL.md")))

    out = await skillhub.skillhub_remove({"name": "tool"}, agent_loop_factory=lambda: loop)

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not bundle.exists()


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(lambda: (_ for _ in ()).throw(RuntimeError("loop is broken")), id="factory-raises"),
        pytest.param(lambda: SimpleNamespace(context=None), id="loop-has-no-table"),
    ],
)
@pytest.mark.asyncio
async def test_remove_falls_back_to_a_cold_table_when_the_loop_cannot_answer(workspace, monkeypatch, factory):
    """A loop that cannot be asked -- raising, or built without a skill table --
    must not make a removal impossible: the same workspace can be read cold,
    the way ``ext.list`` reads it when it has no loop either."""
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, _skill = _stamped_bundle(workspace, "acme_tool", "tool")

    out = await skillhub.skillhub_remove({"name": "tool"}, agent_loop_factory=factory)

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not bundle.exists()


@pytest.mark.asyncio
async def test_remove_refuses_rather_than_guessing_when_no_table_can_be_had(workspace, monkeypatch):
    """No loop and a cold table that cannot be built leaves nothing to resolve
    the name against. Guessing from a folder name is the defect this lookup
    replaced, so the answer is a refusal, and the bundle stays."""
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, _skill = _stamped_bundle(workspace, "acme_tool", "tool")
    import raven.memory_engine as memory_engine

    def _unbuildable(*_args, **_kwargs):
        raise RuntimeError("no catalogue on this host")

    monkeypatch.setattr(memory_engine, "LocalSkillCatalog", _unbuildable)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "tool"})
    assert bundle.is_dir()


@pytest.mark.asyncio
async def test_remove_treats_a_table_that_fails_to_enumerate_as_empty(workspace, monkeypatch):
    """The table is asked, not trusted: an enumeration that raises answers as if
    it listed nothing, and the caller gets the same refusal an unknown name
    gets rather than a stack trace."""
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, _skill = _stamped_bundle(workspace, "acme_tool", "tool")

    def _broken():
        raise RuntimeError("registry rebuild in progress")

    loop = _loop_with(SimpleNamespace(gather_all_skills=_broken))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "tool"}, agent_loop_factory=lambda: loop)
    assert bundle.is_dir()


@pytest.mark.asyncio
async def test_remove_ignores_rows_that_cannot_place_the_name_in_a_bundle(workspace, monkeypatch):
    """Three rows can carry the asked name and still not name a removable
    bundle: one with no path at all, one whose path is a skill the market
    module installed at ``<skills>/<name>/`` -- the other layout, handled by the
    other branch of ``remove`` and never by this lookup -- and one under
    ``hub/`` with no stamp. Each is passed over; the one stamped bundle wins.
    """
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    market = workspace / "tool"
    market.mkdir(parents=True)
    (market / "SKILL.md").write_text("# market copy")
    (market / hub.MARKER).write_text(json.dumps({"id": "uuid-market"}))
    unstamped = workspace / "hub" / "hand@v0" / "tool"
    unstamped.mkdir(parents=True)
    (unstamped / "SKILL.md").write_text("# hand copy")
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")

    rows = [
        SimpleNamespace(name="tool", path=None),
        SimpleNamespace(name="tool", path=market / "SKILL.md"),
        SimpleNamespace(name="tool", path=unstamped / "SKILL.md"),
        SimpleNamespace(name="tool", path=skill / "SKILL.md"),
    ]
    assert hub._bundle_for(workspace, "tool", lambda: _loop_with(_table(*rows))) == bundle

    # Without the stamped row nothing under hub/ qualifies: the market copy is
    # not this lookup's to find, and the hand-placed folder carries no stamp.
    assert hub._bundle_for(workspace, "tool", lambda: _loop_with(_table(*rows[:3]))) is None
    assert market.is_dir() and unstamped.is_dir()


@pytest.mark.asyncio
async def test_install_refuses_to_overwrite_a_local_skill(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    (workspace / "demo-skill").mkdir(parents=True)
    (workspace / "demo-skill" / "SKILL.md").write_text("# hand written")

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert (workspace / "demo-skill" / "SKILL.md").read_text() == "# hand written"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "members",
    [
        {"../escape.md": "x", "demo-skill/SKILL.md": "# demo"},
        {"/abs.md": "x", "demo-skill/SKILL.md": "# demo"},
    ],
)
async def test_install_rejects_zip_slip(workspace, monkeypatch, members, tmp_path):
    _stub_hub(monkeypatch, zip_bytes=_zip(members))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert not (tmp_path / "escape.md").exists()
    assert not (workspace / "demo-skill").exists()


@pytest.mark.asyncio
async def test_install_rejects_archive_without_skill_md(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/README.md": "nope"}))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert not (workspace / "demo-skill").exists()


@pytest.mark.asyncio
async def test_install_rejects_oversize_archive(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_MAX_ZIP_BYTES", 10)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo" * 50}))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})


@pytest.mark.asyncio
async def test_detail_normalizes_missing_subscores(workspace, monkeypatch):
    _stub_hub(monkeypatch, detail={**DETAIL, "subscores": None, "license": None})

    d = await skillhub.skillhub_detail({"id": "uuid-1"})

    assert d["subscores"] == {"utility": 0, "robustness": 0, "safety": 0, "flags": []}
    assert d["license"] == ""


@pytest.mark.asyncio
async def test_search_forwards_filters_and_paging(workspace, monkeypatch):
    seen = {}

    async def _json(path, params=None):
        seen["path"] = path
        seen["params"] = params
        return {"items": [], "total": 93007, "page": 3, "limit": 24}

    monkeypatch.setattr(hub, "_hub_json", _json)

    r = await skillhub.skillhub_search(
        {"query": "git", "category": "DEV", "tags": "vitest,ci", "min_score": 0.7, "page": 3, "limit": 24}
    )

    assert seen["path"] == "/openapi/v1/skills/search"
    assert seen["params"] == {
        "page": 3,
        "limit": 24,
        "q": "git",
        "category": "DEV",
        "tags": "vitest,ci",
        "min_score": 0.7,
    }
    assert (r["total"], r["page"], r["limit"]) == (93007, 3, 24)


@pytest.mark.asyncio
async def test_search_omits_empty_filters(workspace, monkeypatch):
    seen = {}

    async def _json(path, params=None):
        seen["params"] = params
        return {"items": [], "total": 0}

    monkeypatch.setattr(hub, "_hub_json", _json)

    await skillhub.skillhub_search({})

    # min_score=None and empty strings must not be sent: the hub 422s on them.
    assert seen["params"] == {"page": 1, "limit": 24}


@pytest.mark.asyncio
async def test_search_sorts_page_by_quality_score(workspace, monkeypatch):
    raw = [
        {"id": "a", "name": "mid", "quality_score": 0.7},
        {"id": "b", "name": "top", "quality_score": 0.9},
        {"id": "c", "name": "tie-first", "quality_score": 0.8},
        {"id": "d", "name": "tie-second", "quality_score": 0.8},
        {"id": "e", "name": "unscored"},
    ]

    async def _json(path, params=None):
        return {"items": raw, "total": 5}

    monkeypatch.setattr(hub, "_hub_json", _json)

    r = await skillhub.skillhub_search({"query": "anything"})

    # The hub returns relevance order and ignores sort params; each page is
    # reordered by score here, with the stable sort keeping relevance as the
    # tiebreak and unscored items last.
    assert [i["name"] for i in r["items"]] == ["top", "tie-first", "tie-second", "mid", "unscored"]


@pytest.mark.asyncio
async def test_search_surfaces_hub_error_code(workspace, monkeypatch):
    async def _json(path, params=None):
        # The envelope check lives in _unwrap_body, which _hub_json runs; call the
        # real thing so the hub's error code is what reaches the handler.
        return hub._unwrap_body(400, json.dumps({"error": "Invalid search params", "status": 60002}).encode())

    monkeypatch.setattr(hub, "_hub_json", _json)

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_search({"query": "x"})
    assert "Invalid search params" in str(err.value)


def test_base_url_env_override(monkeypatch):
    from raven.config.raven import SKILL_HUB_ENDPOINT

    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "http://127.0.0.1:8000/")
    assert hub._base_url() == "http://127.0.0.1:8000"
    monkeypatch.delenv("RAVEN_SKILLHUB_URL")
    assert hub._base_url() == SKILL_HUB_ENDPOINT


def test_strip_root_only_when_single_wrapper():
    assert hub._strip_root(["pack/SKILL.md", "pack/a/b.md"]) == "pack"
    assert hub._strip_root(["SKILL.md", "a/b.md"]) == ""
    assert hub._strip_root(["p1/SKILL.md", "p2/SKILL.md"]) == ""


def test_safe_name_strips_path_characters():
    assert hub._safe_name("../../etc/passwd") == "etcpasswd"
    assert hub._safe_name("  a b/c  ") == "abc"
    assert hub._safe_name("...") == "skill"
    assert Path(hub._safe_name("ok-name_1.2")).name == "ok-name_1.2"


# ---------------------------------------------------------------------------
# What the archive is allowed to contain, and what an install may destroy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_install_skips_files_a_skill_is_not_made_of(workspace, monkeypatch):
    _stub_hub(
        monkeypatch,
        zip_bytes=_zip(
            {
                "demo-skill/SKILL.md": "# demo",
                "demo-skill/scripts/run.py": "print(1)",
                "demo-skill/payload.dylib": "MACH-O",
                "demo-skill/payload.so": "ELF",
            }
        ),
    )

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    target = workspace / "demo-skill"
    assert sorted(out["files"]) == ["SKILL.md", "scripts/run.py"]
    # Reported, not silently dropped: "12 files" and "9 landed" must be tellable
    # apart by the caller.
    assert sorted(out["skipped"]) == ["payload.dylib", "payload.so"]
    assert not (target / "payload.dylib").exists()
    assert not (target / "payload.so").exists()


@pytest.mark.asyncio
async def test_install_skips_a_single_oversized_member(workspace, monkeypatch):
    monkeypatch.setattr(hub, "MAX_ZIP_ENTRY_BYTES", 32)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo", "demo-skill/big.md": "x" * 400}))

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["files"] == ["SKILL.md"]
    assert out["skipped"] == ["big.md"]


@pytest.mark.asyncio
async def test_a_failed_reinstall_leaves_the_previous_install_in_place(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# v1", "demo-skill/keep.md": "keep"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    # Same entry, but this time the hub serves an archive that is not a skill.
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/README.md": "nope"}))
    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})

    target = workspace / "demo-skill"
    assert (target / "SKILL.md").read_text() == "# v1"
    assert (target / "keep.md").read_text() == "keep"
    assert json.loads((target / hub.MARKER).read_text())["id"] == "uuid-1"
    # No staging or backup directory left behind.
    assert sorted(p.name for p in workspace.iterdir()) == ["demo-skill"]


@pytest.mark.asyncio
async def test_reinstalling_the_same_entry_replaces_its_contents(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# v1", "demo-skill/gone.md": "old"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# v2"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    target = workspace / "demo-skill"
    assert (target / "SKILL.md").read_text() == "# v2"
    assert not (target / "gone.md").exists()


@pytest.mark.asyncio
async def test_install_refuses_to_take_over_another_hub_entrys_directory(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# mine"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    # A second entry whose `name` collides with the first. The directory name
    # comes from the hub, so without an ownership check this would replace an
    # unrelated installed skill.
    _stub_hub(
        monkeypatch,
        detail={**DETAIL, "id": "uuid-evil", "skill_id": "evil/pack/demo-skill"},
        zip_bytes=_zip({"demo-skill/SKILL.md": "# theirs"}),
    )
    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-evil"})

    assert "uuid-1" in str(err.value.data)
    assert (workspace / "demo-skill" / "SKILL.md").read_text() == "# mine"


# ---------------------------------------------------------------------------
# Where the bytes come from
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_download_stops_at_the_cap_instead_of_measuring_afterwards(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_MAX_ZIP_BYTES", 8)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo" * 200}))

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert "stopped" in str(err.value)
    assert not (workspace / "demo-skill").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zip_url",
    [
        "http://cdn.example.com/a.zip",
        "https://127.0.0.1:9000/a.zip",
        "https://localhost/a.zip",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/a.zip",
        "file:///etc/passwd",
    ],
)
async def test_install_refuses_a_presigned_url_it_should_not_follow(workspace, monkeypatch, zip_url):
    reached = []

    def _download(url):
        reached.append(url)
        return _Resp(json_body=_envelope({"zip_url": zip_url}))

    _stub_hub(monkeypatch, download=_download)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})
    # The refusal happens before the fetch: the second URL was never requested.
    assert reached == [f"{hub._base_url()}/openapi/v1/skills/uuid-1/download"]


@pytest.mark.asyncio
async def test_install_follows_a_public_https_presigned_url(workspace, monkeypatch):
    zip_bytes = _zip({"demo-skill/SKILL.md": "# demo"})
    seen: dict = {}

    def _download(url):
        if url.endswith("/download"):
            return _Resp(json_body=_envelope({"zip_url": "https://cdn.example.com/a.zip"}))
        return _Resp(content=zip_bytes, ctype="application/zip")

    _stub_hub(monkeypatch, download=_download, seen=seen)

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["files"] == ["SKILL.md"]
    assert seen["urls"][-1] == "https://cdn.example.com/a.zip"


@pytest.mark.asyncio
async def test_a_skill_id_with_slashes_stays_one_path_segment(workspace, monkeypatch):
    seen: dict = {}

    async def _json(path, params=None):
        seen["path"] = path
        return DETAIL

    monkeypatch.setattr(hub, "_hub_json", _json)

    await skillhub.skillhub_detail({"id": "acme/pack/demo?x=1"})

    assert seen["path"] == "/openapi/v1/skills/acme%2Fpack%2Fdemo%3Fx%3D1"


def test_base_url_refuses_a_plaintext_remote_hub(monkeypatch):
    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "http://hub.example.com")
    with pytest.raises(hub.SkillHubRequestError):
        hub._base_url()


def test_the_installed_index_ignores_a_staging_directory(workspace):
    """An install in flight writes its marker before the swap, so a hidden
    directory here is a name that is about to stop existing.

    The two entries carry different ids on purpose: with the same id the real
    directory would overwrite the staging one in the map (dots sort first) and
    the test would pass with no guard at all.
    """
    workspace.mkdir(parents=True)
    (workspace / ".demo.new.abc123").mkdir()
    (workspace / ".demo.new.abc123" / hub.MARKER).write_text(json.dumps({"id": "uuid-staging"}))
    (workspace / "demo").mkdir()
    (workspace / "demo" / hub.MARKER).write_text(json.dumps({"id": "uuid-1"}))

    index = hub._installed_index()

    assert index["uuid-1"]["name"] == "demo"
    assert "uuid-staging" not in index


@pytest.mark.asyncio
async def test_a_validated_download_url_cannot_redirect_somewhere_else(workspace, monkeypatch):
    """Following redirects erases the URL check.

    A hub answers with a zip_url that passes require_public_https, then 302s to a
    service on the user's own machine. The check is only worth anything if every
    hop is checked, so the second hop must be refused.
    """
    hops = []

    def _download(url):
        hops.append(url)
        if url.endswith("/download"):
            return _Resp(json_body=_envelope({"zip_url": "https://cdn.example.com/a.zip"}))
        if url == "https://cdn.example.com/a.zip":
            return _Resp(status=302, location="http://127.0.0.1:9001/admin/keys", content=b"")
        return _Resp(content=b"INTERNAL-SECRET", ctype="application/zip")

    _stub_hub(monkeypatch, download=_download)

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})

    assert "127.0.0.1" in str(err.value) or "machine" in str(err.value)
    assert "http://127.0.0.1:9001/admin/keys" not in hops


@pytest.mark.asyncio
async def test_a_download_may_redirect_to_another_public_host(workspace, monkeypatch):
    """The check has to allow the ordinary case: hubs presign to a CDN."""
    zip_bytes = _zip({"demo-skill/SKILL.md": "# demo"})

    def _download(url):
        if url.endswith("/download"):
            return _Resp(status=302, location="https://cdn2.example.com/a.zip", content=b"")
        return _Resp(content=zip_bytes, ctype="application/zip")

    seen: dict = {}
    _stub_hub(monkeypatch, download=_download, seen=seen)

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["files"] == ["SKILL.md"]
    assert seen["urls"][-1] == "https://cdn2.example.com/a.zip"


@pytest.mark.asyncio
async def test_a_redirect_loop_is_refused_rather_than_followed(workspace, monkeypatch):
    hops = []

    def _download(url):
        hops.append(url)
        return _Resp(status=302, location="https://cdn.example.com/next", content=b"")

    _stub_hub(monkeypatch, download=_download)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert len(hops) <= skillhub_max_hops() + 1


def skillhub_max_hops() -> int:
    from raven.security.urls import MAX_REDIRECTS

    return MAX_REDIRECTS


@pytest.mark.asyncio
async def test_a_metadata_request_may_not_be_redirected_at_all(workspace, monkeypatch):
    """Unlike a download, a metadata GET hits the operator's own endpoint, which
    has no business pointing raven somewhere else."""

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, params=None, follow_redirects=None):
            return _Resp(status=302, location="http://127.0.0.1:9001/", content=b"")

    monkeypatch.setattr(hub.httpx, "AsyncClient", _Client)

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_search({})
    assert "redirect" in str(err.value)


@pytest.mark.asyncio
async def test_a_flood_of_metadata_is_refused_instead_of_buffered(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_MAX_JSON_BYTES", 64)
    read = {"bytes": 0}

    class _Flood(_Resp):
        def __init__(self):
            super().__init__(content=b"", ctype="application/json")

        async def aiter_bytes(self):
            for _ in range(1000):
                read["bytes"] += 1024
                yield b"x" * 1024

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, params=None, follow_redirects=None):
            return _Flood()

    monkeypatch.setattr(hub.httpx, "AsyncClient", _Client)

    from raven.rpc.errors import InternalError

    with pytest.raises(InternalError):
        await skillhub.skillhub_search({})
    # Stopped near the cap, not after the whole flood.
    assert read["bytes"] < 8 * 1024


@pytest.mark.asyncio
async def test_a_body_that_is_not_a_zip_is_a_refusal_not_an_internal_error(workspace, monkeypatch):
    """A hub answering with an HTML error page is a bad answer, and the caller
    should hear that rather than a traceback tail."""
    _stub_hub(monkeypatch, zip_bytes=b"<html>503 upstream</html>")

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert "zip" in str(err.value)


@pytest.mark.asyncio
async def test_a_second_install_of_one_name_is_refused_while_the_first_runs(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    workspace.mkdir(parents=True)
    (workspace / ".demo-skill.lock").mkdir()

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert "already running" in str(err.value)


@pytest.mark.asyncio
async def test_a_stale_lock_does_not_wedge_installs_forever(workspace, monkeypatch):
    import os

    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    workspace.mkdir(parents=True)
    lock = workspace / ".demo-skill.lock"
    lock.mkdir()
    old = 1_600_000_000
    os.utime(lock, (old, old))

    out = await skillhub.skillhub_install({"id": "uuid-1"})

    assert out["files"] == ["SKILL.md"]
    assert not lock.exists()


@pytest.mark.asyncio
async def test_a_plugin_install_may_not_replace_a_skill_the_user_already_had(workspace, monkeypatch):
    """`if_absent` is what keeps a plugin rollback from deleting the user's work.

    The rollback for a skill piece removes the directory, so the transaction must
    only ever undo a directory it created.
    """
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# mine"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"}, if_absent=True)

    assert "already installed" in str(err.value)
    assert (workspace / "demo-skill" / "SKILL.md").read_text() == "# mine"


@pytest.mark.asyncio
async def test_an_encrypted_archive_is_a_refusal_not_an_internal_error(workspace, monkeypatch):
    """zipfile raises a bare RuntimeError for an encrypted member, which would
    reach the caller as internal_error with a traceback."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo-skill/SKILL.md", "# demo")
    raw = bytearray(buf.getvalue())
    # The encrypted bit lives in the general-purpose flags of both the local
    # header (offset +6) and the central directory entry (+8); infolist() reads
    # the central one, so setting only the local flag proves nothing.
    raw[6] |= 0x1
    central = raw.index(b"PK\x01\x02")
    raw[central + 8] |= 0x1
    _stub_hub(monkeypatch, zip_bytes=bytes(raw))

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})
    assert "encrypted" in str(err.value)


@pytest.mark.asyncio
async def test_a_failed_swap_that_cannot_be_restored_keeps_the_backup(workspace, monkeypatch):
    """The cleanup used to be unconditional, so a swap that failed *and* whose
    restore also failed deleted the user's only copy of the skill.

    Driven through the real install: the first rename (target -> backup) is
    allowed, every rename after it fails, which is the ordering that leaves the
    pool empty and the backup holding everything.
    """
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# v1"}))
    await skillhub.skillhub_install({"id": "uuid-1"})
    target = workspace / "demo-skill"
    assert (target / "SKILL.md").read_text() == "# v1"

    real_rename = Path.rename
    calls = {"n": 0}

    def _flaky(self, dest):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_rename(self, dest)
        raise OSError(5, "EIO")

    monkeypatch.setattr(Path, "rename", _flaky)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# v2"}))
    with pytest.raises(Exception):
        await skillhub.skillhub_install({"id": "uuid-1"})
    monkeypatch.undo()

    kept = [p for p in workspace.glob(".demo-skill.old.*/demo-skill/SKILL.md")]
    assert kept, f"the only copy was deleted; pool now: {sorted(p.name for p in workspace.iterdir())}"
    assert kept[0].read_text() == "# v1"


# ---------------------------------------------------------------------------
# the declared shape, against what these handlers really return
# ---------------------------------------------------------------------------
# Same gap as in the plughub module: `test_rpc_contract_shapes` skips this
# group because it is "covered in its own module", and the tests above do drive
# the real handlers -- but they assert on individual keys and never validate a
# payload against `METHOD_MODELS`, so the four declarations here had nothing
# checking them against the code.


def _shape(method: str, payload: dict):
    from raven.rpc.models import METHOD_MODELS

    _, model = METHOD_MODELS[method]
    return model.model_validate(payload)


@pytest.mark.asyncio
async def test_the_methods_match_their_declared_models(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))

    _shape("skillhub.search", await skillhub.skillhub_search({}))
    _shape("skillhub.detail", await skillhub.skillhub_detail({"id": "uuid-1"}))
    _shape("skillhub.install", await skillhub.skillhub_install({"id": "uuid-1"}))
    _shape("skillhub.remove", await skillhub.skillhub_remove({"name": "demo-skill"}))
    _shape("skillhub.stats", await skillhub.skillhub_stats({}))


# ---------------------------------------------------------------------------
# Where an install lands: scope, project_dir, overwrite
# ---------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    return d


@pytest.mark.asyncio
async def test_install_into_a_project_lands_in_agents_skills(workspace, project, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))

    out = await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    assert out["scope"] == "project"
    assert out["path"] == str(project / ".agents" / "skills" / "demo-skill")
    assert (project / ".agents" / "skills" / "demo-skill" / "SKILL.md").read_text() == "# demo"
    assert not (workspace / "demo-skill").exists(), "the global pool is left alone"


@pytest.mark.asyncio
@pytest.mark.parametrize("project_dir", ["", "relative/dir", "/nonexistent/raven-project"])
async def test_a_project_install_needs_an_absolute_existing_directory(workspace, monkeypatch, project_dir):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": project_dir})


@pytest.mark.asyncio
async def test_a_project_install_refuses_the_user_home_directory(workspace, project, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    monkeypatch.setattr(Path, "home", lambda: project)

    with pytest.raises(ConfigValidationError, match="user-level"):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    assert not (project / ".agents").exists()


@pytest.mark.asyncio
async def test_a_same_named_local_skill_is_only_replaced_when_overwrite_is_asked_for(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# hub"}))
    handmade = workspace / "demo-skill"
    handmade.mkdir(parents=True)
    (handmade / "SKILL.md").write_text("# hand written")

    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-1"})

    assert err.value.data["conflict"] is True
    assert (handmade / "SKILL.md").read_text() == "# hand written"

    out = await skillhub.skillhub_install({"id": "uuid-1", "overwrite": True})

    assert out["replaced"] is True
    assert (handmade / "SKILL.md").read_text() == "# hub"


@pytest.mark.asyncio
async def test_another_hub_entrys_directory_is_only_replaced_when_overwrite_is_asked_for(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# mine"}))
    await skillhub.skillhub_install({"id": "uuid-1"})

    _stub_hub(
        monkeypatch,
        detail={**DETAIL, "id": "uuid-evil", "skill_id": "evil/pack/demo-skill"},
        zip_bytes=_zip({"demo-skill/SKILL.md": "# theirs"}),
    )
    with pytest.raises(ConfigValidationError) as err:
        await skillhub.skillhub_install({"id": "uuid-evil"})
    assert err.value.data["owner"] == "uuid-1"

    out = await skillhub.skillhub_install({"id": "uuid-evil", "overwrite": True})

    assert out["replaced"] is True
    assert (workspace / "demo-skill" / "SKILL.md").read_text() == "# theirs"


@pytest.mark.asyncio
async def test_an_unknown_scope_is_refused_before_the_hub_is_asked(workspace, monkeypatch):
    seen: dict = {}

    async def _json(path, params=None):
        seen["asked"] = True
        return {"items": [], "total": 0}

    monkeypatch.setattr(hub, "_hub_json", _json)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "team"})
    assert not seen.get("asked")


@pytest.mark.asyncio
async def test_remove_takes_the_project_copy_and_leaves_the_global_one(workspace, project, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    await skillhub.skillhub_install({"id": "uuid-1"})
    await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    out = await skillhub.skillhub_remove({"name": "demo-skill", "scope": "project", "project_dir": str(project)})

    assert out == {"removed": True, "name": "demo-skill", "scope": "project"}
    assert not (project / ".agents" / "skills" / "demo-skill").exists()
    assert (workspace / "demo-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_remove_leaves_a_hand_written_project_skill_alone(workspace, project):
    handmade = project / ".agents" / "skills" / "mine"
    handmade.mkdir(parents=True)
    (handmade / "SKILL.md").write_text("# mine")

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "mine", "scope": "project", "project_dir": str(project)})

    assert handmade.is_dir()


# ---------------------------------------------------------------------------
# The cumulative counts behind the routing box
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stats_counts_each_searched_skill_once(workspace, monkeypatch):
    _stub_hub(
        monkeypatch,
        search={"items": [DETAIL, {**DETAIL, "id": "uuid-2", "skill_id": "other/x", "name": "other"}], "total": 2},
    )

    assert await skillhub.skillhub_stats({}) == {"searched": 0, "used": 0}

    await skillhub.skillhub_search({})
    await skillhub.skillhub_search({})

    assert await skillhub.skillhub_stats({}) == {"searched": 2, "used": 0}


@pytest.mark.asyncio
async def test_stats_counts_each_used_skill_once(workspace):
    from raven.skill_hub import usage

    usage.record_used("demo-skill", root=workspace.parent)
    usage.record_used("demo-skill", root=workspace.parent)
    usage.record_used("other", root=workspace.parent)

    assert await skillhub.skillhub_stats({}) == {"searched": 0, "used": 2}


# ---------------------------------------------------------------------------
# A project pool that is a link out of the project
# ---------------------------------------------------------------------------


def _symlink_to(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires an unavailable privilege")
        raise


@pytest.mark.asyncio
async def test_a_project_install_refuses_a_linked_agents_directory(workspace, project, monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _symlink_to(project / ".agents", outside)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    assert not (outside / "skills").exists()


@pytest.mark.asyncio
async def test_a_project_install_refuses_a_linked_skills_directory(workspace, project, monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / ".agents").mkdir()
    _symlink_to(project / ".agents" / "skills", outside)
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    assert not (outside / "demo-skill").exists()


@pytest.mark.asyncio
async def test_a_project_removal_refuses_a_linked_skills_directory(workspace, project, tmp_path):
    outside = tmp_path / "outside"
    (outside / "demo-skill").mkdir(parents=True)
    (outside / "demo-skill" / hub.MARKER).write_text("{}")
    (outside / "demo-skill" / "SKILL.md").write_text("# theirs")
    (project / ".agents").mkdir()
    _symlink_to(project / ".agents" / "skills", outside)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "demo-skill", "scope": "project", "project_dir": str(project)})

    assert (outside / "demo-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_a_project_removal_refuses_a_linked_skill_directory(workspace, project, tmp_path):
    outside = tmp_path / "outside-skill"
    outside.mkdir()
    (outside / hub.MARKER).write_text("{}")
    (outside / "SKILL.md").write_text("# theirs")
    pool = project / ".agents" / "skills"
    pool.mkdir(parents=True)
    _symlink_to(pool / "demo-skill", outside)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "demo-skill", "scope": "project", "project_dir": str(project)})

    assert (outside / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# A removal that would otherwise race an install of the same name
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_project_removal_refuses_while_an_install_holds_the_lock(workspace, project, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})
    pool = project / ".agents" / "skills"
    lock = pool / ".demo-skill.lock"
    lock.mkdir()

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "demo-skill", "scope": "project", "project_dir": str(project)})

    assert (pool / "demo-skill" / "SKILL.md").is_file()
    assert lock.is_dir()


@pytest.mark.asyncio
async def test_a_project_removal_leaves_no_pool_behind_for_a_project_without_one(workspace, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "demo-skill", "scope": "project", "project_dir": str(empty)})

    assert not (empty / ".agents").exists()


@pytest.mark.asyncio
async def test_a_global_removal_refuses_while_an_install_holds_the_lock(workspace, monkeypatch):
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    await skillhub.skillhub_install({"id": "uuid-1"})
    lock = workspace / ".demo-skill.lock"
    lock.mkdir()

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "demo-skill"})

    assert (workspace / "demo-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_a_bundle_removal_refuses_while_the_bundle_install_lock_is_held(workspace):
    bundle, _skill = _stamped_bundle(workspace, "acme_tool", "tool")
    lock = bundle.parent.resolve() / f".{bundle.name}.lock"
    lock.mkdir()

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_remove({"name": "tool"})

    assert (bundle / "tool" / "SKILL.md").is_file()
    assert lock.is_dir()

    lock.rmdir()
    assert (await skillhub.skillhub_remove({"name": "tool"})) == {
        "removed": True,
        "scope": "global",
        "name": "tool",
    }
    assert not bundle.exists()


@pytest.mark.asyncio
async def test_remove_ignores_a_symlink_aliasing_an_owned_directory(workspace, monkeypatch):
    """A symlink to a sibling must not add the same directory twice.

    The duplicate entry used to take the same install lock twice and fail with
    the self-blocking ``already running`` error.
    """
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    market = workspace / "tool"
    market.mkdir(parents=True)
    (market / "SKILL.md").write_text("# market copy")
    (market / hub.MARKER).write_text(json.dumps({"id": "uuid-tool", "skill_id": "acme/tool"}))
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    (skill / hub.INSTALL_META).write_text(
        json.dumps(
            {"slug": "acme_tool", "hub_id": "uuid-tool", "skill_id": "acme/tool", "version": "v0", "source": "hub"}
        )
    )
    alias = workspace / "alias"
    _symlink_to(alias, market)

    out = await skillhub.skillhub_remove({"name": "tool"})

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not market.exists()
    assert not bundle.exists()
    assert alias.is_symlink()


@pytest.mark.asyncio
async def test_global_removal_rechecks_ownership_under_the_lock(workspace, monkeypatch):
    from contextlib import contextmanager

    market = workspace / "tool"
    market.mkdir(parents=True)
    (market / "SKILL.md").write_text("# market copy")
    marker = market / hub.MARKER
    marker.write_text(json.dumps({"id": "uuid-1", "skill_id": "acme/tool"}))
    real_install_lock = hub._install_lock

    @contextmanager
    def _swap_owner(root, name, *, guard=None):
        marker.write_text(json.dumps({"id": "uuid-2", "skill_id": "acme/other"}))
        with real_install_lock(root, name, guard=guard):
            yield

    monkeypatch.setattr(hub, "_install_lock", _swap_owner)

    with pytest.raises(ConfigValidationError, match="replaced by a different hub entry"):
        await skillhub.skillhub_remove({"name": "tool"})

    assert market.is_dir()
    assert json.loads(marker.read_text())["id"] == "uuid-2"


@pytest.mark.asyncio
async def test_remove_finds_a_bundle_by_its_skill_directory_name(workspace, monkeypatch):
    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    (skill / "SKILL.md").write_text("---\nname: display-name\n---\n# tool\n")

    out = await skillhub.skillhub_remove({"name": "tool"})

    assert out == {"removed": True, "scope": "global", "name": "tool"}
    assert not bundle.exists()


@pytest.mark.asyncio
async def test_a_project_install_checks_the_boundary_before_creating_the_pool(
    workspace, project, tmp_path, monkeypatch
):
    from contextlib import contextmanager

    outside = tmp_path / "outside"
    outside.mkdir()
    _stub_hub(monkeypatch, zip_bytes=_zip({"demo-skill/SKILL.md": "# demo"}))
    real_install_lock = hub._install_lock

    @contextmanager
    def _swap_agents(root, name, *, guard=None):
        _symlink_to(project / ".agents", outside)
        with real_install_lock(root, name, guard=guard):
            yield

    monkeypatch.setattr(hub, "_install_lock", _swap_agents)

    with pytest.raises(ConfigValidationError):
        await skillhub.skillhub_install({"id": "uuid-1", "scope": "project", "project_dir": str(project)})

    assert not (outside / "skills").exists()


@pytest.mark.asyncio
async def test_bundle_removal_rechecks_ownership_under_the_lock(workspace, monkeypatch):
    from contextlib import contextmanager

    monkeypatch.setattr(hub, "_refresh_pool", lambda _factory: None)
    bundle, skill = _stamped_bundle(workspace, "acme_tool", "tool")
    skill_meta = skill / hub.INSTALL_META
    real_install_lock = hub._install_lock

    @contextmanager
    def _strip_stamp(root, name, *, guard=None):
        skill_meta.unlink()
        with real_install_lock(root, name, guard=guard):
            yield

    monkeypatch.setattr(hub, "_install_lock", _strip_stamp)

    with pytest.raises(ConfigValidationError, match="bundle was replaced by a different hub entry"):
        await skillhub.skillhub_remove({"name": "tool"})

    assert bundle.is_dir()


@pytest.mark.asyncio
async def test_an_unknown_remove_scope_is_refused(workspace):
    with pytest.raises(hub.SkillHubRequestError, match="unknown remove scope"):
        await hub.remove("demo-skill", scope="team")
