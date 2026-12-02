"""SSRF policy: the consolidated ``resolve_and_pin`` entry point + per-hop re-check.

Failure matrix for ``app.services.url_policy`` (the single source of truth for
outbound-URL policy), mirroring the red/green baseline the redirect/pinning work
was written against:

1. bad scheme (e.g. ``ftp://``) → refused, never reaches a socket.
2. no host in the URL → refused.
3. unresolvable host → refused (fail closed on DNS error).
4. link-local / reserved range (cloud metadata class) → refused.
5. IPv4-mapped IPv6 (``::ffff:169.254.169.254``) → unwrapped, then refused.
6. loopback / private LAN → allowed, with the resolved address pinned.

Plus the per-hop redirect contract: the same entry point re-runs on every hop, an
unsafe hop fails closed, and a cross-origin hop drops credential headers.
"""
import socket

import httpx
import pytest

from app.services import url_policy
from app.services.url_policy import resolve_and_pin


def test_url_policy_resolve_and_pin_allows_loopback_and_pins_the_address():
    """The (host, ip, error) contract: allowed → error None, ip is the pinned address."""
    host, ip, error = resolve_and_pin("http://127.0.0.1:11434")
    assert error is None
    assert host == "127.0.0.1"
    assert ip == "127.0.0.1"


def test_url_policy_resolve_and_pin_allows_private_lan_and_pins():
    host, ip, error = resolve_and_pin("http://192.168.1.50:11434")
    assert error is None
    assert ip == "192.168.1.50"
    assert host == "192.168.1.50"


def test_url_policy_resolve_and_pin_refuses_link_local():
    host, ip, error = resolve_and_pin("http://169.254.169.254/latest/meta-data/")
    assert error is not None
    assert ip is None
    assert host == "169.254.169.254"


def test_url_policy_resolve_and_pin_refuses_unsafe_scheme():
    host, ip, error = resolve_and_pin("ftp://example.com")
    assert error is not None
    assert ip is None


def test_url_policy_resolve_and_pin_refuses_hostless_url():
    host, ip, error = resolve_and_pin("http:///api")
    assert error is not None
    assert ip is None


def test_url_policy_resolve_and_pin_fails_closed_on_dns_error(monkeypatch):
    """Fail closed: an unresolvable host is refused, never allowed through."""

    def _boom(*args, **kwargs):
        raise OSError("name resolution unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    host, ip, error = resolve_and_pin("http://no-such-host.invalid")
    assert error is not None
    assert ip is None
    assert host == "no-such-host.invalid"


def test_url_policy_resolve_and_pin_unwraps_ipv4_mapped_ipv6_and_refuses():
    """::ffff:169.254.169.254 is the IPv4-mapped cloud metadata endpoint → refused."""
    host, ip, error = resolve_and_pin("http://[::ffff:169.254.169.254]/")
    assert error is not None
    assert ip is None


def test_url_policy_llm_url_ok_is_a_thin_verdict_over_resolve_and_pin():
    assert url_policy.llm_url_ok("http://127.0.0.1:11434") == (True, None)
    ok, err = url_policy.llm_url_ok("http://169.254.169.254")
    assert ok is False
    assert err is not None


def _hop_request(url, headers=None):
    return httpx.Request("GET", url, headers=headers or {})


def test_url_policy_hop_hook_same_origin_keeps_credentials():
    hook = url_policy.llm_hop_hook("http://127.0.0.1:11434")
    req = _hop_request(
        "http://127.0.0.1:11434/v1/chat",
        {"Authorization": "Bearer secret", "X-Api-Key": "key", "Cookie": "a=b"},
    )
    hook(req)  # initial hop: allowed, same origin → credentials forwarded
    assert req.headers["Authorization"] == "Bearer secret"


def test_url_policy_hop_hook_cross_origin_hop_strips_credentials():
    hook = url_policy.llm_hop_hook("http://127.0.0.1:11434")
    req = _hop_request(
        "http://8.8.8.8/v1/chat",
        {"Authorization": "Bearer secret", "X-Api-Key": "key", "Cookie": "a=b"},
    )
    hook(req)  # cross-origin redirect target: strip every credential-bearing header
    assert "Authorization" not in req.headers
    assert "X-Api-Key" not in req.headers
    assert "Cookie" not in req.headers


def test_url_policy_hop_hook_fails_closed_on_unsafe_target(monkeypatch):
    def _boom(*args, **kwargs):
        raise OSError("name resolution unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    hook = url_policy.llm_hop_hook("http://127.0.0.1:11434")
    req = _hop_request("http://no-such-host.invalid/v1/chat")
    with pytest.raises(ValueError, match="refusing to reach"):
        hook(req)


# --- Failure matrix: redirect targets, DNS rebinding, IPv6, pinning, connect ----

_METADATA = "169.254.169.254"
_LAN = "192.168.1.50"


def _llm_client_for(handler, base_url="http://127.0.0.1:11434"):
    """An httpx client wired to the policy hook through a MockTransport (no real socket)."""
    return httpx.Client(
        timeout=5,
        follow_redirects=True,
        transport=httpx.MockTransport(handler),
        event_hooks={"request": [url_policy.llm_hop_hook(base_url)]},
    )


def test_url_policy_redirect_to_private_ip_is_refused_before_following():
    """Failure matrix: a 302 onto a private-class (cloud metadata / link-local) target is
    refused before the chain is followed — the initial hop validated clean, but the unsafe
    redirect hop must fail closed rather than connect."""
    hops = []

    def handler(request):
        hops.append(str(request.url))
        return httpx.Response(302, headers={"Location": f"http://{_METADATA}/latest/meta-data/"})

    with _llm_client_for(handler) as client:
        with pytest.raises(ValueError, match="refusing to reach"):
            client.post("http://127.0.0.1:11434/api/chat", json={"a": 1})
    assert len(hops) == 1, "unsafe redirect target was never contacted"


def test_url_policy_redirect_to_allowed_private_ip_is_followed_and_strips_credentials():
    """Allow-side twin of the redirect refusal: a redirect onto a private LAN target is
    allowed and followed, with credentials dropped on the cross-origin hop."""
    hops = []

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if len(hops) == 1:
            return httpx.Response(302, headers={"Location": f"http://{_LAN}:11434/api/chat"})
        return httpx.Response(200, json={"ok": True})

    with _llm_client_for(handler) as client:
        r = client.post(
            "http://127.0.0.1:11434/api/chat",
            headers={
                "Authorization": "Bearer secret",
                "Content-Type": "application/json",
                "X-Api-Key": "k",
                "Cookie": "a=b",
            },
            json={"a": 1},
        )
    assert r.status_code == 200
    assert len(hops) == 2
    assert "authorization" not in hops[1][1]
    assert "x-api-key" not in hops[1][1]
    assert "cookie" not in hops[1][1]


def test_url_policy_dns_rebinding_public_then_private_is_pinned_to_validated(monkeypatch):
    """Failure matrix: DNS rebinding between validate and connect — the getaddrinfo answer
    carries a public address then a private one, and the guard pins the first (validated)
    address instead of letting the answer move the connect target."""

    def _answers(*addrs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (a, 0))
            for a in addrs
        ]

    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, family=0, type=0, proto=0, flags=0: _answers("8.8.8.8", "10.0.0.5"),
    )
    host, ip, error = resolve_and_pin("http://example.com")
    assert error is None
    assert ip == "8.8.8.8"


def test_url_policy_mixed_getaddrinfo_answer_public_then_blocked_is_refused(monkeypatch):
    """Failure matrix: the same rebinding-style answer, when it turns out to carry a
    blocked (private-class / cloud-metadata) address, is refused."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, family=0, type=0, proto=0, flags=0: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (_METADATA, 0)),
        ],
    )
    host, ip, error = resolve_and_pin("http://example.com")
    assert error is not None
    assert ip is None


def test_url_policy_allows_ipv6_loopback_and_pins_the_address():
    """Failure matrix: IPv6 is in scope — a v6 loopback literal is allowed and pinned."""
    host, ip, error = resolve_and_pin("http://[::1]:8080")
    assert error is None
    assert ip == "::1"
    assert host == "::1"


def test_url_policy_refuses_ipv6_link_local_and_allows_mapped_private():
    """Failure matrix: IPv6 — a v6 link-local address is refused, and an IPv4-mapped IPv6
    address is unwrapped before the private-range test (mapped metadata refused, mapped
    private LAN allowed)."""
    host, ip, error = resolve_and_pin("http://[fe80::1]/")
    assert error is not None
    assert ip is None

    host, ip, error = resolve_and_pin("http://[::ffff:192.168.1.50]/")
    assert error is None
    assert ip == "192.168.1.50"


def test_url_policy_pinned_ip_connect_failure_fails_closed():
    """Failure matrix: a hop onto an allowed-but-unreachable pinned address propagates the
    connect failure — the guard fails closed, it never falls through to another address."""
    hops = {"n": 0}

    def handler(request):
        if hops["n"] == 0:
            hops["n"] += 1
            return httpx.Response(302, headers={"Location": f"http://{_LAN}:9/api/chat"})
        raise httpx.ConnectError("connect refused", request=request)

    with _llm_client_for(handler) as client:
        with pytest.raises(httpx.ConnectError):
            client.post("http://127.0.0.1:11434/api/chat", json={"a": 1})


def test_url_policy_url_guard_wrapper_fail_closed_on_dns_error(monkeypatch):
    """The historical wrapper (``app.services.url_guard``) is a thin re-export of the
    consolidated policy and must keep answering the same accept/reject questions."""
    from app.services import url_guard

    ok, err = url_guard.llm_url_ok("http://127.0.0.1:11434")
    assert ok is True
    assert err is None
    ok, err = url_guard.llm_url_ok("http://169.254.169.254")
    assert ok is False
    assert err is not None
    ok, err = url_guard.llm_url_ok("ftp://example.com")
    assert ok is False

    def _boom(*args, **kwargs):
        raise OSError("name resolution unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    ok, err = url_guard.llm_url_ok("http://no-such-host.invalid")
    assert ok is False
    assert err is not None
