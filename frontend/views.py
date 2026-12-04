"""Streamlit pages for records, live monitoring, analytics and administration."""
from __future__ import annotations

from datetime import datetime, time as daytime, timedelta, timezone
import json
import os
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import streamlit as st

from api import ApiClient, ApiError, websocket_url
from realtime_client import RealtimeClient


DISPLAY_TZ = ZoneInfo(os.getenv("DISPLAY_TIMEZONE", "Asia/Taipei"))
ROLE_LABELS = {"admin": "管理員", "user": "一般使用者", "viewer": "檢視者"}


def api() -> ApiClient:
    return ApiClient(st.session_state.get("token", ""))


def stop_monitor() -> None:
    client = st.session_state.pop("realtime_client", None)
    if client:
        client.stop()


def clear_session() -> None:
    stop_monitor()
    for key in list(st.session_state):
        del st.session_state[key]


def page_heading(title: str, description: str) -> None:
    st.title(title)
    st.caption(description)


def local_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(DISPLAY_TZ)


def timestamp_input(prefix: str, default: datetime | None = None) -> str:
    default = default or datetime.now(DISPLAY_TZ)
    left, right = st.columns(2)
    selected_date = left.date_input("日期（臺北時間）", value=default.date(), key=f"{prefix}_date")
    selected_time = right.time_input("時間（臺北時間）", value=default.time().replace(tzinfo=None, microsecond=0), key=f"{prefix}_time")
    value = datetime.combine(selected_date, selected_time, DISPLAY_TZ)
    return value.astimezone(timezone.utc).isoformat()


def filters(prefix: str, *, search: bool = False, anomaly: bool = False) -> dict:
    with st.expander("查詢條件", expanded=True):
        with st.form(f"{prefix}_filters"):
            cols = st.columns(3 if search else 2)
            category = cols[0].text_input("分類", placeholder="留空表示全部分類", key=f"{prefix}_category")
            use_dates = cols[1].checkbox("限定時間範圍", key=f"{prefix}_use_dates")
            query = cols[2].text_input("標題關鍵字", key=f"{prefix}_q") if search else ""
            today = datetime.now(DISPLAY_TZ).date()
            dates = st.date_input("日期範圍（臺北時間）", value=(today - timedelta(days=30), today), key=f"{prefix}_dates")
            anomaly_value = st.selectbox("異常狀態", ["全部", "異常", "正常"], key=f"{prefix}_anomaly") if anomaly else "全部"
            apply = st.form_submit_button("套用篩選", type="primary")
        if apply or f"{prefix}_params" not in st.session_state:
            params: dict = {}
            if category.strip():
                params["category"] = category.strip()
            if query.strip():
                params["q"] = query.strip()
            if use_dates:
                if len(dates) != 2:
                    st.warning("請選擇開始與結束日期。")
                    return st.session_state.get(f"{prefix}_params", {})
                params["start"] = datetime.combine(dates[0], daytime.min, DISPLAY_TZ).astimezone(timezone.utc).isoformat()
                params["end"] = datetime.combine(dates[1], daytime.max, DISPLAY_TZ).astimezone(timezone.utc).isoformat()
            if anomaly_value != "全部":
                params["anomaly"] = anomaly_value == "異常"
            st.session_state[f"{prefix}_params"] = params
            if apply:
                st.session_state[f"{prefix}_page"] = 1
        return st.session_state[f"{prefix}_params"].copy()


def pagination(prefix: str, params: dict, *, sortable: bool = False) -> dict:
    cols = st.columns(4 if sortable else 2)
    params["page"] = cols[0].number_input("頁碼", min_value=1, step=1, key=f"{prefix}_page")
    params["page_size"] = cols[1].selectbox("每頁筆數", [20, 50, 100], key=f"{prefix}_page_size")
    if sortable:
        choices = {"時間": "timestamp", "數值": "value", "標題": "title"}
        params["sort_by"] = choices[cols[2].selectbox("排序欄位", list(choices), key=f"{prefix}_sort")]
        params["order"] = "desc" if cols[3].selectbox("排序方向", ["由大到小／新到舊", "由小到大／舊到新"], key=f"{prefix}_order") == "由大到小／新到舊" else "asc"
    return params


def data_table(items: list[dict], *, columns: list[str] | None = None) -> None:
    if not items:
        st.info("目前沒有符合條件的資料。")
        return
    frame = pd.DataFrame(items)
    if columns:
        frame = frame[[column for column in columns if column in frame.columns]]
    for column in ("timestamp", "created_at", "updated_at"):
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], format="ISO8601", utc=True).dt.tz_convert(DISPLAY_TZ).dt.strftime("%Y-%m-%d %H:%M:%S")
    frame = frame.rename(columns={"id": "ID", "title": "標題", "value": "數值", "category": "分類", "timestamp": "時間（臺北）", "owner_id": "建立者 ID", "anomaly": "異常", "created_at": "建立時間（臺北）", "updated_at": "更新時間（臺北）", "username": "帳號", "role": "角色", "is_active": "啟用", "action": "操作", "actor_id": "使用者 ID", "detail": "內容", "level": "等級", "resource_type": "資源類型", "resource_id": "資源 ID"})
    st.dataframe(frame, width="stretch", hide_index=True)


def login_page() -> None:
    stop_monitor()
    left, center, right = st.columns([1, 2, 1])
    with center:
        st.caption("PULSE / 即時資料分析與監控")
        st.title("讓資料狀態一目了然")
        st.write("集中管理資料、追蹤即時指標，並在異常發生時掌握變化。")
        if "login_notice" in st.session_state:
            st.warning(st.session_state.pop("login_notice"))
        login, register = st.tabs(["登入", "註冊帳號"])
        with login:
            with st.form("login_form"):
                username = st.text_input("帳號", key="login_username", max_chars=64)
                password = st.text_input("密碼", type="password", key="login_password")
                submitted = st.form_submit_button("登入工作台", type="primary", width="stretch")
            if submitted:
                try:
                    result = ApiClient().post("/auth/token", data={"username": username.strip(), "password": password})
                    st.session_state["token"] = result["access_token"]
                    st.session_state["user"] = result.get("user") or api().get("/users/me")
                    st.session_state.pop("login_password", None)
                    st.rerun()
                except ApiError as exc:
                    st.error(str(exc))
        with register:
            st.caption("新帳號預設為一般使用者，可建立及管理自己新增的資料。")
            with st.form("register_form", clear_on_submit=True):
                username = st.text_input("帳號", key="register_username", max_chars=64, help="3 至 64 個英文字母、數字或 . _ -")
                password = st.text_input("密碼（至少 12 個字元）", type="password", key="register_password", max_chars=128)
                confirmation = st.text_input("再次輸入密碼", type="password", key="register_confirmation")
                submitted = st.form_submit_button("建立帳號")
            if submitted:
                if password != confirmation:
                    st.error("兩次輸入的密碼不一致。")
                else:
                    try:
                        ApiClient().post("/auth/register", json={"username": username.strip(), "password": password})
                        st.success("帳號已建立，請切換至登入頁籤。")
                    except ApiError as exc:
                        st.error(str(exc))


def records_page() -> None:
    stop_monitor()
    page_heading("資料管理", "共用資料集中查詢；一般使用者可編輯自己建立的資料。")
    user = st.session_state["user"]
    can_write = user["role"] in ("admin", "user")
    params = pagination("records", filters("records", search=True), sortable=True)
    response = api().get("/records", params=params)
    items = response.get("items", [])
    total = response.get("total", 0)
    st.caption(f"共 {total:,} 筆資料 · 第 {params['page']} 頁 · 每頁 {params['page_size']} 筆")
    data_table(items, columns=["id", "title", "value", "category", "timestamp", "owner_id"])
    if not can_write:
        st.caption("目前為檢視者權限，可在資料分析頁下載 Excel。")
        return
    st.divider()
    create, edit, upload = st.tabs(["新增資料", "修改／刪除", "批次匯入"])
    with create:
        with st.form("create_record", clear_on_submit=True):
            title = st.text_input("標題", max_chars=200)
            cols = st.columns(2)
            value = cols[0].number_input("數值", value=0.0, format="%.4f")
            category = cols[1].text_input("分類", max_chars=64)
            timestamp = timestamp_input("create")
            submitted = st.form_submit_button("新增資料", type="primary")
        if submitted:
            api().post("/records", json={"title": title.strip(), "value": value, "category": category.strip(), "timestamp": timestamp})
            st.session_state["flash"] = "資料已新增。"
            st.rerun()
    with edit:
        editable = [item for item in items if user["role"] == "admin" or item.get("owner_id") == user["id"]]
        if not editable:
            st.info("本頁沒有你可以修改的資料；可先調整頁碼或篩選條件。")
        else:
            options = {item["id"]: item for item in editable}
            selected = st.selectbox("選擇本頁資料", list(options), format_func=lambda value: f"#{value} · {options[value]['title']}")
            item = options[selected]
            with st.form(f"edit_{selected}"):
                title = st.text_input("標題", value=item["title"], key=f"edit_title_{selected}", max_chars=200)
                cols = st.columns(2)
                value = cols[0].number_input("數值", value=float(item["value"]), format="%.4f", key=f"edit_value_{selected}")
                category = cols[1].text_input("分類", value=item["category"], key=f"edit_category_{selected}", max_chars=64)
                timestamp = timestamp_input(f"edit_time_{selected}", local_datetime(item["timestamp"]))
                submitted = st.form_submit_button("儲存修改", type="primary")
            if submitted:
                api().patch(f"/records/{selected}", json={"title": title.strip(), "value": value, "category": category.strip(), "timestamp": timestamp})
                st.session_state["flash"] = "資料已更新。"
                st.rerun()
            with st.expander("刪除此筆資料"):
                confirmed = st.checkbox("我確認刪除此筆資料", key=f"delete_confirm_{selected}")
                if st.button("刪除資料", disabled=not confirmed, key=f"delete_{selected}"):
                    api().delete(f"/records/{selected}")
                    st.session_state["flash"] = "資料已刪除。"
                    st.rerun()
    with upload:
        st.write("上傳 CSV 或 JSON，欄位為 title、value、category、timestamp。時間請包含時區，例如 2026-12-03T08:00:00+08:00。")
        st.caption("資料驗證通過後才整批匯入；請使用 UTF-8 CSV，JSON 格式為物件陣列。")
        example = "title,value,category,timestamp\nTemperature A,28.5,temperature,2026-12-03T08:00:00+08:00\nLoad A,72.3,load,2026-12-03T08:00:01+08:00\n"
        st.download_button("下載 CSV 格式範例", example, "sample_records.csv", "text/csv")
        with st.form("import_records"):
            file = st.file_uploader("選擇檔案", type=["csv", "json"])
            submitted = st.form_submit_button("驗證並匯入", type="primary")
        if submitted:
            if file is None:
                st.warning("請先選擇檔案。")
            else:
                result = api().post("/records/import", files={"file": (file.name, file.getvalue(), file.type or "application/octet-stream")})
                st.session_state["flash"] = f"成功匯入 {result['imported']} 筆資料。"
                st.rerun()


def monitor_page() -> None:
    page_heading("即時監控", "持續接收最新指標，觀察分類變化與超過閾值的異常事件。")
    if "monitor_paused" not in st.session_state:
        st.session_state["monitor_paused"] = False
    if st.button("開始監控" if st.session_state["monitor_paused"] else "暫停接收", key="toggle_monitor"):
        st.session_state["monitor_paused"] = not st.session_state["monitor_paused"]
        stop_monitor()
        st.rerun()
    if st.session_state["monitor_paused"]:
        st.info("監控已暫停。開始監控後將接收新的即時資料。")
        return
    monitor_fragment()


def monitoring_client() -> RealtimeClient | None:
    """Recover idle workers on fragment reruns without resurrecting logged-out sessions."""
    if not st.session_state.get("token") or st.session_state.get("monitor_paused", False):
        stop_monitor()
        return None
    client = st.session_state.get("realtime_client")
    if client is not None and client.alive:
        return client
    previous = client.snapshot() if client is not None else {}
    if previous.get("auth_failed") or "登入已失效" in previous.get("status", ""):
        return client
    stop_monitor()
    client = RealtimeClient(websocket_url(), st.session_state["token"],
                            max_points=previous.get("capacity", 600), initial_snapshot=previous)
    st.session_state["realtime_client"] = client
    return client


@st.fragment(run_every="1s")
def monitor_fragment() -> None:
    # Fragment reruns do not execute monitor_page, so recovery belongs here.
    client = monitoring_client()
    if client is None:
        return
    client.touch()
    snapshot = client.snapshot()
    status = snapshot["status"]
    if snapshot.get("auth_failed") or "登入已失效" in status:
        st.error("登入已失效。請登出後重新登入。")
        if st.button("返回登入畫面", key="expired_monitor_login"):
            clear_session()
            st.rerun(scope="app")
        return
    cols = st.columns([2, 1, 1])
    cols[0].caption(f"● {status}")
    cols[1].caption(f"已接收 {snapshot['received']:,} 筆")
    threshold = snapshot["threshold"]
    cols[2].caption(f"異常閾值 > {threshold:g}" if threshold is not None else "正在取得閾值")
    points = snapshot["points"]
    if not points:
        st.info("等待第一筆即時資料。連線建立後，圖表會自動更新。")
        return
    frame = pd.DataFrame(points)
    frame["local_time"] = pd.to_datetime(frame["timestamp"], format="ISO8601", utc=True).dt.tz_convert(DISPLAY_TZ).dt.tz_localize(None)
    frame["anomaly"] = frame.get("anomaly", False)
    recent_anomalies = int(frame["anomaly"].sum())
    latest = frame.iloc[-1]
    a, b, c, d = st.columns(4)
    a.metric("最新數值", f"{latest['value']:,.2f}")
    b.metric("視窗平均", f"{frame['value'].mean():,.2f}")
    c.metric("視窗最大", f"{frame['value'].max():,.2f}")
    d.metric("異常筆數", f"{recent_anomalies:,}")
    if bool(latest["anomaly"]):
        st.warning(f"最新異常：{latest['category']} 的數值為 {latest['value']:,.2f}，已超過告警閾值。")
    st.subheader("數值趨勢")
    base = alt.Chart(frame).encode(
        x=alt.X("local_time:T", title="時間（臺北）"),
        y=alt.Y("value:Q", title="數值", scale=alt.Scale(zero=False)),
        tooltip=[alt.Tooltip("local_time:T", title="時間", format="%H:%M:%S"), alt.Tooltip("category:N", title="分類"), alt.Tooltip("value:Q", title="數值", format=".2f"), alt.Tooltip("anomaly:N", title="異常")],
    )
    chart = base.mark_line(strokeWidth=2).encode(color=alt.Color("category:N", title="分類"))
    chart += base.transform_filter(alt.FieldEqualPredicate(field="anomaly", equal=True)).mark_point(color="#dc3545", filled=True, size=70)
    if threshold is not None:
        chart += alt.Chart(pd.DataFrame({"threshold": [threshold]})).mark_rule(color="#dc3545", strokeDash=[6, 4]).encode(y="threshold:Q")
    st.altair_chart(chart.properties(height=300), width="stretch")
    left, right = st.columns([1, 1])
    with left:
        st.subheader("各分類平均值")
        bars = alt.Chart(frame).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(x=alt.X("category:N", title="分類"), y=alt.Y("mean(value):Q", title="平均值"), color=alt.Color("category:N", legend=None), tooltip=["category:N", alt.Tooltip("mean(value):Q", format=".2f")])
        st.altair_chart(bars.properties(height=220), width="stretch")
    with right:
        st.subheader("最新異常")
        data_table(frame.loc[frame["anomaly"], ["category", "value", "timestamp"]].tail(6).iloc[::-1].to_dict("records"))
    st.caption("圖表保留本次監控最近 600 筆資料；切換頁面會關閉連線。重連後接收新資料，已入庫歷史由管理員查詢。")


def analytics_page() -> None:
    stop_monitor()
    page_heading("資料分析", "依時間與分類探索共用資料，將查詢結果匯出為 Excel。")
    params = filters("analytics")
    summary = api().get("/analytics/summary", params=params)
    cols = st.columns(5)
    for col, (label, key) in zip(cols, [("資料筆數", "count"), ("數值總和", "total"), ("平均值", "average"), ("最大值", "maximum"), ("最小值", "minimum")]):
        value = summary.get(key)
        col.metric(label, "—" if value is None else (f"{value:,}" if key == "count" else f"{value:,.2f}"))
    if summary.get("count", 0) == 0:
        st.info("此範圍沒有資料。可調整查詢條件，或到資料管理頁新增與匯入資料。")
        return
    trends = api().get("/analytics/trends", params=params)
    categories = api().get("/analytics/categories", params=params)
    st.subheader("時間趨勢")
    if trends:
        interval = {"hour": "小時", "day": "日", "month": "月", "year": "年", "decade": "十年"}.get(trends[0].get("interval", "hour"), "小時")
        st.caption(f"依{interval}彙整，涵蓋目前篩選範圍的全部資料。")
        frame = pd.DataFrame(trends)
        frame["local_time"] = pd.to_datetime(frame["timestamp"], format="ISO8601", utc=True).dt.tz_convert(DISPLAY_TZ).dt.tz_localize(None)
        chart = alt.Chart(frame).mark_line(point=True, color="#087e8b").encode(x=alt.X("local_time:T", title="時間（臺北）"), y=alt.Y("average:Q", title="平均值", scale=alt.Scale(zero=False)), tooltip=[alt.Tooltip("local_time:T", title="時間"), alt.Tooltip("average:Q", title="平均", format=".2f"), alt.Tooltip("count:Q", title="筆數")])
        st.altair_chart(chart.properties(height=300), width="stretch")
    st.subheader("分類統計")
    if categories:
        frame = pd.DataFrame(categories)
        chart = alt.Chart(frame).mark_bar(color="#087e8b", cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(x=alt.X("category:N", title="分類"), y=alt.Y("average:Q", title="平均值"), tooltip=[alt.Tooltip("category:N", title="分類"), alt.Tooltip("average:Q", title="平均", format=".2f"), alt.Tooltip("count:Q", title="筆數")])
        st.altair_chart(chart.properties(height=240), width="stretch")
        st.dataframe(frame.rename(columns={"category": "分類", "count": "筆數", "total": "總和", "average": "平均", "minimum": "最小", "maximum": "最大"}), width="stretch", hide_index=True)
    st.divider()
    signature = json.dumps(params, sort_keys=True)
    if st.session_state.get("export_signature") != signature:
        st.session_state.pop("export_bytes", None)
    if st.button("準備 Excel 報表", type="primary"):
        with st.spinner("正在產生報表…"):
            st.session_state["export_bytes"] = api().get("/analytics/export", params=params, binary=True)
            st.session_state["export_signature"] = signature
    if "export_bytes" in st.session_state:
        st.download_button("下載 Excel", st.session_state["export_bytes"], f"analysis_{datetime.now(DISPLAY_TZ):%Y%m%d_%H%M}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary")
    st.caption("報表套用目前的時間與分類條件。資料有更新時，請重新準備報表。")


def admin_page() -> None:
    stop_monitor()
    if st.session_state["user"]["role"] != "admin":
        st.error("此頁面僅限管理員使用。")
        return
    page_heading("系統管理", "管理使用者權限、追蹤系統操作與查詢已入庫的即時歷史資料。")
    area = st.radio("管理項目", ["使用者權限", "系統日誌", "資料庫狀態", "即時歷史"], horizontal=True, label_visibility="collapsed")
    if area == "使用者權限":
        params = pagination("users", {})
        result = api().get("/users", params=params)
        users = result.get("items", [])
        st.caption(f"共 {result.get('total', 0):,} 位使用者")
        data_table(users, columns=["id", "username", "role", "is_active", "created_at"])
        if users:
            options = {user["id"]: user for user in users}
            selected = st.selectbox("選擇使用者", list(options), format_func=lambda user_id: f"{options[user_id]['username']} · #{user_id}")
            user = options[selected]
            own_account = user["id"] == st.session_state["user"]["id"]
            if own_account:
                st.info("為保留管理入口，不能在此降級或停用自己的帳號。")
            with st.form(f"user_update_{selected}"):
                role = st.selectbox("角色", list(ROLE_LABELS), index=list(ROLE_LABELS).index(user["role"]), format_func=lambda value: ROLE_LABELS[value], key=f"role_{selected}", disabled=own_account)
                active = st.checkbox("啟用帳號", value=user["is_active"], key=f"active_{selected}", disabled=own_account)
                submitted = st.form_submit_button("儲存權限", type="primary", disabled=own_account)
            if submitted:
                api().patch(f"/users/{selected}", json={"role": role, "is_active": active})
                st.session_state["flash"] = "使用者權限已更新。"
                st.rerun()
    elif area == "系統日誌":
        with st.form("log_filters"):
            left, right = st.columns(2)
            level = left.selectbox("日誌等級", ["全部", "INFO", "WARNING", "ERROR"])
            action = right.text_input("操作類型", placeholder="例如 auth.login 或 record.create", max_chars=64)
            use_dates = st.checkbox("限定日誌時間範圍")
            today = datetime.now(DISPLAY_TZ).date()
            dates = st.date_input("日誌日期範圍（臺北時間）", value=(today - timedelta(days=7), today))
            apply = st.form_submit_button("查詢日誌", type="primary")
        if apply:
            params = {}
            if level != "全部":
                params["level"] = level
            if action.strip():
                params["action"] = action.strip()
            if use_dates and len(dates) != 2:
                st.warning("請選擇開始與結束日期。")
            else:
                if use_dates:
                    params["start"] = datetime.combine(dates[0], daytime.min, DISPLAY_TZ).astimezone(timezone.utc).isoformat()
                    params["end"] = datetime.combine(dates[1], daytime.max, DISPLAY_TZ).astimezone(timezone.utc).isoformat()
                st.session_state["log_params"] = params
                st.session_state["logs_page"] = 1
        params = pagination("logs", st.session_state.get("log_params", {}).copy())
        result = api().get("/admin/logs", params=params)
        st.caption(f"共 {result.get('total', 0):,} 筆系統操作記錄")
        data_table(result.get("items", []))
        st.caption("程式執行與錯誤日誌可另從 Docker Compose 容器日誌查看。")
    elif area == "資料庫狀態":
        st.button("重新整理", key="refresh_database")
        result = api().get("/admin/database")
        status = result.get("status", "unknown")
        if status in ("ok", "healthy", "connected"):
            st.success("資料庫連線正常")
        else:
            st.warning(f"資料庫狀態：{status}")
        counts = result.get("counts", {})
        realtime = result.get("realtime", {})
        cols = st.columns(4)
        cols[0].metric("查詢耗時", f"{result.get('latency_ms', 0):,.1f} ms")
        cols[1].metric("資料記錄", f"{counts.get('records', 0):,}")
        cols[2].metric("已入庫即時資料", f"{counts.get('realtime_events', 0):,}")
        cols[3].metric("待入庫即時資料", f"{realtime.get('pending_events', 0):,}")
        if realtime.get("last_error"):
            st.warning("即時資料處理遇到問題，請查看詳細狀態與系統日誌。")
        with st.expander("連線池與服務詳細狀態"):
            st.json(result)
    else:
        params = pagination("history", filters("history", anomaly=True))
        result = api().get("/admin/realtime-history", params=params)
        st.caption(f"共 {result.get('total', 0):,} 筆已持久化資料 · 新資料在批次入庫後出現")
        data_table(result.get("items", []), columns=["id", "title", "category", "value", "timestamp", "anomaly"])
