"""Fallback-chain behavior for ``LLMProvider.chat_with_retry``.

Covers:
- no fallbacks → single-model retry behavior is unchanged
- exhausted transient error on primary → switches to next model
- fallback-worthy fatal error (billing/availability) → switches model
- non-fallback fatal error (invalid request / context length) → no switch
- a later model succeeding stops the chain
- chain exhausted → last error surfaces
- a fallback hop this provider instance cannot serve (wrong vendor
  credentials) is skipped rather than sent, unless the instance is a gateway
"""

from __future__ import annotations

import io

import pytest
from loguru import logger as _logger

from raven.providers.base import LLMProvider, LLMResponse
from raven.providers.litellm_provider import LiteLLMProvider


class _ScriptedProvider(LLMProvider):
    """Provider returning queued responses keyed by model.

    ``script`` maps a model id (or None) to a list of LLMResponse to return
    on successive calls for that model. Records the order models were called.
    """

    def __init__(self, script: dict[str | None, list[LLMResponse]]):
        super().__init__(api_key="test")
        self._script = script
        self.calls: list[str | None] = []

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.calls.append(model)
        queue = self._script.get(model, [])
        if queue:
            return queue.pop(0)
        return LLMResponse(content="ok", finish_reason="stop")

    def get_default_model(self) -> str:
        return "default-model"


@pytest.mark.asyncio
async def test_no_fallbacks_preserves_single_model_behavior():
    provider = _ScriptedProvider({"m1": [LLMResponse(content="hello", finish_reason="stop")]})
    resp = await provider.chat_with_retry(messages=[], model="m1")
    assert resp.content == "hello"
    assert provider.calls == ["m1"]


@pytest.mark.asyncio
async def test_exhausted_transient_falls_back_to_next_model():
    transient = LLMResponse(content="429 rate limit", finish_reason="error")
    provider = _ScriptedProvider(
        {
            # primary: 4 transient attempts (3 sleep + 1 final) all fail
            "primary": [transient] * 4,
            "backup": [LLMResponse(content="recovered", finish_reason="stop")],
        }
    )
    # zero out sleeps to keep the test fast
    provider._CHAT_RETRY_DELAYS = (0, 0, 0)
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.content == "recovered"
    assert provider.calls == ["primary"] * 4 + ["backup"]


@pytest.mark.asyncio
async def test_billing_error_now_falls_back():
    # Structured classification: billing is non-retryable on the same model
    # (no retry ladder) but a different provider might have credit -> fall back.
    provider = _ScriptedProvider(
        {
            "primary": [LLMResponse(content="insufficient credit / billing", finish_reason="error")],
            "backup": [LLMResponse(content="ok", finish_reason="stop")],
        }
    )
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.content == "ok"
    # single fatal attempt on primary (no retries), then switch
    assert provider.calls == ["primary", "backup"]


@pytest.mark.asyncio
async def test_auth_error_does_not_fall_back():
    # Auth is fatal config — neither retry nor a model swap fixes it.
    provider = _ScriptedProvider(
        {
            "primary": [LLMResponse(content="401 unauthorized: invalid api key", finish_reason="error")],
            "backup": [LLMResponse(content="ok", finish_reason="stop")],
        }
    )
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.finish_reason == "error"
    assert provider.calls == ["primary"]


@pytest.mark.asyncio
async def test_invalid_request_does_not_fall_back():
    provider = _ScriptedProvider(
        {
            "primary": [LLMResponse(content="400 invalid request: bad schema", finish_reason="error")],
            "backup": [LLMResponse(content="ok", finish_reason="stop")],
        }
    )
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.finish_reason == "error"
    assert provider.calls == ["primary"]


@pytest.mark.asyncio
async def test_context_length_overflow_does_not_fall_back():
    provider = _ScriptedProvider(
        {
            "primary": [
                LLMResponse(
                    content="This model's maximum context length is 8192 tokens",
                    finish_reason="error",
                )
            ],
            "backup": [LLMResponse(content="ok", finish_reason="stop")],
        }
    )
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.finish_reason == "error"
    assert provider.calls == ["primary"]


@pytest.mark.asyncio
async def test_chain_exhausted_returns_last_error():
    err = LLMResponse(content="503 overloaded", finish_reason="error")
    provider = _ScriptedProvider(
        {
            # each model exhausts its full ladder (3 sleep + 1 final = 4)
            "primary": [err] * 4,
            "backup": [err] * 4,
        }
    )
    provider._CHAT_RETRY_DELAYS = (0, 0, 0)
    resp = await provider.chat_with_retry(
        messages=[],
        model="primary",
        fallback_models=["backup"],
    )
    assert resp.finish_reason == "error"
    # primary exhausts its ladder (4), backup exhausts its ladder (4)
    assert provider.calls == ["primary"] * 4 + ["backup"] * 4


def test_builtin_timeout_error_classified_as_retryable_network():
    # asyncio.wait_for raises the builtin TimeoutError, whose class name
    # ("timeouterror") and empty str() match neither the network name set nor
    # the substring probes. Without the isinstance check it falls to "unknown"
    # (not retryable), silently defeating the timeout's retry/fallback intent.
    c = LLMProvider.classify_error(TimeoutError())
    assert c.category == "network"
    assert c.retryable is True
    assert c.should_fallback is True


class _TimeoutThenOkProvider(LLMProvider):
    """Raises TimeoutError for the first ``fail_times`` calls, then succeeds."""

    def __init__(self, fail_times: int):
        super().__init__(api_key="test")
        self._remaining = fail_times
        self.calls = 0

    async def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls += 1
        if self._remaining > 0:
            self._remaining -= 1
            raise TimeoutError
        return LLMResponse(content="ok", finish_reason="stop")

    def get_default_model(self) -> str:
        return "default-model"


@pytest.mark.asyncio
async def test_chat_timeout_is_retried_then_succeeds():
    provider = _TimeoutThenOkProvider(fail_times=2)
    provider._CHAT_RETRY_DELAYS = (0, 0, 0)
    resp = await provider.chat_with_retry(messages=[], model="m1")
    assert resp.finish_reason == "stop"
    assert resp.content == "ok"
    assert provider.calls == 3  # two timeouts retried, third succeeds


@pytest.mark.asyncio
async def test_direct_provider_skips_fallback_hop_resolved_to_another_vendor(monkeypatch):
    # A direct (non-gateway) instance carries one vendor's credentials. A
    # fallback hop that ``find_by_model`` resolves to a *different* vendor's
    # spec must not be sent on this wire -- can_serve() should skip it, and
    # the chain then exhausts on the primary's own error since no other hop
    # remains.
    provider = LiteLLMProvider(
        api_key="sk-ant-test", default_model="anthropic/claude-opus-4-5", provider_name="anthropic"
    )
    assert provider._gateway is None

    calls: list[str | None] = []

    async def fake_chat(messages, tools=None, model=None, **kwargs):
        calls.append(model)
        return LLMResponse(content="model not found", finish_reason="error")

    monkeypatch.setattr(provider, "chat", fake_chat)

    captured = io.StringIO()
    sink_id = _logger.add(captured, level="WARNING")
    try:
        resp = await provider.chat_with_retry(
            messages=[],
            model="anthropic/claude-opus-4-5",
            fallback_models=["openai/gpt-4o"],
        )
    finally:
        _logger.remove(sink_id)

    assert resp.finish_reason == "error"
    assert resp.content == "model not found"
    # The openai hop is never dispatched -- can_serve() vetoed it.
    assert calls == ["anthropic/claude-opus-4-5"]
    assert "openai/gpt-4o" in captured.getvalue()


@pytest.mark.asyncio
async def test_gateway_provider_does_not_skip_cross_vendor_fallback_hop(monkeypatch):
    # A gateway instance (OpenRouter, AiHubMix, ...) routes any model on the
    # caller's behalf, so can_serve() must return True unconditionally --
    # unlike a direct instance, it must not skip a fallback hop just because
    # that hop resolves to a different upstream vendor's spec.
    provider = LiteLLMProvider(
        api_key="sk-or-test", default_model="openrouter/anthropic/claude-opus-4-5", provider_name="openrouter"
    )
    assert provider._gateway is not None

    calls: list[str | None] = []

    async def fake_chat(messages, tools=None, model=None, **kwargs):
        calls.append(model)
        if model == "openrouter/anthropic/claude-opus-4-5":
            return LLMResponse(content="model not found", finish_reason="error")
        return LLMResponse(content="ok", finish_reason="stop")

    monkeypatch.setattr(provider, "chat", fake_chat)

    resp = await provider.chat_with_retry(
        messages=[],
        model="openrouter/anthropic/claude-opus-4-5",
        fallback_models=["openai/gpt-4o"],
    )

    assert resp.content == "ok"
    assert calls == ["openrouter/anthropic/claude-opus-4-5", "openai/gpt-4o"]


@pytest.mark.asyncio
async def test_chain_of_unserviceable_hops_returns_primary_error(monkeypatch):
    # When every fallback hop is unserviceable (all resolve to a different
    # vendor than this direct instance's own), the chain skips all of them
    # and the caller gets back the primary model's own last error -- the same
    # outcome as an ordinary exhausted chain, not a None or a crash.
    provider = LiteLLMProvider(
        api_key="sk-ant-test", default_model="anthropic/claude-opus-4-5", provider_name="anthropic"
    )
    assert provider._gateway is None

    calls: list[str | None] = []

    async def fake_chat(messages, tools=None, model=None, **kwargs):
        calls.append(model)
        return LLMResponse(content="model not found", finish_reason="error")

    monkeypatch.setattr(provider, "chat", fake_chat)

    resp = await provider.chat_with_retry(
        messages=[],
        model="anthropic/claude-opus-4-5",
        fallback_models=["openai/gpt-4o", "gemini/gemini-2.5-flash"],
    )

    assert resp.finish_reason == "error"
    assert resp.content == "model not found"
    assert calls == ["anthropic/claude-opus-4-5"]


def test_empty_provider_name_does_not_skip_resolvable_fallback():
    # provider_name="" (the real construction site default: neither
    # _proactive_stack.py nor evolver/launch/models.py passes provider_name)
    # resolves to no spec at all, so this instance's own identity is unknown
    # -- can_serve must let every resolvable model through rather than
    # comparing an unknown identity against a known one and rejecting.
    provider = LiteLLMProvider(api_key="test-key", default_model="anthropic/claude-opus-4-5", provider_name="")
    assert provider._gateway is None
    assert provider.can_serve("anthropic/claude-opus-4-5") is True
    assert provider.can_serve("openai/gpt-4o") is True


def test_oauth_identity_does_not_skip_cross_vendor_model():
    # github_copilot is a single OAuth grant that can serve several upstream
    # vendors (OpenAI, Anthropic, Google), so a spec mismatch says nothing
    # about whether this instance can serve the model.
    provider = LiteLLMProvider(default_model="github_copilot/gpt-6.1-terra", provider_name="github_copilot")
    assert provider._gateway is None
    assert provider.can_serve("anthropic/claude-opus-4-5") is True


def test_custom_passthrough_identity_does_not_skip_resolvable_fallback():
    # "fireworks" has no ProviderSpec -- it is a direct-connect vendor LiteLLM
    # supports natively under its own routing prefix. This instance's own
    # identity does not resolve to a spec, so it cannot be compared against
    # the fallback model's resolved spec.
    provider = LiteLLMProvider(api_key="test-key", default_model="fireworks/some-model", provider_name="fireworks")
    assert provider._gateway is None
    assert provider.can_serve("anthropic/claude-opus-4-5") is True


@pytest.mark.asyncio
async def test_should_fallback_classification():
    # Structured classifier (string path): transient + capacity/availability
    # are fallback-worthy; auth / invalid-request / context-overflow are not.
    assert LLMProvider.classify_error(content="429 rate limit").should_fallback is True
    assert LLMProvider.classify_error(content="503 overloaded").should_fallback is True
    assert LLMProvider.classify_error(content="connection reset").should_fallback is True
    assert LLMProvider.classify_error(content="insufficient credit / billing").should_fallback is True
    assert LLMProvider.classify_error(content="model not found").should_fallback is True
    assert LLMProvider.classify_error(content="invalid request").should_fallback is False
    assert LLMProvider.classify_error(content="401 unauthorized").should_fallback is False
    assert LLMProvider.classify_error(content="maximum context length exceeded").should_fallback is False
    assert LLMProvider.classify_error(content="ok").should_fallback is False
    assert LLMProvider.classify_error(content=None).should_fallback is False


class _EffortRecordingProvider(_ScriptedProvider):
    """``_ScriptedProvider`` that also records the effort each hop carried."""

    provider_name = "testbed"

    def __init__(self, script):
        super().__init__(script)
        self.efforts: list[tuple[str | None, str | None]] = []

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        self.efforts.append((model, reasoning_effort))
        return await super().chat(
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
        )


@pytest.mark.asyncio
async def test_a_fallback_hop_re_clamps_the_primarys_effort(monkeypatch):
    """The primary's word is not evidence about the fallback; a recovery call
    must not be rejected for an effort the fallback does not declare."""
    from raven.providers import effort_levels

    asked: list[str | None] = []

    def levels(model, declared=(), *, provider=None, refresh=False):
        asked.append(provider)
        return ("low", "high") if model == "backup" else ("low", "high", "max")

    monkeypatch.setattr(effort_levels, "levels_for", levels)
    provider = _EffortRecordingProvider(
        {
            "primary": [LLMResponse(content="insufficient credit / billing", finish_reason="error")],
            "backup": [LLMResponse(content="ok", finish_reason="stop")],
        }
    )
    resp = await provider.chat_with_retry(
        messages=[], model="primary", fallback_models=["backup"], reasoning_effort="max"
    )
    assert resp.content == "ok"
    assert provider.efforts == [("primary", "max"), ("backup", "high")]
    assert asked == ["testbed"], "the hop's ladder must follow the provider instance that sends it"
