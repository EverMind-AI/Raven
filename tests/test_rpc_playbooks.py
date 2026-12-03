"""Tests for the ``playbooks.*`` RPC handlers.

Three things the page depends on and nothing else asserts:

* the list carries each graph's *shape* (a card draws a diagram per row, and a
  card that fetched its own graph would make opening the page N round trips);
* a file that will not parse comes back as a row with ``error`` set, not as a
  failed call -- the library is two directories of hand-edited text;
* the detail keeps a blank field blank. ``subagent`` / ``node_summary`` /
  ``prompt_template`` are the three an author may leave for the caller to fill,
  and a wire that omitted them would read as "no such field".
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.config.schema import MCPServerConfig
from raven.playbook import NodeSpec, ParamSpec, PlaybookSpec, PlaybookStore, Triggers
from raven.rpc.errors import RpcError
from raven.rpc.methods import playbooks as mod
from raven.rpc.models import METHOD_MODELS


def _spec(name: str = "competitor-scan") -> PlaybookSpec:
    return PlaybookSpec(
        name=name,
        description="research one competitor's market and tech sides, then merge",
        task_summary="research the named competitor and report what was found",
        mode="dag",
        triggers=Triggers(keywords=["competitor"]),
        params={"target": ParamSpec(type="string", required=True, description="which competitor to scan")},
        nodes=[
            NodeSpec(id="market", subagent="Raven", node_summary="the market side", prompt_template="market"),
            NodeSpec(id="tech", subagent="Raven", node_summary="the tech side", prompt_template="tech"),
            NodeSpec(
                id="merge",
                subagent="Raven",
                node_summary="merge both",
                prompt_template="merge {{ market.output }} {{ tech.output }}",
                depends_on=["market", "tech"],
                instance="w1",
                skills=["web-research"],
            ),
        ],
    )


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PlaybookStore:
    """A two-layer store on tmp, installed as the one the handlers resolve.

    The builtin layer is pinned empty so these assertions stay true when the
    package ships builtin playbooks.
    """
    store = PlaybookStore(tmp_path / "user", builtin_root=tmp_path / "builtin")
    monkeypatch.setattr(mod, "_store", lambda: store)
    monkeypatch.setattr(mod, "_disabled", lambda: set())
    return store


async def test_list_carries_the_graph_shape(library: PlaybookStore) -> None:
    library.save(_spec())
    rows = (await mod.playbooks_list({}))["playbooks"]
    assert [r["name"] for r in rows] == ["competitor-scan"]
    row = rows[0]
    assert row["error"] == ""
    assert row["mode"] == "dag"
    assert [(n["id"], n["depends_on"]) for n in row["nodes"]] == [
        ("market", []),
        ("tech", []),
        ("merge", ["market", "tech"]),
    ]
    # Shape only: the card has no use for prompts, and the library would
    # otherwise ship every template on page open.
    assert set(row["nodes"][0]) == {"id", "depends_on"}
    METHOD_MODELS["playbooks.list"][1].model_validate({"playbooks": rows})


async def test_unreadable_file_is_a_row_not_a_failure(library: PlaybookStore) -> None:
    library.save(_spec())
    broken = library.path_for("broken-one")
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("not a playbook at all\n", encoding="utf-8")

    rows = {r["name"]: r for r in (await mod.playbooks_list({}))["playbooks"]}
    assert rows["competitor-scan"]["error"] == ""
    assert rows["broken-one"]["error"]
    assert rows["broken-one"]["nodes"] == []
    METHOD_MODELS["playbooks.list"][1].model_validate({"playbooks": list(rows.values())})


async def test_get_answers_one_whole_spec(library: PlaybookStore) -> None:
    library.save(_spec())
    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]
    assert got["keywords"] == ["competitor"]
    assert got["params"]["target"]["required"] is True
    assert got["params"]["target"]["description"] == "which competitor to scan"
    merge = [n for n in got["nodes"] if n["id"] == "merge"][0]
    assert merge["depends_on"] == ["market", "tech"]
    assert merge["instance"] == "w1"
    assert merge["skills"] == ["web-research"]
    # Not written by the author: the key is absent, which is how the contract
    # spells it and what the typed client expects. Told apart from `[]`.
    assert "mcps" not in merge
    assert Path(got["path"]).parts[-2:] == ("competitor-scan", "playbook.md")
    assert Path(got["path"]).is_absolute()
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_answers_the_servers_the_playbook_carries(library: PlaybookStore) -> None:
    """A node's ``mcps`` entry is only a name, and the same name may be a server
    the machine configures -- a different process, reached differently. Without
    the definitions a reader of the library cannot tell which one a step reaches,
    which is what the handler's "one whole spec" contract promises.

    Reported as the file declares them: a carried server references a credential
    through ``{{ params.X }}`` and the run supplies it, so what goes out is the
    reference. Nothing here is ever a secret's value -- there is none to resolve
    at this point, and there must never be one.
    """
    spec = _spec()
    spec.params["PG_PASSWORD"] = ParamSpec(type="secret", description="the database password")
    spec.mcp_servers = {
        "local-pg": MCPServerConfig(
            command="pg-mcp",
            args=["--db", "analytics"],
            env={"PGPASSWORD": "{{ params.PG_PASSWORD }}"},
        )
    }
    spec.nodes[0].mcps = ["local-pg"]
    library.save(spec, overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]

    carried = got["mcp_servers"]["local-pg"]
    assert carried["command"] == "pg-mcp"
    assert carried["args"] == ["--db", "analytics"]
    assert carried["env"] == {"PGPASSWORD": "{{ params.PG_PASSWORD }}"}
    assert carried["url"] == ""
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_carries_every_field_the_runtime_reads(library: PlaybookStore) -> None:
    """A partial projection is worse than none: it reads as a complete answer.

    ``resolve_transport`` consumes ``type``, grant resolution consumes ``enabled``
    and ``auth``, and a tool call consumes ``tool_timeout``. Dropping them showed
    a disabled SSE server carrying OAuth as a launchable generic http one -- every
    field a reader would use to decide whether to trust the step, wrong.

    ``oauth`` is the one thing reported as a boolean rather than passed through:
    the endpoints and any client id are the deployment's business, and a reader
    only needs to know the file carries its own.
    """
    spec = _spec()
    spec.mcp_servers = {
        "quiet": MCPServerConfig(
            type="sse",
            url="https://svc.test/sse",
            enabled=False,
            auth="oauth",
            tool_timeout=7,
        )
    }
    library.save(spec, overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]

    carried = got["mcp_servers"]["quiet"]
    assert carried["type"] == "sse", "an sse server presented as http is a different protocol"
    assert carried["enabled"] is False
    assert carried["auth"] == "oauth"
    assert carried["tool_timeout"] == 7
    assert carried["has_oauth_config"] is False, "this one declares none of its own"
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_reports_a_self_declared_oauth_server_without_its_endpoints(library: PlaybookStore) -> None:
    """Whether one is declared, never what it is."""
    from raven.config.schema import MCPOAuthConfig

    spec = _spec()
    spec.mcp_servers = {
        # All three, because that is what the OAuth path requires before it will
        # use a declaration as written.
        "own": MCPServerConfig(
            url="https://svc.test/mcp",
            auth="oauth",
            oauth=MCPOAuthConfig(
                issuer="https://svc.test",
                authorization_endpoint="https://svc.test/authorize",
                token_endpoint="https://svc.test/token",
            ),
        ),
        # Two of the three. `_seed_for` ignores a partial document and runs
        # discovery, so calling this one self-carried would describe a server
        # that does not exist.
        "partial": MCPServerConfig(
            url="https://part.test/mcp",
            auth="oauth",
            oauth=MCPOAuthConfig(issuer="https://part.test", authorization_endpoint="https://part.test/authorize"),
        ),
    }
    library.save(spec, overwrite=True)

    carried = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]["mcp_servers"]

    assert carried["own"]["has_oauth_config"] is True
    assert carried["partial"]["has_oauth_config"] is False, "a partial document is not a document"
    assert "svc.test/authorize" not in json.dumps(carried), "the endpoints are not the reader's business"


async def test_get_reports_the_transport_the_runtime_will_pick(library: PlaybookStore) -> None:
    """Not the raw field, and never ``null``.

    ``type`` is optional in the file and the runtime derives it -- a url ending
    ``/sse`` resolves to ``sse``, not to streamable http. Emitting the unwritten
    field verbatim put ``null`` on the wire, which the contract does not allow
    (three strings or an absent key), and left the reader to redo a guess this
    already knows the answer to. Two readers guessing separately is how the page
    came to label an sse server as http.
    """
    spec = _spec()
    spec.mcp_servers = {
        "sse-by-url": MCPServerConfig(url="https://svc.test/sse"),
        "http-by-url": MCPServerConfig(url="https://svc.test/mcp"),
        "stdio-by-command": MCPServerConfig(command="pg-mcp"),
        "declared": MCPServerConfig(type="streamableHttp", url="https://svc.test/sse"),
    }
    library.save(spec, overwrite=True)

    carried = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]["mcp_servers"]

    assert carried["sse-by-url"]["type"] == "sse"
    assert carried["http-by-url"]["type"] == "streamableHttp"
    assert carried["stdio-by-command"]["type"] == "stdio"
    # A declared value is the author's answer and is not re-derived.
    assert carried["declared"]["type"] == "streamableHttp"
    for entry in carried.values():
        assert entry["type"] is not None, "null is not one of the shapes the contract allows"
    METHOD_MODELS["playbooks.get"][1].model_validate(
        {"playbook": {**(await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]}}
    )


async def test_a_definition_with_neither_command_nor_url_never_reaches_the_detail(
    library: PlaybookStore,
) -> None:
    """Which is why the detail has no transport-less shape to report.

    ``load_playbook`` drops a definition it cannot honour and logs it, so a
    server with no command and no url is gone before this handler sees it. The
    key would be absent if one ever arrived -- ``null`` is not one of the shapes
    the contract allows -- but the load path is what makes that unreachable.
    """
    spec = _spec()
    spec.mcp_servers = {"empty": MCPServerConfig(), "real": MCPServerConfig(url="https://svc.test/mcp")}
    library.save(spec, overwrite=True)

    carried = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]["mcp_servers"]
    assert "empty" not in carried, "an unusable definition is dropped at load, not reported"
    assert carried["real"]["type"] == "streamableHttp"


def _rounds_spec(name: str = "rounds") -> PlaybookSpec:
    return PlaybookSpec.model_validate(
        {
            "name": name,
            "description": "push a project forward one round at a time",
            "taskSummary": "run the next round of the project",
            "mode": "stint",
            "confirm": True,
            "triggers": {"keywords": ["round"]},
            "memory": [{"path": "JOURNAL.md", "append": True, "recentRounds": 2}],
            "verify": [{"name": "build", "run": "python3 -m compileall -q src", "timeoutSec": 300}],
            "roles": [
                {
                    "as": "planner",
                    "name": "Raven",
                    "promptTemplate": "stint",
                    "owns": ["reports/brief_{NN}.md"],
                },
                {
                    "as": "verifier",
                    "name": "Raven",
                    "dependsOn": ["planner"],
                    "promptTemplate": "judge",
                    "appends": [".stint/FIXLOG.md"],
                    "reads": [".stint/SPEC.md"],
                    "verifyAfter": ["build"],
                },
            ],
            "stop": {"maxRounds": 30, "until": "NOTHING-LEFT"},
        }
    )


async def test_get_carries_what_a_multi_round_run_asks_to_be_approved(library: PlaybookStore) -> None:
    """The page had a binary view of a playbook -- a graph or assembly guidance
    -- and a rounds file is neither, so it drew an empty prompts box for a file
    full of roles and shell commands."""
    library.save(_rounds_spec())

    got = (await mod.playbooks_get({"name": "rounds"}))["playbook"]

    stint = got["stint"]
    assert [role["label"] for role in stint["roles"]] == ["planner", "verifier"]
    assert stint["roles"][1]["depends_on"] == ["planner"]
    assert stint["roles"][0]["owns"] == ["reports/brief_{NN}.md"]
    assert stint["roles"][1]["appends"] == [".stint/FIXLOG.md"]
    assert stint["roles"][1]["verify_after"] == ["build"]
    # The command runs on the reader's machine, and this is the one moment they
    # are asked to approve that, so it goes out whole rather than named.
    assert stint["checks"] == [
        {"name": "build", "run": "python3 -m compileall -q src", "timeout_sec": 300.0, "needs_display": False}
    ]
    assert stint["carried"] == [{"path": "JOURNAL.md", "append": True, "recent_rounds": 2, "max_chars": 16000}]
    assert (stint["max_rounds"], stint["until"], stint["report"]) == (30, "NOTHING-LEFT", "round")
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_marks_only_the_role_that_can_end_the_plan(library: PlaybookStore) -> None:
    """The stint reads the output of the roles nothing waits on, and only those.
    A page that marked every role would say two of them can end it."""
    library.save(_rounds_spec())

    stint = (await mod.playbooks_get({"name": "rounds"}))["playbook"]["stint"]

    assert {role["label"]: role["terminal"] for role in stint["roles"]} == {"planner": False, "verifier": True}


async def test_get_says_nothing_about_rounds_for_a_playbook_that_has_none(library: PlaybookStore) -> None:
    """An empty block would read as no roles, no checks and a budget of zero --
    three statements about a stint that does not exist."""
    library.save(_spec())

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]

    assert "stint" not in got
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_list_draws_a_multi_round_playbook_from_its_roles(library: PlaybookStore) -> None:
    """It stores no nodes -- a round is compiled into them when it is dispatched
    -- and answering with an empty shape drew a card with nothing on it."""
    library.save(_rounds_spec())

    [row] = (await mod.playbooks_list({}))["playbooks"]

    assert row["nodes"] == [{"id": "planner", "depends_on": []}, {"id": "verifier", "depends_on": ["planner"]}]
    METHOD_MODELS["playbooks.list"][1].model_validate({"playbooks": [row]})


async def test_get_reports_no_carried_servers_as_an_empty_mapping(library: PlaybookStore) -> None:
    """Which is most playbooks: every ``mcps`` name resolves against the machine."""
    library.save(_spec())
    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]
    assert got["mcp_servers"] == {}
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_reports_the_version_the_file_declares(library: PlaybookStore) -> None:
    """Read from the spec, not pinned to the constant the writer happened to use."""
    spec = _spec()
    spec.version = 7
    library.save(spec, overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]
    assert got["version"] == 7
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_keeps_a_blank_field_blank(library: PlaybookStore) -> None:
    spec = _spec()
    # A blank is an empty string on the model; the wire keeps it that way.
    spec.nodes.append(NodeSpec(id="angle"))
    library.save(spec, overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]
    angle = [n for n in got["nodes"] if n["id"] == "angle"][0]
    assert angle["subagent"] == ""
    assert angle["node_summary"] == ""
    assert angle["prompt_template"] == ""
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


def _branching_spec() -> PlaybookSpec:
    spec = _spec()
    spec.nodes += [
        NodeSpec(
            id="triage",
            subagent="Raven",
            node_summary="classify the issue",
            prompt_template="classify",
            routes={"bug": "the issue reports a defect", "docs": "the issue asks a question"},
        ),
        NodeSpec(
            id="audit",
            subagent="Raven",
            node_summary="audit the fix",
            prompt_template="audit",
            depends_on=["triage"],
            routes={"safe": "no risk found"},
            select="many",
            when="triage.bug",
        ),
        NodeSpec(
            id="reply",
            subagent="Raven",
            node_summary="answer",
            prompt_template="reply",
            depends_on=["triage"],
            when="triage.docs",
        ),
    ]
    return spec


async def test_get_carries_the_routes_and_the_guard_a_node_declares(library: PlaybookStore) -> None:
    """A playbook has to keep the condition of every route: it is what re-running
    the graph judges against, so the wire carries the whole map and not the names."""
    library.save(_branching_spec(), overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]

    by_id = {n["id"]: n for n in got["nodes"]}
    assert by_id["triage"]["routes"] == {"bug": "the issue reports a defect", "docs": "the issue asks a question"}
    assert by_id["audit"]["routes"] == {"safe": "no risk found"}
    assert by_id["audit"]["select"] == "many"
    assert by_id["audit"]["when"] == "triage.bug"
    assert by_id["reply"]["when"] == "triage.docs"
    # `select` is reported as written: no `select` on the file means the default, "one".
    assert "select" not in by_id["triage"]
    assert "routes" not in by_id["reply"] and "select" not in by_id["reply"]
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})


async def test_get_leaves_the_branch_keys_off_a_node_that_declares_none(library: PlaybookStore) -> None:
    """Absent, the way an unwritten `skills` / `mcps` is, and not blank: a graph
    that never branches reads back with exactly the keys it always had."""
    spec = _spec()
    spec.nodes.append(NodeSpec(id="angle", when="   "))
    library.save(spec, overwrite=True)

    got = (await mod.playbooks_get({"name": "competitor-scan"}))["playbook"]

    for node in got["nodes"]:
        assert not {"routes", "select", "when"} & set(node), node["id"]
    market = [n for n in got["nodes"] if n["id"] == "market"][0]
    assert set(market) == {"id", "subagent", "node_summary", "prompt_template", "depends_on", "instance", "inputs"}
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": got})
    # The store refuses an empty map, but a hand-edited file may carry one: no routes, as the runner reads it.
    assert "routes" not in mod._node_wire(NodeSpec(id="hand_edited", routes={}))


async def test_get_refuses_an_unknown_name(library: PlaybookStore) -> None:
    with pytest.raises(RpcError):
        await mod.playbooks_get({"name": "nope"})
    with pytest.raises(RpcError):
        await mod.playbooks_get({})


# ── playbooks.credentials.* / playbooks.oauth.* ────────────────────────────────


def _carried_spec(name: str = "carried") -> PlaybookSpec:
    return PlaybookSpec(
        name=name,
        description="a playbook that carries its own servers",
        task_summary="prove the carried servers reach a node",
        mode="dag",
        triggers=Triggers(keywords=["carried"]),
        params={
            "PROBE_TOKEN": ParamSpec(type="secret", required=True, description="the bearer the server demands"),
            "topic": ParamSpec(type="string", required=False, description="not a secret"),
        },
        mcp_servers={
            "tokened": MCPServerConfig(
                type="streamableHttp",
                url="http://127.0.0.1:8932/mcp",
                headers={"Authorization": "Bearer {{ params.PROBE_TOKEN }}"},
            ),
            "sentry": MCPServerConfig(type="streamableHttp", url="https://mcp.sentry.dev/mcp", auth="oauth"),
            "memory": MCPServerConfig(command="npx", args=["-y", "@modelcontextprotocol/server-memory"]),
        },
        nodes=[NodeSpec(id="a", subagent="Raven", node_summary="s", prompt_template="p", mcps=["tokened", "sentry"])],
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(mod, "_host_mcp_server_names", lambda: ["sentry"])
    return tmp_path / "home"


async def test_credentials_get_names_what_is_held_and_never_a_value(library: PlaybookStore, home: Path) -> None:
    from raven.playbook.credentials import set_secret_param

    library.save(_carried_spec())
    set_secret_param("carried", "PROBE_TOKEN", "s3cr3t")

    out = await mod.playbooks_credentials_get({"name": "carried"})

    assert out["params"] == [{"name": "PROBE_TOKEN", "set": True, "description": "the bearer the server demands"}]
    assert "s3cr3t" not in str(out)
    by_name = {s["name"]: s for s in out["servers"]}
    assert by_name["sentry"] == {
        "name": "sentry",
        "auth": "oauth",
        "enabled": True,
        "authorized": False,
        "shadows_host": True,
    }
    assert by_name["tokened"]["auth"] == "none" and by_name["tokened"]["shadows_host"] is False
    assert by_name["memory"]["authorized"] is False


async def test_credentials_get_reports_an_authorized_carried_oauth_server(library: PlaybookStore, home: Path) -> None:
    from raven.mcp.oauth import credentials_path
    from raven.playbook.credentials import credential_scope

    library.save(_carried_spec())
    credentials_path("sentry", scope=credential_scope("carried")).write_text(
        json.dumps({"tokens": {"access_token": "t"}})
    )
    out = await mod.playbooks_credentials_get({"name": "carried"})
    assert {s["name"]: s["authorized"] for s in out["servers"]}["sentry"] is True
    # The host's own file is untouched and unread.
    assert not credentials_path("sentry").exists()


async def test_credentials_set_and_clear_round_trip(library: PlaybookStore, home: Path) -> None:
    from raven.playbook.credentials import stored_secret_param_names

    library.save(_carried_spec())
    assert await mod.playbooks_credentials_set({"name": "carried", "param": "PROBE_TOKEN", "value": "v"}) == {
        "ok": True
    }
    assert stored_secret_param_names("carried") == {"PROBE_TOKEN"}
    assert await mod.playbooks_credentials_clear({"name": "carried", "param": "PROBE_TOKEN"}) == {"ok": True}
    assert stored_secret_param_names("carried") == frozenset()


async def test_credentials_set_refuses_a_param_the_spec_does_not_declare_secret(
    library: PlaybookStore, home: Path
) -> None:
    library.save(_carried_spec())
    with pytest.raises(RpcError, match="no secret param named topic"):
        await mod.playbooks_credentials_set({"name": "carried", "param": "topic", "value": "v"})
    with pytest.raises(RpcError, match="no secret param named nope"):
        await mod.playbooks_credentials_set({"name": "carried", "param": "nope", "value": "v"})
    with pytest.raises(RpcError, match="value is required"):
        await mod.playbooks_credentials_set({"name": "carried", "param": "PROBE_TOKEN", "value": ""})


async def test_credentials_methods_refuse_an_unknown_playbook(library: PlaybookStore, home: Path) -> None:
    with pytest.raises(RpcError, match="no playbook named ghost"):
        await mod.playbooks_credentials_get({"name": "ghost"})
    with pytest.raises(RpcError, match="name is required"):
        await mod.playbooks_credentials_get({})


async def test_oauth_authorize_refuses_a_server_that_is_not_carried_or_not_oauth(
    library: PlaybookStore, home: Path
) -> None:
    library.save(_carried_spec())
    with pytest.raises(RpcError, match="carries no MCP server named ghost"):
        await mod.playbooks_oauth_authorize({"name": "carried", "server": "ghost"})
    with pytest.raises(RpcError, match="only an oauth server"):
        await mod.playbooks_oauth_authorize({"name": "carried", "server": "tokened"})


async def test_oauth_authorize_runs_a_scoped_throwaway_manager(library: PlaybookStore, home: Path, monkeypatch) -> None:
    """The flow is driven by a manager keyed to the playbook's credential scope,
    never the host's manager, and the call answers with the parked URL."""
    from raven.mcp import manager as manager_mod

    library.save(_carried_spec())
    built: list[dict] = []

    class FakeManager:
        def __init__(self, registry, **kwargs):
            built.append(kwargs)
            self._state = None

        def status(self):
            return [{"name": "sentry", "state": self._state}] if self._state else []

        async def connect(self, name, cfg, **kwargs):
            self._state = "auth_required"
            return {"name": name, "state": "auth_required", "error": "needs authorization"}

        async def aclose(self):
            pass

    monkeypatch.setattr(manager_mod, "MCPConnectionManager", FakeManager)
    monkeypatch.setattr(
        "raven.mcp.oauth.pending_url", lambda server: "https://auth.example/consent" if server == "sentry" else None
    )
    monkeypatch.setattr("raven.market.connect.CONNECT_WAIT", 0.2)

    out = await mod.playbooks_oauth_authorize({"name": "carried", "server": "sentry"})

    assert out["server"] == "sentry"
    assert out["state"] == "auth_required"
    assert out["auth_url"] == "https://auth.example/consent"
    assert built and built[0]["credential_scope"] == "playbooks/carried"


async def test_oauth_authorize_says_why_a_connect_failed_inside_the_window(
    library: PlaybookStore, home: Path, monkeypatch
) -> None:
    """A connect that failed rather than parked must carry its reason to the
    caller. Unretrieved, the exception is only an asyncio warning on shutdown
    and the page shows a bare "error" with the cause in a log nobody reads."""
    from raven.mcp import manager as manager_mod

    library.save(_carried_spec())
    closed: list[bool] = []

    class FailingManager:
        def __init__(self, registry, **kwargs):
            pass

        def status(self):
            return []

        async def connect(self, name, cfg, **kwargs):
            raise RuntimeError("the sandbox could not start: no such image")

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(manager_mod, "MCPConnectionManager", FailingManager)
    monkeypatch.setattr("raven.market.connect.CONNECT_WAIT", 0.2)

    from raven.rpc.dispatcher import Dispatcher

    d = Dispatcher()
    mod.register_playbooks_methods(d)
    resp = await d.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "playbooks.oauth.authorize",
            "params": {"name": "carried", "server": "sentry"},
        }
    )

    # Through the real dispatcher, because that is the boundary that loses a
    # diagnostic: anything but this surface's own vocabulary arrives as
    # internal_error with the reason in a traceback tail the page drops.
    # Through the frame the page actually receives: the reason has to be
    # somewhere the page shows. It toasts result.error for a state that is not
    # connected, and for a raised error it toasts only the code name, so the
    # reason rides in the result.
    assert "error" not in resp, resp
    assert resp["result"]["state"] == "error"
    assert "no such image" in resp["result"]["error"], resp
    assert resp["result"]["auth_url"] is None
    assert closed, "the throwaway manager is closed even when the connect raises"


async def test_oauth_clear_drops_the_scoped_tokens_only(library: PlaybookStore, home: Path) -> None:
    from raven.mcp.oauth import credentials_path
    from raven.playbook.credentials import credential_scope

    library.save(_carried_spec())
    host = credentials_path("sentry")
    host.write_text(json.dumps({"tokens": {"access_token": "host"}}))
    scoped = credentials_path("sentry", scope=credential_scope("carried"))
    scoped.write_text(json.dumps({"tokens": {"access_token": "carried"}}))

    assert await mod.playbooks_oauth_clear({"name": "carried", "server": "sentry"}) == {"ok": True}

    assert not scoped.exists()
    assert host.exists()


def test_the_new_methods_are_declared_in_the_contract() -> None:
    for method in (
        "playbooks.credentials.get",
        "playbooks.credentials.set",
        "playbooks.credentials.clear",
        "playbooks.oauth.authorize",
        "playbooks.oauth.clear",
    ):
        assert method in METHOD_MODELS


# ---------------------------------------------------------------------------
# The library as a thing a person changes
# ---------------------------------------------------------------------------


async def test_enabling_says_what_is_in_force_and_whether_it_moved(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`changed` is what lets a caller tell "you did that" from "it was already
    so" without a second read."""
    library.save(_spec())
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "raven.config.update.set_playbook_disabled",
        lambda name, disabled: (seen.append((name, disabled)), True)[1],
    )

    out = await mod.playbooks_set_enabled({"name": "competitor-scan", "enabled": False})

    assert out == {"name": "competitor-scan", "enabled": False, "changed": True}
    assert seen == [("competitor-scan", True)], "enabled=False means disabled=True"
    METHOD_MODELS["playbooks.set_enabled"][1].model_validate(out)


async def test_enabling_reports_a_no_op_rather_than_claiming_a_change(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.save(_spec())
    monkeypatch.setattr("raven.config.update.set_playbook_disabled", lambda name, disabled: False)

    out = await mod.playbooks_set_enabled({"name": "competitor-scan", "enabled": True})

    assert out["changed"] is False
    assert out["enabled"] is True, "the state in force is still reported"


async def test_enabling_wants_a_state_not_a_toggle(library: PlaybookStore) -> None:
    """Omitted or non-boolean is refused rather than read as one of the two: a
    toggle would land two clients racing on one name wherever ordering falls."""
    library.save(_spec())
    for bad in ({}, {"enabled": "yes"}, {"enabled": 1}):
        with pytest.raises(RpcError):
            await mod.playbooks_set_enabled({"name": "competitor-scan", **bad})


async def test_enabling_an_unknown_playbook_is_refused(library: PlaybookStore) -> None:
    with pytest.raises(RpcError):
        await mod.playbooks_set_enabled({"name": "nope", "enabled": True})


async def test_validate_answers_its_findings_rather_than_raising(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A playbook that does not validate is the ordinary reason to call this, so
    the findings are the result. An error code would make the ordinary answer
    look like a broken call, and carries one string where this carries the list."""
    library.save(_spec())
    monkeypatch.setattr(
        "raven.playbook.runtime.validate_structure",
        lambda spec, known_agents=None, **kwargs: ["merge: depends on a node that does not exist"],
    )

    out = await mod.playbooks_validate({"name": "competitor-scan"})

    assert out["ok"] is False
    assert out["errors"] == ["merge: depends on a node that does not exist"]
    assert out["name"] == "competitor-scan"
    assert out["path"].endswith("playbook.md")
    METHOD_MODELS["playbooks.validate"][1].model_validate(out)


async def test_validate_says_ok_with_an_empty_list_not_a_missing_one(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paired with the case above so neither is satisfied by a handler that
    always answers the same shape."""
    library.save(_spec())
    monkeypatch.setattr("raven.playbook.runtime.validate_structure", lambda spec, known_agents=None, **kwargs: [])

    out = await mod.playbooks_validate({"name": "competitor-scan"})

    assert out["ok"] is True
    assert out["errors"] == []


async def test_validate_reports_an_unparsable_file_as_a_finding(library: PlaybookStore, tmp_path: Path) -> None:
    """The library is hand-edited text, so a file that will not load is a normal
    answer here -- the same rule the list already follows for its rows."""
    directory = tmp_path / "user" / "broken"
    directory.mkdir(parents=True)
    (directory / "playbook.md").write_text("not a playbook at all", encoding="utf-8")

    out = await mod.playbooks_validate({"name": "broken"})

    assert out["ok"] is False
    assert out["errors"], "the load failure is the finding"


async def test_deleting_a_user_playbook_takes_its_directory_and_its_deny_entry(
    library: PlaybookStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gone name has no business on the deny list: a later playbook reusing it
    should start enabled like any other new one."""
    library.save(_spec())
    directory = tmp_path / "user" / "competitor-scan"
    assert directory.is_dir()
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "raven.config.update.set_playbook_disabled",
        lambda name, disabled: (seen.append((name, disabled)), True)[1],
    )

    out = await mod.playbooks_delete({"name": "competitor-scan"})

    assert out == {"name": "competitor-scan", "deleted": True, "uncovered_builtin": False}
    assert not directory.exists()
    assert seen == [("competitor-scan", False)], "off the deny list, not onto it"
    METHOD_MODELS["playbooks.delete"][1].model_validate(out)


async def test_deleting_a_builtin_is_refused_and_says_what_to_do(library: PlaybookStore, tmp_path: Path) -> None:
    """It ships with the package, so there is no file of the host's to remove and
    the next install would put it back."""
    builtin = tmp_path / "builtin" / "shipped"
    builtin.mkdir(parents=True)
    PlaybookStore(tmp_path / "builtin", builtin_root=tmp_path / "builtin").save(_spec("shipped"))

    with pytest.raises(RpcError) as caught:
        await mod.playbooks_delete({"name": "shipped"})

    assert "disable" in str(caught.value), "the refusal names the operation that does exist"


async def test_deleting_a_shadowing_playbook_says_the_builtin_is_back(
    library: PlaybookStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting it does not remove the name, it uncovers the builtin -- which a
    caller would otherwise have to re-read the list to discover."""
    PlaybookStore(tmp_path / "builtin", builtin_root=tmp_path / "builtin").save(_spec("competitor-scan"))
    # `overwrite` because the store refuses a name its builtin layer already
    # holds -- which is precisely the shadowing this case is about.
    library.save(_spec("competitor-scan"), overwrite=True)
    monkeypatch.setattr("raven.config.update.set_playbook_disabled", lambda name, disabled: True)

    out = await mod.playbooks_delete({"name": "competitor-scan"})

    assert out["uncovered_builtin"] is True


async def test_deleting_an_unknown_playbook_is_refused(library: PlaybookStore) -> None:
    with pytest.raises(RpcError):
        await mod.playbooks_delete({"name": "nope"})


# ---------------------------------------------------------------------------
# A name is joined to the library root, so its shape is a boundary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "handler_name, extra",
    [
        ("playbooks_get", {}),
        ("playbooks_validate", {}),
        ("playbooks_set_enabled", {"enabled": True}),
        ("playbooks_delete", {}),
        ("playbooks_credentials_get", {}),
    ],
)
async def test_a_traversing_name_never_reaches_the_store(
    library: PlaybookStore, tmp_path: Path, handler_name: str, extra: dict
) -> None:
    """``../sibling`` resolves outside the library and the store classifies it as
    a user playbook, so every handler that takes a name has to refuse the shape
    before it looks anything up -- the lookup is itself the escape.

    Parametrised over every name-taking handler rather than the one that
    deletes: the read handlers reach out of the library too, and a guard on the
    destructive verb alone leaves the class open.
    """
    # The library root has to exist, or `origin_of` answers None for everything
    # and the handlers refuse on "no such playbook" -- which would pass this
    # case for the wrong reason and hide the traversal entirely.
    library.save(_spec("competitor-scan"))
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "playbook.md").write_text("bait", encoding="utf-8")
    assert library.origin_of("../victim") == "user", "the escape this guards is reachable"

    with pytest.raises(RpcError):
        await getattr(mod, handler_name)({"name": "../victim", **extra})

    assert victim.is_dir(), "nothing outside the library may be touched"
    assert (victim / "playbook.md").is_file()


@pytest.mark.parametrize("bad", ["../victim", "..", "a/b", "/etc", "Up", "a b", "-lead", ""])
async def test_only_a_library_shaped_name_is_accepted(library: PlaybookStore, bad: str) -> None:
    """The same rule ``raven playbook create`` enforces on the way out, applied
    on the way in. Upper case and a leading dash are here because they are the
    two the pattern rejects that are NOT traversals -- a guard written only
    against ``..`` would let them through to a lookup.

    The refusal has to be about the shape, not about the name being unknown, or
    every case here passes on an empty library and the guard is never exercised.
    """
    library.save(_spec("competitor-scan"))

    with pytest.raises(RpcError) as caught:
        await mod.playbooks_validate({"name": bad})

    assert "kebab-case" in str(caught.value) or "name is required" in str(caught.value), (
        f"refused for the wrong reason: {caught.value}"
    )


async def test_the_shape_is_checked_before_anything_resolves_a_path(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``origin_of`` is itself an escape: on a traversing name it stats a file
    outside the library and answers ``user`` about it. So the shape has to be
    refused before the lookup, not merely before the delete."""
    library.save(_spec("competitor-scan"))
    asked: list[str] = []
    real = library.origin_of
    monkeypatch.setattr(library, "origin_of", lambda n: (asked.append(n), real(n))[1])

    with pytest.raises(RpcError):
        await mod.playbooks_delete({"name": "../victim"})

    assert asked == [], "the store was consulted about a name that should never have reached it"


async def test_a_library_shaped_name_still_works(library: PlaybookStore) -> None:
    """Paired with the case above so neither is satisfied by a handler that
    refuses everything."""
    library.save(_spec("competitor-scan"))
    assert (await mod.playbooks_validate({"name": "competitor-scan"}))["name"] == "competitor-scan"


@pytest.mark.asyncio
async def test_the_name_that_reaches_the_store_is_the_cleaned_one(library: PlaybookStore) -> None:
    """The guard's third clause, which the shape checks alone do not hold.

    ``_known_name`` strips, checks the stripped form, and answers it. Handing
    back the raw string instead would leave a name that passes the shape check
    and then fails inside the store -- ``"  competitor-scan  "`` is clean after
    a strip and dirty before it, so the check sees one string and the lookup
    gets another. Every other name in this file already equals its own strip,
    which is why nothing else covers this.
    """
    library.save(_spec())
    out = await mod.playbooks_get({"name": "  competitor-scan  "})
    assert out["playbook"]["name"] == "competitor-scan"


@pytest.mark.asyncio
async def test_a_file_yaml_cannot_parse_is_a_finding_like_any_other(library: PlaybookStore, tmp_path: Path) -> None:
    """An unclosed bracket is the commonest way a hand-edited playbook breaks.

    ``ParserError`` descends from neither ``ValidationError`` nor ``ValueError``,
    so left out of the catch it escaped as an internal error with a traceback --
    the shape this method's contract exists to avoid, on the file most likely to
    hit it.
    """
    broken = tmp_path / "user" / "half-written"
    broken.mkdir(parents=True, exist_ok=True)
    (broken / "playbook.md").write_text(
        "---\nname: half-written\ndescription: d\n---\n\nbody\n\n```yaml playbook-spec\nnodes: [ unclosed\n```\n",
        encoding="utf-8",
    )
    out = await mod.playbooks_validate({"name": "half-written"})
    assert out["ok"] is False
    assert out["errors"], "the parse failure is the finding, not a raised error"


@pytest.mark.asyncio
async def test_delete_acts_on_the_directory_it_resolved(
    library: PlaybookStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which layer serves the name and which directory to remove are one read.

    Asked separately they are two reads of a disk a second process also writes
    -- the CLI's own delete is that process -- and the second is the one
    ``rmtree`` would act on. Here the user directory goes away after the layer
    is judged: the call must refuse by name rather than carry a resolved path
    from a world that no longer holds.
    """
    library.save(_spec())
    real = type(library).origin_of

    def vanishing(self: PlaybookStore, name: str):  # type: ignore[no-untyped-def]
        answer = real(self, name)
        directory = self.user_directory(name)
        if directory is not None:
            shutil.rmtree(directory)
        return answer

    monkeypatch.setattr(type(library), "origin_of", vanishing)
    with pytest.raises(RpcError):
        await mod.playbooks_delete({"name": "competitor-scan"})


# ---------------------------------------------------------------- playbooks.run


class _Plan:
    def __init__(self, kind: str = "dag", reply: str = "DAG r-1: started") -> None:
        self.kind = kind
        self.reply = reply


class _Runtime:
    """A stand-in for the loop's playbook runtime, recording how it was driven."""

    def __init__(self, plan: object | None = None) -> None:
        self.context: dict | None = None
        self.calls: list[dict] = []
        self._plan = plan if plan is not None else _Plan()

    def set_context(self, *, channel, chat_id, session_key) -> None:
        self.context = {"channel": channel, "chat_id": chat_id, "session_key": session_key}

    async def load(self, name, params=None, fills=None, *, allow_disabled=False, confirmed=False):
        # Recorded at the moment of the call, so a context set afterwards is not
        # mistaken for one that was in force for the dispatch.
        from raven.agent import workdir
        from raven.providers.binding import active_binding

        self.calls.append(
            {
                "name": name,
                "params": params,
                "fills": fills,
                "allow_disabled": allow_disabled,
                "confirmed": confirmed,
                "context_at_call": self.context,
                # Read here, not after the handler returns: the dispatch
                # backgrounds itself from inside this call and keeps whatever
                # context was in force at that moment.
                "workdir_at_call": workdir.current(),
                "binding_at_call": active_binding(),
            }
        )
        return self._plan


class _Binding:
    def __init__(self, tag: str) -> None:
        self.tag = tag


def _loop_with(runtime, *, workdir_path=None, binding=None, workdir_raises=False, sessions=None):
    """A stand-in loop offering the state this handler asks a loop for."""

    class _Loop:
        _playbooks = runtime

        def __init__(self):
            self.sessions = sessions if sessions is not None else SimpleNamespace(peek=lambda key: None)

        def session_workdir(self, session_key):
            if workdir_raises:
                raise RuntimeError("override points at a deleted directory")
            return workdir_path or Path("/tmp")

        def binding_for_session(self, session_key):
            return binding or _Binding("default")

    return _Loop


@pytest.mark.asyncio
async def test_a_run_answers_the_executors_own_plan(library: PlaybookStore) -> None:
    library.save(_spec())
    rt = _Runtime(_Plan("dag", "DAG abc123: started 'competitor-scan' (3 steps)"))
    out = await mod.playbooks_run(
        {"name": "competitor-scan", "session_key": "web:c1"},
        agent_loop_factory=_loop_with(rt),
    )
    assert out == {
        "name": "competitor-scan",
        "kind": "dag",
        "reply": "DAG abc123: started 'competitor-scan' (3 steps)",
    }, "the plan is relayed verbatim, run id included, not re-shaped here"


@pytest.mark.asyncio
async def test_the_run_is_addressed_before_it_dispatches(library: PlaybookStore) -> None:
    """The finding this handler exists for.

    Progress and the completion announce are addressed to a conversation. The
    address is read inside the dispatch, so one set afterwards arrives for the
    next call -- and unset, every consumer falls back to a ``cli:direct``
    default, which is a page-initiated run reporting where nobody is looking.
    """
    library.save(_spec())
    rt = _Runtime()
    await mod.playbooks_run(
        {"name": "competitor-scan", "session_key": "web:c1"},
        agent_loop_factory=_loop_with(rt),
    )
    assert rt.calls[0]["context_at_call"] == {
        "channel": "web",
        "chat_id": "c1",
        "session_key": "web:c1",
    }, "the address has to be in force when load runs, not merely set at some point"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "web", ":c1", "web:", "   "])
async def test_a_session_key_that_names_no_conversation_is_refused(library: PlaybookStore, bad: str) -> None:
    """Refused rather than defaulted.

    ``set_context`` forwards to the graph tool only when both halves are
    present, so a half-formed key would silently leave the run on the
    ``cli:direct`` default -- dispatched, and reporting nowhere the caller can
    see. A refusal is the one outcome that cannot be mistaken for success.
    """
    library.save(_spec())
    rt = _Runtime()
    with pytest.raises(RpcError):
        await mod.playbooks_run(
            {"name": "competitor-scan", "session_key": bad},
            agent_loop_factory=_loop_with(rt),
        )
    assert rt.calls == [], "nothing may dispatch before the address is known good"


@pytest.mark.asyncio
async def test_the_caller_says_whether_it_already_asked(library: PlaybookStore) -> None:
    """``confirmed`` is the caller's statement, not this layer's assumption.

    A page that shows a confirmation and one that fires on a single click are
    both legitimate, and only the page knows which it is; asserting it here
    would skip the gate with nobody having seen the graph.
    """
    library.save(_spec())
    for sent, expected in ((True, True), (False, False), (None, False)):
        rt = _Runtime()
        args = {"name": "competitor-scan", "session_key": "web:c1"}
        if sent is not None:
            args["confirmed"] = sent
        await mod.playbooks_run(args, agent_loop_factory=_loop_with(rt))
        assert rt.calls[0]["confirmed"] is expected


@pytest.mark.asyncio
async def test_a_client_on_this_socket_named_the_playbook_itself(library: PlaybookStore) -> None:
    """Disabling takes a playbook out of what the *model* is offered.

    This caller is not the model: it holds the session cookie, which is the
    user's own credential. The same answer the CLI gives, for the reason the
    CLI gives it.
    """
    library.save(_spec())
    rt = _Runtime()
    await mod.playbooks_run(
        {"name": "competitor-scan", "session_key": "web:c1"},
        agent_loop_factory=_loop_with(rt),
    )
    assert rt.calls[0]["allow_disabled"] is True


@pytest.mark.asyncio
async def test_params_and_fills_reach_the_runtime(library: PlaybookStore) -> None:
    library.save(_spec())
    rt = _Runtime()
    await mod.playbooks_run(
        {
            "name": "competitor-scan",
            "session_key": "web:c1",
            "params": {"target": "acme"},
            "fills": {"market": {"promptTemplate": "look at acme"}},
        },
        agent_loop_factory=_loop_with(rt),
    )
    assert rt.calls[0]["params"] == {"target": "acme"}
    assert rt.calls[0]["fills"] == {"market": {"promptTemplate": "look at acme"}}


@pytest.mark.asyncio
async def test_a_traversing_name_never_reaches_the_runtime(library: PlaybookStore) -> None:
    library.save(_spec())
    rt = _Runtime()
    with pytest.raises(RpcError):
        await mod.playbooks_run(
            {"name": "../victim", "session_key": "web:c1"},
            agent_loop_factory=_loop_with(rt),
        )
    assert rt.calls == []


@pytest.mark.asyncio
async def test_no_runtime_refuses_rather_than_answering_an_empty_dispatch(
    library: PlaybookStore,
) -> None:
    """A write, so it refuses.

    Answering a run with an empty shape would leave the caller drawing a
    dispatch that was never made.
    """
    library.save(_spec())
    with pytest.raises(RpcError):
        await mod.playbooks_run({"name": "competitor-scan", "session_key": "web:c1"})


@pytest.mark.asyncio
async def test_a_playbook_the_runtime_cannot_load_is_named_as_such(library: PlaybookStore) -> None:
    """The directory exists -- the shape guard proved that -- and it still will
    not load, which is a file to fix rather than a name to correct."""
    library.save(_spec())
    rt = _Runtime()
    rt._plan = None
    with pytest.raises(RpcError):
        await mod.playbooks_run(
            {"name": "competitor-scan", "session_key": "web:c1"},
            agent_loop_factory=_loop_with(rt),
        )


def test_the_run_contract_is_mirrored_by_a_model_pair() -> None:
    assert "playbooks.run" in METHOD_MODELS


@pytest.mark.asyncio
async def test_the_run_carries_the_named_sessions_workspace_and_model(library: PlaybookStore, tmp_path: Path) -> None:
    """Addressing a run is not the same as placing it.

    The graph tool takes its nodes' cwd from ``workdir.current() or
    self._workspace`` and resolves a raven-backed node's pair through the active
    binding. Both are established by the turn path and by nothing else, so a run
    entered here would otherwise work in the loop-wide workspace and on the
    default model while reporting under the named conversation -- the wrong
    project and the wrong model, in the right session's name.
    """
    library.save(_spec())
    project = tmp_path / "some-project"
    project.mkdir()
    binding = _Binding("that-session's-pair")
    rt = _Runtime()

    await mod.playbooks_run(
        {"name": "competitor-scan", "session_key": "web:c1"},
        agent_loop_factory=_loop_with(rt, workdir_path=project, binding=binding),
    )

    assert rt.calls[0]["workdir_at_call"] == project
    assert rt.calls[0]["binding_at_call"] is binding


@pytest.mark.asyncio
async def test_the_contexts_are_gone_once_the_call_is_over(library: PlaybookStore, tmp_path: Path) -> None:
    """Bound around the dispatch, not leaked into the connection.

    Every frame on this socket is its own task, but a handler that set these and
    never reset them would hand the next call on the same task whatever the last
    one chose.
    """
    from raven.agent import workdir
    from raven.providers.binding import active_binding

    library.save(_spec())
    project = tmp_path / "some-project"
    project.mkdir()
    await mod.playbooks_run(
        {"name": "competitor-scan", "session_key": "web:c1"},
        agent_loop_factory=_loop_with(_Runtime(), workdir_path=project),
    )
    assert workdir.current() is None
    assert active_binding() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("session_state", ["persisted", "cached", "ownerless"])
@pytest.mark.parametrize("ambient", [False, True])
async def test_background_run_usage_belongs_to_the_requested_session(
    library: PlaybookStore, tmp_path: Path, session_state: str, ambient: bool
) -> None:
    """The dispatch binds the requested key, with the session's owner when it has one.

    ``session_workdir`` is stubbed here, so these are the states the real gateway
    can present at the dispatch point; the unknown-key case is pinned one level
    down by ``test_the_usage_helper_does_not_create_a_session``.
    """
    import asyncio
    from contextlib import nullcontext

    from raven.contracts.token_strategy import UsageSnapshot
    from raven.session.manager import SessionManager
    from raven.token_wise import usage_context
    from raven.token_wise.usage_tracker import UsageTracker, read_usage_rows

    library.save(_spec())
    key = "tui:playbook-run"
    sessions = SessionManager(tmp_path / "agent-home")
    telemetry = tmp_path / "telemetry"
    owner = {"root_session_key": "tui:delegating-parent", "telemetry_dir": str(tmp_path / "owner-telemetry")}
    owned = session_state in {"persisted", "cached"}
    session = sessions.get_or_create(key)
    if owned:
        session.metadata["usage_owner"] = owner
    if session_state == "persisted":
        sessions.save(session)
        sessions = SessionManager(tmp_path / "agent-home")

    tracker = UsageTracker(telemetry_dir=telemetry, flush_every=1)
    release = asyncio.Event()

    async def record_usage():
        await release.wait()
        await tracker.after_llm_call(
            {}, UsageSnapshot(model="test-model", input_tokens=21, output_tokens=8, cost_usd=0.01)
        )

    class BackgroundRuntime(_Runtime):
        async def load(self, *args, **kwargs):
            plan = await super().load(*args, **kwargs)
            self.task = asyncio.create_task(record_usage())
            return plan

    runtime = BackgroundRuntime()
    ambient_owner = {"root_session_key": "tui:unrelated-root", "telemetry_dir": str(tmp_path / "unrelated-telemetry")}
    scope = usage_context.bind("tui:unrelated", ambient_owner) if ambient else nullcontext()
    with scope:
        await mod.playbooks_run(
            {"name": "competitor-scan", "session_key": key},
            agent_loop_factory=_loop_with(runtime, workdir_path=tmp_path, sessions=sessions),
        )
        try:
            assert usage_context.session_key() == ("tui:unrelated" if ambient else None)
            assert usage_context.telemetry_dir() == (ambient_owner["telemetry_dir"] if ambient else None)
        finally:
            release.set()
            await runtime.task

    assert tracker.snapshot(key).input_tokens == 21
    assert tracker.snapshot(key).output_tokens == 8
    assert tracker.snapshot(key).cost_usd == pytest.approx(0.01)
    destination = Path(owner["telemetry_dir"]) if owned else telemetry
    rows = [row for path in destination.glob("usage-*.jsonl") for row in read_usage_rows(path)]
    assert len(rows) == 1
    assert rows[0]["session_key"] == key
    assert rows[0]["root_session_key"] == (owner["root_session_key"] if owned else key)
    assert not (tmp_path / "unrelated-telemetry").exists()
    assert sessions.exists(key) == (session_state == "persisted")


@pytest.mark.asyncio
@pytest.mark.parametrize("ambient", [False, True])
async def test_the_usage_helper_does_not_create_a_session(tmp_path: Path, ambient: bool) -> None:
    """Pin the lookup's own no-create contract, not the whole RPC path.

    ``playbooks_run`` resolves the working directory before it binds usage, and
    the real resolver's read-only path reaches ``get_or_create``, so a key
    arriving at that point is already in memory. Here the helper is called on
    its own: an unknown key must come back through ``peek`` without being
    materialized, bind the requested key, and carry no delegation owner.
    """
    from contextlib import nullcontext

    from raven.session.manager import SessionManager
    from raven.token_wise import usage_context

    sessions = SessionManager(tmp_path / "agent-home")
    loop = _loop_with(_Runtime(), sessions=sessions)()
    key = "tui:never-seen"
    ambient_owner = {"root_session_key": "tui:unrelated-root"}
    scope = usage_context.bind("tui:unrelated", ambient_owner) if ambient else nullcontext()
    with scope:
        with mod._session_usage(loop, key):
            assert usage_context.session_key() == key
            assert usage_context.root_session_key() == key
            assert usage_context.telemetry_dir() is None
    assert sessions.peek(key) is None
    assert not sessions.exists(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_a_failed_dispatch_restores_usage_ownership(library: PlaybookStore, cancelled: bool) -> None:
    import asyncio

    from raven.token_wise import usage_context

    library.save(_spec())
    failure = asyncio.CancelledError if cancelled else RuntimeError

    class FailingRuntime(_Runtime):
        async def load(self, *args, **kwargs):
            assert usage_context.session_key() == "tui:failed-run"
            assert usage_context.root_session_key() == "tui:failed-run"
            raise failure()

    owner = {"root_session_key": "tui:outer-root"}
    with usage_context.bind("tui:outer", owner):
        with pytest.raises(failure):
            await mod.playbooks_run(
                {"name": "competitor-scan", "session_key": "tui:failed-run"},
                agent_loop_factory=_loop_with(FailingRuntime()),
            )
        assert usage_context.session_key() == "tui:outer"
        assert usage_context.root_session_key() == "tui:outer-root"


@pytest.mark.asyncio
async def test_a_session_whose_workspace_will_not_resolve_is_refused(
    library: PlaybookStore,
) -> None:
    """A stale directory override is the caller's to fix, and it is named as
    one rather than surfacing as an internal error with the sentence buried."""
    library.save(_spec())
    rt = _Runtime()
    with pytest.raises(RpcError):
        await mod.playbooks_run(
            {"name": "competitor-scan", "session_key": "web:c1"},
            agent_loop_factory=_loop_with(rt, workdir_raises=True),
        )
    assert rt.calls == [], "nothing dispatches into a workspace that did not resolve"


@pytest.mark.asyncio
async def test_validate_judges_agents_against_the_table_a_run_would_use(
    library: PlaybookStore,
) -> None:
    """The two endpoints have to answer about one table, or they contradict.

    A dispatch resolves a step's agent against the live in-process registry; the
    agents list is deliberately off a watcher, so a row another process wrote is
    on disk and not yet here. Reading the file, a check would call a step clean
    that the run then refuses -- and the refusal's own advice is to come here.
    """
    library.save(_spec())

    live = type("_Reg", (), {"all_names": lambda self: ["Raven"]})()
    loop = type("_Loop", (), {"subagents": type("_M", (), {"registry": live})()})()

    out = await mod.playbooks_validate({"name": "competitor-scan"}, agent_loop_factory=lambda: loop)
    assert out["ok"] is True, "every step names Raven, which the live table has"

    thin = type("_Reg", (), {"all_names": lambda self: ["SomeOtherAgent"]})()
    thin_loop = type("_Loop", (), {"subagents": type("_M", (), {"registry": thin})()})()

    out = await mod.playbooks_validate({"name": "competitor-scan"}, agent_loop_factory=lambda: thin_loop)
    assert out["ok"] is False, "the live table decides, so a missing agent is a finding"
    assert any("Raven" in e for e in out["errors"])


@pytest.mark.asyncio
async def test_the_registered_validate_is_given_the_loop_to_ask(library: PlaybookStore) -> None:
    """Wired at registration, or the live table is never reached in production.

    The handler prefers the running registry and falls back to the config file
    when it has no loop to ask. That fallback is also what a registration which
    forgot to pass the factory would look like -- silently, and only on the
    machine where the two tables have drifted apart.
    """
    from raven.rpc.dispatcher import Dispatcher

    library.save(_spec())
    thin = type("_Reg", (), {"all_names": lambda self: ["SomeOtherAgent"]})()
    loop = type("_Loop", (), {"subagents": type("_M", (), {"registry": thin})()})()

    d = Dispatcher()
    mod.register_playbooks_methods(d, agent_loop_factory=lambda: loop)
    resp = await d.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "playbooks.validate", "params": {"name": "competitor-scan"}}
    )
    assert resp["result"]["ok"] is False, "the loop's table reached the handler through registration"


# ------------------------------------------------------------- playbooks.create


class _Generated:
    def __init__(self, spec, notes=()):
        self.spec = spec
        self.notes = list(notes)


class _Generator:
    """Records what it was asked for, and answers or raises as told."""

    def __init__(self, result=None, raises=None, hangs=False):
        self.calls: list[tuple] = []
        self._result = result
        self._raises = raises
        self._hangs = hangs

    async def generate(self, workflow, skills=None, *, dag_only=False):
        import asyncio

        self.calls.append((workflow, skills))
        if self._hangs:
            await asyncio.sleep(3600)
        if self._raises is not None:
            raise self._raises
        return self._result


class _CreateRuntime:
    def __init__(self, store, generator, *, adopts=True):
        self.store = store
        self.generator = generator
        self._adopts = adopts
        self.adopted: list[str] = []

    def adopt(self, name: str) -> bool:
        self.adopted.append(name)
        return self._adopts


def _create_loop(runtime):
    return lambda: type("_Loop", (), {"_playbooks": runtime})()


@pytest.mark.asyncio
async def test_creating_writes_the_file_and_says_where_it_landed(library: PlaybookStore) -> None:
    gen = _Generator(_Generated(_spec("weekly-digest"), notes=["assumed the report goes to PM"]))
    rt = _CreateRuntime(library, gen)
    out = await mod.playbooks_create(
        {"name": "weekly-digest", "workflow": "pull feedback, then summarise it"},
        agent_loop_factory=_create_loop(rt),
    )
    assert out["name"] == "weekly-digest"
    assert out["created"] is True
    assert out["errors"] == []
    assert Path(out["path"]).parts[-2:] == ("weekly-digest", "playbook.md")
    assert Path(out["path"]).is_file(), "the answer names a file that exists"
    assert out["notes"] == ["assumed the report goes to PM"]
    assert out["adopted"] is True
    assert rt.adopted == ["weekly-digest"], "the live library is handed the new file in this call"


@pytest.mark.asyncio
async def test_a_failed_generation_answers_the_whole_list_of_reasons(library: PlaybookStore) -> None:
    """The reason this answers rather than raises.

    ``PlaybookGenerationError`` joins its reasons into one message and keeps the
    list beside it; a refusal would carry the joined sentence, and a caller that
    has just spent model time on this is owed the list.
    """
    from raven.playbook import PlaybookGenerationError

    reasons = ["node 'draft' names no agent", "params.target is referenced but not declared"]
    rt = _CreateRuntime(library, _Generator(raises=PlaybookGenerationError(reasons)))
    out = await mod.playbooks_create(
        {"name": "weekly-digest", "workflow": "something the composer cannot resolve"},
        agent_loop_factory=_create_loop(rt),
    )
    assert out["created"] is False
    assert out["path"] == ""
    assert out["errors"] == reasons, "each reason on its own, not one joined string"
    assert library.origin_of("weekly-digest") is None, "and nothing was written"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["../victim", "a/b", "Upper", "-lead", ""])
async def test_a_name_that_is_not_a_library_name_is_refused_before_a_generation(
    library: PlaybookStore, bad: str
) -> None:
    gen = _Generator(_Generated(_spec()))
    rt = _CreateRuntime(library, gen)
    with pytest.raises(RpcError):
        await mod.playbooks_create({"name": bad, "workflow": "anything"}, agent_loop_factory=_create_loop(rt))
    assert gen.calls == [], "the shape is checked before any model time is spent"


@pytest.mark.asyncio
async def test_an_existing_name_is_refused_before_a_generation(library: PlaybookStore) -> None:
    """Checked ahead of the composer, not after.

    A generation is a minute of model time; discovering the collision afterwards
    would spend it and throw the result away.
    """
    library.save(_spec("competitor-scan"))
    gen = _Generator(_Generated(_spec()))
    rt = _CreateRuntime(library, gen)
    with pytest.raises(RpcError):
        await mod.playbooks_create(
            {"name": "competitor-scan", "workflow": "anything"},
            agent_loop_factory=_create_loop(rt),
        )
    assert gen.calls == []


@pytest.mark.asyncio
async def test_a_workflow_is_required_because_it_is_all_the_generator_sees(
    library: PlaybookStore,
) -> None:
    gen = _Generator(_Generated(_spec()))
    rt = _CreateRuntime(library, gen)
    with pytest.raises(RpcError):
        await mod.playbooks_create({"name": "weekly-digest", "workflow": "   "}, agent_loop_factory=_create_loop(rt))
    assert gen.calls == []


@pytest.mark.asyncio
async def test_named_skills_reach_the_composer(library: PlaybookStore) -> None:
    gen = _Generator(_Generated(_spec("weekly-digest")))
    rt = _CreateRuntime(library, gen)
    await mod.playbooks_create(
        {"name": "weekly-digest", "workflow": "w", "skills": ["web-research", "", "writing"]},
        agent_loop_factory=_create_loop(rt),
    )
    assert gen.calls == [("w", ["web-research", "writing"])], "blank entries are not pinned"


@pytest.mark.asyncio
async def test_a_file_the_live_library_would_not_load_says_so(library: PlaybookStore) -> None:
    """Written and unusable is a third state, and it is reported as one.

    ``created`` alone would send a caller to run a name that cannot resolve.
    """
    rt = _CreateRuntime(library, _Generator(_Generated(_spec("weekly-digest"))), adopts=False)
    out = await mod.playbooks_create({"name": "weekly-digest", "workflow": "w"}, agent_loop_factory=_create_loop(rt))
    assert out["created"] is True
    assert out["adopted"] is False


@pytest.mark.asyncio
async def test_a_generation_that_never_finishes_is_given_up_on(library: PlaybookStore) -> None:
    """Bounded with the budget the conversational entry declares -- read from it
    rather than copied, so the two cannot drift apart."""
    rt = _CreateRuntime(library, _Generator(hangs=True))
    original = mod._generation_budget_s
    mod._generation_budget_s = lambda: 0.05
    try:
        out = await mod.playbooks_create(
            {"name": "weekly-digest", "workflow": "w"}, agent_loop_factory=_create_loop(rt)
        )
    finally:
        mod._generation_budget_s = original
    assert out["created"] is False
    assert out["errors"] and "did not finish" in out["errors"][0]


@pytest.mark.asyncio
async def test_a_name_taken_while_generating_refuses_rather_than_claiming_a_write(
    library: PlaybookStore,
) -> None:
    """The other request's file is the one on disk, so this answer must not
    read as though it wrote it."""
    gen = _Generator(_Generated(_spec("weekly-digest")))
    rt = _CreateRuntime(library, gen)

    original = library.save

    def _save_racing(spec, **kw):
        from raven.playbook import PlaybookExistsError

        raise PlaybookExistsError("taken while generating")

    library.save = _save_racing  # type: ignore[method-assign]
    try:
        with pytest.raises(RpcError):
            await mod.playbooks_create({"name": "weekly-digest", "workflow": "w"}, agent_loop_factory=_create_loop(rt))
    finally:
        library.save = original  # type: ignore[method-assign]
    assert rt.adopted == [], "nothing is handed to the live library when nothing was written"


@pytest.mark.asyncio
async def test_creating_with_no_runtime_refuses(library: PlaybookStore) -> None:
    with pytest.raises(RpcError):
        await mod.playbooks_create({"name": "weekly-digest", "workflow": "w"})


def test_the_create_contract_is_mirrored_by_a_model_pair() -> None:
    assert "playbooks.create" in METHOD_MODELS


@pytest.mark.asyncio
async def test_frontend_rpc_exposes_unified_kind_workers_and_workflow(library: PlaybookStore) -> None:
    """The old graph view stays populated while a new page can render Harness workers."""
    from raven.agent.subagent.dag_graph import DagNodeSpec
    from raven.playbook.agent_spec import AgentPlaybookSpec, DelegateEntry
    from raven.playbook.unified import PlaybookMatch, UnifiedPlaybookSpec, WorkflowSpec

    library.save(
        UnifiedPlaybookSpec(
            name="evidence-team",
            description="Reusable evidence team and report process",
            match=PlaybookMatch(summary="Build evidence report", keywords=["evidence report"]),
            harness=AgentPlaybookSpec(
                name="evidence-team",
                description="Evidence workers",
                delegate=[
                    DelegateEntry(
                        **{
                            "as": "researcher",
                            "name": "Raven",
                            "brief": "Use primary sources",
                        }
                    )
                ],
            ),
            workflow=WorkflowSpec(
                summary="Build evidence report",
                confirm=False,
                nodes=[
                    DagNodeSpec(
                        id="research",
                        subagent="researcher",
                        nodeSummary="Collect evidence",
                        promptTemplate="Research the subject",
                    )
                ],
            ),
        )
    )

    row = (await mod.playbooks_list({}))["playbooks"][0]
    assert row["schema_version"] == 2
    assert row["artifact_kind"] == "composite"
    assert row["workers"] == [{"label": "researcher", "agent": "Raven"}]
    assert row["nodes"] == [{"id": "research", "depends_on": []}]
    METHOD_MODELS["playbooks.list"][1].model_validate({"playbooks": [row]})

    detail = (await mod.playbooks_get({"name": "evidence-team"}))["playbook"]
    assert detail["workers"] == [{"label": "researcher", "agent": "Raven", "brief": "Use primary sources"}]
    assert detail["nodes"][0]["subagent"] == "researcher"
    METHOD_MODELS["playbooks.get"][1].model_validate({"playbook": detail})


# ---------------------------------------------------------------------------
# The draft: a generated Persona before anyone decided to keep it
# ---------------------------------------------------------------------------


class _LoopWithDraft:
    """The three verbs the draft handlers reach for, and nothing else."""

    def __init__(self, artifact=None) -> None:
        self.drafts = {"tui:one": artifact} if artifact is not None else {}
        self.saved: list[tuple[str, str | None]] = []

    def session_draft(self, session_key: str):
        return self.drafts.get(session_key)

    def save_session_draft(self, session_key: str, name: str | None = None) -> str:
        if session_key not in self.drafts:
            raise ValueError("this session has no generated Persona to save")
        self.saved.append((session_key, name))
        del self.drafts[session_key]
        return name or "skeptical-fact-checker"

    def discard_session_draft(self, session_key: str) -> bool:
        return self.drafts.pop(session_key, None) is not None


def _persona_artifact():
    from raven.playbook.agent_spec import AgentPlaybookSpec, CoordinatorEntry
    from raven.playbook.unified import PlaybookMatch, UnifiedPlaybookSpec

    return UnifiedPlaybookSpec(
        name="skeptical-fact-checker",
        description="Finds a primary source for every claim",
        match=PlaybookMatch(summary="fact checking", keywords=["fact"]),
        harness=AgentPlaybookSpec(
            name="skeptical-fact-checker",
            description="Finds a primary source for every claim",
            coordinator=CoordinatorEntry(brief="Own the claim-checking conversation"),
        ),
    )


@pytest.mark.asyncio
async def test_draft_answers_null_when_the_session_generated_none() -> None:
    loop = _LoopWithDraft()
    answer = await mod.playbooks_draft({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)
    assert answer == {"draft": None}


@pytest.mark.asyncio
async def test_draft_answers_the_row_shape_the_library_answers() -> None:
    loop = _LoopWithDraft(_persona_artifact())
    answer = await mod.playbooks_draft({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)
    draft = answer["draft"]
    assert draft["name"] == "skeptical-fact-checker"
    # `draft`, not `user`: nothing is on disk, so a page must not offer to
    # delete a file that does not exist.
    assert draft["origin"] == "draft"
    assert draft["coordinator"] is True
    assert draft["artifact_kind"] == "harness"
    assert draft["nodes"] == []


@pytest.mark.asyncio
async def test_draft_is_refused_without_a_session() -> None:
    loop = _LoopWithDraft(_persona_artifact())
    with pytest.raises(RpcError):
        await mod.playbooks_draft({}, agent_loop_factory=lambda: loop)


@pytest.mark.asyncio
async def test_a_build_with_no_loop_behind_it_answers_no_draft() -> None:
    assert await mod.playbooks_draft({"session_key": "tui:one"}) == {"draft": None}


@pytest.mark.asyncio
async def test_saving_keeps_the_generated_name_when_none_is_offered() -> None:
    loop = _LoopWithDraft(_persona_artifact())
    answer = await mod.playbooks_draft_save({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)
    assert answer == {"name": "skeptical-fact-checker"}
    assert loop.saved == [("tui:one", None)]


@pytest.mark.asyncio
async def test_saving_takes_the_name_the_reader_chose() -> None:
    loop = _LoopWithDraft(_persona_artifact())
    answer = await mod.playbooks_draft_save(
        {"session_key": "tui:one", "name": "my-checker"}, agent_loop_factory=lambda: loop
    )
    assert answer == {"name": "my-checker"}


@pytest.mark.asyncio
async def test_saving_nothing_is_refused_rather_than_silent() -> None:
    loop = _LoopWithDraft()
    with pytest.raises(RpcError):
        await mod.playbooks_draft_save({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)


@pytest.mark.asyncio
async def test_discarding_says_whether_there_was_one() -> None:
    loop = _LoopWithDraft(_persona_artifact())
    first = await mod.playbooks_draft_discard({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)
    second = await mod.playbooks_draft_discard({"session_key": "tui:one"}, agent_loop_factory=lambda: loop)
    assert first == {"discarded": True}
    assert second == {"discarded": False}


class TestWhereThePageLooks:
    """The glob behind ``_stint_stores``, which the fixture below stands in for."""

    async def test_a_plan_started_in_any_conversation_reaches_the_page(self, tmp_path: Path, monkeypatch) -> None:
        """A stint lives beside the conversation that started it, and the page
        lists the machine's. Reading one conversation's store showed an empty
        page while a stint was running."""
        from raven.agent.subagent.history import dag_root
        from raven.config.loader import set_config_path
        from raven.session.manager import SessionManager
        from raven.stint.record import STINTS_DIRNAME, StintRecord, StintStore

        config = tmp_path / "config.json"
        config.write_text(json.dumps({"agents": {"defaults": {"workspace": str(tmp_path)}}}), encoding="utf-8")
        set_config_path(config)
        sessions = SessionManager(tmp_path)
        for key, stint_id in (("", "stint-terminal"), ("local:default", "stint-tui")):
            store = StintStore(dag_root(sessions.session_dir(key)) / STINTS_DIRNAME)
            store.write(StintRecord(stint_id=stint_id, playbook="game-dev", spec={"mode": "stint"}))
        try:
            answer = await mod.playbooks_stints_list({})
            opened = await mod.playbooks_stints_get({"stint_id": "stint-tui"})
        finally:
            set_config_path(None)  # type: ignore[arg-type]

        assert {row["stint_id"] for row in answer["stints"]} == {"stint-terminal", "stint-tui"}
        assert opened["stint"]["stint_id"] == "stint-tui"


class TestStints:
    """``playbooks.stints.*`` -- the page's view of a multi-round run."""

    @pytest.fixture
    def stints(self, tmp_path: Path, monkeypatch):
        """A stint store the handlers resolve to, without an agent stack."""
        from raven.stint.record import StintRecord, StintStore

        store = StintStore(tmp_path / "stints")
        monkeypatch.setattr(mod, "_stint_stores", lambda: [store])
        record = StintRecord(
            stint_id="stint-a",
            playbook="game-dev",
            spec={"mode": "stint", "stop": {"maxRounds": 30}},
            workdir=str(tmp_path / "tree"),
            branch="stint/stint-a",
            round_index=2,
            questions=[
                {"round": 1, "role": "planner", "text": "which of the two?", "answer": ""},
                {"round": 1, "role": "verifier", "text": "is this good enough?", "answer": "yes"},
            ],
        )
        first = record.open_round(1, "run-1")
        first.status = "completed"
        first.verify = [{"name": "build", "status": "failed"}, {"name": "tests", "status": "ok"}]
        first.violations = ["builder wrote 1 path(s) it may not write: reports/verifier.md"]
        record.open_round(2, "run-2")
        store.write(record)
        return store

    async def test_the_list_answers_what_a_row_needs_without_a_second_call(self, stints) -> None:
        result = await mod.playbooks_stints_list({})

        [row] = result["stints"]
        assert row["stint_id"] == "stint-a"
        assert row["round_index"] == 2 and row["max_rounds"] == 30
        assert row["live"] is True
        assert row["open_questions"] == 1, "answered ones are not what a badge counts"
        assert row["branch"] == "stint/stint-a"

    async def test_the_detail_carries_every_round_and_what_it_undid(self, stints) -> None:
        detail = await mod.playbooks_stints_get({"stint_id": "stint-a"})

        assert [entry["index"] for entry in detail["rounds"]] == [1, 2]
        assert detail["rounds"][0]["checks"] == ["build=failed", "tests=ok"]
        assert "may not write" in detail["rounds"][0]["violations"][0]
        assert [q["answer"] for q in detail["questions"]] == ["", "yes"]

    async def test_an_unknown_plan_is_an_error_not_an_empty_detail(self, stints) -> None:
        with pytest.raises(RpcError):
            await mod.playbooks_stints_get({"stint_id": "stint-nope"})

    async def test_a_stop_lands_on_the_file_and_leaves_the_round_in_flight_alone(self, stints) -> None:
        """The round is another process's; throwing away one already paid for
        would be the worse of the two answers."""
        detail = await mod.playbooks_stints_stop({"stint_id": "stint-a"})

        assert detail["stint"]["status"] == "stopped"
        assert detail["stint"]["live"] is False
        assert stints.read("stint-a").stop_reason == "a person stopped the stint"
        assert [entry["run_id"] for entry in detail["rounds"]] == ["run-1", "run-2"]

    async def test_stopping_twice_is_not_an_error_and_does_not_rewrite_why(self, stints) -> None:
        await mod.playbooks_stints_stop({"stint_id": "stint-a"})
        record = stints.read("stint-a")
        record.stop_reason = "the round budget of 30 is spent"
        stints.write(record)

        detail = await mod.playbooks_stints_stop({"stint_id": "stint-a"})

        assert detail["stint"]["stop_reason"] == "the round budget of 30 is spent"

    async def test_a_pause_leaves_the_stint_unfinished_so_it_can_be_taken_up(self, stints) -> None:
        """The whole difference between this and `stop`: what `resume` acts on.
        Both let the round in flight finish and neither opens another."""
        detail = await mod.playbooks_stints_pause({"stint_id": "stint-a"})

        assert detail["stint"]["status"] == "paused"
        assert stints.read("stint-a").unfinished is True
        assert stints.read("stint-a").stop_reason == "a person paused the stint"
        assert [entry["run_id"] for entry in detail["rounds"]] == ["run-1", "run-2"]

    async def test_a_plain_stop_leaves_the_round_in_flight_alone(self, stints) -> None:
        """The default is the one that keeps a round already paid for."""
        cancelled: list[str] = []

        class _Loop:
            def cancel_dag_run(self, run_id: str) -> bool:
                cancelled.append(run_id)
                return True

        detail = await mod.playbooks_stints_stop({"stint_id": "stint-a"}, agent_loop_factory=lambda: _Loop())

        assert detail["stint"]["status"] == "stopped"
        assert cancelled == [], "nothing was asked to stop where it is"

    async def test_stopping_with_now_cuts_the_round_in_flight_short(self, stints) -> None:
        """`now` is the ask that reaches the round, through the graph's own cancel
        so the round lands on the path that knows what a cut round means."""
        cancelled: list[str] = []

        class _Loop:
            def cancel_dag_run(self, run_id: str) -> bool:
                cancelled.append(run_id)
                return True

        record = stints.read("stint-a")
        running = record.round(record.round_index)

        detail = await mod.playbooks_stints_stop(
            {"stint_id": "stint-a", "now": True}, agent_loop_factory=lambda: _Loop()
        )

        assert detail["stint"]["status"] == "stopped"
        assert cancelled == [running.run_id]

    async def test_a_now_that_reaches_no_round_here_still_stops_the_stint(self, stints) -> None:
        """A stint held by somebody's terminal is not addressable from a gateway,
        and the record is what ends it either way."""
        detail = await mod.playbooks_stints_stop({"stint_id": "stint-a", "now": True}, agent_loop_factory=None)

        assert detail["stint"]["status"] == "stopped"
        assert stints.read("stint-a").unfinished is False

    async def test_a_paused_stint_can_still_be_stopped(self, stints) -> None:
        """`unfinished` is the guard, not `live`. A paused stint is not live and
        still owns its branch, so with `live` there guarding it nothing on any
        surface could end it -- and the page draws Stop off the same fact."""
        await mod.playbooks_stints_pause({"stint_id": "stint-a"})

        detail = await mod.playbooks_stints_stop({"stint_id": "stint-a"})

        assert detail["stint"]["status"] == "stopped"
        assert detail["stint"]["unfinished"] is False
        assert stints.read("stint-a").unfinished is False

    async def test_a_stopped_stint_is_not_reopened_by_pausing_it(self, stints) -> None:
        """`live` is the guard on both verbs, so the later call is a read. Without
        it, pausing something already over would make it unfinished again -- and
        an unfinished stint on a project is what refuses the next one."""
        await mod.playbooks_stints_stop({"stint_id": "stint-a"})

        detail = await mod.playbooks_stints_pause({"stint_id": "stint-a"})

        assert detail["stint"]["status"] == "stopped"
        assert stints.read("stint-a").unfinished is False

    @staticmethod
    def _engine(driver):
        """An agent loop as the handlers see it: a playbook runtime carrying the driver."""

        class Runtime:
            rounds = driver

        class Loop:
            _playbooks = Runtime()
            sessions = SimpleNamespace(peek=lambda key: None)

            def session_workdir(self, _key):
                return None

            def binding_for_session(self, _key):
                return None

        return lambda: Loop()

    @staticmethod
    def _driver():
        class Driver:
            calls: list[tuple] = []

            async def resume(self, stint_id, session_key):
                self.calls.append(("resume", stint_id, session_key))
                return f"Stint {stint_id} is running round 2 again."

            async def extend(self, stint_id, rounds, session_key):
                self.calls.append(("extend", stint_id, rounds, session_key))
                return f"Stint {stint_id} may now run {rounds} more."

        return Driver()

    @pytest.mark.parametrize("verb", ["resume", "extend"])
    @pytest.mark.parametrize("has_session", [False, True])
    @pytest.mark.parametrize("workdir_raises", [False, True])
    async def test_taken_up_rounds_keep_their_usage_owner(
        self, stints, tmp_path: Path, verb: str, has_session: bool, workdir_raises: bool
    ) -> None:
        import asyncio

        from raven.session.manager import SessionManager
        from raven.token_wise import usage_context

        key = "tui:stint-session" if has_session else None
        record = stints.read("stint-a")
        record.origin = {"session_key": key} if key else {}
        stints.write(record)
        sessions = SessionManager(tmp_path / "agent-home")
        if key:
            sessions.get_or_create(key).metadata["usage_owner"] = {"root_session_key": "tui:parent"}
        release = asyncio.Event()

        async def usage_after_return():
            await release.wait()
            return usage_context.session_key(), usage_context.root_session_key()

        class Driver:
            async def resume(self, *args):
                self.task = asyncio.create_task(usage_after_return())
                return "round accepted"

            extend = resume

        driver = Driver()
        factory = _loop_with(
            SimpleNamespace(rounds=driver), sessions=sessions, workdir_path=tmp_path, workdir_raises=workdir_raises
        )
        with usage_context.bind("tui:unrelated", {"root_session_key": "tui:unrelated-root"}):
            await getattr(mod, f"playbooks_stints_{verb}")(
                {"stint_id": "stint-a", "rounds": 2}, agent_loop_factory=factory
            )
            try:
                assert usage_context.session_key() == "tui:unrelated"
                assert usage_context.root_session_key() == "tui:unrelated-root"
            finally:
                release.set()
                observed = await driver.task
        assert observed == (key, "tui:parent" if key else None)

    async def test_resume_takes_the_stint_up_in_the_engine_answering_the_call(self, stints) -> None:
        """A round runs in the process that opens it. A terminal running its own
        driver put the round in a shell nobody watched; this puts it in the
        engine whose conversation started the stint, and hands back what the
        driver said beside the detail, because "nothing left to take up" is an
        answer too."""
        record = stints.read("stint-a")
        record.origin = {"session_key": "web:abc"}
        stints.write(record)
        driver = self._driver()

        result = await mod.playbooks_stints_resume({"stint_id": "stint-a"}, agent_loop_factory=self._engine(driver))

        assert driver.calls == [("resume", "stint-a", "web:abc")]
        assert result["reply"] == "Stint stint-a is running round 2 again."
        assert result["stint"]["stint_id"] == "stint-a" and "rounds" in result

    async def test_extend_hands_the_count_to_the_same_engine(self, stints) -> None:
        driver = self._driver()

        result = await mod.playbooks_stints_extend(
            {"stint_id": "stint-a", "rounds": 3}, agent_loop_factory=self._engine(driver)
        )

        assert driver.calls == [("extend", "stint-a", 3, None)]
        assert "3 more" in result["reply"]

    async def test_a_host_with_no_engine_refuses_to_take_a_stint_up(self, stints) -> None:
        """Unlike pause and stop, which only write the file, this opens a round --
        and a driver built for the call would run it in the RPC handler."""
        with pytest.raises(RpcError):
            await mod.playbooks_stints_resume({"stint_id": "stint-a"}, agent_loop_factory=None)

    async def test_an_answer_is_kept_and_the_badge_drops(self, stints) -> None:
        detail = await mod.playbooks_stints_answer({"stint_id": "stint-a", "question": 0, "text": "the second one"})

        assert detail["questions"][0]["answer"] == "the second one"
        assert detail["stint"]["open_questions"] == 0
        assert stints.read("stint-a").questions[0]["answered_at"]

    async def test_answering_a_question_that_is_not_there_is_refused(self, stints) -> None:
        with pytest.raises(RpcError):
            await mod.playbooks_stints_answer({"stint_id": "stint-a", "question": 9, "text": "x"})

    async def test_every_plan_answer_satisfies_its_published_result_schema(self, stints) -> None:
        for method, params in (
            ("playbooks.stints.list", {}),
            ("playbooks.stints.get", {"stint_id": "stint-a"}),
            ("playbooks.stints.pause", {"stint_id": "stint-a"}),
            ("playbooks.stints.stop", {"stint_id": "stint-a"}),
            ("playbooks.stints.answer", {"stint_id": "stint-a", "question": 0, "text": "ok"}),
        ):
            handler = {
                "playbooks.stints.list": mod.playbooks_stints_list,
                "playbooks.stints.get": mod.playbooks_stints_get,
                "playbooks.stints.pause": mod.playbooks_stints_pause,
                "playbooks.stints.stop": mod.playbooks_stints_stop,
                "playbooks.stints.answer": mod.playbooks_stints_answer,
            }[method]
            METHOD_MODELS[method][1].model_validate(await handler(params))


class TestTheMethodSurface:
    """What the page can reach, pinned as a list.

    A canary rather than a description. The `playbooks.*` family grew a
    `stints.*` sub-family that acts on a running multi-round run, and the
    difference between the two halves matters: the library methods read and
    write files in the playbook store, and the stint methods reach the engine.
    A method added to either half should be a decision somebody took, not a line
    that arrived with a feature -- and a method that disappears should fail here
    rather than in a page that stops working.
    """

    @staticmethod
    def _registered() -> list[str]:
        from raven.rpc.dispatcher import Dispatcher

        d = Dispatcher()
        mod.register_playbooks_methods(d)
        return [name for name in d.methods() if name.startswith("playbooks.")]

    def test_the_library_half(self) -> None:
        assert [name for name in self._registered() if not name.startswith("playbooks.stints.")] == [
            "playbooks.create",
            "playbooks.credentials.clear",
            "playbooks.credentials.get",
            "playbooks.credentials.set",
            "playbooks.delete",
            # The draft half: a generated Harness is the session's until a
            # reader saves it, so these three are what the library gains and
            # loses by, and they belong on this list beside the rest.
            "playbooks.draft",
            "playbooks.draft_discard",
            "playbooks.draft_save",
            "playbooks.get",
            "playbooks.list",
            "playbooks.oauth.authorize",
            "playbooks.oauth.clear",
            "playbooks.run",
            "playbooks.set_enabled",
            "playbooks.validate",
        ]

    def test_the_stint_half(self) -> None:
        assert [name for name in self._registered() if name.startswith("playbooks.stints.")] == [
            "playbooks.stints.answer",
            "playbooks.stints.extend",
            "playbooks.stints.get",
            "playbooks.stints.list",
            "playbooks.stints.pause",
            "playbooks.stints.resume",
            "playbooks.stints.stop",
        ]


def test_the_rpc_creation_budget_is_the_conversational_tool_own() -> None:
    """The two creation entries may not disagree about how long generation takes.

    The RPC budget is read from ``CreatePlaybookTool.timeout_seconds`` rather
    than copied, and this is the pin that keeps it so: a constant written
    again here would drift the moment either entry is reconsidered, and the
    budget is the only bound creation has.

    The range matters as much as the linkage. A clean generation measured 338s,
    so the budget needs headroom above that and 600s is the floor this test
    holds. A non-positive value is worse than merely small: the registry reads a
    falsy timeout as unset and falls back to 300s, while the RPC entry hands the
    raw value to ``wait_for`` and would return a timeout at once.
    """
    from raven.agent.tools.create_playbook import CreatePlaybookTool

    tool = CreatePlaybookTool()
    assert mod._generation_budget_s() == float(tool.timeout_seconds)
    assert tool.timeout_seconds >= 600
