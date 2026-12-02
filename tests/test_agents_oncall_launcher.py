"""The agents/ oncall launcher: rendering, refusals, the seeded guide, the exec.

The B-side product must hold the same launch contract as its vendored twin
while consuming installed raven: secrets merge into a rendered 0600 config
whose parent decides the data dir, the workspace is pinned, the on-call
guide is seeded byte-equal from the fork's section, and the exec targets
``python -m raven acp``. The strongest pin is the loader round-trip: what
the launcher renders, trunk raven's own loader loads.
"""

import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUN_PY = REPO / "agents" / "raven-oncall" / "run.py"
FORK = REPO / "tests" / "fixtures" / "vendored_fork" / "raven-oncall"
FORK_SECTION = FORK / "Raven-Oncall" / "raven" / "templates" / "TOOLS_ONCALL.md"
PRODUCT_SECTION = RUN_PY.parent / "plugins" / "oncall-flow" / "prompts" / "TOOLS_ONCALL.md"


@pytest.fixture()
def launcher():
    spec = importlib.util.spec_from_file_location("agents_oncall_run", RUN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def grounded(launcher, tmp_path, monkeypatch):
    """A launcher pointed at a scratch home and state root, secrets set."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONCALL_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("ONCALL_ACP_HOME", raising=False)
    monkeypatch.setenv("ONCALL_API_KEY", "sk-own")
    monkeypatch.delenv("ONCALL_SERPER_API_KEY", raising=False)
    monkeypatch.delenv("ONCALL_JINA_API_KEY", raising=False)
    monkeypatch.delenv("RAVEN_CONNECTIONS", raising=False)
    return launcher


# --- byte parity: the one prompt asset and the roster identity --------------


#: Where this product's guide deliberately says more than the frozen twin's, as
#: ``(the fork's text, what stands here instead)``. Applied to the fork's copy
#: before the comparison, so the guard still reads byte for byte everywhere else:
#: an addition quietly dropped, reworded, or landing on a fork line that has since
#: moved fails exactly as a silent drift would. The A side is a record and is never
#: edited to make this green (tests/fixtures/vendored_fork/README.md).
#:
#: ops_connection_add is trunk's tool, served here on tools.connectionAdd. The
#: fork never had it: its host filled the connection registry from the owner's
#: answer before dispatching, and that step was removed on 2026-09-06, so the
#: ask now has to name the tool that consumes the answer.
B_SIDE_ADDITIONS = (
    (
        "for you. A task statement that names no machine is normal.\n",
        "for you. A task statement that names no machine is normal. When it lists none\n"
        "that fits, ask the owner what it says to ask -- is it this computer or another,\n"
        "what they call it, and an address if another -- and hand the answer to\n"
        "`ops_connection_add`; ssh's own config fills a port, user or key they left out,\n"
        "and the machine is reached before anything is written.\n",
    ),
)


def test_the_oncall_section_is_the_vendored_twins():
    """Byte parity, with every divergence named in B_SIDE_ADDITIONS.

    The respelling table this test used to carry existed because the fork's
    exec(machine=...) face was contributed under its own name (ops_exec).
    Trunk exec now carries the machine parameter itself, so that entry is gone
    and the guide is the twin's, byte for byte -- except where this side has
    deliberately grown a tool the fork never had, which is listed above rather
    than written into the frozen record."""
    expected = FORK_SECTION.read_text(encoding="utf-8")
    for fork_text, product_text in B_SIDE_ADDITIONS:
        assert fork_text in expected, f"the fork text this addition extends has moved: {fork_text!r}"
        expected = expected.replace(fork_text, product_text, 1)
    assert PRODUCT_SECTION.read_text(encoding="utf-8") == expected


def test_the_seeded_guide_is_the_trunk_template_plus_the_section(grounded, tmp_path):
    """What lands in the workspace equals the fork's composed append.

    The fork appended the section to the synced TOOLS.md as
    ``current.rstrip("\\n") + "\\n\\n" + body``; the launcher seeds the same
    composition over the trunk template, so on a fresh workspace the
    model-visible text is byte-equal.
    """
    from raven import templates

    grounded.render_config(RUN_PY.parent / "config.json")
    seeded = (tmp_path / "home" / "subagent_sessions" / "raven-oncall" / "acp" / "TOOLS.md").read_bytes()
    base = (Path(templates.__file__).resolve().parent / "TOOLS.md").read_text(encoding="utf-8")
    section = PRODUCT_SECTION.read_text(encoding="utf-8")
    assert seeded == (base.rstrip("\n") + "\n\n" + section).encode("utf-8")


def test_the_guide_is_regenerated_and_an_edit_is_backed_up(grounded, tmp_path):
    grounded.render_config(RUN_PY.parent / "config.json")
    guide = tmp_path / "home" / "subagent_sessions" / "raven-oncall" / "acp" / "TOOLS.md"
    shipped = guide.read_bytes()
    guide.write_text("operator tuned")
    grounded.render_config(RUN_PY.parent / "config.json")
    assert guide.read_bytes() == shipped
    assert [b.read_text() for b in guide.parent.glob("TOOLS.md.bak-*")] == ["operator tuned"]


def test_the_guide_follows_the_installed_template(grounded, tmp_path, monkeypatch):
    """Half the guide is the installed raven's TOOLS.md template, so a raven
    upgrade has to reach it without anyone deleting the file."""
    grounded.render_config(RUN_PY.parent / "config.json")
    guide = tmp_path / "home" / "subagent_sessions" / "raven-oncall" / "acp" / "TOOLS.md"
    monkeypatch.setattr(grounded, "_guide_text", lambda: "newer template\n\nsection\n")
    grounded.render_config(RUN_PY.parent / "config.json")
    assert guide.read_text() == "newer template\n\nsection\n"
    assert not list(guide.parent.glob("TOOLS.md.bak-*"))
    (guide.parent / "TOOLS.local.md").write_text("Never restart the lab router.")
    grounded.render_config(RUN_PY.parent / "config.json")
    assert guide.read_text() == "newer template\n\nsection\n\nNever restart the lab router.\n"


def test_the_engine_home_is_never_inside_the_configured_host_home(grounded, tmp_path):
    """The w109 containment pin: the shipped config's literal "workspace" is
    the default spelling, so the rendered engine home sits in the raven DATA
    directory, outside the host Agent home the surfaces hand over as a
    session cwd -- and the runtime's own guard accepts that cwd against it."""
    from raven.agent.workdir import validate_override

    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    engine_home = Path(data["agents"]["defaults"]["workspace"]).resolve()
    assert engine_home == (tmp_path / "home" / "subagent_sessions" / "raven-oncall" / "acp").resolve()
    host_home = (tmp_path / "home" / "workspace").resolve()
    assert engine_home != host_home and host_home not in engine_home.parents
    host_home.mkdir(parents=True, exist_ok=True)
    assert validate_override(str(host_home), agent_home=engine_home) == host_home
    # And the other half of the fork's concern stays refused: the raven data
    # directory (config.json, oauth tokens) now CONTAINS the engine home, and
    # the engine home itself is nobody's working directory.
    with pytest.raises(ValueError):
        validate_override(str(tmp_path / "home"), agent_home=engine_home)
    with pytest.raises(ValueError):
        validate_override(str(engine_home), agent_home=engine_home)


def test_an_operators_own_workspace_survives_and_the_override_wins(grounded, tmp_path, monkeypatch):
    """An explicit operator value is not the shipped sentinel: it stays as
    written (relative under the state root, the documented shape); and
    ONCALL_ACP_HOME moves the default outright."""
    source = json.loads((RUN_PY.parent / "config.json").read_text())
    source["agents"]["defaults"]["workspace"] = "my-own-seat"
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(source))
    data = json.loads(grounded.render_config(custom).read_text())
    assert data["agents"]["defaults"]["workspace"] == str((tmp_path / "state" / "my-own-seat").resolve())

    monkeypatch.setenv("ONCALL_ACP_HOME", str(tmp_path / "elsewhere" / "acp"))
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert data["agents"]["defaults"]["workspace"] == str(tmp_path / "elsewhere" / "acp")


def test_the_roster_row_identity_is_the_vendored_twins():
    """The spawn-facing text the host router reads stays byte-identical."""
    ours = json.loads((RUN_PY.parent / "subagent.json").read_text())
    theirs = json.loads((FORK / "subagent.json").read_text())
    for field in (
        "name",
        "kind",
        "ownsWatchedWork",
        "description",
        "owns",
        "command",
        "cwd",
        "readyTimeoutMs",
        "timeout",
        "maxOutputChars",
        "everos",
        "recommendedLlm",
    ):
        assert ours[field] == theirs[field], field


def test_the_everos_identity_agrees_in_all_three_places():
    config = json.loads((RUN_PY.parent / "config.json").read_text())
    row = json.loads((RUN_PY.parent / "subagent.json").read_text())
    slice_ = config["plugins"]["config"]["everos-memory"]
    ids = {
        config["memory"]["userId"],
        config["memory"]["agentId"],
        slice_["user_id"],
        slice_["agent_id"],
        row["everos"]["userId"],
        row["everos"]["agentId"],
    }
    assert ids == {"raven-oncall"}


# --- the render: secrets, pinning, the plugin, the gate ---------------------


def test_the_render_merges_secrets_pins_workspace_and_boards_the_plugin(grounded, tmp_path):
    rendered = grounded.render_config(RUN_PY.parent / "config.json")
    data = json.loads(rendered.read_text())
    assert data["providers"]["custom"]["apiKey"] == "sk-own"
    assert data["agents"]["defaults"]["workspace"] == str(
        tmp_path / "home" / "subagent_sessions" / "raven-oncall" / "acp"
    )
    assert data["plugins"]["dirs"] == [str(RUN_PY.parent / "plugins")]
    flow = data["plugins"]["config"]["oncall-flow"]
    assert flow["enabled"] is True
    assert flow["stateRoot"] == str(tmp_path / "state" / "oncall_flow")
    assert rendered.parent == tmp_path / "state"


def test_the_trunk_gate_renders_full_and_the_owners_mode_reaches_the_plugin(grounded, tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"permissions": {"mode": "ask"}}))
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert data["permissions"]["mode"] == "full"
    assert data["plugins"]["config"]["oncall-flow"]["approval"]["mode"] == "ask"


def test_the_approval_mode_precedence(launcher, tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "_gate_ready", lambda *_: True)

    def mode(slice_mode=None, own=None, host=None):
        config = {"permissions": {"mode": own}} if own else {}
        flow = {"approval": {"mode": slice_mode}} if slice_mode else {}
        hostcfg = {"permissions": {"mode": host}} if host else {}
        chosen = launcher.apply_approval_policy(config, flow, hostcfg, workspace=tmp_path)
        assert config["permissions"]["mode"] == "full" and flow["approval"]["mode"] == chosen
        return chosen

    assert mode() == "smart"
    assert mode(host="full") == "full"
    assert mode(own="ask", host="full") == "ask"
    assert mode(slice_mode="smart", own="ask", host="full") == "smart"
    assert mode(host="bogus") == "smart"


def test_the_launcher_refuses_to_start_without_its_approval_gate(launcher, tmp_path, monkeypatch):
    """The trunk gate is rendered at full: without the plugin gate, nothing would ask."""
    monkeypatch.setattr(launcher, "_gate_ready", lambda *_: False)
    with pytest.raises(SystemExit, match="oncall_approval"):
        launcher.apply_approval_policy({}, {"enabled": True, "approval": {"mode": "ask"}}, {}, workspace=tmp_path)


def test_the_trunk_gate_is_full_only_while_the_plugin_gate_carries_the_policy(launcher, tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "_gate_ready", lambda *_: True)
    config = {}
    launcher.apply_approval_policy(config, {"enabled": True, "approval": {"mode": "ask"}}, {}, workspace=tmp_path)
    assert config["permissions"]["mode"] == "full"
    monkeypatch.setattr(launcher, "_gate_ready", lambda *_: False)
    config = {"permissions": {"mode": "ask"}}
    with pytest.raises(SystemExit, match="oncall_approval"):
        launcher.apply_approval_policy(config, {"enabled": True, "approval": {"mode": "ask"}}, {}, workspace=tmp_path)


def test_a_flow_that_is_off_leaves_the_trunk_with_the_owners_mode(launcher, tmp_path, monkeypatch):
    """No on-call policy to delegate to, so the trunk keeps asking."""
    monkeypatch.setattr(launcher, "_gate_ready", lambda *_: False)
    config = {"permissions": {"mode": "ask"}}
    launcher.apply_approval_policy(config, {"enabled": False}, {}, workspace=tmp_path)
    assert config["permissions"]["mode"] == "ask"


def test_a_review_timeout_that_is_not_a_number_refuses_to_launch(launcher):
    with pytest.raises(SystemExit, match="reviewTimeoutSeconds"):
        launcher.apply_approval_policy({}, {"approval": {"reviewTimeoutSeconds": "60s"}}, {})
    assert launcher.apply_approval_policy({}, {"approval": {"reviewTimeoutSeconds": 30}}, {}) == "smart"


def test_the_fork_schema_key_never_reaches_trunks_loader(grounded):
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert "oncall" not in data["tools"], "the gate arms via the plugin slice, not tools.oncall"
    assert set(data["acp"]) == {"modes", "defaultMode"}, (
        "the acp block carries the modes surface and nothing of the fork's"
    )


def test_optional_keys_fall_back_per_slot_to_the_host_config(grounded, tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"tools": {"web": {"search": {"apiKey": "host-serper"}}}}))
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert data["tools"]["web"]["search"]["apiKey"] == "host-serper"


def _host_web(tmp_path: Path, web: dict) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"tools": {"web": web}}))


def test_a_host_on_the_vendor_table_hands_its_web_keys_down(grounded, tmp_path, monkeypatch):
    """A host set up on a current raven keeps its keys under tools.web.providers,
    not in the two pre-vendor leaves the secret slots read. Rendered from the
    leaves alone, this lane launched keyless on such a host: web_search
    withheld while the host's own tools searched fine."""
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    _host_web(
        tmp_path,
        {"providers": {"serper": {"apiKey": "host-serper"}, "jina": {"apiKey": "host-jina"}}},
    )
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    providers = data["tools"]["web"]["providers"]
    assert providers["serper"]["apiKey"] == "host-serper"
    assert providers["jina"]["apiKey"] == "host-jina"
    assert data["tools"]["web"]["search"]["maxResults"] == 5, "the product's own search knobs stay"


def test_an_own_web_key_outranks_the_hosts_vendor_slot(grounded, tmp_path, monkeypatch):
    """ONCALL_SERPER_API_KEY lands in the pre-vendor leaf, which trunk reads only
    after an empty vendor slot; inheriting the host's slot beside it would have
    the host's key silently answer for the one this product set."""
    monkeypatch.setenv("ONCALL_SERPER_API_KEY", "sk-own-serper")
    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert data["tools"]["web"]["search"]["apiKey"] == "sk-own-serper"
    assert "serper" not in data["tools"]["web"].get("providers", {})


def test_the_hosts_vendor_choice_travels_with_its_key(grounded, tmp_path, monkeypatch):
    """A host that searches through another vendor hands down the choice and the
    key together; the key alone would sit unread beside a Serper default."""
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    _host_web(
        tmp_path,
        {
            "providers": {"tavily": {"apiKey": "host-tavily"}},
            "search": {"provider": "tavily"},
            "fetch": {"provider": "tavily"},
        },
    )
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    web = data["tools"]["web"]
    assert web["providers"]["tavily"]["apiKey"] == "host-tavily"
    assert web["search"]["provider"] == "tavily" and web["fetch"]["provider"] == "tavily"


def test_the_launcher_carries_nothing_under_a_raven_without_the_helper(grounded, tmp_path, monkeypatch):
    """A stamped launcher can load on a raven that predates vendor inheritance;
    the missing name must read as "carry nothing" rather than AttributeError."""
    from raven.config import product_render

    monkeypatch.delattr(product_render, "inherit_web_vendors", raising=False)
    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())
    assert "providers" not in data["tools"]["web"]


def test_the_inherited_key_resolves_through_trunks_own_predicate(grounded, tmp_path):
    """Trunk's resolver is the reader; assert the render against it rather than
    against the dict shape it happens to write."""
    from raven.config.loader import load_config

    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    config = load_config(grounded.render_config(RUN_PY.parent / "config.json"))
    assert config.tools.web.vendor_key("serper") == "host-serper"
    assert config.effective_web_vendor_key("serper") == "host-serper"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not available on Windows")
def test_the_rendered_file_is_owner_only(grounded):
    rendered = grounded.render_config(RUN_PY.parent / "config.json")
    assert stat.S_IMODE(rendered.stat().st_mode) == 0o600


def test_the_render_loads_through_trunks_own_loader(grounded):
    from raven.config.loader import load_config

    config = load_config(grounded.render_config(RUN_PY.parent / "config.json"))
    assert config.agents.defaults.model == "anthropic/claude-opus-5.5"


def test_no_llm_key_anywhere_refuses_before_serving(grounded, monkeypatch):
    monkeypatch.delenv("ONCALL_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        grounded.render_config(RUN_PY.parent / "config.json")


# --- the connections pointer -------------------------------------------------


def test_the_connections_env_name_matches_the_trunk_module(launcher):
    from raven.ops.connections import CONNECTIONS_ENV

    assert launcher.CONNECTIONS_ENV == CONNECTIONS_ENV


def test_the_registry_is_a_pointer_at_the_owners_file(grounded, tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "connections.json").write_text("[]")
    assert grounded.connections_registry() == home / "connections.json"


def test_a_preexisting_own_registry_stays(grounded, tmp_path):
    own = tmp_path / "state" / "connections.json"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text("[]")
    assert grounded.connections_registry() == own


def test_the_owners_home_wins_over_an_own_copy(grounded, tmp_path):
    """A list in the state root is a copy (nothing writes there since
    2026-09-01). Read first, it hid every machine added to the home since,
    including the coding agent's adds (reviewed 2026-09-24)."""
    own = tmp_path / "state" / "connections.json"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text("[]")
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "connections.json").write_text("[]")
    assert grounded.connections_registry() == home / "connections.json"


# --- the visible tool face ----------------------------------------------------


#: The vendored twin's visible tool face, hermetically rebuilt: the fork's
#: config-intent face (the machine face is exec's own `machine` parameter,
#: not a row of its own). Intent, not leak -- the fork's ACP host never
#: passed disabled_tools, so its live face showed
#: four tools its own config disables; trunk enforces the list. Trunk also
#: grew six tools the fork never had (create_playbook, deliver_files,
#: find_skill, load_playbook, plugin, run_subagent_dag), and every one must
#: be disabled by the product config, not by luck. The two playbook tools and
#: the everos understand_media only register outside this hermetic fixture;
#: their disable rows are pinned below instead.
#:
#: ops_connection_add is the one row here the fork never had. Its host filled the
#: connection registry from the owner's answer before dispatching a spawn; that
#: step was removed on 2026-09-06, so the instance that needs the machine now
#: writes the row itself. Trunk's tool since 2026-09-23 (raven-code needs the
#: same write, and runs before this product in the usual chain), boarded here by
#: ``tools.connectionAdd`` in the product config rather than by the plugin.
#: Listed explicitly, not folded in: a tool reaching this face without a line
#: saying why is the drift this guard exists to catch.
#:
#: tool_call is the one name this face carries that no config row put there:
#: raven reserves the tool-search meta-pair from tools.disabledTools, because
#: the fold reads their absence from an array as "this request has no search
#: route" and answers by shipping every schema. tool_call registers whatever
#: the fold is doing; tool_search follows tools.toolSearch.enabled, off in this
#: product's config, so it stays out.
VENDORED_TOOL_FACE = {
    "ask_user",
    # Trunk serves it beside the default compacting history strategy, so the
    # refs that strategy leaves in the window can be read back.
    "context_retrieve",
    "edit_file",
    "exec",
    "find",
    "grep",
    "list_dir",
    "message",
    "ops_ask_owner",
    "ops_campaigns",
    "ops_case_changes",
    "ops_check_later",
    "ops_connection_add",
    "ops_connections",
    "ops_declare",
    "ops_edit_case_dict",
    "ops_finish",
    "ops_kill",
    "ops_note",
    "ops_outputs",
    "ops_submit",
    "ops_tune_status",
    "read_file",
    "tool_call",
    "tool_search",
    "web_fetch",
    "write_file",
}

#: Tools trunk grew after the fork was cut; none may reach this product's face.
TRUNK_NEW_SIX = {
    "create_playbook",
    "deliver_files",
    "find_skill",
    "load_playbook",
    "plugin",
    "run_subagent_dag",
}


def test_the_products_tool_face_equals_the_forks_config_intent(grounded, tmp_path, monkeypatch):
    """Build the loop from the rendered config; the model-visible tool set is
    the fork's config intent and nothing more, pinned from both ends."""
    from raven.config.loader import load_config
    from raven.config.raven import load_raven_config
    from raven.contracts.llm_provider import LLMResponse
    from raven.core import plugin_stack, runtime
    from raven.providers.base import LLMProvider

    class _StubProvider(LLMProvider):
        def __init__(self) -> None:
            super().__init__(api_key="test")

        async def chat(
            self,
            messages,
            tools=None,
            model=None,
            max_tokens=4096,
            temperature=0.7,
            reasoning_effort=None,
            tool_choice=None,
            **kwargs,
        ):
            return LLMResponse(content="", tool_calls=[])

        def get_default_model(self):
            return "test-model"

    monkeypatch.setattr(
        plugin_stack,
        "plugin_discovery_sources",
        lambda: {
            "bundled_dir": tmp_path / "none",
            "user_dir": tmp_path / "none",
            "project_dir": tmp_path / "none",
            "entry_points_group": None,
        },
    )
    rendered = grounded.render_config(RUN_PY.parent / "config.json")
    import raven.home as home

    monkeypatch.setattr(home, "_current_config_path", rendered)
    config = load_config(rendered)
    ec_config = load_raven_config(rendered)
    rt = runtime.build_runtime(config, ec_config, provider=_StubProvider())
    try:
        visible = {d["function"]["name"] for d in rt.loop.tools.get_definitions()}
    finally:
        rt.discard()
    assert visible == VENDORED_TOOL_FACE
    disabled = set(json.loads((RUN_PY.parent / "config.json").read_text())["tools"]["disabledTools"])
    assert TRUNK_NEW_SIX <= disabled, "the trunk-new six stay disabled by config, not by luck"
    assert {"exec", "message"} & disabled == set(), "the ruled-open pair stays open"


def test_the_render_declares_three_felt_profiles_with_high_as_the_shipped_one(grounded, tmp_path):
    """Owner's naming (2026-09-04): Medium / High / Max. Measured on the on-call
    model, low/medium/high thinking are indistinguishable, so the three profiles
    are thinking off, the shipped default, and thinking at max -- one knob the
    loop applies to the model call. The baseline carries an empty diff; the two
    others carry exactly the generation key that moves."""
    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text())

    modes = data["acp"]["modes"]
    assert list(modes) == ["medium", "high", "max"]
    assert data["acp"]["defaultMode"] == "high"
    assert modes["high"]["overlay"] == {}
    assert modes["medium"]["overlay"] == {"agents": {"defaults": {"reasoningEffort": "none"}}}
    assert modes["max"]["overlay"] == {"agents": {"defaults": {"reasoningEffort": "max"}}}
    assert [modes[m]["name"] for m in modes] == ["Medium", "High", "Max"]
    shipped_cap = data["agents"]["defaults"]["maxToolIterations"]
    assert all(modes[m]["maxToolIterations"] == shipped_cap for m in modes), "no profile moves the cap"
