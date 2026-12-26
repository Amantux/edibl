"""Whether a product counts as a food that was asked for (services.food_answers)."""
from flask import Blueprint, abort, jsonify, request

from ..auth import login_required
from ..services import food_answers
from .products import _body, _get

bp = Blueprint("food_answers", __name__)


@bp.get("/products/<product_id>/counts-as")
@login_required
def answers(product_id):
    p = _get(product_id)
    return jsonify({"state": food_answers.state(p), "answers": food_answers.out(p)})


@bp.put("/products/<product_id>/counts-as")
@login_required
def answer(product_id):
    """Body: {need, counts, state, accepted?}. `counts` has to be true or false: nothing
    left out or misspelt is a yes. 409 `differs` carries the sentence to put to the person;
    their second yes sends it back as `accepted`."""
    p = _get(product_id)
    data = _body()
    need, counts = data.get("need"), data.get("counts")
    if not isinstance(need, str) or not isinstance(counts, bool) \
            or not isinstance(data.get("state"), str):
        abort(400)
    try:
        return jsonify(food_answers.save(p, need, counts, seen=data["state"],
                                         accepted=data.get("accepted") or ""))
    except food_answers.Refused as e:
        return jsonify({"error": e.message, "code": e.code}), 400 if e.code == "invalid" else 409


@bp.delete("/products/<product_id>/counts-as")
@login_required
def forget(product_id):
    """?need=: ask again."""
    food_answers.forget(_get(product_id), request.args.get("need", ""))
    return "", 204
