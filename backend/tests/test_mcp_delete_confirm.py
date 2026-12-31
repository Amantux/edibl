"""MCP `delete_stock` is a two-step confirm.

A delete is a discard with no ledger event and no undo, so one misheard or
prompt-injected call must not be able to remove food. The first call returns a
preview naming the exact lot and changes nothing; only `confirm=true` acts, and
an ambiguous name refuses even when confirmed.

Drives the real tool against the real Flask app (as test_stock_resolution does).
"""
import json

import httpx
import pytest

import edibl_mcp


def _fn(tool):
    return getattr(tool, "fn", tool)


def _login(app, email):
    c = app.test_client()
    c.post("/api/v1/users/register", json={"email": email, "password": "password", "name": "X"})
    token = c.post("/api/v1/users/login",
                   json={"email": email, "password": "password"}).get_json()["token"]
    c.environ_base["HTTP_AUTHORIZATION"] = token
    return c, token


@pytest.fixture()
def mcp_api(app, monkeypatch):
    """The MCP server's HTTP client pointed at the test app, as household A."""
    client, token = _login(app, "a@t.com")
    http = httpx.Client(transport=httpx.WSGITransport(app=app),
                        base_url="http://testserver/api/v1",
                        headers={"Authorization": token}, timeout=15)
    monkeypatch.setattr(edibl_mcp, "_HTTP", http)
    yield client
    http.close()


def _add(client, name, **kw):
    body = {"productName": name, "quantity": 1, "unit": "count"}
    body.update(kw)
    r = client.post("/api/v1/stock", json=body)
    assert r.status_code in (200, 201), r.get_json()
    return r.get_json()


def _lot_ids(client):
    return {i["id"] for i in client.get("/api/v1/stock").get_json()["items"]}


def test_preview_names_the_lot_and_changes_nothing(mcp_api):
    fridge = mcp_api.post("/api/v1/locations", json={"name": "Garage fridge"}).get_json()
    lot = _add(mcp_api, "Milk", quantity=2, unit="l", locationId=fridge["id"],
               expiryDate="2027-01-05")

    out = _fn(edibl_mcp.delete_stock)("milk")

    for part in ("2", "l", "Milk", "Garage fridge", "2027-01-05", lot["id"], "confirm=true"):
        assert part in out, part
    assert _lot_ids(mcp_api) == {lot["id"]}, "a preview must not delete"


def test_confirm_deletes_exactly_the_previewed_lot(mcp_api):
    soon = _add(mcp_api, "Milk", expiryDate="2027-01-02")
    later = _add(mcp_api, "Milk", expiryDate="2027-02-01")

    preview = _fn(edibl_mcp.delete_stock)("milk")
    assert soon["id"] in preview          # FEFO: the soonest lot is the one offered
    out = _fn(edibl_mcp.delete_stock)(soon["id"], confirm=True)

    assert out.startswith("Removed")
    assert _lot_ids(mcp_api) == {later["id"]}


def test_ambiguous_name_refuses_even_when_confirmed(mcp_api):
    _add(mcp_api, "Almond milk")
    _add(mcp_api, "Coconut milk")

    out = _fn(edibl_mcp.delete_stock)("milk", confirm=True)

    assert "matches several things" in out
    assert len(_lot_ids(mcp_api)) == 2


def test_other_household_lot_id_is_not_found(app, mcp_api):
    other, _tok = _login(app, "b@t.com")
    theirs = _add(other, "Steak")

    for confirm in (False, True):
        out = _fn(edibl_mcp.delete_stock)(theirs["id"], confirm=confirm)
        assert "No stock matching" in out
    assert _lot_ids(other) == {theirs["id"]}, "another household's lot survives"


def test_missing_lot_id_is_not_found(mcp_api):
    out = _fn(edibl_mcp.delete_stock)("00000000-0000-0000-0000-000000000000", confirm=True)
    assert "No stock matching" in out


def test_read_only_key_is_refused_delete_stock():
    # The guard 403s any tools/call not on the read allowlist for a read key.
    assert "delete_stock" not in edibl_mcp.READ_TOOLS
    body = json.dumps({"method": "tools/call",
                       "params": {"name": "delete_stock",
                                  "arguments": {"name": "milk", "confirm": True}}}).encode()
    assert edibl_mcp._body_has_write_toolcall(body) is True


def test_description_tells_the_client_about_both_steps():
    doc = _fn(edibl_mcp.delete_stock).__doc__
    assert "WITHOUT `confirm`" in doc and "confirm=true" in doc
    assert "Never pass confirm=true on the first call" in doc
