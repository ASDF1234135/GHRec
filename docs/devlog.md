# 開發日誌

最新的紀錄放最上面。

## 2026-12-22（二）：過濾假 repo、修正精排過擬合

### 決定

- **過濾假 repo 與洗星帳號**（`drop_spam`）：GitHub 已查無此 repo，或只有 star 且帶誘餌 topic（`*-download`、`*-2026` 等）；至少 2 個且至少一半互動 repo 是假的帳號一併移除。模型 repo 從 17,449 降到 13,080。抽查 100 個「查無」的 repo，GitHub 全部確認不存在。
- **精排改用小樹加正則化**（7 葉、每葉至少 500 筆、學習率 0.05、L2 10）：在驗證週比較 10 種設定選出，測試週只用來做最後的 gate。
- **同一 owner 最多 2 個的規則不變**：這是多樣性規則，代價約 0.013 NDCG。

### 精排為何輸給 ALS

1. 過擬合：訓練群組只有約 1,400 個，舊設定在訓練週 0.197、驗證週只有 0.122，新設定驗證週 0.131。
2. 比較不公平：精排要遵守 owner 上限，單獨的 ALS 不用。驗證週 ALS 套上同樣規則後從 0.125 降到 0.113。

### 結果

- 新模型（T=12-21，同一測試週）：NDCG@10 0.1171，舊 champion 在相同資料上 0.1104，ItemKNN 0.0982。
- 和不受 owner 上限的 ALS（0.1222）相比差 -0.005，95% 區間 -0.013 到 0.002，已不顯著；修正前是顯著輸。

### 已知限制

- 剛上架、還沒被下架、也沒有誘餌 topic 的假 repo 仍會漏掉；沒有中繼資料的 repo 不判斷。
- 被作者刪除或轉私人的正常 repo 也會移除（連結已失效）。

## 2026-12-22：API、前端、每週重訓、監控上線

### 決定

- **API 用 Lambda + DynamoDB，不用 Fargate + Redis**：閒置幾乎不收費；代價是冷啟動。**不架 MLflow 伺服器**，重訓報告存 S3。
- **每週重訓在 GitHub Actions 跑**，不另建 ECS 任務。
- **分群 gate 改為「退步超過 2% 且統計顯著」才擋**：新使用者分群只有 105 人，2% 小於雜訊（差 -0.003，95% 區間 -0.066 到 +0.056）。代價是小分群要退步很多才會被擋。

### 結果

- 網站：prod `https://d1cvd4d99v4xys.cloudfront.net`，dev `https://dlaci3rh2nima.cloudfront.net`。
- 模型 `61fc9039cfad`（T=12-21，k-core 2/3，ALS 200）：NDCG@10 0.1094，舊 champion 0.0874，ItemKNN 0.0968（差 0.0126，95% 區間 0.003 到 0.022）。不改規則也會過 gate。三種設定在同一個測試週挑最好的，數字略為樂觀。
- dev 每日任務（含監控）實跑成功。prod 每秒 1 次、1 分鐘的壓測（從本機量，含網路）：p50 95 ms、p99 211 ms、零錯誤，**未達 p99 < 200 ms**；只有 63 個請求。

### 已知問題

- **單用 ALS（0.1191）顯著勝過完整管線（0.1094）**，差 0.0098，95% 區間 0.002 到 0.018：精排目前是扣分的。
- 推薦結果會出現疑似散布盜版軟體的 repo（例如名稱帶商業軟體名的 `*-desktop`），資料清理沒有過濾這類帳號。
- `/trending?language=` 仍回 503：只採用切點前 21 天的中繼資料，而抓取是 12 月中才開始。
- 冷啟動約 5 秒，換映像後第一次 20 到 35 秒。帳號的 Lambda 並行上限是 10，dev 與 prod 共用。

### 踩到的坑

- Lambda 不接受帶 provenance 的映像，`docker build` 要加 `--provenance=false`。
- SNS 政策有多個 statement 時，每個都要有唯一的 `Sid`。
- 從 Windows 套用時 heredoc 會帶 CRLF，CI 的 plan 會一直有差異；CloudFront 函式已在模組內統一成 LF。

### 待辦

1. ~~建 GitHub OAuth App，把 id 與 secret 加進 `ghrec-prod/app`，實測登入。~~（完成）
2. 手動跑一次 `retrain`，並開啟「Allow GitHub Actions to create and approve pull requests」。
3. ~~查精排為何輸給 ALS；過濾可疑 repo。~~（見上一節）
4. 申請提高 Lambda 並行上限。
5. 未做：雙塔、LightGCN、`mmr_diversity`／`exploration` 重排、canary、dashboard。

## 2026-12-21：GPU 配額確認、預算分環境

- 12-21 03:00 UTC 的 prod 排程成功（擷取 12-20 共 58,411 筆，特徵表 `asof=2026-12-21`），沒有告警。
- **GPU 已有配額，不用申請：** SageMaker `ml.g5.xlarge` 訓練隨需 1、Spot 1。EC2 的 G/VT 與 P 配額是 0，GPU 訓練要走 SageMaker training job。
- **預算分 dev／prod（dev、prod 已 apply）：** 資源加 `env` 標籤，排程任務帶上任務定義的標籤，預算篩選由 `budget_tag_filter` 開關，預設關閉。本帳號是組織成員帳號，成本分配標籤要管理帳號啟用；啟用前開篩選，預算會讀到 0 而永遠不告警。
- apply 會動到 IAM 與多種資源，超出 CI 自動部署範圍，dev、prod 要本機手動 apply。dev 已套用（16 項 in-place 變更，之後 plan 無差異）；prod 同樣套用後，用一次性排程（跑完自動刪除）實測：排程角色成功啟動帶 `env=prod` 標籤的任務，exit code 0。

## 2026-12-20 總結：QA 缺口、資料來源、CD 與決定

### 決定

- **29 天 QA 缺口（09-18 到 10-26 之間）不補。** 原因是 GH Archive 每日筆數從約 25 萬降到約 5 萬（原始檔本身縮小，10-26 中午有斷崖），補進去會讓訓練偏向舊的高密度分佈。縮水的上游原因未查。
- **QA 基準修正（#4）：** 沒過 QA 的日子也寫 `manifest.json`（`rows`、`failed: true`），不寫 `events.parquet`，基準因此能跟著緩降。取捨：突然大跌只在第一天告警，持續偏低時第二天可能通過。
- **訓練資料只來自 GitHub**（GH Archive 事件加 GitHub GraphQL 的 repo 中繼資料），**本專案使用者互動不納入。** `/feedback` 只寫日誌。spec 把「事件回饋」列為必做，與此不一致，spec 待改。
- **目標狀態：** 重訓、gate、MLflow 都在雲端 prod；dev 是基礎設施變更上線前的驗證環境。目前雲端只有資料這一半，重訓與 gate 在本機（`artifacts/`），`deploy/production.json` 仍是 12-15 的舊紀錄。
- **dev 保留但關著**（排程 DISABLED），映像與 prod 同為 `5412d0e`。dev 與 prod 在同一個 AWS 帳號，名稱前綴只是軟隔離。
- **部署採兩段式：** 日常換映像標籤自動（dev 直接，prod 要核准）；結構性變更（IAM、新服務）維持本機手動 `terraform apply`，不給 CI 建立 IAM 的權限。

### 完成

- 12-16 一直沒人擷取，手動補入 prod S3（54,125 筆，QA 通過）。
- PR #4 到 #9 皆已 merge：QA 修正與部署（#4）、state 搬 S3 加 OIDC 角色（#5）、state bucket 納入 Terraform（#6）、CD 的 plan 與建映像（#7）、部署角色與 apply workflow（#8）、dev 換映像（#9）。
- 角色：`ghrec-ci`（唯讀，PR 與 main 可用）、`ghrec-ci-build`（只有 main 能推 ECR）、`ghrec-deploy-dev`／`-prod`（只能註冊任務定義、更新排程、PassRole 三個任務角色、寫該環境 state，只認 `environment:<env>` 主體）。
- 踩到的坑：此 repo 使用不可變 OIDC 主體（`repo:ASDF1234135@120763521/GHRec@1462416788`），一般的 `repo:owner/name` 不會匹配；`configure-aws-credentials` 的輸入是 `role-to-assume`；GitHub 環境不存在時會自動建出沒有保護的環境，所以環境要先建；PR 的 mergeable 狀態有時過期，要推新 commit 才會更新；我的 token 不能管 secret 與環境，由你在網頁設定。
- 實測：#9 merge 後，`apply-dev` 的檢查與 apply 成功（任務定義第 3 版，映像 `ghrec-dev:5412d0e`），`apply-prod` 檢查無變更而略過，沒有要求核准。

### 尚未驗證

- prod 的核准流程（下一次改 prod 映像標籤時才會第一次出現）。
- main 上的建映像 job（只在 `ghrec/`、`service/`、`Dockerfile`、`pyproject.toml` 變動時觸發）。
- 違規變更被擋下的情況（只用真實 dev plan 驗過判斷邏輯，沒故意製造失敗）。
- 12-21 03:00 UTC 的排程。

### 進度總表（2026-12-20）

| 項目 | 狀態 |
| --- | --- |
| 每日資料平台（prod 排程啟用） | 已部署，運作中 |
| Terraform state 在 S3 | 已完成 |
| CI：plan、建映像、換映像自動部署（dev 已驗證） | 已完成，prod 核准與建映像待實測 |
| 29 天 QA 缺口 | 已決定不補，QA 基準已修 |
| 重訓與 gate 上雲 | 未開始（目前在本機） |
| MLflow 伺服器 | 未部署；App Runner 不可用，部署方式待決定 |
| API、Redis、前端（CloudFront） | 程式有，Terraform 未寫，未部署 |
| GitHub OAuth 實測 | 未做，需要你建 OAuth App |
| `deploy/production.json` | 仍是 12-15 舊紀錄 |

### 待辦（建議順序）

1. 看 12-21 03:00 UTC 排程與告警信。
2. 預算加費用篩選，分開 prod 與 dev。
3. 用新一週資料重驗召回率（0.36 是在測試週挑出來的）。
4. 分群指標（新使用者、新 repo、冷門語言），gate 要用。
5. 重訓上雲：每週 ECS 任務，從 S3 讀寫，gate 通過才開 PR 更新 `production.json`。
6. 決定並部署 MLflow。
7. ~~申請 GPU 配額~~ 已有（SageMaker `ml.g5.xlarge`，見 12-21 紀錄）。
8. API 與前端部署，建 GitHub OAuth App 並實測登入。
9. 監控、漂移報告、runbook。
10. 更新 spec：事件回饋與「使用者互動不納入」的不一致。

## 2026-12-20：兩段式部署角色

- 部署角色 `ghrec-deploy-dev`、`ghrec-deploy-prod` 已建（`infra/ci`）：只能註冊任務定義、更新排程指向、PassRole 三個任務角色、寫該環境的 state；沒有任何建立或修改 IAM 的權限。信任政策只認 `environment:dev` / `environment:prod` 這個 OIDC 主體。
- 日常換映像標籤走 `deploy.yml`：merge 後先 dev 再 prod，plan 含任務定義與排程以外的變更就拒絕並要求手動 apply。結構性變更（IAM、新服務）維持本機手動 `terraform apply`。
- **上線前提**：GitHub 環境 `dev`、`prod` 必須先建好（`prod` 要有必要審核者，部署分支限 main）。工作流程引用不存在的環境時，GitHub 會自動建出沒有保護的環境。
- 已在 dev 實測成功（PR #9），見 12-20 總結。

## 2026-12-20：CD 前半（PR 上 plan、main 上建映像）

- PR #6 合併：state bucket 納入 `infra/ci`。
- 決定 29 天 QA 缺口不補；QA 基準已在 #4 修正。
- 新增 `.github/workflows/cd.yml`：PR 動到 `infra/` 時，用 OIDC 角色 `ghrec-ci` 對 dev、prod、ci 各跑一次 `terraform plan`（唯讀，`-lock=false`），結果放在 job summary；push 到 main 時建映像，以 commit 前 7 碼為 tag 推到 `ghrec-dev` 與 `ghrec-prod`。
- 映像標籤改記在 `infra/{dev,prod}/image.auto.tfvars`，部署 = 改這個檔的 PR，不用再帶 `-var image`。目前 prod 是 `5412d0e`，dev 是 `d73eb6c`。
- 需要 repo secret `ALERT_EMAIL`，否則 dev、prod 的 plan job 會因缺少變數失敗。
- 還沒有 apply：沒有 apply 角色，也沒有綁 GitHub 環境的手動核准。建出來的映像沒有 champion，只能給資料任務用。

## 2026-12-20：PR #4、#5 合併，state bucket 納入 Terraform

- PR #4、#5 以 squash 合併到 `main`（`f58d957`、`ef2a3a7`）。prod 上跑的映像 `ghrec-prod:5412d0e` 是 #4 合併前分支上的 commit，程式內容相同。
- `ghrec-tfstate-643356384256` 原本用 CLI 建立，現在 import 進 `infra/ci`（bucket、版本控制、加密、封鎖公開存取），`plan` 無變更，並加 `prevent_destroy`。這個 bucket 的 state 就存在它自己裡面，所以不能 `terraform destroy` `infra/ci`。

## 2026-12-20：QA 基準修正部署、state 搬 S3、CI 的 OIDC 角色

- PR #4（失敗日也寫 manifest，基準跟著緩降）已部署：映像 `ghrec-prod:5412d0e`，任務定義第 3 版，排程仍啟用。12-20 03:00 UTC 的排程已跑完，寫出 `features/asof=2026-12-20`。
- 12-16 一直沒人擷取（回補到 12-15，排程從 12-17 起），已手動補入 prod S3（54,125 筆，QA 通過）。
- 29 天 QA 失敗的原因：GH Archive 每日筆數從約 25 萬降到約 5 萬（原始檔本身縮小），失敗日不寫檔，基準停在舊的高值。這 29 天**決定不補**（見 12-20 總結）。
- Terraform state 搬到 `s3://ghrec-tfstate-643356384256`（版本控制、加密、`use_lockfile`）。dev、prod 搬完 `plan` 皆無變更。搬遷前的本機 state 備份在 `infra_backup/tfstate_pre_s3/`（不進 git）。
- 新增 `infra/ci`：GitHub OIDC provider 與角色 `ghrec-ci`（唯讀加推 `ghrec-*` ECR），只信任此 repo 的 pull_request 與 main。**沒有 apply 角色。**
- 部署仍是手動：本機建映像、推 ECR、`terraform apply`。

## 2026-12-18：首次排程失敗、修正與部署

- 03:00 UTC 首次排程觸發，擷取 12-17 成功並推上 S3，補齊步驟因 12-17 資料有 3 筆 repo 為空而崩潰（`TypeError`），任務 exit 1，告警信已收到。
- 修正 `select_repos` 略過空 repo（`ff6ac98`，附測試）。映像檔 `ghrec-prod:ff6ac98` 推上 ECR，`terraform apply` 把任務定義更新為第 2 版，排程仍啟用。
- 手動跑一次驗證：exit 0，約 10 分鐘；補齊 5,000 個 repo，並寫出 `features/asof=2026-12-18`。`repo_meta.parquet` 現在每次補齊都會追加新的抓取紀錄，之後可作為時間點正確的語言與 topic。
- `deploy/production.json` 仍是 12-15 的舊紀錄，上線前要更新。

## 2026-12-17：prod 每日排程開啟

- `terraform apply` 只把 `ghrec-prod-daily` 從 DISABLED 改為 ENABLED（每天 03:00 UTC），映像檔仍是 `ghrec-prod:331df77`。
- 本月到 12-17 的 AWS 費用約 0.45 美元（ECS 0.38、Tax 0.04），都在 12-16 的回補。每日任務的實際費用要等跑幾天才知道。
- 待觀察：12-18 03:00 UTC 後那次執行是否成功、有沒有告警信。

## 進度總表（2026-12-17）

| 項目 | 狀態 |
| --- | --- |
| AWS 資料平台（S3、ECS、排程、告警）dev 與 prod 部署 | 已完成 |
| 擷取、品質檢查、回補（prod 09-17 到 12-15，29 天未過 QA） | 已完成 |
| Repo 中繼資料補齊（prod 16,377 個） | 已完成 |
| 特徵表（時間點正確） | 已完成 |
| 召回（ItemKNN、趨勢、同擁有者）、LightGBM 精排、重排 | 已完成 |
| 評估與 gate（p99、NDCG、須勝過 ItemKNN） | 已完成 |
| MLflow 記錄（程式） | 已完成（伺服器未部署） |
| 固定訓練隨機性、加信賴區間 | 已完成 |
| ALS 召回與調參（驗證段） | 已完成 |
| 管線勝過 ItemKNN | 已完成：調參後差 +0.023，95% 區間 [+0.012, +0.034] |
| 29 天 QA 失敗與資料缺口 | 執行中：原因未查 |
| 開啟每日排程 | 已完成：prod 已啟用，待觀察首次執行（dev 仍關閉） |
| Terraform state 改放 S3、預算費用篩選 | 未開始 |
| 用新一週資料重驗召回率 | 未開始 |
| ALS、雙塔、LightGCN、分群指標、設定檔組裝 | 未開始 |
| API 部署、Redis、feedback、CD、壓測 | 未開始（`service/` 有程式，未部署） |
| 每週重訓、監控、A/B、runbook | 未開始 |

## 2026-12-17：精排為何沒有勝過 ALS 單獨

- 測試段配對比較（新增 `e2e_minus_als`）：管線減 ALS 單獨 = -0.0033，95% 區間 [-0.0129, +0.0062]，含 0。不能說精排比 ALS 差。
- 驗證段（4,077 人）精排其實領先 ALS：不重擬合 +0.0065（0.1366 對 0.1301），重擬合後 +0.0129（0.1561 對 0.1432）。方向和測試段相反，合起來看精排增益約為 0，且被雜訊蓋過。
- 精排訓練資料很少：4,916 位使用者每人約 641 個候選，只有 1,822 組含正例，正例共 1,986 筆。
- 精排主要靠 ALS 分數與名次（增益 43k、26k），其次 owner 名次、人氣；語言與 topic 特徵增益為 0。
- 原因：`set_meta` 只用不晚於精排段起點的抓取，而 prod 的 repo 中繼資料全部是 12-16 12:59 抓的，所以語言、topic 永遠是空的，只有建立時間（age）有效。先前「補中繼資料沒有幫助」的結論因此不成立：特徵根本沒有被用到。
- 下一步：中繼資料要改成每日快照累積，之後才有符合時間點的語言與 topic；在那之前精排的增益有限，不必再調它。

## 2026-12-17：ALS 調參（只用驗證段）

- 擬合在召回段，歷史為召回加精排段，相關項目為驗證段的 repo，4,077 位使用者；測試段沒有碰。同一評估下 ItemKNN：NDCG@10 0.1179、Recall@300 0.201。
- 主要影響來自 alpha。因子數 64 到 256 的影響次之，正則化 0.01 到 1 幾乎沒有影響。

| 因子 | alpha | NDCG@10 | Recall@300 |
| --- | --- | --- | --- |
| 64 | 20（原設定） | 0.048 | 0.251 |
| 64 | 500 | 0.116 | 0.285 |
| 128 | 200 | 0.122 | 0.283 |
| 128 | 500 | 0.127 | 0.274 |
| 128 | 2000 | 0.128 | 0.255 |
| 256 | 200 | 0.129 | 0.280 |

- alpha 在 500 以上 NDCG 持平、召回下降；256 因子比 128 慢三倍、增益很小。選 128 因子、正則化 0.1、alpha 500。
- 以此設定在 prod 資料、同一快照、測試段（1,230 位使用者）：管線 NDCG@10 0.1598，ItemKNN 0.1367，差 +0.0231，95% 區間 [+0.0123, +0.0341]，不含 0；候選召回率 0.471；p99 26 ms。
- ALS 單獨的 NDCG@10 是 0.1631，比整條管線還高。精排沒有在 ALS 之上增加價值，要查原因（候選過多、特徵不足，或只是 ALS 太強）。
- 只調了一組網格的單一最佳點，超參數是在驗證段挑的，測試段只看過這一次最終設定；但前面幾次含 ALS 的測試段結果（未調參版本）已經看過，不是完全沒看過測試段。
- 效能：BLAS 多執行緒在小矩陣上會互相搶 CPU，ALS 訓練與評估要設 `OPENBLAS_NUM_THREADS=1`，否則慢到數十倍。完整訓練約 9 分鐘。

## 2026-12-17：固定隨機性與 ALS

- 同一份資料連跑兩次現在結果完全相同。波動來源：ItemKNN 加總順序跟著字串雜湊、分數平手的排序、`group_by` 的資料列順序、LightGBM 沒固定種子。
- 評估新增管線減 ItemKNN 的配對差值與 95% bootstrap 區間。
- 新增 ALS 召回（`--als N` 設候選數），一組沒調過的超參數。prod 資料、同一快照 `2026-12-16-fa7caa93`、1,230 位使用者：

| | 沒有 ALS | 加 ALS（300） |
| --- | --- | --- |
| 候選召回率 | 0.388 | 0.491 |
| 管線 NDCG@10 | 0.1394 | 0.1456 |
| ItemKNN NDCG@10 | 0.1367 | 0.1367 |
| 管線減 ItemKNN（95% 區間） | +0.0028 [-0.0075, +0.0132] | +0.0089 [-0.0013, +0.0196] |

- ALS 單獨 NDCG@10 只有 0.084，但當作額外候選來源有貢獻。
- 兩組區間都含 0，還不能說贏過 ItemKNN。上面與 12-17 稍早的 0.1361 不同，是因為這次已固定隨機性且含 ALS 之外的程式改動。
- 下一步：調 ALS 超參數（用驗證段，不用測試段）、決定上線什麼與 gate。

## 2026-12-17：補 repo 中繼資料後重訓

- prod enrich 16,377/16,377 個 repo 完成。同一任務用同一份資料（`2026-12-16-fa7caa93`）訓練兩次。

| NDCG@10 | 值 |
| --- | --- |
| 管線（含中繼資料） | 0.1361 |
| 管線（不含） | 0.1330 |
| ItemKNN | 0.1363 |
| 熱門度 | 0.0226 |

- 兩次都未晉升。召回率 0.389 不變。
- 同一份資料、同樣不含中繼資料，前次是 0.1306，這次 0.1330。重跑波動（原因未查）和中繼資料的增益差不多大，不能斷定中繼資料有幫助。
- 下一步：固定訓練的隨機性、加信賴區間，再比較。

## 2026-12-16：prod 部署與首次實測

- gate 加上「必須勝過單用 ItemKNN」（`331df77`，未 push）。
- prod 資料平台已部署（與 dev 同帳號，前綴 `ghrec-prod`），每日排程關閉。
- 回補 09-17 到 12-15：61 天成功，29 天（09-18 到 10-26 之間）未通過品質檢查。每日筆數從約 25 萬降到約 5 萬，超出 0.5–2 倍範圍。
- 預設 k-core 5/10 會把資料清空，改用 2/3。
- 實測（無 repo 中繼資料，測試使用者 1,230）：管線 NDCG@10 0.131、ItemKNN 0.136、熱門度 0.023、召回率 0.389、p99 10 ms。gate 未晉升。
- 兩個預算都沒有費用篩選，各自監看整個帳號，尚未處理。

## 2026-12-16：dev 首次部署與回補

### 目前狀態

- `main` 在 `d73eb6c`。PR #1（AWS 資料平台）和 #2（召回率提升）已合併。
- dev 已部署在 `ap-southeast-2`，**每日排程關閉**。prod 未部署。
- 映像檔 `ghrec-dev:d73eb6c`。SNS 訂閱已確認。MLflow 未啟用。
- S3 有 2026-12-02 到 12-15 共 14 天的原始事件（整個 bucket 共 31 個物件，約 20 MB）。
- API、重訓、CD、監控都還沒有部署。

### 完成事項

- 審核並修正 PR #1：映像檔沒帶模型、MLflow 遇 `%` 失敗、MLflow 兩段式部署、enrich 失敗會丟當天資料。
- prod 排程改為預設關閉；預設區域改為 `ap-southeast-2`。
- `terraform apply` dev、推送映像檔、寫入 GitHub token。
- 手動任務成功（12-15：44,704 筆；enrich 2,415 個 repo）。
- 回補 12-02 到 12-14 成功，每天 38k–58k 筆，對前 7 天平均的比值 0.84–1.32（門檻 0.5–2）。
  特徵表 `asof=2026-12-16` 已用回補後的資料重算。這次回補沒有跑 enrich。

### 操作筆記

- 帳號是 AWS (new)：只能用雪梨；App Runner 不在支援清單；SageMaker `ml.g5.xlarge` 配額隨需與 Spot 各 1。
- Terraform 讀不到 `aws login` 的憑證，先執行（過期就重跑）：
  `aws configure export-credentials --profile GHRec-dev --format powershell | Invoke-Expression`
- ECR 登入在 Windows 會因認證管理員長度上限失敗：改用臨時的 `docker --config` 資料夾，推完刪除。
- `infra/dev/terraform.tfstate` 只在本機，不進 git，需要備份。
- dev 的 `raw_events/` 在上傳 14 天後自動刪除（依物件建立時間，不是資料日期）。

### 待辦

1. 開啟 dev 每日排程，觀察幾天。
2. Terraform state 改放 S3。
3. 部署 prod，回補 3 個月。
4. 用之後一週的資料重新驗證召回率（0.36 是在測試週上挑出來的）。
5. 端到端 NDCG@10 要勝過單用 ItemKNN，gate 也要檢查（目前 0.105 對 0.107）。
6. 階段 2 之後：設定檔組裝、分群指標、ALS、雙塔、LightGCN、API 部署、每週重訓、監控。

### 已知限制

- QA 門檻在資料量長期變動超過 2 倍時會一直失敗，需人工處理。
- S3 同步只比檔案大小，且每次下載整個 bucket。
- 排程使用預設 VPC 和公開 IP。
