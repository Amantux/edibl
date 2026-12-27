"""Look a food up: a proposal for a person to check. See services/food_lookup.py."""
import os
from contextlib import contextmanager

from flask import Blueprint, abort, current_app, jsonify, request

from ..auth import current_group, login_required
from ..extensions import db, limiter
from ..models import Product

bp = Blueprint("food_lookup", __name__)

_FIELDS = ("name", "brand", "barcode")


@contextmanager
def _only_one():
    """One lookup at a time on this server; yields False when one is running. A lookup
    can hold a gunicorn worker for over a minute, and there are only two."""
    import fcntl
    free, f = True, None
    try:
        f = open(os.path.join(current_app.config["DATA_DIR"], ".food-lookup.lock"), "w")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        free = False
    except OSError as exc:      # some network mounts have no locks: go without
        current_app.logger.warning("food lookup: no file lock (%s)", type(exc).__name__)
    try:
        yield free
    finally:
        if f:
            f.close()


def _household():
    return f"food-lookup:{current_group().id}"


@bp.post("/products/lookup")
@login_required
# Per household, not per address: behind Home Assistant everyone shares one address,
# and each lookup can cost the household money. Inside login_required, which is what
# knows the household.
@limiter.limit("6/minute;60/day", key_func=_household)
def lookup():
    """Body: {productId?, name?, brand?, barcode?, image?, web?, describe?}.

    With a ``productId`` its saved fields are the starting point and any field sent
    replaces them. ``image`` is a base64 JPEG or PNG of the label. The web is
    searched only with ``web: true``, and the AI provider writes a description only with
    ``describe: true``: both cost money. Nothing is saved; docs/food-lookup.md has the
    response shape."""
    from ..services import food_lookup

    try:
        data = request.get_json(silent=True)
    except RecursionError:
        return jsonify({"error": "the request is nested too deeply"}), 400
    if not isinstance(data, dict):
        return jsonify({"error": "a JSON object is required"}), 422
    if any(not isinstance(data.get(k, ""), (str, type(None))) for k in (*_FIELDS, "productId", "image")):
        return jsonify({"error": "name, brand, barcode, productId and image must be text"}), 422
    product = None
    if data.get("productId"):
        product = (db.session.get(Product, data["productId"])
                   if data["productId"].isascii() and "\0" not in data["productId"] else None)
        if product is None or product.group_id != current_group().id:
            abort(404)
    fields = {k: data[k] if data.get(k) is not None else getattr(product, k, "")
              for k in _FIELDS}
    if not (fields["name"].strip() or fields["barcode"].strip()):
        return jsonify({"error": "a name or a barcode is required"}), 422
    with _only_one() as free:
        if not free:
            return jsonify({"error": "Another food is being looked up. Try again in a "
                                     "minute."}), 429
        try:
            image = food_lookup.clean_image(data["image"]) if data.get("image") else None
        except food_lookup.BadImage as exc:
            return jsonify({"error": str(exc)}), 422
        return jsonify(food_lookup.lookup(current_group().id, fields, product=product,
                                          image=image, web=data.get("web") is True,
                                          describe=data.get("describe") is True))
