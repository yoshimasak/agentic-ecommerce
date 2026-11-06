---
name: cloud-tasks
description: Cloud Tasks の再配信、べき等性クレームが吸収した再試行、決済ワーカーの処理遅延、二重決済を、shop-worker のログのイベントと Firestore の注文・請求データで数えて切り分ける手順。payment_latency アラートのとき、duplicate_charge アラートのとき、同じ注文に請求が重複したという報告があるときに使う。
---

# Cloud Tasks の再配信と二重決済の調査

shop-api は注文を受け付けると決済タスクを Cloud Tasks のキュー `payments` に積み、shop-worker の `POST /invoke` が 1 回の配信で 1 件の決済（オーソリと売上確定）を処理します。2xx 以外の応答のあと、または `dispatch_deadline`（既定 15 秒。`shop/api/src/shop_api/tasks.py` が `task_dispatch_deadline_s` から設定）の中で応答がないとき、Cloud Tasks は同じタスクを配信し直します。再配信は本来、べき等性クレーム（`shop/worker/src/shop_worker/claims.py`。`claim(order_id)` は 1 注文につき 1 回だけ `True`）が吸収します。再配信が吸収されたのか、待たされたのか、二重に決済されたのかを、ログと Firestore で数えて分けます。

## いつ使うか

- `payment_latency` アラートのとき。shop-worker の処理時間（`run.googleapis.com/request_latencies`）が `dispatch_deadline` に近づき、Cloud Tasks の再配信が増えています。
- `duplicate_charge` アラートのとき。ログベース指標 `logging.googleapis.com/user/duplicate_charge_detected` が 1 件以上になっています。
- 同じ注文で 2 回請求された、という報告があるとき。

## 手順

1. **試行の数を時系列で見る。** `monitoring/list_timeseries` で `metric.type="cloudtasks.googleapis.com/queue/task_attempt_count"` を、キュー `payments`（`resource.labels.queue_id`）に絞り、`metric.labels.response_code`（小文字で、たとえば `ok`、`deadline_exceeded`）ごとに並べます。あわせて `run.googleapis.com/request_latencies`（`resource.labels.service_name="shop-worker"`）の p95 を見て、処理時間が `dispatch_deadline` を超え始めた時刻を確かめます。
2. **配信ごとの結果をログで数える。** `logging/list_log_entries` で shop-worker のログを読みます。各行には `jsonPayload.request_id`、`jsonPayload.order_id`、`jsonPayload.customer_id`、`jsonPayload.attempt`（Cloud Tasks のヘッダー `X-CloudTasks-TaskRetryCount` の値。初回は 0）が付いています。フィルタの例です。

   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="shop-worker"
   jsonPayload.message=~"^(payment_task_received|duplicate_delivery_ignored|duplicate_delivery_in_progress|payment_task_failed|duplicate_charge_detected|payment_task_completed)"
   ```

   イベントの意味です。

   | イベント | 応答 | 意味 |
   |---|---|---|
   | `payment_task_received` | - | 配信を受け取った。`attempt` が 1 以上なら再配信 |
   | `duplicate_delivery_ignored` | 200 `duplicate` | その注文の決済はもう終わっている。再配信をクレームが吸収した |
   | `duplicate_delivery_in_progress` | 409 `in_progress` | 同じ注文を別の試行がまだ処理している。再配信をクレームが吸収した |
   | `payment_task_failed` | 504 `retry` | 決済ゲートウェイが `dispatch_deadline` までに応答しなかった（`cause` は `gateway_timeout`）。請求は記録されず、クレームを返却して Cloud Tasks の再配信を待つ |
   | `duplicate_charge_detected` | 200 | 同じ注文に 2 回以上請求した（`charge_count` が 2 以上）。顧客影響あり |
   | `payment_task_completed` | 200 `completed` | 決済が完了した。`charge_count` と `step_path` を持つ |

   `jsonPayload.step_path` は、その配信が通った段階の並びです。`claim` ではなく `claim_skipped` が入っていれば、クレームを確認せずに決済へ進んでいます（フォルト `bypass_idempotency_lock`、または同じ振る舞いをするコードの変更）。

3. **数え方。**
   - 吸収された再試行は、`duplicate_delivery_ignored` か `duplicate_delivery_in_progress` で答えた配信の数です。
   - `payment_task_failed` は遅延による再配信の原因で、吸収された再試行ではありません。別に数えて報告します。
   - `request_id`（または `order_id`）ごとの `jsonPayload.attempt` の最大値に 1 を足した値が、その注文のタスクが配信された回数です。
   - 二重決済は、`duplicate_charge_detected` の `order_id` の異なり数です。
4. **二重決済を Firestore で確かめる。** 対象の注文ごとに、`firestore/list_documents` で `charges/{order_id}/entries` を読み、エントリ（1 件が 1 回の請求。ドキュメント ID は `auth_code`）の数を数えます。データベースは GOOGLE_CLOUD_PROJECT の `SHOP_FIRESTORE_DATABASE`（`shop` または既定データベース `(default)`）です。2 件以上あれば二重決済です。注文の状態は `firestore/get_document` で `orders/{order_id}` を読むと確かめられます（`status`、`charge_count`、`step_path`）。お客さまの個人情報は根拠に引用しません。

   同じ order_id に請求が2件以上あるときは、配信を処理するかどうかを判定する関数をコードから特定し、H5 でその関数を変更したコミットと PR を確認する。判定する関数とは、クレームを取る関数と、それを呼ぶハンドラのことです。

   配信を受けるルートと、それを処理するハンドラは、gql スキルのクックブックの L7（Cloud Tasks のエンキューと、そのルートとハンドラ）で引けます。そこからコードを読んで、判定する関数（`claims.claim` と `shop_worker.main` の `invoke`）を決めます。
5. **遅れか失敗かを分ける。** `trace/list_traces` と `trace/get_trace` で、その注文の処理時間とサービス間の呼び出し（shop-api → Cloud Tasks → shop-worker → 決済ゲートウェイ → shop-api の `/internal/orders/{order_id}/complete`）を見ます。決済ゲートウェイが遅くて `dispatch_deadline` を超えたのか（`payment_task_failed`）、例外で配信し直されたのか、クレームを待っていたのか（`duplicate_delivery_in_progress`）を分けます。遅延の原因がフォルト `payment_latency_ms` のような設定なら、`kind` は `configuration` です。

## 根拠として集めるもの

- `LogRef`：各イベントの代表的なログ。二重決済なら、同じ `order_id` の試行それぞれ（`attempt` ごと）のログと、`duplicate_charge_detected` のログ。
- 実行経路（`execution_path`）：1 つの `request_id` について、注文の受付（shop-api の `order_accepted`）、キューへの登録、試行ごとの配信、その応答、完了通知を、時刻、サービス、`jsonPayload.attempt`、応答の順に並べたもの。
- 件数：吸収された再試行（`retries_absorbed`）、`payment_task_failed` の件数（別に）、二重決済のあった `order_id` の数（`duplicate_replies` に入れ、`explanation_ja` に二重決済の数であると書く）、影響したお客さま（`customer_id`）の数。
- 二重決済があれば、判定する関数の `CodeRef` と、H5 で見つけた `CommitRef` と `PrRef`。

## 結論の基準

- 吸収された再試行だけで、二重決済も `payment_task_failed` もないときは、顧客に影響のない技術的なエラーです（`impact.kind` は `technical_only`）。仮説の `kind` は `cloud_tasks_retry` です。
- 二重決済が 1 件でもあれば、顧客影響ありです（`impact.kind` は `customer_impact`）。H5 で見つけたコミットが、二重決済が始まる前にデプロイされていれば、そのコミットと PR を `caused_by_commit` と `caused_by_pr` の候補にします。推奨は `hotfix` で、`recommendation_note_ja` にクレームの確認を決済の前に戻すこと（`step_path` に `claim` が入ること）と、該当注文の返金が必要であることを書きます。
- `payment_task_failed` が続くだけで二重決済がないときは、`dispatch_deadline` と決済ゲートウェイの処理時間の関係（`payment_latency_ms` のような設定の変化、`env_changes`）を確かめます。説明がつけば `kind` は `configuration` です。
- `payment_task_failed` 以外の例外が続くときは、そのスタックトレースから `deploy-regression` の手順に進みます。
