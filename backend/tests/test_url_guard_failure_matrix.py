"""The URL-guard failure matrix: one named case per refused branch.

Each case pins ONE branch of the fail-closed SSRF guarantee in
``app.services``, using stubbed DNS and an in-memory transport — never real
network. The ``<branch>`` ids make the branch under test explicit so a mutation
of that branch is guaranteed to flip its own case red.

Branches:

  (a) a redirect hop to a link-local / reserved address is refused AT the hop;
  (b) a cross-origin redirect is refused when the hop is blocked, and performed
      credential-free when it is allowed (idea 72 scope: test + flag);
  (c) a getaddrinfo failure never lets a request through silently;
  (d) a connect failure to an allowed endpoint is signalled, never swallowed;
  (e) IPv6 literals, IPv4-mapped IPv6 and the fe80:: link-local are
      refused/handled;
  (f) DNS rebinding (public answer, private answer by the next hop) is refused
      at the hop.

Two branches a pinned-connect design would pin elsewhere hold this project's
documented policy instead, because url_guard is one policy engine and the
connect-time re-check was traded for a per-hop re-check:

  * (c) an unresolvable host has no address to judge, so the address policy
    passes it and the connect is what refuses it (url_guard's documented
    residual, ADR-0007; locked by test_url_guard_lan.py).
  * (d)/(f) there is no pinned connect — each redirect hop is re-resolved and
    re-checked immediately before it is dialed, which is where a rebound name
    is caught (test_url_guard_errors.py records that decision).
"""
import socket

import httpx
import pytest

from app.services import assistant
from app.services.url_guard import (GUARD_BLOCKED, GUARD_CONNECT_FAILED,
                                    EndpointUnreachable, GuardRejected,
                                    llm_url_ok)

METADATA = "169.254.169.254"
LAN_HOST = "llm.local"
LAN_IP = "192.168.1.9"
PUBLIC_HOST = "provider.example.com"
PUBLIC_IP = "8.8.8.8"

_DNS = {LAN_HOST: [LAN_IP], PUBLIC_HOST: [PUBLIC_IP], METADATA: [METADATA]}


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    """Stubbed DNS: a mapped name answers with its address, an IP literal is
    its own address, and any other name does not resolve (as on an offline
    box). The returned dict is mutable, so a case can re-bind a name mid-call."""
    state = {host: list(ips) for host, ips in _DNS.items()}

    def fake(host, *a, **k):
        ips = state.get(host)
        if ips is None:
            if not any(c in host for c in ".:"):
                raise socket.gaierror("name does not resolve")
            ips = [host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET,
                 socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return state


def _cfg(base, opt_in=False):
    return {"provider": "ollama", "base_url": base, "api_key": "tok", "model": "m",
            "timeout": 5, "allow_insecure_lan": opt_in}


def _client_over(monkeypatch, handler):
    """Wire the real _llm_client (policy hook included) onto an in-memory
    transport that answers through ``handler``."""
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real_client(
        transport=httpx.MockTransport(handler), **k))
    monkeypatch.setattr(assistant, "_ollama_headers",
                        lambda c: {"Authorization": "Bearer tok"})


def _run(monkeypatch, base, *plan, opt_in=False):
    """One LLM call, each request answered with the next (status, Location)
    from ``plan``, then a 200. Returns the cfg and the hops actually dialed."""
    hops = []
    todo = list(plan)

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if todo:
            status, location = todo.pop(0)
            return httpx.Response(status, headers={"Location": location})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    _client_over(monkeypatch, handler)
    return _cfg(base, opt_in), hops


# --------------------------------------------------------------------------
# (a) redirect hop to a link-local / reserved address refused at the hop
# --------------------------------------------------------------------------

def test_a_redirect_hop_to_a_link_local_address_is_refused_at_the_hop(monkeypatch):
    """The follow must re-validate every hop: a 302 from the LAN Ollama onto the
    cloud-metadata / link-local address never reaches the socket."""
    cfg, hops = _run(monkeypatch, f"http://{LAN_HOST}:11434",
                     (302, f"http://{METADATA}/latest/meta-data/"), opt_in=True)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert ei.value.code == GUARD_BLOCKED
    # Only the first (allowed) URL was ever sent — the blocked hop was refused.
    assert [h[0] for h in hops] == [f"http://{LAN_HOST}:11434/api/chat"]


# --------------------------------------------------------------------------
# (b) cross-origin redirect that would strip credentials: refused / flagged
# --------------------------------------------------------------------------

@pytest.mark.parametrize("location,should_refuse", [
    pytest.param(
        f"https://{PUBLIC_HOST}/v1/chat", False,
        id="b-cross-origin-public-hop-strips-credentials",
    ),
    pytest.param(
        f"http://{METADATA}/latest/meta-data/", True,
        id="b-cross-origin-blocked-hop-refused",
    ),
])
def test_b_cross_origin_redirect_hop_never_carries_credentials(monkeypatch, location,
                                                              should_refuse):
    """A cross-origin redirect changes origin, so the credential header is
    dropped before the hop. The guard still re-validates the hop target: a
    blocked cross-origin target is refused, a public one is followed clean."""
    cfg, hops = _run(monkeypatch, f"http://{LAN_HOST}:11434", (302, location),
                     opt_in=True)
    if should_refuse:
        with pytest.raises(GuardRejected):
            assistant._complete(cfg, "s", "u", purpose="chat")
        assert len(hops) == 1          # refused at the hop — nothing followed
        return
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert len(hops) == 2              # allowed: followed, credential stripped
    assert hops[1][0] == f"https://{PUBLIC_HOST}/v1/chat"
    assert "authorization" not in hops[1][1]


# --------------------------------------------------------------------------
# (c) getaddrinfo raising -> never a silent pass-through
# --------------------------------------------------------------------------

def test_c_getaddrinfo_failure_never_passes_a_request_through(app, monkeypatch):
    def boom(host, *a, **k):
        raise socket.gaierror("name resolution failed")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    # There is no address to judge, so the address policy passes the name
    # (the documented residual). What must never happen is a request that
    # succeeds: the connect refuses it and the caller is told so.
    assert llm_url_ok(f"http://{PUBLIC_HOST}.invalid/v1") == (True, None)

    def handler(request):
        raise httpx.ConnectError("name resolution failed")

    _client_over(monkeypatch, handler)
    with app.app_context(), pytest.raises(EndpointUnreachable) as ei:
        assistant._complete(_cfg(f"http://{PUBLIC_HOST}.invalid/v1"), "s", "u",
                            purpose="chat")
    assert ei.value.code == GUARD_CONNECT_FAILED
    assert not isinstance(ei.value, GuardRejected)   # nothing was refused


# --------------------------------------------------------------------------
# (d) connect failure to an allowed endpoint -> signalled, no silent fallback
# --------------------------------------------------------------------------

def test_d_connect_failure_is_signalled_not_silently_swallowed(app, monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        raise httpx.ConnectError("connection refused")

    _client_over(monkeypatch, handler)
    with app.app_context(), pytest.raises(EndpointUnreachable) as ei:
        assistant._complete(_cfg(f"http://{LAN_HOST}:11434", opt_in=True), "s", "u",
                            purpose="chat")
    assert ei.value.code == GUARD_CONNECT_FAILED
    assert calls == [f"http://{LAN_HOST}:11434/api/chat"]   # one attempt, no retry


# --------------------------------------------------------------------------
# (e) IPv6 literal / IPv4-mapped IPv6 / fe80:: refused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url,expect_refused", [
    pytest.param("http://[fe80::1]:11434/", True, id="e-ipv6-link-local-literal-refused"),
    pytest.param("https://[2001:db8::5]:11434/", False, id="e-global-ipv6-literal-allowed"),
    pytest.param(f"http://[::ffff:{METADATA}]/", True, id="e-ipv4-mapped-ipv6-refused"),
])
def test_e_ipv6_shapes_refuse_the_dangerous_ones(url, expect_refused):
    ok, err = llm_url_ok(url)
    if expect_refused:
        assert ok is False
        assert err
    else:
        assert ok is True
        assert err is None


# --------------------------------------------------------------------------
# (f) DNS rebinding: public answer, then a private answer at the next hop
# --------------------------------------------------------------------------

def test_f_dns_rebinding_public_answer_then_private_hop_is_refused(dns, monkeypatch):
    """A host validated as public may be re-bound to a private / link-local
    address before a hop is followed. Each hop is re-resolved and re-checked, so
    the rebound target is refused before anything is sent to it."""
    hops = []

    def handler(request):
        hops.append(str(request.url))
        dns[PUBLIC_HOST] = [METADATA]            # re-bind before the hop
        return httpx.Response(302,
                              headers={"Location": f"https://{PUBLIC_HOST}/admin"})

    _client_over(monkeypatch, handler)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(_cfg(f"https://{PUBLIC_HOST}/v1"), "s", "u",
                            purpose="chat")
    assert ei.value.code == GUARD_BLOCKED
    # The rebound hop was refused, not sent.
    assert hops == [f"https://{PUBLIC_HOST}/v1/api/chat"]
