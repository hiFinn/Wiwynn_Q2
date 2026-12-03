"""API tests use a disposable schema; MariaDB CI is separate from SQLite tests."""

import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

import httpx
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

test_url = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
if not test_url.startswith("sqlite"):
    database_name = urlsplit(test_url).path.strip("/")
    if not database_name.endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must name a disposable database ending in _test")

os.environ["DATABASE_URL"] = test_url
os.environ["TESTING"] = "true"
os.environ["JWT_SECRET"] = "test-only-secret-please-never-use-in-production-123456789"
os.environ["GENERATOR_ENABLED"] = "false"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "TestAdminPassword123!"

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.api import login_limiter  # noqa: E402


@pytest_asyncio.fixture
async def client():
    login_limiter.attempts.clear()
    # No app lifespan here: these tests deliberately isolate HTTP/database behavior
    # from the independent simulator and its durable spool tests.
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        yield api
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture
async def accounts(client):
    async def create(username="member", role="user"):
        password = "ExamplePassword123!"
        response = await client.post("/api/v1/auth/register", json={"username": username, "password": password})
        assert response.status_code == 201, response.text
        login = await client.post("/api/v1/auth/token", data={"username": username, "password": password})
        assert login.status_code == 200, login.text
        initial_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        me = await client.get("/api/v1/users/me", headers=initial_headers)
        assert me.status_code == 200, me.text
        user_id = me.json()["id"]
        if role != "user":
            async with SessionLocal() as session:
                user = await session.get(User, user_id)
                user.role = role
                await session.commit()
            login = await client.post("/api/v1/auth/token", data={"username": username, "password": password})
            assert login.status_code == 200, login.text
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        return {"id": user_id, "headers": headers, "token": login.json()["access_token"], "username": username}

    return create
