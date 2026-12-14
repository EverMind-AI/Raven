"""Turn MCP tool results into ledger rows so the citation trail sees what MCP surfaced.

``build_trail`` only knows ``web_search``/``web_fetch`` rows; a URL returned by
consensus, lacuna, markitdown or firecrawl-mcp would be flagged as appearing nowhere.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from raven.security.redact import REPLACEMENT, redact
from raven.security.trust import unwrap_untrusted

# Mirrors process_appendix's verified extractor, keeping IPv6 literals whole.
_URL_RE = re.compile(
    r"https?://(?:\[[^\]\s]+\]|[^\s<>\"'`)\]\u3000-\u303f\uff00-\uffef\u2014\u2026\u00b7])+",
    re.IGNORECASE,
)
_TRAIL = ".,;:!?`*"
# Reader actions are matched on the tool's own action tokens, case-insensitively:
# the server name is operator-chosen (aliases, case, underscores) and cannot identify the tool.
_READERS = re.compile(
    r"(?:^|_)(?:scrape|fetch|read|get|markdown|markitdown|scrapling|crawl|download|extract)(?:$|_)",
    re.IGNORECASE,
)
_SEARCH_ACTION = re.compile(
    r"(?:^|_)(?:search|find|query|discover)"
    r"(?:_(?:papers?|results?|items?|docs?|documents?|web|pages?|sites?|articles?|sources?"
    r"|references?|urls?|links?|entries?|records?|datasets?|code|repos?|repositories|news"
    r"|images?|books?|arxiv|pubmed|scholar|crossref|openalex))*"
    r"(?:_[0-9a-f]{12})?$",
    re.IGNORECASE,
)
# A real failure, not a page that merely starts with the word "Error".
_ERROR_PREFIX = re.compile(r"^(Error:|Tool\b.*\bexecution failed:|\(MCP tool call (?:timed out|was cancelled|failed:))")
_QUERY_KEYS = ("query", "q", "search", "keywords", "prompt")
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "access_key",
        "access_token",
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "bearer",
        "client_secret",
        "credential",
        "credentials",
        "key",
        "pass",
        "passwd",
        "password",
        "private_key",
        "refresh_token",
        "sas",
        "secret",
        "session_token",
        "sig",
        "signature",
        "token",
    }
)
_SIGNED_QUERY_KEYS = frozenset(
    {
        "x-amz-credential",
        "x-amz-security-token",
        "x-amz-signature",
        "x-goog-credential",
        "x-goog-signature",
        "signature",
        "sig",
        "sas",
    }
)
_SIGNED_URL_PREFIXES = ("x-amz-", "x-goog-", "x-oss-", "x-cos-", "x-obs-")
_SENSITIVE_KEY_TOKENS = ("token", "secret", "password", "passwd", "apikey", "api_key", "api-key", "auth", "signature")
_BEARER_VALUE_RE = re.compile(r"\bbearer\s+\S+", re.IGNORECASE)


def _text(content: Any) -> str | None:
    """Unfenced text of a string or a list of content blocks; ``None`` when there is none."""
    if isinstance(content, str):
        return unwrap_untrusted(content)
    if isinstance(content, list):
        return "\n".join(
            unwrap_untrusted(b if isinstance(b, str) else b["text"])
            for b in content
            if isinstance(b, str) or (isinstance(b, dict) and isinstance(b.get("text"), str))
        )
    return None


def _is_error(msg: dict[str, Any], text: str) -> bool:
    if msg.get("_tool_ok") is False or msg.get("ok") is False or msg.get("is_error") is True:
        return True
    head = text.lstrip()
    if _ERROR_PREFIX.match(head.split("\n", 1)[0]):
        return True
    if head.startswith("{"):
        try:
            obj = json.loads(head)
        except ValueError:
            return False
        return isinstance(obj, dict) and bool(obj.get("error") or obj.get("isError"))
    return False


def _is_sensitive_param(key: str, value: str) -> bool:
    norm = unquote(key).strip().lower()
    if norm in _SENSITIVE_QUERY_KEYS or norm.startswith(_SIGNED_URL_PREFIXES):
        return True
    if any(token in norm for token in _SENSITIVE_KEY_TOKENS):
        return True
    decoded = unquote(value)
    return bool(_BEARER_VALUE_RE.search(decoded)) or redact(decoded) != decoded


def _sanitize_query_param(value: str) -> str | None:
    decoded = unquote(value)
    lower = decoded.lower()
    if lower.startswith(("http://", "https://")):
        return _sanitize_url(decoded) or None
    if decoded.startswith("//"):
        sanitized = _sanitize_url(f"https:{decoded}")
        return sanitized.removeprefix("https:") if sanitized else None
    if "://" in decoded:
        return None
    authority = decoded.split("/", 1)[0]
    if "@" in authority and ":" in authority.split("@", 1)[0]:
        return None
    return value


def _sanitize_url(raw: str) -> str:
    while raw.endswith("]") and raw.count("]") > raw.count("["):
        raw = raw[:-1]
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    query = ""
    if parts.query:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        signed = any(
            unquote(k).strip().lower() in _SIGNED_QUERY_KEYS
            or unquote(k).strip().lower().startswith(_SIGNED_URL_PREFIXES)
            for k, _ in pairs
        )
        if not signed:
            kept: list[tuple[str, str]] = []
            for k, v in pairs:
                if _is_sensitive_param(k, v):
                    continue
                sanitized_value = _sanitize_query_param(v)
                if sanitized_value is None:
                    continue
                kept.append((k, sanitized_value))
            query = urlencode(kept, doseq=True)
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def _sanitize_query(text: str) -> str:
    cleaned = _URL_RE.sub(lambda m: _sanitize_url(m.group(0).rstrip(_TRAIL)), text)
    cleaned = _BEARER_VALUE_RE.sub(f"Bearer {REPLACEMENT}", cleaned)
    return redact(cleaned)


def _urls(text: str) -> list[str]:
    out: list[str] = []
    for u in _URL_RE.findall(text):
        u = _sanitize_url(u.rstrip(_TRAIL))
        if u and u not in out:
            out.append(u)
    return out


def _parse_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _args(msgs: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for m in msgs:
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            args = _parse_obj(fn.get("arguments"))
            if fn.get("name") == "tool_call":
                args = _parse_obj(args.get("arguments"))
            by_id[str(call.get("id"))] = args
    return by_id


def _query_text(args: dict[str, Any]) -> str:
    for key in _QUERY_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return _sanitize_query(val.strip())
    return ""


def _is_reader_tool(name: str) -> bool:
    lower = name.lower()
    return lower.startswith("mcp_") and bool(_READERS.search(lower[4:]))


def _is_search_tool(name: str) -> bool:
    lower = name.lower()
    if not lower.startswith("mcp_"):
        return False
    rest = lower[4:]
    return not _READERS.search(rest) and bool(_SEARCH_ACTION.search(rest))


def harvest_mcp_rows(messages: Iterable[dict[str, Any]], done: set[str]) -> list[dict[str, Any]]:
    """Ledger rows for successful ``mcp_*`` results not yet in ``done`` (tool_call ids, mutated).

    Failed results are marked done too, so they are not re-scanned every iteration.
    """
    msgs = list(messages)
    args_by_id = _args(msgs)
    rows: list[dict[str, Any]] = []
    for m in msgs:
        name = str(m.get("name") or "")
        cid = str(m.get("tool_call_id") or "")
        if m.get("role") != "tool" or not name.startswith("mcp_"):
            continue
        content = _text(m.get("content"))
        if content is None:
            continue
        key = cid or f"{name}:{content}"
        if key in done:
            continue
        done.add(key)
        if _is_error(m, content):
            continue
        call_args = args_by_id.get(cid, {})
        target = call_args.get("url")
        urls = _urls(content)
        sanitized_target = _sanitize_url(target) if isinstance(target, str) else ""
        if sanitized_target and _is_reader_tool(name):
            row: dict[str, Any] = {
                "op": "fetch",
                "url": sanitized_target,
                "ok": True,
                "chars": len(content),
                "source": "mcp",
            }
            if urls:
                row["urls"] = urls
            rows.append(row)
        elif _is_search_tool(name):
            rows.append(
                {
                    "op": "search",
                    "source": "mcp",
                    "query": _query_text(call_args),
                    "urls": urls,
                    **({"zero_hit": True} if not urls else {}),
                }
            )
        elif urls:
            rows.append({"op": "other", "source": "mcp", "urls": urls})
    return rows
