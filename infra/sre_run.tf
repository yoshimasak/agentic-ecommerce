# SRE Agent の 4 つの Cloud Run サービス、invoker 付与、アラートの Pub/Sub push サブスクリプション。
# run.tf と同様に設定（env 含む）は Terraform が所有し、scripts/deploy.sh はイメージの差し替えと
# commit-sha ラベル付与だけを行う。
#
# ガバナンス: sre-intake と sre-agent は内部トラフィックのみ（同一プロジェクトの Pub/Sub push と
# Cloud Tasks は内部扱い）。sre-orchestrator は sre-agent / sre-intake がインターネット経由の
# run.app で呼ぶため ingress "all" だが、IAM でその 2 つの呼び出し元だけを許可する。
# sre-webhooks は var.sre_webhooks_public が true のときだけ公開される。
#
# コスト方針: 全サービス min_instance_count = 0（待機中の課金なし）。

locals {
  # 決定的な run.app URL（run.tf の local.run_url_suffix を使う）。サービス同士が互いを呼び、
  # sre-agent は自分自身へタスクを積むため、リソース参照だと循環になる。
  sre_intake_url       = "https://sre-intake-${local.run_url_suffix}"
  sre_agent_url        = "https://sre-agent-${local.run_url_suffix}"
  sre_orchestrator_url = "https://sre-orchestrator-${local.run_url_suffix}"
  sre_webhooks_url     = "https://sre-webhooks-${local.run_url_suffix}"

  sre_knowledge_database = "projects/${var.project_id}/instances/${google_spanner_instance.knowledge.name}/databases/${google_spanner_database.graph[local.knowledge_graph_database].name}"

  # roles/run.invoker の付与。キーは "<サービス> <呼び出し元>"。
  # sre-webhooks の公開は google_cloud_run_v2_service_iam_member.sre_webhooks_public。
  # shop-web → sre-intake（Demo Drawer のアラート Push）は run.tf の local.run_invokers。
  sre_run_invokers = {
    "sre-intake sre-push"         = { service = google_cloud_run_v2_service.sre_intake.name, member = google_service_account.sa["sre-push"].member }
    "sre-intake sre-webhooks"     = { service = google_cloud_run_v2_service.sre_intake.name, member = google_service_account.sa["sre-webhooks"].member }
    "sre-intake sre-scheduler"    = { service = google_cloud_run_v2_service.sre_intake.name, member = google_service_account.sa["sre-scheduler"].member }
    "sre-agent sre-tasks"         = { service = google_cloud_run_v2_service.sre_agent.name, member = google_service_account.sa["sre-tasks"].member }
    "sre-orchestrator sre-agent"  = { service = google_cloud_run_v2_service.sre_orchestrator.name, member = google_service_account.sa["sre-agent"].member }
    "sre-orchestrator sre-intake" = { service = google_cloud_run_v2_service.sre_orchestrator.name, member = google_service_account.sa["sre-intake"].member }
  }
}

# GitHub Webhook の中継。GitHub からの配信は Google の身元を持たないため、全リクエストが
# HMAC 検証（X-Hub-Signature-256）を通る。このアカウントは自分のシークレットの読み取りと
# sre-intake の呼び出ししかできない。Direct VPC egress で内部限定の sre-intake を呼ぶ。
#
# sre-intake のイメージを使い、args でリレーを起動する（command ではなく args にするのは、
# プレースホルダイメージの entrypoint が args を無視して初回 apply でも起動できるようにするため）。
resource "google_cloud_run_v2_service" "sre_webhooks" {
  name                = "sre-webhooks"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.sa["sre-webhooks"].email
    timeout         = "30s"

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    vpc_access {
      egress = "ALL_TRAFFIC"
      network_interfaces {
        network    = google_compute_network.cymbal.name
        subnetwork = google_compute_subnetwork.run_egress.name
      }
    }

    containers {
      image = local.placeholder_image
      args  = ["uv", "run", "--no-sync", "uvicorn", "sre_intake.webhooks:build_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]

      resources {
        cpu_idle          = true
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = {
          INTAKE_URL  = local.sre_intake_url
          GITHUB_REPO = var.github_repository
        }
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name = "GITHUB_WEBHOOK_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.github["github-webhook-secret"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }

  depends_on = [google_secret_manager_secret_iam_member.github, google_secret_manager_secret_version.github_webhook]
}

# アラート（Pub/Sub push、shop-web からの直接 Push）と GitHub コマンド（sre-webhooks 経由）。
# VPC egress なし: sre-orchestrator はインターネット経由で ID トークン付きで呼ぶ。
resource "google_cloud_run_v2_service" "sre_intake" {
  name                = "sre-intake"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"

  template {
    service_account = google_service_account.sa["sre-intake"].email
    timeout         = "60s"

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    containers {
      image = local.placeholder_image

      resources {
        cpu_idle          = true
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT = var.project_id
          REGION               = var.region
          FIRESTORE_DATABASE   = "sre-state"
          TASKS_QUEUE          = google_cloud_tasks_queue.sre_work.name
          RESOLVE_QUEUE        = google_cloud_tasks_queue.sre_resolve.name
          SWE_TASKS_QUEUE      = google_cloud_tasks_queue.swe_work.name
          TASKS_SA_EMAIL       = google_service_account.sa["sre-tasks"].email
          AGENT_URL            = local.sre_agent_url
          SWE_AGENT_URL        = local.swe_agent_url
          ORCHESTRATOR_URL     = local.sre_orchestrator_url
          GITHUB_REPO          = var.github_repository
          GROUP_WINDOW_S       = "1800"
          MAX_ALERT_AGE_S      = "3600"
          RESOLVE_DELAY_S      = "300"
        }
        content {
          name  = env.key
          value = env.value
        }
      }

      # Datadog モニターイベントのポーラ（datadog_gcp.tf）。var.datadog_enabled のときだけ、
      # サイトと datadog-mcp-* キーを 3 つ揃えて渡す（部分指定だと起動を拒否する）。
      dynamic "env" {
        for_each = { for name, value in local.datadog_env : name => value if var.datadog_enabled }
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = { for name, secret in local.datadog_key_env : name => secret if var.datadog_enabled }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }

  depends_on = [google_secret_manager_secret_iam_member.datadog]
}

# 調査・修正・解決。1 インスタンス 1 実行（サンドボックスはインスタンスの 2 CPU / 4 GiB を共有）。
# Cloud Run サンドボックスは Preview のため launch_stage BETA、gen2、deploy.sh では gcloud beta。
#
# sandboxes {} ブロックは書かない: sandbox_launcher を設定すると Cloud Run 側が sandboxes: {} を
# 付与するが、provider 8.9 は空ブロックを送らず読み戻しもしないため、書くと毎回差分になる。
#
# 旧構成の VPC egress（Langfuse VM 向け）は不要になったので外した。GitHub / Google API /
# sre-orchestrator へは直接到達する。
resource "google_cloud_run_v2_service" "sre_agent" {
  name                = "sre-agent"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"
  launch_stage        = "BETA"

  template {
    service_account                  = google_service_account.sa["sre-agent"].email
    execution_environment            = "EXECUTION_ENVIRONMENT_GEN2"
    timeout                          = "1800s"
    max_instance_request_concurrency = 1

    scaling {
      min_instance_count = 0
      max_instance_count = 3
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

      # sre_agent.config.Settings の各フィールド（既定値も明示）。
      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT    = var.project_id
          READER_SA_EMAIL         = google_service_account.sa["sre-reader"].email
          ORCHESTRATOR_URL        = local.sre_orchestrator_url
          AGENT_URL               = local.sre_agent_url
          TASKS_SA_EMAIL          = google_service_account.sa["sre-tasks"].email
          MODEL_MODE              = var.sre_model_mode
          GITHUB_REPO             = var.github_repository
          GITHUB_MCP_COMMAND      = "github-mcp-server"
          FIRESTORE_DATABASE      = "sre-state"
          SHOP_FIRESTORE_DATABASE = var.shop_firestore_database
          KNOWLEDGE_DATABASE      = local.sre_knowledge_database
          TASKS_QUEUE             = google_cloud_tasks_queue.sre_work.name
          REGION                  = var.region
          INVESTIGATION_TIMEOUT_S = "1500"
          FIX_TIMEOUT_S           = "1080"
          FIX_TEST_BUDGET_S       = "420"
          FIX_TEST_PROJECT_S      = "240"
          LEASE_SECONDS           = "120"
          WORKSPACE_ROOT          = "/workspace"
          SKILLS_DIR              = "/app/skills"
          REPLAY_HARNESS          = "/app/tools/replay.py"
          SHOP_VENV               = "/opt/shop-venv"
          AUTO_FIX_MIN_CONFIDENCE = "0.8"
          AUTO_FIX_MAX_PR_AGE_H   = "24"
          AUTO_FIX_REQUIRE_PR     = "false"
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

      # 読み取り専用の Datadog MCP サーバー（datadog_gcp.tf）。var.datadog_enabled のときだけ。
      dynamic "env" {
        for_each = { for name, value in local.datadog_env : name => value if var.datadog_enabled }
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = { for name, secret in local.datadog_key_env : name => secret if var.datadog_enabled }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }

  depends_on = [google_secret_manager_secret_iam_member.github, google_secret_manager_secret_iam_member.datadog]
}

# 唯一の GitHub 書き込み役（Issue、コメント、修正 PR）とナレッジの書き戻し。
# ingress "all" だが IAM 保護: sre-agent と sre-intake だけが呼べる。
resource "google_cloud_run_v2_service" "sre_orchestrator" {
  name                = "sre-orchestrator"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.sa["sre-orchestrator"].email
    timeout         = "300s"

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image = local.placeholder_image

      resources {
        cpu_idle          = true
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT = var.project_id
          GITHUB_REPO          = var.github_repository
          KNOWLEDGE_DATABASE   = local.sre_knowledge_database
          PR_BASE_BRANCH       = "main"
        }
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name = "GITHUB_WRITE_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.github["github-write-token"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }

  depends_on = [google_secret_manager_secret_iam_member.github]
}

resource "google_cloud_run_v2_service_iam_member" "sre_invoker" {
  for_each = local.sre_run_invokers

  name     = each.value.service
  location = var.region
  role     = "roles/run.invoker"
  member   = each.value.member
}

# sre-webhooks の公開（var.sre_webhooks_public）。false の間は GitHub から Webhook を配信できない。
resource "google_cloud_run_v2_service_iam_member" "sre_webhooks_public" {
  count = var.sre_webhooks_public ? 1 : 0

  name     = google_cloud_run_v2_service.sre_webhooks.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# アラート通知は push で sre-intake に届く。Pub/Sub のサービスエージェントが sre-push として
# OIDC トークンに署名し（Token Creator 付与は sre.tf）、audience は sre-intake の決定的 URL。
resource "google_pubsub_subscription" "sre_alerts_intake" {
  name  = "sre-alerts-intake"
  topic = google_pubsub_topic.sre_alerts.id

  ack_deadline_seconds       = 30
  message_retention_duration = "86400s"

  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "300s"
  }

  expiration_policy {
    ttl = ""
  }

  push_config {
    push_endpoint = "${local.sre_intake_url}/alerts/pubsub"

    oidc_token {
      service_account_email = google_service_account.sa["sre-push"].email
      audience              = local.sre_intake_url
    }
  }

  depends_on = [google_service_account_iam_member.sre_push_token_creator, google_cloud_run_v2_service_iam_member.sre_invoker]
}
