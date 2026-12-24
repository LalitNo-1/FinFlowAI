"""Allowlisted tool registry for agents.

Agents never touch connectors ad hoc: every retrieval goes through a named tool with an explicit
Pydantic input schema. The LLM has NO access to this registry — only deterministic agent code does.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.sources import CaseHistoryAPI, DeviceIntelAPI, MerchantAPI, TransactionAPI
from app.core.errors import ConnectorError


class GetTransactionInput(BaseModel):
    transaction_ref: str = Field(pattern=r"^TXN-[A-Z0-9-]+$")


class GetMerchantInput(BaseModel):
    merchant_ref: str = Field(pattern=r"^MRC-[A-Z0-9-]+$")


class GetDeviceInput(BaseModel):
    device_ref: str = Field(pattern=r"^DEV-[A-Z0-9-]+$")


class DeviceAccountsInput(BaseModel):
    device_ref: str = Field(pattern=r"^DEV-[A-Z0-9-]+$")
    until: datetime
    lookback_days: int = Field(default=30, ge=1, le=365)


class AccountHistoryInput(BaseModel):
    account_token: str = Field(pattern=r"^tok_[a-z0-9]{8,40}$")
    before: datetime
    lookback_days: int = Field(default=90, ge=1, le=365)


class PriorCasesInput(BaseModel):
    account_token: str = Field(pattern=r"^tok_[a-z0-9]{8,40}$")
    exclude_case_id: Any | None = None


class PriorAlertsInput(BaseModel):
    account_token: str = Field(pattern=r"^tok_[a-z0-9]{8,40}$")
    before: datetime
    lookback_days: int = Field(default=30, ge=1, le=365)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    connector: str
    input_model: type[BaseModel]
    call: Callable[[AsyncSession, Any], Awaitable[Any]]


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in (
        ToolSpec("transaction.get", "transaction_api", GetTransactionInput,
                 lambda s, i: TransactionAPI(s).get_transaction(i.transaction_ref)),
        ToolSpec("transaction.account_history", "transaction_api", AccountHistoryInput,
                 lambda s, i: TransactionAPI(s).get_account_history(i.account_token, i.before, i.lookback_days)),
        ToolSpec("merchant.get", "merchant_api", GetMerchantInput, lambda s, i: MerchantAPI(s).get_merchant(i.merchant_ref)),
        ToolSpec("device.get", "device_intel_api", GetDeviceInput, lambda s, i: DeviceIntelAPI(s).get_device(i.device_ref)),
        ToolSpec("device.account_count", "device_intel_api", DeviceAccountsInput,
                 lambda s, i: DeviceIntelAPI(s).count_accounts(i.device_ref, i.until, i.lookback_days)),
        ToolSpec("cases.prior_cases", "case_management_api", PriorCasesInput,
                 lambda s, i: CaseHistoryAPI(s).get_prior_cases(i.account_token, i.exclude_case_id)),
        ToolSpec("cases.prior_alerts", "case_management_api", PriorAlertsInput,
                 lambda s, i: CaseHistoryAPI(s).get_prior_alerts(i.account_token, i.before, i.lookback_days)),
    )
}


class ToolRegistry:
    def __init__(self, session: AsyncSession, allowed: frozenset[str] | None = None) -> None:
        self.session = session
        self.allowed = allowed if allowed is not None else frozenset(TOOLS)

    async def call(self, name: str, **kwargs: Any) -> Any:
        if name not in self.allowed or name not in TOOLS:
            raise ConnectorError(f"tool '{name}' is not allowlisted for this agent")
        spec = TOOLS[name]
        try:
            params = spec.input_model.model_validate(kwargs)
        except ValidationError as exc:
            raise ConnectorError(f"invalid input for tool '{name}': {exc.errors()[0]['msg']}") from exc
        return await spec.call(self.session, params)
