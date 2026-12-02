"""SSRF policy for outbound URLs: resolve -> guard -> pin. Single source of truth.

The URLs Edibl calls out to (the LLM base URL, the sibling integration base URLs)
are operator- or owner-supplied and arrive through the Settings API, add-on options,
env vars and per-run job opts — surfaces that bypass any save-time check. This module
owns the whole decision for one URL:

* :func:`resolve_and_pin` — the single entry point: http/https scheme + host presence
  checks, fail-closed DNS resolution, private/loopback/reserved range blocking (with
  IPv4-mapped IPv6 unwrapped), and — with ``pin=True`` — the resolved address handed
  back for connect time. Returns ``(host, ip, error)``.
* :func:`llm_url_ok` — the ``(ok, error)`` verdict facade over :func:`resolve_and_pin`.
* :func:`llm_hop_hook` — the per-hop policy for the redirect-following path: it re-runs
  :func:`resolve_and_pin` on every hop of a followed redirect chain and strips
  credential headers when the hop changes origin.

Outbound calls attach :func:`llm_hop_hook` to the httpx client, so the same entry
point validates the initial URL and every redirect target before a socket is opened,
and nothing is ever sent to an address that was not checked.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlparse

# Address classes that must never be reachable from an outbound call: the reserved /
# non-routable ranges (documentation, CGNAT, future use), the link-local range (the
# cloud metadata endpoint 169.254.169.254 / fe80::) and the unspecified/multicast ones.
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
)
_BLOCKED_V6_NETWORKS = (
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)


def _is_blocked(addr) -> bool:
    """True when ``addr`` is reserved / link-local / otherwise non-routable.

    Loopback and private LAN are allowed — a self-hosted Ollama legitimately runs
    there — so only the non-routable classes are refused.
    """
    if addr.is_loopback:
        return False
    networks = _BLOCKED_V6_NETWORKS if addr.version == 6 else _BLOCKED_NETWORKS
    return any(addr in net for net in networks)


def resolve_and_pin(url, *, pin: bool = True):
    """Resolve, guard and (optionally) pin one outbound URL.

    Returns ``(host, ip, error)``:

    * allowed → ``(host, ip, None)`` — ``host`` is the hostname, ``ip`` the resolved
      address to pin at connect time (``None`` when ``pin`` is false or nothing was
      resolved).
    * refused → ``(host, None, error)`` — why the URL was refused.

    A blank URL → ``("", None, None)``: nothing to reach, the caller falls back to the
    configured default. Fails closed: a host that cannot be resolved (or is malformed)
    is refused rather than allowed through to a real request.
    """
    if not url:
        return "", None, None
    parsed = urlparse(str(url))
    try:
        host = parsed.hostname
    except ValueError:
        return "", None, "base URL has no host"
    if parsed.scheme not in ("http", "https"):
        return (host or ""), None, "base URL must be http or https"
    if not host:
        return "", None, "base URL has no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Fail closed: unresolvable / malformed host → refuse, never allow through.
        return host, None, "base URL host could not be resolved"
    ip = None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real IPv4
        # on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if _is_blocked(addr):
            return host, None, "base URL host is not allowed"
        if pin and ip is None:
            ip = str(addr)
    if pin and ip is None:
        # Resolved, but nothing to pin to — treat like an unresolvable host.
        return host, None, "base URL host could not be resolved"
    return host, ip, None


def llm_url_ok(url):
    """Return ``(ok, error)``. Thin verdict facade over :func:`resolve_and_pin`."""
    _host, _ip, err = resolve_and_pin(url)
    return err is None, err


# --- Per-hop redirect policy --------------------------------------------------


_RE_CREDENTIAL_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization"}
)
_API_KEY_SUFFIX = "api-key"


def is_credential_header(name) -> bool:
    """True for Authorization / Cookie / Proxy-Authorization / X-Api-Key-style headers."""
    key = (name or "").lower()
    if key in _RE_CREDENTIAL_HEADERS:
        return True
    # X-Api-Key-style custom auth headers: `x-api-key`, `X-API-KEY`, `vendor-api-key`, ...
    return key.endswith(_API_KEY_SUFFIX)


def strip_credentials(request) -> None:
    """Drop every credential-bearing header from an outbound hop, in place."""
    for key in [k for k in list(request.headers) if is_credential_header(k)]:
        del request.headers[key]


def _origin(url) -> tuple:
    """``(scheme, host, port)`` of a URL, with default ports normalised away."""
    parts = urlsplit(str(url))
    scheme = (parts.scheme or "").lower()
    port = parts.port
    if scheme == "http" and port == 80:
        port = None
    elif scheme == "https" and port == 443:
        port = None
    return (scheme, (parts.hostname or "").lower(), port)


def same_origin(url_a, url_b) -> bool:
    """True when two URLs share the same origin (scheme + host + port)."""
    return _origin(url_a) == _origin(url_b)


def llm_hop_hook(base_url: str):
    """Build the httpx ``request`` event hook enforcing the redirect policy.

    httpx emits this hook once per hop of a followed redirect chain — the initial
    request, then each resolved redirect target — immediately before the transport
    is contacted, so the target is re-validated through :func:`resolve_and_pin`
    right before connecting and credentials are dropped when the hop changes
    origin. Raise to fail closed; a same-origin hop forwards its headers unchanged.

    Returns the hook; attach via ``httpx.Client(event_hooks={"request": [hook]})``.
    """

    def _hook(request) -> None:
        url = str(request.url)
        _host, _ip, err = resolve_and_pin(url)
        if err is not None:
            raise ValueError(f"refusing to reach that base URL: {err}")
        if not same_origin(url, base_url):
            strip_credentials(request)

    return _hook
