"""Foods a household describes itself, for what the reference dataset does not have.

Their key is "own:<uuid>", stored in `Product.food_key` like any other, so every
reader of that column has to know the prefix. The rules:

* A key belongs to one household, and every lookup here takes the group id. A key
  guessed from another household names nothing, exactly like one that never existed.
* FoodCore knows nothing about these foods. They convert between volume and weight
  only by a measure a person gave them, and refuse without one (`grams_per_ml`).
* Nothing is inferred from the description, least of all allergens.

A weight copied from a similar food ("about the same as flour") is an estimate, and
foodcore's own estimates are refused (ADR-0002: a float cannot say it is one). This
one converts, because a person picked that comparison for this food on purpose; it is
stored as `source="similar"` and shown with "about" wherever it appears. A weight
accepted from a lookup (`source="found"`) is an estimate in the same way, and keeps the
page and the sentence it was read from.
"""
import re
import unicodedata
from contextlib import contextmanager
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from ..extensions import db, one_at_a_time
from ..models import OWN_FOOD_PREFIX, Group, OwnFood, OwnFoodMeasure, Product, utcnow
from . import food_reference
from .quantity import convert_for_food_key, unit_factor

NAME_MAX = 120
DESCRIPTION_MAX = 500
PER_HOUSEHOLD = 500
WEIGHT_MAX = Decimal(100_000)
SOURCE_MAX = 300                    # of a page's title, and of the sentence quoted from it
LINK_MAX = 2000

# (label, amount, unit). A part of a cup is an amount, not a unit of its own, and
# stays a fraction: a third has no exact decimal.
VOLUMES = (
    ("teaspoon", "1", "tsp"), ("tablespoon", "1", "tbsp"), ("¼ cup", "1/4", "cup"),
    ("⅓ cup", "1/3", "cup"), ("½ cup", "1/2", "cup"), ("cup", "1", "cup"),
    ("ml", "1", "ml"), ("fl oz", "1", "fl oz"),
)
WEIGHTS = (("grams", "g"), ("ounces", "oz"))

# "About the same as". Dataset keys, never figures: the weights are FoodCore's. An
# item it stops giving a figure for drops out of the list. Brown sugar is missing for
# that reason: USDA only has it packed or loose, which differ by half.
SIMILAR = (
    ("Flour", "usda:168894"), ("Sugar", "usda:169655"),
    ("Powdered sugar", "usda:169656"), ("Cocoa", "usda:169593"),
    ("Oats", "usda:173904"), ("Butter", "usda:173410"), ("Oil", "usda:172370"),
    ("Honey", "usda:169640"), ("Milk", "usda:171265"), ("Water", "usda:173647"),
)
# Grams per ml. Puffed cereal is about 0.06 and golden syrup 1.4; outside this a
# weight is much more likely a slip than a food. The form warns; it does not refuse.
PLAUSIBLE = (0.05, 2.0)


class Invalid(Exception):
    """What a person typed cannot be stored. The message is written for them."""


class Gone(Exception):
    """The food was deleted, or changed under a delete, on another device."""
    message = "This food was just changed or deleted on another device. Look at it again."


class Duplicate(Exception):
    """This household already has a food of that name."""

    def __init__(self, food):
        super().__init__("duplicate")
        self.food = food


def is_own(key) -> bool:
    return isinstance(key, str) and key.startswith(OWN_FOOD_PREFIX)


def get(gid, key) -> OwnFood | None:
    if not is_own(key):
        return None
    return db.session.query(OwnFood).filter_by(group_id=gid, food_key=key).first()


def all_for(gid) -> list[OwnFood]:
    return (db.session.query(OwnFood).filter_by(group_id=gid)
            .order_by(OwnFood.name_key).all())


# ---- what a person typed ----

# Invisible, and a part of some letters and emoji: a cook is a person joined to a pan.
_JOINERS = "\u200c\u200d"


def _fold(text: str) -> str:
    """Without case, accents or joiners. Only the marks Latin, Greek and Cyrillic share:
    in other scripts a mark can be a different letter."""
    text = unicodedata.normalize("NFD", text.casefold())
    return unicodedata.normalize("NFC", "".join(
        c for c in text if not "\u0300" <= c <= "\u036f" and c not in _JOINERS))


def name_key(name: str) -> str:
    """Spellings that differ only in case, accents or spaces are one food."""
    return "".join(_fold(name).split())[:255]         # case folding can lengthen it


def _text(value, limit: int, what: str, lines: bool = False) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Invalid(f"The {what} has to be text.")
    keep = "\n" if lines else ""
    value = unicodedata.normalize("NFC", value)
    # A joiner stays between two characters only, so a name is never just invisible.
    value = re.sub(rf"(?<![^\s{_JOINERS}])[{_JOINERS}]|[{_JOINERS}](?![^\s{_JOINERS}])", " ",
                   value)
    value = "".join(c if c.isprintable() or c in keep or c in _JOINERS else " "
                    for c in value)
    value = value.strip() if lines else " ".join(value.split())
    if len(value) > limit:
        raise Invalid(f"The {what} can be at most {limit} characters.")
    return value


def _amount(text) -> Fraction:
    """"1", "0.5" or "1/3" as an exact number."""
    text = str(text).strip()
    if not re.fullmatch(r"\d{1,5}(\.\d{1,4})?|\d{1,3}/[1-9]\d{0,2}", text):
        raise Invalid("Choose a measure, like 1 cup.")
    amount = Fraction(text)
    if amount <= 0:
        raise Invalid("The measure has to be more than zero.")
    return amount


def _weight(value) -> Decimal:
    # Plain digits: Decimal itself would also take "1_000" and "1e3".
    text = str(value).strip()
    weight = (Decimal(text) if re.fullmatch(r"[0-9]{1,20}(\.[0-9]{0,20})?|\.[0-9]{1,20}", text)
              else Decimal(0))
    if not 0 < weight <= WEIGHT_MAX or not round(weight, 3):
        raise Invalid("The weight has to be a number above zero, or left blank.")
    return round(weight, 3)


def _link(url) -> str | None:
    """An http(s) address, or None: it becomes a link on the screen."""
    if not isinstance(url, str) or len(url) > LINK_MAX or not url.isprintable() or " " in url:
        return None
    try:
        parts = urlsplit(url)
        return url if parts.scheme in ("http", "https") and parts.hostname else None
    except ValueError:
        return None


def found_in(data) -> dict:
    """Where a looked-up weight was read: {title, url, quote, caution}. The form sends back what
    the lookup returned, so it is input like any other. Raises Invalid without a title:
    a number that nobody can check is not kept as a found one."""
    title, quote = ((data.get(k) if isinstance(data, dict) else None) for k in ("title", "quote"))
    title = _text(title[:SOURCE_MAX] if isinstance(title, str) else None, SOURCE_MAX, "title")
    if not title:
        raise Invalid("Say where this weight was found.")
    caution = data.get("caution") if isinstance(data.get("caution"), list) else []
    return {"title": title, "url": _link(data.get("url")),
            "quote": _text(quote[:SOURCE_MAX] if isinstance(quote, str) else None,
                           SOURCE_MAX, "quote"),
            "caution": [_text(c[:60], 60, "caution") for c in caution[:4]
                        if isinstance(c, str) and c.strip()]}


def _measure(data, stored: dict, imported: bool) -> dict | None:
    """One volume measure, or None when its weight was left blank.

    An estimate must never turn into a weighed figure on its own. So one that is stored
    (`stored`: figures -> its origin) stays one while its figures are the same, and
    one in an import stays one, even when the food it was copied from is missing or no
    longer listed. Only `source: "person"` or a new weight makes it the person's own."""
    if not isinstance(data, dict):
        raise Invalid("Choose a measure, like 1 cup.")
    if data.get("weight") in (None, ""):
        return None
    if data.get("kind", "volume") != "volume":
        raise Invalid("Only a volume can be weighed.")
    unit, weight_unit = data.get("unit"), data.get("weightUnit")
    if unit not in [u for _, _, u in VOLUMES]:
        raise Invalid("Choose a measure, like 1 cup.")
    if weight_unit not in [u for _, u in WEIGHTS]:
        raise Invalid("Give the weight in grams or ounces.")
    amount = str(data.get("amount")).strip()
    _amount(amount)
    weight = _weight(data["weight"])
    figures = (amount, unit, weight, weight_unit)
    ref = data.get("similarTo")
    if not (isinstance(ref, str) and re.fullmatch(r"[a-z]{1,16}:[\w.-]{1,100}", ref)):
        ref = ""
    said, similar = data.get("source"), {"source": "similar", "source_ref": ref, "found": None}
    if figures in stored and said != "person" and not data.get("found"):
        origin = stored[figures]
    elif said == "found" and (data.get("found") or not imported):
        origin = {"source": "found", "source_ref": "", "found": found_in(data.get("found"))}
    # "About the same as flour" is only true while it IS flour's figure.
    elif (ref or said != "person" if imported else
          ref and weight == _similar_weight(ref, amount, unit, weight_unit)):
        origin = similar
    else:
        origin = {"source": "person", "source_ref": "", "found": None}
    return {"kind": "volume", "amount": amount, "unit": unit, "weight": weight,
            "weight_unit": weight_unit, **origin}


def clean(data, food=None, imported=False) -> dict:
    """A request body as {name, description, measures}. Raises Invalid. `food` is the
    one being edited. An import was an estimate where it came from, so it stays one."""
    stored = {(m.amount, m.unit, m.weight, m.weight_unit):
              {"source": m.source, "source_ref": m.source_ref, "found": m.found}
              for m in (food.measures if food else []) if m.source != "person"}
    if not isinstance(data, dict):
        raise Invalid("Give the food a name.")
    # Not sent is not the same as none: an edit leaves alone what it does not name.
    if food is not None:
        data = {"name": food.name, "description": food.description, **data}
    name = _text(data.get("name"), NAME_MAX, "name")
    if not name:
        raise Invalid("Give the food a name.")
    measures = data.get("measures") or []
    from . import item_weights          # local: it imports this module
    if not isinstance(measures, list) or len(measures) > 1:
        raise Invalid("Only one measure can be saved.")
    return {"name": name,
            "description": _text(data.get("description"), DESCRIPTION_MAX,
                                 "description", lines=True),
            "measures": [m for m in (_measure(m, stored, imported) for m in measures) if m]
            if food is None or "measures" in data else None,
            "items": item_weights.clean(data.get("items") or [], imported)}


def is_described_by(food: OwnFood, data) -> bool:
    """Whether a request body describes exactly this food: how someone whose reply got
    lost is told from somebody else who added a food of the same name."""
    try:
        values = clean(data)
    except Invalid:
        return False
    from . import item_weights
    if not item_weights.are_as(food.group_id, food.food_key, values["items"]):
        return False
    return (values["name"], values["description"], values["measures"]) == (
        food.name, food.description,
        [{column: getattr(m, column) for column in ("kind", "amount", "unit", "weight",
                                                    "weight_unit", "source", "source_ref",
                                                    "found")}
         for m in food.measures])


# ---- writes ----

def _named(gid, key, but=None):
    return db.session.query(OwnFood).filter(
        OwnFood.group_id == gid, OwnFood.name_key == key, OwnFood.food_key != but).first()


@contextmanager
def _one_of_a_name(gid, name, but=None):
    """Turn losing a race for a name (the unique constraint) into Duplicate, and one with
    a delete into Gone, with the whole transaction rolled back. Not a savepoint: on SQLite one that opens the
    transaction COMMITS when it is released, and the food would outlive its match."""
    try:
        yield
    except (Invalid, StaleDataError) as e:
        db.session.rollback()
        if isinstance(e, Invalid):
            raise
        raise Gone from None
    except IntegrityError:
        db.session.rollback()
        if but is not None and get(gid, but) is None:
            raise Gone from None
        other = _named(gid, name_key(name), but)
        if other is None:       # the other constraint: two devices adding one measure
            raise Invalid("This food was just changed on another device. "
                          "Try again.") from None
        raise Duplicate(other) from None


def _fill(food: OwnFood, values: dict) -> None:
    """Put `values` on a new or stored food and flush, without committing. Raises
    Duplicate, with nothing written."""
    # Another name for a food is in another table, so no constraint covers both.
    one_at_a_time(Group, food.group_id)
    other = _named(food.group_id, name_key(values["name"]), but=food.food_key)
    if other is not None:
        raise Duplicate(other)
    from . import food_names, item_weights
    food_names.claim(food, values["name"])
    food.name, food.name_key = values["name"], name_key(values["name"])
    food.description = values["description"]
    if values["measures"] is not None:
        # The cup measure only; a row of any other kind is not this form's to drop.
        old = {m.kind: m for m in food.measures}
        rows = [m for m in food.measures if m.kind != "volume"]
        for m in values["measures"]:
            row = old.get(m["kind"]) or OwnFoodMeasure()
            for column, value in m.items():
                setattr(row, column, value)
            rows.append(row)
        food.measures = rows
    db.session.add(food)
    db.session.flush()
    item_weights.apply(food.group_id, food.food_key, values["items"])


def add(gid, values: dict) -> OwnFood:
    """A new food, NOT committed: the caller's match or import commits it."""
    other = _named(gid, name_key(values["name"]))
    if other is not None:                 # before the limit: this one is there already
        raise Duplicate(other)
    if db.session.query(OwnFood).filter_by(group_id=gid).count() >= PER_HOUSEHOLD:
        raise Invalid(f"You can add at most {PER_HOUSEHOLD} foods of your own.")
    now = utcnow()                        # equal until it is edited: delete_if_untouched
    food = OwnFood(food_key=OwnFood.new_key(), group_id=gid, created_at=now, updated_at=now)
    _fill(food, values)
    return food


def add_for(product, values: dict) -> OwnFood:
    """`add`, for one product: another device adding the same name at the same moment
    is a Duplicate too. (An import lets that fail as a whole, so it can be repeated.)"""
    with _one_of_a_name(product.group_id, values["name"]):
        return add(product.group_id, values)


def edit(food: OwnFood, values: dict) -> None:
    """Conversions from now on use the new measure. Stock and history hold plain
    amounts worked out when they were recorded, so nothing there changes."""
    with _one_of_a_name(food.group_id, values["name"], but=food.food_key):
        _fill(food, values)
        food.updated_at = utcnow()        # a new weight alone does not touch this row
        db.session.commit()


def _users(food):
    return db.session.query(Product).filter(Product.group_id == food.group_id,
                                            Product.food_key == food.food_key)


def used_by(food: OwnFood) -> list[str]:
    return [p.name for p in _users(food).order_by(Product.name).all()]


def delete(food: OwnFood) -> None:
    """Its products go back to having no food, and so back into the queue."""
    _users(food).update({"food_key": "", "food_key_dataset_version": "",
                         "food_match_dismissed_at": None}, synchronize_session=False)
    _forget(food)


def _forget(food: OwnFood) -> None:
    """Raises Gone when somebody edited or deleted it meanwhile."""
    from . import food_names, item_weights
    try:
        item_weights.delete_all(food.group_id, food.food_key)
        food_names.delete_all(food.group_id, food.food_key)
        db.session.delete(food)
        db.session.commit()
    except (StaleDataError, IntegrityError):
        db.session.rollback()
        raise Gone from None


def delete_if_untouched(gid, key) -> None:
    """For Undo: unless another product uses the food, or somebody has edited it."""
    food = get(gid, key)
    if (food is not None and food.updated_at == food.created_at
            and _users(food).first() is None):
        try:
            _forget(food)
        except Gone:
            pass                          # edited after all, or deleted already


# ---- weight ----

def grams_per_ml(food: OwnFood | None) -> Fraction | None:
    """The density a person's own measure implies, exactly, or None."""
    m = next((m for m in food.measures if m.kind == "volume"), None) if food else None
    if m is None:
        return None
    return (Fraction(m.weight) * unit_factor(m.weight_unit)
            / (_amount(m.amount) * unit_factor(m.unit)))


def _similar_weight(key, amount: str, unit: str, weight_unit: str) -> Decimal | None:
    """FoodCore's weight for a listed food, rounded as the form shows it."""
    if key not in [k for _, k in SIMILAR]:
        return None
    grams = convert_for_food_key(float(_amount(amount)), unit, "g", key)
    if not grams:
        return None
    weight = Decimal(grams / float(unit_factor(weight_unit)))
    return round(weight, 0 if weight >= 100 else 1 if weight >= 10 else 2)


def measure_options() -> dict:
    """Everything the form offers: the choices, their sizes, and the quick fills.
    The sizes and figures go to the form so that it holds none of its own."""
    from . import item_weights
    similar = []
    for label, key in SIMILAR:
        weights = {f"{amount} {unit}": {
            w: _number(_similar_weight(key, amount, unit, w)) for _, w in WEIGHTS}
            for _, amount, unit in VOLUMES}
        if all(v for by_unit in weights.values() for v in by_unit.values()):
            similar.append({"foodKey": key, "label": label, "weights": weights})
    return {
        "volumes": [{"label": label, "amount": a, "unit": u,
                     "ml": float(_amount(a) * unit_factor(u))} for label, a, u in VOLUMES],
        "weights": [{"label": label, "unit": u, "grams": float(unit_factor(u))}
                    for label, u in WEIGHTS],
        "similar": similar,
        "items": [item for item, _ in item_weights.COMMON],
        "packs": list(item_weights.PACKS),
        "plausible": list(PLAUSIBLE),
        "limits": {"name": NAME_MAX, "description": DESCRIPTION_MAX},
    }


# ---- finding one ----

@lru_cache(maxsize=8192)
def _tokens(text) -> frozenset:
    return frozenset(food_reference.words(_fold(text or "")))


def search(gid, text: str, limit: int) -> list[dict]:
    """The household's foods whose name has every word typed, or its beginning."""
    asked = _tokens(text[:NAME_MAX])
    if not asked:
        return []
    return [brief(f) for f in all_for(gid)
            if all(any(w.startswith(a) for w in _tokens(f.name)) for a in asked)][:limit]


def named_in(foods, texts) -> list[tuple[bool, OwnFood]]:
    """(is it exactly the product's name?, food) for each food whose whole name occurs in
    one of its names, best first. "Gochujang" is found for "Hot gochujang 500g"."""
    names = [_tokens(t) for t in texts]
    found = [(own == names[0], f) for f in foods
             if (own := _tokens(f.name)) and any(own <= name for name in names)]
    found.sort(key=lambda hit: (not hit[0], -len(hit[1].name)))
    return found


# ---- out ----

def _number(value):
    return None if value is None else float(value)


def is_estimate(food: OwnFood | None) -> bool:
    """Whether `grams_per_ml` was copied from a similar food or looked up, not measured."""
    return food is not None and any(m.source != "person" for m in food.measures)


def for_other_apps(food: OwnFood) -> dict:
    """What a key only Edibl can look up means. `estimated`: see is_estimate."""
    density = grams_per_ml(food)
    return {"name": food.name, "gramsPerMl": float(density) if density else None,
            "estimated": is_estimate(food)}


def _said(amount: str, unit: str) -> str:
    """"1 cup", "⅓ cup"; an amount that is not one of the choices as it is."""
    label = next((name for name, a, u in VOLUMES if (a, u) == (amount, unit)), None)
    return f"1 {label}" if label and amount == "1" else label or f"{amount} {unit}"


def measure_out(m: OwnFoodMeasure) -> dict:
    out = {"kind": m.kind, "name": _said(m.amount, m.unit), "amount": m.amount, "unit": m.unit,
           "weight": _number(m.weight), "weightUnit": m.weight_unit, "source": m.source}
    if m.source == "similar":
        out["similarTo"] = m.source_ref
    if m.found:
        out["found"] = m.found
    return out


def brief(food: OwnFood) -> dict:
    """A row in the picker."""
    return {"foodKey": food.food_key, "name": food.name, "own": True,
            "description": food.description}


def out(food: OwnFood, items=None) -> dict:
    """`items`: its item weights, when the caller has read them for many foods at once."""
    from . import item_weights
    if items is None:
        items = item_weights.of(food.group_id, food.food_key)
    return {**brief(food), "measures": [measure_out(m) for m in food.measures],
            "items": [item_weights.out(r) for r in items]}
