# 原始驗收證據

本地驗收 JSON 原樣複製自驗收工具輸出；`ci.json` 摘錄 GitHub Actions API 的工作狀態與日誌結果，包含容器端到端測試的原始 JSON。檔案未包含登入密碼、JWT 或資料庫憑證。時間戳使用 UTC，當地顯示時區為 Asia/Taipei。

| 檔案 | 驗證內容 |
|---|---|
| [e2e.json](e2e.json) | 真實 HTTP／WebSocket 功能、批次入庫與權限 |
| [load.json](load.json) | 20 連線、60 秒負載與事件延遲 |
| [restart.json](restart.json) | 在批次入庫前強制結束程序，再恢復 20 個唯一事件 |
| [ws-role-revocation.json](ws-role-revocation.json) | 三次角色變更後 WebSocket 撤銷時間與關閉代碼 |
| [ci.json](ci.json) | Ubuntu 遠端 MariaDB 測試、Docker 建置、服務健康與端到端驗證 |

測試環境、解讀與未驗證項目見 [驗證紀錄](../validation.md)。
