# Cymbal Store の決済キュー。shop-api が注文受付時にエンキューし、shop-worker の /invoke に
# OIDC 付き HTTP タスクとして配信される。Scenario 2（二重決済）は、ワーカーが 15 秒の dispatch
# deadline を超えたときに Cloud Tasks が再配信することで再現されるため、バックオフは短く保つ。
# SRE Agent 側のキュー（sre-work / sre-resolve）は sre.tf にある。
resource "google_cloud_tasks_queue" "payments" {
  name     = "payments"
  location = var.region

  rate_limits {
    max_dispatches_per_second = 50
  }

  retry_config {
    max_attempts = 5
    min_backoff  = "1s"
    max_backoff  = "10s"
  }

  depends_on = [google_project_service.apis]
}
