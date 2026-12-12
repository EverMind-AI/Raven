#!/usr/bin/env python
"""Host-side launcher for Raven-Code -- the B side, on installed raven.

The retired vendored Raven-Code carried a whole fork
checkout; this product carries its assets only, and as of the exec-target
swap the process it starts is installed raven itself. Two hostings, the
fork launcher's own pair:

- ``--acp`` (what the roster row spawns): render the config, then serve
  ``python -m raven acp`` on this interpreter with inherited stdio. POSIX
  replaces the launcher; Windows keeps it alive until the server exits.
  Every turn uses build_runtime, like the host's TUI and gateway.
- ``--task`` / ``--prompt-file``: the one-turn CLI adjudication hosting.
  One call is one turn; the same ``--session <id>`` across calls is a
  multi-turn conversation. The launcher renders, runs ``raven agent -m``
  on the installed raven, and owes the caller the fork launcher's five
  commitments: a task-first preamble, a transcript verdict (the answer is
  what the agent committed, never a replay of a previous turn's), a
  working-tree footprint footer, a workspace pinned per conversation with
  a contradicting ``--workspace`` refused, and exit 124 for the one-shot
  deadline (the agent's own stop or the launcher's kill), kept distinct
  from exit 1.

The fork's coding conduct rides the rendered config now, not the process
environment: ``plugins.dirs`` names the code-flow plugin and its slice flips
the flow on (per D6). Worktree isolation retired with the write gate: nothing
locks a checkout, and the flow tells every session so, with the standing rule
to re-read a file immediately before writing it. The launch contract is
otherwise the fork launcher's: refuse
without any LLM key before any process starts, seed the fork's TOOLS.md
wording into the state partition, refresh untouched seeds, keep secrets out of
the published config and in a 0600 rendered copy whose parent decides the data dir.

Serving ACP, stdout belongs to the protocol and diagnostics go to stderr.
Hosting a CLI turn, stdout carries the answer and nothing else -- the
caller's backend folds non-empty stderr into the conversation -- so
diagnostics go to ``launcher.log`` in the conversation's state directory;
``--verbose`` mirrors them for a human running this by hand.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from pydantic import ValidationError

from raven.config import product_render as render
from raven.home import raven_home
from raven.utils.atomic_io import atomic_replace

if TYPE_CHECKING:
    from raven.cli._agent_result import AgentResult

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "config.json"
PLUGINS_DIR = HERE / "plugins"
FLOW_PLUGIN_ID = "code-flow"
GUIDE = PLUGINS_DIR / FLOW_PLUGIN_ID / "prompts" / "TOOLS_CODE.md"
#: The coding conduct the model reads as ``agent.md`` beside the host identity:
#: one variant per model family, the fork's split (its per-family prompt files).
CONDUCT_DEFAULT = PLUGINS_DIR / FLOW_PLUGIN_ID / "prompts" / "CODE_CONDUCT_default.md"
CONDUCT_ANTHROPIC = PLUGINS_DIR / FLOW_PLUGIN_ID / "prompts" / "CODE_CONDUCT_anthropic.md"
#: The phased discipline for changing code, held apart from the conduct that
#: carries it and spliced in through a sentinel -- the fork's own shape
#: (``{{SE_DISCIPLINE}}``), and the reason is the same: it is the one section
#: whose effect is worth measuring on its own, so it has to be removable
#: without touching a word of the rest. Byte-identical in both variants, so
#: one file serves both.
CONDUCT_DISCIPLINE = PLUGINS_DIR / FLOW_PLUGIN_ID / "prompts" / "CODE_DISCIPLINE.md"
DISCIPLINE_SENTINEL = "{{DISCIPLINE}}"
CONDUCT_RELATIVE = Path("agent_memory") / "profile" / "agent.md"
#: The product identity, seeded as ``soul.md`` the way raven-research seeds
#: its own. Bootstrap renders soul.md first; without a seed of ours the
#: one-turn CLI hosting's workspace sync writes trunk's template there -- a
#: personal assistant with a personality -- in front of the coding conduct,
#: while the ACP hosting (no sync) reads none, so the two hostings disagreed.
SOUL = HERE / "soul.md"
SOUL_RELATIVE = Path("agent_memory") / "profile" / "soul.md"

PRODUCT = "raven-code"

# Effort overlays over the baseline config. `config.json` is the complete
# default (high) profile; each overlay carries the one knob its tier moves, so
# the provider wiring and the tool surface exist in exactly one place.
MODES_DIR = HERE / "modes"
# The ids are the host's own tier ladder (medium / high / max): the host clamps
# its session tier onto the rungs an agent offers by name, and a rung it cannot
# rank would leave the agent on its default rather than guess. The baseline IS
# the high profile, so it needs no overlay file; the others do.
BASELINE_MODE = "high"
#: Maximum time reserved for deliverables, reporting, and persistence.
WRAPUP_MARGIN_SECONDS = 120
# What a client's mode picker shows, and what the dispatching model reads when
# it chooses a tier for a task. The copy lives here rather than in the overlay
# files because it is product text about the choice, not config the agent reads.
MODE_LABELS = {
    "medium": (
        "Medium",
        "Lighter reasoning. For a small, well-specified change, a question about the code, "
        "or an explanation; the cheapest and fastest tier.",
    ),
    "high": (
        "High",
        "Standard reasoning, the default. Right for an ordinary fix, feature or failing test "
        "unless the request says otherwise.",
    ),
    "max": (
        "Max",
        "Deepest reasoning. For a hard bug, a cross-file refactor, or when the user has "
        "explicitly asked for the most thorough attempt; the slowest and most expensive tier.",
    ),
}
# The one top-level key an overlay may carry, and under it the one knob.
OVERLAY_KEYS = frozenset({"agents"})
EFFORT_KEY = "reasoningEffort"

# Where each secret belongs in the config the engine loads; keys stay out of
# config.json because that file is published.
SECRET_SLOTS = {
    "CODE_API_KEY": ("providers", "custom", "apiKey"),
    "CODE_SERPER_API_KEY": ("tools", "web", "search", "apiKey"),
    "CODE_JINA_API_KEY": ("tools", "web", "jinaApiKey"),
}

# These two land in the pre-vendor leaves, which trunk reads only after an
# empty vendor slot; the host's slot is not inherited over them.
OWN_WEB_KEYS = {"serper": "CODE_SERPER_API_KEY", "jina": "CODE_JINA_API_KEY"}

# The LLM key never inherits per-slot: its absence switches the whole LLM
# block to host inheritance (see render_config), so it stays out of the
# optional fallback loop.
REQUIRED_SECRETS = ("CODE_API_KEY",)

_DEFAULT_HOST_WORKSPACE = "~/.raven/workspace"
_EXIT_FAILED = 1
_EXIT_USAGE = 2
_EXIT_AUTH = 10
_EXIT_CONFIGURATION = 15
_EXIT_TIMEOUT = 124
_EXIT_CANCELLED = 130
_WINDOWS_STATUS_CONTROL_C_EXIT = 0xC000013A

_LOG_FILE: Path | None = None
_VERBOSE = False


class _MissingModelCredentials(SystemExit):
    pass


def env_value(name: str) -> str | None:
    """This product's settings lookup: the process environment, then ``.env``."""
    return render.env_value(name, env_file=HERE / ".env")


def _expand_path(value: str, setting: str, *, resolve: bool = False) -> Path:
    try:
        path = Path(value).expanduser()
        return path.resolve() if resolve else path
    except RuntimeError as exc:
        raise ValueError(f"Invalid {setting} path {value!r}: {exc}") from exc


def host_agent_home() -> Path:
    """The Agent home the host raven is configured to use.

    Read from the host config rather than assumed: an operator who moved
    ``agents.defaults.workspace`` moved every product's state with it, and a
    launcher pinning ``raven_home()/workspace`` regardless would silently
    relocate this product's sessions. The schema-default spelling resolves to
    the place it means.
    """
    raw = ((render.host_config().get("agents") or {}).get("defaults") or {}).get("workspace")
    if isinstance(raw, str) and raw.strip():
        configured = raw.strip()
        if configured == _DEFAULT_HOST_WORKSPACE:
            return raven_home() / "workspace"
        return _expand_path(configured, "Agent home")
    return raven_home() / "workspace"


def state_root() -> Path:
    """Everything this product persists lands here, never in this folder."""
    raw = env_value("CODE_STATE_ROOT")
    if raw:
        override = _expand_path(raw, "CODE_STATE_ROOT")
        return override if override.is_absolute() else host_agent_home() / override
    return host_agent_home() / "subagent_sessions" / PRODUCT


def log(message: str) -> None:
    """Record a diagnostic without contaminating the reply channel.

    Serving ACP, stdout is the protocol and stderr is free: diagnostics go
    straight to stderr. Hosting a CLI turn (``_LOG_FILE`` set), the caller's
    backend folds non-empty stderr into the conversation as if the agent had
    said it, so diagnostics go to the conversation's launcher.log and only
    ``--verbose`` mirrors them to stderr.
    """
    if _LOG_FILE is None or _VERBOSE:
        print(message, file=sys.stderr, flush=True)
    if _LOG_FILE is not None:
        with _LOG_FILE.open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")


# Pristine guide and conduct seeds from before per-file seed receipts existed.
# Digests recognize exact product text, so an untouched copy is not backed up.
_LEGACY_GUIDE_DIGESTS = frozenset(
    {
        "7d0dc36934316639000b486d2775e2581b1378472b29841bdc67231570576657",
        "bfd21b466b22dc3d851eedcfcc9219610d88b7622ba9fa84895a8379b35be6f9",
        "e64bb8409b14a883a075cb5afec9a1d56786cbfb502cb13b20e470e86d4b433d",
        "b1b3980cf6cd91b4ae78c9a5b9a9ec3d089147ecea23ae2dfe943e83cebe1c69",
    }
)

_LEGACY_CONDUCT_DIGESTS = frozenset(
    {
        "6702142378f6c7e65b1053a1c60b5fc826b0ae1f0efe03977fce9ea30fc807fe",
        "7a14f80c2e947f854d2282031ab61f065d2539f27576fac38e294e2c7ae6bc7f",
        "b9a8e109f77c36244cd16290b93488c985f461534ae3b9fd6f7a6d7d2541a667",
        "bad49cf7efb520c98ad55a1305d3f096be7a43c531ff3c4ab0500fb9e02dd781",
    }
)


def _seed_prompt(target: Path, wanted: str | None, pristine: set[str] | frozenset[str] = frozenset()) -> None:
    """Regenerate a product-owned prompt file, or remove it when ``wanted`` is None.

    ``write_generated`` decides what an edit in place is and backs it up
    before writing. The receipt this launcher kept before that function
    existed still names the last text it wrote, so it counts as one more
    pristine digest and is dropped once the shared receipt replaces it.

    A raven older than ``write_generated`` -- a home tree copied out by a
    newer wheel serves an older checkout too -- seeds the file once instead,
    and says that it will not be refreshed or removed.
    """
    generate = getattr(render, "write_generated", None)
    if generate is None:
        if wanted is not None:
            render.seed_once(target, lambda: wanted)
        log(f"[run] {target.name}: this raven predates regenerated prompts; seeded once, never refreshed or removed")
        return
    old_receipt = target.with_name(f".{target.name}.code-flow.sha256")
    try:
        previous = {old_receipt.read_text(encoding="ascii").strip()}
    except (OSError, UnicodeDecodeError):
        previous = set()
    try:
        generate(
            target,
            wanted,
            owner=PRODUCT,
            legacy_digests=pristine | previous,
            notify=lambda message: log(f"[run] {message}"),
        )
        old_receipt.unlink(missing_ok=True)
    except (OSError, UnicodeDecodeError) as exc:
        raise SystemExit(f"error: cannot regenerate {target}: {exc}") from exc


def seed_guide(partition: Path) -> None:
    """Regenerate the tool guide; an operator's own lines go in ``TOOLS.local.md``."""
    _seed_prompt(partition / "TOOLS.md", GUIDE.read_text(encoding="utf-8"), _LEGACY_GUIDE_DIGESTS)


def conduct_source(model: str | None) -> Path:
    """Which conduct variant a model reads: the anthropic family gets the fork's
    anthropic prompt (tone, objectivity, todo guidance), everyone else the
    shared default. The family is read off the routed model id the way the
    fork's identity_prompts did: by substring, so a gateway prefix
    (``anthropic/claude-opus-5.5``) and a bare id both resolve."""
    lowered = (model or "").lower()
    if "claude" in lowered or "anthropic" in lowered:
        return CONDUCT_ANTHROPIC
    return CONDUCT_DEFAULT


def render_conduct(model: str | None, *, discipline: bool = True) -> str:
    """The conduct as the model reads it: the family's variant, with the
    discipline spliced in or left out. The sentinel never survives either way.
    """
    text = conduct_source(model).read_text(encoding="utf-8")
    block = ""
    if discipline:
        block = CONDUCT_DISCIPLINE.read_text(encoding="utf-8").rstrip("\n") + "\n"
    rendered = text.replace(DISCIPLINE_SENTINEL + "\n", block).replace(DISCIPLINE_SENTINEL, block.rstrip("\n"))
    if DISCIPLINE_SENTINEL in rendered:
        raise SystemExit(f"error: {conduct_source(model)} still carries {DISCIPLINE_SENTINEL} after rendering")
    return rendered


def conduct_settings() -> dict:
    """What this product's own settings say about the conduct.

    Same lookup as every other setting (the process environment, then this
    folder's ``.env``): the switch belongs to raven-code, and a host config
    never has to know this prompt exists.
    """
    out: dict = {}
    for name, key in (("CODE_CONDUCT", "enabled"), ("CODE_CONDUCT_DISCIPLINE", "discipline")):
        raw = env_value(name)
        if raw is None or not raw.strip():
            continue
        out[key] = raw.strip().lower() not in _OFF
    return out


def seed_soul(partition: Path) -> None:
    """Write the product identity as the partition's ``soul.md``.

    The workspace sync only creates what is missing, so a file written before
    the engine starts is the one bootstrap reads on both hostings. Regenerated
    on every launch; an operator's own lines go in ``soul.local.md``.
    """
    _seed_prompt(partition / SOUL_RELATIVE, SOUL.read_text(encoding="utf-8"))


def seed_conduct(partition: Path, model: str | None) -> None:
    """Write the configured conduct, regenerated on every launch.

    Bootstrap reads agent.md after the product identity. Model-family,
    discipline and product updates all reach it. Turning conduct off removes
    the copy this product wrote instead of leaving it resident; an edited
    copy is the operator's, and stays.
    """
    settings = conduct_settings()
    wanted = (
        render_conduct(model, discipline=settings.get("discipline", True)) if settings.get("enabled", True) else None
    )
    pristine = _LEGACY_CONDUCT_DIGESTS | {hashlib.sha256(text.encode()).hexdigest() for text in pristine_conducts()}
    _seed_prompt(partition / CONDUCT_RELATIVE, wanted, pristine)


def pristine_conducts() -> set[str]:
    """Every composition this product could have written, so a file that is
    still one of them can be replaced and a file that is not is left alone."""
    return {
        render_conduct(model, discipline=discipline)
        for model in (None, "anthropic/claude")
        for discipline in (True, False)
    }


#: Off switch for the working directory's own instruction files (``AGENTS.md``
#: and its equivalents), contributed to each turn's system message. On by
#: default -- a person joining a repository reads them, and so should this.
#: A run that must judge the model alone turns them off here,
#: without editing a config.
PROJECT_FILES_SETTING = "CODE_PROJECT_FILES"
#: The product's spelling of off, for every on/off setting it reads.
_OFF = frozenset({"0", "false", "no", "off", "disabled"})


def superseded_host_tools() -> dict[str, str]:
    """The host names this product's tool face replaces under another name.

    Imported from the plugin that owns the table rather than restated here:
    the launcher stays stdlib-only (this is the product's own module, the same
    seam raven-research uses to render its prompts) and there is one place to
    edit when the face changes.
    """
    if str(PLUGINS_DIR / FLOW_PLUGIN_ID) not in sys.path:
        sys.path.insert(0, str(PLUGINS_DIR / FLOW_PLUGIN_ID))
    from code_flow.tools import SUPERSEDED_HOST_TOOLS

    return dict(SUPERSEDED_HOST_TOOLS)


def default_project_files() -> list[str]:
    """The coding set of instruction-file names, from the plugin that reads them."""
    if str(PLUGINS_DIR / FLOW_PLUGIN_ID) not in sys.path:
        sys.path.insert(0, str(PLUGINS_DIR / FLOW_PLUGIN_ID))
    from code_flow.flow import PROJECT_FILES

    return list(PROJECT_FILES)


def project_files_off() -> bool:
    """Whether this product's settings turn the checkout's own files off.

    Absent means on: the slice decides the names. Only an explicit off value
    empties the list.
    """
    raw = env_value(PROJECT_FILES_SETTING)
    return bool(raw and raw.strip()) and raw.strip().lower() in _OFF


def overlay_effort(overlay: dict) -> str | None:
    """The one knob a tier moves, read strictly; ``None`` for the baseline's empty diff.

    An overlay naming anything else would be declared and then ignored by the
    engine's mode profile, which is exactly the silent no-op the refusal here
    exists to prevent.
    """
    if not overlay:
        return None
    defaults = (overlay.get("agents") or {}).get("defaults") or {}
    extra = sorted(set(overlay.get("agents") or {}) - {"defaults"}) + sorted(set(defaults) - {EFFORT_KEY})
    if extra:
        raise SystemExit(
            f"error: a raven-code mode overlay moves {', '.join(extra)}; a tier moves only agents.defaults.{EFFORT_KEY}"
        )
    effort = defaults.get(EFFORT_KEY)
    if not isinstance(effort, str) or not effort.strip():
        raise SystemExit(f"error: a raven-code mode overlay names no agents.defaults.{EFFORT_KEY}")
    return effort.strip()


def resolve_mode(overlay: dict) -> tuple[None, dict]:
    overlay_effort(overlay)
    return None, {}


def render_config(
    source: Path,
    partition: Path,
    mode: str | None = None,
    *,
    unattended: bool = False,
    timeout: int | None = None,
) -> Path:
    """Write a copy of ``source`` with the secrets merged in, under ``partition``.

    The partition is the rendered file's parent and the pinned Agent home, so
    the runtime data dir and transcripts stay in this host-owned partition; the
    working directory repository work happens in stays a separate path (the ACP
    session cwd, or ``--workspace``). ``mode`` is which effort tier sessions
    start in; the source stays the baseline whatever the tier. ``unattended``
    says this hosting has nobody to answer a permission prompt -- see the
    ask-tier note below. ``timeout`` is the caller's deadline for this turn:
    rendered into the code flow's slice as a turn clock, minus the wrap-up
    margin, so the loop stops itself instead of being killed mid-call.
    """
    config = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"Config at {source} must be a JSON object")
    host = render.host_config()

    render.apply_secret_slots(config, host, slots=SECRET_SLOTS, required=REQUIRED_SECRETS, lookup=env_value)

    if (inherit_web := getattr(render, "inherit_web_vendors", None)) is not None:
        if carried := inherit_web(config, host, own_keys=OWN_WEB_KEYS, lookup=env_value):
            log(f"[run] web: vendor keys from the host ({', '.join(carried)})")

    llm_key = REQUIRED_SECRETS[0]
    if env_value(llm_key):
        defaults = config.get("agents", {}).get("defaults", {})
        log(f"[run] llm: own key (provider={defaults.get('provider')} model={defaults.get('model')})")
    else:
        taken = render.inherit_llm(config, host)
        if not taken:
            # A home tree copied out by a newer wheel also serves an older checkout, so this
            # can run on a raven that predates inherit_refusal; that one refuses without the reason.
            explain = getattr(render, "inherit_refusal", None)
            reason = f" ({explain(config, host)})" if explain else ""
            raise _MissingModelCredentials(
                f"error: {llm_key} is not set and the host's model cannot be inherited{reason}; "
                f"put the key in {HERE / '.env'} (see .env.example), export it, or configure a "
                f"provider in the host raven"
            )
        log(f"[run] llm: inherited from the host ({taken})")

    partition = partition.resolve()
    defaults = config.setdefault("agents", {}).setdefault("defaults", {})
    defaults["workspace"] = str(partition)

    plugins = config.setdefault("plugins", {})
    plugins["dirs"] = [str(PLUGINS_DIR)]
    flow_slice = plugins.setdefault("config", {}).setdefault(FLOW_PLUGIN_ID, {})
    # The launcher flips the flow on for its own renders, so a custom --config
    # lacking the code-flow slice still gets the product's conduct. setdefault,
    # so an operator's explicit false still opts out.
    flow_slice.setdefault("enabled", True)
    # The tool face rides the same switch shape as the flow: on for the
    # product's own renders, an explicit false in a custom config opts out. It
    # is a section of the same slice, so the flow and the tools have one switch
    # each and neither drags the other along.
    tools_slice = flow_slice.setdefault("tools", {})
    tools_slice.setdefault("enabled", True)
    # The tool fence travels through the slice because a plugin factory cannot
    # read it: these tools replace the host's own by name, and the host grants
    # its own the workspace root only when tools.restrictToWorkspace is on.
    # Rendered rather than defaulted, so the replacements are fenced exactly
    # when the originals would have been.
    tools_slice["restrictToWorkspace"] = bool((config.get("tools") or {}).get("restrictToWorkspace", False))
    # The shell's knobs travel the same way as the fence: the host's own
    # tools.exec values and the sandbox backend, rendered into the slice so the
    # exec factory can match the host's defaults and refuse to replace a
    # sandboxed shell. maxTimeout is the product's own knob (trunk has none)
    # and stays whatever config.json's slice says.
    exec_slice = tools_slice.setdefault("exec", {})
    host_tools = config.get("tools") or {}
    host_exec = host_tools.get("exec") or {}
    # A timeout that is not a positive whole number is no setting, the way the
    # live reader (raven/config/live.py exec_timeout) reads it. Forwarded raw, a
    # zero would bound every command at zero seconds.
    host_timeout = host_exec.get("timeout")
    exec_slice["timeout"] = (
        host_timeout
        if isinstance(host_timeout, int) and not isinstance(host_timeout, bool) and host_timeout > 0
        else 60
    )
    exec_slice["pathAppend"] = host_exec.get("pathAppend", "")
    # The sandbox the rendered config runs in: write_rendered gives a product the
    # host's OpenShell sandbox after this slice is built, so the slice asks the
    # same question rather than reading the product's own backend. A raven that
    # predates the question keeps the product's own.
    inherited = getattr(render, "inherited_sandbox", lambda _host: None)(host)
    exec_slice["sandboxBackend"] = (inherited or host_tools.get("sandbox") or {}).get("backend", "none")
    if tools_slice.get("enabled"):
        # One capability, one name. Where this face serves a host capability
        # under a different name, the host's name is withheld -- read from the
        # plugin's own table so adding a tool is a line beside the tool, not an
        # edit here, and only while the face is actually being served: written
        # into config.json it would outlive the switch and leave a product with
        # the face off unable to find a file at all.
        disabled = config.setdefault("tools", {}).setdefault("disabledTools", [])
        for host_name in superseded_host_tools():
            if host_name not in disabled:
                disabled.append(host_name)
    # The checkout's own instruction files ride the flow slice like the tool
    # face does: named for the product's own renders, an explicit list in a
    # custom config wins, and the off setting empties the list rather than
    # deleting the key (a missing key would fall back to the names below).
    flow_slice.setdefault("projectFiles", default_project_files())
    if project_files_off():
        flow_slice["projectFiles"] = []
        log(f"[run] project files: off ({PROJECT_FILES_SETTING})")
    if unattended:
        # FlowConfig accepts either spelling, so a custom config's own false has
        # to survive: only a slice naming neither is switched on for this render.
        if "verifyDeliverables" not in flow_slice and "verify_deliverables" not in flow_slice:
            flow_slice["verifyDeliverables"] = True
        # The ask tier has nobody to ask on this hosting: one CLI turn prints
        # a reply and exits, so the gate refuses every write and every command
        # instead of prompting (measured 2026-09-08: the model could not edit
        # one line and reported the task incomplete), and trunk's own one-shot
        # spine names this the operator's call. Builtin refusals (the
        # catastrophic-command list) hold in every mode, and an explicit
        # permissions block in a custom config wins.
        config.setdefault("permissions", {}).setdefault("mode", "full")
    else:
        # The ACP hosting used to inherit trunk's default because that default
        # was the ask tier; it has since moved to smart, where a reviewer
        # speaks for that tier and lets most of it through. That is a product
        # decision about raven's own surfaces, and this is not one of them:
        # the person here is in an editor, watching an agent work on their
        # checkout, and the prompt is how they see each write before it lands.
        # Pinned rather than inherited so the tier stops moving under them.
        config.setdefault("permissions", {}).setdefault("mode", "ask")

    # Declared, not merged: the engine composes a profile per session from the
    # catalogue over session/set_mode, and --mode only picks the starting entry.
    catalogue = render.mode_catalogue(
        MODES_DIR,
        MODE_LABELS,
        baseline=BASELINE_MODE,
        overlay_keys=OVERLAY_KEYS,
        resolve=resolve_mode,
    )
    if mode and mode not in catalogue:
        raise SystemExit(f"error: no overlay for mode {mode!r} under {MODES_DIR}")
    if catalogue:
        acp = config.setdefault("acp", {})
        acp["modes"] = catalogue
        acp["defaultMode"] = mode or BASELINE_MODE
        log(f"[run] modes: {', '.join(catalogue)} (default {acp['defaultMode']})")

    if timeout:
        slice_ = config.setdefault("plugins", {}).setdefault("config", {}).setdefault(FLOW_PLUGIN_ID, {})
        slice_["wallClockSeconds"] = max(10, int(timeout) - WRAPUP_MARGIN_SECONDS)

    partition.mkdir(parents=True, exist_ok=True)
    seed_guide(partition)
    seed_soul(partition)
    seed_conduct(partition, defaults.get("model"))
    render.sweep_stale_renders(partition)
    # The mode pinned above is the hosting's, so it holds under the host's
    # permission set. A raven that predates that set inherits only the host's
    # refusals, which leave the mode alone already.
    keep = {"keep_own_mode": True} if hasattr(render, "inherit_host_permissions") else {}
    return render.write_rendered(config, partition, own_plugins=(FLOW_PLUGIN_ID,), **keep)


def render_acp_config(source: Path, mode: str | None = None) -> Path:
    """The ACP hosting's render: the acp partition.

    The partition is the engine's Agent home and must sit OUTSIDE the host
    Agent home (the host hands its home over as the session cwd, and the
    runtime refuses a cwd that contains the engine's home) -- so it comes
    from the shared placement helper, not from the state root. Everything
    else this product keeps (repos, per-instance buckets) is work and stays
    under CODE_STATE_ROOT; CODE_ACP_HOME overrides the home alone.
    """
    acp_state = render.product_acp_home(PRODUCT, override=env_value("CODE_ACP_HOME")).resolve()
    return render_config(source, acp_state, mode=mode)


def serve(args: argparse.Namespace) -> int:
    """Serve installed raven's ``raven acp`` on this process's stdio.

    After rendering, the launcher serves ``python -m raven acp``
    on this interpreter with inherited stdio. POSIX exec preserves the pid;
    Windows waits for the child so the rendered config's owner stays alive.
    No finally-unlink around it: the fork's own sweep
    docstring concedes that promise is one a SIGKILLed process group never
    keeps, and the pid-liveness sweep in render_config is the cleaner that
    actually runs.
    """
    rendered = render_acp_config(Path(args.config).resolve(), mode=getattr(args, "mode", None))
    log(f"[run] serve {sys.executable} -m raven acp (config {rendered})")
    argv = [sys.executable, "-m", "raven", "acp", "--config", str(rendered)]
    if sys.platform == "win32":
        raise SystemExit(subprocess.call(argv))
    os.execv(sys.executable, argv)
    raise AssertionError("unreachable: execv does not return")


def safe_name(value: str) -> str:
    """Fold a conversation id into one path segment.

    The gateway sends a uuid, but this is a CLI flag anyone can set, and it
    names a directory: ``--session ../../elsewhere`` must not escape the
    state root.
    """
    cleaned = "".join(c if c.isalnum() or c in "-_." else "_" for c in value.strip())
    cleaned = cleaned.strip(".") or "unnamed"
    return cleaned[:120]


def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("git")
    if executable is None:
        raise RuntimeError("git is required for Raven-Code workspace reporting")
    return subprocess.run([executable, *args], cwd=str(cwd), capture_output=True, text=True)


def session_file(partition: Path, workspace: Path, conversation: str) -> Path:
    """Where installed raven will keep this conversation's transcript.

    Computed by raven's own SessionManager rather than reproduced here: the
    grouping (the project slug of the launch directory) and the id escaping
    are its functions, and re-implementing them would silently point at the
    wrong file the next time either changes. The turn below runs with
    ``cwd=workspace`` so the subprocess derives the same group this
    computation does. The fork probed its checkout by subprocess for the same
    facts; installed raven can simply be imported.
    """
    from raven.session.manager import SessionManager
    from raven.utils.paths import project_slug

    manager = SessionManager(partition, project_slug=project_slug(workspace), project_dir=workspace)
    return manager.session_path(f"cli:{conversation}")


def count_lines(path: Path) -> int:
    """Lines already in the transcript, so a resumed turn can skip them.

    A resumed turn appends to the file it continues, so without this the
    previous turn's answer is still the last assistant row and a turn that
    produced nothing would be reported as a success carrying stale text.
    """
    if not path.is_file():
        return 0
    with path.open(encoding="utf-8") as stream:
        return sum(1 for _ in stream)


def extract_answer(path: Path, skip_lines: int = 0) -> str | None:
    """Return the last assistant answer written past ``skip_lines``, or None.

    A row carrying ``tool_calls`` is a step, not an answer, and empty
    assistant rows are dropped before they reach disk, so the last assistant
    row with text and no tool calls is the reply the agent committed.
    """
    answer: str | None = None
    with path.open(encoding="utf-8") as stream:
        for index, line in enumerate(stream):
            if index < skip_lines:
                continue
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("_type") == "metadata":
                continue
            if row.get("role") != "assistant" or row.get("tool_calls") or row.get("turn_ended") or row.get("silent"):
                continue
            content = row.get("content")
            if isinstance(content, str) and content.strip():
                answer = content.strip()
    return answer


def describe_changes(repo: Path) -> str:
    """Summarise the working-tree footprint of a run, when the workspace is a checkout.

    A name-and-count summary rather than a patch: the agent edits the
    caller's real files, so what the caller needs from the reply is where to
    look. The diff itself is already in their working tree, and ``git diff``
    shows it better than a copy pasted into conversation.
    """
    status = git("status", "--porcelain", cwd=repo)
    if status.returncode != 0:
        return ""
    lines = [line for line in status.stdout.splitlines() if line.strip()]
    if not lines:
        return "no files were changed in the working tree"
    stat = git("diff", "--stat", cwd=repo)
    body = "\n".join(lines[:40])
    if len(lines) > 40:
        body += f"\n... and {len(lines) - 40} more"
    tail = stat.stdout.strip().splitlines()[-1:] if stat.returncode == 0 else []
    summary = f"working tree of {repo} after this run:\n{body}"
    if tail:
        summary += f"\n{tail[0].strip()}"
    return summary


def build_task(task: str, workspace: Path, *, resuming: bool, sealed: bool = False) -> str:
    """Prefix the task with the facts about this run the agent cannot discover.

    On a resumed turn the history is already in context, so the preamble
    states only what changed. Left out, the agent reads a fresh "you are
    working in" line against files it remembers creating and treats it as a
    contradiction.
    """
    where = (
        f"You are continuing in {workspace}, the same directory as earlier in this conversation, "
        f"so anything you left there is still present."
        if resuming
        else (
            f"You are working in {workspace}, the directory the caller works in. Files already "
            f"there are theirs and your edits change them for real."
        )
    )
    access = "Work only in this directory." if sealed else "You can read and write anywhere on this host."
    # Task first, environment after. The order is not cosmetic: everos
    # extracts a memory from each turn by summarising the message, and with
    # the preamble leading it stored the runtime context instead of the work.
    return (
        f"{task}\n\n"
        f"---\n"
        f"Environment: {where} {access} Nobody is watching "
        f"this run - there is no channel to ask a question on, so where the task is ambiguous "
        f"choose the most defensible option and say which assumption you made. Your reply is the "
        f"whole report the caller receives."
    )


def resolve_workspace(state_dir: Path, override: str | None) -> Path:
    """Return the workspace, keeping it stable across turns.

    The default is this process's cwd, which is the host agent's session
    workspace: the gateway starts a cli subagent there, and inheriting it is
    what puts this agent on the caller's files rather than in a private
    directory of its own. Sessions are bucketed by the workspace, so a later
    turn arriving with a different cwd would be a *different* conversation
    with no history - the first turn's path is recorded here and replayed.
    """
    pointer = state_dir / "workspace"
    recorded = pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else None

    if override:
        workspace = _expand_path(override, "--workspace", resolve=True)
        if recorded and recorded != str(workspace):
            raise SystemExit(
                f"error: this conversation is already bound to {recorded}; {workspace} would be a "
                f"new conversation with no history. Drop --workspace to continue it."
            )
        workspace.mkdir(parents=True, exist_ok=True)
    elif recorded:
        return Path(recorded)
    else:
        workspace = Path.cwd().resolve()

    pointer.write_text(str(workspace) + "\n", encoding="utf-8")
    return workspace


def _read_agent_result(path: Path, returncode: int | None) -> AgentResult | None:
    from raven.cli._agent_result import AgentResult

    try:
        result = AgentResult.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None
    return result if returncode is None or result.exit_code == returncode else None


def _read_timeout_result(path: Path | None) -> AgentResult | None:
    result = _read_agent_result(path, None) if path is not None else None
    if result is None or result.exit_code == _EXIT_TIMEOUT:
        return result
    # An error or cancellation the child filed before it hung is the actionable
    # ending; the hard kill that follows must not relabel it as a timeout.
    if result.status in ("error", "cancelled"):
        return result
    # Everything else is relabelled, a provisional ``completed`` included: that
    # status says the turn finished, and it did, but the run had not -- which is
    # why the launcher killed it. A killed run reported as exit 0 would tell a
    # verifier the process exited cleanly. The two statuses above are kept
    # because they are endings a caller acts on; completion is not one here.
    # A refusal is still the actionable ending, and ``can_grade`` reads it from
    # the 124 record; the relabel must not erase the category it came with.
    category = "actions_refused" if result.error_category == "actions_refused" else None
    return result.model_copy(
        update={
            "status": "interrupted",
            "stopped_by": "timeout",
            "exit_code": _EXIT_TIMEOUT,
            "error_category": category,
        }
    )


class _ProcessResult(NamedTuple):
    status: Literal["completed", "interrupted", "error", "cancelled"]
    exit_code: int
    stopped_by: str | None = None
    error_category: str | None = None


def _process_result(returncode: int | None, *, required: bool) -> _ProcessResult:
    if returncode is None:
        return _ProcessResult("interrupted", _EXIT_TIMEOUT, stopped_by="timeout")
    if returncode < 0:
        return _ProcessResult("interrupted", 128 - returncode, stopped_by="signal")
    if returncode == _EXIT_CANCELLED or (sys.platform == "win32" and returncode == _WINDOWS_STATUS_CONTROL_C_EXIT):
        return _ProcessResult("cancelled", _EXIT_CANCELLED, stopped_by="cancelled")
    if returncode == _EXIT_TIMEOUT:
        # A child that exits 124 without a readable result still stopped at its
        # one-shot deadline; the launcher's kill uses ``returncode is None``.
        return _ProcessResult("interrupted", _EXIT_TIMEOUT, stopped_by="wall_clock")
    if returncode:
        # Windows permits the same status for an ordinary exit and external termination.
        code = _EXIT_FAILED if sys.platform == "win32" else returncode
        return _ProcessResult("error", code, error_category="agent_exit")
    if required:
        return _ProcessResult("error", _EXIT_FAILED, error_category="missing_result")
    return _ProcessResult("completed", 0)


def _turn_clock_module() -> Any:
    """The core's one-shot clock module, or None when the core predates it.

    A core older than the module itself, not merely older than the hooks in it:
    it has neither, so both probes at the call site answer as they do for a
    missing symbol. Only the module's absence means an older core: one that is
    installed but cannot import its own dependencies is broken, and that error
    must surface instead of silently downgrading ``--timeout`` and ``--usage-dir``.
    """
    try:
        turn_clock = importlib.import_module("raven.agent.turn_clock")
    except ModuleNotFoundError as exc:
        # A halted import (``None`` in ``sys.modules``) raises this too, naming
        # the module itself: both are the module's absence, not a broken core.
        if exc.name not in {"raven", "raven.agent", "raven.agent.turn_clock"}:
            raise
        return None
    return turn_clock


def _run_agent_process(
    argv: list[str], *, workspace: Path, started: float, timeout: int, usage_dir: str | None
) -> subprocess.CompletedProcess[str]:
    env = None
    if timeout or usage_dir is not None:
        turn_clock = _turn_clock_module()

        env = os.environ.copy()
        # The budget is best effort by design: a core without ``OneShotBudget``
        # still runs the task, stopping itself at the rendered wall clock as it
        # always did, and the hard kill below stays its outer bound.
        # ``--usage-dir`` has no such fallback -- the caller named a file that
        # would stay empty -- so it fails instead of degrading.
        if timeout and turn_clock is not None and hasattr(turn_clock, "OneShotBudget"):
            budget = turn_clock.OneShotBudget.for_timeout(started, timeout, WRAPUP_MARGIN_SECONDS)
            env[turn_clock.ONE_SHOT_BUDGET_ENV] = budget.encode()
        if usage_dir is not None:
            if turn_clock is None or not hasattr(turn_clock, "ONE_SHOT_USAGE_DIR_ENV"):
                raise ValueError("--usage-dir requires a Raven core that supports it")
            env[turn_clock.ONE_SHOT_USAGE_DIR_ENV] = str(_expand_path(usage_dir, "--usage-dir", resolve=True))
    remaining = started + timeout - time.monotonic() if timeout else None
    if remaining is not None and remaining <= 0:
        raise subprocess.TimeoutExpired(argv, timeout)
    return subprocess.run(argv, cwd=str(workspace), timeout=remaining, capture_output=True, text=True, env=env)


def _interrupted_answer_note(
    *,
    code: int,
    hard_timeout: int | None,
    signal_number: int | None,
    windows_cancelled: bool,
    preserved_failure: str | None = None,
    error_category: str | None = None,
) -> str:
    if preserved_failure == "error":
        category = f" ({error_category})" if error_category else ""
        return (
            f"failed: Raven-Code reported exit code {code}{category}; "
            "this answer was committed before the process stopped"
        )
    if preserved_failure == "cancelled":
        return "cancelled: Raven-Code reported a cancellation; this answer was committed before the process stopped"
    if hard_timeout is not None:
        return f"timed out: killed after {hard_timeout}s, after this answer was committed"
    if code == _EXIT_TIMEOUT:
        return "timed out: Raven-Code reached its deadline after this answer was committed"
    if signal_number is not None:
        return f"killed by signal {signal_number}: this answer was committed before the process died"
    if windows_cancelled:
        return "cancelled: this answer was committed before the process stopped"
    return ""


def _preserved_failure(result: AgentResult | _ProcessResult, *, timed_out: bool) -> str | None:
    """The status an error or cancellation filed before a hard kill keeps."""
    if timed_out and not isinstance(result, _ProcessResult) and result.status in ("error", "cancelled"):
        return result.status
    return None


def _hard_timeout_line(
    result: AgentResult | _ProcessResult, code: int, timeout: int, preserved_failure: str | None
) -> str:
    """The line a hard-killed run prints when no answer was committed."""
    if preserved_failure == "error":
        category = f" ({result.error_category})" if result.error_category else ""
        return f"FAILED: Raven-Code reported exit code {code}{category}. See {_LOG_FILE}"
    if preserved_failure == "cancelled":
        return f"CANCELLED: Raven-Code reported a cancellation before the hard deadline. See {_LOG_FILE}"
    return f"TIMEOUT: Raven-Code was killed after {timeout}s before it committed an answer. See {_LOG_FILE}"


def run_task(args: argparse.Namespace) -> int:
    """Host one adjudicated CLI turn on installed raven's ``raven agent -m``.

    The turn runs with ``cwd=workspace`` so raven groups the session by the
    project the work happens in, and the transcript this launcher judges is
    the one that subprocess writes. The fork passed two skill flags here
    (--wait-skill-extract / --flush-skill-buffer); installed raven has
    neither, and extraction is the everos plugin's own store path rather
    than a launcher concern, so nothing is lost by their absence (verdict
    D5, re-read when the skill lane opened).
    """
    started = time.monotonic()
    result_path = getattr(args, "result_json", None)
    # A launcher copied to Raven home can also be used by an older checkout.
    try:
        import raven.cli._agent_result as result_module
    except ModuleNotFoundError as exc:
        if exc.name != "raven.cli._agent_result":
            raise
        result_module = None
    rc: int | None = None

    def finish(result: AgentResult | _ProcessResult, code: int, *, committed: bool = False) -> int:
        if result_path is None:
            return code
        fields = {
            "exit_code": code,
            "agent_exit_code": rc,
            "answer_committed": committed,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        try:
            if not isinstance(result, _ProcessResult):
                result.model_copy(update=fields).write(result_path)
            elif result_module is not None:
                result_module.AgentResult(**(result._asdict() | fields)).write(result_path)
            else:
                record = {
                    "schema_version": 1,
                    "iterations": None,
                    "model": None,
                    "usage": None,
                    **result._asdict(),
                    **fields,
                }
                atomic_replace(result_path, json.dumps(record, indent=2) + "\n", mode=0o600)
        except OSError as exc:
            print(f"FAILED: could not write --result-json: {exc}", flush=True)
            return code or _EXIT_CONFIGURATION
        return code

    def fail(code: int, category: str, detail: str) -> int:
        print(f"FAILED: {detail}", flush=True)
        return finish(_ProcessResult("error", code, error_category=category), code)

    if result_path is not None and result_module is None:
        return fail(
            _EXIT_CONFIGURATION,
            "configuration",
            "--result-json requires a Raven core that supports one-shot result records",
        )

    if getattr(args, "mode", None) is not None:
        return fail(_EXIT_USAGE, "usage", "--mode applies to --acp only")
    if args.timeout < 0:
        return fail(_EXIT_USAGE, "usage", "--timeout must be non-negative")

    try:
        task = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.task
    except (OSError, UnicodeError) as exc:
        return fail(_EXIT_USAGE, "usage", f"could not read --prompt-file: {exc}")
    if not task or not (task := task.strip()):
        return fail(_EXIT_USAGE, "usage", "pass a non-empty --task or --prompt-file")

    global _LOG_FILE, _VERBOSE
    rendered = None
    try:
        conversation = args.session or args.job or f"run-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        state_dir = (state_root() / f"instance-{safe_name(conversation)}").resolve()
        state_dir.mkdir(parents=True, exist_ok=True)
        _VERBOSE = args.verbose
        _LOG_FILE = state_dir / "launcher.log"
        source = _expand_path(args.config, "--config", resolve=True)
        rendered = render_config(source, state_dir, unattended=True, timeout=args.timeout)
        workspace = resolve_workspace(state_dir, args.workspace)
        transcript = session_file(state_dir, workspace, conversation)
        pre_lines = count_lines(transcript)
    except _MissingModelCredentials as exc:
        return fail(_EXIT_AUTH, "auth", str(exc))
    except (OSError, ValueError, SystemExit) as exc:
        if rendered is not None:
            rendered.unlink(missing_ok=True)
        return fail(_EXIT_CONFIGURATION, "configuration", str(exc))

    resuming = pre_lines > 0
    required_tool = getattr(args, "require_tool", None)
    required_tool_args = ["--require-tool", required_tool] if required_tool else []

    argv = [
        sys.executable,
        *(["-P"] if required_tool_args else []),
        "-m",
        "raven",
        "agent",
        *required_tool_args,
        "--config",
        str(rendered),
        "--workspace",
        str(workspace),
        # The full `cli:<id>` form on every turn, first included: it is
        # returned unchanged by the resolver, so it creates the session when
        # absent and resumes it when present. Never `--continue` - it picks
        # "the most recent cli session", which is a race between parallel
        # workers sharing a workspace.
        "--session",
        f"cli:{conversation}",
        "--no-markdown",
    ]
    log(
        f"[run] workspace={workspace} cwd={Path.cwd()} turn={'resume' if resuming else 'first'} "
        f"timeout={args.timeout or 'none'} transcript={transcript}"
    )

    timed_out = False
    child_outcome = None
    scratch = None
    child_result = None
    try:
        if result_module is not None:
            scratch = tempfile.TemporaryDirectory(dir=state_dir)
            child_result = Path(scratch.name) / "result.json"
            argv.extend(("--result-json", str(child_result)))
        proc = _run_agent_process(
            [*argv, "-m", build_task(task, workspace, resuming=resuming, sealed=getattr(args, "sealed", False))],
            workspace=workspace,
            timeout=args.timeout,
            started=started,
            usage_dir=getattr(args, "usage_dir", None),
        )
        rc = proc.returncode
        if child_result is not None:
            child_outcome = _read_agent_result(child_result, rc)
        stderr_tail = (proc.stderr or "").strip().splitlines()[-5:]
    except subprocess.TimeoutExpired:
        timed_out = True
        stderr_tail = ["timed out"]
        child_outcome = _read_timeout_result(child_result)
    except KeyboardInterrupt:
        rc, stderr_tail = _EXIT_CANCELLED, []
    except (ValueError, SystemExit) as exc:
        return fail(_EXIT_CONFIGURATION, "configuration", str(exc))
    except OSError as exc:
        return fail(_EXIT_CONFIGURATION, "configuration", f"could not start Raven: {exc}")
    finally:
        try:
            rendered.unlink(missing_ok=True)
        finally:
            if scratch is not None:
                try:
                    scratch.cleanup()
                except OSError as exc:
                    log(f"[run] could not remove the temporary child result directory: {exc}")
    elapsed = int(time.monotonic() - started)
    log(f"[run] exit={rc} elapsed={elapsed}s")
    for line in stderr_tail:
        log(f"[run]   {line}")

    answer = None
    if transcript.is_file():
        answer = extract_answer(transcript, pre_lines)
    elif timed_out:
        # Not "no transcript found": after a kill the absence is a consequence
        # of the kill, and reporting it as the finding is what put "no
        # transcript" in front of a user whose run had actually timed out.
        log("[run] no transcript: killed before the agent wrote one")
    else:
        log("[run] no transcript found")
    # Held before the fallbacks below overwrite `answer` with a sentence about
    # the run: only a value that came out of the transcript is the agent's own
    # answer, and only that one can be described as having been committed.
    committed = answer is not None
    log(f"[run] answer_chars={len(answer or '')}")
    result = child_outcome or _process_result(rc, required=result_path is not None)
    if result_module is not None and isinstance(result, _ProcessResult):
        result = result_module.AgentResult(**result._asdict(), elapsed_ms=0)
    code = result.exit_code
    deadline_reached = timed_out or code == _EXIT_TIMEOUT
    signal_number = -rc if rc is not None and rc < 0 else None
    windows_cancelled = sys.platform == "win32" and result.status == "cancelled"
    preserved_failure = _preserved_failure(result, timed_out=timed_out)
    if (
        code
        and not deadline_reached
        and not (committed and (signal_number is not None or windows_cancelled))
        and not (args.keep_going and not isinstance(result, _ProcessResult) and result.can_grade())
    ):
        category = f" ({result.error_category})" if result.error_category else ""
        print(f"FAILED: Raven-Code exited {code}{category}. See {_LOG_FILE}", flush=True)
        return finish(result, code, committed=committed)

    changes = describe_changes(workspace) if (workspace / ".git").exists() else ""
    if changes:
        log(f"[run] {changes.splitlines()[0]}")

    if answer is None and timed_out:
        line = _hard_timeout_line(result, code, args.timeout, preserved_failure)
        log(f"[run] {line}")
        print(line, flush=True)
        return finish(result, code)
    elif answer is None and deadline_reached:
        line = f"TIMEOUT: Raven-Code reached its deadline before it committed an answer. See {_LOG_FILE}"
        log(f"[run] {line}")
        print(line, flush=True)
        return finish(result, code)
    elif answer is None:
        log("[run] FAILED: no answer was committed")
        if not code and result.status == "completed":
            if isinstance(result, _ProcessResult):
                result = result._replace(status="error", error_category="no_answer")
            else:
                result.status, result.error_category = "error", "no_answer"
        if not args.keep_going:
            print(f"FAILED: Raven-Code produced no answer (no answer was committed). See {_LOG_FILE}", flush=True)
            return finish(result, _EXIT_FAILED)
        answer = "(no answer committed)"

    out = [answer]
    note = _interrupted_answer_note(
        code=code,
        hard_timeout=args.timeout if timed_out else None,
        signal_number=signal_number,
        windows_cancelled=windows_cancelled,
        preserved_failure=preserved_failure,
        error_category=result.error_category,
    )
    if committed and note:
        out.append(f"\n--- {note}")
    if changes:
        out.append(f"\n--- {changes}")
    print("\n".join(out), flush=True)
    final_code = code if deadline_reached or signal_number is not None or windows_cancelled else 0
    return finish(result, final_code, committed=committed)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Raven-Code: serve ACP on stdio, or host one CLI turn")
    parser.add_argument("--acp", action="store_true", help="serve ACP on stdio (what the roster row spawns)")
    parser.add_argument("--task", help="the coding task (one-turn CLI hosting)")
    parser.add_argument("--prompt-file", help="file holding the task (alternative to --task)")
    # The gateway substitutes {agent_id} here: a uuid it mints on the first
    # turn of a conversation and replays on every later one.
    parser.add_argument("--session", help="conversation id; turns sharing one continue the same session")
    parser.add_argument("--job", help="state directory name for a run by hand (default: a unique name)")
    parser.add_argument("--workspace", help="work in this directory instead of the inherited cwd")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument(
        "--mode", choices=sorted(MODE_LABELS), help="the effort tier sessions start in (with --acp only)"
    )
    # No wall-clock cap by default: a real coding task has no predictable
    # length, and a killed run produces nothing at all. The per-LLM-call and
    # per-command limits stay: those bound a stall, not a long task.
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="seconds; 0 (default) means no time limit and no tool-iteration cap",
    )
    parser.add_argument("--sealed", action="store_true", help="describe an externally isolated workspace")
    parser.add_argument("--require-tool", help="wait for a configured tool before a one-turn coding task")
    parser.add_argument("--keep-going", action="store_true", help="exit 0 for task failures so a verifier can grade")
    parser.add_argument("--result-json", type=Path, help="write the one-turn result as JSON")
    parser.add_argument("--usage-dir", help="write incremental token usage and deadline timing to this directory")
    parser.add_argument("--verbose", action="store_true", help="mirror diagnostics to stderr; never when spawned")
    args = parser.parse_args()
    if args.acp:
        if args.result_json is not None or args.usage_dir is not None:
            option = "--result-json" if args.result_json is not None else "--usage-dir"
            parser.error(f"{option} applies to one-turn CLI hosting only")
        return serve(args)
    return run_task(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit as exc:
        # A setup error the caller caused (no task, a workspace that
        # contradicts the conversation) has to reach them as the reply.
        # stderr would too - the backend folds it in - but only when it
        # decides stderr is non-empty, so the reliable channel is stdout,
        # same as every other failure here. Numeric exits pass through.
        if isinstance(exc.code, str):
            print(exc.code, flush=True)
            sys.exit(1)
        raise
