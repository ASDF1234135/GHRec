# Static hosting for web/ (spec: S3 + CloudFront, /api/* forwarded same-origin to the API).
# cd.yml uploads web/dist: index.html with "Cache-Control: no-cache", assets/ (content-hashed) cached long.
# GitHub OAuth callback: https://<domain_name>/api/auth/github/callback.
terraform {
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

variable "prefix" {
  description = "Name prefix, e.g. ghrec-dev"
  type        = string
}

variable "api_origin_domain" {
  description = "Host name of the API, served over HTTPS on 443 (no scheme, no path)"
  type        = string
  validation {
    condition     = can(regex("^[A-Za-z0-9.-]+$", var.api_origin_domain))
    error_message = "api_origin_domain must be a bare host name such as api.example.com."
  }
}

variable "origin_secret" {
  description = "Sent to the API as x-origin-secret, so the API can refuse requests that skip CloudFront"
  type        = string
  sensitive   = true
}

data "aws_caller_identity" "me" {}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

# Every cookie, query string and viewer header goes to the API; Host is the API's own, which it needs to route.
data "aws_cloudfront_origin_request_policy" "api" {
  name = "Managed-AllViewerExceptHostHeader"
}

resource "aws_s3_bucket" "web" {
  bucket = "${var.prefix}-web-${data.aws_caller_identity.me.account_id}"
}

resource "aws_s3_bucket_public_access_block" "web" {
  bucket                  = aws_s3_bucket.web.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "${var.prefix}-web"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# The API routes have no /api prefix (docs/api.md section 1).
resource "aws_cloudfront_function" "strip_api" {
  name    = "${var.prefix}-strip-api"
  runtime = "cloudfront-js-2.0"
  # LF whatever the checkout uses, else an apply from Windows and a plan on CI never agree
  code = replace(<<-JS
    function handler(event) {
      var request = event.request;
      request.uri = request.uri.replace(/^\/api/, "");
      request.headers["x-viewer-ip"] = { value: event.viewer.ip }; // overwrites whatever the client sent
      return request;
    }
  JS
  , "\r\n", "\n")
}

# No custom_error_response on purpose: it applies to the whole distribution and would rewrite the API's 403/404.
# The app has one page and no client-side routes, so none is needed.
resource "aws_cloudfront_distribution" "web" {
  enabled             = true
  comment             = "${var.prefix}-web"
  default_root_object = "index.html"
  http_version        = "http2and3"

  origin {
    origin_id                = "web"
    domain_name              = aws_s3_bucket.web.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
  }

  origin {
    origin_id   = "api"
    domain_name = var.api_origin_domain
    custom_header {
      name  = "x-origin-secret"
      value = var.origin_secret
    }
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  default_cache_behavior {
    target_origin_id       = "web"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized.id
    compress               = true
  }

  # Never cached: responses depend on the session cookie, carry Set-Cookie, and each has its own request_id (/trending too).
  ordered_cache_behavior {
    path_pattern             = "/api/*"
    target_origin_id         = "api"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.api.id

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.strip_api.arn
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

# Only this distribution may read the bucket.
resource "aws_s3_bucket_policy" "web" {
  depends_on = [aws_s3_bucket_public_access_block.web]
  bucket     = aws_s3_bucket.web.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.web.arn}/*"
      Condition = { StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.web.arn } }
    }]
  })
}

output "bucket" {
  value = aws_s3_bucket.web.bucket
}

output "distribution_id" {
  value = aws_cloudfront_distribution.web.id
}

output "domain_name" {
  value = aws_cloudfront_distribution.web.domain_name
}
