# prod: full history. The schedule stays off until one manual run has succeeded; then set it to true. Use a separate AWS account/profile from dev.
# State is local; before sharing, add: backend "s3" { bucket = "...", key = "ghrec/prod.tfstate", region = "..." }
terraform {
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

variable "region" {
  default = "ap-southeast-2"
}

variable "image" {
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
}

module "data_platform" {
  source                 = "../modules/data_platform"
  prefix                 = "ghrec-prod"
  image                  = var.image
  alert_email            = var.alert_email
  monthly_budget_usd     = 50
  daily_schedule_enabled = false
}

module "mlflow" {
  count  = var.enable_mlflow ? 1 : 0
  source = "../modules/mlflow"
  prefix = "ghrec-prod"
  image  = var.mlflow_image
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
