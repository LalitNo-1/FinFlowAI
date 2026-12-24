"""risk analysis idempotency: analysis_key + unique (case_id, version) / (case_id, analysis_key)

A resumed or redelivered workflow run must not attach a second analysis to a case. The case
orchestrator writes each analysis with the workflow run id as its key; these constraints make that
idempotent at the database level and stop two concurrent writers from taking the same version.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08 21:40:00
"""
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("risk_analyses", sa.Column("analysis_key", sa.String(length=160), nullable=True))
    # Renumber any pre-existing duplicate versions so the unique constraint can be created.
    op.execute(
        """
        UPDATE risk_analyses ra SET version = d.rn
        FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY case_id ORDER BY created_at, id) AS rn FROM risk_analyses) d
        WHERE ra.id = d.id AND ra.version <> d.rn
          AND EXISTS (SELECT 1 FROM risk_analyses x WHERE x.case_id = ra.case_id AND x.version = ra.version AND x.id <> ra.id)
        """
    )
    op.create_unique_constraint("uq_analysis_case_version", "risk_analyses", ["case_id", "version"])
    op.create_unique_constraint("uq_analysis_case_key", "risk_analyses", ["case_id", "analysis_key"])


def downgrade() -> None:
    op.drop_constraint("uq_analysis_case_key", "risk_analyses", type_="unique")
    op.drop_constraint("uq_analysis_case_version", "risk_analyses", type_="unique")
    op.drop_column("risk_analyses", "analysis_key")
