# Datadog, the GCP side: nothing here needs a Datadog account. Everything that needs a
# Datadog org (the GCP integration, monitors and SLOs) is in infra/datadog, applied
# by hand. The datadog-integration and sre-scheduler accounts are in iam.tf, the
# DATADOG_* env of sre-intake and sre-agent in sre_run.tf (both behind
# var.datadog_enabled).
#
# sre-webhooks stays private, so Datadog cannot push alerts to it. Instead, Cloud
# Scheduler calls sre-intake's POST /datadog/poll every minute, and the poller reads
# the monitors' alert events with the datadog-mcp-* keys.

locals {
  # The operator adds every version by hand. datadog-api-key and datadog-app-key
  # hold the operator's keys for infra/datadog runs, and only the operator reads
  # them. datadog-mcp-api-key and datadog-mcp-app-key hold the services' keys. The
  # application key is a personal access token, which cannot create application
  # keys, so infra/datadog cannot mint a separate read-only key: the SRE Agent stays
  # read-only through its Datadog tool allowlist and omit list.
  datadog_secrets = ["datadog-api-key", "datadog-app-key", "datadog-mcp-api-key", "datadog-mcp-app-key"]

  # The services' keys' readers: sre-intake's poller and sre-agent's Datadog MCP
  # server. No identity is granted on the operator's keys.
  datadog_key_readers = ["sre-intake", "sre-agent"]

  # The env of both readers when var.datadog_enabled; the apps refuse to start with
  # only some of the three, so they come together or not at all.
  datadog_env = {
    DATADOG_SITE = var.datadog_site
  }
  datadog_key_env = {
    DATADOG_API_KEY = google_secret_manager_secret.datadog["datadog-mcp-api-key"].secret_id
    DATADOG_APP_KEY = google_secret_manager_secret.datadog["datadog-mcp-app-key"].secret_id
  }
}

# Containers only: no key value ever enters Terraform's main root.
resource "google_secret_manager_secret" "datadog" {
  for_each = toset(local.datadog_secrets)

  secret_id = each.key

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  depends_on = [google_project_service.apis]
}

# Each reader gets both datadog-mcp-* keys. Keyed "<secret> <account>".
resource "google_secret_manager_secret_iam_member" "datadog" {
  for_each = {
    for pair in setproduct(["datadog-mcp-api-key", "datadog-mcp-app-key"], local.datadog_key_readers) :
    "${pair[0]} ${pair[1]}" => { secret = pair[0], account = pair[1] }
  }

  secret_id = google_secret_manager_secret.datadog[each.value.secret].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.sa[each.value.account].member
}

# Datadog monitor alerts reach sre-intake through this poll, at most a minute after
# Datadog records them. Cloud Scheduler in the same project counts as internal
# traffic, so the internal-only sre-intake admits it; the OIDC token is minted as
# sre-scheduler, whose only grant is roles/run.invoker on sre-intake (sre_run.tf),
# with sre-intake's deterministic URL as the audience. With var.datadog_enabled off
# the poll answers 204.
resource "google_cloud_scheduler_job" "datadog_poll" {
  # 無効時はジョブを作らない（毎分の呼び出しで sre-intake がコールドスタートし続けるのを防ぐ）。
  count = var.datadog_enabled ? 1 : 0

  name      = "sre-intake-datadog-poll"
  region    = var.region
  schedule  = "* * * * *"
  time_zone = "Asia/Tokyo"

  # No retries (the API default; an explicit retry_config { retry_count = 0 } is
  # dropped by the API and would show as a change on every plan): the next poll, a
  # minute later, reads the same events again and skips the ones an earlier poll
  # recorded.

  http_target {
    http_method = "POST"
    uri         = "${local.sre_intake_url}/datadog/poll"

    oidc_token {
      service_account_email = google_service_account.sa["sre-scheduler"].email
      audience              = local.sre_intake_url
    }
  }

  depends_on = [google_cloud_run_v2_service_iam_member.sre_invoker]
}
