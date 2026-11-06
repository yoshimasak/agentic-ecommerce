# Cymbal Store の 3 つの Cloud Run サービス。設定（env 含む）は Terraform が所有し、
# scripts/deploy.sh はイメージの差し替えと commit-sha ラベル付与だけを行う。そのため
# lifecycle で image / labels / client 系フィールドを無視する。SHOP_SHA はイメージに
# ビルド引数として焼き込まれるので、後から terraform apply しても消えない。
#
# コスト方針: 全サービス min_instance_count = 0 / cpu_idle = true（リクエスト処理中のみ
# CPU 割り当て）/ startup_cpu_boost = true。待機中の課金は発生しない。shop-worker も
# Cloud Tasks の dispatch deadline（15 秒）内に処理が完了するため cpu_idle = true で良い。
#
# ネットワーク: shop-api は INTERNAL_ONLY。shop-web と shop-worker は Direct VPC egress
# （egress=ALL_TRAFFIC + Private Google Access）で呼ぶことで内部トラフィックとして扱われる。
# NAT が無いので到達先は Google API / run.app のみ（network.tf 参照）。

locals {
  # 決定的な run.app URL（https://<service>-<project number>.<region>.run.app）。
  # サービス同士が互いを参照するため、リソース参照だと循環になる。各 URL は呼び出し側が
  # 要求する ID トークンの audience でもある。
  run_url_suffix = "${data.google_project.current.number}.${var.region}.run.app"
  api_url        = "https://shop-api-${local.run_url_suffix}"
  worker_url     = "https://shop-worker-${local.run_url_suffix}"
  web_url        = "https://shop-web-${local.run_url_suffix}"

  placeholder_image = "us-docker.pkg.dev/cloudrun/container/hello"

  # roles/run.invoker の付与。キーは "<サービス> <呼び出し元>"。
  run_invokers = {
    "shop-api shop-web"      = { service = google_cloud_run_v2_service.api.name, member = google_service_account.sa["shop-web"].member }
    "shop-api shop-worker"   = { service = google_cloud_run_v2_service.api.name, member = google_service_account.sa["shop-worker"].member }
    "shop-worker shop-tasks" = { service = google_cloud_run_v2_service.worker.name, member = google_service_account.sa["shop-tasks"].member }
    "sre-intake shop-web"    = { service = google_cloud_run_v2_service.sre_intake.name, member = google_service_account.sa["shop-web"].member }
  }
}

# 唯一の公開サービス。ブラウザ向け UI と /api プロキシ、Demo Drawer（バースト注文と
# sre-intake へのアラート Push）を担う。
resource "google_cloud_run_v2_service" "web" {
  name                = "shop-web"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.sa["shop-web"].email
    timeout         = "120s"

    scaling {
      min_instance_count = 0
      # Demo Drawer のバーストジョブ状態はプロセス内メモリなので、ジョブ照会が別インスタンスに
      # 当たらないよう 1 インスタンスに固定する（デモ規模のトラフィックには十分）。
      max_instance_count = 1
    }

    vpc_access {
      egress = "ALL_TRAFFIC"
      network_interfaces {
        network    = google_compute_network.cymbal.name
        subnetwork = google_compute_subnetwork.run_egress.name
      }
    }

    containers {
      image = local.placeholder_image

      ports {
        container_port = 8080
      }

      # resources を指定すると API は cpu_idle 未指定を false（常時割り当て）と読むため明示する。
      resources {
        cpu_idle          = true
        startup_cpu_boost = true
        limits = {
          cpu    = "1000m"
          memory = "512Mi"
        }
      }

      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT = var.project_id
          API_URL              = local.api_url
          INTAKE_URL           = local.sre_intake_url
          INTAKE_AUTH          = "true"
          DEMO_ADMIN_TOKEN     = var.demo_admin_token
          DEMO_DRAWER_ENABLED  = var.demo_drawer_enabled ? "true" : "false"
        }
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }
}

resource "google_cloud_run_v2_service" "api" {
  name                = "shop-api"
  location            = var.region
  deletion_protection = false
  ingress             = var.shop_api_ingress

  template {
    service_account = google_service_account.sa["shop-api"].email
    timeout         = "60s"

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = local.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        cpu_idle          = true
        startup_cpu_boost = true
        limits = {
          cpu    = "1000m"
          memory = "512Mi"
        }
      }

      # shop/api/src/shop_api/config.py の Settings に対応する。
      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT     = var.project_id
          REGION                   = var.region
          WORKER_URL               = local.worker_url
          TASKS_SA_EMAIL           = google_service_account.sa["shop-tasks"].email
          TASKS_QUEUE              = google_cloud_tasks_queue.payments.name
          FIRESTORE_DATABASE       = var.shop_firestore_database
          FAULTS_PATH              = "ops/faults"
          TASK_DISPATCH_DEADLINE_S = "15"
          DEMO_ADMIN_TOKEN         = var.demo_admin_token
        }
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }
}

# 決済ワーカー。Cloud Tasks（同一プロジェクト）からの配信は内部トラフィック扱い。
# 完了通知で shop-api の /internal/complete を呼び返すため VPC egress を持つ。
resource "google_cloud_run_v2_service" "worker" {
  name                = "shop-worker"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"

  template {
    service_account = google_service_account.sa["shop-worker"].email
    # Cloud Tasks の dispatch deadline（15 秒）より長くし、タイムアウトの主導権を Cloud Tasks に置く。
    timeout = "60s"

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    vpc_access {
      egress = "ALL_TRAFFIC"
      network_interfaces {
        network    = google_compute_network.cymbal.name
        subnetwork = google_compute_subnetwork.run_egress.name
      }
    }

    containers {
      image = local.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        cpu_idle          = true
        startup_cpu_boost = true
        limits = {
          cpu    = "1000m"
          memory = "512Mi"
        }
      }

      # shop/worker/src/shop_worker/config.py の Settings に対応する。
      dynamic "env" {
        for_each = {
          GOOGLE_CLOUD_PROJECT = var.project_id
          API_URL              = local.api_url
          FIRESTORE_DATABASE   = var.shop_firestore_database
          FAULTS_PATH          = "ops/faults"
        }
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, template[0].labels, client, client_version]
  }
}

resource "google_cloud_run_v2_service_iam_member" "invoker" {
  for_each = local.run_invokers

  name     = each.value.service
  location = var.region
  role     = "roles/run.invoker"
  member   = each.value.member
}

# shop-web の公開（var.shop_web_public）。false の場合は IAM 認証付きアクセスのみ。
resource "google_cloud_run_v2_service_iam_member" "web_public" {
  count = var.shop_web_public ? 1 : 0

  name     = google_cloud_run_v2_service.web.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
