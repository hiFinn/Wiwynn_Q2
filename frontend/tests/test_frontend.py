"""UI contracts and WebSocket lifecycle; no running backend is required."""
from __future__ import annotations

from pathlib import Path
import queue
import sys
import time

import pytest
from streamlit.testing.v1 import AppTest
import websocket

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import ApiClient, ApiError  # noqa: E402
from realtime_client import RealtimeClient  # noqa: E402


USER = {"id": 1, "username": "admin", "role": "admin", "is_active": True, "created_at": "2026-12-03T00:00:00Z"}
RECORD = {"id": 1, "title": "Sensor", "value": 30.0, "category": "cpu", "timestamp": "2026-12-03T10:00:00Z", "owner_id": 1}


@pytest.fixture
def api_stub(monkeypatch):
    calls = []

    def request(self, method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path == "/auth/token":
            return {"access_token": "fake", "user": USER}
        if path == "/users/me":
            return USER
        if path == "/records":
            return {"items": [RECORD], "total": 1}
        if path == "/users":
            return {"items": [USER, dict(USER, id=2, username="user", role="user")], "total": 2}
        if path == "/admin/logs":
            return {"items": [{"id": 1, "action": "login", "user_id": 1, "created_at": "2026-12-03T00:00:00Z"}], "total": 1}
        if path == "/admin/database":
            return {"status": "ok", "pool": {"size": 10}}
        if path == "/admin/realtime-history":
            return {"items": [dict(RECORD, anomaly=False)], "total": 1}
        if path == "/analytics/summary":
            return {"count": 1, "total": 30, "average": 30, "minimum": 30, "maximum": 30}
        if path == "/analytics/categories":
            return [{"category": "cpu", "count": 1, "total": 30, "average": 30, "minimum": 30, "maximum": 30}]
        if path == "/analytics/trends":
            return [{"timestamp": "2026-12-03T10:00:00Z", "count": 1, "total": 30, "average": 30}]
        if path == "/analytics/export":
            return b"fake-xlsx"
        return {}

    monkeypatch.setattr(ApiClient, "request", request)
    return calls


class FakeRealtime:
    alive = True

    def __init__(self, *args, **kwargs):
        pass

    def touch(self):
        pass

    def stop(self):
        pass

    def snapshot(self):
        return {"status": "connected", "threshold": 80, "received": 2,
                "points": [dict(RECORD, id="a", anomaly=False), dict(RECORD, id="b", value=90.0, anomaly=True)]}


def view(name, user=None):
    source = f"import streamlit as st\nfrom views import {name}\nst.session_state['token']='fake'\nst.session_state['user']={user or USER!r}\n{name}()\n"
    return AppTest.from_string(source).run(timeout=15)


def test_login_opens_monitor_and_logout_clears_session(api_stub, monkeypatch):
    monkeypatch.setattr("views.RealtimeClient", FakeRealtime)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=15)
    assert not app.exception
    app.text_input(key="login_username").input("admin")
    app.text_input(key="login_password").input("password123")
    app.button[0].click().run(timeout=15)
    assert not app.exception
    assert app.session_state["user"]["username"] == "admin"
    assert len(app.metric) == 4
    next(button for button in app.button if button.label == "登出").click().run(timeout=15)
    assert not app.exception
    assert "token" not in app.session_state
    assert app.text_input(key="login_username")
    assert not app.sidebar.button
    assert any(method == "POST" and path == "/auth/logout" for method, path, _ in api_stub)


@pytest.mark.parametrize("name", ["records_page", "analytics_page", "admin_page"])
def test_page_renders_with_api_contract(api_stub, name):
    app = view(name)
    assert not app.exception
    assert app.title


def test_viewer_has_no_write_controls_and_cannot_open_admin(api_stub):
    viewer = dict(USER, id=3, role="viewer")
    app = view("records_page", viewer)
    assert not app.exception
    assert not app.tabs
    app = view("admin_page", viewer)
    assert not app.exception
    assert app.error
    assert not any(path == "/users" for _, path, _ in api_stub)


def test_admin_all_sections_render(api_stub):
    app = view("admin_page")
    for label in app.radio[0].options:
        app.radio[0].set_value(label).run(timeout=15)
        assert not app.exception


def test_records_render_mixed_imported_and_manual_timestamp_precision(monkeypatch):
    records = [dict(RECORD, id=index + 1, timestamp=timestamp) for index, timestamp in enumerate([
        "2026-12-03T10:00:00.123456Z", "2026-12-03T10:00:00Z", "2026-12-03T19:00:00+08:00",
    ])]
    monkeypatch.setattr(ApiClient, "request", lambda *args, **kwargs: {"items": records, "total": 3})
    app = view("records_page", dict(USER, role="viewer"))
    assert not app.exception
    assert app.dataframe[0].value["時間（臺北）"].tolist() == [
        "2026-12-03 18:00:00", "2026-12-03 18:00:00", "2026-12-03 19:00:00",
    ]


def test_changed_analysis_filters_discard_old_download(api_stub):
    app = view("analytics_page")
    next(button for button in app.button if button.label == "準備 Excel 報表").click().run(timeout=15)
    assert app.session_state["export_bytes"] == b"fake-xlsx"
    app.text_input(key="analytics_category").input("temperature")
    next(button for button in app.button if button.label == "套用篩選").click().run(timeout=15)
    assert not app.exception
    assert "export_bytes" not in app.session_state
    assert any(path == "/analytics/summary" and kwargs.get("params", {}).get("category") == "temperature" for _, path, kwargs in api_stub)


def test_revoked_session_discards_private_state(monkeypatch):
    def revoked(self, method, path, **kwargs):
        raise ApiError("Session is no longer valid", 401)

    monkeypatch.setattr(ApiClient, "request", revoked)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"))
    app.session_state["token"] = "revoked-token"
    app.session_state["user"] = USER
    app.session_state["export_bytes"] = b"previous-download"
    app.run(timeout=15)
    assert not app.exception
    assert "token" not in app.session_state
    assert "export_bytes" not in app.session_state


def test_offline_logout_still_clears_local_session(api_stub, monkeypatch):
    monkeypatch.setattr("views.RealtimeClient", FakeRealtime)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=15)
    app.text_input(key="login_username").input("admin")
    app.text_input(key="login_password").input("password123")
    app.button[0].click().run(timeout=15)
    original = ApiClient.request

    def offline_logout(self, method, path, **kwargs):
        if path == "/auth/logout":
            raise ApiError("offline")
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(ApiClient, "request", offline_logout)
    next(button for button in app.button if button.label == "登出").click().run(timeout=15)
    assert not app.exception
    assert "token" not in app.session_state
    assert app.warning


def test_websocket_keeps_bounded_buffer_and_releases_thread(monkeypatch):
    import json

    messages = queue.Queue()
    messages.put({"type": "ready", "threshold": 80})
    for i in range(5):
        messages.put({"type": "measurement", "data": dict(RECORD, id=str(i), anomaly=False)})
    sent = []

    class Connection:
        def send(self, payload):
            sent.append(json.loads(payload))

        def settimeout(self, value):
            pass

        def recv_data(self, **kwargs):
            try:
                return websocket.ABNF.OPCODE_TEXT, json.dumps(messages.get(timeout=0.01)).encode()
            except queue.Empty:
                raise websocket.WebSocketTimeoutException()

        def close(self, **kwargs):
            pass

    monkeypatch.setattr(websocket, "create_connection", lambda *args, **kwargs: Connection())
    client = RealtimeClient("ws://example.test/api/v1/ws", "test-token", max_points=2)
    deadline = time.monotonic() + 2
    while client.snapshot()["received"] < 5 and time.monotonic() < deadline:
        time.sleep(0.01)
    snapshot = client.snapshot()
    client.stop()
    assert snapshot["received"] == 5
    assert [point["id"] for point in snapshot["points"]] == ["3", "4"]
    assert sent == [{"type": "authenticate", "token": "test-token"}]
    assert not client.alive
    assert client._token == ""


def wait_until(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate()


def websocket_connection(messages):
    """Transport double; the actual RealtimeClient worker performs all lifecycle work."""
    import json

    incoming = queue.Queue()
    for message in messages:
        incoming.put(message)

    class Connection:
        def send(self, payload):
            pass

        def settimeout(self, value):
            pass

        def recv_data(self, **kwargs):
            try:
                message = incoming.get(timeout=0.005)
                if isinstance(message, tuple):
                    return message
                return websocket.ABNF.OPCODE_TEXT, json.dumps(message).encode()
            except queue.Empty:
                raise websocket.WebSocketTimeoutException()

        def close(self, **kwargs):
            pass

    return Connection()


def fragment_app(client, *, token="fake", paused=False):
    app = AppTest.from_string("from views import monitor_fragment\nmonitor_fragment()\n")
    if token:
        app.session_state["token"] = token
    app.session_state["monitor_paused"] = paused
    app.session_state["realtime_client"] = client
    return app.run(timeout=15)


def test_fragment_recovers_real_idle_worker_and_preserves_bounded_window(monkeypatch):
    connections = []

    def connect(*args, **kwargs):
        ids = ["0", "1"] if not connections else ["1", "2"]
        connection = websocket_connection([{"type": "ready", "threshold": 80}] + [
            {"type": "measurement", "data": dict(RECORD, id=value, anomaly=False)} for value in ids
        ])
        connections.append(connection)
        return connection

    monkeypatch.setattr(websocket, "create_connection", connect)
    original = RealtimeClient("ws://example.test/ws", "fake", max_points=2, idle_seconds=0.03)
    wait_until(lambda: not original.alive)
    assert original.snapshot()["status"] == "閒置連線已關閉"
    assert original.snapshot()["received"] == 2
    app = fragment_app(original)
    replacement = app.session_state["realtime_client"]
    try:
        assert not app.exception
        assert replacement is not original
        wait_until(lambda: replacement.snapshot()["received"] == 3)
        assert [point["id"] for point in replacement.snapshot()["points"]] == ["1", "2"]
        assert replacement.snapshot()["capacity"] == 2
        app.run(timeout=15)
        assert len(connections) == 2
        assert replacement.alive
    finally:
        replacement.stop()


def test_fragment_never_retries_real_terminal_auth_failure(monkeypatch):
    import struct

    connections = []

    def connect(*args, **kwargs):
        connection = websocket_connection([(websocket.ABNF.OPCODE_CLOSE, struct.pack("!H", 4401))])
        connections.append(connection)
        return connection

    monkeypatch.setattr(websocket, "create_connection", connect)
    client = RealtimeClient("ws://example.test/ws", "expired")
    wait_until(lambda: not client.alive)
    app = fragment_app(client, token="expired")
    app.run(timeout=15)
    assert not app.exception
    assert app.error
    assert len(connections) == 1
    assert app.session_state["realtime_client"] is client
    assert client.snapshot()["auth_failed"]


@pytest.mark.parametrize("token,paused", [("fake", True), ("", False)])
def test_late_fragment_after_pause_or_logout_closes_worker_without_reconnect(monkeypatch, token, paused):
    connections = []

    def connect(*args, **kwargs):
        connection = websocket_connection([{"type": "ready", "threshold": 80}])
        connections.append(connection)
        return connection

    monkeypatch.setattr(websocket, "create_connection", connect)
    client = RealtimeClient("ws://example.test/ws", "fake")
    wait_until(lambda: client.snapshot()["status"] == "已連線")
    app = fragment_app(client, token=token, paused=paused)
    assert not app.exception
    assert not client.alive
    assert "realtime_client" not in app.session_state
    assert len(connections) == 1
