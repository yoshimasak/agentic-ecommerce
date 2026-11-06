---
name: setup
description: codedoc_python（Python 3 のリポジトリから日本語 Wiki と Cloud Spanner のコードグラフを作るパイプライン）を動かし、グラフに問い合わせるまでの準備です。uv の venv と requirements（pyright を含む）、ルートの .env、gcloud の認証と ADC と quota project、Spanner API と Vertex AI API、IAM ロール、setup spanner、Spanner のリモート MCP サーバーの設定（Claude Code の .mcp.json と .claude/settings.json、Antigravity の .agents/mcp_config.json と agy の CLI）、graph_query_agent の設定、確かめ方とトラブルシューティングを扱います。初回の準備、認証や権限のエラー、MCP がつながらないとき、skill が見えないときに使います。
---

# codedoc_python の環境を用意する

この skill は、codedoc_python を動かし、グラフに問い合わせるまでの準備を順に進めるための要約です。正本は `README.md` の[前提条件](../../../README.md#前提条件)、[セットアップ](../../../README.md#セットアップ)、[設定リファレンス](../../../README.md#設定リファレンス)、[グラフへの問い合わせ](../../../README.md#グラフへの問い合わせ)、[トラブルシューティング](../../../README.md#トラブルシューティング)です。

## 守ること

- `.env` の中身は表示しません。確かめるのは、キーがあるかどうかだけです。
- `.env` はリポジトリのルート（`codedoc_python/`）に 1 つだけ置きます。`graph_query_agent/.env` は作りません。`adk run` がそちらを先に読み、ルートの設定が効かなくなるからです。
- コマンドはリポジトリのルートで実行します。`OUTPUT_DIR` はカレントディレクトリを基準に決まります。
- インスタンスとデータベースを消す `--destroy` は、人が求めたときだけ実行します。
- この作業では `~/.gemini` の下のファイルを書きません。
- プロジェクト ID は `<project>` と書き、人に実際の値を入れてもらいます。

## 1. Python の環境

```bash
cd codedoc_python
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/pyright --version
```

- uv で作った venv には `pip` の実行ファイルがありません。パッケージは `uv pip install --python .venv/bin/python` で入れます。
- `requirements.txt` は版をすべて固定しています。pyright 1.1.414 もここから入り、Node.js を同梱するので、Node.js を別に入れる必要はありません。最後のコマンドは `pyright 1.1.414` と表示します。
- venv を有効にしないときは、`python` の代わりに `.venv/bin/python` を使います。ほかの Python で動かすと、`PATH` にある別の pyright を起動することがあります。
- uv（0.11 系）は、venv を作るときと、`--provision-env`、`evaluate --env` で使います。

## 2. `.env`

```bash
test -e .env || cp .env.example .env         # 既存の .env は残す
grep -E '^[A-Z_]+=.+' .env | cut -d= -f1     # 値の入ったキーの名前だけを表示する
```

対話で作るなら `.venv/bin/python -m graph_generator init` を使います。これも既存の `.env` を上書きしません（上書きは `--force`）。値が空のキーは、未設定と同じに扱われます。主なキーは次のとおりです。すべてのキーは[設定リファレンス](../../../README.md#設定リファレンス)にあります。

| キー | 既定値 | 決まること |
|---|---|---|
| `GOOGLE_CLOUD_PROJECT` | 無し。未設定なら ADC / gcloud の既定のプロジェクト | Gemini、埋め込み、Spanner のプロジェクト。コマンドとエージェントは、使うプロジェクトを起動時に表示します |
| `GOOGLE_CLOUD_LOCATION` | `global` | Gemini を呼ぶ Vertex AI のロケーション |
| `GOOGLE_GENAI_USE_VERTEXAI` | `true`（`.env.example`） | Gemini を Vertex AI 経由で呼びます。未設定だと API キーを求められます |
| `GEMINI_MODEL` | `gemini-3.5-flash` | Wiki トラックと `graph_query_agent` のモデル |
| `SPANNER_INSTANCE` | `codedoc-instance` | インスタンス |
| `SPANNER_DATABASE` | `codedoc-python` | データベース |
| `GRAPH_NAME` | `code_graph_a` | プロパティグラフ。skill のクエリはこの名前で書いてあります |
| `ID_PREFIX` | `a` | ノードとエッジの ID の接頭辞 |
| `OUTPUT_DIR` | `output_docs_pipeline` | 生成物とチェックポイントの置き場 |
| `PY_LSP_MAX_SESSIONS` | `2` | 同時に動かす pyright の数。メモリが足りなければ 1 にします |
| `PEER_REPOS` | 無し | ピアのリポジトリ。`[name=]path` を `:` で区切ります |
| `EMBED_MODEL` / `EMBED_LOCATION` | `text-embedding-005` / `us-central1` | Phase 10 の埋め込みのモデルとロケーション。ロケーションはモデル `HistoryEmbedding` にも使います |
| `HISTORY_EMBED_MODEL` | `text-multilingual-embedding-002` | `setup spanner` が Spanner にモデル `HistoryEmbedding` として登録するモデル。変えたら `setup spanner --skip-instance` をもう一度実行します |
| `GITHUB_TOKEN` | 無し | `history` が GitHub API からプルリクエストと Issue を読むためのトークン。fine-grained トークンなら Pull requests と Issues の読み取り権限を付けます |

## 3. Google Cloud の認証

```bash
gcloud auth login
gcloud config set project <project>
gcloud auth application-default login
gcloud auth application-default set-quota-project <project>
```

| 使う側 | 認証情報 | API の割り当てを請求するプロジェクト（quota project） |
|---|---|---|
| パイプライン | Application Default Credentials（ADC） | ADC の quota project |
| `graph_query_agent` | ADC | ADC の quota project。無ければ使うプロジェクト。サービスアカウントでは送りません |
| Claude Code（`.mcp.json`） | `gcloud auth print-access-token` のトークン（`gcloud auth login` のアカウント） | ヘッダー `x-goog-user-project` の値。シェルの環境変数 `GOOGLE_CLOUD_PROJECT`、無ければ `gcloud config get-value project` |
| Antigravity のアプリと IDE | ADC（`authProviderType: google_credentials`） | ADC の quota project |
| agy の CLI | 登録したときのアクセストークン | 登録したヘッダー `x-goog-user-project` の値 |

- Claude Code のヘッダーは `.env` を読みません。環境変数か gcloud の設定のプロジェクトを使います。
- quota project が無いか、消えたプロジェクトを指していると、`USER_PROJECT_DENIED` になります。

## 4. API と IAM

```bash
gcloud services enable spanner.googleapis.com aiplatform.googleapis.com --project <project>
```

Spanner のリモート MCP サーバーは、Spanner API が有効なら使えます。ロールは次のとおりです。

| 誰が | ロール | 付ける先 |
|---|---|---|
| グラフを読む人とエージェント（Claude Code、Antigravity、`graph_query_agent`、webapp のチャット） | `roles/spanner.databaseReader` と `roles/mcp.toolUser` | データベースとプロジェクト |
| 人の認証情報で読むとき（上に加えて） | `roles/serviceusage.serviceUsageConsumer`（オーナーと編集者は持っています） | quota project |
| パイプラインの書き込みと削除（Phase 8〜10、`crossref`、`history`、`forget`） | `roles/spanner.databaseUser` | データベース |
| `setup spanner` でインスタンスを作るとき | `roles/spanner.admin` | プロジェクト |
| `setup spanner --skip-instance` でデータベースだけを作るとき | `roles/spanner.databaseAdmin` | インスタンス |
| Gemini と埋め込み（Phase 2〜5 と 10、`graph_query_agent`） | `roles/aiplatform.user` | プロジェクト |

モデル `HistoryEmbedding` の `ML.PREDICT`（`history` の埋め込みと、読む側の問いの埋め込み）は、Spanner のサービスエージェントが Vertex AI を呼びます。同じプロジェクトのモデルなら、Spanner が必要な権限を自動で付けます。

webapp を動かすサービスアカウントにも、グラフを読む 2 つのロールと `roles/aiplatform.user` を付けます。

## 5. Spanner

```bash
.venv/bin/python -m graph_generator setup spanner
.venv/bin/python -m graph_generator.setup_spanner_graph --verify
```

- `setup spanner` は、インスタンス（Enterprise エディション、100 PU）、データベース、テーブル、プロパティグラフのうち、無いものを作ります。既存のデータベースには、足りないテーブルとカラムだけを足します。続けて埋め込みのモデル `HistoryEmbedding` を登録し直します。作れなければ `Model creation note:` を出し、ほかは続けます。インスタンスは、ある間ずっと課金されます。
- フラグは `--instance`、`--database`、`--region`（既定 `asia-northeast1`）、`--skip-instance`（インスタンスを作らない）です。
- モジュール形式 `python -m graph_generator.setup_spanner_graph` には、`--project`、`--migrate`（足りないテーブルとカラムを足し、グラフとモデルを作り直す）、`--verify`（テーブル、グラフ、モデルがあるかを確かめる）、`--destroy`（データベースとインスタンスを消す。確認の入力あり）もあります。

## 6. Claude Code の MCP 設定

リポジトリに入っている次の 2 つを使います。秘密は入っていません。

- `.mcp.json`: MCP サーバー `spanner`（`https://spanner.googleapis.com/mcp`）。`headersHelper` が `gcloud auth print-access-token` でトークンを取り、`Authorization` と `x-goog-user-project` のヘッダーを作ります。
- `.claude/settings.json`: 書き込みと管理のツール（`mcp__spanner__execute_sql`、`mcp__spanner__commit`、`mcp__spanner__update_database_schema`、`mcp__spanner__create_database`、`mcp__spanner__create_instance`、`mcp__spanner__update_instance`）を拒否します。

Claude Code は `codedoc_python/` で起動します。この 2 つは起動したディレクトリから読まれます。最初に `.mcp.json` を使ってよいか確認されるので、許可します。仕組みの詳細と、Gemini CLI、Codex、gcloud からの接続は [../gql/references/connect.md](../gql/references/connect.md) にあります。

## 7. Antigravity の MCP 設定

### アプリと IDE

ワークスペースの `.agents/mcp_config.json`（リポジトリに入っています）を読みます。

- `authProviderType: google_credentials` は ADC を使います。手順 3 の `application-default login` と `set-quota-project` が前提です。
- `enabledTools` は、読み取りの `create_session` と `execute_sql_readonly` だけを見せます。
- skill は `.agents/skills/` から読みます。ここは `.claude/skills/` の写しで、`python -m graph_generator skill` が作り直します。写しは手で編集しません。

### agy の CLI

agy の CLI はワークスペースの `.agents/mcp_config.json` を読みません。CLI で使うときは、利用者が自分でサーバーをグローバルに登録します。次は一時的な登録で、アクセストークンは約 1 時間で切れます。

```bash
agy mcp add --header "Authorization: Bearer $(gcloud auth print-access-token)" --header "x-goog-user-project: <project>" spanner https://spanner.googleapis.com/mcp
agy mcp list
agy mcp remove spanner
```

- フラグは名前（`spanner`）の前に書きます（`agy mcp add --help`）。
- トークンは利用者のグローバル設定に入ります。リポジトリのファイルには書かず、表示もしません。この作業から `~/.gemini` の下を書くことはしません。
- この登録には `enabledTools` が無いので、Spanner MCP のツールがすべて見えます。使うのは `create_session` と `execute_sql_readonly` だけです。書き込みを確実に止めるには、データベースのロールを `roles/spanner.databaseReader` だけにします（プロジェクトの `roles/mcp.toolUser` は残します）。
- 使い終えたとき、またはトークンが切れたときは、`agy mcp remove spanner` で消してから登録し直します。

## 8. `graph_query_agent` と webapp のチャット

```bash
adk run graph_query_agent
```

`graph_query_agent` は skill `gql` を読み、Spanner のリモート MCP サーバーで問い合わせる ADK のエージェントです。webapp のチャットも同じエージェントを使います（起動は[グラフへの問い合わせ](../../../README.md#グラフへの問い合わせ)）。設定はルートの `.env` の `GOOGLE_CLOUD_PROJECT`、`SPANNER_INSTANCE`、`SPANNER_DATABASE`、`GRAPH_NAME`、`GEMINI_MODEL` です。起動すると、見ているグラフ、データベース、プロジェクトを `[graph_query_agent]` で始まる行に表示します。

## 9. 動いたことの確かめ方

1. Claude Code を `codedoc_python/` で起動し、`/mcp` に `spanner` がつながって見えることを確かめます。
2. Claude Code に「使える skill を一覧にしてください」と頼み、`gql`、`setup`、`analysis`、`impact` の 4 つが見えることを確かめます。
3. Antigravity の CLI では `agy mcp list` に `spanner` が出ることを確かめ、`cd codedoc_python && agy -p "利用できる skill と MCP サーバーを一覧にしてください" --mode plan` で skill を確かめます。
4. skill `gql` の手順で 1 問流し、行が返ることを確かめます。

## トラブルシューティング

| 症状 | 原因と対処 |
|---|---|
| `USER_PROJECT_DENIED` | quota project が無いか、消えたプロジェクトを指しています。ADC は `gcloud auth application-default set-quota-project <project>`。Claude Code は環境変数 `GOOGLE_CLOUD_PROJECT` か `gcloud config set project <project>` を確かめます |
| MCP の呼び出しが 403 | IAM が足りません。`roles/spanner.databaseReader` と `roles/mcp.toolUser`、人の認証情報なら `roles/serviceusage.serviceUsageConsumer` も付けます |
| MCP の答えに `rows` が無い | 該当する行が 0 件です。Spanner MCP は空の結果に `rows` を返しません |
| 数が文字列で返る | INT64 は文字列で返ります。比べる前に数に直します |
| セッションが見つからない | `create_session` をやり直します |
| Claude Code の `/mcp` に `spanner` が出ない | `codedoc_python/` 以外で起動したか、`.mcp.json` の利用を許可していません。`codedoc_python/` で起動し直し、確認に答えます |
| agy の CLI で `spanner` が見えない | CLI はワークスペースの `.agents/mcp_config.json` を読みません。7 章の「agy の CLI」で登録します |
| agy の CLI の MCP の呼び出しが 401 | 登録したアクセストークンの期限（約 1 時間）が切れました。`agy mcp remove spanner` のあと登録し直します |
| skill が 4 つ見えない、`skill --check` が失敗する | `.agents/skills/` の写しか生成部分が古いです。`.venv/bin/python -m graph_generator skill` を実行します |
| `pyright <版> answered, but codedoc_python is verified with 1.1.414 only` | ツールの venv 以外の Python で動かしました。`.venv/bin/python` で実行し、`PY_LSP_COMMAND` を既定に戻します |
| チャットが API キーを求める | `GOOGLE_GENAI_USE_VERTEXAI` が未設定です。`grep -ci '^GOOGLE_GENAI_USE_VERTEXAI=true$' .env`（件数だけを表示）が 0 なら、`.env` に `GOOGLE_GENAI_USE_VERTEXAI=true` を足します |
| `NOT_FOUND`（インスタンス、データベース、グラフが無い） | 別のプロジェクトかデータベースを見ています。`graph_query_agent` とパイプラインでは、起動時に表示されるプロジェクトの行を確かめ、`.env` の `GOOGLE_CLOUD_PROJECT`、`SPANNER_INSTANCE`、`SPANNER_DATABASE`、`GRAPH_NAME` を直します。`graph_query_agent/.env` があれば、人に確かめてから消します。Claude Code と Antigravity は `.env` を読まないので、エージェントが `create_session` に渡したデータベースのパスを確かめ、正しいパスを伝えます |
| `uv not found on PATH` | uv を入れます |

ほかの症状は[トラブルシューティング](../../../README.md#トラブルシューティング)にあります。
