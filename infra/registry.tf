# コンテナイメージのリポジトリ。
#   shop      : shop-web / shop-api / shop-worker（scripts/deploy.sh が push）
#   sre       : sre-intake / sre-agent / sre-orchestrator（sre.tf）
#   knowledge : CodeDoc インデクサ（knowledge.tf）
resource "google_artifact_registry_repository" "shop" {
  repository_id = "shop"
  location      = var.region
  format        = "DOCKER"

  # 古いイメージを溜め込まない（ストレージ課金対策）。
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }
  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      older_than = "2592000s" # 30 日
    }
  }

  depends_on = [google_project_service.apis]
}
