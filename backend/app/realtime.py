"""Single-process durable telemetry ingestion and authenticated WebSocket fanout."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import RealtimeEvent
from app.security import decode_token, get_user_for_token

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Realtime"])


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    title: str = Field(min_length=1, max_length=200)
    value: float = Field(allow_inf_nan=False)
    category: str = Field(min_length=1, max_length=64)
    timestamp: datetime
    anomaly: bool

    @field_validator("timestamp")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("Timezone is required")
        return value.astimezone(timezone.utc)


class SpoolFullError(RuntimeError):
    pass


class DurableSpool:
    """Atomic, fsynced per-event files. Never delete an event before DB commit.

    The process lock enforces exactly one owner, including multiple uvicorn workers.
    A corrupt accepted event fails recovery explicitly instead of silently losing data.
    Temporary files never acknowledged to a caller are ignored on recovery.
    """

    def __init__(self, directory: Path, max_events: int = 100000):
        self.directory = Path(directory)
        self.max_events = max_events
        self._pending: set[str] = set()
        self._mutex = threading.RLock()
        self._lock_file = None

    def _sync_directory(self) -> None:
        if os.name != "nt":
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def open(self) -> None:
        with self._mutex:
            if self._lock_file is not None:
                return
            self.directory.mkdir(parents=True, exist_ok=True)
            lock = (self.directory / ".writer.lock").open("a+b")
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0, os.SEEK_END)
                    if lock.tell() == 0:
                        lock.write(b"1")
                        lock.flush()
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock.close()
                raise RuntimeError("Spool already owned: run exactly one backend worker") from None
            self._lock_file = lock
            try:
                self._pending = set()
                for path in self.directory.glob("*.json"):
                    event = Measurement.model_validate_json(path.read_bytes())
                    if str(event.id) != path.stem:
                        raise RuntimeError(f"Invalid spool identity: {path.name}")
                    self._pending.add(path.stem)
                # Unacknowledged temporary writes can be discarded safely.
                for path in self.directory.glob("*.tmp"):
                    path.unlink()
            except Exception:
                self.close()
                raise

    def close(self) -> None:
        with self._mutex:
            if self._lock_file is None:
                return
            if os.name == "nt":
                import msvcrt
                self._lock_file.seek(0)
                msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
            self._lock_file.close()
            self._lock_file = None

    @property
    def count(self) -> int:
        with self._mutex:
            return len(self._pending)

    def append(self, event: dict) -> bool:
        measurement = Measurement.model_validate(event)
        event_id = str(measurement.id)
        with self._mutex:
            if self._lock_file is None:
                raise RuntimeError("Spool is not open")
            if event_id in self._pending:
                return False
            if len(self._pending) >= self.max_events:
                raise SpoolFullError("Durable buffer is full; generation paused")
            target = self.directory / f"{event_id}.json"
            temporary = target.with_suffix(".tmp")
            try:
                with temporary.open("wb") as handle:
                    handle.write(measurement.model_dump_json().encode("utf-8"))
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
                self._sync_directory()
                self._pending.add(event_id)
            except Exception:
                # If rename succeeded, preserve and count the durable event for retry.
                if target.exists():
                    self._pending.add(event_id)
                raise
            return True

    def pending(self, limit: int = 100) -> list[dict]:
        with self._mutex:
            return [Measurement.model_validate_json(
                (self.directory / f"{key}.json").read_bytes()
            ).model_dump(mode="json") for key in sorted(self._pending)[:limit]]

    def acknowledge(self, ids: list[str]) -> None:
        with self._mutex:
            for event_id in ids:
                key = str(UUID(event_id))
                (self.directory / f"{key}.json").unlink(missing_ok=True)
                self._pending.discard(key)
            self._sync_directory()


class Runtime:
    def __init__(self, events=None):
        self.events = events
        self.spool = DurableSpool(settings.spool_dir, settings.spool_max_events)
        self.clients: set[asyncio.Queue] = set()
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._flush_requested = asyncio.Event()
        self._flush_lock = asyncio.Lock()
        self.last_error: str | None = None
        self.last_flush: str | None = None
        self.generated = 0
        self.persisted = 0
        self._batch_failed = False
        self._simulator_failed = False

    async def record_event(self, action: str, **context):
        if self.events is not None:
            await self.events.record(action, **context)

    def status(self) -> dict:
        return {"pending_events": self.spool.count, "connected_clients": len(self.clients),
                "generated": self.generated, "persisted": self.persisted,
                "last_flush": self.last_flush, "last_error": self.last_error,
                "threshold": settings.alert_threshold,
                "generator_enabled": settings.generator_enabled,
                "system_logs": self.events.status() if self.events is not None else None}

    async def start(self) -> None:
        await asyncio.to_thread(self.spool.open)
        self._stop.clear()
        if self.spool.count:
            self._flush_requested.set()
        self._tasks = [asyncio.create_task(self._flush_loop(), name="batch-writer")]
        if settings.generator_enabled:
            self._tasks.append(asyncio.create_task(self._generate_loop(), name="simulator"))

    async def stop(self) -> None:
        self._stop.set()
        self._flush_requested.set()
        # Let in-flight fsync complete before closing the file lock.
        for task in self._tasks:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=15)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        try:
            async with asyncio.timeout(15):
                while self.spool.count:
                    await self.flush()
        except Exception as exc:
            await self.record_event("system.shutdown_pending", component="batch_writer", error_type=type(exc).__name__)
            logger.warning("Shutdown left durable events for next startup error_type=%s", type(exc).__name__)
        for queue in tuple(self.clients):
            self._enqueue(queue, {"type": "shutdown"})
        await asyncio.to_thread(self.spool.close)

    @staticmethod
    def _enqueue(queue: asyncio.Queue, message: dict) -> None:
        if queue.full():
            # Force reconnect instead of allowing an unbounded slow-client backlog.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({"type": "overflow"})
        else:
            queue.put_nowait(message)

    async def publish(self, event: dict) -> bool:
        data = Measurement.model_validate(event).model_dump(mode="json")
        accepted = await asyncio.to_thread(self.spool.append, data)
        if not accepted:
            return False
        self.generated += 1
        for queue in tuple(self.clients):
            self._enqueue(queue, {"type": "measurement", "data": data})
        if self.spool.count >= settings.batch_size:
            self._flush_requested.set()
        return True

    async def flush(self) -> int:
        async with self._flush_lock:
            events = await asyncio.to_thread(self.spool.pending, settings.batch_size)
            if not events:
                return 0
            ids = [item["id"] for item in events]
            async with SessionLocal() as session:
                existing = set(await session.scalars(select(RealtimeEvent.id).where(RealtimeEvent.id.in_(ids))))
                new = []
                for item in events:
                    if item["id"] not in existing:
                        row = dict(item)
                        row["timestamp"] = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                        new.append(RealtimeEvent(**row))
                session.add_all(new)
                await session.commit()
            # A crash here is safe: restart selects the existing unique IDs.
            await asyncio.to_thread(self.spool.acknowledge, ids)
            self.persisted += len(new)
            self.last_flush = datetime.now(timezone.utc).isoformat()
            self.last_error = None
            return len(events)

    async def _flush_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._flush_requested.wait(), settings.batch_interval_seconds)
            self._flush_requested.clear()
            if self._stop.is_set():
                break
            try:
                await self.flush()
                if self._batch_failed:
                    await self.record_event("system.batch_recovered", component="batch_writer")
                    self._batch_failed = False
                if self.spool.count >= settings.batch_size:
                    self._flush_requested.set()
            except Exception as exc:
                self.last_error = "Database write failed; durable events retained for retry"
                self._batch_failed = True
                await self.record_event("system.batch_failed", component="batch_writer", error_type=type(exc).__name__)
                logger.error("Batch write failed; durable events retained error_type=%s", type(exc).__name__)
                # Bound retry rate during an outage, even if producers signal repeatedly.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), settings.batch_interval_seconds)

    async def _generate_loop(self) -> None:
        categories = ("temperature", "power", "utilization")
        next_tick = time.monotonic()
        while not self._stop.is_set():
            value = round(random.uniform(0, 100), 2)
            category = random.choice(categories)
            event = {"id": str(uuid4()), "title": f"{category} sensor", "value": value,
                     "category": category, "timestamp": datetime.now(timezone.utc).isoformat(),
                     "anomaly": value > settings.alert_threshold}
            try:
                await self.publish(event)
                if self._simulator_failed:
                    await self.record_event("system.simulator_recovered", component="simulator")
                    self._simulator_failed = False
            except Exception as exc:
                self.last_error = "Durable buffer unavailable; generation paused"
                self._simulator_failed = True
                await self.record_event("system.simulator_failed", component="simulator", error_type=type(exc).__name__)
                logger.error("Simulator could not accept measurement error_type=%s", type(exc).__name__)
            # Schedule start-to-start: fsync time must not reduce the requested rate.
            # After a long stall, reset rather than produce an unbounded catch-up burst.
            next_tick += settings.generator_interval_seconds
            if next_tick < time.monotonic() - settings.generator_interval_seconds:
                next_tick = time.monotonic() + settings.generator_interval_seconds
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), max(0.001, next_tick - time.monotonic()))


@router.websocket("/ws")
async def realtime_socket(websocket: WebSocket):
    """First frame authenticates; tokens never appear in URLs/access logs.

    WebSocket frames: authenticate -> ready -> measurement/heartbeat.
    Active/role/token version is revalidated every four seconds; JWT exp every frame.
    """
    await websocket.accept()
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    runtime: Runtime = websocket.app.state.runtime
    authenticated = False
    try:
        message = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        if not isinstance(message, dict) or message.get("type") != "authenticate":
            raise HTTPException(401, "Authentication frame required")
        token = message.get("token")
        if not isinstance(token, str) or len(token) > 4096:
            raise HTTPException(401, "Invalid token")
        async with SessionLocal() as session:
            await get_user_for_token(token, session)
        payload = decode_token(token)
        authenticated = True
        await asyncio.wait_for(websocket.send_json({"type": "ready", "threshold": settings.alert_threshold}), timeout=5)
        runtime.clients.add(queue)
        checked_at = time.monotonic()
        while True:
            if time.time() >= payload["exp"]:
                raise HTTPException(401, "Token expired")
            if time.monotonic() - checked_at >= 4:
                async with SessionLocal() as session:
                    await get_user_for_token(token, session)
                checked_at = time.monotonic()
            try:
                wait = min(max(0.05, 4 - (time.monotonic() - checked_at)),
                           max(0.05, payload["exp"] - time.time()))
                event = await asyncio.wait_for(queue.get(), timeout=wait)
            except asyncio.TimeoutError:
                event = {"type": "heartbeat"}
            if event["type"] in {"overflow", "shutdown"}:
                await websocket.close(code=1013, reason="Reconnect to resume live monitoring")
                return
            # Waiting for a frame can cross the JWT deadline or revalidation interval.
            if time.time() >= payload["exp"]:
                raise HTTPException(401, "Token expired")
            if time.monotonic() - checked_at >= 4:
                async with SessionLocal() as session:
                    await get_user_for_token(token, session)
                checked_at = time.monotonic()
            await asyncio.wait_for(websocket.send_json(event), timeout=5)
    except asyncio.TimeoutError:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=1013 if authenticated else 4401,
                                  reason="Connection timed out" if authenticated else "Authentication required")
    except (HTTPException, ValueError, TypeError, KeyError):
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=4401, reason="Authentication required or expired")
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        await runtime.record_event("system.websocket_error", component="websocket", error_type=type(exc).__name__)
        logger.error("WebSocket unavailable error_type=%s", type(exc).__name__)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=1011, reason="Service temporarily unavailable")
    finally:
        runtime.clients.discard(queue)
