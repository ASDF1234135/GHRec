# 前後端接口文件

> 前端（[`web/`](../web)）與後端（[`service/`](../service)）之間的契約。設計背景見 [spec.md](spec.md)「線上服務」；本文只寫**接口該長什麼樣**。
> 契約變更時，同一個 PR 要同步改：本文、[`web/src/api.ts`](../web/src/api.ts)、[`web/dev/mockApi.ts`](../web/dev/mockApi.ts)、後端。
> 標記：✅ 後端已實作（[`service/`](../service)，有測試）　⚠️ 已實作但有未驗證之處　❌ 尚未實作（更新日期 2026-12-21）

## 1. 通則

| 項目 | 約定 |
| --- | --- |
| 路徑 | 前端一律呼叫 `/api/...`（同源）。CDN（線上）或 Vite dev proxy（本機）轉發到後端並**去掉 `/api` 前綴**，所以後端路由沒有 `/api`，下文路徑皆為後端路徑 |
| 格式 | 請求與回應皆為 JSON（`Content-Type: application/json`），UTF-8；唯一例外是兩個 OAuth 的 302 |
| 驗證 | 無 `Authorization` header；token 放在 httpOnly cookie，前端 JavaScript 讀不到。前端呼叫一律帶 `credentials: "same-origin"` |
| CORS | 不需要（同源）。後端不要加 CORS 中介層 |
| 錯誤格式 | FastAPI 預設：`{"detail": "訊息"}`；422 的 `detail` 是欄位錯誤陣列 |
| 時間 | 只有 `/health` 的 `artifact_time`（ISO 8601，UTC） |

**前端對狀態碼的處理（後端請遵守語意，不要換碼）**

| 狀態碼 | 前端行為 |
| --- | --- |
| 401 | 清掉記憶的 session，重呼叫 `POST /auth/session`，**重試原請求一次**；仍 401 就當錯誤顯示 |
| 429 | 顯示「請求太頻繁，請稍後再試」，不重試。建議附 `Retry-After`（秒），前端目前不讀 |
| 其他非 2xx | 顯示「暫時無法取得推薦」。`/feedback` 的任何失敗都直接忽略 |

## 2. 身分與 cookie

身分有兩種，使用同一種 JWT：

| 身分 | `sub` | 取得方式 |
| --- | --- | --- |
| 匿名 | `anon:<uuid4>` | `POST /auth/session`（沒有有效 cookie 時自動簽發） |
| GitHub | `gh:<GitHub 數字 id>` | OAuth 登入（第 4 節） |

**Session cookie**

| 屬性 | 值 |
| --- | --- |
| 名稱 | `ghrec_session` |
| 內容 | JWT（HS256，簽章金鑰來自環境變數 `JWT_SECRET`） |
| 屬性 | `HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=604800`（7 天） |

JWT claims：

```json
{ "sub": "anon:3f2c…", "iat": 1766000000, "exp": 1766604800, "login": "octocat" }
```

- `login` 只有 GitHub 身分才有（公開資訊，供畫面顯示）。
- 後端取 session ID 一律用 `sub`，**不信任請求本文中的任何 session 欄位**。
- 缺少、過期、簽章錯誤一律回 401。
- 本機 http 開發：Chrome 接受 localhost 上的 `Secure` cookie，Safari 不接受；需要時用環境變數關掉 `Secure`（僅 dev）。
- 前端用 `SameSite=Lax` + JSON POST 擋 CSRF，所以 POST 端點必須要求 JSON body 或無 body，不要接受 form 編碼。

## 3. 端點總覽

| 端點 | 驗證 | 前端使用 | 後端現況 |
| --- | --- | --- | --- |
| `POST /auth/session` | 無 | 啟動時、401 後 | ✅ |
| `GET /auth/github/login` | 無 | 「以 GitHub 登入」連結 | ✅ 未設定 GitHub 環境變數時回 503 |
| `GET /auth/github/callback` | 無（OAuth 回呼） | 由 GitHub 導回 | ⚠️ 只對模擬的 GitHub 測過，尚未用真的 OAuth App 驗證 |
| `POST /auth/logout` | 有 cookie 即可 | 「登出」按鈕 | ✅ |
| `DELETE /me` | GitHub 身分 | 尚未使用 | ✅ |
| `POST /recommend` | 需要 | 有喜歡清單或 GitHub star 時 | ✅ |
| `GET /trending` | 公開 | 沒有清單也沒有 star 時 | ✅ |
| `POST /feedback` | 需要 | 曝光、點擊 | ✅ |
| `GET /similar/{owner}/{repo}` | 公開 | 尚未使用 | ✅ |
| `GET /health` | 公開 | 不使用 | ✅ |

## 4. 端點細節

### `POST /auth/session`

取得目前身分；沒有有效 cookie 就簽發匿名 JWT。**冪等**：已有有效 cookie 時不換發。

- 請求：無 body
- 回應 200：

```json
{ "kind": "anon" }
{ "kind": "github", "login": "octocat", "stars": 42 }
```

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `kind` | `"anon" \| "github"` | 必有 |
| `login` | string | 僅 github |
| `stars` | integer | 僅 github；目前快取在 Redis 的 star 筆數（最多 100），前端顯示「已納入最近 N 筆 star」 |

- 簽發時加 `Set-Cookie: ghrec_session=…`
- 錯誤：429（依 IP 限流）
- 前端：每次頁面載入呼叫一次；結果記憶在記憶體，401 時重取

### `GET /auth/github/login`

開始 OAuth。前端以**整頁導向**（`<a href="/api/auth/github/login">`），不是 fetch。

- 產生隨機 `state`，設定 `Set-Cookie: ghrec_oauth_state=<state>; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=600`
- 回應 302 → `https://github.com/login/oauth/authorize?client_id=…&redirect_uri=…&state=<state>`（**不帶 scope**）
- `state` cookie 必須是 `Lax`：從 github.com 導回是跨站的頂層 GET，`Strict` 會讓 cookie 送不出去
- 錯誤：429（依 IP 限流）

### `GET /auth/github/callback?code=…&state=…`

- 比對查詢參數 `state` 與 `ghrec_oauth_state` cookie，不符或缺少 → 400 `{"detail": "invalid state"}`，不做其他事
- 使用者在 GitHub 按拒絕（`error=access_denied`）→ 302 `/`，維持原身分
- 成功流程：
  1. 以 client secret 用 `code` 換 access token
  2. `GET https://api.github.com/user` 取 `id`、`login`
  3. `GET https://api.github.com/user/starred?per_page=100` 取最近 100 筆 star
  4. **丟棄 access token，不儲存、不寫日誌**
  5. star 清單寫入 Redis：`stars:gh:<id>`，TTL 7 天（與 session cookie 同長；若較短，登入還有效但 star 已消失）
  6. 簽發 `sub=gh:<id>` 的 JWT，`Set-Cookie: ghrec_session=…`（取代匿名 cookie）；清掉 `ghrec_oauth_state`
  7. 302 → `/`
- GitHub API 失敗 → 502 `{"detail": "github unavailable"}`

### `POST /auth/logout`

- 請求：無 body
- 回應 200 `{"ok": true}`，並 `Set-Cookie: ghrec_session=; Max-Age=0; Path=/`
- 匿名也可呼叫，無副作用。前端接著會呼叫 `POST /auth/session` 回到匿名
- 不刪 Redis 中的 star（要刪請用 `DELETE /me`）

### `DELETE /me`

刪除本人資料（前端 UI 尚未接）。

- 只有 GitHub 身分：匿名 → 403，無 token → 401
- 刪除 Redis 中該 `sub` 的 star 與 session 資料，並清 cookie（同 logout）
- 回應 200 `{"ok": true}`
- 回饋事件表只存 `sub` 的加鹽雜湊；對應列由每週批次 job 刪除，不即時（見 spec）

### `POST /recommend`

個人化推薦。

請求：

```json
{ "likes": ["facebook/react", "vuejs/core"], "k": 10 }
```

| 欄位 | 型別 | 限制 | 說明 |
| --- | --- | --- | --- |
| `likes` | string[] | 最多 100 筆；每筆 `owner/name`（`[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+`） | 使用者手動輸入的喜歡 repo。可為空：前端在清單為空**且**沒有 GitHub star 時才改打 `/trending`（有 star 時清單為空也打 `/recommend`，歷史就是 star）。不認識的 repo 會被忽略 |
| `k` | integer | 1–50，預設 10 | 回傳筆數 |

回應 200：

```json
{
  "items": [
    { "repo": "vuejs/core", "score": 1.82, "sources": ["item_knn", "trending"] }
  ],
  "request_id": "a1b2c3d4e5f6",
  "pipeline_version": "3f9a0c1d2e4b"
}
```

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `items[].repo` | string | `owner/name`；前端據此組出 `https://github.com/<repo>` |
| `items[].score` | number | 精排分數；前端顯示到小數點後 2 位 |
| `items[].sources` | string[] | 提供這個候選的召回管道名稱；前端原樣當標籤顯示 |
| `request_id` | string | 本次請求識別，曝光與點擊回饋要帶回。目前為 12 位十六進位字串，前端視為不透明字串 |
| `pipeline_version` | string | 目前模型檔內容的雜湊（12 位十六進位），與 `/health` 的 `version` 相同；前端不讀 |

行為：

- **歷史 = 手動 `likes` 在前、GitHub star 在後，去重後取前 100 筆**（匿名則只有 `likes`）。這個合併順序是本文提出的決定，spec 未規定，確認後再改回 spec
- **快取鍵必須包含合併後的完整歷史與 `k`，不能只看請求中的 `likes`**。後端已照此實作並有測試（兩個 star 不同的使用者、相同 `likes`，各自計算、不共用快取）
- 限流：依 `sub` 與 IP，每分鐘超過 `RATE_LIMIT`（預設 60）回 429
- 錯誤：401、422（格式或上限不符）、429
- 結果快取 10 分鐘，快取鍵含模型版本

### `GET /trending?k=10&language=Python`

- 查詢參數：`k`，1–50，預設 10；`language` 選填（1–50 字元，GitHub 主要語言名稱，不分大小寫；`C++`、`C#` 要 URL 編碼）
- 公開；結果在伺服器端快取 1 小時（首次請求時計算，不是排程預先計算）
- 帶 `language` 時只在該語言的 repo 中取熱門；模型中沒有這個語言 → 200、`items` 為空
- 模型沒有語言資料（舊的模型檔，或訓練時沒有 repo 中繼資料）→ 503 `{"detail": "language data not available"}`
- 限流：依 IP，每分鐘超過 `RATE_LIMIT` 回 429（與 `/similar` 共用計數）
- 錯誤：422、429、503
- 回應 200：同 `/recommend` 的 `items`；**回傳 `request_id`**（後端已實作），否則趨勢結果的曝光與點擊無法回報，前端現在遇到沒有 `request_id` 的回應就不送回饋
- 語意：不帶任何歷史的推薦（實質為熱門度）

### `POST /feedback`

曝光與點擊，即發即忘。

```json
{ "event": "impression", "request_id": "a1b2c3d4e5f6", "repo": "vuejs/core" }
```

| 欄位 | 型別 | 限制 |
| --- | --- | --- |
| `event` | string | `impression` 或 `click` |
| `request_id` | string | 取自 `/recommend` 或 `/trending` 的回應 |
| `repo` | string | `owner/name` |

- 回應 200 `{"ok": true}`；session 取自 cookie，不收 `session_id`
- 前端以 `fetch(..., {keepalive: true})` 送出，**不看回應、不重試、失敗不顯示**，所以後端可以非同步處理，也不必擔心重複送（前端每張卡片每次結果只送一次 impression，點擊每次點一次）
- 後端寫事件時帶上 `sub` 的加鹽雜湊（不是明碼）與 A/B 組別
- 限流：依 `sub` 與 IP，每分鐘超過 `RATE_LIMIT` 的 5 倍（預設 300）回 429；曝光每張卡片送一次，所以比 `/recommend` 寬鬆。前端忽略失敗
- 錯誤：401、422、429

### `GET /similar/{owner}/{repo}`

物品對物品的相似 repo（ItemKNN 共現餘弦相似度）；前端尚未使用。

- 路徑參數：`owner`、`repo` 各為 `[A-Za-z0-9_.-]+`、最多 100 字元，大小寫需與模型一致
- 查詢參數：`k`，1–50，預設 10
- 回應 200：`{"items": [...], "request_id": "…"}`，`items` 欄位同 `/recommend`，`score` 是相似度（0–1，不是精排分數），`sources` 固定為 `["item_knn"]`；同一擁有者最多 2 筆；沒有共現鄰居時 `items` 為空
- 公開；結果在伺服器端快取 1 天
- 限流：同 `/trending`
- 錯誤：404 `{"detail": "unknown repo"}`、422、429

### `GET /health`

回應 200：

```json
{ "status": "ok", "repos": 12345, "version": "3f9a0c1d2e4b", "artifact_time": "2026-12-21T03:00:00+00:00" }
```

`version` 是模型檔內容的雜湊；`artifact_time` 是模型存檔時間（UTC），舊的模型檔沒有記錄時改用檔案修改時間。後端現況 ✅。給負載平衡器與冒煙測試使用，前端不呼叫。

## 5. 流程

**頁面載入**

```text
瀏覽器                         後端
  │ POST /auth/session ────────▶ 無有效 cookie → 簽發匿名 JWT
  │◀──── 200 {kind} + Set-Cookie ┘
  │ GET /trending（清單為空）或 POST /recommend（有清單）
  │◀──── 200 {items, request_id}
  │ 卡片進入畫面 → POST /feedback (impression) ×N
```

**GitHub 登入**

```text
瀏覽器                    後端                       GitHub
  │ GET /auth/github/login ─▶ 設 state cookie
  │◀─ 302 ─────────────────── │
  │ ──────────────────────────────────────────────▶ 授權頁
  │◀──────────────────────────────────────────────── 302 /auth/github/callback?code&state
  │ GET /auth/github/callback ▶ 驗 state → 換 token → 取 user 與 star → 丟棄 token
  │◀─ 302 / + Set-Cookie(gh JWT)
  │ 頁面重新載入 → POST /auth/session → {kind:"github", login, stars}
```

**401 自動恢復**

```text
POST /recommend → 401（cookie 過期或被竄改）
POST /auth/session → 200（舊 cookie 無效，簽發新的匿名 cookie）
POST /recommend（重試一次）
```

注意：GitHub 身分的 cookie 過期後，恢復出來的是**匿名**身分，使用者需要重新登入。前端目前不提示這件事。

## 6. 後端設定

| 環境變數 | 狀態 | 說明 |
| --- | --- | --- |
| `MODEL_PATH` | 已有 | 預設 `artifacts/champion.pkl` |
| `DYNAMODB_TABLE` | 部署環境使用 | 快取、限流與 star 清單的資料表；本文提到的 Redis 在部署環境都是它 |
| `REDIS_URL` | 已有 | 自架時的替代。兩者都未設定時退回行程內字典（僅單一副本或開發） |
| `RATE_LIMIT` | 已有 | 每分鐘次數，預設 60 |
| `JWT_SECRET` | 新增，**必填** | 簽章金鑰，放密鑰服務；未設定時服務啟動即失敗；輪替會使所有 session 失效 |
| `SUB_SALT` | 新增，選填 | 回饋事件中 `sub` 雜湊的鹽；未設定時用 `JWT_SECRET`（輪替金鑰會讓雜湊改變，正式環境請另設） |
| `ORIGIN_SECRET` | 在 CDN 後**必設** | 設定後只接受帶 `x-origin-secret` 的請求（CloudFront 會加上），其餘回 403，`/health` 除外；IP 限流改用 CloudFront 寫入的 `x-viewer-ip`。不設的話所有使用者共用同一個 IP，全站很快就 429。由 Terraform 產生 |
| `APP_SECRET_ID` | 選填 | Secrets Manager 中的 JSON（`JWT_SECRET`、`SUB_SALT`、`GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET`），啟動時載入為環境變數 |
| `COOKIE_SECURE` | 新增，選填 | 設為 `0` 才關閉 cookie 的 `Secure`，僅限本機 http 開發 |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | 新增 | dev 與 prod 各一個 OAuth App |
| `GITHUB_REDIRECT_URI` | 新增 | callback 的完整 URL，需與 OAuth App 設定一致 |

新增 Python 依賴：JWT 函式庫（PyJWT）；呼叫 GitHub 用 `httpx`（目前只在 dev 依賴）。

## 7. 本機開發

| 方式 | 指令 | 說明 |
| --- | --- | --- |
| 前端 + mock | `cd web && npm run dev:mock` | 不需後端；mock 依本文契約回應，用 cookie 模擬身分，`/auth/github/login` 直接登入成 `octocat`。mock **不做**欄位驗證與限流 |
| 前端 + 真後端 | 先啟動 `JWT_SECRET=<至少 32 字元> COOKIE_SECURE=0 uvicorn service.app:app --port 8000`，再 `cd web && npm run dev` | Vite 把 `/api/*` 轉到 `http://localhost:8000` 並去前綴；`API_URL` 可改目標。需要與目前程式相符的 `MODEL_PATH` 模型（舊的 pickle 會在推薦時出錯）。測 GitHub 登入時，OAuth App 的 callback URL 要設成 `http://localhost:5173/api/auth/github/callback`，cookie 才會落在前端的來源 |

## 8. 契約驗收清單（後端實作時對照）

- [x] `POST /auth/session`：無 cookie 時簽發匿名；有有效 cookie 時不換發；GitHub 身分回 `login`、`stars`
- [x] 過期、竄改、缺少 token 打 `/recommend`、`/feedback` 皆回 401
- [x] `/recommend`、`/feedback` 不再接受也不再要求 `session_id`；請求中多帶也要忽略
- [x] 換 `sub` 不能繞過限流：`/auth/session`、`/auth/github/*` 依 IP 限流
- [x] callback：`state` 不符回 400；成功後 Redis 有 `stars:gh:<id>`，且任何地方都沒有 access token（access token 只存在 `fetch_github()` 的區域變數；僅以模擬的 GitHub 測過）
- [x] `/recommend` 快取鍵含合併後歷史：兩個不同 star 的 GitHub 使用者、相同 `likes`，結果不互相污染
- [x] `/trending` 回傳 `request_id`
- [x] `DELETE /me`：匿名 403、GitHub 清除資料
- [x] 既有的 [`tests/test_ghrec.py`](../tests/test_ghrec.py)（`/recommend` 測試帶 `session_id`）隨 API 一起更新
