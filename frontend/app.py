"""Entry point: streamlit run app.py."""
from __future__ import annotations

import time

import streamlit as st

from api import ApiError
from views import ROLE_LABELS, admin_page, analytics_page, api, clear_session, login_page, monitor_page, records_page


st.set_page_config(page_title="Pulse｜即時資料分析與監控", page_icon="📊", layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
.block-container {max-width: 1320px; padding-top: 2.2rem; padding-bottom: 3rem;}
h1 {letter-spacing: -0.035em; font-weight: 750;}
[data-testid="stMetric"] {background: white; padding: 1rem 1.2rem; border: 1px solid #e0e8ee; border-radius: 12px;}
[data-testid="stMetricLabel"] {color: #547080;}
[data-testid="stSidebar"] {border-right: 1px solid #e0e8ee;}
[data-testid="stForm"] {border-color: #dce6ec; background: #ffffff;}
.stButton button, .stDownloadButton button {border-radius: 8px;}
</style>
""", unsafe_allow_html=True)

if "token" not in st.session_state:
    # Replace the prior authenticated page registry, including when logout occurs
    # on /records_page or /admin_page, so stale sidebar links cannot survive.
    st.navigation([st.Page(login_page, title="登入", default=True)], position="hidden").run()
    st.stop()

try:
    # Refresh role/account state periodically on full reruns; backend authorizes every request.
    if time.monotonic() - st.session_state.get("last_identity_check", 0) > 20:
        st.session_state["user"] = api().get("/users/me")
        st.session_state["last_identity_check"] = time.monotonic()
    user = st.session_state["user"]
    with st.sidebar:
        st.markdown("## PULSE")
        st.caption("即時資料分析與監控系統")
        st.divider()
        st.write(user["username"])
        st.caption(ROLE_LABELS.get(user["role"], user["role"]))
        if st.button("登出", width="stretch"):
            notice = None
            try:
                api().post("/auth/logout")
            except ApiError as exc:
                if exc.status != 401:
                    notice = "已清除此頁面的登入狀態。伺服器暫時無法完成工作階段撤銷。"
            clear_session()
            if notice:
                st.session_state["login_notice"] = notice
            st.rerun()
        st.divider()
        st.caption("顯示時區：Asia/Taipei\n\n即時圖表每秒更新")
    pages = [
        st.Page(monitor_page, title="即時監控", icon="📡", default=True),
        st.Page(records_page, title="資料管理", icon="🗂️"),
        st.Page(analytics_page, title="資料分析", icon="📈"),
    ]
    if user["role"] == "admin":
        pages.append(st.Page(admin_page, title="系統管理", icon="⚙️"))
    navigation = st.navigation(pages)
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))
    navigation.run()
except ApiError as exc:
    if exc.status == 401:
        clear_session()
        st.warning("登入已失效，請重新登入。")
        if st.button("回到登入"):
            st.rerun()
    elif exc.status == 403:
        st.error("你目前沒有執行此操作的權限。請重新登入以更新權限。")
    else:
        st.error(str(exc))
        if st.button("重新載入"):
            st.rerun()
