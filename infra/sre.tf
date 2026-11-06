# SRE Agent: 身元、状態、キュー、シークレット。サービスアカウントは iam.tf
# （google_service_account.sa）、プロジェクトレベルのロールは local.project_roles にある。
# Cloud Run サービス、invoker 付与、Pub/Sub push サブスクリプションは sre_run.tf。

locals {
  # 各 SRE Agent の Cloud Run サービスは同名のアカウントで動く。
  sre_runtime_accounts = ["sre-webhooks", "sre-intake", "sre-agent", "sre-orchestrator"]
}

# sre-intake と sre-agent は SRE Agent 自身のデータベースだけを読み書きする。
resource "google_project_iam_member" "sre_state_db" {
  for_each = toset(["sre-intake", "sre-agent"])

  project = var.project_id
  role    = "roles/datastore.user"
  member  = google_service_account.sa[each.key].member

  condition {
    title      = "sre-state-db-only"
    expression = "resource.name == \"projects/${var.project_id}/databases/sre-state\""
  }
}

# ナレッジグラフ（knowledge.tf）。sre-reader は Spanner MCP サーバーの身元、sre-agent は
# 類似インシデント検索（ML.PREDICT）、sre-orchestrator はインシデントの書き戻しを行う。
resource "google_spanner_database_iam_member" "sre_graph" {
  for_each = {
    "sre-reader"       = "roles/spanner.databaseReader"
    "sre-agent"        = "roles/spanner.databaseReader"
    "sre-orchestrator" = "roles/spanner.databaseUser"
  }

  instance = google_spanner_instance.knowledge.name
  database = google_spanner_database.graph[local.knowledge_graph_database].name
  role     = each.value
  member   = google_service_account.sa[each.key].member
}

# sre-agent は実行ごとに MCP サーバー用の sre-reader トークンを発行する。
resource "google_service_account_iam_member" "sre_reader_token_creator" {
  service_account_id = google_service_account.sa["sre-reader"].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = google_service_account.sa["sre-agent"].member
}

# Pub/Sub のサービスエージェントが push サブスクリプションの OIDC トークンを sre-push として
# 署名するため、sre-push に対する iam.serviceAccounts.getOpenIdToken が必要。
resource "google_service_account_iam_member" "sre_push_token_creator" {
  service_account_id = google_service_account.sa["sre-push"].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

# sre-intake と sre-agent は sre-tasks として OIDC トークンを発行するタスクをエンキューする。
resource "google_service_account_iam_member" "sre_tasks_users" {
  for_each = toset(["sre-intake", "sre-agent"])

  service_account_id = google_service_account.sa["sre-tasks"].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.sa[each.key].member
}

# gha-deployer は SRE Agent のランタイムアカウントで動くリビジョンをデプロイする。
resource "google_service_account_iam_member" "deployer_acts_as_sre" {
  for_each = toset(local.sre_runtime_accounts)

  service_account_id = google_service_account.sa[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.sa["gha-deployer"].member
}

# SRE Agent のイメージ（sre-intake / sre-agent / sre-orchestrator）。
resource "google_artifact_registry_repository" "sre" {
  repository_id = "sre"
  location      = var.region
  format        = "DOCKER"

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

# 調査と修正。死んだ実行はリースを最後の更新から最大 120 秒保持する（バックオフ 150, 300, 600,
# 600 秒）ので、最初のリトライはリース切れを見て実行を取り戻せる。max_retry_duration は設定しない
# （両方の上限を満たしたときだけ停止し、未設定は時間無制限）。
resource "google_cloud_tasks_queue" "sre_work" {
  name     = "sre-work"
  location = var.region

  rate_limits {
    max_dispatches_per_second = 1
    max_concurrent_dispatches = 3
  }

  retry_config {
    max_attempts  = 5
    min_backoff   = "150s"
    max_backoff   = "600s"
    max_doublings = 2
  }

  depends_on = [google_project_service.apis]
}

# マージ後のナレッジ書き戻し。各試行でナレッジグラフの再インデックスにマージ済み PR が
# 含まれたか確認する。2 時間は実測の再インデックス時間を覆う。
resource "google_cloud_tasks_queue" "sre_resolve" {
  name     = "sre-resolve"
  location = var.region

  rate_limits {
    max_concurrent_dispatches = 2
  }

  retry_config {
    max_attempts       = 30
    max_retry_duration = "7200s"
    min_backoff        = "60s"
    max_backoff        = "300s"
  }

  depends_on = [google_project_service.apis]
}

# PAT の 2 つのシークレットは入れ物だけ: 値は運用者が gcloud で追加するので Terraform には
# 入らない。Webhook シークレットはここで生成する。
resource "google_secret_manager_secret" "github" {
  for_each = toset(["github-read-token", "github-write-token", "github-webhook-secret"])

  secret_id = each.key

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  depends_on = [google_project_service.apis]
}

# random_id ではなく random_bytes: random_id の id は base64url の値そのもので sensitive では
# ないため、plan / apply / refresh のたびに Webhook シークレットが表示されてしまう。
resource "random_bytes" "github_webhook" {
  length = 32
}

resource "google_secret_manager_secret_version" "github_webhook" {
  secret      = google_secret_manager_secret.github["github-webhook-secret"].id
  secret_data = random_bytes.github_webhook.hex
}

# シークレットごとに読み手は 1 つ。
resource "google_secret_manager_secret_iam_member" "github" {
  for_each = {
    "github-read-token"     = "sre-agent"
    "github-write-token"    = "sre-orchestrator"
    "github-webhook-secret" = "sre-webhooks"
  }

  secret_id = google_secret_manager_secret.github[each.key].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.sa[each.value].member
}
