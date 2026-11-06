terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.9"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }

  # state 用バケットは Terraform の外で一度だけ作る（README「初回セットアップ」）。
  # バケット名は `terraform init -backend-config="bucket=<name>"` で渡す。
  backend "gcs" {
    prefix = "cymbal-shop"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# プロジェクト番号（決定的な run.app URL とサービスエージェントのメールに使う）
data "google_project" "current" {
  project_id = var.project_id
}
