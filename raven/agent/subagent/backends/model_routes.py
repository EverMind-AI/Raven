"""Plan managed ACP routes from public snapshots without probing or preparing a launch."""

from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from raven.agent.subagent.backends.model_reuse import _MODEL_BUILDS
from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.providers.gateway_routes import RouteBinding, configured_bindings, resolve_binding
from raven.providers.protocol import configured_protocol
from raven.utils.model_gateway import ContractError, Device, Protocol, Refusal, RoutePlan

_AGENT_PROTOCOLS: dict[str, tuple[Protocol, ...]] = {
    "opencode": ("chat", "responses", "anthropic"),
    "codex": ("responses",),
    "claude_code": ("anthropic",),
}


@dataclass(frozen=True, slots=True)
class RouteCapabilities:
    """Declared features and per-request ceilings for one participant in a route."""

    capabilities: frozenset[str]
    context_window_tokens: int | None = None
    max_output_tokens: int | None = None
    list_models: bool = False


@dataclass(frozen=True, slots=True)
class RoutePolicy:
    """Trusted measurements and permissions for one execution device, revision and Agent build.

    Only include verified protocol pairs and approved model endpoints. An empty
    matrix enables no routes. The Host still checks key availability at dispatch.
    The machine name "local" is reserved here for rows with no remote machine.
    """

    device: Device
    revision: int
    preset: str
    build: str
    authorized: bool
    workspace_isolated: bool
    agent: Mapping[Protocol, RouteCapabilities]
    models: Mapping[RouteBinding, RouteCapabilities]
    gateway: Mapping[tuple[Protocol, Protocol], RouteCapabilities]
    allowed: RouteCapabilities
    required: frozenset[str] = frozenset()


def _check_agent(row: ThirdPartyAcpSubagentConfig, config: Config, policy: RoutePolicy) -> Refusal | None:
    if row.kind != "acp" or row.model or row.raven_model or row.raven_model_transport or row.lend_keys or row.routes:
        return Refusal.UNSUPPORTED_TRANSPORT
    if row.machine == "local" or (row.machine or "local") != policy.device.machine:
        return Refusal.DEVICE_MISMATCH
    if policy.authorized is not True:
        return Refusal.DEVICE_UNAUTHORIZED
    if policy.workspace_isolated is not True:
        return Refusal.OPERATION_DENIED
    if row.effort:
        return Refusal.UNSUPPORTED_CAPABILITY
    if (
        row.preset != policy.preset
        or policy.preset not in _AGENT_PROTOCOLS
        or row.command != THIRD_PARTY_SUBAGENT_PRESETS[policy.preset]["command"]
        or policy.build != _MODEL_BUILDS[policy.preset][1]
    ):
        return Refusal.UNSUPPORTED_BUILD
    if row.env and row.env != THIRD_PARTY_SUBAGENT_PRESETS[policy.preset].get("env"):
        return Refusal.OPERATION_DENIED
    for existing in config.subagents.agents:
        if existing.name.casefold() == row.name.casefold() and existing != row:
            return Refusal.DISPATCH_CONFLICT
    return None


def _loopback(address: str) -> bool:
    host = (urlsplit(address).hostname or "").rstrip(".").lower()
    try:
        ip = ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def _proposal(
    binding: RouteBinding, agent_protocol: Protocol, policy: RoutePolicy, model: RouteCapabilities
) -> RoutePlan | Refusal:
    pair = agent_protocol, binding.upstream_protocol
    participants = (policy.agent[agent_protocol], model, policy.gateway[pair], policy.allowed)
    for participant in participants:
        if (
            not isinstance(participant, RouteCapabilities)
            or not isinstance(participant.capabilities, frozenset)
            or not all(isinstance(name, str) for name in participant.capabilities)
        ):
            return Refusal.UNSUPPORTED_CAPABILITY
        for limit in (participant.context_window_tokens, participant.max_output_tokens):
            if limit is not None and (type(limit) is not int or limit < 1):
                return Refusal.UNSUPPORTED_CAPABILITY
    features = frozenset.intersection(*(p.capabilities for p in participants))
    if "tools" not in features or not policy.required <= features:
        return Refusal.UNSUPPORTED_CAPABILITY
    if model.context_window_tokens is None or model.max_output_tokens is None:
        return Refusal.UNSUPPORTED_CAPABILITY
    window = min(p.context_window_tokens for p in participants if p.context_window_tokens is not None)
    output = min(p.max_output_tokens for p in participants if p.max_output_tokens is not None)
    operation = "messages" if agent_protocol == "anthropic" else agent_protocol
    operations = (operation, "models") if all(p.list_models is True for p in participants) else (operation,)
    try:
        return RoutePlan(
            device=policy.device,
            revision=policy.revision,
            preset=policy.preset,
            build=policy.build,
            transport="gateway",
            provider=binding.provider,
            stored_model=binding.stored_model,
            wire_model=binding.wire_model,
            client_model=binding.wire_model,
            agent_protocol=agent_protocol,
            upstream_protocol=binding.upstream_protocol,
            endpoint=binding.endpoint,
            operations=operations,
            capabilities=tuple(sorted(features)),
            context_window_tokens=window,
            max_output_tokens=min(window, output),
        )
    except ContractError as exc:
        return exc.code


def plan_route(
    row: ThirdPartyAcpSubagentConfig, ref: RavenModelRef, config: Config, policy: RoutePolicy
) -> RoutePlan | Refusal:
    """Check a proposed gateway selection. Existing direct and native selections stay separate."""
    if refusal := _check_agent(row, config, policy):
        return refusal
    binding = resolve_binding(config, ref)
    if isinstance(binding, Refusal):
        return binding
    return _plan_binding(row, binding, config, policy)


def _plan_binding(
    row: ThirdPartyAcpSubagentConfig, binding: RouteBinding, config: Config, policy: RoutePolicy
) -> RoutePlan | Refusal:
    if row.machine and _loopback(binding.endpoint):
        return Refusal.ENDPOINT_DENIED
    if policy.preset == "claude_code" and not binding.wire_model.rsplit("/", 1)[-1].startswith("claude"):
        return Refusal.MODEL_UNAVAILABLE
    model = policy.models.get(binding)
    if model is None:
        return Refusal.UNSUPPORTED_CAPABILITY
    upstream = binding.upstream_protocol
    protocols = sorted(_AGENT_PROTOCOLS[policy.preset], key=lambda protocol: protocol != upstream)
    refusal = Refusal.UNSUPPORTED_PROTOCOL
    for protocol in protocols:
        if protocol not in policy.agent or (protocol, upstream) not in policy.gateway:
            continue
        if protocol != upstream and not configured_protocol(
            config.providers.get(binding.provider), binding.stored_model
        ):
            continue
        result = _proposal(binding, protocol, policy, model)
        if isinstance(result, RoutePlan):
            return result
        refusal = result
    return refusal


def list_routes(row: ThirdPartyAcpSubagentConfig, config: Config, policy: RoutePolicy) -> tuple[RoutePlan, ...]:
    """List the same eligible plans that selection, refresh and preflight can reproduce."""
    if _check_agent(row, config, policy):
        return ()
    plans = []
    for binding in configured_bindings(config):
        result = _plan_binding(row, binding, config, policy)
        if isinstance(result, RoutePlan):
            plans.append(result)
    return tuple(plans)
