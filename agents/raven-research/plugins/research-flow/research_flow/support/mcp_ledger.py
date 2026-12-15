"""Turn MCP tool results into ledger rows so the citation trail sees what MCP surfaced.

``build_trail`` only knows ``web_search``/``web_fetch`` rows; a URL returned by
consensus, lacuna, markitdown or firecrawl-mcp would be flagged as appearing nowhere.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from raven.security.redact import REPLACEMENT, redact
from raven.security.trust import unwrap_untrusted

# Mirrors process_appendix's verified extractor, keeping IPv6 literals whole.
_URL_RE = re.compile(
    r"https?://(?:\[[^\]\s]+\]|[^\s<>\"'`)\]\u3000-\u303f\uff00-\uffef\u2014\u2026\u00b7])+",
    re.IGNORECASE,
)
_TRAIL = ".,;:!?`*"
_READER_QUALIFIERS = (
    "actor",
    "actors",
    "article",
    "articles",
    "board",
    "build",
    "chunk",
    "chunks",
    "content",
    "contents",
    "conversation",
    "conversations",
    "current",
    "data",
    "deploy",
    "deployment",
    "design",
    "detail",
    "details",
    "doc",
    "docs",
    "document",
    "documents",
    "documentation",
    "file",
    "files",
    "figma",
    "full",
    "html",
    "id",
    "ids",
    "image",
    "images",
    "info",
    "item",
    "items",
    "issue",
    "issues",
    "library",
    "log",
    "logs",
    "order",
    "page",
    "pages",
    "paper",
    "papers",
    "pdf",
    "schema",
    "service",
    "structure",
    "text",
    "time",
    "url",
    "urls",
    "wiki",
)
_SEARCH_QUALIFIERS = (
    "actor",
    "actors",
    "archive",
    "arxiv",
    "article",
    "articles",
    "book",
    "books",
    "chunk",
    "chunks",
    "cloudflare",
    "code",
    "contact",
    "contacts",
    "conversation",
    "conversations",
    "crossref",
    "dataset",
    "datasets",
    "doc",
    "docs",
    "document",
    "documents",
    "documentation",
    "entry",
    "entries",
    "exa",
    "fetch",
    "image",
    "images",
    "issue",
    "issues",
    "item",
    "items",
    "link",
    "links",
    "news",
    "openalex",
    "page",
    "pages",
    "paper",
    "papers",
    "project",
    "projects",
    "pubmed",
    "record",
    "records",
    "reference",
    "references",
    "repo",
    "repos",
    "repositories",
    "repository",
    "result",
    "results",
    "sample",
    "samples",
    "scholar",
    "search",
    "searches",
    "site",
    "sites",
    "source",
    "sources",
    "task",
    "tasks",
    "url",
    "urls",
    "vercel",
    "web",
)
# Action tokens are dash-normalized and matched as an action phrase at the end
# of the tool's action part, so the server alias's tokens do not decide the tool
# and catalog names such as ``tavily-search`` and ``web_search_exa`` match.
_READERS = re.compile(
    r"(?:^|_)(?:scrap(?:e|es|ed|ing)|fetch(?:es|ed|ing)?|read(?:s|ing)?|get(?:s)?"
    r"|markdown|markitdown|scrapling|crawl(?:s|ed|ing)?|download(?:s|ed|ing)?|extract(?:s|ed|ing)?)"
    r"(?:_(?:" + "|".join(_READER_QUALIFIERS) + r"))*(?:_[0-9a-f]{12})?$",
    re.IGNORECASE,
)
_SEARCH_ACTION = re.compile(
    r"(?:^|_)(?:search(?:es|ed|ing)?|find(?:s|ing)?|query(?:ing)?|discover(?:s|ed|ing)?)"
    r"(?:_(?:" + "|".join(_SEARCH_QUALIFIERS) + r"))*(?:_[0-9a-f]{12})?$",
    re.IGNORECASE,
)
_HASH_SUFFIX_RE = re.compile(r"_[0-9a-f]{12}$")
_KNOWN_TOOL_OPERATIONS = {
    "crawl": "fetch",
    "download": "fetch",
    "extract": "fetch",
    "fetch": "fetch",
    "get": "fetch",
    "kagi_search_fetch": "search",
    "markdown": "fetch",
    "read": "fetch",
    "scrape": "fetch",
    "search": "search",
    "web_search_exa": "search",
}
# A real failure, not a page that merely starts with the word "Error".
_ERROR_PREFIX = re.compile(r"^(Error:|Tool\b.*\bexecution failed:|\(MCP tool call (?:timed out|was cancelled|failed:))")
_QUERY_KEYS = ("query", "q", "search", "keywords", "prompt")
# ``code`` and ``code_verifier`` are dropped for every URL, including non-OAuth
# ``?code=`` values that can name a page; the possible fold is accepted so an
# authorization code never reaches the ledger.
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
        "code",
        "code_verifier",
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
_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:token|secret|password|passwd|api[_-]?key|auth|signature)(?:$|[^a-z0-9])"
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_IDENTIFIER_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_ROUTE_LABEL_RE = re.compile(r"[A-Za-z0-9_-]+")
_SENSITIVE_KEY_QUALIFIERS = frozenset({"api", "access", "private"})
_BEARER_VALUE_RE = re.compile(r"\bbearer\s+\S+", re.IGNORECASE)
_SENSITIVE_ROUTE_LABELS = frozenset(
    {
        "access_key",
        "access_token",
        "api_key",
        "apikey",
        "bearer",
        "client_secret",
        "credential",
        "credentials",
        "passwd",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "session_token",
        "sig",
        "signature",
        "token",
    }
)
_SENSITIVE_ROUTE_LABEL_WORDS = frozenset(
    {
        "apikey",
        "bearer",
        "credential",
        "credentials",
        "passwd",
        "password",
        "secret",
        "signature",
        "token",
    }
)
# Compound labels such as ``reset-password`` and ``verify-token`` cannot be
# told apart from ordinary action routes (``#/reset-password/confirm``); the
# next segment is redacted in both and process_appendix._norm folds distinct
# action routes. Accepted in the fail-open direction, like ``code`` above.
# Inline route keys reuse the query-key rule, so a generic ``key=value`` path
# parameter is redacted too.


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


def _message_timestamp(msg: dict[str, Any]) -> float:
    stamp = msg.get("timestamp")
    if isinstance(stamp, bool):
        return time.time()
    if isinstance(stamp, (int, float)):
        return float(stamp)
    if isinstance(stamp, str) and stamp:
        try:
            return datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            pass
    return time.time()


def _is_error(msg: dict[str, Any], text: str) -> bool:
    if msg.get("_tool_ok") is False or msg.get("ok") is False or msg.get("is_error") is True:
        return True
    if msg.get("_tool_ok") is True or msg.get("ok") is True or msg.get("is_error") is False:
        return False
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


def _camel_separated(value: str) -> str:
    separated = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", value)
    return _CAMEL_ACRONYM_RE.sub(r"\1_\2", separated)


def _has_sensitive_key_pair(words: list[str]) -> bool:
    return any(left in _SENSITIVE_KEY_QUALIFIERS and right == "key" for left, right in zip(words, words[1:]))


def _is_sensitive_query_key(key: str) -> bool:
    decoded = unquote(key).strip()
    norm = decoded.lower()
    words = [word for word in _IDENTIFIER_SPLIT_RE.split(_camel_separated(decoded).lower()) if word]
    joined = "_".join(words)
    forms = (norm, joined) if joined != norm else (norm,)
    return (
        any(form in _SENSITIVE_QUERY_KEYS or form in _SIGNED_QUERY_KEYS for form in forms)
        or norm.startswith(_SIGNED_URL_PREFIXES)
        or any(_SENSITIVE_KEY_RE.search(form) for form in forms if form)
        or _has_sensitive_key_pair(words)
    )


def _is_sensitive_param(key: str, value: str) -> bool:
    if _is_sensitive_query_key(key):
        return True
    decoded = unquote(value)
    if decoded.startswith(("http://", "https://", "//")) or "://" in decoded:
        return False
    return bool(_BEARER_VALUE_RE.search(decoded)) or redact(decoded) != decoded


def _sanitize_query_param(value: str) -> tuple[str, bool] | None:
    decoded = unquote(value)
    lower = decoded.lower()
    if lower.startswith(("http://", "https://")):
        sanitized = _sanitize_url(decoded)
        if not sanitized:
            return None
        if sanitized == decoded:
            return value, False
        return quote(sanitized, safe="", errors="replace"), True
    if decoded.startswith("//"):
        sanitized = _sanitize_url(f"https:{decoded}")
        if not sanitized:
            return None
        sanitized = sanitized.removeprefix("https:")
        if sanitized == decoded:
            return value, False
        return quote(sanitized, safe="", errors="replace"), True
    if "://" in decoded:
        return None
    authority = decoded.split("/", 1)[0]
    if "@" in authority and ":" in authority.split("@", 1)[0]:
        return None
    return value, False


def _redact_component(part: str) -> str:
    """Redact a query or fragment component, keeping its raw spelling when clean."""
    decoded = unquote(part)
    redacted = redact(_BEARER_VALUE_RE.sub(f"Bearer {REPLACEMENT}", decoded))
    if redacted == decoded:
        return part
    return quote(redacted, safe="/:@!$'()*+,;-._~[]", errors="replace")


_ROUTE_SAFE = ":=@!$'()*+,;-._~[]"


def _is_sensitive_route_label(segment: str) -> bool:
    """Whether a route segment names a credential, not just a path word like ``auth``."""
    decoded = unquote(segment).strip()
    if decoded.endswith(("=", ":")):
        decoded = decoded[:-1].strip()
    if not _ROUTE_LABEL_RE.fullmatch(decoded):
        return False
    words = [word for word in _camel_separated(decoded).lower().replace("-", "_").split("_") if word]
    normalized = decoded.lower().replace("-", "_")
    joined = "_".join(words)
    if normalized in _SENSITIVE_ROUTE_LABELS or joined in _SENSITIVE_ROUTE_LABELS:
        return True
    if any(word in _SENSITIVE_ROUTE_LABEL_WORDS for word in words):
        return True
    return _has_sensitive_key_pair(words)


def _ends_with_sensitive_route_label(segment: str) -> bool:
    parts = [part for part in unquote(segment).split("/") if part]
    return bool(parts) and _is_sensitive_route_label(parts[-1])


def _redact_route_subparts(piece: str) -> str | None:
    if "/" not in piece:
        return None
    parts = piece.split("/")
    kept: list[str] = []
    for index, part in enumerate(parts):
        key, sep, value = part.partition("=")
        if not sep:
            key, sep, value = part.partition(":")
        if sep and value and value != REPLACEMENT and _is_sensitive_query_key(key):
            kept.append(f"{key}{sep}{REPLACEMENT}")
            return "/".join(kept)
        kept.append(part)
        if _is_sensitive_route_label(part) and any(after for after in parts[index + 1 :]):
            kept.append(REPLACEMENT)
            return "/".join(kept)
    return None


def _redact_route_piece(raw: str) -> tuple[str, bool]:
    decoded = unquote(raw)
    redacted = redact(_BEARER_VALUE_RE.sub(f"Bearer {REPLACEMENT}", decoded))
    key, sep, value = redacted.partition("=")
    if not sep:
        key, sep, value = redacted.partition(":")
    if sep and value and value != REPLACEMENT and _is_sensitive_query_key(key):
        redacted = f"{key}{sep}{REPLACEMENT}"
    subparts = _redact_route_subparts(redacted)
    if subparts is not None:
        redacted = subparts
    if redacted == decoded:
        return raw, False
    return quote(redacted, safe=_ROUTE_SAFE, errors="replace"), True


def _route_secret_segments(route: str) -> str:
    kept: list[str] = []
    redact_next = False
    for raw_segment in route.split("/"):
        if redact_next:
            decoded = unquote(raw_segment)
            if not decoded:
                kept.append(raw_segment)
                continue
            redact_next = False
            kept.append(raw_segment if decoded == REPLACEMENT else REPLACEMENT)
            continue
        rendered_parts: list[str] = []
        changed = False
        for raw_part in raw_segment.split("&"):
            rendered, part_changed = _redact_route_piece(raw_part)
            rendered_parts.append(rendered)
            changed = changed or part_changed
        kept.append("&".join(rendered_parts))
        if not changed and _ends_with_sensitive_route_label(raw_segment):
            redact_next = True
    return "/".join(kept)


def _redact_route(route: str) -> str:
    """Redact credentials carried in a fragment route, keeping the raw spelling when clean."""
    return _route_secret_segments(route)


def _looks_like_route(text: str) -> bool:
    decoded = unquote(text)
    if decoded.startswith("/"):
        return True
    if "=" not in decoded:
        return "/" in decoded
    return "/" in decoded.split("=", 1)[0] and "://" not in decoded


def _sanitize_query_string(query: str) -> str:
    if not query:
        return ""
    kept: list[str] = []
    for part in query.split("&"):
        if not part:
            continue
        raw_key, sep, raw_value = part.partition("=")
        if _is_sensitive_param(raw_key, raw_value if sep else ""):
            continue
        if not sep:
            kept.append(_redact_component(part))
            continue
        sanitized = _sanitize_query_param(raw_value)
        if sanitized is None:
            continue
        new_key = _redact_component(raw_key)
        new_value, changed = sanitized
        if changed:
            kept.append(f"{new_key}={new_value}")
        elif new_key != raw_key:
            kept.append(f"{new_key}={raw_value}")
        else:
            kept.append(part)
    return "&".join(kept)


def _sanitize_fragment(fragment: str) -> str:
    if not fragment:
        return ""
    route, mark, query = fragment.partition("?")
    if mark and (_looks_like_route(route) or "=" not in route):
        cleaned_route = _redact_route(route)
        cleaned_query = _sanitize_query_string(query)
        return f"{cleaned_route}?{cleaned_query}" if cleaned_query else cleaned_route
    if not mark and _looks_like_route(fragment):
        return _redact_route(fragment)
    return _sanitize_query_string(fragment)


def _redact_path(path: str) -> str:
    """Redact URL path secrets without re-encoding a path that carries none."""
    redacted = redact(path)
    if redacted != path:
        decoded = unquote(redacted)
        redacted_decoded = redact(decoded)
        if redacted_decoded != decoded:
            return quote(redacted_decoded, safe="/:@!$'()*+,;-._~[]", errors="replace")
        return redacted
    decoded = unquote(path)
    redacted_decoded = redact(decoded)
    if redacted_decoded == decoded:
        return path
    return quote(redacted_decoded, safe="/:@!$'()*+,;-._~[]", errors="replace")


def _sanitize_url(raw: str) -> str:
    raw = raw.encode("utf-8", "replace").decode("utf-8")
    while raw.endswith("]") and raw.count("]") > raw.count("["):
        raw = raw[:-1]
    try:
        parts = urlsplit(raw)
        port = parts.port
    except (ValueError, UnicodeError):
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    path = _redact_path(parts.path)
    query = _sanitize_query_string(parts.query)
    fragment = _sanitize_fragment(parts.fragment)
    return urlunsplit((parts.scheme, netloc, path, query, fragment))


def _sanitize_query(text: str) -> str:
    text = text.encode("utf-8", "replace").decode("utf-8")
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


def _tool_operation(name: str) -> str:
    lower = name.lower()
    if not lower.startswith("mcp_"):
        return ""
    rest = _HASH_SUFFIX_RE.sub("", lower[4:].replace("-", "_"))
    parts = rest.split("_")
    for start in range(1, len(parts)):
        operation = _KNOWN_TOOL_OPERATIONS.get("_".join(parts[start:]))
        if operation is not None:
            return operation
    action = "_".join(parts[1:]) if len(parts) > 1 else rest
    if _SEARCH_ACTION.search(action):
        return "search"
    if _READERS.search(action):
        return "fetch"
    return "other"


def _is_reader_tool(name: str) -> bool:
    return _tool_operation(name) == "fetch"


def _is_search_tool(name: str) -> bool:
    return _tool_operation(name) == "search"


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
        called_at = _message_timestamp(m)
        call_args = args_by_id.get(cid, {})
        target = call_args.get("url")
        urls = _urls(content)
        sanitized_target = _sanitize_url(target) if isinstance(target, str) else ""
        if _is_search_tool(name):
            rows.append(
                {
                    "ts": called_at,
                    "op": "search",
                    "source": "mcp",
                    "query": _query_text(call_args),
                    "urls": urls,
                    **({"zero_hit": True} if not urls else {}),
                }
            )
        elif sanitized_target and _is_reader_tool(name):
            row: dict[str, Any] = {
                "ts": called_at,
                "op": "fetch",
                "url": sanitized_target,
                "ok": True,
                "chars": len(content),
                "source": "mcp",
            }
            if urls:
                row["urls"] = urls
            rows.append(row)
        elif urls:
            rows.append({"ts": called_at, "op": "other", "source": "mcp", "urls": urls})
    return rows
