"""Provider that dispatches each call to a per-model endpoint by model name.

Used by the ``knn`` routing backend, where routable models live on different
OpenAI-compatible endpoints. Models listed in the routing config route to their
configured endpoints; any other model name (e.g. the agent default used by
background subsystems) is served by ``fallback``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.providers.base import ChatDelta, LLMProvider, LLMResponse
from raven.providers.litellm_shape import LiteLLMShape, session_affinity_headers
from raven.providers.relay_provider import litellm_provider

if TYPE_CHECKING:
    from raven.config.schema import ModelEndpoint


def _endpoint_provider(endpoint: "ModelEndpoint") -> LiteLLMShape:
    """Build a LiteLLM provider pinned to one endpoint.

    ``provider_name="custom"`` selects the generic OpenAI-compatible gateway
    spec, so the endpoint's own ``api_base`` / ``api_key`` are carried per call
    and several endpoints coexist in one process. That name is borrowed for its
    api_base/api_key shape only, not as a claim about what is behind it -- a
    ``knn``-routed endpoint's backend is whatever the routing config points at,
    unknowable here, so ``unparsed_reasoning=False`` keeps this endpoint from
    being read as the self-hosted inference server ``custom`` also denotes: a
    front-loaded big vendor routed this way would otherwise have its ordinary
    content cut at a stray ``</think>``, and that cost is worse than the rare
    miss on a routing target that genuinely emits unparsed reasoning.
    """
    if not endpoint.api_base:
        # Without an explicit base LiteLLM falls back to OPENAI_BASE_URL (or
        # api.openai.com), silently shipping the prompt and this endpoint's key
        # to a third party. Routing config must name the endpoint it routes to.
        raise ValueError(f"routing.models entry for {endpoint.model!r} has no api_base")
    return litellm_provider(
        api_key=endpoint.api_key,
        api_base=endpoint.api_base,
        default_model=endpoint.model,
        provider_name="custom",
        extra_headers=session_affinity_headers(),
        unparsed_reasoning=False,
    )


class PerModelProvider(LLMProvider):
    """Route provider calls to a per-model :class:`LiteLLMProvider` by model name."""

    def __init__(self, models: "Sequence[ModelEndpoint]", fallback: LLMProvider):
        super().__init__()
        self._fallback = fallback
        self._by_model: dict[str, LiteLLMShape] = {m.model: _endpoint_provider(m) for m in models if m.model}
        self._default = next(iter(self._by_model), None) or fallback.get_default_model()
        # Per-model sub-providers are built here without generation settings;
        # inherit the fallback's (already configured from AgentDefaults) and push
        # them down so routed calls honor temperature / max_tokens / timeout.
        self.generation = fallback.generation
        # Same for the user's per-model overrides: a routed model must honor
        # them exactly as the default provider does.
        overrides = getattr(fallback, "model_overrides", None) or {}
        for sub in self._by_model.values():
            sub.generation = self.generation
            sub.model_overrides = overrides

    def _pick(self, model: str | None) -> LLMProvider:
        return self._by_model.get(model or "", self._fallback)

    @property
    def provider_name(self) -> str:
        """The one section this provider serves from, or ``""`` when there is no one.

        A caller asks this to name the credential behind a model -- the parent
        binding a sub-agent launch carries is the one here, and without a name
        the child derives one from the model id's head, which is another
        section's credential whenever that head matches a configured vendor.

        The fallback's name is that answer only while this wrapper routes
        nothing. A routed model is served by an endpoint of its own
        (``_endpoint_provider``: a ``custom`` gateway with its own address and
        key), so naming the fallback would hand the child a section that does
        not serve that model -- and the child cannot be told an endpoint at all,
        since ``config.set model`` takes a provider NAME and binds through
        ``ProviderPool.bind``, which does not reapply ``build_model_routing``.
        With a routing table in hand this provider has no single section, which
        is precisely what ``EndpointRotorProvider`` can answer for: every
        endpoint of a rotor is one section, and these are not.
        """
        if self._by_model:
            return ""
        return getattr(self._fallback, "provider_name", "") or ""

    def get_default_model(self) -> str:
        return self._default

    def wire_model_id(self, model: str) -> str:
        """Asked of whichever endpoint would serve this model, since that is the
        one whose wire decides the id -- the same routing that ``chat`` uses."""
        return self._pick(model).wire_model_id(model)

    def reasoning_destination(self, model: str | None = None) -> "LLMProvider | None":
        """Asked of whichever endpoint would serve this model, like ``wire_model_id``."""
        return self._pick(model).reasoning_destination(model)

    def wire_route(self, model: str) -> "tuple[str, Any | None] | None":
        """See ``LLMProvider.wire_route``: the picked endpoint is the one that knows.

        The fallback may be a lazy provider, whose own answer is ``None`` until
        it is built; forwarding keeps that state visible instead of letting the
        base method call it settled.
        """
        picked = self._pick(model)
        route = getattr(picked, "wire_route", None)
        return route(model) if callable(route) else (picked.wire_model_id(model), None)

    def window_route(self, model: str) -> "tuple[tuple[str, Any | None] | None, str | None]":
        """The route and the address of the provider that will serve ``model``.

        A model this routing table does not name is served by ``fallback`` --
        the caller's own provider, which on a gateway install is the resolver
        over the configured section. The wrapper itself carries no address, so
        the inherited answer for the second half would be ``None`` and a
        single-endpoint daemon the fallback does reach would stay unusable for
        a window read even though the request goes to exactly that daemon.
        Asking the picked provider once keeps both facts on one adapter (see
        ``LLMProvider.window_route``); this read refreshes no adapter and asks
        nothing over the network, and the address it forwards is the one the
        picked provider already declares for its request.
        """
        picked = self._pick(model)
        ask = getattr(picked, "window_route", None)
        if callable(ask):
            return ask(model)
        route = getattr(picked, "wire_route", None)
        resolved = route(model) if callable(route) else (picked.wire_model_id(model), None)
        base = getattr(picked, "api_base", None)
        return resolved, (base if isinstance(base, str) and base.strip() else None)

    def window_api_base(self, model: str) -> str | None:
        """Answered from the same single read as ``window_route``.

        Kept as its own entry so a caller that asks the address alone sees the
        served endpoint's, never the wrapper's own (empty) field.
        """
        return self.window_route(model)[1]

    def supports_prompt_caching(self, model: str) -> bool:
        """Asked of the endpoint that would serve this model, for the same reason
        as ``wire_model_id``: the field rides on that endpoint's wire, and the
        routed endpoint is not always the fallback's."""
        return self._pick(model).supports_prompt_caching(model)

    def reasoning_wire_keys(self, model: str | None, reasoning_effort: str | None) -> Any:
        """Asked of the endpoint that would serve this model, like
        ``supports_assistant_prefill``: which efforts collapse into one request is
        a property of that endpoint's wire."""
        return self._pick(model).reasoning_wire_keys(model, reasoning_effort)

    def supports_assistant_prefill(self, model: str | None = None) -> bool:
        """Asked of the endpoint that would serve this model, like
        ``supports_prompt_caching``: the vendor rule rides on that endpoint."""
        return self._pick(model).supports_assistant_prefill(model)

    @property
    def disable_auto_cache_control(self) -> bool:
        return getattr(self, "_disable_auto_cache_control", False)

    @disable_auto_cache_control.setter
    def disable_auto_cache_control(self, value: bool) -> None:
        """Fan out to every routed endpoint and the fallback, like the
        ``generation`` and ``model_overrides`` push-down in ``__init__``.

        Assigned after construction by the caller that installed CacheOptimizer.
        Held here alone it would leave each sub-provider marking its own system
        block on top of the ones the strategy placed.
        """
        self._disable_auto_cache_control = value
        for sub_provider in self._by_model.values():
            sub_provider.disable_auto_cache_control = value
        self._fallback.disable_auto_cache_control = value

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        return await self._pick(model).chat(messages, tools, model=model, **kwargs)

    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        fallback_models: list[str] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        """Dispatch each hop of the fallback chain to its own routed endpoint.

        The base ``chat_with_retry`` (see ``LLMProvider``) runs the whole
        ``[model, *fallback_models]`` chain through a single provider
        instance, which is right when one instance can reach every hop --
        but here each hop may be a different ``knn``-routed endpoint (see
        ``_endpoint_provider``). Picking a sub-provider once, up front, and
        handing it the full chain would send every fallback model to the
        *primary* model's endpoint. Instead, ``_pick`` runs per hop, and each
        hop's own ``chat_with_retry`` is called with ``fallback_models=[]``
        so it keeps its own retry ladder without also retrying other hops'
        endpoints.

        Continuation between hops mirrors ``LLMProvider.chat_with_retry``:
        move to the next hop only on an error classified ``should_fallback``
        with a hop remaining; otherwise the response is returned as-is.

        The ``can_serve`` skip and the cache_control strip also mirror that
        loop (see ``LLMProvider.chat_with_retry``): a per-model sub-provider
        picked for a later hop can be just as unable to serve it, or just as
        unable to read a cache marker set for the primary model's vendor, as
        the single-instance case those guards were written for.
        """
        from raven.providers import effort_levels, prompt_cache

        model_chain = [model, *(fallback_models or [])]
        response: LLMResponse | None = None
        for idx, current_model in enumerate(model_chain):
            sub = self._pick(current_model)
            if idx and not sub.can_serve(current_model or ""):
                logger.warning(
                    "Skipping fallback model={} - this provider instance cannot serve it (wrong vendor)",
                    current_model,
                )
                continue
            if idx and not prompt_cache.accepts_cache_control(current_model or ""):
                messages, tools = prompt_cache.strip(messages, tools)
            hop_kwargs = kwargs
            effort = kwargs.get("reasoning_effort")
            if idx and isinstance(effort, str) and effort:
                # The sub-provider below gets ``fallback_models=[]``, so the
                # base loop's hop clamp never sees that this is a fallback.
                # Re-clamp here, where the hop is still visible.
                hop = effort_levels.downgrade(
                    effort,
                    effort_levels.levels_for(
                        current_model or "",
                        provider=getattr(sub, "provider_name", "") or "",
                    ),
                )
                if hop != effort:
                    hop_kwargs = {**kwargs, "reasoning_effort": hop}
                    logger.debug(
                        "routed fallback model={} does not declare reasoning_effort={}; sending {}",
                        current_model,
                        effort,
                        hop or "none",
                    )
            response = await sub.chat_with_retry(messages, tools, model=current_model, fallback_models=[], **hop_kwargs)
            if response.finish_reason != "error":
                return response

            classification = response.error_classification or self.classify_error(content=response.content)
            has_next = idx + 1 < len(model_chain)
            if has_next and classification.should_fallback:
                continue
            return response

        assert response is not None  # noqa: S101 - the chain is never empty, so the loop above always ran
        return response

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatDelta]:
        async for delta in self._pick(model).chat_stream(messages, tools, model=model, **kwargs):
            yield delta
