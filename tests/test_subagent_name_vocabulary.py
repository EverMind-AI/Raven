"""The name vocabulary and the tables it describes say the same thing.

``raven.config.agent_names`` holds which sub-agent names are legal; the tables
holding what those names do stay in ``raven.agent.subagent``. Config validates
declarations at parse time and reads only the vocabulary, which is what keeps
the import pointing one way -- config never reaches up into the agent package.

The cost of that split is two spellings of one fact. A preset added to
``THIRD_PARTY_SUBAGENT_PRESETS`` without its key added to
``THIRD_PARTY_PRESET_NAMES`` would ship and then be refused by the schema that
is supposed to accept it, and nothing else would report the mismatch. These
tests are the pin: the sets must be equal, in both directions.
"""

from __future__ import annotations

from raven.agent.subagent import builtin_agents
from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS
from raven.config.agent_names import (
    BUILTIN_AGENT_NAMES,
    BUNDLED_SHIM_PRESET_NAMES,
    GENERIC_AGENT,
    LEGACY_AGENT_ALIASES,
    THIRD_PARTY_PRESET_NAMES,
    canonical_agent_name,
    is_builtin_agent_name,
    is_bundled_shim_preset_name,
    is_known_preset_name,
    is_mirasim_preset_name,
    mirasim_agent_id,
)


def test_preset_names_match_the_preset_table() -> None:
    assert set(THIRD_PARTY_SUBAGENT_PRESETS) == set(THIRD_PARTY_PRESET_NAMES), (
        "the preset table and the name vocabulary have drifted; a preset the config "
        "schema refuses is a preset that ships but cannot be declared"
    )


def test_builtin_names_match_the_seed_table() -> None:
    seeded = {seed["name"] for seed in builtin_agents._SEEDS}

    assert seeded == set(BUILTIN_AGENT_NAMES), (
        "the seed table and the name vocabulary have drifted; a seed whose name is "
        "not reserved can be claimed by a user row"
    )


def test_bundled_shim_names_match_the_preset_table() -> None:
    """Mira presets are dynamic bundled shims and are recognized by key pattern."""
    assert BUNDLED_SHIM_PRESET_NAMES == frozenset()
    assert is_bundled_shim_preset_name("mirasim_claude")
    assert is_bundled_shim_preset_name("mirasim_acp-raven-code")
    assert not is_bundled_shim_preset_name("pi")
    assert not is_bundled_shim_preset_name("mirasim_")
    assert not is_bundled_shim_preset_name("mirasim_claude\n")


def test_mirasim_preset_keys_are_recognized_by_pattern() -> None:
    assert is_mirasim_preset_name("mirasim_claude")
    assert is_mirasim_preset_name("mirasim_acp-raven-code")
    assert not is_mirasim_preset_name("mirasim_")
    assert not is_mirasim_preset_name("mirasim_Claude")
    assert not is_mirasim_preset_name("claude_code")
    assert not is_mirasim_preset_name(None)
    assert not is_mirasim_preset_name("mirasim_claude\n")
    assert not is_mirasim_preset_name("mirasim_echo\n")
    assert not is_mirasim_preset_name("mirasim_claude\r")
    assert mirasim_agent_id("mirasim_acp-raven-code") == "acp-raven-code"
    assert mirasim_agent_id("claude_code") == ""
    assert mirasim_agent_id("mirasim_claude\n") == ""


def test_known_preset_names_accept_static_and_mira_presets() -> None:
    assert is_known_preset_name("pi")
    assert is_known_preset_name("mirasim_claude")
    assert not is_known_preset_name("mirasim_")
    assert not is_known_preset_name("not_a_preset")
    assert not is_known_preset_name("mirasim_claude\n")


def test_the_generic_agent_is_seeded() -> None:
    """A vocabulary that named nothing would satisfy both checks above."""
    assert GENERIC_AGENT in BUILTIN_AGENT_NAMES
    assert len(THIRD_PARTY_PRESET_NAMES) >= 10


def test_the_generic_agent_is_not_named_like_the_host() -> None:
    """The host is Raven: its prompt says so and the UI labels its own approvals
    and its row that way. A roster entry spelled the same made the generic
    sub-agent's approvals indistinguishable from the host's, and put "hand it to
    `Raven`" into the prompt of the agent called Raven."""
    assert GENERIC_AGENT == "Raven-General"


def test_every_earlier_name_of_the_generic_agent_resolves_to_it() -> None:
    """Transcripts, direct chats and stored graphs written under a former name keep
    it, and instance rows keep it until the registry's next write, so each former
    name has to keep resolving."""
    for former in ("raven", "Raven"):
        assert LEGACY_AGENT_ALIASES.get(former) == GENERIC_AGENT
        assert canonical_agent_name(former) == GENERIC_AGENT
        assert is_builtin_agent_name(former)
