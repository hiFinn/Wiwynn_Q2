"""Long-range analytics must include every matching record, not just recent buckets."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db import SessionLocal
from app.models import DataRecord


async def test_long_hourly_range_preserves_all_rows_and_filtering(client, accounts):
    user = await accounts()
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    async with SessionLocal() as session:
        session.add_all([DataRecord(title="Long range", value=float(i % 7), category="long",
                                   timestamp=start + timedelta(hours=i), owner_id=user["id"])
                         for i in range(5001)])
        session.add(DataRecord(title="Excluded", value=999999, category="other", timestamp=start,
                               owner_id=user["id"]))
        await session.commit()
    params = {"category": "long", "start": start.isoformat(),
              "end": (start + timedelta(hours=5000)).isoformat()}
    stats = (await client.get("/api/v1/analytics/summary", params=params, headers=user["headers"])).json()
    result = await client.get("/api/v1/analytics/trends", params=params, headers=user["headers"])
    assert result.status_code == 200, result.text
    points = result.json()
    assert stats["count"] == 5001
    assert sum(point["count"] for point in points) == stats["count"]
    assert sum(point["total"] for point in points) == stats["total"]
    assert points[0]["timestamp"] == "2025-01-01T00:00:00Z"
    assert {point["interval"] for point in points} == {"day"}
    assert len(points) <= 5000


@pytest.mark.parametrize("first_year,last_year,interval", [
    (2000, 2025, "month"), (1000, 2000, "year"), (1000, 9990, "decade"),
])
async def test_sparse_calendar_ranges_keep_both_endpoints(client, accounts, first_year, last_year, interval):
    user = await accounts()
    async with SessionLocal() as session:
        session.add_all([DataRecord(title="Endpoint", value=value, category="sparse",
                                   timestamp=datetime(year, 5, 15, tzinfo=timezone.utc), owner_id=user["id"])
                         for year, value in [(first_year, 10), (last_year, 30)]])
        await session.commit()
    response = await client.get("/api/v1/analytics/trends", headers=user["headers"])
    assert response.status_code == 200, response.text
    points = response.json()
    assert len(points) == 2
    assert {point["interval"] for point in points} == {interval}
    assert sum(point["count"] for point in points) == 2
    assert sum(point["total"] for point in points) == 40


async def test_empty_trend_range_returns_empty_list(client, accounts):
    user = await accounts()
    response = await client.get("/api/v1/analytics/trends", headers=user["headers"])
    assert response.status_code == 200 and response.json() == []
