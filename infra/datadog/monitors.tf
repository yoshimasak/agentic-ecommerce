# Cloud Monitoring のアラートポリシー（infra/alerting.tf）を Datadog のメトリックモニターとして
# 複製したもの（任意構成）。意図的な差分:
#   - GCP クローラは 5 分おきに走り 7〜8 分の遅延があるため、10 分窓 + evaluation_delay = 900
#   - しきい値は窓に合わせて拡大（5xx は x10、リトライ系は x2）
#   - 5xx / 二重決済 / リトライの系列はフォルト実行中にしか存在しないので、データ欠損で自動解決
#
# どのモニターも通知先を持たない（メッセージに @ ハンドル無し）。状態遷移ごとにモニターイベントが
# 生成され、sre-intake のポーラーが system:cymbal-shop タグ付きモニターのイベントを読み、
# sre-datadog-v1 ペイロードのルーティング項目（system / signal / policy / severity / resource_type）を
# モニターのタグから取る。
locals {
  monitors = {
    "http-5xx" = {
      name          = "cymbal-shop-http-5xx"
      signal        = "http_5xx"
      severity      = "ERROR"
      priority      = 2
      resource_type = "cloud_run_revision"
      query         = "sum(last_10m):sum:gcp.run.request_count{service_name:shop-*,response_code_class:5xx} by {service_name}.as_count() > 50"
      critical      = 50
      message_ja    = "[Cymbal Store] 5xx エラー増加（Datadog）。service_name タグでサービスを確認してください。"
    }
    "duplicate-charge" = {
      name          = "cymbal-shop-duplicate-charge"
      signal        = "duplicate_charge"
      severity      = "CRITICAL"
      priority      = 1
      resource_type = "cloud_run_revision"
      query         = "sum(last_10m):sum:gcp.logging.user.duplicate_charge_detected{service_name:shop-*} by {service_name}.as_count() > 0"
      critical      = 0
      message_ja    = "[Cymbal Store] 二重決済を検知（Datadog）。order_id と charge_count を構造化ログで確認してください。"
    }
    "loyalty-points-zero" = {
      name          = "cymbal-shop-loyalty-points-zero"
      signal        = "loyalty_points_zero"
      severity      = "WARNING"
      priority      = 3
      resource_type = "cloud_run_revision"
      query         = "sum(last_10m):sum:gcp.logging.user.order_accepted_zero_points{service_name:shop-api} by {service_name}.as_count() > 4"
      critical      = 4
      message_ja    = "[Cymbal Store] VIP 会員の獲得ポイント 0 の注文が増加（Datadog）。shop-api の order_accepted ログを確認してください。"
    }
    "tasks-retry" = {
      name          = "cymbal-shop-tasks-retry"
      signal        = "payment_latency"
      severity      = "WARNING"
      priority      = 3
      resource_type = "cloud_tasks_queue"
      query         = "sum(last_10m):sum:gcp.cloudtasks.queue.task_attempt_count{queue_id:payments,!response_code:ok} by {queue_id}.as_count() > 6"
      critical      = 6
      message_ja    = "[Cymbal Store] 決済キュー payments のリトライ増加（Datadog）。shop-worker の遅延を確認してください。"
    }
  }
}

resource "datadog_monitor" "cymbal_shop" {
  for_each = local.monitors

  name     = each.value.name
  type     = "metric alert"
  query    = each.value.query
  message  = each.value.message_ja
  priority = each.value.priority

  # ポーラーのルーティング契約。severity 以外は小文字。
  tags = [
    "system:cymbal-shop",
    "signal:${each.value.signal}",
    "policy:${each.value.name}",
    "severity:${each.value.severity}",
    "resource_type:${each.value.resource_type}",
  ]

  monitor_thresholds {
    critical = each.value.critical
  }

  evaluation_delay    = 900
  require_full_window = false
  # プロバイダは on_missing_data と旧 no-data オプションの併用を拒否し、API は
  # on_missing_data = "resolve" と非ゼロの timeout_h の併用を拒否するため、自動解決の保険は無い。
  on_missing_data = "resolve"
  include_tags    = true
}
