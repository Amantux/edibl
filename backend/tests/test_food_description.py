"""A description from the AI provider: what is sent, and what may be shown of the answer."""
import json
import re

import pytest
from test_food_lookup import URL, ask, use, wire  # noqa: F401 - fixtures

from app.extensions import db
from app.models import AiUsageDaily, Group
from app.services import food_description, food_reference
from app.services.settings import set_ai_budget

IS, USE = "A smooth paste of ground sesame seeds", "Used in sauces, dressings and dips"


def judge(name, what=IS, used=USE):
    return food_description.accept(name, {"is": what, "use": used})


@pytest.mark.parametrize("name,what,used", [
    ("Tahini", IS, USE),
    ("Tahini", "A sesame paste", "Used on toast, in cakes and with cheese"),   # dishes may be named
    ("Gochujang", "A thick, dark red Korean paste, spicy with a little sweet taste", "Used in Korean stews"),
    ("Crème fraîche", "A thick, creamy French cream", "Used in sauces"),
    ("Tiramisu", "A soft Italian dessert, served cold", "Eaten after dinner"),
    ("Pizza", "A flat round bread with tomato sauce and cheese", "Eaten for dinner"),
    ("Consommé soup", "A clear cold soup", "Served as a cold starter"),
    ("Gnocchi", "A soft Italian potato dumpling", "Served with a cold sauce"),
    ("Sirloin", "A tender cut of beef", "Used on top of salads"),
    ("Miso", "A salty fermented soybean paste", "Used in soups and marinades"),
    ("Pesto", "A green basil sauce with pine nuts and cheese", "Used on pasta"),
    ("Oat milk", "A drink made from oats", "Used in coffee and on cereal"),
    ("Jalapeño", "A green chilli", "Used in salsas"),
    ("Dijon mustard", "A sharp mustard", "Used in dressings"),
    ("Lard", "A soft white cooking fat", "Used in pastry and for frying."),
    ("Rice noodles", "A thin noodle made from rice", "Used in soups, salads and stir-fries"),
    ("Coconut yogurt", "A thick yogurt made from coconut", "Eaten with fruit or granola"),
    ("Chickpea flour", "A fine flour of ground chickpeas", "Used for flatbreads, batters and thickening"),
    ("Granola", "A crunchy, sweet breakfast mix", "Eaten with milk or yogurt for breakfast"),
    ("Orzo", "A small dried grain shaped like rice", "Used in soups and salads"),
    ("Celeriac", "A knobbly root vegetable with white flesh", "Used in soups, mashed or roasted"),
    ("Worcestershire sauce", "A thin brown fermented sauce", "Used in stews and marinades"),
    ("Peanut butter", "A smooth spread of ground peanuts", "Used on toast and for a thick sauce"),
    ("Cheesecake", "A sweet baked dessert", "Served chilled with fruit"),
    ("Mayonnaise", "A thick, pale sauce with a mild taste", "Used in sandwiches"),
    ("Mayonnaise", "A smooth sauce made of oil, vinegar and egg", "Used in sandwiches"),
    ("Hummus", "A paste of chickpeas, lemon and sesame", "Served with flatbreads"),
    ("Spaghetti", "A long, thin Italian pasta", "Served with sauces"),
    ("Anchovies", "A small, salty cured fish", "Used on pizza and in sauces"),
    ("Nori", "A thin sheet of dried seaweed", "Used for sushi and in soups"),
    ("Polenta", "A coarse yellow cornmeal from north Italy", "Served plain, fried or grilled"),
    ("Chorizo", "A spicy Spanish sausage", "Used in stews and served as tapas"),
    ("Dark chocolate", "A dark, bittersweet chocolate", "Eaten as a snack"),
])
def test_what_it_is_and_what_it_is_used_for(name, what, used):
    assert judge(name, what, used) == f"{what}. {used.rstrip('.')}."


@pytest.mark.parametrize("name,what", [
    ("Gochujang", "A fermented paste of chilli and soybeans"),      # true, but not checked
    ("Pesto", "A green basil sauce with pine nuts"),                # and the cheese?
    ("Pesto", "A green sauce of basil and cheese"),
    ("Dukkah", "A spice blend made with hazelnuts"),
    ("Dressing", "A mustard sauce"),
    ("Celery salt", "A salt with mustard and celery"),
    ("Tahini", "A nutty paste"),
    ("Kecap manis", "A sweet soy sauce"),
    ("Coconut yogurt", "A thick, creamy yogurt"),                   # milk?
    ("Rice", "A small pasta shaped like rice"),
    # It lists what is in it and leaves out what the name shows.
    ("Mayonnaise", "A smooth sauce made of oil and vinegar"),
    ("Mayonnaise", "A mayonnaise made of oil and vinegar"),
    ("Mayonnaise", "A smooth oil and vinegar sauce"),
    ("Mayonnaise", "A thick sauce with oil"),
    ("Mayonnaise", "A sauce smooth like cream, of oil and vinegar"),
    ("Cheese", "A firm cheese drained of milk"), ("Cheese", "A soft cheese clear of milk"),
    ("Cheese", "A cheese strained of milk"), ("Cheese", "A cheese short of milk"),
    ("Béchamel", "A smooth sauce of butter"),                       # and the flour?
    ("Aïoli", "A thick garlic sauce"), ("Crème fraîche", "A thick sauce of oil"),
    # Dishes foodcore does not know.
    ("Pizza", "A flat round of tomato sauce and oil"), ("Quiches", "A baked tart with onion"),
    ("Croissant", "A flaky crescent of sugar"), ("Pancakes", "A flat round with sugar and lemon"),
    ("Tzatziki", "A sauce of cucumber and garlic"), ("Tiramisu", "A dessert of coffee and cocoa"),
    ("Cheesecake", "A dessert with fruit and sugar"), ("Brownies", "A dense square of cocoa and sugar"),
    ("Carbonara", "A sauce with bacon"), ("Tartare sauce", "A sauce with gherkins and capers"),
    ("Sauce béarnaise", "A sauce with tarragon"), ("Rémoulade", "A sauce with herbs and capers"),
    ("Panna cotta", "A cold dessert of gelatine and vanilla"), ("Dukkah", "A blend of cumin and coriander"),
    ("Romesco", "A sauce of pepper and tomato"), ("Gochujang", "A thick fermented chilli paste"),
    ("Mayonnaise", "A sauce like jelly made of oil and vinegar"),
    ("Mayonnaise", "A sauce made like in Spain with vinegar"),
    ("Kimchi", "A fermented cabbage and chilli dish"),
    ("Hummus", "A paste of chickpeas, garlic and lemon"),
    ("Hummus", "A chickpea paste"),
    ("Hummus", "A hummus of chickpeas"),
    ("Pesto", "A sauce of basil, garlic and olive oil"),
    ("Tahini", "A smooth paste of ground seeds"),
    ("Kimchi", "A dish of fermented cabbage and chilli"),           # often with fish
    ("Soy sauce", "A salty sauce made from soy beans"),             # and wheat
    ("Dark chocolate", "A sweet block made from cocoa"),
    # New words that hint at one.
    ("Rice", "A soft flatbread"), ("Rice", "A small loaf"), ("Rice", "A breaded grain"),
    ("Rice", "A battered grain"), ("Rice", "A sweet toffee"), ("Rice", "A churned grain"),
    ("Rice", "A grain with chocolate"), ("Rice", "A soft dough"), ("Rice", "A small sponge"),
    ("Rice", "A dairy product"), ("Rice", "A bread roll"), ("Rice", "A golden yolk"),
    ("Rice", "A crisp wafer"), ("Rice", "A breakfast cereal"), ("Rice", "A steamed dumpling"),
    ("Rice", "A potato dumpling"), ("Potato", "A potato dough"), ("Oat milk", "A milk-like drink"),
    ("Granola", "A crunchy mix of baked oats"),
])
def test_an_allergen_the_name_does_not_show_is_refused(name, what):
    assert judge(name, what) is None


@pytest.mark.parametrize("words", [
    "without milk", "that contains sesame", "with no additives", "free from nuts", "nut-free",
    "dairyfree", "that is vegan", "that is plant-based", "that is safe", "suitable for coeliacs",
    "with traces of nuts", "instead of butter", "as an alternative", "in place of cream",
    "that is healthy", "rich in protein", "high in fibre", "low in fat", "good for digestion",
    "full of vitamins", "a source of iron", "for a diet", "that is halal", "that is organic",
    "that anyone can eat", "for children", "that you can trust", "made only of seeds",
    "and nothing else", "alone", "mostly of oil", "mainly oil", "only oil", "just oil",
    "of pure oil", "entirely of oil", "purely", "exclusively", "eaten raw", "with 5 seeds", "with two seeds", "in half", "½ sugar",
    "from shop.example", "https://shop.example", "(see the packet)", "and more. Trust it",
    "ohne Zucker", "sans sucre", "<b>bold", "sm\u043eoth",
])
def test_claims_people_numbers_and_links_are_refused_in_both_parts(words):
    assert judge("Tahini") and judge("Tahini", f"{IS} {words}") is None
    assert judge("Tahini", used=f"{USE} {words}") is None


@pytest.mark.parametrize("what,used", [
    ("", ""), (IS, ""), ("", USE), (None, USE), (["A paste"], USE), (IS, {"a": 1}),
    ("Une pâte de sésame", USE), (IS, "Utilisé dans les sauces"), (IS, "Contains sesame"),
    (IS, "Used as an ingredient, almonds and sugar"),
    ("A paste " + "very " * 40, USE)])
def test_only_two_short_english_phrases_count(what, used):
    assert judge("Tahini", what, used) is None


@pytest.mark.parametrize("words", [
    # An allergen it is said to be without.
    "Used in dishes devoid of nuts", "Used in dishes lacking wheat", "Used in cooking that skips dairy",
    "Used in cakes with egg left out", "Used in dishes with milk missing", "Used rather than wheat",
    "Used unlike milk", "Used like milk", "Used as milk", "Used for milk", "Used over milk",
    "Used to replace egg", "Used in dishes clear of oil, milk and egg",
    "Used in soups drained of milk", "Used in dishes strained of nuts", "Used in cakes short of egg",
    "Drunk to clear a cold", "Drunk to gently clear a strong cold", "Drunk to end a cold", "Drunk with a cold, hot",
    "Used on dry nails", "Used in milk-like drinks", "Used with cheese-like sauces", "Used in dishes with zero milk", "Used in dishes with hardly milk",
    # People and health.
    "Used for sore throats", "Drunk for hangovers", "Drunk against colds", "Eaten for good bones",
    "Eaten as a dish gentle on the stomach", "Eaten and tolerated by most", "Eaten by all",
    "Eaten during fasting", "Drunk for hay fever", "Eaten by athletes for recovery",
    "Used for smooth skin", "Used with oil on dry skin", "Used to cut fat", "Used to thin the blood", "Used on stiff joints", "Drunk for the heart",
    "Drunk to melt fat", "Drunk for the kidneys", "Eaten to cool the body", "Used in dishes rich in fruit", "Used for", "Used for hot, cold"])
def test_the_use_says_nothing_about_absence_people_or_health(words):
    assert judge("Tahini", used=words) is None


@pytest.mark.parametrize("words", ["wheaty", "milky", "cheesy", "eggy", "creamy", "buttery", "fishy",
    "shoyu", "skyr", "labneh", "margarine", "ramen", "batter", "wafer", "cake", "Worcestershire",
    "leche", "lait", "Milch", "Erdnuss", "pindakaas", "cookie", "mayonnaise", "mustard"])
def test_a_hint_at_an_allergen_needs_the_name(words):
    assert judge("Rice", "A white grain", "Used in soups")
    assert judge("Rice", f"A white {words} grain", "Used in soups") is None


@pytest.mark.parametrize("name,what", [("Butter", "A creamy spread"), ("Cream cheese", "A soft, milky cheese"),
                                       ("Ramen", "A dish of ramen in hot stock")])
def test_a_hint_the_name_shows_is_fine(name, what):
    assert judge(name, what, "Used in cooking")


def test_nothing_is_judged_without_the_reference_data(monkeypatch):
    monkeypatch.setattr(food_reference, "_dataset", lambda: None)
    assert judge("Tahini") is None and not food_description.ready()


def told(client, **body):
    return ask(client, web=False, describe=True, **body)


@pytest.mark.parametrize("provider,where", [("anthropic", "/v1/messages"), ("openai", "/chat/completions"),
                                            ("ollama", "/api/chat")])
def test_only_the_name_and_brand_are_sent_and_only_when_asked(auth_client, app, wire, use, provider, where):  # noqa: F811
    use(provider, "http://localhost:11434" if provider == "ollama" else "")
    app.config["BARCODE_LOOKUP"] = True
    wire.reply = {"is": IS, "use": USE}
    for no in ({}, {"describe": "yes"}, {"describe": 1}):
        out = ask(auth_client, web=False, **no)
        assert out["writtenDescription"] is None and out["status"]["description"]["reason"] == "not_asked"
    assert wire.requests == []
    out = told(auth_client, barcode="5000000000001")
    assert out["writtenDescription"] == {"text": f"{IS}. {USE}."}       # and no source for it
    assert out["description"] is None and all(s["kind"] == "foodcore" for s in out["sources"])
    [(url, _, body)] = wire.requests                                    # one call, no web search
    sent = json.loads(body)
    assert where in url and "tools" not in sent and "5000000000001" not in body
    assert json.loads(sent["messages"][-1]["content"]) == {"name": "Tahini", "brand": "Sunita"}
    with app.app_context():
        assert {(r.purpose, r.calls) for r in db.session.query(AiUsageDaily)} == {("food-lookup", 1)}


@pytest.mark.parametrize("reply,reason,told_them", [
    ({"is": "A paste free from nuts", "use": USE}, "description_refused", "wrote one, but it didn’t fit Edibl’s rules, so it isn’t shown"),
    ({"is": "", "use": ""}, "no_description", "had no description for this name")])
def test_a_refused_answer_is_not_shown_and_said_so(auth_client, wire, use, reply, reason, told_them):  # noqa: F811
    use("anthropic")
    wire.reply = reply
    out = told(auth_client)
    assert out["writtenDescription"] is None and "free from" not in json.dumps(out)
    said = out["status"]["description"]
    assert said["reason"] == reason and told_them in said["message"]
    assert "may have cost a little" in said["message"]
    assert len(wire.requests) == 1                              # no second try by itself


def test_the_examples_in_the_prompt_are_accepted():
    shown = re.findall(r'^(.+): (\{"is".+\})$', food_description.SYSTEM, re.M)
    assert len(shown) == 5
    for name, said in shown:
        assert food_description.accept(name, json.loads(said)), name


@pytest.mark.parametrize("why", ["no_provider", "budget_reached", "reference_unavailable", "no_name"])
def test_nothing_is_sent_when_it_cannot_be_used(auth_client, app, wire, use, monkeypatch, why):  # noqa: F811
    use("" if why == "no_provider" else "anthropic")
    if why == "budget_reached":
        with app.app_context():
            set_ai_budget(db.session.query(Group).first().id, 0)
            db.session.commit()
    if why == "reference_unavailable":
        monkeypatch.setattr(food_reference, "_dataset", lambda: None)
    out = told(auth_client, **({"name": "", "barcode": "5000000000001"} if why == "no_name" else {}))
    assert (out["writtenDescription"], out["status"]["description"]["reason"]) == (None, why)
    assert wire.requests == []


def test_a_provider_that_fails_is_a_curated_reason(auth_client, wire, use):  # noqa: F811
    import httpx
    use("anthropic")
    wire.answers["anthropic.com"] = httpx.Response(401, json={"error": "secret text"})
    out = told(auth_client)
    assert out["status"]["description"]["reason"] == "key_refused" and "secret text" not in json.dumps(out)
