# Datadog's GCP crawler impersonates datadog-integration (a main-root account with
# no key) through Datadog's per-org delegate account.
resource "datadog_integration_gcp_sts" "agentic_sre" {
  client_email = "datadog-integration@agentic-sre-513111.iam.gserviceaccount.com"

  is_cspm_enabled                       = false
  is_security_command_center_enabled    = false
  resource_collection_enabled           = false
  is_resource_change_collection_enabled = false

  # Datadog bills every GCE instance the integration picks up as a host. No
  # instance carries this label, so the integration bills no hosts.
  monitored_resource_configs = [
    {
      type    = "gce_instance"
      filters = ["datadog:monitored"]
    },
  ]
}

# Additive (_iam_member), so it never fights the main root over the account's policy.
resource "google_service_account_iam_member" "datadog_token_creator" {
  service_account_id = "projects/agentic-sre-513111/serviceAccounts/datadog-integration@agentic-sre-513111.iam.gserviceaccount.com"
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${datadog_integration_gcp_sts.agentic_sre.delegate_account_email}"
}
