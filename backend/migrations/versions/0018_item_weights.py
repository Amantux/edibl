"""add food_item_weights and the products' pack weight

"1 clove weighs 5 g" is about a food, listed or the household's own, so it is stored per
household and food key. "1 tin holds 400 g, 240 g drained" is about one product.

No foreign key on `food_key`: like `products.food_key` it can hold a dataset key.

Idempotent, like 0017. The downgrade drops the weights people entered.

Revision ID: 0018_item_weights
Revises: 0017_own_foods
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0018_item_weights"
down_revision = "0017_own_foods"
branch_labels = None
depends_on = None

PACK = (
    ("pack_unit", sa.String(40), {"nullable": False, "server_default": ""}),
    ("pack_net", sa.Numeric(10, 3), {"nullable": True}),
    ("pack_drained", sa.Numeric(10, 3), {"nullable": True}),
    ("pack_weight_unit", sa.String(16), {"nullable": False, "server_default": ""}),
)


def _inspect():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    if "food_item_weights" not in _inspect().get_table_names():
        op.create_table(
            "food_item_weights",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), nullable=False),
            sa.Column("food_key", sa.String(128), nullable=False),
            sa.Column("item", sa.String(40), nullable=False),
            sa.Column("item_key", sa.String(40), nullable=False),
            sa.Column("weight", sa.Numeric(10, 3), nullable=False),
            sa.Column("weight_unit", sa.String(16), nullable=False),
            sa.Column("source", sa.String(16), nullable=False),
            sa.UniqueConstraint("group_id", "food_key", "item_key",
                                name="uq_food_item_weights_item"),
        )
    have = {c["name"] for c in _inspect().get_columns("products")}
    for name, kind, rest in PACK:
        if name not in have:
            op.add_column("products", sa.Column(name, kind, **rest))


def downgrade() -> None:
    have = {c["name"] for c in _inspect().get_columns("products")}
    for name, _, _ in PACK:
        if name in have:
            op.drop_column("products", name)
    if "food_item_weights" in _inspect().get_table_names():
        op.drop_table("food_item_weights")
