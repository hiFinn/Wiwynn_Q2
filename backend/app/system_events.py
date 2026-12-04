"""Sanitized, durable system diagnostics, separate from telemetry and ORM audits.

Pending repetitions of the same event type are coalesced with occurrence counts.
Committed event IDs make commit-before-file-ack crashes safe to replay. No exception
messages, request URLs, headers, bodies, passwords or token values are accepted.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditLog

logger = logging.getLogger(__name__)
ACTIONS = {
    "system.started": "INFO", "system.stopped": "INFO", "system.start_failed": "ERROR",
    "system.shutdown_failed": "ERROR", "system.shutdown_pending": "WARNING",
    "system.api_error": "ERROR", "system.database_error": "ERROR",
    "system.batch_failed": "ERROR", "system.batch_recovered": "INFO",
    "system.simulator_failed": "ERROR", "system.simulator_recovered": "INFO",
    "system.websocket_error": "ERROR", "system.log_writer_failed": "ERROR",
    "system.log_writer_recovered": "INFO",
}
COMPONENTS = {"backend", "api", "database", "batch_writer", "simulator", "websocket", "system_log_writer"}


def sanitized_context(values: dict) -> dict:
    result = {}
    if values.get("component") in COMPONENTS:
        result["component"] = values["component"]
    error_type = values.get("error_type")
    if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", error_type):
        result["error_type"] = error_type
    if values.get("method") in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
        result["method"] = values["method"]
    status_code = values.get("status_code")
    if isinstance(status_code, int) and not isinstance(status_code, bool) and 100 <= status_code <= 599:
        result["status_code"] = status_code
    try:
        if values.get("request_id") is not None:
            result["request_id"] = str(UUID(str(values["request_id"])))
    except (TypeError, ValueError):
        pass
    return result


class SystemEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    action: str
    level: Literal["INFO", "WARNING", "ERROR"]
    first_seen: datetime
    last_seen: datetime
    occurrences: int = Field(default=1, ge=1)
    context: dict = Field(default_factory=dict)

    @field_validator("action")
    @classmethod
    def known_action(cls, value):
        if value not in ACTIONS:
            raise ValueError("Unknown system event action")
        return value

    @field_validator("first_seen", "last_seen")
    @classmethod
    def aware_time(cls, value):
        if value.tzinfo is None:
            raise ValueError("System event timestamps require a timezone")
        return value.astimezone(timezone.utc)

    @field_validator("context")
    @classmethod
    def safe_context(cls, value):
        return sanitized_context(value)

    def fingerprint(self):
        return self.action, self.context.get("error_type"), self.context.get("status_code")

    def detail(self):
        return json.dumps({**self.context, "occurrences": self.occurrences,
                           "first_seen": self.first_seen.isoformat(), "last_seen": self.last_seen.isoformat()},
                          ensure_ascii=True, separators=(",", ":"))


class SystemEventSpool:
    def __init__(self, directory: Path, max_events: int = 1000):
        self.directory = Path(directory)
        self.max_events = max_events
        self._pending: dict[str, SystemEvent] = {}
        self._fingerprints = {}
        self._mutex = threading.RLock()
        self._lock_file = None

    def _sync_directory(self):
        if os.name != "nt":
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def open(self):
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
                raise RuntimeError("System log spool already has a writer") from None
            self._lock_file = lock
            try:
                self._pending.clear()
                self._fingerprints.clear()
                for path in self.directory.glob("*.json"):
                    event = SystemEvent.model_validate_json(path.read_bytes())
                    if str(event.event_id) != path.stem or event.fingerprint() in self._fingerprints:
                        raise ValueError("Invalid system event spool identity")
                    self._pending[path.stem] = event
                    self._fingerprints[event.fingerprint()] = path.stem
                for path in self.directory.glob("*.tmp"):
                    path.unlink()
            except Exception:
                self.close()
                raise

    def close(self):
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
    def count(self):
        with self._mutex:
            return len(self._pending)

    def append(self, action: str, context: dict):
        now = datetime.now(timezone.utc)
        event = SystemEvent(event_id=uuid4(), action=action, level=ACTIONS[action],
                            first_seen=now, last_seen=now, context=context)
        with self._mutex:
            if self._lock_file is None:
                raise RuntimeError("System event spool is not open")
            existing_id = self._fingerprints.get(event.fingerprint())
            if existing_id:
                original = self._pending[existing_id]
                event = original.model_copy(update={"last_seen": now, "occurrences": original.occurrences + 1,
                                                    "context": event.context}, deep=True)
            elif len(self._pending) >= self.max_events:
                raise OverflowError("System event spool capacity reached")
            key = str(event.event_id)
            path = self.directory / f"{key}.json"
            temporary = path.with_suffix(".tmp")
            with temporary.open("wb") as handle:
                handle.write(event.model_dump_json().encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            self._pending[key] = event
            self._fingerprints[event.fingerprint()] = key
            self._sync_directory()
            return event.model_copy(deep=True)

    def pending(self, limit=100):
        with self._mutex:
            return [event.model_copy(deep=True) for event in
                    sorted(self._pending.values(), key=lambda item: (item.first_seen, str(item.event_id)))[:limit]]

    def acknowledge(self, snapshots: list[SystemEvent]):
        with self._mutex:
            for snapshot in snapshots:
                key = str(snapshot.event_id)
                current = self._pending.get(key)
                # New occurrences may arrive while the database commit is in flight.
                if current is not None and current.occurrences == snapshot.occurrences:
                    (self.directory / f"{key}.json").unlink(missing_ok=True)
                    del self._pending[key]
                    del self._fingerprints[current.fingerprint()]
            self._sync_directory()


class SystemEvents:
    def __init__(self, directory: Path | None = None, *, max_events: int | None = None,
                 flush_seconds: float | None = None):
        directory = directory or settings.system_log_dir or settings.spool_dir / "system-logs"
        self.spool = SystemEventSpool(directory, max_events or settings.system_log_max_events)
        self.flush_seconds = flush_seconds or settings.system_log_flush_seconds
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._flush_lock = asyncio.Lock()
        self._task = None
        self.dropped_events = 0
        self.last_error = None

    def status(self):
        return {"pending_events": self.spool.count, "dropped_events": self.dropped_events,
                "last_error": self.last_error}

    async def start(self):
        await asyncio.to_thread(self.spool.open)
        self._stop.clear()
        if self.spool.count:
            self._wake.set()
        self._task = asyncio.create_task(self._run(), name="system-event-writer")

    async def record(self, action: str, **context) -> bool:
        try:
            await asyncio.to_thread(self.spool.append, action, sanitized_context(context))
            self._wake.set()
            return True
        except Exception as exc:
            self.dropped_events += 1
            self.last_error = "System event could not be durably accepted"
            logger.critical("System event not accepted action=%s error_type=%s", action if action in ACTIONS else "invalid", type(exc).__name__)
            return False

    async def flush(self):
        async with self._flush_lock:
            snapshots = await asyncio.to_thread(self.spool.pending)
            if not snapshots:
                return 0
            async with SessionLocal() as session:
                rows = (await session.scalars(select(AuditLog).where(
                    AuditLog.event_id.in_([str(event.event_id) for event in snapshots])))).all()
                existing = {row.event_id: row for row in rows}
                for event in snapshots:
                    row = existing.get(str(event.event_id))
                    if row is None:
                        row = AuditLog(event_id=str(event.event_id), timestamp=event.first_seen,
                                       action=event.action, level=event.level, actor_id=None)
                        session.add(row)
                    row.detail = event.detail()
                await session.commit()
            await asyncio.to_thread(self.spool.acknowledge, snapshots)
            return len(snapshots)

    async def _run(self):
        failed = False
        while not self._stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.flush_seconds)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                await self.flush()
                if failed:
                    await self.record("system.log_writer_recovered", component="system_log_writer")
                    failed = False
                self.last_error = None
                if self.spool.count:
                    self._wake.set()
            except Exception as exc:
                self.last_error = "Database unavailable; system events retained for retry"
                if not failed:
                    await self.record("system.log_writer_failed", component="system_log_writer", error_type=type(exc).__name__)
                    failed = True
                logger.error("System event batch retained error_type=%s", type(exc).__name__)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), self.flush_seconds)

    async def stop(self):
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), 5)
            except asyncio.TimeoutError:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)
        try:
            async with asyncio.timeout(5):
                while self.spool.count:
                    await self.flush()
        except Exception as exc:
            logger.warning("System events retained for restart error_type=%s", type(exc).__name__)
        finally:
            await asyncio.to_thread(self.spool.close)
