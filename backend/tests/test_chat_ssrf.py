"""The LLM base URL is validated on the CHAT/completion path, not only at save.

llm_url_ok ran at save-time, in list_models, and in job opts — but NOT in the
run_chat / _complete path, so an env/add-on-options base_url reached the actual
LLM request with the API key attached. A link-local target must be refused
before any outbound request.
"""
import socket

import pytest

from app.services import assistant
from app.services.outbound import ResolvedTarget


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
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    _cfg_linklocal(monkeypatch)

    assistant.run_chat("g", [{"role": "user", "content": "hi"}])
    assert opened["n"] == 0, "run_chat reached the network for a blocked base URL"


def test_complete_refuses_a_link_local_base_url(monkeypatch):
    import pytest
    import httpx
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("opened for blocked URL")))
    cfg = {"provider": "ollama", "base_url": "http://169.254.169.254",
           "api_key": "k", "model": "x", "timeout": 5}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user", purpose="chat")


def test_test_connection_refuses_a_link_local_base_url(app, monkeypatch):
    """The Test-connection verdict must run the SAME guard as the chat path:
    a link-local base URL gets guard_ok False + a guard_reason, and — since the
    button probes an owner-entered URL — must not open a client either."""
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    app.config.update(LLM_PROVIDER="openai", LLM_BASE_URL="http://169.254.169.254")

    with app.app_context():
        verdict = assistant.test_connection()
    assert verdict["configured"] is True
    assert verdict["guard_ok"] is False and verdict["guard_reason"]
    assert verdict["reachable"] is False and verdict["model_count"] == 0
    assert verdict["hint"], "a blocked URL needs a hint for the UI"
    # Same verdict when the URL arrives as an explicit argument — the Settings
    # form path that tests a base URL before it is saved.
    with app.app_context():
        verdict2 = assistant.test_connection(base_url="http://169.254.169.254")
    assert verdict2["guard_ok"] is False and verdict2["reachable"] is False
    assert opened["n"] == 0, "test_connection reached the network for a blocked base URL"


def test_a_private_lan_base_url_is_still_allowed(monkeypatch):
    """The guard must not break a self-hosted LAN LLM — the whole point — but
    plain HTTP on the LAN now requires the owner opt-in (LLM_ALLOW_INSECURE_LAN).
    Flag-off refusal is pinned in test_url_guard_lan.py."""
    import httpx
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
           "api_key": "k", "model": "x", "timeout": 5,
           "allow_insecure_lan": True}
    assistant._complete(cfg, "sys", "user", purpose="chat")
    assert called["url"].startswith("http://192.168.1.5:11434")


def test_run_chat_refuses_a_plain_http_public_base_url(monkeypatch):
    # The core invariant at the point of use: plain HTTP to a PUBLIC host
    # never leaves the box — not even with the owner opt-in on, which admits
    # local networks only. Count client OPENS instead of asserting on the
    # reply, as in the link-local test above.
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    monkeypatch.setattr(assistant, "_cfg", lambda gid=None: {
        "provider": "ollama", "base_url": "http://8.8.8.8/v1",
        "api_key": "secret", "model": "x", "agent_id": "",
        "timeout": 5, "max_steps": 3, "allow_insecure_lan": True,
    })

    assistant.run_chat("g", [{"role": "user", "content": "hi"}])
    assert opened["n"] == 0, "run_chat reached the network for a public http base URL"


@pytest.mark.parametrize("base_url", (
    "http://10.1.2.3:11434",
    "http://192.168.1.5:11434",
    "http://100.64.0.1:11434",        # Tailscale peer space (CGNAT)
    "http://100.127.255.254:11434",   # top of the CGNAT range
))
def test_local_network_base_urls_are_allowed_with_the_opt_in(monkeypatch, base_url):
    """The opt-in admits the whole local-network set at the point of use —
    RFC1918 and the 100.64/10 CGNAT space Tailscale assigns to its peers."""
    import httpx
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
    cfg = {"provider": "ollama", "base_url": base_url,
           "api_key": "k", "model": "x", "timeout": 5,
           "allow_insecure_lan": True}
    assistant._complete(cfg, "sys", "user", purpose="chat")
    assert called["url"].startswith(base_url)


def test_an_address_just_outside_the_cgnat_range_is_refused(monkeypatch):
    # 100.128.0.1 sits one address above 100.64.0.0/10 — a public address
    # the opt-in must not reach.
    import httpx
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("opened for blocked URL")))
    cfg = {"provider": "ollama", "base_url": "http://100.128.0.1:11434",
           "api_key": "k", "model": "x", "timeout": 5,
           "allow_insecure_lan": True}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user", purpose="chat")


def test_https_to_a_public_host_is_unchanged(monkeypatch):
    # The guard never stands between an https URL and a public host, with or
    # without the opt-in — the policy only governs plain HTTP.
    import httpx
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
    cfg = {"provider": "ollama", "base_url": "https://8.8.8.8/v1",
           "api_key": "k", "model": "x", "timeout": 5}
    assistant._complete(cfg, "sys", "user", purpose="chat")
    assert called["url"].startswith("https://8.8.8.8/v1")


# --- Per-hop redirect policy: credentials never cross an origin change ---------


# Credential-bearing header names the policy strips / preserves.
_CRED_HEADERS = ("authorization", "cookie", "proxy-authorization")


def _llm_client_over_fake_transport(monkeypatch, handler):
    """Wire the REAL assistant._llm_client (policy hook included) onto a fake
    in-memory transport, so followed redirects flow through the actual hook."""
    import httpx

    real_client = httpx.Client

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real_client(*a, **k)

    monkeypatch.setattr(httpx, "Client", client)


def _ollama_call_headers(cfg):
    """The credential-bearing headers an outbound Ollama call carries."""
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg.get('api_key')}",
        "Cookie": "edibl_session=fixture",
        "Proxy-Authorization": "Basic dXNlcjpwYXNz",
        "X-Api-Key": "fixture-key",
    }


def _ollama_cfg():
    return {"provider": "ollama", "base_url": "http://127.0.0.1:11434",
            "api_key": "tok", "model": "x", "agent_id": "", "timeout": 5,
            "max_steps": 3}


def test_same_origin_redirect_keeps_sending_credentials(monkeypatch):
    """A same-origin 302 (relative Location → resolved against the previous URL)
    must be followed WITH credentials: the per-hop policy strips only on an
    origin change, so same-origin hops forward the credential headers unchanged."""
    import httpx

    hops = []

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if len(hops) == 1:
            return httpx.Response(302, headers={"Location": "/api/chat"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    _llm_client_over_fake_transport(monkeypatch, handler)
    monkeypatch.setattr(assistant, "_ollama_headers", _ollama_call_headers)

    assert assistant._complete(_ollama_cfg(), "sys", "user", purpose="chat") == "ok"
    assert len(hops) == 2, "the followed redirect should reach the model"
    first_url, first_headers = hops[0]
    second_url, second_headers = hops[1]
    assert first_headers.get("authorization") == "Bearer tok"
    # "/api/chat" resolved against the previous URL → same origin → keep creds
    assert second_url == "http://127.0.0.1:11434/api/chat"
    # Same origin → the policy forwards credentials unchanged. (httpx manages the
    # Cookie header via the client cookie jar on redirects; what the policy owns —
    # Authorization + custom X-Api-Key / Proxy-Authorization headers — must survive.)
    assert second_headers.get("authorization") == "Bearer tok"
    assert second_headers.get("proxy-authorization") == "Basic dXNlcjpwYXNz"
    assert second_headers.get("x-api-key") == "fixture-key"


def test_cross_origin_redirect_arrives_with_no_credential_headers(monkeypatch):
    """A 302 to a DIFFERENT origin must arrive credential-free — Authorization,
    Cookie, Proxy-Authorization and X-Api-Key-style headers all dropped — while the
    original hop carried the credential."""
    import httpx

    hops = []

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if len(hops) == 1:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:9999/api/chat"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    _llm_client_over_fake_transport(monkeypatch, handler)
    monkeypatch.setattr(assistant, "_ollama_headers", _ollama_call_headers)

    assert assistant._complete(_ollama_cfg(), "sys", "user", purpose="chat") == "ok"
    assert len(hops) == 2, "the followed redirect should reach the model"
    first_url, first_headers = hops[0]
    second_url, second_headers = hops[1]
    assert first_headers.get("authorization") == "Bearer tok"   # original hop carried it
    # hop to a different origin → credential-free
    assert second_url.startswith("http://127.0.0.1:9999")
    for key in _CRED_HEADERS:
        assert key not in second_headers, f"{key} must not survive a cross-origin hop"
    assert not [k for k in second_headers if k.endswith("api-key")], (
        "X-Api-Key-style headers must not survive a cross-origin hop")


def test_multi_hop_same_then_cross_origin_drops_credentials_on_cross_hop(monkeypatch):
    """Multi-hop adversarial: a same-origin 302 must keep credentials on the
    follow-up hop, and the cross-origin hop after it must then arrive
    credential-free. Stripping is per-hop — only the origin-changing hop drops
    Authorization / Cookie / Proxy-Authorization / X-Api-Key-style headers.
    """
    import httpx

    hops = []

    def handler(request):
        hops.append((str(request.url), dict(request.headers)))
        if len(hops) == 1:
            # same-origin relative redirect → resolved against the previous URL
            return httpx.Response(302, headers={"Location": "/api/chat"})
        if len(hops) == 2:
            # cross-origin absolute redirect → different origin
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:9999/api/chat"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    _llm_client_over_fake_transport(monkeypatch, handler)
    monkeypatch.setattr(assistant, "_ollama_headers", _ollama_call_headers)

    assert assistant._complete(_ollama_cfg(), "sys", "user", purpose="chat") == "ok"
    assert len(hops) == 3, "the same-origin → cross-origin chain should be followed"

    first_url, first_headers = hops[0]
    second_url, second_headers = hops[1]
    third_url, third_headers = hops[2]

    # Hop 1: the original request — it carried the credential.
    assert first_url == "http://127.0.0.1:11434/api/chat"
    assert first_headers.get("authorization") == "Bearer tok"

    # Hop 2: same origin (relative Location resolved) → credential survives.
    assert second_url == "http://127.0.0.1:11434/api/chat"
    assert second_headers.get("authorization") == "Bearer tok"

    # Hop 3: cross origin → credential must be gone.
    assert third_url.startswith("http://127.0.0.1:9999")
    for key in _CRED_HEADERS:
        assert key not in third_headers, f"{key} must not survive the cross-origin hop"
    assert not [k for k in third_headers if k.endswith("api-key")], (
        "X-Api-Key-style headers must not survive the cross-origin hop")


def test_assert_base_url_ok_routes_through_the_module(monkeypatch):
    """The point-of-use LLM guard must be url_guard.llm_url_ok — the same policy
    the save path checks — not a local re-implementation."""
    import pytest
    from app.services import url_guard

    calls = []
    real = url_guard.llm_url_ok

    def spy(url, allow_insecure_lan=False):
        calls.append((url, allow_insecure_lan))
        return real(url, allow_insecure_lan=allow_insecure_lan)

    monkeypatch.setattr(url_guard, "llm_url_ok", spy)

    assistant._assert_base_url_ok({"provider": "ollama",
                                   "base_url": "http://127.0.0.1:11434"})
    assert calls == [("http://127.0.0.1:11434", False)]

    # A blocked URL propagates the module's error wording, not a local message.
    with pytest.raises(ValueError, match="refusing to reach that base URL"):
        assistant._assert_base_url_ok({"provider": "ollama",
                                       "base_url": "http://169.254.169.254"})


def test_assert_base_url_ok_allows_a_blank_url():
    """Empty base_url (e.g. the homeassistant Supervisor provider) is allowed by the
    policy — nothing configured, nothing to reach."""
    assistant._assert_base_url_ok({"provider": "homeassistant", "base_url": ""})
    assistant._assert_base_url_ok({"provider": "homeassistant"})



def test_llm_target_refuses_a_link_local_base_url(monkeypatch):
    """Adapter boundary: assistant._llm_target is the single resolve-and-guard
    producer for the chat / completion / model-list paths, so a blocked base URL
    must refuse HERE — before any httpx client can ever be built for it."""
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    with pytest.raises(ValueError, match="refusing to reach"):
        assistant._llm_target({"base_url": "http://169.254.169.254", "api_key": "***"})
    assert opened["n"] == 0, "the resolve_and_guard path built a client for a blocked URL"


def test_empty_base_url_is_allowed():
    """Empty base_url keeps the fallback semantics: allowed, empty target — the
    Home Assistant relay (Supervisor) and unset-provider paths rely on it."""
    dt = assistant._llm_target({"base_url": ""})
    assert isinstance(dt, ResolvedTarget)
    assert dt.url == "" and dt.host == "" and dt.resolved_ips == ()
    assert dt.scheme == "" and dt.tls_hostname == "" and dt.credentials_stripped is True


def test_unresolvable_host_is_allowed_to_fail_later(monkeypatch):
    """An unresolvable host passes the guard and fails later, at request time —
    not here. Same contract as url_guard.llm_url_ok / resolve_and_guard."""
    def _gai(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _gai)
    dt = assistant._llm_target({"base_url": "http://no-such-host.invalid"})
    assert dt.host == "no-such-host.invalid"
    assert dt.resolved_ips == ()
