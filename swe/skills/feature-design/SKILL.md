---
name: feature-design
description: GitHub Issue の機能要件を読み取り、Spanner Graph のコード知識グラフ（gql / impact スキル）とリポジトリの実装を調査して、Cymbal Store（shop/）に対する安全で一貫した変更方針を立てる手順。SWE エージェントが実装を始める最初に必ず使う。
---

# 機能要件の調査と設計

GitHub Issue に書かれた機能追加・改善要件を満たすために、既存の Cymbal Store（`shop/common`、`shop/api`、`shop/worker`、`shop/web`）の構造と影響範囲を正確に把握してから設計します。

## いつ使うか

- Issue に `swe-agent` ラベルが付与されたとき、または `/implement` で機能実装が依頼されたときの最初の段階。

## 手順

1. **Issue とスレッドの全文を確認する。**
   - 入力プロンプトに含まれる Issue タイトル・本文・既存コメントを読み、求められている機能要件・UI 仕様・API 仕様・受け入れ条件を整理します。
   - 関連する Issue や PR 番号が本文で言及されている場合は、`github` MCP サーバーの読み取りツールで内容を確認します。
2. **コード知識グラフ（`gql` / `impact` スキル）で既存構造と影響範囲を調べる。**
   - 入力の `knowledge.database` と `knowledge.snapshot` を使い、`spanner/create_session` → `spanner/execute_sql_readonly` で関連するルート（`ApiRoutes`）、クラス（`Classes`）、メソッド呼び出し（`MethodCalls`）を調べます。
   - 既存のモデルや関数シグネチャを変更する場合は、`impact` スキルで呼び出し元を網羅し、破壊的変更が起きないことを確認します。
3. **対象パッケージの役割分担を守る。**
   - `shop/common`（`shop_common`）：複数サービスで共有する Pydantic モデル、カタログ定義（`CATALOG`）、認証・ログ共通処理。
   - `shop/api`（`shop_api`）：FastAPI バックエンド（`/v1/*`）。インメモリ実装（`SHOP_IN_MEMORY=1` / 単体テスト用）と Firestore 実装の両方が同じインターフェースで動くように保ちます。
   - `shop/worker`（`shop_worker`）：Cloud Tasks 経由の非同期決済ワーカー。
   - `shop/web`（`shop_web`）：ストアフロント BFF（`/api/*` プロキシ）とバニラ JS + CSS の静的フロントエンド（`shop/web/static/{index.html,styles.css,app.js}`）。
4. **フロントエンドとセキュリティの必須規約を守る。**
   - `shop/web/static/app.js` では XSS 防止のため `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write` の使用が単体テスト（`shop/web/tests/test_web.py`）で厳格に禁止されています。DOM 構築には必ず `document.createElement`、`textContent`、`setAttribute`、`appendChild`、`replaceChildren` を使います。
   - インラインスクリプトやインラインイベント属性（`onclick=` 等）は CSP（`script-src 'self'`）で遮断されるため使わず、`app.js` 内の `addEventListener` で実装します。
   - UI デザインは国内アパレル EC のフラットで落ち着いた組版（ピル型バッジ `border-radius: 999px` の乱用や過剰な装飾を避け、実直で自然な日本語表記）を維持します。

## 根拠として集めるもの

- 変更対象となるファイルパスと既存クラス・関数の一覧。
- 新規パッケージ追加（`shop/*/pyproject.toml`）の要否。既存ライブラリ（標準ライブラリ、`fastapi`、`pydantic`、`httpx`）で完結する場合は不要な外部依存を増やしません。

## 結論の基準

- 要件を満たす最小かつ保守性の高い変更箇所が決まり、テスト計画（どの `shop/<p>/tests/test_*.py` に何を足すか）が明確になったら `feature-pr` スキルの実装手順へ進みます。
