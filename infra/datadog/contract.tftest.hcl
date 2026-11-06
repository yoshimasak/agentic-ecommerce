# sre-intake のモニターイベントポーラーとの契約をオフラインで検査する。
# モックプロバイダにより認証も API 呼び出しも不要。
#   terraform -chdir=infra/datadog init -backend=false -input=false
#   terraform -chdir=infra/datadog test
#
# モニターのアサーションは属性名を個別に書く（datadog_monitor.cymbal_shop["<key>"].x）。
# datadog_monitor オブジェクト全体を参照したアサーションが失敗すると、非推奨属性
# new_host_delay / restricted_roles のマークをシリアライズできず Terraform 1.15 がクラッシュする。

mock_provider "datadog" {}
mock_provider "google" {}

run "monitors_carry_routing_tags_and_notify_nobody" {
  command = plan

  assert {
    condition = datadog_monitor.cymbal_shop["http-5xx"].tags == toset([
      "system:cymbal-shop", "signal:http_5xx", "policy:cymbal-shop-http-5xx", "severity:ERROR", "resource_type:cloud_run_revision",
    ])
    error_message = "cymbal-shop-http-5xx does not carry the poller's routing tags."
  }

  assert {
    condition = datadog_monitor.cymbal_shop["duplicate-charge"].tags == toset([
      "system:cymbal-shop", "signal:duplicate_charge", "policy:cymbal-shop-duplicate-charge", "severity:CRITICAL", "resource_type:cloud_run_revision",
    ])
    error_message = "cymbal-shop-duplicate-charge does not carry the poller's routing tags."
  }

  assert {
    condition = datadog_monitor.cymbal_shop["loyalty-points-zero"].tags == toset([
      "system:cymbal-shop", "signal:loyalty_points_zero", "policy:cymbal-shop-loyalty-points-zero", "severity:WARNING", "resource_type:cloud_run_revision",
    ])
    error_message = "cymbal-shop-loyalty-points-zero does not carry the poller's routing tags."
  }

  assert {
    condition = datadog_monitor.cymbal_shop["tasks-retry"].tags == toset([
      "system:cymbal-shop", "signal:payment_latency", "policy:cymbal-shop-tasks-retry", "severity:WARNING", "resource_type:cloud_tasks_queue",
    ])
    error_message = "cymbal-shop-tasks-retry does not carry the poller's routing tags."
  }

  assert {
    condition = !anytrue([
      strcontains(datadog_monitor.cymbal_shop["http-5xx"].message, "@"),
      strcontains(datadog_monitor.cymbal_shop["duplicate-charge"].message, "@"),
      strcontains(datadog_monitor.cymbal_shop["loyalty-points-zero"].message, "@"),
      strcontains(datadog_monitor.cymbal_shop["tasks-retry"].message, "@"),
    ])
    error_message = "A monitor message carries a notification handle, but no monitor notifies anyone."
  }
}

run "monitors_share_the_common_settings" {
  command = plan

  assert {
    condition = alltrue([
      for key in ["http-5xx", "duplicate-charge", "loyalty-points-zero", "tasks-retry"] : (
        datadog_monitor.cymbal_shop[key].type == "metric alert" &&
        datadog_monitor.cymbal_shop[key].evaluation_delay == 900 &&
        datadog_monitor.cymbal_shop[key].require_full_window == false &&
        datadog_monitor.cymbal_shop[key].on_missing_data == "resolve" &&
        datadog_monitor.cymbal_shop[key].timeout_h == null &&
        datadog_monitor.cymbal_shop[key].include_tags == true
      )
    ])
    error_message = "A monitor lacks the shared monitor settings."
  }

  assert {
    condition = (
      datadog_monitor.cymbal_shop["duplicate-charge"].priority == "1" &&
      datadog_monitor.cymbal_shop["http-5xx"].priority == "2" &&
      datadog_monitor.cymbal_shop["loyalty-points-zero"].priority == "3" &&
      datadog_monitor.cymbal_shop["tasks-retry"].priority == "3"
    )
    error_message = "Monitor priorities differ from the alerting policy severities."
  }
}

run "slos_mirror_cloud_monitoring_availability" {
  command = plan

  assert {
    condition = toset([for s in datadog_service_level_objective.availability : s.name]) == toset([
      "shop-web-availability", "shop-api-availability", "shop-worker-availability",
    ])
    error_message = "The SLO names differ from shop-<svc>-availability."
  }

  assert {
    condition = alltrue([
      for s in datadog_service_level_objective.availability :
      s.type == "metric" && s.timeframe == "7d" && s.target_threshold == 99 && contains(s.tags, "system:cymbal-shop")
    ])
    error_message = "An SLO is not a 7-day, 99 % metric SLO tagged system:cymbal-shop."
  }
}

run "rejects_a_site_without_an_mcp_endpoint" {
  command = plan

  variables {
    datadog_site = "datadoghq.jp"
  }

  expect_failures = [var.datadog_site]
}
