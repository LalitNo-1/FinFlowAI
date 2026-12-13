"""Helpers that assemble API views from ORM rows."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import InvestigationCase, Merchant, RiskAlert, Transaction
from app.schemas.api import AlertOut


def alert_query() -> Select[Any]:
    return (
        select(RiskAlert, Transaction.amount, Transaction.currency, Transaction.merchant_ref, Merchant.name, InvestigationCase.case_ref)
        .outerjoin(Transaction, Transaction.transaction_ref == RiskAlert.transaction_ref)
        .outerjoin(Merchant, Merchant.merchant_ref == Transaction.merchant_ref)
        .outerjoin(InvestigationCase, InvestigationCase.id == RiskAlert.case_id)
    )


def alert_out(row: Any) -> AlertOut:
    a, amount, currency, mref, mname, case_ref = row
    out = AlertOut.model_validate(a)
    out.amount, out.currency, out.merchant_ref, out.merchant_name, out.case_ref = amount, currency, mref, mname, case_ref
    return out


async def alerts_for_case(db: AsyncSession, case_id: uuid.UUID) -> list[AlertOut]:
    rows = (await db.execute(alert_query().where(RiskAlert.case_id == case_id).order_by(RiskAlert.occurred_at))).all()
    return [alert_out(r) for r in rows]
