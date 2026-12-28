"""Azure OpenAI provider implementation with API version 2024-10-21."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any
from urllib.parse import urljoin

import httpx
import json_repair

from raven.providers.base import (
    LLMProvider,
    LLMResponse,
    ProviderHTTPError,
    RunMeta,
    ToolCallRequest,
    format_llm_error,
)
from raven.providers.tool_arguments import object_arguments
from raven.providers.tool_calls import convert_context_for_model
from raven.providers.tool_names import normalized_tool_name
from raven.providers.usage import token_count

_AZURE_MSG_KEYS = frozenset({"role", "content", "tool_calls", "tool_call_id", "name"})


class AzureOpenAIProvider(LLMProvider):
    """
    Azure OpenAI provider with API version 2024-10-21 compliance.

    Features:
    - Hardcoded API version 2024-10-21
    - Uses model field as Azure deployment name in URL path
    - Uses api-key header instead of Authorization Bearer
    - Uses max_completion_tokens instead of max_tokens
    - Direct HTTP calls, bypasses LiteLLM
    """

    def __init__(
        self,
        api_key: str = "",
        api_base: str = "",
        default_model: str = "gpt-5.6-sol",
        deployment: str = "",
        api_version: str = "2024-10-21",
        tls_verify: bool = True,
    ):
        super().__init__(api_key, api_base)
        self.default_model = default_model
        # Empty means "the model id names the deployment", which is how every
        # config written before the field existed says it.
        self.deployment = deployment
        self.api_version = api_version
        self.tls_verify = tls_verify

        if not api_key:
            raise ValueError("Azure OpenAI api_key is required")
        if not api_base:
            raise ValueError("Azure OpenAI api_base is required")

        if not api_base.endswith("/"):
            api_base += "/"
        self.api_base = api_base

    def wire_model_id(self, model: str) -> str:
        """See ``LLMProvider.wire_model_id``.

        A configured ``deployment`` decides; otherwise the model id names it, as
        it did before the field existed. Falling back rather than requiring the
        field keeps working configs working -- and it is why the id may still
        not carry a prefix in that case: whatever is here goes into the URL path.
        """
        from raven.providers.registry import find_by_name
        from raven.providers.wire import wire_model

        return self.deployment or wire_model(model, spec=find_by_name("azure_openai"))

    def _build_chat_url(self, deployment_name: str) -> str:
        """Build the Azure OpenAI chat completions URL."""
        # Azure OpenAI URL format:
        # https://{resource}.openai.azure.com/openai/deployments/{deployment}/chat/completions?api-version={version}
        deployment_name = self.wire_model_id(deployment_name)

        base_url = self.api_base
        if not base_url.endswith("/"):
            base_url += "/"

        url = urljoin(base_url, f"openai/deployments/{deployment_name}/chat/completions")
        return f"{url}?api-version={self.api_version}"

    def _build_headers(self) -> dict[str, str]:
        """Build headers for Azure OpenAI API with api-key header."""
        assert self.api_key is not None  # noqa: S101 - the constructor refuses an empty api_key
        return {
            "Content-Type": "application/json",
            "api-key": self.api_key,  # Azure OpenAI uses api-key header, not Authorization
            "x-session-affinity": uuid.uuid4().hex,  # For cache locality
        }

    @staticmethod
    def _is_gpt5_or_later(deployment_name: str) -> bool:
        """Return True for GPT-5 and newer generations.

        Any name containing ``gpt-5`` keeps the legacy substring protection from
        main, including glued names such as ``mygpt-5`` or ``mygpt-50``. Every
        ``gpt-<number>`` token not preceded by a letter or digit is also parsed
        for its generation, even with a trailing suffix such as ``gpt-6x``.
        Legacy ``gpt-35*`` names are GPT-3.5, and two-digit 40-49 names such as
        ``gpt-40`` or ``gpt-41`` are GPT-4.x shorthands; those tokens are skipped
        individually so a later newer-generation token still matches. The hyphen
        is required: ``notgpt-6`` and ``gpt6`` are not recognized as generations.
        """
        name = deployment_name.lower()
        if "gpt-5" in name:
            return True
        for match in re.finditer(r"(?<![a-z0-9])gpt-(\d+)", name):
            generation = int(match.group(1))
            if generation == 35 or 40 <= generation <= 49:
                continue
            if generation >= 5:
                return True
        return False

    @staticmethod
    def _supports_temperature(
        deployment_name: str,
        reasoning_effort: str | None = None,
    ) -> bool:
        """Return True when temperature is likely supported for this deployment."""
        if reasoning_effort:
            return False
        name = deployment_name.lower()
        if AzureOpenAIProvider._is_gpt5_or_later(name):
            return False
        # Match o1/o3/o4 only as their own token so a custom deployment name like
        # "demo1" still supports temperature. Names that glue the token to
        # letters (such as "myo1") are not recognized, a tradeoff accepted to
        # avoid that false positive.
        return not re.search(r"(?<![a-z0-9])o[134]", name)

    def _prepare_request_payload(
        self,
        deployment_name: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Prepare the request payload with Azure OpenAI 2024-10-21 compliance."""
        # The configured deployment can carry the real model family while the
        # model id is a generic alias, so check both names.
        names = (deployment_name, self.wire_model_id(deployment_name))
        payload: dict[str, Any] = {
            "messages": self._sanitize_request_messages(
                self._sanitize_empty_content(convert_context_for_model(messages)),
                _AZURE_MSG_KEYS,
            ),
        }
        # Azure API 2024-10-21 uses max_completion_tokens, and treats it as
        # optional. Only a caller's own pin ever names one; absent that, the
        # deployment's own limit applies.
        if max_tokens is not None:
            payload["max_completion_tokens"] = max(1, max_tokens)

        if all(self._supports_temperature(name, reasoning_effort) for name in names):
            payload["temperature"] = temperature

        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort

        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
            # Only the passed model id is checked, with a substring match: a
            # separately configured deployment is ignored, and "gpt-50" also
            # matches "gpt-5".
            if "gpt-5" in deployment_name.lower():
                # GPT-5.x Chat Completions reject tools under any reasoning effort but "none".
                payload["reasoning_effort"] = "none"

        return payload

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
        """
        Send a chat completion request to Azure OpenAI.

        Args:
            messages: List of message dicts with 'role' and 'content'.
            tools: Optional list of tool definitions in OpenAI format.
            model: Model identifier (used as deployment name).
            max_tokens: Maximum tokens in response (mapped to max_completion_tokens).
            temperature: Sampling temperature.
            reasoning_effort: Optional reasoning effort parameter.

        Returns:
            LLMResponse with content and/or tool calls.
        """
        deployment_name = model or self.default_model
        url = self._build_chat_url(deployment_name)
        headers = self._build_headers()
        payload = self._prepare_request_payload(
            deployment_name,
            messages,
            tools,
            max_tokens,
            temperature,
            reasoning_effort,
            tool_choice=tool_choice,
        )

        try:
            async with httpx.AsyncClient(timeout=self.generation.timeout, verify=self.tls_verify) as client:
                response = await asyncio.wait_for(
                    client.post(url, headers=headers, json=payload), self.generation.timeout
                )
                if response.status_code != 200:
                    exc = ProviderHTTPError(
                        response.status_code, f"Azure OpenAI API Error {response.status_code}: {response.text}"
                    )
                    classification = self.classify_error(exc)
                    return LLMResponse(
                        content=format_llm_error(exc, classification, provider="azure_openai"),
                        finish_reason="error",
                        error_classification=classification,
                    )

                response_data = response.json()
                return self._parse_response(response_data)

        except Exception as e:
            classification = self.classify_error(e)
            return LLMResponse(
                content=format_llm_error(e, classification, provider="azure_openai"),
                finish_reason="error",
                error_classification=classification,
            )

    def _parse_response(self, response: dict[str, Any]) -> LLMResponse:
        """Parse Azure OpenAI response into our standard format."""
        try:
            choice = response["choices"][0]
            message = choice["message"]

            tool_calls = []
            if message.get("tool_calls"):
                for tc in message["tool_calls"]:
                    # Parse arguments from JSON string if needed. Whether the
                    # repair was needed travels with the call: a cut mid-blob
                    # is closed here silently, and that repair is the one local
                    # signal that the call never finished arriving.
                    args = sent = tc["function"]["arguments"]
                    repaired = False
                    if args is None or (isinstance(args, str) and not args.strip()):
                        # Absent or whitespace-only arguments are an empty
                        # object, not a repair.
                        args = {}
                    elif isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = json_repair.loads(args)
                            repaired = True
                    args, parked = object_arguments(args, sent)
                    repaired = repaired or parked

                    tool_calls.append(
                        ToolCallRequest(
                            id=tc["id"],
                            name=normalized_tool_name(tc["function"]["name"]),
                            arguments=args,
                            run_meta=RunMeta(arguments_repaired=True) if repaired else None,
                        )
                    )

            usage = {}
            if response.get("usage"):
                usage_data = response["usage"]
                usage = {
                    "prompt_tokens": usage_data.get("prompt_tokens", 0),
                    "completion_tokens": usage_data.get("completion_tokens", 0),
                    "total_tokens": usage_data.get("total_tokens", 0),
                }
                # Prompt-cache counts, reported only on models that cache.
                # ``prompt_tokens`` already includes them (the accounting
                # default), so these break it down rather than add to it. Left
                # out when unreported: written as 0 they would claim a cache
                # miss or a write the response never reported.
                prompt_details = usage_data.get("prompt_tokens_details")
                if isinstance(prompt_details, dict):
                    cached = token_count(prompt_details.get("cached_tokens"))
                    if cached is not None:
                        usage["cache_read_input_tokens"] = cached
                    # GPT-5.6 and later report writes too; the LiteLLM and
                    # Responses paths already map the same wire shape.
                    written = token_count(prompt_details.get("cache_write_tokens"))
                    if written is not None:
                        usage["cache_creation_input_tokens"] = written
                # Part of completion_tokens, and the one count that says a turn
                # which returned nothing still thought. Left out when unreported:
                # written as 0 it would read as a turn that did not think.
                details = usage_data.get("completion_tokens_details")
                reasoning = token_count(details.get("reasoning_tokens")) if isinstance(details, dict) else None
                if reasoning is not None:
                    usage["reasoning_tokens"] = reasoning

            reasoning_content = message.get("reasoning_content") or None

            content = message.get("content")
            # A choice that names none never said how it ended; ``stop`` here
            # made a cut reply read as a finished one.
            finish_reason = choice.get("finish_reason") or "unknown"
            # Chat Completions carries a model refusal in ``message.refusal``
            # with ``content: null`` and ``finish_reason: "stop"``; surface it
            # the same way the LiteLLM and Responses paths do.
            refusal = message.get("refusal")
            if isinstance(refusal, str) and refusal:
                content = content or refusal
                finish_reason = "refusal"

            return LLMResponse(
                content=content,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
                reasoning_content=reasoning_content,
            )

        except (KeyError, IndexError) as e:
            err = ValueError(f"unexpected Azure OpenAI response shape: {e!r}")
            classification = self.classify_error(err)
            return LLMResponse(
                content=format_llm_error(err, classification, provider="azure_openai"),
                finish_reason="error",
                error_classification=classification,
            )

    def get_default_model(self) -> str:
        """Get the default model (also used as default deployment name)."""
        return self.default_model
