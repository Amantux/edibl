"""Which products still need a person to say what food they are.

The queue only ever SUGGESTS. Nothing here writes, and there is no "accept all":
one product, one decision, a person present (ADR-0006).

Cost: one SQL query for the household and one for its own foods; one memoised primary-key read in the dataset
per distinct food already chosen; and at most LOOKUPS_PER_PRODUCT dataset scans for
each product on the requested page. The scans are the expensive part, and PAGE_MAX
bounds them whatever the catalogue size.
"""
import re
from datetime import timedelta

from sqlalchemy import and_, func, or_

from ..extensions import db
from ..models import (ConsumptionEvent, FoodConcept, LOSS_OUTCOMES, Product,
                      RememberedBarcode, StockLot, utcnow)
from . import food_claims, food_names, food_reference, own_foods
from .food_identity import state_of

RECENT_DAYS = 90
PAGE_MAX = 10
LOOKUPS_PER_PRODUCT = 6     # see _lookups

# "350g", "2 L", "4 x 125 g", "12 pack". Not "2%": that is the food.
_PACK_SIZE = re.compile(
    r"(?<!\w)(?:\d+\s*x\s*)?\d+(?:[.,]\d+)?\s*"
    r"(?:g|kg|ml|cl|l|lb|lbs|oz|pack|pk|pcs|ct)(?!\w)"
    # "Eggs 12": how many, but only last and after a plural. "Omega 3" is a name.
    r"|(?<=[a-z]s) [1-9]\d?\s*$", re.IGNORECASE)


def without_brand(name: str, brand: str) -> str:
    """`name` minus the product's OWN brand: "Lurpak Butter" -> "Butter".

    The brand comes from the product, never from a list of brands, so this cannot
    strip a word that happens to be a food. Whole words only: brand "Ham" must
    leave "Hamburger" alone. Open Food Facts lists several brands with commas.
    """
    text = (name or "").replace("\u2019", "'")
    for part in (brand or "").replace("\u2019", "'").split(","):
        part = part.strip()
        if part:
            text = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", " ", text,
                          flags=re.IGNORECASE)
    return " ".join(text.split()).strip(" -,'&")


def _lookups(name, brand, concept, family):
    """(words to look up, are they the product's whole name?), best first.

    The dataset has to contain EVERY word it is given, so one it does not use
    ("Mature Cheddar", "Tinned Tomatoes") finds nothing. English puts the food last,
    so the end of the name is tried too, and the name without its cut ("Salmon
    Fillets"). food_claims decides whether what was left out
    allows the food at all.
    """
    # The dataset's own spellings.
    text = re.sub(r"\bsoya?[ -](?:milk|drink)\b", "soymilk", without_brand(name, brand),
                  flags=re.IGNORECASE)
    text = re.sub(r"\btinned\b", "canned", text, flags=re.IGNORECASE)
    text = re.sub(r"\bself[ -]raising\b", "self-rising", text, flags=re.IGNORECASE)
    # foodcore offers a meatless food only to a name that says "meatless".
    text = re.sub(r"\b(?:meat[ -]free|vegetarian)(?= (?:sausage|chicken))", "meatless",
                  text, flags=re.IGNORECASE)
    words = text.split()
    yield " ".join(words), True
    yield food_claims.without_shape(" ".join(words)), False
    if len(words) > 2:
        yield " ".join(words[-2:]), False
    yield concept, True
    yield family, True
    if len(words) > 1:
        yield words[-1], False


NO_SUGGESTIONS = {"suggestions": [], "strong": False, "withheld": False, "matchedOn": ""}


def asked_about(name, brand, concept, family) -> food_claims.Asked:
    """What a product's names say it is, for judging a food by."""
    name = _PACK_SIZE.sub(" ", name or "")
    return food_claims.Asked(name, without_brand(name, brand), brand, family, concept)


def may_fit(p, food_name: str) -> bool:
    """Whether a food may be offered for this product, or its names speak against it."""
    asked = asked_about(p.name, p.brand, p.concept.canonical_name if p.concept else "",
                        p.family)
    try:
        return food_claims.unmatched(asked, food_name, food_name) is not None
    except food_reference.ReferenceUnavailable:
        return False


def suggestions_for(name, brand, concept, family, own=(), called=None) -> dict:
    """Up to five foods for a product: the household's `own` that its names contain and
    those it has another name for (`called`: texts -> foods), then the dataset's, from
    the first of its names that finds any.

    None that contradicts the name (food_claims). `withheld`: there are none for that
    reason. `matchedOn`: the words they were found by, when some of the rest of the name
    is unknown, so that the screen can say so.
    """
    asked = asked_about(name, brand, concept, family)
    name = _PACK_SIZE.sub(" ", name or "")
    listed = _from_dataset(name, brand, concept, family, asked)
    # By name only: a description is prose ("Not vegan"), and nothing is inferred from it.
    # Judging is slow, so only the few foods the product's names contain are judged.
    texts = (without_brand(name, brand), concept, family)
    named = [(exact, own_foods.brief(f)) for exact, f in own_foods.named_in(own, texts)]
    keys = {f["foodKey"] for _, f in named}
    named += [hit for hit in (called(texts) if called else ()) if hit[1]["foodKey"] not in keys]
    # Judged by what the food is called itself: another name cannot say what is in it.
    judged = [(exact, f, food_claims.unmatched(asked, f.get("called") or f["name"], f["name"]))
              for exact, f in named]
    judged = sorted((hit for hit in judged if hit[2] is not None), key=lambda hit: not hit[0])
    if not judged:
        return listed
    exact, unknown = judged[0][0], any(words for _, _, words in judged)
    mine = [f for _, f, _ in judged]
    keys = {f["foodKey"] for f in mine}
    if exact and listed["matchedOn"]:
        listed = NO_SUGGESTIONS         # beside the very food, a match on part of its name
    return {"suggestions": (mine + [f for f in listed["suggestions"] if f["foodKey"] not in keys]
                            )[:food_reference.SUGGESTIONS_MAX],
            "strong": exact, "withheld": False,
            "matchedOn": listed["matchedOn"] or (
                (mine[0].get("called") or mine[0]["name"]) if unknown else "")}


def called_here(gid):
    """`called` for suggestions_for, with the names read once for many products."""
    rows = food_names.all_for(gid)
    return (lambda texts: food_names.foods_named(gid, rows, texts)) if rows else None


def _alike(name, brand) -> tuple[str, str]:
    """One product in another size: the same brand and name, whatever the pack."""
    return (own_foods.name_key(without_brand(_PACK_SIZE.sub(" ", name or ""), brand)),
            own_foods.name_key((brand or "").split(",")[0]))


def chosen_before(gid, own) -> dict:
    """(name, brand) -> the food a person chose last for such a product here, one that is
    still there or was deleted. Only to be suggested: another pack can be another food."""
    mine = {f.food_key: own_foods.brief(f) for f in own}
    rows = [r for model in (Product, RememberedBarcode) for r in db.session.query(
        model.name, model.brand, model.food_key, model.food_key_dataset_version,
        model.updated_at).filter(model.group_id == gid, model.food_key != "")]
    out = {}
    for r in sorted(rows, key=lambda r: r.updated_at):
        key = _alike(r.name, r.brand)
        if own_foods.is_own(r.food_key):
            food = mine.get(r.food_key)
        else:
            name = (food_reference.food_name(r.food_key) if food_reference.key_is_current(
                r.food_key, r.food_key_dataset_version) else None)
            food = name and {"foodKey": r.food_key, "name": name}
        if food and key[0]:
            out[key] = {**food, "before": r.name}
    return out


def with_before(found: dict, before: dict, name, brand) -> dict:
    """`found` with the food chosen before for such a product first; `before` names it."""
    food = before.get(_alike(name, brand))
    if not food:
        return found
    listed = found["suggestions"]
    rest = [f for f in listed if f["foodKey"] != food["foodKey"]]
    return {**found, "withheld": False, "matchedOn": found["matchedOn"] if rest else "",
            "strong": found["strong"] and listed[0]["foodKey"] == food["foodKey"],
            "suggestions": [food, *rest][:food_reference.SUGGESTIONS_MAX]}


def _from_dataset(name, brand, concept, family, asked) -> dict:
    withheld = bool(asked.claims)
    tried = []
    for text, whole in _lookups(name, brand, concept, family):
        text = (text or "").strip()
        if (not text or text.lower() in tried
                or food_claims.names_only_a_claim(asked, text)):
            continue
        tried.append(text.lower())
        strong, found = food_reference.suggest(text)
        judged = [(f, food_claims.unmatched(asked, text, f["name"])) for f in found]
        foods = [(f, unknown) for f, unknown in judged if unknown is not None]
        withheld = withheld or len(foods) < len(found)
        if foods:
            foods = foods[:food_reference.SUGGESTIONS_MAX]
            unknown = set().union(*(words for _, words in foods))
            return {"suggestions": [f for f, _ in foods],
                    "strong": (strong and whole and not unknown
                               and foods[0][0] == found[0]),
                    "withheld": False,
                    "matchedOn": food_claims.known_part(text, unknown) if unknown else ""}
    return {**NO_SUGGESTIONS, "withheld": withheld}


def _in_scope(gid):
    """Food products in stock or recently used that nobody has answered "none" for."""
    lots = (db.session.query(StockLot.product_id.label("pid"),
                             func.count().label("n"))
            .filter(StockLot.group_id == gid, StockLot.finished.is_(False))
            .group_by(StockLot.product_id).subquery())
    since = utcnow() - timedelta(days=RECENT_DAYS)
    # Thrown away is not used: a product that only ever spoils should not lead.
    uses = (db.session.query(ConsumptionEvent.product_id.label("pid"),
                             func.count().label("n"))
            .filter(ConsumptionEvent.group_id == gid, ConsumptionEvent.at >= since,
                    ConsumptionEvent.outcome.notin_(LOSS_OUTCOMES))
            .group_by(ConsumptionEvent.product_id).subquery())
    return (db.session.query(
                Product.id, Product.name, Product.brand, Product.barcode, Product.family,
                Product.food_key, Product.food_key_dataset_version,
                Product.food_match_dismissed_at,
                FoodConcept.canonical_name.label("concept"),
                func.coalesce(lots.c.n, 0).label("lots"),
                func.coalesce(uses.c.n, 0).label("uses"))
            .outerjoin(lots, lots.c.pid == Product.id)
            .outerjoin(uses, uses.c.pid == Product.id)
            .outerjoin(FoodConcept, and_(FoodConcept.id == Product.concept_id,
                                         FoodConcept.group_id == gid))
            .filter(Product.group_id == gid,
                    Product.food_match_dismissed_at.is_(None),
                    func.coalesce(Product.item_type, "food") != "consumable",
                    func.coalesce(FoodConcept.item_type, "food") != "consumable",
                    or_(lots.c.n > 0, uses.c.n > 0))
            .all())


def queue(gid, limit: int, offset: int) -> dict:
    """One page, most used first; products whose old food needs a second look last."""
    if food_reference.is_available():
        try:
            return _page(gid, limit, offset)
        except food_reference.ReferenceUnavailable:
            pass
    return {"available": False, "total": 0, "items": []}


def _page(gid, limit: int, offset: int) -> dict:
    waiting = []
    own = own_foods.all_for(gid)
    own_keys = {f.food_key for f in own}
    for row in _in_scope(gid):
        if own_foods.is_own(row.food_key):
            # Not in the dataset by nature, so never "no longer in the list".
            status = "current" if row.food_key in own_keys else "unknown"
        else:
            status = food_reference.identity_status(row.food_key,
                                                    row.food_key_dataset_version)
        if status != "current":
            waiting.append((row, status))
    waiting.sort(key=lambda rs: (rs[1] != "none", -rs[0].uses, -rs[0].lots,
                                 (rs[0].name or "").lower(), rs[0].id))
    limit = max(0, min(limit, PAGE_MAX))
    items = []
    before = chosen_before(gid, own) if limit else {}
    called = called_here(gid)
    for row, status in waiting[offset:offset + limit]:
        current = food_reference.food_name(row.food_key) if status == "stale" else None
        items.append({
            "product": {"id": row.id, "name": row.name, "brand": row.brand or "",
                        "barcode": row.barcode or ""},
            "status": status, "uses": row.uses, "inStock": row.lots > 0,
            # What this card shows; sent back with the answer so it cannot land on
            # a product somebody else has answered meanwhile.
            "state": state_of(row.food_key, row.food_key_dataset_version,
                              row.food_match_dismissed_at),
            "current": {"foodKey": row.food_key, "name": current} if current else None,
            **with_before(suggestions_for(row.name, row.brand, row.concept, row.family, own,
                                          called),
                          before, row.name, row.brand),
        })
    return {"available": True, "total": len(waiting), "items": items}
