variable "project_id" {
  description = "Cymbal Store と SRE Agent を配置する Google Cloud プロジェクト ID。"
  type        = string
}

variable "region" {
  description = "リージョンリソース（Cloud Run / Firestore / Cloud Tasks / Spanner など）を置くリージョン。"
  type        = string
  default     = "asia-northeast1"
}

variable "github_repository" {
  description = "Workload Identity Federation 経由でデプロイを許可する GitHub リポジトリ（owner/name）。SRE Agent が Issue / PR を作成する先でもある。"
  type        = string
  default     = "yoshimasak/agentic-ecommerce"
}

variable "shop_web_public" {
  description = "shop-web（唯一の公開サービス）に allUsers の roles/run.invoker を付与するか。false の場合は IAM 認証付きでのみアクセスできる（gcloud run services proxy など）。"
  type        = bool
  default     = true
}

variable "shop_api_ingress" {
  description = "shop-api の ingress。既定の INGRESS_TRAFFIC_INTERNAL_ONLY では同一プロジェクトの Cloud Run（VPC egress 経由）と Cloud Tasks からしか到達できず、手元の PC から scenarios CLI を直接当てることはできない（shop-web の Demo Drawer を使う）。手元から gcloud run services proxy で叩きたい場合だけ INGRESS_TRAFFIC_ALL にする（IAM 認証は引き続き必須）。"
  type        = string
  default     = "INGRESS_TRAFFIC_INTERNAL_ONLY"

  validation {
    condition     = contains(["INGRESS_TRAFFIC_INTERNAL_ONLY", "INGRESS_TRAFFIC_ALL"], var.shop_api_ingress)
    error_message = "shop_api_ingress は INGRESS_TRAFFIC_INTERNAL_ONLY か INGRESS_TRAFFIC_ALL のいずれか。"
  }
}

variable "shop_firestore_database" {
  description = "Cymbal Store が使う Firestore データベース名。既定の \"shop\" は SRE Agent の sre-state と衝突しない専用 DB。無料枠は (default) データベースにのみ適用されるため、無料枠を使いたい場合は \"(default)\" を指定する。"
  type        = string
  default     = "shop"
}

variable "demo_admin_token" {
  description = "shop-api の /internal/faults と shop-web の Demo Drawer を保護するトークン。空文字の場合はトークン検証なし（デモ用途のみ推奨）。"
  type        = string
  default     = ""
  sensitive   = true
}

variable "demo_drawer_enabled" {
  description = "shop-web 右下の Demo Drawer（フォルト注入 UI）を表示するか。"
  type        = bool
  default     = true
}

variable "sre_model_mode" {
  description = "SRE Agent のモデルモード（sre-agent の MODEL_MODE）。global = gemini-3.8-flash を global エンドポイントで利用（データ所在地の保証なし）、tokyo = gemini-3.5-flash を asia-northeast1 で利用。"
  type        = string
  default     = "global"

  validation {
    condition     = contains(["global", "tokyo"], var.sre_model_mode)
    error_message = "sre_model_mode は \"global\" か \"tokyo\" のいずれか。"
  }
}

variable "sre_webhooks_public" {
  description = "sre-webhooks（GitHub Webhook 中継）に allUsers の roles/run.invoker を付与するか。GitHub からの配信を受けるには true が必要（全リクエストは HMAC 検証を通る）。"
  type        = bool
  default     = false
}

variable "spanner_instance_type" {
  description = "CodeDoc グラフを載せる Spanner インスタンスの種別。FREE_INSTANCE = 90 日無料トライアル（1 プロジェクト 1 回限り・削除不可）、PROVISIONED = 有料（最小 100 PU）。scripts/demo-ctl.sh pause で削除できるのは PROVISIONED のみ。"
  type        = string
  default     = "FREE_INSTANCE"

  validation {
    condition     = contains(["FREE_INSTANCE", "PROVISIONED"], var.spanner_instance_type)
    error_message = "spanner_instance_type は \"FREE_INSTANCE\" か \"PROVISIONED\" のいずれか。"
  }
}

variable "spanner_processing_units" {
  description = "spanner_instance_type = PROVISIONED のときの処理ユニット数（100 単位、1000 未満は 100 刻み）。FREE_INSTANCE では無視される。"
  type        = number
  default     = 100

  validation {
    condition     = var.spanner_processing_units >= 100 && (var.spanner_processing_units < 1000 ? var.spanner_processing_units % 100 == 0 : var.spanner_processing_units % 1000 == 0)
    error_message = "spanner_processing_units は 100〜900 は 100 刻み、1000 以上は 1000 刻みで指定する。"
  }
}

variable "datadog_enabled" {
  description = "Datadog 連携（オプション）を有効にするか。true にすると sre-intake（モニターイベントのポーリング）と sre-agent（読み取り専用 Datadog MCP）に DATADOG_SITE / DATADOG_API_KEY / DATADOG_APP_KEY が注入され、Cloud Scheduler の毎分ポーリングジョブが作成される。Secret Manager の datadog-mcp-api-key / datadog-mcp-app-key にバージョンを追加してから有効にすること（バージョンが無いと新リビジョンが起動しない）。"
  type        = bool
  default     = false
}

variable "datadog_site" {
  description = "Datadog のサイト（スキーム無し）。API ホストは api.<site>、MCP エンドポイントは mcp.<site>/v1/mcp。infra/datadog の datadog_site と揃えること。"
  type        = string
  default     = "ap1.datadoghq.com"

  # Datadog MCP エンドポイントがあるサイトのみ（GOV サイトは除外）
  validation {
    condition = contains([
      "datadoghq.com",
      "us3.datadoghq.com",
      "us5.datadoghq.com",
      "datadoghq.eu",
      "ap1.datadoghq.com",
      "ap2.datadoghq.com",
      "uk1.datadoghq.com",
    ], var.datadog_site)
    error_message = "datadog_site は datadoghq.com, us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, uk1.datadoghq.com のいずれか。"
  }
}
