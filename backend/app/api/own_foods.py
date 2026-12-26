"""Foods the household describes itself (services.own_foods has the rules)."""
from flask import Blueprint, abort, current_app, jsonify, request

from ..auth import current_group, login_required
from ..services import food_names, food_reference, item_weights, own_foods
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
    return jsonify({**own_foods.measure_options(),
                    # "Look it up" then sends a barcode to Open Food Facts, and says so.
                    "barcodeLookup": bool(current_app.config.get("BARCODE_LOOKUP"))})


@bp.get("/own-foods/<food_key>")
@login_required
def get_own_food(food_key):
    food = _get(food_key)
    return jsonify({**own_foods.out(food), "usedBy": own_foods.used_by(food)})


@bp.put("/own-foods/<food_key>")
@login_required
def edit_own_food(food_key):
    """Change what is sent of the name, the description and the cup measure ([] clears
    it). `items` holds changes only: an item that is not named keeps its weight."""
    food = _get(food_key)
    try:
        own_foods.edit(food, own_foods.clean(_body(), food))
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    except own_foods.Duplicate as e:
        return taken(e.food)
    except own_foods.Gone as e:
        return jsonify({"error": e.message}), 409
    return jsonify(own_foods.out(food))


def _any(food_key):
    """The key of a food in the list or of this household's own, or a 404."""
    food_key = food_key.strip()
    if len(food_key) > 128:             # the column; a lookup cuts a longer one off
        abort(404)
    if own_foods.is_own(food_key):
        _get(food_key)
    elif food_reference.food_name(food_key) is None:
        abort(404)
    return food_key


def _names(gid, food_key):
    return jsonify({"names": [food_names.out(n) for n in food_names.of(gid, food_key)]})


@bp.get("/foods/<food_key>/names")
@login_required
def get_names(food_key):
    """What else this household calls a food. `ideas`: names FoodCore has for it."""
    gid, food_key = current_group().id, _any(food_key)
    try:
        ideas = food_names.ideas(gid, food_key)
    except food_reference.ReferenceUnavailable:
        ideas = []
    return jsonify({**_names(gid, food_key).get_json(), "ideas": ideas})


@bp.post("/foods/<food_key>/names")
@login_required
def add_name(food_key):
    """Body: {name}. 409 when the name already means another food; `error` says which."""
    gid, food_key = current_group().id, _any(food_key)
    try:
        food_names.save(gid, food_key, _body().get("name"))
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    except food_names.Taken as e:
        return jsonify({"error": str(e)}), 409
    except own_foods.Gone as e:
        return jsonify({"error": e.message}), 409
    except food_reference.ReferenceUnavailable:
        return jsonify({"error": "The list of foods isn\u2019t loaded, so this name can\u2019t be "
                                 "checked. Try again later."}), 503
    return _names(gid, food_key), 201


@bp.delete("/foods/<food_key>/names/<name_id>")
@login_required
def remove_name(food_key, name_id):
    """Works without the list of foods, and for a food that is no longer in it."""
    gid = current_group().id
    food_names.remove(gid, food_key, name_id)
    return _names(gid, food_key)


@bp.put("/foods/<food_key>/item-weights")
@login_required
def set_item_weights(food_key):
    """What one clove or slice of a food weighs in this household, for any food in the
    list. Body: {items: [{item, weight, weightUnit, source?}]}: changes only, and a
    blank weight removes that one."""
    gid, food_key = current_group().id, _any(food_key)
    try:
        item_weights.save(gid, food_key, item_weights.clean(_body().get("items")))
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    except own_foods.Gone as e:
        return jsonify({"error": e.message}), 409
    return jsonify({"items": [item_weights.out(r) for r in item_weights.of(gid, food_key)]})


@bp.delete("/own-foods/<food_key>")
@login_required
def delete_own_food(food_key):
    """Two steps: without `?confirm=1` it only names the products that use the food.
    They are not deleted; they go back to having no food."""
    food = _get(food_key)
    products = own_foods.used_by(food)
    if request.args.get("confirm") != "1":
        return jsonify({"deleted": False, "usedBy": products})
    try:
        own_foods.delete(food)
    except own_foods.Gone as e:
        return jsonify({"error": e.message}), 409
    return jsonify({"deleted": True, "usedBy": products})
