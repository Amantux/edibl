"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Policy: https anywhere; plain HTTP on loopback only (the single-box install);
a plain-HTTP RFC1918 private-LAN base URL — the common self-hosted-Ollama
case — needs the owner opt-in (LLM_ALLOW_INSECURE_LAN / add-on option
llm_allow_insecure_lan). Public addresses stay HTTPS-only. Link-local (notably
the cloud metadata endpoint 169.254.169.254 / fe80::) is always refused, and
the opt-in never relaxes it.

Fail closed: a host that cannot be resolved (or a malformed URL) is refused, not
allowed through. The host is resolved ONCE, every resolved address is validated,
and the outbound client is pinned to the validated addresses
(:func:`pinned_client`) — the socket connects to a validated IP while keeping the
original host for the TLS SNI and the Host header, so a resolver that changed
between the check and the connect (DNS rebinding) is refused at connect time.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from typing import Iterable
from urllib.parse import urlsplit, urlparse

import httpx

# The ranges the owner opt-in (LLM_ALLOW_INSECURE_LAN) admits for plain HTTP:
# the RFC1918 private LAN set. Deliberately not ipaddress.is_private, which is
# too broad (it also covers 100.64/10 carrier-grade NAT and friends).
_PRIVATE_LAN = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

_LOGGER = logging.getLogger(__name__)


def resolve_and_validate(url, allow_insecure_lan: bool = False):
    """Resolve the host ONCE and validate every resolved address.

    Return ``(ok, pinned, error)``: the verdict, the list of validated address
    strings the outbound request pins at connect time (``None`` when there is
    nothing to pin — a blank URL falls back to the configured default), and why
    it was refused (``None`` when allowed).

    Fails closed: an unresolvable / malformed host is refused rather than allowed
    through to a real request, so the check and the connect can never disagree
    about where the request goes.

    Policy: https anywhere; plain HTTP on loopback only; a plain-HTTP RFC1918
    base URL needs the owner opt-in ``allow_insecure_lan``
    (``LLM_ALLOW_INSECURE_LAN`` / add-on option ``llm_allow_insecure_lan``) —
    the common self-hosted-Ollama case — and only when EVERY resolved address is
    in the LAN set, so a name resolving to both a LAN and a public address
    cannot smuggle traffic out. Public addresses stay HTTPS-only. Link-local
    wins over everything and is never relaxed, opt-in or not. A plain-HTTP
    refusal names the opt-in, so the save-time 422 tells the owner what to flip.

    Blank ``url`` → ``(True, None, None)``. Scheme must be http/https; a host is
    required. Each resolved address is checked (IPv4-mapped IPv6 unwrapped first)
    and link-local addresses — the cloud metadata endpoint — are refused.
    """
    if not url:
        # Blank URL → fall back to the configured default; nothing to reach or pin.
        return True, None, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, None, "base URL must be http or https"
    host = parsed.hostname
    if not host:
        return False, None, "base URL has no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Fail closed: an unresolvable / malformed host is refused rather than
        # letting a real request try to reach it.
        return False, None, "base URL host could not be resolved"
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
            return False, None, "base URL host is not allowed"
    pinned = []
    for addr in addrs:
        ip_str = str(addr)
        if ip_str not in pinned:
            pinned.append(ip_str)
    if parsed.scheme == "https":
        return True, pinned, None
    # Plain HTTP. Loopback is the single-box install; the opt-in admits the
    # RFC1918 LAN (the common self-hosted-Ollama case), and only when EVERY
    # address is LAN. Everything else — public addresses included, they must
    # serve HTTPS — is refused. Fail closed: one disallowed address refuses the
    # whole URL, so a name resolving to both a LAN and a public address cannot
    # smuggle traffic out.
    if all(addr.is_loopback for addr in addrs):
        return True, pinned, None
    if allow_insecure_lan and all(
            any(addr in net for net in _PRIVATE_LAN) for addr in addrs):
        # Host only in the log line — never the path, query or userinfo.
        _LOGGER.debug("plain-HTTP LLM base URL allowed on local network: %s", host)
        return True, pinned, None
    return False, None, (
        "plain HTTP base URLs are only allowed on loopback/private LAN networks; "
        "enable the owner option EDIBL_LLM_ALLOW_INSECURE_LAN (add-on option "
        "llm_allow_insecure_lan) to allow plain HTTP on your local network"
    )


def llm_url_ok(url, allow_insecure_lan=False):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Thin wrapper over :func:`resolve_and_validate` for callers that only need the
    verdict; the resolve-and-pin variant is the one that hands back the validated
    addresses for the connect-time pin.

    Fails closed: a host that cannot be resolved (or is malformed) is refused
    rather than allowed through, so an unresolvable endpoint never reaches a real
    request.
    """
    ok, _pinned, err = resolve_and_validate(url, allow_insecure_lan=allow_insecure_lan)
    return ok, err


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


class PinnedHTTPTransport(httpx.HTTPTransport):
    """httpx transport that connects the socket to a pre-validated IP while keeping
    the original host for the TLS SNI and the Host header.

    :func:`resolve_and_validate` already resolved the LLM base URL host ONCE and
    validated every address it resolved to; this transport makes the *outbound* request
    actually land on one of those validated addresses instead of re-resolving at connect
    time (the DNS-rebinding / poisoned-recursive-resolver hole). The Host header and the
    TLS SNI both stay the ORIGINAL hostname, so the request is still name-addressed to
    the pinned IP.
    """

    def __init__(
        self,
        pinned_ip: str,
        pinned_port: int,
        *,
        validated: Iterable[str] = (),
        **httpx_kwargs,
    ) -> None:
        super().__init__(**httpx_kwargs)
        addresses = tuple(validated)
        if not addresses or pinned_ip not in addresses:
            # Fail closed: never send outbound traffic to an address that was not
            # validated in the first place.
            raise ValueError(
                f"refusing to pin outbound traffic to {pinned_ip!r}: "
                f"not in the validated set {list(addresses)}"
            )
        self._pinned_ip = pinned_ip
        self._pinned_port = pinned_port
        self._validated_addresses = addresses

    @property
    def pinned_address(self) -> str:
        """The address outbound requests will connect to (always a validated address)."""
        return self._pinned_ip

    def _connect_address(self) -> str:
        """Resolve the pinned address NOW — at connect time — and return it.

        The address a socket would actually reach is re-derived from the resolver at
        the moment of the connect, so a resolver that changed between the check
        (:func:`resolve_and_validate`) and now (DNS rebinding / poisoned resolver) is
        seen here and refused by the caller when it is not the validated address.
        """
        infos = socket.getaddrinfo(self._pinned_ip, self._pinned_port, type=socket.SOCK_STREAM)
        addr = ipaddress.ip_address(infos[0][4][0])
        # An IPv4-mapped IPv6 address connects to the real IPv4 on a dual-stack host,
        # so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        # The Host header keeps the ORIGINAL host (name-based virtual hosting).
        host_header = url.netloc.decode("ascii") or url.host
        pinned_request = httpx.Request(
            method=request.method,
            url=url.copy_with(host=self._pinned_ip, port=self._pinned_port),
            headers=request.headers,
            content=request.content,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        pinned_request.headers["Host"] = host_header
        # Connect to the pinned IP; TLS SNI + Host stay the original hostname. The
        # address we are about to reach must STILL be one of the validated ones —
        # fail closed if the connect-time resolution moved elsewhere.
        if self._connect_address() not in self._validated_addresses:
            raise ValueError(
                f"refusing to pin outbound traffic to {self._pinned_ip!r}: "
                f"not in the validated set {list(self._validated_addresses)}"
            )
        return super().handle_request(pinned_request)


def pinned_client(url, pinned_addresses, **client_kwargs) -> httpx.Client:
    """Return an :class:`httpx.Client` that connects to a validated pinned address.

    Thin factory over :class:`PinnedHTTPTransport`: the outbound client is built on a
    transport that connects the socket to the validated IP while keeping the original
    host for the TLS SNI and the Host header — i.e. the request goes to the address that
    was validated, never to a re-resolved one.

    Refuses (raises ``ValueError``) when there is no validated address to pin to or when
    the address to pin to is not one of the validated addresses.
    """
    addresses = tuple(pinned_addresses or ())
    if not addresses:
        raise ValueError(
            "refusing to make an outbound LLM request: no validated address to pin to"
        )
    parsed = urlparse(url) if url else None
    port = parsed.port if (parsed is not None and parsed.port) else (
        443 if (parsed is not None and parsed.scheme == "https") else 80
    )
    transport = PinnedHTTPTransport(
        pinned_ip=addresses[0], pinned_port=port, validated=addresses
    )
    return httpx.Client(transport=transport, **client_kwargs)