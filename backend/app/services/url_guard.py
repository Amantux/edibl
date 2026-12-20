"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

HTTPS is allowed anywhere; plain HTTP only on loopback, or — with the owner
opt-in (LLM_ALLOW_INSECURE_LAN) — on the RFC1918 private LAN, where a
self-hosted Ollama legitimately runs without a certificate. Link-local (notably
the cloud metadata endpoint 169.254.169.254 / fe80::) is always refused, and
the opt-in never relaxes it.

This is a pre-flight check only. A verdict of ``(True, None)`` — allowed — is NOT
an authorization of the outbound connection, including when the host could not
be resolved: the guard fails open on an unresolvable host so the real request can
surface a clean error rather than a 500. The connect-time pinned transport
(:mod:`app.services.pinned_transport`) is the SOLE point of enforcement and fails
closed there (it refuses to connect on an unresolvable host), so a guard-time
``(True, None)`` never authorizes a pinned connection.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urlsplit, urlparse

# The ranges the owner opt-in (LLM_ALLOW_INSECURE_LAN) admits for plain HTTP:
# the RFC1918 private LAN set. Deliberately not ipaddress.is_private, which is
# too broad (it also covers 100.64/10 carrier-grade NAT and friends).
_PRIVATE_LAN = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

_LOGGER = logging.getLogger(__name__)


def llm_url_ok(url, allow_insecure_lan=False):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Checks the resolved address now; it is not hardened against DNS-rebinding,
    an acceptable residual for a semi-trusted owner configuring their own
    endpoint.

    Policy: https anywhere; plain HTTP only when every resolved address is
    loopback, or — with *allow_insecure_lan*, the owner opt-in — when every
    resolved address is in the RFC1918 private LAN. Link-local wins over
    everything and is never relaxed, opt-in or not. A plain-HTTP refusal names
    the opt-in, so the save-time 422 tells the owner what to flip.

    On an unresolvable / malformed host the guard does NOT refuse — it returns
    ``(True, None)`` so the real request can fail naturally rather than 500. That
    fail-open verdict is a guard-time decision and does NOT authorize the
    connection: the connect-time pinned transport is the sole enforcement point and
    fails closed on an unresolvable host, so the pinned connection is refused rather
    than silently permitted.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "base URL must be http or https"
    host = parsed.hostname
    if not host:
        return False, "base URL has no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Unresolvable / malformed host: guard-time fail-open → (True, None) so the
        # real request fails rather than a 500. This is NOT an authorization of the
        # connection — the connect-time pinned transport refuses it (fail closed).
        return True, None
    addrs = []
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real
        # IPv4 on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        addrs.append(addr)
    # Link-local first, never relaxed: cloud-metadata services answer on this
    # range, and no owner opt-in may reach it.
    for addr in addrs:
        if addr.is_link_local:
            return False, "base URL host is not allowed"
    if parsed.scheme == "https":
        return True, None
    # Plain HTTP. Loopback is the single-box install; the opt-in admits the
    # private LAN. Fail closed: one disallowed address refuses the whole URL,
    # so a name resolving to both a LAN and a public address cannot smuggle
    # traffic out.
    if all(addr.is_loopback for addr in addrs):
        return True, None
    if allow_insecure_lan and all(
            any(addr in net for net in _PRIVATE_LAN) for addr in addrs):
        # Host only in the log line — never the path, query or userinfo.
        _LOGGER.debug("plain-HTTP LLM base URL allowed on local network: %s", host)
        return True, None
    return False, (
        "plain HTTP base URLs are only allowed on loopback/private LAN networks; "
        "enable the owner option EDIBL_LLM_ALLOW_INSECURE_LAN (add-on option "
        "llm_allow_insecure_lan) to allow plain HTTP on your local network"
    )


# --- Per-hop redirect policy -------------------------------------------------
#
# The base URL is validated at the point of USE (llm_url_ok above, plus
# _assert_base_url_ok / _fetch_models in the assistant), but the outbound request
# can be answered with a redirect that moves to another origin. The per-hop policy
# lives here, next to the guard, so the redirect-following path re-validates every
# resolved target and drops credentials on an origin change — no duplicated guard.

_RE_CREDENTIAL_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization"}
)
_API_KEY_SUFFIX = "api-key"


def _origin(url) -> tuple:
    """(scheme, host, port) of a URL, with default ports normalised away."""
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


def llm_hop_hook(base_url: str, allow_insecure_lan: bool = False):
    """Build the httpx ``request`` event hook enforcing the redirect policy.

    httpx emits this hook once per hop of a followed redirect chain — the initial
    request, then each resolved redirect target — immediately before the transport
    is contacted, so the target is re-validated here right before connecting and
    credentials are dropped when the hop changes origin. Raise to fail closed; a
    same-origin hop forwards its headers unchanged.

    *allow_insecure_lan* is the owner opt-in the base URL was checked with; every
    hop is held to the same policy, so an allowed plain-HTTP LAN base URL does
    not have its own first hop refused.
    """

    def _hook(request) -> None:
        url = str(request.url)
        ok, err = llm_url_ok(url, allow_insecure_lan=allow_insecure_lan)
        if not ok:
            raise ValueError(f"refusing to reach that base URL: {err}")
        if not same_origin(url, base_url):
            strip_credentials(request)

    return _hook
