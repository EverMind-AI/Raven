"""Network security utilities — SSRF protection for outbound URL fetches.

Two layers: :func:`validate_url_target` / :func:`validate_resolved_url` answer
"may this address be fetched", and :func:`guarded_fetch` is the fetch that
keeps asking — a redirect chain followed one checked hop at a time. The second
layer is not optional: validating once and then handing the URL to a client
that follows redirects on its own checks the first address and none of the
ones it is sent to.

The fetch also connects to the address the judge saw. One resolution per hop
serves both the verdict and the connection, so a DNS answer that changes
between them — rebinding — has nothing left to bite; the URL keeps the
hostname, so Host, SNI and the certificate check still name the site.

The judge resolves, and ``socket.getaddrinfo`` is synchronous: on a slow
resolver it holds for seconds. One process serves every session's turn, so
every async caller runs the judge in a worker instead of on the loop. The wait
itself is bounded: a resolver that never answers can stall a turn without ever
raising, so after :data:`RESOLVER_TIMEOUT_SECONDS` the target is refused with
the reason spelled out -- never allowed, which would turn a dead resolver into
an unchecked fetch.

Ported from nanobot/security/network.py (MIT) with the module-level CIDR
allowlist removed; revisit if a Tailscale-style whitelist becomes needed.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import ipaddress
import os
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import TYPE_CHECKING, Protocol, TypeVar
from urllib.parse import urljoin, urlparse

from loguru import logger

from raven.security.hosts import embedded_v4, not_public

if TYPE_CHECKING:
    import httpx

_T = TypeVar("_T")

# Redirect chains have to end. Each hop costs a DNS resolution and a request,
# and no legitimate media URL needs many.
DEFAULT_MAX_REDIRECTS = 5

#: The longest a DNS answer may take before the target is refused. The
#: resolver itself takes no deadline -- a hung ``getaddrinfo`` holds its
#: worker thread past the refusal until the platform's resolver returns.
RESOLVER_TIMEOUT_SECONDS = 30.0

#: Resolution runs on its own pool rather than the loop's default executor.
#: A dead resolver never returns from ``getaddrinfo``, so every timed-out judge
#: leaves a worker held; on the shared pool enough of them starve unrelated
#: ``asyncio.to_thread`` callers. Bounded here, the damage stays with URL
#: judging: once every worker is held, later judgements miss their deadline and
#: are refused like any other timeout, while the rest of the process keeps its
#: own workers. The held threads are not reclaimed -- a worker blocked in the
#: platform resolver cannot be cancelled -- so a long outage keeps this pool
#: unusable until the resolver answers or the process restarts.
_RESOLVER_WORKERS = 8
_resolver_pool = ThreadPoolExecutor(max_workers=_RESOLVER_WORKERS, thread_name_prefix="url-judge")

#: Deployment-level widening, the same class of switch as
#: ``RAVEN_BROWSER_BLOCK_PRIVATE`` but in the other direction: set to
#: 1/true/yes/on to let the RFC 2544 benchmarking range through the
#: private-address refusal. A fake-IP DNS resolver (the kind a transparent
#: proxy runs) answers every name from that range, so without the switch a
#: proxied machine cannot fetch anything; with it, the operator has said the
#: range is their proxy's answer, not an internal target. Per-deployment, not
#: a config key an agent-driven write could flip.
FAKE_IP_ENV_VAR = "RAVEN_NETWORK_ALLOW_BENCHMARK"
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def _fake_ip_allowed() -> bool:
    return os.environ.get(FAKE_IP_ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on")


def _not_public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """``not_public`` with the deployment's one declared exception applied.

    The benchmarking range is refused like every other non-public address on
    an untouched install; only an operator who runs a fake-IP resolver sets
    the switch. The switch matches the range in every spelling the
    private-address judge unwraps -- an IPv4-mapped or NAT64 spelling of an
    in-range address is the same destination -- so a resolver that answers in
    one of them does not leave the switch silently ineffective. The refusal
    message names the address, so the cause is legible either way.
    """
    if not_public(addr):
        if _fake_ip_allowed() and any(a in _FAKE_IP_NETWORK for a in (addr, *embedded_v4(addr))):
            return False
        return True
    return False


class _Fetcher(Protocol):
    """The one method :func:`guarded_fetch` needs from an HTTP client."""

    async def get(self, url: str, **kwargs: object) -> "httpx.Response": ...


def judge_url_target(url: str) -> tuple[bool, str, tuple[str, ...]]:
    """Judge a URL and return the addresses the verdict was made on.

    Returns ``(ok, error_message, addresses)``. The addresses are what the
    hostname resolved to when it was judged -- the caller that connects to
    one of them is connecting to what was actually checked. Empty when the
    target needs no pin (a literal-IP URL) or the verdict is a refusal.
    """
    try:
        p = urlparse(url)
    except Exception as e:
        return False, str(e), ()

    if p.scheme not in ("http", "https"):
        return False, f"Only http/https allowed, got '{p.scheme or 'none'}'", ()
    if not p.netloc:
        return False, "Missing domain", ()

    hostname = p.hostname
    if not hostname:
        return False, "Missing hostname", ()

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if _not_public(ipaddress.ip_address(hostname)):
            return False, f"Blocked: {hostname} is a private/internal address", ()
        return True, "", ()

    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        return False, f"Cannot resolve hostname: {hostname}", ()

    addrs: list[str] = []
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _not_public(addr):
            return False, f"Blocked: {hostname} resolves to private/internal address {addr}", ()
        addrs.append(str(addr))

    return True, "", tuple(addrs)


def validate_url_target(url: str) -> tuple[bool, str]:
    """Validate a URL is safe to fetch: scheme, hostname, and resolved IPs.

    Returns (ok, error_message). When ok is True, error_message is empty.
    """
    ok, err, _ = judge_url_target(url)
    return ok, err


def judge_resolved_url(url: str) -> tuple[bool, str, tuple[str, ...]]:
    """Judge a redirect target and return the addresses the verdict was made on.

    Same tolerances as :func:`validate_resolved_url`; the third element is
    what :func:`judge_url_target` returns it as.
    """
    try:
        p = urlparse(url)
    except Exception:
        return True, "", ()

    # A redirect naming a scheme we do not fetch is refused here rather than
    # left to the HTTP client: that a client happens not to support file:// is
    # not a security property, and this validator is what the caller asks
    # before every hop. A target with no scheme at all stays tolerated -- a
    # relative Location is legal HTTP, and the hostname check below still runs
    # on the protocol-relative form (``//host/path``).
    if p.scheme and p.scheme not in ("http", "https"):
        return False, f"Redirect target is not http/https: '{p.scheme}'", ()

    hostname = p.hostname
    if not hostname:
        return True, "", ()

    addrs: list[str] = []
    try:
        addr = ipaddress.ip_address(hostname)
        if _not_public(addr):
            return False, f"Redirect target is a private address: {addr}", ()
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except socket.gaierror:
            return False, f"Redirect target {hostname!r} did not resolve", ()
        for info in infos:
            try:
                addr = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            if _not_public(addr):
                return False, f"Redirect target {hostname} resolves to private address {addr}", ()
            addrs.append(str(addr))

    return True, "", tuple(addrs)


def validate_resolved_url(url: str) -> tuple[bool, str]:
    """Validate a URL after redirect resolution: the scheme, then the address the host resolves to.

    The resolved-side sibling of :func:`validate_url_target`, kept for API
    symmetry: production redirects go through :func:`judge_resolved_url`
    inside ``guarded_fetch`` (one resolution serves verdict and connection),
    so today this wrapper's callers are the security tests that pin the
    verdict logic in isolation.
    """
    ok, err, _ = judge_resolved_url(url)
    return ok, err


async def judge_under_deadline(judge: Callable[..., _T], *args: object) -> _T | None:
    """Run a synchronous URL judge on the resolver pool under the resolver deadline.

    ``None`` means the judgement did not answer in time: callers refuse with
    :func:`resolver_timeout_reason`, never allow, because a dead resolver is
    not a reason to fetch unchecked.
    """
    # A bare executor submission drops the caller's context vars; carry them the
    # way ``asyncio.to_thread`` does.
    call = functools.partial(contextvars.copy_context().run, judge, *args)
    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(_resolver_pool, call),
            timeout=RESOLVER_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return None


def resolver_timeout_reason() -> str:
    """The refusal a target gets when its judge did not answer within the deadline.

    Spelled with the transient marker on purpose: a resolver stall is
    infrastructure, not a deterministic failure, so the loop's stuck-call
    streak must not count it.
    """
    return f"Resolver timed out after {RESOLVER_TIMEOUT_SECONDS:g} s"


def judge_under_deadline_sync(judge: Callable[..., _T], *args: object, timeout: float | None = None) -> _T | None:
    """The synchronous counterpart of :func:`judge_under_deadline`.

    For a caller already on a worker thread that cannot await: it submits to
    the same bounded pool and gives up on the same deadline, or on *timeout*
    when the caller keeps a tighter budget of its own. ``None`` means the
    judgement did not answer in time, and the caller refuses.
    """
    limit = RESOLVER_TIMEOUT_SECONDS if timeout is None else timeout
    call = functools.partial(contextvars.copy_context().run, judge, *args)
    try:
        return _resolver_pool.submit(call).result(timeout=limit)
    except FuturesTimeoutError:
        return None


async def validate_url_target_async(url: str) -> tuple[bool, str, bool]:
    """The bounded, off-loop form of :func:`validate_url_target`.

    The judge waits in a worker so a slow resolver does not hold the loop,
    and the wait itself is capped: a resolver that never answers can stall a
    turn without ever raising. On the deadline the target is refused rather
    than allowed -- a dead resolver is not a reason to fetch unchecked.

    The third element says whether the refusal is transient: ``True`` only for
    the resolver deadline, which a retry can clear, and ``False`` for every
    policy verdict.
    """
    judged = await judge_under_deadline(validate_url_target, url)
    if judged is None:
        return False, resolver_timeout_reason(), True
    ok, why = judged
    return ok, why, False


async def _judged(url: str, *, resolved: bool) -> tuple[bool, str, tuple[str, ...]]:
    """One hop's verdict, off the loop and under the resolver deadline."""
    judge = judge_resolved_url if resolved else judge_url_target
    verdict = await judge_under_deadline(judge, url)
    if verdict is None:
        return False, resolver_timeout_reason(), ()
    return verdict


def _pin_request(current: str, addrs: tuple[str, ...]) -> tuple[str, dict]:
    """The request that connects to a judged address while answering as the hostname.

    Returns ``(url, extra_kwargs)``. With nothing to pin (a literal-IP URL,
    or a tolerated target the judge did not resolve) the URL passes through
    untouched. Otherwise the URL's host is replaced by the first judged
    address (IPv4 preferred -- a v6 pin on a v4-only network fails a fetch
    the hostname would have served), the Host header keeps the site's name,
    and for https the SNI extension carries it too, so certificate
    verification still checks the name the user saw.
    """
    if not addrs:
        return current, {}
    p = urlparse(current)
    hostname = p.hostname or ""
    pin = next((a for a in addrs if ":" not in a), addrs[0])
    host_for_url = f"[{pin}]" if ":" in pin else pin
    auth = ""
    if p.username is not None:
        auth = p.username
        if p.password is not None:
            auth += f":{p.password}"
        auth += "@"
    netloc = f"{auth}{host_for_url}" + (f":{p.port}" if p.port is not None else "")
    pinned = p._replace(netloc=netloc).geturl()
    host_header = hostname if p.port is None else f"{hostname}:{p.port}"
    extra: dict = {"headers": {"Host": host_header}}
    if p.scheme == "https":
        extra["extensions"] = {"sni_hostname": hostname}
    return pinned, extra


async def guarded_fetch(
    client: _Fetcher,
    url: str,
    *,
    what: str,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> "httpx.Response | None":
    """GET ``url``, checking the target before every hop of the redirect chain.

    Returns the first non-redirect response, or ``None`` when a hop was refused
    or the chain ran too long -- both already logged, naming ``what`` so an
    operator can tell which caller declined.

    Each hop connects to the address the judge saw: one resolution serves
    both the verdict and the connection, so a DNS answer that changes between
    them (rebinding) has nothing left to bite. The URL keeps the hostname for
    ``Host``, SNI and certificate verification; only the TCP connection is
    pinned. The resolution itself runs in a worker thread, because it is
    synchronous and one process serves every session's turn, and it is
    refused after :data:`RESOLVER_TIMEOUT_SECONDS` because a resolver that
    never answers can stall a turn without ever raising.

    The chain is followed by hand, with ``follow_redirects=False`` on each
    request, because that is the only way each hop gets checked: a client that
    follows redirects itself turns one validated address into a chain of
    unvalidated ones, and the interesting hop is the one that points inward. A
    relative ``Location`` is resolved against the URL it came from, so every
    hop is an absolute URL that a check can be run on -- and so a legitimate
    relative redirect keeps working.

    Raises whatever the client raises: a transport failure is the caller's to
    classify (it decides what to tell the user), while a refusal is this
    function's verdict and comes back as ``None``.
    """
    current = url
    for hop in range(max_redirects + 1):
        # Off the loop and bounded: ``socket.getaddrinfo`` is synchronous and
        # can hold for seconds on a slow resolver -- or never return -- and one
        # process serves every session's turn. The judge is looked up per hop,
        # so a caller that patches the module's names still lands.
        ok, err, addrs = await _judged(current, resolved=hop != 0)
        if not ok:
            logger.warning("{}: refusing {} ({})", what, current, err)
            return None
        target, extra = _pin_request(current, addrs)
        response = await client.get(target, follow_redirects=False, **extra)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location") or ""
        if not location:
            logger.warning("{}: redirect from {} carried no location header", what, current)
            return None
        current = urljoin(current, location)
    logger.warning("{}: {} redirected more than {} times", what, url, max_redirects)
    return None
