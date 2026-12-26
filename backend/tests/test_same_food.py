"""Stock covers a need only if it is the same food (#161): "Milk" is not "soya milk".

Three answers: "have", "missing" (another food, named), and "check" (nothing known says
whether it is the same, so a person is asked). Only "have" may count or be taken.
"""
import httpx
import pytest

import edibl_mcp
from app.extensions import db
from app.models import FoodConcept, Product
from app.services import assistant, same_food

API = "/api/v1"
OTHER_FOODS = [("soya milk", "Milk"), ("oat milk", "Milk"), ("vegan butter", "Butter"),
               ("gluten-free flour", "Flour"), ("milk", "Oat Milk"), ("flour", "Gluten-Free Flour")]


def _fn(tool):
    return getattr(tool, "fn", tool)


@pytest.fixture
def mcp(auth_client, monkeypatch):
    def ask(method, path, **kw):
        r = getattr(auth_client, method)(API + path, **kw)
        if r.status_code >= 400:
            raise httpx.HTTPStatusError("no", request=httpx.Request("GET", "http://x"),
                                        response=httpx.Response(r.status_code))
        return r.get_json()
    monkeypatch.setattr(edibl_mcp, "_get", lambda path, params=None, **kw: ask(
        "get", path, query_string=params or {}))
    monkeypatch.setattr(edibl_mcp, "_post", lambda path, json=None: ask(
        "post", path, json=json or {}))
    return edibl_mcp


@pytest.fixture
def stock(auth_client, app):
    def add(name, quantity=1000, unit="g", brand="", **kw):
        r = auth_client.post(f"{API}/stock", json={
            "productName": name, "quantity": quantity, "unit": unit, **kw})
        assert r.status_code == 201, r.get_json()
        lot = r.get_json()
        if brand:
            with app.app_context():
                db.session.get(Product, lot["product"]["id"]).brand = brand
                db.session.commit()
        return lot
    return add


def _left(c, lot):
    return c.get(f"{API}/stock/{lot['id']}").get_json()["quantity"]


def _need(name, **kw):
    return {"ingredients": [{"name": name, "quantity": 100, "unit": "g", **kw}]}


def _plan(c, name, **kw):
    r = c.post(f"{API}/integrations/mymeal/plan", json={"items": _need(name, **kw)["ingredients"]})
    assert r.status_code == 201
    return c.get(f"{API}/plan").get_json()


# ---- the rule ----

@pytest.mark.parametrize("need, name", [
    ("milk", "Whole milk"), ("eggs", "Free range eggs"), ("soya milk", "Soy milk"),
    ("vegan butter", "Butter, vegan"), ("butter", "Unsalted Butter"), ("onion", "Red onions"),
    ("beef mince", "Minced beef"), ("tomatoes", "Tomatoes, chopped"), ("cornflour", "Corn flour"),
    ("butter, melted", "Butter"), ("milk", "Tesco Semi Skimmed Milk 2L"),
    ("oat milk", "Oat Drink"), ("oat milk", "Oatly Oat Milk"), ("garlic cloves", "Garlic"),
])
def test_harmless_words_leave_it_the_same_food(need, name):
    assert same_food.compare(need, name) >= same_food.SAME_FOOD
    assert same_food.compare(name, need) >= same_food.SAME_FOOD or "melted" in need


@pytest.mark.parametrize("need, name", OTHER_FOODS + [
    ("dairy-free cheese", "Cheese"), ("chocolate milk", "Milk chocolate"), ("pasta", "Fresh pasta"),
    ("mint", "Mint sauce"), ("bread", "Rye Bread"), ("red onion", "White onion"),
    ("egg", "Eggplant"), ("chicken", "Halal chicken"), ("coffee", "Decaf coffee"),
    ("cream", "Coconut cream"), ("butter", "Peanut butter"), ("eggs", "Egg whites"),
    ("chocolate milk", "Large milk chocolate"),
])
def test_a_word_that_decides_makes_it_another_food_both_ways(need, name):
    assert same_food.compare(need, name) == same_food.DIFFERENT
    assert same_food.compare(name, need) == same_food.DIFFERENT


#: Every word that myMeal's `safety_words` keeps on a shopping line, so that the two agree.
SAFETY_WORDS = """vegan vegetarian veggie plant-based meatless halal kosher keto decaf
unsweetened diabetic pasteurised unpasteurised dairy-free gluten-free low-fat no-egg soya soy
oat almond coconut cashew hazelnut peanut pistachio walnut pecan macadamia nut rice pea chickpea
hemp flax lupin tofu quinoa sesame goat sheep ewe buffalo wheat rye barley spelt buckwheat corn
egg fish prawn shrimp crab lobster oyster anchovy shellfish""".split()


@pytest.mark.parametrize("word", SAFETY_WORDS)
def test_a_safety_word_never_counts(word):
    for food in ("milk", "butter", "bread"):
        assert same_food.compare(food, f"{word} {food}") < same_food.SAME_FOOD
        assert same_food.compare(f"{word} {food}", food) < same_food.SAME_FOOD


@pytest.mark.parametrize("need, name, brand", [
    ("milk", "Moo Whole Milk", ""), ("milch", "Vollmilch", ""), ("cream", "Double Cream", ""),
    ("milk", "Milk", "Oatly"), ("mozzarella", "Mozzarella", "Violife"),
    ("butter", "Naturli Butter", "Naturli"),
    # A brand nobody listed, on a food that is often replaced.
    ("honey", "Honey", "Somebody"), ("milk", "Somebody Milk", "Somebody"),
])
def test_what_nothing_is_known_about_is_asked(need, name, brand):
    assert same_food.compare(need, name, brand) == same_food.UNSURE


@pytest.mark.parametrize("need, name", [
    # An added ingredient is no variety: chestnut mushrooms, beef tomatoes.
    ("mushroom soup", "Mushroom and chestnut soup"), ("mushroom risotto", "Chestnut and mushroom risotto"),
    ("tomato soup", "Beef and tomato soup"), ("tomato soup", "Tomato soup with beef"),
    ("tomatoes", "Beef and tomatoes"), ("tomato", "Tomato, beef"),
    # A brand known for something else under the same bare name.
    ("rice", "Müller Rice"), ("eggs", "Cadbury Mini Eggs"), ("milk", "Cadbury Milk Tray"),
    ("strawberries", "Yeo Valley Strawberry"), ("garlic and herbs", "Philadelphia garlic and herbs"),
    ("chicken", "Oxo Chicken"), ("beef", "Colman's Beef"), ("sausages", "Cauldron sausages"),
    ("cauldron sausages", "sausages"), ("almonds", "Pip & Nut Almond"), ("orange", "Tropicana Orange"),
    # "Style" and "taste" are what a substitute says.
    ("cheddar", "Cheddar style slices"), ("cheddar style slices", "Cheddar slices"),
    ("butter", "Butter taste"), ("egg", "Egg style"),
    # Another food by the same words.
    ("red peppers", "Crushed red pepper"), ("peppers", "Black peppercorns"), ("onions", "Green onions"),
    ("tomatoes", "Tomato concentrate"), ("fresh coriander", "Ground coriander"),
    ("fresh basil", "Dried basil"), ("cider", "Apple cider"), ("white eggs", "Egg whites"),
    ("chicken", "Chicken skin"),
    # A kind stands in front of its food.
    ("tomato", "Tomato - beef"), ("mushroom", "Mushroom (chestnut)"), ("tomato", "Tomato salad"),
    ("orange", "Orange peel"), ("rice", "Rice sushi"), ("tomato soup", "Beef tomato soup"),
    ("tomato", "Beef – tomato"), ("tomato", "Beef: tomato"), ("mushroom", "Chestnut (mushroom)"),
    ("tomato", "Salad with tomato"), ("rice", "Sushi, rice"), ("orange", "Peel of orange"),
    ("red pepper", "Pepper"), ("peppers", "Schwartz Pepper"), ("fresh ginger", "Schwartz Ginger"),
    ("milk", "Milk Tray"), ("milk", "Milk thins"),
    # The brand of what is asked for.
    ("Cadbury Mini Eggs", "Eggs"), ("Oxo beef", "Beef"),
    ("🌶️", "❄️"), ("🥛️", "🥜️"),
    # Marks that are letters: Hindi oil and sesame, Japanese sesame and top.
    ("तेल", "तिल"), ("ごま", "こま"),
])
def test_what_only_looks_like_the_same_food_never_counts(need, name):
    assert same_food.compare(need, name) < same_food.SAME_FOOD


@pytest.mark.parametrize("name, brand", [
    ("Rice", "Müller"), ("Mini Eggs", "Cadbury"), ("Beef", "Oxo"), ("Milk", "Hershey's")])
def test_a_known_brand_on_a_food_it_is_not_known_for_is_asked(name, brand):
    assert same_food.compare(name, name, brand) == same_food.UNSURE


@pytest.mark.parametrize("name, group", [
    ("Milk", "Soy"), ("Mince", "Quorn"), ("Cream", "Coconut"), ("Cheese", "Cashew"), ("Milk", "Goat"),
    ("Milk", "Chocolate"), ("Milk", "Camel"), ("Milk", "Condensed"), ("Stock", "Fish"),
    ("Pasta", "Egg pasta"), ("Bacon", "Turkey"), ("Mince", "Pork"), ("Bread", "Coeliac"),
    ("Butter", "Margarine"), ("Flour", "Rye"), ("Egg", "Easter"), ("Pie", "Fish"), ("Salad", "Egg"),
    ("Crackers", "Cheese"), ("Dark chocolate", "Milk"), ("Milk", "Dried milk")])
def test_a_group_that_names_the_replacement_is_asked_about(name, group):
    assert same_food.compare(name, name, "", "", group) == same_food.UNSURE
    assert same_food.compare(name, name, "", group) == same_food.UNSURE


@pytest.mark.parametrize("name, group", [
    ("Whole Milk", "Milk"), ("Milk", "Dairy"), ("Cheddar", "Cheese"), ("Penne", "Pasta"),
    ("Salmon", "Fish"), ("Mince", "Meat"), ("Rice", "Pantry")])
def test_a_group_of_the_ordinary_sort_is_no_question(name, group):
    assert same_food.compare(name, name, "", "", group) >= same_food.SAME_FOOD


def test_a_kind_in_front_of_its_food_counts():
    for need, name in [("tomatoes", "Beef tomatoes"), ("mushrooms", "Chestnut mushrooms"),
                       ("rice", "Sushi rice"), ("mushrooms", "Chestnut mushrooms, sliced"),
                       ("cheddar", "Cheddar cheese"), ("peppers", "Red pepper")]:
        assert same_food.compare(need, name) >= same_food.SAME_FOOD, name


@pytest.mark.parametrize("one, other, same", [
    (("Arla", ""), ("Tesco", ""), True), (("Arla", ""), ("", ""), True),
    (("Arla", ""), ("Califia Farms Oat", ""), False), (("Arla Lactofree", ""), ("Arla", ""), False),
    (("Oatly", ""), ("", ""), False), (("Oatly", ""), ("oatly", "Soy"), True),
    (("", "Dairy"), ("", "Soy"), False), (("", ""), ("", "Soy"), False),
    (("", "Coconut"), ("", "Soy"), False), (("", "Soy"), ("", "soy"), True),
    (("Arla", ""), ("Arla", "Lactose free"), False), (("Arla", "Dairy"), ("Arla", "Soy"), False),
    (("Oatly", ""), ("Oatly", "Gluten free"), False),
    (("", "Dairy"), ("", "Vegan"), False), (("", ""), ("", "Milk"), True)])
def test_one_name_is_one_product_unless_brand_or_group_say_otherwise(one, other, same):
    assert same_food.same_product("Milk", *one, *other) is same
    assert same_food.same_product("Milk", *other, *one) is same


def test_a_mark_without_a_letter_is_no_word():
    from app.services.food_claims import _plain
    assert _plain("Butter \u0902 \u2764\ufe0f") == "butter"


def test_undo_puts_a_lot_back_in_its_own_product(auth_client, app, gid, stock):
    oat = stock("Milk", brand="Oatly")
    with app.app_context():
        _, undo = assistant.h_delete_stock(gid, oat["product"]["id"])
        assistant.apply_undo(gid, undo)
    [lot] = auth_client.get(f"{API}/stock").get_json()["items"]
    assert lot["product"]["id"] == oat["product"]["id"]


def test_stock_can_be_added_without_the_food_list(auth_client, stock, monkeypatch):
    from app.services import food_reference

    def broken(*a, **k):
        raise food_reference.ReferenceUnavailable("gone")
    stock("No sugar oat milk", brand="Oatly")
    monkeypatch.setattr(same_food, "said_by", broken)
    monkeypatch.setattr(same_food, "compare", broken)
    ids = []
    for _ in range(2):
        made = auth_client.post(f"{API}/stock", json={
            "productName": "No sugar oat milk", "brand": "Arla", "quantity": 1, "unit": "g"})
        assert made.status_code == 201
        ids.append(made.get_json()["product"]["id"])
    assert ids[0] == ids[1]


CLAIMS = """vegan|plant based|plant-based|dairy free|dairy-free|gluten free|gluten-free|GF|free from
FreeFrom|free-from|wheat free|lactose free|nut free|egg free|soy free|soya free|meat free|vegetarian
veggie|decaf|decaff|decaffeinated|caffeine free|alcohol free|alcohol-free|0.0|0.0%|0,0%|0,0
non-alcoholic|no alcohol|dealcoholised|zero alcohol|sugar free|no sugar|no added sugar|unsweetened
zero sugar|diet|zero|low salt|reduced salt|no salt|low sodium|halal|kosher|keto|diabetic|low carb
sans gluten|glutenfrei|laktosefrei|senza glutine|sin gluten|zuckerfrei|alkoholfrei|meatless|goat|oat
soya|coconut|substitute|alternative|wholemeal|low lactose|reduced sugar""".replace("\n", "|").split("|")
FOODS = """milk|butter|cheese|yogurt|cream|eggs|bread|flour|pasta|rice|sugar|salt|honey|jam|coffee|tea
tea bags|beer|wine|gin|cider|cola|soup|cereal|stock|mince|bacon|sausages|chocolate|crackers
mayonnaise|ice cream|orange juice""".replace("\n", "|").split("|")


@pytest.mark.parametrize("claim", CLAIMS)
def test_a_word_that_decides_counts_in_the_brand_too(claim):
    passed = [(food, brand) for food in FOODS for brand in (claim, f"Tesco {claim}", f"{claim} Kitchen")
              if same_food.compare(food, food.capitalize(), brand) >= same_food.SAME_FOOD]
    assert passed == []


@pytest.mark.parametrize("plain, without", [
    ("beer", "Beer 0.0"), ("beer", "Heineken 0.0 Beer"), ("red wine", "Red Wine 0.0%"),
    ("lager", "Lager 0,0%"), ("wine", "Wine 0%"), ("beer", "Beer 0.5%"),
    ("beer", "Non-alcoholic beer"), ("wine", "Dealcoholised wine")])
def test_without_alcohol_is_another_drink_both_ways(plain, without):
    assert same_food.compare(plain, without) == same_food.compare(without, plain) == same_food.DIFFERENT


def test_zero_of_something_else_is_not_said_of_alcohol():
    assert same_food.compare("alcohol-free beer", "Beer 0,0%") == same_food.SAME_WORDS
    for need, name in [("beer", "Beer 5.0%"), ("beer", "Beer 10.0%"), ("yogurt", "Yogurt 0%")]:
        assert same_food.compare(need, name) >= same_food.SAME_FOOD, name
    assert "free:alcohol" not in same_food.said_by("Milk 0.0% fat").claims
    assert "free:alcohol" not in same_food.said_by("Cola 0% sugar").claims


@pytest.mark.parametrize("name, brand", [
    ("Beer", "Lucky Saint"), ("Wine", "Eisberg"), ("Gin", "Seedlip"), ("Salt", "LoSalt"),
    ("Sugar", "Truvia"), ("Bread", "Udi's"), ("Sausages", "Tofurky"),
    ("Beer", "Somebody"), ("Wine", "Somebody"), ("Sugar", "Somebody"), ("Salt", "Somebody"),
    ("Coffee", "Somebody"), ("Cola", "Diet Coke")])
def test_a_brand_that_may_make_a_special_version_is_asked(name, brand):
    assert same_food.compare(name, name, brand) == same_food.UNSURE


@pytest.mark.parametrize("need, name", [
    ("ginger", "Ground Ginger"), ("ground ginger", "Ginger"), ("coriander", "Ground Coriander"),
    ("parsley", "Dried parsley"), ("pasta", "Penne"), ("pasta", "Spaghetti")])
def test_a_person_says_whether_this_form_will_do(need, name):
    assert same_food.compare(need, name) == same_food.UNSURE


@pytest.mark.parametrize("need, name, brand", [
    ("chopped tomatoes", "Chopped Tomatoes in Tomato Juice", ""), ("tuna", "Tuna in brine", ""),
    ("beef mince", "Lean Beef Steak Mince 5% Fat", ""), ("parmesan", "Parmigiano Reggiano", ""),
    ("oregano", "Dried Oregano", ""), ("cumin", "Ground Cumin", ""), ("eggs", "Eggs", "St Ewe"),
    ("salt", "Salt", "Maldon"), ("dried parsley", "Parsley", "Schwartz")])
def test_the_usual_way_to_buy_it_counts(need, name, brand):
    assert same_food.compare(need, name, brand) >= same_food.SAME_FOOD


@pytest.mark.parametrize("need, name", [
    ("pasta", "Gluten free penne"), ("pasta", "Red lentil penne"), ("penne", "Spaghetti"),
    ("sardines", "Sardines in tomato juice")])
def test_a_form_that_is_another_food_stays_missing(need, name):
    assert same_food.compare(need, name) == same_food.DIFFERENT


def test_ordinary_beer_is_not_taken_for_alcohol_free_beer(auth_client, stock):
    lot = stock("Beer")
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"items": [
        {"name": "beer 0.0", "quantity": 1, "unit": "g"}]})
    auth_client.post(f"{API}/plan/cook")
    assert _left(auth_client, lot) == 1000


def test_a_maker_of_replacements_in_the_name_is_asked_about():
    assert same_food.compare("butter", "Pure Butter") == same_food.UNSURE


def test_a_brand_in_its_field_is_no_question_where_nobody_replaces_the_food():
    assert same_food.compare("onions", "Somebody Onions", "Somebody") >= same_food.SAME_FOOD
    assert same_food.compare("milk", "Whole Milk", "Tesco") >= same_food.SAME_FOOD


def test_names_without_letters_are_not_all_the_same():
    assert same_food.compare("🥚", "🍞") == same_food.DIFFERENT
    assert same_food.compare("🥚", "🥚") >= same_food.SAME_FOOD


# ---- every route: another food is not had and not taken ----

@pytest.mark.parametrize("need, name", OTHER_FOODS)
@pytest.mark.parametrize("family", ["", "same group"])
def test_another_food_is_missing_and_named(auth_client, app, gid, mcp, stock, need, name, family):
    lot = stock(name, family=need if family else "")
    said = f"You have {name}; the recipe asks for {need}."
    for plan in (auth_client.post(f"{API}/plan/check", json=_need(need)).get_json(),
                 _fn(mcp.check_recipe)(_need(need)["ingredients"]),
                 _plan(auth_client, need), _plan(auth_client, need, neededBy="2030-01-01")):
        item = plan["items"][0]
        assert (item["have"], item["status"], item["onHand"]) == (False, "missing", 0)
        assert item["message"] == said and item["nearMatches"][0]["answer"] == "different"
        assert not plan["canMakeAll"] and plan["shortfall"][0]["name"] == need

    ordered = auth_client.post(f"{API}/plan/order").get_json()
    assert ordered["added"] == 1 and ordered["toCheck"] == []
    assert ordered["items"][0]["note"].endswith(f"You have {name}")

    cooked = auth_client.post(f"{API}/plan/cook", json=_need(need)).get_json()["cooked"][0]
    assert cooked["status"] == "needs_confirmation" and cooked["message"] == said
    asked = auth_client.post(f"{API}/stock/consume",
                             json={"name": need, "quantity": 100, "unit": "g"})
    assert asked.status_code == 409 and asked.get_json()["message"].startswith(f"You have {name};")
    assert "Nothing was changed" in _fn(mcp.use_stock)(need, 100)
    have = auth_client.get(f"{API}/have", query_string={"ingredient": need}).get_json()
    assert have["have"] is False and have["nearMatches"][0]["name"] == name
    assert _fn(mcp.do_i_have)(need)["message"] == f"You have {name}; you asked for {need}."
    with app.app_context():
        assert name in assistant.h_record_consumption(gid, need, 100)
        assert assistant.h_do_i_have(gid, need).startswith("No")
        db.session.commit()
    assert _left(auth_client, lot) == 1000


def test_what_may_be_it_is_asked_and_never_counted(auth_client, app, gid, mcp, stock):
    lot = stock("Moo Whole Milk")
    said = "You have Moo Whole Milk. Does it count as milk?"
    for plan in (auth_client.post(f"{API}/plan/check", json=_need("milk")).get_json(),
                 _plan(auth_client, "milk"), _plan(auth_client, "milk", neededBy="2030-01-01")):
        item = plan["items"][0]
        assert (item["have"], item["status"], item["message"]) == (False, "check", said)
        assert plan["toCheck"] == ["milk"] and plan["shortfall"] == [] and not plan["canMakeAll"]
    ordered = auth_client.post(f"{API}/plan/order").get_json()
    assert (ordered["added"], ordered["toCheck"]) == (0, ["milk"])
    cooked = auth_client.post(f"{API}/plan/cook", json=_need("milk")).get_json()["cooked"][0]
    assert (cooked["status"], cooked["message"]) == ("needs_confirmation", said)
    assert auth_client.post(f"{API}/stock/consume",
                            json={"name": "milk", "quantity": 1}).status_code == 409
    assert "Nothing was changed" in _fn(mcp.use_stock)("milk", 1)
    assert _fn(mcp.do_i_have)("milk")["have"] is False
    with app.app_context():
        assert assistant.h_do_i_have(gid, "milk") == said
        assert said in assistant.h_record_consumption(gid, "milk", 1)
        db.session.commit()
    assert _left(auth_client, lot) == 1000


def test_the_same_food_is_had_and_taken(auth_client, app, gid, mcp, stock):
    lot = stock("Whole milk")
    item = auth_client.post(f"{API}/plan/check", json=_need("milk")).get_json()["items"][0]
    assert (item["have"], item["status"], item["message"]) == (True, "have", "")
    assert _plan(auth_client, "milk", neededBy="2030-01-01")["canMakeAll"]
    auth_client.post(f"{API}/plan/cook", json=_need("milk"))
    auth_client.post(f"{API}/stock/consume", json={"name": "milk", "quantity": 100, "unit": "g"})
    _fn(mcp.use_stock)("milk", 100)
    with app.app_context():
        assistant.h_record_consumption(gid, "milk", 100)
        db.session.commit()
    assert _left(auth_client, lot) == 600


def test_dated_needs_only_use_up_the_same_food(auth_client, stock):
    stock("Oat Milk", 100)
    stock("Whole milk", 100)
    items = [{"name": "milk", "quantity": 100, "unit": "g", "neededBy": "2030-01-01"},
             {"name": "oat milk", "quantity": 100, "unit": "g", "neededBy": "2030-01-02"}]
    auth_client.post(f"{API}/integrations/mymeal/plan", json={"items": items})
    assert [i["have"] for i in auth_client.get(f"{API}/plan").get_json()["items"]] == [True, True]


def test_a_question_does_not_clear_the_plan(auth_client, stock):
    stock("Milk")
    auth_client.post(f"{API}/integrations/mymeal/plan",
                     json={"items": [{"name": "soya milk", "quantity": 0}]})
    auth_client.post(f"{API}/plan/cook", json={"clear": True})
    assert len(auth_client.get(f"{API}/plan").get_json()["planned"]) == 1


def test_what_is_used_up_is_not_offered_instead(auth_client, stock):
    lot = stock("Milk")
    auth_client.post(f"{API}/stock/{lot['id']}/consume", json={"quantity": 1000})
    cooked = auth_client.post(f"{API}/plan/cook", json=_need("soya milk")).get_json()["cooked"][0]
    assert cooked["status"] == "unmatched" and "candidates" not in cooked


def test_a_group_never_makes_it_what_was_asked_for():
    assert same_food.compare("vegan butter", "Butter", "", "", "Vegan butter") == same_food.DIFFERENT
    assert same_food.compare("butter", "Unsalted Butter", "", "", "Vegan") == same_food.DIFFERENT


# ---- answers that would only ask again ----

def test_the_same_name_by_a_maker_of_replacements_can_still_be_used(auth_client, app, gid, mcp,
                                                                    stock):
    lot = stock("Milk", brand="Oatly")
    item = auth_client.post(f"{API}/plan/check", json=_need("milk")).get_json()["items"][0]
    assert item["message"] == "You have Milk (Oatly). Does it count as milk?"
    assert f"name='{lot['id']}'" in _fn(mcp.use_stock)("milk", 1)
    assert _fn(mcp.use_stock)(lot["id"], 100).startswith("Used")
    with app.app_context():
        pid = lot["product"]["id"]
        assert f"name='{pid}'" in assistant.h_record_consumption(gid, "milk", 100)
        assistant.h_record_consumption(gid, pid, 100)
        db.session.commit()
    assert _left(auth_client, lot) == 800


# ---- what a person said comes first, but not before a claim ----

def _alias(app, lot, alias):
    with app.app_context():
        p = db.session.get(Product, lot["product"]["id"])
        c = FoodConcept(canonical_name=p.name, aliases=[alias], group_id=p.group_id)
        db.session.add(c)
        p.concept = c
        db.session.commit()


def test_an_alias_counts_unless_a_claim_differs(auth_client, app, stock):
    _alias(app, stock("Scallions"), "green onion")
    _alias(app, stock("Butter"), "vegan spread")

    def have(name):
        return auth_client.get(f"{API}/have", query_string={"ingredient": name}).get_json()["have"]
    assert have("green onions") is True
    assert have("vegan spread") is False


def test_an_alias_of_the_group_does_not_make_a_plant_drink_milk(auth_client, app, stock):
    _alias(app, stock("Oatly", brand="Oatly"), "milk")
    got = auth_client.get(f"{API}/have", query_string={"ingredient": "milk"}).get_json()
    assert got["have"] is False and got["nearMatches"][0]["name"] == "Oatly"


def test_an_alias_in_other_letters_is_only_that_alias(auth_client, app, stock):
    _alias(app, stock("Whole milk"), "牛奶")

    def have(name):
        return auth_client.get(f"{API}/have", query_string={"ingredient": name}).get_json()["have"]
    assert have("牛奶") is True
    assert have("豆奶") is False


def test_without_the_food_list_only_the_same_name_counts(auth_client, stock, monkeypatch):
    from app.services import food_reference

    def broken(*a, **k):
        raise food_reference.ReferenceUnavailable("gone")
    stock("соевое молоко")
    stock("Bread", family="Vegan")
    stock("Rice")
    monkeypatch.setattr(same_food, "said_by", broken)
    monkeypatch.setattr(same_food, "compare", broken)

    def have(name):
        return auth_client.get(f"{API}/have", query_string={"ingredient": name}).get_json()["have"]
    assert [have(n) for n in ("rice", "bread", "молоко")] == [True, False, False]


def test_an_own_food_counts_unless_a_claim_differs(auth_client, app, gid, stock):
    from app.services import own_foods
    with app.app_context():
        for product, food in ((stock("Big Tub"), "Family spread"), (stock("Oat Milk"), "House milk")):
            own = own_foods.add(gid, own_foods.clean({"name": food}))
            db.session.get(Product, product["product"]["id"]).food_key = own.food_key
        db.session.commit()

    def have(name):
        return auth_client.get(f"{API}/have", query_string={"ingredient": name}).get_json()["have"]
    assert have("family spread") is True
    assert have("house milk") is False


# ---- buying ----

def test_a_bought_food_is_not_filed_under_another(auth_client, stock):
    lot = stock("Milk")
    item = auth_client.post(f"{API}/shopping", json={"name": "soya milk", "quantity": 1,
                                                     "unit": "g"}).get_json()
    r = auth_client.post(f"{API}/shopping/move-to-stock", json={"item_ids": [item["id"]]})
    assert r.status_code == 200
    names = sorted(i["product"]["name"] for i in auth_client.get(f"{API}/stock").get_json()["items"])
    assert names == ["Milk", "soya milk"] and _left(auth_client, lot) == 1000


def test_the_same_name_by_a_maker_of_replacements_is_another_product(auth_client, app, gid, stock):
    oat = stock("Milk", brand="Oatly")
    item = auth_client.post(f"{API}/shopping", json={"name": "Milk", "quantity": 1,
                                                     "unit": "g"}).get_json()
    auth_client.post(f"{API}/shopping/move-to-stock", json={"item_ids": [item["id"]]})
    arla = auth_client.post(f"{API}/stock", json={"productName": "Milk", "brand": "Arla",
                                                  "quantity": 1, "unit": "g"}).get_json()
    more = auth_client.post(f"{API}/stock", json={"productName": "Milk", "brand": "Oatly",
                                                  "quantity": 1, "unit": "g"}).get_json()
    with app.app_context():
        assistant.h_add_stock(gid, "Milk")
        db.session.commit()
    products = [i["product"]["id"] for i in auth_client.get(f"{API}/stock").get_json()["items"]]
    assert more["product"]["id"] == oat["product"]["id"] != arla["product"]["id"]
    assert products.count(oat["product"]["id"]) == 2 and len(set(products)) == 2


def test_the_assistant_marks_and_groups_only_the_food_that_was_named(auth_client, app, gid, stock):
    oat = stock("Almond Milk")
    with app.app_context():
        assert "Almond Milk" in assistant.h_set_staple(gid, "milk")
        assistant.h_group_products(gid, "Milk", "milk")
        p = db.session.get(Product, oat["product"]["id"])
        assert not p.staple and p.family != "Milk"
        assistant.h_set_staple(gid, "almond milk")
        assert p.staple


def test_a_question_between_two_of_one_name_can_be_answered(auth_client, app, gid, mcp, stock):
    lot, _ = stock("Milk", brand="Oatly"), stock("Moo Milk")
    assert f"name='{lot['id']}'" in _fn(mcp.use_stock)("milk", 1)
    with app.app_context():
        assert f"name='{lot['product']['id']}'" in assistant.h_record_consumption(gid, "milk", 1)


def test_the_assistant_takes_no_other_households_product_by_id(auth_client, app, gid):
    from app.models import Group, StockLot
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        p = Product(name="Theirs", group_id=other.id)
        lot = StockLot(product=p, quantity=5, unit="g", group_id=other.id)
        db.session.add(lot)
        db.session.commit()
        assistant.h_record_consumption(gid, p.id, 1)
        assert lot.quantity == 5


def test_a_detected_food_is_not_filed_under_another(auth_client, stock):
    stock("Oat Milk", family="Milk")
    r = auth_client.post(f"{API}/stock/detect", json={"items": [{"name": "milk"}]}).get_json()
    assert r["detections"][0]["matchedProductId"] is None


def test_a_very_long_text_does_not_keep_the_server_busy(auth_client, stock):
    import time
    from app.services import food_claims
    stock("Beer")
    start = time.monotonic()
    food_claims._plain("beer 0." + "0" * 100_000 + "1")
    for name in ("beer 0." + "0" * 100_000 + "1", "x" * 100_000 + " beer"):
        r = auth_client.post(f"{API}/plan/check", json=_need(name))
        assert r.get_json()["items"][0]["status"] == "missing"
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("name,brand", [
    ("Pepperoni", "Field Roast"), ("Field Roast Pepperoni", ""), ("Gelatine", "Vegeset"),
    ("Gelatine", "Vege-Set"), ("Jelly", "Simply Delish"), ("Lard", "Trex"),
    ("Pepperoni", "Moo"), ("Gelatine", "Moo"), ("Jelly", "Moo"), ("Lard", "Moo"),
    ("Butter", "Flora"), ("Flora Butter", ""), ("Cream", "Flora")])
def test_what_is_often_made_without_animals_is_asked_about(name, brand):
    need = name.replace("Field Roast ", "").replace("Flora ", "")
    assert same_food.compare(need, name, brand) == same_food.UNSURE


@pytest.mark.parametrize("need,name,brand,same", [
    ("sausages", "Pork Sausages", "", True), ("sunflower oil", "Sunflower Oil", "Flora", True),
    ("sunflower oil", "Flora Sunflower Oil", "", True),
    ("vegan butter", "Flora Vegan Butter", "", True), ("butter", "Flora Vegan Butter", "", False),
    ("pork sausages", "Sausages", "", False), ("beef sausages", "Pork Sausages", "", False),
    ("halal sausages", "Pork Sausages", "", False), ("vegan sausages", "Pork Sausages", "", False),
    ("sausages", "Pork and Apple Sausages", "", False), ("olive oil", "Sunflower Oil", "Flora", False)])
def test_two_questions_that_need_no_person(need, name, brand, same):
    assert (same_food.compare(need, name, brand) >= same_food.SAME_FOOD) is same


@pytest.mark.parametrize("brand", ["Field Roast", "Vegeset", "Vege-Set", "Simply Delish", "Trex"])
def test_a_yes_to_these_makers_takes_a_second_one(brand):
    assert same_food.maker("Jelly", brand) and not same_food.maker("Vegan Jelly", brand)


def test_a_yes_to_butter_by_flora_takes_a_second_one_and_to_its_oil_does_not():
    assert same_food.maker("Butter", "Flora") and same_food.maker("Flora Butter", "")
    assert not same_food.maker("Sunflower Oil", "Flora")
