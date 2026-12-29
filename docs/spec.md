# GitHub Repo 推薦系統：工程階段與服務架構

> **這是一份活文件。** 可隨實作調整；改變決策時，先更新下面的「目前與本文的差異」，穩定後再併入內文。
> 原文中的兩張圖（服務架構、八週路線圖）匯出時沒有帶出。

## 目前與本文的差異（2026-12-22）

內文已依本表更新過明顯過時的部分；「本文」欄指原始設計（2026-11-04）。

| 主題 | 本文 | 實際 |
| --- | --- | --- |
| 雲端 | GCP（附 Azure 對照） | AWS 雪梨 `ap-southeast-2`（帳號指定的唯一區域），Terraform 在 `infra/`；dev 與 prod 的資料平台（prod 每日排程啟用，dev 關閉）、API、前端、監控已部署；重訓在 GitHub Actions |
| 訓練資料與事件回饋 | 事件回饋為必做，曝光與點擊供下一輪訓練 | **訓練資料只來自 GitHub**（GH Archive 事件與 GraphQL 的 repo 中繼資料），本專案使用者互動不納入；`/feedback` 只寫日誌（2026-12-20 決定） |
| 儲存與排程 | GCS、Cloud Run Jobs、Cloud Scheduler、BigQuery、Pub/Sub | S3、ECS Fargate、EventBridge Scheduler；沒有資料倉儲與事件佇列 |
| 環境 | dev、prod 兩個專案 | 同一個 AWS 帳號，以 `ghrec-dev`、`ghrec-prod` 前綴區分（軟隔離） |
| MLflow | Cloud Run + GCS | **不架伺服器**（2026-12-22 決定）；每次重訓的報告 JSON 存 S3。訓練端仍可用 `MLFLOW_TRACKING_URI` 選配記錄；`infra/modules/mlflow`（App Runner，不可用）沒有啟用 |
| 密鑰與告警 | Secret Manager、Cloud Monitoring | Secrets Manager、SNS 與預算通知 |
| GPU | 第一天申請 Vertex AI 配額 | 已有配額（2026-12-21 確認）：SageMaker `ml.g5.xlarge` 訓練隨需與 Spot 各 1；EC2 G/VT、P 為 0 |
| 重訓 | 雲端每週自動重訓與晉升 | GitHub Actions 每週排程（`retrain.yml`），資料與模型放 prod S3；workflow 與角色已寫，尚未 apply 與實跑。`deploy/production.json` 仍是 12-15 的舊紀錄 |
| CI/CD | `production.json` 觸發建置與 canary | PR 上 `terraform plan`、merge 後建映像、`production.json`、服務或前端變更後自動部署並做冒煙測試，失敗換回舊映像（dev 直接、prod 要核准）；結構性變更手動 `terraform apply`。沒有 canary |
| Repo 結構 | `pipelines/`、`training/`、`configs/` | 扁平的 `ghrec/` 套件 |
| 互動訊號 | star、fork、issue、PR | 另含留言與 review |
| 服務執行環境 | 容器服務（Cloud Run）+ Redis | Lambda（同一個映像，經 Lambda Web Adapter）+ HTTP API + CloudFront；快取、限流、star 清單放 DynamoDB。閒置後第一次請求約 5 秒。本文以下提到線上的 Redis，實際都是 DynamoDB；`REDIS_URL` 仍可用於自架 |
| 召回 | LightGCN、雙塔、ItemKNN、趨勢 | ItemKNN、趨勢、同擁有者；ALS 由 `--als N` 開啟，每週重訓用 200；LightGCN、雙塔已實作，預設關閉（管線無顯著進步，見 12-28 日誌） |
| 重排 | 四條規則 | 只有 `owner_dedup`；看過的 repo 在召回時排除 |
| Eval gate | 延遲、記憶體、分群、成本、NDCG | p99、須勝過 ItemKNN、須勝過 champion 的 NDCG@10、新使用者與新 repo 分群相對 champion 不得有超過 2% 且統計顯著的退步 |
| 前端與驗證 | 無前端；匿名 session ID 由瀏覽器產生（cookie） | 新增 `web/` 簡易 React 前端；session 改由伺服器簽發 JWT（httpOnly cookie），session ID 一律取自 token；身分有兩種：匿名（不需登入）與 GitHub 登入（OAuth，GitHub 登入由選做改為必做）。**已實作於 `service/auth.py` 與 `web/`；GitHub OAuth 尚未用真的 OAuth App 驗證** |

Nov 4, 2026 · @William

## 專案概述

八週內建立一個以 GH Archive 為資料源、每日更新的 GitHub repo 推薦服務，涵蓋多路召回、精排、重排三階段模型，並以自動重訓、統一評估與部署流程維持在 production 狀態。

**問題定義**：為 GitHub 使用者推薦他可能會 star 的 repo。互動訊號來自 GH Archive 的公開事件（star、fork、對他人 repo 的 issue、PR、留言與 review），repo 內容特徵由 GitHub API 補齊。訓練資料只來自 GitHub，本服務使用者的曝光與點擊不納入訓練。

**成功標準**

- 資料管線每日自動執行，失敗會告警；可回補任意日期範圍
- 三階段推薦管線在滾動時間窗上，端到端 NDCG@10 明顯優於熱門度與 ItemKNN
- 每週自動重訓，challenger 只有在同一快照上勝過 champion 且通過成本門檻才會上線
- API 在目標流量下達成延遲 SLO，並有壓測前後的優化數據
- 使用者輸入喜歡的 repo 即可取得推薦，曝光與點擊寫入日誌（`sub` 加鹽雜湊）並可分析，不回流訓練

**範圍**

| 類別 | 項目 |
| --- | --- |
| 必做 | 每日擷取與補齊、快照與特徵、多路召回、LightGBM 精排、規則式重排、分階段評估、champion/challenger 重訓、FastAPI 服務、JWT 驗證（匿名與 GitHub 登入兩種身分）、簡易 React 前端、Redis 快取與 session 狀態、回饋日誌（`/feedback`，只記錄）、監控與告警、壓測與優化、Terraform |
| 選做 | 深度精排模型（DCN-V2、DIN）、interleaving 線上實驗、Dagster 資產式編排 |
| 不做（列為獨立專案） | LLM agent 使用者模擬器、對話式推薦 agent、Kubernetes |

## 關鍵設計決策

所有元件以無伺服器服務為主，不跑時不收費；沒有需要持續運作的元件。

| 決策 | 選擇 | 理由 | 替代方案 |
| --- | --- | --- | --- |
| 資料處理 | DuckDB / Polars 處理 GH Archive 小時檔 | 免費、可在本機與 CI 測試、沒有掃描費用的風險 | Athena、倉儲服務 |
| 資料儲存 | S3 上的 parquet；回饋只寫日誌，不設資料倉儲 | 回饋不進訓練，沒有需要倉儲的查詢量 | 資料倉儲 + 事件佇列 |
| 初始資料範圍 | 最近 3 個月，滾動更新 | 過濾後單機可處理，之後再擴大 | 6 個月以上 |
| 編排 | EventBridge Scheduler + ECS Fargate，單一任務內串接各步驟；每週重訓用 GitHub Actions 排程 | 無伺服器、設定最少 | Step Functions、Dagster（資產式，學習價值高但架設成本高） |
| GPU 訓練（未實作） | SageMaker training job，Spot，定期 checkpoint | 只在訓練時計費；EC2 GPU 配額為 0 | EC2 GPU（需另申請配額） |
| 實驗追蹤 | 每次重訓的報告 JSON 存 S3 `reports/retrain/<T>.json` 與 job summary | 每週一次訓練，不需要常駐伺服器與外部 Postgres | MLflow 共用伺服器、SageMaker 實驗追蹤、W&B |
| 模型註冊 | 版本化產物（S3 `models/<version>/champion.pkl`）+ git 內的 `deploy/production.json` | 每次上線都有 git 紀錄，回滾 = revert PR | MLflow Model Registry |
| 服務架構 | 模組化單體 FastAPI，三階段在同一程序內 | 先求簡單，壓測證明瓶頸後再拆 | 微服務 |
| 向量檢索（尚未需要） | FAISS HNSW，索引打包進 image；目前召回直接在記憶體中計算 | 百萬級 repo 需要近似搜尋，免外部服務 | Qdrant、OpenSearch |
| 即時狀態 | Redis：結果快取、限流計數、登入者 star 清單；匿名 session 近期互動未實作 | 不需登入即可限流與快取 | 每次直接呼叫 GitHub API |
| 前端 | Vite + React + TypeScript 單頁，靜態檔放物件儲存 + CDN | 只有一個畫面，不需要 SSR 與路由；靜態託管不跑時不收費；CDN 同源轉發 `/api/*`，不必設 CORS | Next.js |
| 驗證 | 伺服器簽發的 JWT（HS256），放 httpOnly cookie；身分為匿名或 GitHub OAuth 登入，兩者同一種 token | 無狀態、不需帳號資料庫；GitHub 只負責證明身分，不自建密碼；session ID 由伺服器決定，客戶端無法偽造，也不能靠換 ID 繞過限流或污染回饋；cookie 讓 XSS 讀不到 token | 前端存 localStorage 的 Bearer token、Auth0 / Cognito、伺服端 session |
| 基礎設施 | Terraform，dev 與 prod 兩個環境 | 可重建、可審查、避免手動設定漂移 | 手動主控台或 CLI |

## 服務架構

系統分四層：資料層每日擷取事件並更新特徵，MLOps 層每週重訓並經 eval gate 晉升，線上服務執行三階段推薦，回饋與監控層記錄事件與指標。目前只有資料層部署在 AWS；重訓的 workflow 已寫、尚未實跑，線上服務只有程式。

&#91;embedded content: 服務架構 · 資料、訓練與 MLOps、線上服務、回饋與監控四層\]

曝光與點擊事件只寫日誌，供之後的 A/B 分析；不進訓練，沒有回饋迴圈。上圖為原始 GCP 設計。

## 資料層

資料層每日產出一份原始事件分區，並在每次訓練時建立帶版本號的快照；所有特徵都必須符合時間點正確性。

**互動訊號**

| 事件 | 意義 | 權重 |
| --- | --- | --- |
| WatchEvent | star | 1 |
| ForkEvent | fork | 2 |
| IssueCommentEvent（新增留言） | 輕度參與 | 2 |
| IssuesEvent、PullRequestEvent（opened，他人的 repo） | 深度參與 | 3 |
| PullRequestReviewEvent、PullRequestReviewCommentEvent | 深度參與 | 3 |
| PushEvent | 多半是自己的 repo | 不擷取 |

**每日擷取 job（日期 D）**

1. 下載 D 的 24 個小時檔，只保留上表事件與必要欄位
2. 寫入 `raw_events/date=D/events.parquet`（S3），同日重跑直接覆寫（冪等）
3. 品質檢查：24 個檔齊全、事件數在前 7 天平均的 0.5–2 倍、欄位缺失率 ≤ 1%；不通過則 job 失敗並告警，只寫 manifest（含筆數與 `failed`），讓基準能跟著緩降
4. 寫入 manifest：處理時間、筆數、檢查結果
5. 同一 job 接受日期範圍參數，用於回補

**Repo 中繼資料補齊**

- 以 GitHub GraphQL API 抓語言、topics、描述、建立時間、README 開頭
- 只抓事件數超過門檻的活躍 repo（每日最多 5,000 個），7 天內抓過的不重抓；每次抓取追加保存，供時間點查詢
- 遇到 API 速率限制時暫停，下次執行接續

**前處理**

- 去重：同一 (使用者, repo, 事件) 只保留第一次，再合併成每個 (使用者, repo) 一筆，取最大權重
- 移除機器人帳號（名稱以 `[bot]` 結尾；單日互動數異常的偵測未實作）與自己對自己 repo 的互動
- 移除假 repo（`drop_spam`）：GitHub 已查無此 repo，或只有 star 且帶 `photoshop-download`、`maya-2026` 這類誘餌 topic；並移除洗星帳號（至少 2 個、且至少一半的互動 repo 是假的）。沒有中繼資料的 repo 不判斷
- 只用測試段之前的資料做 k-core 過濾（預設使用者 ≥ 5、repo ≥ 10；目前 prod 資料量下會清空，改用 2/3）

**特徵表**

| 特徵表 | 內容 | 更新頻率 |
| --- | --- | --- |
| Repo 特徵表 | 過去 1/7/30 天新增 star、30 天事件數與使用者數 | 每日 |
| 使用者特徵表 | 7/30 天事件數、30 天 repo 數與 star 數 | 每日 |
| 精排特徵 | 各召回的分數與名次、人氣、語言吻合、topic 重疊、repo 年齡 | 訓練與請求時即時計算 |

目前精排不讀上面兩張每日特徵表；README 句向量未實作。

**快照（基準日 T）**

| 區段 | 時間範圍 | 用途 |
| --- | --- | --- |
| 召回訓練 | T−90d 至 T−21d | 訓練召回模型 |
| 精排訓練 | T−21d 至 T−14d | 召回產生候選，以此區段的互動為標籤訓練精排 |
| 驗證 | T−14d 至 T−7d | 調參、early stopping |
| 測試 | T−7d 至 T | 最終評估與 eval gate |

快照版本 = 基準日 + 資料 hash，存在本機 `snapshots/<version>/`。上表為預設值，可用 `--spans` 調整。所有特徵只能使用區段起點之前的資料，例如累積 star 數不可包含測試期間的 star。

## 模型層

目標是三個階段各有統一介面，一條推薦管線就是一份設定檔；換模型只改設定、不改程式。下面的介面與 YAML 尚未實作，目前 `ghrec/pipeline.py` 只以 `quotas` 決定召回管道與名額。

**介面**

```python
class Retriever(Protocol):
    name: str
    resources: Resources            # cpu / gpu，決定在哪裡訓練
    def fit(self, snapshot: Snapshot) -> None: ...
    def retrieve(self, user: UserContext, k: int) -> list[Candidate]: ...
    def save(self, uri: str) -> None: ...

class Ranker(Protocol):
    name: str
    def fit(self, train: RankingDataset, valid: RankingDataset) -> None: ...
    def score(self, user: UserContext, candidates: list[Candidate]) -> np.ndarray: ...

class Reranker(Protocol):
    name: str
    def rerank(self, user: UserContext, scored: list[ScoredItem], k: int) -> list[ScoredItem]: ...
```

```yaml
pipeline:
  retrievers:
    - {name: lightgcn, quota: 200}
    - {name: two_tower, quota: 200}
    - {name: item_knn, quota: 100}
    - {name: trending, quota: 50}
  ranker: lightgbm_lambdarank
  rerankers: [filter_seen, owner_dedup, mmr_diversity, exploration]
```

**召回候選模型**

| 模型 | 角色 | 訓練資源 |
| --- | --- | --- |
| 趨勢 | 新使用者、時效性（近 7 天加權互動量） | CPU |
| 同擁有者 | 歷史中 repo 擁有者的其他 repo | CPU |
| ItemKNN（共同 star） | 強 baseline | CPU |
| ALS | 經典協同過濾 | CPU |
| LightGCN（`--lightgcn N`，預設關閉） | 圖協同過濾；百萬規模要改鄰居抽樣 | CPU（目前規模） |
| 雙塔（`--two-tower N`，預設關閉） | 語言、topics、描述、README 的 TF-IDF 降維向量；抽樣 softmax + logQ 修正 | CPU（目前規模） |

**精排**

- 主力：LightGBM LambdaMART（小樹加正則化，參數以驗證週選定，避免過擬合）；選做：DCN-V2、DIN（GPU）
- 特徵：各召回管道的分數與名次、repo 特徵、使用者特徵、交叉特徵
- 標籤：精排訓練區段內，候選是否有任一互動（0/1）
- 召回與精排使用不同時間區段，避免召回分數在訓練資料上過度自信

**重排規則**

| 規則 | 作用 |
| --- | --- |
| `filter_seen` | 移除已 star 與自己的 repo |
| `owner_dedup` | 同一擁有者最多 2 個 |
| `mmr_diversity` | 以語言與 topic 向量兼顧分數與多樣性 |
| `exploration` | 保留 1–2 個位置給新 repo 或長尾 repo |

目前只有 `owner_dedup`；`filter_seen` 中排除歷史 repo 的部分在召回時完成，`mmr_diversity`、`exploration` 未實作。

**分階段評估**

| 階段 | 指標 | 回答的問題 |
| --- | --- | --- |
| 召回 | 各管道與合併後的 Recall@500 | 好 repo 有沒有進候選，哪個管道貢獻最多 |
| 精排 | 候選上的 NDCG@10 | 好 repo 有沒有排到前面 |
| 端到端 | NDCG@10、Recall@20（主目標：NDCG@10） | 使用者最終看到的結果 |
| 重排 | 列表內多樣性、覆蓋率、新穎性 | 列表的整體體驗 |
| 分群 | 新使用者、新 repo、冷門語言的 NDCG@10 | 是否犧牲了特定族群 |

目前 `ghrec/eval.py` 有：端到端 NDCG@10、候選召回率（不固定 K）、熱門度與 ItemKNN 及其他召回的單獨 NDCG@10、配對差值的 bootstrap 區間、p99，以及分群 NDCG@10：新使用者（歷史最多 1 個 repo）、新 repo（30 天內首次出現）、冷門語言（前 5 名以外，只回報）。Recall@20 與重排指標未實作。

## 訓練與 MLOps

（`.github/workflows/retrain.yml` 已寫，尚未實跑；本機仍可執行 `python -m ghrec.train`。）每週自動重訓：在同一份新快照上重新評估 champion 並訓練 challenger，只有通過硬性門檻且主目標勝出的版本會晉升上線。

**排程工作**

| 工作 | 頻率 | 執行環境 | 產出 |
| --- | --- | --- | --- |
| 擷取與品質檢查 | 每日 | ECS Fargate（已部署） | 原始事件分區、manifest |
| Repo 補齊 | 每日 | 同一任務（已部署） | repo 中繼資料歷史 |
| 特徵更新 | 每日 | 同一任務（已部署） | 特徵表 |
| 重訓與晉升 | 每週一 06:17 UTC，可手動觸發 | GitHub Actions `retrain.yml` | gate 報告；通過時另有模型與 PR |
| 監控指標 | 每日 | 每日任務的最後一步（`ghrec/monitor.py`） | CloudWatch 指標、`reports/monitor/<日期>.json` |

**每週重訓流程**

1. 以 OIDC 角色 `ghrec-ci-train`（只信任 main）從 prod S3 同步 `raw_events/`、`repo_meta/`，並下載 `production.json` 指向的 champion；雜湊與 `version` 不符就失敗。`production.json` 沒有 S3 模型（舊格式）時不帶 champion 訓練
2. 以今天（UTC）為基準日建立新快照，k-core 用 `2,3`（預設 `5,10` 在目前的事件量下沒有資料留下）
3. 訓練 challenger（CPU），在同一快照上重新評估 champion，由 eval gate 比較。GPU 模型送 SageMaker training job 未實作
4. 報告一律寫到 `s3://ghrec-prod-data-643356384256/reports/retrain/<T>.json` 與 job summary
5. 通過 → 上傳模型、自動開 PR 更新 `production.json`；不通過 → 保留 champion，報告記錄原因，run 仍算成功。程式出錯才算失敗

前提：repo 設定要允許 GitHub Actions 建立 PR。以 `GITHUB_TOKEN` 開的 PR 不會觸發 CI，要手動關閉再重開。

**Eval gate**

| 類型 | 條件 |
| --- | --- |
| 硬性門檻 | 已實作：p99 ≤ 200 ms、端到端 NDCG@10 高於 ItemKNN。新使用者與新 repo 分群相對 champion 退步超過 2%，且逐使用者配對差值的 95% 區間整段低於 0 時擋下（任一方少於 30 人則略過；約 100 人的分群要退步很多才會顯著）。未實作：記憶體上限、訓練成本預算 |
| 主目標 | 端到端 NDCG@10 高於 champion（同一快照） |
| 報告用 | 覆蓋率、多樣性、各階段指標、訓練 GPU 小時 |

**實驗紀錄**

- 不架 MLflow 伺服器（2026-12-22 決定），以 S3 上的重訓報告為準
- 本機設定 `MLFLOW_TRACKING_URI` 時訓練仍會記錄到 MLflow（選配）
- 不同快照的指標不能直接比較

**模型註冊：`deploy/production.json`**

格式（晉升時由 `ghrec/train.py` 寫出；`version` 是 pickle 內容雜湊的前 12 個十六進位字元，與 `Pipeline.load` 算出的相同）。已提交的檔案仍是沒有 `version` 的舊格式，第一次晉升後更新。本機訓練未給 `--models-uri` 時 `model` 是本機路徑，不要提交：

```json
{
  "version": "<12 hex>",
  "snapshot": "2026-12-15",
  "model": "s3://ghrec-prod-data-643356384256/models/<version>/champion.pkl",
  "metrics": {"e2e_ndcg@10": 0.0, "item_knn_ndcg@10": 0.0, "candidate_recall": 0.0, "p99_ms": 0.0}
}
```

**CI/CD（GitHub Actions）**

- CI（`ci.yml`，每次 push、PR）：pytest、以假資料冒煙跑訓練 → 評估 → gate、`terraform fmt` 與 `validate`。ruff 與映像建置未納入
- Plan 與建映像（`cd.yml`）：PR 動到 `infra/` 時對 dev、prod、ci 做唯讀 plan；`main` 上程式變更時下載 `production.json` 指定的模型（核對雜湊）、建映像推到兩個 ECR，再由 `deploy-app.yml` 換上 API 映像、上傳前端、冒煙測試；失敗時換回舊映像
- 部署（`deploy.yml`）：改 `infra/{dev,prod}/image.auto.tfvars` 的 PR merge 後，先 dev 再 prod（prod 要核准）；只允許任務定義與排程的變更。dev 已實測，prod 核准流程尚未走過
- 登入用 GitHub OIDC 角色，不存金鑰
- 未實作：canary

## 線上服務

單一 FastAPI 服務在同一程序內跑完召回、精排、重排；離線能預算的全部預算好，線上只做查表、向量搜尋、特徵組裝與 LightGBM 預測。

**API**（欄位、狀態碼、流程等接口細節見 [api.md](api.md)）

| 端點 | 用途 | 備註 |
| --- | --- | --- |
| `POST /auth/session` | 取得目前身分 | 有有效 cookie 就回傳 `{kind: anon\|github, login?, stars?}`；沒有就簽發匿名 JWT（`Set-Cookie`）。依 IP 限流，不需任何憑證 |
| `GET /auth/github/login` | 開始 GitHub 登入 | 設定 `state` cookie 後 302 到 GitHub；依 IP 限流 |
| `GET /auth/github/callback` | OAuth 回呼 | 驗證 `state`、換 token、取得本人與 star 清單、簽發 `gh:` JWT，302 回前端 |
| `POST /auth/logout` | 登出 | 清除 cookie；前端接著呼叫 `/auth/session` 回到匿名 |
| `DELETE /me` | 刪除我的資料 | 僅 GitHub 身分；見使用者識別段落 |
| `POST /recommend` | 個人化推薦 | 需 JWT。輸入喜歡的 repo 清單（session 取自 token，本文不帶 `session_id`）；回傳 items、各項來源管道、`request_id`、`pipeline_version`（模型檔的內容雜湊） |
| `GET /similar/{owner}/{repo}` | 相似 repo | 物品對物品，可快取；公開 |
| `GET /trending?k=&language=` | 趨勢 repo | 首次請求時計算並快取 1 小時；模型沒有語言資料時 `language` 回 503；公開 |
| `POST /feedback` | 曝光、點擊 | 需 JWT。只寫日誌，不進訓練 |
| `GET /health` | 健康檢查 | 回傳狀態、repo 數、模型版本與產物時間 |

**`/recommend` 請求流程與初始延遲預算**（壓測後調整）

1. 取得使用者歷史：請求中的喜歡 repo 加上登入者的 star（約 5 ms；匿名 session 近期互動未實作）
2. 多路召回合併去重（約 20 ms；目前依序執行）
3. 特徵組裝（NumPy 向量化）+ LightGBM 批次預測約 500 個候選（約 30 ms）
4. 重排規則（約 5 ms）
5. 回傳結果；曝光由前端另呼叫 `/feedback`

目標：p99 低於 200 ms（目前只量過離線管線的 p99，未壓測服務）。

**使用者識別、驗證與限流**

- 設計 A：`/recommend` 接受使用者輸入的喜歡 repo 清單，不需要登入即可推薦。個人化的來源是這份清單，不是身分：清單有已知 repo 時走完整的多路召回與精排；清單為空或全部不認識時，沒有歷史可用，結果實質上退化成趨勢／熱門度（`/trending` 即此情況）
- 設計 B（匿名）：前端載入時呼叫 `POST /auth/session`；沒有有效 cookie 時，伺服器產生 session ID 並簽發 JWT（HS256；claims：`sub=anon:<uuid>`、`iat`、`exp`＝7 天），以 `HttpOnly; Secure; SameSite=Lax` cookie 回傳。`/recommend`、`/feedback` 驗證 cookie，session ID 一律取自 `sub`；缺少、過期或簽章錯誤回 401，前端重新取得後重試一次
- 匿名 JWT 只證明「這是同一個瀏覽器 session」，不代表任何人的身分；A/B 分組、Redis 近期互動與回饋事件都以 `sub` 為鍵
- 限流：`/auth/session` 依 IP 計數（否則每次換新 session 就能繞過 session 限流）；`/recommend` 依 `sub` 與 IP；計數存在 Redis，超過門檻回傳 429
- 簽章金鑰放密鑰服務；只用單一金鑰，輪替會使所有 session 失效，匿名 session 可以承受
- 不提供以任意 GitHub 帳號名稱查詢個人化推薦的功能
- 設計 C（GitHub 登入，與匿名並存，使用者自己選）：
  - 流程：OAuth authorization code。`/auth/github/login` 產生隨機 `state` 存短效 httpOnly cookie；callback 比對 `state` 不符就拒絕；以 client secret 換取 access token
  - 權限：不申請任何 scope，只讀公開資料。callback 以該 token 呼叫 `GET /user`（取 id 與 login）與 `GET /user/starred`（最近 100 筆），**用完立刻丟棄，不儲存 access token**
  - 簽發：`sub=gh:<id>`、`login`（公開資訊，供畫面顯示）、`exp`＝7 天，格式與匿名 token 相同，後端驗證邏輯只有一套；取代原本的匿名 cookie
  - 推薦：star 清單存 Redis（`stars:gh:<id>`，TTL 7 天與 session 同長，每次登入刷新）。`/recommend` 將它與請求中手動輸入的 likes 合併去重、取前 100 筆當作歷史，之後與匿名完全相同。只為本人推薦，不接受他人帳號名稱
  - 與匿名的銜接：喜歡清單存在瀏覽器 `localStorage`，登入後仍保留並與 star 合併；匿名時期的 Redis 近期互動不搬移，A/B 組別會隨 `sub` 改變（可接受）
  - 登出：清除 cookie，回到匿名
  - 刪除資料：`DELETE /me` 刪除 Redis 中的 star、撤銷先前簽發的 token 並登出。回饋日誌只含 `sub` 的加鹽雜湊、不含 login，目前不逐筆刪除
  - 限流：`/auth/github/*` 與 `/auth/session` 同樣依 IP 計數
  - 密鑰：OAuth client id 與 secret 放密鑰服務；dev 與 prod 各一個 OAuth App（callback URL 不同）

**前端（`web/`）**

- Vite + React + TypeScript，單頁；不用路由，也不用狀態管理或請求函式庫，資料請求用原生 `fetch`
- 畫面：輸入框加入喜歡的 repo（`owner/name`，可多個）→ 取得推薦；沒有輸入時顯示趨勢。每筆顯示 repo 名稱（連到 GitHub）、分數與來源管道
- 部署：`vite build` 的靜態檔放物件儲存（S3）+ CDN（CloudFront），CDN 將 `/api/*` 同源轉發給 API；本機開發用 Vite dev proxy。Terraform 在 `infra/modules/web`
- 登入：標題列一個「以 GitHub 登入」按鈕（整頁導向 `/api/auth/github/login`，不是 popup），登入後顯示頭像（`github.com/<login>.png`）、login 與「已納入你最近 N 筆 star」，旁邊有登出按鈕；匿名時兩種模式的推薦畫面完全相同
- 不做：自建登入表單與密碼、使用者設定頁、SSR、多語系

**元件模式**

- 只用函式元件與 hooks；資料流單向，props 往下、callback 往上，不用 context（元件樹只有三層）
- 容器與呈現分離：`App` 持有狀態並呼叫 hooks；`AccountMenu`、`LikesInput`、`RepoChip`、`ResultList`、`RepoCard`、`StatusMessage` 只收 props、不呼叫 API，可單獨測試
- 邏輯放自訂 hooks，元件只負責畫面：
  - `useSession()`：目前身分（`anon` 或 `github`）、登出
  - `useLikes()`：喜歡清單的增刪與持久化
  - `useRecommendations(likes)`：取得推薦與載入狀態
  - `useImpression(ref, onVisible)`：卡片進入視窗（`IntersectionObserver`）時呼叫一次 callback；由 `App` 傳入送 impression 的函式，卡片本身不碰 API
- 所有 HTTP 集中在 `api.ts` 一個 `request()` 包裝：帶 `credentials: 'same-origin'`、遇 401 重呼叫 `/auth/session` 並重試一次、把 429 轉成明確的錯誤型別；元件不直接碰 `fetch`
- 根元件包一個 error boundary，避免單一元件出錯整頁空白
- 列表 `key` 用 repo 名稱；表單用受控元件；互動元素一律用 `<button>`、`<a>`，輸入框有 `<label>`，載入與錯誤訊息放在 `aria-live="polite"` 區域

**狀態管理**

- 狀態分兩類，各自放在最近的使用處，不放全域 store：
  - UI 狀態（輸入框文字）：元件內 `useState`
  - 伺服器狀態（推薦結果）：`useRecommendations` 內以 `useReducer` 管理 `loading | success | error` 的聯集型別，避免出現「載入中又有錯誤」這類不可能的組合
- 喜歡清單是唯一需要保存的狀態：`useLikes` 以 `useState` 為準、同步寫入 `localStorage`，回訪的匿名使用者仍保有清單（JWT 過期也不影響）。輸入需通過 `owner/name` 格式檢查、去重、上限 100 筆（與 API 的 `max_length` 一致）
- 清單變動後等 400 ms 再請求（debounce）；新請求送出時以 `AbortController` 取消前一個，晚到的舊回應不會蓋掉新結果
- token 在 httpOnly cookie 裡，JavaScript 讀不到也不存；身分（`kind`、`login`、`stars`）是第三種狀態，由 `useSession` 以 `useState` 保存、只來自 `/auth/session` 的回應。`api.ts` 以一個記憶的 promise 確保第一次請求前只呼叫一次 `/auth/session`；登入是整頁導向，回來後重新載入即取得新身分，不需額外同步
- 回饋事件為即發即忘：`fetch(..., {keepalive: true})`，點擊後即使頁面跳走也能送出；失敗不重試、不影響畫面
- shortcut：手寫的請求狀態機只適合 2–3 個端點；需要請求快取、背景重新整理或端點增加時，再換 TanStack Query

**響應式設計**

- 手機優先的純 CSS（單一樣式檔 + CSS 變數），不引入 UI 框架
- 版面：內容區 `max-width: 960px` 置中；結果用 `grid-template-columns: repeat(auto-fill, minmax(280px, 1fr))`，手機單欄、平板與桌機自動變多欄，只在輸入區（`≥ 640px` 由直排改橫排）需要一個 media query
- 觸控：按鈕與連結點擊範圍至少 44×44 px；輸入框字級至少 16 px，避免 iOS 聚焦時自動放大
- 字級與間距用 `clamp()` 隨視窗縮放；長 repo 名稱設 `overflow-wrap: anywhere`，320 px 寬不得出現橫向捲軸
- 偏好設定：支援 `prefers-color-scheme: dark` 與 `prefers-reduced-motion`（關閉轉場動畫）
- 驗收：320、768、1280 px 三種寬度手動檢查；`useLikes` 的格式檢查與 `api.ts` 的 401 重試用 Vitest + Testing Library 測試

**快取**

| 對象 | TTL | 位置 |
| --- | --- | --- |
| 個人推薦結果 | 10 分鐘 | DynamoDB（未設 `DYNAMODB_TABLE` 與 `REDIS_URL` 時退回行程內記憶體） |
| 趨勢清單（每種語言一份） | 1 小時 | 同上 |
| 相似 repo | 1 天 | 同上 |

**產物載入**：服務啟動時讀 `MODEL_PATH` 的 pickle；`Dockerfile` 把 `artifacts/` 打包進 image，image 即版本。CI 依 `deploy/production.json` 把模型放進映像，回滾 = revert 該檔。

## 監控、壓測與線上實驗

重訓報告只負責實驗紀錄；線上健康、資料品質與模型衰退分別由 CloudWatch 與排程 job 負責，並各自有告警。已有的告警：每日任務失敗或無法啟動、API 5xx 與 p99、資料漂移、模型天數、月預算（監看整個帳號）。下表其餘未實作。

**監控**

| 對象 | 指標 | 工具 | 告警條件 |
| --- | --- | --- | --- |
| 服務 | p50/p99 延遲、錯誤率、請求量、實例數 | CloudWatch（含日誌指標） | p99 或錯誤率超過 SLO |
| 資料 | 每日事件量（與前 7 天平均的比值）、新 repo 比例、事件類型與語言分佈 | 監控 job → CloudWatch / S3 | 擷取失敗，或事件量超出前 7 天平均的 0.5–2 倍（由擷取的 QA 擋下，任務失敗即告警） |
| 漂移 | 最近 7 天對前 7 天的事件類型與語言 PSI，取較大者（不用 Evidently） | 監控 job → CloudWatch / S3 | 大於 0.1（prod 歷史最高約 0.043）；任一週不足 4 天則不計算 |
| 模型 | champion 在滾動時間窗的 NDCG@10 | 監控 job | 較上線時下降超過門檻 → 提前重訓 |
| 產物 | 距資料 bucket 中最新 `models/<版本>/champion.pkl` 上傳的天數（不是線上實際部署的版本） | 監控 job → CloudWatch / S3 | 超過 14 天；尚無模型時不計算 |
| 線上行為 | 各召回管道的曝光與點擊比例 | 回饋日誌 | 每週檢視 |

**壓測與優化**

- SLO：目標流量下 p99 < 200 ms、錯誤率 < 0.1%（目標流量在第一次基準測試後訂定）
- 流量組合：已知使用者、僅有即時歷史的新使用者、趨勢與相似 repo 三類請求，比例預設 50/30/20，可用環境變數調整；腳本無法登入 GitHub，已知使用者以 20–50 筆喜歡清單模擬
- 測試類型：基準、負載、壓力、突波、長時間（記憶體洩漏）
- 工具：k6（[`loadtest/`](../loadtest)，已在本機對合成模型驗證，尚未對部署的服務執行），在同一雲端區域執行；壓測前設定服務最大實例數
- 找瓶頸：各階段計時、OpenTelemetry 追蹤、py-spy
- 優化手段依序嘗試，一次一項並重新量測：召回並行、非同步 I/O、特徵組裝向量化、HNSW `efSearch`、結果快取、orjson、服務併發與資源設定
- 每次優化的 p50、p99、最大 RPS 記錄成表格，放進 README

**線上實驗**

- 分組：使用者 ID 雜湊決定組別，同一人永遠在同一組；組別寫入每筆曝光事件
- 分析：從回饋日誌計算各組點擊率與信賴區間，並附檢定力分析，說明目前流量能偵測的最小差異（分組未實作，日誌目前沒有組別與召回來源）
- Interleaving（選做）：兩個管線的結果交錯成一份列表，依點擊歸屬判斷勝負，低流量下比 A/B 測試靈敏
- 安全部署：canary（5% 流量）與 shadow 模式（新管線同步計算但只記錄、不回傳）

## 基礎設施、環境與 Repo 結構

所有雲端資源以 Terraform 建立，分 dev 與 prod 兩個環境（同一 AWS 帳號、不同名稱前綴）；state 存在 S3。

**環境與安全**

- dev：原始事件只保留 2 週、排程關閉，用於基礎設施變更上線前的驗證
- prod：完整資料與每日排程
- 密鑰放 Secrets Manager（目前只有資料任務的 GitHub token；JWT 簽章金鑰、OAuth secret、資料庫連線待服務部署時加入）
- 每個 job 與服務使用最小權限的 IAM 角色
- GitHub Actions 以 OIDC 角色登入，不存金鑰；部署角色沒有建立或修改 IAM 的權限

**成本控制**

| 容易持續收費 | 本專案的做法 |
| --- | --- |
| 託管 Redis 固定費用 | 不使用 Redis，改用按請求計費的 DynamoDB |
| 向量搜尋端點 | FAISS 打包進服務 image |
| 託管編排服務 | EventBridge Scheduler + ECS Fargate |
| Kubernetes | 不使用 |
| NAT Gateway | 任務放預設 VPC、用公開 IP（處理敏感資料前要改） |

**Repo 結構（monorepo）**

```text
.
├── infra/          # Terraform：ci/、dev/、prod/、modules/
├── ghrec/          # 扁平套件：ingest、enrich、features、data、retrieval、pipeline、rerank、eval、gate、train、s3sync、monitor
├── service/        # FastAPI：app.py、auth.py
├── web/            # React 前端（Vite）
├── mlflow/         # MLflow 伺服器映像（未使用）
├── loadtest/       # k6 壓測腳本
├── deploy/production.json
├── Dockerfile      # 服務與資料任務共用
├── tests/
├── docs/
└── .github/workflows/
```

監控程式在 `ghrec/monitor.py`，告警在 `infra/modules/data_platform`。

## 工程階段（八週）

八週分四個階段，每個階段結束時系統都能運作；未通過關卡就先補齊，不進入下一階段。

&#91;embedded content: 八週路線圖 · 4 個階段、4 個關卡\]

即使中途停下，完成的前幾個階段仍是可展示的完整成果。

勾選代表 repo 或開發日誌可查證（2026-12-22）。「已部署」指已在 AWS 執行；「僅程式」指有程式（多半有測試）但未部署。

**階段 1：資料平台（第 1–2 週）**

- [x] 建立 dev、prod 環境與 Terraform 骨架，設定預算告警（已部署；同一帳號，預算監看整個帳號）
- [x] GPU 配額（不需申請，SageMaker 已有，見差異表）
- [x] 擷取 job：下載、過濾、寫 parquet、品質檢查、manifest、回補參數（已部署）
- [x] EventBridge Scheduler + ECS 每日執行，失敗告警（已部署；prod 啟用，dev 關閉）
- [x] 回補最近 3 個月（prod 09-17 到 12-15，其中 29 天未過 QA，決定不補）
- [x] Repo 補齊 job：GraphQL、快取、速率限制處理（已部署）
- [x] 前處理、特徵表、快照，含時間點正確性測試（特徵表已部署；快照僅在本機訓練時產生）
- [x] 實驗紀錄：不架 MLflow 伺服器，改存重訓報告到 S3

**階段 2：模型與評估（第 3–4 週）**

- [ ] 統一介面與設定檔組裝
- [x] 分階段評估與分群指標
- [x] 趨勢、ItemKNN、ALS
- [ ] 雙塔與 LightGCN（鄰居抽樣），SageMaker training job 與 checkpoint（兩個模型已完成，在 CPU 訓練；鄰居抽樣與 SageMaker 未做）
- [x] 精排訓練資料生成與 LightGBM LambdaMART
- [ ] 重排規則（只有 `owner_dedup` 與排除歷史 repo）
- [ ] 比較報告：品質、延遲、訓練成本（開發日誌有品質與 p99，沒有訓練成本）

**階段 3：線上服務（第 5–6 週）**

- [x] FastAPI 三階段管線與產物載入（已部署）
- [x] `/auth/session` 與 JWT 驗證（cookie、401 重取、限流）；`/recommend`、`/feedback` 改從 token 取 session；測試：過期、竄改、缺少 token（已部署）
- [x] GitHub OAuth 登入：login、callback（`state` 驗證）、star 清單存 Redis 並併入推薦歷史、logout、`DELETE /me`；測試：`state` 不符被拒絕、callback 不留存 access token、登入後推薦使用 star（已部署，但要先建 OAuth App 才能用；只對模擬的 GitHub 測過）
- [x] `web/` React 前端、靜態部署與 `/api/*` 同源轉發（已部署）
- [x] IP 與 session 限流、結果快取（已部署，DynamoDB）
- [x] `/feedback` 寫日誌，不進訓練（已部署；取代原本的 Pub/Sub → BigQuery）
- [ ] CD：依 production.json 建置部署、canary（建置與部署已完成，沒有 canary）
- [ ] 壓測基準、找瓶頸、逐項優化、紀錄表（k6 腳本已完成，尚未對部署的服務執行）

**階段 4：MLOps 與營運（第 7–8 週）**

- [x] 雲端每週重訓：champion 重新評估、gate、自動開 PR（`retrain.yml`）
- [ ] 監控 job、dashboard、告警規則（監控 job 與告警已完成；沒有 dashboard，champion 滾動 NDCG 只在每週重訓時重算）
- [ ] A/B 分組與分析、檢定力分析；interleaving（選做）
- [ ] Runbook：品質下降排查、回滾
- [ ] README、設計文件與 ADR 整理

## 風險與後續專案

最大的風險是規模（資料與 LightGCN 記憶體）與雲端費用，兩者都在第一階段先量測。

| 風險 | 徵兆 | 對策 |
| --- | --- | --- |
| 資料量超出單機 | 前處理或 k-core 跑不完、記憶體不足 | 縮短時間窗、提高 k-core 門檻、DuckDB 分批處理 |
| LightGCN 記憶體不足 | GPU OOM | 鄰居抽樣、限制在活躍子圖，或以雙塔為主力 |
| GitHub API 速率限制 | 補齊 job 長時間未完成 | 只補活躍 repo、快取、斷點續跑 |
| 時間點洩漏 | 離線指標異常好、上線後落差大 | 特徵計算單元測試：特徵時間戳必須早於區段起點 |
| GPU 配額有限（SageMaker `ml.g5.xlarge` 隨需、Spot 各 1） | 訓練工作排不上 | 一次只跑一個 GPU 工作；期間先用 CPU 模型 |
| Spot GPU 被回收 | 訓練中斷 | 每個 epoch 存 checkpoint，重啟時接續 |
| 費用失控 | 預算告警 | 只在必要時常駐；壓測前設最大實例數 |
| 線上流量太少 | A/B 結果無顯著性 | 檢定力分析說明限制；改用 interleaving |

**後續獨立專案**

- LLM agent 使用者模擬器：以 GH Archive 的未來資料驗證擬真度，跨多個 LLM 檢驗結論是否一致
- 對話式推薦 agent：以本專案的召回與精排作為工具，加上 grounding 檢查

## 微軟 Azure 對應服務

本表以原始的 GCP 設計為基準，未隨 AWS 實作更新。改用微軟生態時，架構與流程不變，只替換託管服務；最大的簡化是 Azure Machine Learning 內建 MLflow tracking，不必自架 MLflow 伺服器。

| 用途 | GCP（原始設計） | Azure 對應 | 備註 |
| --- | --- | --- | --- |
| API 服務 | Cloud Run | Azure Container Apps | 同樣支援 revision 流量分配，可做 canary |
| 批次 job | Cloud Run Jobs | Azure Container Apps Jobs | 支援排程觸發 |
| 排程 | Cloud Scheduler | Container Apps Jobs 排程觸發、Logic Apps |  |
| 編排 | Cloud Workflows | Logic Apps、Durable Functions | 資料管線也可用 Data Factory |
| 物件儲存 / 資料湖 | Cloud Storage | Blob Storage、ADLS Gen2 |  |
| 資料倉儲 | BigQuery | Microsoft Fabric（Warehouse / Lakehouse） | 事件分析也可用 Azure Data Explorer |
| 事件佇列 | Pub/Sub | Event Hubs | 一般訊息佇列可用 Service Bus |
| GPU 訓練 | Vertex AI Custom Job | Azure Machine Learning command job + GPU 運算叢集 | 可用低優先度（spot）VM |
| 實驗追蹤 | 自架 MLflow（Cloud Run + Postgres） | Azure Machine Learning 內建 MLflow tracking | 不需另外架設 |
| 模型註冊 | GCS + production.json | Azure ML model registry，或沿用 production.json |  |
| 容器映像 | Artifact Registry | Azure Container Registry |  |
| Redis | 自架 VM 或按用量託管 | Azure Managed Redis | Azure Cache for Redis 已宣布退役 |
| 關聯式資料庫 | Neon Postgres | Azure Database for PostgreSQL 彈性伺服器 |  |
| 密鑰 | Secret Manager | Key Vault |  |
| 身分與權限 | IAM、service account | Microsoft Entra ID、managed identity |  |
| CI/CD 登入 | Workload Identity Federation | Entra workload identity federation（GitHub OIDC） |  |
| 監控與日誌 | Cloud Monitoring、Cloud Logging | Azure Monitor、Application Insights、Log Analytics |  |
| Dashboard | Looker Studio | Power BI |  |
| 基礎設施即程式碼 | Terraform | Terraform（azurerm）或 Bicep |  |
| CI/CD | GitHub Actions | GitHub Actions 或 Azure DevOps Pipelines |  |
| 費用控管 | 預算告警 | Azure Cost Management 預算 |  |

Azure Cache for Redis 的退役時程見 [Microsoft 公告](https://techcommunity.microsoft.com/blog/azure-managed-redis/-/4458721)。
