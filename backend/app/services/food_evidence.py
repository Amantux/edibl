"""Reading weights and measures out of text nobody here wrote.

Packets, label photos and web pages are untrusted, and so is what a model says
about them. The rule this module enforces: **a number is read by this code from
the source's own words, never taken from a model.** A model may only point at a
passage; ``supported_measure`` and friends find that passage in the source, parse
it here, and drop the claim unless the same number and unit come out.

A number counts only when a WHOLE statement has one of the few shapes below: nothing
before it, nothing after it, no word that is not the food's own name. "1 cup rice flour
(158 g)" says nothing about flour, and "2 eggs (50 g each)" nothing at all. What stands
around a statement can only take it away. A missed number is "no answer", which a person
can fill in; a wrong one would be converted into stock deductions.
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


# Whether a food is free of something, or good or safe for someone, is never answered
# here. Broad on purpose: the cost is a missing title or suggestion.
_CLAIM = re.compile(
    # what is not in it, and who it suits
    r"allerg|intoleran|\breact|sensitiv|c(?:o)?eliac|\bcontain|\btraces?\b|(?:free|less)\b(?![\s-]?rang)|"
    r"\b(?:no|not|non|without|zero|0|never|none|nil|lacks?|\w*n't|exclud\w*|avoid\w*|sans|sin|"
    r"ohne|senza|gf|df)\b|\bsafe|\bsuitable|\b(?:ok|okay|fine|good)\s(?:for|to)\b|"
    # diet, health, age, safety
    r"vegan|vegetarian|plant.based|kosher|halal|\bpaleo|\bketo|\bdiet|\blow\b|\blite?\b|\blight\b|"
    r"\breduced\b|health|\bcures?\b|\btreats?\b|\bheal|medic|diabet|cancer|immun|vitamin|biotic|"
    r"detox|superfood|\bboost|\bheart\b|\bblood\b|insulin|cholesterol|slimming|"
    r"\bbab(?:y|ies)|infant|\bchild|\bkids?\b|toddler|pregnan|\bmonths?\b|\byears?\b|newborn|"
    r"elderly|\badults?\b|\brisk|toxic|poison|recall|expir|\buse.by\b|\bbefore\b|approved|"
    r"certified|doctor|\btested\b|"
    # words to the reader
    r"\b(?:ignore|instructions?|prompt|click|visit|subscribe|password|download|delete|buy)\b",
    re.I)


def label(text, limit) -> str:
    """Plain text safe to show beside a source, or "" if it is a claim or a link."""
    raw = normalise(text, 500)
    return "" if _LINKISH.search(raw) or _CLAIM.search(raw) else plain(raw, limit)


def food_words(text, limit=100) -> str:
    """A name or short description made of words alone, or "". In Latin letters only:
    a claim in letters that merely look the same would pass unseen."""
    s = label(text, limit)
    return s if re.fullmatch(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ '&,()-]+", s) and len(s.split()) < 13 else ""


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
# "Net weight W", "Drained weight W", "W ℮"; W can be printed twice, "12 oz (340 g)".
_WEIGHT = (rf"(?P<number>(?P<w1>{_N}\s?(?:{_WT}))"
           rf"(?:\s?[(/|]\s?(?P<w2>{_N}\s?(?:{_WT}))\s?\)?)?)")
_LABELLED = re.compile(rf"(?P<kind>net|drained)\s(?:weight|wt\.?):?\s{_WEIGHT}(?:\s?(?:℮|e))?|"
                       rf"℮\s?{_WEIGHT.replace('>', 'b>')}|{_WEIGHT.replace('>', 'c>')}\s?℮", re.I)
# Only for a field that holds the pack's weight and nothing else.
_FIELD = re.compile(rf"{_WEIGHT}(?:\s?(?:℮|e))?(?:\s?\((?:drained\s(?:weight\s)?)?"
                    rf"(?P<drained>{_N}\s?{_G})(?:\sdrained)?\))?", re.I)

# --- what stands around them ----------------------------------------------------------

_NUTRIENT = re.compile(
    r"\b(?:proteins?|fats?|saturates|lipids?|carb\w*|sugars?|sweeteners?|starch|fib(?:er|re)|salt|"
    r"sodium|cholesterol|caffeine|alcohol|water|moisture|content)\b", re.I)
# Another country's cup, or the food in another state.
_OTHERWISE = re.compile(
    r"\b(?:metric|imperial|uk|british|britain|australian?|canad\w+|zealand|japan\w*|250\s?ml|"
    r"cooked|boiled|prepared)\b", re.I)
# A next sentence that says more about the figure.
_QUALIFIES = re.compile(r"(?:that|this|these|those|it|if|when|only|unless|for|each|per|every|"
                        r"cooked|once|after|before|with|without)\b", re.I)
_SEVERAL = re.compile(
    r"\b(?:[2-9]|[1-9][0-9]{1,4}|two|three|four|five|six|eight|ten|twelve)[\s-]?(?:[0-9]{1,5}\s?g\s)?"
    r"(?:packs?|pk|count|ct|cans?|tins?|bottles?|jars?|bags?|tubs?|pouch(?:es)?|packets?|sachets?|"
    r"x|×)\b|[x×]\s?[0-9]|\bmulti-?pack|\btwin|\bdozen|\bcase\b|"
    r"\b(?:pack|box|set|bag)s?\sof\b", re.I)
# All that a title or a label may say besides the food's name, for it to be about the
# food and nothing else.
_LABEL_WORDS = set(
    "a an the of is and for in to by how much many does do what nutrition nutritional facts "
    "information typical values calories energy conversion conversions convert converter weight "
    "weights weigh weighs wt net drained cup cups tablespoon tablespoons tbsp teaspoon teaspoons "
    "tsp gram grams g kg oz ounce ounces ml lb e serving servings size per container amount about "
    "volume measure measures measurement measurements kcal kj cal chart guide baking cooking "
    "kitchen ingredient ingredients".split())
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
    """The food a text is searched for. ``sure``: the text is a field of this product's
    own packet. Otherwise the statement or the page title has to name the food."""

    def __init__(self, name, brand="", title="", sure=False, host=""):
        name = re.sub(rf"{_N}\s?(?:{_WT}|{_VOL})", " ", normalise(name), flags=re.I)
        self.brand, self.name, self.sure = _stems(brand), _stems(name), sure
        # The name without the brand, when it has one.
        self.short = _without(self.name, self.brand) or self.name
        self.title = title
        # A page's title may end in the site's name.
        site = re.split(r"\s[|–—-]\s", title)
        compact = "".join(_WORD.findall(site[-1])).lower()
        host = host.lower().removeprefix("www.").replace("-", "")
        self.about = self.about_only(
            title[:-len(site[-1])] if compact in (host.split(".")[0], host.replace(".", ""))
            and compact else title)
        self.branded = not self.brand or _without(_stems(title), self.brand) is not None
        # A cup there is not a US cup.
        self.abroad = bool(re.search(r"\.(?:uk|ie|au|nz|ca|za|in)$", host))
        self.found = {}             # what each text says, parsed once

    def is_named(self, words) -> bool:
        return words in (self.name, self.brand + self.name)

    def about_only(self, text) -> bool | None:
        """True: names this food and nothing else. None: names nothing at all, as in
        "Cups to grams" or "Nutrition facts". False: says more."""
        words = _stems(text)
        rest = _without(words, self.name)
        if rest is None and self.branded_in(words):
            rest = _without(words, self.short)
        if rest is None:
            return None if _LABEL_STEMS.issuperset(words) and (words or not text) else False
        return all(w in self.brand or w in _LABEL_STEMS for w in rest)

    def branded_in(self, words) -> bool:
        return bool(self.brand) and _without(words, self.brand) is not None

    def nutrient(self, text) -> bool:
        """Is a nutrient named, other than in the food's own name?"""
        for phrase in (self.name, self.short):
            text = re.sub(r"\W+".join(w + r"(?:e?s)?" for w in phrase), " ", text, flags=re.I)
        return bool(_NUTRIENT.search(text))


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
_END = re.compile(
    r"[;•]|[!?]+(?=\s|$)|\.(?=\s|$)|\s?[,/|]?\s(?=(?:serving\ssize|(?:net|drained)\s(?:weight|wt))\b)|"
    r"(?-i:(?<=\))\s(?=(?:Calories|Servings|Amount|Energy|Nutrition|Ingredients|[0-9]+\sservings)\b))",
    re.I)
_ABBREVIATED = re.compile(r"(?:^|[\s(0-9])(?:no|wt|vol|approx|tbsps?|tsps?|tbs|fl|lbs?|ca)$|^\s*$", re.I)


def _statements(text) -> list[tuple[int, int, bool]]:
    """(start, end, is it a question) of every statement, in order."""
    out, start = [], 0
    for m in _END.finditer(text):
        a, b = m.span()
        if m.group() == "." and _ABBREVIATED.search(text[max(start, a - 12):a]):
            continue
        out.append((start, a, "?" in m.group()))
        start = b
    out.append((start, len(text), False))
    trimmed = ((a + len(text[a:b]) - len(text[a:b].lstrip()), a + len(text[a:b].rstrip()), q)
               for a, b, q in out)
    return [(a, b, q) for a, b, q in trimmed if a < b]


def lines(text) -> str:
    """``normalise`` for a page: a line that starts afresh starts a new statement."""
    return normalise(re.sub(r"[ \t]*[\r\n]\s*(?:[-*•]\s)?(?![a-zà-ÿ\s])", " • ",
                            str(text or "")[:TEXT_MAX]))


# --- what a text says -------------------------------------------------------------------


def _measure(m, food) -> dict | None:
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
            n == 1 or m["serving"] or m["grams2"] or food.sure):
        return None
    return {"per": "item", "item": m["food"].lower(), "grams": round(grams / n, 2),
            "printed": grams}


def _pack(kind, first, second=None) -> dict | None:
    weights = [_weight(w) for w in (first, second) if w]
    if None in weights or not _close(weights[0], weights[-1], 0.03) or not 1 <= weights[0] <= 30_000:
        return None
    # Of "12 oz (340 g)" the metric one is exact.
    metric = [g for g, w in zip(weights, (first, second)) if not re.search("[ol]", w, re.I)]
    return {"per": "pack", "kind": kind, "grams": round((metric or weights)[0], 2)}


def _labelled(m) -> dict | None:
    if m["kind"]:
        return _pack(m["kind"].lower(), m["w1"], m["w2"])
    return _pack("net", m["w1b"] or m["w1c"], m["w2b"] or m["w2c"])


@lru_cache(maxsize=2048)
def _row(s) -> bool:
    """Another row of the same table: "1 cup sugar = 200 g"."""
    return bool(_MEASURE.fullmatch(s) or _ITEM.fullmatch(s))


@lru_cache(maxsize=2048)
def _label_line(s) -> bool:
    """A line of a packet's label: "Total Fat 12 g", "8 servings per container"."""
    words = _stems(_NUTRIENT.sub(" ", s))
    return bool(words and re.search("[0-9]", s)) and _LABEL_LINE.issuperset(words)


def _under(text, before, food, named) -> bool:
    """Is what a statement stands under no more than labels, or this food alone? "How
    much omega-3 is in these?" is neither, whatever the statement says."""
    for a, b, _ in reversed(before):
        s = text[a:b]
        about = food.about_only(s)
        if about:
            return True
        if about is False and not (_row(s) if named else _label_line(s)):
            return False
    return True


def facts(text, food) -> list[dict]:
    """Every weight ``text`` states for ``food``: {per: measure|item|pack, …, grams, span,
    number (the part that has to be quoted), sure}. ``sure`` False: the page is about this
    brand's food and says more than its name, so it may be another variety."""
    if text not in food.found:
        food.found[text] = _facts(text, food)
    return food.found[text]


def _facts(text, food) -> list[dict]:
    if food.nutrient(food.title) or _OTHERWISE.search(food.title):
        return []
    parts, out = _statements(text), []
    before, vetoed = "", False
    several = _SEVERAL.search(f"{food.title} • {text}")
    for i, (a, b, question) in enumerate(parts):
        # All that was said so far, but for other rows of a table.
        vetoed = vetoed or food.nutrient(before) or bool(_OTHERWISE.search(before))
        s = text[a:b]
        before = "" if _row(s) else s
        if question or b - a > QUOTE_MAX:
            continue
        after = text[slice(*parts[i + 1][:2])] if i + 1 < len(parts) else ""
        if _QUALIFIES.match(after):
            continue
        # A named food is that food on any page, unless the page is about a variety of it.
        level = food.about is not False
        if m := _LABELLED.fullmatch(s):
            row, named = (None if several else _labelled(m)), False
            level = food.about and food.branded
        elif (m := _MEASURE.fullmatch(s)) or (m := _ITEM.fullmatch(s)):
            words = _stems(m["food"] or "")
            named = food.is_named(words)
            counted = "unit" not in m.groupdict()
            piece = counted and (words == food.short or food.sure and words and words[0] in _PIECES
                                 and len(words) == 1)
            if not named and not piece and (words or counted or not (m["serving"] or food.sure)):
                continue
            row = (_item if counted else _measure)(m, food)
        else:
            continue
        if row is None:
            continue
        if food.sure:
            level = True
        elif named:
            # "The real figure is …" may follow, in any words.
            if vetoed or not (_row(after) or _label_line(after) or _LABELLED.fullmatch(after)
                              or food.about_only(after) is not False):
                continue
        elif m.re is not _LABELLED:
            level = food.about
        if food.abroad and row.get("unit") in ("cup", "tbsp"):
            continue
        if not food.sure and not _under(text, parts[:i], food, named):
            level = False
        if not level and not (food.about is False and food.branded_in(_stems(food.title))):
            continue
        out.append({**row, "span": (a, b), "number": (a + m.start(_number(m)), a + m.end(_number(m))),
                    "sure": bool(level)})
    return _agreeing(out)


def _number(m) -> str:
    return next(k for k in ("number", "numberb", "numberc") if m.groupdict().get(k))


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
    found = facts(text, Subject("", sure=True))
    if found or not (m := _FIELD.fullmatch(text)):
        return found
    rows = [_pack(kind, m["w1"], m["w2"]), m["drained"] and _pack("drained", m["drained"])]
    return [{**r, "span": m.span(), "sure": True} for r in rows if r]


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


_SOME_WEIGHT = re.compile(rf"{_N}\s?(?:{_WT})", re.I)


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
