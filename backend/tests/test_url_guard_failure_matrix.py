"""The URL-guard failure matrix: one named, parametrized case per refused branch.

Each case pins ONE branch of the fail-closed SSRF guarantee in
``app.services.url_guard`` (plus the caller-side signalling), using mocked DNS and a
fake transport — never real network. The ``<branch>`` ids make the branch under test
explicit so a mutation of that branch is guaranteed to flip its own case red.

Branches:

  (a) a redirect hop to a link-local / reserved address is refused AT the hop;
  (b) a cross-origin redirect that would strip credentials is refused / performed
      credential-free (idea 72 scope: test + flag);
  (c) a getaddrinfo failure fails the guard closed (never ``(True, None)``);
  (d) a pinned-IP connect failure is signalled by the caller, never a silent fallback;
  (e) IPv6 literals, IPv4-mapped IPv6 and the fe80:: link-local are refused/handled;
  (f) DNS rebinding (public answer, private connect address) is refused per hop.
"""
import socket

import httpx
import pytest

from app.services import url_guard
from app.services.url_guard import (
    GuardedTransport,
    UrlBlockedError,
    llm_client,
    llm_url_ok,
    resolve_and_pin,
)

METADATA = "169.254.169.254"
LAN_HOST = "llm.local"
LAN_IP = "192.168.1.9"
PUBLIC_HOST = "provider.example.com"
PUBLIC_IP = "8.8.8.8"


# --------------------------------------------------------------------------
# Fakes — mocked DNS + fake transport, zero real network
# --------------------------------------------------------------------------

class _FakeTransport:
    """Stands in for httpx's real transport: scripted responses, records the URLs hit."""

    def __init__(self, handler):
        self._handler = handler
        self.requests = []

    def handle_request(self, request):
        self.requests.append(request)
        return self._handler(request)

    def close(self):
        pass


def _fake_dns(monkeypatch, mapping=None):
    """Every host resolves per ``mapping`` (host -> address); unmapped hosts -> loopback."""
    state = dict(mapping or {})

    def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        fam = family or (socket.AF_INET6 if ":" in str(host) else socket.AF_INET)
        addr = state.get(str(host), "127.0.0.1")
        return [(fam, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    return state


def _guarded(handler):
    """An llm_client (guarded transport mounted) backed by the fake transport."""
    guard = GuardedTransport()
    guard._inner = _FakeTransport(handler)
    return llm_client(timeout=5.0, mounts={"": guard})


# --------------------------------------------------------------------------
# (a) redirect hop to a link-local / reserved address refused at the hop
# --------------------------------------------------------------------------

def test_a_redirect_hop_to_a_link_local_address_is_refused_at_the_hop(monkeypatch):
    """The follow must re-validate every hop: a 302 from the LAN Ollama onto the
    cloud-metadata / link-local address never reaches the socket."""
    _fake_dns(monkeypatch, {LAN_HOST: LAN_IP, METADATA: METADATA})
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(
            302, headers={"location": f"http://{METADATA}/latest/meta-data/"}, request=request
        )

    client = _guarded(handler)
    with pytest.raises(UrlBlockedError):
        with client:
            client.get(f"http://{LAN_HOST}:11434/api/chat")
    # Only the first (allowed) URL was ever sent — the blocked hop was refused, not followed.
    assert requested == [f"http://{LAN_HOST}:11434/api/chat"]


# --------------------------------------------------------------------------
# (b) cross-origin redirect that would strip credentials: refused / flagged
# --------------------------------------------------------------------------

@pytest.mark.parametrize("location,should_refuse", [
    pytest.param(
        f"http://{PUBLIC_HOST}/v1/chat", False,
        id="b_cross_origin_public_hop_strips_credentials",
    ),
    pytest.param(
        f"http://{METADATA}/latest/meta-data/", True,
        id="b_cross_origin_blocked_hop_refused",
    ),
], ids=["b-cross-origin-public-hop-strips-credentials", "b-cross-origin-blocked-hop-refused"])
def test_b_cross_origin_redirect_hop_never_carries_credentials(monkeypatch, location, should_refuse):
    """A cross-origin redirect changes origin, so httpx drops the Authorization
    header before the hop. The guard still re-validates the hop target: a blocked
    cross-origin target is refused, a public one is followed credential-free."""
    _fake_dns(
        monkeypatch,
        {LAN_HOST: LAN_IP, PUBLIC_HOST: PUBLIC_IP, METADATA: METADATA},
    )
    requested = []

    def handler(req):
        requested.append(req)
        if len(requested) == 1:     # first hop -> redirect; the follow-up -> a real response
            return httpx.Response(302, headers={"location": location}, request=req)
        return httpx.Response(200, json={"ok": True}, request=req)

    client = _guarded(handler)
    if should_refuse:
        with pytest.raises(UrlBlockedError):
            with client:
                client.get(f"http://{LAN_HOST}:11434/api/chat", headers={"Authorization": "Bearer secret"})
        assert len(requested) == 1          # refused at the hop — nothing followed
        return
    with client:
        client.get(f"http://{LAN_HOST}:11434/api/chat", headers={"Authorization": "Bearer secret"})
    assert len(requested) == 2              # allowed: followed, credential stripped
    hop = requested[1]
    assert str(hop.url).startswith(f"http://{PUBLIC_HOST}")
    assert hop.headers.get("Authorization") is None


# --------------------------------------------------------------------------
# (c) getaddrinfo raising -> fail closed (never (True, None))
# --------------------------------------------------------------------------

def test_c_getaddrinfo_failure_fails_closed_not_fail_open(monkeypatch):
    def boom(host, port, family=0, type=0, proto=0, flags=0):
        raise OSError("name resolution failed")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    ok, err = llm_url_ok(f"http://{PUBLIC_HOST}.invalid/v1")
    assert ok is False                    # NOT (True, None) — fail closed
    assert err

    ok, err, pinned = resolve_and_pin(f"http://{PUBLIC_HOST}.invalid/v1")
    assert ok is False
    assert pinned is None


# --------------------------------------------------------------------------
# (d) pinned-IP connect raising -> signalled by the caller, no silent fallback
# --------------------------------------------------------------------------

def test_d_pinned_ip_connect_failure_is_signalled_not_silently_fell_back(monkeypatch):
    _fake_dns(monkeypatch, {"127.0.0.1": "127.0.0.1"})

    class _RefusingTransport:
        def handle_request(self, request):
            raise ConnectionRefusedError("connection refused")

        def close(self):
            pass

    guard = GuardedTransport()
    guard._inner = _RefusingTransport()
    with pytest.raises(UrlBlockedError):
        guard.handle_request(httpx.Request("GET", "http://127.0.0.1:11434/api/chat"))


# --------------------------------------------------------------------------
# (e) IPv6 literal / IPv4-mapped IPv6 / fe80:: refused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url,expect_refused", [
    pytest.param("http://[fe80::1]:11434/", True, id="e-ipv6-link-local-literal-refused"),
    pytest.param("http://[2001:db8::5]:11434/", False, id="e-global-ipv6-literal-allowed"),
    pytest.param(f"http://[::ffff:{METADATA}]/", True, id="e-ipv4-mapped-ipv6-refused"),
])
def test_e_ipv6_shapes_refuse_the_dangerous_ones(monkeypatch, url, expect_refused):
    _fake_dns(
        monkeypatch,
        {
            "fe80::1": "fe80::1",
            "2001:db8::5": "2001:db8::5",
            f"::ffff:{METADATA}": f"::ffff:{METADATA}",
        },
    )
    ok, err = llm_url_ok(url)
    if expect_refused:
        assert ok is False
        assert err
    else:
        assert ok is True
        assert err is None


# --------------------------------------------------------------------------
# (f) DNS rebinding: public answer then private connect address -> per-hop refuse
# --------------------------------------------------------------------------

def test_f_dns_rebinding_public_answer_then_private_connect_is_refused(monkeypatch):
    """A host validated as public may be re-bound to a private / link-local address
    before the connect happens. The per-hop re-check must refuse, not just the first answer."""
    state = _fake_dns(monkeypatch, {PUBLIC_HOST: PUBLIC_IP})
    requested = []

    def handler(request):
        requested.append(str(request.url))
        # Re-bind the name to a private (here: link-local) address before the hop is followed.
        state[PUBLIC_HOST] = METADATA
        return httpx.Response(302, headers={"location": f"http://{PUBLIC_HOST}/admin"}, request=request)

    client = _guarded(handler)
    # First pass: public answer -> allowed, pinned. The hop then re-resolves the
    # re-bound name, which must be refused before the request is sent.
    with pytest.raises(UrlBlockedError):
        with client:
            client.get(f"http://{PUBLIC_HOST}/v1/chat")
    assert len(requested) == 1          # the rebound hop was refused before it was sent
