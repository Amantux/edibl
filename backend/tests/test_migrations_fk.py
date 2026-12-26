"""SQLite rebuilds a table to change or drop a column, and this app enforces
foreign keys — so any batch_alter on an FK-REFERENCED table fails on a populated
database and leaves an _alembic_tmp corpse that wedges the next boot.

An EMPTY database migrates fine, which is why the rest of the suite missed it:
every test here seeds the referring rows first. Upgrades and downgrades both,
because the downgrades were fixed later and for the same reason.
"""

import os
import sqlite3
import subprocess
import sys

import pytest


# ---- shared harness ----

def _alembic(db, *args):
    env = dict(os.environ, EDIBL_DATABASE_URL=f"sqlite:///{db}")
    # sys.executable, not "python3": the subprocess must run under the SAME
    # interpreter as this test session (the one that has alembic installed).
    # A bare "python3" resolves via PATH and can land on a different
    # interpreter without alembic — the suite then fails on environment,
    # not on migrations.
    return subprocess.run([sys.executable, "-m", "alembic", *args],
                          capture_output=True, text=True, env=env,
                          cwd=os.path.dirname(os.path.dirname(__file__)))


def _insert(conn, table, values):
    row = dict(values)
    for _cid, name, ctype, notnull, default, _pk in conn.execute(
            f"PRAGMA table_info({table})"):
        if name in row or not notnull or default is not None:
            continue
        if name in ("created_at", "updated_at"):
            row[name] = "2026-01-01 00:00:00"
        elif any(t in (ctype or "").upper() for t in ("INT", "REAL", "FLOA", "NUM")):
            row[name] = 0
        else:
            row[name] = ""
    cols = ",".join(row)
    marks = ",".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))


def _seed_at_0007(tmp_path):
    db = str(tmp_path / "m.db")
    r = _alembic(db, "upgrade", "0007_dedupe_product_barcode")
    assert r.returncode == 0, r.stderr[-600:]
    c = sqlite3.connect(db)
    # Force the LEGACY shape: alembic-to-0007 builds cost from the CURRENT model
    # (already Numeric), so 0008's "already converted" guard would skip the
    # batch. A real pre-0008 install had cost as FLOAT — rebuild the column that
    # way (FK off in this local connection) so 0008 actually runs the batch.
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("ALTER TABLE acquisition_lots RENAME COLUMN cost TO _cost_old")
    c.execute("ALTER TABLE acquisition_lots ADD COLUMN cost FLOAT")
    c.execute("ALTER TABLE acquisition_lots DROP COLUMN _cost_old")
    c.execute("PRAGMA foreign_keys=ON")
    _insert(c, "groups", {"id": "g", "name": "G"})
    _insert(c, "products", {"id": "p", "group_id": "g", "name": "Rice"})
    _insert(c, "acquisition_lots", {"id": "al", "group_id": "g", "product_id": "p"})
    # a stock lot referencing the acquisition lot — the FK that breaks the rebuild
    _insert(c, "stock_lots", {"id": "sl", "group_id": "g", "product_id": "p",
                              "acquisition_lot_id": "al"})
    c.commit()
    c.close()
    return db


def test_0008_upgrade_succeeds_on_a_seeded_legacy_db(tmp_path):
    db = _seed_at_0007(tmp_path)
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, f"upgrade failed on seeded data:\n{r.stderr[-800:]}"
    c = sqlite3.connect(db)
    assert c.execute("SELECT COUNT(*) FROM stock_lots").fetchone()[0] == 1
    # no wedging temp table left behind
    tmp = c.execute("SELECT name FROM sqlite_master WHERE name LIKE "
                    "'_alembic_tmp_%'").fetchall()
    assert tmp == [], f"leftover temp table would wedge the next boot: {tmp}"
    c.close()


# ---- downgrades (0008 / 0009 / 0010) ----

def _seed_head(tmp_path):
    """A head DB with the inbound-FK rows that make each rebuild dangerous."""
    db = str(tmp_path / "d.db")
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    c = sqlite3.connect(db)
    _insert(c, "groups", {"id": "g", "name": "G"})
    _insert(c, "locations", {"id": "loc", "group_id": "g", "name": "Fridge"})
    _insert(c, "products", {"id": "p", "group_id": "g", "name": "Milk"})
    _insert(c, "acquisition_lots", {"id": "al", "group_id": "g", "product_id": "p"})
    # references products, locations AND acquisition_lots — the three referrers
    _insert(c, "stock_lots", {"id": "sl", "group_id": "g", "product_id": "p",
                              "location_id": "loc", "acquisition_lot_id": "al"})
    c.commit()
    c.close()
    return db


def _assert_clean(db, expect_stock=True):
    c = sqlite3.connect(db)
    if expect_stock:
        assert c.execute("SELECT COUNT(*) FROM stock_lots").fetchone()[0] == 1
    tmp = c.execute("SELECT name FROM sqlite_master WHERE name LIKE "
                    "'_alembic_tmp_%'").fetchall()
    c.close()
    assert tmp == [], f"leftover temp table wedges the next boot: {tmp}"


def test_downgrade_0010_drops_location_description_on_seeded_fk(tmp_path):
    db = _seed_head(tmp_path)
    r = _alembic(db, "downgrade", "0009_product_nutrition")   # runs 0010 down
    assert r.returncode == 0, f"0010 downgrade failed:\n{r.stderr[-800:]}"
    _assert_clean(db)


def test_downgrade_0009_drops_product_nutrition_on_seeded_fk(tmp_path):
    db = _seed_head(tmp_path)
    r = _alembic(db, "downgrade", "0008_lot_price_numeric")   # runs 0010+0009 down
    assert r.returncode == 0, f"0009 downgrade failed:\n{r.stderr[-800:]}"
    _assert_clean(db)


def test_downgrade_0008_rebuilds_acquisition_lots_on_seeded_fk(tmp_path):
    db = _seed_head(tmp_path)
    r = _alembic(db, "downgrade", "0007_dedupe_product_barcode")  # 0010+0009+0008
    assert r.returncode == 0, f"0008 downgrade failed:\n{r.stderr[-800:]}"
    _assert_clean(db)


# ---- downgrade 0015: drops ONLY the ledger table, and upgrade restores it --- #

def test_downgrade_0015_drops_only_ai_usage_daily(tmp_path):
    db = str(tmp_path / "u.db")
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    c = sqlite3.connect(db)
    _insert(c, "groups", {"id": "g", "name": "G"})
    _insert(c, "ai_usage_daily", {"id": "u", "group_id": "g", "day": "2026-12-10",
                                  "purpose": "chat", "provider": "openai",
                                  "model": "gpt-x", "calls": 2,
                                  "prompt_tokens": 10, "completion_tokens": 5})
    c.commit()
    c.close()
    r = _alembic(db, "downgrade", "0014_product_food_identity")  # runs 0015 down
    assert r.returncode == 0, f"0015 downgrade failed:\n{r.stderr[-800:]}"
    c = sqlite3.connect(db)
    tables = {row[0] for row in
              c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    assert "ai_usage_daily" not in tables                  # the ledger went away
    assert {"groups", "products", "stock_lots"} <= tables   # nothing else went with it
    # Re-upgrading recreates it cleanly (the guard now sees the table missing).
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    c = sqlite3.connect(db)
    tables = {row[0] for row in
              c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    assert "ai_usage_daily" in tables


# ---- 0016: one nullable column, up and down on a populated database ---- #

def test_0016_adds_and_removes_the_dismissal_and_keeps_the_products(tmp_path):
    db = _seed_head(tmp_path)

    def columns():
        c = sqlite3.connect(db)
        try:
            return {r[1] for r in c.execute("PRAGMA table_info(products)")}
        finally:
            c.close()

    assert "food_match_dismissed_at" in columns()
    r = _alembic(db, "downgrade", "0015_ai_usage_daily")
    assert r.returncode == 0, f"0016 downgrade failed:\n{r.stderr[-800:]}"
    _assert_clean(db)
    assert "food_match_dismissed_at" not in columns()
    assert "food_key" in columns()

    # A real 0015 install has no such column, so this is the upgrade path users take.
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    c = sqlite3.connect(db)
    assert c.execute("SELECT name, food_match_dismissed_at FROM products"
                     ).fetchall() == [("Milk", None)]
    c.close()


# ---- 0017: two tables, and the matches that point into them ---- #

def _assert_one_measure_per_item(c, food):
    """A clove and a bulb are two measures of one food; two cloves are not."""
    def add(i, item):
        _insert(c, "own_food_measures", {"id": i, "food_key": food, "kind": "item",
                                         "item": item, "weight": 5})
    add("clove", "clove")
    add("bulb", "bulb")
    with pytest.raises(sqlite3.IntegrityError):
        add("again", "clove")


def test_0017_downgrade_clears_own_matches_and_keeps_the_rest(tmp_path):
    db = _seed_head(tmp_path)
    c = sqlite3.connect(db)
    gid = c.execute("SELECT id FROM groups").fetchone()[0]
    _insert(c, "own_foods", {"food_key": "own:1", "name": "X", "name_key": "x",
                             "group_id": gid})
    _insert(c, "own_food_measures", {"id": "m", "food_key": "own:1", "weight": 250})
    _assert_one_measure_per_item(c, "own:1")
    c.execute("UPDATE products SET food_key='own:1'")
    _insert(c, "products", {"id": "honey", "name": "Honey", "group_id": gid,
                            "food_key": "usda:169640"})
    c.commit()
    c.close()

    r = _alembic(db, "downgrade", "0016_food_match_dismissed")
    assert r.returncode == 0, f"0017 downgrade failed:\n{r.stderr[-800:]}"
    _assert_clean(db)
    c = sqlite3.connect(db)
    tables = {t for t, in c.execute("SELECT name FROM sqlite_master")}
    assert not tables & {"own_foods", "own_food_measures"}
    assert dict(c.execute("SELECT name, food_key FROM products")) == {
        "Milk": "", "Honey": "usda:169640"}
    c.close()

    # The upgrade path users take: 0016 has neither table.
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    c = sqlite3.connect(db)
    assert c.execute("SELECT count(*) FROM own_foods").fetchone() == (0,)
    _assert_one_measure_per_item(c, "own:2")
    c.close()


# ---- 0019: where a looked-up weight was read ---- #

def test_0019_adds_and_drops_the_sources_and_keeps_the_weights(tmp_path):
    db = _seed_head(tmp_path)
    c = sqlite3.connect(db)
    c.execute("UPDATE products SET pack_unit='tin', pack_net=400, pack_found='{}'")
    c.commit()
    c.close()

    def columns():
        c = sqlite3.connect(db)
        try:
            return [name in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
                    for table, name in (("own_food_measures", "found"),
                                        ("food_item_weights", "found"),
                                        ("products", "pack_found"))]
        finally:
            c.close()
    assert columns() == [True] * 3
    for step, there in ((("downgrade", "0018_item_weights"), False), (("upgrade", "head"), True),
                        # Repeated after a crash between the columns and the stamp.
                        (("stamp", "0018_item_weights"), True), (("upgrade", "head"), True)):
        r = _alembic(db, *step)
        assert r.returncode == 0, f"{step} failed:\n{r.stderr[-800:]}"
        assert columns() == [there] * 3
    _assert_clean(db)
    c = sqlite3.connect(db)
    assert c.execute("SELECT pack_net, pack_found FROM products").fetchall() == [(400, None)]
    c.close()


# ---- 0020: what a barcode brings back ---- #

def test_0020_adds_and_drops_the_memory_and_keeps_the_products(tmp_path):
    db = _seed_head(tmp_path)

    def ask(sql):
        c = sqlite3.connect(db)
        try:
            return c.execute(sql).fetchall()
        finally:
            c.commit()
            c.close()
    ask("UPDATE products SET barcode='500', food_key='usda:1', pack_unit='tin'")
    before = ask("SELECT id, barcode, food_key, pack_unit FROM products")
    there = "SELECT count(*) FROM sqlite_master WHERE name = 'remembered_barcodes'"
    for step, tables in ((("downgrade", "0019_weight_sources"), 0), (("upgrade", "head"), 1),
                         # Repeated after a crash between the table and the stamp.
                         (("stamp", "0019_weight_sources"), 1), (("upgrade", "head"), 1)):
        r = _alembic(db, *step)
        assert r.returncode == 0, f"{step} failed:\n{r.stderr[-800:]}"
        assert ask(there) == [(tables,)]
    _assert_clean(db)
    assert ask("SELECT id, barcode, food_key, pack_unit FROM products") == before
    # The migrated table is the one the models describe.
    from app.models import RememberedBarcode
    made = {r[1]: (bool(r[3]) or bool(r[5]), r[5]) for r in ask("PRAGMA table_info(remembered_barcodes)")}
    assert made == {c.name: (not c.nullable, i + 1 if c.primary_key else 0)
                    for i, c in enumerate(RememberedBarcode.__table__.columns)}


# ---- 0021: other names for a food ---- #

def test_0021_adds_and_drops_the_names_and_keeps_the_products(tmp_path):
    db = _seed_head(tmp_path)

    def ask(sql):
        c = sqlite3.connect(db)
        try:
            return c.execute(sql).fetchall()
        finally:
            c.commit()
            c.close()
    ask("UPDATE products SET food_key='usda:1'")
    before = ask("SELECT id, name, food_key FROM products")
    there = "SELECT count(*) FROM sqlite_master WHERE name = 'food_names'"
    for step, tables in ((("downgrade", "0020_barcode_memory"), 0), (("upgrade", "head"), 1),
                         (("stamp", "0020_barcode_memory"), 1), (("upgrade", "head"), 1)):
        r = _alembic(db, *step)
        assert r.returncode == 0, f"{step} failed:\n{r.stderr[-800:]}"
        assert ask(there) == [(tables,)]
    _assert_clean(db)
    assert ask("SELECT id, name, food_key FROM products") == before
    from app.models import FoodName
    made = {r[1]: (bool(r[3]) or bool(r[5])) for r in ask("PRAGMA table_info(food_names)")}
    assert made == {c.name: not c.nullable for c in FoodName.__table__.columns}
    group = ask("SELECT id FROM groups LIMIT 1")[0][0]
    one = f"INSERT INTO food_names VALUES ('%s', '{group}', 'usda:1', 'A', 'a')"
    ask(one % 1)
    with pytest.raises(sqlite3.IntegrityError):
        ask(one % 2)
