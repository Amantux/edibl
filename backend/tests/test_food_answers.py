"""A person's answer to "Does Moo Whole Milk count as milk?" is kept (#161).

Nobody may say yes by accident, a yes for one product must never reach another, and a
yes never hides a claim or an allergen that differs.
"""
import httpx
import pytest
from flask import g

import edibl_mcp
from app.extensions import db
from app.models import FoodConcept, Product, SameFoodAnswer, StockLot
from app.services import assistant, food_answers, food_reference, matching

API = "/api/v1"


def _left(c, lot):
    return c.get(f"{API}/stock/{lot['id']}").get_json()["quantity"]


def _need(name, **kw):
    return {"ingredients": [{"name": name, "quantity": 100, "unit": "g", **kw}]}


@pytest.fixture
def stock(auth_client, app):
    def add(name, brand=""):
        r = auth_client.post(f"{API}/stock", json={
            "productName": name, "quantity": 1000, "unit": "g"})
        assert r.status_code == 201, r.get_json()
        if brand:
            with app.app_context():
                db.session.get(Product, r.get_json()["product"]["id"]).brand = brand
                db.session.commit()
        return r.get_json()
    return add


@pytest.fixture
def ask(auth_client):
    """The near match a plan names for a need: what the app puts its question from."""
    def one(need, name=None):
        item = auth_client.post(f"{API}/plan/check", json=_need(need)).get_json()["items"][0]
        found = [n for n in item["nearMatches"] if name in (None, n["name"])]
        return item["status"], found[0] if found else None
    return one


@pytest.fixture
def answer(auth_client, ask):
    def put(need, counts, near=None, **kw):
        near = near or ask(need)[1]
        return auth_client.put(f"{API}/products/{near['productId']}/counts-as", json={
            "need": need, "counts": counts, "state": near["state"], **kw})
    return put


def _status(c, need):
    return c.post(f"{API}/plan/check", json=_need(need)).get_json()["items"][0]["status"]


def _cook(c, need):
    return c.post(f"{API}/plan/cook", json=_need(need)).get_json()["cooked"][0]


def test_a_yes_is_asked_once_and_counts_everywhere(auth_client, stock, ask, answer):
    lot = stock("Moo Whole Milk")
    status, near = ask("milk")
    assert status == "check"
    assert near["question"] == "You have Moo Whole Milk. Does it count as milk?"
    assert _cook(auth_client, "milk")["nearMatches"] == [near]
    assert answer("milk", True, near).get_json() == {"before": None}
    assert _status(auth_client, "milk") == "have"
    assert _status(auth_client, "Milks") == "have"           # one question, not two
    assert auth_client.get(f"{API}/have?ingredient=milk").get_json()["have"] is True
    assert _cook(auth_client, "milk")["consumed"] == 100
    assert _left(auth_client, lot) == 900


def test_a_no_is_not_asked_again_and_is_not_offered(auth_client, stock, ask, answer):
    lot = stock("Moo Whole Milk")
    answer("milk", False)
    assert ask("milk") == ("missing", None)
    row = _cook(auth_client, "milk")
    assert (row["status"], row["consumed"]) == ("unmatched", 0)
    assert _left(auth_client, lot) == 1000
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"items": [{"name": "milk"}]})
    auth_client.post(f"{API}/plan/order")
    listed = auth_client.get(f"{API}/shopping").get_json()
    rows = listed if isinstance(listed, list) else listed["items"]
    assert [r["name"] for r in rows] == ["milk"] and "Moo" not in rows[0]["note"]


def test_a_no_also_beats_the_very_same_name(auth_client, stock, answer):
    """And then the ordinary one is taken, without a question which "Milk" is meant."""
    oat = stock("Milk", brand="Oatly")
    near = {"productId": oat["product"]["id"]}
    near["state"] = auth_client.get(
        f"{API}/products/{near['productId']}/counts-as").get_json()["state"]
    answer("milk", False, near)
    assert _status(auth_client, "milk") == "missing"
    # It can still be used up by its own name: that is asked, and not refused.
    r = auth_client.post(f"{API}/stock/consume", json={"name": "Milk", "quantity": 1})
    assert r.status_code == 409
    cow = stock("Milk")
    assert cow["product"]["id"] != oat["product"]["id"]
    assert _cook(auth_client, "milk")["consumed"] == 100
    assert (_left(auth_client, oat), _left(auth_client, cow)) == (1000, 900)


def _product(app, gid, name, **kw):
    """A product of its own, also when there is one of that name."""
    with app.app_context():
        p = Product(name=name, group_id=gid, item_type="food", **kw)
        db.session.add(p)
        db.session.commit()
        return p.id


def _state(c, pid):
    return c.get(f"{API}/products/{pid}/counts-as").get_json()["state"]


def test_a_yes_does_not_reach_a_product_that_looks_just_the_same(auth_client, app, gid, answer):
    one, two = (_product(app, gid, "Moo Whole Milk") for _ in range(2))
    assert _state(auth_client, one) == _state(auth_client, two)
    assert answer("milk", True, {"productId": two, "state": _state(auth_client, two)}).status_code == 200
    with app.app_context():
        assert {c.product.id: c.same for c in matching.match_products(gid, "milk")} == {
            one: False, two: True}


def test_what_was_refused_is_no_rival_and_no_offer(auth_client, app, gid, answer):
    refused = _product(app, gid, "Milk")
    answer("milk", False, {"productId": refused, "state": _state(auth_client, refused)})
    with app.app_context():
        [c] = matching.match_products(gid, "milk")
        assert (c.refused, c.unsure) == (True, False)
    # Cooking does not offer it, though using it up by its own name would.
    auth_client.post(f"{API}/stock", json={"productId": refused, "quantity": 1000, "unit": "g"})
    row = _cook(auth_client, "milk")
    assert row["status"] == "unmatched" and "candidates" not in row
    # Another "Milk" is taken, without asking which one, also next to a third milk.
    milk = _product(app, gid, "Milk")
    _product(app, gid, "Whole Milk", family="Milk")
    with app.app_context():
        found = matching.resolve_for_mutation(gid, "milk")
        assert found.product is not None and found.product.id == milk


def test_what_was_refused_is_not_offered_for_using_up(auth_client, stock, answer):
    stock("Moo Whole Milk")
    assert auth_client.post(f"{API}/stock/consume", json={"name": "milk", "quantity": 1}).status_code == 409
    answer("milk", False)
    assert auth_client.post(f"{API}/stock/consume", json={"name": "milk", "quantity": 1}).status_code == 404


def test_something_that_differs_always_has_a_sentence(app):
    with app.app_context():
        said = food_answers.warning("peanut butter", Product(name="Peanut Butter"),
                                    {"there:x": "peanut butter"})
    assert said == "By their names, Peanut Butter and peanut butter are two foods. " \
                   "Count it as peanut butter anyway?"


def test_a_yes_reaches_no_other_product_need_or_household(
        auth_client, second_client, app, stock, ask, answer):
    first, second = stock("Moo Whole Milk"), stock("Zed Whole Milk")
    with app.app_context():
        # The same food, and the same group: neither carries a yes along.
        for lot in (first, second):
            db.session.get(Product, lot["product"]["id"]).family = "Milk"
        db.session.commit()
    answer("milk", True, ask("milk", "Moo Whole Milk")[1])
    item = auth_client.post(f"{API}/plan/check", json=_need("milk", quantity=1500)).get_json()["items"][0]
    assert item["onHand"] == 1000 and item["status"] == "check"
    assert [n["name"] for n in item["nearMatches"]] == ["Zed Whole Milk"]
    assert ask("skimmed milk", "Moo Whole Milk")[0] != "have"
    # Another household, with a product of the very same name.
    r = second_client.post(f"{API}/stock", json={
        "productName": "Moo Whole Milk", "quantity": 1000, "unit": "g"})
    assert r.status_code == 201
    assert _status(second_client, "milk") == "check"
    url = f"{API}/products/{first['product']['id']}/counts-as"
    assert second_client.get(url).status_code == 404
    assert second_client.put(url, json={"need": "milk", "counts": False, "state": "x"}).status_code == 404
    assert second_client.delete(f"{url}?need=milk").status_code == 404
    assert auth_client.get(url).get_json()["answers"] == [{"need": "milk", "counts": True, "via": ""}]


@pytest.mark.parametrize("body", [
    {}, {"counts": True}, {"need": "milk"}, {"need": "milk", "counts": "true"},
    {"need": "milk", "counts": 1}, {"need": "milk", "counts": None}, {"need": "", "counts": True},
    {"need": "milk " * 60, "counts": True}, {"need": "milk", "counts": True, "state": None}])
def test_nothing_left_out_or_misspelt_is_a_yes(auth_client, app, stock, ask, body):
    stock("Moo Whole Milk")
    near = ask("milk")[1]
    r = auth_client.put(f"{API}/products/{near['productId']}/counts-as",
                        json={"state": near["state"], **body})
    assert r.status_code == 400
    with app.app_context():
        assert db.session.query(SameFoodAnswer).count() == 0


@pytest.mark.parametrize("need,name,brand,says", [
    ("vegan butter", "Butter", "", "You need vegan, and Butter doesn’t say it is. It contains milk."),
    ("milk", "Alpro Soya Milk", "", "Alpro Soya Milk is soy milk. It contains soybeans."),
    ("milk", "Milk", "Oatly", "Milk (Oatly) is by Oatly, who make special versions"),
    ("milk", "Oat Milk", "", "By their names, Oat Milk and milk are two foods."),
    ("garlic", "Garlic Powder", "", "By their names, Garlic Powder and garlic are two foods."),
    ("chocolate", "Moo Hazelnut Chocolate", "", "contains tree nuts."),
])
def test_what_differs_needs_a_second_yes_to_a_sentence_that_says_so(
        auth_client, stock, need, name, brand, says):
    lot = stock(name, brand=brand)
    url = f"{API}/products/{lot['product']['id']}/counts-as"
    body = {"need": need, "counts": True, "state": auth_client.get(url).get_json()["state"]}
    r = auth_client.put(url, json=body)
    assert r.status_code == 409 and r.get_json()["code"] == "differs"
    warning = r.get_json()["error"]
    assert says in warning and warning.endswith(f"Count it as {need} anyway?")
    for other in (True, "yes", "Count it anyway?"):
        assert auth_client.put(url, json={**body, "accepted": other}).status_code == 409
    assert _status(auth_client, need) != "have"
    assert auth_client.put(url, json={**body, "accepted": warning}).status_code == 200
    assert _status(auth_client, need) == "have"
    # "No" needs no second sentence.
    assert auth_client.put(url, json={**body, "counts": False, "shown": True}).status_code == 200
    assert _status(auth_client, need) == "missing"


@pytest.mark.parametrize("state,says", [("contains", "contains milk"), ("may_contain", "may contain milk")])
def test_the_label_speaks_against_a_claim(auth_client, app, stock, state, says):
    lot = stock("Moo Dairy-free Spread")
    with app.app_context():
        db.session.get(Product, lot["product"]["id"]).label_allergens = {
            "rulesetVersion": "1", "verdicts": [{"allergen": "milk", "state": state},
                                                {"allergen": "off:celery", "state": "contains"}]}
        db.session.commit()
    url = f"{API}/products/{lot['product']['id']}/counts-as"
    r = auth_client.put(url, json={"need": "dairy-free spread", "counts": True,
                                   "state": auth_client.get(url).get_json()["state"]})
    assert r.status_code == 409 and says in r.get_json()["error"]


def _rename(p):
    p.name = "Moo Whole Milk Drink"


def _brand(p):
    p.brand = "Moo"


def _family(p):
    p.family = "Dairy"


def _group(p):
    concept = FoodConcept(canonical_name="Dairy", group_id=p.group_id)
    db.session.add(concept)
    db.session.flush()
    p.concept_id = concept.id


def _food(p):
    p.food_key = "sr:171265"


def _label(p):
    p.label_allergens = {"rulesetVersion": "1", "verdicts": [
        {"allergen": "tree_nuts", "state": "may_contain"}]}


@pytest.mark.parametrize("change", [_rename, _brand, _family, _group, _food, _label])
@pytest.mark.parametrize("counts", [True, False])
def test_a_changed_product_is_asked_about_again(auth_client, app, stock, ask, answer, change, counts):
    lot = stock("Moo Whole Milk")
    near = ask("milk")[1]
    answer("milk", counts, near)
    with app.app_context():
        change(db.session.get(Product, lot["product"]["id"]))
        db.session.commit()
    status, again = ask("milk")
    assert status in ("check", "missing") and again["state"] != near["state"]
    assert auth_client.get(f"{API}/products/{lot['product']['id']}/counts-as").get_json()["answers"] == []
    # An answer to the question as it was on somebody's screen is too late.
    r = answer("milk", True, near)
    assert r.status_code == 409 and r.get_json()["code"] == "changed"
    assert _status(auth_client, "milk") != "have"


def test_a_label_that_was_read_and_says_nothing_new_asks_nothing(auth_client, app, stock, answer):
    lot = stock("Moo Whole Milk")
    answer("milk", True)
    with app.app_context():
        db.session.get(Product, lot["product"]["id"]).label_allergens = {
            "rulesetVersion": "1", "verdicts": [{"allergen": "egg", "state": "unknown"}]}
        db.session.commit()
    assert _status(auth_client, "milk") == "have"


def test_a_difference_edibl_learns_of_later_is_asked_about(auth_client, monkeypatch, stock, answer):
    stock("Moo Whole Milk")
    answer("milk", True)
    monkeypatch.setattr(food_answers, "differences", lambda need, p: {"there:vegan": "vegan"})
    assert _status(auth_client, "milk") != "have"


def test_without_the_dataset_a_yes_is_not_taken_and_an_old_one_holds(
        auth_client, monkeypatch, stock, ask, answer):
    stock("Moo Whole Milk")
    near = ask("milk")[1]

    def gone(*a, **kw):
        raise food_reference.ReferenceUnavailable("gone")
    with monkeypatch.context() as m:
        m.setattr(food_answers, "differences", gone)
        r = answer("milk", True, near)
        assert r.status_code == 409 and r.get_json()["code"] == "unavailable"
    answer("milk", True, near)
    monkeypatch.setattr(food_answers, "differences", gone)
    assert _status(auth_client, "milk") == "have"


def test_changing_an_answer_says_what_to_put_back(auth_client, stock, ask, answer):
    lot = stock("Butter")
    near = ask("vegan butter")[1]
    url = f"{API}/products/{lot['product']['id']}/counts-as"
    warning = answer("vegan butter", True, near).get_json()["error"]
    answer("vegan butter", True, near, accepted=warning)
    before = answer("vegan butter", False, near, shown=True).get_json()["before"]
    assert before == {"counts": True, "accepted": warning, "via": ""}
    assert answer("vegan butter", near=near, shown=False, **before).status_code == 200
    assert _status(auth_client, "vegan butter") == "have"
    assert auth_client.delete(f"{url}?need=vegan butter").status_code == 204
    assert ask("vegan butter")[0] == "missing" and ask("vegan butter")[1]


def _file_shopping(c):
    item = c.post(f"{API}/shopping", json={"name": "white bread", "quantity": 1, "unit": "count"})
    return c.post(f"{API}/shopping/move-to-stock", json={"item_ids": [item.get_json()["id"]]})


def _file_detected(c, how):
    body = {"items": [{"name": "white bread", "quantity": 1, "unit": "count"}]}
    [found] = c.post(f"{API}/stock/detect", json=body).get_json()["detections"]
    return c.post(f"{API}/stock/detections/{found['id']}/confirm", json={}) if how == "one" else \
        c.post(f"{API}/stock/detections/confirm", json={"ids": [found["id"]]})


BREAD = {"name": "white bread", "quantity": 1, "unit": "count"}
FILE = {
    "shopping": _file_shopping,
    "a receipt or photo": lambda c: _file_detected(c, "one"),
    "a whole receipt": lambda c: _file_detected(c, "all"),
    "the form": lambda c: c.post(f"{API}/stock", json={**BREAD, "productName": "white bread"}),
    "many at once": lambda c: c.post(f"{API}/stock/bulk", json={"items": [BREAD]}),
    "cooked": lambda c: c.post(f"{API}/stock/transform", json={"sources": [], "products": [BREAD]}),
    "an import": lambda c: c.post(f"{API}/import", json={"stock": [
        {"product": {"name": "white bread"}, "quantity": 1}]}),
    "the chat": None,
    "the undo of the chat": lambda c: c.post(f"{API}/assistant/undo", json={"undo": {
        "op": "recreate_lot", "lot": {"name": "white bread", "quantity": 1}}}),
}


@pytest.mark.parametrize("way", FILE)
@pytest.mark.parametrize("name,brand", [("Gluten Free Bread", ""), ("White Bread", "Schar")])
def test_new_food_is_filed_as_what_it_is_and_not_as_what_counts_as_it(
        auth_client, app, gid, stock, answer, way, name, brand):
    """Or a coeliac's plan would say that there is gluten-free bread."""
    lot = stock(name, brand=brand)
    pid = lot["product"]["id"]
    near = {"productId": pid, "state": _state(auth_client, pid)}
    warning = answer("white bread", True, near).get_json()["error"]
    assert answer("white bread", True, near, accepted=warning).status_code == 200
    assert _status(auth_client, "white bread") == "have"
    if way == "the chat":
        with app.app_context():
            assistant.h_add_stock(gid, "white bread")
    else:
        r = FILE[way](auth_client)
        assert r.status_code in (200, 201), r.get_json()
    with app.app_context():
        lots = db.session.query(StockLot).filter_by(group_id=gid).all()
        assert len(lots) == 2
        [new] = [s for s in lots if s.id != lot["id"]]
        assert new.product_id != pid and new.product.name == "white bread"
        assert not new.product.brand


def test_what_only_counts_as_it_is_no_staple_and_in_no_group(auth_client, app, gid, stock, answer):
    pid = stock("Gluten Free Bread")["product"]["id"]
    near = {"productId": pid, "state": _state(auth_client, pid)}
    answer("white bread", True, near, accepted=answer("white bread", True, near).get_json()["error"])
    with app.app_context():
        said = assistant.h_set_staple(gid, "white bread")
        assert "Couldn't find" in said and "Gluten Free Bread" in said
        assert "Couldn't find" in assistant.h_group_products(gid, "Wheat", ["white bread"])
        p = db.session.get(Product, pid)
        assert not p.staple and p.family != "Wheat"


def test_a_word_nobody_has_read_takes_a_second_yes(auth_client, stock, ask, answer):
    """Peanut butter, in German."""
    stock("Erdnussbutter")
    status, near = ask("butter")
    r = answer("butter", True, near)
    assert status == "check" and r.status_code == 409 and "erdnussbutter" in r.get_json()["error"]
    assert answer("butter", True, near, accepted=r.get_json()["error"]).status_code == 200


def test_new_stock_is_not_filed_under_what_only_counts_as_it(auth_client, stock, ask, answer):
    stock("Butter")
    near = ask("vegan butter")[1]
    answer("vegan butter", True, near, accepted=answer("vegan butter", True, near).get_json()["error"])
    r = auth_client.post(f"{API}/stock/detect", json={"items": [{"name": "vegan butter"}]})
    assert r.status_code == 201, r.get_json()
    assert r.get_json()["detections"][0].get("matchedProductId") is None


def test_the_answers_go_with_the_product(auth_client, app):
    pid = auth_client.post(f"{API}/products", json={"name": "Moo Whole Milk"}).get_json()["id"]
    url = f"{API}/products/{pid}/counts-as"
    state = auth_client.get(url).get_json()["state"]
    r = auth_client.put(url, json={"need": "milk", "counts": True, "state": state})
    assert r.status_code == 200
    assert auth_client.delete(f"{API}/products/{pid}").status_code == 204
    with app.app_context():
        assert db.session.query(SameFoodAnswer).count() == 0


def test_a_read_only_key_cannot_answer(auth_client, client, stock, ask):
    stock("Moo Whole Milk")
    near = ask("milk")[1]
    key = auth_client.post(f"{API}/tokens", json={"name": "r", "scope": "rest", "access": "read"})
    assert key.status_code in (200, 201), key.get_json()
    r = client.put(f"{API}/products/{near['productId']}/counts-as",
                   json={"need": "milk", "counts": True, "state": near["state"]},
                   headers={"Authorization": f"Bearer {key.get_json()['token']}"})
    assert r.status_code == 403


def test_an_api_key_cannot_give_the_second_yes_and_is_named(auth_client, client, stock, ask):
    """Another app can hold a key that writes. What it answers is marked, and not more."""
    stock("Moo Whole Milk")
    butter = stock("Butter")
    key = auth_client.post(f"{API}/tokens", json={"name": "w", "scope": "full", "access": "write"})
    other = client.application.test_client()
    head = {"Authorization": f"Bearer {key.get_json()['token']}"}
    near = ask("milk")[1]
    r = other.put(f"{API}/products/{near['productId']}/counts-as", headers=head,
                  json={"need": "milk", "counts": True, "state": near["state"]})
    assert r.status_code == 200
    page = auth_client.get(f"{API}/products/{near['productId']}/counts-as").get_json()
    assert page["answers"] == [{"need": "milk", "counts": True, "via": "key"}]
    url = f"{API}/products/{butter['product']['id']}/counts-as"
    body = {"need": "vegan butter", "counts": True, "state": auth_client.get(url).get_json()["state"]}
    warning = other.put(url, headers=head, json=body).get_json()["error"]
    assert other.put(url, headers=head, json={**body, "accepted": warning}).status_code == 409
    assert _status(auth_client, "vegan butter") == "missing"


# --- the assistant and MCP: only what the person said, and never the second yes ---

def _chat(app, gid, monkeypatch, messages, **args):
    """One tool call in a chat that went like `messages`."""
    actions = []

    def loop(gid, messages, cfg, actions, purpose="chat"):
        return assistant._run_tool(gid, "remember_same_food", args, actions), {}
    monkeypatch.setattr(assistant, "_loop_openai_style", loop)
    monkeypatch.setattr(assistant, "_cfg", lambda gid: {"provider": "openai", "model": "m"})
    monkeypatch.setattr(assistant, "_assert_base_url_ok", lambda cfg: None)
    with app.test_request_context():
        out = assistant.run_chat(gid, messages)
        actions = out["actions"]
    return out["reply"], actions


YES = {"product": "Moo Whole Milk", "need": "milk", "counts": True}
ASKED = "You have Moo Whole Milk. Does it count as milk?"


def _talk(asked, reply):
    return [{"role": "assistant", "content": asked}, {"role": "user", "content": reply}]


@pytest.mark.parametrize("messages", [
    [{"role": "user", "content": "Do I have milk?"}],
    # What the person asks or says themselves is no answer to a question.
    [{"role": "user", "content": ASKED}],
    [{"role": "user", "content": "The moo whole milk counts as milk."}],
    [{"role": "user", "content": ASKED}, {"role": "user", "content": "yes"}],
    _talk("You have Moo Whole Milk, bread and milk chocolate.", "Can I make pancakes with milk?"),
    # Another product, another food, or more than one question.
    _talk("You have Oat Milk. Does it count as milk?", "yes"),
    _talk("You have Zed Moo Whole Milk. Does it count as milk?", "yes"),
    _talk("You have Moo Whole Milk and Oat Milk. Does Oat Milk count as milk?", "yes"),
    _talk("Moo Whole Milk is on your list. The drink in the fridge: does it count as milk?", "yes"),
    _talk("Does Moo Whole Milk count as milk chocolate?", "yes"),
    _talk("Does Oat Milk count as milk? Does Moo Whole Milk count as milk?", "yes"),
    _talk(ASKED + " Or shall I add milk to your list?", "yes"),
    _talk(ASKED + " Say yes if I may add bread to your list.", "yes"),
    # Not a plain yes.
    _talk(ASKED, "no thanks, add bread to my list"),
    _talk(ASKED, "What is expiring?"),
    _talk(ASKED, "yes, but only for baking"),
    _talk(ASKED, "ja"),
    [{"role": "assistant", "content": ASKED}],
    [*_talk(ASKED, "Wait."), *_talk("Sure.", "yes")]])
def test_the_assistant_cannot_answer_for_the_person(auth_client, app, gid, monkeypatch, stock, messages):
    stock("Moo Whole Milk")
    reply, _ = _chat(app, gid, monkeypatch, messages, **YES)
    assert "has not been asked" in reply and "Does Moo Whole Milk count as milk?" in reply
    assert _status(auth_client, "milk") == "check"


@pytest.mark.parametrize("asked,reply,counts", [
    (ASKED, "yes", True), (ASKED, "Yes, it does. Add bread to my list.", True),
    ("Sure!\n\nDoes **Moo Whole Milk** count as “milk”?", "Yep", True),
    (ASKED, "No.", False), (ASKED, "no, it doesn’t", False)])
def test_the_assistant_saves_what_the_person_said(
        auth_client, app, gid, monkeypatch, stock, asked, reply, counts):
    stock("Moo Whole Milk")
    said, actions = _chat(app, gid, monkeypatch, _talk(asked, reply), **{**YES, "counts": counts})
    assert said == f"Moo Whole Milk {'counts' if counts else 'does not count'} as milk from now on."
    assert _status(auth_client, "milk") == ("have" if counts else "missing")
    r = auth_client.post(f"{API}/assistant/undo", json={"undo": actions[0]["undo"]})
    assert r.status_code == 200 and _status(auth_client, "milk") == "check"


@pytest.mark.parametrize("reply", ["no thanks, add bread to my list", "no idea", "yes", "no, it does"])
def test_the_assistant_takes_no_other_reply_for_a_no(auth_client, app, gid, monkeypatch, stock, reply):
    stock("Moo Whole Milk")
    said, _ = _chat(app, gid, monkeypatch, _talk(ASKED, reply), **{**YES, "counts": False})
    assert "Nothing was saved" in said and _status(auth_client, "milk") == "check"


def test_the_assistant_cannot_give_the_second_yes(auth_client, app, gid, monkeypatch, stock):
    stock("Butter")
    reply, actions = _chat(app, gid, monkeypatch, _talk("Does Butter count as vegan butter?", "yes"),
                           product="Butter", need="vegan butter", counts=True)
    assert "doesn’t say it is" in reply and "You cannot answer this for the user" in reply
    assert not actions[0]["undoable"] and _status(auth_client, "vegan butter") == "missing"


# --- somebody else's answer is not replaced unseen ---

def test_an_old_page_does_not_replace_an_answer_it_does_not_show(auth_client, stock, ask, answer):
    stock("Moo Whole Milk")
    near = ask("milk")[1]                       # open on two phones
    url = f"{API}/products/{near['productId']}/counts-as"
    assert answer("milk", False, near).status_code == 200
    for shown in ({}, {"shown": None}, {"shown": True}):
        r = answer("milk", True, near, **shown)
        assert r.status_code == 409 and r.get_json()["code"] == "answered"
        assert "doesn’t count as milk" in r.get_json()["error"]
    assert _status(auth_client, "milk") == "missing"
    assert answer("milk", False, near).get_json()["before"]["counts"] is False      # agrees
    # Taking back an answer that is no longer there does not take back the other one.
    assert auth_client.delete(f"{url}?need=milk&counts=true").status_code == 409
    assert auth_client.get(url).get_json()["answers"][0]["counts"] is False
    assert answer("milk", True, near, shown=False).status_code == 200
    assert auth_client.delete(f"{url}?need=milk&counts=true").status_code == 204
    assert _status(auth_client, "milk") == "check"


def test_neither_the_assistant_nor_its_undo_replaces_an_answer(
        auth_client, app, gid, monkeypatch, stock, ask, answer):
    stock("Moo Whole Milk")
    near = ask("milk")[1]
    _, actions = _chat(app, gid, monkeypatch, _talk(ASKED, "yes"), **YES)
    assert answer("milk", False, near, shown=True).status_code == 200
    r = auth_client.post(f"{API}/assistant/undo", json={"undo": actions[0]["undo"]})
    assert "Nothing was undone" in r.get_json()["message"]
    said, _ = _chat(app, gid, monkeypatch, _talk(ASKED, "yes"), **YES)
    assert "Nothing was saved: Somebody answered this already" in said
    assert _status(auth_client, "milk") == "missing"


@pytest.fixture
def key(auth_client, client):
    """Another app, with a key that writes."""
    made = auth_client.post(f"{API}/tokens", json={"name": "w", "scope": "full", "access": "write"})
    head = {"Authorization": f"Bearer {made.get_json()['token']}"}
    other = client.application.test_client()
    return lambda path, body: other.post(API + path, headers=head, json=body)


def test_an_answer_in_the_chat_of_another_app_is_marked(app, gid, stock):
    pid = stock("Moo Whole Milk")["product"]["id"]
    with app.test_request_context():
        g.token_access, g.chat_said = "write", (ASKED, "yes")
        assert "from now on" in assistant.h_remember_same_food(gid, **YES)[0]
        assert food_answers.out(db.session.get(Product, pid))[0]["via"] == "key"


def test_the_undo_of_the_chat_cannot_give_the_second_yes(auth_client, stock, answer, key):
    lot, moo = stock("Butter"), stock("Moo Whole Milk")
    url = f"{API}/products/{lot['product']['id']}/counts-as"
    near = {"productId": lot["product"]["id"], "state": auth_client.get(url).get_json()["state"]}
    warning = answer("vegan butter", True, near).get_json()["error"]
    undo = {"op": "restore_same_food", "productId": near["productId"], "need": "vegan butter",
            "counts": None, "before": {"counts": True, "accepted": warning, "via": ""}}
    for post in (key, lambda path, body: auth_client.post(API + path, json=body)):
        assert post("/assistant/undo", {"undo": undo}).status_code == 200
        assert _status(auth_client, "vegan butter") == "missing"
    # One that needs no second yes comes back, with the mark of the key.
    undo = {**undo, "productId": moo["product"]["id"], "need": "milk"}
    assert key("/assistant/undo", {"undo": undo}).status_code == 200
    said = auth_client.get(f"{API}/products/{undo['productId']}/counts-as").get_json()["answers"]
    assert said == [{"need": "milk", "counts": True, "via": "key"}]


def test_mcp_asks_first_and_cannot_give_the_second_yes(auth_client, monkeypatch, stock, ask):
    def put(path, json=None):
        r = auth_client.put(API + path, json=json)
        if r.status_code >= 400:
            raise httpx.HTTPStatusError("no", request=httpx.Request("PUT", "http://x"),
                                        response=httpx.Response(r.status_code, json=r.get_json()))
        return r.get_json()
    monkeypatch.setattr(edibl_mcp, "_put", put)
    tool = getattr(edibl_mcp.remember_same_food, "fn", edibl_mcp.remember_same_food)
    lot = stock("Moo Whole Milk")
    stock("Butter")
    near = ask("milk")[1]
    args = (near["productId"], "milk", True, near["state"])
    assert "Nothing has been saved" in tool(*args) and _status(auth_client, "milk") == "check"
    assert tool(*args, confirm=True).startswith("Saved") and _status(auth_client, "milk") == "have"
    # It took nothing, and the product says how the answer came. A change here is a person's.
    assert _left(auth_client, lot) == 1000
    url = f"{API}/products/{near['productId']}/counts-as"
    assert auth_client.get(url).get_json()["answers"][0]["via"] == "mcp"
    r = auth_client.put(url, json={"need": "milk", "counts": False, "shown": True, "state": near["state"]})
    assert r.get_json()["before"] == {"counts": True, "accepted": "", "via": "mcp"}
    assert auth_client.get(url).get_json()["answers"] == [{"need": "milk", "counts": False, "via": ""}]
    near = ask("vegan butter", "Butter")[1]
    said = tool(near["productId"], "vegan butter", True, near["state"], confirm=True)
    assert "Nothing was saved" in said and "doesn’t say it is" in said
    assert _status(auth_client, "vegan butter") == "missing"
    assert "accepted" not in str(edibl_mcp.remember_same_food.__annotations__)
    assert "remember_same_food" not in edibl_mcp.READ_TOOLS
