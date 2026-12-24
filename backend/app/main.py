"""FinFlow AI — FastAPI application entrypoint."""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.adapters.azure import configure_telemetry, load_keyvault_secrets
from app.core.errors import FinFlowError
from app.core.logging import configure_logging, correlation_id_var, get_logger

load_keyvault_secrets()  # no-op locally; loads secrets from Key Vault when FINFLOW_PROFILE=azure

from app.core.config import get_settings  # noqa: E402

settings = get_settings()
configure_logging(settings.log_level)
configure_telemetry()
log = get_logger("finflow.api")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from app.adapters.queue import get_queue
    from app.connectors.base import register_connectors
    from app.database.session import dispose_engine, get_session_factory, init_engine
    from app.orchestration.checkpoint import close_checkpointer, init_checkpointer
    from app.services.dispatch import handle_message, is_paused, requeue_pending, sweep_stale
    from app.services.transaction_feed import flush_outbox

    init_engine()
    await init_checkpointer()
    try:
        async with get_session_factory()() as session:
            await register_connectors(session)
    except Exception:  # noqa: BLE001 - tables may not exist before migrations in some setups
        log.exception("connector registration failed")
    queue = get_queue()
    if not settings.process_inline:
        await queue.start(handle_message, is_paused)
        try:
            await requeue_pending()  # crash recovery: resume unfinished investigations from checkpoints
        except Exception:  # noqa: BLE001 - tables may not exist before migrations in some setups
            log.exception("startup requeue failed")

        async def sweeper() -> None:
            while True:
                await asyncio.sleep(settings.stale_sweep_interval_seconds)
                try:
                    # Payments stored just before a crash still get their alerts.
                    await flush_outbox(get_session_factory(), older_than=timedelta(minutes=1))
                    await sweep_stale(settings.stale_alert_minutes)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the sweeper must keep running
                    log.exception("stale-alert sweep failed")

        sweep_task = asyncio.create_task(sweeper(), name="finflow-stale-sweeper")
    log.info("FinFlow AI started", extra={"environment": settings.environment, "llm": settings.llm_provider})
    yield
    if not settings.process_inline:
        sweep_task.cancel()
    await queue.stop()
    await close_checkpointer()
    await dispose_engine()


app = FastAPI(
    title="FinFlow AI API",
    version="1.0.0",
    description=(
        "Intelligent financial fraud investigation & case management. Investigation-assistance only: the platform never freezes "
        "accounts, holds payments, moves money, accuses customers or files regulatory reports."
    ),
    lifespan=lifespan,
    # Interactive docs / schema only in local development; not exposed by deployed environments.
    docs_url="/api/docs" if settings.environment == "local" else None,
    redoc_url="/api/redoc" if settings.environment == "local" else None,
    openapi_url="/api/openapi.json" if settings.environment == "local" else None,
)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["X-Correlation-ID"])


@app.middleware("http")
async def correlation_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    cid = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
    token = correlation_id_var.set(cid[:80])
    try:
        response = await call_next(request)
    finally:
        correlation_id_var.reset(token)
    response.headers["X-Correlation-ID"] = cid[:80]
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.exception_handler(FinFlowError)
async def finflow_error_handler(request: Request, exc: FinFlowError) -> JSONResponse:
    headers = {"Retry-After": str(exc.details["retry_after_seconds"])} if exc.details and "retry_after_seconds" in exc.details else None
    return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
                        headers=headers)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [{"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"error": {"code": "validation_failed", "message": "Request validation failed",
                                                             "details": {"errors": errors}}})


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error")
    return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "An internal error occurred",
                                                             "details": {"correlation_id": correlation_id_var.get()}}})


from app.api.v1.router import api_router  # noqa: E402

app.include_router(api_router)


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    return {"service": "FinFlow AI API", "docs": "/api/docs"}
