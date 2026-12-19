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


def test_private_lan_mymeal_url_follows_the_shared_baseline(monkeypatch):
    """myMeal keeps the DEFAULT flag-off policy: the owner's plain-HTTP LAN
    opt-in (LLM_ALLOW_INSECURE_LAN) is deliberately NOT threaded into the
    sibling guard, so plain-HTTP LAN sibling URLs are refused by the shared
    https-required baseline exactly like an LLM one would be. Unresolvable
    sibling hostnames fail closed: the merged guard refuses them at the check
    (PR #80)."""
    import httpx

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("httpx client built for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)

    for url in ("http://192.168.1.9:8099", "http://10.0.0.5:8099",
                "http://172.16.0.9:8099"):
        res = integrations._get(url, "t", "/have")
        assert res["configured"] is True and res["reachable"] is False, url
        res2 = integrations._write("POST", url, "t", "/x", {})
        assert res2["configured"] is True and res2["reachable"] is False, url
    assert opened["n"] == 0   # blocked before any token-bearing request


def test_the_opt_in_does_not_leak_into_the_sibling_guard(app, monkeypatch):
    """_url_blocked behaviour is identical with the flag ON: the opt-in is
    LLM-only and integrations never reads LLM_ALLOW_INSECURE_LAN, so the same
    plain-HTTP LAN sibling URL stays refused even when the owner enabled it."""
    import httpx

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("httpx client built for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    app.config["LLM_ALLOW_INSECURE_LAN"] = True

    res = integrations._get("http://192.168.1.9:8099", "t", "/have")
    assert res["configured"] is True and res["reachable"] is False
    assert opened["n"] == 0


def test_sibling_request_is_refused_when_the_resolver_rebinds_to_loopback(monkeypatch):
    """DNS rebinding against the sibling URL: check-time resolves public over
    HTTPS (allowed, pinned), connect time resolves loopback (internal) → the
    request is refused and never sent. The base URL is https because the merged
    policy keeps public addresses HTTPS-only; the pinning is what stops the
    rebind here (the check passes, the connect is refused)."""
    import ipaddress
    import httpx
    import socket
    from app.services import integrations as integ
    from app.services.url_guard import PinnedHTTPTransport

    def fake(host, port=None, *a, **k):
        try:
            ipaddress.ip_address(host)
            ip = "127.0.0.1"
        except ValueError:
            ip = "8.8.8.8"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]
    monkeypatch.setattr(socket, "getaddrinfo", fake)

    sent = {"n": 0}

    class _FakePool:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def handle_request(self, req):
            sent["n"] += 1
            raise RuntimeError("should not be sent")

    real_client = httpx.Client

    def _client(*a, **k):
        transport = PinnedHTTPTransport(pinned_ip="8.8.8.8", pinned_port=8099, validated=["8.8.8.8"])
        transport._pool = _FakePool()
        return real_client(transport=transport, timeout=8,
                           base_url="https://api.mymeal.com:8099")

    monkeypatch.setattr(httpx, "Client", _client)

    res = integ._get("https://api.mymeal.com:8099", "tok", "/api/v1/recipes")
    assert res["reachable"] is False   # refused, not sent
    assert sent["n"] == 0

