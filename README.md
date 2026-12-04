# Pulse｜即時資料分析與監控系統

以 FastAPI、Streamlit 與 MariaDB 11.7 實作的團隊資料分析與監控專案。提供 JWT 登入、三種角色權限、資料 CRUD／匯入、即時 WebSocket 圖表、異常標記、統計與 Excel 匯出，以及管理員使用者／日誌／歷史資料查詢。

本專案以單機 Docker Compose、單一後端 worker 為部署範圍。預設每秒產生一筆模擬資料，已接受的事件先保存在持久化暫存，再每 5 秒或累積 100 筆批次寫入資料庫。詳細流程見 [系統架構圖](docs/architecture.md)；實際測試狀態見 [驗證紀錄](docs/validation.md)。

完整程式已提交至公開儲存庫 [hiFinn/Wiwynn_Q2](https://github.com/hiFinn/Wiwynn_Q2)，無須登入即可檢視與下載。2026-12-04（Asia/Taipei）的 [修正與完整驗收 CI](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47287404657) 已通過 69 項測試、11 組真實瀏覽器流程、特殊字元密碼部署、保留 Volume 的容器重建、資料庫中斷恢復及強制中止後的 20 筆事件恢復；結果保存於 [CI 證據](docs/evidence/ci-remediation.json) 與 [逐項需求對照](docs/requirements.md)。

## 技術棧

| 層次 | 技術與用途 |
|---|---|
| 後端 | Python 3.12、FastAPI、Pydantic、Uvicorn；非同步 REST API 與 WebSocket |
| 認證 | PyJWT、Argon2 密碼雜湊；Token 版本撤銷、角色與擁有者權限 |
| 資料庫 | MariaDB 11.7.2、SQLAlchemy 2 ORM、asyncmy；非同步連線池 |
| 遷移 | Alembic；使用結構操作 API，不手寫 SQL |
| 前端 | Streamlit 多頁面、Session State、fragment 定時呈現、Altair／Pandas 圖表 |
| 匯入／匯出 | CSV、JSON、openpyxl Excel 匯出 |
| 部署與測試 | Docker 多階段建置、Docker Compose、pytest、Playwright／Chromium、MariaDB GitHub Actions CI |

應用程式的資料讀寫、聚合與健康檢查都經由 SQLAlchemy ORM，未使用原生 SQL。SQLite 僅可在明確啟用測試模式時供快速測試使用，正式執行使用 MariaDB／asyncmy。

## Docker 快速啟動

先備條件：Docker Engine／Docker Desktop（Linux containers）、Docker Compose v2，以及可執行初始化腳本的 Python 3.12。Windows 的 Docker Desktop 須先啟動。

```bash
python scripts/setup_env.py
docker compose up --build -d
docker compose ps --all
```

`setup_env.py` 依 `.env.example` 產生本機 `.env` 與隨機密碼；已有 `.env` 時會停止，避免覆寫。`.env` 已列入 `.gitignore`。若自行複製範例設定，必須替換所有 `replace-with-...` 佔位值。Compose 將原始帳號、密碼、主機、連接埠與資料庫名稱分開傳入 SQLAlchemy `URL.create`，不需自行編碼 `MARIADB_PASSWORD`。若密碼含 `$` 或 `#`，請在 `.env` 使用單引號保存字面值。本地開發使用的 `DATABASE_URL` 則仍須對帳密進行 URL 編碼；不要把已編碼密碼填回 `MARIADB_PASSWORD`。

啟動依序等待資料庫健康、執行 `migrate` 服務進行遷移與帳號初始化，再啟動後端與前端。`migrate` 顯示 `Exited (0)` 是正常結果。初始化會保留既有帳號與密碼，不會在每次重啟時重設。

| 入口 | 網址 |
|---|---|
| 前端介面 | [http://localhost:8501](http://localhost:8501) |
| Swagger UI | [http://localhost:8000/docs](http://localhost:8000/docs) |
| ReDoc | [http://localhost:8000/redoc](http://localhost:8000/redoc) |
| OpenAPI JSON | [http://localhost:8000/openapi.json](http://localhost:8000/openapi.json) |
| 存活／資料庫就緒 | [live](http://localhost:8000/health/live)／[ready](http://localhost:8000/health/ready) |

預設連接埠僅綁定 `127.0.0.1`。部署到其他使用者可存取的主機時，須另外設定入口網路與 HTTPS，並以 `wss` 提供外部 WebSocket。

### 測試帳號

預設 `SEED_DEMO_USERS=true`，啟動時會建立以下帳號。密碼由初始化腳本隨機產生，請在自己的 `.env` 中查看，不採用所有部署共用的固定密碼。

| 帳號 | 角色 | 密碼設定 |
|---|---|---|
| `admin` | Admin | `ADMIN_PASSWORD`；帳號可由 `ADMIN_USERNAME` 調整 |
| `user` | User | `DEMO_USER_PASSWORD` |
| `viewer` | Viewer | `DEMO_VIEWER_PASSWORD` |

公開註冊建立的帳號固定為 User。角色與啟用狀態由 Admin 在系統管理頁調整；Admin 不可將自己停用或降級。角色變更、停用及登出會使先前 Token 失效。登出撤銷該帳號所有已發出的登入 Token。

### 常用部署指令

```bash
docker compose logs --tail=100 backend
docker compose logs --tail=100 migrate
docker compose restart backend
docker compose down
docker compose up -d
```

`mariadb_data` 保存資料庫，`realtime_spool` 保存待入庫即時事件與 `system-logs` 子目錄的系統診斷。一般停止使用 `docker compose down`，保留 Volume。`docker compose down --volumes` 會刪除持久化資料，只適合確定要清空的開發環境。

## 本地開發

以下操作從專案根目錄開始。使用 Python 3.12，並先完成 `.env` 初始化。也可使用已有的 MariaDB 11.7，將 `.env` 的 `DATABASE_URL` 指向該資料庫。

```bash
python -m venv .venv
```

Windows PowerShell 啟用環境：

```powershell
.\.venv\Scripts\Activate.ps1
```

Linux／macOS 啟用環境：

```bash
source .venv/bin/activate
```

安裝依賴及啟動資料庫：

```bash
python -m pip install -r backend/requirements.lock.txt -r frontend/requirements.lock.txt -r tests/requirements.lock.txt
python scripts/setup_env.py
docker compose up -d db
```

若 `.env` 已存在，跳過 `setup_env.py`。在第一個終端機啟動後端：

```bash
cd backend
alembic upgrade head
python -m app.seed
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

第二個終端機啟用同一虛擬環境，在專案根目錄執行：

```bash
cd frontend
streamlit run app.py
```

前端從 `frontend` 目錄啟動會載入專案的 Streamlit 主題設定。它預設連到 `http://localhost:8000`；有需要可設定 `API_BASE_URL`。後端讀取專案根目錄的 `.env`。請保持單 worker；模擬器與暫存批次寫入器是後端生命週期的一部分。

## 功能與權限

| 操作 | Admin | User | Viewer |
|---|---|---|---|
| 一般資料查詢、即時監控、統計與 Excel | 可以 | 可以 | 可以 |
| 新增／CSV／JSON 匯入 | 可以 | 可以 | 不可以 |
| 修改／刪除一般資料 | 全部 | 自己建立的資料 | 不可以 |
| 使用者／角色／啟用狀態管理 | 可以 | 不可以 | 不可以 |
| 操作日誌、資料庫狀態、即時歷史查詢 | 可以 | 不可以 | 不可以 |

- **資料管理**：分頁、標題查詢、分類／時間篩選、標題／時間／數值排序，單筆 CRUD 與批次匯入。
- **即時監控**：實際 WebSocket 接收、折線圖、分類柱狀圖、異常標記、連線狀態與重連。畫面每秒更新，資料緩衝區設有上限；閒置接收執行緒可由畫面更新自動恢復，失效 Token 不會自動重試登入。
- **資料分析**：筆數、總和、平均、最大／最小、分類聚合、完整時間範圍的趨勢與相同篩選條件的 Excel。趨勢自動採小時、日、月、年或十年彙整，圖表標示目前粒度；長範圍保留所有符合條件的資料，不截掉較早資料。
- **系統管理**：使用者列表與角色變更、操作與系統事件日誌、資料庫狀態、連線池與即時歷史資料。

系統日誌涵蓋啟停、API／資料庫錯誤、批次入庫失敗與恢復、模擬器失敗與恢復、WebSocket 服務錯誤。背景診斷先持久化至暫存，資料庫恢復後透過 ORM 寫入 `audit_logs`，Admin 可依時間、等級與事件類型查詢，例如 `system.batch_failed`、`system.batch_recovered`。待入庫的同類錯誤會合併發生次數與首末時間；診斷只保存經允許的欄位與錯誤類別，不保存例外訊息、密碼、Token 或請求內容。容量滿載時顯示丟棄計數並記錄容器日誌，資料庫狀態頁可查看待入庫數與寫入狀態。

一般資料與模擬器的即時歷史分開儲存。一般分析頁針對使用者建立／匯入的資料；即時歷史在 Admin 頁查詢。告警目前為數值**大於** `ALERT_THRESHOLD` 時的視覺標記，沒有外部簡訊或郵件通知。

## API 與 WebSocket

REST 前綴為 `/api/v1`。在 Swagger 點選 **Authorize**，使用帳號密碼取得 JWT 後即可呼叫受保護 API；也可自行呼叫 `/auth/token` 並帶入 `Authorization: Bearer <token>`。

| 方法 | 路徑（相對於 `/api/v1`） | 用途 |
|---|---|---|
| POST | `/auth/register` | 註冊 User；JSON 帳號密碼 |
| POST | `/auth/token` | OAuth2 表單登入 |
| POST | `/auth/logout` | 撤銷該帳號既有 Token |
| GET | `/users/me` | 當前使用者 |
| GET／POST | `/records` | 分頁查詢／新增資料 |
| GET／PATCH／DELETE | `/records/{id}` | 單筆讀取／部分更新／刪除 |
| POST | `/records/import` | multipart `file`；CSV 或 JSON |
| GET | `/analytics/summary` | 筆數、總和、平均、最大、最小 |
| GET | `/analytics/categories` | 分類聚合 |
| GET | `/analytics/trends` | 完整範圍、自動選擇時間粒度的趨勢；每點含 `interval` |
| GET | `/analytics/export` | Excel 檔案 |
| GET／PATCH | `/users`、`/users/{id}` | Admin 列表／管理權限 |
| GET | `/admin/logs` | Admin 操作稽核與系統失敗／恢復事件 |
| GET | `/admin/database` | Admin 資料庫狀態 |
| GET | `/admin/realtime-history` | Admin 即時歷史查詢 |

資料查詢支援 `page`、`page_size`、`category`、`start`、`end`、`q`、`sort_by`、`order`；分析支援相同的分類與時間範圍。時間需帶時區，例如 `2026-12-01T08:00:00+08:00`，後端以 UTC 儲存，前端顯示臺北時間。

WebSocket 位址為 `ws://localhost:8000/api/v1/ws`。連線後 5 秒內送出第一個訊息：

```json
{"type":"authenticate","token":"登入取得的 JWT"}
```

伺服器確認後回傳 `{"type":"ready","threshold":80}`，接著傳送：

```json
{
  "type": "measurement",
  "data": {
    "id": "事件 UUID",
    "title": "模擬讀值",
    "value": 85.2,
    "category": "temperature",
    "timestamp": "2026-12-01T00:00:00+00:00",
    "anomaly": true
  }
}
```

連線可能收到 `heartbeat` 訊息。JWT 不放在 URL；伺服器定期重新檢查 Token、帳號與角色變更。連線中斷後重新認證即可訂閱後續資料；中斷期間的完整資料由 Admin 歷史查詢取得。

## 匯入格式

可直接使用 [CSV 範例](sample_data/measurements.csv) 或 [JSON 範例](sample_data/measurements.json)。CSV 欄位為：

```csv
title,value,category,timestamp
機房 A 溫度,24.5,temperature,2026-12-01T00:00:00Z
```

JSON 為相同欄位的物件陣列。每筆數值須為有限數字，標題與分類不可空白，時間需含時區。匯入採整批驗證與單一交易：任一列錯誤則整批拒絕。預設最大 5 MiB、10,000 筆；Excel 匯出最多 50,000 筆，超出時請縮小篩選範圍。Excel 中使用者提供的文字以文字儲存，避免被當作公式執行。

## 重要設定

完整項目見 [`.env.example`](.env.example)。

| 設定 | 預設值／用途 |
|---|---|
| `DATABASE_URL` | 本地 MariaDB 連線 URL；Compose 會改用容器主機 `db` |
| `JWT_SECRET`／`JWT_EXPIRE_MINUTES` | 初始化隨機金鑰／30 分鐘 |
| `GENERATOR_ENABLED`／`GENERATOR_INTERVAL_SECONDS` | `true`／每 1 秒一筆 |
| `ALERT_THRESHOLD` | `80`；超過時標記 |
| `BATCH_INTERVAL_SECONDS`／`BATCH_SIZE` | `5` 秒／`100` 筆，先到者觸發 |
| `SPOOL_DIR`／`SPOOL_MAX_EVENTS` | 暫存路徑／最多 100,000 筆待入庫資料 |
| `SYSTEM_LOG_MAX_EVENTS`／`SYSTEM_LOG_FLUSH_SECONDS` | 最多 1,000 類待入庫系統事件／1 秒重試；可用 `SYSTEM_LOG_DIR` 覆寫預設子目錄 |
| `DATABASE_POOL_SIZE`／`DATABASE_MAX_OVERFLOW` | `10`／`10` |
| `IMPORT_MAX_BYTES`／`IMPORT_MAX_ROWS` | `5242880`／`10000` |
| `EXPORT_MAX_ROWS` | `50000` |
| `SEED_DEMO_USERS` | 是否建立展示用 User／Viewer |

## 測試與驗收

快速 ORM／HTTP 測試使用獨立 SQLite 記憶體資料庫，不會連到 `.env` 裡的正式資料庫：

```bash
python -m pytest -c tests/pytest.ini tests frontend/tests
```

完整資料庫整合測試使用 MariaDB 11.7。先建立專用測試資料庫與帳號，將 `TEST_DATABASE_URL` 設成 `mysql+asyncmy://帳號:密碼@127.0.0.1:3306/monitoring_test`，再執行相同指令。測試會重建資料表，**資料庫名稱必須以 `_test` 結尾**，請勿指向有需要保留資料的資料庫。

GitHub Actions 的 `mariadb-tests` 工作使用 MariaDB 11.7.2 執行遷移升級／檢查／降級、69 項自動化測試及 Compose 設定驗證；`compose-smoke` 工作實際建置 Docker 映像、啟動完整服務，再驗證 HTTP、WebSocket、真實 Chromium 操作、保留 Volume 的重建、資料庫中斷與容器強制中止恢復。兩項工作已於 2026-12-04 在 Ubuntu 執行成功，見 [CI 執行紀錄](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47287404657) 與 [保存的證據](docs/evidence/ci-remediation.json)。測試涵蓋 JWT、權限、資料擁有者、停用、匯入原子性、UTC 篩選、長範圍分析、Excel、閒置連線恢復、系統日誌及持久化暫存等行為。

完整瀏覽器驗收需額外安裝 Chromium；它會透過實際 Streamlit 頁面註冊、登入、觀察圖表、新增／匯入 CSV／JSON、篩選分頁、修改刪除、下載 Excel，以及操作 Admin／Viewer 權限：

```bash
python -m pip install -r tests/browser-requirements.lock.txt
python -m playwright install chromium
python tests/browser_acceptance.py --output test-results/browser.json
```

瀏覽器工具從 `.env` 或 `SMOKE_ADMIN_PASSWORD` 讀取 Admin 密碼，為每次執行建立獨立帳號與分類；完成後刪除測試資料並停用帳號。報告不保存密碼、Token 或瀏覽器追蹤檔。

在專用 Docker 驗收環境執行以下命令，可實際驗證保留 Volume 的容器重建、資料庫中斷後系統日誌恢復，以及 20 筆已接受但未入庫事件的強制中止恢復：

```bash
python scripts/compose_acceptance.py persistence --output test-results/compose-persistence.json
```

此命令會停止及重建目前 Compose 專案的容器，保留 Volume，暫時調整生成／入庫頻率並在結束時恢復；應使用獨立驗收部署。CI 自動以包含 `@:/?#%+$` 的原始資料庫密碼執行上述流程，並保存遮蔽過的驗收報告。逐項原始需求的對照見 [需求驗收對照](docs/requirements.md)。

20 個監控連線與每秒 10 筆的負載驗證方式，以及完整手動操作流程，見 [驗收清單](docs/acceptance.md)。測試目標與實測成績分開記錄於 [驗證紀錄](docs/validation.md)。

對已啟動且啟用模擬器的服務，可執行實際 HTTP／WebSocket 整合驗證：

```bash
python scripts/e2e_smoke.py --output smoke-report.json
```

工具會詢問 Admin 密碼，也可由 `SMOKE_ADMIN_PASSWORD` 提供。它透過 API 建立唯一測試帳號與資料，驗證即時事件入庫、JWT 撤銷與權限，結束時刪除測試資料並停用測試帳號；稽核記錄保留。

程序崩潰與重啟恢復可用以下工具重現；從專案根目錄執行，須已安裝後端與測試依賴、完成 MariaDB 遷移及建立 Admin，且連接埠 8001 可用：

```bash
python scripts/recovery_test.py --port 8001 --events 20 --output test-results/restart.json
```

工具從環境變數或根目錄 `.env` 讀取 `DATABASE_URL`，環境變數優先；密碼使用 `SMOKE_ADMIN_PASSWORD` 或 `ADMIN_PASSWORD`，帳號使用 `SMOKE_ADMIN_USERNAME` 或 `ADMIN_USERNAME`。它啟動專用後端程序與獨立暫存，在批次入庫前強制結束該程序，再以停用生成器的方式重啟，檢查全部已推送事件是否恰好入庫一次、暫存是否清空。結束後停止測試程序，成功時清理暫存與日誌，失敗時將診斷檔案保留於 `test-results/recovery-*`。資料庫保留本次產生的即時歷史與登入稽核資料；請使用驗收資料庫。

## 目錄

```text
backend/           FastAPI、ORM 模型、權限、即時資料流、Alembic
frontend/          Streamlit 介面、API 與 WebSocket 用戶端
tests/             API、權限與可靠性自動化測試
scripts/           本機設定初始化與負載驗證工具
sample_data/       CSV／JSON 測試資料
docs/              架構圖、驗收操作、實測紀錄
.github/workflows/ MariaDB CI
compose.yaml       容器編排、網路、健康檢查與 Volume
.env.example       環境變數範例，不含真實密碼
```

## 故障排查與提交

- `migrate` 失敗：查看其日誌，確認資料庫健康、環境變數、初始帳號密碼長度與 Alembic 版本；修正後重新執行 `docker compose up -d`。
- 前端無法連線：確認後端 `/health/ready` 與前端 `API_BASE_URL`。Compose 內應為 `http://backend:8000`，本機開發為 `http://localhost:8000`。
- Token 失效或權限變動：重新登入；前端會清除失效的工作階段。
- 批次入庫暫時失敗：已接受事件保留於暫存，恢復資料庫後會重試。不要刪除 `realtime_spool`。
- [公開 GitHub 儲存庫](https://github.com/hiFinn/Wiwynn_Q2) 已包含本 README、完整程式、Dockerfile／Compose、遷移、測試、架構圖及範例資料。後續提交仍應確認 `.env`、虛擬環境、資料庫與暫存檔案未納入版本控制。

框架實作依據：[FastAPI JWT](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/)、[SQLAlchemy Async ORM](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)、[Streamlit fragments](https://docs.streamlit.io/develop/api-reference/execution-flow/st.fragment)、[MariaDB 官方映像](https://hub.docker.com/_/mariadb)。
