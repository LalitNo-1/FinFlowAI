"""Entra sign-in, dual-control approvals, raw transaction feed, versioned risk policies

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23 10:00:00
"""
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

from app.database.base import JSONType, UTCDateTime

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _id_and_times() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "identity_links", *_id_and_times(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("directory_id", sa.String(36), nullable=False),
        sa.Column("object_id", sa.String(36), nullable=False),
        sa.UniqueConstraint("directory_id", "object_id", name="uq_identity_directory_object"),
    )
    op.create_table(
        "sso_sign_ins",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("code_verifier", sa.String(128), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("callback_used", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("handoff_hash", sa.String(64), nullable=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
    )
    op.create_index("ix_sso_sign_ins_expires_at", "sso_sign_ins", ["expires_at"])

    op.add_column("investigation_cases", sa.Column("disposition_approved_by_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_cases_disposition_approved_by", "investigation_cases", "users", ["disposition_approved_by_id"], ["id"])
    op.add_column("approvals", sa.Column("proposed_by_id", sa.Uuid(), nullable=True))
    op.add_column("approvals", sa.Column("case_version", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_approvals_proposed_by", "approvals", "users", ["proposed_by_id"], ["id"])

    op.add_column("transactions", sa.Column("authentication_result", sa.String(10), nullable=True))
    op.add_column("transactions", sa.Column("reported_unauthorized", sa.Boolean(), nullable=True))
    op.create_index("ix_transactions_device_time", "transactions", ["device_ref", "occurred_at"])
    op.create_table(
        "integration_clients", *_id_and_times(),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("last_used_at", UTCDateTime(), nullable=True),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
    )
    op.create_table(
        "transaction_events", *_id_and_times(),
        sa.Column("event_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("transaction_ref", sa.String(40), nullable=False, unique=True),
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("integration_clients.id"), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("signals", JSONType, nullable=False),
        sa.Column("rule_set_version", sa.String(40), nullable=False),
        sa.Column("outbox", JSONType, nullable=False),
        sa.Column("outbox_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_transaction_events_client_id", "transaction_events", ["client_id"])
    op.create_index("ix_transaction_events_outbox_pending", "transaction_events", ["outbox_pending"])

    op.create_table(
        "risk_policy_versions", *_id_and_times(),
        sa.Column("version", sa.String(40), nullable=False, unique=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("parameters", JSONType, nullable=False),
        sa.Column("reference_list", JSONType, nullable=False),
        sa.Column("change_note", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("published_by_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("published_at", UTCDateTime(), nullable=True),
        sa.Column("retired_at", UTCDateTime(), nullable=True),
    )
    op.create_index("ix_risk_policy_versions_status", "risk_policy_versions", ["status"])
    op.create_index("uq_risk_policy_one_published", "risk_policy_versions", ["status"], unique=True,
                    postgresql_where=sa.text("status = 'PUBLISHED'"))


def downgrade() -> None:
    op.drop_table("risk_policy_versions")
    op.drop_table("transaction_events")
    op.drop_table("integration_clients")
    op.drop_index("ix_transactions_device_time", table_name="transactions")
    op.drop_column("transactions", "reported_unauthorized")
    op.drop_column("transactions", "authentication_result")
    op.drop_constraint("fk_approvals_proposed_by", "approvals", type_="foreignkey")
    op.drop_column("approvals", "case_version")
    op.drop_column("approvals", "proposed_by_id")
    op.drop_constraint("fk_cases_disposition_approved_by", "investigation_cases", type_="foreignkey")
    op.drop_column("investigation_cases", "disposition_approved_by_id")
    op.drop_table("sso_sign_ins")
    op.drop_table("identity_links")
