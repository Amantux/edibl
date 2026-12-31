"""POST /shopping/move-to-stock — one-tap purchased list item -> tracked stock.

Each moved item becomes a real StockLot through the receipt-intake path: the
pinned product cascade (own product_id -> unambiguous name match -> find-or-
create by exact name), a deterministic per-item idempotency key, shopping-
attributed ledger events, auto placement, and expiry inference. Re-moving an
item replays the original add instead of duplicating the lot; deleting the lot
(an undo) and re-moving rebuilds it under a stable suffixed key.

The undo half (POST /shopping/move-to-stock/undo) deletes the created lots
directly and restores item statuses as safe no-ops — the inventory engine's
add-reversal policy stays untouched.
"""
from datetime import datetime

from app import db
from app.models import Location, Product, StockLot


def _seed_product(app, gid, **kw):
    """Create a product directly — no HTTP path sets shelf_life_days."""
    with app.app_context():
        p = Product(group_id=gid, **kw)
        db.session.add(p)
        db.session.commit()
        return p.id


def _seed_location(app, gid, name, kind):
    """Seed a location the way the placement tests do (no auto-seed on demand)."""
    with app.app_context():
        loc = Location(group_id=gid, name=name, kind=kind)
        db.session.add(loc)
        db.session.commit()
        return loc.id


def _add_item(client, name, **kw):
    r = client.post("/api/v1/shopping", json={"name": name, **kw})
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()


def _mark_purchased(client, item_id):
    r = client.put(f"/api/v1/shopping/{item_id}", json={"status": "purchased"})
    assert r.status_code == 200, r.get_data(as_text=True)


def _move(client, **body):
    return client.post("/api/v1/shopping/move-to-stock", json=body)


def _stock(client):
    return client.get("/api/v1/stock").get_json()


def _items(client):
    """The full shopping list as {id: item} (GET /shopping returns a bare list)."""
    return {i["id"]: i for i in client.get("/api/v1/shopping?status=all").get_json()}


# --------------------------------------------------------------------------- #
# Body validation
# --------------------------------------------------------------------------- #
def test_move_body_validation(auth_client):
    assert _move(auth_client).status_code == 400              # neither key
    assert _move(auth_client, item_ids=[], all_purchased=True).status_code == 400
    assert _move(auth_client, all_purchased=False).status_code == 400
    assert _move(auth_client, item_ids="nope").status_code == 400
    assert _move(auth_client, item_ids=[123]).status_code == 400  # ids are strings


def test_move_empty_selection_is_noop(auth_client):
    assert _move(auth_client, item_ids=[]).get_json() == {"moves": [], "count": 0}
    assert _move(auth_client, all_purchased=True).get_json() == {"moves": [], "count": 0}
    assert _stock(auth_client)["total"] == 0


# --------------------------------------------------------------------------- #
# The product cascade
# --------------------------------------------------------------------------- #
def test_move_uses_existing_product(auth_client, app, gid):
    """(a) An item that already carries a product_id moves as that product —
    the lot points at it and no new product is created."""
    pid = _seed_product(app, gid, name="Oat milk", default_unit="l", category="dairy")
    item = _add_item(auth_client, "Oat milk", quantity=2, unit="l", productId=pid)

    body = _move(auth_client, item_ids=[item["id"]]).get_json()
    assert body["count"] == 1
    move = body["moves"][0]
    assert move["itemId"] == item["id"]
    assert move["previousStatus"] == "needed"
    assert move["productName"] == "Oat milk"

    assert _stock(auth_client)["total"] == 1
    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()
    assert lot["product"]["id"] == pid
    assert lot["quantity"] == 2
    assert lot["unit"] == "l"

    products = auth_client.get("/api/v1/products").get_json()
    assert [p["id"] for p in products] == [pid]        # nothing new created
    after = _items(auth_client)
    assert after[item["id"]]["status"] == "purchased"
    assert after[item["id"]]["productId"] == pid


def test_move_fuzzy_match_is_unambiguous(auth_client, app, gid):
    """(b) A name that matches exactly one product moves as that product, even
    when the spelling differs (the resolver's unambiguous-hit contract)."""
    pid = _seed_product(app, gid, name="Whole milk", default_unit="l", category="dairy")
    item = _add_item(auth_client, "milk", quantity=1, unit="l")

    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert move["productName"] == "Whole milk"
    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()
    assert lot["product"]["id"] == pid
    assert _items(auth_client)[item["id"]]["productId"] == pid


def test_move_never_guesses_on_ambiguity(auth_client, app, gid):
    """The cascade's safety property: an ambiguous name resolves to NO product —
    step 3 then finds-or-creates by the item's exact name instead."""
    _seed_product(app, gid, name="Whole milk", default_unit="l", category="dairy")
    _seed_product(app, gid, name="Oat milk", default_unit="l", category="dairy")
    item = _add_item(auth_client, "milk", quantity=1, unit="l")

    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert move["productName"] == "milk"               # exact name, not a guess

    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()
    assert lot["product"]["name"] == "milk"
    products = auth_client.get("/api/v1/products").get_json()
    assert {p["name"] for p in products} == {"Whole milk", "Oat milk", "milk"}
    assert _items(auth_client)[item["id"]]["productId"] == lot["product"]["id"]


def test_move_without_match_creates_product(auth_client):
    """(c) No product matches at all -> one is created from the item name, the
    lot's product is the new one, and item.productId is written back."""
    item = _add_item(auth_client, "Zucchini", quantity=3, unit="count")

    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert move["productName"] == "Zucchini"

    products = auth_client.get("/api/v1/products").get_json()
    assert len(products) == 1
    new_pid = products[0]["id"]
    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()
    assert lot["product"]["id"] == new_pid
    after = _items(auth_client)
    assert after[item["id"]]["productId"] == new_pid
    assert after[item["id"]]["status"] == "purchased"


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #
def test_move_all_purchased(auth_client):
    """(d) all_purchased moves every purchased item, one lot each — and nothing
    else."""
    a = _add_item(auth_client, "Butter")
    b = _add_item(auth_client, "Eggs")
    needed = _add_item(auth_client, "Flour")
    _mark_purchased(auth_client, a["id"])
    _mark_purchased(auth_client, b["id"])

    body = _move(auth_client, all_purchased=True).get_json()
    assert body["count"] == 2
    assert {m["itemId"] for m in body["moves"]} == {a["id"], b["id"]}
    assert all(m["previousStatus"] == "purchased" for m in body["moves"])

    lots = _stock(auth_client)
    assert lots["total"] == 2
    assert {lot["product"]["name"] for lot in lots["items"]} == {"Butter", "Eggs"}

    after = _items(auth_client)
    assert after[needed["id"]]["status"] == "needed"   # untouched


def test_move_item_ids_subset(auth_client):
    """(e) item_ids moves exactly the subset named — other items stay list-only."""
    a = _add_item(auth_client, "Butter")
    b = _add_item(auth_client, "Eggs")
    c = _add_item(auth_client, "Flour")
    _mark_purchased(auth_client, a["id"])
    _mark_purchased(auth_client, c["id"])

    body = _move(auth_client, item_ids=[a["id"], c["id"]]).get_json()
    assert body["count"] == 2
    assert {m["itemId"] for m in body["moves"]} == {a["id"], c["id"]}

    lots = _stock(auth_client)
    assert lots["total"] == 2
    assert {lot["product"]["name"] for lot in lots["items"]} == {"Butter", "Flour"}

    after = _items(auth_client)
    assert after[b["id"]]["status"] == "needed"        # never touched


# --------------------------------------------------------------------------- #
# Idempotency + the stale-replay (undo) fallback
# --------------------------------------------------------------------------- #
def test_move_replays_instead_of_duplicating(auth_client):
    """(f) Re-moving the same item replays the original add: same lot, still one
    lot, previousStatus now reflects the already-purchased row."""
    item = _add_item(auth_client, "Butter")
    first = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    second = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert second["lotId"] == first["lotId"]
    assert second["previousStatus"] == "purchased"
    assert _stock(auth_client)["total"] == 1


def test_move_after_lot_deleted_rebuilds(auth_client):
    """(g) Undo removes the lot row but the ledger remembers the key: re-moving
    rebuilds the lot under a stable suffixed key, and a double-tap of the redo
    replays the rebuilt lot instead of adding another."""
    item = _add_item(auth_client, "Butter")
    first = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert auth_client.delete(f"/api/v1/stock/{first['lotId']}").status_code == 204

    second = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert second["lotId"] != first["lotId"]
    assert _stock(auth_client)["total"] == 1

    third = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert third["lotId"] == second["lotId"]
    assert _stock(auth_client)["total"] == 1


# --------------------------------------------------------------------------- #
# Attribution
# --------------------------------------------------------------------------- #
def test_move_attributes_events_to_shopping(auth_client):
    """(h) The move is recorded through the command layer with shopping
    attribution: lot source, acquisition-batch source, and the ledger event."""
    item = _add_item(auth_client, "Butter")
    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]

    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()
    assert lot["source"] == "shopping"
    assert lot["acquisition"]["source"] == "shopping"

    events = auth_client.get(
        f"/api/v1/inventory/events?positionId={move['lotId']}").get_json()["events"]
    add_events = [e for e in events if e["type"] == "add"]
    assert len(add_events) == 1
    assert add_events[0]["sourceApp"] == "shopping"


# --------------------------------------------------------------------------- #
# Group isolation
# --------------------------------------------------------------------------- #
def test_move_foreign_item_404s_and_moves_nothing(auth_client, second_client):
    """(i) A foreign item id 404s the whole batch — and because validation runs
    before any mutation, the valid own item is NOT half-moved."""
    own = _add_item(auth_client, "Butter")
    foreign = second_client.post("/api/v1/shopping",
                                 json={"name": "Secret item"}).get_json()

    r = _move(auth_client, item_ids=[own["id"], foreign["id"]])
    assert r.status_code == 404

    assert _stock(auth_client)["total"] == 0
    assert _items(auth_client)[own["id"]]["status"] == "needed"


# --------------------------------------------------------------------------- #
# Placement + expiry (the intake path's freebies)
# --------------------------------------------------------------------------- #
def test_move_auto_places_and_infers_expiry(auth_client, app, gid):
    """(j) The lot is auto-placed into a matching seeded location (trusted, not
    estimated) and a product with a shelf life gets an inferred expiry."""
    loc_id = _seed_location(app, gid, "Fridge", "fridge")
    pid = _seed_product(app, gid, name="Milk", default_unit="l", category="dairy",
                        shelf_life_days=7)
    item = _add_item(auth_client, "Milk", quantity=2, unit="l", productId=pid)

    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    lot = auth_client.get(f"/api/v1/stock/{move['lotId']}").get_json()

    # refrigerated is the intake default -> the seeded fridge area, placed with
    # high confidence (locationEstimated stays False).
    assert lot["location"]["id"] == loc_id
    assert lot["locationEstimated"] is False
    # Shelf life -> expiry inferred exactly shelf_life_days past purchase.
    assert lot["expiryEstimated"] is True
    assert lot["expiryBasis"] == "estimated"
    expiry = datetime.fromisoformat(lot["expiryDate"])
    purchase = datetime.fromisoformat(lot["purchaseDate"])
    assert (expiry - purchase).days == 7


# --------------------------------------------------------------------------- #
# Undo — POST /shopping/move-to-stock/undo
# --------------------------------------------------------------------------- #
def _undo(client, moves):
    return client.post("/api/v1/shopping/move-to-stock/undo", json={"moves": moves})


def _event_total(client):
    return client.get("/api/v1/inventory/events").get_json()["total"]


def test_undo_body_validation(auth_client):
    assert auth_client.post("/api/v1/shopping/move-to-stock/undo",
                            json={}).status_code == 400     # moves missing
    assert auth_client.post("/api/v1/shopping/move-to-stock/undo"
                            ).status_code == 400            # no body at all
    assert _undo(auth_client, "nope").status_code == 400    # not a list
    # Non-dict entries are skipped, not an error.
    r = _undo(auth_client, ["nope", None, 42])
    assert r.status_code == 200
    assert r.get_json() == {"undone": 0}


def test_undo_removes_lot_and_restores_status(auth_client, app):
    """(k) Move -> undo: the created lot is deleted (gone from the stock list
    too) and the item goes back to its previous status. The ledger keeps the
    original add — undo writes no event of its own."""
    item = _add_item(auth_client, "Butter")
    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert _stock(auth_client)["total"] == 1
    events_before = _event_total(auth_client)

    r = _undo(auth_client, [move])      # the full entry — extra fields ignored
    assert r.status_code == 200
    assert r.get_json() == {"undone": 1}

    with app.app_context():
        assert db.session.get(StockLot, move["lotId"]) is None
    assert auth_client.get(f"/api/v1/stock/{move['lotId']}").status_code == 404
    assert _stock(auth_client)["total"] == 0
    assert _items(auth_client)[item["id"]]["status"] == "needed"
    assert _event_total(auth_client) == events_before   # append-only: no new event


def test_undo_repeated_is_a_safe_noop(auth_client):
    """(l) The same undo twice: the second call is 200 and changes nothing —
    the lot is already gone and the status already restored."""
    item = _add_item(auth_client, "Butter")
    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]

    assert _undo(auth_client, [move]).status_code == 200
    status = _items(auth_client)[item["id"]]["status"]

    r2 = _undo(auth_client, [move])
    assert r2.status_code == 200
    assert _items(auth_client)[item["id"]]["status"] == status
    assert _stock(auth_client)["total"] == 0


def test_undo_after_lot_deleted_separately(auth_client):
    """(m) Partial undo: the lot was already deleted via DELETE /stock/<id> —
    undo still restores the item's status and stays 200."""
    item = _add_item(auth_client, "Butter")
    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert auth_client.delete(f"/api/v1/stock/{move['lotId']}").status_code == 204

    r = _undo(auth_client, [move])
    assert r.status_code == 200
    assert _items(auth_client)[item["id"]]["status"] == "needed"


def test_undo_cross_group_entries_are_skipped(auth_client, second_client):
    """(n) Entries naming another group's item or lot are skipped whole: the
    foreign item keeps its status, the foreign lot survives, and the own entry
    still applies."""
    own_a = _add_item(auth_client, "Butter")
    own_a_move = _move(auth_client, item_ids=[own_a["id"]]).get_json()["moves"][0]
    own_b = _add_item(auth_client, "Eggs")
    _move(auth_client, item_ids=[own_b["id"]])
    foreign = second_client.post("/api/v1/shopping",
                                 json={"name": "Secret"}).get_json()
    f_move = second_client.post("/api/v1/shopping/move-to-stock",
                                json={"item_ids": [foreign["id"]]}
                                ).get_json()["moves"][0]

    r = _undo(auth_client, [
        own_a_move,                                        # applied
        {"itemId": own_b["id"], "lotId": f_move["lotId"],
         "previousStatus": "needed"},                      # foreign lot -> skip
        {"itemId": foreign["id"], "lotId": f_move["lotId"],
         "previousStatus": "needed"},                      # foreign item -> skip
    ])
    assert r.status_code == 200
    assert r.get_json() == {"undone": 1}

    # Own group: the applied entry took effect; the skipped entry changed
    # nothing — own_b is still purchased, its lot still in stock.
    assert _stock(auth_client)["total"] == 1
    assert _items(auth_client)[own_a["id"]]["status"] == "needed"
    assert _items(auth_client)[own_b["id"]]["status"] == "purchased"

    # Foreign group: untouched.
    f_items = {i["id"]: i for i in
               second_client.get("/api/v1/shopping?status=all").get_json()}
    assert f_items[foreign["id"]]["status"] == "purchased"
    assert second_client.get("/api/v1/stock").get_json()["total"] == 1


def test_undo_invalid_previous_status_skips_entry(auth_client):
    """(o) previousStatus outside the whitelist — or missing — skips the entry:
    no arbitrary status is ever written, and the lot is kept."""
    item = _add_item(auth_client, "Butter")
    move = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]

    r = _undo(auth_client, [
        {"itemId": item["id"], "lotId": move["lotId"],
         "previousStatus": "bogus"},
        {"itemId": item["id"], "lotId": move["lotId"]},     # no previousStatus
    ])
    assert r.status_code == 200
    assert r.get_json() == {"undone": 0}
    assert _items(auth_client)[item["id"]]["status"] == "purchased"
    assert _stock(auth_client)["total"] == 1


def test_undo_then_remove_rebuilds_the_lot(auth_client, app):
    """(p) Full cycle: move -> undo -> move again builds a new lot (the
    stale-replay fallback walks the deleted lot's chain) and the item is
    purchased again."""
    item = _add_item(auth_client, "Butter")
    first = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert _undo(auth_client, [first]).status_code == 200
    assert _stock(auth_client)["total"] == 0

    second = _move(auth_client, item_ids=[item["id"]]).get_json()["moves"][0]
    assert second["lotId"] != first["lotId"]
    assert _stock(auth_client)["total"] == 1
    assert _items(auth_client)[item["id"]]["status"] == "purchased"
    with app.app_context():
        assert db.session.get(StockLot, second["lotId"]) is not None