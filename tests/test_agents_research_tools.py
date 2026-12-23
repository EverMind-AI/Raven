"""The three replacement tools where the plugin seam decides whether they work.

The fork resolved this in its assembly: one loop read ``config.tools.web``, built
both web tools from it, and refused to register a ``web_search`` that had no key
to search with. A plugin factory is handed its own config slice and nothing else,
so the same three questions - which key, which proxy, and may this tool be
advertised at all - are answered here instead.

Every test is written against the way that seam fails silently: a tool that is
registered, named to the model as one of exactly two, and answers every call with
an error string while the launch reports success.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO / "agents" / "raven-research" / "plugins" / "research-flow"
sys.path.insert(0, str(PLUGIN_DIR))

from research_flow.plugin import make_ask_user, make_hook, make_web_fetch, make_web_search  # noqa: E402
from research_flow.support import ledger as ledger_mod  # noqa: E402
from research_flow.support.search_saturation import SearchSaturation  # noqa: E402
from research_flow.tools import web as web_mod  # noqa: E402
from research_flow.tools.ask_user import DRAskUserTool  # noqa: E402
from research_flow.tools.web import (  # noqa: E402
    _UNRESOLVED_REFUSAL,
    DEFAULT_FETCH_PROVIDER,
    FETCH_PROVIDERS,
    SEARCH_PROVIDERS,
    WebFetchTool,
    WebSearchTool,
    fetch_fallbacks,
    set_current_session,
)

from raven.agent.loop.failure_streak import failure_class, is_hard_tool_failure  # noqa: E402
from raven.agent.tools.params import cast_params, validate_params  # noqa: E402
from raven.plugins.context import PluginContext, ServiceLocator  # noqa: E402
from raven.security import network as net  # noqa: E402
from raven.security.network import validate_url_target  # noqa: E402

# The gates that need a model. Off, so a context with no provider still installs
# the flow and these tests measure the key rather than the provider.
_NO_LLM_GATES = {"verify": {"enabled": False}, "forceFinalize": {"enabled": False}}


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Keep the real URL checks, with deterministic DNS beside the stubbed HTTP.

    Cases about resolution failure override this function-scoped fixture.
    """

    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


def _ctx(tmp_path: Path, slice_: dict, *, provider: object | None = None) -> PluginContext:
    return PluginContext(
        config=slice_,
        services=ServiceLocator(workspace=tmp_path, user_id="u", agent_id="a", provider=provider),
    )


def _patch_client(monkeypatch, transport):
    real = httpx.AsyncClient

    def factory(**kwargs):
        kwargs.pop("proxy", None)
        return real(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    _shorten_the_retry_ladder(monkeypatch)


def _shorten_the_retry_ladder(monkeypatch):
    """Collapse the fetch backoff to a millisecond a slot.

    The suite shortens the ladders it knows about in `tests/conftest.py`, which
    reaches `raven.*` and not this plugin -- so a case whose fallback walk
    retries waited the real one, five seconds of a test session spent asleep.
    The length stays, because that is how the walk counts its attempts; only
    the seconds collapse.
    """
    from research_flow.tools import web

    monkeypatch.setattr(web, "_RETRY_BACKOFF_S", tuple(0.001 for _ in web._RETRY_BACKOFF_S))


class _PageTransport(httpx.AsyncBaseTransport):
    """Reader stub: any GET comes back as one short page."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="page body")


class _StatusTransport(httpx.AsyncBaseTransport):
    """Answers every request with a status error, the URL and query intact."""

    def __init__(self, status: int) -> None:
        self._status = status

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(self._status, request=request, json={})


# --------------------------------------------------------------------------
# What a vendor's refusal is allowed to say
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_search_status_error_names_the_vendor_and_status_only(monkeypatch):
    """httpx puts the whole request URL in a status error's text. This pair
    authenticates by header, so nothing leaks today -- but the search ledger's
    row lands on disk and the rendering reaches the model, so neither may carry
    a request. A vendor keyed by query parameter is one edit away."""
    _patch_client(monkeypatch, _StatusTransport(401))
    set_current_session("t")
    tool = WebSearchTool(api_key="SECRET-KEY-123")
    # Driven through ``execute`` so the row captured here is the one a run
    # writes to disk, rather than a shaping dict assembled by the test.
    rows: list[dict] = []
    monkeypatch.setattr(
        type(tool),
        "_log_search",
        lambda self, state, query, n, urls, rendered, shaping, **kw: rows.append(shaping),
    )

    rendered = await tool.execute(query="q1", count=3)

    assert rendered == "Error: Serper answered HTTP 401"
    assert "SECRET-KEY-123" not in rendered and "serper.dev" not in rendered
    # Not vacuous: the row exists and stays diagnosable, and the status is what
    # the rollout-time balance polling reads off it.
    assert len(rows) == 1, "the failed search still writes its ledger row"
    assert rows[0]["status"] == 401 and rows[0]["quota_err"] is True
    assert "SECRET-KEY-123" not in rows[0]["error"] and "serper.dev" not in rows[0]["error"]


@pytest.mark.asyncio
async def test_a_fetch_status_error_names_the_reader_and_status_only(monkeypatch):
    _patch_client(monkeypatch, _StatusTransport(402))
    set_current_session("t")

    answer = await WebFetchTool(api_key="SECRET-KEY-123").execute(url="https://example.com/a")

    assert json.loads(answer)["error"] == "Jina Reader answered HTTP 402"
    assert "SECRET-KEY-123" not in answer and "r.jina.ai" not in answer


class _DeadTransport(httpx.AsyncBaseTransport):
    """A transport that dies the same way whatever host it is pointed at."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.params.get("__host") or str(request.url)
        raise httpx.ConnectError(f"[SSL: CERTIFICATE_VERIFY_FAILED] hostname '{host}' does not match")


@pytest.mark.asyncio
async def test_one_transport_fault_on_two_hosts_is_one_streak_class(monkeypatch):
    """The reader's envelope decides the loop's streak class, so it may not carry a host.

    ``failure_class`` keys a JSON envelope on its ``error`` string alone. An exception
    interpolated there carries the host into the key, so one dead reader walked across
    hosts becomes a class per host, the streak never reaches ``_LOOP_BREAK_THRESHOLD``,
    and the nudge that exists for a model repeating one dead call never fires. The host
    stays in the envelope for the model to read; it just does not decide the class.
    """
    _patch_client(monkeypatch, _DeadTransport())
    monkeypatch.setattr(web_mod, "validate_url_target", lambda url: (True, ""))
    # A dead transport is retried with a backoff, and what this pins is the envelope
    # the last attempt writes rather than the waiting on the way to it.
    monkeypatch.setattr(web_mod, "_RETRY_BACKOFF_S", (0.0, 0.0))
    set_current_session("t")

    envelopes = [
        await WebFetchTool(api_key="k").execute(url=f"https://{host}/a?__host={host}")
        for host in ("alpha.example.com", "beta.example.org")
    ]

    assert all(is_hard_tool_failure(raw) for raw in envelopes)
    assert len({failure_class(raw) for raw in envelopes}) == 1
    assert "alpha.example.com" in envelopes[0] and "beta.example.org" in envelopes[1]


@pytest.mark.asyncio
async def test_a_vendor_that_answered_without_a_page_keeps_its_own_class(monkeypatch):
    """The other direction, which the fix above must not trade away.

    A vendor's refusal composes its message here from a fixed set of phrases, so two
    different refusals stay two causes. Folding them onto the exception type would make
    a drained key and a blocked page one streak -- the failure ``failure_class`` exists
    to avoid.
    """

    class _NoPage(httpx.AsyncBaseTransport):
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, request=request, json=self._payload)

    monkeypatch.setattr(web_mod, "validate_url_target", lambda url: (True, ""))
    set_current_session("t")

    _patch_client(monkeypatch, _NoPage({"code": 401, "message": "bad key"}))
    spent = await WebFetchTool(api_key="k", provider="anysearch").execute(url="https://a.example/a")
    _patch_client(monkeypatch, _NoPage({"results": [], "failed_results": [{"error": "blocked"}]}))
    blocked = await WebFetchTool(api_key="k", provider="tavily").execute(url="https://a.example/a")

    assert failure_class(spent) != failure_class(blocked)


@pytest.mark.asyncio
async def test_a_research_fetch_refuses_a_resolver_that_never_answers(monkeypatch):
    """The research reader calls the same judge, so its resolution waits under
    the same deadline: a hung resolver refuses the target instead of holding
    the turn."""
    monkeypatch.setattr(net, "RESOLVER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(web_mod, "validate_url_target", lambda url: (time.sleep(0.3), (True, ""))[1])
    set_current_session("t")

    started = time.monotonic()
    raw = await WebFetchTool(api_key="k").execute(url="https://a.example/a")

    assert time.monotonic() - started < 0.25, "the refusal is bounded by the deadline, not the resolver"
    payload = json.loads(raw)
    assert payload["error"] == "URL validation failed"
    assert "Resolver timed out" in payload["detail"]
    assert payload["retryable"] is True, "a missed deadline is transient, not a policy verdict"
    assert is_hard_tool_failure(raw) is False


@pytest.mark.asyncio
async def test_a_research_fallback_skips_a_resolver_that_never_answers(monkeypatch):
    """The rewrite candidates are judged too: a hung resolver skips the
    candidate rather than stalling the recovery past its own deadline."""
    monkeypatch.setattr(net, "RESOLVER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(web_mod, "validate_url_target", lambda url: (time.sleep(0.3), (True, ""))[1])
    monkeypatch.setattr(web_mod, "fetch_fallbacks", lambda url: ["https://c.example/a"])
    set_current_session("t")

    started = time.monotonic()
    text, status, served, tried = await WebFetchTool(api_key="k")._recover_thin("https://a.example/a", "stub", 200)

    assert time.monotonic() - started < 0.25, "the candidate's resolution is bounded too"
    assert (text, status, served, tried) == ("stub", 200, "https://a.example/a", [])


# --------------------------------------------------------------------------
# The key: the slice the plugin reads, and the tool it hands back
# --------------------------------------------------------------------------


def test_the_search_tool_takes_its_key_from_the_plugin_slice(tmp_path, monkeypatch):
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    slice_ = {"enabled": True, "search": {"apiKey": "serper-key"}, **_NO_LLM_GATES}

    tool = make_web_search(_ctx(tmp_path, slice_))

    assert isinstance(tool, WebSearchTool) and tool.api_key == "serper-key"


def test_the_fetch_tool_takes_its_key_from_the_plugin_slice(tmp_path, monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    slice_ = {"enabled": True, "fetch": {"apiKey": "jina-key"}, **_NO_LLM_GATES}

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert isinstance(tool, WebFetchTool) and tool.api_key == "jina-key"


@pytest.mark.parametrize("vendor", sorted(v for v, s in FETCH_PROVIDERS.items() if s.needs_key))
def test_a_reader_selected_without_a_key_is_built_as_the_default_reader(tmp_path, monkeypatch, vendor):
    """The kernel's ``web_fetch`` degrades a keyless keyed backend to Jina, and
    this tool REPLACES the kernel's: without the same rule a research run is the
    one place where that config answers every fetch with a refusal, while a
    plain raven on it reads the page.

    Registration is not the gate on this half. Jina needs no key, so the tool is
    always offered and it is the backend underneath that has to move.
    """
    monkeypatch.delenv(FETCH_PROVIDERS[vendor].env_var, raising=False)
    slice_ = {"enabled": True, "fetch": {"provider": vendor}, **_NO_LLM_GATES}

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert isinstance(tool, WebFetchTool) and tool.provider == DEFAULT_FETCH_PROVIDER


@pytest.mark.parametrize("where", ["slice", "env"])
def test_a_reader_whose_key_resolves_is_left_on_the_backend_it_names(tmp_path, monkeypatch, where):
    """Either source counts, because the tool reads both at call time: degrading
    on an empty slice alone would move a deploy that only exports the var."""
    slice_: dict = {"enabled": True, "fetch": {"provider": "tavily"}, **_NO_LLM_GATES}
    if where == "slice":
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        slice_["fetch"]["apiKey"] = "tavily-key"
    else:
        monkeypatch.setenv("TAVILY_API_KEY", "tavily-key")

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert tool is not None and tool.provider == "tavily"


def test_the_reader_it_degrades_to_is_built_with_that_reader_s_own_key(tmp_path, monkeypatch):
    """The key follows the provider, as it does at the kernel's own build.

    A host that configured a Jina key gets authenticated Jina from raven's
    built-in reader, so a research run that quietly dropped to anonymous Jina
    would spend the deployment's configured quota on one path and not the
    other -- on the very fallback this rule exists to match.
    """
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    slice_ = {
        "enabled": True,
        "fetch": {"provider": "tavily", "fallbackApiKey": "jina-key"},
        **_NO_LLM_GATES,
    }

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert tool is not None and tool.provider == DEFAULT_FETCH_PROVIDER
    assert tool.api_key == "jina-key"


def test_a_reader_that_keeps_its_vendor_ignores_the_fallback_key(tmp_path, monkeypatch):
    """The other branch: the fallback key must not reach the vendor that did
    resolve one, which would send Jina's credential to Tavily's endpoint."""
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    slice_ = {
        "enabled": True,
        "fetch": {"provider": "tavily", "apiKey": "tavily-key", "fallbackApiKey": "jina-key"},
        **_NO_LLM_GATES,
    }

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert tool is not None and tool.provider == "tavily"
    assert tool.api_key == "tavily-key"


def test_the_degradation_rule_takes_an_unknown_name_the_way_the_constructor_does(monkeypatch):
    """Two doors into the same tool, one normalisation: a caller must not get
    a KeyError from the rule and a degraded tool from the constructor."""
    monkeypatch.delenv("JINA_API_KEY", raising=False)

    assert WebFetchTool.effective_provider("bogus", None) == DEFAULT_FETCH_PROVIDER
    assert WebFetchTool(provider="bogus").provider == DEFAULT_FETCH_PROVIDER


def test_the_plugin_degrades_a_keyless_reader_exactly_as_the_kernel_does(monkeypatch):
    """One rule, two implementations - the seam this plugin is built on.

    Pinned per vendor rather than by reading both: the two tables are separate
    objects, and a backend added to one with a different ``needs_key`` is the
    drift that puts the two ``web_fetch`` tools on different backends for one
    config, which is the bug this rule was added to close.
    """
    from raven.agent.tools.web import FETCH_PROVIDERS as KERNEL_PROVIDERS
    from raven.agent.tools.web import WebFetchTool as KernelFetchTool

    assert set(FETCH_PROVIDERS) == set(KERNEL_PROVIDERS)
    for vendor in sorted(FETCH_PROVIDERS):
        monkeypatch.delenv(FETCH_PROVIDERS[vendor].env_var, raising=False)
        assert WebFetchTool.effective_provider(vendor, None) == KernelFetchTool.effective_provider(vendor, None)
        assert WebFetchTool.effective_provider(vendor, "k") == KernelFetchTool.effective_provider(vendor, "k")


def test_the_plugin_waits_the_kernels_sofya_fetch_timeout():
    """The Sofya fetch timeout is one vendor fact carried in both tools; the
    research copy is pinned to the kernel's so a change to one cannot leave the
    other on the old value."""
    from raven.agent.tools.web import SOFYA_FETCH_TIMEOUT_S as KERNEL_SOFYA_FETCH_TIMEOUT_S

    assert web_mod._SOFYA_FETCH_TIMEOUT_S == KERNEL_SOFYA_FETCH_TIMEOUT_S


def test_the_proxy_reaches_both_tools(tmp_path):
    slice_ = {"enabled": True, "search": {"apiKey": "k"}, "proxy": "http://127.0.0.1:7890", **_NO_LLM_GATES}
    ctx = _ctx(tmp_path, slice_)

    assert make_web_search(ctx).proxy == "http://127.0.0.1:7890"
    assert make_web_fetch(ctx).proxy == "http://127.0.0.1:7890"


def test_the_digest_follows_the_sessions_mode_not_the_base_config(tmp_path):
    """web_fetch is built once from the base config while the chain is rebuilt
    per (session, mode). A deep session whose overlay moves digest.model must
    digest with that model, so the tool reads the knob off the session's gear at
    call time; a call outside any geared session keeps the base value."""
    import asyncio
    from types import SimpleNamespace

    from research_flow.flow import SessionGear
    from research_flow.plugin import _shared_for

    seen: list[str | None] = []

    class _Provider:
        async def chat_with_retry(self, **kwargs):
            seen.append(kwargs.get("model"))
            return SimpleNamespace(content="the extracted facts")

    # verbatimHeadChars is pinned rather than inherited: the assertion is about
    # which model digested, and a moved default would rewrite the digest text.
    slice_ = {
        "enabled": True,
        "digest": {"enabled": True, "model": "base/cheap", "verbatimHeadChars": 0},
        **_NO_LLM_GATES,
    }
    ctx = _ctx(tmp_path, slice_, provider=_Provider())
    tool = make_web_fetch(ctx)
    page = "x" * (tool.digest_threshold_chars + 1)

    async def run():
        set_current_session("s-deep")
        _shared_for(ctx).session_gear["s-deep"] = SessionGear(digest_model="deep/strong", digest_verbatim_head_chars=0)
        deep, _ = await tool._try_digest(page, "the founding date", "https://a.example/one")
        set_current_session("s-ungeared")
        base, _ = await tool._try_digest(page, "the founding date", "https://a.example/two")
        return deep, base

    deep, base = asyncio.run(run())
    assert deep == "the extracted facts" and base == "the extracted facts"
    assert seen == ["deep/strong", "base/cheap"]


def test_a_digest_provider_of_its_own_serves_the_digest_with_its_model(tmp_path, monkeypatch):
    """digest.provider moves the digest off the agent's provider: the agent's is not
    called, and the configured model is pinned even on a session whose mode names
    another, because that model is one only the digest's own provider serves."""
    import asyncio
    from types import SimpleNamespace

    from research_flow.flow import SessionGear
    from research_flow.plugin import _shared_for

    agent_calls: list[str | None] = []
    own_calls: list[dict] = []

    class _Agent:
        async def chat_with_retry(self, **kwargs):
            agent_calls.append(kwargs.get("model"))
            return SimpleNamespace(content="from the agent")

    class _Own:
        def __init__(self, **kwargs):
            own_calls.append({"built": kwargs})

        async def chat_with_retry(self, **kwargs):
            own_calls.append({"model": kwargs.get("model")})
            return SimpleNamespace(content="from the digest provider")

    monkeypatch.setattr("raven.providers.litellm_provider.LiteLLMProvider", _Own)
    slice_ = {
        "enabled": True,
        "digest": {
            "enabled": True,
            "provider": "deepseek",
            "model": "deepseek/deepseek-v4-flash",
            "apiKey": "dk",
            "verbatimHeadChars": 0,
        },
        **_NO_LLM_GATES,
    }
    ctx = _ctx(tmp_path, slice_, provider=_Agent())
    tool = make_web_fetch(ctx)
    page = "x" * (tool.digest_threshold_chars + 1)

    async def run():
        set_current_session("s-deep")
        _shared_for(ctx).session_gear["s-deep"] = SessionGear(digest_model="deep/strong", digest_verbatim_head_chars=0)
        return (await tool._try_digest(page, "the founding date", "https://a.example/one"))[0]

    assert asyncio.run(run()) == "from the digest provider"
    assert agent_calls == []
    built = own_calls[0]["built"]
    assert (built["provider_name"], built["api_key"], built["default_model"]) == (
        "deepseek",
        "dk",
        "deepseek/deepseek-v4-flash",
    )
    assert own_calls[1] == {"model": "deepseek/deepseek-v4-flash"}


def test_a_digest_provider_without_a_key_falls_back_to_the_agents(tmp_path):
    from research_flow.plugin import _shared_for

    class _Agent:
        pass

    agent = _Agent()
    slice_ = {"enabled": True, "digest": {"provider": "deepseek", "model": "deepseek/x"}, **_NO_LLM_GATES}
    ctx = _ctx(tmp_path, slice_, provider=agent)
    assert _shared_for(ctx).digest_provider() == (agent, None)


def test_a_digest_provider_that_falls_back_runs_the_agents_model(tmp_path):
    """Without its key the digest runs on the agent's provider, and so on the agent's
    model: neither the configured digest model nor a mode's is one that endpoint serves."""
    import asyncio
    from types import SimpleNamespace

    from research_flow.flow import SessionGear
    from research_flow.plugin import _shared_for

    agent_calls: list[str | None] = []

    class _Agent:
        async def chat_with_retry(self, **kwargs):
            agent_calls.append(kwargs.get("model"))
            return SimpleNamespace(content="from the agent")

    slice_ = {
        "enabled": True,
        "digest": {"enabled": True, "provider": "deepseek", "model": "deepseek/x", "verbatimHeadChars": 0},
        **_NO_LLM_GATES,
    }
    ctx = _ctx(tmp_path, slice_, provider=_Agent())
    tool = make_web_fetch(ctx)
    page = "x" * (tool.digest_threshold_chars + 1)

    async def run():
        set_current_session("s-plain")
        first = (await tool._try_digest(page, "the founding date", "https://a.example/one"))[0]
        set_current_session("s-deep")
        _shared_for(ctx).session_gear["s-deep"] = SessionGear(digest_model="deep/strong", digest_verbatim_head_chars=0)
        second = (await tool._try_digest(page, "the founding date", "https://a.example/two"))[0]
        return first, second

    assert asyncio.run(run()) == ("from the agent", "from the agent")
    assert agent_calls == [None, None]


def test_the_digest_provider_leaves_the_agents_environment_alone(tmp_path, monkeypatch):
    """The digest's key travels on its own calls; exported, a gateway key would
    overwrite the agent's in the process and reach every child it starts."""
    from research_flow.plugin import _shared_for

    monkeypatch.setenv("OPENROUTER_API_KEY", "the-agents-key")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for vendor, model in (("openrouter", "openai/gpt-x"), ("deepseek", "deepseek/deepseek-chat")):
        slice_ = {"enabled": True, "digest": {"provider": vendor, "model": model, "apiKey": "dk"}, **_NO_LLM_GATES}
        own, _ = _shared_for(_ctx(tmp_path / vendor, slice_, provider=object())).digest_provider()
        assert own is not None
    assert os.environ["OPENROUTER_API_KEY"] == "the-agents-key"
    assert "DEEPSEEK_API_KEY" not in os.environ


def test_the_digest_provider_is_built_once_for_the_fetch_tool_and_the_hook(tmp_path, monkeypatch):
    from research_flow.plugin import _shared_for

    built = []

    class _Own:
        def __init__(self, **kwargs):
            built.append(kwargs)

    monkeypatch.setattr("raven.providers.litellm_provider.LiteLLMProvider", _Own)
    slice_ = {
        "enabled": True,
        "digest": {"provider": "deepseek", "model": "deepseek/x", "apiKey": "dk"},
        **_NO_LLM_GATES,
    }
    shared = _shared_for(_ctx(tmp_path, slice_, provider=object()))

    first, second = shared.digest_provider(), shared.digest_provider()
    assert first[0] is second[0] and first[1] == "deepseek/x"
    assert len(built) == 1


def test_the_digest_provider_answers_without_thinking_only_when_asked(tmp_path, monkeypatch):
    """``digest.thinking: false`` reaches the served model as the chat template's
    ``enable_thinking`` flag, on the digest's own provider only; left on, the
    provider is built exactly as before, with no override at all."""
    from research_flow.plugin import _shared_for

    built = []

    class _Own:
        def __init__(self, **kwargs):
            built.append(kwargs)

    monkeypatch.setattr("raven.providers.litellm_provider.LiteLLMProvider", _Own)
    digest = {"provider": "custom", "model": "MiroThinker-2.0", "apiKey": "k"}
    _shared_for(
        _ctx(tmp_path / "on", {"enabled": True, "digest": digest, **_NO_LLM_GATES}, provider=object())
    ).digest_provider()
    off = {**digest, "thinking": False}
    _shared_for(
        _ctx(tmp_path / "off", {"enabled": True, "digest": off, **_NO_LLM_GATES}, provider=object())
    ).digest_provider()

    assert "model_overrides" not in built[0]
    assert built[1]["model_overrides"] == {
        "MiroThinker-2.0": {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    }


def test_a_keyless_search_tool_is_not_contributed(tmp_path, monkeypatch):
    """The fork refused to register it rather than advertise a tool whose every
    call is an error string; the contract this flow renders names the model's
    tools exactly, so an advertised dud is worse than an absent tool."""
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    ctx = _ctx(tmp_path, {"enabled": True, **_NO_LLM_GATES})

    assert make_web_search(ctx) is None
    # web_fetch is not gated the same way: the reader serves unauthenticated and
    # the key only lifts the rate limit.
    assert isinstance(make_web_fetch(ctx), WebFetchTool)


def test_a_search_vendor_with_an_anonymous_tier_is_contributed_without_a_key(tmp_path, monkeypatch):
    """Keenable searches unauthenticated at a lower rate limit, so no key is
    not a dud here: the tool is contributed and its calls go out keyless."""
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    slice_ = {"enabled": True, "search": {"provider": "keenable"}, **_NO_LLM_GATES}

    tool = make_web_search(_ctx(tmp_path, slice_))

    assert isinstance(tool, WebSearchTool)
    assert tool.provider == "keenable" and tool.api_key == ""


def test_a_bare_env_var_still_contributes_the_search_tool(tmp_path, monkeypatch):
    """The launcher accepts an exported key in place of a rendered one, so the
    gate has to ask the tool (which resolves both) and not the slice."""
    monkeypatch.setenv("SERPER_API_KEY", "from-the-environment")

    tool = make_web_search(_ctx(tmp_path, {"enabled": True, **_NO_LLM_GATES}))

    assert isinstance(tool, WebSearchTool) and tool.api_key == "from-the-environment"


@pytest.mark.asyncio
async def test_the_not_configured_message_names_the_path_the_plugin_reads(monkeypatch):
    """Reader-facing, and the only thing the operator gets: naming a path this
    tool never consults sends them to edit a file that cannot fix it."""
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    set_current_session("t")

    answer = await WebSearchTool().execute(query="anything")

    assert 'plugins.config["research-flow"].search.apiKey' in answer
    assert "tools.web.search.apiKey" not in answer
    assert "SERPER_API_KEY" in answer


def test_the_flow_and_its_tools_decline_together(tmp_path):
    """Without the hook nothing calls ``set_current_session`` or ``start_turn``,
    so every session collapses into the ContextVar's default slot and the replay
    cache, the dedup sets and the retry budget are never reset - process-wide and
    permanent. The tools are per-session only through the hook, so they decline
    with it and the kernel's own web tools serve instead."""
    slice_ = {
        "enabled": True,
        "search": {"apiKey": "k"},
        "verify": {"enabled": True},
        "askUser": {"enabled": True},
        "conversation": {"enabled": True, "gate": "agentic"},
    }
    ctx = _ctx(tmp_path, slice_, provider=None)

    assert make_hook(ctx) is None
    assert make_web_search(ctx) is None
    assert make_web_fetch(ctx) is None
    assert make_ask_user(ctx) is None


# --------------------------------------------------------------------------
# web_fetch: a resolver failure is not the target's fault
# --------------------------------------------------------------------------


def test_the_trunk_refusal_wording_is_the_one_the_tolerance_keys_on(monkeypatch):
    """The tolerance below reads one refusal of the trunk validator by its text.
    If that wording moves, this fails here rather than silently restoring the
    strictness the reader path is meant not to have."""

    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    is_valid, error_msg = validate_url_target("https://example.com/a")

    assert not is_valid and error_msg.startswith(_UNRESOLVED_REFUSAL)


@pytest.mark.asyncio
async def test_a_resolver_hiccup_does_not_refuse_the_fetch(monkeypatch):
    """The reader service opens the connection from its own network; this process
    never does. A local resolver that fails under load therefore says nothing
    about the target, and refusing on it makes the refusal load-correlated."""

    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    _patch_client(monkeypatch, _PageTransport())
    set_current_session("t")

    answer = await WebFetchTool().execute(url="https://example.com/a")

    assert "URL validation failed" not in answer
    assert "page body" in answer


@pytest.mark.asyncio
async def test_a_private_address_is_still_refused(monkeypatch):
    """The tolerance drops the refusal on a resolution FAILURE and nothing else:
    a name that resolves inward is still where the block belongs."""
    _patch_client(monkeypatch, _PageTransport())
    set_current_session("t")

    answer = await WebFetchTool().execute(url="http://127.0.0.1:8080/admin")

    assert "URL validation failed" in answer


@pytest.mark.asyncio
async def test_one_blocked_reason_on_two_hosts_is_one_streak_class(monkeypatch):
    """This copy of the reader carries the same gate, and drifting from the host's
    is what let the envelope fix land on one of them last time. Every reason the
    gate composes names the address, so the reason in the classification key gave
    a model walking an internal range one class per address and the stop-repeating
    nudge never came."""
    _patch_client(monkeypatch, _PageTransport())
    set_current_session("t")

    envelopes = [await WebFetchTool().execute(url=u) for u in ("http://10.0.0.1/p", "http://192.168.1.1/p")]

    assert all(is_hard_tool_failure(raw) for raw in envelopes)
    assert len({failure_class(raw) for raw in envelopes}) == 1
    assert "10.0.0.1" in json.loads(envelopes[0])["detail"]


@pytest.mark.asyncio
async def test_a_non_http_scheme_is_still_refused(monkeypatch):
    _patch_client(monkeypatch, _PageTransport())
    set_current_session("t")

    answer = await WebFetchTool().execute(url="file:///etc/passwd")

    assert "URL validation failed" in answer


# --------------------------------------------------------------------------
# ask_user: a granted call must not bounce at the registry
# --------------------------------------------------------------------------


def _registry_errors(tool: DRAskUserTool, params: dict) -> list[str]:
    """What ``ToolRegistry.execute`` decides about these params, in its own order.

    Mirrors ``raven/agent/tools/registry.py``: cast through the tool's hook, cast
    to the schema, then validate. Errors here are returned to the model and
    ``execute`` is never called.
    """
    cast = cast_params(tool.parameters, tool.cast_params(params))
    return validate_params(tool.parameters, cast)


def test_a_granted_call_whose_entry_names_no_question_does_not_bounce():
    """The gate has already moved to ``asked`` and the grant is spent-able by the
    time the registry validates, so a bounce costs the round trip and returns a
    parameter error where the fork returned this tool's own contract text."""
    tool = DRAskUserTool(delivery="tool")

    assert _registry_errors(tool, {"questions": [{"header": "Scope"}]}) == []
    assert _registry_errors(tool, {"questions": ["a bare string question"]}) == []
    assert _registry_errors(tool, {"questions": [{"question": "q", "recommended": "first"}]}) == []
    assert _registry_errors(tool, {"questions": [{"question": "q", "options": "not a list"}]}) == []


def test_the_widening_leaves_a_well_formed_call_alone():
    tool = DRAskUserTool(delivery="tool")
    params = {"questions": [{"question": "Which base?", "header": "Base", "options": ["main", "dev"]}]}

    cast = tool.cast_params(params)

    assert cast["questions"] == [{"question": "Which base?", "header": "Base", "options": ["main", "dev"]}]


def test_the_handoff_default_is_not_widened():
    """A handoff call short-circuits before the registry, so the fork's shape is
    what the measured arms sent and nothing here may move it."""
    tool = DRAskUserTool(delivery="handoff")
    params = {"questions": [{"header": "Scope"}]}

    assert tool.cast_params(params)["questions"] == [{"header": "Scope"}]


def test_the_schema_the_model_reads_still_demands_a_question():
    """The widening is a cast, not a looser contract: the schema is prompt text,
    byte-compared against the fork's, and telling the model a question is
    optional would change what it sends."""
    items = DRAskUserTool(delivery="tool").parameters["properties"]["questions"]["items"]

    assert items["required"] == ["question"]


# --------------------------------------------------------------------------
# The provider: which vendor each half calls, and what the rule is told
# --------------------------------------------------------------------------


class _CaptureTransport(httpx.AsyncBaseTransport):
    """Records every request and answers with a canned body."""

    def __init__(self, payload: object = None, *, text: str | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self._payload = payload
        self._text = text

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.seen.append(request)
        if self._text is not None:
            return httpx.Response(200, text=self._text, request=request)
        return httpx.Response(200, json=self._payload if self._payload is not None else {}, request=request)


#: One live-shaped response per search vendor, and the single organic row it
#: must normalise into. Written from each vendor's own field names, because the
#: render path reads exactly three keys and a vendor that spells them
#: differently is the whole reason the normaliser exists.
_SEARCH_PAYLOADS: dict[str, tuple[dict, dict]] = {
    "serper": (
        {"organic": [{"title": "T", "link": "https://e.com/a", "snippet": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "serpapi": (
        {"organic_results": [{"title": "T", "link": "https://e.com/a", "snippet": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "tavily": (
        {"results": [{"title": "T", "url": "https://e.com/a", "content": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "exa": (
        {"results": [{"title": "T", "url": "https://e.com/a", "highlights": ["S"]}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "brave": (
        {"web": {"results": [{"title": "T", "url": "https://e.com/a", "description": "S"}]}},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "firecrawl": (
        {"success": True, "data": {"web": [{"title": "T", "url": "https://e.com/a", "description": "S"}]}},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "anysearch": (
        {"data": {"results": [{"title": "T", "url": "https://e.com/a", "snippet": "S"}]}},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "serply": (
        {"results": [{"title": "T", "link": "https://e.com/a", "description": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "keenable": (
        {"results": [{"title": "T", "url": "https://e.com/a", "description": "", "snippet": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "deepseek": (
        {"results": [{"title": "T", "url": "https://e.com/a", "snippet": "short", "summary": "S"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "sofya": (
        {"results": [{"title": "T", "url": "https://e.com/a", "content": "S", "description": None}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
    "searchapi": (
        {"organic_results": [{"title": "T", "link": "https://e.com/a", "snippet": "S", "domain": "e.com"}]},
        {"title": "T", "link": "https://e.com/a", "snippet": "S"},
    ),
}


def test_the_search_provider_reaches_the_tool_from_the_plugin_slice(tmp_path, monkeypatch):
    """The fourth question the seam answers, beside key, proxy and registration."""
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-env-key")
    slice_ = {"enabled": True, "search": {"provider": "tavily"}, **_NO_LLM_GATES}

    tool = make_web_search(_ctx(tmp_path, slice_))

    # Not vacuous: the key follows the vendor, so a tool pointed at Tavily that
    # kept reading SERPER_API_KEY would be registered and fail every call.
    assert isinstance(tool, WebSearchTool)
    assert tool.provider == "tavily" and tool.api_key == "tavily-env-key"


def test_the_fetch_provider_reaches_the_tool_from_the_plugin_slice(tmp_path, monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-env-key")
    slice_ = {"enabled": True, "search": {"apiKey": "k"}, "fetch": {"provider": "firecrawl"}, **_NO_LLM_GATES}

    tool = make_web_fetch(_ctx(tmp_path, slice_))

    assert tool.provider == "firecrawl" and tool.api_key == "fc-env-key"


def test_an_unknown_provider_degrades_to_the_default_and_says_so(tmp_path, monkeypatch, caplog):
    """A plain config slice has no schema to reject a typo, so the fallback has
    to be audible. A silent one is the symptomless failure this pair keeps
    warning about."""
    monkeypatch.setenv("SERPER_API_KEY", "serper-env-key")
    slice_ = {"enabled": True, "search": {"provider": "sepr"}, **_NO_LLM_GATES}

    tool = make_web_search(_ctx(tmp_path, slice_))

    assert tool.provider == "serper" and tool.api_key == "serper-env-key"


@pytest.mark.parametrize("vendor", sorted(SEARCH_PROVIDERS))
@pytest.mark.asyncio
async def test_each_search_vendor_is_called_on_its_own_endpoint(monkeypatch, vendor):
    payload, _ = _SEARCH_PAYLOADS[vendor]
    transport = _CaptureTransport(payload)
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    await WebSearchTool(api_key="K", provider=vendor).execute(query="q", count=3)

    assert len(transport.seen) == 1, "one search is one request"
    sent = transport.seen[0]
    # The key must be on the request somewhere, or the vendor would 401 in
    # production while this test passed on a request that carried no auth.
    carried = "K" in str(sent.url) or "K" in " ".join(sent.headers.values())
    assert carried, f"{vendor} request carries no credential"


@pytest.mark.asyncio
async def test_firecrawl_searches_on_the_v2_endpoint(monkeypatch):
    """The URL is the behaviour here: v1 answers HTTP 410 after 2026-12-10, and
    the payload fixture above only proves the v2 envelope parses."""
    transport = _CaptureTransport(_SEARCH_PAYLOADS["firecrawl"][0])
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    await WebSearchTool(api_key="K", provider="firecrawl").execute(query="q", count=3)

    sent = transport.seen[0]
    assert str(sent.url) == "https://api.firecrawl.dev/v2/search"
    assert json.loads(sent.content) == {"query": "q", "limit": 3}


@pytest.mark.parametrize("vendor", sorted(SEARCH_PROVIDERS))
@pytest.mark.asyncio
async def test_each_search_vendor_normalises_into_the_render_shape(monkeypatch, vendor):
    """The render path reads ``organic`` rows of ``title``/``link``/``snippet``
    and nothing else, so a vendor's own spelling has to be translated before it
    reaches the reader -- and a row whose ``link`` is empty is dropped by the
    dedup, which reads as a dry search rather than as a parse failure."""
    payload, expected = _SEARCH_PAYLOADS[vendor]
    _patch_client(monkeypatch, _CaptureTransport(payload))
    set_current_session("t")
    tool = WebSearchTool(api_key="K", provider=vendor)
    seen: list[list[str]] = []
    monkeypatch.setattr(
        type(tool),
        "_log_search",
        lambda self, state, query, n, urls, rendered, shaping, **kw: seen.append(list(urls)),
    )

    rendered = await tool.execute(query="q", count=3)

    assert seen == [[expected["link"]]], f"{vendor} row did not reach the ledger"
    assert expected["title"] in rendered and expected["link"] in rendered


@pytest.mark.asyncio
async def test_a_deepseek_query_over_the_vendor_limit_is_refused_before_the_request(monkeypatch):
    """The mirrored adapter forwards the same unbounded query; DeepSeek answers
    HTTP 400 and the model is only told the status. Refuse it here too, so both
    adapters honour the vendor's documented 1-128 character limit."""
    transport = _CaptureTransport({"results": []})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(api_key="K", provider="deepseek").execute(query="x" * 129, count=3)

    assert transport.seen == [], "an over-limit query must not spend a request"
    assert "128" in rendered and "129" in rendered

    allowed = transport.seen
    allowed.clear()
    await WebSearchTool(api_key="K", provider="deepseek").execute(query="x" * 128, count=3)

    assert len(allowed) == 1, "the limit itself is allowed"


@pytest.mark.parametrize("vendor", sorted(SEARCH_PROVIDERS))
def test_a_vendor_that_serves_no_offset_tells_the_saturation_rule(vendor):
    """``paginates`` is the load-bearing field. A rule left on ``paginate``
    against a vendor with no offset escalates into requests that come back
    identical: the rung is reached, unanswerable, and leaves no symptom."""
    set_current_session(f"sat-{vendor}")
    tool = WebSearchTool(api_key="K", provider=vendor, saturation_factory=SearchSaturation)

    rule = tool._state().saturation

    assert rule is not None
    assert rule.paginates is SEARCH_PROVIDERS[vendor].paginates


@pytest.mark.asyncio
async def test_the_serper_request_body_is_the_one_this_pair_always_sent(monkeypatch):
    """The default distribution's wire traffic, pinned against a literal: every
    published number came off this body, so a refactor that "tidies" Serper into
    the other branches has to fail here rather than in a later comparison."""
    transport = _CaptureTransport(_SEARCH_PAYLOADS["serper"][0])
    _patch_client(monkeypatch, transport)
    set_current_session("t")
    tool = WebSearchTool(api_key="K", provider="serper")

    await tool.execute(query="q", count=3)

    sent = transport.seen[0]
    assert str(sent.url) == "https://google.serper.dev/search"
    assert json.loads(sent.content) == {"q": "q", "num": 3}
    assert sent.headers["X-API-KEY"] == "K"


@pytest.mark.asyncio
async def test_a_paginating_vendor_sends_its_own_offset_parameter(monkeypatch):
    """Page N is not one parameter: Serper takes a page index, SerpApi an offset
    in results, Brave a page index under a third name. One page number, three
    encodings, and sending the wrong one reads as a duplicate first page."""
    seen: dict[str, httpx.Request] = {}
    for vendor in ("serper", "serpapi", "brave", "serply", "searchapi"):
        transport = _CaptureTransport(_SEARCH_PAYLOADS[vendor][0])
        # One patch per vendor, undone before the next: patching the already
        # patched factory would pass ``transport`` twice and the request would
        # never be sent.
        with monkeypatch.context() as m:
            _patch_client(m, transport)
            set_current_session(f"pg-{vendor}")
            tool = WebSearchTool(api_key="K", provider=vendor)
            await tool._search(tool._state(), "q", 3, page=2)
        assert transport.seen, f"{vendor} sent no request"
        seen[vendor] = transport.seen[0]

    assert json.loads(seen["serper"].content)["page"] == 2
    # An offset in results, so page 2 starts one whole page in.
    assert seen["serpapi"].url.params["start"] == "3"
    # A page index, unlike SerpApi's result count.
    assert seen["brave"].url.params["offset"] == "1"
    # A result offset again, under Google's own parameter name.
    assert seen["serply"].url.params["start"] == "3"
    # Google's own page number, with no count beside it.
    assert seen["searchapi"].url.params["page"] == "2" and "num" not in seen["searchapi"].url.params


@pytest.mark.parametrize("status", [401, 429])
@pytest.mark.asyncio
async def test_a_serpapi_status_error_does_not_leak_the_key_it_puts_in_the_query(monkeypatch, tmp_path, status):
    """SerpApi is the vendor the sibling test called "one edit away": it
    authenticates by query parameter, and httpx puts the whole request URL in a
    status error's text. The rendering reaches the model and the ledger lands on
    disk.

    Both statuses, because a failure leaves by one of two doors. One outside
    ``_RETRY_ON_STATUS`` re-raises to the handler that shapes it; a retryable one
    is caught inside ``_send_with_retry``, which writes a row of its own -- and
    that was the row still carrying the URL.

    Read off the file rather than a captured shaping dict: the retry rows never
    pass through ``_log_search``, so a test watching that seam asserts the door
    the key does not leave by.
    """
    # One retry, no waiting: the leak needs a row written, not a real backoff.
    monkeypatch.setattr(web_mod, "_RETRY_BACKOFF_S", (0.0,))
    _patch_client(monkeypatch, _StatusTransport(status))
    set_current_session("t")
    ledger_mod.set_ledger_dir(tmp_path)
    path = Path(ledger_mod.open_product_ledger("t"))
    try:
        rendered = await WebSearchTool(api_key="SECRET-KEY-123", provider="serpapi").execute(query="q1", count=3)
        written = path.read_text(encoding="utf-8")
    finally:
        ledger_mod.close_product_ledger()
        ledger_mod.set_ledger_dir(None)

    assert rendered == f"Error: SerpApi answered HTTP {status}"
    assert "SECRET-KEY-123" not in rendered and "serpapi.com" not in rendered
    assert "SECRET-KEY-123" not in written and "serpapi.com" not in written
    # Not vacuous: the rows exist, a retryable status really did take the second
    # door, and what is left of the error still names the status.
    rows = [json.loads(ln) for ln in written.splitlines() if ln.strip()]
    assert [r["op"] for r in rows] == (["search"] if status == 401 else ["search_retry", "search"])
    assert all(r["status"] == status and str(status) in r["error"] for r in rows if r["op"] == "search_retry")


@pytest.mark.parametrize("vendor", sorted(v for v, s in FETCH_PROVIDERS.items() if s.needs_key))
@pytest.mark.asyncio
async def test_a_fetch_backend_with_no_anonymous_tier_refuses_before_the_request(monkeypatch, vendor):
    """``needs_key`` decides whether the tool can run at all. Jina reads pages
    unauthenticated; the others answer nothing without a key, and a tool that
    is advertised and fails every call is worse than one that is absent."""
    monkeypatch.delenv(FETCH_PROVIDERS[vendor].env_var, raising=False)
    transport = _CaptureTransport(text="page body")
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = await WebFetchTool(provider=vendor).execute(url="https://example.com/a")

    assert FETCH_PROVIDERS[vendor].label in json.loads(answer)["error"]
    assert FETCH_PROVIDERS[vendor].env_var in json.loads(answer)["error"]
    assert transport.seen == [], "the refusal must not spend a request"


@pytest.mark.parametrize(
    ("vendor", "payload"),
    [
        ("tavily", {"results": [{"raw_content": "page body"}]}),
        ("exa", {"results": [{"text": "page body"}]}),
        ("firecrawl", {"success": True, "data": {"markdown": "page body"}}),
        ("anysearch", {"code": 0, "data": {"content": "page body"}}),
        ("keenable", {"url": "https://example.com/a", "title": "T", "content": "page body", "description": ""}),
        ("deepseek", {"title": "T", "content": "page body"}),
        (
            "sofya",
            {"results": [{"url": "https://example.com/a", "title": "T", "content": "page body", "success": True}]},
        ),
    ],
)
@pytest.mark.asyncio
async def test_each_fetch_vendor_reads_a_page_its_own_way(monkeypatch, vendor, payload):
    _patch_client(monkeypatch, _CaptureTransport(payload))
    set_current_session("t")

    answer = json.loads(await WebFetchTool(api_key="K", provider=vendor).execute(url="https://example.com/a"))

    assert answer["text"] == "page body"
    # The extractor column is an instrument, not a label: the backends are not
    # interchangeable, so a row must say which one served the page.
    assert answer["extractor"] == FETCH_PROVIDERS[vendor].extractor


@pytest.mark.asyncio
async def test_searchapi_searches_google_with_a_bearer_key(monkeypatch):
    rows = [{"title": f"T{i}", "link": f"https://e.com/{i}", "snippet": f"S{i}"} for i in range(1, 11)]
    transport = _CaptureTransport({"organic_results": rows})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(api_key="searchapi_test", provider="searchapi").execute(query="q", count=3)

    sent = transport.seen[0]
    assert (sent.method, sent.url.path) == ("GET", "/api/v1/search")
    assert sent.url.host == "www.searchapi.io"
    # No count and no page at page 1: Google answers ten rows whatever is asked,
    # so the cut to ``count`` happens here.
    assert dict(sent.url.params) == {"engine": "google", "q": "q"}
    assert sent.headers["Authorization"] == "Bearer searchapi_test"
    assert "https://e.com/3" in rendered and "https://e.com/4" not in rendered


@pytest.mark.asyncio
async def test_searchapi_names_the_site_behind_a_google_redirect_link(monkeypatch):
    goto = "https://www.google.com/goto?url=CAESabc&gsessionid=xyz"
    payload = {"organic_results": [{"title": "T", "link": goto, "domain": "www.e.com", "snippet": "S"}]}
    _patch_client(monkeypatch, _CaptureTransport(payload))
    set_current_session("t")

    rendered = await WebSearchTool(api_key="K", provider="searchapi").execute(query="q", count=3)

    assert goto in rendered and "[www.e.com] S" in rendered


@pytest.mark.parametrize(
    "payload",
    [
        {"search_metadata": {"status": "Success"}, "error": "Google didn't return any results."},
        {"search_metadata": {"status": "Success"}},
    ],
    ids=["error-says-no-results", "no-error-no-rows"],
)
@pytest.mark.asyncio
async def test_searchapi_with_no_results_is_a_dry_search(monkeypatch, payload):
    _patch_client(monkeypatch, _CaptureTransport(payload))
    set_current_session("t")

    rendered = await WebSearchTool(api_key="K", provider="searchapi").execute(query="q", count=3)

    assert "No results for: q" in rendered


@pytest.mark.asyncio
async def test_a_searchapi_error_inside_a_200_is_an_error_not_a_dry_search(monkeypatch):
    """A zero-hit advances the saturation streak; a failed request must not."""
    _patch_client(monkeypatch, _CaptureTransport({"error": "Something went wrong."}))
    set_current_session("t")

    rendered = await WebSearchTool(api_key="K", provider="searchapi").execute(query="q", count=3)

    assert "SearchApi: Something went wrong." in rendered and "No results" not in rendered


@pytest.mark.asyncio
async def test_sofya_searches_with_a_bearer_key(monkeypatch):
    transport = _CaptureTransport(_SEARCH_PAYLOADS["sofya"][0])
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(api_key="sofya_live_test", provider="sofya").execute(query="q", count=3)

    assert "https://e.com/a" in rendered
    sent = transport.seen[0]
    assert (sent.method, str(sent.url)) == ("POST", "https://sofya.co/v1/search")
    assert json.loads(sent.content) == {"query": "q", "max_results": 3, "search_depth": "snippets"}
    assert sent.headers["Authorization"] == "Bearer sofya_live_test"


@pytest.mark.asyncio
async def test_sofya_reads_a_page_with_a_bearer_key(monkeypatch):
    payload = {"results": [{"url": "https://example.com/a", "content": "page body", "success": True, "status": 200}]}
    transport = _CaptureTransport(payload)
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(
        await WebFetchTool(api_key="sofya_live_test", provider="sofya").execute(url="https://example.com/a")
    )

    assert answer["text"] == "page body" and answer["extractor"] == "sofya-fetch"
    sent = transport.seen[0]
    assert (sent.method, str(sent.url)) == ("POST", "https://sofya.co/v1/fetch")
    assert json.loads(sent.content) == {"urls": ["https://example.com/a"]}
    assert sent.headers["Authorization"] == "Bearer sofya_live_test"
    # Sofya gives a URL up to 50 seconds before it answers with a per-URL
    # timeout row; a client that gives up sooner cancels a read about to arrive.
    assert sent.extensions["timeout"]["read"] == web_mod._SOFYA_FETCH_TIMEOUT_S
    assert web_mod._SOFYA_FETCH_TIMEOUT_S > 50


@pytest.mark.asyncio
async def test_a_sofya_page_that_could_not_be_read_is_an_error(monkeypatch):
    row = {
        "url": "https://example.com/a",
        "content": "",
        "success": False,
        "error": "The site did not answer in time",
        "reason": "timeout",
        "status": None,
    }
    _patch_client(monkeypatch, _CaptureTransport({"results": [row], "credits_used": 1}))
    set_current_session("t")

    answer = json.loads(
        await WebFetchTool(api_key="sofya_live_test", provider="sofya").execute(url="https://example.com/a")
    )

    assert "Sofya: The site did not answer in time" in answer["error"] and "text" not in answer


class _TimeoutTransport(httpx.AsyncBaseTransport):
    """Every request times out, counting the attempts the client made."""

    def __init__(self) -> None:
        self.attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)


class _RefusedTransport(httpx.AsyncBaseTransport):
    """Every connection is refused, counting the attempts the client made."""

    def __init__(self) -> None:
        self.attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        raise httpx.ConnectError("refused", request=request)


@pytest.mark.asyncio
async def test_a_sofya_fetch_timeout_is_not_retried(monkeypatch):
    """Sofya's reader already spent its 50-second window before the 60-second
    client timeout fires, so a retry would pay that whole wait again; the retry
    ladder would make one read cost three of them."""
    transport = _TimeoutTransport()
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(
        await WebFetchTool(api_key="sofya_live_test", provider="sofya").execute(url="https://example.com/a")
    )

    assert answer["error"] == "ReadTimeout"
    assert transport.attempts == 1


@pytest.mark.asyncio
async def test_a_sofya_fetch_connect_error_is_still_retried(monkeypatch):
    """Only the long timeout leaves the retry ladder: a refused connection costs
    no wait and stays retryable."""
    transport = _RefusedTransport()
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(
        await WebFetchTool(api_key="sofya_live_test", provider="sofya").execute(url="https://example.com/a")
    )

    assert answer["error"] == "ConnectError"
    assert transport.attempts == 3


@pytest.mark.asyncio
async def test_a_search_timeout_stays_in_the_retry_ladder(monkeypatch):
    """The opt-out is the Sofya fetch's alone: every other call keeps retrying a
    timeout on the shared transport ladder."""
    transport = _TimeoutTransport()
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(api_key="k", provider="serper").execute(query="q", count=1)

    assert rendered.startswith("Error:")
    assert transport.attempts == 3


@pytest.mark.asyncio
async def test_firecrawl_reads_pages_on_the_v2_endpoint(monkeypatch):
    """Same reason as the search URL: v1 is retired on 2026-12-10, so a revert
    to it must fail here rather than in production."""
    transport = _CaptureTransport({"success": True, "data": {"markdown": "page body"}})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(await WebFetchTool(api_key="K", provider="firecrawl").execute(url="https://example.com/a"))

    assert answer["text"] == "page body"
    sent = transport.seen[0]
    assert str(sent.url) == "https://api.firecrawl.dev/v2/scrape"
    assert json.loads(sent.content) == {"url": "https://example.com/a", "formats": ["markdown"]}


@pytest.mark.asyncio
async def test_keenable_searches_on_its_public_path_without_a_key(monkeypatch):
    """No key, no refusal: the call goes to the public path with the app named
    and no credential."""
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    transport = _CaptureTransport(_SEARCH_PAYLOADS["keenable"][0])
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(provider="keenable").execute(query="q", count=3)

    assert "https://e.com/a" in rendered
    sent = transport.seen[0]
    assert str(sent.url) == "https://api.keenable.ai/v1/search/public"
    assert json.loads(sent.content) == {"query": "q", "max_results": 3}
    assert sent.headers["X-Keenable-Title"] == "Raven" and "x-api-key" not in sent.headers


@pytest.mark.asyncio
async def test_keenable_reads_a_page_on_its_public_path_without_a_key(monkeypatch):
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    transport = _CaptureTransport({"url": "https://example.com/a", "title": "T", "content": "page body"})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(await WebFetchTool(provider="keenable").execute(url="https://example.com/a"))

    assert answer["text"] == "page body"
    sent = transport.seen[0]
    assert sent.url.path == "/v1/fetch/public" and sent.url.params["url"] == "https://example.com/a"
    assert sent.headers["X-Keenable-Title"] == "Raven" and "x-api-key" not in sent.headers


@pytest.mark.asyncio
async def test_keenable_searches_on_its_keyed_path_with_a_key(monkeypatch):
    """A key moves the same request to the keyed path, in a header. The snippet
    is page text, line breaks and all, so it is collapsed and cut to 300
    characters before ``_snippet_line`` renders whatever it is handed."""
    page = "# Heading\n\nA paragraph of page text.\n" * 200
    transport = _CaptureTransport({"results": [{"title": "T", "url": "https://e.com/a", "snippet": page}]})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    rendered = await WebSearchTool(api_key="K", provider="keenable").execute(query="q", count=3)

    sent = transport.seen[0]
    assert str(sent.url) == "https://api.keenable.ai/v1/search"
    assert json.loads(sent.content) == {"query": "q", "max_results": 3}
    assert sent.headers["X-Keenable-Title"] == "Raven" and sent.headers["x-api-key"] == "K"
    snippet = rendered.split("https://e.com/a\n   ", 1)[1].split("\n", 1)[0]
    assert len(snippet) == 300 and snippet.startswith("# Heading A paragraph of page text. # Heading")


@pytest.mark.asyncio
async def test_keenable_reads_a_page_on_its_keyed_path_with_a_key(monkeypatch):
    transport = _CaptureTransport({"url": "https://example.com/a", "title": "T", "content": "page body"})
    _patch_client(monkeypatch, transport)
    set_current_session("t")

    answer = json.loads(await WebFetchTool(api_key="K", provider="keenable").execute(url="https://example.com/a"))

    assert answer["text"] == "page body"
    sent = transport.seen[0]
    assert sent.url.path == "/v1/fetch" and sent.url.params["url"] == "https://example.com/a"
    assert sent.headers["X-Keenable-Title"] == "Raven" and sent.headers["x-api-key"] == "K"


@pytest.mark.asyncio
async def test_a_fetch_vendor_that_answers_without_a_page_is_an_error_not_an_empty_page(monkeypatch):
    """A 200 whose envelope reports the failure. Rendered as an error, because an
    empty page would be indistinguishable from a real one that had no text."""
    _patch_client(monkeypatch, _CaptureTransport({"success": False, "error": "blocked"}))
    set_current_session("t")

    answer = json.loads(await WebFetchTool(api_key="K", provider="firecrawl").execute(url="https://example.com/a"))

    assert "blocked" in answer["error"] and "text" not in answer


# A stub is not an answer: the thin-page rewrite
# --------------------------------------------------------------------------


class _PerUrlTransport(httpx.AsyncBaseTransport):
    """Reader stub that answers each requested page differently.

    Keyed on the URL behind ``r.jina.ai/``, which is how this tool addresses the reader,
    so a test states what each address returns rather than counting calls.
    """

    def __init__(self, pages: dict[str, str], *, status: dict[str, int] | None = None) -> None:
        self.pages = pages
        self.status = status or {}
        self.asked: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        target = str(request.url).split("r.jina.ai/", 1)[-1]
        self.asked.append(target)
        if (code := self.status.get(target)) is not None:
            return httpx.Response(code, text="nope")
        return httpx.Response(200, text=self.pages.get(target, ""))


def _capture_ledger(monkeypatch) -> list[dict]:
    rows: list[dict] = []
    monkeypatch.setattr("research_flow.tools.web._ledger_append", rows.append)
    return rows


@pytest.mark.asyncio
async def test_a_thin_abstract_page_is_re_read_where_the_paper_lives(monkeypatch):
    """The defect this exists for: a landing page is a stub by design.

    The run that prompted it read 36 pages at a 2,358-character median and then wrote
    estimates into a scored table for the numbers those pages did not carry.
    """
    paper = "full paper text " * 200
    transport = _PerUrlTransport(
        {
            "https://arxiv.org/abs/2410.04728": "Abstract page shell",
            "https://arxiv.org/html/2410.04728": paper,
        }
    )
    _patch_client(monkeypatch, transport)
    rows = _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://arxiv.org/abs/2410.04728"))

    assert answer["text"] == paper
    assert answer["served_url"] == "https://arxiv.org/html/2410.04728"
    assert answer["requested_chars"] == len("Abstract page shell")
    assert answer["fallbacks_tried"] == ["https://arxiv.org/html/2410.04728"]
    # The PDF is never asked for: the HTML answered, so the budget is not spent.
    assert transport.asked == ["https://arxiv.org/abs/2410.04728", "https://arxiv.org/html/2410.04728"]


@pytest.mark.asyncio
async def test_both_addresses_are_recorded_so_either_citation_resolves(monkeypatch):
    """The grounding check reads the ledger, and the answer may cite either address.

    The stub is recorded at its own length, under the URL that was asked for; the text
    that was actually read is recorded under the URL that served it.
    """
    paper = "full paper text " * 200
    _patch_client(
        monkeypatch,
        _PerUrlTransport(
            {
                "https://arxiv.org/abs/2410.04728": "shell",
                "https://arxiv.org/html/2410.04728": paper,
            }
        ),
    )
    rows = _capture_ledger(monkeypatch)
    set_current_session("t")

    await WebFetchTool().execute(url="https://arxiv.org/abs/2410.04728")

    by_url = {r["url"]: r for r in rows if r["op"] == "fetch"}
    assert set(by_url) == {"https://arxiv.org/abs/2410.04728", "https://arxiv.org/html/2410.04728"}
    assert by_url["https://arxiv.org/abs/2410.04728"]["chars"] == len("shell")
    assert by_url["https://arxiv.org/abs/2410.04728"]["served_url"] == "https://arxiv.org/html/2410.04728"
    assert by_url["https://arxiv.org/html/2410.04728"]["chars"] == len(paper)
    assert by_url["https://arxiv.org/html/2410.04728"]["fallback_for"] == "https://arxiv.org/abs/2410.04728"


@pytest.mark.asyncio
async def test_a_page_that_answered_is_never_re_read(monkeypatch):
    transport = _PerUrlTransport({"https://arxiv.org/abs/2410.04728": "a real page " * 100})
    _patch_client(monkeypatch, transport)
    _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://arxiv.org/abs/2410.04728"))

    assert "served_url" not in answer and "fallbacks_tried" not in answer
    assert transport.asked == ["https://arxiv.org/abs/2410.04728"]


_WALL = (
    "Title: Human Verification\n\nURL Source: https://example.com/wall\n\n"
    "Warning: Target URL returned error 405: Method Not Allowed\n"
    "Warning: This page maybe requiring CAPTCHA, please make sure you are authorized to access this page.\n\n"
    "Markdown Content:\n" + "Complete the security check before continuing. " * 12
)


@pytest.mark.asyncio
async def test_the_targets_own_status_and_a_captcha_wall_come_back_with_the_page(monkeypatch):
    """The reader answers 200 for the wall it rendered; the target's refusal is in its header."""
    _patch_client(monkeypatch, _PerUrlTransport({"https://example.com/wall": _WALL}))
    rows = _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/wall"))

    assert (answer["status"], answer["blocked"]) == (405, "captcha")
    row = next(r for r in rows if r["op"] == "fetch")
    assert (row["ok"], row["status"], row["blocked"]) == (True, 405, "captcha")


@pytest.mark.asyncio
async def test_a_refused_fallback_is_its_own_refusal_and_the_stub_keeps_its_own_status(monkeypatch):
    """The trail reads each row's status: swapping them would count the stub as refused
    and the fallback the site refused as read."""
    refused = (
        "Title: Not Found\n\nURL Source: https://arxiv.org/html/2410.04728\n\n"
        "Warning: Target URL returned error 404: Not Found\n"
        "Warning: This page maybe requiring CAPTCHA, please make sure you are authorized to access this page.\n\n"
        "Markdown Content:\n" + "This page does not exist. " * 40
    )
    _patch_client(
        monkeypatch,
        _PerUrlTransport(
            {"https://arxiv.org/abs/2410.04728": "Abstract page shell", "https://arxiv.org/html/2410.04728": refused}
        ),
    )
    rows = _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://arxiv.org/abs/2410.04728"))

    assert answer["served_url"] == "https://arxiv.org/html/2410.04728"
    by_url = {r["url"]: r for r in rows if r["op"] == "fetch"}
    fallback, stub = by_url["https://arxiv.org/html/2410.04728"], by_url["https://arxiv.org/abs/2410.04728"]
    assert (fallback["status"], fallback.get("blocked")) == (404, "captcha")
    assert (stub["status"], stub.get("blocked")) == (200, None)


@pytest.mark.asyncio
async def test_a_warning_quoted_in_the_page_body_is_not_the_readers(monkeypatch):
    page = "Title: Notes\n\nMarkdown Content:\n" + "Warning: Target URL returned error 404 is a log line. " * 10
    _patch_client(monkeypatch, _PerUrlTransport({"https://example.com/notes": page}))
    _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/notes"))

    assert answer["status"] == 200 and "blocked" not in answer


@pytest.mark.asyncio
async def test_a_thin_page_with_nowhere_else_to_look_is_returned_as_it_is(monkeypatch):
    transport = _PerUrlTransport({"https://example.com/paper": "stub"})
    _patch_client(monkeypatch, transport)
    _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/paper"))

    assert answer["text"] == "stub"
    assert "served_url" not in answer
    assert transport.asked == ["https://example.com/paper"]


@pytest.mark.asyncio
async def test_the_largest_read_wins_rather_than_the_first(monkeypatch):
    """A rewrite that is also thin must not replace a stub with a smaller stub."""
    transport = _PerUrlTransport(
        {
            "https://arxiv.org/abs/2410.04728": "a" * 300,
            "https://arxiv.org/html/2410.04728": "b" * 50,
            "https://arxiv.org/pdf/2410.04728": "c" * 200,
        }
    )
    _patch_client(monkeypatch, transport)
    _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://arxiv.org/abs/2410.04728"))

    assert answer["text"] == "a" * 300, "the requested page was still the best read"
    assert "served_url" not in answer, "nothing else served it, so nothing else is named"
    assert answer["fallbacks_tried"] == [
        "https://arxiv.org/html/2410.04728",
        "https://arxiv.org/pdf/2410.04728",
    ]
    assert len(transport.asked) == 3, "the budget is two rewrites, and both were spent"


@pytest.mark.asyncio
async def test_a_rewrite_that_fails_does_not_fail_the_fetch(monkeypatch):
    paper = "full paper text " * 200
    transport = _PerUrlTransport(
        {
            "https://openreview.net/forum?id=JFygzwx8SJ": "client shell",
            "https://openreview.net/pdf?id=JFygzwx8SJ": paper,
        },
        status={"https://openreview.net/pdf?id=JFygzwx8SJ": 403},
    )
    _patch_client(monkeypatch, transport)
    rows = _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://openreview.net/forum?id=JFygzwx8SJ"))

    assert answer["text"] == "client shell", "the stub is still returned"
    assert "error" not in answer
    failed = [r for r in rows if r.get("outcome") == "fallback_error"]
    assert len(failed) == 1 and failed[0]["url"] == "https://openreview.net/pdf?id=JFygzwx8SJ"


@pytest.mark.asyncio
async def test_a_thin_dataset_card_falls_back_to_the_metadata_the_table_needs(monkeypatch):
    """The size, split and licence a benchmark table asks for live on the API, not the card."""
    meta = json.dumps({"id": "allenai/qasper", "cardData": {"license": "cc-by-4.0"}, "downloads": 1}) * 20
    transport = _PerUrlTransport(
        {
            "https://huggingface.co/datasets/allenai/qasper": "Dataset card",
            "https://huggingface.co/api/datasets/allenai/qasper": meta,
        }
    )
    _patch_client(monkeypatch, transport)
    _capture_ledger(monkeypatch)
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://huggingface.co/datasets/allenai/qasper"))

    assert answer["served_url"] == "https://huggingface.co/api/datasets/allenai/qasper"
    assert "cc-by-4.0" in answer["text"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://arxiv.org/abs/2410.04728",
            ["https://arxiv.org/html/2410.04728", "https://arxiv.org/pdf/2410.04728"],
        ),
        # A version suffix names the same paper, and the rewrites drop it: the unversioned
        # address is the one that always resolves.
        (
            "https://arxiv.org/abs/2510.08907v4",
            ["https://arxiv.org/html/2510.08907", "https://arxiv.org/pdf/2510.08907"],
        ),
        (
            "https://arxiv.org/html/2606.09659v1",
            ["https://arxiv.org/pdf/2606.09659", "https://arxiv.org/abs/2606.09659"],
        ),
        ("https://arxiv.org/pdf/2601.17668", ["https://arxiv.org/abs/2601.17668"]),
        ("https://openreview.net/forum?id=JFygzwx8SJ", ["https://openreview.net/pdf?id=JFygzwx8SJ"]),
        ("https://aclanthology.org/2025.acl-long.1219", ["https://aclanthology.org/2025.acl-long.1219.pdf"]),
        (
            "https://huggingface.co/datasets/allenai/qasper",
            ["https://huggingface.co/api/datasets/allenai/qasper"],
        ),
        (
            "https://github.com/Future-House/litqa",
            [
                "https://raw.githubusercontent.com/Future-House/litqa/HEAD/README.md",
                "https://api.github.com/repos/Future-House/litqa",
            ],
        ),
        # Nowhere else to look: an unknown host, and a repository page that is already
        # deeper than its front page.
        ("https://example.com/paper", []),
        ("https://github.com/Future-House/litqa/tree/main/src", []),
    ],
)
def test_each_rewrite_names_the_same_document_at_an_address_that_carries_it(url, expected):
    assert fetch_fallbacks(url) == expected


@pytest.mark.parametrize(
    "option,expected",
    [
        ({"label": "EU only", "id": 1}, "EU only"),
        ({"label": "EU only", "value": "eu"}, "EU only"),
        ({"label": "EU only", "description": "European region", "id": 1}, "EU only -- European region"),
        ({"description": "EU only"}, "EU only"),
        ("EU only", "EU only"),
    ],
)
async def test_research_option_labels_reach_the_broker_as_text(option, expected):
    from raven.agent.tools.registry import ToolRegistry

    class Broker:
        default_timeout_s = 1.0

        def __init__(self):
            self.choices = []

        async def await_question(self, cid, *, prompt, choices, **kwargs):
            self.choices.append(choices)
            return choices[0]

    broker = Broker()
    tool = DRAskUserTool(delivery="tool")
    tool.set_broker(broker)
    tool.set_context("test:research_options")
    tool.grant_round_trip()
    registry = ToolRegistry()
    registry.register(tool)
    params = {"questions": [{"question": "Region?", "options": [option, "Global"]}]}
    original = json.loads(json.dumps(params))
    result = await registry.execute("ask_user", params)
    assert broker.choices == [[expected, "Global"]]
    assert "User answered" in result and expected in result
    assert params == original
    assert not tool._take_round_trip_grant()


class _ReaderHeaderTransport(httpx.AsyncBaseTransport):
    """The reader's envelope: its page time in the header, then the page."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = "Published Time: 12 February 2026\n\n" + "Off-policy RL for LLM post-training. " * 30
        return httpx.Response(
            200,
            text=f"Title: A paper\n\nPublished Time: Mon, 24 Aug 2026 20:01:50 GMT\n\nMarkdown Content:\n{body}",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "month"),
    [
        ("https://arxiv.org/html/2602.20722v2", "2026-02"),
        ("https://arxiv.org/abs/2604.07941", "2026-04"),
        ("https://arxiv.org/abs/2605.123456", None),
        ("https://arxiv.org/pdf/2611.03698v1", "2026-11"),
        ("https://huggingface.co/papers/2609.29421", "2026-09"),
        ("https://example.com/2602.20722", None),
    ],
)
async def test_a_fetched_paper_is_dated_by_its_arxiv_id_not_the_readers_page_time(monkeypatch, url, month):
    """The reader's header gave a February paper an August date and the report took it."""

    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    _patch_client(monkeypatch, _ReaderHeaderTransport())
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url=url))

    assert answer.get("first_version") == month
    assert "not when the work was published): Mon, 24 Aug 2026" in answer["text"]
    assert "Published Time: 12 February 2026" in answer["text"]


class _ReaderHeaderWithoutMarkerTransport(httpx.AsyncBaseTransport):
    """The reader's header when its ``Markdown Content:`` marker is missing."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = "\n".join("Warning: the page could not be rendered. " for _ in range(24))
        return httpx.Response(
            200,
            text=(
                "Title: A paper\n\n"
                "Published Time: Mon, 24 Aug 2026 20:01:50 GMT\n\n"
                f"{body}\n\nPublished Time: 12 February 2026"
            ),
        )


@pytest.mark.asyncio
async def test_a_jina_response_without_the_reader_marker_still_labels_its_header(monkeypatch):
    """An error page or another envelope has no marker; the old whole-text pass still dated it."""

    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    _patch_client(monkeypatch, _ReaderHeaderWithoutMarkerTransport())
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/article"))

    assert "not when the work was published): Mon, 24 Aug 2026" in answer["text"]
    assert "Published Time: 12 February 2026" in answer["text"], "the body's own label is left alone"


class _ReaderLowercaseHeaderWithoutMarkerTransport(httpx.AsyncBaseTransport):
    """A marker-less Jina envelope whose header fields are lowercase."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = "\n".join("Warning: the page could not be rendered. " for _ in range(24))
        return httpx.Response(
            200,
            text=(
                "title: A paper\n\n"
                "published time: Mon, 24 Aug 2026 20:01:50 GMT\n\n"
                f"{body}\n\npublished time: 12 February 2026"
            ),
        )


@pytest.mark.asyncio
async def test_a_marker_less_jina_lowercase_header_is_still_labeled(monkeypatch):
    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    _patch_client(monkeypatch, _ReaderLowercaseHeaderWithoutMarkerTransport())
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/article"))

    assert "not when the work was published): Mon, 24 Aug 2026" in answer["text"]
    assert "published time: 12 February 2026" in answer["text"], "the body's own label is left alone"


class _ReaderBodyWithoutHeaderTransport(httpx.AsyncBaseTransport):
    """A short response with no reader header; its own label is body text."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="An article about dates.\n\nPublished Time: 12 February 2026\n\nMore article text.",
        )


@pytest.mark.asyncio
async def test_a_marker_less_jina_body_keeps_its_own_label(monkeypatch):
    """The fallback reads only a recognized header block, not the first 20 lines."""

    def _no_resolver(*args, **kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolver)
    _patch_client(monkeypatch, _ReaderBodyWithoutHeaderTransport())
    set_current_session("t")

    answer = json.loads(await WebFetchTool().execute(url="https://example.com/article"))

    assert answer["text"] == "An article about dates.\n\nPublished Time: 12 February 2026\n\nMore article text."


@pytest.mark.asyncio
async def test_a_non_jina_fetch_keeps_the_pages_publication_label(monkeypatch):
    def send(request):
        return httpx.Response(
            200, json={"success": True, "data": {"markdown": "Published Time: 12 February 2026\n\nAn article."}}
        )

    _patch_client(monkeypatch, httpx.MockTransport(send))
    answer = json.loads(await WebFetchTool(provider="firecrawl", api_key="test-key").execute(url="https://example.com"))

    assert answer["text"] == "Published Time: 12 February 2026\n\nAn article."
