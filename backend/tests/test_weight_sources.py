"""A weight accepted from "Look it up": an estimate that says where it was read."""
import pytest

from app.models import FoodItemWeight

API = "/api/v1"
GARLIC = "usda:169230"
PAGE = {"title": "Sunita Tahini 280g", "url": "https://shop.example/tahini",
        "quote": "Serving size 1 tbsp (15 g)", "caution": ["sources disagree"]}
OTHER = {**PAGE, "title": "Another shop", "url": None}


def cup(weight=15, **more):
    return {"kind": "volume", "amount": "1", "unit": "tbsp", "weight": weight,
            "weightUnit": "g", **more}


def clove(weight=5, **more):
    return {"item": "clove", "weight": weight, "weightUnit": "g", **more}


@pytest.fixture
def own(auth_client, add_stock):
    """A food of the household's own with these weights. Returns (its url, product id)."""
    def _own(**body):
        pid = add_stock("Tahini", 500, unit="g")["product"]["id"]
        now = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["state"]
        r = auth_client.post(f"{API}/products/{pid}/food-identity/own",
                             json={"name": "Tahini", "expected": now, **body})
        assert r.status_code in (200, 201), r.get_json()
        key = auth_client.get(f"{API}/products/{pid}/food-identity").get_json()["foodKey"]
        return f"{API}/own-foods/{key}", pid
    return _own


def use(client, pid, quantity, unit):
    said = client.post(f"{API}/stock/consume", json={
        "productId": pid, "quantity": quantity, "unit": unit}).get_json()
    return {**said, "taken": sum(d["amount"] for d in said["draws"])}


def save(client, url, **body):
    r = client.put(url, json={"name": "Tahini", **body})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_a_found_spoonful_is_an_estimate_with_its_source(auth_client, own):
    url, pid = own(measures=[cup(source="found", found=PAGE)])
    [m] = auth_client.get(url).get_json()["measures"]
    assert (m["source"], m["found"]) == ("found", PAGE)
    said = use(auth_client, pid, 2, "tbsp")
    assert (said["taken"], said["estimated"]) == (30, True)


def test_a_found_spoonful_stays_found_until_the_person_types_their_own(auth_client, own):
    url, pid = own(measures=[cup(source="found", found=PAGE)])
    # The same figures without a word about their source, as an older screen sends them.
    [m] = save(auth_client, url, measures=[cup()])["measures"]
    assert (m["source"], m["found"]) == ("found", PAGE)
    [m] = save(auth_client, url, measures=[cup(source="found", found=OTHER)])["measures"]
    assert m["found"] == OTHER
    for typed in (cup(source="person"), cup(16)):
        save(auth_client, url, measures=[cup(source="found", found=PAGE)])
        [m] = save(auth_client, url, measures=[typed])["measures"]
        assert m["source"] == "person" and "found" not in m
        assert use(auth_client, pid, 1, "tbsp")["estimated"] is False


def test_a_found_clove_is_an_estimate_with_its_source(auth_client, add_stock, app):
    pid = add_stock("Garlic", 100, unit="g")["product"]["id"]
    auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": GARLIC})
    url = f"{API}/foods/{GARLIC}/item-weights"

    def weigh(**change):
        r = auth_client.put(url, json={"items": [clove(**change)]})
        assert r.status_code == 200, r.get_json()
        return r.get_json()["items"][0]
    assert weigh(source="found", found=PAGE)["found"] == PAGE
    said = use(auth_client, pid, 2, "cloves")
    assert (said["taken"], said["estimated"]) == (10, True)
    assert weigh()["found"] == PAGE                 # sent again without its source
    mine = weigh(source="person")
    assert mine["source"] == "person" and "found" not in mine
    assert use(auth_client, pid, 1, "clove")["estimated"] is False
    weigh(source="found", found=PAGE)
    assert "found" not in weigh(weight=6)
    with app.app_context():
        assert FoodItemWeight.query.one().found is None


@pytest.mark.parametrize("found", [None, {}, "https://shop.example", {"title": " ", "url": "https://a.example"}])
def test_a_found_weight_has_to_say_where(auth_client, own, found):
    url, _ = own()
    for body in ({"measures": [cup(source="found", found=found)]},
                 {"items": [clove(source="found", found=found)]}):
        r = auth_client.put(url, json={"name": "Tahini", **body})
        assert (r.status_code, r.get_json()["error"]) == (400, "Say where this weight was found.")
    got = auth_client.get(url).get_json()
    assert (got["measures"], got["items"]) == ([], [])


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "data:text/html,x", "//shop.example", "http://", "http://[::1", 7,
    "https://a.example/\n", "https://a.example/ x", "https://a.example/" + "x" * 2000])
def test_only_a_web_address_is_kept_as_a_link(auth_client, own, url):
    food, _ = own(measures=[cup(source="found", found={**PAGE, "url": url})])
    [m] = auth_client.get(food).get_json()["measures"]
    assert m["found"] == {**PAGE, "url": None}


def test_long_or_odd_source_text_does_not_stop_a_save(auth_client, own):
    food, _ = own(items=[clove(source="found", found={
        "title": "T" * 999, "quote": "a\u0000\u202eb " * 999, "more": "x",
        "caution": ["c" * 99, 5, " ", "read from a photo"] * 9})])
    [i] = auth_client.get(food).get_json()["items"]
    assert set(i["found"]) == {"title", "url", "quote", "caution"}
    assert len(i["found"]["title"]) == 300 >= len(i["found"]["quote"])
    assert i["found"]["caution"] == ["c" * 60, "read from a photo"]
    assert "\u202e" not in i["found"]["quote"]


# ---- packs ----

@pytest.fixture
def tin(auth_client, add_stock):
    pid = add_stock("Chickpeas", 2, unit="tin")["product"]["id"]

    def _tin(**body):
        r = auth_client.put(f"{API}/products/{pid}/pack-weight",
                            json={"unit": "tin", "weightUnit": "g", **body})
        assert r.status_code == 200, r.get_json()
        return r.get_json()["packWeight"]
    _tin.pid = pid
    return _tin


def test_a_pack_keeps_a_source_for_each_weight(auth_client, tin):
    both = {"net": PAGE, "drained": OTHER}
    assert tin(net=400, drained=240, found=both)["found"] == both
    # Unchanged and not mentioned: kept. Changed: the person's own.
    assert tin(net=400, drained=230)["found"] == {"net": PAGE}
    assert "found" not in tin(net=400, drained=230, weightUnit="oz")
    tin(net=400, found={"net": PAGE})
    assert "found" not in tin(net=400, found={"net": None})      # "it is mine"
    assert tin() is None


def test_a_pack_is_an_estimate_when_the_weight_in_use_was_found(auth_client, tin):
    def estimated():
        [w] = auth_client.get(f"{API}/products/{tin.pid}").get_json()["unitWeights"]
        return w["estimated"]
    tin(net=400, found={"net": PAGE})
    assert estimated() is True
    assert use(auth_client, tin.pid, 100, "g")["estimated"] is True
    tin(net=400, drained=240, found={"net": PAGE, "drained": None})     # drained is used
    assert estimated() is False
    tin(net=400, drained=240, found={"net": None, "drained": PAGE})
    assert estimated() is True


def test_a_whole_tin_is_an_estimate_when_its_net_weight_was_found(auth_client, add_stock):
    pid = add_stock("Beans", 800, unit="g")["product"]["id"]
    for found, estimated in (({"net": PAGE}, True), ({"drained": PAGE}, False)):
        auth_client.put(f"{API}/products/{pid}/pack-weight", json={
            "unit": "tin", "net": 400, "drained": 240, "weightUnit": "g", "found": {
                "net": None, "drained": None, **found}})
        said = use(auth_client, pid, 0.5, "tin")
        assert (said["taken"], said["estimated"]) == (200, estimated)


# ---- moving house ----

def test_export_and_import_keep_the_sources(auth_client, own, tin, second_client):
    own(measures=[cup(source="found", found=PAGE)], items=[clove(source="found", found=OTHER)])
    auth_client.put(f"{API}/foods/{GARLIC}/item-weights",
                    json={"items": [clove(source="found", found=PAGE)]})
    tin(net=400, found={"net": PAGE})
    data = auth_client.get(f"{API}/export").get_json()
    assert second_client.post(f"{API}/import", json=data).status_code == 200
    again = second_client.get(f"{API}/export").get_json()
    [food] = again["ownFoods"]
    assert (food["measures"][0]["found"], food["items"][0]["found"]) == (PAGE, OTHER)
    assert again["itemWeights"][0]["found"] == PAGE
    assert [p["packWeight"]["found"] for p in again["products"] if p["packWeight"]] == [{"net": PAGE}]
