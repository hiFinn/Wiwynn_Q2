# 驗收操作清單

本文件列出應執行的驗收步驟。實際測試結果見 [validation.md](validation.md)，不能單憑本清單視為已通過。

## 部署與認證

1. 依 README 產生 `.env`，執行 `docker compose up --build -d`。
2. 確認 `db`、`backend`、`frontend` 健康，`migrate` 正常結束。
3. 開啟 `http://localhost:8501`，以 Admin、User、Viewer 分別登入。
4. 使用不存在的帳號或錯誤密碼，確認顯示登入失敗；公開註冊後只能取得 User。
5. 登出後使用先前 Token 呼叫 `/api/v1/users/me`，應收到 401。

## 資料與權限

1. User 匯入 `sample_data/measurements.csv`，確認建立 6 筆資料。
2. 使用分類、數值排序、分頁與 2026-12-01 的時間範圍查詢。
3. 建立第二個 User，確認可讀取前者資料，但修改／刪除受到拒絕。
4. Viewer 無法建立或匯入資料；直接呼叫 API 也必須拒絕。
5. 匯入包含格式錯誤資料列的檔案，確認整批拒絕、資料筆數不變。
6. Admin 可修改／刪除任意資料，並可變更其他使用者角色或停用帳號；不能停用或降級自己。

## 分析與下載

1. 查詢範例 CSV 的 temperature 類別：筆數 3、總和 75.8、平均約 25.2667、最小值 24.5、最大值 26.1。
2. 檢查分類聚合與趨勢圖，同一篩選條件下統計與 Excel 資料一致。
3. 下載 `.xlsx` 並開啟確認可讀；以 `=1+1` 為標題建立資料後，下載結果必須是文字而非試算表公式。
4. 查詢跨越 5,000 個小時區間的資料，確認趨勢自動改用日等較大區間，圖表明示粒度；所有區間的筆數與總和應等於同範圍統計，不得省略最早資料。

## 即時監控與歷史

1. 即時頁的連線狀態應顯示連線成功，預設每秒出現新資料。
2. 折線圖、分類柱狀圖與異常標記持續更新；值大於 `ALERT_THRESHOLD` 時標記異常。
3. Admin 在歷史頁查詢已入庫資料；User／Viewer 存取歷史 API 應收到 403。
4. 登出與離開監控後確認舊訂閱結束；伺服器重啟後介面能重新連線。
   閒置接收執行緒結束後，定時更新應自動重建連線並保留有上限的圖表視窗；已失效的 Token、暫停與登出不得自行重連。
5. 保持 Volume，強制結束後端並啟動，確認先前已接受的暫存事件能恢復入庫、不會因重試產生重複 ID。自動化的崩潰邊界測試也列在 `tests/test_realtime.py`。

原生程序的崩潰驗證可從專案根目錄執行 `python scripts/recovery_test.py --port 8001 --events 20 --output test-results/restart.json`；需要已遷移的驗收用 MariaDB 與 Admin 憑證，設定方式見 README。實測已在資料庫尚有 0 筆的情況下強制結束程序，重啟後恢復全部 20 個唯一事件、暫存降為 0；[原始報告](evidence/restart.json) 保留事件 ID 供追溯。

## 負載測試

在專用驗收環境將 `.env` 的 `GENERATOR_INTERVAL_SECONDS` 設為 `0.1`，執行 `docker compose up -d --force-recreate backend`。安裝測試依賴後執行：

```bash
python scripts/load_test.py --clients 20 --duration 60 --expected-rate 10 --minimum-ratio 0.95 --output load-report.json
```

程式會互動式詢問測試帳號密碼，也可透過 `LOAD_USERNAME`、`LOAD_PASSWORD` 環境變數提供。每個連線使用 JWT 認證，記錄接收速率、重複數與延遲；任一連線中斷會讓測試失敗，不會默默重連掩蓋問題。預設門檻為每個連線至少達到目標速率的 **95%**，且無重複事件；報告的 `minimum_ratio` 會記錄本次門檻。完成後將生成間隔改回 `1` 並重新建立後端容器。

2026-12-03 原生 MariaDB／FastAPI 的實測中，20 個連線各收到 571 筆／60 秒，約每秒 9.52 筆，無重複；延遲中位數 5.0 ms、P95 8.58 ms。此數字是該本機環境的結果，不代表其他硬體或遠端網路的保證；詳見 [實測紀錄](validation.md) 與 [原始報告](evidence/load.json)。

## 持久化與系統管理

- 執行 `docker compose down` 再啟動，確認使用者及資料仍存在；此步驟不可加 `--volumes`。
- Admin 應能查看稽核日誌與資料庫連線池／連線狀態。
- HTTP 日誌與資料庫稽核記錄不可包含密碼、JWT 或資料庫密碼。
- 資料庫中斷期間，批次入庫失敗的系統事件先存入 Volume；恢復後 Admin 可查詢 `system.batch_failed` 與 `system.batch_recovered`，可查看發生次數與首末時間。

## 自動化完整驗收

- `python tests/browser_acceptance.py --output test-results/browser.json`：使用真實 Chromium 操作註冊／登入、即時圖表、CRUD、CSV／JSON 上傳、篩選分頁、Excel 下載、Admin／Viewer 與登出。須先安裝 `tests/browser-requirements.lock.txt` 及 Chromium。
- `python scripts/compose_acceptance.py persistence --output test-results/compose-persistence.json`：只在隔離的 Docker 驗收部署使用。確認容器 ID 已變更但 Volume 名稱相同，帳號、記錄擁有者與歷史事件保留；另停用資料庫再恢復，查驗系統錯誤／恢復日誌，並對 20 筆未入庫事件執行容器 KILL／恢復。
- GitHub Actions 執行特殊字元密碼、上述真實瀏覽器及 Docker 驗收，報告保存在 `acceptance-reports` artifact。實測結果仍以 [驗證紀錄](validation.md) 所列執行為準。
