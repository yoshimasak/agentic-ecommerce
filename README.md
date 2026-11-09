# agentic-ecommerce — Cymbal Store × SRE & SWE Agent デモ

アパレル EC サイト **Cymbal Store** を対象として、以下の **2 つの自律エージェント** を Google Cloud 上でエンドツーエンドに実演するリポジトリです（基盤は [tayzar-tznw/agentic-sre](https://github.com/tayzar-tznw/agentic-sre) をベースに拡張）。

1. **SRE Agent（`sre-agent`）**: アラート検知 → 証拠収集（Logging / Monitoring / Trace / Firestore / Spanner Graph） → 原因特定 → **自動で修正 Draft PR 作成** まで一気通貫で実行します。
2. **SWE Agent（`swe-agent`）**: GitHub Issue（`swe-agent` ラベル付与または `/implement` コメント）の要件をもとに、Spanner Graph のコード知識グラフで影響範囲を解析し、機能実装・単体テスト追加・隔離サンドボックス検証・**機能実装 Draft PR 作成** まで自律実行します。

> [!IMPORTANT]
> SRE エージェントの調査レポートと修正提案はすべて **GitHub Issue / Pull Request** 上に出力されます。EC サイト画面は通常のストアフロント 1 画面のみで、管理画面やログビューアとの画面分割は行いません。

---

## 全体アーキテクチャ

```mermaid
flowchart LR
  subgraph Shop["Cymbal Store（監視対象）"]
    WEB["shop-web<br/>ストアフロント + BFF"]
    API["shop-api<br/>カタログ / 試算 / 注文"]
    WRK["shop-worker<br/>決済 / ポイント付与"]
    FS[("Firestore<br/>orders / inventory / ops")]
    CT[["Cloud Tasks<br/>payments"]]
    WEB --> API --> CT --> WRK --> API
    API <--> FS
    WRK <--> FS
  end

  subgraph Obs["可観測性"]
    LOG["Cloud Logging<br/>構造化 JSON ログ"]
    MON["Cloud Monitoring<br/>アラートポリシー"]
  end

  subgraph SRE["SRE & SWE Agent 基盤"]
    INTAKE["sre-intake / sre-webhooks"]
    AGENT["sre-agent<br/>障害調査 + 自動修正 PR"]
    SWE["swe-agent<br/>Issue 機能実装 + テスト"]
    ORCH["sre-orchestrator<br/>GitHub 書き込み役"]
    KG[("Spanner Graph<br/>CodeDoc 知識グラフ")]
    INTAKE --> AGENT --> ORCH
    INTAKE --> SWE --> ORCH
    AGENT <--> KG
    SWE <--> KG
  end

  GH[("GitHub<br/>Issue / PR")]
  DEMO["scenarios/burst<br/>デモドロワー ⚡"]

  API -. "stdout" .-> LOG
  WRK -. "stdout" .-> LOG
  LOG --> MON -. "Pub/Sub" .-> INTAKE
  DEMO -- "注文バースト" --> WEB
  DEMO -- "即時アラート Push" --> INTAKE
  ORCH --> GH
```

---

## デモの 3 シナリオ

| # | シナリオ | 注入フォルト（`ops/faults`） | 症状・検知シグナル |
| :-: | :--- | :--- | :--- |
| **1** | **クーポン計算のデプロイ回帰** | `coupon_bug_enabled=true` | クーポン適用時に HTTP 500<br/>ERROR ログ `pricing_calculation_failed` |
| **2** | **決済遅延とリトライ嵐による二重決済** | `payment_latency_ms=20000`<br/>`bypass_idempotency_lock=true` | Cloud Tasks 再配信で 1 注文に複数回請求<br/>ERROR ログ `duplicate_charge_detected` |
| **3** | **VIP 獲得ポイント 0 のサイレント障害** | `silent_loyalty_bug=true` | HTTP 200 のまま獲得ポイントが `0 pt`<br/>ERROR ログなし（`order_accepted` で検知） |

### 各シナリオの動作とエージェントの調査フロー

1. **Scenario 1 — クーポン計算のデプロイ回帰**
   - **実アプリの挙動**: `shop_api/pricing.py` の `_apply_discount_cap` で `ZeroDivisionError` が発生し、見積もり・注文 API が HTTP 500 を返します。
   - **SRE Agent の動き**: ERROR ログ `pricing_calculation_failed`（スタックトレース・`sha`・`revision`）とデプロイ履歴・CodeDoc 知識グラフを突き合わせ、回帰コミットを特定して修正 PR を作成します。
2. **Scenario 2 — 決済ワーカーの遅延とリトライ嵐による二重決済**
   - **実アプリの挙動**: モック決済ゲートウェイが Cloud Tasks の `dispatch_deadline`（15 秒）を超過して再配信が発生し、べき等性ロック（`claims.claim`）を素通りして同一注文に 2 回以上請求します。
   - **SRE Agent の動き**: `duplicate_charge_detected`（`charge_count>=2`、`attempt`）と `X-CloudTasks-TaskRetryCount`、Firestore の請求明細を確認し、クレーム確認順序を戻す修正 PR を作成します。
3. **Scenario 3 — VIP の獲得ポイントが 0 になるサイレント障害（Observability Gap）**
   - **実アプリの挙動**: `compute_loyalty_points` が `except Exception: return 0` で例外をログ無しに握り潰し、HTTP 200 のまま VIP 注文の獲得ポイントが `0 pt` になります。
   - **SRE Agent の動き**: エラーログが出ていないことを確認した上で、`order_accepted` ログの `earned_points=0` と CodeDoc グラフから空の `except` 経路を特定し、構造化ログ出力の追加と倍率テーブル修正の PR を作成します。

> [!TIP]
> ログはすべて**実アプリが実際のリクエストを処理して出力した本物**です。`scenarios/burst` は正常注文 15 件 + 異常経路 5 件を実送信し、Cloud Monitoring の集計待ち（数分）のみを同一スキーマのアラート Push（`shop_common/alerts.py`）で短縮します。

---

## リポジトリ構成

| パス | 役割・内容 |
| :--- | :--- |
| `shop/common` | 共通ライブラリ（Cloud Logging 互換 JSON ログ、フォルトスイッチ、50 商品モデル、アラート合成） |
| `shop/api` | 注文 API（FastAPI: カタログ・試算・注文受付・Cloud Tasks 投入・`/internal/faults`） |
| `shop/worker` | 決済ワーカー（FastAPI: `POST /invoke`、べき等性クレーム、モック決済、ポイント確定） |
| `shop/web` | ストアフロント（50 商品・6 カテゴリ・左サイドバー絞り込み・WOMEN/MEN ルックブック）+ BFF・デモドロワー ⚡ |
| `scenarios/` | シナリオ実行 CLI（`faults` / `burst` / `smoke`） |
| `sre/` | SRE Agent 基盤（`sre-intake` / `sre-webhooks` / `sre-agent` / `sre-orchestrator` / 調査・修正スキル） |
| `swe/` | SWE Agent 基盤（独立 Cloud Run サービス `swe-agent` / `swe-work` キュー / 機能設計・実装スキル・PyPI wheel 同期） |
| `knowledge/` | Spanner Graph 上の CodeDoc 知識グラフ構築・検索クックブック |
| `codedoc_python/` | Python リポジトリの AST / pyright 解析・Spanner Graph インデクサ |
| `infra/` | Terraform 一式（Cloud Run `min_instance_count=0`、Spanner `FREE_INSTANCE` 既定、任意 Datadog 連携） |
| `scripts/` | 運用スクリプト（`demo-ctl.sh`: `local` / `start` / `status` / `pause` / `resume`、`deploy.sh`） |
| `docs/demo-runbook.md` | プレゼンター向けのデモ進行ランブックとトラブルシューティング |

---

## ローカルで動かす（Google Cloud 不要）

```bash
uv venv .venv --python 3.12 && source .venv/bin/activate
uv pip install -e shop/common -e shop/api -e shop/worker -e scenarios -e shop/web

# ローカル起動（shop-web :8080 / shop-api :8081 / shop-worker :8082、インメモリ）
scripts/demo-ctl.sh local
open http://127.0.0.1:8080

# シナリオ 1 のバースト注文をローカル実行（アラート Push は自動スキップ）
python -m shop_scenarios.burst --scenario 1 --api-url http://127.0.0.1:8081

# 停止
scripts/demo-ctl.sh local-stop
```

---

## Google Cloud で動かす・止める

```bash
scripts/demo-ctl.sh start    # terraform apply → 各サービスをデプロイ → スモークテスト
scripts/demo-ctl.sh status   # Cloud Run / Spanner / Firestore / Cloud Tasks と課金状態を確認
scripts/demo-ctl.sh pause    # 有料 Spanner の削除・キュー停止（FREE_INSTANCE なら維持）
scripts/demo-ctl.sh resume   # Spanner 再作成 → CodeDoc 再インデックス → キュー再開
```

待機時のコストは Cloud Run（`min_instance_count=0`, `cpu_idle=true`）・Cloud Tasks・Cloud Logging の無料枠内に収まる設計です。Spanner は `FREE_INSTANCE`（90 日無料）を既定とし、`spanner_instance_type=PROVISIONED`（100 PU）へ切り替え可能です。詳細は [infra/README.md](infra/README.md) を参照してください。

---

## テスト

```bash
source .venv/bin/activate
uv pip install -e shop/common -e shop/api -e shop/worker -e shop/web -e scenarios \
               -e knowledge -e sre/common -e sre/intake -e sre/orchestrator -e sre/agent

# パッケージごとに単体テストを実行（*_it.py の統合テストは実 GCP リソースが必要）
for p in shop/common shop/api shop/worker shop/web scenarios knowledge sre/common sre/intake sre/orchestrator sre/agent; do
  (cd "$p" && python -m pytest -q -p no:cacheprovider -k "not _it")
done

terraform -chdir=infra init -backend=false && terraform -chdir=infra validate
terraform -chdir=infra/datadog init -backend=false && terraform -chdir=infra/datadog test
```

> [!NOTE]
> `uv pip install -e` で path 依存パッケージを入れる際、既存の editable パッケージがキャッシュ済み wheel に置き換わることがあります。`ModuleNotFoundError: shop_common.alerts` 等が出た場合は `uv pip install --reinstall --no-deps -e shop/common -e scenarios -e shop/web` で editable に戻してください。
