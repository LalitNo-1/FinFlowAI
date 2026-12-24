"""LangGraph checkpointer lifecycle (PostgreSQL in runtime, in-memory for tests)."""
from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger("finflow.checkpoint")

CHECKPOINT_SETUP_LOCK_ID = 7_401_202_612  # same id as migrations/env.py MIGRATION_LOCK_ID

_saver: Any = None
_pool: Any = None


async def init_checkpointer() -> Any:
    global _saver, _pool
    settings = get_settings()
    if settings.checkpointer == "postgres" and not settings.is_sqlite:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool

        _pool = AsyncConnectionPool(
            conninfo=settings.psycopg_url, min_size=1, max_size=settings.checkpointer_pool_size, open=False,
            check=AsyncConnectionPool.check_connection,  # replace connections lost in a database failover
            kwargs={"autocommit": True, "keepalives_idle": 60, "prepare_threshold": 0, "row_factory": dict_row},
        )
        await _pool.open()
        _saver = AsyncPostgresSaver(_pool)  # type: ignore[arg-type]
        # Several replicas start at once: serialise the checkpoint-table migrations with the same
        # advisory lock Alembic uses, held on a dedicated pool connection.
        async with _pool.connection() as lock_conn:
            await lock_conn.execute("SELECT pg_advisory_lock(%s)", (CHECKPOINT_SETUP_LOCK_ID,))
            try:
                await _saver.setup()
            finally:
                await lock_conn.execute("SELECT pg_advisory_unlock(%s)", (CHECKPOINT_SETUP_LOCK_ID,))
        log.info("postgres checkpointer ready")
    else:
        _saver = InMemorySaver()
        log.info("in-memory checkpointer ready")
    return _saver


def get_checkpointer() -> Any:
    global _saver
    if _saver is None:
        _saver = InMemorySaver()
    return _saver


async def close_checkpointer() -> None:
    global _saver, _pool
    if _pool is not None:
        await _pool.close()
    _saver, _pool = None, None
