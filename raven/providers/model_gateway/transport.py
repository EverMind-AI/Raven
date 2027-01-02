"""Send a single Chat attempt from the execution machine to its authorized provider."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

from raven.providers.model_gateway.codecs.chat import Body, ChatDecoder
from raven.providers.model_gateway.outbound import approve_endpoint
from raven.providers.model_gateway.usage import Terminal
from raven.utils.model_gateway import ContractError, Grant, Refusal, TokenUsage

# OpenCode scans error text for retryable HTTP numbers, including the request ID.
_REQUEST_ALPHABET = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


class UpstreamError(Exception):
    def __init__(self, status: int, code: str, retry_after: str | None = None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.retry_after = retry_after


@dataclass(slots=True)
class ChatAttempt:
    request_id: str
    chunks: AsyncGenerator[bytes]


def _check_response(response: aiohttp.ClientResponse, expected: str) -> None:
    if response.status in (401, 403):
        # OpenCode retries 5xx. A refused upstream credential cannot recover by replaying the prompt.
        raise UpstreamError(403, "upstream_auth_failed")
    if response.status == 429:
        delay = response.headers.get("Retry-After", "")
        raise UpstreamError(429, "upstream_rate_limited", delay if re.fullmatch(r"[0-9]{1,5}", delay) else None)
    if response.status in (408, 504):
        raise UpstreamError(504, "upstream_timeout")
    if response.status == 503:
        raise UpstreamError(503, "upstream_unavailable")
    if response.status != 200:
        raise UpstreamError(502, "upstream_error")
    types = response.headers.getall("Content-Type", [])
    if (
        len(types) != 1
        or not re.fullmatch(expected + r'(?:\s*;\s*charset=(?:utf-8|"utf-8"))?', types[0], re.I)
        or "Content-Encoding" in response.headers
    ):
        raise UpstreamError(502, "invalid_upstream_response")


class ChatTransport:
    """The caller closes this transport after draining the listener."""

    def __init__(
        self,
        credential: Callable[[Grant], str],
        *,
        observe: Callable[[Grant, str, Terminal, TokenUsage | None], None] | None = None,
        observe_unreachable: Callable[[Grant, str, Terminal, TokenUsage | None], None] | None = None,
        local_endpoints: frozenset[str] = frozenset(),
    ):
        self._credential = credential
        self._observe = observe
        self._observe_unreachable = observe_unreachable or observe
        self._local_endpoints = frozenset(local_endpoints)
        self._client: aiohttp.ClientSession | None = None

    def abort(self) -> None:
        """Discard the non-pooling session after its loop has gone."""
        if self._client is not None:
            self._client.detach()
            self._client = None

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _session(self) -> aiohttp.ClientSession:
        if self._client is None:
            # Different authorities can pin to the same IP. Never reuse that IP's TLS session across them.
            self._client = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(force_close=True),
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
                auto_decompress=False,
                timeout=aiohttp.ClientTimeout(total=None, connect=15, sock_read=120),
            )
        return self._client

    async def __call__(self, grant: Grant, body: Body) -> ChatAttempt:
        request_id = secrets.token_hex(16).translate(_REQUEST_ALPHABET)
        return ChatAttempt(request_id, self._send(grant, body, request_id))

    async def _send(self, grant: Grant, body: Body, request_id: str) -> AsyncGenerator[bytes]:
        observer = self._observe
        status: Terminal = "failed"
        usage = None
        try:
            plan = grant.plan
            if (
                plan.upstream_protocol != "chat"
                or plan.agent_protocol != "chat"
                or body.get("model") != plan.wire_model
            ):
                raise ContractError(Refusal.OPERATION_DENIED)
            url = urlsplit(plan.endpoint)
            target = await approve_endpoint(plan.endpoint, local_endpoints=self._local_endpoints)
            key = self._credential(grant)
            if not key or not key.isascii() or not key.isprintable() or " " in key:
                raise ContractError(Refusal.KEY_UNAVAILABLE)
            stream = body.get("stream", False)
            expected = "text/event-stream" if stream else "application/json"
            headers = {
                "Host": url.netloc,
                "Authorization": f"Bearer {key}",
                "Accept": expected,
                "Accept-Encoding": "identity",
            }
            decoder = ChatDecoder(grant, body)
            async with self._session().post(
                target.rstrip("/") + "/chat/completions",
                server_hostname=url.hostname,
                headers=headers,
                json=body,
                allow_redirects=False,
            ) as response:
                _check_response(response, expected)
                async for chunk in decoder.decode(response.content.iter_chunked(16384), stream=stream, key=key):
                    status = "interrupted"
                    yield chunk
                status = "completed"
                usage = decoder.usage
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        except UpstreamError:
            raise
        except ContractError as exc:
            if exc.code == Refusal.INVALID_MESSAGE:
                raise UpstreamError(502, "invalid_upstream_response") from None
            raise UpstreamError(503 if exc.code == Refusal.KEY_UNAVAILABLE else 403, exc.code.value) from None
        except TimeoutError:
            observer = self._observe_unreachable
            raise UpstreamError(504, "upstream_timeout") from None
        except (aiohttp.ClientConnectionError, OSError):
            observer = self._observe_unreachable
            raise UpstreamError(503, "upstream_unavailable") from None
        except Exception:
            raise UpstreamError(502, "invalid_upstream_response") from None
        finally:
            if observer is not None:
                with suppress(Exception):
                    observer(grant, request_id, status, usage)
