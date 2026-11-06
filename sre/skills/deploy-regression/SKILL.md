---
name: deploy-regression
description: デプロイの直後に始まったエラーの原因を、Cloud Run のリビジョン、コミット、PR、変更された関数、スタックトレースの順にたどって確かめる手順。http_5xx アラートのとき、shop-api の pricing_calculation_failed のような ERROR ログが急に増えたとき、入力の deploys に調査ウィンドウ内のリビジョンがあるときに使う。
---

# デプロイ回帰の調査

エラーが新しいリビジョンのデプロイと同時に始まったかを確かめ、そのリビジョンのコミットと PR が変えたコードと、エラーのスタックトレースが指す関数を突き合わせます。Cymbal Store では、`shop-api` のクーポン計算（`shop/api/src/shop_api/pricing.py`）の回帰が HTTP 500 と ERROR ログ `pricing_calculation_failed` として現れるのが代表例です。

## いつ使うか

- `http_5xx` アラートのとき。サービスはアラートの `resource_labels.service_name`（`shop-web`、`shop-api`、`shop-worker` のどれか）です。
- `severity>=ERROR` のログ（`pricing_calculation_failed`、`payment_task_failed` など）が、それまで出ていなかったリビジョンで出始めたとき。
- 入力の `deploys` に、調査ウィンドウ（`window.start` から `window.end`）の中で作られたリビジョンがあるとき。

## 手順

1. **デプロイを並べる。** 入力の `deploys` と、各リビジョンの `pulls` から始めます。`deploys` はサービスごとのリビジョンの一覧で、`name`、`created_at`、`commit_sha_label`（Cloud Run のラベル `commit-sha` の 12 文字）、`full_sha`、`pulls`（そのコミットを含む PR の番号）、`env_changes`（一つ前のリビジョンからの環境変数の変化）を持ちます。`primary` は、インシデントが始まったときに動いていたサービスとリビジョンです。
2. **エラーの始まりとリビジョンを突き合わせる。** `logging/list_log_entries` で、対象サービスのエラーをリビジョンごとに数えます。フィルタの例です。

   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="<サービス>"
   resource.labels.revision_name="<リビジョン>"
   severity>=ERROR
   timestamp>="<window.start>"
   ```

   Cymbal Store の構造化ログには、`jsonPayload.sha`（デプロイされたコミットの SHA。環境変数 `SHOP_SHA`）と `jsonPayload.revision`（`K_REVISION`）が入っています。`jsonPayload.message="pricing_calculation_failed"` のように ERROR ログのメッセージで絞り、`jsonPayload.sha` ごとに件数を数えると、回帰を持ち込んだコミットがログだけからも決まります。あるリビジョンの `created_at` から 10 分以内に始まり、それより前（一つ前のリビジョン）には出ていないエラーは、そのリビジョンを指します。`monitoring/list_timeseries` で `run.googleapis.com/request_count`（`metric.labels.response_code_class="5xx"`）を見て、増え始めた時刻も確かめます。
3. **コミットから PR と変更されたコードへ。** 候補のリビジョンの `full_sha`（ないときは `commit-sha` の 12 文字、または `jsonPayload.sha`）について調べます。
   - `pulls` の PR を `github/pull_request_read`（`method` は `get`、`get_files`、`get_diff`）で読み、題名、マージ時刻、変更されたファイルを記録します。
   - gql スキルのクックブックで、H1 でそのコミットのスナップショットを決め、H2 で変更された関数、H4 で変更されたファイルを引きます。`@base_repo` は `agentic-ecommerce`、`@sha` は 40 文字か先頭の 12 文字です。クエリは `spanner/create_session` で作ったセッションで `spanner/execute_sql_readonly` を呼んで実行します。コミット自身のスナップショットがまだできていなければ、H1 は一番近い祖先のスナップショットを返します。
   - 差分そのものは、`run_in_sandbox` で `git log -p -1 <sha>` を実行して読みます。作業ディレクトリの既定はリポジトリのルートです。サンドボックスでは `safe.directory` が設定済みなので、git はそのまま使えます。`github/get_commit`（`detail` は `full_patch`）でも読めます。
4. **スタックトレースから関数へ。** エラーのログでは、トレースバックが `jsonPayload.message` の 2 行目以降（`logger.exception` の出力）に入っています。いちばん内側の、アプリケーションのフレームを選びます。F5 の前に、コンテナのパスをリポジトリのパスに直します。Cymbal Store のイメージは各プロジェクトを `pip install` しているので、アプリケーションのコードも `site-packages` の下にあります。
   - `/usr/local/lib/python3.12/site-packages/shop_api/<file>` は `shop/api/src/shop_api/<file>` です。
   - `/usr/local/lib/python3.12/site-packages/shop_worker/<file>` は `shop/worker/src/shop_worker/<file>` です。
   - `/usr/local/lib/python3.12/site-packages/shop_common/<file>` は `shop/common/src/shop_common/<file>` です。
   - `/app/shop/<p>/src/…` の形なら、先頭の `/app/` を取ります。
   - それ以外の `site-packages` のフレーム（`fastapi`、`starlette`、`google` など）はサードパーティのライブラリで、グラフにノードはありません。その呼び出し元のフレームを使います。

   直したパスと行番号で、F5 で関数を引きます。`@repo` は入力の `knowledge.snapshot` か、H1 が返したスナップショットです。F5 の関数（またはそれが呼ぶ関数。たとえば `calculate_order_pricing` が呼ぶ `_compute_coupon_discount` と `_apply_discount_cap`）が、H2 の変更された関数に入っているかを確かめます。呼び出し関係は C10 と C11 で引けます。
5. **顧客影響を数える。** 同じ時間帯のエラーの行に出てくる `jsonPayload.request_id` の異なり数が、失敗したリクエストの数です。`jsonPayload.order_id` があれば、注文として受け付けた後に失敗した件数です。`jsonPayload.customer_id`（注文 API の `/v1/orders` と `/v1/cart/quote`）の異なり数が、影響したお客さまの数です。`synthetic_exclusions` に当たるデータは数えません（`never_exclude` の注文は数えます）。

## 根拠として集めるもの

- `RevisionRef`：原因の候補のリビジョンと、その一つ前のリビジョン（`service` と、`deploys` にあるリビジョンの `name` を `revision` に）。
- `CommitRef` と `PrRef`：候補のコミット（40 文字）と、`pulls` の PR。
- `LogRef`：最初のエラーと代表的なエラーのログ（`insertId` と `timestamp`）。`jsonPayload.sha` と `jsonPayload.revision` が候補のリビジョンと一致していることを `summary_ja` に書きます。
- `CodeRef`：F5 で決めた関数（`path`、`line`、`sha`、`qualname`、`role` は `cause`）と、H2 の変更箇所。
- 件数：エラーの件数と始まった時刻、影響した `request_id`、`order_id`、`customer_id` の数。

## 結論の基準

- 仮説の `kind` は `deploy_regression` で、`caused_by_pr` と `caused_by_commit` を埋めます。
- confidence を 0.8 以上にするのは、次の 3 つがすべてそろったときだけです。
  1. 時刻：エラーがリビジョンの `created_at` から 10 分以内に始まり、一つ前のリビジョンでは出ていない（`jsonPayload.sha` が一つ前のコミットのログには例外がない）。
  2. 変更された関数：F5 の関数（またはそれが呼ぶ関数）が、H2 の変更された関数に入っている。
  3. エラー：エラーの内容（たとえば `ZeroDivisionError` と、分母を作る式の変更）が、その変更で説明できる。
- 1 つでも欠けるときは 0.8 未満にし、欠けている点を `next_checks_ja` に書きます。
- 環境変数の変化（`env_changes`）だけで説明がつくときは、`kind` は `configuration` です。
- 時刻が合わないときは、デプロイ回帰を下位の仮説にし、ほかのスキル（`cloud-tasks`、`observability-gap`）の観点で確かめます。
- 推奨は `hotfix` で、`recommendation_note_ja` に直す関数（たとえば `shop/api/src/shop_api/pricing.py` の `_apply_discount_cap`）と、`shop/api/tests` に足す回帰テスト（壊れた入力で 500 ではなく正しい割引額になること）の観点を書きます。修正 PR は `fix-pr` スキルで作ります。
