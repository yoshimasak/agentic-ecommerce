---
name: observability-gap
description: HTTP 200 でエラー率も 0% のまま顧客影響だけが出ている事象（たとえば VIP 会員の獲得ポイントが 0 になる）を、注文の実データ、コードの知識グラフで見つけた握り潰された例外、デプロイ履歴の順に調べ、観測できるようにする修正を提案する手順。loyalty_points_zero アラートのとき、アラートが無いのにお客さまからの問い合わせで /investigate が依頼されたとき、エラー率は正常なのに業務指標が異常なときに使う。
---

# 観測できない障害（Observability Gap）の調査

エラーログもアラートも出ていないのに、お客さまには実害が出ている事象を調べます。Cymbal Store の代表例は、`shop-api` の `compute_loyalty_points`（`shop/api/src/shop_api/pricing.py`）が `except Exception: return 0` で例外をログ無しで握り潰し、VIP 会員の注文が HTTP 200 のまま獲得ポイント 0 で受け付けられるものです。手がかりはエラーログではなく、正常ログに入っている業務値（`order_accepted` の `earned_points`）と、コードの中の「ログを出さずに既定値を返す」経路です。

## いつ使うか

- `loyalty_points_zero` アラートのとき。ログベース指標 `logging.googleapis.com/user/order_accepted_zero_points`（`order_accepted` のうち `earned_points` が 0 の VIP 注文）がしきい値を超えています。
- アラートは無いが、人が `/investigate` に注文 ID を添えて調査を依頼したとき（`trigger` が `manual`）。お客さまからの問い合わせが発端で、`never_exclude` にその注文が入ります。
- `http_5xx` も `severity>=ERROR` のログも増えていないのに、業務指標（ポイント、割引額、注文件数）だけが変わったとき。

## 手順

1. **症状を実データで確かめる。** `logging/list_log_entries` で shop-api の正常ログから業務値を読みます。フィルタの例です。

   ```
   resource.type="cloud_run_revision"
   resource.labels.service_name="shop-api"
   jsonPayload.message="order_accepted"
   jsonPayload.earned_points=0
   timestamp>="<window.start>"
   ```

   `jsonPayload.customer_id`、`jsonPayload.order_id`、`jsonPayload.total_jpy`、`jsonPayload.earned_points` を見て、`earned_points` が 0 の注文がいつから、どの会員ランクで増えたかを確かめます。会員ランクは `firestore/get_document` で `customers/{customer_id}` の `tier` を、注文の内訳は `orders/{order_id}` の `quote`（`earned_points`、`member_tier`、`subtotal_jpy`）を読んで確かめます（データベースは GOOGLE_CLOUD_PROJECT の `SHOP_FIRESTORE_DATABASE`、すなわち `shop` または既定データベース `(default)`）。同じ時間帯に `jsonPayload.message="pricing_calculation_failed"` や `severity>=ERROR` が無いことも記録します。それが「観測できない」ことの根拠です。
2. **ログに出ない経路をコードから探す。** 症状の値（`earned_points`）を作る関数を、gql スキルのクックブックで引きます。F2（名前の一部。たとえば `loyalty`、`points`）と C3（モジュールの関数）で候補を出し、C10 と C11 で `calculate_order_pricing` からの呼び出し関係をたどります。候補の関数は `run_in_sandbox` で `grep -n "except Exception" -A 3 <path>` のように読み、次の形の経路を探します。
   - `except Exception:` や `except KeyError:` の直後に `return 0`、`return None`、`pass` があり、`logger` の呼び出しが無い。
   - 既定値へのフォールバックが、ログにも戻り値にも理由を残さない。
   - 入力の辞書（`_CAMPAIGN_BONUS_MULTIPLIERS` のような倍率表）のキーが、呼び出し側の値（会員ランク `vip`）とずれている。

   見つけた関数は F5 で `path:line` と `qualname` を確かめ、`CodeRef`（`role` は `cause`）にします。
3. **いつから壊れたかをデプロイ履歴で確かめる。** H5 でその関数を変更したコミットと PR を引き、入力の `deploys` の `created_at` と、手順 1 で見つけた `earned_points` が 0 になり始めた時刻を比べます。`deploy-regression` の H1 と H2 で、調査ウィンドウ内のリビジョンのコミットがその関数を変えたかも確かめます。コードの変更が無いのに始まったときは、`env_changes` とフォルトスイッチ（Firestore の `ops/faults`。`silent_loyalty_bug` のような値）を確かめます。
4. **影響を数える。** 手順 1 のフィルタで、`customer_id` の異なり数（影響したお客さま）、`order_id` の数（影響した注文）、本来付くはずだったポイントの合計（`subtotal_jpy` と会員ランクの基本レート `TIER_POINT_RATES` から見積もり、見積もりであると書く）を出します。`synthetic_exclusions` に当たるデータは数えません（`never_exclude` の注文は数えます）。
5. **観測できるようにする修正を設計する。** 原因の関数を直すだけでなく、同じ種類の障害が次は見えるようにします。
   - 空の `except` を、構造化ログ付きに変える。例外を飲み込んで既定値を返すなら `logger.warning("loyalty_points_fallback", extra={"member_tier": ..., "cause": repr(exc)})` のように理由を残し、業務として許容できない失敗なら `logger.exception(...)` の後に再送出して HTTP 500 にする。どちらにするかは `recommendation_note_ja` に理由とともに書きます。
   - 正常ログの業務値からログベース指標を作る。`order_accepted` で `earned_points` が 0 かつ `member_tier` が `vip` の件数を数える指標 `order_accepted_zero_points` と、そのアラートポリシーを提案します（指標の定義は `infra/` の担当なので提案にとどめます）。
   - 回帰テストは `shop/api/tests` に足します。倍率表のキーが会員ランクの全種類をカバーすること、フォールバック時に WARNING ログが出ること（`caplog`）、VIP の通常注文で `earned_points` が 0 より大きいことを確かめます。

## 根拠として集めるもの

- `LogRef`：`earned_points` が 0 の `order_accepted` の代表的なログ（最初の 1 件と直近の 1 件）。同じ時間帯に ERROR ログが無いことは `explanation_ja` に、確かめたフィルタとともに書きます。
- `CodeRef`：例外を握り潰す関数（`role` は `cause`）と、それを呼ぶ関数（`role` は `symptom`。たとえば `calculate_order_pricing`）、ずれているデータ（倍率表）の定義箇所（`role` は `context`）。
- `CommitRef` と `PrRef`：H5 で見つかった、その関数を最後に変えたコミットと PR。無ければ空の一覧にします。
- `RevisionRef`：症状が始まったときに動いていたリビジョン（`primary`）。
- 件数：影響したお客さまの数（`affected_conversations` に入れ、`explanation_ja` に顧客数であると書く）、影響した注文の数、失われたポイントの見積もり。

## 結論の基準

- 例外を握り潰す経路が症状の値を直接作っていて、実データで症状が確かめられたときは、仮説の `kind` は、調査ウィンドウ内のデプロイがその関数を変えていれば `deploy_regression`（`caused_by_pr` と `caused_by_commit` を埋める）、フォルトスイッチや環境変数で説明がつけば `configuration`、どちらでもなければ `unknown` にし、`explanation_ja` に「ログの無い例外処理による観測できない障害」であることと、その根拠を書きます。
- `impact.kind` は `customer_impact` です。HTTP 200 で返っていても、お客さまに約束した値（ポイント）が付いていなければ顧客影響です。
- 推奨は `hotfix` です。`recommendation_note_ja` に、直す関数、ログの追加方針（WARNING で既定値を記録するか、再送出して失敗にするか）、ログベース指標 `order_accepted_zero_points` の提案を書きます。
- 実データで症状を確かめられないとき（該当する注文が無い、`earned_points` が 0 になるのは注文金額 0 の正当な場合だけ、など）は、confidence を下げ、`next_checks_ja` に確かめ方（対象の会員ランク、期間、問い合わせの注文 ID）を書きます。
