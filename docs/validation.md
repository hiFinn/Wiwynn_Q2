# 驗證紀錄

## 2026-12-04 修正後的完整驗收

已驗證的程式提交為 `bef16e7f709e45ee13b2063b9e5778d5301f3599`。[GitHub Actions 執行 47287404657](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47287404657) 的 `mariadb-tests` 與 `compose-smoke` 皆成功；[CI 清單與雜湊](evidence/ci-remediation.json) 保存工作步驟及 artifact SHA-256，下載後已核對雜湊。以下結果是這次實際執行的驗收，不以早期測試取代。

| 項目 | 實際結果 | 證據 |
|---|---|---|
| 本地真實 MariaDB 完整測試 | 69 項通過，24.17 秒 | [本地驗收摘要](evidence/review-native.json) |
| Ubuntu CI 真實 MariaDB 完整測試 | 69 項通過，15.60 秒；8 個上游 Streamlit／NumPy 棄用警告 | [CI 執行](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47287404657)、[CI 摘要](evidence/ci-remediation.json) |
| Alembic 0002 與模型一致性 | CI upgrade／check／downgrade／upgrade 通過；本地既有資料庫升級與 check 通過 | [CI 摘要](evidence/ci-remediation.json)、[本地摘要](evidence/review-native.json) |
| 特殊字元資料庫密碼 | 原始密碼含 `@:/?#%+$`，完整 Docker 服務啟動並可認證／讀寫 | [設定報告](evidence/ci-compose-configuration.json)、[HTTP／WebSocket 報告](evidence/ci-compose-smoke.json) |
| 真實 Chromium 介面驗收 | CI 11 組流程全部通過，17.32 秒；本地同流程 126.12 秒 | [CI 原始報告](evidence/ci-browser.json)、[本地原始報告](evidence/browser-native.json) |
| 保留 Volume 的容器重建 | db／backend／frontend 容器 ID 全部改變；Volume 名稱一致，帳號、資料內容與擁有者、3 個歷史事件仍存在 | [Docker 持久化報告](evidence/ci-compose-persistence.json) |
| 真實資料庫中斷與恢復 | 停止 MariaDB 後保留待入庫資料；恢復後 5 個檢查事件入庫，批次及日誌寫入器的失敗／恢復事件可由 Admin 查詢，未發現憑證 | [Docker 持久化報告](evidence/ci-compose-persistence.json) |
| 真實容器強制中止 | 20 筆已接受事件尚未入庫時 KILL；暫存保留 20 筆，重新建立容器後恢復 20 個唯一事件，待入庫數為 0 | [Docker 持久化報告](evidence/ci-compose-persistence.json) |
| 長範圍趨勢 | 5,001 個小時區間自動改用日彙整，筆數／總和與完整統計一致；跨月、年、十年範圍仍保留兩端資料 | `tests/test_analytics_ranges.py`，已納入 69 項測試 |
| 閒置 WebSocket 與混合精度時間 | 實際閒置 worker 結束後由 fragment 重建、保留視窗；Token 撤銷／登出／暫停不重連；秒／微秒混合資料可正常呈現 | `frontend/tests/test_frontend.py`；真實瀏覽器匯入及 CRUD 流程 |
| 系統診斷與排程 | 日誌重啟恢復、提交後中斷、防止重複、同類合併、遮蔽；批次時間與筆數門檻均實際啟動排程測試 | `tests/test_system_logs.py`、`tests/test_realtime.py`；另有 Docker 中斷實測 |
| 原題與提交物複核 | 未發現明列功能、技術或提交項目缺漏；Swagger／認證、ORM、README、範例與架構圖已核對 | [逐項需求對照](requirements.md) |

69 項 pytest 案例包含後端、前端與設定驗證，Linux 與 Windows 執行的是同一組，不能相加為 138 項。11 組 Chromium 流程及 Docker 中斷／重建是另外的整合驗收。CI 原始 JSON 由 `acceptance-reports` artifact 下載，未追改內容；`review-native.json` 與 `ci-remediation.json` 是執行結果摘要。四項自評問題均已修正，並額外修正真實介面驗收發現的混合時間精度問題。

## 初版驗收紀錄（保留原始證據）

本地原生驗證日期：2026-12-03（Asia/Taipei），使用官方 MariaDB 11.7.2 Windows 執行檔、asyncmy 與 Python 3.12。遠端容器驗證日期：2026-12-04（Asia/Taipei），使用 GitHub Actions Ubuntu 執行器及 Docker。以下分別列示各環境的實際結果。

| 項目 | 狀態 | 證據與結果 |
|---|---|---|
| 本地 API 與權限測試 | 已通過 15 項 | SQLite 快速測試；包含認證、共享讀取、擁有者限制、CSV／JSON 匯入、分析、Excel、JWT 過期及上限 |
| 持久化暫存與重試測試 | 已通過 9 項 | 暫存恢復、單一寫入者、容量、損壞偵測、入庫重試與提交後清除前的中斷情境 |
| MariaDB 整合測試 | 已通過 24 項 | 相同的 15 項 API 與 9 項可靠性測試，在 MariaDB 11.7.2 全部通過，耗時 9.24 秒；不是額外 24 項不同測試 |
| Alembic 遷移 | 已通過 | upgrade／check／downgrade／upgrade 通過，無模型差異 |
| Streamlit 自動化驗證 | 已通過 10 項 | AppTest 與前端用戶端測試；另完成真實後端頁面整合檢查 |
| 瀏覽器視覺檢查 | 已完成 | 實際開啟 Streamlit 頁面，檢查即時圖表與資料呈現 |
| 實際 HTTP／WebSocket 整合 | 已通過，4.61 秒 | [原始報告](evidence/e2e.json)：HTTP 認證、CRUD／擁有者限制、統計、Excel、WebSocket、異常、歷史入庫、登出斷線與管理功能；測試資料已清理、測試帳號已停用 |
| 角色變更後 WebSocket 撤銷 | 已通過 3 次 | [原始報告](evidence/ws-role-revocation.json)：分別在 4.016／4.000／4.032 秒後以 4401 關閉，均在 5 秒內 |
| 實際程序崩潰恢復 | 已通過 | [原始報告](evidence/restart.json)：強制結束前已推送 20 筆、資料庫尚未寫入；暫存保留 20 筆，重啟後恢復為 20 個唯一事件，待入庫數降為 0 |
| 20 連線負載 | 已通過 95% 門檻 | [原始報告](evidence/load.json)：60 秒內每個連線收到 571 筆，9.52 筆／秒，無重複；延遲中位數 5.0 ms、P95 8.58 ms |
| Docker Compose 設定 | 已通過 | 官方 Compose v5.8.1 執行 `config --quiet` 通過 |
| 依賴弱點檢查 | 已通過 | 鎖定依賴經 `pip-audit` 檢查，未回報已知弱點；測試依賴已更新至 pytest 9.2／pytest-asyncio 1.5 |
| Docker 映像建置與容器啟動 | 已於 Ubuntu CI 通過 | 2026-12-04 的 `compose-smoke` 實際建置映像、啟動完整 Compose 服務，通過 HTTP／WebSocket／持久化／權限整合及 Streamlit 健康檢查；[執行紀錄](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47148653638)、[CI 證據](evidence/ci.json) |
| GitHub 上傳 | 已完成，私有儲存庫 | [hiFinn/Wiwynn_Q2](https://github.com/hiFinn/Wiwynn_Q2)；已驗證程式提交 `69f4b0ec073735963693a2fbd6c2f90c0c10b597` |
| 遠端 MariaDB 與完整服務 CI | 兩項工作皆成功 | 2026-12-04 的 `mariadb-tests` 與 `compose-smoke` 均為 success；[執行紀錄](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47148653638)、[CI 證據](evidence/ci.json) |

## 證據範圍

`docs/evidence/` 保存執行工具產生的 JSON 報告，未包含密碼、Token 或連線憑證。API 與暫存測試在 SQLite、MariaDB 重跑的是同一組 24 個案例；加上 10 個前端案例，共 34 個自動化案例。程序崩潰、實際 HTTP／WebSocket 及負載屬另外執行的整合驗證。

負載的設定目標為每秒 10 筆、20 個監控連線，驗收門檻為每個連線至少 9.5 筆／秒且無重複。實測 571／60 = 9.5167 筆／秒，符合門檻；JSON 顯示值四捨五入為 9.52。報告保存於新增 `minimum_ratio` 欄位之前，因此原始 JSON 沒有該欄位；當前腳本會明確記錄，原始證據未追改。延遲是同一台電腦的測量結果，依賴用戶端與伺服器時間一致。

崩潰測試使用專用後端連接埠 8001 與獨立暫存，直接終止程序以避開正常關閉時的最後入庫。這驗證程序中斷與重啟恢復，並不等同主機磁碟損毀或儲存設備斷電測試。

本地 MariaDB 與應用程式實測採 Windows 原生方式；開發主機沒有 Docker Engine，本機未執行容器。Docker 映像建置、完整服務啟動及整合測試已改由 GitHub Actions Ubuntu 執行器實際完成。[成功的工作流程](https://github.com/hiFinn/Wiwynn_Q2/actions/runs/47148653638) 對應程式提交 `69f4b0ec073735963693a2fbd6c2f90c0c10b597`，包含 `mariadb-tests` 與 `compose-smoke` 兩項成功工作；詳見 [CI 證據](evidence/ci.json)。原有本地報告的日期與測量結果保持原樣，遠端成功結果不替代本地負載或程序崩潰測試。
