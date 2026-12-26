"""Weight per item: one clove (of a food), one tin (of a product)."""
from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import FoodItemWeight, Product
from app.services import food_reference, item_weights
from app.services.inventory.selection import factor

API = "/api/v1"
GARLIC, EGG, CHICKPEAS = "usda:169230", "usda:171287", "usda:173800"


def one(item, weight, unit="g", **more):
    return {"item": item, "weight": weight, "weightUnit": unit, **more}


@pytest.fixture
def stocked(auth_client, add_stock):
    """Put a product in stock, matched to a food. Returns its id."""
    def _stocked(name, quantity, unit, food=None):
        pid = add_stock(name, quantity, unit=unit)["product"]["id"]
        if food:
            r = auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": food})
            assert r.status_code == 200, r.get_json()
        return pid
    return _stocked


def weigh(client, food, *items, status=200):
    r = client.put(f"{API}/foods/{food}/item-weights", json={"items": list(items)})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def items(client, pid):
    food = client.get(f"{API}/products/{pid}/food-identity").get_json()["food"]
    return {i["item"]: i["weight"] for i in food["items"]}


def use(client, pid, quantity, unit):
    return client.post(f"{API}/stock/consume", json={
        "productId": pid, "quantity": quantity, "unit": unit}).get_json()


def left(client, pid):
    return next((r["quantity"] for r in client.get(f"{API}/stock").get_json()["items"]
                 if r["product"]["id"] == pid), 0)


# ---- cooking ----

@pytest.mark.parametrize("unit", ["clove", "cloves", "Cloves", " CLOVE "])
def test_cloves_are_taken_from_grams(auth_client, stocked, unit):
    pid = stocked("Garlic", 100, "g", GARLIC)
    assert use(auth_client, pid, 2, unit)["consumed"] == 0       # nobody said what one weighs
    weigh(auth_client, GARLIC, one("clove", 5))
    said = use(auth_client, pid, 2, unit)
    assert (said["consumed"], said["shortfall"], said["estimated"]) == (10, 0, False)
    assert left(auth_client, pid) == 90


def test_grams_are_taken_from_eggs_however_they_are_counted(auth_client, stocked):
    pid = stocked("Eggs", 12, "count", EGG)
    weigh(auth_client, EGG, one("egg", 50))
    assert use(auth_client, pid, 100, "g")["consumed"] == 2
    assert use(auth_client, pid, 1, "egg")["consumed"] == 1
    assert left(auth_client, pid) == 9
    with auth_client.application.app_context():
        assert factor(db.session.get(Product, pid), "dozen", "g") == (600, False)


def test_a_weight_is_only_for_its_own_item(auth_client, stocked):
    """A slice is not a loaf, and "loaf" is not a plain count either."""
    pid = stocked("Garlic", 3, "bulb", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    for unit in ("g", "clove", "slice", "count"):
        assert use(auth_client, pid, 1, unit)["consumed"] == 0
    assert left(auth_client, pid) == 3
    weigh(auth_client, GARLIC, one("bulb", 50))         # now both are known
    assert use(auth_client, pid, 5, "cloves")["consumed"] == 0.5


def test_a_pack_weight_is_the_products_and_drained_comes_first(auth_client, stocked):
    first = stocked("Chickpeas small", 2, "tin", CHICKPEAS)
    other = stocked("Chickpeas big", 2, "tin", CHICKPEAS)
    url = f"{API}/products/{first}/pack-weight"
    auth_client.put(url, json={"unit": "tin", "net": 400, "weightUnit": "g"})
    assert use(auth_client, first, 200, "g")["consumed"] == 0.5
    auth_client.put(url, json={"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"})
    said = auth_client.get(f"{API}/products/{first}").get_json()["packWeight"]
    assert said == {"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"}
    assert use(auth_client, first, 240, "g")["consumed"] == 1
    assert use(auth_client, other, 200, "g")["consumed"] == 0    # the other tin's size is unknown
    # It comes before what the food says about a tin, and needs no matched food.
    weigh(auth_client, CHICKPEAS, one("tin", 999))
    assert use(auth_client, first, 60, "g")["consumed"] == 0.25
    assert use(auth_client, other, 999, "g")["consumed"] == 1
    bare = stocked("Mystery", 1, "jar")
    auth_client.put(f"{API}/products/{bare}/pack-weight",
                    json={"unit": "jar", "net": 1, "weightUnit": "oz"})
    assert use(auth_client, bare, 1, "oz")["consumed"] == 1


def test_a_cup_reaches_a_tin_by_way_of_grams(auth_client, stocked):
    pid = stocked("Honey jars", 2, "jar", "usda:169640")
    auth_client.put(f"{API}/products/{pid}/pack-weight",
                    json={"unit": "jar", "net": 678, "weightUnit": "g"})
    assert use(auth_client, pid, 1, "cup")["consumed"] == pytest.approx(0.5, abs=0.001)


def test_a_stale_food_does_not_convert_by_item(auth_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    with auth_client.application.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    assert use(auth_client, pid, 2, "clove")["consumed"] == 0


# ---- estimates ----

def test_the_lists_weight_is_offered_and_stays_an_estimate(auth_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    food = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["food"]
    offer = next(o for o in food["listedItems"] if o["item"] == "clove")
    assert offer == {"item": "clove", "weight": 3, "weightUnit": "g", "size": ""}
    assert food["items"] == [] and use(auth_client, pid, 1, "clove")["consumed"] == 0
    said = weigh(auth_client, GARLIC, one("clove", 3, source="listed"))
    assert said["items"][0]["source"] == "listed"
    # Saved again without saying where it is from: still an estimate.
    assert weigh(auth_client, GARLIC, one("clove", 3))["items"][0]["source"] == "listed"
    used = use(auth_client, pid, 2, "cloves")
    assert used["estimated"] is True and used["draws"][0]["estimated"] is True
    plan = auth_client.post(f"{API}/plan/check", json={
        "ingredients": [{"name": "Garlic", "quantity": 2, "unit": "cloves"}]}).get_json()
    assert plan["items"][0]["estimated"] is True
    assert weigh(auth_client, GARLIC, one("clove", 4))["items"][0]["source"] == "person"
    assert use(auth_client, pid, 2, "cloves")["estimated"] is False


def test_only_eggs_are_offered_as_eggs(app):
    with app.app_context():
        assert [o["item"] for o in item_weights.listed(EGG)] == ["egg"]
        onion = item_weights.listed("usda:170000")
        assert onion[0]["item"] == "whole one" and onion[0]["size"] == "medium"
        assert "egg" not in [o["item"] for o in onion]


# ---- the plan ----

def test_the_plan_and_cooking_agree(auth_client, stocked):
    pid = stocked("Eggs", 6, "count", EGG)
    need = {"ingredients": [{"name": "Eggs", "quantity": 100, "unit": "g"}]}

    def check():
        return auth_client.post(f"{API}/plan/check", json=need).get_json()["items"][0]
    assert check()["have"] is False
    weigh(auth_client, EGG, one("egg", 50))
    assert (check()["onHand"], check()["have"]) == (300, True)
    row = auth_client.post(f"{API}/plan/cook", json=need).get_json()["cooked"][0]
    assert row["shortfall"] == 0 and left(auth_client, pid) == 4


def test_two_meals_share_the_counted_stock(auth_client, stocked):
    stocked("Eggs", 6, "count", EGG)
    weigh(auth_client, EGG, one("egg", 50))
    days = [(date.today() + timedelta(days=n)).isoformat() for n in (1, 2)]
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"meal": "x", "items": [
        {"name": "Eggs", "quantity": 200, "unit": "g", "neededBy": days[0]},
        {"name": "Eggs", "quantity": 200, "unit": "g", "neededBy": days[1]}]})
    rows = auth_client.get(f"{API}/plan").get_json()["items"]
    assert [r["onHand"] for r in rows] == [200, 100]


# ---- saving ----

def test_saving_one_item_leaves_the_others(auth_client, stocked):
    pid = stocked("Garlic", 1, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    weigh(auth_client, GARLIC, one("bulb", 50))
    assert items(auth_client, pid) == {"clove": 5, "bulb": 50}
    weigh(auth_client, GARLIC, one("Cloves", 6), one("bulb", ""))
    assert items(auth_client, pid) == {"cloves": 6}
    # Renaming sends the old name away and the new one along: one item, kept.
    weigh(auth_client, GARLIC, one("cloves", None), one("clove", 7))
    assert items(auth_client, pid) == {"clove": 7}


def test_editing_an_own_food_keeps_what_it_does_not_name(auth_client, stocked):
    pid = stocked("Paste", 100, "g")
    cup = {"kind": "volume", "amount": "1", "unit": "cup", "weight": "270", "weightUnit": "g"}
    r = auth_client.post(f"{API}/products/{pid}/food-identity/own", json={
        "name": "Gochujang", "measures": [cup], "items": [one("tube", 90)]})
    assert r.status_code == 201, r.get_json()
    url = f"{API}/own-foods/{r.get_json()['foodKey']}"
    said = auth_client.put(url, json={"name": "Renamed"}).get_json()
    assert said["measures"][0]["weight"] == 270 and said["items"][0]["weight"] == 90
    said = auth_client.put(url, json={"name": "Renamed", "measures": []}).get_json()
    assert said["measures"] == [] and said["items"][0]["item"] == "tube"
    said = auth_client.put(url, json={"name": "Renamed", "measures": [cup],
                                      "items": [one("tube", None)]}).get_json()
    assert said["items"] == [] and len(said["measures"]) == 1


@pytest.mark.parametrize("bad", [
    one("cup", 5), one("Tablespoons", 5), one("grams", 5), one("half", 5), one("", 5),
    one("2 cloves", 5), one("12", 5), one("dozen", 5), one("clove", 0), one("clove", "1e3"),
    one("clove", -1), one("clove", 5, "stone"), one("x" * 41, 5), {"weight": 5}, "clove",
    one(["clove"], 5)])
def test_bad_items_are_refused_and_nothing_is_saved(auth_client, app, bad):
    said = weigh(auth_client, GARLIC, one("bulb", 50), bad, status=400)
    assert said["error"]
    with app.app_context():
        assert db.session.query(FoodItemWeight).count() == 0


def test_the_same_item_twice_is_refused(auth_client):
    assert "twice" in weigh(auth_client, GARLIC, one("clove", 5), one("cloves", 6),
                            status=400)["error"]


def test_there_is_a_limit(auth_client, app, monkeypatch):
    monkeypatch.setattr(item_weights, "PER_FOOD", 1)
    weigh(auth_client, GARLIC, one("clove", 5), one("bulb", 6), status=400)
    with app.app_context():
        assert db.session.query(FoodItemWeight).count() == 0


@pytest.mark.parametrize("bad", [
    {"unit": "tin", "net": 240, "drained": 400, "weightUnit": "g"},
    {"unit": "cup", "net": 240, "weightUnit": "g"}, {"unit": "", "net": 240, "weightUnit": "g"},
    {"unit": "tin", "net": "lots", "weightUnit": "g"}, {"unit": "tin", "net": 1}])
def test_a_bad_pack_weight_is_refused(auth_client, stocked, bad):
    pid = stocked("Tomatoes", 1, "tin")
    r = auth_client.put(f"{API}/products/{pid}/pack-weight", json=bad)
    assert r.status_code == 400 and r.get_json()["error"]
    assert auth_client.get(f"{API}/products/{pid}").get_json()["packWeight"] is None


def test_a_pack_weight_can_be_cleared(auth_client, stocked):
    pid = stocked("Tomatoes", 1, "tin")
    url = f"{API}/products/{pid}/pack-weight"
    auth_client.put(url, json={"unit": "tin", "net": 400, "weightUnit": "g"})
    assert auth_client.put(url, json={}).get_json() == {"packWeight": None}
    assert use(auth_client, pid, 100, "g")["consumed"] == 0


# ---- households, deleting, other apps ----

def test_another_household_sees_and_changes_nothing(auth_client, second_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    weigh(second_client, GARLIC, one("clove", 99))
    assert items(auth_client, pid) == {"clove": 5}
    assert use(auth_client, pid, 1, "clove")["consumed"] == 5
    assert second_client.put(f"{API}/products/{pid}/pack-weight", json={}).status_code == 404
    r = auth_client.post(f"{API}/products/{stocked('A', 1, 'g')}/food-identity/own",
                         json={"name": "Mine"})
    weigh(second_client, r.get_json()["foodKey"], one("clove", 5), status=404)


def test_an_unknown_food_has_no_items(auth_client):
    weigh(auth_client, "usda:0", one("clove", 5), status=404)


def test_items_go_with_their_own_food_but_undo_keeps_an_edited_one(auth_client, app, stocked):
    pid = stocked("Paste", 1, "g")
    r = auth_client.post(f"{API}/products/{pid}/food-identity/own", json={
        "name": "Gochujang", "items": [one("tube", 90)]}).get_json()
    weigh(auth_client, r["foodKey"], one("tub", 500))
    auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=r["undo"])
    assert auth_client.get(f"{API}/own-foods/{r['foodKey']}").status_code == 200
    auth_client.delete(f"{API}/own-foods/{r['foodKey']}?confirm=1")
    with app.app_context():
        assert db.session.query(FoodItemWeight).count() == 0


def test_a_retry_whose_items_differ_is_not_the_same_food(auth_client, stocked):
    pid = stocked("Paste", 1, "g")
    seen = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["state"]
    url = f"{API}/products/{pid}/food-identity/own"
    body = {"name": "Gochujang", "items": [one("tube", 90)], "expected": seen}
    assert auth_client.post(url, json=body).status_code == 201
    assert auth_client.post(url, json=body).get_json()["yours"] == "this"
    assert auth_client.post(url, json={**body, "items": []}).get_json()["yours"] is None


def test_stock_tells_other_apps_what_one_weighs(auth_client, stocked):
    pid = stocked("Garlic", 2, "bulb", GARLIC)

    def said():
        return auth_client.get(f"{API}/stock").get_json()["items"][0]["product"]["unitWeights"]
    assert said() == []
    weigh(auth_client, GARLIC, one("clove", 3, source="listed"), one("whole one", 50))
    auth_client.put(f"{API}/products/{pid}/pack-weight",
                    json={"unit": "bag", "net": 1, "weightUnit": "oz"})
    assert said() == [{"unit": "bag", "grams": pytest.approx(28.35, abs=0.01), "estimated": False},
                      {"unit": "clove", "grams": 3, "estimated": True},
                      {"unit": "count", "grams": 50, "estimated": False}]


def test_an_export_carries_the_weights(auth_client, second_client, app, stocked):
    stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 3, source="listed"), one("bulbs", 99))
    tin = stocked("Tomatoes", 1, "tin")
    auth_client.put(f"{API}/products/{tin}/pack-weight",
                    json={"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"})
    auth_client.post(f"{API}/products/{stocked('Paste', 1, 'g')}/food-identity/own",
                     json={"name": "Gochujang", "items": [one("tube", 90)]})
    file = auth_client.get(f"{API}/export").get_json()
    weigh(second_client, GARLIC, one("bulb", 40))        # already there: an import adds only
    file["itemWeights"] += ["junk", {"foodKey": 5}, {"foodKey": GARLIC, "item": "cup", "weight": 1}]
    second_client.post(f"{API}/import", json=file)
    again = second_client.get(f"{API}/export").get_json()
    assert {(w["item"], w["weight"], w["source"]) for w in again["itemWeights"]} == {
        ("bulb", 40, "person"), ("clove", 3, "listed")}
    assert again["ownFoods"][0]["items"][0]["weight"] == 90
    assert next(p["packWeight"] for p in again["products"] if p["name"] == "Tomatoes") == {
        "unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"}


def test_the_dataset_going_away_does_not_break_the_page(auth_client, stocked, monkeypatch):
    pid = stocked("Garlic", 100, "g", GARLIC)

    def gone(*a):
        raise food_reference.ReferenceUnavailable("x")
    monkeypatch.setattr(food_reference, "identity_for_key", gone)
    r = auth_client.get(f"{API}/products/{pid}/food-identity")
    assert r.status_code == 200 and r.get_json()["available"] is False


# ---- what the MCP server says ----

@pytest.mark.parametrize("guessed, unit, said", [
    (True, "cloves", "Used about 6.0 g of Garlic across 1 lot(s)."),
    (False, "cloves", "Used 6.0 g of Garlic across 1 lot(s)."),
    (False, "", "Used 6.0 of Garlic across 1 lot(s).")])
def test_mcp_says_about_for_an_estimate(monkeypatch, guessed, unit, said):
    import edibl_mcp
    sent = {}
    monkeypatch.setattr(edibl_mcp, "_resolve_lot",
                        lambda name: ({"product": {"id": "p", "name": "Garlic"}}, []))

    def post(path, body):
        sent.update(body)
        return {"consumed": 6.0, "estimated": guessed, "shortfall": 0,
                "draws": [{"lot": {"unit": "g"}, "amount": 6.0}]}
    monkeypatch.setattr(edibl_mcp, "_post", post)
    tool = getattr(edibl_mcp.use_stock, "fn", edibl_mcp.use_stock)
    assert tool("garlic", 2, unit=unit) == said
    assert sent.get("unit") == (unit or None)
