"""What a model costs per token and how much context it takes.

Both are facts about a provider's catalogue, so they are decided here and not by
whoever is about to report a number: a provider decision made outside
``raven.providers`` grows a second copy, and the copies answer differently.

Two questions, deliberately answered from different places:

* **rates** price a call after it happened. A wrong figure costs an inaccurate
  total, so the ladder can reach for a community-maintained catalogue.
* **the context window** sizes trimming, so it shapes the next request. Only the
  tables that also route may answer it, and an unknown window is answered with
  ``None`` -- the caller keeps its configured default, which is honest, where a
  window borrowed from another vendor is silently wrong.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import os
import pathlib
import re
import threading
import time
from functools import lru_cache
from typing import Any, Iterator

import httpx
from loguru import logger

from raven.providers import model_catalog_cache
from raven.providers.relay import RelayFaultError, relayed
from raven.providers.relay import active as relay_active

#: One home for the window ladder's documented fallback: an unknown model gets
#: this many tokens of headroom rather than a number invented at the call site.
#:
#: 200000 was 65536, inherited from the legacy per-agent setting the config
#: migration retired (``config/loader.py``). The two ways a guess is wrong are
#: not symmetric -- too small over-trims, which degrades silently, and too large
#: lets a request exceed the real window, which the vendor refuses outright --
#: and 65536 was chosen against the second. Which models actually reach here
#: made the first the one that kept happening: only a model NO catalogue knows
#: is sized by this number, and that is in practice a model newer than the
#: pinned LiteLLM table rather than a small one. A genuinely smaller deployment
#: is sized wrong by any guess and has the knob that outranks every catalogue,
#: ``agents.defaults.contextWindowTokens``; a million-token model cut to a
#: sixteenth had nothing but this line.
DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000

# Fallback for a protocol that requires an output limit for an uncatalogued model.
DEFAULT_MAX_OUTPUT_TOKENS = 64_000

#: Rate pair: (prompt_cost_per_token, completion_cost_per_token) in USD.
#: Keep this table small -- it is a fallback for brand-new models that LiteLLM
#: has not indexed yet. Check LiteLLM first before adding here.
_FALLBACK_RATES: dict[str, tuple[float, float]] = {
    # OpenRouter model pages (snapshot 2026-03)
    "z-ai/glm-4.5-air": (0.13e-6, 0.85e-6),  # $0.13/$0.85 per 1M
}

#: Context windows the vendor documents for a model it serves itself. A gateway
#: catalogue states its own context length for the same model: OpenRouter files
#: MiniMax-M3 and MiniMax-M3.1-Flash at 1,048,576 (1 MiB) where MiniMax's global
#: and CN guides both state 1,000,000 (decimal 1M). A route that sends the
#: request to the vendor is sized by the vendor's figure, not by another
#: operator's. Keyed by the metadata id, case-folded like the catalogue lookup.
_DOCUMENTED_WINDOWS: dict[str, int] = {
    "minimax/minimax-m3": 1_000_000,
    "minimax/minimax-m3.1-flash": 1_000_000,
}

# Live OpenRouter price table, fetched lazily and cached 1h in-process.
_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
_OPENROUTER_CACHE_TTL = 3600
_OPENROUTER_CACHE: dict[str, dict] = {}
_OPENROUTER_CACHE_TIME: float = 0.0

# What a model's own server said its window is, keyed by the address the probe
# dialled and the id it answered for. The server is asked once and its answer is
# a fact about one running instance -- the same model name on two daemons can
# hold two windows -- so a reader may use it only for a request that reaches that
# same address (see ``_endpoint_memo``). A window that sizes a turn reads it when
# the binding's provider names its request's address; a section whose endpoints
# carry different addresses names none, and the id-keyed tiers answer instead.
# The output-ceiling tiers keep the default-address read they had before this
# branch. Only a real figure is kept: a server that is down answers a row of
# nulls, and remembering that would answer the fallback for the life of the
# process, which is the one state a server that comes up later cannot correct.
_ENDPOINT_WINDOWS: dict[tuple[str, str], tuple[int, int | None]] = {}

#: The address LiteLLM's own metadata lookup dials when the caller passes none:
#: its Ollama driver reads ``OLLAMA_API_BASE`` and falls back to this.
_ENDPOINT_DEFAULT_BASE = "http://localhost:11434"


def _endpoint_base(api_base: str | None = None) -> str:
    """The address a lookup is about, spelled the way the probe recorded it.

    ``None`` is the default instance -- the one ``get_model_info`` asks when it
    is handed no address -- not "unknown". Both spellings of one address answer
    as one, by ``providers.endpoints.address_identity``: the trailing slash and
    the ``/api/...`` path suffix are dropped, the way LiteLLM's own
    ``get_server_api_base`` drops them.

    That is the rule of the driver the probe travels, and of a caller deciding
    whether two addresses reach this server over that same driver
    (``providers.endpoints.wire_address_identity``). Only a request that driver
    carries names an address here: another local deployment, a gateway and the
    native clients all answer no address, so one arriving here is one the
    probe's driver confirmed; the lookup cannot answer for a path the probe
    never dialled.
    """
    from raven.providers.endpoints import address_identity

    return address_identity(api_base or os.environ.get("OLLAMA_API_BASE") or _ENDPOINT_DEFAULT_BASE)


def _endpoint_key(name: str) -> str:
    """The id ``name`` is sent under, so every stored spelling answers as one."""
    from raven.providers.wire import wire_model

    try:
        return wire_model(name)
    except Exception:
        return name


def _endpoint_memo(model: str, api_base: str | None = None) -> tuple[int, int | None] | None:
    """What the model's own server reported at ``api_base``, if it was asked.

    A static table row is a fact about the id and answers any route; this memo
    is a fact about the daemon that answered it. Only a caller that names that
    daemon -- or leaves the address unset, which means the default one the probe
    itself dialled -- may read it. A window that sizes a turn names the address
    its request carries (see ``resolve_binding_context_window``); one that
    cannot is answered by the id-keyed tiers instead. The output-ceiling tier
    keeps the unset-address read it had before this branch.
    """
    if not _names_endpoint_vendor(model):
        return None
    base = _endpoint_base(api_base)
    for candidate in _candidates(model):
        found = _ENDPOINT_WINDOWS.get((base, _endpoint_key(candidate)))
        if found is not None:
            return found
    return None


def _remember_endpoint(name: str, *, window: int, ceiling: int | None) -> None:
    """Keep what the server reported, under the address the ask reached and the id.

    The lookup that produces ``window`` passes LiteLLM no address, so the daemon
    it dialled is the default one (``OLLAMA_API_BASE`` or LiteLLM's own
    fallback). That is the address filed here, and a later request may use the
    number only when it can name the same one.

    ``window`` is required rather than optional, and that is the guard: the one
    caller has a window in hand before it calls, so a signature that accepts
    ``None`` would only invite a later caller to store the zeroed row a down
    server answers with -- which reads back as a real figure and pins the
    fallback for the life of the process.
    """
    _ENDPOINT_WINDOWS[(_endpoint_base(None), _endpoint_key(name))] = (
        int(window),
        int(ceiling) if ceiling else None,
    )


# An offline context (a trajectory replay feeding recorded responses, say) must
# not gate on the network or leak that it ran: no rate lookup, no catalog warm,
# no fetch. A ContextVar, not a process global — real turns running
# concurrently in the same process keep warming and pricing normally. Note that
# a ContextVar does not cross into worker threads, so the warm guard must run
# before the background thread is created.
_OFFLINE: contextvars.ContextVar[bool] = contextvars.ContextVar("rates_offline", default=False)


@contextlib.contextmanager
def rates_offline() -> Iterator[None]:
    """Inside: rate/catalog code answers from local data only, never the network."""
    token = _OFFLINE.set(True)
    try:
        yield
    finally:
        _OFFLINE.reset(token)


def rates_offline_active() -> bool:
    """Whether the current context forbids rate/catalog network activity."""
    return _OFFLINE.get()


# Monotonic stamp of the last background warm attempt (0 = never), and how
# long a failed one waits before another is allowed. See
# warm_catalog_in_background.
_WARM_AT: float = 0.0
_WARM_RETRY_SECONDS = 300.0


def _litellm_price_table() -> dict:
    """LiteLLM's static price table, or an empty dict if it cannot be imported."""
    try:
        from raven.providers.litellm_setup import import_litellm

        return getattr(import_litellm(), "model_cost", None) or {}
    except Exception:
        return {}


@relayed()
def _table_entry(model: str) -> dict | None:
    """The table row keyed exactly by this model id, or None.

    Deliberately no prefix-stripping fallback. It looked like a free replacement
    for asking LiteLLM, but the ask does more than key normalization: for an
    "openrouter/<vendor>/<model>" candidate it derives OpenRouter's own numbers,
    which are in no table row -- and stripping to the direct row answered three
    MiniMax models with the direct figure where LiteLLM had reported OpenRouter's.
    The table is read here to skip the ask where the ask cannot be made; it does
    not replace it.

    A local endpoint's id is matched without case, as LiteLLM matches it: a
    cache-only lookup for ``ollama/Llama3`` must read the ``ollama/llama3`` row
    rather than dial a daemon it was told not to ask. Only endpoint vendors get
    this fallback; other providers' ids are filed in the spelling they are sent
    under, and a case difference there is a different id.
    """
    table = _litellm_price_table()
    entry = table.get(model)
    if isinstance(entry, dict):
        return entry
    if not _names_endpoint_vendor(model):
        return None
    lowered = model.lower()
    for key, value in table.items():
        if key.lower() == lowered and isinstance(value, dict):
            return value
    return None


@lru_cache(maxsize=1)
def _drivers_dir() -> pathlib.Path | None:
    """Where the installed LiteLLM keeps its per-provider drivers.

    Located, not imported: the package's directory is all this needs, and a
    process whose model calls go through its host's relay never loads LiteLLM.
    """
    try:
        import importlib.util

        spec = importlib.util.find_spec("litellm")
        locations = list(spec.submodule_search_locations or []) if spec is not None else []
        return pathlib.Path(locations[0]) / "llms" if locations else None
    except Exception:
        return None


@lru_cache(maxsize=4096)
def may_prompt(model: str) -> bool:
    """Would handing this model to LiteLLM start an interactive login?

    Three of its drivers ship a device-flow authenticator, and every entry point
    that resolves a model reaches it -- ``get_model_info``, ``cost_per_token`` and
    ``validate_environment`` alike. With no token file the call prints a device
    code to stdout and blocks. Any segment counts, not just the first: a bare id
    and its ``openrouter/`` alias reach the same driver, so checking only the
    head lets the second candidate hang the lookup anyway.

    Asked of the installed package rather than a snapshot of it -- a driver is one
    that ships ``authenticator.py``. A frozen list would have to be regenerated on
    every LiteLLM bump, and a stale one brings the hang back for the vendor it
    missed; this cannot go stale. The check is a stat, and the callers have already
    paid for the import. Cached per id all the same: the drivers directory is
    fixed for the life of the process, and a catalogue asks this once per model.
    """
    drivers = _drivers_dir()
    if drivers is None:
        return False
    return any((drivers / part / "authenticator.py").exists() for part in model.split("/") if part)


# LiteLLM fetches a huggingface id's config.json for its context window.
# Skip this driver even when SDK lookups are allowed: the routing prefix
# becomes part of the repository name, so the request returns 404.
_NETWORK_METADATA_VENDORS = frozenset({"huggingface"})


def may_fetch(model: str) -> bool:
    """Would handing this model to LiteLLM go to the network for its metadata?

    The sibling of ``may_prompt``, and there for the same reason: a lookup that
    is supposed to read a table instead does something slow, and every entry
    point that resolves a model reaches it. `model.options` resolves a window
    per configured vendor, so a settings page paid six sequential round trips
    -- about 1.5s -- on every call, and the page reloaded it after every write.

    They buy nothing, and this is LiteLLM's bug rather than a bad id on our
    side. `_get_model_info_helper` computes `split_model` -- the bare repo id --
    and then passes the caller's original string to
    `_get_max_position_embeddings`, so
    the address asked for is `huggingface.co/huggingface/<repo>`, which is not
    a repo and answers 404. Measured both ways: with the routing prefix, 404
    and an empty answer after 533ms; without it, `get_llm_provider` raises for
    want of a provider in 1ms. No id from here reaches a working lookup.

    `get_max_tokens` does it correctly one function away -- it reassigns
    `model` from `get_llm_provider` before the same branch -- which is what the
    fix upstream looks like.

    Any segment counts, the way it does in ``may_prompt``: the candidate list
    pairs a bare id with its ``openrouter/`` alias, and both reach the same
    branch.
    """
    return any(part in _NETWORK_METADATA_VENDORS for part in model.split("/") if part)


# Ollama's driver answers a table miss by POSTing `{api_base}/api/show` to the
# daemon serving the model. That is a request, not a read: worth making when the
# caller allows a fetch, and what held `session/new` past its EOF grace when not.
_ENDPOINT_METADATA_VENDORS = frozenset({"ollama", "ollama_chat"})


def _names_endpoint_vendor(model: str) -> bool:
    """Compare endpoint provider segments in the registry's normalized spelling."""
    from raven.providers.registry import normalize_provider_name

    return any(normalize_provider_name(part) in _ENDPOINT_METADATA_VENDORS for part in model.split("/") if part)


def _endpoint_metadata_model(model: str) -> str:
    """Use LiteLLM's provider spelling for an endpoint metadata lookup.

    Keep ``ollama/`` distinct from ``ollama_chat/``: LiteLLM's static table
    files the completion route under ``ollama/``, while ``wire_model`` would
    send both through ``ollama_chat/`` and lose those offline rows.
    """
    from raven.providers.registry import litellm_spelling, normalize_provider_name

    provider, separator, name = model.partition("/")
    if separator and normalize_provider_name(provider) in _ENDPOINT_METADATA_VENDORS:
        return f"{litellm_spelling(provider)}/{name}"
    return model


@relayed()
def _may_query_endpoint(model: str) -> bool:
    """Would ``get_model_info`` ask this model's own server rather than a table?

    Every other driver answers offline: it strips the routing prefix and reads
    the table, which files most direct vendors under the bare name
    (``openai/gpt-4o-mini`` is keyed ``gpt-4o-mini``). That normalization is
    what a cache-only lookup still needs.

    Ollama's driver is asked only when the id routes to Ollama and no name
    LiteLLM derives from it is in the table, compared without case. So
    ``ollama/Llama3`` reads the ``ollama/llama3`` row, and
    ``litellm_proxy/ollama/llama3`` never reaches the driver at all. The name
    resolution and the case-insensitive key lookup are LiteLLM's own. A release
    that does not ship them gets the cautious answer for an id with an Ollama
    segment, and only for one: LiteLLM reads Ollama off the first segment, or
    off an ``api_base`` this module never passes, so an id without one is
    answered here without the check -- which also spares it a provider parse.

    Asked of the id the caller passed, so the ``openrouter/`` alias of a model
    the daemon would be asked about is skipped too: its row, if the table has
    one, is read before the ask.
    """
    if not _names_endpoint_vendor(model):
        return False
    try:
        from litellm.utils import _get_potential_model_names, get_model_cost_key

        names = _get_potential_model_names(model=model, custom_llm_provider=None)
        routed_to_ollama = names["custom_llm_provider"] in _ENDPOINT_METADATA_VENDORS
        # LiteLLM 1.115 dropped _is_potential_model_name_in_model_cost, the
        # wrapper around this lookup; its key resolver is still shipped.
        in_table = any(get_model_cost_key(str(name)) is not None for name in names.values())
        return routed_to_ollama and not in_table
    except Exception:
        return True


def _numeric(entry: dict | None, *fields: str) -> float | None:
    """First numeric value among ``fields``, or None.

    The table ships a self-documenting sample row whose numeric-looking fields
    hold prose, so the type check is load-bearing rather than defensive.
    """
    if not isinstance(entry, dict):
        return None
    for field in fields:
        value = entry.get(field)
        if isinstance(value, (int, float)) and value:
            return float(value)
    return None


def is_plan_billed(model: str) -> bool:
    """Is this model's provider billed by subscription rather than per token?

    Asked wherever a dollar figure is about to be reported, because on a
    subscription there is no per-token figure to report -- not even zero, which
    reads as free.
    """
    from raven.providers.registry import find_by_model

    spec = find_by_model(model)
    return bool(spec and spec.billing == "plan")


def _candidates(model: str) -> list[str]:
    """Every id LiteLLM's table might file this model under. See ``providers.wire``."""
    from raven.providers.wire import metadata_candidates

    return metadata_candidates(model)


@relayed(shape=lambda value: tuple(value) if isinstance(value, list) else value)
def _try_litellm_rates(model: str, input_tokens: int, output_tokens: int) -> tuple[float, float] | None:
    """Ask LiteLLM for per-token rates. Returns (prompt_rate, completion_rate) or None."""
    try:
        from raven.providers.litellm_setup import import_litellm

        litellm = import_litellm()
    except Exception:
        return None

    # litellm.cost_per_token expects *at least* 1 non-zero token to compute.
    # We pass synthetic tokens to recover the per-token rate.
    probe_in = input_tokens if input_tokens else 1
    probe_out = output_tokens if output_tokens else 1

    for candidate in _candidates(model):
        if may_prompt(candidate) or may_fetch(candidate):
            # Skipped, not read from the table: the rows these families have are
            # priced at zero, which this function already treats as unknown, so
            # reading them would add a branch that cannot fire. The caller falls
            # through to the remaining tiers, which is what any model LiteLLM does
            # not price already does.
            continue
        try:
            prompt_cost, completion_cost = litellm.cost_per_token(
                model=candidate, prompt_tokens=probe_in, completion_tokens=probe_out
            )
        except Exception:
            continue
        if prompt_cost is None or completion_cost is None:
            continue
        if prompt_cost == 0 and completion_cost == 0:
            # LiteLLM returns (0, 0) when the model is unknown -- treat as miss.
            continue
        return prompt_cost / probe_in, completion_cost / probe_out

    return None


def _fresh_openrouter_models() -> dict[str, dict]:
    """The gateway's own table, but only while it is still current.

    Deliberately not :func:`_cache_only_openrouter_models`. That one answers with
    a copy of any age, which is right for sizing a window -- a stale window is
    still this model's window, roughly. It is wrong for the price tier that runs
    ahead of LiteLLM: a copy old enough to have expired is not better evidence
    than the router's table, and letting it answer would suppress the refetch
    that the expiry exists to trigger.

    Never fetches, for the same reason the any-age reader does not: this is read
    after every completion, on the event loop.
    """
    global _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME

    if not _OPENROUTER_CACHE:
        disk = model_catalog_cache.load()
        if disk is None:
            return {}
        _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME = disk
    if _OPENROUTER_CACHE and (time.time() - _OPENROUTER_CACHE_TIME) < _OPENROUTER_CACHE_TTL:
        return _OPENROUTER_CACHE
    return {}


def _cache_only_openrouter_models() -> dict[str, dict]:
    """Whatever OpenRouter table is already on hand, without a network call.

    For a caller inside object construction or an asyncio event loop --
    ``AgentLoop.__init__`` and a ``/model`` switch, both of which resolve a
    context window before there is a request to size. Those callers want
    whatever is already on hand: an in-process cache of any age answers, then
    an on-disk cache of any age, then an empty table -- the network is never
    touched, because a synchronous ``httpx.Client`` there would block startup
    or freeze the running event loop for up to 10s. A stale answer only costs
    a stale window; a blocked event loop costs the whole turn.
    """
    global _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME

    if _OPENROUTER_CACHE:
        return _OPENROUTER_CACHE
    disk = model_catalog_cache.load()
    if disk is not None:
        _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME = disk
        return _OPENROUTER_CACHE
    return {}


def _fetch_openrouter_models(*, allow_fetch: bool = True) -> dict[str, dict]:
    """Return OpenRouter's model table, fetched live and cached 1h in-process.

    Each entry is ``{"pricing": ..., "context_length": ...}``, double-keyed by
    the full id and the bare alias. On any network failure, returns the stale
    cache (or an empty dict) -- pricing must never raise into the cost path.

    ``allow_fetch=False`` delegates to ``_cache_only_openrouter_models``; see
    there for what it changes. The per-call usage path is the place that still
    refreshes normally -- it already runs inside an ``await``, and is where a
    stale price or window is supposed to catch up.
    """
    global _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME

    if not allow_fetch or _OFFLINE.get():
        return _cache_only_openrouter_models()

    now = time.time()
    if _OPENROUTER_CACHE and (now - _OPENROUTER_CACHE_TIME) < _OPENROUTER_CACHE_TTL:
        return _OPENROUTER_CACHE

    # Disk tier: warm-start (or pick up a sibling process's fresher fetch)
    # from a fresh on-disk cache without touching the network.
    disk = model_catalog_cache.load()
    if disk is not None and (now - disk[1]) < _OPENROUTER_CACHE_TTL:
        _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME = disk
        return _OPENROUTER_CACHE

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(_OPENROUTER_MODELS_URL)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("rates: OpenRouter models fetch failed ({}), degrading", exc)
        if _OPENROUTER_CACHE:
            return _OPENROUTER_CACHE
        if disk is not None:
            _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME = disk
            return _OPENROUTER_CACHE
        return {}

    cache: dict[str, dict] = {}
    for model in data.get("data", []):
        model_id = model.get("id", "")
        if not model_id:
            continue
        arch = model.get("architecture") or {}
        mods = arch.get("input_modalities")
        entry = {
            "pricing": model.get("pricing") or {},
            "context_length": model.get("context_length"),
            # What the model accepts as input ("text" / "image" / "audio" /
            # "file" / "video"). The catalog is fetched for prices, and it is
            # also the only published answer to "can this model see" that
            # states itself for every model it lists -- see
            # ``capabilities.supports_vision``.
            "input_modalities": list(mods) if isinstance(mods, list) and mods else None,
            # What the endpoint OpenRouter routes to first says it will emit,
            # and the number a request for that model carries (see
            # ``declared_max_output_tokens``). A cache written before this key
            # existed answers None, which reads as "declares nothing" and falls
            # back rather than raising.
            "max_completion_tokens": (model.get("top_provider") or {}).get("max_completion_tokens"),
        }
        cache[model_id] = entry
        if "/" in model_id:
            cache.setdefault(model_id.split("/", 1)[1], entry)

    _OPENROUTER_CACHE = cache
    _OPENROUTER_CACHE_TIME = time.time()
    model_catalog_cache.save(cache)
    return cache


def warm_catalog_in_background() -> None:
    """Start filling the catalog off the request path, without blocking a turn.

    The rates ladder cannot be relied on to do it. It asks LiteLLM's static
    table first and only reaches this catalog when that table *misses*, so for
    every model LiteLLM does carry -- which is every model Raven ships a default
    for -- the catalog is never fetched and a reader like
    :func:`openrouter_input_modalities` has nothing to read, forever.

    Called instead of fetching inline because the fetch is synchronous with a
    10s timeout: on a machine that cannot reach the host, doing it in the turn
    would stall the turn. A cold caller therefore degrades until the fetch lands.

    Retried on a cooldown rather than attempted once. An attempt that fails
    proves nothing about the next one -- the first turn of a session routinely
    runs before a VPN is up or a proxy has authenticated -- and a single latched
    attempt would leave the reader answering from an empty catalog for the whole
    process. A success needs no cooldown: a *fresh* cache is itself the guard --
    fresh, not merely non-empty, because ``_cached_catalog_only`` adopts a disk
    table of any age (leaving its timestamp at zero), and a days-old table must
    not suppress the warm for the life of the process.
    """
    global _WARM_AT

    # Checked before the thread is created: the ContextVar would not cross
    # into the worker, so this is the only point the offline promise can hold.
    if _OFFLINE.get():
        return
    if _OPENROUTER_CACHE and _OPENROUTER_CACHE_TIME and time.time() - _OPENROUTER_CACHE_TIME < _OPENROUTER_CACHE_TTL:
        return
    now = time.monotonic()
    if _WARM_AT and now - _WARM_AT < _WARM_RETRY_SECONDS:
        return
    _WARM_AT = now

    # Resolved here rather than inside the thread. A thread body that looks the
    # name up on entry can lose a race with whoever patched it -- a test seam
    # restored between ``start()`` and the thread's first bytecode would send a
    # real request from inside the suite and write the real cache file.
    fetch = _fetch_openrouter_models

    def _run() -> None:
        try:
            fetch()
        except Exception as exc:  # the fetch degrades internally; a thread must not die loudly
            logger.debug("rates: background catalog warm failed ({})", exc)

    threading.Thread(target=_run, name="raven-model-catalog-warm", daemon=True).start()


def _cached_catalog_only() -> dict[str, dict]:
    """Whatever catalog is already in hand, at any age, without fetching.

    ``_fetch_openrouter_models`` is synchronous with a one-hour TTL, so calling
    it from a request path would hand one turn a stall whenever the hour rolls
    over. Prices are why that TTL is short; a model's input modalities are not,
    so this reader takes a stale table happily and an absent one as "no answer".
    Filling an absent one is :func:`warm_catalog_in_background`'s job.
    """
    global _OPENROUTER_CACHE

    if _OPENROUTER_CACHE:
        return _OPENROUTER_CACHE
    disk = model_catalog_cache.load()
    if disk is None:
        return {}
    # Re-checked after the read, not just before it: ``load()`` touches the
    # filesystem and releases the GIL, so a background warm can land in that
    # window with both a fresher table and a fresh ``_OPENROUTER_CACHE_TIME``.
    # Overwriting it with this stale copy would leave that timestamp vouching
    # for the wrong table. Narrows the race without closing it -- there is no
    # lock, so a warm landing between this read and the assignment still
    # loses -- accepted because the stale table is only ever one fetch TTL
    # from correcting itself.
    if _OPENROUTER_CACHE:
        return _OPENROUTER_CACHE
    # Kept so the next lookup does not re-read and re-parse the file.
    # ``_OPENROUTER_CACHE_TIME`` is deliberately left alone: the fetch reads it
    # to decide freshness, and this table is of unknown age -- good enough for a
    # modality question, not to be mistaken for fresh pricing.
    _OPENROUTER_CACHE = disk[0]
    return _OPENROUTER_CACHE


def openrouter_input_modalities(model: str) -> tuple[str, ...] | None:
    """What the catalog says ``model`` accepts as input, or ``None``.

    ``None`` means the catalog has no entry (or one written before this field
    was kept), never "text only": this source states itself for every model it
    lists, so silence is absence rather than a denial.

    Matched on the full id and then the bare alias, case-folded -- the catalog
    spells every id it publishes in lower case, while a routed id need not
    (``minimax/MiniMax-M2``). Punctuation is *not* normalized away, and that
    restraint is the point: an id that survives only a fuzzier match is an id
    this catalog does not actually list, and the only thing a wrong match can do
    here is deny vision to a model that has it. ``azure/`` and the local
    runtimes take a user-chosen deployment or tag name where every other
    provider takes a model id, so ``azure/gpt4`` and ``ollama/phi4`` would join
    against ``openai/gpt-4`` and ``microsoft/phi-4`` on a punctuation-stripping
    key and lose every picture, silently, on a deployment that may well serve a
    vision model. Losing the fuzzy tier costs nothing measurable: on the live
    catalog every model it additionally matched either already answers "can see"
    (the default when there is no answer at all) or is one of these false
    denials.

    Reads only what is already cached -- see :func:`_cached_catalog_only`.
    """
    key = model.removeprefix("openrouter/").lower()
    table = _cached_catalog_only()
    entry = table.get(key)
    if entry is None and "/" in key:
        entry = table.get(key.split("/", 1)[1])
    if not entry:
        return None
    mods = entry.get("input_modalities")
    return tuple(mods) if isinstance(mods, list) and mods else None


_DIGIT_HYPHEN_DIGIT = re.compile(r"(?<=\d)-(?=\d)")


def _dotted_version_variants(key: str) -> list[str]:
    """Dotted spellings of a hyphenated version number, most likely first.

    Vendors and OpenRouter disagree on the separator: the id Raven routes with
    is Anthropic's ``claude-sonnet-4-5``, while OpenRouter files the same model
    as ``claude-sonnet-4.5``. Exact-key lookup therefore missed the default
    model Raven itself recommends, and every turn reported a cost of None.

    One variant per digit-hyphen-digit boundary (``llama-3-3-70b`` must become
    ``llama-3.3-70b``, not ``llama-3.3.70b``), then the all-boundaries form for
    ids that really do carry two dots. Only ever consulted after the exact key
    misses, so a wrong guess degrades to the same None it replaces.
    """
    spots = [m.start() for m in _DIGIT_HYPHEN_DIGIT.finditer(key)]
    variants = [key[:i] + "." + key[i + 1 :] for i in spots]
    if len(spots) > 1:
        variants.append(_DIGIT_HYPHEN_DIGIT.sub(".", key))
    return variants


def _lookup_openrouter_entry(
    model: str, *, allow_fetch: bool = True, table: dict | None = None, by_vendor: bool = False
) -> dict | None:
    """This model's row in OpenRouter's catalogue, or None.

    For ids that name OpenRouter, plus what ``by_vendor`` admits below. The
    table was once consulted for every id,
    which reads across vendors: a self-hosted ``hosted_vllm/qwen3-32b`` matched
    OpenRouter's ``qwen/qwen3-32b`` and was reported at a price and a context
    window belonging to somebody else's deployment. What made it wrong was asking
    this table about a request that does not go to OpenRouter -- not the bare
    alias, which stays because within OpenRouter's own namespace a bare id names
    the same model the full one does.

    ``by_vendor`` admits an id served by the vendor itself -- ``anthropic/
    claude-opus-4.8`` reaching Anthropic directly, which this table files under
    exactly that key. It is what the bare alias is not: the vendor half is
    matched rather than dropped, so ``hosted_vllm/qwen3-32b`` finds nothing
    (the row is ``qwen/qwen3-32b``) and the incident above cannot come back
    through it. Only the window asks for it, because a window is a fact about
    the model: a price is a fact about whose account serves it, and OpenRouter's
    is not the vendor's. What it still cannot tell apart is a local deployment
    named after the model it was quantized from -- pin that one's window with
    ``agents.defaults.contextWindowTokens``, which outranks every catalogue.

    Such an id reads whatever table is on hand and never fetches one, whatever
    ``allow_fetch`` says: a request routed to the vendor must not be the thing
    that waits out a 10s call to a gateway it is not using, and unlike an
    ``openrouter/`` id it has no expired-price tier to trigger. Filling the
    table is somebody else's errand -- ``warm_catalog_in_background``, which the
    picker asks for on every read.

    ``allow_fetch=False`` reaches ``_cache_only_openrouter_models`` directly
    rather than ``_fetch_openrouter_models(allow_fetch=False)`` -- the latter is
    the name a test double stands in for with the fetch's old zero-argument
    signature, and that double does not declare ``allow_fetch``.
    """
    own = model.startswith("openrouter/")
    if not own and not (by_vendor and "/" in model):
        return None
    # Case-folded, like the modalities reader above and for its reason: the
    # catalogue spells every id it publishes in lower case, while a routed id
    # need not. Raven's own shortlist stores ``minimax/MiniMax-M3``, which is
    # the row keyed ``minimax/minimax-m3`` -- an exact match on the string as
    # typed missed it and left a built-in route on the fallback window.
    keys = [model.removeprefix("openrouter/").lower()]
    if by_vendor and not own:
        # A regional or subscription route names the vendor its own way, while
        # the catalogue files the model under the vendor's own spelling, as
        # LiteLLM does. ``minimax-cn-api/MiniMax-M3.1-Flash`` missed the row
        # keyed ``minimax/minimax-m3.1-flash`` and the CN route stayed on the
        # fallback window while the global one resolved.
        from raven.providers.registry import metadata_model_id

        if filed_as := metadata_model_id(model):
            keys.append(filed_as.lower())
    if table is None:
        table = _fetch_openrouter_models() if allow_fetch and own else _cache_only_openrouter_models()
    for key in keys:
        for candidate in (key, *_dotted_version_variants(key)):
            entry = table.get(candidate)
            if entry is None and own and "/" in candidate:
                entry = table.get(candidate.split("/", 1)[1])
            if entry is not None:
                return entry
    return None


def _try_openrouter_rates(model: str, *, table: dict | None = None) -> tuple[float, float] | None:
    """Look up live OpenRouter per-token rates. Returns rates or None.

    ``table`` supplies an already-resolved catalogue, which is what the ladder's
    first tier passes: rate resolution runs after every completion, on the event loop, and
    must not be the thing that blocks a turn on an HTTP round-trip. Omitted, this
    fetches as before.
    """
    entry = _lookup_openrouter_entry(model, table=table)
    if not entry:
        return None
    pricing = entry.get("pricing") or {}
    try:
        return float(pricing["prompt"]), float(pricing["completion"])
    except (KeyError, TypeError, ValueError):
        return None


def _try_snapshot_rates(model: str) -> tuple[float, float] | None:
    """The vendor's own published price, from the bundled models.dev snapshot.

    Reaches vendors LiteLLM has not indexed without reading another vendor's
    row: the snapshot is keyed by provider, so a direct ``zai/glm-5.2`` is
    answered by Z.ai's figure rather than by whatever OpenRouter charges for a
    model with a similar name. Costs are published per million tokens.
    """
    from raven.providers.catalog import model_cost

    cost = model_cost(model)
    if not cost:
        return None
    prompt = _numeric(cost, "input")
    completion = _numeric(cost, "output")
    if prompt is None or completion is None:
        return None
    return prompt / 1e6, completion / 1e6


def token_rates(model: str, input_tokens: int = 0, output_tokens: int = 0) -> tuple[float, float] | None:
    """This model's (prompt, completion) cost per token in USD, or None.

    Ladder, most authoritative first:

    0. OpenRouter's own catalogue while it is still current, and only for ids
       that name OpenRouter. Ahead of LiteLLM because the two questions come
       apart here: LiteLLM routes the request, but OpenRouter is the party
       *billing* it, and who sends is not who charges. Measured, they disagree --
       LiteLLM files ``openrouter/z-ai/glm-4.6`` at 0.40/1.75 per million where
       OpenRouter's own current table says 0.50/2.00, so the ladder under-reported
       a real bill by a fifth. Fresh-only and never fetching: an expired copy is
       not better evidence than the router's table, and answering from one would
       suppress the refetch the expiry exists to trigger -- while a blocking fetch
       here would be paid by the turn;
    1. LiteLLM's own table -- it also routes the request, so its answer and the
       call agree by construction;
    2. OpenRouter's live catalogue, fetching if needed, and still only for ids
       that name OpenRouter. Ahead of the snapshot for the tier-0 reason, behind
       LiteLLM because reaching the network is worse than a slightly stale row;
    3. the bundled models.dev snapshot, keyed by provider, which reaches vendors
       LiteLLM has not indexed without reading another vendor's row;
    4. the manual table above, for a model too new for all three.

    Tier 1 carries a deliberate exception to "only an id naming OpenRouter reads
    OpenRouter": ``wire.metadata_candidates`` offers LiteLLM the ``openrouter/``
    alias of a direct id as a *second* candidate, after the vendor's own row.
    That is safe where tiers 2 and 3 are not, because LiteLLM is the thing doing
    the sending -- it is answering about a request it would make, not reading a
    stranger's catalogue. The direct row is asked first for the same reason:
    asked alias-first, one model reported half its window at half its price.

    A bare id -- no prefix -- reaches tier 1 and tier 4 only. Tiers 2 and 3 are
    both keyed by vendor, and matching a bare name across either is what priced a
    self-hosted deployment at a hosted model's rate. A bare id left by an older
    version is priced as unknown until its model is picked again, which stores it
    qualified.

    Token counts are passed through because a vendor may price by size, so the
    rate for a 200k-token prompt is not always the rate for a short one.
    """
    if _OFFLINE.get():
        # An offline context has no use for a cost figure, and both the
        # LiteLLM tier and the OpenRouter tiers can reach the network.
        return None
    return (
        _try_openrouter_rates(model, table=_fresh_openrouter_models())
        or _try_litellm_rates(model, input_tokens, output_tokens)
        or _try_openrouter_rates(model)
        or _try_snapshot_rates(model)
        or _FALLBACK_RATES.get(model.removeprefix("openrouter/"))
    )


def _trustworthy_ceiling(entry: dict | None) -> int | None:
    """A row's output ceiling, unless the row is filing a window as one.

    A row claiming it can emit its whole window is not stating an output
    ceiling, whatever the size of the number: an output ceiling is room *inside*
    the window, so a row where the two are equal has filed one field twice.
    1036 of the 2708 rows in the pinned LiteLLM do it, at every scale --
    ``openrouter/anthropic/claude-sonnet-4.5`` reports 1000000 for both where
    Anthropic's real ceiling is 64000, and 535 more do it below 64000, down to
    123 rows shaped ``4096/4096``. Two rows go further and claim 32000 on an
    8192-token window.

    Rejecting the row is not the same as guessing in its place: the next tier
    down is OpenRouter's own routing catalogue, which answers 64000 for that
    same claude model -- the real number. Measured over its 435 rows, none
    files a window as a ceiling, which is why that tier reads this guard and
    passes it.

    Deliberately not "reject only the rows at or above our fallback", which is
    what this did while the fallback was also the bound on every call. That
    made the constant's own value decide which rows were believed, so moving it
    silently moved the census -- and it had to let the ``4096/4096`` shapes
    through to keep them from being raised. Neither is needed now: the caller
    bounds every ceiling by the window it has to fit inside, which is what
    holds those rows to their real size (see ``resolve_max_output_tokens``).
    """
    ceiling = _numeric(entry, "max_output_tokens", "max_tokens")
    if not ceiling:
        return None
    window = _numeric(entry, "max_input_tokens")
    if window and ceiling >= window:
        return None
    return int(ceiling)


def _litellm_ready() -> bool:
    """Whether a cache-only read may proceed locally or ask a relay.

    A litellm entry in ``sys.modules`` is not enough. The pass that silences
    the import, registers Raven's rows and drops the tokenizer copies still
    holds ``litellm_setup._INITIALISING`` after the module body returns, so a
    caller that treats the bare module as ready can wait on that lock -- and
    no event-loop caller may. ``litellm_initialised`` reports the module that
    pass stores once its work is done, and a later ``import_litellm`` answers
    with that stored module before taking the lock.
    """
    if relay_active():
        # Legacy reads may ask the host without importing in this process.
        # Binding resolution asks the host to finish its pass in the worker.
        return True
    from raven.providers.litellm_setup import litellm_initialised

    return litellm_initialised()


def ensure_litellm_ready() -> None:
    """Block until LiteLLM is imported and Raven's initialisation pass is done.

    This is the blocking half of the two-step readiness check: callers on an
    event loop must run it in a worker thread. Raven defaults LiteLLM to the
    bundled model table and honors an explicit environment override.
    """
    from raven.providers.litellm_setup import import_litellm

    import_litellm()


@relayed()
def _try_litellm_max_output(model: str, *, allow_import: bool = True, allow_fetch: bool = True) -> int | None:
    """The model's own output ceiling, from the same metadata as the window.

    ``max_tokens`` is a legitimate fallback here in a way it is not on the
    input side: in LiteLLM's table it *is* the output ceiling, and the two
    agree wherever both are present.

    Both tiers are filtered through ``_trustworthy_ceiling``: the rows that get
    this wrong answer the table and ``get_model_info`` alike, so guarding one
    would hand back exactly what the other just rejected.

    ``allow_fetch=False`` skips ``get_model_info`` for a model LiteLLM would
    answer by asking the model's own server (see ``_may_query_endpoint``).
    """
    if not allow_import and not _litellm_ready():
        return None
    try:
        from raven.providers.litellm_setup import import_litellm

        litellm = import_litellm()
    except Exception:
        return None

    model = _endpoint_metadata_model(model)
    for candidate in _candidates(model):
        ceiling = _trustworthy_ceiling(_table_entry(candidate))
        if ceiling:
            return ceiling
        # After the table, like the window lookup: a shipped row outranks what a
        # previous ask answered.
        if not allow_fetch and (memo := _endpoint_memo(model)) is not None:
            return memo[1]
        if may_prompt(candidate) or may_fetch(candidate) or (not allow_fetch and _may_query_endpoint(model)):
            continue
        try:
            info = litellm.get_model_info(candidate)
        except Exception:
            continue
        ceiling = _trustworthy_ceiling(info)
        if ceiling:
            return ceiling
    return None


def _try_openrouter_max_output(model: str, *, allow_fetch: bool = True) -> int | None:
    """The output ceiling the serving endpoint publishes, or None.

    OpenRouter states it per model as ``top_provider.max_completion_tokens``,
    in the same catalogue row this module already fetches and caches for
    prices, which is why no second fetch and no second cache appear here. The
    per-endpoint listing (``/models/{id}/endpoints``) states it per provider
    too and is deliberately not read: it is one request per model, and the
    figure it adds over this one is which of several providers would answer --
    a distinction that cannot raise our ceiling and so cannot change the
    request.

    ``top_provider`` is the endpoint OpenRouter routes to first, not the best
    of the 26 a popular model has, which is what makes one row enough. Checked
    against the per-endpoint listing for the models this repo ships: it reports
    131072 for ``z-ai/glm-5.3-flash``, matching all three providers the deck
    agent fences itself to (Z.AI, DeepInfra, Novita) exactly, where the maximum
    across every endpoint would have been 1179648 and the minimum 128000.

    Filtered through ``_trustworthy_ceiling`` like the LiteLLM tier, on a row
    shaped the way that guard reads. Measured over the 435 rows OpenRouter
    lists: 429 declare a ceiling, none of them files its window as one, and 137
    declare less than 64000 -- those 137 are the models this tier exists for.
    """
    entry = _lookup_openrouter_entry(model, allow_fetch=allow_fetch)
    if not entry:
        return None
    return _trustworthy_ceiling(
        {
            "max_output_tokens": entry.get("max_completion_tokens"),
            "max_input_tokens": entry.get("context_length"),
        }
    )


def declared_max_output_tokens(model: str | None, *, allow_fetch: bool = True) -> int | None:
    """What this model itself says it will emit, or None when nothing says.

    LiteLLM's table first -- it also routes the request, so its answer and the
    call agree by construction -- then OpenRouter's catalogue, and only for an
    id that names OpenRouter (the rule the whole module keeps: reading another
    vendor's row is what priced a self-hosted deployment at a hosted model's
    rate).

    Separate from :func:`resolve_max_output_tokens` because the two questions
    differ: this one may answer "nothing declares", where the resolver must
    hand back a number a request can carry.
    """
    if not model:
        return None
    return _try_litellm_max_output(
        model, allow_import=allow_fetch, allow_fetch=allow_fetch
    ) or _try_openrouter_max_output(model, allow_fetch=allow_fetch)


def resolve_max_output_tokens(
    model: str | None, *, fallback_window: int | None = None, allow_fetch: bool = True
) -> int:
    """Supply a limit for APIs that require one, using the model's declaration."""
    declared = declared_max_output_tokens(model, allow_fetch=allow_fetch)
    if declared is not None:
        return declared
    window = fallback_window or (resolve_context_window(model, allow_fetch=allow_fetch) if model else None)
    if window:
        return max(1, min(DEFAULT_MAX_OUTPUT_TOKENS, window // 2))
    return DEFAULT_MAX_OUTPUT_TOKENS


@relayed()
def _try_litellm_context_window(
    model: str,
    *,
    allow_import: bool = True,
    allow_fetch: bool = True,
    allow_endpoint_memo: bool = True,
    endpoint_api_base: str | None = None,
) -> int | None:
    """LiteLLM's model metadata, covering most mapped providers.

    Falls back to ``max_tokens`` (the output ceiling) for the handful of rows
    that carry no ``max_input_tokens``. Not because the two mean the same
    thing, but because a model's window is never smaller than what it is
    allowed to emit, so the output ceiling is a safe lower bound -- and a lower
    bound only over-trims, where this module's documented default (200000) would
    over-estimate an 8k model by a factor of twenty-five.

    ``allow_import=False`` answers only from a LiteLLM whose Raven
    initialisation pass has finished (see ``_litellm_ready``): importing it
    costs ~2-7s, and a caller passing this -- a sync window read on the event
    loop -- wants the cheap tiers only, not to wait out the import it is trying
    to defer. Once the pass is finished the check is free and the lookup
    proceeds exactly as with ``allow_import=True``.

    ``allow_fetch=False`` skips ``get_model_info`` for a model LiteLLM would
    answer by asking the model's own server (see ``_may_query_endpoint``).

    ``allow_endpoint_memo`` says whether what a daemon reported earlier may
    answer, and ``endpoint_api_base`` says which daemon that is: the memo holds
    a fact about one address, so a read may use it only when it names the
    address its request carries. ``None`` means the default instance the probe
    dialled, which is what the ceiling tier and a display read ask for. A read
    that sizes a turn passes the address its provider named, and a read that
    cannot name one passes ``allow_endpoint_memo=False`` -- another daemon's
    figure is not this request's window.
    """
    if not allow_import and not _litellm_ready():
        return None
    try:
        from raven.providers.litellm_setup import import_litellm

        litellm = import_litellm()
    except Exception:
        return None

    model = _endpoint_metadata_model(model)
    for candidate in _candidates(model):
        # The table before the ask: it holds every model the interactive-login
        # drivers are asked about in practice, and reading it cannot prompt.
        window = _numeric(_table_entry(candidate), "max_input_tokens", "max_tokens")
        if window:
            return int(window)
        # The table before the memo too, and for the same reason: a row LiteLLM
        # ships is this module's first source for this id, and the memo holds
        # what a previous ask answered -- which is authoritative for the daemon
        # but ranks below a table the caller could have read offline.
        if not allow_fetch and allow_endpoint_memo:
            if (memo := _endpoint_memo(model, endpoint_api_base)) is not None:
                return memo[0]
        if may_prompt(candidate) or may_fetch(candidate) or (not allow_fetch and _may_query_endpoint(model)):
            continue
        try:
            info = litellm.get_model_info(candidate)
        except Exception:
            continue
        window = _numeric(info, "max_input_tokens", "max_tokens")
        if window:
            if _may_query_endpoint(model):
                _remember_endpoint(candidate, window=window, ceiling=_trustworthy_ceiling(info))
            return int(window)
    return None


def _documented_window(model: str) -> int | None:
    """The vendor's own window for a model it serves directly, or None.

    Only a route that reaches the vendor reads this: an ``openrouter/`` id
    names a gateway, and the gateway's row is that gateway's own context
    length, not the vendor's.
    """
    key = model.lower()
    if key in _DOCUMENTED_WINDOWS:
        return _DOCUMENTED_WINDOWS[key]
    if key.startswith("openrouter/"):
        return None
    from raven.providers.registry import metadata_model_id

    filed_as = metadata_model_id(model)
    return _DOCUMENTED_WINDOWS.get(filed_as.lower()) if filed_as else None


def documented_context_window(model: str | None, *, wire_model: str | None = None) -> int | None:
    """The vendor's documented window for a direct route, or None.

    Reads only this module's static table (and the registry's metadata id), so
    a caller may ask before LiteLLM is imported without waiting for it. A
    gateway id answers None here even when this table names the model: the
    gateway's own context length is a different answer and comes from its row.

    ``wire_model`` is the id the request is actually sent under, when the caller
    knows it (see ``LLMProvider.wire_model_id``). The stored id is not the
    route: an explicit OpenRouter provider serving ``minimax/MiniMax-M3.1-Flash``
    sends under ``openrouter/minimax/MiniMax-M3.1-Flash``, whose window is the
    gateway's row rather than the vendor's documented figure. A direct route
    whose borrowed driver rewrites the prefix (``minimax-global`` reaches the
    vendor as a bare id) still answers from the stored id's metadata mapping.
    """
    if not model:
        return None
    try:
        if wire_model and wire_model != model:
            routed = _documented_window(wire_model)
            if routed:
                return routed
            if _routes_through_gateway(wire_model):
                return None
        return _documented_window(model)
    except Exception:
        return None


def _reaches_gateway(spec: Any) -> bool:
    """Whether ``spec`` is a gateway that re-files the id, rather than a local section.

    ``registry.find_gateway`` answers with the spec of every section a request
    reaches by ``api_base`` rather than by the vendor's own key, and that is two
    different things: a gateway (``is_gateway``) re-files the model id under its
    own row, while a local deployment (``is_local``) serves the model itself and
    keeps the stored id (see ``_metadata_model``). Only the first hides the
    vendor's row behind another's, so only the first makes the stored name a
    guess about the route. Read through the spec's own flag -- the same test
    ``_routes_through_gateway`` and the picker already apply -- because "the
    section has a spec" is true for both kinds.
    """
    return bool(spec is not None and getattr(spec, "is_gateway", False))


def _routes_through_gateway(model: str) -> bool:
    """Whether this wire id's prefix names a gateway rather than its vendor.

    Read from the route the provider reported, not rebuilt from the stored id:
    the prefix that goes on the wire is the one that decides whose row answers.
    """
    from raven.providers.registry import find_gateway, split_model_id

    prefix, _ = split_model_id(model)
    if not prefix:
        return False
    return _reaches_gateway(find_gateway(provider_name=prefix))


def resolve_context_window(
    model: str,
    *,
    allow_fetch: bool = True,
    allow_endpoint_memo: bool = True,
) -> int | None:
    """Return a model's real context window in tokens, or None.

    The vendor's documented figure for its own route first, then LiteLLM's
    static metadata, then OpenRouter's catalogue -- for ids that
    name OpenRouter, and for vendor-qualified ids reaching the vendor directly
    (``by_vendor``). LiteLLM's table ships pinned with the dependency, so it
    knows nothing about a model released after that pin: every model this repo's
    own registry describes as million-token was running on the fallback above
    while the catalogue carrying its real window sat unread on disk, because the
    id was ``deepseek/deepseek-v4-pro`` rather than ``openrouter/...``. The
    snapshot is deliberately not a source: a window sizes trimming, so a
    community-maintained file that goes stale or wrong would shape the next
    request rather than cost a label. Unknown models return None so the caller
    keeps its configured default.

    ``allow_fetch=False`` means "answer from what is already on hand": it
    passes through to the OpenRouter tier (see ``_fetch_openrouter_models``)
    and keeps the LiteLLM tier to lookups that read: no fresh import, and no
    metadata request to the model's own server, runs on this caller's behalf
    (see ``_try_litellm_context_window``).

    ``allow_endpoint_memo=False`` keeps a cache-only read from answering with
    what a daemon reported earlier; see ``_try_litellm_context_window``. The
    display path that offers a number a settings surface may write as a fixed
    window passes it, because such a row cannot name the instance the request
    reaches. A turn that sizes a request resolves through
    ``resolve_binding_context_window`` instead, which names the address when its
    provider can state one.
    """
    documented = _documented_window(model)
    if documented:
        return documented
    return _window_tiers(
        model,
        allow_fetch=allow_fetch,
        allow_endpoint_memo=allow_endpoint_memo,
    )


def gateway_context_window(model: str, gateway: Any) -> int | None:
    """The window for a request that reaches ``gateway`` with ``model``.

    The gateway's own row, filed under the id it routes with; a local section
    keeps the stored id (see ``_metadata_model``). The vendor's documented tier
    is not read: it answers only for a request that reaches the vendor itself.
    Reads what is on hand, like every window lookup a display path makes.

    A gateway spec names the section, not the address of any one daemon behind
    it, so a probe's memo is not read here: this is a display answer about a
    route, and another instance's figure is not this route's window.
    """
    return _window_tiers(_metadata_model(model, gateway), allow_fetch=False, allow_endpoint_memo=False)


def _window_tiers(
    model: str,
    *,
    allow_fetch: bool,
    allow_endpoint_memo: bool = True,
    endpoint_api_base: str | None = None,
) -> int | None:
    """LiteLLM's table, then the catalogue -- no vendor documented figure.

    The documented table answers only for a route that reaches the vendor
    itself. A gateway's stored row and a route whose provider is not built yet
    both ask here: neither may read the vendor's documented figure for the
    stored name. The endpoint memo is read only for the address a caller names
    (see ``allow_endpoint_memo`` and ``endpoint_api_base``).
    """
    window = _try_litellm_context_window(
        model,
        allow_import=allow_fetch,
        allow_fetch=allow_fetch,
        allow_endpoint_memo=allow_endpoint_memo,
        endpoint_api_base=endpoint_api_base,
    )
    if window:
        return window
    return _catalogue_context_window(model, allow_fetch=allow_fetch)


def _catalogue_context_window(model: str, *, allow_fetch: bool) -> int | None:
    entry = _lookup_openrouter_entry(model, allow_fetch=allow_fetch, by_vendor=True)
    if entry:
        try:
            length = int(entry.get("context_length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length:
            return length
    return None


def _request_window_route(provider: Any, model: str) -> "tuple[tuple[str, Any] | None, str | None]":
    """The route and the address one request for ``model`` takes, read once.

    Both facts have to describe the same request: a router asked twice could
    answer with two adapters when its live config moved in between, so the
    provider's own single answer (``LLMProvider.window_route``) is preferred --
    a per-call router picks one adapter and reads both from it. A provider
    without that answer composes the two reads it already gives.

    ``None`` for the route means the provider cannot name one before its build
    (see ``LLMProvider.wire_route``); the stored id is then a placeholder and
    the address beside it is not a fact either, so the answer resolved here must
    not be retained. ``None`` for the address means the provider names no single
    address for this request, and a daemon's reported window is not used for it.
    """
    ask = getattr(provider, "window_route", None)
    if callable(ask):
        route, base = ask(model)
    else:
        wire = getattr(provider, "wire_route", None)
        route = wire(model) if callable(wire) else (model, None)
        base = getattr(provider, "api_base", None)
    return route, (base if isinstance(base, str) and base.strip() else None)


def _metadata_model(model: str, gateway: Any) -> str:
    """The id a window lookup is filed under, given the gateway in the way.

    The id a request carries and the id its window is filed under are two
    questions. A native transport strips the section's own prefix before
    posting the body (``minimax/...``), while the gateway that carries it files
    its row under the prefix it routes with (``openrouter/minimax/...``).
    ``providers.wire`` is the one rule for that spelling, so the metadata id is
    rebuilt through it rather than by prefixing here.

    A local section is not a gateway that re-files anything: it serves the
    model itself. For an endpoint vendor that matters beyond spelling -- LiteLLM
    files Ollama's completion route under ``ollama/`` while ``wire_model`` sends
    it through ``ollama_chat/``, and this module keeps the two keys apart on
    purpose (see ``_endpoint_metadata_model``) -- so the stored id answers the
    lookup and the request spelling stays where it belongs.
    """
    if getattr(gateway, "is_local", False) and _names_endpoint_vendor(model):
        return model
    from raven.providers.wire import wire_model

    return wire_model(model, gateway=gateway)


def _route_key(metadata_model: str, gateway: Any, endpoint_base: str | None = None) -> "tuple[str, ...]":
    """What a retained window belongs to: the row asked, the gateway that filed it,
    and -- when the provider named one -- the address the request carries.

    The first two are facts about the section and serve every endpoint of it. A
    window a daemon reported is a fact about one address, so an address the
    section names is part of the identity too: moving the section to another
    daemon makes the retained number stop matching, and the next read resolves
    again instead of sizing one instance's request with another's figure. The
    address is hashed rather than kept, so the key distinguishes instances
    without retaining connection details.
    """
    key: tuple[str, ...] = (metadata_model, (getattr(gateway, "name", "") or ""))
    if endpoint_base:
        key += (hashlib.sha256(endpoint_base.encode("utf-8")).hexdigest(),)
    return key


def resolve_binding_context_window(
    model: str,
    provider: Any = None,
    *,
    remembered: "tuple[tuple[str, ...], int] | None" = None,
) -> "tuple[int | None, bool, tuple[str, ...] | None]":
    """Read the window, whether it can be retained, and the route it belongs to.

    ``provider`` is the binding's provider, asked for the id, the gateway its
    request goes out under, and -- when it can say -- the address that request
    carries, all in one read (``LLMProvider.window_route``). An explicit section
    can route a direct-looking model through a gateway, and the two file
    different numbers for the same stored name. The wait and every disk read
    stay here.

    ``remembered`` is the binding's retained answer, as ``(route key, window)``.
    When the provider still names that key, the answer is returned as is: one
    route keeps its window without asking the catalogue again, while a route
    that moved (a rebuilt adapter under a hot-edited section, an endpoint whose
    gateway or address changed) no longer matches and is resolved afresh. The
    key is ``None`` for a route not known before the build, so such an answer is
    never remembered.

    What a daemon reported is read only for a request this read can tie to that
    daemon: the provider names the address it will carry
    (``LLMProvider.window_route``), matching the address the probe dialled, and
    it names one only for a wire the Ollama driver carries
    (``providers.endpoints.wire_address_identity``). That is the
    fixed-single-endpoint case -- one local Ollama section, one address, one
    daemon -- and it is where the figure the probe learned is worth more than
    the id-keyed default. The stored id does not decide this: a gateway or
    another local deployment rewrites the wire id's prefix, so a section that
    serves an ``ollama/<model>`` id through ``hosted_vllm`` is not that
    daemon's request, and a native Responses or Messages client is its own
    driver. The entry a LiteLLM request applies can decide it too: when the
    longest matching ``model_overrides`` entry is not a proven request-body
    parameter, the provider names no route at all, because the request could
    ask another model, address or driver (``LLMProvider.window_route`` and
    ``LLMProvider.window_api_base``). No daemon memo is read, and nothing
    resolved from the stored id is retained. A section whose endpoints carry
    different addresses names no address, a gateway re-files the id under
    another vendor, a route built for another driver names none, and a route
    not known before the build has no id whose daemon this could be; all of
    those keep the id-keyed tiers -- the static table and the catalogue --
    which are the same for every endpoint of the model. The address is not read
    from the request path: the provider answers it statically, without
    building, refreshing or asking anything, so this worker still leaves the
    adapters it does not own alone. A request path that adopts a gateway edit
    after this read can therefore still be sized by the previous route's row
    for one turn; the next turn resolves against the adopted one.

    A relay is a host this process does not own, and the memo a host holds is
    keyed by its own daemons: the client cannot confirm that its section's
    address is the one the host's probe dialled, so a relay never reads it here
    and keeps the id-keyed answer.

    The catalog key is not the request body id. A native transport posts the id
    with the section's own prefix stripped, while a direct route's cold
    declaration reports the stored id and a gateway files its row under the
    gateway spelling. ``metadata`` therefore keeps the stored id for a direct
    route, so both states name the same row; the body id is still what
    ``wire_route`` reported and is not used as a catalog key.

    A route that is not known before the build resolves from the stored id for
    this operation only: it is not the vendor's confirmed figure, so the answer
    is not retained. The same is true of an override that may replace the
    request's id, address or driver, of a relay fault (the host refused this
    one call) and of a local initialisation that fails or has not finished --
    all still read the offline rows instead of dropping the window already on
    hand, and the next operation asks again.
    """
    route, request_base = _request_window_route(provider, model)
    settled = route is not None
    if settled:
        routed, gateway = route
        metadata = _metadata_model(model, gateway) if gateway is not None else model
    else:
        routed = metadata = model
        gateway = None
    endpoint_base = request_base if settled else None
    identity = _endpoint_base(endpoint_base) if endpoint_base is not None else None
    key = _route_key(metadata, gateway, identity) if settled else None

    if remembered is not None and key is not None and remembered[0] == key:
        return int(remembered[1]), True, key

    if settled and not _reaches_gateway(gateway):
        documented = documented_context_window(model, wire_model=routed)
        if documented:
            return documented, True, key

    if relay_active():
        try:
            window = _try_litellm_context_window(
                metadata,
                allow_import=True,
                allow_fetch=False,
                allow_endpoint_memo=False,
            )
        except RelayFaultError:
            # A fault reply is the host refusing the question, not a provider
            # answer. The offline row still answers this operation.
            window = None
        if window:
            return window, settled, key
        # The existing relay reply uses None for both a lookup miss and an
        # import failure. Keep any catalogue fallback eligible for a retry.
        return _catalogue_context_window(metadata, allow_fetch=False), False, key

    ready = _litellm_ready()
    if not ready:
        try:
            ensure_litellm_ready()
        except Exception:
            # A failed import must not cost the offline answer this operation
            # can still use.
            pass
        ready = _litellm_ready()
    # A direct route's documented tier is already settled above. What follows
    # is the table, then the daemon the provider named (if any), then the
    # catalogue -- asked under the stored id, the id the cold declaration
    # reports, because the catalogue and the table file a vendor-qualified id
    # while ``routed`` may be the prefix-stripped body id a native transport
    # posts. A gateway's id is not the vendor's, and an unsettled route has
    # none: neither may read the documented table for the stored name, which
    # this ladder leaves out.
    window = _window_tiers(
        metadata,
        allow_fetch=False,
        allow_endpoint_memo=endpoint_base is not None,
        endpoint_api_base=endpoint_base,
    )
    return window, bool(window) and ready and settled, key


_DEFAULT_WINDOW_WARNED: set[str] = set()
"""Models already warned about falling back to the default window."""


def effective_context_window(model: str, configured: int | None, *, allow_fetch: bool = True) -> int:
    """The context window to size trimming with -- the decision ladder's front door.

    Explicit configuration wins outright: a user or caller who pinned a number
    meant it as an override, not a hint. Absent that, the model's real window
    from ``resolve_context_window`` answers; absent *that* too (an unmapped
    model, or every source down), this module's documented default does --
    never ``None``, since the caller is about to size a request with the
    result.

    ``resolve_context_window`` already folds every LiteLLM and network failure
    into ``None`` rather than raising (see its tiers), so there is no
    exception left here to catch.

    ``allow_fetch=False`` passes straight through to ``resolve_context_window``;
    see ``_fetch_openrouter_models`` for what it changes.
    """
    if configured:
        return configured
    window = resolve_context_window(model, allow_fetch=allow_fetch)
    if window:
        return window
    # Said once per model, and only when the catalogues were actually asked
    # (``allow_fetch=False`` callers take the cheap tiers and would report a
    # miss the next call may fill). The default is a guess that is wrong in
    # both directions -- 2026-09-11 the 65536 it then was gave a 1,048,576-token
    # model one sixteenth of its window and the history was trimmed until every
    # request carried an orphan tool result -- so a guess is not taken silently.
    if allow_fetch and model and model not in _DEFAULT_WINDOW_WARNED:
        _DEFAULT_WINDOW_WARNED.add(model)
        logger.warning(
            "No catalogue knows the context window of {}; history is sized against the {:,}-token default. "
            "Pin the real window with agents.defaults.contextWindowTokens.",
            model,
            DEFAULT_CONTEXT_WINDOW_TOKENS,
        )
    return DEFAULT_CONTEXT_WINDOW_TOKENS


def reset_openrouter_cache() -> None:
    """Clear the in-process OpenRouter catalog cache.

    The tests' reset: pair it with the ``model_catalog_cache._CACHE_PATH`` seam
    to exercise the disk tiers without touching the real ~/.raven/cache/.
    """
    global _OPENROUTER_CACHE, _OPENROUTER_CACHE_TIME, _WARM_AT, _ENDPOINT_WINDOWS
    _OPENROUTER_CACHE = {}
    _OPENROUTER_CACHE_TIME = 0.0
    # Reset too, or a warm attempt from an earlier test leaves this one on a
    # cooldown it never asked for.
    _WARM_AT = 0.0
    # And the windows a stand-in server reported: those are this process's
    # answer for a model the next test may point somewhere else entirely.
    _ENDPOINT_WINDOWS = {}


def tool_route_limits(stored: str, wire: str) -> tuple[int, int] | None:
    """Prefer provider-specific limits. Only an unlisted route may inherit a wire model's limits."""
    limits = tool_model_limits(stored)
    if limits is not None or stored == wire or any(_table_entry(name) is not None for name in _candidates(stored)):
        return limits
    return tool_model_limits(wire)


def tool_model_limits(model: str) -> tuple[int, int] | None:
    """Offline runtime limits for a model explicitly supporting function tools."""
    from raven.providers.litellm_setup import import_litellm

    try:
        import_litellm()
    except Exception:
        return None
    if not any(
        (_table_entry(candidate) or {}).get("supports_function_calling") is True for candidate in _candidates(model)
    ):
        return None
    context = resolve_context_window(model, allow_fetch=False)
    output = declared_max_output_tokens(model, allow_fetch=False)
    if not context or not output:
        return None
    return context, min(output, max(1, context // 2))
