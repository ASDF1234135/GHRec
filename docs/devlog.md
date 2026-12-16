# 開發日誌

最新的紀錄放最上面。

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
