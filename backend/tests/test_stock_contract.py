"""The stock row as a CONTRACT with myMeal: what it may add, and what it may not touch.

myMeal reads `GET /api/v1/stock` to answer "what can I cook with what I have".
Until now it could only match a recipe ingredient to a lot by NAME and count
PRESENCE, because the row carried neither the product's food identity nor an
amount it could do arithmetic on without learning Edibl's unit vocabulary.

Two fields are added, both additive:

    product.foodIdentity   {foodKey, datasetVersion} | null
    baseQuantity           {value, unit: "g" | "ml" | "count"} | null

The apps are released independently, so both directions of a version mismatch
are real deployments rather than hypotheticals:

  * an OLD myMeal against this Edibl must read exactly what it read before —
    pinned below by running the old client's normaliser, verbatim, over the new
    response;
  * a NEW myMeal against an old Edibl is myMeal's half (its tests feed it rows
    without these fields).
"""
import json

import pytest

from app.extensions import db
from app.models import Product
from app.services import food_reference as fr

HONEY = "usda:169640"


@pytest.fixture(autouse=True)
def _fresh_dataset():
    fr.reset_cache()
    yield
    fr.reset_cache()


def _rows(client):
    return client.get("/api/v1/stock").get_json()["items"]


def _row(client, name):
    return next(r for r in _rows(client) if r["product"]["name"] == name)


# --------------------------------------------------------------------------- #
# product.foodIdentity
# --------------------------------------------------------------------------- #
def test_a_lot_of_a_product_with_no_identity_says_so_with_null(
        auth_client, add_stock):
    """null, not "" and not a missing key: 'no identity' is the default and the
    safe state, and a consumer must be able to tell it from 'old Edibl'."""
    add_stock("Honey", 500, unit="g")

    product = _row(auth_client, "Honey")["product"]

    assert "foodIdentity" in product
    assert product["foodIdentity"] is None


def test_a_lot_carries_its_products_persisted_identity(auth_client, add_stock):
    pid = add_stock("Tesco Finest Clear Honey", 500, unit="g")["product"]["id"]
    assert auth_client.put(f"/api/v1/products/{pid}/food-identity",
                           json={"foodKey": HONEY}).status_code == 200

    identity = _row(auth_client, "Tesco Finest Clear Honey")["product"]["foodIdentity"]

    assert identity == {"foodKey": HONEY,
                        "datasetVersion": fr.dataset_version("usda")}
    # The same shape the product resource has always served, so a consumer
    # holding both never reconciles two spellings of one fact.
    assert identity == auth_client.get(
        f"/api/v1/products/{pid}").get_json()["foodIdentity"]


def test_every_lot_of_a_product_carries_the_same_identity(auth_client, add_stock):
    """Several lots of one food are ONE supply. The consumer sums them, and it
    can only do that if each lot says what it is."""
    pid = add_stock("Honey", 500, unit="g")["product"]["id"]
    add_stock("Honey", 1, unit="kg")
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})

    lots = [r for r in _rows(auth_client) if r["product"]["name"] == "Honey"]

    assert len(lots) == 2
    assert {r["product"]["foodIdentity"]["foodKey"] for r in lots} == {HONEY}
    assert sum(r["baseQuantity"]["value"] for r in lots) == 1500
    assert {r["baseQuantity"]["unit"] for r in lots} == {"g"}


def test_a_stale_identity_is_served_as_stored_not_dropped_or_refreshed(
        auth_client, add_stock, app):
    """The row reports what is STORED, including the snapshot it was chosen in.
    Whether that snapshot is the consumer's is the consumer's question — it has
    its own copy of the dataset — and dropping or 'fixing' the version here
    would hide exactly the mismatch the column exists to expose."""
    pid = add_stock("Honey", 500, unit="g")["product"]["id"]
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})
    with app.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "SR Legacy 1999-01"
        db.session.commit()

    assert _row(auth_client, "Honey")["product"]["foodIdentity"] == {
        "foodKey": HONEY, "datasetVersion": "SR Legacy 1999-01"}


def test_listing_stock_never_opens_the_reference_dataset(
        auth_client, add_stock, monkeypatch):
    """`/stock` is the hot list and `/dashboard` is machine-polled. The identity
    is two stored strings; serialising it must not expand a 10 MB snapshot."""
    pid = add_stock("Honey", 500, unit="g")["product"]["id"]
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})
    fr.reset_cache()
    monkeypatch.setattr(fr, "_dataset",
                        lambda: pytest.fail("the dataset was opened to list stock"))

    assert _row(auth_client, "Honey")["product"]["foodIdentity"]["foodKey"] == HONEY
    assert auth_client.get("/api/v1/dashboard").status_code == 200


def test_another_households_stock_and_identities_are_not_served(
        auth_client, second_client, add_stock):
    pid = add_stock("Honey", 500, unit="g")["product"]["id"]
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})

    assert _rows(second_client) == []


# --------------------------------------------------------------------------- #
# baseQuantity
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("quantity, unit, expected", [
    (2, "kg", {"value": 2000.0, "unit": "g"}),
    (500, "g", {"value": 500.0, "unit": "g"}),
    (1, "lb", {"value": 453.59237, "unit": "g"}),
    (1, "l", {"value": 1000.0, "unit": "ml"}),
    (2, "cup", {"value": 473.176473, "unit": "ml"}),
    (6, "count", {"value": 6.0, "unit": "count"}),
    (3, "pcs", {"value": 3.0, "unit": "count"}),
    (1, "dozen", {"value": 12.0, "unit": "count"}),
])
def test_a_measured_lot_reports_its_amount_in_the_base_unit(
        auth_client, add_stock, quantity, unit, expected):
    add_stock("Thing", quantity, unit=unit)

    row = _row(auth_client, "Thing")

    assert row["baseQuantity"]["unit"] == expected["unit"]
    assert row["baseQuantity"]["value"] == pytest.approx(expected["value"])
    # Additive: the raw amount is what it was. (The raw UNIT is whatever intake
    # stored — "pcs" is normalised to "count" on the way in, long before this.)
    assert row["quantity"] == quantity


@pytest.mark.parametrize("unit", ["can", "pack", "bottle", "serving", "half",
                                  "gizmo"])
def test_a_unit_with_no_base_reports_null_never_a_number(
        auth_client, add_stock, unit):
    """A can has no standard size, 'half' is not an amount, and an unregistered
    unit is its own dimension. Publishing `2` for "2 can" would invite a
    consumer to compare it with 2 of something else."""
    add_stock("Thing", 2, unit=unit)

    row = _row(auth_client, "Thing")

    assert row["baseQuantity"] is None
    assert (row["quantity"], row["unit"]) == (2, unit)


@pytest.mark.parametrize("kind", ["presence", "unknown"])
def test_an_unmeasured_lot_reports_null_never_zero(auth_client, kind):
    """'Some flour' is not 0 g and not 1 g. `quantity` is already null for these;
    the base amount must be null for the same reason, or it would be the one
    field that turns an unknown into a number."""
    auth_client.post("/api/v1/stock", json={
        "name": "Flour", "quantity": 5, "unit": "g", "quantityKind": kind})

    row = _row(auth_client, "Flour")

    assert row["quantity"] is None
    assert row["baseQuantity"] is None


def test_a_kind_edibl_does_not_recognise_is_null_in_both_fields(
        app, auth_client, add_stock):
    """`quantity` and `baseQuantity` must agree about whether there is a number.
    `quantity` is null for any kind that is not exact/estimated/approximate;
    the value object behind the base amount reads an unrecognised kind as
    exact, so without the shared gate this lot served `null` and `500 g`."""
    add_stock("Oats", 500, unit="g")
    with app.app_context():
        from app.models import StockLot
        lot = StockLot.query.one()
        lot.quantity_kind = "roughly"
        db.session.commit()

    row = _row(auth_client, "Oats")

    assert row["quantity"] is None
    assert row["baseQuantity"] is None


def _strict_json(response):
    """Parsed the way a strict client parses: `Infinity` and `NaN` are not
    JSON, and Python's own parser accepts them unless told otherwise."""
    def refuse(token):
        raise ValueError(f"{token} is not JSON")

    return json.loads(response.get_data(as_text=True), parse_constant=refuse)


@pytest.mark.parametrize("quantity, unit", [
    (1e308, "kg"),       # finite as stored, infinite in grams
    (1e308, "l"),
    (1e308, "dozen"),
    (-5, "g"),           # not a supply
    (-1e308, "kg"),
])
def test_a_base_amount_that_is_not_a_usable_number_is_null(
        app, auth_client, add_stock, quantity, unit):
    """One such lot must not cost every reader the whole response: before the
    base amount existed this stock listing was valid JSON, and it still is."""
    add_stock("Oats", 500, unit="g")
    with app.app_context():
        from app.models import StockLot
        lot = StockLot.query.one()
        lot.quantity, lot.unit = quantity, unit
        db.session.commit()

    response = auth_client.get("/api/v1/stock")
    (row,) = _strict_json(response)["items"]

    assert row["baseQuantity"] is None
    assert (row["quantity"], row["unit"]) == (quantity, unit)   # as stored


def test_the_largest_amount_that_still_fits_is_still_reported(
        app, auth_client, add_stock):
    add_stock("Oats", 500, unit="g")
    with app.app_context():
        from app.models import StockLot
        lot = StockLot.query.one()
        lot.quantity, lot.unit = 1e305, "kg"
        db.session.commit()

    (row,) = _strict_json(auth_client.get("/api/v1/stock"))["items"]

    assert row["baseQuantity"] == {"value": 1e308, "unit": "g"}


def test_a_fluid_ounce_lot_has_no_base_amount_today(auth_client, add_stock):
    """A known gap, pinned so it cannot change unnoticed. Intake stores every
    fluid-ounce spelling as "fl oz", and the quantity table registers "floz"
    and "fl_oz" but not that one — so it is an unregistered unit and gets the
    honest answer for one: null, compared unit-for-unit. When the table learns
    the spelling this becomes 29.57 ml per fl oz and this test should say so."""
    add_stock("Vanilla", 4, unit="floz")

    row = _row(auth_client, "Vanilla")

    assert (row["quantity"], row["unit"]) == (4, "fl oz")
    assert row["baseQuantity"] is None


def test_an_estimated_amount_is_still_a_number(auth_client):
    """`quantityKind` already says how sure Edibl is; the base amount does not
    hide an estimate, it normalises it. The kind travels beside it."""
    auth_client.post("/api/v1/stock", json={
        "name": "Rice", "quantity": 2, "unit": "kg", "quantityKind": "estimated"})

    row = _row(auth_client, "Rice")

    assert row["quantityKind"] == "estimated"
    assert row["baseQuantity"] == {"value": 2000.0, "unit": "g"}


def test_the_base_amount_is_not_food_aware(auth_client, add_stock):
    """A litre of honey stays 1000 ml. Turning it into grams needs a food, and
    Edibl answering that for every lot on every list would be both a cost and a
    decision that belongs to whoever is asking about a specific ingredient."""
    pid = add_stock("Honey", 1, unit="l")["product"]["id"]
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})

    assert _row(auth_client, "Honey")["baseQuantity"] == {"value": 1000.0,
                                                         "unit": "ml"}


# --------------------------------------------------------------------------- #
# Additive only: an old myMeal against this Edibl
# --------------------------------------------------------------------------- #
# Every key a stock row carried before this change. A consumer may be reading
# any of them, so none may be renamed or removed; only additions are allowed.
_KEYS_BEFORE = {
    "id", "product", "groupKey", "location", "locationEstimated", "quantity",
    "unit", "storageMethod", "packageState", "quantityKind", "quantityText",
    "provenance", "confidence", "addedBy", "freshness", "state", "purchaseDate",
    "openedDate", "expiryDate", "expiryEstimated", "bestBy", "useBy",
    "expiryBasis", "expiryConfidence", "expiryExplain", "daysToExpiry",
    "expiryStatus", "cost", "price", "unitPrice", "currency", "source",
    "lotCode", "finished", "notes", "attrs", "acquisitionLotId", "acquisition",
    "createdAt",
}
_PRODUCT_KEYS_BEFORE = {"id", "name", "category", "brand", "family", "staple",
                        "nutrition"}


def test_no_existing_field_was_renamed_or_removed(auth_client, add_stock):
    add_stock("Milk", 2, unit="l")

    row = _row(auth_client, "Milk")

    assert _KEYS_BEFORE <= set(row)
    assert _PRODUCT_KEYS_BEFORE <= set(row["product"])
    # ...and the additions are exactly the two this change documents, so a
    # third one cannot ride in unannounced.
    assert set(row) - _KEYS_BEFORE == {"baseQuantity"}
    assert set(row["product"]) - _PRODUCT_KEYS_BEFORE == {"foodIdentity"}


def _old_mymeal_get_stock(payload):
    """myMeal's `EdiblClient.get_stock` normaliser as shipped BEFORE it learned
    about the new fields (myMeal 1.2.70, services/edibl.py), copied verbatim.
    It is the consumer this response must not break."""
    raw = (payload or {}).get("items", [])
    items = []
    for row in raw:
        name = (row.get("name") or (row.get("product") or {}).get("name") or "").strip()
        if not name:
            continue
        items.append({
            "name": name,
            "quantity": row.get("quantity"),
            "unit": row.get("unit"),
            "expiresAt": row.get("expiryDate") or row.get("expiresAt"),
        })
    return items


def test_an_old_mymeal_reads_exactly_what_it_read_before(auth_client, add_stock):
    pid = add_stock("Honey", 500, unit="g", expiryDate="2031-01-02")["product"]["id"]
    add_stock("Eggs", 6, unit="count")
    auth_client.put(f"/api/v1/products/{pid}/food-identity", json={"foodKey": HONEY})

    items = _old_mymeal_get_stock(auth_client.get("/api/v1/stock").get_json())

    assert sorted(items, key=lambda i: i["name"]) == [
        {"name": "Eggs", "quantity": 6, "unit": "count",
         "expiresAt": next(r for r in _rows(auth_client)
                           if r["product"]["name"] == "Eggs")["expiryDate"]},
        {"name": "Honey", "quantity": 500, "unit": "g",
         "expiresAt": _row(auth_client, "Honey")["expiryDate"]},
    ]
    assert _row(auth_client, "Honey")["expiryDate"].startswith("2031-01-02")
