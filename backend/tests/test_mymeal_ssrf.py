"""The connected-app (myMeal / HomeHoard) URL guard — url_guard.sibling_url_ok.

The URL carries the bearer token and the sibling's JSON is shown to the
household, so it must not become a way for any household owner (with open
registration, any registrant) to drive or read devices on the LAN. The policy:

- https: any address except link-local / unspecified.
- plain HTTP: loopback; as an HA add-on, the Supervisor's add-on container range
  172.30.33.0/24 (`http://local-<slug>`) and its v6 twin; any other private
  address (RFC1918, fc00::/7) ONLY when the URL is operator-set (env), never
  from a household's UI override. Public plain HTTP: refused.
- the LLM plain-HTTP opt-in has no effect here.

Every test stubs DNS: CI cannot resolve `local-mymeal`, and an unresolvable host
passes the guard — which is how the earlier sibling breakage shipped unseen.
Several names resolve to more than one address, because the guard must judge all
of them.
"""
import socket

import httpx
import pytest

from _http import mock_client

from app.services import integrations
from app.services.url_guard import sibling_url_ok

_DNS = {
    "local-mymeal": ["172.30.33.5"],                       # add-on container
    "dual-mymeal": ["172.30.33.5", "fd0c:ac1e:2100::5"],   # dual-stack add-on
    "v6only": ["fd0c:ac1e:2100::2"],                       # v6 alone: not enough
    "supervisor": ["172.30.32.2"], "gateway": ["172.30.32.1"],
    "mymeal": ["172.18.0.4"],                              # compose bridge
    "lan-mymeal": ["192.168.1.50"], "ula-mymeal": ["fd12:3456::7"],
    "cgnat-mymeal": ["100.64.0.5"],
    "public-mymeal": ["93.184.216.34"], "meta": ["169.254.169.254"],
    # mixed answers: one allowed address must not carry a refused one through
    "mixed-addon-public": ["172.30.33.5", "93.184.216.34"],
    "mixed-loop-lan": ["127.0.0.1", "192.168.1.5"],
    "mixed-loop-meta": ["127.0.0.1", "169.254.169.254"],
    "mixed-addon-supervisor": ["172.30.33.5", "172.30.32.2"],
}


@pytest.fixture
def dns(monkeypatch):
    def fake(host, *a, **k):
        ips = _DNS.get(host)
        if ips is None:
            try:
                socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
            except OSError:
                raise socket.gaierror("does not resolve")
            ips = [host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
                 6, "", (ip, 0)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


@pytest.fixture
def addon(monkeypatch, dns):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")


@pytest.fixture
def standalone(monkeypatch, dns):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)


def _capture(monkeypatch, status=200, body=None):
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(status, json=body or {"items": []})

    mock_client(monkeypatch, handler)
    return seen


def _ok(url, operator_set=False):
    return sibling_url_ok(url, operator_set=operator_set)[0]


# --- Supported deployments -------------------------------------------------


def test_addon_sibling_saved_from_the_ui_is_reached(second_client, addon, monkeypatch):
    seen = _capture(monkeypatch)
    r = second_client.put("/api/v1/integrations/mymeal",
                          json={"url": "http://local-mymeal:8000", "token": "t"})
    assert r.status_code == 200
    r = second_client.post("/api/v1/integrations/mymeal/test").get_json()
    assert r["reachable"] is True
    # (saving also syncs the unit vocabulary: /units)
    assert ("http://local-mymeal:8000/api/v1/plan/ingredients", "Bearer t") in seen
    assert {u.split("/", 3)[2] for u, _a in seen} == {"local-mymeal:8000"}


def test_dual_stack_addon_sibling_is_reached(addon):
    assert _ok("http://dual-mymeal:8000")


def test_compose_sibling_from_the_environment_is_reached(app, standalone, monkeypatch):
    """The documented compose setup: EDIBL_MYMEAL_URL=http://mymeal:8000."""
    seen = _capture(monkeypatch)
    app.config["MYMEAL_URL"] = "http://mymeal:8000"
    app.config["MYMEAL_TOKEN"] = "t"
    with app.test_request_context():
        res = integrations.mymeal_get("/api/v1/plan/ingredients")
    assert res["reachable"] is True and len(seen) == 1


def test_operator_set_private_networks(standalone):
    for url in ("http://mymeal:8000", "http://lan-mymeal", "http://ula-mymeal",
                "http://10.0.0.5:8099", "http://mixed-loop-lan"):
        assert _ok(url, operator_set=True), url


def test_loopback_and_https_are_allowed_from_anywhere(standalone):
    for url in ("http://127.0.0.1:8000", "http://[::1]:8000", "https://public-mymeal",
                "https://lan-mymeal", "https://local-mymeal"):
        assert _ok(url), url


# --- Refusals that must survive ---------------------------------------------


@pytest.mark.parametrize("mode", ["addon", "standalone"])
@pytest.mark.parametrize("opt_in", [False, True])
def test_ui_saved_lan_url_is_refused_in_every_mode(request, app, second_client,
                                                   monkeypatch, mode, opt_in):
    """The reviewer's PoC: a self-registered owner points the integration at a LAN
    device with an owner-chosen path. Refused at save and, if it is in the
    store anyway, at the point of use — before any request."""
    request.getfixturevalue(mode)
    app.config["LLM_ALLOW_INSECURE_LAN"] = opt_in
    seen = _capture(monkeypatch, body={"suggestions": [{"internal": "lan-secret"}]})
    for url in ("http://192.168.1.50/relay/0", "http://lan-mymeal:80",
                "http://10.0.0.1:8080", "http://ula-mymeal"):
        r = second_client.put("/api/v1/integrations/mymeal", json={"url": url})
        assert r.status_code == 422, (url, r.get_json())
    from app.extensions import db
    from app.models import User
    from app.services.settings import set_mymeal
    with app.app_context():
        gid = db.session.query(User).filter_by(email="b@b.com").one().group_id
        set_mymeal(gid, url="http://lan-mymeal:80")  # as if saved before this fix
        db.session.commit()
    r = second_client.get("/api/v1/cook/suggestions").get_json()
    assert "lan-secret" not in str(r)
    assert seen == []


def test_addon_range_is_only_special_as_an_addon(standalone):
    assert not _ok("http://local-mymeal:8000")


@pytest.mark.parametrize("url", [
    "http://supervisor/", "http://gateway/", "http://172.30.32.2:80/",
    "http://v6only:8000", "http://mixed-addon-supervisor",
    "http://mixed-addon-public", "http://public-mymeal:8000", "http://93.184.216.34",
    "http://cgnat-mymeal",
])
def test_plain_http_refusals_as_an_addon(addon, url):
    """Supervisor / gateway / DNS addresses are not the add-on range; a v6 hassio
    address only counts beside a v4 add-on address; one public address in the
    answer refuses the whole URL; CGNAT is not a sibling network."""
    assert not _ok(url), url


@pytest.mark.parametrize("url", ["http://public-mymeal", "http://mixed-addon-public",
                                 "http://cgnat-mymeal", "http://100.64.0.1"])
def test_operator_set_does_not_admit_public_or_cgnat(standalone, url):
    assert not _ok(url, operator_set=True), url


@pytest.mark.parametrize("url", ["http://meta", "https://meta", "http://mixed-loop-meta",
                                 "https://mixed-loop-meta", "http://0.0.0.0:8000",
                                 "https://0.0.0.0/", "https://[::]/",
                                 "https://[::ffff:169.254.169.254]/",
                                 "http://[fe80::1]:8000"])
@pytest.mark.parametrize("operator_set", [False, True])
def test_link_local_and_unspecified_are_refused_everywhere(addon, url, operator_set):
    assert not _ok(url, operator_set=operator_set), url


def test_the_llm_opt_in_does_not_leak_into_the_sibling_guard(app, addon):
    urls = ("http://local-mymeal:8000", "http://lan-mymeal", "http://public-mymeal",
            "http://meta", "https://public-mymeal")
    with app.app_context():  # judged where the token is attached
        app.config["LLM_ALLOW_INSECURE_LAN"] = False
        off = [integrations._url_refusal(u) is None for u in urls]
        app.config["LLM_ALLOW_INSECURE_LAN"] = True
        on = [integrations._url_refusal(u) is None for u in urls]
    assert off == on == [True, False, False, False, True]


def test_refused_before_the_token_is_sent(addon, monkeypatch):
    seen = _capture(monkeypatch)
    for url in ("http://169.254.169.254", "http://lan-mymeal"):
        assert integrations._get(url, "secrettoken", "/have")["reachable"] is False
        assert integrations._write("POST", url, "t", "/x", {})["reachable"] is False
    assert seen == []


def test_refusal_carries_the_curated_reason(addon):
    res = integrations._get("http://public-mymeal:8000", "t", "/have")
    assert "use https://" in res["error"]
    res = integrations._get("http://lan-mymeal", "t", "/have")
    assert "set by the operator" in res["error"]


# --- Error text crossing the API boundary -----------------------------------


def test_status_errors_reveal_the_status_class_only(second_client, addon, monkeypatch):
    """The reviewer's status/port oracle: the raw HTTPStatusError text named the
    target URL and the exact status."""
    _capture(monkeypatch, status=401)
    second_client.put("/api/v1/integrations/mymeal", json={"url": "http://local-mymeal:8080"})
    r = second_client.post("/api/v1/integrations/mymeal/test").get_json()
    assert r["error"] == "connected app answered with an HTTP 4xx error"
    assert "172.30" not in str(r) and "local-mymeal" not in str(r)


def test_connection_errors_are_curated(addon, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("[Errno 111] Connection refused to 172.30.33.5:8080")

    mock_client(monkeypatch, handler)
    res = integrations._get("http://local-mymeal:8080", "t", "/have")
    assert res["error"] == "connected app is unreachable"


# --- Discovery probe ---------------------------------------------------------


def test_discovery_probe_uses_the_sibling_policy(addon, monkeypatch):
    calls = []

    class _R:
        status_code = 200

    monkeypatch.setattr(httpx, "get", lambda url, **k: calls.append(url) or _R())
    assert integrations._probe_mymeal("local-mymeal", 8000)["reachable"] is True
    assert integrations._probe_mymeal("meta", 80) == {
        "reachable": False, "status": None, "error": "not allowed"}
    assert calls == ["http://local-mymeal:8000/api/v1/status"]


# --- Pinning (PR #80): the connect lands on a validated address -------------


def test_private_lan_mymeal_url_follows_the_shared_baseline(monkeypatch, dns):
    """myMeal keeps the DEFAULT flag-off policy: the owner's plain-HTTP LAN
    opt-in (LLM_ALLOW_INSECURE_LAN) is deliberately NOT threaded into the
    sibling guard, so plain-HTTP LAN sibling URLs are refused by the shared
    https-required baseline exactly like an LLM one would be — refused at the
    check, before any token-bearing client is built."""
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


def test_sibling_request_is_refused_when_the_resolver_rebinds_to_loopback(monkeypatch):
    """DNS rebinding against the sibling URL: check-time resolves public over
    HTTPS (allowed, pinned), connect time resolves loopback (internal) → the
    request is refused and never sent. The base URL is https because the merged
    policy keeps public addresses HTTPS-only; the pinning is what stops the
    rebind here (the check passes, the connect is refused)."""
    import ipaddress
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
        transport = PinnedHTTPTransport(pinned_ip="8.8.8.8", pinned_port=8099,
                                        validated=["8.8.8.8"])
        transport._pool = _FakePool()
        return real_client(transport=transport, timeout=8,
                           base_url="https://api.mymeal.com:8099")

    monkeypatch.setattr(httpx, "Client", _client)

    res = integrations._get("https://api.mymeal.com:8099", "tok", "/api/v1/recipes")
    assert res["reachable"] is False   # refused, not sent
    assert sent["n"] == 0
