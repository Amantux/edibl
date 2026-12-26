"""add remembered_barcodes

What a household said about a barcode (which food it is, "none of these", the pack weight)
outlives the product, and a product can have a second barcode. No allergens: a label has to
be read again.

Idempotent, like 0019. The downgrade drops what is remembered; products keep theirs.

Revision ID: 0020_barcode_memory
Revises: 0019_weight_sources
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0020_barcode_memory"
down_revision = "0019_weight_sources"
branch_labels = None
depends_on = None

TABLE = "remembered_barcodes"


def _there() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _there():
        return

    def text(name, size):
        return sa.Column(name, sa.String(size), nullable=False, server_default="")
    op.create_table(
        TABLE,
        sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), primary_key=True),
        sa.Column("barcode", sa.String(64), primary_key=True),
        sa.Column("product_id", sa.String(36),
                  sa.ForeignKey("products.id", ondelete="SET NULL"), nullable=True),
        text("name", 255), text("brand", 255),
        text("food_key", 128), text("food_key_dataset_version", 64),
        sa.Column("food_match_dismissed_at", sa.DateTime(), nullable=True),
        text("pack_unit", 40),
        sa.Column("pack_net", sa.Numeric(10, 3), nullable=True),
        sa.Column("pack_drained", sa.Numeric(10, 3), nullable=True),
        text("pack_weight_unit", 16),
        sa.Column("pack_found", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_remembered_barcodes_product_id", TABLE, ["product_id"])


def downgrade() -> None:
    if _there():
        op.drop_table(TABLE)
