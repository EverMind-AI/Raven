"""``model.*`` RPC handlers — backend for the TUI ``/model`` v1 picker.

These handlers back the TUI ``/model`` picker and the page's provider pane:

* ``model.options`` — current model/provider + one row per provider, or the
  selection alone with ``include_providers=False``.
* ``model.save_key`` — store an api_key (+ optional api_base) for a provider.
* ``model.disconnect`` — clear a provider's stored credentials.
* ``model.reveal_key`` — read back the one key ``save_key`` stored, for a
  reader who pressed the eye beside it.
* ``model.add_model`` / ``model.remove_model`` — edit a provider's curated
  model list.
* ``model.endpoints`` / ``model.add_endpoint`` / ``model.remove_endpoint`` —
  edit the several url/key groups one provider section can carry, each write
  answering with the refreshed (key-redacted) list.
* ``model.set_protocol`` — set or clear one model's API wire override.

All write helpers live in ``raven.config.update_providers`` (the single
write path for provider config); the handlers wrap the synchronous calls in
``asyncio.to_thread`` so the event loop is not blocked on disk IO. OAuth
providers cannot have keys written from the picker — that is gated to
``raven provider login`` and surfaced as -32012.
"""

from __future__ import annotations

import asyncio
import time
from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from raven.config.loader import ConfigReadError
from raven.config.update_providers import (
    _redact_headers,
    add_provider_endpoint,
    add_provider_model,
    add_provider_models,
    get_provider_config,
    list_provider_endpoints,
    list_providers,
    provider_extra_headers,
    remove_provider_endpoint,
    remove_provider_model,
    reset_provider,
    set_provider_fields,
)
from raven.providers.auth import credential_status
from raven.providers.common_models import common_models_for, litellm_models_for
from raven.providers.endpoints import provider_endpoints
from raven.providers.registry import (
    SHAPE_ENDPOINT,
    SHAPE_LOCAL,
    SHAPE_OAUTH,
    auth_shape,
    canonical_provider_name,
    find_by_model,
    find_by_name,
    split_model_id,
)
from raven.providers.wire import stored_model_id
from raven.rpc.errors import (
    ConfigValidationError,
    NotSupportedError,
)
from raven.rpc.models import (
    ModelAddEndpointParams,
    ModelAddModelParams,
    ModelAddModelsParams,
    ModelCheckKeyParams,
    ModelDisconnectParams,
    ModelEndpointsParams,
    ModelFetchModelsParams,
    ModelOauthLoginParams,
    ModelOptionsParams,
    ModelRemoveEndpointParams,
    ModelRemoveModelParams,
    ModelRevealKeyParams,
    ModelSaveKeyParams,
    ModelSetFieldsParams,
    ModelSetProtocolParams,
)

if TYPE_CHECKING:
    from raven.providers.catalog import VendorFacts
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.session import AgentLoopFactory


#: How long a catalogue fetch may take. Longer than the picker's own probes
#: because a person pressed a button and is watching: an aggregator listing
#: three hundred models over a slow link is a wait worth sitting through, where
#: a background refresh that took this long would be a stall nobody asked for.
_FETCH_TIMEOUT_S = 20


def _parse(model_cls: type, params: dict) -> Any:
    try:
        return model_cls.model_validate(params)
    except ValidationError as exc:
        raise ConfigValidationError(
            f"invalid params for {model_cls.__name__}",
            data={"errors": exc.errors(include_url=False)},
        ) from exc


#: "No section was passed in" marker for the helpers below -- distinct from
#: ``None``, which is what a provider absent from the config resolves to.
_UNLOADED: Any = object()

_LIVE_MODEL_CACHE_TTL_SECONDS = 5.0
_LIVE_MODEL_CACHE: dict[tuple[str, str], tuple[float, tuple[str, ...]]] = {}


def _accepts_api_key(slug: str, kind: str) -> bool:
    """Whether this provider has a key field at all.

    Everything but an OAuth flow and a local deployment does. A local one is
    reached by address,
    except for the servers that can be put behind a token -- Ollama's remote
    mode and LM Studio's server setting both can be, and a deployment on
    someone else's machine usually is. Which those are is declared on the spec
    (``accepts_optional_api_key``) rather than matched by name here: the
    settings pane, the wizard and the save handler all ask this question, and
    three copies of one list is how the second such provider gets the field in
    one place and not another.
    """
    if kind == SHAPE_OAUTH:
        return False
    if kind != SHAPE_LOCAL:
        return True
    spec = find_by_name(canonical_provider_name(slug))
    return bool(spec and spec.accepts_optional_api_key)


def _configured_models(slug: str, *, section: Any = _UNLOADED) -> list[str]:
    """Only what this provider's config section lists, in the order it lists it.

    Distinct from ``_provider_models`` below, which is the picker's offer: that
    one adds a curated shortlist and a catalogue on top, so a provider nobody
    has configured still has something to choose from. A settings page asking
    "which models have I added here" must not be answered with those -- it read
    as seven models already added to a provider with no key.
    """
    if section is _UNLOADED:
        try:
            cfg = get_provider_config(slug, redact_secrets=False)
        except KeyError:
            cfg = {}
        models = cfg.get("models", [])
    else:
        models = getattr(section, "models", None) or []
    return list(models) if isinstance(models, list) else []


def _provider_models(slug: str, *, configured: bool, section: Any = _UNLOADED) -> list[str]:
    from_config = _configured_models(slug, section=section)
    # Priority: what the user configured (manual entry via ``model.add_model``
    # writes here), then the curated shortlist, then LiteLLM's own catalogue,
    # then whatever the configured runtime reports. Curated before catalogue because
    # the shortlist is a few models worth recommending and the catalogue is
    # everything, deprecated snapshots included; catalogue after it because eleven
    # providers have no shortlist at all, which is why the picker used to offer
    # them nothing; the live source is last because asking may cost a request
    # (see ``_runtime_models``).
    from raven.providers.served_models import recall
    from raven.providers.wire import merge_key

    out: list[str] = []
    seen: set[str] = set()
    # What the vendor itself last named, after the shortlist and before the
    # bundled catalogue: current where the catalogue lags, and read from disk,
    # so offering it costs the picker no request.
    served = tuple(recall(slug)) if configured else ()
    chain = (
        *from_config,
        *common_models_for(slug),
        *served,
        *litellm_models_for(slug),
        *_runtime_models(slug, configured=configured, section=section),
    )
    for candidate in chain:
        # By identity: a model reaching this list from two sources in two
        # spellings used to appear twice in the picker.
        key = merge_key(slug, candidate)
        if key not in seen:
            seen.add(key)
            out.append(candidate)

    return out


def _runtime_models(slug: str, *, configured: bool, section: Any = _UNLOADED) -> tuple[str, ...]:
    """Models reported by a configured runtime rather than a static catalogue.

    Codex has no static list worth offering: the registry default is refused by
    the backend, and the entries LiteLLM's table carries are not the slugs an
    account is entitled to. LM Studio serves whichever models are loaded in the
    local process, so its ``/v1/models`` response is likewise authoritative.

    An unconfigured provider has nothing to report. LM Studio probes are cached
    briefly so repeated picker refreshes do not turn into repeated local HTTP
    calls, while a model loaded after the picker opens appears within seconds.
    """
    if not configured:
        return ()

    if slug == "openai_codex":
        from raven.providers.codex_catalog import account_models

        return tuple(_stored_spelling(slug, model) for model in account_models())

    if slug != "lm_studio":
        return ()

    if section is _UNLOADED:
        try:
            cfg = get_provider_config(slug, redact_secrets=False)
        except KeyError:
            cfg = {}
        api_base = str(cfg.get("api_base") or "")
    else:
        api_base = str(getattr(section, "api_base", None) or "")

    cache_key = (slug, api_base)
    now = time.monotonic()
    cached = _LIVE_MODEL_CACHE.get(cache_key)
    if cached and now - cached[0] < _LIVE_MODEL_CACHE_TTL_SECONDS:
        return cached[1]

    from raven.config.update_providers import test_provider

    result = test_provider(slug, timeout_s=2)
    raw_models = result.get("model_ids") if result.get("ok") else None
    models = tuple(_stored_spelling(slug, model) for model in (raw_models or []) if isinstance(model, str) and model)
    _LIVE_MODEL_CACHE[cache_key] = (now, models)
    return models


def _provider_section(slug: str, section: Any) -> Any:
    """This provider's configured section, read when the caller did not pass it.

    ``_UNLOADED`` means the caller had no config in hand; ``None`` means the
    config has no section for this provider. A single-row refresh and the
    all-rows list must answer from the same section, or the row changes shape
    with the handler that returned it.
    """
    if section is not _UNLOADED:
        return section
    from raven.config.loader import load_config

    try:
        return load_config().providers.get(slug)
    except Exception:
        return None


def _configured_model_overrides() -> Any:
    """``agents.defaults.modelOverrides``, or ``_UNLOADED`` when it cannot be read.

    The picker's identity test reads the same overrides the request path does.
    A file that cannot be loaded leaves the question unanswered; the caller
    treats that as "cannot stand behind a window" rather than as "no override".
    """
    from raven.config.loader import load_config

    try:
        return load_config().agents.defaults.model_overrides
    except Exception:
        return _UNLOADED


def _configured_routing() -> Any:
    """``routing`` from the live config, or ``_UNLOADED`` when it cannot be read.

    A row is drawn from one provider section, but the runtime may send its
    request somewhere else first: the ``knn`` backend wraps the provider in
    ``PerModelProvider``, which serves an id the routing table names from that
    endpoint's own ``custom`` adapter (``core/provider_stack.py``). A row whose
    request leaves the section cannot stand behind the section's figure, so an
    unreadable file is treated the way an unreadable overrides map is -- as no
    answer to stand behind.
    """
    from raven.config.loader import load_config

    try:
        return load_config().routing
    except Exception:
        return _UNLOADED


def _served_by_another_endpoint(routing: Any, model: str) -> bool:
    """Whether ``knn`` routing sends this exact id past the section it is listed in.

    The wrapper matches the request's model id against its own table verbatim
    (``PerModelProvider._pick``), so the same exact comparison is what answers
    here. Anything else -- routing disabled, another backend, a name the table
    does not carry -- falls back to the section, which is the provider these
    rows are drawn from.
    """
    if not getattr(routing, "enabled", False) or getattr(routing, "backend", "") != "knn":
        return False
    return any(getattr(entry, "model", None) == model for entry in (getattr(routing, "models", None) or []))


def _declared_protocols(slug: str, section: Any) -> set[str] | None:
    """Every wire this section's declared models may be built for, or None.

    ``ResolvingProvider`` caches one adapter per *vendor*, built from whichever
    model asked first (``resolving_provider.py``), so two models in one section
    that resolve to different protocols can share an adapter depending on build
    order. This is the set a row's identity verdict has to agree across; a
    caller listing many rows computes it once and hands it to each.

    ``None`` means the declaration could not be read. The row then offers no
    window, the same way an unreadable overrides map does: a figure nothing can
    stand behind must not become an explicit setting.
    """
    from raven.providers.protocol import effective_protocol

    try:
        declared = [name for name in (getattr(section, "models", None) or []) if isinstance(name, str) and name]
        return {str(effective_protocol(section, name, slug)) for name in declared}
    except Exception:
        return None


def _shown_window(
    slug: str,
    model: str,
    section: Any,
    *,
    overrides: Any = _UNLOADED,
    routing: Any = _UNLOADED,
    protocols: set[str] | None = None,
) -> int | None:
    """The window this row may offer, or None when it cannot stand behind one.

    The section's route is judged the way the build judges it
    (``factory.section_route``) without building a provider or waiting for its
    metadata. An explicit gateway section then shows the row its requests use,
    rather than the vendor figure its stored id names.

    A section whose endpoints disagree states no route, and this row offers
    nothing: a settings surface writes the row's number as
    ``agents.defaults.contextWindowTokens`` when the user switches it to a
    fixed window, and an estimate about a route the section has not chosen must
    not become an explicit setting the runtime then trusts above every later
    resolution. The same applies to a route that cannot be judged at all.

    A matched ``model_overrides`` entry that may replace the request's id,
    address or driver has the same consequence, and for the same reason: the
    stored model no longer names what will be sent, so its figure is not that
    request's window. The test is the one the cold route and the built adapters
    share (``factory.declared_identity_confirmed``), and it is asked without
    building, refreshing or contacting anything. The row then carries no
    window, which every surface already renders as "unknown".

    That test answers about the section's declared route, so two runtime facts
    that can move the request outside it are checked first. An id the ``knn``
    routing table names is served by that endpoint's own adapter, not by the
    section this row is drawn from, and the section's figure is then a figure
    about a provider the request never reaches. And a section whose declared
    models resolve to different wires may build any of them from one
    vendor-cached adapter (``resolving_provider.py``), so a verdict that only
    holds for this row's own wire is not a verdict about the request; the row
    offers nothing unless every wire the section declares reaches the same one.
    Both are display refusals, not route changes: what the runtime sends is
    untouched (unifying the picker with the runtime's effective route is a
    larger change, and is not attempted here).

    The window is read from what is on hand, like every other window this
    picker shows; a cold catalogue leaves the badge off. These reads disable
    external fetches, but they are not free of local work: a cache-only tier
    may still ask the host through the local relay, and a relay fault is the
    host refusing that one question. The badge is auxiliary, so none of it may
    fail the row or the list it belongs to -- a route that cannot be judged, a
    credential that cannot be resolved, or a metadata read that raises all
    leave the badge off.

    A window a daemon reported is not offered. That figure is a fact about one
    running instance, and this row does not know which instance the section
    reaches; a settings surface can adopt the row's number as an explicit
    fixed setting, which would then outrank every later resolution. The badge
    is therefore the id-keyed answer only -- the static table or the
    catalogue, plus the gateway's own row for a gateway section -- and the
    daemon question is left to the turn that actually sends the request.
    """
    from raven.providers.factory import declared_identity_confirmed, section_route
    from raven.providers.rates import gateway_context_window, resolve_context_window

    try:
        if overrides is _UNLOADED:
            overrides = _configured_model_overrides()
        if overrides is _UNLOADED:
            return None
        if routing is _UNLOADED:
            routing = _configured_routing()
        if routing is _UNLOADED:
            return None
        if _served_by_another_endpoint(routing, model):
            return None
        spec = find_by_name(slug)
        base = getattr(section, "api_base", None) or (spec.usable_default_api_base if spec else None)
        if section is not None:
            settled, gateway = section_route(section, slug, model, fallback_base=base)
            if not settled:
                return None
        else:
            gateway = None
        # The verdict has to be the same for every wire this section's adapter
        # may be built for; a split answer means the row's figure describes a
        # request this section does not (yet) know how it will send.
        wires: set[str] = set(protocols or ())
        if section is not None:
            from raven.providers.protocol import effective_protocol

            if protocols is None:
                declared = _declared_protocols(slug, section)
                if declared is None:
                    return None
                wires |= declared
            wires.add(str(effective_protocol(section, model, slug)))
        verdicts = {
            declared_identity_confirmed(
                section,
                slug,
                model,
                fallback_base=base,
                gateway=gateway,
                overrides=overrides,
                protocol=wire,
            )
            for wire in (wires or {None})
        }
        if verdicts != {True}:
            return None
        if gateway is not None and gateway.is_gateway:
            return gateway_context_window(model, gateway)
        return resolve_context_window(model, allow_fetch=False, allow_endpoint_memo=False)
    except Exception:
        return None


def _model_labels(
    slug: str,
    models: "list[str]",
    *,
    section: Any = _UNLOADED,
    overrides: Any = _UNLOADED,
    routing: Any = _UNLOADED,
) -> dict[str, dict[str, Any]]:
    """Display facts for each offered id, skipping the ones nothing knows about.

    What the user wrote under ``model_overlay`` wins: they are describing their
    own deployment, and for a model no catalogue carries they are the only
    source there is.

    An entry is emitted for anything showable, not only for a described one: a
    gateway lists models the vendor rows tag without naming, and skipping those
    would drop the icon row along with the label it does not have.

    The context window comes from ``rates`` rather than from the registry the
    rest of this row reads, and never fetches: a window sizes trimming, so the
    figure a picker shows must be the one a request is sized with, and a UI call
    is no place to reach the network. When the section's route is known, that
    route's row answers (see ``_shown_window``); a cold cache answers None,
    which the surfaces render as no badge rather than as a zero.

    ``overrides`` and ``routing`` are the two config facts ``_shown_window``
    judges identity with. A caller listing every row has read them already and
    passes them down, so the picker parses the config once instead of twice per
    provider; ``_UNLOADED`` means "read it here", which is what a one-row caller
    does.
    """
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of
    from raven.providers.served_models import recall
    from raven.providers.wire import merge_key

    loaded = _provider_section(slug, section)
    overlays = _configured_overlays(slug, section=loaded)
    if overrides is _UNLOADED:
        overrides = _configured_model_overrides()
    if routing is _UNLOADED:
        routing = _configured_routing()
    declared_protocols = _declared_protocols(slug, loaded) if loaded is not None else set()
    served = {merge_key(slug, model): facts for model, facts in recall(slug).items()}
    out: dict[str, dict[str, Any]] = {}
    for model in models:
        facts = served.get(merge_key(slug, model))
        row = describe(slug, model, overlay=_overlay_for(overlays, slug, model), vendor=_vendor_facts(facts))
        window = (
            None
            if declared_protocols is None
            else _shown_window(slug, model, loaded, overrides=overrides, routing=routing, protocols=declared_protocols)
        )
        if not (row.described or row.tagged or window or row.reasoning_efforts):
            # A model only the vendor's own list names still has the kind that
            # list proved, which is what keeps an embedding model out of the
            # chat slot's column.
            if facts and facts.get("kind"):
                out[model] = {"label": row.label, "kind": str(facts["kind"])}
            continue
        entry: dict[str, Any] = {
            "label": row.label,
            "kind": kind_of(row.capabilities, row.output_modalities),
        }
        if row.description:
            entry["description"] = row.description
        if row.capabilities:
            entry["capabilities"] = list(row.capabilities)
        if row.reasoning_efforts:
            entry["reasoning_efforts"] = list(row.reasoning_efforts)
        if row.input_modalities:
            entry["input_modalities"] = list(row.input_modalities)
        if row.output_modalities:
            entry["output_modalities"] = list(row.output_modalities)
        if window:
            entry["context_window"] = window
        out[model] = entry
    return out


def _configured_overlays(slug: str, *, section: Any = _UNLOADED) -> dict[str, Any]:
    """This provider's user-written model descriptions, keyed by merge key.

    Keyed by identity rather than by the string the user typed, so an overlay
    written against a bare id still matches the qualified id the picker offers.

    ``section`` lets a caller that already loaded the config hand the
    provider's section in (the all-rows path loads once instead of once per
    row); left unset, the config is read here.
    """
    from raven.providers.wire import merge_key

    section = _provider_section(slug, section)
    overlay = getattr(section, "model_overlay", None) or {}
    return {merge_key(slug, model): value for model, value in overlay.items()}


def _overlay_for(overlays: dict[str, Any], slug: str, model: str) -> Any:
    from raven.providers.wire import merge_key

    return overlays.get(merge_key(slug, model))


def _vendor_facts(facts: Any) -> "VendorFacts | None":
    """The vendor's per-model facts in the shape ``describe`` takes, or None."""
    from raven.providers.catalog import VendorFacts

    if not isinstance(facts, dict):
        return None
    outputs = tuple(name for name in facts.get("output_modalities") or [] if isinstance(name, str))
    capabilities = tuple(name for name in facts.get("capabilities") or [] if isinstance(name, str))
    if not outputs and not capabilities:
        return None
    return VendorFacts(capabilities=capabilities, output_modalities=outputs)


def _docs_url(slug: str) -> str | None:
    """The provider's model documentation, or None when the registry has none."""
    from raven.providers.registry_data import provider_metadata

    website = provider_metadata(slug).get("metadata") or {}
    docs = (website.get("website") or {}).get("docs") if isinstance(website, dict) else None
    return docs if isinstance(docs, str) and docs else None


def _build_provider_entry(
    slug: str,
    *,
    current_provider: str | None,
    providers: dict[str, dict[str, Any]] | None = None,
    section: Any = _UNLOADED,
    overrides: Any = _UNLOADED,
    routing: Any = _UNLOADED,
) -> dict[str, Any]:
    spec = find_by_name(slug)
    if providers is None:
        providers = {p["name"]: p for p in list_providers()}
    info = providers.get(slug, {})

    kind = auth_shape(slug)
    is_oauth = kind == SHAPE_OAUTH
    configured = bool(info.get("configured"))
    # `configured` is the whole answer, local or not: the credential gate already
    # knows that a local deployment is reached by address, and it does not count
    # the spec's shipped default as configuration -- an untouched install reads
    # False for every one of them.
    #
    # A `local_key` term used to sit here, requiring a bearer token before a
    # local provider counted as authenticated. It made the ordinary way to run
    # Ollama -- an address and no key -- report as unauthenticated, which the
    # TUI picker files under "not set up" and then offers a sign-in for a
    # provider that needs no key. It also read a field only one of the two
    # callers passes, so `save_key` and `model.options` answered differently
    # about the state the save had just written.
    authenticated = configured
    warning = ""
    if is_oauth and not configured:
        warning = f"run `raven provider login {slug.replace('_', '-')}` to authenticate"

    models = _provider_models(slug, configured=configured, section=section)
    from raven.providers.protocol import effective_protocol, native_api_base

    loaded = section if section is not _UNLOADED else None
    protocols = {model: effective_protocol(loaded, model, slug) for model in models}
    if configured and not (spec and spec.client):
        from raven.providers.endpoints import provider_endpoints

        endpoints = provider_endpoints(section) if section is not _UNLOADED else []
        missing = sorted(
            {
                protocol
                for protocol in protocols.values()
                if protocol != "chat"
                and (not endpoints or any(not native_api_base(slug, protocol, ep.api_base) for ep in endpoints))
            }
        )
        if missing:
            warning = (
                "Explicit API base required for " + ", ".join(missing) + "; select a compatible endpoint or protocol."
            )
    protocol_overrides = {}
    if section is not _UNLOADED:
        raw_overrides = getattr(section, "model_protocols", {}) or {}
        if isinstance(raw_overrides, dict):
            protocol_overrides = {str(model): str(protocol) for model, protocol in raw_overrides.items()}
    return {
        # Names and one-liners for the ids above, so the picker shows what a
        # model is rather than only what it is called on the wire. Omitted for
        # ids no catalogue carries -- a local finetune, or a release newer than
        # the bundled snapshot -- and the picker falls back to the id for those.
        "model_labels": _model_labels(slug, models, section=section, overrides=overrides, routing=routing),
        "slug": slug,
        "name": info.get("display_name") or (spec.label if spec else slug),
        "homepage": (spec.homepage or None) if spec else None,
        "key_url": (spec.key_url or None) if spec else None,
        # Where this vendor documents its models, as the registry files it. The
        # homepage is not that link: a settings page asking "which model do I
        # put here" wants the model index, not a marketing front page.
        "docs": _docs_url(slug),
        "authenticated": authenticated,
        # Whether the key the picker's field would replace is already there.
        # The address screen is reachable for a provider that has a key and no
        # address, and that user may no longer hold the key: an empty field
        # keeps it rather than making the screen unusable.
        "has_key": bool(info.get("has_key")),
        "is_current": slug == current_provider,
        "auth_type": kind,
        "key_env": (spec.env_key or None) if spec else None,
        "api_base": info.get("api_base"),
        # Each header's name with its value redacted: the advanced card lists
        # what is configured and removes by name, and never sees a value.
        "extra_headers": (_redact_headers(getattr(section, "extra_headers", None) or {}) or {})
        if section is not _UNLOADED
        else {},
        # `display_api_base`, not `default_api_base`: the pane wants the vendor
        # address even where the spec states none for its own use.
        "default_api_base": (spec.display_api_base or None) if spec else None,
        "models": models,
        # What this section actually lists, which is a different question from
        # the offer above: the settings page manages a list, the picker offers
        # one, and the offer includes a shortlist nobody added.
        "configured_models": _configured_models(slug, section=section),
        "protocols": protocols,
        "protocol_overrides": protocol_overrides,
        "total_models": len(models),
        "gateway": bool(spec and spec.is_gateway),
        # Whether the image and video roles may run here; the save that refuses a
        # provider reads the same registry fields.
        "image_api": bool(spec and spec.image_api),
        "video_api": bool(spec and spec.video_api),
        # Every prefix that names this provider, for a client comparing two
        # spellings of one model: `route_names` is what `merge_key` strips, and
        # the spec says to compare against it rather than rebuild it, so it
        # travels instead of being mirrored on each surface.
        "route_names": sorted(spec.route_names) if spec else [],
        # "An address must be supplied" -- the gate's answer, not the shape's:
        # an endpoint-credential spec that ships a usable default (custom's
        # localhost gateway) runs on a bare key, and the picker must not
        # demand what the gate does not.
        "needs_api_base": kind == SHAPE_LOCAL
        or (kind == SHAPE_ENDPOINT and not (spec and spec.usable_default_api_base)),
        # Offered as a list, so the pane asks instead of leaving a host to type.
        "platforms": [
            {"label": label, "api_base": base, "signup_url": signup}
            for label, base, signup in (spec.platforms if spec else ())
        ],
        # Whether to draw a key field. Answered here so the settings pane and
        # the wizard cannot disagree about it.
        "accepts_api_key": _accepts_api_key(slug, kind),
        "warning": warning,
    }


async def _entry_off_loop(slug: str, current_provider: str | None) -> dict[str, Any]:
    """Build one picker row without blocking the event loop.

    Reading the candidate chain imports LiteLLM the first time, which takes
    seconds -- long enough to stall this session's token stream. Every handler
    that returns a row goes through here rather than warming the cache in one
    and reading it inline in the others: a first read that failed leaves nothing
    to reuse, and handler order is up to the client.
    """
    return await asyncio.to_thread(_build_provider_entry, slug, current_provider=current_provider)


async def _entries_off_loop(current_provider: str | None) -> list[dict[str, Any]]:
    """Build every picker row in one thread hop rather than one hop per row.

    The config is also read once for all rows rather than once per row:
    ``_build_provider_entry`` re-derives the ``list_providers`` mapping, the
    provider's own section, and the two facts a row's window identity is judged
    with (``agents.defaults.modelOverrides`` and ``routing``) when called for a
    single row, and all four are hoisted here for the all-rows case. Reading
    them per row is what made the picker parse the file twice per provider.
    """

    def _build() -> list[dict[str, Any]]:
        from raven.config.loader import load_config

        rows = list_providers()
        providers = {p["name"]: p for p in rows}
        overrides: Any = _UNLOADED
        routing: Any = _UNLOADED
        try:
            config = load_config()
            sections = config.providers
            overrides = config.agents.defaults.model_overrides
            routing = config.routing
        except Exception:
            sections = None
        return [
            _build_provider_entry(
                p["name"],
                current_provider=current_provider,
                providers=providers,
                section=sections.get(p["name"]) if sections is not None else _UNLOADED,
                overrides=overrides,
                routing=routing,
            )
            for p in rows
        ]

    return await asyncio.to_thread(_build)


def _current_selection() -> tuple[str, str | None]:
    from raven.core.config_stack import load_runtime_config

    config = load_runtime_config(None, None)
    current_model = config.agents.defaults.model
    provider = config.agents.defaults.provider
    if not provider or provider == "auto":
        spec = find_by_model(current_model) if current_model else None
        provider = spec.name if spec else None
    else:
        # The picker keys its rows by the current name; a config written before
        # a rename would match none of them.
        provider = canonical_provider_name(provider)
    return current_model, provider


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def model_options(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Which models exist, and which one *this conversation* is on.

    The session matters: the model is per conversation now, so answering from
    ``agents.defaults`` would star the wrong row for every session that has
    switched -- the picker would disagree with the status bar it sits under.

    ``include_providers=False`` answers the second question alone, with an
    empty ``providers`` list, so a page can show the selection without waiting
    for every provider's row to be built.
    """
    parsed = _parse(ModelOptionsParams, params)
    current_model, current_provider = _current_selection()
    session_model = _session_model(agent_loop_factory, getattr(parsed, "session_id", None))
    if session_model:
        current_model = session_model
        spec = find_by_model(session_model)
        if spec is not None:
            current_provider = spec.name
        else:
            # No spec of ours -- a passthrough vendor (mistral, xai) that
            # ``ProvidersConfig`` supports and the picker does list. The stored
            # id still names its provider, because every switch writes it there
            # via ``stored_model_id``, so read the head rather than fall through
            # to ``agents.defaults.provider``: that would star another vendor's
            # row for a session running on this one's key, which is the exact
            # question a user reads the marked row to answer. An unknown head
            # stars nothing, which beats starring the wrong thing.
            head, _ = split_model_id(session_model)
            if head:
                current_provider = canonical_provider_name(head)
    result: dict[str, Any] = {"model": current_model, "provider": current_provider or "", "providers": []}
    if parsed.include_providers:
        from raven.providers.oauth_login import completed_attempts
        from raven.providers.rates import warm_catalog_in_background

        # The windows below are read from whatever catalogue is already in hand
        # (``_model_labels`` never fetches on a UI call), and nothing else on this
        # page would ever fill it: the warm otherwise runs only when a vision probe
        # misses, so a home whose models all answer that question keeps showing the
        # figures it cached weeks ago -- or none at all. Asking here is what makes
        # the window a picker shows follow the vendor's published one. Guarded
        # inside against a fresh table and against retry storms, and off the loop.
        # A selection-only read draws no rows, so it has no window to keep fresh:
        # it builds no provider rows and leaves the warm to the full read.
        warm_catalog_in_background()
        result["providers"] = await _entries_off_loop(current_provider)
        if attempts := completed_attempts():
            result["oauth_completed_attempts"] = attempts
    return result


async def model_set_protocol(params: dict) -> dict:
    parsed = _parse(ModelSetProtocolParams, params)
    from raven.config.update_providers import get_provider_config

    section = get_provider_config(parsed.slug, redact_secrets=False)
    overrides = dict(section.get("model_protocols") or {})
    if parsed.protocol == "auto":
        overrides.pop(parsed.model, None)
    else:
        overrides[parsed.model] = parsed.protocol
    try:
        await asyncio.to_thread(set_provider_fields, parsed.slug, {"model_protocols": overrides})
    except (KeyError, ValidationError, RuntimeError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug, "model": parsed.model}) from exc
    current_model, current_provider = _current_selection()
    entries = await _entries_off_loop(current_provider)
    provider = next((entry for entry in entries if entry["slug"] == parsed.slug), None)
    if provider is None:
        raise ConfigValidationError(f"unknown provider {parsed.slug!r}")
    return {"provider": provider}


def _everos_follows(slug: str, agent_loop_factory: "AgentLoopFactory | None") -> None:
    """Move the memory service onto a credential this handler just changed.

    Lazily imported: ``console`` is where everything that knows about EverOS
    lives, and importing it at module scope would tie the model handlers to a
    plugin they otherwise never mention.
    """
    from raven.rpc.methods.console import everos_follows_provider

    everos_follows_provider(slug, agent_loop_factory)


def _stored_key(slug: str) -> str:
    """A key the provider's section already holds, or ``""``.

    Read unredacted only to answer whether the section still has a usable key;
    the value is never written back -- the point is to leave the stored field
    alone, not to copy it -- and never leaves this handler.

    Reads the sources ``list_providers.has_key`` counts, in the reader's
    order: a non-empty ``api_key_list`` entry, a named ``api_key_env``, then
    the flat ``api_key``. The two answers are one contract -- ``has_key`` lets
    the picker send an empty key field only where this lookup will find a key
    to keep -- so a Gemini section holding its key on the list must answer
    here too, not just there. A section naming an ``apiKeyEnv`` variable
    answers the variable's *name*: the value is resolved in memory at the
    build, ``credential_status`` (the gate this handler submits to) treats the
    name as the key source without resolving it, and resolving here would
    answer ``""`` for an unset variable exactly where ``has_key`` said
    ``true``. The name is a marker, never a credential, and is written by
    nothing here.

    A section that carries an ``endpoints`` list is answered ``""``: its keys
    live there, neither flat field is the one requests use, and merging a
    stale one would report a gap closed that is still open.

    A config file that will not parse raises ``ConfigValidationError`` rather
    than answering ``""``: "no key stored" would blame the credential for a
    file that cannot be read, and the caller would go on to write a config it
    could not load. ``read_raw_or_raise`` raises ``ConfigReadError`` for
    exactly this, which the save's write path maps to the same error, so one
    corrupt file gets one answer from both paths of this handler.
    """
    try:
        section = get_provider_config(slug, redact_secrets=False)
    except ConfigReadError as exc:
        raise ConfigValidationError(str(exc), data={"slug": slug}) from exc
    except (KeyError, RuntimeError):
        return ""
    if section.get("endpoints"):
        return ""
    key_list = section.get("api_key_list")
    if isinstance(key_list, (list, tuple)):
        for entry in key_list:
            if isinstance(entry, str) and entry:
                return entry
    env_name = section.get("api_key_env")
    if isinstance(env_name, str) and env_name:
        return env_name
    key = section.get("api_key")
    return key if isinstance(key, str) else ""


async def model_save_key(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    parsed = _parse(ModelSaveKeyParams, params)

    # No spec of our own is not a reason to refuse: the picker lists such a
    # provider once it is configured, and the write path below is what decides
    # whether the name is usable. Rejecting here while the other four handlers
    # accepted it is how an orphan section got created.
    spec = find_by_name(parsed.slug)
    label = spec.label if spec else parsed.slug
    if spec and spec.is_oauth:
        raise NotSupportedError(
            f"{label} uses OAuth; run `raven provider login {parsed.slug.replace('_', '-')}`",
            data={"slug": parsed.slug},
        )
    kind = auth_shape(parsed.slug)
    accepts_optional_local_key = _accepts_api_key(parsed.slug, kind)
    if kind == SHAPE_LOCAL and parsed.api_key and not accepts_optional_local_key:
        raise ConfigValidationError(
            f"{label} is a local deployment and takes no api_key; send api_base instead",
            data={"slug": parsed.slug, "field": "api_key"},
        )
    # An address submitted without a key keeps the key the section already
    # holds: the picker's address screen sends what was typed in it, and the
    # user whose only gap is the address -- Azure's, on a key they no longer
    # hold -- could otherwise not close the gap the refusal's hint points at.
    # Read only for a submission that carries an address and no key, so an
    # empty key sent for any other reason is still the refusal below.
    kept_key = ""
    if not parsed.api_key and parsed.api_base and kind != SHAPE_LOCAL:
        kept_key = await asyncio.to_thread(_stored_key, parsed.slug)
    # Whether the submission is complete is `providers.auth`'s answer, the same
    # one every other gate uses -- including which requirement a spec default
    # already covers (custom's shipped address). An address rule of this
    # handler's own is how the picker refused a submission the gate runs.
    submitted = {"api_key": parsed.api_key or kept_key, "api_base": parsed.api_base}
    status = credential_status(parsed.slug, submitted)
    if not status.ok:
        labels = ", ".join(req.label for req in status.missing)
        field = next((f for req in status.missing for f in req.fields), "api_key")
        raise ConfigValidationError(
            f"{label} requires {labels}" if labels else f"{label} is missing credentials",
            data={"slug": parsed.slug, "field": field},
        )

    # Only what was sent is written. The key field is the exception the local
    # shape needs, said explicitly rather than by omission -- leaving the field
    # alone kept whatever was there, so a section that once held a key would go
    # on sending it to a local machine. A kept key is written by nothing here:
    # the submission did not name it, so the stored value stands.
    fields: dict[str, Any] = {}
    if parsed.api_key:
        fields["api_key"] = parsed.api_key
    elif kind == SHAPE_LOCAL and not accepts_optional_local_key:
        fields["api_key"] = ""
    if parsed.api_base:
        fields["api_base"] = parsed.api_base

    try:
        await asyncio.to_thread(set_provider_fields, parsed.slug, fields)
    except ConfigReadError as exc:
        # Same answer as the kept-key read above: one corrupt file must not be
        # a validation error on the address-only path and an internal error on
        # the path that carries a key.
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    except RuntimeError as exc:
        raise NotSupportedError(str(exc), data={"slug": parsed.slug}) from exc
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc

    _everos_follows(parsed.slug, agent_loop_factory)
    _, current_provider = _current_selection()
    return {
        "provider": await _entry_off_loop(parsed.slug, current_provider),
    }


async def model_disconnect(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    parsed = _parse(ModelDisconnectParams, params)
    try:
        await asyncio.to_thread(reset_provider, parsed.slug)
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    except RuntimeError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    _everos_follows(parsed.slug, agent_loop_factory)
    from raven.providers.served_models import forget

    await asyncio.to_thread(forget, parsed.slug)
    return {"disconnected": True}


async def model_reveal_key(params: dict) -> dict:
    """The API key a provider has saved, read back for the reader who asked to see it.

    `model.options` says whether a key is set and stops there, on every poll.
    This reads one provider's key back when the eye beside its key field is
    pressed, and answers with that key alone -- the flat ``api_key`` the field
    edits and `model_save_key` writes, never the rest of the section, an
    endpoint's key or one taken from the environment.

    Only when it is the key requests carry: an ``endpoints`` list or Gemini's
    ``api_key_list`` replaces the flat key outright (`provider_endpoints`), and
    a flat key left behind under one is not a key in use, so that section
    answers null rather than show it beside a provider marked connected.

    It reaches no further than a signed-in page already did: the CLI bridge
    answers `provider get --show-secrets` to the same page. What staying out
    of `model.options` buys is a key that does not ride along on every
    snapshot, log and screenshot of a page nobody asked to unmask.
    """
    parsed = _parse(ModelRevealKeyParams, params)
    try:
        section = await asyncio.to_thread(get_provider_config, parsed.slug, redact_secrets=False)
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    key = section.get("api_key")
    if not isinstance(key, str) or not key:
        return {"api_key": None}
    in_use = [endpoint.api_key for endpoint in provider_endpoints(section)]
    return {"api_key": key if in_use == [key] else None}


def _stored_spelling(slug: str, model: str) -> str:
    """The id to store for a model the user typed. See ``providers.wire``.

    This used to prefix only the three providers whose own client strips the
    prefix back off, while the wizard prefixed nearly all of them -- so the same
    model picked in the two places was written two different ways into the same
    list.
    """
    return stored_model_id(slug, model)


def _stated_overlay(parsed: "ModelAddModelParams") -> dict[str, object]:
    """What the caller said about this model, in the shape config stores.

    Empty when nothing was stated, which is the difference between "add this id"
    and "add this id and here is what it can do" -- the first must not write an
    overlay of empty lists over a description a person put there by hand.
    """
    from raven.providers.registry_data import CAPABILITIES, MODALITIES, clean_tags

    stated: dict[str, object] = {}
    if parsed.label is not None:
        stated["label"] = parsed.label
    if parsed.description is not None:
        stated["description"] = parsed.description
    for field, values, allowed in (
        ("capabilities", parsed.capabilities, CAPABILITIES),
        ("inputModalities", parsed.input_modalities, MODALITIES),
        ("outputModalities", parsed.output_modalities, MODALITIES),
    ):
        if values is None:
            continue
        cleaned = clean_tags(values, allowed)
        if len(cleaned) != len(set(values)):
            unknown = sorted(set(values) - set(cleaned))
            raise ConfigValidationError(f"unknown {field}: {', '.join(unknown)}", data={"field": field})
        if cleaned:
            stated[field] = list(cleaned)
    if parsed.reasoning_efforts is not None:
        from raven.contracts.llm_provider import REASONING_EFFORT_LADDER

        allowed = tuple(reversed(REASONING_EFFORT_LADDER))
        cleaned = clean_tags(parsed.reasoning_efforts, allowed)
        if len(cleaned) != len(set(parsed.reasoning_efforts)):
            unknown = sorted(set(parsed.reasoning_efforts) - set(cleaned))
            raise ConfigValidationError(
                f"unknown reasoning effort: {', '.join(unknown)}",
                data={"field": "reasoning_efforts"},
            )
        stated["reasoningEfforts"] = list(cleaned)
    return stated


#: How long a credential check may take before the form gives up on a verdict.
#: Shorter than a catalogue fetch: the person is holding a button, and a vendor
#: that takes this long to answer has answered "cannot be reached" already.
_CHECK_TIMEOUT_S = 10


async def model_check_key(params: dict) -> dict:
    """What the vendor says about a credential before it is stored.

    The same probe `model_fetch_models` runs with ``verify`` on a saved key,
    run on the key a form holds: the stored section with these fields laid
    over it, so a relay's headers and a stored address still apply. The config
    is read and not written, whatever the answer; what the vendor said it
    serves is remembered (``raven.providers.served_models``), as every ask is,
    because this is the one ask a connect makes -- without it a valid connect
    left the pickers on the bundled catalogue until an add-model sheet was
    opened.

    ``refused`` is the vendor's own refusal (`credential_refused`), and it is
    the only answer the page holds a key back on. Everything else -- a
    catalogue that answers anyone, a vendor that is down, a code nobody mapped
    -- is reported beside the key, which is stored: those are things that can
    be wrong about the check, not about the key.
    """
    from raven.config.update_providers import credential_refused, test_provider

    parsed = _parse(ModelCheckKeyParams, params)
    slug = canonical_provider_name(parsed.slug)
    override: dict[str, Any] = {}
    if parsed.api_key:
        override["api_key"] = parsed.api_key
    if parsed.api_base:
        override["api_base"] = parsed.api_base
    # Off-thread, like the fetch: a round trip to the vendor while the loop
    # may be carrying a token stream.
    probe = await asyncio.to_thread(
        test_provider,
        slug,
        timeout_s=_CHECK_TIMEOUT_S,
        full_catalogue=True,
        check_credential=True,
        section_override=override,
    )
    if probe.get("ok"):
        _, served = _served_rows(slug, probe, include_windows=False)
        await _remember_served(slug, served)
    http_status = probe.get("http_status")
    models_count = probe.get("models_count")
    error = probe.get("error")
    return {
        "ok": bool(probe.get("ok")),
        "status": str(probe.get("status") or "unknown"),
        "http_status": http_status if isinstance(http_status, int) else None,
        "models_count": models_count if isinstance(models_count, int) else None,
        "error": str(error) if error else None,
        "refused": credential_refused(probe),
    }


def _served_rows(
    slug: str, probe: dict[str, Any], *, include_windows: bool = True
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """What ``slug`` can serve, as the picker's rows, from one probe's answer.

    The second half is what the vendor itself said about the ids it listed --
    the kind plus the facts it stated -- which is what ``served_models``
    remembers for the next picker open.

    The vendor's live list unioned with the bundled catalogue (except for a
    gateway that renames what it resells, which answers to its own spelling
    alone), keyed by identity so the two spellings of one model are one row.
    Shared by the catalogue read and the connect's check, which ask the vendor
    the same question.

    ``include_windows=False`` is for the caller that keeps only the second
    half: a window badge is a display fact, and resolving one per offered id
    is work (and a possible local relay round trip) no connect check reads.
    """
    from raven.config.loader import load_config
    from raven.providers.catalog import describe
    from raven.providers.registry import find_by_name
    from raven.providers.registry_data import catalogue_for, kind_of
    from raven.providers.wire import merge_key

    live = [m for m in (probe.get("model_ids") or []) if isinstance(m, str) and m]
    try:
        live_config = load_config()
    except Exception:
        live_config = None
    section = live_config.providers.get(slug) if live_config is not None else None
    overrides = live_config.agents.defaults.model_overrides if live_config is not None else _UNLOADED
    routing = live_config.routing if live_config is not None else _UNLOADED
    declared_protocols = _declared_protocols(slug, section) if section is not None else set()
    configured = {merge_key(slug, m) for m in (getattr(section, "models", None) or [])}
    overlays = _configured_overlays(slug, section=section)

    live_keys = {merge_key(slug, m) for m in live}
    # What the vendor said about each model it lists, in the shape `describe`
    # layers over the catalogue. Missing for a vendor that publishes no such
    # field, in which case the catalogue and its families answer.
    facts = probe.get("model_facts") if isinstance(probe.get("model_facts"), dict) else {}
    # What the endpoint a model was listed at proves about it, which is better
    # evidence than its name: nothing in "voyageai/voyage-code-4" says
    # embedding, and being served from `/embeddings/models` says it outright.
    implied = probe.get("implied_capabilities") or {}
    # A gateway that renames what it resells is the exception to unioning the
    # bundled catalogue in: those rows are the maker's spelling, which such a
    # gateway does not answer to, so offering them is offering ids that fail on
    # first use. It says what it serves or nothing does.
    spec = find_by_name(slug)
    bundled = () if (spec is not None and spec.renames_models) else catalogue_for(slug)
    rows: dict[str, dict[str, Any]] = {}
    served: dict[str, dict[str, Any]] = {}
    for raw in [*live, *bundled]:
        stored = _stored_spelling(slug, raw)
        # Keyed by identity: the vendor's spelling and the registry's are the
        # same model, and listing it twice is how a person adds it twice.
        key = merge_key(slug, stored)
        if key in rows:
            continue
        raw_facts = facts.get(raw)
        if not isinstance(raw_facts, dict):
            raw_facts = {}
        proven = implied.get(raw)
        vendor_caps = tuple(name for name in raw_facts.get("capabilities") or [] if isinstance(name, str))
        if proven and proven not in vendor_caps:
            vendor_caps = (*vendor_caps, proven)
        raw_outputs = tuple(name for name in raw_facts.get("output_modalities") or [] if isinstance(name, str))
        row = describe(
            slug,
            stored,
            overlay=_overlay_for(overlays, slug, stored),
            vendor=_vendor_facts({"capabilities": list(vendor_caps), "output_modalities": list(raw_outputs)}),
        )
        capabilities = row.capabilities
        kind = kind_of(capabilities, row.output_modalities)
        entry: dict[str, Any] = {
            "id": stored,
            "label": row.label,
            "kind": kind,
            "added": key in configured,
            "source": "live" if key in live_keys else "registry",
        }
        if row.description:
            entry["description"] = row.description
        if capabilities:
            entry["capabilities"] = list(capabilities)
        if row.input_modalities:
            entry["input_modalities"] = list(row.input_modalities)
        if row.output_modalities:
            entry["output_modalities"] = list(row.output_modalities)
        if include_windows and declared_protocols is not None:
            if window := _shown_window(
                slug, stored, section, overrides=overrides, routing=routing, protocols=declared_protocols
            ):
                entry["context_window"] = window
        rows[key] = entry
        if key in live_keys:
            served[stored] = {
                "kind": kind,
                "capabilities": sorted(set(vendor_caps)),
                "output_modalities": list(raw_outputs),
            }

    return rows, served


async def _remember_served(slug: str, served: dict[str, dict[str, Any]]) -> None:
    """Record what the vendor just said it serves (``raven.providers.served_models``).

    Every ask writes it -- the catalogue read, the connect's check -- so the
    pickers list the live catalogue right after a connect without asking
    again. Only the rows the vendor listed: the bundled ones are not its word.
    The per-model facts ride along, so a label keeps the vendor's answer over a
    stale catalogue row.
    """
    from raven.providers.served_models import remember

    await asyncio.to_thread(remember, slug, served)


async def model_fetch_models(params: dict) -> dict:
    """What this provider can serve: the bundled catalogue, plus whatever it says.

    Two sources, unioned, because they answer the same question with different
    weaknesses. The registry ships with Raven and needs no credential, so there
    is a list to pick from before a key is entered -- and something to show when
    the vendor cannot be reached, where an empty list would claim it serves
    nothing. The live call is current, and carries the models a registry refresh
    has not caught up with.

    The asking is ``config.update_providers.test_provider``, which is already
    the one place that knows where each vendor's catalogue lives and what opens
    it -- a Codex account's entitlements, a Copilot seat's exchanged token, an
    OAuth resource URL, Anthropic's and Google's own header shapes, and the
    OpenAI-compatible GET everything else answers. A second implementation here
    would be a second set of addresses to keep current.

    Not reaching the vendor is not an error to this method: no key configured is
    the ordinary state of a provider a person is still setting up, and the
    catalogue is exactly what they want to see. ``status`` says what happened so
    a surface can word its note, and every row says which source it came from.

    A read throughout -- nothing is written until a row is added.
    """
    from raven.config.update_providers import credential_refused, test_provider

    parsed = _parse(ModelFetchModelsParams, params)
    slug = canonical_provider_name(parsed.slug)

    # Off-thread: this is a network round trip to somebody else's server, and
    # the gateway's loop is carrying a token stream while it happens. Cheap when
    # there is no credential to send -- the probe refuses before any socket.
    probe = await asyncio.to_thread(
        test_provider, slug, timeout_s=_FETCH_TIMEOUT_S, full_catalogue=True, check_credential=parsed.verify
    )
    asked = bool(probe.get("ok"))
    # Off-thread, like the probe: building the rows reads a window per offered
    # id, and a cache-only tier may still ask the host through the local relay.
    # The row build is the picker's, not the event loop's to carry.
    rows, served = await asyncio.to_thread(_served_rows, slug, probe)
    if asked:
        await _remember_served(slug, served)

    # By name, and stably: the order a vendor lists its catalogue in is not an
    # order anybody reads, and it changes between calls for some of them.
    ordered = sorted(rows.values(), key=lambda r: (r["label"] or r["id"]).lower())
    return {
        "models": ordered,
        "status": "ok" if asked else str(probe.get("status") or "not_asked"),
        "error": None if asked else (str(probe.get("error") or "") or None),
        # The vendor's own refusal, the one verdict a surface may call "rejected";
        # `invalid_key` alone also covers a 403, which is not that.
        "refused": False if asked else credential_refused(probe),
    }


async def model_add_model(params: dict) -> dict:
    parsed = _parse(ModelAddModelParams, params)
    try:
        await asyncio.to_thread(
            add_provider_model,
            parsed.slug,
            _stored_spelling(parsed.slug, parsed.model),
            overlay=_stated_overlay(parsed) or None,
        )
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    _, current_provider = _current_selection()
    return {
        "provider": await _entry_off_loop(parsed.slug, current_provider),
    }


async def model_add_models(params: dict) -> dict:
    parsed = _parse(ModelAddModelsParams, params)
    stored = list(dict.fromkeys(_stored_spelling(parsed.slug, m) for m in parsed.models if m.strip()))
    if not stored:
        raise ConfigValidationError("models must name at least one model", data={"slug": parsed.slug})
    try:
        await asyncio.to_thread(add_provider_models, parsed.slug, stored)
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    _, current_provider = _current_selection()
    return {"provider": await _entry_off_loop(parsed.slug, current_provider)}


_SETTABLE_FIELDS = frozenset({"api_base", "deployment", "api_version", "extra_headers"})


async def model_set_fields(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Patch a provider's non-credential fields; the key stays with save_key.

    ``extra_headers`` arrives as a patch (``{name: value | null}``) and is merged
    into the stored headers here, because the page only ever holds the stored
    values masked and could not send the map back whole.
    """
    parsed = _parse(ModelSetFieldsParams, params)
    fields = dict(parsed.fields)
    unknown = sorted(set(fields) - _SETTABLE_FIELDS)
    if unknown:
        raise ConfigValidationError(f"fields not settable here: {unknown}", data={"slug": parsed.slug})
    if not fields:
        raise ConfigValidationError("fields is empty", data={"slug": parsed.slug})
    if "extra_headers" in fields:
        patch = fields["extra_headers"]
        if not isinstance(patch, dict):
            raise ConfigValidationError("extra_headers must be an object of header names", data={"slug": parsed.slug})
        try:
            current = await asyncio.to_thread(provider_extra_headers, parsed.slug)
        except Exception as exc:
            raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
        for name, value in patch.items():
            if value is None:
                current.pop(str(name), None)
            elif isinstance(value, str) and value:
                current[str(name)] = value
            else:
                raise ConfigValidationError(
                    f"header {name!r} must be a non-empty string or null", data={"slug": parsed.slug}
                )
        fields["extra_headers"] = current
    try:
        previous = await asyncio.to_thread(set_provider_fields, parsed.slug, fields)
    except (KeyError, RuntimeError, ValidationError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    if "extra_headers" in previous:
        previous["extra_headers"] = _redact_headers(previous["extra_headers"])
    if "api_base" in fields:
        # The only field here that travels to EverOS: it is handed a model, an
        # address and a key, so a deployment or an extra header changes nothing
        # a restart would pick up.
        _everos_follows(parsed.slug, agent_loop_factory)
    return {"previous": previous}


async def model_oauth_login(params: dict) -> dict:
    """Start an OAuth provider's device flow for a page; see providers.oauth_login."""
    parsed = _parse(ModelOauthLoginParams, params)
    spec = find_by_name(parsed.slug)
    if spec is None or not spec.is_oauth:
        raise NotSupportedError(f"{parsed.slug} does not sign in with OAuth", data={"slug": parsed.slug})
    from raven.providers import oauth_login

    try:
        return await oauth_login.start(parsed.slug)
    except LookupError as exc:
        raise NotSupportedError(str(exc), data={"slug": parsed.slug}) from exc
    except (RuntimeError, TimeoutError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    except Exception as exc:  # noqa: BLE001 -- the vendor's own failure, named to the page
        raise ConfigValidationError(f"device sign-in could not start: {exc}", data={"slug": parsed.slug}) from exc


async def model_remove_model(params: dict) -> dict:
    parsed = _parse(ModelRemoveModelParams, params)
    try:
        await asyncio.to_thread(remove_provider_model, parsed.slug, parsed.model)
    except KeyError as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    _, current_provider = _current_selection()
    return {
        "provider": await _entry_off_loop(parsed.slug, current_provider),
    }


async def _endpoints_off_loop(slug: str) -> list[dict[str, Any]]:
    """The provider's endpoint list, api_key redacted, off the event loop."""
    try:
        return await asyncio.to_thread(list_provider_endpoints, slug)
    except (KeyError, ValidationError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": slug}) from exc


async def model_endpoints(params: dict) -> dict:
    parsed = _parse(ModelEndpointsParams, params)
    return {"endpoints": await _endpoints_off_loop(parsed.slug)}


async def model_add_endpoint(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    parsed = _parse(ModelAddEndpointParams, params)
    try:
        # extra_headers is deliberately not a parameter: the picker has no screen
        # that could collect one, and a field only `raven provider` can write is
        # not made reachable by declaring it here.
        await asyncio.to_thread(
            add_provider_endpoint,
            parsed.slug,
            label=parsed.label,
            api_key=parsed.api_key,
            api_base=parsed.api_base,
        )
    except (KeyError, ValidationError, RuntimeError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    # Re-read rather than redacting what the write returned, so the one place
    # deciding how a key is masked stays ``list_provider_endpoints``.
    _everos_follows(parsed.slug, agent_loop_factory)
    return {"endpoints": await _endpoints_off_loop(parsed.slug)}


async def model_remove_endpoint(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    parsed = _parse(ModelRemoveEndpointParams, params)
    try:
        await asyncio.to_thread(remove_provider_endpoint, parsed.slug, parsed.label)
    except (KeyError, ValidationError) as exc:
        raise ConfigValidationError(str(exc), data={"slug": parsed.slug}) from exc
    _everos_follows(parsed.slug, agent_loop_factory)
    return {"endpoints": await _endpoints_off_loop(parsed.slug)}


def _session_model(agent_loop_factory: "AgentLoopFactory | None", session_id: str | None) -> str | None:
    """This session's own model, or None when it never switched."""
    if not agent_loop_factory or not session_id:
        return None
    try:
        loop = agent_loop_factory()
    except Exception:
        return None
    # ``session_model`` falls back to the default, so it never answers None --
    # asking it alone would override a forced ``agents.defaults.provider`` for
    # every session, including the ones that never switched.
    has_own = getattr(loop, "has_session_binding", None)
    if not callable(has_own) or not has_own(session_id):
        return None
    reader = getattr(loop, "session_model", None)
    return reader(session_id) if callable(reader) else None


def register_model_methods(dispatcher: "Dispatcher", *, agent_loop_factory: "AgentLoopFactory | None" = None) -> None:
    """Register the ten ``model.*`` handlers on a dispatcher instance."""
    dispatcher.register("model.options", partial(model_options, agent_loop_factory=agent_loop_factory))
    dispatcher.register("model.set_protocol", model_set_protocol)
    dispatcher.register("model.save_key", partial(model_save_key, agent_loop_factory=agent_loop_factory))
    dispatcher.register("model.disconnect", partial(model_disconnect, agent_loop_factory=agent_loop_factory))
    dispatcher.register("model.reveal_key", model_reveal_key)
    dispatcher.register("model.check_key", model_check_key)
    dispatcher.register("model.fetch_models", model_fetch_models)
    dispatcher.register("model.add_model", model_add_model)
    dispatcher.register("model.add_models", model_add_models)
    dispatcher.register("model.set_fields", partial(model_set_fields, agent_loop_factory=agent_loop_factory))
    dispatcher.register("model.oauth_login", model_oauth_login)
    dispatcher.register("model.remove_model", model_remove_model)
    dispatcher.register("model.endpoints", model_endpoints)
    dispatcher.register("model.add_endpoint", partial(model_add_endpoint, agent_loop_factory=agent_loop_factory))
    dispatcher.register("model.remove_endpoint", partial(model_remove_endpoint, agent_loop_factory=agent_loop_factory))


__all__ = [
    "model_options",
    "model_check_key",
    "model_set_protocol",
    "model_save_key",
    "model_disconnect",
    "model_fetch_models",
    "model_add_model",
    "model_remove_model",
    "model_endpoints",
    "model_add_endpoint",
    "model_remove_endpoint",
    "register_model_methods",
    "_build_provider_entry",
]
