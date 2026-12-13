"""Cross-replica run lease: at most one worker executes a given workflow thread at a time.

Uses a PostgreSQL session-level advisory lock on a dedicated AUTOCOMMIT connection held for the run.
If the worker dies the connection drops and the lock is released, so a redelivered message (Service
Bus lock expiry, startup recovery on another replica) can resume the checkpoint. On SQLite (tests,
single process) an in-process lock set gives the same semantics.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_local: set[str] = set()


@asynccontextmanager
async def run_lease(sf: async_sessionmaker[AsyncSession], key: str) -> AsyncIterator[bool]:
    engine = sf.kw.get("bind")
    if engine is None or engine.dialect.name != "postgresql":
        if key in _local:
            yield False
            return
        _local.add(key)
        try:
            yield True
        finally:
            _local.discard(key)
        return
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        got = bool((await conn.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": key})).scalar())
        try:
            yield got
        finally:
            if got:
                await conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})


_local_serial: dict[str, asyncio.Lock] = {}


@asynccontextmanager
async def serial_lock(sf: async_sessionmaker[AsyncSession], key: str | None) -> AsyncIterator[None]:
    """Blocking per-key mutex (e.g. one investigation per account at a time).

    Correlation (find an open case or start a new group) and the case write happen in different
    workflow nodes; without this two alerts for the same account processed concurrently could both
    decide "new group" and open two cases."""
    if key is None:
        yield
        return
    engine = sf.kw.get("bind")
    if engine is None or engine.dialect.name != "postgresql":
        lock = _local_serial.setdefault(key, asyncio.Lock())
        async with lock:
            yield
        return
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(text("SELECT pg_advisory_lock(hashtextextended(:k, 1))"), {"k": key})
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 1))"), {"k": key})
