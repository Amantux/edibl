"""Reading weights and measures out of text nobody here wrote.

Packets, label photos and web pages are untrusted, and so is what a model says
about them. The rule this module enforces: **a number is read by this code from
the source's own words, never taken from a model.** A model may only point at a
passage; ``supported_measure`` and friends find that passage in the source, parse
it here, and drop the claim unless the same number and unit come out.

Every pattern is deliberately narrow. A missed number is "no answer", which a
person can fill in; a wrong one would be converted into stock deductions.
Pure functions: no network, no database.
"""
from __future__ import annotations

import html
import re
import unicodedata

from .quantity import convert
from .units import canonical_unit

# Nothing edible is outside this: puffed rice is about 0.06 g/ml, salt about 1.2.
DENSITY_MIN, DENSITY_MAX = 0.05, 2.0
# Sources further apart than this are both shown and flagged, never averaged.
DISAGREEMENT = 0.15
TEXT_MAX = 20_000          # characters of one source looked at
QUOTE_MAX = 160

_FRACTIONS = {"½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4",
              "⅕": "1/5", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8"}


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
    s = "".join(f" {_FRACTIONS[c]} " if c in _FRACTIONS
                else " " if unicodedata.category(c) == "No" else c for c in s)
    s = unicodedata.normalize("NFKC", s).replace("\u2044", "/")
    s = "".join(" " if c.isspace() or unicodedata.category(c) == "Cc"
                else "" if unicodedata.category(c)[0] == "C" else c for c in s)
    return " ".join(s.split())


# --- plain text ------------------------------------------------------------------

_LINKISH = re.compile(r"https?:|www\.|://|@|\b[\w-]+\.(?:com|net|org|io|co|info|biz|ru|cn|"
                      r"uk|us|eu|app|dev|xyz|top|shop|site|online|link|ly)\b", re.I)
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
    r"allerg|intoleran|c(?:o)?eliac|\bcontains?\b|\bcontaining\b|\btraces?\b|"
    r"[\s-]free\b(?![\s-]?rang)|\bfree\s+(?:from|of)\b|free\s?from|"
    r"\b(?:gluten|dairy|lactose|nut|peanut|egg|wheat|soya?|milk|sesame|fish)"
    r"(?:free|less|frei)\b|\bnon[\s-]?dairy\b|"
    r"\b(?:safe|suitable|ok|okay|fine)\s+(?:for|to)\b|\b(?:sans|sin|ohne|senza)\b", re.I)
_ALLERGEN = re.compile(
    r"gluten|wheat|barley|\brye\b|dairy|milk|lactose|casein|\beggs?\b|\bnuts?\b|peanut|"
    r"almond|cashew|walnut|hazelnut|pecan|pistachio|\bsoya?\b|sesame|\bfish\b|shellfish|"
    r"crustacean|mollus[ck]|mustard|celery|lupin|sul[fp]h?ite", re.I)
_NEGATION = re.compile(r"\b(?:no|not|non|without|free(?![\s-]?rang)|zero|0|never|none|nil|lacks?|"
                       r"absent|removed|exclud\w*|avoid\w*|isn't|doesn't)\b", re.I)


def is_allergen_claim(text) -> bool:
    s = str(text or "")
    return bool(_ABSENCE.search(s) or (_ALLERGEN.search(s) and _NEGATION.search(s)))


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
# After a weight: a nutrient ("8 g protein"), a range, "per 100", a multipack.
_AFTER = (rf"(?!\s*(?:of\s)?(?:added\s|net\s|dietary\s)?{_NUTRIENT}\b)(?!\s*(?:-|–|to\b)\s*[0-9])"
          r"(?!\s*(?:per|/)\s*100)(?!\s*[x×]\s*[0-9])")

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
_CUT_NUMBER = re.compile(r"(?:[0-9]\s*(?:-|–|—|/|x|×|\*|to|or)\s*|[0-9][.,]?|[0-9]\s|"
                         r"\b(?:half|quarters?|thirds?)\s(?:of\s)?)$", re.I)
_NUTRIENT_BEFORE = re.compile(rf"\b{_NUTRIENT}\b[^.;]{{0,25}}$", re.I)

_PACKS = {"pack", "packet", "package", "can", "tin", "jar", "bottle", "box", "bag",
          "carton", "tub", "pouch", "container", "tube"}
_NOT_ITEMS = _PACKS | {"serving", "servings", "portion", "portions", "size", "per", "day",
                       "days", "of", "and", "or", "x", "minutes", "calories", "kcal", "about"}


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
        if re.fullmatch(r"[1-9][0-9]{0,2}\.000", s):
            return None                      # 1000 in half of Europe, 1 in the rest
        if re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", s):
            return float(s.replace(",", ""))
        return float(s.replace(",", "."))
    except (ValueError, ZeroDivisionError):
        return None


def _grams(amount, unit) -> float | None:
    n = number(amount)
    return None if n is None else convert(n, canonical_unit(unit), "g")


def _volume_unit(text) -> str:
    u = re.sub(r"\s+", " ", text.lower()).rstrip(".")
    return "fl oz" if u.startswith("fl") else canonical_unit(u)


def millilitres(amount, unit) -> float | None:
    return convert(amount, "floz" if unit == "fl oz" else unit, "ml")


_JOINING = {"with", "and", "or", "plus", "contains", "has", "in", "per", "for", "to", "provides"}


def _same_food(words, name) -> bool:
    """Whether "1 cup of <words>" is about the food called ``name``: its last word
    has to be in the name. "This" and "it" are."""
    said = re.findall(r"[a-z]+", words.lower()) or [""]
    if _JOINING & set(said):
        return False
    last = said[-1]
    stems = {w.rstrip("s") for w in re.findall(r"[a-z]+", name.lower())}
    return last in ("it", "this", "product") or last.rstrip("s") in stems


def _nutrient_near(before, name) -> bool:
    """A nutrient named just before a number owns it ("Fat per 1 tbsp: 14 g"),
    unless it is the food itself ("Sugar: 1 cup = 200 g")."""
    m = _NUTRIENT_BEFORE.search(before[-60:])
    return bool(m) and not _same_food(re.match(r"[a-z ]+", m.group(0), re.I).group(0), name)


def measures_in(text, name="") -> list[dict]:
    """Every "volume = weight" the text states: {amount, unit, grams, span}."""
    out = []
    for rx in (_VOL_THEN_WT, _WT_THEN_VOL):
        for m in rx.finditer(text):
            before = text[:m.start()]
            if _CUT_NUMBER.search(before[-20:]) or _nutrient_near(before, name):
                continue
            of = m.groupdict().get("of")
            if of and not _same_food(of, name):
                continue
            # With no bracket or "=", two figures side by side may be two columns.
            if not m.group("join").strip() and re.search(rf"\b{_NUTRIENT}\b", text, re.I) \
                    and not re.search(rf"\b{_NUTRIENT}\b", name, re.I):
                continue
            amount, unit = number(m.group("va")), _volume_unit(m.group("vu"))
            grams = _grams(m.group("wa"), m.group("wu"))
            if not amount or not grams:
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


def items_in(text, name="") -> list[dict]:
    """Every "3 cookies (34 g)": {item, grams each, the grams printed,
    span}. Never a serving."""
    out = []
    for m in _ITEM.finditer(text):
        before = text[:m.start()]
        words = m.group("noun").lower().split()
        n, grams = number(m.group("n")), _grams(m.group("wa"), m.group("wu"))
        if (_CUT_NUMBER.search(before[-20:]) or _nutrient_near(before, name)
                or set(words) & _NOT_ITEMS or re.fullmatch(f"{_VOL}|{_WT}", words[0], re.I)
                or not n or not grams or not 0.05 <= grams / n <= 5000):
            continue
        out.append({"item": " ".join(words), "grams": round(grams / n, 2), "printed": grams,
                    "span": m.span()})
    return out


_NOT_A_PACK = re.compile(r"\b(?:servings?|portions?|per|contains?|less than|up to|over|under|"
                         r"from|save|extra)\b[^0-9]{0,20}$", re.I)

_MEASURED = re.compile(rf"\b(?:per|servings?|portions?|{_VOL})(?![a-z])", re.I)


def packs_in(text, name="") -> list[dict]:
    """Weights that can be a whole pack's: {kind: net|drained, grams, labelled, span}."""
    out, last = [], 0
    for m in _WEIGHT.finditer(text):
        lead = text[max(last, m.start() - 40):m.start()]
        last = m.end()
        grams = _grams(m.group("wa"), m.group("wu"))
        if (not grams or not 1 <= grams <= 30_000
                or _CUT_NUMBER.search(text[max(0, m.start() - 20):m.start()])
                or _NOT_A_PACK.search(lead) or _nutrient_near(lead, name)):
            continue
        drained = bool(re.search(r"\bdrained\b", lead, re.I)
                       or re.match(r"\s?\(?drained\b", text[m.end():], re.I))
        net = bool(re.search(r"\bnet\b|℮", lead, re.I)
                   or re.match(r"\s?(?:℮|\(?net\b)", text[m.end():], re.I))
        # A bare weight beside a measure or a serving is that measure's, not the pack's.
        if not (drained or net) and (_MEASURED.search(lead)
                                     or _MEASURED.search(text[m.end():m.end() + 12])):
            continue
        out.append({"kind": "drained" if drained else "net", "grams": round(grams, 2),
                    "labelled": drained or net, "span": m.span()})
    return out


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
    return [f for f in found
            if any(a <= f["span"][0] and f["span"][1] <= b for a, b in spots)]


def supported_measure(claim, text, name="") -> dict | None:
    """The measure a claim points at, as read from ``text`` itself, or None.

    The whole source is parsed and only what lies inside the quote counts, so a
    quote cut to change its meaning ("2 tbsp" out of "1/2 tbsp") proves nothing.
    """
    grams, amount = _figure(claim.get("grams")), _figure(claim.get("amount"))
    unit = _volume_unit(str(claim.get("unit") or ""))
    if grams is None or amount is None:
        return None
    for f in _stated(measures_in(text, name), _spots(claim.get("quote"), text)):
        if f["unit"] == unit and _close(f["amount"], amount) and _close(f["grams"], grams):
            return f
    return None


def supported_weight(claim, text, name="") -> dict | None:
    """The same for one item's or one pack's weight. Which of them it is, and net or
    drained, is decided by the source's words, never by the model's label; an
    unlabelled pack weight counts only if it is the only one."""
    grams = _figure(claim.get("grams"))
    spots = _spots(claim.get("quote"), text)
    if grams is None or not spots:
        return None
    for f in _stated(items_in(text, name), spots):
        # The model is asked for the printed number; the division is done here.
        if _close(f["printed"], grams) or _close(f["grams"], grams, 0.02):
            return {**f, "per": "item", "kind": None}
    # "1 cup (240 g)" and "3 cookies (34 g)" are not the pack.
    parts = [f["span"] for f in measures_in(text, name) + items_in(text, name)]
    found = [f for f in _stated(packs_in(text, name), spots)
             if not any(a <= f["span"][0] < b for a, b in parts)]
    bare = [f for f in found if not f["labelled"]]
    for f in found:
        if not _close(f["grams"], grams):
            continue
        if f["labelled"] or all(_close(f["grams"], o["grams"], 0.03) for o in bare):
            return {**f, "per": "pack", "item": None}
    return None


def focus(text, limit=1500) -> str:
    """A long page cut to its start and the parts that state a weight."""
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
