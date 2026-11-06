# infra/ — Cymbal Store × SRE Agent の Terraform

Cymbal Store（アパレル EC デモ: `shop-web` / `shop-api` / `shop-worker`）と、それを監視する SRE Agent
（`sre-webhooks` / `sre-intake` / `sre-agent` / `sre-orchestrator`）を 1 つの Google Cloud プロジェクトに構築します。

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
    api -- "OIDC(shop-tasks)" --> q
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

## ファイル構成

| ファイル | 内容 |
|---|---|
| `main.tf` | provider / backend（GCS、バケット名は `init` 時に渡す）/ `data.google_project` |
| `variables.tf` | 変数（下表） |
| `apis.tf` | 有効化する API |
| `network.tf` | Direct VPC egress 用の最小 VPC（NAT なし） |
| `iam.tf` | サービスアカウントとプロジェクトロール |
| `firestore.tf` | Firestore DB（`shop` / `sre-state` / `sre-state-test`） |
| `tasks.tf` | Cloud Tasks キュー `payments` |
| `registry.tf` | Artifact Registry `shop` |
| `run.tf` | Cymbal Store の Cloud Run 3 サービスと invoker |
| `alerting.tf` / `monitoring.tf` | アラートポリシー、ログベース指標、SLO |
| `sre.tf` / `sre_run.tf` | SRE Agent の IAM・キュー・シークレット・Cloud Run 4 サービス・Pub/Sub push |
| `knowledge.tf` | Spanner（CodeDoc グラフ）、インデクサの身元 |
| `wif.tf` | GitHub Actions 用 Workload Identity Federation |
| `datadog_gcp.tf` / `datadog/` | Datadog 連携（オプション、既定 OFF） |
| `outputs.tf` | 出力 |

## 変数一覧

| 変数 | 既定値 | 説明 |
|---|---|---|
| `project_id` | （必須） | 対象プロジェクト ID |
| `region` | `asia-northeast1` | リージョン |
| `github_repository` | `yoshimasak/agentic-ecommerce` | WIF で許可する GitHub リポジトリ。SRE Agent が Issue / PR を作る先 |
| `shop_web_public` | `true` | `shop-web` に `allUsers` の `roles/run.invoker` を付与する |
| `shop_api_ingress` | `INGRESS_TRAFFIC_INTERNAL_ONLY` | `shop-api` の ingress。手元から `gcloud run services proxy` で叩きたいときだけ `INGRESS_TRAFFIC_ALL` |
| `shop_firestore_database` | `shop` | Cymbal Store 用 Firestore DB 名。無料枠を使うなら `(default)` |
| `demo_admin_token` | `""`（sensitive） | `/internal/faults` と Demo Drawer を保護するトークン |
| `demo_drawer_enabled` | `true` | `shop-web` の Demo Drawer 表示 |
| `sre_model_mode` | `global` | `global`（gemini-3.8-flash）/ `tokyo`（gemini-3.5-flash @ asia-northeast1） |
| `sre_webhooks_public` | `false` | `sre-webhooks` を公開（GitHub Webhook を受けるには `true`） |
| `spanner_instance_type` | `FREE_INSTANCE` | `FREE_INSTANCE`（90 日無料・削除不可）/ `PROVISIONED`（有料・`demo-ctl.sh pause` で削除可） |
| `spanner_processing_units` | `100` | `PROVISIONED` のときの PU 数 |
| `datadog_enabled` | `false` | Datadog 連携（毎分の Cloud Scheduler ジョブも同時に作成） |
| `datadog_site` | `ap1.datadoghq.com` | Datadog サイト |

## 初回セットアップと `terraform apply`

```bash
# 0. 前提: gcloud 認証済み、課金有効なプロジェクト、terraform >= 1.9
export PROJECT_ID=<your-project>
gcloud config set project "$PROJECT_ID"

# 1. state バケット（Terraform 管理外、一度だけ）
gcloud storage buckets create "gs://${PROJECT_ID}-tfstate" --location=asia-northeast1 --uniform-bucket-level-access

# 2. init / apply
cd infra
terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
terraform apply -var="project_id=${PROJECT_ID}"
#   tfvars を使う場合: echo 'project_id = "..."' > terraform.tfvars（.gitignore 済み）

# 3. シークレットの値を入れる（Terraform は入れ物だけを作る）
printf '%s' "$GITHUB_READ_PAT"  | gcloud secrets versions add github-read-token  --data-file=-
printf '%s' "$GITHUB_WRITE_PAT" | gcloud secrets versions add github-write-token --data-file=-

# 4. アプリのイメージをデプロイ（初回は Cloud Run にプレースホルダイメージが入っている）
cd ..
scripts/deploy.sh web && scripts/deploy.sh api && scripts/deploy.sh worker
scripts/deploy.sh sre-intake && scripts/deploy.sh sre-agent && scripts/deploy.sh sre-orchestrator

# 5. CodeDoc グラフの投入（Spanner）
knowledge/run-reindex.sh setup
knowledge/run-reindex.sh index "$(git rev-parse HEAD)"

# 6. 動作確認
scripts/demo-ctl.sh status
scripts/demo-ctl.sh smoke   # shop_api_ingress=INGRESS_TRAFFIC_ALL のときのみ。既定では shop-web の Demo Drawer を使う
```

`scripts/demo-ctl.sh start` は 2 → 4 → 6 をまとめて実行します（各ステップで確認プロンプトあり）。

> [!NOTE]
> - `google_project_iam_member.spanner_agent_aiplatform` は Spanner のサービスエージェントに対する付与です。
>   初回 apply でサービスエージェントが未作成のためエラーになった場合は、数分おいて再度 `terraform apply` してください。
> - `shop-web` 公開（`shop_web_public = true`）はプロジェクト唯一の `allUsers` 付与です。組織ポリシー
>   `iam.allowedPolicyMemberDomains` で拒否される環境では `false` にして `gcloud run services proxy shop-web` を使ってください。
> - `FREE_INSTANCE` は 1 プロジェクトに一生で 1 つ、かつ Terraform / gcloud のどちらからも削除できないよう保護しています
>   （`deletion_policy = PREVENT` と `shop-graph` の drop protection）。`PROVISIONED` に切り替えると保護は外れます。

## ネットワーク設計の要点

- `shop-api` は `INTERNAL_ONLY`。Cloud Run → Cloud Run が「内部」と見なされるには呼び出し側が VPC を経由する必要があるため、
  `shop-web` / `shop-worker` / `sre-webhooks` は Direct VPC egress（`ALL_TRAFFIC` + Private Google Access）で呼びます。
- Cloud NAT はありません。VPC 経由で出るトラフィックは Google API と `run.app` にしか到達できません（意図どおり）。
- Cloud Tasks / Pub/Sub / Cloud Scheduler（同一プロジェクト）からの呼び出しは VPC なしで内部扱いです。

## 想定コスト（2026-11-06 時点、公式料金ページで確認）

デモ待機中（リクエストなし）はほぼ \$0、Spanner を `FREE_INSTANCE` にしている 90 日間は Spanner も \$0 です。
数値は asia-northeast1（Tier 1）、USD。

| サービス | 無料枠 | 本構成の想定 | 単価（超過時） | 出典 |
|---|---|---|---|---|
| Cloud Run（7 サービス） | 180,000 vCPU 秒 / 360,000 GiB 秒 / 200 万リクエスト・月 | 全サービス `min-instances=0`、リクエスト処理中のみ課金（「Idle instances that are not minimum instances are not charged」）。デモ数回なら無料枠内 | vCPU \$0.000024/秒、メモリ \$0.0000025/GiB 秒、\$0.40/100 万リクエスト | [Cloud Run 料金](https://cloud.google.com/run/pricing)、[課金設定](https://cloud.google.com/run/docs/configuring/billing-settings) |
| Spanner `FREE_INSTANCE` | 90 日・10 GB・最大 5 DB・1 プロジェクト 1 回 | \$0（期限後 30 日の猶予を経て削除） | — | [無料トライアル](https://cloud.google.com/spanner/docs/free-trial-instance) |
| Spanner `PROVISIONED` 100 PU | なし | **約 \$85/月**（Standard edition 東京 \$1.17/ノード時 × 730 h ÷ 10）+ ストレージ \$0.39/GiB 月 | 同左。`demo-ctl.sh pause` で削除すれば \$0 | [Spanner 料金](https://cloud.google.com/spanner/pricing) |
| Firestore（Standard） | **`(default)` DB のみ** 1 GiB、読取 5 万/日、書込 2 万/日、削除 2 万/日 | 本構成は名前付き DB `shop` / `sre-state` を使うため無料枠対象外。ただしデモ規模では数十円/月以下 | 読取 \$0.06/10 万、書込 \$0.18/10 万（要確認: 東京の正確な単価は料金ページのリージョン選択で確認） | [Firestore 料金](https://cloud.google.com/firestore/pricing) |
| Cloud Tasks | 100 万操作/月 | 無料枠内 | \$0.40/100 万操作 | [Cloud Tasks 料金](https://cloud.google.com/tasks/pricing) |
| Pub/Sub | 10 GiB/月 | 無料枠内 | \$40/TiB | [Pub/Sub 料金](https://cloud.google.com/pubsub/pricing) |
| Cloud Logging | 50 GiB/プロジェクト・月 | 無料枠内 | \$0.50/GiB | [Observability 料金](https://cloud.google.com/stackdriver/pricing) |
| Cloud Monitoring アラート | 現時点では無課金（2027-09-01 以降に課金開始予定） | \$0 | 開始後: メトリクス条件 1 件 \$0.35/月 | 同上 |
| Artifact Registry | 0.5 GiB/月 | イメージ 3〜6 個で超過の可能性。クリーンアップポリシー（直近 5 世代 / 30 日）で抑制 | \$0.10/GiB 月 | [Artifact Registry 料金](https://cloud.google.com/artifact-registry/pricing) |
| Secret Manager | アクティブバージョン 6/月、アクセス 1 万回/月 | 7 シークレット（Datadog 4 件は空）で概ね無料枠内 | \$0.06/バージョン月 | [Secret Manager 料金](https://cloud.google.com/secret-manager/pricing) |
| VPC / Direct VPC egress | — | \$0（NAT・コネクタなし） | — | — |
| Vertex AI（Gemini、エンベディング） | — | SRE Agent の調査 1 回あたりの推論課金。**要確認**（モデルと入出力トークン数に依存） | — | [Vertex AI 料金](https://cloud.google.com/vertex-ai/generative-ai/pricing) |

> [!IMPORTANT]
> 課金を確実に止めたい場合は `scripts/demo-ctl.sh pause --hard` を実行してください。`PROVISIONED` の Spanner を削除し、
> Cloud Tasks キューと Cloud Scheduler を一時停止します。再開は `scripts/demo-ctl.sh resume`（Spanner 再作成 → 再インデックス案内）。

## 検証

```bash
terraform fmt -recursive infra
cd infra && terraform init -backend=false && terraform validate
```
