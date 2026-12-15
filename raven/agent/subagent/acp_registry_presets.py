"""Presets for the agents listed in the ACP registry.

Provenance is the official registry
(``https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json``, schema
1.0.0, read 2026-09-07), not a hand-kept list: it carries each agent's launch
package, arguments and licence as structured data, so the arguments below were
read rather than transcribed, except where a row names a measured flag the
registry does not carry (``kiro``; see below).

Two launch shapes, and which one a row gets is a fact about the package, not a
preference:

- The package **is the agent** (its npm ``bin`` is the product's own CLI and ACP
  is a flag on it). The row names the bare executable -- ``copilot --acp`` -- so
  the agent that answers is the one the user installed, at the version they
  chose, holding the login they already granted. Fetching a second copy here
  would run a build they never picked against the credentials they did, and would
  report the agent as installed on a machine that does not have it, because
  :func:`raven.agent.subagent.probe._probe_acp` resolves ``argv[0]`` and ``npx``
  always resolves. These rows carry no version: pinning one would contradict the
  whole point of deferring to the install.
- The package is an **ACP shim** (a dedicated adapter whose product lives
  elsewhere). Nobody installs a shim on purpose, it holds no credential of its
  own, and there is no local build to defer to -- so raven fetches it, pinned,
  because ``npx -y`` silently changes which shim build runs otherwise. Same
  reasoning as the two adapters in :mod:`raven.agent.subagent.presets`, and
  :data:`ACP_REGISTRY_SHIM_PRESETS` is the declaration a test holds the commands
  to.

What was measured, on 2026-09-07: every row below answered ``initialize`` and
reported its own ``agentInfo``, checked with the same handshake the Test button
runs (:func:`raven.acp_client.capabilities.verify_agent` -- two round trips, no
prompt, so no tokens). For a shim row that check ran the shipped command. For a
local-executable row it ran the registry's pinned ``npx`` form instead, none of
those products being installed on the machine this was measured from: it
establishes that the product speaks ACP and that the argument spelling is right,
which is what the row asserts. It does not establish that the build on any
particular machine still spells it that way -- an agent that renames the flag
shows up as a handshake failure on that row, with the launch error, and not as a
silent wrong answer.

``kimi_code`` was added on 2026-09-08 and measured against its own installed
binary rather than a stand-in, so the command the row carries is the command that
ran. It is also the only row driven through the whole chain -- tool rendering,
two prompts on one session, a resume from a fresh process, then spawn, direct
chat and a two-node DAG through :class:`~raven.agent.subagent.manager.SubagentManager`
and the DAG tool -- rather than a handshake plus one prompt.

Every row here also **completed a real turn**, rendered its tool calls into the
rows a reader gets, held context across two prompts on one session, and resumed a
session from a fresh process. That bar is why there are nine rows and not
nineteen: the registry offered ten more that reach ``ready`` and then cannot do
the work,
almost all of them waiting on a credential their owner has to grant. They are a
separate change, once logged in and re-measured, because a roster entry that
cannot run a task is worse than an absent one -- the model reads it as available.

Left out, deliberately:

- Ten registry agents that answered the handshake and no more: nine of them stop
  at the first model call (their sign-in, an API key, or an unfinished OAuth), and
  ``dimcode`` refuses ``session/load`` with ``-32603`` while advertising it.
- ``nova``, ``sigit``, ``fast_agent`` and ``minion_code`` never answered the
  handshake at all, so there is nothing measured to ship. ``nova`` sat silent for
  the whole 240s budget rather than failing, which is the shape a row would have
  had on every user's machine too. The last two were the registry's only ``uvx``
  entries, which is why no row here uses one.
- Registry entries distributed as a platform binary (cursor, goose, junie,
  devin, amp, mistral-vibe and the rest). A preset is a command, not an
  installer, and the archive-per-platform table those carry is the installer's
  job. ``kimi_code`` is not a breach of that: its own installer appends
  ``$KIMI_INSTALL_DIR/bin`` to the shell rc unless ``KIMI_NO_MODIFY_PATH`` is
  set, so the row names an executable the user already has on ``PATH`` and raven
  fetches nothing. ``antigravity`` is a second such row: ``agy install`` appends
  its directory to the shell profile unless ``--skip-path`` is given, so it too
  names an executable the user installed. ``kiro`` is a third: its Windows MSI
  and macOS/Linux installer put ``kiro-cli`` on ``PATH``, so the row names the
  user's executable. The rule bars raven from installing a binary, not from
  naming one that installed itself. ``kimi_code`` and ``antigravity`` carry no
  :data:`ACP_REGISTRY_INSTALL_HINTS` entry for the reason that table gives: an
  install that differs per platform is not one command, and a hint is a single
  string. ``kiro`` does carry one because its vendor publishes a one-liner for
  each platform family, and that hint names both.
- ``agoragentic``, which takes ``--acp`` but is an agent marketplace settling
  per-call payments in USDC rather than an agent, and does not belong in a
  default roster.
- OpenHands, which speaks ACP but has no registry entry, so neither a pinnable
  shim nor a documented executable name could be read for it.

``antigravity`` was added on 2026-11-25 against its installed CLI (``agy``
1.5.17), not a registry stand-in. Measured through the chain: a tool-using turn
(``write_file`` rendered as ``tool_call`` and
``tool_call_update`` with its diff), two prompts on one session, a
``session/load`` from a fresh process with the history replayed, and
``session/cancel`` answered with ``stopReason: cancelled``. Its model and
thinking-level menus were switched through ``session/set_config_option``, and
its modes are ``default``, ``accept-edits``, ``auto`` and ``plan``. Sign-in is
its own Google OAuth, out of band (``agy acp --login``), which the shared
refusal reader already reports as a credential problem.

``kiro`` was added on 2026-11-30 against its installed CLI (3.5.0), not a
registry stand-in. Measured through the chain: a file-creating turn (``Write
File`` rendered as ``tool_call`` and ``tool_call_update`` with the file's
location), two prompts on one session, and a ``session/load`` from a fresh
process after which the agent read the file back through its own ``Read File``
tool. A load from a different cwd also found the session; ``session/resume``
answers ``-32601``. The same HOME that wrote the session must launch the row:
an unknown id is answered by minting a new session rather than an error, so a
reopen that trusts the call alone can resume an empty conversation. Its vendor
publishes a one-liner for Linux/macOS and one for Windows, so the row's install
hint names both. Sign-in is its own device flow
(``kiro-cli login --use-device-flow``), out of band.

The registry entry (3.6.2, read 2026-11-30) lists the bare ``acp`` subcommand.
This row pins ``--agent-engine=v3`` because the vendor's ACP docs and CLI
reference name v3, and the flag selects the engine the canary measured rather
than a user's saved ``acp.agentEngine``. The flag exists from Kiro 2.36, and
the install hint installs the current build.

``sessionMcp`` is undeclared on every row, which resolves to ``True`` -- see
:func:`raven.agent.subagent.presets.session_mcp_for`. Whether one session's MCP
servers stay in that session takes two concurrent sessions and a live server to
measure, so it is not known for any agent here, and ``True`` is the ungated stdio
baseline: withholding MCP from an agent nobody has measured would break peers
that work. Nor does any row set a launch mode. ``session/set_mode`` is answered
inconsistently across these agents -- some accept an id and ignore it -- so
declaring one blind would be a claim, not a setting, and raven answers permission
requests anyway (:mod:`raven.acp_client.permissions`).
"""

from __future__ import annotations

from typing import Any

_SHIM_READY_TIMEOUT_MS = 120000
"""A shim is fetched on first connect, which is far slower than starting an
installed binary. On this computer the fetch runs before this window opens
(`npx_fetch`); a registered machine's Raven node starts the shim itself, so there
the window still holds it. A local executable needs no such allowance and takes the
schema default."""

ACP_REGISTRY_SHIM_PRESETS = frozenset({"pi"})
"""Rows raven fetches, because the package is an adapter and not the agent.

Preset keys, on the same reasoning as :data:`SHIM_LAUNCHED_PRESETS`."""

ACP_REGISTRY_INSTALL_HINTS: dict[str, str] = {
    "github_copilot": "npm i -g @github/copilot",
    "qwen_code": "npm i -g @qwen-code/qwen-code",
    "codebuddy": "npm i -g @tencent-ai/codebuddy-code",
    "qoder": "npm i -g @qoder-ai/qodercli",
    "grok": "npm i -g @xai-official/grok",
    "kiro": (
        "the Kiro CLI installer (Linux/macOS: `curl -fsSL https://cli.kiro.dev/install | bash`; "
        "Windows: `irm https://cli.kiro.dev/install.ps1 | iex`)"
    ),
}
"""How to install the agent a row defers to, for the probe that reports it absent.

Keyed by preset key, so a row renamed by its owner keeps its hint and a row that
merely wears a preset's name gets none -- the same boundary the table draws
everywhere else.

Only rows whose vendor publishes an install command are listed. A shim-launched
row is not listed here: its ``npx`` command always resolves, so the executable it
needs is declared beside its install in ``presets.SHIM_REQUIRED_EXECUTABLES``,
which is the table the probe reads for such a row. An agent distributed as a
per-platform binary is normally absent here rather than guessed at, because one
command cannot name the install for six platform targets and a wrong one is
worse than the executable name the probe already reports. ``kiro`` is the
exception: its vendor publishes one one-liner per platform family, and the hint
names both so a reader can pick the one that matches.
"""

ACP_REGISTRY_PRESETS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "name": "Antigravity",
        "preset": "antigravity",
        "kind": "acp",
        "description": "Google's agentic coding tool.",
        "command": "agy acp",
    },
    "github_copilot": {
        "name": "GitHub Copilot",
        "preset": "github_copilot",
        "kind": "acp",
        "description": "GitHub's AI pair programmer.",
        "command": "copilot --acp",
    },
    "qwen_code": {
        "name": "Qwen Code",
        "preset": "qwen_code",
        "kind": "acp",
        "description": "Alibaba's Qwen coding assistant.",
        "command": "qwen --acp",
    },
    "codebuddy": {
        "name": "CodeBuddy",
        "preset": "codebuddy",
        "kind": "acp",
        "description": "Tencent Cloud's official intelligent coding tool.",
        "command": "codebuddy --acp",
    },
    "qoder": {
        "name": "Qoder",
        "preset": "qoder",
        "kind": "acp",
        "description": "An AI coding assistant with agentic capabilities.",
        "command": "qodercli --acp",
    },
    "grok": {
        "name": "Grok Build",
        "preset": "grok",
        "kind": "acp",
        "description": "xAI's coding agent and CLI.",
        "command": "grok agent stdio",
    },
    "kimi_code": {
        "name": "Kimi Code",
        "preset": "kimi_code",
        "kind": "acp",
        "description": "Moonshot AI's coding assistant.",
        "command": "kimi acp",
    },
    "kiro": {
        "name": "Kiro",
        "preset": "kiro",
        "kind": "acp",
        "description": "The Kiro coding agent.",
        # The registry lists bare `acp`; v3 is the engine the canary measured,
        # and the flag overrides a user's saved acp.agentEngine.
        "command": "kiro-cli acp --agent-engine=v3",
        # Measured 2026-11-22 on a signed-in 3.5.0 start: 12-15s cold (1.8s
        # warm on the 2026-11-30 canary), so the shared 30s default leaves less
        # room on a cold machine than the other local executables need.
        "readyTimeoutMs": 60000,
    },
    "pi": {
        "name": "Pi",
        "preset": "pi",
        "kind": "acp",
        "description": "A coding agent CLI with read, bash, edit, write tools and session management.",
        # The pin asks `pi` for its model's thinking levels as a session opens,
        # an RPC `pi` answers from 0.81.0 (2026-07-21). An older `pi` refuses it
        # and no session opens (measured 2026-10-23 on pi 0.80.10), so a row on
        # 0.0.33 moves here only beside a `pi` that new (`_SHIM_COMMAND_NEEDS`,
        # raven/config/loader.py), and the probe names the upgrade
        # (`_PI_TOO_OLD`). 0.0.36 keeps that ask and raises the floor to 0.99.0:
        # it ends an extension command's turn through pi's prompt disposition,
        # which pi answers only from 0.99.0 (read from the requirement commit,
        # 2026-12-09), so a row on 0.0.35 moves here only beside a pi that new.
        "command": "npx -y pi-acp@0.0.36",
        "readyTimeoutMs": _SHIM_READY_TIMEOUT_MS,
    },
}


__all__ = ["ACP_REGISTRY_PRESETS", "ACP_REGISTRY_SHIM_PRESETS"]
