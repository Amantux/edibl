"""add own_foods and own_food_measures — foods a household describes itself

The reference dataset has no gochujang. A household can now add it: a name, a
description, and optionally what a measure of it weighs. FoodCore's data is shared
and read-only, so these live in Edibl.

`own_foods.food_key` is the primary key and carries its own prefix ("own:<uuid>"),
so it is exactly what `products.food_key` stores and can never be taken for a
dataset key. There is no foreign key from products: that column also holds dataset
keys.

Measures are rows, not columns, because a food can have more than one (a cup now;
one clove and one bulb later, told apart by `item`), each with its own source.

Idempotent: a table that already exists is skipped (fresh DBs get both from the 0001
metadata baseline). The downgrade first clears the products matched to an own food,
because the older code would take such a key for a dataset food that has vanished.

Revision ID: 0017_own_foods
Revises: 0016_food_match_dismissed
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0017_own_foods"
down_revision = "0016_food_match_dismissed"
branch_labels = None
depends_on = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "own_foods" not in tables:
        op.create_table(
            "own_foods",
            sa.Column("food_key", sa.String(40), primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("name_key", sa.String(255), nullable=False),
            sa.Column("description", sa.String(500), nullable=False, server_default=""),
            sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"),
                      nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("group_id", "name_key", name="uq_own_foods_group_name"),
        )
    if "own_food_measures" not in tables:
        op.create_table(
            "own_food_measures",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("food_key", sa.String(40), sa.ForeignKey("own_foods.food_key"),
                      nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("item", sa.String(40), nullable=False, server_default=""),
            sa.Column("amount", sa.String(16), nullable=False),
            sa.Column("unit", sa.String(16), nullable=False),
            sa.Column("weight", sa.Numeric(10, 3), nullable=False),
            sa.Column("weight_unit", sa.String(16), nullable=False),
            sa.Column("source", sa.String(16), nullable=False),
            sa.Column("source_ref", sa.String(128), nullable=False, server_default=""),
            sa.UniqueConstraint("food_key", "kind", "item",
                                name="uq_own_food_measures_kind_item"),
        )


def downgrade() -> None:
    tables = _tables()
    if "own_foods" in tables:
        products = sa.table("products", sa.column("food_key", sa.String),
                            sa.column("food_key_dataset_version", sa.String))
        op.execute(products.update().where(products.c.food_key.like("own:%"))
                   .values(food_key="", food_key_dataset_version=""))
    for name in ("own_food_measures", "own_foods"):
        if name in tables:
            op.drop_table(name)
