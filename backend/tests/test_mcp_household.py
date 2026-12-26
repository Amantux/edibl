"""The MCP sidecar acts as ONE household: every outbound REST call carries the
integration token, which is bound to one household. So an inbound key is only
acceptable if it belongs to that same household — otherwise a key minted by
household B authorises calls that are then executed against household A.

These tests drive the real outbound path (the sidecar's httpx client pointed at
the Flask app over WSGI), and every key is minted the way a user mints one —
`POST /tokens` as a registered owner — so "which household" is answered by the
REST API itself, not by a test double or a hand-inserted row.
"""
import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

import edibl_mcp
from app.integration_token import ensure_integration_token


def _register(app, email):
    c = app.test_client()
    c.post("/api/v1/users/register",
           json={"email": email, "password": "password", "name": email})
    jwt = c.post("/api/v1/users/login",
                 json={"email": email, "password": "password"}).get_json()["token"]
    c.environ_base["HTTP_AUTHORIZATION"] = jwt
    return c


def _mint(client, scope="full", access="write"):
    r = client.post("/api/v1/tokens", json={"name": "k", "scope": scope, "access": access})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["token"]


@pytest.fixture()
def households(app, monkeypatch):
    """Operator A registers, then the integration token is minted (so the
    sidecar acts as A's household), then stranger B registers their own.
    Returns (a_client, b_client)."""
    a = _register(app, "a@a.test")
    tok = ensure_integration_token(app)
    b = _register(app, "b@b.test")
    http = httpx.Client(transport=httpx.WSGITransport(app=app),
                        base_url="http://testserver/api/v1",
                        headers={"Authorization": f"Bearer {tok}"}, timeout=15)
    monkeypatch.setattr(edibl_mcp, "_app", app)
    monkeypatch.setattr(edibl_mcp, "_HTTP", http)
    monkeypatch.setattr(edibl_mcp, "_OUTBOUND_GROUP_ID", None)
    monkeypatch.setattr(edibl_mcp, "_OUTBOUND_RETRY_AT", 0.0)
    yield a, b
    http.close()


def _run_guard(raw, tool):
    called = {"v": False}

    async def downstream(scope, receive, send):
        called["v"] = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": {}}}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    sent = []

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/messages/",
             "headers": [(b"authorization", f"Bearer {raw}".encode())]}
    asyncio.run(edibl_mcp._guard(downstream, "")(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, called["v"]


KEY_KINDS = [(s, a) for s in ("mcp", "full") for a in ("write", "read")]


# --- the hole: another household's key, every scope × access ----------------

@pytest.mark.parametrize("scope,access", KEY_KINDS)
@pytest.mark.parametrize("tool", ["whats_in_stock", "delete_stock"])
def test_other_household_key_cannot_reach_any_tool(households, scope, access, tool):
    _a, b = households
    assert _run_guard(_mint(b, scope, access), tool) == (401, False)


@pytest.mark.parametrize("scope,access", KEY_KINDS)
def test_key_checks_reject_other_household(households, scope, access):
    _a, b = households
    raw = _mint(b, scope, access)
    assert edibl_mcp._key_ok(raw) is False
    assert edibl_mcp._key_access(raw) == ""


def test_refusal_is_a_plain_401_but_is_logged_with_the_hint(households, caplog):
    _a, b = households
    raw = _mint(b, "mcp")
    with caplog.at_level(logging.WARNING, logger="edibl.mcp"):
        assert edibl_mcp._key_ok(raw) is False
    lines = [r.getMessage() for r in caplog.records if "different household" in r.getMessage()]
    assert len(lines) == 1
    assert raw[:9] in lines[0] and raw not in lines[0], "hint only, never the key"


# --- the acting household's own keys still work ------------------------------

@pytest.mark.parametrize("scope,access", KEY_KINDS)
def test_same_household_keys_pass(households, scope, access):
    a, _b = households
    raw = _mint(a, scope, access)
    assert edibl_mcp._key_ok(raw) is True
    assert edibl_mcp._key_access(raw) == access
    assert _run_guard(raw, "whats_in_stock") == (200, True)
    assert _run_guard(raw, "delete_stock") == ((200, True) if access == "write"
                                               else (403, False))


# --- debug keys: instance-admin only, no household check, never domain ------

def test_debug_key_works_when_admin_household_is_not_the_acting_one(app, monkeypatch):
    # Fresh-install order: the token is minted first, into a synthetic household;
    # the operator registers next (a new household) and is NOT the instance admin.
    # Make the acting household something else and check the admin's key anyway.
    admin = _register(app, "admin@a.test")       # first household ⇒ instance admin
    dbg = _mint(admin, "debug", "read")
    monkeypatch.setattr(edibl_mcp, "_app", app)
    monkeypatch.setattr(edibl_mcp, "_outbound_group_id", lambda: "some-other-household")
    assert edibl_mcp._key_scope(dbg) == "debug"


def test_debug_key_still_cannot_reach_a_domain_tool(households):
    a, _b = households
    dbg = _mint(a, "debug", "read")              # A registered first ⇒ instance admin
    assert _run_guard(dbg, "whats_in_stock") == (403, False)
    assert edibl_mcp._key_ok(dbg) is False


# --- fail closed when the acting household can't be determined ---------------

def test_unknown_outbound_household_rejects_every_key(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    # The sidecar's outbound credential no longer authenticates: /users/self is
    # a 401, so the acting household is unknown.
    monkeypatch.setattr(edibl_mcp._HTTP, "headers", httpx.Headers({}))
    assert edibl_mcp._outbound_group_id() is None
    assert edibl_mcp._key_ok(full) is False
    assert edibl_mcp._key_access(full) == ""


def test_key_with_no_household_is_rejected(households):
    # The column is NOT NULL, so this cannot come from the DB today; the guard
    # must not depend on that.
    edibl_mcp._outbound_group_id()
    assert edibl_mcp._same_household(SimpleNamespace(group_id=None)) is False


def _clock(monkeypatch, start=1000.0):
    t = {"now": start}
    monkeypatch.setattr(edibl_mcp, "_now", lambda: t["now"])
    return t


def test_unreachable_rest_refuses_then_retries_after_the_window(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    clock = _clock(monkeypatch)
    calls = {"n": 0}
    real_get = edibl_mcp._get

    def down(*_a, **_k):
        calls["n"] += 1
        raise httpx.ConnectError("REST not up yet")
    monkeypatch.setattr(edibl_mcp, "_get", down)
    assert edibl_mcp._key_ok(full) is False
    # REST comes up, but inside the window nothing is asked again.
    monkeypatch.setattr(edibl_mcp, "_get", real_get)
    assert edibl_mcp._key_ok(full) is False
    assert calls["n"] == 1
    clock["now"] += edibl_mcp._OUTBOUND_RETRY_SECONDS + 0.1
    assert edibl_mcp._key_ok(full) is True       # the failure was never cached as final


def test_a_hung_rest_is_asked_once_per_request_not_per_check(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    _clock(monkeypatch)
    calls = {"n": 0}

    def hung(*_a, **_k):
        calls["n"] += 1
        raise httpx.ReadTimeout("hung")
    monkeypatch.setattr(edibl_mcp, "_get", hung)
    assert _run_guard(full, "whats_in_stock") == (401, False)
    assert _run_guard(full, "whats_in_stock") == (401, False)
    assert calls["n"] == 1, "a failed lookup is not repeated for every check/request"


def test_lookup_uses_a_short_timeout(households, monkeypatch):
    seen = {}
    real_get = edibl_mcp._get

    def spy(path, params=None, timeout=httpx.USE_CLIENT_DEFAULT):
        seen["timeout"] = timeout
        return real_get(path, params, timeout=timeout)
    monkeypatch.setattr(edibl_mcp, "_get", spy)
    assert edibl_mcp._outbound_group_id() is not None
    assert seen["timeout"] == edibl_mcp._OUTBOUND_TIMEOUT_SECONDS < 10


def test_older_rest_without_a_group_field_refuses_and_retries(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    clock = _clock(monkeypatch)
    real_get = edibl_mcp._get

    def no_group(path, *args, **kwargs):
        item = dict(real_get(path, *args, **kwargs)["item"])
        item.pop("groupId")
        return {"item": item}
    monkeypatch.setattr(edibl_mcp, "_get", no_group)
    assert edibl_mcp._key_ok(full) is False      # 200 but no group ⇒ unknown ⇒ refuse
    monkeypatch.setattr(edibl_mcp, "_get", real_get)
    clock["now"] += edibl_mcp._OUTBOUND_RETRY_SECONDS + 0.1
    assert edibl_mcp._key_ok(full) is True       # not cached as unknown forever
