"""Check the execution machine's provider address and pin the connection to one approved IP."""

from __future__ import annotations

import asyncio
import re
import socket
from ipaddress import ip_address
from urllib.parse import urlsplit

from raven.security.hosts import as_ip, is_legacy_ip_form, names_this_machine, not_public
from raven.utils.model_gateway import ContractError, Refusal, _endpoint


async def approve_endpoint(endpoint: str, *, local_endpoints: frozenset[str] = frozenset()) -> str:
    """Return a numeric base URL. Preserve the original authority for Host and TLS separately."""
    _endpoint(endpoint)
    url = urlsplit(endpoint)
    host = url.hostname or ""
    if not re.fullmatch(r"[/A-Za-z0-9._~-]*", url.path) or {"..", "."}.intersection(url.path.split("/")):
        raise ContractError(Refusal.ENDPOINT_DENIED)
    if host in ("127.0.0.1", "::1") and url.port and endpoint in local_endpoints:
        return endpoint
    if names_this_machine(host) or is_legacy_ip_form(host) or not host.isascii():
        raise ContractError(Refusal.ENDPOINT_DENIED)
    if addr := as_ip(host):
        addresses = [addr]
    else:
        if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
            raise ContractError(Refusal.ENDPOINT_DENIED)
        async with asyncio.timeout(10):
            records = await asyncio.get_running_loop().getaddrinfo(host, url.port or 443, type=socket.SOCK_STREAM)
        addresses = [ip_address(info[4][0]) for info in records]
    if not addresses or any(not_public(address) for address in addresses):
        raise ContractError(Refusal.ENDPOINT_DENIED)
    pin = min(addresses, key=lambda addr: addr.version)
    authority = str(pin) if pin.version == 4 else f"[{pin}]"
    if url.port:
        authority += f":{url.port}"
    return url._replace(netloc=authority).geturl()
