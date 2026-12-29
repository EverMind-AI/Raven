"""Auth, path policy, and callback-escaping tests for the `raven serve` transport.

These cover the part of the gateway that decides who gets to talk to the agent
runtime at all. Everything here runs against a real aiohttp application built by
``build_app``, not against the handlers in isolation, because the interesting
failures live in the wiring: a route registered without its guard, a header
checked on one endpoint and not its neighbour, a page served without the CSP
that makes it safe to serve unauthenticated.
"""

from __future__ import annotations

import gzip
import json
import re
import secrets
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from raven.rpc.files import resolve_readable
from raven.rpc.transports.ws import WsGateway, build_app


@pytest.fixture
async def gateway_client(tmp_path: Path):
    """A live gateway with no static dir, plus its client."""
    gateway = WsGateway()
    server = TestServer(build_app(gateway, None))
    client = TestClient(server)
    await client.start_server()
    gateway.port = server.port
    try:
        yield gateway, client
    finally:
        await client.close()


async def test_two_gateways_do_not_share_one_cookie_entry(tmp_path: Path) -> None:
    """Two instances on one host must not write the same jar entry.

    Cookies are scoped to a host and ignore the port, so a fixed name means the
    second `raven serve` a browser authenticates to overwrites the first's
    session. Nothing announces it: a WebSocket is authorized when it connects,
    so the first page keeps streaming while every new HTTP request it makes is
    refused -- the file viewer answers 401, and a file the agent has just
    delivered is drawn on the shelf as lost.
    """
    from raven.rpc.transports.ws import cookie_name

    first, second = WsGateway(), WsGateway()
    servers = [TestServer(build_app(g, None)) for g in (first, second)]
    clients = [TestClient(s) for s in servers]
    for client, server, gateway in zip(clients, servers, (first, second), strict=True):
        await client.start_server()
        gateway.port = server.port
    try:
        assert first.port != second.port
        assert cookie_name(first.port) != cookie_name(second.port)

        # Each hands out its own entry, so a jar holding both keeps both.
        jar = {}
        for client, gateway in zip(clients, (first, second), strict=True):
            resp = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()})
            name = cookie_name(gateway.port)
            assert name in resp.cookies, f"{name} not set by the gateway on {gateway.port}"
            jar[name] = resp.cookies[name].value

        # And the browser presenting that whole jar is authorized by both --
        # which is what a shared name cannot do, since one value would have
        # replaced the other before either request was made.
        for client, gateway in zip(clients, (first, second), strict=True):
            client.session.cookie_jar.clear()
            client.session.cookie_jar.update_cookies(jar)
            assert (await client.get("/file?path=")).status != 401
    finally:
        for client in clients:
            await client.close()


async def test_two_gateways_on_one_port_number_keep_their_own_cookies_behind_forwards() -> None:
    """The same collision, reached through port forwards.

    Two machines both serve the page on 18792, and the browser reaches one on
    its own 18792 and the other on whatever port its forwarder picked. Named
    for the port each gateway bound, both cookies are ``raven_session_18792``
    on one host, so signing into either signs the other out. Named for the
    port the browser reached, the jar keeps both.
    """
    first, second = WsGateway(), WsGateway()
    servers = [TestServer(build_app(g, None)) for g in (first, second)]
    clients = [TestClient(s) for s in servers]
    for client in clients:
        await client.start_server()
    for gateway in (first, second):
        gateway.port = 18792
    try:
        jar = {}
        for client, gateway in zip(clients, (first, second), strict=True):
            resp = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()})
            assert resp.status == 200, await resp.text()
            jar.update({name: morsel.value for name, morsel in resp.cookies.items()})

        assert len(jar) == 2, f"two sign-ins wrote one jar entry: {sorted(jar)}"
        # The jar is read back, not just written: a name no request ever sends
        # would set two entries and authorize nothing.
        for client in clients:
            client.session.cookie_jar.clear()
            client.session.cookie_jar.update_cookies(jar)
            assert (await client.get("/file?path=")).status != 401, "the cookie the browser kept was not accepted"
    finally:
        for client in clients:
            await client.close()


# ---------------------------------------------------------------------------
# who may reach the authenticated surface
# ---------------------------------------------------------------------------


async def test_rpc_socket_rejects_a_client_with_no_credential(gateway_client) -> None:
    _, client = gateway_client
    resp = await client.get("/rpc")
    assert resp.status == 401


async def test_rpc_socket_rejects_a_wrong_cookie(gateway_client) -> None:
    from raven.rpc.transports.ws import cookie_name

    gateway, client = gateway_client
    client.session.cookie_jar.update_cookies({cookie_name(gateway.port): "not-the-cookie"})
    resp = await client.get("/rpc")
    assert resp.status == 401


async def test_file_endpoint_rejects_a_client_with_no_credential(gateway_client) -> None:
    _, client = gateway_client
    resp = await client.get("/file", params={"path": "/etc/hosts"})
    assert resp.status == 401


async def test_health_and_auth_page_stay_open(gateway_client) -> None:
    """Two endpoints must answer before anyone holds a credential.

    ``/health`` is how a relauncher decides whether to reuse a running gateway,
    and ``/auth`` is the page that trades a nonce for one. Requiring a session
    for either would make signing in impossible.
    """
    _, client = gateway_client
    assert (await client.get("/health")).status == 200
    assert (await client.get("/auth")).status == 200


async def test_an_already_signed_in_browser_is_sent_back_to_the_app(gateway_client) -> None:
    """A signed-in tab refreshing ``/auth`` must not reach a dead end.

    The sign-in page clears its hash the moment the nonce is redeemed, so a
    refresh arrives with nothing to exchange and the page would otherwise sit
    on its refusal text forever -- which reads exactly like a frozen page.
    The session cookie that tab already holds is a credential, so the gateway
    sends it back to the app at ``/``.
    """
    gateway, client = gateway_client
    resp = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()})
    assert resp.status == 200

    auth = await client.get("/auth")
    assert auth.status == 200
    assert auth.history[0].headers["Location"] == "/#", "a redirect must not inherit a bookmarked sign-in fragment"
    assert auth.url.path == "/", "a signed-in browser must be redirected to the app, not shown the sign-in page"

    # A browser without a session still gets the sign-in page.
    anonymous = TestClient(TestServer(build_app(WsGateway(), None)))
    await anonymous.start_server()
    try:
        plain = await anonymous.get("/auth")
        assert plain.status == 200
        assert plain.url.path == "/auth"
        assert "Signing in to Raven" in await plain.text()
    finally:
        await anonymous.close()


async def test_the_sign_in_page_explains_a_missing_hash_instead_of_posting_an_empty_nonce(gateway_client) -> None:
    """A refresh of ``/auth`` without a nonce must say so, not POST an empty one.

    After the one-time exchange the tab's hash is gone, so a reload lands on
    ``/auth`` with no credential at all. Posting the empty string would burn a
    request and come back with the spent-link refusal; the page says directly
    where the app and a fresh link live instead.

    The sentence alone cannot carry this: it stays in the served page even when
    the branch that reaches it is gone, so a test that only searches for it goes
    green while the page posts the empty nonce again. The script's shape is
    asserted too -- the branch on the hash-derived nonce has to explain the dead
    end and return before the exchange is posted.
    """
    _, client = gateway_client
    resp = await client.get("/auth")
    body = await resp.text()

    script = re.search(r"<script>(.*?)</script>", body, re.S)
    assert script is not None, "the sign-in page no longer carries a script"
    code = script.group(1)

    guard = re.search(r"if\s*\(\s*!\s*nonce\s*\)\s*\{", code)
    assert guard is not None, "the page no longer branches on a missing nonce"

    exchange = code.find("fetch('/auth/exchange'")
    assert exchange != -1, "the page no longer posts the nonce to the exchange"

    before_exchange = code[guard.end() : exchange]
    assert "No sign-in link here" in before_exchange, "the missing-nonce branch must explain the dead end"
    assert "return;" in before_exchange, "the missing-nonce branch must return before the exchange is posted"


# ---------------------------------------------------------------------------
# the nonce is one-shot, time-boxed, and not mintable from a page
# ---------------------------------------------------------------------------


async def test_a_nonce_signs_in_once_and_only_once(gateway_client) -> None:
    gateway, client = gateway_client
    nonce = gateway.mint_nonce()

    first = await client.post("/auth/exchange", json={"nonce": nonce})
    assert first.status == 200
    assert (await client.get("/rpc")).status != 401, "the cookie from a burnt nonce must open /rpc"

    second = await client.post("/auth/exchange", json={"nonce": nonce})
    assert second.status == 403, "a redeemed nonce must not sign anyone in a second time"


async def test_persistent_link_signs_in_two_browsers_without_granting_mint_access(monkeypatch) -> None:
    from aiohttp import ClientSession, CookieJar

    monkeypatch.setenv("RAVEN_SERVE_TOKEN", secrets.token_hex(32))
    gateway = WsGateway()
    headers = {"X-Raven-Token": gateway.session_token, "X-Raven-Persistent": "1"}
    async with TestServer(build_app(gateway, None)) as server:
        gateway.port = server.port
        # Loopback IP cookies require an explicit opt-in in aiohttp.
        async with (
            ClientSession(cookie_jar=CookieJar(unsafe=True)) as first,
            ClientSession(cookie_jar=CookieJar(unsafe=True)) as second,
        ):
            mint = server.make_url("/auth/nonce")
            exchange = server.make_url("/auth/exchange")
            response = await first.post(mint, headers=headers)
            assert response.headers["Cache-Control"] == "no-store"
            login = (await response.json())["login_token"]
            assert login not in (gateway.session_token, gateway.session_cookie)
            body = {"nonce": login}
            assert (await first.post(exchange, json=body, headers={"Origin": "https://example.org"})).status == 403
            assert (await first.post(exchange, json={"nonce": login + "x"})).status == 403
            assert (await first.post(exchange, json=body)).status == 200
            assert (await second.post(exchange, json=body)).status == 200
            assert (await first.post(mint, headers={"X-Raven-Persistent": "1"})).status == 401
            assert (await first.post(mint, headers={**headers, "X-Raven-Token": login})).status == 401
            assert (await first.post(mint, headers={**headers, "X-Raven-Dev-Instance": "a" * 32})).status == 400
            rpc = server.make_url("/rpc")
            async with first.ws_connect(rpc) as left, second.ws_connect(rpc) as right:
                await gateway.broadcast({"event": "ready"})
                assert await left.receive_json(timeout=3) == await right.receive_json(timeout=3) == {"event": "ready"}


async def test_persistent_link_survives_restart_until_the_key_changes(monkeypatch) -> None:
    key = secrets.token_hex(32)
    previous = None
    for secret in (key, key, secrets.token_hex(32)):
        monkeypatch.setenv("RAVEN_SERVE_TOKEN", secret)
        gateway = WsGateway()
        async with TestClient(TestServer(build_app(gateway, None))) as client:
            headers = {"X-Raven-Token": secret, "X-Raven-Persistent": "1"}
            response = await client.post("/auth/nonce", headers=headers)
            login = (await response.json())["login_token"]
            if previous is not None:
                assert (login == previous) == (secret == key)
                response = await client.post("/auth/exchange", json={"nonce": previous})
                assert response.status == (200 if secret == key else 403)
            previous = login


async def test_developer_nonce_requires_the_launch_proof(gateway_client) -> None:
    from hmac import digest

    from raven.rpc.transports.ws import dev_proof_key

    gateway, client = gateway_client
    instance = "a" * 32
    minted = await client.post(
        "/auth/nonce", headers={"X-Raven-Token": gateway.session_token, "X-Raven-Dev-Instance": instance}
    )
    assert minted.status == 200
    body = {"nonce": (await minted.json())["nonce"]}
    assert (await client.post("/auth/exchange", json=body)).status == 403
    proof = digest(dev_proof_key(gateway.session_token), f"x:{instance}".encode(), "sha256").hex()
    assert (await client.post("/auth/exchange", json=body, headers={"X-Raven-Dev-Exchange": proof})).status == 200
    assert (await client.post("/auth/exchange", json=body, headers={"X-Raven-Dev-Exchange": proof})).status == 403


async def test_an_expired_nonce_is_refused(gateway_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unredeemed nonce is a live credential; it must not stay live forever.

    One printed to the terminal because no browser opened would otherwise be
    redeemable for the life of the process, long after it scrolled away.
    """
    from raven.rpc.transports import ws as ws_module

    gateway, client = gateway_client
    clock = [1000.0]
    monkeypatch.setattr(ws_module.time, "monotonic", lambda: clock[0])

    nonce = gateway.mint_nonce()
    clock[0] += ws_module._NONCE_TTL_S + 1

    resp = await client.post("/auth/exchange", json={"nonce": nonce})
    assert resp.status == 403


async def test_minting_a_nonce_needs_the_shared_secret_not_a_cookie(gateway_client) -> None:
    """The mint endpoint is the one thing a signed-in page must not reach.

    A cookie holder that could mint would be able to issue itself fresh
    credentials indefinitely; keeping the mint on the header-only secret is what
    bounds a stolen cookie to the session it came from.
    """
    gateway, client = gateway_client
    nonce = gateway.mint_nonce()
    await client.post("/auth/exchange", json={"nonce": nonce})
    assert (await client.get("/rpc")).status != 401, "precondition: the cookie works"

    cookie_only = await client.post("/auth/nonce")
    assert cookie_only.status == 401, "a cookie must not be able to mint a nonce"

    with_secret = await client.post("/auth/nonce", headers={"X-Raven-Token": gateway.session_token})
    assert with_secret.status == 200
    assert (await with_secret.json())["nonce"]


async def test_the_browser_cookie_is_not_the_shared_secret(gateway_client) -> None:
    """Cookies ignore port (RFC 6265 section 8.5), so every other local service
    the user's browser touches receives this value. It must therefore be worth
    strictly less than the secret that mints credentials."""
    gateway, client = gateway_client
    nonce = gateway.mint_nonce()
    resp = await client.post("/auth/exchange", json={"nonce": nonce})

    from raven.rpc.transports.ws import cookie_name

    cookie = resp.cookies[cookie_name(gateway.port)].value
    assert cookie == gateway.session_cookie
    assert cookie != gateway.session_token

    posing_as_secret = await client.post("/auth/nonce", headers={"X-Raven-Token": cookie})
    assert posing_as_secret.status == 401, "the cookie must not work where the shared secret is required"


# ---------------------------------------------------------------------------
# origin
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("origin", ["http://evil.example", "null"])
async def test_a_foreign_origin_is_refused(gateway_client, origin: str) -> None:
    gateway, client = gateway_client
    nonce = gateway.mint_nonce()
    resp = await client.post("/auth/exchange", json={"nonce": nonce}, headers={"Origin": origin})
    assert resp.status == 403


async def test_the_gateways_own_origin_is_accepted(gateway_client) -> None:
    gateway, client = gateway_client
    nonce = gateway.mint_nonce()
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": nonce},
        headers={"Origin": f"http://127.0.0.1:{gateway.port}"},
    )
    assert resp.status == 200


@pytest.fixture
def forwarded(gateway_client):
    """The gateway as a browser sees it through a port forward.

    VS Code and ``ssh -L`` relay bytes unchanged, and they pick another local
    port whenever the remote one is already taken on the browser's machine, so
    the page's Host and Origin name a port the gateway never bound. Moving
    ``gateway.port`` off the port the client really reaches is that situation
    without the forwarder.
    """
    gateway, client = gateway_client
    browser_port = gateway.port
    gateway.port = browser_port + 1 if browser_port < 65535 else browser_port - 1
    return gateway, client, browser_port


async def test_a_page_reached_through_a_port_forward_signs_in(forwarded) -> None:
    """Refusing the forwarded origin answered every sign-in with 403 while the
    page reported an expired link, and each new link was refused the same way."""
    gateway, client, browser_port = forwarded
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": f"http://127.0.0.1:{browser_port}"},
    )
    assert resp.status == 200, await resp.text()


async def test_a_page_reached_through_a_port_forward_opens_its_socket(forwarded) -> None:
    """The page upgrades /rpc from the origin it signed in on, and the handshake
    passes the same check, so a sign-in alone would still leave it dead."""
    gateway, client, browser_port = forwarded
    origin = {"Origin": f"http://127.0.0.1:{browser_port}"}
    signed_in = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()}, headers=origin)
    assert signed_in.status == 200, await signed_in.text()

    async with client.ws_connect("/rpc", headers=origin) as ws:
        assert not ws.closed


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST", "127.0.0.2", "[::1]"])
async def test_a_page_reached_as_a_loopback_host_through_a_port_forward_signs_in(forwarded, host: str) -> None:
    """Each loopback spelling must pass when Host and Origin name the same forwarded port."""
    gateway, client, browser_port = forwarded
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": f"http://{host}:{browser_port}", "Host": f"{host}:{browser_port}"},
    )
    assert resp.status == 200, await resp.text()


async def test_a_page_on_another_local_port_is_refused(gateway_client) -> None:
    """Cookies and SameSite both ignore the port, so a page another local server
    shows (a dev server, a package's preview) gets this session cookie attached
    to whatever it sends here. Its origin is the one thing that gives it away,
    which is why a forwarded origin passes only when the page asks its own."""
    gateway, client = gateway_client
    elsewhere = gateway.port + 1 if gateway.port < 65535 else gateway.port - 1
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": f"http://127.0.0.1:{elsewhere}"},
    )
    assert resp.status == 403


@pytest.mark.parametrize(
    "host",
    [
        "rebind.example",
        "127.0.0.1.evil.example",
        "evil.localhost",
        "localhost.localdomain",
        "localhost.",
        "localhost.localdomain.",
        "127.0.0.1.",
        "10.1.2.3",
        "8.8.8.8",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "[::ffff:8.8.8.8]",
    ],
)
async def test_matching_origin_and_host_do_not_allow_other_names_or_addresses(gateway_client, host: str) -> None:
    """Matching headers cannot grant a name or address the browser sign-in policy refuses."""
    gateway, client = gateway_client
    rebound = f"{host}:{gateway.port}"
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": f"http://{rebound}", "Host": rebound},
    )
    assert resp.status == 403


@pytest.mark.parametrize(
    ("origin", "want"),
    [
        ("http://127.0.0.1:18792", True),
        ("http://localhost:18793", True),
        ("http://[::1]:18792", True),
        ("http://127.0.0.1", True),
        ("http://rebind.example:18792", False),
        ("http://127.0.0.1.evil.example", False),
        ("http://10.1.2.3:18792", False),
        ("http://[::1", False),
        ("null", False),
    ],
)
def test_the_loopback_rule_answers_each_name(origin: str, want: bool) -> None:
    """The rule asked directly, over spellings a request-level test would each need
    its own forward for: the IPv6 loopback, an origin with no port, a name that
    only begins like a loopback address, a private address, and an origin that
    does not parse."""
    from raven.rpc.transports.ws import _loopback_origin

    assert _loopback_origin(origin) is want


async def test_a_proxy_that_restates_the_gateways_origin_still_signs_in(gateway_client) -> None:
    """The container's nginx rewrites Origin to the gateway's own loopback origin
    and forwards ``Host: $host``, which carries no port. That pair has to keep
    working, and its cookie has to stay the ``raven_session_<page port>`` the
    proxy's auto-login hands out, or that login stops signing anyone in."""
    from raven.rpc.transports.ws import cookie_name

    gateway, client = gateway_client
    proxied = {"Origin": f"http://127.0.0.1:{gateway.port}", "Host": "127.0.0.1"}
    resp = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()}, headers=proxied)
    assert resp.status == 200, await resp.text()
    assert cookie_name(gateway.port) in resp.cookies

    assert (await client.get("/rpc", headers=proxied)).status not in (401, 403)


async def test_a_refused_sign_in_says_which_refusal_it_was(gateway_client) -> None:
    """The sign-in page shows the reader what the gateway answered, so the answer
    has to tell the refusals apart. Reporting a refused address as an expired
    link sent people to mint link after link, each refused the same way."""
    gateway, client = gateway_client
    foreign = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": "http://evil.example"},
    )
    spent = await client.post("/auth/exchange", json={"nonce": "never-minted"})

    assert foreign.status == spent.status == 403
    foreign_says, spent_says = await foreign.text(), await spent.text()
    assert "raven web" in spent_says, "a used or expired link has to name the command that mints a new one"
    assert "127.0.0.1" in foreign_says, "a refused address has to say which address works"
    assert "raven web" not in foreign_says, "a new link cannot fix an address that is refused"


@pytest.mark.parametrize("host", ["127.0.0.1:99999", "127.0.0.1:abc", "[::1"])
async def test_a_host_that_does_not_parse_is_refused_rather_than_raising(gateway_client, host: str) -> None:
    """The cookie's name is read from Host before any credential is checked, and
    each of these makes that read raise. A browser sends none of them; a client
    that does gets a refusal, not a 500."""
    _, client = gateway_client
    resp = await client.get("/rpc", headers={"Host": host})
    assert resp.status == 401


async def test_an_origin_that_does_not_parse_is_refused_rather_than_raising(gateway_client) -> None:
    """An Origin equal to its Host is what sends a request on to the loopback
    test, so an IPv6 bracket left open in both reaches a parse that raises."""
    gateway, client = gateway_client
    resp = await client.post(
        "/auth/exchange",
        json={"nonce": gateway.mint_nonce()},
        headers={"Origin": "http://[::1", "Host": "[::1"},
    )
    assert resp.status == 403


# ---------------------------------------------------------------------------
# /oauth/callback: unauthenticated by design, so it may not run script
# ---------------------------------------------------------------------------


async def test_the_oauth_callback_escapes_what_the_redirect_carried(gateway_client) -> None:
    """``error_description`` is chosen by the authorization server, which is the
    remote side of a connection the user merely once agreed to. Reflected
    unescaped, it would be script on the same origin as /rpc -- and this route
    is deliberately reachable without a session.

    The state has to be a *live* one: an unknown state short-circuits to a fixed
    "stale link" page that never looks at the query, so testing with one would
    pass without the escaping ever running.
    """
    import asyncio

    from raven.mcp import oauth as mcp_oauth

    _, client = gateway_client
    payload = "<script>alert(1)</script>"
    state = "live-state-for-escaping-test"
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    mcp_oauth._PENDING[state] = mcp_oauth._Pending("example-server", fut, "https://idp.example/authorize")
    try:
        resp = await client.get(
            "/oauth/callback",
            params={"state": state, "error": "denied", "error_description": payload},
        )
        body = await resp.text()
    finally:
        mcp_oauth._PENDING.pop(state, None)
        if fut.done():
            fut.exception()  # retrieved, so asyncio does not warn on GC
        else:
            fut.cancel()

    # "alert(1)" survives escaping, so it proves the description reached the
    # page -- without it, a handler that dropped the value entirely would look
    # just as safe as one that escaped it.
    assert "alert(1)" in body, "precondition: the description must reach the page at all"
    assert "<script>" not in body, "reflected script on the same origin as /rpc"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


async def test_the_oauth_callback_forbids_script_even_if_something_slips_through(gateway_client) -> None:
    """Escaping is the fix; the CSP is what makes a future escaping bug survivable."""
    _, client = gateway_client
    resp = await client.get("/oauth/callback", params={"state": "unknown"})
    csp = resp.headers.get("Content-Security-Policy", "")
    assert "sandbox" in csp
    assert "default-src 'none'" in csp
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"


# ---------------------------------------------------------------------------
# /file path policy
# ---------------------------------------------------------------------------


def _workspace_config(tmp_path: Path, *, restrict: bool):
    from raven.config.loader import load_config

    cfg = load_config()
    cfg.agents.defaults.workspace = str(tmp_path)
    cfg.tools.restrict_to_workspace = restrict
    return cfg


@pytest.mark.parametrize(
    "spelling",
    [
        "../../../../etc/passwd",
        "/etc/passwd",
        "sub/../../../../etc/passwd",
    ],
)
def test_restricted_mode_refuses_every_way_out_of_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    from raven.rpc import files as files_module

    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(tmp_path, restrict=True))
    with pytest.raises(PermissionError):
        resolve_readable(spelling)


def test_restricted_mode_refuses_a_symlink_that_points_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check has to land on where a path resolves, not on how it is spelled:
    the agent can write into its own workspace, so it can plant the symlink."""
    from raven.rpc import files as files_module

    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret")
    try:
        (tmp_path / "escape.txt").symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires an unavailable privilege")
        raise

    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(tmp_path, restrict=True))
    with pytest.raises(PermissionError):
        resolve_readable("escape.txt")


def test_raven_state_dir_is_refused_even_when_the_workspace_is_not_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``restrict_to_workspace`` defaults to off, because the agent is meant to
    read the project it was pointed at. Raven's own state directory is not
    project data: it holds provider credentials and serve.json, whose token
    mints nonces. Serving that to a page would hand a cookie holder the secret
    the cookie is deliberately not worth."""
    from raven.rpc import files as files_module

    home = tmp_path / "raven-home"
    (home / "nested").mkdir(parents=True)
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    (home / "nested" / "credentials.json").write_text("{}")
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(tmp_path, restrict=False))

    for target in (home / "serve.json", home / "nested" / "credentials.json"):
        with pytest.raises(PermissionError):
            resolve_readable(str(target))


def test_the_credential_store_is_refused_when_raven_home_points_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two state roots do not always agree, and both must be fenced.

    ``RAVEN_HOME`` moves serve.json and the tui runtime dir. It does not move
    the credential store: ``mcp_oauth._credentials_dir()`` hangs off
    ``get_config_path().parent``. Anchored on RAVEN_HOME alone, setting it left
    ~/.raven/credentials/mcp/<server>.json -- OAuth access and refresh tokens --
    as an ordinary path, served to any cookie holder with
    ``restrict_to_workspace`` off. Anchored on the data dir alone, serve.json
    would be the one exposed instead.
    """
    from raven.config import paths as paths_module
    from raven.rpc import files as files_module

    # The two roots, deliberately different -- which is the only state in which
    # a fence on one of them can be told apart from a fence on both.
    raven_home = tmp_path / "moved-home"
    (raven_home).mkdir()
    (raven_home / "serve.json").write_text(json.dumps({"token": "s3cret"}))

    data_dir = tmp_path / "instance"
    creds = data_dir / "credentials" / "mcp"
    creds.mkdir(parents=True)
    (creds / "github.json").write_text(json.dumps({"refresh_token": "r3fresh"}))

    monkeypatch.setenv("RAVEN_HOME", str(raven_home))
    monkeypatch.setattr(paths_module, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(tmp_path, restrict=False))

    for target in (raven_home / "serve.json", creds / "github.json"):
        with pytest.raises(PermissionError):
            resolve_readable(str(target))


def test_an_ordinary_file_outside_the_workspace_still_reads_when_unrestricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state-dir denial must not quietly become a workspace jail: with the
    restriction off, a project file elsewhere on disk is still viewable."""
    from raven.rpc import files as files_module

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven-home"))
    elsewhere = tmp_path.parent / "notes.md"
    elsewhere.write_text("# hi")
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(tmp_path, restrict=False))

    assert resolve_readable(str(elsewhere)) == elsewhere.resolve()


def test_the_default_workspace_is_exempt_from_the_state_dir_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default workspace lives AT ``~/.raven/workspace`` -- inside the state
    directory -- so the fence as first written denied every file the agent
    itself had produced. The secrets the fence exists for (config.json, oauth/,
    serve.json) are all siblings of the workspace, never inside it."""
    from raven.rpc import files as files_module

    home = tmp_path / "raven-home"
    ws = home / "workspace"
    ws.mkdir(parents=True)
    (ws / "report.md").write_text("# produced by the agent")
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(ws, restrict=False))

    assert resolve_readable(str(ws / "report.md")) == (ws / "report.md").resolve()
    with pytest.raises(PermissionError):
        resolve_readable(str(home / "serve.json"))


def test_the_turn_working_directory_is_exempt_from_the_state_dir_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn does not write in the workspace: agent home and the working
    directory were split apart, and a turn now runs in ``~/.raven/tmp/<channel>``
    -- a sibling of the workspace, inside the same state root. A carve-out for
    the workspace alone therefore denied every artifact a chat produced, which
    is the bug the workspace carve-out exists to prevent, one directory over.
    The secrets stay refused: they are siblings of this directory too."""
    from raven.rpc import files as files_module

    home = tmp_path / "raven-home"
    ws = home / "workspace"
    ws.mkdir(parents=True)
    workdir = home / "tmp" / "tui"
    workdir.mkdir(parents=True)
    (workdir / "report.md").write_text("# delivered by the agent")
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(ws, restrict=False))

    assert resolve_readable(str(workdir / "report.md")) == (workdir / "report.md").resolve()
    with pytest.raises(PermissionError):
        resolve_readable(str(home / "serve.json"))


def test_a_working_directory_root_that_contains_the_state_root_earns_no_exemption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exemption is for a subtree the state root contains, and the direction
    matters. A working-directory root that sits ABOVE raven's home -- reachable
    from any workspace whose parent holds it -- contains ``serve.json`` as well
    as the agent's own files, so reading it as a carve-out would serve the token
    that mints session nonces to any cookie holder. The same trap the workspace
    carve-out already guards against, one directory over."""
    from raven.rpc import files as files_module

    # `default_channel_root` of this workspace is `<tmp_path>/tmp`, and raven's
    # home is inside it -- the one layout where the containment runs backwards.
    home = tmp_path / "tmp" / "raven-home"
    home.mkdir(parents=True)
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    ws = tmp_path / "project"
    ws.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(ws, restrict=False))

    with pytest.raises(PermissionError):
        resolve_readable(str(home / "serve.json"))


def test_a_session_workdir_does_not_move_the_fence_off_agent_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/file`` resolves against the session's working directory when the page
    names a session. That directory anchors relative paths; it must not anchor
    the state-dir fence, whose exemptions are derived from agent home. Handed
    the working directory in that role, the fence exempted ``~/.raven/tmp/tui``
    and a sibling that does not exist, and refused every file the DAG runner
    writes under ``~/.raven/workspace/sessions/`` -- a sub-agent's report among
    them -- while the page had just drawn it as a delivery. The secrets stay
    refused under the same call."""
    from raven.rpc import files as files_module

    home = tmp_path / "raven-home"
    ws = home / "workspace"
    node_dir = ws / "sessions" / "tui" / "20260910_063841_52ef08" / "subagents" / "nodes"
    node_dir.mkdir(parents=True)
    report = node_dir / "research_step_v2.out.md"
    report.write_text("# delivered by a sub-agent")
    workdir = home / "tmp" / "tui"
    workdir.mkdir(parents=True)
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(ws, restrict=False))

    assert resolve_readable(str(report), workspace=workdir) == report.resolve()
    with pytest.raises(PermissionError):
        resolve_readable(str(home / "serve.json"), workspace=workdir)


def test_a_pinned_workdir_under_the_state_root_keeps_its_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A session can be pinned to a directory of its own. One that sits under
    raven's home but outside both derived exemptions is still where the agent
    writes for that session, so the viewer keeps serving it -- as it did while
    the working directory stood in for agent home. Pinning the session to the
    state root itself earns nothing: that directory holds ``serve.json``."""
    from raven.rpc import files as files_module

    home = tmp_path / "raven-home"
    ws = home / "workspace"
    ws.mkdir(parents=True)
    pinned = home / "projects" / "demo"
    pinned.mkdir(parents=True)
    (pinned / "notes.md").write_text("# written in the pinned directory")
    (home / "serve.json").write_text(json.dumps({"token": "s3cret"}))
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setattr(files_module, "load_config", lambda: _workspace_config(ws, restrict=False))

    assert resolve_readable(str(pinned / "notes.md"), workspace=pinned) == (pinned / "notes.md").resolve()
    with pytest.raises(PermissionError):
        resolve_readable(str(home / "serve.json"), workspace=home)


async def test_the_sign_in_cookie_outlives_the_browser_session(gateway_client) -> None:
    """Without a max-age this is a session cookie: closing the browser signs the
    user out of a gateway that never went anywhere, and the page then reports a
    sign-in failure for a service that is up. The server side is durable across
    restarts, so nothing but this bounds how long a tab stays signed in."""
    from raven.rpc.transports.ws import _COOKIE_MAX_AGE_S

    gateway, client = gateway_client
    resp = await client.post("/auth/exchange", json={"nonce": gateway.mint_nonce()})

    from raven.rpc.transports.ws import cookie_name

    morsel = resp.cookies[cookie_name(gateway.port)]
    assert int(morsel["max-age"]) == _COOKIE_MAX_AGE_S
    # Still the same hardening it had; the lifetime is the only thing added.
    assert morsel["httponly"]
    assert morsel["samesite"] == "Strict"


# ---------------------------------------------------------------------------
# each ws connection carries its own declared surface
# ---------------------------------------------------------------------------


async def test_each_ws_connection_keeps_its_own_declared_surface(gateway_client) -> None:
    """Two clients on one dispatcher: the page declares itself in system.hello,
    the other says nothing. What each connection's later frames observe is its
    own declaration -- the whole point of binding identity to the connection
    rather than the process."""
    from raven.rpc.connection import declared_surface
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.system import register_system_methods

    gateway, client = gateway_client
    dispatcher = Dispatcher()
    register_system_methods(dispatcher)

    async def probe(params: dict) -> dict:
        return {"surface": declared_surface()}

    dispatcher.register("test.surface", probe)
    gateway.dispatcher = dispatcher

    auth = {"X-Raven-Token": gateway.session_token}
    ws_page = await client.ws_connect("/rpc", headers=auth)
    ws_anon = await client.ws_connect("/rpc", headers=auth)
    try:
        await ws_page.send_json(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "system.hello",
                "params": {"client_version": "0.1.0", "surface": "page"},
            }
        )
        assert "result" in await ws_page.receive_json()
        await ws_anon.send_json(
            {"jsonrpc": "2.0", "id": 1, "method": "system.hello", "params": {"client_version": "0.1.0"}}
        )
        assert "result" in await ws_anon.receive_json()

        await ws_page.send_json({"jsonrpc": "2.0", "id": 2, "method": "test.surface", "params": {}})
        await ws_anon.send_json({"jsonrpc": "2.0", "id": 2, "method": "test.surface", "params": {}})
        assert (await ws_page.receive_json())["result"] == {"surface": "page"}
        assert (await ws_anon.receive_json())["result"] == {"surface": None}
    finally:
        await ws_page.close()
        await ws_anon.close()


async def test_a_rebuilt_asset_is_not_served_from_a_stale_browser_cache(tmp_path: Path) -> None:
    """Icons live at one unversioned path each, so a new drawing lands at the
    URL its predecessor is cached under.

    With no directive a browser guesses a lifetime from the last-modified date
    and keeps what it has: a provider logo replaced in the bundle went on
    rendering as the one it replaced. ``no-cache`` is not "do not store" -- the
    copy is kept and revalidated, so an unchanged file still costs a 304 and no
    bytes.
    """
    static = tmp_path / "dist"
    (static / "assets" / "providers").mkdir(parents=True)
    (static / "index.html").write_text("<html>", encoding="utf-8")
    (static / "assets" / "providers" / "acme.svg").write_text("<svg/>", encoding="utf-8")

    client = TestClient(TestServer(build_app(WsGateway(), static)))
    await client.start_server()
    try:
        asset = await client.get("/assets/providers/acme.svg")
        assert asset.status == 200
        assert asset.headers["Cache-Control"] == "no-cache"

        etag = asset.headers.get("ETag")
        assert etag, "revalidation needs something to revalidate against"
        again = await client.get("/assets/providers/acme.svg", headers={"If-None-Match": etag})
        assert again.status == 304, "an unchanged asset must still cost no bytes"

        # The page beside them carries the same directive: the shape users run.
        assert (await client.get("/")).headers["Cache-Control"] == "no-cache"
    finally:
        await client.close()


async def test_a_rebuilt_page_is_not_served_from_a_stale_browser_cache(tmp_path: Path) -> None:
    """The page has the assets' problem, and a worse case of it.

    The sign-in page at ``/auth`` ends by navigating the tab to ``/``, and a
    browser answers that navigation from a copy it still guesses fresh -- a
    lifetime read off the last-modified date, hours long for a build that was
    days old when the tab first loaded it. So a rebuilt page kept opening as
    the build before it until a hard reload. Holds with no assets directory at
    all: the directive is the page's own, not a side effect of the assets mount.
    """
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<html>", encoding="utf-8")

    client = TestClient(TestServer(build_app(WsGateway(), static)))
    await client.start_server()
    try:
        page = await client.get("/")
        assert page.status == 200
        assert page.headers["Cache-Control"] == "no-cache"

        etag = page.headers.get("ETag")
        assert etag, "revalidation needs something to revalidate against"
        again = await client.get("/", headers={"If-None-Match": etag})
        assert again.status == 304, "an unchanged page must still cost no bytes"
        assert again.headers["Cache-Control"] == "no-cache", "a 304 must carry the directive too"
    finally:
        await client.close()


async def test_the_page_goes_out_gzipped_where_the_build_left_a_copy(tmp_path: Path) -> None:
    """ui-web/build.py writes ``index.html.gz`` beside the page, and aiohttp's
    FileResponse sends it to a client that accepts gzip: the page is a few
    megabytes of inlined script and stylesheet, about a quarter of that packed.
    Nothing in the route names the copy, so this is what holds the route to a
    FileResponse; a response built from the page's bytes would quietly send
    the whole page again. A client that does not accept gzip still gets the page.
    """
    static = tmp_path / "dist"
    static.mkdir()
    html = b"<html>" + b"x" * 4096 + b"</html>"
    (static / "index.html").write_bytes(html)
    (static / "index.html.gz").write_bytes(gzip.compress(html, mtime=0))

    client = TestClient(TestServer(build_app(WsGateway(), static)), auto_decompress=False)
    await client.start_server()
    try:
        packed = await client.get("/", headers={"Accept-Encoding": "gzip, deflate, br"})
        assert packed.status == 200
        assert packed.headers.get("Content-Encoding") == "gzip"
        assert "Accept-Encoding" in packed.headers.get("Vary", "")
        assert packed.headers["Cache-Control"] == "no-cache"
        assert gzip.decompress(await packed.read()) == html

        plain = await client.get("/", headers={"Accept-Encoding": "identity"})
        assert "Content-Encoding" not in plain.headers
        assert await plain.read() == html
    finally:
        await client.close()


class _EchoSize:
    """Answers with the length of what arrived, so the assertion is about the
    payload surviving the transport whole rather than about any one method."""

    async def dispatch(self, frame: dict) -> dict:
        return {
            "jsonrpc": "2.0",
            "id": frame["id"],
            "result": {"bytes": len(frame["params"]["filler"])},
        }


async def test_the_socket_carries_a_frame_larger_than_aiohttp_would_allow_by_default(
    gateway_client,
) -> None:
    """An attachment rides as base64 inside one JSON-RPC frame.

    aiohttp defaults ``max_msg_size`` to 4 MiB, which capped uploads at roughly
    3 MB of file while ``fs.upload`` advertised 25 MB -- and capped them by
    closing the socket, so the page saw a reconnect and every other in-flight
    call on that connection died with it. The frame below clears that default
    and must come back answered, not disconnected.
    """
    gateway, client = gateway_client
    gateway.dispatcher = _EchoSize()
    filler = 5 * 1024 * 1024

    async with client.ws_connect("/rpc", headers={"X-Raven-Token": gateway.session_token}) as ws:
        await ws.send_str(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "system.ping", "params": {"filler": "x" * filler}})
        )
        answer = await ws.receive_json(timeout=30)

    assert answer["result"]["bytes"] == filler


def test_the_frame_ceiling_can_carry_the_largest_upload_the_method_accepts() -> None:
    """The two limits are one limit, and this is what keeps them that way.

    Sized arithmetically rather than by building a maximal payload: the envelope
    is what has to fit around a maximal base64 body, and materialising one to
    learn its length would cost the suite a second to answer a question about
    two integers.
    """
    from raven.rpc.files import MAX_UPLOAD_BYTES, frame_ceiling_for_upload

    envelope = len(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2**53,
                "method": "fs.upload",
                "params": {"name": "x" * 255, "content_b64": "", "session": "tui:" + "x" * 64},
            }
        )
    )
    body = -(-MAX_UPLOAD_BYTES // 3) * 4

    assert envelope + body <= frame_ceiling_for_upload(), (
        "a maximal upload must fit the frame the transport accepts, or the socket closes before fs.upload can refuse it"
    )


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_a_page_behind_its_sources_says_so_on_the_document_alone(tmp_path: Path, method: str) -> None:
    """The page reads this through its HEAD probe of ``/`` -- the terminal has
    already been told, but `raven web` detaches it, so the page is where both
    launch paths can show it. The header is the caller's judgement, asked per
    response so a rebuild takes it away without a restart, and it never lands
    on an asset."""
    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>", encoding="utf-8")
    (static / "assets" / "raven.svg").write_text("<svg/>", encoding="utf-8")
    behind = True

    client = TestClient(TestServer(build_app(WsGateway(), static, page_behind=lambda: behind)))
    await client.start_server()
    try:
        page = await client.request(method, "/")
        assert page.status == 200
        assert page.headers["X-Raven-Page-Behind"] == "sources"
        assert "X-Raven-Page-Behind" not in (await client.get("/assets/raven.svg")).headers

        behind = False
        assert "X-Raven-Page-Behind" not in (await client.request(method, "/")).headers
    finally:
        await client.close()


async def test_a_page_with_no_judgement_of_its_sources_says_nothing(tmp_path: Path) -> None:
    """The wheel's copy has no sources beside it to be behind, and a caller
    that passes no judgement gets the header nowhere."""
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<html>", encoding="utf-8")

    client = TestClient(TestServer(build_app(WsGateway(), static)))
    await client.start_server()
    try:
        assert "X-Raven-Page-Behind" not in (await client.get("/")).headers
    finally:
        await client.close()


async def test_stopping_the_server_closes_an_open_page_instead_of_waiting_on_it() -> None:
    """aiohttp's cleanup waits for live handlers rather than closing websockets,
    so a tab left open held the whole process up for most of a minute after it
    was told to stop. A page-started upgrade cannot begin installing until this
    process exits, so that minute was dead air on the reader's screen."""
    import asyncio

    from aiohttp import WSCloseCode, WSMsgType

    gateway = WsGateway()
    server = TestServer(build_app(gateway, None))
    client = TestClient(server)
    await client.start_server()
    gateway.port = server.port
    ws = await client.ws_connect("/rpc", headers={"X-Raven-Token": gateway.session_token})
    # Reading already when the server stops, as a page always is: the close
    # handshake needs the client to answer, and a client that only starts
    # reading afterwards sees the transport drop (1006) instead of the close.
    reading = asyncio.ensure_future(ws.receive())
    try:
        await asyncio.wait_for(server.close(), timeout=5)
        message = await asyncio.wait_for(reading, timeout=5)
    finally:
        reading.cancel()
        await client.close()

    assert message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED)
    assert ws.close_code == WSCloseCode.GOING_AWAY


async def test_a_socket_that_will_not_close_does_not_stop_the_others() -> None:
    """One tab whose socket errors on close must not keep the rest open, and is
    forgotten rather than retried on every later broadcast."""

    class Socket:
        def __init__(self, fails: bool) -> None:
            self.fails, self.closed_with = fails, None

        async def close(self, *, code, message):
            if self.fails:
                raise ConnectionResetError("peer went away")
            self.closed_with = code

    from aiohttp import WSCloseCode

    gateway = WsGateway()
    broken, fine = Socket(fails=True), Socket(fails=False)
    gateway._sockets.update({broken, fine})

    await gateway.close_all()

    assert fine.closed_with == WSCloseCode.GOING_AWAY
    assert broken not in gateway._sockets


# ---------------------------------------------------------------------------
# Imported Sessions
# ---------------------------------------------------------------------------


async def test_file_refuses_a_path_an_imported_transcript_names(gateway_client, tmp_path, monkeypatch) -> None:
    from raven.rpc.methods import console

    gateway, client = gateway_client
    roots: list[str] = []
    real_root = console._workspace_root
    monkeypatch.setattr(console, "_workspace_root", lambda loop, key: roots.append(key) or real_root(loop, key))
    gateway.agent_loop_factory = lambda: None
    target = tmp_path / "here.txt"
    target.write_text("this machine's file", encoding="utf-8")
    token = {"X-Raven-Token": gateway.session_token}
    refused = await client.get("/file", params={"path": str(target), "session": "imported:" + "a" * 32}, headers=token)
    assert refused.status == 404
    assert roots == []
    await client.get("/file", params={"path": str(target), "session": "tui:x"}, headers=token)
    assert roots == ["tui:x"], "an ordinary session still resolves its own root"


async def test_the_app_sweeps_import_staging_and_stops_the_runner(tmp_path, monkeypatch) -> None:
    import os
    import time

    from raven.trajectory import imported

    root = imported.imports_root()
    stale = root / imported.STAGING_DIR / "stale"
    stale.mkdir(parents=True)
    long_ago = time.time() - 2 * 24 * 3600
    os.utime(stale, (long_ago, long_ago))
    trash = root / f"{imported.TRASH_PREFIX}{'b' * 32}"
    trash.mkdir()
    stopped: list[float] = []
    monkeypatch.setattr(imported.RUNNER, "stop", lambda timeout: stopped.append(timeout) or True)

    gateway = WsGateway()
    client = TestClient(TestServer(build_app(gateway, None)))
    await client.start_server()
    try:
        assert not stale.exists() and not trash.exists()
    finally:
        await client.close()
    assert stopped == [30]


async def test_disconnecting_mid_large_response_leaves_no_unretrieved_task_exception(
    gateway_client, monkeypatch
) -> None:
    """Client disconnect during a >4 KiB WS response must not leak an unretrieved
    aiohttp writer task exception (`ClientConnectionResetError: Cannot write to closing transport`)."""
    import asyncio
    import gc

    from aiohttp.web_protocol import RequestHandler

    from raven.rpc.dispatcher import Dispatcher

    gateway, client = gateway_client
    gateway.dispatcher = Dispatcher()
    big_payload = "x" * 65_536

    async def large_response(_params: dict) -> dict[str, str]:
        return {"blob": big_payload}

    gateway.dispatcher.register("test.large_response", large_response)
    in_flight = asyncio.Event()
    interrupted = asyncio.Event()
    writer_ready = asyncio.Event()
    drain_helper = RequestHandler._drain_helper

    loop = asyncio.get_running_loop()
    loop_errors: list[dict] = []
    prev_handler = loop.get_exception_handler()

    def capture_handler(cur_loop: asyncio.AbstractEventLoop, context: dict) -> None:
        loop_errors.append(context)
        if prev_handler is not None:
            prev_handler(cur_loop, context)

    loop.set_exception_handler(capture_handler)
    try:
        ws = await client.ws_connect(
            "/rpc",
            headers={"X-Raven-Token": gateway.session_token},
            compress=15,
        )
        assert ws.compress == 0, "Expected WS server to disable permessage-deflate compression"
        server_ws = next(iter(gateway._sockets))
        writer = server_ws._writer
        assert writer is not None
        monkeypatch.setattr(writer, "_limit", len(big_payload))
        write = writer.transport.write

        def write_then_pause(data: bytes) -> None:
            write(data)
            if len(data) >= len(big_payload) and not writer.protocol._paused:
                writer.protocol.pause_writing()

        async def blocked_drain(protocol: RequestHandler) -> None:
            if protocol is writer.protocol:
                in_flight.set()
                try:
                    await writer_ready.wait()
                except asyncio.CancelledError:
                    interrupted.set()
                    raise
            await drain_helper(protocol)

        monkeypatch.setattr(writer.transport, "write", write_then_pause)
        monkeypatch.setattr(RequestHandler, "_drain_helper", blocked_drain)
        await ws.send_json({"jsonrpc": "2.0", "id": 1, "method": "test.large_response", "params": {}})
        await asyncio.wait_for(in_flight.wait(), timeout=2.0)
        assert not interrupted.is_set()
        assert ws._response.connection is not None
        transport = ws._response.connection.transport
        assert transport is not None
        transport.abort()
        ws._response.close()
        await asyncio.wait_for(interrupted.wait(), timeout=2.0)
        gc.collect()
        await asyncio.sleep(0)
    finally:
        writer_ready.set()
        loop.set_exception_handler(prev_handler)

    assert loop_errors == [], f"Unexpected unretrieved asyncio loop errors: {loop_errors!r}"


async def test_broadcast_and_dispatch_skip_closed_sockets() -> None:
    """Already-closed sockets are skipped and pruned instead of calling send_* on a closing transport."""
    from raven.rpc.dispatcher import Dispatcher

    class ClosedSocket:
        closed = True

        def __init__(self) -> None:
            self.send_calls = 0

        async def send_str(self, _data: str) -> None:
            self.send_calls += 1

        async def send_bytes(self, _data: bytes) -> None:
            self.send_calls += 1

    gateway = WsGateway()
    gateway.dispatcher = Dispatcher()

    async def echo(params: dict) -> dict:
        return {"echo": params}

    gateway.dispatcher.register("test.echo", echo)

    text_ws = ClosedSocket()
    bin_ws = ClosedSocket()
    gateway._sockets.update({text_ws, bin_ws})
    await gateway.broadcast({"event": "ping"})
    assert text_ws.send_calls == 0
    assert bin_ws.send_calls == 0
    assert text_ws not in gateway._sockets
    assert bin_ws not in gateway._sockets

    gateway._sockets.add(bin_ws)
    await gateway.broadcast(b"\x01\x02")
    assert bin_ws.send_calls == 0
    assert bin_ws not in gateway._sockets

    dispatch_ws = ClosedSocket()
    await gateway._dispatch_one(dispatch_ws, {"jsonrpc": "2.0", "id": 1, "method": "test.echo", "params": {"a": 1}})
    assert dispatch_ws.send_calls == 0


async def test_the_service_worker_is_served_at_the_root_scope(tmp_path: Path) -> None:
    """The page registers /sw.js from the root, so the gateway serves it there for the whole origin."""
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Raven</title>", encoding="utf-8")
    (static / "sw.js").write_text("self.addEventListener('fetch', () => {})", encoding="utf-8")
    async with TestClient(TestServer(build_app(WsGateway(), static))) as client:
        resp = await client.get("/sw.js")
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("text/javascript")
        assert resp.headers["Service-Worker-Allowed"] == "/"
        assert "no-cache" in resp.headers["Cache-Control"]
        assert "fetch" in await resp.text()


async def test_the_rune_bundle_serves_its_pwa_files_without_stale_caching(tmp_path: Path) -> None:
    """The Rune bundle keeps its page, manifest, worker and assets at root paths.

    Every one of them is answered with ``no-cache`` so a rebuilt bundle is
    revalidated instead of guessed fresh, and the worker keeps its root scope
    even though the static bundle is mounted at ``/``.
    """
    static = tmp_path / "web"
    (static / "pwa").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>Raven</title>", encoding="utf-8")
    (static / "app.js").write_text("export default async () => {};", encoding="utf-8")
    (static / "app_bg.wasm").write_bytes(b"\0asm")
    (static / "sw.js").write_text("self.addEventListener('fetch', () => {})", encoding="utf-8")
    (static / "manifest.webmanifest").write_text('{"name": "Raven"}', encoding="utf-8")
    (static / "pwa" / "icon-192.png").write_bytes(b"\x89PNG\r\n")

    async with TestClient(TestServer(build_app(WsGateway(), static))) as client:
        page = await client.get("/")
        assert page.status == 200
        assert page.headers["Cache-Control"] == "no-cache"

        for path, content_type in [
            ("/app.js", "javascript"),
            ("/app_bg.wasm", "application/wasm"),
            ("/manifest.webmanifest", "application/manifest+json"),
            ("/pwa/icon-192.png", "image/png"),
        ]:
            resp = await client.get(path)
            assert resp.status == 200, path
            assert content_type in resp.headers["Content-Type"], path
            assert resp.headers["Cache-Control"] == "no-cache", path

        worker = await client.get("/sw.js")
        assert worker.status == 200
        assert worker.headers["Content-Type"].startswith("text/javascript")
        assert worker.headers["Service-Worker-Allowed"] == "/"
        assert "no-cache" in worker.headers["Cache-Control"]

        (static / "app.js").write_text("export default async () => { const v = 2 };", encoding="utf-8")
        rebuilt = await client.get("/app.js")
        assert rebuilt.status == 200
        assert b"const v = 2" in await rebuilt.read()
        assert rebuilt.headers["Cache-Control"] == "no-cache"
