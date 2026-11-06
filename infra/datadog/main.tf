# Everything that needs a Datadog org: the GCP integration, the monitors and the
# SLOs. This root is applied by hand and never from CI, so no other root's plan
# ever needs Datadog credentials. Run Terraform here without
# GOOGLE_CLOUD_QUOTA_PROJECT, as in the main root.
#
# No monitor notifies anyone: sre-webhooks stays private, so Datadog cannot push
# to it. sre-intake polls the monitors' alert events instead and builds each
# sre-datadog-v1 payload from the routing tags in monitors.tf.
#
# The keys that sre-intake's poller and the SRE Agent read (datadog-mcp-api-key and
# datadog-mcp-app-key) are not managed here. The org's application key is a
# personal access token, which cannot create application keys, so the operator
# adds both secret versions by hand.

terraform {
  required_version = ">= 1.11"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.9.0"
    }
    # 4.28.0 came out after the 4.27.0 schemas this root was checked against.
    datadog = {
      source  = "DataDog/datadog"
      version = "~> 4.27.0"
    }
  }

  backend "gcs" {
    bucket = "agentic-sre-513111-tfstate"
    prefix = "datadog"
  }
}

provider "google" {
  project = "agentic-sre-513111"
  region  = "asia-northeast1"
}

# The keys come only from env, never from files or state: DD_API_KEY is the org API
# key in datadog-api-key, and DD_APP_KEY the personal access token (ddpat_...) in
# datadog-app-key, which Datadog accepts in the DD-APPLICATION-KEY header.
provider "datadog" {
  api_url = "https://api.${var.datadog_site}/"
}
