"""keep where a looked-up weight was read

A weight a person accepted from "Look it up" stays an estimate, and keeps the page's
title, its link, the sentence and what to be careful about: {"title", "url", "quote",
"caution"}. Products have one per
weight, because net and drained can come from different pages.

NULL everywhere for what is stored already: nothing there was looked up.

Idempotent, like 0018. The downgrade drops the sources, not the weights.

Revision ID: 0019_weight_sources
Revises: 0018_item_weights
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0019_weight_sources"
down_revision = "0018_item_weights"
branch_labels = None
depends_on = None

COLUMNS = (("own_food_measures", "found"), ("food_item_weights", "found"),
           ("products", "pack_found"))


def _has(table, column) -> bool:
    return column in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table, column in COLUMNS:
        if not _has(table, column):
            op.add_column(table, sa.Column(column, sa.JSON(), nullable=True))


def downgrade() -> None:
    for table, column in COLUMNS:
        if _has(table, column):
            op.drop_column(table, column)
