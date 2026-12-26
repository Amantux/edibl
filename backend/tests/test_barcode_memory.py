"""What a barcode brings back (ADR-0010): only a person's own answers, only in their
household, and never a label's allergens."""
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


def test_a_new_row_is_complete_from_the_start(auth_client, app, scan, monkeypatch):
    """The savepoint that makes it can commit it, and a scan at that moment showed
    "Remembered: ." with no name."""
    from app.services import barcode_memory
    pid = scan()["product"]["id"]
    monkeypatch.setattr(barcode_memory, "_put", lambda *a: None)
    with app.app_context():
        row = barcode_memory._row(db.session.get(Product, pid), OTHER)
        assert (row.product_id, row.name) == (pid, "Beans")


def test_only_the_household_can_say_that_a_weight_fits(second_client, scan):
    pid = scan()["product"]["id"]
    assert second_client.post(f"{API}/products/{pid}/pack-weight/confirm").status_code == 404


def test_a_code_too_long_for_the_column_is_left_alone(auth_client, scan):
    long = "9" * 65
    pid = scan(code=long)["product"]["id"]
    match(auth_client, pid)
    gone(auth_client, pid)
    assert scan(code=long)["remembered"] is None


def test_an_import_brings_back_what_a_barcode_was(auth_client, kept):
    r = auth_client.post(f"{API}/import", json={"products": [
        {"name": "Imported beans", "barcode": CODE}]})
    assert r.status_code in (200, 201), r.get_json()
    pid = auth_client.get(f"{API}/products/barcode/{CODE}").get_json()["product"]["id"]
    now = identity(auth_client, pid)
    assert (now["foodKey"], now["remembered"]) == (HONEY, {"food": True, "pack": "remembered"})
