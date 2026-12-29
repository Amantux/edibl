"""add same_food_answers

"Moo Whole Milk counts as milk": what a person answered, for one product and the words
that were asked for. `state` is what the product was at the time (services.food_answers).

Idempotent, like 0018. The downgrade drops the answers; they are asked again.

Revision ID: 0020_same_food_answers
Revises: 0019_weight_sources
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0020_same_food_answers"
down_revision = "0019_weight_sources"
branch_labels = None
depends_on = None


def _tables():
    return sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if "same_food_answers" not in _tables():
        op.create_table(
            "same_food_answers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), nullable=False),
            sa.Column("product_id", sa.String(36), sa.ForeignKey("products.id"), nullable=False),
            sa.Column("need", sa.String(200), nullable=False),
            sa.Column("need_key", sa.String(255), nullable=False),
            sa.Column("counts", sa.Boolean(), nullable=False),
            sa.Column("accepted", sa.Text(), nullable=False, server_default=""),
            sa.Column("state", sa.String(64), nullable=False),
            sa.Column("via", sa.String(16), nullable=False, server_default=""),
            sa.UniqueConstraint("product_id", "need_key",
                                name="uq_same_food_answers_product_need"),
        )


def downgrade() -> None:
    if "same_food_answers" in _tables():
        op.drop_table("same_food_answers")
