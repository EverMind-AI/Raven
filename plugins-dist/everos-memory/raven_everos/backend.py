"""EverosBackend — HTTP-only memory backend.

The backend is the host's :class:`MemoryBackend` implementation,
delegating to a running EverOS server over HTTP
(``POST /api/v2/memory/{search,add,...}``).

Constructor accepts an explicit ``adapter`` so tests can inject a
fake without monkeypatching module-level imports. Production wiring
goes through :func:`make_backend` -> ``EverosBackend(ctx)`` ->
``_make_http_adapter``.

Three architectural invariants worth re-stating:

1. **No compaction.** ``backend.store`` writes to EverOS's index and
   returns. raven core's ``MemoryConsolidator.maybe_consolidate`` is
   a separate post-turn step the host owns.
2. **No ``long_term`` property.** raven core's :class:`MemoryStore`
   stays where it is; Sentinel / Personalizer / ContextBuilder import
   it directly. The backend is unaware of MEMORY.md.
3. **recall names the track explicitly.** EverOS takes
   ``owner_type: Literal["user", "agent"]`` explicitly; the host passes
   ``user_id`` XOR ``agent_id`` and the backend forwards the set field
   straight to EverOS's :class:`SearchRequest`. Neither or both set
   logs a warning and recall returns ``[]``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import sys
import time
import weakref
from collections.abc import Callable
from datetime import datetime
from enum import Enum
from types import SimpleNamespace
from typing import Any, Literal, Protocol

import httpx

from raven.contracts.memory import BackendHealth, HealthCheck, HealthStatus, Memory
from raven.plugins import PluginContext
from raven_everos.server import DEFAULT_EVEROS_BASE_URL

logger = logging.getLogger("raven_everos")

_OwnerType = Literal["user", "agent"]

_PATH_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_.@+-]+$")
_PATH_TRAVERSAL_IDS = frozenset({".", ".."})
_STALE_IDENTITY_KEYS = ("user_id", "agent_id")


def _derived_index_repositories() -> Any:
    """The derived index's per-table repositories for the configured root.

    everos 1.6 dropped the module-level ``episode_repo`` / ``agent_skill_repo``
    singletons in favour of repositories owned by ``LanceIndexBackend``, so
    there is no import path to reach them any more. Building the index through
    the application's own factory is the supported replacement: construction
    opens nothing, and a repository opens its table on first use.
    """
    from everos.config import load_settings
    from everos.infra.persistence import MemoryRoot
    from everos.infra.persistence.factories import build_derived_index

    return build_derived_index(load_settings(), MemoryRoot.resolve()).repositories


# ---------------------------------------------------------------------------
# Adapter layer — swappable shim around the underlying EverOS
# ---------------------------------------------------------------------------


class _Adapter(Protocol):
    """Internal adapter contract — narrower than :class:`MemoryBackend`
    so the backend's translation layer (track routing, message
    shape conversion, result-list flattening) stays in one place.

    Two production implementations:

    - :class:`_HttpEverosAdapter` — HTTP client over EverOS's REST API.
    - :class:`_NoOpAdapter` — returns ``None`` / swallows writes.
      Used by tests that don't care about everos.
    """

    async def search(
        self,
        *,
        user_id: str | None,
        agent_id: str | None,
        query: str,
        top_k: int,
    ) -> Any: ...

    async def memorize(
        self,
        session_id: str,
        payload_messages: list[dict[str, Any]],
        *,
        is_final: bool = False,
        app_id: str | None = None,
        project_id: str | None = None,
    ) -> None: ...

    async def get_session(
        self,
        session_id: str,
        *,
        user_id: str | None,
        agent_id: str | None,
    ) -> Any: ...


class _NoOpAdapter:
    """Adapter that does nothing. Used as a graceful fallback so callers
    don't need a separate code path for "backend disabled"."""

    async def search(self, **kw: Any) -> Any:
        return None

    async def memorize(self, *a: Any, **kw: Any) -> None:
        return None

    async def get_session(self, *a: Any, **kw: Any) -> Any:
        return None


# ---------------------------------------------------------------------------
# HTTP adapter
# ---------------------------------------------------------------------------


def _jsonify(obj: Any) -> Any:
    """Recursively turn parsed-JSON ``dict`` / ``list`` trees into
    nested :class:`SimpleNamespace` so the host's existing attribute-
    style access (``data.episodes[0].summary``) works on HTTP responses
    without importing EverOS's pydantic DTOs.

    Leaf values pass through unchanged. The conversion is small and
    cheap; profiling on a 50-item response shows < 0.5 ms.
    """
    if isinstance(obj, dict):
        return SimpleNamespace(
            **{k: _jsonify(v) for k, v in obj.items()},
        )
    if isinstance(obj, list):
        return [_jsonify(x) for x in obj]
    return obj


def _format_exc(exc: BaseException) -> str:
    msg = str(exc)
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


_DEFAULT_HTTP_TIMEOUT_S: float = 60.0
_MEMORIZE_TIMEOUT_S: float = 360.0
# The server's own cap on one add (``MemorizeAddRequest.messages``,
# ``max_length=500``): a request over it is refused with a 422 and nothing in
# it is stored, so a larger payload has to be split here.
_MAX_ADD_MESSAGES: int = 500

# What everos folds into a message id besides the session and the timestamp
# (``everos.memory.extract.ingest.id_gen``). Two rows that agree on all five
# in one millisecond are the same message to the server, told apart only by a
# count of how many identical ones came before them *in the same request*.
_ID_FIELDS: tuple[str, ...] = ("sender_id", "role", "content", "tool_call_id", "tool_calls")


def _identity_digest(message: dict[str, Any]) -> str:
    """The part of an everos ``message_id`` that is not session or timestamp.

    ``id_gen.message_ids`` builds ``m_<session>_<timestamp_ms>_<8 hex>`` from
    a SHA-256 over these five fields. Reproduced here, not imported: this is
    the server's rule, mirrored only far enough to see which rows it would
    treat as one message. A field the wire shape gains later makes this
    mirror say "different" where the server says "same" -- which leaves the
    payload exactly as it is today, never worse.
    """
    basis = [message.get(field) for field in _ID_FIELDS]
    raw = json.dumps(basis, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _disambiguate_repeats(payload_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give a row that repeats verbatim in one millisecond a later millisecond.

    everos tells two copies of one message apart by how many identical ones
    came before them in the same request, and that count restarts at zero in
    every request the split makes. So two copies of a row that straddle a
    batch boundary are handed the same id by their two requests, and
    ``merge_dedupe_sort`` keeps the first and silently drops the rest: 501
    identical rows measured 501 ids sent whole and 500 sent 500 + 1. The cap
    that forces the split is the server's, so staying inside one request is not
    always possible; the timestamp is the only field left that can be made
    distinct without inventing content.

    Every identity gets strictly increasing milliseconds, so each id in the
    payload is unique on its own and no boundary can collide. The assignment is
    derived from the payload alone, so a retry of the same slice disambiguates
    the same way and its resends still carry the ids that landed. Timestamps
    are untouched unless the payload holds a repeat: a row is moved only when
    it is already byte-identical to an earlier one at the same millisecond, and
    order between two copies of one message carries no information. The price
    is that a moved copy can land after a *different* row it used to precede
    -- a millisecond later, once per repeat -- and one row silently missing is
    the worse of the two.
    """
    last: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for message in payload_messages:
        timestamp = int(message["timestamp"])
        identity = _identity_digest(message)
        previous = last.get(identity)
        assigned = timestamp if previous is None or timestamp > previous else previous + 1
        last[identity] = assigned
        out.append(message if assigned == timestamp else {**message, "timestamp": assigned})
    return out


def _add_batches(payload_messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The payload cut into requests the server will accept.

    A payload that fits in one add is handed back as it is: within one request
    the server's own repeat count keeps its ids apart, so nothing needs
    touching. Only a payload that has to be split is disambiguated first.
    """
    if len(payload_messages) <= _MAX_ADD_MESSAGES:
        return [payload_messages]
    distinct = _disambiguate_repeats(payload_messages)
    return [distinct[start : start + _MAX_ADD_MESSAGES] for start in range(0, len(distinct), _MAX_ADD_MESSAGES)]


# Per-operation budgets. One flat 60s covered both reads and writes, which made
# every turn hostage to a service that answers slowly or not at all. These are
# sized by what the caller loses when they run out: a read that overruns costs
# the turn its recalled memory, a write that overruns costs that turn's memory
# permanently, and neither is worth a minute of the user's time.
_RECALL_TIMEOUT_S: float = 4.0
_STORE_TIMEOUT_S: float = 10.0
# ...and an append is not flat work: EverOS may carve a boundary out of any
# add, which runs a model, so the cost follows how much is handed over. A turn
# passes a handful of messages and lands well inside the floor; a writer that
# hands over more and says so (``metadata["bulk"]``) skips this estimate for
# the extraction budget instead.
_STORE_TIMEOUT_PER_MESSAGE_S: float = 0.5

# Shutdown's total budget for flushing every session left with buffered-but-
# unflushed turns. One shared budget for the whole sweep, not per session: the
# process is already on its way out, and a wedged server must not turn "quit"
# into a multi-minute hang across N sessions.
_SHUTDOWN_FLUSH_BUDGET_S: float = 5.0

# What a deletion writes into an episode's ``deprecated_entries`` map. EverOS
# puts the replacement entry's id there when Reflection merges episodes; a
# person's delete has no replacement, and the map's value is free text that
# only this adapter and a human reader ever look at.
_DELETED_BY: str = "deleted-by-user"

# One page is the whole answer here: a session read is scoped to one call's
# worth of extraction, not to an account's history.
_SESSION_PAGE_SIZE: int = 100

# Which array of a ``/get`` body holds each kind. Episodes are the user track
# and cases the agent track; profiles and skills are deliberately not read back
# for a session, because they accumulate across calls and describe what an
# agent *is* rather than what this call did.
_SESSION_ARRAY: dict[str, str] = {"episode": "episodes", "agent_case": "agent_cases"}


def _store_budget(message_count: int) -> float:
    """What one non-final append may take, for a slice of this size.

    Capped at the extraction budget. The per-message estimate grows without
    bound, and chunking made the far end of it reachable: a slice over
    ``_MAX_ADD_MESSAGES`` now goes out as several adds inside a single call, so
    the estimate follows the whole slice -- ten thousand messages came to
    eighty-three minutes, spent inside one ``await``. Delivery for a session is
    serialised, so that is eighty-three minutes of that session's queue held by
    one write. Six minutes is already the longest budget anything gets here (a
    flush, a bulk import); a non-final append has no claim past it, and a slice
    that cannot finish inside it is better reported unindexed -- which is what
    times out, and what tells the caller to retry -- than left swallowing the
    queue behind it. StorePipeline may reduce this further so retries share
    one record-level deadline.
    """
    return min(
        _MEMORIZE_TIMEOUT_S,
        _STORE_TIMEOUT_S + _STORE_TIMEOUT_PER_MESSAGE_S * max(0, message_count),
    )


def _not_indexed(message_count: int) -> str:
    """What a failed store says about the turn it carried.

    A slice over ``_MAX_ADD_MESSAGES`` goes out as several adds, and the ones
    sent before the failure were already accepted, so "not indexed" is only
    true of a slice that fit in one.
    """
    if message_count <= _MAX_ADD_MESSAGES:
        return "this turn was not indexed"
    batches = -(-message_count // _MAX_ADD_MESSAGES)
    return (
        f"this turn was not fully indexed: it was split into {batches} batches, "
        "and any that landed before the failure stay with EverOS"
    )


class ServiceState(Enum):
    """Whether the memory service is usable, and what would change that.

    Two axes are folded into one enum because callers only ever act on the
    combination: may I send a request, and is it worth probing again. The
    states that answer "no" to both -- ``UNCONFIGURED``, ``NO_BINARY`` and
    ``BAD_IDENTITY`` -- describe the installation and its config rather than
    the process, so no amount of probing resolves them and a stray success
    must not clear them.
    """

    UNKNOWN = "unknown"
    READY = "ready"
    STARTING = "starting"
    FAILED = "failed"
    UNRESPONSIVE = "unresponsive"
    UNCONFIGURED = "unconfigured"
    NO_BINARY = "no_binary"
    BAD_IDENTITY = "bad_identity"
    FOREIGN = "foreign"


# Probing cannot change these: they are facts about the install, not the
# process. Letting a probe promote out of them would hide a missing binary
# behind somebody else's server answering on the same port.
_TERMINAL_STATES = frozenset({ServiceState.UNCONFIGURED, ServiceState.NO_BINARY, ServiceState.BAD_IDENTITY})


#: Which of our backends are using which service, and the child we started
#: for it.
#:
#: Raven can swap a memory backend while the process runs, so two backends of
#: ours can point at one server: the one being replaced and the one replacing
#: it. The server belongs to the process that started it, but it must outlive
#: the backend that started it for as long as another of ours is still using
#: it -- stopping it early leaves the replacement pointed at a dead service,
#: and every write through it is dropped until a probe brings the server back.
#:
#: The service is therefore stopped by the LAST of our backends to let go of
#: it: the one that started it, or the one that replaced it. A service another
#: process started is never ours to stop, and the table says so by having no
#: child for it.
#:
#: The users are held weakly: a backend that is collected without being
#: stopped is gone, and a service nobody of ours is using any more must not
#: be kept alive by its own bookkeeping.
_SERVICE_USERS: dict[str, "weakref.WeakSet[EverosBackend]"] = {}
_SERVICE_CHILD: dict[str, Any] = {}

# Minimum gap between out-of-band probes. Coarse on purpose: this exists to
# stop a task per turn from piling up, not to schedule anything.
_PROBE_MIN_INTERVAL_S: float = 2.0
# How often a backend that finds nothing listening may start a server itself.
_RESPAWN_MIN_INTERVAL_S = 30.0
# How long a Windows shutdown lets the server this process started drain before
# terminating it: an extraction in flight is around twenty seconds.
_WINDOWS_SHUTDOWN_DRAIN_S = 60.0
# The measured width of each embedding pin, once per process: the probe is a
# real embedding call, and sub-agents build backends of their own.
_EMBEDDING_WIDTHS: dict[tuple[str, str], int | str | None] = {}

# States where there is no memory subsystem at all, so a write that does not
# happen loses nothing. Reporting a failure here would make the caller retry a
# write that cannot succeed and then tell an install that never configured a
# memory LLM that it dropped turns of memory it never had. BAD_IDENTITY is
# deliberately not one of these: that service works, the config is wrong, and
# the turns it refuses really are lost.
_NO_MEMORY_TO_LOSE = frozenset({ServiceState.UNCONFIGURED, ServiceState.NO_BINARY})


class _HttpEverosAdapter:
    """Adapter that talks to a remote EverOS service over HTTP.

    Endpoints (see ``everos/entrypoints/api/routes/{search,memorize}.py``).
    ``/api/v2`` is the canonical prefix as of everos 1.2.0; ``/api/v1`` still
    resolves to the same handlers but is documented as a legacy alias that a
    future major release may drop:

    - ``POST /api/v2/memory/search`` — request body ``SearchRequest``,
      response ``{request_id, data: SearchData}``.
    - ``POST /api/v2/memory/add`` — request body ``MemorizeAddRequest``,
      response ``{request_id, data: AddResponseData}``.

    The adapter constructs an :class:`httpx.AsyncClient` per-instance by
    default; tests inject a pre-built client (typically with
    ``httpx.MockTransport``) so no actual sockets open. Lifetime of an
    auto-built client is managed via :meth:`aclose` called from
    :meth:`EverosBackend.stop`.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout_s: float = _DEFAULT_HTTP_TIMEOUT_S,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s),
        )
        self._caps: dict[str, bool] | None = None

    async def aclose(self) -> None:
        """Close the underlying client if we own it. Idempotent."""
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        if self._api_key:
            return {"Authorization": f"Bearer {self._api_key}"}
        return {}

    async def _capabilities(self) -> dict[str, bool]:
        """What the server built, from ``/health``, cached for this adapter.

        everos reports ``capabilities`` as of 1.2.1. An empty mapping means the
        question could not be answered -- the server is unreachable, or predates
        the field -- and every caller must then leave the request alone: a
        ``SearchRequest`` forbids extra keys, so guessing turns a working request
        into a validation error.

        Cached because everos documents a tier change as requiring a server
        restart, and the adapter does not outlive one.
        """
        if self._caps is None:
            caps = await self._probe_capabilities()
            if not caps:
                # Not an answer, so not cached: the next call asks again rather
                # than sending untuned requests for the life of the adapter.
                return {}
            self._caps = caps
        return self._caps

    async def _probe_capabilities(self) -> dict[str, bool]:
        from raven_everos.health import HEALTH_TIMEOUT_S, parse_capabilities

        try:
            # Same headers as every other call on this client: everos ships no
            # auth today, but a deployment behind a proxy that adds it would read
            # an unauthenticated probe as a server with no capabilities.
            r = await self._client.get(
                f"{self._base_url}/health",
                headers=self._headers(),
                timeout=HEALTH_TIMEOUT_S,
            )
            r.raise_for_status()
            payload = r.json()
        except Exception as exc:
            logger.warning("everos health probe failed (%s); leaving search parameters untouched", _format_exc(exc))
            return {}
        return parse_capabilities(payload)

    async def _search_tuning(self, *, agent_id: str | None) -> dict[str, Any]:
        """Search parameters this server's capabilities call for.

        Two degradations, and the first rules out the second:

        - **No embedding.** The default HYBRID is refused outright (everos
          ``needs_embedding`` covers vector, hybrid and agentic), so recall would
          return nothing at all. KEYWORD needs neither embedding nor rerank and
          still searches the same rows, just lexically -- worse recall, but
          recall. This is what makes the embedding role genuinely optional.
        - **No rerank, agent track, HYBRID.** Agent-track HYBRID fuses
          ``agent_case`` / ``agent_skill`` through a cross-encoder; without one
          the server refuses the request. VECTOR is the dense half of that
          fusion on its own -- no rerank, no LLM call. The server's other way
          out, ``enable_llm_rerank``, reranks through the LLM and measured
          10-12 s a call with or without candidates, against a 4 s recall
          budget: a fallback that never returns in time is no fallback, and it
          billed one call per turn for nothing. Moot under KEYWORD, which needs
          neither.
        """
        caps = await self._capabilities()
        if caps.get("embed") is False:
            return {"method": "keyword"}
        if agent_id is not None and caps.get("rerank") is False:
            return {"method": "vector"}
        return {}

    async def search(
        self,
        *,
        user_id: str | None,
        agent_id: str | None,
        query: str,
        top_k: int,
    ) -> Any:
        # Wire contract is user_id XOR agent_id (everos v1 search route).
        # The server bounds top_k to 1..100 and refuses the request outside it;
        # a larger ``memory_top_k`` would otherwise mean no recall at all.
        body: dict[str, Any] = {"query": query, "top_k": max(1, min(int(top_k), 100))}
        if user_id is not None:
            body["user_id"] = user_id
            # Profiles are opt-in server-side and default off, so without this
            # every extracted user profile stays unreachable. It costs nothing
            # server-side: a direct fetch, not ranked, not counted against
            # top_k, at most one row. It is not free in the prompt — see
            # _PROFILE_MAX_CHARS. Agent owners ignore the flag, so only send
            # it for user_id.
            body["include_profile"] = True
        if agent_id is not None:
            body["agent_id"] = agent_id
        body.update(await self._search_tuning(agent_id=agent_id))
        url = f"{self._base_url}/api/v2/memory/search"
        r = await self._client.post(url, json=body, headers=self._headers())
        r.raise_for_status()
        payload = r.json() or {}
        # Server returns ``{request_id, data: {episodes, profiles, ...}}``.
        # The backend's converter only needs ``data`` — extract + jsonify.
        data = payload.get("data", {})
        return _jsonify(data)

    async def memorize(
        self,
        session_id: str,
        payload_messages: list[dict[str, Any]],
        *,
        is_final: bool = False,
        app_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        if payload_messages:
            url = f"{self._base_url}/api/v2/memory/add"
            headers = self._headers()
            for batch in _add_batches(payload_messages):
                body: dict[str, Any] = {
                    "session_id": session_id,
                    "messages": batch,
                }
                if app_id is not None:
                    body["app_id"] = app_id
                if project_id is not None:
                    body["project_id"] = project_id
                r = await self._client.post(url, json=body, headers=headers, timeout=_MEMORIZE_TIMEOUT_S)
                r.raise_for_status()
        elif not is_final:
            return
        # An empty slice with is_final is a flush-only call: everos rejects an
        # add with no messages (``MemorizeAddRequest.messages`` is min_length=1),
        # and raising there would skip the flush that was the whole point.
        if is_final:
            flush_body: dict[str, Any] = {"session_id": session_id}
            if app_id is not None:
                flush_body["app_id"] = app_id
            if project_id is not None:
                flush_body["project_id"] = project_id
            flush_url = f"{self._base_url}/api/v2/memory/flush"
            fr = await self._client.post(
                flush_url,
                json=flush_body,
                headers=self._headers(),
                timeout=_MEMORIZE_TIMEOUT_S,
            )
            fr.raise_for_status()

    async def get_session(
        self,
        session_id: str,
        *,
        user_id: str | None,
        agent_id: str | None,
    ) -> Any:
        """Everything filed under ``session_id`` for one track.

        ``/get`` with a ``session_id`` filter rather than ``/search``: there is
        no query here and nothing to rank. The endpoint takes exactly one owner
        per call, so the caller names the track.
        """
        owner_key, memory_types = ("user_id", ("episode",)) if user_id else ("agent_id", ("agent_case",))
        owner_id = user_id or agent_id
        if not owner_id:
            return None
        out: list[dict[str, Any]] = []
        for memory_type in memory_types:
            r = await self._client.post(
                f"{self._base_url}/api/v2/memory/get",
                json={
                    owner_key: owner_id,
                    "memory_type": memory_type,
                    "filters": {"session_id": session_id},
                    "page_size": _SESSION_PAGE_SIZE,
                },
                headers=self._headers(),
                timeout=_RECALL_TIMEOUT_S,
            )
            r.raise_for_status()
            data = (r.json() or {}).get("data") or {}
            for row in data.get(_SESSION_ARRAY[memory_type]) or []:
                if isinstance(row, dict):
                    out.append({**row, "_memory_type": memory_type})
        return out


# ---------------------------------------------------------------------------
# EverosBackend — host's MemoryBackend implementation
# ---------------------------------------------------------------------------


def _log_notice(text: str) -> None:
    logging.getLogger(__name__).warning(text)


# What is lost by leaving an optional role unconfigured. Stated per role rather
# than as one blanket "optional": they degrade differently, and a user deciding
# whether to configure embedding needs to know it costs semantic recall
# specifically.
_DEGRADATION_NOTE = {
    "embedding": "not configured (recall matches keywords, not meaning)",
    "rerank": "not configured (agent-track recall uses the LLM lane instead of a cross-encoder)",
    "multimodal": "not configured (images, PDFs and audio stay out of memory)",
}


def _joined(*parts: Any) -> str:
    """The given fields as one whitespace-normalised line, empties dropped.

    Deliberately uncapped. The reader is a sub-agent whose file tool already
    handles length, so trimming here would only drop the end of what the
    sub-agent concluded -- which is where a narrative keeps its findings.
    """
    return " - ".join(" ".join(str(p).split()) for p in parts if p and str(p).strip())


def _session_text(memory_type: str, row: dict[str, Any]) -> str:
    """One session row rendered as the line a reader gets.

    Which fields carry the content is EverOS's own shape, so the rendering
    lives here rather than in the host that asked: the host reads
    ``Memory.text`` and knows nothing about episodes or cases.
    """
    if memory_type == "episode":
        # ``summary`` is a hard 200-character prefix of ``episode`` (verified
        # against everos 1.2.1), so it is the fallback, never the choice:
        # taking it drops the rest of the sentence it cuts mid-word.
        return _joined(row.get("subject"), row.get("episode") or row.get("summary"))
    return _joined(row.get("task_intent"), row.get("approach"), row.get("key_insight"))


def _owner_override(metadata: dict[str, Any] | None, key: str) -> str:
    """One per-call owner id from ``store``'s metadata, in either spelling.

    The block reaches here as an agent wrote it in raven's config, which spells
    its keys in camelCase; the contract documents them in snake_case. Reading
    only one of the two made the override silently never fire for a real
    config, filing a sub-agent's memories under the host's own identity --
    which is where recall for that agent never looks.
    """
    if not metadata:
        return ""
    camel = key.split("_")[0] + "".join(w.title() for w in key.split("_")[1:])
    return str(metadata.get(key) or metadata.get(camel) or "")


class EverosBackend:
    """raven_everos's :class:`MemoryBackend` implementation."""

    def __init__(
        self,
        ctx: PluginContext,
        *,
        adapter: _Adapter | None = None,
    ) -> None:
        self._config = ctx.config
        self._services = ctx.services
        self._logger = ctx.logger
        # The host's channel for a sentence the user can act on; without one the
        # log is all there is (rpc / tui hosts read their log file).
        self.notify: Callable[[str], None] = getattr(ctx.services, "notify", None) or _log_notice
        self._agent_id: str = self._services.agent_id
        self._user_id: str = self._services.user_id
        # Which service this backend talks to. See ``_SERVICE_USERS`` for why
        # that is worth knowing.
        self._service_key = str(self._config.get("base_url") or DEFAULT_EVEROS_BASE_URL).rstrip("/")
        self._warn_stale_identity_keys()
        # Every turn, because a flush no longer costs the turn anything: the
        # write left the turn's critical path, so the minute-scale extraction
        # it triggers runs behind the answer. Batching it instead would leave
        # a session that ends before the boundary unextracted, and the turn
        # counter is per-process, so "before the boundary" includes every
        # short run.
        self._flush_every_turns: int = int(
            self._config.get("flush_every_turns", 1),
        )
        self._turn_counts: dict[str, int] = {}
        # The is_final decision made for a session's most recent turn. A
        # caller-reported retry of that same turn (metadata["attempt"] > 0)
        # reuses it instead of asking ``_turn_counts`` to advance again --
        # otherwise a retried attempt could land on the flush boundary a
        # fresh turn never reached, or a flush's 360s budget could be handed
        # to an attempt that was never meant to get it.
        self._last_is_final: dict[str, bool] = {}
        # The clock reading ``convert_messages`` stamps a row that carries no
        # timestamp with, frozen at the record's first attempt. everos builds a
        # message id out of that timestamp, so a retry that read the clock again
        # would give every unstamped row a new id, and the rows that already
        # landed would be stored a second time instead of being recognised as a
        # resend. One int per session, and only for sessions that need it.
        self._fallback_ms: dict[str, int] = {}
        # Sessions whose buffer on the server may hold content no flush has
        # confirmed. Marked before the request goes out and cleared only when a
        # flush returns, so a call that is cancelled or times out -- which is
        # what a two-second teardown budget does to a seven-second flush --
        # leaves the session marked rather than looking finished.
        self._unflushed: set[str] = set()
        self._feedback_noop_logged = False
        # An injected adapter comes from a caller supplying its own transport,
        # which is also a caller that owns whatever is on the other end: there
        # is no server for this backend to probe or spawn. Production never
        # takes this branch (``make_backend`` passes no adapter), so the state
        # machine still governs every real session.
        self._state: ServiceState = ServiceState.READY if adapter is not None else ServiceState.UNKNOWN
        # The child raven spawned, when it spawned one. Kept past the start
        # window so a later failure can ask "is it still booting or did it
        # die" instead of guessing from how long it has been.
        self._proc: Any | None = None
        self._reported: set[ServiceState] = set()
        self._probe_task: asyncio.Task | None = None
        self._last_probe_at: float = 0.0
        self._last_respawn_at = 0.0
        # Whether ``start()`` has returned. Until then the spawn is its to make.
        self._started = False
        self._store_inflight: set[asyncio.Task] = set()
        # Set once `stop` has closed the adapter. A write still on the wire then
        # fails because we shut its transport, which says nothing about the
        # service and must not be classified as if it did.
        self._stopping = False

        if adapter is not None:
            self._adapter: _Adapter | None = adapter
        else:
            self._adapter = self._make_http_adapter()

    def _make_http_adapter(self) -> _Adapter:
        """Construct an :class:`_HttpEverosAdapter` from plugin config.

        Pulls ``base_url`` / ``api_key`` / ``timeout_s`` out of
        ``ctx.config`` with documented defaults.
        """
        base_url = self._config.get("base_url") or DEFAULT_EVEROS_BASE_URL
        api_key = self._config.get("api_key")
        timeout_s = float(
            self._config.get("timeout_s", _DEFAULT_HTTP_TIMEOUT_S),
        )
        return _HttpEverosAdapter(
            base_url,
            api_key=api_key,
            timeout_s=timeout_s,
        )

    # ── Service state ───────────────────────────────────────────────

    def _apply_probe(self, result: Any) -> None:
        """Move the state to whatever the probe just proved.

        ``REFUSED`` is the only result that needs a second question. Nothing is
        listening, but that is true both of a child still binding its port and
        of one that exited a second ago, and the two want opposite responses --
        wait, or stop and report. The child's exit code separates them; there is
        no timing heuristic that does.
        """
        from raven_everos.server import ProbeVerdict

        if self._state in _TERMINAL_STATES:
            return
        if result is ProbeVerdict.OK:
            self._state = ServiceState.READY
            return
        if result is ProbeVerdict.TIMEOUT:
            self._state = ServiceState.UNRESPONSIVE
            return
        if result is ProbeVerdict.REFUSED:
            self._state = self._state_from_child()
            return
        self._state = ServiceState.UNRESPONSIVE

    def _state_from_child(self) -> ServiceState:
        """``STARTING`` or ``FAILED``, per the spawned child's exit code.

        ``None`` means no child of ours: either nothing was spawned yet, or
        another process holds the spawn lock and is starting one. Neither is a
        failure of ours to report, so both read as still starting.
        """
        if self._proc is None or self._proc.poll() is None:
            return ServiceState.STARTING
        return ServiceState.FAILED

    def _remember_child(self, proc: Any) -> None:
        """Hold the spawned child, even if the start it belongs to then fails."""
        self._proc = proc

    def _should_report(self) -> bool:
        """True once per state per session, so a warning stays a warning."""
        if self._state in self._reported:
            return False
        self._reported.add(self._state)
        return True

    def _kick_probe(self) -> None:
        """Start an out-of-band probe, if one is not already due or running.

        Fire-and-forget on purpose: the caller has already decided this turn
        has no memory, and making it wait for confirmation would reintroduce
        the stall the state machine exists to remove. The result lands in
        ``_state`` and the next call benefits.
        """
        import time as _time

        if self._state in _TERMINAL_STATES:
            return
        if self._probe_task is not None and not self._probe_task.done():
            return
        now = _time.monotonic()
        if now - self._last_probe_at < _PROBE_MIN_INTERVAL_S:
            return
        self._last_probe_at = now
        try:
            self._probe_task = asyncio.get_running_loop().create_task(self._probe_once())
        except RuntimeError:  # no running loop (sync context / teardown)
            self._probe_task = None

    async def _probe_once(self) -> None:
        from raven_everos.server import ProbeVerdict, probe_health

        base_url = self._config.get("base_url") or DEFAULT_EVEROS_BASE_URL
        result = await asyncio.to_thread(probe_health, base_url)
        self._apply_probe(result)
        # TIMEOUT as well as REFUSED: on Windows a connection to a port nobody
        # listens on can take longer to be refused than the probe waits, and
        # the verdict then reads "slow", not "gone". A server that is merely
        # slow still holds the lock, which is what ``_respawn`` checks first.
        if result in (ProbeVerdict.REFUSED, ProbeVerdict.TIMEOUT) and self._may_respawn():
            await self._respawn(base_url)

    def _may_respawn(self) -> bool:
        """Whether this backend should start a server itself, now.

        Only for a root raven owns, only from a backend built for the HTTP
        server, only when no child of ours is still running, and at most once
        per ``_RESPAWN_MIN_INTERVAL_S``. The server can be gone for reasons
        raven never sees -- an upgrade's sweep on Windows, a crash, a stop
        another process sent that finished after it gave up waiting -- and the
        only other path that starts one is ``start()``, which a running gateway
        never passes through again -- and which, until it has returned, is the
        one entitled to spawn.
        """
        from raven_everos.config import everos_owned

        if not self._started or self._stopping or not isinstance(self._adapter, _HttpEverosAdapter):
            return False
        if self._proc is not None and self._proc.poll() is None:
            return False
        if time.monotonic() - self._last_respawn_at < _RESPAWN_MIN_INTERVAL_S:
            return False
        return everos_owned()

    async def _respawn(self, base_url: str) -> None:
        from raven_everos.config import everos_root
        from raven_everos.server import ensure_everos_server, lock_holder

        self._last_respawn_at = time.monotonic()
        # A holder that refuses connections is a server still shutting down;
        # one started beside it would only die on its lock.
        if await asyncio.to_thread(lock_holder, everos_root(), with_port=False) is not None:
            return
        try:
            self._proc = await ensure_everos_server(base_url, on_proc=self._remember_child)
        except Exception as e:  # noqa: BLE001 - the state machine keeps probing
            self._state = self._state_from_child()
            self._logger.warning(
                "EverosBackend: could not restart the memory service (%s); state=%s", _format_exc(e), self._state.value
            )
            return
        self._state = ServiceState.READY
        self._logger.info("EverosBackend: memory service restarted at %s", base_url)

    def _demote_from_exception(self, exc: BaseException) -> None:
        """Classify a request failure the same way a probe would.

        A read that fails and a probe that fails are the same observation
        arriving through different doors, so they must not disagree about what
        state the service is in.
        """
        import httpx

        from raven_everos.server import ProbeVerdict

        if isinstance(exc, httpx.HTTPStatusError):
            # A status line is proof the service is up and answering; what
            # failed is this request. Demoting on it turned one unprocessable
            # payload into a dead backend for the rest of the process -- every
            # later call short-circuits on the state guard without reaching the
            # wire, so a single bad record failed every source behind it in the
            # same import. The state is left exactly as it was: a service that
            # then does go away still demotes, through timeout or refusal.
            return
        if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
            self._apply_probe(ProbeVerdict.TIMEOUT)
        elif isinstance(exc, httpx.ConnectError):
            self._apply_probe(ProbeVerdict.REFUSED)
        else:
            self._apply_probe(ProbeVerdict.ERROR)

    def _warn_stale_identity_keys(self) -> None:
        """Surface a config left over from before identity moved to the host.

        A stale value that differs from the host's is exactly the split that
        used to make every written memory unrecallable, so it must be loud
        rather than silently ignored.
        """
        for key in _STALE_IDENTITY_KEYS:
            stale = self._config.get(key)
            if stale is None:
                continue
            current = self._user_id if key == "user_id" else self._agent_id
            if stale != current:
                self._logger.warning(
                    "plugins.config['everos-memory'].%s=%r is obsolete and ignored; "
                    "the active value is memory.%s=%r. Remove the stale key.",
                    key,
                    stale,
                    "userId" if key == "user_id" else "agentId",
                    current,
                )

    def _validate_identity(self) -> None:
        # Name the on-disk camelCase key, not the Python attribute: the message
        # has to be greppable in the user's config.json.
        for key, value in (("userId", self._user_id), ("agentId", self._agent_id)):
            if value in _PATH_TRAVERSAL_IDS or not _PATH_SAFE_ID_RE.match(value):
                raise ValueError(
                    f"memory.{key}={value!r} is not accepted by EverOS: it becomes a "
                    f"directory segment on the write path, so it must match "
                    f"{_PATH_SAFE_ID_RE.pattern} and must not be '.' or '..'."
                )

    # ── Lifecycle ───────────────────────────────────────────────────

    @property
    def state(self) -> "ServiceState":
        """Whether this backend is usable, and what would change that.

        Public because a host decides what to do about a backend that is not
        ready -- the importer refuses to write into one -- and that decision
        cannot be read off the Protocol.
        """
        return self._state

    async def start(self) -> None:
        # The self-heal in ``_probe_once`` waits for this to return. A turn
        # arriving while the roles are still being measured finds nothing
        # listening; a server it started would leave the one this method then
        # starts to die on the OME lock -- "exited with code 1" for a service
        # that was up and serving.
        try:
            await self._start()
            self._join_service_users()
        finally:
            self._started = True

    def _join_service_users(self) -> None:
        """Record that this backend is one of ours using the service.

        The one that started the server owns the child process; another of
        ours that found it already running only borrows it. Both are listed,
        because the server is stopped by the last of them to leave.
        """
        _SERVICE_USERS.setdefault(self._service_key, weakref.WeakSet()).add(self)
        if self._proc is not None:
            _SERVICE_CHILD[self._service_key] = self._proc

    def _leave_service(self) -> Any:
        """Let go of the service; return the child to stop, if we are the last.

        ``None`` means the service is not ours to stop right now: another of
        our backends is still using it (a live memory-backend swap puts two
        of ours on one server), or another process started it and owns it.
        """
        users = _SERVICE_USERS.get(self._service_key)
        if users is None:
            # Never registered -- a backend that never started. Only the child
            # this object spawned is ours to stop.
            return self._proc
        users.discard(self)
        if users:
            # Somebody else of ours is still using the service, so it has to
            # outlive us: stopping it here would leave the replacement
            # pointed at a dead server. A live child of ours -- one our probe
            # respawned after the recorded one died -- is handed to whoever
            # leaves last, or nobody would stop it.
            if self._proc is not None and self._proc.poll() is None:
                _SERVICE_CHILD[self._service_key] = self._proc
            return None
        _SERVICE_USERS.pop(self._service_key, None)
        # The child to stop is the live one: this backend's own, or the one
        # another of ours started (or respawned) and left behind -- this is the
        # last user either way. A dead handle stops nothing.
        recorded = _SERVICE_CHILD.pop(self._service_key, None)
        for child in (self._proc, recorded):
            if child is not None and child.poll() is None:
                return child
        return self._proc if self._proc is not None else recorded

    async def _start(self) -> None:
        try:
            self._validate_identity()
        except ValueError as e:
            # Caught here rather than left to the callers: all four of them fold
            # it into ``logger.exception``, and a one-shot CLI run writes no log
            # file, so the one message that names the key to edit reached nobody.
            # Leaving ``_state`` unset was the other half -- ``store`` then filed
            # a config error under the dropped-write counter and told the user
            # the service was unavailable, which sent them to a server that was
            # never broken.

            self._state = ServiceState.BAD_IDENTITY
            self.notify(
                f"Long-term memory is off: {e}\n"
                "Fix memory.userId / memory.agentId in your config.json, "
                "then start a new session."
            )
            return

        # Deferred from construction (make_backend) so that building a
        # backend to ask health() -- raven doctor's path -- stays read-only.
        # Runs here, once identity is known good, on every start path.
        from raven_everos.config import (
            bind_roles_here,
            configure_everos_env,
            ensure_everos_home,
            everos_owned,
            everos_root,
        )

        root = everos_root()
        # Before anything reads a pin. An install upgrading into this still has
        # its four roles in everos.toml, and raven no longer reads that file for
        # them -- so without this the environment sent to the service blanks all
        # four and long-term memory stops. Scheduled here rather than in raven's
        # config migrations because the host may know this plugin only through
        # the plugin contract; idempotent, so every later start pays nothing.
        from raven_everos.config import migrate_roles

        for notice in await asyncio.to_thread(migrate_roles):
            self.notify(notice)
        configure_everos_env(root)
        # All four roles, into this process as well as into any child. The
        # in-process half is what `understand_media` reads: multimodal runs here,
        # through EverOS's cached settings, so a role bound only for the spawn
        # was one that tool could not use.
        if everos_owned():
            # Measured before the roles are bound anywhere: a pin narrower than
            # the index would fail every store and search once the server is
            # up, and here raven can still choose not to hand it over.
            await asyncio.to_thread(self._withhold_an_embedding_that_cannot_serve)
        bound = bind_roles_here()
        self._logger.info("EverosBackend: bound %d EverOS role variables from raven's config", len(bound))
        # See tools.py: a root the user manages is read-only, template files
        # included.
        if everos_owned():
            ensure_everos_home(root)

        self._logger.info(
            "EverosBackend.start (adapter=%s)",
            type(self._adapter).__name__,
        )
        if isinstance(self._adapter, _HttpEverosAdapter):
            from raven_everos.server import (
                EverosBinaryMissingError,
                EverosNotConfiguredError,
                EverosStillStartingError,
                ensure_everos_server,
            )

            base_url = self._config.get("base_url") or DEFAULT_EVEROS_BASE_URL

            if not everos_owned():
                # A root the user manages: connect if a server is up, never start
                # one. Starting it would take the OME jobstore lock exclusively,
                # which is theirs to grant, not raven's to assume.
                from raven_everos.server import ProbeVerdict, probe_health

                if await asyncio.to_thread(probe_health, base_url) is ProbeVerdict.OK:
                    self._state = ServiceState.READY
                    # Say what it can actually do, exactly as the owned path
                    # does. The argument for the warning is stronger here, not
                    # weaker: raven cannot repair someone else's embedding
                    # config, so telling them is the only move it has.
                    await asyncio.to_thread(self._warn_if_recall_cannot_work, base_url)
                    return
                # FOREIGN, not NoOp: raven still must not start this server, but
                # the user may start it themselves mid-session, and the probe
                # that notices needs an adapter left to use.
                self._state = ServiceState.FOREIGN
                self.notify(
                    f"Long-term memory is off: the EverOS you manage is not running at {base_url}.\n"
                    "Start it yourself and Raven will use it; Raven does not start or stop it."
                )
                return

            try:
                # Narrate only a real wait. ``on_wait`` does not fire when a
                # server is already answering, which is the common case -- a line
                # there would be noise on every single session, and a healthy
                # start is meant to be silent.
                # on_proc rather than the return value: when the child dies on
                # startup the call raises, and an assignment from its result
                # never happens -- leaving the handler unable to tell a dead
                # child from one still booting.
                self._proc = await ensure_everos_server(
                    base_url,
                    on_wait=lambda: self.notify("Starting memory service..."),
                    on_proc=self._remember_child,
                )
                self._state = ServiceState.READY
            except EverosNotConfiguredError:
                # Reachable out of the box: memory.backend defaults to "everos"
                # while the shipped everos.toml has an empty [llm] api_key. The
                # user can act on this, so say it here rather than only in the
                # log the caller writes.
                self._state = ServiceState.UNCONFIGURED
                self.notify("Long-term memory is off: its LLM is not configured.\nRun `raven onboard` to set it up.")
                return
            except EverosBinaryMissingError as e:
                # An install problem, not a startup problem: no probe and no
                # retry can resolve it, so it must not be filed with the states
                # that keep trying.
                self._state = ServiceState.NO_BINARY
                self.notify(f"Long-term memory is off: {e}\nInstall the everos CLI, then start a new session.")
                return
            except EverosStillStartingError as e:
                # Up and still booting: a server rebuilding its index over a
                # large store after an upgrade outruns the start budget every
                # time. A wait, not an outage -- the probe attaches to it on the
                # first memory call after it answers.
                self._state = self._state_from_child()
                self._logger.warning("EverosBackend: %s", e)
                self.notify(
                    f"{e}\nRaven attaches to it as soon as it answers; until then this session runs "
                    "without long-term memory."
                )
                return
            except Exception as e:
                # Not raised on: the session continues without memory, and the
                # state machine keeps probing in case the server comes up. The
                # old ``raise`` cost the caller a traceback for a degradation it
                # already handles.
                self._state = self._state_from_child()
                self._logger.error(
                    "EverosBackend: failed to start EverOS server (%s); state=%s",
                    _format_exc(e),
                    self._state.value,
                )
                self.notify(
                    f"Memory service unavailable: {e}\n"
                    "This session starts without long-term memory; Raven retries in the background."
                )
                return
            # Off-thread: the probe and the config read below are both blocking
            # IO, and start() runs on the loop every session begins on.
            await asyncio.to_thread(self._warn_if_recall_cannot_work, base_url)

    def _withhold_an_embedding_that_cannot_serve(self) -> None:
        """Keep an embedding pin that cannot serve the index out of the spawn.

        The write-time check covers a pin written through raven; this covers a
        pin that reached the file around it -- written before memory was on,
        unreachable when it was saved, edited by hand. Without the role EverOS
        runs keyword recall and keeps storing; with it, every store and search
        answers 500 and nothing on the page says why (a real install ran that
        way for weeks). Measured once per pin per process, said once.
        """
        from raven.config.update import REQUIRED_EMBEDDING_DIMENSIONS, configured_embedding_width
        from raven_everos.config import release_role, role_pin, withhold_role

        pin = role_pin("embedding")
        if pin is None:
            release_role("embedding")
            return
        first = pin not in _EMBEDDING_WIDTHS
        if first:
            _EMBEDDING_WIDTHS[pin] = configured_embedding_width()
        width = _EMBEDDING_WIDTHS[pin]
        if isinstance(width, int) and width < REQUIRED_EMBEDDING_DIMENSIONS:
            withhold_role("embedding", pin)
            if first:
                self.notify(
                    f"The embedding model in your settings ({pin[0]}) returns {width}-dimension vectors and the "
                    f"memory index is {REQUIRED_EMBEDDING_DIMENSIONS} wide, so it is not in use: recall falls back "
                    "to keyword matching and memories are still stored.\n"
                    f"Pick a model that returns {REQUIRED_EMBEDDING_DIMENSIONS} dimensions under Settings."
                )
            return
        release_role("embedding")

    def _warn_unowned_recall(self, base_url: str, report: Any) -> None:
        """Say what a server the user runs cannot do, on its own authority.

        No log path in the message: the log raven knows about is the one it
        writes for servers it starts, and this is not one of those. Silence
        from a server too old to report capabilities stays silence rather than
        becoming a verdict.
        """
        if not report.reports_capabilities or report.available("embedding") is not False:
            return
        self.notify(
            "The EverOS you run is up but embedding is unavailable: recall falls back "
            "to keyword matching.\n"
            "Memories are still stored. Fix the embedding provider in that server's own\n"
            "config and restart it -- Raven follows along."
        )

    def _warn_if_recall_cannot_work(self, base_url: str) -> None:
        """Say out loud when the server is up but recall is not what it should be.

        A running server no longer implies a fully working one: everos 1.2.1 boots
        with ``[llm]`` alone. What is left is real but weaker, and the log saying
        so is file-only at runtime, so the difference looks like an agent that is
        merely vague rather than one running on a lesser search -- the hardest
        kind of fault to attribute. ``raven doctor`` can find it, but only if the
        user thinks to ask; this is on the path every session already takes.

        Only what was configured and could not be built is worth saying: a role
        the user never configured is a choice they already know about, and
        repeating it every start would be noise.
        """
        from raven_everos.config import everos_owned
        from raven_everos.health import probe_capabilities

        report = probe_capabilities(base_url)
        if not everos_owned():
            # Their server, so the local toml is not evidence about it: no root
            # is recorded, and everos_role_configured would read the fallback
            # one -- the fabricated root doctor was fixed to stop trusting. It
            # usually does not exist, so the gate read False and this warning,
            # the only move raven has left on this path, never fired at all.
            self._warn_unowned_recall(base_url, report)
            return
        from raven_everos.config import everos_role_configured, withheld_roles

        if "embedding" in withheld_roles():
            # Said already, with the reason, by the check that withheld it.
            return
        if not (everos_role_configured("embedding") and report.available("embedding") is False):
            return
        from raven_everos.server import server_log_path

        self.notify(
            "EverOS is running but embedding is unavailable: recall falls back to "
            "keyword matching.\n"
            f"Memories are still stored. Check {server_log_path()}, fix the provider, "
            "then run `everos cascade backfill` to give existing rows their vectors."
        )

    async def stop(self) -> None:
        self._logger.info("EverosBackend.stop")
        self._stopping = True
        if self._probe_task is not None and not self._probe_task.done():
            self._probe_task.cancel()
        # Reporting a dropped write to the user is the AgentLoop's job now
        # (its ``_store_dropped`` is the only count that survives a retry
        # succeeding) -- this backend only still flushes what it buffered.
        await self._flush_unflushed_sessions()
        # The service, if it is ours to stop: the last of our backends using it
        # stops it, and a service another of ours is still using is left
        # running. See ``_SERVICE_USERS``.
        child = self._leave_service()
        if child is not None and sys.platform == "win32" and child.poll() is None:
            from raven_everos.config import everos_owned

            if everos_owned():
                from raven_everos.server import stop_pid

                # On Windows the server lives with the process that started it.
                # An upgrade replaces this environment's executables the moment
                # this process exits, and a server left running would either
                # block that or be terminated mid-write by the helper's sweep.
                # Ctrl-Break reaches our own child, so it drains first.
                outcome = await asyncio.to_thread(
                    stop_pid, child.pid, timeout=_WINDOWS_SHUTDOWN_DRAIN_S, grace=_WINDOWS_SHUTDOWN_DRAIN_S
                )
                self._logger.info("EverosBackend: stopped the memory service this process started (%s)", outcome.value)
        aclose = getattr(self._adapter, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception as e:
                self._logger.warning(
                    "EverosBackend: adapter.aclose failed: %s",
                    _format_exc(e),
                )

    async def health(self) -> BackendHealth:
        """What ``raven doctor`` prints and what ``raven import`` gates on.

        Callable before ``start``: doctor asks an instance it never started, so
        nothing here may read the state machine. What the server says about
        itself is the only source for a root the user runs -- no root is
        recorded for one, and its ``everos.toml`` is not Raven's to read.
        """
        from raven_everos.config import (
            everos_owned,
            everos_role_configured,
            everos_root,
            everos_toml_role_notes,
        )
        from raven_everos.health import (
            DEGRADING_SECTIONS,
            REQUIRED_SECTIONS,
            base_url_from_slice,
            probe_capabilities,
        )
        from raven_everos.server import server_log_path

        try:
            self._validate_identity()
        except ValueError as e:
            return BackendHealth(
                ready=False,
                checks=[HealthCheck("identity", "missing", f"{e} Fix memory.userId / memory.agentId in config.json.")],
            )

        checks: list[HealthCheck] = []
        owned = everos_owned()
        base_url = base_url_from_slice(self._config)
        if owned:
            checks.append(HealthCheck("memories", "ok", str(everos_root())))
        else:
            checks.append(
                HealthCheck(
                    "memories",
                    "ok",
                    "managed by you; Raven reads at the address below and never writes, starts or stops it",
                )
            )
        checks.append(HealthCheck("address", "ok", base_url))
        # What everos.toml still says about the four roles. Reported from here
        # rather than from doctor: reading that file and knowing which root is
        # raven's are both this plugin's to answer, and the host may know it only
        # through the backend contract.
        for note in everos_toml_role_notes():
            checks.append(HealthCheck("everos.toml", "ok", note))

        report = await asyncio.to_thread(probe_capabilities, base_url)
        sections = (*REQUIRED_SECTIONS, *DEGRADING_SECTIONS)
        if owned:
            configured = [s for s in sections if everos_role_configured(s)]
        else:
            configured = [s for s in sections if report.available(s) is not None]

        if not report.reachable:
            hint = "not running (starts on demand)" if owned else "not running; start it yourself and Raven follows"
            checks.append(HealthCheck("server", "ok", hint))
            if configured:
                checks.append(HealthCheck("configured", "ok", ", ".join(configured)))
            return BackendHealth(ready=False, checks=checks)

        checks.append(HealthCheck("server", "ok", "running"))
        if not report.reports_capabilities:
            checks.append(HealthCheck("capabilities", "ok", "not reported by this server (everos < 1.2.1)"))
            if configured:
                checks.append(HealthCheck("configured", "ok", ", ".join(configured)))
            return BackendHealth(ready=True, checks=checks)

        ready = True
        for section in sections:
            if section not in configured:
                if not owned:
                    # Their server said nothing about this role and their toml is
                    # not ours to read, so there is no evidence either way --
                    # reporting it as unconfigured invents one.
                    continue
                status: HealthStatus = "degraded" if section in DEGRADING_SECTIONS else "missing"
                checks.append(HealthCheck(section, status, _DEGRADATION_NOTE.get(section, "not configured")))
                ready = ready and section not in REQUIRED_SECTIONS
                continue
            built = report.available(section)
            if built is True:
                checks.append(HealthCheck(section, "ok"))
            elif built is False and section in REQUIRED_SECTIONS:
                ready = False
                checks.append(
                    HealthCheck(
                        section, "missing", f"configured, but the server could not build it. Check {server_log_path()}"
                    )
                )
            elif built is False:
                checks.append(
                    HealthCheck(
                        section,
                        "degraded",
                        f"configured, but the server could not build it; memory runs degraded. Check {server_log_path()}",
                    )
                )
            else:
                checks.append(HealthCheck(section, "ok", "not reported"))
        return BackendHealth(ready=ready, checks=checks)

    async def _flush_unflushed_sessions(self) -> None:
        """Give every session with unextracted content one last flush.

        Only a flush makes EverOS extract, so a session whose content reached
        the server buffer without one leaves that content there with no
        extraction ever triggered. Which sessions those are is read from what
        a flush actually confirmed, not from where the turn counter says the
        boundary should have fallen: a flush that was cancelled mid-flight --
        a seven-second request against a two-second teardown budget -- leaves
        the counter looking finished while the buffer is not.
        """
        if self._adapter is None or self._state is not ServiceState.READY:
            return
        pending = sorted(self._unflushed)
        if not pending:
            return

        async def _sweep() -> None:
            while pending:
                session_id = pending[0]
                try:
                    await self._adapter.memorize(session_id, [], is_final=True)
                    self._unflushed.discard(session_id)
                except Exception as e:
                    self._logger.warning(
                        "EverosBackend.stop: final flush failed for session %s: %s",
                        session_id,
                        _format_exc(e),
                    )
                pending.pop(0)

        try:
            await asyncio.wait_for(_sweep(), timeout=_SHUTDOWN_FLUSH_BUDGET_S)
        except asyncio.TimeoutError:
            self._logger.warning(
                "EverosBackend.stop: final-flush sweep hit its %ss budget with %d session(s) still unflushed: %s",
                _SHUTDOWN_FLUSH_BUDGET_S,
                len(pending),
                pending,
            )

    # ── MemoryBackend Protocol ─────────────────────────────────────

    async def recall(
        self,
        query: str,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        top_k: int,
    ) -> list[Memory]:
        """Semantic recall via EverOS, scoped to one track.

        ``user_id`` set → everos ``user_id`` → episodes + profiles.
        ``agent_id`` set → everos ``agent_id`` → cases + skills.
        Exactly one must be set (XOR); neither or both → warn + empty.

        Adapter exceptions are caught and logged so a transient EverOS
        failure doesn't cascade into the AgentLoop turn pipeline.
        """
        if not query.strip():
            return []  # the server refuses an empty query; an attachment-only turn has nothing to ask
        if (user_id is None) == (agent_id is None):
            self._logger.warning(
                "EverosBackend.recall: expected exactly one of user_id / "
                "agent_id (got user_id=%r, agent_id=%r); returning empty",
                user_id,
                agent_id,
            )
            return []
        owner_type: _OwnerType = "user" if user_id is not None else "agent"
        if self._adapter is None:
            return []  # adapter still building (start() not finished); degrade to no hits
        if self._state is not ServiceState.READY:
            # Nothing to wait for and nothing to pay: the turn gets no memory,
            # and a probe goes out of band so the next turn might. This is what
            # replaces swapping in a no-op adapter, which ended the session's
            # chance of recovering the moment one start failed.
            self._kick_probe()
            return []
        try:
            data = await asyncio.wait_for(
                self._adapter.search(
                    user_id=user_id,
                    agent_id=agent_id,
                    query=query,
                    top_k=top_k,
                ),
                timeout=_RECALL_TIMEOUT_S,
            )
        except (Exception, asyncio.TimeoutError) as e:
            self._demote_from_exception(e)
            self._logger.warning(
                "EverosBackend.recall failed (%s); state=%s; returning empty",
                _format_exc(e),
                self._state.value,
            )
            return []
        if data is None:
            return []
        # The profile row rides outside the server's top_k; the contract bound
        # applies to the whole list, after sorting.
        return self._search_data_to_memories(data, owner_type)[:top_k]

    def _fallback_timestamp(self, session_id: str, attempt: int) -> int:
        """The clock reading a row with no timestamp is stamped with.

        Frozen at the record's first attempt and handed to every retry of it.
        everos builds a message id out of the timestamp, so a retry that read
        the clock again would give each unstamped row a new millisecond, a new
        id, and ``merge_dedupe_sort`` would keep both the copy that already
        landed and the copy the retry sent -- a partially failed write stored
        twice. Measured before this: a first chunk that landed and the retry's
        same chunk shared no id at all, 23 ms apart.

        Only rows without a timestamp need it, and every row AgentLoop and the
        importer save carries one, so this is the fallback caller's problem
        only. An attempt that finds no frozen reading (a retry after a restart)
        reads the clock, which is the best that is left.
        """
        if attempt == 0 or session_id not in self._fallback_ms:
            self._fallback_ms[session_id] = int(time.time() * 1000)
        return self._fallback_ms[session_id]

    async def store(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        *,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Forward a turn's messages to EverOS for indexing.

        Returns whether the slice landed. A caller that cannot act on the answer
        is free to discard it -- the protocol is still fire-and-forget per call
        -- but one whose resume state marks a source done needs to know, or a
        dropped write erases the only record that the source is still pending.

        EverOS partitions internally by message sender (user-track vs
        agent-track); we don't need to specify ``owner_type`` here. We
        do need to convert from the host's
        ``{"role", "content", ...}`` shape to EverOS's
        ``MessageItemDTO`` shape (``sender_id`` + ``timestamp`` are
        required there, optional here).

        System messages are dropped — EverOS only accepts
        user/assistant/tool. Empty-text messages and empty payloads
        skip the adapter call entirely.
        """
        if not messages:
            return True
        # Which attempt this is decides two things below: whether the turn
        # counter advances, and which clock reading a row with no timestamp is
        # stamped with. It is the caller's count for this exact record, so it
        # reads the same before the conversion as after.
        attempt = int(metadata.get("attempt", 0)) if metadata else 0
        # Per-call owners when the caller named them: the host writes on
        # behalf of a sub-agent that ran elsewhere, and the content is that
        # agent's. Filing it under this backend's own identity would put it
        # where recall for that agent never looks. The default identity is
        # untouched -- this is an override for one call, not a second source.
        payload = self._convert_messages(
            messages,
            agent_id=_owner_override(metadata, "agent_id") or self._agent_id,
            user_id=_owner_override(metadata, "user_id") or self._user_id,
            fallback_ts=self._fallback_timestamp(session_id, attempt),
        )
        if not payload:
            # Nothing to write is not a failed write: the conversion drops
            # system messages, and a slice that is empty afterwards must not
            # be reported as a source that needs retrying.
            return True
        if self._adapter is None:
            return False
        if self._state in _NO_MEMORY_TO_LOSE:
            # Not a failed write: there is no memory service to fail. Saying
            # otherwise makes the AgentLoop retry for a minute per turn and
            # then announce lost turns to an install that never had any.
            return True
        if self._state is not ServiceState.READY:
            self._kick_probe()
            return False
        if metadata and metadata.get("flush"):
            # The caller is handing over a conversation that has already
            # ended and will read the result back now. Waiting for the turn
            # counter would wait for a turn that never comes.
            is_final = True
        elif metadata and "is_final" in metadata:
            is_final = bool(metadata["is_final"])
        else:
            # ``attempt`` is the caller's own retry count for this exact
            # record (0 on the first try), read above. Only the first attempt
            # advances the turn counter and decides is_final; a retry reuses
            # that decision instead of asking the counter to advance again --
            # otherwise a record stuck retrying could cross the flush
            # boundary (or land on it) on an attempt a fresh turn never
            # would have reached, drifting the flush cadence and handing a
            # plain retry the 360s extraction budget meant for one flush.
            if attempt == 0 or session_id not in self._last_is_final:
                n = self._turn_counts.get(session_id, 0) + 1
                self._turn_counts[session_id] = n
                is_final = self._flush_every_turns > 0 and n % self._flush_every_turns == 0
                self._last_is_final[session_id] = is_final
            else:
                is_final = self._last_is_final[session_id]

        # A per-turn append must not hold a turn open; a final flush is the call
        # that makes EverOS extract, which is what the six-minute budget was
        # sized for. One number for both silently overrode the other. A bulk
        # write is neither a turn nor a flush: nothing waits on it, and EverOS
        # extracts on the add itself, so it takes the extraction budget outright.
        bulk = bool(metadata and metadata.get("bulk"))
        budget = _MEMORIZE_TIMEOUT_S if is_final or bulk else _store_budget(len(payload))
        remaining_budget = metadata.get("timeout_s") if metadata else None
        if remaining_budget is not None:
            budget = min(budget, max(0.0, float(remaining_budget)))
        # Marked before the call, not after: if this is cancelled mid-flight
        # the add may already have landed, and the safe direction is one
        # redundant flush rather than content that is never extracted.
        self._unflushed.add(session_id)
        try:
            await asyncio.wait_for(
                self._adapter.memorize(
                    session_id,
                    payload,
                    is_final=is_final,
                    app_id=metadata.get("app_id") if metadata else None,
                    project_id=metadata.get("project_id") if metadata else None,
                ),
                timeout=budget,
            )
        except asyncio.TimeoutError:
            # Deliberately not a demotion: an extraction that outran its budget
            # is slow, not absent, and demoting would drop the next write too --
            # turning one slow batch into the loss of the batch behind it.
            self._logger.warning(
                "EverosBackend.store timed out after %ss; %s",
                budget,
                _not_indexed(len(payload)),
            )
            return False
        except Exception as e:
            if self._stopping:
                # Our own teardown closed the transport out from under a write
                # that was still on the wire. The loss is still reported -- the
                # False return is what StorePipeline counts -- but the service
                # was never asked to answer for it, and demoting here would
                # blame it for our exit, leaving the next session to open
                # against a state this process invented.
                self._logger.info(
                    "EverosBackend.store abandoned at shutdown (%s); %s",
                    _format_exc(e),
                    _not_indexed(len(payload)),
                )
                return False
            self._demote_from_exception(e)
            self._logger.warning(
                "EverosBackend.store failed (%s); state=%s; %s",
                _format_exc(e),
                self._state.value,
                _not_indexed(len(payload)),
            )
            return False
        if is_final:
            self._unflushed.discard(session_id)
        return True

    async def recall_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
    ) -> list[Memory]:
        """Everything EverOS holds under ``session_id`` for one track.

        Raises nothing: a caller asking what a finished sub-agent left behind
        is writing an audit trail, and an unreachable service means "nothing to
        report", not a failed run. Degrades the same way :meth:`recall` does --
        empty, with a probe kicked so the next look might answer.
        """
        if (user_id is None) == (agent_id is None):
            self._logger.warning(
                "recall_session needs exactly one of user_id / agent_id (got user_id=%r, agent_id=%r)",
                user_id,
                agent_id,
            )
            return []
        if self._adapter is None:
            return []
        if self._state is not ServiceState.READY:
            self._kick_probe()
            return []
        try:
            rows = await self._adapter.get_session(session_id, user_id=user_id, agent_id=agent_id)
        except Exception as e:  # noqa: BLE001 - an audit trail must not fail a run
            self._demote_from_exception(e)
            self._logger.warning(
                "EverosBackend.recall_session failed (%s); state=%s; returning empty",
                _format_exc(e),
                self._state.value,
            )
            return []
        out: list[Memory] = []
        for row in rows or []:
            memory_type = str(row.get("_memory_type") or "")
            text = _session_text(memory_type, row)
            if text:
                out.append(
                    Memory(
                        text=text,
                        metadata={"id": row.get("id", ""), "type": memory_type, "session_id": session_id},
                    )
                )
        return out

    async def delete(self, memory_id: str, *, kind: str | None = None) -> bool:
        """Remove one memory the way EverOS itself removes one.

        Markdown is EverOS's source of truth and LanceDB under ``.index/`` is
        derived from it -- cascade rebuilds a row from the file whenever the
        file changes. Deleting the row alone therefore un-deletes itself: the
        next append to that day's log re-embeds every entry the file still
        carries, including the one a person asked to forget, and the text was
        never gone from disk in the first place.

        So only actions EverOS already performs are used here, and only the
        kinds it performs them for:

        ``episode``     the frontmatter's ``deprecated_entries`` map, which is
                        how Reflection retires a merged episode. Search filters
                        ``deprecated_by IS NULL``, and cascade re-applies the
                        map on every sync, so the entry stays gone across
                        rebuilds.
        ``agent_skill`` ``AgentSkillWriter.delete_skill``, the one destructive
                        operation that writer has.

        ``profile`` and ``agent_case`` return ``False``: EverOS has no
        entry-level writer for a case log and no deletion at all for a
        profile. Inventing one here would mean this adapter owning a file
        format EverOS does not expose, which is how the derived-index bug
        above was written in the first place.
        """
        if not memory_id:
            return False
        try:
            if kind == "episode":
                return await self._deprecate_episode(memory_id)
            if kind == "agent_skill":
                return await self._delete_agent_skill(memory_id)
        except Exception as e:  # noqa: BLE001 - a failed delete is reported, not raised at a button
            self._logger.warning(
                "EverosBackend.delete(%s, kind=%s) failed: %s",
                memory_id,
                kind,
                _format_exc(e),
            )
            return False
        return False

    async def _deprecate_episode(self, memory_id: str) -> bool:
        """Mark one episode entry deprecated in the md file that owns it."""
        from everos.infra.persistence import MemoryRoot
        from everos.infra.persistence.markdown import EpisodeWriter

        row = await _derived_index_repositories().episode.get_by_id(memory_id)
        md_path = getattr(row, "md_path", None) if row else None
        entry_id = getattr(row, "entry_id", None) if row else None
        if not (md_path and entry_id):
            return False
        root = MemoryRoot.resolve()
        await EpisodeWriter(root).patch_frontmatter(
            root.root / md_path,
            {"deprecated_entries": {entry_id: _DELETED_BY}},
        )
        return True

    async def _delete_agent_skill(self, memory_id: str) -> bool:
        """Remove the skill directory the row names."""
        from everos.infra.persistence import MemoryRoot
        from everos.infra.persistence.markdown import AgentSkillWriter

        row = await _derived_index_repositories().agent_skill.get_by_id(memory_id)
        owner_id = getattr(row, "owner_id", None) if row else None
        name = getattr(row, "name", None) if row else None
        if not (owner_id and name):
            return False
        return bool(await AgentSkillWriter(MemoryRoot.resolve()).delete_skill(owner_id, name))

    async def feedback(self, signals: dict[str, Any]) -> None:
        """Deliberate no-op pending an upstream everos feedback sink.

        The host already collects ``skill_usage`` signals (which everos
        skills were injected / used in a turn) and dispatches them here.
        everos 1.2.3's HTTP surface still exposes no endpoint to consume
        them — its routes are get / health / knowledge / memorize /
        metrics / ome / search, and ``agent_skill.confidence`` lives in
        the persistence internals with no service-level write path — so
        signals are dropped until everos grows one. The method stays on the Protocol because it is
        a valid optional capability and the host plumbing is in place;
        this is not dead code.

        Logged once at INFO so the pending wiring stays visible without
        flooding the per-turn after-turn pipeline.
        """
        if not self._feedback_noop_logged:
            self._feedback_noop_logged = True
            self._logger.info(
                "EverosBackend.feedback: no everos sink yet; skill_usage "
                "signals dropped (keys=%s). Logged once per backend.",
                sorted(signals.keys()),
            )
        else:
            self._logger.debug(
                "EverosBackend.feedback no-op (keys=%s)",
                sorted(signals.keys()),
            )

    # ── Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _search_data_to_memories(
        data: Any,
        owner_type: _OwnerType,
    ) -> list[Memory]:
        """Flatten EverOS's typed result envelope into ``list[Memory]``.

        The host doesn't read backend-specific shapes — everything the
        prompt sees comes from ``Memory.text``. Per-row metadata (ids,
        confidence, source type) is preserved in ``Memory.metadata``
        so debug overlays / future telemetry can attribute.
        """
        out: list[Memory] = []
        if owner_type == "user":
            for ep in getattr(data, "episodes", None) or []:
                text = getattr(ep, "summary", "") or getattr(ep, "episode", "") or ""
                out.append(
                    Memory(
                        text=text,
                        score=float(getattr(ep, "score", 0.0) or 0.0),
                        metadata={
                            "id": ep.id,
                            "session_id": getattr(ep, "session_id", None),
                            "type": "episode",
                            "owner_type": "user",
                        },
                    )
                )
            for prof in getattr(data, "profiles", None) or []:
                out.append(
                    Memory(
                        text=_flatten_profile(prof.profile_data),
                        score=float(getattr(prof, "score", None) or 1.0),
                        metadata={
                            "id": prof.id,
                            "type": "profile",
                            "owner_type": "user",
                        },
                    )
                )
        else:  # agent
            for skill in getattr(data, "agent_skills", None) or []:
                out.append(
                    Memory(
                        text=getattr(skill, "content", "") or "",
                        score=float(getattr(skill, "score", 0.0) or 0.0),
                        metadata={
                            "id": skill.id,
                            "name": getattr(skill, "name", ""),
                            "type": "skill",
                            "owner_type": "agent",
                            "confidence": getattr(skill, "confidence", None),
                        },
                    )
                )
            for case in getattr(data, "agent_cases", None) or []:
                # A case is only reusable if the reader sees how it was done:
                # intent names the task, approach is the method, key_insight is
                # the conclusion. Intent stays first because the skill router
                # takes this text's first line as the hit's display name.
                text = "\n\n".join(
                    part
                    for field in ("task_intent", "approach", "key_insight")
                    if (part := (getattr(case, field, "") or "").strip())
                )
                out.append(
                    Memory(
                        text=text,
                        score=float(getattr(case, "score", 0.0) or 0.0),
                        metadata={
                            "id": case.id,
                            "type": "case",
                            "owner_type": "agent",
                        },
                    )
                )
        out.sort(key=lambda m: m.score, reverse=True)
        return out

    @staticmethod
    def _convert_messages(
        messages: list[dict[str, Any]],
        *,
        agent_id: str,
        user_id: str = "default",
        fallback_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        return convert_messages(messages, agent_id=agent_id, user_id=user_id, fallback_ts=fallback_ts)


def as_ms_epoch(value: Any) -> int | None:
    """A message's timestamp as everos's DTO wants it, or ``None`` if unreadable.

    Public because ``subagent_memory`` needs it too, for the same reason
    ``convert_messages`` is: reaching across a module boundary for a private
    helper would work and would be the wrong shape.

    Accepts the three spellings that reach here: a ms-epoch int, a seconds-epoch
    int, and an ISO 8601 string (which is what ``instance_log.build_turn``
    stamps rows with). The seconds/ms split is by magnitude -- a seconds value
    stays below the threshold until the year 5138, and a ms value clears it
    only once the date reaches 1973-03-03.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            return None
        return int(number * 1000) if number < 100_000_000_000 else int(number)
    if isinstance(value, str):
        try:
            ms = int(datetime.fromisoformat(value).timestamp() * 1000)
        except ValueError:
            return None
        return ms if ms > 0 else None
    return None


def convert_messages(
    messages: list[dict[str, Any]],
    *,
    agent_id: str,
    user_id: str = "default",
    fallback_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Adapt raven AgentLoop messages into EverOS's MessageItemDTO shape.

    AgentLoop: ``{"role", "content", ...}`` with role ∈ {"system",
    "user", "assistant", "tool"} and ``content`` either ``str`` or
    a list of multimodal parts.

    EverOS: ``{"sender_id" (required), "role", "timestamp" (ms
    epoch, required), "content"}`` with role ∈ {"user",
    "assistant", "tool"} (no ``"system"``).

    Owner mapping (EverOS derives the memory owner from ``sender_id``):
    - ``assistant`` / ``tool`` → ``sender_id = agent_id`` so the
      agent track (cases / skills) accrues under the configured,
      stable agent identity — and ``recall(agent_id=…)`` finds it.
    - ``user`` → keep the caller's ``sender_id`` (the user identity);
      ``recall(user_id=<X>)`` must use that same ``<X>``.

    Other conversions: drop ``system``; missing ``sender_id`` on a
    user message → ``user_id``; missing or unreadable ``timestamp`` ->
    ``fallback_ts``, or the wall clock when the caller passes none; an ISO 8601
    string or a seconds-epoch number -> ms epoch (everos's DTO takes only ms,
    and ``build_turn`` stamps ISO); multimodal ``content`` → space-joined text;
    empty text → drop.

    ``fallback_ts`` exists because everos derives a message id from the
    timestamp: a caller that retries a record must hand back the same reading,
    or the rows it already stored come back with new ids and are stored twice.
    """
    now_ms = int(time.time() * 1000) if fallback_ts is None else int(fallback_ts)
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        content = m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", "")).strip()
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ).strip()
        if content is None:
            content = ""  # a tool-call-only turn; "None" would be read by the extraction model as a reply
        elif not isinstance(content, str):
            content = str(content)
        # An assistant message may carry tool_calls with empty text —
        # keep it (the tool result downstream references its id). The
        # host's tool_calls are already in everos's ToolCallDTO shape
        # (``openai_tool_call``); tool messages carry tool_call_id.
        tool_calls = m.get("tool_calls") if role == "assistant" else None
        if not content and not tool_calls:
            continue
        entry: dict[str, Any] = {
            "sender_id": agent_id if role in ("assistant", "tool") else (m.get("sender_id") or user_id),
            "role": role,
            "timestamp": as_ms_epoch(m.get("timestamp")) or now_ms,
            "content": content,
        }
        if tool_calls:
            entry["tool_calls"] = tool_calls
        if role == "tool" and m.get("tool_call_id"):
            entry["tool_call_id"] = m["tool_call_id"]
        out.append(entry)
    return out


# EverOS accumulates the profile monotonically over an install's life with no
# server-side size limit (11,414 chars measured before it was rendered as prose,
# 5,172 after, on a still-young install), so without a client-side ceiling one
# growing blob can come to dominate the recalled-memory block. The ceiling is
# sized to roughly the combined budget of a full episode batch (each episode's
# summary is itself capped near 200 chars server-side and memory_top_k defaults
# to 5), so the profile stays substantial without outweighing everything else.
#
# Its score falling back to 1.0 sorts it above every similarity-scored episode,
# which is ordering only: the profile is a direct fetch that does not count
# against top_k, and the caller renders every hit, so nothing is displaced by
# it being first. Length was the whole exposure.
_PROFILE_MAX_CHARS = 1200


def _flatten_profile(profile_data: Any) -> str:
    """Render a profile dict as human-readable lines for prompt injection.

    Scalars render as ``key: value``. Lists render one bullet per item.
    Dict items only surface ``category``/``trait`` (label) and
    ``description`` (body) — an allowlist, not a denylist of the
    ``evidence``/``basis`` meta-narration fields EverOS attaches to
    explain *how* it inferred an item, which is not a fact about the
    user and must never reach the prompt. Non-dicts get ``str()``.

    The result is capped at ``_PROFILE_MAX_CHARS``; see that constant.
    """
    profile_data = _plain(profile_data)
    if not isinstance(profile_data, dict):
        return _cap_profile_text(str(profile_data))
    lines: list[str] = []
    for key, value in profile_data.items():
        # EverOS stamps a profile with ``*_ms`` epoch keys recording when it last
        # touched each part. That is bookkeeping about the store, not a fact about
        # the user, and rendering it spends prompt budget on raw millisecond ints.
        if key.endswith("_ms"):
            continue
        if isinstance(value, list):
            lines.extend(_flatten_profile_list(value))
        else:
            lines.append(f"{key}: {value}")
    return _cap_profile_text("\n".join(lines))


def _plain(obj: Any) -> Any:
    """The parsed-JSON shape back from ``_jsonify``'s namespaces, recursively.

    The search response arrives as namespaces for attribute access, and the
    profile renderer below reads dicts; handed a namespace it fell through to
    ``str()`` and put ``namespace(explicit_info=[namespace(...)])`` -- evidence
    fields included -- into every prompt.
    """
    if isinstance(obj, SimpleNamespace):
        return {k: _plain(v) for k, v in vars(obj).items()}
    if isinstance(obj, list):
        return [_plain(x) for x in obj]
    return obj


def _cap_profile_text(text: str) -> str:
    """Truncate ``text`` to ``_PROFILE_MAX_CHARS``, on a line boundary,
    with a visible marker rather than a silent cut."""
    if len(text) <= _PROFILE_MAX_CHARS:
        return text
    head, _, _ = text[:_PROFILE_MAX_CHARS].rpartition("\n")
    kept = head or text[:_PROFILE_MAX_CHARS]
    omitted = len(text) - len(kept)
    return f"{kept}\n[profile truncated, {omitted} chars omitted]"


def _flatten_profile_list(items: list[Any]) -> list[str]:
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            lines.append(f"- {item}")
            continue
        label = item.get("category") or item.get("trait")
        body = item.get("description")
        if label and body:
            lines.append(f"- {label}: {body}")
        elif label or body:
            lines.append(f"- {label or body}")
    return lines


# ---------------------------------------------------------------------------
# Factory — entry-point target
# ---------------------------------------------------------------------------


def make_backend(ctx: PluginContext) -> EverosBackend:
    """Plugin entry-point factory. Called by :class:`PluginRegistry`
    after manifest activation. Sync construction only, and read-only:
    ``raven doctor`` constructs a backend to call ``health()`` without ever
    starting it, so nothing here may touch disk or the environment. Pointing
    EverOS at its root and creating its config templates happens in
    ``EverosBackend.start()`` instead."""
    return EverosBackend(ctx)


__all__ = ["EverosBackend", "as_ms_epoch", "convert_messages", "make_backend"]
