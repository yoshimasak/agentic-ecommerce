# デモ進行ランブック（プレゼンター向け）

所要時間の目安: 1 シナリオ 5〜8 分。EC サイトの画面は 1 枚のまま、調査結果は GitHub Issue / PR で見せます。

## 画面構成と状態遷移

```mermaid
stateDiagram-v2
  [*] --> Browsing: Cymbal Store を開く
  Browsing --> Cart: カートに追加（サイズ・カラー選択）
  Cart --> Quote: クーポン / ポイント入力（リアルタイム試算）
  Quote --> Ordered: 注文を確定する（202 Accepted）
  Ordered --> Completed: 決済ワーカーが完了通知
  Ordered --> Failed: 決済失敗（在庫・ポイントは戻る）
  Completed --> History: 注文履歴で領収明細を確認

  state "⚡ Demo Drawer（右下）" as Demo {
    [*] --> Inject: シナリオを選ぶ
    Inject --> Burst: 正常 15 件 + 異常 5 件を実送信
    Burst --> Alert: 同一スキーマのアラートを sre-intake へ Push
    Alert --> Issue: GitHub Issue に証拠パッケージ
    Issue --> PR: /draft-fix → 修正 PR
  }
```

## 事前準備（デモ 10 分前）

```bash
scripts/demo-ctl.sh status            # Spanner が ACTIVE、Cloud Run が READY であること
scripts/demo-ctl.sh smoke             # 1 周の注文が completed になること（コールドスタート解消も兼ねる）
scripts/demo-ctl.sh faults clear      # フォルトをすべて OFF
```

GitHub 側は Issue 一覧と Pull Request 一覧のタブを開いておきます。

## 進行例（Scenario 1: クーポン計算のデプロイ回帰）

| 時間 | 操作 | 話すこと |
|---|---|---|
| 0:00 | Cymbal Store でコートをカートに追加し、`VIP20` を適用して試算まで見せる | 普通に動いている EC サイトであること。獲得予定ポイントまでリアルタイム計算 |
| 1:00 | 右下 ⚡ → Scenario 1 を実行 | 「直前のデプロイに回帰が混ざった」設定。裏では本物の注文リクエストが 20 件流れる |
| 1:30 | 再度 `VIP20` を適用 → 「価格計算でエラーが発生しました」 | 顧客視点の実害。ログは Cloud Logging に本物の 500 + スタックトレース |
| 2:00 | GitHub Issues を更新 → SRE Agent の Issue が立つ | アラート → インシデント化 → 調査開始が自動。人間は何もしていない |
| 3:30 | Issue の証拠パッケージを読む | `pricing_calculation_failed` のスタックトレース、`sha` / `revision` の差分、CodeDoc グラフで特定した `_apply_discount_cap` |
| 5:00 | Issue に `/draft-fix` とコメント（または自動） → PR | 隔離サンドボックスで再現テスト → 修正 → テスト追加 → Draft PR。マージは人が判断 |
| 6:30 | ⚡ → 「すべてリセット」 → `VIP20` が通る | 復旧の確認 |

Scenario 2 は注文履歴モーダルの「二重決済の可能性」バッジ、Scenario 3 は「獲得ポイント 0 pt」と
**Cloud Logging に何も出ていないこと**を見せてから Issue に移ります。

## よくあるトラブル

| 症状 | 原因と対処 |
|---|---|
| ⚡ ボタンが出ない | `DEMO_DRAWER_ENABLED=false`、または `/api/demo/scenarios` が 404。shop-web の環境変数を確認 |
| バーストが `running` のまま | Scenario 2 は決済完了を最大 90 秒待つ。`INTAKE_URL` が誤っていると最後の Push で失敗する |
| Issue が立たない | `scripts/demo-ctl.sh status` で `sre-work` キューが PAUSED でないか、`pause` 後なら `resume` を実行 |
| 初回注文が遅い | Cloud Run のコールドスタート。事前に `smoke` を 1 回流す |
