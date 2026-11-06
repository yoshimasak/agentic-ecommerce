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

  # ローカル state で管理（使い終わった後に `terraform destroy` 1 コマンドで全削除可能にするため）。
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# プロジェクト番号（決定的な run.app URL とサービスエージェントのメールに使う）
data "google_project" "current" {
  project_id = var.project_id
}
