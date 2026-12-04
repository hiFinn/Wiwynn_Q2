# 原始需求與驗收對照

此表依原題的技術、功能與提交要求建立。實作與測試路徑用於追溯；實際執行結果與 CI 提交版本見 [驗證紀錄](validation.md)，不能只因本表列出測試就認定已通過。

| 原題要求 | 實作位置 | 驗收依據 |
|---|---|---|
| FastAPI、RESTful API、CRUD、非同步 | `backend/app/main.py`、`api.py` | `tests/test_api.py`、`scripts/e2e_smoke.py` |
| JWT、註冊登入、Admin／User／Viewer、權限控制 | `security.py`、`api.py`、`schemas.py` | 認證、過期、撤銷、角色、停用與越權測試；Chromium 登入與角色流程 |
| Pydantic 驗證、Swagger | `schemas.py`、`/docs`、`/openapi.json` | 無效輸入、時區、匯入錯誤與 API 文件檢查 |
| 錯誤處理與日誌 | `main.py`、`system_events.py`、`realtime.py` | `tests/test_system_logs.py`；Docker 資料庫中斷與恢復後查詢 |
| MariaDB 11.7 | `compose.yaml` 固定 `mariadb:11.7.2` | CI 使用真實 MariaDB 執行測試及遷移 |
| 全部應用資料操作使用 SQLAlchemy ORM、禁止原生 SQL | `models.py`、`db.py`、`api.py`、`realtime.py`、`system_events.py` | ORM 整合測試與原始碼檢查；Alembic 使用結構操作 API |
| Alembic、SQLAlchemy Engine 連線池、asyncmy | `backend/alembic/`、`db.py` | upgrade／check／downgrade／upgrade；Admin 連線池狀態 |
| 即時資料定期或條件批次寫入 | `realtime.py` | 時間與累積筆數實際排程測試；持久化、重試及崩潰恢復 |
| Streamlit 多頁面、登入登出、Session、API 整合 | `frontend/app.py`、`views.py`、`api.py` | `frontend/tests/`；Chromium 真實頁面流程 |
| 標題、數值、分類、時間戳資料記錄 | `DataRecord`、`RecordCreate`／`RecordPatch` | CRUD、Pydantic 與實際頁面新增測試 |
| 分頁、篩選、排序；僅建立者／Admin 更新刪除 | `api.py`、`views.py` | 分頁篩選排序、另一使用者越權、Viewer 禁寫與瀏覽器操作 |
| CSV／JSON 批量匯入 | `/records/import`、前端上傳表單 | 整批驗證／交易；Chromium 真正上傳兩種檔案 |
| 每秒隨機生成、WebSocket 即時推送 | `Runtime`、`/api/v1/ws`、`RealtimeClient` | 真實 WebSocket 與畫面接收計數增加；既有 20 連線負載證據 |
| 即時折線圖、柱狀圖、超過閾值標記 | `monitor_fragment` | 即時事件與 anomaly 驗證、瀏覽器圖表、前端測試 |
| 統計總計／平均／最大／最小、時間查詢、分類聚合 | `/analytics/*`、分析頁 | 統計精確值、UTC 篩選與分類測試 |
| 趨勢圖表、Excel 下載 | `/analytics/trends`、`/analytics/export` | 長範圍完整彙整、粒度標示、Excel 內容／公式安全；真實瀏覽器下載 |
| Admin 使用者列表與權限管理 | `/users`、`/users/{id}`、管理頁 | 三角色、權限變更後撤銷、不能停用自身；瀏覽器管理操作 |
| Admin 系統日誌查詢 | `/admin/logs`、管理頁 | 操作稽核、啟停、API／批次／模擬器／WebSocket 錯誤與恢復事件 |
| Admin 資料庫狀態監控、即時歷史查詢 | `/admin/database`、`/admin/realtime-history` | 連線池、查詢耗時、筆數、暫存狀態；時間／分類／異常篩選與角色拒絕 |
| Dockerfile 多階段建置 | 前後端 `Dockerfile` | GitHub Actions 實際建置映像 |
| Compose 多容器、網路、Volume、環境變數 | `compose.yaml`、`.env.example`、`setup_env.py` | 健康啟動、特殊密碼、保留 Volume 的完整容器重建 |
| 完整程式上傳 GitHub | [公開儲存庫](https://github.com/hiFinn/Wiwynn_Q2) | Git 提交與 GitHub Actions 記錄；無須登入即可檢視與下載 |
| README 專案介紹／技術棧／本地步驟／Docker 指令／API 連結／測試帳號 | [README](../README.md) | 文件逐項核對；帳號密碼於各部署 `.env` 產生 |
| `.env.example`、至少一個 CSV 範例、架構圖 | [環境範例](../.env.example)、[CSV](../sample_data/measurements.csv)、[架構圖](architecture.md) | 檔案存在、範例可解析、架構與實作對照 |

## 已採用的需求解釋

所有登入角色可讀取共用的一般資料，User 僅能修改自己建立的資料，Viewer 唯讀。一般分析針對使用者維護的資料，即時歷史由 Admin 查詢。告警以超過閾值的視覺標記呈現。部署範圍為單機 Compose、單一後端 worker；WebSocket 重連接收後續事件，完整歷史由已入庫資料查詢。這些範圍與 README 一致。
