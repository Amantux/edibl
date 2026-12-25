"""SSRF policy for outbound URLs: resolve -> guard -> pin. Single source of truth.

The URLs Edibl calls out to (the LLM base URL, the sibling integration base URLs)
are operator- or owner-supplied and arrive through the Settings API, add-on options,
env vars and per-run job opts — surfaces that bypass any save-time check. This module
owns the whole decision for one URL:

* :func:`resolve_and_pin` — the single entry point: http/https scheme + host presence
  checks, DNS resolution, link-local blocking (with IPv4-mapped IPv6 unwrapped), the
  plain-HTTP scheme policy below, and — with ``pin=True`` — the resolved address handed
  back for connect time. Returns ``(host, ip, error)``.
* :func:`llm_url_ok` — the ``(ok, error)`` verdict facade over :func:`resolve_and_pin`.
* :func:`llm_hop_hook` — the per-hop policy for the redirect-following path: it re-runs
  :func:`resolve_and_pin` on every hop of a followed redirect chain and strips
  credential headers when the hop changes origin.

Scheme policy: HTTPS is allowed anywhere; plain HTTP only on loopback, or — with the
owner opt-in (``LLM_ALLOW_INSECURE_LAN``) — on the RFC1918 private LAN, where a
self-hosted Ollama legitimately runs without a certificate. Link-local (notably the
cloud metadata endpoint 169.254.169.254 / fe80::) is always refused, and the opt-in
never relaxes it.

Outbound calls attach :func:`llm_hop_hook` to the httpx client, so the same entry
point validates the initial URL and every redirect target before a socket is opened,
and nothing is ever sent to an address that was not checked.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urlsplit, urlparse

# The ranges the owner opt-in (LLM_ALLOW_INSECURE_LAN) admits for plain HTTP: the
# RFC1918 private LAN set. Deliberately not ipaddress.is_private, which is too broad
# (it also covers 100.64/10 carrier-grade NAT and friends).
_PRIVATE_LAN = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

# Refusals are surfaced verbatim in the save-time 422 and the chat error, so each
# names what the owner would have to change.
_HOST_REFUSED = "base URL host is not allowed"
_PLAIN_HTTP_REFUSED = (
    "plain HTTP base URLs are only allowed on loopback/private LAN networks; "
    "enable the owner option EDIBL_LLM_ALLOW_INSECURE_LAN (add-on option "
    "llm_allow_insecure_lan) to allow plain HTTP on your local network"
)

# The log channel is part of the module's observable contract: the plain-HTTP-LAN
# allowance below is logged (host only) under the historical ``url_guard`` name —
# url_guard is this module's compatibility surface and stays the name the test
# suite and operators know the log line by. Never the path, query or key material.
_LOGGER = logging.getLogger("app.services.url_guard")


def resolve_and_pin(url, *, pin: bool = True, allow_insecure_lan: bool = False):
    """Resolve, guard and (optionally) pin one outbound URL.

    Returns ``(host, ip, error)``:

    * allowed → ``(host, ip, None)`` — ``host`` is the hostname, ``ip`` the resolved
      address to pin at connect time (``None`` when ``pin`` is false or nothing was
      resolved).
    * refused → ``(host, None, error)`` — why the URL was refused.

    A blank URL → ``("", None, None)``: nothing to reach, the caller falls back to the
    configured default. An unresolvable / malformed host is allowed through and the
    real request fails instead (documented residual — an offline install must not be
    bricked by a DNS hiccup); every address that *does* resolve is checked, and one
    refused address refuses the whole URL — a plain-HTTP name whose answer mixes a
    public and a LAN address is refused outright, never half-allowed.

    *allow_insecure_lan* is the owner opt-in for plain HTTP on the RFC1918 private
    LAN; it never relaxes the link-local refusal.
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
        # Unresolvable / malformed host: let the real request fail rather than 500.
        return host, None, None
    addrs = []
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real IPv4
        # on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        # Link-local — the cloud metadata endpoint — is always refused, and the
        # opt-in never relaxes it.
        if addr.is_link_local:
            return host, None, _HOST_REFUSED
        addrs.append(addr)
    # Plain HTTP: loopback is the single-box install; the opt-in admits the private
    # LAN. Fail closed: one disallowed address refuses the whole URL.
    if parsed.scheme == "http" and not all(addr.is_loopback for addr in addrs):
        lan_ok = allow_insecure_lan and all(
            any(addr in net for net in _PRIVATE_LAN) for addr in addrs)
        if not lan_ok:
            return host, None, _PLAIN_HTTP_REFUSED
        # Host only in the log line — never the path, query or userinfo.
        _LOGGER.debug("plain-HTTP LLM base URL allowed on local network: %s", host)
    return host, (str(addrs[0]) if pin and addrs else None), None


def llm_url_ok(url, allow_insecure_lan=False):
    """Return ``(ok, error)``. Thin verdict facade over :func:`resolve_and_pin`."""
    _host, _ip, err = resolve_and_pin(url, allow_insecure_lan=allow_insecure_lan)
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


def llm_hop_hook(base_url: str, allow_insecure_lan: bool = False):
    """Build the httpx ``request`` event hook enforcing the redirect policy.

    httpx emits this hook once per hop of a followed redirect chain — the initial
    request, then each resolved redirect target — immediately before the transport
    is contacted, so the target is re-validated through :func:`resolve_and_pin`
    right before connecting and credentials are dropped when the hop changes
    origin. Raise to fail closed; a same-origin hop forwards its headers unchanged.

    *allow_insecure_lan* is the owner opt-in the base URL was checked with; every hop
    is held to the same policy, so an allowed plain-HTTP LAN base URL does not have
    its own first hop refused.

    Returns the hook; attach via ``httpx.Client(event_hooks={"request": [hook]})``.
    """

    def _hook(request) -> None:
        url = str(request.url)
        ok, err = llm_url_ok(url, allow_insecure_lan=allow_insecure_lan)
        if not ok:
            raise ValueError(f"refusing to reach that base URL: {err}")
        if not same_origin(url, base_url):
            strip_credentials(request)

    return _hook
