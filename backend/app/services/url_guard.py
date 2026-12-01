"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Blocks link-local (notably the cloud metadata endpoint 169.254.169.254 / fe80::)
while still allowing loopback and private LAN, where a self-hosted Ollama
legitimately runs.

Outbound calls against such a URL go through :func:`guarded_request` /
:func:`guarded_stream` / :func:`guarded_get`: the host is resolved once, the
resolved addresses are checked against the same policy, the request is sent over a
transport pinned to that address (no re-resolve at connect time), and redirects are
followed manually — each ``Location`` is resolved and re-validated before anything is
sent to it, and the loop is bounded. ``llm_url_ok`` remains the single policy gate.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _is_link_local(addr) -> bool:
    """True when ``addr`` is link-local (the cloud metadata endpoint). An IPv4-mapped
    IPv6 address (::ffff:169.254.169.254) connects to the real IPv4 on a dual-stack
    host, so test the mapped v4, not the v6 wrapper."""
    addr = addr.ipv4_mapped if addr.version == 6 and addr.ipv4_mapped is not None else addr
    return addr.is_link_local


def _host_blocked(host) -> bool:
    """True when any address ``host`` resolves to is link-local.

    An unresolvable host is not blocked here — the real request fails on its own.
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    return any(_is_link_local(ipaddress.ip_address(info[4][0])) for info in infos)


def llm_url_ok(url):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Checks the resolved address now; the guarded request path pins the resolved
    address for the duration of the call (see :func:`guarded_request`), so the
    check cannot be dodged by a re-resolve mid-flight.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "base URL must be http or https"
    host = parsed.hostname
    if not host:
        return False, "base URL has no host"
    if _host_blocked(host):
        return False, "base URL host is not allowed"
    return True, None


class _PinnedAddressTransport(httpx.BaseTransport):
    """httpx transport that connects to ONE resolved address — never re-resolving.

    The Host header / TLS SNI keep the original hostname (the headers travel with
    the request untouched); only the socket destination is pinned to ``host``.
    """

    def __init__(self, host: str, verify: bool = True):
        self._host = host
        self._inner = httpx.HTTPTransport(verify=verify)

    @property
    def host(self) -> str:
        return self._host

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url.copy_with(host=self._host)
        return self._inner.handle_request(
            httpx.Request(request.method, url, headers=request.headers, stream=request.stream)
        )


def _pinned_address(url) -> str:
    """The single address ``url`` will connect to: its first resolved, allowed one.

    Resolved once per call; link-local (or worse) addresses are refused. An
    unresolvable host is returned as-is so the real request fails naturally.
    """
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return host
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if not addr.is_link_local:
            return str(addr)
    raise ValueError("refusing to reach that base URL: base URL host is not allowed")


def _pinned_transport(url) -> httpx.BaseTransport:
    """Transport for ``url``, connected to the address it was checked against."""
    return _PinnedAddressTransport(_pinned_address(url))


def _guarded_client(url, timeout=None, transport=None) -> httpx.Client:
    """Fail-closed httpx client for ``url``: the resolved address is pinned (see
    :func:`_pinned_transport`) and redirects are never auto-followed."""
    return httpx.Client(
        transport=transport if transport is not None else _pinned_transport(url),
        follow_redirects=False,
        timeout=timeout,
    )


def _send(client, method, url, headers, json, params):
    """One request through ``client`` (the client is built with ``follow_redirects``
    disabled; redirects are followed by hand in the guarded loops)."""
    if method == "GET":
        return client.get(url, headers=headers, params=params)
    if method == "POST":
        return client.post(url, headers=headers, json=json)
    if method == "PUT":
        return client.put(url, headers=headers, json=json)
    return client.request(method, url, headers=headers, json=json, params=params)


def guarded_request(method, url, headers=None, json=None, params=None, timeout=None,
                    transport=None) -> httpx.Response:
    """Send one request against an owner-supplied LLM URL, following redirects manually.

    Fail closed through :func:`llm_url_ok` (the single policy gate), then send with
    ``follow_redirects`` disabled and follow 3xx responses by hand: the ``Location``
    target is resolved and re-validated before anything is sent to it, and the loop
    is bounded by :data:`MAX_REDIRECTS`.
    """
    ok, err = llm_url_ok(url)
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")

    with _guarded_client(url, timeout=timeout, transport=transport) as client:
        current, method_, body_, params_, followed = url, method, json, params, 0
        while True:
            resp = _send(client, method_, current, headers, body_, params_)
            if resp.status_code not in _REDIRECT_STATUSES:
                return resp
            if followed >= MAX_REDIRECTS:
                raise ValueError(f"refusing to follow redirect from {current}: too many redirects")
            location = resp.headers.get("location")
            if not location:
                raise ValueError(f"refusing to follow redirect from {current}: no Location")
            target = urljoin(current, location)
            ok_t, err_t = llm_url_ok(target)
            if not ok_t:
                raise ValueError(f"refusing to follow redirect to {target}: {err_t}")
            followed += 1
            current = target
            # 301/302/303 answer to a new GET; 307/308 replay the method + body.
            if resp.status_code in (301, 302, 303):
                method_, body_, params_ = "GET", None, None


def guarded_stream(method, url, headers=None, json=None, params=None, timeout=None,
                   transport=None) -> httpx.Response:
    """Streaming variant of :func:`guarded_request` — same fail-closed policy, pinned
    address and manual redirect loop, but the response body is STREAMED (the chat SSE
    path) instead of buffered. ``follow_redirects`` stays off; every ``Location`` is
    resolved + re-validated before anything is sent to it, and the loop is bounded."""
    ok, err = llm_url_ok(url)
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")

    with _guarded_client(url, timeout=timeout, transport=transport) as client:
        current, method_, body_, params_, followed = url, method, json, params, 0
        while True:
            resp = client.send(
                client.build_request(method_, current, headers=headers, json=body_, params=params_),
                stream=True,
            )
            status = resp.status_code
            if status not in _REDIRECT_STATUSES:
                return resp
            location = resp.headers.get("location")
            resp.close()
            if followed >= MAX_REDIRECTS:
                raise ValueError(f"refusing to follow redirect from {current}: too many redirects")
            if not location:
                raise ValueError(f"refusing to follow redirect from {current}: no Location")
            target = urljoin(current, location)
            ok_t, err_t = llm_url_ok(target)
            if not ok_t:
                raise ValueError(f"refusing to follow redirect to {target}: {err_t}")
            followed += 1
            current = target
            # 301/302/303 answer to a new GET; 307/308 replay the method + body.
            if status in (301, 302, 303):
                method_, body_, params_ = "GET", None, None


def guarded_get(url, headers=None, params=None, timeout=None, transport=None) -> httpx.Response:
    """GET against an owner-supplied LLM URL, policy-guarded + manually redirected."""
    return guarded_request("GET", url, headers=headers, params=params, timeout=timeout,
                           transport=transport, json=None)
