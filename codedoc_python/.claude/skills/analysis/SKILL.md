---
name: analysis
description: codedoc_python のパイプラインで、フレームワークを使わない Python 3 のリポジトリを解析し、日本語 Wiki とコードグラフを作り、結果を確かめる手順です。analyze、generate wiki、generate graph、--repo-name、--revision、--peer、--repos、--provision-env、crossref、validate、forget、history、evaluate、setup spanner、skill の使い分け、OUTPUT_DIR の出力、各フェーズの役割と限界、テストとドキュメントの検査、解析対象を手で読むときの規則（読み取り専用、プロジェクトのコードを動かさない、誤ったエッジを 0 に）を扱います。解析の実行と再実行、結果の確認、解析対象のファイルを調べるときに使います。
---

# Python のリポジトリを解析する

この skill は、Python 3 のリポジトリから Wiki とグラフを作り、結果を確かめる手順です。準備は skill `setup` を先に済ませます。正本は次のとおりです。

| 知りたいこと | 正本 |
|---|---|
| コマンドとフラグ、出力、鮮度とレジューム | `README.md` の [CLI リファレンス](../../../README.md#cli-リファレンス)、[出力](../../../README.md#出力)、[鮮度とレジューム](../../../README.md#鮮度とレジューム) |
| フェーズの順序と入出力 | [docs/ARCHITECTURE.md](../../../docs/ARCHITECTURE.md#4-フェーズ表) |
| 呼び出し先を確定する規則と限界 | [docs/LSP_RESOLUTION.md](../../../docs/LSP_RESOLUTION.md) |
| 表とカラム | [docs/GRAPH_SCHEMA.md](../../../docs/GRAPH_SCHEMA.md) |
| 配布物とリポジトリをまたぐ扱い | [docs/CROSS_PROJECT.md](../../../docs/CROSS_PROJECT.md) |

## コマンド

どれもリポジトリのルートで、`.venv/bin/python -m graph_generator <コマンド>` の形で実行します。

| やること | コマンドとフラグ |
|---|---|
| Wiki とグラフをまとめて作る | `analyze <dir>` |
| Wiki だけを作る（Phase 1〜6） | `generate wiki <dir>` |
| グラフだけを作る（Phase 1、1.5、1.6、1.7、8〜10）。Wiki を作ったあとなら、要約もノードに載ります | `generate graph <dir>` |
| グラフ上のリポジトリ名を決める（既定はディレクトリ名） | `--repo-name NAME` |
| コミットのスナップショットとして投入する（`analyze` と `generate graph`）。リポジトリ名は `<repo>@<SHA の先頭 12 桁>` になり、一度だけ書きます | `--revision SHA` |
| ほかのリポジトリをピアとして渡す（`analyze` と `generate graph`、繰り返し可） | `--peer [name=]path` |
| 複数のリポジトリを順に投入する（互いにピアになる） | `analyze --repos manifest.json` |
| サードパーティのホイールを uv で入れてから解決する（`analyze` と `generate graph`） | `--provision-env` |
| リポジトリをまたぐ辺を書く（全リポジトリの投入後） | `crossref`。書かずに見るなら `crossref --dry-run` |
| 表ごとの行数、リポジトリ別のノード数、孤立した辺、リポジトリ間の結合度を見る | `validate` |
| 1 つのリポジトリの行（ノードと、それに触れる辺）を消す。表ごとの行数を見せてから `yes` の入力を待ちます | `forget <repo>`。確認を省くなら `forget <repo> --yes` |
| git の履歴（コミット、変えたコード、プルリクエスト）を書く。対象は git のチェックアウトのルートで、浅いクローンは終了コード 2 で止まります | `history <dir>`。スナップショットを投入し終えたら `history <dir> --indexed SHA` |
| フィクスチャで精度を測る（GCP 不要） | `evaluate [--fixture NAME] [--env]` |
| インスタンス、データベース、テーブル、グラフを作る | `setup spanner` |
| skill の生成部分と `.agents/skills/` の写しを作り直す | `skill`。確かめるだけなら `skill --check` |

- `--peer` の `name` は、そのピアを投入したとき（これから投入するとき）のリポジトリ名と同じにします。1 つの名前を 2 つのパスに付けた、取り込むリポジトリ自身を渡した、パスが無い、などのときは終了コード 1 で止まります。
- 複数のリポジトリは、依存される側から順に投入し、最後に `crossref` を実行します。どれかを投入し直したら、`crossref` もやり直します。`--repos` の形式は [README](../../../README.md#--repos-マニフェスト形式) にあります。
- スナップショットを作り直すときは、`forget <repo>@<sha12>` で行を消し、`OUTPUT_DIR/repos/<repo>@<sha12>/` も消してから投入し直します。手元のチェックポイントが残っていると、Phase 8〜10 が何も書きません（[README](../../../README.md#リビジョンのスナップショット)）。
- `--provision-env`（`PY_ENV_PROVISION=1` と同じ）はネットワークを使い、`OUTPUT_DIR` の下にパッケージを入れます。人が求めたときだけ使います。`evaluate --env` も、初回はネットワークを使います。
- `analyze` と `generate wiki` は Gemini を呼びます。中断したときは同じコマンドをもう一度実行します。終わった単位は再利用されます。

## 出力

`analyze`、`generate wiki`、`generate graph` は、`OUTPUT_DIR`（既定 `output_docs_pipeline/`）の `repos/<repo>/` に書きます。`crossref` と `evaluate` は `OUTPUT_DIR` の直下に書きます。全部の一覧は[出力](../../../README.md#出力)にあります。

| ファイル | 中身 |
|---|---|
| `repos/<repo>/units.json` | ユニット（配布物）、マネージャー、import ルート、環境、セッションのグループ、重複したパッケージ |
| `repos/<repo>/entities.json` | tree-sitter の抽出結果 |
| `repos/<repo>/resolutions.json` | 呼び出し、継承、import の解決結果と統計 |
| `repos/<repo>/frameworks.json` | フレームワーク層の事実（LangGraph、FastAPI、Cloud Tasks、外部リソース）と、行にしなかったものの件数 |
| `repos/<repo>/summaries/`、`repos/<repo>/topics/`、`repos/<repo>/index.md` | Wiki |
| `repos/<repo>/timing_report.json`、`repos/<repo>/error_log.txt` | フェーズ別の所要時間と件数、失敗の記録 |
| `crossref_report.json` | `crossref` の統計と、辺にしなかった参照の理由 |

## フェーズの役割と限界

正本は [ARCHITECTURE.md のフェーズ表](../../../docs/ARCHITECTURE.md#4-フェーズ表) です。`analyze` は 1、1.5、2〜6、1.6、1.7、8、9、10 の順に動き、`crossref` は全リポジトリの投入後に動かします。

| Phase | すること | 限界 |
|---|---|---|
| 1 | ファイルを走査してハッシュを取り、ユニットと環境をファイルだけから見つけます（`units.json`） | `.py` だけを読み、`.pyi` は読みません。`SKIP_DIRS` のディレクトリ、`.` で始まるディレクトリ、環境のディレクトリは走査しません |
| 1.5 | tree-sitter でクラス、関数、呼び出しサイト、import を取り出します（`entities.json`） | 抽出できなかったファイル（`error_log.txt` の `[Phase 1.5] extraction failed for`）は、`Files` の行（`module` が空）だけが残り、クラスと関数のノードも、呼び出し、継承、import の辺もできません |
| 2〜6 | Gemini がファイル、ディレクトリ、トピックの要約を書き（Phase 2〜5）、Phase 6 が索引をまとめます | LLM の出力なので、実行ごとに変わります。編集したファイルの要約は自動では作り直しません |
| 1.6 | pyright と Python の実行時規則とゲートで、呼び出し、継承、import の相手を確定します（`resolutions.json`） | ディスクリプタ、`__getattr__` による転送、`super()` 経由でホストを呼ぶミックスイン、`singledispatch`、モジュールの `__getattr__`、単項演算子、`del` は扱いません。フレームワークの規約は解釈せず、ピアの相手には規則を当てません（[14 節](../../../docs/LSP_RESOLUTION.md#14-制限)） |
| 1.7 | tree-sitter で、LangGraph のグラフ・ノード・エッジ・状態キー、FastAPI のルート、Cloud Tasks の送り先、外部リソースの名前のうち、リテラルで書かれたものを読みます（`frameworks.json`）。Phase 8 と 9 がこれをフレームワーク層の表にします | ループで足すノード、解決できないアクション、実行時に組み立てる URL、リテラルでない名前は、`frameworks.json` の `stats` に数えるだけで、行になりません。`MethodCalls` は足しません。エンティティの記録が無いファイルと、本文がその記録のハッシュと違うファイルは読みません。途中で失敗したファイルは事実を出さず、`stats` の `extraction_error` と `error_log.txt` の `[Phase 1.7]` の行に残ります。`evaluate` は Phase 1.7 を動かさないので、フレームワーク層の行を作らず、その正しさも測りません（[GRAPH_SCHEMA.md の 8 節](../../../docs/GRAPH_SCHEMA.md#8-このグラフが表していないもの)） |
| 8 | ノードの 10 表（うち 5 表はフレームワーク層）を Spanner に書きます | 書き込みは上書きだけで、消えたり改名したりしたシンボルの行が残ります。`--revision` のスナップショットは一度だけ書くので、その中には残りません |
| 9 | リポジトリの中の辺 18 表（構造の辺、確定の辺、`FileDependsOn`、`PossiblyCalls`、フレームワーク層の 9 表）を書きます | `MethodCalls`、`ClassInherits`、`FileImports` は、相手がこのリポジトリに確定したものだけで、確定できない呼び出しの候補は `PossiblyCalls` に入ります。`external`、`builtin`、`dynamic` は数えるだけです。`C(...)` は、リポジトリの中の `__init__` が確かに走るときだけ辺になります。候補が `POSSIBLY_CALLS_MAX_CANDIDATES` を超えた呼び出しは `PossiblyCalls` を書きません。フレームワーク層の辺は、両端がこの実行のノードにある事実だけで、ほかは統計の `framework_unmapped` に数えます。同じ組の辺は 1 本にまとめ、最初の呼び出しの行を残します（`LgEdges` だけは `kind` と `branch` ごとに 1 本） |
| 10 | Files、Classes、Modules の要約の埋め込みを書きます（`EMBED_MODEL`、`EMBED_LOCATION`） | データベースに全文検索の索引はありません。このベクトルを使う問い合わせもありません。ベクトルで探すのは、モデル `HistoryEmbedding` で埋め込んだ PullRequests、Issues、Incidents だけです |
| `history` | git の first-parent の履歴から、コミット、件名が名指すプルリクエスト、コミットが変えたファイル・クラス・関数への辺を書きます。`GITHUB_TOKEN` があれば GitHub API のプルリクエストと Issue も書き、最後にプルリクエストと Issue をモデル `HistoryEmbedding` で埋め込みます | マージで入ったブランチのコミットは行になりません。変えたコードへの辺は、`--indexed` で印を付けたコミットだけにあります。トークンが無いか API が使えなければ、警告を 1 行出して git の行だけを書きます。Incidents は外部のツールが書き、パイプラインは書きません（[GRAPH_SCHEMA.md の 8 節](../../../docs/GRAPH_SCHEMA.md#8-このグラフが表していないもの)） |
| `crossref` | 投入済みのリポジトリの解決結果から、リポジトリをまたぐ辺（`CrossRepoCalls`、`CrossRepoRef`）を書きます | ピアを渡さずに投入したリポジトリからは辺を引けません。実行するまで辺はありません（[8 節](../../../docs/CROSS_PROJECT.md#8-制限)） |

Phase 1.6 の性能は、2026-10-05/06 に 32 コアのホスト 1 台で測り、Django 全体（617 ファイル、37,141 サイト）が 134 秒、最大常駐メモリが 2.3 GB でした（[LSP_RESOLUTION.md の 13 節](../../../docs/LSP_RESOLUTION.md#13-正しさの検証)）。

## 結果の確かめ方

1. コマンドが終了コード 0 で終わったことを見ます。最後に出るフェーズ別の時間と件数（`timing_report.json` にも残ります）を確かめ、`N failed` の行があれば `error_log.txt` を読みます。
2. `validate` で、表ごとの行数、`Nodes by repo`（意図しないリポジトリ名が無いか）、`Orphan checks`（すべて `OK` か）を確かめます。
3. 抽出、解決、辺の導出のコードを変えたら、`evaluate`（と `evaluate --env`）が終了コード 0 で、誤りが 0 であることを確かめます。
4. テストは `.venv/bin/python -m pytest -q` です。本物の pyright を使うテストは `.venv/bin/python -m pytest -q -m lsp --no-cov` で別に走らせます。
5. ドキュメントか skill を変えたら、`.venv/bin/python -m scripts.doccheck` を通します。スキーマか skill を変えたら、`python -m graph_generator skill` を実行します。
6. skill のクエリを Spanner が受け付けるかは、`.venv/bin/python -m scripts.cookbook_live --placeholders --probe-readonly` で確かめます。Spanner の課金があります。データベースは `--database projects/<project>/instances/<instance>/databases/<database>` で選べます。
7. グラフへの問い合わせは skill `gql` に従います。変更の影響は skill `impact` で調べます。

## 解析対象を手で読むときの規則

- 解析対象のリポジトリは読み取り専用です。ファイルを作らず、書き換えず、ビルドしません。
- プロジェクトのコードを動かしません。発見は、プロジェクトのコード、`setup.py`、`.pth` の行、パッケージマネージャー、インタープリターのどれも実行しません。エージェントも同じで、解析対象の中で `pip install`、`uv sync`、`poetry install`、テストなどを実行しません。環境が要るときは人に頼むか、人が求めたときに `--provision-env` を使います。
- 解析対象のファイルを Python で読むときは、対象の外に置いたスクリプトを `python -I` で動かし、パスは引数で渡します。対象の中の `json.py` などを読み込まないためです。
- 行番号は 1 から数えます。`MethodCalls.call_line` と `start_line` も同じです。
- 誤ったエッジを 0 にします。相手が確かなときだけ「確定」と書き、それ以外は候補か「確定できない」と書きます。名前が同じだけでは確定しません。
