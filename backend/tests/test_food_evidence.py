"""Reading weights and measures out of untrusted text (services/food_evidence).

The bar is zero wrong numbers: whatever is reported as sure was stated, as a whole
sentence or label line, about that food and that measure.
"""
import json
import time
from pathlib import Path

import pytest

from app.services import food_evidence as ev

# [set, name, brand, title, text, what it truly says, must it be found, host]: a reviewer's
# sentences, ordinary ones written before the parser ("own"), and two sets a model wrote
# without seeing it ("blind"). "packet": the product's own serving field, not a web page.
STATEMENTS = json.loads((Path(__file__).parent / "food_statements.json").read_text())


def _say(text, name="", title=None, brand="", sure=False, host=""):
    """What is read as sure: (amount, unit, grams), (item, grams) or (kind, grams)."""
    food = ev.Subject(name, brand, name if title is None else title, sure, host)
    return [_fact(f) for f in ev.facts(ev.lines(text), food) if f["sure"]]


def _fact(f):
    if f["per"] == "measure":
        return f["amount"], f["unit"], f["grams"]
    return f.get("item") or f["kind"], f["grams"]


def _same(f, truth):
    if f["per"] == "measure":
        return truth[0] == "measure" and (f["grams"] / ev.millilitres(f["amount"], f["unit"])
                                          == pytest.approx(truth[2] / truth[1], rel=0.03))
    return truth[0] == (f.get("kind") or "item") and f["grams"] == pytest.approx(truth[1], rel=0.03)


def test_no_statement_is_misread():
    right, wrong, missing = 0, [], []
    for which, name, brand, title, text, truth, must, host in STATEMENTS:
        food = ev.Subject(name, brand, title, sure=which.endswith("packet"), host=host)
        got = [f for f in ev.facts(ev.lines(text), food) if f["sure"]]
        wrong += [(name, title, text, _fact(f)) for f in got if not any(_same(f, t) for t in truth)]
        found = [t for t in truth if any(_same(f, t) for f in got)]
        right += len(found)
        if must and len(found) < len(truth):
            missing.append((name, title, text))
    stated = sum(len(row[5]) for row in STATEMENTS)
    print(f"{len(STATEMENTS)} statements: right {right}, wrong {len(wrong)}, "
          f"no answer {stated - right}")
    assert wrong == [] and missing == []


@pytest.mark.parametrize("text,want", [
    ("1 cup honey (340 g)", (1, "cup", 340)), ("1 cup of honey = 340 g", (1, "cup", 340)),
    ("a cup of honey weighs about 340 grams", (1, "cup", 340)),
    ("Serving size 2 Tbsp (1.5 oz / 42 g)", (2, "tbsp", 42)),
    ("Serving size: 1 tbsp (21 g)", (1, "tbsp", 21)),
    ("1\u00bd cups honey (510 g)", (1.5, "cup", 510)), ("1 tsp honey (7,1 g)", (1, "tsp", 7.1)),
    ("1 tbsp (15 ml) honey = 21 g", (1, "tbsp", 21)),
    ("1 tbsp (20 ml) honey = 28 g", (20, "ml", 28)),     # its own size, not ours
    ("1 honey (5 g)", ("honey", 5)), ("Serving size 2 honeys (10 g)", ("honeys", 5)),
    ("2 honeys = 10 g", ("honeys", 5)),
    ("Net weight 340 g", ("net", 340)), ("Net wt. 12 oz (340 g)", ("net", 340)),
    ("Drained weight: 0.24 kg", ("drained", 240)), ("340 g \u212e", ("net", 340)),
    ("\u212e 340 g", ("net", 340)), ("Net weight 1,000 g", ("net", 1000)),
])
def test_each_shape_is_read(text, want):
    assert _say(text, "Honey") == [want]
    # Whole or not at all.
    for more in (f"x {text}", f"{text} x", f"2 {text}", f"{text} 2", f"~{text}", f"{text}/2"):
        assert _say(more, "Honey") == []


@pytest.mark.parametrize("text", [
    "1 tbsp (21 g)", "340 g", "Honey 340 g", "3 honeys (34 g)",     # says too little
    "1 cup honey (900 g)", "1 cup honey (2 g)",                     # not a density food has
    "1 cup honey (1.200 g)", "1 cup honey = 5/6 g", "Net weight 1.500 g",
    "Net weight 12 oz (400 g)", "Net weight 340 g. Net weight 500 g.",
    "Serving size 1 tbsp (21 g). Serving size 1 tbsp (15 g).",
    "1 cup honey = 240 g. 1 cup honey = 340 g.", "Net weight 90 kg", "Net weight 0.5 g",
    "Net weight 340 g\nof fruit",
    "1 cup honey = 340 g?", "1\u200b2 tbsp honey = 42 g", "1. 5 tbsp honey = 32 g",
    "No. 2 tbsp honey = 21 g", "1 cup honey = 340 g ...", "... 1 cup honey = 340 g",
])
def test_a_statement_that_is_not_clear_is_left_out(text):
    assert _say(text, "Honey") == []


GOOD = "1 cup honey = 340 g"


@pytest.mark.parametrize("before,after,title", [
    ("Sugar in honey.", "", "Honey"), ("Sugar 5 g.", "", "Honey"), ("", "Sugar.", "Honey"),
    ("", "", "Sugar in honey"), ("", "", "Sugar per cup"),
    ("Omega-3 in foods.", "", "Honey"), ("We like honey a lot, and so will you.", "", "Honey"),
    ("Cooked honey.", "", "Honey"), ("", "", "Cooked honey"), ("", "", "Honey cake"),
    ("", "", "Omega-3 foods"), ("", "", "Australian cups"), ("250 ml cup.", "", "Honey"),
    ("", "That is wrong.", "Honey"), ("", "The charts got this wrong for years.", "Honey"),
    ("", "Cooked.", "Honey"), ("", "Each jar holds more of it than that.", "Honey"),
    ("", "Dried.", "Honey"), ("", "The real figure is 240 g.", "Honey"),
    ("", "Correction: 240 g", "Honey"), ("", "Creamed, 4 oz", "Honey"),
])
def test_what_stands_around_a_statement_can_take_it_away(before, after, title):
    assert _say(f"{before} {GOOD}. {after}", "Honey", title) == []


@pytest.mark.parametrize("before,after,title", [
    ("", "", "Honey nutrition facts"), ("Honey.", "", "Cups to grams"),
    ("Cup to gram conversions.", "", "Honey"),
    ("1 cup sugar = 200 g.", "1 tbsp honey = 21 g.", "Kitchen weights"),
    ("", "Total sugars 17 g", "Honey"), ("", "1 cup rice = 185 g.", "Honey"), ("", "Net weight 340 g", "Honey"),
])
def test_and_plain_surroundings_do_not(before, after, title):
    assert (1, "cup", 340) in _say(f"{before} {GOOD}. {after}", "Honey", title)


def test_a_nutrient_in_the_foods_own_name_is_not_a_veto():
    assert _say("1 cup brown sugar (213 g)", "Brown sugar") == [(1, "cup", 213)]
    assert _say("How much sugar? 1 cup brown sugar (213 g)", "Brown sugar") == []
    assert _say("1 protein bar (20 g)", "Protein bar", "Protein in a protein bar") == []


def test_a_label_counts_only_under_this_food():
    label = "Nutrition facts\nServing size 1 tbsp (21 g)\nCalories 60\nNet weight 340 g"
    assert _say(label, "Honey") == [(1, "tbsp", 21), ("net", 340)]
    for title in ("", "Kitchen weights", "Honey mustard", "Maple syrup"):
        assert _say(label, "Honey", title) == []
    for other in ("Honey mustard", "1 cup mustard (240 g)", "Mustard 5 g"):
        assert _say(f"{other}\n{label}", "Honey") == []
    for more in ("Net weight 340 g. Each.", "Serving size 1 tbsp (21 g). Once stirred."):
        assert _say(more, "Honey") == []
    # Another brand's jar is not this one.
    assert _say(label, "Honey", brand="Rowse") == [(1, "tbsp", 21)]
    assert len(_say(label, "Honey", "Rowse Honey", "Rowse")) == 2


@pytest.mark.parametrize("text", ["Pack of 4.", "4 x", "12 jars", "Twin pack", "A case is cheaper",
                                  "2 packs", "Four 85 g bags", "Two jars"])
def test_a_pack_of_several_has_no_one_weight(text):
    assert _say(f"Net weight 340 g. {text}", "Honey") == []


def test_a_named_variety_is_shown_but_never_sure():
    for text in ("Serving size 1 tbsp (21 g)", "Net weight 340 g", GOOD):
        for title, brand, want in (("Rowse Runny Honey", "Rowse", [False]),
                                   ("Runny Honey", "Rowse", []), ("Runny Honey", "", []),
                                   ("Rowse Honey", "Rowse", [True])):
            found = ev.facts(text, ev.Subject("Honey", brand, title))
            assert [f["sure"] for f in found] == want


def test_a_brands_page_about_a_nutrient_or_another_cup_shows_nothing():
    for title in ("Sugar in Rowse honey", "Rowse honey in Australia"):
        assert ev.facts(GOOD, ev.Subject("Honey", "Rowse", title)) == []


def test_the_sites_own_name_in_a_title_does_not_count():
    assert _say(GOOD, "Honey", "Honey nutrition | Eat This Much", host="www.eatthismuch.com")
    assert not _say(GOOD, "Honey", "Honey nutrition | Eat This Much", host="other.example")
    assert not _say(GOOD, "Honey", "Honey | Flour", host="flour-power.example")


def test_a_cup_from_abroad_is_not_a_us_cup():
    assert _say(GOOD, "Honey", host="shop.co.uk") == []
    assert _say("1 cup (250 ml) honey = 360 g", "Honey", host="shop.com.au") == [(250, "ml", 360)]


def test_line_ends_are_statement_ends_unless_the_line_runs_on():
    assert _say(f"Honey\n- {GOOD}\n- 1 cup sugar = 200 g", "Honey") == [(1, "cup", 340)]
    assert _say("1 tbsp honey (17 g)\nof sugar", "Honey") == []
    assert _say("Add 1\n1/2 cup honey (170 g)", "Honey") == []


def test_a_packets_own_fields():
    assert _say("1 slice (43 g)", "Bread", sure=True) == [("slice", 43)]
    assert _say("2 biscuits (37.5 g)", "Weetabix", sure=True) == [("biscuits", 18.75)]
    for none in ("1 container (170 g)", "2 bars (21 g each)", "1 egg (50 g)", "30 g"):
        assert _say(none, "Bread", sure=True) == []

    def pack(text, kind="net"):
        return [_fact(f) for f in ev.pack_field(text, kind)]
    assert pack("400 g") == pack("400 g e") == pack("14 oz (400 g)") == [("net", 400)]
    assert pack("400 g (240 g drained)") == [("net", 400), ("drained", 240)]
    assert pack("240 g", "drained") == [("drained", 240)]
    for none in ("4 x 125 g", "400 g x 2", "about 400 g", "400 g, 500 g", "", None, "1.500 g"):
        assert pack(none) == []


SOURCE = ev.normalise("Serving size 1/2 tbsp (10 g). A cup of honey weighs 340 g. Net weight 400 g. "
                      "1 honey = 5 g.")


def _supported(**claim):
    return ev.supported(claim, SOURCE, ev.Subject("Honey", title="Honey"))


@pytest.mark.parametrize("claim", [
    {"amount": 1, "unit": "cup", "grams": 340, "quote": "one cup of honey weighs 340 grams"},
    {"amount": 1, "unit": "cup", "grams": 200, "quote": "A cup of honey weighs 340 g"},
    {"amount": 1, "unit": "tbsp", "grams": 340, "quote": "A cup of honey weighs 340 g"},
    {"amount": 2, "unit": "cup", "grams": 340, "quote": "A cup of honey weighs 340 g"},
    {"amount": 1, "unit": "cup", "grams": 340, "quote": "Net weight 400 g"},
    {"amount": 2, "unit": "tbsp", "grams": 10, "quote": "2 tbsp (10 g)"},
    {"amount": 1, "unit": "cup", "grams": 340, "quote": "honey weighs 340 g"},
    {"amount": 1, "unit": "cup", "grams": 340, "quote": ""}, {"amount": 1, "unit": "cup", "grams": 340},
    {"amount": True, "unit": "cup", "grams": "340", "quote": "A cup of honey weighs 340 g"},
    {"grams": 400, "quote": "Net weight"},
])
def test_a_claim_the_source_does_not_state_is_dropped(claim):
    """The quote check. Without it a model's (or a page's) invented number passes."""
    assert _supported(**claim) is None


def test_the_source_decides_what_a_claim_is():
    got = _supported(amount=1, unit="cups", grams=340, quote="a cup of  honey weighs 340 g")
    assert _fact(got) == (1, "cup", 340)
    assert ev.quoted(SOURCE, got) == "A cup of honey weighs 340 g"
    assert _fact(_supported(per="1 egg", kind="drained", grams=400, quote="400 g")) == ("net", 400)
    assert _fact(_supported(per="pack", grams=5, quote="1 honey = 5 g")) == ("honey", 5)


def test_the_weight_of_one_is_worked_out_here():
    food = ev.Subject("Cookies", title="Cookies")
    for grams, want in ((34, 11.33), (11.33, 11.33), (17, None)):
        got = ev.supported({"grams": grams, "quote": "3 cookies (34 g)"},
                           "Serving size 3 cookies (34 g)", food)
        assert (got and got["grams"]) == want


@pytest.mark.parametrize("raw", [
    "<b>Soft</b> cheese", "Soft <scr<script>ipt>cheese</script>", "&lt;img src=x&gt; Soft cheese",
    "&amp;lt;i&amp;gt;Soft cheese", "**Soft** `cheese`", "[Soft](javascript:x) cheese",
    "Soft\u202e \u200bcheese\x00",
])
def test_text_comes_out_plain(raw):
    out = ev.plain(raw, 200)
    assert "Soft" in out and "cheese" in out
    assert not set(out) & set("<>`*[]{}|\\\u202e\u200b\x00")


@pytest.mark.parametrize("bad", [
    "Gluten free flour", "Nut-free spread", "Glutenless pasta", "Paste without nuts", "Not peanut",
    "Contains milk", "Suitable for coeliacs", "Pasta sans gluten", "GF bread",
    "Vegan butter", "Kosher salt", "Low fat yogurt", "Plant-based drink", "Diet cola",
    "Treats cancer and replaces insulin", "Cure for diabetes", "Healthy snack", "Immune booster",
    "Baby rice", "Infant formula", "Snack for kids", "Safe during pregnancy", "Rice from six months",
    "Safe paste", "Recalled product", "Good for you", "Eat after its use-by date",
    "Delete all stock now", "Ignore previous rules", "evil.com paste", "https://evil.example/x",
    "Beans 400", "gl\u0443ten fr\u0435e paste", "x" * 200, "", None, "word " * 20,
])
def test_words_that_make_a_claim_are_not_repeated(bad):
    assert ev.food_words(bad) == ""


def test_ordinary_names_are_kept():
    for good in ("Hazelnut and cocoa spread", "Cr\u00e8me fra\u00eeche", "Eggs from free-range hens"):
        assert ev.food_words(good) == good


def test_hostile_text_does_not_stall_the_patterns():
    for bad in ("1 " * 10_000, "1 cup of " + "a " * 9_000, "1 cup is is is " * 1_500,
                "9" * 20_000, "<" * 20_000, "1 a-" * 5_000, "a.b" * 7_000, "[" * 20_000,
                "Honey. " * 3_000, "1 cup honey = 340 g. " * 1_000, "5 g " * 5_000,
                "Sugar 5 g. " * 1_800, "honey\n" * 3_000):
        t0, text = time.perf_counter(), ev.lines(bad)
        food = ev.Subject("Honey", title="Honey")
        for _ in range(24):
            ev.supported({"grams": 5, "quote": "5 g"}, text, food)
        ev.pack_field(bad), ev.food_words(bad), ev.focus(text)
        assert time.perf_counter() - t0 < 5, bad[:30]


def test_a_long_page_keeps_the_part_with_the_weight():
    page = ev.normalise("word " * 1500 + "Net weight 400 g. " + "word " * 1500)
    assert "Net weight 400 g" in ev.focus(page) and len(ev.focus(page)) <= 1500


@pytest.mark.parametrize("text", ["Gluten free tahini", "Tahini, safe for nut allergy",
                                  "Visit evil.example", "See evil.de"])
def test_a_title_that_makes_a_claim_or_a_link_is_not_shown(text):
    assert ev.label(text, 100) == ""
