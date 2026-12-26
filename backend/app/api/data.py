"""Portable export / import of a household's inventory.

Home Assistant already snapshots the add-on's /data (the whole SQLite DB), so this
is for *portability*: a human-readable JSON snapshot you can keep or move between
instances, plus a stock CSV. Import is **additive** (creates what's missing by
name) — it never deletes, so it can't clobber existing data.
"""
import csv
import io
from datetime import datetime

from flask import Blueprint, request, jsonify, Response
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import (FoodItemWeight, Group, Location, OwnFood, Product, ShoppingItem, StockLot, utcnow)
from ..services import (barcode_memory, food_names, food_reference, item_weights,
                        own_foods)
from ..services.barcode import BadBarcode, clean
from ..services.stock_loading import product_load_opts
from ..auth import (login_required, owner_required, instance_admin_required,
                    current_group)
from ..schemas.serializers import (product_out, location_out, stock_out,
                                    shopping_out, iso)

bp = Blueprint("data", __name__)


def _parse_dt(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "").replace("+00:00", ""))
    except ValueError:
        return None


@bp.get("/export")
@login_required
def export():
    """Full JSON snapshot of this household's inventory."""
    gid = current_group().id
    q = lambda m: db.session.query(m).filter_by(group_id=gid)  # noqa: E731
    weights: dict[str, list] = {}
    for r in q(FoodItemWeight).order_by(FoodItemWeight.item).all():
        weights.setdefault(r.food_key, []).append(r)
    return jsonify({
        "edibl": "1",
        "exportedAt": iso(utcnow()),
        "group": current_group().name,
        "locations": [location_out(loc, with_counts=False) for loc in q(Location).all()],
        "ownFoods": [own_foods.out(f, weights.get(f.food_key, [])) for f in q(OwnFood)
                     .options(selectinload(OwnFood.measures)).all()],
        # Of listed foods; an own food carries its own.
        "itemWeights": [{"foodKey": key, **item_weights.out(r)}
                        for key, rows in weights.items() if not own_foods.is_own(key)
                        for r in rows],
        "foodNames": [{"foodKey": n.food_key, "name": n.name} for n in food_names.all_for(gid)],
        "products": [product_out(p) for p in
                     q(Product).options(*product_load_opts()).all()],
        "stock": [stock_out(s) for s in q(StockLot).filter_by(finished=False)
                  .options(selectinload(StockLot.product).options(*product_load_opts()),
                           selectinload(StockLot.location)).all()],
        "shopping": [shopping_out(i) for i in q(ShoppingItem).all()],
    })


@bp.get("/export/backup.db")
@instance_admin_required
def backup_db():
    """A consistent, whole-database SQLite backup file (all households) — a real
    point-in-time copy taken with SQLite's online backup API, safe even while the
    app is writing (unlike copying the file). Owner-only. Non-SQLite → 400."""
    import sqlite3
    import tempfile
    engine = db.engine
    if engine.dialect.name != "sqlite":
        return jsonify({"error": "backup.db is only available on SQLite"}), 400
    src_path = engine.url.database
    if not src_path:
        return jsonify({"error": "no database file"}), 400
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(tmp.name)
    try:
        with dst:
            src.backup(dst)   # online backup — consistent snapshot
    finally:
        src.close()
        dst.close()
    import os
    with open(tmp.name, "rb") as f:
        data = f.read()
    os.unlink(tmp.name)
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    return Response(data, mimetype="application/x-sqlite3", headers={
        "Content-Disposition": f'attachment; filename="edibl-backup-{stamp}.db"'})


@bp.get("/export/stock.csv")
@login_required
def export_csv():
    """Active stock as CSV (spreadsheet-friendly)."""
    gid = current_group().id
    lots = (db.session.query(StockLot).filter_by(group_id=gid, finished=False)
            .options(selectinload(StockLot.product),
                     selectinload(StockLot.location)).all())
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["product", "group", "category", "quantity", "unit", "storage",
                "freshness", "location", "purchased", "expires", "source"])
    for s in lots:
        p = s.product
        w.writerow([
            p.name if p else "", (p.family if p else "") or "",
            p.category if p else "", s.quantity, s.unit, s.storage_method,
            s.state or "", s.location.name if s.location else "",
            iso(s.purchase_date) or "", iso(s.expiry_date) or "", s.source or "",
        ])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=edibl-stock.csv"})


NO_NAME = "It has no name."


def _food_key(product) -> str:
    identity = product.get("foodIdentity")
    key = identity.get("foodKey") if isinstance(identity, dict) else None
    return key if isinstance(key, str) else ""


@bp.post("/import")
@owner_required
def data_import():
    """Additive restore from an /export JSON snapshot. Creates locations, products,
    stock lots, and shopping items that don't already exist (matched by name).
    Never deletes — safe to run against a populated instance. `skipped` names what
    could not be read, with the reason; what is there already is not in it."""
    gid = current_group().id
    data = request.get_json(force=True) or {}
    counts = {"locations": 0, "ownFoods": 0, "products": 0, "stock": 0, "shopping": 0}

    skipped = []

    def skip(kind, name, reason):
        name = name.strip()[:120] if isinstance(name, str) else ""
        skipped.append({"kind": kind, "name": name, "reason": str(reason)})

    loc_by_name = {loc.name: loc for loc in
                   db.session.query(Location).filter_by(group_id=gid).all()}
    for lo in data.get("locations", []):
        name = (lo.get("name") or "").strip()
        if not name:
            skip("location", "", NO_NAME)
        if not name or name in loc_by_name:
            continue
        loc = Location(name=name, kind=lo.get("kind") or "other",
                       notes=lo.get("notes") or "", group_id=gid)
        db.session.add(loc)
        db.session.flush()
        loc_by_name[name] = loc
        counts["locations"] += 1

    # Keys are new here (a key belongs to one household), so remember which food each
    # exported one became. The file is input like any other: checked the same way.
    own_key = {}
    # Every limit is checked before anything is written, so no Invalid comes after a write
    # and the savepoints below have nothing to undo today. They stay so that a check added
    # later cannot leave half an entry behind.
    # The update changes nothing. SQLite commits a savepoint that opens the transaction, and
    # an import that fails further on has to leave nothing behind.
    db.session.query(Group).filter_by(id=gid).update({"id": gid}, synchronize_session=False)
    entries = data.get("ownFoods")
    for entry in entries if isinstance(entries, list) else []:
        try:
            values = own_foods.clean(entry, imported=True)
            with db.session.begin_nested():      # one bad entry takes only itself along
                food = own_foods.add(gid, values)
            counts["ownFoods"] += 1
        except own_foods.Duplicate as e:
            food = e.food
        except own_foods.Invalid as e:
            skip("ownFood", entry.get("name") if isinstance(entry, dict) else "", e)
            continue
        if own_foods.is_own(entry.get("foodKey")):
            own_key[entry["foodKey"]] = food.food_key

    entries = data.get("itemWeights")
    for entry in entries if isinstance(entries, list) else []:
        key = entry.get("foodKey") if isinstance(entry, dict) else None
        key = key.strip() if isinstance(key, str) else ""
        item = entry.get("item") if isinstance(entry, dict) else ""
        if not 0 < len(key) <= 128 or own_foods.is_own(key):
            skip("itemWeight", item, "It does not say which food it is for.")
            continue
        try:
            there = {r.item_key for r in item_weights.of(gid, key)}
            changes = [c for c in item_weights.clean([entry], imported=True)
                       if c["weight"] and c["item_key"] not in there]
            with db.session.begin_nested():
                item_weights.apply(gid, key, changes)
        except own_foods.Invalid as e:
            skip("itemWeight", item, e)

    entries = data.get("foodNames")
    for entry in entries if isinstance(entries, list) else []:
        entry = entry if isinstance(entry, dict) else {}
        key, name = entry.get("foodKey"), entry.get("name")
        key = key.strip() if isinstance(key, str) else ""
        key = own_key.get(key, "" if own_foods.is_own(key) else key)
        try:
            if not 0 < len(key) <= 128 or not (own_foods.is_own(key)
                                               or food_reference.food_name(key)):
                raise own_foods.Invalid("It does not say which food it is for.")
            with db.session.begin_nested():
                food_names.add(gid, key, name)
        except (own_foods.Invalid, food_names.Taken) as e:
            skip("foodName", name, e)
        except food_reference.ReferenceUnavailable:
            skip("foodName", name, "The list of foods isn\u2019t loaded, so it can\u2019t be checked.")

    left_out = {}                       # product name -> why
    prod_by_name = {p.name: p for p in
                    db.session.query(Product).filter_by(group_id=gid).all()}

    def _product(name, src):
        name = (name or "").strip()
        if not name:
            return None
        p = prod_by_name.get(name)
        if not p:
            try:
                code = clean(src.get("barcode"))
                other = code and db.session.query(Product).filter_by(
                    group_id=gid, barcode=code).first()
                if other:
                    left_out[name] = f"“{other.name}” already has this barcode."
            except BadBarcode as e:
                left_out[name] = str(e)
            if name in left_out:
                return None
            p = Product(name=name, category=(src.get("category") or "other"),
                        family=src.get("family") or "", brand=src.get("brand") or "",
                        barcode=code,
                        default_unit=src.get("defaultUnit") or "count",
                        shelf_life_days=src.get("shelfLifeDays"),
                        food_key=own_key.get(_food_key(src), ""),
                        notes=src.get("notes") or "", group_id=gid)
            try:
                for column, value in item_weights.clean_pack(
                        src.get("packWeight") or {}).items():
                    setattr(p, column, value)
            except (own_foods.Invalid, AttributeError) as e:
                # An unreadable weight is no reason to lose the product.
                skip("packWeight", name, e if isinstance(e, own_foods.Invalid)
                     else "The weight could not be read.")
            db.session.add(p)
            db.session.flush()
            barcode_memory.recall(p, p.barcode)
            prod_by_name[name] = p
            counts["products"] += 1
        return p

    for pr in data.get("products", []):
        if _product(pr.get("name"), pr) is None:
            name = (pr.get("name") or "").strip()
            skip("product", name, left_out.get(name, NO_NAME))

    for st in data.get("stock", []):
        prod = st.get("product") or {}
        name = (prod.get("name") or "").strip()
        p = _product(name, prod)
        if not p:
            skip("stock", name, left_out.get(name, NO_NAME))
            continue
        loc = st.get("location") or {}
        loc_id = loc_by_name[loc["name"]].id if loc.get("name") in loc_by_name else None
        db.session.add(StockLot(
            product_id=p.id, location_id=loc_id,
            quantity=float(st.get("quantity") or 1), unit=st.get("unit") or "count",
            storage_method=st.get("storageMethod") or "refrigerated",
            state=st.get("freshness") or st.get("state") or "",
            purchase_date=_parse_dt(st.get("purchaseDate")),
            expiry_date=_parse_dt(st.get("expiryDate")),
            expiry_estimated=bool(st.get("expiryEstimated")),
            cost=st.get("cost"), source=st.get("source") or "",
            notes=st.get("notes") or "", attrs=st.get("attrs") or {}, group_id=gid))
        counts["stock"] += 1

    existing_shop = {(i.name, i.status) for i in
                     db.session.query(ShoppingItem).filter_by(group_id=gid).all()}
    for it in data.get("shopping", []):
        key = (it.get("name"), it.get("status", "needed"))
        if not it.get("name"):
            skip("shopping", "", NO_NAME)
        if not it.get("name") or key in existing_shop:
            continue
        db.session.add(ShoppingItem(
            name=it["name"], quantity=float(it.get("quantity") or 1),
            unit=it.get("unit") or "count", note=it.get("note") or "",
            status=it.get("status") or "needed", source=it.get("source") or "manual",
            group_id=gid))
        counts["shopping"] += 1

    db.session.commit()
    return jsonify({"imported": counts, "skipped": skipped})


@bp.post("/migrate/postgres")
@instance_admin_required
def migrate_postgres():
    """Copy the whole SQLite database into an EMPTY PostgreSQL target, then the
    operator sets database_url + restarts to run on it. Instance-admin only (spans
    every household); never touches
    the SQLite source."""
    from flask import current_app
    from ..services.db_copy import (DbCopyError, TargetNotEmpty,
                                    migrate_sqlite_to_postgres)

    source = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if not source.startswith("sqlite"):
        return jsonify({"error": "Edibl is already running on an external database."}), 400
    target = ((request.get_json(silent=True) or {}).get("targetUrl") or "").strip()
    if not target:
        return jsonify({"error": "targetUrl is required"}), 400
    try:
        report = migrate_sqlite_to_postgres(source, target)
    except TargetNotEmpty as e:
        return jsonify({"error": str(e)}), 409
    except DbCopyError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001 — surface connection/other failures to the user
        # Sanitize: a psycopg connection error echoes the DSN back, which carries
        # the target Postgres PASSWORD. Redact before it reaches the response.
        from ..services.sanitize import safe_upstream_detail
        return jsonify({"error": f"Migration failed: {safe_upstream_detail(e)}"}), 400
    report["next"] = ("Data copied. Set the add-on's database_url (or "
                      "EDIBL_DATABASE_URL) to this Postgres URL and restart Edibl.")
    return jsonify(report)
