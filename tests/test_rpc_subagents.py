"""Tests for the ``subagents.*`` RPC handlers."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from raven.agent.subagent.acp_registry_presets import ACP_REGISTRY_PRESETS
from raven.agent.subagent.mirasim_presets import MIRASIM_LEGACY_NAMES, mirasim_rows
from raven.config.agent_names import GENERIC_AGENT
from raven.config.schema import ThirdPartyCliSubagentConfig
from raven.rpc.dispatcher import Dispatcher
from raven.rpc.errors import ConfigFieldReadonlyError, ConfigValidationError, SubagentNotReadyError
from raven.rpc.methods.subagents import (
    _as_configs,
    _read_the_shell_again,
    register_subagents_methods,
    subagents_list,
    subagents_presets,
    subagents_probe,
    subagents_refresh_models,
    subagents_test,
    subagents_test_cancel,
)
from raven.utils.commands import command_quote


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A config file the handlers write to instead of the real ~/.raven."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Coder",
                            "preset": "claude_code",
                            "kind": "cli",
                            "command": "claude -p {prompt} --mcp-config {mcp_file}",
                            "description": "coding",
                            "enabled": True,
                            "mcps": ["github"],
                            "allowMcpSecrets": True,
                        },
                        {
                            "name": "Researcher",
                            "preset": "mirothinker",
                            "kind": "openai",
                            "baseUrl": "https://api.miromind.ai/v1",
                            "model": "m",
                            "apiKey": "sk-secret-value",
                            "enabled": False,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)
    return path


async def _probe_openai_without_network(cfg, *, source):
    """An ``_probe_openai`` stand-in for tests about row shape, not live probing."""
    from raven.agent.subagent.probe import ProbeResult

    return ProbeResult(cfg.name, source, "openai", "unknown", "not probed in this test", "", 0)


async def _shell_not_read(cfg) -> None:
    """A ``_read_the_shell_again`` stand-in: the login shell is the machine's, not the test's."""


@pytest.fixture(autouse=True)
def _skip_live_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ``_rows(probe=True)`` off both the login shell and the network.

    ``subagents_list`` probes by default, and the fixture config here holds an
    openai-kind agent, so every call reached a real ``/models`` round trip
    against the address in that config and a real login shell spawned to read
    its PATH. Neither carries a signal these assertions read, and a unit test
    that answers differently when a vendor is down is not one. A test about the
    PATH capture itself sets ``_login_path`` again, which lands after this.

    A connect and a Test run that shell too, before they ask the agent
    (``_read_the_shell_again``), so it is stood in for the same way; a test
    about that capture wires the real one back.
    """
    monkeypatch.setattr("raven.agent.subagent.probe._login_path", lambda: "")
    monkeypatch.setattr("raven.agent.subagent.probe._probe_openai", _probe_openai_without_network)
    monkeypatch.setattr("raven.rpc.methods.subagents._read_the_shell_again", _shell_not_read)


async def test_list_returns_configured_entries_and_unconfigured_presets(config_path: Path) -> None:
    result = await subagents_list({})
    by_name = {row["name"]: row for row in result["rows"]}

    assert by_name["Coder"]["configured"] is True
    assert by_name["Coder"]["preset"] == "claude_code"
    assert by_name["Coder"]["enabled"] is True
    assert by_name["Coder"]["mcps"] == ["github"]
    assert by_name["Coder"]["allow_mcp_secrets"] is True
    assert by_name["Researcher"]["enabled"] is False
    assert by_name["Researcher"]["mcps"] == []
    assert by_name["Researcher"]["allow_mcp_secrets"] is False
    # A preset with no configured entry still appears, so the overlay can offer it.
    assert by_name["OpenCode"]["configured"] is False


async def test_a_preset_is_withheld_when_a_configured_row_holds_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-written row wearing a preset's shipped name hides that preset.

    Rows carry their agents' official names, so a row someone wrote by hand may
    be called ``OpenCode`` while launching something else. Offering the opencode
    preset beside it would put two rows of one name on the overlay, and every
    verb here addresses a row by name, so the second would be unreachable.

    Withheld here rather than by inferring `preset` from the name: that field is
    read at runtime, so a guess would hand this row opencode's measured MCP
    policy. The row's own provenance therefore stays empty, which
    ``test_a_shipped_name_on_a_hand_written_row_infers_no_provenance`` pins.
    """
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "OpenCode", "kind": "acp", "command": "custom-agent --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    result = await subagents_list({"probe": False})
    rows = [r for r in result["rows"] if r["name"] == "OpenCode"]
    assert len(rows) == 1, "the opencode preset must not be offered beside the row holding its name"
    # The wire shape carries booleans rather than the internal source label.
    assert rows[0]["configured"] is True
    assert rows[0]["builtin"] is False
    assert rows[0]["preset"] is None, "a hand-written row is not given provenance it did not declare"
    # Every other preset is still offered: the rule withholds one name, not the group.
    assert "OpenClaw" in {r["name"] for r in result["rows"]}


async def test_a_preset_is_withheld_when_a_configured_row_holds_its_former_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row saved before the rename occupies the preset through its former name.

    The add's duplicate guard resolves ``Kiro CLI`` to ``kiro``, so a default add
    of the preset is refused; the roster has to withhold the same preset rather
    than offer a Connect that add would reject.
    """
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Kiro CLI",
                            "kind": "acp",
                            "command": "kiro-cli acp --agent-engine=v3",
                            "enabled": True,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    result = await subagents_list({"probe": False})
    names = {row["name"] for row in result["rows"]}
    assert "Kiro" not in names, "the preset must not be offered beside the row holding its former name"
    assert "Kiro CLI" in names
    # The rule withholds one preset, not the group.
    assert "OpenClaw" in names

    async def _never(cfg: object) -> object:
        pytest.fail("the duplicate is refused before the agent is pinged")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _never)
    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "kiro"})
    assert caught.value.data == {"field": "name", "existing": "Kiro CLI"}

    # The machines sheet reads the same predicate: the row is this preset, so the
    # form must not offer a Connect the add would refuse.
    sheet = {p["preset"]: p for p in (await subagents_presets({}))["presets"]}
    assert sheet["kiro"]["connected_here"] is True


async def test_a_preset_is_withheld_when_a_configured_row_holds_its_legacy_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row named for the pre-rename preset hides the preset it was renamed to.

    The add refuses ``Claude Code-Mira`` while that row holds
    ``Claude Code-Mirasim`` without naming the preset, so the roster must not
    offer a preset whose Connect would be refused.
    """
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Claude Code-Mirasim",
                            "kind": "acp",
                            "command": "custom-agent --acp",
                            "enabled": True,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    result = await subagents_list({"probe": False})
    names = {row["name"] for row in result["rows"]}
    assert "Claude Code-Mirasim" in names
    assert "Claude Code-Mira" not in names, "the preset must not be offered beside the row holding its old name"


async def test_a_legacy_name_with_another_preset_does_not_withhold_the_mira_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row under the old name that records another preset is a different agent.

    ``_holds_preset`` reads the legacy name with the row's own ``preset``, so the
    roster must still offer the Mira preset the add lets through.
    """
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Claude Code-Mirasim",
                            "preset": "pi",
                            "kind": "acp",
                            "command": "custom-agent --acp",
                            "enabled": True,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    result = await subagents_list({"probe": False})
    names = {row["name"] for row in result["rows"]}
    assert "Claude Code-Mirasim" in names
    assert "Claude Code-Mira" in names, "a row that records another preset must not withhold this one"


async def test_presets_lists_what_a_machine_can_start_whether_or_not_an_entry_holds_it_and_where_each_runs(
    tmp_path: Path, monkeypatch
) -> None:
    """The machine sheet's connect form chooses from this: the roster hides a
    preset once a row holds its name, but an entry is one preset on one
    machine, so the same preset is still to be had on each machine."""
    from raven.rpc.models import METHOD_MODELS

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Coder",
                            "preset": "claude_code",
                            "kind": "cli",
                            "command": "claude -p {prompt}",
                            "enabled": True,
                        },
                        {
                            "name": "Claude Code@box",
                            "preset": "claude_code",
                            "kind": "acp",
                            "command": "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
                            "machine": "box",
                            "enabled": True,
                        },
                        {
                            "name": "Researcher",
                            "preset": "mirothinker",
                            "kind": "openai",
                            "baseUrl": "https://x.invalid/v1",
                            "model": "m",
                            "apiKey": "k",
                        },
                        {
                            "name": "codex@box",
                            "preset": "codex",
                            "kind": "acp",
                            "command": "npx -y @zed-industries/codex-acp",
                            "machine": "box",
                            "enabled": False,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    out = await subagents_presets({})

    METHOD_MODELS["subagents.presets"][1].model_validate(out)
    by_key = {p["preset"]: p for p in out["presets"]}
    # Held here AND on a machine: listed all the same, saying both.
    assert by_key["claude_code"]["name"] == "Claude Code"
    assert by_key["claude_code"]["connected_here"] is True
    assert by_key["claude_code"]["on_machines"] == ["box"] and by_key["claude_code"]["off_on_machines"] == []
    # Held on a machine but switched off: not "on" it -- the form would grey it as taken -- yet not
    # nowhere either: the entry still holds the machine for the add, so it is offered back by name.
    assert by_key["codex"]["connected_here"] is False and by_key["codex"]["on_machines"] == []
    assert by_key["codex"]["off_on_machines"] == [{"machine": "box", "name": "codex@box"}]
    # Only what a machine's node starts: no openai endpoint, no Mirasim shim, no built-in.
    assert "mirothinker" not in by_key
    assert not any(key.startswith("mirasim_") for key in by_key)
    assert {p["kind"] for p in out["presets"]} <= {"acp", "cli"}
    assert all(p["description"] for p in out["presets"])

    # The roster reads the same boundary from the other side: a preset a row
    # holds only on a registered machine is still on offer here, because the
    # local Connect the add allows must not be hidden by a row that runs there.
    names = {row["name"] for row in (await subagents_list({"probe": False}))["rows"]}
    assert "Codex" in names


async def test_list_leaves_out_a_hidden_row(tmp_path: Path, monkeypatch) -> None:
    """The page shows the roster the model reads; a row reached only through
    another row's routes is not on it, so it has no line and no switch here."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Design", "kind": "acp", "command": "design --acp", "routes": [{"to": "Deck"}]},
                        {"name": "Deck", "kind": "acp", "command": "deck --acp", "hidden": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    names = {r["name"] for r in (await subagents_list({"probe": False}))["rows"]}
    assert "Design" in names
    assert "Deck" not in names


async def test_a_route_reports_whether_the_picture_search_it_needs_is_ready(tmp_path: Path, monkeypatch) -> None:
    """The Design card reads this. A route declaring ``image_search`` is closed
    while the deck lane has no picture vendor, and open once the host's Serper
    key answers the fallback."""
    root = tmp_path / "agents"
    folder = root / "raven-deck"
    folder.mkdir(parents=True)
    (folder / "subagent.json").write_text(
        json.dumps({"name": "Raven-Deck", "kind": "acp", "description": "builds decks", "command": "x"}),
        encoding="utf-8",
    )
    (folder / "config.json").write_text(
        json.dumps({"plugins": {"config": {"ppt-engine": {"imageSearch": {"provider": "host"}}}}}),
        encoding="utf-8",
    )
    path = tmp_path / "config.json"

    def write_host(providers: dict) -> None:
        path.write_text(
            json.dumps(
                {
                    "subagents": {
                        "agents": [
                            {
                                "name": "Raven-Design",
                                "kind": "acp",
                                "command": "x",
                                "routes": [{"to": "Raven-Deck", "needs": ["image_search"]}],
                            }
                        ]
                    },
                    "tools": {"web": {"search": {"provider": "tavily"}, "providers": providers}},
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)
    monkeypatch.setattr("raven.agent.subagent.vendored_agents.agents_root", lambda: root)
    for name in ("SERPER_API_KEY", "TAVILY_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    write_host({"tavily": {"apiKey": "tv"}})
    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": False}]

    write_host({"tavily": {"apiKey": "tv"}, "serper": {"apiKey": "sp"}})
    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": True}]


async def test_a_route_reads_the_host_file_the_launcher_renders_from(tmp_path: Path, monkeypatch) -> None:
    """The launcher reads the host's ``config.json`` as written, so a key spelled
    ``api_key`` -- which the schema accepts -- is not one it carries into the
    lane, and the lane keeps the schema default Serper. The card must read the
    same file the router and the launcher read, or it shows an open route the
    router keeps closed."""
    from raven.agent.subagent.vendored_agents import picture_search_ready
    from raven.config.schema import Config

    root = tmp_path / "agents"
    folder = root / "raven-deck"
    folder.mkdir(parents=True)
    (folder / "subagent.json").write_text(
        json.dumps({"name": "Raven-Deck", "kind": "acp", "description": "builds decks", "command": "x"}),
        encoding="utf-8",
    )
    (folder / "config.json").write_text(
        json.dumps({"plugins": {"config": {"ppt-engine": {"imageSearch": {"provider": "host"}}}}}),
        encoding="utf-8",
    )
    host = {
        "subagents": {
            "agents": [
                {
                    "name": "Raven-Design",
                    "kind": "acp",
                    "command": "x",
                    "routes": [{"to": "Raven-Deck", "needs": ["image_search"]}],
                }
            ]
        },
        "tools": {"web": {"search": {"provider": "brave"}, "providers": {"brave": {"api_key": "snake-brave"}}}},
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(host), encoding="utf-8")
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)
    monkeypatch.setattr("raven.agent.subagent.vendored_agents.agents_root", lambda: root)
    for name in ("SERPER_API_KEY", "BRAVE_API_KEY", "PPT_SERPER_API_KEY", "DECK_SERPER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    config = Config.model_validate(host)
    router = picture_search_ready("Raven-Deck", "brave", config.effective_web_vendor_key, host=host)

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert router is False
    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": router}]


def _unknown_vendor_route(tmp_path: Path, monkeypatch) -> None:
    """A deck folder pinning a vendor this build does not ship, routed to."""
    root = tmp_path / "agents"
    folder = root / "raven-deck"
    folder.mkdir(parents=True)
    (folder / "subagent.json").write_text(
        json.dumps({"name": "Raven-Deck", "kind": "acp", "description": "builds decks", "command": "x"}),
        encoding="utf-8",
    )
    (folder / "config.json").write_text(
        json.dumps(
            {
                "plugins": {"config": {"ppt-engine": {"imageSearch": {"provider": "google"}}}},
                "tools": {"disabledTools": ["image_search"], "web": {"search": {"provider": "google"}}},
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Raven-Design",
                            "kind": "acp",
                            "command": "x",
                            "routes": [{"to": "Raven-Deck", "needs": ["image_search"]}],
                        }
                    ]
                },
                "tools": {"web": {"search": {"provider": "serper"}}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)
    monkeypatch.setattr("raven.agent.subagent.vendored_agents.agents_root", lambda: root)
    for name in ("SERPER_API_KEY", "TAVILY_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(name, raising=False)


async def test_a_route_to_a_lane_naming_an_unknown_vendor_still_lists(tmp_path: Path, monkeypatch) -> None:
    """A folder written by a newer raven, or by hand, may name a vendor this
    build does not ship. An unknown name answers "not ready"; it must not take
    the roster -- the page routes are read from -- down with it."""
    _unknown_vendor_route(tmp_path, monkeypatch)

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": False}]


async def test_a_probe_that_cannot_answer_leaves_the_route_unknown(tmp_path: Path, monkeypatch) -> None:
    """An answer this build cannot produce is reported as unknown, not as a
    refusal: the roster still renders, and nothing claims the route is closed."""
    _unknown_vendor_route(tmp_path, monkeypatch)

    def explode(*args, **kwargs):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr("raven.agent.subagent.vendored_agents.picture_search_ready", explode)

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": None}]


def test_routes_payload_reads_a_dict_route_and_no_host() -> None:
    """The manifest's routes reach this helper as models in production, but a
    hand-built row may hand it dicts; with no readable host the readiness is
    unknown rather than asserted."""
    from types import SimpleNamespace

    from raven.rpc.methods.subagents import _routes_payload

    cfg = SimpleNamespace(routes=[{"to": "Raven-Deck", "needs": ["image_search"]}])

    assert _routes_payload(cfg, None) == [{"to": "Raven-Deck", "image_search_ready": None}]


async def test_the_roster_renders_when_the_host_config_cannot_load(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "Raven-Design",
                            "kind": "acp",
                            "command": "x",
                            "routes": [{"to": "Raven-Deck", "needs": ["image_search"]}],
                        }
                    ]
                },
                "tools": "not-an-object",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert rows["Raven-Design"]["routes"] == [{"to": "Raven-Deck", "image_search_ready": None}]


async def test_list_never_returns_an_api_key(config_path: Path) -> None:
    result = await subagents_list({})
    blob = json.dumps(result)
    assert "sk-secret-value" not in blob
    by_name = {row["name"]: row for row in result["rows"]}
    assert by_name["Researcher"]["has_api_key"] is True
    assert "api_key" not in by_name["Researcher"]
    assert "apiKey" not in by_name["Researcher"]


async def test_list_groups_an_openai_entry_by_whether_a_key_is_set(config_path: Path) -> None:
    result = await subagents_list({})
    by_name = {row["name"]: row for row in result["rows"]}
    # The key is present, so the entry is usable regardless of any network probe.
    assert by_name["Researcher"]["group"] == "installed"


async def test_list_groups_a_cli_entry_by_the_probe(config_path: Path, monkeypatch) -> None:
    # `claude` is not on PATH in CI, so the row must land in uninstalled rather
    # than defaulting to installed and offering an agent that cannot run.
    monkeypatch.setattr("raven.agent.subagent.probe._login_path", lambda: "")
    result = await subagents_list({})
    by_name = {row["name"]: row for row in result["rows"]}
    assert by_name["Coder"]["group"] == "uninstalled"
    assert by_name["Coder"]["probe_status"] in {"missing", "unknown"}


async def test_list_groups_an_installed_but_untested_acp_preset_as_installed(
    config_path: Path, tmp_path: Path, monkeypatch
) -> None:
    # An acp row reaches "ready" only from a recorded capability snapshot, and a
    # preset never gets one: `_test_acp` records for every source but `preset`.
    # Grouping acp on "ready" therefore pinned every acp preset to NOT INSTALLED,
    # where the overlay makes an unconfigured row view-only -- so the one action
    # that could have freed it was the one action unavailable there.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "hermes"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.agent.subagent.probe._login_path", lambda: str(bindir))
    result = await subagents_list({})
    by_name = {row["name"]: row for row in result["rows"]}
    assert by_name["Hermes Agent"]["probe_status"] == "attention"
    assert by_name["Hermes Agent"]["group"] == "installed"
    # Not an unconditional "installed": this one's executable really is absent,
    # which is the only thing NOT INSTALLED is meant to say.
    assert by_name["OpenClaw"]["probe_status"] == "missing"
    assert by_name["OpenClaw"]["group"] == "uninstalled"


async def test_a_missing_row_names_the_executable_to_install(config_path: Path, tmp_path: Path, monkeypatch) -> None:
    """The page reads what to install off the row, and for a shim preset that is npx.

    Codex launches through `npx`, so on a machine with neither npx nor any agent
    the row is missing for want of Node.js -- which the agent's own installer
    does not bring. A row that is not `missing` names nothing, and neither does
    a listing that measured nothing.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "hermes"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.agent.subagent.probe._login_path", lambda: str(bindir))
    by_name = {row["name"]: row for row in (await subagents_list({}))["rows"]}
    assert by_name["Codex"]["probe_status"] == "missing"
    assert by_name["Codex"]["probe_missing"] == "npx"
    assert by_name["OpenClaw"]["probe_missing"] == "openclaw"
    assert by_name["Hermes Agent"]["probe_missing"] is None

    unmeasured = (await subagents_list({"probe": False}))["rows"]
    assert all(row["probe_missing"] is None for row in unmeasured)


async def test_a_recheck_finds_an_agent_installed_after_the_gateway_started(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page's "Check again" reads the shell's PATH as it is now, not as it was at start.

    Measured 2026-09-24 with Kimi Code: installed from a terminal after the
    gateway had started, its installer adding a PATH line to ~/.zshrc, and the
    card kept saying "still not found" until a restart -- every probe read the
    login-shell PATH the gateway captured once. A plain listing still reads that
    capture, since every page open lists and must not run a login shell to do
    it; only the flag the re-check sends takes the shell's environment again.
    """
    import raven.agent.subagent.backends.env as env_mod

    # The shell itself is the stand-in, and everything above it is real: the
    # memo, the refresh, and the probe reading the memo (which `_skip_live_probes`
    # cut off, so it is wired back here, as that fixture says to).
    shell = {"PATH": "/usr/bin:/bin"}
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", None)
    monkeypatch.setattr(env_mod, "_LOGIN_ENV_FAILED", False)
    monkeypatch.setattr(env_mod, "_capture", lambda *, consequence: dict(shell))
    monkeypatch.setattr("raven.agent.subagent.probe._login_path", lambda: env_mod.login_shell_env().get("PATH", ""))
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))

    def kimi(result: dict) -> dict:
        return next(row for row in result["rows"] if row["name"] == "Kimi Code")

    assert kimi(await subagents_list({}))["probe_status"] == "missing"

    # The install: the executable lands, and the shell rc now puts its directory on PATH.
    bindir = tmp_path / "kimi-code" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "kimi"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    shell["PATH"] = f"{bindir}:/usr/bin:/bin"

    assert kimi(await subagents_list({}))["probe_status"] == "missing", "a plain listing reads the capture from start"

    found = kimi(await subagents_list({"refresh_login_env": True}))
    assert found["probe_status"] != "missing"
    assert found["probe_missing"] is None

    # It is now the capture every later listing and spawn reads, and only a real
    # boolean asks for another: "true" is truthy in Python but is not a request.
    shell["PATH"] = "/usr/bin:/bin"
    assert kimi(await subagents_list({"refresh_login_env": "true"}))["probe_status"] != "missing"


async def test_list_surfaces_a_malformed_config_section_instead_of_an_empty_list(
    config_path: Path,
) -> None:
    # An empty overlay reads as "no sub-agents configured", which would send the
    # user off to add ones they already have. The validation error has to reach
    # them as ConfigValidationError, not the -32603 internal_error the dispatcher
    # would otherwise turn a bare ValidationError into.
    config_path.write_text(
        json.dumps({"subagents": {"agents": [{"name": "Broken", "kind": "cli"}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError) as excinfo:
        await subagents_list({})
    assert "command" in str(excinfo.value).lower()


async def test_list_with_probe_false_skips_the_network_probe(config_path: Path, monkeypatch) -> None:
    async def boom(*args, **kwargs):
        raise AssertionError("probe_all must not be called when probe=False")

    monkeypatch.setattr("raven.rpc.methods.subagents.probe_all", boom)
    result = await subagents_list({"probe": False})
    by_name = {row["name"]: row for row in result["rows"]}

    # Coder/Researcher already claim the claude_code/mirothinker presets, so
    # those two are excluded from the unconfigured-preset rows. The built-in row
    # leads the list: it is on the agent table whether config mentions it or not,
    # so an overlay that omitted it would be hiding the agent every unnamed spawn
    # already dispatches to.
    assert set(by_name) == {
        GENERIC_AGENT,
        "Coder",
        "Researcher",
        "Codex",
        "MiniMax Code",
        "OpenClaw",
        "OpenCode",
        "Hermes Agent",
        "DSH",
    } | {p["name"] for p in ACP_REGISTRY_PRESETS.values()} | {p["name"] for p in mirasim_rows().values()}
    # Their own group, not installed/uninstalled: there is nothing to install, and
    # a row that could only ever read "uninstalled" would say the opposite.
    assert by_name[GENERIC_AGENT]["group"] == "builtin"
    assert by_name[GENERIC_AGENT]["builtin"] is True
    assert by_name[GENERIC_AGENT]["configured"] is False
    assert by_name[GENERIC_AGENT]["enabled"] is True
    assert all(row["probe_status"] == "unknown" for row in result["rows"])
    assert all(row["probe_detail"] == "" for row in result["rows"])
    # group must still resolve correctly without a probe: openai keyed by its
    # api key, cli falls to uninstalled because nothing confirmed it.
    assert by_name["Researcher"]["group"] == "installed"
    assert by_name["Coder"]["group"] == "uninstalled"
    # Fields that need no probe are unaffected.
    assert by_name["Coder"]["enabled"] is True
    assert by_name["Coder"]["configured"] is True
    assert by_name["Coder"]["description"] == "coding"


async def test_list_defaults_to_probing(config_path: Path, monkeypatch) -> None:
    called = False

    async def fake_probe_all(entries, *, verdicts=None):
        nonlocal called
        called = True
        from raven.agent.subagent.probe import probe_all as real_probe_all

        return await real_probe_all(entries, verdicts=verdicts)

    monkeypatch.setattr("raven.rpc.methods.subagents.probe_all", fake_probe_all)
    await subagents_list({})
    assert called is True


async def test_probe_returns_the_same_row_shape_as_list(config_path: Path) -> None:
    listed = await subagents_list({})
    probed = await subagents_probe({})
    assert {r["name"] for r in listed["rows"]} == {r["name"] for r in probed["rows"]}
    assert set(listed["rows"][0]) == set(probed["rows"][0])


@pytest.mark.parametrize("preset", ["qwen_code", "claude_code", "pi"])
async def test_install_contract_is_available_without_a_model_or_agent_loop(preset: str, monkeypatch) -> None:
    from raven.agent.subagent.installer import InstallationService
    from raven.rpc.methods import subagents as api
    from raven.rpc.models import SubagentsInstallResult

    monkeypatch.setattr(api, "INSTALLATIONS", InstallationService())

    def unavailable_loop():
        raise AssertionError("installation must not build an agent loop")

    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher, agent_loop_factory=unavailable_loop)
    response = await dispatcher.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "subagents.install", "params": {"preset": preset}}
    )
    result = response["result"]
    assert result["started"] is False
    assert result["installation"]["reason"] == "execution_unavailable"
    assert result["installation"]["operation"] is None
    SubagentsInstallResult.model_validate(result, strict=True)

    import jsonschema

    schema = json.loads((Path(__file__).resolve().parents[1] / "rpc-schema/openrpc.json").read_text())
    method = next(row for row in schema["methods"] if row["name"] == "subagents.install")
    published = {**method["result"]["schema"], "components": schema["components"]}
    jsonschema.validate(result, published)
    incomplete = {"started": False, "installation": dict(result["installation"])}
    del incomplete["installation"]["operation"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(incomplete, published)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"preset": ""},
        {"preset": 1},
        {"preset": "Qwen Code"},
        {"preset": "qwen_code", "command": "arbitrary command"},
        {"preset": "qwen_code", "machine": "other"},
        {"preset": "qwen_code", "url": "https://example.test/package"},
        *({"preset": preset} for preset in [*MIRASIM_LEGACY_NAMES, "mirothinker", "unknown"]),
    ],
)
async def test_install_refuses_excluded_or_untrusted_requests_without_writing_config(config_path: Path, params) -> None:
    from raven.rpc.errors import SubagentNotFoundError
    from raven.rpc.methods.subagents import subagents_install

    before = config_path.read_bytes()
    with pytest.raises((ConfigValidationError, SubagentNotFoundError)):
        await subagents_install(params)
    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher)
    response = await dispatcher.dispatch({"jsonrpc": "2.0", "id": 1, "method": "subagents.install", "params": params})
    assert "error" in response
    assert config_path.read_bytes() == before


async def test_list_exposes_installation_without_changing_probe_or_configuration(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    import urllib.request

    import jsonschema

    from raven.agent.subagent.installer import INSTALLATIONS

    def forbidden(*args, **kwargs):
        raise AssertionError("installation metadata must not spawn or download")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)

    before = config_path.read_bytes()
    attempts = dict(INSTALLATIONS.attempts)
    result = await subagents_list({"probe": False})
    by_preset = {row["preset"]: row for row in result["rows"] if row["preset"]}
    assert INSTALLATIONS.attempts == attempts
    assert by_preset["qwen_code"]["probe_status"] == "unknown"
    assert by_preset["claude_code"]["installation"]["prepared"] is None
    assert by_preset["mirothinker"]["installation"]["availability"] == "excluded"
    schema = json.loads((Path(__file__).resolve().parents[1] / "rpc-schema/openrpc.json").read_text())
    published = {**schema["components"]["schemas"]["SubagentInstallation"], "components": schema["components"]}
    for row in result["rows"]:
        jsonschema.validate(row["installation"], published)
    assert config_path.read_bytes() == before


def test_register_subagents_methods_registers_list_and_probe() -> None:
    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher)
    assert {"subagents.list", "subagents.probe"} <= set(dispatcher.methods())


from raven.rpc.errors import SubagentNotFoundError
from raven.rpc.methods.subagents import (
    subagents_add,
    subagents_remove,
    subagents_toggle,
    subagents_update,
)


def _stored(path: Path) -> list[dict]:
    return json.loads(path.read_text())["subagents"]["agents"]


async def _pings_ok(cfg):
    """A `ping_agent` stand-in for a toggle test whose fixture command cannot
    really answer one -- a fake path, or a real but empty script. Those tests
    are about bookkeeping (does the right row survive, get dropped, get
    written), not about readiness, so the gate should still run for real
    against the row it composes; only the live model call is stubbed."""
    from raven.agent.subagent.probe import PingResult

    return PingResult(True, "it ran and replied")


async def test_add_writes_the_preset_template_under_a_chosen_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    out = await subagents_add({"preset": "opencode", "name": "Builder", "description": "builds"})
    assert out == {"added": True, "name": "Builder"}

    entry = next(e for e in _stored(config_path) if e["name"] == "Builder")
    assert entry["preset"] == "opencode"
    # The template's execution fields come from the preset, not the caller -- and
    # they carry the transport the preset fixes, so this is an acp entry with a
    # launch command rather than a task template.
    assert entry["kind"] == "acp"
    assert entry["command"].endswith("acp")
    assert "{prompt}" not in entry["command"]
    assert entry["description"] == "builds"


def _menu(name: str, *values: str) -> object:
    """A measured snapshot of an agent whose model menu is ``values``."""
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot

    return CapabilitySnapshot(
        agent=name,
        fingerprint="f",
        status="ready",
        detail="ok",
        measured_at_ms=0,
        model_choices=tuple(AcpModelChoice(value=value) for value in values),
    )


async def test_add_can_pin_a_model_the_agent_lists(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry for an agent whose own default model its provider refuses: the
    ping and the stored row both carry the model the caller picked. Nothing was
    recorded for the row yet, so its menu is read from the handshake first."""
    pinged: list[object] = []

    async def _ping(cfg: object) -> object:
        pinged.append(getattr(cfg, "model", None))
        return await _pings_ok(cfg)

    async def _handshake(cfg: object) -> object:
        return _menu("OpenCode", "openai/gpt-5.5", "openai/gpt-5.5-mini")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _ping)
    monkeypatch.setattr("raven.rpc.methods.subagents.acp_snapshot_for", lambda cfg: None)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _handshake)
    await subagents_add({"preset": "opencode", "model": " openai/gpt-5.5 "})
    entry = next(e for e in _stored(config_path) if e["name"] == "OpenCode")
    assert entry["model"] == "openai/gpt-5.5"
    assert pinged == ["openai/gpt-5.5"]


async def test_add_refuses_a_model_the_agents_menu_does_not_offer(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Judged the way ``subagents.update`` judges the same pick, before anything
    is spent. An agent that refuses the pick goes on with its own default, so
    the ping alone would pass and store a row naming a model it never runs."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    name = third_party_subagent_preset("mirasim_claude")["name"]
    pinged: list[object] = []

    async def _ping(cfg: object) -> object:
        pinged.append(cfg)
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _ping)
    monkeypatch.setattr(
        "raven.rpc.methods.subagents.acp_snapshot_for", lambda cfg: _menu(name, "own:opus", "platform:opus")
    )
    with pytest.raises(ConfigValidationError, match="has no model 'own:no-such-model'; it offers 2"):
        await subagents_add({"preset": "mirasim_claude", "model": "own:no-such-model"})
    assert pinged == []
    assert not any(e.get("name") == name for e in _stored(config_path))

    await subagents_add({"preset": "mirasim_claude", "model": "platform:opus"})
    assert next(e for e in _stored(config_path) if e["name"] == name)["model"] == "platform:opus"


async def test_add_defaults_name_and_description_to_the_preset(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_add({"preset": "opencode"})
    entry = next(e for e in _stored(config_path) if e["name"] == "OpenCode")
    assert entry["description"]  # the preset's shipped text, not blank


@pytest.mark.parametrize("preset", ["mirasim_claude", "Claude Code-Mira", "Claude Code-Mirasim"])
async def test_add_accepts_every_mira_preset_name(config_path: Path, preset: str) -> None:
    assert await subagents_add({"preset": preset, "force": True}) == {"added": True, "name": "Claude Code-Mira"}
    entry = next(e for e in _stored(config_path) if e["name"] == "Claude Code-Mira")
    assert entry["preset"] == "mirasim_claude"


async def test_add_preserves_the_existing_mirasim_entry(config_path: Path) -> None:
    name = "Claude Code-Mirasim"
    await subagents_add({"preset": "mirasim_claude", "name": name, "force": True})
    before = _stored(config_path)
    with pytest.raises(ConfigValidationError, match="already configured as 'Claude Code-Mirasim'"):
        await subagents_add({"preset": "mirasim_claude", "force": True})
    assert _stored(config_path) == before


async def test_add_refuses_a_legacy_name_held_without_preset_provenance(config_path: Path) -> None:
    """A hand-written row under the preset's old name still holds that name.

    The roster withholds the preset by that rule, and the boot's backfill skips
    it; an add that compared only ``preset`` wrote the preset beside the row.
    """
    from raven.agent.subagent.presets import third_party_subagent_preset

    legacy_name = "Claude Code-Mirasim"
    row = third_party_subagent_preset("mirasim_claude")
    row["name"] = legacy_name
    row.pop("preset", None)
    doc = json.loads(config_path.read_text())
    doc["subagents"]["agents"].append(row)
    config_path.write_text(json.dumps(doc), encoding="utf-8")
    before = _stored(config_path)

    with pytest.raises(ConfigValidationError, match="already configured as 'Claude Code-Mirasim'"):
        await subagents_add({"preset": "mirasim_claude", "force": True})

    assert _stored(config_path) == before


async def test_add_lets_a_legacy_name_with_another_preset_through(config_path: Path) -> None:
    """A row under a Mira preset's old name that names another preset is another agent.

    The roster still offers the preset for that row, so the add must not read the
    shared name as a legacy-name collision.
    """
    from raven.agent.subagent.presets import third_party_subagent_preset

    legacy_name = "Claude Code-Mirasim"
    row = third_party_subagent_preset("pi")
    row["name"] = legacy_name
    doc = json.loads(config_path.read_text())
    doc["subagents"]["agents"].append(row)
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    assert await subagents_add({"preset": "mirasim_claude", "force": True}) == {
        "added": True,
        "name": "Claude Code-Mira",
    }
    stored = {entry["name"]: entry for entry in _stored(config_path)}
    assert stored[legacy_name]["preset"] == "pi"
    assert stored["Claude Code-Mira"]["preset"] == "mirasim_claude"


async def test_mira_add_rechecks_the_legacy_name_after_the_ping(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preset = "mirasim_claude"
    legacy_name = "Claude Code-Mirasim"

    async def ping(cfg):
        await subagents_add({"preset": preset, "name": legacy_name, "force": True})
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", ping)
    with pytest.raises(ConfigValidationError, match="already configured as 'Claude Code-Mirasim'"):
        await subagents_add({"preset": preset})
    assert [row["name"] for row in _stored(config_path) if row.get("preset") == preset] == [legacy_name]


async def test_mira_force_add_rechecks_the_legacy_name_after_model_validation(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forced add still re-reads after model validation, so a concurrent legacy add survives."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    preset = "mirasim_claude"
    name = third_party_subagent_preset(preset)["name"]
    legacy_name = "Claude Code-Mirasim"

    async def handshake(cfg):
        await subagents_add({"preset": preset, "name": legacy_name, "force": True})
        return _menu(name, "platform:opus")

    monkeypatch.setattr("raven.rpc.methods.subagents.acp_snapshot_for", lambda cfg: None)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", handshake)
    with pytest.raises(ConfigValidationError, match="already configured as 'Claude Code-Mirasim'"):
        await subagents_add({"preset": preset, "model": "platform:opus", "force": True})
    assert [row["name"] for row in _stored(config_path) if row.get("preset") == preset] == [legacy_name]


async def test_add_preserves_empty_mcps_and_false_secret_policy(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_add(
        {
            "preset": "opencode",
            "name": "Builder",
            "mcps": [],
            "allow_mcp_secrets": False,
        }
    )
    entry = next(e for e in _stored(config_path) if e["name"] == "Builder")
    assert entry["mcps"] == []
    assert entry["allowMcpSecrets"] is False


def _gate_answers(monkeypatch: pytest.MonkeyPatch) -> list:
    """Let the enable gate pass without reaching the agent, and say who it asked.

    Every kind is pinged now, so a test about what a write *stores* has to stand
    in for the agent or it reaches a real process or a real endpoint -- the
    openai rows in this file point at a live base URL, and one of them answered
    a unit test with HTTP 401 before this existed. A test about the gate itself
    installs its own stub instead.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    asked: list = []

    async def _ok(cfg):
        asked.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _ok)
    return asked


async def test_add_disables_an_openai_preset_that_has_no_key(config_path: Path) -> None:
    # mirothinker ships an empty apiKey. Added enabled, it would be advertised to
    # the model and fail on first dispatch.
    await subagents_add({"preset": "mirothinker", "name": "Deep"})
    entry = next(e for e in _stored(config_path) if e["name"] == "Deep")
    assert entry["enabled"] is False


async def test_add_keeps_an_openai_preset_enabled_when_a_key_is_supplied(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gate_answers(monkeypatch)
    await subagents_add({"preset": "mirothinker", "name": "Deep", "api_key": "sk-live"})
    entry = next(e for e in _stored(config_path) if e["name"] == "Deep")
    assert entry["enabled"] is True


def _as_a_cli_preset(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Make ``subagents_add`` see a ``kind: "cli"`` template, and return it.

    The gate reads ``_PINGED_KINDS``, not the ``acp`` literal, and no shipped
    preset is ``kind: "cli"`` any more -- so without a synthesized template the
    ``cli`` half of that tuple would be unpinned on the add path.
    """
    import raven.rpc.methods.subagents as subagents_mod

    template = {
        "name": "Local",
        "kind": "cli",
        "command": "local -p {prompt}",
        "description": "a local cli agent",
        "enabled": True,
    }
    monkeypatch.setattr(subagents_mod, "third_party_subagent_preset", lambda _name: dict(template))
    return template


async def test_add_proves_a_preset_of_a_pinged_kind_and_lands_it_enabled(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One call, and the row is dispatchable when it returns.

    This test asserted the opposite for one commit (`arrives disabled`, so the
    switch would be the only gated enable path), which turned the page's single
    Connect into add-then-enable: `stageOf` read the added row as configured and
    off, offered Connect again, and only the second click reached the ping. The
    gate belongs on the add for that reason -- the roster's entry criterion for
    these kinds is that the agent answers now, and the add is where the caller
    asked for it.

    `opencode` is an `acp` preset, which is the kind every shipped local preset
    carries today. The `cfg` the gate hands `ping_agent` is captured, because
    what must be proved is the entry this call assembled, not whatever a re-read
    of config would have found under that name.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_add({"preset": "opencode"}) == {"added": True, "name": "OpenCode"}
    entry = next(e for e in _stored(config_path) if e["name"] == "OpenCode")
    assert entry["kind"] in subagents_mod._PINGED_KINDS
    assert entry["enabled"] is True, "one Connect must leave the row dispatchable"
    assert len(seen) == 1
    assert seen[0].command == entry["command"], "the gate must prove the entry this add assembled"


async def test_add_records_the_capabilities_of_an_acp_row_that_answered(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row that answered the ping can be measured, so it is, on the spot.

    Before this the connect proved the agent and recorded nothing: the row it
    landed read "capabilities not recorded -- run a test", stateless (no
    instance, no direct chat) and menuless (no model pill) until someone
    pressed Test or the gateway restarted into the boot backfill.
    """
    import raven.rpc.methods.subagents as subagents_mod

    recorded = []

    async def _record(cfg):
        recorded.append(cfg)
        return None

    monkeypatch.setattr(subagents_mod, "ping_agent", _pings_ok)
    monkeypatch.setattr(subagents_mod, "capabilities_wanted", lambda cfg: True)
    monkeypatch.setattr(subagents_mod, "record_capabilities", _record)

    assert await subagents_add({"preset": "opencode"}) == {"added": True, "name": "OpenCode"}
    assert [c.name for c in recorded] == ["OpenCode"]


async def test_add_does_not_re_measure_a_row_whose_record_is_complete(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import raven.rpc.methods.subagents as subagents_mod

    recorded = []

    async def _record(cfg):
        recorded.append(cfg)

    monkeypatch.setattr(subagents_mod, "ping_agent", _pings_ok)
    monkeypatch.setattr(subagents_mod, "capabilities_wanted", lambda cfg: False)
    monkeypatch.setattr(subagents_mod, "record_capabilities", _record)

    await subagents_add({"preset": "opencode"})
    assert recorded == []


async def test_add_stands_on_the_ping_when_the_capability_record_fails(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent already proved itself; a handshake that fails afterwards is
    logged, not a reason to refuse the connect."""
    import raven.rpc.methods.subagents as subagents_mod

    async def _boom(cfg):
        raise RuntimeError("handshake fell over")

    monkeypatch.setattr(subagents_mod, "ping_agent", _pings_ok)
    monkeypatch.setattr(subagents_mod, "capabilities_wanted", lambda cfg: True)
    monkeypatch.setattr(subagents_mod, "record_capabilities", _boom)

    assert await subagents_add({"preset": "opencode"}) == {"added": True, "name": "OpenCode"}
    assert next(e for e in _stored(config_path) if e["name"] == "OpenCode")["enabled"] is True


async def test_add_proves_a_cli_preset_the_same_way(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    template = _as_a_cli_preset(monkeypatch)

    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    await subagents_add({"preset": "opencode"})
    entry = next(e for e in _stored(config_path) if e["name"] == "Local")
    assert entry["kind"] == "cli"
    assert entry["enabled"] is True
    assert [c.command for c in seen] == [template["command"]]


async def test_a_refused_add_stores_nothing_at_all(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not the row disabled -- no row.

    This is the half of the contract that keeps Connect one verb on the failure
    path too: a stored-but-off row reads as `stageOf` stage `off`, which offers
    Connect a second time for an agent that just refused to answer, and the
    second click would take the *other* branch (`subagents.toggle`). With
    nothing stored the row stays at stage `add`, the reason is toasted, and the
    one thing to do about it is still Connect.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    before = _stored(config_path)

    async def _refuses(cfg):
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_add({"preset": "opencode"})

    assert "sign in" in str(caught.value), "the refusal must carry the agent's own reason"
    assert caught.value.data is not None
    assert "sign in" in caught.value.data["detail"], "the UI reads data.detail, not just the message"
    assert [e for e in _stored(config_path) if e["name"] == "OpenCode"] == [], "a refused add must store no row"
    assert _stored(config_path) == before, "and must leave the rest of the list alone"


async def test_a_refused_add_carries_the_fix_it_names(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page draws the fix from `data.remedy`; `data.detail` stays the sentence.

    Only when the ping named one: a refusal it could not classify must not grow
    a fix the page would then draw in place of the agent's own words.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult
    from raven.agent.subagent.probe_state import Remedy

    async def _named(cfg):
        return PingResult(False, "it is installed but has no usable credential", Remedy("sign_in", "claude auth login"))

    monkeypatch.setattr(subagents_mod, "ping_agent", _named)
    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_add({"preset": "opencode"})
    assert caught.value.data["remedy"] == {"kind": "sign_in", "command": "claude auth login"}
    assert "no usable credential" in caught.value.data["detail"]

    async def _unnamed(cfg):
        return PingResult(False, "connection ended (exit 127)")

    monkeypatch.setattr(subagents_mod, "ping_agent", _unnamed)
    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_add({"preset": "opencode"})
    assert "remedy" not in caught.value.data


async def test_a_refused_add_that_npx_could_not_fetch_carries_the_download_fix(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult
    from raven.agent.subagent.probe_state import Remedy

    command = "npx -y @agentclientprotocol/codex-acp@1.1.14"

    async def _unfetched(cfg):
        return PingResult(False, "npx could not download it (ENOTFOUND)", Remedy("download", command))

    monkeypatch.setattr(subagents_mod, "ping_agent", _unfetched)
    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_add({"preset": "codex"})
    assert caught.value.data["remedy"] == {"kind": "download", "command": command}


async def test_a_refused_add_of_a_cli_preset_stores_nothing_either(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _as_a_cli_preset(monkeypatch)

    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    before = _stored(config_path)

    async def _refuses(cfg):
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError):
        await subagents_add({"preset": "opencode"})

    assert _stored(config_path) == before


async def test_force_adds_a_preset_of_a_pinged_kind_without_a_ping(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same escape hatch as the switch's, and the same strictness: a working
    agent whose provider is briefly down must not be un-addable."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    await subagents_add({"preset": "opencode", "force": True})
    entry = next(e for e in _stored(config_path) if e["name"] == "OpenCode")
    assert entry["enabled"] is True
    assert seen == [], "force must skip the ping entirely, not just tolerate its answer"


async def test_a_truthy_non_boolean_force_does_not_skip_the_add_gate(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`force` is declared a boolean here too, and `"no"` is truthy in Python
    while reading as a refusal to whoever sent it."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _refuses(cfg):
        seen.append(cfg)
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError):
        await subagents_add({"preset": "opencode", "force": "no"})

    assert len(seen) == 1, "a non-boolean force must not skip the ping"
    assert [e for e in _stored(config_path) if e["name"] == "OpenCode"] == []


async def test_add_pings_an_openai_preset_it_is_about_to_enable(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An endpoint answers the same question every other kind does, by answering.

    The free models probe settles whether the endpoint knows the credential, and
    it runs nowhere near this call -- the key being added here has never been
    probed, because it did not exist when the listing last ran. So the gate asks
    the endpoint, like every other kind. The keyless rule is unchanged and is
    what keeps this affordable: that row lands disabled, and a row that is not
    being enabled is never pinged."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    await subagents_add({"preset": "mirothinker", "name": "Keyed", "api_key": "sk-live"})
    await subagents_add({"preset": "mirothinker", "name": "Keyless"})

    stored = {e["name"]: e for e in _stored(config_path)}
    assert stored["Keyed"]["enabled"] is True
    assert stored["Keyless"]["enabled"] is False
    assert [c.name for c in seen] == ["Keyed"], "the keyed add is gated; the keyless one lands disabled unasked"


async def test_a_write_that_lands_during_an_adds_ping_is_not_reverted(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The add's gate has the same await between its read and its write that the
    switch's has, and `set_agents` replaces the whole list -- so writing the
    list read before a ping of up to a minute would silently revert every other
    `subagents.*` write that landed during it, each of which has already
    answered success to its own client."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _hangs_until_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _hangs_until_released)

    adding = asyncio.ensure_future(subagents_add({"preset": "opencode"}))
    await in_flight.wait()
    # Another client, on the ordinary path. It has to be a write that cannot
    # reach the gate itself, or it would block on the very stub this test is
    # holding open: a description changes nothing the agent could answer, so it
    # is never asked. A switch-on would be, now that every kind is.
    assert await subagents_update({"name": "Researcher", "description": "mid-flight"}) == {
        "updated": True,
        "name": "Researcher",
    }
    assert {e["name"]: e.get("description") for e in _stored(config_path)}["Researcher"] == "mid-flight"

    release.set()
    assert await adding == {"added": True, "name": "OpenCode"}

    after = {e["name"]: e for e in _stored(config_path)}
    assert after["OpenCode"].get("enabled") is True, "the added row must survive"
    assert after["Researcher"].get("description") == "mid-flight", (
        "the write made during the ping must survive the add's write"
    )


async def test_add_rejects_a_duplicate_name_without_writing_or_pinging(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A collision is not a readiness question, and the schema keeps the first of
    two rows carrying one name -- so a gate that ran ahead of this refusal would
    ping the *stored* `Coder` and report "did not answer" for what is really a
    name already in use. The write's own refusals come first; only then is the
    agent's quota spent."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    before = _stored(config_path)
    # Surfaced as ConfigValidationError (-32011), not the -32603 internal_error
    # the dispatcher would otherwise turn a bare ValueError into.
    with pytest.raises(ConfigValidationError, match="Coder"):
        await subagents_add({"preset": "opencode", "name": "Coder"})
    assert _stored(config_path) == before
    assert seen == [], "an add the write was always going to refuse must spend nothing"


async def test_add_trims_a_padded_name(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_add({"preset": "opencode", "name": "  Builder  "})
    names = [e["name"] for e in _stored(config_path)]
    assert "Builder" in names
    assert "  Builder  " not in names


async def test_add_rejects_a_whitespace_only_name(config_path: Path) -> None:
    before = _stored(config_path)
    with pytest.raises(ConfigValidationError):
        await subagents_add({"preset": "opencode", "name": "   "})
    assert _stored(config_path) == before


async def test_add_rejects_an_unknown_preset(config_path: Path) -> None:
    with pytest.raises(SubagentNotFoundError):
        await subagents_add({"preset": "no_such_preset"})


async def test_update_renames_and_keeps_the_stored_key_when_blank(config_path: Path) -> None:
    out = await subagents_update({"name": "Researcher", "new_name": "Deep", "api_key": None})
    assert out == {"updated": True, "name": "Deep"}
    entry = next(e for e in _stored(config_path) if e["name"] == "Deep")
    # Blank means keep: the caller never sees the stored key, so it cannot resend it.
    assert entry["apiKey"] == "sk-secret-value"


async def test_update_replaces_the_key_when_one_is_given(config_path: Path) -> None:
    await subagents_update({"name": "Researcher", "api_key": "sk-new"})
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-new"


async def test_update_keeps_the_stored_key_when_it_is_an_empty_string(config_path: Path) -> None:
    await subagents_update({"name": "Researcher", "api_key": ""})
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-secret-value"


async def test_update_keeps_the_stored_key_when_it_is_whitespace_only(config_path: Path) -> None:
    await subagents_update({"name": "Researcher", "api_key": "   "})
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-secret-value"


async def test_update_keeps_the_stored_key_when_it_is_a_tab(config_path: Path) -> None:
    await subagents_update({"name": "Researcher", "api_key": "\t"})
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-secret-value"


async def test_update_leaves_execution_fields_alone(config_path: Path) -> None:
    before = next(e for e in _stored(config_path) if e["name"] == "Coder")
    await subagents_update({"name": "Coder", "description": "new text"})
    after = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert after["command"] == before["command"]
    assert after["description"] == "new text"
    assert after["mcps"] == ["github"]
    assert after["allowMcpSecrets"] is True


async def test_update_can_clear_mcps_and_disable_secret_forwarding(config_path: Path) -> None:
    await subagents_update({"name": "Coder", "mcps": [], "allow_mcp_secrets": False})
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["mcps"] == []
    assert entry["allowMcpSecrets"] is False


async def test_update_rejects_mcp_fields_for_an_openai_agent(config_path: Path) -> None:
    before = _stored(config_path)
    with pytest.raises(ConfigValidationError, match="no tool loop"):
        await subagents_update({"name": "Researcher", "mcps": ["github"]})
    with pytest.raises(ConfigValidationError, match="no tool loop"):
        await subagents_update({"name": "Researcher", "allow_mcp_secrets": True})
    assert _stored(config_path) == before


async def test_update_materializes_a_vendored_mcp_override(
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vendored = ThirdPartyCliSubagentConfig(
        name="Raven-Probe",
        command="raven-probe {prompt_file} {mcp_file}",
        description="shipped",
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda: [vendored],
    )

    out = await subagents_update(
        {
            "name": "Raven-Probe",
            "new_name": "Raven-Probe",
            "mcps": ["github"],
            "allow_mcp_secrets": True,
        }
    )

    assert out == {"updated": True, "name": "Raven-Probe"}
    entry = next(e for e in _stored(config_path) if e["name"] == "Raven-Probe")
    assert entry["command"] == "raven-probe {prompt_file} {mcp_file}"
    assert entry["mcps"] == ["github"]
    assert entry["allowMcpSecrets"] is True


async def test_an_edit_of_a_switched_off_folder_writes_its_whole_entry(
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The switch's stub carries the flag alone, so an edit lands on the folder's
    entry instead. The write reads the list again after the call's awaits and
    finds the stub under the folder's name; merged onto the stub, the edit would
    keep nothing of the folder it was made to."""
    vendored = ThirdPartyCliSubagentConfig(
        name="Raven-Probe",
        command="raven-probe {prompt_file}",
        description="shipped",
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [vendored],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    assert next(e for e in _stored(config_path) if e["name"] == "Raven-Probe").get("switchOnly") is True

    await subagents_update({"name": "Raven-Probe", "description": "edited"})

    entry = next(e for e in _stored(config_path) if e["name"] == "Raven-Probe")
    assert (entry["command"], entry["description"], entry["enabled"]) == ("raven-probe {prompt_file}", "edited", False)


async def test_a_toggle_that_lands_while_a_folder_edit_measures_is_not_undone(
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An edit that has to handshake gives a concurrent write time to land, and the
    re-read exists so that write survives. Turning a discovered folder ON removes
    its stored stub -- the folder governs then -- so this call finds no row under
    the name. Putting the folder's entry back with the pre-await flag would switch
    the agent off again, after the toggle had already answered success."""
    from raven.acp_client.capabilities import AcpEffortChoice, CapabilitySnapshot, snapshot_fingerprint
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    vendored = ThirdPartyAcpSubagentConfig(
        name="Raven-Probe",
        command="raven-probe --acp",
        description="shipped",
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [vendored],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    assert any(e["name"] == "Raven-Probe" and e.get("switchOnly") for e in _stored(config_path))

    async def measure(cfg, **_kw):
        # What the toggle writes while this call awaits: the stub is removed.
        stored = json.loads(config_path.read_text())
        stored["subagents"]["agents"] = [a for a in stored["subagents"]["agents"] if a["name"] != "Raven-Probe"]
        config_path.write_text(json.dumps(stored))
        return CapabilitySnapshot(
            agent="Raven-Probe",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="connected",
            measured_at_ms=11,
            effort_choices=(AcpEffortChoice(value="high", name="High"),),
            effort_option="effort",
        )

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", measure)

    await subagents_update({"name": "Raven-Probe", "effort": "high"})

    entry = next(e for e in _stored(config_path) if e["name"] == "Raven-Probe")
    assert entry["effort"] == "high", "the edit the reader asked for is stored"
    assert entry["enabled"] is True, "and the toggle that turned the folder on is not undone by it"


async def test_a_vendored_override_cannot_be_renamed(
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vendored = ThirdPartyCliSubagentConfig(
        name="Raven-Probe",
        command="raven-probe {prompt_file} {mcp_file}",
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda: [vendored],
    )

    with pytest.raises(ConfigFieldReadonlyError, match="cannot be renamed"):
        await subagents_update({"name": "Raven-Probe", "new_name": "Renamed"})


async def test_update_rejects_an_unknown_name(config_path: Path) -> None:
    with pytest.raises(SubagentNotFoundError):
        await subagents_update({"name": "nope", "description": "x"})


async def test_update_rejects_a_rename_onto_an_existing_name(config_path: Path) -> None:
    # Surfaced as ConfigValidationError (-32011) with the real reason, not the
    # -32603 internal_error a bare duplicate-name ValueError would become.
    with pytest.raises(ConfigValidationError, match="Coder"):
        await subagents_update({"name": "Researcher", "new_name": "Coder"})


async def test_update_trims_a_padded_new_name(config_path: Path) -> None:
    await subagents_update({"name": "Coder", "new_name": "  Renamed  "})
    names = [e["name"] for e in _stored(config_path)]
    assert "Renamed" in names
    assert "  Renamed  " not in names


async def test_update_rejects_a_whitespace_only_new_name(config_path: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await subagents_update({"name": "Coder", "new_name": "   "})
    names = [e["name"] for e in _stored(config_path)]
    assert "Coder" in names


async def test_update_clearing_the_description_reverts_to_the_preset_default(config_path: Path) -> None:
    # Coder is a "claude_code" preset entry whose stored description ("coding")
    # was overridden at add-time; blanking it must fall back to the preset's
    # shipped text, exactly like add does, not store an empty string.
    from raven.agent.subagent.presets import third_party_subagent_preset

    await subagents_update({"name": "Coder", "description": "   "})
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["description"] == third_party_subagent_preset("claude_code")["description"]
    assert entry["description"]


async def test_update_clearing_a_mira_description_uses_the_shipped_text_when_no_roster_is_available(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.presets import third_party_subagent_preset

    row = third_party_subagent_preset("mirasim_claude")
    row["description"] = "custom text"
    doc = json.loads(config_path.read_text())
    doc["subagents"]["agents"].append(row)
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    monkeypatch.setattr(mp, "_SNAPSHOT", None)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", time.monotonic())
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: (_ for _ in ()).throw(AssertionError("must not fetch")))

    await subagents_update({"name": "Claude Code-Mira", "description": "   "})
    entry = next(e for e in _stored(config_path) if e["name"] == "Claude Code-Mira")
    assert entry["description"] == "Anthropic's agentic coding tool, run through Mira."


async def test_update_clearing_a_dynamic_mira_description_keeps_the_stored_text_offline(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    row = {
        "name": "Acme-Mira",
        "preset": "mirasim_acme",
        "kind": "acp",
        "command": f"{sys.executable} -P -m raven.acp.mirasim --agent acme",
        "description": "Acme's agent, run through Mira.",
        "enabled": True,
    }
    doc = json.loads(config_path.read_text())
    doc["subagents"]["agents"].append(row)
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    monkeypatch.setattr(mp, "_SNAPSHOT", None)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", time.monotonic())
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: (_ for _ in ()).throw(AssertionError("must not fetch")))

    await subagents_update({"name": "Acme-Mira", "description": ""})
    entry = next(e for e in _stored(config_path) if e["name"] == "Acme-Mira")
    assert entry["description"] == "Acme's agent, run through Mira."


async def test_update_clearing_the_description_with_no_preset_blanks_it(config_path: Path) -> None:
    # A hand-written entry (no `preset` provenance) has no default to fall back
    # to, so clearing it must actually clear it.
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append(
        {"name": "Handwritten", "kind": "cli", "command": "cat", "description": "custom text", "enabled": True}
    )
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    await subagents_update({"name": "Handwritten", "description": ""})
    entry = next(e for e in _stored(config_path) if e["name"] == "Handwritten")
    assert entry["description"] == ""


async def test_update_whole_entry_validation_failure_does_not_leak_the_api_key(config_path: Path, monkeypatch) -> None:
    # A corrupt on-disk section that fails schema validation as a whole entry
    # (not just a rejected field) makes pydantic's str(ValidationError) embed the
    # entire offending dict via its `input_value=...` diagnostic - including a
    # plaintext apiKey. Neither the raised error's message nor its `data` may
    # contain the key or the substring "input_value".
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append({"name": "Y", "kind": "openai", "apiKey": "sk-CANARY-B"})
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ConfigValidationError) as excinfo:
        await subagents_list({})

    exc = excinfo.value
    blob = f"{exc.message} {exc.detail} {json.dumps(exc.data or {})}"
    assert "sk-CANARY-B" not in blob
    assert "input_value" not in blob


async def test_update_reproves_a_live_row_whose_credential_changed(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key swapped under a row that is already on is a connect nobody gated.

    The row goes on serving dispatches with a credential nothing has tried, so
    the first real task is what discovers a typo. The update asks the same
    question the switch asks, and a refusal leaves the stored key alone --
    otherwise the refusal would still have taken the working key away.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    asked = _gate_answers(monkeypatch)
    await subagents_toggle({"name": "Researcher", "enabled": True})
    asked.clear()

    async def _refuse(cfg):
        asked.append(cfg)
        return PingResult(False, 'HTTP 401: {"error":"invalid api key"}')

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuse)

    with pytest.raises(subagents_mod.SubagentNotReadyError):
        await subagents_update({"name": "Researcher", "api_key": "sk-wrong"})

    assert [c.name for c in asked] == ["Researcher"]
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-secret-value", "a refused update must leave the working key on disk"


async def test_update_reproves_a_live_row_whose_model_changed(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half of the same question: an agent need not still serve the
    model it is asked for, and the row would carry the new name until something
    ran. Only an acp row reaches this -- an openai row's model is fixed, and a
    built-in one is this process, which the gate never asks.
    """
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.config.schema import SubagentsConfig

    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append(
        {"name": "Coded", "kind": "acp", "command": "coded acp", "description": "d", "enabled": True, "model": "v/m"}
    )
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    store_path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: store_path)
    cfg = next(c for c in SubagentsConfig(agents=raw["subagents"]["agents"]).agents if c.name == "Coded")
    SnapshotStore(path=store_path).record(
        CapabilitySnapshot(
            agent="Coded",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="",
            measured_at_ms=1,
            agent_name="other-agent",
            model_choices=(
                AcpModelChoice(value="v/m", name="M", group="V"),
                AcpModelChoice(value="v/m2", name="M2", group="V"),
            ),
        )
    )

    asked = _gate_answers(monkeypatch)
    await subagents_update({"name": "Coded", "model": "v/m2"})

    assert [c.name for c in asked] == ["Coded"]
    entry = next(e for e in _stored(config_path) if e["name"] == "Coded")
    assert entry["model"] == "v/m2"


async def test_update_asks_nothing_when_neither_credential_nor_model_moved(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit that cannot change what the agent answers is not worth a call.

    Re-sending the same key counts as not moving: the sheet posts what is in the
    field, so an unchanged form would otherwise spend one on every save.
    """
    asked = _gate_answers(monkeypatch)
    await subagents_toggle({"name": "Researcher", "enabled": True})
    asked.clear()

    await subagents_update({"name": "Researcher", "description": "new words"})
    await subagents_update({"name": "Researcher", "api_key": "sk-secret-value"})

    assert asked == [], "neither a description nor an unchanged key reaches the agent"


async def test_update_asks_nothing_of_a_row_that_is_switched_off(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is serving dispatches, and switching it on is already gated, so
    asking here would spend a second call to learn the same thing."""
    asked = _gate_answers(monkeypatch)

    await subagents_update({"name": "Researcher", "api_key": "sk-new"})

    assert asked == [], "an off row is proved by the switch that turns it on"
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["apiKey"] == "sk-new"


async def test_toggle_flips_enabled(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _gate_answers(monkeypatch)
    assert await subagents_toggle({"name": "Researcher", "enabled": True}) == {"enabled": True}
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["enabled"] is True


async def test_toggling_a_discovered_folder_writes_it_into_the_registry(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A discovered row has no config entry, so the switch has nowhere to live.

    It gets one: the same list, the same ``enabled`` field every other agent's
    switch is written to. Before this, the one verb the page offers for these
    rows answered "no configured sub-agent named ...".
    """
    from raven.config.schema import ThirdPartyCliSubagentConfig

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )

    assert await subagents_toggle({"name": "Raven-Probe", "enabled": False}) == {"enabled": False}

    stored = next(e for e in _stored(config_path) if e["name"] == "Raven-Probe")
    assert stored["enabled"] is False
    # And it is a switch, not a definition: no launcher copied out of the
    # manifest, because a copy outlives the manifest it was taken from. The
    # folder still defines the agent; this row only says "not this one".
    assert stored["command"] == ""
    assert stored["switchOnly"] is True


async def test_switching_a_discovered_folder_back_on_drops_its_switch_row(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On removes the row rather than storing ``enabled: true``.

    For a discovered folder, no row IS the answer: the folder governs, and a
    stored row wins whole over the discovered one. A row saying true would
    outlive its folder and override a later readiness failure, which is a name
    that cannot start back on the dispatch roster.
    """
    from raven.config.schema import ThirdPartyCliSubagentConfig

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    assert any(e["name"] == "Raven-Probe" for e in _stored(config_path))

    # The fixture's command cannot really answer one; the gate must still run
    # for real against the row it composes, so only the live call is stubbed.
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}

    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_switching_a_discovered_folder_on_with_no_row_writes_nothing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to remove and nothing to write: the folder already says yes, or
    says no through its readiness, and either way that is the answer."""
    from raven.config.schema import ThirdPartyCliSubagentConfig

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}

    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_enabling_a_discovered_folder_for_the_first_time_pings_its_own_command(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No stored row exists yet -- the first-time-enable shape the feature
    exists for. Composing the gate from a fresh disk read instead of this
    call's own ``entries`` found nothing and raised ``SubagentNotFoundError``
    before a ping ever ran; this asserts the ping runs, and runs against the
    folder's own command, by capturing the ``cfg`` the gate actually hands it."""
    from raven.config.schema import ThirdPartyCliSubagentConfig

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )

    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}
    assert len(seen) == 1
    assert seen[0].command == "/tmp/py /tmp/raven-probe/run.py"


async def test_re_enabling_a_switched_off_discovered_folder_pings_its_real_command(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off writes a stub with ``command: ""``. Composing the gate from a fresh
    disk read instead of this call's own ``entries`` still saw that stub after
    the toggle-on had already dropped it in memory, so the gate pinged an empty
    command and could never pass. This asserts the ping receives the folder's
    real command instead, by capturing the ``cfg`` the gate actually hands it."""
    from raven.config.schema import ThirdPartyCliSubagentConfig

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    assert any(e["name"] == "Raven-Probe" for e in _stored(config_path)), "off must write the stub this test relies on"

    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}
    assert len(seen) == 1
    assert seen[0].command == "/tmp/py /tmp/raven-probe/run.py"


async def test_switching_on_keeps_a_row_nobody_marked_as_a_switch(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored row that the switch did not write -- an ``install.py`` entry, a
    hand edit -- is somebody's real override, and the switch may not delete it.

    Provenance decides, not a comparison with the discovered entry: a manifest
    that has moved on leaves a switch row differing in fields nobody chose.
    """
    from raven.config.schema import ThirdPartyCliSubagentConfig
    from raven.config.update_subagents import set_agents

    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command="/tmp/py /tmp/raven-probe/run.py", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )
    # What install.py writes: a complete entry, and no switch marker on it.
    set_agents(
        [
            *_stored(config_path),
            {"name": "Raven-Probe", "kind": "cli", "command": "/opt/mine/run.py", "enabled": False},
        ],
        config_path=config_path,
    )

    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True, "force": True}) == {"enabled": True}

    rows = [e for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    assert len(rows) == 1
    assert rows[0]["enabled"] is True
    assert rows[0]["command"] == "/opt/mine/run.py"


async def test_a_drifted_switch_row_cannot_override_the_folder_it_names(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switch a folder off at v1, upgrade the folder to v2, and the stored copy
    no longer matches what was discovered.

    Two things hold it. The row carries provenance, so switching back on still
    drops it; and while it is stored, the merge reads only its flag, so v2's own
    fields are what the roster sees.
    """
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig

    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    v1 = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command=f"{sys.executable} {launcher}", description="v1", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [v1],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})

    # The folder upgrades: a new description, and it is not ready this time.
    v2 = v1.model_copy(update={"description": "v2", "enabled": False})
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    merged = merge_product_seeds(stored, [v2])
    assert [(r.name, r.description, r.enabled) for r in merged] == [("Raven-Probe", "v2", False)]

    # And the switch still knows the row is its own, drift or no drift.
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [v2],
    )
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}
    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_a_switch_row_that_lost_its_marker_is_still_only_a_flag(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raven too old to know the marker accepts the row, drops the field, and
    persists it without one on its next rewrite of this list -- so provenance
    cannot be the only thing holding the switch apart from a real override.

    A row that is the discovered entry with nothing but its flag changed carries
    no information beyond that flag whoever wrote it, so it is read as a switch
    too: the merge takes only the flag, and switching the folder back on removes
    the row.
    """
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig
    from raven.config.update_subagents import set_agents

    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    discovered = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command=f"{sys.executable} {launcher}", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [discovered],
    )
    # What the downgrade leaves behind: the copy, no marker, and `enabled: true`
    # -- which is what an older raven's own switch wrote into the row. The flag
    # has to be true for this to test anything: with the copy off, an override
    # and an overlay both answer "disabled" and the assertion cannot fail.
    set_agents(
        [
            *_stored(config_path),
            {
                "name": "Raven-Probe",
                "kind": "cli",
                "command": f"{sys.executable} {launcher}",
                "enabled": True,
            },
        ],
        config_path=config_path,
    )
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    assert stored and stored[0].switch_only is False, "the row under test must carry no marker"

    # The folder stops being ready. An override would carry its own true through;
    # a switch may only take a row out, never put an unstartable one back.
    not_ready = discovered.model_copy(update={"enabled": False})
    merged = merge_product_seeds(stored, [not_ready])
    assert [(r.name, r.enabled) for r in merged] == [("Raven-Probe", False)]

    # And the switch still knows the row for what it is, marker or no marker.
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True, "force": True}) == {"enabled": True}
    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_a_switch_row_survives_an_older_rewrite_and_a_folder_upgrade(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shape a rollback actually has. A bundled folder travels with the raven
    that ships it, so going back a version and forward again drops the row's
    marker (an older build ignores the field and rewrites the list without it)
    *and* moves the manifest on. A row that had copied the manifest then looks
    exactly like somebody's override of a folder that has changed.

    The switch row declares no launcher, which is a field every version keeps and
    which says nothing about the folder, so neither half of that can disguise it.
    """
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig
    from raven.config.update_subagents import set_agents

    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    v1 = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command=f"{sys.executable} {launcher}", description="v1", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [v1],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})

    # The older build's rewrite: every field it knows, and the marker gone. Its
    # own switch also wrote `enabled: true` before the upgrade.
    kept = [e for e in _stored(config_path) if e["name"] != "Raven-Probe"]
    set_agents(
        [*kept, {"name": "Raven-Probe", "kind": "cli", "command": "", "enabled": True}],
        config_path=config_path,
    )
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    assert stored and stored[0].switch_only is False, "the row under test must carry no marker"

    # And the folder upgrades: new description, and not ready this time.
    v2 = v1.model_copy(update={"description": "v2", "enabled": False})
    merged = merge_product_seeds(stored, [v2])
    assert [(r.name, r.description, r.enabled) for r in merged] == [("Raven-Probe", "v2", False)]

    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [v2],
    )
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": True}
    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_an_openai_row_is_not_mistaken_for_a_switch(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An openai agent declares no command at all. Reading that as an empty one
    made every such row look like a switch for a folder, and the merge dropped
    it: the fixture roster lost `Researcher` entirely."""
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyOpenAISubagentConfig

    row = ThirdPartyOpenAISubagentConfig(
        name="Researcher", kind="openai", base_url="https://api.example/v1", model="m", enabled=True
    )
    assert not hasattr(row, "command")

    assert [r.name for r in merge_product_seeds([row], [])] == ["Researcher"]


async def test_an_orphaned_stub_can_never_be_an_agent(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last way round: an older rewrite takes the marker off a switch stub,
    and then the folder it named goes. Nothing left says "switch", and the row
    names no launcher -- so it must not be dispatchable, and asking to enable it
    must not write a yes the roster would have to overrule.
    """
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig
    from raven.config.update_subagents import set_agents

    orphan = {"name": "Raven-Probe", "kind": "cli", "command": "", "enabled": True}
    set_agents(
        [*[e for e in _stored(config_path) if e["name"] != "Raven-Probe"], orphan],
        config_path=config_path,
    )
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    assert stored and stored[0].switch_only is False and stored[0].enabled is True

    # Carried through, because deleting a row nobody asked to delete is not the
    # merge's business -- but never enabled, because there is nothing to run.
    merged = merge_product_seeds(stored, [])
    assert [(r.name, r.enabled) for r in merged] == [("Raven-Probe", False)]

    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [],
    )
    assert await subagents_toggle({"name": "Raven-Probe", "enabled": True}) == {"enabled": False}
    row = next(e for e in _stored(config_path) if e["name"] == "Raven-Probe")
    assert row["enabled"] is False


async def test_an_empty_command_alone_is_not_a_switch(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An acp row is allowed to carry an empty command, and one may exist for a
    name no folder has anything to do with. Reading that as a switch dropped a
    configured agent from the roster."""
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    row = ThirdPartyAcpSubagentConfig.model_validate({"name": "startup", "kind": "acp", "command": ""})

    # Nothing discovered under that name: the row is the only thing there is.
    assert [r.name for r in merge_product_seeds([row], [])] == ["startup"]


async def test_a_switch_row_for_a_folder_that_is_gone_drops_out(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing discovered under that name means the switch is a switch for
    nothing: it leaves the roster rather than standing in as an agent."""
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig

    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    row = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command=f"{sys.executable} {launcher}", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [row],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]

    assert merge_product_seeds(stored, []) == []


async def test_a_folder_switched_on_still_obeys_its_own_readiness(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Driven through the merge that decides the roster.

    A stored ``enabled: true`` for a discovered folder wins whole over the
    discovered row, so it overrode a later readiness failure and put a name that
    cannot start back where the dispatching model reads. With the switch row
    dropped instead, the folder's verdict is the only one there is.
    """
    import sys

    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyCliSubagentConfig

    # A command whose absolute tokens all exist. With a made-up path the merge
    # skips the stored row as a stale launcher and the assertion below holds
    # whatever the switch wrote -- an assertion that cannot fail.
    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    ready = ThirdPartyCliSubagentConfig(
        name="Raven-Probe", kind="cli", command=f"{sys.executable} {launcher}", enabled=True
    )
    monkeypatch.setattr(
        "raven.agent.subagent.vendored_agents.discover_product_rows",
        lambda root=None: [ready],
    )
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_toggle({"name": "Raven-Probe", "enabled": True})

    # The venv breaks, or the launcher goes: discovery reports the row disabled.
    not_ready = ready.model_copy(update={"enabled": False})
    stored = [
        ThirdPartyCliSubagentConfig.model_validate(e)
        for e in _stored(config_path)
        if e.get("kind", "cli") == "cli" and e.get("name") == "Raven-Probe"
    ]
    merged = merge_product_seeds(stored, [not_ready])

    assert [(row.name, row.enabled) for row in merged] == [("Raven-Probe", False)]


async def test_a_fork_era_off_survives_the_folders_move_to_acp(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shape every upgraded install's real "no" is in.

    A fork-era ``install.py`` wrote a complete cli row, so the toggle's off
    landed on that full definition, not on a stub. When the folder then declares
    acp, the merge calls the row stale -- and dropping it whole took the
    operator's off with it, turning the toggle into a silent no-op on exactly
    the installs that had one.
    """
    from raven.agent.subagent.vendored_agents import merge_product_seeds
    from raven.config.schema import ThirdPartyAcpSubagentConfig
    from raven.config.update_subagents import set_agents

    launcher = config_path.parent / "run.py"
    launcher.write_text("")
    set_agents(
        [
            *_stored(config_path),
            {
                "name": "Raven-Probe",
                "kind": "cli",
                "command": f"{sys.executable} {launcher} --prompt-file {{prompt_file}}",
                "description": "the complete row a fork-era install.py wrote",
                "enabled": True,
            },
        ],
        config_path=config_path,
    )

    assert await subagents_toggle({"name": "Raven-Probe", "enabled": False}) == {"enabled": False}

    # The upgrade moves the folder to acp; discovery now declares the new kind.
    v2 = ThirdPartyAcpSubagentConfig(name="Raven-Probe", command=f"{sys.executable} {launcher}", enabled=True)
    stored = [ThirdPartyCliSubagentConfig.model_validate(e) for e in _stored(config_path) if e["name"] == "Raven-Probe"]
    merged = merge_product_seeds(stored, [v2])

    assert [(r.name, r.kind, r.enabled) for r in merged] == [("Raven-Probe", "acp", False)]


async def test_enabling_a_local_agent_runs_a_ping_and_refuses_a_failure(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch answers what is true, the way it already does for a row with
    no launcher: a yes the roster would have to overrule is not written."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    # The fixture's Coder starts enabled; disable it first so a refusal that
    # left the flag untouched is distinguishable from one that never fired.
    await subagents_toggle({"name": "Coder", "enabled": False})

    async def _refuses(cfg):
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_toggle({"name": "Coder", "enabled": True})

    assert "sign in" in str(caught.value), "the refusal must carry the agent's own reason"
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["enabled"] is not True, "a refused enable must not be written"


async def test_a_ping_refusal_carries_its_reason_in_data_detail(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dispatcher only synthesizes `data={"detail": ...}` when a handler
    passes no `data` of its own, so a handler that passes a custom `data`
    without a `detail` key drops the human-readable reason from the wire --
    the same trap `subagents_build`'s `SubagentNotFoundError` raise documents
    and avoids a few lines below this one. `str(caught.value)` is not enough
    to prove this: the message argument survives either way, only `data` is
    at risk."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    await subagents_toggle({"name": "Coder", "enabled": False})

    async def _refuses(cfg):
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError) as caught:
        await subagents_toggle({"name": "Coder", "enabled": True})

    assert caught.value.data is not None
    assert "sign in" in caught.value.data["detail"], "the UI reads data.detail, not just the message"


async def test_enabling_a_local_agent_succeeds_when_the_ping_answers(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    async def _answers(cfg):
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _answers)

    assert await subagents_toggle({"name": "Coder", "enabled": True}) == {"enabled": True}
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["enabled"] is True


def _a_shell_that_can_change(monkeypatch: pytest.MonkeyPatch, path: str) -> dict[str, str]:
    """The login shell, as a dict a test edits the way a terminal edits ~/.zshrc.

    Everything above the shell is real -- the memo, the refresh, and the
    connect's own call to it, which `_skip_live_probes` cut off and this wires
    back. The memo starts as the capture taken at start.
    """
    import raven.agent.subagent.backends.env as env_mod
    import raven.rpc.methods.subagents as subagents_mod

    shell = {"PATH": path}
    monkeypatch.setattr(env_mod, "_LOGIN_ENV", dict(shell))
    monkeypatch.setattr(env_mod, "_LOGIN_ENV_FAILED", False)
    monkeypatch.setattr(env_mod, "_capture", lambda *, consequence: dict(shell))
    monkeypatch.setattr(subagents_mod, "_read_the_shell_again", _read_the_shell_again)
    return shell


async def test_a_connect_pressed_again_launches_with_the_shell_as_it_is_now(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fix made in the shell's rc reaches the agent on the next Connect, not the next restart.

    Some of what a refused connect names is fixed in a terminal: a Node too old
    for the agent swapped with nvm, a proxy exported in ~/.zshrc. Every spawn
    read the login shell as this process captured it at start, so the Connect
    pressed after the fix launched the agent as before and failed as before.
    An endpoint launches nothing, so its connect runs no shell.
    """
    import raven.agent.subagent.backends.env as env_mod
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    shell = _a_shell_that_can_change(monkeypatch, "/opt/node18/bin")
    launched_with: list[tuple[str, str]] = []

    async def _answers(cfg):
        launched_with.append((cfg.name, env_mod.login_shell_env()["PATH"]))
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _answers)
    await subagents_toggle({"name": "Coder", "enabled": False})

    shell["PATH"] = "/opt/node20/bin"
    await subagents_toggle({"name": "Coder", "enabled": True})
    assert launched_with == [("Coder", "/opt/node20/bin")], "the connect launched from the capture taken at start"

    shell["PATH"] = "/opt/node22/bin"
    await subagents_toggle({"name": "Researcher", "enabled": True})
    assert launched_with[-1] == ("Researcher", "/opt/node20/bin"), "an endpoint's connect ran the shell"


async def test_a_test_launches_with_the_shell_as_it_is_now(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test is the other press that follows a fix, so it reads the shell again the same way."""
    import raven.agent.subagent.backends.env as env_mod
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import TestResult

    shell = _a_shell_that_can_change(monkeypatch, "/opt/node18/bin")
    launched_with: list[str] = []

    async def fake_run_test(cfg, *, source):
        launched_with.append(env_mod.login_shell_env()["PATH"])
        return TestResult(cfg.name, source, "cli", True, "the agent ran and replied", "PONG", 1)

    monkeypatch.setattr(subagents_mod, "run_test", fake_run_test)
    shell["PATH"] = "/opt/node20/bin"
    assert (await subagents_test({"name": "Coder", "source": "config"}))["ok"] is True
    assert launched_with == ["/opt/node20/bin"]


async def test_an_openai_agent_is_asked_to_answer_before_it_switches_on(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An endpoint is asked the same question every other kind is, by answering.

    It was exempt once, on the grounds that the free models probe had settled
    its credential; that probe runs on the listing and on an explicit test, and
    never on this path, so the key a switch is about to put to work may never
    have been tried. The fixture's Researcher row is `kind: "openai"`."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_toggle({"name": "Researcher", "enabled": True}) == {"enabled": True}
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["enabled"] is True
    assert [c.name for c in seen] == ["Researcher"], "switching an endpoint on asks it to answer, like every other kind"


async def test_force_switches_a_local_agent_on_despite_no_test(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A working agent whose provider is briefly down must not be un-switchable."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_toggle({"name": "Coder", "enabled": True, "force": True}) == {"enabled": True}
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["enabled"] is True
    assert seen == [], "force must skip the ping entirely, not just tolerate its answer"


async def test_a_truthy_non_boolean_force_does_not_skip_the_gate(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`force` is declared a boolean and is the one documented way past the gate.
    `"no"` -- which a client could plausibly send -- is truthy in Python while
    reading as a refusal to whoever sent it, so only a real boolean opens it."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    await subagents_toggle({"name": "Coder", "enabled": False})
    seen = []

    async def _refuses(cfg):
        seen.append(cfg)
        return PingResult(False, "Internal error: You need to sign in to use this model.")

    monkeypatch.setattr(subagents_mod, "ping_agent", _refuses)

    with pytest.raises(subagents_mod.SubagentNotReadyError):
        await subagents_toggle({"name": "Coder", "enabled": True, "force": "no"})

    assert len(seen) == 1, "a non-boolean force must not skip the ping"
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["enabled"] is not True


async def test_switching_a_local_agent_off_needs_no_test(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate is on the yes. Off is always allowed, or a broken agent could
    not be switched off."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    seen = []

    async def _capture(cfg):
        seen.append(cfg)
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _capture)

    assert await subagents_toggle({"name": "Coder", "enabled": False}) == {"enabled": False}
    entry = next(e for e in _stored(config_path) if e["name"] == "Coder")
    assert entry["enabled"] is False
    assert seen == [], "switching off must never ping"


async def test_a_write_that_lands_during_the_ping_window_is_not_reverted(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate's await sits between reading the agent list and writing it back.

    `set_agents` replaces the whole list, so writing the list that was read
    before a ping of up to a minute silently reverts every other
    `subagents.*` write that landed during it -- and the clobbered call has
    already answered success to its own client. The server dispatches each
    frame in its own task, so a second write really does run inside that window.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    await subagents_toggle({"name": "Coder", "enabled": False})
    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _hangs_until_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _hangs_until_released)

    pinged = asyncio.ensure_future(subagents_toggle({"name": "Coder", "enabled": True}))
    await in_flight.wait()
    # Another client, on the ordinary path. It has to be a write that cannot
    # reach the gate itself, or it would block on the very stub this test is
    # holding open: a description changes nothing the agent could answer, so it
    # is never asked. A switch-on would be, now that every kind is.
    assert await subagents_update({"name": "Researcher", "description": "mid-flight"}) == {
        "updated": True,
        "name": "Researcher",
    }
    mid = {e["name"]: e.get("description") for e in _stored(config_path)}
    assert mid["Researcher"] == "mid-flight", "the concurrent write must reach disk"

    release.set()
    assert await pinged == {"enabled": True}

    after = {e["name"]: e for e in _stored(config_path)}
    assert after["Coder"].get("enabled") is True, "the pinged toggle's own write must survive"
    assert after["Researcher"].get("description") == "mid-flight", (
        "the write made during the ping must survive the toggle's write"
    )


async def test_a_write_that_lands_during_an_updates_ping_is_not_reverted(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-key gate opens the window the switch and the add both close.

    `subagents.update` reads the agent list, mutates one row inside it, and
    writes the whole list back. A changed key on a live row now sends a prompt
    in between, for up to a minute, which puts this handler in exactly the
    position the other two re-read to escape: the list it writes is the list it
    read, so every other `subagents.*` write that landed during the ping is
    reverted, after that call already answered success to its own client.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    _gate_answers(monkeypatch)
    assert await subagents_toggle({"name": "Researcher", "enabled": True}) == {"enabled": True}

    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _hangs_until_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _hangs_until_released)

    pinged = asyncio.ensure_future(subagents_update({"name": "Researcher", "api_key": "sk-rotated"}))
    await in_flight.wait()
    # A description carries nothing the agent could answer, so this write is
    # never gated -- which is what lets it run while the gate is held open.
    assert await subagents_update({"name": "Coder", "description": "mid-flight"}) == {
        "updated": True,
        "name": "Coder",
    }
    mid = {e["name"]: e.get("description") for e in _stored(config_path)}
    assert mid["Coder"] == "mid-flight", "the concurrent write must reach disk"

    release.set()
    assert await pinged == {"updated": True, "name": "Researcher"}

    after = {e["name"]: e for e in _stored(config_path)}
    assert after["Researcher"].get("apiKey") == "sk-rotated", "the pinged update's own write must survive"
    assert after["Coder"].get("description") == "mid-flight", (
        "the write made during the ping must survive the update's write"
    )


async def test_a_write_to_the_same_row_during_an_updates_ping_is_not_reverted(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-reading the list is not enough: the row itself has to be re-read too.

    Carrying this call's own row across the ping is what keeps its change,
    and carrying it *whole* is what loses everybody else's -- the copy was
    taken before the await, so every field another call wrote to this row in
    between is restored to what it was. The neighbouring test cannot see it:
    it edits a different row, which is the half a fresh list read already
    fixes.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    _gate_answers(monkeypatch)
    assert await subagents_toggle({"name": "Researcher", "enabled": True}) == {"enabled": True}

    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _hangs_until_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _hangs_until_released)

    pinged = asyncio.ensure_future(subagents_update({"name": "Researcher", "api_key": "sk-rotated"}))
    await in_flight.wait()
    assert await subagents_update({"name": "Researcher", "description": "mid-flight"}) == {
        "updated": True,
        "name": "Researcher",
    }

    release.set()
    assert await pinged == {"updated": True, "name": "Researcher"}

    after = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert after.get("apiKey") == "sk-rotated", "the pinged update's own field must survive"
    assert after.get("description") == "mid-flight", "a field written to this same row during the ping must survive too"


async def test_an_update_refuses_a_row_removed_while_it_was_being_proved(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row deleted during the ping has nothing left to merge onto.

    Re-reading the list is what makes this reachable: the row this call read
    is no longer in it. Appending the pre-await copy would resurrect an entry
    somebody removed, and answering success would say a change landed on a row
    that is gone -- so the call refuses instead, under the error its published
    contract already declares.
    """
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult

    _gate_answers(monkeypatch)
    assert await subagents_toggle({"name": "Researcher", "enabled": True}) == {"enabled": True}

    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _hangs_until_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _hangs_until_released)

    pinged = asyncio.ensure_future(subagents_update({"name": "Researcher", "api_key": "sk-rotated"}))
    await in_flight.wait()
    assert await subagents_remove({"name": "Researcher"}) == {"removed": True}

    release.set()
    with pytest.raises(SubagentNotFoundError, match="renamed or removed"):
        await pinged
    assert all(e["name"] != "Researcher" for e in _stored(config_path)), "the removal must stand"


async def test_toggle_still_refuses_a_name_nothing_knows(config_path: Path) -> None:
    """The materializing branch must not turn an unknown name into a success."""
    with pytest.raises(SubagentNotFoundError):
        await subagents_toggle({"name": "Nobody", "enabled": True})


async def test_remove_deletes_the_entry(config_path: Path) -> None:
    assert await subagents_remove({"name": "Coder"}) == {"removed": True}
    assert all(e["name"] != "Coder" for e in _stored(config_path))


async def test_remove_reports_false_for_an_unknown_name(config_path: Path) -> None:
    assert await subagents_remove({"name": "nope"}) == {"removed": False}


async def test_a_mutation_hot_applies_to_the_live_loop(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _gate_answers(monkeypatch)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    await subagents_toggle({"name": "Researcher", "enabled": True}, agent_loop_factory=lambda: _Loop())
    assert len(applied) == 1
    assert [c.name for c in applied[0]] == ["Coder", "Researcher"]


async def test_a_mutation_without_a_live_loop_still_writes(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _gate_answers(monkeypatch)
    # The demo runner has no loop; a missing loop is not an error.
    await subagents_toggle({"name": "Researcher", "enabled": True}, agent_loop_factory=lambda: None)
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["enabled"] is True


async def test_a_write_re_reads_the_file_first(config_path: Path) -> None:
    # The gateway may have written between the overlay's list call and this
    # mutation; the mutation must not resurrect the stale list it was rendered
    # from. Simulate a concurrent add, then toggle an unrelated agent.
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append({"name": "Sneaky", "kind": "cli", "command": "cat", "enabled": True})
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    await subagents_toggle({"name": "Coder", "enabled": False})
    names = [e["name"] for e in _stored(config_path)]
    assert "Sneaky" in names, "a concurrent write was clobbered"


async def test_test_records_a_verdict_for_a_configured_agent(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "cli", True, "the agent ran and replied", "PONG", 42)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    out = await subagents_test({"name": "Coder", "source": "config"})
    assert out["ok"] is True
    assert out["reply"] == "PONG"
    assert out["elapsed_ms"] == 42
    assert out["cancelled"] is False

    # The verdict is persisted, so it survives closing the overlay.
    rows = (await subagents_list({}))["rows"]
    coder = next(r for r in rows if r["name"] == "Coder")
    assert coder["last_test_ok"] is True


async def test_a_failed_test_s_fix_reaches_the_row(config_path: Path, monkeypatch) -> None:
    """The row carries the fix the last failed test named, and nothing when it named none."""
    from raven.agent.subagent.probe import TestResult
    from raven.agent.subagent.probe_state import Remedy

    verdicts = iter(
        [
            TestResult(
                "Coder", "config", "acp", False, "no usable credential", None, 5, Remedy("setup", "hermes model")
            ),
            TestResult("Coder", "config", "acp", False, "exited 1", None, 5),
        ]
    )

    async def fake_run_test(cfg, *, source):
        return next(verdicts)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)

    await subagents_test({"name": "Coder", "source": "config"})
    coder = next(r for r in (await subagents_list({}))["rows"] if r["name"] == "Coder")
    assert coder["last_test_remedy"] == {"kind": "setup", "command": "hermes model"}

    await subagents_test({"name": "Coder", "source": "config"})
    coder = next(r for r in (await subagents_list({}))["rows"] if r["name"] == "Coder")
    assert coder.get("last_test_remedy") is None, "a failure with no fix leaves none behind"


async def test_test_rejects_an_unknown_name(config_path: Path) -> None:
    with pytest.raises(SubagentNotFoundError):
        await subagents_test({"name": "nope", "source": "config"})


async def test_test_on_a_healthy_agent_does_not_leak_another_entrys_api_key(config_path: Path) -> None:
    # The config is shared with other clients (web UI, hand edits): `_find`
    # re-validates the *whole* on-disk section, so one malformed entry written by
    # anyone must not turn a `t` on a completely unrelated, healthy row into a key
    # disclosure via pydantic's `input_value=...` diagnostic.
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append({"name": "Bad", "kind": "openai", "apiKey": "sk-CANARY-C"})
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ConfigValidationError) as excinfo:
        await subagents_test({"name": "Coder", "source": "config"})

    exc = excinfo.value
    blob = f"{exc.message} {exc.detail} {json.dumps(exc.data or {})}"
    assert "sk-CANARY-C" not in blob
    assert "input_value" not in blob


async def test_test_can_target_an_unconfigured_preset(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    out = await subagents_test({"name": "OpenCode", "source": "preset"})
    assert out["ok"] is True


async def test_an_acp_test_recomposes_the_live_agent_table(config_path: Path, monkeypatch) -> None:
    # An acp test is a measurement, and `_test_acp` records the snapshot the
    # roster reads `stateful` from. Without re-composing, the live table keeps the
    # measurement it was built with, and an agent that just proved it can resume
    # is still refused by `create_instance`.
    from raven.agent.subagent.probe import TestResult

    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    out = await subagents_test({"name": "Coder", "source": "config"}, agent_loop_factory=lambda: _Loop())
    assert out["ok"] is True
    assert len(applied) == 1
    assert "Coder" in [c.name for c in applied[0]]


async def test_the_dispatcher_reaches_the_wrapper_that_carries_the_loop(config_path: Path, monkeypatch) -> None:
    # The re-compose lives in the registration wrapper, not in `subagents_test`,
    # which takes the loop as a keyword the tests above hand it directly. So
    # registering the bare function instead leaves every real caller on
    # `agent_loop_factory=None`, `_hot_apply` returns on its first line, and the
    # stale-table bug is back in full with the rest of this file still green.
    # Dispatching through the registered name is what pins the wiring;
    # `test_rpc_registration.py` asserts only that the name is registered.
    from raven.agent.subagent.probe import TestResult

    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher, agent_loop_factory=lambda: _Loop())

    frame = await dispatcher.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "subagents.test",
            "params": {"name": "Coder", "source": "config"},
        }
    )
    assert "error" not in frame, frame
    assert frame["result"]["ok"] is True
    assert len(applied) == 1
    assert "Coder" in [c.name for c in applied[0]]


async def test_a_cli_test_leaves_the_agent_table_alone(config_path: Path, monkeypatch) -> None:
    # A cli test writes no capability snapshot, so there is nothing new for the
    # table to pick up, and the door re-reads config for nothing.
    from raven.agent.subagent.probe import TestResult

    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    await subagents_test({"name": "Coder", "source": "config"}, agent_loop_factory=lambda: _Loop())
    assert applied == []


async def test_testing_a_preset_leaves_the_agent_table_alone(config_path: Path, monkeypatch) -> None:
    # A Test writes a capability snapshot, never a roster entry -- for a preset as
    # much as for a configured row -- so there is nothing here for the agent table
    # to be rebuilt from. (It did once hold for the reason that `_test_acp` skipped
    # recording a preset's snapshot entirely; it no longer skips it, and the
    # assertion below is unmoved, because recording was never what applied.)
    from raven.agent.subagent.probe import TestResult

    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    await subagents_test({"name": "OpenCode", "source": "preset"}, agent_loop_factory=lambda: _Loop())
    assert applied == []


async def test_a_failing_recompose_does_not_mask_the_verdict(config_path: Path, monkeypatch) -> None:
    # The snapshot is already on disk by the time the door runs, so the verdict
    # the caller asked for is real whatever the table does with it. Raising here
    # would report a successful measurement as a failed test.
    from raven.agent.subagent.probe import TestResult

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            raise RuntimeError("table rebuild failed")

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    out = await subagents_test({"name": "Coder", "source": "config"}, agent_loop_factory=lambda: _Loop())
    assert out["ok"] is True
    assert out["detail"] == "connected"


async def test_an_acp_test_without_a_live_loop_still_reports(config_path: Path, monkeypatch) -> None:
    # The demo runner has no loop, and a test is a read: a missing loop must not
    # turn a completed measurement into an error.
    from raven.agent.subagent.probe import TestResult

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    assert (await subagents_test({"name": "Coder", "source": "config"}))["ok"] is True
    out = await subagents_test({"name": "Coder", "source": "config"}, agent_loop_factory=lambda: None)
    assert out["ok"] is True


@pytest.fixture
def menu_reads(monkeypatch: pytest.MonkeyPatch):
    """The refresh handler's process-wide read tables, empty for one test.

    ``_MENU_READ_AT`` is a cooldown that outlives a test and would otherwise make
    the next test's automatic read answer the previous test's menu.
    """
    from raven.rpc.methods import subagents as subagents_mod

    subagents_mod._MENU_TASKS.clear()
    subagents_mod._MENU_READ_AT.clear()
    return subagents_mod


def _menu_snapshot(**over):
    from types import SimpleNamespace

    values = {
        "usable": True,
        "model_menu_measured": True,
        "detail": "connected; models: 2",
        "model_choices": (
            SimpleNamespace(value="m1", name="One", group="Group"),
            SimpleNamespace(value="m2", name="Two", group="Group"),
        ),
        "effort_choices": (
            SimpleNamespace(value="low", name="Low"),
            SimpleNamespace(value="high", name="High"),
        ),
    }
    values.update(over)
    return SimpleNamespace(**values)


async def test_refresh_models_reads_the_handshake_and_returns_that_menu(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """An acp row's menu moves without its launch config moving: this is the free
    handshake, and the menu it read is what the caller must draw."""
    seen: list[str] = []

    async def fake_record(cfg):
        seen.append(cfg.name)
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})

    assert seen == ["OpenCode"]
    assert out == {
        "raven_model_choices": [],
        "ok": True,
        "detail": "connected; models: 2",
        "models": [
            {"value": "m1", "name": "One", "group": "Group"},
            {"value": "m2", "name": "Two", "group": "Group"},
        ],
        "effort_choices": [
            {"value": "low", "name": "Low"},
            {"value": "high", "name": "High"},
        ],
    }


async def test_refresh_models_refuses_a_row_with_no_menu_to_read(config_path: Path, menu_reads) -> None:
    from raven.rpc.errors import ConfigFieldReadonlyError

    with pytest.raises(ConfigFieldReadonlyError, match="no model menu"):
        await subagents_refresh_models({"name": "Coder", "source": "config"})


async def test_a_failed_menu_read_answers_the_recorded_menu(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The picker must not go empty because the agent did not answer: the previous
    menu is still the best evidence there is, and the reason travels beside it."""
    from types import SimpleNamespace

    async def fake_record(cfg):
        return _menu_snapshot(
            usable=False, model_menu_measured=True, detail="connected, but no session could be opened"
        )

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    monkeypatch.setattr(menu_reads, "acp_snapshot_for", lambda cfg: object())
    monkeypatch.setattr(
        menu_reads,
        "agent_meta",
        lambda cfg, snapshot=None: SimpleNamespace(
            model_choices=(SimpleNamespace(value="old", name="Old", group="Kept"),)
        ),
    )

    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})

    assert out["ok"] is False
    assert out["detail"] == "connected, but no session could be opened"
    assert out["models"] == [{"value": "old", "name": "Old", "group": "Kept"}]


async def test_an_unread_menu_is_not_reported_as_a_successful_refresh(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """Mirasim marks a catalog read that failed; answering ok for it would tell a
    picker the old menu was just measured."""

    async def fake_record(cfg):
        return _menu_snapshot(model_menu_measured=False)

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    monkeypatch.setattr(menu_reads, "acp_snapshot_for", lambda cfg: None)
    monkeypatch.setattr(menu_reads, "agent_meta", lambda cfg, snapshot=None: type("M", (), {"model_choices": ()})())

    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    assert out["ok"] is False


async def test_concurrent_menu_reads_share_one_handshake(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """Opening the picker and pressing refresh is one reader looking, not two launches."""
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fake_record(cfg):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    first = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.sleep(0)
    release.set()

    out = await asyncio.gather(first, second)
    assert calls == 1
    assert [o["models"] for o in out] == [out[0]["models"], out[0]["models"]]


async def test_a_config_row_and_a_preset_sharing_a_name_read_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """A name is not an identity across the two pools: the config row and the
    preset it shadows have different launch commands, so sharing one in-flight
    read would answer one of them with the other's menu."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": "OpenCode",
                            "preset": "opencode",
                            "kind": "acp",
                            "command": "configured --acp",
                            "enabled": True,
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    started = asyncio.Event()
    release = asyncio.Event()
    commands: list[str] = []

    async def fake_record(cfg):
        commands.append(cfg.command)
        started.set()
        await release.wait()
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    first = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "config", "force": True}))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.sleep(0)
    release.set()

    await asyncio.gather(first, second)
    assert len(commands) == 2
    assert commands[0] != commands[1]


async def test_an_automatic_read_reuses_a_menu_read_moments_ago(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """A picker opened, closed and opened again is one look: no second launch."""
    calls = 0

    async def fake_record(cfg):
        nonlocal calls
        calls += 1
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    # The cooldown answer comes from the recorded snapshot, which the fake read
    # does not write; stand the store in with the menu the fake measured.
    monkeypatch.setattr(menu_reads, "acp_snapshot_for", lambda cfg: object())
    monkeypatch.setattr(
        menu_reads,
        "agent_meta",
        lambda cfg, snapshot=None: type("M", (), {"model_choices": _menu_snapshot().model_choices})(),
    )

    first = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    again = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    forced = await subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True})

    assert calls == 2, "the automatic second read must not launch; the forced one must"
    assert first["models"] == again["models"] == forced["models"]


async def test_a_menu_read_that_never_answers_reports_the_timeout(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    monkeypatch.setattr(menu_reads, "_MENU_REFRESH_TIMEOUT_S", 0.01)

    async def hang(cfg):
        await asyncio.sleep(60)

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", hang)
    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    assert out["ok"] is False
    assert "did not report its menu" in out["detail"]


async def test_a_menu_read_that_raises_returns_the_reason(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    async def boom(cfg):
        raise RuntimeError("host down")

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", boom)
    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    assert out["ok"] is False
    assert out["detail"] == "host down"


async def test_a_failed_hot_apply_still_answers_the_measured_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    async def fake_record(cfg):
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            raise RuntimeError("no table")

    out = await subagents_refresh_models({"name": "Helped", "source": "config"}, agent_loop_factory=lambda: _Loop())
    assert out["ok"] is True
    assert out["models"][0]["value"] == "m1"


async def test_a_mode_derived_effort_menu_travels_with_the_refreshed_models(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    from types import SimpleNamespace

    snapshot = _menu_snapshot(effort_choices=())
    snapshot.mode_efforts = lambda: (SimpleNamespace(value="high", name="High"),)

    async def fake_record(cfg):
        return snapshot

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})
    assert out["effort_choices"] == [{"value": "high", "name": "High"}]


async def test_an_asker_that_times_out_leaves_the_shared_read_to_the_others(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """Concurrent asks share one read, so the first asker's own budget running
    out must not cancel it for the rest: the asker that joined later would get
    no answer at all and its row would stay busy until a reload."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_record(cfg):
        started.set()
        await release.wait()
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    monkeypatch.setattr(menu_reads, "_MENU_REFRESH_TIMEOUT_S", 0.05)
    first = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.wait_for(started.wait(), timeout=5)
    monkeypatch.setattr(menu_reads, "_MENU_REFRESH_TIMEOUT_S", 5.0)
    second = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.sleep(0)

    assert (await asyncio.wait_for(first, timeout=5))["ok"] is False
    release.set()
    out = await asyncio.wait_for(second, timeout=5)
    assert out["ok"] is True and out["models"][0]["value"] == "m1"


async def test_an_asker_that_goes_away_leaves_the_shared_read_to_the_others(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The same for an asker whose connection closed: its request is cancelled,
    and that cancellation is its own, not the read's."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_record(cfg):
        started.set()
        await release.wait()
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    first = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.ensure_future(subagents_refresh_models({"name": "OpenCode", "source": "preset", "force": True}))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)

    release.set()
    out = await asyncio.wait_for(second, timeout=5)
    assert out["ok"] is True and out["models"][0]["value"] == "m1"


@pytest.mark.parametrize("shape", ["thought_level", "mode_menu", "ravens_own_tiers", "no_menu"])
async def test_a_refreshed_menu_and_the_recorded_one_are_derived_alike(
    shape: str, config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """A refresh reads the menus off the snapshot it just measured; its failure
    path, ``subagents.list`` and the update validator read them through
    ``agent_meta``. Both go through one derivation, so the picker a refresh
    redraws and the list that follows it cannot disagree."""
    from raven.acp_client.capabilities import AcpEffortChoice, AcpMode, AcpModelChoice, CapabilitySnapshot

    levels = (AcpMode("low", "Low"), AcpMode("high", "High"))
    snapshot = CapabilitySnapshot(
        agent="OpenCode",
        fingerprint="fp",
        status="ready",
        detail="connected",
        measured_at_ms=1,
        agent_name="raven" if shape == "ravens_own_tiers" else "opencode",
        model_choices=() if shape == "no_menu" else (AcpModelChoice("m1", "One", "G"),),
        available_modes=() if shape == "no_menu" else levels,
        effort_choices=(AcpEffortChoice("max", "Max"),) if shape == "thought_level" else (),
        effort_option="effort" if shape == "thought_level" else "",
    )

    async def fake_record(cfg):
        return snapshot

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    monkeypatch.setattr(menu_reads, "acp_snapshot_for", lambda cfg: snapshot)

    out = await subagents_refresh_models({"name": "OpenCode", "source": "preset"})

    assert out["ok"] is True
    recorded = menu_reads._recorded_menu(menu_reads._find("OpenCode", "preset"))
    assert {"models": out["models"], "effort_choices": out["effort_choices"]} == recorded


async def test_refreshing_a_configured_agents_menu_recomposes_the_agent_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The instance picker reads the table, not the snapshot file: without this it
    keeps the menu the table was built with."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    async def fake_record(cfg):
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    await subagents_refresh_models({"name": "Helped", "source": "config"}, agent_loop_factory=lambda: _Loop())

    assert len(applied) == 1
    assert "Helped" in [c.name for c in applied[0]]


async def test_refreshing_a_preset_leaves_the_agent_table_alone(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    async def fake_record(cfg):
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    await subagents_refresh_models({"name": "OpenCode", "source": "preset"}, agent_loop_factory=lambda: _Loop())
    assert applied == []


async def test_an_orphaned_menu_read_still_recomposes_the_agent_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The read is shared and shielded, so it outlives every asker that timed out
    or disconnected -- and the store still gets the menu it measured. The table
    sync has to live in the read itself, or `subagents.list` and the composed
    table disagree until the next apply."""
    from types import SimpleNamespace

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    release = asyncio.Event()

    async def fake_record(cfg):
        await release.wait()
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    monkeypatch.setattr(menu_reads, "_MENU_REFRESH_TIMEOUT_S", 0.01)
    monkeypatch.setattr(menu_reads, "acp_snapshot_for", lambda cfg: None)
    monkeypatch.setattr(
        menu_reads,
        "agent_meta",
        lambda cfg, snapshot=None: SimpleNamespace(model_choices=(), effort_choices=()),
    )
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    for _ in range(2):
        out = await subagents_refresh_models(
            {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
        )
        assert out["ok"] is False, "the asker is told the read did not answer within its budget"

    key = ("config", "Helped")
    task = menu_reads._MENU_TASKS[key]
    assert applied == [], "both askers left without the read finishing"

    release.set()
    await task

    assert applied, "the read that finished with no asker still syncs the table"
    assert key in menu_reads._MENU_READ_AT


async def test_an_orphaned_menu_read_syncs_a_moved_menu_and_leaves_an_unchanged_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The shielded read finishes with no asker left, so the sync cannot live in
    one of them: the store gets the measured row either way, and the table has
    to follow or `subagents.list` and the picker disagree until the next apply.

    The second half is a read that measured what the row already held: an orphan
    sync that always recomposed would replace every backend for nothing."""
    from dataclasses import replace

    from raven.acp_client.capabilities import (
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)
    monkeypatch.setattr(menu_reads, "_MENU_REFRESH_TIMEOUT_S", 0.01)

    cfg = menu_reads._find("Helped", "config")

    def snapshot_for(measured_at_ms: int, models: tuple[str, ...]) -> CapabilitySnapshot:
        return CapabilitySnapshot(
            agent="Helped",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="",
            measured_at_ms=measured_at_ms,
            can_load=True,
            model_choices=tuple(AcpModelChoice(value=value, name=value, group="") for value in models),
        )

    SnapshotStore().record(snapshot_for(1, ("m1",)))

    release = asyncio.Event()
    measured = {"snapshot": snapshot_for(2, ("m1", "m2"))}

    async def fake_record(cfg):
        await release.wait()
        SnapshotStore().record(measured["snapshot"])
        return measured["snapshot"]

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    key = ("config", "Helped")
    for _ in range(2):
        out = await subagents_refresh_models(
            {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
        )
        assert out["ok"] is False, "the asker is told the read did not answer within its budget"
    task = menu_reads._MENU_TASKS[key]
    assert applied == [], "both askers left without the read finishing"

    release.set()
    await task

    assert len(applied) == 1, "the read that finished with no asker still syncs a menu that moved"
    stored = SnapshotStore().load([cfg], allow_stale=True)["Helped"]
    assert stored.model_choices == measured["snapshot"].model_choices

    # The same shape, with a read that measured what the row now holds.
    release.clear()
    measured["snapshot"] = replace(measured["snapshot"], measured_at_ms=3)
    for _ in range(2):
        out = await subagents_refresh_models(
            {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
        )
        assert out["ok"] is False
    task = menu_reads._MENU_TASKS[key]
    release.set()
    await task

    assert len(applied) == 1, "an orphaned read that measured nothing new leaves the table alone"


async def test_a_menu_read_that_measured_the_same_capabilities_leaves_the_agent_table_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """The picker asks for this read every time it opens, and recomposing the
    table replaces every backend instance. A read that reports exactly what the
    row already held has nothing to sync -- rebuilding for it is what used to
    drop a live session's model record."""
    from dataclasses import replace

    from raven.acp_client.capabilities import (
        AcpEffortChoice,
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    cfg = menu_reads._find("Helped", "config")
    recorded = CapabilitySnapshot(
        agent="Helped",
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="connected",
        measured_at_ms=1,
        model_choices=(AcpModelChoice(value="m1", name="One", group="Group"),),
        effort_choices=(AcpEffortChoice(value="low", name="Low"),),
        effort_option="effort",
    )
    SnapshotStore().record(recorded)

    # Each stand-in writes the store, as ``record_capabilities`` does: the sync
    # judges the row the store holds after the read, not the read's own answer.
    async def same_record(cfg):
        measured = replace(recorded, measured_at_ms=2)
        SnapshotStore().record(measured)
        return measured

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", same_record)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    out = await subagents_refresh_models(
        {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
    )
    assert out["ok"] is True
    assert applied == [], "the same capabilities, so there is nothing to recompose"

    async def moved_record(cfg):
        measured = replace(
            recorded,
            measured_at_ms=3,
            model_choices=(AcpModelChoice(value="m2", name="Two", group="Group"),),
        )
        SnapshotStore().record(measured)
        return measured

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", moved_record)
    await subagents_refresh_models(
        {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
    )
    assert len(applied) == 1, "a menu that moved still reaches the composed table"


async def test_a_menu_read_that_fails_leaves_the_agent_table_alone_and_takes_the_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """A failed handshake keeps the recorded capabilities (``_test_record``), but
    ``record_capabilities`` answers with the raw failed snapshot, which carries
    none. Compared against that, every failed read looked like news: it recomposed
    the table, replacing every backend and the per-backend state with them, such
    as a session's booked spend. And it set no cooldown, so each picker open on a
    failing agent launched it again and recomposed again."""
    from dataclasses import replace

    from raven.acp_client.capabilities import (
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )
    from raven.agent.subagent.probe import record_capabilities

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {"subagents": {"agents": [{"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True}]}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    cfg = menu_reads._find("Helped", "config")
    recorded = CapabilitySnapshot(
        agent="Helped",
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="connected",
        measured_at_ms=1,
        can_load=True,
        model_choices=(AcpModelChoice(value="m1", name="One", group="Group"),),
    )
    SnapshotStore().record(recorded)
    launched: list[str] = []

    async def failing_verify(cfg, **_kw):
        launched.append(cfg.name)
        return replace(
            recorded,
            status="attention",
            detail="the agent did not start",
            measured_at_ms=2,
            can_load=False,
            model_choices=(),
        )

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", record_capabilities)
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", failing_verify)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    out = await subagents_refresh_models(
        {"name": "Helped", "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
    )
    assert out["ok"] is False
    assert applied == [], "a failed read keeps the capabilities the table already shows"
    kept = SnapshotStore().load([cfg], allow_stale=True)["Helped"]
    assert (kept.status, [c.value for c in kept.model_choices]) == ("attention", ["m1"])

    cooled = await subagents_refresh_models({"name": "Helped", "source": "config"}, agent_loop_factory=lambda: _Loop())
    assert launched == ["Helped"], "a picker opening right after the failed read does not launch the agent again"
    assert applied == []
    assert cooled["ok"] is False, "a read inside the cooldown answers for the read it stands in for"
    assert "did not start" in cooled["detail"], (
        "and repeats why it failed, so a picker opening again does not empty the note the first read drew"
    )


async def test_the_menu_refresh_wrapper_carries_the_live_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """Registering the bare handler would leave every call the web UI makes on no table at all.

    A preset would not tell the two apart -- no preset is on the table -- so this
    dispatches a configured row, the one case whose rebuild is observable.
    """
    from raven.rpc.dispatcher import Dispatcher

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {"name": "Helped", "kind": "acp", "command": "helper --acp", "enabled": True},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.rpc.methods.subagents.get_config_path", lambda: path)

    async def fake_record(cfg):
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    applied: list[list] = []

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            applied.append(configs)

    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher, agent_loop_factory=lambda: _Loop())
    frame = await dispatcher.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "subagents.refresh_models",
            "params": {"name": "Helped", "source": "config"},
        }
    )
    assert "error" not in frame, frame
    assert frame["result"]["ok"] is True
    assert applied and "Helped" in [c.name for c in applied[0]]


async def test_cancel_stops_a_running_test(config_path: Path, monkeypatch) -> None:
    started = asyncio.Event()

    async def slow_run_test(cfg, *, source):
        started.set()
        await asyncio.sleep(60)
        raise AssertionError("should have been cancelled")

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", slow_run_test)
    task = asyncio.create_task(subagents_test({"name": "Coder", "source": "config"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    assert await subagents_test_cancel({"name": "Coder"}) == {"cancelled": True}
    out = await asyncio.wait_for(task, timeout=5)
    assert out["cancelled"] is True
    assert out["ok"] is False


async def test_cancel_reports_false_when_nothing_is_running(config_path: Path) -> None:
    assert await subagents_test_cancel({"name": "Coder"}) == {"cancelled": False}


async def test_cancel_does_not_wait_for_a_roster_refresh(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_refresh(*args, **kwargs):
        raise AssertionError("cancel must not refresh Mira's roster")

    monkeypatch.setattr("raven.agent.subagent.mirasim_presets.ensure_agents", no_refresh)
    assert await subagents_test_cancel({"name": "Coder"}) == {"cancelled": False}


async def test_list_reports_test_running_while_a_test_is_in_flight(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run_test(cfg, *, source):
        started.set()
        await release.wait()
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", slow_run_test)
    task = asyncio.create_task(subagents_test({"name": "Coder", "source": "config"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    rows = (await subagents_list({}))["rows"]
    coder = next(r for r in rows if r["name"] == "Coder")
    researcher = next(r for r in rows if r["name"] == "Researcher")
    assert coder["test_running"] is True
    assert researcher["test_running"] is False

    release.set()
    await asyncio.wait_for(task, timeout=5)

    rows_after = (await subagents_list({}))["rows"]
    coder_after = next(r for r in rows_after if r["name"] == "Coder")
    assert coder_after["test_running"] is False


async def test_a_finished_test_is_not_left_in_the_running_map(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult
    from raven.rpc.methods.subagents import _RUNNING

    async def fake_run_test(cfg, *, source):
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    await subagents_test({"name": "Coder", "source": "config"})
    assert "Coder" not in _RUNNING


async def test_a_second_concurrent_test_for_the_same_name_is_refused(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult

    calls = 0
    started = asyncio.Event()

    async def counting_run_test(cfg, *, source):
        nonlocal calls
        calls += 1
        started.set()
        await asyncio.sleep(60)
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", counting_run_test)
    first = asyncio.create_task(subagents_test({"name": "Coder", "source": "config"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    second = await subagents_test({"name": "Coder", "source": "config"})
    assert second["ok"] is False
    assert second["cancelled"] is False
    assert "already running" in second["detail"]
    assert calls == 1, "the refused call must not dispatch a second real test"

    # Clean up the still-running first call through the real cancel path.
    assert await subagents_test_cancel({"name": "Coder"}) == {"cancelled": True}
    out = await asyncio.wait_for(first, timeout=5)
    assert out["cancelled"] is True


async def test_cancel_still_reaches_the_first_call_while_a_second_is_refused(config_path: Path, monkeypatch) -> None:
    from raven.agent.subagent.probe import TestResult
    from raven.rpc.methods.subagents import _RUNNING

    started = asyncio.Event()

    async def slow_run_test(cfg, *, source):
        started.set()
        await asyncio.sleep(60)
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", slow_run_test)
    first = asyncio.create_task(subagents_test({"name": "Coder", "source": "config"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    refusal = await subagents_test({"name": "Coder", "source": "config"})
    assert refusal["ok"] is False

    assert await subagents_test_cancel({"name": "Coder"}) == {"cancelled": True}
    out = await asyncio.wait_for(first, timeout=5)
    assert out["cancelled"] is True

    assert _RUNNING == {}


# --- the run that proves a connect is held like a test's ----------------------


def _held_run(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, list[str]]:
    """A `ping_agent` stand-in that runs until cancelled, and says when it was.

    Returns the event set once the run is in flight, and the list the stub
    appends ``"cancelled"`` to when the cancel reaches it -- which is the
    whole point: a cancel that stops the wait but not the run would leave the
    agent's process going on the machine.
    """
    import raven.rpc.methods.subagents as subagents_mod

    in_flight = asyncio.Event()
    seen: list[str] = []

    async def _held(cfg):
        in_flight.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise
        pytest.fail("the run should have been cancelled")

    monkeypatch.setattr(subagents_mod, "ping_agent", _held)
    return in_flight, seen


async def test_cancel_stops_the_run_that_proves_an_add_and_the_add_writes_nothing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The machine form's Cancel is `subagents.test_cancel` on the name the add
    would land under: the gate's one real prompt is held in `_RUNNING` the way a
    test's is, so the cancel reaches it, the run on the agent ends, and the add
    refuses with `cancelled` in its data rather than writing a row it never
    proved -- a connect pressed in error no longer has to be waited out."""
    from raven.rpc.methods.subagents import _RUNNING

    in_flight, seen = _held_run(monkeypatch)
    before = _stored(config_path)

    adding = asyncio.ensure_future(subagents_add({"preset": "opencode"}))
    await asyncio.wait_for(in_flight.wait(), timeout=5)
    assert "OpenCode" in _RUNNING, "the run is held under the name the entry lands under"

    assert await subagents_test_cancel({"name": "OpenCode"}) == {"cancelled": True}
    with pytest.raises(SubagentNotReadyError) as caught:
        await asyncio.wait_for(adding, timeout=5)

    assert caught.value.data == {
        "name": "OpenCode",
        "field": "enabled",
        "detail": "the run of sub-agent 'OpenCode' was cancelled before it answered, so it was not added",
        "cancelled": True,
    }
    assert seen == ["cancelled"], "the cancel reaches the run on the agent, not only the wait"
    assert _stored(config_path) == before, "a cancelled connect writes nothing"
    assert _RUNNING == {}


async def test_cancel_reaches_the_capability_record_after_the_answer_and_the_add_writes_nothing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An acp row that answered is measured before the add writes, and that
    record is a second launch and handshake of up to the preset's start window.
    It is part of the same held run: during it the name is still in `_RUNNING`,
    a cancel answers `cancelled: true` rather than finding nothing, and the add
    refuses as for a cancel during the prompt -- where it used to answer
    `cancelled: false` and the add went on to write the entry."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.rpc.methods.subagents import _RUNNING

    recording = asyncio.Event()
    seen: list[str] = []

    async def _held_record(cfg):
        recording.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise
        pytest.fail("the record should have been cancelled")

    monkeypatch.setattr(subagents_mod, "ping_agent", _pings_ok)
    monkeypatch.setattr(subagents_mod, "capabilities_wanted", lambda cfg: True)
    monkeypatch.setattr(subagents_mod, "record_capabilities", _held_record)
    before = _stored(config_path)

    adding = asyncio.ensure_future(subagents_add({"preset": "opencode"}))
    await asyncio.wait_for(recording.wait(), timeout=5)
    assert "OpenCode" in _RUNNING, "the record is held under the name, as the prompt before it is"

    assert await subagents_test_cancel({"name": "OpenCode"}) == {"cancelled": True}
    with pytest.raises(SubagentNotReadyError) as caught:
        await asyncio.wait_for(adding, timeout=5)

    assert caught.value.data["cancelled"] is True
    assert caught.value.data["detail"] == (
        "the run of sub-agent 'OpenCode' was cancelled after it answered, while its capabilities "
        "were being recorded, so it was not added"
    ), "the agent had answered, so the refusal does not say it was cancelled before it did"
    assert seen == ["cancelled"], "the cancel ends the handshake, not only the wait"
    assert _stored(config_path) == before, "a connect cancelled during its record writes nothing"
    assert _RUNNING == {}


async def test_a_test_is_refused_while_a_connect_records_the_capabilities_of_the_same_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run per name covers the record too: a Test pressed while the connect
    measures the row is refused as during its prompt, and the connect lands."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.rpc.methods.subagents import _RUNNING

    recording = asyncio.Event()
    release = asyncio.Event()

    async def _record_when_released(cfg):
        recording.set()
        await release.wait()

    monkeypatch.setattr(subagents_mod, "ping_agent", _pings_ok)
    monkeypatch.setattr(subagents_mod, "capabilities_wanted", lambda cfg: True)
    monkeypatch.setattr(subagents_mod, "record_capabilities", _record_when_released)

    adding = asyncio.ensure_future(subagents_add({"preset": "opencode"}))
    await asyncio.wait_for(recording.wait(), timeout=5)
    second = await subagents_test({"name": "OpenCode", "source": "config"})
    assert second["ok"] is False and "already running" in second["detail"]

    release.set()
    assert await asyncio.wait_for(adding, timeout=5) == {"added": True, "name": "OpenCode"}
    assert _RUNNING == {}


async def test_cancel_stops_the_run_that_proves_a_switch_on_and_the_roster_says_it_is_running(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The form's Reconnect is the switch, so its run is held the same way; and
    while it runs the roster reports `test_running` on the row, as it would for
    a test, so a second surface sees the run and the Test press is kept off it."""
    from raven.rpc.methods.subagents import _RUNNING

    in_flight, seen = _held_run(monkeypatch)

    switching = asyncio.ensure_future(subagents_toggle({"name": "Researcher", "enabled": True}))
    await asyncio.wait_for(in_flight.wait(), timeout=5)
    rows = (await subagents_list({}))["rows"]
    assert next(r for r in rows if r["name"] == "Researcher")["test_running"] is True

    assert await subagents_test_cancel({"name": "Researcher"}) == {"cancelled": True}
    with pytest.raises(SubagentNotReadyError) as caught:
        await asyncio.wait_for(switching, timeout=5)

    assert caught.value.data["cancelled"] is True
    assert caught.value.data["detail"].endswith(", so it was not switched on")
    assert seen == ["cancelled"]
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["enabled"] is False, "the switch a cancel refused stays off"
    assert _RUNNING == {}
    rows_after = (await subagents_list({}))["rows"]
    assert next(r for r in rows_after if r["name"] == "Researcher")["test_running"] is False


async def test_a_test_is_refused_while_a_connect_proves_the_same_name_and_the_connect_lands(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run per name at a time, whichever press started it: a Test pressed
    during a connect's proof is refused the way a second Test is, and the
    connect goes on to land once its run answers."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import PingResult
    from raven.rpc.methods.subagents import _RUNNING

    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _answers_when_released(cfg):
        in_flight.set()
        await release.wait()
        return PingResult(True, "it ran and replied")

    monkeypatch.setattr(subagents_mod, "ping_agent", _answers_when_released)

    switching = asyncio.ensure_future(subagents_toggle({"name": "Researcher", "enabled": True}))
    await asyncio.wait_for(in_flight.wait(), timeout=5)

    second = await subagents_test({"name": "Researcher", "source": "config"})
    assert second["ok"] is False and second["cancelled"] is False
    assert "already running" in second["detail"] and "connect" in second["detail"]

    release.set()
    assert await asyncio.wait_for(switching, timeout=5) == {"enabled": True}
    assert _RUNNING == {}


async def test_a_connect_is_refused_while_a_test_of_the_same_name_runs_and_asks_the_agent_nothing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: a connect pressed during a test would be a second real
    prompt on the agent's quota, and whichever ended first would take the
    other's entry out of the map. Refused before anything is spent, in a
    sentence that says to wait or stop the run; the test goes on."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.agent.subagent.probe import TestResult

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run_test(cfg, *, source):
        started.set()
        await release.wait()
        return TestResult(cfg.name, source, "openai", True, "ok", "PONG", 1)

    async def _never(cfg):
        pytest.fail("a connect during a test asks the agent nothing")

    monkeypatch.setattr(subagents_mod, "run_test", slow_run_test)
    monkeypatch.setattr(subagents_mod, "ping_agent", _never)
    testing = asyncio.ensure_future(subagents_test({"name": "Researcher", "source": "config"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    with pytest.raises(SubagentNotReadyError) as caught:
        await subagents_toggle({"name": "Researcher", "enabled": True})
    said = caught.value.data["detail"]
    assert "'Researcher' is already running" in said and "so it was not switched on" in said and "stop it" in said
    assert "cancelled" not in caught.value.data
    entry = next(e for e in _stored(config_path) if e["name"] == "Researcher")
    assert entry["enabled"] is False

    release.set()
    assert (await asyncio.wait_for(testing, timeout=5))["ok"] is True


async def test_a_connect_whose_own_call_is_cancelled_ends_its_run_and_writes_nothing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transport cancels a call whose connection went. That cancel is not a
    Cancel pressed on the form: the call keeps unwinding as cancelled instead
    of composing a refusal for a socket that is gone, and its run ends with it."""
    from raven.rpc.methods.subagents import _RUNNING

    in_flight, seen = _held_run(monkeypatch)
    before = _stored(config_path)

    adding = asyncio.ensure_future(subagents_add({"preset": "opencode"}))
    await asyncio.wait_for(in_flight.wait(), timeout=5)
    adding.cancel()
    with pytest.raises(asyncio.CancelledError):
        await adding

    assert seen == ["cancelled"]
    assert _stored(config_path) == before
    assert _RUNNING == {}


async def test_a_cancelled_connect_refuses_on_the_wire_with_cancelled_in_its_data(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the page reads: the SubagentNotReady frame, its sentence under
    `data.detail` and `data.cancelled` beside it, so the form can say the
    connect was cancelled rather than that the agent failed."""
    in_flight, _ = _held_run(monkeypatch)
    dispatcher = Dispatcher()
    register_subagents_methods(dispatcher, agent_loop_factory=lambda: None)

    adding = asyncio.ensure_future(
        dispatcher.dispatch({"jsonrpc": "2.0", "id": 7, "method": "subagents.add", "params": {"preset": "opencode"}})
    )
    await asyncio.wait_for(in_flight.wait(), timeout=5)
    cancel = await dispatcher.dispatch(
        {"jsonrpc": "2.0", "id": 8, "method": "subagents.test_cancel", "params": {"name": "OpenCode"}}
    )
    assert cancel["result"] == {"cancelled": True}

    frame = await asyncio.wait_for(adding, timeout=5)
    assert frame["error"]["code"] == SubagentNotReadyError.CODE
    assert frame["error"]["message"] == "subagent_not_ready"
    assert frame["error"]["data"]["cancelled"] is True
    assert frame["error"]["data"]["detail"].endswith("was cancelled before it answered, so it was not added")


async def test_a_builtin_row_cannot_be_switched_off(config_path: Path) -> None:
    """The switch is not the caller's to throw, so the RPC refuses rather than writes.

    An unnamed ``spawn`` and a DAG node with no ``subagent`` both normalize to the
    generic built-in row, so taking it off the roster leaves the default pointing
    at nothing. Refused rather than silently ignored: a caller that asked for a
    state change is owed the reason it did not happen.
    """
    with pytest.raises(ConfigFieldReadonlyError):
        await subagents_toggle({"name": GENERIC_AGENT, "enabled": False})

    # And the name it used to be written under is refused too: a guard that missed
    # it would write a config row under the old name, which lands on the table as a
    # second agent rather than as the override it was taken for.
    with pytest.raises(ConfigFieldReadonlyError):
        await subagents_toggle({"name": "raven", "enabled": False})

    # Nothing was written on the way out either time: the override row that used to
    # be created to carry the switch has no other reason to exist.
    assert [e for e in _stored(config_path) if e["name"] in (GENERIC_AGENT, "Raven", "raven")] == []

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows[GENERIC_AGENT]["enabled"] is True
    assert rows[GENERIC_AGENT]["group"] == "builtin"
    # The description still comes from the package's row, which is the only line
    # the model reads about this agent.
    assert "in-process subagent" in rows[GENERIC_AGENT]["description"]


async def test_a_switch_off_hand_written_into_config_does_not_take_it_off_the_roster(
    config_path: Path,
) -> None:
    """No UI guard can reach a hand-edited config file, so the merge has to hold.

    Written under the name the row used to carry, which is what a config edited
    before the rename holds: it is still the seed's override, so it must neither
    switch the seed off nor appear beside it as a second agent.
    """
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append({"name": "raven", "kind": "builtin", "enabled": False})
    config_path.write_text(json.dumps(raw))

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows[GENERIC_AGENT]["enabled"] is True
    assert "raven" not in rows


async def test_a_builtin_name_cannot_be_added_as_another_transport(config_path: Path) -> None:
    """The write primitive refuses it, so every RPC that writes inherits the guard."""
    from raven.rpc.errors import ConfigValidationError

    with pytest.raises(ConfigValidationError):
        await subagents_update({"name": "Coder", "new_name": "raven"})


# --------------------------------------------------------------- product readiness on the page


def _product_tree(tmp_path: Path, *, launcher: bool = True, engine: dict | None = None, kind: str = "cli") -> Path:
    """An `agents/` tree with one product folder.

    The manifest command names the interpreter and the folder's `run.py`, the
    same two absolute paths every shipped product command carries -- which is
    what the launcher probe reads.
    """
    root = tmp_path / "agents"
    folder = root / "raven-probe"
    folder.mkdir(parents=True)
    manifest = {
        "name": "Raven-Probe",
        "kind": kind,
        "description": "d",
        # An acp folder is served, not spawned per task, so it takes no prompt
        # placeholder -- the shape the five shipped products ship with.
        "command": "{PYTHON} {SUBAGENT_DIR}/run.py" + (" {prompt}" if kind == "cli" else ""),
    }
    if engine is not None:
        manifest["engine"] = engine
    (folder / "subagent.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "config.json").write_text("{}", encoding="utf-8")
    if launcher:
        (folder / "run.py").write_text("", encoding="utf-8")
    return root


async def test_a_ready_product_is_enabled_and_never_building(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is buildable in the product tree, so the flag the page watches
    during a fork-era venv build is now constant."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]

    assert row["enabled"] is True
    assert row["vendored"] is True
    assert row["building"] is False


async def test_a_missing_launcher_reports_attention_with_the_reason(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe checks the command's first token, which is the interpreter and
    always exists -- so without the readiness override the page would call a
    broken folder ready while the roster refused to advertise it. `attention`,
    never `missing`: `missing` is what the page reads as "offer Install", and
    no readiness reason here is installable from this server.
    """
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path, launcher=False)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]

    assert row["enabled"] is False
    assert row["probe_status"] == "attention"
    assert "run.py" in row["probe_detail"]


async def test_a_missing_engine_reports_attention_and_names_the_wheel(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one action that fixes this state is installing a wheel, which only
    the reader can do -- so the wheel's name has to reach them on the row."""
    from raven.agent.subagent import vendored_agents as va

    engine = {"package": "raven_probe_engine_that_is_not_installed", "wheel": "probe-engine"}
    root = _product_tree(tmp_path, engine=engine)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]

    assert row["enabled"] is False
    assert row["probe_status"] == "attention"
    assert "probe-engine" in row["probe_detail"]


async def test_a_probe_miss_on_a_ready_discovered_row_reads_as_attention_not_missing(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readiness and the probe read different facts -- absolute-path existence
    vs `which` on the first token -- so a relative `SUBAGENT_PYTHON` override
    can be ready by one rule and missing by the other. `missing` is the one
    status the page renders an Install button for, and for a discovered row
    that click can do nothing; the row says `attention` instead and keeps the
    probe's own detail for the reader."""
    from raven.agent.subagent import vendored_agents as va
    from raven.agent.subagent.probe import ProbeResult

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    async def all_missing(entries, *, verdicts=None):
        return [
            ProbeResult(cfg.name, source, cfg.kind, "missing", f"{cfg.name}: not on the login shell PATH", "", 0)
            for cfg, source in entries
        ]

    monkeypatch.setattr("raven.rpc.methods.subagents.probe_all", all_missing)

    rows = (await subagents_list({"probe": True}))["rows"]
    row = [r for r in rows if r["name"] == "Raven-Probe"][0]

    assert row["vendored"] is True and row["enabled"] is True
    assert row["probe_status"] == "attention"
    assert "not on the login shell PATH" in row["probe_detail"]


async def test_a_switched_off_folder_still_lists_as_discovered(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row the switch writes says "not this one" about a folder that still
    defines the agent, so it does not make the folder a config row. Listed as
    one, the folder offered a delete that drops the switch -- the agent back on
    the roster past the enable gate -- and a test by `source: "config"` found the
    switch row and ran its empty command."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]

    assert (row["vendored"], row["configured"], row["own"], row["enabled"]) == (True, False, True, False)


async def test_a_written_override_of_a_folder_lists_as_config(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored row that defines the agent its own way is somebody's override --
    an `install.py` entry, a hand edit -- and keeps the config source and the
    delete button that reads it."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    stored = json.loads(config_path.read_text())
    stored["subagents"]["agents"].append(
        {"name": "Raven-Probe", "kind": "cli", "command": "raven-probe-custom {prompt}", "enabled": True}
    )
    config_path.write_text(json.dumps(stored), encoding="utf-8")

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]

    assert (row["vendored"], row["configured"]) == (False, True)


async def test_an_edit_to_a_switched_off_folder_lands_and_keeps_it_off(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch's row carries the switch alone -- the table reads only its
    flag -- so an edit written onto it reached nothing. The edit stores the
    folder's entry instead, as it does for a folder with no row, and the "no"
    goes with it."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})

    await subagents_update({"name": "Raven-Probe", "description": "edited while off"})

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]
    assert (row["description"], row["enabled"]) == ("edited while off", False)


async def test_a_switched_off_folder_cannot_be_renamed(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renamed, the switch's row moved off its folder: the agent came back on
    the roster past the enable gate, and the row stayed behind switching
    nothing."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    before = _stored(config_path)

    with pytest.raises(ConfigFieldReadonlyError, match="cannot be renamed"):
        await subagents_update({"name": "Raven-Probe", "new_name": "Renamed"})

    assert _stored(config_path) == before


async def test_an_edit_that_changes_nothing_stores_no_copy_of_a_folder(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A form saves every field it shows, changed or not. A copy of the folder's
    entry would outlive the manifest it was taken from, so a save that changes
    nothing stores nothing, on or off."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    before = _stored(config_path)

    await subagents_update({"name": "Raven-Probe", "new_name": "Raven-Probe", "description": "d"})
    assert _stored(config_path) == before

    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    switched = _stored(config_path)
    await subagents_update({"name": "Raven-Probe", "new_name": "Raven-Probe", "description": "d"})
    assert _stored(config_path) == switched


async def test_removing_an_off_override_of_a_folder_keeps_it_off(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without its row the folder defines the agent again, so dropping an off
    row whole put the agent back on the roster past the enable gate. Its "no"
    stays behind as the switch's own row."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    stored = json.loads(config_path.read_text())
    stored["subagents"]["agents"].append(
        {"name": "Raven-Probe", "kind": "cli", "command": "raven-probe-custom {prompt}", "enabled": False}
    )
    config_path.write_text(json.dumps(stored), encoding="utf-8")

    assert await subagents_remove({"name": "Raven-Probe"}) == {"removed": True}

    row = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe"][0]
    assert (row["vendored"], row["enabled"]) == (True, False)


async def test_removing_an_override_of_a_folder_that_is_on_drops_it_whole(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On, the folder that governs once the row is gone is on already."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    stored = json.loads(config_path.read_text())
    stored["subagents"]["agents"].append(
        {"name": "Raven-Probe", "kind": "cli", "command": "raven-probe-custom {prompt}", "enabled": True}
    )
    config_path.write_text(json.dumps(stored), encoding="utf-8")

    assert await subagents_remove({"name": "Raven-Probe"}) == {"removed": True}

    assert [e for e in _stored(config_path) if e["name"] == "Raven-Probe"] == []


async def test_removing_a_folders_switch_removes_nothing(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch's row is no definition to delete, and removing it would be
    the switch turned back on past its gate."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    await subagents_toggle({"name": "Raven-Probe", "enabled": False})
    before = _stored(config_path)

    assert await subagents_remove({"name": "Raven-Probe"}) == {"removed": False}

    assert _stored(config_path) == before


async def test_build_answers_nothing_to_build_for_a_ready_product(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The method stays on the wire for old clients; what it reports is the
    truth of the product tree: launchers ship with the wheel."""
    from raven.agent.subagent import vendored_agents as va
    from raven.rpc.methods.subagents import subagents_build

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    result = await subagents_build({"name": "Raven-Probe"})

    assert result["building"] is False
    assert "nothing to build" in result["detail"]


async def test_build_hands_back_the_readiness_reason_for_an_unready_product(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client that still offers Install learns why the button cannot help:
    the reason names the wheel, and installing that is not this server's job."""
    from raven.agent.subagent import vendored_agents as va
    from raven.rpc.methods.subagents import subagents_build

    engine = {"package": "raven_probe_engine_that_is_not_installed", "wheel": "probe-engine"}
    root = _product_tree(tmp_path, engine=engine)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    result = await subagents_build({"name": "Raven-Probe"})

    assert result["building"] is False
    assert "probe-engine" in result["detail"]


async def test_building_a_name_no_folder_carries_is_refused(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason has to travel, not just be raised: the dispatcher fills
    `data` from a handler's `detail` only when the handler passed no `data` of
    its own, so the name is repeated inside `data` deliberately."""
    from raven.agent.subagent import vendored_agents as va
    from raven.rpc.methods.subagents import subagents_build

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)

    with pytest.raises(SubagentNotFoundError) as caught:
        await subagents_build({"name": "claude_code"})

    assert caught.value.data is not None
    assert caught.value.data["name"] == "claude_code"
    assert "claude_code" in caught.value.data["detail"]


async def test_a_reserved_name_entry_is_reported_once_and_as_ignored(config_path: Path) -> None:
    """The roster is where a user learns their entry is dead, not the server log.

    `Raven` was accepted before the generic row took that name, and is a former name
    of the row now, so config can hold a cli entry of that name. It is inert at runtime, and the
    list used to carry it beside the built-in row as a second enabled-looking agent
    of the same name -- a view that keys by name opens whichever comes first.
    """
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append(
        {"name": "Raven", "kind": "cli", "enabled": True, "command": "x {prompt}", "description": "legacy"}
    )
    config_path.write_text(json.dumps(raw))

    rows = [r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] in (GENERIC_AGENT, "Raven")]

    assert len(rows) == 1
    assert rows[0]["name"] == GENERIC_AGENT
    assert rows[0]["kind"] == "builtin"
    assert rows[0]["enabled"] is True


@pytest.mark.parametrize("stale", [False, True])
async def test_a_row_carries_the_credential_verdict_its_snapshot_measured(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, stale: bool
) -> None:
    """The agents page draws `Sign-in needed` off this and nothing else.

    It cannot be derived client-side: what survives on the wire otherwise is
    ``probe_status``, which is ``attention`` for "wants signing in" and equally
    ``attention`` for "installed and never verified" -- two rows that need
    opposite things from the reader. The snapshot measured the difference; this
    is the field that carries it out.
    """
    from raven.acp_client.capabilities import CapabilitySnapshot
    from raven.rpc.methods import subagents as mod

    def snapshot_for(cfg: object) -> CapabilitySnapshot | None:
        if getattr(cfg, "name", "") != "Codex":
            return None
        return CapabilitySnapshot(
            agent="Codex",
            fingerprint="f",
            status="attention",
            detail="no session",
            measured_at_ms=0,
            needs_auth=True,
            stale=stale,
        )

    monkeypatch.setattr(mod, "acp_snapshot_for", snapshot_for, raising=False)
    monkeypatch.setattr("raven.agent.subagent.probe.acp_snapshot_for", snapshot_for)

    rows = {row["name"]: row for row in (await subagents_list({"probe": False}))["rows"]}
    assert rows["Codex"]["needs_auth"] is not stale
    # Every other row says so too, rather than leaving the key out: a missing key
    # and a false one read the same to a client, right up until one of them means
    # "this server is too old to know". A cli row and an openai row have no
    # handshake to be refused in, so both answer false rather than nothing.
    assert rows["Coder"]["needs_auth"] is False
    assert rows["Researcher"]["needs_auth"] is False
    assert all("needs_auth" in row for row in rows.values())


# ---- own / model_source -----------------------------------------------------


async def test_list_marks_the_built_in_row_and_a_discovered_product_as_ravens_own(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert rows[GENERIC_AGENT]["own"] is True and rows[GENERIC_AGENT]["model_source"] == "raven"
    # Ownership and the model rule are two facts: a discovered product is
    # raven's, and as a cli row it has no menu -- `update` refuses a model on it.
    assert rows["Raven-Probe"]["own"] is True and rows["Raven-Probe"]["model_source"] == "fixed"
    assert rows["Coder"]["own"] is False and rows["Coder"]["model_source"] == "fixed"
    assert rows["Researcher"]["own"] is False and rows["Researcher"]["model_source"] == "fixed"


async def test_list_takes_a_product_on_its_own_key_off_the_hosts_catalogue(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder carrying its own `<PREFIX>_API_KEY` is what each launcher
    branches on: it takes that credential with the provider and model beside it
    and never calls `inherit_llm`. So the row does not follow the main Raven,
    its model is not one this host can name, and the page must not offer raven's
    ids for it -- which is what the `fixed` rule says, the same answer an openai
    row gets for the same reason.

    The same folder either way, so the key is the only thing that moved: without
    it the row reads its menu off raven's own catalogue, the way every shipped
    product does today.
    """
    from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path, kind="acp")
    monkeypatch.setattr(va, "agents_root", lambda: root)
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")
    monkeypatch.delenv("PROBE_API_KEY", raising=False)
    cfg = next(c for c in va.discover_product_rows(root) if c.name == "Raven-Probe")
    SnapshotStore(path=tmp_path / "caps.json").record(
        CapabilitySnapshot(
            agent="Raven-Probe",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="",
            measured_at_ms=1,
            agent_name="raven",
        )
    )

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows["Raven-Probe"]["own"] is True and rows["Raven-Probe"]["model_source"] == "raven"

    (root / "raven-probe" / ".env").write_text("PROBE_API_KEY=sk-its-own\n", encoding="utf-8")

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}
    assert rows["Raven-Probe"]["own"] is True and rows["Raven-Probe"]["model_source"] == "fixed"


async def test_update_refuses_a_model_on_a_product_that_runs_on_its_own_key(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is the point: the pick would be pushed at a session whose own
    config was rendered from the folder's credential and has never heard of this
    host's ids."""
    from raven.agent.subagent import vendored_agents as va

    root = _product_tree(tmp_path, kind="acp")
    (root / "raven-probe" / ".env").write_text("PROBE_API_KEY=sk-its-own\n", encoding="utf-8")
    monkeypatch.setattr(va, "agents_root", lambda: root)
    monkeypatch.delenv("PROBE_API_KEY", raising=False)

    with pytest.raises(ConfigFieldReadonlyError, match="no menu this call can pick from"):
        await subagents_update({"name": "Raven-Probe", "model": "gpt-5"})


async def test_list_marks_a_config_row_whose_handshake_named_raven_as_ravens_own(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shipped installer registers a product as a plain config row, with
    neither flag; the handshake it recorded is what still says it is raven's."""
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.config.schema import SubagentsConfig

    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"] += [
        {"name": "Raven-Code", "kind": "acp", "command": "raven acp", "description": "d", "enabled": True},
        {"name": "Raven-PPT", "kind": "acp", "command": "raven-ppt acp", "description": "d", "enabled": True},
        {"name": "Other", "kind": "acp", "command": "other acp", "description": "d", "enabled": True},
        {"name": "Other-Quiet", "kind": "acp", "command": "quiet acp", "description": "d", "enabled": True},
    ]
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    store_path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: store_path)
    cfgs = {c.name: c for c in SubagentsConfig(agents=raw["subagents"]["agents"]).agents}
    menu = (AcpModelChoice(value="v/m", name="M", group="V"),)
    for name, agent_name, choices in (
        ("Raven-Code", "raven", menu),
        ("Raven-PPT", "raven", ()),
        ("Other", "other-agent", menu),
        ("Other-Quiet", "other-agent", ()),
    ):
        SnapshotStore(path=store_path).record(
            CapabilitySnapshot(
                agent=name,
                fingerprint=snapshot_fingerprint(cfgs[name]),
                status="ready",
                detail="",
                measured_at_ms=1,
                agent_name=agent_name,
                model_choices=choices,
            )
        )

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    # Raven's own, and still an acp row: it picks from raven's live catalogue,
    # not from the launch-time capture its handshake advertised -- the menu the
    # composer draws, so the two never disagree. The capture still travels, for
    # a reader that wants to know what the probe saw.
    assert rows["Raven-Code"]["own"] is True and rows["Raven-Code"]["model_source"] == "raven"
    assert rows["Raven-Code"]["model_choices"] == [{"value": "v/m", "name": "M", "group": "V"}]
    assert rows["Other"]["own"] is False and rows["Other"]["model_source"] == "agent"
    assert rows["Other"]["model_choices"] == [{"value": "v/m", "name": "M", "group": "V"}]
    # The same agent with nothing to advertise: raven's own is on the same
    # catalogue either way, a third party is taken at its word.
    assert rows["Raven-PPT"]["own"] is True and rows["Raven-PPT"]["model_source"] == "raven"
    assert rows["Raven-PPT"]["model_choices"] == []
    assert rows["Other-Quiet"]["own"] is False and rows["Other-Quiet"]["model_source"] == "agent"


async def test_list_shows_the_model_menu_a_dispatch_relearned(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's picker follows the agent without anyone pressing Test.

    The listing reads the stored snapshot, and the snapshot never expires by
    age, so before a dispatch could refresh it the card went on offering the
    ids the agent held at its last Test. One dispatch now carries the agent's
    current menu to the card, under the same ``agent`` rule as before.
    A spaced stub path exercises launch quoting on every test host.
    """
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.acp_client.pool import close_pool
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.config.schema import SubagentsConfig

    stub = tmp_path / "acp stub server.py"
    stub.write_bytes(Path(__file__).with_name("acp_stub_server.py").read_bytes())
    raw = json.loads(config_path.read_text())
    raw["subagents"]["agents"].append(
        {
            "name": "Stubby",
            "kind": "acp",
            "command": f"{command_quote(sys.executable)} {command_quote(str(stub))}",
            "env": {"ACP_STUB_MODE": "ok"},
            "description": "d",
            "enabled": True,
        }
    )
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    store_path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: store_path)
    cfg = next(c for c in SubagentsConfig(agents=raw["subagents"]["agents"]).agents if c.name == "Stubby")
    SnapshotStore(path=store_path).record(
        CapabilitySnapshot(
            agent="Stubby",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="",
            measured_at_ms=1,
            agent_name="stub-agent",
            model_choices=(AcpModelChoice(value="stub:retired", name="retired", group="Stub"),),
        )
    )
    before = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}["Stubby"]
    assert before["model_choices"] == [{"value": "stub:retired", "name": "retired", "group": "Stub"}]

    try:
        reply = await build_third_party_backend(cfg).run("ping", task_id="t1", workspace=tmp_path, executor=None)
    finally:
        await close_pool()
    assert reply == "pong"

    after = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}["Stubby"]
    assert after["model_choices"] == [
        {"value": "stub:model-a", "name": "model-a", "group": "Stub"},
        {"value": "stub:model-b", "name": "model-b", "group": "Stub"},
    ]
    assert after["model_source"] == before["model_source"] == "agent"


async def test_test_can_target_a_discovered_product(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A product row has no config entry and is not a preset either: its folder
    is the pool it is found in, and the verdict is recorded under that source so
    the roster reads it back on the same row."""
    from raven.agent.subagent import vendored_agents as va
    from raven.agent.subagent.probe import TestResult
    from raven.rpc.errors import SubagentNotFoundError

    root = _product_tree(tmp_path)
    monkeypatch.setattr(va, "agents_root", lambda: root)
    seen: list[tuple[str, str]] = []

    async def fake_run_test(cfg, *, source):
        seen.append((cfg.name, source))
        return TestResult(cfg.name, source, "cli", True, "ok", "PONG", 1)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)

    out = await subagents_test({"name": "Raven-Probe", "source": "vendored"})

    assert out["ok"] is True
    assert seen == [("Raven-Probe", "vendored")]
    row = next(r for r in (await subagents_list({"probe": False}))["rows"] if r["name"] == "Raven-Probe")
    assert row["last_test_ok"] is True
    with pytest.raises(SubagentNotFoundError):
        await subagents_test({"name": "Coder", "source": "vendored"})


async def test_add_takes_no_launch_command_from_its_caller(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every execution field comes from the preset: a command with no preset is no agent the table vouches for."""
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    with pytest.raises(SubagentNotFoundError):
        await subagents_add({"name": "Auggie", "command": "npx -y @augmentcode/auggie --acp"})
    assert not any(e["name"] == "Auggie" for e in _stored(config_path))


async def test_a_refusal_about_the_model_names_the_models_the_agent_offers(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen live: a withdrawn default was refused, and the
    caller ran the agent's CLI four or five times to find what it could switch to --
    the menu was in the handshake the ping had already got past."""
    from types import SimpleNamespace

    from raven.agent.subagent.probe import PingResult
    from raven.agent.subagent.probe_state import Remedy

    async def _refused(cfg: object) -> PingResult:
        return PingResult(False, "404 model 'm-free' is no longer available", Remedy("model"))

    async def _menu(cfg: object) -> object:
        return SimpleNamespace(model_choices=(SimpleNamespace(value="m-free"), SimpleNamespace(value="m-lite")))

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _refused)
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", _menu)
    with pytest.raises(SubagentNotReadyError) as refused:
        await subagents_add({"preset": "opencode"})
    assert refused.value.data["models"] == ["m-free", "m-lite"]
    assert not any(e.get("name") == "OpenCode" for e in _stored(config_path))


async def test_a_model_refusal_stands_when_the_menu_cannot_be_read(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The menu is a help to the refusal, not a condition of it."""
    from raven.agent.subagent.probe import PingResult
    from raven.agent.subagent.probe_state import Remedy

    async def _refused(cfg: object) -> PingResult:
        return PingResult(False, "404 model 'm-free' is no longer available", Remedy("model"))

    async def _no_handshake(cfg: object) -> object:
        raise ConnectionError("the agent went away before its menu was read")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _refused)
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", _no_handshake)
    with pytest.raises(SubagentNotReadyError) as refused:
        await subagents_add({"preset": "opencode"})
    assert "no longer available" in str(refused.value)
    assert refused.value.data["remedy"]["kind"] == "model"
    assert not refused.value.data.get("models")


async def test_a_model_pick_is_judged_on_what_is_recorded_when_the_handshake_fails(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _unmeasured(cfg: object) -> None:
        return None

    async def _no_handshake(cfg: object) -> object:
        raise ConnectionError("the agent did not start")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _unmeasured)
    await subagents_add({"preset": "opencode"})
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_handshake)
    with pytest.raises(ConfigValidationError, match="offers none"):
        await subagents_update({"name": "OpenCode", "model": "openai/gpt-5.5"})


async def test_add_takes_a_preset_by_the_name_it_is_shown_under(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_add({"preset": "OpenCode"})
    assert next(e for e in _stored(config_path) if e["name"] == "OpenCode")["preset"] == "opencode"
    with pytest.raises(SubagentNotFoundError):
        await subagents_add({"preset": "no-such-agent"})


@pytest.mark.parametrize("preset", ["kiro", "Kiro", "Kiro CLI", "  kIrO ClI  "])
async def test_add_kiro_accepts_its_old_preset_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, preset: str
) -> None:
    async def _unmeasured(cfg: object) -> None:
        return None

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    # The gate records capabilities after the row answers; on a machine where
    # `kiro-cli` resolves that is a real launch against the agent.
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _unmeasured)
    assert await subagents_add({"preset": preset}) == {"added": True, "name": "Kiro"}
    assert next(e for e in _stored(config_path) if e["name"] == "Kiro")["preset"] == "kiro"


@pytest.mark.parametrize("preset", ["kiro", "Kiro", "Kiro CLI"])
async def test_add_kiro_refuses_a_row_saved_under_its_old_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, preset: str
) -> None:
    """A row saved before the rename is this preset, so the default re-add lands
    on its old display name instead of storing a second Kiro entry beside it."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    saved = third_party_subagent_preset("kiro")
    saved["name"] = "Kiro CLI"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["subagents"]["agents"].append(saved)
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    before = _stored(config_path)

    async def _never(cfg: object) -> object:
        pytest.fail("the duplicate is refused before the agent is pinged")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _never)
    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": preset})

    assert caught.value.data == {"field": "name", "existing": "Kiro CLI"}
    assert "'Kiro CLI' (connected); use that entry" in str(caught.value)
    assert _stored(config_path) == before
    assert sum(1 for e in _stored(config_path) if e.get("preset") == "kiro") == 1

    # A name of its own is a deliberate second entry, and the guard allows it.
    async def _unmeasured(cfg: object) -> None:
        return None

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _unmeasured)
    assert await subagents_add({"preset": "kiro", "name": "Kiro (work)"}) == {"added": True, "name": "Kiro (work)"}


async def test_add_kiro_refuses_a_custom_named_row_that_records_its_preset(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `preset` field alone occupies the preset: a row saved under a name of
    its own still blocks the default add, and the roster withholds the preset."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    saved = third_party_subagent_preset("kiro")
    saved["name"] = "My Kiro"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["subagents"]["agents"].append(saved)
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    before = _stored(config_path)

    async def _never(cfg: object) -> object:
        pytest.fail("the duplicate is refused before the agent is pinged")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _never)
    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "kiro"})

    assert caught.value.data == {"field": "name", "existing": "My Kiro"}
    assert "'My Kiro' (connected); use that entry" in str(caught.value)
    assert _stored(config_path) == before

    names = {row["name"] for row in (await subagents_list({"probe": False}))["rows"]}
    assert "Kiro" not in names, "the preset must not be offered beside the row that records it"
    assert "My Kiro" in names


async def test_test_and_refresh_reach_a_preset_by_its_old_display_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, menu_reads
) -> None:
    """A client that still lists `Kiro CLI` reaches the preset under the name it
    ships under, while a configured row of that name keeps its exact name."""
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.agent.subagent.probe import TestResult

    seen: list[str] = []

    async def fake_run_test(cfg, *, source):
        seen.append(cfg.name)
        return TestResult(cfg.name, source, "acp", True, "connected", None, 5)

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", fake_run_test)
    out = await subagents_test({"name": "Kiro CLI", "source": "preset"})
    assert out["ok"] is True
    assert seen == ["Kiro"]

    async def fake_record(cfg):
        seen.append(cfg.name)
        return _menu_snapshot()

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", fake_record)
    out = await subagents_refresh_models({"name": "Kiro CLI", "source": "preset"})
    assert out["ok"] is True
    assert seen == ["Kiro", "Kiro"]

    saved = third_party_subagent_preset("kiro")
    saved["name"] = "Kiro CLI"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["subagents"]["agents"].append(saved)
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    out = await subagents_test({"name": "Kiro CLI", "source": "config"})
    assert out["ok"] is True
    assert seen[-1] == "Kiro CLI"


async def test_cancel_reaches_a_preset_test_started_by_its_old_name(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def slow_run_test(cfg, *, source):
        started.set()
        await asyncio.sleep(60)
        raise AssertionError("should have been cancelled")

    monkeypatch.setattr("raven.rpc.methods.subagents.run_test", slow_run_test)
    task = asyncio.create_task(subagents_test({"name": "Kiro CLI", "source": "preset"}))
    await asyncio.wait_for(started.wait(), timeout=5)

    assert await subagents_test_cancel({"name": "Kiro CLI"}) == {"cancelled": True}
    out = await asyncio.wait_for(task, timeout=5)
    assert out["cancelled"] is True


def _holding_keys(config_path: Path, monkeypatch: pytest.MonkeyPatch, **keys: str) -> None:
    """Raven's own provider keys in the fixture config, read the way lending reads them."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["providers"] = {name: {"apiKey": key} for name, key in keys.items()}
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr("raven.config.self_surface.get_config_path", lambda: config_path)

    async def _unmeasured(cfg: object) -> None:
        return None

    # An answered ping records the agent's menu through a real handshake.
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _unmeasured)


async def test_an_agent_is_started_with_a_key_raven_lends_it_never_a_copy(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen live: Pi was said to need a login of its own while Raven held an
    OpenRouter key Pi reads from OPENROUTER_API_KEY."""
    from raven.agent.subagent.backends import build_third_party_backend

    _holding_keys(config_path, monkeypatch, openrouter="sk-or-raven")
    started: list[dict[str, str]] = []

    async def _ping(cfg: object) -> object:
        started.append(build_third_party_backend(cfg).env)
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _ping)
    await subagents_add({"preset": "pi", "lend_key": "openrouter"})

    entry = next(e for e in _stored(config_path) if e["name"] == "Pi")
    assert entry["lendKeys"] == ["openrouter"]
    assert "sk-or-raven" not in json.dumps(entry), "the row names the provider; the key stays Raven's"
    assert started[0]["OPENROUTER_API_KEY"] == "sk-or-raven", "the readiness ping starts it with the key"

    _holding_keys(config_path, monkeypatch, openrouter="sk-or-rotated")
    cfg = _as_configs([entry])[0]
    assert build_third_party_backend(cfg).env["OPENROUTER_API_KEY"] == "sk-or-rotated", "read at each start"


@pytest.mark.parametrize(
    ("provider", "why"),
    [("poe", "cannot be started with Raven's 'poe' key"), ("anthropic", "holds no key for 'anthropic'")],
)
async def test_a_key_is_lent_only_where_the_agent_reads_it_and_raven_holds_it(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, why: str
) -> None:
    _holding_keys(config_path, monkeypatch, openrouter="sk-or-raven", poe="sk-poe")
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    with pytest.raises(ConfigValidationError, match=why):
        await subagents_add({"preset": "pi", "lend_key": provider})
    assert not any(e["name"] == "Pi" for e in _stored(config_path))


async def test_lending_is_changed_on_an_added_agent_and_only_an_acp_one(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _holding_keys(config_path, monkeypatch, openrouter="sk-or-raven", deepseek="sk-ds")
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    await subagents_add({"preset": "pi"})

    await subagents_update({"name": "Pi", "lend_keys": ["deepseek", "openrouter"]})
    assert next(e for e in _stored(config_path) if e["name"] == "Pi")["lendKeys"] == ["deepseek", "openrouter"]
    await subagents_update({"name": "Pi", "lend_keys": []})
    assert next(e for e in _stored(config_path) if e["name"] == "Pi")["lendKeys"] == []
    with pytest.raises(ConfigFieldReadonlyError):
        await subagents_update({"name": "Coder", "lend_keys": ["openrouter"]})


def test_a_row_that_lends_nothing_keeps_its_recorded_verdicts() -> None:
    """The fingerprints gain the field only when it is set: every verdict and
    menu measured before lending existed still matches its row."""
    from raven.acp_client.capabilities import snapshot_fingerprint
    from raven.agent.subagent.probe_state import fingerprint

    plain = {"name": "Pi", "kind": "acp", "preset": "pi", "command": "npx -y pi-acp"}
    (before,) = _as_configs([plain])
    (empty,) = _as_configs([{**plain, "lendKeys": []}])
    (lent,) = _as_configs([{**plain, "lendKeys": ["openrouter"]}])
    for digest in (fingerprint, snapshot_fingerprint):
        assert digest(before) == digest(empty)
        assert digest(lent) != digest(before)


async def test_the_capability_probe_starts_the_agent_with_its_lent_key(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen live: Pi was added on Raven's OpenRouter key -- its ping answered --
    and the probe right after measured it without the key, so the row read
    "connected, but no session could be opened: Authentication required"."""
    from raven.acp_client import capabilities
    from raven.agent.subagent import probe

    _holding_keys(config_path, monkeypatch, openrouter="sk-or-raven")
    launched: list[dict[str, str]] = []

    async def _launch(**kwargs: object) -> object:
        launched.append(dict(kwargs["env"]))  # type: ignore[arg-type]
        raise OSError("not started in this test")

    monkeypatch.setattr(capabilities.AcpClient, "launch", _launch)
    (cfg,) = _as_configs([{"name": "Pi", "kind": "acp", "preset": "pi", "command": "x", "lendKeys": ["openrouter"]}])
    await probe.record_capabilities(cfg)
    assert launched and launched[0]["OPENROUTER_API_KEY"] == "sk-or-raven"


# --- an add on a registered machine ------------------------------------------


_MACHINES = [
    {"id": "ravenx2", "display_name": "RavenX 2", "host": "203.0.113.8", "port": 22, "user": "root", "key": "/k"},
]


async def _no_record(cfg: object) -> None:
    """A ``record_capabilities`` stand-in: the real one would open the machine's link, over a real ssh."""


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine registry with one usable row."""
    from raven.ops import connections

    path = tmp_path / "connections.json"
    path.write_text(json.dumps({"connections": _MACHINES}), encoding="utf-8")
    monkeypatch.setattr(connections, "store_path", lambda: path)
    return path


async def test_add_on_a_registered_machine_writes_the_machine_and_names_the_row_after_it(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One preset is added once per machine it runs on, and the gate proves the entry there."""
    seen: list[object] = []

    async def _capture(cfg: object) -> object:
        seen.append(cfg)
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _capture)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)

    out = await subagents_add({"preset": "claude_code", "machine": " ravenx2 ", "remote_cwd": " ~/work "})

    assert out == {"added": True, "name": "claude_code@ravenx2"}
    entry = next(e for e in _stored(config_path) if e["name"] == "claude_code@ravenx2")
    assert entry["machine"] == "ravenx2" and entry["remoteCwd"] == "~/work" and entry["kind"] == "acp"
    assert entry["enabled"] is True
    assert [getattr(c, "machine", None) for c in seen] == ["ravenx2"], "the gate proves the entry on its machine"
    assert "203.0.113" not in json.dumps(_stored(config_path)), "the row names the machine, never its address"


async def test_add_on_a_machine_keeps_the_name_the_caller_chose(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)

    out = await subagents_add({"preset": "claude_code", "machine": "ravenx2", "name": "lab"})

    assert out == {"added": True, "name": "lab"}
    entry = next(e for e in _stored(config_path) if e["name"] == "lab")
    assert entry["machine"] == "ravenx2" and not entry.get("remoteCwd"), "unset: the node's default applies"


async def test_add_on_a_machine_refuses_a_preset_the_machine_already_has_before_any_ping(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen live: the page and the chat reach one machine by two routes and spell
    the default name differently, so the second route made a second entry of the
    same preset there. Judged on the preset and the machine, under the default
    name only; a named add is a second entry on purpose."""
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)
    await subagents_add({"preset": "claude_code", "machine": "ravenx2", "name": "Claude Code@ravenx2"})
    before = _stored(config_path)

    async def _never(cfg: object) -> object:
        pytest.fail("the duplicate is refused before the agent is pinged")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _never)
    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "claude_code", "machine": "ravenx2", "remote_cwd": "~/elsewhere"})

    said = str(caught.value)
    assert "'claude_code'" in said and "'ravenx2'" in said and "'Claude Code@ravenx2'" in said and "(connected)" in said
    assert "203.0.113" not in said
    assert caught.value.data == {"field": "machine", "machine": "ravenx2", "existing": "Claude Code@ravenx2"}
    assert _stored(config_path) == before
    # Named, it is a second entry on purpose: allowed, proved like any other.
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    out = await subagents_add({"preset": "claude_code", "machine": "ravenx2", "name": "lab-2", "remote_cwd": "~/b"})
    assert out == {"added": True, "name": "lab-2"}
    names = [e["name"] for e in _stored(config_path)]
    assert names.count("Claude Code@ravenx2") == 1 and "lab-2" in names
    # Another machine is another entry, under the default name.
    registry.write_text(
        json.dumps({"connections": [*_MACHINES, {**_MACHINES[0], "id": "ravenx", "display_name": "RavenX"}]}),
        encoding="utf-8",
    )
    out = await subagents_add({"preset": "claude_code", "machine": "ravenx"})
    assert out == {"added": True, "name": "claude_code@ravenx"}


@pytest.mark.parametrize("saved_name", ["Kiro", "Kiro CLI"])
async def test_add_on_a_machine_refuses_a_row_that_names_the_preset_only_in_its_name(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch, saved_name: str
) -> None:
    """The machines sheet marks a row whose name resolves to the preset, so the
    add on that machine has to refuse it too: a hand-written former name carries
    no provenance field to compare."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["subagents"]["agents"].append(
        {
            "name": saved_name,
            "kind": "acp",
            "command": "kiro-cli acp --agent-engine=v3",
            "machine": "ravenx2",
            "enabled": True,
        }
    )
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    before = _stored(config_path)

    sheet = {p["preset"]: p for p in (await subagents_presets({}))["presets"]}
    assert sheet["kiro"]["on_machines"] == ["ravenx2"]

    async def _never(cfg: object) -> object:
        pytest.fail("the duplicate is refused before the agent is pinged")

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _never)
    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "kiro", "machine": "ravenx2"})

    assert caught.value.data == {"field": "machine", "machine": "ravenx2", "existing": saved_name}
    assert _stored(config_path) == before


async def test_machine_add_rechecks_the_one_preset_per_machine_rule_after_the_ping(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent add on the same machine is refused by the rule it broke."""

    async def ping(cfg):
        await subagents_add({"preset": "claude_code", "machine": "ravenx2", "name": "lab", "force": True})
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", ping)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "claude_code", "machine": "ravenx2"})

    said = str(caught.value)
    assert "'claude_code'" in said and "'ravenx2'" in said and "'lab'" in said and "(connected)" in said
    assert caught.value.data == {"field": "machine", "machine": "ravenx2", "existing": "lab"}
    assert [e["name"] for e in _stored(config_path) if e.get("machine") == "ravenx2"] == ["lab"]


async def test_local_add_rechecks_the_one_preset_per_computer_rule_after_the_ping(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent local add of the same preset is refused by the rule it broke."""

    async def ping(cfg):
        await subagents_add({"preset": "kiro", "name": "lab", "force": True})
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", ping)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "kiro"})

    said = str(caught.value)
    assert "'kiro'" in said and "'lab'" in said and "on this computer" in said and "(connected)" in said
    assert caught.value.data == {"field": "name", "existing": "lab"}
    assert [e["name"] for e in _stored(config_path) if e.get("preset") == "kiro"] == ["lab"]


async def test_add_on_a_machine_names_the_switched_off_entry_of_the_preset_there(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)
    await subagents_add({"preset": "claude_code", "machine": "ravenx2"})
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    for entry in doc["subagents"]["agents"]:
        if entry["name"] == "claude_code@ravenx2":
            entry["enabled"] = False
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "claude_code", "machine": "ravenx2"})

    assert "'claude_code@ravenx2' (switched off); switch that entry back on" in str(caught.value)
    assert caught.value.data == {"field": "machine", "machine": "ravenx2", "existing": "claude_code@ravenx2"}


async def test_add_on_a_machine_needs_no_debug_switch(config_path, registry, monkeypatch):
    monkeypatch.delenv("RAVEN_DEBUG_MACHINES", raising=False)
    pinged = []

    async def ping(cfg):
        pinged.append(cfg)
        return await _pings_ok(cfg)

    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", ping)
    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", _no_record)
    out = await subagents_add({"preset": "claude_code", "machine": "ravenx2"})
    assert out == {"added": True, "name": "claude_code@ravenx2"}
    assert [cfg.machine for cfg in pinged] == ["ravenx2"]
    assert any(row.get("machine") == "ravenx2" for row in _stored(config_path))


@pytest.mark.parametrize(("machine", "said"), [("nowhere", "is not registered"), ("  ", "must not be blank")])
async def test_add_on_a_machine_nobody_registered_is_refused_by_name_without_an_address(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch, machine: str, said: str
) -> None:
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    before = _stored(config_path)

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "claude_code", "machine": machine})

    assert said in str(caught.value) and "203.0.113" not in str(caught.value)
    assert _stored(config_path) == before


async def test_add_on_a_machine_takes_an_openai_preset_and_no_directory_for_it(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An openai preset's endpoint is reached from the machine through a tunnel: it works in no directory there."""
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)

    out = await subagents_add({"preset": "mirothinker", "machine": "ravenx2"})

    assert out == {"added": True, "name": "mirothinker@ravenx2"}
    entry = next(e for e in _stored(config_path) if e["name"] == "mirothinker@ravenx2")
    assert entry["machine"] == "ravenx2" and entry["kind"] == "openai" and "remoteCwd" not in entry
    assert "203.0.113" not in json.dumps(_stored(config_path))

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "mirothinker", "machine": "ravenx2", "name": "lab-llm", "remote_cwd": "~/x"})

    assert "leave remote_cwd out" in str(caught.value) and caught.value.data["field"] == "remote_cwd"
    assert all(e["name"] != "lab-llm" for e in _stored(config_path))


def test_a_built_in_agent_is_refused_a_machine_in_one_sentence() -> None:
    """Raven's own loop runs in this process: there is no process of it to start elsewhere."""
    from raven.rpc.methods.subagents import _refuse_unless_it_can_run_there

    with pytest.raises(ConfigValidationError) as caught:
        _refuse_unless_it_can_run_there({"kind": "builtin", "name": "research-raven"}, "ravenx2")

    assert "built-in agent" in str(caught.value) and "runs on no other machine" in str(caught.value)
    assert caught.value.data == {"field": "machine", "machine": "ravenx2"}


def test_a_mirasim_preset_is_refused_a_machine_in_one_sentence() -> None:
    """Its command is this host's own interpreter, written in as a path: a machine elsewhere has no such file."""
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.rpc.methods.subagents import _refuse_unless_it_can_run_there

    with pytest.raises(ConfigValidationError) as caught:
        _refuse_unless_it_can_run_there(third_party_subagent_preset("mirasim_claude"), "ravenx2")

    assert "Mira" in str(caught.value) and "runs on no other machine" in str(caught.value)
    assert caught.value.data == {"field": "machine", "machine": "ravenx2"}


async def test_add_on_a_machine_lends_no_key(
    config_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raven's key would have to be copied to that machine; the write path refuses, as it does for a stored row."""
    monkeypatch.setattr("raven.rpc.methods.subagents.ping_agent", _pings_ok)
    monkeypatch.setattr("raven.rpc.methods.subagents._lend_keys", lambda preset, providers: ["openrouter"])

    with pytest.raises(ConfigValidationError) as caught:
        await subagents_add({"preset": "opencode", "machine": "ravenx2", "lend_key": "openrouter"})

    assert "Raven's keys" in str(caught.value) and "sign it in there" in str(caught.value)
    assert all(e.get("machine") is None for e in _stored(config_path))


async def test_the_login_shell_is_not_read_again_for_an_agent_on_a_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its node captures that machine's login environment; this computer's shell says nothing about it."""
    import raven.rpc.methods.subagents as subagents_mod
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    captured: list[int] = []
    monkeypatch.setattr(subagents_mod, "refresh_login_shell_env", lambda: captured.append(1))
    there = ThirdPartyAcpSubagentConfig(name="lab", command="x acp", machine="ravenx2")
    here = ThirdPartyAcpSubagentConfig(name="local", command="x acp")

    await _read_the_shell_again(there)
    assert captured == []
    await _read_the_shell_again(here)
    assert captured == [1]


async def test_list_rows_carry_the_machine_an_acp_row_runs_on(config_path: Path, registry: Path) -> None:
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["subagents"]["agents"].append(
        {"name": "lab", "kind": "acp", "command": "x acp", "machine": "ravenx2", "enabled": True}
    )
    config_path.write_text(json.dumps(raw), encoding="utf-8")

    rows = {r["name"]: r for r in (await subagents_list({"probe": False}))["rows"]}

    assert rows["lab"]["machine"] == "ravenx2"
    assert rows["Coder"]["machine"] is None


@pytest.mark.parametrize(
    "preset",
    [
        "claude_code",
        "codex",
        "opencode",
        "hermes",
        "openclaw",
        "minimax_code",
        "dsh",
        "antigravity",
        "github_copilot",
        "qwen_code",
        "codebuddy",
        "qoder",
        "grok",
        "kimi_code",
        "kiro",
        "pi",
    ],
)
async def test_installation_never_requires_authentication_or_connects(config_path, monkeypatch, preset):
    from types import SimpleNamespace

    from raven.rpc.methods import subagents as api

    before = config_path.read_bytes()
    calls = []

    async def install(key, **kwargs):
        calls.append(key)
        return {
            "started": False,
            "installation": {
                "availability": "auto",
                "reason": "",
                "method": "npm",
                "candidate_version": "test",
                "prepared": True,
                "operation": None,
            },
        }

    async def forbidden(*args, **kwargs):
        raise AssertionError("Installation must not authenticate, call a model or connect")

    monkeypatch.setattr(api, "INSTALLATIONS", SimpleNamespace(start=install))
    monkeypatch.setattr(api, "record_capabilities", forbidden)
    monkeypatch.setattr(api, "ping_agent", forbidden)
    monkeypatch.setattr(api, "subagents_add", forbidden)
    result = await api.subagents_install({"preset": preset})
    assert result["installation"]["prepared"] is True
    assert calls == [preset] and config_path.read_bytes() == before


@pytest.mark.parametrize("matching_pin", [True, False])
async def test_install_rpc_offers_windows_kiro_only_for_the_verified_msi(
    config_path, monkeypatch, tmp_path, matching_pin
):
    from dataclasses import replace

    from raven.agent.subagent import installer
    from raven.rpc.methods import subagents as api

    monkeypatch.setattr(installer, "_target_key", lambda key: (key, "win32", "x64"))
    monkeypatch.setattr(installer, "captured_login_env", lambda: {"PATH": str(tmp_path)})
    monkeypatch.setattr(api, "_read_agents", lambda: [])
    seen = []

    async def simulate(recipe, attempt, configurations):
        seen.append(recipe.preset)
        attempt.operation.update(state="succeeded")

    if not matching_pin:
        candidate = installer._native_candidate

        def changed(recipe):
            asset = candidate(recipe)
            return replace(asset, digest="0" * 64) if recipe.preset == "kiro" else asset

        monkeypatch.setattr(installer, "_native_candidate", changed)

    service = installer.InstallationService(accepted_targets=installer.INSTALLATIONS.accepted_targets)
    monkeypatch.setattr(api, "INSTALLATIONS", service)
    monkeypatch.setattr(service, "_run", simulate)
    rows = {r["preset"]: r for r in (await api.subagents_list({"probe": False}))["rows"]}
    kiro = rows["kiro"]["installation"]
    assert kiro["availability"] == ("auto" if matching_pin else "manual")
    assert kiro["candidate_version"] == "3.11.1"
    assert kiro["prepared"] is None
    assert rows["qwen_code"]["installation"]["availability"] == "auto"
    assert (await api.subagents_install({"preset": "kiro"}))["started"] is matching_pin
    assert (await api.subagents_install({"preset": "qwen_code"}))["started"]
    await asyncio.gather(*(a.task for a in service.attempts.values()))
    assert sorted(seen) == (["kiro", "qwen_code"] if matching_pin else ["qwen_code"])


@pytest.mark.parametrize(
    "preset",
    [
        "pi",
        "opencode",
        "qwen_code",
        "claude_code",
        "codex",
        "github_copilot",
        "kimi_code",
        "dsh",
        "grok",
        "hermes",
        "codebuddy",
        "minimax_code",
        "openclaw",
        "antigravity",
    ],
)
async def test_a_raven_model_is_stored_as_a_reference_and_can_return_to_a_native_choice(
    config_path, monkeypatch, preset
):
    from raven.agent.subagent.backends.model_reuse import _MODEL_BUILDS, _OPENCLAW_HOST_SUPPORTED, _PROTOCOLS
    from raven.agent.subagent.presets import third_party_subagent_preset

    if preset == "openclaw" and not _OPENCLAW_HOST_SUPPORTED:
        pytest.skip("The isolated OpenClaw model adapter requires Linux or macOS")
    monkeypatch.setattr(
        "raven.agent.subagent.backends.model_reuse.model_agent_version", lambda cfg: _MODEL_BUILDS[cfg.preset][1]
    )
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.rpc.methods.subagents import subagents_update

    provider = "gemini" if preset == "antigravity" else "custom"
    wire = {"claude_code": "claude-sonnet-4-5", "antigravity": "gemini-3.1-flash-lite"}.get(preset, "gpt-4.1")
    data = json.loads(config_path.read_text())
    data["providers"] = {
        provider: {
            "apiBase": "https://local-model.test" if preset == "antigravity" else "https://local-model.test/v1",
            "apiKey": "synthetic-model-reuse-key",
            "models": [wire],
            "protocol": "chat" if preset == "antigravity" else _PROTOCOLS[preset][0],
        }
    }
    data["subagents"]["agents"] = [{**third_party_subagent_preset(preset), "enabled": False, "model": "native-model"}]
    config_path.write_text(json.dumps(data))
    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "host"))
    cfg = _as_configs(data["subagents"]["agents"])[0]
    snapshot = CapabilitySnapshot(
        agent=cfg.name,
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="ready",
        measured_at_ms=1,
        model_choices=(AcpModelChoice(value="native-model", name="Native", group="Own"),),
    )
    SnapshotStore().record(snapshot)

    async def record(_cfg):
        return snapshot

    monkeypatch.setattr("raven.rpc.methods.subagents.record_capabilities", record)
    reference = {"provider": provider, "model": provider + "/" + wire}
    await subagents_update({"name": cfg.name, "raven_model": reference})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert stored["ravenModel"] == reference
    assert not stored.get("model")
    assert "synthetic-model-reuse-key" not in json.dumps(stored)

    rows = (await subagents_list({"probe": False}))["rows"]
    selected = next(row for row in rows if row["name"] == cfg.name)
    assert selected["raven_model"] == reference
    assert selected["raven_model_choices"]
    assert "synthetic-model-reuse-key" not in json.dumps(selected)

    direct = json.loads(config_path.read_text())
    direct["subagents"]["agents"][0]["ravenModelTransport"] = "direct"
    config_path.write_text(json.dumps(direct))
    await subagents_update({"name": cfg.name, "model": "native-model"})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert "ravenModelTransport" not in stored
    assert stored["model"] == "native-model"
    assert not stored.get("ravenModel")

    await subagents_update({"name": cfg.name, "raven_model": reference})
    await subagents_update({"name": cfg.name, "clear_model": True})
    restored = json.loads(config_path.read_text())
    stored = restored["subagents"]["agents"][0]
    assert not stored.get("model")
    assert not stored.get("ravenModel")
    assert restored["providers"][provider]["apiKey"] == "synthetic-model-reuse-key"


async def test_a_refused_raven_connection_keeps_the_previous_row_and_provider_key(config_path, monkeypatch):
    from raven.agent.subagent.presets import third_party_subagent_preset

    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", lambda cfg: "1.18.25")
    from raven.rpc.methods.subagents import subagents_update

    data = json.loads(config_path.read_text())
    data["providers"] = {
        "custom": {
            "apiBase": "https://models.test/v1",
            "apiKey": "synthetic-model-key",
            "models": ["gpt-4.1"],
            "protocol": "chat",
        }
    }
    data["subagents"]["agents"] = [{**third_party_subagent_preset("opencode"), "enabled": True}]
    config_path.write_text(json.dumps(data))
    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "host"))

    async def refuse(*args, **kwargs):
        raise SubagentNotReadyError("The agent did not use the selected Raven model")

    monkeypatch.setattr("raven.rpc.methods.subagents._refuse_unless_it_answers", refuse)
    with pytest.raises(SubagentNotReadyError):
        await subagents_update({"name": "OpenCode", "raven_model": {"provider": "custom", "model": "custom/gpt-4.1"}})
    stored = json.loads(config_path.read_text())
    assert not stored["subagents"]["agents"][0].get("ravenModel")
    assert stored["providers"]["custom"]["apiKey"] == "synthetic-model-key"


async def test_refresh_on_a_raven_binding_keeps_native_menu_without_launching_original_profile(
    config_path, monkeypatch
):
    from dataclasses import replace

    from raven.acp_client.capabilities import (
        AcpEffortChoice,
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )
    from raven.agent.subagent.presets import third_party_subagent_preset

    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", lambda cfg: "1.18.25")
    data = json.loads(config_path.read_text())
    data["providers"] = {
        "custom": {
            "apiBase": "https://models.test/v1",
            "apiKey": "synthetic-model-key",
            "protocol": "chat",
            "models": ["gpt-4.1"],
        }
    }
    data["subagents"]["agents"] = [
        {
            **third_party_subagent_preset("opencode"),
            "enabled": False,
            "ravenModel": {"provider": "custom", "model": "custom/gpt-4.1"},
        }
    ]
    config_path.write_text(json.dumps(data))
    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "raven"))
    cfg = _as_configs(data["subagents"]["agents"])[0]
    current = CapabilitySnapshot(
        agent=cfg.name,
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="Raven ready",
        measured_at_ms=1,
        model_menu_measured=True,
        model_choices=(AcpModelChoice(value="native-before"),),
        effort_choices=(AcpEffortChoice(value="raven-effort"),),
    )
    SnapshotStore().record(current)

    seen = []

    async def private(agent, **kwargs):
        seen.append(kwargs)
        assert kwargs["env"]["OPENCODE_CONFIG_CONTENT"]
        return replace(current, fingerprint="private", effort_option="thought_level")

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", private)
    result = await subagents_refresh_models({"name": cfg.name, "force": True})
    assert result["ok"]
    assert result["models"][0]["value"] == "native-before"
    stored = SnapshotStore().load([cfg])[cfg.name]
    assert not stored.effort_choices
    assert len(seen) == 1
    assert json.loads(config_path.read_text())["subagents"]["agents"][0]["ravenModel"]["provider"] == "custom"
    data["providers"]["custom"]["models"] = []
    config_path.write_text(json.dumps(data))
    result = await subagents_refresh_models({"name": cfg.name, "force": True})
    assert not result["ok"]
    assert "not configured" in result["detail"]
    assert result["models"][0]["value"] == "native-before"
    data["providers"]["custom"]["models"] = ["gpt-4.1"]
    config_path.write_text(json.dumps(data))
    assert (await subagents_refresh_models({"name": cfg.name, "force": True}))["ok"]


async def test_model_listing_runs_expensive_model_readers_off_the_rpc_thread(config_path, monkeypatch):
    import threading

    from raven.rpc.methods import subagents as api

    owner = threading.get_ident()
    seen = []

    def menu(*args):
        seen.append(threading.get_ident())
        assert seen[-1] != owner
        return {}

    monkeypatch.setattr(api, "_raven_model_menu", menu)
    await api.subagents_list({"probe": False})
    assert seen


async def test_bound_refresh_does_not_start_an_old_probe_after_its_catalogue_read(config_path, monkeypatch):
    import asyncio
    import threading

    from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.config.schema import RavenModelRef, ThirdPartyAcpSubagentConfig
    from raven.rpc.methods import subagents as api

    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "raven"))
    old = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("opencode"))
    old.raven_model = RavenModelRef(provider="custom", model="custom/gpt-5.5")
    newer = old.model_copy(update={"raven_model": RavenModelRef(provider="custom", model="custom/gpt-4.1")})
    live = [old]
    started, release = threading.Event(), threading.Event()

    def catalogue(cfg):
        started.set()
        assert release.wait(5)
        return {"raven_model_choices": [], "raven_model_unavailable": ""}

    async def unexpected_probe(cfg):
        pytest.fail("The old catalogue read must not start a capability probe")

    monkeypatch.setattr(api, "_find", lambda *args: live[0])
    monkeypatch.setattr(api, "_raven_model_menu", catalogue)
    monkeypatch.setattr(api, "record_capabilities", unexpected_probe)
    pending = asyncio.create_task(api.subagents_refresh_models({"name": old.name, "force": True}))
    await asyncio.to_thread(started.wait)
    store = SnapshotStore()
    stored = CapabilitySnapshot(
        agent=newer.name,
        fingerprint=snapshot_fingerprint(newer),
        status="ready",
        detail="new model",
        measured_at_ms=20,
    )
    try:
        live[0] = newer
        store.record(stored)
    finally:
        release.set()
    result = await pending
    assert not result["ok"]
    assert "changed during this read" in result["detail"]
    assert store.load([newer])[newer.name].fingerprint == stored.fingerprint


@pytest.fixture
def bound_move(config_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.agent.subagent.probe import PingResult
    from raven.rpc.methods import subagents

    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "raven"))
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", lambda cfg: "1.18.25")
    monkeypatch.setattr(subagents, "_read_the_shell_again", AsyncMock())
    monkeypatch.setattr(subagents, "ping_agent", AsyncMock(return_value=PingResult(True, "ok")))
    row = {**third_party_subagent_preset("opencode"), "enabled": True, "effort": "high"}
    provider = {
        "apiBase": "https://models.test/v1",
        "apiKey": "synthetic-key",
        "models": ["gpt-4.1", "gpt-5.5"],
        "protocol": "chat",
    }
    config_path.write_text(json.dumps({"subagents": {"agents": [row]}, "providers": {"custom": provider}}))
    verify = AsyncMock()
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    return row, verify


@pytest.mark.parametrize("wire,expected", [("gpt-4.1", None), ("gpt-5.5", "high")])
async def test_bound_move_measures_once_and_checks_saved_effort(config_path, bound_move, wire, expected):
    from raven.acp_client.capabilities import AcpEffortChoice, CapabilitySnapshot, SnapshotStore
    from raven.rpc.methods.subagents import subagents_update

    row, verify = bound_move
    verify.return_value = CapabilitySnapshot(
        row["name"], "private", "ready", "verified", 1, effort_choices=(AcpEffortChoice("high"),)
    )
    ref = {"provider": "custom", "model": f"custom/{wire}"}
    await subagents_update({"name": row["name"], "raven_model": ref})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert stored["ravenModel"] == ref and stored.get("effort") == expected
    verify.assert_awaited_once()
    assert SnapshotStore().load(_as_configs([stored]))[row["name"]].usable


async def test_unmeasured_bound_move_with_saved_effort_restores_native_snapshot(config_path, bound_move):
    from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.rpc.methods.subagents import subagents_update

    row, verify = bound_move
    native = _as_configs([row])[0]
    previous = CapabilitySnapshot(native.name, snapshot_fingerprint(native), "ready", "native", 1)
    SnapshotStore().record(previous)
    verify.return_value = CapabilitySnapshot(native.name, "private", "attention", "timeout", 2)
    ref = {"provider": "custom", "model": "custom/gpt-4.1"}
    with pytest.raises(ConfigValidationError, match="could not read"):
        await subagents_update({"name": native.name, "raven_model": ref})
    verify.assert_awaited_once()
    assert json.loads(config_path.read_text())["subagents"]["agents"][0] == row
    assert SnapshotStore().load([native])[native.name] == previous


async def test_bound_move_measurement_remains_cancellable(config_path, bound_move):
    from raven.rpc.methods.subagents import subagents_update

    row, verify = bound_move
    started = asyncio.Event()

    async def wait_for_cancel(*args, **kwargs):
        started.set()
        await asyncio.Future()

    verify.side_effect = wait_for_cancel
    ref = {"provider": "custom", "model": "custom/gpt-4.1"}
    update = asyncio.create_task(subagents_update({"name": row["name"], "raven_model": ref}))
    await asyncio.wait_for(started.wait(), timeout=5)
    assert await subagents_test_cancel({"name": row["name"]}) == {"cancelled": True}
    with pytest.raises(SubagentNotReadyError, match="cancelled"):
        await asyncio.wait_for(update, timeout=5)
    assert json.loads(config_path.read_text())["subagents"]["agents"][0] == row


@pytest.mark.parametrize("reason", ["model", "quota", "billing"])
async def test_refused_bound_model_keeps_native_capabilities(config_path, bound_move, monkeypatch, reason):
    from unittest.mock import AsyncMock

    from raven.acp_client.capabilities import (
        AcpEffortChoice,
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )
    from raven.agent.subagent.probe import PingResult
    from raven.agent.subagent.probe_state import Remedy
    from raven.rpc.methods import subagents

    row, verify = bound_move
    native = _as_configs([row])[0]
    previous = CapabilitySnapshot(
        native.name,
        snapshot_fingerprint(native),
        "ready",
        "native",
        1,
        can_load=True,
        model_choices=(AcpModelChoice("native-model"),),
        effort_choices=(AcpEffortChoice("high"),),
    )
    store = SnapshotStore()
    store.record(previous)
    verify.return_value = CapabilitySnapshot(native.name, "private", "ready", "destination", 2)
    monkeypatch.setattr(subagents, "ping_agent", AsyncMock(return_value=PingResult(False, "refused", Remedy(reason))))
    ref = {"provider": "custom", "model": "custom/gpt-4.1"}
    with pytest.raises(SubagentNotReadyError) as error:
        await subagents.subagents_update({"name": native.name, "raven_model": ref})
    assert error.value.data["models"] == ["native-model"]
    assert store.load([native]) == {native.name: previous}
    assert json.loads(config_path.read_text())["subagents"]["agents"][0] == row


async def test_empty_provider_model_does_not_break_connector_listing(config_path):
    provider = {
        "apiBase": "https://models.test/v1",
        "apiKey": "test",
        "protocol": "responses",
        "models": ["", "gpt-4.1"],
    }
    config_path.write_text(json.dumps({"providers": {"custom": provider}}))
    rows = (await subagents_list({"probe": False}))["rows"]
    codex = next(r for r in rows if r["preset"] == "codex")
    assert [m["model"] for m in codex["raven_model_choices"]] == ["custom/gpt-4.1"]


async def test_duplicate_connector_name_is_rejected_before_profile_creation(config_path, monkeypatch):
    from unittest.mock import Mock

    from raven.agent.subagent.backends import model_reuse
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.rpc.methods.subagents import subagents_add

    ref = {"provider": "custom", "model": "custom/gpt-4.1"}
    row = {**third_party_subagent_preset("pi"), "ravenModel": ref}
    config_path.write_text(json.dumps({"subagents": {"agents": [row]}}))
    render = Mock()
    monkeypatch.setattr(model_reuse, "prepare_launch", render)
    with pytest.raises(ConfigValidationError, match="duplicate"):
        await subagents_add({"name": row["name"], "preset": "codebuddy", "raven_model": ref})
    render.assert_not_called()


@pytest.mark.parametrize("method", ["add", "update", "toggle", "test", "refresh_models"])
@pytest.mark.parametrize("field", ["raven_model_transport", "ravenModelTransport"])
async def test_unimplemented_transport_overrides_cannot_silently_launch_direct(method, field):
    from raven.rpc.methods import subagents

    call = getattr(subagents, f"subagents_{method}")
    with pytest.raises(ConfigValidationError, match="transport override"):
        await call({"name": "OpenCode", "preset": "opencode", field: "gateway"})


@pytest.fixture
def remote_gateway(config_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from raven.agent.subagent.backends import gateway_host, model_reuse
    from raven.node.model_gateway import ContractError, Refusal
    from raven.rpc.methods import subagents

    config_path.write_text(json.dumps({"subagents": {"agents": []}}))
    monkeypatch.setenv("RAVEN_HOME", str(config_path.parent / "host"))
    monkeypatch.setattr("raven.acp_client.remote.machine", lambda machine: None)
    monkeypatch.setattr(model_reuse, "prepare_launch", Mock(side_effect=AssertionError("direct launch")))
    monkeypatch.setattr(subagents, "record_capabilities", AsyncMock(return_value=None))
    monkeypatch.setattr(subagents, "_refuse_unless_it_answers", AsyncMock())
    ref = {"provider": "custom", "model": "custom/sample"}
    menu = {
        "gateway_choices": [
            {
                **ref,
                "key_id": "demo",
                "key_version": 2,
                "agent_protocol": "chat",
                "upstream_protocol": "chat",
                "revision": 8,
                "capabilities": ["tools", "streaming"],
                "binding_id": "verified",
            }
        ],
        "gateway_status": {
            "connection": "disconnected",
            "upstream": "unreachable",
            "last_sync_ms": 123,
            "revocation": "pending",
            "key_id": "demo",
            "key_version": 2,
            "shared_key": True,
            "issuance_stopped": False,
            "provider_disabled": False,
        },
    }

    def validate(cfg, selected, config, *, binding_id):
        if cfg.machine != "lab" or selected.model_dump() != ref or binding_id != "verified":
            raise ContractError(Refusal.STALE_REVISION)

    monkeypatch.setattr(gateway_host, "validate_gateway", validate)
    monkeypatch.setattr(gateway_host, "gateway_menu", lambda cfg, host: menu if cfg.machine == "lab" else {})
    monkeypatch.setattr(gateway_host, "refresh_gateway_menu", AsyncMock(return_value=menu))
    return {"raven_model": ref, "raven_model_transport": "gateway", "gateway_binding_id": "verified"}


async def test_gateway_draft_sync_and_write_do_not_expose_key_material(config_path, remote_gateway):
    from raven.agent.subagent.backends import gateway_host
    from raven.rpc.methods import subagents
    from raven.rpc.models import SubagentRow, SubagentsRefreshModelsResult

    before = config_path.read_bytes()
    params = {"source": "preset", "name": "opencode", "gateway_only": True, "machine": "lab"}
    result = SubagentsRefreshModelsResult.model_validate(await subagents_refresh_models(params))
    assert result.ok and not result.models
    assert result.gateway_choices[0].binding_id == remote_gateway["gateway_binding_id"]
    draft = gateway_host.refresh_gateway_menu.await_args.args[0]
    assert (draft.name, draft.machine) == ("opencode@lab", "lab")
    assert config_path.read_bytes() == before
    subagents.record_capabilities.assert_not_called()
    subagents._refuse_unless_it_answers.assert_not_called()

    await subagents.subagents_add({"preset": "opencode", "machine": "lab", **remote_gateway})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert stored["ravenModelTransport"] == "gateway"
    assert stored["ravenModel"] == remote_gateway["raven_model"]
    assert "verified" not in str(stored) and "key_id" not in str(stored)
    rows = (await subagents_list({"probe": False}))["rows"]
    row = SubagentRow.model_validate(next(r for r in rows if r["name"] == "opencode@lab"))
    assert not row.raven_model_choices and row.raven_model_transport == "gateway"
    assert row.gateway_status and row.gateway_status.revocation == "pending"
    assert row.gateway_status.connection == "disconnected" and row.gateway_status.upstream == "unreachable"

    before = config_path.read_bytes()
    await subagents_refresh_models({"name": row.name, "force": True})
    subagents.record_capabilities.assert_not_called()
    for extra in ({"gateway_binding_id": "stale"}, {"api_key": "synthetic"}, {"lend_keys": ["custom"]}):
        with pytest.raises(ConfigValidationError):
            await subagents.subagents_update({"name": row.name, **remote_gateway, **extra})
    with pytest.raises(ConfigValidationError):
        await subagents.subagents_update({"name": row.name, "raven_model": remote_gateway["raven_model"]})
    assert config_path.read_bytes() == before
    await subagents.subagents_update({"name": row.name, "clear_model": True})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert not stored.get("ravenModel") and "ravenModelTransport" not in stored
    assert stored["machine"] == "lab"


@pytest.mark.parametrize("change", [{"mcps": ["github"]}, {"allow_mcp_secrets": True}])
async def test_gateway_rejects_incompatible_access_edits(config_path, remote_gateway, change):
    from raven.rpc.methods import subagents

    await subagents.subagents_add({"preset": "opencode", "machine": "lab", **remote_gateway})
    before = config_path.read_bytes()
    with pytest.raises(ConfigValidationError, match="Host MCP"):
        await subagents.subagents_update({"name": "opencode@lab", **change})
    assert config_path.read_bytes() == before
    await subagents.subagents_update({"name": "opencode@lab", "clear_model": True, **change})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert stored.get("mcps") or stored.get("allowMcpSecrets")


async def test_gateway_change_rechecks_device_after_readiness(config_path, remote_gateway, monkeypatch):
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.rpc.methods import subagents

    initial = {**third_party_subagent_preset("opencode"), "machine": "lab", "model": "native"}
    config_path.write_text(json.dumps({"subagents": {"agents": [initial]}}))

    async def change_device(entries, name, **kwargs):
        assert entries[0]["ravenModelTransport"] == "gateway"
        config_path.write_text(json.dumps({"subagents": {"agents": [{**initial, "machine": "other"}]}}))

    monkeypatch.setattr(subagents, "_refuse_unless_it_answers", change_device)
    with pytest.raises(ConfigValidationError, match="device changed"):
        await subagents.subagents_update({"name": initial["name"], **remote_gateway})
    stored = json.loads(config_path.read_text())["subagents"]["agents"][0]
    assert stored["model"] == "native" and stored["machine"] == "other"
    assert not stored.get("ravenModel")


async def test_invalid_extra_provider_does_not_break_the_roster(config_path):
    from raven.agent.subagent.presets import third_party_subagent_preset

    bad = {"apiKey": "synthetic-invalid-key", "protocol": "legacy", "models": ["old"]}
    valid = {
        "apiBase": "https://models.test/v1",
        "apiKey": "synthetic-good-key",
        "protocol": "responses",
        "models": ["gpt-4.1"],
    }
    reference = {"provider": "old_vendor", "model": "old_vendor/old"}
    row = {**third_party_subagent_preset("codex"), "ravenModel": reference}
    data = {"providers": {"old_vendor": bad, "custom": valid}, "subagents": {"agents": [row]}}
    config_path.write_text(json.dumps(data))
    result = await subagents_list({"probe": False})
    codex = next(item for item in result["rows"] if item["name"] == row["name"])
    assert [m["model"] for m in codex["raven_model_choices"]] == ["custom/gpt-4.1"]
    assert codex["raven_model"] == reference and "invalid" in codex["raven_model_unavailable"]
    assert "synthetic-" not in json.dumps(result)
    assert json.loads(config_path.read_text()) == data


@pytest.mark.parametrize("adding", [False, True])
@pytest.mark.parametrize("during", ["ping", "measurement"])
@pytest.mark.parametrize("transport", [None, "direct"])
async def test_direct_binding_rechecks_provider_before_commit(config_path, bound_move, adding, during, transport):
    from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.agent.subagent.probe import PingResult
    from raven.rpc.methods import subagents

    row, verify = bound_move
    row.pop("effort")
    native = _as_configs([row])[0]
    data = json.loads(config_path.read_text())
    data["subagents"]["agents"] = [] if adding else [row]
    config_path.write_text(json.dumps(data))
    previous = CapabilitySnapshot(native.name, snapshot_fingerprint(native), "ready", "native", 1)
    store = SnapshotStore()
    store.record(previous)

    def remove_model():
        data["providers"]["custom"]["models"] = ["gpt-5.5"]
        config_path.write_text(json.dumps(data))

    async def ping(cfg):
        if during == "ping":
            remove_model()
        return PingResult(True, "ok")

    async def measure(*args, **kwargs):
        if during == "measurement":
            remove_model()
        return CapabilitySnapshot(native.name, "private", "ready", "candidate", 2)

    subagents.ping_agent.side_effect = ping
    verify.side_effect = measure
    params = {"raven_model": {"provider": "custom", "model": "custom/gpt-4.1"}}
    if transport:
        params["raven_model_transport"] = transport
    with pytest.raises(ConfigValidationError, match="not configured"):
        if adding:
            await subagents.subagents_add({"preset": row["preset"], **params})
        else:
            await subagents.subagents_update({"name": row["name"], **params})
    subagents.ping_agent.assert_awaited_once()
    assert verify.await_count == int(during == "measurement")
    assert json.loads(config_path.read_text()) == data
    assert store.load([native]) == {native.name: previous}
