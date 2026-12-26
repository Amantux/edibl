"""JSON serialization with computed freshness fields."""
import math
from datetime import datetime, date
from decimal import Decimal, InvalidOperation

from ..models import utcnow

# Days-to-expiry threshold for the "expiring soon" bucket.
EXPIRING_SOON_DAYS = 5


def to_money(x):
    """Coerce a user/JSON value to a 2dp Decimal, or None. Money is Decimal, never
    float — this is the single coercion point used at ingestion + aggregation."""
    if x is None or x == "":
        return None
    try:
        v = Decimal(str(x)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return None
    # Column is Numeric(10, 2): a negative price is nonsense and an out-of-range one
    # would raise DataError on Postgres (uncaught 500). Treat either as "no price".
    if not v.is_finite() or v < 0 or v >= Decimal("100000000"):
        return None
    return v


def money_out(x):
    """Render a Decimal money value for JSON (no Decimal JSON type). Kept as a float
    at the wire boundary only; all arithmetic upstream stays Decimal."""
    return float(x) if x is not None else None


def _original_qty(s):
    """The lot's ORIGINAL purchased quantity (from its acquisition lot), for a
    stable per-unit price; falls back to the remaining quantity when there's no
    acquisition record."""
    acq = getattr(s, "acquisition_lot", None)
    if acq is not None and getattr(acq, "original_quantity", None):
        return acq.original_quantity
    return s.quantity


def _unit_price(cost, quantity):
    """Price per unit = cost / quantity, as a 4dp Decimal, when both are usable
    (quantity > 0). None otherwise — presence/unknown lots have no per-unit price."""
    if cost is None or not quantity or quantity <= 0:
        return None
    try:
        return (Decimal(str(cost)) / Decimal(str(quantity))).quantize(Decimal("0.0001"))
    except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
        return None


def iso(dt):
    if dt is None:
        return None
    if isinstance(dt, (datetime, date)):
        return dt.isoformat()
    return dt


def _days_to_expiry(expiry):
    if not expiry:
        return None
    return (expiry.date() - utcnow().date()).days


def expiry_status(expiry):
    d = _days_to_expiry(expiry)
    if d is None:
        return "unknown"
    if d < 0:
        return "expired"
    if d <= EXPIRING_SOON_DAYS:
        return "expiring"
    return "fresh"


def _fmt_date(d):
    return d.strftime("%b ") + str(d.day) if d else None


def expiry_explain(s):
    """Plain-language basis for a lot's effective expiry — so estimates never
    masquerade as printed facts. e.g. 'Best by Aug 12', 'Est. good until Aug 9
    (rough — no purchase date)'."""
    d = getattr(s, "expiry_date", None)
    if not d:
        return "No expiry tracked"
    basis = getattr(s, "expiry_basis", "") or ("estimated" if s.expiry_estimated else "user")
    conf = getattr(s, "expiry_confidence", None)
    date = _fmt_date(d)
    if basis == "use_by":
        return f"Use by {date}"
    if basis == "best_by":
        return f"Best by {date}"
    if basis in ("frozen",):
        return f"Frozen — good until ~{date}"
    if basis in ("thawed",):
        return f"Thawed — use by ~{date}"
    if basis == "estimated":
        note = " (rough — no purchase date)" if (conf is not None and conf < 0.5) else ""
        return f"Est. good until {date}{note}"
    return f"Expires {date}"


def _numeric_kind(s):
    """True when the lot's amount is a real number (exact/estimated/approximate),
    False for presence/unknown (where `quantity` must not surface a value)."""
    return (getattr(s, "quantity_kind", "exact") or "exact") in (
        "exact", "estimated", "approximate")


def _quantity_text(s):
    """Natural-language amount for a lot via the Quantity value object, so
    presence/unknown never render as a misleading number."""
    from ..services.quantity import Quantity
    kind = getattr(s, "quantity_kind", "exact") or "exact"
    return Quantity(value=s.quantity, unit=s.unit, kind=kind).describe()


def _base_quantity(s):
    """The lot's amount in its dimension's BASE unit, or None when it has none.

    `{"value": 2000.0, "unit": "g"}` for a 2 kg lot; the unit is always one of
    g / ml / count. This is the half of "how much is there" another app can
    actually do arithmetic on: it never has to learn Edibl's unit spellings
    ("floz", "dozen", "pcs") or keep a second copy of the factors, and two lots
    of one food in different units add up without anyone guessing.

    None — never 0 — in the three cases where no honest number exists:
      * a presence / unknown lot ("some", "unknown amount"), exactly where
        `quantity` is already null;
      * a unit with no base (a pack, a can, a serving, a level, anything
        unregistered). Those compare unit-for-unit against the raw
        `quantity` + `unit`, which are unchanged;
      * an amount that is not a finite, non-negative number once converted. A
        stored quantity near the top of a float's range is finite in kg and
        infinite in grams, and `Infinity` is not JSON: one such lot would make
        the whole response unparseable for every strict client.

    Deliberately NOT food-aware: a litre of milk stays 1000 ml here and is not
    turned into grams. Crossing mass<->volume needs a food, and that belongs to
    whoever is asking about a specific one (`foodIdentity` says which).
    """
    # The SAME gate `quantity` uses, asked first: `Quantity` reads a kind it
    # does not recognise as exact, and this must never be the field that puts a
    # number where `quantity` is null.
    if not _numeric_kind(s):
        return None
    from ..services.quantity import Quantity
    q = Quantity(value=s.quantity, unit=s.unit)
    base = q.to_base() if q.base_unit else None
    if base is None:
        return None
    value = float(base)
    if not math.isfinite(value) or value < 0:
        return None
    return {"value": value, "unit": q.base_unit}


def event_out(ev):
    """An inventory-ledger entry, with its plain-language summary."""
    return {
        "id": ev.id, "type": ev.type, "at": iso(ev.at), "summary": ev.summary,
        "sourceApp": ev.source_app, "reason": ev.reason,
        "srcPositionId": ev.src_position_id, "dstPositionId": ev.dst_position_id,
        "deltaValue": ev.delta_value, "deltaUnit": ev.delta_unit,
        "stateChanges": ev.state_changes or {}, "provenance": ev.provenance,
        "confidence": ev.confidence, "reversalOf": ev.reversal_of,
    }


def location_out(loc, with_counts=True):
    data = {
        "id": loc.id, "name": loc.name, "kind": loc.kind, "tempC": loc.temp_c,
        "notes": loc.notes, "description": loc.description or "",
        "parent": {"id": loc.parent.id, "name": loc.parent.name} if loc.parent else None,
        "createdAt": iso(loc.created_at),
    }
    if with_counts:
        active = [s for s in loc.stock if not s.finished]
        data["stockCount"] = len(active)
        data["childCount"] = len(loc.children)
    return data


def _food_identity_out(p):
    """A product's PERSISTED food identity exactly as stored, or None."""
    if not getattr(p, "food_key", ""):
        return None
    out = {"foodKey": p.food_key,
           "datasetVersion": p.food_key_dataset_version or ""}
    from ..services import own_foods      # local: services import models
    if own_foods.is_own(p.food_key) and p.own_food is not None:
        # No other app can look this key up, so what it means travels with it.
        out.update(own_foods.for_other_apps(p.own_food))
    return out


def product_out(p):
    from ..services.tracking import effective_tracking_mode
    # Local, like the import above: services import models, so a module-level
    # import here closes a cycle.
    from ..services import item_weights
    from ..services.allergens import block_out as allergens_block_out
    from ..services.barcode_memory import SHOP_PACK
    return {
        "id": p.id, "name": p.name, "brand": p.brand, "category": p.category,
        "family": p.family or "",
        "barcode": p.barcode, "defaultUnit": p.default_unit,
        # What its pack weight is for ("tin"), so that new stock is counted the same.
        "packUnit": p.pack_unit or "",
        # How many packs with a number of their own. `nutrition` is the first one's.
        "packCount": len({p.barcode or ""} | {r.barcode for r in p.barcodes}),
        # One of them has a number a shop made itself, so its label can never be read.
        "shopPack": any(r.barcode.startswith(SHOP_PACK) for r in p.barcodes),
        # Explicit tracking mode (may be "") plus the effective one the UI should use.
        "trackingMode": getattr(p, "tracking_mode", "") or "",
        "effectiveTrackingMode": effective_tracking_mode(p),
        "itemType": getattr(p, "item_type", "food") or "food",
        "conceptId": getattr(p, "concept_id", None),
        "concept": {"id": p.concept.id, "canonicalName": p.concept.canonical_name}
        if getattr(p, "concept", None) else None,
        # Replenishment policy (all optional).
        "policy": {
            "minQuantity": p.min_quantity, "targetQuantity": p.target_quantity,
            "reorderThreshold": p.reorder_threshold,
            "staple": bool(p.staple), "doNotSuggest": bool(p.do_not_suggest),
        },
        "shelfLifeDays": p.shelf_life_days, "notes": p.notes,
        "nutrition": p.nutrition or None,
        # What the package LABEL declares about allergens, or None when this
        # product has never been screened. Carried INLINE rather than behind a
        # dedicated endpoint (myMeal's recipe safety is a separate resource) —
        # the four reasons that justify the split there do not hold here, see
        # services/allergens.py and the commit that added this. None is "we have
        # not read a label", never "free from"; a screened product with nothing
        # declared comes back as a real block of `unknown` verdicts instead.
        "allergens": allergens_block_out(p),        # The PERSISTED food identity, exactly as stored — null when there is
        # none, which is the default and the safe state. Deliberately NOT
        # resolved to its name here: that needs foodcore's dataset, and making
        # every product list expand a 10 MB snapshot to decorate rows would be a
        # real cost for a string most callers ignore. `GET /products/<id>/
        # food-identity` resolves it and reports whether it is still current.
        "foodIdentity": _food_identity_out(p),
        # What else the household calls its food: a name to find it by, no more.
        "otherNames": [n.name for n in p.food_names],
        "packWeight": item_weights.pack_out(p),
        "unitWeights": item_weights.unit_weights_out(p),
        "createdAt": iso(p.created_at),
    }


def concept_out(c):
    return {
        "id": c.id, "canonicalName": c.canonical_name, "aliases": c.aliases or [],
        "classification": c.classification, "itemType": c.item_type,
        "allergens": c.allergens or [], "substitutionGroup": c.substitution_group,
        "createdAt": iso(c.created_at),
    }


def reservation_out(r):
    return {
        "id": r.id, "productId": r.product_id, "conceptId": r.concept_id,
        "name": r.name, "quantity": r.quantity, "unit": r.unit, "meal": r.meal,
        "sourceRef": r.source_ref, "neededBy": iso(r.needed_by),
        "createdAt": iso(r.created_at),
    }


def stock_out(s):
    from ..services import item_weights      # local: services import models
    return {
        "id": s.id,
        "product": {"id": s.product.id, "name": s.product.name,
                    "category": s.product.category, "brand": s.product.brand,
                    "family": s.product.family or "", "staple": bool(s.product.staple),
                    "nutrition": s.product.nutrition or None,
                    # The product's persisted food identity, in the same shape
                    # `product_out` uses. On the LOT because this is what a
                    # recipe app reads to decide "is this stock the food my
                    # ingredient names?" by key instead of by name, and it
                    # reads stock, not the product catalogue. As stored — no
                    # dataset is opened to serialise a stock list.
                    "foodIdentity": _food_identity_out(s.product),
                    "otherNames": [n.name for n in s.product.food_names],
                    # What one clove or tin weighs, so a recipe app can compare "2
                    # cloves" or "240 g" with a counted lot. Empty when nobody said.
                    "unitWeights": item_weights.unit_weights_out(s.product)}
        if s.product else None,
        # Convenience grouping key: the product's family, else its name.
        "groupKey": (s.product.family or s.product.name) if s.product else "",
        "location": {"id": s.location.id, "name": s.location.name, "kind": s.location.kind}
        if s.location else None,
        # True when the location was a low-confidence auto-guess (needs review) — the
        # UI colours it distinctly and lists it under "to place" until confirmed.
        "locationEstimated": bool(getattr(s, "location_estimated", False)),
        # `quantity` is null for presence/unknown lots so no consumer reads a fake
        # number; `quantityText` ("some" / "unknown amount") is the human form.
        "quantity": (s.quantity if _numeric_kind(s) else None),
        "unit": s.unit, "storageMethod": s.storage_method,
        # `quantity` + `unit` normalised to g / ml / count, or null. Additive:
        # the two fields above are unchanged. See `_base_quantity`.
        "baseQuantity": _base_quantity(s),
        # Orthogonal package facet + how sure we are of the amount. `quantityText`
        # renders "some"/"unknown amount"/"about 2" so the UI never shows a false
        # number for a presence/unknown lot. Raw `quantity` kept for back-compat.
        "packageState": getattr(s, "package_state", "sealed") or "sealed",
        "quantityKind": getattr(s, "quantity_kind", "exact") or "exact",
        "quantityText": _quantity_text(s),
        "provenance": getattr(s, "provenance", "manual") or "manual",
        "confidence": getattr(s, "confidence", None),
        # Who added it — only surfaced for real HA users (multi-user households),
        # so a single-user/standalone install isn't cluttered with "added by Local".
        "addedBy": (s.created_by_user.name
                    if (s.created_by_user and s.created_by_user.ha_user_id) else None),
        # "freshness" is the user-facing name; "state" kept for back-compat.
        "freshness": s.state or "", "state": s.state or "",
        "purchaseDate": iso(s.purchase_date), "openedDate": iso(s.opened_date),
        "expiryDate": iso(s.expiry_date), "expiryEstimated": s.expiry_estimated,
        "bestBy": iso(getattr(s, "best_by", None)), "useBy": iso(getattr(s, "use_by", None)),
        "expiryBasis": getattr(s, "expiry_basis", "") or "",
        "expiryConfidence": getattr(s, "expiry_confidence", None),
        "expiryExplain": expiry_explain(s),
        "daysToExpiry": _days_to_expiry(s.expiry_date),
        "expiryStatus": expiry_status(s.expiry_date),
        # Money: `cost`/`price` are the same lot price (float on the wire, Decimal in
        # DB); `unitPrice` = price / amount when both are known; `currency` is the code.
        "cost": money_out(s.cost), "price": money_out(s.cost),
        # unitPrice divides by the ORIGINAL purchased amount (the acquisition
        # lot), not the remaining quantity — else it inflates as the lot is
        # consumed. Falls back to the remaining quantity for lots with no
        # acquisition record.
        "unitPrice": money_out(_unit_price(
            s.cost, _original_qty(s) if _numeric_kind(s) else None)),
        "currency": getattr(s, "currency", "") or "",
        "source": s.source, "lotCode": s.lot_code,
        "finished": s.finished, "notes": s.notes, "attrs": s.attrs or {},
        "acquisitionLotId": getattr(s, "acquisition_lot_id", None),
        "acquisition": acquisition_out(s.acquisition_lot)
        if getattr(s, "acquisition_lot", None) else None,
        "createdAt": iso(s.created_at),
    }


def acquisition_out(a):
    """The batch a position came from — its purchase/production facts + lineage."""
    return {
        "id": a.id, "source": a.source, "acquiredAt": iso(a.acquired_at),
        "originalQuantity": a.original_quantity, "unit": a.unit,
        "cost": money_out(a.cost), "currency": a.currency, "lotCode": a.lot_code,
        "provenance": a.provenance, "derivedFrom": a.derived_from or {},
    }


def shopping_out(i):
    return {
        "id": i.id, "name": i.name, "quantity": i.quantity, "unit": i.unit,
        "note": i.note, "status": i.status, "source": i.source,
        "productId": i.product_id, "createdAt": iso(i.created_at),
    }
