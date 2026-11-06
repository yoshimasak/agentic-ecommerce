# 有効化する API。discoveryengine（Vertex AI Search）は旧 SAKURA 専用だったので外した。
# compute は Direct VPC egress 用の VPC / サブネット（network.tf）に必要。
# aiplatform は sre-agent の Gemini 呼び出し、CodeDoc のエンベディング、Spanner ML.PREDICT に必要。
resource "google_project_service" "apis" {
  for_each = toset([
    "run.googleapis.com",
    "cloudtasks.googleapis.com",
    "firestore.googleapis.com",
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "compute.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudscheduler.googleapis.com",
    "pubsub.googleapis.com",
    "cloudtrace.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    # Datadog の GCP 連携（datadog_gcp.tf）を使う場合に必要。無効でも API 有効化自体は無料。
    "cloudasset.googleapis.com",
    "cloudbilling.googleapis.com",
  ])

  service = each.key

  # terraform destroy でプロジェクト全体の API を落とさない
  disable_on_destroy = false
}
