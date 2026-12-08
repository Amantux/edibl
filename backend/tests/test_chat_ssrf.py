"""The LLM base URL is validated on the CHAT/completion path, not only at save.

llm_url_ok ran at save-time, in list_models, and in job opts — but NOT in the
run_chat / _complete path, so an env/add-on-options base_url reached the actual
LLM request with the API key attached. A link-local target must be refused
before any outbound request.

The guarded helper (url_guard.guarded_get / guarded_request) is the single outbound
path: it pins the resolved address, disables auto-redirects and follows 3xx
responses manually, re-validating every Location target before anything is sent.
"""
import logging
import socket

import httpx
import pytest

from app.services import assistant
from app.services import url_guard


def _cfg_linklocal(monkeypatch):
    monkeypatch.setattr(assistant, "_cfg", lambda gid=None: {
        "provider": "ollama", "base_url": "http://169.254.169.254",
        "api_key": "secret", "model": "x", "agent_id": "",
        "timeout": 5, "max_steps": 3,
    })


def _fake_dns(monkeypatch, resolved):
    """Map the named hosts the test wants to control to IPv4 addresses; every other
    name goes to the real resolver (so link-local / unresolvable names stay what they
    are)."""
    real_getaddrinfo = socket.getaddrinfo

    def _resolve(host, port, *a, **k):
        if host in resolved:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved[host], port or 80))]
        return real_getaddrinfo(host, None)

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)


def test_run_chat_refuses_a_link_local_base_url(monkeypatch):
    # run_chat swallows every exception into a friendly provider-error, so
    # asserting on the reply is vacuous — count client OPENS instead. The guard
    # must block BEFORE any client is built.
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    _cfg_linklocal(monkeypatch)

    assistant.run_chat("g", [{"role": "user", "content": "hi"}])
    assert opened["n"] == 0, "run_chat reached the network for a blocked base URL"


def test_complete_refuses_a_link_local_base_url(monkeypatch):
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("opened for blocked URL")))
    cfg = {"provider": "ollama", "base_url": "http://169.254.169.254",
           "api_key": "k", "model": "x", "timeout": 5}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user")


def test_a_private_lan_base_url_is_still_allowed(monkeypatch):
    """The guard must not break a self-hosted LAN LLM — the whole point."""
    called = {}

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": "ok"}}

    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, **k):
            called["url"] = url
            return _Resp()

        def request(self, method, url, **k):
            # The guarded helper sends via client.request.
            called["url"] = url
            return _Resp()

        def close(self):
            return None

    monkeypatch.setattr(httpx, "Client", _Client)
    cfg = {"provider": "ollama", "base_url": "http://192.168.1.5:11434",
           "api_key": "k", "model": "x", "timeout": 5}
    assistant._complete(cfg, "sys", "user")
    assert called["url"].startswith("http://192.168.1.5:11434")


# --- guarded helper: pinned address + manual, bounded redirect loop -------------


def test_guarded_get_refuses_a_link_local_base_url_before_sending():
    """The guarded GET fails closed on a blocked base URL — nothing is sent."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    with pytest.raises(ValueError):
        url_guard.guarded_get("http://169.254.169.254", transport=httpx.MockTransport(handler))
    assert seen == [], "a blocked base URL was contacted"


def test_guarded_get_refuses_a_redirect_to_a_link_local_target(monkeypatch):
    """A 30x pointing at the cloud metadata endpoint must be refused before any
    request is sent to it."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    _fake_dns(monkeypatch, {"192.168.1.9": "192.168.1.9"})
    with pytest.raises(ValueError):
        url_guard.guarded_get("http://192.168.1.9:8099", transport=httpx.MockTransport(handler))
    assert len(seen) == 1, "the redirect was followed without re-validating the target"


def test_guarded_get_follows_a_redirect_to_an_allowed_target(monkeypatch):
    """A 30x to a still-allowed host IS followed (and re-checked) — the loop works.
    Hops are held to the PUBLIC bar (a redirect target is server-chosen, not
    operator-chosen), so the allowed target here is a public host."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "http://llm.example.test:8099/api/next"})
        return httpx.Response(200, json={"ok": True})

    _fake_dns(monkeypatch, {"llm.example.test": "93.184.216.34"})
    resp = url_guard.guarded_get("http://llm.example.test:8099",
                                 transport=httpx.MockTransport(handler))
    assert resp.status_code == 200
    assert len(seen) == 2
    assert seen[1].startswith("http://llm.example.test:8099/api/next")


def test_guarded_get_refuses_a_redirect_loop(monkeypatch):
    """A redirect loop is bounded and then refused (public target: each hop is
    policy-allowed, so the cap — not the policy — is what stops it)."""
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        return httpx.Response(302, headers={"Location": "http://loop.example.test:8099/api/loop"})

    _fake_dns(monkeypatch, {"loop.example.test": "93.184.216.34"})
    with pytest.raises(ValueError):
        url_guard.guarded_get("http://loop.example.test:8099",
                              transport=httpx.MockTransport(handler))
    assert n["i"] == url_guard.MAX_REDIRECTS + 1


def test_guarded_get_fails_closed_on_an_unresolvable_redirect_target(monkeypatch):
    """A 30x whose target cannot be resolved at all must fail closed — nothing is sent."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://no-such-host.invalid/x"})

    _fake_dns(monkeypatch, {"192.168.1.9": "192.168.1.9"})
    with pytest.raises(ValueError):
        url_guard.guarded_get("http://192.168.1.9:8099", transport=httpx.MockTransport(handler))
    assert len(seen) == 1, "an unresolvable redirect target was not refused"


def test_guarded_get_fails_closed_when_a_redirect_target_rebinds_to_link_local(monkeypatch):
    """A redirect target that re-resolves into the cloud metadata range is refused."""
    calls = {"n": 0}

    def _resolve(host, port, *a, **k):
        calls["n"] += 1
        # Early resolutions: a valid public IP. Once the redirect hops, the name has
        # been re-bound to a link-local (metadata) address.
        addr = "8.8.8.8" if calls["n"] <= 2 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)

    def handler(request):
        return httpx.Response(302, headers={"Location": "http://ollama.test:11434/api/next"})

    with pytest.raises(ValueError):
        url_guard.guarded_get("http://ollama.test:11434", transport=httpx.MockTransport(handler))


def test_blocked_redirect_emits_a_structured_event(monkeypatch, caplog):
    """(1) A 30x from a valid URL to the cloud metadata endpoint fails closed AND
    emits the structured 'redirect blocked' event — original host, target host and
    reason, hosts only: no paths, no credentials, safe to log."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/iam/"})

    _fake_dns(monkeypatch, {"llm.example.test": "93.184.216.34"})
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError):
            url_guard.guarded_get("http://llm.example.test:8099",
                                  transport=httpx.MockTransport(handler))
    assert seen == ["http://llm.example.test:8099"], "the blocked hop was contacted"
    blocked = [r for r in caplog.records
               if r.name == "edibl.url_guard" and "redirect blocked" in r.getMessage()]
    assert len(blocked) == 1
    msg = blocked[0].getMessage()
    assert "from=llm.example.test" in msg
    assert "to=169.254.169.254" in msg
    assert "reason=" in msg
    assert "meta-data" not in msg, "the event leaked the target path"


@pytest.mark.parametrize("base,location", [
    # public base pivoted into the LAN
    ("http://llm.example.test:8099", "http://192.168.50.10:8099/admin"),
    # other RFC1918 space
    ("http://llm.example.test:8099", "http://10.0.0.5:9/api/x"),
    # private base, SAME host — still refused: hops never go private, even to the
    # operator's own LAN box, because the hop target is server-chosen.
    ("http://192.168.1.9:8099", "http://192.168.1.9:8099/api/next"),
])
def test_redirect_to_a_private_lan_target_fails_closed(monkeypatch, base, location):
    """(2) A 30x into the operator's private network fails closed: the hop target
    is chosen by the remote server, not the operator, so it must not be able to
    pivot the request — API-key header and all — into the LAN."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": location})

    _fake_dns(monkeypatch, {"llm.example.test": "93.184.216.34",
                            "192.168.1.9": "192.168.1.9"})
    with pytest.raises(ValueError):
        url_guard.guarded_get(base, transport=httpx.MockTransport(handler))
    assert seen == [base], "the private-LAN hop was contacted"


@pytest.mark.parametrize("rebound", ["169.254.169.254", "192.168.1.50", "127.0.0.1"])
def test_dns_rebinding_between_validation_and_connect_fails_closed(monkeypatch, rebound):
    """(3) DNS rebinding: the redirect target resolves to a VALID PUBLIC IP when the
    guard validates it, then to a private/link-local/loopback IP when the connect
    address is pinned. The address the policy checked must be the address connected
    to — a target that re-resolves into a blocked range between the two fails closed
    instead of being pinned to the re-bound address."""
    calls = {"n": 0}

    def _resolve(host, port, *a, **k):
        if host == "first.test":
            addr = "93.184.216.34"  # base URL: always a valid public IP
        else:
            calls["n"] += 1
            # Validation sees the public IP; the connect-time pin sees the rebind.
            addr = "93.184.216.34" if calls["n"] == 1 else rebound
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://rebind.test:8099/x"})

    with pytest.raises(ValueError):
        url_guard.guarded_get("http://first.test:8099", transport=httpx.MockTransport(handler))
    assert seen == ["http://first.test:8099"], "the re-bound hop was contacted"


def test_guarded_request_pins_the_resolved_address(monkeypatch):
    """The transport is pinned to the resolved address, not the hostname."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port or 80)),
    ])
    transport = url_guard._pinned_transport("http://myollama.local:11434")
    assert transport.host == "10.0.0.7"
