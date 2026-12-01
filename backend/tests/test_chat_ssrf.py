"""The LLM base URL is validated on the CHAT/completion path, not only at save.

llm_url_ok ran at save-time, in list_models, and in job opts — but NOT in the
run_chat / _complete path, so an env/add-on-options base_url reached the actual
LLM request with the API key attached. A link-local target must be refused
before any outbound request.

The guarded helper (url_guard.guarded_get / guarded_request) is the single outbound
path: it pins the resolved address, disables auto-redirects and follows 3xx
responses manually, re-validating every Location target before anything is sent.
"""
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


def test_guarded_get_refuses_a_redirect_to_a_link_local_target():
    """A 30x pointing at the cloud metadata endpoint must be refused before any
    request is sent to it."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    with pytest.raises(ValueError):
        url_guard.guarded_get("http://192.168.1.9:8099", transport=httpx.MockTransport(handler))
    assert len(seen) == 1, "the redirect was followed without re-validating the target"


def test_guarded_get_follows_a_redirect_to_an_allowed_target():
    """A 30x to a still-allowed host IS followed (and re-checked) — the loop works."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "http://192.168.1.9:8099/api/next"})
        return httpx.Response(200, json={"ok": True})

    resp = url_guard.guarded_get("http://192.168.1.9:8099", transport=httpx.MockTransport(handler))
    assert resp.status_code == 200
    assert len(seen) == 2
    assert seen[1].startswith("http://192.168.1.9:8099/api/next")


def test_guarded_get_refuses_a_redirect_loop():
    """A redirect loop is bounded and then refused."""
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        return httpx.Response(302, headers={"Location": "http://192.168.1.9:8099/api/loop"})

    with pytest.raises(ValueError):
        url_guard.guarded_get("http://192.168.1.9:8099", transport=httpx.MockTransport(handler))
    assert n["i"] == url_guard.MAX_REDIRECTS + 1


def test_guarded_request_pins_the_resolved_address(monkeypatch):
    """The transport is pinned to the resolved address, not the hostname."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port or 80)),
    ])
    transport = url_guard._pinned_transport("http://myollama.local:11434")
    assert transport.host == "10.0.0.7"
