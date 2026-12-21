# ghrec — GitHub repo recommender (AWS)

Recall (ItemKNN + trending + same-owner repos) → LightGBM LambdaRank → owner-dedup rerank, trained on GH Archive engagement events
(stars, forks, opened issues/PRs, comments, reviews).

## Run locally

```bash
pip install -e ".[dev]"
pytest -q
python -m ghrec.ingest 2026-10-11 2026-11-09 --root data      # backfill; a day that fails QA is skipped and reported
GITHUB_TOKEN=... python -m ghrec.enrich --root data --limit 5000   # repo metadata (read-only token, no scopes)
python -m ghrec.features 2026-11-10 --root data               # point-in-time feature tables
python -m ghrec.train --root data --T 2026-11-10 --spans 30,9,6,3 --k 2,3 --artifacts artifacts/real
JWT_SECRET=<32+ chars> COOKIE_SECURE=0 MODEL_PATH=artifacts/real/champion.pkl uvicorn service.app:app   # needs ".[service]"; COOKIE_SECURE=0 only for http://localhost; web/ proxies to :8000
```

A model is promoted only if it beats ItemKNN alone and the current champion.
`--synthetic` trains on generated data (no network). Set `MLFLOW_TRACKING_URI` to log runs (`pip install ".[mlflow]"`).

## Data platform

| Piece | Where |
|---|---|
| Daily ingest + QA + manifest | `ghrec/ingest.py` |
| Cleaning, k-core (training rows only), versioned snapshots | `ghrec/data.py`, `ghrec/train.py` |
| Repo metadata, append-only history (as-of lookups) | `ghrec/enrich.py` |
| Repo / user feature tables, point-in-time | `ghrec/features.py` |
| S3 <-> local mirror for the stateless job | `ghrec/s3sync.py` |
| MLflow server image | `mlflow/` |
| AWS (Terraform) | `infra/modules/{data_platform,mlflow}`, `infra/{dev,prod}` |

Daily job (ECS Fargate, EventBridge Scheduler, 03:00 UTC): pull S3 → ingest yesterday → push S3 → enrich ≤5000 repos →
features → push S3. A non-zero exit or a task that never starts publishes to the SNS alerts topic.

## Deploying to AWS (nothing is applied automatically)

Use a separate AWS account/profile for dev and prod. Per environment:

1. `cd infra/dev && terraform init && terraform plan -var image=<placeholder> -var alert_email=<you>` — review.
2. After you approve: `terraform apply`. Confirm the SNS subscription email.
3. Build and push the image to the ECR repo from the outputs (`docker build -t <repo>:<tag> .`).
4. Put the token in Secrets Manager (never in Terraform state):
   `aws secretsmanager put-secret-value --secret-id ghrec-dev/github-token --secret-string <token>`
5. Run the task once by hand (`aws ecs run-task ...`), read the CloudWatch logs, then enable the schedule
   (`daily_schedule_enabled`).

MLflow (optional) takes two applies, because the service needs an image and secrets that the first one creates:

1. `terraform apply -var enable_mlflow=true ...` creates the ECR repo, the three `<prefix>/mlflow-*` secrets and the roles.
2. Build `mlflow/Dockerfile`, push it to `mlflow_ecr_repository_url`, and set the secrets (Postgres URI, admin password,
   Flask secret). Postgres is external (e.g. Neon free tier).
3. Apply again with `-var mlflow_image=<repo>:<tag>` to create the service. Keep both variables in `terraform.tfvars`:
   applying without `mlflow_image` removes the service.

AWS App Runner is closed to new customers since 2026-04-30: an account that never used it cannot create this service
(the replacement AWS suggests is ECS Express Mode, not implemented here).

GPU training quota (checked 2026-12-21, `ap-southeast-2`): **available through SageMaker** ("ml.g5.xlarge for training
job usage" = 1, spot = 1). EC2 G/VT and P quotas are 0, so GPU training must run as SageMaker training jobs.

Per-env budgets: every dev/prod resource is tagged `env=dev|prod`. The budgets still count the **whole account** until the
payer (management) account activates the `env` cost allocation tag; then set `budget_tag_filter = true` on the module in
`infra/dev` and `infra/prod` and apply by hand.

## Known limits

- Default VPC with public IPs for the job (no NAT cost); use a dedicated VPC before handling sensitive data.
- S3 sync compares file size only and copies the whole bucket; fine for a few GB.
- The API, CD with canary, monitoring and the weekly retrain job are later stages (not in the Terraform yet).
