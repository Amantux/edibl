"""Whose label it is (#164): a lookup must not write over a label saved meanwhile, and a
number a shop made itself says nothing about what is in the pack."""
import random
import threading

import pytest

from app.extensions import db
from app.models import Product
from app.services import allergens
from app.services import barcode as barcode_lookup
from app.services.food_reference import allergens_from_declarations

API = "/api/v1"
CODE, OTHER, HAM = "5000157024671", "5000157024999", "2001234567893"


def label(*declared, code=CODE):
    return allergens_from_declarations([f"en:{a}" for a in declared], [], source_id=code)


def add(client, name="Beans", code=CODE, **more):
    r = client.post(f"{API}/stock", json={"name": name, "quantity": 1, "barcode": code, **more})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["product"]["id"]


def product(client, pid):
    return client.get(f"{API}/products/{pid}").get_json()


def contains(out):
    return [v["allergen"] for v in out["allergens"]["verdicts"] if v["state"] == "contains"]


def run_job(app, pid):
    from app.services.jobs import _backfill_from_barcode
    with app.app_context():
        _backfill_from_barcode(db.session.get(Product, pid).group_id)


@pytest.fixture()
def asks_out(app, monkeypatch):
    """Lookups are on, and every one is answered with an item that declares nothing."""
    asked = []

    def off(code, fetch=None):
        asked.append(code)
        return {"name": "Soap", "barcode": code, "source": "openfoodfacts",
                "nutrition": {"per100": {"kcal": 1}}, "allergens": label(code=code)}
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)
    monkeypatch.setattr(barcode_lookup, "_from_off", off)
    return asked


def meanwhile(work):
    """In a thread: a request made in this one would share the job's session."""
    said = []
    thread = threading.Thread(target=lambda: said.append(work()))
    thread.start()
    thread.join()
    return said[0]


# ---- a slow lookup ----

def test_a_label_saved_during_the_lookup_is_kept(auth_client, app, monkeypatch):
    pid = add(auth_client)
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)

    def slow(code):
        assert meanwhile(lambda: add(auth_client, code="", allergens=label("milk"))) == pid
        return {"allergens": label()}
    monkeypatch.setattr(barcode_lookup, "lookup_barcode", slow)
    run_job(app, pid)
    assert contains(product(auth_client, pid)) == ["milk"]     # was: declares no allergens


@pytest.mark.parametrize("then", ["another barcode", "deleted"])
def test_a_product_that_changed_during_the_lookup_gets_nothing(auth_client, app, monkeypatch, then):
    pid = auth_client.post(f"{API}/products", json={"name": "Beans", "barcode": CODE}).get_json()["id"]
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)

    def slow(code):
        url = f"{API}/products/{pid}"
        meanwhile(lambda: auth_client.delete(url) if then == "deleted"
                  else auth_client.put(url, json={"barcode": OTHER}))
        return {"allergens": label("milk"), "nutrition": {"per100": {"kcal": 1}}}
    monkeypatch.setattr(barcode_lookup, "lookup_barcode", slow)
    run_job(app, pid)
    if then == "deleted":
        assert auth_client.get(f"{API}/products/{pid}").status_code == 404
    else:
        out = product(auth_client, pid)
        assert out["allergens"] is None and out["nutrition"] is None


def test_the_product_is_locked_while_a_label_is_added(app):
    from sqlalchemy.dialects import postgresql
    with app.app_context():
        sql = str(db.session.query(Product).with_for_update().statement.compile(
            dialect=postgresql.dialect()))
    assert sql.rstrip().endswith("FOR UPDATE") and " JOIN " not in sql      # refused on one


# ---- numbers a shop makes itself ----

@pytest.mark.parametrize("code, shop", [
    ("2001234567893", True), ("2912345000000", True), ("0212345678901", True),
    ("0412345678901", True), ("212345678901", True), ("412345678901", True),
    ("0000000123457", True), ("20123451", True), ("02345673", False), ("02212345678901", True),
    ("4000000000011", False), ("5000157024671", False), ("012345678905", False),
    ("312345678901", False), ("0712345678901", False), ("30123457", False),
    ("04252614", False), ("", False), ("12345", False), ("2123456789", False), ("ABC", False), (" 2001234567893", True), ("2 001234 567893", True), ("5 000157 024671", False), ("X0012345", False)])
def test_numbers_a_shop_gives_out(code, shop):
    assert barcode_lookup.in_shop(code) is shop


def upc_e(rnd):
    """A random valid U.P.C.-E, and the U.P.C.-A it is short for."""
    d = "".join(rnd.choice("0123456789") for _ in range(6))
    long = "0" + {"0": d[:2] + d[5] + "0000" + d[2:5], "1": d[:2] + d[5] + "0000" + d[2:5],
                  "2": d[:2] + d[5] + "0000" + d[2:5], "3": d[:3] + "00000" + d[3:5],
                  "4": d[:4] + "00000" + d[4]}.get(d[5], d[:5] + "0000" + d[5])
    check = -(3 * sum(map(int, long[::2])) + sum(map(int, long[1::2]))) % 10
    return f"0{d}{check}", f"{long}{check}"


def test_no_short_american_number_counts_as_a_shops():
    rnd = random.Random(160)
    codes = [upc_e(rnd) for _ in range(2000)]
    assert not barcode_lookup.in_shop("01234565")
    assert [short for short, _ in codes if barcode_lookup.in_shop(short)] == []
    # Nor does the long form, but for the few that GS1 keeps for use inside a company.
    assert all(long.startswith("000000") for _, long in codes if barcode_lookup.in_shop(long))


@pytest.mark.parametrize("number", [HAM, f" {HAM}", "2 001234 567893"])
def test_a_shops_own_number_is_never_looked_up(auth_client, app, asks_out, number):
    from app.services import food_lookup
    seen = auth_client.get(f"{API}/products/barcode/{number}").get_json()
    assert seen["found"] is False and "suggestion" not in seen
    pid = add(auth_client, "Ham", HAM)
    with app.app_context():                                    # however it was stored
        db.session.get(Product, pid).barcode = number
        db.session.commit()
    run_job(app, pid)
    with app.app_context():
        fields = {"name": "Ham", "brand": "Shop", "barcode": number}
        status, _ = food_lookup._packet(food_lookup._Proposal("Ham"), fields, None)
        # Nor sent to a paid search. Open Food Facts was not asked, so it did not say no.
        assert food_lookup._public(fields) == {"name": "Ham", "brand": "Shop", "barcode": ""}
        assert food_lookup._public({**fields, "barcode": CODE})["barcode"] == CODE
    assert status["reason"] == "shop_barcode" and "Open Food Facts" not in status["message"]
    assert asks_out == []
    out = product(auth_client, pid)
    assert out["allergens"] is None and out["nutrition"] is None
    # An ordinary number is still asked about.
    assert auth_client.get(f"{API}/products/barcode/{CODE}").get_json()["suggestion"]
    beans = add(auth_client)
    run_job(app, beans)
    assert product(auth_client, beans)["allergens"]["declaresNothing"] and asks_out == [CODE] * 2


@pytest.mark.parametrize("now", [HAM, OTHER])
def test_another_shops_label_from_before_is_not_shown(auth_client, app, now):
    """Neither under the shop's number nor after the product got an ordinary one."""
    pid = add(auth_client, "Ham", HAM)
    with app.app_context():
        p = db.session.get(Product, pid)
        assert allergens.apply_to_product(p, label(code=HAM))
        p.barcode = now
        db.session.commit()
    assert product(auth_client, pid)["allergens"] is None      # not "declares no allergens"
    # And it does not stand in the way of the real one.
    add(auth_client, "Ham", "", allergens=label("milk", code=OTHER))
    assert contains(product(auth_client, pid)) == ["milk"]
