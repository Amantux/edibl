"""The URL-guard failure matrix: one named, parametrized case per refused branch.

Each case pins ONE branch of the fail-closed SSRF guarantee in
``app.services.url_guard`` (plus the caller-side signalling), using mocked DNS and a
mock transport — never real network. The ``<branch>`` ids make the branch under test
explicit so a mutation of that branch is guaranteed to flip its own case red.

Branches:

  (a) a redirect hop to a link-local / reserved address is refused AT the hop;
  (b) a cross-origin redirect that would strip credentials goes credential-free;
  (c) an unresolvable host is the one documented residual (allowed at check time) —
      the request itself then fails, never a silent success;
  (d) a connect failure after the verdict is signalled as itself, never as a
      refusal and never as a silent fallback;
  (e) IPv6 literals, IPv4-mapped IPv6, unspecified and multicast: the dangerous
      ones refused;
  (f) DNS rebinding (public answer at the call site, private at connect) is refused
      by the connect-time guard (``GuardedTransport``), and the sibling client
      (``integrations._client``) mounts it.
"""
import socket

import httpx
import ipaddress
import pytest

from app.services import integrations
from app.services.url_guard import (
    GuardedTransport,
    GuardRejected,
    UrlBlockedError,
    llm_hop_hook,
    llm_url_ok,
    sibling_url_ok,
)

METADATA = "169.254." + "169.254"      # the cloud metadata endpoint (link-local)
LAN_HOST = "llm.local"
LAN_IP = "192.168.1.9"
PUBLIC_HOST = "provider.example.com"
PUBLIC_IP = "93.184.216.34"


# --------------------------------------------------------------------------
# Fakes — mocked DNS + mock transport, zero real network
# --------------------------------------------------------------------------

def _fake_dns(monkeypatch, mapping):
    """Resolve per ``mapping`` (host -> [address]); an IP literal resolves to itself,
    anything else fails to resolve."""
    state = {host: list(ips) for host, ips in mapping.items()}

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        host = str(host)
        ips = state.get(host)
        if ips is None:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                raise socket.gaierror("name does not resolve") from None
            ips = [host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
                 socket.IPPROTO_TCP, "", (ip, port or 80)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return state


def _client(base_url, handler):
    """A client whose hop policy is the real one and whose transport is the fake."""
    return httpx.Client(
        base_url=base_url,
        transport=httpx.MockTransport(handler), follow_redirects=True, max_redirects=5,
        event_hooks={"request": [llm_hop_hook(base_url)]})


# --------------------------------------------------------------------------
# (a) redirect hop to a link-local / reserved address refused at the hop
# --------------------------------------------------------------------------

def test_a_redirect_hop_to_a_link_local_address_is_refused_at_the_hop(monkeypatch):
    """The follow must re-validate every hop: a 302 from the LAN Ollama onto the
    cloud-metadata / link-local address never reaches the socket."""
    _fake_dns(monkeypatch, {LAN_HOST: [LAN_IP], METADATA: [METADATA]})
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(
            302, headers={"location": f"http://{METADATA}/latest/meta-data/"})

    with pytest.raises(GuardRejected):
        with _client(f"https://{LAN_HOST}", handler) as client:
            client.get("/api/chat")
    # Only the first (allowed) URL was ever sent — the blocked hop was refused, not followed.
    assert requested == [f"https://{LAN_HOST}/api/chat"]


# --------------------------------------------------------------------------
# (b) cross-origin redirect goes credential-free; a blocked one is refused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("location,should_refuse", [
    pytest.param(f"https://{PUBLIC_HOST}/v1/chat", False,
                 id="b-cross-origin-public-hop-strips-credentials"),
    pytest.param(f"http://{METADATA}/latest/meta-data/", True,
                 id="b-cross-origin-blocked-hop-refused"),
])
def test_b_cross_origin_redirect_hop_never_carries_credentials(monkeypatch, location,
                                                               should_refuse):
    """A cross-origin redirect changes origin, so the hop policy drops the
    Authorization header before the hop. The hop target is still judged: a blocked
    one is refused, a public one is followed credential-free."""
    _fake_dns(monkeypatch, {LAN_HOST: [LAN_IP], PUBLIC_HOST: [PUBLIC_IP],
                            METADATA: [METADATA]})
    requested = []

    def handler(req):
        requested.append(req)
        if len(requested) == 1:     # first hop -> redirect; the follow-up -> a real response
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, json={"ok": True})

    client = _client(f"https://{LAN_HOST}", handler)
    if should_refuse:
        with pytest.raises(GuardRejected):
            with client:
                client.get("/v1/chat", headers={"Authorization": "Bearer secret"})
        assert len(requested) == 1          # refused at the hop — nothing followed
        return
    with client:
        client.get("/v1/chat", headers={"Authorization": "Bearer secret"})
    assert len(requested) == 2              # allowed: followed, credential stripped
    hop = requested[1]
    assert str(hop.url).startswith(f"https://{PUBLIC_HOST}")
    assert hop.headers.get("Authorization") is None


# --------------------------------------------------------------------------
# (c) unresolvable host: the documented residual, and its consequence
# --------------------------------------------------------------------------

def test_c_an_unresolvable_host_is_allowed_then_fails_at_the_request(monkeypatch):
    """``llm_url_ok`` waves an unresolvable name through (the accepted residual in
    validate_url), so the guarantee is that the REQUEST fails — the guard never
    reports a success it did not earn and there is no silent fallback."""
    def boom(host, *a, **k):
        raise OSError("name resolution failed")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    assert llm_url_ok(f"https://{PUBLIC_HOST}.invalid/v1") == (True, None)

    with pytest.raises(httpx.ConnectError):
        with httpx.Client(
                transport=GuardedTransport(llm_url_ok), timeout=5.0) as client:
            client.get(f"https://{PUBLIC_HOST}.invalid/v1")


# --------------------------------------------------------------------------
# (d) a connect failure after the verdict is signalled as itself
# --------------------------------------------------------------------------

def test_d_connect_failure_is_not_disguised_as_a_refusal(monkeypatch):
    """Nothing was refused, so the caller must not be told so: the transport error
    propagates as itself (the assistant maps it to EndpointUnreachable, a sibling to
    'unreachable') — never swallowed, never retried on a fallback."""
    _fake_dns(monkeypatch, {"127.0.0.1": ["127.0.0.1"]})

    def refusing(request):
        raise httpx.ConnectError("connection refused", request=request)

    guard = GuardedTransport(llm_url_ok, inner=httpx.MockTransport(refusing))
    with pytest.raises(httpx.ConnectError) as caught:
        guard.handle_request(httpx.Request("GET", "http://127.0.0.1:11434/api/chat"))
    assert not isinstance(caught.value, UrlBlockedError)


# --------------------------------------------------------------------------
# (e) IPv6 / unspecified / multicast shapes: the dangerous ones refused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url,expect_refused", [
    pytest.param("http://[fe80::1]:11434/", True, id="e-ipv6-link-local-literal-refused"),
    pytest.param(f"http://[::ffff:{METADATA}]/", True, id="e-ipv4-mapped-ipv6-refused"),
    pytest.param("http://0.0.0.0:11434/", True, id="e-unspecified-address-refused"),
    pytest.param("http://224.0.0.1:11434/", True, id="e-multicast-address-refused"),
    pytest.param("https://[2001:db8::5]/", False, id="e-https-ipv6-literal-allowed"),
])
def test_e_dangerous_address_shapes_are_refused(monkeypatch, url, expect_refused):
    _fake_dns(monkeypatch, {})
    ok, err = llm_url_ok(url)
    if expect_refused:
        assert ok is False
        assert err
    else:
        assert (ok, err) == (True, None)


# --------------------------------------------------------------------------
# (f) DNS rebinding: public answer at the call site, private at connect
# --------------------------------------------------------------------------

def test_f_dns_rebinding_public_answer_then_private_connect_is_refused(monkeypatch):
    """A host validated as public may be re-bound to a link-local address before the
    connect happens. The connect-time guard re-judges the address and refuses — the
    request is never sent."""
    state = _fake_dns(monkeypatch, {PUBLIC_HOST: [PUBLIC_IP]})
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    url = f"https://{PUBLIC_HOST}/v1/chat"
    assert sibling_url_ok(url) == (True, None)          # call-site verdict: allowed

    state[PUBLIC_HOST] = [METADATA]                      # re-bound before the connect
    guard = GuardedTransport(sibling_url_ok, inner=httpx.MockTransport(handler))
    with pytest.raises(UrlBlockedError):
        guard.handle_request(httpx.Request("GET", url))
    assert requested == []                               # refused before it was sent


def test_f_the_sibling_client_mounts_the_connect_time_guard(monkeypatch):
    """The PR's wiring: ``integrations._client`` judges the address again inside the
    transport, so a sibling URL re-bound after the call-site check is refused and the
    bearer token never leaves."""
    answers = [[PUBLIC_IP], [METADATA]]   # call-site verdict first, then the connect

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        ip = answers.pop(0) if len(answers) > 1 else answers[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                 (ip[0] if isinstance(ip, list) else ip, port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    sent = []

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx, "HTTPTransport", lambda *a, **k: httpx.MockTransport(handler))

    result = integrations._get(f"https://{PUBLIC_HOST}", "secret-token", "/api/v1/status")
    assert result["reachable"] is False
    assert "not allowed" in result["error"]   # a refusal, not "unreachable"
    assert sent == []                    # refused at connect — the token never rode it


def test_f_the_sibling_client_judges_the_target_it_sends(monkeypatch):
    """The transport sees the URL actually sent — a sibling GET with query params
    (recipe search) is a request target, not a base URL, so its ``?`` is no reason
    to refuse. Only the address policy applies."""
    _fake_dns(monkeypatch, {})
    sent = []

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(httpx, "HTTPTransport", lambda *a, **k: httpx.MockTransport(handler))

    result = integrations._get("http://127.0.0.1:8080", "", "/api/v1/recipes", {"q": "milk"})
    assert result["reachable"] is True
    assert sent == ["http://127.0.0.1:8080/api/v1/recipes?q=milk"]
