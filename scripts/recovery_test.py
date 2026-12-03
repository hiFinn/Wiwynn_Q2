"""Prove crash recovery using two dedicated backend processes and a fresh spool.

Requires a migrated MariaDB database and an administrator. DATABASE_URL and
SMOKE_ADMIN_PASSWORD (or ADMIN_PASSWORD) come from the environment or root .env.
The script creates monitoring events and login audit entries, which remain in
the database. It never drops schemas, deletes records, or touches another spool.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

from dotenv import dotenv_values
import httpx
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]


def ensure_port_free(port):
    """Check before starting anything; never stop an existing listener."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    except OSError as exc:
        raise RuntimeError(f"Port {port} is unavailable; choose another --port") from exc


async def wait_ready(process, base_url, log_path):
    deadline = time.monotonic() + 20
    async with httpx.AsyncClient(timeout=1) as client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Dedicated backend exited before becoming ready; check database settings and migrations")
            # An HTTP response alone could belong to a listener racing our port check.
            # Require this child's own successful Uvicorn bind announcement as well.
            logs = log_path.read_text(encoding="utf-8", errors="replace")
            if f"Uvicorn running on {base_url}" in logs:
                try:
                    if (await client.get(base_url + "/health/ready")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
            await asyncio.sleep(.1)
    raise RuntimeError("Dedicated backend startup timed out")


async def wait_port_free(port):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            ensure_port_free(port)
            return
        except RuntimeError:
            await asyncio.sleep(.1)
    raise RuntimeError("The owned backend did not release its test port")


async def stop_owned_process(process, *, crash=False):
    if process.poll() is not None:
        return
    if os.name == "nt":
        # Windows venv python.exe may be a launcher with a child interpreter.
        # Kill only this still-live owned PID and its descendants, not a port/name.
        result = await asyncio.to_thread(
            subprocess.run, ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
        )
        if result.returncode and process.poll() is None:
            raise RuntimeError("Could not stop the dedicated recovery-test process tree")
    elif crash:
        process.kill()
    else:
        process.terminate()
    try:
        await asyncio.to_thread(process.wait, 5)
    except subprocess.TimeoutExpired:
        process.kill()
        await asyncio.to_thread(process.wait, 5)


async def run(args):
    ensure_port_free(args.port)
    file_values = {key: value for key, value in dotenv_values(ROOT / ".env").items() if value is not None}
    env = {**file_values, **os.environ}
    database_url = env.get("DATABASE_URL")
    if not database_url or make_url(database_url).drivername != "mysql+asyncmy":
        raise RuntimeError("DATABASE_URL must point to a migrated MariaDB database using mysql+asyncmy")
    password = env.get("SMOKE_ADMIN_PASSWORD") or env.get("ADMIN_PASSWORD") or env.get("BOOTSTRAP_ADMIN_PASSWORD")
    if not password:
        raise RuntimeError("Set SMOKE_ADMIN_PASSWORD or ADMIN_PASSWORD to an existing administrator password")
    username = env.get("SMOKE_ADMIN_USERNAME") or env.get("ADMIN_USERNAME") or env.get("BOOTSTRAP_ADMIN_USERNAME") or "admin"
    env.setdefault("JWT_SECRET", secrets.token_urlsafe(48))
    env.update(BATCH_INTERVAL_SECONDS="60", BATCH_SIZE="10000", GENERATOR_ENABLED="true",
               GENERATOR_INTERVAL_SECONDS=".1", TESTING="false", PYTHONPATH=str(ROOT / "backend"))
    results_dir = ROOT / "test-results"
    results_dir.mkdir(parents=True, exist_ok=True)
    base_url = f"http://127.0.0.1:{args.port}"
    received = []
    started = time.monotonic()

    # Explicit cleanup only after success. Preserve failed test spools and logs.
    temporary = tempfile.TemporaryDirectory(prefix="recovery-", dir=results_dir, delete=False)
    with temporary as temp:
        temp_dir = Path(temp)
        spool = temp_dir / "spool"
        env["SPOOL_DIR"] = str(spool)
        os.environ.update(env)
        sys.path.insert(0, str(ROOT / "backend"))
        from app.db import SessionLocal, engine
        from app.models import RealtimeEvent

        processes = []
        logs = []
        report = None

        def launch(process_env, name):
            log_path = temp_dir / f"{name}.log"
            log = log_path.open("w", encoding="utf-8")
            logs.append(log)
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", str(ROOT / "backend"),
                 "--host", "127.0.0.1", "--port", str(args.port), "--workers", "1", "--no-access-log"],
                cwd=ROOT, env=process_env, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            processes.append(process)
            return process, log_path

        try:
            first, first_log = launch(env, "before-crash")
            await wait_ready(first, base_url, first_log)
            async with httpx.AsyncClient(base_url=base_url, timeout=10) as api:
                response = await api.post("/api/v1/auth/token", data={"username": username, "password": password})
                if response.status_code != 200:
                    raise RuntimeError(f"Administrator login failed with HTTP {response.status_code}")
                login = response.json()
                if login["user"]["role"] != "admin":
                    raise RuntimeError("Recovery verification requires an administrator")
            async with connect(f"ws://127.0.0.1:{args.port}/api/v1/ws", open_timeout=10) as websocket:
                await websocket.send(json.dumps({"type": "authenticate", "token": login["access_token"]}))
                ready = json.loads(await asyncio.wait_for(websocket.recv(), 5))
                if ready.get("type") != "ready":
                    raise RuntimeError("WebSocket did not authenticate")
                async with asyncio.timeout(20):
                    while len(received) < args.events:
                        message = json.loads(await websocket.recv())
                        if message.get("type") == "measurement":
                            received.append(message["data"]["id"])
            # SIGKILL on POSIX / TerminateProcess on Windows: no shutdown flush.
            await stop_owned_process(first, crash=True)
            await wait_port_free(args.port)
            durable_after_crash = sum((spool / f"{identifier}.json").exists() for identifier in received)
            async with SessionLocal() as session:
                persisted_before_restart = await session.scalar(
                    select(func.count(RealtimeEvent.id)).where(RealtimeEvent.id.in_(received)))
            if durable_after_crash != len(received) or persisted_before_restart != 0:
                raise RuntimeError("Expected every received event to be durable and still uncommitted before restart")

            restart_env = dict(env, GENERATOR_ENABLED="false", BATCH_INTERVAL_SECONDS="1", BATCH_SIZE="100")
            second, second_log = launch(restart_env, "after-restart")
            await wait_ready(second, base_url, second_log)
            counts = {}
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                async with SessionLocal() as session:
                    rows = (await session.execute(
                        select(RealtimeEvent.id, func.count(RealtimeEvent.id))
                        .where(RealtimeEvent.id.in_(received)).group_by(RealtimeEvent.id))).all()
                    counts = {identifier: count for identifier, count in rows}
                if len(counts) == len(received) and not list(spool.glob("*.json")):
                    break
                await asyncio.sleep(.2)
            pending = len(list(spool.glob("*.json")))
            exactly_once = len(set(received)) == len(received) == len(counts) and all(count == 1 for count in counts.values())
            database_type = "MariaDB" if engine.dialect.is_mariadb else "MySQL"
            database_version = ".".join(map(str, engine.dialect.server_version_info))
            report = {
                "timestamp": datetime.now(timezone.utc).isoformat(), "passed": exactly_once and pending == 0,
                "database": f"{database_type} {database_version}", "isolated_backend_port": args.port,
                "crash_method": ("TerminateProcess" if os.name == "nt" else "SIGKILL") + " before 60-second batch interval",
                "received_events": len(received), "durable_events_after_crash": durable_after_crash,
                "persisted_before_restart": persisted_before_restart, "recovered_unique_events": len(counts),
                "all_received_events_stored_exactly_once": exactly_once,
                "pending_events_after_recovery": pending, "duration_seconds": round(time.monotonic() - started, 3),
                "received_event_ids": received,
            }
            return report
        finally:
            try:
                for process in processes:
                    await stop_owned_process(process)
            finally:
                await engine.dispose()
                for log in logs:
                    log.close()
            await wait_port_free(args.port)
            if report is not None and report["passed"]:
                temporary.cleanup()
                report["owned_processes_stopped"] = True
                report["temporary_spool_removed"] = True
                report["port_released_after_crash_and_recovery"] = True
            else:
                print(f"Recovery artifacts preserved at {temp_dir}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001, help="Unused localhost port for the dedicated backend")
    parser.add_argument("--events", type=int, default=20, help="Number of pushed events to verify (1-100)")
    parser.add_argument("--output", default="test-results/restart.json", help="JSON report path")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or not 1 <= args.events <= 100:
        parser.error("Use --port 1024-65535 and --events 1-100")
    try:
        report = asyncio.run(run(args))
    except Exception as exc:
        # Third-party connection exceptions may contain private connection details.
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        report = {"timestamp": datetime.now(timezone.utc).isoformat(), "passed": False, "error": message}
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "received_event_ids"}, indent=2))
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
