# Direct VPC egress 用の最小 VPC。
#
# Cloud Run → Cloud Run の呼び出しが「内部トラフィック」と見なされるには、呼び出し側が
# Direct VPC egress（または VPC コネクタ）で VPC を経由する必要がある。本構成では
#   - shop-web    → shop-api（INTERNAL_ONLY）
#   - shop-worker → shop-api（INTERNAL_ONLY、/internal/complete）
#   - sre-webhooks → sre-intake（INTERNAL_ONLY）
# がこれに当たるため、VPC とサブネット 1 つだけを残す。
#
# 旧構成にあった Cloud NAT / Cloud Router / ファイアウォールは Langfuse VM 専用だったので
# 削除した。NAT が無いため、このサブネットを egress=ALL_TRAFFIC で使うサービスは
# Private Google Access 経由で Google API と run.app にしか到達できない（意図どおり）。
# VPC・サブネット・Direct VPC egress 自体に課金は無い。

resource "google_compute_network" "cymbal" {
  name                    = "cymbal-vpc"
  auto_create_subnetworks = false

  depends_on = [google_project_service.apis]
}

# Direct VPC egress は /26 以上のサブネットを要求する。
resource "google_compute_subnetwork" "run_egress" {
  name                     = "cymbal-run-egress"
  region                   = var.region
  network                  = google_compute_network.cymbal.id
  ip_cidr_range            = "10.10.0.0/24"
  private_ip_google_access = true
}
