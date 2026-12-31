"""The "Match foods" queue: who is asked about, what is suggested, what is kept.

The two rules worth breaking a build over: one household never sees or changes
another's products, and nothing is ever saved that a person did not choose.
"""
import json
import re
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import ConsumptionEvent, Product, StockLot, utcnow
from app.services import food_queue, food_reference as fr, own_foods

API = "/api/v1"


@pytest.fixture(autouse=True)
def _fresh_dataset():
    fr.reset_cache()
    yield
    fr.reset_cache()


@pytest.fixture()
def make(app, gid):
    """A product straight in the database: name, uses, stock, and any column."""
    def _make(name, uses=0, lots=1, used_days_ago=1, outcome="eaten", group=None, **cols):
        with app.app_context():
            p = Product(name=name, group_id=group or gid, **cols)
            db.session.add(p)
            db.session.flush()
            for _ in range(lots):
                db.session.add(StockLot(product_id=p.id, group_id=p.group_id))
            for _ in range(uses):
                db.session.add(ConsumptionEvent(
                    product_id=p.id, group_id=p.group_id, outcome=outcome,
                    at=utcnow() - timedelta(days=used_days_ago)))
            db.session.commit()
            return p.id
    return _make


def _queue(client, **params):
    r = client.get(f"{API}/products/food-queue", query_string=params)
    assert r.status_code == 200
    return r.get_json()


def _names(client, **params):
    return [i["product"]["name"] for i in _queue(client, **params)["items"]]


def _stored(app, pid):
    with app.app_context():
        p = db.session.get(Product, pid)
        return p.food_key, p.food_key_dataset_version, p.food_match_dismissed_at is not None


def _no_dataset(monkeypatch):
    monkeypatch.setattr(fr, "_dataset", lambda: None)


# ---- who is asked about ----

def test_most_used_first_then_foods_that_need_a_second_look(auth_client, make):
    version = fr.dataset_version("usda")
    make("Stale", uses=9, food_key="usda:169640", food_key_dataset_version="SR 1999")
    make("Gone", uses=8, food_key="usda:0", food_key_dataset_version=version)
    make("Matched", uses=7, food_key="usda:169640", food_key_dataset_version=version)
    make("Rarely", uses=1)
    make("Often", uses=5)
    make("Only in stock")

    body = _queue(auth_client, limit=10)

    assert [(i["product"]["name"], i["status"]) for i in body["items"]] == [
        ("Often", "none"), ("Rarely", "none"), ("Only in stock", "none"),
        ("Stale", "stale"), ("Gone", "unknown")]
    assert body["total"] == 5
    assert body["items"][3]["current"] == {"foodKey": "usda:169640", "name": "Honey"}
    assert body["items"][4]["current"] is None


def test_only_food_in_stock_or_recently_used(auth_client, app, gid, make):
    make("Used up last week", uses=1, lots=0, used_days_ago=7)
    make("Used up last year", uses=1, lots=0, used_days_ago=365)
    make("Only ever thrown away", uses=3, lots=0, outcome="spoiled")
    make("Never had any", lots=0)
    make("Kitchen roll", uses=9, item_type="consumable")
    concept = auth_client.post(f"{API}/concepts", json={
        "canonicalName": "Cleaning", "itemType": "consumable"}).get_json()
    make("Bleach", concept_id=concept["id"])

    assert _names(auth_client, limit=10) == ["Used up last week"]


def test_the_page_costs_at_most_the_stated_lookups(auth_client, make, monkeypatch):
    """Every way of naming a product tried, none finding anything: the worst case."""
    make("Zzone zztwo zzthree 350g", family="Zzfamily")
    scans = []
    monkeypatch.setattr(fr, "suggest", lambda t: scans.append(t) or (False, []))
    _queue(auth_client)
    assert scans == ["Zzone zztwo zzthree", "zztwo zzthree", "Zzfamily", "zzthree"]
    assert len(scans) < food_queue.LOOKUPS_PER_PRODUCT      # no concept here


def test_the_queue_is_paged_and_bounded(auth_client, make, monkeypatch):
    for i in range(food_queue.PAGE_MAX + 3):
        make(f"Thing {i:02}", brand="Acme", family="Zzfamily")
    scans = []
    real = fr.suggest
    monkeypatch.setattr(fr, "suggest", lambda t: scans.append(t) or real(t))

    everything = _names(auth_client, limit=9999)
    assert len(everything) == food_queue.PAGE_MAX
    assert len(scans) <= food_queue.PAGE_MAX * food_queue.LOOKUPS_PER_PRODUCT

    assert _names(auth_client, limit=3, offset=2) == everything[2:5]
    assert _names(auth_client, limit=3, offset=9999) == []
    assert _queue(auth_client, limit="x", offset=-4)["total"] == food_queue.PAGE_MAX + 3


def test_counting_scans_no_names(auth_client, make, monkeypatch):
    make("Butter")
    monkeypatch.setattr(fr, "suggest", lambda t: pytest.fail("scanned for a count"))
    assert _queue(auth_client, limit=0) == {"available": True, "total": 1, "items": []}


def test_the_query_count_does_not_grow_with_the_catalogue(app, gid, make):
    from sqlalchemy import event

    def count():
        with app.app_context():
            seen = []
            hook = lambda *a: seen.append(a[2])  # noqa: E731
            event.listen(db.engine, "before_cursor_execute", hook)
            food_queue.queue(gid, 10, 0)
            event.remove(db.engine, "before_cursor_execute", hook)
            return len(seen)

    make("One", uses=1)
    before = count()
    for i in range(12):
        make(f"More {i}", uses=2, family="Milk")
        with app.app_context():
            own_foods.add(gid, own_foods.clean({"name": f"More {i}"}))
            db.session.commit()
    assert count() == before == 2       # the products, and the household's own foods


# ---- what is suggested ----

@pytest.mark.parametrize("name, brand, first", [
    ("Cathedral City Mature Cheddar 350g", "Cathedral City", "Cheese, cheddar"),
    ("Large free range eggs", "", "Egg, whole, raw"),
    ("Tilda Basmati Rice 1kg", "Tilda", "Rice, white"),
    ("Butter 2 x 250 g", "", "Butter, salted"),
])
def test_pack_sizes_and_describing_words_do_not_hide_the_food(
        auth_client, make, name, brand, first):
    make(name, brand=brand)
    item = _queue(auth_client)["items"][0]
    assert item["suggestions"][0]["name"].startswith(first)


def test_a_brand_nobody_asked_for_is_suggested_last(auth_client, make):
    """foodcore lists "SILK Coffee, soymilk" first for coffee."""
    make("Coffee")
    names = [f["name"] for f in _queue(auth_client)["items"][0]["suggestions"]]
    assert names[0].startswith("Beverages, coffee"), names


def test_part_of_a_name_is_never_one_clear_answer(auth_client, make):
    """"Honey" alone is clear. "Zzunknown Honey" may not be honey at all."""
    make("Honey", uses=2)
    make("Zzunknown Honey", uses=1)
    whole, part = _queue(auth_client)["items"]
    assert (whole["strong"], part["strong"]) == (True, False)
    assert part["suggestions"][0]["name"] == "Honey"


@pytest.mark.parametrize("name, brand, expected", [
    ("Lurpak Slightly Salted Butter", "Lurpak", "Slightly Salted Butter"),
    ("LURPAK butter", "lurpak", "butter"),
    ("Lurpak", "Lurpak", ""),
    ("Hamburger buns", "Ham", "Hamburger buns"),           # whole words only
    ("Hellmann\u2019s Mayonnaise", "Hellmann's", "Mayonnaise"),
    ("Arla Lurpak Butter", "Lurpak, Arla", "Butter"),      # Open Food Facts lists
    ("C++ Honey", "C++", "Honey"),                         # not a regex
    ("Honey", "", "Honey"),
    ("Honey", None, "Honey"),
])
def test_only_the_products_own_brand_is_removed(name, brand, expected):
    assert food_queue.without_brand(name, brand) == expected


def test_a_brand_only_name_falls_back_to_its_family(auth_client, make):
    make("Lurpak", brand="Lurpak", family="Butter")
    item = _queue(auth_client)["items"][0]
    assert "Butter, salted" in [f["name"] for f in item["suggestions"]]
    assert len(item["suggestions"]) <= 5


def test_one_clear_answer_is_labelled_and_still_not_saved(auth_client, app, make):
    pid = make("Honey")
    item = _queue(auth_client)["items"][0]
    assert item["strong"] is True
    assert item["suggestions"][0]["name"] == "Honey"
    assert _stored(app, pid) == ("", "", False)     # reading decides nothing


def test_looking_at_one_product_saves_nothing_however_clear_the_match(
        auth_client, app, make):
    pid = make("Honey")
    got = auth_client.get(f"{API}/products/{pid}/food-identity?suggest=1").get_json()
    assert got["strong"] is True
    assert _stored(app, pid) == ("", "", False)


# ---- names that rule a food out ----

# (product, brand, what every suggestion has to say; "" when there must be none)
CLAIMS = [
    ("Oat Milk", "", ""), ("Oatly Oat Drink Barista Edition 1L", "Oatly", ""),
    ("Cashew Milk", "", ""), ("Hemp Milk", "", ""), ("Pea Milk", "", ""),
    ("Pistachio Milk", "", ""), ("Walnut Milk", "", ""), ("Flax Milk", "", ""),
    ("Quinoa Milk", "", ""), ("Chickpea Milk", "", ""), ("Potato Milk", "", ""),
    ("Oat Based Drink", "", ""), ("Oat Single Cream", "", ""),
    ("Soya Milk", "", "soymilk"), ("Alpro Soya Drink Unsweetened", "Alpro", "soymilk"),
    ("Almond Milk", "", "almond milk"), ("Rice Milk", "", "rice milk"),
    ("Coconut Milk", "", "coconut milk"), ("Coconut Yoghurt", "", ""),
    ("Vegan Butter", "", ""), ("Plant Butter", "", ""),
    ("Vegan Mature Cheddar 200g", "", ""), ("Plant-Based Burger", "", ""),
    ("Soya Mince", "", ""), ("Seitan Steak", "", ""), ("Tofu Bacon", "", ""),
    ("No Chicken Nuggets", "", ""), ("Meat Free Sausages", "", "meatless"),
    ("Vegetarian Sausages", "", "meatless"), ("Meat-Free Chicken", "", "meatless"),
    ("Vegetarian Sausage Rolls", "", ""),
    ("Dairy Free Cheese", "", ""), ("Dairyfree Milk", "", ""), ("DF Cheese", "", ""),
    ("D.F. Cheese", "", ""), ("Lactose Free Milk", "", ""), ("Lactofree Milk", "", ""),
    ("Lacto Milk", "", ""),
    ("Gluten Free Plain Flour", "", ""), ("Glutenfree Flour", "", ""),
    ("G.F. Flour", "", ""), ("G F Flour", "", ""), ("GF Oats", "", ""),
    ("Gluten Free Pasta 500g", "", "gluten-free"), ("Gluten-Free White Bread", "", "gluten"),
    ("Wheatfree Bread", "", ""), ("Pain sans gluten", "", ""), ("Pan sin gluten", "", ""),
    ("Senza Glutine Pasta", "", "gluten-free"), ("Glutenfrei Pasta", "", "gluten-free"),
    ("Laktosefri Milk", "", ""), ("Glutenvrij Bread", "", ""),
    ("Free From White Bread", "", ""), ("Tesco Free From White Bread", "Tesco Free From", ""),
    ("Dairy & Gluten Free Pancakes", "", ""), ("Nut Free Pesto", "", ""),
    ("Nutfree Pesto", "", ""), ("Egg Free Mayonnaise", "", ""),
    ("Eggless Mayonnaise", "", ""), ("No Egg Mayonnaise", "", ""),
    ("Cheese Alternative", "", ""), ("Dairy Alternative Spread", "", ""),
    ("Oat Milk Chocolate", "", ""), ("Plantbased Milk", "", ""), ("Shea Butter", "", ""),
    ("0% Gluten Bread", "", "free"),
    # Only the brand says it, or names what the food is made of.
    ("Quorn Mince", "Quorn", ""), ("Quorn Ham", "Quorn", ""), ("Mince", "Quorn", ""),
    ("Quorn Fillets", "Quorn", ""), ("Milk", "Arla Lactofree", ""),
    ("White Bread", "Tesco Free From", ""), ("Mince", "Plant Kitchen", ""),
    ("Spread", "Vegan", ""), ("Yogurt", "Coconut Collaborative", ""),
    # Food words, and no such food here under that name.
    ("Dairy Milk", "Cadbury", ""), ("Oat Biscuits", "", ""),
]


@pytest.mark.parametrize("name, brand, says", CLAIMS)
def test_a_suggestion_never_contradicts_the_name(name, brand, says):
    got = food_queue.suggestions_for(name, brand, "", "")
    names = [f["name"].lower() for f in got["suggestions"]]
    assert bool(names) is bool(says), names
    assert all(says in n for n in names), names
    assert got["withheld"] is not bool(says)


@pytest.mark.parametrize("name, first", [
    ("Vegetarian Cheddar", "Cheese, cheddar"),
])
def test_a_word_that_only_looks_like_a_claim_keeps_its_suggestions(name, first):
    got = food_queue.suggestions_for(name, "", "", "")
    assert got["suggestions"][0]["name"].startswith(first), got


@pytest.mark.parametrize("name", ["Whole Nut Milk Chocolate", "Fruit and Nut Milk Chocolate"])
def test_chocolate_with_nuts_is_not_a_plant_milk_nor_plain_chocolate(name):
    """foodcore 0.3.1 keeps the almond chocolate for a name that says almond, and
    chocolate without nuts would contradict the name, so nothing is left."""
    assert food_queue.asked_about(name, "", "", "").claims == frozenset()
    got = food_queue.suggestions_for(name, "", "", "")
    assert (got["suggestions"], got["withheld"]) == ([], True)


@pytest.mark.parametrize("name, on", [
    ("Zorblax Milk", "Milk"),
    ("Single Cream", "Cream"), ("Double Cream", "Cream"), ("Greek Style Yogurt", "Yogurt"),
    ("Essential Milk", "Milk"), ("Irish Butter", "Butter"), ("Welsh Butter", "Butter"),
    ("Chicken Breast Fillets", "Chicken Breast"), ("Fish Fingers", "Fish"),
    ("Cheddar Cheese Slices", "Cheddar Cheese"),
])
def test_an_unknown_word_is_admitted_and_the_match_is_not_called_clear(name, on):
    got = food_queue.suggestions_for(name, "", "", "")
    assert got["suggestions"] and got["matchedOn"] == on and got["strong"] is False


@pytest.mark.parametrize("name", ["Mature Cheddar 350g", "Large Free Range Eggs",
                                  "Organic Honey", "Finest Butter 2 x 250g"])
def test_a_harmless_word_is_dropped_in_silence(name):
    got = food_queue.suggestions_for(name, "", "", "")
    assert got["suggestions"] and got["matchedOn"] == ""


@pytest.mark.parametrize("name, brand, first", [
    ("Self Raising Flour", "", "Wheat flour, white, all-purpose, self-rising"),
    ("Lurpak Butter", "Lurpak", "Butter, salted"),
    ("Heinz Baked Beans", "Heinz", "Beans, baked"),
    ("Peanut Butter", "Pip & Nut", "Peanut butter")])
def test_an_ordinary_brand_or_spelling_is_dropped_in_silence(name, brand, first):
    got = food_queue.suggestions_for(name, brand, "", "")
    assert got["suggestions"][0]["name"].startswith(first) and got["matchedOn"] == ""


@pytest.mark.parametrize("name, first", [
    ("Minced Beef", "Beef, ground"), ("Minced Beef 500g", "Beef, ground"),
    ("Semi Skimmed Milk 2L", "Milk, reduced fat, fluid, 2%"),
    ("Salmon Fillets", "Fish, salmon"), ("Bacon", "Pork, cured, bacon"),
    ("Bread", "Bread, white"), ("Brown Bread", "Bread, whole-wheat"),
    ("Free Range Eggs 12", "Egg, whole, raw"), ("Eggs 6", "Egg, whole, raw"),
    ("Bananas 5", "Bananas, raw"),
])
def test_everyday_british_names_find_the_everyday_food_first(name, first):
    got = food_queue.suggestions_for(name, "", "", "")
    assert got["suggestions"][0]["name"].startswith(first) and got["matchedOn"] == "", got


def test_only_a_count_after_a_plural_is_dropped():
    """A number that belongs to the name decides which food it is."""
    for name in ("Omega 3", "Sugars 0", "Eggs 100", "Egg 12 Style", "Type 55"):
        assert food_queue._PACK_SIZE.sub(" ", name) == name
    names = [f["name"] for f in food_queue.suggestions_for("Omega 3", "", "", "")["suggestions"]]
    assert names and all("omega-3" in n.lower() for n in names)


def test_an_unknown_word_beside_a_clear_family_is_not_a_clear_match():
    got = food_queue.suggestions_for("Zorblax", "", "", "Honey")
    assert (got["strong"], got["matchedOn"]) == (False, "Honey")


HEADS = ("milk cream butter cheese yogurt flour bread pasta mince burger sausages bacon "
         "nuggets mayonnaise chocolate").split()
FOODS = """oat soya almond coconut rice cashew hemp pea hazelnut macadamia pistachio walnut
 flax quinoa chickpea potato peanut sesame sunflower spelt buckwheat millet barley rye corn
 lentil bean tofu tempeh seitan jackfruit mushroom beetroot carrot parsnip pumpkin squash
 spinach kale cauliflower broccoli cabbage onion garlic leek celery tomato pepper cucumber
 avocado olive apple pear banana mango papaya pineapple orange lemon lime grapefruit
 strawberry raspberry blueberry blackberry cranberry cherry plum peach apricot fig date
 raisin prune grape melon watermelon kiwi pomegranate chicken turkey duck beef pork lamb
 veal ham goat sheep buffalo salmon tuna cod shrimp crab lobster egg honey maple ginger
 cinnamon turmeric""".split()
CLAIM_FORMS = {
    "Dairy Free": "dairy|vegan", "Dairyfree": "dairy|vegan", "DF": "dairy|vegan",
    "Gluten Free": "gluten", "Glutenfrei": "gluten", "G.F.": "gluten",
    "Sans Gluten": "gluten", "No Egg": "egg", "Nutfree": "nut", "Vegan": "vegan"}
PLANT_MADE = r"|(soy|almond|coconut|rice) ?(milk|cream|yogurt)"


@pytest.mark.parametrize("head", HEADS)
def test_no_food_word_or_claim_is_ever_dropped_in_silence(head):
    """Judged on the names alone, knowing nothing of how food_claims decides."""
    assert len(FOODS) >= 100
    wrong = []
    for word in FOODS:
        got = food_queue.suggestions_for(f"{word} {head}", "", "", "")
        stem = {"soya": "soy", "strawberry": "strawberr", "cherry": "cherr"}.get(word, word)
        dropped = [f["name"] for f in got["suggestions"] if stem not in f["name"].lower()]
        if dropped and (got["strong"] or not got["matchedOn"]):
            wrong.append((word, dropped[0]))
    for claim, says in CLAIM_FORMS.items():
        for name, brand in ((f"{claim} {head}", ""), (head, f"{claim} Kitchen"),
                            (f"{claim} {head}", claim)):
            got = food_queue.suggestions_for(name, brand, "", "")
            wrong += [(name, brand, f["name"]) for f in got["suggestions"]
                      if not re.search(says + PLANT_MADE, f["name"].lower())]
    assert wrong == []


@pytest.mark.parametrize("family, concept", [("Vegan spread", ""), ("", "Oat milk")])
def test_the_stored_family_and_concept_count_as_what_the_product_says(family, concept):
    got = food_queue.suggestions_for("Tasty Block Butter", "Tasty", concept, family)
    assert (got["suggestions"], got["withheld"]) == ([], True)


@pytest.mark.parametrize("name, first", [
    ("Milk", "Milk, whole"), ("Large free range eggs", "Egg, whole"),
    ("Peanut butter", "Peanut butter"), ("Fat Free Milk", "Milk"),
    ("Butternut squash", "Squash"), ("Eggplant", "Eggplant"), ("Rice", "Rice, white"),
])
def test_ordinary_names_are_not_taken_for_claims(name, first):
    got = food_queue.suggestions_for(name, "", "", "")
    assert got["withheld"] is False
    assert got["suggestions"][0]["name"].startswith(first), got


def test_a_food_that_says_it_and_contains_it_anyway_is_dropped():
    from app.services import food_claims
    asked = food_claims.Asked("Dairy Free Coconut Cream", "Dairy Free Coconut Cream")

    def judge(food):
        return food_claims.unmatched(asked, "cream", food)
    assert judge("Nuts, coconut cream, canned, sweetened") == frozenset()
    assert judge("Puddings, coconut cream, dry mix, prepared with whole milk") is None


def test_searching_by_hand_still_finds_everything(auth_client):
    items = auth_client.get(f"{API}/foods/search?q=salted butter").get_json()["items"]
    assert "Butter, salted" in [i["name"] for i in items]


@pytest.mark.parametrize("name", ["usda:169640", "USDA:169640", "169640", ":169640"])
def test_a_product_named_like_a_key_is_not_matched_by_it(name):
    assert food_queue.suggestions_for(name, "", "", "")["suggestions"] == []


@pytest.mark.parametrize("name", ["usda:169640", "169640", " 169640 ", "usda : 169640"])
def test_nor_does_asking_for_its_own_name_save_one(auth_client, app, make, name):
    pid = make(name)
    for body in ({}, {"resolveFrom": name}):
        r = auth_client.put(f"{API}/products/{pid}/food-identity", json=body)
        assert r.status_code == 409, r.get_json()
    assert _stored(app, pid) == ("", "", False)


@pytest.mark.parametrize("body", ["{", "[" * 50_000, '{"a":' * 50_000, "[]", "5", "nope"])
@pytest.mark.parametrize("method, path", [("put", ""), ("post", "/dismiss"), ("post", "/undo")])
def test_a_malformed_body_is_refused_and_changes_nothing(
        auth_client, app, make, method, path, body):
    pid = make("Honey", food_key="usda:168384")
    r = getattr(auth_client, method)(f"{API}/products/{pid}/food-identity{path}",
                                     data=body, content_type="application/json")
    assert r.status_code == 400
    assert _stored(app, pid) == ("usda:168384", "", False)


def test_an_unknown_food_has_no_suggestions_but_is_still_asked_about(auth_client, make):
    make("Gochujang")
    item = _queue(auth_client)["items"][0]
    assert item["suggestions"] == [] and item["strong"] is False


# ---- answering ----

def test_none_of_these_is_remembered_until_a_food_is_chosen_or_cleared(
        auth_client, app, make):
    pid = make("Gochujang")
    identity = f"{API}/products/{pid}/food-identity"

    assert auth_client.post(f"{identity}/dismiss").status_code == 200
    assert _names(auth_client) == []
    assert auth_client.get(identity).get_json()["dismissed"] is True

    auth_client.put(identity, json={"foodKey": "usda:169640"})
    assert _stored(app, pid)[2] is False

    auth_client.post(f"{identity}/dismiss")
    assert _stored(app, pid) == ("", "", True)      # an answer about the old food too
    auth_client.delete(identity)
    assert _names(auth_client) == ["Gochujang"]


@pytest.mark.parametrize("act", ["choose", "dismiss", "clear"])
def test_undo_puts_back_exactly_what_was_there(auth_client, app, make, act):
    """A stale food must come back stale. Restoring it with today's version would
    quietly confirm a food nobody confirmed."""
    pid = make("Honey", food_key="usda:169640", food_key_dataset_version="SR 1999")
    identity = f"{API}/products/{pid}/food-identity"
    before = _stored(app, pid)
    r = {"choose": lambda: auth_client.put(identity, json={"foodKey": "usda:169640"}),
         "dismiss": lambda: auth_client.post(f"{identity}/dismiss"),
         "clear": lambda: auth_client.delete(identity)}[act]()
    assert _stored(app, pid) != before

    assert auth_client.post(f"{identity}/undo", json=r.get_json()["undo"]).status_code == 200
    assert _stored(app, pid) == before


def test_undo_never_discards_a_newer_choice(auth_client, app, make):
    pid = make("Honey")
    identity = f"{API}/products/{pid}/food-identity"
    token = auth_client.post(f"{identity}/dismiss").get_json()["undo"]
    auth_client.put(identity, json={"foodKey": "usda:169640"})
    newer = _stored(app, pid)

    assert auth_client.post(f"{identity}/undo", json=token).status_code == 409
    assert _stored(app, pid) == newer


@pytest.mark.parametrize("body", [
    None, [], {}, "x", {"restore": {}, "replacing": {}},
    {"restore": {"foodKey": "usda:169640", "datasetVersion": "",
                 "dismissedAt": "2026-01-01T00:00:00"},
     "replacing": {"foodKey": "", "datasetVersion": "", "dismissedAt": None}},
    {"restore": {"foodKey": "", "datasetVersion": "", "dismissedAt": "yesterday"},
     "replacing": {"foodKey": "", "datasetVersion": "", "dismissedAt": None}},
    {"restore": {"foodKey": "x" * 129, "datasetVersion": "", "dismissedAt": None},
     "replacing": {"foodKey": "", "datasetVersion": "", "dismissedAt": None}},
    {"restore": {"foodKey": 1, "datasetVersion": "", "dismissedAt": None},
     "replacing": {"foodKey": "", "datasetVersion": "", "dismissedAt": None}},
])
def test_a_made_up_undo_changes_nothing(auth_client, app, make, body):
    pid = make("Honey")
    r = auth_client.post(f"{API}/products/{pid}/food-identity/undo", json=body)
    assert r.status_code == 400
    assert _stored(app, pid) == ("", "", False)


def _state(client, pid):
    return client.get(f"{API}/products/{pid}/food-identity").get_json()["state"]


@pytest.mark.parametrize("late", ["dismiss", "same food", "other food"])
def test_an_old_card_cannot_replace_an_answer_its_reader_never_saw(
        auth_client, app, make, late):
    """Two phones open the same product. Whoever answers second is told, and the
    first answer stays, so the first person's Undo is about their own answer."""
    pid = make("Honey")
    identity = f"{API}/products/{pid}/food-identity"
    seen = _queue(auth_client)["items"][0]["state"]
    assert seen == _state(auth_client, pid)
    auth_client.put(identity, json={"foodKey": "usda:169640", "expected": seen})
    first = _stored(app, pid)

    r = (auth_client.post(f"{identity}/dismiss", json={"expected": seen})
         if late == "dismiss" else auth_client.put(identity, json={
             "expected": seen,
             "foodKey": "usda:169640" if late == "same food" else "usda:168384"}))

    assert r.status_code == 409
    assert r.get_json()["current"] == _state(auth_client, pid)
    assert _stored(app, pid) == first


def test_undo_tells_two_dismissals_apart(auth_client, app, make):
    """Dismissed, chosen, dismissed again: the first Undo is not about the second."""
    pid = make("Gochujang")
    identity = f"{API}/products/{pid}/food-identity"
    token = auth_client.post(f"{identity}/dismiss").get_json()["undo"]
    auth_client.delete(identity)
    auth_client.post(f"{identity}/dismiss")
    assert auth_client.post(f"{identity}/undo", json=token).status_code == 409
    assert _stored(app, pid)[2] is True


def test_a_dismissal_is_written_without_a_timezone(auth_client, make, monkeypatch):
    """The column has none. Postgres would convert an aware value to the session's
    timezone, and Undo would never match again anywhere but in UTC. SQLite cannot
    show that, so this checks what is sent to the database."""
    from app.services import food_identity
    sent = []
    real = food_identity._replace

    def spy(p, expected, values):
        sent.append(values["food_match_dismissed_at"])
        return real(p, expected, values)
    monkeypatch.setattr(food_identity, "_replace", spy)
    pid = make("Gochujang")
    identity = f"{API}/products/{pid}/food-identity"
    token = auth_client.post(f"{identity}/dismiss").get_json()["undo"]
    assert sent[0] is not None and sent[0].tzinfo is None
    assert auth_client.post(f"{identity}/undo", json=token).status_code == 200


def test_a_refused_undo_says_what_holds_now(auth_client, make):
    pid = make("Honey")
    identity = f"{API}/products/{pid}/food-identity"
    token = auth_client.post(f"{identity}/dismiss").get_json()["undo"]
    assert auth_client.post(f"{identity}/undo", json=token).status_code == 200
    again = auth_client.post(f"{identity}/undo", json=token)
    assert again.status_code == 409
    assert again.get_json()["current"] == token["restore"]


@pytest.mark.parametrize("bad", ["[" * 5000, "[" * 500, "{", "[]", "x" * 513])
def test_clear_refuses_a_malformed_expected(auth_client, app, make, bad):
    pid = make("Honey", food_key="usda:169640")
    r = auth_client.delete(f"{API}/products/{pid}/food-identity",
                           query_string={"expected": bad})
    assert r.status_code == 400
    assert _stored(app, pid)[0] == "usda:169640"


def test_clear_checks_what_the_person_was_looking_at(auth_client, app, make):
    pid = make("Honey")
    identity = f"{API}/products/{pid}/food-identity"
    auth_client.put(identity, json={"foodKey": "usda:169640"})
    old = json.dumps(_state(auth_client, pid))
    auth_client.put(identity, json={"foodKey": "usda:168384"})     # another phone

    r = auth_client.delete(identity, query_string={"expected": old})
    assert r.status_code == 409 and r.get_json()["current"] == _state(auth_client, pid)
    assert _stored(app, pid)[0] == "usda:168384"
    assert auth_client.delete(identity, query_string={"expected": "{"}).status_code == 400
    assert _stored(app, pid)[0] == "usda:168384"

    now = json.dumps(_state(auth_client, pid))
    assert auth_client.delete(identity, query_string={"expected": now}).status_code == 200
    assert _stored(app, pid) == ("", "", False)


def test_a_nonsense_expected_state_is_refused(auth_client, app, make):
    pid = make("Honey")
    r = auth_client.put(f"{API}/products/{pid}/food-identity",
                        json={"foodKey": "usda:169640", "expected": {"foodKey": 1}})
    assert r.status_code == 400
    assert _stored(app, pid) == ("", "", False)


# ---- search ----

@pytest.mark.parametrize("words", ["milk", "whole milk", "milk whole"])
def test_ordinary_whole_milk_can_be_found(auth_client, words):
    """foodcore's resolver returns ten candidates at most and this is not one."""
    items = auth_client.get(f"{API}/foods/search", query_string={"q": words}
                            ).get_json()["items"]
    assert any(f["name"].startswith("Milk, whole, 3.25% milkfat") for f in items)


@pytest.mark.parametrize("words, wanted", [
    ("2% milk", "Milk, reduced fat, fluid, 2% milkfat"),
    ("low-fat milk", "Milk, lowfat, fluid"),
    ("milk (whole)", "Milk, whole, 3.25% milkfat"),
])
def test_punctuation_does_not_hide_the_obvious_food(auth_client, words, wanted):
    items = auth_client.get(f"{API}/foods/search", query_string={"q": words}
                            ).get_json()["items"]
    assert any(f["name"].startswith(wanted) for f in items), [f["name"] for f in items]


def test_the_ordinary_food_leads_a_search_not_a_brand_or_a_recipe(auth_client):
    for words, wanted in [("cheddar", "Cheese, cheddar"), ("milk", "Milk, whole, 3.25%"),
                          ("whole milk", "Milk, whole, 3.25%")]:
        items = auth_client.get(f"{API}/foods/search", query_string={"q": words}
                                ).get_json()["items"]
        assert items[0]["name"].startswith(wanted), (words, items[0])


def test_a_number_matches_whole(auth_client):
    """"2" is not in "3.25% milkfat"."""
    items = auth_client.get(f"{API}/foods/search", query_string={"q": "2% milk"}
                            ).get_json()["items"]
    names = [f["name"] for f in items]
    assert not any("3.25%" in n for n in names)
    assert any(n.startswith("Milk, reduced fat, fluid, 2%") for n in names[:3]), names[:3]


def test_a_brand_somebody_asked_for_is_not_pushed_down(auth_client):
    items = auth_client.get(f"{API}/foods/search?q=lean pockets").get_json()["items"]
    assert items[0]["name"].lower().startswith("lean pockets")


def test_a_search_for_only_punctuation_finds_nothing(auth_client):
    assert auth_client.get(f"{API}/foods/search", query_string={"q": "%%"}
                           ).get_json()["items"] == []


def test_the_food_itself_comes_before_names_that_mention_it(auth_client):
    names = [f["name"] for f in auth_client.get(f"{API}/foods/search?q=eggs"
                                                ).get_json()["items"]]
    assert names[0].startswith("Egg, ")
    assert not any(n.startswith(("Eggnog", "Eggplant")) for n in names[:10])


def test_search_finds_words_in_any_order_and_half_typed_ones(auth_client):
    def names(q):
        return [f["name"] for f in auth_client.get(
            f"{API}/foods/search", query_string={"q": q}).get_json()["items"]]

    assert names("salted butter")[0] == "Butter, salted"
    assert "Butter, salted" in names("butt")
    assert names("gochujang") == []


def test_search_is_bounded(auth_client, monkeypatch):
    def items(q, **kw):
        return auth_client.get(f"{API}/foods/search",
                               query_string={"q": q, **kw}).get_json()["items"]

    assert len(items("chicken", limit=9999)) == fr.SEARCH_MAX
    assert auth_client.get(f"{API}/foods/search?q=chicken").get_json()["more"] is True
    assert auth_client.get(f"{API}/foods/search?q=gochujang").get_json()["more"] is False
    assert len(items("chicken", limit=2)) == 2
    assert items("") == [] and items("b") == []

    seen = []
    ds = fr._dataset()
    monkeypatch.setattr(ds, "resolve_food", lambda t: seen.append(t) or
                        type("M", (), {"candidates": ()})())
    items("word " * 5000)
    assert len(seen[0]) <= fr._LOOKUP_TEXT_MAX


# ---- no dataset, and one that changed ----

def test_no_dataset_is_said_and_not_shown_as_finished(auth_client, make, monkeypatch):
    pid = make("Butter", food_key="usda:169640", food_key_dataset_version="v")
    _no_dataset(monkeypatch)

    assert _queue(auth_client) == {"available": False, "total": 0, "items": []}
    assert auth_client.get(f"{API}/foods/search?q=butter").get_json() == {
        "available": False, "items": [], "more": False}
    got = auth_client.get(f"{API}/products/{pid}/food-identity?suggest=1").get_json()
    assert (got["available"], got["status"], got["foodKey"], got["suggestions"]) == (
        False, "unknown", "usda:169640", [])


def test_a_dataset_that_cannot_be_read_is_not_an_empty_one(
        auth_client, app, make, monkeypatch):
    """It opened, then went bad. Good matches must not be reported as vanished."""
    pid = make("Honey", food_key="usda:169640",
               food_key_dataset_version=fr.dataset_version("usda"))
    make("Butter")
    fr.reset_cache()
    ds = fr._dataset()

    def broken(*a, **kw):
        raise RuntimeError("disk")
    monkeypatch.setattr(ds, "_query", broken)

    # The count alone too: it only looks up the names of foods already chosen.
    assert _queue(auth_client, limit=0)["available"] is False
    assert _queue(auth_client) == {"available": False, "total": 0, "items": []}
    assert auth_client.get(f"{API}/foods/search?q=butter").get_json()["available"] is False
    got = auth_client.get(f"{API}/products/{pid}/food-identity?suggest=1").get_json()
    assert got["available"] is False and got["foodKey"] == "usda:169640"


def test_one_failed_read_is_not_remembered(auth_client, app, make, monkeypatch):
    """Cached as "no such food", it would hide a good match, and stop its
    conversions, until the worker restarted."""
    version = fr.dataset_version("usda")
    pid = make("Honey", food_key="usda:169640", food_key_dataset_version=version)
    identity = f"{API}/products/{pid}/food-identity"
    assert fr.food_name("usda:169640") == "Honey"       # the name is already in memory
    ds = fr._dataset()

    def broken(*a, **kw):
        raise RuntimeError("disk")
    with monkeypatch.context() as m:
        m.setattr(ds, "food_record", broken)
        during = auth_client.get(identity).get_json()
        assert (during["available"], during["status"]) == (False, "unknown")
        put = auth_client.put(identity, json={"foodKey": "usda:169640"})
        assert put.status_code == 400 and "loaded" in put.get_json()["error"]
        assert fr.convert_amount_for_key(1, "cup", "g", "usda:169640") is None

    after = auth_client.get(identity).get_json()
    assert (after["available"], after["status"]) == (True, "current")
    assert after["food"]["name"] == "Honey"
    assert fr.convert_amount_for_key(1, "cup", "g", "usda:169640") == pytest.approx(339)


def test_choosing_without_a_dataset_gives_the_real_reason(
        auth_client, app, make, monkeypatch):
    pid = make("Honey")
    _no_dataset(monkeypatch)
    r = auth_client.put(f"{API}/products/{pid}/food-identity",
                        json={"foodKey": "usda:169640"})
    assert r.status_code == 400 and "loaded" in r.get_json()["error"]
    assert _stored(app, pid) == ("", "", False)


def test_a_dataset_change_brings_a_matched_product_back(auth_client, make, monkeypatch):
    pid = make("Honey")
    auth_client.put(f"{API}/products/{pid}/food-identity", json={"foodKey": "usda:169640"})
    assert _queue(auth_client)["total"] == 0

    monkeypatch.setattr(fr, "dataset_version", lambda provider="": "SR Legacy 2030-01")
    assert _queue(auth_client)["items"][0]["status"] == "stale"


# ---- one household at a time ----

def test_another_households_products_are_invisible_and_untouchable(
        auth_client, second_client, app, make):
    pid = make("Honey", uses=3)
    identity = f"{API}/products/{pid}/food-identity"
    token = {"restore": {"foodKey": "usda:169640", "datasetVersion": "", "dismissedAt": None},
             "replacing": {"foodKey": "", "datasetVersion": "", "dismissedAt": None}}

    assert _queue(second_client) == {"available": True, "total": 0, "items": []}
    assert second_client.get(f"{identity}?suggest=1").status_code == 404
    assert second_client.post(f"{identity}/dismiss").status_code == 404
    assert second_client.post(f"{identity}/undo", json=token).status_code == 404
    assert _stored(app, pid) == ("", "", False)
    assert _queue(auth_client)["total"] == 1


def test_the_queue_filters_products_themselves_by_household(
        auth_client, second_client, app, make):
    """Not only through their stock and use: a row of ours that points at another
    household's product (a bad import, a merge bug) must not reveal it."""
    from app.models import User
    pid = make("Honey", lots=0)
    with app.app_context():
        ours = db.session.get(Product, pid).group_id
        other = User.query.filter(User.group_id != ours).first().group_id
        db.session.add(StockLot(product_id=pid, group_id=other))
        db.session.commit()
    assert _queue(second_client)["total"] == 0
    assert _queue(auth_client)["total"] == 0       # nor does their stock count as ours


def test_the_new_endpoints_need_a_sign_in(app):
    anonymous = app.test_client()
    for url in ("/products/food-queue", "/foods/search?q=butter"):
        assert anonymous.get(API + url).status_code == 401


def test_a_read_only_key_can_look_but_not_answer(auth_client, app, make):
    pid = make("Honey")
    key = auth_client.post(f"{API}/tokens", json={
        "name": "r", "scope": "rest", "access": "read"}).get_json()["token"]
    reader = app.test_client()
    reader.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {key}"
    assert reader.get(f"{API}/products/food-queue").status_code == 200
    r = reader.post(f"{API}/products/{pid}/food-identity/dismiss")
    assert r.status_code == 403
    assert _stored(app, pid) == ("", "", False)


@pytest.mark.parametrize("name,left", [
    ("Butter 350g", "Butter"), ("Butter 350 g", "Butter"), ("Butter 350  G", "Butter"),
    ("Milk 2 L", "Milk"), ("Milk 2l", "Milk"), ("Milk 1.5 l", "Milk"), ("Milk 1,5 L", "Milk"),
    ("Milk 500ml", "Milk"), ("Wine 75 cl", "Wine"), ("Rice 1kg", "Rice"), ("Rice 0.75kg", "Rice"),
    ("Mince 2 lb", "Mince"), ("Mince 2 lbs", "Mince"), ("Mince 16oz", "Mince"),
    ("Yoghurt 4 x 125 g", "Yoghurt"), ("Yoghurt 4x125g", "Yoghurt"), ("Yoghurt 4 X 125 G", "Yoghurt"),
    ("Cola 12 x 330ml", "Cola"), ("Cola 12 pack", "Cola"), ("Cola 12pk", "Cola"),
    ("Rolls 6 pcs", "Rolls"), ("Rolls 6ct", "Rolls"), ("Rice 100000 g", "Rice"),
    ("500g Mince", "Mince"), ("Tuna (145g) in Oil", "Tuna ( ) in Oil"),
    ("Free Range Eggs 12", "Free Range Eggs"), ("Eggs 6 ", "Eggs"),
    # Not a pack size.
    ("Milk 2%", "Milk 2%"), ("Omega 3", "Omega 3"), ("7 Up", "7 Up"), ("Eggs 120", "Eggs 120"),
    ("Eggs 12 Large", "Eggs 12 Large"), ("Vitamin B12", "Vitamin B12"), ("00 Flour", "00 Flour"),
    ("Milk 2 litres", "Milk 2 litres"), ("5 Grain Bread", "5 Grain Bread"), ("", ""), (None, ""),
    # Too long for a name: left as it is, and its last word is still there.
    ("Milk 2 L " + "a" * 250 + " vegan", "Milk 2 L " + "a" * 250 + " vegan")])
def test_which_pack_sizes_are_taken_out_of_a_name(name, left):
    assert " ".join(food_queue.without_pack_size(name).split()) == left
