# 壓測

`recommend.js` 是一支 k6 腳本，以固定到達率混合三類流量，門檻為整體與各類 p99 < 200 ms、錯誤率 < 0.1%。

```bash
# 本機（Docker Desktop）：服務要設 COOKIE_SECURE=0（http 送不出 Secure cookie）
docker run --rm -i -e BASE_URL=http://host.docker.internal:8000 grafana/k6 run - < loadtest/recommend.js
```

公開網站的 API 有 `/api` 前綴，`BASE_URL` 寫成 `https://<網站>/api`；直接打後端則不加。**只對自己的服務執行。**

| 環境變數 | 預設 | 說明 |
| --- | --- | --- |
| `BASE_URL` | 必填 | |
| `RATE` | 1 | 每秒請求數 |
| `DURATION` | `1m` | |
| `SHARE_HISTORY` | 50 | 有歷史的使用者：`/recommend`，20–50 筆喜歡 |
| `SHARE_NEW` | 30 | 新使用者：`/recommend`，1–3 筆喜歡 |
| `SHARE_PUBLIC` | 20 | `/trending` 與 `/similar` 各半 |

- **限流**：服務預設每 IP、每 session 每分鐘 60 次（`RATE_LIMIT`），k6 的所有虛擬使用者共用一個 IP，所以 `RATE` 大於 1 時，要先在受測環境調高 `RATE_LIMIT`。429 不算錯誤也不計入延遲，另記在 `rate_limited`；超過 1% 時該次結果無效，門檻會失敗。
- **`dropped_iterations`** 大於 0 代表服務或 k6 跟不上設定的速率，實際負載低於 `RATE`。
- **「有歷史」是模擬的**：腳本無法登入 GitHub，改用長的喜歡清單；登入者多一次讀取 star 的快取查詢，這裡量不到。
- 清單隨機產生，`/recommend` 幾乎都沒命中結果快取，比真實流量吃重；`/trending` 與 `/similar` 預熱後多半命中。
