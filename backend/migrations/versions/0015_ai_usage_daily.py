"""add ai_usage_daily (per-household daily AI token ledger)

Every AI call — chat, jobs, extract, placement; ok or failed — is metered
into one row per (group, day, purpose, provider, model) whose calls /
prompt_tokens / completion_tokens are incremented, so the budget gate and
the usage view survive restarts (the chat-metrics ring is in-process only).
group_id is part of the unique key because Edibl is multi-group: households
meter separately, like Setting's (group_id, key) uniqueness.

Idempotent create: the 0001 baseline builds this table via create_all on
fresh DBs (and the pre-Alembic adoption path create_all's missing tables
before stamping), so this delta only adds it to DBs stamped before the model
existed. `model` defaults to "" rather than NULL on purpose — the column is
part of the unique key, and a NULL key would be distinct and let duplicate
rows slip through. Downgrade drops ONLY ai_usage_daily; nothing references
it, so no FK dance is needed.

Revision ID: 0015_ai_usage_daily
Revises: 0014_product_food_identity
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_ai_usage_daily"
down_revision = "0014_product_food_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "ai_usage_daily" in insp.get_table_names():
        return  # fresh DBs get the table from the 0001 metadata baseline
    op.create_table(
        "ai_usage_daily",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(128), nullable=False, server_default=""),
        sa.Column("calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("group_id", "day", "purpose", "provider", "model",
                            name="uq_ai_usage_daily_key"),
    )
    op.create_index("ix_ai_usage_daily_group_id", "ai_usage_daily", ["group_id"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "ai_usage_daily" in insp.get_table_names():
        op.drop_table("ai_usage_daily")