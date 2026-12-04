# 原始驗收證據

驗收工具的 JSON 原樣保存；`ci.json`、`ci-remediation.json` 與 `review-native.json` 是 GitHub API／日誌或本地執行結果的摘要。`ci-browser.json` 與三份 `ci-compose-*.json` 直接取自成功 CI 的 artifact，下載時已核對 SHA-256。檔案未包含登入密碼、JWT 或資料庫憑證。時間戳使用 UTC，當地顯示時區為 Asia/Taipei。

| 檔案 | 驗證內容 |
|---|---|
| [e2e.json](e2e.json) | 真實 HTTP／WebSocket 功能、批次入庫與權限 |
| [load.json](load.json) | 20 連線、60 秒負載與事件延遲 |
| [restart.json](restart.json) | 在批次入庫前強制結束程序，再恢復 20 個唯一事件 |
| [ws-role-revocation.json](ws-role-revocation.json) | 三次角色變更後 WebSocket 撤銷時間與關閉代碼 |
| [ci.json](ci.json) | Ubuntu 遠端 MariaDB 測試、Docker 建置、服務健康與端到端驗證 |
| [ci-remediation.json](ci-remediation.json) | 四項修正後的成功 CI、69 項測試及驗收 artifact 雜湊 |
| [ci-browser.json](ci-browser.json) | CI 真實 Chromium 的 11 組操作與清理結果 |
| [ci-compose-configuration.json](ci-compose-configuration.json) | CI 使用含特殊字元的資料庫密碼 |
| [ci-compose-smoke.json](ci-compose-smoke.json) | 修正後 Docker HTTP／WebSocket 端到端驗證 |
| [ci-compose-persistence.json](ci-compose-persistence.json) | 容器／Volume 重建、真實資料庫中斷與 20 筆事件強制中止恢復 |
| [browser-native.json](browser-native.json) | 本地 Chromium 的相同 11 組真實介面流程 |
| [review-native.json](review-native.json) | 本地 69 項測試、遷移、Swagger 與憑證掃描摘要 |

測試環境、解讀與未驗證項目見 [驗證紀錄](../validation.md)。
