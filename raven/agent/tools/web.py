"""Web tools: web_search and web_fetch, each behind a selectable vendor.

One tool per capability, several backends behind each. What differs per vendor
is the request it expects and the payload it answers with; everything the model
sees -- the rendered result list, the fetch envelope -- is one code path, so
each provider is normalised to the Serper (search) or Jina (fetch) shape before
anything reads it. The Serper and Jina branches are byte-identical to what
these tools always sent; do not tidy them into the others.
"""

import asyncio
import base64
import binascii
import json
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from loguru import logger
from lxml import etree, html

from raven.config.schema import WEB_VENDOR_ENV_VARS
from raven.contracts.tool import Tool
from raven.security.network import guarded_fetch, validate_url_target_async


@dataclass(frozen=True)
class SearchProviderSpec:
    """One ``web_search`` backend: its name, its bare env var, its sign-up page.

    ``needs_key`` decides whether ``web_search`` is withheld while no key
    resolves: Keenable searches unauthenticated at a lower rate limit, so it is
    offered without one; the others refuse without a key.
    """

    vendor: str
    label: str
    env_var: str
    signup: str
    needs_key: bool = True

    @property
    def config_path(self) -> str:
        return f"tools.web.providers.{self.vendor}.apiKey"


@dataclass(frozen=True)
class FetchProviderSpec:
    """One ``web_fetch`` backend.

    ``needs_key`` decides whether the backend can be offered at all: Jina and
    Keenable read pages unauthenticated at a lower rate limit, the others refuse
    without a key. ``extractor`` is what the fetch envelope reports as having
    served the page; the backends are not interchangeable, so it is a
    measurement, not a label.
    """

    vendor: str
    label: str
    env_var: str
    signup: str
    extractor: str
    needs_key: bool

    @property
    def config_path(self) -> str:
        return f"tools.web.providers.{self.vendor}.apiKey"


DEFAULT_SEARCH_PROVIDER = "serper"
DEFAULT_FETCH_PROVIDER = "jina"
# DeepSeek's Search API accepts 1-128 Unicode characters in ``query``; longer
# answers HTTP 400, which the status-only error path cannot explain back.
DEEPSEEK_SEARCH_QUERY_MAX_CHARS = 128
# Image-search input limits from the same API reference.
DEEPSEEK_IMAGE_URL_MAX_CHARS = 8192
DEEPSEEK_IMAGE_MAX_BYTES = 32 * 1024 * 1024
DIRECT_FETCH_MAX_BYTES = 2 * 1024 * 1024
DIRECT_FETCH_TIMEOUT_S = 10.0
# Sofya gives a URL up to 50 seconds before it answers with a per-URL timeout
# row, so the client waits longer than that to receive the row, not cancel it.
SOFYA_FETCH_TIMEOUT_S = 60.0
# SearchApi's answer to a Google search with no hits: HTTP 200 with this ``error``.
SEARCHAPI_NO_RESULTS = "Google didn't return any results."

SEARCH_PROVIDERS: dict[str, SearchProviderSpec] = {
    "serper": SearchProviderSpec("serper", "Serper", WEB_VENDOR_ENV_VARS["serper"], "https://serper.dev"),
    "anysearch": SearchProviderSpec(
        "anysearch", "AnySearch", WEB_VENDOR_ENV_VARS["anysearch"], "https://anysearch.com"
    ),
    "serpapi": SearchProviderSpec("serpapi", "SerpApi", WEB_VENDOR_ENV_VARS["serpapi"], "https://serpapi.com"),
    "tavily": SearchProviderSpec("tavily", "Tavily", WEB_VENDOR_ENV_VARS["tavily"], "https://tavily.com"),
    "exa": SearchProviderSpec("exa", "Exa", WEB_VENDOR_ENV_VARS["exa"], "https://exa.ai"),
    "brave": SearchProviderSpec("brave", "Brave Search", WEB_VENDOR_ENV_VARS["brave"], "https://brave.com/search/api"),
    "firecrawl": SearchProviderSpec(
        "firecrawl", "Firecrawl", WEB_VENDOR_ENV_VARS["firecrawl"], "https://firecrawl.dev"
    ),
    "serply": SearchProviderSpec("serply", "Serply", WEB_VENDOR_ENV_VARS["serply"], "https://serply.io"),
    "keenable": SearchProviderSpec(
        "keenable", "Keenable", WEB_VENDOR_ENV_VARS["keenable"], "https://keenable.ai", needs_key=False
    ),
    "deepseek": SearchProviderSpec(
        "deepseek", "DeepSeek", WEB_VENDOR_ENV_VARS["deepseek"], "https://platform.deepseek.com/api_keys"
    ),
    "sofya": SearchProviderSpec("sofya", "Sofya", WEB_VENDOR_ENV_VARS["sofya"], "https://sofya.co/dashboard"),
    "searchapi": SearchProviderSpec(
        "searchapi", "SearchApi", WEB_VENDOR_ENV_VARS["searchapi"], "https://www.searchapi.io"
    ),
}

FETCH_PROVIDERS: dict[str, FetchProviderSpec] = {
    "jina": FetchProviderSpec(
        "jina", "Jina Reader", WEB_VENDOR_ENV_VARS["jina"], "https://jina.ai/reader", "jina-reader", False
    ),
    "anysearch": FetchProviderSpec(
        "anysearch", "AnySearch", WEB_VENDOR_ENV_VARS["anysearch"], "https://anysearch.com", "anysearch-extract", True
    ),
    "tavily": FetchProviderSpec(
        "tavily", "Tavily", WEB_VENDOR_ENV_VARS["tavily"], "https://tavily.com", "tavily-extract", True
    ),
    "exa": FetchProviderSpec("exa", "Exa", WEB_VENDOR_ENV_VARS["exa"], "https://exa.ai", "exa-contents", True),
    "firecrawl": FetchProviderSpec(
        "firecrawl", "Firecrawl", WEB_VENDOR_ENV_VARS["firecrawl"], "https://firecrawl.dev", "firecrawl-scrape", True
    ),
    "keenable": FetchProviderSpec(
        "keenable", "Keenable", WEB_VENDOR_ENV_VARS["keenable"], "https://keenable.ai", "keenable-fetch", False
    ),
    "deepseek": FetchProviderSpec(
        "deepseek",
        "DeepSeek",
        WEB_VENDOR_ENV_VARS["deepseek"],
        "https://platform.deepseek.com/api_keys",
        "deepseek-fetch",
        True,
    ),
    "sofya": FetchProviderSpec(
        "sofya", "Sofya", WEB_VENDOR_ENV_VARS["sofya"], "https://sofya.co/dashboard", "sofya-fetch", True
    ),
}


def resolve_vendor_key(
    vendor: str, keys: dict[str, str] | None, serper_key: str | None, jina_key: str | None
) -> str | None:
    """One web vendor's key from values a host has already resolved.

    The order is ``WebToolsConfig.vendor_key``'s, expressed over plain values
    for the hosts that thread the named table and the two pre-vendor scalars
    separately rather than carrying the config object. Named vendors rather
    than the default constants: each scalar is one vendor's own pre-vendor
    leaf, so it must not follow a change of default to another vendor.
    """
    if key := (keys or {}).get(vendor):
        return key
    if vendor == "serper":
        return serper_key
    if vendor == "jina":
        return jina_key
    return None


# The statuses that are the vendor's verdict on the key or the account rather
# than on the page or the query: a rejected key, an account out of credit, a
# key that may not make this request. Every call after one of these meets the
# same answer until the key or the account changes, so the tool stops asking
# instead of failing the same way per call. A search vendor's API is the
# endpoint, so all three speak of the account (Serper answers a rejected key
# with 403). A reader's 403 can be about the URL instead: Jina answers an
# anonymous request for a domain it has blocked with 403, and Firecrawl
# answers 403 for a site its policy does not scrape, so a reader pauses on
# 401 and 402 only.
SEARCH_REFUSAL_STATUSES = frozenset({401, 402, 403})
FETCH_REFUSAL_STATUSES = frozenset({401, 402})
_REFUSAL_MEANING = {
    401: "the key was rejected",
    402: "the account is out of credit (payment required)",
    403: "the key is not allowed to make this request",
}
# How long a refusal keeps the tool from asking again. A topped-up account or a
# rotated key takes effect on the vendor's side within minutes, and the tool
# must not stay dead for the process's life once the user has fixed it. A key
# that changes (the tools read theirs live) lifts the pause at once.
VENDOR_REFUSAL_PAUSE_S = 600.0


class _VendorRefusal:
    """What a vendor last said about the key, so later calls stop asking.

    Held per tool rather than per session: the key is shared by every session
    of the process, so a refusal one session met is the answer every other
    session would get. ``note`` records a refusal status and says whether it
    was one; a status from a request that carried no key never is, since there
    was no key to refuse (Jina reads pages unauthenticated, and its 403 for a
    domain it blocks names the domain, not a key). ``active`` is the status a
    call with ``key`` would meet again, or ``None`` once the key changed or the
    pause ran out, at which point one real request goes through and re-arms
    the pause if it is refused again. Both are handed the vendor and the key
    the call resolved once at its start, which are what its request carried:
    the vendor is read live too (``tools.web.<kind>.provider``), so a refusal
    is one vendor's verdict on one key and says nothing about another vendor
    that happens to be given the same key; and read again at ``note`` time, a
    key replaced during the request's flight would be paused before it had
    ever been sent.
    """

    def __init__(self, statuses: frozenset[int]) -> None:
        self.statuses = statuses
        self.status: int | None = None
        self.vendor: str | None = None
        self.key: str | None = None
        self.at: float = 0.0

    def note(self, status: int, vendor: str, key: str) -> bool:
        if status not in self.statuses or not key:
            return False
        self.status, self.vendor, self.key, self.at = status, vendor, key, time.monotonic()
        return True

    def active(self, vendor: str, key: str) -> int | None:
        if self.status is None:
            return None
        if (vendor, key) != (self.vendor, self.key) or time.monotonic() - self.at >= VENDOR_REFUSAL_PAUSE_S:
            self.status = None
            return None
        return self.status


def refusal_text(
    spec: "SearchProviderSpec | FetchProviderSpec", status: int, *, kind: str, sent: bool
) -> tuple[str, str]:
    """The ``error`` and ``detail`` a refused key produces, for the model and the user.

    ``error`` is the same string for the refusing call and for every paused
    call after it, so the loop's failure streak counts them as one cause and
    its stop-repeating nudge fires. ``detail`` carries what changed with
    ``sent`` -- whether this call reached the vendor -- and what the user has
    to do, since a model cannot fix a key or a bill on its own.
    """
    meaning = _REFUSAL_MEANING[status]
    error = f"{spec.label} refused the key (HTTP {status})"
    outcome = (
        f"{meaning}; no further request will be sent to {spec.label} until the key changes or "
        f"{VENDOR_REFUSAL_PAUSE_S / 60:g} minutes pass"
        if sent
        else f"{meaning} on the last request, so this call was not sent"
    )
    detail = (
        f"{outcome}. Tell the user: {spec.label} needs attention -- set a working key at "
        f"{spec.config_path} or select another vendor under tools.web.{kind}.provider (both are read from the "
        f"config file without a restart), or restart with {spec.env_var} set; sign-up at {spec.signup}. "
        "Do not retry this tool until they have."
    )
    return error, detail


class _ProviderPageError(RuntimeError):
    """A fetch backend answered, but not with a page."""


def _check_provider(provider: "str | Callable[[], str]", known: dict, tool: str) -> None:
    """Refuse an unknown vendor at construction, when it is a fixed one.

    A live reader is checked per read instead (see ``_resolve_provider``): the
    file can name anything, and a turn is not the place to raise over it.
    """
    if not callable(provider) and provider not in known:
        raise ValueError(f"unknown {tool} provider {provider!r}; one of {sorted(known)}")


def _resolve_provider(source: "Callable[[], str] | None", fallback: str, known: dict) -> str:
    """The vendor for this call: what the reader answers, else the built-with one.

    An unknown name is not an error here. The file is read while a turn runs,
    and a typo in it must not take the tool down mid-call -- the vendor the
    tool was registered with answers instead, which is what it answered before
    the reader existed.
    """
    if source is None:
        return fallback
    try:
        named = source()
    except Exception:  # noqa: BLE001 - an unreadable file keeps the tool working
        return fallback
    return named if named in known else fallback


class WebSearchTool(Tool):
    """Search the web through the selected vendor."""

    name = "web_search"
    description = "Search the web. Returns titles, URLs, and snippets."
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query"},
            "count": {"type": "integer", "description": "Results (1-10)", "minimum": 1, "maximum": 10},
        },
        "required": ["query"],
    }

    def __init__(
        self,
        api_key: "str | Callable[[], str] | None" = None,
        max_results: int = 5,
        proxy: str | None = None,
        provider: "str | Callable[[], str]" = DEFAULT_SEARCH_PROVIDER,
    ):
        _check_provider(provider, SEARCH_PROVIDERS, "web_search")
        # A callable is the live form (a reader over the config file), so a key
        # added there serves the next call; a plain string stays a snapshot.
        self._api_key_source: "Callable[[], str] | None" = api_key if callable(api_key) else None
        self._init_api_key: str | None = None if callable(api_key) else api_key
        self._refusal = _VendorRefusal(SEARCH_REFUSAL_STATUSES)
        self.max_results = max_results
        self.proxy = proxy
        # The vendor is live for the same reason the key is, and they have to
        # move together: ``api_key`` resolves against ``spec``, so a vendor
        # frozen here would send the new vendor's key to the old endpoint.
        self._provider_source: "Callable[[], str] | None" = provider if callable(provider) else None
        self._init_provider: str = DEFAULT_SEARCH_PROVIDER if callable(provider) else provider

    @property
    def provider(self) -> str:
        return _resolve_provider(self._provider_source, self._init_provider, SEARCH_PROVIDERS)

    @property
    def spec(self) -> SearchProviderSpec:
        return SEARCH_PROVIDERS[self.provider]

    @property
    def api_key(self) -> str:
        """Resolve API key at call time so env/config changes are picked up."""
        configured = self._api_key_source() if self._api_key_source is not None else self._init_api_key
        return configured or os.environ.get(self.spec.env_var, "")

    def _resolve(self) -> tuple[str, str]:
        """The (vendor, key) pair one call runs on, each source read once.

        Read again on the way -- for the request, for the envelope, for the
        refusal it records -- a call could pair a key with a vendor its request
        never reached, or pause a key it never sent.
        """
        vendor = self.provider
        configured = self._api_key_source() if self._api_key_source is not None else self._init_api_key
        return vendor, configured or os.environ.get(SEARCH_PROVIDERS[vendor].env_var, "")

    @property
    def ready(self) -> bool:
        """Whether a call can run: a key resolves, or the selected vendor needs none."""
        vendor, key = self._resolve()
        return bool(key) or not SEARCH_PROVIDERS[vendor].needs_key

    @classmethod
    def is_configured(cls, config_key: str | None, provider: str = DEFAULT_SEARCH_PROVIDER) -> bool:
        """Whether a search key resolves, from the config value or the
        environment, or the vendor needs none.

        Asked of the tool rather than of the config because those are two
        sources and only the tool consults both: a deployment that exports the
        vendor's env var and configures nothing is configured, and a caller
        reading the config slot alone would say otherwise.
        """
        return cls(api_key=config_key or None, provider=provider).ready

    @classmethod
    def has_key(cls, config_key: str | None, provider: str = DEFAULT_SEARCH_PROVIDER) -> bool:
        """Whether a search key actually resolves, from the config value or the
        environment.

        A different question from :meth:`is_configured` for a vendor that needs
        no key: Keenable is configured without one, and a report asking whether
        a credential exists must not read that readiness as a key.
        """
        return bool(cls(api_key=config_key or None, provider=provider).api_key)

    async def execute(self, query: str, count: int | None = None, **kwargs: Any) -> str:
        # Resolved once per call: the vendor and key this request carries are
        # what a refusal is recorded against, so a key replaced while the
        # request is in flight is tried by the next call rather than paused
        # unsent, and a vendor switched under the tool starts afresh.
        vendor, key = self._resolve()
        spec = SEARCH_PROVIDERS[vendor]
        if not key and spec.needs_key:
            # Reachable only if the key goes away after registration, since the
            # loops withhold this tool when there is none. Name the file actually
            # in force: hard-coding ~/.raven/config.json sent anyone running with
            # --config to edit a file the process never reads.
            from raven.config.loader import get_config_path

            return (
                f"Error: {spec.label} API key not configured. Set it in {get_config_path()} "
                f"under {spec.config_path} (or export {spec.env_var}), "
                "then restart the gateway."
            )

        if (refused := self._refusal.active(vendor, key)) is not None:
            error, detail = refusal_text(spec, refused, kind="search", sent=False)
            return f"Error: {error}. {detail}"
        if vendor == "deepseek" and len(query) > DEEPSEEK_SEARCH_QUERY_MAX_CHARS:
            # The vendor's own limit, checked before the request: its 400 reads as
            # a bare status through this tool's error path, so the model would
            # otherwise never learn to shorten the query.
            return (
                f"Error: DeepSeek accepts at most {DEEPSEEK_SEARCH_QUERY_MAX_CHARS} characters in a search "
                f"query; this one is {len(query)}. Shorten it and call web_search again."
            )
        try:
            n = min(max(count or self.max_results, 1), 10)
            logger.debug("WebSearch[{}]: {}", vendor, "proxy enabled" if self.proxy else "direct connection")
            async with httpx.AsyncClient(proxy=self.proxy) as client:
                r = await self._provider_request(client, query, n, vendor, key)
                r.raise_for_status()

            data = self._normalise_response(r.json(), vendor)
            results = data.get("organic", [])[:n]
            if not results:
                return f"No results for: {query}"

            lines = [f"Results for: {query}\n"]
            if answer := data.get("answerBox"):
                snippet = answer.get("answer") or answer.get("snippet")
                if snippet:
                    lines.append(f"Answer: {snippet}\n")
            if knowledge := data.get("knowledgeGraph"):
                title = knowledge.get("title")
                description = knowledge.get("description")
                if title or description:
                    lines.append(f"Knowledge: {title or ''}")
                    if description:
                        lines.append(f"   {description}")
            for i, item in enumerate(results, 1):
                lines.append(f"{i}. {item.get('title', '')}\n   {item.get('link', '')}")
                if desc := item.get("snippet"):
                    lines.append(f"   {desc}")
            return "\n".join(lines)
        except httpx.HTTPStatusError as e:
            # Status and vendor only, never the exception text: httpx puts the
            # full request URL in it, and SerpApi carries its key as a query
            # parameter, so the default message would hand the credential to
            # the model and the log.
            status = e.response.status_code
            logger.error("WebSearch error: {} answered HTTP {}", spec.label, status)
            if self._refusal.note(status, vendor, key):
                error, detail = refusal_text(spec, status, kind="search", sent=True)
                return f"Error: {error}. {detail}"
            return f"Error: {spec.label} answered HTTP {status}"
        except httpx.ProxyError as e:
            logger.error("WebSearch proxy error: {}", e)
            return f"Proxy error: {e}"
        except Exception as e:
            logger.error("WebSearch error: {}", e)
            return f"Error: {e}"

    async def probe(self, query: str = "raven ai agent") -> tuple[bool, str]:
        """One real search, to learn whether the key is live.

        Returns ``(ok, detail)``. No search vendor offers a free metadata
        endpoint the way chat providers offer ``/v1/models``, so this spends
        one query -- the smallest one the request shape allows. The detail
        carries the vendor and the status only, never exception text, for the
        reason ``execute`` gives: SerpApi puts the key in the request URL.
        """
        try:
            client = httpx.AsyncClient(proxy=self.proxy)
        except Exception as e:
            # httpx names the proxy URL in the message, and a proxy URL can
            # carry its own credentials, so only the class goes out.
            return False, f"the configured web proxy is not usable ({type(e).__name__})"
        vendor, key = self._resolve()
        spec = SEARCH_PROVIDERS[vendor]
        try:
            async with client:
                r = await self._provider_request(client, query, 1, vendor, key)
                r.raise_for_status()
            hits = len(self._normalise_response(r.json(), vendor).get("organic", []))
        except httpx.HTTPStatusError as e:
            return False, f"{spec.label} answered HTTP {e.response.status_code}"
        except httpx.HTTPError as e:
            return False, f"{spec.label} could not be reached ({type(e).__name__})"
        except ValueError as e:
            return False, f"{spec.label} answered without results: {e}"
        return True, f"{hits} result(s)"

    async def _provider_request(
        self, client: httpx.AsyncClient, query: str, n: int, vendor: str, key: str
    ) -> httpx.Response:
        """One search request, built the way ``vendor`` expects, carrying ``key``."""
        if vendor == "serper":
            return await client.post(
                "https://google.serper.dev/search",
                json={"q": query, "num": n},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-API-KEY": key,
                },
                timeout=10.0,
            )
        if vendor == "serpapi":
            return await client.get(
                "https://serpapi.com/search",
                params={"engine": "google", "q": query, "num": n, "api_key": key},
                headers={"Accept": "application/json"},
                timeout=10.0,
            )
        if vendor == "tavily":
            return await client.post(
                "https://api.tavily.com/search",
                json={"query": query, "max_results": n},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                timeout=10.0,
            )
        if vendor == "exa":
            # Highlights, not ``text``: text is the whole page and the render
            # path shows whatever lands in the snippet slot. ``maxCharacters``
            # is the bound that holds on the live endpoint.
            return await client.post(
                "https://api.exa.ai/search",
                json={"query": query, "numResults": n, "contents": {"highlights": {"maxCharacters": 300}}},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "x-api-key": key,
                },
                timeout=10.0,
            )
        if vendor == "brave":
            return await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": n},
                headers={"Accept": "application/json", "X-Subscription-Token": key},
                timeout=10.0,
            )
        if vendor == "firecrawl":
            return await client.post(
                "https://api.firecrawl.dev/v2/search",
                json={"query": query, "limit": n},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                timeout=10.0,
            )
        if vendor == "serply":
            return await client.get(
                "https://api.serply.io/v1/search",
                params={"q": query, "num": n},
                headers={"Accept": "application/json", "X-Api-Key": key},
                timeout=10.0,
            )
        if vendor == "keenable":
            # The public path answers without a key at a lower rate limit and
            # wants the app named; a key moves the same request to the keyed path.
            headers = {"Accept": "application/json", "Content-Type": "application/json", "X-Keenable-Title": "Raven"}
            if key:
                headers["x-api-key"] = key
            return await client.post(
                "https://api.keenable.ai/v1/search" if key else "https://api.keenable.ai/v1/search/public",
                json={"query": query, "max_results": n},
                headers=headers,
                timeout=10.0,
            )
        if vendor == "deepseek":
            return await client.post(
                "https://api.deepseek.com/v1/tools/search",
                json={"query": query, "count": n},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                timeout=10.0,
            )
        if vendor == "searchapi":
            # No ``num``: Google answers up to ten rows a page whatever it says and
            # may answer fewer when it is sent, so the count is cut on this side.
            return await client.get(
                "https://www.searchapi.io/api/v1/search",
                params={"engine": "google", "q": query},
                headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
                timeout=10.0,
            )
        if vendor == "sofya":
            return await client.post(
                "https://sofya.co/v1/search",
                json={"query": query, "max_results": n, "search_depth": "snippets"},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                timeout=10.0,
            )
        return await client.post(
            "https://api.anysearch.com/v1/search",
            json={"query": query, "max_results": n},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
            timeout=10.0,
        )

    def _normalise_response(self, data: Any, vendor: str) -> dict[str, Any]:
        """``vendor``'s payload in the Serper shape the render path reads.

        Only the keys the renderer reads are produced: ``organic`` rows with
        ``title`` / ``link`` / ``snippet``, plus ``answerBox`` and
        ``knowledgeGraph`` where the vendor has them.
        """
        if not isinstance(data, dict):
            return {}
        if vendor == "serper":
            return data
        if vendor == "serpapi":
            out: dict[str, Any] = {"organic": list(data.get("organic_results") or [])}
            if box := data.get("answer_box"):
                out["answerBox"] = box
            if kg := data.get("knowledge_graph"):
                out["knowledgeGraph"] = kg
            return out
        if vendor == "tavily":
            out = {"organic": _rows(data.get("results"), url="url", snippet="content")}
            if answer := data.get("answer"):
                out["answerBox"] = {"answer": answer}
            return out
        if vendor == "exa":
            organic = []
            for item in data.get("results") or []:
                if not isinstance(item, dict):
                    continue
                highlights = [h for h in (item.get("highlights") or []) if isinstance(h, str) and h]
                organic.append(
                    {
                        "title": str(item.get("title") or ""),
                        "link": str(item.get("url") or ""),
                        "snippet": " ".join(" ".join(h.split()) for h in highlights),
                    }
                )
            return {"organic": organic}
        if vendor == "brave":
            web = data.get("web") if isinstance(data.get("web"), dict) else {}
            return {"organic": _rows(web.get("results"), url="url", snippet="description")}
        if vendor == "firecrawl":
            # A refusal inside a 200 must read as an error, not as a dry search.
            if data.get("success") is False:
                raise ValueError(f"Firecrawl: {data.get('error') or 'search failed'}")
            return {"organic": _rows((data.get("data") or {}).get("web"), url="url", snippet="description")}
        if vendor == "serply":
            # Google SERP rows under ``results``; the snippet is ``description``.
            return {"organic": _rows(data.get("results"), url="link", snippet="description")}
        if vendor == "keenable":
            # ``snippet`` is the page's own text, line breaks and all and often
            # thousands of characters; ``description`` is empty. Collapsed and
            # cut to the 300 characters Exa's highlights are bounded to.
            return {
                "organic": [
                    {**row, "snippet": " ".join(str(row["snippet"]).split())[:300]}
                    for row in _rows(data.get("results"), url="url", snippet="snippet")
                ]
            }
        if vendor == "deepseek":
            # ``summary`` (600-800 characters) is the field the vendor documents
            # as the one the model reads; ``snippet`` is the UI line beside it.
            return {
                "organic": [
                    {
                        "title": str(item.get("title") or ""),
                        "link": str(item.get("url") or ""),
                        "snippet": str(item.get("summary") or item.get("snippet") or ""),
                    }
                    for item in (data.get("results") or [])
                    if isinstance(item, dict)
                ]
            }
        if vendor == "sofya":
            # ``description`` is the snippet and may be null; ``content`` then carries it.
            # It spans several passages of the page, so its line breaks are collapsed.
            return {
                "organic": [
                    {
                        "title": str(item.get("title") or ""),
                        "link": str(item.get("url") or ""),
                        "snippet": " ".join(str(item.get("description") or item.get("content") or "").split()),
                    }
                    for item in (data.get("results") or [])
                    if isinstance(item, dict)
                ]
            }
        if vendor == "searchapi":
            return _searchapi_payload(data)
        # AnySearch publishes the request shape but not the response: results may
        # sit at the top level or inside a ``{code, message, data}`` envelope, and
        # an item spells the URL ``url`` or ``link``, the text ``snippet`` or
        # ``content``.
        body = data.get("data") if isinstance(data.get("data"), dict) else data
        raw = body.get("results") if isinstance(body, dict) else None
        organic = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            organic.append(
                {
                    "title": str(item.get("title") or ""),
                    "link": str(item.get("url") or item.get("link") or ""),
                    "snippet": item.get("snippet") or item.get("content") or "",
                }
            )
        return {"organic": organic}


# Below this a picture is already soft at half-page width on a 1280px canvas.
IMAGE_MIN_WIDTH = 640
# How many of one call's queries are in flight at once: a courtesy bound on one endpoint.
IMAGE_SEARCH_CONCURRENCY = 4
# How many queries one call takes; a twenty-page deck does not need more distinct pictures.
IMAGE_MAX_QUERIES = 12

#: The ``web_search`` vendors that also have an image surface. Exa and AnySearch
#: search pages only; a deployment on one of those searches pictures through the
#: default vendor's key when it holds one. Tavily and DeepSeek answer without
#: dimensions, so their hits are offered as "size unknown" rather than dropped.
IMAGE_SEARCH_VENDORS: tuple[str, ...] = (
    "serper",
    "serpapi",
    "brave",
    "tavily",
    "firecrawl",
    "serply",
    "deepseek",
)


def image_search_vendor(selected: str, key_for: "Callable[[str], str | None] | None" = None) -> str:
    """The vendor ``image_search`` speaks to, given the one ``web_search`` selected.

    The selected vendor when it has an image surface -- and, when ``key_for`` is
    given, when a key resolves for it; Serper otherwise. A host running Tavily
    on Tavily's key searches pictures through Tavily; a host running Exa, or
    one whose Tavily has no key, searches them through the Serper key it holds.
    """
    if selected in IMAGE_SEARCH_VENDORS and (key_for is None or key_for(selected)):
        return selected
    return DEFAULT_SEARCH_PROVIDER


PPT_IMAGE_SEARCH_VENDORS: tuple[str, ...] = ("serper", "serpapi", "brave", "firecrawl", "serply")
"""Vendors whose image results can fill a slide.

The host's ``image_search`` also speaks Tavily, which returns picture URLs without
dimensions and without the page they came from, and DeepSeek, which returns no
dimensions either. The deck engine drops anything whose size nobody reported, so
a hit from either can never become a usable deck picture; the deck set is the
host set minus those two vendors.
"""


def ppt_image_search_provider(image_search: Mapping[str, Any]) -> str:
    """The deck's picture route from its ``imageSearch`` declaration.

    The one parser for ``imageSearch.provider``: the deck engine validates its
    slice with it and the readiness probe derives its answer from it, so a
    declaration the engine refuses cannot read as ready. An absent key is the
    engine's default, ``"host"``; a present value must be the string ``"host"``
    or one of :data:`PPT_IMAGE_SEARCH_VENDORS`. Raises ``ValueError`` naming the
    value otherwise, and a present ``null`` is not the same as an absent key.
    """
    if "provider" not in image_search:
        return "host"
    provider = image_search["provider"]
    if not isinstance(provider, str):
        raise ValueError(f"imageSearch.provider must be a string, got {provider!r}")
    if provider != "host" and provider not in PPT_IMAGE_SEARCH_VENDORS:
        raise ValueError(
            f"unknown ppt image search provider {provider!r}; "
            f"known routes are 'host' and {', '.join(PPT_IMAGE_SEARCH_VENDORS)}"
        )
    return provider


def ppt_image_vendor(selected: str, key_for: "Callable[[str], str | None] | None" = None) -> str:
    """The vendor the deck engine's picture search speaks, given the host's selection.

    The selected vendor when it is one of :data:`PPT_IMAGE_SEARCH_VENDORS` and a
    key resolves for it; Serper otherwise. The fallback is the owner's rule: a
    deployment that searches pages through a vendor without a usable picture
    surface still gets decks from the Serper key it holds. The caller checks the
    key for the returned vendor, so no key there means no picture tool.
    """
    if selected in PPT_IMAGE_SEARCH_VENDORS and (key_for is None or key_for(selected)):
        return selected
    return DEFAULT_SEARCH_PROVIDER


@dataclass(frozen=True)
class ImageHit:
    """One picture as every vendor is read into: where it is, how big, and whose."""

    title: str
    image_url: str
    width: int | None
    height: int | None
    source: str
    page: str


REVERSE_IMAGE_LABEL = "the supplied image"


def _deepseek_image(image: Any) -> tuple[dict[str, Any] | None, str]:
    """The Search API ``image`` object for one reverse-image request, or why it cannot be sent."""
    if not isinstance(image, Mapping):
        return None, "image must be an object with url or base64."
    url = image.get("url")
    payload = image.get("base64")
    if bool(url) == bool(payload):
        return None, "pass exactly one of image.url and image.base64."
    out: dict[str, Any] = {}
    if url:
        if not isinstance(url, str):
            return None, "image.url must be an HTTP or HTTPS URL with a host."
        url = url.strip()
        if len(url) > DEEPSEEK_IMAGE_URL_MAX_CHARS:
            return None, f"image.url is longer than {DEEPSEEK_IMAGE_URL_MAX_CHARS} characters."
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None, "image.url must be an HTTP or HTTPS URL with a host."
        if parsed.username is not None or parsed.password is not None:
            return None, "image.url must not carry credentials in the URL."
        out["url"] = url
    else:
        if not isinstance(payload, str):
            return None, "image.base64 must be a string."
        raw = payload.strip()
        if raw.lower().startswith("data:"):
            return None, "image.base64 must be raw standard base64, without a data: prefix."
        compact = "".join(raw.split())
        if not compact:
            return None, "image.base64 is empty."
        limit = DEEPSEEK_IMAGE_MAX_BYTES
        if len(compact) > ((limit + 2) // 3) * 4:
            return None, f"image.base64 decodes to more than {limit} bytes."
        try:
            decoded = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError):
            return None, "image.base64 is not valid standard base64."
        if not decoded:
            return None, "image.base64 is empty."
        if len(decoded) > limit:
            return None, f"image.base64 decodes to more than {limit} bytes."
        out["base64"] = compact
    region = image.get("region")
    if region is not None:
        if not isinstance(region, Mapping):
            return None, "image.region must be an object with x_min, y_min, x_max, y_max."
        unknown = sorted(set(region) - {"x_min", "y_min", "x_max", "y_max"})
        if unknown:
            return None, f"image.region has unknown keys: {', '.join(map(str, unknown))}."
        coords: dict[str, float] = {}
        for name, default in (("x_min", 0.0), ("y_min", 0.0), ("x_max", 1.0), ("y_max", 1.0)):
            value = region.get(name, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return None, f"image.region.{name} must be a number between 0 and 1."
            if not 0 <= value <= 1:
                return None, f"image.region.{name} must be a number between 0 and 1."
            coords[name] = float(value)
        if coords["x_max"] <= coords["x_min"] or coords["y_max"] <= coords["y_min"]:
            return None, "image.region needs x_max > x_min and y_max > y_min."
        out["region"] = coords
    return out, ""


class ImageSearchTool(Tool):
    """Search pictures through the selected vendor's image surface.

    A built-in beside ``web_search`` rather than a recipe in a skill: the Design lane
    was told to call Serper's image endpoint from ``exec`` with a key "already
    configured" in a file whose path nothing named, and a live run probed for the
    key, found none, and generated every picture instead. A tool is registered,
    gated on its vendor's key the way ``web_search`` is, and withheld while that key
    is absent. The vendor follows ``tools.web.search.provider`` where that vendor has
    an image surface (see :data:`IMAGE_SEARCH_VENDORS`) and is Serper otherwise.
    """

    name = "image_search"
    description = (
        "Search the web for pictures: each result carries the direct image URL, its pixel size where the "
        "vendor reports one, and the page it came from; anything known to be too small to hold up on a "
        "screen is dropped rather than offered. For a real logo, product shot, photograph or published "
        "chart; image_generate is for pictures that do not exist yet. Pass every picture the task needs "
        "as queries=[...] in one call -- they run together and come back grouped by query. To find pages "
        "showing a specific image, pass image={url: ...} or image={base64: ...}, optionally with a region "
        "crop, for reverse-image search; that route needs DeepSeek as the image vendor and text queries "
        "become optional. Download what you pick and look at it before placing it: a hit the right size "
        "can still be a thumbnail sheet or somebody else's slide."
    )
    parameters = {
        "type": "object",
        "properties": {
            "queries": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": IMAGE_MAX_QUERIES,
                "description": "every picture the task needs, one query each; they are searched together",
            },
            "query": {"type": "string", "description": "one query, for a single search"},
            "count": {"type": "integer", "description": "Results per query (1-10)", "minimum": 1, "maximum": 10},
            "min_width": {
                "type": "integer",
                "minimum": 1,
                "description": f"drop anything known to be narrower than this in pixels (default {IMAGE_MIN_WIDTH})",
            },
            "image": {
                "type": "object",
                "description": (
                    "Reverse-image search (DeepSeek only): find pages showing this image. Pass exactly one of "
                    "url or base64; optional region crops the source before searching."
                ),
                "properties": {
                    "url": {
                        "type": "string",
                        "description": f"HTTP(S) URL of the image to search with (at most {DEEPSEEK_IMAGE_URL_MAX_CHARS} chars)",
                    },
                    "base64": {
                        "type": "string",
                        "description": "Raw standard base64 image data, with no data: prefix (32 MiB decoded at most)",
                    },
                    "region": {
                        "type": "object",
                        "description": "Optional crop of the source image, as fractions of width and height in [0,1]",
                        "properties": {
                            "x_min": {"type": "number", "minimum": 0, "maximum": 1},
                            "y_min": {"type": "number", "minimum": 0, "maximum": 1},
                            "x_max": {"type": "number", "minimum": 0, "maximum": 1},
                            "y_max": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                    },
                },
            },
        },
    }

    def __init__(
        self,
        api_key: "str | Callable[[], str] | None" = None,
        max_results: int = 5,
        proxy: str | None = None,
        provider: "str | Callable[[], str]" = DEFAULT_SEARCH_PROVIDER,
        require_dimensions: bool = False,
    ):
        _check_provider(provider, IMAGE_SEARCH_VENDORS, "image_search")
        # A callable is the live form (a reader over the config file), as for web_search.
        self._api_key_source: "Callable[[], str] | None" = api_key if callable(api_key) else None
        self._init_api_key: str | None = None if callable(api_key) else api_key
        self._refusal = _VendorRefusal(SEARCH_REFUSAL_STATUSES)
        self.max_results = max_results
        self.proxy = proxy
        self.require_dimensions = require_dimensions
        self._provider_source: "Callable[[], str] | None" = provider if callable(provider) else None
        self._init_provider: str = DEFAULT_SEARCH_PROVIDER if callable(provider) else provider

    @property
    def provider(self) -> str:
        return _resolve_provider(self._provider_source, self._init_provider, IMAGE_SEARCH_VENDORS)

    @property
    def spec(self) -> SearchProviderSpec:
        return SEARCH_PROVIDERS[self.provider]

    @property
    def api_key(self) -> str:
        """The vendor's key, from the live reader or the boot value, else its environment variable."""
        configured = self._api_key_source() if self._api_key_source is not None else self._init_api_key
        return configured or os.environ.get(self.spec.env_var, "")

    def _resolve(self) -> tuple[str, str]:
        """The (vendor, key) pair one call runs on, each source read once; see ``WebSearchTool._resolve``."""
        vendor = self.provider
        configured = self._api_key_source() if self._api_key_source is not None else self._init_api_key
        return vendor, configured or os.environ.get(SEARCH_PROVIDERS[vendor].env_var, "")

    @classmethod
    def is_configured(cls, config_key: str | None, provider: str = DEFAULT_SEARCH_PROVIDER) -> bool:
        """Whether a key resolves for the vendor, from the config value or the environment."""
        return bool(cls(api_key=config_key or None, provider=provider).api_key)

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Keep the single-query fallback when a caller also supplies an empty batch."""
        if params.get("queries") == [] and isinstance(params.get("query"), str) and params["query"].strip():
            return {key: value for key, value in params.items() if key != "queries"}
        return params

    async def execute(
        self,
        queries: list[str] | None = None,
        query: str | None = None,
        count: int | None = None,
        min_width: int | None = None,
        image: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> str:
        vendor, key = self._resolve()
        spec = SEARCH_PROVIDERS[vendor]
        if not key:
            from raven.config.loader import get_config_path

            return (
                f"Error: {spec.label} API key not configured. Set it in {get_config_path()} under "
                f"{spec.config_path} (or export {spec.env_var}), then restart the gateway."
            )
        image_payload: dict[str, Any] | None = None
        if image is not None:
            if vendor != "deepseek":
                return (
                    "Error: reverse-image search (image=) is available only through DeepSeek; this tool "
                    f"is set to {spec.label}. Select DeepSeek as the search vendor with a working key, "
                    "or search with text instead."
                )
            image_payload, problem = _deepseek_image(image)
            if image_payload is None:
                return f"Error: {problem}"
        wanted = [said.strip() for said in (queries or ([query] if query else [])) if said and said.strip()]
        if not wanted and image_payload is None:
            return "Error: pass queries=[...] with the pictures the task needs, or query='...' for one."
        if len(wanted) > IMAGE_MAX_QUERIES:
            return f"Error: {len(wanted)} queries in one call; {IMAGE_MAX_QUERIES} is the most. Split them."
        subjects: list[tuple[str, str]] = [(said, said) for said in wanted] or [("", REVERSE_IMAGE_LABEL)]
        per_query = min(max(count or self.max_results, 1), 10)
        floor = max(min_width or IMAGE_MIN_WIDTH, 1)
        gate = asyncio.Semaphore(IMAGE_SEARCH_CONCURRENCY)

        async def one(text: str, label: str) -> str:
            async with gate:
                if (refused := self._refusal.active(vendor, key)) is not None:
                    error, detail = refusal_text(spec, refused, kind="search", sent=False)
                    return f"Image results for: {label}\n\n{error}. {detail}"
                try:
                    return await self._search_images(text, per_query, floor, vendor, key, image_payload)
                except httpx.HTTPStatusError as exc:
                    # Status only: httpx puts the request in the message, and SerpApi
                    # carries its key as a query parameter.
                    status = exc.response.status_code
                    if self._refusal.note(status, vendor, key):
                        error, detail = refusal_text(spec, status, kind="search", sent=True)
                        return f"Image results for: {label}\n\n{error}. {detail}"
                    return f"Image results for: {label}\n\n{spec.label} answered HTTP {status}."
                except Exception as exc:  # noqa: BLE001 -- one query's failure is not the batch's
                    return f"Image results for: {label}\n\nThis search failed ({type(exc).__name__})."

        found = await asyncio.gather(*(one(text, label) for text, label in subjects))
        return found[0] if len(found) == 1 else ("\n\n" + "-" * 60 + "\n\n").join(found)

    def _holds_up(self, hit: ImageHit, min_width: int) -> bool:
        """Whether a hit is large enough for the caller's screen.

        A vendor that reports no size leaves the judgement to the caller unless
        this tool asked for dimensions, which the deck engine does.
        """
        if self.require_dimensions and (hit.width is None or hit.height is None):
            return False
        return (hit.width is None or hit.width >= min_width) and (
            hit.height is None or hit.height >= int(min_width * 9 / 16)
        )

    async def _search_images(
        self, query: str, count: int, min_width: int, vendor: str, key: str, image: Mapping[str, Any] | None = None
    ) -> str:
        """The vendor's image surface, filtered to what a screen can use.

        Dimensions and source page travel with every hit: the caller has two
        judgements to make -- whether it holds up on screen, and whether its
        origin can be cited -- and needs both. A vendor that reports no size
        leaves the first judgement to the caller, and the line says so.
        """
        subject = query or REVERSE_IMAGE_LABEL
        async with httpx.AsyncClient(proxy=self.proxy) as client:
            response = await self._provider_request(client, query, max(count, 10), vendor, key, image)
            response.raise_for_status()
        hits = self.normalise_hits(response.json(), vendor)
        usable = [hit for hit in hits if hit.image_url and self._holds_up(hit, min_width)]
        if not usable:
            return (
                f"No images at least {min_width}px wide for: {subject}\n"
                "Try a more specific query, or lower min_width if a smaller image is genuinely enough."
            )
        lines = [f"Image results for: {subject}\n"]
        for index, hit in enumerate(usable[:count], 1):
            lines.append(f"{index}. {hit.title}")
            lines.append(f"   {hit.image_url}")
            size = f"{hit.width}x{hit.height}px" if hit.width and hit.height else "size unknown -- check before use"
            lines.append(f"   {size} - {hit.source or 'unknown source'}")
            if hit.page:
                lines.append(f"   from: {hit.page}")
        if len(usable) > count:
            lines.append(f"\n[{len(usable)} usable results, {count} shown.]")
        lines.append(
            "\nDownload one before use and look at it: it has to depict what was asked, from a source you can cite."
        )
        return "\n".join(lines)

    async def _provider_request(
        self,
        client: httpx.AsyncClient,
        query: str,
        n: int,
        vendor: str,
        key: str,
        image: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        """One image search, built the way ``vendor``'s image surface expects, carrying ``key``."""
        auth_json = {"Accept": "application/json", "Content-Type": "application/json"}
        if vendor == "serper":
            return await client.post(
                "https://google.serper.dev/images",
                json={"q": query, "num": n},
                headers={**auth_json, "X-API-KEY": key},
                timeout=15.0,
            )
        if vendor == "serpapi":
            return await client.get(
                "https://serpapi.com/search.json",
                params={"engine": "google_images", "q": query, "api_key": key},
                headers={"Accept": "application/json"},
                timeout=15.0,
            )
        if vendor == "brave":
            return await client.get(
                "https://api.search.brave.com/res/v1/images/search",
                params={"q": query, "count": n},
                headers={"Accept": "application/json", "X-Subscription-Token": key},
                timeout=15.0,
            )
        if vendor == "tavily":
            return await client.post(
                "https://api.tavily.com/search",
                json={"query": query, "max_results": n, "include_images": True, "include_image_descriptions": True},
                headers={**auth_json, "Authorization": f"Bearer {key}"},
                timeout=15.0,
            )
        if vendor == "serply":
            return await client.get(
                "https://api.serply.io/v1/image",
                params={"q": query},
                headers={"Accept": "application/json", "X-Api-Key": key},
                timeout=15.0,
            )
        if vendor == "deepseek":
            if image is not None:
                body: dict[str, Any] = {"type": "image_to_image", "image": dict(image), "count": n}
                if query:
                    body["query"] = query
            else:
                body = {"type": "text_to_image", "query": query, "count": n}
            return await client.post(
                "https://api.deepseek.com/v1/tools/search",
                json=body,
                headers={**auth_json, "Authorization": f"Bearer {key}"},
                timeout=15.0,
            )
        return await client.post(
            "https://api.firecrawl.dev/v2/search",
            json={"query": query, "limit": n, "sources": [{"type": "images"}]},
            headers={**auth_json, "Authorization": f"Bearer {key}"},
            timeout=15.0,
        )

    def normalise_hits(self, data: Any, vendor: str | None = None) -> list[ImageHit]:
        """A vendor payload as the one list the render path reads; ``vendor`` defaults to the tool's."""
        if not isinstance(data, dict):
            return []
        vendor = self.provider if vendor is None else vendor

        def number(value: Any) -> int | None:
            try:
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        def domain(url: str) -> str:
            return urlparse(url).netloc if url else ""

        hits: list[ImageHit] = []
        if vendor == "serper":
            for item in data.get("images") or []:
                hits.append(
                    ImageHit(
                        title=str(item.get("title") or ""),
                        image_url=str(item.get("imageUrl") or ""),
                        width=number(item.get("imageWidth")),
                        height=number(item.get("imageHeight")),
                        source=str(item.get("domain") or item.get("source") or ""),
                        page=str(item.get("link") or ""),
                    )
                )
        elif vendor == "serpapi":
            for item in data.get("images_results") or []:
                hits.append(
                    ImageHit(
                        title=str(item.get("title") or ""),
                        image_url=str(item.get("original") or ""),
                        width=number(item.get("original_width")),
                        height=number(item.get("original_height")),
                        source=str(item.get("source") or domain(str(item.get("link") or ""))),
                        page=str(item.get("link") or ""),
                    )
                )
        elif vendor == "brave":
            for item in data.get("results") or []:
                properties = item.get("properties") or {}
                page = str(item.get("url") or "")
                hits.append(
                    ImageHit(
                        title=str(item.get("title") or ""),
                        image_url=str(properties.get("url") or ""),
                        width=number(properties.get("width")),
                        height=number(properties.get("height")),
                        source=str(item.get("source") or domain(page)),
                        page=page,
                    )
                )
        elif vendor == "tavily":
            # Tavily names the picture and describes it; it reports no size and no page.
            for item in data.get("images") or []:
                if isinstance(item, str):
                    item = {"url": item}
                url = str(item.get("url") or "")
                hits.append(
                    ImageHit(
                        title=str(item.get("description") or ""),
                        image_url=url,
                        width=None,
                        height=None,
                        source=domain(url),
                        page="",
                    )
                )
        elif vendor == "serply":
            # ``image.src`` is Google's cached thumbnail; the picture itself, with
            # its dimensions, is ``original_image``. The numbers arrive as strings.
            for item in data.get("image_results") or []:
                original = item.get("original_image") or {}
                link = item.get("link") or {}
                image = item.get("image") or {}
                page = str(link.get("href") or "")
                hits.append(
                    ImageHit(
                        title=str(link.get("title") or image.get("alt") or ""),
                        image_url=str(original.get("src") or ""),
                        width=number(original.get("width")),
                        height=number(original.get("height")),
                        source=str(link.get("domain") or domain(page)),
                        page=page,
                    )
                )
        elif vendor == "deepseek":
            # ``image.url`` is DeepSeek's temporary copy (seven days) and more
            # reliable than the optional ``originurl``; no dimensions are returned.
            for item in data.get("results") or []:
                if not isinstance(item, dict):
                    continue
                image = item.get("image") if isinstance(item.get("image"), dict) else {}
                page = str(item.get("url") or "")
                hits.append(
                    ImageHit(
                        title=str(item.get("title") or image.get("image_alt") or ""),
                        image_url=str(image.get("url") or image.get("originurl") or ""),
                        width=None,
                        height=None,
                        source=str(item.get("site_name") or domain(page)),
                        page=page,
                    )
                )
        else:
            for item in (data.get("data") or {}).get("images") or []:
                page = str(item.get("url") or "")
                hits.append(
                    ImageHit(
                        title=str(item.get("title") or ""),
                        image_url=str(item.get("imageUrl") or ""),
                        width=number(item.get("imageWidth")),
                        height=number(item.get("imageHeight")),
                        source=domain(page),
                        page=page,
                    )
                )
        return hits


def _searchapi_payload(data: dict[str, Any]) -> dict[str, Any]:
    """SearchApi's Google payload in the Serper shape the render path reads.

    No hits is a 200 whose ``error`` says so, or a 200 with neither ``error``
    nor ``organic_results``; any other ``error`` on a 200 is a failure and must
    not read as a dry search. Google serves most links, top results included, as
    ``https://www.google.com/goto?url=...`` redirects. The row keeps that link,
    the only one to the page, and names the site in front of the snippet, from
    ``domain`` or, on a row without one, ``source``: the link itself names Google
    for every result.
    """
    error = data.get("error")
    if error and error != SEARCHAPI_NO_RESULTS:
        raise ValueError(f"SearchApi: {error}")
    organic = []
    for item in data.get("organic_results") or []:
        if not isinstance(item, dict):
            continue
        link = str(item.get("link") or "")
        snippet = str(item.get("snippet") or "")
        if (site := item.get("domain") or item.get("source")) and link.startswith("https://www.google.com/goto?"):
            snippet = f"[{site}] {snippet}".rstrip()
        organic.append({"title": str(item.get("title") or ""), "link": link, "snippet": snippet})
    out: dict[str, Any] = {"organic": organic}
    if box := data.get("answer_box"):
        out["answerBox"] = box
    if kg := data.get("knowledge_graph"):
        out["knowledgeGraph"] = kg
    return out


def _rows(items: Any, *, url: str, snippet: str) -> list[dict[str, Any]]:
    return [
        {
            "title": str(item.get("title") or ""),
            "link": str(item.get(url) or ""),
            "snippet": item.get(snippet) or "",
        }
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict)
    ]


class WebFetchTool(Tool):
    """Read data directly and extract HTML through the selected vendor, with a direct fallback."""

    name = "web_fetch"
    description = (
        "Fetch a URL. XML, JSON and plain text are read directly (up to maxChars and a 2 MiB download cap). "
        "HTML is extracted through a third-party service (Jina by default), which receives the full URL; "
        "direct reading is used as a fallback when the service fails."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "URL to fetch"},
            "maxChars": {"type": "integer", "minimum": 100},
        },
        "required": ["url"],
    }

    def __init__(
        self,
        api_key: "str | Callable[[], str] | None" = None,
        max_chars: int = 50000,
        proxy: str | None = None,
        provider: "str | Callable[[], str]" = DEFAULT_FETCH_PROVIDER,
    ):
        _check_provider(provider, FETCH_PROVIDERS, "web_fetch")
        self._provider_source: "Callable[[], str] | None" = provider if callable(provider) else None
        # ``effective_provider`` used to run once, at registration. It runs per
        # call now because the vendor it judges can move: a keyed backend
        # selected without a key is still replaced by Jina, but a key added
        # later stops the substitution instead of outliving it.
        self._init_provider: str = DEFAULT_FETCH_PROVIDER if callable(provider) else provider
        self._api_key_source: "Callable[[], str] | None" = api_key if callable(api_key) else None
        self._init_api_key: str | None = None if callable(api_key) else api_key
        self.max_chars = max_chars
        self.proxy = proxy
        self._substitution_said = False
        self._refusal = _VendorRefusal(FETCH_REFUSAL_STATUSES)

    @property
    def provider(self) -> str:
        """The backend this call runs on, after the Jina substitution.

        Resolved per call rather than at registration: the vendor and the key
        behind it both move now, and a substitution decided once outlived the
        key that would have stopped it.
        """
        return self._resolve()[0]

    @property
    def spec(self) -> FetchProviderSpec:
        return FETCH_PROVIDERS[self.provider]

    @property
    def api_key(self) -> str:
        """Resolve API key at call time so env/config changes are picked up."""
        return self._resolve()[1]

    def _resolve(self) -> tuple[str, str]:
        """The (vendor, key) pair one call runs on, each source read once.

        The selected vendor, the key behind it and the Jina substitution are
        one decision: a key read again for the substitution could differ from
        the key the request carries, and a vendor read again for the envelope
        could name a backend the request never reached.
        """
        selected = _resolve_provider(self._provider_source, self._init_provider, FETCH_PROVIDERS)
        configured = self._api_key_source() if self._api_key_source is not None else self._init_api_key
        vendor = self.effective_provider(selected, configured, warn=not self._substitution_said)
        if vendor != selected:
            self._substitution_said = True
        return vendor, configured or os.environ.get(FETCH_PROVIDERS[vendor].env_var, "")

    @classmethod
    def effective_provider(cls, provider: str, api_key: str | None, *, warn: bool = True) -> str:
        """The backend a call runs on: the selected one, or Jina when it cannot.

        ``web_fetch`` is always offered because Jina reads pages without a key.
        A keyed backend selected without a key would be offered and fail on
        every call, so it is replaced here, out loud, rather than run.

        ``warn`` is off for the repeat: this is asked per call now, and a line
        per call for as long as the config stays keyless is noise.
        """
        if provider not in FETCH_PROVIDERS:
            raise ValueError(f"unknown web_fetch provider {provider!r}; one of {sorted(FETCH_PROVIDERS)}")
        spec = FETCH_PROVIDERS[provider]
        if not spec.needs_key or api_key or os.environ.get(spec.env_var):
            return provider
        if not warn:
            return DEFAULT_FETCH_PROVIDER
        logger.warning(
            "web_fetch: {} selected but no key resolves ({} / {}); reading pages through Jina instead",
            spec.label,
            spec.config_path,
            spec.env_var,
        )
        return DEFAULT_FETCH_PROVIDER

    async def execute(self, url: str, maxChars: int | None = None, **kwargs: Any) -> str:  # noqa: N803  (LLM tool schema uses camelCase)
        max_chars = maxChars or self.max_chars
        # Off the loop and bounded: the judge resolves, and a slow resolver
        # holds the whole process -- HTTP, RPC, WebSocket frames and every
        # other session's turn with it -- while a dead one holds this call.
        is_valid, error_msg, retryable = await validate_url_target_async(url)
        if not is_valid:
            # The same rule as the handlers below: most of these reasons name the
            # hostname, and a reader whose every target is refused is one cause.
            envelope = {"error": "URL validation failed", "detail": error_msg, "url": url}
            if retryable:
                envelope["retryable"] = True
            return json.dumps(envelope, ensure_ascii=False)
        direct = None
        direct_error = ""
        try:
            direct = await self._direct_fetch(url)
        except httpx.HTTPStatusError as exc:
            direct_error = f"Direct fetch answered HTTP {exc.response.status_code}"
        except _ProviderPageError as exc:
            direct_error = str(exc)
        except (httpx.RequestError, TimeoutError) as exc:
            direct_error = f"Direct fetch failed: {type(exc).__name__}"
        if direct is not None and self._is_raw_content(direct):
            return self._direct_result(url, direct, max_chars)

        vendor, key = self._resolve()
        spec = FETCH_PROVIDERS[vendor]
        if (refused := self._refusal.active(vendor, key)) is not None:
            if direct is not None:
                return self._direct_result(url, direct, max_chars)
            error, detail = refusal_text(spec, refused, kind="fetch", sent=False)
            return json.dumps({"error": error, "detail": detail, "paused": True, "url": url}, ensure_ascii=False)

        try:
            logger.debug("WebFetch[{}]: {}", vendor, "proxy enabled" if self.proxy else "direct connection")
            text, status, extras = await self._provider_fetch(url, vendor, key)

            truncated = len(text) > max_chars
            if truncated:
                text = text[:max_chars]

            return json.dumps(
                {
                    "url": url,
                    "finalUrl": url,
                    "status": status,
                    "extractor": spec.extractor,
                    "truncated": truncated,
                    "length": len(text),
                    **extras,
                    "text": text,
                },
                ensure_ascii=False,
            )
        except httpx.HTTPStatusError as e:
            # Same rule as the search tool: the vendor and the status, not a
            # message that repeats the request URL.
            status = e.response.status_code
            logger.error("WebFetch error for {}: {} answered HTTP {}", url, spec.label, status)
            paused = self._refusal.note(status, vendor, key)
            if direct is not None:
                return self._direct_result(url, direct, max_chars)
            if paused:
                error, detail = refusal_text(spec, status, kind="fetch", sent=True)
                return json.dumps({"error": error, "detail": detail, "paused": True, "url": url}, ensure_ascii=False)
            return json.dumps(
                {"error": f"{spec.label} answered HTTP {status}", "detail": direct_error, "url": url},
                ensure_ascii=False,
            )
        except httpx.ProxyError as e:
            # The same rule as the status half above, and it reaches past the log line:
            # ``failure_class`` keys the loop's streak on this envelope's ``error``
            # alone, so a host interpolated here splits one repeated cause into a class
            # per host and the stop-repeating nudge never fires. The exception's own
            # text moves to ``detail``, which keeps it in front of the model and inside
            # ``is_hard_tool_failure``'s transient-marker scan.
            logger.error("WebFetch proxy error for {}: {}", url, e)
            if direct is not None:
                return self._direct_result(url, direct, max_chars)
            return json.dumps({"error": "Proxy error", "detail": str(e), "url": url}, ensure_ascii=False)
        except _ProviderPageError as e:
            # Not folded into the transport case below: this type exists to say the
            # vendor answered without a page, and its message is composed here from a
            # fixed set of phrases rather than taken from an exception, so it already is
            # the vocabulary the streak wants. Naming it by type would make every
            # vendor's refusal one class.
            logger.error("WebFetch error for {}: {}", url, e)
            if direct is not None:
                return self._direct_result(url, direct, max_chars)
            return json.dumps({"error": str(e), "url": url}, ensure_ascii=False)
        except Exception as e:
            # The type, not the text: an SSL or connection failure spells the host in
            # its message, and two hosts behind one broken reader are one cause.
            logger.error("WebFetch error for {}: {}", url, e)
            if direct is not None:
                return self._direct_result(url, direct, max_chars)
            return json.dumps({"error": type(e).__name__, "detail": str(e), "url": url}, ensure_ascii=False)

    async def _direct_fetch(self, url: str) -> httpx.Response:
        async with asyncio.timeout(DIRECT_FETCH_TIMEOUT_S):
            async with httpx.AsyncClient(timeout=DIRECT_FETCH_TIMEOUT_S, proxy=self.proxy) as client:
                response = await guarded_fetch(_DirectFetcher(client), url, what="web_fetch")
        if response is None:
            raise _ProviderPageError("Direct fetch blocked by URL or redirect validation")
        response.raise_for_status()
        return response

    @staticmethod
    def _is_raw_content(response: httpx.Response) -> bool:
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return media_type in {"application/json", "application/xml", "text/xml", "text/plain"} or (
            media_type != "application/xhtml+xml" and media_type.endswith(("+json", "+xml"))
        )

    def _direct_result(self, url: str, response: httpx.Response, max_chars: int) -> str:
        text = response.text
        if not self._is_raw_content(response):
            media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type not in {"text/html", "application/xhtml+xml", ""}:
                return json.dumps({"error": "Unsupported direct content type", "detail": media_type, "url": url})
            if text.strip():
                try:
                    document = html.document_fromstring(
                        response.content, parser=html.HTMLParser(encoding=response.encoding)
                    )
                except (etree.ParserError, ValueError):
                    return json.dumps({"error": "Direct HTML could not be parsed", "url": url})
                for element in document.xpath("//script|//style|//noscript"):
                    element.drop_tree()
                text = "\n".join(part.strip() for part in document.itertext() if isinstance(part, str) and part.strip())
        return json.dumps(
            {
                "url": url,
                "status": response.status_code,
                "extractor": "direct-http",
                "contentType": response.headers.get("content-type", ""),
                "truncated": bool(response.extensions.get("direct_truncated")) or len(text) > max_chars,
                "length": len(text[:max_chars]),
                "text": text[:max_chars],
            },
            ensure_ascii=False,
        )

    async def _provider_fetch(self, url: str, vendor: str, key: str) -> tuple[str, int, dict[str, Any]]:
        """One page, read the way ``vendor`` serves it, carrying ``key``.

        Returns the page text, the status to report, and any extra envelope
        fields the backend can fill in. Raises when the answer was not a page.
        """
        if vendor == "jina":
            headers = {"Accept": "text/plain"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.get(f"https://r.jina.ai/{url}", headers=headers)
                r.raise_for_status()
            return r.text, r.status_code, {}

        json_headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if vendor == "tavily":
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.post(
                    "https://api.tavily.com/extract",
                    json={"urls": [url]},
                    headers={**json_headers, "Authorization": f"Bearer {key}"},
                )
                r.raise_for_status()
            data = r.json()
            results = data.get("results") if isinstance(data, dict) else None
            hit = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else None
            if hit is None:
                failed = data.get("failed_results") if isinstance(data, dict) else None
                reason = (
                    failed[0].get("error")
                    if isinstance(failed, list) and failed and isinstance(failed[0], dict)
                    else None
                )
                raise _ProviderPageError(f"Tavily: {reason or 'extract failed'}")
            text = str(hit.get("raw_content") or "")
            if not text:
                raise _ProviderPageError("Tavily returned no page content")
            return text, r.status_code, {}

        if vendor == "exa":
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.post(
                    "https://api.exa.ai/contents",
                    json={"urls": [url], "text": True},
                    headers={**json_headers, "x-api-key": key},
                )
                r.raise_for_status()
            data = r.json()
            results = data.get("results") if isinstance(data, dict) else None
            hit = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else None
            text = str(hit.get("text") or "") if hit else ""
            if not text:
                raise _ProviderPageError("Exa returned no page content")
            return text, r.status_code, {"title": str(hit["title"])} if hit.get("title") else {}

        if vendor == "firecrawl":
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.post(
                    "https://api.firecrawl.dev/v2/scrape",
                    json={"url": url, "formats": ["markdown"]},
                    headers={**json_headers, "Authorization": f"Bearer {key}"},
                )
                r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or not data.get("success"):
                message = (data.get("error") or "scrape failed") if isinstance(data, dict) else "malformed response"
                raise _ProviderPageError(f"Firecrawl: {message}")
            body = data.get("data") if isinstance(data.get("data"), dict) else {}
            text = str(body.get("markdown") or "")
            if not text:
                raise _ProviderPageError("Firecrawl returned no page content")
            metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
            return text, r.status_code, {"title": str(metadata["title"])} if metadata.get("title") else {}

        if vendor == "keenable":
            # Keyless on the public path, as for search; a key moves it to the keyed one.
            headers = {"Accept": "application/json", "X-Keenable-Title": "Raven"}
            if key:
                headers["x-api-key"] = key
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.get(
                    "https://api.keenable.ai/v1/fetch" if key else "https://api.keenable.ai/v1/fetch/public",
                    params={"url": url},
                    headers=headers,
                )
                r.raise_for_status()
            data = r.json()
            text = str(data.get("content") or "") if isinstance(data, dict) else ""
            if not text:
                raise _ProviderPageError("Keenable returned no page content")
            return text, r.status_code, {"title": str(data["title"])} if data.get("title") else {}

        if vendor == "deepseek":
            async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
                r = await client.post(
                    "https://api.deepseek.com/v1/tools/fetch",
                    json={"url": url},
                    headers={**json_headers, "Authorization": f"Bearer {key}"},
                )
                r.raise_for_status()
            data = r.json()
            text = str(data.get("content") or "") if isinstance(data, dict) else ""
            if not text:
                raise _ProviderPageError("DeepSeek returned no page content")
            return text, r.status_code, {"title": str(data["title"])} if data.get("title") else {}

        if vendor == "sofya":
            async with httpx.AsyncClient(timeout=SOFYA_FETCH_TIMEOUT_S, proxy=self.proxy) as client:
                r = await client.post(
                    "https://sofya.co/v1/fetch",
                    json={"urls": [url]},
                    headers={**json_headers, "Authorization": f"Bearer {key}"},
                )
                r.raise_for_status()
            data = r.json()
            results = data.get("results") if isinstance(data, dict) else None
            hit = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else None
            text = str(hit.get("content") or "") if hit else ""
            if hit is None or hit.get("success") is False or not text:
                # A page that could not be read still answers 200: its row says
                # why in ``error`` (a sentence) and ``reason`` (a fixed code).
                why = (hit.get("error") or hit.get("reason")) if hit else None
                raise _ProviderPageError(f"Sofya: {why}" if why else "Sofya returned no page content")
            return text, r.status_code, {"title": str(hit["title"])} if hit.get("title") else {}

        # AnySearch: a 200 whose envelope reports the failure is the other shape
        # a refusal takes, so ``code`` is read as well as the HTTP status.
        headers = dict(json_headers)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        async with httpx.AsyncClient(timeout=30.0, proxy=self.proxy) as client:
            r = await client.post("https://api.anysearch.com/v1/extract", json={"url": url}, headers=headers)
            r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            raise _ProviderPageError("AnySearch returned a non-object body")
        if data.get("code") not in (0, None):
            raise _ProviderPageError(f"AnySearch: {data.get('message') or 'extract failed'}")
        body = data.get("data") if isinstance(data.get("data"), dict) else {}
        text = str(body.get("content") or "")
        if not text:
            raise _ProviderPageError("AnySearch returned no page content")
        return text, r.status_code, {"title": str(body["title"])} if body.get("title") else {}


class _DirectFetcher:
    """Adapt guarded_fetch to bounded streaming without changing its per-hop checks."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        headers = {**kwargs.pop("headers", {}), "Accept-Encoding": "identity"}
        async with self.client.stream("GET", url, headers=headers, **kwargs) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                return response
            response.raise_for_status()
            media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if not WebFetchTool._is_raw_content(response) and media_type not in {
                "text/html",
                "application/xhtml+xml",
                "",
            }:
                raise _ProviderPageError("Unsupported direct content type")
            # Refuse compressed bodies before HTTPX can inflate a small chunk into unbounded output.
            if response.headers.get("content-encoding", "identity").strip().lower() not in {"", "identity"}:
                raise _ProviderPageError("Unsupported direct content encoding")
            body = bytearray()
            truncated = False
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                remaining = DIRECT_FETCH_MAX_BYTES - len(body)
                body.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated = True
                    break
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=bytes(body),
                request=response.request,
                extensions={"direct_truncated": truncated},
            )
