"""AI suggestion review queue: list pending categorize/cluster proposals, and
accept (apply), reject, or undo them. Accept/reject decisions become few-shot
examples for later tooling runs; an undo restores the before-image and feeds
back as a negative. Group-scoped."""
from flask import Blueprint, jsonify, request, abort
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import AiSuggestion, Product
from ..auth import login_required, current_group
from ..services.tooling import apply_suggestion, reject_suggestion, undo_suggestion

bp = Blueprint("suggestions", __name__)


def _member_names(ids, gid) -> dict:
    if not ids:
        return {}
    rows = (db.session.query(Product.id, Product.name)
            .filter(Product.group_id == gid, Product.id.in_(ids)).all())
    return {r[0]: r[1] for r in rows}


def _out(s, names=None) -> dict:
    d = {
        "id": s.id, "kind": s.kind, "status": s.status, "label": s.label,
        "confidence": s.confidence, "rationale": s.rationale,
        "createdAt": s.created_at.isoformat() if s.created_at else None,
    }
    if s.kind == "categorize":
        d["product"] = ({"id": s.product.id, "name": s.product.name,
                         "category": s.product.category} if s.product else None)
    else:
        ids = (s.payload or {}).get("itemIds", [])
        names = names if names is not None else _member_names(ids, s.group_id)
        d["members"] = [{"id": i, "name": names[i]} for i in ids if i in names]
    return d


def _get(sugg_id) -> AiSuggestion:
    s = db.session.get(AiSuggestion, sugg_id)
    if not s or s.group_id != current_group().id:
        abort(404)
    return s


@bp.get("/suggestions")
@login_required
def list_suggestions():
    gid = current_group().id
    q = (db.session.query(AiSuggestion)
         .options(selectinload(AiSuggestion.product))
         .filter(AiSuggestion.group_id == gid))
    kind = request.args.get("kind")
    if kind:
        q = q.filter(AiSuggestion.kind == kind)
    q = q.filter(AiSuggestion.status == request.args.get("status", "pending"))
    rows = q.order_by(AiSuggestion.created_at.desc()).limit(200).all()
    ids = [i for s in rows if s.kind == "cluster" for i in (s.payload or {}).get("itemIds", [])]
    names = _member_names(ids, gid)
    return jsonify({"items": [_out(s, names) for s in rows]})


@bp.get("/suggestions/count")
@login_required
def count_suggestions():
    """Pending-proposal count for the nav badge: both kinds, this group only."""
    count = (db.session.query(AiSuggestion)
             .filter(AiSuggestion.group_id == current_group().id,
                     AiSuggestion.status == "pending")
             .count())
    return jsonify({"count": count})


@bp.post("/suggestions/<sugg_id>/accept")
@login_required
def accept(sugg_id):
    s = _get(sugg_id)
    if s.status != "pending":
        return jsonify({"error": "already resolved"}), 409
    return jsonify(apply_suggestion(s))


@bp.post("/suggestions/<sugg_id>/reject")
@login_required
def reject(sugg_id):
    s = _get(sugg_id)
    if s.status != "pending":
        return jsonify({"error": "already resolved"}), 409
    reject_suggestion(s)
    return jsonify({"rejected": True})


@bp.post("/suggestions/<sugg_id>/undo")
@login_required
def undo(sugg_id):
    s = _get(sugg_id)
    force = bool((request.get_json(silent=True) or {}).get("force"))
    result = undo_suggestion(s, force=force)
    if "error" in result:
        return jsonify(result), 409
    return jsonify(result)
