"""Mask private ACP values before journal writes on the Host or the execution Node."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import fields, is_dataclass, replace
from typing import Any

STREAM_METHODS = ("session/prompt", "session/load", "session/resume")


def content_texts(content: Any) -> list[str]:
    """Every text string in an ACP content value, whatever shape it arrived in.

    A tool call's content nests one level deeper than a message's --
    ``{"type": "content", "content": <block>}`` -- so a dict carrying no text of
    its own is followed into whatever it wraps.
    """
    if isinstance(content, str):
        return [content]
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return [text]
        return content_texts(content.get("content"))
    if isinstance(content, list):
        return [t for item in content for t in content_texts(item)]
    return []


def _map_text(content: Any, transform: Callable[[str], str]) -> Any:
    """Transform the same leaves, in the same order, that content_texts reads."""
    if isinstance(content, list):
        return [_map_text(item, transform) for item in content]
    if isinstance(content, dict):
        key = "text" if isinstance(content.get("text"), str) else "content"
        if key in content:
            content[key] = _map_text(content[key], transform)
        return content
    return transform(content) if isinstance(content, str) else content


def _mask_blocks(content: Any, secret: str) -> Any:
    """Keep text in its original block, placing a replacement where the secret starts."""
    parts = content_texts(content)
    if len(parts) < 2:
        return content
    joined = "".join(parts)
    match = joined.find(secret)
    if match < 0:
        return content
    cursor = end = 0

    def mask(part: str) -> str:
        nonlocal match, cursor, end
        end += len(part)
        visible = []
        while 0 <= match < end:
            visible.extend((joined[cursor:match], "<redacted>"))
            cursor = match + len(secret)
            match = joined.find(secret, cursor)
        visible.append(joined[cursor:end])
        cursor = max(cursor, end)
        return "".join(visible)

    return _map_text(content, mask)


class ConnectorRedactor:
    """Remove exact private provider values from diagnostics before clipping or persistence."""

    def __init__(self, env: dict[str, str] | None = None, *, token: str = ""):
        values = {
            value
            for key, value in (env or {}).items()
            if value and (key == "RAVEN_CONNECTOR_API_KEY" or key.startswith("RAVEN_CONNECTOR_HEADER_"))
        }
        if token:
            values.add(token)
        self._values = sorted(values, key=len, reverse=True)
        self._tails: dict[int | str, dict[str, str]] = {}

    def __bool__(self) -> bool:
        return bool(self._values)

    def text(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, "<redacted>")
        return text

    def payload(self, value: Any) -> Any:
        if not self._values:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.payload(key): self.payload(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.payload(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.payload(item) for item in value)
        if is_dataclass(value) and not isinstance(value, type):
            return replace(value, **{f.name: self.payload(getattr(value, f.name)) for f in fields(value)})
        return value

    def before_update(self, prompt: int | str, update: dict[str, Any]) -> dict[str, str]:
        """Finish a speaker's pending text before a steer or reply can start a new message."""
        tails = self._tails.get(prompt)
        if not tails:
            return {}
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            if "user_message_chunk" in tails:
                return self.finish(prompt)
        elif kind == "user_message_chunk":
            previous = tails.get(kind)
            if previous is None or not self._continues(previous, update.get("content")):
                return self.finish(prompt)
        elif kind in ("tool_call", "plan") or (
            kind == "tool_call_update" and update.get("status") not in ("pending", "in_progress")
        ):
            return self.finish(prompt)
        return {}

    def _continues(self, previous: str, content: Any) -> bool:
        current = "".join(content_texts(content))
        for secret in self._values:
            start = previous.find(secret[0], max(0, len(previous) - len(secret) + 1))
            while start >= 0:
                candidate = previous[start:] + current[: len(secret)]
                if candidate.startswith(secret) or secret.startswith(candidate):
                    return True
                start = previous.find(secret[0], start + 1)
        return False

    def update(self, update: dict[str, Any], prompt: int | str | None) -> None:
        """Sanitize the display fields only. The router still needs the original protocol IDs."""
        kind = update.get("sessionUpdate")
        if prompt is not None and kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
            tails = self._tails.setdefault(prompt, {})
            content = _map_text(update.get("content"), lambda text: self._content(text, kind, tails))
            if kind == "user_message_chunk" and kind in tails:
                # Echo detection compares the entire user frame with the original prompt.
                tails[kind] = "".join(content_texts(content)) + tails[kind]
                content = {"type": "text", "text": ""}
            update["content"] = content
            if not tails:
                self._tails.pop(prompt, None)
        elif kind in ("tool_call", "tool_call_update") and "content" in update:
            for secret in self._values:
                update["content"] = _mask_blocks(update["content"], secret)
        for field in ("content", "title", "entries", "rawInput", "rawOutput", "locations"):
            if field in update:
                update[field] = self.payload(update[field])

    def _content(self, content: str, kind: str, tails: dict[str, str]) -> str:
        text = self.text(tails.pop(kind, "") + content)
        # A credential may straddle notifications. Hold only a possible prefix until the next delta.
        end = len(text)
        for secret in self._values:
            start = text.find(secret[0], max(0, len(text) - len(secret) + 1), end)
            while start >= 0:
                if secret.startswith(text[start:]):
                    end = start
                    break
                start = text.find(secret[0], start + 1, end)
        if end < len(text):
            tails[kind] = text[end:]
        return text[:end]

    def finish(self, stream: int | str) -> dict[str, str]:
        """Return safe trailing fragments before a response closes its collector."""
        return self._tails.pop(stream, {})

    def drain(self) -> dict[int | str, dict[str, str]]:
        tails, self._tails = self._tails, {}
        return tails


class GatewayFrames:
    """Filter an OpenCode stream before local delivery or remote replay numbering."""

    def __init__(self, token: str, *, single_session: bool = False):
        self._token = token.encode()
        self._redactor = ConnectorRedactor(token=token)
        self._single_session = single_session
        self._requests: dict[int, str] = {}
        self._ready: deque[bytes] = deque()

    def sent(self, data: bytes) -> None:
        # Local processes can serve simultaneous prompts. Only their own answers end a stream.
        frame = json.loads(data)
        if frame.get("method") in STREAM_METHODS and isinstance(frame.get("id"), int):
            session = (frame.get("params") or {}).get("sessionId")
            if isinstance(session, str):
                self._requests[frame["id"]] = session

    def _queue(self, session: str, tails: dict[str, str]) -> None:
        for kind, tail in tails.items():
            update = {"sessionUpdate": kind, "content": {"type": "text", "text": tail}}
            params = {"sessionId": session, "update": update}
            frame = {"jsonrpc": "2.0", "method": "session/update", "params": params}
            self._ready.append(json.dumps(frame, separators=(",", ":")).encode() + b"\n")

    def _finish_all(self) -> None:
        for session, tails in self._redactor.drain().items():
            if isinstance(session, str):
                self._queue(session, tails)

    def _filter(self, raw: bytes) -> bytes:
        if not raw:
            self._finish_all()
            return raw
        raw = raw.replace(self._token, b"<redacted>")
        try:
            frame = json.loads(raw)
        except (ValueError, RecursionError):
            return raw
        if not isinstance(frame, dict):
            return raw
        if "method" not in frame and "id" in frame:
            if self._single_session:
                self._finish_all()
            elif isinstance(frame["id"], int):
                session = self._requests.pop(frame["id"], None)
                if session is not None:
                    self._queue(session, self._redactor.finish(session))
        if frame.get("method") != "session/update" or "id" in frame:
            return raw
        params = frame.get("params")
        if not isinstance(params, dict):
            return raw
        session, update = params.get("sessionId"), params.get("update")
        if not isinstance(session, str) or not isinstance(update, dict):
            return raw
        self._queue(session, self._redactor.before_update(session, update))
        self._redactor.update(update, session)
        return json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode(errors="backslashreplace") + b"\n"

    async def readline(self, read: Callable[[], Awaitable[bytes]]) -> bytes:
        if not self._ready:
            line = self._filter(await read())
            self._ready.append(line)
        return self._ready.popleft()
