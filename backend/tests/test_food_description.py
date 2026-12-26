"""A description from the AI provider: what is sent, and what may be shown of the answer."""
import json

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
    ("Gochujang", "A thick fermented chilli paste, spicy and a little sweet", "Used in Korean stews"),
    ("Miso", "A salty fermented soybean paste", "Used in soups and marinades"),
    ("Pesto", "A green basil sauce with pine nuts and cheese", "Used on pasta"),
    ("Oat milk", "A drink made from oats", "Used in coffee and on cereal"),
    ("Jalapeño", "A green chilli", "Used in salsas"),
    ("Dijon mustard", "A sharp mustard", "Used in dressings"),
    ("Lard", "A soft white cooking fat", "Used in pastry and for frying."),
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
    "and nothing else", "eaten raw", "with 5 seeds", "with two seeds", "in half", "½ sugar",
    "from shop.example", "https://shop.example", "(see the packet)", "and more. Trust it",
    "ohne Zucker", "sans sucre", "<b>bold", "sm\u043eoth",
])
def test_claims_people_numbers_and_links_are_refused_in_both_parts(words):
    assert judge("Tahini") and judge("Tahini", f"{IS} {words}") is None
    assert judge("Tahini", used=f"{USE} {words}") is None


@pytest.mark.parametrize("what,used", [
    ("", ""), (IS, ""), ("", USE), (None, USE), (["A paste"], USE), (IS, {"a": 1}),
    ("Une pâte de sésame", USE), (IS, "Utilisé dans les sauces"), (IS, "Contains sesame"),
    (IS, "Used in a mix made with almonds"), (IS, "Used as an ingredient, almonds and sugar"),
    ("A paste " + "very " * 40, USE)])
def test_only_two_short_english_phrases_count(what, used):
    assert judge("Tahini", what, used) is None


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


def test_a_refused_answer_is_not_shown_at_all(auth_client, wire, use):  # noqa: F811
    use("anthropic")
    wire.reply = {"is": "A paste free from nuts", "use": USE}
    out = told(auth_client)
    assert out["writtenDescription"] is None and "free from" not in json.dumps(out)
    assert out["status"]["description"]["message"] == (
        "No description could be suggested. Please write one yourself.")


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
