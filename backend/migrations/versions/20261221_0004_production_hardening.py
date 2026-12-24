"""durable update receipts, shared login throttle, evidence snapshot per analysis

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 10:00:00
"""
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

from app.database.base import JSONType, UTCDateTime

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "case_update_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("investigation_cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("update_key", sa.String(200), nullable=False),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("case_id", "update_key", name="uq_case_update_receipt"),
    )
    op.create_index("ix_case_update_receipts_case_id", "case_update_receipts", ["case_id"])
    # Backfill from the capped JSON list kept on each case until now.
    op.execute(
        """
        INSERT INTO case_update_receipts (id, case_id, update_key)
        SELECT gen_random_uuid(), c.id, k.key
        FROM investigation_cases c,
             LATERAL jsonb_array_elements_text(COALESCE((c.action_receipt::jsonb)->'applied_update_keys', '[]'::jsonb)) AS k(key)
        ON CONFLICT DO NOTHING
        """
    )
    op.create_table(
        "login_attempts",
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_started_at", UTCDateTime(), nullable=False),
        sa.Column("locked_until", UTCDateTime(), nullable=True),
    )
    op.add_column("risk_analyses", sa.Column("evidence_snapshot", JSONType, nullable=True))


def downgrade() -> None:
    op.drop_column("risk_analyses", "evidence_snapshot")
    op.drop_table("login_attempts")
    op.drop_index("ix_case_update_receipts_case_id", table_name="case_update_receipts")
    op.drop_table("case_update_receipts")
