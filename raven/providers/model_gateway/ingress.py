"""Authenticate loopback model requests against the execution machine's live grants."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import socket
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from aiohttp import HttpVersion11, web
from aiohttp.web_request import BaseRequest

from raven.providers.model_gateway.codecs.chat import Body, chat_body
from raven.providers.model_gateway.transport import ChatAttempt, UpstreamError
from raven.utils.model_gateway import ContractError, Grant, GrantTarget, LocalToken, Refusal

_LOOPBACK = "127.0.0.1"
_MAX_BODY = 8 * 1024 * 1024
_OTHER_AUTH = ("Proxy-Authorization", "X-Api-Key", "Api-Key", "X-Goog-Api-Key", "X-Auth-Token")
_OPERATIONS = {("POST", "/v1/chat/completions"): "chat", ("GET", "/v1/models"): "models"}
_JSON_TYPE = re.compile(r'application/json(?:\s*;\s*charset=(?:utf-8|"utf-8"))?', re.IGNORECASE)


@dataclass(slots=True)
class _Binding:
    grant: Grant
    pending: set[asyncio.Task] = field(default_factory=set)
    released: bool = False

    def release(self) -> None:
        self.released = True
        for task in self.pending:
            task.cancel()


def _error(status: int, code: Refusal) -> web.Response:
    response = web.json_response({"error": {"code": code.value}}, status=status)
    response.force_close()
    return response


async def _relay(request: BaseRequest, attempt: ChatAttempt, *, stream: bool) -> web.StreamResponse:
    headers = {"X-Request-ID": attempt.request_id}
    response = None
    try:
        async with aclosing(attempt.chunks) as chunks:
            if not stream:
                data = b"".join([chunk async for chunk in chunks])
                return web.Response(body=data, content_type="application/json", headers=headers)
            async for chunk in chunks:
                if response is None:
                    response = web.StreamResponse(headers=headers)
                    response.content_type = "text/event-stream"
                    await response.prepare(request)
                await response.write(chunk)
    except (Exception, asyncio.CancelledError) as exc:
        if response is not None:
            # Do not signal success with a clean chunked EOF after partial output.
            if request.transport is not None:
                request.transport.close()
            return response
        if not isinstance(exc, UpstreamError):
            raise
        if exc.retry_after is not None:
            headers["Retry-After"] = exc.retry_after
        error = {"code": exc.code, "message": exc.code, "request_id": attempt.request_id}
        return web.json_response({"error": error}, status=exc.status, headers=headers)
    if response is None:
        return _error(502, Refusal.GATEWAY_UNAVAILABLE)
    return response


class ModelGateway:
    """One listener. The local resolver supplies the independently verified executing grant."""

    def __init__(
        self,
        *,
        resolve: Callable[[GrantTarget], Grant | None] | None = None,
        infer: Callable[[Grant, Body], Awaitable[Body | ChatAttempt]] | None = None,
    ) -> None:
        self._resolve = resolve
        self._infer = infer
        self._tokens: dict[bytes, _Binding] = {}
        self._runner: web.ServerRunner | None = None
        self._listener: socket.socket | None = None
        self._host = ""
        self._lock = asyncio.Lock()

    async def start(self) -> str:
        """Return the Agent base URL, including /v1."""
        async with self._lock:
            if self._runner is None:
                # Dispatch raw targets directly so no router can normalize a URL or send 100 before authentication.
                logger = logging.Logger(__name__)
                logger.disabled = True
                server = web.Server(
                    self._handle,
                    access_log=None,
                    logger=logger,
                    handler_cancellation=True,
                    auto_decompress=False,
                    lingering_time=0,
                )
                runner = web.ServerRunner(server, shutdown_timeout=1)
                await runner.setup()
                listener = socket.socket()
                try:
                    listener.bind((_LOOPBACK, 0))
                    await web.SockSite(runner, listener).start()
                    self._host = f"{_LOOPBACK}:{runner.addresses[0][1]}"
                except BaseException:
                    listener.close()
                    await runner.cleanup()
                    raise
                self._runner = runner
                self._listener = listener
            return f"http://{self._host}/v1"

    def abort(self) -> None:
        """Stop accepting connections after the owner loop has already closed."""
        self._tokens.clear()
        self._host = ""
        self._runner = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None

    async def close(self) -> None:
        async with self._lock:
            runner, self._runner = self._runner, None
            self._listener = None
            for binding in self._tokens.values():
                binding.release()
            self._tokens.clear()
            self._host = ""
            if runner is not None:
                await runner.cleanup()

    def _check_execution(self, grant: Grant) -> None:
        if self._resolve is None or self._resolve(grant.target) != grant:
            raise ContractError(Refusal.GRANT_CLOSED)

    def issue(self, grant: Grant) -> LocalToken:
        """Issue a process token only for an already installed, active model grant."""
        if self._runner is None:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
        if grant.plan.agent_protocol != "chat" or grant.plan.upstream_protocol != "chat":
            raise ContractError(Refusal.UNSUPPORTED_PROTOCOL)
        self._check_execution(grant)
        if any(active.grant.target == grant.target for active in self._tokens.values()):
            raise ContractError(Refusal.GRANT_CONFLICT)
        token = LocalToken(grant, secrets.token_urlsafe(32))
        self._tokens[hashlib.sha256(token.agent_token().encode()).digest()] = _Binding(grant)
        return token

    def revoke(self, target: GrantTarget) -> None:
        """Invalidate the process token when the execution machine releases its grant."""
        for digest, binding in self._tokens.items():
            if binding.grant.target == target:
                self._tokens.pop(digest).release()
                break

    def _authorize(self, request: BaseRequest, operation: str) -> _Binding:
        headers = request.headers
        values = headers.getall("Authorization", [])
        if len(values) != 1 or any(name in headers for name in _OTHER_AUTH):
            raise ContractError(Refusal.AUTHENTICATION_FAILED)
        match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{43})", values[0])
        if not match:
            raise ContractError(Refusal.AUTHENTICATION_FAILED)
        binding = self._tokens.get(hashlib.sha256(match[1].encode()).digest())
        if binding is None:
            raise ContractError(Refusal.AUTHENTICATION_FAILED)
        self._check_execution(binding.grant)
        if operation not in binding.grant.plan.operations:
            raise ContractError(Refusal.OPERATION_DENIED)
        return binding

    async def _handle(self, request: BaseRequest) -> web.StreamResponse:
        headers = request.headers
        operation = _OPERATIONS.get((request.method, request.raw_path))
        if (
            operation is None
            or request.remote != _LOOPBACK
            or headers.getall("Host", []) != [self._host]
            or "Origin" in headers
            or "Upgrade" in headers
            or any(name.lower().startswith("x-raven-") for name in headers)
        ):
            return _error(403, Refusal.OPERATION_DENIED)
        try:
            binding = self._authorize(request, operation)
            if "Content-Encoding" in headers:
                return _error(415, Refusal.INVALID_MESSAGE)
            if operation == "models":
                if request.body_exists or "Expect" in headers:
                    return _error(400, Refusal.INVALID_MESSAGE)
                model = {"id": binding.grant.plan.client_model, "object": "model", "owned_by": "raven", "created": 0}
                return web.json_response({"object": "list", "data": [model]})
            return await self._chat(request, binding)
        except ContractError as exc:
            return _error(401 if exc.code == Refusal.AUTHENTICATION_FAILED else 403, exc.code)
        except Exception:
            return _error(503, Refusal.GATEWAY_UNAVAILABLE)

    async def _chat(self, request: BaseRequest, binding: _Binding) -> web.StreamResponse:
        grant = binding.grant
        content_types = request.headers.getall("Content-Type", [])
        if len(content_types) != 1 or not _JSON_TYPE.fullmatch(content_types[0]):
            return _error(415, Refusal.INVALID_MESSAGE)
        if (request.content_length or 0) > _MAX_BODY:
            return _error(413, Refusal.INVALID_MESSAGE)
        expectations = request.headers.getall("Expect", [])
        if expectations:
            if request.version != HttpVersion11 or [v.lower() for v in expectations] != ["100-continue"]:
                return _error(417, Refusal.INVALID_MESSAGE)
            await request.writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        try:
            raw = await request.clone(client_max_size=_MAX_BODY).read()
            body = chat_body(raw, grant, local_token=request.headers["Authorization"].split(" ")[1])
        except web.HTTPRequestEntityTooLarge:
            return _error(413, Refusal.INVALID_MESSAGE)
        except ContractError as exc:
            return _error(400, exc.code)
        except (ValueError, TypeError, RecursionError):
            return _error(400, Refusal.INVALID_MESSAGE)

        # The grant or token could have been released while waiting for the body.
        if self._authorize(request, "chat") is not binding:
            return _error(403, Refusal.GRANT_CLOSED)
        if urlsplit(grant.plan.endpoint).netloc == self._host:
            return _error(403, Refusal.ENDPOINT_DENIED)
        task = asyncio.current_task()
        if self._infer is None or task is None:
            return _error(503, Refusal.GATEWAY_UNAVAILABLE)
        binding.pending.add(task)
        try:
            result = await self._infer(grant, body)
            if binding.released:
                return _error(403, Refusal.GRANT_CLOSED)
            if isinstance(result, ChatAttempt):
                return await _relay(request, result, stream=body.get("stream", False))
            if body.get("stream") or not isinstance(result, dict) or "error" in result:
                return _error(502, Refusal.GATEWAY_UNAVAILABLE)
            if "model" in result:
                result = {**result, "model": grant.plan.client_model}
            return web.json_response(result)
        except asyncio.CancelledError:
            if binding.released:
                return _error(403, Refusal.GRANT_CLOSED)
            raise
        except Exception:
            return _error(502, Refusal.GATEWAY_UNAVAILABLE)
        finally:
            binding.pending.discard(task)
