# CI identity: GitHub Actions assumes this role through OIDC (no long-lived keys). Read-only on AWS plus push to the ghrec ECR repos.
# There is deliberately no apply role yet: add one scoped to a GitHub environment with required reviewers before automating apply.
terraform {
  backend "s3" {
    bucket       = "ghrec-tfstate-643356384256"
    key          = "ghrec/ci.tfstate"
    region       = "ap-southeast-2"
    use_lockfile = true
  }
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

# The repo uses immutable OIDC subjects (gh api repos/<repo>/actions/oidc/customization/sub), so the claim carries numeric ids
# and survives a rename; a plain "repo:owner/name" never matches.
variable "github_sub_prefix" {
  default = "repo:ASDF1234135@120763521/GHRec@1462416788"
}

provider "aws" {
  region = "ap-southeast-2"
}

data "aws_caller_identity" "me" {}

# The bucket holding every stack's state, this one included. It was created by hand and imported; prevent_destroy keeps a stray
# destroy from deleting the state it depends on.
resource "aws_s3_bucket" "tfstate" {
  bucket = "ghrec-tfstate-${data.aws_caller_identity.me.account_id}"
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "tfstate" {
  bucket                  = aws_s3_bucket.tfstate.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

locals {
  data_bucket_arn = "arn:aws:s3:::ghrec-prod-data-${data.aws_caller_identity.me.account_id}" # created by infra/prod
  trust = { for name, subs in {
    ci    = ["pull_request", "ref:refs/heads/main"]
    build = ["ref:refs/heads/main"]
    train = ["ref:refs/heads/main"]
    } : name => jsonencode({
      Version = "2012-10-17"
      Statement = [{
        Effect    = "Allow"
        Action    = "sts:AssumeRoleWithWebIdentity"
        Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
        Condition = {
          StringEquals = { "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com" }
          StringLike   = { "token.actions.githubusercontent.com:sub" = [for x in subs : "${var.github_sub_prefix}:${x}"] }
        }
      }]
    })
  }
}

# Read-only: plan on pull requests and on main.
resource "aws_iam_role" "ci" {
  name               = "ghrec-ci"
  assume_role_policy = local.trust.ci
}

resource "aws_iam_role_policy_attachment" "read" {
  role       = aws_iam_role.ci.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

# Push images: main only, so a pull request cannot publish to ECR.
resource "aws_iam_role" "build" {
  name               = "ghrec-ci-build"
  assume_role_policy = local.trust.build
}

resource "aws_iam_role_policy" "ecr_push" {
  name = "ecr-push"
  role = aws_iam_role.build.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      {
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage"] # docker push reads the manifest back (HEAD)
        Resource = "arn:aws:ecr:ap-southeast-2:${data.aws_caller_identity.me.account_id}:repository/ghrec-*"
      },
      # the promoted model goes into the image
      { Effect = "Allow", Action = "s3:GetObject", Resource = "${local.data_bucket_arn}/models/*" },
    ]
  })
}

# Weekly retrain (.github/workflows/retrain.yml): read the training data, read and write models, write reports. Main only, because
# whoever writes models/ controls a pickle that others load.
resource "aws_iam_role" "train" {
  name               = "ghrec-ci-train"
  assume_role_policy = local.trust.train
}

resource "aws_iam_role_policy" "train" {
  name = "train"
  role = aws_iam_role.train.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "s3:ListBucket", Resource = local.data_bucket_arn },
      { Effect = "Allow", Action = "s3:GetObject", Resource = [for p in ["raw_events", "repo_meta", "models"] : "${local.data_bucket_arn}/${p}/*"] },
      { Effect = "Allow", Action = "s3:PutObject", Resource = [for p in ["models", "reports"] : "${local.data_bucket_arn}/${p}/*"] },
    ]
  })
}

# Deploy roles: swap the image of the daily task and of the API, publish the web files, and nothing else. They can register a task definition, repoint the schedule at it
# and pass the three task roles to ECS/Scheduler; there is no iam:Create*/Put*/Attach*, so a plan that touches anything else fails
# with AccessDenied instead of applying. Only a job running in the GitHub environment of the same name can assume them
# (prod requires a reviewer; see .github/workflows/cd.yml). Structural changes (new services, IAM) stay a manual local apply.
resource "aws_iam_role" "deploy" {
  for_each = toset(["dev", "prod"])
  name     = "ghrec-deploy-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "${var.github_sub_prefix}:environment:${each.key}"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "deploy_read" {
  for_each   = aws_iam_role.deploy
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "deploy" {
  for_each = aws_iam_role.deploy
  name     = "deploy"
  role     = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["ecs:RegisterTaskDefinition", "ecs:DeregisterTaskDefinition"], Resource = "*" }, # no resource-level support
      # the provider's default tags make every register a tagged one, which is denied without this
      {
        Effect    = "Allow"
        Action    = "ecs:TagResource"
        Resource  = "arn:aws:ecs:ap-southeast-2:${data.aws_caller_identity.me.account_id}:task-definition/ghrec-${each.key}-daily:*"
        Condition = { StringEquals = { "ecs:CreateAction" = "RegisterTaskDefinition" } }
      },
      {
        Effect   = "Allow"
        Action   = "scheduler:UpdateSchedule"
        Resource = "arn:aws:scheduler:ap-southeast-2:${data.aws_caller_identity.me.account_id}:schedule/default/ghrec-${each.key}-daily"
      },
      { Effect = "Allow", Action = "lambda:UpdateFunctionCode", Resource = "arn:aws:lambda:ap-southeast-2:${data.aws_caller_identity.me.account_id}:function:ghrec-${each.key}-api" },
      { Effect = "Allow", Action = "s3:PutObject", Resource = "arn:aws:s3:::ghrec-${each.key}-web-${data.aws_caller_identity.me.account_id}/*" },
      {
        Effect   = "Allow"
        Action   = "iam:PassRole"
        Resource = [for r in ["exec", "task", "scheduler"] : "arn:aws:iam::${data.aws_caller_identity.me.account_id}:role/ghrec-${each.key}-${r}"]
        Condition = {
          StringEquals = { "iam:PassedToService" = ["ecs-tasks.amazonaws.com", "scheduler.amazonaws.com"] }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.tfstate.arn}/ghrec/${each.key}.tfstate", "${aws_s3_bucket.tfstate.arn}/ghrec/${each.key}.tfstate.tflock"]
      },
    ]
  })
}

output "ci_role_arn" {
  value = aws_iam_role.ci.arn
}

output "build_role_arn" {
  value = aws_iam_role.build.arn
}

output "deploy_role_arns" {
  value = { for k, r in aws_iam_role.deploy : k => r.arn }
}
