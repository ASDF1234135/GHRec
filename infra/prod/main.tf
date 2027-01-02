# prod: full history. The schedule stays off until one manual run has succeeded; then set it to true. Use a separate AWS account/profile from dev.
terraform {
  backend "s3" {
    bucket       = "ghrec-tfstate-643356384256"
    key          = "ghrec/prod.tfstate"
    region       = "ap-southeast-2"
    use_lockfile = true
  }
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.0" }
  }
}

variable "region" {
  default = "ap-southeast-2"
}

variable "image" {
  type = string
}

variable "api_image" {
  type = string
}

variable "alert_email" {
  type = string
}

variable "enable_mlflow" {
  description = "Create the shared MLflow server (App Runner, bills monthly). Build and push mlflow/Dockerfile first."
  type        = bool
  default     = false
}

variable "mlflow_image" {
  type    = string
  default = ""
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { env = "prod" }
  }
}

module "data_platform" {
  source                 = "../modules/data_platform"
  prefix                 = "ghrec-prod"
  image                  = var.image
  alert_email            = var.alert_email
  site_url               = "https://${module.web.domain_name}"
  monthly_budget_usd     = 50
  daily_schedule_enabled = true
}

module "api" {
  source           = "../modules/api"
  prefix           = "ghrec-prod"
  image            = var.api_image
  public_domain    = module.web.domain_name
  alerts_topic_arn = module.data_platform.alerts_topic_arn
}

module "web" {
  source            = "../modules/web"
  prefix            = "ghrec-prod"
  api_origin_domain = module.api.origin_domain
  origin_secret     = module.api.origin_secret
}

module "mlflow" {
  count  = var.enable_mlflow ? 1 : 0
  source = "../modules/mlflow"
  prefix = "ghrec-prod"
  image  = var.mlflow_image
}

output "site_url" {
  value = "https://${module.web.domain_name}"
}

output "data_bucket" {
  value = module.data_platform.data_bucket
}

output "ecr_repository_url" {
  value = module.data_platform.ecr_repository_url
}

output "mlflow_ecr_repository_url" {
  value = one(module.mlflow[*].ecr_repository_url)
}

output "mlflow_url" {
  value = one(module.mlflow[*].mlflow_url)
}
