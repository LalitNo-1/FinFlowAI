"""Per-account sign-in throttling (temporary lockout after repeated failures), shared by every API replica.

Per-IP rate limiting is applied at the edge (nginx `limit_req`, or Front Door/WAF in Azure), where the real
client address is known. This module adds the account dimension so a password cannot be guessed by spreading
attempts across addresses. State lives in the ``login_attempts`` table, so the limit holds no matter how many
replicas run or which one a request lands on. Counters are updated with single atomic upserts.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlalchemy import case, delete, literal, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import UTCDateTime, utcnow
from app.models import LoginAttempt

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
LOCKOUT_SECONDS = 15 * 60


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.strip().lower().encode()).hexdigest()


class LoginThrottle:
    def __init__(self, max_failures: int = MAX_FAILURES, window: float = WINDOW_SECONDS, lockout: float = LOCKOUT_SECONDS) -> None:
        self.max_failures = max_failures
        self.window = timedelta(seconds=window)
        self.lockout = timedelta(seconds=lockout)

    async def retry_after(self, db: AsyncSession, key: str) -> int:
        """Seconds until the account may try again (0 = allowed)."""
        until = (await db.execute(select(LoginAttempt.locked_until).where(LoginAttempt.key_hash == _key_hash(key)))).scalar_one_or_none()
        if until is None:
            return 0
        remaining = (until - utcnow()).total_seconds()
        return int(remaining) + 1 if remaining > 0 else 0

    async def failure(self, db: AsyncSession, key: str) -> None:
        """Count a failed attempt (atomically) and lock the account once the limit is reached. Caller commits."""
        now, kh = utcnow(), _key_hash(key)
        insert = (postgresql.insert if db.bind.dialect.name == "postgresql" else sqlite.insert)(LoginAttempt)
        expired = LoginAttempt.window_started_at < now - self.window
        stmt = insert.values(key_hash=kh, failures=1, window_started_at=now).on_conflict_do_update(
            index_elements=[LoginAttempt.key_hash],
            set_={
                # A failure after the window has passed starts a new window instead of adding to the old one.
                "failures": case((expired, 1), else_=LoginAttempt.failures + 1),
                "window_started_at": case((expired, literal(now, UTCDateTime())), else_=LoginAttempt.window_started_at),
            },
        ).returning(LoginAttempt.failures)
        failures = (await db.execute(stmt)).scalar_one()
        if failures >= self.max_failures:
            await db.execute(update(LoginAttempt).where(LoginAttempt.key_hash == kh)
                             .values(locked_until=now + self.lockout, failures=0, window_started_at=now))

    async def success(self, db: AsyncSession, key: str) -> None:
        """Clear the account's counters after a successful sign-in. Caller commits."""
        await db.execute(delete(LoginAttempt).where(LoginAttempt.key_hash == _key_hash(key)))


login_throttle = LoginThrottle()
