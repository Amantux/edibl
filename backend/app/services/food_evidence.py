"""Reading weights and measures out of text nobody here wrote.

Packets, label photos and web pages are untrusted, and so is what a model says
about them. The rule this module enforces: **a number is read by this code from
the source's own words, never taken from a model.** A model may only point at a
passage; ``supported_measure`` and friends find that passage in the source, parse
it here, and drop the claim unless the same number and unit come out.

What comes out is a SUGGESTION: a person sees the sentence and its link, and accepts it or
not. The shapes below decide what is worth offering: a whole statement, with no word in it
that is not the food's own name. "1 cup rice flour (158 g)" says nothing about flour, and
"2 eggs (50 g each)" nothing at all. A few words anywhere on the page withdraw a number.
Pure functions: no network, no database.
"""
from __future__ import annotations

import html
import re
import unicodedata
from functools import lru_cache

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
    # Something unseen inside a number: it may be two.
    s = re.sub(r"(?<=[0-9])[\u00ad\u200b-\u200f\u2060-\u2064\ufeff]+(?=[0-9])", " ", s)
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


# Whether a food is free of something is never answered here, not even by a page's title.
_CLAIM = re.compile(
    r"allerg|intoleran|\breact|sensitiv|c(?:o)?eliac|\bcontain|\btraces?\b|(?:free|less)\b(?![\s-]?rang)|"
    r"\b(?:no|not|non|without|zero|0|never|none|nil|lacks?|\w*n't|exclud\w*|avoid\w*|sans|sin|"
    r"ohne|senza|gf|df)\b|\bsafe|\bsuitable|\b(?:ok|okay|fine)\s(?:for|to)\b", re.I)


def label(text, limit) -> str:
    """Plain text safe to show beside a source, or "" if it is a claim or a link."""
    raw = normalise(text, 500)
    return "" if _LINKISH.search(raw) or _CLAIM.search(raw) else plain(raw, limit)


# --- the shapes --------------------------------------------------------------------

_N = r"(?:[0-9]{1,3}\s[0-9]/[0-9]{1,2}|[0-9]{1,2}/[0-9]{1,2}|[0-9]{1,5}(?:[.,][0-9]{1,3})?)"
_G = r"(?:grams?|grammes?|gr?)\b\.?"
_WT = rf"(?:kilograms?|kilogrammes?|kg|ounces?|oz|pounds?|lbs?)\b\.?|{_G}"
_VOL = (r"(?:tablespoons?|tbsps?|tbs|teaspoons?|tsps?|cups?|fluid\sounces?|fl\.?\s?oz|"
        r"millilit(?:er|re)s?|ml|lit(?:er|re)s?|l)\b")
_NAME = r"[^\W\d_](?:[^\W\d_]|[ '&-]){0,80}?"
_ABOUT = r"(?:(?:about|approximately|approx\.?|around|roughly)\s)?"
_GRAMS = rf"{_ABOUT}(?:{_N}\s?oz\.?\s?[/,|]?\s?)?(?P<grams>{_N})\s?{_G}"
# "(W g)", "= W g" or the verb.
_IS = rf"\s?(?:\(\s?{_GRAMS}\s?\)|(?:[=≈]|equals|weighs|is)\s?{_GRAMS.replace('grams>', 'grams2>')})"
_SERVING = r"(?P<serving>serving\ssize:?\s)?"

# "1 cup [of] FOOD (W g)", "Serving size 1 cup (W g)"
_MEASURE = re.compile(
    rf"{_SERVING}(?P<number>(?P<n>an?|one|{_N})\s?(?:US\s)?(?P<unit>{_VOL})\.?"
    rf"(?:\s?\(\s?(?P<ml>{_N})\s?ml\s?\))?(?:\s(?:of\s)?(?P<food>{_NAME}))?{_IS})", re.I)
# "Serving size 3 FOOD (W g)", "1 FOOD (W g)", "3 FOOD = W g"
_ITEM = re.compile(rf"{_SERVING}(?P<number>(?P<n>one|[0-9]{{1,3}})\s(?P<food>{_NAME}){_IS})", re.I)
# "Net weight W", "Drained weight W"; W can be printed twice, "12 oz (340 g)", or
# even "17 oz (1 lb 1 oz) 482 g".
_WEIGHT = (rf"(?P<number>(?P<w1>{_N}\s?(?:{_WT}))"
           rf"(?:\s?\(\s?{_N}\s?lbs?\.?(?:\s{_N}\s?oz\.?)?\s?\)(?=\s?{_N}\s?k?g))?"
           rf"(?:\s?[(/|]?\s?(?P<w2>{_N}\s?(?:{_WT}))\s?\)?)?)")
_LABELLED = re.compile(rf"(?P<kind>net|drained)\s(?:weight|wt\.?):?\s{_WEIGHT}(?:\s?(?:℮|e))?", re.I)
# "W ℮": the mark for a net weight.
_MARKED = re.compile(rf"{_WEIGHT}\s?℮", re.I)
# Only for a field that holds the pack's weight and nothing else.
_FIELD = re.compile(rf"{_WEIGHT}(?:\s?(?:℮|e))?(?:\s?\((?:drained\s(?:weight\s)?)?"
                    rf"(?P<drained>{_N}\s?{_G})(?:\sdrained)?\))?", re.I)

_SOME_WEIGHT = re.compile(rf"{_N}\s?(?:{_WT})", re.I)
_GOES_ON = re.compile(r"(?:to|or|[-+±−–—])\s?[0-9]", re.I)

# --- what withdraws them ---------------------------------------------------------------

_NUTRIENT = re.compile(
    r"\b(?:proteins?|fats?|saturates|lipids?|carb\w*|sugars?|sweeteners?|starch|fib(?:er|re)|salt|"
    r"sodium|cholesterol|caffeine|alcohol|water|moisture|content|omega|macros?|nutrients?|"
    r"fructose|glucose|glycemic)\b", re.I)
_PER_100 = re.compile(r"\bcalori|\bk?cal\b|\bnutrition|\bper\s100\s?(?:g|ml)", re.I)
# A cup or spoon that is not the US one.
_OTHER_CUP = re.compile(
    r"\b(?:metric|imperial|uk|british|britain|aussie|australian?|au|nz|zealand|canad\w+|japan\w*|"
    r"teacup|rice\scooker)\b", re.I)
# "1 cup = 250 ml", "2 tbsp (40 ml)", "a 250 ml cup".
_SPOONS = r"(?P<unit>cup|tablespoon|tbsp|tbs|teaspoon|tsp)s?\b\.?"
_MILLILITRES = rf"(?P<size>{_N})\s?-?(?P<metric>millilit(?:er|re)s?|ml|cl|dl|lit(?:er|re)s?|l)\b"
_CUP_SIZES = (re.compile(rf"(?:(?P<n>{_N})\s?)?\b{_SPOONS}[^0-9.;•]{{0,40}}{_MILLILITRES}", re.I),
              re.compile(rf"{_MILLILITRES}[ -]+(?:[a-z]{{1,12}}[ -]+){{0,2}}{_SPOONS}", re.I))
# The food in another state, or a figure the page itself doubts.
_CHANGED = re.compile(
    r"\b(?:cooked|cooking|boil\w*|steamed|grilled|toast\w*|prepared|melted|whipped|wilted|sifted|"
    r"packed|powdered|kosher|made\swith|dry\sweight|if|as\sserved|dried|dry|frozen|thawed|"
    r"sweetened|crushed|chopped|sliced|diced|grated|shredded|mashed|pureed?|grind|ground|heap\w*|"
    r"piled|scoop\w*|homemade|copycat|instead|other|also\slike|related|default|ounces|lower|less|more|"
    r"wrong\w*|incorrect\w*|myths?|mistakes?|false|not|isn't|old|confirm|right\?|supermarket)\b", re.I)
_SEVERAL = re.compile(
    r"\b(?:[2-9]|[1-9][0-9]{1,4}|two|three|four|five|six|eight|ten|twelve)[\s-]?(?:[0-9]{1,5}\s?g\s)?"
    r"(?:packs?|pk|count|ct|cans?|tins?|bottles?|jars?|bags?|tubs?|pouch(?:es)?|packets?|sachets?|"
    r"units?|x|×)\b|[x×]\s?[0-9]|\bmulti-?pack|\btwin|\bdozen|\bcase\b|\bbundle|\bpair\b|\bdrums?\b|"
    r"\b(?:pack|box|set|bag|carton|tray|case)s?\sof\b|\bbulk\b|\balso\s(?:in|like|available)\b|\brelated\b|"
    r"\bquantity\b|\beach\b|\b(?:two|[2-9])\sfor\b", re.I)
# A title about more than one food.
_JOINED = re.compile(r"\b(?:vs?|versus|and|or|with|compar\w*)\b|&", re.I)
# All that a title or a label may say besides the food's name, for it to be about the
# food and nothing else.
_LABEL_WORDS = set(
    "a an the of is and for in to by how much many does do what nutrition nutritional facts "
    "information typical values calories energy conversion conversions convert converter weight "
    "weights weigh weighs wt net drained cup cups tablespoon tablespoons tbsp teaspoon teaspoons "
    "tsp gram grams g kg oz ounce ounces ml lb e serving servings size per container amount about "
    "volume measure measures measurement measurements kcal kj cal chart guide baking cooking "
    "kitchen ingredient ingredients us value approximate note mg mcg".split())
# What a packet's serving can be counted in.
_PIECES = set("slice piece bar square biscuit cookie cracker crisp chip".split())
_WORD = re.compile(r"[^\W\d_]+")


def _stem(word) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and re.search(r"(?:o|s|x|ch|sh)es$", w):
        return w[:-2]
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _stems(text) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text)]


def _without(words, phrase) -> list[str] | None:
    """``words`` with every run equal to ``phrase`` taken out, or None if it has none."""
    out, i, n = [], 0, len(phrase)
    while i < len(words):
        if n and words[i:i + n] == phrase:
            i += n
        else:
            out.append(words[i])
            i += 1
    return out if len(out) < len(words) else None


class Subject:
    """The food a text is searched for. ``own``: the text is a field of this product's
    own packet. Otherwise the statement or the page title has to name the food."""

    def __init__(self, name, brand="", title="", own=False, host=""):
        name = re.sub(rf"{_N}\s?(?:{_WT}|{_VOL})", " ", normalise(name), flags=re.I)
        self.brand, self.name, self.own, self.title = _stems(brand), _stems(name), own, title
        # The name without the brand, when it has one.
        self.short = _without(self.name, self.brand) or self.name
        self.abroad = bool(re.search(r"\.(?:uk|ie|au|nz|ca|za|in)$", host.lower()))
        # A page's title may end in the site's name.
        *about, site = re.split(r"(?=\s[|–—-]\s)", title)
        site = "".join(_WORD.findall(site)).lower()
        host = host.lower().removeprefix("www.").replace("-", "")
        words = _stems("".join(about) if site and site in (host.split(".")[0], host.replace(".", ""))
                       else title)
        rest = self.other_words(words)
        self.branded = not self.brand or _without(words, self.brand) is not None
        # What the page is about: this "food", perhaps another "variety" of it, something
        # "else" that does not name it, or a mix that is no use (None).
        self.page = ("else" if rest is None else "food" if not rest
                     else "variety" if self.brand and self.branded and not _JOINED.search(title)
                     else None)
        self.found = {}             # what each text says, parsed once

    def is_named(self, words) -> bool:
        return words in (self.name, self.brand + self.name)

    def other_words(self, words) -> list[str] | None:
        """What is said besides the food's name and label words. None: it is not named."""
        rest = _without(words, self.name)
        if rest is None and self.brand and _without(words, self.brand) is not None:
            rest = _without(words, self.short)
        return rest and [w for w in rest if w not in self.brand and w not in _LABEL_STEMS]

    def without_name(self, text) -> str:
        for phrase in (self.name, self.short):
            text = re.sub(r"\W+".join(w + r"(?:e?s)?" for w in phrase), " ", text, flags=re.I)
        return text


_LABEL_STEMS = {_stem(w) for w in _LABEL_WORDS}
_LABEL_LINE = {*_LABEL_STEMS, "total", "saturated", "saturate", "dietary", "added", "which"}


def number(text) -> float | None:
    """"1 1/2", "1/4", "1.5", "1,5", "1,000" as a number, else None."""
    s = str(text or "").strip().lower()
    if s in ("a", "an", "one"):
        return 1.0
    try:
        if "/" in s:
            *whole, frac = s.split()
            top, bottom = frac.split("/")
            if int(top) >= int(bottom):         # "11/2 cups" is one and a half
                return None
            return float(whole[0] if whole else 0) + float(top) / float(bottom)
        if re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", s):
            return float(s.replace(",", ""))
        return float(s.replace(",", "."))
    except (ValueError, ZeroDivisionError):
        return None


def _weight(text) -> float | None:
    """"340 g" or "12 oz" in grams."""
    amount, unit = re.fullmatch(r"(.*?)\s?([a-z]+)\.?", text.strip(), re.I).groups()
    # "1.500 g" is 1500 in half of Europe; "5/6 g" is five or six.
    if unit[0] in "gG" and re.fullmatch(r"[1-9][0-9]{0,2}\.[0-9]{3}|.*/.*", amount):
        return None
    n = number(amount)
    return None if n is None else convert(n, canonical_unit(unit.lower()), "g")


def _volume_unit(text) -> str:
    u = re.sub(r"\s+", " ", text.lower()).rstrip(".")
    return "fl oz" if u.startswith("fl") else canonical_unit(u)


def millilitres(amount, unit) -> float | None:
    return convert(amount, "floz" if unit == "fl oz" else unit, "ml")


def _close(a, b, by=0.01) -> bool:
    return abs(a - b) <= by * max(abs(a), abs(b))


# Where a statement can end, and where a printed label starts a new line.
# (Only a place to look: ``_leads_in`` sees to it that the sentence did begin there.)
_END = re.compile(
    r"[;•]|[!?]+(?=\s|$)|\.(?=\s|$)|\s?[,/|]?\s(?=(?:serving\ssize|(?:net|drained)\s(?:weight|wt))\b)", re.I)
_ABBREVIATED = re.compile(r"(?:^|[\s(0-9])(?:no|wt|vol|approx|tbsps?|tsps?|tbs|fl|lbs?|ca)$|^\s*$", re.I)


def _statements(text) -> list[tuple[int, int, bool, int]]:
    """(start, end, is it asked or exclaimed, what stands before it) of every statement, in
    order. Before it: 2 the end of a sentence, 1 the end of a line, 0 more of its sentence."""
    out, start, before = [], 0, 2
    for m in _END.finditer(text):
        a, b = m.span()
        if m.group() == "." and _ABBREVIATED.search(text[max(start, a - 12):a]):
            continue
        out.append((start, a, m.group()[0] in "?!", before))
        ended = 2 if m.group()[0] in ".;!?" else int(m.group() == "•")
        # Nothing between two ends: the stronger one counts.
        before, start = ended if text[start:a].strip() else max(before, ended), b
    out.append((start, len(text), False, before))
    trimmed = ((a + len(text[a:b]) - len(text[a:b].lstrip()), a + len(text[a:b].rstrip()), *more)
               for a, b, *more in out)
    return [s for s in trimmed if s[0] < s[1]]


def lines(text) -> str:
    """``normalise`` for a page: a line that starts afresh starts a new statement. A page
    that is too long ends in " ...": what stands there may be half a statement."""
    raw = str(text or "")
    s = re.sub(r"[ \t]*[\r\n]\s*(?:[-*•]\s)?(?![a-zà-ÿ\s])", " • ", raw[:TEXT_MAX])
    return normalise(s) + (" ..." if max(len(raw), len(s)) > TEXT_MAX else "")


# --- what a text says -------------------------------------------------------------------


def _measure(m) -> dict | None:
    amount, unit = number(m["n"]), _volume_unit(m["unit"])
    grams, ml = _weight((m["grams"] or m["grams2"]) + " g"), amount and millilitres(amount, unit)
    row = {"per": "measure", "amount": amount, "unit": unit, "printed": (amount, unit)}
    if m["ml"]:
        stated = number(m["ml"])
        # Not every cup holds the same: this one's size is stated, so that is used.
        if not stated or not ml or not _close(stated, ml, 0.02):
            ml = stated
            row.update(amount=stated, unit="ml")
    if not grams or grams < 0.05 or not ml or not DENSITY_MIN <= grams / ml <= DENSITY_MAX:
        return None
    return {**row, "grams": round(grams, 2)}


def _item(m, food) -> dict | None:
    n, grams = number(m["n"]), _weight((m["grams"] or m["grams2"]) + " g")
    # "8 sausages (57 g)" can be the weight of one; a serving's weight is the total.
    if not n or not grams or not 0.05 <= grams / n <= 5000 or not (
            n == 1 or m["serving"] or m["grams2"] or food.own):
        return None
    return {"per": "item", "item": m["food"].lower(), "grams": round(grams / n, 2),
            "count": n, "printed": grams}


def _pack(kind, first, second=None) -> dict | None:
    weights = [_weight(w) for w in (first, second) if w]
    if None in weights or not _close(weights[0], weights[-1], 0.03) or not 1 <= weights[0] <= 30_000:
        return None
    # Of "12 oz (340 g)" the metric one is exact.
    metric = [g for g, w in zip(weights, (first, second)) if not re.search("[ol]", w, re.I)]
    return {"per": "pack", "kind": kind, "grams": round((metric or weights)[0], 2)}


@lru_cache(maxsize=2048)
def _row(s) -> bool:
    """Another row of the same table: "1 cup sugar = 200 g"."""
    return bool(_MEASURE.fullmatch(s) or _ITEM.fullmatch(s))


@lru_cache(maxsize=2048)
def _label_line(s) -> bool:
    """A line of a packet's label: "Total Fat 12 g", "8 servings per container"."""
    words = _stems(_NUTRIENT.sub(" ", s))
    return bool(words and re.search("[0-9]", s)) and _LABEL_LINE.issuperset(words)


def _aside(s, food, longest=4) -> bool:
    """Is this a short remark or heading of its own, like "Almond." or "False."?"""
    words = _stems(s)
    if not words:
        return bool(re.fullmatch(r"[0-9\s/.,]+", s))        # half of a number
    return len(words) <= longest and bool(set(words) - {*food.name, *food.brand, *_LABEL_STEMS})


def _other_cup(text) -> bool:
    """Does the page say a cup or spoon holds anything but the US size?"""
    for m in (m for pattern in _CUP_SIZES for m in pattern.finditer(text)):
        n = number(m.groupdict().get("n")) or 1
        us = millilitres(n, canonical_unit(m["unit"].lower()))
        size = {"m": 1, "c": 10, "d": 100, "l": 1000}[m["metric"][0].lower()] * (number(m["size"]) or 0)
        if not _close(size, us, 0.02):
            return True
    return bool(_OTHER_CUP.search(text))


def _leads_in(s, food) -> bool:
    """Is this the start of a sentence, and not a line of the label or the food's name?"""
    return not {*food.name, *food.brand, *_LABEL_LINE}.issuperset(_stems(_NUTRIENT.sub(" ", s)))


def facts(text, food) -> list[dict]:
    """Every weight ``text`` offers for ``food``: {per: measure|item|pack, …, grams, span,
    number (the part that has to be quoted), variety (the page may be about another one)}."""
    if text not in food.found:
        food.found[text] = _facts(text, food) if food.page else []
    return food.found[text]


def _facts(text, food) -> list[dict]:
    parts = [(a, b, q, before, text[a:b]) for a, b, q, before in _statements(text)]
    plain_rows = [_row(s) or _label_line(s) or bool(_LABELLED.fullmatch(s) or _MARKED.fullmatch(s))
                  for *_, s in parts]
    page = food.without_name(" • ".join(
        [food.title, *(s for (*_, s), row in zip(parts, plain_rows) if not row)]))
    # A cup's size can stand in a row of its own: "1 cup = 250 ml".
    other_cup = food.abroad or _other_cup(food.without_name(f"{food.title} • {text}"))
    several = _SEVERAL.search(page)
    # "1 egg = 6 g" on a page about nutrition is its protein. A label is one, too.
    nutrition = _PER_100.search(f"{food.title} • {text}")
    changed = _CHANGED.search(page) or _NUTRIENT.search(page)
    out, heading = [], ""
    unsaid = False              # does its sentence, or a line that runs on, say more before it?
    for i, (a, b, question, before, s) in enumerate(parts):
        if before == 0:
            unsaid = unsaid or _leads_in(parts[i - 1][-1], food)
        else:
            unsaid = before == 1 and i > 0 and not plain_rows[i - 1] and _leads_in(
                parts[i - 1][-1], food)
        above = heading
        if not plain_rows[i] and set(_stems(s) or "x") - _LABEL_STEMS:
            heading = s
        if question or b - a > QUOTE_MAX:
            continue
        after = "" if i + 1 == len(parts) else parts[i + 1][-1]
        if unsaid or _GOES_ON.match(after):
            continue
        if after and plain_rows[i + 1] and not _SOME_WEIGHT.fullmatch(after):
            after = ""              # another line of the label or the table
        named = False
        if m := _LABELLED.fullmatch(s) or _MARKED.fullmatch(s):
            row = None if several or not food.branded else _pack(
                m.groupdict().get("kind", "net").lower(), m["w1"], m["w2"])
        elif changed:
            continue
        elif m := _MEASURE.fullmatch(s):
            named = food.is_named(_stems(m["food"] or ""))
            row = _measure(m) if named or not m["food"] and (m["serving"] or food.own) else None
            if row and other_cup and not m["ml"]:
                continue
        elif m := _ITEM.fullmatch(s):
            words = _stems(m["food"])
            named = food.is_named(words)
            row = _item(m, food) if named or words == food.short or food.own and (
                len(words) == 1 and words[0] in _PIECES) else None
        else:
            continue
        # "For frozen, thawed greens:" is about what follows.
        if above.endswith(":") and not plain_rows[i - 1]:
            continue
        # A label does not say which food it is on: the title has to.
        if row is None or not (named or food.own or food.page != "else"):
            continue
        # A label often stands under a few words of description.
        if above and _aside(above, food, 3 if row["per"] == "pack" or m["serving"] else 4) or (
                after and row["per"] != "pack" and _aside(after, food)):
            continue
        # "1 cup honey = 240 g. It is 340 g."
        if _SOME_WEIGHT.search(after):
            continue
        if nutrition and row["per"] != "pack" and not m["serving"]:
            continue
        out.append({**row, "span": (a, b), "number": (a + m.start("number"), a + m.end("number")),
                    "variety": food.page == "variety"})
    return _agreeing(out)


def _agreeing(rows) -> list[dict]:
    """A page that gives two figures for one thing is about two things, or wrong once:
    neither figure is kept. (Two pages that differ are both shown.)"""
    seen = {}
    for r in rows:
        r["size"] = (r["grams"] / millilitres(r["amount"], r["unit"]) if r["per"] == "measure"
                     else r["grams"])
        seen.setdefault((r["per"], r.get("kind")), []).append(r["size"])
    return [r for r in rows if _close(min(seen[r["per"], r.get("kind")]),
                                      max(seen[r["per"], r.get("kind")]),
                                      0.03 if r["per"] == "pack" else DISAGREEMENT)]


def pack_field(text, kind="net") -> list[dict]:
    """The weights in a field that holds only the pack's weight: "400 g (240 g drained)"."""
    text = normalise(text)
    found = facts(text, Subject("", own=True))
    if found or not (m := _FIELD.fullmatch(text)):
        return found
    rows = [_pack(kind, m["w1"], m["w2"]), m["drained"] and _pack("drained", m["drained"])]
    return [{**r, "span": m.span(), "variety": False} for r in rows if r]


# --- does the source say so? --------------------------------------------------------


def _figure(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < value < 1e6 else None


def supported(claim, text, food) -> dict | None:
    """What ``text`` itself states at the passage a model's claim points at, or None.

    The whole source is parsed and only what lies inside the quote counts, so a quote
    cut to change its meaning ("2 tbsp" out of "1/2 tbsp") proves nothing. Whether it is
    an item or the pack, net or drained, is decided by the source's words.
    """
    q, low = normalise(claim.get("quote"), QUOTE_MAX + 1).lower(), text.lower()
    grams = _figure(claim.get("grams"))
    if grams is None or not 3 <= len(q) <= QUOTE_MAX or len(low) != len(text):
        return None
    spots = [m.span() for m in re.finditer(re.escape(q), low)][:20]
    for f in facts(text, food):
        if not any(a <= f["number"][0] and f["number"][1] <= b for a, b in spots):
            continue
        if f["per"] == "measure":
            amount, unit = _figure(claim.get("amount")), _volume_unit(str(claim.get("unit") or ""))
            if (amount is None or unit != f["printed"][1] or not _close(amount, f["printed"][0])
                    or not _close(f["grams"], grams)):
                continue
        # The model is asked for the printed number; the division is done here.
        elif not (_close(f["grams"], grams, 0.02)
                  or f["per"] == "item" and _close(f["printed"], grams)):
            continue
        return f
    return None


def quoted(text, found) -> str:
    """The statement a number was read from, exactly as it stands in the source."""
    return text[slice(*found["span"])]


def focus(text, limit=1500) -> str:
    """What the model gets of a long page: its start and the parts that state a weight.
    Never parsed for numbers itself: a cut can change what one says."""
    if len(text) <= limit:
        return text
    parts, end = [text[:400]], 400
    for m in _SOME_WEIGHT.finditer(text, 400):
        if m.start() < end:
            continue
        a, end = max(end, m.start() - 90), min(len(text), m.end() + 60)
        parts.append(text[a:end])
        if sum(map(len, parts)) > limit:
            break
    return " … ".join(parts)[:limit]
