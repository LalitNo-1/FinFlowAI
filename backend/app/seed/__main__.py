"""`python -m app.seed [--no-process]` — load the synthetic dataset and run live alerts through the agents."""
from __future__ import annotations

import asyncio
import json
import sys

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.database.session import dispose_engine, get_session_factory
from app.orchestration.checkpoint import close_checkpointer, init_checkpointer
from app.seed.dataset import seed_base


async def main(process: bool) -> None:
    configure_logging(get_settings().log_level)
    sf = get_session_factory()
    async with sf() as s:
        if s.bind.dialect.name == "postgresql":
            from sqlalchemy import text

            # Several replicas may start together; the lock is held until seed_base commits, so the
            # others then see the seeded users and skip instead of failing on unique constraints.
            await s.execute(text("SELECT pg_advisory_xact_lock(7401202613)"))
        result = await seed_base(s)
    print(json.dumps({"seed": result}))
    if process and "skipped" not in result:
        from sqlalchemy import select

        from app.models import RiskAlert
        from app.models.enums import AlertInvestigationStatus
        from app.orchestration.runner import run_investigation

        await init_checkpointer()
        async with sf() as s:
            ids = (await s.execute(select(RiskAlert.id).where(RiskAlert.investigation_status == AlertInvestigationStatus.QUEUED.value)
                                   .order_by(RiskAlert.received_at))).scalars().all()
        outcomes = []
        for i in ids:
            r = await run_investigation(sf, alert_id=str(i), trigger="alert")
            outcomes.append(r.get("outcome"))
        print(json.dumps({"processed": len(ids), "outcomes": outcomes}))
        await close_checkpointer()
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main("--no-process" not in sys.argv))
