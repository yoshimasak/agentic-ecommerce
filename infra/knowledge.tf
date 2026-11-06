# ナレッジ層: このリポジトリの Spanner グラフ（main への push ごとに 1 スナップショット）、
# 再インデックスを行う身元、インデクサイメージのレジストリ。

locals {
  knowledge_graph_database      = "shop-graph"
  knowledge_graph_test_database = "shop-graph-test"
  spanner_is_free               = var.spanner_instance_type == "FREE_INSTANCE"
}

resource "google_project_service" "knowledge_apis" {
  for_each = toset(["spanner.googleapis.com"])

  service            = each.key
  disable_on_destroy = false
}

# Spanner インスタンス。var.spanner_instance_type で切り替える。
#
# FREE_INSTANCE（既定）: 90 日無料トライアル。10 GB、最大 5 DB、バックアップなし。1 プロジェクトに
# 一生で 1 つしか作れないため、誤って削除されないよう deletion_policy = PREVENT と shop-graph の
# drop protection で保護する（どのクライアントからも削除できなくなる）。
#
# PROVISIONED: 有料の最小構成（既定 100 PU）。デモの合間に課金を止めたい場合は
# scripts/demo-ctl.sh pause がインスタンスごと削除し、resume が再作成 + 再インデックスする。
# そのため PROVISIONED では保護を掛けない。
#
# FREE → PROVISIONED への切り替えは変数を変えて apply するだけで良い（in-place 更新）。
# 逆方向（PROVISIONED → FREE）は Spanner が許可しない。
resource "google_spanner_instance" "knowledge" {
  name                         = "sre-knowledge"
  config                       = "regional-${var.region}"
  display_name                 = "SRE knowledge graph"
  instance_type                = var.spanner_instance_type
  processing_units             = local.spanner_is_free ? null : var.spanner_processing_units
  edition                      = local.spanner_is_free ? null : "STANDARD"
  default_backup_schedule_type = "NONE"
  deletion_policy              = local.spanner_is_free ? "PREVENT" : "DELETE"

  depends_on = [google_project_service.knowledge_apis]
}

# shop-graph がグラフ本体、shop-graph-test は使い捨てで統合テストがテーブルを消して良い。
# ddl は書かない: スキーマは codedoc が所有し、Terraform は DDL のドリフトを検出しない。
resource "google_spanner_database" "graph" {
  for_each = toset([local.knowledge_graph_database, local.knowledge_graph_test_database])

  instance               = google_spanner_instance.knowledge.name
  name                   = each.key
  database_dialect       = "GOOGLE_STANDARD_SQL"
  deletion_protection    = false
  enable_drop_protection = each.key == local.knowledge_graph_database && local.spanner_is_free
}

# 再インデックスのワークフローは codedoc をこのアカウントで実行する。
resource "google_service_account" "codedoc_indexer" {
  account_id = "codedoc-indexer"

  depends_on = [google_project_service.apis]
}

# databaseUser は読み書き・DML・DDL を含む（グラフデータベースに限定）。
resource "google_spanner_database_iam_member" "indexer_user" {
  instance = google_spanner_instance.knowledge.name
  database = google_spanner_database.graph[local.knowledge_graph_database].name
  role     = "roles/spanner.databaseUser"
  member   = google_service_account.codedoc_indexer.member
}

# Vertex AI エンベディング（codedoc のエンベディングフェーズ）。
resource "google_project_iam_member" "indexer_aiplatform" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = google_service_account.codedoc_indexer.member
}

# HistoryEmbedding モデルの ML.PREDICT は、誰がクエリを実行しても Spanner のサービスエージェントが
# Vertex AI を呼ぶ。サービスエージェントはインスタンス作成後に存在するため、依存を明示する。
# 初回 apply でメンバーが見つからないエラーになった場合は、数分おいて再度 apply する。
resource "google_project_iam_member" "spanner_agent_aiplatform" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-spanner.iam.gserviceaccount.com"

  depends_on = [google_spanner_instance.knowledge]
}

resource "google_artifact_registry_repository" "knowledge" {
  repository_id = "knowledge"
  location      = var.region
  format        = "DOCKER"

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_artifact_registry_repository_iam_member" "indexer_reader" {
  location   = google_artifact_registry_repository.knowledge.location
  repository = google_artifact_registry_repository.knowledge.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.codedoc_indexer.member
}

# このリポジトリの GitHub Actions は codedoc-indexer を借用できる。プールの OIDC プロバイダは
# refs/heads/main のトークンだけを受け入れる。
resource "google_service_account_iam_member" "codedoc_indexer_wif" {
  service_account_id = google_service_account.codedoc_indexer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}
