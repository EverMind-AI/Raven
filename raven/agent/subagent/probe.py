"""Availability checks for third-party subagents: a free probe, and (Task 3) a test.

Two tiers, deliberately separated by cost. ``probe_one`` spawns no agent process
and sends no chat completion, so the web UI can run it for every configured
agent and every preset on page load.

Neither tier raises. A page whose whole job is reporting availability must not
be blanked by one unreachable endpoint, so every failure is a return value.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import aiohttp
from loguru import logger

from raven.agent.subagent import github_copilot, kimi_code, mirasim_presets
from raven.agent.subagent.backends import acp_snapshot_for, build_third_party_backend, lent_key_env
from raven.agent.subagent.backends.base import optional_keyword
from raven.agent.subagent.backends.env import login_shell_env
from raven.agent.subagent.instances import InstanceRegistry
from raven.agent.subagent.mirasim_presets import (
    MIRASIM_EXECUTABLE,
    MIRASIM_INSTALL_HINT,
)
from raven.agent.subagent.node_runtime import NodeTooOld, node_too_old
from raven.agent.subagent.presets import (
    SHIM_REQUIRED_EXECUTABLES,
    diagnose_hint_for,
    install_hint_for,
    model_switch_hint_for,
    preset_key_for,
    preset_row_for,
    runs_on_node,
    shim_requirement_for,
    sign_in_hint_for,
    third_party_subagent_presets,
    upgrade_hint_for,
    version_gap_for,
)
from raven.agent.subagent.probe_state import LastTest, Remedy
from raven.config.agent_names import is_mirasim_preset_name, mirasim_agent_id
from raven.utils.commands import command_argv
from raven.utils.paths import resolve_directory_program
from raven.utils.scratch import ScratchDir

ProbeStatus = Literal["ready", "attention", "missing", "unknown"]
Source = Literal["config", "preset", "vendored"]

PROBE_PROMPT = "Reply with exactly: PONG"

# A probe is paid for in page-load latency, so it is bounded tightly -- unlike a
# real dispatch, which is deliberately unbounded.
_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=5)
_BODY_SNIPPET = 200

# A test must be bounded even though `timeout` defaults to None (no automatic
# limit): an unbounded button is a hang. Generous for a one-word answer, so a
# genuinely slow agent can report a test timeout while working for real tasks.
TEST_TIMEOUT_SECONDS = 120
_DETAIL_CAP = 2000

_ENABLE_PING_TIMEOUT_SECONDS = 60
"""How long the readiness prompt may take before it is called a failure.

Half the explicit-Test budget, because this one is on the path of a settings
switch a person is waiting on. Two measured agents hang rather than refuse, so
the cap is what turns "no answer" into an answer.

Handed to the backend as well as counted in the ``wait_for`` around it, so one
number means one thing: a backend allowed the longer Test budget could only ever
be cancelled from outside, never reach its own timeout and describe the failure.
It bounds the answer, not the start -- see `_ping_bounds`.
"""


@dataclass(frozen=True)
class ProbeResult:
    """One subagent's free availability verdict.

    ``target`` is what was checked: the resolved absolute path for a cli agent
    that was found, the bare ``argv[0]`` as written when it was not (so a
    ``missing`` result still names it), or the base URL for an openai agent.
    A relative program that names a directory is resolved the way the launch
    does: against the row's ``cwd`` when it sets one, and ``unknown`` when it
    does not, since the run then resolves it in a workspace this check cannot
    see.
    """

    name: str
    source: Source
    kind: str
    status: ProbeStatus
    detail: str
    target: str
    elapsed_ms: int
    last_test: LastTest | None = None
    """The remembered outcome of an explicit test, when one is still valid for this
    exact configuration. Attached by ``probe_all``; ``probe.py`` never reads or
    writes the store itself, which keeps file I/O out of this module."""
    absent: str | None = None
    """The executable ``shutil.which`` looked for and did not find, on a ``missing``
    result that came from that lookup -- ``argv[0]``, or the local agent a shim
    drives. ``None`` everywhere else, including a ``missing`` recorded off a
    failed handshake, where something was found and then did not work. A page
    reads it to say what to install: for a shim preset the absent executable is
    ``npx``, which Node.js brings, and the agent's own installer does not."""

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "kind": self.kind,
            "status": self.status,
            "detail": self.detail,
            "target": self.target,
            "elapsedMs": self.elapsed_ms,
            "lastTest": None
            if self.last_test is None
            else {
                "ok": self.last_test.ok,
                "detail": self.last_test.detail,
                "testedAtMs": self.last_test.tested_at_ms,
            },
        }


@dataclass(frozen=True)
class TestResult:
    """One subagent's explicit verdict.

    ``kind`` is ``None`` only for the unknown-name failure, which has no config
    to read a kind from. ``reply`` is the agent's own answer for a cli test, the
    model menu its handshake advertised for acp, and ``None`` for openai, whose
    prompt is sent but whose answer is not carried back.
    """

    name: str
    source: Source
    kind: str | None
    ok: bool
    detail: str
    reply: str | None
    elapsed_ms: int
    remedy: Remedy | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "kind": self.kind,
            "ok": self.ok,
            "detail": self.detail,
            "reply": self.reply,
            "elapsedMs": self.elapsed_ms,
        }


def _login_path() -> str:
    return login_shell_env().get("PATH", "")


async def _captured_login_path() -> str:
    """The login shell's PATH, or ``""`` if it cannot be captured.

    Guarded because both entry points promise never to raise, and a bare
    ``to_thread(_login_path)`` in ``probe_all`` would propagate out of the
    batch and blank the page - the one failure this module exists to prevent.
    """
    try:
        return await asyncio.to_thread(_login_path)
    except Exception as exc:  # noqa: BLE001 - no PATH is a degraded probe, not a crash
        logger.warning("login shell PATH capture failed ({}); cli probes will report missing", exc)
        return ""


def _missing_exe_detail(cfg: Any, exe: str) -> str:
    """Why a row cannot start, plus what to install when this repo knows.

    ``shutil.which`` can only answer with the executable it looked for, and that
    is not the package that ships it -- ``qodercli`` does not spell
    ``@qoder-ai/qodercli``. This probe is the surface a person reads when a row is
    absent, so it is where the install belongs. It previously sat in the roster
    ``description``, whose only reader is the dispatching model, which cannot act
    on an install at all.

    Both callers share this rather than spelling the message twice: the two
    absent-executable branches are the same event on two transports, and one of
    them growing the hint alone is the shape a reader would trust and be wrong
    about on the other.
    """
    from raven.acp_client.capabilities import launches_with_npx

    if launches_with_npx(exe):
        # A shim preset's argv[0] is npx, and the agent's own installer does not
        # bring it: without Node.js that installer (an `npm i -g`) cannot run
        # either, and with the agent installed some other way the row still
        # launches through npx and is still absent.
        return _missing_detail(exe, _NODE_HINT)
    return _missing_detail(exe, install_hint_for(cfg))


_NODE_HINT = "Node.js from https://nodejs.org, which brings npx"


def _said(exc: BaseException) -> tuple[str, str | None]:
    """What to show for a failed ping, and the part of it that is the agent's answer.

    Shown: the failure as raised, with the agent's reason (`reason_of`) spliced in
    after its own words -- they were in the answer all along, and ``str()`` drops
    them. Classified: the agent's answer alone. A wrapper can add words of its
    own -- raven's MCP-grant note does ("withheld because OAuth needs user
    interaction") -- and those are raven describing an MCP server, not the agent
    describing its credential; the verdict must not come from them. ``None``
    when no agent answered at all (a timeout, a process that never started), and
    the whole text is then all there is to go on.
    """
    from raven.acp_client.acp_agent import AcpProviderRefusalError
    from raven.acp_client.protocol import reason_of, remote_error_in

    if isinstance(exc, AcpProviderRefusalError):
        # The run already read the refusal; its words are the agent's answer.
        return str(exc), exc.said
    shown = str(exc)
    error = remote_error_in(exc)
    if error is None:
        return shown, None
    answer = reason_of(error)
    added = answer[len(error.message) :]
    if added:
        own = str(error)
        shown = shown.replace(own, own + added, 1) if own in shown else shown + added
    return shown, answer


def _refusal_detail(cfg: Any, said: str, answer: str | None = None) -> str:
    """What the reader is told when the test message came back a failure.

    The agent's own words are the evidence and they are kept, but they are not
    the whole answer: every one of these arrives as whatever prose that vendor
    chose, wrapped in a JSON-RPC code, and the one thing a reader can act on --
    that this agent is installed and has no credential -- is never in it.
    Measured: an adapter answered "[-32603] Internal error: Failed to
    authenticate: OAuth session expired and could not be refreshed", against a
    local CLI whose own `auth status` said `loggedIn: false`. Nothing in that
    sentence says to sign in, and nothing says where.

    So a refusal that reads as one about a credential is named as one, with the
    command where the command is known -- or, for a row that is an endpoint and
    a key rather than an installed agent, with where the key goes, since
    "sign in" is not a thing its reader can do.

    ``answer`` is the agent's own answer, ``data`` included, when one came back
    (`_said`); it is what gets classified, and ``said`` is what gets shown. The
    SDKs put the reason in ``data`` and a placeholder in ``message``, so
    classifying the placeholder alone would leave every such refusal
    unclassified. A failure this cannot classify keeps the words it came with
    rather than being given a guess about what they mean.

    The same question the roster asks (`acp_client.capabilities.looks_like_auth`)
    rather than a second spelling of it -- the roster already marks such a row
    "go and sign in", and the two disagreeing about one failure is what this is.
    """
    return _refusal(cfg, said, answer)[0]


_PI_TOO_OLD = re.compile(r"get_available_thinking_levels failed: Unknown command")
"""pi-acp 0.0.34 and later ask pi for its model's thinking levels as a session
opens, an RPC pi answers from 0.81.0; an older pi refuses it by name, and no
session opens until pi is upgraded (measured 2026-10-23 on pi 0.80.10)."""


def _pi_too_old(cfg: Any, said: str, judged: str | None = None) -> tuple[str, Remedy] | None:
    """pi-acp's refusal over a pi older than it needs, and the fix, or ``None`` for any other text.

    One reading for every surface that shows the refusal: a connect (`_refusal`),
    the Test button and the roster, the last two over the handshake's record
    (`_process_refusal`, `_probe_acp`). The floor it names is config's
    (`raven.config.loader.shim_agent_floor`), the one the pin migration reads.
    """
    if getattr(cfg, "preset", None) != "pi" or not _PI_TOO_OLD.search(said if judged is None else judged):
        return None
    from raven.config.loader import shim_agent_floor

    floor = shim_agent_floor("pi")
    first = f"older than {'.'.join(map(str, floor.oldest))}, the first pi" if floor else "older than the first pi"
    up = upgrade_hint_for(cfg)
    how = f" with `{up}`" if up else ""
    return (
        f"its pi is {first} that answers what its adapter asks as a session opens; "
        f"upgrade pi{how} and connect again. It said: {said}"
    )[:_DETAIL_CAP], Remedy("upgrade", up)


def _refusal(cfg: Any, said: str, answer: str | None = None) -> tuple[str, Remedy | None]:
    """`_refusal_detail`'s sentence, and the remedy it was written from.

    One decision with two renderings: the sentence is the record the log, the
    CLI and the TUI read, and the remedy is the same verdict as data a page can
    put in its reader's language. ``None`` for a refusal that is neither about a
    credential nor an agent's own measured sentence, whose words are passed
    through as they came.
    """
    from raven.acp_client.capabilities import looks_like_auth

    judged = said if answer is None else answer
    # Copilot writes a provider refusal into the message and ends the turn, and
    # the same words on a failed call still say "Authentication", which the
    # credential reading would send to `copilot login`. Read its own sentence
    # first so a bad API key is not told to sign in.
    if github_copilot.applies(cfg) and (named := github_copilot.read(judged)) is not None:
        return named[0][:_DETAIL_CAP], named[1]
    if (named := _pi_too_old(cfg, said, judged)) is not None:
        return named
    if not looks_like_auth(judged):
        # Read off the agent's answer only: a launch that died says nothing
        # about a provider, and its stderr can name an unreachable host that is
        # not one -- a bridge's own gateway, say.
        provider = _provider_refusal(cfg, said, answer) if answer is not None else None
        return provider or (said[:_DETAIL_CAP], None)
    remedy = _remedy_for(cfg)
    if remedy.kind == "api_key":
        # Nothing was installed and there is nothing to sign in to: this row is
        # an endpoint and a key. Telling its reader to sign in would send them
        # looking for a CLI that does not exist -- measured, the row that
        # prompted this answers `HTTP 401: {"error":"missing api key"}` against
        # a preset whose `apiKey` ships empty on purpose.
        lead = "it has no usable API key"
        advice = "add one in this agent's settings and connect again"
    else:
        low = judged.lower()
        preset = getattr(cfg, "preset", None)
        if preset in {"grok", "github_copilot"} and "expired" in low:
            lead = "its sign-in has expired"
        elif preset in {"grok", "github_copilot"} and ("api key" in low or "invalid_api_key" in low):
            lead = "its API key was refused"
        else:
            lead = "it is installed but has no usable credential"
        advice = (
            f"run `{remedy.command}` in a terminal and type `{remedy.then}` there, then connect again"
            if remedy.command and remedy.then
            else f"sign in with `{remedy.command}` and connect again"
            if remedy.command
            else "sign in to it and connect again"
        )
    return f"{lead}; {advice}. It said: {said}"[:_DETAIL_CAP], remedy


def _on_machine(text: str, machine: str) -> str:
    """``text`` closed with where any fix is made, kept whole inside the cap however long ``text`` is.

    Except for the one fix made here: the machine's Raven node, which this
    computer installs (``install-node``), and whose absence ``text`` already
    answers with that command.
    """
    if "install-node" in text:
        return text[:_DETAIL_CAP]
    note = f" (on machine {machine!r}: any fix is made there)"
    return text[: _DETAIL_CAP - len(note)].rstrip() + note


def _remedy_for(cfg: Any) -> Remedy:
    """What fixes a refusal already known to be about a credential, on this machine."""
    if getattr(cfg, "kind", None) == "openai":
        return Remedy("api_key")
    hint = sign_in_hint_for(cfg)
    if hint is None:
        return Remedy("sign_in")
    # Which spelling, decided on this machine rather than in the table: a
    # shim-launched row runs where the agent's CLI was never installed globally,
    # and naming a command that is not there answers a credential failure with a
    # second one. Resolved against the same PATH the probe resolves every other
    # executable against, so the hint and the probe cannot disagree about what
    # this machine has.
    local = shutil.which(hint.exe, path=_login_path()) is not None
    return Remedy(hint.does, hint.local if local or hint.anywhere is None else hint.anywhere, hint.then)


_PROVIDER_STATUS = re.compile(r"\berror:\s*(402|404|429)\s+\S", re.IGNORECASE)
"""The model provider's own HTTP verdict, as an agent relays it.

Measured on qwen 0.24.4 against a stand-in endpoint answering each status:
"[-32603] Internal error: 404 This model is unavailable for free. The paid
version is available now - use this slug instead: <model>", and the same shape
for 402 and 429. The status is the provider's, not a guess about the
agent's prose, which is what lets a reader be told which of three different
things to do. Anchored on the code following ``error:``, so a number inside a
sentence -- a context window, a port -- is not read as one."""

_PROVIDER_VERDICTS: dict[str, tuple[Literal["model", "billing", "quota"], str, str]] = {
    "402": ("billing", "its model provider refused the call for want of credit", "add credit with the provider, or"),
    "404": ("model", "its model provider does not serve the model it is set to use", "pick another model:"),
    "429": ("quota", "its model provider is rate-limiting it or its quota is spent", "wait and try again, or"),
}

_UNREACHED = re.compile(
    r"\bConnection error\b|\bfetch failed\b|\bENOTFOUND\b|\bECONNREFUSED\b|\bEAI_AGAIN\b|\bgetaddrinfo\b", re.IGNORECASE
)
"""The provider was never reached. Measured on qwen 0.24.4: a refused port comes
back as "Internal error: Connection error." within five seconds; an unresolvable
host is retried long past the connect's wait (see :data:`presets.DIAGNOSE_HINTS`).
These are the Node and OpenAI-SDK spellings of the same fact."""


def _provider_refusal(cfg: Any, said: str, answer: str) -> tuple[str, Remedy] | None:
    """A refusal the agent's model provider made, when the agent's answer says which.

    ``None`` for anything else, which `_refusal` then passes through as it came.
    The fix is the model the agent uses, changed inside the agent where the table
    knows how (`presets.MODEL_SWITCH_HINTS`), or said without a command where it
    does not -- the verdict is the provider's either way.
    """
    status = _PROVIDER_STATUS.search(answer)
    if status is not None:
        kind, lead, advice = _PROVIDER_VERDICTS[status.group(1)]
        hint = model_switch_hint_for(cfg)
        how = (
            f" run `{hint.command}` in a terminal and type `{hint.then}` there"
            if hint and hint.then
            else f" run `{hint.command}`"
            if hint
            else " switch the model it uses"
        )
        remedy = Remedy(kind, hint.command, hint.then) if hint else Remedy(kind)
        return f"{lead}; {advice}{how}, then connect again. It said: {said}"[:_DETAIL_CAP], remedy
    if _UNREACHED.search(answer):
        run = diagnose_hint_for(cfg)
        how = f"; `{run}` in a terminal prints the cause" if run else ""
        advice = f"check the network, the proxy and the address it is configured with{how}"
        return f"it could not reach its model provider; {advice}. It said: {said}"[:_DETAIL_CAP], Remedy("network", run)
    return None


_EXITED = re.compile(r"(?:connection ended|npx could not fetch \S+) \(exit -?\d+\); stderr tail:\s*(?!<empty>)\S")
"""A launch that quit and said why on its way out, or the npx fetch ahead of it. One
that quit without a word is left unnamed: pointing a reader at what it said would
point at nothing."""

_NO_ACP_FLAG = re.compile(
    r"(?:unknown|no such|unexpected) (?:argument|option|flag|command)s?:?\s*['\"]?-{0,2}acp\b",
    re.IGNORECASE,
)
# `grok agent nosuch` answers "error: unrecognized subcommand 'nosuch'" (clap,
# Grok Build 1.0.41). A build without `agent` uses that same sentence for it.
_GROK_NO_AGENT = re.compile(r"unrecognized subcommand ['\"]agent['\"]", re.IGNORECASE)
"""An agent too old to know the flag or subcommand its preset launches it with.
yargs, which qwen is built on, answers an unknown option "Unknown argument:
acp"; commander, which Kimi Code's CLI is built on, answers an unknown
subcommand "error: unknown command 'acp'", and click "No such command 'acp'"."""

_PROMPT_TIMEOUT = re.compile(r"session/prompt timed out after")
_EMPTY_TURN = re.compile(r"ended its turn with no content")


def _silent_detail(said: str, run: str) -> str:
    """The sentence for an agent that outlasted the wait saying nothing -- and how to make it talk.

    The tail is composed first and ``said`` gets what is left of the cap, so the
    command a reader has to run is never what the cap cuts off.
    """
    tail = (
        ": it kept working and said nothing, which is how it waits out a model provider that "
        f"keeps refusing it (a spent quota, a rate limit, an unreachable host); run `{run}` in a terminal, "
        "which prints the reason within a few minutes"
    )
    return said[: max(_DETAIL_CAP - len(tail), 0)].rstrip() + tail


def _floor_note(cfg: Any, version: str) -> str:
    """What this row's agent is too old for, when the build that answered is under a floor.

    Empty when there is no floor for this agent, or when the build is at or above
    it. What it states is a fact about the build, not the cause of the refusal:
    only the agent's own provider can say what refused the turn, and the command
    beside this note runs that turn.
    """
    gap = version_gap_for(cfg, version)
    if gap is None:
        return ""
    name = str(getattr(cfg, "name", "") or "this agent")
    return (
        f"; {name} is {version}, and {gap.what} ({gap.measured}), so upgrade it (`{gap.upgrade}`) "
        f"and connect again if that is what refused the turn"
    )


def _process_refusal(cfg: Any, shown: str, version: str = "") -> tuple[str, Remedy | None] | None:
    """A launch or a wait that failed without the agent answering, when there is evidence of which.

    An exit carries the agent's own last words on stderr; a flag it does not know
    means it predates the release its preset launches; a Node.js agent that quit
    on a Node.js older than its package declares was run on the wrong one
    (`_stale_node`). A timed-out prompt or an empty turn carries nothing, and is
    named only for an agent measured to go silent that way
    (`presets.DIAGNOSE_HINTS`), with the command that makes it say why. pi-acp's
    refusal over a pi too old for it is read here as a connect reads it
    (`_pi_too_old`), since the Test button reads the handshake's record here.

    Runs ``node --version`` for a Node.js agent that quit, so its callers keep it
    off the event loop.

    An npx cache entry left without its package.json comes first: npm says so in
    a line of its own, every later start of that spec fails the same way, and the
    one fix is npm's own command for removing the entry
    (`npx_fetch.incomplete_entry`).
    """
    from raven.acp_client.capabilities import npx_incomplete_lead
    from raven.acp_client.npx_fetch import incomplete_entry

    if (entry := incomplete_entry(shown)) is not None:
        return f"{npx_incomplete_lead(entry)}. It said: {shown}"[:_DETAIL_CAP], Remedy("exited", entry.clear_command)
    if _EXITED.search(shown):
        if _NO_ACP_FLAG.search(shown) or (getattr(cfg, "preset", None) == "grok" and _GROK_NO_AGENT.search(shown)):
            up = upgrade_hint_for(cfg)
            how = f" with `{up}`" if up else ""
            return (
                f"it is too old to be connected: it does not know the flag or command that starts it in ACP mode; "
                f"upgrade it{how} and connect again. It said: {shown}"
            )[:_DETAIL_CAP], Remedy("upgrade", up)
        named = _named_launch_failure(cfg, shown)
        if named is not None:
            return named
        stale = _stale_node(cfg)
        if stale is not None:
            how = f" with `{stale.upgrade}`" if stale.upgrade else " from nodejs.org"
            return (
                f"its Node.js is too old for it: it needs Node.js {stale.needs} or newer and was launched with "
                f"{stale.found} ({stale.node}); upgrade Node.js{how} and connect again. It said: {shown}"
            )[:_DETAIL_CAP], Remedy("runtime", stale.upgrade, needs=stale.needs, found=stale.found)
        return shown[:_DETAIL_CAP], Remedy("exited")
    if (named := _pi_too_old(cfg, shown)) is not None:
        return named
    if _PROMPT_TIMEOUT.search(shown):
        run = diagnose_hint_for(cfg)
        if run:
            return _silent_detail(shown, run), Remedy("silent", run)
    if _EMPTY_TURN.search(shown) and (run := diagnose_hint_for(cfg)):
        # The credential check, as its own clause: an agent that defers its
        # credential to the first model call opens a session happily and fails
        # afterwards, so this is the one class Raven cannot see and the one the
        # agent's own command settles.
        hint = sign_in_hint_for(cfg)
        checked = f"; `{hint.check}` shows whether it is signed in" if hint and hint.check else ""
        tail = (
            ": it ended the turn without a reply, which is how it relays a model call its provider "
            "refused (a key, a model, a quota), and its stderr warnings are usually unrelated"
            f"{_floor_note(cfg, version)}{checked}; run `{run}`, which prints the provider's answer"
        )
        return (shown[: max(_DETAIL_CAP - len(tail), 0)].rstrip() + tail), Remedy("silent", run)
    if getattr(cfg, "preset", None) in {"grok", "github_copilot"} and "initialize timed out" in shown:
        return (f"its ACP server did not start; connect again. It said: {shown}")[:_DETAIL_CAP], None
    return None


def _named_launch_failure(cfg: Any, shown: str) -> tuple[str, Remedy | None] | None:
    """A quit whose stderr names a cause these two agents print themselves.

    Read only for their presets. Anything else keeps the generic "it quit".
    """
    preset = getattr(cfg, "preset", None)
    low = shown.lower()
    if preset == "github_copilot" and "no platform package found" in low:
        return (
            "it quit because the platform package its installer fetches is missing; "
            "reinstall with `npm i -g @github/copilot` and connect again. "
            f"It said: {shown}"
        )[:_DETAIL_CAP], Remedy("upgrade", upgrade_hint_for(cfg))
    if preset == "github_copilot" and "offline mode requires a local model provider" in low:
        # No command: offline mode does not authenticate, so `copilot login`
        # leaves the same missing COPILOT_PROVIDER_BASE_URL. `setup` without a
        # command renders as a sign-in, which is the same miss.
        return (
            "it has no model provider configured; set COPILOT_PROVIDER_BASE_URL "
            "to one and connect again. "
            f"It said: {shown}"
        )[:_DETAIL_CAP], None
    return None


def _installed_outside_login_path(
    exe: str, login_path: str | None, roots: tuple[Path, ...] | None = None
) -> str | None:
    """An install of grok or copilot that the login PATH this probe uses does not see.

    ``None`` for every other executable, and when the login PATH already finds
    it. The directories are the ones their npm installers use on this platform:
    Homebrew's prefix and ``~/.local/bin``.
    """
    if exe not in {"grok", "copilot"}:
        return None
    if shutil.which(exe, path=login_path) is not None:
        return None
    roots = roots or (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path.home() / ".local" / "bin")
    for directory in roots:
        candidate = directory / exe
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _stale_node(cfg: Any) -> NodeTooOld | None:
    """The too-old Node.js this row's launch resolves, for an agent known to run on one.

    Read from the PATH the launch itself gets -- the row's own, else the login
    shell's -- since that is the PATH its ``#!/usr/bin/env node`` resolves.
    """
    if not runs_on_node(cfg):
        return None
    try:
        argv = command_argv((getattr(cfg, "command", None) or "").strip())
    except ValueError:
        return None
    if not argv:
        return None
    path = (getattr(cfg, "env", None) or {}).get("PATH") or _login_path()
    return node_too_old(argv[0], path)


def _mirasim_env(cfg: Any) -> dict[str, str]:
    """The environment a Mira row's adapter would find its host in: the login shell's, the row's own over it.

    The spawn path's order (``{**login_shell_env(), **cfg.env}``), so the host the
    probe looks for is the one the adapter would reach.
    """
    return {**login_shell_env(), **(getattr(cfg, "env", None) or {})}


def _missing_detail(exe: str, hint: str | None) -> str:
    detail = f"{exe} is not on the login shell PATH"
    return f"{detail}; install with {hint}" if hint else detail


def _probe_cli(cfg: Any, *, source: Source, path: str | None) -> ProbeResult:
    def done(status: ProbeStatus, detail: str, target: str = "") -> ProbeResult:
        return ProbeResult(cfg.name, source, "cli", status, detail, target, 0)

    command = (cfg.command or "").strip()
    if not command:
        return done("unknown", "command is empty")
    try:
        argv = command_argv(command)
    except ValueError as exc:
        return done("unknown", f"command cannot be parsed: {exc}")
    if not argv:
        return done("unknown", "command is empty")
    exe = argv[0]
    if "{" in exe:
        return done("unknown", f"the command's first token is a placeholder ({exe})", exe)
    if machine_id := (getattr(cfg, "machine", None) or "").strip():
        # A `which` here would answer for this computer, and the command runs there.
        return _probe_remote(cfg, machine_id, done)
    # CliAgentBackend._exec builds the child's env as {**login_shell_env(), **self.env}
    # (cli_agent.py:139-140), so a configured PATH overrides the login shell's for a
    # real spawn; resolving against the login PATH alone here would report an agent
    # missing that a real spawn finds just fine.
    cfg_path = (getattr(cfg, "env", None) or {}).get("PATH")
    base = (getattr(cfg, "cwd", None) or "").strip()
    if os.path.dirname(exe) and not os.path.isabs(exe) and not base:
        # Without a cwd the run resolves a relative launcher in its own
        # workspace, which this check has no way to see.
        return done(
            "unknown",
            f"{exe} is a relative launcher and this row sets no cwd; "
            "the launch resolves it in the run's working directory",
        )
    if base and os.path.dirname(exe):
        # A program that names a directory is on no PATH: the launch starts it
        # in the directory the child starts in, which is the row's own cwd.
        # shutil.which would answer for this process's own directory instead,
        # so the probe reported a launcher the launch finds missing, and missed
        # one the launch runs.
        resolved = shutil.which(resolve_directory_program(exe, base))
        if resolved is None:
            return replace(done("missing", f"{exe} is not in {base}", exe), absent=exe)
        return done("ready", f"installed at {resolved}", resolved)
    resolved = shutil.which(exe, path=cfg_path or path)
    if resolved is None:
        return replace(done("missing", _missing_exe_detail(cfg, exe), exe), absent=exe)
    return done("ready", f"installed at {resolved}", resolved)


def _probe_acp(cfg: Any, *, source: Source, path: str | None) -> ProbeResult:
    """Free availability check for an acp agent: on PATH, and already verified?

    Both halves are needed, and the second is the point. ``shutil.which`` on the
    launch command answers "is the executable there", which for an ACP server is a
    far weaker claim than for a cli agent: the process existing says nothing about
    whether it speaks the protocol, has a usable credential, or (for a bridge like
    ``openclaw acp``) can reach the thing it bridges to. Reporting ``ready`` off
    ``which`` alone would be a green light for an agent that cannot run a task --
    so an unverified entry is ``attention``, with the recorded verdict taking over
    once one exists.

    For a shim-launched preset the executable asked after is the agent the shim
    drives, not ``argv[0]``: an ``npx`` command resolves on any machine with
    node, so on its own it would report Pi installed wherever ``pi`` is not, and
    the connect that follows would fail a minute later inside the adapter with
    the sentence this probe can say up front.
    """
    name = getattr(cfg, "name", "") or ""

    def done(status: ProbeStatus, detail: str, target: str = "") -> ProbeResult:
        return ProbeResult(name, source, "acp", status, detail, target, 0)

    command = (getattr(cfg, "command", None) or "").strip()
    if not command:
        return done("unknown", "command is empty")
    try:
        argv = command_argv(command)
    except ValueError as exc:
        return done("unknown", f"command cannot be parsed: {exc}")
    if not argv:
        return done("unknown", "command is empty")
    if machine_id := (getattr(cfg, "machine", None) or "").strip():
        return _probe_remote(cfg, machine_id, done)
    exe = argv[0]
    cfg_path = (getattr(cfg, "env", None) or {}).get("PATH")
    base = (getattr(cfg, "cwd", None) or "").strip()
    in_row_cwd = bool(base) and bool(os.path.dirname(exe))
    # The acp launch starts the server in the row's cwd (AcpClient.launch hands
    # it cfg.cwd), so a directory-named program is resolved there; shutil.which
    # would answer for this process's own directory instead.
    resolved = shutil.which(
        resolve_directory_program(exe, base) if in_row_cwd else exe,
        path=cfg_path or path,
    )
    managed = getattr(cfg, "raven_model_transport", None) == "gateway"
    if managed or (source == "preset" and resolved is None and getattr(cfg, "preset", None) == "opencode"):
        from raven.agent.subagent.backends.gateway_host import gateway_menu, host_policy
        from raven.config.loader import load_config

        try:
            executable = host_policy(None).executable
            choices = gateway_menu(cfg, load_config())["gateway_choices"]
        except (ValueError, OSError):
            executable, choices = None, []
        if managed:
            if not executable or not any(
                (c["provider"], c["model"]) == (cfg.raven_model.provider, cfg.raven_model.model) for c in choices
            ):
                return done("attention", "Check the Host gateway route and executable.")
            resolved = str(executable)
        elif executable and choices:
            return done("attention", "Choose a gateway model to use the Host installation.", str(executable))
    if resolved is None:
        if in_row_cwd:
            return replace(done("missing", f"{exe} is not in {base}", exe), absent=exe)
        off = _installed_outside_login_path(exe, cfg_path or path)
        if off is not None:
            return done(
                "attention",
                f"{exe} is installed at {off}, but that directory is not on the login shell PATH "
                "Raven launches it with",
                off,
            )
        return replace(done("missing", _missing_exe_detail(cfg, exe), exe), absent=exe)
    if is_mirasim_preset_name(getattr(cfg, "preset", None)):
        # The adapter runs no executable of Mira's; it reaches the host. So the
        # row is read by whether a host is there to reach, then by whether
        # Mira is installed at all -- told apart, because the reader's next
        # move differs: start a host -- open the app, start `mirasim serve`, or
        # let the app on another computer reach this one again -- or install it.
        # The not-running sentence names each way a host comes to be here, as
        # the adapter's own refusal does.
        state, where = mirasim_presets.presence(_mirasim_env(cfg), path=cfg_path or path)
        if state == "absent":
            return replace(
                done(
                    "missing",
                    f"Mira is not installed on this computer; install {MIRASIM_INSTALL_HINT} and open it, "
                    "or let the Mira app on another computer reach this one over ssh",
                    MIRASIM_EXECUTABLE,
                ),
                absent=MIRASIM_EXECUTABLE,
            )
        if state == "installed":
            return done(
                "attention",
                f"Mira is installed ({where}) but no host of it is running: open the Mira app or start "
                "`mirasim serve`, or let the Mira app on another computer reach this one again, then check again",
                where,
            )
    requirement = shim_requirement_for(cfg)
    if requirement is not None:
        agent_exe, install = requirement
        if shutil.which(agent_exe, path=cfg_path or path) is None:
            return replace(done("missing", _missing_detail(agent_exe, install), agent_exe), absent=agent_exe)

    snapshot = acp_snapshot_for(cfg)
    if snapshot is None:
        return done(
            "attention",
            f"installed at {resolved}, but its ACP capabilities have not been recorded yet -- run a test",
            resolved,
        )
    if snapshot.stale:
        # The capabilities are still used (see `SnapshotStore.load`); the status
        # is not. A verdict measured against a command, cwd or env the entry no
        # longer has is not evidence about the entry as it stands now, and this
        # row is the one surface that says so.
        return done(
            "attention",
            f"installed at {resolved}, but its launch config changed since the last test -- run a test",
            resolved,
        )
    if not getattr(snapshot, "model_menu_measured", True):
        # A row recorded before the menu was: its "ready" predates a capability
        # the sheet now draws from, and reporting it would put a disabled
        # "managed by itself" pill on an agent that may well offer a menu. The
        # boot-time backfill re-measures such rows; until one succeeds, the row
        # says what is missing rather than claiming a verdict it does not have.
        return done(
            "attention",
            f"installed at {resolved}, but its model menu has not been measured yet -- run a test",
            resolved,
        )
    if not getattr(snapshot, "effort_measured", True):
        # A record minted from a live session has its menus but not the effort
        # ladder, which belongs to the row's model; the boot backfill completes
        # it, and until then the row says what is missing.
        return done(
            "attention",
            f"installed at {resolved}, but its reasoning-effort menu has not been measured yet -- run a test",
            resolved,
        )
    # The record of a refusal reads as Test and a connect read it.
    named = _pi_too_old(cfg, snapshot.detail)
    return done(snapshot.status, named[0] if named else snapshot.detail, resolved)


def _model_ids(payload: Any) -> list[str] | None:
    """``data[].id`` from an OpenAI model list, or ``None`` if that is not the shape."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return None
    return [item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)]


async def _probe_openai(cfg: Any, *, source: Source) -> ProbeResult:
    started = time.monotonic()
    base_url = (cfg.base_url or "").strip()

    def done(status: ProbeStatus, detail: str) -> ProbeResult:
        return ProbeResult(
            cfg.name, source, "openai", status, detail, base_url, int((time.monotonic() - started) * 1000)
        )

    if not base_url:
        return done("unknown", "no base URL configured")
    has_key = bool((cfg.api_key or "").strip())
    if not has_key and source == "preset":
        # A preset is a template, so a request certain to 401 tells nobody
        # anything. A *configured* entry with no key still gets one: a keyless
        # endpoint (a local vLLM) is legitimate, and short-circuiting would
        # report a working agent as broken.
        return done("attention", "api key not set")
    if machine_id := (getattr(cfg, "machine", None) or "").strip():
        # The endpoint answers on the machine's network, through a tunnel a
        # test opens; a request from here would ask the wrong network.
        return _probe_remote(cfg, machine_id, lambda status, detail, target="": done(status, detail))
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {cfg.api_key}"} if has_key else {}
    try:
        # trust_env mirrors OpenAIApiBackend.run: where the provider is only
        # reachable through a proxy, a direct attempt returns whatever the
        # provider says to an unexpected origin (mirothinker: HTTP 451), so a
        # probe without it would report a working agent unreachable.
        async with aiohttp.ClientSession(timeout=_HTTP_TIMEOUT, trust_env=True) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status in (401, 403):
                    suffix = "not set or rejected" if not has_key else "rejected"
                    return done("attention", f"api key {suffix} (HTTP {resp.status})")
                if resp.status == 404:
                    return done(
                        "attention",
                        "reachable, but this endpoint has no /models (HTTP 404); key and model are unverified",
                    )
                if resp.status != 200:
                    body = (await resp.text())[:_BODY_SNIPPET].strip()
                    return done("attention", f"HTTP {resp.status}: {body}")
                # content_type=None: an endpoint that answers with text/plain is
                # still readable, and a ContentTypeError here would be reported
                # as unreachable, which it is not.
                payload = await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        return done("missing", f"unreachable: {exc}")
    except Exception as exc:  # noqa: BLE001 - an unreadable body is a finding, not a crash
        return done("attention", f"reachable, but the model list could not be read: {exc}")

    ids = _model_ids(payload)
    if ids is None:
        return done("ready", "reachable; key accepted; model list unavailable, so the model name is unverified")
    model = (cfg.model or "").strip()
    if model and model not in ids:
        return done("attention", f"reachable, but model {model} is not in its list ({len(ids)} available)")
    return done("ready", f"reachable; key accepted; model available ({len(ids)} listed)")


async def probe_one(cfg: Any, *, source: Source, path: str | None = None) -> ProbeResult:
    """Free availability check for one subagent config. Never raises.

    ``path`` is the PATH a cli probe resolves against; omitted, it is captured
    from the login shell. Pass it when probing a batch.
    """
    try:
        kind = getattr(cfg, "kind", None)
        if kind == "builtin":
            # Nothing to reach: it is raven's own loop, in this process. There is no
            # command to resolve on PATH and no endpoint to call, so a probe could
            # only ever report "unknown" after spending its per-entry budget.
            return ProbeResult(getattr(cfg, "name", "") or "", source, "builtin", "ready", "in-process", "", 0)
        if kind == "openai":
            return await _probe_openai(cfg, source=source)
        if path is None:
            path = await _captured_login_path()
        if kind == "acp":
            return _probe_acp(cfg, source=source, path=path)
        return _probe_cli(cfg, source=source, path=path)
    except Exception as exc:  # noqa: BLE001 - a raising probe would blank the page
        name = getattr(cfg, "name", "") or ""
        logger.warning("subagent probe for {!r} failed unexpectedly: {}", name, exc)
        return ProbeResult(name, source, getattr(cfg, "kind", "") or "", "unknown", f"probe failed: {exc}", "", 0)


async def probe_all(
    entries: Sequence[tuple[Any, Source]],
    *,
    verdicts: Mapping[str, LastTest] | None = None,
) -> list[ProbeResult]:
    """Probe many configs concurrently, returning results in the order given.

    The login-shell PATH is captured once here rather than inside each cli
    probe: ``login_shell_env`` shells out to ``bash -lic`` and can block for
    real seconds on its first call, which would serialise the whole batch.

    ``verdicts`` is keyed ``"source:name"``; a missing entry simply leaves
    ``last_test`` as ``None``, so the caller needs no per-result branching.
    """
    path = await _captured_login_path()
    results = list(await asyncio.gather(*(probe_one(cfg, source=src, path=path) for cfg, src in entries)))
    if verdicts is None:
        return results
    return [replace(r, last_test=verdicts.get(f"{r.source}:{r.name}")) for r in results]


async def run_test(cfg: Any, *, source: Source) -> TestResult:
    """Reach a real availability verdict for one subagent. Never raises.

    cli: dispatches ``PROBE_PROMPT`` through the same backend a real spawn uses,
    so the run exercises argv construction, the login-shell environment, the
    transcript parser and the CLI's own auth. **This spends the agent's own
    quota**, which is why it is only ever reached by an explicit request.

    acp: the same bar, reached the same way, after a free handshake that can
    refuse first. **Also spends the agent's own quota** -- see `_test_acp` for
    why the handshake alone could not stand in for it.

    openai: the same bar, after the free ``/models`` probe, which decides alone
    only when nothing is listening. **Otherwise spends the endpoint's own
    quota**, like the two above -- a reachable endpoint is settled by asking it,
    because the probe cannot tell a rejected key from an endpoint that simply
    serves no model list, and the second of those works.

    The verdict is "exited 0 and returned something", not "the reply contains
    PONG": asserting content would flake on an agent that answers with a
    preamble, while an empty reply is itself the signal (openclaw answering its
    workspace bootstrap instead of the task).
    """
    started = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    kind = getattr(cfg, "kind", None)
    on_machine = bool((getattr(cfg, "machine", None) or "").strip())
    if kind == "builtin":
        # Nothing to verify. A built-in agent is this process: there is no command
        # to launch, no endpoint to authenticate against, and no transcript parser
        # to exercise -- the three things a test exists to catch. Refused rather
        # than run, because falling through to the cli branch reported a failure
        # whose detail read "unknown third-party subagent kind" and whose `kind`
        # said "cli", and the caller then *recorded* that verdict, so the row
        # showed a failed test forever.
        return TestResult(
            getattr(cfg, "name", ""),
            source,
            "builtin",
            False,
            "a built-in agent runs in this process; there is nothing to test",
            None,
            elapsed(),
        )
    if kind == "acp":
        return await _test_acp(cfg, source=source, elapsed=elapsed)
    probe = await probe_one(cfg, source=source)
    if kind == "openai":
        # The free probe runs first but decides alone only when it has proved
        # there is nothing to send to. `/models` is optional -- the backend only
        # ever POSTs `/chat/completions` -- so "reachable, but no model list" is
        # a working agent, and it shares the `attention` verdict with a rejected
        # key. Vetoing on that verdict would fail a Test that Connect accepts,
        # which is the disagreement this whole gate exists to remove, so
        # anything reachable is settled by asking it. A rejected key then costs
        # one POST the endpoint refuses before it infers anything.
        if probe.status == "missing":
            return TestResult(cfg.name, source, "openai", False, probe.detail, None, elapsed())
        answered = await ping_agent(cfg)
        # On a machine the free probe said only where the endpoint is and to
        # run this; the ping's own words are the whole verdict there.
        if on_machine:
            detail = answered.detail
        else:
            detail = probe.detail if answered.ok else f"{answered.detail}; {probe.detail}"
        return TestResult(cfg.name, source, "openai", answered.ok, detail, None, elapsed(), answered.remedy)
    # The free probe cannot say "ready" for a command on another machine, and
    # this run through the machine's node is what can.
    if probe.status != "ready" and not on_machine:
        return TestResult(cfg.name, source, "cli", False, probe.detail, None, elapsed())

    try:
        async with ScratchDir("raven_subagent_test_") as tmp:
            backend = build_third_party_backend(
                cfg,
                # A stateful create commits a handle binding; a test must not leave
                # that in the file the running gateway reads.
                registry=InstanceRegistry(path=tmp / "probe_instances.json"),
                timeout=min(getattr(cfg, "timeout", None) or TEST_TIMEOUT_SECONDS, TEST_TIMEOUT_SECONDS),
            )
            reply = await backend.run(
                PROBE_PROMPT, task_id=f"test-{uuid.uuid4().hex[:8]}", workspace=tmp, executor=None
            )
    except Exception as exc:  # noqa: BLE001 - every failure is the answer, not a crash
        # Covers an unwritable TMPDIR or an unrecognised kind too, neither reachable
        # through the validated config path today but still owed by "never raises".
        return TestResult(cfg.name, source, "cli", False, str(exc)[:_DETAIL_CAP], None, elapsed())

    text = (reply or "").strip()
    if not text:
        return TestResult(cfg.name, source, "cli", False, "the command exited 0 but returned nothing", None, elapsed())
    return TestResult(cfg.name, source, "cli", True, "the agent ran and replied", text[:_DETAIL_CAP], elapsed())


def _ping_bounds(cfg: Any) -> tuple[int, int, float]:
    """The ping's three bounds: the handshake's (ms), the answer's (s), and the wait around both (s).

    The answer is capped at `_ENABLE_PING_TIMEOUT_SECONDS`, the number a
    person waiting on a switch can stand. The handshake is not: an acp row
    starts within its own ``readyTimeoutMs``, the window every dispatch of it
    gets (`AcpAgentBackend`). The first download of an ``npx`` row is in
    neither: `ping_agent` has npx fetch the package before they start
    (`npx_fetch`), because a cold fetch of the Claude Code adapter is 288 MB
    (measured 2026-10-23), and a bound that ran out on one ended npx
    half-installed. An ``npx`` command the fetch cannot repeat
    (`npx_fetch.fetchable_package`) still downloads inside this window, and so
    does a row on a registered machine, whose Raven node starts it with no fetch
    ahead.

    The wait is the two added together, which keeps what the cap once kept:
    neither inner bound is ever cancelled from outside before the backend can
    reach it and say which one ran out. A row of another kind has no handshake,
    so it is waited on for its answer alone, and is handed the old number for a
    field it ignores.
    """
    answer = min(getattr(cfg, "timeout", None) or _ENABLE_PING_TIMEOUT_SECONDS, _ENABLE_PING_TIMEOUT_SECONDS)
    if getattr(cfg, "kind", None) != "acp":
        return _ENABLE_PING_TIMEOUT_SECONDS * 1000, answer, float(answer)
    ready_ms = getattr(cfg, "ready_timeout_ms", None) or _ENABLE_PING_TIMEOUT_SECONDS * 1000
    return ready_ms, answer, ready_ms / 1000 + answer


def remote_check_handle() -> str:
    """The handle every check of an agent on a registered machine runs under."""
    from raven.acp_client import remote

    return remote.CHECK_HANDLE


def _version_in_chain(exc: BaseException) -> str:
    """The handshake version on ``exc`` or the first of its causes that carries one.

    A wrapper states its own reason and re-raises the failure under it
    (``McpDispatchError`` for a withheld MCP grant), so the version sits one
    level down and a top-level read finds nothing.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        version = str(getattr(current, "agent_version", "") or "")
        if version:
            return version
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return ""


def _ping_refusal(cfg: Any, exc: BaseException) -> tuple[str, Remedy | None]:
    """What a ping that raised is reported as, and the fix when one is known.

    ``npx`` failing to fetch the agent comes first, because it is not the
    agent's answer at all -- no agent ran -- and it has a fix of its own: the
    network, the npm registry or the proxy, or the agent's launch command run
    once in a terminal, where nothing times the download out. Everything else
    is the agent's refusal, read the way `_refusal` reads it.
    """
    from raven.acp_client.capabilities import npx_fetch_failure, npx_fetch_lead

    unfetched = npx_fetch_failure((getattr(cfg, "command", None) or "").strip(), exc)
    if unfetched is None:
        text, remedy = _refusal(cfg, *_said(exc))
        if remedy is not None:
            return text, remedy
        # The version the agent answered the handshake with, when the failure
        # carried one: it is the build that was asked, and a floor is about a
        # build.
        return _process_refusal(cfg, str(exc), _version_in_chain(exc)) or (text, None)
    shipped = _shipped_command(cfg)
    run = f"`{shipped}`" if shipped else "this agent's launch command"
    advice = f"connect again, or run {run} once in a terminal to fetch it with no time limit"
    return f"{npx_fetch_lead(unfetched)}; {advice}. It said: {exc}"[:_DETAIL_CAP], Remedy("download", shipped)


def _shipped_command(cfg: Any) -> str | None:
    """The row's launch command when it is the one this repo ships for its preset, else ``None``.

    A download is best fixed by running that command once in a terminal, so the
    fix would name it. But a row's command is its operator's execution config,
    and its arguments can carry a credential (``--token ...``) -- which is why no
    row the RPC layer sends carries it, and why a refusal must not start to. So
    it is repeated only when it is the preset's own, word for word: that text is
    this repo's, and saying it back tells a reader nothing the preset table does
    not. A row whose command was edited is told to run its launch command
    without it being quoted.
    """
    preset = preset_row_for(getattr(cfg, "preset", None)) or {}
    shipped = str(preset.get("command") or "").strip()
    return shipped if shipped and (getattr(cfg, "command", None) or "").strip() == shipped else None


@dataclass(frozen=True)
class PingResult:
    """Whether one agent answered a prompt, and what to tell the operator if not."""

    ok: bool
    detail: str
    remedy: Remedy | None = None


def _probe_remote(cfg: Any, machine_id: str, done: Any) -> ProbeResult:
    """The free check for an agent on a registered machine: still registered, and verified?

    No ssh: this runs on every listing, and one machine slow to answer would hold
    the whole roster behind it. ``which`` here would answer for this computer,
    which is not where the agent runs, and a request from here would ask the
    wrong network for an endpoint behind the machine. What can be said for free
    is whether the registry still names a usable machine, the link's state, and
    what the last test recorded: for an acp row, its handshake, kept as a
    capability snapshot; a cli or openai row records nothing for free, so its
    verdict is the test's alone, kept beside the row (``last_test_*``), and the
    probe says to run one.
    """
    from raven.acp_client import remote
    from raven.ops import remote_path

    try:
        target = remote.machine(machine_id)
    except remote.RemoteMachineError as exc:
        return done("attention", str(exc), machine_id)
    where = f"runs on machine {target.label}"
    # The link's state is known here without a round trip: connected and
    # how many agents it carries, idle, or the sentence of its last failure.
    if (link := remote_path.nodes()) is not None and (said := link.status(machine_id).said()):
        where += f" ({said})"
    if getattr(cfg, "kind", None) != "acp":
        return done(
            "attention", f"{where}; nothing here can check it without reaching the machine -- run a test", machine_id
        )
    if getattr(cfg, "raven_model_transport", None) == "gateway":
        from raven.agent.subagent.backends.gateway_host import validate_gateway
        from raven.config.loader import load_config

        try:
            validate_gateway(cfg, cfg.raven_model, load_config())
        except (ValueError, OSError):
            return done("attention", f"{where}; check the Host gateway route and key policy", machine_id)
    snapshot = acp_snapshot_for(cfg)
    if snapshot is None:
        return done("attention", f"{where}; its ACP capabilities have not been recorded yet -- run a test", machine_id)
    if snapshot.stale:
        return done(
            "attention", f"{where}, but its launch config changed since the last test -- run a test", machine_id
        )
    if not getattr(snapshot, "model_menu_measured", True):
        return done("attention", f"{where}, but its model menu has not been measured yet -- run a test", machine_id)
    if not getattr(snapshot, "effort_measured", True):
        return done(
            "attention", f"{where}, but its reasoning-effort menu has not been measured yet -- run a test", machine_id
        )
    return done(snapshot.status, snapshot.detail, machine_id)


async def ping_agent(cfg: Any) -> PingResult:
    """Send one prompt and report whether the agent answered. Never raises.

    The second of two layers. The first -- `which` plus, for acp, the handshake --
    answers whether the agent is installed and has ACP switched on, and it is free.
    It cannot answer whether the agent can *work*: ACP has no authenticated-state
    field, so an agent that defers its credential to the first model call opens a
    session happily and fails afterwards. Six of thirteen registry agents measured
    on 2026-09-07 did exactly that.

    So this spends one call on the agent's own quota, which is why it is reached
    only from an explicit switch-on and never from a listing. A native Kimi Code
    ping that fails without a reason is asked once more in print mode
    (`kimi_code.explain`), which is a second call only when the failure has
    passed in between.

    It runs on a pool of its own, closed on the way out. The shared pool keys a
    connection on its launch arguments and ``cwd`` falls back to the caller's
    workspace, which here is a fresh temporary directory per call -- so a ping on
    the shared pool never matches a held connection and ``acquire`` retires every
    connection of that agent before opening its own. Measured 2026-09-20 against
    a live adapter: a second Connect pressed while the first was still running
    took the first one's connection down, and the first came back "did not answer
    a test message" for a failure raven had caused; a ping fired while that agent
    was serving a real run would have taken that run's connection with it.
    """
    # Function-level like the rest of this module's acp imports: the client family
    # is future shelf cargo and must not be named at import time.
    from raven.acp_client import npx_fetch
    from raven.acp_client import pool as acp_pool

    ready_ms, answer_s, wait_s = _ping_bounds(cfg)
    machine = (getattr(cfg, "machine", None) or "").strip()
    pool = acp_pool.AcpConnectionPool()
    scratch: ScratchDir | None = None
    reply: str | None = None
    failure: Exception | None = None
    try:
        scratch = ScratchDir("raven_subagent_ping_")
        backend = build_third_party_backend(
            cfg,
            # A stateful create commits a handle binding; a ping must not leave
            # that in the file the running gateway reads.
            registry=InstanceRegistry(path=scratch.path / "ping_instances.json"),
            timeout=answer_s,
            ready_timeout_ms=ready_ms,
            pool=pool,
        )
        # The row's own model, the way every dispatch of it runs: without
        # it the ping asked the agent's default, so a row pinned to another
        # model -- the fix for a default its provider refuses -- was judged
        # by the model it was pinned away from.
        pinned = optional_keyword(backend, "session_model", getattr(cfg, "model", None) or None)
        # On a registered machine the session directory is named by the
        # handle; one shared by every check leaves one directory there
        # rather than one per press.
        checked = {"instance": remote_check_handle()} if machine else {}
        if not machine and getattr(cfg, "kind", None) == "acp":
            # Ahead of the bounds, not inside them: a first download is npx's
            # work, not the handshake's, and one a bound ran out on was ended
            # half-installed (`npx_fetch`). The launch below then finds it done.
            await npx_fetch.ensure_fetched(
                getattr(cfg, "name", "") or "",
                getattr(cfg, "command", "") or "",
                env=getattr(cfg, "env", None),
                cwd=getattr(cfg, "cwd", None) or str(scratch.path),
            )
        reply = await asyncio.wait_for(
            backend.run(
                PROBE_PROMPT,
                task_id=f"ping-{uuid.uuid4().hex[:8]}",
                workspace=scratch.path,
                executor=None,
                **pinned,
                **checked,
            ),
            timeout=wait_s,
        )
    except asyncio.TimeoutError:
        said = f"it did not answer within {wait_s:.0f}s"
        # A diagnosis names a command to run here, and the agent is not here.
        run = None if machine else diagnose_hint_for(cfg)
        return PingResult(False, _silent_detail(said, run), Remedy("silent", run)) if run else PingResult(False, said)
    except Exception as exc:  # noqa: BLE001 - every failure is the answer, not a crash
        failure = exc
    finally:
        # The pool is this call's alone, so nothing else will ever close it, and a
        # pool left open holds the child process it launched for the rest of the
        # gateway's life -- one per press.
        await pool.close_all()
        # Only now that the pool has ended the agent: its processes ran in this
        # directory, and Windows will not remove one a live process works in.
        if scratch is not None:
            await scratch.remove()

    if failure is None and (reply or "").strip():
        # Copilot reports a refused model call as the assistant message of a
        # finished turn. A non-empty reply is not, on its own, a success.
        if github_copilot.applies(cfg) and (named := github_copilot.read(reply)) is not None:
            return PingResult(False, named[0][:_DETAIL_CAP], named[1])
        return PingResult(True, "it ran and replied")
    if machine:
        # The local follow-ups below -- asking the agent again in print mode,
        # reading this computer's node, a fix command offered to run -- all act
        # on this computer, and this agent is on another one.
        if failure is None:
            return PingResult(False, "it started and then answered nothing")
        from raven.acp_client.capabilities import npx_fetch_failure, npx_fetch_lead

        shown, answer = _said(failure)
        # npm's report reaches this side inside the node's own sentence
        # (`stderr tail: ...`) rather than in an `stderr` field, so that
        # sentence is the evidence read.
        unfetched = npx_fetch_failure((getattr(cfg, "command", None) or "").strip(), failure, shown)
        if unfetched is not None:
            return PingResult(False, _on_machine(f"{npx_fetch_lead(unfetched)}. It said: {shown}", machine))
        text, _fix = _refusal(cfg, shown, answer)
        return PingResult(False, _on_machine(text, machine))
    # An agent whose ACP answer leaves the reason out is asked for it its own way,
    # once the pool is closed, so the process asked is not racing the one pinged.
    if (explained := await kimi_code.explain(cfg, failure, prompt=PROBE_PROMPT)) is not None:
        detail, remedy = explained
        return PingResult(False, detail[:_DETAIL_CAP], remedy)
    if failure is not None:
        return PingResult(False, *(await asyncio.to_thread(_ping_refusal, cfg, failure)))
    return PingResult(False, "it started and then answered nothing")


async def _test_acp(cfg: Any, *, source: Source, elapsed: Any) -> TestResult:
    """Run an acp agent to reach its verdict, and remember what its handshake said.

    Two measurements, in that order, because they answer different questions.

    The handshake -- ``initialize`` plus ``session/new`` -- answers whether the
    agent is installed, speaks ACP and will open a session, and it is free. So it
    goes first, and a refusal there is the verdict: no prompt is spent on an
    agent that cannot take one.

    What it cannot answer is whether the agent *works*. ACP carries no
    authenticated-state field, so one that defers its credential to the first
    model call opens a session happily and fails afterwards; six of thirteen
    registry agents measured on 2026-09-07 did exactly that, and this test called
    every one of them ready. So the verdict is the agent's own answer to
    ``PROBE_PROMPT`` -- the bar `cli` has always had, and the one the enable gate
    already holds a connect to, which is what makes a green Test and a successful
    Connect mean the same thing.

    Two consequences worth stating. It **spends one call on the agent's own
    quota**, which this test did not before; it is reached only from an explicit
    press, since `subagents.test` is `run_test`'s one caller, and never from a
    listing or the boot backfill. And it launches the agent twice, because the
    handshake and the ping have different reuse rules -- the ping runs on a pool
    of its own so that it cannot retire a connection a real run is holding.

    Always connects live, deliberately skipping the probe: the probe reports the
    *recorded* snapshot, so consulting it here would replay a stale failure (one
    slow first `npx` download) as this test's verdict forever. A truly absent
    executable still fails fast -- launch raises before any timeout waits.
    """
    # A preset's snapshot is recorded too, and has to be: the page draws a
    # preset row's verdict from it -- a recorded credential refusal is what puts
    # "Sign-in needed" there -- so Test is that row's only way back. The store
    # keys on a fingerprint of the launch fields, so a record under a preset's
    # name is returned only to a config that launches the same way. Recorded off
    # the handshake either way, and never off the ping: the ping answers one
    # minute, while the menu and the statefulness it holds are launch facts.
    snapshot = await record_capabilities(cfg)
    reply = ", ".join(snapshot.available_models[:5]) or None
    if not snapshot.usable and getattr(cfg, "raven_model", None) is not None:
        return TestResult(cfg.name, source, "acp", False, snapshot.detail[:_DETAIL_CAP], reply, elapsed(), None)
    if not snapshot.usable and (machine := (getattr(cfg, "machine", None) or "").strip()):
        # The follow-ups below -- asking the agent again in print mode, a fix
        # command resolved on this computer's PATH, a crash read off this
        # computer's node -- act here, and the agent is there. Recorded with no
        # remedy: the one that applies is made on the machine, and a sign-in
        # command the page offered to copy would fix this computer.
        detail = _on_machine(snapshot.detail, machine) if snapshot.needs_auth else snapshot.detail
        return TestResult(cfg.name, source, "acp", False, detail[:_DETAIL_CAP], reply, elapsed(), None)
    if not snapshot.usable:
        # The handshake already classified the refusal (`needs_auth`, from the
        # agent's own answer), so the remedy is read off that verdict rather than
        # off this detail, whose "(auth methods: ...)" suffix names an
        # advertisement every working agent makes too. A launch that quit
        # before answering is read the way the connect reads it
        # (`_process_refusal`, off the event loop), so the two buttons name one
        # crash one way. Kimi Code refuses every session it cannot start with one
        # bare "Authentication required", signed out and broken config alike, so
        # it is asked which (`kimi_code.explain_refusal`).
        explained = await kimi_code.explain_refusal(
            cfg, snapshot.detail, needs_auth=snapshot.needs_auth, prompt=PROBE_PROMPT
        )
        if explained is not None:
            detail, remedy = explained[0][:_DETAIL_CAP], explained[1]
        elif snapshot.needs_auth:
            detail, remedy = snapshot.detail, _remedy_for(cfg)
        elif snapshot.unfetched:
            detail, remedy = snapshot.detail, Remedy("download", _shipped_command(cfg))
        else:
            # The snapshot's version is the one this handshake measured, so it
            # is the build that was asked -- the same fact the connect reads off
            # the failure it raises.
            read = await asyncio.to_thread(_process_refusal, cfg, snapshot.detail, snapshot.agent_version)
            detail, remedy = read or (snapshot.detail, None)
        return TestResult(cfg.name, source, "acp", False, detail, reply, elapsed(), remedy)
    answered = await ping_agent(cfg)
    if answered.ok and getattr(cfg, "raven_model_transport", None) == "gateway" and not cfg.machine:
        snapshot = await record_capabilities(cfg)
    # Verdict first on a failure, the handshake after it: "it connected and then
    # said nothing" is what went wrong, and the half that succeeded is the
    # context that separates it from an agent that is not installed.
    detail = snapshot.detail if answered.ok else f"{answered.detail}; {snapshot.detail}"
    return TestResult(cfg.name, source, "acp", answered.ok, detail, reply, elapsed(), answered.remedy)


def _launch_kw(cfg: Any) -> dict[str, Any]:
    """What a capability probe adds to start ``cfg`` the way the spawn path does.

    Measured without the keys a row borrows from Raven, an agent that answers a
    real task on Raven's key reports "Authentication required" and its row reads
    as broken. Nothing for a row that borrows none, so that call is unchanged.
    """
    lent = lent_key_env(cfg)
    return {"env": {**lent, **(getattr(cfg, "env", None) or {})}} if lent else {}


_CAPABILITY_READS: dict[str, object] = {}


async def record_capabilities(cfg: Any) -> Any:
    """Publish only the latest capability read for an Agent row."""
    token = object()
    _CAPABILITY_READS[cfg.name] = token
    try:
        return await _record_capabilities(cfg, token)
    finally:
        if _CAPABILITY_READS.get(cfg.name) is token:
            _CAPABILITY_READS.pop(cfg.name)


async def _record_capabilities(cfg: Any, token: object) -> Any:
    """Measure an acp entry's capabilities live and write them down; the snapshot.

    The one writer the manual test, the connect and the model-menu refresh
    (``subagents.refresh_models``) share. A connect proves the agent answers
    (``ping_agent``) but records nothing, so until now a row connected from the
    page stayed "capabilities not recorded -- run a test", stateless and
    menuless, until someone pressed Test or the gateway restarted into the boot
    backfill: no ``instance`` for it, no model pill, an attention dot on an agent
    that had just replied. The handshake this records costs no tokens, so the
    connect and the menu read can afford it.
    """
    from raven.acp_client.capabilities import SnapshotStore

    snapshot = await measure_capabilities(cfg)
    if _CAPABILITY_READS.get(cfg.name) is not token:
        return replace(
            snapshot, status="attention", stale=True, detail="A newer capability read superseded this result."
        )
    _note_menu_re_measured(snapshot, getattr(cfg, "name", "") or "")
    store = SnapshotStore()
    previous = store.load([cfg], allow_stale=True).get(cfg.name)
    record = _capability_record(cfg, snapshot, previous)
    store.record(record)
    return record if getattr(cfg, "raven_model", None) is not None else snapshot


async def measure_capabilities(cfg: Any) -> Any:
    """Verify the effective native or private model launch without publishing a snapshot."""
    from raven.acp_client.capabilities import (
        CapabilitySnapshot,
        mode_effort_choices,
        snapshot_fingerprint,
        verify_agent,
    )

    if getattr(cfg, "raven_model_transport", None) == "gateway":
        from raven.agent.subagent.backends.gateway_host import measure_gateway

        return await measure_gateway(cfg)
    if getattr(cfg, "raven_model", None) is None:
        return await verify_agent(cfg, **_launch_kw(cfg))
    from raven.agent.subagent.backends.model_reuse import ModelReuseError, model_session_meta, prepare_launch
    from raven.config.loader import load_config

    started = time.monotonic()
    fingerprint = snapshot_fingerprint(cfg)
    launcher_fingerprint = snapshot_fingerprint(cfg, include_model=False)
    try:
        launch = prepare_launch(cfg, cfg.raven_model, load_config())
        await launch.warm_catalog()
    except ModelReuseError as exc:
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint=fingerprint,
            launcher_fingerprint=launcher_fingerprint,
            status="attention",
            detail=f"{exc} Check the Raven model settings or use agent settings."[:_DETAIL_CAP],
            measured_at_ms=int(time.time() * 1000),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            effort_measured=False,
        )
    measured_cfg = cfg.model_copy(update={"command": launch.command})
    snapshot = await verify_agent(
        measured_cfg,
        env={**launch.env, **cfg.env},
        expected_models=launch.models,
        expected_version=launch.agent_version,
        session_meta=model_session_meta(cfg.preset),
    )
    modes = snapshot.available_modes
    if mode_efforts := mode_effort_choices(modes):
        allowed = {choice.value for choice in launch.filter_efforts(mode_efforts)} if snapshot.usable else set()
        modes = tuple(mode for mode in modes if mode.id in allowed)
    efforts = launch.filter_efforts(snapshot.effort_choices) if snapshot.usable else ()
    return replace(
        snapshot,
        fingerprint=fingerprint,
        launcher_fingerprint=launcher_fingerprint,
        effort_choices=efforts,
        effort_option=snapshot.effort_option if efforts else "",
        available_modes=modes,
        effort_measured=snapshot.effort_measured and snapshot.usable,
    )


def _capability_record(cfg: Any, snapshot: Any, previous: Any) -> Any:
    """Retain native choices and reuse transport capabilities only for the same private launch."""
    if getattr(cfg, "raven_model", None) is not None:
        if previous is not None and not snapshot.usable and not snapshot.agent_version:
            if (previous.launcher_fingerprint or previous.fingerprint) == snapshot.launcher_fingerprint:
                snapshot = replace(snapshot, agent_version=previous.agent_version)
        if previous is not None and previous.fingerprint == snapshot.fingerprint and not snapshot.usable:
            from raven.acp_client.capabilities import mode_effort_choices

            measured = snapshot
            modes = measured.available_modes or previous.available_modes
            if mode_effort_choices(modes):
                modes = measured.available_modes
            snapshot = replace(
                _test_record(measured, previous),
                agent_name=measured.agent_name or previous.agent_name,
                agent_version=measured.agent_version or previous.agent_version,
                protocol_version=measured.protocol_version or previous.protocol_version,
                effort_choices=measured.effort_choices,
                effort_option=measured.effort_option,
                effort_measured=measured.effort_measured,
                available_modes=modes,
            )
        return replace(
            snapshot,
            model_choices=getattr(previous, "model_choices", ()),
            available_models=getattr(previous, "available_models", ()),
            model_menu_measured=snapshot.model_menu_measured or bool(getattr(previous, "model_menu_measured", False)),
        )
    if previous is None or (snapshot.status == "ready" and getattr(snapshot, "model_menu_measured", True)):
        return snapshot
    return _test_record(snapshot, previous)


#: Raven's own rows this process has already re-measured for a menu and been
#: given none again. The reason below is the one re-measure reason nothing
#: invalidates, so it is the one that has to remember it has been spent.
_MENULESS_OWN_RE_MEASURED: set[str] = set()


def _measured_no_menu(snapshot: Any) -> bool:
    """A ready snapshot of one of raven's own agents that advertised no model."""
    return (
        snapshot is not None
        and getattr(snapshot, "agent_name", "") == "raven"
        and getattr(snapshot, "status", "") == "ready"
        and bool(getattr(snapshot, "model_menu_measured", False))
        and not getattr(snapshot, "model_choices", ())
    )


def _host_has_a_usable_provider() -> bool:
    """Does raven itself hold one provider credential?

    ``credential_status`` with ``include_external``, which is the predicate the
    model picker's own "configured" flag reads (``Config._provider_is_configured``):
    a sign-in lives in a token file, and asking without it reports every OAuth
    vendor usable on a host that has never been connected to anything -- exactly
    the host this bound is here to spare.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import credential_status
    from raven.providers.registry import find_by_name

    providers = load_config().providers
    names = [*type(providers).model_fields, *(providers.model_extra or {})]
    sections = ((name, providers.get(name)) for name in names)
    return any(
        section is not None and credential_status(name, section, spec=find_by_name(name), include_external=True).ok
        for name, section in sections
    )


def _own_row_missing_its_menu(snapshot: Any, name: str) -> bool:
    """A ready snapshot of one of raven's own agents that measured no model menu,
    worth spending a handshake on again.

    Raven's own acp agents run on this raven's provider catalogue, so a menu
    measured empty there is a handshake taken before that catalogue reached
    them, not a fact about the agent -- and nothing invalidates it: the launch
    config it was measured against has not moved, so the row would go on
    offering nothing for as long as the file survives. Only raven's own: a third
    party that really offers none would be relaunched at every boot to be told
    so again.

    Twice bounded, because a child raven genuinely advertises no model while the
    catalogue is empty (``acp.config_options``), and this reason re-arms itself
    on the record it writes. So: only once this raven has a credential of its
    own, which is the whole premise of the fallback, and only once per row per
    process, so a boot that is told "none" again does not go on paying for the
    same answer at every connect after it.
    """
    if not _measured_no_menu(snapshot) or name in _MENULESS_OWN_RE_MEASURED:
        return False
    return _host_has_a_usable_provider()


def _note_menu_re_measured(snapshot: Any, name: str) -> None:
    """Spend this row's one re-measure when the live answer is menuless again."""
    if _measured_no_menu(snapshot):
        _MENULESS_OWN_RE_MEASURED.add(name)


def capabilities_wanted(cfg: Any) -> bool:
    """Does this acp entry lack a fresh, complete capability record?

    Five cases: no snapshot, one whose launch config has changed, one written
    before the model menu was recorded, one minted from a live session and left
    with its effort menu unmeasured, or one of raven's own whose menu came back
    empty -- that last one bounded as ``_own_row_missing_its_menu`` bounds it.
    A recorded failure, a credential refusal included, is not one of them; the
    boot backfill re-measures those as well as these five. A row with a complete
    record keeps it -- a connect must not spend a handshake re-measuring what is
    already known.
    """
    if getattr(cfg, "raven_model_transport", None) == "gateway" and not cfg.machine:
        return True
    snapshot = acp_snapshot_for(cfg)
    if (
        snapshot is None
        or snapshot.stale
        or not getattr(snapshot, "model_menu_measured", True)
        or not getattr(snapshot, "effort_measured", True)
    ):
        return True
    return _own_row_missing_its_menu(snapshot, getattr(cfg, "name", "") or "")


def _test_record(snapshot: Any, previous: Any) -> Any:
    """What a new measurement writes down: its verdict always, its capabilities only
    when it reached them.

    A verify that fails before ``session/new`` -- a cold shim start, a machine
    under load, a login that lapsed -- carries no menu and no statefulness, and
    recorded whole it would cost the row both until the next success, silently:
    the verdict is visible, the loss of the previous measurement is not. So an
    unusable result keeps the previous record's capabilities under its own
    status and detail. Same reasoning as ``SnapshotStore.load`` gives for a
    stale row: the old capabilities are the weaker claim and self-heal, since a
    session that really cannot be reopened fails at ``session/load`` or
    ``session/resume`` and the backend starts fresh. ``previous`` is the last record for this agent, stale
    or not -- the roster reads a stale row's capabilities too, so a failed test
    after a config edit must not erase what it was trusting -- or ``None``,
    with nothing to keep. The record takes this test's fingerprint: it is a
    measurement of the config as it stands now, whatever it kept.

    A usable result keeps the previous menu too when it could not read its own
    (``model_menu_measured`` false): an agent that answered while its catalog
    read failed -- a Mira host that did not answer it -- has measured nothing about its models.
    """
    if previous is not None and snapshot.usable and not snapshot.model_menu_measured:
        if previous.model_menu_measured:
            return replace(
                snapshot,
                available_models=previous.available_models,
                model_choices=previous.model_choices,
                effort_choices=previous.effort_choices,
                effort_option=previous.effort_option,
                available_modes=previous.available_modes,
                model_menu_measured=True,
            )
        return snapshot
    if snapshot.usable or previous is None:
        return snapshot
    return replace(
        previous,
        fingerprint=snapshot.fingerprint,
        launcher_fingerprint=snapshot.launcher_fingerprint,
        agent_version=snapshot.agent_version
        or (
            previous.agent_version
            if (previous.launcher_fingerprint or previous.fingerprint) == snapshot.fingerprint
            else ""
        ),
        stale=False,
        status=snapshot.status,
        detail=snapshot.detail,
        needs_auth=snapshot.needs_auth,
        unfetched=snapshot.unfetched,
        measured_at_ms=snapshot.measured_at_ms,
        elapsed_ms=snapshot.elapsed_ms,
    )


def _measured_at(snapshot: Any) -> int | None:
    """When the record's verdict was measured; ``None`` for no record.

    Every measurement stamps its own time (``_test_record`` carries it over), and
    a menu relearn keeps the stamp it found, so a changed stamp means a newer
    verdict and nothing else does.
    """
    return None if snapshot is None else getattr(snapshot, "measured_at_ms", 0)


_SCHEDULED = False
"""One auto-verify per process. Manual Test runs and probe=true listings are
peer paths to this backfill, not causes to run it again."""

_VERIFY_TASKS: set[asyncio.Task] = set()
"""The running backfill task, if any. Kept by reference: asyncio holds only a
weak reference to a task it did not create, and an unrefed task can be collected
mid-run with a "Task was destroyed but it is pending!" warning at exit."""


class _PresetRow:
    """A registry-row shape around a preset, so one backfill serves both halves.

    The registry holds configured agents only. Everything the reader has not
    connected yet is therefore invisible to it -- which is exactly the set whose
    Connect button is about to promise something the agent will refuse.
    """

    __slots__ = ("config", "enabled", "kind", "name")

    def __init__(self, config: Any) -> None:
        self.config = config
        self.name = getattr(config, "name", "")
        self.kind = "acp"
        self.enabled = False


def _unconfigured_acp_preset_rows(
    configured: set[tuple[str, str | None]] | set[str],
    *,
    configured_here: set[str] | None = None,
    path: str | None,
) -> list[Any]:
    """Shipped acp presets this machine could actually answer for.

    ``configured`` is every live row as ``(name, preset)``. The preset travels
    beside the name because a hand-written row may hold a Mira preset's old
    shipped name without being that preset; ``mirasim_presets.holds_legacy_name``
    is the rule the roster and this backfill read for it, so under that rule a
    preset is skipped here only by a row that is that preset. The ``set[str]``
    form is still accepted for a caller that holds only names; a name is then
    the whole answer, with no provenance to read.

    Three filters, each for its own reason. A configured name is the registry
    half's already -- resolved the way an add resolves a selector, so a row saved
    under a preset's former display name counts as the preset it is and is not
    handshaken a second time. A non-acp preset has no handshake to record -- an openai
    row's credential is settled by the free ``/models`` probe and a cli row is
    never handshaken at all. And a command that does not resolve -- or a shim
    whose agent does not (``SHIM_REQUIRED_EXECUTABLES``), or a Mira row with
    no host to reach (``mirasim_presets.presence``), which ``_probe_acp`` reads
    as missing or as waiting on the app just the same -- is one whose verdict
    the free probe already reached for nothing: launching it to learn the same
    thing is the cost this filter exists to refuse. The shim half matters most
    where the command is Raven's own interpreter, which resolves on every machine.

    ``configured`` carries every stored row's name and recorded preset, and a
    preset whose shipped name one of them already occupies is withheld: two rows
    of one name are unusable on any computer, the same rule the roster applies
    to every row.
    ``configured_here`` covers only the rows that run on this computer (``machine``
    empty) and is the set the preset keys are resolved from: each such row's name,
    and the key its own ``preset`` field records, because a local row saved under
    a name of its own still occupies its preset in the roster. A row on a
    registered machine holds the preset there, so it is absent from this set --
    its former display name must not talk this computer out of the handshake the
    roster still offers. Absent, both halves of each pair answer, for a caller
    that holds one set.

    ``path`` is the login shell's, captured once by the caller -- the same PATH
    ``_probe_acp`` resolves against. Reading this process's instead would answer
    a different question from the one the row on screen was answered with, and
    skip an agent the page is reporting as installed.
    """
    from raven.config.schema import SubagentsConfig

    pairs = {(item, None) if isinstance(item, str) else item for item in configured}
    held_names = {name for name, _ in pairs}
    key_source = held_names if configured_here is None else configured_here
    configured_keys = {preset_key_for(name) for name in key_source}
    if configured_here is None:
        # This branch answers both halves itself; without the recorded presets a
        # row saved under a name of its own would be handshaken again.
        configured_keys |= {preset for _, preset in pairs if preset}
    wanted = [
        preset
        for preset in third_party_subagent_presets()
        if preset.get("kind") == "acp" and preset.get("name") not in held_names
    ]
    wanted = [preset for preset in wanted if preset.get("preset") not in configured_keys]
    here = []
    mirasim: tuple[str, str] | None = None
    for preset in wanted:
        try:
            argv = command_argv((preset.get("command") or "").strip())
        except ValueError:
            continue
        if not argv or shutil.which(argv[0], path=path or None) is None:
            continue
        key = str(preset.get("preset") or "")
        requirement = SHIM_REQUIRED_EXECUTABLES.get(key)
        if requirement is not None and shutil.which(requirement[0], path=path or None) is None:
            continue
        if is_mirasim_preset_name(key):
            if any(mirasim_presets.holds_legacy_name(name, held, key) for name, held in pairs):
                continue
            # Asked once for all of Mira's rows: what their handshake needs is a
            # host to reach, and `_probe_acp` reads a row without one as not here.
            if mirasim is None:
                mirasim = mirasim_presets.presence(login_shell_env(), path=path or None)
            if mirasim[0] != "running":
                continue
        here.append(preset)
    if not here:
        return []
    try:
        # Validated as one list, the way the row builder reads the same table:
        # these are shipped entries, so a failure here is a packaging fault, not
        # a user's typo, and it must not take the boot with it.
        return [_PresetRow(cfg) for cfg in SubagentsConfig(agents=here).agents]
    except Exception as exc:  # noqa: BLE001
        logger.warning("acp presets cannot be read for auto-verify: {}", exc)
        return []


def schedule_snapshot_verification(manager: Any) -> asyncio.Task | None:
    """Verify every enabled acp agent whose capability snapshot is missing, stale or a failure.

    Before this, the snapshot -- the record an acp row's ``stateful`` and
    ``can_resume`` are read from -- was written only by the UI Test button and a
    ``probe: true`` listing, so a fresh install reported zero stateful rows and
    the ``/new-instance`` picker hid those agents until someone opened a page
    and clicked. Backgrounded so a slow adapter (a first ``npx`` fetch) cannot
    delay startup; fire-and-forget, because a failure leaves the row stateless
    with the snapshot's own detail rather than breaking the boot, and is
    measured again at the next start. Verification costs no model tokens
    (handshake plus a throwaway ``session/new``).
    """
    global _SCHEDULED
    if _SCHEDULED:
        return None
    registry = getattr(manager, "registry", None)
    if registry is None:
        # A mounted stack's subagents implementation is not the manager this
        # backfill was written against (tests substitute a stub without one);
        # scheduling nothing is the correct degradation, not a missing feature.
        return None
    _SCHEDULED = True
    live = list(registry.rows())
    rows = [row for row in live if getattr(row, "kind", None) == "acp" and getattr(row, "enabled", False)]
    # No early return on an empty list any more: the shipped presets are the
    # other half of the work, and whether any of them is on this machine cannot
    # be answered here -- that needs the login shell's PATH, and this is the
    # synchronous side.
    # Every row's name still hides a preset of that exact name (two rows of one
    # name are unusable anywhere), but only the rows that run here may hide a
    # preset by key: a machine row holds its preset there, and this computer
    # still offers it. A local row's recorded `preset` travels beside its name,
    # so one saved under a name of its own suppresses the preset the roster also
    # withholds, instead of handshaking it again under the shipped name.
    configured_here: set[str] = set()
    for row in live:
        cfg = getattr(row, "config", None)
        if str(getattr(cfg, "machine", "") or "").strip():
            continue
        configured_here.add(getattr(row, "name", ""))
        preset = str(getattr(cfg, "preset", "") or "")
        if preset:
            configured_here.add(preset)
    task = asyncio.create_task(
        _verify_missing_snapshots(
            manager,
            rows,
            configured={
                (getattr(row, "name", ""), getattr(getattr(row, "config", None), "preset", None)) for row in live
            },
            configured_here=configured_here,
        )
    )
    _VERIFY_TASKS.add(task)
    task.add_done_callback(_VERIFY_TASKS.discard)
    return task


async def _verify_missing_snapshots(
    manager: Any,
    rows: list[Any],
    *,
    configured: set[tuple[str, str | None]] | set[str] | None = None,
    configured_here: set[str] | None = None,
) -> None:
    """One verification per row whose snapshot is missing, stale or a failure, sequentially, never raising.

    Sequential, not concurrent: every acp verify spawns a child process, and a
    machine with a slow adapter among several would otherwise launch them all at
    once at boot. After the run the table is refreshed so the rows rebuilt at
    startup pick up the snapshots this task just recorded -- the alternative is
    a roster that reports an agent stateful and dispatches it stateless until
    the next restart or hot-apply. The newest measurement wins: a row measured
    while its handshake was in flight -- a manual Test, a connect -- keeps that
    verdict, whatever the handshake returned.
    """
    from raven.acp_client.capabilities import SnapshotStore

    # After the configured rows, never before: those are the ones a run can
    # dispatch to this minute, and a slow preset adapter ahead of them would hold
    # the roster's own capabilities back behind an agent nobody has asked for yet.
    path: str | None = None
    if configured is not None:
        path = await _captured_login_path()
        await mirasim_presets.ensure_agents()
        rows = [
            *rows,
            *_unconfigured_acp_preset_rows(configured, configured_here=configured_here, path=path),
        ]
    # Asked once, and only once a Mira preset is about to be handshaken: the
    # question launches the adapter, which waits for the host's agent list to settle.
    mirasim_has: frozenset[str] | None = None
    mirasim_asked = False
    store = SnapshotStore()
    # Optional: a caller's own stand-in (tests substitute a bare `record`-only
    # object) may not carry it, and its absence must not itself force a
    # re-verify -- see `SnapshotStore.has_model_menu` for what it detects.
    has_model_menu = getattr(store, "has_model_menu", None)
    recorded = False
    for row in rows:
        cfg = getattr(row, "config", None)
        if cfg is None:
            continue
        if (getattr(cfg, "machine", None) or "").strip():
            # A verify of a row on a registered machine logs in there and
            # starts the agent, and an unattended boot does neither: the
            # listing says "run a test", and that press is the owner's own.
            continue
        try:
            snapshot = acp_snapshot_for(cfg)
            name = getattr(row, "name", "") or ""
            outdated_menu = snapshot is not None and has_model_menu is not None and not has_model_menu(name)
            # Three reasons to re-measure besides staleness: a record written
            # from before the model menu (above), a failed verification, and one
            # of raven's own that came back with an empty menu. Staleness asks
            # whether the launch config moved, and neither signing in nor
            # configuring a provider moves it -- so a recorded refusal never goes
            # stale, and the row it came from would go on saying "Sign-in needed"
            # across every restart after the sign-in that cured it.
            refused = getattr(snapshot, "needs_auth", False)
            menuless_own = _own_row_missing_its_menu(snapshot, name)
            failed_before = snapshot is not None and snapshot.status != "ready"
            if (
                snapshot is not None
                and not snapshot.stale
                and not outdated_menu
                and not refused
                and not menuless_own
                and not failed_before
                and getattr(snapshot, "effort_measured", True)
            ):
                continue
            agent_id = mirasim_agent_id(getattr(cfg, "preset", None)) if isinstance(row, _PresetRow) else ""
            if agent_id:
                if not mirasim_asked:
                    mirasim_asked = True
                    mirasim_has = await mirasim_presets.installed_agents(path=path)
                own_host = any(key in (getattr(cfg, "env", None) or {}) for key in mirasim_presets.HOST_ENV_KEYS)
                if mirasim_has is not None and agent_id not in mirasim_has and not own_host:
                    logger.debug("acp agent {!r}: Mira lists no {} on its host; not handshaken", name, agent_id)
                    continue
            result = await measure_capabilities(cfg)
            _note_menu_re_measured(result, name)
            # Read again with nothing awaited between here and the write: the
            # handshake held the row for up to the ready timeout. A measurement
            # recorded meanwhile -- a manual Test, a connect -- is newer evidence
            # than this one and stands. A dispatch relearning the agent's menus
            # measures nothing and keeps the stamp, so it does not stop this
            # write, and a failure below is kept over the re-read record, menus
            # included.
            current = acp_snapshot_for(cfg)
            if _measured_at(current) != _measured_at(snapshot):
                logger.info("acp agent {!r}: auto-verify {} superseded by a newer measurement", name, result.status)
                continue
            # Replace an old failure with what this attempt actually measured.
            # Failed rows are retried next boot, so a timeout is not a permanent
            # verdict. A formerly working row still keeps its old capabilities.
            if (
                getattr(cfg, "raven_model", None) is not None
                or result.status == "ready"
                or getattr(result, "needs_auth", False)
                or failed_before
            ):
                record = _capability_record(cfg, result, current)
                store.record(record)
                recorded = True
            logger.info("acp agent {!r}: auto-verify {}", name, result.status)
        except Exception as exc:  # noqa: BLE001 - a failed verify must not sink the rest
            logger.warning("acp agent {!r}: auto-verify failed: {}", getattr(row, "name", ""), exc)
    if recorded:
        refresh = getattr(manager, "refresh_agents", None)
        if refresh is not None:
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001 - a refresh failure is not worth the boot
                logger.warning("acp: refreshing the agent table after auto-verify failed: {}", exc)


__all__ = [
    "capabilities_wanted",
    "measure_capabilities",
    "record_capabilities",
    "PROBE_PROMPT",
    "PingResult",
    "ProbeResult",
    "ProbeStatus",
    "Source",
    "TEST_TIMEOUT_SECONDS",
    "TestResult",
    "ping_agent",
    "probe_all",
    "probe_one",
    "run_test",
    "schedule_snapshot_verification",
]
