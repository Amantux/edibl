"""Redirect policy for LLM calls: per-hop re-check, credential stripping,
a 5-hop cap, and two rules on top (url_guard.llm_hop_hook):

1. If the base URL has ANY global address, a hop to a different host must
   resolve only to global addresses. (The earlier "every address is global"
   test let a name mixing a public and a private address count as local, so
   it could redirect inward — the reviewer's mixed-DNS PoC.)
2. A hop may never land on loopback or the Home Assistant network unless the
   base URL resolves only to that same kind of address.

Before any of this, a public endpoint answering ``307 Location:
http://127.0.0.1:8123/...`` was followed and the POST body replayed to a local
service. DNS is stubbed; several names resolve to more than one address.
"""
import socket

import httpx
import pytest

from app.services import assistant
from app.services.url_guard import GUARD_BLOCKED, GuardRejected, llm_url_ok

_DNS = {"public-llm": ["93.184.216.34"], "other-public": ["93.184.216.35"],
        "lan-llm": ["192.168.1.5"], "other-lan": ["192.168.1.6"],
        "supervisor": ["172.30.32.2"], "local-ollama": ["172.30.33.7"],
        # a public name that also answers with a private / loopback address
        "mixed-public": ["93.184.216.34", "192.168.1.5"],
        "mixed-public6": ["2606:4700::1111", "fd12::5"],
        "public-and-lan": ["93.184.216.36", "192.168.1.9"],
        "public-and-loop": ["93.184.216.37", "127.0.0.1"],
        # a normal Debian /etc/hosts: the machine's own name
        "debian-box": ["127.0.1.1", "192.168.1.5"],
        "lan-and-loop": ["192.168.1.6", "127.0.0.1"],
        "lan-and-supervisor": ["192.168.1.6", "172.30.32.2"]}


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    def fake(host, *a, **k):
        ips = _DNS.get(host)
        if ips is None:
            if not any(c in host for c in ".:") or host.endswith(".invalid"):
                raise socket.gaierror("name does not resolve")
            ips = [host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
                 6, "", (ip, 0)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def _run(monkeypatch, base, redirects, opt_in=False):
    """_complete through the real _llm_client over an in-memory transport that
    answers each request with the next (status, Location), then 200."""
    hops = []
    plan = list(redirects)

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if plan:
            status, loc = plan.pop(0)
            return httpx.Response(status, headers={"Location": loc})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    real_client = httpx.Client
    # The client under test carries its own (pinned) transport; the in-memory one
    # replaces it, so a followed redirect still flows through the real hook.
    monkeypatch.setattr(httpx, "Client", lambda **k: real_client(
        **{**k, "transport": httpx.MockTransport(handler)}))
    cfg = {"provider": "ollama", "base_url": base, "api_key": "tok", "model": "m",
           "timeout": 5, "allow_insecure_lan": opt_in}
    monkeypatch.setattr(assistant, "_ollama_headers",
                        lambda c: {"Authorization": "Bearer tok"})
    return cfg, hops


@pytest.mark.parametrize("target", [
    "http://127.0.0.1:8123/api/states",       # loopback (HA Core's port)
    "http://[::1]:8123/",
    "https://192.168.1.1/admin",              # LAN over https
    "http://172.30.32.1:8123/",               # the Supervisor network, as an add-on
    "http://lan-llm:11434/api/chat",          # a LAN name
])
@pytest.mark.parametrize("status", [302, 307])
def test_public_base_url_may_not_redirect_inward(monkeypatch, target, status):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    cfg, hops = _run(monkeypatch, "https://public-llm/v1", [(status, target)],
                     opt_in=True)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert ei.value.code == GUARD_BLOCKED
    assert "may not redirect" in str(ei.value)
    assert [h[0] for h in hops] == ["https://public-llm/v1/api/chat"]  # never dialed


def test_public_base_url_may_redirect_to_another_public_host(monkeypatch):
    cfg, hops = _run(monkeypatch, "https://public-llm/v1",
                     [(307, "https://other-public/v1/api/chat")])
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert hops[1][0] == "https://other-public/v1/api/chat"
    assert "authorization" not in hops[1][1]  # cross-origin: credentials dropped


def test_lan_base_url_may_redirect_http_to_https_on_the_same_host(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434",
                     [(301, "https://lan-llm/api/chat")], opt_in=True)
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert [h[0] for h in hops] == ["http://lan-llm:11434/api/chat",
                                    "https://lan-llm/api/chat"]


def test_supervisor_base_url_may_redirect_within_the_supervisor(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    cfg, hops = _run(monkeypatch, "http://supervisor/core",
                     [(307, "http://supervisor/core/api/chat2")])
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert len(hops) == 2


def test_a_local_base_url_still_cannot_redirect_to_link_local(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434",
                     [(302, "http://169.254.169.254/latest/meta-data/")], opt_in=True)
    with pytest.raises(GuardRejected):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 1


def test_redirects_are_capped_at_five_hops(monkeypatch):
    loop = [(302, f"https://public-llm/v1/api/chat?n={i}") for i in range(10)]
    cfg, hops = _run(monkeypatch, "https://public-llm/v1", loop)
    with pytest.raises(httpx.TooManyRedirects):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 6  # the request plus five followed redirects


def test_an_unresolvable_base_url_is_treated_as_public(monkeypatch):
    """The stricter reading: a base URL the guard cannot resolve gets the
    public-base rule, so it cannot redirect to loopback either."""
    cfg, hops = _run(monkeypatch, "https://llm.invalid/v1",
                     [(307, "http://127.0.0.1:8123/")])
    with pytest.raises(GuardRejected):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 1


# --- round-3 review: mixed DNS and the host-local rule ------------------------


@pytest.mark.parametrize("base", ["https://mixed-public/v1", "https://mixed-public6/v1"])
@pytest.mark.parametrize("target", ["https://lan-llm/x", "http://lan-llm:11434/x",
                                    "https://public-and-lan/x", "https://[fd12::9]/x",
                                    "https://public-and-loop/x",
                                    # CGNAT is neither global nor RFC1918-private
                                    "https://100.100.1.2/x", "http://100.100.1.2:11434/x"])
def test_a_base_with_any_global_address_may_not_redirect_inward(monkeypatch, base,
                                                                 target):
    cfg, hops = _run(monkeypatch, base, [(307, target)], opt_in=True)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert ei.value.code == GUARD_BLOCKED
    assert len(hops) == 1


@pytest.mark.parametrize("target", ["http://127.0.0.1:8123/api/states",
                                    "http://[::1]:8123/", "http://supervisor/core/api",
                                    "http://172.30.32.1:8123/", "http://local-ollama:11434/",
                                    # one host-local address among LAN ones is enough
                                    "http://lan-and-loop:11434/", "http://lan-and-supervisor/"])
def test_a_lan_base_may_not_redirect_onto_this_machine(monkeypatch, target):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434", [(307, target)], opt_in=True)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert "loopback or the Home Assistant network" in str(ei.value)
    assert len(hops) == 1


def test_a_lan_base_may_redirect_to_another_lan_host(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434",
                     [(307, "http://other-lan:11434/api/chat")], opt_in=True)
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert "authorization" not in hops[1][1]


def test_a_loopback_base_may_redirect_to_another_loopback_name(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://127.0.0.1:11434",
                     [(308, "http://[::1]:11434/api/chat")])
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert len(hops) == 2


def test_the_supervisor_may_not_redirect_to_loopback(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    cfg, hops = _run(monkeypatch, "http://supervisor/core",
                     [(307, "http://127.0.0.1:8123/api/chat")])
    with pytest.raises(GuardRejected):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 1


def test_credentials_are_dropped_on_a_scheme_change_to_the_same_host(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434",
                     [(301, "https://lan-llm:11434/api/chat")], opt_in=True)
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert hops[0][1].get("authorization") == "Bearer tok"
    assert "authorization" not in hops[1][1]


def test_an_unresolvable_base_may_not_redirect_to_the_lan(monkeypatch):
    """Unresolvable base = public: the inward rule applies, not only the
    loopback / HA-network rule."""
    cfg, hops = _run(monkeypatch, "https://llm.invalid/v1",
                     [(307, "https://lan-llm/api/chat")], opt_in=True)
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert "may not redirect to a private" in str(ei.value)
    assert len(hops) == 1


def test_credentials_are_dropped_on_an_http_to_https_upgrade(monkeypatch):
    """httpx itself keeps Authorization on an http->https upgrade to the same
    host on default ports; the guard's origin includes the scheme, so it drops
    every credential header there too."""
    cfg, hops = _run(monkeypatch, "http://lan-llm",
                     [(301, "https://lan-llm/api/chat")], opt_in=True)
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert hops[0][1].get("authorization") == "Bearer tok"
    assert "authorization" not in hops[1][1]


# --- a base URL that itself mixes this machine with somewhere else ---------------

MIXED_BASES = ["http://lan-and-loop:11434", "http://debian-box:11434",
               "http://lan-and-supervisor:11434", "https://public-and-loop"]


@pytest.mark.parametrize("base", MIXED_BASES)
def test_the_first_request_gets_the_base_urls_own_verdict(monkeypatch, base):
    """The base check accepts these, so the first request must be sent: nothing
    redirected, and it used to be refused with a "redirect" message."""
    assert llm_url_ok(base, allow_insecure_lan=True) == (True, None)
    cfg, hops = _run(monkeypatch, base, [], opt_in=True)
    with assistant._llm_client(5, cfg) as client:
        for _ in range(3):  # a tool loop sends one initial request per step
            assert client.post(f"{base}/api/chat").status_code == 200
    assert len(hops) == 3


@pytest.mark.parametrize("base", MIXED_BASES)
@pytest.mark.parametrize("target", ["{base}/elsewhere", "http://127.0.0.1:8123/api/states"])
def test_a_mixed_base_may_not_redirect_onto_this_machine(monkeypatch, base, target):
    """Same-host hop and loopback hop: one local address among others does not
    make the base "local", so no real hop may land on this machine."""
    cfg, hops = _run(monkeypatch, base, [(307, target.format(base=base))], opt_in=True)
    with pytest.raises(GuardRejected, match="may not"):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 1


def test_a_second_hop_is_still_a_hop(monkeypatch):
    cfg, hops = _run(monkeypatch, "http://lan-llm:11434",
                     [(307, "http://lan-llm:11434/a"), (307, "http://127.0.0.1:8123/")],
                     opt_in=True)
    with pytest.raises(GuardRejected, match="loopback"):
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert len(hops) == 2


def test_an_unmarked_request_off_the_base_url_is_treated_as_a_hop(monkeypatch):
    """Fail closed if httpx ever stops carrying the marker across a redirect."""
    cfg, _hops = _run(monkeypatch, "http://lan-llm:11434", [], opt_in=True)
    with assistant._llm_client(5, cfg) as client, pytest.raises(GuardRejected):
        client.post("http://127.0.0.1:8123/")


def test_a_split_dns_name_may_redirect_on_its_own_host(monkeypatch):
    """The inward rule is about a DIFFERENT host: a gateway with a public and a
    LAN address keeps its own /v1 -> /v1/ redirect."""
    base = "https://mixed-public"
    cfg, hops = _run(monkeypatch, base, [(307, f"{base}/elsewhere")], opt_in=True)
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert len(hops) == 2
