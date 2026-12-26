"""Weight per item: one clove (of a food), one tin (of a product)."""
from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import FoodItemWeight, Product
from app.services import food_reference, item_weights, own_foods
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
    """`consumed` is in the unit asked for; `taken` is what left the lots, in theirs."""
    said = client.post(f"{API}/stock/consume", json={
        "productId": pid, "quantity": quantity, "unit": unit}).get_json()
    return {**said, "taken": sum(d["amount"] for d in said["draws"])}


def left(client, pid):
    return next((r["quantity"] for r in client.get(f"{API}/stock").get_json()["items"]
                 if r["product"]["id"] == pid), 0)


# ---- cooking ----

@pytest.mark.parametrize("unit", ["clove", "cloves", "Cloves", " CLOVE "])
def test_cloves_are_taken_from_grams(auth_client, stocked, unit):
    pid = stocked("Garlic", 100, "g", GARLIC)
    assert use(auth_client, pid, 2, unit)["taken"] == 0       # nobody said what one weighs
    weigh(auth_client, GARLIC, one("clove", 5))
    said = use(auth_client, pid, 2, unit)
    assert (said["taken"], said["shortfall"], said["estimated"]) == (10, 0, False)
    assert left(auth_client, pid) == 90


def test_grams_are_taken_from_eggs_however_they_are_counted(auth_client, stocked):
    pid = stocked("Eggs", 12, "count", EGG)
    weigh(auth_client, EGG, one("egg", 50))
    assert use(auth_client, pid, 100, "g")["taken"] == 2
    assert use(auth_client, pid, 1, "egg")["taken"] == 1
    assert left(auth_client, pid) == 9
    with auth_client.application.app_context():
        assert factor(db.session.get(Product, pid), "dozen", "g") == (600, False)


def test_a_weight_is_only_for_its_own_item(auth_client, stocked):
    """A slice is not a loaf, and "loaf" is not a plain count either."""
    pid = stocked("Garlic", 3, "bulb", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    for unit in ("g", "clove", "slice", "count"):
        assert use(auth_client, pid, 1, unit)["taken"] == 0
    assert left(auth_client, pid) == 3
    weigh(auth_client, GARLIC, one("bulb", 50))         # now both are known
    assert use(auth_client, pid, 5, "cloves")["taken"] == 0.5


def test_a_pack_weight_is_the_products_and_drained_comes_first(auth_client, stocked):
    first = stocked("Chickpeas small", 2, "tin", CHICKPEAS)
    other = stocked("Chickpeas big", 2, "tin", CHICKPEAS)
    url = f"{API}/products/{first}/pack-weight"
    auth_client.put(url, json={"unit": "tin", "net": 400, "weightUnit": "g"})
    assert use(auth_client, first, 200, "g")["taken"] == 0.5
    auth_client.put(url, json={"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"})
    said = auth_client.get(f"{API}/products/{first}").get_json()["packWeight"]
    assert said == {"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"}
    assert use(auth_client, first, 240, "g")["taken"] == 1
    assert use(auth_client, other, 200, "g")["taken"] == 0    # the other tin's size is unknown
    # It comes before what the food says about a tin, and needs no matched food.
    weigh(auth_client, CHICKPEAS, one("tin", 999))
    assert use(auth_client, first, 60, "g")["taken"] == 0.25
    assert use(auth_client, other, 999, "g")["taken"] == 1
    bare = stocked("Mystery", 1, "jar")
    auth_client.put(f"{API}/products/{bare}/pack-weight",
                    json={"unit": "jar", "net": 1, "weightUnit": "oz"})
    assert use(auth_client, bare, 1, "oz")["taken"] == 1


def test_a_cup_reaches_a_tin_by_way_of_grams(auth_client, stocked):
    pid = stocked("Honey jars", 2, "jar", "usda:169640")
    auth_client.put(f"{API}/products/{pid}/pack-weight",
                    json={"unit": "jar", "net": 678, "weightUnit": "g"})
    assert use(auth_client, pid, 1, "cup")["taken"] == pytest.approx(0.5, abs=0.001)


def test_a_stale_food_does_not_convert_by_item(auth_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    with auth_client.application.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    assert use(auth_client, pid, 2, "clove")["taken"] == 0


# ---- estimates ----

def test_the_lists_weight_is_offered_and_stays_an_estimate(auth_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    food = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["food"]
    offer = next(o for o in food["listedItems"] if o["item"] == "clove")
    assert offer == {"item": "clove", "weight": 3, "weightUnit": "g", "size": ""}
    assert food["items"] == [] and use(auth_client, pid, 1, "clove")["taken"] == 0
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
    assert use(auth_client, pid, 100, "g")["taken"] == 0


# ---- households, deleting, other apps ----

def test_another_household_sees_and_changes_nothing(auth_client, second_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    weigh(second_client, GARLIC, one("clove", 99))
    assert items(auth_client, pid) == {"clove": 5}
    assert use(auth_client, pid, 1, "clove")["taken"] == 5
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

@pytest.fixture
def tool(auth_client, monkeypatch):
    """use_stock, talking to this app."""
    import edibl_mcp

    def ask(method, path, body=None):
        r = getattr(auth_client, method)(f"{API}{path}", json=body)
        assert r.status_code == 200, r.get_json()
        return r.get_json()
    monkeypatch.setattr(edibl_mcp, "_get", lambda path, **kw: ask("get", path))
    monkeypatch.setattr(edibl_mcp, "_post", lambda path, body: ask("post", path, body))
    monkeypatch.setattr(edibl_mcp, "_resolve_lot", lambda name: next(
        (lot, []) for lot in ask("get", "/stock")["items"] if lot["product"]["name"] == name))
    return getattr(edibl_mcp.use_stock, "fn", edibl_mcp.use_stock)


def test_mcp_answers_in_the_unit_asked_for(auth_client, stocked, add_stock, tool):
    stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    assert tool("Garlic", 2, unit=" cloves ") == "Used 2.0 cloves of Garlic across 1 lot(s)."
    weigh(auth_client, GARLIC, one("clove", 5, source="listed"))
    assert tool("Garlic", 2, unit="cloves") == "Used about 2.0 cloves of Garlic across 1 lot(s)."
    assert tool("Garlic", 6) == "Used 6.0 of Garlic across 1 lot(s)."
    # Two lots in two units: 0.2 and 300 are not 300.2 of anything.
    stocked("Rice", 0.2, "kg")
    add_stock("Rice", 1000, unit="g")
    assert tool("Rice", 500, unit="g") == "Used 500.0 g of Rice across 2 lot(s)."
    assert tool("Rice", 900, unit="g") == "Used 700.0 g of Rice across 1 lot(s). Short by 200.0 g."


def test_mcp_says_when_the_weight_of_one_is_not_known(auth_client, stocked, add_stock, tool):
    garlic = stocked("Garlic", 100, "g", GARLIC)
    said = tool("Garlic", 2, unit="cloves")
    assert said == ("Nothing was used. Edibl doesn't know what one clove of Garlic weighs, and it "
                    "is kept in g. Add the weight in Stock: open Garlic and look under “Matched food”.")
    assert left(auth_client, garlic) == 100
    stocked("Tomatoes", 2, "tin")
    assert "one tin of Tomatoes weighs" in tool("Tomatoes", 100, unit="g")
    assert tool("Tomatoes", 100, unit="g").endswith("look under “Pack weight”.")
    stocked("Eggs", 6, "count")
    assert "what one Eggs weighs, and it is kept in single items" in tool("Eggs", 100, unit="g")
    stocked("Syrup", 100, "g")
    assert "can't turn cup into g for Syrup" in tool("Syrup", 1, unit="cup")
    # Part of it could be used: both are said.
    add_stock("Garlic", 1, unit="clove")
    said = tool("Garlic", 2, unit="cloves")
    assert said.startswith("Used 1.0 cloves of Garlic across 1 lot(s). Short by 1.0 cloves. Edibl doesn't")


def test_mcp_names_a_food_that_has_to_be_confirmed_again(auth_client, app, stocked, tool):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    with app.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    assert "Confirm its food again" in tool("Garlic", 2, unit="cloves")


# ---- a tin, both ways ----

@pytest.fixture
def beans(auth_client, stocked):
    """Chickpeas: net 400 g, drained 240 g. Two tins, bought as grams or as tins."""
    def _beans(quantity, unit, **pack):
        pid = stocked("Chickpeas", quantity, unit)
        pack = pack or {"net": 400, "drained": 240}
        r = auth_client.put(f"{API}/products/{pid}/pack-weight",
                            json={"unit": "tin", "weightUnit": "g", **pack})
        assert r.status_code == 200
        return pid
    return _beans


def _consume(client, pid, quantity, unit):
    said = use(client, pid, quantity, unit)
    return said["taken"], said["estimated"]


def _cook(client, pid, quantity, unit):
    before = left(client, pid)
    [row] = client.post(f"{API}/plan/cook", json={"ingredients": [
        {"name": "Chickpeas", "quantity": quantity, "unit": unit}]}).get_json()["cooked"]
    assert row["consumed"] == quantity
    return before - left(client, pid), row["estimated"]


@pytest.mark.parametrize("draw", [_consume, _cook])
@pytest.mark.parametrize("pack, stock, ask, taken, estimated", [
    ({}, (800, "g"), (1, "tin"), 400, False),
    ({}, (2, "tin"), (240, "g"), 1, False),
    ({"net": 400}, (800, "g"), (1, "tin"), 400, False),
    ({"net": 400}, (2, "tin"), (200, "g"), 0.5, False),
    ({"drained": 240}, (800, "g"), (1, "tin"), 240, True),      # all that is known
    ({"drained": 240}, (2, "tin"), (120, "g"), 0.5, False)])
def test_a_tin_is_net_when_counted_and_drained_when_cooked(
        auth_client, beans, draw, pack, stock, ask, taken, estimated):
    assert draw(auth_client, beans(*stock, **pack), *ask) == (taken, estimated)


@pytest.mark.parametrize("dated", [False, True])
@pytest.mark.parametrize("pack, stock, ask, on_hand, estimated", [
    ({}, (800, "g"), "tin", 2, False), ({}, (2, "tin"), "g", 480, False),
    ({"drained": 240}, (480, "g"), "tin", 2, True)])
def test_the_plan_counts_the_tins_that_were_bought(
        auth_client, beans, dated, pack, stock, ask, on_hand, estimated):
    beans(*stock, **pack)
    when = {"neededBy": (date.today() + timedelta(days=1)).isoformat()} if dated else {}
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"meal": "x", "items": [
        {"name": "Chickpeas", "quantity": 9999, "unit": ask, **when}]})
    [row] = auth_client.get(f"{API}/plan").get_json()["items"]
    assert (row["onHand"], row["estimated"]) == (on_hand, estimated)


@pytest.mark.parametrize("stock, ask, said", [
    ((800, "g"), (1, "tin"), "Used 1.0 tin of Chickpeas across 1 lot(s)."),
    ((2, "tin"), (240, "g"), "Used 240.0 g of Chickpeas across 1 lot(s).")])
def test_mcp_uses_the_same_tin(auth_client, beans, tool, stock, ask, said):
    pid = beans(*stock)
    assert tool("Chickpeas", ask[0], unit=ask[1]) == said
    assert left(auth_client, pid) == (400 if stock[1] == "g" else 1)


def test_a_preview_and_each_draw_say_it_is_an_estimate(auth_client, stocked):
    for name in ("Garlic white", "Garlic smoked"):
        stocked(name, 100, "g", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5, source="listed"))
    r = auth_client.post(f"{API}/stock/consume", json={"name": "Garlic", "quantity": 2, "unit": "clove"})
    assert r.status_code == 409
    for row in r.get_json()["preview"]:
        assert row["estimated"] is True and [f["estimated"] for f in row["fromLots"]] == [True]
        assert row["wouldConsume"] == 2
    pid = r.get_json()["candidates"][0]["productId"]
    said = use(auth_client, pid, 2, "clove")
    assert [d["estimated"] for d in said["draws"]] == [True]


# ---- the rest of the review ----

@pytest.mark.parametrize("asked, kept", [("cloves", "clove"), ("Clove", "cloves"), ("tins", "tin")])
def test_the_same_item_is_one_for_one(auth_client, stocked, asked, kept):
    """No weight is needed, and an estimated one does not make it an estimate."""
    pid = stocked("Garlic", 6, kept, GARLIC)
    assert _consume(auth_client, pid, 2, asked) == (2, False)
    weigh(auth_client, GARLIC, one("clove", 5, source="listed"))
    assert _consume(auth_client, pid, 2, asked) == (2, False)


def test_the_plan_is_never_short_by_nothing(auth_client, stocked):
    stocked("Rice", 0.9999, "kg")
    when = (date.today() + timedelta(days=1)).isoformat()
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"meal": "x", "items": [
        {"name": "Rice", "quantity": 1, "unit": "kg", "neededBy": when}]})
    [row] = auth_client.get(f"{API}/plan").get_json()["items"]
    assert (row["have"], row["shortfall"]) == (True, 0) and "firstShortfallDate" not in row
    from app.services.planning import analyze_demand, analyze_demand_phased
    with auth_client.application.app_context():
        gid = db.session.query(Product).one().group_id
        [row] = analyze_demand_phased(gid, [
            {"name": "Rice", "quantity": 1, "unit": "kg", "neededBy": when}])["items"]
        assert row["have"] and "firstShortfallDate" not in row
        [row] = analyze_demand(gid, [{"name": "Rice", "quantity": 1, "unit": "kg"}])["items"]
        assert (row["have"], row["shortfall"]) == (True, 0)
        [row] = analyze_demand(gid, [{"name": "Rice", "quantity": 1.1, "unit": "kg"}])["items"]
        assert (row["have"], row["shortfall"]) == (False, 0.1)


def test_stock_leaves_out_what_cooking_refuses(auth_client, app, stocked):
    pid = stocked("Garlic", 2, "bulb", GARLIC)
    weigh(auth_client, GARLIC, one("clove", 5))
    auth_client.put(f"{API}/products/{pid}/pack-weight",
                    json={"unit": "bag", "net": 100, "weightUnit": "g"})
    with app.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    [lot] = auth_client.get(f"{API}/stock").get_json()["items"]
    assert [w["unit"] for w in lot["product"]["unitWeights"]] == ["bag"]


def test_a_food_key_is_stored_as_the_list_has_it(auth_client, stocked):
    pid = stocked("Garlic", 100, "g", GARLIC)
    weigh(auth_client, f"%20{GARLIC}%20", one("clove", 5))
    assert items(auth_client, pid) == {"clove": 5}
    weigh(auth_client, GARLIC + "%20" * 200 + "x", one("clove", 6), status=404)
    weigh(auth_client, "own:" + "x" * 300, one("clove", 6), status=404)
    auth_client.post(f"{API}/import", json={"itemWeights": [
        {"foodKey": f" {GARLIC} ", **one("bulb", 50, source="person")}]})
    assert items(auth_client, pid) == {"clove": 5, "bulb": 50}


def test_too_many_items_cost_only_their_own_food(auth_client, app):
    # Two letters each: digits and plurals are not names.
    many = [one("k" + chr(97 + n) + "o", 5, source="person") for n in range(21)]
    r = auth_client.post(f"{API}/import", json={
        "locations": [{"name": "Attic"}],
        "ownFoods": [{"name": "Good", "foodKey": "own:1", "items": many[:20]},
                     {"name": "Crowded", "foodKey": "own:2", "items": many}],
        "itemWeights": [{"foodKey": GARLIC, **i} for i in many],
        "products": [{"name": "Kept"}]})
    assert r.status_code == 200, r.get_json()
    file = auth_client.get(f"{API}/export").get_json()
    assert [(f["name"], len(f["items"])) for f in file["ownFoods"]] == [("Good", 20)]
    assert len(file["itemWeights"]) == 20
    assert "Kept" in [p["name"] for p in file["products"]]
    assert "Attic" in [x["name"] for x in file["locations"]]
    assert r.get_json()["imported"]["ownFoods"] == 1
    with pytest.raises(own_foods.Invalid):
        item_weights.clean(many)                    # before anything is written
    # An edit is refused with the reason, and one that makes room is not.
    said = weigh(auth_client, GARLIC, many[20], status=400)
    assert "at most 20" in said["error"]
    weigh(auth_client, GARLIC, one(many[0]["item"], None), many[20])


def test_an_import_that_fails_leaves_nothing(auth_client, app):
    app.config["PROPAGATE_EXCEPTIONS"] = False
    r = auth_client.post(f"{API}/import", json={
        "ownFoods": [{"name": "Early"}],
        "stock": [{"product": {"name": "Late"}, "quantity": "lots"}]})
    assert r.status_code >= 400
    assert auth_client.get(f"{API}/export").get_json()["ownFoods"] == []


def test_an_import_without_a_source_is_an_estimate(auth_client):
    auth_client.post(f"{API}/import", json={
        "itemWeights": [{"foodKey": GARLIC, **one("clove", 5)},
                        {"foodKey": GARLIC, **one("bulb", 50, source="oracle")},
                        {"foodKey": GARLIC, **one("stick", 9, source="person")}],
        "ownFoods": [{"name": "Paste", "items": [one("tube", 90)], "measures": [
            {"kind": "volume", "amount": "1", "unit": "cup", "weight": 270, "weightUnit": "g"}]}]})
    file = auth_client.get(f"{API}/export").get_json()
    assert {w["item"]: w["source"] for w in file["itemWeights"]} == {
        "clove": "listed", "bulb": "listed", "stick": "person"}
    [food] = file["ownFoods"]
    assert (food["items"][0]["source"], food["measures"][0]["source"]) == ("listed", "similar")


def test_a_retry_that_differs_in_its_source_is_not_the_same_food(auth_client, stocked):
    pid = stocked("Paste", 1, "g")
    seen = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["state"]
    url = f"{API}/products/{pid}/food-identity/own"
    body = {"name": "Gochujang", "items": [one("tube", 90, source="listed")], "expected": seen}
    assert auth_client.post(url, json=body).status_code == 201
    assert auth_client.post(url, json=body).get_json()["yours"] == "this"
    mine = {**body, "items": [one("tube", 90, source="person")]}
    assert auth_client.post(url, json=mine).get_json()["yours"] is None


def test_an_edit_changes_only_what_it_names(auth_client, stocked):
    pid = stocked("Paste", 100, "g")
    key = auth_client.post(f"{API}/products/{pid}/food-identity/own", json={
        "name": "Gochujang", "description": "Hot"}).get_json()["foodKey"]
    url = f"{API}/own-foods/{key}"
    said = auth_client.put(url, json={"name": "Chilli paste"}).get_json()
    assert (said["name"], said["description"]) == ("Chilli paste", "Hot")
    said = auth_client.put(url, json={"description": ""}).get_json()
    assert (said["name"], said["description"]) == ("Chilli paste", "")
    assert auth_client.put(url, json={"name": " "}).status_code == 400


CUP = {"kind": "volume", "amount": "1", "unit": "cup", "weight": "270", "weightUnit": "g"}


@pytest.mark.parametrize("change", ["name", "measure", "item"])
def test_an_edit_of_a_food_deleted_meanwhile_is_a_409(auth_client, app, stocked, monkeypatch, change):
    pid = stocked("Paste", 100, "g")
    key = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                           json={"name": "Gochujang"}).get_json()["foodKey"]

    def deleted(*a, **kw):
        """The other phone's delete lands after this request has read the food."""
        with db.engine.begin() as other:
            other.exec_driver_sql("DELETE FROM own_foods")
    real = item_weights.clean
    monkeypatch.setattr(item_weights, "clean", lambda *a, **kw: (deleted(), real(*a, **kw))[1])
    if change == "item":
        r = auth_client.put(f"{API}/foods/{key}/item-weights", json={"items": [one("tube", 90)]})
    else:
        r = auth_client.put(f"{API}/own-foods/{key}", json={
            "name": {"name": "New name"}, "measure": {"measures": [CUP]}}[change])
    assert r.status_code == 409 and "another device" in r.get_json()["error"]
    with app.app_context():
        assert db.session.query(FoodItemWeight).count() == 0


@pytest.mark.parametrize("meanwhile", [
    "DELETE FROM own_foods",
    "INSERT INTO own_food_measures (id, food_key, kind, amount, unit, weight, weight_unit, source)"
    " SELECT 'm', food_key, 'volume', '1', 'cup', 270, 'g', 'person' FROM own_foods"])
@pytest.mark.parametrize("undo", [False, True])
def test_a_delete_that_meets_an_edit_is_a_409(auth_client, stocked, monkeypatch, meanwhile, undo):
    pid = stocked("Paste", 100, "g")
    added = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                             json={"name": "Gochujang"}).get_json()
    real = own_foods._forget

    def late(food):
        food.measures                               # read before the other phone's change
        db.session.commit()
        food.name, food.measures
        with db.engine.begin() as other:
            other.exec_driver_sql(meanwhile)
        real(food)
    monkeypatch.setattr(own_foods, "_forget", late)
    if undo:        # the match is undone; the food somebody else touched is not this undo's
        r = auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=added["undo"])
        assert r.status_code == 200, r.get_json()
    else:
        r = auth_client.delete(f"{API}/own-foods/{added['foodKey']}?confirm=1")
        assert r.status_code in ((409,) if "INSERT" in meanwhile else (200, 409))


def test_an_export_reads_all_items_at_once(auth_client, app, stocked):
    from sqlalchemy import event

    def queries():
        seen = []
        with app.app_context():
            engine = db.engine

        def count(conn, cursor, statement, *rest):
            seen.append(statement)
        event.listen(engine, "before_cursor_execute", count)
        try:
            auth_client.get(f"{API}/export")
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return sum("food_item_weights" in s for s in seen)
    counts = []
    for n in range(3):
        pid = stocked(f"Paste {n}", 1, "g")
        auth_client.post(f"{API}/products/{pid}/food-identity/own",
                         json={"name": f"Mine {'abc'[n]}", "items": [one("tube", 90)]})
        counts.append(queries())
    assert counts[0] == counts[2]


@pytest.mark.parametrize("unit", ["kg", "l"])
@pytest.mark.parametrize("dated", [False, True])
@pytest.mark.parametrize("there, need, short", [
    (None, 0.004, 0.004), (0.001, 0.004, 0.003), (0.004, 0.004, 0), (0.0001 * 3, 0.0003, 0),
    (0.1 + 0.2, 0.3, 0), (0.3, 0.1 + 0.2, 0), (1, 1.0004, 0), (1, 1.004, 0.004),
    (None, 1, 1)])
def test_a_small_need_is_judged_as_what_it_is(auth_client, app, stocked, unit, dated,
                                              there, need, short):
    from app.services.planning import analyze_demand, analyze_demand_phased
    stocked("Salt", 1, "kg")
    if there:
        stocked("Yeast", there, unit)
    when = {"neededBy": (date.today() + timedelta(days=1)).isoformat()} if dated else {}
    asked = [{"name": "Yeast", "quantity": need, "unit": unit, **when}]
    with app.app_context():
        gid = db.session.query(Product).first().group_id
        plans = [analyze_demand_phased(gid, asked)] + ([] if dated else [analyze_demand(gid, asked)])
    for plan in plans:
        [row] = plan["items"]
        assert (row["have"], row["shortfall"], plan["canMakeAll"]) == (
            not short, pytest.approx(short), not short)
        assert [s["quantity"] for s in plan["shortfall"]] == ([pytest.approx(short)] if short else [])
        assert ("firstShortfallDate" in row) == bool(short and dated)


@pytest.mark.parametrize("dated", [False, True])
@pytest.mark.parametrize("quantity", [0, None, ""])
@pytest.mark.parametrize("there, short", [(None, 1), (0.25, 0.75), (2, 0)])
def test_salt_to_taste_still_has_to_be_in_the_house(auth_client, app, stocked, dated,
                                                    quantity, there, short):
    """Apps save "to taste" as 0. It counts as one, like an amount that is not said."""
    from app.services.planning import analyze_demand, analyze_demand_phased
    stocked("Rice", 1, "kg")
    if there:
        stocked("Salt", there, "tsp")
    when = {"neededBy": (date.today() + timedelta(days=1)).isoformat()} if dated else {}
    asked = [{"name": "Salt", "quantity": quantity, "unit": "tsp", **when}]
    with app.app_context():
        gid = db.session.query(Product).first().group_id
        plans = [analyze_demand(gid, asked), analyze_demand_phased(gid, asked)]
    for plan in plans:
        [row] = plan["items"]
        assert (row["need"], row["have"], row["shortfall"], plan["canMakeAll"]) == (
            1, not short, short, not short)
        assert [s["quantity"] for s in plan["shortfall"]] == ([short] if short else [])


def test_a_little_yeast_gets_on_the_shopping_list(auth_client):
    asked = {"items": [{"name": "Yeast", "quantity": 0.004, "unit": "kg"}]}
    said = auth_client.post(f"{API}/plan/check", json=asked).get_json()
    assert (said["canMakeAll"], said["items"][0]["have"], said["items"][0]["onHand"]) == (
        False, False, 0)
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"meal": "x", **asked})
    [item] = auth_client.post(f"{API}/plan/order").get_json()["items"]
    assert (item["name"], item["quantity"], item["unit"]) == ("Yeast", 0.004, "kg")


def test_an_import_says_what_it_left_out(auth_client):
    said = auth_client.post(f"{API}/import", json={
        "locations": [{"name": " "}, {"name": "Shed"}],
        "ownFoods": [{"name": "Gochujang", "measures": [{**CUP, "weight": "heavy"}]}, "odd"],
        "itemWeights": [{"foodKey": GARLIC, **one("clove", 5)}, {"foodKey": GARLIC, **one("cup", 5)},
                        {"foodKey": "", **one("bulb", 50)}],
        "products": [{"name": "Beans", "packWeight": {"unit": "tin", "net": 1, "drained": 9,
                                                      "weightUnit": "g"}}, {"name": ""}],
        "stock": [{"quantity": 1}], "shopping": [{"quantity": 1}]}).get_json()
    assert (said["imported"]["locations"], said["imported"]["products"]) == (1, 1)
    assert [(s["kind"], s["name"]) for s in said["skipped"]] == [
        ("location", ""), ("ownFood", "Gochujang"), ("ownFood", ""), ("itemWeight", "cup"),
        ("itemWeight", "bulb"), ("packWeight", "Beans"), ("product", ""), ("stock", ""),
        ("shopping", "")]
    assert all(s["reason"].endswith(".") for s in said["skipped"])
    again = auth_client.post(f"{API}/import", json={
        "locations": [{"name": "Shed"}], "products": [{"name": "Beans"}],
        "itemWeights": [{"foodKey": GARLIC, **one("clove", 5)}]}).get_json()
    assert again["skipped"] == []                   # there already is not left out


@pytest.mark.parametrize("own", [False, True])
def test_a_weight_that_another_device_deletes_meanwhile_is_a_409(auth_client, app, stocked,
                                                                 monkeypatch, own):
    """The row, or the own food, is read here and gone when this request writes to it."""
    pid = stocked("Garlic", 100, "g", None if own else GARLIC)
    key = GARLIC
    if own:
        key = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                               json={"name": "Gochujang"}).get_json()["foodKey"]
    else:
        weigh(auth_client, GARLIC, one("clove", 5))
    module, name, table = ((own_foods, "get", "own_foods") if own
                           else (item_weights, "of", "food_item_weights"))
    real = getattr(module, name)

    def late(*a, **kw):
        found = real(*a, **kw)
        db.session.flush()
        if armed and not own or armed and db.session.query(FoodItemWeight).count():
            armed.clear()
            db.session.connection().exec_driver_sql(f"DELETE FROM {table}")
        return found
    armed = [True]
    monkeypatch.setattr(module, name, late)
    r = auth_client.put(f"{API}/foods/{key}/item-weights", json={"items": [one("clove", 7)]})
    assert not armed and r.status_code == 409 and "another device" in r.get_json()["error"]
    with app.app_context():                         # all of it is rolled back
        assert [w.weight for w in db.session.query(FoodItemWeight)] == ([] if own else [5])
