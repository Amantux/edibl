"""add food_names

Other names a household uses for a food. Idempotent, like 0020. The downgrade drops the
names; foods, matches and products stay.

Revision ID: 0021_food_names
Revises: 0020_barcode_memory
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0021_food_names"
down_revision = "0020_barcode_memory"
branch_labels = None
depends_on = None

TABLE = "food_names"


def _there() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _there():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), nullable=False),
        sa.Column("food_key", sa.String(128), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("name_key", sa.String(255), nullable=False),
        sa.UniqueConstraint("group_id", "name_key", name="uq_food_names_name"),
    )


def downgrade() -> None:
    if _there():
        op.drop_table(TABLE)
