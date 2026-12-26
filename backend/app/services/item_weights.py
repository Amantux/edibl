"""What one counted thing weighs: a clove (of a food) or a tin (of a product).

* One clove belongs to the FOOD, so it is stored per household and food key, for a
  listed food as well as the household's own (`food_item_weights`).
* A pack belongs to the PRODUCT, because tins of one food differ in size. Net and
  drained are kept apart (`Product.pack_*`).
* A weight is only ever used for the item it was given for: a slice is not a loaf.
  The one exception is Edibl's own count unit, where "egg", "piece" and "count" have
  always been the same thing.
* FoodCore's item weights are conventions ("a medium onion"), so they are offered and
  never used on their own. One a person accepts is stored as `listed`, an estimate.
"""
import re
from fractions import Fraction

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import FoodItemWeight, utcnow
from . import food_reference, own_foods
from .own_foods import Invalid
from .quantity import (COUNT, LEVEL, MASS, PRESENCE_DIM, VOLUME, convert,
                       dimension_of, unit_factor)

ITEM_MAX = 40
PER_FOOD = 20
WHOLE = "whole one"
# (item, the FoodCore unit whose weight can be offered for it)
COMMON = ((WHOLE, "piece"), ("egg", "piece"), ("clove", "clove"), ("slice", "slice"),
          ("bulb", "head"), ("loaf", "loaf"), ("stick", "stick"), ("stalk", "stalk"),
          ("leaf", "leaf"))      # no tin: that is the product's (Product.pack_*)
PACKS = ("tin", "can", "jar", "bottle", "packet", "bag", "box", "carton", "tub", "pack")
_PLURALS = {"leaves": "leaf", "loaves": "loaf", "halves": "half"}


def _singular(word: str) -> str:
    """Only ever compared with another word put through here, so it has to be the same
    for both, not a good English word: "cookies" and "cookie" both become "cooky"."""
    if word in _PLURALS:
        return _PLURALS[word]
    if len(word) > 4 and re.search(r"(ch|sh|x|ss)es$", word):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word[:-2] + "y" if len(word) > 4 and word.endswith("ie") else word


def split(unit) -> tuple[str, Fraction]:
    """(which item a unit counts, how many of it): "Cloves" is one clove, a dozen is
    twelve of the plain count."""
    name = " ".join((unit or "count").strip().lower().split())
    if dimension_of(name) == COUNT:
        return COUNT, unit_factor(name)
    key = " ".join(_singular(w) for w in own_foods._fold(name).split())
    return (COUNT if key == WHOLE else key), Fraction(1)


# ---- what a person typed ----

def _item(value) -> tuple[str, str]:
    """(the name as given, its key). Raises Invalid."""
    name = own_foods._text(value, ITEM_MAX, "item's name").lower()
    if not re.search(r"[^\W\d_]", name) or re.search(r"\d", name):
        raise Invalid("Name one thing, like a clove or a slice.")
    key, many = split(name)
    if {dimension_of(name), dimension_of(key)} & {MASS, VOLUME, LEVEL, PRESENCE_DIM}:
        raise Invalid(f"“{name}” is a measure already. Name a thing you count, like a clove.")
    if many != 1:
        raise Invalid("Give the weight of one.")
    return name, key[:ITEM_MAX]


def _weight_unit(value) -> str:
    if value not in [u for _, u in own_foods.WEIGHTS]:
        raise Invalid("Give the weight in grams or ounces.")
    return value


def clean(items) -> list[dict]:
    """The changes a request asks for: [{item, item_key, weight, ...}]. A blank weight
    takes that item's weight away. Items that are not named stay as they are, so saving
    one never loses another. Raises Invalid."""
    if not isinstance(items, list) or len(items) > 2 * PER_FOOD:
        raise Invalid("Give the weights as a list.")
    out = {}
    for data in items:
        if not isinstance(data, dict):
            raise Invalid("Name one thing, like a clove or a slice.")
        name, key = _item(data.get("item"))
        change = {"item": name, "item_key": key, "weight": None}
        if data.get("weight") not in (None, ""):
            change.update(weight=own_foods._weight(data["weight"]),
                          weight_unit=_weight_unit(data.get("weightUnit")),
                          source=data.get("source"))
        # One request may drop "clove" and add "cloves": that is one item, kept.
        if key in out and out[key]["weight"] is not None:
            if change["weight"] is not None:
                raise Invalid(f"“{name}” is there twice.")
            continue
        out[key] = change
    return list(out.values())


# ---- food items ----

def of(gid, food_key) -> list[FoodItemWeight]:
    return (db.session.query(FoodItemWeight).filter_by(group_id=gid, food_key=food_key)
            .order_by(FoodItemWeight.item).all())


def _source(change, row) -> str:
    """An estimate stays one until its weight changes or the person says it is theirs."""
    if change["source"] in ("person", "listed"):
        return change["source"]
    same = row is not None and (row.weight, row.weight_unit) == (
        change["weight"], change["weight_unit"])
    return row.source if same else "person"


def apply(gid, food_key, changes: list[dict]) -> None:
    """Write the changes and flush, without committing. Raises Invalid."""
    rows = {r.item_key: r for r in of(gid, food_key)}
    for change in changes:
        row = rows.get(change["item_key"])
        if change["weight"] is None:
            if row is not None:
                db.session.delete(rows.pop(change["item_key"]))
            continue
        source = _source(change, row)
        if row is None:
            row = rows[change["item_key"]] = FoodItemWeight(
                group_id=gid, food_key=food_key, item_key=change["item_key"])
            db.session.add(row)
        row.item, row.source = change["item"], source
        row.weight, row.weight_unit = change["weight"], change["weight_unit"]
    if len(rows) > PER_FOOD:
        raise Invalid(f"A food can have at most {PER_FOOD} items with a weight.")
    db.session.flush()


def save(gid, food_key, changes) -> None:
    """`apply`, committed, or nothing at all."""
    try:
        apply(gid, food_key, changes)
        food = own_foods.get(gid, food_key)
        if food is not None:
            food.updated_at = utcnow()     # edited: undoing its add must not delete it
        db.session.commit()
    except Invalid:
        db.session.rollback()
        raise
    except IntegrityError:
        db.session.rollback()
        raise Invalid("This food was just changed on another device. Try again.") from None


def are_as(gid, food_key, changes) -> bool:
    """Whether the stored weights are exactly these (see own_foods.is_described_by)."""
    return ({(c["item_key"], c["weight"], c["weight_unit"]) for c in changes
             if c["weight"] is not None}
            == {(r.item_key, r.weight, r.weight_unit) for r in of(gid, food_key)})


def delete_all(gid, food_key) -> None:
    db.session.query(FoodItemWeight).filter_by(group_id=gid, food_key=food_key).delete()


def out(row) -> dict:
    return {"item": row.item, "weight": float(row.weight), "weightUnit": row.weight_unit,
            "source": row.source}


def listed(food_key) -> list[dict]:
    """What FoodCore says one of the common items of a food weighs. Only to offer."""
    found = []
    for item, unit in COMMON:
        said = food_reference.usual_item_weight(food_key, unit)
        # The dataset has "piece" for an onion as well as an egg; only eggs are eggs.
        if said and (item != "egg" or "egg" in own_foods._tokens(
                food_reference.food_name(food_key))):
            found.append({"item": item, **said})
    if any(f["item"] == "egg" for f in found):
        found = [f for f in found if f["item"] != WHOLE]
    return found


# ---- packs ----

def clean_pack(data) -> dict:
    """{unit, net, drained, weightUnit} as product columns; both weights blank clears
    it. Raises Invalid."""
    weights = {k: None if data.get(k) in (None, "") else own_foods._weight(data[k])
               for k in ("net", "drained")}
    if not any(weights.values()):
        return {"pack_unit": "", "pack_net": None, "pack_drained": None,
                "pack_weight_unit": ""}
    if None not in weights.values() and weights["drained"] > weights["net"]:
        raise Invalid("The drained weight can’t be more than the net weight.")
    return {"pack_unit": _item(data.get("unit"))[0], "pack_net": weights["net"],
            "pack_drained": weights["drained"],
            "pack_weight_unit": _weight_unit(data.get("weightUnit"))}


def pack_out(p) -> dict | None:
    if not p.pack_unit:
        return None
    return {"unit": p.pack_unit, "weightUnit": p.pack_weight_unit,
            "net": None if p.pack_net is None else float(p.pack_net),
            "drained": None if p.pack_drained is None else float(p.pack_drained)}


# ---- converting ----

def weights_for(product, food=True) -> dict[str, tuple[str, Fraction, bool]]:
    """item key -> (its name, grams for one, is that an estimate?). The product's own
    pack comes before the food's idea of a tin. Drained before net: a recipe asks for
    the chickpeas, not the water they are in."""
    found = {}
    if food:
        for r in product.item_weights:
            found[r.item_key] = (r.item, Fraction(r.weight) * unit_factor(r.weight_unit),
                                 r.source != "person")
    if product.pack_unit:
        weight = product.pack_net if product.pack_drained is None else product.pack_drained
        found[split(product.pack_unit)[0]] = (
            product.pack_unit, Fraction(weight) * unit_factor(product.pack_weight_unit), False)
    return found


def factor(product, from_unit, to_unit, convert_=convert, food=True):
    """(how many `to_unit` one `from_unit` is, was an estimate used?) by weight, when one
    of the two is a counted item. None when a weight is missing. `convert_` is the
    food-aware conversion, for a recipe in cups; `food`: may its item weights be used?"""
    weights = weights_for(product, food)
    grams, guessed = [], False
    for unit in (from_unit, to_unit):
        item, many = split(unit)
        if item in weights:       # never a measure like a cup: `_item` refuses those
            grams.append(weights[item][1] * many)
            guessed = guessed or weights[item][2]
            continue
        if dimension_of(unit) not in (MASS, VOLUME):
            return None
        one = convert_(1, unit, "g")
        if not one:
            return None
        grams.append(Fraction(one))
        # A cup of an own food can be an estimate too.
        guessed = guessed or (dimension_of(unit) == VOLUME
                              and own_foods.is_own(product.food_key)
                              and own_foods.is_estimate(product.own_food))
    return float(grams[0] / grams[1]), guessed


def unit_weights_out(product) -> list[dict]:
    """For other apps: what one of each counted unit of this product weighs."""
    return [{"unit": "count" if key == COUNT else name, "grams": float(grams),
             "estimated": guessed}
            for key, (name, grams, guessed) in sorted(weights_for(product).items())]
