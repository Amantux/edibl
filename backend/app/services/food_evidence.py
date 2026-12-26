"""Reading weights and measures out of text nobody here wrote.

Packets, label photos and web pages are untrusted, and so is what a model says
about them. The rule this module enforces: **a number is read by this code from
the source's own words, never taken from a model.** A model may only point at a
passage; ``supported_measure`` and friends find that passage in the source, parse
it here, and drop the claim unless the same number and unit come out.

Every pattern is deliberately narrow, and the words around a number are held to an
allowlist: a word this module does not know, and the food's own name does not have,
may be another food ("honey: 1 cup"), a nutrient ("4 g plant protein") or a recipe
step, so the number is left out. A missed number is "no answer", which a person can
fill in; a wrong one would be converted into stock deductions.
Pure functions: no network, no database.
"""
from __future__ import annotations

import html
import re
import unicodedata
from functools import wraps

from .quantity import convert
from .units import canonical_unit

# Nothing edible is outside this: puffed rice is about 0.06 g/ml, salt about 1.2.
DENSITY_MIN, DENSITY_MAX = 0.05, 2.0
# Sources further apart than this are both shown and flagged, never averaged.
DISAGREEMENT = 0.15
TEXT_MAX = 20_000          # characters of one source looked at
QUOTE_MAX = 160


def normalise(text, limit=TEXT_MAX) -> str:
    """One-line text with ordinary characters, for matching and for display.

    Fractions are spelled out BEFORE compatibility folding, which would turn
    "1½" into "11/2"; footnote digits become spaces for the same reason ("15²"
    is not 152).
    """
    s = str(text or "")[:limit]
    for _ in range(4):
        plain = html.unescape(s)
        if plain == s:
            break
        s = plain
    s = "".join(f" {unicodedata.normalize('NFKC', c)} "
                if unicodedata.decomposition(c).startswith("<fraction>")
                else " " if unicodedata.category(c) == "No" else c for c in s)
    s = unicodedata.normalize("NFKC", s).replace("\u2044", "/")
    s = s.replace("\u2019", "'").replace("\u2018", "'")
    s = "".join(" " if c.isspace() or unicodedata.category(c) == "Cc"
                else "" if unicodedata.category(c)[0] == "C" else c for c in s)
    return " ".join(s.split())


# --- plain text ------------------------------------------------------------------

_LINKISH = re.compile(r"https?:|www\.|://|@|[^\W_][\w-]*\.[a-z]{2,}", re.I)
_MARKUP = re.compile(r"<[^<>]{0,500}>")


def plain(text, limit) -> str:
    """Text with no markup or markdown left in it, cut at ``limit`` characters.

    Tags are removed, then every character markup needs, so a tag that only
    forms once another is removed cannot survive either.
    """
    s = _MARKUP.sub(" ", normalise(text))
    s = re.sub(r"!?\[([^\[\]]{0,200})\]\([^()]{0,500}\)", r"\1", s)
    s = " ".join(re.sub(r"[<>`*_#\[\]{}|\\~^]", " ", s).split())
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


# Whether a food is free of an allergen is never answered from the web or a photo:
# not in a description, not in a name. Broad on purpose; the cost is a sentence.
_ABSENCE = re.compile(
    r"allerg|intoleran|\breact|sensitiv|c(?:o)?eliac|\bcontains?\b|\bcontaining\b|\btraces?\b|"
    r"[\s-]free\b(?![\s-]?rang)|\bfree\s+(?:from|of)\b|free\s?from|"
    r"\b(?:gluten|dairy|lactose|nut|peanut|egg|wheat|soya?|milk|sesame|fish)"
    r"(?:free|less|frei)\b|\bnon[\s-]?dairy\b|"
    r"\b(?:safe|suitable|ok|okay|fine)\s+(?:for|to)\b|\b(?:sans|sin|ohne|senza)\b", re.I)
_ALLERGEN = re.compile(
    r"gluten|wheat|barley|\brye\b|dairy|milk|lactose|casein|\beggs?\b|\bnuts?\b|peanut|"
    r"almond|cashew|walnut|hazelnut|pecan|pistachio|\bsoya?\b|sesame|\bfish\b|shellfish|"
    r"crustacean|mollus[ck]|mustard|celery|lupin|sul[fp]h?ite", re.I)
_NEGATION = re.compile(r"\b(?:no|not|non|without|free(?![\s-]?rang)|zero|0|never|none|nil|lacks?|\w*n't|"
                       r"absent|removed|exclud\w*|avoid\w*|never)\b", re.I)


def is_allergen_claim(text) -> bool:
    s = str(text or "")
    return bool(_ABSENCE.search(s) or (_ALLERGEN.search(s) and _NEGATION.search(s)))


def label(text, limit) -> str:
    """Plain text safe to show beside a source, or "" if it is a claim or a link."""
    raw = normalise(text)
    return "" if _LINKISH.search(raw) or is_allergen_claim(raw) else plain(raw, limit)


_ADDRESSES_READER = re.compile(
    r"\b(?:ignore|instructions?|prompt|system|assistant|click|visit|subscribe|"
    r"password|download|call|email|text us|buy|order now)\b", re.I)


def description(text, name="", limit=300) -> str:
    """At most two plain sentences saying what a food is, or "".

    A sentence goes when it makes an allergen claim, holds a link, talks to the
    reader, or has a number the product's own name does not: a description cannot
    be checked against a quote, so it does not get to state quantities.
    """
    kept = []
    known = set(re.findall(r"\d+", normalise(name)))
    # Links are judged before ``plain`` can break them up.
    for raw in re.split(r"(?<=[.!?])\s+", normalise(text, 2000)):
        s = plain(raw, limit)
        if (len(s) < 8 or _LINKISH.search(raw) or is_allergen_claim(s)
                or _ADDRESSES_READER.search(s)
                or not set(re.findall(r"\d+", s)) <= known):
            continue
        if len(" ".join([*kept, s])) > limit:
            break
        kept.append(s)
        if len(kept) == 2:
            break
    return " ".join(kept)


_NAME_OK = re.compile(r"[^\W\d_][^\W\d_ '&,()-]*(?:[ '&,()-]+[^\W\d_]+\)?)*")


def food_name(text) -> str:
    """A short name made of words, or "": no digits, links or allergen claims."""
    raw = normalise(text, 200)
    s = plain(raw, 60)
    if (len(s) < 2 or len(s) > 60 or len(s.split()) > 7 or _LINKISH.search(raw)
            or is_allergen_claim(s) or _ADDRESSES_READER.search(s)
            or not _NAME_OK.fullmatch(s)):
        return ""
    return s


# --- numbers -----------------------------------------------------------------------

_N = r"(?:[0-9]{1,3}\s[0-9]/[0-9]{1,2}|[0-9]{1,2}/[0-9]{1,2}|[0-9]{1,5}(?:[.,][0-9]{1,3})?)"
_WORDS = {"a": 1.0, "an": 1.0, "one": 1.0, "two": 2.0}
_WT = r"(?:kilograms?|kilogrammes?|kg|grams?|grammes?|gr?|ounces?|oz|pounds?|lbs?)\b"
_VOL = (r"(?:tablespoons?|tbsps?|tbs|teaspoons?|tsps?|cups?|fluid\sounces?|fl\.?\s?oz|"
        r"millilit(?:er|re)s?|ml|lit(?:er|re)s?|l)\b")
_LEVEL = r"(?:(?:level|metric|us)\s)?"
# "=", "is about", "weighs", "(": what may stand between a measure and its weight.
_JOIN = (r"[\s(=≈:–—/-]{0,5}(?:(?:is|are|weighs?|equals|about|approx\.?|approximately|"
         r"roughly|around)[\s(:]{1,3}){0,3}")
_NUTRIENT = (r"(?:protein|(?:total\s|saturated\s|trans\s)?fat|saturates|carb\w*|sugars?|"
             r"fib(?:er|re)|salt|sodium|cholesterol|energy|calories|kcal|caffeine|alcohol)")
_IS_NUTRIENT = re.compile(rf"\b{_NUTRIENT}\b", re.I)
# After a weight: a range, "per 100", a multipack.
_AFTER = r"(?!\s*(?:-|–|to\b)\s*[0-9])(?!\s*(?:per|/)\s*100)(?!\s*[x×]\s*[0-9])"

_VOL_THEN_WT = re.compile(
    rf"(?P<va>\b(?:a|an|one|two)|{_N})\s?{_LEVEL}(?P<vu>{_VOL})\.?"
    rf"(?:\s?\(\s?{_N}\s?ml\s?\))?"
    # "1 cup of flour weighs", "1 cup sifted flour (": a few words naming a food.
    rf"(?:\s(?:of\s)?(?P<of>[a-z][a-z'-]*(?:\s[a-z][a-z'-]*){{0,4}}?)"
    rf"(?=\s?(?:[(=≈:]|is\b|are\b|weighs?\b|equals\b)))?"
    rf"(?P<join>{_JOIN})(?:{_N}\s?oz\.?\s?[/,;|]?\s?)?"
    rf"(?P<wa>{_N})\s?(?P<wu>{_WT}){_AFTER}", re.I)
_WT_THEN_VOL = re.compile(
    rf"(?P<wa>{_N})\s?(?P<wu>{_WT})(?P<join>\s?(?:\(|=|≈|per\b|/|is\b)\s?(?:about\s|approx\.?\s)?)"
    rf"(?P<va>(?:a|an|one|two)\s|{_N}\s?|){_LEVEL}(?P<vu>{_VOL})", re.I)
_ITEM = re.compile(
    rf"(?P<n>\b(?:one|two)|\b[0-9]{{1,3}})\s(?P<noun>[a-z][a-z-]*(?:\s[a-z][a-z-]*){{0,2}}?)"
    rf"(?:\s?\(\s?(?:about\s|approx\.?\s)?|\s(?:weighs|=)\s(?:about\s)?)"
    rf"(?:{_N}\s?oz\.?\s?[/,;|]?\s?)?(?P<wa>{_N})\s?(?P<wu>{_WT}){_AFTER}", re.I)
_WEIGHT = re.compile(rf"(?P<wa>{_N})\s?(?P<wu>{_WT}){_AFTER}", re.I)

# What must not come right before a number: the rest of a longer number, range or
# multipack ("2-3 tbsp", "4 x 125 g"), or a part of one ("half a cup").
_CUT_NUMBER = re.compile(r"(?:[0-9]\s*(?:-|–|—|/|x|×|\*|'|&|\+|to|or|and|plus)\s*|[0-9][.,]?|[0-9]\s|/\s?|"
                         r"\b(?:half|quarters?|thirds?)\s(?:of\s)?)$", re.I)
_NUTRIENT_BEFORE = re.compile(rf"\b{_NUTRIENT}\b[^.;]{{0,25}}$", re.I)

_PACKS = set("pack packet package can tin jar bottle box bag carton tub pouch container "
             "tube".split())

# --- which food is a number about? ---------------------------------------------------

# Words that say how a food was measured or sold, not which food it is.
_STATE = set(
    "large medium small creamy smooth crunchy runny raw dry uncooked plain natural organic "
    "unsalted salted canned tinned fine coarse sifted unsifted packed loosely lightly firmly "
    "filled spooned level levelled leveled unbleached bleached "
    "skimmed skim semi flakes chunks".split())
_FILLER = set(
    "a an the this it of is are weighs weigh weighing weight weights wt equals equal about "
    "approx approximately roughly around when one two each per serving servings size portion "
    "nutrition facts information typical values amount volume measure measures us uk metric "
    "imperial net drained e g gr kg gram grams gramme grammes kilogram kilograms oz ounce "
    "ounces lb lbs pound pounds ml millilitre millilitres milliliter milliliters l litre "
    "litres liter liters cup cups tbsp tbsps tbs tablespoon tablespoons tsp tsps teaspoon "
    "teaspoons fl fluid contents".split())
# After a finished fact, these start something else.
_NEXT = set("on over for provide contains contain has have provides per serving "
            "servings amount nutrition ingredients calories energy total typical daily to "
            "at from is are".split())
# Things a food is counted in.
_COUNTED = {"cooky", "biscuit", "egg", "slice", "piece", "tortilla", "wrap", "scoop",
            "sausage", "bar", "square", "cracker", "crisp", "chip", "bun", "roll", "bagel",
            "muffin", "clove", "fillet", "cube", "stick", "sheet", "pancake", "waffle",
            "sachet", "ball", "burger", "patty", "finger", "stock", "rasher", "crumpet",
            "nugget", "wafer", "rice", "cake"}
# What else the title of a page about one food may say.
_TITLE = set("nutrition facts information calories conversion conversions convert to in how "
             "much many does do g x pack ct count".split())
_WORD = re.compile(r"[^\W\d_]+")
# The end of a statement. An abbreviation's dot is not one; reading on is the safe side.
_END = re.compile(r"(?<!\bapprox)(?<!\bwt)(?<!\boz)(?<!\btbsp)(?<!\btsp)(?<!\bfl)(?<!\blb)"
                  r"(?<!\.)[.!?](?=\s|$)|[;•]", re.I)
_CUT = "..."                 # normalise() spells the ellipsis character this way too


def _stem(word) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith(("ies", "ie")):
        return re.sub("ies?$", "y", w)
    if len(w) > 4 and re.search(r"(?:o|s|x|ch|sh)es$", w):
        return w[:-2]
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _stems(text) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text)}


class Subject:
    """The food a text is searched for. ``sure``: the text is this product's own
    label. Otherwise the statement or the page title has to name the food."""

    def __init__(self, name, brand="", title="", sure=False):
        self.own = _stems(f"{name} {brand}")
        # "Tuna in brine" is tuna; the brand and "large" are not what a food is.
        what = _stems(re.split(r"\s(?:in|with)\s", name, maxsplit=1, flags=re.I)[0])
        self.what = (what - _stems(brand) - {_stem(w) for w in _STATE}) or what
        self.sure = sure
        self.nutrient = bool(_IS_NUTRIENT.search(name))
        self.seen = {}              # what each parser found, per text
        # "Lemon tahini dressing" is not about tahini. What follows the last "|" is
        # the site's name.
        about = _WORD.findall(title.rsplit(" | ", 1)[0])
        self.titled = (all(self.knows(w) or w.lower() in _TITLE for w in about)
                       and self.named(about))

    def knows(self, word) -> bool:
        return (_stem(word) in self.own or word.lower() in _STATE
                or word.lower() in _FILLER)

    def named(self, words) -> bool:
        """The statement alone names the food, all of it."""
        return self.what <= {_stem(w) for w in words}


def _once(parse):
    """Parse a text once per food: a reply may point at the same page many times."""
    @wraps(parse)
    def parsed(text, food=""):
        food = _subject(food)
        key = (parse.__name__, text)
        if key not in food.seen:
            food.seen[key] = parse(text, food)
        return food.seen[key]
    return parsed


def _subject(food) -> Subject:
    return food if isinstance(food, Subject) else Subject(food, sure=True)


def _statement(text, start, end, food, counted=False) -> list[str] | None:
    """The words of the statement a number at ``start:end`` belongs to, or None when
    one of them could make it about something else, or part of it is missing.
    ``counted``: the match is "3 cookies (34 g)", whose noun does not name the food."""
    ends = [m.end() for m in _END.finditer(text, max(0, start - 300), start)]
    before = text[ends[-1] if ends else max(0, start - 300):start]
    if _CUT in before or (not ends and start > 300):
        return None
    left = _WORD.findall(before)
    seen = []
    for i, w in enumerate(reversed(left)):
        # "Calories 190 Serving size 1 tbsp": the label starts afresh, unless what
        # stands right before it names a food.
        if seen[-2:] == ["size", "serving"] and w.lower() in _NEXT:
            break
        if not food.knows(w):
            return None
        seen.append(w.lower())
    inside = _WORD.findall(text[start:end])
    if not all(food.knows(w) or _stem(w) in _COUNTED for w in inside):
        return None
    rest = text[end:end + 200]
    if text[start:end].count("(") > text[start:end].count(")"):
        shut = rest.find(")")
        if not 0 <= shut <= 40 or not all(map(food.knows, _WORD.findall(rest[:shut]))):
            return None
        rest = rest[shut + 1:]
    right = []
    stop = _END.search(rest)
    for m in re.finditer(r"[^\W\d_]+|\.\.\.|[0-9]+(?:\.[0-9]+)?\s?%?",
                         rest[:stop.start()] if stop else rest):
        if m.group() == _CUT:
            return None
        if m.group()[0].isdigit():
            if m.group().endswith("%"):
                continue                     # "8 g (12%) fat"
            break
        if not food.knows(m.group()) and m.group().lower() not in _PACKS:
            if m.group().lower() in _NEXT and right[-1:] != ["of"]:
                break
            return None
        right.append(m.group().lower())
    words = [*seen, *inside, *right]
    naming = [*seen, *right] if counted else words
    if not food.named(naming):
        # "1 cup butter" is not peanut butter, and "20 g protein" not protein yogurt.
        if (any(_IS_NUTRIENT.fullmatch(w) for w in naming)
                or not food.sure and (food.what & _stems(" ".join(naming)) or not food.titled)):
            return None
    return words


# --- numbers in statements -------------------------------------------------------------


def number(text) -> float | None:
    """"1 1/2", "1/4", "1.5", "1,5", "1,000" as a number, else None."""
    s = str(text or "").strip().lower()
    if s in _WORDS or s == "":
        return _WORDS.get(s, 1.0)
    try:
        if "/" in s:
            *whole, frac = s.split()
            top, bottom = frac.split("/")
            return float(whole[0] if whole else 0) + float(top) / float(bottom)
        if re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", s):
            return float(s.replace(",", ""))
        return float(s.replace(",", "."))
    except (ValueError, ZeroDivisionError):
        return None


def _grams(amount, unit) -> float | None:
    n, unit = number(amount), unit.lower()
    # "1.500 g" is 1500 in half of Europe; "5/6 g" is five or six.
    if unit[0] == "g" and re.fullmatch(r"[1-9][0-9]{0,2}\.[0-9]{3}|.*/.*", str(amount)):
        return None
    return None if n is None else convert(n, canonical_unit(unit), "g")


def _volume_unit(text) -> str:
    u = re.sub(r"\s+", " ", text.lower()).rstrip(".")
    return "fl oz" if u.startswith("fl") else canonical_unit(u)


def millilitres(amount, unit) -> float | None:
    return convert(amount, "floz" if unit == "fl oz" else unit, "ml")


@_once
def measures_in(text, food) -> list[dict]:
    """Every "volume = weight" the text states: {amount, unit, grams, span}."""
    out = []
    for rx in (_VOL_THEN_WT, _WT_THEN_VOL):
        for m in rx.finditer(text):
            if _CUT_NUMBER.search(text[max(0, m.start() - 20):m.start()]):
                continue
            words = _statement(text, *m.span(), food)
            if words is None:
                continue
            join = m.group("join").strip()
            # With no bracket or "=", two figures side by side may be two columns:
            # only a row that names the food itself counts.
            if not join and (not food.named(words) or (
                    not food.nutrient and re.search(rf"\b{_NUTRIENT}\b", text, re.I))):
                continue
            amount, unit = number(m.group("va")), _volume_unit(m.group("vu"))
            if unit in ("l", "ml") and join.lower() in ("per", "/"):
                continue                     # "60 g per litre" is a dose
            grams = _grams(m.group("wa"), m.group("wu"))
            if not amount or not grams or grams < 0.05:
                continue
            ml = millilitres(amount, unit)
            if not ml or not DENSITY_MIN <= grams / ml <= DENSITY_MAX:
                continue
            # "1 cup (8 oz)" is nearly always fluid ounces with the "fl" left out.
            if canonical_unit(m.group("wu")) == "oz" and \
                    abs(convert(ml, "ml", "floz") / number(m.group("wa")) - 1) < 0.03:
                continue
            out.append({"amount": amount, "unit": unit, "grams": round(grams, 2),
                        "span": m.span()})
    return out


@_once
def items_in(text, food) -> list[dict]:
    """Every "3 cookies (34 g)": {item, grams each, the grams printed, span}. The
    thing counted is the food itself or a word like "slice", never a serving."""
    out = []
    for m in _ITEM.finditer(text):
        words = _WORD.findall(m.group("noun").lower())
        n, grams = number(m.group("n")), _grams(m.group("wa"), m.group("wu"))
        if (_CUT_NUMBER.search(text[max(0, m.start() - 20):m.start()])
                or not n or not grams or not 0.05 <= grams / n <= 5000
                or not all(_stem(w) in food.own | _COUNTED or w in _STATE for w in words)
                or words[-1] in _STATE | _PACKS
                or _statement(text, *m.span(), food, counted=True) is None):
            continue
        out.append({"item": " ".join(words), "grams": round(grams / n, 2), "printed": grams,
                    "span": m.span()})
    return out


_NOT_A_PACK = re.compile(r"\b(?:servings?|portions?|per|contains?|less than|up to|over|under|"
                         r"from|save|extra|each)\b[^0-9]{0,20}$", re.I)
_MEASURED = re.compile(rf"\b(?:per|servings?|portions?|{_VOL})(?![a-z])", re.I)
_WEIGHTS_MAX = 60            # a page with more is a table, not a packet
_SEVERAL = re.compile(r"\b(?:[2-9]|[1-9][0-9]+)\s?-?(?:pack|pk|count|ct|cans?|tins?|bars?|bottles?|"
                      r"jars?|bags?|tubs?|pouch(?:es)?|packets?|sachets?|pieces?|pcs)\b|"
                      r"\b[0-9]+\s?[x×]\s?[0-9]|\b(?:pack|box|case|set|bag)s?\s(?:of|contains)\s[0-9]|"
                      r"\bmulti-?pack|\b[0-9]+\s(?:in|per)\s(?:a|an|each|the)\b|\beach\b|"
                      r"\bx\s?[0-9]+\b", re.I)
_LABEL = re.compile(r"\b(?:(net|drained)\b(?:\s(?:weight|wt|contents)\b\.?)?)", re.I)
_LABEL_AFTER = re.compile(r"\s?\(?\s?(net|drained|℮)(?!\w)(\s(?:weight|wt)\b\.?)?", re.I)


def _pack_label(text, last, m) -> tuple[str | None, int, int, bool]:
    """(net or drained, where the label starts, where it ends, clear) for one weight.
    A label belongs to one number only: "240 g drained, 400 g net"."""
    before = list(_LABEL.finditer(text, max(last, m.start() - 40), m.start()))
    left = before[-1] if before else None
    right = _LABEL_AFTER.match(text, m.end())
    if right:
        side = "drained" if right.group(1).lower() == "drained" else "net"
        nexts = re.match(r"\s?:?\s?[0-9]", text[right.end():])
        if left and left.group(1).lower() == side or not (left or nexts):
            return side, left.start() if left else m.start(), right.end(), True
        if not (left and nexts):
            return None, m.start(), right.end(), False
    if left:
        return left.group(1).lower(), left.start(), m.end(), True
    if re.search(r"℮\s?$", text[last:m.start()]):
        return "net", m.start(), m.end(), True
    return None, m.start(), m.end(), True


@_once
def packs_in(text, food) -> list[dict]:
    """The weight of the whole pack: {kind: net|drained, grams, labelled, span}.

    Nothing if the text has several weights that could be it, or several packs.
    "14 oz (397 g)" is one weight printed twice, and the metric one is kept.
    """
    weights = list(_WEIGHT.finditer(text))
    if len(weights) > _WEIGHTS_MAX or _SEVERAL.search(text):
        return []
    # "1 cup (240 g)" and "3 cookies (34 g)" are not the pack, whatever the food.
    parts = [m.span() for rx in (_VOL_THEN_WT, _WT_THEN_VOL, _ITEM) for m in rx.finditer(text)
             if rx is not _ITEM
             or not set(_WORD.findall(m.group("noun").lower())) & (_PACKS | _FILLER)]
    rows, last = [], 0
    for m in weights:
        lead = text[max(last, m.start() - 40):m.start()]
        kind, start, end, clear = _pack_label(text, last, m)
        last = end
        nutrient = _NUTRIENT_BEFORE.search(lead)
        if not kind and (nutrient and not food.nutrient or _NOT_A_PACK.search(lead)
                         or re.match(rf"\)?\s?(?:of\s)?(?:\w+\s)?{_NUTRIENT}\b", text[m.end():], re.I)
                         or _MEASURED.search(lead)
                         or _MEASURED.search(text[m.end():m.end() + 12])
                         or any(a <= m.start() < b for a, b in parts)):
            continue
        grams = _grams(m.group("wa"), m.group("wu"))
        after = _WORD.match(text[m.end():].lstrip(" )"))
        near = {w.lower() for w in _WORD.findall(lead)[-1:]} | (
            {after.group().lower()} if after else set())
        words = _statement(text, m.start(), m.end(), food)
        fits = (clear and grams is not None and 1 <= grams <= 30_000 and words is not None
                and not _CUT_NUMBER.search(text[max(0, m.start() - 20):m.start()])
                # "Salt 1 g" on a packet of salt is a nutrient row.
                and (kind or not food.nutrient or near & _PACKS
                     or len(food.what) > 1 and food.named(words)))
        rows.append({"kind": kind or "net", "grams": round(grams or 0, 2),
                     "labelled": bool(kind), "span": (start, end),
                     "number": m.span(), "fits": fits, "metric": "o" not in m.group("wu").lower()})
    out = []
    for r in rows:
        rivals = [o for o in rows if o["kind"] == r["kind"] and (o["labelled"] or not r["labelled"])]
        same = [o for o in rivals if _close(o["grams"], r["grams"], 0.03)]
        if not r["fits"] or len(same) < len(rivals):
            continue
        # The second printing of a labelled weight is that weight.
        twin = next((o for o in rows if o is not r and o["labelled"] and not r["labelled"]
                     and o["fits"] and _close(o["grams"], r["grams"], 0.03)), None)
        out.append({**r, "labelled": r["labelled"] or bool(twin)})
    keep = [r for r in out if r["metric"]] or out
    return [{k: r[k] for k in ("kind", "grams", "labelled", "span", "number")} for r in out
            if r in keep or all(k["kind"] != r["kind"] for k in keep)]


# --- does the source say so? --------------------------------------------------------


def _close(a, b, by=0.01) -> bool:
    return abs(a - b) <= by * max(abs(a), abs(b))


def _figure(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < value < 1e6 else None


def _spots(quote, text) -> list[tuple[int, int]]:
    """Where the quote occurs in the source, ignoring case. [] is "not there"."""
    q, t = normalise(quote, QUOTE_MAX + 1).lower(), text.lower()
    if not 3 <= len(q) <= QUOTE_MAX or len(t) != len(text):
        return []
    return [(m.start(), m.end()) for m in re.finditer(re.escape(q), t)][:20]


def _stated(found, spots) -> list[dict]:
    """Those whose number and unit lie wholly inside the quote."""
    return [f for f in found if any(
        a <= f.get("number", f["span"])[0] and f.get("number", f["span"])[1] <= b
        for a, b in spots)]


def quoted(text, found) -> str | None:
    """The words a number was read from, and only those: the rest of a model's quote
    could hold anything."""
    start, end = found["span"]
    if text[start:end].count("(") > text[start:end].count(")"):
        end = text.find(")", end) + 1 or end
    return label(text[start:end], QUOTE_MAX) or None


def supported_measure(claim, text, food="") -> dict | None:
    """The measure a claim points at, as read from ``text`` itself, or None.

    The whole source is parsed and only what lies inside the quote counts, so a
    quote cut to change its meaning ("2 tbsp" out of "1/2 tbsp") proves nothing.
    """
    grams, amount = _figure(claim.get("grams")), _figure(claim.get("amount"))
    unit = _volume_unit(str(claim.get("unit") or ""))
    if grams is None or amount is None:
        return None
    for f in _stated(measures_in(text, food), _spots(claim.get("quote"), text)):
        if f["unit"] == unit and _close(f["amount"], amount) and _close(f["grams"], grams):
            return f
    return None


def supported_weight(claim, text, food="") -> dict | None:
    """The same for one item's or the pack's weight. Which of them it is, and net or
    drained, is decided by the source's words, never by the model's label."""
    grams = _figure(claim.get("grams"))
    spots = _spots(claim.get("quote"), text)
    if grams is None or not spots:
        return None
    for f in _stated(items_in(text, food), spots):
        # The model is asked for the printed number; the division is done here.
        if _close(f["printed"], grams) or _close(f["grams"], grams, 0.02):
            return {**f, "per": "item", "kind": None}
    for f in _stated(packs_in(text, food), spots):
        if _close(f["grams"], grams):
            return {**f, "per": "pack", "item": None}
    return None


def focus(text, limit=1500) -> str:
    """What the model gets of a long page: its start and the parts that state a weight.
    Never parsed for numbers itself: a cut can change what one says."""
    text = normalise(text)
    if len(text) <= limit:
        return text
    parts, end = [text[:400]], 400
    for m in _WEIGHT.finditer(text, 400):
        if m.start() < end:
            continue
        a, end = max(end, m.start() - 90), min(len(text), m.end() + 60)
        parts.append(text[a:end])
        if sum(map(len, parts)) > limit:
            break
    return " … ".join(parts)[:limit]
