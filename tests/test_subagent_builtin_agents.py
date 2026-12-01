"""Ownership across the built-in seed/override merge.

``merge_builtin_seeds`` applies a config row over a package seed field by field,
keeping only the fields that say something -- so the three states ``owns`` has
(undeclared, declared, explicitly nothing) have to survive a round trip through a
stored row, which arrives with every field populated. Undeclared has to inherit,
because a row written to retune ``skills`` must not strip a seed's ownership on
its way past; explicitly empty has to stick, because that is how an agent is
opted out.
"""

from __future__ import annotations

from itertools import permutations
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from typing import Any

import pytest

from raven.agent.subagent import builtin_agents
from raven.agent.subagent.backends import agent_meta
from raven.agent.subagent.builtin_agents import (
    GENERIC_AGENT,
    builtin_agent_seeds,
    is_builtin_agent_name,
    merge_builtin_seeds,
)
from raven.agent.subagent.registry import AgentRegistry
from raven.config.schema import BuiltinAgentConfig, SubagentsConfig
from raven.utils import commands

OWNS = "owns decks. Do not build the deck yourself."

#: The command an acp redeclaration of the generic row is given when it names none.
GENERATED_ARGV = ["/usr/bin/raven", "acp", "--as-subagent", GENERIC_AGENT]


def _row(**fields: Any) -> BuiltinAgentConfig:
    """A row as the write path leaves it: validated, then dumped and reloaded."""
    row = BuiltinAgentConfig.model_validate({"name": "Scribe", "kind": "builtin", **fields})
    return BuiltinAgentConfig.model_validate(row.model_dump())


def _seeded(monkeypatch, **seed_fields: Any) -> None:
    """Replace the package seeds with one Scribe seed, so "inherit" is provable.

    The shipped table is a single generic row that declares no ownership, against
    which an inherit test cannot tell a working inherit from a dropped field.
    """
    seed = BuiltinAgentConfig.model_validate({"name": "Scribe", "kind": "builtin", **seed_fields})
    monkeypatch.setattr(builtin_agents, "builtin_agent_seeds", lambda: [seed.model_copy()])


@pytest.fixture(params=["nt", "posix"])
def command_platform(request, monkeypatch) -> str:
    """Select the producer and consumer platform without changing the host OS."""
    for module in (builtin_agents, commands):
        monkeypatch.setattr(module, "os", SimpleNamespace(name=request.param))
    return request.param


class TestHostRavenAcpCommand:
    @pytest.mark.parametrize("directory", ["runtime", "my runtime"])
    def test_interpreter_sibling_round_trips(self, monkeypatch, tmp_path, command_platform, directory) -> None:
        interpreter = tmp_path / directory / "python"
        interpreter.parent.mkdir()
        launcher = interpreter.with_name("raven.exe" if command_platform == "nt" else "raven")
        launcher.touch()
        monkeypatch.setattr(builtin_agents, "sys", SimpleNamespace(executable=str(interpreter)))

        def unexpected_lookup(exe):
            pytest.fail("The interpreter's sibling must take precedence over PATH")

        monkeypatch.setattr(builtin_agents.shutil, "which", unexpected_lookup)

        assert commands.command_argv(builtin_agents.host_raven_acp_command()) == [str(launcher), "acp"]

    @pytest.mark.parametrize("directory", ["runtime", "my runtime"])
    def test_path_fallback_round_trips(self, monkeypatch, tmp_path, command_platform, directory) -> None:
        if command_platform == "nt":
            launcher = PureWindowsPath("C:/Users/me") / directory / "raven.exe"
        else:
            launcher = PurePosixPath("/opt") / directory / "raven"
        monkeypatch.setattr(builtin_agents, "sys", SimpleNamespace(executable=str(tmp_path / "python")))

        def find_launcher(exe):
            assert exe == launcher.name
            return str(launcher)

        monkeypatch.setattr(builtin_agents.shutil, "which", find_launcher)

        assert commands.command_argv(builtin_agents.host_raven_acp_command()) == [str(launcher), "acp"]


class TestOwnershipIsDeclarableOnABuiltinRow:
    def test_the_field_survives_validation(self) -> None:
        assert _row(owns=OWNS).owns == OWNS

    def test_and_reaches_the_advertised_capabilities(self) -> None:
        assert agent_meta(_row(owns=OWNS)).owns == OWNS

    def test_undeclared_reads_as_no_claim(self) -> None:
        assert _row().owns is None
        assert agent_meta(_row()).owns == ""


class TestOwnershipThroughTheSeedOverride:
    def test_a_row_that_says_nothing_inherits_the_seed(self, monkeypatch) -> None:
        _seeded(monkeypatch, owns=OWNS)
        merged = merge_builtin_seeds([_row(skills=["x"])])[0]
        assert merged.owns == OWNS
        assert merged.skills == ["x"]

    def test_an_explicit_empty_string_opts_the_agent_out(self, monkeypatch) -> None:
        _seeded(monkeypatch, owns=OWNS)
        assert merge_builtin_seeds([_row(owns="")])[0].owns == ""

    def test_a_declared_value_overrides_the_seed(self, monkeypatch) -> None:
        _seeded(monkeypatch, owns="owns nothing much.")
        assert merge_builtin_seeds([_row(owns=OWNS)])[0].owns == OWNS

    def test_a_row_the_package_does_not_ship_keeps_its_own(self) -> None:
        merged = {row.name: row for row in merge_builtin_seeds([_row(owns=OWNS)])}
        assert merged["Scribe"].owns == OWNS
        assert merged[GENERIC_AGENT].owns is None


class TestTheSwitchIsNotOverridableOnABuiltinRow:
    """``enabled`` is the one field a config row may not say anything about.

    An unnamed ``spawn`` and a DAG node with no ``subagent`` both normalize to the
    generic built-in row, so a roster without it is a roster with a hole where the
    default lands. The seed's switch therefore wins over a stored one -- including
    a row hand-written into config, which no UI guard can reach.
    """

    def test_a_stored_switch_off_does_not_reach_the_merged_row(self, monkeypatch) -> None:
        _seeded(monkeypatch)
        assert merge_builtin_seeds([_row(enabled=False)])[0].enabled is True

    def test_and_the_rest_of_that_row_still_overrides(self, monkeypatch) -> None:
        _seeded(monkeypatch)
        merged = merge_builtin_seeds([_row(enabled=False, skills=["x"])])[0]
        assert merged.enabled is True
        assert merged.skills == ["x"]


class TestTheGenericAgentIsNamedApartFromTheHost:
    """The host is Raven, so the generic row takes the family's ``Raven-<role>``
    form like every other capitalised row, with its role in the name."""

    def test_the_seed_is_raven_general(self) -> None:
        assert GENERIC_AGENT == "Raven-General"
        assert [seed.name for seed in builtin_agent_seeds()] == ["Raven-General"]


class TestTheLegacyNamesStillNameTheSeed:
    """Thousands of instance-registry rows and every stored dag node spell it
    ``raven``, from before the row was capitalised, or ``Raven``, from before it
    was renamed apart from the host.

    ``merge_builtin_seeds`` matches a config row to a seed by name, so without the
    alias a stored ``{"name": "raven", ...}`` override stops overriding and lands on
    the table as a second, phantom agent -- and the write-path guards, which read
    ``BUILTIN_AGENT_NAMES``, stop recognising the name they exist to protect.
    """

    @pytest.mark.parametrize("former", ["raven", "Raven"])
    def test_the_membership_helper_accepts_it(self, former: str) -> None:
        assert is_builtin_agent_name(former)
        assert is_builtin_agent_name(GENERIC_AGENT)
        assert not is_builtin_agent_name("Coder")

    @pytest.mark.parametrize("former", ["raven", "Raven"])
    def test_a_row_written_under_it_overrides_the_seed(self, former: str) -> None:
        stored = BuiltinAgentConfig.model_validate({"name": former, "kind": "builtin", "skills": ["x"]})
        merged = merge_builtin_seeds([BuiltinAgentConfig.model_validate(stored.model_dump())])

        assert [row.name for row in merged] == [GENERIC_AGENT]
        assert merged[0].skills == ["x"]
        # And it is an override, not a replacement: the seed's description is the
        # only line the model reads about this agent.
        assert "in-process subagent" in merged[0].description

    def test_the_current_row_wins_when_config_holds_both(self) -> None:
        legacy = BuiltinAgentConfig.model_validate({"name": "raven", "kind": "builtin", "skills": ["old"]})
        current = BuiltinAgentConfig.model_validate({"name": GENERIC_AGENT, "kind": "builtin", "skills": ["new"]})
        merged = merge_builtin_seeds([legacy, current])

        assert [row.name for row in merged] == [GENERIC_AGENT]
        assert merged[0].skills == ["new"]

    @pytest.mark.parametrize(
        "names", [*permutations(("raven", "Raven")), *permutations(("raven", "Raven", "Raven-General"))]
    )
    @pytest.mark.parametrize("through_registry", [False, True])
    def test_the_newest_spelling_wins_wholesale(self, names, through_registry, monkeypatch) -> None:
        winner = "Raven-General" if "Raven-General" in names else "Raven"
        messages: list[str] = []
        monkeypatch.setattr(builtin_agents.logger, "warning", lambda text, *args: messages.append(text.format(*args)))
        config = SubagentsConfig.model_validate(
            {
                "agents": [
                    {
                        "name": name,
                        "kind": "builtin",
                        **(
                            {"skills": ["new"]}
                            if name == winner
                            else {"model": "old/model", "restrict_to_workspace": False}
                        ),
                    }
                    for name in names
                ]
                + [{"name": "Scribe", "kind": "builtin", "model": "scribe/model"}]
            }
        )
        if through_registry:
            registry = AgentRegistry()
            registry.apply(config.agents)
            merged = [row.config for row in registry.rows()]
        else:
            merged = merge_builtin_seeds(config.agents)

        assert [row.name for row in merged] == ["Raven-General", "Scribe"]
        assert merged[0].skills == ["new"]
        seed = builtin_agent_seeds()[0]
        assert merged[0].model == seed.model
        assert merged[0].restrict_to_workspace == seed.restrict_to_workspace
        assert merged[1].model == "scribe/model"
        assert len(messages) == len(names) - 1
        for loser in set(names) - {winner}:
            assert any(repr(loser) in text and f"the entry under {winner!r} wins" in text for text in messages)

    @pytest.mark.parametrize("names", list(permutations(("raven", "Raven"))))
    @pytest.mark.parametrize("winner_kind", ["builtin", "acp", "cli", "openai"])
    def test_spelling_priority_precedes_transport_selection(self, names, winner_kind, monkeypatch) -> None:
        monkeypatch.setattr(builtin_agents, "host_raven_acp_command", lambda: "/usr/bin/raven acp")
        rows = {
            "raven": {"name": "raven", "kind": "acp", "command": "old acp"},
            "Raven": {
                "builtin": {"name": "Raven", "kind": "builtin", "skills": ["new"]},
                "acp": {"name": "Raven", "kind": "acp", "command": ""},
                "cli": {"name": "Raven", "kind": "cli", "command": "true {prompt}"},
                "openai": {"name": "Raven", "kind": "openai", "base_url": "https://example.test/v1", "model": "test"},
            }[winner_kind],
        }
        config = SubagentsConfig.model_validate({"agents": [rows[name] for name in names]})
        registry = AgentRegistry()
        registry.apply(config.agents)

        assert len(registry.rows()) == 1
        row = registry.get("Raven-General")
        assert row is not None
        assert row.kind == ("acp" if winner_kind == "acp" else "builtin")
        if winner_kind == "acp":
            assert commands.command_argv(row.config.command) == GENERATED_ARGV
        elif winner_kind == "builtin":
            assert row.config.skills == ["new"]


class TestTheDescriptionStatesWhatTheAgentCannotDo:
    """The roster line is the model's whole basis for picking this row.

    It has no ``spawn`` and no ``run_subagent_dag`` -- ``RavenLoopBackend`` builds
    its own registry with files, shell and web and nothing else -- so a roster that
    does not say so invites a step that has to delegate to be routed here, where it
    cannot be done and cannot be handed on.
    """

    def test_it_says_sub_agents_are_out_of_reach(self) -> None:
        assert "cannot call subagents" in builtin_agent_seeds()[0].description

    def test_and_no_longer_claims_the_whole_tool_set(self) -> None:
        # The claim that produced the mismatch: `spawn` is part of "the whole tool
        # set", so a line saying both says nothing a reader can act on.
        assert "whole tool set" not in builtin_agent_seeds()[0].description


class TestANonBuiltinRowCannotTakeASeedsName:
    """A seed row is mandatory, so nothing in config may displace it.

    `Raven` was a legal third-party name before the generic row was renamed to it:
    the write guard reserved only the lowercase spelling, so `set_agents` accepted
    a cli/acp/openai row spelled this way and the two coexisted. A config written
    then still holds one -- and letting it win the name now would take the seed off
    the table, which is the one thing that cannot happen: an unnamed `spawn` and a
    dag node with no `subagent` both resolve to it.
    """

    def _external(self, name: str) -> Any:
        from raven.config.schema import ThirdPartyCliSubagentConfig

        return ThirdPartyCliSubagentConfig.model_validate(
            {"name": name, "kind": "cli", "enabled": True, "command": "true {prompt}", "description": "external"}
        )

    def test_the_seed_keeps_its_name_and_its_kind(self) -> None:
        merged = merge_builtin_seeds([self._external(GENERIC_AGENT)])

        assert [(row.name, row.kind) for row in merged] == [(GENERIC_AGENT, "builtin")]

    def test_the_colliding_row_is_dropped_rather_than_renamed_over_the_seed(self) -> None:
        # Two rows of one name is the ambiguity the merge exists to remove, and the
        # seed is the half that cannot be dropped. Config is untouched, so the entry
        # comes back the moment it is renamed -- which is what the warning says.
        merged = merge_builtin_seeds([self._external(GENERIC_AGENT), self._external("Coder")])

        assert [row.name for row in merged] == [GENERIC_AGENT, "Coder"]
        assert next(r for r in merged if r.name == GENERIC_AGENT).kind == "builtin"

    def test_a_row_under_the_legacy_spelling_does_not_displace_it_either(self) -> None:
        # The alias resolves the old name to the seed, so a cli row spelled that way
        # would otherwise reach the seed's slot through the same door.
        merged = merge_builtin_seeds([self._external("raven")])

        assert [(row.name, row.kind) for row in merged] == [(GENERIC_AGENT, "builtin")]


class TestAnAcpRowCanReplaceTheSeed:
    """An acp row of the generic name is the one supported transport switch.

    Unlike a cli / openai claim of the name -- which is dropped, because an
    unnamed ``spawn`` and a dag node with no ``subagent`` must not silently land
    on an external backend -- an acp redeclaration is the user saying exactly
    that out loud: the generic agent is served over this raven's own
    ``raven acp``, and every default dispatch follows it.
    """

    def _acp(self, name: str = GENERIC_AGENT) -> Any:
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        return ThirdPartyAcpSubagentConfig.model_validate({"name": name, "kind": "acp", "command": ""})

    def test_the_row_takes_the_slot_with_the_host_command_filled(self, monkeypatch) -> None:
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        merged = merge_builtin_seeds([self._acp()])

        assert [(row.name, row.kind) for row in merged] == [(GENERIC_AGENT, "acp")]
        assert commands.command_argv(merged[0].command) == GENERATED_ARGV

    def test_the_generated_command_serves_the_row_under_its_own_name(self, monkeypatch) -> None:
        """A bare ``raven acp`` is Raven itself: its prompt says so. The row is
        the generic sub-agent, so the command it is given says which one."""
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        argv = commands.command_argv(merge_builtin_seeds([self._acp()])[0].command)

        assert argv[argv.index("--as-subagent") + 1] == GENERIC_AGENT

    def test_a_remote_row_keeps_the_launcher_its_machine_must_run(self, monkeypatch) -> None:
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/local/raven acp")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp --config /remote/config.json",
            }
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].machine == "box1"
        assert commands.command_argv(merged[0].command) == [
            "/opt/remote-raven/bin/raven",
            "acp",
            "--config",
            "/remote/config.json",
        ]

    def test_a_remote_row_without_a_command_gets_no_path_from_this_host(self, monkeypatch) -> None:
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        warnings: list[str] = []
        monkeypatch.setattr(
            builtin_agents,
            "host_raven_acp_command",
            lambda: pytest.fail("a remote row must not use this host's launcher"),
        )
        monkeypatch.setattr(
            builtin_agents.logger,
            "warning",
            lambda message, *args: warnings.append(message.format(*args)),
        )
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {"name": GENERIC_AGENT, "kind": "acp", "machine": "box1", "command": ""}
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].machine == "box1"
        assert merged[0].command == ""
        assert any("machine" in warning and "command" in warning for warning in warnings)

    def test_the_legacy_spelling_resolves_onto_the_capitalised_row(self, monkeypatch) -> None:
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        merged = merge_builtin_seeds([self._acp("raven")])

        assert [(row.name, row.kind) for row in merged] == [(GENERIC_AGENT, "acp")]
        assert commands.command_argv(merged[0].command) == GENERATED_ARGV

    def test_the_host_roster_line_says_what_the_child_cannot_do(self, monkeypatch) -> None:
        """The description is what ``roster_text`` renders into both tools.

        The child is launched with the sub-agent role, which withholds every
        dispatch tool, so a line promising delegation sends it steps it can
        neither do nor hand on. And a hyphen here would sit in the same roster
        as the seed row's "subagent".
        """
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.setattr(builtin_agents, "host_raven_acp_command", lambda: "/usr/bin/raven acp")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {"name": GENERIC_AGENT, "kind": "acp", "command": "/usr/bin/raven acp", "enabled": True}
        )
        registry = AgentRegistry()
        registry.apply([row])

        roster = registry.roster_text()

        assert "cannot call subagents" in roster
        assert "on this raven's config and model" in roster
        assert "own subagent delegation" not in roster
        assert "sub-agent" not in roster

    def test_env_carries_the_host_raven_home(self, monkeypatch, tmp_path) -> None:
        home = tmp_path / "host"
        monkeypatch.setenv("RAVEN_HOME", str(home))

        merged = merge_builtin_seeds([self._acp()])

        assert merged[0].env["RAVEN_HOME"] == str(home)

    def test_a_machine_row_does_not_inherit_the_host_raven_home(self, monkeypatch, tmp_path) -> None:
        from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "host"))
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
            }
        )

        merged = merge_builtin_seeds([row])

        assert "RAVEN_HOME" not in merged[0].env
        assert merged[0].env == {SUBAGENT_NAME_ENV_VAR: GENERIC_AGENT}

    def test_a_machine_row_carries_the_row_name_in_its_env(self, monkeypatch) -> None:
        """A remote row's command belongs to that machine, so ``--as-subagent``
        cannot be appended to it. Its name travels in ``env`` instead, where the
        child's own ``raven acp`` reads it and answers with the same identity."""
        from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.setenv("RAVEN_HOME", "/host/home")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
            }
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].env[SUBAGENT_NAME_ENV_VAR] == GENERIC_AGENT
        assert commands.command_argv(merged[0].command) == ["/opt/remote-raven/bin/raven", "acp"]

    def test_a_machine_row_env_name_outranks_the_name_the_row_derives(self) -> None:
        """A config ``env`` entry outranks what the host derives, the same rule
        that hands one agent back its full registry. The row name is only the
        fallback a remote row writes when its ``env`` names nothing, so an
        explicit value is handed to the child untouched."""
        from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
                "env": {SUBAGENT_NAME_ENV_VAR: "raven"},
            }
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].env[SUBAGENT_NAME_ENV_VAR] == "raven"

    def test_a_machine_row_env_can_still_switch_the_role_off(self, monkeypatch) -> None:
        """A local row forces the role on with the generated flag; a remote row's
        command and ``env`` belong to that machine, and this host rewrites
        neither. So there an ``env`` of ``RAVEN_SUBAGENT=0`` keeps the role off,
        and the name it carries is inert rather than a way back in."""
        from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR, subagent_name
        from raven.config.schema import ThirdPartyAcpSubagentConfig
        from raven.home import SUBAGENT_ENV_VAR

        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
                "env": {SUBAGENT_ENV_VAR: "0"},
            }
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].env[SUBAGENT_ENV_VAR] == "0", "the row's env is what the remote child reads"
        assert merged[0].env[SUBAGENT_NAME_ENV_VAR] == GENERIC_AGENT

        for key, value in merged[0].env.items():
            monkeypatch.setenv(key, value)

        assert subagent_name() == ""

    def test_a_machine_row_keeps_its_declared_raven_home(self) -> None:
        from raven.agent.subagent.role import SUBAGENT_NAME_ENV_VAR
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
                "env": {"RAVEN_HOME": "/remote/home"},
            }
        )

        merged = merge_builtin_seeds([row])

        assert merged[0].env == {"RAVEN_HOME": "/remote/home", SUBAGENT_NAME_ENV_VAR: GENERIC_AGENT}

    def test_the_command_is_fixed_while_description_and_env_stay_configurable(self, monkeypatch) -> None:
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        warnings: list[str] = []
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")
        monkeypatch.setattr(
            builtin_agents.logger,
            "warning",
            lambda message, *args: warnings.append(message.format(*args)),
        )
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "command": "custom acp",
                "description": "mine",
                "env": {"RAVEN_HOME": "/elsewhere"},
            }
        )

        merged = merge_builtin_seeds([row])

        assert commands.command_argv(merged[0].command) == GENERATED_ARGV
        assert merged[0].description == "mine"
        assert merged[0].env == {"RAVEN_HOME": "/elsewhere"}
        assert any("ignored" in warning and "command" in warning for warning in warnings)

    def test_a_machine_row_describes_that_machine_s_config(self) -> None:
        """A row on a registered machine runs that machine's raven on its own
        config, so a description promising this raven's config describes a
        different agent than the one the row launches."""
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        row = ThirdPartyAcpSubagentConfig.model_validate(
            {
                "name": GENERIC_AGENT,
                "kind": "acp",
                "machine": "box1",
                "command": "/opt/remote-raven/bin/raven acp",
            }
        )

        merged = merge_builtin_seeds([row])

        assert "on that machine's raven config and model" in merged[0].description
        assert "on this raven's config" not in merged[0].description

    def test_a_host_on_a_named_config_hands_that_config_to_the_child(self, monkeypatch, tmp_path) -> None:
        """``RAVEN_HOME`` cannot carry a host started with ``--config``.

        That flag sets a path inside the loader and never touches the
        environment, so the child derived its config from a home the host was not
        using -- a different model and provider than this row promises.
        """
        cfg = tmp_path / "instance" / "config.json"
        home = tmp_path / "host"
        monkeypatch.setenv("RAVEN_HOME", str(home))
        monkeypatch.setattr("raven.home._current_config_path", cfg)
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        merged = merge_builtin_seeds([self._acp()])

        assert commands.command_argv(merged[0].command) == [*GENERATED_ARGV, "--config", str(cfg)]
        assert merged[0].env["RAVEN_HOME"] == str(home)

    def test_a_host_reading_its_own_homes_config_adds_no_flag(self, monkeypatch) -> None:
        monkeypatch.setenv("RAVEN_HOME", "/srv/raven")
        monkeypatch.setattr("raven.home._current_config_path", Path("/srv/raven/config.json"))
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        merged = merge_builtin_seeds([self._acp()])

        assert commands.command_argv(merged[0].command) == GENERATED_ARGV

    def test_a_declared_command_cannot_replace_the_generated_launcher(self, monkeypatch) -> None:
        """Raven-General over acp is this raven, not an arbitrary ACP server.

        Letting a row choose the command would let it occupy the mandatory seed
        slot with another process, so the transport is selectable and the
        launcher is not.
        """
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.setenv("RAVEN_HOME", "/srv/raven")
        monkeypatch.setattr("raven.home._current_config_path", None)
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {"name": GENERIC_AGENT, "kind": "acp", "command": "custom acp"}
        )

        merged = merge_builtin_seeds([row])

        assert commands.command_argv(merged[0].command) == GENERATED_ARGV

    def test_a_row_that_named_its_own_home_is_left_alone(self, monkeypatch, tmp_path) -> None:
        """An explicit ``env.RAVEN_HOME`` is the row asking for a different
        instance. ``--config`` outranks ``RAVEN_HOME`` in the child, so appending
        the host's would serve that row the host's model and provider under the
        row's own name.
        """
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.delenv("RAVEN_HOME", raising=False)
        monkeypatch.setattr("raven.home._current_config_path", tmp_path / "host" / "config.json")
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {"name": GENERIC_AGENT, "kind": "acp", "command": "", "env": {"RAVEN_HOME": "/child-home"}}
        )

        merged = merge_builtin_seeds([row])

        assert commands.command_argv(merged[0].command) == GENERATED_ARGV
        assert merged[0].env["RAVEN_HOME"] == "/child-home"

    def test_a_row_that_named_its_own_home_is_left_alone_on_a_default_host(self, monkeypatch) -> None:
        """The same row, with the host on its own default config -- which is the
        surprising half: the comparison used to run against the child's home, so
        a row pointing anywhere else was overridden even by a host that had made
        no choice at all.
        """
        from raven.config.schema import ThirdPartyAcpSubagentConfig

        monkeypatch.delenv("RAVEN_HOME", raising=False)
        monkeypatch.setattr("raven.home._current_config_path", None)
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")
        row = ThirdPartyAcpSubagentConfig.model_validate(
            {"name": GENERIC_AGENT, "kind": "acp", "command": "", "env": {"RAVEN_HOME": "/child-home"}}
        )

        merged = merge_builtin_seeds([row])

        assert commands.command_argv(merged[0].command) == GENERATED_ARGV

    def test_a_config_path_with_a_space_stays_one_argv_token(self, monkeypatch, command_platform) -> None:
        root = PureWindowsPath("C:/Users/me") if command_platform == "nt" else PurePosixPath("/srv")
        cfg = root / "my configs" / "config.json"
        monkeypatch.setenv("RAVEN_HOME", "/srv/raven")
        monkeypatch.setattr("raven.home._current_config_path", cfg)
        monkeypatch.setattr("raven.agent.subagent.builtin_agents.host_raven_acp_command", lambda: "/usr/bin/raven acp")

        merged = merge_builtin_seeds([self._acp()])

        assert commands.command_argv(merged[0].command) == [*GENERATED_ARGV, "--config", str(cfg)]
