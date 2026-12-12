"""
netguard.py — refuse server-side requests to non-public addresses (SSRF guard).

The server and the agents fetch URLs that come from outside: a page an agent
found on the web, a careers/news URL a user typed, an LLM `base_url` an org
admin entered. Without a check, any of those can point at the compose network
(`http://db:5432`, `http://agent-pi:8001`), at localhost, or at a cloud metadata
endpoint (169.254.169.254) and have this process make the request for them.

`check_public_url()` allows only http(s) URLs whose host resolves exclusively to
globally routable addresses. `safe_requests_get()` / `safe_httpx_get()` apply it
to every hop of a redirect chain, because a public URL may redirect inward.

Known limit: the check resolves the name, then the HTTP client resolves it
again — a hostile DNS server can answer differently the second time (DNS
rebinding). Closing that needs an egress policy on the network itself; this
guard removes the direct routes.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Iterable, Optional
from urllib.parse import urljoin, urlsplit

MAX_REDIRECTS = 5
_REDIRECT_CODES = (301, 302, 303, 307, 308)

# Names that only ever mean "this machine" or "this private network".
_BLOCKED_HOSTS = {"localhost", "host.docker.internal", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedURLError(ValueError):
    """The URL is not an http(s) URL on a public address."""


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    if ip.version == 6:
        mapped = ip.ipv4_mapped
        if mapped is not None:                 # ::ffff:10.0.0.1
            return _ip_is_public(mapped)
        if ip in _NAT64:                       # 64:ff9b::a00:1 → 10.0.0.1
            return _ip_is_public(ipaddress.ip_address(int(ip) & 0xFFFFFFFF))
    # is_global is False for loopback, private, link-local (incl. 169.254.169.254),
    # carrier-grade NAT, multicast, reserved and unspecified ranges.
    return bool(ip.is_global)


def _resolve_host(host: str) -> list[str]:
    """All addresses a hostname resolves to (blocking). Tests replace this."""
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def _client_host(url: str) -> Optional[str]:
    """The host requests (urllib3) will connect to, or None when it cannot tell.

    urllib.parse and urllib3 split some URLs differently: urllib3 ends the
    authority at a backslash, urllib.parse does not, so for
    `http://127.0.0.1\\@example.com/` the first sees example.com and the second
    connects to 127.0.0.1. The guard must judge the host the client uses.
    """
    try:
        from urllib3.util import parse_url
        host = parse_url(url).host
    except Exception:
        return None
    return (host or "").lower().strip("[]").rstrip(".")


def _blocked_reason(url: str, addresses: Optional[Iterable[str]] = None) -> Optional[str]:
    """Why `url` may not be fetched, or None when it is fine."""
    url = (url or "").strip()
    # Backslashes, whitespace and control characters are where URL parsers
    # disagree about the host (see _client_host); no real link needs them raw.
    if any(c == "\\" or c.isspace() or ord(c) < 0x20 or ord(c) == 0x7f for c in url):
        return "URL contains characters HTTP clients read differently"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "not a valid URL"
    if parts.scheme.lower() not in ("http", "https"):
        return "only http and https URLs are allowed"
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return "URL has no host"
    if _client_host(url) != host:
        return "URL host is ambiguous"

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return None if _ip_is_public(literal) else "address is not public"

    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        return "host is a local or internal name"
    if "." not in host:
        # a bare name is a container or LAN host (`db`, `agent-pi`), never a public site
        return "host is a local or internal name"

    if addresses is None:
        try:
            addresses = _resolve_host(host)
        except OSError:
            return "host does not resolve"
    addresses = list(addresses)
    if not addresses:
        return "host does not resolve"
    for addr in addresses:
        try:
            # strip an IPv6 zone id ("fe80::1%eth0") before parsing
            if not _ip_is_public(ipaddress.ip_address(addr.split("%", 1)[0])):
                return "host resolves to a non-public address"
        except ValueError:
            return "host resolves to an unreadable address"
    return None


def check_public_url(url: str) -> None:
    """Raise BlockedURLError unless `url` is http(s) on a public address. Blocking (DNS)."""
    reason = _blocked_reason(url)
    if reason:
        raise BlockedURLError(f"blocked URL: {reason}")


def is_public_url(url: str) -> bool:
    return _blocked_reason(url) is None


async def acheck_public_url(url: str) -> None:
    """check_public_url() off the event loop."""
    await asyncio.get_running_loop().run_in_executor(None, check_public_url, url)


async def ais_public_url(url: str) -> bool:
    try:
        await acheck_public_url(url)
        return True
    except BlockedURLError:
        return False


def safe_requests_get(url: str, **kwargs):
    """requests.get() that validates the URL and every redirect target."""
    import requests
    kwargs.pop("allow_redirects", None)
    for _ in range(MAX_REDIRECTS + 1):
        check_public_url(url)
        resp = requests.get(url, allow_redirects=False, **kwargs)
        location = resp.headers.get("location") if resp.status_code in _REDIRECT_CODES else None
        if not location:
            return resp
        resp.close()
        url = urljoin(url, location)
    raise BlockedURLError("blocked URL: too many redirects")


async def safe_httpx_get(http, url: str, **kwargs):
    """`await http.get()` on an httpx.AsyncClient, validating the URL and every
    redirect target. The client's own redirect following is switched off."""
    kwargs.pop("follow_redirects", None)
    for _ in range(MAX_REDIRECTS + 1):
        await acheck_public_url(url)
        resp = await http.get(url, follow_redirects=False, **kwargs)
        location = resp.headers.get("location") if resp.status_code in _REDIRECT_CODES else None
        if not location:
            return resp
        url = urljoin(url, location)
    raise BlockedURLError("blocked URL: too many redirects")
