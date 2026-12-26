"""What a barcode brings back (ADR-0010): only a person's own answers, only in their
household, and never a label's allergens."""
import random
import threading

import pytest

from app.extensions import db
from app.models import Product, RememberedBarcode
from app.services import barcode as barcode_lookup

API = "/api/v1"
CODE, OTHER = "5000157024671", "5000157024999"
HONEY, GARLIC = "usda:169640", "usda:169230"
TIN = {"unit": "tin", "net": 400, "drained": 240, "weightUnit": "g"}


@pytest.fixture()
def scan(add_stock):
    def _scan(name="Beans", code=CODE, **more):
        return add_stock(name, 1, unit="tin", barcode=code, **more)
    return _scan


def identity(client, pid, suggest=""):
    return client.get(f"{API}/products/{pid}/food-identity{suggest}").get_json()


def match(client, pid, key=HONEY):
    r = client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": key})
    assert r.status_code == 200, r.get_json()


def pack(client, pid, **more):
    assert client.put(f"{API}/products/{pid}/pack-weight", json={**TIN, **more}).status_code == 200


def gone(client, pid):
    """Deleted. A product that was ever in stock cannot be yet: its history points at it.
    So that goes first."""
    with client.application.app_context():
        for table in reversed(db.metadata.sorted_tables):
            if "product_id" in table.c and table.name != "remembered_barcodes":
                db.session.execute(table.delete().where(table.c.product_id == pid))
        db.session.commit()
    assert client.delete(f"{API}/products/{pid}").status_code == 204


@pytest.fixture()
def kept(auth_client, scan):
    """A product with a barcode that was matched, weighed and then deleted."""
    pid = scan(brand="Heinz")["product"]["id"]
    match(auth_client, pid)
    pack(auth_client, pid)
    gone(auth_client, pid)
    return pid


def test_the_next_scan_brings_back_food_pack_and_item_weights(auth_client, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid, GARLIC)
    pack(auth_client, pid)
    auth_client.put(f"{API}/foods/{GARLIC}/item-weights",
                    json={"items": [{"item": "clove", "weight": 5, "weightUnit": "g"}]})
    gone(auth_client, pid)
    said = scan("Another name")
    new = said["product"]["id"]
    told = said["remembered"]
    assert (told["food"], told["noneFit"], told["packIs"]) == ("Garlic, raw", False, "remembered")
    now = identity(auth_client, new)
    assert (now["foodKey"], now["status"], now["remembered"]) == (
        GARLIC, "current", {"food": True, "pack": "remembered"})
    assert (now["packWeight"]["net"], now["packWeight"]["drained"]) == (400, 240)
    assert [i["item"] for i in now["food"]["items"]] == ["clove"]


def test_none_of_these_is_remembered(auth_client, scan):
    pid = scan()["product"]["id"]
    auth_client.post(f"{API}/products/{pid}/food-identity/dismiss")
    gone(auth_client, pid)
    said = scan()
    assert said["remembered"]["noneFit"] and said["remembered"]["food"] is None
    now = identity(auth_client, said["product"]["id"])
    assert now["dismissed"] and now["remembered"]["food"]


def test_only_this_household_remembers(auth_client, second_client, kept):
    said = second_client.post(f"{API}/stock", json={
        "name": "Beans", "quantity": 1, "unit": "tin", "barcode": CODE, "brand": "Heinz"}).get_json()
    assert said["remembered"] is None
    now = identity(second_client, said["product"]["id"], "?suggest=1")
    assert now["status"] == "none" and now["packWeight"] is None
    assert not any(f.get("before") for f in now["suggestions"])
    assert "remembered" not in second_client.get(f"{API}/products/barcode/{CODE}").get_json()
    # And adding it there changed nothing here.
    assert auth_client.get(f"{API}/products/barcode/{CODE}").get_json()["remembered"]["pack"]


@pytest.mark.parametrize("answer", ["another", "none", "cleared"])
def test_the_latest_answer_wins(auth_client, scan, kept, answer):
    pid = scan()["product"]["id"]
    url = f"{API}/products/{pid}/food-identity"
    if answer == "another":
        match(auth_client, pid, GARLIC)
    elif answer == "none":
        auth_client.post(f"{url}/dismiss")
    else:
        auth_client.delete(url)
        auth_client.put(f"{API}/products/{pid}/pack-weight", json={"unit": ""})
    now = identity(auth_client, pid)
    assert now["remembered"] == {"food": False, "pack": "" if answer == "cleared" else "remembered"}
    gone(auth_client, pid)
    now = identity(auth_client, scan()["product"]["id"])
    assert (now["foodKey"], now["dismissed"], bool(now["packWeight"])) == {
        "another": (GARLIC, False, True), "none": ("", True, True),
        "cleared": ("", False, False)}[answer]


def test_a_new_pack_weight_is_the_persons_own(auth_client, scan, kept):
    pid = scan()["product"]["id"]
    pack(auth_client, pid, net=380)
    now = identity(auth_client, pid)
    assert now["remembered"] == {"food": True, "pack": ""} and now["packWeight"]["net"] == 380


@pytest.mark.parametrize("printed, kept_weight", [
    ("400 g", True), ("405 g", True), ("0.4 kg", True), ("", True), ("6 eggs", True),
    ("200 g", False), ("0.8 kg", False)])
def test_a_label_with_another_size_drops_the_old_weight(auth_client, scan, kept, printed,
                                                        kept_weight):
    said = scan(packSize=printed)
    now = identity(auth_client, said["product"]["id"])
    assert bool(now["packWeight"]) == kept_weight == bool(now["remembered"]["pack"])
    assert said["remembered"]["packIs"] == ("remembered" if kept_weight else "otherSize")
    assert said["remembered"]["pack"]["net"] == 400        # what it was, to be said
    assert now["foodKey"] == HONEY                         # the food is the same


def test_allergens_are_read_again_and_never_remembered(auth_client, app, scan, monkeypatch):
    from app.services.food_reference import allergens_from_declarations
    with app.app_context():
        label = allergens_from_declarations(["en:milk"], [], source_id=CODE)
    pid = scan(allergens=label, nutrition={"servingSize": "30 g"})["product"]["id"]
    match(auth_client, pid)
    with app.app_context():
        assert db.session.get(Product, pid).label_allergens
    gone(auth_client, pid)
    seen = auth_client.get(f"{API}/products/barcode/{CODE}").get_json()
    assert "allergens" not in seen["suggestion"] and "nutrition" not in seen["suggestion"]
    new = scan()["product"]["id"]
    with app.app_context():
        p = db.session.get(Product, new)
        assert (p.label_allergens, p.allergen_ruleset_version, p.nutrition) == (None, "", None)
        assert not [c for c in RememberedBarcode.__table__.columns.keys()
                    if "allergen" in c or "nutrition" in c]
    # With a lookup, the label's own verdicts are used.
    gone(auth_client, new)
    monkeypatch.setattr(barcode_lookup, "lookup_barcode", lambda code: {
        "name": "Beanz", "brand": "Heinz", "source": "openfoodfacts", "allergens": label})
    seen = auth_client.get(f"{API}/products/barcode/{CODE}").get_json()
    assert seen["suggestion"]["name"] == "Beanz" and seen["suggestion"]["allergens"] == label
    assert seen["remembered"]["food"]


def test_a_scan_knows_a_deleted_product_without_a_lookup(auth_client, kept):
    seen = auth_client.get(f"{API}/products/barcode/{CODE}").get_json()
    assert seen["found"] is False
    assert seen["suggestion"] == {"name": "Beans", "brand": "Heinz", "barcode": CODE,
                                  "source": "remembered"}
    assert seen["remembered"]["food"] == "Honey" and seen["remembered"]["pack"]["net"] == 400


@pytest.mark.parametrize("by", ["fits", "changed"])
def test_another_barcode_is_learned_and_its_weight_questioned_until_answered(
        auth_client, scan, by):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    pack(auth_client, pid)
    said = scan(code=OTHER)
    assert said["product"]["id"] == pid
    assert (said["remembered"]["packIs"], said["remembered"]["food"]) == ("otherBarcode", None)
    seen = auth_client.get(f"{API}/products/barcode/{OTHER}").get_json()
    assert seen["found"] and seen["product"]["id"] == pid
    assert scan(code=OTHER)["remembered"] is None
    # The message is said once; the details ask until somebody answers.
    assert identity(auth_client, pid)["remembered"] == {"food": False, "pack": "otherBarcode"}
    if by == "fits":
        assert auth_client.post(f"{API}/products/{pid}/pack-weight/confirm").status_code == 200
    else:
        pack(auth_client, pid, net=380)
    now = identity(auth_client, pid)
    assert now["remembered"] == {"food": False, "pack": ""}
    assert now["packWeight"]["net"] == (400 if by == "fits" else 380)
    gone(auth_client, pid)                      # its food is, the other pack's weight is not
    now = identity(auth_client, scan("Small beans", OTHER)["product"]["id"])
    assert (now["foodKey"], now["packWeight"]) == (HONEY, None)


def test_the_same_size_on_another_barcode_is_not_questioned(auth_client, scan):
    pack(auth_client, scan()["product"]["id"])
    assert scan(code=OTHER, packSize="400 g")["remembered"] is None


def test_a_barcode_that_becomes_another_product_brings_nothing_along(auth_client, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    pack(auth_client, pid)
    scan(code=OTHER)
    said = scan("Tomatoes", OTHER)
    assert said["product"]["id"] != pid and said["remembered"] is None
    assert identity(auth_client, said["product"]["id"])["packWeight"] is None
    assert identity(auth_client, pid)["remembered"]["pack"] == ""      # nothing left to ask
    assert identity(auth_client, said["product"]["id"])["status"] == "none"
    assert auth_client.get(f"{API}/products/barcode/{OTHER}").get_json()["product"]["name"] == "Tomatoes"


def test_a_products_own_answer_is_not_overwritten(auth_client, scan, add_stock, kept):
    pid = add_stock("Garlic beans", 1, unit="tin")["product"]["id"]      # no barcode yet
    match(auth_client, pid, GARLIC)
    said = scan("Garlic beans")
    assert said["product"]["id"] == pid
    now = identity(auth_client, pid)
    assert (now["foodKey"], now["remembered"]) == (GARLIC, {"food": False, "pack": "remembered"})


def test_a_food_of_ones_own_that_was_deleted_is_not_brought_back(auth_client, scan):
    pid = scan()["product"]["id"]
    key = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                           json={"name": "Gochujang"}).get_json()["foodKey"]
    gone(auth_client, pid)
    assert identity(auth_client, scan()["product"]["id"])["food"]["name"] == "Gochujang"
    gone(auth_client, auth_client.get(f"{API}/products/barcode/{CODE}").get_json()["product"]["id"])
    assert auth_client.delete(f"{API}/own-foods/{key}?confirm=1").status_code == 200
    said = scan()
    assert said["remembered"] is None
    assert identity(auth_client, said["product"]["id"])["status"] == "none"


def test_an_old_dataset_version_is_brought_back_as_stale(auth_client, app, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    with app.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    gone(auth_client, pid)
    assert identity(auth_client, scan()["product"]["id"])["status"] == "stale"


@pytest.mark.parametrize("name, brand, offered", [
    ("Heinz Runny 200 g", "Heinz", True), ("heinz runny", "HEINZ", True),
    ("Runny 200 g", "Branston", False), ("Heinz Thick 400 g", "Heinz", False)])
@pytest.mark.parametrize("deleted", [False, True])
def test_another_size_is_offered_the_food_chosen_before(auth_client, scan, name, brand, offered,
                                                        deleted):
    pid = scan("Heinz Runny 400 g", brand="Heinz")["product"]["id"]
    match(auth_client, pid)
    if deleted:
        gone(auth_client, pid)
    said = scan(name, OTHER, brand=brand)
    assert said["remembered"] is None                        # offered, never applied
    new = said["product"]["id"]
    now = identity(auth_client, new, "?suggest=1")
    [card] = [c for c in auth_client.get(f"{API}/products/food-queue?limit=20").get_json()["items"]
              if c["product"]["id"] == new]
    assert now["status"] == "none"
    for suggestions in (now["suggestions"], card["suggestions"]):
        assert [f["foodKey"] for f in suggestions if f.get("before")] == [HONEY] * offered
        assert not offered or suggestions[0]["before"] == "Heinz Runny 400 g"


def test_a_food_from_an_older_list_is_not_offered(auth_client, app, scan):
    pid = scan("Heinz Runny 400 g", brand="Heinz")["product"]["id"]
    match(auth_client, pid)
    with app.app_context():
        db.session.get(Product, pid).food_key_dataset_version = "older"
        db.session.commit()
    new = scan("Heinz Runny 200 g", OTHER, brand="Heinz")["product"]["id"]
    assert not any(f.get("before") for f in identity(auth_client, new, "?suggest=1")["suggestions"])


def test_a_barcode_that_another_product_has_is_refused_by_name(auth_client, second_client, scan):
    pid = scan()["product"]["id"]
    new = auth_client.post(f"{API}/products", json={"name": "Peas"}).get_json()["id"]
    for r in (auth_client.put(f"{API}/products/{new}", json={"barcode": CODE, "name": "Peas 2"}),
              auth_client.post(f"{API}/products", json={"name": "More", "barcode": CODE})):
        assert r.status_code == 409
        assert r.get_json() == {"error": "“Beans” already has this barcode.",
                                "product": {"id": pid, "name": "Beans"}}
    assert auth_client.get(f"{API}/products/{new}").get_json()["name"] == "Peas"
    # Its own barcode again, none at all, and another household's are all fine.
    assert auth_client.put(f"{API}/products/{pid}", json={"barcode": CODE}).status_code == 200
    assert auth_client.put(f"{API}/products/{new}", json={"barcode": ""}).status_code == 200
    r = second_client.post(f"{API}/products", json={"name": "Theirs", "barcode": CODE})
    assert r.status_code == 201


def test_only_the_household_can_say_that_a_weight_fits(second_client, scan):
    pid = scan()["product"]["id"]
    assert second_client.post(f"{API}/products/{pid}/pack-weight/confirm").status_code == 404


def test_an_import_brings_back_what_a_barcode_was(auth_client, kept):
    r = auth_client.post(f"{API}/import", json={"products": [
        {"name": "Imported beans", "barcode": CODE}]})
    assert r.status_code in (200, 201), r.get_json()
    pid = auth_client.get(f"{API}/products/barcode/{CODE}").get_json()["product"]["id"]
    now = identity(auth_client, pid)
    assert (now["foodKey"], now["remembered"]) == (HONEY, {"food": True, "pack": "remembered"})


# ---- one product, several packs, each with its own label ----

@pytest.fixture()
def label(app):
    from app.services.food_reference import allergens_from_declarations

    def _label(*contains, code=CODE, traces=()):
        with app.app_context():
            return allergens_from_declarations([f"en:{c}" for c in contains],
                                               [f"en:{t}" for t in traces], source_id=code)
    return _label


@pytest.fixture()
def looks_up(app, monkeypatch):
    """What Open Food Facts has: {code: suggestion}. Everything else is not there."""
    known, asked = {}, []
    monkeypatch.setattr(barcode_lookup, "lookup_barcode",
                        lambda code: asked.append(code) or known.get(code))
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)
    known["asked"] = asked
    return known


def says(block, name):
    return next(v["state"] for v in block["verdicts"] if name in v["label"].lower())


def seen_at(client, code):
    return client.get(f"{API}/products/barcode/{code}").get_json()


def product(client, pid):
    return client.get(f"{API}/products/{pid}").get_json()


def test_a_scan_of_another_pack_tells_that_packs_label_only(auth_client, scan, label, looks_up):
    pid = scan(allergens=label("soybeans"), nutrition={"per100": {"kcal": 1}})["product"]["id"]
    scan(code=OTHER)
    # Nobody has its label: not read, whatever the first pack says.
    seen = seen_at(auth_client, OTHER)
    assert (seen["product"]["id"], seen["product"]["allergens"], seen["product"]["nutrition"]) == (
        pid, None, None)
    looks_up[OTHER] = {"name": "Beans", "packSize": "800 g", "nutrition": {"per100": {"kcal": 2}},
                       "allergens": label("milk", code=OTHER)}
    seen = seen_at(auth_client, OTHER)
    block = seen["product"]["allergens"]
    assert (says(block, "milk"), says(block, "soy")) == ("contains", "unknown")
    assert seen["product"]["nutrition"] == {"per100": {"kcal": 2}}
    assert seen["label"] == {k: looks_up[OTHER][k] for k in ("packSize", "allergens", "nutrition")}
    # Its own barcode still answers from the product, without a lookup.
    looks_up["asked"].clear()
    assert says(seen_at(auth_client, CODE)["product"]["allergens"], "soy") == "contains"
    assert looks_up["asked"] == []


def test_the_product_shows_the_worst_of_its_packs(auth_client, scan, label):
    pid = scan(allergens=label("soybeans", traces=["peanuts"]),
               nutrition={"per100": {"kcal": 1}})["product"]["id"]
    block = product(auth_client, pid)["allergens"]
    assert (block["labelsRead"], block["unreadPacks"]) == (1, 0)
    scan(code=OTHER)
    block = product(auth_client, pid)["allergens"]
    assert (block["labelsRead"], block["unreadPacks"], says(block, "milk")) == (1, 1, "unknown")
    scan(code=OTHER, allergens=label("milk", "peanuts", code=OTHER),
         nutrition={"per100": {"kcal": 2}})
    out = product(auth_client, pid)
    block = out["allergens"]
    assert [says(block, a) for a in ("soy", "milk", "peanut", "egg")] == [
        "contains", "contains", "contains", "unknown"]
    assert (block["labelsRead"], block["unreadPacks"]) == (2, 0)
    assert block["declaresNothing"] is False
    assert out["nutrition"] == {"per100": {"kcal": 1}}         # one pack's, never mixed
    # The other pack's label alone, read earlier, when it cannot be looked up now.
    block = seen_at(auth_client, OTHER)["product"]["allergens"]
    assert (says(block, "milk"), says(block, "soy")) == ("contains", "unknown")


def test_the_worst_does_not_depend_on_which_came_first(auth_client, scan, label):
    pid = scan(allergens=label("milk"))["product"]["id"]
    scan(code=OTHER, allergens=label(code=OTHER, traces=["milk"]))
    assert says(product(auth_client, pid)["allergens"], "milk") == "contains"


def test_a_second_label_does_not_pass_for_the_first(auth_client, scan, label):
    pid = scan()["product"]["id"]
    scan(code=OTHER, allergens=label("milk", code=OTHER), nutrition={"per100": {"kcal": 2}})
    out = product(auth_client, pid)
    assert (out["allergens"]["labelsRead"], out["allergens"]["unreadPacks"]) == (1, 1)
    assert says(out["allergens"], "milk") == "contains" and out["nutrition"] is None
    scan(allergens=label("soybeans"))                          # the first is read after all
    block = product(auth_client, pid)["allergens"]
    assert (says(block, "soy"), says(block, "milk"), block["unreadPacks"]) == (
        "contains", "contains", 0)


def test_the_background_job_reads_every_packs_label(auth_client, app, scan, label, looks_up):
    from app.services.jobs import _backfill_from_barcode
    pid = scan()["product"]["id"]
    scan(code=OTHER)
    scan(code="5000157024500")
    looks_up[CODE] = {"allergens": label("soybeans")}
    looks_up[OTHER] = {"allergens": label("milk", code=OTHER)}
    with app.app_context():
        gid = db.session.get(Product, pid).group_id
        assert _backfill_from_barcode(gid) == (0, 2)
        looks_up["asked"].clear()
        assert _backfill_from_barcode(gid) == (0, 0) and looks_up["asked"] == []
    block = product(auth_client, pid)["allergens"]
    assert (says(block, "soy"), says(block, "milk")) == ("contains", "contains")
    assert (block["labelsRead"], block["unreadPacks"]) == (2, 1)      # one has no label


def test_a_pack_that_becomes_another_product_takes_its_label_along(auth_client, scan, label):
    pid = scan(allergens=label("soybeans"))["product"]["id"]
    scan(code=OTHER, allergens=label("milk", code=OTHER))
    new = scan("Creamed beans", OTHER, allergens=label("milk", code=OTHER))["product"]["id"]
    assert says(product(auth_client, pid)["allergens"], "milk") == "unknown"
    assert says(product(auth_client, new)["allergens"], "milk") == "contains"


def test_another_barcode_for_a_product_does_not_hide_the_old_label(auth_client, scan, label):
    pid = scan(allergens=label("soybeans"), nutrition={"per100": {"kcal": 1}})["product"]["id"]
    auth_client.put(f"{API}/products/{pid}", json={"barcode": OTHER})
    out = product(auth_client, pid)
    assert says(out["allergens"], "soy") == "contains" and out["allergens"]["unreadPacks"] == 1
    assert out["nutrition"] is None
    scan(code=OTHER, allergens=label("milk", code=OTHER))
    block = product(auth_client, pid)["allergens"]
    assert (says(block, "soy"), says(block, "milk"), block["unreadPacks"]) == (
        "contains", "contains", 0)


# ---- an open question is an estimate ----

def test_a_weight_in_question_is_an_estimate_everywhere(auth_client, scan):
    pid = scan()["product"]["id"]
    pack(auth_client, pid)

    def estimates():
        out = product(auth_client, pid)
        [lot, *_] = auth_client.get(f"{API}/stock").get_json()["items"]
        used = auth_client.post(f"{API}/stock/consume", json={
            "productId": pid, "quantity": 24, "unit": "g"}).get_json()
        plan = auth_client.post(f"{API}/plan/cook", json={
            "ingredients": [{"name": "Beans", "quantity": 24, "unit": "g"}]}).get_json()
        cooked = next(v for v in plan.values() if isinstance(v, list) and v)[0]
        return {out["unitWeights"][0]["estimated"], lot["product"]["unitWeights"][0]["estimated"],
                bool(out["packWeight"].get("unsure")), used["estimated"], cooked["estimated"]}
    assert estimates() == {False}
    scan(code=OTHER)
    assert estimates() == {True}
    auth_client.post(f"{API}/products/{pid}/pack-weight/confirm")
    assert estimates() == {False}


def test_a_label_with_another_size_is_said_and_the_same_one_is_not(auth_client, scan):
    pack(auth_client, scan()["product"]["id"])
    told = scan(code=OTHER, packSize="800 g")["remembered"]
    assert (told["packIs"], told["label"], told["pack"]["net"]) == ("otherBarcode", "800 g", 400)
    told = scan(code="5000157024500")["remembered"]
    assert (told["packIs"], told["label"]) == ("otherBarcode", None)


# ---- all or nothing ----

@pytest.mark.parametrize("name, code", [("Beans", OTHER), ("Peas", "5000157024500")])
def test_a_refused_add_keeps_nothing(auth_client, app, scan, name, code):
    pack(auth_client, scan()["product"]["id"])
    r = auth_client.post(f"{API}/stock", json={"name": name, "barcode": code, "unit": "tin",
                                               "locationId": "nowhere"})
    assert r.status_code == 422
    with app.app_context():
        assert db.session.query(RememberedBarcode).count() == 0
        assert [p.name for p in db.session.query(Product)] == ["Beans"]
    if name == "Beans":
        assert scan(code=OTHER)["remembered"]["packIs"] == "otherBarcode"      # still asked


def test_another_product_under_the_code_does_not_take_the_other_barcodes(auth_client, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    scan(code=OTHER)
    gone(auth_client, pid)
    scan("Cheese")
    assert seen_at(auth_client, OTHER)["found"] is False
    assert identity(auth_client, scan(code=OTHER)["product"]["id"])["foodKey"] == HONEY


def test_other_barcodes_stay_in_their_household(auth_client, second_client, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    scan(code=OTHER)
    gone(auth_client, pid)
    body = {"name": "Beans", "quantity": 1, "unit": "tin"}
    theirs = second_client.post(f"{API}/stock", json={**body, "barcode": CODE}).get_json()
    second_client.post(f"{API}/stock", json={**body, "barcode": "5000157024500"})
    gone(second_client, theirs["product"]["id"])
    second_client.post(f"{API}/stock", json={**body, "barcode": CODE})
    assert seen_at(auth_client, OTHER)["found"] is False
    assert identity(auth_client, scan(code=OTHER)["product"]["id"])["foodKey"] == HONEY


def test_a_cleared_food_does_not_come_back_through_another_barcode(auth_client, app, scan):
    pid = scan()["product"]["id"]
    match(auth_client, pid)
    pack(auth_client, pid)
    scan(code=OTHER)
    gone(auth_client, pid)
    pid = scan()["product"]["id"]                              # back, with its food
    assert identity(auth_client, pid)["foodKey"] == HONEY
    assert seen_at(auth_client, OTHER)["product"]["id"] == pid
    assert identity(auth_client, pid)["remembered"]["pack"] == "otherBarcode"
    with app.app_context():                                    # only one row holds the food
        assert [r.barcode for r in db.session.query(RememberedBarcode) if r.food_key] == [CODE]
    auth_client.delete(f"{API}/products/{pid}/food-identity")
    gone(auth_client, pid)
    for code in (OTHER, CODE):
        said = scan("Beans", code)
        assert identity(auth_client, said["product"]["id"])["status"] == "none"
        gone(auth_client, said["product"]["id"])


def test_an_import_leaves_out_a_product_whose_barcode_is_in_use(auth_client, app, scan):
    scan()
    r = auth_client.post(f"{API}/import", json={
        "products": [{"name": "Tomatoes", "barcode": f" {CODE} "}, {"name": "Peas", "barcode": [1]},
                     {"name": "Rice", "barcode": OTHER}, {"name": "Rice 2", "barcode": OTHER}],
        "stock": [{"product": {"name": "Tomatoes"}, "quantity": 2},
                  {"product": {"name": "Rice"}, "quantity": 1}]})
    assert r.status_code in (200, 201), r.get_json()
    out = [(s["kind"], s["name"], s["reason"]) for s in r.get_json()["skipped"]]
    taken = "“Beans” already has this barcode."
    assert out == [("product", "Tomatoes", taken),
                   ("product", "Peas", "The barcode has to be text."),
                   ("product", "Rice 2", "“Rice” already has this barcode."),
                   ("stock", "Tomatoes", taken)]
    with app.app_context():
        assert {p.name for p in db.session.query(Product)} == {"Beans", "Rice"}


def test_a_barcode_is_cleaned_on_every_way_in(auth_client, scan):
    pid = scan(code=f" {CODE}\t")["product"]["id"]
    assert product(auth_client, pid)["barcode"] == CODE
    new = auth_client.post(f"{API}/products", json={"name": "Peas"}).get_json()["id"]
    spaced = f" {CODE[:4]} {CODE[4:]} "
    assert auth_client.post(f"{API}/products", json={"name": "P", "barcode": spaced}).status_code == 409
    assert auth_client.put(f"{API}/products/{new}", json={"barcode": spaced}).status_code == 409
    assert seen_at(auth_client, spaced)["found"]
    assert scan("Other name", int(CODE))["product"]["id"] == pid
    for bad in ([CODE], {"a": 1}, True, 1.5, "9" * 65, "1\x00"):
        for r in (auth_client.post(f"{API}/products", json={"name": "P", "barcode": bad}),
                  auth_client.put(f"{API}/products/{new}", json={"barcode": bad}),
                  auth_client.post(f"{API}/stock", json={"name": "P", "barcode": bad}),
                  auth_client.post(f"{API}/stock/bulk", json={"items": [
                      {"name": "Fine"}, {"name": "P", "barcode": bad}]})):
            assert r.status_code == 400 and "barcode" in r.get_json()["error"], (bad, r.get_json())
    assert {p["name"] for p in auth_client.get(f"{API}/products").get_json()} == {"Beans", "Peas"}


@pytest.mark.parametrize("code, shop", [
    ("2001234567893", True), ("2912345000000", True), ("0212345678901", True),
    ("0412345678901", True), ("212345678901", True), ("412345678901", True),
    ("0000000123457", True), ("20123451", True), ("02345673", False), ("02212345678901", True),
    ("4000000000011", False), ("5000157024671", False), ("012345678905", False),
    ("312345678901", False), ("0712345678901", False), ("30123457", False),
    ("04252614", False), ("", False), ("12345", False), ("2123456789", False), ("ABC", False), ("X0012345", False)])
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


HAM, HAM_2 = "2001234567893", "2001234599992"          # the same ham, another price


@pytest.fixture()
def asks_out(app, monkeypatch, label):
    """Every service a barcode is looked up with, answering for any number."""
    asked = []
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)
    for name in ("_from_off", "_from_product_db", "_from_web_search"):
        monkeypatch.setattr(barcode_lookup, name, lambda code, *a, name=name: asked.append(
            (name, code)) or {"name": "Another shop's soap", "nutrition": {"per100": {"kcal": 9}},
                              "allergens": label(code=code)})
    return asked


def test_a_shops_own_number_is_never_looked_up(auth_client, app, scan, label, asks_out):
    from app.services import food_lookup
    from app.services.jobs import _backfill_from_barcode
    seen = seen_at(auth_client, HAM)                           # a scan, and the form
    assert (seen["found"], seen["shopMade"], "suggestion" in seen) == (False, True, False)
    pid = scan("Ham", HAM)["product"]["id"]
    scan("Ham", HAM_2, allergens=label(code=HAM_2))            # not even when it is sent
    with app.app_context():
        _backfill_from_barcode(db.session.get(Product, pid).group_id)
        food_lookup._packet(food_lookup._Proposal("Ham"), {"barcode": HAM}, None)
    assert asks_out == []
    out = product(auth_client, pid)
    assert out["allergens"] is None and out["nutrition"] is None
    # An ordinary number is still asked about.
    assert seen_at(auth_client, OTHER)["suggestion"] and asks_out


def test_a_label_kept_under_a_shops_number_does_not_count(auth_client, scan, label):
    """That number is on another pack next week, whoever gave the label."""
    pid = scan(allergens=label("soybeans"))["product"]["id"]
    scan(code=HAM, allergens=label("milk", code=OTHER))
    block = product(auth_client, pid)["allergens"]
    assert says(block, "milk") != "contains" and (block["labelsRead"], block["unreadPacks"]) == (1, 1)


@pytest.mark.parametrize("now", [HAM, OTHER])          # or after it got an ordinary number
def test_what_was_looked_up_for_a_shops_number_before_is_not_shown(auth_client, app, scan, label, now):
    from app.services import allergens
    pid = scan("Ham", HAM)["product"]["id"]
    with app.app_context():
        p = db.session.get(Product, pid)
        p.label_allergens, p.allergen_source = allergens.compact(label(code=HAM)), "openfoodfacts"
        p.barcode = now
        db.session.commit()
    assert product(auth_client, pid)["allergens"] is None      # not "declares no allergens"


def test_a_shops_pack_leaves_a_mark_without_its_number(auth_client, app, scan, label):
    pid = scan(allergens=label("soybeans"))["product"]["id"]
    assert product(auth_client, pid)["shopPack"] is False
    pack(auth_client, pid)
    said = scan(code=HAM)
    assert said["product"]["id"] == pid and said["remembered"]["packIs"] == "otherBarcode"
    out = product(auth_client, pid)
    assert (out["allergens"]["unreadPacks"], out["unitWeights"][0]["estimated"]) == (1, True)
    assert out["packWeight"]["unsure"] and out["packCount"] == 2 and out["shopPack"]
    assert identity(auth_client, pid)["remembered"]["pack"] == "otherBarcode"
    # A label of the same size does not answer for the pack before it.
    scan(code=HAM_2, packSize="400 g")
    assert product(auth_client, pid)["packWeight"]["unsure"]
    auth_client.post(f"{API}/products/{pid}/pack-weight/confirm")
    out = product(auth_client, pid)
    assert (out["unitWeights"][0]["estimated"], out["allergens"]["unreadPacks"]) == (False, 1)
    assert scan(code=HAM_2)["remembered"]["packIs"] == "otherBarcode"     # it may be another
    assert product(auth_client, pid)["packWeight"]["unsure"]
    with app.app_context():
        kept = [r.barcode for r in db.session.query(RememberedBarcode)]
        assert len(kept) == 1 and "2001234" not in kept[0]
    assert seen_at(auth_client, HAM)["found"] is False         # the number says nothing


def test_a_shops_own_number_is_not_remembered(auth_client, app, scan):
    pid = scan("Ham", HAM)["product"]["id"]
    match(auth_client, pid)
    pack(auth_client, pid)
    scan("Ham", HAM_2)
    gone(auth_client, pid)
    with app.app_context():
        assert db.session.query(RememberedBarcode).count() == 0
    assert identity(auth_client, scan("Cheese", HAM)["product"]["id"])["status"] == "none"


# ---- a slow lookup, and a barcode that changes ----

def meanwhile(work):
    """In a thread: a request made in this one would share the job's session."""
    said = []
    thread = threading.Thread(target=lambda: said.append(work()))
    thread.start()
    thread.join()
    return said[0]

@pytest.mark.parametrize("asked", [CODE, OTHER])
def test_a_label_saved_during_the_lookup_is_kept(auth_client, app, scan, label, monkeypatch, asked):
    from app.services.jobs import _backfill_from_barcode
    third = "5000157024500"
    milk, eggs = label("milk", code=third), label("eggs", code=asked)
    pid = scan()["product"]["id"]
    scan(code=OTHER)
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)

    def slow(code):
        if code == asked:                                      # somebody adds two packs meanwhile
            for pack_code, block in ((third, milk), (asked, eggs)):
                body = {"name": "Beans", "barcode": pack_code, "allergens": block}
                assert meanwhile(lambda b=body: auth_client.post(
                    f"{API}/stock", json=b).status_code) == 201
        return {"allergens": label("soybeans", code=code)}
    monkeypatch.setattr(barcode_lookup, "lookup_barcode", slow)
    with app.app_context():
        _backfill_from_barcode(db.session.get(Product, pid).group_id)
    block = product(auth_client, pid)["allergens"]
    assert [says(block, a) for a in ("milk", "egg", "soy")] == ["contains"] * 3
    assert (block["labelsRead"], block["unreadPacks"]) == (3, 0)


@pytest.mark.parametrize("by", ["productId", "barcode", "name"])
def test_a_label_saved_during_another_save_is_kept(auth_client, scan, label, monkeypatch, by):
    """The other half: a save must not write back what it read before the job's commit."""
    from app.api import stock
    pid = scan()["product"]["id"]
    scan(code=OTHER)
    real, first = stock._for_label, [True]

    def and_meanwhile(p, data):
        if first:
            first.clear()
            meanwhile(lambda: scan(code=OTHER, allergens=label("milk", code=OTHER)))
        return real(p, data)
    monkeypatch.setattr(stock, "_for_label", and_meanwhile)
    body = {"productId": {"productId": pid, "barcode": CODE}, "barcode": {"name": "x", "barcode": CODE},
            "name": {"name": "Beans"}}[by]
    r = auth_client.post(f"{API}/stock", json={**body, "quantity": 1,
                                               "allergens": label("soybeans", code=CODE)})
    assert r.status_code == 201 and not first
    block = product(auth_client, pid)["allergens"]
    assert [says(block, a) for a in ("milk", "soy")] == ["contains"] * 2
    assert block["unreadPacks"] == 0


@pytest.mark.parametrize("asked", [CODE, OTHER])
def test_a_pack_that_moved_during_the_lookup_gets_nothing(auth_client, app, scan, label,
                                                          monkeypatch, asked):
    from app.services.jobs import _backfill_from_barcode
    pid = scan()["product"]["id"]
    scan(code=OTHER)
    monkeypatch.setitem(app.config, "BARCODE_LOOKUP", True)

    def slow(code):
        if code != asked:
            return None
        if code == CODE:
            meanwhile(lambda: auth_client.put(f"{API}/products/{pid}",
                                              json={"barcode": "5000157024500"}))
        else:
            meanwhile(lambda: scan("Creamed beans", OTHER))
        return {"allergens": label("milk", code=code), "nutrition": {"per100": {"kcal": 1}}}
    monkeypatch.setattr(barcode_lookup, "lookup_barcode", slow)
    with app.app_context():
        _backfill_from_barcode(db.session.get(Product, pid).group_id)
    out = product(auth_client, pid)
    assert out["allergens"] is None and out["nutrition"] is None


def test_the_product_is_locked_while_a_label_is_added(app):
    from sqlalchemy.dialects import postgresql
    with app.app_context():
        sql = str(db.session.query(Product).with_for_update().statement.compile(
            dialect=postgresql.dialect()))
    assert sql.rstrip().endswith("FOR UPDATE") and " JOIN " not in sql      # refused on one


@pytest.mark.parametrize("before", [CODE, ""])
def test_an_old_label_does_not_pass_for_a_new_barcodes(auth_client, app, scan, label, before):
    """Stored before labels said which barcode they were read for."""
    from app.services import allergens
    pid = scan(code=before)["product"]["id"]
    with app.app_context():
        p = db.session.get(Product, pid)
        p.label_allergens, p.allergen_source = allergens.compact(label("soybeans")), "openfoodfacts"
        db.session.commit()
    if before:
        auth_client.put(f"{API}/products/{pid}", json={"barcode": OTHER})
    else:
        scan(code=OTHER)
    block = product(auth_client, pid)["allergens"]
    assert (says(block, "soy"), block["unreadPacks"]) == ("contains", 1)
    scan(code=OTHER, allergens=label("milk", code=OTHER))
    block = product(auth_client, pid)["allergens"]
    assert (says(block, "soy"), says(block, "milk")) == ("contains", "contains")
    assert (block["labelsRead"], block["unreadPacks"]) == (2, 0)


def test_a_barcode_added_to_a_chosen_product_is_remembered(auth_client, scan, label):
    pid = scan(allergens=label("soybeans"))["product"]["id"]
    pack(auth_client, pid)

    def add(code):
        return auth_client.post(f"{API}/stock", json={
            "productId": pid, "quantity": 1, "unit": "tin", "barcode": code}).get_json()
    said = add(OTHER)
    assert said["product"]["id"] == pid and said["remembered"]["packIs"] == "otherBarcode"
    assert product(auth_client, pid)["allergens"]["unreadPacks"] == 1
    assert seen_at(auth_client, OTHER)["product"]["id"] == pid
    # Another product's own barcode stays its own.
    peas = scan("Peas", "5000157024500")["product"]["id"]
    assert add("5000157024500")["remembered"] is None
    assert seen_at(auth_client, "5000157024500")["product"]["id"] == peas
    assert product(auth_client, pid)["packCount"] == 2


def test_a_deleted_own_food_is_not_called_remembered(auth_client, scan):
    pid = scan()["product"]["id"]
    key = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                           json={"name": "Gochujang"}).get_json()["foodKey"]
    gone(auth_client, pid)
    pid = scan()["product"]["id"]
    assert identity(auth_client, pid)["remembered"]["food"]
    auth_client.delete(f"{API}/own-foods/{key}?confirm=1")
    assert identity(auth_client, pid)["remembered"]["food"] is False


def test_a_bulk_add_says_what_it_remembered_once(auth_client, kept):
    r = auth_client.post(f"{API}/stock/bulk", json={"items": [
        {"name": "Beans", "barcode": CODE}, {"name": "Beans", "barcode": CODE}, {"name": "Rice"}]})
    out = r.get_json()
    assert out["created"] == 3
    assert [(t["name"], t["food"], t["packIs"]) for t in out["remembered"]] == [
        ("Beans", "Honey", "remembered")]
