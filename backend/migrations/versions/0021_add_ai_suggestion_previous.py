"""add ai_suggestions.previous (before-image captured at accept time, for undo)

Accepting a suggestion overwrites product.category (categorize) or
product.family (cluster, every member) in place. `previous` stores the
before-image so that accept can be undone:

  * categorize: the product's previous category (a plain string).
  * cluster:    {product_id: previous family} for every applied member.
  * NULL:       unknown — the row was accepted before undo existed, or the
                apply touched no products.

No CHECK constraint guards ai_suggestions.status (0006's DDL is a bare
String(16), and the model matches), so the new "undone" status value needs
no constraint change and the column is not widened.

Idempotent add: the column is skipped when already present (re-run, or a DB
whose 0001 metadata baseline already includes it via create_all). Downgrade
drops ONLY `previous`; nothing FK-references ai_suggestions (only
ai_suggestions -> products/groups), so no batch_alter_table / FK-pragma dance
is needed — same convention 0015's docstring states for its unreferenced
table.

Revision ID: 0021_add_ai_suggestion_previous
Revises: 0020_same_food_answers
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op

revision = "0021_add_ai_suggestion_previous"
down_revision = "0020_same_food_answers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "ai_suggestions" not in insp.get_table_names():
        return  # table not created yet — the 0001 metadata baseline includes it
    cols = {c["name"] for c in insp.get_columns("ai_suggestions")}
    if "previous" not in cols:
        op.add_column("ai_suggestions",
                      sa.Column("previous", sa.JSON(), nullable=True))


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "ai_suggestions" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("ai_suggestions")}
    if "previous" in cols:
        op.drop_column("ai_suggestions", "previous")
