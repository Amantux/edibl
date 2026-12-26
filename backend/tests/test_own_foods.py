"""Foods a household adds itself: who may touch them, what they weigh, what happens
to the products that use them.

The rules worth breaking a build over: a key from another household is worth nothing
anywhere, and nothing converts by a weight that no person gave.
"""
from datetime import timedelta

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import ConsumptionEvent, OwnFood, Product, StockLot, User, utcnow
from app.services import food_reference as fr, own_foods
from app.services.inventory.selection import plan_consumption
from app.services.quantity import convert_for_food_key

API = "/api/v1"
FLOUR = "usda:168894"


@pytest.fixture(autouse=True)
def _fresh_dataset():
    fr.reset_cache()
    yield
    fr.reset_cache()


@pytest.fixture()
def make(app, gid):
    def _make(name, group=None, unit="count", quantity=1.0, **cols):
        with app.app_context():
            p = Product(name=name, group_id=group or gid, **cols)
            db.session.add(p)
            db.session.flush()
            db.session.add(StockLot(product_id=p.id, group_id=p.group_id, unit=unit,
                                    quantity=quantity))
            db.session.commit()
            return p.id
    return _make


def _cup(weight="250", amount="1", unit="cup", weight_unit="g", **more):
    return {"amount": amount, "unit": unit, "weight": weight, "weightUnit": weight_unit,
            **more}


def _post(client, pid, name="Gochujang", **body):
    return client.post(f"{API}/products/{pid}/food-identity/own", json={"name": name, **body})


def _add(client, pid, name="Gochujang", **body):
    r = _post(client, pid, name, **body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _identity(client, pid):
    return client.get(f"{API}/products/{pid}/food-identity").get_json()


def _waiting(client):
    items = client.get(f"{API}/products/food-queue?limit=10").get_json()["items"]
    return {i["product"]["name"]: i for i in items}


def _search(client, q):
    return client.get(f"{API}/foods/search", query_string={"q": q}).get_json()


def _foods(app):
    with app.app_context():
        return [f.name for f in db.session.query(OwnFood).order_by(OwnFood.name)]


# ---- adding ----

def test_adding_a_food_saves_it_and_matches_the_product(auth_client, app, make):
    pid = make("Chung Jung One gochujang")
    got = _add(auth_client, pid, "  Gochujang ", description="Fermented chilli paste.\nSpicy.")
    assert got["food"] == {"foodKey": got["foodKey"], "name": "Gochujang", "own": True,
                           "description": "Fermented chilli paste.\nSpicy.", "measures": [],
                           "items": []}
    now = _identity(auth_client, pid)
    assert (now["status"], now["food"]) == ("current", {**got["food"], "otherNames": []})
    assert _waiting(auth_client) == {}


def test_undo_removes_the_match_and_the_food(auth_client, app, make):
    pid = make("Paste")
    got = _add(auth_client, pid)
    undo = f"{API}/products/{pid}/food-identity/undo"
    assert auth_client.post(undo, json=got["undo"]).status_code == 200
    assert _identity(auth_client, pid)["status"] == "none"
    assert _foods(app) == []


def test_undo_keeps_a_food_another_product_uses(auth_client, app, make):
    pid, other = make("Paste"), make("Other paste")
    got = _add(auth_client, pid)
    auth_client.put(f"{API}/products/{other}/food-identity", json={"foodKey": got["foodKey"]})
    auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=got["undo"])
    assert _foods(app) == ["Gochujang"]
    assert _identity(auth_client, other)["status"] == "current"


def test_undoing_an_ordinary_choice_never_deletes_a_food(auth_client, app, make):
    pid, first = make("Paste"), make("First")
    key = _add(auth_client, first)["foodKey"]
    token = auth_client.put(f"{API}/products/{pid}/food-identity",
                            json={"foodKey": key}).get_json()["undo"]
    auth_client.delete(f"{API}/products/{first}/food-identity")
    auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=token)
    assert _foods(app) == ["Gochujang"]


def test_undo_keeps_a_food_somebody_has_worked_on_since(auth_client, app, make):
    pid = make("Paste")
    got = _add(auth_client, pid)
    auth_client.put(f"{API}/own-foods/{got['foodKey']}",
                    json={"name": "Gochujang", "measures": [_cup()]})
    r = auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=got["undo"])
    assert r.status_code == 200
    assert _identity(auth_client, pid)["status"] == "none" and _foods(app) == ["Gochujang"]


def test_an_answer_somebody_else_gave_meanwhile_leaves_no_stray_food(auth_client, app, make):
    pid = make("Paste")
    seen = _identity(auth_client, pid)["state"]
    auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": "usda:169640"})
    r = _post(auth_client, pid, expected=seen)
    assert r.status_code == 409 and r.get_json()["current"]["foodKey"] == "usda:169640"
    assert _foods(app) == []


def test_a_race_lost_in_the_update_itself_leaves_no_stray_food(
        auth_client, app, make, monkeypatch):
    """The check before the write passed; the one in the UPDATE does not."""
    from app.services import food_identity
    pid = make("Paste")
    seen = _identity(auth_client, pid)["state"]
    auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": "usda:169640"})
    monkeypatch.setattr(food_identity, "holds", lambda *a: True)
    assert _post(auth_client, pid, expected=seen).status_code == 409
    assert _foods(app) == []


def test_a_retry_after_a_lost_reply_names_the_food_it_made(auth_client, make):
    pid = make("Paste")
    seen = _identity(auth_client, pid)["state"]
    made = _add(auth_client, pid, expected=seen)
    again = _post(auth_client, pid, expected=seen)
    assert again.status_code == 409
    assert again.get_json()["current"]["foodKey"] == made["foodKey"]
    assert again.get_json()["currentFood"]["name"] == "Gochujang"


@pytest.mark.parametrize("name", ["gochujang", " GOCHU  jang ", "Gochuja\u0301ng", "gochujäng"])
def test_the_same_name_offers_the_food_there_is(auth_client, app, make, name):
    first = _add(auth_client, make("Paste"))
    r = _post(auth_client, make("Other"), name)
    assert r.status_code == 409
    assert r.get_json()["existing"]["foodKey"] == first["foodKey"]
    assert _foods(app) == ["Gochujang"]


def test_a_name_the_dataset_has_is_offered_first_but_not_forced(auth_client, app, make):
    pid = make("Jar")
    r = _post(auth_client, pid, "Honey")
    assert r.status_code == 409 and r.get_json()["similar"]["name"] == "Honey"
    assert _foods(app) == []
    assert _post(auth_client, pid, "Honey", anyway=True).status_code == 201


@pytest.mark.parametrize("product, brand", [("Lactofree Milk", ""), ("Oat Milk", ""),
                                            ("Milk", "Lactofree")])
def test_adding_offers_nothing_that_the_product_rules_out(
        auth_client, app, make, product, brand):
    """Typing "Milk" for "Oat Milk" must not lead to one tap on whole milk."""
    r = _post(auth_client, make("Jar"), "Milk")
    assert r.status_code == 409 and r.get_json()["similar"]        # it is offered elsewhere
    first = _add(auth_client, make(product, brand=brand), "Milk")
    # The household's own "Milk" cannot be added twice, so it says that it may not fit.
    r = _post(auth_client, make(product + " two", brand=brand), "Milk").get_json()
    assert r["existing"]["foodKey"] == first["foodKey"] and r["mayNotFit"] is True
    assert "may not be what" in r["error"]
    r = _post(auth_client, make("Jar two"), "Milk", anyway=True).get_json()
    assert r["mayNotFit"] is False and "may not" not in r["error"]


def test_family_and_concept_count_for_the_offer_too(auth_client, app, gid, make):
    assert _post(auth_client, make("Jar", family="Vegan"), "Milk").status_code == 201


def test_a_retry_is_told_from_somebody_elses_food_of_the_same_name(auth_client, make):
    mine = {"name": " Gochujang", "description": "Mine", "measures": [_cup()]}
    corrected = {**mine, "description": "Mine, hot"}
    pid = make("Paste")
    seen = _identity(auth_client, pid)["state"]
    url = f"{API}/products/{pid}/food-identity/own"

    def yours(body, *earlier):
        r = auth_client.post(url, json={**body, "expected": seen, "earlier": list(earlier)})
        assert r.status_code == 409
        return r.get_json()["yours"]
    assert auth_client.post(url, json={**mine, "expected": seen}).status_code == 201
    assert yours(mine) == "this"
    assert yours(corrected, mine) == "earlier"
    assert yours(corrected) is None
    assert yours({**mine, "description": "Theirs"}, {**mine, "measures": []}) is None
    assert yours(corrected, "junk", None, {"name": 5}) is None


def test_two_devices_adding_the_same_name_at_once(auth_client, app, make, monkeypatch):
    """The look finds nothing, then the database itself refuses the second."""
    first = _add(auth_client, make("Paste"))
    pid = make("Other")
    real, looks = own_foods._named, []

    def blind_once(*a, **k):
        looks.append(a)
        return None if len(looks) == 1 else real(*a, **k)
    monkeypatch.setattr(own_foods, "_named", blind_once)
    r = _post(auth_client, pid)
    assert r.status_code == 409
    assert r.get_json()["existing"]["foodKey"] == first["foodKey"]
    assert _identity(auth_client, pid)["status"] == "none"


@pytest.mark.parametrize("body", [
    {"name": ""}, {"name": "   "}, {"name": None}, {"name": 5}, {"name": "x" * 121},
    {"name": "Ok", "description": "x" * 501}, {"name": "Ok", "description": ["x"]},
    {"name": "Ok", "measures": "cup"}, {"name": "Ok", "measures": ["cup"]},
    {"name": "Ok", "measures": [_cup(), _cup()]},
    *({"name": "Ok", "measures": [m]} for m in (
        _cup("0"), _cup("-1"), _cup("nan"), _cup("Infinity"), _cup("lots"), _cup(True),
        _cup("1_000"), _cup("1e3"), _cup("0x10"), _cup("\u0661\u0662"), _cup("0.0001"), _cup("1e9"), _cup("1e999999"), _cup(amount="0"), _cup(amount="1/0"),
        _cup(amount="-1"), _cup(amount=None), _cup(unit="jar"), _cup(unit="g"),
        _cup(unit=["cup"]), _cup(weight_unit="kg"), _cup(weight_unit="ml"),
        _cup(kind="item"))),
])
def test_bad_values_are_refused_and_nothing_is_saved(auth_client, app, make, body):
    pid = make("Paste")
    r = auth_client.post(f"{API}/products/{pid}/food-identity/own", json=body)
    assert r.status_code == 400 and r.get_json()["error"]
    assert _foods(app) == [] and _identity(auth_client, pid)["status"] == "none"


def test_control_characters_do_not_reach_the_name(auth_client, make):
    got = _add(auth_client, make("Paste"), "Go\x00chu\u202ejang\n")
    assert got["food"]["name"].isprintable()


def test_the_household_cannot_add_foods_without_end(auth_client, app, make, monkeypatch):
    monkeypatch.setattr(own_foods, "PER_HOUSEHOLD", 1)
    _add(auth_client, make("A"))
    assert _post(auth_client, make("B"), "Zzother").status_code == 400
    assert _foods(app) == ["Gochujang"]


# ---- finding ----

def test_an_own_food_is_found_and_suggested_and_marked(auth_client, make):
    _add(auth_client, make("First"), description="Chilli paste")
    make("Hot gochujang 500g")
    make("Gochujang", brand="Sempio")
    make("Paste")
    hit = _search(auth_client, "gochu")["items"][0]
    assert (hit["name"], hit["own"], hit["description"]) == ("Gochujang", True, "Chilli paste")
    waiting = _waiting(auth_client)
    assert waiting["Hot gochujang 500g"]["suggestions"][0] == hit
    assert waiting["Hot gochujang 500g"]["strong"] is False
    assert waiting["Gochujang"]["strong"] is True
    assert not any(f.get("own") for f in waiting["Paste"]["suggestions"])


@pytest.mark.parametrize("name, on", [("Pistachio Milk", None), ("Dairyfree Milk", None),
                                      ("Zorblax Milk", "Milk"), ("Zorblax Gochujang", "Gochujang")])
def test_an_own_food_follows_the_same_rule_about_words_left_out(auth_client, make, name, on):
    for own in ("Milk", "Gochujang"):
        _add(auth_client, make("Something"), own, anyway=True)
    make(name)
    got = _waiting(auth_client)[name]
    assert [f["name"] for f in got["suggestions"] if f.get("own")] == ([on] if on else [])
    assert (got["matchedOn"] or None, got["strong"], got["withheld"]) == (on, False, on is None)


def test_beside_the_very_food_there_are_no_partial_matches(auth_client, make):
    _add(auth_client, make("Something"), "Zorblax Milk")
    make("Zorblax Milk")
    got = _waiting(auth_client)["Zorblax Milk"]
    assert [f["name"] for f in got["suggestions"]] == ["Zorblax Milk"]
    assert (got["strong"], got["matchedOn"]) == (True, "")


@pytest.mark.parametrize("name, brand", [("Milk", "Arla Lactofree"), ("Mince", "Quorn")])
def test_an_own_food_must_fit_what_the_brand_says_too(auth_client, make, name, brand):
    _add(auth_client, make("Something"), name, anyway=True)
    pid = make("Placeholder")
    auth_client.put(f"{API}/products/{pid}", json={"name": name, "brand": brand})
    assert _waiting(auth_client)[name]["suggestions"] == []


@pytest.mark.parametrize("name", ["Pistachio Milk", "Dairyfree Honey", "Oat Milk", "Zorblax Honey",
                                  "169640", "usda:169640"])
def test_did_you_mean_never_offers_what_the_name_rules_out(auth_client, make, name):
    r = auth_client.post(f"{API}/products/{make('Thing')}/food-identity/own", json={"name": name})
    assert r.status_code == 201, r.get_json()


@pytest.mark.parametrize("body", ["{", "[" * 50_000, '{"name":' * 50_000])
def test_a_malformed_body_is_refused(auth_client, make, body):
    pid = make("Thing")
    key = _add(auth_client, pid)["foodKey"]
    for method, path in (("post", f"products/{pid}/food-identity/own"), ("put", f"own-foods/{key}")):
        r = getattr(auth_client, method)(f"{API}/{path}", data=body,
                                         content_type="application/json")
        assert r.status_code == 400


def test_an_own_food_must_not_contradict_the_products_name_either(auth_client, make):
    _add(auth_client, make("A"), "Zzspread")
    make("Vegan Zzspread")
    assert _waiting(auth_client)["Vegan Zzspread"]["suggestions"] == []
    # Not even when it is described so: prose is not read, and this is no claim.
    key = _search(auth_client, "zzspread")["items"][0]["foodKey"]
    auth_client.put(f"{API}/own-foods/{key}", json={
        "name": "Zzspread", "description": "My vegan sister can't have it."})
    assert _waiting(auth_client)["Vegan Zzspread"]["suggestions"] == []
    auth_client.put(f"{API}/own-foods/{key}", json={"name": "Vegan zzspread"})
    got = _waiting(auth_client)["Vegan Zzspread"]
    assert [f["name"] for f in got["suggestions"]] == ["Vegan zzspread"]
    assert got["withheld"] is False


def test_own_foods_do_not_need_the_dataset(auth_client, make, monkeypatch):
    monkeypatch.setattr(fr, "_dataset", lambda: None)
    pid = make("Paste")
    got = _add(auth_client, pid, measures=[_cup()])
    now = _identity(auth_client, pid)
    assert (now["status"], now["food"]["name"]) == ("current", "Gochujang")
    assert _search(auth_client, "gochujang")["items"][0]["foodKey"] == got["foodKey"]


def test_adding_says_nothing_about_allergens(auth_client, make):
    pid = make("Paste")
    _add(auth_client, pid, description="Contains wheat, soya and peanuts. Free from milk.")
    assert auth_client.get(f"{API}/products/{pid}").get_json()["allergens"] is None


# ---- weight ----

def _density(app, key):
    with app.app_context():
        return own_foods.grams_per_ml(db.session.get(OwnFood, key))


@pytest.mark.parametrize("measure, amount, unit, grams", [
    (_cup("240"), 1, "cup", 240), (_cup("240"), 2, "tbsp", 30), (_cup("240"), 1, "tsp", 5),
    (_cup("80", amount="1/3"), 1, "cup", 240),
    (_cup("60", amount="1/4"), 1, "cup", 240), (_cup("120", amount="1/2"), 1, "cup", 240),
    (_cup("15", unit="tbsp"), 1, "cup", 240), (_cup("5", unit="tsp"), 1, "cup", 240),
    (_cup("1.2", unit="ml"), 1000, "ml", 1200), (_cup("30", unit="fl oz"), 1, "cup", 240),
    (_cup("8", weight_unit="oz"), 1, "cup", 226.796185),
])
def test_a_measure_converts_both_ways_exactly(
        auth_client, app, make, measure, amount, unit, grams):
    key = _add(auth_client, make("Paste"), measures=[measure])["foodKey"]
    d = _density(app, key)
    there = convert_for_food_key(amount, unit, "g", key, d)
    assert there == pytest.approx(grams, rel=1e-12)
    assert convert_for_food_key(there, "g", unit, key, d) == pytest.approx(amount, rel=1e-12)


def test_the_persons_own_numbers_come_back(auth_client, make):
    pid = make("Paste")
    _add(auth_client, pid, measures=[_cup("83.5", amount="1/3")])
    assert _identity(auth_client, pid)["food"]["measures"] == [
        {"kind": "volume", "name": "⅓ cup", "amount": "1/3", "unit": "cup", "weight": 83.5,
         "weightUnit": "g", "source": "person"}]


def _plan(app, pid, amount, unit):
    with app.app_context():
        lots = db.session.query(StockLot).filter_by(product_id=pid).all()
        picks, short = plan_consumption(lots, amount, unit)
        return [round(p.take, 3) for p in picks], short


@pytest.mark.parametrize("similar", [True, False])
def test_an_amount_worked_out_with_an_estimate_says_so(auth_client, app, make, similar):
    fill = _cup(_flour(auth_client), **({"similarTo": FLOUR} if similar else {}))
    names = ("Gochujang paste", "Gochujang sauce")
    for name in names:
        pid = make(name, unit="g", quantity=5000.0)
        if name == names[0]:
            key = _add(auth_client, pid, measures=[fill])["foodKey"]
        else:
            auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": key})
    pid = next(i["product"]["id"] for i in auth_client.get(f"{API}/stock").get_json()["items"]
               if i["product"]["name"] == names[0])
    identity = auth_client.get(f"{API}/stock").get_json()["items"][0]["product"]["foodIdentity"]
    assert identity["estimated"] is similar

    def use(unit, **which):
        return auth_client.post(f"{API}/stock/consume", json={
            "quantity": 1, "unit": unit, **which}).get_json()
    used = use("cup", productId=pid)
    assert used["estimated"] is similar and used["draws"][0]["estimated"] is similar
    # Grams to kilos needs no weight per cup, so there is nothing to guess.
    used = use("kg", productId=pid)
    assert used["estimated"] is False and used["draws"][0]["estimated"] is False
    asked = use("cup", name="Gochujang")
    assert asked["status"] == "needs_confirmation"
    for row in asked["preview"]:
        assert row["estimated"] is similar and row["fromLots"][0]["estimated"] is similar
    rows = [auth_client.post(f"{API}/plan/cook", json={
        "ingredients": [{"name": names[0], "quantity": 1, "unit": unit}]}).get_json()["cooked"][0]
        for unit in ("cup", "g")]
    assert [r["estimated"] for r in rows] == [similar, False]


def test_cooking_uses_the_measure_and_refuses_without_one(auth_client, app, make):
    weighed = make("A", unit="g", quantity=500)
    blank = make("B", unit="g", quantity=500)
    jars = make("C", unit="jar", quantity=2)
    key = _add(auth_client, weighed, measures=[_cup("240")])["foodKey"]
    _add(auth_client, blank, "Ssamjang", measures=[_cup("")])
    auth_client.put(f"{API}/products/{jars}/food-identity", json={"foodKey": key})
    assert _plan(app, weighed, 0.5, "cup") == ([120.0], 0)
    assert _plan(app, blank, 0.5, "cup") == ([], 0.5)
    assert _plan(app, jars, 0.5, "cup") == ([], 0.5)


def test_changing_the_measure_rewrites_nothing_recorded(auth_client, app, make, gid):
    pid = make("A", unit="g", quantity=500)
    key = _add(auth_client, pid, measures=[_cup("240")])["foodKey"]
    with app.app_context():
        db.session.add(ConsumptionEvent(product_id=pid, group_id=gid, quantity=120,
                                        unit="g", outcome="eaten",
                                        at=utcnow() - timedelta(days=1)))
        db.session.commit()

    def recorded():
        with app.app_context():
            return ([(s.quantity, s.unit) for s in db.session.query(StockLot)],
                    [(e.quantity, e.unit) for e in db.session.query(ConsumptionEvent)])
    before = recorded()
    r = auth_client.put(f"{API}/own-foods/{key}", json={
        "name": "Gochujang", "measures": [_cup("300")]})
    assert r.status_code == 200
    assert recorded() == before
    assert _plan(app, pid, 0.5, "cup") == ([150.0], 0)


def _flour(client, volume="1 cup", unit="g"):
    options = client.get(f"{API}/own-foods/measures").get_json()
    return next(s for s in options["similar"] if s["foodKey"] == FLOUR)["weights"][volume][unit]


def test_the_form_knows_whether_a_barcode_is_looked_up(app, auth_client):
    for on in (False, True):
        app.config["BARCODE_LOOKUP"] = on
        assert auth_client.get(f"{API}/own-foods/measures").get_json()["barcodeLookup"] is on


def test_the_quick_fills_are_foodcores_figures(auth_client):
    options = auth_client.get(f"{API}/own-foods/measures").get_json()
    assert [v["label"] for v in options["volumes"]] == [
        "teaspoon", "tablespoon", "¼ cup", "⅓ cup", "½ cup", "cup", "ml", "fl oz"]
    # The key is a promise about which food it is.
    names = {s["label"]: fr.food_name(s["foodKey"]) for s in options["similar"]}
    assert names.pop("Oil").startswith("Oil, vegetable")
    assert names.pop("Flour").startswith("Wheat flour, white, all-purpose")
    assert names.pop("Powdered sugar") == "Sugars, powdered"
    assert names.pop("Sugar") == "Sugars, granulated"
    assert all(label.lower() in name.lower() for label, name in names.items()), names
    assert len(options["similar"]) == 10
    assert _flour(auth_client) == round(fr.convert_amount_for_key(1, "cup", "g", FLOUR))


def test_a_quick_fill_converts_and_is_kept_apart_from_a_weighing(auth_client, app, make):
    pid = make("A", unit="g", quantity=500)
    got = _add(auth_client, pid, measures=[
        _cup(_flour(auth_client), similarTo=FLOUR)])
    m = got["food"]["measures"][0]
    assert (m["source"], m["similarTo"]) == ("similar", FLOUR)
    assert _plan(app, pid, 1, "cup") == ([125.0], 0)


@pytest.mark.parametrize("weight, similar", [
    ("130", FLOUR),                 # changed after the fill
    ("125", "usda:169640"),         # not honey's figure
    ("125", "own:whatever"), ("125", 7), ("125", [FLOUR])])
def test_a_weight_that_is_not_the_similar_foods_is_the_persons(
        auth_client, make, weight, similar):
    got = _add(auth_client, make("A"), measures=[_cup(weight, similarTo=similar)])
    assert got["food"]["measures"][0]["source"] == "person"


def test_an_estimate_stays_one_until_its_weight_changes(auth_client, make, monkeypatch):
    fill = _cup(_flour(auth_client), similarTo=FLOUR)
    key = _add(auth_client, make("A"), measures=[fill])["foodKey"]
    # The dataset is gone, or says something else now.
    monkeypatch.setattr(own_foods, "_similar_weight", lambda *a: None)

    def save(measure):
        return auth_client.put(f"{API}/own-foods/{key}", json={
            "name": "Renamed", "measures": [measure]}).get_json()["measures"][0]["source"]
    assert save(fill) == "similar"
    assert save({**fill, "weight": "126"}) == "person"
    assert save(fill) == "person"         # it no longer is one


# ---- editing and deleting ----

def test_editing_changes_it_for_every_product(auth_client, make):
    a, b = make("A"), make("B")
    key = _add(auth_client, a)["foodKey"]
    auth_client.put(f"{API}/products/{b}/food-identity", json={"foodKey": key})
    r = auth_client.put(f"{API}/own-foods/{key}", json={
        "name": "Korean chilli paste", "description": "Hot"})
    assert r.status_code == 200
    assert {_identity(auth_client, p)["food"]["name"] for p in (a, b)} == {"Korean chilli paste"}


def test_renaming_to_a_name_in_use_changes_nothing(auth_client, app, make):
    _add(auth_client, make("A"))
    key = _add(auth_client, make("B"), "Ssamjang")["foodKey"]
    r = auth_client.put(f"{API}/own-foods/{key}", json={"name": "GOCHUJANG"})
    assert r.status_code == 409 and r.get_json()["existing"]["name"] == "Gochujang"
    assert _foods(app) == ["Gochujang", "Ssamjang"]


def test_deleting_names_the_products_then_returns_them_to_the_queue(auth_client, app, make):
    a, b = make("Apaste"), make("Bpaste")
    key = _add(auth_client, a, measures=[_cup()])["foodKey"]
    auth_client.put(f"{API}/products/{b}/food-identity", json={"foodKey": key})
    first = auth_client.delete(f"{API}/own-foods/{key}").get_json()
    assert first == {"deleted": False, "usedBy": ["Apaste", "Bpaste"]}
    assert _foods(app) == ["Gochujang"]
    assert auth_client.delete(f"{API}/own-foods/{key}?confirm=1").get_json()["deleted"] is True
    assert _foods(app) == []
    assert {i["status"] for i in _waiting(auth_client).values()} == {"none"}
    assert set(_waiting(auth_client)) == {"Apaste", "Bpaste"}


def test_undo_cannot_bring_back_a_deleted_food(auth_client, make):
    pid = make("Paste")
    key = _add(auth_client, pid)["foodKey"]
    token = auth_client.put(f"{API}/products/{pid}/food-identity",
                            json={"foodKey": "usda:169640"}).get_json()["undo"]
    auth_client.delete(f"{API}/own-foods/{key}?confirm=1")
    r = auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=token)
    assert r.status_code == 409
    assert _identity(auth_client, pid)["food"]["name"] == "Honey"


# ---- another household ----

def _other_household(app, gid):
    with app.app_context():
        return db.session.query(User).filter(User.group_id != gid).first().group_id


def test_another_household_cannot_see_use_edit_or_delete_it(
        auth_client, second_client, app, make, gid):
    pid = make("Paste")
    key = _add(auth_client, pid, measures=[_cup()])["foodKey"]
    theirs = make("Gochujang", group=_other_household(app, gid), unit="g", quantity=500)
    identity = f"{API}/products/{theirs}/food-identity"

    assert _search(second_client, "gochujang")["items"] == []
    assert _waiting(second_client)["Gochujang"]["suggestions"] == []
    url = f"{API}/own-foods/{key}"
    assert second_client.get(url).status_code == 404
    assert second_client.put(url, json={"name": "Mine"}).status_code == 404
    assert second_client.delete(f"{url}?confirm=1").status_code == 404
    guess = second_client.put(identity, json={"foodKey": key})
    never = second_client.put(identity, json={"foodKey": "own:never"})
    assert guess.status_code == never.status_code == 400
    assert guess.get_json() == never.get_json()
    state = second_client.get(identity).get_json()["state"]
    r = second_client.post(f"{identity}/undo", json={
        "restore": {**state, "foodKey": key}, "replacing": state})
    assert r.status_code == 409
    assert second_client.get(identity).get_json()["foodKey"] == ""
    assert _foods(app) == ["Gochujang"]
    # And they can have one of the same name.
    assert _post(second_client, theirs).status_code == 201


def test_a_key_of_another_household_in_the_row_is_worth_nothing(
        auth_client, second_client, app, make, gid):
    """However it got there (a hand edit, a bad restore)."""
    key = _add(auth_client, make("Paste"), measures=[_cup("240")])["foodKey"]
    theirs = make("Stray", group=_other_household(app, gid), unit="g", quantity=500,
                  food_key=key)
    got = second_client.get(f"{API}/products/{theirs}/food-identity").get_json()
    assert (got["status"], got["food"]) == ("unknown", None)
    assert _waiting(second_client)["Stray"]["status"] == "unknown"
    assert _plan(app, theirs, 0.5, "cup") == ([], 0.5)
    lot = second_client.get(f"{API}/stock").get_json()["items"][0]
    assert lot["product"]["foodIdentity"] == {"foodKey": key, "datasetVersion": ""}
    with app.app_context():
        assert own_foods.used_by(db.session.get(OwnFood, key)) == ["Paste"]


def test_a_read_only_key_can_look_but_not_change(auth_client, app, make):
    pid = make("Paste")
    key = _add(auth_client, pid)["foodKey"]
    token = auth_client.post(f"{API}/tokens", json={
        "name": "r", "scope": "rest", "access": "read"}).get_json()["token"]
    reader = app.test_client()
    reader.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    assert reader.get(f"{API}/own-foods/{key}").status_code == 200
    assert _post(reader, pid, "Other").status_code == 403
    assert reader.put(f"{API}/own-foods/{key}", json={"name": "X"}).status_code == 403
    assert reader.delete(f"{API}/own-foods/{key}?confirm=1").status_code == 403


# ---- other readers ----

def test_stock_says_what_an_own_key_means(auth_client, make):
    pid = make("Paste")
    key = _add(auth_client, pid, measures=[_cup("1.2", unit="ml")])["foodKey"]
    lot = auth_client.get(f"{API}/stock").get_json()["items"][0]
    assert lot["product"]["foodIdentity"] == {
        "foodKey": key, "datasetVersion": "", "name": "Gochujang", "gramsPerMl": 1.2,
        "estimated": False}


@pytest.mark.parametrize("path", ["/stock", "/products", "/export"])
def test_listing_costs_the_same_however_many_own_foods(auth_client, app, make, path):
    def count():
        seen = []

        def hook(conn, cur, statement, *a):
            if "own_food" in statement:
                seen.append(statement)
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", hook)
        try:
            assert auth_client.get(API + path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", hook)
        return len(seen)
    _add(auth_client, make("P0"), "Food 0", measures=[_cup()])
    few = count()
    assert few
    for i in range(1, 6):
        _add(auth_client, make(f"P{i}"), f"Zz food {i}", measures=[_cup()])
    assert count() == few


def test_export_and_import_carry_own_foods_and_their_matches(
        auth_client, second_client, app, make, gid):
    pid = make("Paste")
    key = _add(auth_client, pid, description="Hot",
               measures=[_cup("83.5", amount="1/3")])["foodKey"]
    file = auth_client.get(f"{API}/export").get_json()
    file["ownFoods"].append({"foodKey": "own:bad", "name": "Bad", "measures": [_cup("-1")]})
    file["ownFoods"].append("nonsense")
    assert second_client.post(f"{API}/import", json=file).get_json()["imported"]["ownFoods"] == 1

    with app.app_context():
        p = db.session.query(Product).filter(Product.name == "Paste",
                                             Product.group_id != gid).one()
        moved = p.id
        assert p.food_key.startswith("own:") and p.food_key != key
    food = second_client.get(f"{API}/products/{moved}/food-identity").get_json()["food"]
    assert (food["name"], food["description"]) == ("Gochujang", "Hot")
    assert food["measures"][0]["amount"] == "1/3" and food["measures"][0]["weight"] == 83.5
    # Again: nothing doubles.
    assert second_client.post(f"{API}/import", json=file).get_json()["imported"]["ownFoods"] == 0


@pytest.mark.parametrize("file", [
    {"ownFoods": [{"name": "Gochujang"}],
     "products": [{"name": "Milk", "foodIdentity": None}, {"name": "Bread"}]},
    {"ownFoods": 5, "products": [{"name": "Milk", "foodIdentity": "x"}]},
    {"ownFoods": [{"name": "Gochujang", "foodKey": "usda:169640"}],
     "products": [{"name": "Milk", "foodIdentity": {"foodKey": "usda:169640"}}]},
    {"ownFoods": [{"name": "X", "foodKey": ["own:1"]}],
     "products": [{"name": "Milk", "foodIdentity": {"foodKey": ["own:1"]}}]},
])
def test_an_edited_import_file_matches_nothing_by_accident(auth_client, app, file):
    assert auth_client.post(f"{API}/import", json=file).status_code == 200
    with app.app_context():
        assert {p.food_key for p in db.session.query(Product)} == {""}


@pytest.mark.parametrize("ref", [None, "usda:0", "", 5])
def test_an_import_never_makes_an_estimate_look_weighed(auth_client, ref):
    """The food it was copied from can be missing from the file, or off the list."""
    entry = {"name": "Paste", "measures": [{**_cup("125"), "source": "similar"}]}
    if ref is not None:
        entry["measures"][0]["similarTo"] = ref
    auth_client.post(f"{API}/import", json={"ownFoods": [entry]})
    food = auth_client.get(f"{API}/export").get_json()["ownFoods"][0]
    assert food["measures"][0]["source"] == "similar"
    # Nor does an edit that leaves the figures alone, unless the person says it is theirs.
    url = f"{API}/own-foods/{food['foodKey']}"
    said = auth_client.put(url, json={"name": "Renamed", "measures": [_cup("125")]}).get_json()
    assert said["measures"][0]["source"] == "similar"
    said = auth_client.put(url, json={
        "name": "Renamed", "measures": [_cup("125", source="person")]}).get_json()
    assert said["measures"][0]["source"] == "person"


def test_an_import_keeps_estimates_and_works_at_the_limit(
        auth_client, second_client, app, make, gid, monkeypatch):
    _add(auth_client, make("Paste"), measures=[_cup(_flour(auth_client), similarTo=FLOUR)])
    file = auth_client.get(f"{API}/export").get_json()
    monkeypatch.setattr(own_foods, "_similar_weight", lambda *a: None)
    monkeypatch.setattr(own_foods, "PER_HOUSEHOLD", 1)
    second_client.post(f"{API}/import", json=file)
    food = second_client.get(f"{API}/export").get_json()["ownFoods"][0]
    assert food["measures"][0]["source"] == "similar"
    # A second file for the same food, with the household already at its limit.
    file["products"][0]["name"] = "Paste two"
    second_client.post(f"{API}/import", json=file)
    with app.app_context():
        p = db.session.query(Product).filter_by(name="Paste two").one()
        assert p.food_key == food["foodKey"]


def test_a_name_that_grows_when_folded_still_fits(auth_client, app, make):
    _add(auth_client, make("A"), "\u0390" * 120)
    with app.app_context():
        assert len(db.session.query(OwnFood).one().name_key) <= 255


# ---- names ----

@pytest.mark.parametrize("a, b, same", [
    ("Jalape\u00f1o", "jalapen\u0303o", True), ("Jalape\u00f1o", "JALAPENO", True),
    ("Cr\u00e8me fra\u00eeche", "creme fraiche", True),
    ("\u30ac\u30ad", "\u30ab\u30ad", False),          # a mark that makes another letter
    ("Kim chi", "Kimchi", True), ("Miso", "Mise", False)])
def test_accents_and_case_do_not_make_another_food(a, b, same):
    assert (own_foods.name_key(a) == own_foods.name_key(b)) is same


def test_an_accent_does_not_hide_a_food(auth_client, make):
    _add(auth_client, make("Paste"), "Jalapen\u0303o relish")
    make("Jalapeno relish")
    assert _search(auth_client, "jalape\u00f1o")["items"][0]["name"] == "Jalape\u00f1o relish"
    assert _waiting(auth_client)["Jalapeno relish"]["strong"] is True


def test_a_joined_emoji_stays_whole_and_a_name_is_never_invisible(auth_client, make):
    cook = "\U0001f468\u200d\U0001f373"
    assert _add(auth_client, make("A"), f"Stew {cook}")["food"]["name"] == f"Stew {cook}"
    assert _add(auth_client, make("B"), "\u200dPlain\u200d jam \u200d")["food"]["name"] == "Plain jam"
    assert _post(auth_client, make("C"), "\u200d\u200c \u200d").status_code == 400


def test_only_the_foods_a_name_contains_are_judged(app, gid, monkeypatch):
    """Judging 500 foods for each of 10 products took most of a second."""
    from app.services import food_claims, food_queue
    foods = [OwnFood(food_key=f"own:{i}", name=f"Food number {i}", group_id=gid)
             for i in range(50)] + [OwnFood(food_key="own:x", name="Gochujang", group_id=gid)]
    judged, real = [], food_claims.unmatched
    monkeypatch.setattr(food_claims, "unmatched",
                        lambda asked, on, name: judged.append(name) or real(asked, on, name))
    monkeypatch.setattr(food_queue.food_reference, "suggest", lambda text: (False, []))
    got = food_queue.suggestions_for("Hot Gochujang", "", "", "", foods)
    assert [f["name"] for f in got["suggestions"]] == ["Gochujang"] == judged
