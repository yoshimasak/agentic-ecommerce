output "project_number" {
  description = "プロジェクト番号（決定的な run.app URL の一部）。"
  value       = data.google_project.current.number
}

output "wif_provider" {
  description = "GitHub OIDC プロバイダの完全なリソース名（google-github-actions/auth の workload_identity_provider）。"
  value       = google_iam_workload_identity_pool_provider.github_oidc.name
}

output "deployer_sa" {
  description = "GitHub Actions がデプロイ時に借用するサービスアカウント。"
  value       = google_service_account.sa["gha-deployer"].email
}

output "shop_services" {
  description = "Cymbal Store の各 Cloud Run サービスの決定的な run.app URL（サービス同士の呼び出しと ID トークンの audience に使う）。"
  value = {
    (google_cloud_run_v2_service.web.name)    = local.web_url
    (google_cloud_run_v2_service.api.name)    = local.api_url
    (google_cloud_run_v2_service.worker.name) = local.worker_url
  }
}

output "shop_web_url" {
  description = "ブラウザで開く Cymbal Store の URL（shop_web_public = false の場合は gcloud run services proxy 経由）。"
  value       = local.web_url
}

output "shop_firestore_database" {
  description = "Cymbal Store が使う Firestore データベース名。"
  value       = google_firestore_database.db[var.shop_firestore_database].name
}

output "payments_queue" {
  description = "決済タスクの Cloud Tasks キュー。"
  value       = google_cloud_tasks_queue.payments.id
}

output "knowledge_instance" {
  description = "CodeDoc グラフを載せる Spanner インスタンス（名前 / 種別 / PU）。"
  value = {
    name             = google_spanner_instance.knowledge.name
    instance_type    = var.spanner_instance_type
    processing_units = local.spanner_is_free ? null : var.spanner_processing_units
  }
}

output "knowledge_database" {
  description = "ナレッジグラフを保持する Spanner データベース。"
  value       = local.sre_knowledge_database
}

output "knowledge_test_database" {
  description = "ナレッジグラフの統合テスト用の使い捨て Spanner データベース。"
  value       = "projects/${var.project_id}/instances/${google_spanner_instance.knowledge.name}/databases/${google_spanner_database.graph[local.knowledge_graph_test_database].name}"
}

output "codedoc_indexer_sa" {
  description = "再インデックスのワークフローがナレッジグラフを書くために借用するサービスアカウント。"
  value       = google_service_account.codedoc_indexer.email
}

output "knowledge_image_repo" {
  description = "codedoc インデクサイメージ用の Artifact Registry リポジトリ。"
  value       = google_artifact_registry_repository.knowledge.registry_uri
}

output "shop_image_repo" {
  description = "Cymbal Store のイメージ用の Artifact Registry リポジトリ。"
  value       = google_artifact_registry_repository.shop.registry_uri
}

output "alert_topic" {
  description = "アラート通知の Pub/Sub トピック。"
  value       = google_pubsub_topic.sre_alerts.id
}

output "alert_channel" {
  description = "アラート用の Monitoring 通知チャネル。"
  value       = google_monitoring_notification_channel.sre_alerts.id
}

output "sre_webhook_url" {
  description = "GitHub Webhook の Payload URL（sre-webhooks の決定的 URL + /github）。"
  value       = "${local.sre_webhooks_url}/github"
}

output "sre_webhook_secret_name" {
  description = "GitHub Webhook シークレットを保持する Secret Manager のシークレット。"
  value       = google_secret_manager_secret.github["github-webhook-secret"].secret_id
}

output "sre_services" {
  description = "SRE / SWE Agent の各 Cloud Run サービスの決定的な run.app URL。"
  value = {
    (google_cloud_run_v2_service.sre_webhooks.name)     = local.sre_webhooks_url
    (google_cloud_run_v2_service.sre_intake.name)       = local.sre_intake_url
    (google_cloud_run_v2_service.sre_agent.name)        = local.sre_agent_url
    (google_cloud_run_v2_service.swe_agent.name)        = local.swe_agent_url
    (google_cloud_run_v2_service.sre_orchestrator.name) = local.sre_orchestrator_url
  }
}

output "swe_agent_url" {
  description = "SWE Agent の Cloud Run サービスの決定的な run.app URL。"
  value       = local.swe_agent_url
}

output "datadog_integration_sa" {
  description = "Datadog の GCP 連携が借用するサービスアカウント（infra/datadog の datadog_integration_gcp_sts の client_email）。"
  value       = google_service_account.sa["datadog-integration"].email
}

output "datadog_poll_job" {
  description = "sre-intake の POST /datadog/poll を毎分呼ぶ Cloud Scheduler ジョブ（datadog_enabled = false のときは null）。"
  value       = var.datadog_enabled ? google_cloud_scheduler_job.datadog_poll[0].id : null
}
