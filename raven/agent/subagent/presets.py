"""Built-in third-party subagent presets.

One preset per agent and route, and each one already carries the transport that
agent is reached over. That choice is made *here*, in the repo, from a
measurement -- not rediscovered on every user's machine at connect time. Whether
hermes speaks ACP is a fact about hermes, and probing for it per install would
mean trying a second transport whose own verification costs the user real tokens
(the cli test dispatches a task) while telling them nothing new.

So connecting is: verify the one path this table names. If it fails, say why
(adapter not installed, gateway not running, not logged in). There is no
fallback to another transport, because a silent fallback would hand the user an
agent with different capabilities than the one they asked for.

Measured on 2026-08-11 unless a bullet names a later date, which is what fixed
each transport below:

- ``Hermes Agent`` - ACP, native (``hermes acp``). resume + fork + load.
- ``Claude Code`` - ACP through the ACP project's adapter. It reads the *local*
  Claude Code credentials: a real prompt failed with exactly the error the local
  ``claude -p`` gives ("Credit balance is too low") while no ANTHROPIC_API_KEY /
  ANTHROPIC_AUTH_TOKEN / CLAUDE_CODE_OAUTH_TOKEN was set anywhere in the
  environment. That is the property that makes it usable at all: raven treats
  these as *external* agents, so an adapter demanding its own credential would
  not be acceptable.
- ``Codex`` - ACP through the ACP project's adapter. resume + load but **no
  fork** in the build measured then (1.13.1 adds it), which is exactly why
  capabilities are negotiated rather than declared.
- ``OpenCode`` - ACP, native (``opencode acp``). resume + fork + load.
- ``OpenClaw`` - ACP, native (``openclaw acp``). This one is a bridge backed by
  the OpenClaw Gateway rather than a self-contained server: with no reachable
  gateway it never answers ``initialize``, so pass ``--url`` / ``--token`` when
  yours needs them.
- ``MiniMax Code`` - ACP, native (``mcode acp``). Measured on 2026-11-08 with
  0.6.12: resume + fork + load, four model variants (two thinking), ``default``
  and ``plan`` modes. The ACP server reads the data dir named by
  ``MINIMAX_DATA_DIR``; on a machine whose desktop app held the login under
  ``~/.minimax``, launching it without that variable left the login unseen and
  ``session/new`` answered "Authentication required". Pointed at the same
  directory, the handshake was ready.
- ``MiroThinker`` - not a local agent at all: MiroMind deep-research over an
  OpenAI-compatible endpoint (set ``apiKey``).
- ``DSH`` (DeepSeek Harness) - ACP, native (``dsh --profile acp``, the profile
  its own install ships), measured 2026-11-09 on 0.2.2-rc.1. resume + list +
  close and **no load**: it continues a session through ``session/resume``,
  which raven reopens with for exactly that reason -- a word planted in a
  session came back from a second process that resumed it. It reads the
  credentials DSH already holds and advertises no auth method of its own.

What a row is allowed to fetch depends on what the package is. An **ACP shim** --
a dedicated adapter whose product lives elsewhere, as ``Claude Code`` and
``Codex`` are -- is
plumbing raven brings along: nobody installs one on purpose, it holds no
credential, and there is no local build to defer to, so raven fetches it and
pins the version, because ``npx -y`` would otherwise silently change which shim
build a user runs. The cost is that those need bumping deliberately.

The **agent itself** is never fetched. Its row names the bare executable
(``hermes acp``, ``opencode acp``), so the agent that answers is the one the user
installed, at the version they chose, holding the login they already granted --
and a machine without it says so, because ``_probe_acp`` resolves ``argv[0]`` and
an ``npx`` command always resolves whether the agent is there or not. For a shim
that reaches for a local install the probe therefore asks after that agent as
well (:data:`SHIM_REQUIRED_EXECUTABLES`), so a machine without ``pi`` reads Pi as
absent rather than as connectable. :data:`SHIM_LAUNCHED_PRESETS` is that split,
declared; a test holds every command to it.

One shim is not fetched at all, because Raven ships it: the agents Mira runs
(:mod:`raven.agent.subagent.mirasim_presets`) are reached through
:mod:`raven.acp.mirasim`, launched on Raven's own interpreter, so its version is
Raven's and there is nothing to pin (the bundled shims, recognized by
:func:`raven.config.agent_names.is_bundled_shim_preset_name`). Those rows
are the one place an agent has a second preset. That is not a second transport
for one install: a Mira row is the agent as Mira runs it, on Mira's
accounts and model routes, which is a different thing to delegate to and to pay
for than the same agent on its own login.

Every preset runs unattended, so none of them may stop to ask permission: raven
answers whatever an ACP agent asks (``raven/acp_client/permissions.py``), and the
two adapters that also take a launch-time "never ask" setting are configured with
it below so the question is not asked in the first place. The rest have no such
setting -- checked, not assumed.

The cli transport is not offered by any preset any more, but it is not gone:
entries already configured that way keep working untouched, and a row whose
``kind`` disagrees with its preset's is what the UI reads as "upgradeable".

Statefulness and local-file access are not spelled out in the ``description``
text: both are structured fields the tool descriptions render as tags, so prose
saying the same thing only costs prompt tokens and can drift out of step with the
mechanism. For an acp preset they are not spelled out because they are not
*known* here -- the handshake reports them.
"""

from __future__ import annotations

from typing import Any, Literal, NamedTuple

from raven.agent.subagent.acp_registry_presets import (
    ACP_REGISTRY_INSTALL_HINTS,
    ACP_REGISTRY_PRESETS,
    ACP_REGISTRY_SHIM_PRESETS,
)
from raven.agent.subagent.mirasim_presets import mirasim_row, mirasim_rows
from raven.agent.subagent.vendored_agents import _resolved_python
from raven.config.agent_names import is_bundled_shim_preset_name, mirasim_agent_id
from raven.utils.commands import command_quote, resolve_subagent_command

# Command templates for the cli transport, kept as reference rather than as
# presets. Nothing reads them: they exist because the cli backend still runs
# entries configured before their agent's preset moved to acp, and someone
# hand-writing or debugging one needs the flag knowledge that was verified the
# hard way:
#
#   claude:   claude -p {prompt} --permission-mode auto --session-id {agent_id}
#             --output-format stream-json --verbose [--include-partial-messages]
#             (stream-json is required: plain output buries the answer in tens of
#             kilobytes of hook and init noise that maxOutputChars would truncate.
#             --include-partial-messages is what makes a direct chat's reply
#             stream: without it the same run prints its answer once, at the end.
#             Put it on the resume template too, or the instance streams its
#             first turn and nothing afterwards -- see CliAgentBackend._can_stream.)
#   codex:    codex -a never exec --skip-git-repo-check -s workspace-write
#             -c 'sandbox_workspace_write.network_access=true' --json {prompt}
#             (-a is a root-level flag: `codex exec -a never` exits 2. And
#             --skip-git-repo-check is required or every spawn fails at raven's
#             non-git workspace cwd. Verified against codex-cli 0.144.5.
#             No streaming to configure: `exec --json` emits no partial event,
#             so a whole reply arrives as one `item.completed`. Measured.)
#   openclaw: openclaw agent --json --session-id {agent_id} -m {prompt}
#             (create and resume are the same call; --json is required because
#             plain output interleaves ANSI plugin diagnostics on stdout.
#             NOT --local, which the shipped preset used to carry: it bypasses
#             the OpenClaw Gateway and resolves models in-process, so it needs
#             every model registered under models.providers[].models[] -- a table
#             an install that talks to its gateway never has to fill in.
#             Measured: the same prompt fails through --local with a chain of
#             `Unknown model ... no matching models.providers["openrouter"]`
#             failovers and succeeds in reaching the gateway without it. The
#             general rule this is an instance of: invoke an external agent the
#             way its user already runs it, rather than through a flag that
#             bypasses their working setup.)
#   opencode: opencode run --format json --auto {prompt}, resume with
#             --session {agent_id} (--format json is the only output carrying the
#             session id, so anything else is non-resumable)
#   hermes:   hermes --yolo chat -Q -q {prompt}, resume with --resume {agent_id}
#             (chat -Q joins a session and keeps stdout to the answer; the id is
#             printed on stderr, matched by sessionIdPattern)

# Pinned deliberately; see the module docstring. ``subagents.add`` copies this
# string into the new row. A bump does not move rows already configured: the
# migration carries only the commands its floors retired, and a floor's
# destination is its own (``_SHIM_MIGRATION_COMMANDS`` in
# raven/config/loader.py). A new pin reaches old rows through a new floor added
# beside its reopen measurement.
_CLAUDE_ACP = "npx -y @agentclientprotocol/claude-agent-acp@0.117.1"
_CODEX_ACP = "npx -y @agentclientprotocol/codex-acp@2.14.1"

SHIM_LAUNCHED_PRESETS = frozenset({"claude_code", "codex"}) | ACP_REGISTRY_SHIM_PRESETS
"""Presets whose command starts an ACP shim rather than naming a local agent.

Membership is a fact about the package, not a preference -- see the module
docstring. Every other acp preset must name an executable the user installed.
Mira presets are discovered from Mira's roster and also run a bundled shim; see
:func:`raven.config.agent_names.is_mirasim_preset_name`.

Spelled with the preset key, not the row's ``name``: what a package is cannot
depend on what the row is called, and a configured row's name is the user's to
change (``test_provenance_survives_a_rename``).
"""

SHIM_REQUIRED_EXECUTABLES: dict[str, tuple[str, str]] = {
    "pi": ("pi", "npm install -g @earendil-works/pi-coding-agent"),
}
"""The local agent a shim drives, as ``(executable, install command)``, by preset key.

A shim is plumbing in front of an agent the user installs themselves, and its
command resolves whether that agent is there or not -- ``npx`` always does, and
a bundled shim's interpreter is Raven's own. ``_probe_acp`` asks after this
executable as well, so a machine without it reports the row absent with the
install beside it, instead of offering a connect that fails a minute later
inside the adapter with the same sentence. Listed only where the shim really
does reach for a local install: ``pi-acp`` launches ``pi`` and fails with
"executable not found" without it. A Mira row is not here: its adapter runs
no executable, it reaches the Mira host running on the machine, and Mira
puts its own CLI on no PATH -- so ``_probe_acp`` asks
:func:`raven.agent.subagent.mirasim_presets.presence` after the host, or the
launcher under Mira's home, instead. The
other two shims bring their agent along -- ``codex-acp`` ships it as its own binary, and ``claude-agent-acp``
runs the CLI its ``@anthropic-ai/claude-agent-sdk`` pin carries as a
per-platform optional dependency (read from the 0.66.0, 0.79.0, 0.81.1, 0.94.0,
0.108.0, 0.113.0 and 0.117.1 packages on 2026-09-20/21/23, 2026-10-23, 2026-11-18,
2026-11-28 and 2026-12-12), so a ``claude`` on PATH is neither needed nor the
one that answers -- and what either wants is a login, not an install. The pin is
also what decides which Claude models the row can reach: 0.66.0 bundled CLI
2.1.220, which refuses a model newer than it knows ("version 2.1.251 or newer is
required"), so an account whose Claude settings name a recent model could not
connect at all, and its menu offers ``claude-fable-5[1m]`` where 0.79.0 and
0.81.1 offer ``claude-fable-5-1[1m]``; 0.79.0 bundles 2.1.274, 0.81.1
bundles 2.1.280, 0.94.0 bundles 2.1.303, 0.108.0 bundles 2.1.326, 0.113.0
bundles 2.1.331 (read 2026-11-28) and 0.117.1 bundles 2.1.341 (read
2026-12-12), past
2.1.284 and 2.1.293, the first CLIs that name Sonnet 5.5 and Haiku 5.5
(Claude Code's changelog); 0.108.0 also moves the Fable aliases (measured
2026-11-18): ``fable`` now means Fable 5.2, and Fable 5.1 is ``claude-fable-5-1``
where 0.94.0 served it as ``fable`` and Fable 5.2 as ``claude-fable-5-2``. The
codex pin decides its menu the same
way, because ``codex-acp`` builds the model choices from its bundled codex's
``model/list``: 1.1.14 bundles codex 0.147.0, whose list stops at GPT-5.6, and
1.13.1 bundles 0.156.1, which lists the GPT-6 family (measured 2026-09-23);
2.2.2 bundles 0.160.1 (read 2026-10-23), past 0.159, the client version below
which the model list Codex serves leaves out gpt-6.1-sol (measured 2026-10-16);
2.7.0 bundles 0.166.0 (read 2026-11-18), the first build at the client version
below which the catalogue leaves out gpt-6.2 (measured 2026-11-18: 8 models at
0.164.0, 10 at 0.166.0); 2.12.1 bundles 0.172.0 (read 2026-11-28); and 2.14.1
requires ^0.177.3, so later installations may resolve another compatible patch.
The 0.177.3 runtime measured on 2026-12-12 lists gpt-6.3-astra in its catalogue
(measured on a signed-in session).
"""


THIRD_PARTY_SUBAGENT_PRESETS: dict[str, dict[str, Any]] = {
    "claude_code": {
        "name": "Claude Code",
        "preset": "claude_code",
        "kind": "acp",
        "description": (
            "An agentic coding tool that reads your codebase, edits files, runs commands, and integrates with your "
            "development tools."
        ),
        "command": _CLAUDE_ACP,
        # npx may have to download the adapter on the first connect, which is far
        # slower than starting an installed binary. On this computer that download
        # runs before this window opens (`npx_fetch`); a registered machine's Raven
        # node starts the adapter itself, so there it still runs inside it.
        "readyTimeoutMs": 120000,
    },
    "codex": {
        "name": "Codex",
        "preset": "codex",
        "kind": "acp",
        "description": "A coding agent from OpenAI that runs locally on your computer.",
        "command": _CODEX_ACP,
        "readyTimeoutMs": 120000,
        # Its default mode ("agent") is approval `on-request` with
        # `networkAccess: false`, which is the cli preset's sandbox minus the
        # network the cli preset explicitly turned on. Raven approves whatever
        # an ACP agent asks for anyway (raven/acp_client/permissions.py), so
        # asking buys nothing but a round trip per tool call -- and the mode is
        # also what restores network access, which no per-call approval does.
        # Measured in codex-acp 1.1.14 and re-read in 1.13.1, 2.2.2, 2.7.0, 2.12.1
        # and 2.14.1: AgentMode.AgentFullAccess is approval policy "never", and
        # INITIAL_AGENT_MODE still selects it.
        "env": {"INITIAL_AGENT_MODE": "agent-full-access"},
    },
    "opencode": {
        "name": "OpenCode",
        "preset": "opencode",
        "kind": "acp",
        "description": "The open source coding agent.",
        "command": "opencode acp",
        # Measured on 1.18.16, when this row still fetched that build: two sessions
        # on one connection see each other's MCP servers, so a dispatch's grant
        # would reach every concurrent sub-agent of this agent. The two adapter
        # presets isolate and report the same mcpCapabilities, which is why this is
        # declared here rather than read off the handshake. Kept now that the row
        # runs whatever opencode the user installed (1.18.25 on the host this moved
        # on): it describes how opencode shares one connection rather than a quirk
        # of one build, and it withholds delivery rather than degrading it, so the
        # conservative answer is the right one to carry forward unmeasured.
        "sessionMcp": False,
    },
    "hermes": {
        "name": "Hermes Agent",
        "preset": "hermes",
        "kind": "acp",
        "description": "Nous Research's open-source agent that grows with you - a general assistant with tool calling.",
        # --accept-hooks: auto-approve unseen shell hooks. Its own prompt is a
        # TTY prompt, which a pooled stdio connection has no way to answer, so
        # without this the agent waits on a terminal that is not there.
        "command": "hermes acp --accept-hooks",
    },
    "openclaw": {
        "name": "OpenClaw",
        "preset": "openclaw",
        "kind": "acp",
        "description": (
            "A multi-channel AI gateway with extensible messaging integrations - a general assistant with its own "
            "tool set."
        ),
        "command": "openclaw acp",
        # Measured: it did not answer `initialize` within 20s while waiting on a
        # gateway, so the shared default would report a working install as
        # unreachable.
        "readyTimeoutMs": 45000,
    },
    "minimax_code": {
        "name": "MiniMax Code",
        "preset": "minimax_code",
        "kind": "acp",
        "description": "MiniMax's terminal coding agent, reached over its native ACP server.",
        "command": "mcode acp",
        # Its package declares `node >=22.19 <23 || >=24 <27` and its launcher is
        # `#!/usr/bin/env node`, so a machine on an older Node.js dies at import
        # rather than at the handshake; `NODE_RUNTIME_PRESETS` below is what turns
        # that into a named remedy instead of a bare crash.
        # The first handshake took 9.0s on 0.6.12 here: a Node bundle loading its
        # runtime and SQLite before it answers `initialize`. The shared 30s leaves
        # less room on a colder machine than the other local executables need.
        "readyTimeoutMs": 60000,
    },
    "dsh": {
        "name": "DSH",
        "preset": "dsh",
        "kind": "acp",
        "description": "DeepSeek Harness, a coding agent on DeepSeek models.",
        "command": "dsh --profile acp",
    },
    "mirothinker": {
        "name": "MiroThinker",
        "preset": "mirothinker",
        "kind": "openai",
        "description": (
            "A deep research agent optimized for complex research and prediction tasks. Returns a sourced report "
            "with citations."
        ),
        "baseUrl": "https://api.miromind.ai/v1",
        "model": "mirothinker-1-7-deepresearch",
        "apiKey": "",
        # Stated, not left to the default: raven can replay a message list at any
        # openai endpoint, so the mechanism never distinguishes them -- what does
        # is whether the endpoint is meaningful under replay. This one ignores a
        # system prompt entirely, so a replayed transcript continues nothing.
        "stateful": False,
    },
    **ACP_REGISTRY_PRESETS,
}

THIRD_PARTY_SUBAGENT_PRESET_ALIASES: dict[str, tuple[str, ...]] = {
    "kiro": ("Kiro CLI",),
}


def _launchable(entry: dict[str, Any]) -> dict[str, Any]:
    """``entry`` with this install's interpreter written into a bundled shim's command.

    A bundled shim runs on the interpreter Raven itself runs on, which differs
    per install and so cannot be spelled in the table. Which rows those are is
    declared in :func:`raven.config.agent_names.is_bundled_shim_preset_name`, not inferred from the command's
    text. Expanded when a preset is read -- the add path, the Test button and the
    agents page all read it here -- so the row written into config carries the
    absolute path, the same rule ``raven agents new --register`` follows for a
    folder's manifest.
    """
    if not is_bundled_shim_preset_name(entry.get("preset")):
        return entry
    command = entry.get("command")
    if not isinstance(command, str):
        return entry
    return {**entry, "command": resolve_subagent_command(command, python=_resolved_python(), subagent_dir="")}


def _normalized(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate entries against the schema and dump them under their wire aliases.

    The web UI fills its form straight from these, so the payload has to be
    camelCase whatever the literal above happens to say. Returning the dicts as
    written made the wire shape depend on how someone typed them: a key spelled
    snake_case arrived as an unknown field, the form read undefined, and the
    user saw a bare "cannot read properties of undefined" with nothing pointing
    back here. Validating also means a malformed preset fails at import rather
    than at the user's click.
    """
    from raven.config.schema import SubagentsConfig

    validated = SubagentsConfig(agents=[_launchable(entry) for entry in entries])
    return [cfg.model_dump(by_alias=True) for cfg in validated.agents]


def preset_rows() -> dict[str, dict[str, Any]]:
    """Every built-in preset row, static and currently reported by Mira."""
    return {**THIRD_PARTY_SUBAGENT_PRESETS, **mirasim_rows()}


def preset_row_for(key: Any) -> dict[str, Any] | None:
    """The raw preset row a key names, static or Mira, or ``None``."""
    if not isinstance(key, str):
        return None
    return THIRD_PARTY_SUBAGENT_PRESETS.get(key) or mirasim_row(key)


def third_party_subagent_presets() -> list[dict[str, Any]]:
    """Return all built-in third-party subagent presets as wire-shaped config dicts."""
    return _normalized(list(preset_rows().values()))


def preset_key_for(asked: Any) -> Any:
    """The key of the preset a caller named, by key, display name or a former name.

    One resolution for every selector path -- the add, the duplicate guard, the
    Test and cancel lookups, the roster and the background verification -- so a
    selector that still spells a preset's former display name addresses the
    preset it renamed from. A name no preset answers to is returned unchanged,
    and the caller refuses it as unknown the way it already did.
    """
    if not isinstance(asked, str):
        return asked
    rows = preset_rows()
    if asked in rows:
        return asked
    wanted = asked.strip().lower()
    for key, preset in rows.items():
        if wanted in (key.lower(), str(preset.get("name") or "").lower()):
            return key
    for key, aliases in THIRD_PARTY_SUBAGENT_PRESET_ALIASES.items():
        if any(wanted == alias.lower() for alias in aliases):
            return key
    return asked


def third_party_subagent_preset(name: str) -> dict[str, Any]:
    """Return one preset by name as a wire-shaped config dict (KeyError if unknown)."""
    entry = preset_row_for(name)
    if entry is None:
        raise KeyError(name)
    return _normalized([entry])[0]


def session_mcp_for(cfg: Any) -> bool:
    """Whether one configured acp agent keeps a session's MCP servers to it.

    The row's own ``sessionMcp`` when it declares one -- an operator who wrote it
    is answering for their own build, and that answer wins.

    Otherwise the measured answer for the preset the row was created from. A
    stored row is a full config and is never re-merged from the preset table when
    it loads, so a row written before this field existed carries no key. Reading
    that absence as "isolates" would leave every opencode agent already in a
    config delivering as if it did, which is the one agent measured not to -- and
    the operator would have to know a field they never wrote now needs writing.

    ``True`` where neither says anything: a hand-written row, or a preset with no
    measurement. That is the ungated stdio baseline, and withholding from an agent
    nobody has checked would turn off MCP for peers that work.
    """
    declared = getattr(cfg, "session_mcp", None)
    if declared is not None:
        return bool(declared)
    preset_name = getattr(cfg, "preset", None)
    if mirasim_agent_id(preset_name):
        return False
    preset = THIRD_PARTY_SUBAGENT_PRESETS.get(preset_name or "") or {}
    return bool(preset.get("sessionMcp", True))


INSTALL_HINTS: dict[str, str] = {
    # Published on npm; the row names the `mcode` it puts on PATH. The
    # script-approval flag is the vendor's own: npm 12 blocks install-time
    # scripts by default, and without it `better-sqlite3`'s native binding is
    # never built, so the install reports success and `mcode` dies at startup.
    "minimax_code": "npm install -g @minimax-ai/code --allow-scripts=@minimax-ai/code,better-sqlite3",
    # Published on npm; the row names the `dsh` it puts on PATH, whose bundled
    # `acp` profile the row launches.
    "dsh": "npm install -g @deepseek-ai/dsh",
}
"""How to install the agent a core preset defers to, by preset key.

The registry's own rows carry theirs beside the registry
(``ACP_REGISTRY_INSTALL_HINTS``); these are the presets this repo names itself.
Kept apart so the registry table stays a statement about that registry -- a core
preset added there would make its provenance untrue.
"""


def install_hint_for(cfg: Any) -> str | None:
    """How to install the agent this row defers to, or ``None`` when unknown.

    Read from the row's ``preset`` provenance rather than its name, for the reason
    :func:`session_mcp_for` reads the same field: a name is the owner's to edit,
    and a hand-written row wearing a preset's name is not that agent, so telling
    its owner to install a package they did not ask for would be a guess.

    ``None`` for every hand-written row and for every agent whose install this
    repo does not know. The caller keeps its own message in that case: the
    executable name it already reports is what a person searches with.
    """
    preset = getattr(cfg, "preset", None)
    if not preset:
        return None
    return INSTALL_HINTS.get(preset) or ACP_REGISTRY_INSTALL_HINTS.get(preset)


class SignIn(NamedTuple):
    """Two spellings of one sign-in, and the executable that decides which.

    A shim-launched row runs on machines that never installed the agent's CLI
    globally -- that is the setup ``SHIM_REQUIRED_EXECUTABLES`` deliberately
    does not hold these rows to, because the adapter carries its own copy as a
    per-platform dependency and never links it onto PATH. So the obvious
    command is unavailable on exactly the setup this preset supports, and
    naming it there would answer a credential failure with a second one.

    ``local`` is what to run where the reader installed the CLI themselves --
    their build, their version. ``anywhere`` needs no install at all. Both end
    at the same place: the credential is the machine's, not the copy's, which
    is what makes the second one an answer rather than a detour. Measured --
    the adapter's own bundled binary and the published CLI fetched fresh report
    the same `auth status` on one machine.

    ``anywhere`` is ``None`` for a row whose command names a local install
    rather than a shim -- there is no second spelling to offer, because a
    reader who has no such install never reaches a credential failure in the
    first place: the probe stops at the absent executable, which is a different
    message with a different answer.
    """

    exe: str
    local: str
    anywhere: str | None = None
    does: Literal["sign_in", "setup"] = "sign_in"
    """What running the command does, for the page to say in its reader's words.

    ``sign_in`` signs in through a browser; ``setup`` opens the agent's own
    interactive setup, where a provider is chosen and signed in to. The English
    advice reads the same for both -- this only lets a page that renders the
    remedy itself describe the step truthfully."""
    then: str | None = None
    """What to type once the command is running, for an agent whose setup is not
    the first thing it shows.

    Qwen Code opens on its prompt, not on a sign-in, and the command that reaches
    its providers is a slash command typed there. Without this a reader told to
    run ``qwen`` is left at a prompt with nothing saying what to do next."""
    check: str | None = None
    """The command that shows the credential state, for an agent that has one.

    A separate verb from the sign-in: the sign-in is the fix, and this is how a
    reader finds out whether one is needed. Named apart because the failure it
    answers is the one Raven cannot classify -- an agent that defers its
    credential to the first model call opens a session happily and fails
    afterwards, so the only place the state is written down is the agent's own
    command."""


SIGN_IN_HINTS: dict[str, SignIn] = {
    "claude_code": SignIn(
        exe="claude",
        local="claude auth login",
        anywhere="npx -y @anthropic-ai/claude-code auth login",
    ),
    "codex": SignIn(
        exe="codex",
        local="codex login",
        anywhere="npx -y @openai/codex login",
    ),
    # `hermes model` ("Interactively select your inference provider and default
    # model") is the first remedy hermes names when it refuses a session for want
    # of a provider -- "Hermes is not connected to any AI provider yet. Run
    # `hermes model` to pick one (the free Nous tier needs no API key)" -- and the
    # only one that needs nothing in hand. `hermes auth add <provider>`, which the
    # same sentence offers next, adds a pooled credential for a reader who already
    # holds a key. Shim-launched it is not: the command is a bare `hermes`, so the
    # local spelling is the only one it can reach.
    "hermes": SignIn(exe="hermes", local="hermes model", does="setup"),
    # `grok login` is what `grok login --help` titles "Sign in to Grok"
    # (measured 2026-09-24, Grok Build 1.0.41). `--oauth` names the default
    # path; the bare command is the one a reader runs. A local install, like
    # hermes: the row's command is `grok agent stdio`, so a reader with no
    # `grok` stops at the absent executable and never reaches this sentence.
    "grok": SignIn(exe="grok", local="grok login"),
    # `qwen auth` is gone from 0.24 -- run, it says so and names the replacement:
    # "Interactive -> run qwen and use /auth to configure providers" (measured
    # 2026-09-24, qwen 0.24.4). `/auth` ("Connect an LLM provider") is among the
    # commands the same build advertises over ACP. It covers every credential
    # refusal qwen gives -- never configured, a provider with its key unset, a
    # key the provider refuses, an expired Qwen OAuth -- because each is fixed by
    # choosing the provider again.
    "qwen_code": SignIn(exe="qwen", local="qwen", does="setup", then="/auth"),
    # `kimi login` ("Authenticate with Kimi Code CLI via the device-code flow")
    # is in `kimi --help`, and it is the command Kimi Code names over ACP too:
    # its `initialize` advertises a terminal auth method whose
    # `_meta.terminal-auth` is `kimi` with `login` (measured 2026-09-24, Kimi
    # Code 2.1.0). Its own installer puts `kimi` on PATH, so the local spelling
    # is the only one.
    "kimi_code": SignIn(exe="kimi", local="kimi login"),
    # `kiro-cli login --use-device-flow` is what `kiro-cli login --help` lists:
    # "--use-device-flow Always use the OAuth device flow for authentication.
    # Useful for instances where browser redirects cannot be handled" (measured
    # 2026-11-22, Kiro CLI 3.5.0). The bare `login` is the desktop spelling;
    # this is the one a headless host can complete. `kiro-cli whoami` is the
    # check beside it: it prints the Builder ID or IAM Identity Center account,
    # and `--format json` makes that machine-readable. Its own installer puts
    # `kiro-cli` on PATH, so the local spelling is the only one.
    "kiro": SignIn(exe="kiro-cli", local="kiro-cli login --use-device-flow", check="kiro-cli whoami"),
    # `agy acp --login` is the flag's own help text: "Log in with Google
    # interactively, then exit (ACP terminal auth)" (measured 2026-11-25,
    # Antigravity CLI 1.5.17). It prints the URL and waits for the pasted
    # authorization code, which is the only sign-in a headless host can
    # complete. The row's command is `agy acp`, so a reader with no `agy`
    # stops at the absent executable.
    "antigravity": SignIn(exe="agy", local="agy acp --login"),
    # `copilot login` ("Authenticate with Copilot via OAuth") is what
    # `copilot login --help` prints (measured 2026-09-24, GitHub Copilot CLI
    # 1.0.88). The default on a desktop is the browser flow, so the bare
    # command is the one a reader runs. A local install: the row's command is
    # `copilot --acp`, so a reader with no `copilot` stops at the absent
    # executable. Its npm loader is `#!/usr/bin/env node`, but the package
    # declares no `engines.node` and a launch that quits on an old Node.js
    # was not measured, so it is not in `NODE_RUNTIME_PRESETS`.
    "github_copilot": SignIn(exe="copilot", local="copilot login"),
    # `opencode auth login` is what OpenCode names itself: its ACP handshake
    # advertises an auth method whose description is "Run `opencode auth login`
    # in the terminal" (measured 2026-10-24, OpenCode 1.14.31), and the same
    # build's `opencode auth --help` lists it under "manage AI providers and
    # credentials". `opencode auth list` is the check beside it: it prints the
    # credentials it holds ("0 credentials" on a machine that has none).
    "opencode": SignIn(exe="opencode", local="opencode auth login", check="opencode auth list"),
    # `mcode login` is the sign-in the CLI documents; `mcode acp login --region
    # <region>` is the same flow spelled for an ACP host. Measured 2026-11-08 on
    # 0.6.12: a machine whose desktop app had signed in under ~/.minimax still
    # reported "Authentication required" until MINIMAX_DATA_DIR named that
    # directory, because the ACP server's default data dir did not carry that
    # login.
    #
    # The command names no region because the CLI has one of its own:
    # `mcode login --help` lists `--region <region>` ("cn or global"), and the
    # region it falls back to is `cn` -- its account site is account.minimax.cn,
    # the global one account.minimax.io -- so a global account has to ask for
    # its own (`mcode login --region global`). Signing into the wrong site
    # leaves the session unauthenticated on the ACP server as well. Which
    # region a reader needs is a fact about their account and not about the
    # agent, so the remedy names the command and the catalogue's note carries
    # the flag beside it.
    "minimax_code": SignIn(exe="mcode", local="mcode login"),
}
"""How to sign in to the agent a row defers to, by preset key.

For the failure the tables above cannot catch. ``SHIM_REQUIRED_EXECUTABLES``
answers "the agent is not installed", which the probe can see before it spends
anything; this answers "it is installed and has no credential", which only the
agent itself can report, and which it reports as prose in whatever words its
vendor chose.

Every command here was read from the installed tool's own help rather than
from its documentation, because the two disagree: measured on 2026-09-23,
`codex --help` lists `login`, and `hermes model` is the command `hermes`
itself names when it refuses a session for want of a provider.

Only agents whose sign-in was read from the installed tool are listed. An
unlisted agent gets the sentence without a command, which is still the
difference between "go and sign in" and a JSON-RPC error code -- and a command
that is not there to run is the same mistake as a guessed one.
"""


class InAgent(NamedTuple):
    """A fix made from inside the agent: the command that opens it, and what to type there."""

    command: str
    then: str | None = None


MODEL_SWITCH_HINTS: dict[str, InAgent] = {
    # `/auth`, not `/model`. `/model` only picks among the models already
    # registered in ~/.qwen/settings.json, and qwen 0.24.4's own OpenRouter
    # preset registers exactly two free models, both since withdrawn from
    # OpenRouter's free tier (measured 2026-09-24: each answers 404 "unavailable
    # for free"), so for anyone set up the default way the list it offers is the
    # dead ones. `/auth` re-runs the provider setup, whose "Model IDs" step takes
    # any id the provider serves.
    "qwen_code": InAgent("qwen", "/auth"),
    # `/model` ("Switch LLM model") saves the pick as `default_model` in
    # ~/.kimi-code/config.toml: its picker's plain select persists the choice
    # (`persistModelSelection`, "Saved ... as default"), and only a separate
    # "this session only" select does not (read from Kimi Code 2.1.0).
    "kimi_code": InAgent("kimi", "/model"),
}
"""How to change the model the agent a row defers to is set to use, by preset key.

For a provider that answered but would not serve that model: gone from its free
tier, not found, out of credit or out of quota on it. Read from the installed
tool, like :data:`SIGN_IN_HINTS`; an unlisted agent is told what happened
without a command."""


LENDABLE_KEYS: dict[str, dict[str, str]] = {
    # Pi reads a provider's key from these variables when it starts
    # (docs/providers.md, "Use an API key from the environment", pi-coding-agent
    # 0.99.1). Only providers whose Raven section is the same service are listed:
    # Pi's ZAI entries are the Coding Plan, not the API Raven's `zai` serves.
    "pi": {
        "openrouter": "OPENROUTER_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "moonshot": "MOONSHOT_API_KEY",
        "minimax": "MINIMAX_API_KEY",
        "minimax_cn_api": "MINIMAX_CN_API_KEY",
        "mistral": "MISTRAL_API_KEY",
        "groq": "GROQ_API_KEY",
        "xai": "XAI_API_KEY",
        "cerebras": "CEREBRAS_API_KEY",
        "fireworks_ai": "FIREWORKS_API_KEY",
        "together_ai": "TOGETHER_API_KEY",
        "nvidia_nim": "NVIDIA_API_KEY",
    },
}
"""Raven providers whose key a preset can be started with, and the variable it reads it from.

Lending is by reference: a row names the providers (``lendKeys``) and the key
is read from Raven's own configuration each time the agent starts, into that
variable, so it never passes through the model and follows a key Raven
rotates. A preset missing here reads no key Raven could hand it that way.
"""


def lendable_keys(preset: str | None) -> dict[str, str]:
    """The Raven providers ``preset`` can borrow a key for, mapped to the variable it reads."""
    return dict(LENDABLE_KEYS.get(preset or "", {}))


DIAGNOSE_HINTS: dict[str, str] = {
    # Qwen Code retries a refused model call for minutes and says nothing while
    # it does -- measured, 90 s of ACP traffic under a 429 carried no update and
    # no stderr -- so a connect that waits 60 s learns nothing. Run in a terminal
    # the same failure prints its reason: after 91 s for a 429 ("Retrying in 60s
    # (attempt 1/10): [API Error: 429 ...]"), 93 s for an unresolvable host, 104
    # s for a provider's 500, a second or two for the rest. The positional prompt
    # is the one-shot form 0.24's own help names; `-p` is marked deprecated.
    "qwen_code": "qwen hi",
    # Kimi Code does the same: 5xx, 429, an unreachable or refused host and a
    # reply it cannot read are retried ten times over about 150 s, with nothing
    # over ACP while it does. `-p` ("Run one prompt non-interactively") prints
    # the reason once it gives up, and within a second for everything it does not
    # retry (measured 2026-09-24, Kimi Code 2.1.0).
    "kimi_code": "kimi -p hi",
    # `-p` / `--single` ("Single-turn prompt. Prints the response to stdout and
    # exits") is the flag `grok --help` names (1.0.41).
    "grok": "grok -p hi",
    # `-p` / `--prompt` ("Execute a prompt in non-interactive mode") is the flag
    # `copilot --help` names (1.0.88). A 429 against a stand-in provider was
    # still retrying when the connect's wait ran out, so the reply carried no
    # reason.
    "github_copilot": "copilot -p hi",
    # OpenClaw's ACP bridge relays a refused model call as an empty turn: a 401
    # from its provider came back as `end_turn` with no content and only a
    # config warning on stderr. `openclaw agent -m` runs the same turn through
    # the gateway and prints the provider's answer ("request failed
    # (authentication failed, HTTP 401)") within seconds (measured 2026-09-29,
    # OpenClaw 2026.9.1).
    "openclaw": "openclaw agent --agent main -m hi --json",
    # OpenCode relays a refused model call the same way: its inference endpoint
    # answered 426 ("OpenCode 1.18.0 or newer is required to use the free tier")
    # and the ACP session came back as `end_turn` with no content, 0 tokens and
    # an empty stderr -- so the connect named an empty turn and nothing a reader
    # could act on. `opencode run` is the one-shot form, and it takes the model
    # (`--model`, `provider/model`), so the command asks for the row's own model
    # rather than the agent's default one: a command that runs a different model
    # answers a different question, and where the default answers and the pinned
    # one does not, it hides the cause (measured 2026-10-24, OpenCode 1.14.31:
    # the default answers 426, the pinned
    # `opencode/nemotron-3.5-super-vl-free/low` answers "ProviderModelNotFound").
    "opencode": "opencode run{model} hi",
}
"""A command that makes the agent a row defers to say why it is not answering.

For the failure that carries no reason at all: a connect that timed out while
the agent kept working, or a turn that ended with nothing in it. Only for an
agent measured to fail that way, because for the rest a timeout is not known to
mean anything in particular.

``{model}`` is where the row's own model goes, for an agent whose command takes
one: the command has to run the model the row is pinned to, or it answers about
a different turn than the one that failed. It expands to the flag and the model,
or to nothing when the row is on the agent's own default."""


class VersionFloor(NamedTuple):
    """The lowest build of an agent that still serves what Raven connects it for.

    Not a version Raven requires in general: a build floor of one service of
    one agent. The agent answers with its version in the ACP handshake, so the
    gap is a fact to read rather than a guess -- but only for a failure the
    floor is about, which is why the sentence that carries it also carries the
    command that shows the provider's own answer.
    """

    version: str
    """The lowest build that serves it, as the agent spells its version."""
    what: str
    """What the floor gates, in the reader's words."""
    upgrade: str
    """The agent's own command that moves it past the floor."""
    measured: str
    """When the floor was measured, and what the older build answered."""


VERSION_FLOORS: dict[str, VersionFloor] = {
    # OpenCode's own models moved behind a floor: a build under it answers the
    # inference endpoint with 426 ("OpenCode 1.18.0 or newer is required to use
    # the free tier"), the ACP session relays that as an empty turn with 0
    # tokens, and nothing on the wire says why. Measured 2026-10-24 on
    # 1.14.31; `opencode upgrade` is the command its own help names.
    "opencode": VersionFloor(
        version="1.18.0",
        what="OpenCode's own (free) models need 1.18.0 or newer",
        upgrade="opencode upgrade",
        measured=(
            "measured 2026-10-24: a 1.14.31 build answers its inference endpoint with 426 "
            "'UpgradeRequired' and the turn comes back empty"
        ),
    ),
}
"""The build floors a row's agent can be under, by preset key.

Only for an agent measured to answer under one: a floor nobody has seen an
agent refuse on is a guess, and a guess about a version sends a reader after an
upgrade that changes nothing."""


def _version_numbers(version: str) -> tuple[int, ...]:
    """A version's numbers, for the comparison a floor is about.

    The leading digits of each dot-separated part, and the parts up to the first
    that is not a number: "1.18.31" is (1, 18, 31), "1.18" is (1, 18), and
    "1.18.0-rc1" is (1, 18, 0) -- the suffix is not a number and the
    comparison stops there.
    """
    numbers: list[int] = []
    for part in str(version or "").split("."):
        digits = ""
        for char in part:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            break
        numbers.append(int(digits))
    return tuple(numbers)


def _at_least(found: str, floor: str) -> bool:
    """Whether a version is at or above a floor.

    A version either side cannot be read is no evidence of a gap: the floor is
    a fact about a build, and an unreadable version says nothing about which
    build it is. Missing parts count as zero, so "1.18" and "1.18.0" are the
    same build.
    """
    here, want = _version_numbers(found), _version_numbers(floor)
    if not here or not want:
        return True
    width = max(len(here), len(want))
    here += (0,) * (width - len(here))
    want += (0,) * (width - len(want))
    return here >= want


def version_gap_for(cfg: Any, found: str) -> VersionFloor | None:
    """The floor this row's agent is under, or ``None`` when it is at or above it.

    ``found`` is the version the agent answered the handshake with -- the live
    one, not a stored snapshot, whose copy describes whatever build was measured
    last and would keep naming a gap an upgrade had already closed.
    """
    preset = getattr(cfg, "preset", None)
    floor = VERSION_FLOORS.get(preset) if preset else None
    if floor is None or not str(found or "").strip():
        return None
    return None if _at_least(str(found), floor.version) else floor


NODE_RUNTIME_PRESETS: frozenset[str] = frozenset(
    {
        # `#!/usr/bin/env node`, and a hard floor: measured 2026-09-24 on 0.24.4,
        # Node 18.20.8 exits at import ("does not provide an export named
        # 'openAsBlob'") while 20.20.2 and 22 run; the package asks for >=22.
        "qwen_code",
        # The same shape: `#!/usr/bin/env node` (cli.js) and a floor the package
        # declares for itself (`>=22.19 <23 || >=24 <27`), with `node:sqlite`
        # behind it -- a module that does not exist before Node 22.5, so an
        # older Node dies at import with nothing that names Node.js. Not
        # measured on an old Node here (only 25.9.0 was on this machine); the
        # floor is the package's own word, which is what the check reads. It
        # reads the lower bound of that range, so a Node 23 the package does
        # not list passes the check.
        "minimax_code",
        # `#!/usr/bin/env node` (lib/bin.js) and `>=24.9.0` declared by the
        # package itself, which the check finds one level above the script.
        # Not measured on an old Node either (26.6 is what this machine has); a
        # `node` answering v22.11.0 ahead on PATH is reported as too old for it.
        "dsh",
    }
)
"""Presets whose agent is a Node.js script, so a launch that quits may be the
wrong Node.js rather than the agent (`node_runtime.node_too_old`).

Only for an agent that runs on Node.js and declares a floor for it: the check
runs ``node --version`` on a failure and compares it with the floor the agent's
own package declares, so naming Node.js for an agent that does not care about
it would send its reader after the wrong fix."""


def runs_on_node(cfg: Any) -> bool:
    """Whether this row's agent is one of :data:`NODE_RUNTIME_PRESETS`, by provenance."""
    return getattr(cfg, "preset", None) in NODE_RUNTIME_PRESETS


def model_switch_hint_for(cfg: Any) -> InAgent | None:
    """How to change this row's model, by provenance like :func:`sign_in_hint_for`."""
    preset = getattr(cfg, "preset", None)
    return MODEL_SWITCH_HINTS.get(preset) if preset else None


def diagnose_hint_for(cfg: Any) -> str | None:
    """How to see why this row's agent is silent, by provenance like :func:`sign_in_hint_for`.

    The row's own model goes into the command where the agent's takes one: the
    command has to run the turn the row asked for, or it answers about a
    different one.
    """
    preset = getattr(cfg, "preset", None)
    template = DIAGNOSE_HINTS.get(preset) if preset else None
    if template is None:
        return None
    model = str(getattr(cfg, "model", "") or "").strip()
    return template.replace("{model}", f" --model {command_quote(model)}" if model else "")


def upgrade_hint_for(cfg: Any) -> str | None:
    """How to move this row's agent to its latest release, or ``None`` when unknown.

    The install hint with the package pinned to ``latest``: an npm global install
    of a bare package name installs whatever is newest only when nothing is
    installed yet, so over an old copy the plain hint can leave it where it is.
    Only for an ``npm i -g <package>`` hint, the one shape whose version is known
    to go on the package's own word, with any ``--`` flags after the package kept
    as they are: a hint carries one only because the install needs it. For a shim
    row the agent is the one the shim drives (:func:`shim_requirement_for`), whose
    release is the user's to move.
    """
    requirement = shim_requirement_for(cfg)
    hint = install_hint_for(cfg) or (requirement[1] if requirement else None)
    if not hint:
        return None
    words = hint.split()
    if words[:3] not in (["npm", "i", "-g"], ["npm", "install", "-g"]) or len(words) < 4:
        return None
    package, flags = words[3], words[4:]
    # A scoped package keeps its leading "@"; a version is the "@" after that.
    if package.startswith("-") or "@" in package[1:]:
        return None
    # Any other word after the package may be a second package or a flag's
    # value, neither of which this can pin.
    if not all(flag.startswith("--") for flag in flags):
        return None
    # Pinning the package leaves an `--allow-scripts` approval in force: npm 12
    # matches it against the installed package's registry name, not the spec
    # asked for (measured 2026-11-09 on npm 12.2.2: `core-js@latest` ran its
    # postinstall under `--allow-scripts=core-js` and was blocked without it).
    return " ".join([*words[:3], f"{package}@latest", *flags])


def sign_in_hint_for(cfg: Any) -> SignIn | None:
    """How to sign in to the agent this row defers to, or ``None`` when unknown.

    By provenance, like :func:`install_hint_for` and for the same reason: the
    name is the owner's to edit, so a hand-written row wearing a preset's name
    is not that agent and must not be told to run that agent's login.
    """
    preset = getattr(cfg, "preset", None)
    return SIGN_IN_HINTS.get(preset) if preset else None


def shim_requirement_for(cfg: Any) -> tuple[str, str] | None:
    """The agent a shim-launched row needs installed, with its install, or ``None``.

    By provenance, like :func:`install_hint_for`, and for the same reason: the
    row's name is its owner's to change, and a hand-written row that merely
    wears a preset's name runs whatever command it wrote.
    """
    preset = getattr(cfg, "preset", None)
    return SHIM_REQUIRED_EXECUTABLES.get(preset) if preset else None


__all__ = [
    "DIAGNOSE_HINTS",
    "SHIM_LAUNCHED_PRESETS",
    "SHIM_REQUIRED_EXECUTABLES",
    "LENDABLE_KEYS",
    "SIGN_IN_HINTS",
    "SignIn",
    "VERSION_FLOORS",
    "VersionFloor",
    "install_hint_for",
    "lendable_keys",
    "preset_key_for",
    "preset_row_for",
    "preset_rows",
    "shim_requirement_for",
    "sign_in_hint_for",
    "THIRD_PARTY_SUBAGENT_PRESET_ALIASES",
    "THIRD_PARTY_SUBAGENT_PRESETS",
    "session_mcp_for",
    "third_party_subagent_presets",
    "third_party_subagent_preset",
    "version_gap_for",
]
