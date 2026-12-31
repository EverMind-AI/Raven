"""Adapt existing Raven provider connections to isolated local Agent model settings."""

import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from raven.agent.subagent.backends.env import env_name, merge_env
from raven.config.schema import Config, ProviderConfig, RavenModelRef
from raven.config.update_providers import provider_connection
from raven.providers.auth import credential_status
from raven.providers.endpoints import provider_endpoints_for_request
from raven.providers.protocol import effective_protocol, native_api_base
from raven.providers.registry import canonical_provider_name, find_by_name
from raven.providers.wire import chat_request_defaults, gateway_wire_prefix, stored_model_id, wire_model

_OPENCLAW_HOST_SUPPORTED = sys.platform in {"linux", "darwin"}
_KEY = "RAVEN_CONNECTOR_API_KEY"
_APIS = {
    "chat": "openai-completions",
    "responses": "openai-responses",
    "anthropic": "anthropic-messages",
    "gemini": "google-generative-ai",
}
_PROTOCOLS = {
    "claude_code": ("anthropic",),
    "codex": ("responses",),
    "pi": ("chat", "responses", "anthropic"),
    "qwen_code": ("chat", "responses", "anthropic"),
    "github_copilot": ("chat", "responses", "anthropic"),
    "opencode": ("chat", "responses", "anthropic"),
    "kimi_code": ("chat", "responses", "anthropic"),
    "dsh": ("chat", "responses", "anthropic"),
    "grok": ("chat", "responses", "anthropic"),
    "hermes": ("chat", "responses", "anthropic"),
    "codebuddy": ("chat", "responses"),
    "minimax_code": ("chat", "responses", "anthropic"),
    "openclaw": ("chat", "responses", "anthropic"),
    "antigravity": ("gemini",),
}
_MODEL_BUILDS = {
    "claude_code": ("@agentclientprotocol/claude-agent-acp", "0.117.1"),
    "codex": ("@agentclientprotocol/codex-acp", "2.14.1"),
    "pi": ("@earendil-works/pi-coding-agent", "1.10.0"),
    "qwen_code": ("@qwen-code/qwen-code", "0.30.5"),
    "github_copilot": ("@github/copilot", "1.0.128"),
    "opencode": ("opencode-ai", "1.18.25"),
    "kimi_code": ("@moonshot-ai/kimi-code", "2.10.1"),
    "dsh": ("@deepseek-ai/dsh", "0.3.0-rc.3"),
    "grok": ("@xai-official/grok", "1.0.112"),
    "hermes": ("hermes-agent", "1.0.8"),
    "codebuddy": ("@tencent-ai/codebuddy-code", "2.191.3"),
    "minimax_code": ("@minimax-ai/code", "0.8.8"),
    "openclaw": ("openclaw", "2026.12.13"),
    "antigravity": ("antigravity", "1.6.1" if sys.platform == "win32" else "1.5.32"),
}
BLOCKED = {
    "qoder": "Native ACP can select registered BYOK models after personal sign-in. Automatic Raven credential export awaits account-authorized catalogue, environment-reference and configuration-priority verification.",
    "kiro": "Kiro has no documented arbitrary model-provider endpoint; its API key authenticates Kiro's own service.",
}


class ModelReuseError(ValueError):
    """A model connection cannot be represented safely by this agent."""


@dataclass(frozen=True, repr=False)
class ModelLaunch:
    """Private spawn settings; only the opaque identity may enter pool/session metadata."""

    command: str
    env: dict[str, str] = field(repr=False)
    models: tuple[str, ...]
    wire_model: str
    agent_version: str
    effort_levels: tuple[str, ...] = ()

    @property
    def identity(self) -> str:
        data = json.dumps(
            [self.command, self.env, self.models, self.agent_version, self.effort_levels], sort_keys=True
        ).encode()
        return hashlib.sha256(data).hexdigest()

    def filter_efforts(self, choices: tuple[Any, ...]) -> tuple[Any, ...]:
        """Intersect measured native choices with the serving model's declaration."""
        if not any(choice.value in self.effort_levels for choice in choices):
            return ()
        return tuple(choice for choice in choices if self.accepts_effort(choice.value))

    def accepts_effort(self, value: str) -> bool:
        """Keep native reset/off choices only beside a supported reasoning level."""
        return bool(self.effort_levels) and value in {*self.effort_levels, "default", "none", "off", "disabled"}

    async def warm_catalog(self) -> None:
        """Keep native catalogue disk work outside the shared event loop."""
        if home := self.env.get("HERMES_HOME"):
            import asyncio

            await asyncio.to_thread(_seed_hermes_catalog, Path(home))


_CLAUDE_ROUTE_ENV = {
    "ANTHROPIC_CUSTOM_HEADERS": "",
    "ANTHROPIC_BEDROCK_BASE_URL": "",
    "ANTHROPIC_VERTEX_BASE_URL": "",
    "ANTHROPIC_FOUNDRY_BASE_URL": "",
    "CLAUDE_CODE_USE_BEDROCK": "0",
    "CLAUDE_CODE_USE_VERTEX": "0",
    "CLAUDE_CODE_USE_FOUNDRY": "0",
    "CLAUDE_MODEL_CONFIG": "",
}


def model_session_meta(preset: str | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Keep private Claude settings independent while preserving dialect metadata."""
    meta = dict(base or {})
    if preset == "claude_code":
        meta["claudeCode"] = {
            **meta.get("claudeCode", {}),
            "options": {"settingSources": [], "settings": {"apiKeyHelper": ""}},
        }
    return meta


def _npm_shim_version(executable: Path, package: str) -> str:
    from raven.utils.install_process import target_complete

    if executable.suffix.lower() != ".cmd" or executable.stat().st_size > 65536:
        return ""
    owner = executable.parent / "node_modules" / package
    manifest = owner / "package.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    bins = data.get("bin", {})
    entry = (
        bins
        if isinstance(bins, str)
        else next((value for name, value in bins.items() if name.casefold() == executable.stem.casefold()), None)
    )
    if not isinstance(entry, str) or not (owner / entry).resolve().is_relative_to(owner.resolve()):
        return ""
    reference = "node_modules/" + package + "/" + entry.removeprefix("./")
    shim = executable.read_text(encoding="utf-8").replace("\\", "/").lower()
    target = {
        "manifest": str(manifest),
        "name": package,
        "executable": str(executable),
        "boundary": str(executable.parent),
        "files": [entry],
    }
    if reference.lower() in shim and target_complete(target):
        return str(data.get("version", ""))
    return ""


def model_agent_version(cfg: Any) -> str:
    """Read the installed build without executing an agent or requiring native login."""
    import shutil

    from raven.agent.subagent.backends.env import login_shell_env, resolve_program

    package, pinned = _MODEL_BUILDS[cfg.preset]
    if cfg.preset in {"claude_code", "codex"}:
        return pinned
    program = "pi" if cfg.preset == "pi" else cfg.command.split()[0]
    environment = merge_env(login_shell_env(), getattr(cfg, "env", None) or {})
    try:
        resolved = resolve_program([program], environment, batch_files=True)[0]
        launcher = Path(shutil.which(resolved, path=environment.get("PATH", "")) or resolved)
        executable = launcher.resolve(strict=True)
        if cfg.preset == "antigravity" and sys.platform == "win32":
            from dataclasses import asdict

            from raven.agent.subagent.installer import INSTALL_RECIPES, _native_candidate
            from raven.home import raven_home
            from raven.utils.native_install import ready

            asset = json.loads(json.dumps(asdict(_native_candidate(INSTALL_RECIPES[cfg.preset]))))
            if ready(raven_home().absolute() / "tools/native/antigravity", asset, launcher):
                return str(asset["version"])
        if executable.suffix.lower() == ".cmd":
            return _npm_shim_version(executable, package)
        for directory in list(executable.parents)[:8]:
            if cfg.preset == "antigravity" and (directory / ".raven-native.json").is_file():
                from dataclasses import asdict

                from raven.agent.subagent.installer import INSTALL_RECIPES, _native_candidate
                from raven.utils.native_install import ready

                asset = json.loads(json.dumps(asdict(_native_candidate(INSTALL_RECIPES[cfg.preset]))))
                if ready(directory.parent.parent, asset, launcher):
                    return str(asset["version"])
            if cfg.preset == "hermes":
                manifest = directory / "manifest.json"
                if manifest.is_file():
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    stamp = json.loads((directory / "hermes-agent" / "install-stamp.json").read_text(encoding="utf-8"))
                    if (
                        data.get("ref") == "a6a705983d77be85fa50121eb5f7768f4f6c321d"
                        and stamp.get("commit") == data["ref"]
                        and stamp.get("baseVersion") == pinned
                    ):
                        return pinned
            manifest = directory / "package.json"
            if manifest.is_file():
                data = json.loads(manifest.read_text(encoding="utf-8"))
                if data.get("name") == package:
                    return str(data.get("version", ""))
    except (OSError, ValueError, KeyError, IndexError, AttributeError, TypeError, RuntimeError):
        pass
    if cfg.preset not in {"pi", "dsh", "hermes", "codebuddy"}:
        from raven.acp_client.capabilities import SnapshotStore, snapshot_fingerprint

        snapshot = SnapshotStore().load([cfg], allow_stale=True).get(cfg.name)
        if snapshot is not None:
            launcher_id = snapshot.launcher_fingerprint or snapshot.fingerprint
            if not snapshot.stale or launcher_id == snapshot_fingerprint(cfg, include_model=False):
                return snapshot.agent_version
    return ""


def unsupported_reason(cfg: Any) -> str:
    """Explain why this row cannot receive a Raven model connection."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    preset = getattr(cfg, "preset", None)
    if getattr(cfg, "raven_model_transport", None) == "gateway":
        return "A managed model requires the verified gateway launcher."
    if getattr(cfg, "kind", None) != "acp" or getattr(cfg, "machine", None):
        return "Only a third-party ACP agent on this computer can reuse Raven models."
    if preset == "openclaw" and not _OPENCLAW_HOST_SUPPORTED:
        return (
            "The isolated OpenClaw Gateway adapter currently requires Linux or macOS. Native models remain available."
        )
    if preset in BLOCKED:
        return BLOCKED[preset]
    if preset not in _PROTOCOLS:
        return "This agent has no verified model connection adapter."
    shipped = third_party_subagent_preset(preset)
    if not shipped or cfg.command != shipped["command"]:
        return "A custom agent command cannot receive Raven credentials automatically."
    if model_agent_version(cfg) != _MODEL_BUILDS[preset][1]:
        return "This installed agent build has not been verified for Raven models. Its native models remain available."
    try:
        _check_model_workspace(cfg)
    except ModelReuseError as exc:
        return str(exc)
    return ""


def _model_api_address(base: str) -> None:
    """Reject addresses that could persist or echo embedded credentials."""
    try:
        address = urlsplit(base)
        allowed = (
            address.scheme in {"https", "http"}
            and bool(address.hostname)
            and address.username is None
            and address.password is None
            and not address.query
            and not address.fragment
        )
    except ValueError:
        allowed = False
    if not allowed:
        raise ModelReuseError(
            "The provider address must be HTTP(S) without embedded credentials, query parameters, or fragments."
        )


def _provider_section(config: Config, provider: str) -> ProviderConfig | None:
    # Extra providers are validated on first lookup. Their errors can include credentials.
    try:
        return config.providers.get(provider)
    except ValueError:
        raise ModelReuseError("The selected Raven provider configuration is invalid.") from None


def _header_variable(index: int, name: str, value: str) -> str:
    # Only public, format-checked metadata can bypass exact credential matching.
    name = name.lower()
    if (
        (name == "accept-language" and re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z]{2})?", value))
        or (name == "x-feature" and value in {"0", "1", "true", "false"})
        or (name in {"accept", "content-type"} and value in {"application/json", "text/event-stream"})
    ):
        return f"RAVEN_CONNECTOR_OPTION_{index}"
    return f"RAVEN_CONNECTOR_HEADER_{index}"


def _connection(
    cfg: Any, ref: RavenModelRef, config: Config, *, listed: set[str] | None = None, check_agent: bool = True
) -> tuple[str, str, str, str, dict[str, str], tuple[int, int]]:
    if check_agent and (reason := unsupported_reason(cfg)):
        raise ModelReuseError(reason)
    provider = canonical_provider_name(ref.provider)
    section = _provider_section(config, provider)
    spec = find_by_name(provider)
    if section is None:
        raise ModelReuseError("The selected Raven provider no longer exists.")
    if spec and (spec.is_oauth or spec.client in {"codex", "minimax_oauth", "azure"}):
        raise ModelReuseError("This provider does not expose a reusable API-key connection.")
    if not credential_status(provider, section, spec=spec).ok:
        raise ModelReuseError("The selected Raven provider is not configured.")
    stored = stored_model_id(provider, ref.model)
    defaults = config.agents.defaults
    if listed is None:
        listed = {stored_model_id(provider, value) for value in section.models}
        if canonical_provider_name(defaults.provider) == provider:
            listed.add(stored_model_id(provider, defaults.model))
    if stored not in listed:
        raise ModelReuseError("The model is not configured under the selected Raven provider.")
    from raven.providers.auth import MissingCredentialsError

    try:
        endpoints = provider_endpoints_for_request(section, provider=provider)
    except MissingCredentialsError as exc:
        raise ModelReuseError("The selected provider credential environment variable is unavailable.") from exc
    if len(endpoints) != 1:
        raise ModelReuseError("Multiple endpoints or keys cannot be exported without changing provider routing.")
    if endpoints[0].api_base:
        _model_api_address(endpoints[0].api_base)
    if not section.tls_verify:
        raise ModelReuseError("This agent adapter cannot reproduce the provider's TLS settings.")
    protocol: str = effective_protocol(section, stored, provider)
    if cfg.preset == "antigravity" and provider == "gemini" and protocol == "chat":
        protocol = "gemini"
    if protocol not in _PROTOCOLS[cfg.preset]:
        raise ModelReuseError("This model adapter has not been verified for the selected API protocol.")
    if protocol == "chat" and spec and (spec.is_local or provider in {"gemini", "vertex_ai", "bedrock"}):
        raise ModelReuseError("The native provider driver is not a verified OpenAI-compatible endpoint.")
    from raven.providers.base import winning_model_override
    from raven.providers.factory import route_override_id, section_route
    from raven.providers.rates import tool_route_limits

    settled, gateway = section_route(section, provider, stored)
    if not settled:
        raise ModelReuseError("The selected provider has no unambiguous request route.")
    match_id = route_override_id(stored, gateway=gateway, protocol=protocol)
    if winning_model_override(defaults.model_overrides, match_id) or (
        protocol == "chat" and chat_request_defaults(provider, stored, gateway)
    ):
        raise ModelReuseError("The model has request overrides that this agent adapter cannot reproduce.")
    wire = wire_model(stored, gateway=gateway, client_provider=provider)
    if gateway is not None:
        prefix = gateway_wire_prefix(gateway)
        if prefix and wire.startswith(prefix + "/"):
            wire = wire[len(prefix) + 1 :]
    limits = tool_route_limits(stored, wire)
    if limits is None:
        raise ModelReuseError(
            "Raven's runtime catalogue does not declare tool calling and token limits for this model."
        )
    if cfg.preset == "claude_code" and not wire.rsplit("/", 1)[-1].startswith("claude"):
        raise ModelReuseError("This adapter supports Claude models on the Anthropic Messages API only.")
    if protocol == "gemini" and wire not in {"gemini-3.1-flash-lite", "gemini-3.1-pro-preview", "gemini-3.8-flash"}:
        raise ModelReuseError(
            "This Antigravity ACP build only reuses the verified Gemini 3.1 Flash-Lite, 3.1 Pro Preview and 3.8 Flash model registrations."
        )
    base, key, headers = provider_connection(provider, section)
    if protocol == "gemini":
        base = base or (spec.shown_api_base if spec else "")
        address = urlsplit(base)
        if address.scheme == "http" and address.hostname != "localhost":
            from ipaddress import ip_address

            try:
                loopback = ip_address(address.hostname or "").is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise ModelReuseError("This Antigravity model catalogue requires HTTPS except on loopback addresses.")
        if address.path not in {"", "/"}:
            raise ModelReuseError("Antigravity requires a Gemini origin address without an API-version or custom path.")
    if protocol in {"responses", "anthropic"}:
        base = native_api_base(provider, protocol, endpoints[0].api_base) or ""
    _model_api_address(base)
    if protocol == "anthropic" and base:
        from raven.providers.anthropic_messages_provider import messages_url

        endpoint = messages_url(base)
        if cfg.preset in {"opencode", "grok"}:
            base = endpoint.removesuffix("/messages")
        elif endpoint.endswith("/v1/messages"):
            base = endpoint.removesuffix("/v1/messages")
        else:
            raise ModelReuseError("This agent's Anthropic SDK cannot express the configured Messages path.")
    if not base or (not key and not (spec and spec.is_local)):
        raise ModelReuseError("The selected provider has no usable address and credential pair.")
    if headers and cfg.preset in {
        "qwen_code",
        "github_copilot",
        "kimi_code",
        "dsh",
        "grok",
        "hermes",
        "codebuddy",
        "minimax_code",
        "openclaw",
        "antigravity",
    }:
        raise ModelReuseError("Custom header injection has not been verified for this agent.")
    reserved = {_KEY} | {
        "claude_code": {
            *_CLAUDE_ROUTE_ENV,
            "ANTHROPIC_BASE_URL",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_MODEL",
            "ANTHROPIC_CUSTOM_HEADERS",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "CLAUDE_CONFIG_DIR",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
            "CLAUDE_CODE_OAUTH_TOKEN",
        },
        "codex": {"CODEX_CONFIG", "CODEX_HOME", "CODEX_API_KEY", "CODEX_PATH", "MODEL_PROVIDER", "OPENAI_API_KEY"},
        "pi": {"PI_CODING_AGENT_DIR"},
        "antigravity": {
            "GEMINI_API_KEY",
            "GOOGLE_GEMINI_BASE_URL",
            "AGY_ADC_AUTH",
            "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_GENAI_USE_ENTERPRISE",
            "AGY_LLM_GATEWAY_URL",
            "AGY_LLM_GATEWAY_API_KEY",
            "AGY_LLM_GATEWAY_MODELS",
            "AGY_LLM_GATEWAY_WIRE_PROTOCOL",
            "AGY_LLM_GATEWAY_HEADERS",
            "AGY_LLM_GATEWAY_EXTRA_MODELS",
            "AGY_LLM_GATEWAY_CA_CERT",
            "AGY_LLM_GATEWAY_CLIENT_CERT",
            "AGY_LLM_GATEWAY_CLIENT_KEY",
            "AGY_LLM_GATEWAY_PROXY_URL",
        },
        "openclaw": {
            "RAVEN_CONNECTOR_GATEWAY_TIMEOUT",
            "OPENCLAW_HOME",
            "OPENCLAW_STATE_DIR",
            "OPENCLAW_CONFIG_PATH",
            "OPENCLAW_PROFILE",
            "OPENCLAW_GATEWAY_TOKEN",
            "OPENCLAW_GATEWAY_PASSWORD",
            "OPENCLAW_GATEWAY_URL",
        },
        "minimax_code": {"MINIMAX_DATA_DIR", "MAVIS_DATA_DIR", "__MAVIS_ALLOW_LEGACY_RUNTIME_ENV"},
        "dsh": {"DSH_HOME"},
        "hermes": {
            "HERMES_HOME",
            "HERMES_GATEWAY_LOCK_DIR",
            "HERMES_MODEL",
            "HERMES_PROVIDER",
            "HERMES_DISABLE_LAZY_INSTALLS",
        },
        "codebuddy": {
            "CODEBUDDY_CONFIG_DIR",
            "CODEBUDDY_MODEL",
            "CODEBUDDY_API_KEY",
            "CODEBUDDY_AUTH_TOKEN",
            "CODEBUDDY_BASE_URL",
            "CODEBUDDY_SMALL_FAST_MODEL",
            "CODEBUDDY_BIG_SLOW_MODEL",
            "CODEBUDDY_CODE_SUBAGENT_MODEL",
            "CODEBUDDY_CUSTOM_HEADERS",
            "CODEBUDDY_ACP_SERVER_BIN",
            "CODEBUDDY_DISABLE_SHELL_SNAPSHOT",
            "CODEBUDDY_ENABLE_SHELL_SNAPSHOT",
            "CODEBUDDY_AUTH_SNAPSHOT_PATH",
            "CODEBUDDY_API_KEY_DISABLED",
        },
        "grok": {
            "GROK_HOME",
            "GROK_DEFAULT_MODEL",
            "GROK_WEB_SEARCH_MODEL",
            "GROK_MODELS_BASE_URL",
            "GROK_MODELS_LIST_URL",
            "GROK_XAI_API_BASE_URL",
            "GROK_DISABLE_AUTOUPDATER",
            "XAI_API_KEY",
        },
        "kimi_code": {
            "KIMI_CODE_HOME",
            "KIMI_MODEL_NAME",
            "KIMI_MODEL_API_KEY",
            "KIMI_MODEL_BASE_URL",
            "KIMI_MODEL_PROVIDER_TYPE",
            "KIMI_MODEL_MAX_CONTEXT_SIZE",
            "KIMI_MODEL_MAX_OUTPUT_SIZE",
            "KIMI_MODEL_CAPABILITIES",
            "KIMI_CODE_CUSTOM_HEADERS",
            "KIMI_CODE_CUSTOM_HEADERS_ENV",
        },
        "qwen_code": {
            "QWEN_HOME",
            "QWEN_RUNTIME_DIR",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
        },
        "opencode": {
            "OPENCODE_CONFIG_CONTENT",
            "OPENCODE_CONFIG",
            "OPENCODE_CONFIG_DIR",
            "OPENCODE_DISABLE_PROJECT_CONFIG",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
        },
        "github_copilot": {
            "COPILOT_HOME",
            "COPILOT_OFFLINE",
            "COPILOT_PROVIDERS_CONFIG",
            "COPILOT_PROVIDER_BASE_URL",
            "COPILOT_PROVIDER_API_KEY",
            "COPILOT_PROVIDER_API_KEY_COMMAND",
            "COPILOT_PROVIDER_HEADERS",
            "COPILOT_PROVIDER_TYPE",
            "COPILOT_MODEL",
        },
    }[cfg.preset]
    reserved.update(_header_variable(i, name, value) for i, (name, value) in enumerate(sorted(headers.items())))
    if {env_name(name) for name in reserved}.intersection(env_name(name) for name in (getattr(cfg, "env", {}) or {})):
        raise ModelReuseError("The agent's explicit environment conflicts with Raven model configuration.")
    return protocol, wire, base, key, headers, limits


def model_unavailable_reason(cfg: Any, config: Config) -> str:
    """Explain an unavailable current binding without writing profiles or exposing credentials."""
    reason = unsupported_reason(cfg)
    if reason or not getattr(cfg, "raven_model", None):
        return reason
    try:
        _connection(cfg, cfg.raven_model, config)
    except ModelReuseError as exc:
        return str(exc)
    except (ValueError, OSError):
        return "The selected Raven model connection is unavailable."
    return ""


def model_choices(cfg: Any, config: Config) -> list[dict[str, Any]]:
    """Configured, representable choices only; never return connection credentials."""
    if unsupported_reason(cfg):
        return []
    from raven.providers.catalog import describe

    out: list[dict[str, Any]] = []
    names = [*type(config.providers).model_fields, *(config.providers.model_extra or {})]
    for provider in names:
        try:
            section = _provider_section(config, provider)
        except ModelReuseError:
            continue
        if section is None:
            continue
        models = list(section.models)
        if canonical_provider_name(config.agents.defaults.provider) == canonical_provider_name(provider):
            models.append(config.agents.defaults.model)
        listed = {stored_model_id(provider, value) for value in models}
        seen: set[str] = set()
        for model in models:
            stored = stored_model_id(provider, model)
            if stored in seen:
                continue
            seen.add(stored)
            try:
                ref = RavenModelRef(provider=provider, model=stored)
                _connection(cfg, ref, config, listed=listed, check_agent=False)
            except (ValueError, OSError):
                continue
            row = describe(provider, stored)
            out.append({"provider": provider, "model": stored, "name": row.label})
    return out


def _write_profile(root: Path, filename: str, content: str) -> str:
    from raven.utils.atomic_io import atomic_replace

    path = root / filename
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink() or root.is_symlink():
            raise ModelReuseError("The private agent model profile must not be a symbolic link.")
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            atomic_replace(path, content, mode=0o600)
    except (OSError, UnicodeError) as exc:
        raise ModelReuseError("Could not read or write the private agent model profile.") from exc
    return str(path)


def _check_model_workspace(cfg: Any, workspace: Path | None = None) -> None:
    if cfg.preset == "codebuddy":
        roots = {Path(getattr(cfg, "cwd", None) or Path.cwd()), workspace or Path.cwd()}
        if any((root / ".codebuddy" / "models.json").exists() for root in roots):
            raise ModelReuseError(
                "CodeBuddy project models can override the Raven connection. Use its native model source in this workspace."
            )


def _seed_hermes_catalog(root: Path) -> None:
    """Reuse only public native catalogue data without sharing profile or credential state."""
    import os

    destination = root / "models_dev_cache.json"
    if destination.exists() or destination.is_symlink():
        return
    for source in root.parent.glob("*/models_dev_cache.json"):
        try:
            profile_path = source.parent / "config.yaml"
            if source.is_symlink() or source.parent.is_symlink() or profile_path.is_symlink():
                continue
            if not 0 < source.stat().st_size <= 16 * 1024 * 1024:
                continue
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            provider = profile.get("model", {}).get("provider", "")
            if (
                profile.get("_config_version") != 60
                or profile.get("models_dev")
                or not provider.startswith("raven-")
                or profile.get("providers", {}).get(provider, {}).get("key_env") != _KEY
            ):
                continue
            catalog = json.loads(source.read_text(encoding="utf-8-sig"))
            if not isinstance(catalog, dict) or not any(
                isinstance(value, dict) and isinstance(value.get("models"), dict) for value in catalog.values()
            ):
                continue
            # Native cache refreshes replace files atomically; a link preserves its age and avoids duplicate data.
            try:
                os.link(source, destination, follow_symlinks=False)
            except OSError:
                return
            return
        except NotImplementedError:
            return
        except (OSError, ValueError, TypeError, AttributeError):
            continue


def prepare_launch(
    cfg: Any,
    ref: RavenModelRef,
    config: Config,
    *,
    workspace: Path | None = None,
    binding: dict[str, str] | None = None,
) -> ModelLaunch:
    """Resolve credentials now and render only non-secret private agent configuration."""
    from raven.home import raven_home
    from raven.providers.rates import _table_entry

    _check_model_workspace(cfg, workspace)
    protocol, wire, base, key, headers, (context, output) = _connection(cfg, ref, config)
    from raven.providers.effort_levels import LEVEL_ORDER, levels_for
    from raven.providers.overlay import declared_for

    provider = canonical_provider_name(ref.provider)
    stored = stored_model_id(provider, ref.model)
    efforts = levels_for(wire, declared_for(config.providers, provider, stored), provider=provider)
    if efforts is None:
        raise ModelReuseError("The selected model's reasoning capabilities could not be read.")
    thinking_compat = (
        {"forceAdaptiveThinking": True}
        if protocol == "anthropic" and (_table_entry(wire) or {}).get("supports_adaptive_thinking") is True
        else {}
    )
    references = {name: _header_variable(i, name, value) for i, (name, value) in enumerate(sorted(headers.items()))}
    # Preserve the existing private profile when none of its header references changed.
    has_options = any(variable.startswith("RAVEN_CONNECTOR_OPTION_") for variable in references.values())
    # Hermes reuses a home-scoped daemon; a rotated credential must get a new home.
    tag = hashlib.sha256(
        json.dumps(
            [
                cfg.name,
                cfg.preset,
                ref.model,
                ref.provider,
                base,
                protocol,
                sorted(references.items()) if has_options else sorted(headers),
                context,
                output,
                efforts,
                thinking_compat,
            ]
            + ([key, headers] if cfg.preset in {"hermes", "openclaw"} else [])
            + (
                [str(workspace or Path(getattr(cfg, "cwd", None) or Path.cwd())), binding, getattr(cfg, "env", {})]
                if cfg.preset == "openclaw"
                else []
            )
        ).encode()
    ).hexdigest()[:16]
    alias = "raven-" + tag
    root = raven_home() / "tmp" / "agent-models" / tag
    if any(parent.is_symlink() for parent in (root, root.parent, root.parent.parent)):
        raise ModelReuseError("The private model profile must not follow a symbolic link.")
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise ModelReuseError("Could not create the private agent model profile directory.") from exc
    env = {_KEY: key}
    env.update({variable: headers[name] for name, variable in references.items()})
    command = cfg.command
    expected = (wire, f"{alias}/{wire}", alias)
    api = _APIS[protocol]
    preset = cfg.preset
    if preset == "claude_code":
        env.update(_CLAUDE_ROUTE_ENV)
        env.update(
            ANTHROPIC_BASE_URL=base,
            ANTHROPIC_API_KEY=key,
            ANTHROPIC_AUTH_TOKEN="",
            ANTHROPIC_MODEL=wire,
            ANTHROPIC_DEFAULT_HAIKU_MODEL=wire,
            ANTHROPIC_DEFAULT_SONNET_MODEL=wire,
            ANTHROPIC_DEFAULT_OPUS_MODEL=wire,
            CLAUDE_CONFIG_DIR=str(root),
            CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output),
            CLAUDE_CODE_OAUTH_TOKEN="",
        )
        if headers:
            env["ANTHROPIC_CUSTOM_HEADERS"] = "\n".join(f"{name}: {value}" for name, value in headers.items())
        expected = (wire, "opus", "sonnet", "haiku")
    elif preset == "codex":
        env.update(
            MODEL_PROVIDER=alias,
            CODEX_HOME=str(root),
            CODEX_API_KEY=key,
            OPENAI_API_KEY=key,
            CODEX_PATH="",
            CODEX_CONFIG=json.dumps(
                {
                    "model": wire,
                    "model_provider": alias,
                    "model_context_window": context,
                    "model_auto_compact_token_limit": max(1, context - output),
                    "model_providers": {
                        alias: {
                            "name": "Raven",
                            "base_url": base,
                            "wire_api": "responses",
                            "env_key": _KEY,
                            "env_http_headers": references,
                        }
                    },
                }
            ),
        )
    elif preset == "opencode":
        private_config = _write_profile(root, "opencode.json", '{"$schema":"https://opencode.ai/config.json"}')
        env.update(
            XDG_CONFIG_HOME=str(root / "config"),
            XDG_DATA_HOME=str(root / "data"),
            XDG_CACHE_HOME=str(root / "cache"),
            XDG_STATE_HOME=str(root / "state"),
            OPENCODE_DISABLE_PROJECT_CONFIG="true",
            OPENCODE_CONFIG=private_config,
            OPENCODE_CONFIG_DIR=str(root / "config" / "opencode"),
        )
        npm = {"chat": "@ai-sdk/openai-compatible", "responses": "@ai-sdk/openai", "anthropic": "@ai-sdk/anthropic"}[
            protocol
        ]
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {
                "model": f"{alias}/{wire}",
                "small_model": f"{alias}/{wire}",
                "enabled_providers": [alias],
                "autoupdate": False,
                "provider": {
                    alias: {
                        "npm": npm,
                        "name": "Raven",
                        "options": {
                            "baseURL": base,
                            "apiKey": "{env:" + _KEY + "}",
                            "headers": {name: "{env:" + value + "}" for name, value in references.items()},
                        },
                        "models": {
                            wire: {
                                "name": wire,
                                "reasoning": bool(efforts),
                                "limit": {"context": context, "output": output},
                            }
                        },
                    }
                },
            }
        )
        expected = (f"{alias}/{wire}",)
    elif preset == "pi":
        document = {
            "providers": {
                alias: {
                    "baseUrl": base,
                    "api": api,
                    "apiKey": "${" + _KEY + "}",
                    "headers": {name: "${" + value + "}" for name, value in references.items()},
                    "models": [
                        {
                            "id": wire,
                            "contextWindow": context,
                            "maxTokens": output,
                            "input": ["text"],
                            "reasoning": bool(efforts),
                            "thinkingLevelMap": {value: value if value in efforts else None for value in LEVEL_ORDER},
                            **({"compat": thinking_compat} if thinking_compat else {}),
                        }
                    ],
                }
            }
        }
        _write_profile(root, "models.json", json.dumps(document))
        _write_profile(root, "settings.json", json.dumps({"defaultProvider": alias, "defaultModel": wire}))
        env["PI_CODING_AGENT_DIR"] = str(root)
    elif preset == "qwen_code":
        auth = "anthropic" if protocol == "anthropic" else "openai"
        model = {
            "id": wire,
            "envKey": _KEY,
            "baseUrl": base,
            "generationConfig": {
                "contextWindowSize": context,
                "samplingParams": {"max_output_tokens" if protocol == "responses" else "max_tokens": output},
            },
        }
        if protocol == "responses":
            model["wireApi"] = "responses"
        _write_profile(
            root,
            "settings.json",
            json.dumps(
                {
                    "modelProviders": {alias: [model]},
                    "providerProtocol": {alias: auth},
                    "security": {"auth": {"selectedType": auth}},
                    "model": {"name": wire},
                }
            ),
        )
        env["QWEN_HOME"] = str(root)
        env["QWEN_RUNTIME_DIR"] = str(root / "runtime")
        if auth == "openai":
            env.update(OPENAI_API_KEY=key, OPENAI_BASE_URL=base)
        else:
            env.update(ANTHROPIC_API_KEY=key, ANTHROPIC_BASE_URL=base)
        expected_auth = "openai-responses" if protocol == "responses" else auth
        expected = (f"{wire}({alias})", f"{wire}({expected_auth})", wire)
    elif preset == "codebuddy":
        command += " --setting-sources user"
        _write_profile(
            root,
            "models.json",
            json.dumps(
                {
                    "models": [
                        {
                            "id": wire,
                            "name": wire,
                            "url": base.rstrip("/") + ("/chat/completions" if protocol == "chat" else "/responses"),
                            **({"api": api} if protocol == "responses" else {}),
                            "apiKey": "${" + _KEY + "}",
                            "maxInputTokens": context - output,
                            "maxOutputTokens": output,
                            "supportsToolCall": True,
                            "supportsImages": False,
                        }
                    ],
                    "availableModels": [wire],
                }
            ),
        )
        env.update(
            CODEBUDDY_CONFIG_DIR=str(root),
            CODEBUDDY_MODEL=wire,
            CODEBUDDY_API_KEY=key,
            CODEBUDDY_AUTH_TOKEN="",
            CODEBUDDY_BASE_URL=base,
            CODEBUDDY_SMALL_FAST_MODEL=wire,
            CODEBUDDY_BIG_SLOW_MODEL=wire,
            CODEBUDDY_CODE_SUBAGENT_MODEL=wire,
            CODEBUDDY_CUSTOM_HEADERS="",
            CODEBUDDY_ACP_SERVER_BIN="",
            CODEBUDDY_DISABLE_SHELL_SNAPSHOT="1",
            CODEBUDDY_ENABLE_SHELL_SNAPSHOT="0",
            CODEBUDDY_AUTH_SNAPSHOT_PATH="",
            CODEBUDDY_API_KEY_DISABLED="",
        )
        expected = (f"custom-local:{wire}", wire)
    elif preset == "minimax_code":
        selected = f"custom_provider:{alias}/{wire}"
        _write_profile(
            root,
            "config.yaml",
            json.dumps(
                {
                    "custom_provider": {
                        alias: {
                            "kind": "custom",
                            "name": "Raven",
                            "enabled": True,
                            "api": api,
                            "options": {"apiKey": "${" + _KEY + "}", "baseURL": base},
                            "models": {wire: {"name": wire, "limit": {"context": context, "output": output}}},
                        }
                    },
                    "defaultModel": selected,
                    "defaultLightModel": selected,
                    "advisor": {"enabled": False},
                }
            ),
        )
        env.update(MINIMAX_DATA_DIR=str(root), MAVIS_DATA_DIR="", __MAVIS_ALLOW_LEGACY_RUNTIME_ENV="")
        expected = (selected, wire)
    elif preset == "openclaw":
        from raven.utils.commands import command_quote

        selected = f"{alias}/{wire}"
        profile = _write_profile(
            root,
            "openclaw.json",
            json.dumps(
                {
                    "gateway": {
                        "mode": "local",
                        "bind": "loopback",
                        "auth": {"mode": "token"},
                        "controlUi": {"enabled": False},
                    },
                    "models": {
                        "mode": "replace",
                        "providers": {
                            alias: {
                                "baseUrl": base,
                                "api": api,
                                "apiKey": {"source": "env", "provider": "default", "id": _KEY},
                                "models": [
                                    {
                                        "id": wire,
                                        "name": wire,
                                        "contextWindow": context,
                                        "maxTokens": output,
                                        "input": ["text"],
                                        "reasoning": bool(efforts),
                                    }
                                ],
                            }
                        },
                    },
                    "agents": {
                        "defaults": {
                            "workspace": str(workspace or Path(getattr(cfg, "cwd", None) or Path.cwd())),
                            "skipBootstrap": True,
                            "model": {"primary": selected, "fallbacks": []},
                            "models": {selected: {}},
                            "subagents": {"model": selected},
                            "heartbeat": {"every": "0m"},
                        }
                    },
                    "logging": {"file": str(root / "gateway.log"), "level": "warn", "consoleLevel": "warn"},
                    "discovery": {"mdns": {"mode": "off"}},
                    "update": {"checkOnStart": False},
                    "cron": {"enabled": False},
                    "plugins": {"slots": {"memory": "none"}},
                }
            ),
        )
        env.update(
            RAVEN_CONNECTOR_GATEWAY_TIMEOUT=str(max(60.0, (getattr(cfg, "ready_timeout_ms", None) or 30000) / 1000)),
            OPENCLAW_HOME=str(root),
            OPENCLAW_STATE_DIR=str(root),
            OPENCLAW_CONFIG_PATH=profile,
            OPENCLAW_PROFILE="",
            OPENCLAW_GATEWAY_TOKEN="",
            OPENCLAW_GATEWAY_PASSWORD="",
            OPENCLAW_GATEWAY_URL="",
        )
        command = command_quote(sys.executable) + " -m raven.acp_client.openclaw_process"
        expected = (selected, wire)
    elif preset == "antigravity":
        from raven.utils.commands import command_quote

        _write_profile(root / "antigravity-cli", "settings.json", json.dumps({"modelProvider": "gemini"}))
        _write_profile(
            root / "antigravity-acp",
            "settings.json",
            json.dumps({"modelProvider": "gemini", "auth": {"type": "gemini-api-key"}}),
        )
        command += (
            " --gemini-dir " + command_quote(str(root)) + " --disable-telemetry --include-default-customizations=false"
        )
        env.update(
            GEMINI_API_KEY=key,
            GOOGLE_GEMINI_BASE_URL=base,
            AGY_ADC_AUTH="",
            GOOGLE_GENAI_USE_VERTEXAI="",
            GOOGLE_GENAI_USE_ENTERPRISE="",
            AGY_LLM_GATEWAY_URL=base,
            AGY_LLM_GATEWAY_API_KEY=key,
            AGY_LLM_GATEWAY_MODELS=wire,
            AGY_LLM_GATEWAY_WIRE_PROTOCOL="genai",
            AGY_LLM_GATEWAY_HEADERS="",
            AGY_LLM_GATEWAY_EXTRA_MODELS="",
            AGY_LLM_GATEWAY_CA_CERT="",
            AGY_LLM_GATEWAY_CLIENT_CERT="",
            AGY_LLM_GATEWAY_CLIENT_KEY="",
            AGY_LLM_GATEWAY_PROXY_URL="",
        )
        expected = (wire,)
    elif preset == "hermes":
        mode = {"chat": "chat_completions", "responses": "codex_responses", "anthropic": "anthropic_messages"}[protocol]
        _write_profile(
            root,
            "config.yaml",
            json.dumps(
                {
                    "_config_version": 60,
                    "model": {
                        "default": wire,
                        "provider": alias,
                        "base_url": base,
                        "api_mode": mode,
                        "key_env": _KEY,
                        "context_length": context,
                    },
                    "providers": {alias: {"model": wire, "base_url": base, "api_mode": mode, "key_env": _KEY}},
                    "memory": {"memory_enabled": False, "user_profile_enabled": False},
                    "gateway": {"unmanaged_idle_exit_seconds": 5},
                }
            ),
        )
        env.update(
            HERMES_HOME=str(root),
            HERMES_GATEWAY_LOCK_DIR=str(root / "gateway-locks"),
            HERMES_MODEL="",
            HERMES_PROVIDER="",
            HERMES_DISABLE_LAZY_INSTALLS="1",
        )
        expected = (wire, f"{alias}:{wire}", f"custom:{alias}:{wire}")
    elif preset == "grok":
        backend = {"chat": "chat_completions", "responses": "responses", "anthropic": "messages"}[protocol]
        _write_profile(
            root,
            "config.toml",
            "[models]\n"
            + "".join(
                f"{field} = {json.dumps(wire)}\n"
                for field in ("default", "web_search", "session_summary", "image_description")
            )
            + f"allowed_models = [{json.dumps(wire)}]\n"
            + f"[model.{json.dumps(wire)}]\nmodel = {json.dumps(wire)}\nbase_url = {json.dumps(base)}\n"
            + f"env_key = {json.dumps(_KEY)}\napi_backend = {json.dumps(backend)}\n"
            + f"context_window = {context}\nmax_completion_tokens = {output}\n"
            + f"supports_reasoning_effort = {str(bool(efforts)).lower()}\n"
            + "reasoning_efforts = ["
            + ", ".join(
                "{ id = "
                + json.dumps(value)
                + ", value = "
                + json.dumps(value)
                + ", label = "
                + json.dumps(value.title())
                + " }"
                for value in efforts
            )
            + "]\n",
        )
        env.update(
            GROK_HOME=str(root),
            GROK_DEFAULT_MODEL=wire,
            GROK_WEB_SEARCH_MODEL=wire,
            GROK_MODELS_BASE_URL=base,
            GROK_MODELS_LIST_URL=base.rstrip("/") + "/models",
            GROK_XAI_API_BASE_URL=base,
            GROK_DISABLE_AUTOUPDATER="1",
            XAI_API_KEY=key,
        )
        expected = (wire,)
    elif preset == "dsh":
        _write_profile(
            root,
            "cordis.patch.yml",
            json.dumps(
                [
                    {
                        "id": "llm-pi-ai",
                        "config": {
                            "providers": {
                                alias: {
                                    "apiKeyEnv": _KEY,
                                    "api": api,
                                    "baseURL": base,
                                    "models": [
                                        {
                                            "id": wire,
                                            "contextWindow": context,
                                            "maxTokens": output,
                                            "input": ["text"],
                                            "reasoningEfforts": {value: value for value in efforts} or False,
                                            **({"compat": thinking_compat} if thinking_compat else {}),
                                        }
                                    ],
                                }
                            }
                        },
                    },
                    {"id": "acp", "config": {"provider": alias, "model": wire}},
                    {"id": "agent-default-model", "config": {"provider": alias, "model": wire}},
                ]
            ),
        )
        env["DSH_HOME"] = str(root)
        expected = (json.dumps([alias, wire], separators=(",", ":")),)
    elif preset == "kimi_code":
        kind = {"chat": "openai", "responses": "openai_responses", "anthropic": "anthropic"}[protocol]
        _write_profile(
            root,
            "config.toml",
            f"default_model = {json.dumps(alias)}\n"
            f"[providers.{alias}]\ntype = {json.dumps(kind)}\n"
            f"base_url = {json.dumps(base)}\napi_key_env = {json.dumps(_KEY)}\n"
            f"[models.{alias}]\nprovider = {json.dumps(alias)}\nmodel = {json.dumps(wire)}\n"
            f"max_context_size = {context}\nmax_output_size = {output}\n"
            f"capabilities = {json.dumps(['thinking'] if efforts else [])}\n"
            + (f"support_efforts = {json.dumps(efforts)}\n" if efforts else ""),
        )
        env.update(
            KIMI_CODE_HOME=str(root), KIMI_MODEL_NAME="", KIMI_CODE_CUSTOM_HEADERS="", KIMI_CODE_CUSTOM_HEADERS_ENV=""
        )
        expected = (alias, wire)
    elif preset == "github_copilot":
        import os
        import shlex
        import subprocess

        key_reader = _write_profile(
            root,
            "credential.py",
            '"""Read the selected connection credential from this process only."""\nimport os\nprint(os.environ["'
            + _KEY
            + '"])\n',
        )
        argv = [sys.executable, key_reader]
        key_command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
        _write_profile(
            root,
            "providers.json",
            json.dumps(
                {
                    "providers": [
                        {
                            "name": alias,
                            "type": "anthropic" if protocol == "anthropic" else "openai",
                            "baseUrl": base,
                            "apiKeyCommand": key_command,
                            **({"wireApi": "responses"} if protocol == "responses" else {}),
                        }
                    ],
                    "models": [
                        {
                            "id": wire,
                            "provider": alias,
                            "maxPromptTokens": context - output,
                            "maxContextWindowTokens": context,
                            "maxOutputTokens": output,
                            "capabilities": {"supports": {"toolCalls": True, "streaming": True}},
                        }
                    ],
                }
            ),
        )
        expected = (f"{alias}/{wire}", wire)
        env.update(
            COPILOT_HOME=str(root),
            COPILOT_OFFLINE="true",
            COPILOT_PROVIDERS_CONFIG=str(root / "providers.json"),
            COPILOT_PROVIDER_BASE_URL=base,
            COPILOT_PROVIDER_API_KEY=key,
            COPILOT_PROVIDER_API_KEY_COMMAND="",
            COPILOT_PROVIDER_HEADERS="",
            COPILOT_PROVIDER_TYPE="anthropic" if protocol == "anthropic" else "openai",
            COPILOT_MODEL=f"{alias}/{wire}",
        )
    conflicts = {env_name(name) for name in env} & {env_name(name) for name in (getattr(cfg, "env", {}) or {})}
    if conflicts:
        raise ModelReuseError(
            "The agent environment overrides its Raven model connection: " + ", ".join(sorted(conflicts))
        )
    runtime = {"pi": "0.0.36", "dsh": "0.0.1", "codebuddy": ""}.get(preset, _MODEL_BUILDS[preset][1])
    return ModelLaunch(command, env, expected, wire, runtime, efforts)
