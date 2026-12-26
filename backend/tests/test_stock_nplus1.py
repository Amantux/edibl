"""Stock list + dashboard must eager-load lot relations.

stock_out reads s.product / s.location / s.created_by_user / s.acquisition_lot
per lot — all lazy, so listing N lots fired ~2N+ SELECTs. /dashboard is polled
by the HACS coordinator every 300 s, so this N+1 runs unattended forever (the
SOP §3 incident class).
"""
import datetime as _dt

import pytest
from sqlalchemy import event

from app.extensions import db


def _loc(c, name="Pantry"):
    return c.post("/api/v1/locations", json={"name": name, "kind": "pantry"}).get_json()


def _add(c, name, loc_id):
    return c.post("/api/v1/stock",
                  json={"name": name, "quantity": 1, "unit": "kg",
                        "locationId": loc_id}).get_json()


def _count_queries(app, fn):
    n = {"q": 0}

    def rec(conn, cursor, statement, params, context, executemany):
        low = statement.lower()
        if low.startswith("select"):
            import re
            for t in re.findall(r"from (\w+)", low):
                if t in ("products", "acquisition_lots", "locations", "users"):
                    n["q"] += 1

    with app.app_context():
        engine = db.engine
    # Drop the scoped session so the measured request builds a COLD identity
    # map — otherwise the seeding session caches every product and the N+1 is
    # invisible (a real request from a browser/coordinator is always cold).
    with app.app_context():
        db.session.remove()
    event.listen(engine, "before_cursor_execute", rec)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", rec)
    return n["q"]


def _seed(c, k):
    loc = _loc(c)
    for i in range(k):
        _add(c, f"Item{i:02d}", loc["id"])


def test_stock_list_does_not_lazy_load_each_lot(auth_client, app):
    _seed(auth_client, 12)
    q = _count_queries(app, lambda: auth_client.get("/api/v1/stock").get_json())
    # eager-loaded: a small constant (one query per relation), not ~2N.
    # The flat-count test below is what tells a new relation (+1) from an N+1.
    assert q <= 9, f"{q} relation SELECTs listing 12 lots (N+1)"


def test_dashboard_does_not_lazy_load_each_lot(auth_client, app):
    _seed(auth_client, 12)
    q = _count_queries(app, lambda: auth_client.get("/api/v1/dashboard").get_json())
    assert q <= 11, f"{q} relation SELECTs on the machine-polled dashboard (N+1)"


# --- machine-polled readers must not grow with the number of lots -----------
# The tests above only count a few tables and seed lots with no expiry, so
# /dashboard's expiring path and /ha/sensors / /plan slipped through. These count
# EVERY SELECT at two sizes and assert the count is flat.
def _count_all_selects(app, fn):
    n = {"q": 0}

    def rec(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().lower().startswith("select"):
            n["q"] += 1

    with app.app_context():
        engine = db.engine
        db.session.remove()
    event.listen(engine, "before_cursor_execute", rec)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", rec)
    return n["q"]


def _seed_rich(c, app, k, start=0):
    """k more lots, each its own product, with an expiry (some expired / expiring),
    a purchase cost (so acquisition_lot is traversed) and a staple policy."""
    loc = _loc(c, f"Pantry{start}")
    for i in range(start, start + k):
        days = (-2, 2, 30)[i % 3]
        exp = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=days)).isoformat()
        c.post("/api/v1/stock",
               json={"name": f"Item{i:03d}", "quantity": 1, "unit": "kg",
                     "locationId": loc["id"], "expiryDate": exp, "price": 2.5})
    with app.app_context():
        from app.models import Product
        for p in db.session.query(Product).all():
            p.staple = True
        db.session.commit()


_READERS = {
    "stock": lambda c: c.get("/api/v1/stock"),
    "ha_sensors": lambda c: c.get("/api/v1/ha/sensors"),
    "dashboard": lambda c: c.get("/api/v1/dashboard"),
    "plan": lambda c: c.get("/api/v1/plan"),
    "plan_check": lambda c: c.post("/api/v1/plan/check",
                                   json={"ingredients": [{"name": "Item", "quantity": 1,
                                                          "unit": "kg"}]}),
}


@pytest.mark.parametrize("name", sorted(_READERS))
def test_polled_reader_query_count_is_flat_in_lots(auth_client, app, name):
    fn = _READERS[name]
    _seed_rich(auth_client, app, 5)
    assert fn(auth_client).status_code == 200
    small = _count_all_selects(app, lambda: fn(auth_client))
    _seed_rich(auth_client, app, 20, start=5)
    large = _count_all_selects(app, lambda: fn(auth_client))
    assert large == small, f"{name}: {small} SELECTs at 5 lots -> {large} at 25 (N+1)"
