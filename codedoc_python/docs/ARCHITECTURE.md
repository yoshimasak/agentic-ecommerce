# アーキテクチャ

CodeDoc（Python 版）が何でできていて、ソースコードがどの順に何を通って Wiki とグラフになるかを説明します。
使い方と設定は [../README.md](../README.md)、Phase 1.6 の解決の中身は [LSP_RESOLUTION.md](LSP_RESOLUTION.md)、Spanner の表定義は [GRAPH_SCHEMA.md](GRAPH_SCHEMA.md)、配布物とリポジトリをまたぐ扱いは [CROSS_PROJECT.md](CROSS_PROJECT.md) に譲ります。

## 1. 解決したい問題

大きな Python のコードベースを新しく読むとき、LLM の要約と grep だけでは足りません。

- LLM の要約は「この関数を呼んでいるのは誰か」に正確に答えられません。もっともらしい推測が混ざります。
- grep は Python の名前解決に負けます。`__init__.py` からの再エクスポート、`import a as b`、`try`/`except ImportError` で切り替わる import、継承と `super()`、同じ名前の関数を持つ複数のパッケージ、パッケージごとに違う仮想環境があるからです。

そこで成果物を 2 つに分けました。読み物としての日本語 Wiki は Gemini が書きます。構造の問いに答えるコードグラフは決定的な解析だけで作り、確定したエッジしか張りません。質問応答エージェントはこのグラフに GQL を投げ、要約もグラフのノードから取ります。

## 2. 2 トラック設計

パイプラインはドキュメントトラックとグラフトラックに分かれます。共通の前段（Phase 1 と 1.5）はローカルで完結し、API を呼びません。

```mermaid
flowchart TD
    subgraph common["共通前段（ローカル）"]
        P1["Phase 1 scan<br/>ハッシュ / ユニットと環境の発見 / units.json"]
        P15["Phase 1.5 tree-sitter<br/>entities.json"]
    end
    subgraph docs["ドキュメントトラック（Gemini）"]
        P2["Phase 2 ファイル要約"] --> P3["Phase 3 ディレクトリ要約"] --> P4["Phase 4 トピック抽出"]
        P4 --> P5["Phase 5 トピック要約"] --> P6["Phase 6 index / metadata"]
    end
    subgraph graph["グラフトラック（ローカル解決 → Spanner）"]
        P16["Phase 1.6 解決<br/>（任意のプロビジョニング → pyright）<br/>resolutions.json"]
        P16 --> P17["Phase 1.7 フレームワーク層<br/>（tree-sitter）<br/>frameworks.json"]
        P17 --> P8["Phase 8 ノード書き込み"] --> P9["Phase 9 エッジ書き込み"] --> P10["Phase 10 埋め込み"]
    end
    P1 --> P15 --> P2
    P15 --> P16
    P6 -. pipeline_data.pkl .-> P16
    P10 --> XR["crossref（全リポジトリ投入後）"]
    P10 --> Q["Spanner MCP サーバー → エージェント（skill）/ graph_query_agent（webapp）"]
```

分けている理由は 3 つです。

- 依存が違う。ドキュメントトラックは Gemini だけに依存し、グラフトラックは Phase 8 で初めて Spanner に触れる。Phase 1.6 はローカルなので、`evaluate` は GCP なしでグラフの中身を検証できる。
- 性質が違う。Wiki は LLM の出力なので実行ごとに揺れる。グラフは決定的で、同じコードなら同じノード ID と同じエッジになる。
- 使い分けたい。Wiki だけ欲しい、グラフだけ作り直したい、という運用が多い。`generate wiki` と `generate graph` はそれぞれ片方だけを走らせる。

Phase 7 は欠番です。PHP 版にあった DB スキーマの再生と DI の抽出は持ちません。この版の Phase 1.7 はフレームワーク層で、PHP 版の Phase 1.7 とは別物です。

## 3. コンポーネント地図

| モジュール | 役割 | 入力 | 出力 |
|---|---|---|---|
| `graph_generator/__main__.py` | CLI。リポジトリごとに `OUTPUT_DIR/repos/<repo>/` へ出力先を切り替え、ピアを集め、`pipeline_data.pkl` を保存・復元する。`validate` もここ | 引数、`.env` | 各 `run_*` の呼び出し |
| `graph_generator/config.py` | `.env` を定数に変換する | `.env` | モジュール定数 |
| `graph_generator/pipeline.py` | `PipelineData` と Phase 1〜10。鮮度の検査、チェックポイント、純関数の `build_node_rows` / `derive_edge_rows`、Spanner 書き込み、スロットル | 対象ディレクトリ、下記モジュールの結果 | 生成物一式、Spanner の行 |
| `graph_generator/prompts.py` | Phase 2〜5 の日本語プロンプト | なし | 文字列テンプレート |
| `graph_generator/py_model.py` | 全モジュールが使うデータ型（`Unit`、`Env`、`Discovery`、`Layout`、`SiteRecord` など）と定数 | なし | 型 |
| `graph_generator/treesitter_parser.py` | `parse_entities`。クラス、関数、ラムダ、呼び出しサイト、束縛、import を位置付きで返す。`decode_source` が PEP 263 に従って本文を読む。`chunk_by_structure` が Gemini 用に分割する | `.py` の本文 | ファイルごとの記録（`entities.json` の版 1） |
| `graph_generator/py_units.py` | ユニット、名前、マネージャー、import ルート、依存、モジュール名、`origin` | マニフェストファイル | `Unit` の一覧 |
| `graph_generator/py_envs.py` | ファイルだけで環境を見つけて読む。空の環境を作る。typeshed から標準ライブラリの一覧を作る | ユニット、環境のディレクトリ | `Discovery` |
| `graph_generator/py_layout.py` | 提供元と重複、ピアの可視性、セッションのグループ、実行環境、ビュー、`pyrightconfig.json`、`units.json` | `Discovery`、ピア | `Layout` |
| `graph_generator/lsp_client.py` | stdlib だけの JSON-RPC クライアント。URI の符号化、設定要求への応答、到着時の照合 | コマンド、作業ディレクトリ | 要求と通知 |
| `graph_generator/py_session.py` | pyright 1 プロセスの寿命と `definition` / `typeDefinition` / `hover` | セッショングループ | 位置と hover |
| `graph_generator/py_classify.py` | 位置の正規化と分類、宣言の索引 `DeclIndex`、外部シンボルの名前 | pyright の位置 | 分類結果 |
| `graph_generator/py_semantics.py` | hover の読み取り、クラスモデル（MRO、探索、コンストラクタ）、補助判定 H1〜H5 | 分類結果、エンティティ | 判定 |
| `graph_generator/py_rules.py` / `py_gates.py` | 規則 R1〜R11 と格上げ U1、ゲート G1〜G9 | 判定、束縛 | `SiteRecord` |
| `graph_generator/py_importtable.py` | pyright が使えないときの import 表モードと、空の答えへのラベル付け | エンティティ、`Discovery` | `SiteRecord` |
| `graph_generator/resolution.py` | Phase 1.6 の取りまとめ。グループの並列実行、再起動、統計、`resolutions.json` の原子的な書き込み | 上記すべて | `resolutions.json` |
| `graph_generator/py_frameworks.py` | Phase 1.7 のフレームワーク層。LangGraph のグラフ・ノード・エッジ・状態キー、FastAPI のルート、Cloud Tasks の送り先、外部リソースの名前のうち、リテラルで書かれたものを tree-sitter で読む。純関数の `extract_frameworks` | ファイルの本文、エンティティ | `FrameworkFacts`（`frameworks.json`） |
| `graph_generator/py_provision.py` | `--provision-env` のピンの収集とホイールのインストール、`evaluate --env` 用のフィクスチャのホイール | ユニット、ロックファイル | 環境 |
| `graph_generator/setup_spanner_graph.py` | `NODE_SPEC` / `EDGE_SPEC`（スキーマの唯一の定義）、DDL、プロパティグラフ、埋め込みのモデル `HistoryEmbedding`、差分マイグレーション、`--verify` / `--destroy` | `config` | Spanner のスキーマ、`write_columns()` |
| `graph_generator/crossref.py` | 投入済みリポジトリの解決結果からリポジトリ間エッジを導出する | `repos/*/resolutions.json`、`entities.json` | CrossRepoCalls / CrossRepoRef、`crossref_report.json` |
| `graph_generator/history.py` | 履歴層。git の first-parent の履歴をたどり、変えた行をスナップショットの関数・クラス・ファイルに対応付ける（`history`）。`GITHUB_TOKEN` があれば GitHub API のプルリクエストと Issue を加え（`github_fetch`）、最後にプルリクエストと Issue をモデル `HistoryEmbedding` で埋め込む（`embed_history`）。純関数の `map_changes` / `derive_history_rows` | git のチェックアウト、`Commits` の印、印のあるスナップショットの行の範囲、GitHub API | Commits / PullRequests / Issues / CommitModifies* / CommitInPullRequest / PullRequestClosesIssue、PullRequests と Issues の `embedding` |
| `graph_generator/evaluate.py` | フィクスチャに Phase 1〜1.6 と導出を回し、正解と比べる | `test_codes/` | レポートと終了コード |
| `graph_query_agent/` | ADK のエージェント 1 つ。skill `gql` を SkillToolset で読み、Spanner のリモート MCP サーバーに McpToolset（読み取りの `create_session` と `execute_sql_readonly` だけ）で GQL を投げる。`config.py` がルートの `.env` を読む | 自然言語の質問 | 日本語の回答 |
| `graph_generator/skill.py` | skill `gql` のスキーマの参照と本文の生成部分を `NODE_SPEC` / `EDGE_SPEC` と `py_model` の値から作り、4 つの skill を `.agents/skills/` へ写す（`skill [--check]`） | スキーマ、`.claude/skills/` | `references/schema.md`、`.agents/skills/` |
| `.claude/skills/`（写しは `.agents/skills/`） | エージェント向けの skill `gql`（英語）、`setup`、`analysis`、`impact`（日本語） | なし | エージェントの手順 |
| `webapp/` | FastAPI（`/api/docs/*` で Markdown を配信、`/api/chat` でエージェントを呼ぶ）と Vite/React の UI | HTTP | HTML / JSON / SSE |
| `scripts/gql_lint.py` | skill とドキュメントにある GQL を、スキーマと Spanner の制約（同名の列、`HAVING`、予約語、`embedding`）に照らして検査する | GQL、`NODE_SPEC` / `EDGE_SPEC` | 問題の一覧 |
| `scripts/cookbook_live.py` | skill のクエリ集とレシピを、Spanner のリモート MCP サーバーで実際に流す。テストの既定の実行には入らない | skill、データベース | レシピごとの結果 |
| `scripts/doccheck.py` | README と docs をコードと照合する（リンク、CLI のコマンドとフラグ、設定キー、表とカラム、GQL 例、禁止語と記号、未記入の検証表） | Markdown、CLI のパーサー、`config.py`、`NODE_SPEC` / `EDGE_SPEC` | 問題の一覧と終了コード |
| `scripts/verification_table.py` | 両モードで `evaluate_fixture` を回し、[LSP_RESOLUTION.md](LSP_RESOLUTION.md#13-正しさの検証) の検証表の行を出す | `test_codes/` | Markdown の表の行 |

依存の向きは一方向です。`py_model.py` は何にも依存しません。`pipeline.py` は書き込みカラムを `setup_spanner_graph.write_columns()` から取ります。`crossref.py` はノード ID を `pipeline._make_id` で計算し直します。

## 4. フェーズ表

`run_docs_pipeline` は 1 → 1.5 → 2 → 3 → 4 → 5 → 6 の順、`run_graph_pipeline` は 1.6 → 1.7 → 8 → 9 → 10 の順に実行します。

| Phase | 関数（`pipeline.py`） | 入力 | 出力 | 外部依存 |
|---|---|---|---|---|
| 1 | `phase1_scan` | 対象ディレクトリ、`SKIP_DIRS` | ファイル一覧、ディレクトリツリー、ファイルごとの SHA-256、`Discovery`（ユニットと環境）、`units.json` | なし |
| 1.5 | `phase1b_treesitter_entities` | ファイル一覧、ユニット | `entities.json`。1 回目の走査で特殊メソッドとプロパティの名前を集め、2 回目で呼び出しサイトを出す | なし |
| 1.6 | `phase1c_lsp_resolution`（`resolution.run_resolution`） | エンティティ、`Discovery`、ピア | `Layout`、生成した pyright の設定、`resolutions.json`。[LSP_RESOLUTION.md](LSP_RESOLUTION.md) | pyright（無ければ import 表モード）、uv（`--provision-env` のときだけ） |
| 1.7 | `phase1d_frameworks`（`py_frameworks.extract_frameworks`） | ファイルの本文、エンティティ | `frameworks.json`（フレームワーク層の事実と、行にしなかったものの件数）、`PipelineData.frameworks` | なし |
| 2 | `phase2_file_summaries` | ファイルの本文 | `summaries/files/` | Gemini |
| 3 | `phase3_dir_summaries` | ファイル要約、ディレクトリツリー | `summaries/dirs/` | Gemini |
| 4 | `phase4_topics` | ファイル要約 | `topics/topic_tree.json` | Gemini |
| 5 | `phase5_topic_summaries` | トピックと関連ファイルの本文 | `topics/<topic>.md` | Gemini |
| 6 | `phase6_index` | 全要約とトピック | `index.md` / `reasoning_index.json` / `metadata.json` | なし |
| 7 | 欠番 | | | |
| 8 | `phase8_write_nodes`（`build_node_rows`） | エンティティ、`Discovery`、要約、トピック、フレームワーク層の事実 | ノード 10 表、ID マップ、`graph_meta.json`、`graph_checkpoint.json`。[GRAPH_SCHEMA.md](GRAPH_SCHEMA.md) | Spanner |
| 9 | `phase9_write_edges`（`derive_edge_rows`） | `resolutions.json`、エンティティ、ID マップ、フレームワーク層の事実 | リポジトリ内のエッジ 18 表 | Spanner |
| 10 | `phase10_generate_embeddings` | ファイル・クラス・トピックの要約 | Files / Classes / Modules の `embedding` | Vertex AI 埋め込み、Spanner |
| 投入後 | `crossref`（`crossref.run_crossref`） | 全リポジトリの `resolutions.json` と `entities.json` | CrossRepoCalls / CrossRepoRef、`crossref_report.json`。[CROSS_PROJECT.md](CROSS_PROJECT.md) | Spanner（`--dry-run` なら不要） |
| 履歴 | `history`（`history.run_history`） | git のチェックアウト、`Commits` の印、印のあるスナップショットの行の範囲、GitHub API（`GITHUB_TOKEN` があるとき） | Commits / PullRequests / CommitInPullRequest。印のあるコミットには CommitModifies*。GitHub API を読めたら Issues / PullRequestClosesIssue。最後に PullRequests と Issues の `embedding`。[GRAPH_SCHEMA.md](GRAPH_SCHEMA.md) | git、GitHub API、Spanner（`ML.PREDICT`） |

## 5. データの流れ

グラフトラックで受け渡す主なデータは次のとおりです。形は `graph_generator/py_model.py` が決めます。

1. Phase 1 が `Discovery` を作る。ユニット（`Unit`）、ファイルとユニットの対応、ユニットごとの環境（`Env`）、目標の Python の版と「既知かどうか」、プラットフォーム。
2. Phase 1.5 がファイルごとの記録を作る。モジュール名、`<module>` 擬似クラスを含むクラスとメンバー、呼び出しサイト、束縛、import、エクスポート。
3. Phase 1.6 がピアと合わせて `Layout` を作る。環境と版が同じユニットを 1 つのグループにまとめ、グループごとに pyright を 1 つ起動する。各サイトの答えを分類し、規則とゲートを通して `SiteRecord` にする。
4. Phase 8 が記録からノードの行を、Phase 9 が `SiteRecord` からエッジの行を作る。どちらも純関数で、Spanner には書き込み関数だけが触れる。

## 6. 実行モードと `PipelineData` の受け渡し

`PipelineData` は 1 回の実行の全状態を持つデータクラスです（ファイル一覧とハッシュ、要約、トピック、エンティティ、`Discovery`、`Layout`、ピア、解決結果、フレームワーク層の事実、ノード ID マップ、所要時間）。3 つの入口が同じオブジェクトを回します。

| 関数 | 呼ぶコマンド | 内容 |
|---|---|---|
| `run_docs_pipeline` | `generate wiki`、`analyze` の前半 | Gemini クライアントを作り、Phase 1〜6 を実行して `PipelineData` を返す |
| `run_graph_pipeline` | `generate graph`、`analyze` の後半 | 渡された `PipelineData` に対して Phase 1.6、1.7、8〜10 を実行する |
| `run_pipeline` | ライブラリ利用向け | 上の 2 つを続けて呼ぶ |

トラック間の受け渡しは `pipeline_data.pkl` です。`generate graph` はこれを読んで要約付きのノードを作ります。pickle が無いときは Phase 1 と 1.5 を走らせ、ディスク上の要約を拾います。

`__main__.py` は実行中、`config.OUTPUT_DIR` を `OUTPUT_DIR/repos/<repo>/` に差し替えます。リポジトリごとにチェックポイントが分かれるのはこのためです。

## 7. チェックポイントと鮮度の設計

原則は 2 つです。完了した単位はすぐディスクに書く。古い位置情報と新しい pyright の答えを決して組み合わせない。

- Phase 1 は毎回、全ファイルの SHA-256 を取る。`entities.json` と `pipeline_data.pkl` はファイルごとのハッシュを持つ。
- 実行の最初に（`generate graph` が pickle を読んだときも）、ハッシュの変わったファイルと新しいファイルを抽出し直し、消えたファイルを落とす。PHP 版は版番号だけで `entities.json` を再利用し、pickle があれば Phase 1 と 1.5 を飛ばしていた。それでは編集後の古い位置に新しい答えが付く。
- 記録を再利用するのは、ハッシュ、モジュール、ユニット、由来（`origin`）、`filters_hash`（抽出器の版 `EXTRACTOR_REVISION` とサイトの絞り込み条件から計算する）がすべて一致するときだけ。抽出器の版が変われば、`pipeline_data.pkl` が持ち込んだ記録も含めて全ファイルを抽出し直す。
- Phase 1.6 は始めに全ファイルのハッシュをディスクから取り直す。消えたファイルは落とし、Phase 1 の後に作られたファイルは次の実行に回す。変わったファイルと、エンティティの記録が無いファイルを抽出し直す。前は記録があったのに、抽出し直して記録が無くなったファイルがあれば、その場で `StaleEntitiesError` で止まる。一度も抽出できたことのないファイルでは止まらない。エンティティが無いのでサイトもエッジも無く、Phase 1.5 が `error_log.txt` に記録し、次の Phase 1.6 の開始時にまた試す。
- セッションを始める前に、各エンティティのハッシュをファイルと照合する（ファイルが無いのも不一致）。合わなければもう 1 回だけ抽出し直して照合し、それでも合わなければ `StaleEntitiesError` で止まる。
- 解決中は各ファイルを開く前と、全グループが終わった後にもハッシュを確かめ、実行中に変わったファイルの記録と、そのファイルを指す記録を `unresolved`（理由 `stale`）にして警告する。
- `resolutions.json` は毎回作り直す。あるファイルの編集が別のファイルの答えを変えることがあり、pyright は十分に速いので、ファイル単位の再利用はしない。書き込みは原子的に行う。
- `graph_checkpoint.json` は Phase 8、9、10 の完了ごとに ID マップと完了フェーズを書く。`ID_SCHEME`（現在 1）と `resolutions.json` のハッシュ、`frameworks.json` のハッシュも記録する。`ID_SCHEME` が違えば Phase 8 から、`resolutions.json` が変われば Phase 9 から、`frameworks.json` が変われば Phase 8 からやり直す。
- `evaluate` は作業ディレクトリ `eval_<fixture>/` を毎回作り直す。

どのファイルを消せば何がやり直されるかは [README の鮮度とレジューム](../README.md#鮮度とレジューム) にあります。

## 8. `NODE_SPEC` / `EDGE_SPEC` を唯一の定義にする

Spanner の表は `setup_spanner_graph.py` の `NODE_SPEC` と `EDGE_SPEC` にだけ書いてあります。そこから `CREATE TABLE` の DDL、プロパティグラフの `SOURCE KEY` / `DESTINATION KEY`、Phase 8・9、`crossref`、`history` が書き込むカラム順（`write_columns()`）、既存 DB への差分マイグレーション、`validate` が数える表と孤立エッジの検査をすべて導出します。カラムを 1 つ足すときに触るのはこの 2 つの辞書だけです。表の一覧とカラムは [GRAPH_SCHEMA.md](GRAPH_SCHEMA.md) にあります。

## 9. 並行・レート制限・リトライ

| 対象 | 仕組み |
|---|---|
| Gemini 呼び出し（Phase 2〜5） | `asyncio.Semaphore(GEMINI_CONCURRENCY)`。失敗したファイル・ディレクトリ・トピックはクールダウン後に最大 3 ラウンドやり直し、残りは `error_log.txt` に記録して次回に再試行する |
| 全体スロットル | レート制限で待ち時間を延ばし、成功で縮める。失敗が続くとサーキットブレーカーが開いて止まる |
| Spanner 書き込み | 5000 行ずつ `insert_or_update`。一時的なエラーは指数バックオフで再試行する |
| 埋め込み（Phase 10） | バッチを `EMBED_CONCURRENCY` 本ずつ投げ、429 は再試行する |
| GitHub API（`history`） | 1 回だけ試し、再試行しない。トークンが無いとき、401、403、429、5xx、接続エラーのときは警告を 1 行出し、git の行だけを書く。API の行は全部書くか 1 行も書かないかで、途中までの行は書かない |
| 履歴の埋め込み（`history`） | 表ごとに 1 つの読み書きトランザクションで `ML.PREDICT` を呼ぶ。失敗したら警告を 1 行出して止める。`embedding` が空の行は次の実行で埋め込む |
| `graph_query_agent` の Gemini 呼び出し | 1 回の要求は 60 秒で打ち切り、打ち切った要求は送り直さない（答えない要求で止まらないため）。408、429、5xx の応答は再試行し、最初の要求を含めて最大 4 回送る |
| Phase 1.6 | グループを重い順に、最大 `PY_LSP_MAX_SESSIONS` 個まで並列に動かす。要求は `PY_LSP_REQUEST_TIMEOUT` で個別に打ち切る。セッションが落ちたら 1 回だけ再起動して次のファイルから続け、2 回目はそのグループを import 表モードにする |

テストは再試行の待ち時間を注入して、実時間では待ちません。

## 10. 問い合わせの経路

質問は次の順に流れます。

1. コーディングエージェント（Claude Code、Antigravity など）は skill `gql` を読み、Spanner のリモート MCP サーバーで `create_session` を 1 回呼び、`execute_sql_readonly` で GQL を投げる。
2. webapp の `/api/chat` と `adk run graph_query_agent` の質問は `graph_query_agent` に届く。エージェントは `load_skill` で同じ skill を読み、同じ 2 つのツールで GQL を投げる。
3. どちらも、根拠の `path:line` とつながりの確かさ（確定か候補か）を添えて答える。

- 表、カラム、値、クエリ例は skill にだけ書く。スキーマの参照と本文の生成部分は `python -m graph_generator skill` が `NODE_SPEC` / `EDGE_SPEC` から作るので、スキーマを変えると skill が追随し、エージェントにも同じ内容が届く。
- エージェントの設定（モデル、インスタンス、DB、グラフ名、プロジェクト）は `graph_query_agent/config.py` がルートの `.env` から読む。パイプラインと同じキーなので、両者は同じグラフを見る。データベースのパスは `GOOGLE_CLOUD_PROJECT`、無ければ ADC / gcloud の既定のプロジェクトで決まり、どちらも無ければ最初の質問で止まる。
- `execute_sql_readonly` の入力スキーマは再帰する（型付きの値が値を持つ）。ADK 1.29 はスキーマの `$ref` をすべて展開しようとして終わらないので、`graph_query_agent` は読み取りの 2 つのツールに、値をすべて文字列にした平らなスキーマをモデル向けに宣言する。呼び出しはそのままサーバーに送る。
- MCP サーバーへの認証ヘッダーは、呼び出しのたびにヘッダー提供関数が ADC から作る（トークンは約 1 時間で切れる）。人の認証情報なら、割り当てを請求するプロジェクトを `x-goog-user-project` で送る。
- 指示文は文字列ではなく関数（ADK の InstructionProvider）で渡す。文字列で渡すと ADK が `{名前}` をセッション状態の変数として置き換えようとするうえ、データベースのパスは最初の質問のときに決めたいからである。
- 書き込みは 4 か所で止める。Claude Code は `.claude/settings.json` の拒否、Antigravity は `enabledTools`、`graph_query_agent` は McpToolset の `tool_filter`、最後に IAM の `roles/spanner.databaseReader` である。
- 自然文の要約があるのは Files / Directories / Modules の `summary` カラムだけで、全文検索の索引は無い。
- 似た障害やプルリクエストを探すときは、読む側が問いの文章をモデル `HistoryEmbedding` で埋め込み（`ML.PREDICT`、タスクの種類 `RETRIEVAL_QUERY`）、PullRequests / Issues / Incidents の `embedding` と `COSINE_DISTANCE` で比べる（skill `gql` のクエリ集 H7）。SQL だけで済むので、MCP サーバー経由のエージェントも同じ手順で探せる。Spanner は読み取り専用のトランザクションでも `ML.PREDICT` を実行できる（Spanner のドキュメント、2026-11-03 に確認）。

## 11. 検証アーキテクチャ

- `tests/` の pytest は、Gemini・Spanner・埋め込みをフェイクに、pyright を台本どおりに答える偽のサーバーと記録済みの応答に差し替える。`pytest.ini` は pyright 無しでカバレッジ 85% 以上を求める。本物の pyright を使うテストには `lsp` マーカーを付け、`-m lsp` で別に走らせる。
- `python -m graph_generator evaluate` が回帰ゲートである。3 つのフィクスチャに Phase 1〜1.6 と `build_node_rows` / `derive_edge_rows` をローカルで回し、正解と突き合わせる。環境なしの既定モードと、環境を用意する `--env` モードがある。指標は [LSP_RESOLUTION.md](LSP_RESOLUTION.md#13-正しさの検証) にある。
- 正解はフィクスチャ側の道具だけで検証する。`test_codes/_gt/check_ground_truth.py` が正解データの整合性を、`trace_oracle.py` が Python 3.12 で実際にデモを動かして各ケースの呼び出し先を確かめる。どちらも `graph_generator` を import しない。
- `scripts/gql_lint.py` が、skill とドキュメントの GQL がスキーマに合っているかを検査する。`python -m graph_generator skill --check` と `tests/test_skill.py` は、skill の生成部分がスキーマに合い、`.agents/skills/` が `.claude/skills/` と同じであることを確かめる。
- `scripts/cookbook_live.py` は、skill のクエリ集とレシピを Spanner のリモート MCP サーバーで実際に流す。課金が発生するので、テストの既定の実行には入らない。
- `python -m scripts.doccheck` がドキュメントをコードと照合する。リンクとアンカー、CLI のコマンド・フラグ・選択肢、`config.py` が読む設定キー、`NODE_SPEC` / `EDGE_SPEC` の表とカラム、GQL 例、禁止語・絵文字・感嘆符、未記入の検証表を見る。

導出が純関数なので、`evaluate` とテストは本番と同じコードで「誤ったエッジ 0」を直接確かめられます。

## 12. 主要な設計判断

| 判断 | 理由 |
|---|---|
| グラフに張るのは確定したエッジだけ。疑わしいものは `PossiblyCalls` か統計に隔離する | 誤ったエッジは、エッジが無いことより害が大きい |
| 呼び出し先は pyright の `definition` に問い合わせ、Python の実行時規則で確かめてから採る | 型検査器の答えは静的な型に基づき、実行時に走るコードと食い違う場面がある。選定の理由は [LSP_RESOLUTION.md](LSP_RESOLUTION.md#2-なぜ-pyright-か) |
| 環境はファイルだけで見つける。マネージャーのコマンドは使わない | `poetry env info` などはプラグインのインストールや環境の作成を起こしうる |
| pyright にはリポジトリの外に生成した設定を渡し、それをワークスペースのルートにする | リポジトリ自身の `pyrightconfig.json` が別の環境を指していても影響されない |
| インストールは `--provision-env` のときだけ、uv でホイールだけ、1 つずつ | ビルドコードを動かさず、リポジトリに書かず、1 つの失敗で全体が止まらない |
| ノード ID は（種別、リポジトリ、相対パス、qualname）のハッシュ。配布物名は列 | `pyproject.toml` で名前を変えても ID が変わらない |
| 同じモジュールパスを複数の提供元が持てば、どちらにも確定しない | 実行時にどちらが動くかはインストール順で決まる |
| `resolutions.json` は毎回作り直す | あるファイルの編集が別のファイルの答えを変える。pyright は十分に速い |
| `.pyi` は読まない。ラムダは自分のノードを持つ。`TYPE_CHECKING` の中の import はエッジにしない | 重複ノードを避ける。ラムダの本体は外側の関数と同時には走らない。型のための import は実行されない |
| デコレータ、入口、配布物は表ではなく列にする | 今の質問にはそれで足りる |
| リポジトリ間の線は `crossref` だけが引く。例外は履歴層の CommitModifies* と IncidentInvolves で、元のリポジトリのコミットと障害からそのスナップショットへ向かう | 1 つのリポジトリのクエリが他のリポジトリで汚れない |
| フレームワークの事実は専用の表に置き、呼び出しのエッジは今のまま変えない | 規約から推した呼び出しは確定ではない。リテラルで書かれた事実だけを別の表に持てば、呼び出しのエッジの「誤り 0」を崩さずに、ノード、ルート、外部リソースへの問いに答えられる |
| Phase 8 まで GCP に触れない | 抽出・解決・導出をローカルで検証できる |
| エージェントは Google の Spanner リモート MCP サーバーで読む。独自の MCP サーバーは持たない | エージェントと根拠の間にモデルを挟まない。デプロイして運用するものが無い |
| 表、カラム、値、クエリ例は skill にだけ書き、生成部分はスキーマから作る | エージェントの指示文や手書きの説明がスキーマから離れない |
| 埋め込みは Spanner に登録したモデルで書き、読む側も同じモデルを呼ぶ | 書く側と読む側のベクトルが、同じモデル、同じロケーションのものになる。Vertex AI を呼ぶのは Spanner のサービスエージェントなので、読む側は SQL だけで比べられ、Vertex AI のクライアントを持たない |
