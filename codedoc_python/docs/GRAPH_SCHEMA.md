# グラフスキーマ

Cloud Spanner に何が入るか（ノード表・エッジ表・ID の決め方）と、Python のソースコードがどの行になるか、どう問い合わせるかを説明します。
呼び出し先を確定する仕組みは [LSP_RESOLUTION.md](LSP_RESOLUTION.md)、フェーズの流れは [ARCHITECTURE.md](ARCHITECTURE.md)、配布物とリポジトリをまたぐエッジは [CROSS_PROJECT.md](CROSS_PROJECT.md)、接続先の設定は [../README.md](../README.md) に譲ります。

## 1. 問題: ファイルでは答えられない問い

生成した Wiki は「このファイルは何をするか」には答えますが、「`FeeCalculator.calculate` を呼んでいるのは誰か」「`FeeCalculator` の親クラスは何か」「この共有モジュールを変えたら何ファイルに波及するか」「`iryo-billing` の関数を別の配布物から呼んでいるのはどこか」には答えられません。これらは要素どうしの関係をたどる問いで、グラフとして持っていれば 1〜3 ホップの探索で決定的に答えられます。CodeDoc はそのためにソースコードを Spanner のプロパティグラフとして保存し、エージェントは Spanner のリモート MCP サーバーを通してこのグラフに GQL を投げます（skill `gql`。[README](../README.md#グラフへの問い合わせ)）。

## 2. ノード表

全ノード表に `repo`（所属リポジトリ）と `embedding ARRAY<FLOAT64>` があります。ベクトルが入るのは Files / Classes / Modules（Phase 10）と PullRequests / Issues / Incidents（モデル `HistoryEmbedding`。[8 節](#8-このグラフが表していないもの)）だけです。

| 表 | 1 行は何か | カラム | 作る処理 |
|---|---|---|---|
| Files | `.py` ファイル 1 つ | `file_id` `file_name` `extension` `directory` `path`（リポジトリからの相対パス） `origin`（package / script / test） `module`（Python のモジュール名） `distribution` `summary`（Phase 2 の要約） `repo` `embedding` | Phase 1 スキャン |
| Classes | クラス 1 つ。各ファイルの擬似クラス `<module>` も 1 行 | `class_id` `name` `qualname` `module` `fqcn`（`module.qualname`） `file_id` `kind`（class / protocol / abc / dataclass / enum / namedtuple / typeddict / exception / module） `decorators` `metaclass` `start_line` `end_line` `origin` `distribution` `summary` `repo` `embedding` | Phase 1.5 tree-sitter |
| Methods | 関数・メソッド・ラムダ・プロパティのアクセサ 1 つ。各ファイルの擬似メンバー `<module>`（トップレベルのコード）も 1 行 | `method_id` `name` `class_id` `file_id` `qualname` `fqmn`（`module.qualname`） `signature` `member_kind` `decorators` `return_type` `start_line` `end_line` `origin` `distribution` `entry_points` `summary` `repo` `embedding` | Phase 1.5 tree-sitter |
| Modules | 機能トピック 1 つ。Python のモジュールではない | `module_id` `name` `summary`（Phase 5 の要約） `repo` `embedding` | Phase 4 Gemini |
| Directories | ディレクトリ 1 つ | `dir_id` `name` `summary`（Phase 3 の要約） `repo` `embedding` | Phase 1 スキャン |
| LgGraphs | コードで組み立てる LangGraph の `StateGraph` 1 つ | `graph_id` `name`（`compile(name=...)` のリテラル。無ければ `holder`、モジュール直下なら変数名） `holder`（組み立てるメンバーの qualname） `state_schema`（書かれたとおりの状態スキーマ） `file_id` `line` `repo` `embedding` | Phase 1.7 フレームワーク層 |
| LgNodes | グラフのノード 1 つ。エッジが指す `__start__` と `__end__` の擬似ノードも 1 行 | `lg_node_id` `name`（LangGraph のノード名。Langfuse のスパン名と同じ） `path`（ノードのグラフを動かすノードの `path` を前に付けた名前。`brain/retrieve` の形） `kind`（function / subgraph / start / end） `graph_id` `file_id` `line` `repo` `embedding` | Phase 1.7 フレームワーク層 |
| LgStateKeys | 状態スキーマのクラスのキー 1 つ。リポジトリ内の基底クラスのキーも含む | `state_key_id` `name` `schema_class`（クラスの fqcn） `type`（書かれたとおりの注釈） `reducer`（`Annotated[...]` の 2 つ目の引数。無ければ空） `file_id` `repo` `embedding` | Phase 1.7 フレームワーク層 |
| ApiRoutes | FastAPI のルート 1 つ | `route_id` `method` `path`（ルーターと同じファイルの `include_router` の接頭辞を含む） `app`（宣言した変数。`create_app.app` の形） `file_id` `line` `distribution` `repo` `embedding` | Phase 1.7 フレームワーク層 |
| Resources | コードがリテラルで名指す外部リソース 1 つ | `resource_id` `kind`（firestore_collection / firestore_collection_group / langfuse_prompt / search_serving_config / search_engine / search_data_store / tasks_queue / env_var） `name`（リテラルでない部分は `*`） `repo` `embedding` | Phase 1.7 フレームワーク層 |
| Commits | git の最初の親だけをたどった履歴（first-parent）のコミット 1 つ | `commit_id` `sha`（40 桁） `short_sha`（先頭 12 桁） `parent_sha`（最初の親。ルートのコミットは空） `position`（first-parent の深さ。ルートのコミットが 1） `author`（名前だけ） `committed_at`（UTC の `YYYY-MM-DDTHH:MM:SSZ`） `subject` `message`（4,000 文字まで） `files`（変えたすべてのパスの JSON 配列） `pr_number`（件名が名指すプルリクエストの番号。無ければ 0） `snapshot`（完成したスナップショットのリポジトリ名。無ければ空） `repo`（元のリポジトリ名） `embedding` | `history` |
| PullRequests | コミットの件名が名指すプルリクエスト 1 つ。GitHub のトークンがあれば GitHub API が返すプルリクエスト 1 つ | `pr_id` `number` `title` `state`（open / closed / merged） `author` `merged_at` `merge_sha`（マージしたコミット） `url` `body`（4,000 文字まで） `source`（git / github） `repo`（元のリポジトリ名） `embedding`（タイトルと本文のベクトル） | `history` |
| Issues | GitHub の Issue 1 つ。プルリクエストは含まない | `issue_id` `number` `title` `state`（open / closed） `labels`（ラベル名の JSON 配列） `created_at` `closed_at`（開いていれば空） `url` `body`（4,000 文字まで） `repo`（元のリポジトリ名） `embedding`（タイトルと本文のベクトル） | `history`（GitHub API） |
| Incidents | 調べた障害 1 つ | `incident_id` `incident_key`（書く側が決めるキー） `title` `summary` `root_cause` `status`（open / resolved） `started_at` `resolved_at`（解決前は空） `issue_number`（追跡する Issue の番号。無ければ 0） `issue_url` `revision`（失敗したデプロイのリビジョン） `sha`（失敗したコミットの 40 桁の SHA） `lg_node`（障害が出た LangGraph ノードの `LgNodes.path`。`brain/retrieve` の形） `error_signature`（エラーの短い形） `repo`（元のリポジトリ名） `embedding`（障害の文章のベクトル） | 外部のツール。パイプラインは書かない |

- `Modules` という表名は PHP 版と共通にしてあるため、Python のモジュールとは別物です。Python のモジュール名は `Files.module`（と `Classes.module`）にあります。
- `distribution` は所属ユニットの配布物名（PEP 503 で正規化した名前）です。ID の材料ではありません。
- `member_kind` は function / method / classmethod / staticmethod / property_get / property_set / property_del / lambda / module_body のどれかです。
- `entry_points` は、その関数を指す `[project.scripts]` と `[project.gui-scripts]` の名前です。`decorators` と `entry_points` は文字列の JSON 配列で、無ければ `[]` です。`metaclass` は無ければ空文字です。
- `start_line` は、関数とメソッドでは `def` の行で、デコレータの行ではありません。デコレータの付いたクラスでは最初のデコレータの行です。
- Modules と Directories 以外のノードは tree-sitter とスキャンから機械的に作るので、同じコードなら毎回同じになります。Modules だけは Gemini がファイル要約から推論したもので、名前も粒度も実行ごとに揺れます。
- LgGraphs、LgNodes、LgStateKeys、ApiRoutes、Resources はフレームワーク層の表です。Phase 1.7 が書く `frameworks.json` の事実から Phase 8 が作ります。何が行になるかは [8 節](#8-このグラフが表していないもの) にあります。
- Commits と PullRequests は履歴層の表です。`history` が git から書きます。`repo` は元のリポジトリ名で、コミットが変えたコードのノードはスナップショット `<repo>@<sha12>` にあります。`snapshot` が空でないコミット（完成の印）だけが CommitModifies* のエッジを持ちます。プルリクエストは、件名の `Merge pull request #N from ...`（マージコミット）か末尾の `(#N)`（squash コミット）から読みます。
- `GITHUB_TOKEN` があれば、`history` は GitHub API も読みます。API のプルリクエストが同じ番号の git のものを置き換え（`source` が github になり、作成者・状態・本文が入る）、Issues と PullRequestClosesIssue が加わります。
- Incidents と、そこから出る IncidentCausedBy・IncidentFixedBy・IncidentInvolves は、障害を記録する外部のツールが書きます。パイプライン（`history` も Phase 8〜10 も）は書きません。

### qualname の文法

PEP 3155 に従い、ノードを分けるために次を加えます。

| 定義 | qualname |
|---|---|
| メソッド | `Cls.method` |
| 入れ子のクラス | `Outer.Inner` |
| 入れ子の関数 | `outer.<locals>.inner` |
| ラムダ | `outer.<locals>.<lambda@L>`（L は行番号。CPython ではすべて `<lambda>` だが、ラムダごとにノードを分ける） |
| プロパティのアクセサ | `Cls.prop{get}`、`Cls.prop{set}`、`Cls.prop{del}` |
| トップレベルのコード | `<module>` |

- `@overload` の宣言は実装に畳み、数だけを持ちます。
- 1 つのファイルで同じ qualname を 2 回定義すると（再定義やプラットフォームの分岐）1 ノードにまとめ、すべての定義の名前の範囲を持ちます。表示は最後の定義です。
- 入れ子の関数とラムダは、一番外側の定義が属するクラス（または `<module>`）のメソッドになります。
- モジュール直下の関数は `<module>` 擬似クラスのメソッドです。

## 3. エッジ表

すべて `edge_id`（主キー）、source 列、destination 列、補助列の形です。向きはプロパティグラフ定義の `SOURCE KEY` / `DESTINATION KEY` が決めます。

| 表 | 向き | カラム | 書く処理 | 何から作るか |
|---|---|---|---|---|
| DirContainsFile | Directory → File | `edge_id` `dir_id` `file_id` | Phase 9 | ディレクトリツリー |
| FileDefinesClass | File → Class | `edge_id` `file_id` `class_id` | Phase 9 | エンティティ |
| ClassDefinesMethod | Class → Method | `edge_id` `class_id` `method_id` | Phase 9 | エンティティ |
| FileBelongsToModule | File → Module | `edge_id` `file_id` `module_id` | Phase 9 | トピックの関連ファイル |
| FileImports | File → File | `edge_id` `source_file` `target` `import`（モジュール名） `resolution`（記録の `via`。例 `lsp`） | Phase 9 | `resolved` の `import` サイトで、相手がこのリポジトリのファイル。`if TYPE_CHECKING:` の中の import は実行されないので除き、数だけ数える |
| FileDependsOn | File → File | `edge_id` `source_file` `target_file` `resolution`（常に `resolved`） | Phase 9 | 上の FileImports と、MethodCalls、ClassInherits が届くファイル（自分自身を除く） |
| ClassInherits | Class → Class | `edge_id` `child_class` `parent_class` `kind`（extends） `resolution`（記録の `via`） | Phase 9 | `resolved` の `base` サイトで、相手がこのリポジトリのクラス |
| MethodCalls | Method → Method | `edge_id` `caller_method` `callee_method` `callee_name` `resolution`（lsp / iface-impl / convention:<規則> / import-table） `site_kind` `call_line` | Phase 9 | `resolved` の記録で、相手がこのリポジトリの Methods のノード。`static_target` を持つ記録（U1）は、抽象メソッドへの `lsp` の行をもう 1 本足す |
| PossiblyCalls | Method → Method | `edge_id` `caller_method` `callee_method` `callee_name` `reason` `candidate_count` | Phase 9 | `ambiguous` の候補、U1 で実装が 2 つ以上の候補（理由 `override`）、`unresolved` の `call` の同名候補（理由 `name-heuristic`） |
| CrossRepoRef | Class → Class | `edge_id` `source_class` `target_class` `source_repo` `target_repo` `symbol` `kind`（import / extends / new） | `crossref` | ピアのクラスへの import、継承、コンストラクタ呼び出し |
| CrossRepoCalls | Method → Method | `edge_id` `caller_method` `callee_method` `source_repo` `target_repo` `symbol` `site_kind` | `crossref` | ピアの関数・メソッドの呼び出し |
| LgGraphHasNode | LgGraph → LgNode | `edge_id` `graph_id` `lg_node_id` | Phase 9 | フレームワーク層のノード |
| LgEdges | LgNode → LgNode | `edge_id` `source_node` `target_node` `kind`（static / conditional） `branch`（条件付きエッジの path_map のキー。無ければルーターの戻り値。静的なエッジは空） `router`（ルーター関数の fqmn。解決できなければ空） `line` | Phase 9 | `add_edge`、`set_entry_point`、`set_finish_point`、`add_sequence`、`add_conditional_edges`、`set_conditional_entry_point` |
| LgNodeRuns | LgNode → Method | `edge_id` `lg_node_id` `method_id` `role`（action / router） | Phase 9 | ノードが動かす関数（action）と、ノードから出る条件付きエッジのルーター（router） |
| LgNodeInvokesGraph | LgNode → LgGraph | `edge_id` `lg_node_id` `graph_id` | Phase 9 | サブグラフのノードと、本体でコンパイル済みのグラフを `invoke` などで動かす関数のノード |
| LgNodeReadsKey | LgNode → LgStateKey | `edge_id` `lg_node_id` `state_key_id` `line` | Phase 9 | ノードの関数の本体にある `state["k"]` と `state.get("k")` |
| LgNodeWritesKey | LgNode → LgStateKey | `edge_id` `lg_node_id` `state_key_id` `line` | Phase 9 | ノードの関数が返す辞書のリテラルのキー |
| RouteHandledBy | ApiRoute → Method | `edge_id` `route_id` `method_id` | Phase 9 | ルートのハンドラ |
| MethodEnqueuesTo | Method → ApiRoute | `edge_id` `method_id` `route_id` `http_method` `url_path` `queue` `call_line` | Phase 9 | Cloud Tasks の `create_task`。メソッドと URL のパスがリテラルで、リポジトリのルートの 1 つだけに合うもの |
| MethodUsesResource | Method → Resource | `edge_id` `method_id` `resource_id` `api` `call_line` | Phase 9 | 外部リソースを名指すコード |
| CommitModifiesFile | Commit → File | `edge_id` `commit_id` `file_id` `lines_added` `lines_deleted` | `history` | `git diff --numstat`。コミットのスナップショットにあるファイル。親のスナップショットにしか無いファイル（消したファイル）は親のノード |
| CommitModifiesClass | Commit → Class | `edge_id` `commit_id` `class_id` `change`（added / modified / deleted） `lines_added` `lines_deleted` | `history` | `git diff -U0` の行のうち、クラスの本体にあってメソッドの外にあるもの |
| CommitModifiesMethod | Commit → Method | `edge_id` `commit_id` `method_id` `change` `lines_added` `lines_deleted` | `history` | `git diff -U0` の行。その行を含む一番内側の関数・メソッドに数え、どれにも入らない行はファイルの `<module>` メンバーに数える。消した関数は親のスナップショットのノード |
| CommitInPullRequest | Commit → PullRequest | `edge_id` `commit_id` `pr_id` | `history` | コミットの件名が名指すプルリクエスト。GitHub API でマージ済みのプルリクエストの `merge_commit_sha` が、たどったコミットの SHA と同じときも張る（rebase マージを含む） |
| PullRequestClosesIssue | PullRequest → Issue | `edge_id` `pr_id` `issue_id` | `history`（GitHub API） | プルリクエストの本文と、そのプルリクエストのコミットのメッセージにある閉じるキーワード（`Fixes #N`、`closes: #N` など）。GitHub API が返した Issue にだけ張る |
| IncidentCausedBy | Incident → Commit | `edge_id` `incident_id` `commit_id` `confidence`（0〜100） | 外部のツール | 障害の原因とみなしたコミット |
| IncidentFixedBy | Incident → PullRequest | `edge_id` `incident_id` `pr_id` | 外部のツール | 障害を直したプルリクエスト |
| IncidentInvolves | Incident → Method | `edge_id` `incident_id` `method_id` `role`（cause / symptom） | 外部のツール | 障害に関わった関数。スナップショット `<repo>@<sha12>` のノードを指す |

このグラフの約束は次のとおりです。

- MethodCalls / ClassInherits / FileImports / FileDependsOn は、Phase 1.6 が `resolved` にした記録で、相手がこのリポジトリのノードのものからしか作らない。
- `external`（標準ライブラリ、サードパーティ、ピア）、`builtin`、`dynamic` は数えるだけで、エッジにしない。ピアの相手は `crossref` が CrossRepo* にする。
- コンストラクタの相手がクラスのとき（リポジトリ内の `__init__` が走ると確定できないとき）は MethodCalls を作らない。
- 1 サイトの候補が `POSSIBLY_CALLS_MAX_CANDIDATES`（既定 5）を超えると、そのサイトの PossiblyCalls は 1 本も書かず、数だけ数える。
- 同じ（表、source、target）の行は 1 本にまとめ、最初のサイトの `call_line` と `site_kind` を残す。LgEdges だけは、同じ 2 ノードの間でも `kind` と `branch` ごとに 1 本にする。
- フレームワーク層のエッジは Phase 1.7 の事実からだけ作り、MethodCalls などの呼び出しのエッジには足さない。両端のどちらかがこの実行のノードに無い事実は行にせず、Phase 9 の統計の `framework_unmapped` に数える。
- PullRequestClosesIssue は、GitHub API を読めたときだけ、API が返した Issue にだけ張る。Incidents の 3 つのエッジは外部のツールだけが書く。
- 履歴層の CommitModifies* は、完成の印を持つコミットからだけ作る。行き先はそのコミットのスナップショットのノードで、消したコードは親のスナップショットのノードである（親のスナップショットも完成しているとき）。印はスナップショットの行から推測せず、`history --indexed` だけが付ける。どちらのスナップショットにも無いパス（`.py` 以外のファイルなど）は `Commits.files` にだけ残る。

status ごとの判断は [LSP_RESOLUTION.md](LSP_RESOLUTION.md#10-status-と理由) にあります。

## 4. 具体例: F1 の `fee_page` から `FeeCalculator.calculate` へ

フィクスチャ F1 を `repo=iryo-kanri-system`、`ID_PREFIX=a` で処理したときの行です。`patient-portal` と `iryo-billing` は同じリポジトリの別の配布物です。

`patient-portal/src/iryo/portal/fees.py`（配布物 `patient-portal`）:

```python
from iryo.billing import FeeCalculator, PointMath


def fee_page(points: int) -> str:
    fee = FeeCalculator()
    total = fee.calculate(points, 146)
    return "料金 " + str(PointMath.to_yen(int(total))) + "円"
```

`iryo-billing/src/iryo/billing/fee.py`（配布物 `iryo-billing`。先頭 15 行）:

```python
import functools
from typing import overload

from iryo.kernel.tracing import as_audit_step, registered, retry, traced


class FeeCalculator:
    @overload
    def calculate(self, a: int, b: int) -> int: ...

    @overload
    def calculate(self, a: float, b: float) -> float: ...

    def calculate(self, a: float, b: float) -> float:
        return a + b
```

`iryo/billing/__init__.py` は `FeeCalculator` と `PointMath` を再エクスポートしています。`PointMath.to_yen` は `iryo-billing/src/iryo/billing/pointmath.py` の `@staticmethod` です。

**Phase 1（ユニット）**: `patient-portal`（マネージャー `pixi`、import ルート `patient-portal/src`）と `iryo-billing`（マネージャー `hatch`、import ルート `iryo-billing/src`）。`patient-portal` は `iryo-billing` を依存として宣言しているので、`patient-portal/src` の実行環境の `extraPaths` に、依存するほかのユニットのルートと並んで `iryo-billing/src` が入ります。

**Phase 1.5（エンティティ）**: `fees.py` は `module=iryo.portal.fees`、`unit=patient-portal`、`origin=package` です。擬似クラス `<module>` に、メンバー `<module>`（module_body。1 行目の import サイト `billing` を持つ）と `fee_page`（function、4〜7 行目）が入ります。`fee_page` のサイト（行:UTF-16 桁）は `FeeCalculator`（call、5:10）、`calculate`（call、6:16）、`str`（call、7:19）、`to_yen`（call、7:33）、`int`（call、7:40）、`+`（operator、7:17 と 7:53。リポジトリ内に `__add__` を定義するクラスがあるので出る）です。`fee.py` の `calculate` は、2 つの `@overload` 宣言を実装に畳んだ 1 つのメンバーです。

**Phase 1.6（解決）**

| サイト | 結果 |
|---|---|
| `billing`（import） | `resolved`（`lsp`）。相手はモジュール `iryo.billing`（`iryo-billing/src/iryo/billing/__init__.py`） |
| `FeeCalculator()` | `resolved`（`convention:init`）。相手はクラス `iryo.billing.fee.FeeCalculator`。MRO のどこにも `__init__` が無いので（H3）、`__init__` へのエッジは作らない |
| `fee.calculate(...)` | `resolved`（`lsp`）。相手は `iryo.billing.fee.FeeCalculator.calculate`。`@overload` の宣言は実装に畳む |
| `PointMath.to_yen(...)` | `resolved`（`lsp`）。相手は `iryo.billing.pointmath.PointMath.to_yen`。`staticmethod` は透明なデコレータなので G6 は働かない |
| `str(...)`、`int(...)` | `builtin` |
| `+`（2 か所） | `unresolved`（理由 `no-rule`）。左辺が文字列リテラルで H1 が型を確かめられないので R6 は働かず、エッジにならない |

**Phase 8（ノード）**

| 表 | 主キー | 主な値 |
|---|---|---|
| Files | `a_5e903c5bc6ee6618` | `path=patient-portal/src/iryo/portal/fees.py` `module=iryo.portal.fees` `distribution=patient-portal` `origin=package` `repo=iryo-kanri-system` |
| Files | `a_c275be3de31de70b` | `path=iryo-billing/src/iryo/billing/fee.py` `module=iryo.billing.fee` `distribution=iryo-billing` |
| Classes | `a_fa782e01c591a0c2` | `name=<module>` `qualname=<module>` `fqcn=iryo.portal.fees.<module>` `kind=module` `file_id=a_5e903c5bc6ee6618` |
| Classes | `a_f46190f87a4a72ba` | `name=FeeCalculator` `qualname=FeeCalculator` `fqcn=iryo.billing.fee.FeeCalculator` `kind=class` `start_line=7` `distribution=iryo-billing` |
| Methods | `a_5deefb24cdeb950b` | `name=<module>` `qualname=<module>` `fqmn=iryo.portal.fees.<module>` `member_kind=module_body` |
| Methods | `a_2104de4bc619da99` | `name=fee_page` `qualname=fee_page` `fqmn=iryo.portal.fees.fee_page` `member_kind=function` `return_type=str` `start_line=4` `end_line=7` `distribution=patient-portal` |
| Methods | `a_fd16b6c827595395` | `name=calculate` `qualname=FeeCalculator.calculate` `fqmn=iryo.billing.fee.FeeCalculator.calculate` `member_kind=method` `return_type=float` `start_line=14` `end_line=15` `distribution=iryo-billing` |
| Methods | `a_4606e1bff2a68a9c` | `name=to_yen` `qualname=PointMath.to_yen` `fqmn=iryo.billing.pointmath.PointMath.to_yen` `member_kind=staticmethod` |

**Phase 9（エッジ）**

| 表 | source → destination | 補助列 |
|---|---|---|
| DirContainsFile | `patient-portal/src/iryo/portal` → `fees.py` | |
| FileDefinesClass | `fees.py` → `<module>` | |
| ClassDefinesMethod | `<module>` → `<module>`（メンバー）、`<module>` → `fee_page` | |
| FileImports | `fees.py` → `iryo-billing/src/iryo/billing/__init__.py` | `import=iryo.billing` `resolution=lsp` |
| FileDependsOn | `fees.py` → `__init__.py`、`fees.py` → `fee.py`、`fees.py` → `pointmath.py` | `resolution=resolved` |
| MethodCalls | `fee_page` → `FeeCalculator.calculate` | `callee_name=calculate` `resolution=lsp` `site_kind=call` `call_line=6` |
| MethodCalls | `fee_page` → `PointMath.to_yen` | `callee_name=to_yen` `resolution=lsp` `site_kind=call` `call_line=7` |
| PossiblyCalls | なし | `ambiguous` のサイトが無い。`+` の 2 サイトは `unresolved` なので、どの表にも行を作らない |

`FeeCalculator()` はクラスに解決したので MethodCalls になりません。`str` と `int` は `builtin` なので数えるだけです。`fee_page` → `calculate` の行は、両端の `distribution` が `patient-portal` と `iryo-billing` で違う、同じリポジトリの中で配布物をまたぐ呼び出しです。「エッジが無い」は「呼んでいない」ではなく、「相手がグラフの外にある」か「確定できなかった」場合を含みます。

## 5. ID 規則

ノードの ID は `pipeline._make_id(kind, repo, relpath, qualname)` が作ります。

```
ID = ID_PREFIX + "_" + sha256(kind + "\0" + repo + "\0" + relpath + "\0" + qualname) の 16 進の先頭 16 桁
```

| ノード | 材料 |
|---|---|
| File | (`file`, repo, 相対パス, "") |
| Class | (`class`, repo, 相対パス, クラスの qualname。擬似クラスは `<module>`) |
| Method | (`method`, repo, 相対パス, メンバーの qualname) |
| Directory | (`dir`, repo, リポジトリからの相対ディレクトリ, "") |
| Module（トピック） | (`module`, repo, トピック名, "") |
| LgGraph | (`lg_graph`, repo, 相対パス, `<holder>\|<var>`。`var` は `StateGraph(...)` を代入した変数) |
| LgNode | (`lg_node`, repo, グラフのキー `<相対パス>\|<holder>\|<var>`, ノード名) |
| LgStateKey | (`state_key`, repo, スキーマのクラスの相対パス, `<クラスの qualname>.<キー>`) |
| ApiRoute | (`api_route`, repo, 相対パス, ルートのキーの `<相対パス>\|` より後ろ。`<scope>.<var>:<METHOD> <path>` の形) |
| Resource | (`resource`, repo, `kind`, `name`) |
| Commit | (`commit`, repo, コミットの SHA（40 桁）, "") |
| PullRequest | (`pull_request`, repo, 番号を 10 進で書いた文字列, "") |
| Issue | (`issue`, repo, 番号を 10 進で書いた文字列, "") |
| Incident | (`incident`, repo, `incident_key`, "") |
| エッジ | (`edge`, 表名, source の ID, target の ID) |
| LgEdges のエッジ（例外） | (`edge`, `LgEdges`, source の ID, `<target の ID>\|<kind>\|<branch>`) |

- 区切りの `\0` はパスにも名前にも現れないので、別の入力が同じ文字列にならない。
- 相対パスなので、リポジトリをどのマシンのどこに置いて解析しても同じ ID になる。
- qualname を含むので、別ファイル・別クラスの同名メソッドが 1 ノードに混ざらない。同じ ID に別のシンボルが当たったら、Phase 8 が止まる。
- `repo` を含むので、別リポジトリの同じ相対パス・同じ qualname も別ノードになる。
- `--revision SHA` で投入したスナップショットは、リポジトリ名が `<repo>@<sha12>`（SHA の先頭 12 桁。`py_model.snapshot_name`）になる。名前が ID の材料なので、同じコードでもスナップショットごとに別のノードになり、ほかのスナップショットの行を上書きしない。
- Commit、PullRequest、Issue、Incident の `repo` は元のリポジトリ名で、スナップショットの名前ではない。同じコミットは何度たどっても同じ ID になり、`history` を実行し直すと同じ行が上書きされる。
- Incident の ID は書く側が決める `incident_key` から作る。Incidents を書く外部のツールは、この式で障害とエッジの ID を計算する。
- 配布物名は含めない。`pyproject.toml` で名前を変えても ID は変わらない。
- ID は抽出結果から作るので、pyright が失敗しても変わらない。
- `_make_id` の材料を変えたら `ID_SCHEME`（現在 1）を上げる。`graph_checkpoint.json` と `graph_meta.json` に記録され、古いスキームのチェックポイントは捨てられ、`crossref` は古いスキームのリポジトリを飛ばす。フレームワーク層と履歴層の種別（`lg_graph`、`commit`、`issue`、`incident` など）は既存のノードの材料を変えないので、`ID_SCHEME` は 1 のままである。
- LgEdges だけは、エッジの ID に `kind` と `branch` を含める。同じ 2 ノードへの 2 つの分岐や、同じ 2 ノードの間の静的なエッジと条件付きエッジが別の行に残り、どちらの `branch` も `kind` も失われない。ほかのエッジ表は（表、source、target）ごとに 1 行で、最初のサイトが残る。
- 書き込みは `insert_or_update` なので、同じコードを再解析すれば同じ行が上書きされる。削除・改名されたファイルの行は残る。

## 6. プロパティグラフと接続

グラフ名は `GRAPH_NAME`（既定 `code_graph_a`）で、`setup_spanner_graph.graph_ddl()` が 14 のノード表と 28 のエッジ表を束ねて `CREATE OR REPLACE PROPERTY GRAPH` します。続けて `setup_spanner_graph.model_ddl()` が埋め込みのモデル `HistoryEmbedding` を `CREATE OR REPLACE MODEL` で登録します（[8 節](#8-このグラフが表していないもの)）。既定の接続先はインスタンス `codedoc-instance`、データベース `codedoc-python` で、`.env` で変えます。

```bash
gcloud spanner databases execute-sql codedoc-python --instance=codedoc-instance \
  --sql="GRAPH code_graph_a MATCH (c:Classes) RETURN COUNT(c) AS classes"
```

## 7. GQL クエリ集

GQL は `GRAPH <名前> MATCH (...)-[:エッジ]->(...) RETURN ...` の形です。最後の `RETURN` ではノードそのものではなくプロパティを返します。複数のリポジトリを置いている場合は `WHERE n.repo = '<repo>'` で絞り、厳密に指すときは `fqcn` / `fqmn` を使います（単純名は重複します）。

同じ名前の列を 2 つ返すと Spanner はクエリを拒むので、`caller.fqmn AS caller` のように別名を付けます。エージェント向けのクエリ集（値はすべてパラメータで渡す）は skill `gql` の [references/cookbook.md](../.claude/skills/gql/references/cookbook.md) にあります。

```sql
-- 存在確認（通常の SQL）
SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = '' ORDER BY TABLE_NAME;
SELECT PROPERTY_GRAPH_NAME FROM INFORMATION_SCHEMA.PROPERTY_GRAPHS;
SELECT MODEL_NAME FROM INFORMATION_SCHEMA.MODELS;

-- 件数
GRAPH code_graph_a MATCH (f:Files) RETURN COUNT(f) AS files;
GRAPH code_graph_a MATCH (m:Methods) RETURN m.repo, m.distribution, COUNT(m) AS methods GROUP BY m.repo, m.distribution;

-- このメソッドを呼んでいるのは誰か（確定したエッジだけ）
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods {fqmn: 'iryo.billing.fee.FeeCalculator.calculate'})
RETURN caller.fqmn, e.resolution, e.site_kind, e.call_line;

-- このメソッドが呼んでいるもの（確定と候補）
GRAPH code_graph_a
MATCH (caller:Methods {fqmn: 'iryo.portal.fees.fee_page'})-[e:MethodCalls]->(callee:Methods)
RETURN callee.fqmn, callee.distribution, e.resolution, e.site_kind;
GRAPH code_graph_a
MATCH (caller:Methods {fqmn: 'iryo.portal.fees.fee_page'})-[p:PossiblyCalls]->(callee:Methods)
RETURN callee.fqmn, p.reason, p.candidate_count;

-- 演算子・with・プロパティなど、普通の呼び出し以外で確定したもの
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods)
WHERE e.site_kind <> 'call'
RETURN caller.fqmn AS caller, e.site_kind, callee.fqmn AS callee LIMIT 20;

-- Python の実行時規則で確定したもの
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods)
WHERE STARTS_WITH(e.resolution, 'convention:')
RETURN caller.fqmn AS caller, callee.fqmn AS callee, e.resolution LIMIT 20;

-- クラスのメソッド一覧
GRAPH code_graph_a
MATCH (c:Classes {fqcn: 'iryo.billing.fee.FeeCalculator'})-[:ClassDefinesMethod]->(m:Methods)
RETURN m.qualname, m.member_kind, m.signature, m.decorators;

-- Python モジュールの関数とトップレベルのコード
GRAPH code_graph_a
MATCH (f:Files {module: 'iryo.billing.fee'})-[:FileDefinesClass]->(c:Classes {kind: 'module'})-[:ClassDefinesMethod]->(m:Methods)
RETURN m.qualname, m.member_kind;

-- 子孫クラス（最大 5 階層）と祖先クラス
GRAPH code_graph_a
MATCH (child:Classes)-[:ClassInherits]->{1,5}(base:Classes {fqcn: 'iryo.data.repository.Repository'})
RETURN DISTINCT child.fqcn, child.distribution;
GRAPH code_graph_a
MATCH (c:Classes {fqcn: 'iryo.domain.entity.Inpatient'})-[:ClassInherits]->{1,5}(ancestor:Classes)
RETURN DISTINCT ancestor.fqcn;

-- ファイルの import 先と、このファイルに依存しているファイル（最大 3 ホップ）
GRAPH code_graph_a
MATCH (a:Files {module: 'iryo.portal.fees'})-[e:FileImports]->(b:Files)
RETURN b.module, e.import;
GRAPH code_graph_a
MATCH (affected:Files)-[:FileDependsOn]->{1,3}(f:Files {module: 'iryo.billing.fee'})
RETURN DISTINCT affected.path;

-- 循環依存
GRAPH code_graph_a
MATCH (a:Files)-[:FileDependsOn]->{2,6}(a)
RETURN DISTINCT a.path;

-- コマンドの入口になっている関数（entry_points は JSON 配列）
GRAPH code_graph_a
MATCH (m:Methods)
WHERE m.entry_points <> '[]'
RETURN m.entry_points, m.fqmn;


-- 機能トピックに属するファイル
GRAPH code_graph_a
MATCH (f:Files)-[:FileBelongsToModule]->(t:Modules {name: '会計'})
RETURN f.path, f.module;

-- フレームワーク層: LangGraph のノードと、それが動かす関数（action）とルーター（router）
GRAPH code_graph_a
MATCH (n:LgNodes)-[r:LgNodeRuns]->(m:Methods)
RETURN n.path AS node_path, r.role, m.fqmn;

-- フレームワーク層: Cloud Tasks のタスクを作るコードから、受けるルートとそのハンドラへ
GRAPH code_graph_a
MATCH (src:Methods)-[q:MethodEnqueuesTo]->(r:ApiRoutes)-[:RouteHandledBy]->(h:Methods)
RETURN src.fqmn AS enqueuer, q.queue, r.method, r.path, r.distribution, h.fqmn AS handler;

-- 履歴層: 文章に近い過去の障害と、それを直したプルリクエスト（通常の SQL。問いの文章も同じモデルで埋め込む）
SELECT i.incident_key, i.title, p.url AS fix_pr_url, COSINE_DISTANCE(i.embedding, q.qv) AS distance
FROM Incidents i
CROSS JOIN (SELECT embeddings.values AS qv FROM ML.PREDICT(MODEL HistoryEmbedding,
            (SELECT 'キューが見つからない' AS content, 'RETRIEVAL_QUERY' AS task_type))) q
LEFT JOIN IncidentFixedBy f ON f.incident_id = i.incident_id
LEFT JOIN PullRequests p ON p.pr_id = f.pr_id
WHERE i.embedding IS NOT NULL
ORDER BY distance
LIMIT 5;
```

配布物とリポジトリをまたぐクエリは [CROSS_PROJECT.md](CROSS_PROJECT.md#6-グラフでの見え方) にあります。

## 8. このグラフが表していないもの

- 呼び出し・継承・import のエッジは確定したものだけである。標準ライブラリやサードパーティへの呼び出し（`external`）、組み込み関数（`builtin`）、実行時に相手が決まる呼び出し（`dynamic`）は数えるだけで線にならない。エッジが無いことは呼んでいないことを意味しない。
- `C()` は、リポジトリ内の `__init__` が走ると確定したときだけ `C.__init__` への線になる。外部の基底、`@dataclass` の生成、`Enum` などでは線が無い。
- PossiblyCalls は近似である。`candidate_count` が大きいほど当てにならず、候補が上限を超えるサイトは張られない。
- `TYPE_CHECKING` が真のときだけ走る分岐（`if TYPE_CHECKING:`、`elif TYPE_CHECKING:`、`if not TYPE_CHECKING:` の後の分岐）の中の import は、`def` の中を含めてどの深さでも FileImports にならず、FileDependsOn にも数えない（抽出の記録の `type_checking` で除く）。
- デコレータは `decorators` カラムの文字列で、デコレータへの線は無い（デコレータの呼び出し自体は `site_kind = 'decorator'` の MethodCalls になる）。
- Modules と FileBelongsToModule は LLM 由来で、実行ごとに変わる。
- `embedding` は Files / Classes / Modules と PullRequests / Issues / Incidents にしか入らない。前の 3 つは Phase 10 が書き、モデルとロケーションは設定 `EMBED_MODEL` と `EMBED_LOCATION` で決まる。後の 3 つはモデル `HistoryEmbedding` のベクトルで、`setup spanner` が `HISTORY_EMBED_MODEL` と `EMBED_LOCATION` の Vertex AI のモデルを Spanner に登録する。`history` がプルリクエストと Issue のタイトルと本文を、Incidents を書くツールが障害の文章を `ML.PREDICT` で埋め込み、読む側も同じモデルで問いの文章を埋め込んで `COSINE_DISTANCE` で比べる（[7 節](#7-gql-クエリ集)）。2 つのモデルが違えば、Phase 10 のベクトルと `HistoryEmbedding` のベクトルは比べられない。
- 埋め込みは `embedding` が空の行にだけ書く。あとで本文が変わった行（git のプルリクエストを GitHub API のものが置き換えたときなど）は、前のベクトルのまま残る。
- `summary` が自然文なのは Files / Directories / Modules だけで、Classes は `<module.qualname>: <kind>`、Methods は fqmn の短いラベルである。
- 再投入は upsert なので、消えたり改名したりしたシンボルの行は残る。`--revision` で投入したスナップショット（[5 節](#5-id-規則)）の中では起きない。スナップショットは 1 つのコミットから一度だけ書き、作り直すときは `forget` で行を消してから投入する。
- 履歴層は first-parent の履歴だけを持つ。マージで入ったブランチのコミットは行にならず、マージコミットは最初の親との差分として数える。GitHub API を読まないとき、プルリクエストは件名の書式から読むので、番号を件名に書かないマージ（rebase マージなど）は数えない。この書式は GitHub が既定で使うものだが、GitHub のドキュメントには書かれていない（2026-11-03 に確認）。API を読めば、マージ済みのプルリクエストの `merge_commit_sha` でコミットとつなぐ。変えた行は、スナップショットの関数とクラスの行の範囲で数える。関数の `start_line` は `def` の行なので、関数のデコレータの行は外側のクラスか `<module>` に数える。
- フレームワーク層の表には、コードにリテラルで書かれた事実だけが行になる。ループで足すノード、解決できないアクション、実行時に組み立てる URL、リテラルでない名前は `frameworks.json` の `stats` に数えるだけで、行にならない。呼び出しの解決はフレームワークの規約を解釈しないので、フレームワーク層は MethodCalls を足さない。
- GitHub API は 1 回の実行で 1 回だけ試す。トークンが無い、または API が使えない（401、403、429、5xx、接続エラー）ときは警告を 1 行出し、git から読めた行だけを書く。API の行は全部書くか 1 行も書かないかで、途中までの行は残らない。プルリクエストと Issue は、それぞれ新しい方から最大 1,000 件（100 件ずつ 10 ページ）を読む。閉じるキーワードは同じリポジトリの `#N` だけを読み、`OWNER/REPO#N` は読まない。
- Incidents とその 3 つのエッジはパイプラインが書かない。障害を記録する外部のツールが無ければ、これらの表は空である。
