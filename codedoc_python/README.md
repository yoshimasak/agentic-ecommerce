# CodeDoc — Python リポジトリの日本語 Wiki とコードグラフを生成する

フレームワークを使わない Python 3 のリポジトリから、日本語 Wiki と Cloud Spanner 上のコードグラフを作るツールの、導入・設定・実行・運用マニュアルです。
内部構造は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)、呼び出し先を確定する仕組みは [docs/LSP_RESOLUTION.md](docs/LSP_RESOLUTION.md)、グラフの中身は [docs/GRAPH_SCHEMA.md](docs/GRAPH_SCHEMA.md)、配布物とリポジトリをまたぐ扱いは [docs/CROSS_PROJECT.md](docs/CROSS_PROJECT.md) に分けています。
本書は「どう使うか」だけを扱い、「なぜそうなっているか」は扱いません。

- [これは何か](#これは何か)
- [前提条件](#前提条件)
- [セットアップ](#セットアップ)
- [設定リファレンス](#設定リファレンス)
- [CLI リファレンス](#cli-リファレンス)
- [パッケージマネージャー対応](#パッケージマネージャー対応)
- [環境のプロビジョニング](#環境のプロビジョニング)
- [ピアリポジトリ](#ピアリポジトリ)
- [出力](#出力)
- [鮮度とレジューム](#鮮度とレジューム)
- [グラフへの問い合わせ](#グラフへの問い合わせ)
- [トラブルシューティング](#トラブルシューティング)
- [リポジトリ構成](#リポジトリ構成)

## これは何か

CodeDoc は Python 3 のソースツリー（`.py`）を読み、2 つの成果物を作ります。ひとつは Gemini が書く日本語 Wiki です（ファイル要約、ディレクトリ要約、機能トピック別のドキュメント）。もうひとつは Cloud Spanner のプロパティグラフです（ファイル・クラス・関数とメソッドのノードと、確定できた呼び出し・継承・import のエッジ）。コーディングエージェントは skill `gql` に従い、Google の Spanner リモート MCP サーバーを通してグラフに GQL を投げます。Web UI のチャットでは `graph_query_agent` が同じ skill とサーバーで答えます（[グラフへの問い合わせ](#グラフへの問い合わせ)）。

呼び出し先は pyright（Microsoft の Python 言語サーバー）で確定します。uv、Poetry、PDM、Hatch、Pipenv、Conda、pixi、setuptools、pip のプロジェクトについて、ファイルだけを読んで各パッケージの環境を見つけます。パッケージマネージャーやプロジェクトのコードは実行しません。Django などのフレームワークの規約は解釈しません。ただし Phase 1.7 のフレームワーク層が、LangGraph のグラフ、FastAPI のルート、Cloud Tasks の送り先、外部リソースの名前のうちリテラルで書かれたものを、呼び出しのエッジとは別の表に書きます。

| ドキュメント | 内容 |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 構成要素とデータの流れ、フェーズ表、チェックポイントの設計、問い合わせの経路、設計判断 |
| [docs/LSP_RESOLUTION.md](docs/LSP_RESOLUTION.md) | Phase 1.6。環境の発見、pyright のセッション、Python の実行時規則による確認、検証の数字 |
| [docs/GRAPH_SCHEMA.md](docs/GRAPH_SCHEMA.md) | Spanner のノード表・エッジ表、行の具体例、ID 規則、GQL クエリ集 |
| [docs/CROSS_PROJECT.md](docs/CROSS_PROJECT.md) | 1 リポジトリ内の複数の配布物、ピアリポジトリ、`crossref` によるリポジトリ間エッジ |

## 前提条件

| 項目 | 要件 |
|---|---|
| Python | ツールの実行に 3.12 以上。venv は uv で 3.13 を指定して作る |
| uv | 0.11 系。venv の作成に使う。`--provision-env`、`evaluate --env`、実行時オラクルでも使う。通常の解析では使わない |
| pyright | `pyright[nodejs]==1.1.414`。`requirements.txt` に入っており、Node.js を同梱するので別に Node.js を入れる必要はない。Phase 1.6 は `pyright-langserver --stdio` を起動する |
| Google Cloud | プロジェクト、`gcloud` CLI、Application Default Credentials（`gcloud auth application-default login`） |
| Vertex AI | `aiplatform.googleapis.com` を有効化。Gemini（既定 `gemini-3.5-flash`）と埋め込みモデルを使う。Phase 10 は `EMBED_MODEL`（既定 `text-embedding-005`）、履歴層は Spanner に登録するモデル `HistoryEmbedding`（`HISTORY_EMBED_MODEL`、既定 `text-multilingual-embedding-002`） |
| Cloud Spanner | `spanner.googleapis.com` を有効化。`setup spanner` は Enterprise エディション 100 PU のインスタンスを作る（プロパティグラフに必要。存在する間は課金される） |
| git | `history` だけが使う。対象は履歴をすべて取得したチェックアウトで、浅いクローンは使えない |
| GitHub | 任意。`history` は `GITHUB_TOKEN` があれば GitHub API でプルリクエストと Issue を読む。fine-grained トークンには Pull requests と Issues の読み取り権限が要る（GitHub のドキュメント、2026-11-03 に確認） |
| 解析対象の環境 | 任意。各パッケージの venv などがあれば、サードパーティへの呼び出しを配布物名付きの `external` として確定できる。無くても動く（[パッケージマネージャー対応](#パッケージマネージャー対応)） |

## セットアップ

```bash
git clone <repository-url>
cd codedoc_python
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
source .venv/bin/activate
pyright --version                         # pyright 1.1.414 と表示される

gcloud auth application-default login
gcloud services enable aiplatform.googleapis.com spanner.googleapis.com

python -m graph_generator init            # 対話で .env を生成（既存の .env は --force で上書き）
# または: cp .env.example .env して編集

python -m graph_generator setup spanner   # インスタンス + DB + テーブル + プロパティグラフ
```

`python -m graph_generator` の各コマンドは `OUTPUT_DIR` をカレントディレクトリ基準で解決するので、必ずリポジトリのルートで実行します。venv を有効にしない場合は `python` の代わりに `.venv/bin/python` を使います。

`.env` はリポジトリのルートに 1 つだけ置きます。パイプライン、`graph_query_agent`、webapp はすべてこのファイルを読みます。`graph_query_agent/.env` は作らないでください（`adk run` がそちらを優先して読み、ルートの設定が効かなくなります）。

既存の DB を新しいスキーマに追随させるだけなら次を使います。不足しているテーブルとカラムだけを足し、プロパティグラフを作り直します。データは消えません。

```bash
python -m graph_generator.setup_spanner_graph --migrate
```

## 設定リファレンス

設定はすべてルートの `.env` から `graph_generator/config.py` が読みます。`graph_query_agent/config.py` も同じ名前のキーを読みます。「コード定数」と書いた行は `.env` では変えられません。空のキーは未設定として扱います。

**GCP**

| キー | 既定値 | 変わること |
|---|---|---|
| `GOOGLE_CLOUD_PROJECT` | 未設定（ADC / gcloud の既定のプロジェクトを使う） | Gemini・埋め込み・Spanner の接続先プロジェクト。パイプラインと `graph_query_agent` が同じこの設定を読み、使うプロジェクトを起動時に表示する |
| `GOOGLE_CLOUD_LOCATION` | `global` | Gemini 呼び出しの Vertex AI ロケーション |
| `GOOGLE_GENAI_USE_VERTEXAI` | `true`（`.env.example`） | Gemini クライアントを Vertex AI 経由にする。未設定だと API キーを要求される |
| `GCE_METADATA_MTLS_MODE` | `none`（`.env.example`） | GCE 上で mTLS 起因の SSL エラーが出るときの回避策 |

**Gemini**

| キー | 既定値 | 変わること |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.5-flash` | Phase 2〜5 のモデル。`graph_query_agent` のモデルも同じキーで決まる |
| `GEMINI_CONCURRENCY` | `100` | Gemini の同時リクエスト数。429 が続くなら 10〜30 に下げる |
| `MAX_OUTPUT_TOKENS` | `8192` | 1 リクエストの出力上限。thinking も消費するので、下げすぎると空応答になる |

**Spanner・グラフ**

| キー | 既定値 | 変わること |
|---|---|---|
| `SPANNER_INSTANCE` | `codedoc-instance` | 書き込み・検証・問い合わせ先のインスタンス |
| `SPANNER_DATABASE` | `codedoc-python` | 同データベース。ほかの CodeDoc の既定 DB とは別にしてある |
| `GRAPH_NAME` | `code_graph_a` | プロパティグラフ名。どのグラフも同じ表を読むので、名前を変えても行は分かれない |
| `ID_PREFIX` | `a` | 全ノード・エッジ ID の接頭辞。変えると別の ID で書くが、行は同じ表に入り、どのグラフにも見える |
| `EMBED_CONCURRENCY` | `20` | Phase 10 で同時に投げる埋め込みバッチ数 |
| `SPANNER_BATCH_SIZE`（コード定数） | `5000` | 1 ミューテーションに詰める行数 |
| `EMBED_MODEL` | `text-embedding-005` | Phase 10 が Files / Classes / Modules を埋め込む Vertex AI のモデル |
| `EMBED_LOCATION` | `us-central1` | Phase 10 の埋め込みと、モデル `HistoryEmbedding` の Vertex AI のロケーション |
| `HISTORY_EMBED_MODEL` | `text-multilingual-embedding-002` | `setup spanner` が Spanner にモデル `HistoryEmbedding` として登録する Vertex AI のモデル。`history` がプルリクエストと Issue を、読む側が問いの文章を `ML.PREDICT` で埋め込む。変えたら `setup spanner --skip-instance` で登録し直す |
| `EMBED_BATCH_SIZE`（コード定数） | `20` | Phase 10 の 1 バッチのテキスト数 |

**GitHub（`history`）**

| キー | 既定値 | 変わること |
|---|---|---|
| `GITHUB_TOKEN` | 未設定 | 設定すると `history` が GitHub API からプルリクエストと Issue を読む。未設定なら警告を 1 行出し、git から読める行だけを書く |

**pyright と解決（Phase 1.6）**

| キー | 既定値 | 変わること |
|---|---|---|
| `PY_LSP_COMMAND` | `pyright-langserver --stdio` | 起動する言語サーバーのコマンド（単純な名前の探し方は [LSP_RESOLUTION](docs/LSP_RESOLUTION.md#34-セッションの寿命)） |
| `PY_LSP_INDEX_TIMEOUT` | `300` | サーバーの準備完了を待つ秒数 |
| `PY_LSP_REQUEST_TIMEOUT` | `15` | 1 リクエストの秒数。超えたサイトは `unresolved`（理由 `timeout`） |
| `PY_LSP_MAX_SESSIONS` | `2` | 同時に動かす pyright の数。メモリが足りなければ 1 にする |
| `PY_LSP_PYTHON_VERSION` | 未設定 | 解析対象の Python の版（例 `3.12`）。未設定なら各パッケージの環境の版、無ければ `requires-python` の下限、無ければ 3.12 |
| `PY_LSP_PLATFORM` | `Linux` | 解析対象のプラットフォーム（`Linux` / `Windows` / `Darwin`） |
| `POSSIBLY_CALLS_MAX_CANDIDATES` | `5` | 未確定の呼び出しを `PossiblyCalls` に展開する候補数の上限。超えると張らない |

**環境の発見（Phase 1）**

| キー | 既定値 | 変わること |
|---|---|---|
| `PY_ENV_INTERPRETER` | 未設定 | すべてのパッケージに使う環境のディレクトリ（venv などの prefix）。設定すると発見を飛ばす |
| `PY_ENV_UNITS` | 未設定 | パッケージ（ユニット）の定義を上書きする JSON のパス（[パッケージマネージャー対応](#パッケージマネージャー対応)） |
| `PY_ENV_PROVISION` | `0` | `1` にすると毎回 `--provision-env` を付けたのと同じになる |
| `PEER_REPOS` | 未設定 | ピアリポジトリ。`[name=]path` を `:`（Windows では `;`）で区切る（[ピアリポジトリ](#ピアリポジトリ)） |

**スキャンと出力**

| キー | 既定値 | 変わること |
|---|---|---|
| `OUTPUT_DIR` | `output_docs_pipeline` | 生成物とチェックポイントの置き場。webapp も同じ変数を読む |
| `SOURCE_EXTENSIONS`（コード定数） | `.py` | スキャン対象の拡張子。`.pyi` は読まない |
| `SKIP_DIRS`（コード定数） | `.git` `.hg` `.svn` `.venv` `venv` `env` `__pycache__` `build` `dist` `.tox` `.nox` `.mypy_cache` `.pytest_cache` `.ruff_cache` `node_modules` `site-packages` `__pypackages__` `.eggs` | 走査しないディレクトリ。`.` で始まるディレクトリ、`*.egg-info`、`pyvenv.cfg` か `conda-meta/` を持つディレクトリ（環境）も飛ばす |

## CLI リファレンス

すべて `python -m graph_generator <command>` の形式です。

| コマンド | フラグ | 動作 | 実行フェーズ |
|---|---|---|---|
| `init` | `--force` | 対話で `.env` を生成 | なし |
| `setup spanner` | `--instance` `--database` `--region`（既定 `asia-northeast1`） `--skip-instance` | インスタンス・DB・テーブル・プロパティグラフと、埋め込みのモデル `HistoryEmbedding` を作る。既存の DB は差分だけ足し、グラフとモデルは作り直す。モデルを作れないときは `Model creation note:` を出して続ける | なし |
| `analyze [target_dir]` | 共通フラグ、解決フラグ | Wiki 生成、`pipeline_data.pkl` の保存、グラフ生成を続けて行う | 1, 1.5, 2〜6, 1.6, 1.7, 8〜10 |
| `generate wiki [target_dir]` | 共通フラグ | Wiki のみ。終了時に `pipeline_data.pkl` を保存 | 1, 1.5, 2〜6 |
| `generate graph [target_dir]` | 共通フラグ、解決フラグ | グラフのみ。`pipeline_data.pkl` があれば読み、変わったファイルだけ抽出し直す | 1, 1.5（変更分）, 1.6, 1.7, 8〜10 |
| `crossref` | `--dry-run` | 投入済みの全リポジトリからリポジトリ間エッジを導出し、`crossref_report.json` を書き、書くエッジがあれば Spanner に書く。`--dry-run` は Spanner に書かない（`crossref_report.json` は書く） | なし |
| `validate` | なし | テーブル別の行数、リポジトリ別のノード数、孤立エッジ、リポジトリ間の結合度を表示 | なし |
| `forget <repo>` | `--yes` | リポジトリ `repo` のノードと、それに触れるエッジ（リポジトリ間のエッジを含む）を Spanner から消す。先に表ごとの行数を表示し、`yes` の入力を待つ。`yes` 以外の入力か、閉じた標準入力なら何も消さず、終了コード 1 を返す。確認の直後に `repo` を完成したスナップショットとして指す `Commits.snapshot` の印を空にし（行が残っていないときも）、エッジ、ノードの順に消す。途中で止まっても端の無いエッジは残らず、印の無い部分的なスナップショットも残らない。同じコマンドをもう一度実行すれば残りを消す。`OUTPUT_DIR` の下は消さない | なし |
| `history <target_dir>` | `--repo-name` `--rev`（既定 `HEAD`） `--max-commits`（既定 `200`） `--indexed SHA` `--github OWNER/NAME` | git の最初の親だけをたどった履歴（first-parent）を新しい順に読み、コミット（Commits）、件名が名指すプルリクエスト（PullRequests）、その間のエッジを Spanner に書く。スナップショットが完成したコミットには、変えたファイル・クラス・関数へのエッジも書く。`GITHUB_TOKEN` があれば GitHub API のプルリクエストが同じ番号のものを置き換え、Issue（Issues）と、閉じるキーワードのエッジ（PullRequestClosesIssue）も書く。トークンが無いか API が使えないとき（401、403、429、5xx、接続エラー）は `[History] GitHub skipped:` の警告を 1 行出し、git の行だけを書いて終了コード 0 で終わる。最後にプルリクエストと Issue をモデル `HistoryEmbedding` で埋め込む。浅いクローン、失敗した git コマンド、たどった中に無い `--indexed`、`OWNER/NAME` の形でない `--github` は、何も書かずに終了コード 2 で止まる | なし |
| `skill` | `--check` | skill `gql` のスキーマの参照（`references/schema.md`）と本文の生成部分を `NODE_SPEC` / `EDGE_SPEC` から作り直し、4 つの skill を `.claude/skills/` から `.agents/skills/` へ同じ内容で写す。`--check` は何も書かず、古いところがあれば終了コード 1 を返す。GCP 不要 | なし |
| `evaluate` | `--fixture iryo-kanri-system\|py_layouts\|multi_repo\|all`（既定 `all`） `--env` `--dump-edges` `--quiet-misses` | フィクスチャに対する精度評価。GCP 不要。`--env` は環境を用意してから評価する。`--dump-edges` は導出したエッジを作業ディレクトリの `edges.json` に書く。`--quiet-misses` は外れたケース、QA の外れ、リポジトリ間エッジの差分の一覧を出さない（ゲートの行と誤りの行は常に出る） | 1, 1.5, 1.6 とノード・エッジ導出 |

共通フラグ（`analyze`、`generate wiki`、`generate graph`）:

| フラグ | 意味 |
|---|---|
| `target_dir` | 解析対象ディレクトリ（1 リポジトリ）。`--repos` を使うときは省略できる |
| `--repo-name NAME` | グラフ上のリポジトリ名。既定はディレクトリ名 |
| `--repos MANIFEST` | 複数リポジトリを順に処理するマニフェスト。並んだリポジトリは互いにピアになる |
| `--revision SHA` | `analyze` と `generate graph` だけ。対象ディレクトリをコミット `SHA` のスナップショットとして、リポジトリ `<repo>@<SHA の先頭 12 桁>` に投入する（`<repo>` は `--repo-name` かディレクトリ名）。`SHA` は 40 桁の小文字の 16 進。短い SHA や大文字、`--repos` との併用は終了コード 1 で止まる（[リビジョンのスナップショット](#リビジョンのスナップショット)） |

解決フラグ（`analyze`、`generate graph`）:

| フラグ | 意味 |
|---|---|
| `--peer [name=]path` | ピアリポジトリ。繰り返し指定できる。`name` の既定はディレクトリ名。`--repos` の他のリポジトリ、`--peer`、`PEER_REPOS` の順に並ぶ。1 つの名前を 2 つのパスに付けたとき（マニフェストの名前の重複を含む）、1 つのパスに 2 つの名前を付けたとき、取り込むリポジトリ自身をピアにしたとき、パスが空か存在しないときは、終了コード 1 で止まる |
| `--provision-env` | サードパーティのホイールを uv で入れてから解決する（[環境のプロビジョニング](#環境のプロビジョニング)）。`PY_ENV_PROVISION=1` と同じ |

`forget` のフラグ:

| フラグ | 意味 |
|---|---|
| `repo` | 消すリポジトリの名前。グラフの `repo` の値をそのまま書く（`web`、スナップショットなら `web@0123456789ab`）。`validate` の `Nodes by repo` に出る名前と同じ |
| `--yes` | 確認の入力を省く。スクリプトから実行するとき用 |

`history` のフラグ:

| フラグ | 意味 |
|---|---|
| `target_dir` | git のチェックアウトのルート |
| `--repo-name NAME` | グラフ上の元のリポジトリ名（`Commits.repo`）。既定はディレクトリ名。スナップショットの名前は、これに `@<sha12>` を付けたもの |
| `--rev REV` | たどり始めるコミット。既定 `HEAD` |
| `--max-commits N` | たどるコミットの数。新しい方から数える。既定 `200` |
| `--indexed SHA` | コミット `SHA` のスナップショット `<repo>@<SHA の先頭 12 桁>` を投入し終えたものとして、`Commits.snapshot` に印を付ける。`SHA` は 40 桁の小文字の 16 進で、たどったコミットの中にあること。前の実行で付けた印は残る |
| `--github OWNER/NAME` | GitHub API で読むリポジトリ。既定は `origin` のリモートが GitHub のときのリポジトリ。git から読んだプルリクエストの `url` もこのリポジトリで作る |

Spanner のインフラ操作はモジュール形式でも実行できます。

```bash
python -m graph_generator.setup_spanner_graph [--project P] [--region R] [--instance I] [--database D] [--skip-instance]
python -m graph_generator.setup_spanner_graph --migrate   # 不足テーブル・カラムの追加と、グラフ・モデルの作り直し
python -m graph_generator.setup_spanner_graph --verify    # テーブル・グラフ・モデルの存在確認
python -m graph_generator.setup_spanner_graph --destroy   # DB とインスタンスを削除（確認入力あり）
```

### 実行レシピ

```bash
# 1 リポジトリをフルで（Wiki + グラフ + 埋め込み）
python -m graph_generator analyze /path/to/repo
python -m graph_generator validate

# ドキュメントだけ
python -m graph_generator generate wiki /path/to/repo

# グラフだけ（Wiki 生成済みなら要約もノードに載る）
python -m graph_generator generate graph /path/to/repo

# コミットのスナップショット（リポジトリ web@<SHA の先頭 12 桁>）。対象はそのコミットを書き出したディレクトリ
python -m graph_generator generate graph /path/to/export --repo-name web --revision <40 桁の SHA>

# 1 つのリポジトリの行を消す（表ごとの行数を表示し、yes の入力を待つ）
python -m graph_generator forget web@0123456789ab

# git の履歴（コミット、変えたコード、プルリクエスト）を書く。対象は git のチェックアウトのルート
python -m graph_generator history /path/to/checkout --repo-name web
# スナップショットを投入し終えたら印を付ける。そのコミットが変えたコードへのエッジも書く
python -m graph_generator history /path/to/checkout --repo-name web --indexed <40 桁の SHA>
# GitHub のプルリクエストと Issue も書く（.env の GITHUB_TOKEN を使う。origin が GitHub なら --github は省ける）
python -m graph_generator history /path/to/checkout --repo-name web --github owner/web

# サードパーティのホイールを入れてからグラフを作る（uv とネットワークが必要）
python -m graph_generator generate graph /path/to/repo --provision-env

# 複数リポジトリを 1 グラフへ（逐次。依存先をピアとして渡す）
python -m graph_generator analyze ./shared --repo-name shared
python -m graph_generator analyze ./web --repo-name web --peer shared=./shared
python -m graph_generator crossref
python -m graph_generator validate

# 複数リポジトリを 1 グラフへ（マニフェスト）
python -m graph_generator analyze --repos repos.json
python -m graph_generator crossref

# 回帰ゲート（GCP 不要）。抽出・解決・導出のコードを変えたら通す
python -m graph_generator evaluate
python -m graph_generator evaluate --env      # uv が必要。初回はネットワークも使う

# skill の生成部分と .agents/skills/ の写しを作り直す（スキーマか skill を変えたら）
python -m graph_generator skill
python -m graph_generator skill --check       # 何も書かずに確かめる

# テスト。既定の実行は GCP も pyright も使わない。本物の pyright を使うテストは -m lsp で別に走らせる
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q -m lsp --no-cov
```

`evaluate` は選んだ全フィクスチャがすべてのゲートを満たしたときに終了コード 0 を、それ以外（ゲート未達、`manifest.json` が無い、`--env` で uv が無い、異常終了）は 1 を返します。指標の意味は [docs/LSP_RESOLUTION.md](docs/LSP_RESOLUTION.md#13-正しさの検証) を参照してください。いずれかのリポジトリを再投入したら `crossref` も再実行します。

### `--repos` マニフェスト形式

JSON 配列です。要素は `{name?, path}` のオブジェクトか、パス文字列です。

```json
[
  {"name": "shared", "path": "./shared"},
  {"name": "web", "path": "./web"},
  "./api"
]
```

- `name` を省略するとディレクトリ名になる。別のパスでもディレクトリ名が同じなら同じリポジトリとみなされるので、明示を推奨。
- 相対パスはコマンド実行時のカレントディレクトリ基準。
- マニフェストのリポジトリは互いにピアになる。
- 全リポジトリを同じ `.env`（同じインスタンス・DB・`GRAPH_NAME`・`ID_PREFIX`）で投入する。

## パッケージマネージャー対応

CodeDoc はリポジトリを「ユニット」（配布物 1 つ、またはメタデータの無いまとまり）に分け、ユニットごとに import ルートと環境を決めます。読むのはファイルだけです。マネージャーのコマンド、`setup.py`、`.pth` の行、プロジェクトのインタープリターは実行しません。

| マネージャー | ユニットの目印 | import ルートの読み方 | 環境を探す場所 | `--provision-env` のピン |
|---|---|---|---|---|
| uv | `uv.lock`（ワークスペースは `[tool.uv.workspace]`） | `[tool.uv.build-backend] module-root`（既定 `src`） | `<unit>/.venv`。ワークスペースのメンバーはルートの `.venv` | `uv.lock` の全集合 |
| Poetry | `poetry.lock`、`[tool.poetry]` | `packages = [{include, from}]` | `<unit>/.venv`、中央の `<virtualenvs.path>/<name>-<hash8>-pyX.Y` | `poetry.lock`。無ければ宣言（`^` と `~` を変換） |
| PDM | `pdm.lock`、`.pdm-python`、`[tool.pdm]` | `[tool.pdm.build] package-dir` | `.pdm-python` の指す先、PEP 582 の `__pypackages__/X.Y/lib`、`<unit>/.venv` | `pdm.lock` |
| Hatch | `[tool.hatch]` | `[tool.hatch.build.targets.wheel] packages` / `sources` | `<data dir>/env/virtual/<project>/<hash8>/<project>` | 宣言された依存 |
| Pipenv | `Pipfile` | 共通の規則 | `<unit>/.venv`、`$WORKON_HOME` か `~/.local/share/virtualenvs/<dir>-<hash8>` | `Pipfile.lock`。無ければ宣言（`*` を変換） |
| Conda / mamba | `environment.yml` | 共通の規則 | `environment.yml` の `prefix:`、または `name:` を envs ディレクトリで探す | `pip:` の項目だけ。Conda の指定は飛ばす |
| pixi | `pixi.toml`、`pixi.lock`、`[tool.pixi]` | 共通の規則 | `<unit>/.pixi/envs/default` | 宣言された依存 |
| setuptools | `setup.py` / `setup.cfg` だけ | `[tool.setuptools.packages.find] where`、`package-dir`、`setup.cfg` の `[options] package_dir` と `[options.packages.find] where` | `<unit>/.venv` | 宣言された依存 |
| pip | `requirements*.txt` だけ | 共通の規則 | `<unit>/.venv` | requirements（`-r` を辿る） |

- ユニットの目印になる `pyproject.toml` は `[project]`、`[tool.poetry]`、`[tool.hatch]`、`[tool.pdm]`、`[tool.pixi]`、`[build-system]` のどれかを持つものだけです。`[tool.ruff]` だけのような設定ファイルはユニットになりません。
- 共通の規則: PEP 794 の `import-names` があればそれ、無ければ `<unit>/src` にパッケージがあれば `src`、無ければユニットのルートです。hatchling、flit のビルド設定も読みます。
- どのユニットのルートにも入らないファイルは、リポジトリ名のユニットに属します。
- どこにも環境が無いユニットは、`OUTPUT_DIR/repos/<repo>/lsp/empty-env-<X.Y>/` の空の環境で解析します。サードパーティへの呼び出しは pyright 同梱のスタブか未解決になります。
- 環境を探す順番と、見つけた環境から読むものは [docs/LSP_RESOLUTION.md](docs/LSP_RESOLUTION.md#3-発見とセッション) にあります。結果は `units.json` で確認できます。

発見を上書きするときは `PY_ENV_INTERPRETER`（全ユニットに 1 つの環境）か `PY_ENV_UNITS`（ユニットごと）を使います。`PY_ENV_UNITS` は次の形の JSON です。書いたフィールド（`root`、`display_name`、`import_roots`、`in_repo_deps`、`env.prefix`）だけが発見結果を置き換え、発見されなかったユニットは追加されます。パスはリポジトリのルートからの相対パスです（`env.prefix` は絶対パス）。

```json
{"units": [
  {"key": "iryo-billing", "root": "iryo-billing", "import_roots": ["iryo-billing/src"],
   "in_repo_deps": ["iryo-kernel", "iryo-domain"], "env": {"prefix": "/abs/path/to/iryo-billing/.venv"}}
]}
```

## 環境のプロビジョニング

解析対象に環境が無いとき、`--provision-env`（または `PY_ENV_PROVISION=1`）を付けると、サードパーティのパッケージを uv で入れた環境を作ってから解決します。既定では何もインストールしません。

- 置き場所は `OUTPUT_DIR/repos/<repo>/envs/<unit>/` です。リポジトリの中には何も書きません。
- 入れるのはホイールだけで、1 パッケージずつ入れます（`uv pip install --no-build`）。プロジェクトやサードパーティのビルドコードは動きません。リポジトリ内のユニットは入れず、ソースのまま解決します。
- ピンはロックファイル（`uv.lock`、`poetry.lock`、`pdm.lock`、`Pipfile.lock`）の全集合、無ければ宣言された依存です。ピアの配布物は除きます。
- 目標の版のインタープリターが手元に無ければ、uv が CPython をダウンロードします。これもインストールなので、このオプションのときだけ起きます。
- 入らなかったパッケージは止めずに飛ばし、`units.json` の `provision_failures` に理由（ホイールが無い、見つからない、Conda 専用、競合、その他のエラー）を記録します。
- ピンが変わらない限り、次の実行では作った環境を再利用します。作り直すときは `envs/<unit>/` を消します。
- uv とネットワーク（初回）が必要です。

## ピアリポジトリ

別のリポジトリのパッケージを import しているとき、そのリポジトリを「ピア」として渡すと、Phase 1.6 で呼び出し先をピアのソースまで確定できます。渡さなければ、その呼び出しは `unresolved`（環境が無い）か配布物名付きの `external`（環境がある）になります。

- `analyze --repos repos.json`: マニフェストのリポジトリが互いにピアになります。
- `analyze <dir> --peer [name=]path`（繰り返し可）、または `PEER_REPOS`: 逐次投入のときに明示します。
- `name` は、そのピアを投入した（これから投入する）ときのリポジトリ名と同じにします。`crossref` はこの名前でノードを探します。
- ピアのユニットが見えるのは、import する側のユニットがそのピアの配布物を依存として宣言しているときだけです。
- 投入が終わったら `crossref` を実行します。リポジトリ間のエッジはここで書かれます。

規則の詳細と結果の見え方は [docs/CROSS_PROJECT.md](docs/CROSS_PROJECT.md) にあります。

## 出力

`analyze` / `generate wiki` / `generate graph` は `OUTPUT_DIR/repos/<repo>/` の下に書きます（リポジトリ名は `--repo-name` か対象ディレクトリ名。`--revision` を付けたときは `<repo>@<sha12>`）。`crossref` と `evaluate` だけが `OUTPUT_DIR` 直下に書きます。

| パス（`OUTPUT_DIR` 基準） | 書く処理 | 内容 |
|---|---|---|
| `repos/<repo>/index.md` | Phase 6 | プロジェクト概要。トピック一覧とコンポーネント表 |
| `repos/<repo>/reasoning_index.json` | Phase 6 | 要約ツリーとトピックツリーの機械可読版 |
| `repos/<repo>/metadata.json` | Phase 6 | 生成日時、モデル、統計 |
| `repos/<repo>/summaries/files/<path_with_underscores>.md` | Phase 2 | ファイル要約。`iryo-billing/src/iryo/billing/fee.py` は `iryo-billing_src_iryo_billing_fee.py.md` |
| `repos/<repo>/summaries/dirs/*.md` | Phase 3 | ディレクトリ要約 |
| `repos/<repo>/topics/topic_tree.json` | Phase 4 | 機能トピックの一覧 |
| `repos/<repo>/topics/<topic>.md` | Phase 5 | トピック別のドキュメント |
| `repos/<repo>/units.json` | Phase 1、Phase 1.6 | ユニット、マネージャー、import ルート、環境、依存、警告（Phase 1）。セッションのグループ、実行環境、ピア、重複パッケージ、ビュー、プロビジョニングの結果（Phase 1.6 で足す） |
| `repos/<repo>/entities.json` | Phase 1.5 | tree-sitter の抽出結果（`{"version": 1, ...}`） |
| `repos/<repo>/resolutions.json` | Phase 1.6 | 呼び出し・継承・import の解決結果と統計。構造は [docs/LSP_RESOLUTION.md](docs/LSP_RESOLUTION.md#12-resolutionsjson) |
| `repos/<repo>/lsp/<group>/pyrightconfig.json` | Phase 1.6 | 生成した pyright の設定。セッションのワークスペースルート |
| `repos/<repo>/lsp/<group>/views/` | Phase 1.6 | 隠すモジュールを除いたシンボリックリンクのビュー（必要なときだけ） |
| `repos/<repo>/lsp/empty-env-<X.Y>/` | Phase 1.6 | 環境の無いユニットに使う空の環境 |
| `repos/<repo>/envs/<unit>/` | Phase 1.6（`--provision-env` のときだけ） | プロビジョニングした環境 |
| `repos/<repo>/frameworks.json` | Phase 1.7 | フレームワーク層の事実（LangGraph のグラフ・ノード・エッジ・状態キー、FastAPI のルート、Cloud Tasks の送り先、外部リソース）と、行にしなかったものの件数（`{"version": 1, ...}`） |
| `repos/<repo>/graph_meta.json` | Phase 8 | リポジトリ名、対象ディレクトリ、`id_scheme`、`id_prefix`。`crossref` が読む |
| `repos/<repo>/graph_checkpoint.json` | Phase 8〜10 | 完了フェーズ、ID マップ、`resolutions.json` と `frameworks.json` のハッシュ |
| `repos/<repo>/pipeline_data.pkl` | `analyze` / `generate wiki` | Wiki 生成後の状態。`generate graph` が読む |
| `repos/<repo>/timing_report.json` | 各コマンドの終了時 | フェーズ別の所要時間と件数 |
| `repos/<repo>/error_log.txt` | 各フェーズ | 失敗したファイル・トピック・バッチの記録（追記） |
| `crossref_report.json` | `crossref` | 統計とエッジにしなかった参照の内訳 |
| `eval_<fixture>/`、`eval_<fixture>_env/` | `evaluate` | フィクスチャごとの作業ディレクトリ（`_env` は `--env` のとき）。毎回作り直す |
| `eval_envs/<fixture>/<repo>/envs/<unit>/` | `evaluate --env` | フィクスチャ用にプロビジョニングした環境。ピンが変わらない限り再利用する。フィクスチャ自身のホイールは `test_codes/` の各リポジトリの中の `_wheels/`（git 管理外）に作る |

## 鮮度とレジューム

中断したら同じコマンドをもう一度実行します。ソースを編集した後も同じです。グラフ側は内容のハッシュで変更を見つけ、古い位置情報と新しい pyright の答えを組み合わせません。

| フェーズ | 再開の単位 | やり直したいときに消すもの |
|---|---|---|
| 1 | なし。毎回スキャンし、全ファイルの SHA-256 を取り、`units.json` を書き直す | なし |
| 1.5 | `entities.json`（ファイル単位。ハッシュが同じファイルは再利用し、変わったファイルと新しいファイルは抽出し直し、消えたファイルは落とす。`version` か抽出器の版 `extractor_revision` が違えば、`pipeline_data.pkl` が持ち込んだ記録も含めて全部抽出し直す） | `entities.json` |
| 1.6 | なし。`resolutions.json` は毎回作り直す。各ファイルに問い合わせる前にディスク上のハッシュと照合し、違えばそのファイルを抽出し直す（できなければ止まる） | なし |
| 1.6 の環境 | `envs/<unit>/`（ピンのハッシュが同じなら再利用） | `envs/<unit>/` |
| 1.7 | なし。`frameworks.json` は毎回作り直す。本文がエンティティの記録のハッシュと違うファイルは読まない | なし |
| 2 | `summaries/files/*.md`（ファイル単位。空ファイルは再生成） | 該当の `.md` |
| 3 | `summaries/dirs/*.md`（ディレクトリ単位） | 該当の `.md` |
| 4 | `topics/topic_tree.json`（あればフェーズ全体を飛ばす） | `topic_tree.json`。トピック要約も作り直すなら `topics/*.md` |
| 5 | `topics/<topic>.md`（トピック単位） | 該当の `.md` |
| 6 | なし。毎回出力し直す | なし |
| 8〜10 | `graph_checkpoint.json`（フェーズ単位。`id_scheme` が違えば Phase 8 から、`resolutions.json` が変われば Phase 9 から、`frameworks.json` のハッシュが変われば Phase 8 から） | `graph_checkpoint.json` |
| `generate graph` の入口 | `pipeline_data.pkl`（あれば Wiki 実行時の状態を読み、ハッシュの変わったファイルだけ抽出し直す） | `pipeline_data.pkl` |

- 編集したファイルの Wiki 要約は自動では作り直されません。該当する `summaries/files/*.md` を消して再実行します。
- クリーンに作り直すときは `OUTPUT_DIR/repos/<repo>/` を丸ごと消します。
- Spanner への書き込みは upsert です。再実行で行は上書きされますが、削除・改名されたファイルの行は残ります。行も消したいときは、`forget <repo>` でそのリポジトリの行を消し、`OUTPUT_DIR/repos/<repo>/` も消してから投入し直します。全部を消すなら、新しいデータベース（`SPANNER_DATABASE`）を作って投入し直します。`GRAPH_NAME` と `ID_PREFIX` を変えても、どのプロパティグラフも同じ表を読むので、古い行は見えたままです。`setup_spanner_graph --destroy` はデータベースとインスタンスの両方を消します。

### リビジョンのスナップショット

`--revision SHA` は、1 つのコミットのコードを、リポジトリ `<repo>@<sha12>` としてグラフに入れます。`sha12` は SHA の先頭 12 桁です（例 `web@0123456789ab`）。出力は `OUTPUT_DIR/repos/<repo>@<sha12>/` に書きます。

- 対象ディレクトリには、そのコミットを書き出したもの（`git archive` を展開したものなど）を渡します。対象ディレクトリが `SHA` のコードかどうかは確かめません。
- スナップショットは一度だけ書き、その場では更新しません。1 回の投入が 1 つのコミットだけを書くので、消えたり改名したりしたシンボルの行は残りません。
- 作り直すときは、`forget <repo>@<sha12>` で行を消し、`OUTPUT_DIR/repos/<repo>@<sha12>/` も消してから投入し直します。`graph_checkpoint.json` が残っていると、入力が同じなら Phase 8〜10 を飛ばし、消した行を書き直しません。
- スナップショットは、コミットごとにすべての行を持ちます。要らなくなったスナップショットは `forget` で消します。
- 投入し終えたら `history --indexed SHA` で印を付けます。印があるコミットだけが、変えたコードへのエッジ（CommitModifies*）を持ちます。印はスナップショットの行からは推測しないので、途中で止まった投入は完成と見なされません。`forget` はそのスナップショットの印も消します。

## グラフへの問い合わせ

グラフに答えさせる入口は 3 つです。どれも Google が運用する Spanner のリモート MCP サーバー（`https://spanner.googleapis.com/mcp`）を通し、読み取りのツール `create_session` と `execute_sql_readonly` だけを使います。このリポジトリは MCP サーバーを持ちません。

| 入口 | 使うもの | 設定 |
|---|---|---|
| Claude Code | `.claude/skills/` の skill と MCP サーバー `spanner` | `.mcp.json`（`gcloud auth print-access-token` で認証ヘッダーを作る）、`.claude/settings.json`（書き込みのツールを拒否する） |
| Antigravity | `.agents/skills/` の skill と MCP サーバー `spanner` | `.agents/mcp_config.json`（ADC を使い、見せるツールは読み取りの 2 つだけ） |
| `graph_query_agent`（`adk run` と webapp のチャット） | skill `gql`（ADK の SkillToolset）と MCP サーバー（ADK の McpToolset） | ルートの `.env` |

skill は 4 つです。

| skill | 内容 | 言語 |
|---|---|---|
| `gql` | 接続、答え方の規則、Spanner が受け付ける GQL の書き方、スキーマの参照、クエリ集 | 英語 |
| `setup` | 環境、認証、IAM、MCP の設定、トラブルシューティング | 日本語 |
| `analysis` | パイプラインの実行と結果の確かめ方 | 日本語 |
| `impact` | 変更の影響調査のレポート（確定、候補、記録なしを分ける） | 日本語 |

- 手で編集するのは `.claude/skills/` だけです。`python -m graph_generator skill` が `gql` のスキーマの参照を作り直し、4 つの skill を `.agents/skills/` へ同じ内容で写します。写しが違うか生成部分が古いと、テストが失敗します。
- Claude Code は `codedoc_python/` で起動します。`.mcp.json` と `.claude/settings.json` は起動したディレクトリから読まれます。最初に `.mcp.json` を使ってよいか確認され、以後 `/mcp` に `spanner` が出ます。
- グラフを読む ID には、データベースの `roles/spanner.databaseReader` とプロジェクトの `roles/mcp.toolUser` が要ります。人の認証情報で使うときは、割り当てを請求するプロジェクトの `roles/serviceusage.serviceUsageConsumer` も要ります（オーナーと編集者は持っています）。webapp を動かすサービスアカウントにも前の 2 つを付けます。
- データベースのパスは `projects/<project>/instances/<SPANNER_INSTANCE>/databases/<SPANNER_DATABASE>` です。`<project>` は `GOOGLE_CLOUD_PROJECT`、無ければ ADC / gcloud の既定のプロジェクトです。
- Gemini CLI、Codex、gcloud からの接続は [.claude/skills/gql/references/connect.md](.claude/skills/gql/references/connect.md) にあります。

```bash
adk run graph_query_agent                              # ADK の REPL

OUTPUT_DIR=output_docs_pipeline/repos/<repo> uvicorn webapp.main:app --reload --port 8000   # FastAPI
cd webapp/frontend && npm install && npm run dev       # Vite 開発サーバー http://localhost:5173（/api を 8000 へ中継）
cd webapp/frontend && npm run build                    # 本番ビルド。以後は FastAPI が dist/ を配信

# skill のクエリを Spanner MCP サーバーで実際に流す（Spanner の課金あり）
.venv/bin/python -m scripts.cookbook_live --placeholders --probe-readonly

# graph_query_agent に 1 問だけ聞き、ツールの呼び出しと答えを表示する（Gemini と Spanner の課金あり）
.venv/bin/python -m scripts.agent_ask "iryo.billing.fee.FeeCalculator.calculate を呼んでいるのは？"
```

- `graph_query_agent` はルートの `.env` から `GEMINI_MODEL` `SPANNER_INSTANCE` `SPANNER_DATABASE` `GRAPH_NAME` `GOOGLE_CLOUD_PROJECT` `GOOGLE_GENAI_USE_VERTEXAI` を読みます。
- `scripts.cookbook_live` は、skill `gql` のクエリ集と skill `impact` のレシピをすべて `execute_sql_readonly` で流し、レシピごとに行数かエラーを出します。`--placeholders` はサンプルの値が無い引数に仮の値を入れるので、スキーマだけの空の DB でも Spanner が全レシピを受け付けるかを確かめられます。`--probe-readonly` は書き込みの文が拒否されることも確かめます。エラーが 1 つでもあれば終了コード 1 です。
- `scripts.agent_ask` は、エージェントが skill を読み（`load_skill`）、`execute_sql_readonly` の呼び出しが 1 つ以上エラーなしで返ったときに終了コード 0 を返します。
- webapp は `OUTPUT_DIR` 直下の `index.md` を読みます。パイプラインは `repos/<repo>/` に書くので、上のように `OUTPUT_DIR` をリポジトリのディレクトリに向けます。
- webapp のコンテナイメージはルートの `Dockerfile` で作ります（`docker build -t codedoc-python-webapp .`）。起動するときに `OUTPUT_DIR=output_docs_pipeline/repos/<repo>` を環境変数で渡します。`.dockerignore` が `.claude/` を除くので、イメージは skill `gql` を `.agents/skills/gql` から写します。

## トラブルシューティング

| 症状 | 原因 | 対処 |
|---|---|---|
| Phase 1.6 が `pyright failed again` と警告し、残りを import 表モードで解く | グループが 2 回落ちた（pyright が起動しない、終了した、要求が 5 回続けてタイムアウトした） | 警告の理由を見る。起動しないなら `.venv/bin/python` で実行するか、`PY_LSP_COMMAND` にパスを書く。タイムアウトなら `PY_LSP_REQUEST_TIMEOUT` を上げる。import 表モードでも誤ったエッジは出ないが、確定できる呼び出しが減る |
| `pyright <版> answered, but codedoc_python is verified with 1.1.414 only` と警告が出る | ツールの venv 以外の Python で実行したので `PATH` 上の別の `pyright-langserver`（古い全体インストールなど）を起動した。または `PY_LSP_COMMAND` が別の pyright を指している | `.venv/bin/python` で実行し、`PY_LSP_COMMAND` を既定に戻す |
| 準備完了を待つ間にタイムアウトする | リポジトリが大きく `PY_LSP_INDEX_TIMEOUT` 内に終わらない | `PY_LSP_INDEX_TIMEOUT` を上げる |
| `unresolved` の理由に `timeout` が多い | 1 リクエストが `PY_LSP_REQUEST_TIMEOUT` を超えた | `PY_LSP_REQUEST_TIMEOUT` を上げる。`PY_LSP_MAX_SESSIONS` を下げると速くなることがある |
| メモリが足りない | pyright を同時に複数動かしている | `PY_LSP_MAX_SESSIONS=1` にする |
| `the environment looks wrong` と警告が出て、`unresolved` の理由に `unknown-location` が多い | pyright がリポジトリ、環境、typeshed、ピアのどれでもない場所を答えた。見つけた環境が違う | `units.json` の `env` を確認し、`PY_ENV_INTERPRETER` か `PY_ENV_UNITS` で正しい環境を渡す |
| サードパーティへの呼び出しが `external` にならない | ユニットの環境が見つからず、空の環境で解析した | プロジェクトの環境を作る（`uv sync`、`poetry install` など）か、`--provision-env` を付ける |
| `units.json` の `env` の `confidence` が `low` | 子ディレクトリの `pyvenv.cfg` を推測で使った | 正しければそのままでよい。違えば `PY_ENV_INTERPRETER` か `PY_ENV_UNITS` を使う |
| 編集可能インストールの import フックについて警告が出る | setuptools や hatchling 以外の import フックは読めない | `PY_ENV_UNITS` の `import_roots` にソースのディレクトリを書く |
| `sys.version_info` の分岐が `conditional-binding` になる | 版が「既知」でない（環境の版も `PY_LSP_PYTHON_VERSION` も無い） | `PY_LSP_PYTHON_VERSION` を設定する |
| `duplicate-package` の候補が多い | 同じモジュールパスを 2 つ以上の提供元が持つ | `units.json` の `duplicate_packages` を確認する。実行時にどちらが動くかはインストール順で決まるので、CodeDoc はどちらにも確定しない |
| `--provision-env` で uv が見つからない、`evaluate --env` が `uv not found on PATH` で止まる | uv が PATH に無い | uv を入れる |
| `provision_failures` に「ホイールが無い」が並ぶ | ソース配布物しか無いパッケージ。ビルドは実行しない | そのパッケージへの呼び出しは配布物名だけ分かる `external` か `unresolved` のまま。必要ならプロジェクトの環境を自分で作る |
| Phase 1.6 が抽出し直しに失敗して止まる | 実行中にファイルが変わり、読めなかった | ファイルを直して再実行する |
| Gemini の 429 が続く、`[Throttle] Circuit breaker OPEN` が出る | 同時リクエストがクォータを超えている | `GEMINI_CONCURRENCY` を 10〜30 に下げる。失敗分は同じ実行内で最大 3 回再試行され、残りは次回に再試行される |
| `empty model response ... consider raising MAX_OUTPUT_TOKENS` | thinking が出力枠を使い切った | `MAX_OUTPUT_TOKENS` を上げる |
| `N failed — see error_log.txt` | 個別のファイル・トピックの生成に失敗した | `error_log.txt` を確認し、同じコマンドを再実行する |
| `[Resume] entities.json is from another version or repo` / `graph_checkpoint.json uses an old ID scheme` | 別の版か別のリポジトリの `entities.json`、または古い ID 方式のグラフのチェックポイント | 正常動作。自動で作り直される。旧 ID の行は Spanner に残る |
| `file(s) changed during Phase 1.6` と警告が出て、理由 `stale` の `unresolved` がある | 解析中にファイルを編集した | 編集を終えてから再実行する |
| `entities out of date for <N> file(s)` で止まる | 前は抽出できたファイルが抽出できなくなった、または抽出し直してもエンティティのハッシュがファイルと合わない（解析中に編集が続いている） | `error_log.txt` の `[Phase 1.5] extraction failed for` を確かめ、編集を止めて再実行する |
| `error_log.txt` に `[Phase 1.5] extraction failed for <relpath>` がある | tree-sitter がそのファイルを抽出できなかった | 実行は止まらないが、そのファイルには `Files` の行（`module` は空）とディレクトリからの `DirContainsFile` だけができ、クラス、関数と、呼び出し・継承・import のエッジはできない。ファイルの構文と文字コードを確かめる。次の実行で再び抽出を試す |
| `such sites stay unresolved (no-answer)` と警告が出る | サイトの処理中に想定外の例外が起きた。警告に例外の型とサイトの位置が出る | そのサイトだけが `unresolved` になり、解析は続く。繰り返すなら、警告の例外とサイトの位置を添えて不具合として報告する |
| `crossref` が `no ingested repos under ...` を出す | `repos/` に `graph_meta.json` と `entities.json` の揃ったリポジトリが無い | 各リポジトリを `analyze` か `generate graph` で投入してから実行する |
| `crossref` が `only one ingested repo` を出す、またはエッジを 1 本も書かない | 投入済みのリポジトリが 1 つだけか、ピアを渡さずに投入したので、リポジトリ間の相手が記録されていない | `crossref_report.json` を見る。依存先のリポジトリを投入し、[ピア](#ピアリポジトリ)として渡して再投入する |
| `crossref` が `skipping <repo>` を出す | 古い版か、別の `ID_PREFIX` で投入したリポジトリ | 今の設定でそのリポジトリを投入し直す |
| `crossref_report.json` に落とした参照が並ぶ | 持ち主が無い、持ち主が 2 つ、ノードが無い、未投入 | [docs/CROSS_PROJECT.md](docs/CROSS_PROJECT.md) の理由別の対処を見る |
| `validate` の `Nodes by repo` に意図しないリポジトリ名がある | `--repo-name` 省略でディレクトリ名が衝突した | `--repo-name` を明示して再投入する |
| チャットや MCP の問い合わせが `NOT_FOUND`（インスタンス、データベース、グラフが無い）を返す | 別のプロジェクト・インスタンス・データベースを見ている | 起動時の `[graph_query_agent] ... project:` の行と、最初の問い合わせで出る `Spanner project:` の行（ADC / gcloud から決まったプロジェクトには `(ADC / gcloud default)` が付く）を確認する。違えばルートの `.env` の `GOOGLE_CLOUD_PROJECT` `SPANNER_INSTANCE` `SPANNER_DATABASE` `GRAPH_NAME` を直す。`graph_query_agent/.env` があれば消す |
| MCP の呼び出しが `USER_PROJECT_DENIED` になる | ADC の割り当てを請求するプロジェクト（quota project）が無いか、消えたプロジェクトを指している | `gcloud auth application-default set-quota-project <project>` を実行する |
| MCP の呼び出しが 403 になる | IAM のロールが足りない | `roles/spanner.databaseReader` と `roles/mcp.toolUser` を付ける。人の認証情報なら `roles/serviceusage.serviceUsageConsumer` も要る |
| Claude Code の `/mcp` に `spanner` が出ない | `codedoc_python/` 以外で起動したか、`.mcp.json` の利用を許可していない | `codedoc_python/` で起動し直し、確認に答える |
| `history` が `[History] GitHub skipped: GITHUB_TOKEN is not set` を出す | `GITHUB_TOKEN` が無い | git の行は書けている。プルリクエストの本文や Issue が要るなら、`.env` に `GITHUB_TOKEN` を入れて再実行する |
| `history` が `[History] GitHub skipped: HTTP 401 ...`（または 403、404、429、5xx、接続エラー）を出す | トークンが無効か権限が足りない、`--github` のリポジトリが違う、レート制限、GitHub の障害 | git の行は書けている。トークンの権限（Pull requests と Issues の読み取り）と `--github` を確かめ、時間をおいて再実行する |
| `history` が `[History] embeddings skipped (...)` を出す | Spanner にモデル `HistoryEmbedding` が無い、または Vertex AI が呼べない | 行は書けている。`python -m graph_generator setup spanner --skip-instance` でモデルを登録してから `history` を再実行する。埋め込みの無い行だけを埋め込む |
| `skill --check` が `STALE` を出す、`tests/test_skill.py` が失敗する | スキーマか `.claude/skills/` を変えたあと、生成部分と写しを作り直していない | `python -m graph_generator skill` を実行する |
| チャットが API キーを要求する | `GOOGLE_GENAI_USE_VERTEXAI` が未設定 | `.env` に `GOOGLE_GENAI_USE_VERTEXAI=true` を入れる |
| webapp が `index.md not found` を返す | `OUTPUT_DIR` がリポジトリのディレクトリを指していない | `OUTPUT_DIR=output_docs_pipeline/repos/<repo>` で起動する |

## リポジトリ構成

```
codedoc_python/
├── README.md                      # 本書
├── CLAUDE.md                      # コーディングエージェント向けの作業ガイド（英語）
├── docs/                          # ARCHITECTURE / LSP_RESOLUTION / GRAPH_SCHEMA / CROSS_PROJECT
├── .env.example                   # 設定テンプレート
├── .mcp.json                      # Claude Code の MCP 設定（Spanner のリモート MCP サーバー）
├── .claude/                       # skills/（gql、setup、analysis、impact）と settings.json（書き込みのツールを拒否）
├── .agents/                       # Antigravity 用。skills/（.claude/skills/ の写し）と mcp_config.json
├── requirements.txt               # 依存パッケージ（全固定）
├── pytest.ini                     # tests/ の設定（カバレッジ 85% ゲート、lsp マーカー）
├── Dockerfile                     # webapp のコンテナイメージ
├── graph_generator/               # パイプライン本体
│   ├── __main__.py                #   CLI
│   ├── config.py                  #   .env の読み込みと定数
│   ├── pipeline.py                #   Phase 1〜10、鮮度、チェックポイント、ノード・エッジ導出、Spanner 書き込み
│   ├── prompts.py                 #   Gemini 用プロンプト（日本語）
│   ├── py_model.py                #   共有のデータ型と定数
│   ├── treesitter_parser.py       #   Phase 1.5: tree-sitter による Python の構造抽出
│   ├── py_units.py                #   ユニット、マネージャー、import ルート、依存
│   ├── py_envs.py                 #   環境の発見と読み取り
│   ├── py_layout.py               #   提供元、重複、ピア、実行環境、ビュー、pyright の設定
│   ├── lsp_client.py              #   JSON-RPC クライアント
│   ├── py_session.py              #   pyright のセッション
│   ├── py_classify.py             #   定義位置の分類と宣言の対応付け
│   ├── py_semantics.py            #   hover の読み取り、MRO、補助判定
│   ├── py_rules.py                #   規則と格上げ
│   ├── py_gates.py                #   ゲート
│   ├── py_importtable.py          #   import 表モード
│   ├── resolution.py              #   Phase 1.6 の取りまとめと resolutions.json
│   ├── py_frameworks.py           #   Phase 1.7: フレームワーク層（LangGraph、FastAPI、Cloud Tasks、外部リソース）
│   ├── py_provision.py            #   --provision-env
│   ├── crossref.py                #   crossref: リポジトリ間エッジ
│   ├── evaluate.py                #   evaluate: フィクスチャ評価
│   ├── skill.py                   #   skill: gql のスキーマの参照の生成と .agents/skills/ への写し
│   └── setup_spanner_graph.py     #   スキーマ定義（NODE_SPEC / EDGE_SPEC）、DDL、マイグレーション、destroy
├── graph_query_agent/             # ADK エージェント（agent.py、config.py）。skill gql と Spanner MCP サーバーで答える
├── webapp/                        # FastAPI バックエンドと Vite/React フロントエンド
├── scripts/                       # ドキュメントと skill の検査（doccheck）、GQL の検査、検証表の行の作成、skill のクエリの実地確認（cookbook_live）
├── test_codes/                    # 評価フィクスチャ（iryo-kanri-system / py_layouts / multi_repo）と正解データ
├── tests/                         # pytest（GCP と pyright をフェイクに差し替えて実行）
├── sample_prompt.txt              # 質問例
└── output_docs_pipeline/          # OUTPUT_DIR の既定値
```
