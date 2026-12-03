# 驗證紀錄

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
