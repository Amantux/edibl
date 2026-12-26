"""What a household said about a barcode, kept for its next scan (ADR-0010).

While a product exists, its own row is the answer and this table only points at it. A
snapshot is taken when the product is deleted, and put back on the product that next gets
the barcode. Only answers a person gave are kept: which food it is, "none of these", and
the pack weight. Item weights belong to the food and are never lost with a product. What a
label says about allergens is NOT here and must not be: it has to be read again. Nor is a
number a shop gives out itself: another shop prints it on something else.

On a live product, a row that still holds an answer means "nobody has looked at it since":
it was remembered, or, for a pack weight on another barcode's row, it was given for the
product's own barcode. `answered` empties it.
"""
from fractions import Fraction

from sqlalchemy.exc import IntegrityError

from ..extensions import begin_write, db
from ..models import Product, RememberedBarcode
from . import allergens, food_reference, item_weights, own_foods
from .barcode import in_shop

FOOD = {"food_key": "", "food_key_dataset_version": "", "food_match_dismissed_at": None}
PACK = {"pack_unit": "", "pack_net": None, "pack_drained": None, "pack_weight_unit": "",
        "pack_found": None}
SIZE_DIFFERS = 0.03
# A pack with a number its shop gave out: a mark that it is there, without the number. No
# barcode looks like this, as `clean` leaves no spaces. One for all such packs of a product.
SHOP_PACK = "shop pack of "


def _put(target, values) -> None:
    for column, value in values.items():
        setattr(target, column, value)


def _take(source, columns) -> dict:
    return {column: getattr(source, column) for column in columns}


def _has_food(x) -> bool:
    return bool(x.food_key) or x.food_match_dismissed_at is not None


def of(gid, code) -> RememberedBarcode | None:
    code = (code or "").strip()
    return db.session.query(RememberedBarcode).filter_by(group_id=gid, barcode=code).first()


def _row(p, code) -> RememberedBarcode | None:
    """The row for a barcode, made for this product if needed. None for no code or a shop's
    own, or when another device makes the same row at this moment."""
    row = of(p.group_id, code)
    code = (code or "").strip()
    if row is not None or not code or in_shop(code):
        return row
    begin_write()                       # or a refused request would keep the row
    try:
        with db.session.begin_nested():
            row = RememberedBarcode(
                group_id=p.group_id, barcode=code, product_id=p.id, name=p.name,
                brand=p.brand or "", **FOOD, **PACK)
            db.session.add(row)
            db.session.flush()
        return row
    except IntegrityError:
        return None


def keep(p) -> None:
    """Before a product is deleted: keep its answers. The latest wins, also when that is
    no answer. Not committed."""
    _row(p, p.barcode)
    db.session.query(RememberedBarcode).filter_by(
        group_id=p.group_id, barcode=SHOP_PACK + p.id).delete()
    db.session.flush()
    for row in db.session.query(RememberedBarcode).filter(
            RememberedBarcode.group_id == p.group_id,
            db.or_(RememberedBarcode.product_id == p.id,
                   RememberedBarcode.barcode == (p.barcode or "").strip())):
        _put(row, {"product_id": None, "name": p.name, "brand": p.brand or "",
                   **_take(p, FOOD)})
        # Another barcode is another pack, so only the product's own keeps the weight.
        _put(row, _take(p, PACK) if row.barcode == (p.barcode or "").strip() else PACK)
    db.session.flush()


def recall(p, code, printed=None) -> dict | None:
    """A product was added with this barcode: give it what is remembered, unless it has an
    answer of its own. Not committed. What to tell the person, or None:

    {food: its name or None, noneFit, pack, packIs: "remembered" | "otherSize" (the label
    in `printed` gives another weight, so it was not used) | "otherBarcode" (the weight in
    use was given for this product's other barcode), label: `printed`, when it gives
    another weight than `pack`}."""
    own = (code or "").strip() == (p.barcode or "").strip()
    shop = not own and in_shop(code)
    if shop:
        code = SHOP_PACK + p.id
    # A product's own barcode needs no row until the product is deleted.
    row = of(p.group_id, code)
    known_code = row is not None
    if not known_code and not own:
        row = _row(p, code)
    told = {"food": None, "noneFit": False, "pack": None, "packIs": None, "label": None}
    if row is None:
        return None
    others = _others(row, p) if row.product_id is None else []
    if row.product_id not in (None, p.id):                    # said to be another product now
        _put(row, {**FOOD, **PACK})
        allergens.forget_pack(db.session.get(Product, row.product_id), row.barcode)
    if row.product_id != p.id or not known_code or shop:      # a shop's pack is new each time
        known = not own_foods.is_own(row.food_key) or own_foods.get(p.group_id, row.food_key)
        if _has_food(row) and known and not _has_food(p):
            _put(p, _take(row, FOOD))
            told["food"], told["noneFit"] = _name(p), not p.food_key
        else:
            _put(row, FOOD)
        if row.pack_unit and own and not p.pack_unit:
            told["pack"] = item_weights.pack_out(row)
            if _another_size(row, printed):
                told["packIs"], told["label"] = "otherSize", printed
                _put(row, PACK)
            else:
                told["packIs"] = "remembered"
                _put(p, _take(row, PACK))
        elif not shop:                                        # its question may still be open
            _put(row, PACK)
        if not own and _other_pack(p, printed, told):
            _put(row, _take(p, PACK))       # asked in the details until it is answered
    # They lead to it again. Their copies of its food go, or an answer changed from now on
    # would come back through them; whether its weight fits them is a question again.
    for other in others:
        _put(other, {**FOOD, **_take(p, PACK), "product_id": p.id})
    _put(row, {"product_id": p.id, "name": p.name, "brand": p.brand or ""})
    db.session.flush()
    db.session.expire(p, ["barcodes"])
    return told if any(told.values()) else None


def _other_pack(p, printed, told) -> dict | None:
    """`told`, with the weight in use questioned, unless the label gives the same one."""
    other = _another_size(p, printed) if p.pack_unit else False
    if other is False:
        return None
    told.update(pack=item_weights.pack_out(p), packIs="otherBarcode",
                label=printed if other else None)
    return told


def _others(row, p) -> list:
    """The other barcodes of a deleted product that is back as `p`. Not under another
    name: that may be another product, and they stay as they are."""
    if own_foods.name_key(p.name) != own_foods.name_key(row.name):
        return []
    return db.session.query(RememberedBarcode).filter(
        RememberedBarcode.group_id == p.group_id, RememberedBarcode.product_id.is_(None),
        RememberedBarcode.name == row.name, RememberedBarcode.brand == row.brand,
        RememberedBarcode.barcode != row.barcode).all()


def _another_size(x, printed) -> bool | None:
    """Does the label's own text give another net weight? None when it gives none."""
    from . import food_evidence
    printed = printed if isinstance(printed, str) and len(printed) <= 60 else ""
    net = next((r["grams"] for r in food_evidence.pack_field(printed)
                if r.get("kind") == "net"), None)
    if net is None or x.pack_net is None:
        return None
    kept = float(Fraction(x.pack_net) * item_weights.unit_factor(x.pack_weight_unit))
    return abs(net - kept) > SIZE_DIFFERS * kept


def _name(x) -> str | None:
    if own_foods.is_own(x.food_key):
        food = own_foods.get(x.group_id, x.food_key)
        return food.name if food else None
    try:
        return food_reference.food_name(x.food_key) if x.food_key else None
    except food_reference.ReferenceUnavailable:
        return None


def waiting(gid, code) -> tuple[RememberedBarcode, dict] | None:
    """What a scan can say before anything is added: the row of a deleted product, and
    its answers in words."""
    row = of(gid, code)
    if row is None or row.product_id:
        return None
    return row, {"food": _name(row), "noneFit": not row.food_key and _has_food(row),
                 "pack": item_weights.pack_out(row)}


def answered(product_id, what) -> None:
    """A person answered on the product itself, so that is no longer from memory. Not
    committed: it goes with the answer."""
    db.session.query(RememberedBarcode).filter_by(product_id=product_id).update(
        what, synchronize_session="fetch")


def on(p) -> dict:
    """Which of a product's answers nobody has looked at since. `pack` is "remembered",
    "otherBarcode" (given for another barcode than one in use) or ""."""
    rows = db.session.query(RememberedBarcode).filter_by(product_id=p.id).all()
    packs = {r.barcode == (p.barcode or "").strip() for r in rows if r.pack_unit}
    return {"food": _has_food(p) and any(_has_food(r) for r in rows),
            "pack": "otherBarcode" if False in packs else "remembered" if packs else ""}


def product_for(gid, code) -> Product | None:
    """The product a household uses another barcode for."""
    row = of(gid, code)
    return (db.session.query(Product).filter_by(id=row.product_id, group_id=gid).first()
            if row is not None and row.product_id else None)
