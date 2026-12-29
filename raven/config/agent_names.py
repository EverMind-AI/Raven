"""The names a sub-agent may be declared under, and what they resolve to.

Config validates declarations against these names at parse time -- a hand-written
row naming a preset that does not exist, or claiming a name a package seed owns,
is refused while it is still a dict. That check needs the vocabulary, not the
behaviour: which names are legal, never what those names run.

So the vocabulary is seated here rather than beside the tables it describes.
``raven.agent.subagent`` holds what a name *does* (the command, the transport,
the ready timeout) and imports these names downward; the schema and the write
path read them without reaching up into the agent package. Before this split the
two directions were both real, and both sides deferred their import into a
function body to keep module init off the cycle.

The preset names are spelled out rather than derived from
``THIRD_PARTY_SUBAGENT_PRESETS``: deriving them is the import this module exists
to remove. Two spellings of one fact is a drift risk, so the equality is pinned
by tests/test_subagent_name_vocabulary.py -- add a preset without adding its key
here and that test fails, rather than config quietly rejecting a preset that
does in fact ship.
"""

from __future__ import annotations

import re

GENERIC_AGENT = "Raven-General"
"""The generic in-process sub-agent.

Named apart from the host. The host is Raven -- its prompt opens "You are Raven",
and the UI labels the host's own row and approvals that way -- so a roster entry
spelled the same made the sub-agent's approvals indistinguishable from the host's
and told the agent called Raven to hand work to `Raven`.

Direct-chat records under ``subagents/direct/<agent>/<handle>/`` and instance
logs written under the row's earlier names stay as they were written;
``LEGACY_AGENT_ALIASES`` is what they resolve through. The instance registry
reads its rows the same way but does not leave them as written: its next write,
of any row for any session, saves every loaded row under this name, and where two
spellings of one instance collide it keeps one -- the more recently updated, the
later in the file on a tie. A build from before the rename cannot look those rows up."""

BUILTIN_AGENT_NAMES: frozenset[str] = frozenset({GENERIC_AGENT})
"""Names the package seeds. Used to tell an override from an addition, and by the
write paths that guard a seed row's transport: a seed may be redeclared as
``acp`` (the host's own raven over ACP), but a cli / openai row may not claim one
of these names.

Match against it with :func:`is_builtin_agent_name`, never with ``in`` directly:
a stored name may be a legacy alias, and a guard that misses one lets a config row
be written under a seed's old name -- which lands on the table as a second agent
rather than as the override it was meant to be.

Kept equal to the seed table's own names by
tests/test_subagent_name_vocabulary.py."""

LEGACY_AGENT_ALIASES: dict[str, str] = {"Raven": GENERIC_AGENT, "raven": GENERIC_AGENT}
"""Names a seed used to answer to, mapped to the one it answers to now.

The generic row was lowercase until it was capitalised to match the rest of the
table, then renamed apart from the host, and each time thousands of
instance-registry rows, direct-chat records and stored dag nodes already had the
old name written into them. Resolution consults this only *after* an exact match
fails, so no other agent's name changes meaning, and the roster never advertises
an alias -- it is for reading old data, not for the model to pick from. Former
names are ordered newest first to break ties between equally dated stores."""

THIRD_PARTY_PRESET_NAMES: frozenset[str] = frozenset(
    {
        "antigravity",
        "claude_code",
        "codebuddy",
        "codex",
        "dsh",
        "github_copilot",
        "grok",
        "hermes",
        "kimi_code",
        "kiro",
        "minimax_code",
        "mirothinker",
        "openclaw",
        "opencode",
        "pi",
        "qoder",
        "qwen_code",
    }
)
"""Keys of the built-in third-party presets.

The provenance field on a stored row names one of these. An explicit value that
names none is refused at parse time: a hand-edited ``preset: "hermes"`` on an
unrelated entry would otherwise both dodge the reserved-name guard and hide the
real Hermes preset from the Presets group.

Kept equal to ``THIRD_PARTY_SUBAGENT_PRESETS``'s non-Mira keys by
tests/test_subagent_name_vocabulary.py. Mira presets are discovered from the
running Mira host and recognized by :func:`is_mirasim_preset_name`."""


BUNDLED_SHIM_PRESET_NAMES: frozenset[str] = frozenset()
"""Statically named presets whose command runs a shim Raven ships inside its own package.

Mira presets are also bundled shims, but their keys are discovered from the
roster ``mirasim ui-cli --port <port> clis`` reports rather than listed here;
config recognizes them through :func:`is_bundled_shim_preset_name`."""


MIRASIM_PRESET_PREFIX = "mirasim_"
_MIRASIM_AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def is_mirasim_preset_name(name: object) -> bool:
    """Whether ``name`` is a ``mirasim_<agent-id>`` preset key."""
    return (
        isinstance(name, str)
        and name.startswith(MIRASIM_PRESET_PREFIX)
        and bool(_MIRASIM_AGENT_ID.fullmatch(name[len(MIRASIM_PRESET_PREFIX) :]))
    )


def mirasim_agent_id(name: object) -> str:
    """The Mira agent id a ``mirasim_<agent-id>`` preset key names, or ``""``."""
    return name[len(MIRASIM_PRESET_PREFIX) :] if is_mirasim_preset_name(name) else ""


def is_known_preset_name(name: object) -> bool:
    """Whether ``name`` is a known built-in or Mira preset key."""
    return isinstance(name, str) and (name in THIRD_PARTY_PRESET_NAMES or is_mirasim_preset_name(name))


def is_bundled_shim_preset_name(name: object) -> bool:
    """Whether ``name`` is a preset whose command runs a shim Raven ships."""
    return isinstance(name, str) and (name in BUNDLED_SHIM_PRESET_NAMES or is_mirasim_preset_name(name))


def canonical_agent_name(name: str) -> str:
    """The seed name an agent reference resolves to, or the name unchanged.

    Answers "which seed, if any", from the package's own names alone -- it reads no
    table, so it cannot tell that some *other* agent holds the name. Exactness at
    the row level belongs to the caller holding the rows, which tries the literal
    name before this one (see :meth:`AgentRegistry.get`); an agent that genuinely
    holds an alias's spelling therefore still wins its own name.

    A seed's current name maps to itself even if the alias table also lists it, so
    a mistake there cannot make the row unreachable under the name it advertises.
    """
    if name in BUILTIN_AGENT_NAMES:
        return name
    return LEGACY_AGENT_ALIASES.get(name, name)


def is_builtin_agent_name(name: str) -> bool:
    """Whether a name refers to a package seed, under any name it has had."""
    return canonical_agent_name(name) in BUILTIN_AGENT_NAMES


def canonical_subagent_name(name: str) -> str:
    """The seed name a sub-agent may serve under, or "" when ``name`` is not one.

    ``RAVEN_SUBAGENT_NAME`` is written by ``raven acp --as-subagent``, which
    validates it, and read by the identity segment and the initialize answer.
    Any process can write the variable, and its value ends up in the prompt and
    in ``agentInfo.title``, so the readers resolve it here rather than trusting
    what they read. ``raven.home`` cannot do that itself: the kernel contract
    keeps it out of ``raven.config``.
    """
    canonical = canonical_agent_name(name.strip())
    return canonical if canonical in BUILTIN_AGENT_NAMES else ""


def other_names_of_agent(name: str) -> tuple[str, ...]:
    """The other names the seed ``name`` refers to has answered to, current first.

    For the stores keyed on an agent's name -- instance logs, direct chats -- that
    were written under one spelling and are read under another: a lookup tries the
    name it was given, then these. Empty for an agent that is no seed.
    """
    seed = canonical_agent_name(name)
    if seed not in BUILTIN_AGENT_NAMES:
        return ()
    former = [alias for alias, current in LEGACY_AGENT_ALIASES.items() if current == seed]
    return tuple(other for other in (seed, *former) if other != name)


__all__ = [
    "BUNDLED_SHIM_PRESET_NAMES",
    "BUILTIN_AGENT_NAMES",
    "GENERIC_AGENT",
    "LEGACY_AGENT_ALIASES",
    "MIRASIM_PRESET_PREFIX",
    "THIRD_PARTY_PRESET_NAMES",
    "canonical_agent_name",
    "canonical_subagent_name",
    "is_builtin_agent_name",
    "is_bundled_shim_preset_name",
    "is_known_preset_name",
    "is_mirasim_preset_name",
    "mirasim_agent_id",
]
