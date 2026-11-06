output "delegate_account_email" {
  description = "Datadog の STS 委任アカウント（datadog-integration に Token Creator を持つ）。"
  value       = datadog_integration_gcp_sts.agentic_sre.delegate_account_email
}

output "monitor_ids" {
  description = "モニターキーごとの Datadog モニター ID。"
  value       = { for key, monitor in datadog_monitor.cymbal_shop : key => monitor.id }
}

output "slo_ids" {
  description = "Cymbal Store サービスごとの Datadog SLO ID。"
  value       = { for svc, slo in datadog_service_level_objective.availability : svc => slo.id }
}
