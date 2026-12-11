"""aiohttp WebSocket + static transport for `raven serve`.

The launcher puts a one-time nonce or an explicitly requested persistent
login token in the fragment of ``/auth#...``. The fragment stays out of
the request line and access logs. The page POSTs it to ``/auth/exchange``
for an HttpOnly SameSite=Strict session cookie. The ``/rpc`` WebSocket upgrade and ``/files/*``
endpoints require that cookie (or an ``X-Raven-Token`` header for local
tooling), plus an Origin check when a browser sends one.

Multi-connection from day one (plan D3): every authenticated socket receives
all notification frames; request/response frames stay on the socket that sent
the request; concurrent-turn conflicts are already guarded by -32003.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import mimetypes
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, WSMsgType, web
from loguru import logger

from raven.security.hosts import is_loopback_ip

# Python's table does not name `application/wasm` on every platform, and a
# browser refuses to compile a module served as octet-stream.
mimetypes.add_type("application/wasm", ".wasm")

DEFAULT_PORT = 18792
_PORT_PROBE_SPAN = 20
# A sign-in nonce is a live credential until redeemed. The browser may be
# opened later from another device, while the durable session cookie remains
# the credential used after the one-time exchange.
_NONCE_TTL_S = 30 * 60.0
_DEV_ID = re.compile(r"[0-9a-f]{32}")


def dev_proof_key(token: str) -> bytes:
    """Scope developer authentication proofs apart from the shared token."""
    return hmac.digest(token.encode(), b"raven-web-dev-proof", "sha256")


# The page displays the gateway's refusal so the remedy matches the failure.
_AUTH_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Raven</title></head>
<body style="font-family:system-ui;display:grid;place-items:center;height:100vh;margin:0">
<p id="s">Signing in to Raven...</p>
<script>
(async () => {
  const s = document.getElementById('s');
  const nonce = location.hash.slice(1);
  history.replaceState(null, '', '/auth');
  if (!nonce) {
    s.textContent = 'No sign-in link here. Open Raven at /, or run raven web for a new sign-in link.';
    return;
  }
  let r;
  try {
    r = await fetch('/auth/exchange', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({nonce}),
    });
  } catch (e) {
    s.textContent = 'Raven did not answer. If it has stopped, start it with: raven web';
    return;
  }
  if (r.ok) { location.replace('/'); return; }
  const why = (await r.text()).trim();
  s.textContent = why || `Sign-in failed (HTTP ${r.status}). Run raven web for a new link.`;
})();
</script></body></html>"""

_REFUSED_ADDRESS = (
    "Raven signs in a page opened at 127.0.0.1 or localhost, and this page is somewhere else. "
    "Open the sign-in link at one of those addresses; reaching this machine through a port forward is fine."
)
_SPENT_LINK = "This sign-in link was already used or has expired. Run raven web for a new one."
_PERSISTENT_PREFIX = "web.v1."
_INVALID_LINK = "This persistent sign-in link is invalid. Run raven web --print-persistent-url on the host."

_COOKIE_BASE = "raven_session"


def cookie_name(port: int) -> str:
    """The session cookie's name for a gateway on `port`.

    The port has to be IN THE NAME because cookies are scoped to a host and
    ignore the port entirely: two `raven serve` instances on 127.0.0.1 both
    setting `raven_session` write the same jar entry, so whichever
    authenticated last owns it and the other one's page starts sending a value
    that gateway never minted.

    What that looks like from the outside is worse than a sign-out, because it
    is silent. A WebSocket is authorized once, when it connects, so the open
    page keeps streaming while every new HTTP request it makes is refused: the
    file viewer answers 401 and a delivery the agent has just written shows up
    on the shelf as lost. Naming the cookie for the port gives each instance
    its own jar entry, and a browser can hold as many as the user is running.
    """
    return f"{_COOKIE_BASE}_{port}"


def _loopback_origin(origin: str) -> bool:
    """Whether a browser origin names this machine: ``localhost`` or a loopback IP.

    Local aliases and trailing dots stay outside the browser sign-in policy,
    even though URL policies may allow them. An unclosed IPv6 bracket is a
    refusal too, rather than an error from ``urlsplit``.
    """
    try:
        hostname = urlsplit(origin).hostname
    except ValueError:
        return False
    return hostname is not None and (hostname == "localhost" or is_loopback_ip(hostname))


_COOKIE_MAX_AGE_S = 30 * 24 * 60 * 60
"""How long a browser keeps the session cookie.

Without a max-age this is a *session* cookie: it dies when the browser closes,
so quitting the browser signed the user out of a gateway that never went
anywhere. Thirty days is long enough that a person running raven daily never
meets the sign-in again, and short enough to be an expiry rather than a
permanent grant -- the server side is durable now (see
``serve_commands.adopt_stored_cookie``), so nothing else bounds this."""


class WsGateway:
    """Owns the session token, one-time nonces, and the live WS connection set."""

    def __init__(self) -> None:
        # Two credentials, deliberately not the same value.
        #
        # ``session_token`` is the shared secret. It mints nonces, and a holder
        # can issue itself durable credentials, so it never leaves the process
        # except into ~/.raven/serve.json (0600) for a relauncher to read.
        #
        # ``session_cookie`` is what the browser holds. Cookies ignore port
        # (RFC 6265 section 8.5), so anything the user's browser talks to on
        # another 127.0.0.1 port receives this value -- a Vite dev server, an
        # Electron app, a package's postinstall listener. Handing that a
        # revocable per-process session id costs an attacker one open browser;
        # handing it the shared secret would cost the nonce-minting endpoint too.
        #
        # RAVEN_SERVE_* seed both for local tooling, e2e tests, and the
        # `system.upgrade` relaunch, which must keep an open browser signed in.
        import os

        configured = os.environ.get("RAVEN_SERVE_TOKEN")
        self.session_token = configured or secrets.token_hex(32)
        self.session_cookie = os.environ.get("RAVEN_SERVE_COOKIE") or secrets.token_urlsafe(32)
        # A bookmarked URL must survive a restart without giving its holder
        # the shared secret that authorizes X-Raven-Token requests.
        self._login_token: str | None = None
        if configured and os.environ.get("RAVEN_SERVE_EPHEMERAL_KEY") != "1":
            digest = hmac.digest(configured.encode(), b"raven-web-login-v1", "sha256")
            self._login_token = _PERSISTENT_PREFIX + digest.hex()
        # Names this generation, not this credential. serve.json carries it
        # beside the token and /health reports it, so a launch probe can tell
        # the process that wrote a record from a later one the OS handed the
        # same pid to: a pid is recycled, this is not. It proves nothing on its
        # own -- the token it is compared against stays in serve.json (0600) --
        # and nothing is minted from it.
        self.boot_id = secrets.token_hex(16)
        self._nonces: dict[str, tuple[float, str | None]] = {}
        self._sockets: set[web.WebSocketResponse] = set()
        self.dispatcher: Any = None
        self.agent_loop_factory: Any = None
        self.a2a_handler: Any = None
        self.port: int = DEFAULT_PORT

    def mint_nonce(self, *, dev_instance: str | None = None) -> str:
        """Issue a one-time sign-in nonce, valid for :data:`_NONCE_TTL_S`.

        The TTL limits the window in which an unredeemed nonce can be used. It
        is longer than a local browser launch delay, while the exchanged cookie
        remains the credential used by the page afterward.
        """
        now = time.monotonic()
        self._nonces = {n: record for n, record in self._nonces.items() if record[0] > now}
        nonce = secrets.token_urlsafe(24)
        proof = (
            hmac.digest(dev_proof_key(self.session_token), f"x:{dev_instance}".encode(), "sha256").hex()
            if dev_instance
            else None
        )
        self._nonces[nonce] = now + _NONCE_TTL_S, proof
        return nonce

    def burn_nonce(self, nonce: str, *, dev_proof: str = "") -> bool:
        record = self._nonces.get(nonce)
        if record is None:
            return False
        expiry, expected = record
        if expected is not None and (not dev_proof.isascii() or not hmac.compare_digest(dev_proof, expected)):
            return False
        self._nonces.pop(nonce)
        return expiry > time.monotonic()

    # ---- send_frame sink for the RPC stack ---------------------------------

    async def broadcast(self, frame: dict[str, Any] | bytes) -> None:
        if not self._sockets:
            return
        # bytes go out as a binary WS message: a screencast frame is an image,
        # and base64-inside-JSON costs a third more wire and a decode per frame.
        if isinstance(frame, bytes | bytearray):
            for ws in list(self._sockets):
                if getattr(ws, "closed", False):
                    self._sockets.discard(ws)
                    continue
                try:
                    await ws.send_bytes(bytes(frame))
                except Exception:
                    self._sockets.discard(ws)
            return
        data = json.dumps(frame, ensure_ascii=False)
        for ws in list(self._sockets):
            if getattr(ws, "closed", False):
                self._sockets.discard(ws)
                continue
            try:
                await ws.send_str(data)
            except Exception:
                self._sockets.discard(ws)

    async def close_all(self, _app: object = None) -> None:
        """Close every open page socket; registered as the app's ``on_shutdown``.

        aiohttp's cleanup waits for live handlers rather than closing websockets
        itself, so an open tab held the whole process up for most of a minute
        after it was told to stop -- and a page-started upgrade cannot begin
        installing until this process has exited. Closed here, the page sees
        the drop at once and goes into its reconnect.
        """
        for ws in list(self._sockets):
            try:
                await ws.close(code=WSCloseCode.GOING_AWAY, message=b"server shutdown")
            except Exception:
                self._sockets.discard(ws)

    # ---- auth helpers -------------------------------------------------------

    def _authorized(self, request: web.Request) -> bool:
        """Either credential opens the authenticated surface.

        compare_digest on both: the timing difference is not practically
        reachable here, but a credential check that short-circuits on the
        first wrong byte is not worth keeping when the fix is free.
        """
        cookie = request.cookies.get(self._cookie_name(request))
        if cookie is not None and secrets.compare_digest(cookie, self.session_cookie):
            return True
        header = request.headers.get("X-Raven-Token")
        return header is not None and secrets.compare_digest(header, self.session_token)

    def _cookie_name(self, request: web.Request) -> str:
        """The session cookie's name, for the port the browser reached.

        That is the bound port unless a port forward picked another one, and two
        machines whose gateways both bound 18792 must not share one jar entry when
        one browser reaches them through different forwards. A Host with no port
        -- the container's nginx forwards ``$host`` -- keeps the bound port, which
        is the name that proxy's auto-login sets. So does a Host whose port does
        not parse: this is read before any credential is checked, so a raise here
        would answer an unauthenticated request with a 500 instead of a refusal.
        """
        try:
            port = urlsplit(f"//{request.headers.get('Host', '')}").port
        except ValueError:
            port = None
        return cookie_name(port or self.port)

    def _origin_ok(self, request: web.Request) -> bool:
        """Whether a browser request comes from this gateway's own page.

        Beyond the bound port's own origin (also what the container's nginx
        restates), a page may sit behind a port forward, which picks another
        local port whenever the remote one is taken; its origin then names a
        port this process never bound. It passes when it asks its own origin
        (Origin equals Host) on a loopback name. The first half refuses a page
        another local server shows: cookies and SameSite ignore the port, so
        that page's requests arrive carrying this session's cookie. The second
        refuses DNS rebinding, where a name resolving to 127.0.0.1 asks its own
        origin and the two agree.
        """
        origin = request.headers.get("Origin")
        if origin is None:
            return True
        if origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            return True
        host = request.headers.get("Host", "")
        return origin.lower() == f"http://{host.lower()}" and _loopback_origin(origin)

    # ---- handlers ------------------------------------------------------------

    async def handle_health(self, request: web.Request) -> web.Response:
        from raven.rpc.methods.system import SCHEMA_VERSION, SERVER_VERSION
        from raven.trajectory import policy as trajectory_policy

        response = web.json_response(
            {
                "ok": True,
                "service": "raven-serve",
                "boot_id": self.boot_id,
                "server_version": SERVER_VERSION,
                "schema_version": SCHEMA_VERSION,
                # Whether this process serves the trajectory view; on unless
                # the trajectory policy's source was replaced with one that is off.
                "trajectory_view": trajectory_policy.current().enabled(),
            }
        )
        challenge = request.headers.get("X-Raven-Dev-Challenge", "")
        if _DEV_ID.fullmatch(challenge):
            message = f"g:{self.boot_id}:{challenge}".encode()
            response.headers["X-Raven-Dev-Gateway-Proof"] = hmac.digest(
                dev_proof_key(self.session_token), message, "sha256"
            ).hex()
        return response

    async def handle_auth_page(self, request: web.Request) -> web.Response:
        # On a second visit the redirect skips the auth page's hash cleanup.
        # An explicit empty fragment keeps the browser from forwarding the
        # bookmarked credential to the app page.
        if self._authorized(request):
            return web.Response(status=302, headers={"Location": "/#", "Cache-Control": "no-store"})
        return web.Response(text=_AUTH_PAGE, content_type="text/html")

    async def handle_auth_exchange(self, request: web.Request) -> web.Response:
        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin", text=_REFUSED_ADDRESS)
        try:
            body = await request.json()
        except Exception:
            raise web.HTTPBadRequest(reason="expected JSON body") from None
        nonce = body.get("nonce") if isinstance(body, dict) else None
        token = body.get("token") if isinstance(body, dict) else None
        # A client already holding the shared secret may trade it for the
        # cookie directly (local tooling / e2e). Browsers post the fragment
        # in the existing "nonce" field for both kinds of link.
        token_ok = isinstance(token, str) and token.isascii() and secrets.compare_digest(token, self.session_token)
        if isinstance(nonce, str) and nonce.startswith(_PERSISTENT_PREFIX):
            link_ok = (
                self._login_token is not None and nonce.isascii() and secrets.compare_digest(nonce, self._login_token)
            )
            refusal = _INVALID_LINK
        else:
            link_ok = isinstance(nonce, str) and self.burn_nonce(
                nonce, dev_proof=request.headers.get("X-Raven-Dev-Exchange", "")
            )
            refusal = _SPENT_LINK
        if not (link_ok or token_ok):
            raise web.HTTPForbidden(reason="invalid sign-in credential", text=refusal)
        resp = web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.set_cookie(
            self._cookie_name(request),
            self.session_cookie,
            httponly=True,
            samesite="Strict",
            path="/",
            max_age=_COOKIE_MAX_AGE_S,
        )
        return resp

    async def handle_mint_nonce(self, request: web.Request) -> web.Response:
        """Issue a one-time nonce by default or a persistent link on request.

        Lets a relauncher (a second `raven serve --open` against an
        already-running gateway, or a desktop wrapper) bootstrap a new browser
        session without restarting the server. Requires the X-Raven-Token
        header; never cookie-callable, so a page script cannot mint nonces.
        """
        header = request.headers.get("X-Raven-Token")
        if header is None or not secrets.compare_digest(header, self.session_token):
            raise web.HTTPUnauthorized(reason="missing or invalid token")
        dev_instance = request.headers.get("X-Raven-Dev-Instance")
        if dev_instance is not None and not _DEV_ID.fullmatch(dev_instance):
            raise web.HTTPBadRequest(reason="invalid developer server identity")
        if request.headers.get("X-Raven-Persistent") == "1":
            if dev_instance is not None:
                raise web.HTTPBadRequest(reason="developer links must be single-use")
            if self._login_token is None:
                raise web.HTTPConflict(reason="persistent links require RAVEN_SERVE_TOKEN")
            payload = {"login_token": self._login_token}
        else:
            payload = {"nonce": self.mint_nonce(dev_instance=dev_instance)}
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def handle_file(self, request: web.Request) -> web.StreamResponse:
        """Serve one local file for the page's viewer.

        Every response is sandboxed by CSP. A file the agent produced can be
        HTML or SVG, and those are script carriers: served same-origin without
        this header, opening one would hand the page's own origin -- and with it
        the session cookie and the RPC socket -- to whatever the agent wrote.
        The sandbox directive gives the response an opaque origin instead, both
        in an iframe and in a tab the reader opened themselves.

        ``render=pdf`` asks for a PDF rendering of a slide deck instead of the
        deck's own bytes. The path goes through the same policy first; what is
        served afterwards is a file this gateway produced or the author's own
        published PDF, never a second path the page chose.
        ``render=thumb`` asks for the deck's first page as a PNG, for a tile
        that shows one picture of a delivered file; it takes the same road.
        """
        from raven.rpc.files import MAX_VIEW_BYTES, content_type_for, resolve_readable, sandbox_for
        from raven.trajectory.imported import is_imported_key

        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not self._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")
        raw = request.query.get("path", "")
        session_key = request.query.get("session", "")
        if is_imported_key(session_key):
            # A path an imported transcript names was written on another machine;
            # whatever answers to it here is not that file.
            raise web.HTTPNotFound()
        workspace = None
        if self.agent_loop_factory is not None and session_key:
            from raven.rpc.methods.console import _safe_loop, _workspace_root, viewer_root

            workspace = _workspace_root(_safe_loop(self.agent_loop_factory), session_key)
            if raw and not Path(raw).expanduser().is_absolute():
                # Which root the path belongs to is its own question: an upload
                # is relative to agent home and everything else to the session's
                # own directory (raven/rpc/methods/console.py's viewer_root).
                # Resolved before the fence below, which is then applied against
                # the root the path was actually written under.
                rel = Path(raw)
                workspace = viewer_root(workspace, rel)
                raw = str(workspace / rel)
            elif raw:
                # An upload named absolutely is still an upload, and agent home
                # is its root as it is for the relative spelling: the fence
                # below then admits it however the session is rooted.
                workspace = viewer_root(workspace, Path(raw).expanduser())
        try:
            path = resolve_readable(raw, workspace=workspace)
        except ValueError as exc:
            raise web.HTTPBadRequest(reason=str(exc)) from None
        except PermissionError as exc:
            raise web.HTTPForbidden(reason=str(exc)) from None
        except (FileNotFoundError, IsADirectoryError) as exc:
            raise web.HTTPNotFound(reason=str(exc)) from None
        except OSError as exc:
            raise web.HTTPBadRequest(reason=str(exc)) from None
        render = request.query.get("render")
        pages: int | None = None
        if render == "pdf":
            path = await self._rendered_pdf(path, workspace)
        elif render == "thumb":
            path = await self._rendered(path, workspace, thumb=True)
        elif render == "page":
            path, pages = await self._rendered_page(path, workspace, request.query.get("p"))
        if path.stat().st_size > MAX_VIEW_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_VIEW_BYTES, actual_size=path.stat().st_size)
        return web.FileResponse(
            path,
            headers={
                "Content-Type": content_type_for(path),
                "Content-Disposition": "inline",
                # The reader asked for this one view to run; the route does not
                # remember it, so the next request for the same file is read-only
                # again unless it asks too.
                "Content-Security-Policy": sandbox_for(path, run=request.query.get("run") == "1"),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                # How many pages there are to ask for, answered on the picture
                # of any one of them: the viewer asks for the first page and
                # learns from it how many more to draw, so one round trip both
                # proves the rendering works and sizes the rest of it.
                **({} if pages is None else {"X-Raven-Pdf-Pages": str(pages)}),
            },
        )

    async def _rendered_page(self, path: Path, workspace: Path | None, asked: str | None) -> tuple[Path, int]:
        """One page of a rendering as a PNG, and how many pages it has.

        The viewer draws a PDF as pictures of its pages rather than framing the
        document, because Safari does not draw a framed PDF served under the
        sandbox policy these files carry -- and that policy is what keeps an
        agent's document away from the page's cookie and socket, so it stays.

        The same three codes ``_rendered`` maps, plus 400 for a page number
        that is not one: a page past the end is the viewer asking for what it
        was told exists, which is this route's answer to get right rather than
        the reader's mistake to report.
        """
        from raven.rpc import pdf_preview

        if not pdf_preview.has_thumb(path):
            raise web.HTTPBadRequest(text=f"{path.suffix or path.name} cannot be rendered as a PDF")
        try:
            page = int(asked) if asked is not None else 1
        except ValueError:
            raise web.HTTPBadRequest(text=f"{asked!r} is not a page number") from None
        try:
            count = await pdf_preview.pages_of(path, workspace=workspace)
            if not 1 <= page <= count:
                raise web.HTTPBadRequest(text=f"{path.name} has {count} pages, not a page {page}")
            return await pdf_preview.page_png_for(path, page, workspace=workspace), count
        except pdf_preview.PdfPreviewUnavailableError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        except pdf_preview.PdfPreviewTimeoutError as exc:
            raise web.HTTPGatewayTimeout(text=str(exc)) from None
        except pdf_preview.PdfPreviewError as exc:
            raise web.HTTPInternalServerError(text=str(exc)) from None

    async def _rendered_pdf(self, path: Path, workspace: Path | None = None) -> Path:
        return await self._rendered(path, workspace)

    async def _rendered(self, path: Path, workspace: Path | None = None, *, thumb: bool = False) -> Path:
        """The rendering to serve for a deck (its PDF, or with ``thumb`` its first
        page as a PNG), or the HTTP error the page can show.

        The status codes are the page's only signal: 503 when the host has no
        LibreOffice, 504 when the render outran its budget, 500 when it ran and
        wrote nothing. Each carries its message as the plain-text body so the
        viewer can quote it beside the fallback note.

        ``workspace`` rides along because the render path takes a shortcut to the
        PDF published beside the deck, and that sibling has to face the fence this
        request admitted the deck with rather than the configured default.
        """
        from raven.rpc import pdf_preview

        if not (pdf_preview.has_thumb(path) if thumb else pdf_preview.is_renderable(path)):
            raise web.HTTPBadRequest(text=f"{path.suffix or path.name} cannot be rendered as a PDF")
        try:
            if thumb:
                return await pdf_preview.png_for(path)
            return await pdf_preview.pdf_for(path, workspace=workspace)
        except pdf_preview.PdfPreviewUnavailableError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        except pdf_preview.PdfPreviewTimeoutError as exc:
            raise web.HTTPGatewayTimeout(text=str(exc)) from None
        except pdf_preview.PdfPreviewError as exc:
            raise web.HTTPInternalServerError(text=str(exc)) from None

    async def handle_knowledge_file(self, request: web.Request) -> web.StreamResponse:
        """Serve the original upload behind a knowledge document.

        By document id rather than by path, and that is the point rather than a
        convenience. The blobs sit under raven's state directory, which
        ``resolve_readable`` refuses because that directory also holds provider
        credentials and ``serve.json``; an id means nothing the page sends
        names a location at all, so there is no fence to get wrong here.

        The headers come from the record's own filename, not from the blob: a
        blob is stored without a suffix, and both helpers read one. Asked about
        the blob they answer ``application/octet-stream`` and a sandbox with no
        ``allow-scripts`` -- which serves a PDF as a download, and renders it
        blank in the frame when it is served anyway.

        ``render=pdf`` answers with a PDF rendering for the office formats,
        through the same converter and cache the deck viewer uses. Its three
        status codes are the page's only signal, so they are passed through
        unchanged.
        """
        from raven.rpc import knowledge_preview
        from raven.rpc.files import MAX_VIEW_BYTES, content_type_for, sandbox_for

        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not self._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")

        try:
            record, blob = knowledge_preview.resolve(request.query.get("document", ""))
        except knowledge_preview.DocumentMissingError as exc:
            raise web.HTTPNotFound(reason=str(exc)) from None

        served = blob
        # The name the headers are decided from: the upload's own until a
        # rendering replaces it, and the rendering's after -- a converted PDF is
        # a real .pdf and gets the allow-scripts the browser's viewer needs.
        named = knowledge_preview.named(record)
        if request.query.get("render") == "pdf":
            if not knowledge_preview.is_renderable(record):
                raise web.HTTPBadRequest(text=f"{named.suffix or named.name} cannot be rendered as a PDF")
            served = await self._rendered_knowledge_pdf(record, blob)
            named = served

        if served.stat().st_size > MAX_VIEW_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_VIEW_BYTES, actual_size=served.stat().st_size)
        return web.FileResponse(
            served,
            headers={
                "Content-Type": content_type_for(named),
                "Content-Disposition": "inline",
                "Content-Security-Policy": sandbox_for(named),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    async def handle_knowledge_crop(self, request: web.Request) -> web.StreamResponse:
        """Serve the picture of where one chunk was cut from.

        Two ids and nothing else, for the same reason the route beside this one
        takes one: the crops sit under raven's state directory, and a request
        that names no location cannot be pointed at the rest of it. The manager
        validates the chunk id before it becomes a path segment and answers
        ``None`` for anything that is not a file it wrote.

        Cached, unlike the document route. A crop is immutable for the life of
        its chunk id -- the id is derived from the chunk's text, so text that
        changed is a different id and text that did not is the same picture --
        and a panel of thirty thumbnails refetching on every scroll is the
        whole cost of the feature paid again per glance.
        """
        from raven.rpc.methods.knowledge import knowledge_manager

        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not self._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")

        path = knowledge_manager().crop_path(request.query.get("document", ""), request.query.get("chunk", ""))
        if path is None:
            raise web.HTTPNotFound(reason="no crop for that chunk")
        return web.FileResponse(
            path,
            headers={
                "Content-Type": "image/webp",
                "Content-Disposition": "inline",
                # An image, and only ever an image: the sandbox is the strictest
                # one there is, because nothing here should ever be a document.
                "Content-Security-Policy": "sandbox; default-src 'none'; img-src data: blob:",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=86400, immutable",
            },
        )

    async def handle_knowledge_page(self, request: web.Request) -> web.StreamResponse:
        """Serve one page of a document as a picture.

        The panel beside a chunk list draws the file as a column of these and
        lays a translucent box over the region a chunk was cut from. That is
        what the browser's own PDF viewer cannot do: it is another document in
        another frame, with its own painting and its own idea of where it is
        scrolled to.

        An id and a page number, for the reason the two routes beside this one
        take ids: the renderings sit under raven's cache directory, and a
        request that names no location cannot be pointed at the rest of it.

        Cached like the crops and unlike the document: a page is immutable for
        the life of its document id, because the bytes behind an id never
        change -- re-uploading a file makes a new document.
        """
        from raven.rpc import knowledge_pages, knowledge_preview

        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not self._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")

        try:
            page = int(request.query.get("page", ""))
        except ValueError:
            raise web.HTTPBadRequest(reason="page must be a number") from None
        if page < 1:
            raise web.HTTPBadRequest(reason="page must be 1 or more")
        try:
            record, blob = knowledge_preview.resolve(request.query.get("document", ""))
        except knowledge_preview.DocumentMissingError as exc:
            raise web.HTTPNotFound(reason=str(exc)) from exc
        pdf = await knowledge_pages.pdf_of(record.id, blob, record.source)
        if pdf is None:
            raise web.HTTPNotFound(reason="this format has no pages")
        try:
            drawn = await knowledge_pages.image_for(record.id, pdf, page)
        except knowledge_pages.PagesUnavailableError as exc:
            raise web.HTTPNotFound(reason=str(exc)) from exc
        return web.FileResponse(
            drawn,
            headers={
                "Content-Type": "image/webp",
                "Content-Disposition": "inline",
                # An image, and only ever an image: the same strictest sandbox
                # the crop route serves under.
                "Content-Security-Policy": "sandbox; default-src 'none'; img-src data: blob:",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=86400, immutable",
            },
        )

    async def _rendered_knowledge_pdf(self, record: object, blob: Path) -> Path:
        """The PDF for one document, or the HTTP error the page can show.

        The same three codes ``_rendered_pdf`` maps, for the same reasons: 503
        when the host has no LibreOffice, 504 when the render outran its
        budget, 500 when it ran and wrote nothing. Each carries its message as
        the body so the viewer can quote it rather than showing an empty frame.
        """
        from raven.rpc import knowledge_preview, pdf_preview

        try:
            return await knowledge_preview.pdf_for(record, blob)  # type: ignore[arg-type]
        except pdf_preview.PdfPreviewUnavailableError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        except pdf_preview.PdfPreviewTimeoutError as exc:
            raise web.HTTPGatewayTimeout(text=str(exc)) from None
        except pdf_preview.PdfPreviewError as exc:
            raise web.HTTPInternalServerError(text=str(exc)) from None

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        # Imported here, like the viewer's own limits in `handle_file`: this
        # module is the transport and `raven.rpc.files` reaches the config and
        # the filesystem tools to answer what it answers.
        from raven.rpc.files import frame_ceiling_for_upload

        if not self._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not self._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")

        # Sized from the upload limit, not left at aiohttp's 4 MiB default: an
        # `fs.upload` rides as base64 inside one JSON-RPC frame, so the default
        # capped attachments at about 3 MB while the method advertised 25 MB --
        # and it capped them by killing the socket, which reached the page as a
        # reconnect rather than as a reason. Derived so that raising one limit
        # can never again leave the other behind.
        # Disable permessage-deflate: for frames >4 KiB aiohttp spawns an
        # unmonitored background compression task that leaks an unretrieved
        # ClientConnectionResetError if the client disconnects mid-send.
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=frame_ceiling_for_upload(), compress=False)
        await ws.prepare(request)
        self._sockets.add(ws)
        logger.info("serve: ws client connected ({} active)", len(self._sockets))
        # One connection, one identity scope: every dispatch task created below
        # snapshots this context, so a surface declared in this socket's
        # system.hello reaches this socket's turn.send and nobody else's.
        from raven.rpc import connection

        conn_token = connection.bind_connection()
        # ...and one way to reach this socket alone, for the frames that
        # interrupt a single conversation rather than stream to whoever is
        # subscribed (see connection.conversation_scoped).
        connection.set_frame_sink(lambda frame: self._send_one(ws, frame))
        pending: set[asyncio.Task] = set()
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    frame = json.loads(msg.data)
                except json.JSONDecodeError:
                    await ws.send_str(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": None,
                                "error": {"code": -32700, "message": "parse_error"},
                            }
                        )
                    )
                    continue
                task = asyncio.create_task(self._dispatch_one(ws, frame))
                pending.add(task)
                task.add_done_callback(pending.discard)
        finally:
            connection.unbind_connection(conn_token)
            self._sockets.discard(ws)
            for task in pending:
                task.cancel()
            logger.info("serve: ws client disconnected ({} active)", len(self._sockets))
        return ws

    async def _send_one(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        """Send one frame to a single socket. Raises if that socket is gone --
        the caller decides whether to fall back to :meth:`broadcast`."""
        if ws.closed:
            raise ConnectionResetError("socket closed")
        await ws.send_str(json.dumps(frame, ensure_ascii=False))

    async def _dispatch_one(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        response = await self.dispatcher.dispatch(frame)
        if frame.get("id") is None:
            return
        try:
            payload = json.dumps(response, ensure_ascii=False)
        except (TypeError, ValueError) as e:
            # A handler returned something JSON can't carry. Silently dropping
            # the frame leaves the client's call pending forever; answer with
            # an internal error instead.
            logger.warning("serve: response for '{}' not serializable: {}", frame.get("method"), e)
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": frame.get("id"),
                    "error": {"code": -32603, "message": "internal_error", "data": {"detail": str(e)}},
                }
            )
        if getattr(ws, "closed", False):
            return
        try:
            await ws.send_str(payload)
        except Exception as e:  # noqa: BLE001 — client gone mid-send; nothing to answer
            logger.debug("serve: response send for '{}' failed: {}", frame.get("method"), e)


async def handle_oauth_callback(request: web.Request) -> web.Response:
    """MCP OAuth loopback redirect. Unauthenticated by design: the browser
    arrives here from the authorization server, carrying only the one-shot
    ``state`` that raven itself minted seconds ago.

    Being unauthenticated *and* same-origin with /rpc is what makes the CSP
    mandatory rather than decorative: the authorization server chooses the
    redirect, so it chooses what lands in the query string, and this origin is
    the one the session cookie is attached to.
    """
    from raven.mcp.oauth import CALLBACK_CSP, resolve_callback

    matched, html = resolve_callback(dict(request.query))
    return web.Response(
        text=html,
        content_type="text/html",
        status=200 if matched else 400,
        headers={
            "Content-Security-Policy": CALLBACK_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
        },
    )


def _mount_trajectory_exports(app: web.Application, guard: Callable[[web.Request], None]) -> None:
    """The export download route, plus the registry's file sweep at startup and cleanup at shutdown.

    Both touch the disk, so both run in a worker thread; a sweep that fails is
    only logged, since a stale package costs disk space, not the page.
    """
    from raven.rpc.transports.trajectory_downloads import add_export_routes
    from raven.trajectory import export_jobs

    add_export_routes(app, lambda: export_jobs.JOBS, guard=guard)

    async def sweep(_app: web.Application) -> None:
        try:
            await asyncio.to_thread(export_jobs.JOBS.sweep_stale_files)
        except Exception:  # noqa: BLE001 - see docstring
            logger.opt(exception=True).warning("trajectory exports: the startup sweep failed")

    async def release(_app: web.Application) -> None:
        await asyncio.to_thread(export_jobs.JOBS.shutdown)

    app.on_startup.append(sweep)
    app.on_shutdown.append(release)


def _mount_bug_report_sessions(app: web.Application) -> None:
    """Sweep bug report staging an earlier process left, and cancel the reports in progress with the app.

    Both touch the disk, so both run in a worker thread; a sweep that fails is
    only logged.
    """
    from raven.trajectory import bugreport, report_session

    async def sweep(_app: web.Application) -> None:
        try:
            await asyncio.to_thread(bugreport.cleanup_stale_staging)
        except Exception:  # noqa: BLE001 - see docstring
            logger.opt(exception=True).warning("bug reports: the stale staging sweep failed")

    async def release(_app: web.Application) -> None:
        await asyncio.to_thread(report_session.REPORTS.shutdown)

    app.on_startup.append(sweep)
    app.on_shutdown.append(release)


def _mount_imported(app: web.Application) -> None:
    """Sweep import staging an earlier process left, and call off the import in progress with the app.

    Both touch the disk, so both run in a worker thread; a sweep that fails is
    only logged.
    """
    from raven.trajectory import imported

    async def sweep(_app: web.Application) -> None:
        try:
            await asyncio.to_thread(imported.sweep)
        except Exception:  # noqa: BLE001 - see docstring
            logger.opt(exception=True).warning("imported sessions: the stale staging sweep failed")

    async def release(_app: web.Application) -> None:
        # Not a closing of the runner: a gateway reload mounts the next page in
        # this same process, and that one takes imports through it again.
        if not await asyncio.to_thread(imported.RUNNER.stop, 30):
            logger.warning("imported sessions: an import was still running at shutdown")

    app.on_startup.append(sweep)
    app.on_shutdown.append(release)


def _mount_agent_installations(app: web.Application) -> None:
    """Close this web host's installation observers and owned installer processes."""
    from raven.agent.subagent.installer import INSTALLATIONS

    owner = object()

    async def acquire(_app: web.Application) -> None:
        INSTALLATIONS.attach(owner)

    async def release(_app: web.Application) -> None:
        await INSTALLATIONS.detach(owner)

    app.on_startup.append(acquire)
    app.on_shutdown.append(release)


def build_app(
    gateway: WsGateway,
    static_dir: Path | None,
    *,
    deliverables: Any = None,
    agent_loop_factory: Any = None,
    page_behind: Callable[[], bool] | None = None,
) -> web.Application:
    from raven.rpc.transports.deliverables import add_files_routes

    gateway.agent_loop_factory = agent_loop_factory
    app = web.Application()
    app.router.add_get("/health", gateway.handle_health)
    app.router.add_get("/auth", gateway.handle_auth_page)
    app.router.add_post("/auth/exchange", gateway.handle_auth_exchange)
    app.router.add_post("/auth/nonce", gateway.handle_mint_nonce)
    app.router.add_get("/file", gateway.handle_file)
    app.router.add_get("/knowledge/file", gateway.handle_knowledge_file)
    app.router.add_get("/knowledge/crop", gateway.handle_knowledge_crop)
    app.router.add_get("/knowledge/page", gateway.handle_knowledge_page)
    app.router.add_get("/rpc", gateway.handle_ws)
    app.on_shutdown.append(gateway.close_all)
    app.router.add_get("/oauth/callback", handle_oauth_callback)

    from raven.a2a.gate import mount_gateway_face
    from raven.config import load_config

    # The gate is the only module this surface may import out of raven/a2a/ -- it
    # assembles the handler behind its own enabled/sub-agent checks. None here means
    # the face did not mount.
    gateway.a2a_handler = mount_gateway_face(app, load_config().a2a, agent_loop_factory=gateway.agent_loop_factory)

    def guard_delivery(request: web.Request) -> None:
        if not gateway._origin_ok(request):
            raise web.HTTPForbidden(reason="bad origin")
        if not gateway._authorized(request):
            raise web.HTTPUnauthorized(reason="missing or invalid session")

    add_files_routes(app, deliverables, guard=guard_delivery)
    _mount_trajectory_exports(app, guard_delivery)
    _mount_bug_report_sessions(app)
    _mount_imported(app)
    _mount_agent_installations(app)

    if static_dir is not None and (static_dir / "index.html").exists():

        async def index(_request: web.Request) -> web.FileResponse:
            # `no-cache` is "keep it, but ask every time", not "do not keep it":
            # the ETag still saves the transfer when nothing changed. Without it
            # the response carries no caching header at all, browsers fall back
            # to heuristic freshness, and a rebuilt page is served from cache
            # without revalidating -- which looks exactly like a server that did
            # not pick up the change, and is indistinguishable from one.
            # A FileResponse also sends the `index.html.gz` ui-web/build.py
            # leaves beside the page to a client that accepts gzip, with its own
            # ETag and `Vary: Accept-Encoding`: the page is a few megabytes of
            # inlined script, about a quarter of that packed.
            return web.FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})

        app.router.add_get("/", index)
        assets = static_dir / "assets"
        if assets.is_dir():
            app.router.add_static("/assets", assets)
        rune_bundle = (static_dir / "app_bg.wasm").exists()
        if rune_bundle:
            app.router.add_static("/", static_dir)

        sw_file = static_dir / "sw.js"
        if sw_file.is_file():

            async def service_worker(_request: web.Request) -> web.FileResponse:
                return web.FileResponse(
                    sw_file,
                    headers={
                        "Cache-Control": "no-cache",
                        "Content-Type": "text/javascript; charset=utf-8",
                        "Service-Worker-Allowed": "/",
                    },
                )

            app.router.add_get("/sw.js", service_worker)

        async def revalidate(_request: web.Request, response: web.StreamResponse) -> None:
            """Make the browser ask before reusing a dist file it already has.

            The page and its assets are served from one unversioned path each,
            so a rebuilt file lands at the URL its predecessor is cached under.
            Without a directive the browser is free to guess a lifetime from
            the last-modified date and keep the old copy for hours -- a
            provider logo replaced in the bundle went on rendering as the one
            it replaced, and a rebuilt page went on opening as the build
            before it: the sign-in page at ``/auth`` ends by navigating the
            tab to ``/``, and a browser answers that navigation from a copy
            it still guesses fresh.

            ``no-cache`` is not "do not store": the copy is kept and offered
            back with its etag, so an unchanged file costs a 304 and no
            bytes. Only the guessing is switched off.

            The page also says when it is older than the sources it was built
            from, which only a source checkout can be (``page_behind`` is the
            caller's judgement of that, asked per response so a rebuild takes
            the header away without a restart). The page's own HEAD probe of
            ``/`` reads it and shows the reader how to rebuild: the terminal
            that resolved the page has already said so, but `raven web`
            detaches that terminal, and the page is the one place both launch
            paths can show it.
            """
            if rune_bundle or _request.path == "/" or _request.path.startswith("/assets/"):
                response.headers.setdefault("Cache-Control", "no-cache")
            if _request.path == "/" and page_behind is not None and await asyncio.to_thread(page_behind):
                response.headers["X-Raven-Page-Behind"] = "sources"

        app.on_response_prepare.append(revalidate)
    else:

        async def placeholder(_request: web.Request) -> web.Response:
            return web.Response(
                text="<h1>raven serve</h1><p>No front end built here; the /rpc WebSocket endpoint is live.</p>",
                content_type="text/html",
            )

        app.router.add_get("/", placeholder)

    return app


def _port_is_free(port: int) -> bool:
    """Whether the real listener could bind this port.

    SO_REUSEADDR matters: asyncio sets it on the socket it actually listens on,
    so a predecessor's socket sitting in TIME_WAIT does not block the successor.
    A probe without it is stricter than the thing it is probing for, and would
    report a port taken that binds fine a moment later.
    """
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


async def pick_port(preferred: int, *, strict: bool = False, wait_s: float = 20.0) -> int:
    """Bind-probe forward from ``preferred`` and return the first free port.

    ``strict`` waits for ``preferred`` itself instead of moving on, and raises if
    it never frees up. A relaunch (see ``system.upgrade``) has to come back on
    the port the open browser is already pointed at: a different port strands
    that page just as surely as no server at all, and the predecessor's socket
    is often still closing when the successor starts.
    """
    import asyncio

    if strict:
        deadline = asyncio.get_running_loop().time() + max(0.0, wait_s)
        while True:
            if _port_is_free(preferred):
                return preferred
            if asyncio.get_running_loop().time() >= deadline:
                raise OSError(f"port {preferred} did not become free within {wait_s:g}s")
            await asyncio.sleep(0.25)

    for port in range(preferred, preferred + _PORT_PROBE_SPAN):
        if _port_is_free(port):
            return port
    raise OSError(f"no free port in {preferred}..{preferred + _PORT_PROBE_SPAN - 1}")


__all__ = ["DEFAULT_PORT", "WsGateway", "build_app", "pick_port"]
