# The recommendation API: the shared image on Lambda (Lambda Web Adapter runs uvicorn) behind an HTTP API, DynamoDB for cache,
# rate-limit counters and star lists. CloudFront (modules/web) is the only way in: the app refuses requests without origin_secret.
terraform {
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.0" }
  }
}

variable "prefix" {
  description = "Name prefix, e.g. ghrec-dev"
  type        = string
}

variable "image" {
  description = "ECR image (repository_url:tag) with a model in it, used only to create the function; cd.yml swaps it afterwards"
  type        = string
}

variable "public_domain" {
  description = "Domain users open (CloudFront), for the GitHub OAuth callback"
  type        = string
}

variable "alerts_topic_arn" {
  type = string
}

data "aws_region" "current" {}
data "aws_caller_identity" "me" {}

# Unlike the app secrets it has to be in CloudFront's config, so it is in the (private, encrypted) state either way.
resource "random_password" "origin" {
  length  = 40
  special = false
}

resource "aws_dynamodb_table" "store" {
  name         = "${var.prefix}-store"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "k"
  attribute {
    name = "k"
    type = "S"
  }
  ttl {
    attribute_name = "exp"
    enabled        = true
  }
}

# Created empty; set the value yourself so it never enters Terraform state. The function does not start without JWT_SECRET:
#   aws secretsmanager put-secret-value --secret-id <prefix>/app --secret-string '{"JWT_SECRET": "...", "SUB_SALT": "...", "GITHUB_CLIENT_ID": "...", "GITHUB_CLIENT_SECRET": "..."}'
# GITHUB_* are optional (login answers 503 without them). A changed value is picked up by new instances only: redeploy.
resource "aws_secretsmanager_secret" "app" {
  name = "${var.prefix}/app"
}

resource "aws_iam_role" "api" {
  name = "${var.prefix}-api"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "api" {
  role = aws_iam_role.api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"], Resource = aws_dynamodb_table.store.arn },
      { Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = aws_secretsmanager_secret.app.arn },
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.api.arn}:*" },
    ]
  })
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${var.prefix}-api"
  retention_in_days = 30
}

resource "aws_ecr_repository_policy" "lambda_pull" {
  repository = var.prefix
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.me.account_id } }
    }]
  })
}

resource "aws_lambda_function" "api" {
  depends_on    = [aws_iam_role_policy.api, aws_ecr_repository_policy.lambda_pull]
  function_name = "${var.prefix}-api"
  role          = aws_iam_role.api.arn
  package_type  = "Image"
  image_uri     = var.image
  memory_size   = 1769 # one full vCPU
  timeout       = 28   # just under the HTTP API's 30 s limit, so a slow cold start still answers

  environment {
    variables = {
      AWS_LWA_PORT                 = "8000"
      AWS_LWA_READINESS_CHECK_PATH = "/health"
      AWS_LWA_ASYNC_INIT           = "true" # loading the model can exceed Lambda's 10 s init limit
      OMP_NUM_THREADS              = "1"
      DYNAMODB_TABLE               = aws_dynamodb_table.store.name
      APP_SECRET_ID                = aws_secretsmanager_secret.app.name
      ORIGIN_SECRET                = random_password.origin.result
      GITHUB_REDIRECT_URI          = "https://${var.public_domain}/api/auth/github/callback"
    }
  }

  lifecycle {
    ignore_changes = [image_uri] # deployed by cd.yml
  }
}

resource "aws_apigatewayv2_api" "api" {
  name          = "${var.prefix}-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "default" {
  api_id    = aws_apigatewayv2_api.api.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.api.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 50 # caps the bill if someone floods the site
    throttling_rate_limit  = 50
  }
}

resource "aws_lambda_permission" "gateway" {
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/*"
}

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${var.prefix}-api-5xx"
  namespace           = "AWS/ApiGateway"
  metric_name         = "5xx"
  dimensions          = { ApiId = aws_apigatewayv2_api.api.id }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alerts_topic_arn]
}

# Three periods in a row, and too few samples are ignored, so a lone cold start does not page anyone.
resource "aws_cloudwatch_metric_alarm" "latency" {
  alarm_name                            = "${var.prefix}-api-p99"
  namespace                             = "AWS/ApiGateway"
  metric_name                           = "Latency"
  dimensions                            = { ApiId = aws_apigatewayv2_api.api.id }
  extended_statistic                    = "p99"
  period                                = 300
  evaluation_periods                    = 3
  comparison_operator                   = "GreaterThanThreshold"
  threshold                             = 200
  evaluate_low_sample_count_percentiles = "ignore"
  treat_missing_data                    = "notBreaching"
  alarm_actions                         = [var.alerts_topic_arn]
}

output "origin_domain" {
  value = "${aws_apigatewayv2_api.api.id}.execute-api.${data.aws_region.current.name}.amazonaws.com"
}

output "origin_secret" {
  value     = random_password.origin.result
  sensitive = true
}
