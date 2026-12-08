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
sent to it, and the loop is bounded. ``llm_url_ok`` remains the gate for the
operator-set base URL; redirect HOPS are held to a stricter policy
(:func:`_hop_url_ok`): the hop target is chosen by the remote server, not the
operator, so it must resolve to public-internet space only — no link-local, private
or reserved address — and a hop that re-resolves into a blocked range between
validation and connect fails closed.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_LOGGER = logging.getLogger("edibl.url_guard")


def _is_link_local(addr) -> bool:
    """True when ``addr`` is link-local (the cloud metadata endpoint). An IPv4-mapped
    IPv6 address (::ffff:169.254.169.254) connects to the real IPv4 on a dual-stack
    host, so test the mapped v4, not the v6 wrapper."""
    addr = addr.ipv4_mapped if addr.version == 6 and addr.ipv4_mapped is not None else addr
    return addr.is_link_local


def _host_blocked(host) -> bool:
    """True when any address ``host`` resolves to is link-local.

    An unresolvable host is not blocked here — there is no resolved address to be
    link-local — but the guarded request path refuses to resolve-and-pin such a host
    and fails closed instead of letting the real request through (see
    :func:`_pinned_address`).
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
    check cannot be dodged by a re-resolve mid-flight. The guarded path itself fails
    closed when a host cannot be resolved to a usable address (see
    :func:`_pinned_address`).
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


def _hop_target_blocked(addr) -> bool:
    """True when a redirect hop must not be taken to this address.

    Stricter than the base-URL policy: link-local (the cloud metadata endpoint),
    private LAN, loopback and reserved ranges are all refused. The base URL is
    operator-set and may deliberately point at a LAN/self-hosted host; a redirect
    target is chosen by the REMOTE server, so following one into the operator's
    private network (or onto the Edibl host itself, or at the metadata service)
    would let a compromised or spoofed endpoint pivot the request — API-key
    header and all — somewhere the operator never chose.
    """
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_link_local or addr.is_private or addr.is_reserved


def _hop_url_ok(url):
    """Policy for a REDIRECT TARGET: the llm_url_ok checks (http/https, named host,
    resolvable) PLUS no link-local/private/reserved resolution
    (:func:`_hop_target_blocked`).

    Fail closed on unresolvable targets — a hop that cannot be validated is a hop
    that is not taken.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "redirect target must be http or https"
    host = parsed.hostname
    if not host:
        return False, "redirect target has no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False, f"redirect target {host} could not be resolved"
    if not infos:
        return False, f"redirect target {host} could not be resolved"
    for info in infos:
        if _hop_target_blocked(ipaddress.ip_address(info[4][0])):
            return False, "redirect target must not be a private, reserved or link-local address"
    return True, None


class _PinnedAddressTransport(httpx.BaseTransport):
    """httpx transport that connects to ONE resolved address — never re-resolving.

    TLS SNI and the certificate hostname are checked against ``hostname`` — the name
    the guard validated — while only the socket destination is pinned to ``host``. The
    ``Host`` header rides on the request (it is set from the URL at prepare time), so it
    names the original host too; only the connect target is the pinned address.
    """

    def __init__(self, host: str, hostname: str | None = None, verify: bool = True):
        self._host = host
        self._hostname = hostname
        self._inner = httpx.HTTPTransport(verify=verify)

    @property
    def host(self) -> str:
        return self._host

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url.copy_with(host=self._host)
        pinned = httpx.Request(request.method, url, headers=request.headers, stream=request.stream)
        if self._hostname:
            pinned.extensions["sni_hostname"] = self._hostname
        return self._inner.handle_request(pinned)


def _pinned_address(url, hop=False) -> str:
    """The single address ``url`` will connect to: its first resolved, allowed one.

    Resolved once per call and re-checked against the policy; an unresolvable host
    fails closed, and a host whose addresses are all link-local is refused.

    With ``hop=True`` the stricter redirect-target policy also applies: ANY
    link-local/private/reserved resolution rejects the pin. A target that
    re-resolves into a blocked range between validation and connect (classic DNS
    rebinding) fails closed here instead of being pinned to the re-bound address.
    """
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"refusing to reach that base URL: {host} could not be resolved") from exc
    addrs = []
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real IPv4
        # on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        addrs.append(addr)
    if hop:
        for addr in addrs:
            if _hop_target_blocked(addr):
                raise ValueError(
                    f"refusing to follow redirect to {url}: the redirect target "
                    "resolved to a private, reserved or link-local address"
                )
        if addrs:
            return str(addrs[0])
        raise ValueError(f"refusing to follow redirect to {url}: {host} could not be resolved")
    for addr in addrs:
        if not addr.is_link_local:
            return str(addr)
    raise ValueError("refusing to reach that base URL: base URL host is not allowed")


def _pinned_transport(url, hop=False) -> httpx.BaseTransport:
    """Transport for ``url``, connected to the address it was checked against."""
    return _PinnedAddressTransport(_pinned_address(url, hop=hop),
                                   hostname=urlparse(url).hostname)


def _guarded_client(url, timeout=None, transport=None, hop=False) -> httpx.Client:
    """Fail-closed httpx client for ``url``: the resolved address is pinned (see
    :func:`_pinned_transport`) and redirects are never auto-followed. ``hop=True``
    applies the stricter redirect-target policy to the pin."""
    return httpx.Client(
        transport=transport if transport is not None else _pinned_transport(url, hop=hop),
        follow_redirects=False,
        timeout=timeout,
    )


def _emit_redirect_blocked(original_url, target_url, reason) -> None:
    """Structured, secret-free ``redirect blocked`` event.

    Carries the original host, the target host and the reason — and nothing that could
    carry a credential or a raw URL — before the caller fails the request closed.
    """
    _LOGGER.warning(
        "url_guard redirect blocked: from=%s to=%s reason=%s",
        urlparse(original_url).hostname or "",
        urlparse(target_url).hostname or "",
        reason,
    )


def _take_hop(current: str, resp, followed: int):
    """Work out the next redirect hop, refusing (fail closed) when it must not be taken.

    ``followed`` counts hops already taken. Returns ``(next_url, followed + 1)`` for a
    redirect that may be followed; raises a ``ValueError`` — after emitting the
    structured ``redirect blocked`` event — when the redirect budget is exhausted, the
    response carries no ``Location``, or the target fails the guard policy.
    """
    if followed >= MAX_REDIRECTS:
        _emit_redirect_blocked(current, current, f"too many redirects (cap {MAX_REDIRECTS})")
        raise ValueError(f"refusing to follow redirect from {current}: too many redirects")
    location = resp.headers.get("location")
    if not location:
        _emit_redirect_blocked(current, current, "redirect response carried no Location")
        raise ValueError(f"refusing to follow redirect from {current}: no Location")
    target = urljoin(current, location)
    ok_t, err_t = _hop_url_ok(target)
    if not ok_t:
        _emit_redirect_blocked(current, target, err_t or "redirect target not allowed")
        raise ValueError(f"refusing to follow redirect to {target}: {err_t}")
    # Fail closed twice over: the hop must resolve to a usable, policy-allowed
    # address before anything is sent to it (an unresolvable name must not slip
    # through a lenient policy read), and the address the CONNECT will pin to must
    # itself pass the hop policy — a target that rebinds from a public IP into a
    # private/link-local range right after the check fails closed here (DNS
    # rebinding between validation and connect).
    try:
        _pinned_address(target, hop=True)
    except ValueError:
        _emit_redirect_blocked(current, target, "redirect target re-resolved to a blocked address")
        raise
    return target, followed + 1


def guarded_request(method, url, headers=None, json=None, params=None, timeout=None,
                    transport=None) -> httpx.Response:
    """Send one request against an owner-supplied LLM URL, following redirects manually.

    Fail closed through :func:`llm_url_ok` (the base-URL policy gate), then send with
    ``follow_redirects`` disabled and follow 3xx responses by hand: every ``Location``
    is resolved and re-validated (see :func:`_take_hop`) before anything is sent to it,
    and the loop is bounded by :data:`MAX_REDIRECTS`. Each hop runs on a client pinned
    to that hop's validated address, so a redirect lands on a freshly resolved, checked
    and pinned address rather than reusing the previous hop's transport.
    """
    ok, err = llm_url_ok(url)
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")

    current, method_, body_, params_, followed = url, method, json, params, 0
    client = _guarded_client(url, timeout=timeout, transport=transport)
    try:
        while True:
            resp = client.request(method_, current, headers=headers, json=body_, params=params_)
            if resp.status_code not in _REDIRECT_STATUSES:
                return resp
            current, followed = _take_hop(current, resp, followed)
            # 301/302/303 answer to a new GET; 307/308 replay the method + body.
            if resp.status_code in (301, 302, 303):
                method_, body_, params_ = "GET", None, None
            client.close()
            client = _guarded_client(current, timeout=timeout, transport=transport, hop=True)
    finally:
        client.close()


def guarded_stream(method, url, headers=None, json=None, params=None, timeout=None,
                   transport=None) -> httpx.Response:
    """Streaming variant of :func:`guarded_request` — same fail-closed policy, pinned
    address and manual redirect loop, but the response body is STREAMED (the chat SSE
    path) instead of buffered. ``follow_redirects`` stays off; every ``Location`` is
    resolved + re-validated before anything is sent to it, and the loop is bounded."""
    ok, err = llm_url_ok(url)
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")

    current, method_, body_, params_, followed = url, method, json, params, 0
    client = _guarded_client(url, timeout=timeout, transport=transport)
    try:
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
            current, followed = _take_hop(current, resp, followed)
            # 301/302/303 answer to a new GET; 307/308 replay the method + body.
            if status in (301, 302, 303):
                method_, body_, params_ = "GET", None, None
            client.close()
            client = _guarded_client(current, timeout=timeout, transport=transport, hop=True)
    finally:
        client.close()


def guarded_get(url, headers=None, params=None, timeout=None, transport=None) -> httpx.Response:
    """GET against an owner-supplied LLM URL, policy-guarded + manually redirected."""
    return guarded_request("GET", url, headers=headers, params=params, timeout=timeout,
                           transport=transport, json=None)
