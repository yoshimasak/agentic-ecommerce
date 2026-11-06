# 可用性 SLO（目標 99 %、5xx 応答を bad とみなす）。Datadog の最短窓である 7 日。
resource "datadog_service_level_objective" "availability" {
  for_each = toset(["shop-web", "shop-api", "shop-worker"])

  name        = "${each.key}-availability"
  type        = "metric"
  description = "${each.key} の可用性: 5xx 以外の応答の割合。Cloud Monitoring の SLO availability と同じ定義です。"

  query {
    numerator   = "sum:gcp.run.request_count{service_name:${each.key},!response_code_class:5xx}.as_count()"
    denominator = "sum:gcp.run.request_count{service_name:${each.key}}.as_count()"
  }

  thresholds {
    timeframe = "7d"
    target    = 99
  }

  timeframe        = "7d"
  target_threshold = 99

  tags = ["system:cymbal-shop", "service_name:${each.key}", "slo:availability"]
}
