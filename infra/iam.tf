# サービスアカウントとプロジェクトレベルのロール。
# サービス単位の roles/run.invoker は run.tf / sre_run.tf、Firestore・Spanner・Secret の
# 細粒度の権限は sre.tf / knowledge.tf / datadog_gcp.tf にある。

locals {
  # Cymbal Store の Cloud Run サービスはそれぞれ同名のアカウントで動く。
  shop_runtime_accounts = ["shop-web", "shop-api", "shop-worker"]

  project_roles = {
    # Cymbal Store
    "shop-web"    = ["roles/logging.logWriter"]
    "shop-api"    = ["roles/datastore.user", "roles/cloudtasks.enqueuer", "roles/logging.logWriter"]
    "shop-worker" = ["roles/datastore.user", "roles/logging.logWriter"]
    # shop-tasks は Cloud Tasks が shop-worker を呼ぶときの OIDC 身元。ロールは不要
    # （run.invoker は run.tf、actAs は下の api_acts_as_tasks）。

    # GitHub Actions のデプロイ身元（wif.tf）
    "gha-deployer" = ["roles/run.developer", "roles/artifactregistry.writer"]

    # SRE Agent（sre.tf）。sre-reader は MCP サーバーの読み取り専用身元。
    # sre-intake / sre-agent の Firestore 権限は sre.tf で sre-state DB に限定している。
    "sre-webhooks"     = ["roles/logging.logWriter"]
    "sre-intake"       = ["roles/logging.logWriter", "roles/cloudtasks.enqueuer"]
    "sre-agent"        = ["roles/logging.logWriter", "roles/aiplatform.user", "roles/run.viewer", "roles/cloudtasks.enqueuer"]
    "swe-agent"        = ["roles/logging.logWriter", "roles/aiplatform.user"]
    "sre-orchestrator" = ["roles/logging.logWriter"]
    "sre-reader"       = ["roles/mcp.toolUser", "roles/logging.viewer", "roles/monitoring.viewer", "roles/cloudtrace.user", "roles/datastore.viewer"]

    # Datadog（datadog_gcp.tf、オプション）。Datadog の GCP クローラが datadog-integration を
    # 借用してメトリクスとリソースを読む。
    "datadog-integration" = ["roles/compute.viewer", "roles/monitoring.viewer", "roles/cloudasset.viewer", "roles/browser"]
  }
}

resource "google_service_account" "sa" {
  for_each = toset(concat(local.shop_runtime_accounts, [
    "shop-tasks", "gha-deployer",
    "sre-webhooks", "sre-intake", "sre-agent", "swe-agent", "sre-orchestrator", "sre-reader", "sre-tasks", "sre-push",
    # Datadog: 連携の身元と、sre-intake の POST /datadog/poll を呼ぶ Cloud Scheduler の OIDC 身元
    "datadog-integration", "sre-scheduler",
  ]))
  account_id = each.key

  depends_on = [google_project_service.apis]
}

resource "google_project_iam_member" "project_roles" {
  for_each = merge([
    for sa, roles in local.project_roles : {
      for role in roles : "${sa} ${role}" => { sa = sa, role = role }
    }
  ]...)

  project = var.project_id
  role    = each.value.role
  member  = google_service_account.sa[each.value.sa].member
}

# shop-api は shop-tasks として OIDC トークンを発行するタスクをエンキューする。
resource "google_service_account_iam_member" "api_acts_as_tasks" {
  service_account_id = google_service_account.sa["shop-tasks"].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.sa["shop-api"].member
}

# gha-deployer は各ランタイムアカウントで動くリビジョンをデプロイする。
resource "google_service_account_iam_member" "deployer_acts_as_runtime" {
  for_each = toset(local.shop_runtime_accounts)

  service_account_id = google_service_account.sa[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.sa["gha-deployer"].member
}
