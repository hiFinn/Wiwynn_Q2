"""Actual Chromium/Streamlit acceptance flow against a running Compose or native app.

Run: python tests/browser_acceptance.py --url http://127.0.0.1:8501 \
     --api-url http://127.0.0.1:8000 --output test-results/browser.json
Requires playwright + `python -m playwright install chromium`.
Creates an isolated UI-registered user and synthetic category, then removes its
records and disables the account. Never writes credentials, JWTs or browser traces.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
import traceback
from uuid import uuid4

from dotenv import dotenv_values
from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright
import requests


class Acceptance:
    def __init__(self, url, api_url, admin_name, admin_password):
        self.url = url.rstrip("/")
        self.api_url = api_url.rstrip("/") + "/api/v1"
        self.admin_name = admin_name
        self.admin_password = admin_password
        suffix = uuid4().hex[:12]
        self.username = f"browser_{suffix}"
        self.password = secrets.token_urlsafe(24)
        self.category = f"browser_{suffix}"
        self.admin_token = ""
        self.user_id = None
        self.page = None
        self.current_case = "initialization"
        self.cases = []
        self.cleanup_result = {}

    def api(self, method, path, **kwargs):
        response = requests.request(method, self.api_url + path,
                                    headers={"Authorization": f"Bearer {self.admin_token}"},
                                    timeout=(5, 20), **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    def authenticate_admin(self):
        response = requests.post(self.api_url + "/auth/token", data={
            "username": self.admin_name, "password": self.admin_password,
        }, timeout=(5, 20))
        response.raise_for_status()
        self.admin_token = response.json()["access_token"]

    def run_case(self, name, action):
        self.current_case = name
        print(f"Running browser case: {name}", flush=True)
        started = time.monotonic()
        action()
        self.cases.append({"name": name, "status": "passed", "seconds": round(time.monotonic() - started, 2)})
        print(f"Passed browser case: {name}", flush=True)

    def wait_for(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.2)
        raise AssertionError(f"Timed out in acceptance step: {self.current_case}")

    def record_page(self):
        return self.api("GET", "/records", params={"category": self.category, "page_size": 100})

    def wait_count(self, expected):
        self.wait_for(lambda: self.record_page()["total"] == expected)

    def wait_for_app_idle(self):
        expect(self.page.get_by_test_id("stApp")).to_have_attribute("data-test-script-state", "notRunning")
        expect(self.page.locator('[data-stale="true"]')).to_have_count(0)

    def rerun(self, action):
        """Observe a real script cycle, including runs too fast for polling to see."""
        self.wait_for_app_idle()
        self.page.evaluate("""() => {
            const app = document.querySelector('[data-testid="stApp"]');
            const state = { sawRunning: false, completed: false };
            window.__browserAcceptanceRerun = state;
            const observer = new MutationObserver(records => {
                const current = app.getAttribute('data-test-script-state');
                // oldValue also captures a complete running→notRunning cycle
                // delivered in one MutationObserver callback.
                if (current === 'running' || records.some(record => record.oldValue === 'running')) {
                    state.sawRunning = true;
                }
                if (state.sawRunning && current === 'notRunning') state.completed = true;
            });
            observer.observe(app, { attributes: true, attributeOldValue: true,
                attributeFilter: ['data-test-script-state'] });
            window.__browserAcceptanceObserver = observer;
        }""")
        try:
            action()
            self.page.wait_for_function("window.__browserAcceptanceRerun.completed === true")
            self.wait_for_app_idle()
        finally:
            self.page.evaluate("""() => {
                window.__browserAcceptanceObserver.disconnect();
                delete window.__browserAcceptanceObserver;
                delete window.__browserAcceptanceRerun;
            }""")

    def paginate_to(self, number):
        self.wait_for_app_idle()
        field = self.page.get_by_role("spinbutton", name="頁碼", exact=True)
        expect(field).to_have_count(1)
        current = int(field.input_value())
        while current != number:
            step = 1 if number > current else -1
            control = self.page.get_by_test_id("stNumberInput").filter(has=field)
            expect(control).to_have_count(1)
            # One click commits the page change; fill followed by Enter can cross
            # a Streamlit rerender and resolve both old and replacement inputs.
            self.rerun(lambda: control.get_by_role("button", name="Increment" if step > 0 else "Decrement", exact=True).click())
            current += step
            expect(field).to_have_count(1)
            expect(field).to_have_value(str(current))

    def users(self):
        result = []
        page = 1
        while True:
            response = self.api("GET", "/users", params={"page": page, "page_size": 100})
            result.extend(response["items"])
            if len(result) >= response["total"]:
                return result
            page += 1

    def goto_section(self, title):
        self.page.get_by_role("link", name=re.compile(re.escape(title))).click()
        expect(self.page.get_by_role("heading", name=title, exact=True)).to_be_visible()

    def select(self, label, option, scope=None):
        scope = scope or self.page
        scope.get_by_role("combobox", name=label, exact=True).click()
        self.page.get_by_role("option", name=option, exact=True).click()

    def check(self, label, scope=None):
        scope = scope or self.page
        control = scope.get_by_role("checkbox", name=label, exact=True)
        if not control.is_checked():
            # Streamlit's styled label overlays the native input; click its visible label.
            scope.get_by_text(label, exact=True).click()
        expect(control).to_be_checked()

    def radio(self, label):
        self.page.get_by_text(label, exact=True).click()
        expect(self.page.get_by_role("radio", name=label, exact=True)).to_be_checked()

    def register(self):
        self.page.goto(self.url)
        self.page.get_by_role("tab", name="註冊帳號", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="註冊帳號", exact=True)
        panel.get_by_role("textbox", name="帳號", exact=True).fill(self.username)
        panel.get_by_label("密碼（至少 12 個字元）", exact=True).fill(self.password)
        panel.get_by_label("再次輸入密碼", exact=True).fill(self.password)
        panel.get_by_role("button", name="建立帳號", exact=True).click()
        expect(self.page.get_by_text("帳號已建立，請切換至登入頁籤。", exact=True)).to_be_visible()
        account = next(user for user in self.users() if user["username"] == self.username)
        self.user_id = account["id"]
        assert account["role"] == "user"

    def login(self, username=None, password=None):
        self.page.get_by_role("tab", name="登入", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="登入", exact=True)
        panel.get_by_role("textbox", name="帳號", exact=True).fill(username or self.username)
        panel.get_by_label("密碼", exact=True).fill(password or self.password)
        panel.get_by_role("button", name="登入工作台", exact=True).click()
        expect(self.page.get_by_role("heading", name="即時監控", exact=True)).to_be_visible()

    def logout(self):
        self.page.get_by_role("button", name="登出", exact=True).click()
        expect(self.page.get_by_role("button", name="登入工作台", exact=True)).to_be_visible()
        expect(self.page.get_by_role("link", name=re.compile("資料管理|資料分析|系統管理"))).to_have_count(0)

    def assert_admin_token_revoked(self):
        response = requests.get(self.api_url + "/users/me",
                                headers={"Authorization": f"Bearer {self.admin_token}"}, timeout=(5, 20))
        assert response.status_code == 401, "UI logout must revoke the earlier admin API session"

    def live_chart(self):
        received = self.page.get_by_text(re.compile(r"^已接收 [\d,]+ 筆$"))
        expect(received).to_be_visible()

        def count():
            return int(re.search(r"[\d,]+", received.inner_text()).group().replace(",", ""))

        before = count()
        self.wait_for(lambda: count() >= before + 3, timeout=20)
        expect(self.page.get_by_role("heading", name="數值趨勢", exact=True)).to_be_visible()
        expect(self.page.get_by_role("heading", name="各分類平均值", exact=True)).to_be_visible()
        charts = self.page.locator('[data-testid="stVegaLiteChart"], [data-testid="stArrowVegaLiteChart"]')
        expect(charts).to_have_count(2)
        # These are browser-visible live updates, not just the backend socket test.
        assert count() > before

    def create_record(self):
        self.goto_section("資料管理")
        self.page.get_by_role("tab", name="新增資料", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="新增資料", exact=True)
        panel.get_by_role("textbox", name="標題", exact=True).fill("Browser created record")
        panel.get_by_role("spinbutton", name="數值", exact=True).fill("42.5")
        panel.get_by_role("textbox", name="分類", exact=True).fill(self.category)
        panel.get_by_role("button", name="新增資料", exact=True).click()
        expect(self.page.get_by_text("資料已新增。", exact=True)).to_be_visible()
        self.wait_count(1)

    def upload(self, kind):
        self.page.get_by_role("tab", name="批次匯入", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="批次匯入", exact=True)
        now = datetime.now(timezone.utc)
        if kind == "csv":
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=["title", "value", "category", "timestamp"])
            writer.writeheader()
            for index in range(23):
                writer.writerow({"title": f"CSV row {index:02d}", "value": index,
                                 "category": self.category, "timestamp": (now - timedelta(seconds=index)).isoformat()})
            content = buffer.getvalue().encode("utf-8")
            count, total, mime = 23, 24, "text/csv"
        else:
            content = json.dumps([{"title": f"JSON row {index}", "value": 100 + index,
                                   "category": self.category, "timestamp": now.isoformat()} for index in range(2)]).encode()
            count, total, mime = 2, 26, "application/json"
        panel.locator('input[type="file"]').set_input_files({"name": f"sample.{kind}", "mimeType": mime, "buffer": content})
        expect(panel.get_by_text(f"sample.{kind}", exact=True)).to_be_visible()
        panel.get_by_role("button", name="驗證並匯入", exact=True).click()
        expect(self.page.get_by_text(f"成功匯入 {count} 筆資料。", exact=True)).to_be_visible()
        self.wait_count(total)

    def filter_and_paginate(self):
        self.page.get_by_placeholder("留空表示全部分類", exact=True).fill(self.category)
        self.rerun(lambda: self.page.get_by_role("button", name="套用篩選", exact=True).click())
        expect(self.page.get_by_text(re.compile(r"^共 26 筆資料 · 第 1 頁"))).to_be_visible()
        self.paginate_to(2)
        expect(self.page.get_by_text(re.compile(r"^共 26 筆資料 · 第 2 頁"))).to_be_visible()
        self.page.get_by_role("textbox", name="標題關鍵字", exact=True).fill("Browser created record")
        self.rerun(lambda: self.page.get_by_role("button", name="套用篩選", exact=True).click())
        expect(self.page.get_by_text(re.compile(r"^共 1 筆資料 · 第 1 頁"))).to_be_visible()

    def edit_and_delete(self):
        self.page.get_by_role("tab", name="修改／刪除", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="修改／刪除", exact=True)
        panel.get_by_role("textbox", name="標題", exact=True).fill("Browser edited record")
        panel.get_by_role("spinbutton", name="數值", exact=True).fill("84.25")
        panel.get_by_role("button", name="儲存修改", exact=True).click()
        expect(self.page.get_by_text("資料已更新。", exact=True)).to_be_visible()
        self.wait_for(lambda: any(row["title"] == "Browser edited record" and row["value"] == 84.25 for row in self.record_page()["items"]))
        # Editing changed the title, so update the active search before deleting.
        self.page.get_by_role("textbox", name="標題關鍵字", exact=True).fill("Browser edited record")
        self.rerun(lambda: self.page.get_by_role("button", name="套用篩選", exact=True).click())
        self.page.get_by_role("tab", name="修改／刪除", exact=True).click()
        panel = self.page.get_by_role("tabpanel", name="修改／刪除", exact=True)
        panel.get_by_text("刪除此筆資料", exact=True).click()
        self.check("我確認刪除此筆資料", panel)
        panel.get_by_role("button", name="刪除資料", exact=True).click()
        expect(self.page.get_by_text("資料已刪除。", exact=True)).to_be_visible()
        self.wait_count(25)

    def analytics_excel(self):
        self.goto_section("資料分析")
        self.page.get_by_role("textbox", name="分類", exact=True).fill(self.category)
        self.check("限定時間範圍")
        self.rerun(lambda: self.page.get_by_role("button", name="套用篩選", exact=True).click())
        expect(self.page.get_by_role("heading", name="分類統計", exact=True)).to_be_visible()
        for label, value in {"資料筆數": "25", "數值總和": "454.00", "平均值": "18.16", "最大值": "101.00", "最小值": "0.00"}.items():
            metric = self.page.get_by_test_id("stMetric").filter(has=self.page.get_by_text(label, exact=True))
            expect(metric.get_by_test_id("stMetricValue")).to_have_text(value)
        self.page.get_by_role("button", name="準備 Excel 報表", exact=True).click()
        with self.page.expect_download() as download_info:
            self.page.get_by_role("button", name="下載 Excel", exact=True).click()
        download = download_info.value
        assert download.suggested_filename.endswith(".xlsx")
        # Playwright's temporary path intentionally has no extension.
        workbook = load_workbook(io.BytesIO(Path(download.path()).read_bytes()), read_only=True)
        try:
            rows = list(workbook["Data"].values)
            assert rows[0] == ("id", "title", "value", "category", "timestamp_utc", "owner_id")
            assert len(rows) == 26
            assert all(row[3] == self.category for row in rows[1:])
            assert sum(float(row[2]) for row in rows[1:]) == sum(range(23)) + 201
        finally:
            workbook.close()

    def admin_sections_and_role(self):
        self.logout()
        self.login(self.admin_name, self.admin_password)
        self.goto_section("系統管理")
        users = self.users()
        position = next(index for index, user in enumerate(users) if user["id"] == self.user_id)
        desired_page = position // 20 + 1
        if desired_page != 1:
            self.paginate_to(desired_page)
        self.select("選擇使用者", f"{self.username} · #{self.user_id}")
        self.select("角色", "檢視者")
        self.page.get_by_role("button", name="儲存權限", exact=True).click()
        expect(self.page.get_by_text("使用者權限已更新。", exact=True)).to_be_visible()
        assert next(user for user in self.users() if user["id"] == self.user_id)["role"] == "viewer"
        self.radio("系統日誌")
        expect(self.page.get_by_role("button", name="查詢日誌", exact=True)).to_be_visible()
        self.page.get_by_role("textbox", name="操作類型", exact=True).fill("auth.login")
        self.page.get_by_role("button", name="查詢日誌", exact=True).click()
        expect(self.page.get_by_text(re.compile(r"^共 [\d,]+ 筆系統操作記錄$"))).to_be_visible()
        self.radio("資料庫狀態")
        expect(self.page.get_by_text("資料庫連線正常", exact=True)).to_be_visible()
        self.radio("即時歷史")
        expect(self.page.get_by_text(re.compile(r"^共 [\d,]+ 筆已持久化資料"))).to_be_visible()
        self.logout()
        self.assert_admin_token_revoked()

    def viewer_permissions(self):
        self.login()
        expect(self.page.get_by_role("link", name=re.compile("系統管理"))).to_have_count(0)
        self.goto_section("資料管理")
        expect(self.page.get_by_text("目前為檢視者權限，可在資料分析頁下載 Excel。", exact=True)).to_be_visible()
        for title in ("新增資料", "修改／刪除", "批次匯入"):
            expect(self.page.get_by_role("tab", name=title, exact=True)).to_have_count(0)
        self.analytics_excel()
        self.logout()

    def cleanup(self):
        # All mutations are scoped to this run's unique category and username.
        # The UI admin logout revokes all older tokens for that account.
        self.authenticate_admin()
        removed = 0
        for row in self.record_page()["items"]:
            self.api("DELETE", f"/records/{row['id']}")
            removed += 1
        account = next((user for user in self.users() if user["username"] == self.username), None)
        if account is not None:
            self.api("PATCH", f"/users/{account['id']}", json={"is_active": False})
        self.cleanup_result = {"removed_records": removed, "test_account_disabled": account is not None}

    def sanitize(self, value):
        for secret in (self.admin_password, self.password, self.admin_token):
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("SMOKE_FRONTEND_URL", "http://127.0.0.1:8501"))
    parser.add_argument("--api-url", default=os.getenv("SMOKE_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--output", type=Path, default=Path("test-results/browser.json"))
    args = parser.parse_args()
    values = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    admin_name = os.getenv("SMOKE_ADMIN_USERNAME") or values.get("ADMIN_USERNAME", "admin")
    admin_password = os.getenv("SMOKE_ADMIN_PASSWORD") or values.get("ADMIN_PASSWORD", "")
    run = Acceptance(args.url, args.api_url, admin_name, admin_password)
    report = {"status": "failed", "started_at": datetime.now(timezone.utc).isoformat(), "cases": run.cases,
              "fixture_username": run.username, "fixture_category": run.category}
    started = time.monotonic()
    try:
        if not admin_password:
            raise RuntimeError("Set SMOKE_ADMIN_PASSWORD or create .env with ADMIN_PASSWORD")
        run.authenticate_admin()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 1000}, timezone_id="Asia/Taipei")
            page = context.new_page()
            page.set_default_timeout(20000)
            expect.set_options(timeout=15000)
            run.page = page
            report["browser"] = {"name": "chromium", "version": browser.version}
            try:
                run.run_case("register_user_through_ui", run.register)
                run.run_case("login_through_ui", run.login)
                run.run_case("live_websocket_chart_updates", run.live_chart)
                run.run_case("create_record_through_ui", run.create_record)
                run.run_case("upload_csv_through_ui", lambda: run.upload("csv"))
                run.run_case("upload_json_through_ui", lambda: run.upload("json"))
                run.run_case("filters_and_pagination_through_ui", run.filter_and_paginate)
                run.run_case("edit_and_delete_through_ui", run.edit_and_delete)
                run.run_case("analytics_excel_download", run.analytics_excel)
                run.run_case("admin_sections_and_role_change", run.admin_sections_and_role)
                run.run_case("viewer_restrictions_download_and_logout", run.viewer_permissions)
            finally:
                context.close()
                browser.close()
        report["status"] = "passed"
    except Exception as exc:
        report["failed_case"] = run.current_case
        report["error_type"] = type(exc).__name__
        report["error"] = run.sanitize(str(exc))[:2000]
        print(run.sanitize(traceback.format_exc()), file=sys.stderr)
    finally:
        if run.admin_token:
            try:
                run.cleanup()
            except Exception as exc:
                report["status"] = "failed"
                report["cleanup_error"] = run.sanitize(str(exc))[:500]
        report["cleanup"] = run.cleanup_result
        report["duration_seconds"] = round(time.monotonic() - started, 2)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "passed_cases": len(run.cases), "report": str(args.output)}, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
