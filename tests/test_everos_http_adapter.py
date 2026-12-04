"""EverosBackend HTTP mode (remote EverOS)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from raven.plugins import PluginContext, ServiceLocator
from raven_everos.backend import (
    EverosBackend,
    _HttpEverosAdapter,
    _jsonify,
)

# ---------------------------------------------------------------------------
# Mock-transport helpers
# ---------------------------------------------------------------------------

# ``everos.memory.extract.ingest.id_gen`` builds ``m_<session>_<ts_ms>_<digest>``
# from these fields, and adds a repeat count only for the second and later copy
# of one id *inside a single request*. That per-request count is the whole
# reason a batch boundary matters: it starts at zero again in the next request,
# so two copies of one row that straddle the boundary are handed the same id.
_ID_FIELDS = ("sender_id", "role", "content", "tool_call_id", "tool_calls")


def _digest(message: dict[str, Any], repeat: int) -> str:
    basis = [message.get(field) for field in _ID_FIELDS]
    if repeat:
        basis.append(repeat)
    raw = json.dumps(basis, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _everos_ids(session_id: str, messages: list[dict[str, Any]]) -> list[str]:
    """The ids one add request would produce, by the server's own rule."""
    seen: Counter[str] = Counter()
    ids: list[str] = []
    for message in messages:
        first = f"m_{session_id}_{int(message['timestamp'])}_{_digest(message, 0)}"
        ids.append(
            first if not seen[first] else f"m_{session_id}_{int(message['timestamp'])}_{_digest(message, seen[first])}"
        )
        seen[first] += 1
    return ids


class _MockEverOS:
    """Records requests + emits canned responses for tests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        # What the server would hold afterwards: every accepted row, keyed by
        # the message id it derives. An id it already holds is not stored
        # twice, which is what ``merge_dedupe_sort`` does with the resend of a
        # row that landed -- and what silently swallows a row whose id a
        # different request already claimed.
        self.stored: dict[str, dict[str, dict[str, Any]]] = {}
        self.search_response: dict = {
            "request_id": "test-req",
            "data": {
                "episodes": [],
                "profiles": [],
                "agent_cases": [],
                "agent_skills": [],
            },
        }
        self.add_response: dict = {
            "request_id": "test-req",
            "data": {"message_count": 0, "status": "accumulated"},
        }
        self.status_for_path: dict[str, int] = {}
        # Statuses for successive /memory/add calls, consumed in order; once it
        # runs out the path's status applies. One batch of a chunked add can
        # fail while the ones around it land.
        self.add_statuses: list[int] = []
        # Mirrors a real everos >=1.2.1 /health. `rerank` is what decides
        # whether agent-track search has to ask for the LLM rerank lane, so
        # tests set it directly; None drops `capabilities` entirely, which is
        # what a pre-1.2.1 server returns.
        self.rerank_available: bool | None = True
        self.embed_available: bool = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        status = self.status_for_path.get(path, 200)
        if path.endswith("/memory/search"):
            return httpx.Response(status, json=self.search_response)
        if path.endswith("/memory/add"):
            if self.add_statuses:
                status = self.add_statuses.pop(0)
            if status == 200:
                body = json.loads(request.content.decode())
                kept = self.stored.setdefault(body["session_id"], {})
                for message_id, message in zip(
                    _everos_ids(body["session_id"], body["messages"]),
                    body["messages"],
                    strict=True,
                ):
                    kept.setdefault(message_id, message)
            return httpx.Response(status, json=self.add_response)
        if path == "/health":
            payload: dict = {"status": "ok"}
            if self.rerank_available is not None:
                payload["capabilities"] = {
                    "llm": True,
                    "embed": self.embed_available,
                    "rerank": self.rerank_available,
                }
            return httpx.Response(status, json=payload)
        if path.endswith("/memory/flush"):
            return httpx.Response(
                status,
                json={"request_id": "test-req", "data": {"status": "extracted"}},
            )
        return httpx.Response(404, text="not found")


def _first(mock, suffix: str) -> httpx.Request:
    """The first recorded request whose path ends with `suffix`.

    Positional indexing broke once the adapter learned to probe /health
    before an agent-track search; naming the endpoint keeps each assertion
    about the call it is actually testing.
    """
    return next(r for r in mock.requests if r.url.path.endswith(suffix))


@pytest.fixture
def mock():
    return _MockEverOS()


@pytest.fixture
async def http_client(mock):
    client = httpx.AsyncClient(transport=httpx.MockTransport(mock.handler))
    yield client
    await client.aclose()


# ---------------------------------------------------------------------------
# _jsonify recursive converter
# ---------------------------------------------------------------------------


class TestJsonify:
    def test_dict_to_namespace(self) -> None:
        out = _jsonify({"a": 1, "b": "x"})
        assert out.a == 1
        assert out.b == "x"

    def test_nested_dict(self) -> None:
        out = _jsonify({"outer": {"inner": "v"}})
        assert out.outer.inner == "v"

    def test_list_of_dicts(self) -> None:
        out = _jsonify([{"k": 1}, {"k": 2}])
        assert isinstance(out, list)
        assert out[0].k == 1
        assert out[1].k == 2

    def test_dict_with_list_of_dicts(self) -> None:
        out = _jsonify({"episodes": [{"id": "x", "score": 0.5}]})
        assert out.episodes[0].id == "x"
        assert out.episodes[0].score == 0.5

    def test_scalar_passthrough(self) -> None:
        assert _jsonify(3) == 3
        assert _jsonify("s") == "s"
        assert _jsonify(None) is None


# ---------------------------------------------------------------------------
# _HttpEverosAdapter direct tests
# ---------------------------------------------------------------------------


class TestHttpAdapterSearch:
    async def test_posts_to_search_endpoint(
        self,
        mock,
        http_client,
    ) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        await adapter.search(
            user_id="alice",
            agent_id=None,
            query="coffee",
            top_k=5,
        )
        assert [r.url.path for r in mock.requests] == ["/health", "/api/v2/memory/search"]
        req = _first(mock, "/memory/search")
        assert req.method == "POST"
        assert str(req.url) == "http://mem.test/api/v2/memory/search"
        body = json.loads(req.content.decode())
        # everos's SearchRequest wire contract is user_id XOR agent_id.
        assert body == {
            "user_id": "alice",
            "query": "coffee",
            "top_k": 5,
            "include_profile": True,
        }

    async def test_requests_profile_for_user_track(
        self,
        mock,
        http_client,
    ) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        await adapter.search(
            user_id="alice",
            agent_id=None,
            query="coffee",
            top_k=5,
        )
        body = json.loads(_first(mock, "/memory/search").content.decode())
        assert body["include_profile"] is True
        assert "app_id" not in body
        assert "project_id" not in body

    async def test_agent_track_omits_include_profile(
        self,
        mock,
        http_client,
    ) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        await adapter.search(
            user_id=None,
            agent_id="agent:default",
            query="coffee",
            top_k=5,
        )
        body = json.loads(_first(mock, "/memory/search").content.decode())
        assert "include_profile" not in body

    @staticmethod
    async def _agent_search_body(mock, http_client) -> dict:
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        await adapter.search(user_id=None, agent_id="agent:default", query="coffee", top_k=5)
        return json.loads(_first(mock, "/memory/search").content.decode())

    async def test_agent_track_drops_to_vector_search_when_rerank_is_absent(self, mock, http_client) -> None:
        """Agent-track HYBRID needs a rerank cross-encoder; without one the
        server refuses the request and `recall` turns that into an empty
        result, so the whole track dies silently. VECTOR needs no rerank. The
        LLM lane the server offers instead was the fallback before: measured
        10-12 s a call against the 4 s recall budget, it never returned in
        time and billed an LLM call per turn for nothing."""
        mock.rerank_available = False

        body = await self._agent_search_body(mock, http_client)

        assert body["method"] == "vector"
        assert "enable_llm_rerank" not in body

    async def test_agent_track_leaves_the_cross_encoder_alone_when_it_exists(self, mock, http_client) -> None:
        """A configured rerank provider is the better ranking and must not be
        bypassed."""
        mock.rerank_available = True

        body = await self._agent_search_body(mock, http_client)

        assert "method" not in body and "enable_llm_rerank" not in body

    async def test_a_server_without_capabilities_is_left_alone(self, mock, http_client) -> None:
        """Pre-1.2.1 servers do not report capabilities, and their
        SearchRequest forbids extra keys -- guessing would turn a working
        request into a validation error."""
        mock.rerank_available = None

        body = await self._agent_search_body(mock, http_client)

        assert "method" not in body and "enable_llm_rerank" not in body

    async def test_an_unreachable_health_endpoint_is_left_alone(self, mock, http_client) -> None:
        mock.status_for_path["/health"] = 503

        body = await self._agent_search_body(mock, http_client)

        assert "method" not in body and "enable_llm_rerank" not in body

    async def test_capabilities_are_probed_once_per_adapter(self, mock, http_client) -> None:
        """A tier change needs a server restart, so re-probing per recall
        would spend a round trip on an answer that cannot have changed."""
        mock.rerank_available = False
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)

        for _ in range(3):
            await adapter.search(user_id=None, agent_id="agent:default", query="coffee", top_k=5)

        assert [r.url.path for r in mock.requests].count("/health") == 1

    async def test_the_user_track_drops_to_keyword_search_without_embedding(self, mock, http_client) -> None:
        """The embedding degradation is not agent-specific: HYBRID is refused for
        either owner, so both tracks have to ask for KEYWORD."""
        mock.embed_available = False
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)

        await adapter.search(user_id="alice", agent_id=None, query="coffee", top_k=5)

        body = json.loads(_first(mock, "/memory/search").content.decode())
        assert body["method"] == "keyword"
        assert "enable_llm_rerank" not in body

    async def test_keyword_search_does_not_also_ask_for_the_llm_lane(self, mock, http_client) -> None:
        """KEYWORD's agent path never reaches the cross-encoder, so paying for
        an LLM rerank on top of it would buy nothing."""
        mock.embed_available = False
        mock.rerank_available = False
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)

        await adapter.search(user_id=None, agent_id="agent:default", query="coffee", top_k=5)

        body = json.loads(_first(mock, "/memory/search").content.decode())
        assert body["method"] == "keyword"
        assert "enable_llm_rerank" not in body

    async def test_a_healthy_server_gets_the_default_method(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)

        await adapter.search(user_id="alice", agent_id=None, query="coffee", top_k=5)

        body = json.loads(_first(mock, "/memory/search").content.decode())
        assert "method" not in body

    async def test_returns_jsonified_data(self, mock, http_client) -> None:
        mock.search_response = {
            "request_id": "x",
            "data": {
                "episodes": [
                    {"id": "ep1", "summary": "hi", "score": 0.7, "session_id": "s1"},
                ],
                "profiles": [],
                "agent_cases": [],
                "agent_skills": [],
            },
        }
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        data = await adapter.search(
            user_id="x",
            agent_id=None,
            query="q",
            top_k=5,
        )
        # The host's converter accesses via attributes — verify shape.
        assert data.episodes[0].id == "ep1"
        assert data.episodes[0].summary == "hi"
        assert data.episodes[0].score == pytest.approx(0.7)

    async def test_5xx_raises(self, mock, http_client) -> None:
        mock.status_for_path["/api/v2/memory/search"] = 503
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await adapter.search(
                user_id="x",
                agent_id=None,
                query="q",
                top_k=5,
            )

    async def test_no_auth_header_when_no_key(
        self,
        mock,
        http_client,
    ) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        await adapter.search(
            user_id="x",
            agent_id=None,
            query="q",
            top_k=1,
        )
        # No Authorization header set.
        assert "authorization" not in {h.lower() for h in _first(mock, "/memory/search").headers}


class TestHttpAdapterAuth:
    async def test_bearer_token_sent(self) -> None:
        mock = _MockEverOS()
        client = httpx.AsyncClient(transport=httpx.MockTransport(mock.handler))
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            api_key="secret-token",
            client=client,
        )
        await adapter.search(
            user_id="a",
            agent_id=None,
            query="q",
            top_k=1,
        )
        assert _first(mock, "/memory/search").headers["Authorization"] == "Bearer secret-token"
        await client.aclose()


class TestHttpAdapterMemorize:
    async def test_posts_to_add_endpoint(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        msgs = [
            {"sender_id": "alice", "role": "user", "timestamp": 1, "content": "hi"},
        ]
        await adapter.memorize("session-1", msgs)
        add = _first(mock, "/memory/add")
        assert add.method == "POST"
        assert str(add.url).endswith("/api/v2/memory/add")
        body = json.loads(add.content.decode())
        assert body == {"session_id": "session-1", "messages": msgs}

    async def test_5xx_raises(self, mock, http_client) -> None:
        mock.status_for_path["/api/v2/memory/add"] = 500
        adapter = _HttpEverosAdapter(
            "http://mem.test",
            client=http_client,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await adapter.memorize(
                "s",
                [
                    {"sender_id": "a", "role": "user", "timestamp": 1, "content": "x"},
                ],
            )

    async def test_chunks_over_500_messages_then_flushes(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        msgs = [{"sender_id": "alice", "role": "user", "timestamp": i, "content": f"m{i}"} for i in range(651)]
        await adapter.memorize("session-big", msgs, is_final=True, app_id="app-1", project_id="proj-1")

        paths = [r.url.path for r in mock.requests]
        assert paths == [
            "/api/v2/memory/add",
            "/api/v2/memory/add",
            "/api/v2/memory/flush",
        ]
        chunk1 = json.loads(mock.requests[0].content.decode())
        chunk2 = json.loads(mock.requests[1].content.decode())
        flush = json.loads(mock.requests[2].content.decode())
        assert len(chunk1["messages"]) == 500
        assert len(chunk2["messages"]) == 151
        assert chunk1["messages"] + chunk2["messages"] == msgs
        assert chunk1["session_id"] == chunk2["session_id"] == flush["session_id"] == "session-big"
        assert chunk1["app_id"] == chunk2["app_id"] == flush["app_id"] == "app-1"
        assert chunk1["project_id"] == chunk2["project_id"] == flush["project_id"] == "proj-1"

    async def test_500_messages_stays_single_add_request(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        msgs = [{"sender_id": "alice", "role": "user", "timestamp": i, "content": f"m{i}"} for i in range(500)]
        await adapter.memorize("session-500", msgs)

        assert [r.url.path for r in mock.requests] == ["/api/v2/memory/add"]
        body = json.loads(mock.requests[0].content.decode())
        assert len(body["messages"]) == 500
        assert body["messages"] == msgs

    async def test_a_failed_batch_stops_the_batches_behind_it_and_the_flush(self, mock, http_client) -> None:
        """Each batch is checked before the next one goes out. Checking only the
        last response would send the rest after a failure and then flush, and
        EverOS would extract a turn with a hole in its middle while the caller
        was told the write landed."""
        mock.add_statuses = [200, 500, 200]
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        msgs = [{"sender_id": "alice", "role": "user", "timestamp": i, "content": f"m{i}"} for i in range(1001)]

        with pytest.raises(httpx.HTTPStatusError):
            await adapter.memorize("session-big", msgs, is_final=True)

        assert [r.url.path for r in mock.requests] == ["/api/v2/memory/add", "/api/v2/memory/add"]
        sent = [json.loads(r.content.decode())["messages"] for r in mock.requests]
        assert sent == [msgs[:500], msgs[500:1000]]


class TestRepeatsAcrossABatchBoundary:
    """The split is the server's cap, so it cannot be avoided; the ids it makes
    must not collide. everos tells two copies of a row in one millisecond apart
    by a repeat count kept *per request*, so the copies of a row that land in
    different requests all get that request's first id and ``merge_dedupe_sort``
    keeps one. Measured on a real server: 501 identical rows sent whole came to
    501 ids, sent as 500 + 1 to 500."""

    @staticmethod
    def _identical(count: int, timestamp: int = 1_766_000_000_000) -> list[dict[str, Any]]:
        return [
            {"sender_id": "alice", "role": "user", "timestamp": timestamp, "content": "same words"}
            for _ in range(count)
        ]

    async def test_501_identical_rows_are_all_stored(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        msgs = self._identical(501)

        await adapter.memorize("session-dup", msgs, is_final=True)

        adds = [json.loads(r.content.decode()) for r in mock.requests if r.url.path.endswith("/memory/add")]
        assert [len(a["messages"]) for a in adds] == [500, 1]
        # Every row handed over is still handed over -- nothing is dropped or
        # duplicated by the disambiguation -- and the server ends up holding
        # all 501 of them.
        sent = [m for a in adds for m in a["messages"]]
        assert len(sent) == 501
        assert all(m["content"] == "same words" for m in sent)
        assert len(mock.stored["session-dup"]) == 501

    async def test_a_repeat_split_across_the_boundary_is_told_apart(self, mock, http_client) -> None:
        """Two copies of one row 400 rows apart still share a millisecond, and
        only one id would come back from the two requests that carry them."""
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        dup = {"sender_id": "alice", "role": "user", "timestamp": 1_766_000_000_000, "content": "twice"}
        msgs = [
            {"sender_id": "alice", "role": "user", "timestamp": 1_766_000_000_000 + i, "content": f"m{i}"}
            for i in range(400)
        ]
        msgs += [dup]
        msgs += [
            {"sender_id": "alice", "role": "user", "timestamp": 1_766_000_001_000 + i, "content": f"n{i}"}
            for i in range(200)
        ]
        msgs += [dict(dup)]

        await adapter.memorize("session-dup", msgs, is_final=True)

        assert len(msgs) == 602
        assert len(mock.stored["session-dup"]) == 602

    async def test_a_payload_with_no_repeat_is_sent_untouched(self, mock, http_client) -> None:
        """Nothing to disambiguate means nothing to change: the rows go out
        exactly as the caller built them, down to the millisecond."""
        adapter = _HttpEverosAdapter("http://mem.test", client=http_client)
        msgs = [
            {"sender_id": "alice", "role": "user", "timestamp": 1_766_000_000_000, "content": f"m{i}"}
            for i in range(651)
        ]

        await adapter.memorize("session-plain", msgs, is_final=True)

        adds = [json.loads(r.content.decode()) for r in mock.requests if r.url.path.endswith("/memory/add")]
        assert [m for a in adds for m in a["messages"]] == msgs
        assert len(mock.stored["session-plain"]) == 651

    def test_the_disambiguation_is_derived_from_the_payload(self) -> None:
        """A retry resends the same slice, and the ids it makes have to match
        the ones that already landed -- so the assignment may not read a clock,
        a counter or anything else that moves between calls."""
        from raven_everos.backend import _add_batches

        msgs = self._identical(501)

        first = _add_batches(list(msgs))
        again = _add_batches(list(msgs))

        assert first == again


class TestHttpAdapterLifecycle:
    async def test_aclose_idempotent(self) -> None:
        adapter = _HttpEverosAdapter("http://x")
        await adapter.aclose()
        await adapter.aclose()  # second call must not raise

    async def test_injected_client_not_closed(self) -> None:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    json={
                        "request_id": "x",
                        "data": {"episodes": [], "profiles": [], "agent_cases": [], "agent_skills": []},
                    },
                ),
            )
        )
        adapter = _HttpEverosAdapter("http://x", client=client)
        await adapter.aclose()
        # Caller-owned client still usable
        resp = await client.post("http://x/api/v2/memory/search", json={})
        assert resp.status_code == 200
        await client.aclose()


class TestEndpointNormalization:
    async def test_trailing_slash_stripped(self, mock, http_client) -> None:
        adapter = _HttpEverosAdapter(
            "http://mem.test/",
            client=http_client,
        )
        await adapter.search(
            user_id="x",
            agent_id=None,
            query="q",
            top_k=1,
        )
        # No double-slash in path.
        assert str(_first(mock, "/memory/search").url) == ("http://mem.test/api/v2/memory/search")


# ---------------------------------------------------------------------------
# EverosBackend wires the HTTP adapter end-to-end
# ---------------------------------------------------------------------------


def _ctx(tmp_path: Path, **config: Any) -> PluginContext:
    return PluginContext(
        config=config,
        services=ServiceLocator(workspace=tmp_path, user_id="default", agent_id="default"),
    )


class TestBackendHttpMode:
    def test_http_mode_constructs_http_adapter(self, tmp_path: Path) -> None:
        b = EverosBackend(
            _ctx(
                tmp_path,
                base_url="http://x:9000",
            )
        )
        assert isinstance(b._adapter, _HttpEverosAdapter)
        assert b._adapter._base_url == "http://x:9000"

    def test_base_url_default(self, tmp_path: Path) -> None:
        b = EverosBackend(_ctx(tmp_path))
        assert isinstance(b._adapter, _HttpEverosAdapter)
        assert b._adapter._base_url == "http://localhost:18791"

    def test_api_key_threaded_through(self, tmp_path: Path) -> None:
        b = EverosBackend(
            _ctx(
                tmp_path,
                api_key="my-key",
            )
        )
        assert b._adapter._api_key == "my-key"

    async def test_end_to_end_recall_through_http(
        self,
        tmp_path: Path,
    ) -> None:
        """Inject a MockTransport-backed client into a real
        EverosBackend.http adapter and verify the search → recall →
        Memory mapping works end-to-end."""
        mock = _MockEverOS()
        mock.search_response = {
            "request_id": "x",
            "data": {
                "episodes": [],
                "profiles": [],
                "agent_cases": [],
                "agent_skills": [
                    {
                        "id": "sk1",
                        "agent_id": "agent:default",
                        "name": "git-resolver",
                        "description": "resolves git refs",
                        "content": "use git rerere",
                        "confidence": 0.9,
                        "maturity_score": 0.8,
                        "source_case_ids": [],
                        "score": 0.75,
                    },
                ],
            },
        }
        client = httpx.AsyncClient(transport=httpx.MockTransport(mock.handler))
        adapter = _HttpEverosAdapter("http://m", client=client)

        # Build the backend with the explicit adapter
        b = EverosBackend(
            _ctx(tmp_path),
            adapter=adapter,
        )
        hits = await b.recall("git", agent_id="agent:default", top_k=5)

        assert len(hits) == 1
        assert hits[0].text == "use git rerere"
        assert hits[0].metadata["name"] == "git-resolver"
        assert hits[0].metadata["type"] == "skill"
        assert hits[0].score == pytest.approx(0.75)

        await client.aclose()

    async def test_backend_stop_closes_http_adapter(
        self,
        tmp_path: Path,
    ) -> None:
        b = EverosBackend(_ctx(tmp_path))
        # Get a handle to the adapter to verify close happens
        adapter = b._adapter
        assert isinstance(adapter, _HttpEverosAdapter)
        await b.stop()
        # Second stop should not raise even though client is closed
        await b.stop()


class TestARetryKeepsTheRowsThatCarryNoTimestamp:
    """A row with no timestamp is stamped with the conversion time, and everos
    builds the message id out of that stamp. A retry used to convert again, so
    every unstamped row moved 23 ms on, got a new id, and the chunk that had
    already landed came back as new rows instead of a resend: measured, the
    first chunk and the retry's first chunk shared no id at all. Rows AgentLoop
    and the importer save carry their own stamp; this is the fallback caller's
    loss, and the reason the reading is frozen at the record's first attempt."""

    async def test_the_retry_sends_the_first_attempt_s_rows(self, tmp_path: Path, monkeypatch) -> None:
        from raven_everos import backend as mod

        ticks = iter([1_766_000_000.0, 1_766_000_100.0, 1_766_000_200.0, 1_766_000_300.0])
        monkeypatch.setattr(
            mod,
            "time",
            type("_Clock", (), {"time": staticmethod(lambda: next(ticks)), "monotonic": staticmethod(lambda: 0.0)}),
        )
        mock = _MockEverOS()
        mock.add_statuses = [200, 500]
        rows = [{"role": "user", "content": f"m{i}"} for i in range(651)]
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock.handler)) as client:
            b = EverosBackend(_ctx(tmp_path), adapter=_HttpEverosAdapter("http://m", client=client))
            b._logger = MagicMock()

            assert await b.store("s", rows, metadata={"is_final": True}) is False
            landed = [r.content for r in mock.requests]
            mock.requests.clear()

            assert await b.store("s", rows, metadata={"is_final": True, "attempt": 1}) is True

        assert [r.content for r in mock.requests[:2]] == landed
        # Stamped from the frozen reading, not from the retry's clock.
        first = json.loads(landed[0].decode())["messages"]
        assert {m["timestamp"] for m in first} == {1_766_000_000_000}

    async def test_a_fresh_record_still_reads_the_clock(self, tmp_path: Path, monkeypatch) -> None:
        """Freezing is per record, not per session: the next turn of the same
        session must not inherit the previous turn's millisecond.

        The clock is frozen here, because a real one hides exactly the bug this
        guards: both turns read it inside the same millisecond often enough that
        a test asserting ``second >= first`` still passed with the per-record
        reset deleted, and a stale frozen reading is never greater than itself.
        So each reading is a fixed, obviously different second, and both stamps
        are pinned to the exact millisecond they came from.
        """
        from raven_everos import backend as mod

        readings = iter([1_766_000_000.0, 1_766_000_100.0, 1_766_000_200.0])
        monkeypatch.setattr(
            mod,
            "time",
            type(
                "_Clock",
                (),
                {"time": staticmethod(lambda: next(readings)), "monotonic": staticmethod(lambda: 0.0)},
            ),
        )
        adapter = MagicMock()
        adapter.memorize = AsyncMock(return_value=None)
        b = EverosBackend(_ctx(tmp_path), adapter=adapter)

        assert await b.store("s", [{"role": "user", "content": "first"}], metadata={"is_final": False}) is True
        first = adapter.memorize.call_args.args[1][0]["timestamp"]
        assert await b.store("s", [{"role": "user", "content": "second"}], metadata={"is_final": False}) is True
        second = adapter.memorize.call_args.args[1][0]["timestamp"]

        # The second record's own clock reading, not the first one's: a record
        # that inherited the frozen reading would be 100_000 ms behind, and the
        # exactness is what makes that a failure rather than a coincidence.
        assert first == 1_766_000_000_000
        assert second == 1_766_000_100_000


class TestAChunkedStoreThatFailsPartway:
    """A slice over the add cap goes out as several adds, so a failure can land
    after some of them were accepted. The write still reports False, which is
    what makes the caller retry, but the log must not claim nothing landed."""

    @staticmethod
    def _turn(count: int) -> list[dict[str, Any]]:
        # Stamped the way AgentLoop stamps every row it saves; a row without a
        # timestamp is given the conversion time, which differs on a retry.
        start = datetime(2026, 12, 3, 8, 0, 0)
        return [
            {"role": "user", "content": f"m{i}", "timestamp": (start + timedelta(milliseconds=i)).isoformat()}
            for i in range(count)
        ]

    @staticmethod
    def _logged(b: EverosBackend) -> str:
        args = b._logger.warning.call_args.args
        return args[0] % args[1:]

    async def test_the_log_says_part_of_the_turn_may_have_landed(self, tmp_path: Path) -> None:
        mock = _MockEverOS()
        mock.add_statuses = [200, 500]
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock.handler)) as client:
            b = EverosBackend(_ctx(tmp_path), adapter=_HttpEverosAdapter("http://m", client=client))
            b._logger = MagicMock()

            assert await b.store("s", self._turn(651), metadata={"is_final": True}) is False

        assert [len(json.loads(r.content.decode())["messages"]) for r in mock.requests] == [500, 151]
        line = self._logged(b)
        assert "not fully indexed" in line and "split into 2 batches" in line
        # Still owed a flush: the first batch is with EverOS, and only a flush
        # makes it extract, so the shutdown sweep has to reach this session.
        assert "s" in b._unflushed

    @pytest.mark.parametrize(
        ("raised", "stopping", "level"),
        [
            (asyncio.TimeoutError(), False, "warning"),
            (httpx.ReadError("transport closed"), True, "info"),
        ],
        ids=["timed-out", "abandoned-at-shutdown"],
    )
    async def test_the_other_failure_lines_say_it_too(self, tmp_path: Path, raised, stopping, level) -> None:
        """A timeout can fire between batches and teardown can close the
        transport between them, so both lines carry the same caveat."""
        adapter = MagicMock()
        adapter.memorize = AsyncMock(side_effect=raised)
        b = EverosBackend(_ctx(tmp_path), adapter=adapter)
        b._logger = MagicMock()
        b._stopping = stopping

        assert await b.store("s", self._turn(1001), metadata={"is_final": True}) is False

        args = getattr(b._logger, level).call_args.args
        assert "not fully indexed" in args[0] % args[1:] and "split into 3 batches" in args[0] % args[1:]

    async def test_a_single_add_that_fails_still_reads_as_not_indexed(self, tmp_path: Path) -> None:
        mock = _MockEverOS()
        mock.add_statuses = [500]
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock.handler)) as client:
            b = EverosBackend(_ctx(tmp_path), adapter=_HttpEverosAdapter("http://m", client=client))
            b._logger = MagicMock()

            assert await b.store("s", self._turn(500), metadata={"is_final": True}) is False

        line = self._logged(b)
        assert "this turn was not indexed" in line and "fully" not in line

    async def test_a_retry_resends_the_rows_that_already_landed_unchanged(self, tmp_path: Path) -> None:
        """The batch that landed goes out again on the retry. That is safe
        because it is the same rows byte for byte: EverOS derives each message
        id from session, timestamp and content, and drops an id it holds."""
        mock = _MockEverOS()
        mock.add_statuses = [200, 500]
        turn = self._turn(651)
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock.handler)) as client:
            b = EverosBackend(_ctx(tmp_path), adapter=_HttpEverosAdapter("http://m", client=client))
            b._logger = MagicMock()
            assert await b.store("s", turn, metadata={"is_final": True}) is False
            first = [r.content for r in mock.requests]
            mock.requests.clear()

            assert await b.store("s", turn, metadata={"is_final": True, "attempt": 1}) is True

        assert [r.url.path for r in mock.requests] == [
            "/api/v2/memory/add",
            "/api/v2/memory/add",
            "/api/v2/memory/flush",
        ]
        assert [r.content for r in mock.requests[:2]] == first
        assert "s" not in b._unflushed
