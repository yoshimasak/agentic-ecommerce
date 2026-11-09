---
name: feature-pr
description: 設計方針に基づき shop/ 配下のコード・テスト（必要なら shop/*/pyproject.toml の PyPI 依存）を実装し、サンドボックスで全テストを通して SweDraft を返す手順。
---

# 機能実装と PR 下書きの作成

ワークスペースのリポジトリ（`<workspace>/repo`）をファイル編集ツールで変更し、隔離サンドボックス（`run_in_sandbox`）で単体テストをすべて通してから `SweDraft` を返します。

## いつ使うか

- `feature-design` スキルで設計方針を固めたあと、実装・テスト・PR 作成を行うとき。

## 手順

1. **変更可能な範囲を守る。**
   - 編集・新規作成してよいのは `shop/` の下の通常ファイル（`shop/common`、`shop/api`、`shop/worker`、`shop/web` のソース・静的ファイル・テスト・`pyproject.toml`）だけです。
   - `.github/`、`infra/`、`sre/`、`swe/`、`scenarios/`、`knowledge/`、リポジトリ直下のファイルは一切編集しません。
   - ファイルのリネーム・移動（`git` 上の削除＋追加）やバイナリファイル追加、実行権限の変更はパッチ規則で拒否されます。一時ファイルは `<workspace>/scratch` に置きます。
2. **新規 Python パッケージが必要な場合（`shop/*/pyproject.toml`）。**
   - `shop/<pkg>/pyproject.toml` の `[project].dependencies` に標準的な PEP 508 PyPI パッケージ指定（例: `"humanize>=4.9.0"`）を追加します。URL 指定（`@ https://...`、`git+`、`file:`）や `[build-system]`・`[tool.uv.sources]` の書き換えはセキュリティ規則で拒否されます。
   - `pyproject.toml` を編集したら、テストを実行する前に必ず **`sync_dependencies` ツール** を呼び出し、ホスト側で `<workspace>/venv` にパッケージの wheel を同期させます（サンドボックス内にはネットワークが無いため、サンドボックス内で `pip install` や `uv` は実行できません）。
3. **コードと単体テストを実装する。**
   - バックエンド API を追加・変更した場合は、必要に応じて `shop/web/src/shop_web/main.py` のプロキシルートも忘れずに追加します。
   - 追加・変更した振る舞いを検証する単体テストを `shop/<p>/tests/test_*.py` に追加します（外部通信を行わずインメモリ実装または `MockTransport` を使用）。
4. **サンドボックスでテストを実行する。**
   - 変更した各パッケージ `<p>`（`common`、`api`、`worker`、`web`）について、`run_in_sandbox` で次を実行して全件通過を確かめます（`shop/common` を変えた場合は全パッケージを実行）。

   ```
   cd <workspace>/repo/shop/<p> && PYTHONPATH=src:../common/src python -m pytest -m "not integration" -q -p no:cacheprovider
   ```

5. **コミットやブランチ作成はせず、`SweDraft` を `finish` ツールで返す。**
   - `title`：64 文字以内の日本語の簡潔な機能名。先頭に `feat:` は付けません（オーケストレータが自動で `feat: ` を付与します）。
   - `summary_ja`：何をどのように実装したかの要約（200 文字以内）。
   - `design_notes_ja`：アーキテクチャ上の設計判断・既存コードとの整合性（1000 文字以内）。
   - `files`：変更・追加したファイルのリポジトリルートからの相対パス一覧。
   - `added_dependencies`：`shop/*/pyproject.toml` に追加した PyPI パッケージ一覧（追加していない場合は `[]`）。
   - `tests_run`：実行したテストコマンドと結果の要約一覧。
   - `risk_ja`：影響範囲・互換性・確認事項。
   - `cannot_implement_reason_ja`：要件が `shop/` 外の変更を必須とする等で実装不能な場合のみ理由を書き、差分は残しません。通常実装時は `null` にします。

## 根拠として集めるもの

- `run_in_sandbox` で全対象パッケージの `pytest` が `exit=0` で通過した実行結果。
- 変更・新規作成したファイルパスの一覧。

## 結論の基準

- 差分が `shop/` 配下（最大 30 ファイル・400,000 バイト）に収まり、追加テストを含む全単体テストが通過しているときだけ実装完了として返します。
