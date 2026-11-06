# ログベース指標、カスタムサービス、SLO（Cymbal Store）。アラートポリシーは alerting.tf。
# shop の各サービスは shop_common.logging により 1 行 JSON を stdout に出すため、
# jsonPayload.message / jsonPayload.<extra> でフィルタできる。

# ---------------------------------------------------------------------------
# ログベース指標
# ---------------------------------------------------------------------------

# 二重決済（Scenario 2）。shop-worker（決済時）と shop-api（/internal/complete 受信時）の両方が出す。
resource "google_logging_metric" "duplicate_charge_detected" {
  name    = "duplicate_charge_detected"
  project = var.project_id

  filter = <<-EOT
    resource.type="cloud_run_revision" AND
    (resource.labels.service_name="shop-api" OR resource.labels.service_name="shop-worker") AND
    jsonPayload.message="duplicate_charge_detected"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"

    labels {
      key         = "charge_count"
      value_type  = "STRING"
      description = "同一注文に対する課金回数"
    }
  }

  label_extractors = {
    "charge_count" = "EXTRACT(jsonPayload.charge_count)"
  }
}

# VIP 会員の注文が獲得ポイント 0 で受理された（Scenario 3、サイレントバグ）。
# shop-api の order_accepted ログは extra に member_tier を含む。
resource "google_logging_metric" "order_accepted_zero_points" {
  name    = "order_accepted_zero_points"
  project = var.project_id

  filter = <<-EOT
    resource.type="cloud_run_revision" AND
    resource.labels.service_name="shop-api" AND
    jsonPayload.message="order_accepted" AND
    jsonPayload.earned_points=0 AND
    jsonPayload.member_tier="vip"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"

    labels {
      key         = "coupon_code"
      value_type  = "STRING"
      description = "注文に適用されたクーポンコード"
    }
  }

  label_extractors = {
    "coupon_code" = "EXTRACT(jsonPayload.coupon_code)"
  }
}

# 価格計算の例外（Scenario 1）。5xx アラートの裏付けとして Issue に貼る用途。
resource "google_logging_metric" "pricing_calculation_failed" {
  name    = "pricing_calculation_failed"
  project = var.project_id

  filter = <<-EOT
    resource.type="cloud_run_revision" AND
    resource.labels.service_name="shop-api" AND
    jsonPayload.message=~"^pricing_calculation_failed"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

# 決済タスクのエンキュー失敗（Cloud Tasks 側の障害切り分け用）。
resource "google_logging_metric" "payment_task_enqueue_failed" {
  name    = "payment_task_enqueue_failed"
  project = var.project_id

  filter = <<-EOT
    resource.type="cloud_run_revision" AND
    resource.labels.service_name="shop-api" AND
    jsonPayload.message="payment_task_enqueue_failed"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

# ---------------------------------------------------------------------------
# カスタムサービスと可用性 SLO
# ---------------------------------------------------------------------------

locals {
  slo_services = toset(["shop-web", "shop-api", "shop-worker"])
}

resource "google_monitoring_custom_service" "shop" {
  for_each = local.slo_services

  project      = var.project_id
  service_id   = each.key
  display_name = each.key
}

resource "google_monitoring_slo" "availability" {
  for_each = local.slo_services

  service      = google_monitoring_custom_service.shop[each.key].service_id
  slo_id       = "availability"
  display_name = "99% availability over 1 day"

  goal                = 0.99
  rolling_period_days = 1

  request_based_sli {
    good_total_ratio {
      total_service_filter = <<-EOT
        metric.type="run.googleapis.com/request_count"
        resource.type="cloud_run_revision"
        resource.labels.service_name="${each.key}"
      EOT

      bad_service_filter = <<-EOT
        metric.type="run.googleapis.com/request_count"
        resource.type="cloud_run_revision"
        resource.labels.service_name="${each.key}"
        metric.labels.response_code_class="5xx"
      EOT
    }
  }
}
