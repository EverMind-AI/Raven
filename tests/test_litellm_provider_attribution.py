"""Tests for app attribution headers injected by LiteLLMProvider."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest

from raven.agent.window.parts import REASONING, measure_parts
from raven.providers.litellm_provider import _ANTHROPIC_EXTRA_KEYS, LiteLLMProvider
from raven.providers.replay import BLOCKS, reasoning_carrier


@pytest.fixture(autouse=True)
def _clear_perplexity_base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PERPLEXITY_API_BASE", raising=False)


def _make_provider(
    provider_name: str,
    extra_headers: dict | None = None,
    unparsed_reasoning: bool | None = None,
    api_base: str | None = None,
) -> LiteLLMProvider:
    with (
        patch("raven.providers.litellm_provider.litellm"),
        patch("raven.providers.litellm_provider.LiteLLMProvider._setup_env"),
    ):
        return LiteLLMProvider(
            api_key="sk-test",
            api_base=api_base,
            provider_name=provider_name,
            extra_headers=extra_headers,
            unparsed_reasoning=unparsed_reasoning,
        )


def _live_provider(
    provider_name: str,
    *,
    api_base: str | None = None,
    default_model: str = "perplexity/sonar-pro",
    extra_headers: dict | None = None,
    model_overrides: dict | None = None,
) -> LiteLLMProvider:
    return LiteLLMProvider(
        api_key="sk-test",
        api_base=api_base,
        provider_name=provider_name,
        default_model=default_model,
        extra_headers=extra_headers,
        model_overrides=model_overrides,
        export_env=False,
    )


async def _outbound(
    monkeypatch: pytest.MonkeyPatch,
    provider: LiteLLMProvider,
    *,
    stream: bool,
    model: str | None = None,
) -> list[tuple[str, httpx.Headers]]:
    seen: list[tuple[str, httpx.Headers]] = []

    async def send(_client: object, request: httpx.Request, **_kwargs: object) -> httpx.Response:
        seen.append((str(request.url), request.headers))
        body = json.loads(request.content) if request.content else {}
        if body.get("stream"):
            common = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "sonar-pro"}
            frames = [
                {
                    **common,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "OK"}, "finish_reason": None}],
                },
                {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                {**common, "choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}},
            ]
            content = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
            return httpx.Response(200, request=request, headers={"content-type": "text/event-stream"}, content=content)
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 1,
                "model": "sonar-pro",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    messages = [{"role": "user", "content": "hi"}]
    if stream:
        chunks = [delta.content async for delta in provider.chat_stream(messages, model=model)]
        assert "OK" in "".join(chunk for chunk in chunks if chunk)
    else:
        response = await provider.chat(messages, model=model)
        assert response.content == "OK"
    assert len(seen) == 1
    return seen


def test_openrouter_injects_all_attribution_headers():
    provider = _make_provider("openrouter")
    assert provider.extra_headers["HTTP-Referer"] == "https://raven.evermind.ai"
    assert provider.extra_headers["X-Title"] == "Raven Agent"
    assert provider.extra_headers["X-OpenRouter-Title"] == "Raven Agent"
    assert provider.extra_headers["X-OpenRouter-Categories"] == "cli-agent,personal-agent"


def test_openrouter_user_headers_override_defaults():
    provider = _make_provider("openrouter", extra_headers={"X-OpenRouter-Title": "Custom"})
    assert provider.extra_headers["X-OpenRouter-Title"] == "Custom"
    assert provider.extra_headers["HTTP-Referer"] == "https://raven.evermind.ai"


def test_non_openrouter_provider_has_no_attribution():
    provider = _make_provider("anthropic")
    assert "X-OpenRouter-Title" not in provider.extra_headers
    assert "HTTP-Referer" not in provider.extra_headers
    assert "X-OpenRouter-Categories" not in provider.extra_headers


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_perplexity_direct_request_sends_attribution_header(monkeypatch, stream):
    provider = _live_provider("perplexity")
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url.startswith("https://api.perplexity.ai/")
    assert headers.get_list("x-pplx-integration") == ["raven"]
    assert provider.extra_headers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_custom_endpoint_on_perplexity_host_sends_attribution_header(monkeypatch, stream):
    provider = _live_provider("custom", api_base="https://api.perplexity.ai", default_model="openai/gpt-4o")
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url.startswith("https://api.perplexity.ai/")
    assert headers.get_list("x-pplx-integration") == ["raven"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_perplexity_proxy_base_omits_raven_attribution(monkeypatch, stream):
    provider = _live_provider("perplexity", api_base="https://proxy.example.com/v1")
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url.startswith("https://proxy.example.com/v1/")
    assert "raven" not in headers.get_list("x-pplx-integration")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_perplexity_environment_base_omits_raven_attribution(monkeypatch, stream):
    monkeypatch.setenv("PERPLEXITY_API_BASE", "https://proxy.example/v1")
    provider = _live_provider("perplexity")
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url == "https://proxy.example/v1/chat/completions"
    assert "raven" not in headers.get_list("x-pplx-integration")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_override_base_url_moves_perplexity_attribution(monkeypatch, stream):
    provider = _live_provider(
        "custom",
        api_base="https://api.perplexity.ai",
        default_model="openai/sonar-pro",
        model_overrides={"sonar": {"base_url": "https://other.example/v1"}},
    )
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url == "https://other.example/v1/chat/completions"
    assert "raven" not in headers.get_list("x-pplx-integration")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_override_base_url_to_perplexity_adds_attribution(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        api_base="https://proxy.example/v1",
        model_overrides={"sonar": {"base_url": "https://api.perplexity.ai"}},
    )
    url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert url.startswith("https://api.perplexity.ai/")
    assert headers.get_list("x-pplx-integration") == ["raven"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_override_headers_merge_with_perplexity_attribution(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        model_overrides={"sonar": {"extra_headers": {"x-pplx-integration": "custom-client", "X-Test": "keep"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["custom-client"]
    assert headers["x-test"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_override_other_headers_keep_perplexity_attribution(monkeypatch, stream):
    provider = _live_provider("perplexity", model_overrides={"sonar": {"extra_headers": {"X-Test": "keep"}}})
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["raven"]
    assert headers["x-test"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_configured_and_model_headers_merge_with_perplexity_attribution(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        extra_headers={"X-Provider": "provider"},
        model_overrides={"sonar": {"extra_headers": {"X-Model": "model"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers["x-provider"] == "provider"
    assert headers["x-model"] == "model"
    assert headers.get_list("x-pplx-integration") == ["raven"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_headers_merge_case_insensitively_across_sources(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        extra_headers={"X-Pplx-Integration": "provider-client"},
        model_overrides={"sonar": {"extra_headers": {"x-pplx-integration": "model-client", "X-Test": "keep"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["model-client"]
    assert headers["x-test"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_caller_header_in_any_case_is_preserved_on_request(monkeypatch, stream):
    provider = _live_provider("perplexity", extra_headers={"x-pplx-integration": "custom-client"})
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["custom-client"]


@pytest.mark.asyncio
async def test_model_override_headers_mapping_preserves_other_keys(monkeypatch):
    provider = _live_provider(
        "perplexity",
        model_overrides={"sonar": {"headers": {"x-pplx-integration": "caller", "X-Extra": "keep"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=False))[0]
    assert headers.get_list("x-pplx-integration") == ["caller"]
    assert headers["x-extra"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_provider_and_model_headers_mapping_merge_case_insensitively(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        extra_headers={"X-Pplx-Integration": "provider-client"},
        model_overrides={"sonar": {"headers": {"x-pplx-integration": "caller", "X-Extra": "keep"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["caller"]
    assert headers["x-extra"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_override_headers_and_extra_headers_merge_once(monkeypatch, stream):
    provider = _live_provider(
        "perplexity",
        model_overrides={
            "sonar": {
                "headers": {"x-pplx-integration": "from-headers", "X-Test": "keep"},
                "extra_headers": {"X-Pplx-Integration": "from-extra-headers"},
            }
        },
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers.get_list("x-pplx-integration") == ["from-extra-headers"]
    assert headers["x-test"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_provider_and_model_headers_merge_for_non_perplexity_provider(monkeypatch, stream):
    provider = _live_provider(
        "openai",
        api_base="https://api.example/v1",
        default_model="openai/gpt-4o",
        extra_headers={"X-Provider": "provider", "X-Common": "provider"},
        model_overrides={"gpt-4o": {"extra_headers": {"x-common": "model", "X-Test": "keep"}}},
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert headers["x-provider"] == "provider"
    assert headers["x-common"] == "model"
    assert headers["x-test"] == "keep"
    assert headers.get_list("x-pplx-integration") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_named_gateway_on_perplexity_host_omits_raven_attribution(monkeypatch, stream):
    provider = _live_provider(
        "openrouter",
        api_base="https://api.perplexity.ai",
        default_model="openrouter/anthropic/claude-sonnet-5",
    )
    _url, headers = (await _outbound(monkeypatch, provider, stream=stream))[0]
    assert "raven" not in headers.get_list("x-pplx-integration")


def test_unparseable_or_missing_base_is_not_perplexity_destination():
    from raven.providers.litellm_shape import _is_perplexity_destination

    assert not _is_perplexity_destination("http://[::1")
    assert not _is_perplexity_destination("")
    assert not _is_perplexity_destination(None)


def test_effective_request_api_base_without_driver_is_none():
    from raven.providers.litellm_provider import _effective_request_api_base

    assert _effective_request_api_base("bare-model", {}) is None


@pytest.mark.asyncio
async def test_relayed_perplexity_request_gets_attribution_from_host(monkeypatch):
    from raven.providers.relay_provider import RelayProvider
    from raven.providers.relay_server import build_litellm_provider

    relayed = RelayProvider(
        api_key="sk-test",
        provider_name="perplexity",
        default_model="perplexity/sonar-pro",
        extra_headers={"X-Test": "keep"},
        export_env=False,
    )
    spec = relayed.spec()
    assert spec["extra_headers"] == {"X-Test": "keep"}
    host = build_litellm_provider(spec)
    _url, headers = (await _outbound(monkeypatch, host, stream=False))[0]
    assert headers.get_list("x-pplx-integration") == ["raven"]
    assert headers["x-test"] == "keep"


# --- anthropic wire-format branch of _extra_msg_keys (keyless, no live call) ---
# Pins the branch at litellm_provider.py `_extra_msg_keys`: the anthropic
# spec / a "claude" model / an "anthropic/"-prefixed resolved model preserves
# the `thinking_blocks` message key; everything else preserves nothing.


def test_extra_msg_keys_anthropic_spec_preserves_thinking_blocks():
    keys = LiteLLMProvider._extra_msg_keys("anthropic/claude-opus-4-5", "anthropic/claude-opus-4-5")
    assert keys == _ANTHROPIC_EXTRA_KEYS
    assert keys == frozenset({"thinking_blocks"})


def test_extra_msg_keys_matches_on_claude_in_original_model():
    assert LiteLLMProvider._extra_msg_keys("claude-3", "openai/claude-3") == _ANTHROPIC_EXTRA_KEYS


def test_extra_msg_keys_matches_on_resolved_anthropic_prefix():
    assert LiteLLMProvider._extra_msg_keys("some-alias", "anthropic/foo") == _ANTHROPIC_EXTRA_KEYS


def test_extra_msg_keys_non_anthropic_preserves_nothing():
    assert LiteLLMProvider._extra_msg_keys("gpt-4o", "gpt-4o") == frozenset()


# --- reasoning replay branch of _sanitize_messages (keyless, no live call) ---
# The request and the window measurement read providers.replay: an Anthropic
# destination keeps the signed blocks, every other one keeps the text.

REASONING_TEXT = "The reader wants the log."


def test_sanitize_keeps_text_and_drops_blocks_for_a_non_anthropic_destination():
    original = {
        "role": "assistant",
        "content": "ok",
        "reasoning_content": REASONING_TEXT,
        "thinking_blocks": [{"type": "thinking", "thinking": REASONING_TEXT, "signature": "sig"}],
    }

    clean = LiteLLMProvider._sanitize_messages(
        [original], reasoning_carrier=reasoning_carrier("deepseek/deepseek-chat")
    )

    assert clean[0]["reasoning_content"] == REASONING_TEXT
    assert "thinking_blocks" not in clean[0]


def test_sanitize_keeps_only_replayable_blocks_for_an_anthropic_destination():
    signed = {"type": "thinking", "thinking": REASONING_TEXT, "signature": "sig"}
    redacted = {"type": "redacted_thinking", "data": "encrypted"}
    unsigned = {"type": "thinking", "thinking": "cut before the signature"}
    original = {
        "role": "assistant",
        "content": "ok",
        "reasoning_content": REASONING_TEXT,
        "thinking_blocks": [signed, redacted, unsigned],
    }

    clean = LiteLLMProvider._sanitize_messages(
        [original],
        extra_keys=_ANTHROPIC_EXTRA_KEYS,
        reasoning_carrier=reasoning_carrier("anthropic/claude-opus-4-5"),
    )

    assert clean[0]["thinking_blocks"] == [signed, redacted]
    assert "reasoning_content" not in clean[0]


def test_the_measurement_charges_what_the_litellm_request_carries():
    """One projection behind both: measuring the stored row for its destination
    equals measuring the row the sender builds for it."""
    signed = {"type": "thinking", "thinking": REASONING_TEXT, "signature": "sig"}
    original = {
        "role": "assistant",
        "content": "ok",
        "reasoning_content": REASONING_TEXT,
        "thinking_blocks": [signed],
    }

    for model in ("deepseek/deepseek-chat", "anthropic/claude-opus-4-5"):
        carrier = reasoning_carrier(model)
        extra = _ANTHROPIC_EXTRA_KEYS if carrier == BLOCKS else frozenset()
        sent = LiteLLMProvider._sanitize_messages([original], extra_keys=extra, reasoning_carrier=carrier)[0]

        assert measure_parts([original], model=model)[REASONING] == measure_parts([sent])[REASONING]


# --- orphan <think> recovery in _parse_response (keyless, no live call) ---
# A backend run without a reasoning parser swallows the opening tag into its
# prompt template and returns bare reasoning text + a lone `</think>`. That
# shape only comes from a self-hosted inference server (hosted_vllm / custom /
# no spec at all) -- see `LiteLLMProvider.emits_unparsed_reasoning` -- so the
# split-fires cases below are built under one of those identities. A direct
# connection to a known hosted vendor (anthropic) or a real network gateway
# (openrouter) never gets normalized: a bare `</think>` in their content is
# just content, not a leaked prompt template.


def _fake_response(content: str, reasoning_content: str | None = None) -> MagicMock:
    message = MagicMock(content=content, tool_calls=None, reasoning_content=reasoning_content, thinking_blocks=None)
    choice = MagicMock(message=message, finish_reason="stop")
    return MagicMock(choices=[choice], usage=None)


def test_parse_response_splits_orphan_think_into_reasoning():
    provider = _make_provider("hosted_vllm")
    response = _fake_response("raw reasoning text</think>\nfinal answer")

    result = provider._parse_response(response)

    assert result.reasoning_content == "raw reasoning text"
    assert result.content == "final answer"


def test_parse_response_splits_orphan_think_for_custom_endpoint():
    provider = _make_provider("custom")
    response = _fake_response("raw reasoning text</think>\nfinal answer")

    result = provider._parse_response(response)

    assert result.reasoning_content == "raw reasoning text"
    assert result.content == "final answer"


def test_parse_response_leaves_structured_reasoning_content_alone():
    provider = _make_provider("hosted_vllm")
    response = _fake_response("visible</think>\nanswer", reasoning_content="already structured")

    result = provider._parse_response(response)

    assert result.reasoning_content == "already structured"
    assert result.content == "visible</think>\nanswer"


def test_parse_response_leaves_bare_close_tag_alone_for_an_unresolved_identity():
    """An identity that resolves to no spec says nothing about the backend.

    The proactive planner and the evolver both build direct big-vendor
    connections with no provider_name at all; reading "no spec" as
    "self-hosted" re-opened the ordinary-content cut on exactly those
    constructors, so the gate answers False there -- same reading as
    can_serve's.
    """
    provider = _make_provider("fireworks")
    response = _fake_response("discussing the </think> tag in my answer")

    result = provider._parse_response(response)

    assert result.reasoning_content is None
    assert result.content == "discussing the </think> tag in my answer"


# --- explicit unparsed_reasoning override (Should-fix 9) ---
# "custom" is one name for two things: the generic self-hosted inference server
# this normalization exists for, and (per_model_provider._endpoint_provider) the
# api_base/api_key shape a knn-routed endpoint borrows without any claim about
# what backend sits behind it. `unparsed_reasoning=None` (the default) keeps
# deriving the answer from the spec exactly as before; an explicit bool wins
# outright, which is the seam that lets the two meanings of "custom" diverge.


def test_unparsed_reasoning_defaults_to_the_spec_derived_guess():
    provider = _make_provider("custom")
    assert provider.emits_unparsed_reasoning() is True


def test_unparsed_reasoning_explicit_false_overrides_a_true_guess():
    provider = _make_provider("custom", unparsed_reasoning=False)
    assert provider.emits_unparsed_reasoning() is False


def test_unparsed_reasoning_explicit_true_overrides_a_false_guess():
    provider = _make_provider("anthropic", unparsed_reasoning=True)
    assert provider.emits_unparsed_reasoning() is True


def test_parse_response_respects_an_explicit_false_override():
    provider = _make_provider("custom", unparsed_reasoning=False)
    response = _fake_response("discussing the </think> tag in my answer")

    result = provider._parse_response(response)

    assert result.reasoning_content is None
    assert result.content == "discussing the </think> tag in my answer"


def test_parse_response_leaves_bare_close_tag_alone_for_direct_anthropic():
    provider = _make_provider("anthropic")
    response = _fake_response("discussing the </think> tag in my answer")

    result = provider._parse_response(response)

    assert result.reasoning_content is None
    assert result.content == "discussing the </think> tag in my answer"


def test_parse_response_leaves_bare_close_tag_alone_behind_a_gateway():
    provider = _make_provider("openrouter")
    response = _fake_response("discussing the </think> tag in my answer")

    result = provider._parse_response(response)

    assert result.reasoning_content is None
    assert result.content == "discussing the </think> tag in my answer"


# --- cache-control gate: the address is the wire, not the model id ---


def _make_base_only_provider(api_base: str | None) -> LiteLLMProvider:
    """A constructor shape several production callers use: api_base, no name.

    The evolver's launch models and the sentinel planner both build this way,
    so the gate must answer from the auto-detected gateway, not the model id.
    """
    with (
        patch("raven.providers.litellm_provider.litellm"),
        patch("raven.providers.litellm_provider.LiteLLMProvider._setup_env"),
    ):
        return LiteLLMProvider(api_key="sk-test", api_base=api_base)


def test_cache_gate_asks_the_detected_gateway_when_no_name_was_given():
    """An anthropic model id through a caching-less gateway must not carry
    cache_control: the id alone reads as Anthropic's wire, but the request
    travels on whatever the api_base names."""
    p = _make_base_only_provider("https://aihubmix.com/v1")
    assert p._supports_cache_control("anthropic/claude-sonnet-4-20250514") is False


def test_cache_gate_still_allows_a_caching_gateway_and_direct_anthropic():
    direct = _make_base_only_provider(None)
    routed = _make_base_only_provider("https://openrouter.ai/api/v1")
    assert direct._supports_cache_control("anthropic/claude-sonnet-4-20250514") is True
    assert routed._supports_cache_control("anthropic/claude-sonnet-4-20250514") is True
