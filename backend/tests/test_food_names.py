"""Other names for a food (ADR-0011): one name means one food, everything that looks a
food up finds it, and no name says what a food contains."""
import pytest

from app.extensions import db
from app.models import FoodConcept, FoodName, Group, Product, StockLot
from app.services import food_names, food_reference, matching, own_foods

API = "/api/v1"
FLOUR, HONEY, MILK = "usda:174288", "usda:169640", "usda:171265"


@pytest.fixture(autouse=True, scope="module")
def _keys_are_what_they_say():
    assert "besan" in food_reference.food_name(FLOUR)
    assert food_reference.food_name(HONEY) == "Honey"


def match(client, pid, key=FLOUR):
    r = client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": key})
    assert r.status_code == 200, r.get_json()


def own(client, pid, name="Chilli mix", **more):
    r = client.post(f"{API}/products/{pid}/food-identity/own",
                    json={"name": name, "anyway": True, **more})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["food"]["foodKey"]


def call(client, name, key=FLOUR, status=201):
    r = client.post(f"{API}/foods/{key}/names", json={"name": name})
    assert r.status_code == status, r.get_json()
    return r.get_json()


@pytest.fixture()
def flour(auth_client, add_stock):
    pid = add_stock("Gram flour 1kg", 1)["product"]["id"]
    match(auth_client, pid)
    return pid


def gid():
    return db.session.query(Group).first().id


# ---- one name, one food ----

def test_a_name_is_added_listed_and_removed(auth_client, flour):
    row = call(auth_client, "  Mum\u2019s   yellow flour ")["names"]
    assert [n["name"] for n in row] == ["Mum\u2019s yellow flour"]
    food = auth_client.get(f"{API}/products/{flour}/food-identity").get_json()["food"]
    assert food["otherNames"] == row
    assert call(auth_client, "MUMS yellow flours")["names"] == row     # the same name
    r = auth_client.delete(f"{API}/foods/{FLOUR}/names/{row[0]['id']}")
    assert r.get_json() == {"names": []}
    assert call(auth_client, "Mum's yellow flour")["names"]


@pytest.mark.parametrize("name", ["", "  ", "123", "!!", None, 5, "x" * 61, "\U0001f35e"])
def test_what_is_no_name_is_refused(auth_client, flour, name):
    assert "error" in call(auth_client, name, status=400)
    assert auth_client.get(f"{API}/foods/{FLOUR}/names").get_json()["names"] == []


def test_a_name_that_means_a_listed_food_is_refused_and_says_which(auth_client, flour):
    assert call(auth_client, "Honey", status=409)["error"] == (
        "\u201cHoney\u201d already means Honey in the list of foods. Try a different name.")
    assert "Eggplant" in call(auth_client, "aubergines", status=409)["error"]
    assert "Chickpeas" in call(auth_client, "chickpeas", key=HONEY, status=409)["error"]
    # Milk is one clear food, so not even another milk can take it.
    skim = next(f["foodKey"] for f in food_reference.search("skim milk")[0])
    assert "Milk, whole" in call(auth_client, "milk", key=skim, status=409)["error"]


def test_a_name_the_list_has_for_this_very_food_is_fine(auth_client, flour):
    call(auth_client, "besan")
    raw = next(f["foodKey"] for f in food_reference.search("chickpeas raw")[0]
               if f["name"].startswith("Chickpeas"))
    call(auth_client, "garbanzo beans", key=raw)
    # Rice is several foods, so a household may say which one it means.
    rice = next(f["foodKey"] for f in food_reference.search("rice white medium grain raw")[0])
    call(auth_client, "rice", key=rice)


def test_a_word_that_only_occurs_in_some_name_is_free(auth_client, flour):
    call(auth_client, "special")


def test_a_name_that_means_another_food_here_is_refused(auth_client, flour, add_stock):
    call(auth_client, "yellow stuff")
    assert call(auth_client, "Yellow-stuff", key=HONEY, status=409)["error"] == (
        "\u201cYellow-stuff\u201d is already another name for Chickpea flour (besan). "
        "Try a different name.")
    mix = own(auth_client, add_stock("Tub", 1)["product"]["id"], "Zog mix")
    assert call(auth_client, "zog mixes", status=409)["error"] == (
        "\u201czog mixes\u201d already means Zog mix, a food you added. Try a different name.")
    assert "called already" in call(auth_client, "Zog mix", key=mix, status=400)["error"]


def test_a_product_of_that_name_with_another_food_stops_it(auth_client, flour, add_stock):
    pid = add_stock("Runny gold", 1)["product"]["id"]
    call(auth_client, "runny gold")                     # it has no food yet: nothing clashes
    match(auth_client, pid, HONEY)
    pid = add_stock("Sticky gold", 1)["product"]["id"]
    match(auth_client, pid, HONEY)
    assert call(auth_client, "sticky gold", status=409)["error"] == (
        "\u201csticky gold\u201d is one of your products, and its food is Honey. "
        "Try a different name.")


def test_an_own_food_cannot_take_another_foods_name(auth_client, flour, add_stock):
    call(auth_client, "yellow stuff")
    pid = add_stock("Bag", 1)["product"]["id"]
    r = auth_client.post(f"{API}/products/{pid}/food-identity/own", json={"name": "Yellow Stuff"})
    assert r.status_code == 400 and "Chickpea flour" in r.get_json()["error"]
    key = own(auth_client, pid, "Zog mix")
    call(auth_client, "Zoggy", key=key)
    r = auth_client.put(f"{API}/own-foods/{key}", json={"name": "Yellow stuff"})
    assert r.status_code == 400
    # Called by its other name from now on: that is its name, and no other name.
    assert auth_client.put(f"{API}/own-foods/{key}", json={"name": "Zoggy"}).status_code == 200
    assert auth_client.get(f"{API}/foods/{key}/names").get_json()["names"] == []


def test_two_devices_giving_one_name_at_once_leave_one(app, auth_client, flour, monkeypatch):
    with app.app_context():
        food_names.save(gid(), HONEY, "yellow stuff")
        real, asked = food_names.meaning, []

        def meaning(*a):                                # the first look came just too early
            asked.append(a)
            return real(*a) if len(asked) > 1 else None
        monkeypatch.setattr(food_names, "meaning", meaning)
        with pytest.raises(food_names.Taken, match="Honey"):
            food_names.save(gid(), FLOUR, "yellow stuff")
        assert db.session.query(FoodName).count() == 1


def test_nothing_is_added_when_the_list_cannot_be_asked(auth_client, flour, monkeypatch):
    def broken(*a):
        raise food_reference.ReferenceUnavailable
    with monkeypatch.context() as m:
        m.setattr(food_reference, "other_meaning", broken)
        assert "can\u2019t be checked" in call(auth_client, "yellow stuff", status=503)["error"]
    with monkeypatch.context() as m:
        m.setattr(food_reference, "is_available", lambda: False)
        call(auth_client, "yellow stuff", status=503)
    assert auth_client.get(f"{API}/foods/{FLOUR}/names").get_json()["names"] == []


def test_at_most_so_many_names(auth_client, flour, monkeypatch):
    monkeypatch.setattr(food_names, "PER_FOOD", 2)
    call(auth_client, "zig")
    call(auth_client, "zag")
    call(auth_client, "zog", status=400)
    call(auth_client, "zag")                            # there already


# ---- one household ----

def test_names_stay_in_their_household(app, auth_client, flour, add_stock):
    key = own(auth_client, add_stock("Tub", 1)["product"]["id"])
    kept = call(auth_client, "yellow stuff")["names"][0]
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        db.session.add_all([
            FoodName(group_id=other.id, food_key=FLOUR, name="Theirs", name_key="their"),
            Product(group_id=other.id, name="Theirs", food_key=FLOUR)])
        db.session.commit()
        theirs = db.session.query(FoodName).filter_by(name="Theirs").one().id
        assert not matching.match_products(other.id, "yellow stuff")
        assert not matching.match_products(gid(), "theirs")
        food_names.remove(other.id, FLOUR, kept["id"])
        assert db.session.query(FoodName).count() == 2
        food_names.save(other.id, HONEY, "yellow stuff")       # free over there
    auth_client.delete(f"{API}/foods/{FLOUR}/names/{theirs}")
    with app.app_context():
        assert db.session.get(FoodName, theirs)
    assert auth_client.get(f"{API}/foods/{FLOUR}/names").get_json()["names"] == [kept]
    assert [p["id"] for p in auth_client.get(f"{API}/products?q=yellow").get_json()] == [flour]
    assert auth_client.get(f"{API}/products?q=theirs").get_json() == []
    call(auth_client, "x", key="own:nobody", status=404)
    call(auth_client, "x", key="usda:0", status=404)
    call(auth_client, "Tubby", key=key)


# ---- finding ----

def test_matching_finds_a_product_by_another_name(app, auth_client, flour, add_stock):
    add_stock("Honey jar", 1)
    call(auth_client, "besan")
    with app.app_context():
        def found(q, **k):
            return [(c.product.id, c.score, c.reasons) for c in
                    matching.match_products(gid(), q, **k)]
        assert found("Besan") == [(flour, 0.9, ["other name"])]
        assert found("besan 500g") == [(flour, 0.5, ["other name"])]
        assert found("besan 500g", allow_substring=False) == []
        assert found("bes") == []                       # half a word is no name
        assert matching.resolve_for_mutation(gid(), "besan").product.id == flour


def test_a_name_in_another_script_is_found_and_finds_only_its_food(app, auth_client, flour, add_stock):
    add_stock("Honey jar", 1)
    call(auth_client, "\u092c\u0947\u0938\u0928")
    with app.app_context():
        def found(q):
            return [c.product.id for c in matching.match_products(gid(), q)]
        assert found("\u092c\u0947\u0938\u0928") == [flour]
        assert found("\u092c\u0938\u0928") == []        # another vowel, another word
        assert found("\u0445\u043b\u0435\u0431") == []


def test_two_products_of_one_food_are_asked_about(app, auth_client, flour, add_stock):
    match(auth_client, add_stock("Tesco gram flour", 1)["product"]["id"])
    call(auth_client, "besan")
    with app.app_context():
        r = matching.resolve_for_mutation(gid(), "besan")
        assert r.product is None and len(r.candidates) == 2


def test_a_food_the_list_may_have_changed_is_not_found_by_name(app, auth_client, flour):
    call(auth_client, "besan")
    with app.app_context():
        db.session.get(Product, flour).food_key_dataset_version = "SR Legacy 1999"
        db.session.commit()
        assert matching.match_products(gid(), "besan") == []


def test_search_scans_and_receipts_find_it(auth_client, flour):
    call(auth_client, "besan")
    assert [p["id"] for p in auth_client.get(f"{API}/products?q=besa").get_json()] == [flour]
    out = auth_client.get(f"{API}/products/autocomplete?q=Besan").get_json()
    assert out == {"names": ["Gram flour 1kg"], "called": ["Gram flour 1kg"]}
    out = auth_client.get(f"{API}/products/autocomplete?q=gram flour 1kg").get_json()
    assert out["called"] == []                          # its own name is no other name
    call(auth_client, "yellow stuff")                   # nor is half of one
    out = auth_client.get(f"{API}/products/autocomplete?q=yellow").get_json()
    assert out == {"names": ["Gram flour 1kg"], "called": []}
    d = auth_client.post(f"{API}/stock/detect", json={"items": [{"name": "BESAN"}]}).get_json()
    assert d["detections"][0]["matchedProductId"] == flour


def test_a_shopping_line_goes_into_the_same_product(app, auth_client, flour):
    call(auth_client, "besan")
    auth_client.post(f"{API}/shopping", json={"name": "Besan"})
    item = auth_client.get(f"{API}/shopping").get_json()
    item = (item["items"] if isinstance(item, dict) else item)[0]["id"]
    assert auth_client.post(f"{API}/shopping/move-to-stock",
                            json={"item_ids": [item]}).status_code == 200
    with app.app_context():
        assert db.session.query(Product).count() == 1
        assert db.session.query(StockLot).filter_by(product_id=flour).count() == 2


def test_other_apps_see_the_names(auth_client, flour):
    call(auth_client, "besan")
    assert auth_client.get(f"{API}/products/{flour}").get_json()["otherNames"] == ["besan"]
    lots = auth_client.get(f"{API}/stock").get_json()
    lots = lots["items"] if isinstance(lots, dict) else lots
    assert lots[0]["product"]["otherNames"] == ["besan"]


def test_the_food_search_finds_it_once_and_says_why(auth_client, flour, add_stock):
    call(auth_client, "yellow stuff")
    items = auth_client.get(f"{API}/foods/search?q=yellow stu").get_json()["items"]
    assert items == [{"foodKey": FLOUR, "name": "Chickpea flour (besan)", "called": "yellow stuff"}]
    call(auth_client, "besan")
    items = auth_client.get(f"{API}/foods/search?q=besan").get_json()["items"]
    assert [f["foodKey"] for f in items].count(FLOUR) == 1 and items[0]["called"] == "besan"
    key = own(auth_client, add_stock("Tub", 1)["product"]["id"], "Zog mix")
    call(auth_client, "Zogster", key=key)
    items = auth_client.get(f"{API}/foods/search?q=zog").get_json()["items"]
    assert [f["foodKey"] for f in items] == [key]


# ---- suggesting, never matching ----

def test_a_new_product_is_offered_the_food_and_not_given_it(auth_client, flour, add_stock):
    call(auth_client, "yellow stuff")
    p = add_stock("Yellow stuff 500g", 1)["product"]
    assert not p["foodIdentity"]
    out = auth_client.get(f"{API}/products/{p['id']}/food-identity?suggest=1").get_json()
    assert out["foodKey"] == "" and out["strong"] is True
    assert out["suggestions"][0] == {"foodKey": FLOUR, "name": "Chickpea flour (besan)",
                                     "called": "yellow stuff"}
    card = auth_client.get(f"{API}/products/food-queue").get_json()["items"]
    card = next(c for c in card if c["product"]["id"] == p["id"])
    assert card["suggestions"][0]["called"] == "yellow stuff"


def test_a_name_does_not_carry_a_claim_to_the_food(auth_client, add_stock):
    """Somebody calls whole milk "white stuff". A dairy-free one is not offered milk."""
    match(auth_client, add_stock("Milk", 1)["product"]["id"], MILK)
    call(auth_client, "white stuff", key=MILK)
    p = add_stock("Dairy free white stuff", 1)["product"]
    out = auth_client.get(f"{API}/products/{p['id']}/food-identity?suggest=1").get_json()
    assert MILK not in [f["foodKey"] for f in out["suggestions"]]
    # Not even when the claim is in the name that was given to it.
    call(auth_client, "dairy free splash", key=MILK)
    p = add_stock("Dairy free splash", 1)["product"]
    out = auth_client.get(f"{API}/products/{p['id']}/food-identity?suggest=1").get_json()
    assert MILK not in [f["foodKey"] for f in out["suggestions"]]


def test_a_name_never_changes_an_allergen_verdict(app, auth_client, add_stock):
    pid = add_stock("Bread", 1)["product"]["id"]
    match(auth_client, pid, HONEY)
    before = auth_client.get(f"{API}/products/{pid}").get_json()["allergens"]
    for name in ("gluten free loaf", "peanut sesame milk zog", "vegan zog"):
        call(auth_client, name, key=HONEY)
    out = auth_client.get(f"{API}/products/{pid}").get_json()
    assert out["allergens"] == before and len(out["otherNames"]) == 3
    with app.app_context():
        concept = db.session.get(Product, pid).concept
        assert not concept or not (concept.allergens or concept.aliases)


def test_ideas_come_from_the_list_of_foods_only(auth_client, flour, add_stock):
    def ideas(key):
        return auth_client.get(f"{API}/foods/{key}/names").get_json()["ideas"]
    assert ideas(FLOUR) == ["besan"]
    call(auth_client, "Besan")
    assert ideas(FLOUR) == []
    raw = next(f["foodKey"] for f in food_reference.search("chickpeas raw")[0]
               if f["name"].startswith("Chickpeas"))
    assert ideas(raw) == ["garbanzo beans", "bengal gram"]
    call(auth_client, "bengal gram", key=raw)
    assert ideas(raw) == ["garbanzo beans"]
    assert ideas(HONEY) == []
    # "Deer (venison), sitka, raw": the list has other venison too.
    assert food_reference.food_name("usda:167622") and ideas("usda:167622") == []
    assert ideas(own(auth_client, add_stock("Tub", 1)["product"]["id"])) == []


# ---- keeping and losing ----

def test_deleting_an_own_food_frees_its_names(auth_client, flour, add_stock):
    key = own(auth_client, add_stock("Tub", 1)["product"]["id"])
    call(auth_client, "yellow stuff", key=key)
    auth_client.delete(f"{API}/own-foods/{key}?confirm=1")
    call(auth_client, "yellow stuff")


def test_undoing_an_add_keeps_a_food_somebody_named(auth_client, add_stock):
    pid = add_stock("Tub", 1)["product"]["id"]
    r = auth_client.post(f"{API}/products/{pid}/food-identity/own", json={"name": "Zog mix"})
    key = r.get_json()["food"]["foodKey"]
    call(auth_client, "Zoggy", key=key)
    auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=r.get_json()["undo"])
    assert auth_client.get(f"{API}/own-foods/{key}").status_code == 200


def test_an_export_brings_the_names_back(app, auth_client, flour, add_stock):
    key = own(auth_client, add_stock("Tub", 1)["product"]["id"], "Zog mix")
    call(auth_client, "Zoggy", key=key)
    call(auth_client, "besan")
    snapshot = auth_client.get(f"{API}/export").get_json()
    snapshot["foodNames"] += [{"foodKey": HONEY, "name": "besan"}, {"foodKey": "usda:0", "name": "a"},
                              {"foodKey": "own:x", "name": "b"}, 5, {"foodKey": FLOUR}]
    auth_client.delete(f"{API}/own-foods/{key}?confirm=1")
    with app.app_context():
        db.session.query(FoodName).delete()
        db.session.commit()
    r = auth_client.post(f"{API}/import", json=snapshot).get_json()
    skipped = [s for s in r["skipped"] if s["kind"] == "foodName"]
    assert len(skipped) == 5 and "Chickpea flour" in skipped[0]["reason"]
    with app.app_context():
        assert {(n.name, n.food_key == FLOUR) for n in db.session.query(FoodName)} == {
            ("Zoggy", False), ("besan", True)}


# ---- names in another alphabet: matching.normalize leaves nothing of them ----

@pytest.mark.parametrize("have,asked", [
    ("молоко", "хлеб"), ("молоко 500", "хлеб 500"), ("молоко 500", "Milk 500"), ("молоко 500", "500 хлеб"),
    ("молоко bio", "хлеб bio"), ("牛奶", "面包"), ("का", "कि"), ("öl", "ål"), ("!!!", "хлеб")])
def test_one_name_in_another_alphabet_is_not_every_other(auth_client, app, have, asked):
    lot = auth_client.post(f"{API}/stock", json={"name": have, "quantity": 2}).get_json()
    with app.app_context():
        gid = db.session.get(Product, lot["product"]["id"]).group_id
        assert matching.match_products(gid, asked) == []
        assert matching.resolve_for_mutation(gid, asked).product is None
    assert auth_client.post(f"{API}/stock/consume",
                            json={"name": asked, "quantity": 1}).status_code == 404
    with app.app_context():
        assert db.session.get(StockLot, lot["id"]).quantity == 2


def test_a_concepts_name_in_another_alphabet_is_not_every_name(auth_client, app):
    pid = auth_client.post(f"{API}/stock", json={"name": "Milk", "quantity": 1}).get_json()["product"]["id"]
    with app.app_context():
        p = db.session.get(Product, pid)
        p.concept = FoodConcept(group_id=p.group_id, canonical_name="молоко", aliases=["牛奶"])
        db.session.commit()
        assert matching.match_products(p.group_id, "хлеб") == []


@pytest.mark.parametrize("have,asked", [
    ("молоко", "Молоко"), ("молоко 500", "молоко 500"), ("कि", "कि"), ("Jalapeño", "jalapeño")])
def test_the_same_name_in_another_alphabet_is_exact(auth_client, app, have, asked):
    pid = auth_client.post(f"{API}/stock", json={"name": have, "quantity": 1}).get_json()["product"]["id"]
    with app.app_context():
        [c] = matching.match_products(db.session.get(Product, pid).group_id, asked)
        assert c.reasons == ["exact name"]


# ---- look-alikes, two at once, and a list that changes ----

@pytest.mark.parametrize("name", ["\u043cilk", "mil\u043a", "whole \u043cilk", "h\u03bfney"])
def test_one_word_in_two_alphabets_is_refused(auth_client, flour, name):
    assert "two alphabets" in call(auth_client, name, status=400)["error"]


@pytest.mark.parametrize("name", ["m i l k", "m\u00edlk", "M\u00cdLK", "mi lk", "\uff4d\uff49\uff4c\uff4b", "m-i-l-k",
                                  "h o n e y", "wh\u00f6le milk"])
def test_a_listed_food_is_known_however_it_is_spelled(auth_client, flour, name):
    assert "already means" in call(auth_client, name, status=409)["error"]


@pytest.mark.parametrize("name", ["\u043c\u0443\u043a\u0430 besan", "\u043c\u0443\u043a\u0430", "cr\u00e8me zog", "zog e zog"])
def test_other_alphabets_and_accents_are_fine(auth_client, flour, name):
    call(auth_client, name)


@pytest.mark.parametrize("first", ["name", "food"])
def test_a_name_and_an_own_food_at_the_same_moment(app, auth_client, flour, add_stock, first):
    """No constraint covers both tables, so the second waits and then sees the first."""
    import threading
    pid = add_stock("Bag", 1)["product"]["id"]
    done = []
    values = own_foods.clean({"name": "Zog mix"})

    def name(g):
        food_names.save(g, FLOUR, "zog mix")

    def food(g):
        own_foods.add_for(db.session.get(Product, pid), values)
        db.session.commit()

    def second(g):
        with app.app_context():
            try:
                (food if first == "name" else name)(g)
                done.append("both")
            except (own_foods.Invalid, food_names.Taken):
                done.append("refused")
    with app.app_context():
        g = gid()
        other = threading.Thread(target=second, args=(g,))
        real = db.session.commit
        if first == "name":
            food_names.add(g, FLOUR, "zog mix")
        else:
            own_foods.add_for(db.session.get(Product, pid), values)
        other.start()
        other.join(0.7)                 # it has looked, or it waits
        real()
        other.join(10)
    assert done == ["refused"]


def test_a_name_the_list_later_gives_to_another_food_is_not_used(app, auth_client, flour, monkeypatch):
    call(auth_client, "besan")
    with app.app_context():
        assert [c.product.id for c in matching.match_products(gid(), "besan")] == [flour]
        monkeypatch.setattr(food_reference, "other_meaning", lambda *a: "Honey")
        assert matching.match_products(gid(), "besan") == []
