"""Tests for ``skills.manage`` -- the ``/skills`` slash surface and the skills hub.

The split that matters: ``list`` / ``inspect`` are local-registry reads, while
``browse`` / ``install`` need a configured hub. ``search`` spans both and must
still answer from the local half when the hub is unreachable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from raven.rpc.dispatcher import Dispatcher
from raven.rpc.errors import ConfigValidationError, InternalError
from raven.rpc.methods.skills import register_skills_methods, skills_manage
from raven.rpc.models import SkillsManageResult


class _Meta:
    def __init__(self, name: str, description: str, source: str, path: str) -> None:
        self.name = name
        self.description = description
        self.source = source
        self.path = Path(path)


class _Registry:
    def __init__(self, metas: list[_Meta]) -> None:
        self._metas = metas
        self.invalidated = 0

    def list_all(self) -> list[_Meta]:
        return list(self._metas)

    def get(self, name: str) -> _Meta | None:
        return next((m for m in self._metas if m.name == name), None)

    def invalidate_cache(self) -> None:
        self.invalidated += 1


class _Hub:
    def __init__(self, items: list[dict] | None = None, raises: Exception | None = None) -> None:
        self._items = items or []
        self._raises = raises
        self.installed: list[str] = []

    async def search(self, q: str, limit: int = 20) -> list[dict]:
        if self._raises is not None:
            raise self._raises
        return self._items[:limit]

    async def install(self, skill_id: str) -> dict:
        if self._raises is not None:
            raise self._raises
        self.installed.append(skill_id)
        return {"slug": skill_id, "version": "v1", "dir": "/tmp/x"}


_METAS = [
    _Meta("deploy", "ship a release", "workspace", "/w/deploy/SKILL.md"),
    _Meta("triage", "sort incoming bugs", "builtin", "/b/triage/SKILL.md"),
    _Meta("archive", "box up old runs", "builtin", "/b/archive/SKILL.md"),
]


def _factory(
    registry: object | None = None,
    hub: object | None = None,
    blocklist: frozenset[str] = frozenset(),
):
    skills = type("_S", (), {"registry": registry, "blocklist": blocklist})()
    context = type("_C", (), {"skills": skills})()
    loop = type("_Loop", (), {"context": context, "_skill_hub_client": hub})()
    return lambda: loop


async def test_list_groups_names_by_origin() -> None:
    result = await skills_manage(
        {"action": "list", "include_rows": True},
        agent_loop_factory=_factory(_Registry(_METAS)),
    )
    assert result == {
        "skills": {"builtin": ["archive", "triage"], "workspace": ["deploy"]},
        "rows": {
            "builtin": [
                {"blocked": False, "name": "archive", "source": "builtin"},
                {"blocked": False, "name": "triage", "source": "builtin"},
            ],
            "workspace": [{"blocked": False, "name": "deploy", "source": "workspace"}],
        },
    }


async def test_list_marks_blocked_skills_without_removing_them() -> None:
    result = await skills_manage(
        {"action": "list", "include_rows": True},
        agent_loop_factory=_factory(_Registry(_METAS), blocklist=frozenset({"triage"})),
    )

    assert result["rows"]["builtin"] == [
        {"blocked": False, "name": "archive", "source": "builtin"},
        {"blocked": True, "name": "triage", "source": "builtin"},
    ]
    SkillsManageResult.model_validate(result)


async def test_list_keeps_the_legacy_bare_name_skills_field() -> None:
    # A deployed TUI reads `skills` as bare names and renders the objects of
    # the rows shape as an Ink error, so the unqualified answer carries that
    # field alone: no `rows` unless the request opts in.
    result = await skills_manage(
        {"action": "list"},
        agent_loop_factory=_factory(_Registry(_METAS), blocklist=frozenset({"triage"})),
    )

    assert result["skills"] == {"builtin": ["archive", "triage"], "workspace": ["deploy"]}
    assert set(result) == {"skills"}


# The published SkillsManageResult before this branch, verbatim off main's
# rpc-schema/openrpc.json. Its additionalProperties: false is what a client
# validating against the previous contract holds every answer to -- a field
# this shape does not name fails validation, so `rows` cannot ride along in
# the unqualified list answer.
_PRE_PR_SKILLS_MANAGE_RESULT = {
    "additionalProperties": False,
    "properties": {
        "blocked": {
            "description": "`block`/`unblock`: the state that was written.",
            "type": ["boolean", "null"],
        },
        "blocklist": {
            "description": "`block`/`unblock`: the list after the write.",
            "items": {"type": "string"},
            "type": ["array", "null"],
        },
        "info": {
            "additionalProperties": {"$ref": "#/components/schemas/JsonValue"},
            "description": (
                "`inspect`: one skill's metadata (name, description, category, path, body, "
                "files, always, hub, hub_id, install), {} when unknown."
            ),
            "type": "object",
        },
        "installed": {"description": "`install`.", "type": "boolean"},
        "items": {
            "description": "`browse`: one page of the hub.",
            "items": {"additionalProperties": {"$ref": "#/components/schemas/JsonValue"}, "type": "object"},
            "type": "array",
        },
        "name": {"type": "string"},
        "opened": {"description": "`open`.", "type": ["boolean", "null"]},
        "page": {"type": "integer"},
        "project_dir": {"description": "`project_list`: resolved project directory.", "type": ["string", "null"]},
        "project_skills": {
            "description": "`project_list`: discovered project skill rows.",
            "items": {"$ref": "#/components/schemas/ProjectSkillRow"},
            "type": ["array", "null"],
        },
        "project_skills_enabled": {
            "description": "`project_list`: whether `skillForge.projectSkills.enabled` is currently on.",
            "type": ["boolean", "null"],
        },
        "results": {
            "description": "`search`: matches.",
            "items": {"additionalProperties": {"$ref": "#/components/schemas/JsonValue"}, "type": "object"},
            "type": "array",
        },
        "skills": {
            "additionalProperties": {"items": {"type": "string"}, "type": "array"},
            "description": "`list`: names grouped by source.",
            "type": "object",
        },
        "total": {"type": "integer"},
        "total_pages": {"type": "integer"},
    },
    "required": [],
    "type": "object",
}


async def test_default_list_fits_the_previous_published_contract() -> None:
    import jsonschema

    schema = json.loads(
        (Path(__file__).resolve().parent.parent / "rpc-schema" / "openrpc.json").read_text(encoding="utf-8")
    )
    result = await skills_manage({"action": "list"}, agent_loop_factory=_factory(_Registry(_METAS)))

    assert "rows" not in result
    jsonschema.validate(result, {**_PRE_PR_SKILLS_MANAGE_RESULT, "components": schema["components"]})


async def test_list_rows_are_opt_in() -> None:
    factory = _factory(_Registry(_METAS), blocklist=frozenset({"triage"}))

    plain = await skills_manage({"action": "list"}, agent_loop_factory=factory)
    assert set(plain) == {"skills"}

    listed = await skills_manage({"action": "list", "include_rows": True}, agent_loop_factory=factory)
    assert set(listed) == {"skills", "rows"}
    assert listed["rows"]["builtin"] == [
        {"blocked": False, "name": "archive", "source": "builtin"},
        {"blocked": True, "name": "triage", "source": "builtin"},
    ]


async def test_list_block_matching_ignores_name_case_and_marks_each_source() -> None:
    metas = [
        _Meta("Triage", "sort incoming bugs", "builtin", "/b/triage/SKILL.md"),
        _Meta("deploy", "ship a release", "workspace", "/w/deploy/SKILL.md"),
        _Meta("triage", "sort incoming bugs", "workspace", "/w/triage/SKILL.md"),
    ]
    result = await skills_manage(
        {"action": "list", "include_rows": True},
        agent_loop_factory=_factory(_Registry(metas), blocklist=frozenset({"triage"})),
    )

    assert result["rows"]["builtin"] == [{"blocked": True, "name": "Triage", "source": "builtin"}]
    assert result["rows"]["workspace"] == [
        {"blocked": False, "name": "deploy", "source": "workspace"},
        {"blocked": True, "name": "triage", "source": "workspace"},
    ]


async def test_list_reads_the_blocklist_once() -> None:
    reads = {"n": 0}

    class _Skills:
        def __init__(self) -> None:
            self.registry = _Registry(_METAS)

        @property
        def blocklist(self) -> frozenset[str]:
            reads["n"] += 1
            return frozenset({"triage"})

    context = type("_C", (), {"skills": _Skills()})()
    loop = type("_Loop", (), {"context": context, "_skill_hub_client": None})()

    result = await skills_manage(
        {"action": "list", "include_rows": True},
        agent_loop_factory=lambda: loop,
    )

    assert reads["n"] == 1
    assert result["rows"]["builtin"][-1] == {"blocked": True, "name": "triage", "source": "builtin"}


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"action": "list"}, id="omitted"),
        pytest.param({"action": "list", "include_rows": False}, id="false"),
    ],
)
async def test_a_names_only_list_does_not_read_the_blocklist(params: dict) -> None:
    """A names-only request keeps the reader the old handler never needed out of its path.

    The unqualified answer is the pre-existing wire shape, and a client that
    predates the block marker sends it. Reading live policy there would turn a
    broken reader into an internal error for a request whose answer needs only
    the registry.
    """

    class _Skills:
        def __init__(self) -> None:
            self.registry = _Registry(_METAS)
            self.reads = 0

        @property
        def blocklist(self) -> frozenset[str]:
            self.reads += 1
            raise RuntimeError("the names-only list must not read the blocklist")

    skills = _Skills()
    loop = type("_Loop", (), {"context": type("_C", (), {"skills": skills})(), "_skill_hub_client": None})()
    dispatcher = Dispatcher()
    register_skills_methods(dispatcher, agent_loop_factory=lambda: loop)

    response = await dispatcher.dispatch({"jsonrpc": "2.0", "id": 1, "method": "skills.manage", "params": params})

    assert response["result"] == {"skills": {"builtin": ["archive", "triage"], "workspace": ["deploy"]}}
    assert skills.reads == 0


@pytest.mark.parametrize(
    ("extra", "has_rows"),
    [
        pytest.param({}, False, id="omitted"),
        pytest.param({"include_rows": False}, False, id="false"),
        pytest.param({"include_rows": True}, True, id="true"),
    ],
)
async def test_dispatched_list_reads_include_rows_as_a_strict_boolean(extra: dict, has_rows: bool) -> None:
    dispatcher = Dispatcher()
    register_skills_methods(dispatcher, agent_loop_factory=_factory(_Registry(_METAS)))

    response = await dispatcher.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "skills.manage", "params": {"action": "list", **extra}}
    )

    assert "error" not in response, response
    assert ("rows" in response["result"]) is has_rows


async def test_dispatched_list_rejects_a_non_boolean_include_rows() -> None:
    dispatcher = Dispatcher()
    register_skills_methods(dispatcher, agent_loop_factory=_factory(_Registry(_METAS)))

    response = await dispatcher.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "skills.manage",
            "params": {"action": "list", "include_rows": "false"},
        }
    )

    assert response["error"]["code"] == ConfigValidationError.CODE
    assert response["error"]["data"]["detail"] == "include_rows must be a boolean"


async def test_inspect_returns_the_fields_the_panel_renders() -> None:
    result = await skills_manage(
        {"action": "inspect", "query": "deploy"},
        agent_loop_factory=_factory(_Registry(_METAS)),
    )
    assert result["info"] == {
        "name": "deploy",
        "description": "ship a release",
        "category": "workspace",
        "path": "/w/deploy/SKILL.md",
        "body": "",
        "files": [],
        "always": False,
        "hub": False,
        "hub_id": "",
        "install": None,
    }


async def test_inspect_tolerates_the_wrong_case() -> None:
    result = await skills_manage(
        {"action": "inspect", "query": "DePloY"},
        agent_loop_factory=_factory(_Registry(_METAS)),
    )
    assert result["info"]["name"] == "deploy"


async def test_inspect_of_an_unknown_skill_returns_empty_info_not_an_error() -> None:
    result = await skills_manage(
        {"action": "inspect", "query": "nope"},
        agent_loop_factory=_factory(_Registry(_METAS)),
    )
    assert result == {"info": {}}


async def test_search_matches_name_and_description() -> None:
    factory = _factory(_Registry(_METAS))
    by_name = await skills_manage({"action": "search", "query": "arch"}, agent_loop_factory=factory)
    by_desc = await skills_manage({"action": "search", "query": "bugs"}, agent_loop_factory=factory)
    assert [r["name"] for r in by_name["results"]] == ["archive"]
    assert [r["name"] for r in by_desc["results"]] == ["triage"]


async def test_search_adds_hub_hits_that_are_not_installed() -> None:
    hub = _Hub([{"slug": "deploy", "description": "dup"}, {"slug": "canary", "description": "staged rollout"}])
    result = await skills_manage(
        {"action": "search", "query": "deploy"},
        agent_loop_factory=_factory(_Registry(_METAS), hub),
    )
    names = [r["name"] for r in result["results"]]
    assert names.count("deploy") == 1, "an installed skill must not be listed twice"
    assert "canary" in names


async def test_skills_search_and_browse_record_searched_usage(tmp_path: Path) -> None:
    import httpx

    from raven.skill_hub import usage
    from raven.skill_hub.client import SkillHubClient

    items = [
        {"id": "uuid-1", "skill_id": "acme/deploy", "slug": "deploy", "name": "deploy", "description": "ship"},
        {"id": "uuid-2", "skill_id": "acme/canary", "slug": "canary", "name": "canary", "description": "rollout"},
    ]
    client = SkillHubClient(
        "https://hub.test",
        usage_root=tmp_path,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"error": "ok", "status": 0, "result": {"items": items}})
            )
        ),
    )
    factory = _factory(_Registry(_METAS), client)

    await skills_manage({"action": "search", "query": "deploy"}, agent_loop_factory=factory)
    await skills_manage({"action": "browse", "page": 1}, agent_loop_factory=factory)

    assert usage.counts(root=tmp_path) == {"searched": 2, "used": 0}


async def test_a_dead_hub_does_not_take_the_local_results_with_it() -> None:
    hub = _Hub(raises=RuntimeError("connection refused"))
    result = await skills_manage(
        {"action": "search", "query": "deploy"},
        agent_loop_factory=_factory(_Registry(_METAS), hub),
    )
    assert [r["name"] for r in result["results"]] == ["deploy"]


async def test_browse_pages_the_catalogue() -> None:
    hub = _Hub([{"slug": f"skill-{i}", "description": str(i)} for i in range(45)])
    factory = _factory(_Registry(_METAS), hub)

    first = await skills_manage({"action": "browse", "page": 1}, agent_loop_factory=factory)
    assert first["page"] == 1
    assert first["total"] == 45
    assert first["total_pages"] == 3
    assert len(first["items"]) == 20
    assert first["items"][0]["name"] == "skill-0"

    last = await skills_manage({"action": "browse", "page": 3}, agent_loop_factory=factory)
    assert len(last["items"]) == 5


async def test_browse_clamps_a_page_past_the_end() -> None:
    hub = _Hub([{"slug": "only", "description": ""}])
    result = await skills_manage(
        {"action": "browse", "page": 99},
        agent_loop_factory=_factory(_Registry(_METAS), hub),
    )
    assert result["page"] == 1


async def test_browse_without_a_hub_says_so() -> None:
    with pytest.raises(InternalError, match="hub"):
        await skills_manage({"action": "browse"}, agent_loop_factory=_factory(_Registry(_METAS)))


async def test_install_drops_the_registry_cache_so_the_skill_is_loadable() -> None:
    registry = _Registry(_METAS)
    hub = _Hub()
    result = await skills_manage(
        {"action": "install", "query": "canary"},
        agent_loop_factory=_factory(registry, hub),
    )
    assert result == {"installed": True, "name": "canary"}
    assert hub.installed == ["canary"]
    assert registry.invalidated == 1


async def test_an_unknown_action_is_a_typed_error() -> None:
    with pytest.raises(InternalError, match="unknown skills action"):
        await skills_manage({"action": "explode"}, agent_loop_factory=_factory(_Registry(_METAS)))


async def test_no_live_registry_is_a_typed_error() -> None:
    with pytest.raises(InternalError, match="registry"):
        await skills_manage({"action": "list"}, agent_loop_factory=_factory(None))


# ---------------------------------------------------------------------------
# inspect carries the detail page's fields; open stays inside the skill
# ---------------------------------------------------------------------------


def _real_skill(tmp_path: Path, name: str, *, hub: bool = False, meta: dict | None = None) -> _Meta:
    import json

    d = tmp_path / name
    d.mkdir()
    (d / "SKILL.md").write_text(f"# {name}\n\nBody.\n", encoding="utf-8")
    (d / "helper.py").write_text("print(1)\n", encoding="utf-8")
    if hub:
        (d / ".skillhub.json").write_text(json.dumps({"id": f"hub/{name}@v2"}), encoding="utf-8")
    if meta is not None:
        (d / ".install-meta.json").write_text(json.dumps(meta), encoding="utf-8")
    m = _Meta(name, f"{name} does things", "workspace", str(d / "SKILL.md"))
    m.always = name == "always_one"
    return m


async def test_inspect_carries_body_files_and_install_meta(tmp_path: Path) -> None:
    stamp = {
        "slug": "weather",
        "version": "v2",
        "source": "hub",
        "trigger": "use_skill",
        "score_safety": 0.9,
        "installed_at": "2026-09-01T00:00:00+00:00",
    }
    meta = _real_skill(tmp_path, "weather", hub=True, meta=stamp)
    info = (
        await skills_manage({"action": "inspect", "query": "weather"}, agent_loop_factory=_factory(_Registry([meta])))
    )["info"]
    assert info["body"].startswith("# weather")
    assert info["files"] == ["SKILL.md", "helper.py"]
    assert (info["hub"], info["hub_id"]) == (True, "hub/weather@v2")
    assert info["install"] == {
        "installed_at": "2026-09-01T00:00:00+00:00",
        "version": "v2",
        "trigger": "use_skill",
        "source": "hub",
        "score_safety": 0.9,
    }
    assert info["always"] is False


async def test_inspect_without_a_stamp_reports_null_install_and_always(tmp_path: Path) -> None:
    meta = _real_skill(tmp_path, "always_one")
    info = (
        await skills_manage(
            {"action": "inspect", "query": "always_one"}, agent_loop_factory=_factory(_Registry([meta]))
        )
    )["info"]
    assert info["install"] is None
    assert info["hub"] is False
    assert info["always"] is True


async def test_open_launches_a_file_inside_the_skill_and_refuses_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods import console as console_module

    meta = _real_skill(tmp_path, "codeword")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    opened: list[Path] = []
    monkeypatch.setattr(console_module, "_open_with_system", lambda target, app="": opened.append(target))
    factory = _factory(_Registry([meta]))

    assert await skills_manage(
        {"action": "open", "query": "codeword", "file": "helper.py"}, agent_loop_factory=factory
    ) == {"opened": True}
    assert opened == [(tmp_path / "codeword" / "helper.py").resolve()]
    with pytest.raises(ConfigValidationError):
        await skills_manage(
            {"action": "open", "query": "codeword", "file": "../config.json"}, agent_loop_factory=factory
        )
    with pytest.raises(ConfigValidationError):
        await skills_manage({"action": "open", "query": "codeword", "file": "missing.txt"}, agent_loop_factory=factory)
    assert len(opened) == 1


async def test_block_and_unblock_hand_the_fold_to_the_config_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The web page sends the name the row is drawn for. The match is
    ``set_skill_blocked``'s casefold, not JS ``toLowerCase``: ``Straße`` and a
    stored ``STRASSE`` are one entry, so the unblock removes it and the runtime
    reader agrees the skill is no longer hidden."""
    from raven.config import update as config_update
    from raven.config.live import LiveConfig, skill_blocklist
    from raven.rpc.models import SkillsManageResult

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"blocklist": ["STRASSE"]}}), encoding="utf-8")
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    unblocked = await skills_manage({"action": "unblock", "query": "Straße"})
    assert unblocked == {"name": "Straße", "blocked": False, "blocklist": []}
    assert skill_blocklist(LiveConfig(cfg)) == frozenset()
    SkillsManageResult.model_validate(unblocked)

    blocked = await skills_manage({"action": "block", "query": "Straße"})
    assert blocked["blocked"] is True
    assert blocked["blocklist"] == ["Straße"]
    assert skill_blocklist(LiveConfig(cfg)) == frozenset({"strasse"})
    SkillsManageResult.model_validate(blocked)


async def test_project_list_reports_a_block_written_with_another_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch the page draws comes back from the server, not from a fold of its own.

    ``set_skill_blocked`` matches with Python's ``casefold``, where ``STRASSE``
    and ``Straße`` are one entry, and Python's ``casefold`` is not JS
    ``toLowerCase`` (``"Straße".toLowerCase()`` is still ``straße``). So a page
    that asked for a block in one spelling has to read ``project_list`` back to
    learn what the other spelling's row now says.
    """
    from raven.config import loader as config_loader
    from raven.config import update as config_update
    from raven.rpc.models import SkillsManageResult

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"blocklist": []}}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "Straße"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: Straße\ndescription: Street helper\n---\n# Street\n", encoding="utf-8")

    async def listed() -> bool:
        result = await skills_manage(
            {"action": "project_list", "project_dir": str(repo)}, agent_loop_factory=lambda: None
        )
        SkillsManageResult.model_validate(result)
        shown = result["project_skills"]
        assert [s["name"] for s in shown] == ["Straße"]
        return bool(shown[0]["blocked"])

    assert await listed() is False

    await skills_manage({"action": "block", "query": "STRASSE"})
    assert await listed() is True

    await skills_manage({"action": "unblock", "query": "Straße"})
    assert await listed() is False


async def test_project_list_reports_hub_provenance_from_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import loader as config_loader
    from raven.rpc.models import SkillsManageResult

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    hub_dir = repo / ".agents" / "skills" / "hub-skill"
    hub_dir.mkdir(parents=True)
    (hub_dir / "SKILL.md").write_text("---\nname: hub-skill\n---\n", encoding="utf-8")
    (hub_dir / ".skillhub.json").write_text(
        json.dumps({"id": "hub-uuid", "skill_id": "acme/hub-skill", "name": "hub-skill"}),
        encoding="utf-8",
    )
    hand_dir = repo / ".agents" / "skills" / "hand-skill"
    hand_dir.mkdir(parents=True)
    (hand_dir / "SKILL.md").write_text("---\nname: hand-skill\n---\n", encoding="utf-8")

    listed = await skills_manage(
        {"action": "project_list", "project_dir": str(repo)},
        agent_loop_factory=lambda: None,
    )
    SkillsManageResult.model_validate(listed)
    by_name = {row["name"]: row for row in listed["project_skills"]}

    assert (by_name["hub-skill"]["hub"], by_name["hub-skill"]["hub_id"]) == (True, "hub-uuid")
    assert (by_name["hand-skill"]["hub"], by_name["hand-skill"]["hub_id"]) == (False, "")


async def test_block_without_a_name_is_a_typed_error() -> None:
    from raven.rpc.errors import ConfigValidationError

    with pytest.raises(ConfigValidationError, match="skill name"):
        await skills_manage({"action": "block"})


async def test_block_surfaces_an_unwritable_config_as_a_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import update as config_update
    from raven.rpc.errors import ConfigValidationError

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": []}), encoding="utf-8")
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    with pytest.raises(ConfigValidationError, match="object or null"):
        await skills_manage({"action": "block", "query": "x"})


def test_hub_marker_and_install_meta_tolerate_a_corrupt_stamp(tmp_path: Path) -> None:
    from raven.rpc.methods.skills import _hub_marker, _install_meta
    from raven.skill_hub.hub import MARKER

    skill = tmp_path / "corrupt"
    skill.mkdir()
    assert _hub_marker(skill) == (False, "")
    assert _install_meta(skill) is None
    (skill / MARKER).write_text("{not json", encoding="utf-8")
    (skill / ".install-meta.json").write_text("{not json", encoding="utf-8")
    assert _hub_marker(skill) == (True, "")
    assert _install_meta(skill) is None


async def test_open_of_an_unknown_skill_is_a_typed_error() -> None:
    from raven.rpc.errors import ConfigValidationError

    with pytest.raises(ConfigValidationError, match="unknown skill"):
        await skills_manage(
            {"action": "open", "query": "nobody", "file": "SKILL.md"}, agent_loop_factory=_factory(_Registry([]))
        )


async def test_project_list_inspect_and_open_follow_project_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import loader as config_loader
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods import console as console_module
    from raven.rpc.models import SkillsManageResult

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"skillForge": {"blocklist": ["blocked-proj"], "projectSkills": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "packages" / "web"
    sub.mkdir(parents=True)
    for name, body in (
        ("alpha-skill", "---\nname: alpha-skill\ndescription: Project helper\n---\n# Alpha\n\nDetails.\n"),
        ("blocked-proj", "---\nname: blocked-proj\ndescription: Blocked one\n---\n# Blocked\n"),
    ):
        sdir = repo / ".agents" / "skills" / name
        sdir.mkdir(parents=True)
        (sdir / "SKILL.md").write_text(body, encoding="utf-8")
        (sdir / "notes.md").write_text("notes\n", encoding="utf-8")

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    listed = await skills_manage({"action": "project_list", "project_dir": str(sub)}, agent_loop_factory=factory)
    SkillsManageResult.model_validate(listed)
    assert listed["project_dir"] == str(sub.resolve())
    assert "boundary" not in listed and "roots" not in listed
    assert listed["project_skills_enabled"] is True
    assert [(s["name"], s["blocked"], s["source"]) for s in listed["project_skills"]] == [
        ("alpha-skill", False, "project"),
        ("blocked-proj", True, "project"),
    ]

    inspected = await skills_manage(
        {"action": "inspect", "query": "alpha-skill", "project_dir": str(sub)},
        agent_loop_factory=factory,
    )
    SkillsManageResult.model_validate(inspected)
    assert inspected["info"]["category"] == "project"
    assert inspected["info"]["files"] == ["SKILL.md", "notes.md"]
    assert "# Alpha" in str(inspected["info"]["body"])

    opened: list[Path] = []
    monkeypatch.setattr(console_module, "_open_with_system", lambda target, app="": opened.append(target))
    assert await skills_manage(
        {"action": "open", "query": "alpha-skill", "file": "notes.md", "project_dir": str(sub)},
        agent_loop_factory=factory,
    ) == {"opened": True}
    assert opened == [(repo / ".agents" / "skills" / "alpha-skill" / "notes.md").resolve()]

    with pytest.raises(ConfigValidationError):
        await skills_manage(
            {"action": "open", "query": "alpha-skill", "file": "../blocked-proj/SKILL.md", "project_dir": str(sub)},
            agent_loop_factory=factory,
        )

    with pytest.raises(ConfigValidationError, match="existing directory"):
        await skills_manage(
            {"action": "project_list", "project_dir": str(tmp_path / "missing")}, agent_loop_factory=factory
        )


async def test_settings_set_project_skills_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.config import loader as config_loader
    from raven.config import update as config_update
    from raven.rpc.methods.console import settings_get, settings_set

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    before = await settings_get({})
    assert before["project_skills_on"] is True

    res = await settings_set({"key": "skillForge.projectSkills.enabled", "value": False})
    assert res == {"applied": True, "previous": True}
    after = await settings_get({})
    assert after["project_skills_on"] is False


async def test_project_list_without_a_loop_reads_the_config_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway-less caller has no loop workspace, and an unreadable config is off, not fatal."""
    from types import SimpleNamespace

    from raven.config import loader as config_loader
    from raven.rpc.models import SkillsManageResult

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_loader, "load_config", lambda: SimpleNamespace(workspace_path=agent_home))

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: alpha-skill\n---\n", encoding="utf-8")

    listed = await skills_manage({"action": "project_list", "project_dir": str(repo)}, agent_loop_factory=lambda: None)
    SkillsManageResult.model_validate(listed)
    assert listed["project_dir"] == str(repo.resolve())
    assert [s["name"] for s in listed["project_skills"]] == ["alpha-skill"]
    assert listed["project_skills_enabled"] is False


async def test_project_list_reads_the_loop_workspace_not_the_config_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop's own workspace is what says where agent home is.

    A gateway serves sessions whose working directories are not the config's
    workspace, and ``project_skill_roots`` never collects agent home or its
    ancestors. Reading the config here would hand one workspace's roots to a
    loop bound elsewhere: the repository containing agent home would become a
    project of its own.
    """
    from types import SimpleNamespace

    from raven.config import loader as config_loader
    from raven.rpc.models import SkillsManageResult

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: alpha-skill\n---\n", encoding="utf-8")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_loader, "load_config", lambda: SimpleNamespace(workspace_path=elsewhere))

    (repo / "sub").mkdir()
    loop = type("_Loop", (), {"context": None, "workspace": repo / "sub", "_skill_hub_client": None})()

    listed = await skills_manage(
        {"action": "project_list", "project_dir": str(repo / "sub")}, agent_loop_factory=lambda: loop
    )
    SkillsManageResult.model_validate(listed)
    assert listed["project_skills"] == []


def test_blocklist_prefers_the_running_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from raven.config import loader as config_loader
    from raven.rpc.methods.skills import _blocklist

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"blocklist": ["from-config"]}}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    loop = SimpleNamespace(
        context=SimpleNamespace(skills=SimpleNamespace(blocklist=["FromCatalog"])), workspace=tmp_path
    )
    assert _blocklist(lambda: loop) == frozenset({"FromCatalog"})


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"skillForge": {"blocklist": ["Camel"]}}, {"camel"}),
        ({"skill_forge": {"blocklist": ["Snake"]}}, {"snake"}),
        (
            {"skillForge": {"blocklist": ["Camel"]}, "skill_forge": {"blocklist": ["Snake"]}},
            {"camel", "snake"},
        ),
        ({"skillForge": {"other": 1}, "skill_forge": {"blocklist": ["Snake"]}}, {"snake"}),
        ({"skillForge": {"blocklist": ["Camel"]}, "skill_forge": {"other": 1}}, {"camel"}),
    ],
)
def test_blocklist_merges_both_skill_forge_spellings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: dict, expected: set[str]
) -> None:
    """A file holding both spellings is read as one setting.

    The loader's migrations walk ``skillForge`` and ``skill_forge`` alike, and
    the runtime unions both blocklists before it folds them
    (``config.live.skill_blocklist``). Reading one block here would report a
    skill as on while the runtime refuses it, so the two are unioned the same
    way -- a name only one block lists is still blocked.
    """
    from raven.config import loader as config_loader
    from raven.rpc.methods.skills import _blocklist

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    assert _blocklist(lambda: None) == frozenset(expected)


def test_blocklist_matches_the_runtime_reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page's answer and the runtime's must name the same blocked set.

    ``config.live.skill_blocklist`` is what refuses a skill at advertising time,
    so a page that read the file differently would draw a switch as on for a
    skill the agent never offers. Both spellings carry entries here on purpose.
    """
    from raven.config import loader as config_loader
    from raven.config.live import LiveConfig, skill_blocklist
    from raven.rpc.methods.skills import _blocklist

    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "skillForge": {"blocklist": ["Camel", "STRASSE"]},
                "skill_forge": {"blocklist": ["Snake"]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    assert _blocklist(lambda: None) == skill_blocklist(LiveConfig(cfg))


def test_resolve_project_dir_rejects_empty_and_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.skills import _resolve_project_dir

    with pytest.raises(ConfigValidationError, match="required"):
        _resolve_project_dir("   ")

    # The gateway's cwd is not the page's choice, so a relative path would name
    # a folder nobody picked. ``fs.dirs`` refuses the same spelling.
    with pytest.raises(ConfigValidationError, match="absolute"):
        _resolve_project_dir("some/relative/project")

    real_is_dir = Path.is_dir

    def _raise_for_boom(self: Path) -> bool:
        if self.name == "boom-dir":
            raise OSError("permission denied")
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _raise_for_boom)
    with pytest.raises(ConfigValidationError, match="unreadable"):
        _resolve_project_dir(str(tmp_path / "boom-dir"))


def test_safe_project_files_skips_escaping_and_guarded_entries(tmp_path: Path) -> None:
    from raven.memory_engine.skill_forge.project_skills import ProjectRoots
    from raven.rpc.methods.skills import _safe_project_files
    from tests.test_skill_forge_project_skills import _symlink_to

    repo = tmp_path / "repo"
    skill_dir = repo / ".agents" / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("x", encoding="utf-8")
    (skill_dir / ".hidden").write_text("x", encoding="utf-8")
    (skill_dir / "sub").mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    _symlink_to(skill_dir / "escape.txt", outside)
    _symlink_to(skill_dir / "loop", skill_dir / "loop")
    # The repo's own file, inside the boundary but outside the skill directory:
    # only the directory check drops it, so a row listed here is a row `open`
    # then refuses.
    (repo / "README.md").write_text("x", encoding="utf-8")
    _symlink_to(skill_dir / "readme.txt", repo / "README.md")

    assert _safe_project_files(tmp_path / "missing", None) == []
    assert _safe_project_files(skill_dir, ProjectRoots((skill_dir,), repo, ())) == ["SKILL.md"]
    assert _safe_project_files(skill_dir, ProjectRoots((skill_dir,), tmp_path / "elsewhere", ())) == []
    assert _safe_project_files(skill_dir, ProjectRoots((skill_dir,), repo, (skill_dir,))) == []


async def test_project_inspect_matches_case_and_reports_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import loader as config_loader

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"projectSkills": {"enabled": True}}}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        "---\nname: alpha-skill\ndescription: Project helper\n---\n# Alpha\n", encoding="utf-8"
    )

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    matched = await skills_manage(
        {"action": "inspect", "query": "ALPHA-SKILL", "project_dir": str(repo)}, agent_loop_factory=factory
    )
    assert matched["info"]["name"] == "alpha-skill"
    assert matched["info"]["category"] == "project"

    unknown = await skills_manage(
        {"action": "inspect", "query": "nobody", "project_dir": str(repo)}, agent_loop_factory=factory
    )
    assert unknown == {"info": {}}


async def test_open_refuses_a_project_file_outside_the_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.memory_engine.skill_forge.project_skills import ProjectRoots
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods import skills as skills_module

    skill_dir = tmp_path / "proj" / ".agents" / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("x", encoding="utf-8")
    meta = type("_Meta", (), {"name": "alpha", "path": skill_dir / "SKILL.md", "description": "d"})()
    roots = ProjectRoots((skill_dir.parent,), tmp_path / "other-boundary", ())

    async def _fake_project_skills(project_dir: str, factory: object) -> tuple[Path, ProjectRoots, list[object]]:
        return skill_dir.parent.parent.parent, roots, [meta]

    monkeypatch.setattr(skills_module, "_project_skills_for_dir", _fake_project_skills)
    with pytest.raises(ConfigValidationError, match="inside the skill directory"):
        await skills_manage(
            {"action": "open", "query": "alpha", "file": "SKILL.md", "project_dir": str(skill_dir)},
            agent_loop_factory=lambda: None,
        )


async def test_project_inspect_reads_the_shared_project_skill_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two reads of one project parse its ``SKILL.md`` files once.

    The runtime already keeps one index per project in
    ``shared_project_skill_cache``; a second parse here would put every project
    skill's frontmatter back through the disk on each page click.
    """
    from raven.config import loader as config_loader
    from raven.memory_engine.skill_forge import project_skills as project_skills_module

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"projectSkills": {"enabled": True}}}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: alpha-skill\n---\n# Alpha\n", encoding="utf-8")

    builds = 0
    real_read = project_skills_module.read_project_skills

    def _counting_read(roots: object) -> list[object]:
        nonlocal builds
        builds += 1
        return real_read(roots)

    monkeypatch.setattr(project_skills_module, "read_project_skills", _counting_read)

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    for _ in range(2):
        inspected = await skills_manage(
            {"action": "inspect", "query": "alpha-skill", "project_dir": str(repo)}, agent_loop_factory=factory
        )
        assert inspected["info"]["name"] == "alpha-skill"

    assert builds == 1


async def test_project_inspect_and_open_are_fenced_by_restrict_to_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project branch reads and launches a folder the user picked.

    With ``tools.restrictToWorkspace`` on, ``fs.open`` refuses a file outside
    the workspace. ``inspect`` hands the page the same text and ``open`` starts
    the desktop opener on it, so both must answer like the viewer; fencing only
    the project branch keeps the registry branch (built-in and Hub skills under
    agent home) working.
    """
    from raven.config import loader as config_loader
    from raven.rpc import files as files_module
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods import console as console_module

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"projectSkills": {"enabled": True}}}), encoding="utf-8")

    def _config(restrict: bool) -> object:
        loaded = config_loader.load_config()
        loaded.agents.defaults.workspace = str(agent_home)
        loaded.tools.restrict_to_workspace = restrict
        return loaded

    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(files_module, "load_config", lambda: _config(True))

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: alpha-skill\n---\n# Alpha\n", encoding="utf-8")

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    with pytest.raises(ConfigValidationError, match="outside allowed directories"):
        await skills_manage(
            {"action": "inspect", "query": "alpha-skill", "project_dir": str(repo)},
            agent_loop_factory=factory,
        )

    opened: list[Path] = []
    monkeypatch.setattr(console_module, "_open_with_system", lambda target, app="": opened.append(target))
    with pytest.raises(ConfigValidationError, match="outside allowed directories"):
        await skills_manage(
            {"action": "open", "query": "alpha-skill", "file": "SKILL.md", "project_dir": str(repo)},
            agent_loop_factory=factory,
        )
    assert opened == []

    builtin = tmp_path / "registry_home" / "builtin-skill"
    builtin.mkdir(parents=True)
    (builtin / "SKILL.md").write_text("# Built-in\n", encoding="utf-8")
    registry = _Registry([_Meta("builtin-skill", "d", "builtin", str(builtin / "SKILL.md"))])
    assert await skills_manage(
        {"action": "open", "query": "builtin-skill", "file": "SKILL.md"},
        agent_loop_factory=_factory(registry),
    ) == {"opened": True}
    assert opened == [(builtin / "SKILL.md").resolve()]


async def test_project_inspect_and_open_read_freely_when_the_fence_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fence is the switch's, not a new workspace jail on the project picker."""
    from raven.config import loader as config_loader
    from raven.rpc import files as files_module
    from raven.rpc.methods import console as console_module

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"skillForge": {"projectSkills": {"enabled": True}}}), encoding="utf-8")

    def _config() -> object:
        loaded = config_loader.load_config()
        loaded.agents.defaults.workspace = str(agent_home)
        loaded.tools.restrict_to_workspace = False
        return loaded

    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(files_module, "load_config", lambda: _config())

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sdir = repo / ".agents" / "skills" / "alpha-skill"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: alpha-skill\n---\n# Alpha\n", encoding="utf-8")

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    inspected = await skills_manage(
        {"action": "inspect", "query": "alpha-skill", "project_dir": str(repo)}, agent_loop_factory=factory
    )
    assert "# Alpha" in str(inspected["info"]["body"])

    opened: list[Path] = []
    monkeypatch.setattr(console_module, "_open_with_system", lambda target, app="": opened.append(target))
    assert await skills_manage(
        {"action": "open", "query": "alpha-skill", "file": "SKILL.md", "project_dir": str(repo)},
        agent_loop_factory=factory,
    ) == {"opened": True}
    assert opened == [(sdir / "SKILL.md").resolve()]


async def test_settings_set_rejects_a_non_boolean_project_switches_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import loader as config_loader
    from raven.config import update as config_update
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.console import settings_set

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    with pytest.raises(ConfigValidationError, match="boolean"):
        await settings_set({"key": "skillForge.projectSkills.enabled", "value": "on"})


@pytest.mark.parametrize("payload", [{"skillForge": 1}, {"skillForge": {"projectSkills": 1}}])
async def test_settings_set_reports_a_malformed_project_skills_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: dict
) -> None:
    from raven.config import loader as config_loader
    from raven.config import update as config_update
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.console import settings_set

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)
    monkeypatch.setattr(config_update, "get_config_path", lambda: cfg)

    with pytest.raises(ConfigValidationError, match="must be an object"):
        await settings_set({"key": "skillForge.projectSkills.enabled", "value": False})


async def test_project_inspect_reports_hub_provenance_from_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.config import loader as config_loader
    from raven.rpc.models import SkillsManageResult

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_loader, "get_config_path", lambda: cfg)

    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    hub_dir = repo / ".agents" / "skills" / "hub-skill"
    hub_dir.mkdir(parents=True)
    (hub_dir / "SKILL.md").write_text("---\nname: hub-skill\n---\n# Hub\n", encoding="utf-8")
    (hub_dir / ".skillhub.json").write_text(
        json.dumps({"id": "hub-uuid", "skill_id": "acme/hub-skill", "name": "hub-skill"}),
        encoding="utf-8",
    )
    hand_dir = repo / ".agents" / "skills" / "hand-skill"
    hand_dir.mkdir(parents=True)
    (hand_dir / "SKILL.md").write_text("---\nname: hand-skill\n---\n# Hand\n", encoding="utf-8")

    loop = type("_Loop", (), {"context": None, "workspace": agent_home, "_skill_hub_client": None})()
    factory = lambda: loop  # noqa: E731

    hub_info = await skills_manage(
        {"action": "inspect", "query": "hub-skill", "project_dir": str(repo)}, agent_loop_factory=factory
    )
    hand_info = await skills_manage(
        {"action": "inspect", "query": "hand-skill", "project_dir": str(repo)}, agent_loop_factory=factory
    )

    SkillsManageResult.model_validate(hub_info)
    SkillsManageResult.model_validate(hand_info)
    assert (hub_info["info"]["hub"], hub_info["info"]["hub_id"]) == (True, "hub-uuid")
    assert (hand_info["info"]["hub"], hand_info["info"]["hub_id"]) == (False, "")
