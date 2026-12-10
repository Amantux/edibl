"""Contract pins for the one-tap "Toss it" (whole-lot toss + undo).

The frontend feature posts POST /stock/<id>/consume with ONLY {outcome} — no
quantity key, which means "the whole lot" (consume() docstring; see
services/inventory/commands.py consume_lot). The undo toast is wired to
POST /stock/<id>/unconsume keyed on the response's `consumptionId`, and the
Dashboard / Stock expiring rows must carry every field the one-tap renders and
guards on (id, quantity, quantityKind, finished, expiryStatus, daysToExpiry,
product name).

These tests pin that wire contract so refactors cannot silently break the
feature. No production code is touched here: if a pin fails, the feature's
assumptions are wrong and the frontend plan must be revisited, not patched
around.
"""
from datetime import datetime, timezone, timedelta

import pytest


def _iso(days):
    """An ISO expiry date `days` from now (negative = already expired)."""
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _add(client, name, **kw):
    body = {"productName": name, **kw}
    return client.post("/api/v1/stock", json=body).get_json()


# --- (1)+(2) whole-lot loss consume, and undo restoring it -------------------
# Both loss outcomes the one-tap sends are pinned: 'expired' for rows the
# dashboard marks expired, 'discarded' otherwise.
@pytest.mark.parametrize("outcome", ["expired", "discarded"])
def test_whole_lot_loss_consume_finishes_lot_and_counts_as_waste(auth_client, outcome):
    lot = _add(auth_client, "Yogurt", quantity=4, unit="cup")
    r = auth_client.post(f"/api/v1/stock/{lot['id']}/consume",
                         json={"outcome": outcome})   # NO quantity => whole lot
    assert r.status_code == 200
    body = r.get_json()
    # The handles the one-tap needs: success + undo toast keyed on these.
    assert body["id"] == lot["id"]
    assert body["consumptionId"] and body["eventId"]
    assert body["consumedAmount"] == 4
    # stock_out fields the row renderer / toss guard read.
    assert body["quantity"] == 0
    assert body["finished"] is True
    assert body["quantityKind"] == "exact"
    assert body["expiryStatus"] in ("fresh", "expiring", "expired", "unknown")
    assert body["product"]["name"] == "Yogurt"
    # The lot is done — it drops out of active stock.
    assert auth_client.get(f"/api/v1/stock/{lot['id']}").get_json()["finished"] is True
    # The loss is counted as waste in the product insights.
    ins = auth_client.get(
        f"/api/v1/products/{lot['product']['id']}/insights").get_json()
    assert ins["wasted"] == 1

    # (2) Undo restores the toss: unconsume keyed on consumptionId ALONE (no
    # amount) — exactly what the undo toast sends.
    u = auth_client.post(f"/api/v1/stock/{lot['id']}/unconsume",
                         json={"consumptionId": body["consumptionId"]})
    assert u.status_code == 200
    restored = u.get_json()
    assert restored["id"] == lot["id"]
    assert restored["quantity"] == 4          # original amount back
    assert restored["finished"] is False      # active again
    # The undo is complete, not half-done: the loss signal is gone too.
    ins2 = auth_client.get(
        f"/api/v1/products/{lot['product']['id']}/insights").get_json()
    assert ins2["wasted"] == 0


def test_whole_lot_consume_on_presence_lot_is_a_safe_noop(auth_client):
    # The one-tap must stay tappable for presence/unknown lots (the UI cannot
    # grey them out — `quantity` ships null for them). Whole-lot consume on
    # such a lot is ACCEPTED and does nothing harmful: 200, no consumption,
    # no undo handle — never a 5xx the toast would have to recover from.
    lot = _add(auth_client, "Honey", quantity=None)
    assert lot["quantity"] is None and lot["quantityKind"] == "presence"
    r = auth_client.post(f"/api/v1/stock/{lot['id']}/consume",
                         json={"outcome": "discarded"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["consumptionId"] is None and body["eventId"] is None
    assert body["consumedAmount"] == 0
    assert auth_client.get(f"/api/v1/stock/{lot['id']}").get_json()["quantity"] is None


# --- (3) dashboard expiring rows carry every field the one-tap needs ---------
def test_dashboard_expiring_rows_carry_the_toss_fields(auth_client):
    soon = _add(auth_client, "Milk", quantity=2, unit="L", expiryDate=_iso(3))
    gone = _add(auth_client, "Cream", quantity=1, unit="pack", expiryDate=_iso(-2))
    r = auth_client.get("/api/v1/dashboard")
    assert r.status_code == 200
    body = r.get_json()
    rows = body["expiring"]
    by_name = {row["product"]["name"]: row for row in rows}
    assert set(by_name) == {"Milk", "Cream"}   # only expiring/expired lots
    assert body["totals"]["expiring"] == 1 and body["totals"]["expired"] == 1

    milk, cream = by_name["Milk"], by_name["Cream"]
    for row in (milk, cream):
        # Fields the one-tap row renders and canToss guards on.
        assert row["id"]
        assert row["quantity"] is not None
        assert row["quantityKind"] == "exact"
        assert row["finished"] is False        # active — tossable
        assert row["product"]["name"]
    assert milk["expiryStatus"] == "expiring" and milk["daysToExpiry"] == 3
    assert cream["expiryStatus"] == "expired" and cream["daysToExpiry"] == -2
    # Most-urgent first: an already-expired row leads the needs-attention list.
    assert rows[0]["id"] == gone["id"]
    assert rows[1]["id"] == soon["id"]