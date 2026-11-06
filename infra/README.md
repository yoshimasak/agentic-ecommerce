# infra/ — Cymbal Store × SRE Agent の Terraform

Cymbal Store（アパレル EC デモ: `shop-web` / `shop-api` / `shop-worker`）と、それを監視する SRE Agent（`sre-webhooks` / `sre-intake` / `sre-agent` / `sre-orchestrator`）を 1 つの Google Cloud プロジェクトに構築します。

```mermaid
flowchart LR
  subgraph shop["Cymbal Store（監視対象）"]
    web["shop-web<br/>公開 / :8080"]
    api["shop-api<br/>INTERNAL_ONLY"]
    worker["shop-worker<br/>INTERNAL_ONLY"]
    fs[("Firestore<br/>shop")]
    q[["Cloud Tasks<br/>payments"]]
    web -- "VPC egress + OIDC" --> api
    api --> fs
    api -- "OIDC (shop-tasks)" --> q
    q --> worker
    worker --> fs
    worker -- "/internal/complete" --> api
  end

  subgraph sre["SRE Agent"]
    mon["Cloud Monitoring<br/>アラートポリシー"]
    topic[["Pub/Sub<br/>sre-alerts"]]
    intake["sre-intake"]
    agent["sre-agent<br/>sandbox"]
    orch["sre-orchestrator"]
    hooks["sre-webhooks"]
    sp[("Spanner<br/>sre-knowledge / shop-graph")]
    fs2[("Firestore<br/>sre-state")]
    mon --> topic --> intake
    web -- "Demo Drawer: 即時アラート" --> intake
    intake --> agent --> orch
    agent --> sp
    intake --> fs2
    hooks --> intake
  end

  gh["GitHub<br/>Issue / PR / Webhook"]
  orch --> gh
  gh --> hooks
```

---

## ファイル構成

| ファイル | 役割・内容 |
| :--- | :--- |
| `main.tf` | Provider / Backend（GCS、バケット名は `init` 時に指定）/ `data.google_project` |
| `variables.tf` | 入力変数（下表参照） |
| `apis.tf` | 有効化する Google Cloud API 一覧 |
| `network.tf` | Direct VPC egress 用の最小 VPC（Cloud NAT なし） |
| `iam.tf` | サービスアカウントとプロジェクト IAM ロール |
| `firestore.tf` | Firestore DB（`shop` / `sre-state` / `sre-state-test`） |
| `tasks.tf` | Cloud Tasks キュー `payments` |
| `registry.tf` | Artifact Registry リポジトリ `shop` |
| `run.tf` | Cymbal Store の Cloud Run 3 サービスと Invoker 権限 |
| `alerting.tf` | Cloud Monitoring アラートポリシー・ログベース指標 |
| `monitoring.tf` | サービス SLO 定義 |
| `sre.tf` | SRE Agent の IAM・Cloud Tasks キュー・Secret Manager |
| `sre_run.tf` | SRE Agent の Cloud Run 4 サービス・Pub/Sub Push サブスクリプション |
| `knowledge.tf` | Spanner（CodeDoc 知識グラフ）・インデクサ用サービスアカウント |
| `wif.tf` | GitHub Actions 用 Workload Identity Federation |
| `datadog_gcp.tf` | Datadog 連携（オプション、既定 `false`） |
| `outputs.tf` | サービス URL・リソース名出力 |

---

## 変数一覧

| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `project_id` | （必須） | デプロイ先の Google Cloud プロジェクト ID |
| `region` | `asia-northeast1` | リージョン（Cloud Run / Firestore / Cloud Tasks / Spanner） |
| `github_repository` | `yoshimasak/agentic-ecommerce` | WIF 許可対象および SRE Agent が Issue / PR を作成するリポジトリ |
| `shop_web_public` | `true` | `shop-web` に `allUsers`（公開アクセス）を付与するか |
| `shop_api_ingress` | `INGRESS_TRAFFIC_INTERNAL_ONLY` | `shop-api` の Ingress（手元から `proxy` 接続する場合のみ `ALL` に変更） |
| `shop_firestore_database` | `shop` | Cymbal Store 用 Firestore DB 名（無料枠を使う場合は `(default)`） |
| `demo_admin_token` | `""`（sensitive） | `/internal/faults` と Demo Drawer を保護する管理トークン |
| `demo_drawer_enabled` | `true` | `shop-web` 右下の Demo Drawer（⚡）を表示するか |
| `sre_model_mode` | `global` | `global`（`gemini-3.8-flash`）または `tokyo`（`gemini-3.5-flash`） |
| `sre_webhooks_public` | `false` | `sre-webhooks` を公開するか（GitHub Webhook 受信時は `true`） |
| `spanner_instance_type` | `FREE_INSTANCE` | `FREE_INSTANCE`（90 日無料）または `PROVISIONED`（有料・`pause` で削除可） |
| `spanner_processing_units` | `100` | `PROVISIONED` 選択時の Processing Units（最小 100 PU） |
| `datadog_enabled` | `false` | Datadog 連携の有効化（毎分の Cloud Scheduler ジョブも作成） |
| `datadog_site` | `ap1.datadoghq.com` | Datadog サイトドメイン |

---

## 初回セットアップと `terraform apply`

```bash
# 0. 前提: gcloud 認証済み、課金有効なプロジェクト、terraform >= 1.9
export PROJECT_ID=<your-project>
gcloud config set project "$PROJECT_ID"

# 1. Terraform state 用 GCS バケット作成（初回のみ）
gcloud storage buckets create "gs://${PROJECT_ID}-tfstate" \
  --location=asia-northeast1 --uniform-bucket-level-access

# 2. Terraform 初期化・適用
cd infra
terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
terraform apply -var="project_id=${PROJECT_ID}"

# 3. GitHub トークンを Secret Manager に登録
printf '%s' "$GITHUB_READ_PAT"  | gcloud secrets versions add github-read-token  --data-file=-
printf '%s' "$GITHUB_WRITE_PAT" | gcloud secrets versions add github-write-token --data-file=-

# 4. 各コンテナイメージのビルド＆デプロイ
cd ..
scripts/deploy.sh web && scripts/deploy.sh api && scripts/deploy.sh worker
scripts/deploy.sh sre-intake && scripts/deploy.sh sre-agent && scripts/deploy.sh sre-orchestrator

# 5. CodeDoc 知識グラフの投入（Spanner）
knowledge/run-reindex.sh setup
knowledge/run-reindex.sh index "$(git rev-parse HEAD)"

# 6. 状態確認
scripts/demo-ctl.sh status
```

`scripts/demo-ctl.sh start` を実行すると、手順 2 → 4 → 6 を対話確認付きで一括実行できます。

> [!NOTE]
> - 初回 `terraform apply` で `google_project_iam_member.spanner_agent_aiplatform` がサービスエージェント未作成エラーになった場合は、数分待ってから再度 `terraform apply` を実行してください。
> - 組織ポリシー `iam.allowedPolicyMemberDomains` により `allUsers` が拒否される環境では、`shop_web_public = false` を指定し `gcloud run services proxy shop-web` 経由でアクセスしてください。
> - `FREE_INSTANCE` は 1 プロジェクトにつき 1 回限り作成可能なため、`deletion_policy = PREVENT` と drop protection で誤削除を防止しています（`PROVISIONED` に切り替えると保護が外れます）。

---

## ネットワーク設計の要点

- `shop-api` と `shop-worker` は `INGRESS_TRAFFIC_INTERNAL_ONLY` で保護されています。Cloud Run 間の呼び出しを内部トラフィックとして通すため、`shop-web` / `shop-worker` / `sre-webhooks` は Direct VPC egress（`ALL_TRAFFIC` + Private Google Access）を経由します。
- Cloud NAT は作成しません。VPC 経由の通信は Google API と `*.run.app` のみに到達でき、待機課金は発生しません。
- 同一プロジェクト内の Cloud Tasks / Pub/Sub / Cloud Scheduler からの Push 呼び出しは、VPC を介さず内部トラフィックとして許可されます。

---

## 想定コスト（asia-northeast1 / USD）

デモ待機中（リクエストなし）はほぼ **USD 0**、Spanner を `FREE_INSTANCE` にしている 90 日間は Spanner も **USD 0** です。

| サービス | 無料枠（月額） | 本構成の想定コスト | 超過時の単価・出典 |
| :--- | :--- | :--- | :--- |
| **Cloud Run**（全 7 サービス） | 180,000 vCPU 秒<br/>360,000 GiB 秒<br/>200 万リクエスト | **USD 0（無料枠内）**<br/>全サービス `min_instance_count=0` | vCPU: USD 0.000024/秒<br/>Mem: USD 0.0000025/GiB 秒<br/>[Cloud Run 料金](https://cloud.google.com/run/pricing) |
| **Spanner**（`FREE_INSTANCE`） | 90 日間・10 GB<br/>最大 5 DB | **USD 0**<br/>（既定・90 日間無料） | —<br/>[無料トライアル](https://cloud.google.com/spanner/docs/free-trial-instance) |
| **Spanner**（`PROVISIONED` 100 PU） | なし | **約 USD 85/月**<br/>（`pause` で削除中は USD 0） | USD 1.17/ノード時 × 730h ÷ 10<br/>Storage: USD 0.39/GiB 月<br/>[Spanner 料金](https://cloud.google.com/spanner/pricing) |
| **Firestore**（Standard） | `(default)` DB のみ<br/>1 GiB・読取 5 万/日 | **月数セント以下**<br/>（名前付き DB `shop` / `sre-state`） | 読取: USD 0.06/10 万件<br/>書込: USD 0.18/10 万件<br/>[Firestore 料金](https://cloud.google.com/firestore/pricing) |
| **Cloud Tasks** | 100 万操作 | **USD 0（無料枠内）** | USD 0.40/100 万操作<br/>[Cloud Tasks 料金](https://cloud.google.com/tasks/pricing) |
| **Pub/Sub** | 10 GiB | **USD 0（無料枠内）** | USD 40/TiB<br/>[Pub/Sub 料金](https://cloud.google.com/pubsub/pricing) |
| **Cloud Logging** | 50 GiB / プロジェクト | **USD 0（無料枠内）** | USD 0.50/GiB<br/>[Observability 料金](https://cloud.google.com/stackdriver/pricing) |
| **Cloud Monitoring アラート** | 現時点では無課金 | **USD 0** | 2027-09 以降: USD 0.35/条件・月<br/>[Observability 料金](https://cloud.google.com/stackdriver/pricing) |
| **Artifact Registry** | 0.5 GiB | **USD 0〜0.50/月**<br/>（直近 5 世代保持ポリシー付） | USD 0.10/GiB 月<br/>[Artifact Registry 料金](https://cloud.google.com/artifact-registry/pricing) |
| **Secret Manager** | 6 バージョン<br/>1 万アクセス | **USD 0〜0.06/月** | USD 0.06/バージョン・月<br/>[Secret Manager 料金](https://cloud.google.com/secret-manager/pricing) |
| **Direct VPC egress** | — | **USD 0**（NAT・コネクタなし） | — |
| **Vertex AI**（Gemini / Embedding） | — | **従量課金**（調査実行時のみ） | 入出力トークン数に依存<br/>[Vertex AI 料金](https://cloud.google.com/vertex-ai/generative-ai/pricing) |

> [!IMPORTANT]
> 有料の `PROVISIONED` Spanner 利用時に課金を完全に停止したい場合は、`scripts/demo-ctl.sh pause --hard` を実行してください（Spanner インスタンス削除 + Cloud Tasks / Scheduler 一時停止）。再開時は `scripts/demo-ctl.sh resume` を実行します。

---

## 検証コマンド

```bash
terraform fmt -recursive infra
cd infra && terraform init -backend=false && terraform validate
```
