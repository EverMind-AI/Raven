"""Validate single-choice Chat requests and provider responses at JSON and SSE boundaries."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

from raven.providers.registry import find_gateway
from raven.providers.wire import chat_request_defaults
from raven.utils.model_gateway import ContractError, Grant, Refusal, TokenUsage

type Body = dict[str, Any]

_MAX_EVENT = 1024 * 1024
_MAX_HELD = 2 * _MAX_EVENT
_CHAT_FIELDS = {
    "model",
    "messages",
    "temperature",
    "top_p",
    "stop",
    "max_tokens",
    "max_completion_tokens",
    "frequency_penalty",
    "presence_penalty",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "n",
    "stream",
    "stream_options",
}


def _require(condition: bool) -> None:
    if not condition:
        raise ContractError()


def _unique_object(pairs: list[tuple[str, Any]]) -> Body:
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _encode(body: Body) -> bytes:
    return json.dumps(body, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _object(raw: str, *, exclude: str | None = None) -> Body:
    body = json.loads(raw, object_pairs_hook=_unique_object)
    _require(isinstance(body, dict))
    # Encoding also rejects lone surrogates, infinities and overflowed exponents.
    encoded = _encode(body)
    if exclude:
        _require(json.dumps(exclude)[1:-1].encode() not in encoded)
    return body


def _text(content: Any) -> bool:
    return isinstance(content, str) or (
        isinstance(content, list)
        and bool(content)
        and all(
            isinstance(part, dict)
            and part.keys() == {"type", "text"}
            and part["type"] == "text"
            and isinstance(part["text"], str)
            for part in content
        )
    )


def _normalize_assistant(message: Body, *, stream: bool = False) -> None:
    """Remove SDK placeholders without accepting unsupported content or legacy tool calls."""
    for field in ("audio", "function_call", "refusal", "tool_calls", "annotations"):
        if message.get(field) is None:
            message.pop(field, None)
    for field in ("annotations", "tool_calls"):
        if message.get(field) == []:
            del message[field]
    if stream and message.get("role") is None:
        message.pop("role", None)


def _messages(messages: Any, tools: bool, parallel: bool) -> None:
    _require(isinstance(messages, list) and bool(messages))
    pending = set()
    for message in messages:
        _require(isinstance(message, dict))
        role = message.get("role")
        if pending:
            _require(role == "tool" and message.keys() == {"role", "content", "tool_call_id"})
            _require(message["tool_call_id"] in pending and _text(message["content"]))
            pending.remove(message["tool_call_id"])
            continue
        _require(role in ("system", "developer", "user", "assistant"))
        if role == "assistant":
            _normalize_assistant(message)
        _require(message.keys() <= {"role", "name", "content", "tool_calls"})
        if "name" in message:
            _require(isinstance(message["name"], str))
        if "tool_calls" not in message:
            _require(_text(message.get("content")))
            continue
        _require(tools and role == "assistant" and (message.get("content") is None or _text(message["content"])))
        calls = message["tool_calls"]
        _require(isinstance(calls, list) and bool(calls) and (parallel or len(calls) == 1))
        for call in calls:
            _require(isinstance(call, dict) and call.keys() == {"id", "type", "function"})
            _require(call["type"] == "function" and isinstance(call["id"], str) and bool(call["id"]))
            _require(call["id"] not in pending)
            function = call["function"]
            _require(isinstance(function, dict) and function.keys() == {"name", "arguments"})
            _require(isinstance(function["name"], str) and bool(function["name"]))
            _require(isinstance(function["arguments"], str))
            _object(function["arguments"])
            pending.add(call["id"])
    _require(not pending)


def _tools(body: Body) -> set[str]:
    tools = body.get("tools", [])
    _require(isinstance(tools, list))
    names = set()
    for tool in tools:
        _require(isinstance(tool, dict) and tool.keys() == {"type", "function"} and tool["type"] == "function")
        function = tool["function"]
        _require(isinstance(function, dict) and function.keys() <= {"name", "description", "parameters", "strict"})
        name = function.get("name")
        _require(isinstance(name, str) and bool(name) and name not in names)
        _require(isinstance(function.get("parameters", {}), dict))
        _require(isinstance(function.get("description", ""), str) and type(function.get("strict", False)) is bool)
        names.add(name)
    choice = body.get("tool_choice", "auto")
    if isinstance(choice, dict):
        _require(choice.keys() == {"type", "function"} and choice["type"] == "function")
        fn = choice["function"]
        _require(isinstance(fn, dict) and fn.keys() == {"name"} and fn["name"] in names)
        return {fn["name"]}
    _require(choice in ("auto", "none", "required") and (choice != "required" or bool(names)))
    return set() if choice == "none" else names


def chat_body(raw: bytes, grant: Grant, *, local_token: str) -> Body:
    body = _object(raw.decode("utf-8"), exclude=local_token)
    _require(body.keys() <= _CHAT_FIELDS)
    plan = grant.plan
    if body.get("model") != plan.client_model:
        raise ContractError(Refusal.MODEL_UNAVAILABLE)
    if type(body.get("n", 1)) is not int or body.get("n", 1) != 1:
        raise ContractError(Refusal.UNSUPPORTED_CAPABILITY)
    _require(type(body.get("stream", False)) is bool and type(body.get("parallel_tool_calls", False)) is bool)
    if body.get("stream") and "streaming" not in plan.capabilities:
        raise ContractError(Refusal.UNSUPPORTED_CAPABILITY)
    if "stream_options" in body:
        options = body["stream_options"]
        _require(body.get("stream") is True and isinstance(options, dict) and options.keys() == {"include_usage"})
        _require(type(options["include_usage"]) is bool)
    if {"tools", "tool_choice", "parallel_tool_calls"} & body.keys() and "tools" not in plan.capabilities:
        raise ContractError(Refusal.UNSUPPORTED_CAPABILITY)
    if body.get("parallel_tool_calls") and "parallel_tools" not in plan.capabilities:
        raise ContractError(Refusal.UNSUPPORTED_CAPABILITY)
    limits = {"max_tokens", "max_completion_tokens"}.intersection(body)
    _require(len(limits) <= 1)
    if not limits and plan.max_output_tokens is not None:
        body["max_tokens"] = plan.max_output_tokens
    for field in limits:
        limit = body[field]
        _require(
            type(limit) is int and limit > 0 and (plan.max_output_tokens is None or limit <= plan.max_output_tokens)
        )
    for field in {"temperature", "top_p", "frequency_penalty", "presence_penalty"}.intersection(body):
        _require(type(body[field]) in (int, float))
    if "stop" in body:
        stop = body["stop"]
        _require(isinstance(stop, str) or (isinstance(stop, list) and all(isinstance(s, str) for s in stop)))
    _tools(body)
    _messages(body.get("messages"), "tools" in plan.capabilities, "parallel_tools" in plan.capabilities)
    if body.get("tools") and "parallel_tools" not in plan.capabilities:
        body["parallel_tool_calls"] = False
    # Only the verified route can introduce vendor-specific fields after client validation.
    gateway = find_gateway(plan.provider, None, plan.endpoint)
    body.update(chat_request_defaults(plan.provider, plan.stored_model, gateway))
    body["model"] = plan.wire_model
    return body


async def _events(chunks: AsyncIterable[bytes]) -> AsyncIterator[str]:
    pending = bytearray()
    data = bytearray()
    async for chunk in chunks:
        pending.extend(chunk)
        start = 0
        while (end := pending.find(b"\n", start)) >= 0:
            _require(end - start + len(data) <= _MAX_EVENT)
            line = pending[start:end].removesuffix(b"\r").decode("utf-8")
            start = end + 1
            if not line and data:
                yield data[:-1].decode("utf-8")
                data.clear()
            elif line.startswith("data:"):
                data.extend(line[5:].removeprefix(" ").encode("utf-8") + b"\n")
            elif line and not line.startswith(":") and line != "event: message":
                raise ContractError()
        del pending[:start]
        _require(len(pending) + len(data) <= _MAX_EVENT)
    raise ContractError()


class ChatDecoder:
    """Keep terminal and tool events private until the provider confirms completion."""

    def __init__(self, grant: Grant, body: Body):
        self.model = grant.plan.client_model
        self.names = _tools(body)
        choice = body.get("tool_choice")
        self.tool_required = choice == "required" or isinstance(choice, dict)
        self.parallel = "parallel_tools" in grant.plan.capabilities and body.get("parallel_tool_calls", True)
        self.identity: str | None = None
        self.arguments: dict[int, bytearray] = {}
        self.ids: set[str] = set()
        self.pending_text: dict[str, str] = {}
        self.finish: str | None = None
        self.usage: TokenUsage | None = None

    def _tool(self, call: Body, index: int) -> None:
        _require(type(index) is int and 0 <= index <= len(self.arguments) and (self.parallel or index == 0))
        _require(call.keys() <= {"index", "type", "id", "function"})
        fn = call.get("function")
        _require(isinstance(fn, dict) and fn.keys() <= {"name", "arguments"})
        if index not in self.arguments:
            ident = call.get("id")
            _require(isinstance(ident, str) and bool(ident) and ident not in self.ids)
            _require(call.get("type") == "function" and fn.get("name") in self.names)
            self.ids.add(ident)
            self.arguments[index] = bytearray()
        else:
            _require(call.get("id") is None and fn.get("name") is None and call.get("type") in (None, "function"))
        fragment = fn.get("arguments", "")
        _require(isinstance(fragment, str))
        self.arguments[index].extend(fragment.encode("utf-8"))

    def _text_delta(self, field: str, value: str, key: str) -> None:
        # Hold whole events while their text suffix could begin a credential split across deltas.
        text = self.pending_text.pop(field, "") + value
        _require(key not in text)
        start = max(0, len(text) - len(key) + 1)
        while (start := text.find(key[0], start)) >= 0:
            if key.startswith(text[start:]):
                self.pending_text[field] = text[start:]
                break
            start += 1

    def _choice(self, choice: Body, stream: bool, key: str) -> None:
        _require(self.finish is None and type(choice.get("index")) is int and choice["index"] == 0)
        delta = choice.get("delta" if stream else "message")
        _require(isinstance(delta, dict))
        _normalize_assistant(delta, stream=stream)
        _require(delta.keys() <= {"role", "content", "refusal", "tool_calls"})
        _require(delta.get("role", "assistant") == "assistant")
        for name in ("content", "refusal"):
            if delta.get(name) is not None:
                _require(isinstance(delta[name], str))
                self._text_delta(name, delta[name], key)
        if delta.get("tool_calls") is not None:
            calls = delta["tool_calls"]
            _require(isinstance(calls, list))
            for index, call in enumerate(calls):
                _require(isinstance(call, dict))
                if not stream:
                    _require("index" not in call)
                self._tool(call, call.get("index") if stream else index)
        finish = choice.get("finish_reason")
        if finish is None and stream:
            return
        _require(finish in ("stop", "tool_calls", "length", "content_filter"))
        _require(not self.tool_required or finish != "stop")
        _require(bool(self.arguments) == (finish == "tool_calls"))
        for arguments in self.arguments.values():
            _require(key.encode() not in arguments)
            _object(arguments.decode("utf-8"), exclude=key)
        self.finish = finish

    def _frame(self, raw: str, *, stream: bool, key: str) -> bytes:
        frame = _object(raw, exclude=key)
        _require("error" not in frame)
        ident = frame.get("id")
        _require(isinstance(ident, str) and bool(ident) and self.identity in (None, ident))
        self.identity = ident
        choices = frame.get("choices")
        _require(isinstance(choices, list))
        if choices:
            _require(len(choices) == 1 and isinstance(choices[0], dict))
            self._choice(choices[0], stream, key)
        else:
            _require(stream and self.finish is not None and frame.get("usage") is not None)
        if frame.get("usage") is not None:
            usage = frame["usage"]
            _require(isinstance(usage, dict))
            if "prompt_tokens" in usage and "completion_tokens" in usage:
                self.usage = TokenUsage(usage["prompt_tokens"], usage["completion_tokens"])
        if "model" in frame:
            frame["model"] = self.model
        return _encode(frame)

    async def decode(self, chunks: AsyncIterable[bytes], *, stream: bool, key: str) -> AsyncIterator[bytes]:
        held = bytearray()
        if not stream:
            async for chunk in chunks:
                held.extend(chunk)
                _require(len(held) <= 8 * _MAX_EVENT)
            yield self._frame(held.decode("utf-8"), stream=False, key=key)
            return
        async for data in _events(chunks):
            if data == "[DONE]":
                _require(self.finish is not None)
                yield bytes(held) + b"data: [DONE]\n\n"
                return
            frame = self._frame(data, stream=True, key=key)
            event = b"data: " + frame + b"\n\n"
            if self.arguments or self.finish is not None or self.pending_text:
                held.extend(event)
                _require(len(held) <= _MAX_HELD)
            else:
                if held:
                    yield bytes(held)
                    held.clear()
                yield event
