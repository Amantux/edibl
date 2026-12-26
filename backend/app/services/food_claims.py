"""What a product's own name rules out: "Oat Milk" is not milk, "Vegan Butter" is not
butter. A food may be suggested only if its name says the same (ADR-0006).

Suggestions look up part of a name when the whole finds nothing, and the part left out
can be the one that matters most to whoever eats it. So this errs towards suggesting
nothing: searching by hand still finds everything, and a person decides.

Words only, no list of brands: a brand that sells only plant-based food counts when the
product's name or its family says so.
"""
import re

from . import food_reference

_FREE = {"gluten": "gluten", "wheat": "wheat", "dairy": "dairy", "milk": "dairy",
         "lactose": "lactose", "nut": "nuts", "peanut": "peanuts", "egg": "egg",
         "soy": "soy", "soya": "soy"}
_THING = rf"(?:{'|'.join(_FREE)})s?"
# "gluten free", "dairy and nut free", "non-dairy", "no egg", "free from milk"
_X_FREE = re.compile(rf"\b((?:{_THING} (?:and |or )?)+)free\b")
_NO_X = re.compile(rf"\b(?:no|non|not|without|zero) ({_THING})\b")
_FREE_FROM = re.compile(r"\bfree from\b(.*)")

_PLANTS = "oat|soya|soy|almond|coconut|rice|cashew|hemp|pea|hazelnut|macadamia|nut"
_BETWEEN = ("barista|edition|unsweetened|sweetened|original|organic|creamy|plain|vanilla|"
            "chocolate|whole|light|ice|single|double|whipping|cooking|sour|greek|style")
# "Oat Drink" is what oat milk has to be called in Europe.
_PLANT_DAIRY = re.compile(rf"\b({_PLANTS})s? ?(?:(?:{_BETWEEN}) ){{0,3}}"
                          r"(milk|drink|cream|butter|cheese|yogh?urt)s?\b")
_VEGAN = re.compile(r"\b(?:vegan|plant)\b")
_MEATLESS = re.compile(r"\b(?:vegetarian|veggie|meatless|(?:meat free))\b")
_INSTEAD = re.compile(r"\b(?:alternative|substitute|replacer|imitation|mock)s?\b")

# What a food must not be known to contain. Not lactose: lactose-free milk is milk.
_CONTAINS = {"gluten": {"gluten", "wheat"}, "wheat": {"wheat"}, "dairy": {"milk"},
             "nuts": {"tree_nuts"}, "peanuts": {"peanuts"}, "egg": {"egg"},
             "soy": {"soybeans"},
             "vegan": {"milk", "egg", "fish", "crustacean_shellfish", "molluscs"}}


def _plain(text) -> str:
    return " ".join(re.findall(r"[^\W_]+", (text or "").lower()))


def _things(text) -> set[str]:
    return {_FREE[w.removesuffix("s")] for w in re.findall(rf"\b{_THING}\b", text)}


def claims(text) -> frozenset:
    """What a name says about itself, as a set of plain words: "dairy", "vegan"..."""
    text = _plain(text)
    said = set()
    for m in [*_X_FREE.finditer(text), *_NO_X.finditer(text)]:
        said |= _things(m[1])
    for m in _FREE_FROM.finditer(text):
        # "Free From White Bread" does not say from what, so no food can say the same.
        said |= _things(m[1]) or {"unnamed"}
    if re.search(r"\bgf\b", text):
        said.add("gluten")
    for m in _PLANT_DAIRY.finditer(text):
        food = {"drink": "milk", "yoghurt": "yogurt"}.get(m[2], m[2])
        said.add(f"{'soy' if m[1] == 'soya' else m[1]} {food}")
    if _VEGAN.search(text):
        said.add("vegan")
    if _MEATLESS.search(text):
        said.add("meatless")
    if _INSTEAD.search(text):
        said.add("dairy" if re.search(r"\bdairy (?:free )?(?:alternative|substitute)", text)
                 else "instead")
    return frozenset(said)


def _says(claim: str, food: frozenset) -> bool:
    """Whether a food's own claims cover one of the product's."""
    if claim in food:
        return True
    plant_dairy = any(" " in c for c in food)
    if claim in ("dairy", "vegan", "instead"):
        return "vegan" in food or plant_dairy
    if claim == "lactose":
        return bool({"dairy", "vegan"} & food) or plant_dairy
    return claim == "meatless" and "vegan" in food


def fits(asked: frozenset, name: str) -> bool:
    """Whether a food of this name can be the product that claims `asked`."""
    if not asked:
        return True
    food = claims(name)
    if not all(_says(claim, food) for claim in asked):
        return False
    # Saying it is not enough: "Puddings, coconut cream, ... prepared with whole milk".
    # The plant's own milk is taken out first, or soy yogurt would count as dairy.
    allergens = set().union(*(_CONTAINS.get("dairy" if " " in c else c, set())
                              for c in asked))
    rest = _PLANT_DAIRY.sub(" ", _plain(name))
    return not allergens or not food_reference.contains_allergen(rest, frozenset(allergens))
