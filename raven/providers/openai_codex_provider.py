"""OpenAI Codex Responses Provider.

LiteLLM owns the credential raven signs in with, but not the request. The
provider was written against LiteLLM 1.85.0, whose bridge to this backend raised:
the account streams a ``response.completed`` whose ``output`` is empty, which
1.95.0 rebuilds from the ``output_item.done`` events and 1.85.0 reports as an
unknown response. Whether the pin's 1.108 bridge can carry this traffic is
untested here; the request path stays ours until it is.

Routing through that bridge also needs the model spelled ``responses/<slug>``
(nothing an account offers is in LiteLLM's table, and without a table entry
there is no bridge), and costs ``prompt_cache_key``, which its allow-list
filters out. That last one is what ``test_openai_codex_provider`` guards.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, AsyncGenerator

import httpx

from raven.providers.base import (
    LLMProvider,
    LLMResponse,
    ProviderHTTPError,
    ToolCallRequest,
    format_llm_error,
)
from raven.providers.call_timeout import call_timeout
from raven.providers.first_byte import (
    FirstByteTimeoutError,
    httpx_timeout,
    stream_first_byte_budget,
)
from raven.providers.responses_stream import _ResponsesStreamState
from raven.providers.tool_calls import convert_context_for_model
from raven.providers.usage import responses_usage

DEFAULT_CODEX_URL = "https://chatgpt.com/backend-api/codex/responses"
DEFAULT_ORIGINATOR = "raven"

# The only replayed function_call id OpenAI's endpoints take: 64 characters at
# most, and a 400 for anything else.
_OPENAI_ITEM_ID = re.compile(r"fc_[A-Za-z0-9_-]{1,61}")


def _convert_tool_choice(
    tool_choice: str | dict[str, Any] | None,
) -> str | dict[str, Any] | None:
    """Translate Chat Completions' named-function shape for Responses."""
    if not isinstance(tool_choice, dict):
        return tool_choice
    function = tool_choice.get("function")
    if tool_choice.get("type") == "function" and isinstance(function, dict) and function.get("name"):
        return {"type": "function", "name": function["name"]}
    return tool_choice


class OpenAICodexProvider(LLMProvider):
    """Use Codex OAuth to call the Responses API."""

    def __init__(self, default_model: str):
        super().__init__(api_key=None, api_base=None)
        self.default_model = default_model

    def wire_model_id(self, model: str) -> str:
        """See ``LLMProvider.wire_model_id``."""
        return _strip_model_prefix(model)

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
        model = model or self.default_model
        system_prompt, input_items = _convert_messages(messages)

        from raven.providers import codex_client_version
        from raven.providers.chatgpt_token import access_token_and_account

        # Refreshing can block, and the credential belongs to LiteLLM's driver.
        access, account_id = await asyncio.to_thread(access_token_and_account)
        # So can asking npm, once per cache window.
        client_version = await asyncio.to_thread(codex_client_version.resolve)
        headers = _build_headers(account_id, access, client_version=client_version)

        body: dict[str, Any] = {
            "model": _strip_model_prefix(model),
            "store": False,
            "stream": True,
            "instructions": system_prompt,
            "input": input_items,
            "text": {"verbosity": "medium"},
            "include": ["reasoning.encrypted_content"],
            "tool_choice": _convert_tool_choice(tool_choice) or "auto",
            "parallel_tool_calls": True,
        }

        # Nothing to group without instructions: every such request would share
        # one key while sharing no prefix.
        if system_prompt:
            body["prompt_cache_key"] = _prompt_cache_key(system_prompt)

        if reasoning_effort:
            body["reasoning"] = {"effort": reasoning_effort}

        if tools:
            body["tools"] = _convert_tools(tools)

        url = DEFAULT_CODEX_URL

        timeout = self.generation.timeout
        # Two budgets, not one: the whole call may take the full timeout, but a
        # stream that goes silent between two SSE lines is given up after the
        # idle budget (reviewed 2026-09-07: this adapter fed the call budget to
        # its per-line watchdog, so a silent Codex stream still waited 600 s
        # with streamIdleTimeout set to 180).
        idle_timeout = getattr(self.generation, "stream_idle_timeout", None) or timeout
        # And the third: getting started. The client's own float bounded every
        # httpx phase at the call budget, so a dead route or a queued gateway
        # cost the whole of it before anyone noticed.
        first_byte = stream_first_byte_budget(self.generation)
        caps = httpx_timeout(self.generation) or timeout
        raw_usage: dict[str, Any] = {}
        try:
            async with call_timeout(timeout):
                content, tool_calls, finish_reason = await _request_codex(
                    url,
                    headers,
                    body,
                    timeout=caps,
                    idle_timeout=idle_timeout,
                    first_byte=first_byte,
                    usage_sink=raw_usage,
                )
            return LLMResponse(
                content=content,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=responses_usage(raw_usage),
            )
        except Exception as e:
            classification = self.classify_error(e)
            return LLMResponse(
                content=format_llm_error(e, classification, provider="openai_codex"),
                finish_reason="error",
                usage=responses_usage(raw_usage),
                error_classification=classification,
            )

    def get_default_model(self) -> str:
        return self.default_model


def _strip_model_prefix(model: str) -> str:
    """The id the Responses API is asked for. See ``providers.wire``.

    The stored id names this provider so nothing else can claim it; the backend
    knows only the vendor's own slug.
    """
    from raven.providers.registry import find_by_name
    from raven.providers.wire import wire_model

    return wire_model(model, spec=find_by_name("openai_codex"))


def _build_headers(account_id: str, token: str, *, client_version: str) -> dict[str, str]:
    """``client_version`` goes where the official CLI puts its own release: a
    ``version`` header on every request (``create_openai_provider`` in
    ``codex-rs/model-provider-info``). The backend gates models by client version,
    and a request that names none leaves the backend to assume one."""
    return {
        "Authorization": f"Bearer {token}",
        "chatgpt-account-id": account_id,
        "OpenAI-Beta": "responses=experimental",
        "originator": DEFAULT_ORIGINATOR,
        "version": client_version,
        "User-Agent": "raven (python)",
        "accept": "text/event-stream",
        "content-type": "application/json",
    }


async def _request_codex(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: Any,
    idle_timeout: float | None = None,
    first_byte: float = 0.0,
    usage_sink: dict[str, Any] | None = None,
) -> tuple[str, list[ToolCallRequest], str]:
    """One Codex request. ``timeout`` bounds the call; ``idle_timeout`` (the
    stream-idle budget, defaulting to the call budget) bounds the silence
    between two SSE lines, which is the watchdog ``_iter_sse`` runs; and
    ``first_byte`` bounds the wait for that stream's first event. ``timeout``
    may be an ``httpx.Timeout`` so the pre-generation phases can be narrower
    than the read."""
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", url, headers=headers, json=body) as response:
            if response.status_code != 200:
                text = await response.aread()
                raise ProviderHTTPError(
                    response.status_code, _friendly_error(response.status_code, text.decode("utf-8", "ignore"))
                )
            return await _consume_sse(response, idle_timeout or timeout, usage_sink=usage_sink, first_byte=first_byte)


def _convert_tools(tools: list[dict[str, Any]], *, default_strict: bool | None = None) -> list[dict[str, Any]]:
    """Convert OpenAI function-calling schema to Codex flat format."""
    converted: list[dict[str, Any]] = []
    for tool in tools:
        fn = (tool.get("function") or {}) if tool.get("type") == "function" else tool
        name = fn.get("name")
        if not name:
            continue
        params = fn.get("parameters") or {}
        entry: dict[str, Any] = {
            "type": "function",
            "name": name,
            "description": fn.get("description") or "",
            "parameters": params if isinstance(params, dict) else {},
        }
        if default_strict is not None:
            strict = fn.get("strict")
            entry["strict"] = strict if isinstance(strict, bool) else default_strict
        converted.append(entry)
    return converted


def _convert_messages(
    messages: list[dict[str, Any]],
    *,
    openai_item_ids: bool = True,
    reasoning_provider: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """History -> Responses ``instructions`` and ``input``.

    A stored call's id is ``call_id|item_id``, and the item id is whatever the
    vendor that answered minted. OpenAI's endpoints refuse a ``function_call``
    id outside their own shape, so under ``openai_item_ids`` another vendor's
    UUID is replaced. Other vendors keep their original item ids when unique.
    Replacement ids encode the call's position in the request history.

    A stored assistant row's ``thinking_blocks`` may hold Responses reasoning
    items. Only the ones this destination minted go back -- a vendor's encrypted
    content is not another vendor's to verify -- so the row records its origin
    under ``_raven_provider`` and the mark is stripped before sending. An
    Anthropic thought block is not a Responses item and never rides this list.
    """
    system_prompt = ""
    input_items: list[dict[str, Any]] = []
    used_item_ids: set[str] = set()

    for idx, msg in enumerate(convert_context_for_model(messages, split_responses_ids=True)):
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            system_prompt = content if isinstance(content, str) else ""
            continue

        if role == "user":
            input_items.append(_convert_user_message(content))
            continue

        if role == "assistant":
            for block in msg.get("thinking_blocks") or []:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "reasoning"
                    and reasoning_provider is not None
                    and block.get("_raven_provider") == reasoning_provider
                ):
                    input_items.append({key: value for key, value in block.items() if key != "_raven_provider"})
            # Handle text first.
            if isinstance(content, str) and content:
                input_items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        # `annotations` is required on a `ResponseOutputTextParam`
                        # and is the reply's own field, not a request one: an
                        # assistant message being replayed has none to carry, so
                        # the empty list is the shape rather than a placeholder.
                        "content": [{"type": "output_text", "text": content, "annotations": []}],
                        "status": "completed",
                        "id": f"msg_{idx}",
                    }
                )
            # Then handle tool calls.
            for n, tool_call in enumerate(msg.get("tool_calls", []) or []):
                fn = tool_call.get("function") or {}
                call_id, item_id = _split_tool_call_id(tool_call.get("id"))
                if not item_id or (openai_item_ids and not _OPENAI_ITEM_ID.fullmatch(item_id)):
                    item_id = f"fc_{idx}_{n}" if n else f"fc_{idx}"
                if item_id in used_item_ids:
                    base = f"fc_{idx}_{n}"
                    item_id = base
                    duplicate = 1
                    while item_id in used_item_ids:
                        item_id = f"{base}_{duplicate}"
                        duplicate += 1
                used_item_ids.add(item_id)
                input_items.append(
                    {
                        "type": "function_call",
                        "id": item_id,
                        "call_id": call_id,
                        "name": fn.get("name"),
                        "arguments": fn.get("arguments") or "{}",
                    }
                )
            continue

        if role == "tool":
            call_id, _ = _split_tool_call_id(msg.get("tool_call_id"))
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": _convert_tool_output(content),
                }
            )
            continue

    return system_prompt, input_items


def _convert_tool_output(content: Any) -> Any:
    """Tool result -> Responses ``function_call_output.output``.

    A plain string passes through. A multimodal block list becomes the array
    form (``input_text`` / ``input_image``), which the Responses API accepts for
    tool output -- unlike Chat Completions, whose ``role:"tool"`` content is
    typed ``string | ChatCompletionContentPartText[]`` and so cannot carry an
    image at all.

    The important part is what this does NOT do: ``json.dumps`` a block list.
    That would serialize an image's whole base64 payload into the output as
    prose -- nothing would error, and the model would see megabytes of gibberish
    instead of a picture.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return json.dumps(content, ensure_ascii=False)

    texts: list[str] = []
    parts: list[dict[str, Any]] = []
    has_image = False
    for item in content:
        if not isinstance(item, dict):
            texts.append(str(item))
            parts.append({"type": "input_text", "text": str(item)})
            continue
        if item.get("type") == "text":
            text = item.get("text", "")
            texts.append(text)
            parts.append({"type": "input_text", "text": text})
        elif item.get("type") == "image_url":
            url = (item.get("image_url") or {}).get("url")
            if url:
                has_image = True
                parts.append({"type": "input_image", "image_url": url, "detail": "auto"})
        else:
            # Unknown block: serializing it is fine (it carries no base64), but
            # it must still reach the model rather than being dropped.
            blob = json.dumps(item, ensure_ascii=False)
            texts.append(blob)
            parts.append({"type": "input_text", "text": blob})

    if has_image:
        return parts
    # No image to preserve, so keep the simpler string form the API has always
    # accepted rather than gratuitously switching shape.
    return "\n".join(texts)


def _convert_user_message(content: Any) -> dict[str, Any]:
    if isinstance(content, str):
        return {"role": "user", "content": [{"type": "input_text", "text": content}]}
    if isinstance(content, list):
        converted: list[dict[str, Any]] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                converted.append({"type": "input_text", "text": item.get("text", "")})
            elif item.get("type") == "image_url":
                url = (item.get("image_url") or {}).get("url")
                if url:
                    converted.append({"type": "input_image", "image_url": url, "detail": "auto"})
        if converted:
            return {"role": "user", "content": converted}
    return {"role": "user", "content": [{"type": "input_text", "text": ""}]}


def _split_tool_call_id(tool_call_id: Any) -> tuple[str, str | None]:
    if isinstance(tool_call_id, str) and tool_call_id:
        if "|" in tool_call_id:
            call_id, item_id = tool_call_id.split("|", 1)
            return call_id, item_id or None
        return tool_call_id, None
    return "call_0", None


def _prompt_cache_key(system_prompt: str) -> str:
    """Group requests that share a cached prefix -- which is the instructions.

    Keyed on the whole transcript before, which grows every turn: the key was
    different on every request, so the one thing it exists for -- landing
    requests with a common prefix on the same cache -- never happened.
    """
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()


async def _iter_sse(
    response: httpx.Response, timeout: float, first_byte: float = 0.0
) -> AsyncGenerator[dict[str, Any], None]:
    buffer: list[str] = []
    # Per-event idle cap: aiter_lines resets httpx's read timer on every byte,
    # so a trickle/keepalive stall never trips it. wait_for on each line bounds
    # the silence between SSE lines without penalizing a long, progressing run.
    # The *first* line gets its own, much shorter bound where one is configured
    # (``llmFirstByteTimeout``): a stream that never started is a different
    # event from one that stopped mid-answer. 0 leaves both on the idle cap.
    lines = response.aiter_lines()
    started = asyncio.get_running_loop().time()
    opening = first_byte > 0
    while True:
        try:
            line = await asyncio.wait_for(lines.__anext__(), first_byte if opening else timeout)
        except StopAsyncIteration:
            break
        except TimeoutError as exc:
            if not opening:
                raise
            waited = asyncio.get_running_loop().time() - started
            raise FirstByteTimeoutError(
                phase="waiting for the first stream event", budget=first_byte, waited=waited
            ) from exc
        opening = False
        if line == "":
            if buffer:
                data_lines = [ln[5:].strip() for ln in buffer if ln.startswith("data:")]
                buffer = []
                if not data_lines:
                    continue
                data = "\n".join(data_lines).strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    yield json.loads(data)
                except Exception:
                    continue
            continue
        buffer.append(line)


async def _consume_sse_state(
    response: httpx.Response,
    timeout: float,
    *,
    usage_sink: dict[str, Any] | None = None,
    first_byte: float = 0.0,
) -> _ResponsesStreamState:
    """Consume one Responses SSE body into the state both readers can ask."""
    state = _ResponsesStreamState(usage_sink)
    async for event in _iter_sse(response, timeout, first_byte):
        state.feed(event)
    return state


async def _consume_sse(
    response: httpx.Response,
    timeout: float,
    *,
    usage_sink: dict[str, Any] | None = None,
    first_byte: float = 0.0,
) -> tuple[str, list[ToolCallRequest], str]:
    """Consume one Responses SSE body into the reply ``chat`` returns."""
    state = await _consume_sse_state(response, timeout, usage_sink=usage_sink, first_byte=first_byte)
    return state.result()


def _friendly_error(status_code: int, raw: str) -> str:
    if status_code == 429:
        return "ChatGPT usage quota exceeded or rate limit triggered. Please try again later."
    return f"HTTP {status_code}: {raw}"
