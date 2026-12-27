import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import attachments, audit, auth, automation, entities, field_engine, notifications, sla, tickets, workflows
from app.core.config import get_settings
from app.core.db import engine

logger = logging.getLogger(__name__)


async def _periodic_scheduler():
    """In-process periodic scheduler replacing Celery Beat.
    Periodically checks SLA breaches, recurring tickets, solved ticket auto-closure,
    and pending ticket nudges at the configured interval (default 900s to let serverless DBs idle).
    """
    cfg = get_settings()
    if not cfg.scheduler_enabled:
        return
    interval_seconds = max(60, cfg.scheduler_interval_seconds)

    from app.workers.tasks import (
        _auto_close_solved_tickets,
        _check_sla_breaches,
        _create_recurring_tickets,
        _nudge_pending_tickets,
    )

    # Initial delay on boot before starting background checks
    await asyncio.sleep(5)
    while True:
        try:
            await _check_sla_breaches()
        except Exception as exc:
            logger.warning("Error running in-process SLA breach check: %s", exc)

        try:
            await _create_recurring_tickets()
        except Exception as exc:
            logger.warning("Error running in-process recurring tickets: %s", exc)

        try:
            await _auto_close_solved_tickets()
        except Exception as exc:
            logger.warning("Error running in-process auto close check: %s", exc)

        try:
            await _nudge_pending_tickets()
        except Exception as exc:
            logger.warning("Error running in-process pending nudge check: %s", exc)

        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            break


@asynccontextmanager
async def lifespan(_app: FastAPI):
    scheduler_task = asyncio.create_task(_periodic_scheduler())
    try:
        yield
    finally:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass


settings = get_settings()
is_prod = settings.environment.lower() in ("production", "prod")
docs_url = None if is_prod and not settings.debug else "/docs"
redoc_url = None if is_prod and not settings.debug else "/redoc"
openapi_url = None if is_prod and not settings.debug else "/openapi.json"

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response
app.include_router(auth.router, prefix="/api/v1")
app.include_router(entities.router, prefix="/api/v1")
app.include_router(notifications.router, prefix="/api/v1")
app.include_router(field_engine.router, prefix="/api/v1")
app.include_router(tickets.router, prefix="/api/v1")
app.include_router(attachments.router, prefix="/api/v1")
app.include_router(automation.router, prefix="/api/v1")
app.include_router(audit.router, prefix="/api/v1")
app.include_router(workflows.router, prefix="/api/v1")
app.include_router(sla.router, prefix="/api/v1")


async def _check_db_readiness():
    service_name = get_settings().app_name
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok", "service": service_name}
    except Exception as exc:
        logger.warning("Database readiness check failed: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "unavailable", "service": service_name},
        )


@app.get("/health")
async def health(deep: bool = False):
    if deep:
        return await _check_db_readiness()
    return {"status": "ok", "service": get_settings().app_name}


@app.get("/ready")
async def ready():
    return await _check_db_readiness()
