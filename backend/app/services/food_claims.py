"""Whether a reference food may be suggested for a product, judged by the two names.

A suggestion often matches only part of a product's name, and the part left out can be
the one that matters most to whoever eats it: "Oat Milk" is not milk, "Pan sin gluten"
is not bread. So a word may be dropped only if it is KNOWN to be harmless (ADR-0006):

1. pack words, numbers and marketing: dropped in silence (`_HARMLESS`);
2. a word that is a food, or part of a food's name, in the reference list: the food is
   withheld unless its name has the word too;
3. a claim ("dairy free", "sans gluten", "vegan"): withheld unless the food's name makes
   the same claim, and foodcore's allergen screening does not contradict it;
4. anything else is unknown: the food is suggested, never as a clear match, and the
   screen says which words it was matched on.

A list of dangerous words always has gaps. Here a gap in a list costs a suggestion, not
a wrong one, and searching by hand still finds everything. There is no list of brands.
"""
import re
import unicodedata
from functools import lru_cache

from . import food_reference

# Rule 1. Never a word that could change what the food is made of.
_HARMLESS = frozenset("""
 a an and at by for from in into of on or our per s style the to with de di la le du des
 our your my new one
 pack packet pk multipack bag box tin can jar tub carton bottle tray pot sachet tube block
 bunch loaf bulk size family twin small medium large extra big
 jumbo giant value basic basics everyday
 g kg ml cl l lb lbs oz pint litre liter pcs ct
 best finest classic original traditional authentic genuine real pure natural simply quality
 premium luxury special selection choice favourite favorite deluxe gourmet artisan handmade
 homemade homestyle farm kitchen heritage signature taste tasty delicious
 perfect ultimate superior super great good
 local imported organic bio eco fairtrade sustainable
 responsibly sourced outdoor bred reared grown cage range barn assured grade class
 fresh freshly chilled frozen ripe ready prepared washed trimmed
 chopped sliced diced grated shredded cut thick thin fine finely coarse
 mature mild tangy medium matured aged vintage all purpose ordinary regular standard
""".split())

# How rich a cream is differs by country, so foodcore's "double cream is heavy whipping
# cream" is close, not the same: it counts as a word the food does not have.
_NOT_THE_SAME = frozenset({"single", "double"})

# Rule 2, for foods the reference list does not have.
_ALSO_FOODS = frozenset("seitan quorn tempeh jackfruit mycoprotein lupin hemp spelt "
                        "ostrich venison cashew sunflower shea".split())
_SAME = {"soya": "soy", "soja": "soy", "yoghurt": "yogurt", "tinned": "canned",
         "oatmeal": "oat", "soybean": "soy", "chilli": "chili", "raising": "rising"}
# A word that stands for several foods, and what counts as one.
_KINDS = {"nut": frozenset("nut almond hazelnut walnut cashew pecan pistachio macadamia "
                           "peanut".split())}
# Describes the food, or is too general to be one. Dropped, it is mentioned (rule 4).
_VAGUE = frozenset("""
 fruit whole semi skimmed skim low lower reduced light lite lean less more salted unsalted
 sweetened unsweetened smoked roasted dried cooked raw hot spicy boneless skinless
 with without no not non zero added
 greek essential irish welsh english scottish british italian french spanish american european
 country farmhouse strong total plain mini single double triple
""".split())
# A cut or a shape: "Salmon Fillets" is looked up as "Salmon" too, and says so.
_SHAPES = frozenset("fillet filet minced slice finger piece chunk strip portion".split())

# Rule 3. "Free of what" in the words packets use; what is not here still counts, as itself.
_WHAT = {"dairy": "dairy", "milk": "dairy", "lait": "dairy", "latte": "dairy",
         "leche": "dairy", "milch": "dairy", "melk": "dairy", "gluten": "gluten",
         "glutine": "gluten", "lactose": "lactose", "lactosa": "lactose",
         "lattosio": "lactose", "laktose": "lactose", "lacto": "lactose",
         "soy": "soy", "meat": "meat"}
_MEATS = frozenset("meat chicken beef pork ham bacon turkey lamb duck fish tuna salmon prawn "
                   "sausage".split())
_FREE = r"(?:free|frei|fri|vrij)"
_NO = "no|non|not|without|zero|0"
_NO_ABROAD = "sans?|sin|senza|ohne|zonder|uden|utan"
# "Free" of something nobody eats, or of a cage.
_NOT_A_CLAIM = re.compile(r"\bfree range\b|\b(?:cage|gmo|cruelty|hormone|antibiotic|additive|"
                          r"preservative|pesticide|bpa|plastic|guilt|hassle) free\b"
                          r"|\bno \d+\b")
_FREE_FROM = re.compile(r"\bfree from\b(?: (.*))?")
_X_FREE = re.compile(rf"\b((?:\w+ (?:and|or|n) )*\w+) {_FREE}\b")
_JOINED = re.compile(rf"\b(\w{{2,}}?){_FREE}\b")
_NO_X = re.compile(rf"\b(?:{_NO}|{_NO_ABROAD}) (?:added )?(\w+)(?: (?:and|or) (\w+))?\b")
_LEFT_OVER = re.compile(rf"\b(?:{_FREE}|{_NO_ABROAD})\b")
_LESS = re.compile(r"\b(\w+?)s?less\b")

# A plant before a dairy word that ends the name is a drink or spread made of the plant.
# Rule 2 already asks for the plant; this also turns away "Potatoes, mashed, with milk".
_PLANTS = ("oat|soy|almond|coconut|rice|cashew|hemp|pea|hazelnut|macadamia|nut|pistachio|"
           "walnut|flax|quinoa|chickpea|potato|peanut|sesame|sunflower|spelt|buckwheat|"
           "millet|barley|tigernut|pecan|lupin|banana|pumpkin")
_REPLACES = _ALSO_FOODS | {"tofu"} | set(_PLANTS.split("|"))
_DAIRY = "milk|drink|cream|butter|cheese|yogurt"
_PLANT_DAIRY = re.compile(rf"\b({_PLANTS}) ?({_DAIRY})\b")
_AROUND = frozenset("based barista edition unsweetened sweetened creamy whole light "
                    "whipping cooking sour".split())
_FLAVOURS = frozenset({"chocolate", "vanilla"})
_VEGAN = re.compile(r"\b(?:vegan\w*|plantbased|plant)\b(?: based\b)?")
_MEATLESS = re.compile(rf"\b(?:vegetarian|veggy)\b|\b({'|'.join(_MEATS)}) (?:style|flavou?r)\b")
_INSTEAD = re.compile(r"\b(?:alternative|substitute|replacer|imitation|mock|faux|analogue)\b")

# What foodcore must not find in the food. Not lactose: lactose-free milk is milk.
_CONTAINS = {"gluten": {"gluten", "wheat"}, "wheat": {"wheat"}, "dairy": {"milk"},
             "nut": {"tree_nuts"}, "peanut": {"peanuts"}, "egg": {"egg"},
             "soy": {"soybeans"},
             "vegan": {"milk", "egg", "fish", "crustacean_shellfish", "molluscs"}}
_DAIRY_FOODS = frozenset({"cheese", "milk", "yogurt", "butter", "cream"})


def _stem(word: str) -> str:
    """One spelling per word, so singular and plural meet. Not always a real word."""
    if len(word) > 4 and word.endswith(("ies", "ie")):
        return word.removesuffix("s").removesuffix("ie") + "y"
    if len(word) > 4 and word.endswith(("oes", "ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


# "0.0" is said of alcohol, unless it is said of fat, sugar or salt; "0%" only on a drink.
_DRINK = re.compile(r"\b(?:beer|lager|ale|stout|ipa|pils\w*|cider|perry|wine|rose|prosecco|cava|"
                    r"champagne|sparkling|sangria|gin|rum|vodka|whisk(?:e)?y|tequila|spirit|"
                    r"liqueur|aperitif|cocktail|mojito|vermouth|bier|cerveza|birra|vino)s?\b")
_NOT_ALCOHOL = re.compile(r"\b(?:fat|sugar|salt|sodium|carbs?|kcal|yog\w*|milk|cream|cheese|quark|"
                          r"skyr|kefir|fromage)\b")
_NUMBER = re.compile(r"(?<![\d.,])(\d[\d.,]*)(?:\s*%)?")
_ZERO_PERCENT = re.compile(r"(?<![\d.,])0\s*%")
_NEARLY_ZERO = re.compile(r"(?<![\d.,])0?[.,]\d+\s*%")
_NO_ALCOHOL = re.compile(r"\bnon?[ -]?alcohol(?:ic)?\b|\bde-?alcoholi[sz]ed\b|\balcohol[ -]?free\b|"
                         r"\b(?:zero|without|0%) alcohol\b|\balcohol removed\b|\balkoholfrei\w*")


def _alcohol(text: str) -> str:
    """"Lager 0,0%" and "non-alcoholic lager" say one thing, in one word."""
    text = _NO_ALCOHOL.sub(" alcoholfree ", text)
    if _NOT_ALCOHOL.search(text):
        return text
    # The whole number first: one pattern for both takes minutes on a very long one.
    text = _NUMBER.sub(lambda m: " alcoholfree " if re.fullmatch(
        r"0+[.,]0+", m[1].rstrip(".,")) else m[0], text)
    if _DRINK.search(text):
        text = _ZERO_PERCENT.sub(" alcoholfree ", text)
        text = _NEARLY_ZERO.sub(" alcohol ", text)         # 0.5% is little, and not none
    return text


def _plain(text) -> str:
    """Lower-case words without accents or punctuation; "G.F." and "g f" become "gf"."""
    text = unicodedata.normalize("NFKD", _alcohol((text or "").lower()))
    # Only the marks Latin, Greek and Cyrillic share are accents. In other scripts a mark is
    # a letter: without them Hindi "oil" and "sesame" were one word.
    text = unicodedata.normalize("NFC", "".join(
        c for c in text if not "\u0300" <= c <= "\u036f")).replace("'", "")
    # (U+FE00 to FE0F only choose how an emoji is drawn.)
    text = "".join(c if c.isalnum() or unicodedata.category(c) in ("Mn", "Mc")
                   and not "\ufe00" <= c <= "\ufe0f" else " " for c in text)
    words = [_stem(w) for w in text.split() if any(c.isalnum() for c in w)]
    text = " ".join(_SAME.get(w, w) for w in words)
    text = re.sub(r"\bsoymilk\b", "soy milk", text)
    text = re.sub(r"\bfreefrom\b", "free from", text)
    return re.sub(r"\b([dg]) f\b", r"\1f", text)


def _what(word: str) -> str:
    return _WHAT.get(word, word)


@lru_cache(maxsize=8192)
def _read(text: str) -> tuple[frozenset, str]:
    """(claims, the rest) of a plain name. A claim is "free:<what>", "vegan", ..."""
    said = set()
    text = _NOT_A_CLAIM.sub(" ", text)

    def take(pattern, claim):
        nonlocal text

        def one(m):
            found = claim(m)
            if not found:
                return m[0]
            said.update(found)
            return " "
        text = " ".join(pattern.sub(one, text).split())

    def free(words):
        return {f"free:{_what(w)}" for w in words if w and w not in ("and", "or", "n")}

    def named(m):
        # "Free From White Bread" does not say from what, so no food can say the same.
        known = [w for w in (m[1] or "").split() if w in _WHAT or w in _CONTAINS]
        return free(known) or {"unnamed"}

    def negated(m):
        words = [w for w in m.groups() if w]
        if m[0].split()[0] in _NO.split("|"):       # "no bake" is not a claim
            words = [w for w in words if _what(w) in _CONTAINS or w in _WHAT
                     or w in food_words()]
        return free(words)

    if re.search(r"\bgf\b", text):
        said.add("free:gluten")
    if re.search(r"\bdf\b", text):
        said.add("free:dairy")
    text = re.sub(r"\b[dg]f\b", " ", text)
    take(re.compile(r"\bdairy (?:alternative|substitute)\b"), lambda m: {"free:dairy"})
    take(_FREE_FROM, named)
    take(_X_FREE, lambda m: free(_only_listed(m[1])))
    take(_JOINED, lambda m: free([_stem(m[1])]))
    take(_LESS, lambda m: free([m[1]]) if m[1] in _MEATS or _what(m[1]) in _CONTAINS else None)
    take(_NO_X, negated)
    take(re.compile(r"\blacto(?!se\b|bac)\w*\b"), lambda m: {"free:lactose"})
    take(_LEFT_OVER, lambda m: {"unnamed"})
    take(_VEGAN, lambda m: {"vegan"})
    take(_MEATLESS, lambda m: {"free:meat"})
    take(_INSTEAD, lambda m: {"instead"})
    return frozenset(said), text


def makes_a_claim(text: str) -> bool:
    """Whether a text says what a food is free of, or what it stands in for."""
    return bool(_read(_plain(text))[0])


def _only_listed(text: str) -> list[str]:
    """The end of "white bread gluten and dairy": words joined by "and"."""
    words = text.split()
    out = [words[-1]]
    while len(words) >= 3 and words[-2] in ("and", "or", "n"):
        words = words[:-2]
        out.append(words[-1])
    return out


def _ends_in_plant_dairy(text: str) -> set[str]:
    """Only where the dairy word ends the name: "almond milk chocolate" is chocolate."""
    words = [w for w in text.split()
             if w not in _HARMLESS and w not in _AROUND and not w.isdigit()]
    words = [w for w in words[:-1] if w not in _FLAVOURS] + words[-1:]
    return _plant_dairy(" ".join(words[-2:]))


def _plant_dairy(text: str) -> set[str]:
    return {f"{plant} {'milk' if dairy == 'drink' else dairy}"
            for plant, dairy in _PLANT_DAIRY.findall(text)}


class Asked:
    """What a product's names say it is: `claims`, and the `words` of its own name that
    a food must account for."""

    def __init__(self, name: str, without_brand: str, brand: str = "", *also: str):
        # `also`, its family and concept, count for what they claim and not word by
        # word: "Dairy" as a family says nothing about what the name left out. So does
        # the brand ("Tesco Free From"), but for the foods made to replace others that
        # it may name: "Mince" by Quorn.
        self.claims = frozenset()
        for text in (name, brand, *also):
            claims, rest = _read(_plain(text))
            self.claims |= claims | _ends_in_plant_dairy(rest)
        _, rest = _read(_plain(without_brand))
        self.words = (frozenset(w for w in rest.split() if not w.isdigit())
                      | set(_plain(brand).split()) & _REPLACES)


def names_only_a_claim(asked: Asked, text: str) -> bool:
    """Whether these words are just what the product is free from. "Pain sans gluten"
    must not be looked up as "gluten"."""
    words = [w for w in _plain(text).split() if w not in _HARMLESS]
    return all(f"free:{_what(w)}" in asked.claims for w in words)


def known_part(text: str, unknown: set) -> str:
    """What was looked up, less the words the foods turned out not to have."""
    return " ".join(w for w in text.split() if not set(_plain(w).split()) & unknown) or text


def without_shape(text: str) -> str:
    return " ".join(w for w in text.split() if _plain(w) not in _SHAPES)


def food_words() -> frozenset:
    """Every word in the names of the reference foods, brands in capitals apart."""
    return food_reference.name_words(_vocabulary) | _ALSO_FOODS


def _vocabulary(names) -> frozenset:
    return frozenset(w for name in names
                     for w in _plain(re.sub(r"\b[A-Z][A-Z'&-]+\b", " ", name)).split()
                     if not w.isdigit())


def _says(claim: str, food: frozenset, plants: set) -> bool:
    """Whether a food's own claims cover one of the product's."""
    if claim in food or claim in plants:
        return True
    if claim in ("free:dairy", "free:lactose", "vegan", "instead"):
        return ("vegan" in food or bool(plants)
                or (claim == "free:lactose" and "free:dairy" in food))
    if claim.removeprefix("free:") in _MEATS:
        return bool({"free:meat", "vegan"} & food)
    if claim == "free:fat":
        return "free:milkfat" in food
    return False


def unmatched(asked: Asked, matched_on: str, food_name: str) -> frozenset | None:
    """None when the food may not be suggested. Otherwise the words of the product's
    name that nothing is known about and that neither the look-up nor the food has.

    `matched_on` is what was looked up. foodcore only returns foods with every word of
    it, or the one it has reviewed as its ordinary meaning.
    """
    name = _plain(food_name)
    food, _ = _read(name)
    # Peanut butter is no dairy, but it is not what "Vegan Butter" means either.
    plants = {p for p in _plant_dairy(name)
              if not p.endswith("butter") or p.split()[0] in asked.words}
    have = set(name.split())
    if "nonfat" in have or "skim" in have:
        food |= {"free:fat"}
    if not all(_says(claim, food, plants) or _is_dairy_anyway(claim, name)
               for claim in asked.claims):
        return None
    if _contradicts(asked.claims, name):
        return None
    have |= set(_plain(matched_on).split()) - _NOT_THE_SAME
    if plants:
        have.add("drink")
    unknown = set()
    for word in asked.words - have - _HARMLESS:
        if _KINDS.get(word, frozenset()) & have:
            continue
        if word in food_words() and word not in _VAGUE | _SHAPES:
            return None
        unknown.add(word)
    return frozenset(unknown)


def _is_dairy_anyway(claim: str, name: str) -> bool:
    """"Vegetarian Cheddar" is cheese: the word is about the rennet, not about meat."""
    return claim == "free:meat" and name.split()[:1] and name.split()[0] in _DAIRY_FOODS


def _contradicts(claims, name: str) -> bool:
    """A food can say it and contain it: "coconut cream, ... prepared with whole milk".
    The plant's own milk is taken out first, or soy yogurt would count as dairy."""
    allergens = set()
    for claim in claims:
        what = "dairy" if " " in claim else claim.removeprefix("free:")
        allergens |= _CONTAINS.get(what, set())
    return bool(allergens) and food_reference.contains_allergen(
        _PLANT_DAIRY.sub(" ", name), frozenset(allergens))
