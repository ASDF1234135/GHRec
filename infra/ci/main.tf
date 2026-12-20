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

variable "github_repo" {
  default = "ASDF1234135/GHRec"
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

resource "aws_iam_role" "ci" {
  name = "ghrec-ci"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Condition = {
        StringEquals = { "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com" }
        StringLike   = { "token.actions.githubusercontent.com:sub" = ["repo:${var.github_repo}:pull_request", "repo:${var.github_repo}:ref:refs/heads/main"] }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "read" {
  role       = aws_iam_role.ci.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "ecr_push" {
  name = "ecr-push"
  role = aws_iam_role.ci.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      {
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"]
        Resource = "arn:aws:ecr:ap-southeast-2:${data.aws_caller_identity.me.account_id}:repository/ghrec-*"
      },
    ]
  })
}

output "ci_role_arn" {
  value = aws_iam_role.ci.arn
}
