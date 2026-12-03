"""Adversarial SSRF tests for the LLM base-URL guard and its redirect handling.

The redirect cases are the live bypass: httpx follows redirects by default, so an
allowed base URL answering with a 3xx used to be followed straight into a
private / link-local / loopback host with no second look — the guard only ever
inspected the first URL. Outbound clients now disable redirect-following and
re-validate every redirect target before following.

Policy under test (backend/app/services/url_guard.py):
- scheme must be http/https, no userinfo, host required.
- link-local (169.254.169.254 / fe80:: / IPv4-mapped forms) is refused.
- a redirect target may not move the outbound chain into loopback, private LAN or
  link-local territory; the operator-configured base URL may itself be loopback /
  private LAN (a self-hosted Ollama — the default is http://localhost:11434).
- unresolvable hosts pass validation (the real request then fails → surfaced as
  "provider unreachable"); DNS-rebinding is a documented residual.
"""
import httpx
import pytest

from app.services import assistant, url_guard
from app.services.url_guard import guarded_client, guarded_exchange, is_redirect, llm_url_ok


# --- Redirect handling: the httpx default-follows bypass ----------------------------

class _FakeClient:
    """A client that answers every request with one queued response."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def _ask(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0) if self.responses else httpx.Response(200)

    def get(self, url, **kwargs):
        return self._ask(url, **kwargs)

    def post(self, url, **kwargs):
        return self._ask(url, **kwargs)


def test_guarded_client_disables_redirect_following():
    with guarded_client(timeout=5) as client:
        assert client.follow_redirects is False


def test_allowed_url_redirect_to_an_unsafe_target_is_not_followed():
    """An allowed base URL whose redirect lands somewhere unsafe must be stopped.

    The public base (http://8.8.8.8/v1 — an allowed, public address) answers
    302 → the cloud metadata endpoint. The client must refuse to follow and
    surface the refusal instead of silently reaching the private/link-local host.
    """
    client = _FakeClient([httpx.Response(302, headers={"location": "http://169.254.169.254/x"})])
    with pytest.raises(ValueError, match="refusing to follow"):
        guarded_exchange(client, "GET", "http://8.8.8.8/v1")
    # Only the first hop was made — the unsafe target was never requested.
    assert len(client.calls) == 1


@pytest.mark.parametrize("target", [
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata (link-local)
    "http://192.168.1.50:11434/hop",                # private LAN host
])
def test_guarded_exchange_revalidates_each_redirect_target(target):
    client = _FakeClient([httpx.Response(302, headers={"location": target})])
    with pytest.raises(ValueError, match="refusing to follow"):
        guarded_exchange(client, "GET", "http://8.8.8.8/v1")
    assert len(client.calls) == 1


def test_guarded_exchange_follows_a_redirect_only_after_revalidation():
    """A redirect to an ALLOWED target is followed (re-validated) — the hop is not
    blindly trusted, but safe hops are not blocked."""
    client = _FakeClient([
        httpx.Response(302, headers={"location": "http://8.8.8.8/v1/retried"}),
        httpx.Response(200, json={"ok": True}),
    ])
    r = guarded_exchange(client, "GET", "http://8.8.8.8/v1")
    assert r.status_code == 200
    assert [c[0] for c in client.calls] == ["http://8.8.8.8/v1", "http://8.8.8.8/v1/retried"]


def test_stream_turn_refuses_a_redirect_to_the_metadata_endpoint():
    """The streaming path (ollama / openai) must not follow a redirect either.

    Drives the real generator with a fake guarded client that answers 302 →
    link-local; the turn must stop with a refusal, and the outbound stream must
    have been opened with redirect-following disabled.
    """
    class _Ctx:
        def __init__(self, resp):
            self._resp = resp

        def __enter__(self):
            return self._resp

        def __exit__(self, *a):
            return False

    class _StreamClient:
        def __init__(self, *a, **k):
            self.calls = []

        def stream(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return _Ctx(httpx.Response(302, headers={"location": "http://169.254.169.254/x"}))

    client = _StreamClient()
    gen = assistant._stream_turn(client, "http://8.8.8.8/v1/chat/completions",
                                 {"Content-Type": "application/json"}, {"model": "x"}, False)
    with pytest.raises(ValueError, match="refusing to follow"):
        for _event in gen:
            pass
    method, url, kwargs = client.calls[0]
    assert method == "POST"
    assert kwargs.get("follow_redirects") is False


# --- Redirect hops into loopback / mapped loopback are refused ----------------------

@pytest.mark.parametrize("target", [
    "http://127.0.0.1:11434/hop",            # IPv4 loopback
    "http://[::1]:11434/hop",                # IPv6 loopback
    "http://[::ffff:127.0.0.1]:11434/hop",  # IPv4-mapped IPv6 loopback
])
def test_redirect_into_loopback_is_refused(target):
    client = _FakeClient([httpx.Response(302, headers={"location": target})])
    with pytest.raises(ValueError, match="refusing to follow"):
        guarded_exchange(client, "GET", "http://8.8.8.8/v1")
    assert len(client.calls) == 1


# --- Userinfo is refused -----------------------------------------------------------

def test_llm_url_ok_refuses_userinfo():
    for url in ("http://example@api.openai.com/v1", "http://user@127.0.0.1:11434"):
        ok, err = llm_url_ok(url)
        assert ok is False, url


def test_complete_refuses_a_userinfo_base_url_without_a_client(monkeypatch):
    import httpx as _httpx

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for a blocked URL")

    monkeypatch.setattr(_httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": "http://example@127.0.0.1:11434",
           "api_key": "", "model": "x", "timeout": 5}
    with pytest.raises(ValueError, match="refusing to reach"):
        assistant._complete(cfg, "sys", "user")
    assert opened["n"] == 0


# --- Host resolution: link-local / loopback / unresolvable / rebinding -------------

@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata
    "http://[::ffff:169.254.169.254]/",           # IPv4-mapped cloud metadata
    "http://[fe80::1]/",                          # IPv6 link-local
])
def test_llm_url_ok_refuses_link_local_hosts(url):
    ok, _err = llm_url_ok(url)
    assert ok is False, url


def test_llm_url_ok_allows_loopback_and_private_lan_for_the_operator():
    """Self-hosted Ollama: the operator's own base URL may be loopback / private LAN."""
    for url in ("http://127.0.0.1:11434", "http://192.168.1.50:11434", "http://localhost:11434"):
        ok, _err = llm_url_ok(url)
        assert ok is True, url


def test_llm_url_ok_refuses_a_host_resolving_to_loopback():
    """A host whose resolution lands on loopback is refused as a redirect target."""
    def fake_getaddrinfo(host, port, family=2, type=1, proto=6, canonname=0, flags=0):
        return [(family, type, proto, canonname, ("127.0.0.1", port))]

    orig = url_guard.socket.getaddrinfo
    url_guard.socket.getaddrinfo = fake_getaddrinfo
    try:
        ok, err = llm_url_ok("http://whatever-host.internal/hop", allow_private=False)
        assert ok is False, err
        ok, _err = llm_url_ok("http://whatever-host.internal/hop")
        assert ok is True   # operator-configured base may be loopback (self-hosted Ollama)
    finally:
        url_guard.socket.getaddrinfo = orig


def test_unresolvable_host_is_not_refused_at_validation_time():
    """Documented residual: an unresolvable host has nothing to refuse at validation
    time; the real request then fails, which callers surface as "provider
    unreachable"."""
    ok, err = llm_url_ok("http://edibl-no-such-host.invalid/hop")
    assert ok is True
    assert err is None


def test_dns_rebinding_lands_on_a_blocked_target_via_fresh_resolution():
    """Documented residual: each check resolves afresh, so a re-pointed name at a
    link-local address is caught on the next check."""
    def fake_getaddrinfo(host, port, family=2, type=1, proto=6, canonname=0, flags=0):
        return [(family, type, proto, canonname, ("169.254.169.254", port))]

    orig = url_guard.socket.getaddrinfo
    url_guard.socket.getaddrinfo = fake_getaddrinfo
    try:
        ok, err = llm_url_ok("http://rebound-name.example/hop")
        assert ok is False
    finally:
        url_guard.socket.getaddrinfo = orig
