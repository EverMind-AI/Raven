"""Resolve a Host's explicit gateway Model binding without accessing provider credentials."""

from collections.abc import Iterator
from dataclasses import dataclass

from raven.config.schema import Config, ProviderConfig, RavenModelRef
from raven.config.update_providers import _PROVIDER_BASE_URL_FALLBACK
from raven.providers.base import winning_model_override
from raven.providers.factory import route_override_id, section_route
from raven.providers.protocol import effective_protocol, native_api_base
from raven.providers.registry import canonical_provider_name, find_by_name
from raven.providers.wire import gateway_wire_prefix, stored_model_id, wire_model
from raven.utils.model_gateway import ContractError, Protocol, Refusal, _endpoint


@dataclass(frozen=True, slots=True)
class RouteBinding:
    """The public upstream identity against which the Host checks a route and a key selection."""

    provider: str
    stored_model: str
    wire_model: str
    upstream_protocol: Protocol
    endpoint: str


def _models(config: Config, provider: str, section: ProviderConfig) -> Iterator[str]:
    defaults = config.agents.defaults
    candidates = list(section.models)
    if canonical_provider_name(defaults.provider) == provider:
        candidates.append(defaults.model)
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate or not candidate.isprintable() or " " in candidate:
            continue
        stored = stored_model_id(provider, candidate)
        if stored not in seen:
            seen.add(stored)
            yield stored


def configured_bindings(config: Config) -> Iterator[RouteBinding]:
    """Enumerate typed provider sections only. Loading unvalidated extras can materialize secrets."""
    for provider in type(config.providers).model_fields:
        section = config.providers.get(provider)
        if section is not None:
            for stored in _models(config, provider, section):
                binding = _resolve_listed(config, provider, stored, section)
                if isinstance(binding, RouteBinding):
                    yield binding


def resolve_binding(config: Config, ref: RavenModelRef) -> RouteBinding | Refusal:
    """Resolve one configured pair without inferring the account from a model, key or URL."""
    provider = canonical_provider_name(ref.provider)
    if provider not in type(config.providers).model_fields:
        return Refusal.MODEL_UNAVAILABLE
    section = config.providers.get(provider)
    stored = stored_model_id(provider, ref.model)
    if section is None or stored not in _models(config, provider, section):
        return Refusal.MODEL_UNAVAILABLE
    return _resolve_listed(config, provider, stored, section)


def _resolve_listed(config: Config, provider: str, stored: str, section: ProviderConfig) -> RouteBinding | Refusal:
    spec = find_by_name(provider)
    if spec is None:
        return Refusal.MODEL_UNAVAILABLE
    if spec.is_oauth or spec.is_local or spec.client in {"codex", "minimax_oauth", "azure"}:
        return Refusal.UNSUPPORTED_TRANSPORT
    if provider in {"gemini", "vertex_ai", "bedrock"}:
        return Refusal.UNSUPPORTED_PROTOCOL
    if len(section.endpoints) > 1 or not section.tls_verify or section.extra_headers:
        return Refusal.ENDPOINT_DENIED
    base = section.api_base
    if section.endpoints:
        endpoint = section.endpoints[0]
        if endpoint.extra_headers:
            return Refusal.ENDPOINT_DENIED
        base = endpoint.api_base or base
    if spec.requires_api_base and not base:
        return Refusal.ENDPOINT_DENIED

    # Both protocol inference and gateway detection otherwise consult the key-bearing section.
    public = {"api_base": base, "protocol": section.protocol, "model_protocols": section.model_protocols}
    protocol = effective_protocol(public, stored, provider)
    if protocol == "chat":
        base = base or spec.default_api_base or _PROVIDER_BASE_URL_FALLBACK.get(provider)
    else:
        base = native_api_base(provider, protocol, base)
    if not base:
        return Refusal.ENDPOINT_DENIED
    address = base.rstrip("/")
    try:
        _endpoint(address)
    except ContractError:
        return Refusal.ENDPOINT_DENIED
    settled, gateway = section_route(None, provider, stored, fallback_base=address)
    if not settled or (gateway is not None and gateway.name != provider):
        return Refusal.ENDPOINT_DENIED
    wire = wire_model(stored, gateway=gateway, client_provider=provider)
    if prefix := gateway_wire_prefix(gateway):
        wire = wire.removeprefix(prefix + "/")
    if any(part in {"", ".", ".."} for part in wire.split("/")):
        return Refusal.MODEL_UNAVAILABLE
    match_id = route_override_id(stored, gateway=gateway, protocol=protocol)
    if winning_model_override(config.agents.defaults.model_overrides, match_id):
        return Refusal.UNSUPPORTED_CAPABILITY
    return RouteBinding(provider, stored, wire, protocol, address)
