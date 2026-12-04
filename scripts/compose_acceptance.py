"""Docker acceptance: literal credentials, retained volumes, and crash recovery.

Run only against an isolated acceptance stack: the persistence command stops and
recreates this project's containers. It preserves volumes, verifies API markers,
and restores the generator configuration after its forced-crash check.
The CLI accepts only this project's .env, matching the Compose env_file target.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit, urlunsplit

from dotenv import dotenv_values, set_key
import httpx
from websockets.asyncio.client import connect


ROOT = Path(__file__).resolve().parents[1]


class AcceptanceError(RuntimeError):
    """Messages are safe to include in a report: never include credentials."""


def read_config(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise AcceptanceError("Environment file is missing; run scripts/setup_env.py first")
    return {key: value for key, value in dotenv_values(path, interpolate=False).items() if value is not None}


def configure_ci_environment(path: Path) -> dict:
    """Exercise every URL-sensitive character, without shell interpolation."""
    config = read_config(path)
    password = secrets.token_hex(20) + "@:/?#%+$"
    set_key(str(path), "MARIADB_PASSWORD", password, quote_mode="always")
    local_url = (f"mysql+asyncmy://{quote(config.get('MARIADB_USER', 'monitor'), safe='')}:"
                 f"{quote(password, safe='')}@127.0.0.1:3306/"
                 f"{quote(config.get('MARIADB_DATABASE', 'monitor'), safe='')}?charset=utf8mb4")
    set_key(str(path), "DATABASE_URL", local_url, quote_mode="always")
    return {"configured": True, "special_character_database_password": True}


def run_command(arguments: list[str], *, timeout: int = 240, env: dict | None = None) -> str:
    completed = subprocess.run(arguments, cwd=ROOT, env=env, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        # Captured stderr could contain expanded environment values; do not echo it.
        raise AcceptanceError(f"Command {arguments[0]} {arguments[1]} failed with exit code {completed.returncode}")
    return completed.stdout.strip()


def compose(*arguments: str) -> str:
    return run_command(["docker", "compose", *arguments])


def expect(response: httpx.Response, status: int, label: str):
    if response.status_code != status:
        raise AcceptanceError(f"{label}: expected HTTP {status}, got {response.status_code}")
    return response.json() if response.content and status != 204 else None


def admin_login(api: httpx.Client, config: dict) -> dict:
    account = config.get("ADMIN_USERNAME", "admin")
    password = os.environ.get("SMOKE_ADMIN_PASSWORD") or config.get("ADMIN_PASSWORD")
    if not password:
        raise AcceptanceError("Administrator password is missing")
    result = expect(api.post("/api/v1/auth/token", data={"username": account, "password": password}), 200, "admin login")
    if result["user"]["role"] != "admin":
        raise AcceptanceError("Administrator account is required")
    return {"Authorization": "Bearer " + result["access_token"]}


def wait_backend_ready(api: httpx.Client, timeout: float = 30) -> None:
    """Allow stale pooled connections to be discarded after database recovery."""
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            response = api.get("/health/ready", timeout=min(5, remaining))
        except httpx.TransportError:
            time.sleep(min(.5, max(0, deadline - time.monotonic())))
            continue
        if response.status_code == 200:
            return
        if response.status_code != 503:
            raise AcceptanceError(f"Unexpected readiness status after recovery: HTTP {response.status_code}")
        time.sleep(min(.5, max(0, deadline - time.monotonic())))
    raise AcceptanceError("Backend did not recover database readiness within the deadline")


async def receive_events(api_url: str, token: str, count: int = 3) -> list[dict]:
    parsed = urlsplit(api_url)
    ws_url = urlunsplit(("wss" if parsed.scheme == "https" else "ws", parsed.netloc, "/api/v1/ws", "", ""))
    events = []
    async with asyncio.timeout(30):
        async with connect(ws_url, open_timeout=10) as socket:
            await socket.send(json.dumps({"type": "authenticate", "token": token}))
            ready = json.loads(await socket.recv())
            if ready.get("type") != "ready":
                raise AcceptanceError("WebSocket did not authenticate")
            while len(events) < count:
                message = json.loads(await socket.recv())
                if message.get("type") == "measurement":
                    events.append(message["data"])
    if len({event["id"] for event in events}) != count:
        raise AcceptanceError("WebSocket delivered duplicate event IDs")
    return events


def history_contains(api: httpx.Client, admin: dict, events: list[dict], timeout: float = 40) -> None:
    wanted = {event["id"] for event in events}
    params = {"start": min(event["timestamp"] for event in events),
              "end": max(event["timestamp"] for event in events), "order": "asc", "page_size": 100}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = expect(api.get("/api/v1/admin/realtime-history", params=params, headers=admin), 200, "history query")
        ids = [item["id"] for item in body["items"]]
        if all(ids.count(identifier) == 1 for identifier in wanted):
            return
        time.sleep(.5)
    raise AcceptanceError("Accepted event IDs did not all appear exactly once in persisted history")


def container_state() -> dict:
    containers, volumes = {}, {}
    for service in ("db", "backend", "frontend"):
        identifier = compose("ps", "--all", "--quiet", service)
        if not identifier or "\n" in identifier:
            raise AcceptanceError(f"Expected exactly one {service} container")
        containers[service] = identifier
        mounts = json.loads(run_command(["docker", "inspect", "--format", "{{json .Mounts}}", identifier]))
        volumes[service] = sorted(mount["Name"] for mount in mounts if mount["Type"] == "volume")
    if not volumes["db"] or not volumes["backend"]:
        raise AcceptanceError("Database and backend must each have a named volume")
    return {"containers": containers, "volumes": volumes}


def verify_retained_state(before: dict, after: dict) -> None:
    if before["volumes"] != after["volumes"]:
        raise AcceptanceError("Named volume identity changed across recreation")
    if any(before["containers"][name] == after["containers"][name] for name in before["containers"]):
        raise AcceptanceError("Container IDs did not change; recreation was not exercised")


def database_outage(api: httpx.Client, config: dict) -> dict:
    """Keep the backend alive while MariaDB stops, then query durable error logs."""
    since = datetime.now(timezone.utc).isoformat()
    snapshot = None
    probe = (
        "import json\nfrom pathlib import Path\n"
        "def read_rows(directory):\n"
        " rows=[]\n"
        " for path in directory.glob('*.json'):\n"
        "  try:\n"
        "   rows.append(json.loads(path.read_text()))\n"
        "  except FileNotFoundError:\n"
        "   continue\n"
        " return rows\n"
        "root=Path('/data/spool')\n"
        "entries=read_rows(root/'system-logs')\n"
        "events=read_rows(root)\n"
        "print(json.dumps({'actions':[row['action'] for row in entries],"
        "'system_entries':entries,'events':[{'id':row['id'],'timestamp':row['timestamp']} for row in events[:20]]}))"
    )
    try:
        compose("stop", "db")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            snapshot = json.loads(compose("exec", "-T", "backend", "python", "-c", probe))
            if "system.batch_failed" in snapshot["actions"] and snapshot["events"]:
                break
            time.sleep(1)
        else:
            raise AcceptanceError("Database outage did not produce a durable batch error and pending measurements")
        secret_values = [config.get(name, "") for name in
                         ("ADMIN_PASSWORD", "MARIADB_PASSWORD", "MARIADB_ROOT_PASSWORD", "JWT_SECRET")]
        serialized = json.dumps(snapshot["system_entries"], ensure_ascii=False)
        if any(value and value in serialized for value in secret_values):
            raise AcceptanceError("Durable system error context contained a credential")
    finally:
        # This also waits for MariaDB health, even when the check itself fails.
        compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", "120", "db")
    wait_backend_ready(api)
    admin = admin_login(api, config)
    history_contains(api, admin, snapshot["events"])
    required = {"system.batch_failed", "system.batch_recovered"}
    if "system.log_writer_failed" in snapshot["actions"]:
        required.update(("system.log_writer_failed", "system.log_writer_recovered"))
    found = set()
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for action in required - found:
            body = expect(api.get("/api/v1/admin/logs", params={"action": action, "start": since}, headers=admin), 200, "recovered system log")
            if body["total"]:
                serialized = json.dumps(body, ensure_ascii=False)
                if any(value and value in serialized for value in secret_values):
                    raise AcceptanceError("Queryable system error context contained a credential")
                found.add(action)
        if found == required:
            return {"database_stopped_and_restarted": True, "accepted_events_retained": len(snapshot["events"]),
                    "queryable_actions": sorted(found), "secret_values_present": False}
        time.sleep(.5)
    raise AcceptanceError("Failure and recovery system events did not become queryable after database recovery")


def crash_recovery(api: httpx.Client, config: dict, env_file: Path, url: str) -> dict:
    overrides = {"GENERATOR_ENABLED": "true", "GENERATOR_INTERVAL_SECONDS": "0.1",
                 "BATCH_INTERVAL_SECONDS": "300", "BATCH_SIZE": "10000"}
    original = {name: config.get(name, default) for name, default in
                {"GENERATOR_ENABLED": "true", "GENERATOR_INTERVAL_SECONDS": "1",
                 "BATCH_INTERVAL_SECONDS": "5", "BATCH_SIZE": "100"}.items()}
    try:
        for name, value in overrides.items():
            set_key(str(env_file), name, value, quote_mode="always")
        compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "120", "backend")
        admin = admin_login(api, config)
        events = asyncio.run(receive_events(url, admin["Authorization"].removeprefix("Bearer "), 20))
        identifier = compose("ps", "--quiet", "backend")
        # Disable automatic restart so the killed process cannot flush before inspection.
        run_command(["docker", "update", "--restart=no", identifier])
        run_command(["docker", "kill", "--signal", "KILL", identifier])
        ids = [event["id"] for event in events]
        probe = (
            "import asyncio,json; from pathlib import Path; from sqlalchemy import select; "
            "from app.db import SessionLocal,engine; from app.models import RealtimeEvent; "
            f"wanted={ids!r}\n"
            "async def check():\n"
            " async with SessionLocal() as session:\n"
            "  stored=list(await session.scalars(select(RealtimeEvent.id).where(RealtimeEvent.id.in_(wanted))))\n"
            " await engine.dispose()\n"
            " pending={path.stem for path in Path('/data/spool').glob('*.json')}\n"
            " print(json.dumps({'persisted':len(stored),'pending_accepted':len(pending.intersection(wanted))}))\n"
            "asyncio.run(check())"
        )
        # The one-off container only inspects spool files and executes an ORM query;
        # it never starts the API lifespan or acquires the writer role.
        state = json.loads(compose("run", "--rm", "--no-deps", "-T", "--entrypoint", "python", "backend", "-c", probe))
        if state != {"persisted": 0, "pending_accepted": len(ids)}:
            raise AcceptanceError("Crash check did not preserve all accepted, uncommitted events")
        set_key(str(env_file), "GENERATOR_ENABLED", "false", quote_mode="always")
        set_key(str(env_file), "BATCH_INTERVAL_SECONDS", "1", quote_mode="always")
        compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "120", "backend")
        admin = admin_login(api, config)
        history_contains(api, admin, events)
        status = expect(api.get("/api/v1/admin/database", headers=admin), 200, "buffer status")
        if status.get("realtime", {}).get("pending_events") != 0:
            raise AcceptanceError("Recovered backend did not drain its durable spool")
        return {"accepted_events": len(ids), "persisted_before_restart": 0,
                "pending_after_kill": state["pending_accepted"], "recovered_unique_events": len(ids),
                "pending_after_recovery": 0, "forced_container_kill": True}
    finally:
        for name, value in original.items():
            set_key(str(env_file), name, value, quote_mode="always")
        # Restore normal settings and restart policy from the checked-in Compose file.
        compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "120", "backend")


def verify_persistence(args) -> dict:
    config = read_config(args.env_file)
    unique = secrets.token_hex(6)
    username, password = "persist_" + unique, secrets.token_urlsafe(24)
    record_id = user_id = None
    with httpx.Client(base_url=args.url, timeout=20) as api:
        admin = admin_login(api, config)
        try:
            account = expect(api.post("/api/v1/auth/register", json={"username": username, "password": password}), 201, "marker account")
            user_id = account["id"]
            login = expect(api.post("/api/v1/auth/token", data={"username": username, "password": password}), 200, "marker login")
            user = {"Authorization": "Bearer " + login["access_token"]}
            marker = {"title": "Docker persistence marker", "value": 14.125, "category": unique,
                      "timestamp": datetime.now(timezone.utc).isoformat()}
            created = expect(api.post("/api/v1/records", json=marker, headers=user), 201, "marker record")
            record_id = created["id"]
            events = asyncio.run(receive_events(args.url, login["access_token"]))
            history_contains(api, admin, events)
            before = container_state()
            compose("down")  # Deliberately preserve named volumes.
            compose("up", "-d", "--force-recreate", "--wait", "--wait-timeout", "180")
            after = container_state()
            verify_retained_state(before, after)
            admin = admin_login(api, config)
            fresh = expect(api.post("/api/v1/auth/token", data={"username": username, "password": password}), 200, "retained account login")
            if fresh["user"]["id"] != user_id:
                raise AcceptanceError("Account identity changed after container recreation")
            retained = expect(api.get(f"/api/v1/records/{record_id}", headers=admin), 200, "retained marker")
            if retained["owner_id"] != user_id or retained["value"] != marker["value"] or retained["category"] != unique:
                raise AcceptanceError("Record content or ownership changed after recreation")
            history_contains(api, admin, events)
            outage = database_outage(api, config)
            crash = crash_recovery(api, config, args.env_file, args.url)
            admin = admin_login(api, config)
            return {"passed": True, "retained_user_id": user_id, "retained_record_id": record_id,
                    "retained_event_ids": [event["id"] for event in events],
                    "all_container_ids_changed": True, "volume_names_unchanged": True,
                    "volumes": after["volumes"], "database_outage": outage, "crash_recovery": crash}
        finally:
            if record_id is not None:
                expect(api.delete(f"/api/v1/records/{record_id}", headers=admin), 204, "marker cleanup")
            if user_id is not None:
                expect(api.patch(f"/api/v1/users/{user_id}", json={"is_active": False}, headers=admin), 200, "account cleanup")


def run_smoke(args) -> dict:
    config = read_config(args.env_file)
    env = dict(os.environ)
    env["SMOKE_ADMIN_PASSWORD"] = config["ADMIN_PASSWORD"]
    env["SMOKE_ADMIN_USERNAME"] = config.get("ADMIN_USERNAME", "admin")
    completed = subprocess.run([sys.executable, str(ROOT / "scripts/e2e_smoke.py"), "--url", args.url,
                                "--output", str(args.output)], cwd=ROOT, env=env, check=False)
    if completed.returncode:
        raise AcceptanceError("Live HTTP/WebSocket smoke test failed")
    return json.loads(args.output.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("configure-ci", "smoke", "persistence"))
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, default=ROOT / "test-results/compose-acceptance.json")
    args = parser.parse_args()
    if args.env_file.resolve() != (ROOT / ".env").resolve():
        parser.error("Only this project's root .env is supported; Compose operates on that configuration")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        if args.command == "configure-ci":
            report = configure_ci_environment(args.env_file)
            report["passed"] = True
        elif args.command == "smoke":
            report = run_smoke(args)
        else:
            report = verify_persistence(args)
    except Exception as error:
        report = {"passed": False, "error_type": type(error).__name__,
                  "detail": str(error) if isinstance(error, AcceptanceError) else "Acceptance failed; inspect service logs"}
    report.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
    report.setdefault("duration_seconds", round(time.monotonic() - started, 3))
    content = json.dumps(report, ensure_ascii=False, indent=2)
    args.output.write_text(content + "\n", encoding="utf-8")
    print(content)
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
