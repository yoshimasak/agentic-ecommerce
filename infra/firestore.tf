# Firestore データベース。
#   - var.shop_firestore_database（既定 "shop"）: Cymbal Store（orders / inventory / customers /
#     ops/faults / payment_claims / charges）。
#   - sre-state       : SRE Agent の状態。
#   - sre-state-test  : SRE Agent の統合テスト用（使い捨て）。
# 無料枠は (default) データベースにのみ適用される（README「想定コスト」参照）。
# Standard edition / Native mode。Enterprise edition は MongoDB 互換が不要なため使わない。
locals {
  firestore_databases = toset([var.shop_firestore_database, "sre-state", "sre-state-test"])
}

resource "google_firestore_database" "db" {
  for_each = local.firestore_databases

  name                              = each.key
  location_id                       = var.region
  type                              = "FIRESTORE_NATIVE"
  database_edition                  = "STANDARD"
  delete_protection_state           = "DELETE_PROTECTION_DISABLED"
  deletion_policy                   = "DELETE"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_DISABLED"

  depends_on = [google_project_service.apis]
}
