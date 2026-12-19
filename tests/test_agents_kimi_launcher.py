"""The agents/ kimi launcher: rendering, inheritance, the seeded identity.

Kimi is a from-zero agent (no vendored twin), so there is no byte-parity
side. The launch contract pinned here is the product's own: it inherits the
host's whole LLM block, pins its engine home outside the host Agent home,
seeds its own identity into the workspace, and serves the built-in tool face
minus the tools it disables. The strongest pin is the loader round-trip: what
the launcher renders, trunk raven's own loader loads.
"""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUN_PY = REPO / "agents" / "raven-kimi" / "run.py"


@pytest.fixture()
def launcher():
    spec = importlib.util.spec_from_file_location("agents_kimi_run", RUN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def grounded(launcher, tmp_path, monkeypatch):
    """A launcher pointed at a scratch home and state root, host LLM set."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIMI_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("KIMI_ACP_HOME", raising=False)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps(
            {
                "providers": {"custom": {"apiBase": "https://example.com/v1", "apiKey": "sk-host", "models": ["m"]}},
                "agents": {"defaults": {"model": "m", "provider": "custom", "reasoningEffort": "high"}},
            }
        ),
        encoding="utf-8",
    )
    return launcher


# --- the roster row and the everos identity ----------------------------------


def test_the_roster_row_identity():
    row = json.loads((RUN_PY.parent / "subagent.json").read_text(encoding="utf-8"))
    assert row["name"] == "Kimi"
    assert row["kind"] == "acp"
    assert row["enabled"] is True
    assert row["command"] == "{PYTHON} {SUBAGENT_DIR}/run.py --acp"
    assert row["cwd"] == "{SUBAGENT_DIR}"
    assert row["everos"] == {"userId": "raven-kimi", "agentId": "raven-kimi"}


def test_the_everos_identity_agrees_in_all_three_places():
    config = json.loads((RUN_PY.parent / "config.json").read_text(encoding="utf-8"))
    row = json.loads((RUN_PY.parent / "subagent.json").read_text(encoding="utf-8"))
    slice_ = config["plugins"]["config"]["everos-memory"]
    ids = {
        config["memory"]["userId"],
        config["memory"]["agentId"],
        slice_["user_id"],
        slice_["agent_id"],
        row["everos"]["userId"],
        row["everos"]["agentId"],
    }
    assert ids == {"raven-kimi"}


# --- the render: inheritance, pinning, the seeded identity --------------------


def test_the_render_inherits_the_host_llm_and_pins_the_engine_home(grounded, tmp_path):
    rendered = grounded.render_config(RUN_PY.parent / "config.json")
    data = json.loads(rendered.read_text(encoding="utf-8"))
    assert data["providers"]["custom"]["apiKey"] == "sk-host"
    assert data["agents"]["defaults"]["model"] == "m"
    assert data["agents"]["defaults"]["provider"] == "custom"
    assert data["agents"]["defaults"]["workspace"] == str(
        tmp_path / "home" / "subagent_sessions" / "raven-kimi" / "acp"
    )
    assert rendered.parent == tmp_path / "state"


def test_the_engine_home_is_never_inside_the_configured_host_home(grounded, tmp_path):
    from raven.agent.workdir import validate_override

    data = json.loads(grounded.render_config(RUN_PY.parent / "config.json").read_text(encoding="utf-8"))
    engine_home = Path(data["agents"]["defaults"]["workspace"]).resolve()
    host_home = (tmp_path / "home" / "workspace").resolve()
    assert engine_home != host_home and host_home not in engine_home.parents
    host_home.mkdir(parents=True, exist_ok=True)
    assert validate_override(str(host_home), agent_home=engine_home) == host_home


def test_an_operators_own_workspace_survives(grounded, tmp_path):
    source = json.loads((RUN_PY.parent / "config.json").read_text(encoding="utf-8"))
    source["agents"]["defaults"]["workspace"] = "my-own-seat"
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(source), encoding="utf-8")
    data = json.loads(grounded.render_config(custom).read_text(encoding="utf-8"))
    assert data["agents"]["defaults"]["workspace"] == str((tmp_path / "state" / "my-own-seat").resolve())


def test_the_soul_is_seeded_and_regenerated(grounded, tmp_path):
    grounded.render_config(RUN_PY.parent / "config.json")
    soul = tmp_path / "home" / "subagent_sessions" / "raven-kimi" / "acp" / "agent_memory" / "profile" / "soul.md"
    shipped = soul.read_bytes()
    soul.write_text("operator tuned")
    grounded.render_config(RUN_PY.parent / "config.json")
    assert soul.read_bytes() == shipped
    assert [b.read_text() for b in soul.parent.glob("soul.md.bak-*")] == ["operator tuned"]


def test_the_render_loads_through_trunks_own_loader(grounded):
    from raven.config.loader import load_config

    config = load_config(grounded.render_config(RUN_PY.parent / "config.json"))
    assert config.agents.defaults.model == "m"
    assert config.agents.defaults.context_window_tokens == 1050000


def test_no_inheritable_model_refuses_before_serving(launcher, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIMI_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("KIMI_ACP_HOME", raising=False)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({}), encoding="utf-8")
    with pytest.raises(SystemExit):
        launcher.render_config(RUN_PY.parent / "config.json")


# --- the visible tool face ----------------------------------------------------


#: The maintenance face: the shell and the file tools it fixes Raven with, the
#: web pair for looking errors and docs up, and the ask/memory pair. Pinned by
#: presence, not equality: tool_call / tool_search are the trunk meta-pair whose
#: shape is not this product's contract.
REQUIRED_TOOLS = {
    "ask_user",
    "context_retrieve",
    "edit_file",
    "exec",
    "find",
    "grep",
    "list_dir",
    "read_file",
    "web_fetch",
    "write_file",
}

#: Tools that must never reach this face: dispatching, scheduling, media,
#: browser, playbooks, and the host-config editor (Kimi edits config through
#: the file tools, not through raven_config).
FORBIDDEN_TOOLS = {
    "spawn",
    "cron",
    "deep_research",
    "image_generate",
    "text_to_speech",
    "video_generate",
    "create_playbook",
    "deliver_files",
    "load_playbook",
    "plugin",
    "raven_config",
    "run_subagent_dag",
    "browser_click",
    "browser_navigate",
}


def test_the_disabled_list_covers_the_forbidden_and_spares_the_core(grounded):
    disabled = set(
        json.loads((RUN_PY.parent / "config.json").read_text(encoding="utf-8"))["tools"]["disabledTools"]
    )
    assert FORBIDDEN_TOOLS <= disabled
    assert REQUIRED_TOOLS & disabled == set()


def test_the_visible_tool_face(grounded, tmp_path, monkeypatch):
    from raven.config.loader import load_config
    from raven.config.raven import load_raven_config
    from raven.contracts.llm_provider import LLMResponse
    from raven.core import plugin_stack, runtime
    from raven.providers.base import LLMProvider

    class _StubProvider(LLMProvider):
        def __init__(self) -> None:
            super().__init__(api_key="test")

        async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, reasoning_effort=None, tool_choice=None, **kwargs):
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
    assert REQUIRED_TOOLS <= visible
    assert FORBIDDEN_TOOLS & visible == set()
