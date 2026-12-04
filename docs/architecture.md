# 系統架構與資料流程

```mermaid
flowchart LR
    Browser[使用者瀏覽器] --> UI[Streamlit 多頁面介面 :8501]
    UI -->|REST / JWT| API[FastAPI :8000]
    UI <-->|認證 WebSocket| WS[即時推送管理器]
    API --> Auth[JWT / 角色 / 資料擁有者檢查]
    Auth --> ORM[SQLAlchemy AsyncSession / asyncmy]
    ORM --> DB[(MariaDB 11.7)]
    Generator[每秒隨機資料生成器] --> Spool[持久化暫存 / 唯一事件 ID]
    Spool -->|寫入完成後| WS
    Spool -->|每 5 秒或 100 筆| Writer[批次 ORM 交易 / 重試]
    Writer --> ORM
    Writer -->|提交成功後清除| Spool
    API --> Diagnostics[經遮蔽的系統診斷 / 發生次數]
    Writer --> Diagnostics
    Generator --> Diagnostics
    WS --> Diagnostics
    Diagnostics --> LogSpool[系統事件持久化暫存]
    LogSpool -->|重試 / 唯一事件 ID| ORM
    Alembic[Alembic 遷移與初始帳號] --> DB
    DB --- DBVolume[(資料庫 Volume)]
    Spool --- SpoolVolume[(暫存 Volume)]
    LogSpool --- SpoolVolume
```

## 執行拓撲

- `frontend`：Streamlit 伺服器。每個登入工作階段有獨立 Token 與 WebSocket 訂閱；背景接收執行緒不直接呼叫 Streamlit。
- `backend`：一個 Uvicorn worker，同時處理 REST、WebSocket、模擬器與批次寫入。保持單一寫入者，避免多個模擬器或暫存清除競爭。
- `migrate`：一次性執行 Alembic 與初始帳號建立，完成後才啟動後端。
- `db`：固定 MariaDB 11.7，資料檔案保存在命名 Volume；應用程式使用受限資料庫帳號。

## 資料與權限

一般資料 `data_records` 由使用者建立或匯入，所有登入者可讀取。User 只能修改、刪除自己建立的資料，Admin 可以管理全部，Viewer 無寫入權限。一般資料的統計與 Excel 匯出遵循相同的時間、分類篩選。

即時資料 `realtime_events` 由模擬器產生，具有唯一 ID、讀值與告警標記。所有登入者可訂閱當下串流；持久化歷史查詢限定 Admin。一般資料與即時歷史分開儲存，避免將展示模擬器資料混入使用者維護的分析資料。

`users` 保存密碼雜湊、角色、啟用狀態與 Token 版本；`audit_logs` 保存關鍵操作記錄與背景系統事件。系統事件具有唯一 `event_id`，即使入庫成功後尚未清除暫存就中斷，也不會重複建立。待入庫同類事件合併發生次數；資料庫中斷時保留暫存，恢復後重試。權限檢查在 API 執行，介面上的按鈕顯示只負責使用體驗。

## 即時資料可靠性

1. 生成具唯一識別碼的事件。
2. 將事件寫入持久化暫存，確實寫入後才推送；尚未完成此步驟的事件不視為系統已接受。
3. 依時間或筆數門檻讀取暫存，透過 ORM 交易批次入庫。
4. 交易失敗保留暫存並重試；提交成功後清除對應暫存。
5. 程式在提交成功、清除暫存之前中斷時，重新啟動透過唯一 ID 與既存資料比對避免重複寫入。

可靠性範圍為程式崩潰與容器重啟，且 Volume 與底層儲存仍完整。主機磁碟損毀需要獨立備份。WebSocket 是當下通知通道，斷線期間不保證完整重播；持久化歷史才是已接受事件的查詢依據。

## 日期與資源限制

輸入時間須含時區；後端以 UTC 保存與回傳，介面轉為 `Asia/Taipei`。分頁、匯入檔案大小與筆數、匯出筆數、即時暫存與用戶端圖表緩衝區皆設上限。持久化暫存滿載時停止接受新事件，不以覆蓋已接受事件的方式釋放空間。

趨勢查詢根據符合條件資料的首末時間，自動選擇小時、日、月、年或十年區間，維持圖表大小並保留整段資料的計數與總和。`interval` 明確說明粒度；彙整沒有靜默截斷。

## 擴充界線

本專案的驗收拓撲是單機、單後端 worker。擴充多個後端副本前，需要將事件生成與批次入庫獨立為工作服務，並以共享事件通道同步 WebSocket 訂閱；目前 Compose 不宣稱支援水平擴展。
