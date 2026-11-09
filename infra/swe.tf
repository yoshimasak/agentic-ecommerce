# SWE Agent: 独立した Cloud Run サービス（swe-agent）、専用 Cloud Tasks キュー（swe-work）、最小権限 IAM。
# 本番の注文データベース（shop / (default)）や Cloud Logging / Monitoring には一切アクセスせず、
# タスク状態管理（sre-state DB）とコード知識グラフ（Spanner Graph shop-graph）のみを読み書きする。

locals {
  swe_agent_url = "https://swe-agent-${local.run_url_suffix}"
}

# swe-agent はタスク状態管理用の sre-state データベースのみを読み書きする。
resource "google_project_iam_member" "swe_state_db" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = google_service_account.sa["swe-agent"].member

  condition {
    title      = "swe-state-db-only"
    expression = "resource.name == \"projects/${var.project_id}/databases/sre-state\""
  }
}

# swe-agent はコード知識グラフ（shop-graph）を読み取る。
resource "google_spanner_database_iam_member" "swe_graph" {
  instance = google_spanner_instance.knowledge.name
  database = google_spanner_database.graph[local.knowledge_graph_database].name
  role     = "roles/spanner.databaseReader"
  member   = google_service_account.sa["swe-agent"].member
}

# swe-agent は Spanner MCP サーバー用に sre-reader の短期トークンを発行する。
resource "google_service_account_iam_member" "swe_reader_token_creator" {
  service_account_id = google_service_account.sa["sre-reader"].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = google_service_account.sa["swe-agent"].member
}

# swe-agent は GitHub 読み取り専用トークンを取得する（書き込みは sre-orchestrator のみ）。
resource "google_secret_manager_secret_iam_member" "swe_github_read" {
  secret_id = google_secret_manager_secret.github["github-read-token"].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.sa["swe-agent"].member
}

# gha-deployer は swe-agent としてリビジョンをデプロイする。
resource "google_service_account_iam_member" "deployer_acts_as_swe" {
  service_account_id = google_service_account.sa["swe-agent"].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.sa["gha-deployer"].member
}

# SWE 機能実装タスク専用キュー。
resource "google_cloud_tasks_queue" "swe_work" {
  name     = "swe-work"
  location = var.region

  rate_limits {
    max_dispatches_per_second = 1
    max_concurrent_dispatches = 2
  }

  retry_config {
    max_attempts  = 3
    min_backoff   = "150s"
    max_backoff   = "600s"
    max_doublings = 2
  }

  depends_on = [google_project_service.apis]
}

# SWE Agent 本体（Cloud Run Gen2 + Sandbox Launcher）。待機時は min_instance_count = 0 で課金ゼロ。
resource "google_cloud_run_v2_service" "swe_agent" {
  name                = "swe-agent"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"
  launch_stage        = "BETA"

  template {
    service_account                  = google_service_account.sa["swe-agent"].email
    execution_environment            = "EXECUTION_ENVIRONMENT_GEN2"
    timeout                          = "1800s"
    max_instance_request_concurrency = 1

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image            = local.placeholder_image
      sandbox_launcher = true

      resources {
        startup_cpu_boost = true
        limits = {
          cpu    = "2"
          memory = "4Gi"
        }
      }

      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT = var.project_id
          READER_SA_EMAIL      = google_service_account.sa["sre-reader"].email
          ORCHESTRATOR_URL     = local.sre_orchestrator_url
          MODEL_MODE           = var.sre_model_mode
          GITHUB_REPO          = var.github_repository
          GITHUB_MCP_COMMAND   = "github-mcp-server"
          FIRESTORE_DATABASE   = "sre-state"
          KNOWLEDGE_DATABASE   = local.sre_knowledge_database
          REGION               = var.region
          IMPLEMENT_TIMEOUT_S  = "1200"
          TEST_BUDGET_S        = "420"
          TEST_PROJECT_S       = "240"
          LEASE_SECONDS        = "120"
          WORKSPACE_ROOT       = "/workspace"
          SKILLS_DIR           = "/app/skills"
          SHOP_VENV            = "/opt/shop-venv"
        }
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name = "GITHUB_READ_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.github["github-read-token"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }

  depends_on = [google_secret_manager_secret_iam_member.swe_github_read]
}

# Cloud Tasks（sre-tasks SA）からの swe-agent 呼び出し許可。
resource "google_cloud_run_v2_service_iam_member" "swe_agent_invoker" {
  name     = google_cloud_run_v2_service.swe_agent.name
  location = var.region
  role     = "roles/run.invoker"
  member   = google_service_account.sa["sre-tasks"].member
}

# swe-agent から sre-orchestrator（コメント投稿・Draft PR 作成）への呼び出し許可。
resource "google_cloud_run_v2_service_iam_member" "orchestrator_from_swe" {
  name     = google_cloud_run_v2_service.sre_orchestrator.name
  location = var.region
  role     = "roles/run.invoker"
  member   = google_service_account.sa["swe-agent"].member
}
