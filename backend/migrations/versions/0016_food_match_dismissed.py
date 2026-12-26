"""add Product.food_match_dismissed_at — "None of these" is remembered

The "Match foods" screen asks a person which reference food a product is. Some
products have no answer: the dataset simply lacks gochujang. Without somewhere to
record that, the screen would ask about them forever.

NULL (the default, so every existing product) means "not answered". A timestamp
means a person looked and said none of the foods fit. It is NOT a food identity:
`food_key` stays empty, so conversions behave exactly as before. Choosing or
clearing a food sets it back to NULL.

Nullable with no server_default on purpose: NULL is the meaning of "not answered".

Idempotent: skipped when the column already exists (fresh DBs get it from the 0001
metadata baseline). The downgrade really removes it, on both dialects with a plain
column removal. Earlier migrations rebuild the whole table on SQLite, with foreign
keys switched off around it; SQLite 3.35 (2021) can remove an unindexed,
unreferenced column in place, so this one touches no other table and needs none of
that.

Revision ID: 0016_food_match_dismissed
Revises: 0015_ai_usage_daily
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0016_food_match_dismissed"
down_revision = "0015_ai_usage_daily"
branch_labels = None
depends_on = None

_COLUMN = "food_match_dismissed_at"


def _columns(table) -> set:
    insp = sa.inspect(op.get_bind())
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    cols = _columns("products")
    if not cols or _COLUMN in cols:
        return
    op.add_column("products", sa.Column(_COLUMN, sa.DateTime(), nullable=True))


def downgrade() -> None:
    if _COLUMN in _columns("products"):
        op.drop_column("products", _COLUMN)
