"""The stored myMeal integration URL is validated at the point of use.

Edibl blocks link-local for the owner-supplied LLM URL (url_guard.llm_url_ok,
applied at save AND use), but the myMeal URL — set by the same owner at the
same trust level — bypassed the guard entirely. It is fetched with the stored
bearer token attached and the response reflected to the caller, so an owner (or
an env/options value) could turn it into an SSRF oracle at 169.254.169.254.
"""
from app.services import integrations


def test_link_local_mymeal_url_is_refused_before_the_request(monkeypatch):
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("httpx client built for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)

    res = integrations._get("http://169.254.169.254", "secrettoken", "/have")
    assert res["reachable"] is False
    assert opened["n"] == 0   # blocked before any token-bearing request

    res2 = integrations._write("POST", "http://169.254.169.254", "tok", "/x", {})
    assert res2["reachable"] is False
    assert opened["n"] == 0


def test_private_lan_mymeal_url_still_reaches_the_sibling(monkeypatch):
    import httpx

    class _Resp:
        content = b"{}"
        def raise_for_status(self): pass
        def json(self): return {"ok": True}

    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, path, params=None): return _Resp()
        def request(self, *a, **k): return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)

    assert integrations._get("http://192.168.1.9:8099", "t", "/have")["reachable"] is True
    assert integrations._write("POST", "http://10.0.0.5:8099", "t", "/x", {})["reachable"] is True


def test_the_sibling_guard_routes_through_the_module(monkeypatch):
    """The point-of-use sibling guard must be url_guard.assert_url_ok — the same
    policy the LLM base URL goes through — not a local re-implementation."""
    from app.services import url_guard

    calls = []
    real = url_guard.assert_url_ok

    def spy(url, *, context, allow_private=True):
        calls.append((url, context, allow_private))
        real(url, context=context, allow_private=allow_private)

    monkeypatch.setattr(url_guard, "assert_url_ok", spy)

    # Link-local → blocked, via the module's policy (context preserved).
    assert integrations._url_blocked("http://169.254.169.254") is True
    assert calls == [("http://169.254.169.254", "connected-app URL", True)]
    # Private LAN → still allowed (the whole point of allow_private).
    assert integrations._url_blocked("http://192.168.1.9:8099") is False
    assert calls[-1] == ("http://192.168.1.9:8099", "connected-app URL", True)


def test_a_blank_sibling_url_is_allowed_by_the_guard():
    """Blank = nothing configured → nothing to reach; the policy allows it and the
    graceful envelope reports the sibling as unconfigured."""
    assert integrations._url_blocked("") is False

