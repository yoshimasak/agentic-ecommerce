# アラート経路: Cloud Monitoring → Pub/Sub トピック sre-alerts → push → sre-intake。
# ポリシーの user_labels { system = "cymbal-shop", signal = ... } を sre-intake がシナリオの
# 振り分けに使う。ログベース指標は monitoring.tf。

resource "google_pubsub_topic" "sre_alerts" {
  name    = "sre-alerts"
  project = var.project_id

  message_storage_policy {
    allowed_persistence_regions = [var.region]
  }

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_notification_channel" "sre_alerts" {
  project      = var.project_id
  display_name = "sre-alerts"
  type         = "pubsub"

  labels = {
    topic = google_pubsub_topic.sre_alerts.id
  }
}

# Monitoring の通知サービスエージェントがトピックに publish できるようにする。
resource "google_pubsub_topic_iam_member" "monitoring_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.sre_alerts.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"

  depends_on = [google_monitoring_notification_channel.sre_alerts]
}

# デバッグ用のタップ（pull）サブスクリプション。アラートの生ペイロードを確認するときに使う。
resource "google_pubsub_subscription" "sre_alerts_tap" {
  name    = "sre-alerts-tap"
  project = var.project_id
  topic   = google_pubsub_topic.sre_alerts.name

  ack_deadline_seconds       = 60
  message_retention_duration = "86400s"

  expiration_policy {
    ttl = ""
  }
}

# ---------------------------------------------------------------------------
# アラートポリシー（Cymbal Store）
# ---------------------------------------------------------------------------

# Scenario 1（クーポン計算の回帰）: shop-api の 5xx 増加。
resource "google_monitoring_alert_policy" "http_5xx" {
  project      = var.project_id
  display_name = "cymbal-shop-http-5xx"
  combiner     = "OR"
  severity     = "ERROR"

  notification_channels = [google_monitoring_notification_channel.sre_alerts.id]

  alert_strategy {
    auto_close = "1800s"
  }

  user_labels = {
    system = "cymbal-shop"
    signal = "http_5xx"
  }

  documentation {
    subject   = "[Cymbal Store] 5xx エラー増加"
    mime_type = "text/markdown"
    content   = "service_name ラベルで shop-api / shop-worker のどちらかを確認し、直近のデプロイ（commit-sha ラベル）と Cloud Logging の pricing_calculation_failed などのスタックトレースを突き合わせてください。"
  }

  conditions {
    display_name = "5xx errors > 5 / min"

    condition_threshold {
      filter          = <<-EOT
        metric.type="run.googleapis.com/request_count" AND
        resource.type="cloud_run_revision" AND
        resource.labels.service_name=one_of("shop-api","shop-worker") AND
        metric.labels.response_code_class="5xx"
      EOT
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }
    }
  }
}

# Scenario 2（決済ゲートウェイの遅延 → Cloud Tasks 再配信 → 二重決済）: shop-worker の p95 遅延。
resource "google_monitoring_alert_policy" "payment_latency" {
  project      = var.project_id
  display_name = "cymbal-shop-payment-latency"
  combiner     = "OR"
  severity     = "WARNING"

  notification_channels = [google_monitoring_notification_channel.sre_alerts.id]

  alert_strategy {
    auto_close = "1800s"
  }

  user_labels = {
    system = "cymbal-shop"
    signal = "payment_latency"
  }

  documentation {
    subject   = "[Cymbal Store] 決済処理の遅延（p95 > 10 秒）"
    mime_type = "text/markdown"
    content   = "shop-worker の /invoke が Cloud Tasks の dispatch deadline（15 秒）に近づいています。再配信による二重決済（duplicate_charge_detected）が併発していないか確認してください。"
  }

  conditions {
    display_name = "shop-worker p95 latency > 10s"

    condition_threshold {
      filter          = <<-EOT
        metric.type="run.googleapis.com/request_latencies" AND
        resource.type="cloud_run_revision" AND
        resource.labels.service_name="shop-worker"
      EOT
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 10000 # ms

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_PERCENTILE_95"
        group_by_fields      = ["resource.label.service_name"]
      }
    }
  }
}

# Scenario 2（二重決済の検出）: ログベース指標 duplicate_charge_detected が 1 件でも出たら発報。
resource "google_monitoring_alert_policy" "duplicate_charge" {
  project      = var.project_id
  display_name = "cymbal-shop-duplicate-charge"
  combiner     = "OR"
  severity     = "CRITICAL"

  notification_channels = [google_monitoring_notification_channel.sre_alerts.id]

  alert_strategy {
    auto_close = "1800s"
  }

  user_labels = {
    system = "cymbal-shop"
    signal = "duplicate_charge"
  }

  documentation {
    subject   = "[Cymbal Store] 二重決済を検出"
    mime_type = "text/markdown"
    content   = "同一注文に対して charge_count > 1 が記録されました。shop-worker のべき等性クレーム（payment_claims）が機能しているか、step_path に claim_skipped が含まれていないか確認してください。"
  }

  conditions {
    display_name = "duplicate_charge_detected > 0"

    condition_threshold {
      filter          = <<-EOT
        metric.type="logging.googleapis.com/user/${google_logging_metric.duplicate_charge_detected.name}" AND
        resource.type="cloud_run_revision"
      EOT
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }
    }
  }

  depends_on = [google_logging_metric.duplicate_charge_detected]
}

# Scenario 3（サイレントなロイヤルティバグ）: VIP 会員の注文が獲得ポイント 0 で受理された。
# shop-api の order_accepted ログには member_tier が含まれないため、log_context の customer_id
# （デモの VIP 顧客 cust-tanaka-vip）で代替している（monitoring.tf 参照）。
resource "google_monitoring_alert_policy" "loyalty_points_zero" {
  project      = var.project_id
  display_name = "cymbal-shop-loyalty-points-zero"
  combiner     = "OR"
  severity     = "WARNING"

  notification_channels = [google_monitoring_notification_channel.sre_alerts.id]

  alert_strategy {
    auto_close = "1800s"
  }

  user_labels = {
    system = "cymbal-shop"
    signal = "loyalty_points_zero"
  }

  documentation {
    subject   = "[Cymbal Store] VIP 会員の獲得ポイントが 0 の注文"
    mime_type = "text/markdown"
    content   = "エラーログは出ていません。shop-api の pricing（ポイント計算）で VIP 倍率が適用されていない可能性があります。order_accepted ログの earned_points と coupon_code を確認してください。"
  }

  conditions {
    display_name = "order_accepted_zero_points > 2 / 5min"

    condition_threshold {
      filter          = <<-EOT
        metric.type="logging.googleapis.com/user/${google_logging_metric.order_accepted_zero_points.name}" AND
        resource.type="cloud_run_revision"
      EOT
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 2

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }
    }
  }

  depends_on = [google_logging_metric.order_accepted_zero_points]
}

# 共通: Cloud Tasks の payments キューで配信失敗（再配信）が増えた。
resource "google_monitoring_alert_policy" "tasks_retry" {
  project      = var.project_id
  display_name = "cymbal-shop-tasks-retry"
  combiner     = "OR"
  severity     = "WARNING"

  notification_channels = [google_monitoring_notification_channel.sre_alerts.id]

  alert_strategy {
    auto_close = "1800s"
  }

  user_labels = {
    system = "cymbal-shop"
    signal = "tasks_retry"
  }

  documentation {
    subject   = "[Cymbal Store] 決済タスクの再配信が増加"
    mime_type = "text/markdown"
    content   = "queue_id=payments の配信失敗が増えています。shop-worker の 5xx / タイムアウトを確認してください。"
  }

  conditions {
    display_name = "payments retry > 3 / 5min"

    condition_threshold {
      filter          = <<-EOT
        metric.type="cloudtasks.googleapis.com/queue/task_attempt_count" AND
        resource.type="cloud_tasks_queue" AND
        resource.labels.queue_id="${google_cloud_tasks_queue.payments.name}" AND
        metric.labels.response_code!="ok"
      EOT
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 3

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.queue_id"]
      }
    }
  }
}
