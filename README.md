# agentic-ecommerce — Cymbal Store × SRE Agent デモ

アパレル EC サイト **Cymbal Store** を監視対象として、SRE エージェント（アラート → 証拠収集 → 原因特定 → 修正 PR）を
Google Cloud 上でエンドツーエンドにデモするリポジトリです。SRE エージェント基盤は
[tayzar-tznw/agentic-sre](https://github.com/tayzar-tznw/agentic-sre) をベースにしています。

> [!IMPORTANT]
> SRE エージェントの調査レポートと修正提案はすべて **GitHub Issue / Pull Request** 上に現れます。
> EC サイトの画面は 1 画面のまま（管理画面やログビューアは分割表示しません）。

## 全体像

```mermaid
flowchart LR
  subgraph Shop["Cymbal Store（監視対象）"]
    WEB[shop-web<br/>ストアフロント + BFF]
    API[shop-api<br/>カタログ / 試算 / 注文]
    WRK[shop-worker<br/>決済 / ポイント付与]
    FS[(Firestore<br/>orders / inventory / ops.faults)]
    CT[[Cloud Tasks<br/>payments]]
    WEB --> API --> CT --> WRK --> API
    API <--> FS
    WRK <--> FS
  end

  subgraph Obs["可観測性"]
    LOG[Cloud Logging<br/>構造化 JSON ログ]
    MON[Cloud Monitoring<br/>アラートポリシー]
  end

  subgraph SRE["SRE Agent（agentic-sre 基盤）"]
    INTAKE[sre-intake]
    AGENT[sre-agent<br/>証拠収集 / 再現 / 修正]
    ORCH[sre-orchestrator<br/>GitHub への唯一の書き込み役]
    KG[(Spanner Graph<br/>CodeDoc 知識グラフ)]
    INTAKE --> AGENT --> ORCH
    AGENT <--> KG
  end

  GH[(GitHub<br/>Issue / PR)]
  DEMO[scenarios/burst<br/>デモドロワー ⚡]

  API & WRK -. stdout .-> LOG --> MON -. Pub/Sub .-> INTAKE
  DEMO -- 注文バースト --> WEB
  DEMO -- 即時アラート Push --> INTAKE
  ORCH --> GH
```

## デモの 3 シナリオ

| # | 名前 | 注入するフォルト（`ops/faults`） | 実アプリで起きること | SRE エージェントが見るもの |
|---|---|---|---|---|
| 1 | クーポン計算のデプロイ回帰 | `coupon_bug_enabled=true` | `shop_api/pricing.py::_apply_discount_cap` で `ZeroDivisionError` → HTTP 500 | ERROR ログ `pricing_calculation_failed`（スタックトレース・`sha`・`revision`）→ 回帰コミット特定 → 修正 PR |
| 2 | 決済ワーカーの遅延とリトライ嵐 → 二重決済 | `payment_latency_ms=20000`<br/>`bypass_idempotency_lock=true` | ゲートウェイがディスパッチ期限を超過 → Cloud Tasks が再配信 → べき等性ロックを素通りして再請求 | ERROR ログ `duplicate_charge_detected`（`charge_count>=2`, `attempt`）、`X-CloudTasks-TaskRetryCount` → クレーム処理の修正 PR |
| 3 | VIP の獲得ポイントが 0 になるサイレント障害 | `silent_loyalty_bug=true` | `compute_loyalty_points` が `except Exception: return 0` でログ無しに握り潰す（HTTP 200 のまま） | **ログに何も出ない** → CodeDoc グラフで空 `except` を探索 → 構造化ログ追加＋修正 PR（Observability Gap） |

「モックログの出来レース感」を避けるため、ログはすべて**実アプリが実リクエストを処理して出力した本物**です。
`scenarios/burst` は正常注文 15 件 + 異常経路 5 件を実際に送り、Cloud Monitoring の集計待ち（数分）だけを
同一スキーマのアラート Push でスキップします（`shop_common/alerts.py`）。

## リポジトリ構成

| パス | 内容 |
|---|---|
| `shop/common` | 共通: Cloud Logging 互換の構造化ログ、フォルトスイッチ、商品/注文モデル、アラート合成 |
| `shop/api` | 注文 API（FastAPI）: カタログ・試算・注文受付・Cloud Tasks 投入・`/internal/faults` |
| `shop/worker` | 決済ワーカー（FastAPI）: `POST /invoke`、べき等性クレーム、モック決済、ポイント確定 |
| `shop/web` | ストアフロント（Vanilla JS/CSS）+ BFF、右下 ⚡ のデモドロワー |
| `scenarios/` | `faults` / `burst` / `smoke` CLI |
| `sre/`, `knowledge/`, `codedoc_python/` | SRE エージェント基盤と CodeDoc 知識グラフ（agentic-sre 由来。LangGraph 専用だった `sre/replay` は削除） |
| `infra/` | Terraform（Cloud Run は全て `min_instance_count=0`、Spanner は `FREE_INSTANCE` 既定、`infra/datadog/` は任意の第 2 ルート） |
| `scripts/demo-ctl.sh`, `scripts/deploy.sh` | `local` / `start` / `status` / `pause` / `resume` / `burst` / `smoke`、サービス単位のビルド＆デプロイ |
| `docs/demo-runbook.md` | プレゼンター向けの進行表とトラブルシュート |

## ローカルで動かす（Google Cloud 不要）

```bash
uv venv .venv --python 3.12 && source .venv/bin/activate
uv pip install -e shop/common -e shop/api -e shop/worker -e scenarios -e shop/web
scripts/demo-ctl.sh local          # shop-web :8080 / shop-api :8081 / shop-worker :8082（インメモリ）
open http://127.0.0.1:8080
python -m shop_scenarios.burst --scenario 1 --api-url http://127.0.0.1:8081   # アラート Push はスキップ
scripts/demo-ctl.sh local-stop
```

## Google Cloud で動かす・止める

```bash
scripts/demo-ctl.sh start    # terraform apply → 3 サービスをデプロイ → スモークテスト
scripts/demo-ctl.sh status   # Cloud Run / Spanner / Firestore / Cloud Tasks と課金状態
scripts/demo-ctl.sh pause    # 有料 Spanner の削除・キュー停止（FREE_INSTANCE なら維持）
scripts/demo-ctl.sh resume   # Spanner 再作成 → CodeDoc 再インデックス → キュー再開
```

待機時のコストは Cloud Run（`min_instance_count=0`, `cpu_idle=true`）・Firestore・Cloud Tasks の無料枠内に収まる構成です。
Spanner のみ `FREE_INSTANCE`（90 日無料）を既定とし、`spanner_instance_type=PROVISIONED`（100 PU）へ切替可能です。
詳細は [infra/README.md](infra/README.md) を参照してください。

## テスト

```bash
source .venv/bin/activate
uv pip install -e shop/common -e shop/api -e shop/worker -e shop/web -e scenarios \
               -e knowledge -e sre/common -e sre/intake -e sre/orchestrator -e sre/agent
# 同名テストモジュールがあるためパッケージごとに実行する（*_it.py の統合テストは実 GCP が必要）
for p in shop/common shop/api shop/worker shop/web scenarios knowledge sre/common sre/intake sre/orchestrator sre/agent; do
  (cd "$p" && python -m pytest -q -k "not _it")
done
terraform -chdir=infra init -backend=false && terraform -chdir=infra validate
terraform -chdir=infra/datadog init -backend=false && terraform -chdir=infra/datadog test   # 任意（Datadog 連携）
```

> [!NOTE]
> `uv pip install -e` で path 依存パッケージがキャッシュ済み wheel に置き換わることがあります。
> `ModuleNotFoundError: shop_common.alerts` のような症状が出たら `uv pip install --reinstall --no-deps -e shop/common ...` で editable に戻してください。
