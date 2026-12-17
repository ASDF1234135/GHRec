# GitHub Repo 推薦系統：工程階段與服務架構

> **這是一份活文件。** 可隨實作調整；改變決策時，先更新下面的「目前與本文的差異」，穩定後再併入內文。
> 原文中的兩張圖（服務架構、八週路線圖）匯出時沒有帶出。

## 目前與本文的差異（2026-12-17）

| 主題 | 本文 | 實際 |
| --- | --- | --- |
| 雲端 | GCP（附 Azure 對照） | AWS 雪梨 `ap-southeast-2`（帳號指定的唯一區域），Terraform 在 `infra/`；dev 與 prod 資料平台已部署（每日排程關閉），API、重訓、監控尚未部署 |
| 儲存與排程 | GCS、Cloud Run Jobs、Cloud Scheduler | S3、ECS Fargate、EventBridge Scheduler |
| MLflow | Cloud Run + GCS | App Runner + S3（選配，預設關閉；App Runner 已不收新客戶） |
| 密鑰與告警 | Secret Manager、Cloud Monitoring | Secrets Manager、SNS 與預算通知 |
| Repo 結構 | `pipelines/`、`training/`、`configs/` | 扁平的 `ghrec/` 套件 |
| 互動訊號 | star、fork、issue、PR | 另含留言與 review |
| 召回 | LightGCN、雙塔、ItemKNN、趨勢 | ItemKNN、趨勢、同擁有者 |
| Eval gate | 延遲、記憶體、分群、成本、NDCG | p99 與 NDCG |

Nov 4, 2026 · @William

## 專案概述

八週內建立一個以 GH Archive 為資料源、每日更新的 GitHub repo 推薦服務，涵蓋多路召回、精排、重排三階段模型，並以自動重訓、統一評估與部署流程維持在 production 狀態。

**問題定義**：為 GitHub 使用者推薦他可能會 star 的 repo。互動訊號來自 GH Archive 的公開事件（star、fork、對他人 repo 的 issue 與 PR），repo 內容特徵由 GitHub API 補齊。

**成功標準**

- 資料管線每日自動執行，失敗會告警；可回補任意日期範圍
- 三階段推薦管線在滾動時間窗上，端到端 NDCG@10 明顯優於熱門度與 ItemKNN
- 每週自動重訓，challenger 只有在同一快照上勝過 champion 且通過成本門檻才會上線
- API 在目標流量下達成延遲 SLO，並有壓測前後的優化數據
- 使用者輸入喜歡的 repo 即可取得推薦，曝光與點擊以匿名 session 記錄並可分析

**範圍**

| 類別 | 項目 |
| --- | --- |
| 必做 | 每日擷取與補齊、快照與特徵、多路召回、LightGBM 精排、規則式重排、分階段評估、MLflow 共用伺服器、champion/challenger 重訓、FastAPI 服務、Redis 快取與 session 狀態、事件回饋、監控與告警、壓測與優化、Terraform |
| 選做 | 深度精排模型（DCN-V2、DIN）、interleaving 線上實驗、Dagster 資產式編排、GitHub 登入個人化推薦 |
| 不做（列為獨立專案） | LLM agent 使用者模擬器、對話式推薦 agent、Kubernetes |

## 關鍵設計決策

所有元件以無伺服器服務為主，不跑時不收費；需要持續運作的只有 API、Redis 與 MLflow 伺服器。

| 決策 | 選擇 | 理由 | 替代方案 |
| --- | --- | --- | --- |
| 資料處理 | DuckDB / Polars 處理 GH Archive 小時檔 | 免費、可在本機與 CI 測試、沒有掃描費用的風險 | BigQuery 公開資料集（用於探索與大型回補） |
| 資料倉儲 | BigQuery 只存事件回饋與監控指標 | Pub/Sub 寫入方便，dashboard 直接查詢 | 全部放 GCS parquet |
| 初始資料範圍 | 最近 3 個月，滾動更新 | 過濾後單機可處理，之後再擴大 | 6 個月以上 |
| 編排 | Cloud Workflows + Cloud Run Jobs + Cloud Scheduler | 純 GCP、無伺服器、設定最少 | Dagster（資產式，學習價值高但架設成本高） |
| GPU 訓練 | Vertex AI Custom Job，Spot GPU，定期 checkpoint | 只在訓練時計費，可由編排工具自動觸發 | 手動開關 GCE VM |
| 實驗追蹤 | MLflow 共用伺服器：Cloud Run + 免費 Postgres + GCS | 雲端訓練、CI、本機都能寫入同一處 | Vertex AI Experiments、W&B |
| 模型註冊 | GCS 版本化產物 + git 內的 `deploy/production.json` | 每次上線都有 git 紀錄，回滾 = revert PR | MLflow Model Registry |
| 服務架構 | 模組化單體 FastAPI，三階段在同一程序內 | 先求簡單，壓測證明瓶頸後再拆 | 微服務 |
| 向量檢索 | FAISS HNSW，索引打包進 image | 百萬級 repo 需要近似搜尋，免外部服務 | Qdrant、Vertex AI Vector Search |
| 即時狀態 | Redis：匿名 session 近期互動、結果快取、限流計數 | 不需登入，當次瀏覽就能影響下一次推薦 | 每次直接呼叫 GitHub API |
| 基礎設施 | Terraform，dev 與 prod 兩個環境 | 可重建、可審查、避免手動設定漂移 | 手動 gcloud 指令 |

## 服務架構

系統分四層：資料層每日產出快照，MLOps 層每週重訓並經 eval gate 晉升，線上服務在 Cloud Run 執行三階段推薦，回饋與監控層收集事件與指標。

&#91;embedded content: 服務架構 · 資料、訓練與 MLOps、線上服務、回饋與監控四層\]

BigQuery 中的曝光與點擊事件，同時供 A/B 分析與下一輪訓練使用，形成回饋迴圈。

## 資料層

資料層每日產出一份不可變的原始事件分區，並在每次訓練時建立帶版本號的快照；所有特徵都必須符合時間點正確性。

**互動訊號**

| 事件 | 意義 | 權重 |
| --- | --- | --- |
| WatchEvent | star | 1 |
| ForkEvent | fork | 2 |
| IssuesEvent、PullRequestEvent（他人的 repo） | 深度參與 | 3 |
| PushEvent | 多半是自己的 repo | 不當互動，只用於使用者特徵 |

**每日擷取 job（日期 D）**

1. 下載 D 的 24 個小時檔，只保留上表事件與必要欄位
2. 寫入 `gs://<bucket>/raw_events/date=D/events.parquet`，同日重跑直接覆寫（冪等）
3. 品質檢查：24 個檔齊全、事件數在過去 7 天平均的合理範圍、欄位缺失率；不通過則 job 失敗並告警
4. 寫入 manifest：處理時間、筆數、檢查結果
5. 同一 job 接受日期範圍參數，用於回補

**Repo 中繼資料補齊**

- 以 GitHub GraphQL API 抓語言、topics、描述、建立時間、README 開頭
- 只抓時間窗內被 star 超過門檻的活躍 repo，快取 7 天後才重抓
- 遇到 API 速率限制時暫停，下次執行接續

**前處理**

- 去重：同一 (使用者, repo, 事件) 只保留第一次
- 移除機器人帳號（名稱以 `[bot]` 結尾、單日互動數異常）與自己對自己 repo 的互動
- 訓練時間窗內做 k-core 過濾（使用者 ≥ 5、repo ≥ 10 個互動）

**特徵表**

| 特徵表 | 內容 | 更新頻率 |
| --- | --- | --- |
| Repo 特徵 | 語言、topics、年齡、過去 1/7/30 天新增 star、README 句向量 | 每日 |
| 使用者特徵 | 活躍度、語言分佈、常互動 topics | 每日 |
| 交叉特徵 | 語言吻合、同擁有者互動數、topic 重疊、共同 star 數 | 精排時即時計算 |

**快照（基準日 T）**

| 區段 | 時間範圍 | 用途 |
| --- | --- | --- |
| 召回訓練 | T−90d 至 T−21d | 訓練召回模型 |
| 精排訓練 | T−21d 至 T−14d | 召回產生候選，以此區段的互動為標籤訓練精排 |
| 驗證 | T−14d 至 T−7d | 調參、early stopping |
| 測試 | T−7d 至 T | 最終評估與 eval gate |

快照版本 = 基準日 + 資料 hash，存在 `snapshots/<version>/`。所有特徵只能使用區段起點之前的資料，例如累積 star 數不可包含測試期間的 star。

## 模型層

三個階段各有統一介面，一條推薦管線就是一份設定檔；換模型只改設定、不改程式。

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
| 趨勢 | 新使用者、時效性（7 天 star 增速） | CPU |
| ItemKNN（共同 star） | 強 baseline | CPU |
| ALS | 經典協同過濾 | CPU |
| LightGCN | 圖協同過濾，百萬規模採鄰居抽樣 | GPU |
| 雙塔 | 冷啟動主力：語言、topics、README 向量；in-batch negatives + logQ 修正 | GPU |

**精排**

- 主力：LightGBM LambdaMART；選做：DCN-V2、DIN（GPU）
- 特徵：各召回管道的分數與名次、repo 特徵、使用者特徵、交叉特徵
- 標籤：精排訓練區段內，候選是否被 star 或 fork（加權）
- 召回與精排使用不同時間區段，避免召回分數在訓練資料上過度自信

**重排規則**

| 規則 | 作用 |
| --- | --- |
| `filter_seen` | 移除已 star 與自己的 repo |
| `owner_dedup` | 同一擁有者最多 2 個 |
| `mmr_diversity` | 以語言與 topic 向量兼顧分數與多樣性 |
| `exploration` | 保留 1–2 個位置給新 repo 或長尾 repo |

**分階段評估**

| 階段 | 指標 | 回答的問題 |
| --- | --- | --- |
| 召回 | 各管道與合併後的 Recall@500 | 好 repo 有沒有進候選，哪個管道貢獻最多 |
| 精排 | 候選上的 NDCG@10 | 好 repo 有沒有排到前面 |
| 端到端 | NDCG@10、Recall@20（主目標：NDCG@10） | 使用者最終看到的結果 |
| 重排 | 列表內多樣性、覆蓋率、新穎性 | 列表的整體體驗 |
| 分群 | 新使用者、新 repo、冷門語言的 NDCG@10 | 是否犧牲了特定族群 |

## 訓練與 MLOps

每週自動重訓：在同一份新快照上重新評估 champion 並訓練 challenger，只有通過硬性門檻且主目標勝出的版本會晉升上線。

**排程工作**

| 工作 | 頻率 | 執行環境 | 產出 |
| --- | --- | --- | --- |
| 擷取與品質檢查 | 每日 | Cloud Run Job | 原始事件分區、manifest |
| Repo 補齊 | 每日 | Cloud Run Job | repo 中繼資料快取 |
| 特徵更新 | 每日 | Cloud Run Job | 特徵表、趨勢清單 |
| 重訓與晉升 | 每週 | Workflows → Cloud Run Job（CPU）+ Vertex AI（GPU） | 新快照、challenger、gate 報告 |
| 監控指標 | 每日 | Cloud Run Job | BigQuery 監控表、漂移報告 |

**每週重訓流程**

1. 以今天為基準日建立新快照
2. 在新快照上重新評估目前的 champion，同時量測它的衰退程度
3. 訓練 challenger：CPU 模型在 Cloud Run Job，GPU 模型送 Vertex AI Custom Job（Spot GPU，每個 epoch 存 checkpoint 到 GCS）
4. Eval gate 在同一快照上比較 challenger 與 champion
5. 通過 → 上傳產物、自動開 PR 更新 `production.json`；不通過 → 保留 champion，紀錄原因

**Eval gate**

| 類型 | 條件 |
| --- | --- |
| 硬性門檻 | p99 延遲不超過服務預算；記憶體不超過容器上限；新使用者與新 repo 分群退步不超過 2%；單次訓練成本不超過預算 |
| 主目標 | 端到端 NDCG@10 高於 champion |
| 報告用 | 覆蓋率、多樣性、各階段指標、訓練 GPU 小時 |

**MLflow 共用伺服器**

- Cloud Run 上的 MLflow tracking server，backend 為免費 Postgres（Neon 或 Supabase），產物存 GCS
- 以 Cloud Run IAM 限制存取；Vertex AI 訓練工作、CI、本機都寫入同一處
- 排行榜只比較同一快照上的結果

**模型註冊：`deploy/production.json`**

```json
{
  "pipeline_version": "2026-11-08-a",
  "snapshot": "2026-11-08",
  "retrievers": {"lightgcn": "gs://.../lightgcn/v12/", "two_tower": "gs://.../two_tower/v7/"},
  "ranker": "gs://.../lgbm/v9/",
  "reranker_config": "configs/rerank/default.yaml",
  "mlflow_run_id": "...",
  "metrics": {"e2e_ndcg@10": null, "recall@500": null, "p99_ms": null}
}
```

**CI/CD（GitHub Actions）**

- CI（每次 push、PR）：ruff、pytest、以小型假資料冒煙跑完整管線（擷取 → 快照 → 訓練 → 評估 → gate）、建置 image
- CD（`production.json` 或服務程式碼變更）：Workload Identity Federation 登入、下載產物、建置並推送 image、以 Cloud Run 流量分配先導 5% 做 canary、冒煙測試通過後切 100%

## 線上服務

單一 FastAPI 服務在同一程序內跑完召回、精排、重排；離線能預算的全部預算好，線上只做查表、向量搜尋、特徵組裝與 LightGBM 預測。

**API**

| 端點 | 用途 | 備註 |
| --- | --- | --- |
| `POST /recommend` | 個人化推薦 | 輸入喜歡的 repo 清單與匿名 session ID；回傳 items、各項來源管道、`pipeline_version`、`request_id` |
| `GET /similar/{owner}/{repo}` | 相似 repo | 物品對物品，可快取 |
| `GET /trending?language=` | 趨勢 repo | 每小時預先計算 |
| `POST /feedback` | 曝光、點擊 | 寫入 Pub/Sub，非同步 |
| `GET /health` | 健康檢查 | 回傳版本與產物時間 |

**`/recommend` 請求流程與初始延遲預算**（壓測後調整）

1. 取得使用者狀態：請求中的喜歡 repo 與 Redis 中該 session 的近期互動（約 5 ms）
2. 多路召回平行執行，合併去重（約 20 ms）
3. 特徵組裝（NumPy 向量化）+ LightGBM 批次預測約 500 個候選（約 30 ms）
4. 重排規則（約 5 ms）
5. 回傳結果，曝光事件非同步送 Pub/Sub

目標：p99 低於 200 ms。

**使用者識別與限流**

- 設計 A：`/recommend` 接受使用者輸入的喜歡 repo 清單，不需要任何身分即可推薦
- 設計 B：瀏覽器產生匿名 session ID（cookie），用於 A/B 分組、回饋事件與 Redis 中的近期互動
- 限流：依 session 與 IP 計數存在 Redis，超過門檻回傳 429
- 不提供以任意 GitHub 帳號名稱查詢個人化推薦的功能
- 選做（設計 C）：GitHub OAuth 登入，依本人 star 歷史推薦；只為本人推薦，並提供刪除資料的端點

**快取**

| 對象 | TTL | 位置 |
| --- | --- | --- |
| 個人推薦結果 | 10 分鐘 | Redis |
| 趨勢清單 | 1 小時 | 記憶體 |
| 相似 repo | 1 天 | Redis |

**產物載入**：CD 依 `production.json` 下載 FAISS 索引、嵌入、LightGBM 模型與 id map 並打包進 image；image 即版本，回滾 = 切回舊 revision。Redis 先用小型 VM 自架或按用量計費的託管服務，避免 Memorystore 的固定費用。

## 監控、壓測與線上實驗

MLflow 只負責實驗紀錄；線上健康、資料品質與模型衰退分別由 Cloud Monitoring、BigQuery + Looker Studio 與排程 job 負責，並各自有告警。

**監控**

| 對象 | 指標 | 工具 | 告警條件 |
| --- | --- | --- | --- |
| 服務 | p50/p99 延遲、錯誤率、請求量、實例數 | Cloud Monitoring（含日誌指標） | p99 或錯誤率超過 SLO |
| 資料 | 每日事件量、新 repo 比例、語言分佈 | 監控 job → BigQuery → Looker Studio | 偏離 7 天平均過多、擷取失敗 |
| 漂移 | 特徵分佈變化 | Evidently 報告存 GCS | 每週檢視 |
| 模型 | champion 在滾動時間窗的 NDCG@10 | 監控 job → BigQuery | 較上線時下降超過門檻 → 提前重訓 |
| 產物 | 模型距上次訓練天數 | 監控 job | 超過 14 天 |
| 線上行為 | 各召回管道的曝光與點擊比例 | BigQuery 事件表 | 每週檢視 |

**壓測與優化**

- SLO：目標流量下 p99 < 200 ms、錯誤率 < 0.1%（目標流量在第一次基準測試後訂定）
- 流量組合：已知使用者、僅有即時歷史的新使用者、趨勢與相似 repo 三類請求，各自的比例寫在腳本設定
- 測試類型：基準、負載、壓力、突波、長時間（記憶體洩漏）
- 工具：k6 或 Locust，在同一雲端區域執行；壓測前設定 Cloud Run 最大實例數
- 找瓶頸：各階段計時、OpenTelemetry 追蹤、py-spy
- 優化手段依序嘗試，一次一項並重新量測：召回並行、非同步 I/O、特徵組裝向量化、HNSW `efSearch`、結果快取、orjson、Cloud Run 併發與資源設定
- 每次優化的 p50、p99、最大 RPS 記錄成表格，放進 README

**線上實驗**

- 分組：使用者 ID 雜湊決定組別，同一人永遠在同一組；組別寫入每筆曝光事件
- 分析：BigQuery 計算各組點擊率與信賴區間，並附檢定力分析，說明目前流量能偵測的最小差異
- Interleaving（選做）：兩個管線的結果交錯成一份列表，依點擊歸屬判斷勝負，低流量下比 A/B 測試靈敏
- 安全部署：canary（5% 流量）與 shadow 模式（新管線同步計算但只記錄、不回傳）

## 基礎設施、環境與 Repo 結構

所有雲端資源以 Terraform 建立，分 dev 與 prod 兩個專案；第一天就設定預算告警並申請 GPU 配額。

**環境與安全**

- dev：資料只保留 2 週、最小規格，給 CI 與手動測試
- prod：完整資料與排程、對外 API
- 密鑰（GitHub token、OAuth secret、資料庫連線）放 Secret Manager，服務以專屬 service account 讀取
- 每個 job 與服務各自一個最小權限的 service account
- GitHub Actions 以 Workload Identity Federation 登入，不存金鑰

**成本控制**

| 容易持續收費 | 本專案的做法 |
| --- | --- |
| Memorystore | 小型 VM 自架 Redis，或按用量計費的託管 Redis |
| Vertex AI Vector Search 端點 | FAISS 打包進服務 image |
| Cloud Composer | Cloud Workflows + Cloud Run Jobs |
| Cloud SQL（給 MLflow） | 免費 Postgres |
| GKE | Cloud Run |
| BigQuery 掃描 | 分區表、指定日期範圍、查詢前 dry run |

**Repo 結構（monorepo）**

```text
ghrec/
├── infra/                    # Terraform：dev/、prod/、modules/
├── pipelines/
│   ├── ingest/               # 擷取、品質檢查、回補
│   ├── enrich/               # GitHub API 補齊
│   ├── features/             # 特徵表、快照
│   └── workflows/            # Cloud Workflows 定義
├── ghrec/                    # 共用 Python 套件
│   ├── data/                 # 快照、資料集讀取
│   ├── retrieval/            # trending, item_knn, als, lightgcn, two_tower
│   ├── ranking/              # lightgbm, dcn（選做）
│   ├── rerank/               # 規則
│   ├── eval/                 # 分階段指標、分群、顯著性
│   ├── pipeline.py           # 依設定組裝三階段
│   └── gate.py
├── training/                 # 訓練入口、Vertex AI job 規格、Dockerfile
├── service/                  # FastAPI、Dockerfile（不含 PyTorch）
├── configs/                  # pipelines/、models/、rerank/
├── loadtest/                 # k6 或 Locust 腳本
├── monitoring/               # 監控 job、dashboard 定義
├── deploy/production.json
├── tests/
└── .github/workflows/
```

## 工程階段（八週）

八週分四個階段，每個階段結束時系統都能運作；未通過關卡就先補齊，不進入下一階段。

&#91;embedded content: 八週路線圖 · 4 個階段、4 個關卡\]

即使中途停下，完成的前幾個階段仍是可展示的完整成果。

**階段 1：資料平台（第 1–2 週）**

- [ ] 建立 dev、prod GCP 專案與 Terraform 骨架，設定預算告警
- [ ] 申請 Vertex AI GPU 配額
- [ ] 擷取 job：下載、過濾、寫 parquet、品質檢查、manifest、回補參數
- [ ] Cloud Scheduler + Cloud Run Job 每日執行，失敗告警
- [ ] 回補最近 3 個月
- [ ] Repo 補齊 job：GraphQL、快取、速率限制處理
- [ ] 前處理、特徵表、快照，含時間點正確性測試
- [ ] MLflow 共用伺服器

**階段 2：模型與評估（第 3–4 週）**

- [ ] 統一介面與設定檔組裝
- [ ] 分階段評估與分群指標
- [ ] 趨勢、ItemKNN、ALS
- [ ] 雙塔與 LightGCN（鄰居抽樣），Vertex AI Custom Job 與 checkpoint
- [ ] 精排訓練資料生成與 LightGBM LambdaMART
- [ ] 重排規則
- [ ] 比較報告：品質、延遲、訓練成本

**階段 3：線上服務（第 5–6 週）**

- [ ] FastAPI 三階段管線與產物載入
- [ ] 匿名 session、IP 與 session 限流、Redis 快取
- [ ] `/feedback` → Pub/Sub → BigQuery
- [ ] CD：依 production.json 建置部署、canary
- [ ] 壓測基準、找瓶頸、逐項優化、紀錄表

**階段 4：MLOps 與營運（第 7–8 週）**

- [ ] Cloud Workflows 每週重訓：champion 重新評估、gate、自動開 PR
- [ ] 監控 job、Looker Studio dashboard、告警規則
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
| GPU 配額不足 | Vertex AI job 無法排程 | 第一天申請配額；期間先用 CPU 模型 |
| Spot GPU 被回收 | 訓練中斷 | 每個 epoch 存 checkpoint，重啟時接續 |
| 費用失控 | 預算告警 | 只在必要時常駐；壓測前設最大實例數；BigQuery dry run |
| 線上流量太少 | A/B 結果無顯著性 | 檢定力分析說明限制；改用 interleaving |

**後續獨立專案**

- LLM agent 使用者模擬器：以 GH Archive 的未來資料驗證擬真度，跨多個 LLM 檢驗結論是否一致
- 對話式推薦 agent：以本專案的召回與精排作為工具，加上 grounding 檢查

## 微軟 Azure 對應服務

改用微軟生態時，架構與流程不變，只替換託管服務；最大的簡化是 Azure Machine Learning 內建 MLflow tracking，不必自架 MLflow 伺服器。

| 用途 | GCP（本文件） | Azure 對應 | 備註 |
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
