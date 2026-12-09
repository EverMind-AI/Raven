"""Per-model request-parameter overrides: config entries win over the registry.

Some models reject the usual defaults (Kimi K2.5 demands temperature=1.0). Those
quirks used to live only in the registry, so users could not adjust them.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from raven.contracts.llm_provider import GenerationSettings
from raven.providers.litellm_provider import LiteLLMProvider


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.append(kwargs)
        message = MagicMock(content="ok", tool_calls=None)
        return MagicMock(choices=[MagicMock(message=message, finish_reason="stop")], usage=None)

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    return seen


def _provider(model: str, overrides: dict[str, dict[str, Any]] | None = None) -> LiteLLMProvider:
    provider = LiteLLMProvider(
        api_key="test-key",
        api_base="http://local/v1",
        default_model=model,
        provider_name="custom",
        model_overrides=overrides,
    )
    provider.generation = GenerationSettings(temperature=0.1)
    return provider


@pytest.mark.parametrize(
    ("provider_name", "model", "api_base"),
    [
        ("minimax", "minimax/MiniMax-M3", "https://api.minimax.io/v1/"),
        ("minimax_cn_api", "minimax-cn-api/MiniMax-M3", "https://api.minimaxi.com/v1/"),
    ],
)
@pytest.mark.asyncio
async def test_minimax_api_base_drops_the_trailing_slash_before_litellm(
    monkeypatch: pytest.MonkeyPatch,
    provider_name: str,
    model: str,
    api_base: str,
) -> None:
    seen = _capture(monkeypatch)
    provider = LiteLLMProvider(
        api_key="test-key",
        api_base=api_base,
        default_model=model,
        provider_name=provider_name,
    )

    await provider.chat(messages=[{"role": "user", "content": "hi"}])

    assert provider.api_base == api_base.rstrip("/")
    assert seen[0]["api_base"] == api_base.rstrip("/")


@pytest.mark.asyncio
async def test_config_override_applies_to_matching_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    p = _provider("my-model-v2", {"my-model": {"temperature": 1.0}})

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 1.0


@pytest.mark.asyncio
async def test_config_override_ignores_other_models(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    p = _provider("other-model", {"my-model": {"temperature": 1.0}})

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 0.1


@pytest.mark.asyncio
async def test_registry_default_still_applies_without_config(monkeypatch: pytest.MonkeyPatch) -> None:
    # moonshot ships a kimi-k2.5 temperature default in its ProviderSpec.
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(api_key="test-key", default_model="moonshot/kimi-k2.5")
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 1.0


@pytest.mark.asyncio
async def test_registry_defaults_survive_gateway_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    # A gateway-routed id names the gateway and its upstream
    # ("openrouter/moonshotai/kimi-k2.5"), neither of which is a spec name -- but
    # Kimi still requires its temperature whichever door it is reached through.
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        provider_name="openrouter",
        default_model="openrouter/moonshotai/kimi-k2.5",
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 1.0


@pytest.mark.asyncio
async def test_the_most_specific_pattern_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    # Patterns match on substrings, so a broad one shadows a precise one unless
    # length decides -- and dict order must not be what picks the winner.
    seen = _capture(monkeypatch)
    # Broad pattern written last: a naive last-wins loop would pick 0.1.
    p = _provider("kimi-k2.5", {"kimi-k2.5": {"top_p": 0.9}, "kimi": {"top_p": 0.1}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["top_p"] == 0.9


@pytest.mark.asyncio
async def test_config_override_layers_over_the_registry_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    # Setting one parameter must not discard the rest of the registry's entry:
    # Kimi's mandated temperature has to survive a config that only sets top_p.
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        default_model="moonshot/kimi-k2.5",
        model_overrides={"kimi": {"top_p": 0.9}},
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 1.0
    assert seen[0]["top_p"] == 0.9


@pytest.mark.asyncio
async def test_config_override_wins_over_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        default_model="moonshot/kimi-k2.5",
        model_overrides={"kimi-k2.5": {"temperature": 0.5}},
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}], temperature=0.1)

    assert seen[0]["temperature"] == 0.5


@pytest.mark.asyncio
async def test_model_override_forwards_arbitrary_backend_param(monkeypatch: pytest.MonkeyPatch) -> None:
    # sglang's repetition_penalty has no dedicated kwarg in chat() -- it must
    # reach LiteLLM as a top-level kwarg so LiteLLM auto-forwards it into
    # extra_body for OpenAI-compatible backends.
    seen = _capture(monkeypatch)
    p = _provider("my-sglang-model", {"my-sglang-model": {"repetition_penalty": 1.05}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["repetition_penalty"] == 1.05


@pytest.mark.asyncio
async def test_model_override_extra_body_merges_with_wire_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    # The user's Qwen3 chat_template_kwargs must survive alongside the
    # provider's own OpenRouter routing pin, not be clobbered by it.
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        default_model="openrouter/qwen/qwen3",
        provider_name="openrouter",
        extra_body={"provider": {"order": ["Alibaba"]}},
        model_overrides={"qwen3": {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}},
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["extra_body"] == {
        "chat_template_kwargs": {"enable_thinking": False},
        "provider": {"order": ["Alibaba"]},
    }


@pytest.mark.asyncio
async def test_model_override_extra_body_user_key_wins_on_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    # On a colliding key, the user's model_overrides value must win: everything
    # the provider ships in extra_body is a default workaround (the whole
    # _WIRE_OVERRIDES table is one qwen reasoning switch), and model_overrides
    # is documented as the channel that overrides shipped defaults. Mirrors the
    # real collision: the shipped {"reasoning": {"enabled": False}} against a
    # user who wants reasoning back on.
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        default_model="openrouter/qwen/qwen3",
        provider_name="openrouter",
        extra_body={"reasoning": {"enabled": False}},
        model_overrides={"qwen3": {"extra_body": {"reasoning": {"enabled": True}}}},
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["extra_body"] == {"reasoning": {"enabled": True}}


@pytest.mark.asyncio
async def test_extra_body_unchanged_without_user_override(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    p = LiteLLMProvider(
        api_key="test-key",
        default_model="openrouter/moonshotai/kimi-k2.5",
        provider_name="openrouter",
        extra_body={"provider": {"order": ["Anthropic"]}},
    )
    p.generation = GenerationSettings(temperature=0.1)

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["extra_body"] == {"provider": {"order": ["Anthropic"]}}


def _stream_chunk(text: str) -> Any:
    """One OpenAI-shaped streamed chunk: content on the delta, no usage."""
    delta = MagicMock(content=text, tool_calls=None, reasoning_content=None, refusal=None)
    choice = MagicMock(delta=delta, finish_reason=None, index=0)
    return MagicMock(choices=[choice], usage=None)


@pytest.mark.asyncio
async def test_model_override_replaces_the_sent_model_id(monkeypatch: pytest.MonkeyPatch) -> None:
    # `model_overrides` is applied after the wire id is resolved, so a top-level
    # `model` key is what the request actually asks for -- and LiteLLM routes on
    # that id's prefix. The window read must therefore treat the request as
    # unconfirmed (see `providers.base.override_may_change_identity`), which is
    # why the merge is pinned here on the non-streaming path.
    seen = _capture(monkeypatch)
    p = _provider("my-model", {"my-model": {"model": "other-model"}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["model"] == "other-model"


@pytest.mark.asyncio
async def test_model_override_replaces_the_streamed_model_id(monkeypatch: pytest.MonkeyPatch) -> None:
    # Streaming shares `_apply_model_overrides` with chat(), and the merge runs
    # before `acompletion`, so the streamed request asks the same id. Captured
    # at the first chunk, which is where the provider issues the call.
    seen: list[dict[str, Any]] = []

    async def _chunks():
        yield _stream_chunk("ok")

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return _chunks()

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    p = _provider("my-model", {"my-model": {"model": "other-model"}})

    stream = p.chat_stream(messages=[{"role": "user", "content": "hi"}])
    await stream.__anext__()
    await stream.aclose()

    assert seen[0]["model"] == "other-model"


@pytest.mark.asyncio
async def test_a_plain_generation_override_leaves_the_identity_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # Temperature and max_tokens are request-body options of
    # `litellm.acompletion`; neither is read by `get_llm_provider` or by the
    # base-url assignment in `completion`, so the id, the address and the
    # driver stay exactly what the adapter resolved. This is the one shape the
    # window read may treat as identity-neutral.
    seen = _capture(monkeypatch)
    p = _provider("my-model", {"my-model": {"temperature": 0.2, "max_tokens": 64}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["model"] == p.wire_model_id("my-model")
    assert seen[0]["api_base"] == "http://local/v1"
    assert seen[0]["temperature"] == 0.2
    assert seen[0]["max_tokens"] == 64
    assert "custom_llm_provider" not in seen[0]


@pytest.mark.asyncio
async def test_an_api_base_override_is_superseded_by_the_adapters_address(monkeypatch: pytest.MonkeyPatch) -> None:
    # Both send paths assign `kwargs["api_base"] = self.api_base` after the
    # override merge, so a matched `api_base` is overwritten whenever the
    # adapter has an address. The window read still refuses such an entry: the
    # merge is only one of the ways an address can move (see the `base_url`
    # test), and the cold declaration runs before any adapter exists.
    seen = _capture(monkeypatch)
    p = _provider("my-model", {"my-model": {"api_base": "http://other:9999"}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["api_base"] == "http://local/v1"
    assert "base_url" not in seen[0]


@pytest.mark.asyncio
async def test_a_base_url_override_reaches_both_send_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # `base_url` is an explicit `acompletion` parameter, not the `api_base`
    # kwarg the adapter overwrites: `litellm.main.completion` assigns
    # `api_base = base_url` when it is set, so this key moves the request to
    # another address even though the adapter's own api_base is still passed.
    # Both send paths hand it through, so one test covers chat and streaming.
    seen = _capture(monkeypatch)
    p = _provider("my-model", {"my-model": {"base_url": "http://other:9999"}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["base_url"] == "http://other:9999"
    assert seen[0]["api_base"] == "http://local/v1"

    streamed: list[dict[str, Any]] = []

    async def _chunks():
        yield _stream_chunk("ok")

    async def fake_acompletion(**kwargs: Any) -> Any:
        streamed.append(kwargs)
        return _chunks()

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    stream = p.chat_stream(messages=[{"role": "user", "content": "hi"}])
    await stream.__anext__()
    await stream.aclose()

    assert streamed[0]["base_url"] == "http://other:9999"
    assert streamed[0]["api_base"] == "http://local/v1"


@pytest.mark.asyncio
async def test_a_custom_llm_provider_override_reaches_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    # `acompletion` reads `custom_llm_provider` out of kwargs and hands it to
    # `get_llm_provider`, which prefers it over the model id's prefix and
    # re-prefixes the id itself -- so this key changes the driver even when the
    # id is unchanged.
    seen = _capture(monkeypatch)
    p = _provider("my-model", {"my-model": {"custom_llm_provider": "openai"}})

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["custom_llm_provider"] == "openai"
    assert seen[0]["model"] == p.wire_model_id("my-model")


@pytest.mark.asyncio
async def test_a_non_winning_routing_entry_does_not_reach_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    # The shorter entry carries a routing key, but the longer body-only entry
    # wins, and only the winner is applied. The request still asks the wired id
    # at the adapter's address -- which is what lets the window read keep a
    # daemon's figure (see test_provider_rates).
    seen = _capture(monkeypatch)
    p = _provider(
        "vendor/raven-overlap-model",
        {
            "raven-overlap": {"model": "other-model", "base_url": "http://other:9999"},
            "raven-overlap-model": {"temperature": 0.2},
        },
    )

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["model"] == p.wire_model_id("vendor/raven-overlap-model")
    assert seen[0]["api_base"] == "http://local/v1"
    assert "base_url" not in seen[0]
    assert seen[0]["temperature"] == 0.2


@pytest.mark.asyncio
async def test_a_winning_routing_entry_reaches_both_send_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # The same overlap with the routing entry longer: it wins, so the request
    # asks the renamed id on both paths even though the shorter entry is
    # body-only. The window read treats the request as unconfirmed.
    seen = _capture(monkeypatch)
    p = _provider(
        "vendor/raven-overlap-model",
        {
            "raven-overlap": {"temperature": 0.2},
            "raven-overlap-model": {"model": "other-model"},
        },
    )

    await p.chat(messages=[{"role": "user", "content": "hi"}])

    assert seen[0]["model"] == "other-model"

    streamed: list[dict[str, Any]] = []

    async def _chunks():
        yield _stream_chunk("ok")

    async def fake_acompletion(**kwargs: Any) -> Any:
        streamed.append(kwargs)
        return _chunks()

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    stream = p.chat_stream(messages=[{"role": "user", "content": "hi"}])
    await stream.__anext__()
    await stream.aclose()

    assert streamed[0]["model"] == "other-model"
