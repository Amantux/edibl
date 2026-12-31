from flask import Blueprint, request, jsonify, abort, Response

from ..extensions import db
from ..models import (ShoppingItem, Product, StockLot, ConsumptionEvent, Reservation,
                      FoodConcept)
from ..auth import login_required, current_group, current_user
from ..schemas.serializers import shopping_out, reservation_out
from ..services import inventory, matching
from ..services.shopping import format_for_delivery
from ..utils import to_float
from .stock import _build_lot, _resolve_product

bp = Blueprint("shopping", __name__)


def _get(item_id):
    i = db.session.get(ShoppingItem, item_id)
    if not i or i.group_id != current_group().id:
        abort(404)
    return i


@bp.get("/shopping")
@login_required
def list_items():
    status = request.args.get("status", "needed")
    q = db.session.query(ShoppingItem).filter_by(group_id=current_group().id)
    if status != "all":
        q = q.filter(ShoppingItem.status == status)
    items = q.order_by(ShoppingItem.created_at.asc()).all()
    return jsonify([shopping_out(i) for i in items])


@bp.post("/shopping")
@login_required
def add():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name required"}), 422
    i = ShoppingItem(name=name, quantity=to_float(data.get("quantity"), 1),
                     unit=data.get("unit") or "count", note=data.get("note", ""),
                     source=data.get("source", "manual"),
                     product_id=data.get("productId"), group_id=current_group().id)
    db.session.add(i)
    db.session.commit()
    return jsonify(shopping_out(i)), 201


@bp.put("/shopping/<item_id>")
@login_required
def update(item_id):
    i = _get(item_id)
    data = request.get_json(force=True) or {}
    for k, attr in {"name": "name", "note": "note", "status": "status",
                    "unit": "unit"}.items():
        if k in data:
            setattr(i, attr, data[k])
    if "quantity" in data:
        i.quantity = float(data["quantity"])
    db.session.commit()
    return jsonify(shopping_out(i))


@bp.delete("/shopping/<item_id>")
@login_required
def delete(item_id):
    db.session.delete(_get(item_id))
    db.session.commit()
    return "", 204


# --------------------------------------------------------------------------- #
# Move purchased items into stock — one-tap "bought it" into tracked inventory
# --------------------------------------------------------------------------- #
def _move_product(item, gid):
    """Resolve the product a shopping item moves into stock as.

    Pinned cascade: (1) the item's own product_id, but only while that product
    still exists in the group; (2) an unambiguous name match —
    resolve_for_mutation sets .product only for unambiguous hits (ambiguity
    leaves .product None and fills .candidates, never a guess); (3) find-or-create
    by exact name through the receipt-intake path (group-scoped, SAVEPOINT-
    protected against races). StockLot.product_id is non-nullable, so the cascade
    must always end in a product; it returns None only for a nameless item.
    """
    if item.product_id:
        p = db.session.get(Product, item.product_id)
        if p is not None and p.group_id == gid:
            return p
    res = matching.resolve_for_mutation(gid, item.name, filing=True)
    if res.product is not None:
        return res.product
    return _resolve_product({"productName": item.name, "unit": item.unit})


@bp.post("/shopping/move-to-stock")
@login_required
def move_to_stock():
    """Move purchased list items into stock: each becomes a real, auto-placed,
    expiry-inferred StockLot attributed to this app, so list and stock can't
    silently diverge. Body is exactly {"item_ids": [...]} or {"all_purchased":
    true} (mutually exclusive). The deterministic idempotency key makes
    double-taps and re-moves replay the original add instead of duplicating
    lots; if the recorded lot was deleted (an undo), the redo rebuilds it."""
    data = request.get_json(silent=True) or {}
    has_ids, has_all = "item_ids" in data, "all_purchased" in data
    if has_ids == has_all:
        return jsonify({"error": "provide exactly one of item_ids or all_purchased"}), 400
    if has_all and not data["all_purchased"]:
        return jsonify({"error": "all_purchased must be true"}), 400

    gid = current_group().id
    if has_all:
        items = (db.session.query(ShoppingItem)
                 .filter_by(group_id=gid, status="purchased")
                 .order_by(ShoppingItem.created_at.asc()).all())
    else:
        ids = data["item_ids"]
        if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
            return jsonify({"error": "item_ids must be a list of item ids"}), 400
        # Validate the whole set up front: _get 404s on a missing or foreign id
        # before anything is moved, so a bad batch can never half-move.
        items = [_get(i) for i in ids]

    # Resolve every product before mutating anything — the cascade may create a
    # product by exact name, and a nameless item can never resolve (a lot without
    # a product is impossible: StockLot.product_id is non-nullable). Validate the
    # whole set first so a nameless item later in the batch cannot leave an
    # earlier item's product-creation side effect behind either.
    for item in items:
        if not (item.name or "").strip():
            return jsonify({"error": "item has no name to resolve a product from"}), 422
    resolved = [(item, _move_product(item, gid)) for item in items]

    moves = []
    for item, product in resolved:
        previous_status = item.status
        item.status = "purchased"
        item.product_id = product.id
        lot_data = {"quantity": item.quantity, "unit": item.unit,
                    "source": "shopping", "notes": item.note or None}
        lot = _build_lot(lot_data, product, gid)
        res = inventory.add_lot(lot, actor_user_id=current_user().id,
                                source_app="shopping", provenance="manual",
                                idempotency_key=f"shopping-move:{item.id}")
        # Stale replay: the ledger remembers the original add but its lot row was
        # deleted (a previous undo). Re-add under a stable event-suffixed key so
        # the redo is itself idempotent; the loop walks a chain of deleted lots
        # (undo, redo, undo, ...) to the first live one.
        while res.idempotent_replay and res.lot is None:
            lot = _build_lot(lot_data, product, gid)
            res = inventory.add_lot(lot, actor_user_id=current_user().id,
                                    source_app="shopping", provenance="manual",
                                    idempotency_key=f"shopping-move:{item.id}:{res.event.id}")
        moves.append({"itemId": item.id, "lotId": res.lot.id,
                      "previousStatus": previous_status,
                      "productName": product.name})
    db.session.commit()
    return jsonify({"moves": moves, "count": len(moves)})


@bp.post("/shopping/move-to-stock/undo")
@login_required
def undo_move_to_stock():
    """Undo a previous move: delete the lots it created and restore each item's
    previous status. Deliberately NOT the inventory engine's reversal path —
    `add` events are irreversible by design (REVERSIBLE_TYPES); undo instead
    deletes the lot rows directly (the same bare delete as DELETE /stock/<id>,
    no ledger event written) and puts the statuses back. The original add
    events stay in the append-only ledger. Body is {"moves": [{itemId, lotId,
    previousStatus}, ...]} — the exact entries the move response returned;
    extra fields are ignored. Every entry is a safe no-op: a missing or foreign
    item, a previousStatus outside the list whitelist, or a foreign lot skips
    the entry; a lot that is already gone still restores the status. Repeated
    or partial undoes never error."""
    data = request.get_json(silent=True) or {}
    moves = data.get("moves")
    if not isinstance(moves, list):
        return jsonify({"error": "moves must be a list"}), 400

    gid = current_group().id
    undone = 0
    for entry in moves:
        if not isinstance(entry, dict):
            continue
        # Body-supplied ids are untrusted: only str/int are valid pk lookups
        # (None warns, other types raise); anything else counts as not found.
        item_id = entry.get("itemId")
        item = (db.session.get(ShoppingItem, item_id)
                if isinstance(item_id, (str, int)) else None)
        if item is None or item.group_id != gid:
            continue
        previous = entry.get("previousStatus")
        if previous not in ("needed", "purchased"):
            continue  # never write an arbitrary status string
        lot_id = entry.get("lotId")
        lot = (db.session.get(StockLot, lot_id)
               if isinstance(lot_id, (str, int)) else None)
        if lot is not None:
            if lot.group_id != gid:
                continue  # foreign lot: skip the entry entirely
            db.session.delete(lot)  # bare delete, like DELETE /stock/<id>
        # A lot that is already gone (deleted separately, or a previous undo)
        # does not block the restore.
        item.status = previous
        undone += 1
    db.session.commit()
    return jsonify({"undone": undone})


@bp.get("/shopping/export")
@login_required
def export():
    """Paste-friendly list for Uber Eats / Instacart / a grocery app.
    ?format=text (default) → plain text; else JSON with a `text` field."""
    items = (db.session.query(ShoppingItem)
             .filter_by(group_id=current_group().id, status="needed")
             .order_by(ShoppingItem.created_at.asc()).all())
    text = format_for_delivery(items)
    if request.args.get("format") == "json":
        return jsonify({"text": text, "count": len(items)})
    return Response(text, mimetype="text/plain")


@bp.post("/shopping/suggest")
@login_required
def suggest():
    """Auto-add items you've run out of: products with consumption history but no
    remaining active stock. Skips anything already on the list."""
    gid = current_group().id
    on_list = {i.product_id for i in db.session.query(ShoppingItem)
               .filter_by(group_id=gid, status="needed").all() if i.product_id}
    consumed_pids = {e.product_id for e in db.session.query(ConsumptionEvent)
                     .filter_by(group_id=gid).all() if e.product_id}
    added = []
    for pid in consumed_pids:
        if pid in on_list:
            continue
        remaining = sum(s.quantity for s in db.session.query(StockLot)
                        .filter_by(group_id=gid, product_id=pid, finished=False).all())
        if remaining > 0:
            continue
        p = db.session.get(Product, pid)
        if not p:
            continue
        i = ShoppingItem(name=p.name, quantity=1, unit=p.default_unit,
                         source="low_stock", product_id=pid, group_id=gid)
        db.session.add(i)
        added.append(i)
    db.session.commit()
    return jsonify({"added": len(added), "items": [shopping_out(i) for i in added]})


# --------------------------------------------------------------------------- #
# Reservations — earmark stock for a planned meal (not free for reorder)
# --------------------------------------------------------------------------- #
@bp.get("/reservations")
@login_required
def list_reservations():
    rs = (db.session.query(Reservation).filter_by(group_id=current_group().id)
          .order_by(Reservation.created_at.asc()).all())
    return jsonify({"items": [reservation_out(r) for r in rs], "total": len(rs)})


@bp.post("/reservations")
@login_required
def add_reservation():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    pid = data.get("productId")
    if not name and not pid:
        return jsonify({"error": "productId or name required"}), 422
    if pid:
        p = db.session.get(Product, pid)
        if not p or p.group_id != current_group().id:
            return jsonify({"error": "unknown product"}), 404
        name = name or p.name
    concept_id = data.get("conceptId") or None
    if concept_id is not None:
        # Group-scoped FK: reject another household's concept (IDOR), matching the
        # guard on products; otherwise a reader joining Reservation.concept leaks it.
        c = db.session.get(FoodConcept, concept_id)
        if c is None or c.group_id != current_group().id:
            return jsonify({"error": "unknown concept"}), 404
    r = Reservation(product_id=pid, concept_id=concept_id, name=name,
                    quantity=to_float(data.get("quantity"), 1),
                    unit=data.get("unit") or "count", meal=data.get("meal", ""),
                    source_ref=data.get("sourceRef", ""), group_id=current_group().id)
    db.session.add(r)
    db.session.commit()
    return jsonify(reservation_out(r)), 201


@bp.delete("/reservations/<res_id>")
@login_required
def delete_reservation(res_id):
    r = db.session.get(Reservation, res_id)
    if not r or r.group_id != current_group().id:
        abort(404)
    db.session.delete(r)
    db.session.commit()
    return "", 204


# --------------------------------------------------------------------------- #
# Reorder suggestions — policy + reservation aware (uncertainty honest)
# --------------------------------------------------------------------------- #
@bp.get("/shopping/reorder")
@login_required
def reorder():
    """Suggest what to buy from per-product replenishment policies, accounting for
    reserved stock and unknown/estimated amounts. Does NOT auto-add — returns the
    ranked suggestions so the user (or a follow-up POST /shopping) decides."""
    from ..services.reorder import reorder_suggestions
    suggestions = reorder_suggestions(current_group().id)
    return jsonify({"suggestions": suggestions, "count": len(suggestions)})
