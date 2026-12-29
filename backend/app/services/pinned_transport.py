"""Pinned-IP httpx transport for outbound LLM / sibling traffic.

The base URL is validated (see :mod:`app.services.url_guard` — link-local refused,
loopback + private LAN allowed where a self-hosted Ollama legitimately runs) and
then PINNED: the transport resolves the configured host once, when the client is
built, and dials that address for the configured origin, so a later DNS change
cannot move the request onto a different target.

The pin covers the TCP leg only. The request keeps its configured URL — scheme,
hostname and path — so the ``Host`` header, redirect resolution, the per-hop
policy hook and the logs all still name the configured host, and the TLS
handshake (SNI plus the certificate-chain hostname check) is performed against
that hostname, never the bare pinned IP. A pinned connection therefore still
proves which host it is talking to, and fails closed: any certificate mismatch
or unresolvable host raises, so the connection is refused rather than silently
permitted.

Only the configured origin (host + port) is pinned. A redirect to another origin
is left alone here: the per-hop policy (``url_guard.llm_hop_hook``) judged that
hop, and pinning it to this origin's address would contradict that verdict.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpcore
import httpx

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _resolve(url):
    """Resolve ``url``'s host once: ``(address, host, port)``.

    ``address`` is the bare IP (no IPv6 brackets — it is handed to a socket),
    ``host`` the configured hostname (TLS identity, never the IP).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("base URL must be http or https")
    host = parsed.hostname
    if not host:
        raise ValueError("base URL has no host")
    port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme, 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"base URL host could not be resolved: {host}") from exc
    addr = ipaddress.ip_address(infos[0][4][0])
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return str(addr), host, port


def pin_base_url(url):
    """Resolve ``url``'s host and return ``(pinned_url, original_host)``.

    ``pinned_url`` is ``"<scheme>://<resolved-address>:<port>"`` — the address
    this process connects to. ``original_host`` is the configured hostname,
    retained as the TLS identity.

    Fails closed: an unresolvable / malformed host (or a non-http(s) scheme with
    no host) raises rather than yielding an address we could not validate.
    """
    address, host, port = _resolve(url)
    scheme = urlparse(url).scheme
    if ":" in address:
        # An IPv6 literal must be bracketed in a URL authority, or the port
        # delimiter makes the URL unparseable: https://[::1]:443, never
        # https://::1:443 (which httpx reads as port ':1:443' → InvalidURL).
        return f"{scheme}://[{address}]:{port}", host
    return f"{scheme}://{address}:{port}", host


class _PinnedBackend(httpcore.NetworkBackend):
    """Network backend that dials the pinned address for one configured origin."""

    def __init__(self, address, host, port):
        self._address = address
        self._host = host
        self._port = port
        self._inner = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None,
                    socket_options=None):
        if host == self._host and port == self._port:
            # The configured origin: dial the address resolved when this client
            # was built, not whatever DNS says now.
            host = self._address
        return self._inner.connect_tcp(
            host=host, port=port, timeout=timeout,
            local_address=local_address, socket_options=socket_options)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return self._inner.connect_unix_socket(
            path=path, timeout=timeout, socket_options=socket_options)


class _PinnedHTTPTransport(httpx.HTTPTransport):
    """httpx transport whose TCP leg for one origin goes to the pinned address.

    Only the pool's network backend is replaced: the URL, ``Host`` header, TLS
    SNI/certificate check, redirect handling and error mapping stay httpx's own,
    so the pin is invisible above the socket.
    """

    def __init__(self, address, host, port, verify=True):
        # The same pool httpx itself would build (its default limits, verify and
        # trust_env handling), differing only in the network backend.
        limits = httpx.Limits()
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify, trust_env=True),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            network_backend=_PinnedBackend(address, host, port),
        )


def pinned_client(url, *, timeout=15.0, headers=None, verify=True,
                  follow_redirects=False, max_redirects=None, event_hooks=None):
    """httpx.Client that CONNECTS to the pinned IP of ``url`` while keeping ``url``
    as the request identity (Host header, TLS SNI and certificate hostname).
    Fails closed (raises) on an unresolvable host.

    The client's base URL stays the configured ``url``, so callers keep building
    requests from it (and a base URL's path prefix is preserved); the transport
    substitutes the resolved address when a socket is opened. ``follow_redirects``
    / ``max_redirects`` / ``event_hooks`` pass through to the httpx client so a
    pinned client can also carry the per-hop redirect policy
    (:func:`app.services.url_guard.llm_hop_hook`).
    """
    address, host, port = _resolve(url)
    transport = _PinnedHTTPTransport(address, host, port, verify=verify)
    extra = {} if max_redirects is None else {"max_redirects": max_redirects}
    return httpx.Client(
        base_url=url,
        transport=transport,
        headers=headers or {},
        timeout=timeout,
        verify=verify,
        follow_redirects=follow_redirects,
        event_hooks=event_hooks or {},
        **extra,
    )
