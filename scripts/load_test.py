"""Measure authenticated WebSocket fan-out against an already running deployment.

Set GENERATOR_INTERVAL_SECONDS=0.1 and restart backend before the 10 events/s run.
This script reports measured results; it does not manufacture or bypass production
ingestion. It never prints credentials or writes them into command-line arguments.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import statistics
import time
from urllib.parse import urlsplit, urlunsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


async def run(args):
    password = os.environ.get("LOAD_PASSWORD") or getpass.getpass("登入密碼：")
    async with httpx.AsyncClient(base_url=args.url, timeout=20) as client:
        response = await client.post("/api/v1/auth/token", data={"username": args.username, "password": password})
        response.raise_for_status()
        token = response.json()["access_token"]

    parsed = urlsplit(args.url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must be http:// or https://")
    ws_url = urlunsplit(("wss" if parsed.scheme == "https" else "ws", parsed.netloc, "/api/v1/ws", "", ""))
    all_connected = asyncio.Event()
    ready_count = 0
    ready_lock = asyncio.Lock()
    start_at = 0.0

    async def subscriber(index):
        nonlocal ready_count, start_at
        latencies = []
        identifiers = set()
        duplicates = 0
        async with connect(ws_url, open_timeout=15, max_queue=2048) as socket:
            await socket.send(json.dumps({"type": "authenticate", "token": token}))
            first = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
            if first.get("type") != "ready":
                raise RuntimeError(f"Subscriber {index}: expected ready message")
            async with ready_lock:
                ready_count += 1
                if ready_count == args.clients:
                    start_at = time.monotonic()
                    all_connected.set()
            await asyncio.wait_for(all_connected.wait(), timeout=30)
            deadline = start_at + args.duration
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    message = json.loads(await asyncio.wait_for(socket.recv(), timeout=remaining))
                except TimeoutError:
                    break
                if message.get("type") != "measurement":
                    continue
                event = message["data"]
                if event["id"] in identifiers:
                    duplicates += 1
                    continue
                identifiers.add(event["id"])
                emitted = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
                latencies.append(max(0, (datetime.now(timezone.utc) - emitted).total_seconds() * 1000))
        return {"client": index, "received": len(identifiers), "events_per_second": round(len(identifiers) / args.duration, 2), "duplicates": duplicates, "latencies": latencies}

    results = await asyncio.gather(*(subscriber(i + 1) for i in range(args.clients)))
    latency_values = sorted(value for result in results for value in result.pop("latencies"))
    minimum_rate = min(result["received"] / args.duration for result in results)
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "clients": args.clients,
        "duration_seconds": args.duration,
        "target_events_per_second_per_client": args.expected_rate,
        "minimum_ratio": args.minimum_ratio,
        "minimum_events_per_second_per_client": round(minimum_rate, 2),
        "latency_median_ms": round(statistics.median(latency_values), 2) if latency_values else None,
        "latency_p95_ms": round(latency_values[min(len(latency_values) - 1, int(len(latency_values) * .95))], 2) if latency_values else None,
        "clients_detail": results,
        "passed": minimum_rate >= args.expected_rate * args.minimum_ratio and all(result["duplicates"] == 0 for result in results),
        "note": "Latency depends on synchronized client/server clocks. No reconnects are hidden by this test.",
    }
    formatted = json.dumps(report, indent=2, ensure_ascii=False)
    print(formatted)
    if args.output:
        Path(args.output).write_text(formatted + "\n", encoding="utf-8")
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("API_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--username", default=os.environ.get("LOAD_USERNAME", "user"))
    parser.add_argument("--clients", type=int, default=20)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--expected-rate", type=float, default=10)
    parser.add_argument("--minimum-ratio", type=float, default=.95)
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args()
    if not 1 <= args.clients <= 200 or args.duration < 5 or args.expected_rate <= 0 or not 0 < args.minimum_ratio <= 1:
        parser.error("clients: 1..200, duration >= 5, expected-rate > 0, minimum-ratio: (0, 1]")
    try:
        raise SystemExit(asyncio.run(run(args)))
    except (httpx.HTTPError, TimeoutError, OSError, RuntimeError, ValueError, ConnectionClosed) as error:
        # Do not print request headers, response bodies, or the token.
        print(f"Load test failed: {type(error).__name__}: {error}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
