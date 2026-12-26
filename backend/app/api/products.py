import json

from flask import Blueprint, request, jsonify, abort

from ..extensions import db, limiter
from ..utils import to_int
from ..models import (Product, StockLot, FoodConcept, ITEM_TYPES, CATEGORIES, UNITS,
                      FRESHNESS_LEVELS, STORAGE_METHODS)
from ..auth import login_required, owner_required, current_group
from ..schemas.serializers import product_out, concept_out
from ..services import food_identity as food_identity_writes
from ..services import allergens, barcode_memory, food_names, own_foods
from ..services.barcode import BadBarcode, clean, in_shop
from ..services.estimation import product_insights
from ..services.stock_loading import product_load_opts

bp = Blueprint("products", __name__)


def _get(product_id):
    p = db.session.get(Product, product_id)
    if not p or p.group_id != current_group().id:
        abort(404)
    return p


@bp.app_errorhandler(BadBarcode)
def _bad_barcode(e):
    return jsonify({"error": str(e)}), 400


def _barcode_taken(data, but=None):
    """A 409 that names the product here that already has the barcode in `data`, or None.
    Leaves the barcode in `data` as it is stored."""
    if data.get("barcode") is not None:
        data["barcode"] = clean(data["barcode"])
    code = data.get("barcode")
    other = code and (db.session.query(Product).filter_by(
        group_id=current_group().id, barcode=code).filter(Product.id != but).first())
    return (jsonify({"error": f"“{other.name}” already has this barcode.",
                     "product": {"id": other.id, "name": other.name}}), 409) if other else None


def _apply(p, data):
    for k, attr in {"name": "name", "brand": "brand", "barcode": "barcode",
                    "notes": "notes"}.items():
        if k in data and data[k] is not None:
            setattr(p, attr, data[k])
    # Category and the display group are free-form / user-driven.
    if data.get("category"):
        p.category = str(data["category"]).strip()
    if "family" in data or "group" in data:
        p.family = str(data.get("family") or data.get("group") or "").strip()
    if "defaultUnit" in data and data["defaultUnit"]:
        p.default_unit = data["defaultUnit"]
    if "trackingMode" in data:
        from ..models import TRACKING_MODES
        tm = (data.get("trackingMode") or "").strip().lower()
        p.tracking_mode = tm if tm in TRACKING_MODES else ""
    if "itemType" in data:
        it = (data.get("itemType") or "food").strip().lower()
        p.item_type = it if it in ITEM_TYPES else "food"
    if "conceptId" in data:
        cid = data["conceptId"] or None
        if cid is not None:
            # A concept is group-scoped; without this check the FK would accept
            # another household's concept id and product_out would then leak its
            # canonicalName cross-tenant (IDOR via an unvalidated write).
            c = db.session.get(FoodConcept, cid)
            if c is None or c.group_id != current_group().id:
                abort(404)
        p.concept_id = cid
    for k, attr in {"minQuantity": "min_quantity", "targetQuantity": "target_quantity",
                    "reorderThreshold": "reorder_threshold"}.items():
        if k in data:
            setattr(p, attr, data[k] if data[k] is not None else None)
    if "staple" in data:
        p.staple = bool(data["staple"])
    if "doNotSuggest" in data:
        p.do_not_suggest = bool(data["doNotSuggest"])
    if "shelfLifeDays" in data:
        p.shelf_life_days = data["shelfLifeDays"] or None


@bp.get("/products")
@login_required
def list_products():
    q = db.session.query(Product).filter_by(group_id=current_group().id)
    search = request.args.get("q")
    if search:
        like = f"%{search}%"
        called = {r.food_key for r in food_names.typed(
            food_names.all_for(current_group().id), search)}
        q = q.filter(db.or_(Product.name.ilike(like), Product.brand.ilike(like),
                            Product.barcode.ilike(like), Product.search_text.ilike(like),
                            Product.food_key.in_(called)))
    if request.args.get("category"):
        q = q.filter(Product.category == request.args["category"])
    rows = q.options(*product_load_opts()).order_by(Product.name.asc()).all()
    # Prefill fuel: each product's most-recent lot price (one extra query, not N).
    from ..schemas.serializers import money_out
    last_price = {}
    for s in (db.session.query(StockLot)
              .filter(StockLot.group_id == current_group().id, StockLot.cost.isnot(None))
              .order_by(StockLot.purchase_date.is_(None).asc(),
                        StockLot.purchase_date.asc(), StockLot.created_at.asc()).all()):
        last_price[s.product_id] = s.cost   # later rows overwrite → last wins
    out = []
    for p in rows:
        d = product_out(p)
        d["lastPrice"] = money_out(last_price.get(p.id))
        out.append(d)
    return jsonify(out)


@bp.get("/products/suggestions")
@login_required
def suggestions():
    """Autocomplete fuel: seed suggestions merged with the values this household
    actually uses — for categories, units, groups (families), freshness, product
    names, and storage methods. Everything is free-form; these just help typing."""
    gid = current_group().id
    products = db.session.query(Product).filter_by(group_id=gid).all()
    lots = db.session.query(StockLot).filter_by(group_id=gid).all()

    def merged(seed, used):
        seen, out = set(), []
        for v in list(seed) + sorted(used):
            v = (v or "").strip()
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    return jsonify({
        "categories": merged(CATEGORIES, {p.category for p in products}),
        "units": merged(UNITS, {p.default_unit for p in products} | {s.unit for s in lots}),
        "families": merged([], {p.family for p in products if p.family}),
        "freshness": merged(FRESHNESS_LEVELS, {s.state for s in lots if s.state}),
        "storageMethods": merged(STORAGE_METHODS, {s.storage_method for s in lots}),
        "names": sorted({p.name for p in products}),
    })


@bp.get("/products/<product_id>")
@login_required
def get_product(product_id):
    """One product in full. The read half of a path that already had PUT and
    DELETE; `stock_out` carries a deliberately lean product summary, so this is
    how a detail view gets the fields it leaves out — the allergen block in
    particular, which is ~1.6 kB and has no business riding on every lot in the
    stock list to serve a panel the user opens one at a time."""
    return jsonify(product_out(_get(product_id)))


@bp.get("/products/<product_id>/insights")
@login_required
def insights(product_id):
    """Lifecycle insight for a product (waste rate, learned shelf life, suggestion)."""
    _get(product_id)
    return jsonify(product_insights(current_group().id, product_id))


@bp.get("/products/barcode/<code>")
@limiter.limit("60/minute")  # generous for fast scanning; bounds external lookups
@login_required
def by_barcode(code):
    """Resolve a scanned barcode. Known products return locally; unknown codes
    optionally fall back to the public Open Food Facts database (EDIBL_BARCODE_LOOKUP)
    so a scan can pre-fill name/brand/category for a new item.

    Another barcode of a known product is another pack, so its own label is looked up:
    `allergens` and `nutrition` are that label's, or null for "not read", never those of
    the first pack. `label` is what to send along when this pack is added."""
    code = clean(code)
    p = (db.session.query(Product)
         .filter_by(group_id=current_group().id, barcode=code).first())
    if p:
        return jsonify({"found": True, "product": product_out(p)})
    from ..services.barcode import lookup_barcode
    if p := barcode_memory.product_for(current_group().id, code):
        hit = lookup_barcode(code) or {}
        label = {k: hit.get(k) for k in ("packSize", "allergens", "nutrition")}
        return jsonify({"found": True, "otherBarcode": True, "label": label, "product": {
            **product_out(p), "nutrition": label["nutrition"] or None,
            "allergens": allergens.label_out(label["allergens"])
            or allergens.pack_out(p, code)}})
    out = {"found": False, "barcode": code, "shopMade": in_shop(code)}
    hit = lookup_barcode(code)
    kept = barcode_memory.waiting(current_group().id, code)
    if kept:
        # Looked up all the same: the label is read again, never remembered.
        row, out["remembered"] = kept
        hit = hit or {"name": row.name, "brand": row.brand, "barcode": code,
                      "source": "remembered"}
    if hit:
        out["suggestion"] = hit
    return jsonify(out)


@bp.get("/products/autocomplete")
@login_required
def autocomplete():
    """Server-side item-name autocomplete for the add form. Ranked via the matching
    service (exact/alias/family/substring), newest-relevant first. ?q=&limit=
    `called`: the products whose food the household also calls exactly `q`, to offer
    instead of adding a second one. Only offered: a person decides."""
    from ..services import matching
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"names": [], "called": []})
    limit = to_int(request.args.get("limit"), default=8, lo=1, hi=20)
    names, called = [], []
    for c in matching.match_products(current_group().id, q):
        if c.reasons == ["other name"] and c.score >= matching.SCORE_ALIAS:
            called.append(c.product.name)
        if c.product.name not in names:
            names.append(c.product.name)
        if len(names) >= limit:
            break
    return jsonify({"names": names, "called": called[:3]})


@bp.post("/products")
@login_required
def create():
    data = request.get_json(force=True) or {}
    if taken := _barcode_taken(data):
        return taken
    p = Product(name=data.get("name", ""), group_id=current_group().id)
    _apply(p, data)
    db.session.add(p)
    db.session.flush()
    barcode_memory.recall(p, p.barcode)
    db.session.commit()
    from ..services.core_items import safe_sync
    safe_sync(p.group_id, product_id=p.id)  # marking staple should list it if already low
    return jsonify(product_out(p)), 201


@bp.put("/products/<product_id>")
@login_required
def update(product_id):
    p = _get(product_id)
    data = request.get_json(force=True) or {}
    if taken := _barcode_taken(data, but=p.id):
        return taken
    was_staple, code = p.staple, p.barcode
    _apply(p, data)
    if p.barcode != code:
        allergens.keep_own_code(p, code)
        if code:
            p.nutrition = None          # of the other pack; read again, like its allergens
        p.allergen_source = ""
        barcode_memory.recall(p, p.barcode)
    db.session.commit()
    from ..services.core_items import retract_auto, safe_sync
    if was_staple and not p.staple:
        # Un-marked as a staple → clear any auto row it left on the list (sync only
        # looks at current staples, so it won't retract this one).
        retract_auto(p.group_id, p.id)
    safe_sync(p.group_id, product_id=p.id)  # staple/threshold change → refresh the list
    return jsonify(product_out(p))


@bp.delete("/products/<product_id>")
@login_required
def delete(product_id):
    p = _get(product_id)
    barcode_memory.keep(p)
    db.session.delete(p)
    db.session.commit()
    return "", 204


# --------------------------------------------------------------------------- #
# Food identity — the reference-dataset food this product IS (ADR-0005)
# --------------------------------------------------------------------------- #
# Deliberately its OWN endpoints rather than a field in `_apply`. Setting this
# is not an edit like a name or a note: it is the one input that lets a
# consumption path cross mass<->volume, so every future deduction for this
# product inherits it. It gets an explicit act, an explicit confirmation when
# the name is ambiguous, and an explicit way to undo — and it is never written
# as a side effect of saving an unrelated field.
#
# This is also why there is NO automatic resolution at product creation. A
# confident match at create time is still a match nobody looked at, made from
# free text that is often a brand line ("Tesco Finest Clear Honey"), and it
# would be stored on thousands of products at once where no one would ever see
# it. Resolution happens here, one product at a time, with a human present.
#
# A remembered barcode (services.barcode_memory) is not such a match: it puts back what a
# person here already answered about that very barcode, and says so.


@bp.put("/products/<product_id>/pack-weight")
@login_required
def set_pack_weight(product_id):
    """What one pack of this product weighs. Body: {unit, net?, drained?, weightUnit,
    found?}; without a weight it is cleared."""
    from ..services import item_weights
    p = _get(product_id)
    try:
        columns = item_weights.clean_pack(_body(), p)
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    for column, value in columns.items():
        setattr(p, column, value)
    barcode_memory.answered(p.id, barcode_memory.PACK)
    db.session.commit()
    return jsonify({"packWeight": item_weights.pack_out(p)})


@bp.post("/products/<product_id>/pack-weight/confirm")
@login_required
def confirm_pack_weight(product_id):
    """A person looked at a remembered pack weight and it fits, so stop asking."""
    from ..services import item_weights
    p = _get(product_id)
    barcode_memory.answered(p.id, barcode_memory.PACK)
    db.session.commit()
    return jsonify({"packWeight": item_weights.pack_out(p)})


@bp.get("/products/<product_id>/food-identity")
@login_required
def food_identity(product_id):
    """This product's stored food identity and whether it still resolves.

    `status` is the user-visible part and the reason this endpoint exists:
    * `none`    — nothing stored (the default; conversions refuse as before)
    * `current` — resolves in the loaded dataset; `food` names it
    * `stale`   — chosen against a different dataset snapshot than the one
                  loaded now, so it is NOT used for conversion until re-confirmed
    * `unknown` — the dataset no longer has this key (or no dataset is loaded)

    `stale`/`unknown` are not errors to hide. A stored identity that silently
    stopped meaning what it said is precisely the failure mode this feature has
    to be honest about, so it is reported rather than smoothed into `none`.

    `available` separates the two meanings of `unknown`: False says no dataset is
    loaded, so the choice is fine and just cannot be read right now. `dismissed`
    says a person answered "none of these". `?suggest=1` adds the foods the picker
    offers first.
    """
    from ..services import food_queue, food_reference, item_weights
    p = _get(product_id)
    stored_version = p.food_key_dataset_version or ""
    out = {
        "status": "unknown" if p.food_key else "none",
        "foodKey": p.food_key or "",
        "datasetVersion": stored_version if p.food_key else "",
        "food": None,
        "available": food_reference.is_available(),
        "dismissed": p.food_match_dismissed_at is not None,
        # Sent back as `expected` with an answer; see services.food_identity.
        "state": food_identity_writes.state(p),
        "packWeight": item_weights.pack_out(p),
        # Put back from an earlier answer about this barcode, and not looked at since.
        "remembered": barcode_memory.on(p),
        "barcode": p.barcode or "",
    }
    suggest = bool(request.args.get("suggest"))
    if suggest:
        out.update(food_queue.NO_SUGGESTIONS)
    try:
        own = own_foods.all_for(p.group_id)
        if own_foods.is_own(p.food_key):
            # Readable whatever the dataset does. Gone only if it was deleted.
            food = own_foods.get(p.group_id, p.food_key)
            out["food"] = food and {**own_foods.out(food), "otherNames": [
                food_names.out(n) for n in p.food_names]}
            out["status"] = "current" if food else "unknown"
        # All read before any is reported: half an answer would claim to be current
        # with no food to show.
        read = {} if own_foods.is_own(p.food_key) else {
            "food": food_reference.identity_for_key(p.food_key),
            "status": food_reference.identity_status(p.food_key, stored_version)}
        if read.get("food"):
            read["food"] = {**read["food"],
                            "otherNames": [food_names.out(n) for n in p.food_names],
                            "items": [item_weights.out(r) for r in p.item_weights],
                            "listedItems": item_weights.listed(p.food_key)}
        if suggest:
            read.update(food_queue.suggestions_for(
                p.name, p.brand, p.concept.canonical_name if p.concept else "",
                p.family, own, food_queue.called_here(p.group_id)))
            if not p.food_key:
                read = food_queue.with_before(
                    read, food_queue.chosen_before(p.group_id, own), p.name, p.brand)
        out.update(read)
    except food_reference.ReferenceUnavailable:
        out["available"] = False
    return jsonify(out)


EXPECTED_MAX = 512     # a real one is under 300 characters


def _parsed(text) -> object:
    """JSON a client sent, or a 400. Read here and not by `get_json(silent=True)`: that
    turns a truncated body into "no body", which would skip the `expected` check, and
    lets a deeply nested one through as a server error."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        abort(400)


def _body() -> dict:
    """This request's JSON object; {} when it has no body at all."""
    text = request.get_data()
    data = _parsed(text) if text.strip() else {}
    if not isinstance(data, dict):
        abort(400)
    return data


def _expected():
    """The state the person was looking at, if the client sent one (optional).

    DELETE sends it in the query string, as JSON: a proxy may drop a DELETE's body,
    and the check would then be skipped without anyone knowing.
    """
    if request.method == "DELETE":
        text = request.args.get("expected", "null")
        if len(text) > EXPECTED_MAX:
            abort(400)
        expected = _parsed(text)
    else:
        expected = _body().get("expected")
    if expected is not None and not food_identity_writes.valid_state(expected):
        abort(400)
    return expected


def _answered_already(p, tried=()):
    """409: someone answered since this card was drawn. `current` says what holds
    now, so a client retrying a save whose reply got lost can recognise its own.
    `yours`: the food it is now is the one a body in `tried` describes, "this" (the
    first, the one just sent) or "earlier"; None when somebody else described it."""
    food = own_foods.get(p.group_id, p.food_key)
    return jsonify({"error": "This product was already answered on another device, "
                             "so it was left as it is.",
                    "current": food_identity_writes.state(p),
                    # A food just added has a key the client has not seen yet.
                    "currentFood": own_foods.brief(food) if food else None,
                    "yours": next(("earlier" if i else "this" for i, body in enumerate(tried)
                                   if food and own_foods.is_described_by(food, body)),
                                  None)}), 409


@bp.put("/products/<product_id>/food-identity")
@login_required
def set_food_identity(product_id):
    """Set this product's food identity, from an explicit key or by resolving a name.

    Two bodies, one rule. `{"foodKey": "usda:168384"}` is a human's choice and is
    accepted if the dataset knows it. `{"resolveFrom": "honey"}` (or an empty
    body, which uses the product's name) asks for a CONFIDENT resolution and
    **persists nothing otherwise** — an ambiguous or unknown name comes back 409
    with candidates to choose from, leaving the product exactly as it was.

    That refusal is the point. foodcore declines to pick between raw and cooked
    rice because they differ by 17% per cup; storing either on a guess would
    bake that error into every later conversion invisibly, which is worse than
    having no identity at all. 409 + candidates is the same shape `consume`
    already uses for an ambiguous product, so the client has one pattern.
    """
    from ..services.food_reference import (ReferenceUnavailable, candidates,
                                           identity_for_key, is_available,
                                           resolve_identity)
    p = _get(product_id)
    data = _body()
    key = str(data.get("foodKey") or "").strip()

    not_loaded = {"error": "The list of foods isn\u2019t loaded, so nothing was saved."}
    if own_foods.is_own(key):
        food = own_foods.get(p.group_id, key)
        chosen = food and {**own_foods.brief(food), "datasetVersion": ""}
        if chosen is None:
            # The same words whether it never existed or is another household's.
            return jsonify({"error": "That food no longer exists."}), 400
    elif key and not is_available():
        return jsonify(not_loaded), 400
    elif key:
        try:
            chosen = identity_for_key(key)
        except ReferenceUnavailable:
            return jsonify(not_loaded), 400
        if chosen is None:
            # An explicit key that the dataset does not have is a bad request,
            # not a reason to go matching the name instead.
            return jsonify({"error": "That food key is not in the reference "
                                     "dataset."}), 400
    else:
        name = str(data.get("resolveFrom") or p.name or "").strip()
        chosen = resolve_identity(name)
        if chosen is None:
            return jsonify({
                "error": "That name does not identify one specific food, so "
                         "nothing was saved. Choose which food this product is.",
                "candidates": candidates(name),
                "confirmWith": "foodKey",
            }), 409

    token = food_identity_writes.choose(p, chosen, _expected())
    if token is None:
        return _answered_already(p)
    return jsonify({"status": "current", "foodKey": p.food_key,
                    "datasetVersion": p.food_key_dataset_version,
                    "food": chosen, "undo": token})


@bp.post("/products/<product_id>/food-identity/own")
@login_required
def add_own_food(product_id):
    """Add a food of the household's own AND match this product to it, or neither.

    Three different 409s, told apart by their key: `current` (the product was
    answered meanwhile), `existing` (the household has a food of that name) and
    `similar` (the dataset has one clear food of that name; send `anyway: true` to
    add it all the same). `earlier`: the bodies of attempts that got no reply.
    """
    p = _get(product_id)
    data = _body()
    try:
        values = own_foods.clean(data)
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    expected = _expected()
    earlier = data.get("earlier")
    tried = [data, *(earlier[:5] if isinstance(earlier, list) else [])]
    # First, so that a retry after a lost reply hears "answered", not "exists".
    if expected is not None and not food_identity_writes.holds(p, expected):
        return _answered_already(p, tried)
    from ..services import food_queue, food_reference
    if data.get("anyway") is not True:
        try:
            # The same rule as every suggestion: "Oat Milk" is not asked "Did you mean Milk?"
            found = food_queue.suggestions_for(values["name"], "", "", "")
        except food_reference.ReferenceUnavailable:
            found = food_queue.NO_SUGGESTIONS
        foods = found["suggestions"]
        # Typing "Milk" for "Oat Milk" must not lead to one tap on whole milk.
        if found["strong"] and food_queue.may_fit(p, foods[0]["name"]):
            same = own_foods.name_key(foods[0]["name"]) == own_foods.name_key(values["name"])
            return jsonify({"error": f"{foods[0]['name']} is already in the list. Use that one?"
                            if same else f"Did you mean {foods[0]['name']}?",
                            "similar": foods[0]}), 409
    try:
        food = own_foods.add_for(p, values)
    except own_foods.Invalid as e:
        return jsonify({"error": str(e)}), 400
    except own_foods.Duplicate as e:
        from .own_foods import taken
        return taken(e.food, p.name, food_queue.may_fit(p, e.food.name))
    added = own_foods.out(food)
    token = food_identity_writes.choose(p, {"foodKey": food.food_key}, expected)
    if token is None:
        return _answered_already(p, tried)
    return jsonify({"status": "current", "foodKey": added["foodKey"],
                    "datasetVersion": "", "food": added,
                    "undo": {**token, "added": True}}), 201


@bp.delete("/products/<product_id>/food-identity")
@login_required
def clear_food_identity(product_id):
    """Clear the stored identity — conversions go back to refusing across dimensions.

    Works with no dataset loaded: the recovery path for a wrong identity must not
    itself depend on the dataset that made it wrong. Refused (409) only when
    `?expected=` says the person was looking at an answer that has since changed.
    """
    p = _get(product_id)
    token = food_identity_writes.clear(p, _expected())
    if token is None:
        return _answered_already(p)
    return jsonify({"status": "none", "foodKey": "", "datasetVersion": "",
                    "food": None, "undo": token})


@bp.post("/products/<product_id>/food-identity/dismiss")
@login_required
def dismiss_food_identity(product_id):
    """"None of these": remember that no reference food fits, and stop asking."""
    p = _get(product_id)
    token = food_identity_writes.dismiss(p, _expected())
    if token is None:
        return _answered_already(p)
    return jsonify({"status": "none", "dismissed": True, "undo": token})


@bp.post("/products/<product_id>/food-identity/undo")
@login_required
def undo_food_identity(product_id):
    """Put back what a write replaced. The body is that write's `undo`, verbatim.

    409 when the product has changed since: undoing then would discard a newer
    choice, possibly somebody else's.
    """
    p = _get(product_id)
    done = food_identity_writes.undo(p, _body())
    if done is None:
        return jsonify({"error": "That is not something that can be undone."}), 400
    if not done:
        return jsonify({"error": "This product\u2019s food was changed again since, "
                                 "so it was left as it is.",
                        "current": food_identity_writes.state(p)}), 409
    return jsonify({"undone": True})


@bp.get("/products/food-queue")
@login_required
def food_queue_page():
    """Products that need a person to say what food they are, a page at a time.

    `limit=0` is the cheap count-only form the prompts use: it scans no names.
    `available: false` means no dataset is loaded, which is not an empty queue.
    """
    from ..services import food_queue
    return jsonify(food_queue.queue(
        current_group().id,
        limit=to_int(request.args.get("limit"), default=5, lo=0, hi=food_queue.PAGE_MAX),
        offset=to_int(request.args.get("offset"), default=0, lo=0, hi=1_000_000)))


@bp.get("/foods/search")
@login_required
def search_foods():
    """Foods for words a person typed: the household's own first, then the dataset's.
    `available` is about the dataset; own foods are found without it."""
    from ..services import food_reference
    text = request.args.get("q") or ""
    limit = to_int(request.args.get("limit"), default=food_reference.SEARCH_MAX,
                   lo=1, hi=food_reference.SEARCH_MAX)
    mine = own_foods.search(current_group().id, text, limit)
    try:
        called = food_names.search(current_group().id, text)
        items, more = food_reference.search(text, limit)
        available = food_reference.is_available()
    except food_reference.ReferenceUnavailable:
        called, items, more, available = [], [], False, False
    # The household's own words lead, and each food is there once.
    keys = {f["foodKey"] for f in mine}
    mine += [f for f in called if f["foodKey"] not in keys]
    keys |= {f["foodKey"] for f in mine}
    items = [f for f in items if f["foodKey"] not in keys]
    return jsonify({"available": available, "items": (mine + items)[:limit],
                    "more": more or len(mine) + len(items) > limit})


# --------------------------------------------------------------------------- #
# Food concepts — canonical ingredient identity (aliases, item_type, allergens)
# --------------------------------------------------------------------------- #
def _get_concept(concept_id):
    c = db.session.get(FoodConcept, concept_id)
    if not c or c.group_id != current_group().id:
        abort(404)
    return c


def _apply_concept(c, data):
    if data.get("canonicalName"):
        c.canonical_name = str(data["canonicalName"]).strip()
    if "aliases" in data and isinstance(data["aliases"], list):
        c.aliases = [str(a).strip() for a in data["aliases"] if str(a).strip()]
    if "allergens" in data and isinstance(data["allergens"], list):
        c.allergens = [str(a).strip().lower() for a in data["allergens"] if str(a).strip()]
    if "classification" in data:
        c.classification = str(data.get("classification") or "").strip()
    if "substitutionGroup" in data:
        c.substitution_group = str(data.get("substitutionGroup") or "").strip()
    if "itemType" in data:
        it = (data.get("itemType") or "food").strip().lower()
        c.item_type = it if it in ITEM_TYPES else "food"


@bp.get("/concepts")
@login_required
def list_concepts():
    concepts = (db.session.query(FoodConcept)
                .filter_by(group_id=current_group().id)
                .order_by(FoodConcept.canonical_name).all())
    return jsonify({"items": [concept_out(c) for c in concepts], "total": len(concepts)})


@bp.post("/concepts")
@login_required
def create_concept():
    data = request.get_json(force=True) or {}
    if not (data.get("canonicalName") or "").strip():
        return jsonify({"error": "canonicalName required"}), 422
    c = FoodConcept(canonical_name="", group_id=current_group().id)
    _apply_concept(c, data)
    db.session.add(c)
    db.session.commit()
    return jsonify(concept_out(c)), 201


@bp.put("/concepts/<concept_id>")
@login_required
def update_concept(concept_id):
    c = _get_concept(concept_id)
    _apply_concept(c, request.get_json(force=True) or {})
    db.session.commit()
    return jsonify(concept_out(c))


def _describe_fields(p):
    return {"name": p.name, "brand": p.brand, "category": p.category}


_SEARCH_TEXT_MAX = 600  # keep search_text bounded (LLM/web output is untrusted)
_BATCH_FETCH = 10
_BATCH_BUDGET_S = 60    # stay well under the gunicorn worker timeout (120s)


def _apply_description(p, result):
    text = result["description"]
    if result.get("keywords"):
        text = f"{text} {' '.join(result['keywords'])}"
    p.search_text = text.strip()[:_SEARCH_TEXT_MAX]


@bp.post("/products/<product_id>/describe")
@limiter.limit("20/minute")
@login_required
def describe_product(product_id):
    """Look the product up online (Ollama web search) and store a short searchable
    description. Returns it, or 4xx when unavailable."""
    from ..services import enrich

    p = _get(product_id)
    if not enrich.enabled():
        return jsonify({"error": "Web search isn't configured. Set an Ollama search "
                                 "key (EDIBL_OLLAMA_SEARCH_KEY)."}), 409
    result = enrich.describe(_describe_fields(p))
    if not result:
        return jsonify({"error": "Couldn't find a description for this product online."}), 422
    _apply_description(p, result)
    db.session.commit()
    return jsonify({"searchText": p.search_text, "description": result["description"],
                    "keywords": result.get("keywords", []),
                    "sources": result.get("sources", [])})


# Bulk enrichment moved to an async job (POST /jobs/enrich); see services/jobs.py.


@bp.post("/products/backfill-families")
@limiter.limit("6/hour")
@owner_required
def backfill_families():
    """Batch-derive a generic group (family) for products that don't have one, using
    the LLM classifier (heuristic fallback when no LLM). Owner-only; per-item commit
    so a worker-kill keeps progress; time-bounded; returns how many remain to resume."""
    import time

    from ..services import assistant

    missing = (db.session.query(Product)
               .filter(Product.group_id == current_group().id,
                       db.or_(Product.family.is_(None), Product.family == "")))
    products = missing.limit(_BATCH_FETCH).all()
    deadline = time.monotonic() + _BATCH_BUDGET_S
    done = 0
    for p in products:
        if time.monotonic() > deadline:
            break
        fam = (assistant.classify_food(p.name) or {}).get("family", "").strip()
        if fam and fam.lower() != (p.name or "").lower():
            p.family = fam
            db.session.commit()  # per item — partial progress survives a timeout
            done += 1
    return jsonify({"grouped": done, "scanned": len(products), "remaining": missing.count()})
