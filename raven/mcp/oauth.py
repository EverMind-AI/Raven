"""OAuth 2.1 for remote MCP servers — the three pieces the SDK leaves to us.

``mcp.client.auth.OAuthClientProvider`` implements the whole spec-side flow
(RFC 9728 resource discovery, RFC 8414 AS metadata discovery, RFC 7591
dynamic client registration, PKCE, token refresh). What it delegates to the
host, and what this module provides:

- token/client persistence  -> :class:`FileTokenStorage`
  (``~/.raven/credentials/mcp/<server>.json``, 0600, atomic writes)
- opening the browser        -> :class:`_Flow` (also notifies the GUI over
  the ``oauth.pending`` / ``oauth.done`` events)
- receiving the redirect     -> a module-level pending map keyed by the
  OAuth ``state``; the gateway's ``/oauth/callback`` route (or the
  self-hosted fallback listener) calls :func:`resolve_callback`

The pending map and callback base are module-global on purpose: the loopback
redirect URL is a process-wide resource (``rpc.serve_control.SERVE`` follows the
same pattern). The ``state`` value is read from the authorization URL the SDK
hands to ``redirect_handler`` — the SDK generates it, we only correlate.

A server's config may also carry the discovery results themselves
(``MCPOAuthConfig``, filled in by a PlugHub install from the catalog entry). When
it does, :func:`provider_for` seeds them instead of fetching them, so the
browser opens without the RFC 9728/8414 round trips in front of it -- and with a
pre-registered ``client_id``, without the registration round trip either. An
endpoint the server answers as not being there is disarmed and the next connect
discovers; see :class:`_CatalogSeed` and :data:`NO_SEED_ENV`.

The consumer is :class:`~raven.mcp.manager.MCPConnectionManager`:
for a server configured ``auth="oauth"`` it builds a provider through
:func:`provider_for` and hands it to the transport as an ``httpx.Auth``, so the
SDK runs the browser flow *inside* the connect. A connect that still fails is
classified by :func:`is_auth_error` and parked as ``auth_required`` --
deliberately not retried, until an explicit ``connect()`` (``plug.auth``).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, urlparse

from loguru import logger

from raven.utils.atomic_io import atomic_update

OAUTH_FLOW_TIMEOUT = 900.0
"""How long a browser authorization may stay pending before the connect
fails into ``auth_required``.

Fifteen minutes rather than the SDK provider's five. The clock starts when the
browser opens, and a first authorization is not one click: the user may have no
account with the provider yet, may be signed out, may have to pick a workspace,
and may be reading the scope list. Five minutes expired *mid-consent* often
enough to be the ordinary outcome rather than the exceptional one, and what it
costs to be wrong in this direction is one parked connect nobody is waiting on."""

_CALLBACK_PATH = "/oauth/callback"


class OAuthWaitTimeoutError(Exception):
    """The user never completed the browser flow in time."""


class OAuthUnavailableError(Exception):
    """No callback endpoint could be provisioned for the redirect."""


# ── Callback endpoint (process-wide) ───────────────────────────────

_callback_base: str | None = None
_fallback_runner: Any = None
_callback_lock = asyncio.Lock()


class _Pending(NamedTuple):
    """One in-flight browser round-trip.

    ``url`` rides along because the authorization URL is otherwise reachable
    only by whoever received the ``oauth.pending`` event: an in-process caller
    that kicked the connect and now has to *tell someone* where to click (the
    agent's ``plugin`` tool) has no event stream to read.
    """

    server: str
    future: asyncio.Future
    url: str
    can_park: bool = True


_PENDING: dict[str, _Pending] = {}
"""OAuth ``state`` -> the pending round-trip it will resolve."""


def redirect_uri() -> str | None:
    return f"{_callback_base}{_CALLBACK_PATH}" if _callback_base else None


CALLBACK_PORT = int(os.environ.get("RAVEN_OAUTH_CALLBACK_PORT") or 18860)
"""First choice of loopback port for the OAuth redirect.

The redirect URI is part of the registration an authorization server stores, so
it has to survive restarts -- and it used to be the gateway's own port, which
does not: ``serve`` probes forward when its preferred port is taken, and the
browser then arrives at a redirect the registration does not hold, so the
authorization has to be re-registered and the user sits through it again.

A dedicated port, unrelated to whatever the page is served on, keeps one
registration valid for the life of the install. When it drifts anyway the
registration survives the drift and only an authorization-code flow pays for it
-- see ``_drop_drifted_registration``."""

CALLBACK_PORT_TRIES = 8
"""How many consecutive ports to try before giving up on a stable one.

A single fixed port is only stable until something else claims it, and then the
ephemeral fallback re-registers on every start -- the very bug the fixed port
exists to prevent, back again and now silent. This happened immediately: the
first port picked was already held by a long-running process on the author's
machine. Walking a short deterministic ladder instead means a collision costs
one re-registration rather than one per launch, because the port that answers
today answers tomorrow too."""


async def _ensure_callback_endpoint() -> str:
    """Return the redirect URI, self-hosting the loopback listener on first use.

    Every process does this -- gateway, TUI and CLI alike -- so the registered
    redirect is the same string whatever raven is running as.
    """
    global _callback_base, _fallback_runner
    if _callback_base:
        return f"{_callback_base}{_CALLBACK_PATH}"

    async with _callback_lock:
        # Re-checked inside the lock: two first-use connects run
        # concurrently (apply gathers its connect attempts), and the
        # loser would otherwise bind a second listener and register a
        # second redirect URI -- the exact port drift the fixed port
        # exists to prevent.
        if _callback_base:
            return f"{_callback_base}{_CALLBACK_PATH}"

        from aiohttp import web

        async def _handler(request: "web.Request") -> "web.Response":
            ok, html = resolve_callback(dict(request.query))
            return web.Response(
                text=html,
                content_type="text/html",
                status=200 if ok else 400,
                headers={"Content-Security-Policy": CALLBACK_CSP, "X-Content-Type-Options": "nosniff"},
            )

        app = web.Application()
        app.router.add_get(_CALLBACK_PATH, _handler)
        runner = web.AppRunner(app)
        await runner.setup()
        port = None
        for candidate in range(CALLBACK_PORT, CALLBACK_PORT + CALLBACK_PORT_TRIES):
            try:
                site = web.TCPSite(runner, "127.0.0.1", candidate)
                await site.start()
            except OSError:
                continue
            port = candidate
            if candidate != CALLBACK_PORT:
                # Worth saying: the ladder is deterministic, so this stays true on
                # the next launch -- but it explains the one re-authorization the
                # move costs, and names the port to free if that is unwanted.
                logger.info("MCP OAuth: callback port {} is taken; using {} instead", CALLBACK_PORT, candidate)
            break
        if port is None:
            # Every candidate is held. An ephemeral port still completes the flow
            # that is running now; it only costs this registration its stability,
            # which beats failing the authorization outright.
            logger.warning(
                "MCP OAuth: ports {}-{} are all taken; falling back to an ephemeral one, "
                "which will force a re-registration on every start until one frees up",
                CALLBACK_PORT,
                CALLBACK_PORT + CALLBACK_PORT_TRIES - 1,
            )
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001 — aiohttp has no public accessor
        _fallback_runner = runner
        _callback_base = f"http://127.0.0.1:{port}"
        logger.info("MCP OAuth: callback listener on {}", _callback_base)
        return f"{_callback_base}{_CALLBACK_PATH}"


def resolve_callback(query: dict[str, Any]) -> tuple[bool, str]:
    """Resolve a redirect hitting ``/oauth/callback``.

    Returns ``(matched, html_page)``. Unknown/consumed ``state`` values get
    a failure page — a one-shot future can never be redeemed twice.
    """
    state = str(query.get("state") or "")
    entry = _PENDING.pop(state, None)
    if entry is None:
        return False, _page(False, "This authorization link is stale or was already used.")
    server, fut = entry.server, entry.future
    if fut.done():
        return False, _page(False, "This authorization was already completed.")
    error = query.get("error")
    if error:
        desc = str(query.get("error_description") or error)
        fut.set_exception(OAuthWaitTimeoutError(f"authorization denied: {desc}"))
        return True, _page(False, f"Authorization was denied ({desc}). You can close this page.")
    code = str(query.get("code") or "")
    if not code:
        fut.set_exception(OAuthWaitTimeoutError("authorization response carried no code"))
        return True, _page(False, "The authorization response was malformed. You can close this page.")
    fut.set_result((code, state))
    return True, _page(True, f"Raven is now connected to {server}. You can close this page.")


# Every callback response carries this. The page is reachable without a session
# by design -- the browser arrives from the authorization server -- and it shares
# an origin with /rpc, so script running here would be script running against the
# agent runtime. Nothing on this page needs to execute, so nothing may.
CALLBACK_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def _page(ok: bool, message: str) -> str:
    """Render the callback result page.

    ``message`` reaches here from the redirect's query string on the failure
    path (``error_description`` is whatever the authorization server sent), so
    it is escaped rather than trusted: an unescaped value would be reflected
    HTML on the same origin as /rpc.
    """
    import html

    tone = "#7fbf6a" if ok else "#d96a5b"
    title = "Authorization complete" if ok else "Authorization failed"
    safe = html.escape(message)
    return (
        "<!doctype html><meta charset='utf-8'><title>Raven</title>"
        "<body style='display:flex;align-items:center;justify-content:center;height:96vh;"
        "background:#16150f;color:#f7f2e4;font:15px/1.6 -apple-system,sans-serif'>"
        f"<div style='text-align:center'><div style='font-size:34px;color:{tone}'>{'✓' if ok else '✕'}</div>"
        f"<h1 style='font-size:17px;margin:10px 0 6px'>{title}</h1>"
        f"<p style='color:#a39b82;max-width:26em'>{safe}</p></div>"
    )


# ── Token / client persistence ─────────────────────────────────────


def _credentials_dir() -> Path:
    from raven.config.paths import get_runtime_subdir

    d = get_runtime_subdir("credentials") / "mcp"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def credentials_path(server: str, *, scope: str | None = None) -> Path:
    """Where ``server``'s credential file lives.

    ``scope`` moves the file under ``<credentials>/<scope>/mcp/`` instead of the
    host's ``<credentials>/mcp/``. A playbook-carried server passes its playbook
    scope so that a carried ``sentry`` and the host's ``sentry`` -- the same name,
    possibly different services -- never share a token file.
    """
    from raven.utils.paths import safe_path_segment

    # One rule for every read and write: the name is a filename, never a path.
    # A playbook is distributed data, and ``../../mcp/host`` under a playbook
    # scope would otherwise resolve to the host's own token file.
    if not server or safe_path_segment(server) != server:
        raise ValueError(f"MCP server name {server!r} is not a safe path segment")
    if scope is None:
        return _credentials_dir() / f"{server}.json"
    from raven.config.paths import get_runtime_subdir

    d = get_runtime_subdir("credentials") / scope / "mcp"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / f"{server}.json"


def has_stored_tokens(server: str, *, scope: str | None = None) -> bool:
    """Whether a credential file for ``server`` holds an access token.

    A file read, never a request: callers ask this on every dispatch, and whether
    the token still works is the provider's business when it dials.
    """
    try:
        data = json.loads(credentials_path(server, scope=scope).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return False
    tokens = data.get("tokens") if isinstance(data, dict) else None
    return bool(isinstance(tokens, dict) and tokens.get("access_token"))


def delete_credentials(server: str, *, scope: str | None = None) -> None:
    from raven.utils.atomic_io import remove_with_lock

    remove_with_lock(credentials_path(server, scope=scope))


class FileTokenStorage:
    """``mcp.client.auth.TokenStorage`` backed by one JSON file per server.

    A stored registration outlives a moved callback port: it is the
    ``client_id`` half of the stored credential, and a refresh needs nothing
    else. Only an authorization-code flow cares about the redirect, and that is
    where the drift is acted on -- see the provider's
    ``_drop_drifted_registration``.
    """

    def __init__(self, server: str, redirect_uri: str, *, scope: str | None = None) -> None:
        self._path = credentials_path(server, scope=scope)
        self._redirect_uri = redirect_uri
        self._preregistered: Any = None

    def _parse(self, current: str | None) -> dict:
        # Empty is what _transact's 0600 anchor leaves before the first real
        # write lands: no credentials yet, not corruption worth a warning.
        if current is None or not current.strip():
            return {}
        try:
            return json.loads(current)
        except json.JSONDecodeError as e:
            logger.warning("MCP OAuth: unreadable credentials at {} ({})", self._path, e)
            return {}

    def _read(self) -> dict:
        try:
            return self._parse(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except OSError as e:
            logger.warning("MCP OAuth: unreadable credentials at {} ({})", self._path, e)
            return {}

    def _transact(self, mutate: Callable[[dict], dict | None]) -> None:
        """Locked read-modify-write; ``mutate`` returns None to skip the write.

        The lock covers the read too: tokens and client_info land from
        different tasks and processes, and an unlocked read-modify-write lets
        one field's save resurrect the other's stale value. A missing file is
        anchored at 0600 first -- atomic_update carries an existing target's
        mode onto the replacement, and a token file must never exist with the
        umask default.
        """
        if not self._path.exists():
            os.close(os.open(self._path, os.O_CREAT, 0o600))

        def _apply(current: str | None) -> tuple[str | None, bool]:
            data = mutate(self._parse(current))
            if data is None:
                return None, False
            return json.dumps(data, ensure_ascii=True, indent=2), True

        if atomic_update(self._path, _apply):
            os.chmod(self._path, 0o600)

    def _tokens_in(self, data: dict):
        from mcp.shared.auth import OAuthToken

        raw = data.get("tokens")
        if not raw:
            return None
        try:
            return OAuthToken.model_validate(raw)
        except Exception:  # noqa: BLE001 — corrupt tokens mean "not authorized", not a crash
            return None

    async def get_tokens(self):
        return self._tokens_in(self._read())

    async def get_credential(self):
        """Tokens, their deadline, and the client that minted them, from one read.

        Read together because they are one credential. A peer's refresh replaces
        the tokens and a peer's handoff replaces the client, and taking them from
        separate reads can land the tokens from after such a write beside the
        client from before it -- a pair the authorization server answers with
        ``invalid_grant``, which costs a browser for a credential that works.
        """
        data = self._read()
        return self._tokens_in(data), self._expiry_in(data), self._client_in(data)

    async def set_tokens(self, tokens) -> None:
        payload = tokens.model_dump(mode="json", exclude_none=True)
        expires_in = getattr(tokens, "expires_in", None)

        def _store(data: dict) -> dict:
            data["tokens"] = payload
            # ``expires_in`` is relative to the moment the token was minted, and
            # that moment dies with the process: the SDK restores the tokens on the
            # next start but not their expiry, treats "no expiry" as "still valid",
            # and rides the stale access token into a 401 -- whose handler is a full
            # browser authorization, not the silent refresh the stored
            # refresh_token was for. Anchor the deadline so provider_for can seed
            # it back (see stored_token_expiry).
            # Written even when there is no deadline, as an explicit null. The
            # key's presence is what separates "this build stored these tokens
            # and the server stated no expiry" from "written before the anchor
            # existed, so their age is unknown" -- and those two have opposite
            # answers. Popping it collapsed them, and a server that omits
            # expires_in (legal, and usual for long-lived tokens) then read as
            # unknown-age on every single flow: refresh per request, and with a
            # rotating refresh token, a rotation per request.
            data["expires_at"] = time.time() + float(expires_in) if expires_in is not None else None
            return data

        self._transact(_store)

    def stored_token_expiry(self) -> float | None:
        """Absolute expiry of the stored tokens, for re-seeding the SDK."""
        return self._expiry_in(self._read())

    def _expiry_in(self, data: dict) -> float | None:
        """When the stored tokens die; ``None`` for "they do not".

        Three states, and the middle one only exists because the anchor was
        added after the file format:

        - ``expires_at`` holds a number: that instant.
        - the key is missing and there is a refresh_token: age unknown, so 1.0
          -- long expired, which makes the next request refresh rather than
          trust an access token that may be days old. Not 0.0: the SDK's
          ``is_token_valid`` tests ``not self.token_expiry_time``, so a falsy
          expiry reads as "no expiry, still valid" and the heal never fires.
          One-shot by construction: ``set_tokens`` always writes the key, so the
          refresh this triggers is also what retires the state.
        - the key holds null: this build stored these tokens and the server
          stated no expiry. They do not expire, and re-deciding that on every
          flow is what turned a one-time heal into a refresh per request.
        """
        tokens = data.get("tokens")
        if not tokens:
            return None
        if "expires_at" not in data:
            return 1.0 if tokens.get("refresh_token") else None
        expires_at = data["expires_at"]
        if expires_at is None:
            return None
        try:
            return float(expires_at)
        except (TypeError, ValueError):
            return None

    def use_preregistered_client(self, client_info) -> None:
        """Stand in for dynamic registration when the file holds none.

        A registration this storage never minted, so it is never written back:
        it is a catalog fact, and a copy on disk would outlive the entry that
        justified it.
        """
        self._preregistered = client_info

    def remember_metadata(self, asm: dict) -> None:
        """Keep the authorization-server document this server actually answered.

        The SDK only learns it during the discovery that follows a 401, and it
        keeps it in memory. A refresh, by contrast, runs *before* any discovery
        on a fresh process, so the SDK falls back to guessing ``<origin>/token``
        -- an address no real server answers (sentry replies 500 there, openseo
        404). Every restart's first refresh therefore failed at the wrong URL and
        fell through to a browser, which is the failure the surrounding code
        exists to prevent.

        Written rather than re-derived from config: a server that declares
        nothing has no other way to remember, and one that declares wrongly is
        corrected by what the server itself said.
        """

        def _store(data: dict) -> dict | None:
            if data.get("oauth_metadata") == asm:
                return None
            data["oauth_metadata"] = asm
            return data

        self._transact(_store)

    def remembered_metadata(self) -> dict | None:
        """The stored authorization-server document, for re-seeding the SDK."""
        asm = self._read().get("oauth_metadata")
        return asm if isinstance(asm, dict) and asm.get("token_endpoint") else None

    def forget_client_info(self) -> None:
        """Drop a stored registration that has just been superseded in memory.

        Used where a drifted registration hands off to the catalog-declared
        client: the tokens minted next belong to the declared client, and
        leaving the superseded one here would have the next process pair them
        with a ``client_id`` that did not mint them -- an ``invalid_grant`` on
        the first refresh after a restart. The declared client is not written in
        its place, for the reason ``use_preregistered_client`` gives: a copy
        here would outlive the catalog entry that justified it.
        """

        def _drop(data: dict) -> dict | None:
            if "client_info" not in data:
                return None
            data.pop("client_info", None)
            return data

        self._transact(_drop)

    def preregistered_client(self):
        """The catalog-declared client, if this storage was given one.

        Read where a drifted registration is finally dropped: this one is
        declared against the redirect in use, so it can run the browser flow the
        dropped one cannot, and using it skips a registration round trip.
        """
        return self._preregistered

    async def get_client_info(self):
        return self._client_in(self._read())

    def _client_in(self, data: dict):
        from mcp.shared.auth import OAuthClientInformationFull

        raw = data.get("client_info")
        if not raw:
            return self._preregistered
        try:
            info = OAuthClientInformationFull.model_validate(raw)
        except Exception:  # noqa: BLE001
            return self._preregistered
        return info

    async def set_client_info(self, client_info) -> None:
        payload = client_info.model_dump(mode="json", exclude_none=True)

        def _store(data: dict) -> dict:
            previous = (data.get("client_info") or {}).get("client_id")
            data["client_info"] = payload
            if previous and previous != payload.get("client_id"):
                # The tokens were minted for the client that just got replaced
                # and for no other, so nothing can spend them any more. Leaving
                # them is not merely untidy: the SDK writes the new registration
                # before the browser step, so an authorization the user
                # abandons would strand a token pair belonging to nobody, and
                # the next connect spends a round trip learning that.
                data.pop("tokens", None)
                data.pop("expires_at", None)
            return data

        self._transact(_store)

    def seed_disarmed(self, fingerprint: str) -> bool:
        """Whether these exact catalog facts already failed against this server."""
        return str(self._read().get("oauth_seed_stale") or "") == fingerprint

    def disarm_seed(self, fingerprint: str) -> None:
        """Record that these catalog facts do not work, so the next connect
        discovers instead of trusting them again.

        Keyed by fingerprint rather than a bare flag: a catalog that later
        corrects the entry must be believed, and only the facts that actually
        failed stay distrusted.
        """

        def _mark(data: dict) -> dict | None:
            if data.get("oauth_seed_stale") == fingerprint:
                return None
            data["oauth_seed_stale"] = fingerprint
            return data

        try:
            self._transact(_mark)
        except Exception as e:  # noqa: BLE001 — losing the marker costs the optimization, not the connect
            logger.warning("MCP OAuth: could not record a stale catalog seed at {}: {}", self._path, e)


# ── Browser flow ───────────────────────────────────────────────────


class _Flow:
    """redirect/callback handler pair for ONE connect attempt.

    ``interactive`` is whether a person asked for this connect *and is at this
    host's screen*. Only an explicit request from the local surface
    (``plug.install`` / ``plug.auth``) may take over the browser. Everything
    else -- the lazy connect every turn runs, a config reload, and the agent's
    ``plugin`` tool answering a request that arrived over a channel -- still
    mints the URL and publishes it, but leaves the opening to the user.
    """

    def __init__(
        self,
        server: str,
        notify: Callable[[str, dict], None] | None,
        *,
        interactive: bool = False,
        can_park: bool = True,
    ) -> None:
        self._server = server
        self._notify = notify
        self._interactive = interactive
        self._can_park = can_park
        self._state: str | None = None

    def _emit(self, event: str, payload: dict) -> None:
        if self._notify is None:
            return
        try:
            self._notify(event, payload)
        except Exception as e:  # noqa: BLE001 — a broken listener must not break the flow
            logger.warning("MCP OAuth: notify failed for '{}': {}", self._server, e)

    async def redirect(self, auth_url: str) -> None:
        state = parse_qs(urlparse(auth_url).query).get("state", [""])[0]
        if not state:
            raise OAuthUnavailableError("authorization URL carries no state parameter")
        # Register before the browser opens: the user can be faster than us.
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        _PENDING[state] = _Pending(self._server, fut, auth_url, self._can_park)
        self._state = state
        # The deadline travels with the invitation. A page that knows only "an
        # authorization is pending" cannot tell a flow still worth finishing
        # from one that expired, and shows the same thing for both.
        self._emit(
            "oauth.pending",
            {
                "server": self._server,
                "url": auth_url,
                "expires_in": OAUTH_FLOW_TIMEOUT,
                "interactive": self._interactive,
            },
        )
        if not self._interactive:
            # Nobody at this screen asked. Taking it for a third-party sign-in
            # the user did not initiate is disproportionate, and on a gateway the
            # host running this is not even the machine they are sitting at --
            # which holds for a request relayed through a turn too, however
            # deliberate the person on the far end was. The URL went out on the
            # event above; whoever is talking to them offers it, they choose.
            logger.info(
                "MCP OAuth: '{}' needs authorization; not opening a browser for a background connect",
                self._server,
            )
            return
        open_browser(self._server, auth_url)

    async def callback(self) -> Any:
        state = self._state
        if state is None or state not in _PENDING:
            raise OAuthUnavailableError("no pending authorization for this flow")
        if not self._can_park:
            # Not the same question as `interactive`. A background flow is
            # normally still worth waiting on -- the URL went out on
            # `oauth.pending`, an agent or a settings panel relays it, and the
            # click lands minutes later. `can_park` is False only where the
            # caller itself cannot outlive that: a batch pre-flight holding a
            # short-lived command. It used to wait the full flow timeout there,
            # stalling a playbook run 15 minutes per unauthorized server and
            # then degrading anyway, which is worse than degrading at once.
            _PENDING.pop(state, None)
            self._emit("oauth.done", {"server": self._server, "ok": False, "error": "auth_required"})
            raise OAuthWaitTimeoutError(f"'{self._server}' needs authorization, and this connect cannot wait for it")
        fut = _PENDING[state].future
        try:
            code, got_state = await asyncio.wait_for(fut, timeout=OAUTH_FLOW_TIMEOUT)
        except asyncio.TimeoutError as e:
            _PENDING.pop(state, None)
            self._emit("oauth.done", {"server": self._server, "ok": False, "error": "timeout"})
            raise OAuthWaitTimeoutError(
                f"authorization for '{self._server}' timed out after {OAUTH_FLOW_TIMEOUT:.0f}s"
            ) from e
        except OAuthWaitTimeoutError as e:
            self._emit("oauth.done", {"server": self._server, "ok": False, "error": str(e)})
            raise
        finally:
            # A wait that ends by cancellation -- the connect watchdog killing
            # a wedged attempt, a caller giving up on a parked one -- runs no
            # branch above, and the entry would sit in _PENDING forever: the
            # server keeps reporting parked, its dead link keeps being served,
            # and a late browser arrival reads "already completed" off a
            # cancelled future. Pop it unless a newer flow has replaced it.
            #
            # No ``oauth.done`` is emitted from this path on purpose: a
            # cancellation is the caller withdrawing or the watchdog giving up,
            # not an outcome the UI should announce, and the poller already
            # clears its prompt once ``pending_url`` returns None.
            entry = _PENDING.get(state)
            if entry is not None and entry.future is fut:
                _PENDING.pop(state, None)
        self._emit("oauth.done", {"server": self._server, "ok": True})
        from mcp.shared.auth import AuthorizationCodeResult

        return AuthorizationCodeResult(code=code, state=got_state)


def cancel_pending(server: str, *, reason: str = "superseded by a newer authorization attempt") -> None:
    """Invalidate any pending authorization for ``server``.

    Called when a new connect attempt supersedes a parked one (an explicit
    ``connect()`` on a server whose background attempt is waiting at the
    browser) and when the server is detached. The old link must stop being
    redeemable the moment a newer flow can be minted behind it: otherwise the
    first tab's success page completes an attempt whose epoch is already dead,
    its tokens land but its commit is dropped, and the newer attempt stays
    blocked on a callback that will never come.

    ``reason`` is what the parked waiter is told, and the two callers owe
    different answers. A short-lived host that never opened a browser -- a
    playbook pre-flight, one `raven agent -m` turn -- ends by detaching the
    server, and reporting that as a newer attempt sends the reader looking for
    a second flow that never existed.
    """
    for state in [s for s, entry in _PENDING.items() if entry.server == server]:
        fut = _PENDING.pop(state).future
        if not fut.done():
            fut.set_exception(OAuthWaitTimeoutError(reason))


def auth_wait_servers(*, parkable_only: bool = False) -> set[str]:
    """Names of servers currently parked at the browser-authorization step.

    Lets callers that kick a connect (plug.install) stop waiting as soon as
    the flow reaches the browser: from that point the connect blocks on the
    user, not on the network.

    ``parkable_only`` is for the one caller that grants a *waiting exemption* on
    the strength of this answer. "A flow is parked" and "this flow is allowed to
    be waited on" are different facts, and only the second earns extra time.
    """
    return {entry.server for entry in _PENDING.values() if entry.can_park or not parkable_only}


def pending_url(server: str) -> str | None:
    """The authorization URL ``server`` is currently parked on, if any.

    For an in-process caller that has to hand the link to a person -- the agent
    tool answering "connect asana" cannot wait for the click, so the URL is the
    whole content of its answer. Event consumers get the same string on
    ``oauth.pending``; this is the pull side of it.
    """
    return next((entry.url for entry in _PENDING.values() if entry.server == server), None)


def open_browser(server: str, auth_url: str) -> bool:
    """Hand one authorization URL to the browser on *this* host.

    Reached only from an interactive :class:`_Flow`, which is what keeps the
    decision to open in one place. Nothing else may call it: a caller holding a
    URL for someone who is not at this screen -- the agent's ``plugin`` tool --
    reports the link instead.
    """
    import webbrowser

    try:
        opened = webbrowser.open(auth_url)
    except Exception:  # noqa: BLE001 — headless hosts have no browser; the URL is still reported
        opened = False
    if not opened:
        logger.info("MCP OAuth: open this URL to authorize '{}': {}", server, auth_url)
    return opened


# ── Catalog-carried authorization-server facts ─────────────────────

NO_SEED_ENV = "RAVEN_MCP_OAUTH_NO_SEED"
"""Set to force live discovery for every server, ignoring catalog facts.

The escape hatch for a catalog entry that is wrong in a way raven cannot
detect -- an authorization endpoint that has moved fails in the browser, where
nothing on this side sees the error."""

_ASM_WELL_KNOWN = ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration")
_PRM_WELL_KNOWN = "/.well-known/oauth-protected-resource"
_ENDPOINT_ABSENT = (404, 405)
"""Statuses that say a seeded URL is not the endpoint the entry claims it is."""


class _CatalogSeed:
    """The discovery documents a server's config already carries.

    Holds them in the shape the SDK parses off the wire, so the flow that
    consumes them is the same flow either way: :meth:`answer` hands back the
    document instead of letting the request leave the machine. What is missing
    from the config is simply not answered and still gets fetched.
    """

    def __init__(
        self,
        *,
        fingerprint: str,
        asm: dict | None,
        prm: dict | None,
        client_info: Any,
        hosts: set[str],
        token: str,
        register: str,
    ) -> None:
        self.fingerprint = fingerprint
        self.asm = asm
        self.prm = prm
        self.client_info = client_info
        self._hosts = hosts
        self._token = token
        self._register = register

    def answer(self, request: Any) -> Any:
        """The canned response for a discovery request, or ``None`` to let it fly."""
        import httpx

        if request.method != "GET":
            return None
        # Host-checked: the resource_metadata URL in a WWW-Authenticate header is
        # the server's to choose, and a document about some other origin is not
        # the one this config describes.
        if (request.url.host or "") not in self._hosts:
            return None
        path = request.url.path or ""
        if self.asm is not None and any(marker in path for marker in _ASM_WELL_KNOWN):
            return httpx.Response(200, json=self.asm, request=request)
        if self.prm is not None and _PRM_WELL_KNOWN in path:
            return httpx.Response(200, json=self.prm, request=request)
        return None

    def rejected(self, request: Any, response: Any) -> bool:
        """Whether ``response`` is this server refusing a seeded endpoint.

        A refusal at the registration endpoint is always about the entry: the
        only request that ever goes there is a registration the seeded metadata
        pointed at. The token endpoint also carries every routine refresh, and a
        service that has expired or revoked a ``refresh_token`` answers ``400
        invalid_grant`` -- disarming on that would retire the seed over a dead
        token rather than a wrong fact, so only a status that says the endpoint
        itself is not there counts there.

        An authorization endpoint that has moved is not covered -- that error is
        rendered in the user's browser, not returned here.
        """
        if response is None or response.status_code < 400:
            return False
        url = str(request.url)
        if self._register and url == self._register:
            return True
        return bool(self._token) and url == self._token and response.status_code in _ENDPOINT_ABSENT


def declares_own_endpoints(cfg: Any) -> bool:
    """Whether ``cfg.oauth`` is a document this build would use as written.

    All three of issuer, authorization and token endpoint, because a partial
    document is not a document: the SDK's metadata model requires them, and
    guessing the rest is what discovery is for. :func:`_seed_for` is the caller
    that acts on it; anything that merely *reports* what a config declares has to
    ask the same question the same way, or it says "carries its own endpoints"
    about a server this build will run discovery for.
    """
    oauth = getattr(cfg, "oauth", None)
    return bool(
        str(getattr(oauth, "issuer", "") or "")
        and str(getattr(oauth, "authorization_endpoint", "") or "")
        and str(getattr(oauth, "token_endpoint", "") or "")
    )


def _seed_for(server: str, cfg: Any, uri: str, storage: FileTokenStorage) -> _CatalogSeed | None:
    """Read ``cfg.oauth`` into a seed, or return ``None`` to discover as usual."""
    if os.environ.get(NO_SEED_ENV, "").strip():
        return None
    if not declares_own_endpoints(cfg):
        return None
    oauth = cfg.oauth
    issuer = str(oauth.issuer or "")
    authorize = str(oauth.authorization_endpoint or "")
    token = str(oauth.token_endpoint or "")

    register = str(oauth.registration_endpoint or "")
    scopes = [str(s) for s in (oauth.scopes or [])]
    asm: dict[str, Any] = {
        "issuer": issuer,
        "authorization_endpoint": authorize,
        "token_endpoint": token,
        "response_types_supported": ["code"],
    }
    if register:
        asm["registration_endpoint"] = register
    if scopes:
        asm["scopes_supported"] = scopes

    fingerprint = _fingerprint(oauth)
    if storage.seed_disarmed(fingerprint):
        logger.info("MCP OAuth: '{}' has failed with these catalog endpoints before; discovering instead", server)
        return None

    prm = _seeded_prm(server, cfg, oauth, issuer, scopes)
    client_info = _preregistered_client(server, oauth, uri)

    from urllib.parse import urlsplit

    hosts = {urlsplit(cfg.url).hostname or "", urlsplit(issuer).hostname or ""}
    return _CatalogSeed(
        fingerprint=fingerprint,
        asm=asm,
        prm=prm,
        client_info=client_info,
        hosts=hosts,
        token=token,
        register=register,
    )


def _fingerprint(oauth: Any) -> str:
    import hashlib

    payload = json.dumps(oauth.model_dump(mode="json"), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _seeded_prm(server: str, cfg: Any, oauth: Any, issuer: str, scopes: list[str]) -> dict | None:
    """The RFC 9728 document to answer with, if the config's is safe to trust.

    Gated on the declared ``resource`` matching the audience the SDK would
    derive from the server URL on its own. A protected-resource document is the
    one discovery result whose staleness is *silent*: it fixes what audience the
    minted token is for, so a moved resource yields a token that looks fine and
    is rejected by every tool call. Refusing to move the audience keeps the
    worst a stale entry can do to a visible failure.
    """
    resource = str(getattr(oauth, "resource", "") or "")
    if not resource:
        return None
    try:
        from mcp.shared.auth_utils import resource_url_from_server_url
    except ImportError:  # pragma: no cover — SDK moved it; discovery still works
        return None
    canonical = resource_url_from_server_url(cfg.url)
    if resource.rstrip("/") != canonical.rstrip("/"):
        logger.info(
            "MCP OAuth: '{}' declares resource {} but its url canonicalizes to {}; fetching that document instead",
            server,
            resource,
            canonical,
        )
        return None
    prm: dict[str, Any] = {
        "resource": resource,
        "authorization_servers": [issuer],
        "bearer_methods_supported": ["header"],
    }
    if scopes:
        prm["scopes_supported"] = scopes
    return prm


def _preregistered_client(server: str, oauth: Any, uri: str) -> Any:
    """Build the declared client, or ``None`` to register dynamically.

    The redirect has to be the one raven is actually listening on. A registered
    client's redirect set is fixed at the service, and :data:`CALLBACK_PORT`
    walks a ladder when its first choice is taken -- so on the day the port
    moves, the pre-registered client would send the browser to a port nobody
    answers. Registering dynamically on the port in hand is the working
    alternative, and it costs one round trip.
    """
    client_id = str(getattr(oauth, "client_id", "") or "")
    if not client_id:
        return None
    declared = str(getattr(oauth, "redirect_uri", "") or "")
    if not declared:
        logger.warning(
            "MCP OAuth: '{}' declares a client_id but no redirect_uri; registering dynamically instead", server
        )
        return None
    if declared != uri:
        logger.info(
            "MCP OAuth: '{}' registered its client for {} but the callback is on {}; registering dynamically instead",
            server,
            declared,
            uri,
        )
        return None
    from mcp.shared.auth import OAuthClientInformationFull

    try:
        return OAuthClientInformationFull(
            client_id=client_id,
            redirect_uris=[declared],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",  # noqa: S106 — public client, not a secret
        )
    except Exception as e:  # noqa: BLE001 — an unusable declaration must not break the connect
        logger.warning(
            "MCP OAuth: '{}' declares an unusable client_id ({}); registering dynamically instead", server, e
        )
        return None


_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}
_REFRESH_WAIT = 5.0
"""How long a caller that cannot park waits for another provider's refresh
before giving up its server.

Sized to what is being waited for -- one POST to a token endpoint -- and to
nothing larger, because holding a dispatch behind somebody else's browser is the
worse failure. Past the bound the server is dropped for this dispatch rather
than refreshed unserialized: the holder may not have stored its replacement yet,
and two flows consuming one rotating token leaves a credential somebody has to
repair by hand. One turn without one optional server does not.
"""


@lru_cache(maxsize=4)
def _coordinated_provider_class(base: type) -> type:
    """``base`` with its token view refreshed from storage, and rotation serialized.

    The SDK loads the stored tokens once and keeps them in memory for the life of
    the provider. That is fine while a server has one provider, and this host has
    two: the connection manager holds one for its own connection, and a bridged
    dispatch needs another for the endpoint's upstream (the relay is transparent,
    so each downstream gets its own upstream session).

    Two providers on one stored credential race a rotating refresh token. Both
    load the same one; the first refresh stores the replacement and invalidates
    what the second still holds; the second gets ``invalid_grant`` and falls into
    browser authorization, which for a dispatch means losing the server.

    Two halves fix it, and only together. Re-reading storage on every flow means
    a provider never submits a token another one has already replaced. The lock
    closes the window where both read the same token before either stores its
    replacement -- and the waiter re-reads inside it, so it usually finds a valid
    access token and never refreshes at all.

    It also decides when a registration whose redirect has drifted is finally
    spent (:meth:`_drop_drifted_registration`), for the same reason: both are
    about not throwing away a credential that still works.
    """

    class CoordinatedOAuthClientProvider(base):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, server_name: str, can_park: bool = True, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._server_name = server_name
            self._can_park = can_park
            self._asm_noted: Any = None
            self._asm_from_catalog = False

        async def _adopt_stored_tokens(self) -> None:
            """This provider's view of the credential, brought level with the file.

            The first pass goes through the SDK's own ``initialize``: it loads the
            client registration as well as the tokens, and skipping it leaves
            ``can_refresh_token`` false, so an expired token is sent as-is instead
            of being refreshed. After that only the tokens can have moved.
            """
            if not self._initialized:
                await self._initialize()
                return
            tokens, expiry, client = await self.context.storage.get_credential()
            if tokens is not None:
                self.context.current_tokens = tokens
                # The deadline travels with the token, and it is read back from
                # the same anchor provider_for seeds at construction rather than
                # recomputed. ``update_token_expiry`` is ``now + expires_in``,
                # which is only true at the moment a token is minted: applied to
                # one read off disk it hands an hour-old access token a fresh
                # hour, and an expired credential then reads as valid. The
                # refresh branch never runs, the stale token 401s, and the
                # handler for that is a browser -- the silent refresh this whole
                # coordination exists to make possible, skipped.
                self.context.token_expiry_time = expiry
                # The client comes with them. A peer that hands authorization to
                # the declared client stores tokens minted under it while this
                # provider still holds the one it replaced, and spending the new
                # pair under the old client_id is `invalid_grant` -- a browser
                # for a credential that works. Tokens and client are one thing;
                # adopting half of it is the bug this whole class exists to stop.
                self.context.client_info = client

        def _drop_drifted_registration(self) -> None:
            """Forget a registration the current callback port has outlived.

            Called at one place only -- the 401 that starts an authorization --
            because that is the first and only moment the redirect matters. Up
            to there the registration is worth keeping: a refresh sends
            ``client_id`` and nothing else, so a moved port cannot spoil it. An
            authorization is the opposite: it sends the redirect raven is
            listening on right now, and against a client registered for a
            different one the server answers ``invalid_redirect_uri`` -- an
            error page where the user expected a login, with no way out but
            deleting the credential by hand.

            Deciding this at the entry to the flow instead does not work. "Will
            this turn into an authorization" is not knowable there: a token the
            anchor still calls valid can be revoked server-side, and that 401
            reaches authorization without any refresh being attempted.
            """
            info = self.context.client_info
            declared = self.context.client_metadata.redirect_uris
            if info is None or not declared:
                return
            ours = str(declared[0])
            if ours in [str(u) for u in info.redirect_uris or []]:
                return
            replacement = self.context.storage.preregistered_client()
            if replacement is not None:
                # Nothing else will overwrite the superseded registration on this
                # path: with a client already in hand the SDK skips registration,
                # so ``set_client_info`` never runs and the file would keep
                # naming a client that did not mint the tokens about to land.
                self.context.storage.forget_client_info()
            logger.info(
                "MCP OAuth: '{}' is registered for a callback that moved; {} on {}",
                self._server_name,
                "using the declared client" if replacement is not None else "registering again",
                ours,
            )
            self.context.client_info = replacement

        def _remember_metadata(self) -> None:
            """Persist what discovery taught this flow, so the next process can
            refresh without guessing.

            Called from ``_on_reply``, which runs on every response, rather than
            when the flow ends: httpx stops driving the generator once it has its
            final response, so a ``finally`` there runs whenever the object is
            collected -- which is not a time anything can depend on. Guarded by
            object identity, so steady-state requests cost one comparison.
            """
            # A server whose config declares its endpoints owns them there, and
            # nothing about this flow can tell the catalog's answer from the
            # server's: the seeded provider hands that same document back as the
            # discovery response, so even the object identity changes. Writing it
            # down would file a catalog fact as if the server had stated it, and
            # a catalog the server later refuses would then outlive its own
            # disarming -- `_seed_for` returning None on the next start while
            # this copy fed the rejected endpoint straight back in.
            #
            # So only servers with nothing declared record anything. When a
            # seed *is* disarmed, the next start has none, and that run's live
            # discovery is written down like any other.
            if self._asm_from_catalog:
                return
            asm = getattr(self.context, "oauth_metadata", None)
            if asm is None or asm is self._asm_noted:
                return
            try:
                self.context.storage.remember_metadata(asm.model_dump(mode="json", exclude_none=True))
                self._asm_noted = asm
            except Exception as e:  # noqa: BLE001 — a note for next time must not fail this connect
                logger.warning("MCP OAuth: could not record the endpoints for '{}': {}", self._server_name, e)

        def _on_reply(self, reply) -> None:  # type: ignore[no-untyped-def]
            """Watch the flow for the transitions the redirect starts mattering at.

            The SDK reaches ``_perform_authorization`` from exactly two places: a
            401, and a 403 whose ``WWW-Authenticate`` says ``insufficient_scope``.
            Both send the redirect raven listens on now, so both have to be told
            that a drifted registration is spent.

            They differ in what happens next, and only in how much it costs. The
            401 path passes the registration check, so clearing there earns a
            fresh client on the port in hand. The 403 step-up authorizes without
            passing it, so clearing there only exchanges the server's
            ``invalid_redirect_uri`` for a local "no client info" -- unless a
            catalog-declared client is available to hand over, which is aimed at
            the redirect in use and does recover. Measured against a loopback
            server, both outcomes match what the base branch did.

            A 403 without ``insufficient_scope`` is left alone: the SDK does not
            authorize on it, and clearing would leave this provider unable to
            refresh for the rest of its life.
            """
            self._remember_metadata()
            status = getattr(reply, "status_code", None)
            if status == 403:
                from mcp.client.auth.utils import extract_field_from_www_auth

                if extract_field_from_www_auth(reply, "error") != "insufficient_scope":
                    return
            elif status != 401:
                return
            self._drop_drifted_registration()

        async def async_auth_flow(self, request):  # type: ignore[no-untyped-def]
            await self._adopt_stored_tokens()
            if self.context.current_tokens is None or self.context.is_token_valid():
                # Nothing to rotate: either there is no credential yet, or the one
                # on disk still works. Taking the lock here would serialize every
                # ordinary request behind every other.
                inner = super().async_auth_flow(request)
                reply: Any = None
                try:
                    while True:
                        try:
                            outgoing = await inner.asend(reply)
                        except StopAsyncIteration:
                            return
                        reply = yield outgoing
                        self._on_reply(reply)
                finally:
                    await inner.aclose()
            lock = _REFRESH_LOCKS.setdefault(self._server_name, asyncio.Lock())
            held = False
            try:
                if self._can_park:
                    await lock.acquire()
                    held = True
                else:
                    try:
                        await asyncio.wait_for(lock.acquire(), timeout=_REFRESH_WAIT)
                    except asyncio.TimeoutError:
                        # Give up this server rather than refresh unserialized.
                        # Proceeding here was the whole bug in miniature: the
                        # holder may not have stored its replacement yet, so this
                        # flow would re-read the same token and consume it in
                        # parallel -- one of the two then gets `invalid_grant`,
                        # which is a credential the operator has to repair. A
                        # dispatch losing one optional server for this turn is
                        # the cheaper failure, and the next turn finds the
                        # refreshed token already on disk.
                        raise OAuthUnavailableError(
                            f"'{self._server_name}' is being re-authorized by another connection"
                        ) from None
                    held = True
                # Inside the lock, because whoever held it may have just stored a
                # replacement -- and then there is nothing left to refresh.
                await self._adopt_stored_tokens()
                inner = super().async_auth_flow(request)
                reply = None
                try:
                    while True:
                        try:
                            outgoing = await inner.asend(reply)
                        except StopAsyncIteration:
                            return
                        reply = yield outgoing
                        self._on_reply(reply)
                finally:
                    await inner.aclose()
            finally:
                if held:
                    lock.release()

    return CoordinatedOAuthClientProvider


@lru_cache(maxsize=1)
def _seeded_provider_class(base: type) -> type:
    """``base`` with the discovery requests answered from a :class:`_CatalogSeed`.

    A subclass rather than a reimplementation: the SDK's ``async_auth_flow``
    stays the single description of the OAuth flow, and this only decides which
    of the requests it yields actually reach the network. That is what keeps the
    fallback honest -- a document the seed does not carry, or a seed that gets
    disarmed, leaves the flow byte-for-byte the one that runs today.
    """

    class SeededOAuthClientProvider(base):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, seed: _CatalogSeed, on_rejected: Callable[[], None], **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._seed = seed
            self._on_rejected = on_rejected

        async def async_auth_flow(self, request):  # type: ignore[no-untyped-def]
            inner = super().async_auth_flow(request)
            reply: Any = None
            try:
                while True:
                    try:
                        outgoing = await inner.asend(reply)
                    except StopAsyncIteration:
                        return
                    canned = self._seed.answer(outgoing)
                    if canned is not None:
                        reply = canned
                        continue
                    reply = yield outgoing
                    if self._seed.rejected(outgoing, reply):
                        self._on_rejected()
            finally:
                await inner.aclose()

    return SeededOAuthClientProvider


async def provider_for(
    server: str,
    cfg: Any,
    notify: Callable[[str, dict], None] | None = None,
    *,
    interactive: bool = False,
    can_park: bool = True,
    scope: str | None = None,
):
    """Build the SDK's OAuth provider for one server (an ``httpx.Auth``).

    Async because a process without a gateway (TUI/CLI) self-hosts the
    loopback callback listener on first use — the redirect URI must be
    final before the provider is built (DCR registers it).

    ``interactive`` says a person asked for this connect, and is the only thing
    that permits opening a browser. It defaults to False so a path that forgets
    to pass it is quiet rather than intrusive.
    """
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata

    uri = redirect_uri() or await _ensure_callback_endpoint()
    flow = _Flow(server, notify, interactive=interactive, can_park=can_park)
    storage = FileTokenStorage(server, uri, scope=scope)
    seed = _seed_for(server, cfg, uri, storage)
    kwargs: dict[str, Any] = {}
    cls: Any = _coordinated_provider_class(OAuthClientProvider)
    if seed is not None:
        if seed.client_info is not None:
            storage.use_preregistered_client(seed.client_info)
        cls = _coordinated_provider_class(_seeded_provider_class(OAuthClientProvider))
        kwargs = {"seed": seed, "on_rejected": lambda: storage.disarm_seed(seed.fingerprint)}
    kwargs["server_name"] = server
    catalog_endpoints = seed is not None
    kwargs["can_park"] = can_park
    provider = cls(
        server_url=cfg.url,
        client_metadata=OAuthClientMetadata(
            client_name="Raven",
            redirect_uris=[uri],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",  # noqa: S106 — OAuth public-client mode, not a secret
        ),
        storage=storage,
        redirect_handler=flow.redirect,
        callback_handler=flow.callback,
        **kwargs,
    )
    # The SDK's _initialize() restores the tokens but not when they expire, and
    # is_token_valid() reads a missing expiry as "valid" -- so a restart never
    # refreshes, it 401s and re-authorizes in a browser instead. Seed the expiry
    # we anchored at set_tokens time and the refresh branch works across
    # restarts; authorization is then an install-time event, not a recurring one.
    # Seeded for the same reason as the expiry below: the SDK's initialize
    # restores neither, and a refresh runs before any discovery -- so without
    # this the first refresh of every process goes to a guessed token endpoint,
    # which no real server answers.
    #
    # The catalog wins when there is one. That is not a second source of truth:
    # ``_seeded_provider_class`` already answers the discovery request with this
    # exact document, so seeding it here only makes the refresh path agree with
    # the discovery path instead of guessing behind its back. Everything else
    # falls back to what the server itself last said.
    asm = seed.asm if seed is not None else storage.remembered_metadata()
    if asm is not None:
        try:
            from mcp.shared.auth import OAuthMetadata

            provider.context.oauth_metadata = OAuthMetadata.model_validate(asm)
            provider._asm_noted = provider.context.oauth_metadata
        except Exception as e:  # noqa: BLE001 — a stale note degrades to the old guess, not a failed connect
            logger.warning("MCP OAuth: endpoints for '{}' are unusable ({}); discovering instead", server, e)
    provider._asm_from_catalog = catalog_endpoints
    expiry = storage.stored_token_expiry()
    if expiry is not None:
        try:
            provider.context.token_expiry_time = expiry
        except AttributeError:  # pragma: no cover — SDK moved the field; refresh degrades, connect still works
            logger.warning("MCP OAuth: cannot seed token expiry for '{}'; SDK context changed shape", server)
    return provider


def is_auth_error(exc: BaseException) -> bool:
    """Whether a connect failure means "user must (re)authorize".

    Both HTTP stacks are checked: mcp 2.x's transports raise httpx2 errors,
    while raven's own OAuth responses still use httpx.
    """
    import httpx
    import httpx2
    from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError

    def check(e: BaseException, depth: int = 0) -> bool:
        if e is None or depth > 6:
            return False
        if isinstance(e, (OAuthFlowError, OAuthTokenError, OAuthRegistrationError, OAuthWaitTimeoutError)):
            return True
        if isinstance(e, (httpx.HTTPStatusError, httpx2.HTTPStatusError)) and e.response.status_code in (401, 403):
            return True
        if isinstance(e, BaseExceptionGroup):
            return any(check(sub, depth + 1) for sub in e.exceptions)
        return check(e.__cause__ or e.__context__, depth + 1)

    return check(exc)


__all__ = [
    "FileTokenStorage",
    "cancel_pending",
    "OAuthUnavailableError",
    "OAuthWaitTimeoutError",
    "credentials_path",
    "delete_credentials",
    "is_auth_error",
    "open_browser",
    "pending_url",
    "provider_for",
    "redirect_uri",
    "resolve_callback",
]
