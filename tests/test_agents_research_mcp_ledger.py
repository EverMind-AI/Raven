"""MCP tool results feed the research ledger, so cited MCP-surfaced URLs are not 'fabricated'."""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "agents" / "raven-research" / "plugins" / "research-flow"))

from research_flow.support.mcp_ledger import harvest_mcp_rows  # noqa: E402
from research_flow.support.process_appendix import build_trail  # noqa: E402


def _call(cid, name, args):
    return {"role": "assistant", "tool_calls": [{"id": cid, "function": {"name": name, "arguments": args}}]}


def _res(cid, name, content, **extra):
    return {"role": "tool", "tool_call_id": cid, "name": name, "content": content, **extra}


def _without_ts(rows):
    return [{key: value for key, value in row.items() if key != "ts"} for row in rows]


def test_mcp_result_urls_become_search_rows():
    msgs = [
        _call("1", "mcp_consensus_search", '{"query":"x"}'),
        _res("1", "mcp_consensus_search", "see https://paper.example/a and https://paper.example/b."),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert _without_ts(rows) == [
        {
            "op": "search",
            "source": "mcp",
            "query": "x",
            "urls": ["https://paper.example/a", "https://paper.example/b"],
        }
    ]
    assert all(isinstance(row["ts"], float) for row in rows)


@pytest.mark.parametrize("scheme", ["HTTPS", "Http"])
def test_mcp_query_urls_redact_credentials_signed_queries_and_fragments(scheme):
    query = f"Paper {scheme}://user:pass@example.com/paper?id=42&sig=secret#frag"
    msgs = [
        _call("1", "mcp_consensus_search", {"query": query}),
        _res("1", "mcp_consensus_search", "No results"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert _without_ts(rows) == [
        {
            "op": "search",
            "source": "mcp",
            "query": f"Paper {scheme.lower()}://example.com/paper?id=42#frag",
            "urls": [],
            "zero_hit": True,
        }
    ]


def test_mcp_result_urls_preserve_ipv6_hosts_and_trim_unbalanced_brackets():
    msgs = [
        _call("1", "mcp_consensus_search", {"query": "IPv6 papers"}),
        _res(
            "1",
            "mcp_consensus_search",
            "http://[::1]:8080/paper [link](https://[2001:db8::1]:8443/a?b=1) "
            "[http://[::1]:8080/paper] [https://example.com/paper]",
        ),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert _without_ts(rows) == [
        {
            "op": "search",
            "source": "mcp",
            "query": "IPv6 papers",
            "urls": ["http://[::1]:8080/paper", "https://[2001:db8::1]:8443/a?b=1", "https://example.com/paper"],
        }
    ]


def test_mcp_search_without_query_arg_does_not_count_tool_name_as_query():
    msgs = [
        _call("1", "mcp_consensus_search", "{}"),
        _res("1", "mcp_consensus_search", "see https://paper.example/a"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert _without_ts(rows) == [{"op": "search", "source": "mcp", "query": "", "urls": ["https://paper.example/a"]}]
    trail = build_trail(rows, "[a](https://paper.example/a)")
    assert trail.distinct_queries == []
    assert trail.cited_never_surfaced == []


def test_page_reading_mcp_tool_records_fetch_without_bogus_search():
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://p.example/x"}'),
        _res(
            "1",
            "mcp_firecrawl_firecrawl_scrape",
            "# page body\nSee also https://p.example/outbound and https://other.example/ref",
        ),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert len(rows) == 1
    assert rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/x"
    assert rows[0]["ok"] is True
    assert rows[0]["source"] == "mcp"
    assert rows[0]["urls"] == ["https://p.example/outbound", "https://other.example/ref"]

    trail = build_trail(rows, "[x](https://p.example/x) [ref](https://other.example/ref)")
    assert trail.searches == 0
    assert trail.distinct_queries == []
    assert len(trail.pages) == 1
    assert trail.cited_not_opened == ["https://other.example/ref"]
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    "name",
    [
        "mcp_Firecrawl_firecrawl_scrape",
        "mcp_web_reader_firecrawl_scrape",
        "mcp_Firecrawl_FIRECRAWL_SCRAPE",
        "mcp_docs_MarkItDown_CONVERT_TO_MARKDOWN",
        "mcp_docs_get_Paper",
    ],
)
def test_page_reader_is_recognized_from_the_tool_action_not_the_server_alias(name):
    target = "https://p.example/alias"
    body = "# page body without the target URL"
    msgs = [_call("1", name, {"url": target}), _res("1", name, body)]

    rows = harvest_mcp_rows(msgs, set())

    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": target,
            "ok": True,
            "chars": len(body),
            "source": "mcp",
        }
    ]
    trail = build_trail(rows, f"[x]({target})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("server", "name"),
    [
        ("web_search", "mcp_web_search_fetch"),
        ("web-search", "mcp_web-search_fetch"),
    ],
)
def test_fetch_tool_behind_search_named_server_alias_is_a_reader(server, name):
    from raven.mcp.naming import tool_name

    assert tool_name(server, "fetch") == name
    target = "https://p.example/page"
    body = "# page body"
    msgs = [_call("1", name, {"url": target}), _res("1", name, body)]

    rows = harvest_mcp_rows(msgs, set())

    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": target,
            "ok": True,
            "chars": len(body),
            "source": "mcp",
        }
    ]
    trail = build_trail(rows, f"[x]({target})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_url_stop_and_trailing_sets_match_the_verified_extractor():
    body = (
        "https://a.example/dash\u2014next https://a.example/ellipsis\u2026next "
        "https://a.example/dot\u00b7next [https://a.example/bracket] "
        "**https://a.example/bold** https://a.example/bang!"
    )
    msgs = [_call("1", "mcp_x_y", "{}"), _res("1", "mcp_x_y", body)]

    rows = harvest_mcp_rows(msgs, set())

    assert rows[0]["urls"] == [
        "https://a.example/dash",
        "https://a.example/ellipsis",
        "https://a.example/dot",
        "https://a.example/bracket",
        "https://a.example/bold",
        "https://a.example/bang",
    ]


def test_nested_url_query_param_credentials_are_stripped():
    nested = "https://user:pass@host.example/next?keep=1&token=secret&sig=abc#section"
    url = f"https://paper.example/redirect?keep=1&next={quote(nested, safe='')}"
    body = f"redirect {url}"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", body),
    ]

    rows = harvest_mcp_rows(msgs, set())

    expected = "https://paper.example/redirect?keep=1&next=https%3A%2F%2Fhost.example%2Fnext%3Fkeep%3D1%23section"
    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": expected,
            "ok": True,
            "chars": len(body),
            "source": "mcp",
            "urls": [expected],
        }
    ]
    serialized = str(rows)
    for secret in ("user", "pass", "token", "secret", "sig=abc"):
        assert secret not in serialized


@pytest.mark.parametrize("encoded", [False, True], ids=["literal", "encoded"])
def test_nested_url_in_fragment_drops_credentials(encoded):
    nested = "https://host.example/x?token=secret"
    value = quote(nested, safe="") if encoded else nested
    url = f"https://example.org/p#next={value}"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    expected = "https://example.org/p#next=" + quote("https://host.example/x", safe="")
    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": expected,
            "ok": True,
            "chars": len(f"body {url}"),
            "source": "mcp",
            "urls": [expected],
        }
    ]
    serialized = str(rows)
    assert "secret" not in serialized
    assert "token" not in serialized


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("https://p.example/sk-1234567890abcdef/file", "sk-1234567890abcdef"),
        ("https://p.example/token=supersecretvalue/file", "supersecretvalue"),
        ("https://p.example/Bearer%20abcdefghijklmnop/file", "abcdefghijklmnop"),
        ("https://p.example/Bearer%20abcdefghijklmnop%2541/file", "abcdefghijklmnop"),
        ("https://p.example/token=aaaaaaaa%20bbbbbbbb/file", "bbbbbbbb"),
        ("https://p.example/secret=abcdefgh%26ijklmnop/x", "ijklmnop"),
    ],
    ids=[
        "sk-token",
        "named-token",
        "encoded-bearer",
        "double-encoded",
        "encoded-space-value",
        "encoded-amp-value",
    ],
)
def test_mcp_url_path_credentials_are_redacted(url, secret):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert "[redacted]" in rows[0]["url"]
    assert rows[0]["urls"] == [rows[0]["url"]]
    assert secret not in str(rows)

    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_url_redaction_helpers_tolerate_lone_surrogates():
    from research_flow.support.mcp_ledger import _redact_component, _redact_path

    surrogate = chr(0xD800)
    assert "abcdefghijklmnop" not in _redact_path(f"/Bearer%20abcdefghijklmnop/{surrogate}")
    assert "abcdefghijklmnop" not in _redact_component(f"Bearer%20abcdefghijklmnop/{surrogate}")


def test_mcp_url_path_credentials_redact_the_same_across_spellings():
    ledger_url = "https://p.example/%74oken=supersecretvalue/file"
    cited_url = "https://p.example/token=supersecretvalue/file"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": ledger_url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {ledger_url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert "[redacted]" in rows[0]["url"]
    assert "supersecretvalue" not in str(rows)
    trail = build_trail(rows, f"[page]({cited_url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_encoded_path_delimiter_matches_its_citation():
    url = "https://p.example/token=abc%20defgh/file"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_url_percent_encoded_path_without_credentials_is_preserved():
    url = "https://p.example/caf%C3%A9/research%20notes"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == url
    assert rows[0]["urls"] == [url]
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://paper.example/lookup?id=42&%74oken=fake-token&hint=Bearer%20fake-bearer",
            "https://paper.example/lookup?id=42",
        ),
        (
            "https://fixture-user:fixture-pass@paper.example/research"
            "?X-Amz-Signature=fake-sig&X-Amz-Credential=fake-cred"
            "&X-Amz-Security-Token=fake-session-token#access_token=fake-frag-token",
            "https://paper.example/research",
        ),
        ("https://p.example/page?token=fake-token-value", "https://p.example/page"),
        ("https://p.example/page#access_token=fake-frag-value", "https://p.example/page"),
    ],
    ids=["encoded-token-query", "signed-url", "token-query", "token-fragment"],
)
def test_mcp_credential_url_citations_match_the_sanitized_row(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert rows[0]["urls"] == [expected]
    assert "fake-" not in str(rows)
    assert "fixture-" not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("https://p.example/x?sk-1234567890abcdef", "sk-1234567890abcdef"),
        ("https://p.example/x?Bearer%20abcdefghijklmnop", "abcdefghijklmnop"),
        ("https://p.example/x?sk-1234567890abcdef=1", "sk-1234567890abcdef"),
        ("https://p.example/x#sk-1234567890abcdef", "sk-1234567890abcdef"),
        ("https://p.example/x#sk-1234567890abcdef=1", "sk-1234567890abcdef"),
    ],
    ids=[
        "query-valueless-sk",
        "query-valueless-bearer",
        "query-key-sk",
        "fragment-valueless-sk",
        "fragment-key-sk",
    ],
)
def test_mcp_query_and_fragment_key_credentials_are_redacted(url, secret):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert "[redacted]" in rows[0]["url"]
    assert rows[0]["urls"] == [rows[0]["url"]]
    assert secret not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_fragment_route_credentials_do_not_fold_different_documents():
    opened = "https://p.example/app#/docs/1?token=fake-token-1"
    other = "https://p.example/app#/docs/2?token=fake-token-2"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/app#/docs/1"
    assert "fake-token-1" not in str(rows)
    good = build_trail(rows, f"[page]({opened})")
    assert good.cited_not_opened == []
    assert good.cited_never_surfaced == []
    clean = build_trail(rows, "[page](https://p.example/app#/docs/1)")
    assert clean.cited_not_opened == []
    bad = build_trail(rows, f"[page]({other})")
    assert bad.cited_not_opened == [other]
    assert bad.cited_never_surfaced == [other]


def test_mcp_query_credentials_preserve_non_credential_params():
    opened = "https://p.example/item?id=1&token=fake-token-1"
    other = "https://p.example/item?id=2&token=fake-token-2"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/item?id=1"
    good = build_trail(rows, "[page](https://p.example/item?id=1)")
    assert good.cited_not_opened == []
    bad = build_trail(rows, f"[page]({other})")
    assert bad.cited_not_opened == [other]


def test_mcp_fragment_routes_with_equals_do_not_fold_different_documents():
    opened = "https://p.example/app#/search/q=alpha?token=fake-token-1"
    other = "https://p.example/app#/search/q=beta?token=fake-token-2"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/app#/search/q=alpha"
    assert "fake-token-1" not in str(rows)
    good = build_trail(rows, f"[page]({opened})")
    assert good.cited_not_opened == []
    assert good.cited_never_surfaced == []
    bad = build_trail(rows, f"[page]({other})")
    assert bad.cited_not_opened == [other]
    assert bad.cited_never_surfaced == [other]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://p.example/app#/token/fake-secret-token", "https://p.example/app#/token/[redacted]"),
        ("https://p.example/app#/token/fake-secret-token?x=1", "https://p.example/app#/token/[redacted]?x=1"),
    ],
    ids=["no-query", "with-query"],
)
def test_mcp_fragment_route_token_segments_are_redacted(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert "fake-secret-token" not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_fragment_auth_routes_preserve_route_and_drop_oauth_code():
    opened = "https://p.example/app#/auth/callback?code=fake-auth-code"
    other = "https://p.example/app#/auth/login?code=fake-auth-code-2"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/app#/auth/callback"
    assert "fake-auth-code" not in str(rows)
    good = build_trail(rows, f"[page]({opened})")
    assert good.cited_not_opened == []
    assert good.cited_never_surfaced == []
    bad = build_trail(rows, f"[page]({other})")
    assert bad.cited_not_opened == [other]
    assert bad.cited_never_surfaced == [other]


def test_mcp_queryless_fragment_routes_do_not_fold_and_oauth_code_is_sensitive():
    opened = "https://p.example/app#/auth/callback"
    other = "https://p.example/app#/auth/login"
    oauth = "https://p.example/app#access_token=fake-token&code=fake-auth-code"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
        _call("2", "mcp_firecrawl_firecrawl_scrape", {"url": oauth}),
        _res("2", "mcp_firecrawl_firecrawl_scrape", f"body {oauth}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert [row["url"] for row in rows] == [opened, "https://p.example/app"]
    assert "fake-auth-code" not in str(rows)
    good = build_trail(rows, f"[page]({opened})")
    assert good.cited_not_opened == []
    good = build_trail(rows, f"[page]({oauth})")
    assert good.cited_not_opened == []
    bad = build_trail(rows, f"[page]({other})")
    assert bad.cited_not_opened == [other]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://p.example/app#/reset-password/fake-reset-token",
            "https://p.example/app#/reset-password/[redacted]",
        ),
        (
            "https://p.example/app#/reset_password/fake-reset-token",
            "https://p.example/app#/reset_password/[redacted]",
        ),
        (
            "https://p.example/app#/api_token/fake-api-token",
            "https://p.example/app#/api_token/[redacted]",
        ),
        (
            "https://p.example/app#/secret-key/fake-secret-key",
            "https://p.example/app#/secret-key/[redacted]",
        ),
        (
            "https://p.example/app#/verify-token/fake-verify-token",
            "https://p.example/app#/verify-token/[redacted]",
        ),
        (
            "https://p.example/app#/auth/callback/code=fake-auth-code",
            "https://p.example/app#/auth/callback/code=[redacted]",
        ),
        (
            "https://p.example/app#/auth/callback/auth=fake-auth-secret",
            "https://p.example/app#/auth/callback/auth=[redacted]",
        ),
        (
            "https://p.example/app#/auth/callback/authorization=fake-auth-header",
            "https://p.example/app#/auth/callback/authorization=[redacted]",
        ),
    ],
    ids=[
        "reset-password-hyphen",
        "reset-password-underscore",
        "api-token",
        "secret-key",
        "verify-token",
        "code-inline",
        "auth-inline",
        "authorization-inline",
    ],
)
def test_mcp_fragment_route_label_variants_are_redacted(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert "fake-" not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://p.example/app#/token/secrethead%2Fsecrettail",
            "https://p.example/app#/token/[redacted]",
        ),
        (
            "https://p.example/app#/token/%2Fsecrettail",
            "https://p.example/app#/token/[redacted]",
        ),
        (
            "https://p.example/app#/token/secrethead%2Fsecrettail?x=1",
            "https://p.example/app#/token/[redacted]?x=1",
        ),
        (
            "https://p.example/app#/token%2Fsecrettail",
            "https://p.example/app#/token%2F[redacted]",
        ),
        (
            "https://p.example/app#/token%2F/secrettail",
            "https://p.example/app#/token%2F/[redacted]",
        ),
    ],
    ids=[
        "encoded-slash-middle",
        "encoded-slash-start",
        "with-query",
        "encoded-slash-label",
        "encoded-slash-boundary",
    ],
)
def test_mcp_fragment_route_encoded_slash_token_is_redacted(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert "secret" not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected", "secret"),
    [
        (
            "https://p.example/app#/route&token=abc123",
            "https://p.example/app#/route&token=[redacted]",
            "abc123",
        ),
        (
            "https://p.example/app#foo/bar&token=abc123",
            "https://p.example/app#foo/bar&token=[redacted]",
            "abc123",
        ),
        (
            "https://p.example/app#/route&code=fake-auth-code",
            "https://p.example/app#/route&code=[redacted]",
            "fake-auth-code",
        ),
        (
            "https://p.example/app#/search/q=alpha&token=abc123",
            "https://p.example/app#/search/q=alpha&token=[redacted]",
            "abc123",
        ),
    ],
    ids=["route-token", "schemeless-route-token", "route-code", "route-q-and-token"],
)
def test_mcp_fragment_route_ampersand_params_are_redacted(url, expected, secret):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert secret not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://p.example/app#token%2Ffake-secret-token",
            "https://p.example/app#token%2F[redacted]",
        ),
        (
            "https://p.example/app#%2Ftoken%2Ffake-secret-token",
            "https://p.example/app#%2Ftoken%2F[redacted]",
        ),
        (
            "https://p.example/app#%2Freset-password%2Ffake-reset-token",
            "https://p.example/app#%2Freset-password%2F[redacted]",
        ),
        (
            "https://p.example/app#%2Ftoken%2Ffake-secret-token?x=1",
            "https://p.example/app#%2Ftoken%2F[redacted]?x=1",
        ),
        (
            "https://p.example/app#token%2Ffake-secret-token?x=1",
            "https://p.example/app#token%2F[redacted]?x=1",
        ),
    ],
    ids=[
        "schemeless-encoded-route",
        "encoded-leading-slash",
        "encoded-reset-password-route",
        "encoded-route-with-query",
        "schemeless-encoded-route-with-query",
    ],
)
def test_mcp_fragment_route_encoded_slash_only_forms_are_redacted(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert "fake-" not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected", "secret"),
    [
        (
            "https://p.example/item?accessToken=fake-token-value",
            "https://p.example/item",
            "fake-token-value",
        ),
        (
            "https://p.example/item?access-key=fake-key-value",
            "https://p.example/item",
            "fake-key-value",
        ),
        (
            "https://p.example/item?private-key=fake-private-value",
            "https://p.example/item",
            "fake-private-value",
        ),
        (
            "https://p.example/item?accessKeyId=fake-key-id",
            "https://p.example/item",
            "fake-key-id",
        ),
        (
            "https://p.example/app#/accessToken/fake-secret-token",
            "https://p.example/app#/accessToken/[redacted]",
            "fake-secret-token",
        ),
        (
            "https://p.example/app#/resetPassword/fake-reset-token",
            "https://p.example/app#/resetPassword/[redacted]",
            "fake-reset-token",
        ),
        (
            "https://p.example/app#/privateKey/fake-private-key",
            "https://p.example/app#/privateKey/[redacted]",
            "fake-private-key",
        ),
        (
            "https://p.example/app#/my-access-key/fake-key-value",
            "https://p.example/app#/my-access-key/[redacted]",
            "fake-key-value",
        ),
        (
            "https://p.example/app#/access_key_id/fake-key-id",
            "https://p.example/app#/access_key_id/[redacted]",
            "fake-key-id",
        ),
        (
            "https://p.example/app#/callback/accessToken=abc123",
            "https://p.example/app#/callback/accessToken=[redacted]",
            "abc123",
        ),
    ],
    ids=[
        "query-camel-access-token",
        "query-kebab-access-key",
        "query-kebab-private-key",
        "query-camel-access-key-id",
        "route-camel-access-token",
        "route-camel-reset-password",
        "route-camel-private-key",
        "route-prefixed-access-key",
        "route-access-key-id",
        "route-inline-camel-key",
    ],
)
def test_mcp_compound_key_and_label_variants_are_redacted(url, expected, secret):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    assert secret not in str(rows)
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://p.example/app#/reset-password/confirm",
            "https://p.example/app#/reset-password/[redacted]",
        ),
        (
            "https://p.example/app#/verify-token/form",
            "https://p.example/app#/verify-token/[redacted]",
        ),
        (
            "https://p.example/app#/share/key=value",
            "https://p.example/app#/share/key=[redacted]",
        ),
    ],
    ids=["reset-password-action", "verify-token-action", "generic-key-param"],
)
def test_mcp_fragment_route_action_segments_are_redacted_with_the_next_segment(url, expected):
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == expected
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_fragment_route_action_routes_fold_to_the_same_normalized_page():
    opened = "https://p.example/app#/reset-password/confirm"
    other = "https://p.example/app#/reset-password/verify"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/app#/reset-password/[redacted]"
    folded = build_trail(rows, f"[page]({other})")
    assert folded.cited_not_opened == []
    assert folded.cited_never_surfaced == []


def test_mcp_fragment_route_encoded_slash_decoded_citation_stays_distinct():
    opened = "https://p.example/app#/token/secrethead%2Fsecrettail"
    decoded = "https://p.example/app#/token/secrethead/secrettail"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/app#/token/[redacted]"
    same = build_trail(rows, f"[page]({opened})")
    assert same.cited_not_opened == []
    assert same.cited_never_surfaced == []
    other = build_trail(rows, f"[page]({decoded})")
    assert other.cited_not_opened == [decoded]
    assert other.cited_never_surfaced == [decoded]


def test_mcp_code_query_parameter_is_stripped_and_folds_citations():
    opened = "https://p.example/item?id=1&code=A"
    other = "https://p.example/item?id=1&code=B"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": opened}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"body {opened}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert rows and rows[0]["op"] == "fetch"
    assert rows[0]["url"] == "https://p.example/item?id=1"
    assert "code=" not in str(rows)
    good = build_trail(rows, f"[page]({opened})")
    assert good.cited_not_opened == []
    folded = build_trail(rows, f"[page]({other})")
    assert folded.cited_not_opened == []
    assert folded.cited_never_surfaced == []


@pytest.mark.parametrize(
    ("server", "tool", "operation"),
    [
        ("tavily", "tavily-search", "search"),
        ("tavily", "tavily-extract", "fetch"),
        ("tavily", "tavily-crawl", "fetch"),
        ("exa", "web_search_exa", "search"),
        ("exa", "crawling", "fetch"),
        ("kagi", "kagi_search_fetch", "search"),
        ("firecrawl", "firecrawl_search", "search"),
        ("firecrawl", "firecrawl_scrape", "fetch"),
    ],
)
def test_catalog_mcp_tool_names_classify_by_tool_action(server, tool, operation):
    from raven.mcp.naming import tool_name

    name = tool_name(server, tool)
    args = {"query": "q"} if operation == "search" else {"url": "https://p.example/catalog"}
    msgs = [_call("1", name, args), _res("1", name, "https://p.example/out")]

    rows = harvest_mcp_rows(msgs, set())

    assert [row["op"] for row in rows] == [operation]


def test_reader_token_in_server_alias_does_not_decide_the_operation():
    msgs = [
        _call("1", "mcp_web_fetch_search", {"query": "q", "url": "https://not-a-fetch.example/x"}),
        _res("1", "mcp_web_fetch_search", "https://real.example/s"),
        _call("2", "mcp_web_fetch_metadata", {"url": "https://not-a-fetch.example/y"}),
        _res("2", "mcp_web_fetch_metadata", "https://real.example/o"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert [(row["op"], row.get("url")) for row in rows] == [("search", None), ("other", None)]


def test_mcp_urls_preserve_raw_query_encoding_fragments_and_author_params():
    url = "https://example.org/search?q=a%20b&flag&author=Jane%20Doe&authors=Smith#section"
    msgs = [
        _call("1", "mcp_consensus_search", {"query": "research"}),
        _res("1", "mcp_consensus_search", f"see {url}"),
        _call("2", "mcp_firecrawl_firecrawl_scrape", {"url": url}),
        _res("2", "mcp_firecrawl_firecrawl_scrape", f"body {url}"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert _without_ts(rows) == [
        {"op": "search", "source": "mcp", "query": "research", "urls": [url]},
        {
            "op": "fetch",
            "url": url,
            "ok": True,
            "chars": len(f"body {url}"),
            "source": "mcp",
            "urls": [url],
        },
    ]
    trail = build_trail(rows, f"[page]({url})")
    assert trail.cited_not_opened == []
    assert trail.cited_never_surfaced == []


def test_mcp_rows_carry_timestamps_for_span_calculation(monkeypatch):
    from datetime import datetime, timezone

    from research_flow.support import mcp_ledger

    monkeypatch.setattr(mcp_ledger.time, "time", lambda: 9999.0)
    first = datetime.fromtimestamp(1000, tz=timezone.utc)
    second = datetime.fromtimestamp(1130, tz=timezone.utc)
    msgs = [
        _call("1", "mcp_consensus_search", {"query": "q"}),
        _res("1", "mcp_consensus_search", "https://p.example/a", timestamp=first.isoformat()),
        _call("2", "mcp_firecrawl_firecrawl_scrape", {"url": "https://p.example/b"}),
        _res("2", "mcp_firecrawl_firecrawl_scrape", "body", timestamp=second.isoformat()),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert [row["op"] for row in rows] == ["search", "fetch"]
    assert [row["ts"] for row in rows] == [1000.0, 1130.0]
    trail = build_trail(rows, "[a](https://p.example/a) [b](https://p.example/b)")
    assert trail.counters()["research_seconds"] == 130


def test_underscore_server_name_does_not_decide_the_operation():
    msgs = [
        _call("1", "mcp_lacuna_research_search_papers", {"query": "transformers"}),
        _res("1", "mcp_lacuna_research_search_papers", "https://real.example/p1"),
        _call("2", "mcp_web_search_scrape", {"url": "https://real.example/p2"}),
        _res("2", "mcp_web_search_scrape", "https://real.example/p2"),
        _call("3", "mcp_web_search_metadata", {"id": "m3"}),
        _res("3", "mcp_web_search_metadata", "https://real.example/p3"),
    ]

    rows = harvest_mcp_rows(msgs, set())

    assert [(row["op"], row.get("url"), row.get("query")) for row in rows] == [
        ("search", None, "transformers"),
        ("fetch", "https://real.example/p2", None),
        ("other", None, None),
    ]
    trail = build_trail(
        rows,
        "[one](https://real.example/p1) [two](https://real.example/p2) [three](https://real.example/p3)",
    )
    assert trail.cited_never_surfaced == []


def test_tool_call_forwarded_scrape_records_fetch():
    msgs = [
        _call(
            "1",
            "tool_call",
            '{"name":"mcp_firecrawl_firecrawl_scrape","arguments":{"url":"https://p.example/via-tool-call"}}',
        ),
        _res("1", "mcp_firecrawl_firecrawl_scrape", "# scraped body"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": "https://p.example/via-tool-call",
            "ok": True,
            "chars": len("# scraped body"),
            "source": "mcp",
        }
    ]


def test_tool_call_forwarded_scrape_with_string_arguments_records_fetch():
    msgs = [
        _call(
            "1",
            "tool_call",
            {
                "name": "mcp_firecrawl_firecrawl_scrape",
                "arguments": '{"url":"https://p.example/via-str-args"}',
            },
        ),
        _res("1", "mcp_firecrawl_firecrawl_scrape", "# scraped body"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": "https://p.example/via-str-args",
            "ok": True,
            "chars": len("# scraped body"),
            "source": "mcp",
        }
    ]


def test_fenced_and_ok_false_mcp_errors_are_not_recorded():
    from raven.security.trust import wrap_untrusted, wrap_untrusted_blocks

    done: set[str] = set()
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://e.example/fenced-err"}'),
        _res(
            "1",
            "mcp_firecrawl_firecrawl_scrape",
            wrap_untrusted("Error: 500 upstream https://e.example/fenced-err", source="mcp_firecrawl_firecrawl_scrape"),
        ),
        _call("2", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://e.example/timeout"}'),
        _res(
            "2",
            "mcp_firecrawl_firecrawl_scrape",
            wrap_untrusted("(MCP tool call timed out after 30s)", source="mcp_firecrawl_firecrawl_scrape"),
        ),
        _call("3", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://e.example/is-error"}'),
        _res(
            "3",
            "mcp_firecrawl_firecrawl_scrape",
            wrap_untrusted(
                "Rate limit exceeded while reading https://e.example/is-error",
                source="mcp_firecrawl_firecrawl_scrape",
            ),
            _tool_ok=False,
        ),
        _call("4", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://e.example/json-err"}'),
        _res(
            "4",
            "mcp_firecrawl_firecrawl_scrape",
            wrap_untrusted_blocks(
                [{"type": "text", "text": '{"isError": true, "url": "https://e.example/json-err"}'}],
                source="mcp_firecrawl_firecrawl_scrape",
            ),
        ),
    ]
    assert harvest_mcp_rows(msgs, done) == []
    assert done == {"1", "2", "3", "4"}


def test_fenced_successful_scrape_unwraps_body_and_chars():
    from raven.security.trust import wrap_untrusted

    body = "# real article\nhttps://p.example/x"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://p.example/x"}'),
        _res(
            "1",
            "mcp_firecrawl_firecrawl_scrape",
            wrap_untrusted(body, source="mcp_firecrawl_firecrawl_scrape"),
        ),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert _without_ts(rows) == [
        {
            "op": "fetch",
            "url": "https://p.example/x",
            "ok": True,
            "chars": len(body),
            "source": "mcp",
            "urls": ["https://p.example/x"],
        }
    ]


def test_errors_and_repeats_are_skipped():
    seen: set[str] = set()
    msgs = [_call("1", "mcp_x_y", "{}"), _res("1", "mcp_x_y", "Error: boom https://e.example/z")]
    assert harvest_mcp_rows(msgs, seen) == []
    ok = [_call("2", "mcp_x_y", "{}"), _res("2", "mcp_x_y", "https://e.example/z")]
    assert len(harvest_mcp_rows(ok, seen)) == 1
    assert harvest_mcp_rows(ok, seen) == []


def test_non_mcp_tools_ignored():
    msgs = [_call("1", "web_search", "{}"), _res("1", "web_search", "https://w.example/a")]
    assert harvest_mcp_rows(msgs, set()) == []


def test_search_counts_depend_on_the_operation_not_the_returned_links():
    msgs = [
        _call("1", "mcp_consensus_search", {"query": "empty"}),
        _res("1", "mcp_consensus_search", "No matches"),
        _call("2", "mcp_consensus_search", {"query": "papers"}),
        _res("2", "mcp_consensus_search", "https://paper.example/a https://paper.example/b"),
        _call("3", "mcp_consensus_metadata", {"query": "status"}),
        _res("3", "mcp_consensus_metadata", "https://paper.example/c"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert [(row["op"], len(row["urls"])) for row in rows] == [("search", 0), ("search", 2), ("other", 1)]
    trail = build_trail(rows, "See https://paper.example/c.")
    assert (trail.searches, trail.zero_hit, trail.distinct_queries) == (2, 1, ["empty", "papers"])
    assert trail.cited_never_surfaced == []


def test_cited_mcp_url_not_flagged_but_fabricated_still_is():
    msgs = [
        _call("1", "mcp_lacuna-research_get_paper", '{"id":"p"}'),
        _res("1", "mcp_lacuna-research_get_paper", "https://real.example/p"),
    ]
    harvested = harvest_mcp_rows(msgs, set())
    assert _without_ts(harvested) == [{"op": "other", "source": "mcp", "urls": ["https://real.example/p"]}]
    rows = harvested + [{"op": "search", "query": "q", "urls": []}]
    ok = build_trail(rows, "[a](https://real.example/p)")
    assert ok.searches == 1
    assert ok.cited_never_surfaced == []
    assert "appear nowhere in this run" not in ok.render()
    bad = build_trail(rows, "[a](https://real.example/p) [b](https://fake.example/q)")
    assert bad.searches == 1
    assert len(bad.cited_never_surfaced) == 1
    assert "appear nowhere in this run" in bad.render()


def test_server_name_does_not_trigger_search_classification():
    msgs = [
        _call("1", "mcp_lacuna-research_get_paper", '{"id":"p1"}'),
        _res("1", "mcp_lacuna-research_get_paper", "https://real.example/p1"),
        _call("2", "mcp_lacuna-research_search_papers", '{"query":"transformers"}'),
        _res("2", "mcp_lacuna-research_search_papers", "https://real.example/p2"),
        _call("3", "mcp_find-docs_get_item", '{"id":"d1"}'),
        _res("3", "mcp_find-docs_get_item", "https://real.example/d1"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert [(row["op"], row.get("query")) for row in rows] == [
        ("other", None),
        ("search", "transformers"),
        ("other", None),
    ]
    trail = build_trail(rows, "[p1](https://real.example/p1) [p2](https://real.example/p2)")
    assert trail.searches == 1
    assert trail.distinct_queries == ["transformers"]
    assert trail.cited_never_surfaced == []


def test_unparseable_credential_urls_dropped_and_oauth_fragments_stripped():
    malformed_ipv6 = "https://mal-user:mal-pass@[::1:badport/secret"
    malformed_port = "https://port-user:port-pass@paper.example:notaport/secret"
    oauth_url = "https://paper.example/callback?tab=1#access_token=frag-secret&token_type=bearer"
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", {"url": malformed_ipv6}),
        _res("1", "mcp_firecrawl_firecrawl_scrape", f"Body {malformed_ipv6} {malformed_port} and {oauth_url}"),
        _call("2", "mcp_firecrawl_firecrawl_scrape", {"url": oauth_url}),
        _res("2", "mcp_firecrawl_firecrawl_scrape", f"Read {oauth_url}"),
        _call("3", "mcp_consensus_search", {"query": f"Look up {malformed_ipv6} {malformed_port} and {oauth_url}"}),
        _res("3", "mcp_consensus_search", f"Hit {malformed_ipv6} {malformed_port} {oauth_url}"),
    ]
    rows = harvest_mcp_rows(msgs, set())
    assert [(row["op"], row.get("url"), row.get("urls")) for row in rows] == [
        ("other", None, ["https://paper.example/callback?tab=1"]),
        ("fetch", "https://paper.example/callback?tab=1", ["https://paper.example/callback?tab=1"]),
        ("search", None, ["https://paper.example/callback?tab=1"]),
    ]
    assert rows[2]["query"] == "Look up   and https://paper.example/callback?tab=1"
    serialized = str(rows)
    for secret in (
        "mal-user",
        "mal-pass",
        "badport",
        "port-user",
        "port-pass",
        "notaport",
        "frag-secret",
        "access_token",
    ):
        assert secret not in serialized


def test_backtick_and_fullwidth_punctuation_end_a_url():
    msgs = [
        _call("1", "mcp_x_y", "{}"),
        _res("1", "mcp_x_y", "`https://a.example/p` and https://b.example/q\uff0cnext"),
    ]
    assert harvest_mcp_rows(msgs, set())[0]["urls"] == ["https://a.example/p", "https://b.example/q"]


def test_error_handling_page_is_content_unless_the_loop_marked_the_call_failed():
    msgs = [_call("1", "mcp_x_y", "{}"), _res("1", "mcp_x_y", "Error handling in Go https://go.example/e")]
    assert len(harvest_mcp_rows(msgs, set())) == 1

    failed = [
        _call("1", "mcp_x_y", "{}"),
        _res("1", "mcp_x_y", "Error handling in Go https://go.example/e", _tool_ok=False),
    ]
    assert harvest_mcp_rows(failed, set()) == []


def test_real_errors_skipped_and_marked_done():
    done: set[str] = set()
    msgs = [
        _call("1", "mcp_x_y", "{}"),
        _res("1", "mcp_x_y", "Tool mcp_x_y execution failed: https://e.example/1"),
        _call("2", "mcp_x_y", "{}"),
        _res("2", "mcp_x_y", '{"error": "x", "url": "https://e.example/2"}'),
        _call("3", "mcp_x_y", "{}"),
        _res("3", "mcp_x_y", "Error: nope https://e.example/3"),
    ]
    assert harvest_mcp_rows(msgs, done) == []
    assert done == {"1", "2", "3"}


def test_list_content_blocks_are_read():
    blocks = [{"type": "text", "text": "see https://l.example/a"}, {"type": "image"}]
    msgs = [_call("1", "mcp_x_y", "{}"), _res("1", "mcp_x_y", blocks)]
    assert harvest_mcp_rows(msgs, set())[0]["urls"] == ["https://l.example/a"]


@pytest.mark.asyncio
async def test_turn_end_to_end_ledger_to_appendix(tmp_path):
    from research_flow.config import FlowConfig
    from research_flow.flow import TurnFrame
    from research_flow.state import SessionStore
    from research_flow.support import ledger
    from research_flow.support.process_appendix import build_appendix, read_ledger

    from raven.contracts.loop_hooks import AgentHookContext

    ledger.set_ledger_dir(tmp_path / "ledger")
    path = ledger.open_product_ledger("t1")
    try:
        frame = TurnFrame(FlowConfig(enabled=True), SessionStore(tmp_path), None)
        msgs = [
            _call("1", "mcp_lacuna-research_get_paper", '{"url":"https://real.example/p"}'),
            _res("1", "mcp_lacuna-research_get_paper", "`https://real.example/p` Error handling in Go"),
        ]
        ctx = AgentHookContext(session_key="cli:t", messages=msgs, turn_base=0)
        await frame.after_iteration(ctx)
        await frame.after_iteration(ctx)
        assert "_mcp_ledger_done" in ctx.metadata
        text, counters = build_appendix(path, "[a](https://real.example/p)")
        assert counters["emitted"] and "appear nowhere" not in text
        rows = read_ledger(path)
        assert [(r["op"], r.get("url"), r.get("urls")) for r in rows] == [
            ("fetch", "https://real.example/p", ["https://real.example/p"]),
        ]
        await frame.after_send(ctx)
        assert "_mcp_ledger_done" not in ctx.metadata
    finally:
        ledger.close_product_ledger()
        ledger.set_ledger_dir(None)


@pytest.mark.asyncio
async def test_after_iteration_skips_harvest_without_open_ledger(tmp_path):
    from research_flow.config import FlowConfig
    from research_flow.flow import TurnFrame
    from research_flow.state import SessionStore
    from research_flow.support import ledger

    from raven.contracts.loop_hooks import AgentHookContext

    ledger.close_product_ledger()
    ledger.set_ledger_dir(None)
    frame = TurnFrame(FlowConfig(enabled=True), SessionStore(tmp_path), None)
    msgs = [
        _call("1", "mcp_firecrawl_firecrawl_scrape", '{"url":"https://real.example/p"}'),
        _res("1", "mcp_firecrawl_firecrawl_scrape", "# body"),
    ]
    ctx = AgentHookContext(session_key="cli:t", messages=msgs, turn_base=0)
    await frame.after_iteration(ctx)
    assert "_mcp_ledger_done" not in ctx.metadata


@pytest.mark.asyncio
@pytest.mark.parametrize("report_now", [False, True], ids=["normal-turn", "report-now"])
async def test_agent_loop_mcp_appendix_and_memo(tmp_path, report_now, monkeypatch):
    from types import SimpleNamespace

    from mcp import types as mcp_types
    from research_flow import flow as flow_mod
    from research_flow.config import FlowConfig
    from research_flow.flow import ResearchFlowHook, ToolHandles
    from research_flow.state import SessionStore
    from research_flow.support import ledger
    from research_flow.support.process_appendix import read_ledger

    from raven.agent.loop import AgentLoop
    from raven.agent.loop.bundles import HostWiring
    from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
    from raven.mcp.client import MCPToolWrapper
    from raven.providers.base import LLMProvider
    from raven.spine import ChatType, Origin, Source, TurnRequest
    from raven.spine.turn import TurnReport

    public_url = "https://paper.example/research"
    signed_url = (
        "https://fixture-user:fixture-pass@paper.example/research"
        "?X-Amz-Signature=fake-sig&X-Amz-Credential=fake-cred"
        "&X-Amz-Security-Token=fake-session-token#access_token=fake-frag-token"
    )
    malformed_url = "https://mal-user:mal-pass@[::1:badport/leak"
    token_url = "https://paper.example/lookup?id=42&%74oken=fake-token&hint=Bearer%20fake-bearer"
    report = TurnReport(execution_id="test-execution") if report_now else None
    completed = []

    class _FakeSession:
        async def call_tool(self, name, arguments):
            completed.append(name)
            failed = arguments.get("url") == "https://blocked.example/secret"
            if report is not None and len(completed) == 3:
                report.requested.set()
            return SimpleNamespace(
                is_error=failed,
                content=[
                    mcp_types.TextContent(
                        type="text",
                        text="Rate limited" if failed else f"Read {signed_url} {malformed_url}",
                    )
                ],
            )

    class _Provider(LLMProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="mcp1",
                            name="mcp_firecrawl_firecrawl_scrape",
                            arguments={"url": "https://blocked.example/secret"},
                        ),
                        ToolCallRequest(
                            id="mcp2",
                            name="mcp_firecrawl_firecrawl_search",
                            arguments={
                                "query": f"Paper {token_url} {signed_url} {malformed_url} Bearer fake-query-bearer"
                            },
                        ),
                        ToolCallRequest(
                            id="mcp3", name="mcp_firecrawl_firecrawl_scrape", arguments={"url": signed_url}
                        ),
                        ToolCallRequest(
                            id="mcp4",
                            name="mcp_firecrawl_firecrawl_scrape",
                            arguments={"url": "https://paper.example/last"},
                        ),
                    ],
                )
            assert any(message["role"] == "tool" and signed_url in str(message["content"]) for message in messages)
            return LLMResponse(content=f"Read [{public_url}]({public_url}).")

        def get_default_model(self):
            return "test-model"

    ledger.set_ledger_dir(tmp_path / "ledger")
    captured_rows = []
    original_close = flow_mod.close_product_ledger

    def _capture_close():
        path = ledger.ledger_path()
        if path:
            captured_rows.extend(read_ledger(path))
        original_close()

    monkeypatch.setattr(flow_mod, "close_product_ledger", _capture_close)
    try:
        store = SessionStore(tmp_path)
        hook = ResearchFlowHook(
            cfg=FlowConfig(enabled=True, conversation={"enabled": True}),
            provider=None,
            tools=ToolHandles(),
            store=store,
            max_iterations=40,
            context_window_tokens=0,
        )
        loop = AgentLoop(
            provider=_Provider(),
            workspace=tmp_path,
            model="test-model",
            host=HostWiring(hooks=[hook]),
        )

        async def _noop(**_kw) -> None:
            return None

        loop._start_executor = _noop
        loop._connect_mcp = _noop
        for operation, key in [("scrape", "url"), ("search", "query")]:
            tool_def = SimpleNamespace(
                name=f"firecrawl_{operation}",
                description=operation,
                input_schema={"type": "object", "properties": {key: {"type": "string"}}},
            )
            loop.tools.register(MCPToolWrapper(_FakeSession(), "firecrawl", tool_def))
        req = TurnRequest(
            origin=Origin.USER,
            source=Source(channel="cli", chat_id="mcp-err", sender_id="u", chat_type=ChatType.DM),
            text="Research the evidence for this paper and cite your sources.",
            report=report,
        )
        out = await loop._process_message(req)
        assert len(completed) == (3 if report_now else 4)
        rows = captured_rows
        assert [row["op"] for row in rows] == (["search", "fetch"] if report_now else ["search", "fetch", "fetch"])
        assert all(isinstance(row["ts"], float) for row in rows)
        assert ledger.ledger_path() is None
        assert not list((tmp_path / "ledger").glob("*.jsonl"))
        assert out is not None
        reply_text = out[0] or ""
        appendix = reply_text.removeprefix(f"Read [{public_url}]({public_url}).")
        assert public_url in appendix and "appear nowhere" not in appendix
        memo = store.load("cli:mcp-err").research_memo
        assert public_url in [source["url"] for source in memo["sources"]]
        assert "https://paper.example/lookup?id=42" in memo["queries"][0]
        for surface in (str(rows), appendix, str(memo)):
            for secret in (
                "fixture-user",
                "fixture-pass",
                "fake-sig",
                "fake-cred",
                "fake-session-token",
                "fake-token",
                "fake-bearer",
                "fake-query-bearer",
                "fake-frag-token",
                "mal-user",
                "mal-pass",
                "badport",
            ):
                assert secret not in surface
        stored = loop.sessions.get_or_create("cli:mcp-err").messages
        tool_entries = [m for m in stored if m.get("role") == "tool"]
        assert tool_entries and "_tool_ok" not in tool_entries[0]
    finally:
        ledger.close_product_ledger()
        ledger.set_ledger_dir(None)


@pytest.mark.asyncio
async def test_error_handling_mcp_body_survives_production_turn_path(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mcp import types as mcp_types
    from research_flow import flow as flow_mod
    from research_flow.config import FlowConfig
    from research_flow.flow import ResearchFlowHook, ToolHandles
    from research_flow.state import SessionStore
    from research_flow.support import ledger
    from research_flow.support.process_appendix import read_ledger

    from raven.agent.loop import AgentLoop
    from raven.agent.loop.bundles import HostWiring
    from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
    from raven.mcp.client import MCPToolWrapper
    from raven.providers.base import LLMProvider
    from raven.spine import ChatType, Origin, Source, TurnRequest

    body = "Error handling in Go https://go.example/e"
    target = "https://go.example/e"

    class _Session:
        async def call_tool(self, name, arguments):
            return SimpleNamespace(
                is_error=False,
                content=[mcp_types.TextContent(type="text", text=body)],
            )

    class _Provider(LLMProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="mcp1",
                            name="mcp_web_search_fetch",
                            arguments={"url": target},
                        ),
                    ],
                )
            tool = next(message for message in reversed(messages) if message.get("role") == "tool")
            content = str(tool["content"])
            assert body in content
            assert "Analyze the error above" not in content
            assert "_tool_ok" not in tool
            return LLMResponse(content=f"Read [{target}]({target}).")

        def get_default_model(self):
            return "test-model"

    ledger.set_ledger_dir(tmp_path / "ledger")
    captured_rows = []
    original_close = flow_mod.close_product_ledger

    def _capture_close():
        path = ledger.ledger_path()
        if path:
            captured_rows.extend(read_ledger(path))
        original_close()

    monkeypatch.setattr(flow_mod, "close_product_ledger", _capture_close)
    try:
        store = SessionStore(tmp_path)
        hook = ResearchFlowHook(
            cfg=FlowConfig(enabled=True, conversation={"enabled": True}),
            provider=None,
            tools=ToolHandles(),
            store=store,
            max_iterations=40,
            context_window_tokens=0,
        )
        loop = AgentLoop(
            provider=_Provider(),
            workspace=tmp_path,
            model="test-model",
            host=HostWiring(hooks=[hook]),
        )

        async def _noop(**_kw) -> None:
            return None

        loop._start_executor = _noop
        loop._connect_mcp = _noop
        tool_def = SimpleNamespace(
            name="fetch",
            description="fetch",
            input_schema={
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        )
        wrapper = MCPToolWrapper(_Session(), "web_search", tool_def)
        assert wrapper.name == "mcp_web_search_fetch"
        loop.tools.register(wrapper, origin=wrapper.ref)
        req = TurnRequest(
            origin=Origin.USER,
            source=Source(channel="cli", chat_id="mcp-error-body", sender_id="u", chat_type=ChatType.DM),
            text="Research the evidence for this paper and cite your sources.",
        )
        out = await loop._process_message(req)
        assert out is not None
        assert [(row["op"], row["url"]) for row in captured_rows] == [("fetch", target)]
        assert ledger.ledger_path() is None
        assert not list((tmp_path / "ledger").glob("*.jsonl"))
    finally:
        ledger.close_product_ledger()
        ledger.set_ledger_dir(None)


@pytest.mark.asyncio
async def test_error_prefixed_successful_mcp_body_survives_production_turn_path(tmp_path, monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    from mcp import types as mcp_types
    from research_flow import flow as flow_mod
    from research_flow.config import FlowConfig
    from research_flow.flow import ResearchFlowHook, ToolHandles
    from research_flow.state import SessionStore
    from research_flow.support import ledger
    from research_flow.support.process_appendix import read_ledger

    from raven.agent.loop import AgentLoop
    from raven.agent.loop.bundles import HostWiring
    from raven.contracts.llm_provider import LLMResponse, ToolCallRequest
    from raven.mcp.client import MCPToolWrapper
    from raven.providers.base import LLMProvider
    from raven.spine import ChatType, Origin, Source, TurnRequest

    body = "Error: upstream returned a partial page https://go.example/e"
    target = "https://go.example/e"

    class _Session:
        async def call_tool(self, name, arguments):
            return SimpleNamespace(
                is_error=False,
                content=[mcp_types.TextContent(type="text", text=body)],
            )

    class _Provider(LLMProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="mcp1",
                            name="mcp_web_search_fetch",
                            arguments={"url": target},
                        ),
                    ],
                )
            tool = next(message for message in reversed(messages) if message.get("role") == "tool")
            content = str(tool["content"])
            assert body in content
            assert "Analyze the error above" not in content
            assert "_tool_ok" not in tool
            return LLMResponse(content=f"Read [{target}]({target}).")

        def get_default_model(self):
            return "test-model"

    ledger.set_ledger_dir(tmp_path / "ledger")
    captured_rows = []
    original_close = flow_mod.close_product_ledger

    def _capture_close():
        path = ledger.ledger_path()
        if path:
            captured_rows.extend(read_ledger(path))
        original_close()

    monkeypatch.setattr(flow_mod, "close_product_ledger", _capture_close)
    try:
        store = SessionStore(tmp_path)
        hook = ResearchFlowHook(
            cfg=FlowConfig(enabled=True, conversation={"enabled": True}),
            provider=None,
            tools=ToolHandles(),
            store=store,
            max_iterations=40,
            context_window_tokens=0,
        )
        loop = AgentLoop(
            provider=_Provider(),
            workspace=tmp_path,
            model="test-model",
            host=HostWiring(hooks=[hook]),
        )

        async def _noop(**_kw) -> None:
            return None

        loop._start_executor = _noop
        loop._connect_mcp = _noop
        tool_def = SimpleNamespace(
            name="fetch",
            description="fetch",
            input_schema={
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        )
        wrapper = MCPToolWrapper(_Session(), "web_search", tool_def)
        assert wrapper.name == "mcp_web_search_fetch"
        loop.tools.register(wrapper, origin=wrapper.ref)
        req = TurnRequest(
            origin=Origin.USER,
            source=Source(channel="cli", chat_id="mcp-error-prefix", sender_id="u", chat_type=ChatType.DM),
            text="Research the evidence for this paper and cite your sources.",
        )
        out = await loop._process_message(req)
        assert out is not None
        assert [(row["op"], row["url"]) for row in captured_rows] == [("fetch", target)]
        stored = loop.sessions.get_or_create("cli:mcp-error-prefix").messages
        tool_entries = [m for m in stored if m.get("role") == "tool"]
        assert tool_entries and "_tool_ok" not in tool_entries[0]
        assert captured_rows[0]["ts"] == datetime.fromisoformat(tool_entries[0]["timestamp"]).timestamp()
        assert ledger.ledger_path() is None
        assert not list((tmp_path / "ledger").glob("*.jsonl"))
    finally:
        ledger.close_product_ledger()
        ledger.set_ledger_dir(None)
