"""The agents/ code launcher: rendering, refusals, the two hostings, the face.

The B-side product holds the same launch contract as its vendored twin while
consuming installed raven: secrets merge into a rendered 0600 config whose
parent decides the data dir, the workspace is pinned to the hosting's state
partition, the tool guide and coding conduct refresh untouched seeds, and the code-flow
and its tool face are switched on through the rendered slice (verdict D6; the
write gate and its worktree isolation retired, so nothing arms). The
ACP hosting execs ``python -m raven acp``; the CLI hosting runs one
adjudicated ``raven agent -m`` turn and owes the fork launcher's five
commitments (preamble, transcript verdict, changes footer, workspace pin,
exit 124 vs 1). The strongest pins are the trunk-loader round-trip and the
hermetic tool face. The fork-loader round-trip retired with the swap: the
render now names ``plugins.dirs``, which the fork's own loader forbids by
design -- the fork engine is no longer a consumer of this render, and the
vendored twin keeps its own untouched launcher and config.
"""

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
RUN_PY = REPO / "agents" / "raven-code" / "run.py"
# The vendored twin retired with its directory; what survives of it is the
# fixture the roster-identity pin still reads.
FORK = REPO / "tests" / "fixtures" / "vendored_fork" / "raven-code"


@pytest.fixture()
def launcher():
    spec = importlib.util.spec_from_file_location("agents_code_run", RUN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def grounded(launcher, tmp_path, monkeypatch):
    """A launcher pointed at a scratch home and state root, secrets set."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODE_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("CODE_ACP_HOME", raising=False)
    monkeypatch.setenv("CODE_API_KEY", "sk-own")
    monkeypatch.delenv("CODE_SERPER_API_KEY", raising=False)
    monkeypatch.delenv("CODE_JINA_API_KEY", raising=False)
    monkeypatch.delenv("CODE_PROJECT_FILES", raising=False)
    # Set, not deleted: a deleted switch falls back to the folder's .env, which
    # a developer's machine may use to turn the conduct or its discipline off.
    monkeypatch.setenv("CODE_CONDUCT", "on")
    monkeypatch.setenv("CODE_CONDUCT_DISCIPLINE", "on")
    for retired in (
        "RAVEN_WORKSPACE_ALLOC_BASE",
        "RAVEN_WORKSPACE_ALLOC_REPOS",
        "RAVEN_WORKSPACE_STATE_BUCKET",
    ):
        monkeypatch.delenv(retired, raising=False)
    return launcher


def _render(grounded):
    return grounded.render_acp_config(RUN_PY.parent / "config.json")


def _hermetic_build(rendered, tmp_path, monkeypatch):
    """Build the runtime from a rendered config, hermetically: plugin
    discovery pinched to nothing (the render's plugins.dirs row is the only
    lane in), a stub provider, the config path pinned. Returns the visible
    tool names and the cast gates' class names."""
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
    import raven.home as home

    monkeypatch.setattr(home, "_current_config_path", rendered)
    config = load_config(rendered)
    ec_config = load_raven_config(rendered)
    rt = runtime.build_runtime(config, ec_config, provider=_StubProvider())
    try:
        definitions = [dict(d) for d in rt.loop.tools.get_definitions()]
        visible = {d["function"]["name"] for d in definitions}
        gates = [type(gate).__name__ for gate in rt.loop.tools.tool_gates]
    finally:
        rt.discard()
    return visible, gates, definitions


# --- the prompt assets: the guide and the conduct ---------------------------
#: The guide documents the product's real face and nothing the face lacks.
#: The fork template taught exec sessions and the job workbench; those tools
#: have not boarded (PENDING_WAVE_TOOLS below), so a guide still teaching them
#: would promise what the model cannot call. When their wave lands, the
#: sections come back with the tools.
GUIDE_MUST_NAME = (
    "exec",
    "run_in_background",
    "read_file",
    "write_file",
    "edit_file",
    "grep",
    "glob",
    "todo",
    "ops_connection_add",
)
GUIDE_MUST_NOT_NAME = ("exec_write", "exec_read", "job_status", "job_wait", "job_cancel", "cron", "todowrite")
CARRIED_GUIDE = RUN_PY.parent / "plugins" / "code-flow" / "prompts" / "TOOLS_CODE.md"
CONDUCTS = {
    "default": RUN_PY.parent / "plugins" / "code-flow" / "prompts" / "CODE_CONDUCT_default.md",
    "anthropic": RUN_PY.parent / "plugins" / "code-flow" / "prompts" / "CODE_CONDUCT_anthropic.md",
}
#: Words that would tie the conduct to one evaluation harness rather than to
#: engineering; the prompt-wording rule (generic engineering only) bans them.
CONDUCT_MUST_NOT_NAME = ("TASK_COMPLETE", "SWE-bench", "benchmark", "harness", "grader")
#: The discipline, held apart from the conduct that carries it (the fork's own
#: shape) so it can be measured -- and dropped -- on its own.
DISCIPLINE = RUN_PY.parent / "plugins" / "code-flow" / "prompts" / "CODE_DISCIPLINE.md"


def test_the_carried_guide_teaches_the_face_it_ships():
    text = CARRIED_GUIDE.read_text()
    for name in GUIDE_MUST_NAME:
        assert name in text, f"the guide is silent about {name}"
    for name in GUIDE_MUST_NOT_NAME:
        assert name not in text, f"the guide promises {name}, which the face does not carry"


def test_the_seeded_guide_is_the_carried_asset(grounded, tmp_path):
    """What lands in the state partition equals the carried guide byte for
    byte. Raven writes workspace templates only for files still missing, so
    seeding first keeps this guidance in front of the model instead of the
    trunk template that would otherwise land there."""
    _render(grounded)
    seeded = (tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp" / "TOOLS.md").read_bytes()
    assert seeded == CARRIED_GUIDE.read_bytes()


def test_the_conduct_is_seeded_as_agent_md_for_the_configured_models_family(grounded, tmp_path):
    """config.json routes an anthropic model, so the anthropic variant lands
    as ``agent_memory/profile/agent.md`` -- the bootstrap file rendered right
    after the host identity, which stays (the runtime facts live there)."""
    _render(grounded)
    partition = tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp"
    seeded = (partition / "agent_memory" / "profile" / "agent.md").read_text()
    assert seeded == grounded.render_conduct("anthropic/claude-opus-5")
    assert "## Software Engineering Discipline" in seeded, "the discipline is spliced in, not referenced"
    assert "{{" not in seeded, "no sentinel survives the render"
    soul = partition / "agent_memory" / "profile" / "soul.md"
    assert soul.read_text() == grounded.SOUL.read_text(), "the product identity is seeded beside the conduct"
    assert "personal AI assistant" not in soul.read_text()


def test_the_soul_survives_the_cli_hostings_template_sync(grounded, tmp_path):
    """The one-turn CLI hosting runs ``raven agent``, whose startup syncs the
    workspace templates -- and trunk's SOUL.md template is a personal assistant
    with a personality. The sync only creates what is missing, so the soul this
    product seeds first is the one bootstrap reads, on this hosting as on ACP."""
    from raven.utils.workspace import sync_workspace_templates

    rendered = _render(grounded)
    partition = rendered.parent
    soul = partition / "agent_memory" / "profile" / "soul.md"
    conduct = partition / "agent_memory" / "profile" / "agent.md"
    before = (soul.read_bytes(), conduct.read_bytes())

    sync_workspace_templates(partition, silent=True)

    assert (soul.read_bytes(), conduct.read_bytes()) == before
    assert soul.read_text().startswith("# Soul\n\nI am Raven-Code, a coding agent.")
    assert "personal AI assistant" not in soul.read_text()


def test_the_soul_speaks_engineering_not_evaluation(grounded):
    text = grounded.SOUL.read_text()
    for word in CONDUCT_MUST_NOT_NAME:
        assert word not in text, f"the soul names {word}"


def test_the_published_slice_names_the_checkouts_instruction_files(grounded):
    """The coding set rides the flow slice, from the published file through
    the render; the launcher's setting empties it without a config edit."""
    published = json.loads((RUN_PY.parent / "config.json").read_text())
    assert published["plugins"]["config"]["code-flow"]["projectFiles"] == ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"]
    data = json.loads(_render(grounded).read_text())
    assert data["plugins"]["config"]["code-flow"]["projectFiles"] == ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"]


def test_the_checkouts_files_go_off_from_the_products_own_settings(grounded, monkeypatch):
    monkeypatch.setenv("CODE_PROJECT_FILES", "off")
    data = json.loads(_render(grounded).read_text())
    assert data["plugins"]["config"]["code-flow"]["projectFiles"] == []


def test_a_custom_config_without_the_names_still_gets_the_coding_set(grounded, tmp_path):
    """Same shape as the flow and tool switches: the launcher fills the names
    in for its own renders; an explicit empty list in a custom config wins."""
    source = json.loads((RUN_PY.parent / "config.json").read_text())
    del source["plugins"]["config"]["code-flow"]["projectFiles"]
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(source))
    data = json.loads(grounded.render_acp_config(custom).read_text())
    assert data["plugins"]["config"]["code-flow"]["projectFiles"] == ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"]

    source["plugins"]["config"]["code-flow"]["projectFiles"] = []
    custom.write_text(json.dumps(source))
    data = json.loads(grounded.render_acp_config(custom).read_text())
    assert data["plugins"]["config"]["code-flow"]["projectFiles"] == []


def test_the_conduct_variant_follows_the_model_family(launcher):
    assert launcher.conduct_source("anthropic/claude-opus-5") == CONDUCTS["anthropic"]
    assert launcher.conduct_source("claude-sonnet-4") == CONDUCTS["anthropic"]
    assert launcher.conduct_source("openai/gpt-5") == CONDUCTS["default"]
    assert launcher.conduct_source("deepseek/deepseek-v4") == CONDUCTS["default"]
    assert launcher.conduct_source(None) == CONDUCTS["default"]


def test_the_conduct_is_regenerated_on_every_render_and_an_edit_is_backed_up(grounded, tmp_path):
    _render(grounded)
    conduct = tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp" / "agent_memory" / "profile" / "agent.md"
    shipped = conduct.read_text()
    conduct.write_text("operator tuned")
    _render(grounded)
    assert conduct.read_text() == shipped
    assert [b.read_text() for b in conduct.parent.glob("agent.md.bak-*")] == ["operator tuned"]


def _launcher_render_conduct(variant: str) -> str:
    """The conduct as the launcher composes it, imported the way a test can."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("agents_code_run_render", RUN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    model = "anthropic/claude-opus-5" if variant == "anthropic" else "deepseek/deepseek-v4"
    return mod.render_conduct(model)


@pytest.mark.parametrize("variant", sorted(CONDUCTS))
def test_the_conduct_speaks_engineering_not_evaluation(variant):
    """The wording rule: generic engineering only. No harness token, no
    benchmark name -- the conduct reads the same to a model on a real task and
    to one under measurement. And the stale-test rule carries its own baseline
    requirement, so a gate asking for that baseline enforces the prompt rather
    than contradicting it."""
    # The rendered composition, not the carried file: the carried one holds the
    # discipline sentinel, and what the wording rule binds is what the model
    # actually reads.
    text = _launcher_render_conduct(variant)
    for word in CONDUCT_MUST_NOT_NAME:
        assert word not in text, f"{variant}: {word!r} ties the conduct to a harness"
    assert "git stash -u" in text, "the stale-test exception names the baseline evidence it needs"
    for tool in ("glob", "grep", "read_file", "edit_file", "write_file", "run_in_background"):
        assert tool in text, f"{variant}: the tool policy is silent about {tool}"
    for absent in ("exec_write", "exec_read", "job_status", "session:"):
        assert absent not in text, f"{variant}: the conduct teaches {absent}, which the face lacks"
    assert "{{" not in text, "no unrendered sentinel"


def test_the_guide_is_regenerated_on_every_render_and_an_edit_is_backed_up(grounded, tmp_path):
    _render(grounded)
    guide = tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp" / "TOOLS.md"
    shipped = guide.read_text()
    guide.write_text("operator tuned")
    _render(grounded)
    assert guide.read_text() == shipped
    assert [b.read_text() for b in guide.parent.glob("TOOLS.md.bak-*")] == ["operator tuned"]


def test_the_roster_row_identity_is_the_vendored_twins():
    """The spawn-facing text the host router reads stays byte-identical --
    except the description: the frozen A side still promises the worktree
    authorization the write gate used to ask for, and this side, which
    retired that gate, tells the orchestrator about parallel sessions
    instead."""
    ours = json.loads((RUN_PY.parent / "subagent.json").read_text())
    theirs = json.loads((FORK / "subagent.json").read_text())
    for field in (
        "name",
        "kind",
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
    assert "worktree" not in ours["description"].lower(), "no retired promise in the roster line"
    assert "at the same time" in ours["description"], "the parallel-sessions guidance replaces it"
    # This product does not own run-and-watch work; mirroring the fork's
    # absence is what keeps the oncall steering inapplicable here.
    assert "ownsWatchedWork" not in ours
    assert "ownsWatchedWork" not in theirs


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
    assert ids == {"raven-code"}


# --- the render: secrets, pinning, the plugin, the flow slice ----------------


def test_the_render_merges_secrets_pins_workspace_and_enables_the_flow(grounded, tmp_path):
    """The acp partition (the engine home, the rendered file's parent) sits in
    the raven DATA directory, outside the host Agent home the
    surfaces hand over as a session cwd (w109); the work -- repos, the state
    bucket -- stays under CODE_STATE_ROOT."""
    rendered = _render(grounded)
    data = json.loads(rendered.read_text())
    acp = (tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp").resolve()
    assert data["providers"]["custom"]["apiKey"] == "sk-own"
    assert data["agents"]["defaults"]["workspace"] == str(acp)
    flow = data["plugins"]["config"]["code-flow"]
    assert flow["enabled"] is True
    assert "workspaceGate" not in flow, "the write gate retired; the render arms nothing"
    assert rendered.parent == acp


def test_the_engine_home_is_never_inside_the_configured_host_home(grounded, tmp_path):
    """The w109 containment pin, both ways: the rendered engine home is outside
    the host Agent home, and the runtime's own guard accepts the host home as a
    session working directory against that engine home -- the exact dispatch
    the web surface performs, which used to refuse."""
    from raven.agent.workdir import validate_override

    data = json.loads(_render(grounded).read_text())
    engine_home = Path(data["agents"]["defaults"]["workspace"]).resolve()
    host_home = (tmp_path / "home" / "workspace").resolve()
    assert engine_home != host_home
    assert host_home not in engine_home.parents
    host_home.mkdir(parents=True, exist_ok=True)
    assert validate_override(str(host_home), agent_home=engine_home) == host_home
    # And the other half of the fork's concern stays refused: the raven data
    # directory (config.json, oauth tokens) now CONTAINS the engine home, and
    # the engine home itself is nobody's working directory.
    with pytest.raises(ValueError):
        validate_override(str(tmp_path / "home"), agent_home=engine_home)
    with pytest.raises(ValueError):
        validate_override(str(engine_home), agent_home=engine_home)


def test_code_acp_home_override_wins_outright(grounded, tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_ACP_HOME", str(tmp_path / "elsewhere" / "acp"))
    data = json.loads(_render(grounded).read_text())
    assert data["agents"]["defaults"]["workspace"] == str(tmp_path / "elsewhere" / "acp")


def test_the_render_declares_the_plugin_dirs(grounded):
    """The swap's production-discovery line: the render names the plugin
    directory, so the code-flow hook boards every serve.
    (Until the swap this was pinned NEGATIVE -- the fork loader forbade the
    key; that lane retired with the fork engine.)"""
    data = json.loads(_render(grounded).read_text())
    assert data["plugins"]["dirs"] == [str(RUN_PY.parent / "plugins")]


def test_a_config_without_the_flow_slice_still_enables_the_flow(grounded, tmp_path, monkeypatch):
    """The launcher flips the flow on: on a custom --config lacking the
    code-flow slice, the render still carries enabled: true, and the loop
    built from it casts no tool gate (the write gate retired). The fork armed
    via env regardless of which config file it served, so the swapped product
    must not behave any differently on a slice-less config. Pinned from both
    ends."""
    source = json.loads((RUN_PY.parent / "config.json").read_text())
    del source["plugins"]["config"]["code-flow"]
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(source))
    rendered = grounded.render_acp_config(custom)
    flow = json.loads(rendered.read_text())["plugins"]["config"]["code-flow"]
    assert flow["enabled"] is True
    _, gates, _defs = _hermetic_build(rendered, tmp_path, monkeypatch)
    assert gates == [], "the flow casts no tool gate: the write gate retired with worktree isolation"


def test_an_operators_explicit_opt_out_survives_the_render(grounded, tmp_path):
    """setdefault, not assignment: D6's opt-out stays an operator's to make."""
    source = json.loads((RUN_PY.parent / "config.json").read_text())
    source["plugins"]["config"]["code-flow"] = {"enabled": False}
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(source))
    flow = json.loads(grounded.render_acp_config(custom).read_text())["plugins"]["config"]["code-flow"]
    assert flow["enabled"] is False


def test_everos_ships_on_through_the_render(grounded):
    """Fleet parity: design, oncall, ppt and research all run everos, and the
    coding agent remembers too. The old double-off posture (backend null plus
    the plugin opt-out) was inherited from the vendored twin's comparison
    hygiene, and the twin is retired."""
    data = json.loads(_render(grounded).read_text())
    assert data["memory"]["backend"] == "everos"
    assert "everos-memory" not in (data["plugins"].get("disabled") or [])


def test_the_product_config_ships_compaction_enabled(grounded):
    """The trunk factory default is off; this product's slice turns it on,
    which is the fork's shipped posture (its knob defaults on). Pinned from
    the published file and through the trunk loader's reading of the render."""
    from raven.config.loader import load_config

    published = json.loads((RUN_PY.parent / "config.json").read_text())
    assert published["agents"]["defaults"]["compaction"] == {"enabled": True}
    config = load_config(_render(grounded))
    assert config.agents.defaults.compaction.enabled is True


def test_optional_keys_fall_back_per_slot_to_the_host_config(grounded, tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"tools": {"web": {"search": {"apiKey": "host-serper"}}}}))
    data = json.loads(_render(grounded).read_text())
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
    data = json.loads(_render(grounded).read_text())
    providers = data["tools"]["web"]["providers"]
    assert providers["serper"]["apiKey"] == "host-serper"
    assert providers["jina"]["apiKey"] == "host-jina"
    assert data["tools"]["web"]["search"]["maxResults"] == 5, "the product's own search knobs stay"


def test_an_own_web_key_outranks_the_hosts_vendor_slot(grounded, tmp_path, monkeypatch):
    """CODE_SERPER_API_KEY lands in the pre-vendor leaf, which trunk reads only
    after an empty vendor slot; inheriting the host's slot beside it would have
    the host's key silently answer for the one this product set."""
    monkeypatch.setenv("CODE_SERPER_API_KEY", "sk-own-serper")
    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    data = json.loads(_render(grounded).read_text())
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
    data = json.loads(_render(grounded).read_text())
    web = data["tools"]["web"]
    assert web["providers"]["tavily"]["apiKey"] == "host-tavily"
    assert web["search"]["provider"] == "tavily" and web["fetch"]["provider"] == "tavily"


def test_the_launcher_carries_nothing_under_a_raven_without_the_helper(grounded, tmp_path, monkeypatch):
    """A stamped launcher can load on a raven that predates vendor inheritance;
    the missing name must read as "carry nothing" rather than AttributeError."""
    from raven.config import product_render

    monkeypatch.delattr(product_render, "inherit_web_vendors", raising=False)
    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    data = json.loads(_render(grounded).read_text())
    assert "providers" not in data["tools"]["web"]


def test_the_inherited_key_resolves_through_trunks_own_predicate(grounded, tmp_path):
    """Trunk's resolver is the reader; assert the render against it rather than
    against the dict shape it happens to write."""
    from raven.config.loader import load_config

    _host_web(tmp_path, {"providers": {"serper": {"apiKey": "host-serper"}}})
    config = load_config(_render(grounded))
    assert config.tools.web.vendor_key("serper") == "host-serper"
    assert config.effective_web_vendor_key("serper") == "host-serper"


def test_an_own_web_key_keeps_its_vendor_against_a_host_that_chose_another(grounded, tmp_path, monkeypatch):
    """The host's choice must not switch this render off the key it already pays with.

    Before the own-key guard, a host on Tavily moved the selection to Tavily
    while CODE_SERPER_API_KEY sat in the pre-vendor leaf unread: the product
    paid for a key nothing used.
    """
    from raven.agent.tools.web import WebSearchTool
    from raven.config.loader import load_config

    monkeypatch.setenv("CODE_SERPER_API_KEY", "sk-own-serper")
    _host_web(
        tmp_path,
        {
            "providers": {"tavily": {"apiKey": "host-tavily"}},
            "search": {"provider": "tavily"},
            "fetch": {"provider": "tavily"},
        },
    )

    config = load_config(_render(grounded))
    provider = config.tools.web.search.provider

    assert provider == "serper", "the product's own key keeps its default vendor"
    assert WebSearchTool.is_configured(config.effective_web_vendor_key(provider), provider)


def test_a_host_choice_that_resolves_no_key_does_not_withhold_web_search(grounded, tmp_path, monkeypatch):
    """The worse half: a host naming Tavily with no Tavily key anywhere.

    Following the name alone moved this render from configured (its own Serper
    key) to withheld, which is the symptom the vendor-table inheritance exists
    to remove.
    """
    from raven.agent.tools.web import WebSearchTool
    from raven.config.loader import load_config

    monkeypatch.setenv("CODE_SERPER_API_KEY", "sk-own-serper")
    _host_web(tmp_path, {"search": {"provider": "tavily"}, "fetch": {"provider": "tavily"}})

    config = load_config(_render(grounded))
    provider = config.tools.web.search.provider

    assert provider == "serper"
    assert WebSearchTool.is_configured(config.effective_web_vendor_key(provider), provider)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not available on Windows")
def test_the_rendered_file_is_owner_only(grounded):
    assert stat.S_IMODE(_render(grounded).stat().st_mode) == 0o600


def test_the_render_loads_through_trunks_own_loader(grounded):
    from raven.config.loader import load_config
    from raven.config.raven import load_raven_config

    rendered = _render(grounded)
    config = load_config(rendered)
    assert config.agents.defaults.model == "anthropic/claude-opus-5.5"
    extensions = load_raven_config(rendered)
    assert extensions.plugins.disabled == []
    assert extensions.plugins.config["code-flow"] == {
        "enabled": True,
        "tools": {
            "enabled": True,
            "restrictToWorkspace": False,
            "exec": {"maxTimeout": 600, "timeout": 120, "pathAppend": "", "sandboxBackend": "none"},
        },
        "projectFiles": ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"],
    }
    # No skillForge block in the product config (fleet parity): the trunk
    # defaults land whole.
    assert extensions.skill_forge.model_dump() == type(extensions.skill_forge)().model_dump()


def test_no_llm_key_anywhere_refuses_before_serving(grounded, monkeypatch):
    """Refusal-before-serve survives the swap: the key check still precedes
    the exec, so no process starts and no secret-holding render survives."""
    monkeypatch.delenv("CODE_API_KEY", raising=False)
    monkeypatch.setattr(grounded.os, "execv", lambda *a: pytest.fail("execv must not be reached"))
    monkeypatch.setattr(grounded.subprocess, "call", lambda *a: pytest.fail("ACP serving must not be reached"))
    with pytest.raises(SystemExit):
        grounded.serve(SimpleNamespace(config=str(RUN_PY.parent / "config.json")))


# --- the acp exec lane: installed raven ---------------------------------------


def test_the_acp_exec_lane_is_installed_ravens(grounded, tmp_path, monkeypatch):
    """The served process is ``python -m raven acp`` on this interpreter,
    execed on POSIX so it inherits this pid and stdio; the rendered file is on disk at
    exec time; and the fork's env arming is gone -- the flow is switched on
    through the rendered slice, not the process environment."""
    monkeypatch.setattr(sys, "platform", "linux")
    calls = {}

    def fake_execv(binary, argv):
        calls["binary"] = binary
        calls["argv"] = list(argv)
        calls["rendered_alive"] = Path(argv[-1]).is_file()
        raise SystemExit(0)

    monkeypatch.setattr(grounded.os, "execv", fake_execv)
    with pytest.raises(SystemExit):
        grounded.serve(SimpleNamespace(config=str(RUN_PY.parent / "config.json")))

    acp = (tmp_path / "home" / "subagent_sessions" / "raven-code" / "acp").resolve()
    assert calls["binary"] == sys.executable
    assert calls["argv"][:5] == [sys.executable, "-m", "raven", "acp", "--config"]
    rendered = Path(calls["argv"][5])
    assert rendered.parent == acp
    assert calls["rendered_alive"]
    for retired in (
        "RAVEN_WORKSPACE_ALLOC_BASE",
        "RAVEN_WORKSPACE_ALLOC_REPOS",
        "RAVEN_WORKSPACE_STATE_BUCKET",
    ):
        assert retired not in os.environ


# --- the cli hosting: one adjudicated turn ------------------------------------


def _cli_args(workspace: Path, session: str = "conv-1", **overrides):
    base = {
        "task": "fix the bug",
        "prompt_file": None,
        "session": session,
        "job": None,
        "workspace": str(workspace),
        "config": str(RUN_PY.parent / "config.json"),
        "timeout": 0,
        "keep_going": False,
        "verbose": False,
        "result_json": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture()
def cli_run(grounded, tmp_path, monkeypatch):
    """Run the CLI hosting with a fake engine; returns (invoke, calls).

    The fake stands in for the ``raven agent`` subprocess only -- git
    invocations (describe_changes) pass through to the real subprocess.run.
    ``calls['answer']`` seeds the transcript row the fake commits;
    ``calls['raise_timeout']`` kills the run the way a deadline does.
    """
    real_run = subprocess.run
    calls = {"answer": None, "raise_timeout": False, "rc": 0, "argv": None, "result": None}

    def fake_run(argv, cwd=None, timeout=None, capture_output=False, text=False, **kwargs):
        if not (argv and argv[0] == sys.executable and argv[1:4] == ["-m", "raven", "agent"]):
            return real_run(argv, cwd=cwd, timeout=timeout, capture_output=capture_output, text=text, **kwargs)
        calls["argv"] = list(argv)
        calls["cwd"] = cwd
        calls["timeout"] = timeout
        calls["env"] = kwargs.get("env")
        calls["rendered"] = json.loads(Path(argv[argv.index("--config") + 1]).read_text())
        session = argv[argv.index("--session") + 1]
        workspace = Path(argv[argv.index("--workspace") + 1])
        if calls["answer"] is not None:
            transcript = grounded.session_file(
                Path(calls["rendered"]["agents"]["defaults"]["workspace"]), workspace, session.partition(":")[2]
            )
            transcript.parent.mkdir(parents=True, exist_ok=True)
            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"role": "assistant", "content": calls["answer"]}) + "\n")
        if calls["result"] is not None:
            path = Path(argv[argv.index("--result-json") + 1])
            path.write_text(json.dumps(calls["result"]), encoding="utf-8")
        if calls["raise_timeout"]:
            raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout or 0)
        return SimpleNamespace(returncode=calls["rc"], stderr="")

    monkeypatch.setattr(grounded.subprocess, "run", fake_run)

    def invoke(args):
        return grounded.run_task(args)

    return invoke, calls


def test_the_cli_lane_is_installed_ravens_agent_turn(cli_run, grounded, tmp_path, capsys):
    """The turn is ``python -m raven agent`` under the rendered config, run
    from the workspace (raven groups sessions by launch directory), on the
    full ``cli:<id>`` session form, markdown off, the task preambled -- and
    without the fork's two skill flags (verdict D5: installed raven has
    neither, and this product ships skillForge off)."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "done: the bug is fixed"
    rc = invoke(_cli_args(workspace))
    assert rc == 0
    assert calls["cwd"] == str(workspace.resolve())
    assert calls["argv"][:4] == [sys.executable, "-m", "raven", "agent"]
    assert calls["argv"][calls["argv"].index("--session") + 1] == "cli:conv-1"
    assert "--no-markdown" in calls["argv"]
    assert "--wait-skill-extract" not in calls["argv"]
    assert "--flush-skill-buffer" not in calls["argv"]
    assert calls["argv"][-2] == "-m"
    sent = calls["argv"][-1]
    assert sent.startswith("fix the bug\n\n---\nEnvironment: You are working in")
    assert capsys.readouterr().out.strip().startswith("done: the bug is fixed")
    rendered = Path(calls["argv"][calls["argv"].index("--config") + 1])
    assert not rendered.exists(), "the secret-holding render must not outlive the turn"


def test_the_cli_render_enables_the_flow_beside_the_conversation_state(cli_run, tmp_path):
    """The CLI hosting renders the flow and pins the conversation's workspace."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "ok"
    invoke(_cli_args(workspace))
    state_dir = (tmp_path / "state" / "instance-conv-1").resolve()
    assert calls["rendered"]["plugins"]["config"]["code-flow"] == {
        "enabled": True,
        "tools": {
            "enabled": True,
            "restrictToWorkspace": False,
            "exec": {"maxTimeout": 600, "timeout": 120, "pathAppend": "", "sandboxBackend": "none"},
        },
        "projectFiles": ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"],
        "verifyDeliverables": True,
    }
    assert calls["rendered"]["plugins"]["dirs"] == [str(RUN_PY.parent / "plugins")]
    assert calls["rendered"]["agents"]["defaults"]["workspace"] == str(state_dir)


def test_the_transcript_verdict_takes_the_last_committed_answer(grounded, tmp_path):
    """A row carrying tool_calls is a step, metadata is not a message, and
    only rows past the resume snapshot count."""
    transcript = tmp_path / "t.jsonl"
    rows = [
        {"_type": "metadata", "metadata": {}},
        {"role": "assistant", "content": "stale answer from the previous turn"},
        {"role": "user", "content": "fix it"},
        {"role": "assistant", "content": "working", "tool_calls": [{"id": "1"}]},
        {"role": "assistant", "content": "the committed answer"},
        {"role": "assistant", "content": "turn failed", "turn_ended": {"status": "error"}},
        {"role": "assistant", "content": "silent", "silent": True},
    ]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert grounded.extract_answer(transcript) == "the committed answer"
    assert grounded.extract_answer(transcript, skip_lines=5) is None


def test_a_resumed_turn_cannot_replay_the_previous_answer(cli_run, tmp_path, capsys):
    """The second turn snapshots the transcript length first; producing
    nothing new is a failure, not a success carrying stale text."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "first turn answer"
    assert invoke(_cli_args(workspace)) == 0
    capsys.readouterr()
    calls["answer"] = None
    rc = invoke(_cli_args(workspace))
    assert rc == 1
    assert "FAILED" in capsys.readouterr().out


def test_the_workspace_pointer_pins_the_conversation(grounded, tmp_path):
    """The first turn's workspace is recorded and replayed; a contradicting
    --workspace is refused rather than silently starting a new history."""
    state_dir = tmp_path / "instance"
    state_dir.mkdir()
    first = tmp_path / "repo-a"
    first.mkdir()
    assert grounded.resolve_workspace(state_dir, str(first)) == first.resolve()
    assert grounded.resolve_workspace(state_dir, None) == first.resolve()
    with pytest.raises(SystemExit) as excinfo:
        grounded.resolve_workspace(state_dir, str(tmp_path / "repo-b"))
    assert "already bound" in str(excinfo.value)


def test_the_task_preamble_is_task_first_and_resume_aware(grounded, tmp_path):
    """Task first (everos summarises the head of the message), environment
    after; a resumed turn says what is still there instead of re-introducing
    the directory as if it were fresh."""
    fresh = grounded.build_task("do the thing", tmp_path, resuming=False)
    assert fresh.startswith("do the thing\n\n---\nEnvironment: You are working in")
    resumed = grounded.build_task("do the thing", tmp_path, resuming=True)
    assert "continuing in" in resumed and "still present" in resumed


def test_a_session_flag_cannot_escape_the_state_root(grounded):
    assert "/" not in grounded.safe_name("../../elsewhere")
    assert grounded.safe_name("../../elsewhere") == "_.._elsewhere"


def test_the_session_transcript_path_is_ravens_own(grounded, tmp_path):
    """Computed by SessionManager, not reproduced: the grouping and the id
    escaping stay raven's functions, so they cannot drift apart."""
    from raven.session.manager import SessionManager
    from raven.utils.paths import project_slug

    partition = tmp_path / "part"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    expected = SessionManager(partition, project_slug=project_slug(workspace), project_dir=workspace).session_path(
        "cli:abc"
    )
    assert grounded.session_file(partition, workspace, "abc") == expected


def test_a_timeout_kill_exits_124_with_nothing_committed(cli_run, tmp_path, capsys):
    """GNU timeout's code, kept distinct from 1: a kill says nothing about
    the work, and the caller decides whether to rerun with a longer deadline."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["raise_timeout"] = True
    rc = invoke(_cli_args(workspace, timeout=5))
    assert rc == 124
    assert "TIMEOUT" in capsys.readouterr().out


def test_a_committed_answer_survives_the_timeout_kill(cli_run, tmp_path, capsys):
    """An answer that reached the transcript before the kill is the agent's
    own; the reply carries it plus the truth that the run was cut short."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "committed before the kill"
    calls["raise_timeout"] = True
    path = tmp_path / "result.json"
    rc = invoke(_cli_args(workspace, timeout=5, keep_going=True, result_json=path))
    assert rc == 124
    out = capsys.readouterr().out
    assert out.startswith("committed before the kill")
    assert "timed out: killed after 5s, after this answer was committed" in out
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["stopped_by"], record["answer_committed"]) == ("interrupted", "timeout", True)


@pytest.mark.parametrize(("status", "category", "code"), [("error", "auth", 10), ("cancelled", None, 130)])
def test_a_hard_timeout_keeps_the_provisional_error_or_cancelled_result(
    cli_run, tmp_path, capsys, status, category, code
):
    """A child that filed an error or cancellation and then hung in cleanup is
    still that ending. The launcher's hard kill must not relabel the actionable
    result it already received as a timeout, in the record or on stdout."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["raise_timeout"] = True
    calls["result"] = {"status": status, "error_category": category, "exit_code": code, "elapsed_ms": 0}
    path = tmp_path / "result.json"

    rc = invoke(_cli_args(workspace, timeout=5, result_json=path))

    assert rc == code
    out = capsys.readouterr().out
    assert "TIMEOUT" not in out
    if status == "error":
        assert f"FAILED: Raven-Code reported exit code {code} (auth)" in out
    else:
        assert "CANCELLED: Raven-Code reported a cancellation" in out
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["error_category"], record["exit_code"]) == (status, category, code)


def test_a_hard_timeout_keeps_a_refusal_gradeable(cli_run, tmp_path):
    """A provisional refusal result is relabeled as a deadline stop, but the
    category that makes it gradeable survives the relabel."""
    from raven.cli._agent_result import AgentResult

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["raise_timeout"] = True
    calls["result"] = {
        "status": "interrupted",
        "error_category": "actions_refused",
        "exit_code": 3,
        "elapsed_ms": 0,
    }
    path = tmp_path / "result.json"

    assert invoke(_cli_args(workspace, timeout=5, result_json=path)) == 124
    record = AgentResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert (record.status, record.stopped_by, record.error_category, record.exit_code) == (
        "interrupted",
        "timeout",
        "actions_refused",
        124,
    )
    assert record.can_grade()


@pytest.mark.parametrize(
    ("status", "category", "code", "note"),
    [
        ("error", "auth", 10, "failed: Raven-Code reported exit code 10 (auth); this answer was committed"),
        ("cancelled", None, 130, "cancelled: Raven-Code reported a cancellation; this answer was committed"),
    ],
)
def test_a_committed_answer_reports_the_provisional_ending(cli_run, tmp_path, capsys, status, category, code, note):
    """A committed reply is still printed after a hard kill, but its note names
    the error or cancellation the child filed rather than a timeout."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "Partial evidence."
    calls["raise_timeout"] = True
    calls["result"] = {"status": status, "error_category": category, "exit_code": code, "elapsed_ms": 0}
    path = tmp_path / "result.json"

    rc = invoke(_cli_args(workspace, timeout=5, result_json=path))

    assert rc == code
    out = capsys.readouterr().out
    assert "Partial evidence." in out
    assert note in out
    assert "timed out" not in out
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["answer_committed"]) == (status, code, True)


def test_a_committed_answer_survives_a_signal_kill(cli_run, tmp_path, capsys):
    """A signal kill with an answer already committed still reports that answer,
    as the deadline path does; the exit code stays 128 plus the signal."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "committed before the signal"
    calls["rc"] = -15
    path = tmp_path / "result.json"
    rc = invoke(_cli_args(workspace, result_json=path))
    assert rc == 143
    out = capsys.readouterr().out
    assert out.startswith("committed before the signal")
    assert "killed by signal 15: this answer was committed before the process died" in out
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["stopped_by"], record["answer_committed"], record["exit_code"]) == (
        "interrupted",
        "signal",
        True,
        143,
    )


def test_unclassified_worker_exit_is_reported_without_guessing_the_cause(cli_run, tmp_path, capsys):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["rc"] = 1
    rc = invoke(_cli_args(workspace, keep_going=True))
    assert rc == 1
    assert "Raven-Code exited 1 (agent_exit)" in capsys.readouterr().out


@pytest.mark.parametrize("child_code", [15, 0xC0000005, 0xC000013A, 130])
def test_windows_child_exit_keeps_native_status(cli_run, grounded, tmp_path, monkeypatch, capsys, child_code):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "committed before interruption"
    calls["rc"] = child_code
    path = tmp_path / "result.json"
    monkeypatch.setattr(grounded, "sys", SimpleNamespace(**(vars(sys) | {"platform": "win32"})))

    cancelled = child_code in (0xC000013A, 130)
    assert invoke(_cli_args(workspace, result_json=path, keep_going=True)) == (130 if cancelled else 1)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["agent_exit_code"] == child_code
    assert record["answer_committed"] is True
    if cancelled:
        assert (record["status"], record["stopped_by"], record["error_category"]) == ("cancelled", "cancelled", None)
        assert "committed before interruption" in capsys.readouterr().out
    else:
        assert (record["status"], record["stopped_by"], record["error_category"]) == ("error", None, "agent_exit")
        assert "Raven-Code exited 1 (agent_exit)" in capsys.readouterr().out


def test_windows_uses_matching_child_configuration_result(cli_run, grounded, tmp_path, monkeypatch):
    invoke, calls = cli_run
    calls["rc"] = 15
    calls["result"] = {"status": "error", "error_category": "configuration", "exit_code": 15, "elapsed_ms": 0}
    path = tmp_path / "result.json"
    monkeypatch.setattr(grounded, "sys", SimpleNamespace(**(vars(sys) | {"platform": "win32"})))

    assert invoke(_cli_args(tmp_path, result_json=path)) == 15
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["agent_exit_code"], record["error_category"]) == (15, "configuration")


def test_posix_keeps_gradeable_exit_when_child_result_is_missing(cli_run, grounded, tmp_path, monkeypatch):
    invoke, calls = cli_run
    calls["answer"] = "committed"
    calls["rc"] = 3
    path = tmp_path / "result.json"
    monkeypatch.setattr(grounded, "sys", SimpleNamespace(**(vars(sys) | {"platform": "linux"})))

    assert invoke(_cli_args(tmp_path, result_json=path, keep_going=True)) == 0
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["agent_exit_code"], record["error_category"]) == (0, 3, "agent_exit")


def test_launcher_preserves_child_result_when_scratch_cleanup_is_denied(cli_run, grounded, tmp_path, monkeypatch):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "done"
    calls["result"] = {"status": "completed", "exit_code": 0, "elapsed_ms": 0, "model": "stub"}
    result_path = tmp_path / "result.json"
    blocked: list[Path] = []

    class BlockedCleanup(tempfile.TemporaryDirectory):
        def cleanup(self):
            target = Path(self.name)
            super().cleanup()
            blocked.append(target)
            raise PermissionError("sharing violation")

    monkeypatch.setattr(grounded, "tempfile", SimpleNamespace(TemporaryDirectory=BlockedCleanup))
    assert invoke(_cli_args(workspace, result_json=result_path)) == 0
    assert blocked
    record = json.loads(result_path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["model"]) == ("completed", 0, "stub")


@pytest.mark.parametrize("option", ["workspace", "state_root", "host_home", "config"])
def test_launcher_classifies_unexpandable_paths(cli_run, grounded, tmp_path, monkeypatch, option):
    invoke, calls = cli_run
    unexpandable = Path("~missing-user") / "raven"
    expanduser = Path.expanduser

    def expand(path):
        if path == unexpandable:
            raise RuntimeError("Could not determine home directory.")
        return expanduser(path)

    monkeypatch.setattr(Path, "expanduser", expand)
    workspace = tmp_path / "repo"
    overrides = {}
    if option == "workspace":
        workspace = unexpandable
    elif option == "state_root":
        monkeypatch.setenv("CODE_STATE_ROOT", str(unexpandable))
    elif option == "host_home":
        monkeypatch.delenv("CODE_STATE_ROOT")
        monkeypatch.setattr(
            grounded.render, "host_config", lambda: {"agents": {"defaults": {"workspace": str(unexpandable)}}}
        )
    else:
        overrides["config"] = str(unexpandable)

    result_path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, result_json=result_path, **overrides)) == 15
    record = json.loads(result_path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")
    assert calls["argv"] is None
    assert not list(tmp_path.rglob(".config.rendered.*.json"))


@pytest.mark.parametrize("contents", ["[]", "null", "42"])
def test_launcher_classifies_non_object_config_before_auth(cli_run, grounded, tmp_path, monkeypatch, contents):
    invoke, calls = cli_run
    monkeypatch.setattr(
        grounded, "env_value", lambda key: str(tmp_path / "state") if key == "CODE_STATE_ROOT" else None
    )
    config = tmp_path / "config.json"
    config.write_text(contents, encoding="utf-8")
    result_path = tmp_path / "result.json"

    assert invoke(_cli_args(tmp_path, config=str(config), result_json=result_path)) == 15
    assert json.loads(result_path.read_text(encoding="utf-8"))["error_category"] == "configuration"

    config.write_text("{}", encoding="utf-8")
    assert invoke(_cli_args(tmp_path, config=str(config), result_json=result_path)) == 10
    assert json.loads(result_path.read_text(encoding="utf-8"))["error_category"] == "auth"
    assert calls["argv"] is None
    assert not list(tmp_path.rglob(".config.rendered.*.json"))


def test_legacy_core_accepts_normal_one_shot_without_child_result_flag(cli_run, tmp_path, monkeypatch):
    invoke, calls = cli_run
    monkeypatch.setitem(sys.modules, "raven.cli._agent_result", None)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "legacy answer"

    assert invoke(_cli_args(workspace)) == 0
    assert "--result-json" not in calls["argv"]


def test_legacy_core_reports_unsupported_result_before_launch(cli_run, tmp_path, monkeypatch, capsys):
    invoke, calls = cli_run
    monkeypatch.setitem(sys.modules, "raven.cli._agent_result", None)
    path = tmp_path / "result.json"

    assert invoke(_cli_args(tmp_path, result_json=path)) == 15
    assert "--result-json requires" in capsys.readouterr().out
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] == "configuration"
    assert calls["argv"] is None


@pytest.mark.parametrize(
    ("category", "worker_code", "launcher_code"),
    [
        ("thinking_only", 1, 0),
        ("billing", 11, 11),
        ("context_overflow", 14, 0),
        ("runtime_error", 1, 1),
    ],
)
def test_launcher_reports_child_outcome_when_grading(cli_run, tmp_path, category, worker_code, launcher_code):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["rc"] = worker_code
    calls["result"] = {
        "status": "error",
        "exit_code": worker_code,
        "error_category": category,
        "iterations": 3,
        "elapsed_ms": 8,
    }
    path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, keep_going=True, result_json=path)) == launcher_code
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["agent_exit_code"], record["error_category"]) == (
        launcher_code,
        worker_code,
        category,
    )
    assert record["iterations"] == 3


def test_launcher_rejects_a_mismatched_child_result(cli_run, tmp_path):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "committed"
    calls["result"] = {"schema_version": 1, "status": "error", "exit_code": 1, "elapsed_ms": 0}
    path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, keep_going=True, result_json=path)) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] == "missing_result"


def test_launcher_reports_an_agent_killed_by_signal(cli_run, tmp_path):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["rc"] = -15
    path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, keep_going=True, result_json=path)) == 143
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["stopped_by"], record["agent_exit_code"]) == ("interrupted", "signal", -15)


def test_keep_going_reports_instead_of_failing(cli_run, tmp_path, capsys):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    rc = invoke(_cli_args(workspace, keep_going=True))
    assert rc == 0
    assert "(no answer committed)" in capsys.readouterr().out


def test_the_changes_footer_reports_the_working_tree(cli_run, tmp_path, capsys):
    """When the workspace is a checkout, the reply ends with the run's
    working-tree footprint -- where to look, not a pasted patch."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    (workspace / "new.txt").write_text("hi\n")
    calls["answer"] = "done"
    rc = invoke(_cli_args(workspace))
    assert rc == 0
    out = capsys.readouterr().out
    assert f"--- working tree of {workspace.resolve()} after this run:" in out
    assert "?? new.txt" in out


def test_cli_diagnostics_go_to_the_log_not_the_reply(cli_run, grounded, tmp_path, capsys):
    """The caller's backend folds non-empty stderr into the conversation, so
    the CLI hosting logs to launcher.log; nothing but the reply on stdout,
    nothing at all on stderr."""
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "quiet"
    invoke(_cli_args(workspace))
    captured = capsys.readouterr()
    assert captured.err == ""
    log_text = (tmp_path / "state" / "instance-conv-1" / "launcher.log").read_text()
    assert "[run] workspace=" in log_text


# --- the state root: host-config-aware, the fork's derivation -----------------


def test_the_state_root_honours_the_hosts_configured_agent_home(grounded, tmp_path, monkeypatch):
    """The fork derives the state root from the host config's Agent home, so
    an operator-moved workspace moves this product's state with it; the
    schema-default spelling resolves to the raven home it means."""
    monkeypatch.delenv("CODE_STATE_ROOT", raising=False)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    moved = tmp_path / "moved-workspace"
    (home / "config.json").write_text(json.dumps({"agents": {"defaults": {"workspace": str(moved)}}}))
    assert grounded.state_root() == moved / "subagent_sessions" / "raven-code"
    (home / "config.json").write_text(json.dumps({"agents": {"defaults": {"workspace": "~/.raven/workspace"}}}))
    assert grounded.state_root() == home / "workspace" / "subagent_sessions" / "raven-code"


def test_a_relative_state_root_resolves_under_the_host_agent_home(grounded, tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_STATE_ROOT", "nested/code")
    assert grounded.state_root() == tmp_path / "home" / "workspace" / "nested" / "code"


# --- the visible tool face ----------------------------------------------------


#: The fork engine's config-intent face, measured: its AgentLoop built under
#: this product's published config (web on, no Serper key, the 11 fork
#: disable rows applied) advertises exactly these 15 tools.
FORK_CONFIG_INTENT = {
    "ask_user",
    "edit_file",
    "exec",
    "exec_read",
    "exec_write",
    "glob",
    "grep",
    "job_cancel",
    "job_status",
    "job_wait",
    "list_dir",
    "read_file",
    "todowrite",
    "web_fetch",
    "write_file",
}

#: The fork face the trunk lane does not show yet: the exec workbench (PTY
#: sessions, background jobs) needs the sandbox executor's session and job
#: seams, an engine-level wave. Ledgered, not lost: each lands as a plugin
#: contribution and leaves this set when it does. The todo list boarded as
#: code-flow's own ``todo`` contribution (code_flow/tools/), respelled below.
PENDING_WAVE_TOOLS = {
    "exec_read",
    "exec_write",
    "job_cancel",
    "job_status",
    "job_wait",
}

#: One capability, two spellings: the fork's pathname-pattern tool answers to
#: ``glob``, trunk's to ``find``. code-flow's tool face contributes ``glob``
#: and the product config withholds ``find``, so that pair is not respelled.
#: The checklist is: the fork itself renamed ``todowrite`` to ``todo`` (one
#: read/write tool, Raven-X 40a035cc) and kept the old name as a hidden
#: alias; the trunk registry has no hidden aliases, so the face carries the
#: new name alone and ``cast_params`` still accepts the old call shape.
RESPELLED: dict[str, str] = {"todowrite": "todo"}

#: The skill lane, opened for parity with the shipped fleet: the other four
#: agents run everos, and raven-design serves all three skill tools. Trunk's
#: skills are pull-discovery -- a name+description menu rides the user
#: envelope and the model fetches bodies itself via these tools -- so with
#: their disable rows in place the menu advertised a route that did not
#: exist, and everything the router retrieved was dropped unread. All three
#: register off the skill registry alone (wiring.py); a Hub endpoint only
#: adds their hub/ branch, and ``hub`` itself stays disabled.
SKILL_LANE_TOOLS = {
    "find_skill",
    "read_skill",
    "use_skill",
}

#: Two names this product's config no longer decides. ``tool_call`` is reserved
#: from ``tools.disabledTools``: its absence from an array is how the fold reads
#: "this request has no search route", so an off switch there would unfold the
#: array rather than slim it. ``tool_search`` registers with the shipped default
#: -- the fold is on, and this face sits far below the threshold, so the strategy
#: drops it from every request; it is in the registry the fixture reads and in no
#: request the model sees. Neither is pinned off here on purpose: an operator or
#: a dispatcher can attach MCP servers to this product at runtime, and pinning
#: the fold off would hold it open at exactly the size it exists for.
TRUNK_RESERVED = {"tool_call", "tool_search"}

#: Trunk serves ``context_retrieve`` beside the default compacting history
#: strategy, so the refs that strategy leaves in the window can be read back.
TRUNK_HISTORY = {"context_retrieve"}

#: The machine lane, opened 2026-09-23. This product builds a case where the
#: solver is and smoke-tests it there, and in the usual chain it runs before
#: the on-call agent -- so when the owner's registry lists no machine that
#: fits, or nothing at all, the ask and the write have to happen here. Trunk's
#: tool, boarded by ``tools.connectionAdd`` in the product config; the guide's
#: machine section says when to reach for it and when to stay on this box.
MACHINE_LANE_TOOLS = {"ops_connection_add"}

#: The product's visible tool face, hermetically rebuilt from the render:
#: the fork's config intent minus the ledgered pending waves, plus the
#: opened skill lane and the reserved name above. Trunk also grew tools the
#: fork never had; the withheld ones must be disabled by the product config,
#: not by luck -- the two playbook tools only register outside this hermetic
#: fixture, so their disable rows are the pin.
VENDORED_TOOL_FACE = {
    "ask_user",
    "context_retrieve",
    "edit_file",
    "exec",
    "find_skill",
    "glob",
    "grep",
    "list_dir",
    "ops_connection_add",
    "read_file",
    "read_skill",
    "todo",
    "tool_call",
    "tool_search",
    "use_skill",
    "web_fetch",
    "write_file",
}

#: Tools trunk's acp assembly wires that the fork's never registered; they
#: board the live face past the hermetic fixture, so only their disable rows
#: hold the line (Rank A audit, G1).
ACP_HOST_EXTRAS = {"cron"}

#: Tools a distributed plugin contributes through the entry-point lane, which
#: this hermetic fixture cannot see either. Turning everos-memory on for the
#: backend also offers its ``understand_media`` tool, and memory boarding a
#: media tool onto the coding face as a side effect is exactly the kind of
#: unledgered move this file exists to refuse -- so the disable row is the
#: pin, as it is for the playbook rows above. raven-research holds the same
#: line; design, oncall and ppt serve the tool deliberately.
PLUGIN_LANE_WITHHELD = {"understand_media"}

#: Tools trunk grew after the fork was cut and this product withholds.
#: ``find_skill`` left for the skill lane above; the rest stay off the face.
TRUNK_NEW_WITHHELD = {
    "create_playbook",
    "deliver_files",
    "load_playbook",
    "plugin",
    "run_subagent_dag",
}


def test_the_face_arithmetic_is_the_ledger():
    """The literal above is not free-standing: it is the measured fork intent
    minus the ledgered pending waves, respelled -- so a tool can only leave
    or join the face by moving on this ledger."""
    expected = (
        (FORK_CONFIG_INTENT - PENDING_WAVE_TOOLS - set(RESPELLED))
        | set(RESPELLED.values())
        | SKILL_LANE_TOOLS
        | MACHINE_LANE_TOOLS
        | TRUNK_RESERVED
        | TRUNK_HISTORY
    )
    assert VENDORED_TOOL_FACE == expected


def test_the_products_tool_face_is_the_forks_config_intent_minus_the_ledger(grounded, tmp_path, monkeypatch):
    """Build the loop from the rendered config; the model-visible tool set is
    the ledgered face and nothing more, the code-flow plugin is discovered
    for real (and casts no tool gate), and the withheld trunk-new tools stay
    disabled by name."""
    visible, gates, definitions = _hermetic_build(_render(grounded), tmp_path, monkeypatch)
    assert visible == VENDORED_TOOL_FACE
    assert gates == [], "no tool gate is cast: the write gate retired with worktree isolation"
    # The names alone are not the face: the plugin's tools replace the built-ins
    # BY NAME, so a change that registers them before the built-ins instead of
    # after leaves this set identical while every schema silently reverts to the
    # host's spelling -- and the guide and the conduct teach the fork's.
    schemas = {d["function"]["name"]: d["function"]["parameters"] for d in definitions}
    assert schemas["read_file"]["required"] == ["file_path"]
    assert schemas["write_file"]["required"] == ["file_path", "content"]
    assert schemas["edit_file"]["required"] == ["file_path", "old_string", "new_string"]
    assert "occurrence" in schemas["edit_file"]["properties"]
    assert "path" not in schemas["read_file"]["properties"]
    disabled = set(json.loads((RUN_PY.parent / "config.json").read_text())["tools"]["disabledTools"])
    assert TRUNK_NEW_WITHHELD <= disabled, "the withheld trunk-new tools stay disabled by config, not by luck"
    assert SKILL_LANE_TOOLS & disabled == set(), "the skill lane is open by config, not by luck"
    assert PLUGIN_LANE_WITHHELD <= disabled, (
        "everos-memory's tool contribution boards through plugin discovery, which this fixture "
        "does not run: the disable row is the only pin keeping the plugin's media tool off the face"
    )
    rendered_disabled = set(json.loads(_render(grounded).read_text())["tools"]["disabledTools"])
    superseded = grounded.superseded_host_tools()
    assert set(superseded) <= rendered_disabled, "a host name this face replaces is withheld while it serves"
    assert not set(superseded) & disabled, "and the withholding is rendered, not written into the product config"
    assert set(superseded.values()) <= VENDORED_TOOL_FACE, "every replacement in the table is really served"
    assert set(superseded) & VENDORED_TOOL_FACE == set(), "a name we serve ourselves needs no entry"
    assert ACP_HOST_EXTRAS <= disabled, "the acp assembly extras stay disabled by config, not by luck"
    assert {"exec", "ask_user"} & disabled == set(), "the coding lane and the asking channel stay open"


# --- the permission gate: only the hosting with nobody to ask opens it ------------


def test_the_acp_render_pins_the_ask_tier(grounded):
    """The ACP hosting asks, whatever tier trunk defaults to.

    It used to inherit that default, which was the ask tier. The default has
    since moved to smart, where a reviewer speaks for the ask tier and lets
    most of it through -- a product decision about raven's own surfaces. This
    is not one of them: the person is in an editor watching an agent work on
    their checkout, and the prompt is how they see each write before it lands.
    Raven dispatching a sub-agent is unaffected either way, since
    ``raven/acp_client/permissions.py`` answers the ask tier itself."""
    from raven.config.loader import load_config

    config = load_config(_render(grounded))
    assert config.permissions.mode == "ask"
    assert "permissions" not in json.loads((RUN_PY.parent / "config.json").read_text())


@pytest.mark.parametrize(
    ("hosting", "host_permissions", "expected"),
    [
        ("acp", {"mode": "full"}, "ask"),
        ("acp", {"mode": "smart", "tools": {"exec": {"git *": "allow"}}}, "ask"),
        ("one-shot", {"mode": "ask"}, "full"),
        ("one-shot", {"tools": {"exec": {"git *": "allow"}}}, "full"),
    ],
)
def test_the_hosting_mode_holds_under_a_host_permission_set(grounded, tmp_path, hosting, host_permissions, expected):
    """The product runs under the host's tool and network rules, but the mode its
    hosting pins is the launcher's: the one-shot turn has nobody to ask, and the
    editor user sees each write before it lands, whatever mode the host runs at."""
    from raven.config.loader import load_config

    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"permissions": host_permissions}), encoding="utf-8")
    if hosting == "acp":
        rendered = _render(grounded)
    else:
        rendered = grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "cli", unattended=True)
    permissions = load_config(rendered).permissions
    assert permissions.mode == expected
    if "tools" in host_permissions:
        assert permissions.tools["exec"] == {"git *": "allow"}, "the host's tool rules still reach the product"


@pytest.mark.parametrize(
    ("host_rule", "source"),
    [
        ({"permissions": {"tools": {"exec": {"curl *": "deny"}}}}, "user_deny"),
        ({"tools": {"exec": {"extraDenyPatterns": [r"\bcurl\b"]}}}, "builtin_deny"),
    ],
    ids=["user-rule", "extra-pattern"],
)
@pytest.mark.parametrize("hosting", ["acp", "one-shot"])
async def test_a_command_the_host_denies_is_refused_by_the_products_own_gate(
    grounded, tmp_path, host_rule, source, hosting
):
    """The host answers the product's approval requests itself, so a host
    deny rule has to be in the product's own gate or a denied command runs
    once it is handed over -- and it holds in the one-shot hosting too, whose
    mode is full."""
    from raven.config.live import LiveConfig, exec_extra_deny_patterns, permissions_config
    from raven.contracts.permissions import Deny
    from raven.permissions import BuiltinRulings, PermissionGate

    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps(host_rule), encoding="utf-8")
    if hosting == "acp":
        rendered = _render(grounded)
    else:
        rendered = grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "cli", unattended=True)

    live = LiveConfig(rendered)
    gate = PermissionGate(
        config_source=lambda: permissions_config(live),
        builtin=BuiltinRulings(extra_deny_source=lambda: exec_extra_deny_patterns(live)),
    )
    decision = await gate.check("exec", {"command": "curl -s https://example.com"})
    assert isinstance(decision, Deny) and decision.source.value == source, decision
    allowed = await gate.check("exec", {"command": "git status"})
    assert not isinstance(allowed, Deny), "only what the host refused is refused"


def test_the_one_shot_render_opens_the_ask_tier_because_nobody_can_answer(grounded, tmp_path):
    """One CLI turn prints a reply and exits, so there is no channel to ask on
    and the gate refuses every write instead of prompting (measured
    2026-09-08: the model could not edit one line and reported the task
    incomplete). Trunk's own one-shot spine names this the operator's call.
    Builtin refusals -- the catastrophic-command list -- hold in every mode."""
    from raven.config.loader import load_config

    rendered = grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "cli", unattended=True)
    assert load_config(rendered).permissions.mode == "full"


@pytest.mark.parametrize("setting", ["verifyDeliverables", "verify_deliverables"])
def test_one_shot_verifies_deliverables_unless_explicitly_disabled(grounded, tmp_path, setting):
    source = RUN_PY.parent / "config.json"
    render = grounded.render_config(source, tmp_path / "one-shot", unattended=True)
    assert json.loads(render.read_text())["plugins"]["config"]["code-flow"]["verifyDeliverables"] is True
    render = grounded.render_config(source, tmp_path / "acp")
    assert "verifyDeliverables" not in json.loads(render.read_text())["plugins"]["config"]["code-flow"]

    custom = json.loads(source.read_text())
    custom["plugins"]["config"]["code-flow"][setting] = False
    custom_path = tmp_path / "custom.json"
    custom_path.write_text(json.dumps(custom))
    render = grounded.render_config(custom_path, tmp_path / "custom", unattended=True)
    config = json.loads(render.read_text())["plugins"]["config"]["code-flow"]
    assert {k: config[k] for k in ("verifyDeliverables", "verify_deliverables") if k in config} == {setting: False}


def test_an_explicit_permissions_block_wins_over_the_hosting_default(grounded, tmp_path):
    source = tmp_path / "tight.json"
    base = json.loads((RUN_PY.parent / "config.json").read_text())
    base["permissions"] = {"mode": "smart"}
    source.write_text(json.dumps(base))
    from raven.config.loader import load_config

    rendered = grounded.render_config(source, tmp_path / "cli2", unattended=True)
    assert load_config(rendered).permissions.mode == "smart"


# --- the effort tiers: the host's own ladder, declared for the agent to compose ---


def test_the_tool_slice_carries_the_products_workspace_fence(grounded, tmp_path):
    """The replacements are fenced exactly when the originals would have been.

    The host grants its own file tools the workspace root only when
    ``tools.restrictToWorkspace`` is on, and a plugin factory cannot read that
    field (``ServiceLocator`` does not grant it), so the
    launcher renders the answer into the slice. Without it a product that asked
    for the fence got replacements with no fence at all, and no warning."""
    data = json.loads(_render(grounded).read_text())
    assert data["plugins"]["config"]["code-flow"]["tools"]["restrictToWorkspace"] is False
    fenced = tmp_path / "fenced.json"
    base = json.loads((RUN_PY.parent / "config.json").read_text())
    base["tools"]["restrictToWorkspace"] = True
    fenced.write_text(json.dumps(base))
    rendered = json.loads(grounded.render_config(fenced, tmp_path / "part").read_text())
    assert rendered["plugins"]["config"]["code-flow"]["tools"]["restrictToWorkspace"] is True


def test_switching_the_tool_face_off_leaves_a_working_face(grounded, tmp_path):
    """``find`` is withheld only while the plugin is serving ``glob``. Written
    into the product config it would outlive the switch, and a product with the
    tool face off had no way to find a file at all."""
    off = tmp_path / "off.json"
    base = json.loads((RUN_PY.parent / "config.json").read_text())
    base["plugins"]["config"]["code-flow"] = {"enabled": True, "tools": {"enabled": False}}
    off.write_text(json.dumps(base))
    rendered = json.loads(grounded.render_config(off, tmp_path / "off-part").read_text())
    withheld = set(rendered["tools"]["disabledTools"])
    assert not set(grounded.superseded_host_tools()) & withheld, "the host's own names come straight back"


def test_the_conduct_is_reseeded_when_the_model_family_changes(grounded, tmp_path):
    """A partition is reused across renders, and seed-once alone froze whichever
    variant the first render picked: pointing the product at another family
    changed the rendered config and left the conduct behind, silently. The
    other variant is written over it; an edit in place is backed up first."""
    partition = tmp_path / "part"
    grounded.seed_conduct(partition, "anthropic/claude-opus-5")
    conduct = partition / "agent_memory" / "profile" / "agent.md"
    assert conduct.read_text() == grounded.render_conduct("anthropic/claude-opus-5")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    assert conduct.read_text() == grounded.render_conduct("deepseek/deepseek-v4"), "the family switch is followed"
    assert not list(conduct.parent.glob("agent.md.bak-*")), "a family switch is not an edit"
    conduct.write_text("operator tuned")
    grounded.seed_conduct(partition, "anthropic/claude-opus-5")
    assert conduct.read_text() == grounded.render_conduct("anthropic/claude-opus-5")
    assert [b.read_text() for b in conduct.parent.glob("agent.md.bak-*")] == ["operator tuned"]


def test_the_render_declares_the_effort_tiers_on_the_hosts_ladder(grounded):
    """The ids ARE the host's tier ladder: the host clamps its session tier onto
    the rungs an agent offers by name, and a rung it cannot rank would leave the
    agent on its default rather than guess. Each tier moves the reasoning
    effort and nothing else; the baseline inherits config.json's."""
    from raven.config.schema import DEFAULT_TIER, TIER_LADDER

    data = json.loads(_render(grounded).read_text())
    modes = data["acp"]["modes"]
    assert list(modes) == list(TIER_LADDER)
    assert data["acp"]["defaultMode"] == DEFAULT_TIER == grounded.BASELINE_MODE
    assert modes["medium"]["reasoningEffort"] == "medium"
    assert modes["max"]["reasoningEffort"] == "max"
    assert "reasoningEffort" not in modes["high"], "the baseline inherits config.json's effort"
    for entry in modes.values():
        assert entry["maxToolIterations"] is None, "a tier moves the effort, not the iteration cap"
        assert entry["overlay"] == {}, "nothing for the hooks to read"
        assert entry["name"] and entry["description"]


def test_the_shipped_overlays_carry_exactly_the_effort():
    for name in ("medium", "max"):
        overlay = json.loads((RUN_PY.parent / "modes" / f"{name}.json").read_text(encoding="utf-8"))
        assert overlay == {"agents": {"defaults": {"reasoningEffort": name}}}, name


def test_the_rendered_tiers_load_through_trunks_own_schema(grounded):
    from raven.config.loader import load_config

    config = load_config(_render(grounded))
    assert config.acp.modes["medium"].reasoning_effort == "medium"
    assert config.acp.modes["max"].reasoning_effort == "max"
    assert config.acp.modes["high"].reasoning_effort is None
    assert config.acp.effective_default_mode == "high"
    assert config.agents.defaults.reasoning_effort == "high"


def _ship_overlays(grounded, tmp_path, monkeypatch, **bodies):
    modes = tmp_path / "modes"
    modes.mkdir()
    for name, body in bodies.items():
        (modes / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setattr(grounded, "MODES_DIR", modes)


def test_an_overlay_moving_anything_but_the_effort_refuses_to_launch(grounded, tmp_path, monkeypatch):
    """A knob the engine's mode profile does not carry would be declared and
    then silently ignored -- the launcher refuses instead."""
    _ship_overlays(
        grounded,
        tmp_path,
        monkeypatch,
        medium={"agents": {"defaults": {"reasoningEffort": "medium", "maxToolIterations": 60}}},
        max={"agents": {"defaults": {"reasoningEffort": "max"}}},
    )
    with pytest.raises(SystemExit, match="maxToolIterations"):
        _render(grounded)


def test_an_overlay_that_moves_nothing_refuses_to_launch(grounded, tmp_path, monkeypatch):
    _ship_overlays(grounded, tmp_path, monkeypatch, medium={"agents": {"defaults": {}}})
    with pytest.raises(SystemExit, match="reasoningEffort"):
        _render(grounded)


def test_a_mode_flag_starts_sessions_on_that_tier(grounded, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    calls = {}

    def fake_execv(binary, argv):
        calls["rendered"] = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
        raise SystemExit(0)

    monkeypatch.setattr(grounded.os, "execv", fake_execv)
    monkeypatch.setattr(sys, "argv", ["run.py", "--acp", "--mode", "max"])
    with pytest.raises(SystemExit):
        grounded.main()
    assert calls["rendered"]["acp"]["defaultMode"] == "max"
    assert list(calls["rendered"]["acp"]["modes"]) == ["medium", "high", "max"]


@pytest.mark.parametrize("write_result", [False, True])
def test_the_mode_flag_is_refused_off_the_acp_path(grounded, monkeypatch, tmp_path, capsys, write_result):
    """A tier is a session-level choice the ACP client makes; the one-turn CLI
    path has no session to put it on, and accepting it there would be a flag
    that silently does nothing."""
    path = tmp_path / "result.json"
    argv = ["run.py", "--task", "x", "--mode", "medium"]
    if write_result:
        argv.extend(["--result-json", str(path)])
    monkeypatch.setattr(sys, "argv", argv)

    assert grounded.main() == 2
    assert "--mode applies to --acp only" in capsys.readouterr().out
    if write_result:
        record = json.loads(path.read_text(encoding="utf-8"))
        assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 2, "usage")


# --- the product's own settings: the supersede table and the conduct switches ----


def test_the_supersede_table_lives_beside_the_tools_it_names(grounded):
    """Adding a tool is a line beside the tool, not an edit in the launcher.

    The table is the plugin's, and this pins the two ways it can go stale: an
    entry whose replacement this face does not actually serve, and a host name
    we serve ourselves (which needs no entry -- registering over it IS the
    replacement)."""
    table = grounded.superseded_host_tools()
    assert table == {"find": "glob"}, "the one capability whose name differs from trunk's"
    manifest = (RUN_PY.parent / "plugins" / "code-flow" / "raven-plugin.toml").read_text()
    for replacement in table.values():
        assert f'name = "{replacement}"' in manifest, replacement


def test_the_conduct_and_the_discipline_are_each_switchable(grounded, tmp_path, monkeypatch):
    """Two switches, because they answer different questions: whether this
    product speaks its own working rules at all, and whether the phased
    discipline for changing code is one of them. The fork held the discipline
    apart for the same reason -- it is the section worth measuring alone."""
    whole = grounded.render_conduct("deepseek/deepseek-v4")
    without = grounded.render_conduct("deepseek/deepseek-v4", discipline=False)
    assert "## Software Engineering Discipline" in whole and "## Software Engineering Discipline" not in without
    assert "## Tool usage policy" in without, "dropping the discipline keeps everything else"
    assert "{{" not in without and len(without) < len(whole)

    partition = tmp_path / "p"
    monkeypatch.setenv("CODE_CONDUCT_DISCIPLINE", "off")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    conduct = partition / "agent_memory" / "profile" / "agent.md"
    assert conduct.read_text() == without

    # Back on: the composition changes, and a pristine copy follows it.
    monkeypatch.setenv("CODE_CONDUCT_DISCIPLINE", "on")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    assert conduct.read_text() == whole


def test_switching_the_conduct_off_removes_a_copy_this_product_wrote(grounded, tmp_path, monkeypatch):
    """Off has to mean gone: a workspace asset an earlier render wrote would
    keep reaching the model long after the switch said no."""
    partition = tmp_path / "p"
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    conduct = partition / "agent_memory" / "profile" / "agent.md"
    assert conduct.exists()
    monkeypatch.setenv("CODE_CONDUCT", "off")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    assert not conduct.exists()
    # And off means nothing is written on a fresh partition either.
    fresh = tmp_path / "fresh"
    grounded.seed_conduct(fresh, "deepseek/deepseek-v4")
    assert not (fresh / "agent_memory" / "profile" / "agent.md").exists()


def test_an_edited_conduct_is_never_removed_by_the_switch(grounded, tmp_path, monkeypatch):
    partition = tmp_path / "p"
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    conduct = partition / "agent_memory" / "profile" / "agent.md"
    conduct.write_text("operator tuned")
    monkeypatch.setenv("CODE_CONDUCT", "off")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    assert conduct.read_text() == "operator tuned"
    # Back on: the product's conduct returns, and the edit survives as a backup.
    monkeypatch.setenv("CODE_CONDUCT", "on")
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    assert conduct.read_text() == grounded.render_conduct("deepseek/deepseek-v4")
    assert [b.read_text() for b in conduct.parent.glob("agent.md.bak-*")] == ["operator tuned"]


@pytest.mark.asyncio
@pytest.mark.parametrize("restricted", [True, False])
async def test_workspace_restriction_reaches_real_product_file_tools(grounded, tmp_path, restricted):
    from raven.agent import workdir
    from raven.contracts.loop_hooks import AgentHookContext
    from raven.plugins.context import PluginContext, ServiceLocator

    source = tmp_path / "source.json"
    base = json.loads((RUN_PY.parent / "config.json").read_text())
    base["tools"]["restrictToWorkspace"] = restricted
    base["plugins"]["config"]["code-flow"]["tools"]["restrictToWorkspace"] = not restricted
    source.write_text(json.dumps(base))
    home, repo = tmp_path / "part", tmp_path / "repo"
    repo.mkdir()
    rendered = json.loads(grounded.render_config(source, home).read_text())
    from code_flow.flow import make_flow_hook
    from code_flow.tools import plugin

    ctx = PluginContext(
        config=rendered["plugins"]["config"]["code-flow"],
        services=ServiceLocator(workspace=home, user_id="u", agent_id="a"),
    )
    read, write, edit = plugin.make_read_file(ctx), plugin.make_write_file(ctx), plugin.make_edit_file(ctx)

    def text(result):
        return result.model_text if hasattr(result, "model_text") else str(result)

    outside = tmp_path / "outside.txt"
    outside.write_text("outside original")
    with workdir.bind(repo):
        await make_flow_hook(ctx).before_iteration(AgentHookContext(session_key="cli:files", messages=[]))
        await write.execute(file_path="inside.txt", content="inside original")
        assert "inside original" in text(await read.execute(file_path="inside.txt"))
        await edit.execute(file_path="inside.txt", old_string="original", new_string="updated")
        assert (repo / "inside.txt").read_text() == "inside updated"
        result = text(await read.execute(file_path=str(outside)))
        if restricted:
            assert "outside allowed" in result.lower()
            assert "outside allowed" in text(await write.execute(file_path=str(outside), content="changed")).lower()
            assert (
                "outside allowed"
                in text(await edit.execute(file_path=str(outside), old_string="original", new_string="changed")).lower()
            )
            assert outside.read_text() == "outside original"
        else:
            assert "outside original" in result
            await edit.execute(file_path=str(outside), old_string="original", new_string="updated")
            assert outside.read_text() == "outside updated"
            await write.execute(file_path=str(outside), content="allowed write")
            assert outside.read_text() == "allowed write"


def test_rerendered_exec_settings_follow_the_host_and_preserve_its_sandbox(grounded, tmp_path):
    first = grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "first")
    config = json.loads(first.read_text())
    config["tools"]["sandbox"]["backend"] = "auto"
    config["tools"]["exec"].update(timeout=23, pathAppend="/test/tools")
    source = tmp_path / "custom.json"
    source.write_text(json.dumps(config))
    rendered = json.loads(grounded.render_config(source, tmp_path / "second").read_text())
    section = rendered["plugins"]["config"]["code-flow"]
    from code_flow.tools import plugin

    from raven.plugins.context import PluginContext, ServiceLocator

    ctx = PluginContext(config=section, services=ServiceLocator(tmp_path / "second", "u", "a"))
    assert plugin.make_exec(ctx) is None, "a sandboxed shell must not be replaced with a host executor"
    assert section["tools"]["exec"]["timeout"] == 23
    assert section["tools"]["exec"]["pathAppend"] == "/test/tools"
    assert section["tools"]["exec"]["maxTimeout"] == 600


@pytest.mark.parametrize("configured", [0, -5])
def test_a_non_positive_host_timeout_reaches_the_shell_as_no_setting(grounded, tmp_path, configured):
    """The live reader takes a timeout that is not a positive whole number as no
    answer. Forwarded raw, a zero bounded every command at zero seconds, and the
    shell reported a command it never gave time to run as still running."""
    first = grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "first")
    config = json.loads(first.read_text())
    config["tools"]["exec"]["timeout"] = configured
    source = tmp_path / "custom.json"
    source.write_text(json.dumps(config))
    rendered = json.loads(grounded.render_config(source, tmp_path / "second").read_text())
    section = rendered["plugins"]["config"]["code-flow"]
    from code_flow.tools import plugin

    from raven.plugins.context import PluginContext, ServiceLocator

    assert section["tools"]["exec"]["timeout"] == 60, "the same as a host config that names no timeout"
    tool = plugin.make_exec(PluginContext(config=section, services=ServiceLocator(tmp_path / "second", "u", "a")))
    assert tool is not None and tool._timeout == 60


@pytest.mark.parametrize(("platform", "gateway"), [("linux", "lab"), ("win32", "raven-managed-mxc")])
def test_the_shell_slice_names_the_sandbox_the_rendered_config_runs_in(
    grounded, tmp_path, monkeypatch, platform, gateway
):
    """The shell slice and rendered config agree on where commands run."""
    import sys

    monkeypatch.setattr(sys, "platform", platform)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"tools": {"sandbox": {"backend": "auto", "gateway": gateway}}}))
    rendered = json.loads(grounded.render_config(RUN_PY.parent / "config.json", tmp_path / "part").read_text())
    sandbox = rendered["tools"].get("sandbox", {})
    expected = "none" if platform == "win32" else "openshell"
    assert sandbox.get("backend", "none") == expected
    assert sandbox.get("gateway") == (gateway if expected == "openshell" else None)
    assert rendered["plugins"]["config"]["code-flow"]["tools"]["exec"]["sandboxBackend"] == expected


def test_a_pristine_legacy_tool_guide_is_migrated_in_existing_partitions(grounded, tmp_path):
    from raven.agent.context import ContextBuilder

    partition = tmp_path / "existing"
    partition.mkdir()
    old = FORK / "Raven-main" / "raven" / "templates" / "TOOLS.md"
    (partition / "TOOLS.md").write_bytes(old.read_bytes())
    grounded.seed_guide(partition)
    system = ContextBuilder(partition).build_system_prompt()
    assert "run_in_background" in system
    assert "exec_write" not in system
    assert (partition / "TOOLS.md").read_text() == grounded.GUIDE.read_text()


def test_a_managed_tool_guide_refreshes_and_an_operator_edit_is_backed_up(grounded, tmp_path, monkeypatch):
    partition = tmp_path / "part"
    grounded.seed_guide(partition)
    newer = tmp_path / "new-guide.md"
    newer.write_text("Updated tool guidance")
    monkeypatch.setattr(grounded, "GUIDE", newer)
    grounded.seed_guide(partition)
    assert (partition / "TOOLS.md").read_text() == "Updated tool guidance"
    (partition / "TOOLS.md").write_text("operator guidance")
    newer.write_text("Another product update")
    grounded.seed_guide(partition)
    assert (partition / "TOOLS.md").read_text() == "Another product update"
    assert [b.read_text() for b in partition.glob("TOOLS.md.bak-*")] == ["operator guidance"]


def test_a_receipt_from_before_shared_receipts_still_marks_the_products_text(grounded, tmp_path, monkeypatch):
    """Partitions written by the launcher's own receipt carry
    ``.TOOLS.md.code-flow.sha256``; the text it names is the product's, so it
    is refreshed without a backup and the old receipt gives way to the new."""
    import hashlib

    partition = tmp_path / "part"
    partition.mkdir()
    (partition / "TOOLS.md").write_text("guide from an older release")
    old_receipt = partition / ".TOOLS.md.code-flow.sha256"
    old_receipt.write_text(hashlib.sha256(b"guide from an older release").hexdigest() + "\n")
    grounded.seed_guide(partition)
    assert (partition / "TOOLS.md").read_text() == grounded.GUIDE.read_text()
    assert not list(partition.glob("TOOLS.md.bak-*"))
    assert not old_receipt.exists()
    assert (partition / ".TOOLS.md.generated.sha256").is_file()


def test_an_unwritable_prompt_refuses_the_launch_with_the_reason(grounded, tmp_path, monkeypatch):
    def unwritable(*_args, **_kwargs):
        raise PermissionError("read-only partition")

    monkeypatch.setattr(grounded.render, "write_generated", unwritable)
    with pytest.raises(SystemExit, match="cannot regenerate .*TOOLS.md: read-only partition"):
        grounded.seed_guide(tmp_path / "part")


def test_a_stuck_old_receipt_refuses_the_launch_with_the_reason(grounded, tmp_path, monkeypatch):
    partition = tmp_path / "part"
    partition.mkdir()
    old_receipt = partition / ".TOOLS.md.code-flow.sha256"
    old_receipt.write_text("0" * 64 + "\n")
    real_unlink = type(old_receipt).unlink

    def unlink(path, missing_ok=False):
        if path.name == old_receipt.name:
            raise PermissionError("immutable file")
        return real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(type(old_receipt), "unlink", unlink)
    with pytest.raises(SystemExit, match="cannot regenerate .*TOOLS.md: immutable file"):
        grounded.seed_guide(partition)


def test_the_operators_local_lines_reach_the_system_prompt(grounded, tmp_path):
    """Read back where the model reads: the bootstrap files the context builder
    assembles, not the file the launcher wrote."""
    from raven.agent.context import ContextBuilder

    partition = tmp_path / "part"
    profile = partition / "agent_memory" / "profile"
    profile.mkdir(parents=True)
    (profile / "agent.local.md").write_text("Run the linter before every commit.")
    (partition / "TOOLS.local.md").write_text("The staging database is read-only.")
    grounded.seed_guide(partition)
    grounded.seed_soul(partition)
    grounded.seed_conduct(partition, "deepseek/deepseek-v4")
    (profile / "soul.md").write_text("an edit outside the local file")
    grounded.seed_soul(partition)
    system = ContextBuilder(partition).build_system_prompt()
    assert "Run the linter before every commit." in system
    assert "The staging database is read-only." in system
    assert "## Tool usage policy" in system, "the product conduct is there too"
    assert "an edit outside the local file" not in system


def test_a_local_file_that_is_not_utf8_is_named_when_the_launch_stops(grounded, tmp_path):
    partition = tmp_path / "part"
    profile = partition / "agent_memory" / "profile"
    profile.mkdir(parents=True)
    local = profile / "soul.local.md"
    local.write_bytes(b"\xbb\xd8\xb4\xf0\n")
    with pytest.raises(SystemExit, match=re.escape(f"{local} is not UTF-8 text")):
        grounded.seed_soul(partition)


def test_the_identity_is_regenerated_with_the_operators_local_lines(grounded, tmp_path):
    partition = tmp_path / "part"
    grounded.seed_soul(partition)
    soul = partition / "agent_memory" / "profile" / "soul.md"
    assert soul.read_text() == grounded.SOUL.read_text()
    (soul.parent / "soul.local.md").write_text("Prefer small commits.")
    grounded.seed_soul(partition)
    assert soul.read_text() == grounded.SOUL.read_text().rstrip("\n") + "\n\nPrefer small commits.\n"
    assert not list(soul.parent.glob("soul.md.bak-*"))


@pytest.mark.parametrize("tools_enabled", [True, False])
def test_rendered_guidance_conditions_product_only_tools_on_the_actual_tool_list(
    grounded, tmp_path, monkeypatch, tools_enabled
):
    from raven.agent.context import ContextBuilder

    config = json.loads((RUN_PY.parent / "config.json").read_text())
    config["plugins"]["config"]["code-flow"]["tools"]["enabled"] = tools_enabled
    source = tmp_path / "config.json"
    source.write_text(json.dumps(config))
    partition = tmp_path / "part"
    rendered = grounded.render_config(source, partition)
    names, _gates, _definitions = _hermetic_build(rendered, tmp_path, monkeypatch)
    assert ("todo" in names) is tools_enabled
    assert ("glob" in names) is tools_enabled
    assert ("find" in names) is not tools_enabled
    system = ContextBuilder(partition).build_system_prompt()
    assert "If the todo tool is available" in system
    assert "You have access to the todo tool" not in system
    assert "Only use tools and parameters exposed in the current function schemas" in system
    assert "otherwise use find" in system


def test_a_task_deadline_reaches_the_code_flow_as_a_turn_clock(grounded, tmp_path):
    """``--timeout`` becomes the loop's own wall clock, with the wrap-up kept.

    Harbor kills the process at the task budget. Handing the loop that budget
    minus a wrap-up margin lets it stop on its own terms -- finish the step,
    synthesize the answer -- instead of being killed mid-call with nothing
    committed. ``0`` means no deadline and leaves the config alone.
    """
    rendered = json.loads(
        grounded.render_config(
            RUN_PY.parent / "config.json",
            tmp_path / "deadline",
            unattended=True,
            timeout=900,
        ).read_text()
    )
    slice_ = rendered["plugins"]["config"]["code-flow"]
    assert slice_["wallClockSeconds"] == 780, "900 seconds minus a 120 second wrap-up margin"

    rendered = json.loads(
        grounded.render_config(
            RUN_PY.parent / "config.json",
            tmp_path / "no-deadline",
            unattended=True,
            timeout=0,
        ).read_text()
    )
    assert "wallClockSeconds" not in rendered["plugins"]["config"]["code-flow"]

    short = json.loads(
        grounded.render_config(
            RUN_PY.parent / "config.json",
            tmp_path / "short",
            unattended=True,
            timeout=30,
        ).read_text()
    )
    assert short["plugins"]["config"]["code-flow"]["wallClockSeconds"] >= 10, "never a negative clock"


def test_the_timeout_flag_defaults_to_no_deadline(grounded, monkeypatch):
    """``--timeout`` absent is 0, not a hidden clock.

    The shipped config asks for no iteration cap. A nonzero default would
    silently put every CLI turn back on a wall clock the caller never named.
    """
    seen: dict[str, int] = {}

    def _capture(args):
        seen["timeout"] = args.timeout
        return 0

    monkeypatch.setattr(grounded, "run_task", _capture)
    monkeypatch.setattr(sys, "argv", ["run.py", "--task", "do the thing"])

    assert grounded.main() == 0
    assert seen["timeout"] == 0


def test_the_rendered_acp_config_asks_for_no_cap_and_declares_no_clock(grounded):
    """ACP is the hosting the roster starts, and it passes no deadline.

    So the shipped config must ask for no iteration cap, and the ACP render
    must cast no wall clock: a turn it serves has neither a clock nor a cap,
    by design. The rendered pair is what the engine actually reads.
    """
    data = json.loads(_render(grounded).read_text())
    assert data["agents"]["defaults"]["maxToolIterations"] is None, "the shipped config asks for no cap"
    assert "wallClockSeconds" not in data["plugins"]["config"]["code-flow"], "ACP has no deadline to render"


def test_run_task_renders_its_timeout_into_the_turn_clock(grounded, tmp_path, monkeypatch):
    """The one line that connects ``--timeout`` to the loop's clock.

    ``run_task`` renders the config the child agent process reads; dropping
    the timeout argument there silently leaves every CLI run clockless while
    the render-level tests still pass. Exercised through ``run_task`` itself,
    with only the child process faked.
    """
    seen: dict = {}

    def _capture(argv, **_kwargs):
        config_path = Path(argv[argv.index("--config") + 1])
        seen["config"] = json.loads(config_path.read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(grounded.subprocess, "run", _capture)
    args = SimpleNamespace(
        prompt_file=None,
        task="do the thing",
        session="deadline",
        job=None,
        workspace=str(tmp_path / "ws"),
        config=str(RUN_PY.parent / "config.json"),
        verbose=False,
        timeout=900,
        keep_going=True,
    )

    grounded.run_task(args)

    assert seen["config"]["plugins"]["config"]["code-flow"]["wallClockSeconds"] == 780


@pytest.mark.parametrize("seconds", [30, 900, 1800])
def test_one_shot_deadline_keeps_time_for_work_report_and_persistence(cli_run, tmp_path, seconds):
    from raven.agent import turn_clock

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["answer"] = "Completed"
    path = tmp_path / "usage"
    assert invoke(_cli_args(workspace, timeout=seconds, usage_dir=str(path))) == 0
    env = calls["env"]
    budget = turn_clock.OneShotBudget.decode(env[turn_clock.ONE_SHOT_BUDGET_ENV])
    assert 0 < calls["timeout"] <= seconds
    assert env[turn_clock.ONE_SHOT_USAGE_DIR_ENV] == str(path)
    assert budget.work_until - budget.wrap_up_at == pytest.approx(90 if seconds >= 900 else 6)
    assert budget.report_until > budget.work_until


def test_soft_deadline_preserves_the_result_and_exit_code(cli_run, tmp_path, capsys):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls.update(
        answer="Partial evidence.",
        rc=124,
        result={
            "schema_version": 1,
            "status": "interrupted",
            "stopped_by": "wall_clock",
            "exit_code": 124,
            "elapsed_ms": 12,
        },
    )
    path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, timeout=900, keep_going=True, result_json=path)) == 124
    record = json.loads(path.read_text())
    assert record["stopped_by"] == "wall_clock"
    assert record["answer_committed"] is True
    assert "Partial evidence." in capsys.readouterr().out


def test_a_soft_deadline_with_no_committed_answer_reports_the_deadline(cli_run, tmp_path, capsys):
    """A child that stopped itself at the deadline (exit 124) and wrote no reply is a timeout.

    The launcher's own timeout never expired -- the child ended on its own clock -- so
    the deadline is only visible in the exit code it filed. Without the deadline branch
    this run fell through to the generic failure report, which named "FAILED ... 124" and
    hid what happened. It must also keep exit 124 without ``--keep-going``: a deadline is
    not a task failure a verifier grades.
    """
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls.update(
        rc=124,
        result={
            "schema_version": 1,
            "status": "interrupted",
            "stopped_by": "wall_clock",
            "exit_code": 124,
            "elapsed_ms": 12,
        },
    )
    path = tmp_path / "result.json"

    assert invoke(_cli_args(workspace, timeout=900, result_json=path)) == 124

    out = capsys.readouterr().out
    log_file = Path(calls["rendered"]["agents"]["defaults"]["workspace"]) / "launcher.log"
    expected = f"TIMEOUT: Raven-Code reached its deadline before it committed an answer. See {log_file}"
    assert expected in out
    assert f"[run] {expected}" in log_file.read_text(encoding="utf-8")
    assert "FAILED" not in out
    record = json.loads(path.read_text())
    assert (record["status"], record["stopped_by"], record["exit_code"]) == ("interrupted", "wall_clock", 124)
    assert record["answer_committed"] is False


def test_a_soft_deadline_without_a_child_result_reports_wall_clock(cli_run, tmp_path, capsys):
    """A 124 exit with no readable child result is still the one-shot deadline.

    The fallback record must carry the deadline ending, not the generic
    agent-exit error: the child stopped itself at its budget, and only the
    launcher's hard kill (no return code) is ``stopped_by: timeout``.
    """
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls["rc"] = 124
    path = tmp_path / "result.json"

    assert invoke(_cli_args(workspace, timeout=900, result_json=path)) == 124

    out = capsys.readouterr().out
    log_file = Path(calls["rendered"]["agents"]["defaults"]["workspace"]) / "launcher.log"
    expected = f"TIMEOUT: Raven-Code reached its deadline before it committed an answer. See {log_file}"
    assert expected in out
    record = json.loads(path.read_text())
    assert (record["status"], record["stopped_by"], record["error_category"], record["exit_code"]) == (
        "interrupted",
        "wall_clock",
        None,
        124,
    )
    assert record["answer_committed"] is False


def test_hard_deadline_keeps_usage_written_before_shutdown(cli_run, tmp_path):
    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls.update(
        answer="Partial evidence.",
        raise_timeout=True,
        result={
            "schema_version": 1,
            "status": "completed",
            "exit_code": 0,
            "elapsed_ms": 12,
            "usage": {
                "calls": 1,
                "input_tokens": 42,
                "output_tokens": 12,
                "cache_read_tokens": None,
                "cache_write_tokens": None,
                "reasoning_tokens": None,
                "cost_usd": None,
            },
        },
    )
    path = tmp_path / "result.json"
    assert invoke(_cli_args(workspace, timeout=900, result_json=path)) == 124
    record = json.loads(path.read_text())
    assert (record["status"], record["stopped_by"]) == ("interrupted", "timeout")
    assert record["usage"]["input_tokens"] == 42


def test_an_old_core_without_one_shot_budget_runs_at_the_rendered_clock(cli_run, tmp_path, monkeypatch):
    from raven.agent import turn_clock

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls.update(
        answer="Completed",
        result={"schema_version": 1, "status": "completed", "exit_code": 0, "elapsed_ms": 12},
    )
    monkeypatch.delattr(turn_clock, "OneShotBudget")
    monkeypatch.delenv(turn_clock.ONE_SHOT_BUDGET_ENV, raising=False)

    assert invoke(_cli_args(workspace, timeout=900)) == 0

    env = calls["env"]
    assert turn_clock.ONE_SHOT_BUDGET_ENV not in env
    assert calls["rendered"]["plugins"]["config"]["code-flow"]["wallClockSeconds"] == 780


def test_an_old_core_without_the_usage_dir_hook_refuses_the_flag(cli_run, tmp_path, monkeypatch, capsys):
    from raven.agent import turn_clock

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.delattr(turn_clock, "ONE_SHOT_USAGE_DIR_ENV")

    assert invoke(_cli_args(workspace, timeout=900, usage_dir=str(tmp_path / "usage"))) == 15

    out = capsys.readouterr().out
    assert "FAILED: --usage-dir requires a Raven core that supports it" in out
    assert calls.get("argv") is None


def test_a_core_without_the_turn_clock_module_runs_at_the_rendered_clock(cli_run, tmp_path, monkeypatch):
    """A core older than ``raven.agent.turn_clock`` has no hook to set at all.

    Probing the module's symbols is not enough: the import itself has to be
    survivable, or ``--timeout`` dies before the task starts on a core whose
    rendered wall clock is still the only budget it has.
    """
    import raven.agent
    from raven.agent import turn_clock

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    calls.update(
        answer="Completed",
        result={"schema_version": 1, "status": "completed", "exit_code": 0, "elapsed_ms": 12},
    )
    # The module attribute is what ``from raven.agent import ...`` reads first,
    # so both it and the module entry have to go or the import still succeeds.
    monkeypatch.delattr(raven.agent, "turn_clock", raising=False)
    monkeypatch.setitem(sys.modules, "raven.agent.turn_clock", None)

    assert invoke(_cli_args(workspace, timeout=900)) == 0

    env = calls["env"]
    assert turn_clock.ONE_SHOT_BUDGET_ENV not in env
    assert calls["rendered"]["plugins"]["config"]["code-flow"]["wallClockSeconds"] == 780


def test_a_core_without_the_turn_clock_module_refuses_the_usage_dir_flag(cli_run, tmp_path, monkeypatch, capsys):
    import raven.agent

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.delattr(raven.agent, "turn_clock", raising=False)
    monkeypatch.setitem(sys.modules, "raven.agent.turn_clock", None)

    assert invoke(_cli_args(workspace, timeout=900, usage_dir=str(tmp_path / "usage"))) == 15

    out = capsys.readouterr().out
    assert "FAILED: --usage-dir requires a Raven core that supports it" in out
    assert calls.get("argv") is None


def test_a_core_module_that_cannot_import_its_dependency_fails_the_run(cli_run, tmp_path, monkeypatch):
    """A module that is present but cannot import its own dependencies is a
    broken core, not an older one: reading it as absence would silently drop the
    deadline and let ``--usage-dir`` fall back, so the fault has to surface
    before the agent starts rather than after a downgraded run."""
    import importlib

    real_import = importlib.import_module

    def broken(name, package=None):
        if name == "raven.agent.turn_clock":
            raise ModuleNotFoundError("No module named 'raven_missing_dep'", name="raven_missing_dep")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", broken)

    invoke, calls = cli_run
    workspace = tmp_path / "repo"
    workspace.mkdir()

    with pytest.raises(ModuleNotFoundError):
        invoke(_cli_args(workspace, timeout=900))
    assert calls.get("argv") is None
