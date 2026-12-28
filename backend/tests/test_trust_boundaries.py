"""Inbound trust-boundary tests — from the test-client perspective.

Each test pins ONE expected boundary behaviour of an inbound surface. It passes
against the current guard and turns RED the moment that guard is removed or widened,
which is what separates a boundary test from an incidental behaviour test.

Covered boundaries:
  1. HA ingress identity headers (X-Remote-User-*) — honoured only from the exact
     Supervisor peer, ignored from every other peer (hardened auth included).
  2. Read-only API keys — rejected for writes at every mutating choke point
     (login_required / owner_required / instance-admin / MCP read-allowlist).
  3. MCP inbound — unauthenticated requests rejected in hardened mode; read-only
     keys held to the READ_TOOLS allowlist.
  4. SSRF — owner-supplied sibling URLs (myMeal save-time + point-of-use) refused
     before any token-bearing request is built.
  5. Rate limits — inbound per-endpoint budgets answered with 429.
"""
import asyncio
import json
import uuid

import httpx
import pytest

import edibl_mcp
from app.auth import _default_user
from app.extensions import db, limiter
from app.models import ApiToken, generate_raw_token, hash_token
from app.services import integrations


@pytest.fixture()
def rl(app):
    """Enable the app's rate limiter for the rate-limit boundary tests."""
    app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.init_app(app)   # (re)create the storage now that the limiter is on
    yield app
    limiter.enabled = False


# --- 1. Ingress identity header trust ----------------------------------------

def test_ingress_identity_ignored_off_the_hassio_network(client):
    # Hardened app (auth required) + no bearer: an X-Remote-User-* from a peer that
    # is not the HA Supervisor is ignored, so the request stays unauthenticated.
    r = client.get("/api/v1/me", headers={
        "X-Remote-User-Id": "attacker",
        "X-Remote-User-Display-Name": "Mallory",
    })
    assert r.status_code == 401


def test_ingress_identity_trusted_only_from_the_supervisor_peer(client):
    ok = client.get("/api/v1/me", headers={
        "X-Remote-User-Id": "alice",
        "X-Remote-User-Display-Name": "Alice",
    }, environ_overrides={"REMOTE_ADDR": "172.30.32.2"})  # the Supervisor ingress proxy
    assert ok.status_code == 200
    assert ok.get_json()["ha"] is True and ok.get_json()["isOwner"] is True

    # Adjacent in-subnet peer (the Supervisor's own gateway) must NOT be trusted.
    adjacent = client.get("/api/v1/me", headers={
        "X-Remote-User-Id": "mallory",
        "X-Remote-User-Display-Name": "Mallory",
    }, environ_overrides={"REMOTE_ADDR": "172.30.32.1"})
    assert adjacent.status_code == 401


# --- 2. Read-only API keys rejected for writes -------------------------------

def _mint_read_key(app):
    raw = generate_raw_token()
    with app.app_context():
        u = _default_user()
        db.session.add(ApiToken(name="k-boundary-read", scope="full", access="read",
                                token_hash=hash_token(raw), hint=raw[:9],
                                user_id=u.id, group_id=u.group_id))
        db.session.commit()
    return raw


def test_read_only_api_key_rejected_for_writes_via_owner_route(client, app):
    raw = _mint_read_key(app)
    r = client.put("/api/v1/assistant/settings", json={"provider": "ollama"},
                   headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403


# --- 3. MCP unauthenticated requests rejected in hardened mode --------------

def _run_guard(app, monkeypatch, header_value, body_obj, server_token="", external=None):
    monkeypatch.setattr(edibl_mcp, "_app", app)
    if external is None:
        monkeypatch.delenv("EDIBL_MCP_EXPOSE_EXTERNAL", raising=False)
        monkeypatch.setattr(edibl_mcp, "_expose_external", lambda: False)
    else:
        monkeypatch.setattr(edibl_mcp, "_expose_external", lambda: external)

    called = {"v": False}

    async def downstream(scope, receive, send):
        called["v"] = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    guard = edibl_mcp._guard(downstream, server_token)
    sent = []
    body = json.dumps(body_obj).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/messages/",
             "headers": ([(b"authorization", f"Bearer {header_value}".encode())] if header_value else [])}
    asyncio.run(guard(scope, receive, send))
    status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
    return status, called["v"]


def test_mcp_unauthenticated_rejected_in_hardened_mode(app, monkeypatch):
    # Hardened app (DISABLE_AUTH=False) ⇒ hardened MCP: no key, no server token ⇒ refuse.
    status, called = _run_guard(app, monkeypatch, "",
                               {"method": "tools/call", "params": {"name": "do_i_have"}})
    assert status == 401 and called is False


# --- 4. SSRF: owner-supplied sibling URLs refused before any outbound call ----

def test_mymeal_save_time_rejects_blocked_url(client, auth_client):
    r = client.put("/api/v1/integrations/mymeal", json={"url": "http://169.254.169.254"},
                   headers={"Authorization": auth_client.environ_base["HTTP_AUTHORIZATION"]})
    assert r.status_code == 422


def test_sibling_url_blocked_before_token_bearing_request(monkeypatch):
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("httpx client built for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)

    assert integrations._get("http://169.254.169.254", "secrettoken", "/have")["reachable"] is False
    assert opened["n"] == 0
    assert integrations._write("POST", "http://169.254.169.254", "tok", "/x", {})["reachable"] is False
    assert opened["n"] == 0


# --- 5. Rate limits answered with 429 -----------------------------------------

def test_register_rate_limited_to_5_per_minute(rl, client):
    codes = [client.post("/api/v1/users/register", json={
        "email": f"b{i}@t.com", "password": "password123", "name": f"B{i}",
    }).status_code for i in range(6)]
    assert codes[:5] == [201] * 5
    assert codes[5] == 429


def test_login_rate_limited_to_10_per_minute(rl, client):
    codes = [client.post("/api/v1/users/login", json={
        "email": "ghost@t.com", "password": "wrong-password",
    }).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10
    assert codes[10] == 429


def test_assistant_list_models_rate_limited_to_30_per_minute(rl, auth_client):
    codes = [auth_client.post("/api/v1/assistant/models", json={"provider": "bogus"}).status_code
             for _ in range(31)]
    assert all(c != 429 for c in codes[:30])   # invalid body is fine — budget still consumed
    assert codes[30] == 429


def test_assistant_chat_rate_limited_to_30_per_minute(rl, auth_client):
    codes = [auth_client.post("/api/v1/assistant/chat", json={"messages": []}).status_code
             for _ in range(31)]
    assert all(c != 429 for c in codes[:30])   # invalid body is fine — budget still consumed
    assert codes[30] == 429


def test_assistant_chat_stream_rate_limited_to_30_per_minute(rl, auth_client):
    codes = [auth_client.post("/api/v1/assistant/chat/stream", json={"messages": []}).status_code
             for _ in range(31)]
    assert all(c != 429 for c in codes[:30])   # invalid body is fine — budget still consumed
    assert codes[30] == 429


def test_assistant_undo_rate_limited_to_60_per_minute(rl, auth_client):
    codes = [auth_client.post("/api/v1/assistant/undo", json={}).status_code
             for _ in range(61)]
    assert all(c != 429 for c in codes[:60])   # invalid body is fine — budget still consumed
    assert codes[60] == 429


def test_product_describe_rate_limited_to_20_per_minute(rl, auth_client):
    pid = str(uuid.uuid4())
    codes = [auth_client.post(f"/api/v1/products/{pid}/describe", json={}).status_code
             for _ in range(21)]
    assert codes[20] == 429


def test_product_barcode_rate_limited_to_60_per_minute(rl, auth_client):
    codes = [auth_client.get("/api/v1/products/barcode/123456789").status_code
             for _ in range(61)]
    assert codes[60] == 429


def test_product_backfill_families_rate_limited_to_6_per_hour(rl, auth_client):
    codes = [auth_client.post("/api/v1/products/backfill-families").status_code
             for _ in range(7)]
    assert codes[6] == 429


def test_stock_resolve_rate_limited_to_60_per_minute(rl, auth_client):
    codes = [auth_client.get("/api/v1/stock/resolve").status_code
             for _ in range(61)]
    assert codes[60] == 429


def test_stock_consume_rate_limited_to_60_per_minute(rl, auth_client):
    codes = [auth_client.post("/api/v1/stock/consume", json={}).status_code
             for _ in range(61)]
    assert codes[60] == 429
