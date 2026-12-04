import json
import logging
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api import router as api_router
from app.config import settings
from app.db import SessionLocal, engine
from app.models import User
from app.system_events import SystemEvents


class JSONFormatter(logging.Formatter):
    def format(self, record):
        result = {"time": self.formatTime(record), "level": record.levelname,
                  "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            result["exception"] = self.formatException(record.exc_info)
        return json.dumps(result, ensure_ascii=False)


handler = logging.StreamHandler()
handler.setFormatter(JSONFormatter())
logging.basicConfig(level=settings.log_level.upper(), handlers=[handler], force=True)
logger = logging.getLogger("monitor.api")


async def record_system_error(request: Request, exc: Exception, action="system.api_error"):
    """Write sanitized diagnostics to disk without depending on database health."""
    events = getattr(request.app.state, "system_events", None)
    if events is not None:
        await events.record(action, component="api", error_type=type(exc).__name__,
                            method=request.method, request_id=getattr(request.state, "request_id", None),
                            status_code=503 if action == "system.database_error" else 500)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.realtime import Runtime

    events = SystemEvents()
    app.state.system_events = events
    runtime = Runtime(events=events)
    app.state.runtime = runtime
    started = False
    await events.start()
    try:
        await runtime.start()
        started = True
        await events.record("system.started", component="backend")
        logger.info("Backend started")
        yield
    except Exception as exc:
        if not started:
            await events.record("system.start_failed", component="backend", error_type=type(exc).__name__)
        raise
    finally:
        try:
            await runtime.stop()
        except Exception as exc:
            await events.record("system.shutdown_failed", component="backend", error_type=type(exc).__name__)
            logger.error("Backend shutdown failed error_type=%s", type(exc).__name__)
        finally:
            try:
                await events.record("system.stopped", component="backend")
                await events.stop()
            finally:
                await engine.dispose()
                logger.info("Backend stopped")


app = FastAPI(title="Realtime Data Analytics & Monitoring", version="1.0.0",
              description="JWT-protected shared data management, analytics and realtime monitoring. "
                          "Times must include timezone offsets and are returned in UTC. "
                          "WebSocket protocol is documented in README.", lifespan=lifespan)
app.include_router(api_router)

from app.realtime import router as realtime_router  # noqa: E402

app.include_router(realtime_router)


@app.middleware("http")
async def request_logging(request: Request, call_next):
    request_id = str(uuid4())
    request.state.request_id = request_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.error("Unhandled request error request_id=%s method=%s error_type=%s", request_id, request.method, type(exc).__name__)
        await record_system_error(request, exc)
        return JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id},
                            headers={"X-Request-ID": request_id})
    response.headers["X-Request-ID"] = request_id
    logger.info("request_id=%s method=%s path=%s status=%s duration_ms=%.2f", request_id,
                request.method, request.url.path, response.status_code, (time.perf_counter() - started) * 1000)
    return response


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError):
    logger.error("Database operation failed request_id=%s error_type=%s", getattr(request.state, "request_id", "unknown"), type(exc).__name__)
    await record_system_error(request, exc, action="system.database_error")
    return JSONResponse(status_code=503, content={"detail": "Database temporarily unavailable", "request_id": getattr(request.state, "request_id", "unknown")})


@app.get("/health/live", tags=["Health"])
async def live():
    return {"status": "alive"}


@app.get("/health/ready", tags=["Health"])
async def ready():
    async with SessionLocal() as session:
        await session.scalar(select(User.id).limit(1))
    return {"status": "ready"}
