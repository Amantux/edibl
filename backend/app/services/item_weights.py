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
* A weight accepted from a lookup is an estimate too, and keeps where it was read.
"""
import re
from fractions import Fraction

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from ..extensions import db
from ..models import FoodItemWeight, utcnow
from . import food_reference, own_foods
from .own_foods import Invalid
from .quantity import (COUNT, LEVEL, MASS, PACKAGE, PRESENCE_DIM, VOLUME, convert,
                       dimension_of, unit_factor)

ITEM_MAX = 40
PER_FOOD = 20
TOO_MANY = f"A food can have at most {PER_FOOD} items with a weight."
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


def clean(items, imported=False) -> list[dict]:
    """The changes a request asks for: [{item, item_key, weight, ...}]. A blank weight
    takes that item's weight away. Items that are not named stay as they are, so saving
    one never loses another. An import that does not say where a weight is from is an
    estimate: nobody here vouched for it. Raises Invalid."""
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
                          source=data.get("source"),
                          found=own_foods.found_in(data["found"])
                          if data.get("source") == "found" and data.get("found") else None)
            if imported and change["source"] != "person":
                change["source"] = "listed"
        # One request may drop "clove" and add "cloves": that is one item, kept.
        if key in out and out[key]["weight"] is not None:
            if change["weight"] is not None:
                raise Invalid(f"“{name}” is there twice.")
            continue
        out[key] = change
    if sum(c["weight"] is not None for c in out.values()) > PER_FOOD:
        raise Invalid(TOO_MANY)
    return list(out.values())


# ---- food items ----

def of(gid, food_key) -> list[FoodItemWeight]:
    return (db.session.query(FoodItemWeight).filter_by(group_id=gid, food_key=food_key)
            .order_by(FoodItemWeight.item).all())


def _source(change, row) -> tuple[str, dict | None]:
    """(source, where it was found). An estimate stays one until its weight changes or
    the person says it is theirs."""
    if change["found"]:
        return "found", change["found"]
    if change["source"] in ("person", "listed"):
        return change["source"], None
    same = row is not None and (row.weight, row.weight_unit) == (
        change["weight"], change["weight_unit"])
    if same:
        return row.source, row.found
    if change["source"] == "found":
        own_foods.found_in(None)        # refuses: a found weight has to say where
    return "person", None


def apply(gid, food_key, changes: list[dict]) -> None:
    """Write the changes and flush, without committing. Raises Invalid, with nothing
    written."""
    rows = {r.item_key: r for r in of(gid, food_key)}
    gone = {c["item_key"] for c in changes if c["weight"] is None}
    if len((rows.keys() - gone) | {c["item_key"] for c in changes} - gone) > PER_FOOD:
        raise Invalid(TOO_MANY)
    for change in changes:
        row = rows.get(change["item_key"])
        if change["weight"] is None:
            if row is not None:
                db.session.delete(rows.pop(change["item_key"]))
            continue
        source, found = _source(change, row)
        if row is None:
            row = rows[change["item_key"]] = FoodItemWeight(
                group_id=gid, food_key=food_key, item_key=change["item_key"])
            db.session.add(row)
        row.item, row.source, row.found = change["item"], source, found
        row.weight, row.weight_unit = change["weight"], change["weight_unit"]
    db.session.flush()


def save(gid, food_key, changes) -> None:
    """`apply`, committed, or nothing at all. Raises Invalid, or Gone when the food was
    deleted meanwhile."""
    try:
        apply(gid, food_key, changes)
        food = own_foods.get(gid, food_key)
        if food is not None:
            food.updated_at = utcnow()     # edited: undoing its add must not delete it
        elif own_foods.is_own(food_key):
            raise own_foods.Gone
        db.session.commit()
    except (Invalid, own_foods.Gone):
        db.session.rollback()
        raise
    except StaleDataError:
        db.session.rollback()
        raise own_foods.Gone from None
    except IntegrityError:
        db.session.rollback()
        raise Invalid("This food was just changed on another device. Try again.") from None


def are_as(gid, food_key, changes) -> bool:
    """Whether the stored weights are exactly these (see own_foods.is_described_by)."""
    return ({(c["item_key"], c["weight"], c["weight_unit"], *_source(c, None)[:1]) for c in changes
             if c["weight"] is not None}
            == {(r.item_key, r.weight, r.weight_unit, r.source) for r in of(gid, food_key)})


def delete_all(gid, food_key) -> None:
    db.session.query(FoodItemWeight).filter_by(group_id=gid, food_key=food_key).delete()


def out(row) -> dict:
    return {"item": row.item, "weight": float(row.weight), "weightUnit": row.weight_unit,
            "source": row.source, **({"found": row.found} if row.found else {})}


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

def clean_pack(data, product=None) -> dict:
    """{unit, net, drained, weightUnit, found?} as product columns; both weights blank
    clears it. `found` is {net|drained: where it was read, or null when it is the
    person's own}. Without it, a weight of `product` that did not change keeps its
    source. Raises Invalid."""
    weights = {k: None if data.get(k) in (None, "") else own_foods._weight(data[k])
               for k in ("net", "drained")}
    if not any(weights.values()):
        return {"pack_unit": "", "pack_net": None, "pack_drained": None,
                "pack_weight_unit": "", "pack_found": None}
    if None not in weights.values() and weights["drained"] > weights["net"]:
        raise Invalid("The drained weight can’t be more than the net weight.")
    weight_unit, found = _weight_unit(data.get("weightUnit")), {}
    given = data.get("found") if isinstance(data.get("found"), dict) else {}
    stored = (product.pack_found if product is not None else None) or {}
    for k, weight in weights.items():
        if weight is None:
            continue
        if k in given:
            found[k] = own_foods.found_in(given[k]) if given[k] else None
        elif k in stored and (getattr(product, f"pack_{k}"), product.pack_weight_unit) == (
                weight, weight_unit):
            found[k] = stored[k]
    return {"pack_unit": _item(data.get("unit"))[0], "pack_net": weights["net"],
            "pack_drained": weights["drained"], "pack_weight_unit": weight_unit,
            "pack_found": {k: f for k, f in found.items() if f} or None}


def pack_out(p) -> dict | None:
    if not p.pack_unit:
        return None
    return {"unit": p.pack_unit, "weightUnit": p.pack_weight_unit,
            "net": None if p.pack_net is None else float(p.pack_net),
            "drained": None if p.pack_drained is None else float(p.pack_drained),
            **({"found": p.pack_found} if p.pack_found else {}),
            **({"unsure": True} if pack_is_open(p) else {})}


def pack_is_open(p) -> bool:
    """Whether "does this weight fit?" waits for an answer. Until then it is an estimate."""
    return any(r.pack_unit for r in getattr(p, "barcodes", ()))


# ---- converting ----

def food_is_current(product) -> bool:
    """Like the cup measure: a food the dataset may have re-pointed is not relied on."""
    return bool(product.food_key) and food_reference.key_is_current(
        product.food_key, product.food_key_dataset_version or "")


def weights_for(product, food=True, whole=False) -> dict[str, tuple[str, Fraction, bool]]:
    """item key -> (its name, grams for one, is that an estimate?). The product's own
    pack comes before the food's idea of a tin.

    What a pack weighs depends on the question. A recipe asks a tin for the chickpeas,
    not the water they are in: drained before net. But stock kept in grams was bought
    whole, so when it is counted in tins (`whole`) one is its net weight. With only the
    drained weight known, that is an estimate of it."""
    found = {}
    if food:
        for r in product.item_weights:
            found[r.item_key] = (r.item, Fraction(r.weight) * unit_factor(r.weight_unit),
                                 r.source != "person")
    if product.pack_unit:
        used = "net" if (product.pack_net is not None if whole
                         else product.pack_drained is None) else "drained"
        found[split(product.pack_unit)[0]] = (
            product.pack_unit, Fraction(getattr(product, f"pack_{used}"))
            * unit_factor(product.pack_weight_unit),
            used in (product.pack_found or {}) or (whole and used == "drained")
            or pack_is_open(product))
    return found


def factor(product, from_unit, to_unit, convert_=convert, food=True):
    """(how many `to_unit`, the lot's, one `from_unit`, asked for, is, was an estimate
    used?) by weight, when one of the two is a counted item. None when a weight is
    missing. `convert_` is the food-aware conversion, for a recipe in cups; `food`: may
    its item weights be used?"""
    grams, guessed = [], False
    for unit, whole in ((from_unit, True), (to_unit, False)):
        weights = weights_for(product, food, whole)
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


def same_item(from_unit, to_unit) -> float | None:
    """How many `to_unit` one `from_unit` is when both count the same thing: "cloves" are
    "clove", one for one. No weight is needed for that."""
    (a, many_a), (b, many_b) = split(from_unit), split(to_unit)
    if a != b or dimension_of(a) in (MASS, VOLUME, LEVEL, PRESENCE_DIM):
        return None
    return float(many_a / many_b)


def not_known(product, asked, lots) -> str | None:
    """Why some of these lots could not be used for an amount in `asked`, and what to do
    about it, or None. Written for a person."""
    from .inventory.selection import factor
    kept = next((s.unit or "count" for s in lots if not s.finished and (s.quantity or 0) > 0
                 and factor(product, asked.strip().lower(),
                            (s.unit or "count").strip().lower()) is None), None)
    if kept is None:
        return None
    known = weights_for(product)
    counted = [u for u in (asked, kept) if dimension_of(u) not in (MASS, VOLUME)
               and split(u)[0] not in known]
    if not counted and product.food_key and not food_is_current(product):
        return (f"The list of foods has changed since {product.name} was matched. Confirm its "
                f"food again in Stock, and its weights are used again.")
    if not counted:
        return (f"Edibl can't turn {asked} into {kept} for {product.name}. Choose its food in "
                f"Stock, under “Matched food”, or give your own food a cup weight there.")
    item = split(counted[0])[0]
    one = f"one {product.name}" if item == COUNT else f"one {item} of {product.name}"
    kept = "single items" if dimension_of(kept) == COUNT else kept
    where = "“Pack weight”" if dimension_of(item) == PACKAGE else "“Matched food”"
    return (f"Edibl doesn't know what {one} weighs, and it is kept in {kept}. Add the "
            f"weight in Stock: open {product.name} and look under {where}.")


def unit_weights_out(product) -> list[dict]:
    """For other apps: what one of each counted unit of this product weighs. Only what
    cooking would use too, so nothing of a food that has to be confirmed again. Asking
    that opens the dataset, so a list of products without item weights does not ask."""
    current = bool(product.item_weights) and food_is_current(product)
    return [{"unit": "count" if key == COUNT else name, "grams": float(grams),
             "estimated": guessed}
            for key, (name, grams, guessed) in sorted(
                weights_for(product, current).items())]
