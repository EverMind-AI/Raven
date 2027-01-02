"""OpenAI Responses transport for direct and compatible API endpoints."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
from loguru import logger

from raven.providers import forced_tool_choice
from raven.providers.base import (
    ChatDelta,
    ErrorClassification,
    GenerationSettings,
    LLMProvider,
    LLMResponse,
    ToolCallRequest,
    format_llm_error,
)
from raven.providers.call_timeout import call_timeout
from raven.providers.first_byte import httpx_timeout, stream_first_byte_budget
from raven.providers.litellm_shape import perplexity_attribution_headers
from raven.providers.openai_codex_provider import (
    _consume_sse_state,
    _convert_messages,
    _convert_tool_choice,
    _convert_tools,
    _iter_sse,
)
from raven.providers.replay import responses_destination_identity, tag_responses_reasoning
from raven.providers.responses_stream import _ResponsesStreamState
from raven.providers.usage import responses_usage

_GPT_VERSION = re.compile(r"(?:^|/)gpt-(\d+)\.(\d+)(?:$|[-/])", re.IGNORECASE)
_NO_TEMPERATURE_MODEL = re.compile(r"(?:^|/)(?:gpt-5|o[134])(?:$|[-./])", re.IGNORECASE)
_DEFAULT_BASE = "https://api.openai.com/v1"


def _relax_forced_tool_choice(body: dict[str, Any], error_text: str) -> bool:
    """Drop a forced tool choice the model refused, so one retry can land.

    A vendor can accept a tool list and still reject being told it must call
    one -- DeepSeek's thinking mode answers "Thinking mode does not support
    this tool_choice" with a 400. Under ``auto`` the tool stays on offer and a
    model that declines it answers in plain text, which every caller here
    already handles. Mirrors the same repair on the Anthropic adapter.
    """
    if "tool_choice" not in (error_text or ""):
        return False
    if not forced_tool_choice.is_forcing(body.get("tool_choice")):
        return False
    body["tool_choice"] = "auto"
    return True


class OpenAIResponsesProvider(LLMProvider):
    """Call an OpenAI-compatible Responses endpoint and consume its SSE body."""

    api_protocol = "responses"
    replays_responses_reasoning = True
    default_api_base = _DEFAULT_BASE

    def __init__(
        self,
        api_key: str = "no-key",
        api_base: str | None = None,
        default_model: str = "default",
        extra_headers: dict[str, str] | None = None,
        provider_name: str | None = None,
        model_overrides: dict[str, dict[str, Any]] | None = None,
        tls_verify: bool = True,
    ) -> None:
        super().__init__(api_key, api_base)
        self.default_model = default_model
        self.extra_headers = extra_headers or {}
        self.model_overrides = model_overrides or {}
        # Same knob as the litellm client's: False streams through an httpx
        # client built with verification off.
        self.tls_verify = tls_verify
        self._provider_name = provider_name or "openai"
        # The gateway rule the LiteLLM shape applies, on the same inputs: a
        # native client under an explicit gateway section still sends its
        # request through that gateway, and its window is the gateway's row.
        from raven.providers.registry import find_gateway

        self._gateway = find_gateway(provider_name, api_key, api_base)

    @property
    def provider_name(self) -> str:
        return self._provider_name

    def get_default_model(self) -> str:
        return self.default_model

    def wire_model_id(self, model: str) -> str:
        from raven.providers.wire import wire_model

        return wire_model(model, client_provider=self._provider_name)

    def wire_route(self, model: str) -> "tuple[str, Any | None]":
        """See ``LLMProvider.wire_route``: this client sends under its own id.

        ``wire_model_id`` drops the section's prefix because this transport
        posts that id in its body. The gateway that carries the request is a
        separate fact; ``rates`` prefixes the metadata lookup from it instead
        of reading the vendor table for the stored name.
        """
        return self.wire_model_id(model), self._gateway

    def supports_native_tool_result_images(self, model: str | None = None) -> bool:
        del model
        return True

    def _build_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        stored_model: str,
        max_tokens: int | None,
        temperature: float,
        reasoning_effort: str | None,
        tool_choice: str | dict[str, Any] | None,
    ) -> tuple[str, dict[str, Any], dict[str, str]]:
        """The wire request ``chat`` and ``chat_stream`` both send."""
        wire_model = self.wire_model_id(stored_model)
        openai_item_ids = self._provider_name == "openai" or wire_model.rsplit("/", 1)[-1].lower().startswith("gpt-")
        instructions, input_items = _convert_messages(
            messages,
            openai_item_ids=openai_item_ids,
            reasoning_provider=responses_destination_identity(self, stored_model),
        )
        body: dict[str, Any] = {
            "model": wire_model,
            "input": input_items,
            "stream": True,
        }
        if instructions:
            body["instructions"] = instructions
        if not _uses_gpt56_profile(stored_model):
            if _supports_temperature(stored_model):
                body["temperature"] = temperature
            if max_tokens is not None:
                body["max_output_tokens"] = max(1, max_tokens)
        if reasoning_effort:
            body["reasoning"] = {"effort": reasoning_effort}
        # Request fields merge lowest to highest priority:
        #   1. adapter defaults written above (model, input, stream, temperature, ...);
        #   2. keys inside extra_body;
        #   3. explicit top-level override keys, which win over a same-named
        #      extra_body key -- the reverse of the OpenAI SDK, where extra_body wins;
        #   4. the adapter's own late writes below: prompt_cache_key when
        #      instructions are present, and tools, tool_choice and
        #      parallel_tool_calls when tools are present. Those writes silently
        #      replace any value from steps 2 or 3, so an override for one of
        #      those four keys has no effect on the branch that writes it.
        for pattern, overrides in self.model_overrides.items():
            if isinstance(overrides, dict) and pattern.lower() in stored_model.lower():
                extra_body = overrides.get("extra_body")
                if isinstance(extra_body, dict):
                    body.update(extra_body)
                    body.update({key: value for key, value in overrides.items() if key != "extra_body"})
                else:
                    if "extra_body" in overrides:
                        logger.warning(
                            "model_overrides[{!r}].extra_body is {}, not a dict; forwarding it as a literal field",
                            pattern,
                            type(extra_body).__name__,
                        )
                    body.update(overrides)
        if instructions:
            body["prompt_cache_key"] = _prompt_cache_key(instructions, stored_model)
        if tools:
            body["tools"] = _convert_tools(tools, default_strict=False)
            body["tool_choice"] = _convert_tool_choice(tool_choice) or "auto"
            body["parallel_tool_calls"] = True

        url = f"{(self.api_base or _DEFAULT_BASE).rstrip('/')}/responses"
        headers = perplexity_attribution_headers(
            self.api_base, self._gateway, {"Accept": "text/event-stream", **self.extra_headers}
        )
        return url, body, headers

    def _failure(self, exc: Exception, *, relaxed: bool) -> tuple[ErrorClassification, str]:
        """The verdict and the reader-facing text for a failed call."""
        classification = self.classify_error(exc)
        if any(
            marker in str(exc).lower()
            for marker in (
                "upstream_error",
                "responses response incomplete",
                "responses body ended before completion",
            )
        ):
            # The tool-choice verdict rides along: it names a field to relax
            # on the request, which holds whatever the failure is filed under.
            classification = ErrorClassification(
                "server",
                retryable=True,
                should_fallback=True,
                refuses_forced_tool_choice=classification.refuses_forced_tool_choice,
            )
        if classification.category == "unknown" and not str(exc).strip():
            classification = ErrorClassification("network", retryable=True)
        if relaxed:
            classification = forced_tool_choice.already_relaxed(classification)
        return classification, format_llm_error(exc, classification, provider=self._provider_name)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        stored_model = model or self.default_model
        url, body, headers = self._build_request(
            messages,
            tools,
            stored_model,
            max_tokens,
            temperature,
            reasoning_effort,
            tool_choice,
        )
        raw_usage: dict[str, Any] = {}
        relaxed = False
        try:
            async with (
                call_timeout(self.generation.timeout),
                httpx.AsyncClient(
                    timeout=httpx_timeout(self.generation) or self.generation.timeout, verify=self.tls_verify
                ) as client,
            ):
                while True:
                    async with client.stream(
                        "POST",
                        url,
                        headers={"Authorization": f"Bearer {self.api_key}", **headers},
                        json=body,
                    ) as response:
                        if response.status_code >= 400:
                            detail = (await response.aread()).decode("utf-8", "replace")
                            if response.status_code == 400 and not relaxed and _relax_forced_tool_choice(body, detail):
                                relaxed = True
                                logger.info(
                                    "{} refused a forced tool choice; retrying with tool_choice=auto",
                                    stored_model,
                                )
                                continue
                            raise RuntimeError(f"HTTP {response.status_code}: {detail[:2000]}")
                        # The per-event watchdog runs on the stream-idle budget, not
                        # the call budget: with llmCallTimeout 600 and
                        # streamIdleTimeout 7 this adapter still waited 600 s on a
                        # silent stream and the setting did nothing here (reviewed
                        # 2026-09-07). getattr: a GenerationSettings from before the
                        # field falls back to the call budget, as it always did.
                        idle_timeout = getattr(self.generation, "stream_idle_timeout", None) or self.generation.timeout
                        # And the first event on the first-byte bound, which is the
                        # one a stream that never starts needs: the idle cap is for a
                        # stream that stopped mid-answer, minutes further out.
                        state = await _consume_sse_state(
                            response,
                            idle_timeout,
                            usage_sink=raw_usage,
                            first_byte=stream_first_byte_budget(self.generation),
                        )
                        content, tool_calls, finish_reason = state.result()
                        reasoning, items = state.reasoning_result()
                        break
            return LLMResponse(
                content=content or None,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=responses_usage(raw_usage),
                reasoning_content=reasoning or None,
                thinking_blocks=_marked(items, self, stored_model) or None,
            )
        except Exception as exc:
            classification, message = self._failure(exc, relaxed=relaxed)
            return LLMResponse(
                content=message,
                finish_reason="error",
                usage=responses_usage(raw_usage),
                error_classification=classification,
            )

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = LLMProvider._SENTINEL,
        temperature: object = LLMProvider._SENTINEL,
        reasoning_effort: object = LLMProvider._SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[ChatDelta]:
        """Stream the SSE body one text chunk at a time.

        ``chat`` reads that body to the end and returns the folded reply; here
        each ``response.output_text.delta`` goes out as it arrives, so a turn's
        words reach the reader while the call is still running. What only the
        end can know -- the tool calls, the usage and the finish reason -- rides
        the terminal delta. A refusal streams as the reply it is.
        """
        gen = getattr(self, "generation", None) or GenerationSettings()
        if max_tokens is self._SENTINEL:
            max_tokens = gen.max_tokens
        if temperature is self._SENTINEL:
            temperature = gen.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = gen.reasoning_effort
        stored_model = model or self.default_model
        url, body, headers = self._build_request(
            messages,
            tools,
            stored_model,
            max_tokens if isinstance(max_tokens, int) else None,
            temperature if isinstance(temperature, (int, float)) else 0.7,
            reasoning_effort if isinstance(reasoning_effort, str) else None,
            tool_choice,
        )
        raw_usage: dict[str, Any] = {}
        relaxed = False
        emitted = False
        reasoning_emitted = False
        state = _ResponsesStreamState(raw_usage)
        try:
            async with (
                call_timeout(gen.timeout),
                httpx.AsyncClient(timeout=httpx_timeout(gen) or gen.timeout, verify=self.tls_verify) as client,
            ):
                while True:
                    async with client.stream(
                        "POST",
                        url,
                        headers={"Authorization": f"Bearer {self.api_key}", **headers},
                        json=body,
                    ) as response:
                        if response.status_code >= 400:
                            detail = (await response.aread()).decode("utf-8", "replace")
                            if response.status_code == 400 and not relaxed and _relax_forced_tool_choice(body, detail):
                                relaxed = True
                                logger.info(
                                    "{} refused a forced tool choice; retrying with tool_choice=auto",
                                    stored_model,
                                )
                                continue
                            raise RuntimeError(f"HTTP {response.status_code}: {detail[:2000]}")
                        # The same two bounds chat() reads: the idle cap is for a
                        # stream that stopped mid-answer, the first byte for one
                        # that never started.
                        idle_timeout = getattr(gen, "stream_idle_timeout", None) or gen.timeout
                        async for event in _iter_sse(response, idle_timeout, stream_first_byte_budget(gen)):
                            text_delta, refusal_delta, reasoning_delta = state.feed(event)
                            if text_delta:
                                emitted = True
                                yield ChatDelta(content=text_delta)
                            if refusal_delta:
                                # A refusal is the reply, and the finish says so:
                                # the terminal chunk after it only says ``stop``.
                                emitted = True
                                yield ChatDelta(content=refusal_delta, finish_reason="refusal")
                            if reasoning_delta:
                                reasoning_emitted = True
                                yield ChatDelta(content=None, reasoning_content=reasoning_delta)
                        break
            content, tool_calls, finish_reason = state.result()
            reasoning_text, reasoning_items = state.reasoning_result()
            # A body that named its words only on a terminal event still answers
            # once: nothing has been shown yet, so it rides the terminal delta.
            if content and not emitted:
                yield ChatDelta(content=content)
            yield ChatDelta(
                content=None,
                # A route that sent the thought only as an item still records it:
                # the reader was shown no deltas, so the terminal chunk carries
                # the text. A streamed thought is already in the accumulator and
                # must not be counted twice.
                reasoning_content=None if reasoning_emitted else (reasoning_text or None),
                thinking_blocks=_marked(reasoning_items, self, stored_model) or None,
                tool_call_delta=_tool_call_fragments(tool_calls) if tool_calls else None,
                usage=responses_usage(raw_usage) or None,
                finish_reason=finish_reason,
            )
        except Exception as exc:
            classification, message = self._failure(exc, relaxed=relaxed)
            yield ChatDelta(
                content=message,
                finish_reason="error",
                usage=responses_usage(raw_usage) or None,
                error_classification=classification,
            )


def _marked(items: list[dict[str, Any]], provider: Any, model: str) -> list[dict[str, Any]]:
    """Tag reasoning items with the destination identity that minted them.

    The encrypted content is that vendor's and endpoint's to verify, not another
    Responses backend's, so the stored row records the route identity it came
    from. The tag is stripped when the item is sent (``_convert_messages``
    keeps only a matching destination).
    """
    return tag_responses_reasoning(items, responses_destination_identity(provider, model))


def _tool_call_fragments(tool_calls: list[ToolCallRequest]) -> dict[str, Any]:
    """The terminal delta's tool calls in the fragment shape stream callers merge."""
    return {
        "tool_calls": [
            {
                "index": index,
                "id": call.id,
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for index, call in enumerate(tool_calls)
        ]
    }


def _uses_gpt56_profile(model: str) -> bool:
    match = _GPT_VERSION.search(model)
    return bool(match and (int(match.group(1)), int(match.group(2))) >= (5, 6))


def _supports_temperature(model: str) -> bool:
    return not _NO_TEMPERATURE_MODEL.search(model)


def _prompt_cache_key(instructions: str, model: str) -> str:
    return hashlib.sha256(f"openai-responses\0{model}\0{instructions}".encode()).hexdigest()
