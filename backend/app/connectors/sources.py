"""Read-only mock source-system connectors (transaction, merchant, device, case history)."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.base import BaseConnector
from app.models import Device, InvestigationCase, Merchant, RiskAlert, Transaction


class TransactionAPI(BaseConnector):
    name = "transaction_api"
    allowed_operations = frozenset({"get_transaction", "get_account_history"})

    async def get_transaction(self, transaction_ref: str) -> Transaction | None:
        t = await self._begin("get_transaction")
        row = (await self.session.execute(select(Transaction).where(Transaction.transaction_ref == transaction_ref))).scalar_one_or_none()
        await self._end(t)
        return row

    async def get_account_history(self, account_token: str, before: datetime, lookback_days: int = 90) -> list[Transaction]:
        t = await self._begin("get_account_history")
        rows = (
            await self.session.execute(
                select(Transaction)
                .where(
                    Transaction.account_token == account_token,
                    Transaction.occurred_at < before,
                    Transaction.occurred_at >= before - timedelta(days=lookback_days),
                )
                .order_by(Transaction.occurred_at)
            )
        ).scalars().all()
        await self._end(t)
        return list(rows)


class MerchantAPI(BaseConnector):
    name = "merchant_api"
    allowed_operations = frozenset({"get_merchant"})

    async def get_merchant(self, merchant_ref: str) -> Merchant | None:
        t = await self._begin("get_merchant")
        row = (await self.session.execute(select(Merchant).where(Merchant.merchant_ref == merchant_ref))).scalar_one_or_none()
        await self._end(t)
        return row


class DeviceIntelAPI(BaseConnector):
    name = "device_intel_api"
    allowed_operations = frozenset({"get_device", "count_accounts"})

    async def get_device(self, device_ref: str) -> Device | None:
        t = await self._begin("get_device")
        row = (await self.session.execute(select(Device).where(Device.device_ref == device_ref))).scalar_one_or_none()
        await self._end(t)
        return row

    async def count_accounts(self, device_ref: str, until: datetime, lookback_days: int = 30) -> int:
        """How many different accounts paid from this device recently."""
        t = await self._begin("count_accounts")
        n = (await self.session.execute(select(func.count(func.distinct(Transaction.account_token))).where(
            Transaction.device_ref == device_ref, Transaction.occurred_at <= until,
            Transaction.occurred_at >= until - timedelta(days=lookback_days)))).scalar_one()
        await self._end(t)
        return int(n)


class CaseHistoryAPI(BaseConnector):
    """Prior investigation cases and alerts for an account (served by the case management system)."""

    name = "case_management_api"
    allowed_operations = frozenset({"get_prior_cases", "get_prior_alerts"})

    async def get_prior_cases(self, account_token: str, exclude_case_id: object | None = None) -> list[InvestigationCase]:
        t = await self._begin("get_prior_cases")
        q = select(InvestigationCase).where(InvestigationCase.account_token == account_token)
        if exclude_case_id is not None:
            q = q.where(InvestigationCase.id != exclude_case_id)
        rows = (await self.session.execute(q.order_by(InvestigationCase.created_at.desc()))).scalars().all()
        await self._end(t)
        return list(rows)

    async def get_prior_alerts(self, account_token: str, before: datetime, lookback_days: int = 30) -> list[RiskAlert]:
        t = await self._begin("get_prior_alerts")
        rows = (
            await self.session.execute(
                select(RiskAlert).where(
                    RiskAlert.account_token == account_token,
                    RiskAlert.occurred_at < before,
                    RiskAlert.occurred_at >= before - timedelta(days=lookback_days),
                )
            )
        ).scalars().all()
        await self._end(t)
        return list(rows)


def source_connectors(session: AsyncSession) -> dict[str, BaseConnector]:
    return {
        "transaction_api": TransactionAPI(session),
        "merchant_api": MerchantAPI(session),
        "device_intel_api": DeviceIntelAPI(session),
        "case_history_api": CaseHistoryAPI(session),
    }
