"""Queryable diagnostics must survive database failures and exclude secrets."""
import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import AuditLog
from app.realtime import Runtime, realtime_socket
from app.security import get_current_user
from app.system_events import SystemEvents, SystemEventSpool

SECRET = "password=private-demo-password token=private-bearer-token"


async def eventually(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(.01)
    raise AssertionError("Background condition was not reached")


def test_system_spool_coalesces_redacts_and_reopens(tmp_path):
    spool = SystemEventSpool(tmp_path, max_events=1)
    spool.open()
    context = {"component": "batch_writer", "error_type": "ConnectionError", "password": SECRET,
               "token": SECRET, "url": SECRET, "request_id": SECRET}
    for _ in range(50):
        spool.append("system.batch_failed", context)
    assert spool.count == 1
    before = spool.pending()[0]
    assert before.occurrences == 50
    assert SECRET not in before.model_dump_json()
    assert before.context == {"component": "batch_writer", "error_type": "ConnectionError"}
    with pytest.raises(OverflowError):
        spool.append("system.websocket_error", {"component": "websocket"})
    second = SystemEventSpool(tmp_path)
    with pytest.raises(RuntimeError, match="already has a writer"):
        second.open()
    spool.close()
    second.open()
    try:
        assert second.pending()[0].event_id == before.event_id
        assert second.pending()[0].occurrences == 50
    finally:
        second.close()


async def test_capacity_reports_rejected_new_events_without_eviction(tmp_path, caplog):
    events = SystemEvents(tmp_path, max_events=1)
    events.spool.open()
    try:
        assert await events.record("system.database_error", error_type="OperationalError")
        assert not await events.record("system.websocket_error", token=SECRET)
        assert events.status()["dropped_events"] == 1
        assert events.spool.pending()[0].action == "system.database_error"
        assert "not accepted" in caplog.text and SECRET not in caplog.text
    finally:
        events.spool.close()


async def test_outage_restart_recovers_logs_into_admin_query(client, accounts, tmp_path, monkeypatch):
    import app.system_events as module

    admin = await accounts("diagnostics_admin", "admin")
    events = SystemEvents(tmp_path)
    events.spool.open()
    await events.record("system.database_error", component="database", error_type="OperationalError", token=SECRET)
    factory = module.SessionLocal

    def unavailable():
        raise ConnectionError(SECRET)

    monkeypatch.setattr(module, "SessionLocal", unavailable)
    with pytest.raises(ConnectionError):
        await events.flush()
    assert events.spool.count == 1
    events.spool.close()
    restarted = SystemEvents(tmp_path)
    restarted.spool.open()
    monkeypatch.setattr(module, "SessionLocal", factory)
    try:
        assert await restarted.flush() == 1
        response = await client.get("/api/v1/admin/logs", params={"action": "system.database_error"}, headers=admin["headers"])
        assert response.status_code == 200 and response.json()["total"] == 1
        assert "OperationalError" in response.text and SECRET not in response.text
        assert restarted.spool.count == 0
    finally:
        restarted.spool.close()


async def test_system_event_commit_before_ack_is_idempotent(client, tmp_path, monkeypatch):
    events = SystemEvents(tmp_path)
    events.spool.open()
    await events.record("system.batch_failed", component="batch_writer", error_type="ConnectionError")
    event_id = str(events.spool.pending()[0].event_id)

    def crash_after_commit(snapshots):
        raise OSError(SECRET)

    monkeypatch.setattr(events.spool, "acknowledge", crash_after_commit)
    with pytest.raises(OSError):
        await events.flush()
    events.spool.close()
    restarted = SystemEvents(tmp_path)
    restarted.spool.open()
    try:
        await restarted.flush()
        async with SessionLocal() as session:
            assert await session.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == event_id)) == 1
        assert restarted.spool.count == 0
    finally:
        restarted.spool.close()


async def test_new_occurrence_during_ack_is_not_lost(client, tmp_path, monkeypatch):
    events = SystemEvents(tmp_path)
    events.spool.open()
    context = {"component": "batch_writer", "error_type": "ConnectionError"}
    await events.record("system.batch_failed", **context)
    original_ack = events.spool.acknowledge

    def append_during_commit(snapshots):
        events.spool.append("system.batch_failed", context)
        original_ack(snapshots)

    monkeypatch.setattr(events.spool, "acknowledge", append_during_commit)
    try:
        await events.flush()
        assert events.spool.pending()[0].occurrences == 2
        monkeypatch.setattr(events.spool, "acknowledge", original_ack)
        await events.flush()
        async with SessionLocal() as session:
            rows = (await session.scalars(select(AuditLog).where(AuditLog.action == "system.batch_failed"))).all()
        assert len(rows) == 1 and json.loads(rows[0].detail)["occurrences"] == 2
        assert events.spool.count == 0
    finally:
        events.spool.close()


async def test_background_log_writer_retries_after_database_recovers(client, tmp_path, monkeypatch):
    import app.system_events as module

    factory = module.SessionLocal

    def unavailable():
        raise ConnectionError(SECRET)

    monkeypatch.setattr(module, "SessionLocal", unavailable)
    events = SystemEvents(tmp_path, flush_seconds=.05)
    await events.start()
    try:
        await events.record("system.database_error", component="database", error_type="OperationalError")
        await eventually(lambda: events.spool.count >= 2)
        monkeypatch.setattr(module, "SessionLocal", factory)
        await eventually(lambda: events.spool.count == 0 and events.last_error is None)
        async with SessionLocal() as session:
            actions = set(await session.scalars(select(AuditLog.action)))
        assert {"system.database_error", "system.log_writer_failed", "system.log_writer_recovered"} <= actions
    finally:
        await events.stop()


async def test_api_and_database_errors_are_queryable_and_sanitized(client, accounts, tmp_path, monkeypatch):
    admin = await accounts("error_admin", "admin")
    events = SystemEvents(tmp_path)
    events.spool.open()
    monkeypatch.setattr(app.state, "system_events", events, raising=False)
    try:
        for exception, expected in ((RuntimeError(SECRET), 500), (SQLAlchemyError(SECRET), 503)):
            async def fail():
                raise exception
            app.dependency_overrides[get_current_user] = fail
            try:
                response = await client.get("/api/v1/users/me")
                assert response.status_code == expected
                assert SECRET not in response.text
            finally:
                app.dependency_overrides.pop(get_current_user, None)
        await events.flush()
        response = await client.get("/api/v1/admin/logs", headers=admin["headers"])
        rows = response.json()["items"]
        assert {"system.api_error", "system.database_error"} <= {row["action"] for row in rows}
        assert SECRET not in response.text and admin["token"] not in response.text
    finally:
        events.spool.close()


async def test_batch_worker_failure_and_recovery_are_queryable(client, accounts, tmp_path, monkeypatch):
    import app.realtime as module
    from datetime import datetime, timezone

    admin = await accounts("batch_admin", "admin")
    monkeypatch.setattr(settings, "spool_dir", tmp_path / "telemetry")
    monkeypatch.setattr(settings, "generator_enabled", False)
    monkeypatch.setattr(settings, "batch_size", 1)
    monkeypatch.setattr(settings, "batch_interval_seconds", .05)
    events = SystemEvents(tmp_path / "diagnostics")
    events.spool.open()
    runtime = Runtime(events=events)
    factory = module.SessionLocal

    def unavailable():
        raise ConnectionError(SECRET)

    monkeypatch.setattr(module, "SessionLocal", unavailable)
    await runtime.start()
    try:
        await runtime.publish({"id": str(uuid4()), "title": "test", "value": 1, "category": "test",
                               "timestamp": datetime.now(timezone.utc).isoformat(), "anomaly": False})
        await eventually(lambda: runtime._batch_failed)
        monkeypatch.setattr(module, "SessionLocal", factory)
        await eventually(lambda: runtime.spool.count == 0 and not runtime._batch_failed)
        await events.flush()
        response = await client.get("/api/v1/admin/logs", headers=admin["headers"])
        assert {"system.batch_failed", "system.batch_recovered"} <= {row["action"] for row in response.json()["items"]}
        assert SECRET not in response.text
    finally:
        monkeypatch.setattr(module, "SessionLocal", factory)
        await runtime.stop()
        await events.stop()


async def test_simulator_and_websocket_errors_are_persisted(client, tmp_path, monkeypatch):
    events = SystemEvents(tmp_path)
    events.spool.open()
    runtime = Runtime(events=events)
    calls = 0
    monkeypatch.setattr(settings, "generator_interval_seconds", .01)

    async def failing_then_recovered(event):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(SECRET)
        runtime._stop.set()
        return True

    monkeypatch.setattr(runtime, "publish", failing_then_recovered)

    class BrokenSocket:
        app = SimpleNamespace(state=SimpleNamespace(runtime=runtime))
        code = None
        async def accept(self):
            pass
        async def receive_json(self):
            raise ConnectionError(SECRET)
        async def close(self, code, reason):
            self.code = code

    try:
        await runtime._generate_loop()
        socket = BrokenSocket()
        await realtime_socket(socket)
        assert socket.code == 1011
        await events.flush()
        async with SessionLocal() as session:
            rows = (await session.scalars(select(AuditLog))).all()
        assert {"system.simulator_failed", "system.simulator_recovered", "system.websocket_error"} <= {row.action for row in rows}
        assert all(SECRET not in row.detail for row in rows)
    finally:
        events.spool.close()


async def test_real_application_lifecycle_persists_start_and_stop(client, tmp_path, monkeypatch):
    import app.main as main

    async def keep_test_pool_open():
        # The test fixture owns disposal; retain its in-memory SQLite schema so
        # shutdown diagnostics can be queried after the real lifespan completes.
        pass

    with monkeypatch.context() as patch:
        patch.setattr(settings, "spool_dir", tmp_path / "telemetry")
        patch.setattr(settings, "system_log_dir", tmp_path / "diagnostics")
        patch.setattr(settings, "generator_enabled", False)
        patch.setattr(main, "engine", SimpleNamespace(dispose=keep_test_pool_open))
        patch.setattr(app.state, "runtime", None, raising=False)
        patch.setattr(app.state, "system_events", None, raising=False)
        async with app.router.lifespan_context(app):
            assert app.state.runtime.events is app.state.system_events
        async with SessionLocal() as session:
            actions = set(await session.scalars(select(AuditLog.action)))
        assert {"system.started", "system.stopped"} <= actions
