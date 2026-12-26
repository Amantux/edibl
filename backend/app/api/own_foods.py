"""Foods the household describes itself (services.own_foods has the rules)."""
from flask import Blueprint, abort, jsonify, request

from ..auth import current_group, login_required
from ..services import own_foods
from .products import _body

bp = Blueprint("own_foods", __name__)


def _get(key):
    food = own_foods.get(current_group().id, key)
    if food is None:
        abort(404)
    return food


def taken(food, product_name="", fits=True):
    """409: the household already has a food of that name; offer that one, with a
    warning when the product's own names speak against it."""
    return jsonify({"error": f"You already have a food called {food.name}." if fits else
                    f"You already have a food called {food.name}, but it may not be what "
                    f"{product_name} is. Give this one another name.",
                    "existing": own_foods.brief(food), "mayNotFit": not fits}), 409


@bp.get("/own-foods/measures")
@login_required
def measure_options():
    """The form's choices: volumes, weights, and what similar foods weigh."""
    return jsonify(own_foods.measure_options())


@bp.get("/own-foods/<food_key>")
@login_required
def get_own_food(food_key):
    food = _get(food_key)
    return jsonify({**own_foods.out(food), "usedBy": own_foods.used_by(food)})


@bp.put("/own-foods/<food_key>")
@login_required
def edit_own_food(food_key):
    """Replace the name, description and measures; what is left out is cleared."""
    food = _get(food_key)
    try:
        own_foods.edit(food, own_foods.clean(_body(), food))
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    except own_foods.Duplicate as e:
        return taken(e.food)
    return jsonify(own_foods.out(food))


@bp.delete("/own-foods/<food_key>")
@login_required
def delete_own_food(food_key):
    """Two steps: without `?confirm=1` it only names the products that use the food.
    They are not deleted; they go back to having no food."""
    food = _get(food_key)
    products = own_foods.used_by(food)
    if request.args.get("confirm") != "1":
        return jsonify({"deleted": False, "usedBy": products})
    own_foods.delete(food)
    return jsonify({"deleted": True, "usedBy": products})
