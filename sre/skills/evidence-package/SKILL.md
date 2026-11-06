---
name: evidence-package
description: 調査の結論を EvidenceDraft（サマリ、3つの判断、順位付きの原因仮説、型付きの参照、実行経路、追加確認事項、推奨対応）にまとめる書き方と、合成データを除く規則。どのスキルで調べたときも、結果を返すときに必ず使う。
---

# 証拠パッケージの書き方

調査の結果は `EvidenceDraft` として返します。ホストは参照を一つずつ元のデータと照合し、確かめられたものだけをリンクにして、日本語の証拠パッケージ（GitHub の Issue）を作ります。確かめられなかった参照は「未確認の参照」として文字だけで載り、その件数も数えられます。自由記述に書いた URL やリンクは、リンクになりません。

## いつ使うか

- どのスキルで調べたときも、最後に結果を返すとき。
- 根拠が足りないときや、調べきれなかったときも、わかったことと足りないことを返すとき。

## 手順

1. **対象のデータを絞る。** 入力の `synthetic_exclusions` に当たるデータは、合成データです。たとえば、ログ名 `cymbal-shop-synthetic`、ラベル `synthetic=true`、リクエスト ID `synthetic-check` と `it-synthetic`、Langfuse の環境 `it`、`drill-` などの接頭辞で始まる注文 ID（`conversation_id`）です。これらは件数にも根拠にも入れません。ただし、`never_exclude` に入っている注文は、人が `/investigate` で指定したものなので、除外のパターンに当たっても調査し、数えます。
2. **3つの判断を書く（`judgments`）。**
   - (1) 技術的エラーか顧客影響か（`impact`）。`kind` は `technical_only`（お客さまの注文や体験に影響がない）か `customer_impact` です。件数は `affected_conversations`（影響したお客さまの数。フィールド名は旧 SAKURA 版からの移植で、`customer_id` の異なり数を入れます）、`retries_absorbed`（べき等性クレームが吸収した再試行の数）、`faq_fallbacks`（Cymbal Store では使いません。`null` にします）、`duplicate_replies`（二重決済のあった注文の数）です。数えていない件数は `null` にして、0 と区別します。`explanation_ja` に数え方と根拠を書きます。
   - (2) 単発か継続か（`trend`）。`kind` は `one_off` か `ongoing` です。`first_seen`（最初に起きた時刻）、`still_happening`（`window.end` の直前まで続いているか）、`explanation_ja` を書きます。
   - (3) 再現性（`repro`）。`replayed`（記録から再生したか。Cymbal Store では再生の仕組みが無いので常に false）、`checkpoint`（`null`）、`result_ja`（サンドボックスで単体テストや関数呼び出しにより再現できたか、その結果）、`effort_ja`（再現にかかる手間。たとえば「VIP 会員でクーポン付きの見積もりを 1 回送る」）を書きます。
3. **原因の仮説を順位付きで書く（`hypotheses`、5 件まで）。** `rank` は 1 から始めます。どの仮説にも `title_ja`、`confidence`（0 から 1）、`kind`、`explanation_ja` を書きます。`kind` は `deploy_regression`、`cloud_tasks_retry`、`configuration`、`infrastructure`、`unknown` のどれかです（`langgraph_state` と `ai_asset` は旧 SAKURA 版の値で、Cymbal Store では使いません）。`lg_node` は空文字にします。わかるときは、`caused_by_pr`、`caused_by_commit`（40 文字）、`error_signature`（例外の型と短いメッセージ）も書きます。`caused_by_pr` と `caused_by_commit` は、わからないときも省かずに `null` にします。confidence は根拠の強さで付けます。
4. **根拠を型付きの参照で書く（`evidence`）。** 主張にはすべて参照を付けます。URL は書かず、型ごとのフィールドだけを埋めます。リンクはホストが作ります。

   | 参照 | フィールド | 取り方 |
   |---|---|---|
   | `AlertRef` | `alert_key` | 入力の `alerts` |
   | `SloRef` | `service`、`slo_id` | `shop-web`、`shop-api`、`shop-worker` の `availability` |
   | `LogRef` | `insert_id`、`timestamp` | `logging/list_log_entries` の `insertId` と `timestamp` |
   | `TraceRef` | `trace_id`、`observation_name` | Langfuse のトレース（`langfuse/listObservations`。Cymbal Store では通常使わないので空の一覧でよい） |
   | `CheckpointRef` | `thread_id`、`checkpoint_ns`、`checkpoint_id`、`node` | 旧 SAKURA 版の参照。Cymbal Store では使わないので `checkpoints` は空の一覧にする |
   | `StateDiffRef` | `last_good`、`first_bad` | 旧 SAKURA 版の参照。`state_diff` は `null` にする |
   | `CodeRef` | `path`、`line`、`sha`（40 文字）、`qualname`、`graph_path`、`role` | gql スキルのクックブックと、リポジトリのファイル |
   | `PrRef` | `number` | 入力の `deploys` の `pulls` と GitHub |
   | `CommitRef` | `sha` | 入力の `deploys` の `full_sha`、H2、H5 |
   | `RevisionRef` | `service`、`revision` | 入力の `deploys`（`revision` はリビジョンの `name`） |

   各参照の `summary_ja` に、それが何を示すかを 1 文で書きます。`CodeRef` の `role` は `cause`（原因）、`symptom`（症状が出た場所）、`context`（関連するコード）のどれかです。件数の上限は、`alerts` 20、`logs` 20、`traces` 10、`checkpoints` 10、`code` 15、`prs` 5、`commits` 5、`revisions` 10 です。参照がない種類も空の一覧 `[]` として残し、`state_diff` がないときは `null` にします。
5. **実行経路を書く（`execution_path`、30 件まで）。** 代表的なリクエスト（注文）を 1 つ選んで `example_request_id` に書き、注文の受付から決済の完了までの各段階を時刻の順に、`timestamp`、`service`、`hop_ja`、`attempt`、`status`、`log`（`LogRef`）で並べます。
6. **サマリと推奨対応を書く。**
   - `summary_ja`（200 文字まで）：何が、いつから、どのくらい起きていて、いちばん有力な原因は何か。
   - `since`：事象が始まった時刻。
   - `next_checks_ja`（10 件まで）：人が追加で確かめるとよいこと。
   - `recommendation`：`keep_watching`（経過観察）か `hotfix`（コードの修正）のどちらか 1 つ。`switch_to_faq` と `prompt_rollback` は旧 SAKURA 版の値で、Cymbal Store では使いません。
   - `recommendation_note_ja`：推奨の理由と、具体的な対象（直す関数、足すログや指標、返金が必要な注文など）。推奨は提案で、最終判断と本番の変更は人が行います。

### Datadog（datadog サーバーがあるときだけ）

`datadog` サーバーがないときは、この節を飛ばします。

- 入力の `alerts` のうち、`alert_key` が `datadog:` で始まるものは、Datadog のモニターのアラートです。ほかのアラートと同じく `AlertRef` で引用します。
- 裏付けには、`datadog/search_datadog_monitors`（モニターの状態）、`datadog/search_datadog_slos`（`shop-<svc>-availability` のエラーバジェット）、`datadog/get_datadog_metric`（メトリクスの値）を使います。主な根拠は、これまでどおり Cloud Logging と Cloud Monitoring です。
- SLO は Cloud Monitoring の `SloRef`（`shop-<svc>` の `availability`）で引用します。Datadog の SLO は同じ定義なので、その値は説明の文（`explanation_ja` など）に書きます。

## 根拠として集めるもの

- 主張ごとに、少なくとも 1 つの型付きの参照。
- 件数と時刻は、数えたときの条件（フィルタ、時間帯）と一緒に `explanation_ja` に書く。

## 結論の基準

- 根拠が見つからない項目は、推測で埋めずに `記録なし` と書きます。件数なら `null` にします。
- スキーマのフィールドは、`null` や空の一覧 `[]` にしてでも、すべて書きます。スキーマが必須とするフィールドが欠けていると、ホストは結果を受け付けません。
- お客さまの個人情報（氏名、住所、連絡先、カード情報）は、どのフィールドにも引用しません。注文と顧客は ID（`order_id`、`customer_id`、`request_id`）で示します。
- 参照には、存在を確かめたものだけを書きます。推測した `path:line`、PR の番号、ログの ID は書きません。
- 仮説どうしが矛盾するときは、同じ confidence にせず、根拠の強い方を上にします。
