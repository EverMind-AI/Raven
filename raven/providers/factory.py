"""Provider construction from config: the providers shelf's own factory.

Which client class a provider section maps to, how endpoints rotate, how
credentials are judged before anything is built -- this is knowledge the
shelf owns, so it lives here and the assembly root composes it. The pool
and the resolving provider reach it as a sibling import, never up into
raven.core.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.config.schema import Config

if TYPE_CHECKING:
    from raven.providers.lazy import RequestRoute
    from raven.providers.registry import ProviderSpec


def check_provider_credentials(config: Config, model: str | None = None) -> None:
    """Fail-fast when the configured provider is missing required credentials.

    Cheap (no litellm import), so it can run at startup even when the real
    provider is built lazily.

    Raises ``MissingCredentialsError`` for callers to render. The one-shot
    ``raven agent`` command reports a classified exit code. The shared CLI entry
    point exits with code 1, and the TUI returns an RPC error.

    What counts as configured is `providers.auth`, the same declaration routing
    and `provider list` consult. Deciding it here as well is what produced three
    verdicts on one config: a Gemini section holding only `api_key_list` read as
    configured in `provider list` and refused to start, and Azure with a key and
    no address was routed and displayed as configured yet rejected here.
    """
    from raven.providers.auth import MissingCredentialsError, credential_status
    from raven.providers.registry import find_by_model, split_model_id

    model = model or config.agents.defaults.model
    provider_name = config.get_provider_name(model)
    if not provider_name:
        # Routing found no configured section, so name the provider the model id
        # points at rather than reporting on nothing.
        spec = find_by_model(model)
        provider_name = spec.name if spec else split_model_id(model)[0]
    if not provider_name:
        raise MissingCredentialsError(
            "no provider configured",
            # A command, not a config path: the CLI exists to hide the layout.
            remedy=(
                "Run: raven provider set <name> --api-key <key>, then raven provider use <name>/<model>\n"
                "Or run `raven onboard` for guided setup."
            ),
            category="not_configured",
        )

    status = credential_status(provider_name, config.providers.get(provider_name), include_external=True)
    if status.ok:
        return

    # A first run fails this check while naming a provider the user never chose:
    # with nothing configured, routing falls back to the schema's default model,
    # whose vendor then gets reported as the thing to go fix. Sending someone who
    # only has an OpenRouter key to `provider set anthropic` is the wrong errand,
    # so answer the wizard instead. Both halves are required -- a user who picked
    # this model, or who has some other provider working, gets the specific
    # verdict, which for the OAuth families names a sign-in rather than a key.
    # Names come from the declared fields *and* the extras: an undeclared
    # provider key is a supported shape, and `ProvidersConfig.get` is the only
    # place allowed to resolve either kind, so route both through it rather than
    # reading `__dict__` -- which sees no extras and would call a user whose one
    # working credential lives there unconfigured.
    chose_a_model = config.agents.defaults.model != type(config.agents.defaults)().model
    configured = (*config.providers.__dict__, *(config.providers.model_extra or {}))
    if not chose_a_model and not any(
        credential_status(name, config.providers.get(name), include_external=True).ok for name in configured
    ):
        raise MissingCredentialsError(
            "no provider is configured yet -- run `raven onboard` for guided setup",
            remedy="Already have a key? raven provider set <name> --api-key <key>",
            headline="no provider is configured yet",
            category="not_configured",
        )

    raise MissingCredentialsError.from_status(
        status, provider=provider_name, remedy="Run `raven onboard` for guided setup."
    )


def make_provider(config: Config, model: str | None = None):
    """Create the appropriate LLM provider from config, for ``model`` (default:
    the configured agent default)."""
    from raven.providers.auth import MissingCredentialsError
    from raven.providers.azure_openai_provider import AzureOpenAIProvider
    from raven.providers.base import GenerationSettings
    from raven.providers.openai_codex_provider import OpenAICodexProvider

    model = model or config.agents.defaults.model
    check_provider_credentials(config, model)
    provider_name = config.get_provider_name(model)
    p = config.get_provider(model)

    from raven.providers.protocol import configured_protocol, effective_protocol, inferred_protocol, native_api_base
    from raven.providers.registry import endpoints_unsupported_reason, find_by_name

    spec = find_by_name(provider_name) if provider_name else None
    client = spec.client if spec else ""

    if p and p.endpoints:
        reason = endpoints_unsupported_reason(provider_name)
        if reason:
            raise MissingCredentialsError(reason, provider=provider_name or "", category="other")

    protocol = effective_protocol(p, model, provider_name)

    if client == "codex":
        provider = OpenAICodexProvider(default_model=model)
    elif client == "minimax_oauth":
        from raven.providers.minimax_oauth_provider import MiniMaxOAuthProvider

        provider = MiniMaxOAuthProvider(
            region="global" if provider_name == "minimax_global" else "cn",
            default_model=model,
        )
    elif client == "azure":
        provider = AzureOpenAIProvider(
            api_key=p.effective_api_key,
            api_base=p.api_base,
            default_model=model,
            deployment=getattr(p, "deployment", "") or "",
            api_version=getattr(p, "api_version", "") or "2024-10-21",
            tls_verify=getattr(p, "tls_verify", True),
        )
    elif protocol in ("responses", "anthropic"):
        from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
        from raven.providers.endpoints import provider_endpoints_for_request
        from raven.providers.openai_responses_provider import OpenAIResponsesProvider

        provider_class = OpenAIResponsesProvider if protocol == "responses" else AnthropicMessagesProvider
        # The request boundary: a flat `apiKeyEnv` is resolved here, and an
        # unset one raises with the provider named. `provider_endpoints` itself
        # stays declaration-only for the credential gate.
        eps = provider_endpoints_for_request(p, provider=provider_name or "") if p else []

        def make_native(ep=None):
            api_base = native_api_base(provider_name, protocol, ep.api_base if ep else (p.api_base if p else None))
            if not api_base:
                raise MissingCredentialsError(
                    f"{protocol} requires an explicit API base for {provider_name}",
                    provider=provider_name or "",
                    remedy="Set a compatible provider API base, or explicitly select another protocol.",
                    category="address",
                )
            return provider_class(
                api_key=ep.api_key if ep else (p.effective_api_key if p else None),
                api_base=api_base,
                default_model=model,
                extra_headers=ep.extra_headers if ep else (p.extra_headers if p else None),
                provider_name=provider_name,
                model_overrides=config.agents.defaults.model_overrides,
                tls_verify=getattr(p, "tls_verify", True),
            )

        if len(eps) > 1:
            from raven.providers.endpoint_rotor import EndpointRotorProvider

            provider = EndpointRotorProvider(
                eps, make_native, default_model=model, strategy=p.endpoint_strategy if p else "sticky"
            )
        else:
            provider = make_native(eps[0] if eps else None)
    else:
        from raven.providers.capabilities import wire_overrides
        from raven.providers.endpoints import provider_endpoints_for_request
        from raven.providers.relay_provider import litellm_provider

        if provider_name and configured_protocol(p, model) is None and inferred_protocol(model) != "chat":
            # The stepping-aside itself, logged where the chat client is built:
            # not in the resolver, which the model picker runs over every
            # catalogue row for display, and not for an operator's own chat choice.
            logger.info(
                "model {!r} reads as {} but {!r} has no {} address on every endpoint; using chat",
                model,
                inferred_protocol(model),
                provider_name,
                inferred_protocol(model),
            )
        eps = provider_endpoints_for_request(p, provider=provider_name or "") if p else []
        if len(eps) > 1:
            from raven.providers.endpoint_rotor import EndpointRotorProvider

            def make_inner(ep):
                return litellm_provider(
                    api_key=ep.api_key,
                    # ``ep.api_base`` already carries the section's flat address
                    # when the endpoint named none of its own (see
                    # ``provider_endpoints``); the fallback here is only for a
                    # provider whose *flat* address is also empty, where
                    # ``get_api_base`` still has the spec's usable default to
                    # offer.
                    api_base=ep.api_base or config.get_api_base(model),
                    default_model=model,
                    extra_headers=ep.extra_headers,
                    provider_name=provider_name,
                    extra_body=wire_overrides(provider_name, model) or None,
                    model_overrides=config.agents.defaults.model_overrides,
                    tls_verify=getattr(p, "tls_verify", True),
                )

            provider = EndpointRotorProvider(
                eps,
                make_inner,
                default_model=model,
                strategy=p.endpoint_strategy if p else "sticky",
            )
        elif eps:
            extra_body = wire_overrides(provider_name, model) or None
            provider = litellm_provider(
                api_key=eps[0].api_key,
                # Same fallback as ``make_inner`` above: only reached when the
                # flat address is empty too, for a provider's usable spec
                # default.
                api_base=eps[0].api_base or config.get_api_base(model),
                default_model=model,
                extra_headers=eps[0].extra_headers,
                provider_name=provider_name,
                extra_body=extra_body,
                model_overrides=config.agents.defaults.model_overrides,
                tls_verify=getattr(p, "tls_verify", True),
            )
        else:
            extra_body = wire_overrides(provider_name, model) or None
            provider = litellm_provider(
                api_key=p.effective_api_key if p else None,
                api_base=config.get_api_base(model),
                default_model=model,
                extra_headers=p.extra_headers if p else None,
                provider_name=provider_name,
                extra_body=extra_body,
                model_overrides=config.agents.defaults.model_overrides,
                tls_verify=getattr(p, "tls_verify", True),
            )

    defaults = config.agents.defaults
    provider.generation = GenerationSettings(
        temperature=defaults.temperature,
        reasoning_effort=defaults.reasoning_effort,
        timeout=defaults.llm_call_timeout,
        stream_idle_timeout=defaults.stream_idle_timeout,
        first_byte_timeout=defaults.llm_first_byte_timeout,
    )
    return provider


#: Spec clients ``make_provider`` builds as themselves, before any gateway
#: question. Their requests never consult a gateway, so their window route is
#: direct whatever the section's key or address happens to look like.
_FIXED_CLIENTS = frozenset({"codex", "minimax_oauth", "azure"})


def _built_as_fixed_client(provider_name: str | None) -> bool:
    """Whether the build takes one of the clients that never consult a gateway."""
    from raven.providers.registry import find_by_name

    spec = find_by_name(provider_name) if provider_name else None
    return bool(spec and spec.client in _FIXED_CLIENTS)


def _endpoint_addresses(
    section: Any,
    provider_name: str | None,
    model: str,
    *,
    fallback_base: str | None,
) -> "tuple[list[Any], Callable[[Any], str | None]]":
    """Every endpoint a build from ``section`` may pick, with its address.

    The address differs by the branch the build will take: a native client
    resolves the protocol's own base, a LiteLLM client the configured one.
    Asking the same two helpers the factory asks keeps the route from being
    decided on an address the request will not carry.
    """
    from raven.providers.endpoints import provider_endpoints
    from raven.providers.protocol import effective_protocol, native_api_base

    endpoints = provider_endpoints(section)
    protocol = effective_protocol(section, model, provider_name)
    native = protocol in ("responses", "anthropic")
    flat_base = getattr(section, "api_base", None)

    def address_for(endpoint: Any) -> str | None:
        if native:
            return native_api_base(provider_name, protocol, endpoint.api_base or flat_base)
        return endpoint.api_base or fallback_base

    return endpoints, address_for


def section_route(
    section: Any,
    provider_name: str | None,
    model: str,
    *,
    fallback_base: str | None = None,
) -> "tuple[bool, ProviderSpec | None]":
    """The one gateway a request from this section goes through, with whether
    the section states one route at all.

    The same inputs ``make_provider`` hands each client decide it: the
    section's key, and the address the request will carry. Reusing
    ``find_gateway`` keeps one gateway rule instead of a second copy of it.

    Every endpoint the section declares is judged, not only its flat key. A
    section offering several endpoints (``endpoints`` or ``apiKeyList``) builds
    a rotor, and the rotor answers only when all of its inners agree. Reading
    the first key would call a mixed list one route before the build and let a
    window resolved from it be retained for requests another endpoint serves.

    ``(True, None)`` is a direct route -- no gateway is in the way.
    ``(False, None)`` means the section has no one route to state: its
    endpoints disagree, or the section is one only a build can resolve. A
    caller then keeps the answer provisional rather than guessing; no endpoint
    is contacted here.

    The fixed clients -- codex, minimax_oauth, azure -- are direct whatever
    their key or address looks like. ``make_provider`` branches on the spec's
    client before any gateway question, and those clients never consult one; a
    key that happens to carry another gateway's prefix, or a local-looking
    address, must not make the window read as a route the request will not
    take.

    ``section`` is the provider's config section, or ``None`` when the config
    matched none: the name and ``fallback_base`` then answer alone, which is
    what ``Config.get_api_base`` offers a model whose section is absent.
    """
    from raven.providers.registry import find_gateway

    if _built_as_fixed_client(provider_name):
        return True, None

    if section is None:
        return True, find_gateway(provider_name, None, fallback_base)

    # A section listing endpoints (or keys) states each key at its own entry;
    # the flat pair is then not a key source at all. A section with neither
    # keeps one endpoint whose key is possibly resolved from ``apiKeyEnv``.
    declares_its_own = bool(getattr(section, "endpoints", None) or getattr(section, "api_key_list", None))
    endpoints, address_for = _endpoint_addresses(section, provider_name, model, fallback_base=fallback_base)

    routes = [
        find_gateway(
            provider_name,
            endpoint.api_key if declares_its_own else section.effective_api_key,
            address_for(endpoint),
        )
        for endpoint in endpoints
    ]
    # A section that offers no endpoint at all -- an empty list, or a shape
    # whose entries cannot be enumerated -- has no route to judge, so the
    # answer is "not settled" rather than the first of nothing.
    if not routes:
        return False, None
    first = routes[0]
    if any(route != first for route in routes[1:]):
        return False, None
    return True, first


def route_override_id(model: str, *, gateway: ProviderSpec | None, protocol: str) -> str:
    """Match overrides before a connector strips the runtime driver's routing prefix."""
    from raven.providers.base import override_match_id
    from raven.providers.wire import wire_model

    return override_match_id(model, wire_id=wire_model(model, gateway=gateway), protocol=protocol)


def _stated_address(
    section: Any,
    provider_name: str | None,
    model: str,
    *,
    fallback_base: str | None,
    gateway: "ProviderSpec | None",
    overrides: Any = None,
    protocol: Any = None,
) -> "tuple[str | None, bool]":
    """The one address every endpoint a build from ``section`` may pick carries.

    A window a local daemon reported is a fact about one address and one model
    id, so a window read may use it only for a request that reaches exactly
    that address asking that id. The build hands each endpoint
    ``_endpoint_addresses``' answer; when they all name the same server the
    section names one address and a caller may compare it with the daemon a
    probe dialled. ``None`` means it names none -- the endpoints reach
    different servers, none is stated at all, the build's driver is not the one
    the memo's probe travels, or a matching ``model_overrides`` entry may
    replace the id actually sent -- and the caller keeps the id-keyed answer
    rather than guess.

    ``overrides`` is the section's ``model_overrides``. Each builder matches its
    own id -- the LiteLLM shape the resolved wire id, the native Responses and
    Messages bodies the stored id before their prefix comes off -- and both
    rules are asked with that same id (see ``base.override_match_id``). The
    LiteLLM shape applies exactly one matched entry, the longest pattern, while
    the native clients apply every match in dict order. A winning (or, for a
    native client, any) entry that is not fully neutral states no address and,
    in the second half of the return, an unconfirmed identity: the request could
    ask another model, another address or another driver, so nothing resolved
    from the stored id may be retained. The address half keeps the rule above;
    the second half lets the caller mark the whole route provisional even when
    no address was named for another reason.

    "The same server" is ``providers.endpoints.wire_address_identity`` read
    with the route the build will take: ``gateway`` is the spec
    ``section_route`` already resolved for every endpoint -- the same answer
    ``make_provider`` builds the wire id's prefix from -- and only a route whose
    prefix is the Ollama driver (on the chat protocol) drops the ``/api/...``
    paths the memo's key was filed without. Another local deployment or a
    gateway sends under its own prefix, and a native client is its own driver,
    so a base that route cannot confirm as the probed instance states no address
    here. A rotor that later compares its endpoints reaches the same verdict.
    The address returned is the one an endpoint actually states, not the
    normalised spelling: it is what the request carries. No endpoint is
    contacted here.
    """
    from raven.providers.base import every_matching_override_may_change_identity, override_may_change_identity
    from raven.providers.endpoints import wire_address_identity
    from raven.providers.protocol import effective_protocol

    if _built_as_fixed_client(provider_name):
        return None, True
    if protocol is None:
        protocol = effective_protocol(section, model, provider_name)
    match_id = route_override_id(model, gateway=gateway, protocol=protocol)
    if protocol in ("responses", "anthropic"):
        identity_unconfirmed = every_matching_override_may_change_identity(overrides, match_id)
    else:
        identity_unconfirmed = override_may_change_identity(overrides, match_id)
    if identity_unconfirmed:
        return None, False
    if section is None:
        addresses: list[str | None] = [fallback_base]
    else:
        endpoints, address_for = _endpoint_addresses(section, provider_name, model, fallback_base=fallback_base)
        addresses = [address_for(endpoint) for endpoint in endpoints]
    identities = {wire_address_identity(address, gateway, protocol) for address in addresses}
    if None in identities or len(identities) != 1 or not next(iter(identities)):
        return None, True
    stated = next((address for address in addresses if isinstance(address, str) and address.strip()), None)
    return stated, True


def declared_identity_confirmed(
    section: Any,
    provider_name: str | None,
    model: str,
    *,
    fallback_base: str | None,
    gateway: "ProviderSpec | None",
    overrides: Any = None,
    protocol: Any = None,
) -> bool:
    """Whether the effective overrides leave this request's identity as stated.

    The declaration half of ``_stated_address`` without the address: a matched
    ``model_overrides`` entry that may replace the id, the address or the driver
    makes the stored id a placeholder for this request, and no figure resolved
    from it describes what will be sent. A display may call this without
    building a provider or contacting anything; it is the same rule the cold
    route (``request_route``) and the built adapters apply, so a surface cannot
    offer as confirmed a number the request path itself refuses to treat that
    way.

    ``protocol`` asks the question for another wire than the one
    ``effective_protocol`` resolves for this model, which is what lets a caller
    check whether adapters that may share one model's protocol agree about the
    id. It answers about the section's declared route only: a request the
    runtime may send somewhere else (per-model routing) or through an adapter
    built for another model of the same vendor is a different question, and the
    caller must ask that one before offering a figure.
    """
    _stated, confirmed = _stated_address(
        section,
        provider_name,
        model,
        fallback_base=fallback_base,
        gateway=gateway,
        overrides=overrides,
        protocol=protocol,
    )
    return confirmed


def request_route(config: Config, model: str) -> "RequestRoute | None":
    """What the factory can say about a model's request route before a build.

    The section is the one ``agents.defaults.provider`` names, outranking the
    model's own prefix; ``section_route`` makes the same judgement the build
    will. ``None`` means no single route can be stated before the build: the
    section's endpoints disagree about the gateway, or the section is one only
    a build can resolve.

    The address is that declaration's other half: a fixed single endpoint
    states one, which is what lets a window read tell whether a probed daemon is
    the one this request reaches. A section whose endpoints send to different
    addresses -- whose route is not the driver the window probe travels, or
    whose ``model_overrides`` may rename the request -- states none (see
    ``_stated_address``).

    ``identity_unconfirmed`` is the second half of that last verdict: a matched
    override the LiteLLM builder applies may replace the id, address or driver,
    so the stored id names no request whose route can be settled before the
    build. The window read then treats whatever it resolves as provisional and
    keeps none of it.
    """
    from raven.providers.lazy import RequestRoute

    section = config.get_provider(model)
    provider_name = config.get_provider_name(model)
    fallback_base = config.get_api_base(model)
    settled, gateway = section_route(
        section,
        provider_name,
        model,
        fallback_base=fallback_base,
    )
    if not settled:
        return None
    stated, identity_confirmed = _stated_address(
        section,
        provider_name,
        model,
        fallback_base=fallback_base,
        gateway=gateway,
        overrides=config.agents.defaults.model_overrides,
    )
    return RequestRoute(
        gateway=gateway,
        api_base=stated,
        identity_unconfirmed=not identity_confirmed,
    )


def make_lazy_provider(config: Config):
    """Provider that defers the real (litellm-importing) build to the first model
    call, so AgentLoop construction stays fast. Credentials are checked now
    (fail-fast preserved) and the real provider is pre-warmed in the background."""
    from raven.providers.base import GenerationSettings
    from raven.providers.endpoints import provider_endpoints
    from raven.providers.lazy import LazyProvider

    check_provider_credentials(config)
    defaults = config.agents.defaults

    p = config.get_provider(defaults.model)
    eps = provider_endpoints(p) if p else []
    initial_endpoint_label = eps[0].label if len(eps) > 1 else None

    provider = LazyProvider(
        factory=lambda: make_provider(config),
        default_model=defaults.model,
        generation=GenerationSettings(
            temperature=defaults.temperature,
            reasoning_effort=defaults.reasoning_effort,
            timeout=defaults.llm_call_timeout,
            stream_idle_timeout=defaults.stream_idle_timeout,
            first_byte_timeout=defaults.llm_first_byte_timeout,
        ),
        initial_endpoint_label=initial_endpoint_label,
        route=request_route(config, defaults.model),
    )
    provider.prewarm()
    return provider


def make_resolving_provider(config: Config, config_supplier=None, *, allow_unconfigured: bool = False):
    """Provider that resolves each call's vendor from its model name. Used by the
    gateway, where different sessions can be on different vendors at once.
    ``config_supplier`` makes its per-vendor credentials live -- see
    ``ResolvingProvider._refresh_credentials``. A long-running gateway may be
    allowed to start before credentials exist so its settings UI can add them;
    the first model call still validates through ``make_provider``."""
    from raven.providers.resolving_provider import ResolvingProvider

    if not allow_unconfigured:
        check_provider_credentials(config)
    return ResolvingProvider(config, config_supplier=config_supplier)


__all__ = [
    "check_provider_credentials",
    "declared_identity_confirmed",
    "make_lazy_provider",
    "make_provider",
    "make_resolving_provider",
    "request_route",
]
