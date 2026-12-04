"""A bounded, session-local WebSocket consumer with no Streamlit calls."""
from __future__ import annotations

from collections import deque
import json
import struct
import threading
import time
from typing import Any

import websocket


class RealtimeClient:
    def __init__(self, url: str, token: str, max_points: int = 600, idle_seconds: int = 45,
                 initial_snapshot: dict[str, Any] | None = None):
        previous = initial_snapshot or {}
        self.url = url
        self._token = token
        self._points: deque[dict[str, Any]] = deque(previous.get("points", []), maxlen=max_points)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_touch = time.monotonic()
        self._idle_seconds = idle_seconds
        self._status = "正在連線"
        self._threshold: float | None = previous.get("threshold")
        self._received = max(len(self._points), previous.get("received", 0))
        self._auth_failed = False
        self._connection: websocket.WebSocket | None = None
        self._thread = threading.Thread(target=self._run, name="monitor-websocket", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def touch(self) -> None:
        with self._lock:
            self._last_touch = time.monotonic()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"points": list(self._points), "status": self._status,
                    "threshold": self._threshold, "received": self._received,
                    "capacity": self._points.maxlen, "auth_failed": self._auth_failed}

    def stop(self) -> None:
        self._stop.set()
        connection = self._connection
        if connection is not None:
            try:
                connection.close(timeout=1)
            except Exception:
                pass
        self._thread.join(timeout=2)
        self._token = ""

    def _set_status(self, value: str) -> None:
        with self._lock:
            self._status = value

    def _authentication_failed(self) -> None:
        with self._lock:
            self._auth_failed = True
            self._status = "登入已失效，請重新登入"

    def _active(self) -> bool:
        with self._lock:
            touched = self._last_touch
        return not self._stop.is_set() and time.monotonic() - touched < self._idle_seconds

    def _run(self) -> None:
        delay = 1
        try:
            while self._active():
                connection = None
                try:
                    self._set_status("正在連線")
                    connection = websocket.create_connection(self.url, timeout=5, enable_multithread=True)
                    self._connection = connection
                    connection.send(json.dumps({"type": "authenticate", "token": self._token}))
                    connection.settimeout(1)
                    while self._active():
                        try:
                            opcode, payload = connection.recv_data(control_frame=True)
                        except websocket.WebSocketTimeoutException:
                            continue
                        if opcode == websocket.ABNF.OPCODE_CLOSE:
                            code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                            if code in (4001, 4003, 4401, 4403, 1008):
                                self._authentication_failed()
                                return
                            raise websocket.WebSocketConnectionClosedException()
                        if opcode != websocket.ABNF.OPCODE_TEXT:
                            continue
                        message = json.loads(payload)
                        if message.get("type") == "ready":
                            with self._lock:
                                self._status = "已連線"
                                self._threshold = message.get("threshold")
                            delay = 1
                        elif message.get("type") == "measurement":
                            point = message.get("data", {})
                            if all(key in point for key in ("id", "value", "category", "timestamp")):
                                with self._lock:
                                    if not any(item["id"] == point["id"] for item in self._points):
                                        self._points.append(point)
                                        self._received += 1
                                    self._status = "已連線"
                        elif message.get("type") == "error":
                            self._set_status("監控服務回報錯誤，正在重試")
                except websocket.WebSocketBadStatusException as exc:
                    if exc.status_code in (401, 403):
                        self._authentication_failed()
                        return
                    self._set_status("連線中斷，正在重試")
                except (OSError, ValueError, websocket.WebSocketException):
                    self._set_status("連線中斷，正在重試")
                finally:
                    self._connection = None
                    if connection:
                        connection.close(timeout=1)
                if self._stop.wait(delay):
                    break
                delay = min(delay * 2, 15)
        finally:
            self._token = ""
            if self._stop.is_set():
                self._set_status("已停止")
            elif not self._auth_failed and not self._active():
                self._set_status("閒置連線已關閉")
