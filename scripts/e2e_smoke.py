"""Exercise a running API, real WebSocket and batch-persisted history.

Requires an administrator and an enabled generator. Creates one uniquely named
test account, then disables it and deletes its test records in cleanup. Audit
entries remain, as they should. No SQL or direct database access is used.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


def expect(response, status, label):
    if response.status_code != status:
        raise RuntimeError(f"{label}: expected HTTP {status}, received {response.status_code}")
    return response.json() if response.content and status != 204 else None


async def run(args):
    password = os.environ.get("SMOKE_ADMIN_PASSWORD") or os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Admin 密碼：")
    parsed = urlsplit(args.url)
    ws_url = urlunsplit(("wss" if parsed.scheme == "https" else "ws", parsed.netloc, "/api/v1/ws", "", ""))
    prefix = "/api/v1"
    unique = uuid4().hex[:12]
    username, user_password, category = "smoke_" + unique, secrets.token_urlsafe(24), "smoke_" + unique
    user_id = None
    record_ids = []
    results = []
    cleanup_errors = []
    started = time.monotonic()

    async with httpx.AsyncClient(base_url=args.url, timeout=20) as api:
        expect(await api.get("/health/ready"), 200, "ready health")
        login = expect(await api.post(prefix + "/auth/token", data={"username": args.username, "password": password}), 200, "admin login")
        if login["user"]["role"] != "admin":
            raise RuntimeError("Smoke test requires an administrator")
        admin = {"Authorization": "Bearer " + login["access_token"]}
        try:
            registered = expect(await api.post(prefix + "/auth/register", json={"username": username, "password": user_password}), 201, "registration")
            user_id = registered["id"]
            session = expect(await api.post(prefix + "/auth/token", data={"username": username, "password": user_password}), 200, "user login")
            token = session["access_token"]
            user = {"Authorization": "Bearer " + token}
            now = datetime.now(timezone.utc).isoformat()
            body = {"title": "Smoke user record", "value": 10, "category": category, "timestamp": now}
            created = expect(await api.post(prefix + "/records", json=body, headers=user), 201, "create record")
            record_ids.append(created["id"])
            expect(await api.patch(prefix + f"/records/{created['id']}", json={"value": 20}, headers=user), 200, "owner update")
            admin_record = expect(await api.post(prefix + "/records", json={**body, "title": "Smoke admin record", "value": 10}, headers=admin), 201, "admin create")
            record_ids.append(admin_record["id"])
            expect(await api.get(prefix + f"/records/{admin_record['id']}", headers=user), 200, "shared read")
            expect(await api.patch(prefix + f"/records/{admin_record['id']}", json={"value": 100}, headers=user), 403, "owner authorization")
            summary = expect(await api.get(prefix + "/analytics/summary", params={"category": category}, headers=user), 200, "analysis")
            if summary["count"] != 2 or summary["total"] != 30 or summary["average"] != 15:
                raise RuntimeError("Analysis values do not match inserted records")
            exported = await api.get(prefix + "/analytics/export", params={"category": category}, headers=user)
            if exported.status_code != 200 or not exported.content.startswith(b"PK"):
                raise RuntimeError("Excel download was not an XLSX ZIP document")
            results.append("HTTP authentication, shared reads, ownership, CRUD, analysis and Excel")

            async with connect(ws_url, open_timeout=10) as invalid:
                await invalid.send(json.dumps({"type": "authenticate", "token": "invalid"}))
                try:
                    await asyncio.wait_for(invalid.recv(), timeout=10)
                    raise RuntimeError("Invalid WebSocket authentication was accepted")
                except ConnectionClosed as close:
                    if close.rcvd is None or close.rcvd.code != 4401:
                        raise RuntimeError("Invalid WebSocket token did not close with 4401") from close

            async with connect(ws_url, open_timeout=10) as socket:
                await socket.send(json.dumps({"type": "authenticate", "token": token}))
                ready = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
                if ready.get("type") != "ready":
                    raise RuntimeError("WebSocket did not confirm authentication")
                event = None
                async with asyncio.timeout(15):
                    while event is None:
                        message = json.loads(await socket.recv())
                        if message.get("type") == "measurement":
                            event = message["data"]
                if event["anomaly"] != (event["value"] > ready["threshold"]):
                    raise RuntimeError("Anomaly flag does not match threshold")
                persisted = False
                deadline = time.monotonic() + args.persist_timeout
                while time.monotonic() < deadline:
                    history = expect(await api.get(prefix + "/admin/realtime-history", params={"category": event["category"], "start": event["timestamp"], "page_size": 100, "order": "asc"}, headers=admin), 200, "history")
                    if any(item["id"] == event["id"] for item in history["items"]):
                        persisted = True
                        break
                    await asyncio.sleep(.5)
                if not persisted:
                    raise RuntimeError("Received WebSocket event did not appear in persisted history")
                expect(await api.get(prefix + "/admin/realtime-history", headers=user), 403, "history authorization")
                expect(await api.post(prefix + "/auth/logout", headers=user), 204, "logout")
                expect(await api.get(prefix + "/users/me", headers=user), 401, "token revocation")
                try:
                    async with asyncio.timeout(12):
                        while True:
                            await socket.recv()
                except ConnectionClosed as close:
                    if close.rcvd is None or close.rcvd.code != 4401:
                        raise RuntimeError("Revoked WebSocket did not close with 4401") from close
                results.append("WebSocket authentication, push, anomaly, MariaDB history and logout disconnect")

            expect(await api.patch(prefix + f"/users/{user_id}", json={"role": "viewer"}, headers=admin), 200, "viewer role")
            session = expect(await api.post(prefix + "/auth/token", data={"username": username, "password": user_password}), 200, "viewer login")
            viewer = {"Authorization": "Bearer " + session["access_token"]}
            expect(await api.post(prefix + "/records", json=body, headers=viewer), 403, "viewer write denied")
            expect(await api.get(prefix + "/admin/database", headers=admin), 200, "database monitor")
            expect(await api.get(prefix + "/admin/logs", headers=admin), 200, "audit logs")
            results.append("Role changes, Viewer restrictions and Admin system monitoring")
        finally:
            for identifier in record_ids:
                response = await api.delete(prefix + f"/records/{identifier}", headers=admin)
                if response.status_code not in (204, 404):
                    cleanup_errors.append(f"record {identifier}: HTTP {response.status_code}")
            if user_id is not None:
                response = await api.patch(prefix + f"/users/{user_id}", json={"is_active": False}, headers=admin)
                if response.status_code != 200:
                    cleanup_errors.append(f"disable test user: HTTP {response.status_code}")
    report = {"timestamp": datetime.now(timezone.utc).isoformat(), "passed": not cleanup_errors,
              "duration_seconds": round(time.monotonic() - started, 2), "checks": results,
              "cleanup_errors": cleanup_errors, "test_account": username, "test_account_disabled": not cleanup_errors}
    content = json.dumps(report, ensure_ascii=False, indent=2)
    print(content)
    if args.output:
        Path(args.output).write_text(content + "\n", encoding="utf-8")
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("API_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--username", default=os.environ.get("SMOKE_ADMIN_USERNAME", "admin"))
    parser.add_argument("--persist-timeout", type=float, default=30)
    parser.add_argument("--output", help="Optional report JSON path")
    args = parser.parse_args()
    if args.persist_timeout <= 0 or urlsplit(args.url).scheme not in ("http", "https"):
        parser.error("Expected a positive timeout and an http(s) URL")
    try:
        raise SystemExit(asyncio.run(run(args)))
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, TimeoutError, ConnectionClosed) as error:
        print(f"Smoke test failed: {type(error).__name__}: {error}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
