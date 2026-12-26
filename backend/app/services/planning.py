"""Demand ↔ inventory reconciliation.

myMeal knows the *recipes* (what you plan to cook); Edibl knows the *lay of the
land* (what's actually on hand, where, and how fresh). This matches a list of
required ingredients against current stock and reports, per ingredient:
on-hand, needed, shortfall, and any expiry concern — the basis for "what should
I order?" and "what can I make?".
"""

from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import StockLot, Product
from ..schemas.serializers import expiry_status
from . import matching
from .stock_loading import stock_load_opts


def _on_hand_by_name(gid):
    """Map lower-cased product name → list of (qty, unit, expiring_soon_bool, product),
    ONE entry per lot. Kept per-lot (not pre-summed) so the caller can convert
    each lot into the demanded unit before adding — summing g and kg lots into a
    single number, as this used to, silently inflates on-hand by 1000x."""
    lots = (db.session.query(StockLot).options(
                *stock_load_opts(),
                selectinload(StockLot.product).selectinload(Product.concept))
            .filter_by(group_id=gid, finished=False).all())
    agg: dict[str, list] = {}
    for s in lots:
        if not s.product:
            continue
        # Non-food consumables (foil, dishwasher tablets) never satisfy a recipe.
        if (getattr(s.product, "item_type", "food") or "food") == "consumable":
            continue
        key = s.product.name.lower()
        exp = expiry_status(s.expiry_date) in ("expiring", "expired")
        agg.setdefault(key, []).append((s.quantity or 0, s.unit, exp, s.product))
    return agg


def _what_covers(gid, name, on_hand):
    """(ids of the products that ARE what is asked for, everything alike). What is only
    alike does not count, and is named instead (services/same_food.py)."""
    products = {lot[3].id: lot[3] for lots in on_hand.values() for lot in lots}
    alike = matching.rank(gid, name, products.values())
    return {c.product.id for c in alike if c.same}, alike


def _answer(alike, name, missing) -> dict:
    """"have", "missing", or "check": short, but something there may be it. That does not
    count as having it (`have` stays False) nor as missing, until a person has said."""
    near = matching.near(alike) if missing else []
    return {"status": "have" if not missing else
                      "check" if any(c.unsure for c in near) else "missing",
            "nearMatches": matching.near_out(near, name),
            "message": matching.near_message(near, name, "the recipe asks")}


def _in_unit(qty, unit, product, wanted):
    """(a lot's amount in the wanted unit, is that an estimate?) or None. By the same
    rule cooking deducts with, so "you have enough" and what cooking then takes agree."""
    from .inventory.selection import factor
    from .quantity import convert
    plain = convert(qty, unit, wanted)
    if plain is not None:
        return plain, False
    known = factor(product, (wanted or "count").strip().lower(),
                   (unit or "count").strip().lower())
    return (qty / known[0], known[1]) if known and known[0] > 0 else None


def _need(quantity) -> float:
    """How much is asked for. 0, empty or not said counts as one: apps save "salt, to
    taste" as 0, and it still has to be in the house."""
    return float(quantity or 1)


def _missing(need, there) -> float:
    """What is short, or 0. Judged against the need itself, not a rounded amount: 0.004 kg
    of yeast is little, but it is all of it. Less than a thousandth of the need is what
    converting units leaves over, not a reason to go shopping."""
    short = need - there
    return short if short > need * 0.001 else 0


def _shown(amount) -> float:
    """Two decimals, and two figures of a small amount: never "short 0"."""
    return round(amount, 2) if abs(amount) >= 0.1 else float(f"{amount:.2g}")


def analyze_demand(gid, demand):
    """`demand` = [{name, quantity?, unit?}]. Returns per-item availability plus a
    consolidated shortfall list (what to order), and what a person has to check first."""
    on_hand = _on_hand_by_name(gid)
    items, shortfall = [], []
    for d in demand:
        name = (d.get("name") or "").strip()
        if not name:
            continue
        need = _need(d.get("quantity"))
        unit = d.get("unit") or "count"
        # "Whole milk" is milk, "Oat milk" is not. Convert each lot into
        # the demanded unit before summing; a lot in an incompatible dimension
        # (mass vs the demanded volume) can't satisfy it and is skipped, so
        # on-hand is measured in the SAME unit as the need — no 2 kg-reads-as-2
        # blindness, no cross-dimension inflation.
        have_qty, have_unit, expiring, estimated = 0.0, unit, False, False
        same, alike = _what_covers(gid, name, on_hand)
        for lots in on_hand.values():
            for qty, u, exp, product in lots:
                if product.id not in same:
                    continue
                known = _in_unit(qty, u, product, unit)
                if known is None:
                    continue  # different dimension — doesn't count toward this need
                have_qty += known[0]
                estimated = estimated or known[1]
                expiring = expiring or exp
        missing = _missing(need, have_qty)
        items.append(
            {
                "name": name,
                "need": need,
                "unit": unit,
                "onHand": _shown(have_qty),
                "onHandUnit": have_unit,
                "have": not missing,
                "shortfall": _shown(missing),
                "expiryConcern": expiring,
                "estimated": estimated,
                **_answer(alike, name, missing),
            }
        )
        if items[-1]["status"] == "missing":
            shortfall.append({"name": name, "quantity": _shown(missing), "unit": unit,
                              "nearMatches": items[-1]["nearMatches"]})
    return {
        "items": items,
        "shortfall": shortfall,
        "toCheck": list(dict.fromkeys(
            i["name"] for i in items if i["status"] == "check")),
        "canMakeAll": all(i["have"] for i in items),
    }


def analyze_demand_phased(gid, demand):
    """Time-phased demand reconciliation. `demand` = [{name, quantity?, unit?,
    neededBy?}]. Processes items in neededBy date order (undated last), decrementing
    a running availability ledger so each item sees what earlier items already claimed.

    Returns per-item availability with onHandAtNeed and firstShortfallDate, plus
    shortfall entries that include neededBy."""
    from datetime import date

    on_hand = _on_hand_by_name(gid)

    # Separate dated and undated demand items
    dated_items = [
        (i, d.get("neededBy")) for i, d in enumerate(demand) if d.get("neededBy")
    ]
    undated_items = [
        (i, d.get("neededBy")) for i, d in enumerate(demand) if not d.get("neededBy")
    ]

    # Sort dated items by neededBy date
    def parse_needed_by(nb):
        if isinstance(nb, str):
            try:
                return date.fromisoformat(nb.replace("Z", "").replace("+00:00", ""))
            except ValueError:
                return None
        elif isinstance(nb, date):
            return nb
        elif hasattr(nb, "date"):
            return nb.date()
        return None

    # Sort dated items by neededBy date, then by original order for ties
    dated_items.sort(key=lambda x: (parse_needed_by(x[1]), x[0]))

    # Process order: dated items first (sorted by date), then undated items
    process_order = [i for i, _ in dated_items] + [i for i, _ in undated_items]

    # Track remaining stock per product: {lower_name: [(qty, unit, expiring, product), ...]}
    remaining_stock = {}
    for key, lots in on_hand.items():
        remaining_stock[key] = list(lots)

    items, shortfall = [], []

    for idx in process_order:
        d = demand[idx]
        name = (d.get("name") or "").strip()
        if not name:
            continue
        need = _need(d.get("quantity"))
        unit = d.get("unit") or "count"
        needed_by = d.get("neededBy")

        same, alike = _what_covers(gid, name, on_hand)

        # Convert remaining stock to the demanded unit and track availability over time
        expiring = estimated = False
        available_lots = []  # [(remaining_qty_in_demand_unit, original_lot_unit, expiring)]

        for lots in remaining_stock.values():
            for qty, u, exp, product in lots:
                if product.id not in same:
                    continue
                known = _in_unit(qty, u, product, unit)
                if known is None:
                    continue  # different dimension — doesn't count toward this need
                available_lots.append((known[0], u, exp))
                estimated = estimated or known[1]
                expiring = expiring or exp

        # Track when shortfall occurs
        first_shortfall_date = None
        on_hand_at_need = 0.0

        # Process lots chronologically (for dated items) or all at once (undated)
        if needed_by:
            # For dated items, track availability over time
            remaining_need = need
            for conv_qty, u, exp in available_lots:
                if remaining_need <= 0:
                    break
                if conv_qty <= 0:
                    continue
                take = min(conv_qty, remaining_need)
                on_hand_at_need += take
                remaining_need -= take

            if _missing(need, on_hand_at_need):
                # Shortfall detected - record the date
                nb_date = parse_needed_by(needed_by)
                if nb_date:
                    first_shortfall_date = nb_date.isoformat()
        else:
            # Undated items: just sum all available
            for conv_qty, u, exp in available_lots:
                on_hand_at_need += conv_qty

        missing = _missing(need, on_hand_at_need)

        item_result = {
            "name": name,
            "need": need,
            "unit": unit,
            "onHand": _shown(on_hand_at_need),
            "onHandUnit": unit,
            "have": not missing,
            "shortfall": _shown(missing),
            "expiryConcern": expiring,
            "estimated": estimated,
            **_answer(alike, name, missing),
        }

        # Add phased-specific fields
        if needed_by:
            item_result["onHandAtNeed"] = _shown(on_hand_at_need)
            if first_shortfall_date:
                item_result["firstShortfallDate"] = first_shortfall_date

        items.append(item_result)

        if item_result["status"] == "missing":
            shortfall_entry = {"name": name, "quantity": _shown(missing), "unit": unit,
                               "nearMatches": item_result["nearMatches"]}
            if needed_by:
                shortfall_entry["neededBy"] = needed_by
            shortfall.append(shortfall_entry)

        # Deduct consumed stock from remaining_stock (for dated items only)
        if needed_by and on_hand_at_need > 0:
            # Deduct from available lots
            remaining_to_deduct = on_hand_at_need
            for lots in remaining_stock.values():
                for lot_info in list(lots):
                    if remaining_to_deduct <= 0:
                        break
                    qty, u, exp, product = lot_info
                    if product.id not in same:
                        continue
                    known = _in_unit(qty, u, product, unit)
                    if known is None:
                        continue
                    conv = known[0]
                    take = min(conv, remaining_to_deduct)
                    # `take` is in the demanded unit, the lot in its own.
                    remaining_in_lot = qty - take * (qty / conv) if conv else 0
                    if remaining_in_lot <= 0:
                        lots.remove(lot_info)
                    else:
                        # Update lot with remaining quantity
                        lots[lots.index(lot_info)] = (remaining_in_lot, u, exp, product)
                    remaining_to_deduct -= take

    return {
        "items": items,
        "shortfall": shortfall,
        "toCheck": list(dict.fromkeys(
            i["name"] for i in items if i["status"] == "check")),
        "canMakeAll": all(i["have"] for i in items),
    }


def demand_from_products(gid, product_ids):
    """Helper for recipe checks that reference Edibl product ids."""
    out = []
    for pid in product_ids:
        p = db.session.get(Product, pid)
        if p and p.group_id == gid:
            out.append({"name": p.name, "quantity": 1, "unit": p.default_unit})
    return out
