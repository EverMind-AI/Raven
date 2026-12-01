"""EverosBackend HTTP mode (remote EverOS)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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


class _MockEverOS:
    """Records requests + emits canned responses for tests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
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
        msgs = [
            {"sender_id": "alice", "role": "user", "timestamp": i, "content": f"m{i}"}
            for i in range(651)
        ]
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
        msgs = [
            {"sender_id": "alice", "role": "user", "timestamp": i, "content": f"m{i}"}
            for i in range(500)
        ]
        await adapter.memorize("session-500", msgs)

        assert [r.url.path for r in mock.requests] == ["/api/v2/memory/add"]
        body = json.loads(mock.requests[0].content.decode())
        assert len(body["messages"]) == 500
        assert body["messages"] == msgs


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
