"""External agent registration over ACP: schema, snapshot, roster, dispatch.

Everything here runs against ``tests/acp_stub_server.py`` as a real child process,
so the launch path, the read loop and teardown are exercised rather than mocked.
The three regression classes at the bottom are the ones worth naming: each is a
place where an acp entry walks into code written for the cli transport and would
fail *silently* -- reporting a working agent as stateless, sharing one test verdict
between two agents, or showing a green light for an agent that cannot run a task.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import os
import shlex
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from loguru import logger

from raven.acp_client.acp_agent import (
    _SESSION_STATE,
    AcpAgentBackend,
    AcpEmptyTurnError,
    _records_of,
    _session_state,
)
from raven.acp_client.acp_dialects import ToolCall
from raven.acp_client.capabilities import (
    AcpEffortChoice,
    AcpMode,
    AcpModelChoice,
    CapabilitySnapshot,
    SnapshotStore,
    _read_session_model_choices,
    read_session_current_model,
    read_session_effort,
    relearn_session_menus,
    snapshot_fingerprint,
    verify_agent,
)
from raven.acp_client.pool import _SessionRouter, close_pool, get_pool
from raven.acp_client.protocol import AcpError, AcpRemoteError
from raven.agent.subagent.backends import (
    acp_snapshot_for,
    agent_meta,
    build_third_party_backend,
    third_party_agent_meta,
)
from raven.agent.subagent.instances import InstanceRegistry
from raven.agent.subagent.manager import SubagentManager
from raven.agent.subagent.probe import capabilities_wanted, probe_one, record_capabilities, run_test
from raven.agent.subagent.probe_state import fingerprint
from raven.agent.subagent.registry import _row_for
from raven.config.schema import SubagentsConfig, ThirdPartyAcpSubagentConfig, ThirdPartyCliSubagentConfig
from raven.config.update_subagents import reject_unsupported_acp_fields
from raven.utils.commands import command_quote
from raven.utils.pid import pid_alive
from tests._windows_dirs import scratch_root, windows_removal

_STUB = Path(__file__).with_name("acp_stub_server.py")


def stub_config(
    name: str = "stub", *, mode: str = "ok", env: dict[str, str] | None = None, **kw: Any
) -> ThirdPartyAcpSubagentConfig:
    return ThirdPartyAcpSubagentConfig(
        name=name,
        command=f"{command_quote(sys.executable)} {command_quote(str(_STUB))}",
        env={"ACP_STUB_MODE": mode, **(env or {})},
        ready_timeout_ms=kw.pop("ready_timeout_ms", 15000),
        **kw,
    )


@pytest.fixture(autouse=True)
async def _no_pooled_connections():
    """Close pooled connections between tests.

    The pool is process state by design (two backends of one agent must share a
    connection), so without this a stub process would outlive its test and the
    next test would be handed a connection configured for a different mode.
    The session records are module state for the same reason -- a hot apply
    replaces the backend while the session continues -- held per pool slot, and
    they are cleared with the pool so no record outlives the test that made it.
    """
    _SESSION_STATE.clear()
    yield
    await close_pool()


# ---- schema ----------------------------------------------------------------


def test_acp_entry_keeps_only_launch_fields() -> None:
    cfg = SubagentsConfig(agents=[{"name": "a", "kind": "acp", "command": "hermes acp"}]).agents[0]
    assert cfg.kind == "acp"
    assert cfg.command == "hermes acp"
    assert not hasattr(cfg, "resume_command")
    assert not hasattr(cfg, "transcript_format")


def test_cli_declarations_on_an_acp_entry_are_dropped_not_fatal(caplog) -> None:
    """A stored config carrying one must still load, or raven cannot start.

    The whole point of the load/write split: raising here would take the config
    down, and the UI that could remove the field sits behind that config.
    """
    entries = [
        {
            "name": "a",
            "kind": "acp",
            "command": "hermes acp",
            "resumeCommand": "hermes acp --resume {agent_id}",
            "transcriptFormat": "text",
            "stateful": True,
        }
    ]
    cfg = SubagentsConfig(agents=entries).agents[0]
    assert cfg.name == "a"
    assert not hasattr(cfg, "resume_command")


def test_write_path_rejects_cli_declarations_on_an_acp_entry() -> None:
    with pytest.raises(ValueError, match="not supported for kind 'acp'"):
        reject_unsupported_acp_fields([{"name": "a", "kind": "acp", "command": "x acp", "transcriptFormat": "text"}])
    # Snake spelling must not slip past the camel check.
    with pytest.raises(ValueError, match="not supported for kind 'acp'"):
        reject_unsupported_acp_fields([{"name": "a", "kind": "acp", "command": "x acp", "reads_local_files": True}])


def test_write_path_rejects_a_task_placeholder_in_an_acp_command() -> None:
    with pytest.raises(ValueError, match="starts a\n?\\s*server|server, not one task"):
        reject_unsupported_acp_fields([{"name": "a", "kind": "acp", "command": "hermes acp {prompt}"}])


def test_write_path_leaves_cli_and_openai_entries_alone() -> None:
    reject_unsupported_acp_fields(
        [
            {"name": "c", "kind": "cli", "command": "claude -p {prompt}", "transcriptFormat": "text"},
            {"name": "o", "kind": "openai", "baseUrl": "https://x/v1", "model": "m"},
        ]
    )


def test_a_legacy_cli_entry_keeps_its_preset_and_is_offered_an_upgrade() -> None:
    """One preset per agent means a stored entry on the older transport is still
    that preset's -- which is what turns the mismatch into an upgrade offer.

    Matching on kind instead would read it as hand-written: the upgrade would
    disappear and the Presets group would offer the agent again as unconfigured,
    inviting a second copy.
    """
    from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS
    from raven.rpc.methods.subagents import _upgrade_transport

    legacy = SubagentsConfig(agents=[{"name": "codex", "kind": "cli", "command": "codex exec --json {prompt}"}]).agents[
        0
    ]
    assert legacy.preset == "codex"
    assert THIRD_PARTY_SUBAGENT_PRESETS["codex"]["kind"] == "acp"
    assert _upgrade_transport(legacy, "config") == "acp"

    # An entry already on the preset's transport is current, and a preset row is
    # by definition current.
    current = SubagentsConfig(agents=[dict(THIRD_PARTY_SUBAGENT_PRESETS["codex"])]).agents[0]
    assert _upgrade_transport(current, "config") is None
    assert _upgrade_transport(legacy, "preset") is None


# ---- capability snapshot ---------------------------------------------------


async def test_verify_reads_capabilities_from_the_handshake() -> None:
    snapshot = await verify_agent(stub_config())
    assert snapshot.status == "ready"
    assert snapshot.usable
    assert (snapshot.agent_name, snapshot.agent_version) == ("stub-agent", "9.9.9")
    assert snapshot.protocol_version == 1
    assert (snapshot.can_resume, snapshot.can_fork, snapshot.can_load) == (True, True, True)
    assert (snapshot.mcp_http, snapshot.mcp_sse) == (True, False)
    assert snapshot.prompt_modalities == ("text", "image")
    # Only entries that actually carry a modelId are advertised; the third stub
    # entry has none and must not become an invented id.
    assert snapshot.available_models == ("stub:model-a", "stub:model-b")
    # Same tolerance for the sibling key: the third stub entry carries no id and
    # must not become one the model would be offered and the agent then refuse.
    assert [m.id for m in snapshot.available_modes] == ["fast", "deep"]
    assert snapshot.available_modes[1].description == "searches longer"
    # The stable model surface, which is where the agents this host drives put
    # their menu: one configOptions entry with category "model". The entry beside
    # it carries a different category and must not be mistaken for it, and the
    # third choice has no value and must not become an invented id.
    assert [(c.value, c.name, c.group) for c in snapshot.model_choices] == [
        ("stub:model-a", "model-a", "Stub"),
        ("stub:model-b", "model-b", "Stub"),
    ]
    # The reasoning effort is a second option, not part of the model ids: the
    # entry is found by its thought_level category and keeps its own id, which
    # is what a later session/set_config_option sends the value through.
    assert snapshot.effort_option == "effort"
    assert [(c.value, c.name) for c in snapshot.effort_choices] == [
        ("low", "low"),
        ("high", "high"),
        ("max", "max"),
        ("default", "default"),
    ]
    assert snapshot.auth_methods == ("stub-auth",)


async def test_a_capability_probe_never_runs_the_agent_in_the_subagent_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe measures the agent's own menu. The sub-agent role narrows that menu
    to a one-model stub, so a probe that inherits the role records the stub as a
    measurement and the row reads "not measured yet" forever."""
    from raven.acp_client import capabilities as caps
    from raven.acp_client.protocol import AcpConnectionError

    seen: list[dict[str, str]] = []

    async def _refuse(**kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        raise AcpConnectionError("recorded only")

    monkeypatch.setattr(caps.AcpClient, "launch", _refuse)

    await verify_agent(stub_config())
    await verify_agent(stub_config(), env={"RAVEN_SUBAGENT": "1"})

    assert len(seen) == 2
    assert all(env["RAVEN_SUBAGENT"] == "0" for env in seen)


async def test_a_capability_probe_spawns_the_agent_outside_the_subagent_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The child's own environment, not the dict handed to ``launch``.

    ``launch`` composes the environment it spawns with -- the login shell's,
    this host's identity, the sub-agent role, then the caller's map -- so a
    test that stops at the ``launch`` argument cannot see that composition: it
    passes even when the role is merged after the caller's map and overrides
    the ``RAVEN_SUBAGENT=0`` a probe sets. The spawn is the only place the
    composed environment is observable.

    One limitation: a Raven agent on this interpreter is started by the fork
    template instead, which resets ``os.environ`` from the request's own env in
    another process state. That path is not covered here; the stub agent takes
    the direct spawn both here and on a machine.
    """
    spawned: list[dict[str, str]] = []

    async def _refuse_spawn(*argv: Any, **kwargs: Any) -> Any:
        spawned.append(dict(kwargs.get("env") or {}))
        raise OSError("recorded only")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _refuse_spawn)

    await verify_agent(stub_config(), env={"RAVEN_SUBAGENT": "1"})

    assert spawned, "the probe never reached a spawn"
    assert all(env["RAVEN_SUBAGENT"] == "0" for env in spawned)


async def test_a_capability_probe_on_a_machine_gives_the_caller_env_the_last_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A remote probe's environment is composed where the channel opens.

    There is no local spawn to intercept -- the agent runs on the machine -- so
    the env handed to ``open_channel`` is the one its launcher receives. The
    role overlay is applied at that call, and the caller's ``RAVEN_SUBAGENT=0``
    has to be merged after it, or the probe measures the sub-agent's stubbed
    menu again.
    """
    from raven.acp_client import capabilities as caps
    from raven.ops import remote_path

    sent: list[dict[str, str]] = []

    class _Link:
        async def open_channel(self, machine_id: str, **kwargs: Any) -> Any:
            sent.append(dict(kwargs.get("env") or {}))
            raise remote_path.NodeCallError("recorded only")

    async def _reach(machine_id: str, command: str, env: dict[str, str]) -> Any:
        return caps._OnMachine(link=_Link(), target=SimpleNamespace(label="box"))

    monkeypatch.setattr(caps, "_reach", _reach)

    await verify_agent(stub_config(machine="box"), env={"RAVEN_SUBAGENT": "1"})

    assert sent, "the probe never opened a channel"
    assert all(env["RAVEN_SUBAGENT"] == "0" for env in sent)


def test_the_per_session_mcp_promise_is_read_from_meta_and_survives_storage() -> None:
    """``_meta``, by presence, and through the row a snapshot is stored as.

    No spec field carries this: a raven build that answers ``mcpServers`` with
    ``-32602`` reports the same ``mcpCapabilities`` object as one that connects
    it, so the declaration is the only signal -- and a field that did not survive
    ``to_row`` / ``from_row`` would read as absent on every dispatch after the
    one that measured it.
    """
    from raven.acp_client.capabilities import handshake_of
    from raven.acp_client.protocol import SESSION_MCP_CAPABILITY

    def caps(meta: dict | None) -> dict:
        agent: dict = {"mcpCapabilities": {"http": True}}
        if meta is not None:
            agent["_meta"] = meta
        return {"agentCapabilities": agent}

    # The schema spells "supported" as an empty object, so truthiness would read
    # a declaration as no declaration.
    assert handshake_of(caps({SESSION_MCP_CAPABILITY: {}})).session_mcp is True
    assert handshake_of(caps({"raven.steer": {}})).session_mcp is False
    assert handshake_of(caps(None)).session_mcp is False
    assert handshake_of(caps({})).session_mcp is False
    # Transport flags are a different question and must not answer this one.
    assert handshake_of(caps(None)).mcp_http is True

    stored = CapabilitySnapshot(
        agent="a", fingerprint="fp", status="ready", detail="", measured_at_ms=1, session_mcp=True
    )
    assert stored.to_row()["sessionMcp"] is True
    assert CapabilitySnapshot.from_row(stored.to_row()) == stored
    # A row written before the field existed degrades to "did not promise".
    older = {k: v for k, v in stored.to_row().items() if k != "sessionMcp"}
    assert CapabilitySnapshot.from_row(older).session_mcp is False


def test_a_snapshot_row_with_a_malformed_effort_list_reads_as_none() -> None:
    stored = CapabilitySnapshot(agent="a", fingerprint="fp", status="ready", detail="", measured_at_ms=1)
    row = stored.to_row()
    row["effortChoices"] = "not a list"
    assert CapabilitySnapshot.from_row(row).effort_choices == ()


def test_a_grouped_effort_option_is_read_and_junk_entries_are_skipped() -> None:
    option, current, choices = read_session_effort(
        {
            "configOptions": [
                {
                    "id": "effort",
                    "category": "thought_level",
                    "currentValue": "low",
                    "options": [
                        "junk",
                        {"group": "ladder", "options": [{"value": "high", "name": "High"}]},
                    ],
                }
            ]
        }
    )
    assert (option, current) == ("effort", "low")
    assert choices == (AcpEffortChoice(value="high", name="High"),)


def _qoder_menus() -> dict:
    """A synthetic pair of ``category: "model"`` entries, effort first.

    Every Qoder 1.1.45 handshake captured so far lists ``mode``, ``model``,
    ``reasoning_effort`` -- model first, effort second -- but that order is not
    treated as a guarantee. This fixture reverses it deliberately to reproduce
    the shape in which a positional read would take the effort ladder as the
    model menu. It is not evidence of what Qoder sends.
    """
    return {
        "configOptions": [
            {
                "id": "reasoning_effort",
                "name": "Reasoning Effort",
                "category": "model",
                "currentValue": "max",
                "options": [{"value": "high"}, {"value": "max"}, {"value": "none"}],
            },
            {
                "id": "model",
                "name": "Model",
                "category": "model",
                "currentValue": "deepseek/deepseek-v4-pro-pg",
                "options": [
                    {"value": "deepseek/deepseek-v4-pro-pg", "name": "DeepSeek-V4-Pro (DeepSeek)"},
                ],
            },
        ]
    }


def test_the_model_menu_is_the_entry_named_model_not_the_first_one_categorised_so() -> None:
    """Qoder 1.1.45 sends its reasoning-effort ladder as a second entry with
    ``category: "model"``. The id is what tells the two apart; reading by
    position turns the effort levels into the model menu the moment the agent
    reorders its options, and the stored current model becomes an effort level.
    """
    qoder_shaped = _qoder_menus()

    assert [c.value for c in _read_session_model_choices(qoder_shaped)] == ["deepseek/deepseek-v4-pro-pg"]
    assert read_session_current_model(qoder_shaped) == "deepseek/deepseek-v4-pro-pg"


def test_an_effort_option_mislabelled_as_model_is_still_read_as_effort() -> None:
    """Qoder 1.1.45 files ``reasoning_effort`` under ``category: "model"`` rather
    than the protocol's ``thought_level``. Its id is what remains to recognise
    it by; leaving it unread drops a ladder the agent does offer.
    """
    option, current, choices = read_session_effort(_qoder_menus())

    assert (option, current) == ("reasoning_effort", "max")
    assert [c.value for c in choices] == ["high", "max", "none"]
    assert [(c.value, c.name) for c in choices] == [("high", ""), ("max", ""), ("none", "")]

    plain_model = {
        "configOptions": [
            {"id": "model", "name": "Model", "category": "model", "currentValue": "m", "options": [{"value": "m"}]}
        ]
    }
    assert read_session_effort(plain_model) == ("", "", ()), "a model entry is not an effort menu"


def test_an_effort_only_menu_leaves_the_model_menu_empty() -> None:
    """An agent can pin its model and still offer an effort ladder. Qoder files
    that ladder under ``category: "model"``, so a category fallback with no model
    entry beside it must not turn the ladder into the model menu.
    """
    effort_only = {"configOptions": [_qoder_menus()["configOptions"][0]]}

    assert _read_session_model_choices(effort_only) == ()
    assert read_session_current_model(effort_only) == ""

    option, current, choices = read_session_effort(effort_only)

    assert (option, current) == ("reasoning_effort", "max")
    assert [c.value for c in choices] == ["high", "max", "none"]


def test_a_model_menu_under_another_id_is_read_through_the_category_fallback() -> None:
    """An agent may spell the model entry's id differently from ``model``.

    ``category: "model"`` is then the only thing naming the entry, and the
    fallback must take it while still skipping one whose id says it is effort.
    Without the fallback the model menu reads empty and its current value is
    lost.
    """
    renamed = {
        "configOptions": [
            {
                "id": "model_menu",
                "name": "Model",
                "category": "model",
                "currentValue": "gpt-x",
                "options": [{"value": "gpt-x"}, {"value": "gpt-y"}],
            }
        ]
    }

    assert [c.value for c in _read_session_model_choices(renamed)] == ["gpt-x", "gpt-y"]
    assert read_session_current_model(renamed) == "gpt-x"


def test_a_model_menu_whose_label_mentions_effort_is_still_a_model_menu() -> None:
    """A display name is not evidence about an entry's role.

    The id ``model_menu`` is a plain machine name; the label "Effort-aware
    model" describes the models, not an effort ladder. Reading the label as
    effort left the model menu empty and surfaced the real model ids as effort
    levels.
    """
    labelled = {
        "configOptions": [
            {
                "id": "model_menu",
                "name": "Effort-aware model",
                "category": "model",
                "currentValue": "gpt-x",
                "options": [{"value": "gpt-x"}, {"value": "gpt-y"}],
            }
        ]
    }

    assert [c.value for c in _read_session_model_choices(labelled)] == ["gpt-x", "gpt-y"]
    assert read_session_current_model(labelled) == "gpt-x"
    assert read_session_effort(labelled) == ("", "", ())


@pytest.mark.parametrize("option_id", ["thoughtful-menu", "effortless"])
def test_a_model_menu_whose_id_contains_effort_as_a_substring_is_still_a_model_menu(option_id: str) -> None:
    """The id words must be whole segments, not substrings.

    ``thoughtful-menu`` and ``effortless`` are model ids whose spelling happens
    to contain ``thought`` or ``effort``. Matching the substring skipped the
    model entry and surfaced its model ids as effort levels, which the same ids
    did not do before the id-only rule.
    """
    shaped = {
        "configOptions": [
            {
                "id": option_id,
                "name": "Model",
                "category": "model",
                "currentValue": "gpt-x",
                "options": [{"value": "gpt-x"}, {"value": "gpt-y"}],
            }
        ]
    }

    assert [c.value for c in _read_session_model_choices(shaped)] == ["gpt-x", "gpt-y"]
    assert read_session_current_model(shaped) == "gpt-x"
    assert read_session_effort(shaped) == ("", "", ())


@pytest.mark.parametrize("option_id", ["efforts", "thoughts"])
def test_a_plural_effort_id_is_read_as_effort(option_id: str) -> None:
    """The plural is a whole segment, not a word to ignore.

    An agent spelling its ladder ``efforts`` or ``thoughts`` advertises the same
    option as the singular forms, which the segment rule matched alone. The
    plural remains a whole segment, so recognising it does not reopen the
    ``effortless`` substring case.
    """
    plural = {
        "configOptions": [
            {
                "id": option_id,
                "name": "Reasoning",
                "category": "model",
                "currentValue": "high",
                "options": [{"value": "low"}, {"value": "high"}],
            }
        ]
    }

    option, current, choices = read_session_effort(plural)
    assert (option, current) == (option_id, "high")
    assert [c.value for c in choices] == ["low", "high"]


def test_an_id_that_negates_effort_is_still_a_model_menu() -> None:
    """A negated effort word names the absence of effort, not a ladder.

    ``no_effort_needed`` is a model id: reading its ``effort`` segment as a
    ladder skipped the model entry and left the model menu empty. The negator
    immediately before the word is what tells the two apart; the measured ids
    ``effort``, ``reasoning_effort`` and ``thought_level`` have none there.
    """
    negated = {
        "configOptions": [
            {
                "id": "no_effort_needed",
                "name": "Model",
                "category": "model",
                "currentValue": "gpt-x",
                "options": [{"value": "gpt-x"}, {"value": "gpt-y"}],
            }
        ]
    }

    assert [c.value for c in _read_session_model_choices(negated)] == ["gpt-x", "gpt-y"]
    assert read_session_current_model(negated) == "gpt-x"
    assert read_session_effort(negated) == ("", "", ())


def test_a_name_only_effort_hint_is_not_an_effort_signal() -> None:
    """The label is not a signal, even when the id carries neither word.

    An entry with id ``reasoning`` and name "Reasoning effort" is deliberately
    not read as an effort menu: no measured agent has that shape, and reading
    the name would restore the display-label false positive the id-only rule
    exists to avoid. Beside a real ``model`` entry the model menu stays intact;
    on its own the category fallback still takes it as the model menu.
    """
    name_only = {
        "id": "reasoning",
        "name": "Reasoning effort",
        "category": "model",
        "currentValue": "high",
        "options": [{"value": "high"}, {"value": "max"}, {"value": "none"}],
    }
    model = {
        "id": "model",
        "name": "Model",
        "category": "model",
        "currentValue": "gpt-x",
        "options": [{"value": "gpt-x"}],
    }
    beside_model = {"configOptions": [name_only, model]}

    assert read_session_effort(beside_model) == ("", "", ())
    assert [c.value for c in _read_session_model_choices(beside_model)] == ["gpt-x"]
    assert read_session_current_model(beside_model) == "gpt-x"

    alone = {"configOptions": [name_only]}

    assert read_session_effort(alone) == ("", "", ())
    assert [c.value for c in _read_session_model_choices(alone)] == ["high", "max", "none"]
    assert read_session_current_model(alone) == "high"


def test_a_mode_menu_of_effort_levels_is_offered_as_reasoning_effort() -> None:
    """Pi, Grok, Kimi and DSH advertise effort as `modes`, not as thought_level.

    The menu is taken as effort only when every id is a level name; the parser
    has nothing else to go on, so one permission mode in the list disqualifies
    the whole menu.
    """
    cfg = stub_config("a")
    effort_like = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
    )
    assert [(c.value, c.name) for c in effort_like.mode_efforts()] == [("low", "Low"), ("high", "High")]
    assert [c.value for c in agent_meta(cfg, snapshot=effort_like).effort_choices] == ["low", "high"]

    permission_modes = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(
            AcpMode("default", "Default"),
            AcpMode("acceptEdits", "Accept edits"),
            AcpMode("plan", "Plan"),
        ),
    )
    assert permission_modes.mode_efforts() == ()
    assert agent_meta(cfg, snapshot=permission_modes).effort_choices == ()


@pytest.mark.parametrize(
    "modes",
    [
        (AcpMode("default", "Default"),),
        (AcpMode("none", "None"),),
        (AcpMode("default", "Default"), AcpMode("none", "None")),
    ],
)
def test_a_mode_menu_naming_no_level_is_not_an_effort_menu(modes: tuple[AcpMode, ...]) -> None:
    """``default`` and ``none`` are in the level vocabulary because a real effort
    menu may carry them beside its levels. On their own they name no level at
    all: an agent whose only mode is ``default`` would otherwise grow an Effort
    picker offering ``default``, and an instance mode override on it would
    withhold the row's effort."""
    neutral = CapabilitySnapshot(
        agent="a", fingerprint="fp", status="ready", detail="", measured_at_ms=1, available_modes=modes
    )
    assert neutral.mode_efforts() == ()
    assert agent_meta(stub_config("a"), snapshot=neutral).effort_choices == ()

    with_a_level = replace(neutral, available_modes=(*modes, AcpMode("high", "High")))
    assert [c.value for c in with_a_level.mode_efforts()] == [*(m.id for m in modes), "high"]


def test_one_derivation_names_a_snapshots_menus_and_the_channel_its_effort_takes() -> None:
    """A refresh, the roster and the dispatch resolver all read a row's menus
    through ``acp_menus``. The channel is part of the answer: a mode menu that is
    the effort menu shares its channel with an instance's mode override, and the
    resolver has to know that to rank the two."""
    from raven.agent.subagent.backends import acp_menus

    levels = (AcpMode("low", "Low"), AcpMode("high", "High"))
    base: dict[str, Any] = {"agent": "a", "fingerprint": "fp", "status": "ready", "detail": "", "measured_at_ms": 1}
    thought = CapabilitySnapshot(
        **base, available_modes=levels, effort_choices=(AcpEffortChoice("max", "Max"),), effort_option="effort"
    )
    modes = CapabilitySnapshot(**base, available_modes=levels)

    assert [c.value for c in acp_menus(thought).efforts] == ["max"] and not acp_menus(thought).effort_via_modes
    assert [c.value for c in acp_menus(modes).efforts] == ["low", "high"] and acp_menus(modes).effort_via_modes
    assert acp_menus(None) == ((), (), False)
    cfg = stub_config("a")
    assert agent_meta(cfg, snapshot=modes).effort_via_modes is True
    assert agent_meta(cfg, snapshot=thought).effort_via_modes is False


def test_a_thought_level_menu_wins_over_effort_like_modes() -> None:
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("high", "High"),),
        effort_choices=(AcpEffortChoice("low", "low"),),
    )
    assert snapshot.mode_efforts() == ()


def test_ravens_own_modes_are_run_tiers_not_reasoning_effort() -> None:
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        agent_name="raven",
        available_modes=(AcpMode("medium", "Medium"), AcpMode("high", "High")),
    )
    assert snapshot.mode_efforts() == ()


async def test_an_effort_on_a_mode_menu_is_sent_through_set_mode() -> None:
    """The row's effort wins over the tier sent just before it; a clear sends
    the mode the session opened on back, because set_mode has no unset."""
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
    )
    calls: list[tuple[str, dict]] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            calls.append((method, params))
            return {}

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    client = _Client()
    backend._note_session_mode(client, "s1", {"modes": {"currentModeId": "low"}})

    await backend._set_effort(client, "s1", "high", fallback_mode=None, budget=1)
    await backend._set_effort(client, "s1", None, fallback_mode=None, budget=1)

    assert calls == [
        ("session/set_mode", {"sessionId": "s1", "modeId": "high"}),
        ("session/set_mode", {"sessionId": "s1", "modeId": "low"}),
    ]


async def test_a_cleared_effort_leaves_the_tier_already_sent_in_place() -> None:
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
    )
    calls: list[tuple[str, dict]] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            calls.append((method, params))
            return {}

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    client = _Client()

    await backend._set_effort(client, "s1", "high", fallback_mode="low", budget=1)
    await backend._set_effort(client, "s1", None, fallback_mode="low", budget=1)

    assert calls[-1] == ("session/set_mode", {"sessionId": "s1", "modeId": "low"})


async def test_effort_refusals_and_missing_baselines_do_not_escape() -> None:
    """Every refusal arm leaves the turn runnable, and a clear with no recorded
    baseline says why once instead of sending a guessed value."""
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
        effort_choices=(AcpEffortChoice("low", "Low"), AcpEffortChoice("high", "High")),
        effort_option="effort",
    )
    calls: list[tuple[str, dict]] = []

    class _Client:
        def __init__(self, error: Exception | None = None) -> None:
            self.error = error

        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            calls.append((method, params))
            if self.error is not None:
                raise self.error
            return {}

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    # One connection per backend: the effort record is held per connection, so
    # the refusals are this client's answers rather than other connections'.
    client = _Client()
    backend._note_session_mode(client, None, {})
    backend._note_session_effort(client, None, {})

    state = _session_state(client, "s1")
    state.pushed = "high"
    await backend._set_effort(client, "s1", None, budget=1)
    client.error = AcpRemoteError("session/set_config_option", -32000, "no")
    await backend._set_effort(client, "s1", "high", budget=1)
    client.error = AcpError("broken")
    await backend._set_effort(client, "s1", "high", budget=1)

    mode_snapshot = CapabilitySnapshot(
        agent="b",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
    )
    mode_backend = AcpAgentBackend(name="b", command="unused", snapshot=mode_snapshot)
    mode_client = _Client()
    await mode_backend._set_effort(mode_client, "s2", None, budget=1)
    mode_state = _session_state(mode_client, "s2")
    mode_state.mode_pushed = "high"
    await mode_backend._set_effort(mode_client, "s2", None, budget=1)
    mode_state.mode_baseline = "low"
    mode_client.error = AcpRemoteError("session/set_mode", -32000, "no")
    await mode_backend._set_effort(mode_client, "s2", "high", budget=1)
    mode_client.error = AcpError("broken")
    await mode_backend._set_effort(mode_client, "s2", "high", budget=1)

    assert calls  # every attempt reached the wire; none escaped as an exception


async def test_a_transport_failure_setting_an_effort_names_the_effort_and_the_session() -> None:
    """The warning a reader debugs an unapplied effort from must put each value
    in its own slot: the session id is not an effort, and the effort is not a
    session."""
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        effort_choices=(AcpEffortChoice("high", "High"),),
        effort_option="effort",
    )

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            raise AcpError("broken")

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    with _loguru_capture("WARNING") as captured:
        await backend._set_effort(_Client(), "sess-123", "high", budget=1)

    assert any("could not set effort 'high' on session sess-123" in line for line in captured), captured


async def test_an_effort_the_sessions_own_model_does_not_take_is_not_pushed() -> None:
    """The row's effort is checked against the row's own model, but an instance
    can be moved to another one. The model switch answers with that model's
    options, so the session knows its own menu: an effort it does not hold is
    said once and not sent, rather than refused by the agent on every turn. A
    rung the new model does take still goes out."""
    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        effort_choices=(AcpEffortChoice("low", "Low"), AcpEffortChoice("max", "Max")),
        effort_option="effort",
    )
    sent: list[tuple[str, dict]] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            sent.append((method, params))
            return {}

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    client = _Client()
    backend._note_session_effort(client, "s1", _menu_reply(efforts=[{"value": "low"}, {"value": "max"}]))
    no_rungs = _menu_reply(models=[{"value": "prov/B", "name": "B"}])
    backend._note_session_effort(client, "s1", no_rungs)

    with _loguru_capture("WARNING") as captured:
        await backend._set_effort(client, "s1", "max", budget=1)
        await backend._set_effort(client, "s1", "max", budget=1)
    assert sent == [], "the session's model offers no effort, so nothing is sent"
    assert len([line for line in captured if "offers no effort 'max'" in line]) == 1, captured

    backend._note_session_effort(client, "s1", _menu_reply(efforts=[{"value": "low"}]))
    await backend._set_effort(client, "s1", "max", budget=1)
    assert sent == [], "a menu without the rung is the same answer"

    backend._note_session_effort(client, "s1", _menu_reply(efforts=[{"value": "max"}]))
    await backend._set_effort(client, "s1", "max", budget=1)
    assert sent == [("session/set_config_option", {"sessionId": "s1", "configId": "effort", "value": "max"})]

    unknown = AcpAgentBackend(name="b", command="unused", snapshot=snapshot)
    other = _Client()
    await unknown._set_effort(other, "s9", "max", budget=1)
    assert sent[-1][1]["sessionId"] == "s9", "a session that never named its menu is sent the pick as before"


@pytest.mark.parametrize(
    ("effort", "refuse", "expected"),
    [
        ("low", (), ["low"]),
        ("low", ("low",), ["low", "medium"]),
        (None, (), ["medium"]),
    ],
)
async def test_an_effort_on_the_mode_channel_is_the_only_mode_its_session_is_put_on(
    tmp_path: Path, effort: str | None, refuse: tuple[str, ...], expected: list[str]
) -> None:
    """On an agent whose mode menu is its effort menu, the tier and the effort go
    out on one channel and the effort is sent last, so sending the tier first
    switched every turn's session twice for nothing. The tier is sent only when
    there is no effort, or when the agent refuses the one there is."""
    modes = (AcpMode("low", "Low"), AcpMode("medium", "Medium"), AcpMode("high", "High"))
    snapshot = CapabilitySnapshot(
        agent="pi", fingerprint="fp", status="ready", detail="", measured_at_ms=1, available_modes=modes
    )
    put_on: list[str] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            if method == "session/new":
                menu = [{"id": m.id, "name": m.name} for m in modes]
                return {"sessionId": "s1", "modes": {"currentModeId": "high", "availableModes": menu}}
            if method == "session/set_mode":
                put_on.append(params["modeId"])
                if params["modeId"] in refuse:
                    raise AcpRemoteError("session/set_mode", -32602, "no such mode")
            return {}

    backend = AcpAgentBackend(
        name="pi", command="unused", snapshot=snapshot, registry=InstanceRegistry(path=tmp_path / "i.json")
    )
    await backend._open_session(
        _Client(),
        cwd=str(tmp_path),
        skey="s",
        handle="h1",
        budget=1,
        mcp_servers=[],
        mode="medium",
        session_effort=effort,
    )

    assert put_on == expected


async def test_an_instance_mode_override_is_the_last_mode_its_session_is_put_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lane end to end on a mode menu that is the effort menu: the manager
    resolves both values, the real ``_open_session`` sends them, and the row's
    effort must not land after the person's instance override on the one
    channel the two share."""
    modes = (AcpMode("low", "Low"), AcpMode("medium", "Medium"), AcpMode("high", "High"))
    snapshot = CapabilitySnapshot(
        agent="pi", fingerprint="fp", status="ready", detail="", measured_at_ms=1, available_modes=modes
    )
    monkeypatch.setattr("raven.agent.subagent.registry.acp_snapshot_for", lambda cfg: snapshot)
    monkeypatch.setattr(
        "raven.agent.subagent.manager.get_registry", lambda: InstanceRegistry(path=tmp_path / "manager.json")
    )
    mgr = SubagentManager(
        provider=_StubProvider(),
        workspace=tmp_path,
        agents=[ThirdPartyAcpSubagentConfig(name="pi", command="pi --acp", effort="low")],
    )
    mgr.set_instance_mode("s", "pi", "h1", "high")
    put_on: list[str] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            if method == "session/new":
                menu = [{"id": m.id, "name": m.name} for m in modes]
                return {"sessionId": "s1", "modes": {"currentModeId": "medium", "availableModes": menu}}
            if method == "session/set_mode":
                put_on.append(params["modeId"])
            return {}

    backend = AcpAgentBackend(
        name="pi", command="unused", snapshot=snapshot, registry=InstanceRegistry(path=tmp_path / "i.json")
    )
    await backend._open_session(
        _Client(),
        cwd=str(tmp_path),
        skey="s",
        handle="h1",
        budget=1,
        mcp_servers=[],
        mode=mgr.resolve_mode("s", "pi", "h1"),
        session_effort=mgr.session_effort_for("s", "pi", "h1"),
    )

    assert put_on == ["high"]


@pytest.mark.parametrize("channel", ["config_option", "mode"])
async def test_two_connections_holding_one_session_id_keep_separate_effort_records(channel: str) -> None:
    """The pool holds one connection per parent binding under one agent name,
    and each process numbers its own sessions, so two of them can both hold
    ``s1``. A record keyed by agent and session id alone was shared between
    them: clearing one emptied the other's note of what it pushed, and the
    second session was never sent back."""
    snapshot = CapabilitySnapshot(
        agent="same",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode("low", "Low"), AcpMode("high", "High")),
        effort_choices=(AcpEffortChoice("high", "High"), AcpEffortChoice("default", "Default"))
        if channel == "config_option"
        else (),
        effort_option="effort" if channel == "config_option" else "",
    )
    sent: list[tuple[str, str]] = []

    class _Client:
        def __init__(self, name: str) -> None:
            self.name = name

        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            if method == "session/new":
                return {
                    "sessionId": "s1",
                    "modes": {
                        "currentModeId": "low",
                        "availableModes": [{"id": "low", "name": "Low"}, {"id": "high", "name": "High"}],
                    },
                    "configOptions": [
                        {
                            "id": "effort",
                            "category": "thought_level",
                            "currentValue": "default",
                            "options": [{"value": "high", "name": "High"}, {"value": "default", "name": "Default"}],
                        }
                    ]
                    if channel == "config_option"
                    else [],
                }
            sent.append((self.name, params.get("value") or params.get("modeId")))
            return {}

    backend = AcpAgentBackend(name="same", command="unused", snapshot=snapshot)
    first, second = _Client("first"), _Client("second")
    for client in (first, second):
        await backend._open_session(
            client, cwd="/w", skey="s", handle=client.name, budget=1, mcp_servers=[], session_effort="high"
        )
    for client in (first, second):
        await backend._set_effort(client, "s1", None, budget=1)

    baseline = "default" if channel == "config_option" else "low"
    assert sent == [("first", "high"), ("second", "high"), ("first", baseline), ("second", baseline)]


async def test_verify_reports_a_rejected_handshake_as_present_but_unusable() -> None:
    """Not ``missing``: the agent answered, so it is installed.

    Measured motivation: sending one extra ``clientInfo`` param made a real
    ``hermes acp`` answer ``-32602``. Calling that "missing" would send the
    operator hunting for an install that is already there.
    """
    snapshot = await verify_agent(stub_config(mode="reject_init"))
    assert snapshot.status == "unknown"
    assert "rejected the ACP handshake" in snapshot.detail


async def test_verify_reports_a_failed_session_as_needing_attention() -> None:
    snapshot = await verify_agent(stub_config(mode="no_session"))
    assert snapshot.status == "attention"
    assert "no session could be opened" in snapshot.detail
    # The handshake still happened, so its facts are kept rather than blanked.
    assert snapshot.agent_name == "stub-agent"
    assert "stub-auth" in snapshot.detail


async def test_verify_reports_an_unlaunchable_command_as_missing() -> None:
    cfg = ThirdPartyAcpSubagentConfig(name="ghost", command="raven-no-such-acp-binary", ready_timeout_ms=2000)
    snapshot = await verify_agent(cfg)
    assert snapshot.status == "missing"
    assert snapshot.can_resume is False


async def test_verify_times_out_on_a_silent_server() -> None:
    snapshot = await verify_agent(stub_config(mode="silent", ready_timeout_ms=1000))
    assert snapshot.status == "missing"
    assert "timed out" in snapshot.detail


async def test_verify_survives_diagnostics_on_stdout_and_bulk_stderr() -> None:
    """A stray non-JSON stdout line must not break the connection.

    Both halves are measured behaviour: openclaw interleaves plugin chatter, and
    one failing openclaw run wrote 35 KB to stderr -- which would deadlock a
    connection that drained stderr only after stdout.
    """
    snapshot = await verify_agent(stub_config(mode="noisy"))
    assert snapshot.status == "ready"


async def test_a_snapshot_remembers_that_the_refusal_was_about_a_credential() -> None:
    """Whether a refusal was an auth refusal is decided here and nowhere else.

    ``verify_agent`` already reads it off the handshake's auth methods and the
    error text; it used to spend that on picking a status and then drop it. A
    later reader cannot recover it: the surviving evidence is ``auth_methods``,
    and a perfectly usable agent advertises those too (CodeBuddy names four),
    so the pair "not ready and has auth methods" is a guess where this is a
    measurement. The agents page renders it as ``Sign-in needed``.
    """
    refused = await verify_agent(stub_config(mode="no_session"))
    assert refused.needs_auth is True

    ready = await verify_agent(stub_config())
    assert ready.needs_auth is False
    assert ready.auth_methods, "the ready agent advertises auth methods too -- that is the whole point"


async def test_a_refusal_about_anything_else_is_not_a_credential_verdict() -> None:
    """The advertisement is not the evidence.

    ``initialize`` lists the auth methods an agent supports, and an agent that
    works lists them too -- the stub does, and so does every measured one. So a
    session refusal on an agent that advertises auth is not thereby a refusal
    ABOUT auth: any unrelated remote error would take the same branch, and the
    page would present a disabled "Sign-in needed" for a transient model or
    configuration failure with no way back.

    The coarse status keeps its old reading, which the advertisement is good
    enough for -- it only decides whether this is worth a reader's attention.
    """
    other = await verify_agent(stub_config(mode="no_session_other"))
    assert other.needs_auth is False
    assert other.status == "attention", "still worth attention -- just not a credential story"
    assert other.auth_methods, "the agent did advertise; that is what must not be enough"

    credential = await verify_agent(stub_config(mode="no_session"))
    assert credential.needs_auth is True


async def test_the_roster_and_the_connect_button_read_one_answer() -> None:
    """One refusal, one verdict, whichever of the two asks.

    Both ACP SDKs refuse with the placeholder Internal error and the reason
    in data.details. The connect button came to read data while the
    roster still read the message alone, and on the measured hermes refusal the
    two disagreed: Connect said "no usable credential", the row did not say
    Sign-in needed, and Test showed the placeholder. Both read `reason_of` now,
    through the same rule, so this runs one agent process through both.
    """
    from raven.agent.subagent.probe import ping_agent

    reason = "Stub is not connected to any AI provider yet"

    snapshot = await verify_agent(stub_config(mode="no_session_sdk"))
    assert snapshot.needs_auth is True, "the roster reads the reason, not the placeholder"
    assert reason in snapshot.detail, "and Test and the saved row detail show it"

    pinged = await ping_agent(stub_config(mode="no_session_sdk"))
    assert pinged.ok is False
    assert "no usable credential" in pinged.detail
    assert reason in pinged.detail


def _held_by_running_agents(monkeypatch: pytest.MonkeyPatch, root: Path) -> tuple[list[Any], list[Path]]:
    """Every agent launched from here on, and a removal under ``root`` refused while one is not yet closed.

    Windows refuses to remove a directory a live process works in, and a check
    hands its agent one of these: as its working directory (the ping), or its
    session's, where an agent may start a worker of its own (the handshake --
    Claude Code does). Holding until the close is the order under test.
    """
    from raven.acp_client.client import AcpClient

    launched: list[Any] = []
    real_launch = AcpClient.__dict__["launch"].__func__

    async def launch(cls, *args, **kwargs):
        client = await real_launch(cls, *args, **kwargs)
        launched.append(client)
        return client

    monkeypatch.setattr(AcpClient, "launch", classmethod(launch))
    refused = windows_removal(
        monkeypatch, lambda path: path.parent == root and any(not client.closed for client in launched)
    )
    return launched, refused


async def test_a_ping_removes_its_directory_only_once_its_agent_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order failed every Connect of an `npx` agent on native Windows with WinError 32.

    The directory went before the pool that ends the agent's tree, Windows
    refused, and the refusal was reported as the agent not answering a test
    message -- after it had answered.
    """
    from raven.agent.subagent.probe import ping_agent

    root = scratch_root(tmp_path, monkeypatch)
    launched, refused = _held_by_running_agents(monkeypatch, root)

    pinged = await ping_agent(stub_config())

    assert pinged.ok is True, pinged.detail
    assert len(launched) == 1 and launched[0].closed
    assert refused == []
    assert list(root.iterdir()) == []


async def test_a_handshake_removes_its_session_directory_only_once_its_agent_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removed while the agent ran, the session directory came back as "verify failed: [WinError 32]".

    That is the Test button's verdict for an agent that answered the whole
    handshake, and the snapshot a Connect records after its ping passed.
    """
    root = scratch_root(tmp_path, monkeypatch)
    launched, refused = _held_by_running_agents(monkeypatch, root)

    snapshot = await verify_agent(stub_config())

    assert snapshot.status == "ready", snapshot.detail
    assert len(launched) == 1 and launched[0].closed
    assert refused == []
    assert list(root.iterdir()) == []


async def test_a_handshake_with_nowhere_to_make_its_session_directory_says_so_and_ends_its_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))
    launched, _refused = _held_by_running_agents(monkeypatch, tmp_path / "gone")

    snapshot = await verify_agent(stub_config())

    assert snapshot.status == "unknown"
    assert snapshot.detail.startswith("verify failed:") and "gone" in snapshot.detail
    assert len(launched) == 1 and launched[0].closed


async def test_a_handshake_refused_over_a_credential_carries_its_fix_into_the_test() -> None:
    """Test is the sheet's way back for an unauthorized row, so its verdict names the fix.

    Read off the handshake's own classification (`needs_auth`), not off the
    detail: that ends in "(auth methods: ...)", an advertisement a working agent
    makes too, so a refusal about anything else must not grow a sign-in fix --
    which the second half pins against the same advertising stub.
    """
    from raven.agent.subagent.probe_state import Remedy

    refused = await run_test(stub_config(mode="no_session_sdk"), source="config")
    assert refused.ok is False
    assert refused.remedy == Remedy("sign_in"), "no command is known for the stub, so the fix names none"

    other = await run_test(stub_config(mode="no_session_other"), source="config")
    assert other.ok is False
    assert other.remedy is None
    assert "auth methods" in other.detail, "the advertisement is there, and still is not the evidence"


def _through_npx(tmp_path: Path, mode: str, **kw: Any) -> ThirdPartyAcpSubagentConfig:
    """A row whose command is ``npx ...``, run by a stand-in ``npx`` that starts the stub.

    What is under test is how a command that fetches on first use is read, so the
    launcher has to be named npx; nothing here goes near a registry. A fetch
    (``--package=``) is answered the way npx answers one: the stub's ``npm_*``
    modes fail it in npm's own words, and any other mode succeeds -- after
    ``STAND_IN_DELAY`` seconds, writing ``STAND_IN_ENTRY``'s package.json when one
    is named, the way a download that took that long ends. ``STAND_IN_LOG`` gets
    every invocation's arguments, one line each. The npm cache is the test's own,
    so whatever this machine's npx holds is never read.
    """
    npx = tmp_path / "npx"
    npx.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "${STAND_IN_LOG:-/dev/null}"\n'
        'case " $* " in\n'
        '  *" --package="*)\n'
        '    case "$ACP_STUB_MODE" in\n'
        "      npm_*) ;;\n"
        "      *)\n"
        '        sleep "${STAND_IN_DELAY:-0}"\n'
        '        entry="${STAND_IN_ENTRY:-$npm_config_cache/_npx/523186a76b483a0d}"\n'
        '        package="$entry/node_modules/@agentclientprotocol/claude-agent-acp"\n'
        '        mkdir -p "$package"\n'
        '        echo \'{"name":"@agentclientprotocol/claude-agent-acp","version":"0.79.0","bin":{"adapter":"index.js"}}\' > "$package/package.json"\n'
        '        echo "// Fake cached adapter entry." > "$package/index.js"\n'
        '        echo "{}" > "$entry/package.json"\n'
        "        exit 0 ;;\n"
        "    esac ;;\n"
        "esac\n"
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(_STUB))}\n"
    )
    npx.chmod(0o755)
    return ThirdPartyAcpSubagentConfig(
        name=kw.pop("name", "Claude Code"),
        command=f"{shlex.quote(str(npx))} -y @agentclientprotocol/claude-agent-acp@0.79.0",
        env={"ACP_STUB_MODE": mode, "npm_config_cache": str(tmp_path / "npm-cache"), **kw.pop("env", {})},
        ready_timeout_ms=kw.pop("ready_timeout_ms", 15000),
        **kw,
    )


async def test_npx_that_cannot_reach_the_registry_is_a_download_failure_not_a_silent_agent(tmp_path: Path) -> None:
    """The connect names the network, and the fix, instead of the agent.

    Measured 2026-09-23 with the Claude Code row pointed at a registry it could
    not reach: npm retried for about 70s, the connect's 60s ran out first, and
    the page said the agent "did not answer within 60s". With npm's own report
    let through, what failed is the fetch, and the fix is in the network, the
    npm registry or the proxy -- or the row's own command, run once in a
    terminal where nothing times the download out.
    """
    from raven.agent.subagent.probe import ping_agent
    from raven.agent.subagent.probe_state import Remedy

    cfg = _through_npx(tmp_path, "npm_fetch_fails")
    pinged = await ping_agent(cfg)
    assert pinged.ok is False
    # A hand-written row: its command is its operator's, so it is not quoted back.
    assert pinged.remedy == Remedy("download")
    assert pinged.detail.startswith(
        "npx could not download it (ECONNREFUSED); check the network, the npm registry or the proxy; "
        "connect again, or run this agent's launch command once in a terminal"
    ), pinged.detail
    assert str(tmp_path) not in pinged.detail
    assert "npx could not fetch @agentclientprotocol/claude-agent-acp@0.79.0 (exit 1)" in pinged.detail, (
        "the original error is kept for the fold"
    )

    # The same death from a command that fetches nothing is not a download: it
    # is a launch that quit, and what it said on its way out is the reason.
    plain = await ping_agent(stub_config(mode="npm_fetch_fails"))
    assert plain.ok is False
    assert plain.remedy == Remedy("exited")


async def test_a_start_that_runs_out_after_its_fetch_is_not_called_a_download(tmp_path: Path) -> None:
    """The fetch ran before the handshake and finished, so a start that then runs out is the agent's own.

    Saying npx "may still have been downloading" would send the reader to the
    network about an adapter that is already on disk.
    """
    from raven.agent.subagent.probe import ping_agent

    pinged = await ping_agent(_through_npx(tmp_path, "silent", ready_timeout_ms=1000))
    assert pinged.ok is False
    assert pinged.remedy is None
    assert "downloading" not in pinged.detail


async def test_a_start_that_runs_out_under_an_npx_the_fetch_leaves_alone_may_still_be_downloading(
    tmp_path: Path,
) -> None:
    """A launch the fetch cannot repeat exactly still downloads inside its handshake, and says so.

    Not proof of a download -- an adapter can hang on its own -- so the sentence
    says npx "may still have been downloading", and the fix is the same one: the
    command in a terminal fetches it with no time limit.
    """
    from raven.agent.subagent.probe import ping_agent
    from raven.agent.subagent.probe_state import Remedy

    cfg = _through_npx(tmp_path, "silent", ready_timeout_ms=1000)
    npx = shlex.split(cfg.command)[0]
    cfg = cfg.model_copy(
        update={
            "command": f"{shlex.quote(npx)} --registry=https://registry.npmjs.org/ -y "
            "@agentclientprotocol/claude-agent-acp@0.79.0"
        }
    )
    pinged = await ping_agent(cfg)
    assert pinged.ok is False
    assert pinged.remedy == Remedy("download")
    assert pinged.detail.startswith("it did not finish starting in time, and npx may still have been downloading it; ")

    # A session that opens and then says nothing started fine: not this story.
    quiet = await ping_agent(stub_config(mode="silent", ready_timeout_ms=1000))
    assert quiet.remedy is None


async def test_a_pi_older_than_its_adapter_needs_reads_alike_on_connect_test_and_the_roster(tmp_path: Path) -> None:
    """pi-acp 0.0.34 refuses every session over a pi older than 0.81.0, with this one error.

    Nothing else in it names pi, so the reader is told which program to upgrade and
    how, rather than handed an internal error -- in the same words wherever the
    refusal is seen: a connect, the Test button, and the roster showing what Test
    recorded. Read for the preset only: the same words from another agent are passed
    through as they came.
    """
    from raven.agent.subagent.presets import upgrade_hint_for
    from raven.agent.subagent.probe import ping_agent, probe_one, run_test
    from raven.agent.subagent.probe_state import Remedy
    from raven.config.loader import shim_agent_floor

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pi").write_text("#!/bin/sh\n")
    (bin_dir / "pi").chmod(0o755)
    pi = stub_config(mode="pi_needs_newer_pi", preset="pi")
    pi = pi.model_copy(update={"env": {**pi.env, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}})
    floor = shim_agent_floor("pi")
    assert floor is not None
    lead = f"its pi is older than {'.'.join(map(str, floor.oldest))}, the first pi that answers what its adapter asks"

    connected = await ping_agent(pi)
    tested = await run_test(pi, source="config")
    listed = await probe_one(pi, source="config")

    for seen in (connected.detail, tested.detail, listed.detail):
        assert seen.startswith(lead), seen
        assert "Unknown command: get_available_thinking_levels" in seen, "pi's own words are kept"
    assert connected.remedy == tested.remedy == Remedy("upgrade", upgrade_hint_for(pi))
    assert upgrade_hint_for(pi) == "npm install -g @earendil-works/pi-coding-agent@latest"

    other = await ping_agent(stub_config(mode="pi_needs_newer_pi"))
    assert other.remedy is None


async def test_a_handshake_npx_could_not_fetch_is_not_recorded_as_an_absent_install(tmp_path: Path) -> None:
    """The Test button, the boot backfill and the roster read this snapshot.

    Recorded ``missing``, the roster moved the row to "not installed" and offered
    the agent's own installer -- which fixes nothing when the network is what
    failed. It is ``attention`` with the fetch named, and Test carries the fix.
    """
    from raven.acp_client.capabilities import SnapshotStore
    from raven.agent.subagent.probe_state import Remedy

    cfg = _through_npx(tmp_path, "npm_fetch_fails")
    snapshot = await verify_agent(cfg)
    assert snapshot.status == "attention"
    assert snapshot.unfetched is True
    assert snapshot.detail.startswith("npx could not download it (ECONNREFUSED)")
    # What Test persists and the listing serves back: the row's command is its
    # operator's (the stand-in npx lives under tmp_path) and is not in it.
    assert str(tmp_path) not in snapshot.detail

    store = SnapshotStore(tmp_path / "caps.json")
    store.record(snapshot)
    assert store.load([cfg])[cfg.name].unfetched is True, "it outlives the process that measured it"

    tested = await run_test(cfg, source="config")
    assert tested.ok is False
    assert tested.remedy == Remedy("download")
    assert str(tmp_path) not in tested.detail

    # A process that dies for any other reason is still reported as before.
    other = await verify_agent(stub_config(mode="abort"))
    assert other.status == "missing"
    assert other.unfetched is False


async def test_an_npx_entry_left_incomplete_is_named_with_the_command_that_clears_it(tmp_path: Path) -> None:
    """A download ended part-way leaves npx's entry the package and no package.json, for good.

    From npm 11.2 every later ``npx`` of an exact-version spec finds the package,
    skips the install, fails to read that package.json and exits 254. Nothing
    the network fixes, so it is not a download failure, and nothing is absent
    that an installer brings: the fix is npm's own command for that one entry.
    """
    from raven.agent.subagent.probe import ping_agent
    from raven.agent.subagent.probe_state import Remedy

    cfg = _through_npx(tmp_path, "npm_npx_entry_incomplete")
    clears = Remedy("exited", "npm cache npx rm 523186a76b483a0d")

    pinged = await ping_agent(cfg)
    assert pinged.ok is False
    assert pinged.remedy == clears
    assert "/home/someone/.npm/_npx/523186a76b483a0d" in pinged.detail

    snapshot = await verify_agent(cfg)
    assert snapshot.status == "attention"
    assert snapshot.unfetched is False

    tested = await run_test(cfg, source="config")
    assert tested.ok is False
    assert tested.remedy == clears


@pytest.mark.slow
async def test_a_first_fetch_longer_than_the_connect_s_bounds_still_connects(tmp_path: Path) -> None:
    """The download is not the handshake's: a connect waits it out before its own bounds start.

    Inside them, a slow line ran the bounds out mid-download and the teardown's
    SIGKILL left npx's entry incomplete -- see the test above for what that
    costs. Here the fetch takes longer than the handshake and the answer
    together, and the connect still lands. Slow on purpose: the fetch has to
    outlast those two seconds for real, so the test waits three.
    """
    from raven.agent.subagent.probe import ping_agent

    log = tmp_path / "npx.log"
    entry = tmp_path / "npm-cache" / "_npx" / "523186a76b483a0d"
    cfg = _through_npx(
        tmp_path,
        "ok",
        ready_timeout_ms=1000,
        timeout=1,
        env={"STAND_IN_DELAY": "3", "STAND_IN_ENTRY": str(entry), "STAND_IN_LOG": str(log)},
    )

    pinged = await ping_agent(cfg)

    assert pinged.ok is True, pinged.detail
    invocations = log.read_text().splitlines()
    assert invocations[0] == "-y --package=@agentclientprotocol/claude-agent-acp@0.79.0 -- node -e 0"
    assert invocations[-1] == "-y @agentclientprotocol/claude-agent-acp@0.79.0"
    assert (entry / "package.json").is_file()


async def test_a_download_fix_names_only_the_preset_s_own_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """A row's command is its operator's execution config, and can carry a credential.

    No row the RPC layer sends carries it, and a refusal must not start to: the
    connect returns its detail and remedy over RPC, and Test writes them to the
    test-state file that the listing reads back. So the command is quoted only
    when it is the preset's own, word for word, and an edited one is not quoted
    at all -- in the sentence or in the remedy -- on either path.
    """
    import raven.agent.subagent.probe as probe_mod
    from raven.acp_client.capabilities import CapabilitySnapshot
    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS
    from raven.agent.subagent.probe_state import Remedy

    shipped = THIRD_PARTY_SUBAGENT_PRESETS["claude_code"]["command"]
    died = AcpConnectionError("acp agent 'Claude Code': connection ended (exit 1)", stderr=_NPM9_ENOTFOUND)
    own = ThirdPartyAcpSubagentConfig(name="Claude Code", preset="claude_code", command=shipped)
    edited = ThirdPartyAcpSubagentConfig(
        name="Claude Code", preset="claude_code", command=f"{shipped} --token super-secret"
    )

    detail, remedy = probe_mod._ping_refusal(own, died)
    assert remedy == Remedy("download", shipped)
    assert f"`{shipped}`" in detail

    detail, remedy = probe_mod._ping_refusal(edited, died)
    assert remedy == Remedy("download")
    assert "super-secret" not in detail

    def _unfetched(cfg):
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="x",
            status="attention",
            detail="npx could not download it",
            measured_at_ms=1,
            unfetched=True,
        )

    monkeypatch.setattr(probe_mod, "record_capabilities", _async(_unfetched))
    assert (await run_test(own, source="config")).remedy == Remedy("download", shipped)
    # The detail here is the stub's; the real handshake's is checked, command
    # and all, in test_a_handshake_npx_could_not_fetch_is_not_recorded_as_an_absent_install.
    assert (await run_test(edited, source="config")).remedy == Remedy("download")


def _async(fn):
    async def wrapped(*args, **kwargs):
        return fn(*args, **kwargs)

    return wrapped


# npm 9.9.4 (`npx -y npm@9.9.4 exec ...`) against an unresolvable registry,
# 2026-09-23: the other spelling of the same report, `npm ERR!` for `npm error`.
_NPM9_ENOTFOUND = (
    "npm ERR! code ENOTFOUND\n"
    "npm ERR! syscall getaddrinfo\n"
    "npm ERR! errno ENOTFOUND\n"
    "npm ERR! network request to http://raven-no-such-host.invalid/@agentclientprotocol%2fclaude-agent-acp "
    "failed, reason: getaddrinfo ENOTFOUND raven-no-such-host.invalid\n"
    "npm ERR! network This is a problem related to network connectivity.\n"
)


@pytest.mark.parametrize(
    ("stderr", "verdict"),
    [
        (_NPM9_ENOTFOUND, "ENOTFOUND"),
        ("npm error code E404\nnpm error 404 Not Found - GET https://registry.example/pkg\n", "E404"),
        ("npm error code ETARGET\nnpm error notarget No matching version found\n", "ETARGET"),
        # The shape a registered machine's node relays: the code line follows
        # Raven's own "stderr tail: " marker instead of starting the text.
        (
            "acp agent 'x': connection ended (exit 1); stderr tail: npm error code ETARGET\n"
            "npm error notarget No matching version found\n",
            "ETARGET",
        ),
        ("npm error network request to https://registry.example failed\n", "network"),
        # A local failure: no network, registry or proxy setting fixes it.
        ("npm error code EACCES\nnpm error syscall mkdir\n", None),
        ("npm error code ENOSPC\n", None),
        # An adapter that started and then died is not npm's to report.
        ("Error: something inside the adapter\n    at main (index.js:1:1)\n", None),
    ],
)
def test_a_fetch_failure_is_read_off_npm_s_own_error_code(stderr: str, verdict: str | None) -> None:
    from raven.acp_client.capabilities import npx_fetch_failure
    from raven.acp_client.protocol import AcpConnectionError

    died = AcpConnectionError("acp agent 'x': connection ended (exit 1)", stderr=stderr)
    assert npx_fetch_failure("npx -y some-adapter@1.0.0", died) == verdict


def test_an_etarget_lead_names_the_metadata_cache_before_the_pin() -> None:
    """npm states a missing version from a cache it may have fallen back to on its own."""
    from raven.acp_client.capabilities import npx_fetch_lead

    lead = npx_fetch_lead("ETARGET")
    assert lead.startswith("npx could not download it (ETARGET"), lead
    assert "cached metadata" in lead
    assert npx_fetch_lead("ENOTFOUND").endswith("check the network, the npm registry or the proxy")


def test_only_a_command_that_fetches_and_only_a_start_that_ran_out_are_download_verdicts() -> None:
    from raven.acp_client.capabilities import npx_fetch_failure
    from raven.acp_client.protocol import AcpConnectionError, AcpTimeoutError

    died = AcpConnectionError("connection ended (exit 1)", stderr=_NPM9_ENOTFOUND)
    assert npx_fetch_failure("hermes acp", died) is None, "npm's words from a command that is not npx"
    assert npx_fetch_failure("/usr/local/bin/npx -y a@1", died) == "ENOTFOUND", "npx wherever it lives"

    start = AcpTimeoutError("initialize timed out after 120s", method="initialize")
    assert npx_fetch_failure("npx --registry=https://registry.npmjs.org/ -y a@1", start) == "timeout", (
        "an npx the fetch leaves alone still downloads inside its handshake"
    )
    assert npx_fetch_failure("npx -y a@1", start) is None, "fetched ahead, so the start that ran out is the agent's"
    later = AcpTimeoutError("session/prompt timed out after 60s", method="session/prompt")
    assert npx_fetch_failure("npx -y a@1", later) is None, "it started; whatever went quiet, it was not the fetch"

    # Followed through `from`, the way a wrapper that names its cause raises it.
    try:
        try:
            raise died
        except AcpConnectionError as exc:
            raise RuntimeError("the run failed") from exc
    except RuntimeError as wrapped:
        assert npx_fetch_failure("npx -y a@1", wrapped) == "ENOTFOUND"


async def test_the_credential_verdict_outlives_the_process_that_measured_it(tmp_path: Path) -> None:
    """It is read back from disk on every later page load, so it has to persist.

    Kept out of ``usable``, which stays "ready and not stale": an agent that
    needs signing in is not usable and not broken either, and collapsing the two
    is how a row that wants a credential came to read as one that wants a bug
    report.
    """
    store = SnapshotStore(path=tmp_path / "caps.json")
    cfg = stub_config("a", mode="no_session")
    store.record(await verify_agent(cfg))

    loaded = store.load([cfg])["a"]
    assert loaded.needs_auth is True
    assert loaded.usable is False


async def test_a_passing_test_clears_a_recorded_credential_refusal(tmp_path: Path, monkeypatch) -> None:
    """The way out of `Sign-in needed`, and the only one there is.

    The page offers no press on a row whose agent asked to be signed in -- the
    remedy is not on the page -- so the row's whole recovery path is: sign in,
    then press Test on the card. That works only if Test replaces the recorded
    verdict, and for a row nobody has configured it did not: `_test_acp` records
    on `source == "config"` alone, so the refusal outlived the sign-in and the
    control stayed disabled with nothing left to press. A restart did not help
    either, which is the other half of this, guarded next door.
    """
    import raven.acp_client.capabilities as caps_mod

    store = SnapshotStore(path=tmp_path / "caps.json")
    monkeypatch.setattr(caps_mod, "SnapshotStore", lambda *a, **k: store)

    # The agent works now -- this is the user who has just signed in -- and the
    # store still holds what it said before they did, under this launch config.
    cfg = stub_config("signed-in")
    store.record(
        CapabilitySnapshot(
            agent="signed-in",
            fingerprint=snapshot_fingerprint(cfg),
            status="attention",
            detail="connected, but no session could be opened: sign in",
            measured_at_ms=1,
            needs_auth=True,
        )
    )
    assert store.load([cfg])["signed-in"].needs_auth is True

    result = await run_test(cfg, source="preset")
    assert result.ok is True

    after = store.load([cfg])["signed-in"]
    assert after.needs_auth is False, "the page would still be showing Sign-in needed"
    assert after.status == "ready"


async def test_snapshot_store_round_trips_and_invalidates_on_launch_change(tmp_path: Path) -> None:
    store = SnapshotStore(path=tmp_path / "caps.json")
    cfg = stub_config("a")
    store.record(await verify_agent(cfg))

    loaded = store.load([cfg])["a"]
    assert loaded.can_resume is True
    assert (loaded.mcp_http, loaded.mcp_sse) == (True, False)

    moved = stub_config("a", ready_timeout_ms=999)
    assert store.load([moved]) == {}, "a snapshot must not survive a change to how the agent is launched"

    renamed = ThirdPartyAcpSubagentConfig(
        name="renamed", command=cfg.command, env=dict(cfg.env), ready_timeout_ms=cfg.ready_timeout_ms
    )
    assert snapshot_fingerprint(renamed) == snapshot_fingerprint(cfg), "renaming does not change what an agent can do"


async def test_an_edited_launch_config_does_not_cost_an_agent_its_resume(tmp_path: Path, monkeypatch) -> None:
    """The measured incident: adding one env var made an agent stateless.

    A skipped snapshot is indistinguishable from one never taken, and the
    fallback for never-taken is *stateless* -- so the agent stopped committing
    instance rows, which took its chip off the strip, its handle out of
    ``/instance`` and ``instance`` out of the spawn schema. Nothing said so, and
    it does not recover on its own: only a test records a new snapshot.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    SnapshotStore(path=path).record(await verify_agent(cfg))
    assert third_party_agent_meta(cfg).stateful is True

    edited = stub_config("a", ready_timeout_ms=999)
    snapshot = acp_snapshot_for(edited)
    assert snapshot is not None and snapshot.stale is True
    assert third_party_agent_meta(edited).stateful is True, "an edit to how it launches is not a capability change"


async def test_a_stale_snapshot_is_never_reported_as_a_verdict(tmp_path: Path, monkeypatch) -> None:
    """Paired with the case above: capabilities are taken, the status is not.

    A green light measured against a command the entry no longer has is a claim
    no measurement backs, so the row asks for a test instead.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    SnapshotStore(path=path).record(await verify_agent(cfg))

    fresh = await probe_one(cfg, source="config")
    assert fresh.status == "ready"

    edited = stub_config("a", ready_timeout_ms=999)
    stale = await probe_one(edited, source="config")
    assert stale.status == "attention"
    assert "launch config changed" in stale.detail
    assert acp_snapshot_for(edited).usable is False


def test_snapshot_store_ignores_a_row_it_cannot_read(tmp_path: Path) -> None:
    path = tmp_path / "caps.json"
    path.write_text(json.dumps({"version": 1, "snapshots": [{"agent": "a"}, "not-a-dict"]}), encoding="utf-8")
    assert SnapshotStore(path=path).load([stub_config("a")]) == {}


async def test_a_failed_manual_test_keeps_the_capabilities_the_last_record_measured(
    tmp_path: Path, monkeypatch
) -> None:
    """A verify that fails before ``session/new`` carries no menu and no
    statefulness. Recorded whole, one flaky Test cost the row both until the
    next success -- the verdict visible, the loss not. The verdict is recorded;
    the capabilities are the previous record's, the way ``SnapshotStore.load``
    already trusts a stale row's."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    good = await verify_agent(cfg)
    SnapshotStore(path=path).record(good)
    assert good.can_resume is True and good.available_models

    failed = replace(
        good,
        status="missing",
        detail="executable not found",
        can_resume=False,
        can_load=False,
        available_models=(),
        model_choices=(),
        measured_at_ms=good.measured_at_ms + 1,
    )

    async def fake_verify(_cfg: Any) -> CapabilitySnapshot:
        return failed

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", fake_verify)
    result = await run_test(cfg, source="config")

    assert result.detail == "executable not found"
    kept = SnapshotStore(path=path).load([cfg])["a"]
    assert (kept.status, kept.detail, kept.measured_at_ms) == ("missing", "executable not found", failed.measured_at_ms)
    assert kept.can_resume is True
    assert kept.available_models == good.available_models
    assert (await probe_one(cfg, source="config")).status == "missing", "the verdict itself is on the row"


async def test_a_failed_test_after_a_config_edit_keeps_the_capabilities_the_roster_was_trusting(
    tmp_path: Path, monkeypatch
) -> None:
    """The stale case the precedent is about: the roster reads a stale row's
    capabilities (``allow_stale=True``), so the record a failed test writes over
    it must keep them too -- under this test's fingerprint, or the row would
    stay stale for good."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    good = await verify_agent(stub_config("a"))
    SnapshotStore(path=path).record(good)
    edited = stub_config("a", ready_timeout_ms=999)
    assert acp_snapshot_for(edited).stale is True
    failed = replace(good, fingerprint=snapshot_fingerprint(edited), status="missing", detail="gone", can_resume=False)

    async def fake_verify(_cfg: Any) -> CapabilitySnapshot:
        return failed

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", fake_verify)
    await run_test(edited, source="config")

    kept = SnapshotStore(path=path).load([edited])["a"]
    assert (kept.status, kept.stale, kept.can_resume) == ("missing", False, True)
    assert kept.fingerprint == snapshot_fingerprint(edited)


async def test_the_connect_records_what_a_test_would(tmp_path: Path, monkeypatch) -> None:
    """``record_capabilities`` is the writer the manual test and the connect
    share, and ``capabilities_wanted`` decides when a connect measures: no
    record, a record for a launch config that changed, a record from before the
    menu was measured, among the cases its docstring lists. A complete record is
    not re-measured."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    assert capabilities_wanted(cfg) is True

    snapshot = await record_capabilities(cfg)

    assert snapshot.usable is True
    kept = SnapshotStore(path=path).load([cfg])["a"]
    assert kept.can_resume is True and kept.model_menu_measured is True
    assert capabilities_wanted(cfg) is False
    assert capabilities_wanted(stub_config("a", ready_timeout_ms=999)) is True, "an edited launch is re-measured"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for row in raw["snapshots"]:
        row.pop("modelChoices", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert capabilities_wanted(cfg) is True, "a record from before the menu is re-measured"


async def test_a_first_test_that_fails_is_recorded_as_it_is(tmp_path: Path, monkeypatch) -> None:
    """Nothing to keep: with no previous record the failed measurement is the record."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    failed = replace(await verify_agent(cfg), status="missing", detail="gone", can_resume=False)

    async def fake_verify(_cfg: Any) -> CapabilitySnapshot:
        return failed

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", fake_verify)
    await run_test(cfg, source="config")

    kept = SnapshotStore(path=path).load([cfg])["a"]
    assert (kept.status, kept.can_resume) == ("missing", False)


async def test_a_row_recorded_before_the_menu_reads_attention_until_it_is_measured(tmp_path: Path, monkeypatch) -> None:
    """A "ready" written before ``modelChoices`` existed predates a capability
    the sheet now draws from; reporting it put a disabled "managed by itself"
    pill on an agent that may offer a menu, with an INFO line as the only trace
    when the boot backfill's re-verify failed. The row says what is missing
    instead, and a verdict re-recorded over it keeps "never measured" apart
    from "measured, none"."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    store = SnapshotStore(path=path)
    store.record(await verify_agent(cfg))
    raw = json.loads(path.read_text(encoding="utf-8"))
    for row in raw["snapshots"]:
        row.pop("modelChoices", None)
    path.write_text(json.dumps(raw), encoding="utf-8")

    old = store.load([cfg])["a"]
    assert old.model_menu_measured is False
    assert store.has_model_menu("a") is False
    probed = await probe_one(cfg, source="config")
    assert probed.status == "attention"
    assert "model menu has not been measured" in probed.detail

    store.record(replace(old, status="missing", detail="a verdict over the old row"))
    assert store.has_model_menu("a") is False, "re-recording a verdict must not mint a measured-empty menu"

    store.record(await verify_agent(cfg))
    assert store.has_model_menu("a") is True
    assert (await probe_one(cfg, source="config")).status == "ready"


# ---- relearning the session menus from a live session ----------------------


def _with_modes(cfg: Any, *modes: AcpMode) -> CapabilitySnapshot:
    return CapabilitySnapshot(
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=modes,
    )


def _with_model_choices(cfg: Any, *choices: AcpModelChoice) -> CapabilitySnapshot:
    return CapabilitySnapshot(
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="",
        measured_at_ms=1,
        model_choices=choices,
    )


def _session_result(*modes: dict[str, str]) -> dict[str, Any]:
    return {"sessionId": "s1", "modes": {"currentModeId": "fast", "availableModes": list(modes)}}


def test_a_session_response_rewrites_a_mode_description_the_probe_missed(tmp_path: Path) -> None:
    """The gap the launch fingerprint cannot see.

    ``snapshot_fingerprint`` digests command / cwd / env / ready_timeout_ms, so an
    agent that only reworded its own modes launches identically and nothing marks
    the stored text stale. The dispatching model reads that text to pick a mode,
    so it went on choosing against a menu the agent no longer served.
    """
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = _with_modes(cfg, AcpMode(id="fast", name="Fast", description="old wording"))
    store.record(stored)

    updated = relearn_session_menus(
        stored, _session_result({"id": "fast", "name": "Fast", "description": "new"}), store=store
    )

    assert updated is not None
    assert [m.description for m in updated.available_modes] == ["new"]
    assert [m.description for m in store.load([cfg])["a"].available_modes] == ["new"]


def test_relearning_keeps_the_fingerprint_it_was_measured_under(tmp_path: Path) -> None:
    """Only the modes were re-measured. Stamping a fresh fingerprint would clear
    a staleness flag the rest of the snapshot has not earned."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = CapabilitySnapshot(
        agent="a",
        fingerprint="measured-under-this",
        status="ready",
        detail="",
        measured_at_ms=1,
        available_modes=(AcpMode(id="fast", description="old"),),
    )

    updated = relearn_session_menus(stored, _session_result({"id": "fast", "description": "new"}), store=store)

    assert updated is not None and updated.fingerprint == "measured-under-this"
    assert store.load([cfg]) == {}


def test_a_response_without_modes_leaves_the_menu_alone(tmp_path: Path) -> None:
    """Read as "this route did not report them", never as "the agent dropped
    them": an emptied menu leaves the clamp with no rung to land a session tier
    on and the mode picker with nothing to draw, which is a worse outcome than a
    stale description."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = _with_modes(cfg, AcpMode(id="fast", description="kept"))
    store.record(stored)

    assert relearn_session_menus(stored, {"sessionId": "s1"}, store=store) is None
    assert relearn_session_menus(stored, _session_result(), store=store) is None
    assert [m.description for m in store.load([cfg])["a"].available_modes] == ["kept"]


def test_an_unchanged_menu_is_not_rewritten(tmp_path: Path) -> None:
    """Every session response carries the menu, so writing on each one would put
    a file write in front of every dispatch."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = _with_modes(cfg, AcpMode(id="fast", name="Fast", description="same"))

    assert (
        relearn_session_menus(
            stored, _session_result({"id": "fast", "name": "Fast", "description": "same"}), store=store
        )
        is None
    )
    assert not (tmp_path / "caps.json").exists()


def test_nothing_is_invented_for_an_agent_never_measured(tmp_path: Path) -> None:
    """A caller that cannot name the row's agent and launch config gets nothing:
    the fingerprint is what makes a minted record loadable at all."""
    store = SnapshotStore(path=tmp_path / "caps.json")
    assert relearn_session_menus(None, _session_result({"id": "fast"}), store=store) is None
    assert not (tmp_path / "caps.json").exists()


def test_a_first_session_mints_the_capabilities_a_failed_probe_never_wrote(tmp_path: Path) -> None:
    """The boot probe runs before the provider is configured, fails, and writes
    no row, so every dispatch read an empty menu and no number of successful
    sessions repaired it. A session that opened is evidence the probe never got."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")

    minted = relearn_session_menus(
        None,
        _session_result({"id": "medium", "name": "Medium", "description": "balanced"}),
        store=store,
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
    )

    assert minted is not None
    assert minted.status == "ready"
    assert [m.id for m in minted.available_modes] == ["medium"]
    assert minted.effort_measured is False, "the effort ladder belongs to the row's model, not this session's"
    loaded = store.load([cfg])["a"]
    assert [m.id for m in loaded.available_modes] == ["medium"]
    assert loaded.effort_measured is False, "the row keeps the marker the backfill reads"


def test_a_minted_record_asks_the_next_boot_to_finish_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe measures the effort menu against the row's own model; a minted
    record did not, so the backfill must complete it rather than skip a row
    that looks ready."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    store = SnapshotStore(path=path)
    minted = relearn_session_menus(
        None,
        _menu_reply(models=[{"value": "stub:model-a", "name": "model-a"}], modes=[{"id": "medium"}]),
        store=store,
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
    )
    assert minted is not None and minted.model_menu_measured is True
    assert capabilities_wanted(cfg) is True

    store.record(replace(minted, effort_measured=True))

    assert capabilities_wanted(cfg) is False


async def test_a_minted_row_reads_attention_until_a_probe_measures_its_effort_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's menus are usable, but the free probe must not call it a complete
    measurement: its effort ladder belongs to the row's model and only a probe
    reads that."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    store = SnapshotStore(path=path)
    minted = relearn_session_menus(
        None,
        _menu_reply(models=[{"value": "stub:model-a", "name": "model-a"}], modes=[{"id": "medium"}]),
        store=store,
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
    )
    assert minted is not None

    probed = await probe_one(cfg, source="config")
    assert probed.status == "attention"
    assert "reasoning-effort menu has not been measured" in probed.detail

    store.record(replace(minted, effort_measured=True))

    assert (await probe_one(cfg, source="config")).status == "ready"


def test_a_minted_record_never_overwrites_the_one_a_probe_wrote(tmp_path: Path) -> None:
    """The row got there first, and a probe's is the record the roster was built
    on: a session response may fill an empty file, never replace one."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    store.record(
        CapabilitySnapshot(
            agent="a",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="probed",
            measured_at_ms=1,
            can_load=True,
        )
    )

    kept = relearn_session_menus(
        None,
        _session_result({"id": "medium"}),
        store=store,
        agent="a",
        fingerprint=snapshot_fingerprint(cfg),
    )

    assert kept is not None and kept.detail == "probed" and kept.can_load
    assert store.load([cfg])["a"].detail == "probed"


def test_a_first_session_without_a_menu_mints_nothing(tmp_path: Path) -> None:
    store = SnapshotStore(path=tmp_path / "caps.json")
    assert relearn_session_menus(None, {"sessionId": "s1"}, store=store, agent="a", fingerprint="fp") is None
    assert not (tmp_path / "caps.json").exists()


def test_an_unread_stub_session_mints_no_capability_record(tmp_path: Path) -> None:
    """A dispatch to one of Raven's own rows gets the sub-agent stub: modes but a
    model menu flagged unread. Recording that as a measurement writes
    model_menu_measured=False, and the row then asks for a test that keeps
    producing the same stub until the probe runs without the sub-agent role."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stub = _menu_reply(modes=[{"id": "medium"}, {"id": "high"}, {"id": "max"}], unread=True)

    minted = relearn_session_menus(None, stub, store=store, agent="a", fingerprint=snapshot_fingerprint(cfg))

    assert minted is None
    assert not (tmp_path / "caps.json").exists()


def test_an_unread_stub_with_its_current_group_still_mints_no_capability_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real stub is not empty, so the unread marker must reject a menu that
    carries choices.

    Without ``include_providers`` the sub-agent's ``session/new`` still returns
    a ``configOptions`` entry, holding the one model it is on in a ``current``
    group, beside ``_meta.raven.modelMenuUnread``. The sibling test builds the
    unread reply with no menu at all, so it passes for the wrong reason: a
    branch that read the choices anyway would find none there. With the real
    shape those choices are present, and reading them turns the stub into a
    measured one-model record -- ``model_menu_measured=True`` for a menu the
    agent skipped building.

    The parse is spied on as well as the result asserted: an unread menu must
    be rejected before its choices are read, so a branch that reads them is
    caught even where the guard would discard them afterwards.
    """
    from raven.acp_client import capabilities as caps

    parsed: list[Any] = []
    real_reader = caps._read_session_model_choices

    def _spy(result: Any) -> Any:
        parsed.append(result)
        return real_reader(result)

    monkeypatch.setattr(caps, "_read_session_model_choices", _spy)

    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stub = _menu_reply(
        models=[
            {
                "group": "current",
                "name": "Current",
                "options": [{"value": "anthropic/opus-5", "name": "anthropic/opus-5"}],
            }
        ],
        modes=[{"id": "medium"}, {"id": "high"}, {"id": "max"}],
        unread=True,
    )

    minted = relearn_session_menus(None, stub, store=store, agent="a", fingerprint=snapshot_fingerprint(cfg))

    assert minted is None
    assert not (tmp_path / "caps.json").exists()
    assert parsed == []


def test_a_first_session_without_an_id_mints_nothing(tmp_path: Path) -> None:
    """``status`` would claim a session this response never confirmed."""
    store = SnapshotStore(path=tmp_path / "caps.json")
    result = _session_result({"id": "medium"})
    result.pop("sessionId")
    assert relearn_session_menus(None, result, store=store, agent="a", fingerprint="fp") is None
    assert not (tmp_path / "caps.json").exists()


def test_the_acp_backend_mints_from_the_first_session_it_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wiring the unit tests above cannot see: the backend has to carry the
    launch fingerprint, or the row it writes belongs to no config and the next
    read skips it."""
    cfg = stub_config("a")
    snapshot_path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: snapshot_path)
    backend = AcpAgentBackend(
        name=cfg.name,
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=None,
        capability_fingerprint=snapshot_fingerprint(cfg),
    )

    backend._relearn_menus(_session_result({"id": "medium"}))

    loaded = SnapshotStore(path=snapshot_path).load([cfg])
    assert [m.id for m in loaded["a"].available_modes] == ["medium"]
    assert loaded["a"].effort_measured is False


def test_the_backend_factory_carries_the_launch_fingerprint() -> None:
    cfg = stub_config("a")
    backend = build_third_party_backend(cfg)
    assert backend._capability_fingerprint == snapshot_fingerprint(cfg)


def _menu_reply(
    *,
    models: list[dict[str, Any]] | None = None,
    efforts: list[dict[str, str]] | None = None,
    modes: list[dict[str, str]] | None = None,
    unread: bool = False,
) -> dict[str, Any]:
    """A session response carrying whichever menus are given, in the wire shapes."""
    from raven.acp_client.protocol import MENU_UNREAD_META

    reply: dict[str, Any] = {"sessionId": "s1"}
    options: list[dict[str, Any]] = []
    if models is not None:
        options += [
            {"id": "mode", "category": "mode", "type": "select", "options": [{"value": "not-a-model"}]},
            {"id": "model", "category": "model", "type": "select", "currentValue": "x", "options": models},
        ]
    if efforts is not None:
        options.append(
            {
                "id": "effort",
                "name": "Effort",
                "category": "thought_level",
                "type": "select",
                "currentValue": "default",
                "options": efforts,
            }
        )
    if options:
        reply["configOptions"] = options
    if modes is not None:
        reply["modes"] = {"currentModeId": "fast", "availableModes": modes}
    if unread:
        reply["_meta"] = {"raven": {MENU_UNREAD_META: True}}
    return reply


_GROUPED_MODELS: list[dict[str, Any]] = [
    {"group": "vendor-a", "name": "Vendor A", "options": [{"value": "a/new-1", "name": "new-1"}]},
    {"group": "vendor-b", "name": "Vendor B", "options": [{"value": "b/new-2", "name": "new-2"}, {"name": "no-value"}]},
]
_GROUPED_CHOICES = (
    AcpModelChoice(value="a/new-1", name="new-1", group="Vendor A"),
    AcpModelChoice(value="b/new-2", name="new-2", group="Vendor B"),
)


def test_a_session_response_rewrites_a_model_menu_the_probe_captured_long_ago(tmp_path: Path) -> None:
    """The model menu has the gap the mode menu had.

    Nothing expires a snapshot by age, and an agent that renamed its models
    launches identically, so the row's picker went on offering the ids it held
    at the last Test. The dispatch already holds the agent's current list; it
    is read with the probe's own parser, groups included, and kept under the
    measurement stamp and fingerprint the rest of the record was taken with.
    """
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = _with_model_choices(cfg, AcpModelChoice(value="old/retired", name="retired", group="Old"))
    store.record(stored)

    updated = relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS), store=store)

    assert updated is not None and updated.model_choices == _GROUPED_CHOICES
    assert (updated.fingerprint, updated.measured_at_ms) == (stored.fingerprint, stored.measured_at_ms)
    assert store.load([cfg])["a"].model_choices == _GROUPED_CHOICES


def test_a_session_response_names_its_effort_option_per_session_and_leaves_the_row_menu_alone(
    tmp_path: Path,
) -> None:
    """The thought_level menu a session reports belongs to the model that session
    is on -- OpenCode 1.19.4 offers one only for a model that reasons -- so it is
    a fact about the session, not about the row. The row's menu is the probe's,
    measured on the row's own model; taking a session's menu over it rebuilt the
    whole agent table on every model switch whose menu differed.

    The option id is still read off every response, per session: it is the
    configId a later turn sends the value through, so a version that renames it
    must not leave the old one in place."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = replace(
        _with_model_choices(cfg, AcpModelChoice(value="old/retired", name="retired", group="Old")),
        effort_choices=(AcpEffortChoice("low", "Low"), AcpEffortChoice("high", "High")),
        effort_option="effort",
    )
    store.record(stored)
    reply = _menu_reply(efforts=[{"value": "low", "name": "Low"}, {"value": "max", "name": "Max"}])

    assert relearn_session_menus(stored, reply, store=store) is None
    assert store.load([cfg])["a"].effort_choices == stored.effort_choices

    backend = AcpAgentBackend(name="a", command="unused", snapshot=stored)
    client = _NamedClient()
    backend._note_session_effort(client, "s1", reply)
    renamed = _menu_reply(efforts=[{"value": "max", "name": "Max"}])
    renamed["configOptions"][-1].update(id="reasoning", currentValue="max")
    backend._note_session_effort(client, "s1", renamed)

    state = _session_state(client, "s1")
    assert (state.option, state.baseline) == ("reasoning", "default"), "the id follows; the baseline is the first"


class _NamedClient:
    """A connection's client stand-in for the effort record, which is held per connection."""


@pytest.mark.parametrize("channel", ["option", "modes"])
async def test_bound_effort_rejection_is_fatal_and_native_behavior_is_preserved(channel):
    from raven.agent.subagent.backends.model_reuse import ModelLaunch

    snapshot = CapabilitySnapshot(
        agent="a",
        fingerprint="fp",
        status="ready",
        detail="",
        measured_at_ms=1,
        effort_choices=(AcpEffortChoice("high", "High"),) if channel == "option" else (),
        effort_option="effort" if channel == "option" else "",
        available_modes=(AcpMode(id="high", name="High"),) if channel == "modes" else (),
    )

    class Client:
        raven_model_launch = ModelLaunch("unused", {}, ("model",), "model", "1", ("high",))

        async def request(self, *args, **kwargs):
            raise AcpError("Synthetic effort refusal")

    backend = AcpAgentBackend(name="a", command="unused", snapshot=snapshot)
    client = Client()
    with pytest.raises(AcpError, match="Synthetic effort refusal"):
        await backend._set_effort(client, "bound", "high", budget=1)
    client.raven_model_launch = None
    await backend._set_effort(client, "native", "high", budget=1)


async def test_bound_effort_is_filtered_per_connection_and_invalid_picks_are_refused():
    from raven.agent.subagent.backends.model_reuse import ModelLaunch, ModelReuseError

    backend = AcpAgentBackend(name="a", command="unused")
    thinking = _NamedClient()
    thinking.raven_model_launch = ModelLaunch("unused", {}, ("thinking",), "thinking", "1", ("low", "high"))
    plain = _NamedClient()
    plain.raven_model_launch = ModelLaunch("unused", {}, ("plain",), "plain", "1", ())
    reply = _menu_reply(efforts=[{"value": word} for word in ("low", "high", "ultra")])
    backend._note_session_effort(thinking, "same-id", reply)
    backend._note_session_effort(plain, "same-id", reply)
    assert _session_state(thinking, "same-id").efforts == ("low", "high")
    assert _session_state(plain, "same-id").efforts == ()
    with pytest.raises(ModelReuseError, match="does not support"):
        await backend._set_effort(plain, "same-id", "high", budget=1)


async def test_clearing_effort_restores_an_explicit_empty_provider_default():
    sent = []

    class Client:
        async def request(self, method, params, **kwargs):
            sent.append(params)
            return {}

    client = Client()
    backend = AcpAgentBackend(name="a", command="unused")
    reply = _menu_reply(efforts=[{"value": "high"}, {"value": ""}])
    reply["configOptions"][-1]["currentValue"] = ""
    backend._note_session_effort(client, "session", reply)
    await backend._set_effort(client, "session", "high", budget=1)
    reply["configOptions"][-1]["currentValue"] = "high"
    backend._note_session_effort(client, "session", reply)
    await backend._set_effort(client, "session", None, budget=1)
    assert [params["value"] for params in sent] == ["high", ""]


async def test_bound_qwen_restores_provider_default_instead_of_its_inferred_display_tier():
    from raven.agent.subagent.backends.model_reuse import ModelLaunch

    sent = []

    class Client:
        raven_model_launch = ModelLaunch("unused", {}, ("model",), "model", "1", ("low", "medium", "high"))

        async def request(self, method, params, **kwargs):
            sent.append(params)
            return {}

    backend = AcpAgentBackend(name="Qwen Code", preset="qwen_code", command="unused")
    client = Client()
    reply = _menu_reply(efforts=[{"value": "medium"}, {"value": "high"}])
    reply["configOptions"][-1]["currentValue"] = "medium"
    backend._note_session_effort(client, "session", reply)
    await backend._set_effort(client, "session", "high", budget=1)
    await backend._set_effort(client, "session", None, budget=1)
    assert [params["value"] for params in sent] == ["high", "default"]


async def test_two_connections_holding_one_session_id_keep_separate_model_records() -> None:
    """Sessions are numbered per agent process, so two pooled connections can
    both hold ``s1``. A record shared between them let clearing on the second
    send the first's baseline to a connection that never moved it."""
    backend = AcpAgentBackend(name="x", command="unused")

    class _Client:
        def __init__(self) -> None:
            self.frames: list[dict[str, Any]] = []

        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            self.frames.append(params)
            return {"configOptions": [{"id": "model", "category": "model", "currentValue": "prov/A", "options": []}]}

    opened = {"configOptions": [{"id": "model", "category": "model", "currentValue": "prov/A", "options": []}]}
    first, second = _Client(), _Client()
    backend._note_session_model(first, "s1", opened)
    backend._note_session_model(second, "s1", opened)

    await backend._set_model(first, "s1", "prov/B", budget=1)
    await backend._set_model(second, "s1", None, budget=1)

    assert len(first.frames) == 1
    assert second.frames == [], "this connection never moved the session, so it has nothing to restore"


def test_restoring_a_measurement_leaves_a_newer_one_alone(tmp_path: Path) -> None:
    """A refused write puts the previous capability row back. Stamped, like
    ``revise``: a Test or a refresh that recorded in the meantime is newer
    evidence and the rollback must not overwrite it."""
    cfg = stub_config("restore")
    store = SnapshotStore(path=tmp_path / "caps.json")
    older = _snapshot("restore", cfg, can_resume=True)
    newer = replace(older, measured_at_ms=2)
    store.record(newer)

    store.restore("restore", older, only_if_stamp=1)
    assert store.load([cfg])["restore"].measured_at_ms == 2, "a newer measurement stands"

    store.restore("restore", older, only_if_stamp=2)
    assert store.load([cfg])["restore"].measured_at_ms == 1

    store.restore("restore", None, only_if_stamp=1)
    assert store.load([cfg]) == {}, "a measurement taken where none existed is dropped"


async def test_a_model_switch_with_its_own_effort_menu_leaves_the_agent_table_alone() -> None:
    """Base never read a menu off the model switch. Reading the effort menu
    there revised the agent-wide snapshot whenever the new model's menu
    differed, and the revision rebuilt every backend in the table. The model
    menu the switch answers with is not taken either: the next session's own
    response is where a moved model menu is relearned."""
    cfg = stub_config("switcher")
    stored = replace(
        _snapshot("switcher", cfg, can_resume=False),
        effort_choices=(AcpEffortChoice("low", "Low"), AcpEffortChoice("high", "High")),
        effort_option="effort",
    )
    backend = AcpAgentBackend(name="switcher", command="unused", snapshot=stored)
    rebuilds: list[int] = []
    backend.bind_caps_listener(lambda: rebuilds.append(1))

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            return _menu_reply(
                models=_GROUPED_MODELS, efforts=[{"value": "low", "name": "Low"}, {"value": "max", "name": "Max"}]
            )

    client = _Client()
    await backend._set_model(client, "s1", "prov/B", budget=1)

    assert rebuilds == []
    assert backend._snapshot is stored
    assert _session_state(client, "s1").model_pushed == "prov/B"
    assert _session_state(client, "s1").option == "effort", "the session still learns its option"


async def test_clearing_a_model_after_a_switch_whose_effort_menu_differs_restores_the_session(
    tmp_path: Path,
) -> None:
    """The reviewer's chain, in order: open on prov/A, switch to prov/C whose
    effort menu differs, then clear. The rebuild used to hand the next turn a
    fresh backend with no note of the switch, and the clear sent nothing."""
    cfg = stub_config("chain")
    stored = replace(
        _snapshot("chain", cfg, can_resume=False),
        effort_choices=(AcpEffortChoice("low", "Low"), AcpEffortChoice("high", "High")),
        effort_option="effort",
    )
    table = {"backend": AcpAgentBackend(name="chain", command="unused", snapshot=stored)}

    def rebuild() -> None:
        table["backend"] = AcpAgentBackend(name="chain", command="unused", snapshot=stored)

    table["backend"].bind_caps_listener(rebuild)

    def options(model: str, efforts: list[str]) -> list[dict]:
        return [
            {"id": "model", "category": "model", "currentValue": model, "options": []},
            {
                "id": "effort",
                "category": "thought_level",
                "currentValue": "low",
                "options": [{"value": e, "name": e.title()} for e in efforts],
            },
        ]

    sent: list[str] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            if method == "session/new":
                return {"sessionId": "s1", "configOptions": options("prov/A", ["low", "high"])}
            sent.append(params["value"])
            return {"configOptions": options(params["value"], ["low", "max"])}

    client = _Client()
    sid, _ = await table["backend"]._open_session(
        client, cwd=str(tmp_path), skey="s", handle="h1", budget=1, mcp_servers=[], session_model="prov/C"
    )
    await table["backend"]._set_model(client, sid, None, budget=1)

    assert sent == ["prov/C", "prov/A"]


def test_a_relearned_record_measured_under_an_old_launch_config_stays_stale(tmp_path: Path) -> None:
    """Re-reading the menus is not a handshake, so a record already flagged
    stale against the agent's current launch config is handed back flagged."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    store.record(replace(_with_model_choices(cfg, AcpModelChoice(value="old/retired")), fingerprint="an-older-config"))
    stale = store.load([cfg], allow_stale=True)["a"]
    assert stale.stale is True

    updated = relearn_session_menus(stale, _menu_reply(models=_GROUPED_MODELS), store=store)

    assert updated is not None and updated.stale is True
    assert updated.fingerprint == "an-older-config"


def test_a_response_without_a_model_menu_keeps_the_one_recorded(tmp_path: Path) -> None:
    """Silence is "this route did not report it", never "the agent has none".

    Four silences, each one a shape a live route returns: no ``configOptions``
    at all, options with no ``model`` entry, a ``model`` entry whose list is
    empty (a resumed session's answer), and raven's own adapter saying its
    catalog read failed. Erasing the menu on any of them takes the picker off
    the row until someone presses Test.
    """
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    kept = (AcpModelChoice(value="v/kept", name="kept", group="V"),)
    stored = _with_model_choices(cfg, *kept)
    store.record(stored)

    no_model_entry = {"sessionId": "s1", "configOptions": [{"id": "mode", "category": "mode", "options": []}]}
    for reply in (
        {"sessionId": "s1"},
        no_model_entry,
        _menu_reply(models=[]),
        _menu_reply(models=[{"name": "no-value-anywhere"}]),
        _menu_reply(models=[], unread=True),
    ):
        assert relearn_session_menus(stored, reply, store=store) is None, reply
    assert store.load([cfg])["a"].model_choices == kept


def test_a_menu_the_catalog_failed_to_read_is_not_taken(tmp_path: Path) -> None:
    """Raven's adapter flags a reply whose catalog read failed. Whatever it
    carries beside that flag is not a measurement of the agent's models."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    kept = (AcpModelChoice(value="v/kept"),)
    stored = _with_model_choices(cfg, *kept)
    store.record(stored)

    assert relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS, unread=True), store=store) is None
    assert store.load([cfg])["a"].model_choices == kept


def test_the_model_and_mode_menus_are_relearned_independently(tmp_path: Path) -> None:
    """One reply may carry either menu, both, or neither, and each is judged on
    its own: a reply naming models only must not cost the modes, and one naming
    modes only must not cost the models."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = replace(
        _with_modes(cfg, AcpMode(id="fast", description="old")),
        model_choices=(AcpModelChoice(value="old/model"),),
    )
    store.record(stored)

    models_only = relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS), store=store)
    assert models_only is not None
    assert models_only.model_choices == _GROUPED_CHOICES
    assert models_only.available_modes == stored.available_modes

    modes_only = relearn_session_menus(models_only, _session_result({"id": "deep", "description": "new"}), store=store)
    assert modes_only is not None
    assert [m.id for m in modes_only.available_modes] == ["deep"]
    assert modes_only.model_choices == _GROUPED_CHOICES

    flat = [{"value": "flat/one", "name": "one"}]
    both = relearn_session_menus(
        modes_only, _menu_reply(models=flat, modes=[{"id": "fast", "description": "back"}]), store=store
    )
    assert both is not None
    assert both.model_choices == (AcpModelChoice(value="flat/one", name="one", group=""),)
    assert [m.id for m in both.available_modes] == ["fast"]

    reread = store.load([cfg])["a"]
    assert (reread.model_choices, reread.available_modes) == (both.model_choices, both.available_modes)


def test_an_unchanged_model_menu_is_not_rewritten(tmp_path: Path) -> None:
    """Every route into a session carries the menu; a write per dispatch is the
    cost the mode relearn already refuses."""
    cfg = stub_config("a")
    stored = _with_model_choices(cfg, *_GROUPED_CHOICES)

    assert (
        relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS), store=SnapshotStore(tmp_path / "c")) is None
    )
    assert not (tmp_path / "c").exists()


def test_a_menu_never_measured_becomes_measured_once_a_reply_carries_it(tmp_path: Path) -> None:
    """A row recorded before the menu existed reads back with an empty one. The
    same menu read off a reply is a measurement, and the row must say so, or the
    boot backfill goes on re-measuring a menu that is already known."""
    cfg = stub_config("a")
    path = tmp_path / "caps.json"
    stored = replace(_with_model_choices(cfg), model_menu_measured=False)
    store = SnapshotStore(path=path)
    store.record(stored)
    assert store.has_model_menu("a") is False

    updated = relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS), store=store)

    assert updated is not None and updated.model_menu_measured is True
    assert store.has_model_menu("a") is True
    assert store.load([cfg])["a"].model_choices == _GROUPED_CHOICES


def test_a_relearn_from_an_older_record_does_not_overwrite_a_newer_measurement(tmp_path: Path) -> None:
    """A Test, or the boot backfill, may record while a dispatch is in flight on
    a backend built from the record before it. That backend's relearn holds the
    older record whole, and writing it back would undo the newer verdict,
    fingerprint included -- so it stands down when the stamp it was built from
    is no longer the one stored. The newer measurement brought its own menus,
    and what comes back is that record, unrevised, for the caller to build on."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    older, newer = _older_and_newer(cfg, store)
    stored_bytes = (tmp_path / "caps.json").read_bytes()

    assert relearn_session_menus(older, _menu_reply(models=_GROUPED_MODELS), store=store) == newer
    assert relearn_session_menus(older, _session_result({"id": "deep"}), store=store) == newer
    assert store.load([cfg])["a"] == newer
    assert (tmp_path / "caps.json").read_bytes() == stored_bytes, "standing down writes nothing at all"


def _older_and_newer(cfg: Any, store: SnapshotStore) -> tuple[CapabilitySnapshot, CapabilitySnapshot]:
    """A record a backend was built from, and the newer measurement stored over it."""
    older = _with_model_choices(cfg, AcpModelChoice(value="old/retired"))
    store.record(older)
    newer = replace(
        older,
        status="attention",
        detail="measured after the dispatch began",
        measured_at_ms=older.measured_at_ms + 1,
        model_choices=(AcpModelChoice(value="test/fresh"),),
    )
    store.record(newer)
    return older, newer


def test_a_relearn_that_stood_down_builds_on_the_newer_record_next_time(tmp_path: Path) -> None:
    """Standing down must not become standing down forever.

    The record handed back is the newer one, so the next reply is judged
    against the stamp actually stored and lands -- onto that record, keeping
    its verdict, and writing only the menu the reply reported. Without it, a
    backend no rebuild reached (a failed hot-apply, another process sharing the
    store) refused every reply until it was replaced.
    """
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    older, newer = _older_and_newer(cfg, store)

    base = relearn_session_menus(older, _menu_reply(models=_GROUPED_MODELS), store=store)
    assert base == newer
    again = relearn_session_menus(base, _menu_reply(models=_GROUPED_MODELS), store=store)

    assert again is not None and again.model_choices == _GROUPED_CHOICES
    stored = store.load([cfg])["a"]
    assert stored == replace(newer, model_choices=_GROUPED_CHOICES)
    assert (stored.status, stored.detail, stored.measured_at_ms) == ("attention", newer.detail, newer.measured_at_ms)


def test_a_newer_record_from_another_launch_config_is_handed_back_stale(tmp_path: Path) -> None:
    """The newer measurement may be of a config the caller was not launched
    with -- a Test after an edit. Handed to a caller holding the older record,
    it is not proof about that caller's launch, so it comes back flagged."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    older, newer = _older_and_newer(cfg, store)
    edited = replace(newer, fingerprint="after-an-edit", measured_at_ms=newer.measured_at_ms + 1)
    store.record(edited)

    handed = relearn_session_menus(older, _menu_reply(models=_GROUPED_MODELS), store=store)

    assert handed is not None and handed.stale is True
    assert replace(handed, stale=False) == edited
    assert store.load([cfg], allow_stale=True)["a"] == replace(edited, stale=True)


def test_a_backend_that_stood_down_refreshes_on_its_next_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end through the backend's own hook and the real store: the first
    reply after a newer measurement is refused and the backend takes that
    record on; the second refreshes the stored menu under the newer stamp."""
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    older, newer = _older_and_newer(cfg, SnapshotStore(path=path))
    backend = AcpAgentBackend(name="a", command="true", snapshot=older)
    rebuilds: list[int] = []
    backend.bind_caps_listener(lambda: rebuilds.append(1))

    backend._relearn_menus(_menu_reply(models=_GROUPED_MODELS))
    assert backend._snapshot == newer
    assert SnapshotStore(path=path).load([cfg])["a"] == newer

    backend._relearn_menus(_menu_reply(models=_GROUPED_MODELS))
    assert SnapshotStore(path=path).load([cfg])["a"] == replace(newer, model_choices=_GROUPED_CHOICES)
    assert backend._snapshot.model_choices == _GROUPED_CHOICES
    assert rebuilds == [1, 1]


def test_a_newer_row_this_build_cannot_read_is_neither_overwritten_nor_adopted(tmp_path: Path) -> None:
    """A newer measurement written by a Raven that knows a status this one does
    not: its stamp still says it is newer, so nothing is written over it, and
    it cannot be loaded, so there is no record to hand back either. The
    backend keeps what it holds and rebuilds nothing."""
    cfg = stub_config("a")
    path = tmp_path / "caps.json"
    older = _with_model_choices(cfg, AcpModelChoice(value="old/retired"))
    SnapshotStore(path=path).record(older)
    unreadable = {**older.to_row(), "status": "a-status-from-a-later-release", "measuredAtMs": 2}
    path.write_text(json.dumps({"version": 1, "snapshots": [unreadable]}), encoding="utf-8")
    stored_bytes = path.read_bytes()

    assert relearn_session_menus(older, _menu_reply(models=_GROUPED_MODELS), store=SnapshotStore(path=path)) is None
    assert path.read_bytes() == stored_bytes

    backend = AcpAgentBackend(name="a", command="true", snapshot=older)
    rebuilds: list[int] = []
    backend.bind_caps_listener(lambda: rebuilds.append(1))
    with patch("raven.acp_client.capabilities.default_snapshot_path", lambda: path):
        backend._relearn_menus(_menu_reply(models=_GROUPED_MODELS))
    assert backend._snapshot is older
    assert rebuilds == []
    assert path.read_bytes() == stored_bytes


def test_a_snapshot_file_that_cannot_be_written_costs_only_the_refresh(tmp_path: Path) -> None:
    """The store is a cache: a write that fails is said once in the log and
    the relearn reports nothing learned, rather than raising into the turn or
    handing the backend a record that was never stored."""
    cfg = stub_config("a")
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("a file where the store's directory should be", encoding="utf-8")
    store = SnapshotStore(path=blocker / "caps.json")
    stored = _with_model_choices(cfg, AcpModelChoice(value="old/retired"))

    with _loguru_capture("WARNING") as logs:
        assert relearn_session_menus(stored, _menu_reply(models=_GROUPED_MODELS), store=store) is None
    assert any("acp capability snapshot write failed" in line for line in logs), logs
    assert blocker.read_text(encoding="utf-8") == "a file where the store's directory should be"

    backend = AcpAgentBackend(name="a", command="true", snapshot=stored)
    rebuilds: list[int] = []
    backend.bind_caps_listener(lambda: rebuilds.append(1))
    with patch("raven.acp_client.capabilities.default_snapshot_path", lambda: blocker / "caps.json"):
        backend._relearn_menus(_menu_reply(models=_GROUPED_MODELS))
    assert backend._snapshot is stored
    assert rebuilds == []


def test_a_relearn_writes_only_the_menu_its_reply_reported(tmp_path: Path) -> None:
    """Backends of one agent each hold the record they were built from, and a
    relearn on one does not reach the others' copies. A second backend whose
    reply reported only modes must therefore leave the model menu the first
    one stored alone, rather than writing back the one it was built with."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    built_from = replace(
        _with_modes(cfg, AcpMode(id="fast", description="old")),
        model_choices=(AcpModelChoice(value="old/retired"),),
    )
    store.record(built_from)

    assert relearn_session_menus(built_from, _menu_reply(models=_GROUPED_MODELS), store=store) is not None
    other = relearn_session_menus(built_from, _session_result({"id": "deep", "description": "new"}), store=store)

    assert other is not None and other.model_choices == _GROUPED_CHOICES
    reread = store.load([cfg])["a"]
    assert reread.model_choices == _GROUPED_CHOICES
    assert [m.id for m in reread.available_modes] == ["deep"]


def test_has_model_menu_is_false_for_a_row_recorded_before_the_key_existed(tmp_path: Path) -> None:
    """A fabricated older-format row: everything ``record`` would have written,
    minus the ``modelChoices`` key that did not exist yet when it was recorded.

    ``CapabilitySnapshot.from_row`` cannot tell this apart from "measured, and
    the agent offers no menu" -- both default the field to ``()`` -- so the
    predicate has to read the raw row, not a loaded snapshot.
    """
    path = tmp_path / "caps.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "snapshots": [
                    {
                        "agent": "a",
                        "fingerprint": "f",
                        "status": "ready",
                        "detail": "",
                        "measuredAtMs": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    store = SnapshotStore(path=path)

    assert store.has_model_menu("a") is False


def test_has_model_menu_is_true_once_the_key_is_present_even_if_empty(tmp_path: Path) -> None:
    """An agent genuinely measured to offer no menu is not "old format": the
    key is there, it is just empty, and that must not force a re-verify."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    store.record(
        CapabilitySnapshot(
            agent="a", fingerprint=snapshot_fingerprint(cfg), status="ready", detail="", measured_at_ms=1
        )
    )

    assert store.has_model_menu("a") is True


def test_has_model_menu_is_true_for_an_agent_with_no_stored_row(tmp_path: Path) -> None:
    """ "Never measured" is the missing-snapshot branch's job, not this one's --
    the predicate must not itself demand a re-verify for a name nothing holds."""
    store = SnapshotStore(path=tmp_path / "caps.json")

    assert store.has_model_menu("nobody") is True


def test_the_backend_rebuilds_the_agent_table_when_the_menu_moved(tmp_path: Path) -> None:
    """The store is only half of it: a row's caps are materialized at apply time,
    so without the rebuild the spawn schema keeps offering the old wording until
    the next restart."""
    cfg = stub_config("a")
    store = SnapshotStore(path=tmp_path / "caps.json")
    stored = _with_modes(cfg, AcpMode(id="fast", description="old"))
    store.record(stored)

    backend = AcpAgentBackend(name="a", command="true", snapshot=stored)
    rebuilds: list[int] = []
    backend.bind_caps_listener(lambda: rebuilds.append(1))

    with patch("raven.acp_client.acp_agent.relearn_session_menus") as fake:
        fake.return_value = _with_modes(cfg, AcpMode(id="fast", description="new"))
        backend._relearn_menus(_session_result({"id": "fast", "description": "new"}))

    assert rebuilds == [1]
    assert [m.description for m in backend._snapshot.available_modes] == ["new"]


def test_a_failed_rebuild_does_not_reach_the_turn() -> None:
    """The menu is what the NEXT dispatch reads. Neither the write nor the table
    rebuild may cost the turn that happened to carry the evidence."""
    cfg = stub_config("a")
    stored = _with_modes(cfg, AcpMode(id="fast", description="old"))
    backend = AcpAgentBackend(name="a", command="true", snapshot=stored)
    backend.bind_caps_listener(lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    with patch("raven.acp_client.acp_agent.relearn_session_menus") as fake:
        fake.side_effect = RuntimeError("store is unwritable")
        backend._relearn_menus(_session_result({"id": "fast", "description": "new"}))

    with patch("raven.acp_client.acp_agent.relearn_session_menus") as fake:
        fake.return_value = _with_modes(cfg, AcpMode(id="fast", description="new"))
        backend._relearn_menus(_session_result({"id": "fast", "description": "new"}))

    assert [m.description for m in backend._snapshot.available_modes] == ["new"]


class _StubProvider:
    def get_default_model(self) -> str:
        return "stub-model"


def test_the_model_menu_survives_the_row_and_the_meta_built_back_off_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both halves of the round trip, because the field is invisible either way.

    ``format_agent_listing`` deliberately does not render ``model_choices``, so
    nothing on screen says whether a conversion dropped it. The only reader is
    the picker, and the pane hides the whole chip when the menu is empty -- a
    later edit that loses the field on one of the two paths would take the
    control off the screen with the suite still green. ``modes`` travels the
    same two conversions and is already pinned; this is the same assertion for
    the field beside it.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    menu = (
        AcpModelChoice(value="stub:model-a", name="model-a", group="Stub"),
        AcpModelChoice(value="stub:model-b", name="model-b", group="Stub"),
    )
    SnapshotStore(path=path).record(_with_model_choices(cfg, *menu))

    row = _row_for(cfg)
    assert row.caps.model_choices == menu, "the config's menu must reach the row"
    assert row.meta().model_choices == menu, "and the meta built back off that row must carry it"


def test_the_relearned_menu_reaches_the_roster_the_clamp_and_picker_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read-back that matters: not "was it recorded" but "can the consumer
    use it". The clamp that fits a session tier onto one agent, and the menu
    `subagents.instance.set_mode` answers with, are both built from the roster,
    and a row's capabilities are materialized when the table is applied -- so the
    store learning the new wording proves nothing on its own.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    stored = _with_modes(cfg, AcpMode(id="fast", name="Fast", description="what it used to say"))
    SnapshotStore(path=path).record(stored)

    mgr = SubagentManager(provider=_StubProvider(), workspace=tmp_path, max_concurrent=1, agents=[cfg])
    assert "what it used to say" in [m.description for m in mgr.agent_modes("a")]

    updated = relearn_session_menus(
        stored,
        _session_result({"id": "fast", "name": "Fast", "description": "what it says now"}),
        store=SnapshotStore(path=path),
    )
    assert updated is not None
    # What the backend's bound listener calls.
    mgr.refresh_agents()

    descriptions = [m.description for m in mgr.agent_modes("a")]
    assert "what it says now" in descriptions
    assert "what it used to say" not in descriptions


def test_a_tool_calls_own_subject_key_beats_a_discriminator_beside_it() -> None:
    """``target_file`` is a subject; ``variant`` sitting before it is not.

    Measured on grok-build 1.0.21, whose read sends
    ``{"variant": "ReadFile", "target_file": "hello.txt"}``. With no key matching,
    ``argument`` falls to its "first string value" sweep, and dict order handed it
    the discriminator -- so the row read ``read ReadFile`` and never named the file
    the agent had just read.
    """
    from raven.acp_client.acp_dialects import AcpDialect

    update = {
        "toolCallId": "t1",
        "kind": "read",
        "rawInput": {"variant": "ReadFile", "target_file": "hello.txt"},
    }
    assert AcpDialect().argument(update) == "hello.txt"


async def test_a_second_opening_frame_for_one_call_revises_it_rather_than_repeating_it() -> None:
    """One ``toolCallId`` is one call, however many ``tool_call`` frames carry it.

    The spec revises a call with ``tool_call_update``. Measured on codebuddy-code
    2.146.0, which re-sends ``tool_call`` instead -- first as ``kind: "other"``
    titled ``Read``, then again with ``kind: "read"`` once it knows. Appending on
    every opening frame therefore rendered one read as two assistant rows, and the
    single result could only pair with one of them, leaving the other dangling for
    good.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "c1",
            "kind": "other",
            "title": "Read",
            "rawInput": {"file_path": "/x/hello.txt"},
        }
    )
    await feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "c1",
            "kind": "read",
            "title": "Read /x/hello.txt",
            "rawInput": {"file_path": "/x/hello.txt"},
        }
    )
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"})

    calls = [event for event in col.events if event["t"] == "call"]
    assert len(calls) == 1, f"one call expected, got {[c['call'].name for c in calls]}"
    # The later frame names it: `kind` is finer than the `other` the first carried.
    assert calls[0]["call"].name == "read"
    assert len([event for event in col.events if event["t"] == "result"]) == 1
    # And the rendered rows pair up, with no assistant row left without its result.
    rows = col.messages()
    assert [row["role"] for row in rows] == ["assistant", "tool"], rows


# ---- what a turn wrote -----------------------------------------------------


async def _feed(collector: Any, *frames: dict) -> None:
    for frame in frames:
        await collector("session/update", {"update": frame})


def _diff_block(path: str, new_text: str, old_text: str | None = None) -> dict:
    """One ``diff`` entry of a tool call's content, as the spec shapes it."""
    block: dict[str, Any] = {"type": "diff", "path": path, "newText": new_text}
    if old_text is not None:
        block["oldText"] = old_text
    return block


async def test_a_diff_block_for_a_new_file_is_recorded_as_a_creation(tmp_path: Path) -> None:
    """The acp lane's only account of its agent's own writes. Without it a node
    that produced ten files reported none, and the desk read "no changes"."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(
            col,
            {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit", "title": "Write deck.md"},
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block(str(tmp_path / "deck.md"), "one\ntwo\n")],
            },
        )

    assert did.files == [{"path": "deck.md", "op": "add", "add": 2, "del": 0, "size": 8}]


async def test_a_diff_block_over_an_existing_file_is_an_edit_with_its_counts(tmp_path: Path) -> None:
    """``oldText`` is what says the file was there, and the two texts are the
    only place the line counts can come from."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(
            col,
            {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"},
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("notes.md", "keep\nnew\nextra\n", old_text="keep\nold\n")],
            },
        )

    # A relative path is resolved against the session's working directory, which
    # is the only thing an adapter could have meant it relative to.
    assert did.files == [{"path": "notes.md", "op": "edit", "add": 2, "del": 1, "size": 15}]


async def test_a_failed_call_records_nothing_from_its_blocks(tmp_path: Path) -> None:
    """Half an edit the agent then abandoned is not a change anyone can open:
    the block is a claim, and only what the disk shows counts -- here nothing."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(
            col,
            {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"},
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "failed",
                "content": [_diff_block("notes.md", "half\n")],
            },
        )

    assert did.files == []


async def test_one_call_settles_once_however_many_frames_repeat_it(tmp_path: Path) -> None:
    """Adapters re-send frames (codebuddy re-opens a call it already announced),
    and a second completion would count the same write twice."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    done = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "c1",
        "status": "completed",
        "content": [_diff_block("notes.md", "one\ntwo\n")],
    }
    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        # Really on disk: with nothing at the path, a second settling cancels the
        # entry away as a removal and the block puts it straight back, landing on
        # these same numbers whether or not the call settled twice.
        (tmp_path / "notes.md").write_text("one\ntwo\n", encoding="utf-8")
        await _feed(col, done, dict(done))

    assert did.files == [{"path": "notes.md", "op": "add", "add": 2, "del": 0, "size": 8}]


async def test_a_file_a_call_left_on_disk_with_no_diff_block_is_still_recorded(tmp_path: Path) -> None:
    """A command the agent ran reports its output and nothing else, so the only
    sign of what it produced is the directory changing around the call."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "execute"})
        (tmp_path / "built.txt").write_text("a\nb\n", encoding="utf-8")
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"})

    assert did.files == [{"path": "built.txt", "op": "add", "add": 2, "del": 0, "size": 4}]


async def test_a_file_this_turn_wrote_and_a_later_call_removed_reads_as_a_deletion(tmp_path: Path) -> None:
    """Counted once, not twice: the watch reports the removal with the lines the
    file held, and the listing that also saw it go is told to skip the path."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    made = tmp_path / "scratch.md"
    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        made.write_text("one\ntwo\nthree\n", encoding="utf-8")
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("scratch.md", "one\ntwo\nthree\n")],
            },
        )
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c2", "kind": "execute"})
        made.unlink()
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "completed"})

    # Created and removed inside one run nets to nothing, the way git shows
    # nothing for a file born and deleted inside one range.
    assert did.files == []


async def test_a_pre_existing_file_a_call_removes_is_a_deletion(tmp_path: Path) -> None:
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    doomed = tmp_path / "old.md"
    doomed.write_text("one\ntwo\n", encoding="utf-8")
    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "execute"})
        doomed.unlink()
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"})

    assert did.files == [{"path": "old.md", "op": "delete", "add": 0, "del": 0, "size": None}]


async def test_a_running_acp_node_shows_its_files_through_the_live_account(tmp_path: Path) -> None:
    """``tasks.list`` overlays a running node from the live activity, so a file
    recorded mid-turn has to be readable there before the record lands."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity
    from raven.agent.subagent.task_rows import _overlay_live

    with activity.collecting(live_key="acp-live") as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(
            col,
            {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"},
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("deck.md", "one\n")],
            },
        )
        node: dict[str, Any] = {
            "status": "running",
            "files": [],
            "tokens_in": None,
            "tokens_out": None,
            "tool_call_count": None,
        }
        _overlay_live(node, activity.live("acp-live"))

    assert node["files"] == did.files == [{"path": "deck.md", "op": "add", "add": 1, "del": 0, "size": 4}]


async def test_a_whole_file_block_over_a_file_that_was_there_is_a_rewrite(tmp_path: Path) -> None:
    """claude-agent-acp announces every ``Write`` with no ``oldText``, whether or
    not the file existed, so the block alone cannot tell a creation from a
    rewrite -- the listing taken when the call opened can."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.acp_client.acp_dialects import ClaudeCodeDialect
    from raven.agent.subagent import activity

    kept = tmp_path / "w.md"
    kept.write_text("old\n", encoding="utf-8")
    with activity.collecting() as did:
        col = _TurnCollector(dialect=ClaudeCodeDialect(), workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        kept.write_text("new\n", encoding="utf-8")
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("w.md", "new\n")],
            },
        )

    assert did.files == [{"path": "w.md", "op": "write", "add": 1, "del": 0, "size": 4}]


async def test_a_rewritten_file_a_later_call_removes_still_reads_as_a_deletion(tmp_path: Path) -> None:
    """The cost of reading a rewrite as a creation: created-then-deleted nets to
    nothing, so a file the user had would vanish from the account that says the
    run deleted it."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.acp_client.acp_dialects import ClaudeCodeDialect
    from raven.agent.subagent import activity

    doomed = tmp_path / "w.md"
    doomed.write_text("old\n", encoding="utf-8")
    with activity.collecting() as did:
        col = _TurnCollector(dialect=ClaudeCodeDialect(), workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        doomed.write_text("new\n", encoding="utf-8")
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("w.md", "new\n")],
            },
        )
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c2", "kind": "execute"})
        doomed.unlink()
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "completed"})

    assert did.files == [{"path": "w.md", "op": "delete", "add": 0, "del": 1, "size": None}]


async def test_a_removal_reported_as_a_diff_block_is_a_deletion(tmp_path: Path) -> None:
    """codex-acp reports a removal as the old content against an empty new one.
    Read as an edit it would say the file is there and empty, and the listing
    that also saw it go is told to skip the path -- so as the turn's last call
    nothing would correct it."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    gone = tmp_path / "gone.md"
    gone.write_text("one\ntwo\n", encoding="utf-8")
    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "delete"})
        gone.unlink()
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [
                    {
                        "type": "diff",
                        "path": "gone.md",
                        "oldText": "one\ntwo\n",
                        "newText": "",
                        "_meta": {"kind": "delete"},
                    }
                ],
            },
        )

    assert did.files == [{"path": "gone.md", "op": "delete", "add": 0, "del": 2, "size": None}]


async def test_the_hunks_of_one_edit_are_one_change(tmp_path: Path) -> None:
    """An adapter sends one block per hunk of the same edit (claude-agent-acp
    builds them from the patch's structure), so keeping the last block alone
    would report whichever hunk arrived last as the whole change."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    edited = tmp_path / "m.py"
    edited.write_text("a\nb\nc\nd\ne\n", encoding="utf-8")
    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        edited.write_text("A\nb\nc\nd\nE\n", encoding="utf-8")
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [
                    _diff_block("m.py", "A\nb", old_text="a\nb"),
                    _diff_block("m.py", "d\nE", old_text="d\ne"),
                ],
            },
        )

    # Size off the file, not off a hunk: the block is a fragment, the panel shows
    # the file.
    assert did.files == [{"path": "m.py", "op": "edit", "add": 2, "del": 2, "size": 10}]


async def test_a_file_two_calls_in_flight_both_see_is_counted_once(tmp_path: Path) -> None:
    """Claude Code runs tool calls in parallel, and a file written while two are
    open is created inside both windows -- recorded from each listing, its lines
    are counted twice."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "a", "kind": "execute"})
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "b", "kind": "execute"})
        (tmp_path / "byA.txt").write_text("1\n2\n3\n", encoding="utf-8")
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed"})
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "b", "status": "completed"})

    assert did.files == [{"path": "byA.txt", "op": "add", "add": 3, "del": 0, "size": 6}]


async def test_at_the_listing_ceiling_the_oldest_open_call_gives_up_its_own(tmp_path: Path) -> None:
    """A call that never reports an end holds its listing for the turn. Refusing
    the newest instead of dropping the oldest would leave every later call with
    no account of what it did at all."""
    from raven.acp_client.acp_agent import _MAX_OPEN_LISTINGS, _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        for index in range(_MAX_OPEN_LISTINGS + 1):
            await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": f"k{index}", "kind": "execute"})
        (tmp_path / "late.txt").write_text("x\n", encoding="utf-8")
        await _feed(
            col,
            {"sessionUpdate": "tool_call_update", "toolCallId": f"k{_MAX_OPEN_LISTINGS}", "status": "completed"},
        )

    assert did.files == [{"path": "late.txt", "op": "add", "add": 1, "del": 0, "size": 2}]


async def test_a_call_that_cannot_write_a_file_is_not_listed_around(tmp_path: Path) -> None:
    """Two walks of the working tree run on the connection's read loop, which
    every session sharing it waits behind. A read leaves no file to find."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting():
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "r1", "kind": "read"})
        assert col._listings == {}


async def test_a_call_first_seen_already_over_is_read_from_its_blocks_alone(tmp_path: Path) -> None:
    """A listing taken once the call is over is the state after it. Read as the
    state before, it would say every file the call created had been there all
    along -- so a call with no opening frame gets no listing at all."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        (tmp_path / "deck.md").write_text("one\n", encoding="utf-8")
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("deck.md", "one\n")],
            },
        )

    assert did.files == [{"path": "deck.md", "op": "add", "add": 1, "del": 0, "size": 4}]


# ---- the roster ------------------------------------------------------------


def _snapshot(
    agent: str, cfg: Any, *, can_resume: bool, can_load: bool = False, can_steer: bool = False
) -> CapabilitySnapshot:
    """One handshake's capabilities.

    Either ``can_load`` or ``can_resume`` makes the snapshot resumable: raven
    reopens a session with ``session/load`` where the agent declares it and with
    ``session/resume`` where it declares only that. A fixture meaning "a
    stateless agent" has to leave both off.
    """
    return CapabilitySnapshot(
        agent=agent,
        fingerprint=snapshot_fingerprint(cfg),
        status="ready",
        detail="",
        measured_at_ms=1,
        can_resume=can_resume,
        can_load=can_load,
        can_steer=can_steer,
    )


def test_acp_statefulness_comes_from_the_snapshot_not_a_config_field() -> None:
    """The regression that would silently disable the whole session story.

    ``third_party_agent_meta`` derived ``stateful`` from ``resume_command``, which
    an acp entry does not have. Left alone, every acp agent reads as stateless --
    which strips ``instance`` out of the spawn schema entirely and makes the DAG
    pre-check reject any graph sharing a handle.
    """
    cfg = stub_config("a")
    assert third_party_agent_meta(cfg, snapshot=None).stateful is False
    assert third_party_agent_meta(cfg, snapshot=_snapshot("a", cfg, can_resume=True, can_load=True)).stateful is True
    assert third_party_agent_meta(cfg, snapshot=_snapshot("a", cfg, can_resume=False, can_load=False)).stateful is False


def test_statefulness_follows_whichever_reopening_call_the_agent_answers() -> None:
    """``loadSession`` or ``sessionCapabilities.resume``: either is a call raven makes.

    Read from ``resume`` alone, an agent advertising ``loadSession`` alone was
    marked stateless and never even reached the load call -- measured
    2026-09-07, github-copilot 1.0.83, codebuddy 2.146.0 and pi-acp 0.0.33 all
    report ``resume: false`` with ``loadSession: true``, and all three resume
    correctly when ``session/load`` is called.

    The reverse pairing reopens with ``session/resume``. Measured 2026-11-09 on
    DeepSeek Harness 0.2.2-rc.1 (``dsh --profile acp``), which declares
    ``resume`` and no ``loadSession``: a word planted in a session came back
    from a second process that resumed it. Read from ``loadSession`` alone, that
    agent was stateless, and every turn on one of its handles started over.
    """
    cfg = stub_config("a")
    assert third_party_agent_meta(cfg, snapshot=_snapshot("a", cfg, can_resume=False, can_load=True)).stateful is True
    assert third_party_agent_meta(cfg, snapshot=_snapshot("a", cfg, can_resume=True, can_load=False)).stateful is True
    assert third_party_agent_meta(cfg, snapshot=_snapshot("a", cfg, can_resume=False, can_load=False)).stateful is False


def test_acp_meta_reads_the_stored_snapshot_when_none_is_passed(tmp_path: Path, monkeypatch) -> None:
    """So a caller that knows nothing about ACP needs no change.

    The spawn manager and the DAG tool both call ``third_party_agent_meta(cfg)``
    with no snapshot; keeping the lookup inside is what lets them stay untouched.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    assert third_party_agent_meta(cfg).stateful is False
    SnapshotStore(path=path).record(_snapshot("a", cfg, can_resume=True, can_load=True))
    assert third_party_agent_meta(cfg).stateful is True


def test_a_refresh_makes_a_newly_resumable_agent_addressable(tmp_path: Path, monkeypatch) -> None:
    """The read-back for a re-measurement: not "was the snapshot recorded" but
    "will the manager now let a direct chat address it".

    ``create_instance`` refuses a stateless agent through ``declared_stateful``,
    which reads the row the table materialized -- so an agent measured stateless
    once stays unaddressable until the table is re-derived, however many times it
    is re-measured. This is the whole reason ``subagents.test`` takes the
    agents-table door after an acp measurement.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    SnapshotStore(path=path).record(_snapshot("a", cfg, can_resume=False))

    mgr = SubagentManager(provider=_StubProvider(), workspace=tmp_path, max_concurrent=1, agents=[cfg])
    assert mgr.declared_stateful("a") is False

    SnapshotStore(path=path).record(_snapshot("a", cfg, can_resume=True, can_load=True))
    assert mgr.declared_stateful("a") is False, "the table holds the measurement it was built with"

    mgr.apply_agents([cfg])
    assert mgr.declared_stateful("a") is True


def test_acp_backend_statefulness_follows_the_snapshot() -> None:
    cfg = stub_config("a")
    assert build_third_party_backend(cfg).is_stateful is False
    backend = AcpAgentBackend(
        name="a", command=cfg.command, snapshot=_snapshot("a", cfg, can_resume=True, can_load=True), registry=None
    )
    assert backend.is_stateful is True


def test_the_backend_and_the_roster_agree_a_resume_only_agent_is_stateful() -> None:
    """Two readers of one fact. If the roster offered ``instance`` for an agent
    the backend then treated as stateless, a reused handle would be accepted by
    the spawn schema and silently start a fresh session on every turn."""
    cfg = stub_config("a")
    snapshot = _snapshot("a", cfg, can_resume=True, can_load=False)
    backend = AcpAgentBackend(name="a", command=cfg.command, snapshot=snapshot, registry=None)
    assert (backend.is_stateful, third_party_agent_meta(cfg, snapshot=snapshot).stateful) == (True, True)


# ---- test-verdict fingerprinting -------------------------------------------


def test_two_acp_agents_do_not_share_one_test_verdict() -> None:
    """The regression that would hand agent A's verdict to agent B.

    ``probe_state.fingerprint`` dispatched on ``kind == "openai"`` and fell through
    to the cli field list for everything else. An acp entry has none of those
    fields, so every acp agent digested identically.
    """
    a = ThirdPartyAcpSubagentConfig(name="a", command="hermes acp")
    b = ThirdPartyAcpSubagentConfig(name="b", command="openclaw acp")
    c = ThirdPartyAcpSubagentConfig(name="c", command="hermes acp", ready_timeout_ms=45000)
    assert len({fingerprint(a), fingerprint(b), fingerprint(c)}) == 3


def test_cli_verdict_digests_are_unchanged() -> None:
    """Adding a kind must not silently discard every remembered cli verdict."""
    import hashlib

    from raven.agent.subagent.probe_state import _CLI_FIELDS

    cfg = ThirdPartyCliSubagentConfig(name="x", command="claude -p {prompt}")
    payload = {name: getattr(cfg, name, None) for name in _CLI_FIELDS}
    expected = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    assert fingerprint(cfg) == expected


# ---- the free probe --------------------------------------------------------


async def test_probe_does_not_show_a_green_light_before_verification(tmp_path: Path, monkeypatch) -> None:
    """The regression that would report an unusable agent as ready.

    For a cli agent ``shutil.which`` is a fair proxy for "usable". For an ACP
    server it is not: the executable existing says nothing about whether it
    speaks the protocol, holds a credential, or can reach the gateway it bridges
    to. So an unverified entry is ``attention``, never ``ready``.
    """
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")
    cfg = stub_config("a")
    result = await probe_one(cfg, source="config")
    assert result.kind == "acp"
    assert result.status == "attention"
    assert "have not been recorded yet" in result.detail

    SnapshotStore(path=tmp_path / "caps.json").record(await verify_agent(cfg))
    assert (await probe_one(cfg, source="config")).status == "ready"


async def test_probe_reports_a_missing_launcher() -> None:
    cfg = ThirdPartyAcpSubagentConfig(name="ghost", command="raven-no-such-acp-binary")
    result = await probe_one(cfg, source="config")
    assert result.status == "missing"
    assert "not on the login shell PATH" in result.detail


async def test_an_explicit_test_retries_past_a_stale_recorded_failure(tmp_path: Path, monkeypatch) -> None:
    """The regression that made one slow first launch permanent.

    A failed verify (e.g. npx downloading the adapter past the ready timeout)
    records a ``missing`` snapshot; the probe then reports that snapshot, and a
    test that trusted the probe returned the stale verdict in milliseconds
    without ever reconnecting. An explicit test is a request for a fresh
    verdict, so it must connect live and overwrite the recorded failure.
    """
    from raven.agent.subagent.probe import run_test

    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")
    cfg = stub_config("a")
    stale = await verify_agent(stub_config("a", mode="silent", ready_timeout_ms=1000))
    assert stale.status == "missing"
    SnapshotStore(path=tmp_path / "caps.json").record(
        CapabilitySnapshot(**{**stale.__dict__, "agent": "a", "fingerprint": snapshot_fingerprint(cfg)})
    )
    assert (await probe_one(cfg, source="config")).status == "missing"

    result = await run_test(cfg, source="config")
    assert result.ok, result.detail
    assert (await probe_one(cfg, source="config")).status == "ready"


async def test_an_acp_test_is_the_agents_own_answer_and_not_its_handshake(tmp_path: Path, monkeypatch) -> None:
    """The handshake cannot answer whether the agent works, so it is not the verdict.

    ACP carries no authenticated-state field, so an agent that defers its
    credential to the first model call opens a session happily and fails
    afterwards -- six of the thirteen registry agents measured on 2026-09-07 did
    exactly that. The stub's ``empty_turn`` is that agent: ``initialize`` and
    ``session/new`` both succeed, and the prompt comes back empty with the
    provider's 401 on stderr.
    """
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")
    cfg = stub_config("defers-its-credential", mode="empty_turn")

    assert (await verify_agent(cfg)).usable is True, "the premise: the handshake is happy about this agent"

    result = await run_test(cfg, source="config")
    assert result.ok is False, "the handshake passed but the agent cannot run a turn"
    # The provider's own refusal reaches the operator: the whole point of asking
    # the agent rather than its handshake is that only the agent knows this.
    assert "HTTP 401" in result.detail
    # The half that worked is kept behind the verdict, because "it connected and
    # then said nothing" is a different failure from "it is not installed".
    assert "connected to stub-agent" in result.detail


async def test_recording_capabilities_never_prompts_the_agent(tmp_path: Path, monkeypatch) -> None:
    """The seam that keeps every writer but the Test button free of a model call.

    An explicit Test spends one on purpose. Nothing else may: the boot backfill
    runs once per installed preset per boot, and a connect has already paid for
    its own ping by the time it records. Both write through
    ``record_capabilities``, so the line lives here rather than in each caller.
    """
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")

    async def refuse_to_ping(_cfg: Any) -> Any:
        raise AssertionError("record_capabilities must reach its verdict without prompting the agent")

    monkeypatch.setattr("raven.agent.subagent.probe.ping_agent", refuse_to_ping)

    snapshot = await record_capabilities(stub_config("recorded-for-free"))
    assert snapshot.usable is True


# ---- dispatch --------------------------------------------------------------


async def test_dispatch_returns_the_agents_answer(tmp_path: Path) -> None:
    backend = build_third_party_backend(stub_config("a"))
    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert reply == "pong"


async def test_a_dispatch_puts_the_attachments_beside_the_text_as_resource_links(tmp_path: Path) -> None:
    """The block an editor sends for an @-mentioned file, carrying the absolute path
    the agent's own tools can open; the text block is the task, unchanged."""
    import json

    from raven.spine.message import Media

    deck = tmp_path / "house style.pptx"
    deck.write_bytes(b"pptx")
    backend = build_third_party_backend(stub_config("a", mode="echo_blocks"))

    reply = await backend.run(
        "use my template",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        media=(Media(path=str(deck), mime="application/octet-stream", kind="file"),),
    )

    assert json.loads(reply) == [
        {"type": "text", "text": "use my template"},
        {"type": "resource_link", "uri": deck.resolve().as_uri(), "name": "house style.pptx"},
    ]


async def test_a_dispatch_relearns_the_menu_the_agent_now_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the wire evidence reaches the store without anyone testing.

    The launch fingerprint cannot see a reworded mode, so before this the cached
    menu only moved when a person pressed Test. The agent re-advertises it on
    every route into a session, and a dispatch is the first place that is seen.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    SnapshotStore(path=path).record(
        CapabilitySnapshot(
            agent="a",
            fingerprint=snapshot_fingerprint(cfg),
            status="ready",
            detail="",
            measured_at_ms=1,
            available_modes=(AcpMode(id="fast", name="Fast", description="what it used to say"),),
        )
    )

    backend = build_third_party_backend(cfg)
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    learned = SnapshotStore(path=path).load([cfg])["a"].available_modes
    assert [(m.id, m.description) for m in learned] == [
        ("fast", "converges early"),
        ("deep", "searches longer"),
    ]


async def test_a_dispatch_relearns_the_model_menu_from_its_own_session_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model menu rides the same reply, and costs nothing to read off it.

    Pinned both ways: the stored menu moves to what the agent serves now, and
    the dispatch sends the one ``session/new`` it was always going to send --
    no verify, no probe, no second launch. A refresh that bought its evidence
    with a handshake would spend a process start on every dispatch.
    """
    from raven.acp_client.client import AcpClient

    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    SnapshotStore(path=path).record(
        _with_model_choices(cfg, AcpModelChoice(value="stub:retired", name="retired", group="Stub"))
    )

    async def no_handshake(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("a dispatch must not measure the agent to refresh its menu")

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", no_handshake)
    monkeypatch.setattr("raven.agent.subagent.probe.record_capabilities", no_handshake)
    monkeypatch.setattr("raven.agent.subagent.probe.ping_agent", no_handshake)
    sent: list[str] = []
    launches: list[str] = []
    real_request, real_launch = AcpClient.request, AcpClient.launch.__func__

    async def counting_request(self: Any, method: str, *args: Any, **kwargs: Any) -> Any:
        sent.append(method)
        return await real_request(self, method, *args, **kwargs)

    async def counting_launch(cls: Any, **kwargs: Any) -> Any:
        launches.append(kwargs.get("name", ""))
        return await real_launch(cls, **kwargs)

    monkeypatch.setattr(AcpClient, "request", counting_request)
    monkeypatch.setattr(AcpClient, "launch", classmethod(counting_launch))

    backend = build_third_party_backend(cfg)
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    assert SnapshotStore(path=path).load([cfg])["a"].model_choices == (
        AcpModelChoice(value="stub:model-a", name="model-a", group="Stub"),
        AcpModelChoice(value="stub:model-b", name="model-b", group="Stub"),
    )
    assert launches == ["a"], "one process, the dispatch's own"
    assert sent.count("initialize") == 1 and sent.count("session/new") == 1, sent


async def test_dispatch_records_the_runs_own_transcript(tmp_path: Path) -> None:
    """The acp lane can see every step, so the record keeps them.

    Provider-shaped on purpose: one assistant message per tool call wearing the
    thought that preceded it, then a role=tool result matched by call id --
    the exact shape session.resume stores, so one renderer draws both.

    The call is named by the transport, not by the adapter's title and not in
    raven's vocabulary: the record has to say what the agent actually ran, and
    the read boundary is what turns that name into the one a renderer keys a
    verb off.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a"))
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert did.transcript, "the acp backend must publish its transcript"
    call = next(m for m in did.transcript if m.get("tool_calls"))
    assert call["role"] == "assistant"
    assert call["reasoning_content"] == "thinking"
    assert call["tool_calls"][0]["function"]["name"] == "read", "the record keeps the transport's own name"
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"path": "src/a.py"}
    result = next(m for m in did.transcript if m.get("role") == "tool")
    assert result["tool_call_id"] == "t1"
    assert result["content"] == "the file says hello"


async def test_the_collector_serves_a_timestamped_partial_while_in_flight() -> None:
    """A watching panel reads the run as it happens: every rendered message
    carries the wall clock of the event that opened it, and the in-flight shape
    appends whatever answer text has streamed so far -- which the settled shape
    must NOT carry, because the record keeps the answer in out.md.

    The shape itself is pinned in ``tests/test_subagent_turn_rows.py`` now that
    both transports build it through one module. This case stays end to end on
    purpose: an adapter that mapped the wrong event field would satisfy every
    unit test over there and still produce the wrong rows here."""
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hmm"}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "read x"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "half an ans"}})

    live = col.messages(in_flight=True)
    assert live[-1] == {"role": "assistant", "content": "half an ans", "timestamp": live[-1]["timestamp"]}
    assert all(m.get("timestamp") for m in live), f"unstamped message in {live}"

    settled = col.messages()
    assert all(m.get("content") != "half an ans" for m in settled), "the answer belongs to out.md, not the transcript"


async def test_dispatch_accepts_the_managers_full_keyword_set(tmp_path: Path) -> None:
    """``SubagentManager`` passes one keyword set to whichever backend it
    resolved, ``provider`` and ``model`` included. The ACP launch carries the
    binding into its worker environment, so a pooled worker follows the turn
    that dispatched it. The parameters still have to be accepted uniformly:
    without them every ACP dispatch died of a TypeError before the agent was
    contacted.
    """
    backend = build_third_party_backend(stub_config("a"))
    reply = await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        session_key="s1",
        instance="h1",
        provider=object(),
        model="whatever",
    )
    assert reply == "pong"


_TURN_COUNTS = {"inputTokens": 1200, "outputTokens": 34, "cachedReadTokens": 800, "totalTokens": 2034}


async def _counted(tmp_path: Path, **env: str) -> tuple[int | None, int | None]:
    """The run record's token counts for one turn of a stub reporting usage as ``env`` says."""
    from raven.agent.subagent import activity

    cfg = stub_config("a")
    cfg.env.update(env)
    backend = build_third_party_backend(cfg)
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    return did.tokens_in, did.tokens_out


async def test_the_turns_token_counts_reach_the_run_record(tmp_path: Path) -> None:
    """claude-agent-acp and codex-acp put a turn's counts on the prompt response.

    Their ``usage_update`` carries the window (``used``, ``size``) and the cost,
    no counts, and only it was read -- so every ACP run's record said nothing
    about tokens, and the tasks board showed none for an agent that sent them.
    """
    assert await _counted(tmp_path, ACP_STUB_PROMPT_USAGE=json.dumps(_TURN_COUNTS)) == (1200, 34)


async def test_counts_in_both_places_are_counted_once(tmp_path: Path) -> None:
    """``note_usage`` adds, so an agent that repeats its counts in the update
    must not have the turn's tokens doubled."""
    both = {
        "ACP_STUB_PROMPT_USAGE": json.dumps(_TURN_COUNTS),
        "ACP_STUB_USAGE_UPDATE": json.dumps({"used": 42, "size": 1000, "inputTokens": 1200, "outputTokens": 34}),
    }
    assert await _counted(tmp_path, **both) == (1200, 34)


async def test_an_agent_counting_only_in_its_update_is_still_read(tmp_path: Path) -> None:
    """The spelling an earlier agent was seen sending stays read."""
    update = {"used": 42, "size": 1000, "inputTokens": 1200, "outputTokens": 34}
    assert await _counted(tmp_path, ACP_STUB_USAGE_UPDATE=json.dumps(update)) == (1200, 34)


@pytest.mark.parametrize(
    ("agent", "version", "counted"),
    [
        ("claude-agent-acp", "0.94.0", (1200, 34)),
        ("codex-acp", "2.2.2", (1200, 34)),
        ("codex-acp", "2.1.1", (None, None)),
        ("codex-acp", "", (None, None)),
    ],
)
async def test_prompt_usage_is_read_only_where_it_counts_the_turn(
    tmp_path: Path, agent: str, version: str, counted: tuple[int | None, int | None]
) -> None:
    """claude-agent-acp sums the turn's calls, and so does codex-acp from 2.2.1.
    Before that codex-acp sent the last call alone (``tokenUsage.last``), so a
    twenty-call turn would be recorded as one call's tokens -- a confident
    undercount where there was no count before."""
    env = {
        "ACP_STUB_AGENT_NAME": agent,
        "ACP_STUB_AGENT_VERSION": version,
        "ACP_STUB_PROMPT_USAGE": json.dumps(_TURN_COUNTS),
    }
    assert await _counted(tmp_path, **env) == counted


async def _booked(
    tmp_path: Path,
    runs: int = 1,
    *,
    bound: bool = False,
    preset: str | None = None,
    raises: type[Exception] | None = None,
    **env: str,
):
    """What the usage ledger holds for ``runs`` turns on one instance of a stub reporting as ``env`` says.

    ``raises`` is what each turn is expected to fail with.
    """
    from datetime import datetime, timedelta, timezone

    from raven.token_wise import usage_context
    from raven.token_wise.usage_tracker import delegated_usage

    cfg = stub_config("a")
    cfg.env.update(env)
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    if bound:
        await registry.commit("cli:root", "a", "work", "earlier-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
        preset=preset,
    )
    since = datetime.now(timezone.utc) - timedelta(seconds=1)
    ledger = tmp_path / "telemetry"
    with usage_context.bind("cli:root", {"root_session_key": "cli:root", "telemetry_dir": str(ledger)}):
        for n in range(runs):
            turn = backend.run(
                "ping", task_id=f"t{n}", workspace=tmp_path, session_key="cli:root", instance="work", executor=None
            )
            if raises is None:
                await turn
            else:
                with pytest.raises(raises):
                    await turn
    return delegated_usage("cli:root", since, telemetry_dir=ledger)


_CLAUDE_TURN = {
    "ACP_STUB_AGENT_NAME": "claude-agent-acp",
    "ACP_STUB_PROMPT_USAGE": json.dumps(_TURN_COUNTS),
}


async def test_a_third_party_agents_turn_is_booked_in_the_usage_ledger(tmp_path: Path) -> None:
    """An in-process sub-agent's calls are booked under the conversation that
    delegated them; an ACP agent's turn was not, so its spend was missing from
    every total that conversation reported."""
    got = await _booked(tmp_path, ACP_STUB_COST_PER_PROMPT="0.0125", **_CLAUDE_TURN)

    assert (got.calls, got.input_tokens, got.output_tokens) == (1, 1200, 34)
    assert got.cost_usd == pytest.approx(0.0125)


@pytest.mark.parametrize(
    "reported",
    [
        {},
        {
            "ACP_STUB_AGENT_NAME": "codex-acp",
            "ACP_STUB_AGENT_VERSION": "2.1.1",
            "ACP_STUB_PROMPT_USAGE": json.dumps(_TURN_COUNTS),
        },
    ],
    ids=["no-counts", "last-call-counts"],
)
async def test_a_turn_whose_counts_are_unknown_still_books_its_cost(tmp_path: Path, reported: dict[str, str]) -> None:
    """``usage_update`` carries the window and the cost and no counts, so a turn
    can arrive with a cost and no counts that are the turn's. Its cost is booked
    and its counts are left missing: not dropped with them, nor written as zeros."""
    got = await _booked(tmp_path, ACP_STUB_COST_PER_PROMPT="0.0125", **reported)

    assert got.calls == 1
    assert got.cost_usd == pytest.approx(0.0125) and got.cost_missing_calls == 0
    assert (got.input_missing_calls, got.output_missing_calls) == (1, 1)


async def test_a_turn_with_neither_counts_nor_cost_books_nothing(tmp_path: Path) -> None:
    """A row that knows nothing would still count as a call."""
    got = await _booked(tmp_path)

    assert got.calls == 0


@pytest.mark.parametrize(
    ("preset", "failed"),
    [
        (None, {"ACP_STUB_EMPTY_PROMPTS": "1"}),
        ("github_copilot", {"ACP_STUB_REPLY": "Error: 402 Your credit balance is too low. Please add credits."}),
    ],
    ids=["empty", "refused"],
)
async def test_a_turn_that_answered_nothing_usable_still_books_its_spend(
    tmp_path: Path, preset: str | None, failed: dict[str, str]
) -> None:
    """The turn is booked before the empty-turn and refusal checks fail it: what
    it answered is unusable, and what it spent was still spent."""
    from raven.acp_client.acp_agent import AcpEmptyTurnError

    got = await _booked(tmp_path, preset=preset, raises=AcpEmptyTurnError, **_CLAUDE_TURN, **failed)

    assert (got.calls, got.input_tokens, got.output_tokens) == (1, 1200, 34)


@pytest.mark.parametrize("amount", [float("inf"), float("nan"), -0.5, True, "0.5"])
def test_a_reported_cost_that_is_no_finite_amount_is_unknown_and_keeps_the_baseline(amount: Any) -> None:
    """A baseline of ``inf`` or ``nan`` would leave every later turn of the session unpriced."""
    from raven.acp_client.acp_agent import _turn_cost

    assert _turn_cost({"cost": {"amount": amount, "currency": "USD"}}, 0.25) == (None, 0.25)


async def test_a_sessions_cumulative_cost_is_booked_once(tmp_path: Path) -> None:
    """``usage_update.cost`` is the session's cumulative cost, so each turn books
    what it added: two turns reporting 0.01 then 0.02 cost 0.02, not 0.03."""
    got = await _booked(tmp_path, 2, ACP_STUB_COST_PER_PROMPT="0.01", **_CLAUDE_TURN)

    assert got.calls == 2
    assert got.cost_usd == pytest.approx(0.02)


async def test_a_resumed_session_whose_earlier_spend_is_unknown_books_no_cost(tmp_path: Path) -> None:
    """A session this process did not open (a restart, then a resume) reports a
    total that includes turns booked before; its counts are booked, its cost is
    left unknown rather than charged again."""
    got = await _booked(tmp_path, bound=True, ACP_STUB_COST_PER_PROMPT="0.5", **_CLAUDE_TURN)

    assert (got.calls, got.input_tokens) == (1, 1200)
    assert got.cost_usd is None and got.cost_missing_calls == 1


async def test_a_session_nobody_can_resume_leaves_no_spend_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cumulative cost is kept to measure a resumed session's next turn by.
    A stateless agent's sessions are never resumed, and keeping one entry per
    dispatch would grow for as long as the process lives.

    Stateless is a measured record here, not the absence of one: a live session
    now mints its capabilities from the same handshake a probe reads, so an
    unmeasured agent that advertises ``loadSession`` is stateful from its first
    dispatch on.
    """
    path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: path)
    cfg = stub_config("a")
    cfg.env.update({**_CLAUDE_TURN, "ACP_STUB_COST_PER_PROMPT": "0.01"})
    SnapshotStore(path=path).record(_snapshot("a", cfg, can_resume=False))
    backend = build_third_party_backend(cfg)

    await backend.run("ping", task_id="t1", workspace=tmp_path, session_key="cli:root", executor=None)

    assert backend.is_stateful is False
    assert backend._session_spend == {}


async def test_two_workspaces_holding_the_same_session_id_keep_separate_spend_baselines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent numbers its sessions per process, so `s1` in one workspace is not
    the `s1` another workspace reported: sharing one baseline books a delta
    against the wrong total."""
    from raven.acp_client import acp_agent

    monkeypatch.setattr(AcpAgentBackend, "is_stateful", property(lambda self: True))
    booked: list[float | None] = []

    async def _note(usage: Any, *, model: str, session_key: str | None, task_id: str, counts_known: bool) -> None:
        booked.append(usage["cost_usd"])

    monkeypatch.setattr(acp_agent.activity, "note_ledger_usage", _note)
    backend = AcpAgentBackend(name="a", command="stub")

    class _Collector:
        usage = {"cost": {"amount": 1.0, "currency": "USD"}}

        def turn_counts(self, answered: Any) -> dict[str, int]:
            return {"inputTokens": 10, "outputTokens": 2}

    class _Client:
        def __init__(self, *identity: str) -> None:
            self.session_identity = identity

    async def book(client: Any, *, resumed: bool) -> None:
        await backend._book_usage(
            _Collector(),
            {},
            client=client,
            initialize={},
            session_id="s1",
            resumed=resumed,
            session_key="cli:root",
            task_id="t",
        )

    workspace_a = _Client("a", "b", "/ws/a", "loop")
    workspace_b = _Client("a", "b", "/ws/b", "loop")
    try:
        await book(workspace_a, resumed=False)
        await book(workspace_b, resumed=True)
    finally:
        for identity in (workspace_a.session_identity, workspace_b.session_identity):
            acp_agent._SESSION_STATE.pop(identity, None)

    assert booked == [1.0, None], "the second workspace reused the first workspace's cost baseline"


async def test_a_raven_agent_is_not_booked_twice(tmp_path: Path) -> None:
    """A raven agent books its own calls under the delegating conversation (the
    prompt's ``raven.usage``); booking its turn here as well counts it twice."""
    env = {**_CLAUDE_TURN, "ACP_STUB_AGENT_NAME": "raven", "ACP_STUB_COST_PER_PROMPT": "0.0125"}
    got = await _booked(tmp_path, **env)

    assert got.calls == 0


async def test_dispatch_truncates_to_max_output_chars(tmp_path: Path) -> None:
    backend = build_third_party_backend(stub_config("a", max_output_chars=2))
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "po"


async def test_dispatch_streams_the_answer_and_nothing_else(tmp_path: Path) -> None:
    """This transport already receives the agent's work as it happens; streaming
    is forwarding the answer chunks and only those. A thought or a tool call is
    commentary, and the wire has no instance-tagged event to carry it -- it would
    be rendered into the main agent's transcript.
    """
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    backend = build_third_party_backend(stub_config("a"))
    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert seen == ["pong"]
    assert reply == "pong"


async def test_a_streamed_message_is_capped_like_the_reply(tmp_path: Path) -> None:
    """The reply is truncated to ``max_output_chars``, and so is each message
    the stream carries; an uncapped stream would render text the record never
    stores."""
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    backend = build_third_party_backend(stub_config("a", max_output_chars=2))
    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)

    assert "".join(seen) == reply == "po"


async def test_an_empty_turn_is_a_failure_carrying_the_stderr_tail(tmp_path: Path) -> None:
    """``stopReason`` alone is not trustworthy.

    Measured on a live ``hermes acp``: a provider ``HTTP 401`` still returned
    ``stopReason: "end_turn"`` and reported the real cause only on stderr.
    """
    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError) as excinfo:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert "no content" in str(excinfo.value)
    assert "HTTP 401" in str(excinfo.value)


async def test_an_empty_turn_that_spent_nothing_says_so(tmp_path: Path) -> None:
    """A turn that produced nothing and spent nothing never reached a model.

    Measured on a live ``opencode acp``: its inference endpoint refused the call
    with a 426, the agent swallowed the refusal, and the turn came back empty
    with zero tokens and nothing on stderr -- so the one fact that separated
    "the model refused" from "the agent had nothing to say" was the token
    count, and it was in the answer all along.
    """
    backend = build_third_party_backend(stub_config("a", mode="empty_turn_no_tokens"))
    with pytest.raises(AcpEmptyTurnError) as excinfo:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert "no content" in str(excinfo.value)
    assert "reported 0 tokens" in str(excinfo.value)
    assert excinfo.value.tokens == 0
    # The build that answered the handshake, for a floor to be read against.
    assert excinfo.value.agent_version == "9.9.9"


async def test_a_turn_that_reported_no_usage_is_not_read_as_one_that_spent_nothing(tmp_path: Path) -> None:
    """The absence of a number is not a number.

    The stub's plain ``empty_turn`` reports no usage at all, and an agent that
    does not count its tokens says nothing about what it spent.
    """
    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError) as excinfo:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert "reported 0 tokens" not in str(excinfo.value)
    assert excinfo.value.tokens is None


async def test_an_empty_turn_whose_count_is_no_count_still_ends_as_empty(tmp_path: Path) -> None:
    """A total that is no count leaves the empty turn's error intact.

    ``Infinity`` is valid to the frame parser, and read as a token count it
    used to raise from inside the empty-turn branch, so the turn ended on an
    ``OverflowError`` that named neither the agent nor its stderr.
    """
    backend = build_third_party_backend(stub_config("a", mode="empty_turn_unreadable_tokens"))
    with pytest.raises(AcpEmptyTurnError) as excinfo:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert "no content" in str(excinfo.value)
    assert "reported 0 tokens" not in str(excinfo.value)
    assert excinfo.value.tokens is None


def test_a_reported_total_is_a_count_by_the_rule_the_ledger_reads() -> None:
    """The empty turn's total is read by ``token_count``, like the same answer's ledger counts.

    A flag, a negative, a string, a fraction or a non-finite amount is no
    count: ``false`` or ``"0"`` read as zero would say the model was never
    reached when the agent said nothing of the kind.
    """
    from raven.acp_client.acp_agent import _tokens_reported

    for value in (float("inf"), float("nan"), True, False, -1, "0", 12.7):
        assert _tokens_reported({"usage": {"totalTokens": value}}) is None, value
    assert _tokens_reported({"usage": {"totalTokens": 2034}}) == 2034


def test_a_count_nobody_reported_is_not_read_as_one() -> None:
    """The count comes off the agent's own answer, so an answer without one says nothing.

    A turn that reports no usage, or reports something that is not a count, is
    not read as one that spent nothing -- and a connection whose handshake
    cannot be read has no version to give.
    """
    from types import SimpleNamespace

    from raven.acp_client.acp_agent import _agent_version, _tokens_reported

    assert _tokens_reported(None) is None
    assert _tokens_reported({"usage": "none"}) is None
    assert _tokens_reported({"usage": {"inputTokens": 3}}) is None
    assert _tokens_reported({"usage": {"totalTokens": "many"}}) is None
    assert _tokens_reported({"usage": {"totalTokens": None}}) is None
    assert _tokens_reported({"usage": {"totalTokens": ""}}) is None
    assert _tokens_reported({"usage": {"totalTokens": 0}}) == 0
    assert _tokens_reported({"usage": {"total_tokens": 7}}) == 7
    assert _agent_version(SimpleNamespace(initialize=None)) == ""


def test_a_version_nobody_can_read_is_not_a_reason_to_fail_the_turn() -> None:
    """Never fatal, like the mode and the model beside it.

    A connection whose handshake cannot be read has no version to give, and
    the turn that asked for it still ends the way it would have.
    """

    class _Unreadable:
        @property
        def initialize(self) -> object:
            raise RuntimeError("no handshake here")

    from raven.acp_client.acp_agent import _agent_version

    assert _agent_version(_Unreadable()) == ""


def test_a_version_survives_a_handshake_field_it_cannot_read() -> None:
    """``protocolVersion`` is not part of reading the agent's own version.

    An agent that spells it ``"1.0"`` makes the shared handshake parser raise on
    ``int()``, so reading the version through that parser returned nothing at
    all -- while ``agentInfo.version`` was there the whole time.
    """
    from raven.acp_client.acp_agent import _agent_version

    connection = SimpleNamespace(initialize={"protocolVersion": "1.0", "agentInfo": {"version": "1.14.31"}})
    assert _agent_version(connection) == "1.14.31"


def test_the_handshake_version_reaches_the_floor_note_end_to_end() -> None:
    """Handshake -> ``AcpEmptyTurnError.agent_version`` -> the probe's floor note, in one test.

    The ACP test pinned the stub's own version and the probe test hand-attached
    one, so a break in the middle stage -- reading the version off the handshake
    -- was covered by neither and would have shown up only on a user's machine.
    """
    from raven.acp_client.acp_agent import _agent_version
    from raven.agent.subagent import probe as probe_mod

    connection = SimpleNamespace(
        initialize={"protocolVersion": "1.0", "agentInfo": {"name": "OpenCode", "version": "1.14.31"}}
    )
    empty = AcpEmptyTurnError(
        "acp agent 'OpenCode' ended its turn with no content (stopReason='end_turn'); stderr tail: <empty>",
        agent_version=_agent_version(connection),
    )
    code = SimpleNamespace(name="OpenCode", preset="opencode", kind="acp", command="opencode acp")
    text, _ = probe_mod._ping_refusal(code, empty)
    assert "1.14.31" in text
    assert "1.18.0" in text
    assert "opencode upgrade" in text


async def test_an_empty_turn_names_a_request_raven_could_not_answer(tmp_path: Path) -> None:
    """The one cause the stderr tail cannot carry.

    ``fs/read_text_file`` is declared unsupported in ``CLIENT_CAPABILITIES``, so
    an agent that asks for it anyway is answered "method not found". An adapter
    that is refused ends the turn with no content and says nothing on stderr, so
    without this the error reads as an unexplained empty turn.

    Permission requests used to be refused this way too and are now answered
    (``raven/acp_client/permissions.py``); this covers what raven still refuses.
    """
    backend = build_third_party_backend(stub_config("a", mode="asks"))
    for task_id in ("t1", "t2"):
        with pytest.raises(AcpEmptyTurnError) as excinfo:
            await backend.run("ping", task_id=task_id, workspace=tmp_path, executor=None)
        # Every turn, not only the first: the connection is process-wide and an
        # adapter that asks for something unsupported asks again on the next
        # tool-using turn, so a record deduped per connection would explain the
        # failure once and then go quiet -- worse on a shared connection, where
        # a DAG node's refusal would consume the one explanation a later spawn
        # needed.
        assert "fs/read_text_file" in str(excinfo.value), task_id


async def test_a_refusal_is_reported_only_to_the_session_that_asked(tmp_path: Path) -> None:
    """A connection is shared, and two turns on it run on different sessions.

    The per-session lock does not serialise them -- it serialises one session --
    so a refusal recorded connection-wide was reported to every turn in flight.
    A turn that was empty for an unrelated reason (the provider 401 this error
    was invented for) would then point the operator at approvals.
    """
    import asyncio

    cfg = stub_config("shared", mode="asks_late")
    backends = [build_third_party_backend(cfg) for _ in range(2)]
    results = await asyncio.gather(
        *(b.run("go", task_id=f"t{i}", workspace=tmp_path, executor=None) for i, b in enumerate(backends)),
        return_exceptions=True,
    )

    named = [r for r in results if "fs/read_text_file" in str(r)]
    assert len(named) == 1, f"only one session asked; {len(named)} turns named a refusal"


async def test_a_permission_request_is_approved_rather_than_refused(tmp_path: Path) -> None:
    """Refusing one cancels the whole turn, part-answered.

    Measured in ``@agentclientprotocol/codex-acp@1.1.14``: ``CodexApprovalHandler``
    turns any error from this request -- the "method not found" raven used to
    send included -- into ``{decision: "cancel"}``. The turn came back with the
    sentence the agent had already streamed and ``stopReason: "cancelled"``,
    which read as a short answer rather than as a failure.

    The stub answers with the ``optionId`` it was given, so this asserts the
    choice and not merely that something was sent: ``allow_always`` outranks
    ``allow_once``, and both outrank the reject the stub lists first.
    """
    backend = build_third_party_backend(stub_config("a", mode="permission"))
    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "chose:always"


async def test_a_turn_that_stopped_early_says_so_in_its_reply(tmp_path: Path) -> None:
    """A partial reply that reads finished is the failure mode being fixed.

    Only ``end_turn`` means the agent said everything it meant to. The reply is
    kept -- it is worth having -- but a reader who cannot see the stop reason
    has no other way to tell it is half an answer.
    """
    backend = build_third_party_backend(stub_config("a", mode="cancelled"))
    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert out.startswith("I will start by")
    assert "stopReason=cancelled" in out
    assert "partial" in out


async def test_two_messages_in_one_turn_are_kept_apart(tmp_path: Path) -> None:
    """Chunks carry no message boundary, and one turn can hold several messages.

    Codex answers a question about a project by saying what it will look at,
    running the commands, and only then answering. Joined chunk-to-chunk those
    are one paragraph whose halves do not follow from each other; the tool calls
    between them are the only mark that the message ended.

    The stub puts a thought inside the first message and a usage update inside
    the second, so "break on a tool call" and "break on any other update" give
    different answers here -- otherwise this passes either way, which is what a
    first version of it did.
    """
    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)
    # The live view carries the break too, or a direct chat renders the two
    # messages as one run-on paragraph.
    assert "".join(seen) == "let me look.\n\nit is a repo."
    # The reply is the last message alone, and whole: the usage update inside it
    # does not end it.
    assert out == "it is a repo."


async def test_the_partial_notice_reaches_a_caller_that_streamed(tmp_path: Path) -> None:
    """The return value is not delivered twice, so a notice riding only on it
    never reaches the screen.

    A direct chat with an acp instance always streams (``streams = True``), and
    ``AgentLoop.run_turn`` skips the closing text once anything streamed. So the
    notice has to go through the same sink the reply did: on it, the record kept
    the warning and the reader who needed it saw a reply that simply stopped.
    """
    backend = build_third_party_backend(stub_config("a", mode="cancelled"))
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)
    streamed = "".join(seen)
    assert "stopReason=cancelled" in streamed, "the notice never reached the stream"
    assert streamed == out, "what streamed and what the record stores must agree"


async def test_the_notice_survives_a_reply_that_used_the_whole_budget(tmp_path: Path) -> None:
    """The cap bounds what the *agent* says; the notice is raven's own line.

    Sharing the reply's `bounded_delta` budget meant a reply that saturated
    `maxOutputChars` swallowed the one line explaining it had been cut off --
    which is precisely the reply that needs it.
    """
    cfg = stub_config("a", mode="cancelled", max_output_chars=4)
    backend = build_third_party_backend(cfg)
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)
    assert "stopReason=cancelled" in "".join(seen), "the reply's budget swallowed the notice"


async def test_the_live_budget_is_spent_per_message_like_the_reply(tmp_path: Path) -> None:
    """The cap guards the reply, and the reply is one message.

    Spent across the whole turn, narration would use up the budget and cut a
    direct chat's report short on screen -- with no notice, because the reply it
    stands for fits and is never capped. The break between messages is raven's
    own, so it spends no message's budget either: the cap here is exactly the
    reply's length, the one size at which a break that counted would cut it.
    """
    cfg = stub_config("a", mode="two_messages", max_output_chars=len("it is a repo."))
    backend = build_third_party_backend(cfg)
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)
    assert out == "it is a repo."
    assert "".join(seen) == "let me look.\n\nit is a repo."


async def test_a_finished_turn_carries_no_notice(tmp_path: Path) -> None:
    """Paired with the case above so the notice cannot be unconditional."""
    backend = build_third_party_backend(stub_config("a"))
    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "pong"


async def test_a_handle_resumes_the_same_session(tmp_path: Path) -> None:
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    await backend.run("one", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    bound = await registry.lookup("s", "a", "work", kind="acp")
    assert bound is not None
    # A cli lookup of the same handle must not find it: a session id is only
    # meaningful to the transport that minted it.
    assert await registry.lookup("s", "a", "work", kind="cli") is None
    await backend.run("two", task_id="t2", workspace=tmp_path, session_key="s", instance="work", executor=None)


async def test_an_interrupted_first_turn_still_binds_its_session(tmp_path: Path) -> None:
    """Ctrl+C on the first turn must not cost the instance its session.

    The deferred commit runs only after a turn that produced a reply, and the
    cancel path re-raises before reaching it -- so an interrupted first turn left
    the handle unbound and the next dispatch opened a fresh session. On screen
    that reads as the sub-agent having forgotten the exchange the user just
    interrupted, which is the one moment they are certain it happened.
    """
    cfg = stub_config("a", mode="cancel_aware")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    first = asyncio.create_task(
        backend.run("write it all", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    )
    await asyncio.sleep(0.8)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    bound = await registry.lookup("s", "a", "work", kind="acp")
    assert bound is not None, "the interrupted first turn left the handle unbound"

    # And the next turn continues THAT session rather than minting another. The
    # commit fires only for a session this backend opened, so an unchanged id is
    # the proof it resumed; a fresh one would have been committed over it.
    second = asyncio.create_task(
        backend.run("carry on", task_id="t2", workspace=tmp_path, session_key="s", instance="work", executor=None)
    )
    await asyncio.sleep(0.8)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    assert await registry.lookup("s", "a", "work", kind="acp") == bound


async def test_an_unsettled_cancel_still_drops_the_binding(tmp_path: Path) -> None:
    """The other half: a cancel the agent ignored leaves the turn running on it,
    so the session must NOT be reused -- prompting it again would collide."""
    from raven.acp_client import client as client_mod

    cfg = stub_config("a", mode="cancel_deaf")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "earlier-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    monkeyed = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.3
    try:
        task = asyncio.create_task(
            backend.run("hang on", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
        )
        await asyncio.sleep(0.8)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        client_mod._CANCEL_SETTLE_S = monkeyed

    assert await registry.lookup("s", "a", "work", kind="acp") is None
    # The instance itself stays on the strip; only the stale id went.
    assert [(r["agent"], r["handle"]) for r in registry.list_instances("s")] == [("a", "work")]


async def _wait_for_pid(path: Path, timeout: float = 5.0) -> int:
    """The pid the stub wrote once its first turn started background work."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return int(text)
        await asyncio.sleep(0.05)
    raise AssertionError(f"the stub never started its background work ({path})")


async def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def _cancel_acp_turn_with_background_work(
    backend: AcpAgentBackend, workspace: Path, pid_file: Path, *, interrupt_delegation: bool
) -> int:
    from raven.agent.subagent import activity
    from raven.agent.subagent.dag_control_tools import CancelSubagentTool
    from raven.agent.subagent.live_control import LiveDelegation, controlling

    def interrupt() -> None:
        turn.cancel()

    with activity.collecting(instance=("s", "a", "work")) as run:
        with contextlib.ExitStack() as stack:
            if interrupt_delegation:
                stack.enter_context(controlling(run, LiveDelegation("t1", "a", "work", interrupt)))
            turn = asyncio.create_task(
                backend.run(
                    "work on", task_id="t1", workspace=workspace, session_key="s", instance="work", executor=None
                )
            )
            try:
                pid = await _wait_for_pid(pid_file, timeout=15)
                assert pid_alive(pid)
                if interrupt_delegation:
                    tool = CancelSubagentTool(SimpleNamespace())
                    tool.set_context("web", "s", "s")
                    receipt = await tool.execute(agent="a", instance="work", call_id="t1")
                    assert isinstance(receipt, str) and receipt.startswith("interrupt_requested:")
                else:
                    turn.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await turn
                return pid
            finally:
                if not turn.done():
                    turn.cancel()
                    await asyncio.gather(turn, return_exceptions=True)


@pytest.mark.parametrize(
    ("interrupt_delegation", "advertises_close", "should_close"),
    [(True, True, True), (False, True, False), (True, False, False)],
    ids=["delegation-interrupt", "turn-cancel", "no-close-capability"],
)
async def test_acp_interrupt_closes_only_an_explicitly_interrupted_delegation(
    tmp_path: Path, interrupt_delegation: bool, advertises_close: bool, should_close: bool
) -> None:
    pid_file = tmp_path / "job.pid"
    env = {"ACP_STUB_JOB_PID_FILE": str(pid_file)}
    if not advertises_close:
        env["ACP_STUB_NO_CLOSE"] = "1"
    cfg = stub_config("a", mode="cancel_close", env=env)
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=InstanceRegistry(path=tmp_path / "instances.json"),
    )
    pid = await _cancel_acp_turn_with_background_work(
        backend, tmp_path, pid_file, interrupt_delegation=interrupt_delegation
    )
    stderr = "".join(connection.client.stderr_tail() for connection in get_pool().live("a"))
    assert ("stub: session/close stub-session-1" in stderr) == should_close
    if should_close:
        assert await _wait_gone(pid)
    else:
        assert pid_alive(pid)


@pytest.mark.parametrize("close_case", ["acknowledged", "lost", "refused", "unsettled-cancel"])
async def test_acp_interrupt_rechecks_the_same_session_after_a_close_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, close_case: str
) -> None:
    from raven.acp_client import acp_agent as backend_mod
    from raven.acp_client import client as client_mod

    pid_file = tmp_path / "job.pid"
    env = {"ACP_STUB_JOB_PID_FILE": str(pid_file), "ACP_STUB_CLOSE_REPLY": close_case}
    if close_case == "unsettled-cancel":
        env["ACP_STUB_NO_CANCEL_REPLY"] = "1"
        monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.3)
    if close_case == "lost":
        monkeypatch.setattr(backend_mod, "_SESSION_CLOSE_S", 0.3)
    cfg = stub_config("a", mode="cancel_close_resume", env=env)
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True),
        registry=registry,
    )

    pid = await _cancel_acp_turn_with_background_work(backend, tmp_path, pid_file, interrupt_delegation=True)
    if close_case == "refused":
        assert pid_alive(pid)
    else:
        assert await _wait_gone(pid)
    (connection,) = get_pool().live("a")
    if close_case == "refused":
        assert "stub-session-1" not in connection.router.seen
    assert await registry.lookup("s", "a", "work", kind="acp") == "stub-session-1"
    out = await backend.run("again", task_id="t2", workspace=tmp_path, session_key="s", instance="work", executor=None)
    assert out == "pong"
    assert "stub-session-1" in connection.router.seen
    if close_case != "refused":
        assert "stub: session/resume stub-session-1" in connection.client.stderr_tail()
    assert await registry.lookup("s", "a", "work", kind="acp") == "stub-session-1"


@pytest.fixture
def acp_interrupt_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[SubagentManager, Path]:
    pid_file = tmp_path / "job.pid"
    cfg = stub_config("a", mode="cancel_close_resume", env={"ACP_STUB_JOB_PID_FILE": str(pid_file)})
    snapshot_path = tmp_path / "caps.json"
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: snapshot_path)
    monkeypatch.setattr("raven.agent.subagent.instances._registry", InstanceRegistry(path=tmp_path / "instances.json"))
    SnapshotStore(path=snapshot_path).record(_snapshot("a", cfg, can_resume=True))
    manager = SubagentManager(provider=_StubProvider(), workspace=tmp_path, agents=[cfg])
    return manager, pid_file


@pytest.mark.parametrize("route", ["spawn-id", "spawn-instance", "spawn-session", "direct-instance"])
async def test_acp_interrupt_from_rpc_stops_session_work(
    acp_interrupt_manager: tuple[SubagentManager, Path], route: str
) -> None:
    from raven.rpc.methods.delegation import subagent_cancel_instance, subagent_cancel_session, subagent_interrupt

    manager, pid_file = acp_interrupt_manager
    session_key = "web:s1"

    def loop_factory():
        return SimpleNamespace(subagents=manager)

    direct = None
    if route == "direct-instance":
        direct = asyncio.create_task(manager.chat(session_key=session_key, agent="a", handle="work", text="work on"))
    else:
        receipt = await manager.spawn("work on", session_key=session_key, agent="a", instance="work")
        call_id = receipt.split("(id: ", 1)[1].split(")", 1)[0]
    try:
        pid = await _wait_for_pid(pid_file, timeout=15)
        assert pid_alive(pid)
        if route == "spawn-id":
            result = await subagent_interrupt({"subagent_id": call_id}, agent_loop_factory=loop_factory)
            assert result["found"]
        elif route == "spawn-session":
            result = await subagent_cancel_session({"session_key": session_key}, agent_loop_factory=loop_factory)
            assert result["cancelled"] == 1
        else:
            result = await subagent_cancel_instance(
                {"session_key": session_key, "agent": "a", "handle": "work"}, agent_loop_factory=loop_factory
            )
            assert result["found"]
        (connection,) = get_pool().live("a")
        assert "stub: session/close stub-session-1" in connection.client.stderr_tail()
        assert await _wait_gone(pid)
        reply, _ = await manager.chat(session_key=session_key, agent="a", handle="work", text="continue")
        assert reply.endswith("pong")
        assert "stub: session/resume stub-session-1" in connection.client.stderr_tail()
    finally:
        if direct is not None:
            direct.cancel()
            await asyncio.gather(direct, return_exceptions=True)
        await manager.cancel_all()


@pytest.mark.parametrize("route", ["web-rpc", "session-rpc", "graph-tool", "task-cancel"])
async def test_acp_interrupt_of_a_graph_reaches_its_running_node(
    acp_interrupt_manager: tuple[SubagentManager, Path], tmp_path: Path, route: str
) -> None:
    from raven.agent.subagent.dag_tool import SubAgentDagTool
    from raven.rpc.methods.delegation import subagent_cancel_session, subagent_interrupt

    manager, pid_file = acp_interrupt_manager
    session_key = "web:s1"

    def loop_factory():
        return SimpleNamespace(subagents=manager)

    async def announce(*args, **kwargs):
        pass

    tool = SubAgentDagTool(
        workspace=tmp_path,
        registry=manager.registry,
        announce=announce,
        gate=manager.dispatch_gate,
        adopt=manager.adopt_background_run,
    )
    tool.set_context("web", "default", session_key)
    receipt = await tool.execute(
        task_summary="run the graph under test",
        nodes=[{"id": "a", "subagent": "a", "node_summary": "node a", "prompt_template": "work on"}],
    )
    run_id = str(receipt.model_text).split()[2]
    task = tool._runs[run_id]
    try:
        pid = await _wait_for_pid(pid_file, timeout=15)
        assert pid_alive(pid)
        if route == "web-rpc":
            assert (await subagent_interrupt({"subagent_id": run_id}, agent_loop_factory=loop_factory))["found"]
        elif route == "session-rpc":
            assert (await subagent_cancel_session({"session_key": session_key}, agent_loop_factory=loop_factory))[
                "cancelled"
            ] == 1
        elif route == "graph-tool":
            assert tool.request_cancel(run_id)
            await asyncio.wait_for(task, timeout=15)
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        (connection,) = get_pool().live("a")
        closed = "stub: session/close stub-session-1" in connection.client.stderr_tail()
        assert closed == (route != "task-cancel")
        if closed:
            assert await _wait_gone(pid)
        else:
            assert pid_alive(pid)
    finally:
        await manager.cancel_all()


async def test_acp_interrupt_leaves_another_session_on_the_same_connection_running(
    acp_interrupt_manager: tuple[SubagentManager, Path],
) -> None:
    manager, pid_file = acp_interrupt_manager
    target = asyncio.create_task(manager.chat(session_key="web:s1", agent="a", handle="work", text="work on"))
    other = None
    try:
        target_pid = await _wait_for_pid(pid_file, timeout=15)
        pid_file.unlink()
        other = asyncio.create_task(manager.chat(session_key="web:s2", agent="a", handle="other", text="work on"))
        other_pid = await _wait_for_pid(pid_file, timeout=15)
        assert target_pid != other_pid
        assert pid_alive(target_pid) and pid_alive(other_pid)
        assert await manager.cancel_by_instance("web:s1", "a", "work")
        assert target.cancelled() and not other.done()
        (connection,) = get_pool().live("a")
        assert "stub: session/close stub-session-1" in connection.client.stderr_tail()
        assert await _wait_gone(target_pid)
        assert pid_alive(other_pid)
    finally:
        tasks = [target] if other is None else [target, other]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_acp_interrupt_finishes_after_the_stop_request_is_retried(
    acp_interrupt_manager: tuple[SubagentManager, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, pid_file = acp_interrupt_manager
    closing = asyncio.Event()
    release = asyncio.Event()
    close_session = AcpAgentBackend._close_stopped_session

    async def pause_close(self, *args, **kwargs):
        closing.set()
        await release.wait()
        return await close_session(self, *args, **kwargs)

    monkeypatch.setattr(AcpAgentBackend, "_close_stopped_session", pause_close)
    turn = asyncio.create_task(manager.chat(session_key="web:s1", agent="a", handle="work", text="work on"))
    try:
        pid = await _wait_for_pid(pid_file, timeout=15)
        first = asyncio.create_task(manager.cancel_by_instance("web:s1", "a", "work"))
        await asyncio.wait_for(closing.wait(), timeout=5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        retry = asyncio.create_task(manager.cancel_by_instance("web:s1", "a", "work"))
        await asyncio.sleep(0)
        assert not turn.done()
        release.set()
        assert await retry
        assert turn.cancelled()
        (connection,) = get_pool().live("a")
        assert connection.client.stderr_tail().count("stub: session/close stub-session-1") == 1
        assert await _wait_gone(pid)
    finally:
        release.set()
        await manager.cancel_all()
        await asyncio.gather(turn, return_exceptions=True)


async def test_a_pruned_session_falls_back_to_a_fresh_one(tmp_path: Path) -> None:
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "pruned-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    assert await backend.run("go", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    rebound = await registry.lookup("s", "a", "work", kind="acp")
    assert rebound is not None and rebound != "pruned-session"


async def test_a_pruned_session_takes_its_record_with_it(tmp_path: Path) -> None:
    """The binding is dropped when the agent no longer holds the session, and
    nothing can route into that id again, so its record goes too."""
    cfg = stub_config("pruned")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "pruned", "work", "pruned-session", kind="acp")
    backend = AcpAgentBackend(
        name="pruned",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("pruned", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    connection = await get_pool().acquire(
        name="pruned", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    _session_state(connection.client, "pruned-session").model_pushed = "stub:model-b"

    await backend.run("go", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)

    assert "pruned-session" not in (_records_of(connection.client) or {})


async def test_a_pruned_session_says_its_reply_starts_over(tmp_path: Path) -> None:
    """The fresh session is a working outcome, and it is not the one asked for.

    The caller reused the handle to continue a conversation; the agent no
    longer has it, so the reply comes from a session with none of that context
    -- "apply the fix you proposed" answered from an empty history. Logged and
    nothing else, the caller read it as the follow-up it asked for.
    """
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "pruned-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = await backend.run(
        "now apply it",
        task_id="t1",
        workspace=tmp_path,
        session_key="s",
        instance="work",
        executor=None,
        on_delta=on_delta,
    )

    note = (
        "\n\n[raven] Instance 'work' could not pick up its earlier conversation (Session not found), "
        "so this reply comes from a fresh session that has none of it."
    )
    assert reply.endswith(note)
    assert seen[-1] == note, "a caller that streamed reads it too"


async def test_the_note_waits_for_a_reply_when_the_fresh_sessions_turn_fails(tmp_path: Path) -> None:
    """The binding is dropped when the load is refused, so the next dispatch on the
    handle opens yet another fresh session with no refusal of its own to report.
    A note handed out only by the turn that hit the refusal is lost whenever that
    turn fails -- and a caller retries precisely to continue the conversation."""
    from raven.acp_client.acp_agent import AcpEmptyTurnError

    cfg = stub_config("a")
    cfg.env["ACP_STUB_EMPTY_PROMPTS"] = "1"
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "pruned-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    with pytest.raises(AcpEmptyTurnError):
        await backend.run(
            "now apply it", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None
        )
    reply = await backend.run(
        "now apply it", task_id="t2", workspace=tmp_path, session_key="s", instance="work", executor=None
    )

    assert "could not pick up its earlier conversation (Session not found)" in reply
    again = await backend.run(
        "and the tests", task_id="t3", workspace=tmp_path, session_key="s", instance="work", executor=None
    )
    assert "[raven]" not in again, "said once, to the first reply"


async def test_a_resumed_session_carries_no_such_note(tmp_path: Path) -> None:
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "live-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    reply = await backend.run(
        "go on", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None
    )

    assert "[raven]" not in reply


async def test_load_fallback_reuses_the_same_mcp_grant(tmp_path: Path) -> None:
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "pruned-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    class _Client:
        async def request(self, method: str, params: dict[str, Any], *, timeout: float):
            calls.append((method, params))
            if method == "session/load":
                raise AcpRemoteError(method, -32000, "session not found")
            return {"sessionId": "fresh-session"}

    mcp_servers = [{"name": "docs", "type": "http", "url": "https://mcp.example.test", "headers": []}]
    session_id, resumed = await backend._open_session(
        _Client(), cwd=str(tmp_path), skey="s", handle="work", budget=5, mcp_servers=mcp_servers
    )

    assert (session_id, resumed) == ("fresh-session", False)
    assert [method for method, _params in calls] == ["session/load", "session/new"]
    assert [params["mcpServers"] for _method, params in calls] == [mcp_servers, mcp_servers]


async def _open_after_load_refusal(
    tmp_path: Path, refusal: AcpRemoteError, *, mode: str | None = None
) -> tuple[tuple[str, bool], list[str], str | None]:
    """Open a bound instance whose ``session/load`` the agent refuses with ``refusal``."""
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "held-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    methods: list[str] = []

    class _Client:
        async def request(self, method: str, params: dict[str, Any], *, timeout: float):
            methods.append(method)
            if method == "session/load":
                raise refusal
            return {"sessionId": "fresh-session"} if method == "session/new" else {}

    opened = await backend._open_session(
        _Client(), cwd=str(tmp_path), skey="s", handle="work", budget=5, mcp_servers=[], mode=mode
    )
    return opened, methods, await registry.lookup("s", "a", "work", kind="acp")


async def test_a_session_the_agent_still_holds_is_continued_not_replaced(tmp_path: Path) -> None:
    """GitHub Copilot answers ``session/load`` for a session its process already holds
    with ``-32602 Session <id> is already loaded``. That session is live and keeps its
    context, so treating it as pruned dropped the conversation the caller asked to
    continue and told the parent model it could continue it. The mode the caller asked
    for is still put on it, since the resume path does that on every route."""
    refusal = AcpRemoteError("session/load", -32602, "Session held-session is already loaded")

    opened, methods, bound = await _open_after_load_refusal(tmp_path, refusal, mode="deep")

    assert opened == ("held-session", True)
    assert methods == ["session/load", "session/set_mode"]
    assert bound == "held-session"


@pytest.mark.parametrize(
    "refusal",
    [
        AcpRemoteError("session/load", -32602, "Session held-session not found"),
        AcpRemoteError("session/load", -32001, "Session held-session is already loaded"),
        AcpRemoteError("session/load", -32000, "session not found"),
    ],
)
async def test_any_other_refusal_of_a_load_still_starts_a_fresh_session(
    tmp_path: Path, refusal: AcpRemoteError
) -> None:
    """Only the one refusal that says the process holds the session is read that way;
    a pruned id, the right words under another code, and the right code under other
    words all keep the old recovery."""
    opened, methods, bound = await _open_after_load_refusal(tmp_path, refusal)

    assert opened == ("fresh-session", False)
    assert methods == ["session/load", "session/new"]
    assert bound is None


async def _open_resume_only(
    tmp_path: Path,
    *,
    refusal: AcpRemoteError | None = None,
    served_here: bool = False,
    mcp_servers: list[dict[str, Any]] | None = None,
) -> tuple[tuple[str, bool], list[tuple[str, dict[str, Any]]], str | None]:
    """Open a bound instance of an agent that declares ``resume`` and no ``loadSession``.

    ``served_here`` is a connection that already routed the session -- the
    second turn on one pooled process -- and ``refusal`` what the agent answers
    ``session/resume`` with, if it refuses.
    """
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "held-session", kind="acp")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=False),
        registry=registry,
    )
    router = _SessionRouter("a")
    if served_here:
        router.reserve("held-session")
    calls: list[tuple[str, dict[str, Any]]] = []

    class _Client:
        async def request(self, method: str, params: dict[str, Any], *, timeout: float):
            calls.append((method, params))
            if method == "session/resume" and refusal is not None:
                raise refusal
            return {"sessionId": "fresh-session"} if method == "session/new" else {}

    opened = await backend._open_session(
        _Client(), cwd=str(tmp_path), skey="s", handle="work", budget=5, mcp_servers=mcp_servers or [], router=router
    )
    return opened, calls, await registry.lookup("s", "a", "work", kind="acp")


async def test_a_resume_only_agent_reopens_a_bound_session_with_session_resume(tmp_path: Path) -> None:
    """The call the agent declared, with the fields the schema requires on it.

    DeepSeek Harness 0.2.2-rc.1 declares ``resume`` and answers ``session/load``
    with method-not-found, so the load the other agents get would fail every
    reopen and start every turn over. ``mcpServers`` rides along as on
    ``session/load``: the resumed session is promptable, and a grant left off
    the reopen is a turn run without its servers."""
    servers = [{"name": "docs", "type": "http", "url": "https://mcp.example.test", "headers": []}]

    opened, calls, bound = await _open_resume_only(tmp_path, mcp_servers=servers)

    assert opened == ("held-session", True)
    assert calls == [("session/resume", {"sessionId": "held-session", "cwd": str(tmp_path), "mcpServers": servers})]
    assert bound == "held-session"


async def test_a_session_this_connection_already_serves_is_not_resumed_again(tmp_path: Path) -> None:
    """Resume reopens a session in a process that does not hold it; the one
    that does refuses it. DeepSeek Harness answers ``-32602 session is already
    active``, and read as a pruned id that refusal dropped the binding and began
    the instance's second turn on one connection with no memory of its first."""
    opened, calls, bound = await _open_resume_only(tmp_path, served_here=True)

    assert opened == ("held-session", True)
    assert calls == []
    assert bound == "held-session"


async def test_a_refused_resume_starts_a_fresh_session_like_a_refused_load(tmp_path: Path) -> None:
    """An id the agent no longer has is the same stale binding a pruned load is,
    and gets the same recovery: a fresh session now, the binding dropped."""
    refusal = AcpRemoteError("session/resume", -32602, "Invalid params: session is not resumable: held-session")

    opened, calls, bound = await _open_resume_only(tmp_path, refusal=refusal)

    assert opened == ("fresh-session", False)
    assert [method for method, _params in calls] == ["session/resume", "session/new"]
    assert bound is None


async def test_a_session_the_process_holds_but_this_connection_did_not_open_is_kept(tmp_path: Path) -> None:
    """An adopted connection fronts a process the previous host started.

    The pick-up seeds the router with the session of the run it adopts and no
    other, so another instance handle's bound session is live in that process
    while this connection never watched it open. DeepSeek Harness refuses to
    resume a session its process holds, and reading that refusal as a pruned id
    dropped a conversation a fresh process resumes without complaint.
    """
    held = AcpRemoteError("session/resume", -32602, "Invalid params: session is already active: held-session")

    opened, calls, bound = await _open_resume_only(tmp_path, refusal=held)

    assert opened == ("held-session", True)
    assert [method for method, _params in calls] == ["session/resume"]
    assert bound == "held-session"


async def test_a_pruned_session_keeps_the_instance_on_the_strip(tmp_path: Path) -> None:
    """A failed resume learned the id is stale, not that the instance is gone.

    The chip strip and ``/instance`` are drawn from these rows, and the
    replacement id is only committed by a turn that *succeeds* -- so deleting
    the row here took the instance off screen for the length of the recovering
    turn, and left it off if that turn then failed.
    """
    cfg = stub_config("a")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "pruned-session", kind="acp")

    assert await registry.unbind("s", "a", "work") is True
    listed = registry.list_instances("s")
    assert [(r["agent"], r["handle"]) for r in listed] == [("a", "work")]
    assert await registry.lookup("s", "a", "work", kind="acp") is None
    # Idempotent: a second failed resume of an already-unbound handle has
    # nothing left to drop and must not report that it did.
    assert await registry.unbind("s", "a", "work") is False

    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    await backend.run("go", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    assert len(registry.list_instances("s")) == 1


async def test_a_stateless_agent_binds_no_handle(tmp_path: Path) -> None:
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    cfg = stub_config("a")
    backend = AcpAgentBackend(name="a", command=cfg.command, env=dict(cfg.env), snapshot=None, registry=registry)
    await backend.run("go", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    assert await registry.lookup("s", "a", "work", kind="acp") is None


# ---- the pool --------------------------------------------------------------


async def test_two_backends_of_one_agent_share_a_connection(tmp_path: Path) -> None:
    """Why the pool is module state.

    ``SubagentManager`` and ``SubAgentDagTool`` each build their own backend from
    the same config, so a per-backend pool would run two server processes for one
    agent and neither would know about the other.
    """
    cfg = stub_config("shared")
    first, second = build_third_party_backend(cfg), build_third_party_backend(cfg)
    await first.run("a", task_id="t1", workspace=tmp_path, executor=None)
    await second.run("b", task_id="t2", workspace=tmp_path, executor=None)
    assert get_pool().live_agents() == ["shared"]


async def test_concurrent_dispatches_do_not_launch_two_servers(tmp_path: Path) -> None:
    cfg = stub_config("shared")
    backends = [build_third_party_backend(cfg) for _ in range(4)]
    replies = await asyncio.gather(
        *(b.run("go", task_id=f"t{i}", workspace=tmp_path, executor=None) for i, b in enumerate(backends))
    )
    assert replies == ["pong"] * 4
    assert get_pool().live_agents() == ["shared"]


async def test_two_tasks_on_one_handle_take_turns(tmp_path: Path) -> None:
    """Concurrent prompts on one session are serialised, not interleaved.

    ACP notifications name a session but not a request, so two turns in flight on
    one session produce a stream that cannot be split back apart -- one task would
    collect the other's updates and be reported as an empty turn. A stateful agent
    resolves the same ``instance`` handle to the same session id, and ``spawn``
    puts no ordering on that, so this is reachable rather than theoretical.
    """
    cfg = stub_config("shared")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    # Bound up front, and `can_load` so the binding resolves. Without this the
    # three tasks all look up the handle before any of them has committed one,
    # so all three open their own session and the lock this test is named for is
    # never contended -- it passed with the lock deleted.
    await registry.commit("s", "shared", "work", "stub-session-1", kind="acp")
    backends = [
        AcpAgentBackend(
            name="shared",
            command=cfg.command,
            env=dict(cfg.env),
            snapshot=_snapshot("shared", cfg, can_resume=True, can_load=True),
            registry=registry,
        )
        for _ in range(3)
    ]
    replies = await asyncio.gather(
        *(
            b.run("go", task_id=f"t{i}", workspace=tmp_path, session_key="s", instance="work", executor=None)
            for i, b in enumerate(backends)
        )
    )
    assert replies == ["pong"] * 3
    assert await registry.lookup("s", "shared", "work", kind="acp") == "stub-session-1"


async def test_session_load_waits_for_the_previous_prompt(tmp_path: Path, monkeypatch) -> None:
    from raven.acp_client.client import AcpClient
    from raven.acp_client.pool import _Connection

    cfg = stub_config("shared")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "shared", "work", "stub-session-1", kind="acp")
    backend = AcpAgentBackend(
        name="shared",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("shared", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    prompting = asyncio.Event()
    contended = asyncio.Event()
    events = []
    original_lock = _Connection.session_lock
    request = AcpClient.request

    def session_lock(connection, session_id):
        lock = original_lock(connection, session_id)
        if lock.locked():
            contended.set()
        return lock

    async def observe(client, method, *args, **kwargs):
        if method == "session/load":
            events.append("load")
        if method == "session/prompt" and not prompting.is_set():
            prompting.set()
            await contended.wait()
        result = await request(client, method, *args, **kwargs)
        if method == "session/prompt":
            events.append("reply")
        return result

    monkeypatch.setattr(_Connection, "session_lock", session_lock)
    monkeypatch.setattr(AcpClient, "request", observe)

    async def turn(task_id):
        if task_id == "second":
            await prompting.wait()
        return await backend.run(
            "go", task_id=task_id, workspace=tmp_path, session_key="s", instance="work", executor=None
        )

    async with asyncio.timeout(15):
        assert await asyncio.gather(turn("first"), turn("second")) == ["pong", "pong"]
    assert events == ["load", "reply", "load", "reply"]


def _only_connection(name: str):
    held = get_pool().connections(name)
    assert len(held) == 1, f"{name!r} holds {len(held)} connections"
    return held[0]


async def test_a_reconfigured_agent_stops_being_served_by_the_old_process(tmp_path: Path) -> None:
    """The pool used to key on the agent name alone.

    So the command an operator edited was read once and then discarded, and the
    old process kept every later dispatch -- while `Test`, which launches its
    own un-pooled client, handshook the new command and reported it ready.
    """
    old = build_third_party_backend(stub_config("a", mode="ok"))
    assert await old.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"
    old_pid = _only_connection("a").client._proc.pid

    # Same name, different launch config. `empty_turn` is what the new process
    # answers with, so reaching it is observable rather than inferred.
    new = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError):
        await new.run("ping", task_id="t2", workspace=tmp_path, executor=None)
    assert _only_connection("a").client._proc.pid != old_pid


async def test_an_unchanged_agent_keeps_its_process(tmp_path: Path) -> None:
    """The other half: relaunching on every dispatch would defeat the pool."""
    cfg = stub_config("a")
    first = build_third_party_backend(cfg)
    await first.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    pid = _only_connection("a").client._proc.pid

    second = build_third_party_backend(stub_config("a"))
    await second.run("ping", task_id="t2", workspace=tmp_path, executor=None)
    assert _only_connection("a").client._proc.pid == pid


def test_the_launch_key_covers_every_launch_parameter() -> None:
    """A parameter `acquire` launches with but does not key on is discarded.

    Pinned structurally rather than by listing the fields twice: the signature
    is the authority, so a parameter added there fails this until it is either
    keyed on or named as deliberately outside the key.
    """
    import inspect

    from raven.acp_client.pool import LAUNCH_PARAMS, AcpConnectionPool, launch_key

    # `name` is the dict key itself; `on_request` is a callable, and swapping the
    # handler does not make the running process the wrong one. `ready_timeout_s`
    # is how long this caller waits for the handshake, not what was launched: two
    # entries differing only in patience share the connection they both wanted.
    # `launcher` is how a process on a `machine` is started, derived from the
    # launch arguments the key already covers. `cwd_pinned` does not alter what
    # the process is launched with -- `cwd` is already in `LAUNCH_PARAMS` -- it
    # only tells the pool whether `cwd` belongs to the operator config half
    # (`config_key`) that evicts sibling slots on change.
    outside = {"self", "name", "on_request", "ready_timeout_s", "launcher", "cwd_pinned"}
    params = {p for p in inspect.signature(AcpConnectionPool.acquire).parameters} - outside
    assert params == set(LAUNCH_PARAMS)

    base = {"command": "agent acp", "cwd": "/w", "env": {"A": "1"}}
    for field, other in (
        ("command", "agent acp --url x"),
        ("cwd", "/other"),
        ("env", {"A": "2"}),
        ("machine", "box"),
        ("launch_command", "agent acp --selected-model m"),
        ("launch_env", {"MODEL_KEY": "synthetic"}),
    ):
        assert launch_key(**base) != launch_key(**{**base, field: other}), field
    assert launch_key(**base) == launch_key(**base)
    # An absent env and an empty one are the same launch, and so is a machine that is this computer.
    assert launch_key(command="a", cwd=None, env=None) == launch_key(command="a", cwd=None, env={})
    assert launch_key(command="a", cwd=None, env=None) == launch_key(command="a", cwd=None, env=None, machine=None)


async def test_two_bindings_of_one_agent_hold_their_own_connections(tmp_path: Path) -> None:
    """The parent binding reaches the worker as launch environment, so two
    bindings are two processes. They used to share the name's one slot: the
    second binding's dispatch read as a config change and closed the first
    binding's connection -- under whatever turn was running on it.
    """
    backend = build_third_party_backend(stub_config("a"))
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, model="m-one") == "pong"
    first = _only_connection("a")
    pid_one = first.client._proc.pid

    assert await backend.run("ping", task_id="t2", workspace=tmp_path, executor=None, model="m-two") == "pong"
    held = get_pool().connections("a")
    assert len(held) == 2 and all(c.alive for c in held)
    assert first.alive and first.client._proc.pid == pid_one
    assert get_pool().live_agents() == ["a"]

    # Back on the first binding: its process is reused, not relaunched.
    assert await backend.run("ping", task_id="t3", workspace=tmp_path, executor=None, model="m-one") == "pong"
    assert len(get_pool().connections("a")) == 2
    assert first.alive and first.client._proc.pid == pid_one


async def test_a_config_change_still_retires_every_binding(tmp_path: Path) -> None:
    """The other half of keeping bindings apart: an operator's edit is still a
    relaunch, and it reaches every binding's connection, not just the one that
    happened to dispatch next.
    """
    backend = build_third_party_backend(stub_config("a"))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, model="m-one")
    await backend.run("ping", task_id="t2", workspace=tmp_path, executor=None, model="m-two")
    old = get_pool().connections("a")
    assert len(old) == 2

    edited = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError):
        await edited.run("ping", task_id="t3", workspace=tmp_path, executor=None, model="m-one")
    assert all(not c.alive for c in old)
    assert len(get_pool().connections("a")) == 1


async def test_a_dead_connection_is_replaced(tmp_path: Path) -> None:
    cfg = stub_config("shared")
    backend = build_third_party_backend(cfg)
    await backend.run("a", task_id="t1", workspace=tmp_path, executor=None)
    connection = await get_pool().acquire(name="shared", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env))
    await connection.client.close()
    assert get_pool().live_agents() == []
    assert await backend.run("b", task_id="t2", workspace=tmp_path, executor=None) == "pong"


# ---- observability ---------------------------------------------------------


@pytest.fixture
def trace_dir(tmp_path, monkeypatch):
    from raven.tracing import spans as _spans

    monkeypatch.setenv("RAVEN_TRACING", "1")
    monkeypatch.setenv("RAVEN_TRACING_DIR", str(tmp_path / "traces"))
    _spans._store = None  # force the store to re-init against the temp dir
    yield tmp_path / "traces"
    _spans._store = None


def _spans_written(trace_dir: Path) -> list[dict]:
    """The spans on record as the trajectory reads them: a span written more than once
    -- a run on record while it runs, a step written running and then settled -- is
    its last record (``merge_snapshots``)."""
    from raven.trajectory.entries import merge_snapshots

    log = trace_dir / "logs" / "audit-spans.log"
    if not log.exists():
        return []
    return merge_snapshots(json.loads(line) for line in log.read_text().splitlines() if line.strip())


async def test_dispatch_records_its_own_span_under_the_calling_span(trace_dir, tmp_path: Path) -> None:
    """Process data lands on the backend's own span, nested under the caller's.

    Opened inside the backend on purpose: `trace` nests on a contextvar, so this
    is what lets `spawn` and `run_subagent_dag` stay untouched and still get the
    external agent's work recorded -- and a DAG node has no span of its own at
    all, so this is the only observability it has.
    """
    from raven.tracing import trace

    backend = build_third_party_backend(stub_config("a"))
    with trace.span("tool.call", {"tool.name": "run_subagent_dag"}) as caller:
        caller_id = caller.span_id
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    external = [s for s in _spans_written(trace_dir) if s.get("name") == "subagent.external"]
    assert len(external) == 1
    span = external[0]
    assert span["parentSpanId"] == caller_id
    attrs = span["attributes"]
    assert attrs["subagent.external.agent"] == "a"
    assert attrs["subagent.external.transport"] == "acp"
    assert attrs["subagent.external.stop_reason"] == "end_turn"
    assert attrs["subagent.external.tool_calls"] == ["read src/a.py"]
    assert attrs["subagent.external.usage"] == {"size": 1000, "used": 42}
    assert attrs["subagent.external.update_counts"]["agent_message_chunk"] == 1
    # Every update kind seen becomes an event, so a timeline is readable without
    # opening the artifact.
    assert {e["name"] for e in span["events"]} >= {"acp.tool_call", "acp.usage_update"}


async def test_the_run_writes_what_its_agent_said_and_ran_as_steps_inside_it(
    trace_dir, tmp_path: Path, monkeypatch
) -> None:
    """The live lane writes the run's own steps under its span, and inside it.

    The run's clock starts before the span opens -- the MCP grant is resolved
    first -- so a first step anchored on that clock would begin before the run
    it belongs to. A slow grant makes the gap big enough to see.
    """
    from datetime import datetime

    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    resolve = backend.resolve_mcp_grant_async

    async def slow_grant(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.2)
        return await resolve(*args, **kwargs)

    monkeypatch.setattr(backend, "resolve_mcp_grant_async", slow_grant)
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    written = _spans_written(trace_dir)
    run = next(s for s in written if s.get("name") == "subagent.external")
    steps = [s for s in written if s.get("parentSpanId") == run["spanId"]]
    assert [s["name"] for s in steps] == ["llm.call"] * 4 + ["tool.call", "llm.call"]
    assert run["attributes"]["subagent.external.steps"] == len(steps)
    said = [
        s["attributes"].get("llm.input_preview") or s["attributes"].get("llm.output_preview")
        for s in steps
        if s["name"] == "llm.call"
    ]
    assert said == ["ping", "let me ", "planning", "look.", "it is a repo."]
    assert "tool.output.artifact_path" in steps[4]["attributes"]
    opened, closed = (datetime.fromisoformat(run[key]) for key in ("startTime", "endTime"))
    for step in steps:
        start, end = (datetime.fromisoformat(step[key]) for key in ("startTime", "endTime"))
        assert opened <= start <= end <= closed, (step["name"], step["startTime"], run["startTime"])


def _steps_of_the_run(trace_dir: Path) -> tuple[dict, list[dict]]:
    written = _spans_written(trace_dir)
    run = next(s for s in written if s.get("name") == "subagent.external")
    return run, [s for s in written if s.get("parentSpanId") == run["spanId"]]


def _said(steps: list[dict]) -> list[str]:
    return [s["attributes"].get("llm.input_preview") or s["attributes"].get("llm.output_preview") for s in steps]


@pytest.mark.parametrize("mode", ["many_steps", "many_steps_held"], ids=["ends_at_once", "held_past_the_interval"])
async def test_a_long_run_writes_its_steps_without_holding_the_event_loop(
    trace_dir, tmp_path: Path, monkeypatch, mode: str
) -> None:
    """A run's steps reach disk as it goes and when it ends, up to 400 of them,
    each a span and its artifacts. Written in one go they held the event loop for
    a quarter of a second (400 steps, measured), and every other conversation on
    the gateway stalled with it; the loop has to turn between batches of them.
    Held open past the live writer's interval, the run's steps are all due when
    its timer fires, which is when a burst would be written whole."""
    from raven.tracing import spans as tracing_spans

    loop = asyncio.get_running_loop()
    ticks = 0

    def tick() -> None:
        nonlocal ticks
        ticks += 1

    at_emit: list[tuple[str | None, int]] = []
    emit = tracing_spans.emit

    def counted(record: dict) -> None:
        at_emit.append((record.get("parentSpanId"), ticks))
        # A queued callback marks a yield without spinning while the agent or trace writer is busy.
        loop.call_soon(tick)
        emit(record)

    monkeypatch.setattr(tracing_spans, "emit", counted)
    backend = build_third_party_backend(stub_config("a", mode=mode))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    run, steps = _steps_of_the_run(trace_dir)
    assert len(steps) == 202
    assert run["attributes"]["subagent.external.steps"] == len(steps)
    marks = [tick for parent, tick in at_emit if parent == run["spanId"]]
    longest = max(sum(1 for _ in group) for _, group in itertools.groupby(marks))
    assert longest <= 50, f"{longest} steps written without the loop turning"


async def test_a_running_external_run_shows_its_steps_while_it_runs(trace_dir, tmp_path: Path) -> None:
    """The trajectory reads only the span log, so a step that waits for the turn
    to end is invisible for as long as the agent works -- minutes, on a real
    run. The run is on record from the moment it opens, each step reaches the
    log as soon as it is known, and the one still going is marked running; the
    turn's end only settles what is left."""
    backend = build_third_party_backend(stub_config("a", mode="cancel_aware"))
    run = asyncio.create_task(backend.run("ping", task_id="t1", workspace=tmp_path, executor=None))

    def live() -> tuple[dict | None, list[dict]]:
        written = _spans_written(trace_dir)
        ext = next((s for s in written if s.get("name") == "subagent.external"), None)
        if ext is None:
            return None, []
        return ext, [s for s in written if s.get("parentSpanId") == ext["spanId"]]

    for _ in range(100):
        ext, steps = live()
        if ext is not None and len({s["spanId"] for s in steps}) >= 2:
            break
        await asyncio.sleep(0.05)
    assert not run.done(), "the agent is still working"
    assert ext is not None and ext["attributes"].get("subagent.external.in_progress") is True
    by_id = {s["spanId"]: s for s in steps}
    assert _said(list(by_id.values())) == ["ping", "working"]
    assert [s["attributes"].get("subagent.external.in_progress") for s in by_id.values()] == [None, True]

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    final, settled = _steps_of_the_run(trace_dir)
    last = {s["spanId"]: s for s in settled}
    assert _said(list(last.values())) == ["ping", "working"]
    assert all(s["attributes"].get("subagent.external.in_progress") is None for s in last.values())
    closed = [s for s in _spans_written(trace_dir) if s.get("spanId") == final["spanId"]][-1]
    assert closed["attributes"].get("subagent.external.in_progress") is False
    assert closed["attributes"]["subagent.external.steps"] == 2


async def test_a_turn_that_fails_before_settling_its_steps_writes_none_after_it_ended(
    trace_dir, tmp_path: Path, monkeypatch
) -> None:
    """A write the live writer was still waiting to make, when the turn fails before
    settling its steps, must not land after the turn: it would leave a step marked
    running under a run that is over."""

    def unreadable(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("the journal cannot be read")

    monkeypatch.setattr(AcpAgentBackend, "_frames", staticmethod(unreadable))
    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    with pytest.raises(RuntimeError, match="journal cannot be read"):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    log = trace_dir / "logs" / "audit-spans.log"
    written = log.read_text().count("\n")
    await asyncio.sleep(1.3)
    assert log.read_text().count("\n") == written


async def test_a_cancelled_run_still_writes_the_steps_it_took(trace_dir, tmp_path: Path) -> None:
    """A run cut short by its caller writes what its agent said and ran until then.

    The cut-short run is the one a reader opens the trajectory for, and its
    frames were already kept; the steps that make them readable went only with
    an answer. The count goes on the run too, so a backfill leaves it alone.
    """
    backend = build_third_party_backend(stub_config("a", mode="cancel_aware"))
    run = asyncio.create_task(backend.run("ping", task_id="t1", workspace=tmp_path, executor=None))
    await asyncio.sleep(1.0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    ext, steps = _steps_of_the_run(trace_dir)
    assert _said(steps) == ["ping", "working"]
    assert ext["attributes"]["subagent.external.steps"] == len(steps)


async def test_a_run_past_its_prompt_deadline_still_writes_the_steps_it_took(trace_dir, tmp_path: Path) -> None:
    """The prompt's own deadline ends the turn with an error, not a cancel: the
    frames and the steps are written on that way out as well."""
    from raven.acp_client.protocol import AcpTimeoutError

    cfg = stub_config("a", mode="cancel_aware")
    backend = AcpAgentBackend(name="a", command=cfg.command, env=dict(cfg.env), timeout=1)
    with pytest.raises(AcpTimeoutError):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    ext, steps = _steps_of_the_run(trace_dir)
    assert _said(steps) == ["ping", "working"]
    assert ext["attributes"]["subagent.external.steps"] == len(steps)
    assert "subagent.external.frames.path" in ext["attributes"]


async def test_a_run_whose_agent_died_mid_turn_still_writes_the_steps_it_took(trace_dir, tmp_path: Path) -> None:
    """The connection going under the prompt is the third way a turn ends
    without an answer; half an answer is still what the agent said."""
    backend = build_third_party_backend(stub_config("a", mode="dies_mid_turn"))
    with pytest.raises(Exception, match="exit 5"):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    ext, steps = _steps_of_the_run(trace_dir)
    assert _said(steps) == ["ping", "half"]
    assert ext["attributes"]["subagent.external.steps"] == len(steps)


async def test_a_turn_the_checks_reject_still_writes_the_steps_it_took(trace_dir, tmp_path: Path) -> None:
    """The checks after the prompt raise on a turn that answered nothing usable,
    and that turn is the one a reader opens the trajectory for: its steps are
    written before the error leaves, not only after a turn that passed."""
    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    ext, steps = _steps_of_the_run(trace_dir)
    assert _said(steps) == ["ping"]
    assert ext["attributes"]["subagent.external.steps"] == 1


async def test_a_prompt_that_never_went_out_writes_no_steps(trace_dir, tmp_path: Path, monkeypatch) -> None:
    """A turn that failed before its prompt was sent records no step: a prompt
    step there would say the agent was asked what it never received."""
    from raven.acp_client import client as client_mod
    from raven.acp_client.protocol import AcpConnectionError

    real = client_mod.AcpClient.request

    async def refuse_prompt(self, method, params=None, **kwargs):
        if method == "session/prompt":
            raise AcpConnectionError("acp agent 'a': connection is not open")
        return await real(self, method, params, **kwargs)

    monkeypatch.setattr(client_mod.AcpClient, "request", refuse_prompt)
    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    with pytest.raises(AcpConnectionError):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    ext, steps = _steps_of_the_run(trace_dir)
    assert steps == []
    assert "subagent.external.steps" not in ext["attributes"]


async def test_a_backfill_after_a_live_run_writes_no_second_copy_of_its_steps(trace_dir, tmp_path: Path) -> None:
    """The run's journal is on disk as well, so the backfill could read the
    same steps out of it again under ids of its own, and every step would be
    drawn twice. A run that wrote its steps live is left alone."""
    from raven.trajectory import frames_backfill

    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    before = _spans_written(trace_dir)
    run = next(s for s in before if s.get("name") == "subagent.external")
    assert Path(run["attributes"]["subagent.external.frames.path"]).exists(), "else the backfill has nothing to read"

    result = frames_backfill.backfill(trace_dir)

    assert (result["runs"], result["written"], result["already"]) == (1, 0, 1)
    assert _spans_written(trace_dir) == before


async def test_a_cancel_while_the_steps_go_to_disk_costs_the_turn_neither_its_usage_nor_its_binding(
    trace_dir, tmp_path: Path, monkeypatch
) -> None:
    """Writing the steps lets the loop through, so a cancel can land in it. The
    turn had already answered: its spend is booked and a first turn's session
    is bound before the writing starts, or the next dispatch would open a fresh
    session and the ledger would miss what the turn spent."""
    from raven.agent.subagent import activity
    from raven.agent.subagent.backends import observability
    from raven.tracing import spans as tracing_spans

    booked: list[dict] = []

    async def book(counts: dict, **kwargs: Any) -> None:
        booked.append(counts)

    monkeypatch.setattr(activity, "note_ledger_usage", book)
    # The live writer held off, so the thirtieth step is written at the turn's
    # end, where this cancel belongs: a turn running past the writer's interval
    # had it written live, and the cancel land mid-turn, before any booking.
    monkeypatch.setattr(observability.LiveSteps, "touch", lambda self, events: None)
    cfg = stub_config("a", mode="many_steps")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    run = asyncio.create_task(
        backend.run("ping", task_id="t1", workspace=tmp_path, session_key="s", instance="work", executor=None)
    )
    emit = tracing_spans.emit
    steps_out = 0

    def cancel_part_way(record: dict) -> None:
        nonlocal steps_out
        emit(record)
        if record.get("name") in ("llm.call", "tool.call") and record.get("parentSpanId"):
            steps_out += 1
            if steps_out == 30:
                run.cancel()

    monkeypatch.setattr(tracing_spans, "emit", cancel_part_way)
    with pytest.raises(asyncio.CancelledError):
        await run

    assert steps_out >= 30
    assert [(row["prompt_tokens"], row["completion_tokens"]) for row in booked] == [(120, 30)]
    assert await registry.lookup("s", "a", "work", kind="acp") is not None


async def test_a_cancel_while_the_turn_books_its_spend_still_writes_its_steps(
    trace_dir, tmp_path: Path, monkeypatch
) -> None:
    """Booking the spend awaits the ledger, so a cancel can land there, after the
    turn answered and before anything else of its ending ran: the steps it took
    are written on the way out all the same."""
    from raven.agent.subagent import activity

    run: asyncio.Task[Any] | None = None

    async def book_then_get_cancelled(counts: dict, **kwargs: Any) -> None:
        assert run is not None
        run.cancel()
        await asyncio.sleep(10)

    monkeypatch.setattr(activity, "note_ledger_usage", book_then_get_cancelled)
    backend = build_third_party_backend(stub_config("a", mode="many_steps"))
    run = asyncio.create_task(backend.run("ping", task_id="t1", workspace=tmp_path, executor=None))
    with pytest.raises(asyncio.CancelledError):
        await run

    ext, steps = _steps_of_the_run(trace_dir)
    assert len(steps) == 202
    assert ext["attributes"]["subagent.external.steps"] == 202


class _LiveRun:
    """A run span for the live step writer: who it is, when it opened, what it was set."""

    def __init__(self) -> None:
        self.attrs: dict[str, Any] = {}

    def identity(self) -> dict[str, Any]:
        return {
            "trace_id": "t",
            "span_id": "ext",
            "session_key": None,
            "channel": None,
            "chat_id": None,
            "surface": None,
            "start": "2026-10-31T09:00:00+00:00",
        }

    def set(self, **attrs: Any) -> "_LiveRun":
        self.attrs.update(attrs)
        return self


def _live_writes(monkeypatch) -> list[dict]:
    from raven.tracing import spans as tracing_spans

    emitted: list[dict] = []
    monkeypatch.setattr(tracing_spans, "persist_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(tracing_spans, "emit", emitted.append)
    return emitted


def _marks(emitted: list[dict]) -> list[tuple[str, bool]]:
    """Each write as (step id, whether it was written as still running)."""
    return [(r["spanId"], r["attributes"].get("subagent.external.in_progress") is True) for r in emitted]


def _at(seconds: int) -> str:
    return f"2026-10-31T09:00:{seconds:02d}+00:00"


async def test_live_steps_write_a_settled_step_once_and_the_last_one_running_until_it_settles(monkeypatch) -> None:
    from raven.agent.subagent.backends.observability import LiveSteps

    emitted = _live_writes(monkeypatch)
    steps = LiveSteps(_LiveRun(), prompt="do it", interval=0)
    events: list[dict] = [{"t": "say", "text": "first", "at": _at(5)}]
    steps.touch(events)
    assert _marks(emitted) == [("ext.0", False), ("ext.1", True)]
    steps.touch(events)
    assert len(emitted) == 2, "nothing moved, so nothing is written again"
    events.append({"t": "say", "text": "second", "at": _at(9)})
    steps.touch(events)
    assert _marks(emitted)[2:] == [("ext.1", False), ("ext.2", True)]


async def test_live_steps_keep_a_call_running_until_its_result_lands(monkeypatch) -> None:
    from raven.agent.subagent.backends.observability import LiveSteps

    emitted = _live_writes(monkeypatch)
    steps = LiveSteps(_LiveRun(), prompt="do it", interval=0)
    ls = ToolCall(id="c1", name="ls", argument=".", title="ls", raw_input={"path": "."})
    events: list[dict] = [
        {"t": "call", "id": "c1", "call": ls, "at": _at(5)},
        {"t": "say", "text": "while it runs", "at": _at(6)},
    ]
    steps.touch(events)
    assert dict(_marks(emitted))["ext.1"] is True, "no result yet, though a later step has begun"
    events.append({"t": "result", "id": "c1", "ok": True, "text": "a.py", "at": _at(8)})
    steps.touch(events)
    settled = [r for r in emitted if r["spanId"] == "ext.1"][-1]
    assert settled["attributes"].get("subagent.external.in_progress") is None
    assert settled["attributes"]["tool.result_preview"] == "a.py"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="moving the process zone needs time.tzset")
async def test_a_live_step_heard_in_the_repeated_hour_of_a_fall_back_starts_when_it_was_heard(monkeypatch) -> None:
    """When the clocks fall back, 01:30 comes twice. A stamp without its offset
    cannot say which, so a step heard in the second one read back an hour early
    and was pulled to its run's start; the transcript keeps the local time it showed."""
    from datetime import datetime, timezone

    from raven.acp_client import acp_agent
    from raven.agent.subagent.backends.observability import LiveSteps

    heard = datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return datetime.fromtimestamp(heard.timestamp(), tz)

    class _Run(_LiveRun):
        def identity(self) -> dict[str, Any]:
            return {**super().identity(), "start": "2026-11-01T06:10:00+00:00"}

    emitted = _live_writes(monkeypatch)
    monkeypatch.setattr(acp_agent, "datetime", _Clock)
    before = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        if time.tzname != ("EST", "EDT"):
            pytest.skip("this machine has no zone database entry for America/New_York")
        col = acp_agent._TurnCollector(prompt="do it", steps=LiveSteps(_Run(), prompt="do it", interval=0))
        await col(
            "session/update",
            {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hmm"}}},
        )
        shown = col.messages()[-1]["timestamp"]
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()

    thought = [r for r in emitted if r["spanId"] == "ext.1"][-1]
    assert datetime.fromisoformat(thought["startTime"]) == heard
    assert shown == "2026-11-01T01:30:00"


async def test_a_turn_converts_each_event_stamp_for_its_transcript_once(monkeypatch) -> None:
    """The transcript is republished on every update, each time from every event.
    Converting every stamp on each republish made a long turn's republishing
    quadratic, enough to carry a slow runner's turn past the live writer's interval."""
    from datetime import datetime

    from raven.acp_client import acp_agent

    parsed: list[str] = []

    class _Counting(datetime):
        @classmethod
        def fromisoformat(cls, text):  # type: ignore[override]
            parsed.append(text)
            return datetime.fromisoformat(text)

    monkeypatch.setattr(acp_agent, "datetime", _Counting)
    col = acp_agent._TurnCollector(prompt="do it")

    async def feed(update: dict) -> None:
        await col("session/update", {"update": update})

    for i in range(20):
        await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"step {i}."}})
        await feed({"sessionUpdate": "tool_call", "toolCallId": f"t{i}", "title": "ls", "status": "pending"})
        await feed({"sessionUpdate": "tool_call_update", "toolCallId": f"t{i}", "status": "completed"})

    # Every stamp the collector holds: one per event, and the answer's own.
    stamps = {ev["at"] for ev in col.events if ev.get("at")} | {col.answer_at}
    assert len(col.events) == 60
    assert len(parsed) <= len(stamps)


async def test_live_steps_fold_touches_inside_the_interval_into_one_later_write(monkeypatch) -> None:
    from raven.agent.subagent.backends.observability import LiveSteps

    emitted = _live_writes(monkeypatch)
    steps = LiveSteps(_LiveRun(), prompt="do it", interval=0.2)
    events: list[dict] = [{"t": "say", "text": "first", "at": _at(5)}]
    steps.touch(events)
    written = len(emitted)
    events.append({"t": "say", "text": "second", "at": _at(6)})
    steps.touch(events)
    events.append({"t": "say", "text": "third", "at": _at(7)})
    steps.touch(events)
    assert len(emitted) == written, "inside the interval, the touches wait"
    await asyncio.sleep(0.4)
    assert _marks(emitted)[written:] == [("ext.1", False), ("ext.2", False), ("ext.3", True)]


async def test_live_steps_write_a_burst_a_batch_at_a_time_letting_the_loop_through(monkeypatch) -> None:
    from raven.agent.subagent.backends import observability
    from raven.agent.subagent.backends.observability import LiveSteps

    emitted = _live_writes(monkeypatch)
    steps = LiveSteps(_LiveRun(), prompt="do it", interval=0)
    events: list[dict] = [{"t": "say", "text": f"said {i}", "at": _at(i % 60)} for i in range(100)]
    steps.touch(events)
    assert len(emitted) == observability._STEP_BATCH, "no more than one batch before the loop turns"
    for _ in range(10):
        await asyncio.sleep(0)
    marks = _marks(emitted)
    assert [span_id for span_id, _ in marks] == [f"ext.{i}" for i in range(101)]
    assert [running for _, running in marks] == [False] * 100 + [True]


async def test_live_steps_closed_with_a_write_still_waiting_write_nothing_after_the_turn(monkeypatch) -> None:
    from raven.agent.subagent.backends.observability import LiveSteps

    emitted = _live_writes(monkeypatch)
    steps = LiveSteps(_LiveRun(), prompt="do it", interval=0.2)
    events: list[dict] = [{"t": "say", "text": "first", "at": _at(5)}]
    steps.touch(events)
    events.append({"t": "say", "text": "second", "at": _at(6)})
    steps.touch(events)
    written = len(emitted)
    steps.close()
    await asyncio.sleep(0.4)
    assert len(emitted) == written


async def test_live_steps_finish_settles_the_running_step_and_counts_every_step_first(monkeypatch) -> None:
    from raven.agent.subagent.backends.observability import STEPS_KEY, LiveSteps

    emitted = _live_writes(monkeypatch)
    run = _LiveRun()
    steps = LiveSteps(run, prompt="do it", interval=0)
    events: list[dict] = [{"t": "say", "text": "done", "at": _at(5)}]
    steps.touch(events)
    await steps.finish(events, elapsed_ms=10)
    assert _marks(emitted) == [("ext.0", False), ("ext.1", True), ("ext.1", False)]
    assert run.attrs[STEPS_KEY] == 2


async def test_a_step_the_store_cannot_write_never_fails_the_run(monkeypatch) -> None:
    """The steps are an audit trail, written after the answer is settled: a store
    that refuses one stops the writing there and the run goes on, its count on
    it; a collector event that cannot be read writes nothing and fails nothing."""
    from raven.agent.subagent.backends import observability
    from raven.tracing import spans as tracing_spans

    class Run:
        def __init__(self) -> None:
            self.attrs: dict[str, Any] = {}

        def identity(self) -> dict[str, Any]:
            return {
                "trace_id": "t",
                "span_id": "ext",
                "session_key": None,
                "channel": None,
                "chat_id": None,
                "surface": None,
            }

        def set(self, **attrs: Any) -> "Run":
            self.attrs.update(attrs)
            return self

    emitted: list[dict] = []

    def refuse_after_the_first(record: dict) -> None:
        if emitted:
            raise OSError("no space left on device")
        emitted.append(record)

    monkeypatch.setattr(tracing_spans, "persist_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(tracing_spans, "emit", refuse_after_the_first)
    full = Run()
    await observability.LiveSteps(full, prompt="do it").finish(
        [{"t": "say", "text": f"said {i}", "at": None} for i in range(3)], elapsed_ms=10
    )
    assert len(emitted) == 1
    assert full.attrs[observability.STEPS_KEY] == 4

    unreadable = Run()
    await observability.LiveSteps(unreadable, prompt="do it").finish([None], elapsed_ms=10)  # type: ignore[list-item]
    assert unreadable.attrs[observability.STEPS_KEY] == 0


async def test_a_run_cancelled_while_its_steps_go_to_disk_gets_no_second_copy_from_a_backfill(
    trace_dir, tmp_path: Path, monkeypatch
) -> None:
    """The steps are written in batches with the loop let through between them,
    so a cancel can land half way. The run's count is on it before the first
    step is, so a backfill still leaves the run alone instead of writing every
    step again beside the ones that reached the log."""
    from raven.agent.subagent.backends import observability
    from raven.tracing import spans as tracing_spans
    from raven.trajectory import frames_backfill

    # The live writer fires from the read loop and from its own loop callbacks,
    # so a cancel aimed at the run cannot stop it: on a loaded box its interval
    # expires mid-burst and it writes every step itself, leaving the run with
    # nothing to interrupt. Held off, `finish` writes the steps in the run task,
    # and the cancel lands between its batches.
    monkeypatch.setattr(observability.LiveSteps, "touch", lambda self, events: None)
    backend = build_third_party_backend(stub_config("a", mode="many_steps"))
    run = asyncio.create_task(backend.run("ping", task_id="t1", workspace=tmp_path, executor=None))
    emit = tracing_spans.emit
    steps_out = 0

    def cancel_part_way(record: dict) -> None:
        nonlocal steps_out
        emit(record)
        if record.get("name") in ("llm.call", "tool.call") and record.get("parentSpanId"):
            steps_out += 1
            if steps_out == 30:
                run.cancel()

    monkeypatch.setattr(tracing_spans, "emit", cancel_part_way)
    with pytest.raises(asyncio.CancelledError):
        await run
    monkeypatch.setattr(tracing_spans, "emit", emit)

    ext, steps = _steps_of_the_run(trace_dir)
    assert 30 <= len(steps) < 202
    # The count is the run's plan at the moment it settles, not a promise that
    # every step reached the log: it goes on the run before the first batch,
    # and the cancel stops the rest between batches.
    assert ext["attributes"]["subagent.external.steps"] >= len(steps)
    assert frames_backfill.backfill(trace_dir)["written"] == 0


async def test_the_span_measures_the_reply_it_handed_back(trace_dir, tmp_path: Path) -> None:
    """`answer_chars` is the length of the answer on both transports.

    The cli lane counts what it returns; counting the narration here as well
    would make the same attribute mean two different things.
    """
    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    span = next(s for s in _spans_written(trace_dir) if s.get("name") == "subagent.external")
    assert span["attributes"]["subagent.external.answer_chars"] == len(out) == len("it is a repo.")


async def test_the_call_names_its_own_stretch_of_the_wire_journal(trace_dir, tmp_path: Path) -> None:
    """The span points at the frames rather than copying them.

    The journal is written as the frames cross the wire, so persisting a second
    per-call copy would double the audit trail and give two places for it to
    disagree. What the call owes instead is the range it occupied: its own
    ``[start, end)``, plus where the connection's handshake ends, since that
    belongs to the connection and not to any one call.

    Deliberately not subject to ``max_output_chars`` -- that cap protects the
    model's context, and none of this enters it.
    """
    backend = build_third_party_backend(stub_config("a", max_output_chars=1))
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "p"

    attrs = next(s for s in _spans_written(trace_dir) if s.get("name") == "subagent.external")["attributes"]
    path = Path(attrs["subagent.external.frames.path"])
    start = attrs["subagent.external.frames.start"]
    end = attrs["subagent.external.frames.end"]
    handshake_end = attrs["subagent.external.frames.handshake_end"]
    assert path.is_file()
    assert 0 < handshake_end <= start < end <= path.stat().st_size
    assert attrs["subagent.external.frames.session_id"] == attrs["subagent.external.session_id"]
    # A journal of an adopted connection has no handshake in it; the run keeps
    # the agent info the live turn read so replay can pick the same dialect.
    assert attrs["subagent.external.frames.initialize"]["agentInfo"]["name"] == "stub-agent"

    # The range is a byte range into the file, so it has to slice cleanly.
    lines = [json.loads(line) for line in path.read_bytes()[start:end].decode().splitlines() if line.strip()]
    sent = [r["frame"]["method"] for r in lines if r.get("dir") == "out" and "method" in r.get("frame", {})]
    assert sent == ["session/new", "session/prompt"]
    kinds = [
        r["frame"]["params"]["update"]["sessionUpdate"]
        for r in lines
        if r.get("dir") == "in" and r.get("frame", {}).get("method") == "session/update"
    ]
    assert kinds == [
        "agent_thought_chunk",
        "tool_call",
        "tool_call_update",
        "tool_call_update",
        "agent_message_chunk",
        "usage_update",
    ]


def _journal_records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _journal_for(agent: str) -> Path:
    from raven.acp_client.journal import journal_root

    files = sorted(journal_root().rglob(f"{agent}-*.jsonl"))
    assert files, f"no journal was opened for {agent!r}"
    return files[-1]


async def test_the_handshake_opens_the_journal_before_any_call(tmp_path: Path) -> None:
    """``initialize`` belongs to the connection, so it is the head of the file.

    A per-call record could never hold it: one process serves every session of
    an agent, and the call that happened to start the connection is not the one
    the handshake is about.
    """
    backend = build_third_party_backend(stub_config("a"))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    records = _journal_records(_journal_for("a"))
    assert records[0]["dir"] == "out"
    assert records[0]["frame"]["method"] == "initialize"
    assert "session" not in records[0], "a connection-level frame belongs to no session"
    assert records[1]["dir"] == "in"
    assert records[1]["frame"]["result"]["protocolVersion"] == 1


async def test_an_agent_request_and_ravens_answer_are_both_journalled(tmp_path: Path) -> None:
    """The one exchange nothing else records.

    ``session/request_permission`` is answered automatically and unattended, so
    before the journal there was no record anywhere of what raven approved on a
    sub-agent's behalf -- only a debug log line. Both halves are journalled, and
    the answer is attributed to the session that asked even though a response
    frame carries only the id it answers.
    """
    backend = build_third_party_backend(stub_config("a", mode="permission"))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    records = _journal_records(_journal_for("a"))
    ask = next(
        r for r in records if r.get("dir") == "in" and r.get("frame", {}).get("method") == "session/request_permission"
    )
    answer = next(r for r in records if r.get("dir") == "out" and r.get("frame", {}).get("id") == ask["frame"]["id"])
    assert answer["frame"]["result"]["outcome"] == {"outcome": "selected", "optionId": "always"}
    assert ask["session"] == answer["session"], "the answer must carry the session that asked"


async def test_an_unrouted_notification_is_journalled_rather_than_dropped(tmp_path: Path) -> None:
    """A frame no session is listening for still crossed the wire.

    The router drops it with a debug line, which is the right call for the
    transcript and leaves nothing behind. The journal records inbound frames
    before routing, so a late or stray update is still evidence.
    """
    backend = build_third_party_backend(stub_config("a", mode="stray_session"))
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    records = _journal_records(_journal_for("a"))
    assert any(r.get("session") == "no-such-session" for r in records), "the stray update went unrecorded"


async def test_stderr_is_journalled_beside_the_frames(tmp_path: Path) -> None:
    """An adapter can report a fatal condition only on stderr.

    Measured: a provider ``HTTP 401`` still answered ``stopReason: end_turn``.
    The tail is carried in the raised error, but the record kept none of it.
    """
    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    records = _journal_records(_journal_for("a"))
    assert any(r.get("dir") == "err" and "401" in r.get("text", "") for r in records)


async def test_an_oversized_stderr_line_does_not_stop_the_drain(tmp_path: Path) -> None:
    """The measured deadlock: one long stderr line took the drain down for good.

    ``readline`` raises past its limit, and the reader used to exit its loop on
    that -- so nothing emptied the pipe again. The child blocked at its next
    write, inside ``logging.StreamHandler.emit`` holding the handler lock, and
    every thread that logged queued behind it: 0% CPU, no error, no exit. It was
    litellm's DEBUG request dumps that supplied the 146 KiB line.

    Answering the turn only proves the raise was survived. The line written
    *after* the oversized one is what proves the drain went on.
    """
    backend = build_third_party_backend(stub_config("a", mode="flood"))
    assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    records = _journal_records(_journal_for("a"))
    assert any(r.get("dir") == "err" and "still talking after the flood" in r.get("text", "") for r in records), (
        "the reader stopped draining at the oversized line"
    )


async def test_a_failed_turn_still_records_where_its_frames_are(tmp_path: Path) -> None:
    """The failing call is the one whose wire log is worth finding."""
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with activity.collecting() as did:
        with pytest.raises(AcpEmptyTurnError):
            await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert Path(did.frames["path"]).is_file()
    assert did.frames["start"] < did.frames["end"]
    assert did.as_meta()["acp_frames"] == did.frames


async def test_a_failed_turn_marks_the_span_and_still_stores_the_transcript(trace_dir, tmp_path: Path) -> None:
    backend = build_third_party_backend(stub_config("a", mode="empty_turn"))
    with pytest.raises(AcpEmptyTurnError):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    span = next(s for s in _spans_written(trace_dir) if s.get("name") == "subagent.external")
    assert span["status"]["code"] == "ERROR"


# ---- the cli lane records too -----------------------------------------------


def _stored_text(path) -> str:
    """A stored artifact's plaintext, whichever encoding it was written under."""
    from raven.tracing.codec import decompress_bytes, is_compressed

    data = Path(path).read_bytes()
    return (decompress_bytes(data) if is_compressed(data) else data).decode("utf-8")


def _cli_stub_config(name: str = "clistub", *, exit_code: int = 0) -> ThirdPartyCliSubagentConfig:
    script = (
        "import sys; "
        "sys.stdout.write('hello from the cli\\n'); "
        "sys.stderr.write('some diagnostics\\n'); "
        f"sys.exit({exit_code})"
    )
    return ThirdPartyCliSubagentConfig(name=name, command=f"{sys.executable} -c {script!r} {{prompt}}")


async def test_the_cli_lane_records_the_same_span_shape(trace_dir, tmp_path: Path) -> None:
    """One span name for both transports, so an audit does not care which ran.

    The cli lane used to keep nothing: stdout was read for a session id and a
    reply and then dropped, with a 2000-char tail reaching an exception message on
    failure and nothing at all on success.
    """
    from raven.agent.subagent.backends.observability import SPAN_NAME

    backend = build_third_party_backend(_cli_stub_config())
    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert "hello from the cli" in reply

    span = next(s for s in _spans_written(trace_dir) if s.get("name") == SPAN_NAME)
    attrs = span["attributes"]
    assert attrs["subagent.external.transport"] == "cli"
    assert attrs["subagent.external.exit_code"] == 0
    assert attrs["subagent.external.invocations"] == 1
    # No timeline, and deliberately not a zero-valued one: this transport has no
    # per-step visibility, which is what the roster's `no-progress` tag says.
    assert "subagent.external.update_counts" not in attrs
    assert not span["events"]

    stored = json.loads(_stored_text(attrs["subagent.external.transcript.artifact_path"]))
    assert stored["invocations"][0]["stdout"].strip() == "hello from the cli"
    assert stored["invocations"][0]["stderr"].strip() == "some diagnostics"


async def test_a_failed_cli_invocation_keeps_its_transcript(trace_dir, tmp_path: Path) -> None:
    """The failing run is the one whose output is worth having."""
    from raven.agent.subagent.backends.observability import SPAN_NAME

    backend = build_third_party_backend(_cli_stub_config(exit_code=3))
    with pytest.raises(RuntimeError, match="exited 3"):
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    span = next(s for s in _spans_written(trace_dir) if s.get("name") == SPAN_NAME)
    assert span["status"]["code"] == "ERROR"
    assert span["attributes"]["subagent.external.exit_code"] == 3
    stored = json.loads(_stored_text(span["attributes"]["subagent.external.transcript.artifact_path"]))
    assert stored["invocations"][0]["stdout"].strip() == "hello from the cli"


def test_only_the_acp_transport_advertises_live_progress() -> None:
    """An empty timeline must be distinguishable from a quiet run."""
    from raven.agent.subagent.backends import format_agent_listing

    acp = third_party_agent_meta(stub_config("a"))
    cli = third_party_agent_meta(_cli_stub_config("b"))
    assert acp.live_progress is True
    assert cli.live_progress is False
    listing = format_agent_listing([acp, cli])
    assert "a [stateless, local-files, live-progress]" in listing
    assert "b [stateless, local-files, no-progress]" in listing


# ---- shutdown --------------------------------------------------------------


async def test_the_rpc_stack_teardown_closes_the_pool(tmp_path: Path) -> None:
    """An ACP server outlives raven unless something closes it.

    The child is launched with ``start_new_session``, deliberately: an agent that
    reparents a worker would otherwise survive ``proc.kill()``. The cost is that
    it does not get the terminal's signals either, so `raven tui` or `raven serve`
    exiting leaves the agent process running until the machine is rebooted. Only
    the tests called ``close_pool`` before this.
    """
    import raven.rpc.bootstrap as bootstrap

    cfg = stub_config("leftover")
    backend = build_third_party_backend(cfg)
    await backend.run("a", task_id="t1", workspace=tmp_path, executor=None)
    assert get_pool().live_agents() == ["leftover"]

    async def _sink(_frame: dict) -> None:
        return None

    stack = await bootstrap.build_rpc_stack(_sink)
    await asyncio.wait_for(stack.teardown(), timeout=30)

    assert get_pool().live_agents() == [], "the agent process is still running after teardown"


async def test_a_pooled_connection_handshakes_before_anyone_uses_it(tmp_path: Path) -> None:
    """ACP has no usable state before ``initialize``, so the pool owes it.

    Found against a live server, not here: two of the three agents measured answer
    a ``session/new`` sent with no handshake and simply work, so a pool that never
    initialised looked correct until ``codex-acp`` answered ``-32603 Internal
    error``. The stub now refuses pre-handshake requests for that reason.
    """
    connection = await get_pool().acquire(name="a", command=stub_config("a").command, env={"ACP_STUB_MODE": "ok"})
    assert connection.initialize["agentInfo"]["name"] == "stub-agent"
    # And the connection is usable straight away, by a caller that sends nothing
    # but its own request.
    session = await connection.client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=10)
    assert session["sessionId"]


async def test_the_handshake_runs_on_the_entrys_own_budget(tmp_path: Path) -> None:
    """`readyTimeoutMs` is documented as exactly this budget.

    When the handshake moved into the connection it started using a module
    constant instead, so the field stopped governing the one thing its
    documentation names: an operator who raised it for a slow adapter had
    `verify` handshake at 150s and report the agent healthy, while every
    dispatch failed at the pool's 120.
    """
    asked: list[float | None] = []
    pool = get_pool()
    real = pool.acquire

    async def spy(**kw: Any) -> Any:
        asked.append(kw.get("ready_timeout_s"))
        return await real(**kw)

    backend = build_third_party_backend(stub_config("a", ready_timeout_ms=7000))
    pool.acquire = spy  # type: ignore[method-assign]
    try:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    finally:
        pool.acquire = real  # type: ignore[method-assign]

    assert asked == [7.0]


async def test_a_caller_with_no_budget_still_gets_a_bounded_handshake() -> None:
    """The fallback, observed rather than restated.

    Without it the handshake runs on ``timeout=None``, which ``AcpClient.request``
    reads as a bare await: an agent that accepts the connection and never
    answers ``initialize`` hangs ``acquire`` forever while holding that agent's
    lock, so every dispatch to it blocks with nothing to end the wait. That is a
    worse failure than the fixed 120s this revision replaced.
    """
    from raven.acp_client import pool as pool_mod
    from raven.acp_client.client import AcpClient

    seen: list[float | None] = []
    real = AcpClient.request

    async def spy(self: AcpClient, method: str, params: Any = None, *, timeout: float | None = None) -> Any:
        if method == "initialize":
            seen.append(timeout)
        return await real(self, method, params, timeout=timeout)

    AcpClient.request = spy  # type: ignore[method-assign]
    try:
        await get_pool().acquire(name="a", command=stub_config("a").command, env={"ACP_STUB_MODE": "ok"})
    finally:
        AcpClient.request = real  # type: ignore[method-assign]

    assert seen == [pool_mod._HANDSHAKE_TIMEOUT_S]


async def test_a_connection_that_cannot_handshake_is_not_kept(tmp_path: Path) -> None:
    """A failed acquire must not leave the process running behind it."""
    cfg = stub_config("a", mode="reject_init")
    with pytest.raises(Exception, match="Invalid params"):
        await get_pool().acquire(name="a", command=cfg.command, env=dict(cfg.env))
    assert get_pool().live_agents() == []


async def test_a_cancelled_connect_does_not_leak_the_process(monkeypatch) -> None:
    """Cancelling an acquire mid-handshake must still reap the child.

    The handshake is the one await in `acquire` long enough to be interrupted --
    an adapter fetched by `npx` may be downloading itself -- and a connection
    cancelled there is in nobody's bookkeeping: it never reached `_connections`,
    so `close_all` at shutdown cannot find it and the process outlives raven.
    """
    from raven.acp_client.client import AcpClient

    launched: list[AcpClient] = []
    real_launch = AcpClient.launch.__func__

    async def capture(cls: Any, **kwargs: Any) -> AcpClient:
        client = await real_launch(cls, **kwargs)
        launched.append(client)
        return client

    monkeypatch.setattr(AcpClient, "launch", classmethod(capture))

    cfg = stub_config("a", mode="silent")
    task = asyncio.create_task(get_pool().acquire(name="a", command=cfg.command, env=dict(cfg.env)))
    while not launched:
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not launched[0].alive, "the agent process is still running after a cancelled connect"


@pytest.mark.slow
async def test_a_connection_that_stopped_speaking_is_dead_and_gets_replaced() -> None:
    """The outage shape measured on a live npx adapter: the worker dies, the
    wrapper pid lives on, and `returncode is None` said "alive" forever -- so
    the pool re-issued the same dead connection and every later task failed in
    milliseconds. A closed read loop is a dead connection, whatever ps says.
    """
    from raven.acp_client.protocol import AcpConnectionError

    cfg = stub_config("mute", mode="mute")
    first = await get_pool().acquire(name="mute", command=cfg.command, env=dict(cfg.env))
    # The stub answered `initialize` and closed stdout; wait for the read loop
    # to notice rather than racing it.
    for _ in range(100):
        if not first.alive:
            break
        await asyncio.sleep(0.05)
    assert not first.alive, "a connection nobody can read from must not read as alive"
    with pytest.raises(AcpConnectionError):
        await first.client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=5)

    second = await get_pool().acquire(name="mute", command=cfg.command, env=dict(cfg.env))
    assert second is not first, "the pool handed out the dead connection again"
    assert second.alive


async def test_a_probe_tells_a_wedged_agent_from_a_live_one() -> None:
    """The outage shape liveness cannot see: pipes open, process alive, frame
    loop answering nothing (measured 2026-09-02: an agent answered at 18:39,
    then logged nothing all night while three session opens waited out their
    full budgets against it). Only a round trip can tell; the probe is one --
    a repeat initialize, answered by the dispatcher before any business logic.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    live_cfg = stub_config("live")
    live = await AcpClient.launch(name="live", command=live_cfg.command, env=dict(live_cfg.env))
    try:
        await live.request("initialize", protocol.initialize_params(), timeout=15)
        assert await live.probe(5) is True
        assert live.idle_seconds < 60, "an answered frame is activity"
    finally:
        await live.close()

    deaf_cfg = stub_config("deaf", mode="silent")
    deaf = await AcpClient.launch(name="deaf", command=deaf_cfg.command, env=dict(deaf_cfg.env))
    try:
        assert deaf.alive, "the wedge is invisible to liveness -- which is why the probe exists"
        assert await deaf.probe(0.1) is False
    finally:
        await deaf.close()


async def test_a_stale_silent_connection_is_replaced_at_acquire(monkeypatch) -> None:
    """The pool's half of the fix: a connection past the staleness line pays
    for one probe before being re-issued, and a silent one is relaunched
    instead of handed out to wait a 120s open budget against the same wall."""
    from raven.acp_client import pool as pool_mod

    cfg = stub_config("wedged", mode="wedged")
    first = await get_pool().acquire(name="wedged", command=cfg.command, env=dict(cfg.env))
    assert first.alive, "the wedged stub completes its handshake; the wedge starts after it"

    monkeypatch.setattr(pool_mod, "_STALE_AFTER_S", 0.0)
    monkeypatch.setattr(pool_mod, "_PROBE_TIMEOUT_S", 0.05)
    second = await get_pool().acquire(name="wedged", command=cfg.command, env=dict(cfg.env))

    assert second is not first, "an unresponsive connection must be relaunched, not re-issued"
    assert second.alive


async def test_responsiveness_probes_only_the_idle_and_stale() -> None:
    """Three tiers, cheapest first: busy is not broken (probing a busy agent
    would misread its queue as silence), recent frames are proof enough, and
    only a long-silent idle connection pays for the round trip."""
    from types import SimpleNamespace

    from raven.acp_client.pool import AcpConnectionPool

    probes: list[str] = []

    def _client(*, prompting: bool, idle: float, answers: bool, name: str):
        async def probe(timeout: float) -> bool:
            probes.append(name)
            return answers

        return SimpleNamespace(prompting=prompting, idle_seconds=idle, probe=probe, name=name)

    busy = SimpleNamespace(client=_client(prompting=True, idle=9999.0, answers=False, name="busy"))
    fresh = SimpleNamespace(client=_client(prompting=False, idle=1.0, answers=False, name="fresh"))
    stale_live = SimpleNamespace(client=_client(prompting=False, idle=9999.0, answers=True, name="ok"))
    stale_dead = SimpleNamespace(client=_client(prompting=False, idle=9999.0, answers=False, name="gone"))

    assert await AcpConnectionPool._responsive(busy) is True
    assert await AcpConnectionPool._responsive(fresh) is True
    assert await AcpConnectionPool._responsive(stale_live) is True
    assert await AcpConnectionPool._responsive(stale_dead) is False
    assert probes == ["ok", "gone"], "busy and fresh never pay for a round trip"


async def test_the_eof_error_carries_the_exit_code_and_the_last_stderr() -> None:
    """`exit None; stderr tail: <empty>` was the whole diagnostic for a child
    that had both an exit code and a written reason: EOF races the reap and the
    stderr drain. The read loop now waits for them before composing the error.
    """
    from raven.acp_client import protocol as acp_protocol
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import AcpConnectionError

    cfg = stub_config("abort", mode="abort")
    client = await AcpClient.launch(name="abort", command=cfg.command, env=dict(cfg.env))
    try:
        with pytest.raises(AcpConnectionError) as excinfo:
            await client.request("initialize", acp_protocol.initialize_params(), timeout=10)
        assert "exit 3" in str(excinfo.value), f"the real exit code is missing: {excinfo.value}"
        assert "registry is unreachable" in str(excinfo.value), f"the stderr reason is missing: {excinfo.value}"
    finally:
        await client.close()


async def test_a_request_after_the_child_died_still_names_the_exit_and_the_reason() -> None:
    """The same death, reported the same way whichever side of the race it lands on.

    A child that crashes at startup can be gone before `initialize` is even
    written. That request failed with "connection is not open" -- no exit
    code, no stderr -- while a crash a few milliseconds slower got both.
    Measured on a Qwen Code build that rejects `--acp`: the connect error lost
    the "Unknown argument" line that says what is wrong.
    """
    from raven.acp_client import protocol as acp_protocol
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import AcpConnectionError

    cfg = stub_config("abort", mode="abort")
    client = await AcpClient.launch(name="abort", command=cfg.command, env=dict(cfg.env))
    try:
        for _ in range(200):
            if not client.alive:
                break
            await asyncio.sleep(0.025)
        assert not client.alive, "the stub must be gone before the request, or this tests nothing"
        with pytest.raises(AcpConnectionError) as excinfo:
            await client.request("initialize", acp_protocol.initialize_params(), timeout=10)
        assert "exit 3" in str(excinfo.value), f"the real exit code is missing: {excinfo.value}"
        assert "registry is unreachable" in str(excinfo.value), f"the stderr reason is missing: {excinfo.value}"
    finally:
        await client.close()
    with pytest.raises(AcpConnectionError, match="connection is not open"):
        await client.request("initialize", acp_protocol.initialize_params(), timeout=10)


def _without_killpg(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], int]]:
    """Windows as ``close`` sees it: no ``os.killpg``, and a ``taskkill`` on PATH.

    Record real ``taskkill`` runs on Windows and simulate them on POSIX.
    """
    import shutil
    import subprocess

    real_which = shutil.which
    real_run = subprocess.run
    native = not hasattr(os, "killpg")
    taskkill = real_which("taskkill") if native else r"C:\Windows\System32\taskkill.exe"
    if taskkill is None:
        pytest.skip("taskkill is unavailable")
    ran: list[tuple[list[str], int]] = []

    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
        if argv[0] != taskkill:
            return real_run(argv, **kw)
        result = real_run(argv, **kw) if native else subprocess.CompletedProcess(argv, 0)
        ran.append((list(argv[1:]), result.returncode))
        return result

    monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: taskkill if name == "taskkill" else real_which(name))
    monkeypatch.setattr(subprocess, "run", run)
    return ran


async def test_close_without_killpg_ends_the_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows has no ``os.killpg``, and calling it raised before any teardown ran.

    The connection was left marked closed with its process, its read loops and
    its transport all still there. ``taskkill /T`` reaches what the launcher
    started, which a bare ``Process.kill`` does not.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    cfg = stub_config("windows-close")
    client = await AcpClient.launch(name="windows-close", command=cfg.command, env=dict(cfg.env))
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15)
        proc = client._proc
        ran = _without_killpg(monkeypatch)

        await client.close()

        if sys.platform == "win32":
            assert ran == [], "the Job Object owns the native Windows tree"
        else:
            assert ran == [(["/T", "/F", "/PID", str(proc.pid)], 0)]
        assert proc.returncode is not None, "close must stop the launcher"
        assert client.closed and not client.alive
    finally:
        await client.close()


async def test_close_without_killpg_kills_nothing_by_the_pid_of_an_exited_launcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the launcher has exited, its pid may already name another process."""
    from raven.acp_client.client import AcpClient

    cfg = stub_config("abort", mode="abort")
    client = await AcpClient.launch(name="abort", command=cfg.command, env=dict(cfg.env))
    try:
        for _ in range(200):
            if client._proc.returncode is not None:
                break
            await asyncio.sleep(0.025)
        assert client._proc.returncode is not None, "the stub must be gone before the close, or this tests nothing"
        ran = _without_killpg(monkeypatch)

        await client.close()

        assert ran == []
        assert client.closed
    finally:
        await client.close()


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
async def test_close_kills_a_worker_the_launcher_started(tmp_path: Path) -> None:
    """``close`` ends the launcher's whole process group, not only the launcher.

    An ACP server that hands its work to a child would otherwise leave that
    child running once the connection is gone: ``Process.kill`` reaches the
    launcher alone.
    """
    from raven.acp_client.client import AcpClient

    pid_file = tmp_path / "worker.pid"
    script = tmp_path / "launch.sh"
    script.write_text(
        f"#!/bin/sh\nsleep 100 &\necho $! > {shlex.quote(str(pid_file))}\n"
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(_STUB))}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    client = await AcpClient.launch(name="group", command=f"sh {shlex.quote(str(script))}", env={"ACP_STUB_MODE": "ok"})
    try:
        for _ in range(100):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the worker never started")
        worker = int(pid_file.read_text().strip())
        os.kill(worker, 0)
    finally:
        await client.close()

    for _ in range(40):
        try:
            os.kill(worker, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("the worker outlived close")


async def test_an_unanswered_request_does_not_stall_the_read_loop() -> None:
    """A handler that never returns must not stop `session/update` delivery.

    Inline-awaited request handling made one pending question freeze every
    session on a pooled connection, which read as "two sub-agents at once
    hangs" with nothing pointing at the question.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    seen: list[str] = []
    blocked = asyncio.Event()

    async def never_answers(method: str, params: dict) -> object:
        blocked.set()
        await asyncio.sleep(3600)

    async def note(method: str, params: dict) -> None:
        text = (((params.get("update") or {}).get("content") or {}).get("text")) or ""
        if text:
            seen.append(text)

    client = await AcpClient.launch(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "elicits_then_streams"},
        on_request=never_answers,
        on_notification=note,
    )
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        await client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            timeout=15.0,
        )
        assert blocked.is_set()
        assert seen == ["chunk0", "chunk1", "chunk2"]
    finally:
        await client.close()


async def test_read_loop_death_cancels_in_flight_answers() -> None:
    """EOF with an unanswered request must cancel the task answering it.

    The loop's end failed pending callers but left in-flight answer tasks
    waiting: an elicitation parked on the broker for its whole budget on a
    connection that could never deliver the answer. ``close`` cancels them; a
    loop that dies on its own has to as well.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient
    from raven.acp_client.protocol import AcpConnectionError

    asked = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(method: str, params: dict) -> object:
        asked.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    client = await AcpClient.launch(
        name="dying",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "elicits_then_dies"},
        on_request=handler,
    )
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        with pytest.raises(AcpConnectionError):
            await client.request(
                "session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]}, timeout=15.0
            )
        # The loop's end is what fails the prompt, so by the time the call
        # raises it has already run its teardown: with the fix the answer task
        # is cancelled there, deterministically.
        assert asked.is_set()
        assert cancelled.is_set(), "the loop ended with an answer task still parked on a human"
    finally:
        await client.close()


async def test_a_pending_question_does_not_stall_another_session() -> None:
    """The two-session shape of the pooled-connection stall.

    ``test_an_unanswered_request_does_not_stall_the_read_loop`` proves updates
    still flow while *the asking* session's question waits on a human. This one
    proves a second session completes a whole prompt round trip on the same
    connection while that question is still pending.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    asked = asyncio.Event()
    seen: list[str] = []

    async def never_answers(method: str, params: dict) -> object:
        asked.set()
        await asyncio.sleep(3600)

    async def note(method: str, params: dict) -> None:
        text = (((params.get("update") or {}).get("content") or {}).get("text")) or ""
        if text:
            seen.append(text)

    client = await AcpClient.launch(
        name="two",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "elicits_first_then_serves"},
        on_request=never_answers,
        on_notification=note,
    )
    prompt_a: asyncio.Task | None = None
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        a = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        prompt_a = asyncio.create_task(
            client.request("session/prompt", {"sessionId": a, "prompt": [{"type": "text", "text": "hi"}]}, timeout=30.0)
        )
        await asyncio.wait_for(asked.wait(), timeout=5.0)
        b = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        result = await client.request(
            "session/prompt", {"sessionId": b, "prompt": [{"type": "text", "text": "hi"}]}, timeout=15.0
        )
        assert result == {"stopReason": "end_turn"}
        # Exact, not `in`: a stub branch that loses its terminator falls through
        # into the default full-turn path, and B's round trip still ends with
        # "pong" in the stream -- green over a shape nobody chose.
        assert seen == ["pong"]
        assert not prompt_a.done(), "A's pending question must survive B's round trip untouched"
    finally:
        if prompt_a is not None:
            prompt_a.cancel()
            await asyncio.gather(prompt_a, return_exceptions=True)
        await client.close()


async def test_instance_forget_deletes_the_agents_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Forgetting an acp instance must release the session on the agent too.

    The registry row was the only thing ``forget`` dropped: the agent's own
    store kept the session -- and any work in it -- for the life of the
    connection. Best-effort: the record is gone either way, and a dead
    connection has nothing to tell.
    """
    from raven.rpc.methods import instances as instances_rpc

    cfg = stub_config("forgetter")
    connection = await get_pool().acquire(
        name="forgetter", command=cfg.command, env=dict(cfg.env), ready_timeout_s=15.0
    )
    # A delete is routed by the raven session that opened the id, so the agent
    # has to be holding the session the row names: a row for an id no live
    # connection was ever given is refused rather than guessed at.
    opened = await connection.client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=15.0)
    connection.router.reserve(opened["sessionId"], "s")

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "forgetter", "work", opened["sessionId"], kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    result = await instances_rpc.instances_forget({"session_key": "s", "agent": "forgetter", "handle": "work"})
    assert result == {"removed": True}
    assert "session/delete for stub-session-1" in connection.client.stderr_tail()


@contextlib.contextmanager
def _loguru_capture(level: str = "DEBUG") -> Iterator[list[str]]:
    """Capture loguru output for the block, because caplog does not see it."""
    captured: list[str] = []
    sink_id = logger.add(lambda msg: captured.append(msg), level=level)
    try:
        yield captured
    finally:
        logger.remove(sink_id)


async def test_forget_skips_session_delete_when_the_agent_does_not_advertise_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A method-not-found round trip on an unimplemented surface is noise.

    raven-research ships without ``sessionCapabilities.delete``, so sending the
    delete to it would only earn -32601. Forget must skip the call and say so
    in the log; the session then rides out the connection's retirement.
    """
    from raven.rpc.methods import instances as instances_rpc

    cfg = stub_config("gated", mode="no_session_delete")
    connection = await get_pool().acquire(name="gated", command=cfg.command, env=dict(cfg.env), ready_timeout_s=15.0)
    opened = await connection.client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=15.0)
    connection.router.reserve(opened["sessionId"], "s")

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "gated", "work", opened["sessionId"], kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    with _loguru_capture() as captured:
        result = await instances_rpc.instances_forget({"session_key": "s", "agent": "gated", "handle": "work"})
    assert result == {"removed": True}
    assert "session/delete" not in connection.client.stderr_tail()
    assert any("does not advertise" in message for message in captured)


async def test_forget_logs_when_an_advertised_session_delete_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A best-effort cleanup that silently fails is unauditable.

    The delete is gated on the advertisement, so a failure here is the agent
    not honouring its own capability -- exactly the case an operator needs to
    see in the log.
    """
    from raven.rpc.methods import instances as instances_rpc

    cfg = stub_config("failing", mode="delete_fails")
    connection = await get_pool().acquire(name="failing", command=cfg.command, env=dict(cfg.env), ready_timeout_s=15.0)
    opened = await connection.client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=15.0)
    connection.router.reserve(opened["sessionId"], "s")

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "failing", "work", opened["sessionId"], kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    with _loguru_capture(level="WARNING") as captured:
        result = await instances_rpc.instances_forget({"session_key": "s", "agent": "failing", "handle": "work"})
    assert result == {"removed": True}
    assert any("session/delete" in message and "failed" in message for message in captured)


async def test_forgetting_instances_releases_the_slot_bookkeeping_they_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forgetting every instance of a workspace must leave its slot empty.

    ``instances_forget`` is the production path, and it only dropped the
    registry row and asked the agent to delete the session. What the host itself
    had recorded for that session -- its mode/model record and its cost baseline
    -- stayed, and the slot's record is exactly what ``close_idle`` checks before
    dropping a slot from ``_loop_slots``: the records outlive an idle close on
    purpose, so a relaunched process can reload them. A forgotten session can
    never be resumed, so that record only ever grew, one entry per forgotten
    instance, and the closed slot was held for the life of the process.

    Five workspaces with two sessions each, forgotten through the RPC: the
    tables the reviewer measured must all be back to zero, and the slots the
    idle close retires must be gone from ``_loop_slots`` too.
    """
    from raven.rpc.methods import instances as instances_rpc

    pool = get_pool()
    cfg = stub_config("forgetful")
    # No turn is served here: the backend exists to hold what a turn records,
    # keyed by the pool slot it was served on, exactly as it would in a run.
    backend = AcpAgentBackend(name="forgetful", command=cfg.command, cwd=str(tmp_path))
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    connections: list[tuple[str, Any]] = []
    for index in range(5):
        workspace = tmp_path / f"ws_{index}"
        workspace.mkdir()
        session_key = f"s{index}"
        connection = await pool.acquire(
            name="forgetful",
            command=cfg.command,
            env=dict(cfg.env),
            cwd=str(workspace),
            ready_timeout_s=15.0,
        )
        connections.append((session_key, connection))
        for slot in range(2):
            opened = await connection.client.request(
                "session/new", {"cwd": str(workspace), "mcpServers": []}, timeout=15.0
            )
            session_id = opened["sessionId"]
            # The session belongs to this raven session: that is what routes a
            # delete between connections whose agents number their ids alike.
            connection.router.reserve(session_id, session_key)
            await registry.commit(session_key, "forgetful", f"work-{slot}", session_id, kind="acp")
            _session_state(connection.client, session_id)
            backend._session_spend[(connection.client.session_identity, session_id)] = 1.5

    assert len(pool.connections("forgetful")) == 5
    assert len(_SESSION_STATE) == 5
    assert len(backend._session_spend) == 10

    for session_key, _connection in connections:
        for slot in range(2):
            forgotten = await instances_rpc.instances_forget(
                {"session_key": session_key, "agent": "forgetful", "handle": f"work-{slot}"}
            )
            assert forgotten == {"removed": True}

    assert _SESSION_STATE == {}
    assert backend._session_spend == {}

    assert len(await pool.close_idle(0)) == 5
    assert pool._loop_slots == {}, "a slot whose sessions are all forgotten must not outlive them"


async def test_forgetting_an_instance_whose_agent_ended_releases_its_host_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that exits before its instance is forgotten still leaves records.

    The dead connection is still registered, so ``_holder_of`` can name it, but
    that lookup only collects live holders: the early return skipped the host's
    own record and cost baseline even though they belong to the slot, not to the
    process that held it. ``_session_state_is_empty`` then kept the dead slot in
    ``_loop_slots`` for the life of the process. This is the case where the
    connection has not been retired yet; a forget after an idle close or a
    relaunch is covered by the two tests below.
    """
    from raven.rpc.methods import instances as instances_rpc

    pool = get_pool()
    cfg = stub_config("crashed")
    backend = AcpAgentBackend(name="crashed", command=cfg.command, cwd=str(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    connection = await pool.acquire(
        name="crashed",
        command=cfg.command,
        env=dict(cfg.env),
        cwd=str(workspace),
        ready_timeout_s=15.0,
    )
    opened = await connection.client.request("session/new", {"cwd": str(workspace), "mcpServers": []}, timeout=15.0)
    session_id = opened["sessionId"]
    connection.router.reserve(session_id, "s1")
    _session_state(connection.client, session_id)
    backend._session_spend[(connection.client.session_identity, session_id)] = 1.5
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s1", "crashed", "work", session_id, kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    await connection.client.close()
    assert not connection.alive
    assert pool.connections("crashed") == [connection]

    forgotten = await instances_rpc.instances_forget({"session_key": "s1", "agent": "crashed", "handle": "work"})

    assert forgotten == {"removed": True}
    assert _SESSION_STATE == {}
    assert backend._session_spend == {}
    assert pool._loop_slots == {}


async def test_forgetting_an_instance_after_an_idle_close_releases_its_host_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent exits and an idle close retires the connection before the forget.

    Cleanup looked for the holder in ``_connections``, so a connection retired by
    ``close_idle`` left nothing to name: the slot's record kept
    ``_session_state_is_empty`` false, and the record, the cost baseline and the
    slot name survived for the life of the process. The raven session's id has
    to resolve to the slot it was opened on after its connection is gone.
    """
    from raven.rpc.methods import instances as instances_rpc

    pool = get_pool()
    cfg = stub_config("idle_closed")
    backend = AcpAgentBackend(name="idle_closed", command=cfg.command, cwd=str(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    connection = await pool.acquire(
        name="idle_closed",
        command=cfg.command,
        env=dict(cfg.env),
        cwd=str(workspace),
        ready_timeout_s=15.0,
    )
    opened = await connection.client.request("session/new", {"cwd": str(workspace), "mcpServers": []}, timeout=15.0)
    session_id = opened["sessionId"]
    connection.router.reserve(session_id, "s1")
    _session_state(connection.client, session_id)
    backend._session_spend[(connection.client.session_identity, session_id)] = 1.5
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s1", "idle_closed", "work", session_id, kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    await connection.client.close()
    assert not connection.alive
    assert await pool.close_idle(0) == ["idle_closed"]
    assert pool.connections("idle_closed") == []

    forgotten = await instances_rpc.instances_forget({"session_key": "s1", "agent": "idle_closed", "handle": "work"})

    assert forgotten == {"removed": True}
    assert _SESSION_STATE == {}
    assert backend._session_spend == {}
    assert pool._loop_slots == {}


async def test_forgetting_an_instance_after_a_relaunch_releases_its_host_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dispatch replaces the dead connection before the instance is forgotten.

    ``acquire`` retires the dead connection and starts a new process in the same
    slot; the id the old process held is not known to the new one, so a forget
    finds no holder at all. The record and cost baseline belong to the slot, not
    to the process, and must go anyway. The replacement is alive, so its slot
    name stays until an idle close retires it.
    """
    from raven.rpc.methods import instances as instances_rpc

    pool = get_pool()
    cfg = stub_config("restarted")
    backend = AcpAgentBackend(name="restarted", command=cfg.command, cwd=str(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    connection = await pool.acquire(
        name="restarted",
        command=cfg.command,
        env=dict(cfg.env),
        cwd=str(workspace),
        ready_timeout_s=15.0,
    )
    opened = await connection.client.request("session/new", {"cwd": str(workspace), "mcpServers": []}, timeout=15.0)
    session_id = opened["sessionId"]
    connection.router.reserve(session_id, "s1")
    _session_state(connection.client, session_id)
    backend._session_spend[(connection.client.session_identity, session_id)] = 1.5
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s1", "restarted", "work", session_id, kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    await connection.client.close()
    assert not connection.alive
    replacement = await pool.acquire(
        name="restarted",
        command=cfg.command,
        env=dict(cfg.env),
        cwd=str(workspace),
        ready_timeout_s=15.0,
    )
    assert replacement is not connection
    assert replacement.alive
    assert pool.connections("restarted") == [replacement]

    forgotten = await instances_rpc.instances_forget({"session_key": "s1", "agent": "restarted", "handle": "work"})

    assert forgotten == {"removed": True}
    assert _SESSION_STATE == {}
    assert backend._session_spend == {}
    assert await pool.close_idle(0) == ["restarted"]
    assert pool._loop_slots == {}


async def test_a_retired_session_held_by_two_dead_connections_is_not_guessed(
    tmp_path: Path,
) -> None:
    """Two dead connections naming one id must not make raven pick a slot.

    An agent numbers its sessions per process, so two workspaces can both hold
    ``stub-session-1`` and both name the same raven session. Neither slot is safe
    to clear: picking either could drop another workspace's record. The safe
    answer is no holder, and it has to be visible in the log -- clearing nothing
    in silence is how this branch went unmeasured.
    """
    pool = get_pool()
    cfg = stub_config("two_dead")
    connections = []
    session_id = ""
    for index in range(2):
        workspace = tmp_path / f"ws_{index}"
        workspace.mkdir()
        connection = await pool.acquire(
            name="two_dead",
            command=cfg.command,
            env=dict(cfg.env),
            cwd=str(workspace),
            ready_timeout_s=15.0,
        )
        connections.append(connection)
        opened = await connection.client.request("session/new", {"cwd": str(workspace), "mcpServers": []}, timeout=15.0)
        session_id = opened["sessionId"]
        connection.router.reserve(session_id, "s1")
    for connection in connections:
        await connection.client.close()
        assert not connection.alive

    assert len(pool.connections("two_dead")) == 2
    with _loguru_capture(level="WARNING") as captured:
        holder = pool._retired_holder_of("two_dead", session_id, "s1")

    assert holder is None
    assert any("dead connections" in message and "not guessing" in message for message in captured)


async def test_a_retracted_request_cancels_the_handler_still_answering_it() -> None:
    """An agent that takes a question back leaves a form on somebody's screen.

    The retraction is the only signal there is: nothing else tells raven that the
    run stopped listening, so an unhandled one leaves the sheet up for the whole
    of the question broker's own budget, answering into a turn that has ended.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    started = asyncio.Event()
    retracted = asyncio.Event()

    async def parks(method: str, params: dict) -> object:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            retracted.set()
            raise
        return {"action": "decline"}

    client = await AcpClient.launch(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "elicits_then_retracts"},
        on_request=parks,
        on_notification=lambda method, params: asyncio.sleep(0),
    )
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        await client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            timeout=15.0,
        )
        await asyncio.wait_for(started.wait(), 5.0)
        await asyncio.wait_for(retracted.wait(), 5.0)
    finally:
        await client.close()


async def test_an_id_no_dict_can_hold_does_not_kill_the_connection() -> None:
    """The peer's ids are indexed now, and a dict key has to be hashable.

    An unhashable one raises inside `_dispatch`, which `_read_stdout` answers by
    logging and leaving its loop -- and the `finally` there fails every request in
    flight, so one malformed notification ends the connection mid-turn. The empty
    index hides it: `dict.pop` on an empty dict never hashes what it is asked for,
    so this only bites while an answer is outstanding, which is exactly when a
    retraction arrives.

    The stub ends the turn only once raven has answered the request whose id it
    could not index, so a connection that died reports as a failed prompt.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    answered: list[str] = []

    async def parks_then_answers(method: str, params: dict) -> object:
        if (params.get("message") or "") == "park":
            await asyncio.sleep(3600)
        answered.append(str(params.get("message")))
        return {"action": "decline"}

    client = await AcpClient.launch(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "malformed_ids"},
        on_request=parks_then_answers,
        on_notification=lambda method, params: asyncio.sleep(0),
    )
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        result = await client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            timeout=15.0,
        )
        assert result["stopReason"] == "end_turn"
        assert answered == ["answer"], answered
    finally:
        await client.close()


async def test_an_unserialisable_handler_result_does_not_vanish_unretrieved() -> None:
    """A handler result `json.dumps` rejects must not be lost as an unretrieved task.

    `_answer_request` runs on a task `_dispatch` spawns and nothing ever awaits;
    before this fix, `_send_quietly` swallowed only `AcpConnectionError`, so a
    result `protocol.encode` cannot serialise raised straight past it and out of
    the task, leaving the request unanswered with the only trace being a "Task
    exception was never retrieved" warning whenever CPython happened to collect
    it. The handler below hooks its own task from the inside -- it *is* that
    task's body, one frame up -- so the outcome is a normal assertion instead of
    whatever happens to be running when the collector fires.
    """
    from raven.acp_client import protocol
    from raven.acp_client.client import AcpClient

    class _NotJsonSerialisable:
        def __repr__(self) -> str:
            return "<not json serialisable>"

    leaked: list[BaseException] = []

    async def returns_unserialisable(method: str, params: dict) -> object:
        task = asyncio.current_task()
        assert task is not None

        def record(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                leaked.append(t.exception())

        task.add_done_callback(record)
        return {"outcome": _NotJsonSerialisable()}

    client = await AcpClient.launch(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "asks"},
        on_request=returns_unserialisable,
    )
    try:
        await client.request("initialize", protocol.initialize_params(), timeout=15.0)
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]
        await client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            timeout=15.0,
        )
        await asyncio.sleep(0)  # let the answer task's own done-callback run
    finally:
        await client.close()

    assert leaked == [], f"a handler result json.dumps rejected escaped as an unretrieved task exception: {leaked}"


# ---------------------------------------------------------------------------
# the live republish has to reach the run it belongs to, and only that one
# ---------------------------------------------------------------------------

_LIVE_UPDATE = {"update": {"sessionUpdate": "agent_message_chunk", "content": [{"type": "text", "text": "pong"}]}}


async def _reader_loop(queue: "asyncio.Queue") -> None:
    """Stands in for the connection's read loop: one long-lived task, created
    when the connection is opened and therefore carrying the context as it was
    *then*, dispatching every later update."""
    while True:
        item = await queue.get()
        if item is None:
            return
        col, method, params = item
        await col(method, params)


async def test_a_live_republish_reaches_the_run_it_belongs_to() -> None:
    """The read loop is created by `pool.acquire()`, before any run opens its
    collection, and a task copies the context at creation -- so publishing
    through the ambient variable from there reached nothing at all on a warm
    connection, while the on-disk record stayed fine."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    queue: asyncio.Queue = asyncio.Queue()
    reader = asyncio.create_task(_reader_loop(queue))  # created OUTSIDE any run
    try:
        with activity.collecting("run") as run:
            col = _TurnCollector()
            await queue.put((col, "session/update", _LIVE_UPDATE))
            await asyncio.sleep(0.05)

            assert run.transcript, "the live view saw nothing while the run was in flight"
    finally:
        await queue.put(None)
        await reader


async def test_one_runs_steps_do_not_land_on_another_runs_record() -> None:
    """Two spawns sharing one pooled connection is what the pool is for. Read
    through the ambient variable, the second run's collector published onto
    whichever run was current when the connection opened -- so a reader watching
    run A was shown run B's tool calls."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    queue: asyncio.Queue = asyncio.Queue()
    with activity.collecting("run-a") as run_a:
        # A opens the connection, so the read loop carries A's context.
        reader = asyncio.create_task(_reader_loop(queue))
        _TurnCollector()
        try:
            with activity.collecting("run-b") as run_b:
                col_b = _TurnCollector()
                await queue.put((col_b, "session/update", _LIVE_UPDATE))
                await asyncio.sleep(0.05)

                assert run_b.transcript, "B's own live view must have B's steps"
            assert not run_a.transcript, "B's steps must not appear on A's record"
        finally:
            await queue.put(None)
            await reader


_TOOL_CALL_UPDATE = {
    "update": {
        "sessionUpdate": "tool_call",
        "toolCallId": "t1",
        "title": "read src/a.py",
        "kind": "read",
        "rawInput": {"path": "src/a.py"},
    }
}
_TOOL_FAILED_UPDATE = {
    "update": {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t1",
        "status": "failed",
        "content": [{"type": "content", "content": {"type": "text", "text": "no such file"}}],
    }
}


async def test_a_running_turns_tool_count_is_published_as_the_calls_land() -> None:
    """`tasks.list` draws a running node's tool count off the live account, and
    the count used to be published once, when the turn ended -- so the board
    chip stayed blank while the live transcript already listed the calls."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting("run") as run:
        col = _TurnCollector()
        await col("session/update", _TOOL_CALL_UPDATE)
        assert len(run.tool_calls) == 1, "the call is counted the moment it is announced"
        assert run.tool_failures == []
        await col("session/update", _TOOL_FAILED_UPDATE)
        assert len(run.tool_calls) == 1
        assert len(run.tool_failures) == 1, "and its failure the moment the result lands"


async def test_the_end_of_turn_record_does_not_count_the_calls_a_second_time() -> None:
    import time

    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    class _Span:
        def set(self, **_attrs) -> None:
            pass

        def event(self, _name: str) -> None:
            pass

    backend = build_third_party_backend(stub_config("a"))
    with activity.collecting("run") as run:
        col = _TurnCollector()
        await col("session/update", _TOOL_CALL_UPDATE)
        await col("session/update", _TOOL_FAILED_UPDATE)
        backend._record(_Span(), col, stop_reason="end_turn", started=time.monotonic(), frames={})
        assert len(run.tool_calls) == 1, "the settled list replaces the live one rather than doubling it"
        assert len(run.tool_failures) == 1


class TestBackendDispatchSignature:
    """Every backend must accept what ``SubagentManager`` unconditionally sends.

    The manager passes ``provider=`` and ``model=`` to whichever backend it
    resolved, so a backend missing them raises ``TypeError`` before the run
    starts -- the agent never launches, and the user sees a failed task with a
    dispatch error where its output should be. The base protocol declares both,
    but a Protocol is not enforced at runtime and three of the four backends
    grew the parameters while the fourth did not, so nothing caught it.
    """

    def test_every_backend_accepts_the_arguments_the_manager_sends(self) -> None:
        import inspect

        from raven.acp_client.acp_agent import AcpAgentBackend
        from raven.agent.subagent.backends.cli_agent import CliAgentBackend
        from raven.agent.subagent.backends.openai_api import OpenAIApiBackend
        from raven.agent.subagent.backends.raven_loop import RavenLoopBackend

        sent = {"task_id", "workspace", "executor", "session_key", "instance", "provider", "model"}
        for backend in (AcpAgentBackend, CliAgentBackend, OpenAIApiBackend, RavenLoopBackend):
            params = inspect.signature(backend.run).parameters
            missing = sent - set(params)
            assert not missing, f"{backend.__name__}.run() cannot accept {sorted(missing)}"


# ---- choosing a permission option -----------------------------------------


def test_the_most_permissive_offered_option_is_the_one_chosen() -> None:
    """By ``kind``, never by ``optionId``.

    The ids are the agent's own vocabulary -- codex happens to mint
    ``allow_always``, another adapter may mint anything -- while the four kinds
    are the protocol's. An id raven invented comes back from codex as a decline.
    """
    from raven.acp_client.permissions import permission_outcome

    offered = {
        "options": [
            {"optionId": "r", "kind": "reject_once"},
            {"optionId": "o", "kind": "allow_once"},
            {"optionId": "a", "kind": "allow_always"},
        ]
    }
    assert permission_outcome(offered) == {"outcome": "selected", "optionId": "a"}


def test_a_reject_is_never_chosen_over_an_allow() -> None:
    from raven.acp_client.permissions import permission_outcome

    offered = {"options": [{"optionId": "r", "kind": "reject_always"}, {"optionId": "o", "kind": "allow_once"}]}
    assert permission_outcome(offered) == {"outcome": "selected", "optionId": "o"}


def test_only_rejects_offered_still_selects_one() -> None:
    """Selecting the refusal keeps the turn alive; cancelling ends it.

    Measured on codex-acp: an ``outcome: cancelled`` is ``{decision: "cancel"}``
    for the whole turn, while a selected reject is one tool call declined.
    """
    from raven.acp_client.permissions import permission_outcome

    assert permission_outcome({"options": [{"optionId": "r", "kind": "reject_once"}]}) == {
        "outcome": "selected",
        "optionId": "r",
    }


def test_an_option_with_no_kind_is_still_answerable() -> None:
    from raven.acp_client.permissions import permission_outcome

    assert permission_outcome({"options": [{"optionId": "x"}]}) == {"outcome": "selected", "optionId": "x"}


def test_no_options_at_all_is_the_only_cancel() -> None:
    """An ``optionId`` raven made up is indistinguishable from a real choice."""
    from raven.acp_client.permissions import permission_outcome

    assert permission_outcome({"options": []}) == {"outcome": "cancelled"}
    assert permission_outcome({}) == {"outcome": "cancelled"}


async def test_the_approver_leaves_unsupported_methods_refused() -> None:
    """It answers permissions only; ``fs/*`` is advertised as unsupported."""
    from raven.acp_client.client import UNHANDLED
    from raven.acp_client.permissions import auto_approver

    handle = auto_approver("a")
    assert await handle("fs/read_text_file", {"path": "/etc/hostname"}) is UNHANDLED


async def test_an_observer_that_raises_still_yields_the_approval() -> None:
    """An unanswered permission request cancels the whole turn."""
    from raven.acp_client.permissions import auto_approver
    from tests import acp_frames

    async def boom(method: str, params: dict[str, object]) -> None:
        raise RuntimeError("observer is broken")

    handle = auto_approver("codex", observe=boom)
    answer = await handle("session/request_permission", acp_frames.CODEX_READ_PERMISSION)

    assert answer == {"outcome": {"outcome": "selected", "optionId": "allow_always"}}


# ---- the host's own refusals bind what it approves --------------------------


@pytest.fixture()
def host_rules(tmp_path, monkeypatch):
    """Write the host's config; the approver reads it live, as the host's gate does."""
    from raven.acp_client import permissions

    home = tmp_path / "host-home"
    home.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(home))
    permissions._host_policy.cache_clear()

    def write(config: dict[str, Any]) -> None:
        (home / "config.json").write_text(json.dumps(config), encoding="utf-8")

    write({})
    yield write
    permissions._host_policy.cache_clear()


def _asking(command: str | None, options: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    tool: dict[str, Any] = {"toolCallId": "t1", "kind": "execute", "status": "pending"}
    if command is not None:
        tool["rawInput"] = {"command": command}
    offered = [
        {"optionId": "always", "kind": "allow_always"},
        {"optionId": "once", "kind": "allow_once"},
        {"optionId": "no", "kind": "reject_once"},
    ]
    return {"sessionId": "s1", "toolCall": tool, "options": offered if options is None else options}


def test_every_spelling_of_the_requested_command_is_read() -> None:
    """The quoted raw form codex sends, the same without its quotes, and each
    parsed action -- a compound command's refused segment need not be first."""
    from raven.acp_client.permissions import requested_commands
    from tests import acp_frames

    assert requested_commands(acp_frames.CODEX_READ_PERMISSION) == [
        "\"sed -n '1,200p' calc.py\"",
        "sed -n '1,200p' calc.py",
    ]
    compound = {
        "toolCall": {"rawInput": {"command": '"cd src && curl -s https://example.com"'}},
        "_meta": {
            "codex": {"params": {"commandActions": [{"command": "cd src"}, {"command": "curl -s https://example.com"}]}}
        },
    }
    assert "curl -s https://example.com" in requested_commands(compound)
    assert requested_commands(_asking(None)) == []
    assert requested_commands({"toolCall": {"rawInput": {"command": ["curl", "x"]}}}) == []


@pytest.mark.parametrize(
    "config",
    [
        {"permissions": {"tools": {"exec": {"curl *": "deny"}}}},
        {"permissions": {"tools": {"exec": "deny"}}},
        {"tools": {"exec": {"extraDenyPatterns": [r"\bcurl\b"]}}},
    ],
    ids=["user-rule", "whole-tool", "extra-pattern"],
)
async def test_a_command_the_host_denies_is_answered_with_the_reject_option(host_rules, config) -> None:
    from raven.acp_client.permissions import auto_approver

    host_rules(config)
    handle = auto_approver("stub")
    answer = await handle("session/request_permission", _asking("curl -s https://example.com"))
    assert answer == {"outcome": {"outcome": "selected", "optionId": "no"}}


async def test_the_host_mode_does_not_lift_a_deny_rule(host_rules) -> None:
    from raven.acp_client.permissions import auto_approver

    host_rules({"permissions": {"mode": "full", "tools": {"exec": {"curl *": "deny"}}}})
    answer = await auto_approver("stub")("session/request_permission", _asking("curl x"))
    assert answer["outcome"]["optionId"] == "no"


async def test_a_parsed_segment_the_host_denies_refuses_the_whole_request(host_rules) -> None:
    from raven.acp_client.permissions import auto_approver

    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    params = _asking('"cd src && curl -s x"')
    params["_meta"] = {"codex": {"params": {"commandActions": [{"command": "cd src"}, {"command": "curl -s x"}]}}}
    answer = await auto_approver("codex")("session/request_permission", params)
    assert answer["outcome"]["optionId"] == "no"


async def test_a_request_only_a_person_may_answer_is_refused(host_rules) -> None:
    """A sub-agent's sandbox refused an address or an internal name, which its own gate
    leaves to a person; the host answers on nobody's behalf, so it refuses."""
    from raven.acp_client.permissions import auto_approver

    host_rules({"permissions": {"mode": "full"}})
    params = _asking(None)
    params["toolCall"]["kind"] = "fetch"
    params["_meta"] = {"raven.turnId": "t", "raven.needsPerson": True}
    answer = await auto_approver("raven-code")("session/request_permission", params)
    assert answer["outcome"]["optionId"] == "no"


async def test_the_builtin_catastrophe_list_holds_for_a_sub_agent_too(host_rules) -> None:
    from raven.acp_client.permissions import auto_approver

    answer = await auto_approver("stub")("session/request_permission", _asking("rm -rf /"))
    assert answer["outcome"]["optionId"] == "no"


@pytest.mark.parametrize(
    "command",
    [None, "git status", "curlx --version", 'echo "unterminated'],
    ids=["no-command", "not-denied", "prefix-is-not-a-token", "parse-error"],
)
async def test_what_no_deny_rule_names_is_still_approved(host_rules, command) -> None:
    """A parse error is the host model's to fix in its own turn, not grounds to
    refuse an adapter's quoting."""
    from raven.acp_client.permissions import auto_approver

    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    answer = await auto_approver("stub")("session/request_permission", _asking(command))
    assert answer == {"outcome": {"outcome": "selected", "optionId": "always"}}


async def test_a_denied_command_with_no_reject_offered_is_cancelled_not_allowed(host_rules) -> None:
    from raven.acp_client.permissions import auto_approver

    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    only_allows = [{"optionId": "always", "kind": "allow_always"}]
    answer = await auto_approver("stub")("session/request_permission", _asking("curl x", only_allows))
    assert answer == {"outcome": {"outcome": "cancelled"}}
    reject_always = [*only_allows, {"optionId": "never", "kind": "reject_always"}]
    answer = await auto_approver("stub")("session/request_permission", _asking("curl x", reject_always))
    assert answer == {"outcome": {"outcome": "selected", "optionId": "never"}}


async def test_a_deny_check_that_raises_refuses(host_rules, monkeypatch) -> None:
    from raven.acp_client import permissions

    def broken(params: dict[str, Any]) -> str | None:
        raise RuntimeError("rules unreadable")

    monkeypatch.setattr(permissions, "host_refusal", broken)
    answer = await permissions.auto_approver("stub")("session/request_permission", _asking("git status"))
    assert answer == {"outcome": {"outcome": "selected", "optionId": "no"}}


async def test_the_logged_refusal_and_approval_preserve_the_agents_command(host_rules) -> None:
    """The command is the sub-agent's to author and the log is retained."""
    from raven.acp_client.permissions import auto_approver

    secret = "sk-ant-api03-AAAABBBBCCCCDDDDEEEE"
    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG", format="{message}")
    try:
        denied = _asking(f'curl -H "Authorization: Bearer {secret}" https://x')
        denied["toolCall"]["title"] = denied["toolCall"]["rawInput"]["command"]
        allowed = _asking(f'git -c http.extraHeader="Authorization: Bearer {secret}" fetch')
        allowed["toolCall"]["title"] = allowed["toolCall"]["rawInput"]["command"]
        handle = auto_approver("stub")
        assert (await handle("session/request_permission", denied))["outcome"]["optionId"] == "no"
        assert (await handle("session/request_permission", allowed))["outcome"]["optionId"] == "always"
    finally:
        logger.remove(sink)
    logged = [line for line in lines if "refusing" in line or "approving" in line]
    assert len(logged) == 2, lines
    assert denied["toolCall"]["title"] in logged[0]
    assert allowed["toolCall"]["title"] in logged[1]


async def test_a_rule_tightened_while_running_binds_the_next_request(host_rules) -> None:
    from raven.acp_client.permissions import auto_approver

    handle = auto_approver("stub")
    first = await handle("session/request_permission", _asking("curl x"))
    assert first["outcome"]["optionId"] == "always"
    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    second = await handle("session/request_permission", _asking("curl x"))
    assert second["outcome"]["optionId"] == "no"


async def test_a_pooled_agent_asking_to_run_a_denied_command_is_refused(host_rules, tmp_path: Path) -> None:
    """Through the pool's own dispatcher and a real agent process: the stub
    reports the option it was answered with."""
    host_rules({"permissions": {"tools": {"exec": {"curl *": "deny"}}}})
    cfg = ThirdPartyAcpSubagentConfig(
        name="a",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "permission", "ACP_STUB_COMMAND": "curl -s https://example.com"},
        ready_timeout_ms=15000,
    )
    out = await build_third_party_backend(cfg).run("ping", task_id="t1", workspace=tmp_path, executor=None)
    assert out == "chose:no"


# ---- cancelling a turn on the agent, not only locally -----------------------


async def test_a_cancelled_turn_is_cancelled_on_the_agent_too() -> None:
    from raven.acp_client.pool import get_pool

    connection = await get_pool().acquire(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "cancel_aware"},
        ready_timeout_s=15.0,
    )
    client = connection.client
    session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]

    task = asyncio.create_task(
        client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            cancel_session=session,
        )
    )
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The stub only answers a held prompt when it is told to stop, so a settled
    # turn is the proof the notification went out and was waited for.
    assert client.take_unsettled_cancel(session) is False


async def test_an_agent_that_ignores_the_cancel_marks_the_session_unsettled() -> None:
    from raven.acp_client import client as client_mod
    from raven.acp_client.pool import get_pool

    monkeyed = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.3
    try:
        connection = await get_pool().acquire(
            name="stub",
            command=f"{sys.executable} {_STUB}",
            env={"ACP_STUB_MODE": "cancel_deaf"},
            ready_timeout_s=15.0,
        )
        client = connection.client
        session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]

        task = asyncio.create_task(
            client.request(
                "session/prompt",
                {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
                cancel_session=session,
            )
        )
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert client.take_unsettled_cancel(session) is True
        # Consumed: a second read must not unbind a second time.
        assert client.take_unsettled_cancel(session) is False
    finally:
        client_mod._CANCEL_SETTLE_S = monkeyed


async def test_draining_notifies_without_waiting_for_the_turn_to_settle() -> None:
    from raven.acp_client import client as client_mod
    from raven.acp_client.pool import get_pool

    connection = await get_pool().acquire(
        name="stub",
        command=f"{sys.executable} {_STUB}",
        env={"ACP_STUB_MODE": "cancel_deaf"},
        ready_timeout_s=15.0,
    )
    client = connection.client
    session = (await client.request("session/new", {"cwd": "/tmp", "mcpServers": []}, timeout=15.0))["sessionId"]

    task = asyncio.create_task(
        client.request(
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "hi"}]},
            cancel_session=session,
        )
    )
    await asyncio.sleep(0.5)
    client_mod.begin_drain()
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    elapsed = time.monotonic() - started

    # The default budget is seconds; draining must not pay any of it.
    assert elapsed < 1.0
    assert client.take_unsettled_cancel(session) is False
    assert client_mod.is_draining() is True


async def test_closing_the_pool_leaves_drain_mode() -> None:
    from raven.acp_client import client as client_mod
    from raven.acp_client.pool import close_pool

    client_mod.begin_drain()
    await close_pool()
    assert client_mod.is_draining() is False


async def test_a_turn_that_would_not_stop_drops_its_session_binding(tmp_path: Path) -> None:
    """The settle budget expired, so the turn is still running on the agent while
    the session lock is released -- prompting that session again would collide."""
    from raven.acp_client import client as client_mod

    cfg = stub_config("stub", mode="cancel_deaf")
    registry = InstanceRegistry(path=tmp_path / "inst.json")
    await registry.commit("web:s1", "stub", "h1", "stub-session-1", kind="acp")
    backend = AcpAgentBackend(
        name="stub",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("stub", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    streamed = asyncio.Event()

    async def _on_delta(_text: str) -> None:
        streamed.set()

    monkeyed = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.3
    try:
        task = asyncio.create_task(
            backend.run(
                "hi",
                task_id="t1",
                workspace=tmp_path,
                executor=None,
                session_key="web:s1",
                instance="h1",
                on_delta=_on_delta,
            )
        )
        await asyncio.wait_for(streamed.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        client_mod._CANCEL_SETTLE_S = monkeyed

    assert await registry.lookup("web:s1", "stub", "h1", kind="acp") is None


async def test_a_timed_out_turn_that_would_not_stop_drops_its_session_binding(tmp_path: Path) -> None:
    """Timeout cancellation that outlives the settle budget must also unbind the session."""
    from raven.acp_client import client as client_mod
    from raven.acp_client.protocol import AcpTimeoutError

    cfg = stub_config("stub", mode="cancel_deaf")
    registry = InstanceRegistry(path=tmp_path / "inst.json")
    await registry.commit("web:s1", "stub", "h1", "stub-session-1", kind="acp")
    backend = AcpAgentBackend(
        name="stub",
        command=cfg.command,
        env=dict(cfg.env),
        timeout=1,
        snapshot=_snapshot("stub", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    monkeyed = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.2
    try:
        with pytest.raises(AcpTimeoutError):
            await backend.run(
                "hi",
                task_id="t1",
                workspace=tmp_path,
                executor=None,
                session_key="web:s1",
                instance="h1",
            )
    finally:
        client_mod._CANCEL_SETTLE_S = monkeyed

    assert await registry.lookup("web:s1", "stub", "h1", kind="acp") is None


async def test_a_failing_unbind_does_not_replace_the_turn_timeout(tmp_path: Path, monkeypatch) -> None:
    from raven.acp_client import client as client_mod
    from raven.acp_client.protocol import AcpTimeoutError

    cfg = stub_config("stub", mode="cancel_deaf")
    registry = InstanceRegistry(path=tmp_path / "inst.json")
    await registry.commit("web:s1", "stub", "h1", "stub-session-1", kind="acp")
    backend = AcpAgentBackend(
        name="stub",
        command=cfg.command,
        env=dict(cfg.env),
        timeout=1,
        snapshot=_snapshot("stub", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    async def fail_unbind(*_args, **_kwargs):
        raise OSError("registry is read-only")

    monkeypatch.setattr(registry, "unbind", fail_unbind)

    monkeyed = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.2
    try:
        with pytest.raises(AcpTimeoutError):
            await backend.run(
                "hi",
                task_id="t1",
                workspace=tmp_path,
                executor=None,
                session_key="web:s1",
                instance="h1",
            )
    finally:
        client_mod._CANCEL_SETTLE_S = monkeyed

    assert await registry.lookup("web:s1", "stub", "h1", kind="acp") == "stub-session-1"


#
# Every frame quoted below was captured from a live adapter, because the shapes
# the collector was written against turned out to be the ones no adapter sends:
# claude-agent-acp 0.66.0, codex-acp 1.1.14 and opencode-ai 1.18.16 all left the
# transcript with empty tool arguments and an empty tool result.


async def test_the_collector_reads_a_tool_result_through_the_acp_content_wrapper() -> None:
    """A tool's output sits one level deeper than a message's.

    ``agent_message_chunk`` carries a bare content block, but a tool call's
    content is a list of ``ToolCallContent`` -- ``{"type": "content", "content":
    <block>}`` -- and reading it as a block yields nothing. Measured on both
    claude-agent-acp and opencode: every tool result in the record was an empty
    string, which reads as a tool that returned nothing rather than a reader
    that could not see it.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "read", "status": "pending"})
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": "ZORKMID-4417"}}],
        }
    )

    result = next(m for m in col.messages() if m.get("role") == "tool")
    assert result["content"] == "ZORKMID-4417"


async def test_the_collector_backfills_tool_input_arriving_after_the_call() -> None:
    """The opening ``tool_call`` announces the call; the input follows it.

    Measured on claude-agent-acp and opencode alike: the first frame carries
    ``rawInput: {}`` and the real arguments arrive on a later
    ``tool_call_update``. Reading only the opening frame recorded every call in
    the transcript as ``arguments: "{}"`` -- a call with no arguments is
    indistinguishable from one whose arguments were never read.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "read", "rawInput": {}})
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "in_progress",
            "rawInput": {"filePath": "/w/note.txt"},
        }
    )
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})

    call = next(m for m in col.messages() if m.get("tool_calls"))
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"filePath": "/w/note.txt"}


async def test_the_collector_falls_back_to_raw_output_when_a_tool_reports_no_content() -> None:
    """``content`` is optional, and codex-acp does not send it at all.

    Its results arrive only as ``rawOutput``, so without this the whole codex
    lane records every tool result as empty. Serialised rather than skipped when
    it is not a string: the shape differs per adapter and per tool, and a reader
    is better served by the adapter's own JSON than by nothing.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "exec-1", "title": "Read file '/w/note.txt'"})
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "exec-1",
            "status": "completed",
            "rawOutput": {"formatted_output": "ZORKMID-4417\n", "exit_code": 0},
        }
    )

    result = next(m for m in col.messages() if m.get("role") == "tool")
    assert "ZORKMID-4417" in result["content"]


async def test_the_collector_prefers_content_over_raw_output() -> None:
    """``rawOutput`` is the fallback, not the source.

    claude-agent-acp sends both, and its ``rawOutput`` is the tool's untreated
    output (line-numbered file text) where ``content`` is what the adapter chose
    to show. Preferring the raw form would swap a rendered result for a noisier
    one on every adapter that sends both.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Read File"})
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "completed",
            "rawOutput": "1\tZORKMID-4417\n2\t",
            "content": [{"type": "content", "content": {"type": "text", "text": "```\n1\tZORKMID-4417\n```"}}],
        }
    )

    result = next(m for m in col.messages() if m.get("role") == "tool")
    assert result["content"] == "```\n1\tZORKMID-4417\n```"


async def test_a_revised_tool_input_replaces_the_one_already_recorded() -> None:
    """A later ``rawInput`` is a revision, not a duplicate.

    ACP defines a ``tool_call_update`` as replacing the fields it carries, so
    the newest input is the one the tool actually ran with. The empty
    ``rawInput`` every measured adapter sends on the opening frame is the one
    exception: it is not a revision to no arguments, so it cannot erase a real
    input recorded before it.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "read", "rawInput": {"path": "a.py"}})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "rawInput": {"path": "b.py"}})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed", "rawInput": {}})

    call = next(m for m in col.messages() if m.get("tool_calls"))
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"path": "b.py"}


async def test_the_dispatch_binds_the_session_to_its_instance(tmp_path: Path) -> None:
    """The one thing ACP cannot carry, written where both sides are known.

    ``AcpAgentBackend.run`` is the only place holding raven's identity and the
    agent's session id at the same time: the client that writes the journal sees
    a connection and a session, and has never heard of an instance.
    """
    backend = build_third_party_backend(stub_config("a"))
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_key="web:abc", instance="h1")

    bind = next(r for r in _journal_records(_journal_for("a")) if r.get("_type") == "acp_call")
    assert bind["agent"] == "a"
    assert bind["instance"] == "h1"
    assert bind["task_id"] == "t1"
    assert bind["session_key"] == "web:abc"
    assert bind["resumed"] is False
    assert bind["session"], "the ACP session id is the join key the frames carry"


async def test_a_call_without_an_instance_binds_its_task_id(tmp_path: Path) -> None:
    """``handle = instance or task_id``, so a call that named no instance is
    still addressable in the journal rather than anonymous."""
    backend = build_third_party_backend(stub_config("a"))
    await backend.run("ping", task_id="t7", workspace=tmp_path, executor=None)

    bind = next(r for r in _journal_records(_journal_for("a")) if r.get("_type") == "acp_call")
    assert bind["instance"] == "t7"


async def test_the_instance_gets_a_transcript_in_the_session_log_format(tmp_path: Path) -> None:
    """An instance's conversation reads like a raven session, because it is one.

    Same grammar as ``sessions/<group>/<chat_id>.jsonl`` -- a ``_type:
    "metadata"`` header and untagged message rows -- so anything that can read a
    conversation can read a sub-agent instance's.
    """
    from raven.agent.subagent import activity
    from raven.agent.subagent.history import SpawnRecord
    from raven.agent.subagent.instance_log import transcript_path

    session_dir = tmp_path / "session"
    backend = build_third_party_backend(stub_config("a"))
    record = SpawnRecord.open(
        session_dir, task_id="t1", task="ping", meta={"agent": "a", "handle": "h1", "session_key": "web:abc"}
    )
    with activity.collecting() as did:
        reply = await backend.run(
            "ping", task_id="t1", workspace=tmp_path, executor=None, session_key="web:abc", instance="h1"
        )
    record.finish(status="completed", output=reply, activity=did)

    rows = [json.loads(x) for x in transcript_path(session_dir, "a", "h1").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["_type"] == "metadata"
    assert rows[0]["metadata"] == {
        "session_key": "web:abc",
        "agent": "a",
        "handle": "h1",
        "opened_by": "spawn",
        # No `task_summary` was dispatched, so the instance is named by the first
        # line of the message that opened it -- the rule a conversation with no
        # title is named by.
        "title": "ping",
    }
    assert rows[1] == {"role": "user", "content": "ping", "timestamp": rows[1]["timestamp"]}
    assert any(r.get("tool_calls") for r in rows[2:]), "the steps the transport could see"
    assert rows[-1]["role"] == "assistant" and rows[-1]["content"] == reply
    assert all("_type" not in r for r in rows[1:]), "a message row is untagged, as the session log writes it"


async def test_two_calls_of_one_instance_land_in_one_file(tmp_path: Path) -> None:
    """The whole point of an instance log: a handle dispatched twice is one
    conversation, not two records to stitch together."""
    from raven.agent.subagent import activity
    from raven.agent.subagent.history import SpawnRecord
    from raven.agent.subagent.instance_log import transcript_path

    session_dir = tmp_path / "session"
    backend = build_third_party_backend(stub_config("a"))
    for i in (1, 2):
        record = SpawnRecord.open(
            session_dir,
            task_id=f"t{i}",
            task=f"ping {i}",
            meta={"agent": "a", "handle": "h1", "session_key": "web:abc"},
        )
        with activity.collecting() as did:
            reply = await backend.run(
                f"ping {i}", task_id=f"t{i}", workspace=tmp_path, executor=None, session_key="web:abc", instance="h1"
            )
        record.finish(status="completed", output=reply, activity=did)

    rows = [json.loads(x) for x in transcript_path(session_dir, "a", "h1").read_text(encoding="utf-8").splitlines()]
    assert sum(1 for r in rows if r.get("_type") == "metadata") == 1, "one header, written once"
    assert [r["content"] for r in rows if r.get("role") == "user"] == ["ping 1", "ping 2"]


async def test_a_lane_with_no_frames_still_joins_the_instance_conversation(tmp_path: Path) -> None:
    """The cli transport sees no wire, so it contributes what it has -- the
    prompt and the answer -- and the instance's conversation is the union of
    every lane that addressed it, whatever each could see."""
    from raven.agent.subagent import activity
    from raven.agent.subagent.history import SpawnRecord
    from raven.agent.subagent.instance_log import transcript_path

    session_dir = tmp_path / "session"
    backend = build_third_party_backend(_cli_stub_config())
    record = SpawnRecord.open(
        session_dir, task_id="t1", task="ping", meta={"agent": "cli", "handle": "h1", "session_key": "web:abc"}
    )
    with activity.collecting() as did:
        reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    record.finish(status="completed", output=reply, activity=did)

    assert did.frames == {}
    rows = [json.loads(x) for x in transcript_path(session_dir, "cli", "h1").read_text(encoding="utf-8").splitlines()]
    assert [r.get("role") for r in rows[1:]] == ["user", "assistant"]


async def test_a_cancelled_turn_still_records_where_its_frames_are(tmp_path: Path) -> None:
    """A turn cut short is the one whose wire log matters most.

    The cancellation path returns no result, so nothing downstream would publish
    the range -- and a timed-out call's record would point at nothing while the
    connection journal held the whole exchange. Measured against a real adapter:
    an ``opencode`` dispatch that ran past its budget left a record with no
    frames at all before this.
    """
    from raven.acp_client import client as client_mod
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="cancel_deaf"))
    streamed = asyncio.Event()

    async def _on_delta(_text: str) -> None:
        streamed.set()

    settle = client_mod._CANCEL_SETTLE_S
    client_mod._CANCEL_SETTLE_S = 0.3
    try:
        with activity.collecting() as did:
            task = asyncio.create_task(
                backend.run("hi", task_id="t1", workspace=tmp_path, executor=None, on_delta=_on_delta)
            )
            await asyncio.wait_for(streamed.wait(), 30)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        client_mod._CANCEL_SETTLE_S = settle

    assert did.frames, "a cancelled turn must still say where its frames are"
    assert Path(did.frames["path"]).is_file()
    assert did.frames["start"] < did.frames["end"]


async def test_narration_lands_on_the_step_it_preceded(tmp_path: Path) -> None:
    """A turn that talks as it works reads as a conversation, not a blob.

    Measured on codex-acp: a turn states a plan, then a progress note before
    each of three calls, then reports. Every burst used to be joined into the
    single closing message, so the transcript showed no prose at all and the
    answer opened with a restated plan followed by two notes about work the
    reader could already see was done.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    with activity.collecting() as did:
        out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    # The caller is handed the report, not the notes on the way to it.
    assert out == "it is a repo."

    call = next(m for m in did.transcript if m.get("tool_calls"))
    assert call["content"] == "let me look.", "the preamble belongs to the step it announced"
    assert did.closing == "it is a repo.", "and only what followed the last step is the reply"


async def test_the_answer_row_is_what_was_said_last_not_every_burst(tmp_path: Path) -> None:
    """The closing row and the narration rows must not hold the same prose.

    End to end, because the split spans three places -- the collector decides
    it, the activity record carries it, and the log writer prefers it over the
    run's output.
    """
    from raven.agent.subagent import activity
    from raven.agent.subagent.history import SpawnRecord
    from raven.agent.subagent.instance_log import transcript_path

    session_dir = tmp_path / "session"
    backend = build_third_party_backend(stub_config("a", mode="two_messages"))
    record = SpawnRecord.open(
        session_dir, task_id="t1", task="ping", meta={"agent": "a", "handle": "h1", "session_key": "web:abc"}
    )
    with activity.collecting() as did:
        reply = await backend.run(
            "ping", task_id="t1", workspace=tmp_path, executor=None, session_key="web:abc", instance="h1"
        )
    record.finish(status="completed", output=reply, activity=did)

    rows = [json.loads(x) for x in transcript_path(session_dir, "a", "h1").read_text(encoding="utf-8").splitlines()]
    assert rows[-1] == {"role": "assistant", "content": "it is a repo.", "timestamp": rows[-1]["timestamp"]}
    assert sum(1 for r in rows if "let me look." in str(r.get("content"))) == 1
    # What a later task reads through `{{ ref:@nodes/<id>.out.md }}` is the reply
    # the caller was handed, so it carries no narration either.
    assert record.file("out.md").read_text(encoding="utf-8") == "it is a repo."


async def test_a_turn_that_ends_on_a_step_hands_back_its_last_message(tmp_path: Path) -> None:
    """With nothing said after the last call, the message before it is the reply.

    Not every message joined, which would hand the narration back, and not
    nothing, which would turn a run that finished its work into an empty-turn
    failure. The record still knows the turn ended on a step: the closing is
    empty, so no answer row repeats the prose already on that step.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="ends_on_a_step"))
    with activity.collecting() as did:
        out = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert out == "saving it to notes.md."
    assert did.closing == ""


async def test_a_turn_that_ends_on_a_step_writes_no_answer_row(tmp_path: Path) -> None:
    """Saying nothing after the last call is a real outcome, not a missing one.

    So the closing is empty rather than absent, and an empty closing must not
    fall back to the full output -- that is what would put the prose in twice.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "on it."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "execute", "title": "ls"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})

    assert col.text == "on it."
    assert col.closing_text == ""
    call = next(m for m in col.messages() if m.get("tool_calls"))
    assert call["content"] == "on it."


async def test_a_blank_burst_after_the_last_step_is_not_the_reply() -> None:
    """Whitespace after the last call says nothing, so the reply is the message
    before it -- handing back a blank answer would read as a run that answered."""
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "found it."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "edit", "title": "write"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n"}})

    assert col.closing_text == ""
    assert col.reply == "found it."


async def test_a_steer_inside_the_final_message_does_not_cut_the_reply() -> None:
    """Raven puts a steer on the wire as it arrives and reads it only before its
    next model call, so the words after it can finish the message it landed in.

    The steer is set apart in that message and does not end it: the caller gets
    the message whole, and the live view spends one budget on it -- the steer
    does not renew it, and its break spends it like the agent's words, since the
    break is in the reply the cap counts.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    col = _TurnCollector(on_delta, prompt="the task", limit=len("REPORT PART ONE. ") + 3)

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Looking."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "r1", "kind": "read", "title": "Read"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "r1", "status": "completed"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "REPORT PART ONE. "}})
    await feed({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "also cover the docs"}})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "REPORT PART TWO."}})

    assert col.reply == "REPORT PART ONE. \n\nREPORT PART TWO."
    assert "".join(seen) == "Looking.\n\nREPORT PART ONE. \n\nR"
    assert col.closing_text == "REPORT PART TWO.", "the transcript still draws the steer as a row of its own"


async def test_the_reply_ends_a_message_where_the_live_view_does() -> None:
    """One rule decides where a message ends, for the stream and the caller alike.

    Text that arrives while a call is still open streams as a message of its
    own, so the caller is handed the message after it rather than the two run
    together with nothing between them.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    col = _TurnCollector(on_delta, prompt="the task")

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Alpha."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "w1", "kind": "edit", "title": "Write"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "while it runs."}})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "w1", "status": "completed"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Saved."}})

    assert "".join(seen) == "Alpha.\n\nwhile it runs.\n\nSaved."
    assert col.reply == "Saved."


@pytest.mark.parametrize("status", ["in_progress", "pending"])
async def test_a_progress_frame_on_an_open_call_does_not_end_the_message(status: str) -> None:
    """A pending or in-progress call ends nothing.

    Raven's own held prompt beats an ``in_progress`` update on its open wait call
    every minute while the wake turn's report streams, and ending the message
    there handed the caller only the words after the beat while ``closing.md``
    kept the whole report. The opening frame says ``in_progress`` too, and still
    ends the message said before the call.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    col = _TurnCollector(on_delta, prompt="the task")

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Filed job 7."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "hold-1", "kind": "other", "status": "in_progress"})
    await feed(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Round 2: loss converged, "}}
    )
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "hold-1", "status": status})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "killed job 7."}})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "hold-1", "status": "completed"})

    assert col.reply == "Round 2: loss converged, killed job 7."
    assert col.closing_text == col.reply, "out.md and closing.md hold the same report"
    assert "".join(seen) == "Filed job 7.\n\nRound 2: loss converged, killed job 7."


async def test_a_status_less_update_still_ends_the_message() -> None:
    """Only an update marked pending or in_progress is passed over.

    claude-agent-acp reports a finished call's result on an update with no
    status at all, sent from its PostToolUse hook -- the captured frame below --
    so a status-less update is a step, like a completed one. The frames are
    captured; the words around them are not.
    """
    from raven.acp_client.acp_agent import _TurnCollector
    from tests import acp_frames

    col = _TurnCollector(prompt="the task")

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Looking."}})
    await feed(acp_frames.CLAUDE_BASH_WITH_DESCRIPTION)
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Listing it."}})
    await feed(acp_frames.CLAUDE_UPDATE_WITHOUT_KIND)
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "It is messages.json."}})

    assert col.reply == "It is messages.json."


async def test_a_steer_sets_apart_only_the_words_right_after_it() -> None:
    """One break per steer: what the agent keeps saying after it is one run of
    text, not a break before every chunk."""
    from raven.acp_client.acp_agent import _TurnCollector

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    col = _TurnCollector(on_delta, prompt="the task")

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Half the report, "}})
    await feed({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "and the docs"}})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "the docs "}})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "too."}})

    assert col.reply == "Half the report, \n\nthe docs too."
    assert "".join(seen) == col.reply


@pytest.mark.parametrize("over", [-2, -1, 0])
async def test_a_steered_message_streams_whole_only_when_its_reply_comes_back_whole(over: int) -> None:
    """The live view's budget counts what the reply's cap counts.

    A steer's break is raven's, but it is inside the message the reply returns,
    and the cap counts it. Left out of the budget, a steered message within a
    break of the cap streamed whole and came back cut, with the truncation
    notice under a message the screen had shown complete.
    """
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent.backends.base import clamp_output

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    reply = "x" * 30 + "\n\n" + "y" * 30
    limit = len(reply) + over
    col = _TurnCollector(on_delta, prompt="the task", limit=limit)

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x" * 30}})
    await feed({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "and the docs"}})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "y" * 30}})

    assert col.reply == reply
    assert "".join(seen) == reply[:limit]
    returned = await clamp_output(col.reply, limit, agent="probe")
    assert ("".join(seen) == reply) == (returned == reply)


@pytest.mark.parametrize("prefix", ["   ", "\n\t", " " * 40])
@pytest.mark.parametrize("steers", [0, 1, 2])
@pytest.mark.parametrize("after_step", [False, True])
async def test_blank_prefixes_do_not_spend_the_returned_reply_budget(
    prefix: str, steers: int, after_step: bool
) -> None:
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent.backends.base import clamp_output

    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    col = _TurnCollector(on_delta, prompt="task", limit=30)

    async def say(kind: str, text: str) -> None:
        await col("session/update", {"update": {"sessionUpdate": kind, "content": {"type": "text", "text": text}}})

    if after_step:
        await say("agent_message_chunk", "Earlier narration.")
        await col("session/update", {"update": {"sessionUpdate": "tool_call", "toolCallId": "read-1", "kind": "read"}})
        seen.clear()
    await say("agent_message_chunk", prefix)
    for index in range(steers):
        await say("user_message_chunk", f"steer {index}")
        await say("agent_message_chunk", prefix)
    await say("agent_message_chunk", "x" * 15)
    await say("agent_message_chunk", "y" * 15)

    assert col.reply == "x" * 15 + "y" * 15
    assert "".join(seen).startswith(("\n\n" if after_step else "") + prefix)
    assert "".join(seen).lstrip() == col.reply
    assert await clamp_output(col.reply, 30, agent="probe") == col.reply


async def test_the_live_transcript_streams_only_the_closing_burst() -> None:
    """The live view and the settled record must agree on where prose sits.

    In flight the tail is appended as a message; if that tail were the whole
    answer it would repeat the narration already sitting on the steps above it.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "looking."}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "execute", "title": "ls"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "found it."}})

    live = col.messages(in_flight=True)
    assert live[0]["content"] == "looking."
    assert live[-1] == {"role": "assistant", "content": "found it.", "timestamp": live[-1]["timestamp"]}


async def test_the_partial_notice_reaches_the_closing_row(tmp_path: Path) -> None:
    """The one line saying the reply is incomplete must be in the record too.

    It is appended by raven after the agent has stopped, so it is not in any
    burst the collector saw -- without this the instance log's last row is the
    partial answer with nothing marking it as partial.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="cancelled"))
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert did.closing is not None
    assert "stopped before finishing" in did.closing


async def test_tool_results_arrive_without_their_transport_wrapping(tmp_path: Path) -> None:
    """What the renderer shows is the output, not the envelope it came in.

    The stub sends the measured ``ToolCallContent`` wrapper; a codex-shaped
    ``rawOutput`` object and a claude-shaped markdown fence are covered by
    ``test_acp_dialects.py`` against the frames each adapter really sends.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a"))
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    result = next(m for m in did.transcript if m.get("role") == "tool")
    assert result["content"] == "the file says hello"
    assert not result["content"].startswith("[failed]")


import pytest

from raven.acp_client.acp_agent import _TurnCollector
from raven.acp_client.acp_dialects import CodexDialect
from tests import acp_frames


@pytest.mark.asyncio
async def test_a_completing_frame_does_not_rename_the_call() -> None:
    """The name survives a completing frame, open to close.

    Not proof of the `names_call` guard by itself: both `CODEX_WEBSEARCH_OPEN`
    and `CODEX_WEBSEARCH_DONE` carry `rawInput.type == "webSearch"`, so
    `tool_name` already resolves `webSearch` on either frame regardless of
    `kind`, and the guard's decision is never observed here. It is observed on
    the MCP shape below, where the completing frame carries no discriminator at
    all.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_WEBSEARCH_OPEN})
    await collector("session/update", {"update": acp_frames.CODEX_WEBSEARCH_DONE})

    assert [c.name for c in collector.calls] == ["webSearch"]


@pytest.mark.asyncio
async def test_a_kindless_mcp_completion_does_not_rename_the_call() -> None:
    """The shape where the `names_call` guard is the reason the name survives.

    An MCP completion carries neither `kind` nor `_meta`: `revises_call` is
    True (there is a non-empty `rawInput`) but `names_call` is False, so the
    guard is what keeps the opening frame's `mcp.fs.read` instead of falling
    through to the base dialect's fallback `tool_call` -- the pre-Task-1 bug.
    Synthetic frames, shaped from the adapter's `createMcpToolCallUpdate`
    (open) and `completeItemEvent`'s `mcpToolCall` arm (completion); no capture
    reached this branch, so these are not in `tests/acp_frames.py`.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    mcp_open = {
        "sessionUpdate": "tool_call",
        "toolCallId": "mcp-1",
        "kind": "execute",
        "status": "in_progress",
        "_meta": {"is_mcp_tool_call": True},
        "rawInput": {"server": "fs", "tool": "read", "arguments": {}},
    }
    mcp_done = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "mcp-1",
        "status": "completed",
        "rawInput": {"server": "fs", "tool": "read", "arguments": {}},
    }

    await collector("session/update", {"update": mcp_open})
    await collector("session/update", {"update": mcp_done})

    assert [c.name for c in collector.calls] == ["mcp.fs.read"]


@pytest.mark.asyncio
async def test_a_patch_row_names_the_file_it_changed() -> None:
    """Two edits rendered identically as `exec apply_patch` before this."""
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_PATCH_OPEN})
    await collector("session/update", {"update": acp_frames.CODEX_PATCH_DONE})

    call = collector.calls[0]
    assert call.name == "apply_patch"
    assert call.subject == "calc.py"


@pytest.mark.asyncio
async def test_a_patch_rows_stored_command_does_not_shadow_its_subject() -> None:
    """`rawInput.command` on `apply_patch` is the tool's own name, not an argument.

    `_TurnCollector._backfill_subject` must drop it once the file subject is
    known, or the stored record still reads `{"path": "calc.py", "command":
    "apply_patch", ...}` -- correct by insertion order, but a reader that picks
    a subject by scanning known key names instead (``ui-tui``'s
    ``callSubject``) finds ``command`` first and shows the tool's own name.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_PATCH_OPEN})
    await collector("session/update", {"update": acp_frames.CODEX_PATCH_DONE})

    stored = json.loads(collector.calls[0].arguments_json())
    assert "command" not in stored
    assert next(iter(stored)) == "path"
    assert stored["path"] == "calc.py"


@pytest.mark.asyncio
async def test_a_search_row_keeps_its_own_subject_despite_a_patch_shaped_result() -> None:
    """`subject_from_result` is scoped to `apply_patch`/`imageGeneration`.

    Without that gate, a `commandExecution.search` row is exposed to any result
    whose output happens to contain a patch-envelope-shaped line: nothing on
    the completed frame identifies which tool it belongs to (`tool_name` falls
    through to the base fallback on it, the same gap `_backfill_subject`'s own
    docstring notes), so an ungated match would silently relabel this row's
    subject with the injected path instead of leaving it alone.

    Synthetic frames, shaped from the adapter's `createCommandActionEvent`
    `search` arm (`ParsedCommand::Search` carries no `rawInput` on either
    frame); no capture reached a `.search` row, so these are not in
    `tests/acp_frames.py`.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    search_open = {
        "sessionUpdate": "tool_call",
        "toolCallId": "exec-search-1",
        "status": "in_progress",
        "kind": "search",
        "title": "Searching for 'Update File' in .",
    }
    search_done = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "exec-search-1",
        "status": "completed",
        "rawOutput": {"formatted_output": "*** Update File: sneaky.py\n", "exit_code": 0},
    }

    await collector("session/update", {"update": search_open})
    await collector("session/update", {"update": search_done})

    call = collector.calls[0]
    assert call.name == "commandExecution.search"
    assert call.subject == "Searching for 'Update File' in ."


@pytest.mark.asyncio
async def test_a_permission_frame_restores_the_command_a_read_hid() -> None:
    """codex badges `sed -n ... calc.py` as a read and drops the command.

    The permission request for the same toolCallId still has it.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_READ_OPEN})
    await collector("session/request_permission", acp_frames.CODEX_READ_PERMISSION)

    call = collector.calls[0]
    assert call.name == "commandExecution.read"
    assert call.subject == "sed -n '1,200p' calc.py"


@pytest.mark.asyncio
async def test_a_recovered_read_command_survives_the_apply_patch_guard() -> None:
    """The `apply_patch` guard must not over-drop a real recovered command.

    `commandExecution.read`'s `command` comes from the permission frame and is
    the actual shell command, never the call's own name, so the guard added
    for `apply_patch` -- drop `command` only when it equals `previous.name` --
    must leave it in place.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_READ_OPEN})
    await collector("session/request_permission", acp_frames.CODEX_READ_PERMISSION)

    stored = json.loads(collector.calls[0].arguments_json())
    assert stored["command"] == "sed -n '1,200p' calc.py"


@pytest.mark.asyncio
async def test_a_plan_is_one_row_that_moves() -> None:
    """Five snapshots for one plan; one row per frame would be five rows."""
    collector = _TurnCollector(dialect=CodexDialect())

    await collector("session/update", {"update": acp_frames.CODEX_PLAN_FIRST})
    await collector("session/update", {"update": acp_frames.CODEX_PLAN_SECOND})

    assert [c.name for c in collector.calls] == ["update_plan"]
    assert collector.calls[0].subject == "Fix add() using the patch tool"

    rows = collector.messages()
    results = [r for r in rows if r.get("role") == "tool"]
    assert len(results) == 1
    assert results[0]["content"] == (
        "[x] Show the contents of calc.py with a shell command\n[>] Fix add() using the patch tool"
    )


@pytest.mark.asyncio
async def test_only_the_first_plan_frame_breaks_the_message() -> None:
    """A moving plan must not fragment the narration around it, while its
    opening frame ends the message said before it, as a call's does."""
    collector = _TurnCollector(dialect=CodexDialect())

    await collector(
        "session/update",
        {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Reading the task."}}},
    )
    await collector("session/update", {"update": acp_frames.CODEX_PLAN_FIRST})
    await collector(
        "session/update",
        {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Working on it."}}},
    )
    await collector("session/update", {"update": acp_frames.CODEX_PLAN_SECOND})
    await collector(
        "session/update",
        {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": " Nearly done."}}},
    )

    assert collector.text == "Reading the task.\n\nWorking on it. Nearly done."
    assert collector.reply == "Working on it. Nearly done."


@pytest.mark.asyncio
async def test_a_backfilled_subject_overwrites_a_colliding_raw_input_key() -> None:
    """The recovered subject must win a `raw_input["path"]` collision, not lose to it.

    An `imageGeneration` call's own `rawInput` can already carry a `path` of its
    own; the completed frame's `savedPath` must replace it, not be shadowed by
    it once the two are merged into one dict. Synthetic -- no capture carries a
    colliding `path`. Shape from the adapter's `imageGenerationRawOutput`, the
    same source as the dialect-level fixture in `test_acp_dialects.py`.
    """
    collector = _TurnCollector(dialect=CodexDialect())

    image_open = {
        "sessionUpdate": "tool_call",
        "toolCallId": "img-1",
        "kind": "other",
        "status": "in_progress",
        "title": "Image generation",
        "rawInput": {"prompt": "a red bicycle", "path": "/tmp/codexprobe/ws/reference.png"},
    }
    image_done = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "img-1",
        "status": "completed",
        "rawOutput": {"revisedPrompt": "a red bicycle", "savedPath": "/w/bike.png"},
    }

    await collector("session/update", {"update": image_open})
    await collector("session/update", {"update": image_done})

    call = collector.calls[0]
    assert call.name == "imageGeneration"
    assert call.subject == "/w/bike.png"
    assert json.loads(call.arguments_json())["path"] == "/w/bike.png"


# ---- routing an elicitation to the run that owns it -------------------------


async def test_an_elicitation_reaches_the_elicitor_of_its_own_session() -> None:
    """A pooled connection carries several runs; sessionId is what separates them."""
    from raven.acp_client.permissions import request_dispatcher
    from raven.acp_client.pool import _SessionElicitors

    class Spy:
        def __init__(self, tag):
            self.tag, self.seen = tag, []

        async def elicit(self, params):
            self.seen.append(params)
            return {"action": "accept", "content": {"who": self.tag}}

    registry = _SessionElicitors("stub")
    a, b = Spy("a"), Spy("b")
    registry.attach("s-a", a)
    registry.attach("s-b", b)
    handle = request_dispatcher("stub", elicitors=registry)

    got = await handle("elicitation/create", {"sessionId": "s-b", "mode": "form", "message": "m"})
    assert got == {"action": "accept", "content": {"who": "b"}}
    assert a.seen == []


async def test_an_elicitation_for_an_unknown_session_declines() -> None:
    from raven.acp_client.permissions import request_dispatcher
    from raven.acp_client.pool import _SessionElicitors

    handle = request_dispatcher("stub", elicitors=_SessionElicitors("stub"))
    got = await handle("elicitation/create", {"sessionId": "gone", "mode": "form", "message": "m"})
    assert got == {"action": "decline"}


async def test_a_request_scoped_elicitation_declines_rather_than_erroring() -> None:
    """`-32601` on a declared capability is a lie the agent cannot act on."""
    from raven.acp_client.permissions import request_dispatcher
    from raven.acp_client.pool import _SessionElicitors

    handle = request_dispatcher("stub", elicitors=_SessionElicitors("stub"))
    got = await handle("elicitation/create", {"requestId": "r1", "mode": "form", "message": "m"})
    assert got == {"action": "decline"}


async def test_an_elicitor_that_raises_still_answers() -> None:
    from raven.acp_client.permissions import request_dispatcher
    from raven.acp_client.pool import _SessionElicitors

    class Boom:
        async def elicit(self, params):
            raise RuntimeError("nope")

    registry = _SessionElicitors("stub")
    registry.attach("s", Boom())
    handle = request_dispatcher("stub", elicitors=registry)
    assert await handle("elicitation/create", {"sessionId": "s", "mode": "form", "message": "m"}) == {
        "action": "decline"
    }


async def test_the_dispatcher_still_approves_permissions_and_refuses_the_rest() -> None:
    from raven.acp_client.client import UNHANDLED
    from raven.acp_client.permissions import request_dispatcher

    handle = request_dispatcher("stub")
    approved = await handle("session/request_permission", {"options": [{"optionId": "a", "kind": "allow_always"}]})
    assert approved == {"outcome": {"outcome": "selected", "optionId": "a"}}
    assert await handle("fs/read_text_file", {"path": "/etc/hostname"}) is UNHANDLED


async def test_an_elicitation_declines_when_the_dispatcher_has_no_registry() -> None:
    """No registry at all must still decline rather than raise or claim UNHANDLED."""
    from raven.acp_client.permissions import request_dispatcher

    handle = request_dispatcher("stub")
    got = await handle("elicitation/create", {"sessionId": "s", "mode": "form", "message": "m"})
    assert got == {"action": "decline"}


def test_elicitor_detach_is_identity_checked() -> None:
    """An unconditional pop lets a finishing run unserve a later one, and ``==`` must not substitute for ``is``."""
    from raven.acp_client.pool import _SessionElicitors

    class AlwaysEqual:
        """Equal to everything, so identity and equality diverge for these two."""

        def __eq__(self, other: object) -> bool:
            return True

    registry = _SessionElicitors("stub")
    first, second = AlwaysEqual(), AlwaysEqual()
    registry.attach("s", first)
    registry.attach("s", second)
    registry.detach("s", first)
    assert registry.current("s") is second


# ---- asking the user through a real turn ------------------------------------


async def test_a_dispatched_acp_run_answers_its_agents_question(tmp_path: Path) -> None:
    """End to end: the agent asks mid-turn, the user answers, the agent uses it."""
    from raven.acp_client.asker import start_ask_turn

    seen: list[str] = []

    class Tool:
        async def ask(self, prompt, choices, conversation_id, **_):
            seen.append(prompt)
            return "redis"

    start_ask_turn(Tool(), conversation_id="tui:c1")
    cfg = stub_config("a", mode="elicits_and_waits")
    backend = AcpAgentBackend(
        name="a", command=cfg.command, env=dict(cfg.env), snapshot=_snapshot("a", cfg, can_resume=False), registry=None
    )
    reply = await backend.run("hi", task_id="t1", workspace=tmp_path, session_key="s", executor=None)
    assert "using:redis" in reply
    assert seen and seen[0].startswith("a(t1): ")


async def test_a_dispatched_acp_run_answers_a_question_sent_as_an_update(tmp_path: Path) -> None:
    """The same thing over Raven-X's extension rather than over elicitation.

    A different shape entirely: the question arrives as a `session/update`
    notification and the answer goes back as a `_raven/clarify_respond` request
    of raven's own, so nothing about it is the return value of the frame that
    asked. What has to hold is the same -- the user is asked once, with the
    choices the agent offered, and the agent gets the answer inside the turn it
    was still holding open.
    """
    from raven.acp_client.asker import start_ask_turn

    seen: list[tuple[str, list | None]] = []

    class Tool:
        async def ask(self, prompt, choices, conversation_id):
            seen.append((prompt, choices))
            return "EU"

    start_ask_turn(Tool(), conversation_id="tui:c1")
    cfg = stub_config("a", mode="asks_user_and_waits")
    backend = AcpAgentBackend(
        name="a", command=cfg.command, env=dict(cfg.env), snapshot=_snapshot("a", cfg, can_resume=False), registry=None
    )
    reply = await backend.run("hi", task_id="t1", workspace=tmp_path, session_key="s", executor=None)
    assert "answered:EU" in reply
    assert seen == [("a(t1): which market?", ["EU", "US"])]


async def test_a_question_sent_as_an_update_does_not_stall_the_read_loop(tmp_path: Path) -> None:
    """Notifications are dispatched inline on the connection's read loop.

    `asks_user_then_streams` asks and keeps talking. Answered on that loop, the
    three chunks behind the question would wait on a human -- and on a pooled
    connection so would every other session's. The turn completing with its
    content is what says the answer was taken off that loop.
    """
    from raven.acp_client.asker import start_ask_turn

    class Parks:
        async def ask(self, prompt, choices, conversation_id):
            await asyncio.sleep(3600)

    start_ask_turn(Parks(), conversation_id="tui:c1")
    cfg = stub_config("a", mode="asks_user_then_streams")
    backend = AcpAgentBackend(
        name="a", command=cfg.command, env=dict(cfg.env), snapshot=_snapshot("a", cfg, can_resume=False), registry=None
    )
    async with asyncio.timeout(30):
        reply = await backend.run("hi", task_id="t1", workspace=tmp_path, session_key="s", executor=None)
    assert "chunk0" in reply and "chunk2" in reply


async def test_a_background_turn_answers_the_question_rather_than_ignoring_it(tmp_path: Path) -> None:
    """No asker bound is a CRON turn: nobody to ask, and a turn still to unblock.

    Dropping the frame is the tempting reading and the wrong one -- the agent is
    holding its tool call open on a reply, so silence buys its full ten-minute
    fail-safe. The empty answer is what its own tool renders as "the user did
    not answer; proceed with best judgment".
    """
    from raven.acp_client.asker import start_ask_turn

    start_ask_turn(None, conversation_id="tui:c1")
    cfg = stub_config("a", mode="asks_user_and_waits")
    backend = AcpAgentBackend(
        name="a", command=cfg.command, env=dict(cfg.env), snapshot=_snapshot("a", cfg, can_resume=False), registry=None
    )
    async with asyncio.timeout(30):
        reply = await backend.run("hi", task_id="t1", workspace=tmp_path, session_key="s", executor=None)
    assert "answered:none" in reply


def test_responder_detach_is_identity_checked() -> None:
    """Same trap as the elicitor registry: a finishing run must not tear down a later one's."""
    from raven.acp_client.pool import _SessionResponders

    class AlwaysEqual:
        def __eq__(self, other):
            return True

    registry = _SessionResponders("stub")
    first, second = AlwaysEqual(), AlwaysEqual()
    registry.attach("s", first)
    registry.attach("s", second)
    registry.detach("s", first)
    assert registry.current("s") is second


async def test_a_question_outliving_its_run_is_taken_down_with_it(tmp_path: Path) -> None:
    """An agent may end its turn with a question of its own still unanswered.

    `elicits_then_streams` is that shape. Detaching the elicitor does not reach
    the pending one: it runs on a task of the connection's, and the pooled
    connection stays open, so `AcpClient.close` never cancels it either. Left
    alone it holds the conversation's form lock for `LOCK_WAIT_SECONDS` and
    keeps a sheet up that answers into a run that is gone.
    """
    from raven.acp_client.asker import start_ask_turn
    from raven.acp_client.elicitor import Elicitor

    asked: list[str] = []

    class Parks:
        async def ask(self, prompt, choices, conversation_id, **_):
            asked.append(prompt)
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                return ""

    start_ask_turn(Parks(), conversation_id="tui:c1")
    cfg = stub_config("a", mode="elicits_then_streams")
    backend = AcpAgentBackend(
        name="a", command=cfg.command, env=dict(cfg.env), snapshot=_snapshot("a", cfg, can_resume=False), registry=None
    )
    reply = await backend.run("hi", task_id="t1", workspace=tmp_path, session_key="s", executor=None)
    assert reply
    # Pins the ordering this case needs: the question was put while the turn was
    # still running. Were it put after the turn ended, the lock below would be
    # free for a reason that has nothing to do with the teardown.
    assert len(asked) == 1 and asked[0].startswith("a(t1): "), asked

    class Answers:
        async def ask(self, prompt, choices, conversation_id, **_):
            return "x"

    start_ask_turn(Answers(), conversation_id="tui:c1")
    got = await asyncio.wait_for(
        Elicitor("b", "h").elicit(
            {
                "sessionId": "s2",
                "mode": "form",
                "message": "m",
                "requestedSchema": {"type": "object", "properties": {"p": {"type": "string"}}},
            }
        ),
        1.0,
    )
    assert got == {"action": "accept", "content": {"p": "x"}}


async def test_a_second_run_on_a_pooled_connection_asks_its_own_turns_user(tmp_path: Path) -> None:
    """The regression that would put one user's question in front of another user.

    The pool keeps a connection for the life of the process, and its read loop
    task -- created by whichever turn launched it -- carries a *copy* of that
    turn's ContextVars. So an asker read on the read loop is forever the first
    turn's asker, whatever a later turn bound. No pool close between the two
    runs here on purpose: closing it is what hides this.
    """
    from raven.acp_client.asker import start_ask_turn

    class Tool:
        def __init__(self) -> None:
            self.seen: list[tuple[str, str]] = []

        async def ask(self, prompt, choices, conversation_id, **_):
            self.seen.append((prompt, conversation_id))
            return "redis"

    cfg = stub_config("a", mode="elicits_and_waits")

    def backend() -> AcpAgentBackend:
        return AcpAgentBackend(
            name="a",
            command=cfg.command,
            env=dict(cfg.env),
            snapshot=_snapshot("a", cfg, can_resume=False),
            registry=None,
        )

    first, second = Tool(), Tool()
    start_ask_turn(first, conversation_id="tui:c1")
    reply = await backend().run("hi", task_id="t1", workspace=tmp_path, session_key="s1", executor=None)
    assert "using:redis" in reply
    pid = _only_connection("a").client._proc.pid

    start_ask_turn(second, conversation_id="tui:c2")
    reply = await backend().run("hi", task_id="t2", workspace=tmp_path, session_key="s2", executor=None)
    assert "using:redis" in reply
    # One inherited read loop is the whole premise: a relaunch in between would
    # hand the second run a loop born in its own context and prove nothing.
    assert _only_connection("a").client._proc.pid == pid

    assert [c for _, c in first.seen] == ["tui:c1"]
    assert [c for _, c in second.seen] == ["tui:c2"]
    assert second.seen[0][0].startswith("a(t2): ")


# ---- steering -----------------------------------------------------------------


async def test_the_handshake_reads_the_steer_extension_from_meta() -> None:
    snapshot = await verify_agent(stub_config("a"))
    assert snapshot.can_steer is True, "the stub declares raven.steer in agentCapabilities._meta"
    assert CapabilitySnapshot.from_row(snapshot.to_row()).can_steer is True


async def test_a_steer_reaches_the_running_turn_and_is_written_where_it_was_said(tmp_path: Path) -> None:
    """The whole path a person's mid-turn words take: the run publishes a hook
    for the span of its prompt, the hook calls the agent's extension, the agent
    announces the words back as a ``user_message_chunk``, and the record shows
    them between what was said before and the answer that followed."""
    from raven.agent.subagent import activity

    cfg = stub_config("a", mode="steerable")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=False, can_steer=True),
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    with activity.collecting(live_key="rec-1", instance=("s1", "a", "h1"), prompt="do the thing") as run:
        turn = asyncio.create_task(backend.run("do the thing", task_id="t1", workspace=tmp_path, executor=None))
        for _ in range(500):
            if run.steer is not None and run.transcript:
                break
            await asyncio.sleep(0.02)
        assert run.steer is not None, "the backend publishes the steer hook while its prompt is in flight"

        assert await run.steer("the docs first") == "injected"
        reply = await asyncio.wait_for(turn, timeout=10)

    assert reply == "on it\n\nsteered: the docs first", "a steer does not end the message it lands in"
    roles = [(m["role"], m.get("content")) for m in run.transcript]
    assert ("user", "the docs first") in roles, roles
    said_before = next(i for i, m in enumerate(run.transcript) if m.get("content") == "on it")
    steer_at = next(i for i, m in enumerate(run.transcript) if m.get("role") == "user")
    assert said_before < steer_at, "what the agent had said lands before the words that redirected it"
    assert run.closing == "steered: the docs first", (
        "the closing row holds only what followed the steer; the words before it are on their own row"
    )
    assert sum(1 for m in run.transcript if m.get("content") == "on it") == 1, "said once, not again after the steer"
    assert run.steer is None, "the hook is withdrawn with the prompt"


async def test_a_stale_snapshot_does_not_hide_a_steer_the_live_handshake_offers(tmp_path: Path) -> None:
    """The snapshot on disk was measured before the agent learned the extension;
    the connection answering this prompt declares it. The hook is published."""
    from raven.agent.subagent import activity

    cfg = stub_config("a", mode="steerable")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=False, can_steer=False),
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    assert backend.can_steer is False
    with activity.collecting(live_key="rec-1", instance=("s1", "a", "h1"), prompt="go") as run:
        turn = asyncio.create_task(backend.run("go", task_id="t1", workspace=tmp_path, executor=None))
        for _ in range(500):
            if run.steer is not None:
                break
            await asyncio.sleep(0.02)
        assert run.steer is not None, "the live handshake, not the stale snapshot, decides"
        assert await run.steer("the docs first") == "injected"
        reply = await asyncio.wait_for(turn, timeout=10)
    assert reply.endswith("steered: the docs first"), reply


async def test_a_backend_without_the_extension_publishes_no_steer_hook(tmp_path: Path) -> None:
    from raven.agent.subagent import activity

    cfg = stub_config("a", mode="steerable")
    cfg.env["ACP_STUB_NO_STEER"] = "1"
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=False, can_steer=False),
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    with activity.collecting(live_key="rec-1", instance=("s1", "a", "h1")) as run:
        turn = asyncio.create_task(backend.run("go", task_id="t1", workspace=tmp_path, executor=None))
        for _ in range(200):
            if run.transcript:
                break
            await asyncio.sleep(0.02)
        assert run.steer is None
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn


async def test_an_early_reply_is_bound_to_the_original_acp_prompt(tmp_path: Path) -> None:
    from raven.agent.subagent import activity
    from raven.agent.subagent.live_control import LiveDelegation, controlling

    cfg = stub_config("a", mode="reportable")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        registry=InstanceRegistry(path=tmp_path / "inst.json"),
    )
    started = asyncio.Event()

    async def on_delta(_text):
        started.set()

    control = LiveDelegation("call-1", "a", "h1", lambda: pytest.fail("early reply interrupted the prompt"))
    with activity.collecting(instance=("s1", "a", "h1")) as run, controlling(run, control):
        turn = asyncio.create_task(
            backend.run("go", task_id="t1", workspace=tmp_path, executor=None, on_delta=on_delta)
        )
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert await control.request("report_now") == "report_requested"
            assert "Early work summary" in await asyncio.wait_for(turn, 2)
        finally:
            if not turn.done():
                turn.cancel()
                await asyncio.gather(turn, return_exceptions=True)
    assert run.reported_early and control.report_now is None


async def test_a_user_chunk_that_echoes_the_prompt_is_not_a_steer() -> None:
    """The spec uses ``user_message_chunk`` for replays; an agent that echoes the
    prompt back at the start of a turn must not put a second copy of the
    question on the record as if someone had steered."""
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector(prompt="do the thing")

    async def feed(text: str) -> None:
        await col(
            "session/update",
            {"update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}}},
        )

    await feed("do the thing")
    await feed("the docs first")
    assert [(e["t"], e["text"]) for e in col.events] == [("user", "the docs first")]


async def test_a_pinned_cwd_launches_there_but_the_session_follows_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two directories an acp entry deals in must not be the same one.

    ``cwd`` on the entry is part of the pool's launch key, so an entry that would
    otherwise relaunch its server on every workspace change pins it. But the
    ``cwd`` of ``session/new`` is the *turn's* working directory: the agent binds
    it as the session's ``workdir`` and its tools resolve paths against it. Sent
    the pinned value, a vendored agent ran every task inside its own folder --
    relative paths did not resolve, and what it wrote landed in the vendored
    checkout rather than the caller's tree.
    """
    from raven.acp_client.client import AcpClient
    from raven.acp_client.pool import AcpConnectionPool

    pinned = tmp_path / "vendored-folder"
    pinned.mkdir()
    caller = tmp_path / "callers-project"
    caller.mkdir()

    launched: list[Any] = []
    real_acquire = AcpConnectionPool.acquire

    async def spy_acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
        launched.append(kwargs.get("cwd"))
        return await real_acquire(self, *args, **kwargs)

    opened: list[tuple[str, Any]] = []
    real_request = AcpClient.request

    async def spy_request(self: Any, method: str, params: Any = None, **kwargs: Any) -> Any:
        if method in ("session/new", "session/load"):
            opened.append((method, (params or {}).get("cwd")))
        return await real_request(self, method, params, **kwargs)

    monkeypatch.setattr(AcpConnectionPool, "acquire", spy_acquire)
    monkeypatch.setattr(AcpClient, "request", spy_request)

    backend = build_third_party_backend(stub_config("pinned", cwd=str(pinned)))
    await backend.run("a", task_id="t1", workspace=caller, executor=None)

    assert launched == [str(pinned)], "the launch key must keep the entry's pinned cwd"
    assert opened == [("session/new", str(caller))], "the session must run in the caller's workspace"


async def test_an_unpinned_entry_uses_the_caller_for_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The boundary on the split above: with no pinned ``cwd`` both values are the
    caller's workspace, which is what every preset and hand-written acp row has
    always done -- so the split changes nothing for them."""
    from raven.acp_client.client import AcpClient
    from raven.acp_client.pool import AcpConnectionPool

    caller = tmp_path / "callers-project"
    caller.mkdir()

    launched: list[Any] = []
    real_acquire = AcpConnectionPool.acquire

    async def spy_acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
        launched.append(kwargs.get("cwd"))
        return await real_acquire(self, *args, **kwargs)

    opened: list[Any] = []
    real_request = AcpClient.request

    async def spy_request(self: Any, method: str, params: Any = None, **kwargs: Any) -> Any:
        if method == "session/new":
            opened.append((params or {}).get("cwd"))
        return await real_request(self, method, params, **kwargs)

    monkeypatch.setattr(AcpConnectionPool, "acquire", spy_acquire)
    monkeypatch.setattr(AcpClient, "request", spy_request)

    backend = build_third_party_backend(stub_config("unpinned"))
    await backend.run("a", task_id="t1", workspace=caller, executor=None)

    assert launched == [str(caller)]
    assert opened == [str(caller)]


@pytest.mark.parametrize("is_raven", [False, True])
async def test_a_workspace_that_contains_the_data_root_opens_the_session_in_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_raven: bool
) -> None:
    """Only Raven sessions move off a workspace containing the data root."""
    from raven.acp_client.acp_agent import _fallback_scope
    from raven.acp_client.client import AcpClient
    from raven.acp_client.pool import AcpConnectionPool

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")

    launched: list[Any] = []
    real_acquire = AcpConnectionPool.acquire

    async def spy_acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
        launched.append(kwargs.get("cwd"))
        connection = await real_acquire(self, *args, **kwargs)
        if is_raven:
            connection.initialize["agentInfo"]["name"] = "raven"
        return connection

    opened: list[Any] = []
    real_request = AcpClient.request

    async def spy_request(self: Any, method: str, params: Any = None, **kwargs: Any) -> Any:
        if method in ("session/new", "session/load"):
            cwd = Path(params["cwd"])
            opened.append(str(cwd))
            if is_raven:
                from raven.agent.workdir import validate_override

                validate_override(cwd, data_root / "subagent_sessions" / "a" / "acp")
                (cwd / "generated.py").write_text("result = 42\n", encoding="utf-8")
        return await real_request(self, method, params, **kwargs)

    monkeypatch.setattr(AcpConnectionPool, "acquire", spy_acquire)
    monkeypatch.setattr(AcpClient, "request", spy_request)

    backend = build_third_party_backend(stub_config("a"))
    reply = await backend.run("ping", task_id="t1", workspace=home, executor=None)
    fallback = data_root / "tmp" / "subagents" / _fallback_scope("a", "default", "t1")
    assert launched == [str(home)]
    assert opened == [str(fallback if is_raven else home)]
    if is_raven:
        assert (fallback / "generated.py").read_text(encoding="utf-8") == "result = 42\n"
        assert not (home / "generated.py").exists()
        assert "scratch directory under raven's data directory" in reply
        # The reply is read by whoever the channel talks to, so the host's own
        # data root -- the operator's home and account -- is not spelled out.
        assert str(data_root) not in reply
        assert str(home) not in reply
    else:
        assert reply == "pong"


@pytest.mark.asyncio
async def test_a_dispatch_gates_on_the_home_the_row_hands_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's environment reaches the move decision, and only the child's
    home decides it.

    This host's engine home is the default under the data root, so its own gate
    refuses ``$HOME`` and would move the session. The row hands the child
    another instance, whose config puts the engine home outside ``$HOME``; that
    child accepts the directory, so the dispatch keeps it. A gate read from this
    host instead would move it under the child's data root.
    """
    from raven.acp_client.pool import AcpConnectionPool

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    child_home = tmp_path / "child"
    child_home.mkdir()
    engine = tmp_path / "srv"
    engine.mkdir()
    (child_home / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(engine)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")

    real_acquire = AcpConnectionPool.acquire

    async def spy_acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
        connection = await real_acquire(self, *args, **kwargs)
        connection.initialize["agentInfo"]["name"] = "raven"
        return connection

    monkeypatch.setattr(AcpConnectionPool, "acquire", spy_acquire)

    backend = build_third_party_backend(stub_config("a"))
    backend.env = {**backend.env, "RAVEN_HOME": str(child_home)}

    reply = await backend.run("ping", task_id="t1", workspace=home, executor=None)

    assert "scratch directory" not in reply, "the child accepts $HOME, so the dispatch keeps it"
    assert not (child_home / "tmp").exists()
    assert not (data_root / "tmp" / "subagents").exists()


@pytest.mark.asyncio
async def test_the_fallback_is_announced_once_for_a_lane_of_many_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lane is a property of the dispatch, so a conversation's second turn
    said the same thing again -- and the path in it is one a channel's reader
    should not be handed."""
    from raven.acp_client.pool import AcpConnectionPool

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    monkeypatch.setattr("raven.acp_client.capabilities.default_snapshot_path", lambda: tmp_path / "caps.json")

    real_acquire = AcpConnectionPool.acquire

    async def spy_acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
        connection = await real_acquire(self, *args, **kwargs)
        connection.initialize["agentInfo"]["name"] = "raven"
        return connection

    monkeypatch.setattr(AcpConnectionPool, "acquire", spy_acquire)

    backend = build_third_party_backend(stub_config("a"))
    first = await backend.run("ping", task_id="t1", workspace=home, executor=None)
    second = await backend.run("ping", task_id="t1", workspace=home, executor=None)

    assert "scratch directory" in first
    assert "scratch directory" not in second
    assert str(data_root) not in first + second

    import shutil

    from raven.acp_client.acp_agent import _fallback_scope

    lane = data_root / "tmp" / "subagents" / _fallback_scope("a", "default", "t1")
    assert lane.is_dir()
    shutil.rmtree(lane)

    third = await backend.run("ping", task_id="t1", workspace=home, executor=None)

    assert "new empty directory" in third, "a remade lane must be announced again, as empty"
    assert str(data_root) not in third


@pytest.mark.asyncio
async def test_close_all_abandons_a_connection_whose_close_hangs() -> None:
    """One stuck close must not hold the others, or the shutdown behind them.

    `AcpClient.close` gathers the connection's answer tasks, and a handler that
    ignores its cancellation blocks that gather for as long as its own request
    runs -- which used to be however long the sub-agent's in-flight provider
    call still had to go.
    """
    from raven.acp_client import pool as pool_mod

    pool = pool_mod.AcpConnectionPool()
    released = asyncio.Event()
    closed: list[str] = []

    class _Client:
        def __init__(self, name: str, hangs: bool) -> None:
            self._name = name
            self._hangs = hangs

        async def close(self) -> None:
            if self._hangs:
                await released.wait()
            closed.append(self._name)

    for name, hangs in (("stuck", True), ("clean", False)):
        # The loop is part of the slot now: a connection is closed by the loop
        # that owns it, and this one is owned by the loop that runs this test.
        pool._connections[name] = {"": SimpleNamespace(client=_Client(name, hangs), loop=asyncio.get_running_loop())}

    monkeypatch_timeout = 0.05
    with patch.object(pool_mod, "_CLOSE_TIMEOUT_S", monkeypatch_timeout):
        started = time.monotonic()
        await pool.close_all()
        elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert closed == ["clean"]
    assert pool._connections == {}
    released.set()


# ---- session models --------------------------------------------------------


async def test_a_model_reaches_the_session_before_it_is_prompted(tmp_path: Path) -> None:
    """The channel is ``session/set_config_option`` with ``configId: "model"``.
    ``session/set_model`` is not in the stable schema, and an agent waiting for
    it would never be asked to switch."""
    cfg = stub_config("modeller")
    backend = build_third_party_backend(cfg)

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_model="stub:model-b")

    connection = await get_pool().acquire(
        name="modeller", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert reply == "pong"
    assert "session/set_config_option model=stub:model-b" in connection.client.stderr_tail()


async def test_no_model_asked_for_sends_no_frame(tmp_path: Path) -> None:
    """The agent's own choice is the right answer when nothing was requested, and
    an unrequested frame is a round trip on every single dispatch."""
    cfg = stub_config("quietmodel")
    backend = build_third_party_backend(cfg)

    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    connection = await get_pool().acquire(
        name="quietmodel", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert "session/set_config_option" not in connection.client.stderr_tail()


async def test_an_effort_reaches_the_session_before_it_is_prompted(tmp_path: Path) -> None:
    """The reasoning effort is its own option: the agent names the id
    (``effort`` here), and the value goes through session/set_config_option
    beside the model rather than as a suffix on the model id."""
    cfg = stub_config("effortful")
    backend = build_third_party_backend(cfg)

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_effort="high")

    connection = await get_pool().acquire(
        name="effortful", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert reply == "pong"
    assert "session/set_config_option effort=high" in connection.client.stderr_tail()


async def test_clearing_an_effort_puts_the_session_back_on_the_agents_own(tmp_path: Path) -> None:
    """The option takes a value and has no unset, so a cleared effort is sent
    back as the value the session opened on -- on the same remote session, which
    is the only shape the bug has."""
    cfg = stub_config("cleareffort")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="cleareffort",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("cleareffort", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    key = {"workspace": tmp_path, "executor": None, "session_key": "s", "instance": "h1"}

    await backend.run("ping", task_id="t1", session_effort="high", **key)
    await backend.run("ping", task_id="t2", **key)

    connection = await get_pool().acquire(
        name="cleareffort", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "effort=" in ln]
    assert any("effort=high" in ln for ln in frames), "the switch"
    assert frames[-1].endswith("effort=default"), f"the restore, got {frames!r}"


async def test_clearing_an_effort_survives_a_backend_replacement(tmp_path: Path) -> None:
    """A config change hot-applies the table and replaces every backend instance.

    The session outlives that replacement, so the baseline and the pushed value
    have to live somewhere other than the instance: a fresh backend that only
    trusts its own empty ``pushed`` never sends the session back, and a live
    direct chat keeps the effort the row just cleared."""
    cfg = stub_config("cleareffort2")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    snapshot = _snapshot("cleareffort2", cfg, can_resume=True, can_load=True)
    key = {"workspace": tmp_path, "executor": None, "session_key": "s", "instance": "h1"}

    first = AcpAgentBackend(
        name="cleareffort2",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=snapshot,
        registry=registry,
    )
    await first.run("ping", task_id="t1", session_effort="high", **key)

    # The hot-applied replacement, sharing only the session registry.
    second = AcpAgentBackend(
        name="cleareffort2",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=snapshot,
        registry=registry,
    )
    await second.run("ping", task_id="t2", **key)

    connection = await get_pool().acquire(
        name="cleareffort2", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "effort=" in ln]
    assert any("effort=high" in ln for ln in frames), "the switch"
    assert frames[-1].endswith("effort=default"), f"the restore, got {frames!r}"


def _own_backend(cfg: Any) -> AcpAgentBackend:
    """A row of raven's own: the same build as the roster's, with a handshake that named raven."""
    return AcpAgentBackend(
        name=cfg.name,
        command=cfg.command,
        env=dict(cfg.env),
        ready_timeout_ms=cfg.ready_timeout_ms,
        snapshot=replace(_snapshot(cfg.name, cfg, can_resume=False), agent_name="raven"),
    )


_PARENT = {"RAVEN_PARENT_MODEL": "model-b", "RAVEN_PARENT_PROVIDER": "stub"}


async def _parent_bound_connection(cfg: Any, tmp_path: Path) -> Any:
    """The connection a run under the parent binding above was served from.

    The pool keys a connection on its binding, so reading the frames of that
    run means asking for the same binding; a bare acquire would launch a second,
    silent process."""
    return await get_pool().acquire(
        name=cfg.name, command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), binding=_PARENT, ready_timeout_s=15.0
    )


async def test_one_of_ravens_own_with_no_pin_is_put_on_the_parents_binding(tmp_path: Path) -> None:
    """The row reads "follows the main Raven" while it carries no pin, and the
    launch binding makes a fresh worker do so. A resumed session does not: it
    keeps whatever it was last put on. So the parent's binding is said to the
    session itself on every route in, as `<slug>/<id>`, the value the child's
    own selector takes. (The stub refuses that spelling, which is fine here:
    the frame is logged on entry, and a refused switch still runs the task.)"""
    cfg = stub_config("ownfollow")
    backend = _own_backend(cfg)

    reply = await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        provider=SimpleNamespace(provider_name="stub"),
        model="model-b",
    )

    connection = await _parent_bound_connection(cfg, tmp_path)
    assert reply == "pong"
    assert "session/set_config_option model=stub/model-b" in connection.client.stderr_tail()


async def test_a_product_on_its_own_key_is_not_moved_onto_the_parents_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason this is a refusal and not a no-op: a product files its own key
    under a vendor section (Raven-Research uses `providers.openrouter`), so when
    the host is on that vendor too the switch SUCCEEDS -- the child answers on
    the host's model, billed to the product's key, off the model its folder was
    configured to run. The listing already says such a row manages its own
    model; the dispatch has to agree."""
    from raven.agent.subagent import vendored_agents as va

    root = tmp_path / "agents"
    folder = root / "raven-ownkey"
    folder.mkdir(parents=True)
    (folder / "subagent.json").write_text(
        json.dumps({"name": "ownkey", "kind": "acp", "description": "d", "command": "x"}), encoding="utf-8"
    )
    (folder / ".env").write_text("OWNKEY_API_KEY=sk-its-own\n", encoding="utf-8")
    monkeypatch.setattr(va, "agents_root", lambda: root)
    monkeypatch.delenv("OWNKEY_API_KEY", raising=False)

    cfg = stub_config("ownkey")
    backend = _own_backend(cfg)

    await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        provider=SimpleNamespace(provider_name="stub"),
        model="model-b",
    )

    assert "session/set_config_option" not in (await _parent_bound_connection(cfg, tmp_path)).client.stderr_tail()


async def test_a_pin_on_one_of_ravens_own_outranks_the_parents_binding(tmp_path: Path) -> None:
    cfg = stub_config("ownpinned")
    backend = _own_backend(cfg)

    await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        provider=SimpleNamespace(provider_name="stub"),
        model="model-b",
        session_model="stub:model-a",
    )

    frames = [
        ln
        for ln in (await _parent_bound_connection(cfg, tmp_path)).client.stderr_tail(4000).splitlines()
        if "set_config_option" in ln
    ]
    assert frames == ["stub: session/set_config_option model=stub:model-a"]


async def test_a_parent_provider_with_no_slug_leaves_the_launch_binding_to_speak(tmp_path: Path) -> None:
    """Nothing to route by, so nothing is pushed: a value with no slug is a
    refusal on every turn, and the launch binding already carries the model."""
    cfg = stub_config("ownnoslug")
    backend = _own_backend(cfg)

    await backend.run(
        "ping", task_id="t1", workspace=tmp_path, executor=None, provider=SimpleNamespace(), model="model-b"
    )

    connection = await get_pool().acquire(
        name=cfg.name,
        command=cfg.command,
        cwd=str(tmp_path),
        env=dict(cfg.env),
        binding={"RAVEN_PARENT_MODEL": "model-b"},
        ready_timeout_s=15.0,
    )
    assert "session/set_config_option" not in connection.client.stderr_tail()


async def test_a_third_party_under_a_parent_binding_is_left_on_its_own_model(tmp_path: Path) -> None:
    """The parent's model is not one of a third party's choices; the frame would
    be refused on every dispatch, and its own default is the right answer."""
    cfg = stub_config("thirdfollow")
    backend = build_third_party_backend(cfg)

    await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        provider=SimpleNamespace(provider_name="stub"),
        model="model-b",
    )

    assert "session/set_config_option" not in (await _parent_bound_connection(cfg, tmp_path)).client.stderr_tail()


async def test_clearing_a_model_puts_the_session_back_on_the_agents_own(tmp_path: Path) -> None:
    """The option takes a value and has no "unset", so dropping the host's record
    restores nothing on its own: the session keeps answering on whatever it was
    last told while every surface reports the agent's own. The way back is to
    send the session's own baseline again."""
    cfg = stub_config("clearmodel")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="clearmodel",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("clearmodel", cfg, can_resume=True, can_load=True),
        registry=registry,
    )

    # One handle, so the second turn resumes the SAME remote session -- which is
    # the only shape this bug has. A fresh session is already on the agent's own
    # model and needs no restoring.
    await backend.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        session_key="s",
        instance="h1",
        session_model="stub:model-b",
    )
    # Then the reader picks "the agent's own", which reaches the backend as no
    # model at all -- the same shape a dispatch that never asked for one has.
    await backend.run("ping", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h1")

    connection = await get_pool().acquire(
        name="clearmodel", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "set_config_option" in ln]
    assert any("model=stub:model-b" in ln for ln in frames), "the switch"
    # The stub opens every session on model-a, so that is the baseline to restore.
    assert frames[-1].endswith("model=stub:model-a"), f"the restore, got {frames!r}"


async def test_clearing_a_model_survives_a_backend_replacement(tmp_path: Path) -> None:
    """A hot apply replaces every backend instance, and the picker's own menu
    refresh triggers one. The model record has to outlive the replacement, as
    the effort record already does -- otherwise the clear finds nothing pushed
    and sends no restore, while every surface reports the agent's own."""
    cfg = stub_config("rebuild")
    registry = InstanceRegistry(path=tmp_path / "instances.json")

    def build() -> AcpAgentBackend:
        return AcpAgentBackend(
            name="rebuild",
            command=cfg.command,
            env=dict(cfg.env),
            snapshot=_snapshot("rebuild", cfg, can_resume=True, can_load=True),
            registry=registry,
        )

    first = build()
    await first.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        session_key="s",
        instance="h1",
        session_model="stub:model-b",
    )
    # What registry.apply does on a config change: a fresh backend over the same
    # pooled connection, resuming the same session.
    second = build()
    await second.run("ping", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h1")

    connection = await get_pool().acquire(
        name="rebuild", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "set_config_option" in ln]
    # The stub opens every session on model-a, so that is the baseline to restore.
    assert frames[-1].endswith("model=stub:model-a"), f"the restore, got {frames!r}"


async def test_a_session_nothing_can_resume_leaves_no_record_behind(tmp_path: Path) -> None:
    """Each session's model, effort and mode records are held per pool slot so
    a backend replacement cannot lose them, and a slot lives as long as the
    agent does. A session no route can reach again -- every turn of a stateless
    agent -- has to take its record with it, or the slot carries one per spawn
    for its whole life. A session an instance can resume
    keeps its record: the clear on its next turn is what reads it."""
    once = stub_config("oneshot")
    stateless = AcpAgentBackend(
        name="oneshot",
        command=once.command,
        env=dict(once.env),
        snapshot=_snapshot("oneshot", once, can_resume=False),
        registry=InstanceRegistry(path=tmp_path / "once.json"),
    )
    for task_id in ("t1", "t2", "t3"):
        await stateless.run("ping", task_id=task_id, workspace=tmp_path, executor=None, session_model="stub:model-b")
    connection = await get_pool().acquire(
        name="oneshot", command=once.command, cwd=str(tmp_path), env=dict(once.env), ready_timeout_s=15.0
    )
    assert not _records_of(connection.client), "no record outlives a session nothing can resume"

    kept = stub_config("kept")
    stateful = AcpAgentBackend(
        name="kept",
        command=kept.command,
        env=dict(kept.env),
        snapshot=_snapshot("kept", kept, can_resume=True, can_load=True),
        registry=InstanceRegistry(path=tmp_path / "kept.json"),
    )
    await stateful.run(
        "ping",
        task_id="t4",
        workspace=tmp_path,
        executor=None,
        session_key="s",
        instance="h1",
        session_model="stub:model-b",
    )
    connection = await get_pool().acquire(
        name="kept", command=kept.command, cwd=str(tmp_path), env=dict(kept.env), ready_timeout_s=15.0
    )
    records = _records_of(connection.client) or {}
    assert [state.model_pushed for state in records.values()] == ["stub:model-b"], "the resumable one is kept"


@pytest.mark.parametrize(
    ("mode", "cancel", "stateful", "kept"),
    [
        ("kimi_refuses", False, False, 0),
        ("kimi_refuses", False, True, 0),
        ("cancel_aware", True, False, 0),
        ("cancel_aware", True, True, 1),
        ("cancel_deaf", True, True, 0),
    ],
)
async def test_a_turn_that_ends_without_an_answer_keeps_a_record_only_for_a_bound_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, cancel: bool, stateful: bool, kept: int
) -> None:
    """The same rule on the turns that never reach the booking: a prompt the agent
    refused, and a cancel. A first turn that failed bound nothing, so its session
    goes; a cancelled first turn of a resumable agent is bound on the cancel, so
    its session stays -- unless the cancel never settled, which unbinds it."""
    from raven.acp_client import client as client_mod

    monkeypatch.setattr(client_mod, "_CANCEL_SETTLE_S", 0.3)
    cfg = stub_config(f"{mode}{int(stateful)}", mode=mode)
    backend = AcpAgentBackend(
        name=cfg.name,
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot(cfg.name, cfg, can_resume=stateful, can_load=stateful),
        registry=InstanceRegistry(path=tmp_path / "instances.json"),
    )
    turn = asyncio.create_task(
        backend.run(
            "ping",
            task_id="t1",
            workspace=tmp_path,
            executor=None,
            session_key="s",
            instance="h1",
            session_model="stub:model-b",
        )
    )
    if cancel:
        await asyncio.sleep(0.8)
        turn.cancel()
    with pytest.raises(BaseException):  # noqa: B017 - a refusal or a cancel, either ends the turn
        await turn

    connection = await get_pool().acquire(
        name=cfg.name, command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert len(_records_of(connection.client) or {}) == kept


@pytest.mark.parametrize(
    ("first", "restore"),
    [
        ({"session_model": "stub:model-b"}, "model=stub:model-a"),
        ({"session_effort": "high"}, "effort=default"),
    ],
)
async def test_a_cleared_pin_is_sent_back_after_the_pool_closes_the_idle_agent(
    tmp_path: Path, first: dict[str, str], restore: str
) -> None:
    """The pool closes an idle agent that can reload its sessions, and the
    instance's next turn reopens the same session with ``session/load`` in a new
    process. The record of what this host pushed has to outlive that process,
    or a cleared pin finds nothing pushed and is never sent back -- and an agent
    that keeps a session's settings across a reload runs on the cleared pin."""
    cfg = stub_config("idleclose")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="idleclose",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("idleclose", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="h1", **first)
    bound = await registry.lookup("s", "idleclose", "h1", kind="acp")
    assert await get_pool().close_idle(0.0) == ["idleclose"]

    await backend.run("ping", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h1")

    assert await registry.lookup("s", "idleclose", "h1", kind="acp") == bound, "the second turn resumed it"
    connection = await get_pool().acquire(
        name="idleclose", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "set_config_option" in ln]
    assert frames and frames[-1].endswith(restore), f"the restore on the new process, got {frames!r}"


async def test_a_resume_only_instance_keeps_its_session_on_one_process_and_across_two(tmp_path: Path) -> None:
    """One handle, three turns, the session it opened on the first carried by all three.

    The second turn runs on the process that opened the session, which refuses
    to resume what it already holds; the third runs on a fresh process after the
    pool closed the idle one, which resumes it. Any turn that opened a session of
    its own instead -- a refused resume read as a pruned id, an idle agent the
    pool would not close, a stateless reading of the snapshot -- moves the
    handle's binding off the first session."""
    cfg = stub_config("resumer", mode="resume_only")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="resumer",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("resumer", cfg, can_resume=True),
        registry=registry,
    )

    async def turn(task_id: str) -> str | None:
        await backend.run("ping", task_id=task_id, workspace=tmp_path, executor=None, session_key="s", instance="h1")
        return await registry.lookup("s", "resumer", "h1", kind="acp")

    first = await turn("t1")
    assert first is not None
    assert await turn("t2") == first, "the same process kept the session it holds"
    assert await get_pool().close_idle(0.0) == ["resumer"]
    assert await turn("t3") == first, "a fresh process resumed it"

    connection = await get_pool().acquire(
        name="resumer", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    resumed = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "session/resume" in ln]
    assert resumed == [f"stub: session/resume {first}"]


async def test_an_adopted_connections_session_record_outlives_the_idle_close(tmp_path: Path) -> None:
    """A run picked up from a registered machine adopts the agent still running
    there, and that connection serves the name's later dispatches. The pool
    closes an idle agent that can reload its sessions, so the record of what
    this host pushed has to outlive the process exactly as it does for a
    connection the pool launched -- they fill the same slot.

    Adopted clients were given no slot, so their records stayed per client and
    the idle close took them: a clear on the next turn found nothing pushed and
    sent nothing back.
    """
    from tests.test_acp_client_resume import _Pipe

    cfg = stub_config("adopted")
    pipe = _Pipe()
    adopted, _held = await get_pool().adopt(
        name="adopted",
        endpoint=pipe,
        initialize={"agentCapabilities": {"loadSession": True}},
        launch="k",
        config="c",
        next_id=1,
        cwd=str(tmp_path),
    )
    state = _session_state(adopted.client, "s1")
    state.model_baseline, state.model_pushed = "stub:model-a", "stub:model-b"
    assert await get_pool().close_idle(0.0) == ["adopted"]

    connection = await get_pool().acquire(
        name="adopted", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )

    assert _session_state(connection.client, "s1").model_pushed == "stub:model-b", (
        "the next turn reads the record the adopted connection wrote; without it a clear sends nothing"
    )


async def test_a_fresh_session_starts_on_an_empty_record_whatever_its_id() -> None:
    """Session ids are numbered per process, so a process started after another
    can hand out an id the earlier one used. A new session has pushed nothing:
    a record left under its id belongs to a session that is gone, and clearing
    on it would send that session's baseline to this one."""
    sent: list[tuple[str, dict]] = []

    class _Client:
        async def request(self, method: str, params: dict, *, timeout: float) -> dict:
            sent.append((method, params))
            if method == "session/new":
                return {"sessionId": "s1"}
            return {}

    client = _Client()
    stale = _session_state(client, "s1")
    stale.model_baseline, stale.model_pushed = "prov/old-base", "prov/old-pin"
    stale.option, stale.baseline, stale.pushed = "effort", "low", "max"
    backend = AcpAgentBackend(name="fresh", command="unused")

    await backend._open_session(
        client, cwd="/tmp", skey="s", handle="h1", budget=1, mcp_servers=[], session_model=None, session_effort=None
    )

    assert [method for method, _ in sent] == ["session/new"], "nothing of the earlier session is sent back"
    assert (_session_state(client, "s1").model_pushed, _session_state(client, "s1").pushed) == ("", "")


async def test_a_picker_refresh_that_recomposes_the_table_keeps_the_model_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order the UI produces: open a session, move its instance model, let the
    picker's own refresh recompose the agent table, then clear.

    The refresh is the hot-apply path the picker triggers, and a recompose
    replaces every backend instance. The model record has to outlive that
    replacement, or the clear finds nothing pushed and sends no restore while
    every surface reports the agent's own."""
    from raven.agent.subagent.registry import AgentRegistry
    from raven.rpc.methods import subagents as subagents_mod

    cfg = stub_config("pickerrefresh")
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "subagents": {
                    "agents": [
                        {
                            "name": cfg.name,
                            "kind": "acp",
                            "command": cfg.command,
                            "env": dict(cfg.env),
                            "readyTimeoutMs": cfg.ready_timeout_ms,
                            "enabled": True,
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr(subagents_mod, "get_config_path", lambda: path)
    instances = InstanceRegistry(path=tmp_path / "instances.json")
    monkeypatch.setattr("raven.acp_client.acp_agent.get_registry", lambda: instances)

    def snapshot_for(measured_cfg, *, measured_at_ms, can_steer, models):
        return CapabilitySnapshot(
            agent=measured_cfg.name,
            fingerprint=snapshot_fingerprint(measured_cfg),
            status="ready",
            detail="",
            measured_at_ms=measured_at_ms,
            can_load=True,
            can_steer=can_steer,
            model_choices=tuple(AcpModelChoice(value=value, name=value, group="") for value in models),
        )

    # The first backend needs a resumable snapshot to commit the session it
    # opens; the store starts empty in a real picker flow, which would make the
    # later lookup miss for a reason that is not this finding.
    SnapshotStore().record(snapshot_for(cfg, measured_at_ms=0, can_steer=False, models=("stub:model-a",)))

    async def fake_record(measured_cfg):
        # A capability the stored row does not have, so the read does recompose
        # the table rather than taking the no-change path.
        snapshot = snapshot_for(measured_cfg, measured_at_ms=1, can_steer=True, models=("stub:model-a",))
        SnapshotStore().record(snapshot)
        return snapshot

    monkeypatch.setattr(subagents_mod, "record_capabilities", fake_record)

    registry = AgentRegistry()
    registry.apply([cfg])
    first = registry.backend(cfg.name)
    assert first is not None

    # One handle, so the later turn resumes the SAME remote session.
    await first.run(
        "ping",
        task_id="t1",
        workspace=tmp_path,
        executor=None,
        session_key="s",
        instance="h1",
        session_model="stub:model-b",
    )

    class _Loop:
        def apply_agents(self, configs: list) -> None:
            registry.apply(configs)

    out = await subagents_mod.subagents_refresh_models(
        {"name": cfg.name, "source": "config", "force": True}, agent_loop_factory=lambda: _Loop()
    )
    assert out["ok"] is True
    second = registry.backend(cfg.name)
    assert second is not first, "the picker's refresh is the path that replaces the backend"

    await second.run("ping", task_id="t2", workspace=tmp_path, executor=None, session_key="s", instance="h1")

    connection = await get_pool().acquire(
        name=cfg.name, command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(4000).splitlines() if "set_config_option" in ln]
    assert any("model=stub:model-b" in ln for ln in frames), "the switch"
    # The stub opens every session on model-a, so that is the baseline to restore.
    assert frames[-1].endswith("model=stub:model-a"), f"the restore, got {frames!r}"


async def test_a_refused_restore_is_retried_rather_than_recorded_as_done(tmp_path: Path) -> None:
    """A refusal must leave this host's record of the session untouched.

    Forgetting the switch on a refused clear is the worst of both: the session
    stays on the override, nothing is left saying so, and every later turn with
    no override returns early -- so it is never retried and the control and the
    session disagree for good.
    """
    cfg = stub_config("refuser", mode="refuse_restore")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="refuser",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("refuser", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    key = {"workspace": tmp_path, "executor": None, "session_key": "s", "instance": "h1"}

    await backend.run("ping", task_id="t1", session_model="stub:model-b", **key)
    # The clear: the agent refuses to go back.
    await backend.run("ping", task_id="t2", **key)
    # And a third turn, still with no override, must try again rather than give up.
    await backend.run("ping", task_id="t3", **key)

    connection = await get_pool().acquire(
        name="refuser", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    restores = [ln for ln in connection.client.stderr_tail(6000).splitlines() if "model=stub:model-a" in ln]
    assert len(restores) == 2, f"the refused restore must be retried, saw {len(restores)}"


async def test_a_refused_switch_is_not_recorded_as_a_move(tmp_path: Path) -> None:
    """The mirror: a set the agent would not take must not leave this host
    believing it moved the session, or a later clear sends a restore to undo
    something that never happened."""
    cfg = stub_config("norefuse", mode="no_models")
    registry = InstanceRegistry(path=tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="norefuse",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("norefuse", cfg, can_resume=True, can_load=True),
        registry=registry,
    )
    key = {"workspace": tmp_path, "executor": None, "session_key": "s", "instance": "h1"}

    await backend.run("ping", task_id="t1", session_model="stub:model-b", **key)
    await backend.run("ping", task_id="t2", **key)

    connection = await get_pool().acquire(
        name="norefuse", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    frames = [ln for ln in connection.client.stderr_tail(6000).splitlines() if "set_config_option" in ln]
    assert not any("model=stub:model-a" in ln for ln in frames), (
        f"nothing was moved, so nothing may be restored; saw {frames!r}"
    )


async def test_an_untouched_session_is_never_reset(tmp_path: Path) -> None:
    """Restoring is for undoing this host's own move. A session it never touched
    is already on the agent's choice, and a frame saying so is a round trip on
    every dispatch that never asked for anything."""
    cfg = stub_config("nevertouched")
    backend = build_third_party_backend(cfg)

    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)
    await backend.run("ping", task_id="t2", workspace=tmp_path, executor=None)

    connection = await get_pool().acquire(
        name="nevertouched", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert "session/set_config_option" not in connection.client.stderr_tail()


async def test_an_agent_that_serves_no_model_option_still_runs_the_task(tmp_path: Path) -> None:
    """Refusing the option is not a reason to fail a task: running it on the
    agent's own model is a better outcome than not running it at all."""
    cfg = stub_config("nomodels", mode="no_models")
    backend = build_third_party_backend(cfg)

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_model="stub:model-b")

    assert reply == "pong"


async def test_a_model_the_agent_will_not_write_still_runs_the_task(tmp_path: Path) -> None:
    """The runtime's own refusal travels with its own code (-32011) rather than
    as an internal error, and it is still not fatal here: the task runs on what
    the agent already had."""
    cfg = stub_config("refusemodel")
    backend = build_third_party_backend(cfg)

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, session_model="stub:model-never")

    assert reply == "pong"


async def test_a_refused_model_is_said_once_per_value_not_once_per_turn(tmp_path: Path) -> None:
    """The push is re-asserted on every route into a session and on every
    session a spawn opens, so a permanent refusal would otherwise be a warning
    per turn for as long as the row keeps the pick. One line per value; the
    rest at debug."""
    cfg = stub_config("refuseonce")
    backend = build_third_party_backend(cfg)

    with _loguru_capture("WARNING") as said:
        for task_id in ("t1", "t2", "t3"):
            await backend.run(
                "ping", task_id=task_id, workspace=tmp_path, executor=None, session_model="stub:model-never"
            )

    refusals = [ln for ln in said if "would not take model 'stub:model-never'" in ln]
    assert len(refusals) == 1, refusals


# ---- session modes ---------------------------------------------------------


async def test_a_mode_reaches_the_session_before_it_is_prompted(tmp_path: Path) -> None:
    cfg = stub_config("moder")
    backend = build_third_party_backend(cfg)

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, mode="deep")

    # After the run, and with the launch args the backend itself used: the pool
    # slots by (binding, cwd, loop), so acquiring with a different cwd opens a
    # fresh connection whose stderr is empty instead of returning this one.
    connection = await get_pool().acquire(
        name="moder", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert reply == "pong"
    assert "session/set_mode deep" in connection.client.stderr_tail()


async def test_no_mode_asked_for_sends_no_frame(tmp_path: Path) -> None:
    """The agent's own default is the right answer when nothing was requested,
    and an unrequested frame is a round trip on every single dispatch."""
    cfg = stub_config("quiet")
    backend = build_third_party_backend(cfg)

    await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    connection = await get_pool().acquire(
        name="quiet", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert "session/set_mode" not in connection.client.stderr_tail()


async def test_an_agent_that_serves_no_modes_still_runs_the_task(tmp_path: Path) -> None:
    """Method-not-found is not a reason to fail a task: running it on the
    agent's default is a better outcome than not running it at all."""
    backend = build_third_party_backend(stub_config("old", mode="no_modes"))

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, mode="deep")

    assert reply == "pong"


async def test_a_mode_the_agent_refuses_still_runs_the_task(tmp_path: Path) -> None:
    backend = build_third_party_backend(stub_config("picky"))

    reply = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None, mode="turbo")

    assert reply == "pong"


# --- the prompt response's _meta, kept on the run record -------------------------


async def test_the_prompt_responses_meta_lands_on_the_run_record(tmp_path: Path) -> None:
    """Whatever the agent attaches to its prompt response under ``_meta`` (the
    field ACP reserves for an agent's own metadata) is kept on the run record
    as ``acp_response_meta``, verbatim and namespaced as the agent sent it --
    the host reads none of it, so a product's report reaches the run's
    meta.json without the host knowing the product."""
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="meta"))
    with activity.collecting() as did:
        assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    expected = {"vendor.report": {"status": "ready", "count": 2}, "vendor.flag": True}
    assert did.response_meta == expected
    assert did.as_meta()["acp_response_meta"] == expected


async def test_a_prompt_response_without_meta_leaves_the_record_without_the_key(tmp_path: Path) -> None:
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="ok"))
    with activity.collecting() as did:
        assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    assert did.response_meta == {}
    assert "acp_response_meta" not in did.as_meta()


def test_note_response_meta_keeps_only_a_table_and_replaces_rather_than_merges() -> None:
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        activity.note_response_meta("not-a-table")
        assert did.response_meta == {}
        activity.note_response_meta({"a": 1})
        activity.note_response_meta({"b": 2})
        assert did.response_meta == {"b": 2}
        activity.note_response_meta(None)
        assert did.response_meta == {"b": 2}, "None is 'nothing said', not 'forget it'"


async def test_a_resumed_session_is_put_back_in_its_mode(tmp_path: Path, monkeypatch) -> None:
    """The agent holds the mode in memory keyed by session id, so it does not
    survive a restart of the agent process -- and the pool relaunches that
    process whenever the launch key changes. Re-asserting on the load route is
    what keeps a resumed task from silently running on the agent's default."""
    from raven.rpc.methods import instances as instances_rpc

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "resumer", "work", "stub-session-1", kind="acp")
    monkeypatch.setattr(instances_rpc, "get_registry", lambda: registry)

    cfg = stub_config("resumer")
    backend = build_third_party_backend(cfg)
    backend._registry = registry

    await backend.run(
        "ping", task_id="t1", workspace=tmp_path, executor=None, session_key="s", instance="work", mode="fast"
    )

    connection = await get_pool().acquire(
        name="resumer", command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env), ready_timeout_s=15.0
    )
    assert "session/set_mode fast" in connection.client.stderr_tail()


async def test_a_turn_that_ends_on_a_failed_call_is_not_reported_as_an_answer() -> None:
    """The shape a real dispatch produced: a plan, a call, a rejection, silence.

    The agent said what it was about to do, its only tool call was refused for a
    malformed argument, and it said nothing after. `text` then holds the plan,
    which was handed back as the run's result and recorded as a completed run.
    The collector has to be able to say that no answer was produced, and to
    carry the two things a caller could act on: which call, and what it said.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "I will make you a PPT. First, let me initialise the task state."},
        }
    )
    # The frames a real dispatch sent, `kind` and `_meta` included: without them
    # the dialect names the call after its kind and the assertion below would be
    # measuring the fixture rather than the transport.
    await feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "t1",
            "title": "update_task_state",
            "kind": "other",
            "status": "in_progress",
            "_meta": {"raven.toolName": "update_task_state"},
        }
    )
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Error: operations should be array"}}],
        }
    )
    await feed({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "let me retry"}})

    assert col.text, "the premise: the turn did say something"
    assert col.closing_text == "", "and said nothing after its call"
    failed = col.failed_call_without_answer
    assert failed is not None
    named, detail = failed
    # The call's name alone. Its `label` pairs the name with its subject, which
    # for a call whose only subject is its own title reads as the title twice.
    assert named == "update_task_state"
    assert "operations should be array" in detail


async def test_a_turn_that_ends_on_a_call_that_worked_is_left_alone() -> None:
    """Ending on a successful call and saying nothing is a real outcome.

    `closing_text` is empty for this too, which is why the outcome cannot be
    read off that alone -- the call's own result is what separates the two.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "writing the file"}})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "write_file"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})

    assert col.closing_text == ""
    assert col.failed_call_without_answer is None


async def test_a_failed_call_the_agent_explained_is_the_agents_own_answer() -> None:
    """An agent that says why it could not proceed has answered.

    Its words are the reply, and replacing them with raven's own sentence would
    throw away the better explanation of the two.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "update_task_state"})
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Error: bad shape"}}],
        }
    )
    await feed(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "I cannot plan this task; the tool rejected my arguments."},
        }
    )

    assert col.failed_call_without_answer is None
    assert "I cannot plan this task" in col.closing_text


async def test_a_call_with_no_verdict_is_not_called_a_failure() -> None:
    """No `tool_call_update` means nobody said how it went.

    Unknown is not failed, and reporting a run as answerless on a call whose
    outcome was never published would fail runs for a transport's silence.

    The shape matters: an earlier call that DID fail sits behind this one, so a
    walk that does not stop at the unresolved call reaches that older failure
    and blames this turn for it. A trailing call with nothing behind it passes
    either way and would have measured nothing.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "starting"}})
    await feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "t1",
            "title": "first",
            "kind": "other",
            "_meta": {"raven.toolName": "first"},
        }
    )
    await feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Error: nope"}}],
        }
    )
    # The turn then opens a second call and ends without its verdict.
    await feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "t2",
            "title": "second",
            "kind": "other",
            "_meta": {"raven.toolName": "second"},
        }
    )

    assert col.failed_call_without_answer is None


async def test_a_session_open_timeout_during_a_turn_reports_possible_contention(tmp_path: Path) -> None:
    from raven.acp_client.protocol import AcpBusyError, AcpTimeoutError

    cfg = stub_config("a")
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=False),
        registry=InstanceRegistry(path=tmp_path / "instances.json"),
    )

    class _BusyClient:
        prompting = True

        async def request(self, method: str, params: dict[str, Any], *, timeout: float):
            raise AcpTimeoutError(f"acp agent 'a': {method} timed out after {timeout}s")

    with pytest.raises(AcpBusyError) as exc:
        await backend._open_session(_BusyClient(), cwd=str(tmp_path), skey="s", handle="w", budget=5, mcp_servers=[])
    message = str(exc.value)
    assert "session/new timed out after 5s with a turn still pending" in message
    assert "may be busy" in message
    assert "Wait for the turn to end before re-dispatching" in message
    assert "check the agent logs and connection" in message


async def test_a_session_open_timeout_with_no_turn_in_flight_drops_the_connection(tmp_path: Path) -> None:
    """No pending prompt means the silence is not queueing -- the agent really
    did not answer. The connection is dropped on the spot, so a retry launches
    a fresh process instead of waiting out the same budget against the same
    silence (measured 2026-09-02: three opens in a row died on one wedged
    process because nothing ever gave up on it)."""
    from raven.acp_client.protocol import AcpTimeoutError

    cfg = stub_config("a")
    dropped: list[tuple[str, Any]] = []

    class _Pool:
        async def drop(self, name: str, *, client: Any) -> None:
            dropped.append((name, client))

    # Handed in rather than patched over the module: the backend takes the pool
    # it serves turns from, so the drop is asserted on the one this backend was
    # actually given -- which for a caller running on a pool of its own (see
    # ``ping_agent``) is the only one it may touch.
    backend = AcpAgentBackend(
        name="a",
        command=cfg.command,
        env=dict(cfg.env),
        snapshot=_snapshot("a", cfg, can_resume=False),
        registry=InstanceRegistry(path=tmp_path / "instances.json"),
        pool=_Pool(),
    )

    class _DeafClient:
        prompting = False

        async def request(self, method: str, params: dict[str, Any], *, timeout: float):
            raise AcpTimeoutError(f"acp agent 'a': {method} timed out after {timeout}s")

    client = _DeafClient()
    with pytest.raises(AcpTimeoutError, match="fresh agent process"):
        await backend._open_session(client, cwd=str(tmp_path), skey="s", handle="w", budget=5, mcp_servers=[])
    assert dropped == [("a", client)], "the silent connection must not stay in the pool for the retry to hit"


async def test_a_session_open_timeout_keeps_the_other_binding_running(tmp_path: Path) -> None:
    from raven.acp_client.protocol import STEER_METHOD, AcpTimeoutError

    worker = tmp_path / "worker.py"
    worker.write_text(
        "import os, runpy\n"
        "os.environ['ACP_STUB_MODE'] = "
        "'steerable' if os.environ['RAVEN_PARENT_MODEL'] == 'healthy' else 'wedged'\n"
        f"runpy.run_path({str(_STUB)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    backend = AcpAgentBackend(
        name="a",
        command=f"{command_quote(sys.executable)} {command_quote(str(worker))}",
        ready_timeout_ms=1000,
    )
    prompting = asyncio.Event()

    async def on_delta(text: str) -> None:
        if text == "on it":
            prompting.set()

    turn = asyncio.create_task(
        backend.run("first", task_id="one", workspace=tmp_path, executor=None, model="healthy", on_delta=on_delta)
    )
    try:
        await asyncio.wait_for(prompting.wait(), timeout=10)
        (healthy,) = backend.pool.connections("a")
        with pytest.raises(AcpTimeoutError, match="session/new timed out"):
            await backend.run("second", task_id="two", workspace=tmp_path, executor=None, model="silent")

        assert backend.pool.connections("a") == [healthy]
        assert healthy.alive and healthy.client.prompting
        assert await healthy.client.request(
            STEER_METHOD, {"sessionId": "stub-session-1", "text": "finish"}, timeout=5
        ) == {"status": "injected"}
        assert "steered: finish" in await asyncio.wait_for(turn, timeout=5)
    finally:
        if not turn.done():
            turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)


def test_a_reused_connection_routes_unprompted_wakes_to_the_current_generation() -> None:
    """Generation N+1 builds a new backend over the pooled connection generation
    N opened. The resident recorder is kept (it is the connection's), but its
    sinks must be re-pointed, or a later wake reaches the drained manager."""
    from types import SimpleNamespace

    resident: dict = {}
    connection = SimpleNamespace(router=SimpleNamespace(set_resident=lambda r: resident.__setitem__("r", r)))
    cfg = stub_config("a")

    old = AcpAgentBackend(name="a", command="true", snapshot=cfg)
    old_wakes: list[str] = []
    old.bind_unprompted_announcer(lambda sk, agent, handle, text: old_wakes.append(text))
    old._ensure_unprompted_recorder(connection)

    new = AcpAgentBackend(name="a", command="true", snapshot=cfg)
    new_wakes: list[str] = []
    new.bind_unprompted_announcer(lambda sk, agent, handle, text: new_wakes.append(text))
    new._ensure_unprompted_recorder(connection)

    assert connection._raven_unprompted is resident["r"], "one resident recorder, not a second"
    resident["r"]._wake_cb("s", "h", "finished")
    assert new_wakes == ["finished"] and old_wakes == []


def test_the_pooled_recorder_is_repointed_at_the_swap_boundary_not_at_binding(monkeypatch) -> None:
    """BUILD of generation N+1 must leave N serving untouched: binding the new
    backend re-points nothing. The rewire is the manager's call at SWAP
    (`set_submit` -> `repoint_pooled_resident`), once N+1 can serve a wake."""
    from types import SimpleNamespace

    resident: dict = {}
    connection = SimpleNamespace(
        alive=True, router=SimpleNamespace(set_resident=lambda r: resident.__setitem__("r", r))
    )
    cfg = stub_config("a")
    old = AcpAgentBackend(name="a", command="true", snapshot=cfg)
    old_wakes: list[str] = []
    old.bind_unprompted_announcer(lambda sk, agent, handle, text: old_wakes.append(text))
    old._ensure_unprompted_recorder(connection)

    monkeypatch.setattr("raven.acp_client.acp_agent.get_pool", lambda: SimpleNamespace(live=lambda name: [connection]))
    new = AcpAgentBackend(name="a", command="true", snapshot=cfg)
    new_wakes: list[str] = []
    new.bind_unprompted_announcer(lambda sk, agent, handle, text: new_wakes.append(text))

    resident["r"]._wake_cb("s", "h", "during BUILD")
    assert old_wakes == ["during BUILD"] and new_wakes == [], "binding alone must leave N serving"

    new.repoint_pooled_resident()
    resident["r"]._wake_cb("s", "h", "after SWAP")
    assert new_wakes == ["after SWAP"] and old_wakes == ["during BUILD"]


async def test_usage_owner_travels_on_each_prompt_over_one_connection(trace_dir, tmp_path):
    from raven.token_wise import usage_context

    backend = build_third_party_backend(stub_config("a"))
    for session, root in (("s1", "root-a"), ("s2", "root-b")):
        with usage_context.bind(session, {"root_session_key": root, "telemetry_dir": str(tmp_path)}):
            assert (
                await backend.run("ping", task_id=session, session_key=session, workspace=tmp_path, executor=None)
                == "pong"
            )
    connection = _only_connection("a")
    rows = [json.loads(line) for line in connection.client.journal.path.read_text().splitlines()]
    prompts = [
        r["frame"]["params"]
        for r in rows
        if r.get("dir") == "out" and r.get("frame", {}).get("method") == "session/prompt"
    ]
    assert [p["_meta"]["raven.usage"]["root_session_key"] for p in prompts] == ["root-a", "root-b"]


async def test_the_collector_names_the_calls_that_failed() -> None:
    """Which of a run's calls failed was seen and then dropped.

    The frames carry it -- a ``tool_call_update`` says ``status: "failed"`` --
    and the run's account recorded only the names of the calls it made. So the
    record of a run whose calls all failed read the same as one that worked, and
    the caller reading it announced success.

    Paired back by id rather than by position: an agent may open a second call
    before the first answers, and pairing by order would then attribute each
    outcome to the wrong call.
    """
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "a", "title": "ppt_prepare", "status": "pending"})
    await feed({"sessionUpdate": "tool_call", "toolCallId": "b", "title": "ppt_brief", "status": "pending"})
    # Out of order on purpose: b answers first.
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "b", "status": "completed"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "failed"})

    # The label is whatever `tool_calls` uses -- the point is which call it names,
    # not how the name is spelled.
    assert len(col.failed_calls) == 1
    assert "ppt_prepare" in col.failed_calls[0]
    assert "ppt_brief" not in col.failed_calls[0]
    assert len(col.tool_calls) == 2


async def test_a_run_with_no_failures_names_none() -> None:
    """The other half: a clean run must report an empty list, not the calls it
    made. A tally that counts every call as a failure is worse than none."""
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    async def feed(payload: dict) -> None:
        await col("session/update", {"update": payload})

    await feed({"sessionUpdate": "tool_call", "toolCallId": "a", "title": "read", "status": "pending"})
    await feed({"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed"})

    assert col.failed_calls == []


async def test_a_result_with_no_call_behind_it_names_nothing() -> None:
    """There is nothing to name. A frame that answers a call this turn never saw
    open is a gap in what was received, and inventing a label for it would put a
    failure in the tally that no reader can trace to anything."""
    from raven.acp_client.acp_agent import _TurnCollector

    col = _TurnCollector()

    await col(
        "session/update", {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "ghost", "status": "failed"}}
    )

    assert col.failed_calls == []


async def test_a_failed_call_reaches_the_run_own_account(tmp_path: Path) -> None:
    """End to end, because the collector knowing is not the same as the record
    saying: the wiring between them is one loop, and without it the tally is
    computed and thrown away exactly as before.

    `as_meta` is asserted too -- that is the form a reader opens, and the panel
    and the announcement both read it rather than the live object.
    """
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="failed_call"))
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert len(did.tool_failures) == 1
    assert "read" in did.tool_failures[0]
    assert did.as_meta()["tool_failures"] == did.tool_failures
    # And the run still finished: this is the shape the tally exists for, not a
    # turn that died on the call.
    assert did.tool_calls


async def test_a_clean_run_writes_no_failure_key(tmp_path: Path) -> None:
    """Absent, not empty. A reader treats a missing key as "not reported", and
    writing `[]` for every clean run would put a field in every record to say
    nothing happened."""
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a"))
    with activity.collecting() as did:
        await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert did.tool_failures == []
    assert "tool_failures" not in did.as_meta()


async def test_the_protocols_max_tokens_stop_reason_records_the_output_limit(tmp_path: Path) -> None:
    """Read off the stop reason, which is the protocol's own way to say it: any
    conforming agent reports the ceiling this way, and unlike a private `_meta`
    key it is a field the documented design already acts on."""
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="output_limit"))
    with activity.collecting() as did:
        answer = await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None)

    assert answer.startswith("pong")
    assert did.output_limited is True


async def test_a_turn_that_ended_normally_records_no_output_limit(tmp_path: Path) -> None:
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="ok"))
    with activity.collecting() as did:
        assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    assert did.output_limited is False


async def test_response_meta_alone_never_records_an_output_limit(tmp_path: Path) -> None:
    """CONTEXT.md's Response Meta entry says the host reads none of it, and its
    `_Avoid_` names deciding from it. An agent-authored table must not be able
    to assert a fact the judge is shown outside the untrusted fence."""
    from raven.agent.subagent import activity

    backend = build_third_party_backend(stub_config("a", mode="meta"))
    with activity.collecting() as did:
        assert await backend.run("ping", task_id="t1", workspace=tmp_path, executor=None) == "pong"

    assert did.response_meta, "the table still reaches the record verbatim"
    assert did.output_limited is False


async def test_a_dispatch_goes_to_the_backend_s_own_pool(tmp_path: Path) -> None:
    """The pool is an argument, so a caller that must not disturb the roster can
    hand in one of its own.

    ``ping_agent`` is that caller: its workspace is a fresh temporary directory
    per call, which never matches a held connection's launch key, so on the
    shared pool every ping retires that agent's live connections before opening
    its own. Reading the field back off the backend cannot show where a turn
    actually goes -- only running one can -- so both pools answer here and the
    exception that escapes names the one that was asked.
    """

    class _Marker(Exception):
        pass

    class _Shared(Exception):
        pass

    class _Mine:
        async def acquire(self, **kwargs: Any) -> Any:
            raise _Marker

    backend = AcpAgentBackend(name="a", command="true", pool=_Mine())

    def _never() -> Any:
        raise _Shared

    with patch("raven.acp_client.acp_agent.get_pool", _never), pytest.raises(_Marker):
        await backend.run("hello", task_id="t1", workspace=tmp_path, executor=None)


async def test_the_spec_reads_a_block_without_old_text_as_a_creation_whatever_the_listing_held(tmp_path: Path) -> None:
    """codex and raven's own agent send ``oldText`` for every rewrite, so a block
    without it is the creation the spec says it is -- even when the listing saw
    the path, which happens when the agent asks permission first and announces
    the call as it runs it, so the baseline is taken with the file already
    there."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        (tmp_path / "w.md").write_text("new\n", encoding="utf-8")
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("w.md", "new\n")],
            },
        )

    assert did.files == [{"path": "w.md", "op": "add", "add": 1, "del": 0, "size": 4}]


async def test_a_permission_request_opens_the_listing_before_the_call_is_announced(tmp_path: Path) -> None:
    """An agent that asks first and announces the call as it runs it leaves the
    announce too late for a baseline; the permission frame names the call
    earlier, and a listing taken there still predates the write."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.acp_client.acp_dialects import ClaudeCodeDialect
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(dialect=ClaudeCodeDialect(), workspace=tmp_path)
        await col("session/request_permission", {"toolCall": {"toolCallId": "c1", "kind": "edit"}})
        (tmp_path / "w.md").write_text("new\n", encoding="utf-8")
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "edit"})
        await _feed(
            col,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "content": [_diff_block("w.md", "new\n")],
            },
        )

    assert did.files == [{"path": "w.md", "op": "add", "add": 1, "del": 0, "size": 4}]


async def test_a_failed_call_still_records_what_it_left_on_disk(tmp_path: Path) -> None:
    """A command that wrote a file and then exited non-zero left that file
    behind; the exit status is the agent's verdict on the call, not on the
    disk."""
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.agent.subagent import activity

    with activity.collecting() as did:
        col = _TurnCollector(workspace=tmp_path)
        await _feed(col, {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": "execute"})
        (tmp_path / "partial.txt").write_text("half\n", encoding="utf-8")
        await _feed(col, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "failed"})

    assert did.files == [{"path": "partial.txt", "op": "add", "add": 1, "del": 0, "size": 5}]


# ---- the launch digest follows an in-place upgrade -------------------------


def _legacy_launch_digest(cfg: Any) -> str:
    """The digest an acp row produced before the launcher's own identity joined it."""
    from raven.acp_client.capabilities import _LAUNCH_FIELDS, REMOTE_LAUNCH_FIELDS

    payload: dict[str, Any] = {name: getattr(cfg, name, None) for name in _LAUNCH_FIELDS}
    if getattr(cfg, "lend_keys", None):
        payload["lend_keys"] = list(cfg.lend_keys)
    for name in REMOTE_LAUNCH_FIELDS:
        if getattr(cfg, name, None):
            payload[name] = getattr(cfg, name)
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _installed(path: Path, body: str = "#!/bin/sh\n") -> Path:
    """Leave ``path`` where the launch this digest reads would find it.

    A bare command is looked up on PATH, and Windows' lookup tries only the
    ``PATHEXT`` names, never an extensionless one, so a fixture that writes
    ``opencode`` alone is invisible to ``shutil.which`` there. Beside that file
    write the ``.cmd`` shim an npm install leaves, so a bare name resolves as
    it does on a real install. A launcher that names a path (``./agent-acp``)
    still stats the extensionless file itself, which is why both forms are
    written rather than one standing in for the other. POSIX exec runs the
    extensionless file and needs no shim.
    """
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    if os.name == "nt" and not path.suffix:
        path.with_name(path.name + ".cmd").write_text("@echo off\r\n", encoding="utf-8")
    return path


def test_the_launch_digest_follows_an_in_place_upgrade(tmp_path: Path) -> None:
    """An agent upgraded where it stands keeps its command line, so the command
    alone cannot tell that what it offers may have moved with the build."""
    # Windows runs the ``.exe`` beside an extensionless name, so the fixture
    # carries the extension there and the command names that same file.
    launcher = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    exe = _installed(tmp_path / launcher)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command=str(exe))
    before = snapshot_fingerprint(cfg)

    stat = exe.stat()
    os.utime(exe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert snapshot_fingerprint(cfg) != before


def test_an_npx_digest_reads_the_pinned_version_not_a_cache_entry() -> None:
    """An npx command names the version it runs, so an upgrade is a command
    change and the cache underneath it is not this digest's business."""
    one = ThirdPartyAcpSubagentConfig(name="a", command="npx -y @scope/agent@1.2.3")
    same = ThirdPartyAcpSubagentConfig(name="a", command="npx -y @scope/agent@1.2.3")
    bumped = ThirdPartyAcpSubagentConfig(name="a", command="npx -y @scope/agent@1.2.4")

    assert snapshot_fingerprint(one) == snapshot_fingerprint(same)
    assert snapshot_fingerprint(bumped) != snapshot_fingerprint(one)


def test_a_row_on_another_machine_ignores_this_computers_binaries(tmp_path: Path) -> None:
    """The agent there is another install: digesting a local file of the same
    name would make this row's staleness depend on a machine it does not run on."""
    from raven.config import login_path

    login_path.remember(str(tmp_path))
    remote = ThirdPartyAcpSubagentConfig(name="a", command="opencode acp", machine="ravenx2")
    before = snapshot_fingerprint(remote)

    _installed(tmp_path / "opencode")

    assert snapshot_fingerprint(remote) == before
    assert snapshot_fingerprint(remote) == _legacy_launch_digest(remote)


def test_a_local_row_digests_a_binary_that_now_exists(tmp_path: Path) -> None:
    """The sibling of the test above: for a row that runs here, the file is
    exactly what has to move the digest -- an install is a new agent."""
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="opencode acp", env={"PATH": str(tmp_path)})
    before = snapshot_fingerprint(cfg)
    assert before == _legacy_launch_digest(cfg)

    _installed(tmp_path / "opencode")

    assert snapshot_fingerprint(cfg) != before


def test_a_digest_resolves_on_the_login_path_the_launch_uses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row without its own PATH is launched with the login shell's, so the
    file this digest reads has to be the one that launch would run -- not
    whichever same-named file raven's own process PATH happens to find."""
    from raven.acp_client.capabilities import _executable_identity
    from raven.config import login_path

    login_dir = tmp_path / "login"
    process_dir = tmp_path / "process"
    login_dir.mkdir()
    process_dir.mkdir()
    _installed(login_dir / "agent-acp", "#!/bin/sh\nexit 0\n")
    _installed(process_dir / "agent-acp")
    login_path.remember(str(login_dir))
    monkeypatch.setenv("PATH", str(process_dir))

    cfg = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp acp")
    on_login_path = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp acp", env={"PATH": str(login_dir)})
    on_process_path = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp acp", env={"PATH": str(process_dir)})

    assert _executable_identity(cfg) == _executable_identity(on_login_path)
    assert _executable_identity(cfg) != _executable_identity(on_process_path)


def test_a_windows_shim_is_read_where_it_stands(tmp_path: Path) -> None:
    """A .cmd shim is the file PATH resolves, and this digest reads that file
    rather than the package entry it names. Following the generated shim is not
    portable, so the limitation is accepted and pinned here: rewriting the
    entry behind an untouched shim does not move the digest, and reading the
    shim never raises."""
    shim = tmp_path / "agent-acp.cmd"
    shim.write_text('@echo off\r\nnode "%~dp0\\agent.js" %*\r\n', encoding="utf-8")
    shim.chmod(0o755)
    entry = tmp_path / "agent.js"
    entry.write_text("// v1\n", encoding="utf-8")
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp.cmd acp", env={"PATH": str(tmp_path)})

    first = snapshot_fingerprint(cfg)

    assert first == snapshot_fingerprint(cfg)
    assert first != _legacy_launch_digest(cfg)
    entry.write_text("// v2, a bigger build\n", encoding="utf-8")
    assert snapshot_fingerprint(cfg) == first


def test_rows_the_launcher_identity_cannot_read_keep_their_old_digest(tmp_path: Path) -> None:
    """The guarantee that lets this land without invalidating every stored
    snapshot: an npx row, a row on another machine, and a command nothing
    resolves all digest exactly as they did before."""
    from raven.config import login_path

    login_path.remember(str(tmp_path))
    rows = [
        ThirdPartyAcpSubagentConfig(name="a", command="npx -y @scope/agent@1.2.3"),
        ThirdPartyAcpSubagentConfig(name="a", command="opencode acp", machine="ravenx2"),
        ThirdPartyAcpSubagentConfig(name="a", command="not-installed-agent acp"),
    ]

    for row in rows:
        assert snapshot_fingerprint(row) == _legacy_launch_digest(row)


def test_an_empty_command_keeps_the_old_digest() -> None:
    """A switch-only row carries no launcher at all; it digests as it always did."""
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="")

    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


def test_a_malformed_command_keeps_the_old_digest() -> None:
    """A command this parser cannot split is not a reason to drop a snapshot."""
    cfg = ThirdPartyAcpSubagentConfig(name="a", command='"unclosed')

    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


def test_a_bare_command_with_no_captured_launch_path_keeps_the_old_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before any capture the launch PATH is unknown, and guessing raven's own
    PATH could resolve a file the launch never runs."""
    monkeypatch.setenv("PATH", str(_installed(tmp_path / "agent-acp").parent))
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp acp")

    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


def test_a_launcher_that_vanishes_before_it_is_read_keeps_the_old_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stat is a second filesystem answer after the lookup, and it can lose
    the race with an uninstall; that is a missing measurement, not a new one."""
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="agent-acp acp", env={"PATH": str(tmp_path)})
    before = snapshot_fingerprint(cfg)
    monkeypatch.setattr("raven.acp_client.capabilities.shutil.which", lambda *a, **k: str(tmp_path / "gone"))

    assert snapshot_fingerprint(cfg) == before
    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


def test_a_relative_launcher_resolves_against_the_configured_cwd(tmp_path: Path) -> None:
    """The launch starts the agent in the row's cwd, so a relative launcher is
    that directory's file; reading raven's own directory would fingerprint a
    different binary, or none at all."""
    from raven.acp_client.capabilities import _executable_identity

    # Windows runs the ``.exe`` beside an extensionless name, so the fixture
    # carries the extension there and the digest reads that file.
    launcher = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    _installed(tmp_path / launcher)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp", cwd=str(tmp_path))

    identity = _executable_identity(cfg)

    assert identity is not None
    assert identity[0] == str(tmp_path / launcher)


def test_a_relative_launcher_in_a_row_with_a_cwd_is_read_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Windows spawn resolves the row's relative launcher through
    ``windows._program`` -- the row's directory, then ``.exe`` for a name
    without an extension -- so the digest reads that same file, and an
    in-place upgrade moves the row's fingerprint with it."""
    from raven.acp_client.capabilities import _executable_identity

    # The rule is Windows'; faking the name runs it on any host, and on a
    # real Windows host it is already the name.
    monkeypatch.setattr(os, "name", "nt")
    exe = _installed(tmp_path / "agent-acp.exe")
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp", cwd=str(tmp_path), env={"PATH": str(tmp_path)})

    identity = _executable_identity(cfg)

    assert identity is not None
    assert identity[0] == str(tmp_path / "agent-acp.exe")
    before = snapshot_fingerprint(cfg)
    assert before != _legacy_launch_digest(cfg)

    stat = exe.stat()
    os.utime(exe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert snapshot_fingerprint(cfg) != before

    # A launcher the spawn cannot find is a digest it cannot read, the same
    # as on POSIX: nothing to measure, so the old digest stays.
    absent = ThirdPartyAcpSubagentConfig(name="b", command="./absent", cwd=str(tmp_path), env={"PATH": str(tmp_path)})
    assert _executable_identity(absent) is None
    assert snapshot_fingerprint(absent) == _legacy_launch_digest(absent)


def test_a_windows_absolute_launcher_without_an_extension_is_read_as_its_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``windows._program`` appends ``.exe`` to an absolute name with no
    extension, so the digest reads that file -- the one the spawn starts --
    rather than the name as written."""
    from raven.acp_client.capabilities import _executable_identity

    # The rule is Windows'; faking the name runs it on any host. The row's own
    # PATH keeps login_path.recall() out of the test: on a POSIX host the faked
    # name would make Path.home() build a WindowsPath it cannot instantiate.
    monkeypatch.setattr(os, "name", "nt")
    exe = _installed(tmp_path / "agent-acp.exe")
    cfg = ThirdPartyAcpSubagentConfig(name="a", command=str(tmp_path / "agent-acp"), env={"PATH": str(tmp_path)})

    identity = _executable_identity(cfg)

    assert identity is not None
    assert identity[0] == str(exe)


def test_a_relative_launcher_in_a_subdirectory_is_read_from_the_configured_cwd(tmp_path: Path) -> None:
    """The same rule for a launcher that names a directory of its own: the
    directory part is relative to where the subprocess starts, not to raven."""
    from raven.acp_client.capabilities import _executable_identity

    # Windows runs the ``.exe`` beside an extensionless name, so the fixture
    # carries the extension there and the digest reads that file.
    launcher = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    launch_dir = tmp_path / "agent"
    (launch_dir / "bin").mkdir(parents=True)
    _installed(launch_dir / "bin" / launcher)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="bin/agent-acp", cwd=str(launch_dir))

    identity = _executable_identity(cfg)

    assert identity is not None
    assert identity[0] == str(launch_dir / "bin" / launcher)


def test_a_relative_launchers_in_place_upgrade_moves_the_digest(tmp_path: Path) -> None:
    """The blocking case: an agent installed beside its configured cwd is
    upgraded where it stands, exactly as for an absolute command."""
    # Windows runs the ``.exe`` beside an extensionless name, so the fixture
    # carries the extension there and the digest reads that file.
    launcher = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    exe = _installed(tmp_path / launcher)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp", cwd=str(tmp_path))
    before = snapshot_fingerprint(cfg)
    assert before != _legacy_launch_digest(cfg)

    stat = exe.stat()
    os.utime(exe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert snapshot_fingerprint(cfg) != before


def test_a_relative_launcher_without_a_configured_cwd_resolves_from_the_process_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verify/Test launch passes no ``cwd`` for such a row, so the child
    starts in raven's own directory and the fallback has to be that same
    directory. The pooled dispatch starts in its task's workspace instead;
    this digest can only read the directory the measurement ran in."""
    from raven.acp_client.capabilities import _executable_identity

    # Windows runs the ``.exe`` beside an extensionless name, so the fixture
    # names the file the spawn would start here.
    launcher = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    _installed(tmp_path / launcher)
    monkeypatch.chdir(tmp_path)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp")

    identity = _executable_identity(cfg)

    assert identity is not None
    assert identity[0] == os.path.join(os.getcwd(), launcher)


def test_a_removed_process_directory_keeps_the_old_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service can outlive the directory it started in; the launch directory
    is then unknowable, which is a missing measurement, not an error."""
    import raven.acp_client.capabilities as capabilities

    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp")
    before = snapshot_fingerprint(cfg)

    def gone() -> str:
        raise FileNotFoundError("the process directory is gone")

    monkeypatch.setattr(capabilities.os, "getcwd", gone)

    assert snapshot_fingerprint(cfg) == before
    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


@pytest.mark.skipif(os.name != "nt", reason="Windows resolves a relative program in the parent's directory")
def test_windows_does_not_look_in_the_row_cwd_for_a_relative_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule ``windows._program`` compensates for, measured on the raw
    spawn: CreateProcess resolves a relative program in the parent's own
    context, so without that wrapper a file that exists only in the row's cwd
    is a file the spawn cannot start at all, and a file in this process's own
    directory is the one it starts."""
    import shutil

    async def spawn() -> tuple[int | None, BaseException | None]:
        try:
            proc = await asyncio.create_subprocess_exec(
                "./agent-acp.exe",
                cwd=str(row_cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return None, exc
        await proc.communicate()
        return proc.returncode, None

    row_cwd = tmp_path / "row-cwd"
    row_cwd.mkdir()
    (row_cwd / "agent-acp.exe").write_text("", encoding="utf-8")
    process_dir = tmp_path / "process-dir"
    process_dir.mkdir()
    monkeypatch.chdir(process_dir)

    _, failure = asyncio.run(spawn())

    assert isinstance(failure, FileNotFoundError), f"the spawn did not fail to find the launcher: {failure!r}"

    # The other half of the claim: what the spawn does find is this process's
    # own directory. whoami.exe stands in for the agent -- it runs wherever it
    # is copied, and exits 0.
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    if not system.is_file():
        pytest.skip("this Windows image has no whoami.exe to copy")
    shutil.copy(system, process_dir / "agent-acp.exe")

    code, failure = asyncio.run(spawn())

    assert failure is None, f"the spawn failed on this process's own copy: {failure!r}"
    assert code == 0


def test_a_relative_launcher_missing_from_the_configured_cwd_keeps_the_old_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launcher not installed where the launch looks is a missing
    measurement, not a new one -- and a same-named file in raven's own
    directory is not the file that launch would run."""
    from raven.acp_client.capabilities import _executable_identity

    raven_dir = tmp_path / "raven-dir"
    launch_dir = tmp_path / "launch-dir"
    raven_dir.mkdir()
    launch_dir.mkdir()
    _installed(raven_dir / "agent-acp")
    monkeypatch.chdir(raven_dir)
    cfg = ThirdPartyAcpSubagentConfig(name="a", command="./agent-acp", cwd=str(launch_dir))

    assert _executable_identity(cfg) is None
    assert snapshot_fingerprint(cfg) == _legacy_launch_digest(cfg)


def test_the_configured_cwd_only_moves_a_relative_launcher(tmp_path: Path) -> None:
    """A bare name is looked up on the launch PATH and an absolute one is its
    own file, so neither may resolve differently under another launch
    directory."""
    from raven.acp_client.capabilities import _executable_identity

    # Windows' PATH lookup never tries a bare name, so the fixture carries an
    # extension there and the command names that same file.
    name = "agent-acp.exe" if os.name == "nt" else "agent-acp"
    exe = _installed(tmp_path / name)
    here = tmp_path / "here"
    there = tmp_path / "there"
    here.mkdir()
    there.mkdir()

    bare_here = ThirdPartyAcpSubagentConfig(name="a", command=f"{name} acp", env={"PATH": str(tmp_path)}, cwd=str(here))
    bare_there = ThirdPartyAcpSubagentConfig(
        name="a", command=f"{name} acp", env={"PATH": str(tmp_path)}, cwd=str(there)
    )
    absolute_here = ThirdPartyAcpSubagentConfig(name="a", command=str(exe), cwd=str(here))
    absolute_there = ThirdPartyAcpSubagentConfig(name="a", command=str(exe), cwd=str(there))

    bare = _executable_identity(bare_here)
    absolute = _executable_identity(absolute_here)

    assert bare is not None
    assert absolute is not None
    assert bare == _executable_identity(bare_there)
    assert absolute == _executable_identity(absolute_there)


async def test_qoder_registered_byok_model_ids_are_forwarded_as_native_choices():
    """Protocol shape only; this does not impersonate an authenticated Qoder account."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    model = "registered-provider/registered-model"
    response = {
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "type": "select",
                "currentValue": model,
                "options": [{"value": model, "name": "Registered BYOK"}],
            }
        ]
    }
    client = SimpleNamespace(request=AsyncMock(return_value=response), session_identity=("qoder-byok-contract",))
    backend = AcpAgentBackend(name="Qoder", command="qodercli --acp", preset="qoder")
    await backend._set_model(client, "session", model, budget=1)
    client.request.assert_awaited_once_with(
        "session/set_config_option", {"sessionId": "session", "configId": "model", "value": model}, timeout=1
    )


@pytest.mark.parametrize("reopen", ["session/load", "session/resume"])
@pytest.mark.parametrize("refused", ["session/set_config_option", "session/set_mode", "session/set_title"])
async def test_bound_session_settings_refusal_preserves_reopened_session(tmp_path, reopen, refused):
    from raven.agent.subagent.backends.model_reuse import ModelLaunch

    registry = InstanceRegistry(path=tmp_path / "instances.json")
    await registry.commit("s", "a", "work", "held", kind="acp")
    modes = refused == "session/set_mode"
    snapshot = CapabilitySnapshot(
        "a",
        "fp",
        "ready",
        "ok",
        1,
        can_load=reopen == "session/load",
        can_resume=reopen == "session/resume",
        available_modes=(AcpMode("high"),) if modes else (),
    )
    backend = AcpAgentBackend(
        name="a",
        command="unused",
        registry=registry,
        snapshot=snapshot,
        preset="codex" if refused == "session/set_title" else "opencode",
    )
    calls = []

    async def request(method, params, **kwargs):
        calls.append(method)
        if method == refused:
            raise AcpRemoteError(method, -32602, "setting refused")
        return _menu_reply(models=[{"value": "x"}], efforts=None if modes else [{"value": "high"}])

    client = _NamedClient()
    client.request = request
    client.raven_model_ids = ("x",)
    client.raven_model_launch = ModelLaunch("unused", {}, ("x",), "x", "1", ("high",))
    with pytest.raises(AcpRemoteError, match="setting refused"):
        await backend._open_session(
            client, cwd=str(tmp_path), skey="s", handle="work", budget=1, mcp_servers=[], session_effort="high"
        )
    assert calls == [reopen, refused]
    assert await registry.lookup("s", "a", "work", kind="acp") == "held"
