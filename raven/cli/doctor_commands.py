"""``raven doctor`` — health check (static + optional --probe).

Default mode is zero-network, millisecond-fast. ``--probe`` sends one
chat exchange via :func:`raven.core.provider_stack.send_probe`.

Exit codes:
  0  — all green (and probe ok if requested)
  1  — static check failed (install incomplete / config missing, empty,
       unparseable, or not a JSON object / schema invalid / unresolved routing)
  2  — static checks ok but ``--probe`` failed, or the memory backend is
       missing or reports faults (lets CI distinguish from 1)

``raven doctor --help`` states the same three codes for the user.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import typer
from rich.console import Console
from rich.markup import escape

from raven import __logo__
from raven.cli._helpers import print_probe_troubleshooting
from raven.contracts.memory import BackendHealth, HealthCheck
from raven.core.plugin_stack import (
    SHIPPED_DEFAULT_BACKEND,
    everos_plugin_installed,
    everos_plugin_missing_note,
)
from raven.core.provider_stack import send_probe

if TYPE_CHECKING:
    from raven.config.raven import RavenConfig
    from raven.config.schema import Config

console = Console()


@dataclass
class PathsInfo:
    config_path: str
    config_exists: bool
    config_valid: bool = False
    config_invalid_reason: str = ""
    workspace_path: str = ""
    workspace_exists: bool = False


@dataclass
class RoutingInfo:
    model: str
    provider: Optional[str]
    max_tokens: int
    context_window_tokens: Optional[int]


@dataclass
class FeaturesInfo:
    channels_enabled: list[str] = field(default_factory=list)
    channels_missing_deps: list[str] = field(default_factory=list)
    channels_missing_dep_reasons: dict[str, str] = field(default_factory=dict)
    channels_missing_deps_need_sdk_hint: bool = False
    skill_forge_enabled: bool = False
    # The global config, which is the file this command reads. A conversation
    # can override the mode for its own turns; that override is not here.
    permission_mode: str = ""
    sandbox_backend: str = ""


@dataclass
class ExternalToolsInfo:
    """External programs raven runs, which no Python install can supply.

    LibreOffice went undeclared for as long as it existed: nothing in the
    README, the installers, pyproject or docs ever named it, while a deck run
    needs it to turn a deck into a PDF and therefore to render, measure or
    preview one. Chromium is the second of the kind: the browser tool drives
    the copy playwright downloads into its own cache, and the design engine
    renders through whichever chromium its discovery finds. Absent, a deck
    still builds and the agent still answers -- the render-truth gates and the
    browser tool simply do not run -- so this reports and does not move the
    exit code, the same reading as a channel SDK that is not installed.
    """

    soffice: Optional[str] = None
    install_hint: str = ""
    browser_package: bool = False
    chromium: bool = False
    headless_shell: bool = False
    browsers_root: str = ""
    design_engine: bool = False
    system_chrome: Optional[str] = None
    cairo: Optional[str] = None
    cairo_install_hint: str = ""


@dataclass
class GatewayInfo:
    running: bool = False
    pid: Optional[int] = None
    started_at: Optional[float] = None


@dataclass
class MemoryInfo:
    """The configured backend's own account of itself, rendered verbatim.

    ``health`` is ``None`` both when no backend is configured and when the
    backend offers no diagnostics; ``backend`` tells the two apart.
    ``plugin_missing`` stays: the configured backend's distribution is not
    installed, so there is no backend to ask.
    """

    backend: Optional[str] = None
    health: Optional[BackendHealth] = None
    plugin_missing: bool = False

    @property
    def faults(self) -> list[str]:
        if self.health is None:
            return []
        return [c.label for c in self.health.checks if c.status == "missing"]


@dataclass
class InstallInfo:
    """Whether the environment Raven is running out of was fully written.

    First section of the report, and the only one that can invalidate the rest:
    an interrupted ``uv tool install`` leaves an installation that answers some
    questions correctly and others not at all, and every later diagnosis of it
    is a diagnosis of the wrong thing."""

    complete: bool = True
    upgrade_in_flight: bool = False
    missing: list[str] = field(default_factory=list)
    detail: Optional[str] = None


@dataclass
class LlmProbeResult:
    ok: bool
    text: Optional[str] = None
    tokens: Optional[int] = None
    elapsed_s: Optional[float] = None
    error: Optional[str] = None


@dataclass
class ConfigHealth:
    """What the config says that the migrations deliberately did not change.

    The migrations run at load, so by the time this command looks there is
    nothing pending -- they already happened, silently, one launch ago. What is
    left for a person to ask about is the set of things Raven will not decide
    on their behalf: a window they pinned that is smaller than the model can
    hold, and a provider nothing could resolve. Both are legitimate
    configurations and both are common mistakes, which is exactly why they need
    somewhere to be asked rather than a rule that guesses.
    """

    findings: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)


@dataclass
class ToolCapabilityInfo:
    """One credential-bearing tool, as the deployer needs to see it.

    Reported whether or not it is configured, which is the point: an
    unconfigured tool is not registered, so nothing else in the running system
    mentions that the capability exists at all.
    """

    tool: str
    summary: str
    #: ``nothing`` / ``own_credential`` / ``new_account`` -- how much the
    #: deployer has to do, which is a different question from configured-ness.
    need: str
    configured: bool
    #: Where a configured one got its credential; empty when unconfigured or
    #: when none was needed.
    source: str = ""
    #: Whether a credential resolves at all, which for the media family is not
    #: the same as ``configured``: a model with no key is registered and fails
    #: on every call.
    has_credential: bool = True
    #: Configured with no credential because the selected vendor needs none
    #: (web_search on Keenable), so the missing key above is not a fault: calls
    #: run unauthenticated at a lower rate limit.
    keyless: bool = False
    #: Switched off by the deployment, so this row can be configured and still
    #: not offered. ``disabled_by`` names which setting did it.
    disabled: bool = False
    #: The setting that switched it off, empty when nothing did. Carried rather
    #: than assumed: two settings reach ``disabled`` and a row that names the
    #: wrong one sends the operator to edit a line that cannot turn the tool on.
    disabled_by: str = ""
    config_path: str = ""
    #: Where this capability's own credential goes, which for the media family
    #: is not ``config_path`` -- that one names the model.
    key_path: str = ""
    #: The credential an unconfigured one would pick up on being switched on;
    #: empty when there is none to pick up, so the row can say so.
    borrowable: str = ""
    env_var: str = ""
    obtain_from: str = ""
    cost_note: str = ""


@dataclass
class ToolsInfo:
    capabilities: list[ToolCapabilityInfo] = field(default_factory=list)

    @property
    def unconfigured(self) -> list[ToolCapabilityInfo]:
        return [c for c in self.capabilities if not c.configured]


@dataclass
class DoctorReport:
    version: int = 1
    config_loaded: bool = False
    install: Optional[InstallInfo] = None
    paths: Optional[PathsInfo] = None
    routing: Optional[RoutingInfo] = None
    features: Optional[FeaturesInfo] = None
    external_tools: Optional[ExternalToolsInfo] = None
    gateway: Optional[GatewayInfo] = None
    memory: Optional[MemoryInfo] = None
    tools: Optional[ToolsInfo] = None
    probe: Optional[LlmProbeResult] = None
    config_health: Optional[ConfigHealth] = None

    def exit_code(self) -> int:
        # Ahead of every config verdict: on a half-written installation those
        # verdicts describe whichever half survived.
        if self.install is not None and not self.install.complete:
            return 1
        if self.paths is None or not self.paths.config_exists:
            return 1
        if not self.paths.config_valid:
            return 1
        if not self.config_loaded:
            return 1
        if self.routing is None or self.routing.provider is None:
            return 1
        if self.probe is not None and not self.probe.ok:
            return 2
        # A role the user configured that the server could not build is a real
        # fault, not a warning: recall silently returns nothing. A backend whose
        # plugin is not installed is the same fault one step earlier.
        if self.memory is not None and (self.memory.plugin_missing or self.memory.faults):
            return 2
        return 0


def _gather_install() -> InstallInfo:
    from raven.updates.install_guard import inspect_install, missing_pieces

    fault = inspect_install()
    if fault is None:
        return InstallInfo()
    if fault.reason == "upgrading":
        return InstallInfo(upgrade_in_flight=True, detail=fault.detail)
    return InstallInfo(complete=False, missing=missing_pieces(), detail=fault.detail)


def _routes_anywhere(provider: str) -> bool:
    """Is this a provider name anything can route to?

    Deliberately generous: it accepts a vendor Raven carries no spec for as long
    as LiteLLM knows the name -- mistral and xai are supported exactly that way,
    and reporting them as broken would be worse than saying nothing. What it
    catches is a name nothing has ever heard of, which is a typo.
    """
    from raven.config.update_providers import ensure_routable_provider

    try:
        ensure_routable_provider(provider)
    except KeyError:
        # Only the answer this asks for. A broader catch would file a genuine
        # fault in the lookup as an ordinary "unroutable" finding, which reads
        # as the user's problem instead of ours -- and `provider use` catches
        # exactly this one for the same reason.
        return False
    return True


def _inspect_config_health(config: Any, *, fix: bool) -> ConfigHealth:
    """Ask the two questions the migrations refuse to answer for the user.

    ``fix`` is the consent: without it this only reports, because the finding is
    a value someone may have meant -- a window pinned below the model is a real
    configuration for a self-hosted endpoint served smaller than the catalogue
    thinks.

    The provider checks are reported and never fixed, and that is not an
    omission. Only the user knows which vendor they meant to pay: the load-time
    migration already tried the derivation and wrote down its answer wherever it
    had one, so a provider still blank here is one the derivation could not
    resolve. Guessing again in a command called ``--fix`` would be the same
    guess under a more confident name.
    """
    from raven.config.loader import get_config_path, read_raw_or_raise
    from raven.providers.rates import DEFAULT_CONTEXT_WINDOW_TOKENS, resolve_context_window

    health = ConfigHealth()
    defaults = config.agents.defaults
    pinned = defaults.context_window_tokens
    model = defaults.model

    if pinned and model:
        real = resolve_context_window(model)
        if real and pinned < real:
            health.findings.append(
                f"contextWindowTokens is pinned to {pinned:,}, but {model} holds {real:,}. "
                f"Everything is sized against the pin: the history budget, when compaction "
                f"starts paying for a summary call, and when memory consolidation archives."
            )
            health.fixes.append("remove agents.defaults.contextWindowTokens so the window follows each model")
    elif model and resolve_context_window(model) is None:
        # The other failure of the same knob: unpinned and unknown, so every
        # budget is sized against a default that fits no model in particular.
        health.findings.append(
            f"No catalogue knows the context window of {model}, so history is sized against the "
            f"{DEFAULT_CONTEXT_WINDOW_TOKENS:,}-token default -- a fifth of a 1M-token model. "
            f"Pin the real window with agents.defaults.contextWindowTokens."
        )

    provider = (getattr(defaults, "provider", "") or "").strip()
    # ``auto`` counts as unset, the way ``Config._match_provider`` counts it. The
    # migration leaves the literal in place when it cannot resolve a vendor, so
    # this is a reachable state and precisely the legacy case this check is for.
    # Read as a name instead, it is unroutable, and the user is told to fix a
    # typo they did not make while the real advice goes unsaid.
    if not provider or provider == "auto":
        health.findings.append(
            "agents.defaults.provider is not set, so the vendor serving "
            f"{model or 'your model'} is derived from its id. A model id does not name whose "
            "credential answers for it, and the derivation walks a list -- with two vendors "
            "configured, which one pays can come down to their order in it."
        )
        if provider == "auto":
            health.findings.append(
                "  (your config says `auto`, which is the retired spelling of unset -- it never detected anything)"
            )
        health.findings.append(f"  raven provider use {model or '<model>'} --provider <name>")
    elif not _routes_anywhere(provider):
        health.findings.append(
            f"agents.defaults.provider is {provider!r}, which nothing routes to. "
            "Every call resolves against a vendor that does not exist, so the credential "
            "it would use is never found."
        )
        health.findings.append("  raven provider list  # the names this accepts")

    # The endpoint a knowledge base embeds with is raven's, but an install
    # configured before it moved still has it only in EverOS's file -- where a
    # knowledge base can still read it, once, with a warning on every use. The
    # copy is three strings and changes nothing about what the file says, so it
    # is offered rather than done silently.
    move_embedding = False
    from raven.knowledge._embedding import endpoint_is_ravens_own, read_legacy_embedding

    if not endpoint_is_ravens_own():
        if read_legacy_embedding() is not None:
            health.findings.append(
                "The embedding endpoint is recorded in EverOS's config, not raven's. A knowledge "
                "base reads it there for now, but it stops working the moment the memory plugin "
                "is not the configured backend -- which has nothing to do with indexing documents."
            )
            health.fixes.append(_EMBEDDING_FIX)
            move_embedding = True

    if fix and health.fixes:
        path = get_config_path()
        try:
            raw = read_raw_or_raise(path)
            raw.get("agents", {}).get("defaults", {}).pop("contextWindowTokens", None)
            raw.get("agents", {}).get("defaults", {}).pop("context_window_tokens", None)
            moved = True
            if move_embedding:
                from raven.knowledge._embedding import adopt_legacy_endpoint

                # The move only lands when a configured provider answers at
                # that address. Reporting it applied regardless told an operator
                # the endpoint had been carried across while it sat exactly
                # where it was, and the next run offered the same fix again.
                moved = adopt_legacy_endpoint(raw)
            _write_config_preserving_mode(path, raw)
        except Exception as exc:  # noqa: BLE001 -- reported, never fatal
            health.findings.append(f"could not write the fix: {exc}")
        else:
            unmoved = _EMBEDDING_FIX if move_embedding and not moved else ""
            health.applied = [f for f in health.fixes if f != unmoved]
            health.fixes = [f for f in health.fixes if f == unmoved]
            if unmoved:
                health.findings.append(
                    "  the endpoint names an address no configured provider answers at, so there is "
                    "nowhere for its key to live -- add that provider, or choose an embedding model "
                    "in settings"
                )

    return health


_EMBEDDING_FIX = "copy the embedding endpoint into raven's own embedding block"
"""Named once: the applied/remaining split below compares against it."""


def _write_config_preserving_mode(path: "Path", raw: dict) -> None:
    """Atomic replace that carries the original's mode across.

    ``os.replace`` swaps the inode, so the mode of what lands is the temp
    file's: a config the user tightened to owner-only (it holds
    ``providers.*.apiKey``) would come back world-readable. Same rule the
    loader's migration writer follows.
    """
    import json as _json
    import os as _os

    tmp = path.with_name(f"{path.name}.doctorfix.{_os.getpid()}")
    tmp.write_text(_json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        _os.chmod(tmp, path.stat().st_mode & 0o7777)
    except OSError:
        pass
    _os.replace(tmp, path)


def _gather_tools(config: "Config") -> ToolsInfo:
    """Every credential-bearing tool and whether this install can use it.

    Reads the capability table rather than re-deriving the rules: three
    families decide registration three different ways, and a fourth opinion
    here is how the answers drift apart. See
    ``raven/agent/tools/capabilities.py``.
    """
    from raven.agent.tools.capabilities import (
        CAPABILITIES,
        borrowable_credential,
        configured_from,
        disabled_by,
        has_credential,
        is_configured,
        is_disabled,
        resolve,
        runs_keyless,
    )

    return ToolsInfo(
        capabilities=[
            ToolCapabilityInfo(
                tool=cap.tool,
                summary=cap.summary,
                need=cap.need.value,
                configured=is_configured(cap, config),
                source=configured_from(cap, config),
                has_credential=has_credential(cap, config),
                keyless=runs_keyless(cap, config),
                disabled=is_disabled(cap, config),
                disabled_by=disabled_by(cap, config),
                config_path=cap.config_path,
                key_path=cap.key_path,
                borrowable=borrowable_credential(cap, config),
                env_var=cap.env_var,
                obtain_from=cap.obtain_from,
                cost_note=cap.cost_note,
            )
            for cap in (resolve(c, config) for c in CAPABILITIES)
        ]
    )


_BROWSER_PACKAGE_FIX = (
    f"reinstall raven via {'install.ps1' if sys.platform == 'win32' else 'install.sh'} "
    "(engines carry the browser library)"
)


def _browser_binary_fix() -> str:
    from raven.browser.driver import quote_interpreter

    return f"{quote_interpreter(sys.executable)} -m playwright install chromium"


def _playwright_package_dir() -> Optional[Path]:
    """Where the installed playwright package lives, or ``None`` without one.

    A spec lookup, not an import: doctor asks on every run, and importing
    playwright loads its whole sync API to answer a question about a directory.
    """
    spec = find_spec("playwright")
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent


def _resolve_browsers_root(
    package_dir: Path,
    env_value: Optional[str],
    xdg_cache_home: Optional[str] = None,
    local_app_data: Optional[str] = None,
) -> Path:
    """The directory playwright downloads browsers into, resolved its way.

    ``"0"`` is playwright's own spelling for "keep them inside the package",
    not a path -- reading it as one would glob an empty directory named 0.
    The per-user caches follow playwright's own lookups too: Linux resolves
    ``XDG_CACHE_HOME`` before ``~/.cache``, and Windows reads ``LOCALAPPDATA``
    before deriving the same directory from the profile.
    """
    if env_value == "0":
        return package_dir / ".local-browsers"
    if env_value:
        return Path(env_value)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    if sys.platform == "win32":
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "ms-playwright"
    base = Path(xdg_cache_home) if xdg_cache_home else Path.home() / ".cache"
    return base / "ms-playwright"


def _chromium_markers(registry_path: Path, browsers_root: Path) -> tuple[bool, bool]:
    """Whether playwright's chromium and its headless shell are downloaded.

    Answered from the package's own registry rather than by launching anything:
    ``browsers.json`` names the revision this playwright build runs, and
    playwright writes ``INSTALLATION_COMPLETE`` only once a download finished.
    The two installs matter separately because raven's driver launches headless
    by default, and headless runs the shell install -- a cache holding only
    ``chromium-<rev>`` still cannot serve the browser tool.
    """
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, False
    if not isinstance(registry, dict):
        return False, False
    browsers = registry.get("browsers", [])
    revisions = {b.get("name"): b.get("revision") for b in browsers if isinstance(b, dict)}

    def downloaded(directory: str, revision: Optional[str]) -> bool:
        return bool(revision) and (browsers_root / f"{directory}-{revision}" / "INSTALLATION_COMPLETE").exists()

    return (
        downloaded("chromium", revisions.get("chromium")),
        downloaded("chromium_headless_shell", revisions.get("chromium-headless-shell")),
    )


def _gather_external_tools() -> ExternalToolsInfo:
    from raven.utils import cairo
    from raven.utils.office import find_soffice, install_hint

    info = ExternalToolsInfo(
        soffice=find_soffice(),
        install_hint=install_hint(),
        cairo=cairo.libcairo_path(),
        cairo_install_hint=cairo.install_hint(),
    )
    package_dir = _playwright_package_dir()
    if package_dir is not None:
        info.browser_package = True
        root = _resolve_browsers_root(
            package_dir,
            os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
            os.environ.get("XDG_CACHE_HOME"),
            os.environ.get("LOCALAPPDATA"),
        )
        info.browsers_root = str(root)
        info.chromium, info.headless_shell = _chromium_markers(package_dir / "driver/package/browsers.json", root)
    info.design_engine = find_spec("raven_design") is not None
    info.system_chrome = next(
        (path for name in ("google-chrome", "chromium", "chromium-browser") if (path := shutil.which(name))),
        None,
    )
    return info


def _gather_static_checks() -> DoctorReport:
    """Inspect config / routing / features. Strictly zero-network."""
    from raven.config.loader import get_config_path, load_config

    config_path = get_config_path()
    paths = PathsInfo(
        config_path=str(config_path),
        config_exists=config_path.exists(),
    )
    report = DoctorReport(paths=paths, install=_gather_install())

    if not paths.config_exists:
        return report

    # Classify config validity with load_config's eyes: a syntax error, an
    # empty file, and a non-object top level all mean no settings were read.
    # Inspect the file directly -- load_config swallows syntax errors into
    # defaults, and read_raw_or_raise folds the last two cases into {} for
    # its read-modify-write callers, so neither can classify all three.
    try:
        text = config_path.read_text(encoding="utf-8")
        data = json.loads(text) if text.strip() else None
    except (OSError, UnicodeDecodeError, ValueError):
        paths.config_invalid_reason = "invalid JSON"
    else:
        if not text.strip():
            paths.config_invalid_reason = "empty"
        elif not isinstance(data, dict):
            paths.config_invalid_reason = "not a JSON object"
    paths.config_valid = not paths.config_invalid_reason

    try:
        config = load_config()
    except Exception:
        return report
    report.config_loaded = True

    workspace = config.workspace_path
    paths.workspace_path = str(workspace)
    paths.workspace_exists = workspace.exists()

    from raven.providers.rates import resolve_max_output_tokens

    defaults = config.agents.defaults
    report.routing = RoutingInfo(
        model=defaults.model,
        provider=config.get_provider_name(),
        # What a request will actually carry, resolved the same way the
        # provider resolves it -- doctor reporting a configured number that
        # no longer exists would be reporting a setting, not the behaviour.
        max_tokens=resolve_max_output_tokens(defaults.model),
        context_window_tokens=defaults.context_window_tokens,
    )

    enabled = sorted(config.channels.enabled_channel_names())

    try:
        skill_forge_on = bool(config.skill_forge.enabled)
    except Exception:
        skill_forge_on = False

    from raven.gateway.manager import missing_dependency_errors, missing_dependency_reason, needs_channel_sdk_hint

    missing_deps = missing_dependency_errors(config)

    report.features = FeaturesInfo(
        channels_enabled=enabled,
        channels_missing_deps=list(missing_deps),
        channels_missing_dep_reasons={name: missing_dependency_reason(error) for name, error in missing_deps.items()},
        channels_missing_deps_need_sdk_hint=needs_channel_sdk_hint(missing_deps.values()),
        skill_forge_enabled=skill_forge_on,
        permission_mode=config.permissions.mode,
        sandbox_backend=config.tools.sandbox.backend,
    )

    report.external_tools = _gather_external_tools()

    report.tools = _gather_tools(config)

    from raven.gateway.lock import read_status

    info = read_status(now=time.time())
    if info is None:
        report.gateway = GatewayInfo(running=False)
    else:
        report.gateway = GatewayInfo(running=True, pid=info.pid, started_at=info.started_at)

    return report


def _probe_memory(config: "RavenConfig", workspace_path: "Path") -> MemoryInfo:
    """Ask the configured backend what it can do. Never raises.

    Deliberately not part of ``_gather_static_checks``: that stays zero-network.
    A backend's own ``health`` may talk to localhost, which is cheap enough to
    run unconditionally -- unlike ``--probe``, it spends no tokens and reaches
    no third party.

    ``workspace_path`` is passed in because it lives on ``Config``, not on the
    ``RavenConfig`` this takes, and the caller already holds both.
    """
    import asyncio

    from raven.core.plugin_stack import maybe_build_memory_backend

    info = MemoryInfo(backend=config.memory.backend)
    if config.memory.backend is None:
        return info
    if config.memory.backend == SHIPPED_DEFAULT_BACKEND and not everos_plugin_installed():
        info.plugin_missing = True
        return info
    backend = maybe_build_memory_backend(workspace_path, config)
    if backend is None:
        # Configured, its distribution present, and still no backend: the
        # factory did not build. Reported rather than passed over silently --
        # nothing else in this report would mention it, and doctor is the
        # command someone runs precisely when something is wrong.
        info.health = BackendHealth(
            ready=False,
            checks=[HealthCheck("backend", "missing", f"{config.memory.backend!r} did not build; check the log")],
        )
        return info
    try:
        answer = asyncio.run(backend.health())
    except Exception as exc:
        info.health = BackendHealth(ready=False, checks=[HealthCheck("health", "missing", f"health() raised: {exc}")])
        return info
    if answer is not None and not isinstance(answer, BackendHealth):
        # A backend that answers off-contract is as broken as one that raises,
        # and everything downstream reads ``.ready`` / ``.checks``.
        info.health = BackendHealth(
            ready=False,
            checks=[HealthCheck("health", "missing", f"health() returned {type(answer).__name__}, not BackendHealth")],
        )
        return info
    info.health = answer
    return info


def _run_llm_probe(timeout_s: int) -> LlmProbeResult:
    """Wrap :func:`send_probe` so failures become a structured LlmProbeResult."""
    try:
        text, tokens, elapsed = send_probe(timeout_s=timeout_s)
        return LlmProbeResult(ok=True, text=text, tokens=tokens, elapsed_s=elapsed)
    except Exception as exc:
        return LlmProbeResult(ok=False, error=str(exc) or exc.__class__.__name__)


def _render_memory_capabilities(memory: MemoryInfo) -> None:
    """Print the backend's own checks, one line each, in its own words.

    Nothing here interprets a label: "server running" and "server can recall"
    stopped being the same statement, and which roles exist at all is the
    backend's vocabulary, not the host's.
    """
    if memory.backend is None:
        return
    if memory.plugin_missing:
        console.print(f"  Plugin:     [red]x {everos_plugin_missing_note()}[/red]")
        return
    if memory.health is None:
        console.print("  [dim]This backend offers no diagnostics.[/dim]")
        return
    mark = {"ok": "[green]ok[/green]", "degraded": "[yellow]degraded[/yellow]", "missing": "[red]missing[/red]"}
    for c in memory.health.checks:
        hint = f"  [dim]{c.hint}[/dim]" if c.hint else ""
        console.print(f"  {c.label + ':':<14}{mark.get(c.status, c.status)}{hint}")
    if memory.faults:
        console.print(f"\n  [yellow]Memory cannot work until this is fixed: {', '.join(memory.faults)}[/yellow]")


def _render_tool_capabilities(tools: ToolsInfo) -> None:
    """List every credential-bearing tool, configured or not.

    An unconfigured tool is not registered, so the agent never offers it and no
    other surface says it exists -- this is the only place a deployer can learn
    the capability is available at all. Ordered by how much they would have to
    do, so what is one edit away reads before what needs an account.

    A capability registered with no credential is warned about rather than
    ticked, because that one is not a choice: the agent is offered a tool whose
    every call returns a missing-key error.

    Still not a fault, though: an install with no image generation is a choice,
    and the half-finished one fails loudly where it happens rather than
    silently, so nothing here moves the exit code.
    """
    # One fact per line rather than one sentence: the terminal wraps a long line
    # mid-path, and a config key broken across two rows cannot be copied, which
    # is the only thing these rows are for.
    indent = f"{'':<19}"
    for cap in tools.capabilities:
        label = f"  {cap.tool + ':':<17}"
        if cap.configured:
            where = f"  [dim]({cap.source})[/dim]" if cap.source else ""
            # The marker carries the answer too: a green tick above a line
            # saying every call fails is the same misreport in miniature.
            mark = "[green]✓[/green]" if cap.has_credential or cap.keyless else "[yellow]![/yellow]"
            if cap.disabled:
                # Not a tick and not a fault: switched off is a decision
                # someone made, and the row says whose decision it was so it
                # can be undone in the one place that made it.
                mark = "[dim]x[/dim]"
            console.print(f"{label}{mark} {cap.summary}{where}")
            if cap.disabled:
                console.print(f"{indent}[dim]switched off in[/dim] {cap.disabled_by}")
                continue
            if not cap.has_credential and not cap.keyless:
                console.print(f"{indent}[yellow]no key resolves; calls will fail[/yellow]")
                console.print(f"{indent}[dim]set:[/dim] {cap.key_path}")
                if cap.env_var:
                    console.print(f"{indent}[dim]or env:[/dim] {cap.env_var}")
            elif cap.keyless:
                # Configured with no key because the vendor needs none: the tick
                # above is right, but a row that reads like a key in hand hides
                # why there is nothing to set, so it says that instead.
                console.print(f"{indent}[dim]no key needed; calls run unauthenticated at a lower rate limit[/dim]")
                if cap.env_var:
                    console.print(f"{indent}[dim]a key lifts the limit:[/dim] {cap.env_var}")
            continue
        glyph = "x" if cap.disabled else "-"
        console.print(f"{label}[dim]{glyph}  {cap.summary}[/dim]")
        if cap.disabled:
            # First, and outside the credential advice below: the two are
            # independent decisions, and setup instructions that leave the off
            # switch unsaid send someone to set a key, restart, and find the
            # tool still gone.
            console.print(f"{indent}[dim]switched off in[/dim] {cap.disabled_by}")
        if cap.need == "own_credential":
            console.print(f"{indent}[dim]switch on:[/dim] {cap.config_path}")
            if cap.borrowable:
                # "reusing" rather than "borrowed from" because the same line
                # covers a provider entry and an exported variable.
                console.print(f"{indent}[dim]key: reusing[/dim] {cap.borrowable}")
            else:
                # Claiming the borrow with nothing to borrow sends the deployer
                # to set a model and land in the case flagged above.
                console.print(f"{indent}[dim]also set:[/dim] {cap.key_path}")
                if cap.env_var:
                    console.print(f"{indent}[dim]or env:[/dim] {cap.env_var}")
        elif cap.need == "new_account":
            console.print(f"{indent}[dim]set:[/dim] {cap.config_path}")
            if cap.env_var:
                console.print(f"{indent}[dim]or env:[/dim] {cap.env_var}")
            console.print(f"{indent}[dim]key from:[/dim] {cap.obtain_from}")
        if cap.cost_note:
            console.print(f"{indent}[dim]{cap.cost_note}[/dim]")

    if not tools.unconfigured:
        return
    console.print(
        f"  [dim]{len(tools.unconfigured)} capability(s) available but not set up; the agent is not offered them.[/dim]"
    )


def _describe_window(routing) -> str:
    """The window a request is sized against, and where the number came from.

    ``auto`` alone hid the case that mattered: an id no catalogue knows falls
    back to a default, and the report read the same as a model whose real
    window had been found.
    """
    from raven.providers.rates import DEFAULT_CONTEXT_WINDOW_TOKENS, resolve_context_window

    if routing.context_window_tokens:
        return f"{routing.context_window_tokens:,} (pinned)"
    real = resolve_context_window(routing.model) if routing.model else None
    if real:
        return f"auto ({real:,} from the catalogue)"
    return f"auto -> {DEFAULT_CONTEXT_WINDOW_TOKENS:,} default [yellow](no catalogue knows this model)[/yellow]"


def _render_permission_and_sandbox(features: FeaturesInfo) -> None:
    """Say how the ask tier is read, and whether commands run on this machine.

    ``full`` skips the ask tier only: built-in denials and user deny rules
    still hold. ``none`` runs commands here; ``openshell`` does not,
    and the remedy is the one the startup log already gives.
    """
    if features.permission_mode == "full":
        console.print(
            f"  Permissions: {features.permission_mode}  "
            "[yellow]⚠ ask-tier calls run without asking; "
            "built-in denials and deny rules still hold[/yellow]"
        )
    elif features.permission_mode:
        console.print(f"  Permissions: {features.permission_mode}")
    if features.sandbox_backend == "none":
        console.print(
            f"  Sandbox:     {features.sandbox_backend}  "
            "[yellow]⚠ commands run on this machine with no isolation[/yellow]  "
            "[dim]set tools.sandbox.backend to openshell[/dim]"
        )
    elif features.sandbox_backend:
        console.print(f"  Sandbox:     {features.sandbox_backend}")


def _render_human_output(report: DoctorReport) -> None:
    console.print(f"\n{__logo__} Raven Doctor\n")

    install = report.install
    if install is not None and not install.complete:
        console.print("[bold]Installation[/bold]")
        console.print(f"  [red]✗ incomplete[/red] — {install.detail}")
        console.print(
            "  An upgrade was interrupted before it finished writing this environment.\n"
            "  Repair it with:\n"
            "    [cyan]curl -fsSL https://raven.evermind.ai/install.sh | sh[/cyan]"
        )
        return
    if install is not None and install.upgrade_in_flight:
        console.print("[bold]Installation[/bold]")
        console.print(f"  [yellow]⚠ {install.detail}[/yellow]  [dim]wait for it to finish[/dim]\n")

    paths = report.paths
    assert paths is not None  # _gather_static_checks always populates this
    console.print("[bold]Paths[/bold]")
    if not paths.config_exists:
        console.print(f"  Config:    {paths.config_path}  [red]✗  (not found)[/red]")
    elif not paths.config_valid:
        reason = paths.config_invalid_reason or "invalid JSON"
        console.print(f"  Config:    {paths.config_path}  [yellow]⚠  {reason} (running on defaults)[/yellow]")
    else:
        console.print(f"  Config:    {paths.config_path}  [green]✓[/green]")
    if paths.config_exists:
        mark = "[green]✓[/green]" if paths.workspace_exists else "[red]✗[/red]"
        console.print(f"  Workspace: {paths.workspace_path}  {mark}")

    if not paths.config_exists:
        console.print("\n[yellow]⚠ Raven is not configured.[/yellow] Run [cyan]raven onboard[/cyan] to set it up.")
        return

    if not report.config_loaded:
        if paths.config_valid:
            console.print(
                "\n[red]✗ Config schema invalid.[/red] Run [cyan]raven onboard --reset[/cyan] to recreate it."
            )
        else:
            reason = paths.config_invalid_reason or "invalid JSON"
            console.print(f"\n[yellow]⚠ Config file is {reason}; the checks above ran on built-in defaults.[/yellow]")
            console.print(f"Fix [cyan]{paths.config_path}[/cyan] or run [cyan]raven onboard --reset[/cyan].")
        return

    routing = report.routing
    if routing is not None:
        console.print("\n[bold]Routing[/bold]")
        console.print(f"  Model:        {routing.model}")
        if routing.provider:
            console.print(f"  Routes to:    {routing.provider}")
        else:
            console.print("  Routes to:    [red]<unresolved>[/red]")
        console.print(f"  Max tokens:   {routing.max_tokens}")
        console.print(f"  Context win:  {_describe_window(routing)}")

    features = report.features
    if features is not None:
        console.print("\n[bold]Features[/bold]")
        count = len(features.channels_enabled)
        if count:
            console.print(f"  Channels:    {count} enabled  ({', '.join(features.channels_enabled)})")
        else:
            console.print("  Channels:    [dim]none enabled[/dim]")
        if features.channels_missing_deps:
            from raven.gateway.manager import missing_dep_hint

            names = ", ".join(features.channels_missing_deps)
            console.print(f"               [yellow]⚠ Cannot start: {names}[/yellow]")
            for name, reason in features.channels_missing_dep_reasons.items():
                console.print(f"               {name}: {escape(reason)}", soft_wrap=True)
            if features.channels_missing_deps_need_sdk_hint:
                console.print(f"               [dim]{missing_dep_hint()}[/dim]")
        sf_label = "enabled" if features.skill_forge_enabled else "[dim]disabled[/dim]"
        console.print(f"  Skill forge: {sf_label}")
        _render_permission_and_sandbox(features)

    external = report.external_tools
    if external is not None:
        console.print("\n[bold]External tools[/bold]")
        if external.soffice:
            console.print(f"  LibreOffice: [green]{external.soffice}[/green]")
        else:
            console.print(
                "  LibreOffice: [yellow]not found[/yellow]  "
                f"[dim]decks build but cannot be rendered, measured or previewed; {external.install_hint}[/dim]"
            )
        if not external.browser_package:
            console.print(
                "  Chromium:    [yellow]not installed[/yellow]  "
                f"[dim]the browser tool cannot start; {_BROWSER_PACKAGE_FIX}[/dim]"
            )
        elif external.chromium and external.headless_shell:
            console.print(f"  Chromium:    [green]{external.browsers_root}[/green]")
        else:
            console.print(
                "  Chromium:    [yellow]not downloaded[/yellow]  "
                f"[dim]the browser tool cannot start; {_browser_binary_fix()}[/dim]"
            )
        engine = "engine installed" if external.design_engine else "engine not installed"
        found = "chromium found" if (external.system_chrome or external.chromium) else "no chromium found"
        console.print(f"  Design render: [dim]{engine}, {found}[/dim]")
        if external.cairo:
            console.print(f"  Cairo:       [green]{external.cairo}[/green]")
        else:
            console.print(
                "  Cairo:       [yellow]not found[/yellow]  "
                f"[dim]SVG images fetched for a deck are refused; {external.cairo_install_hint}[/dim]"
            )

    gateway = report.gateway
    if gateway is not None:
        console.print("\n[bold]Gateway[/bold]")
        if gateway.running:
            since = (
                datetime.fromtimestamp(gateway.started_at).strftime("%Y-%m-%d %H:%M:%S") if gateway.started_at else "?"
            )
            console.print(f"  [green]✓ running[/green] (pid {gateway.pid}, since {since})")
        else:
            console.print("  [dim]not running[/dim]")

    memory = report.memory
    if memory is not None and memory.backend:
        console.print("\n[bold]Memory[/bold]")
        console.print(f"  Backend:    {memory.backend}")
        _render_memory_capabilities(memory)

    if report.tools is not None:
        console.print("\n[bold]Tool capabilities[/bold]")
        _render_tool_capabilities(report.tools)

    if report.probe is not None:
        console.print("\n[bold]LLM Probe[/bold]")
        if routing:
            console.print(f"  → {routing.model}")
        if report.probe.ok:
            console.print(f'  [green]✓ Response:[/green] "{report.probe.text}"')
            extras: list[str] = []
            if report.probe.tokens:
                extras.append(f"{report.probe.tokens} tokens")
            if report.probe.elapsed_s is not None:
                extras.append(f"{report.probe.elapsed_s:.1f}s")
            if extras:
                console.print(f"  [green]✓ {', '.join(extras)}[/green]")
        else:
            console.print(f"  [red]✗ Failed:[/red] {report.probe.error}")
            print_probe_troubleshooting(routing.provider if routing else None)

    console.print()
    code = report.exit_code()
    if code == 0:
        if report.probe is None:
            console.print("[green]✓ Configuration looks healthy.[/green]")
            console.print("Run [cyan]doctor --probe[/cyan] to send a test message and verify the LLM responds.")
        else:
            console.print("[green]✓ All checks passed.[/green]")
    elif not paths.config_valid:
        reason = paths.config_invalid_reason or "invalid JSON"
        console.print(f"[yellow]⚠ Config file is {reason}; the checks above ran on built-in defaults.[/yellow]")
        console.print(f"Fix [cyan]{paths.config_path}[/cyan] (JSON allows no comments or trailing commas).")
    elif routing and routing.provider is None:
        console.print(
            f"[red]✗ Model [bold]{routing.model}[/bold] could not be routed to any configured provider.[/red]"
        )
        console.print("Run [cyan]raven provider list[/cyan] / [cyan]raven provider set[/cyan] to fix routing.")

    health = report.config_health
    if health and (health.findings or health.applied):
        console.print("\n[bold]Config[/bold]")
        for line in health.findings:
            console.print(
                f"  [yellow]![/yellow] {line}" if not line.startswith("  ") else f"  [dim]{line.strip()}[/dim]"
            )
        for line in health.applied:
            console.print(f"  [green]fixed[/green] {line}")
        if health.fixes:
            console.print("  [dim]Run [cyan]raven doctor --fix[/cyan] to apply:[/dim]")
            for line in health.fixes:
                console.print(f"    [dim]- {line}[/dim]")


def _render_install_summary() -> None:
    """Five rows, one per optional capability the installer carries.

    Runs instead of the report, not in front of it: the question it answers is
    "did the install finish its optional halves", which must have an answer on
    a machine whose config is missing or invalid -- so nothing here reads the
    config, reaches the network, or moves the exit code.
    """
    external = _gather_external_tools()
    ok = "[green]✓[/green]"
    reinstall = "[yellow]✗[/yellow]  [dim]reinstall raven via install.sh (the installer carries the engines)[/dim]"

    def row(label: str, verdict: str) -> None:
        console.print(f"  {label + ':':<18}{verdict}")

    row("Long-term memory", ok if everos_plugin_installed() else reinstall)
    row("Design engine", ok if external.design_engine else reinstall)
    row("PPT engine", ok if find_spec("raven_ppt") is not None else reinstall)
    if external.soffice:
        row("Deck preview", f"{ok}  {external.soffice}")
    else:
        row("Deck preview", f"[yellow]✗[/yellow]  [dim]{external.install_hint}[/dim]")
    if not external.browser_package:
        row("Browser", f"[yellow]✗[/yellow]  [dim]{_BROWSER_PACKAGE_FIX}[/dim]")
    elif external.chromium and external.headless_shell:
        row("Browser", f"{ok}  {external.browsers_root}")
    else:
        row("Browser", f"[yellow]✗[/yellow]  [dim]{_browser_binary_fix()}[/dim]")


def register(app: typer.Typer) -> None:
    @app.command()
    def doctor(
        probe: bool = typer.Option(False, "--probe", help="Send a test message to verify the LLM responds."),
        json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON (CI-friendly)."),
        fix: bool = typer.Option(False, "--fix", help="Apply the config fixes this reports, where one exists."),
        install_summary: bool = typer.Option(
            False,
            "--install-summary",
            help="Print one row per optional install capability, then exit 0. Ignores --json.",
        ),
        timeout: int = typer.Option(
            15,
            "--timeout",
            help="LLM probe timeout in seconds.",
            min=1,
        ),
    ) -> None:
        """Health-check Raven config, routing, and (optionally) the LLM.

        Exit codes: 0 all green (and the probe ok if requested); 1 a static
        check failed (install incomplete / config missing, empty, unparseable,
        or not a JSON object / schema invalid / unresolved routing); 2 the
        static checks passed but the probe failed, or the memory backend is
        missing or reports faults.

        ``--fix`` is consent, not a mode: without it the config findings are
        reported and nothing is written, because each one is a value somebody
        may have meant.
        """
        if install_summary:
            _render_install_summary()
            raise typer.Exit(0)

        report = _gather_static_checks()

        if report.config_loaded:
            from raven.config.loader import load_config
            from raven.config.raven import load_raven_config

            config = load_config()
            report.memory = _probe_memory(load_raven_config(), config.workspace_path)
            report.config_health = _inspect_config_health(config, fix=fix)

        if probe and report.routing is not None and report.routing.provider is not None:
            report.probe = _run_llm_probe(timeout_s=timeout)

        if json_output:
            console.print_json(json.dumps(asdict(report)))
        else:
            _render_human_output(report)

        raise typer.Exit(report.exit_code())


__all__ = ["register"]
