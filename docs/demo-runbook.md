# デモ進行ランブック（プレゼンター向け）

所要時間の目安: **1 シナリオあたり 5〜8 分**。EC サイトの画面は 1 枚のまま操作し、SRE Agent による調査レポートと修正提案は **GitHub Issue / Pull Request** 上で見せます。

---

## 1. 画面構成と処理フロー

```mermaid
flowchart LR
  subgraph Store["1. ストアフロント通常操作（Cymbal Store）"]
    B["商品閲覧・絞り込み"] --> C["カート追加<br/>（サイズ・カラー選択）"]
    C --> Q["クーポン・ポイント試算<br/>（POST /api/cart/quote）"]
    Q --> O["注文確定<br/>（202 Accepted）"]
    O --> W["決済ワーカー完了<br/>（注文履歴に反映）"]
  end

  subgraph Demo["2. デモ発火と自律調査・自動修正（右下 ⚡ Demo Drawer → GitHub）"]
    D1["シナリオ選択<br/>（フォルト ON）"] --> D2["注文バースト送信<br/>（正常 15 件 + 異常 5 件）"]
    D2 --> D3["sre-intake へ<br/>即時アラート Push"]
    D3 --> D4["GitHub Issue 作成<br/>（証拠パッケージ投稿）"]
    D4 --> D5["自動で修正検証実行<br/>→ 修正 Draft PR 作成"]
  end

  subgraph SWE["3. 機能開発デモ（GitHub Issue → SWE Agent → GitHub PR）"]
    S1["機能要望 Issue 作成<br/>（swe-agent ラベル付与<br/>または /implement コメント）"] --> S2["swe-agent が知識グラフ解析<br/>＋実装＋pytest 実行"]
    S2 --> S3["機能実装 Draft PR 作成<br/>（swe-agent/issue-N）"]
  end
```

---

## 2. 事前準備（デモ開始 10 分前）

```bash
scripts/demo-ctl.sh status        # Spanner が ACTIVE、Cloud Run が READY であることを確認
scripts/demo-ctl.sh smoke         # 1 周の注文が completed になることを確認（コールドスタート解消）
scripts/demo-ctl.sh faults clear  # フォルトスイッチをすべて OFF に初期化
```

ブラウザでは以下の 3 タブを開いておきます。
1. **Cymbal Store ストアフロント**（`shop-web` の URL）
2. **GitHub Issues 一覧**（`https://github.com/yoshimasak/agentic-ecommerce/issues`）
3. **GitHub Pull Requests 一覧**（`https://github.com/yoshimasak/agentic-ecommerce/pulls`）

---

## 3. シナリオ別進行ガイド

### Scenario 1: クーポン計算のデプロイ回帰（HTTP 500）

| 目安 | 画面操作 | トークポイント |
| :-: | :--- | :--- |
| **0:00** | 商品をカートに入れ、クーポン `VIP20` を適用して試算を表示 | 通常時は割引額と獲得予定ポイントがリアルタイムに計算されることを示す |
| **1:00** | 右下 ⚡ ボタン → **Scenario 1** の「バースト実行」をクリック | 「直前のリリースで価格計算に回帰バグが混入した」状況を再現。裏で実注文 20 件が送信される |
| **1:30** | カートで再度 `VIP20` を適用 → エラー表示を確認 | 顧客視点での実害（HTTP 500）。Cloud Logging には本物のスタックトレースが記録される |
| **2:00** | GitHub Issues タブを更新し、起票された Issue を開く | アラート受信 → インシデント起票 → 調査開始まで人手ゼロで自動実行される |
| **3:30** | Issue 内の「証拠パッケージ」を確認 | `pricing_calculation_failed` のログ・`sha` / `revision`・CodeDoc 知識グラフで特定した `_apply_discount_cap` を確認 |
| **5:00** | GitHub Pull Requests タブで自動起票された修正 PR を確認（手動再実行は `/draft-fix`） | 調査完了後に自動で隔離サンドボックスでの再現テスト作成 → 最小差分修正 → pytest 通過を経て Draft PR が作成される |
| **6:30** | 右下 ⚡ →「すべてリセット」→ カートで `VIP20` が通ることを確認 | フォルト解除後の正常復旧を確認 |

### Scenario 2: 決済ワーカーの遅延とリトライ嵐による二重決済

| 目安 | 画面操作 | トークポイント |
| :-: | :--- | :--- |
| **0:00** | 右下 ⚡ ボタン → **Scenario 2** の「バースト実行」をクリック | 決済ゲートウェイ遅延（20 秒）＋べき等性ロック素通りを注入（決済完了待ちで最大 90 秒） |
| **1:30** | ヘッダーの「注文履歴」を開き、`二重決済の可能性` バッジを確認 | Cloud Tasks の `dispatch_deadline`（15 秒）超過による再配信で、1 注文に複数回請求が発生 |
| **2:30** | GitHub Issues を開き、証拠パッケージの実行経路を確認 | `duplicate_charge_detected` ログ、`X-CloudTasks-TaskRetryCount`、Firestore `charges/{order_id}/entries` の件数が揃って報告される |
| **4:30** | `/draft-fix` で作成された PR の差分を確認 | `shop_worker/main.py` で決済前に `claims.claim(order_id)` を必ず通す修正と回帰テストを確認 |

### Scenario 3: VIP 獲得ポイント 0 のサイレント障害（Observability Gap）

| 目安 | 画面操作 | トークポイント |
| :-: | :--- | :--- |
| **0:00** | 右下 ⚡ ボタン → **Scenario 3** の「バースト実行」をクリック | `silent_loyalty_bug=true` を注入。HTTP ステータスはすべて 200 OK のまま推移する |
| **1:00** | VIP 会員（田中 美咲）で商品をカートに入れ、獲得予定ポイントが `0 pt` になることを確認 | エラー画面も ERROR ログも出ない「サイレント障害（Observability Gap）」の状態 |
| **2:00** | GitHub Issues を開き、SRE Agent の調査結果を確認 | ERROR ログが 0 件であることを確認した上で、正常ログ `order_accepted` の `earned_points=0` と CodeDoc グラフから `compute_loyalty_points` の `except Exception: return 0`（握り潰し）を特定 |
| **4:30** | 修正 PR の差分を確認 | 倍率テーブルのキー修正に加え、例外発生時に構造化ログを出力する改善と回帰テストを確認 |

---

## 4. よくあるトラブルと対処

| 症状 | 原因と対処方法 |
| :--- | :--- |
| 右下の ⚡ ボタンが表示されない | `shop-web` の環境変数 `DEMO_DRAWER_ENABLED=false` になっているか確認する |
| バーストジョブが `running` のまま終わらない | Scenario 2 は決済完了を最大 90 秒待機する。失敗する場合は `INTAKE_URL` の設定を確認する |
| GitHub Issue が起票されない | `scripts/demo-ctl.sh status` で `sre-work` キューが `PAUSED` でないか確認し、停止中なら `scripts/demo-ctl.sh resume` を実行する |
| 初回の注文・試算レスポンスが遅い | Cloud Run（`min_instance_count=0`）のコールドスタート。デモ前に `scripts/demo-ctl.sh smoke` を 1 回実行しておく |
