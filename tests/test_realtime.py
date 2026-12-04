"""Durability tests exercise restart, outage, capacity, and commit/ack crash windows."""
from datetime import datetime, timezone
import asyncio
import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import RealtimeEvent
from app.realtime import DurableSpool, Runtime, SpoolFullError
from app.config import settings


def event(**changes):
    return {"id": str(uuid4()), "title": "test sensor", "value": 88.5,
            "category": "temperature", "timestamp": datetime.now(timezone.utc).isoformat(),
            "anomaly": True, **changes}


def test_pending_events_recover_after_reopen(tmp_path):
    original = event()
    spool = DurableSpool(tmp_path)
    spool.open()
    assert spool.append(original)
    spool.close()
    recovered = DurableSpool(tmp_path)
    recovered.open()
    assert recovered.count == 1
    assert recovered.pending()[0]["id"] == original["id"]
    recovered.acknowledge([original["id"]])
    recovered.close()
    recovered.open()
    assert recovered.count == 0
    recovered.close()


def test_buffer_capacity_never_evicts_uncommitted_events(tmp_path):
    spool = DurableSpool(tmp_path, max_events=1)
    spool.open()
    original = event()
    assert spool.append(original)
    assert not spool.append(original)
    with pytest.raises(SpoolFullError):
        spool.append(event())
    assert spool.pending()[0]["id"] == original["id"]
    spool.close()


def test_single_writer_lock_and_released_ownership(tmp_path):
    first, second = DurableSpool(tmp_path), DurableSpool(tmp_path)
    first.open()
    with pytest.raises(RuntimeError, match="one backend worker"):
        second.open()
    first.close()
    second.open()
    second.close()


def test_corrupt_accepted_event_fails_recovery_visibly(tmp_path):
    (tmp_path / f"{uuid4()}.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        DurableSpool(tmp_path).open()
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_invalid_measurement_never_enters_durable_buffer(tmp_path):
    spool = DurableSpool(tmp_path)
    spool.open()
    for changes in ({"id": "../escape"}, {"value": float("nan")}, {"timestamp": "2026-12-03T12:00:00"}):
        with pytest.raises(ValueError):
            spool.append(event(**changes))
    assert spool.count == 0
    spool.close()


async def test_batch_commit_and_crash_before_ack_are_idempotent(client, tmp_path, monkeypatch):
    runtime = Runtime()
    runtime.spool = DurableSpool(tmp_path)
    runtime.spool.open()
    original = event()
    await runtime.publish(original)
    acknowledge = runtime.spool.acknowledge

    def interrupted_ack(ids):
        raise OSError("Simulated crash after database commit")

    monkeypatch.setattr(runtime.spool, "acknowledge", interrupted_ack)
    with pytest.raises(OSError):
        await runtime.flush()
    assert runtime.spool.count == 1
    monkeypatch.setattr(runtime.spool, "acknowledge", acknowledge)
    runtime.spool.close()
    restarted = Runtime()
    restarted.spool = DurableSpool(tmp_path)
    restarted.spool.open()
    assert await restarted.flush() == 1
    async with SessionLocal() as session:
        assert await session.scalar(select(func.count(RealtimeEvent.id))) == 1
        stored = await session.get(RealtimeEvent, original["id"])
        assert stored.value == original["value"] and stored.anomaly
        assert stored.timestamp.tzinfo is not None
    assert restarted.spool.count == 0
    restarted.spool.close()


async def test_database_outage_preserves_pending_then_recovers(client, tmp_path, monkeypatch):
    import app.realtime as realtime

    runtime = Runtime()
    runtime.spool = DurableSpool(tmp_path)
    runtime.spool.open()
    await runtime.publish(event())
    factory = realtime.SessionLocal

    def unavailable():
        raise ConnectionError("Database offline")

    monkeypatch.setattr(realtime, "SessionLocal", unavailable)
    with pytest.raises(ConnectionError):
        await runtime.flush()
    assert runtime.spool.count == 1
    monkeypatch.setattr(realtime, "SessionLocal", factory)
    assert await runtime.flush() == 1
    assert runtime.spool.count == 0
    runtime.spool.close()


async def test_publish_requires_durable_acceptance_before_broadcast(tmp_path):
    import asyncio

    runtime = Runtime()
    runtime.spool = DurableSpool(tmp_path, max_events=1)
    runtime.spool.open()
    queue = asyncio.Queue(maxsize=2)
    runtime.clients.add(queue)
    first = event()
    await runtime.publish(first)
    assert queue.get_nowait()["data"]["id"] == first["id"]
    with pytest.raises(SpoolFullError):
        await runtime.publish(event())
    assert queue.empty()
    runtime.spool.close()


def test_slow_consumer_has_bounded_backlog_and_reconnect_signal():
    import asyncio

    queue = asyncio.Queue(maxsize=2)
    Runtime._enqueue(queue, {"type": "measurement"})
    Runtime._enqueue(queue, {"type": "measurement"})
    Runtime._enqueue(queue, {"type": "measurement"})
    assert queue.qsize() == 1
    assert queue.get_nowait()["type"] == "overflow"


async def wait_for_record_count(runtime, expected, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # SQLite's in-memory fixture uses a single shared connection; do not open
        # a competing read transaction while the actual writer is committing.
        if runtime.persisted == expected and runtime.spool.count == 0:
            async with SessionLocal() as session:
                assert await session.scalar(select(func.count(RealtimeEvent.id))) == expected
            return
        await asyncio.sleep(.01)
    raise AssertionError(f"Scheduled writer did not persist {expected} records")


async def test_batch_size_triggers_writer_before_timer(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "spool_dir", tmp_path)
    monkeypatch.setattr(settings, "generator_enabled", False)
    monkeypatch.setattr(settings, "batch_interval_seconds", 30)
    monkeypatch.setattr(settings, "batch_size", 3)
    runtime = Runtime()
    await runtime.start()
    try:
        await runtime.publish(event())
        await runtime.publish(event())
        await asyncio.sleep(.05)
        async with SessionLocal() as session:
            assert await session.scalar(select(func.count(RealtimeEvent.id))) == 0
        await runtime.publish(event())
        # No direct flush(): the running scheduler must react to the threshold.
        await wait_for_record_count(runtime, 3)
        assert runtime.spool.count == 0
    finally:
        await runtime.stop()


async def test_batch_timer_flushes_below_size_threshold(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "spool_dir", tmp_path)
    monkeypatch.setattr(settings, "generator_enabled", False)
    monkeypatch.setattr(settings, "batch_interval_seconds", .05)
    monkeypatch.setattr(settings, "batch_size", 100)
    runtime = Runtime()
    await runtime.start()
    try:
        await runtime.publish(event())
        await wait_for_record_count(runtime, 1)
        assert runtime.spool.count == 0
    finally:
        await runtime.stop()
