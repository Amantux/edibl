"""Other names a household uses for a food: "besan", "Mum's chilli mix" (ADR-0011).

* A name belongs to a food key, a listed food's or the household's own, and so to every
  product matched to that food. One name means one food here (the unique constraint);
  one that already means something else is refused, naming what it means.
* A name finds things. It never says what is in them: nothing here is read by the
  allergen or diet checks, and no product is matched to a food by it without a person.
"""
import re
import unicodedata

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from ..extensions import db, one_at_a_time
from ..models import FoodName, Group, Product, utcnow
from . import food_reference, own_foods
from .food_claims import _stem

NAME_MAX = 60
PER_FOOD = 20


class Taken(Exception):
    """The name already means another food. The message says which."""


# ---- comparing ----

def words(text) -> list[str]:
    """Folded, singular, without punctuation. Marks stay with their letter: in some
    scripts they are part of the word."""
    text = re.sub("['\u2019]", "", own_foods._fold(text or ""))
    text = "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " "
                   for c in text)
    return [_stem(w) for w in text.split()]


def key(text) -> str:
    """"Garbanzo-Beans" and "garbanzo bean" are one name, and so is "garbanzobeans"."""
    return "".join(words(text))[:255]


_ALPHABETS = ("LATIN", "GREEK", "CYRILLIC", "ARMENIAN", "CHEROKEE")


def mixes_alphabets(text) -> bool:
    """A word with letters of two alphabets that share shapes: "\u043cilk" looks like
    "milk" and is another word to every check."""
    return any(len({a for c in word if c.isalpha()
                    for a in _ALPHABETS if a in unicodedata.name(c, "").split()}) > 1
               for word in re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text)))


def _readings(text) -> set[str]:
    """The ways a person reads it: "m\u00edlk", "m i l k" and "mi lk" are all milk."""
    plain = own_foods._fold(unicodedata.normalize("NFKC", text))
    joined = re.sub(r"\b(\w) (?=\w\b)", r"\1", " ".join(re.findall(r"\w+", plain)))
    return {text, plain, joined, joined.replace(" ", "")}


def _listed(name, food_key, called) -> str | None:
    """The other listed food that the name means, in any reading."""
    return next(filter(None, (food_reference.other_meaning(t, food_key, called)
                              for t in sorted(_readings(name)))), None)


def in_force(row) -> bool:
    """Whether a stored name still means its food: the list can give it to another later."""
    try:
        return _listed(row.name, row.food_key, _food_name(row.group_id, row.food_key) or "") is None
    except food_reference.ReferenceUnavailable:
        return False


def score(names, query) -> int:
    """How well a query names a food: 2 is one of its names, 1 has a whole name in it
    ("besan 500g") or is part of one ("garbanzo"), 0 is neither."""
    asked, best = words(query), 0
    for name in names:
        if asked and "".join(asked)[:255] == name.name_key:
            return 2
        have = words(name.name)
        if asked and (_within(have, asked) or _within(asked, have)
                      and max(map(len, asked)) >= 3):
            best = 1
    return best


def _within(part, whole) -> bool:
    return any(whole[i:i + len(part)] == part for i in range(len(whole) - len(part) + 1))


# ---- reading ----

def of(gid, food_key) -> list[FoodName]:
    return (db.session.query(FoodName).filter_by(group_id=gid, food_key=food_key)
            .order_by(FoodName.name).all())


def all_for(gid) -> list[FoodName]:
    return db.session.query(FoodName).filter_by(group_id=gid).order_by(FoodName.name).all()


def out(row) -> dict:
    return {"id": row.id, "name": row.name}


def _food_name(gid, food_key) -> str | None:
    food = own_foods.get(gid, food_key)
    return food.name if food else food_reference.food_name(food_key)


def _foods(gid, rows) -> list[dict]:
    """A picker row per food, `called` the first of its names in `rows`. Raises
    ReferenceUnavailable when a listed one cannot be read."""
    found = {}
    for row in rows:
        if row.food_key in found:
            continue
        own = own_foods.get(gid, row.food_key)
        name = own.name if own else food_reference.food_name(row.food_key)
        if name:
            found[row.food_key] = {**(own_foods.brief(own) if own else
                                      {"foodKey": row.food_key, "name": name}),
                                   "called": row.name}
    return list(found.values())


def typed(rows, text) -> list[FoodName]:
    """Those with every word typed, or its beginning."""
    asked = words((text or "")[:own_foods.NAME_MAX])
    return [r for r in rows if asked
            and all(any(w.startswith(a) for w in words(r.name)) for a in asked)]


def search(gid, text) -> list[dict]:
    return _foods(gid, typed(all_for(gid), text))


def foods_named(gid, rows, texts) -> list[tuple[bool, dict]]:
    """(is the name all there is?, food) for each food with another name in one of a
    product's `texts`, the longest name first."""
    asked = [words(t) for t in texts]
    hits = [r for r in sorted(rows, key=lambda r: -len(r.name))
            if any(_within(words(r.name), a) for a in asked)]
    return [(key(food["called"]) == "".join(asked[0]), food) for food in _foods(gid, hits)]


# ---- writing ----

def meaning(gid, name, food_key) -> str | None:
    """A sentence naming the OTHER food that `name` already means, or None. Raises
    ReferenceUnavailable when the list of foods cannot be asked."""
    wanted = key(name)
    for food in own_foods.all_for(gid):
        if food.food_key != food_key and key(food.name) == wanted:
            return f"“{name}” already means {food.name}, a food you added."
    row = db.session.query(FoodName).filter_by(group_id=gid, name_key=wanted).first()
    if row is not None and row.food_key != food_key:
        return (f"“{name}” is already another name for "
                f"{_food_name(gid, row.food_key) or 'a food that is no longer listed'}.")
    for p in db.session.query(Product).filter(
            Product.group_id == gid, Product.food_key.notin_(("", food_key))):
        if key(p.name) == wanted:
            return (f"“{name}” is one of your products, and its food is "
                    f"{_food_name(gid, p.food_key) or 'another one'}.")
    if not food_reference.is_available():
        raise food_reference.ReferenceUnavailable
    listed = _listed(name, food_key, _food_name(gid, food_key) or "")
    return listed and f"“{name}” already means {listed} in the list of foods."


def add(gid, food_key, text) -> FoodName:
    """The name, NOT committed. Raises own_foods.Invalid, Taken or ReferenceUnavailable,
    with nothing written. Adding one that is there already changes nothing."""
    name = own_foods._text(text, NAME_MAX, "name")
    wanted = key(name)
    if not any(c.isalpha() for c in wanted):
        raise own_foods.Invalid("Give the name in words.")
    if mixes_alphabets(name):
        raise own_foods.Invalid("One word has letters of two alphabets. Type it again in one.")
    one_at_a_time(Group, gid)           # an own food can take the name meanwhile
    rows = of(gid, food_key)
    there = next((r for r in rows if r.name_key == wanted), None)
    if there is not None:
        return there
    if key(_food_name(gid, food_key)) == wanted:
        raise own_foods.Invalid("That is what it is called already.")
    if len(rows) >= PER_FOOD:
        raise own_foods.Invalid(f"A food can have at most {PER_FOOD} other names.")
    clash = meaning(gid, name, food_key)
    if clash:
        raise Taken(f"{clash} Try a different name.")
    row = FoodName(group_id=gid, food_key=food_key, name=name, name_key=wanted)
    db.session.add(row)
    db.session.flush()
    return row


def save(gid, food_key, text) -> None:
    """`add`, committed, or nothing at all. Also raises Gone when the food was deleted
    meanwhile."""
    try:
        add(gid, food_key, text)
        _touch(gid, food_key)
        db.session.commit()
    except IntegrityError:              # another device gave the name first
        db.session.rollback()
        clash = meaning(gid, text, food_key)
        raise Taken(f"{clash} Try a different name." if clash else
                    "This food was just changed on another device. Try again.") from None
    except StaleDataError:
        db.session.rollback()
        raise own_foods.Gone from None


def _touch(gid, food_key) -> None:
    food = own_foods.get(gid, food_key)
    if food is not None:
        food.updated_at = utcnow()      # edited: undoing its add must not delete it


def remove(gid, food_key, name_id) -> None:
    db.session.query(FoodName).filter_by(group_id=gid, food_key=food_key, id=name_id).delete()
    db.session.commit()


def delete_all(gid, food_key) -> None:
    db.session.query(FoodName).filter_by(group_id=gid, food_key=food_key).delete()


def claim(food, name) -> None:
    """An own food is about to be called `name`. Another food's other name is refused;
    its own is dropped, because it is the name now."""
    row = db.session.query(FoodName).filter_by(group_id=food.group_id,
                                               name_key=key(name)).first()
    if row is None:
        return
    if row.food_key != food.food_key:
        try:
            other = _food_name(food.group_id, row.food_key)
        except food_reference.ReferenceUnavailable:
            other = None
        raise own_foods.Invalid(f"“{name}” is already another name for "
                                f"{other or 'another food'}.")
    db.session.delete(row)


def ideas(gid, food_key) -> list[str]:
    """Names FoodCore gives a listed food besides its own that are still free here. Only to
    offer. None from anywhere else: a name nobody checked could mean another food."""
    if own_foods.is_own(food_key):
        return []
    there = {r.name_key for r in of(gid, food_key)}
    return [name for name in food_reference.also_called(food_key)
            if key(name) not in there and meaning(gid, name, food_key) is None]
