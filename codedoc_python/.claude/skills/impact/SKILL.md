---
name: impact
description: Python の関数、メソッド、クラス、ファイル、モジュール、配布物を変えたときに何が影響を受けるかを、codedoc_python のコードグラフ（Cloud Spanner Graph）に Spanner のリモート MCP サーバーで GQL を投げて調べ、確定・候補・解析の範囲外・記録なしを分けた日本語の影響調査レポートを path:line の根拠付きで書きます。改修の影響範囲、呼び出し元、継承とオーバーライド、import と依存、配布物やリポジトリをまたぐ利用を問われたときに使います。グラフへの書き込みとパイプラインの実行はしません。
---

# 影響調査

「この関数（メソッド、クラス、ファイル、Python モジュール、配布物）を変えたら、何が影響を受けるか」に、コードグラフの事実だけで答えます。答えは [resources/report-template.md](resources/report-template.md) の節に沿ったレポートにまとめます。GQL は [resources/impact-recipes.md](resources/impact-recipes.md) の I1〜I28 と、gql スキルのクックブック（[../gql/references/cookbook.md](../gql/references/cookbook.md)）の ID で引きます。

## 接続

Spanner のリモート MCP サーバーで `create_session` を呼び、返ったセッションで `execute_sql_readonly` を呼びます。設定と手順は [../gql/SKILL.md](../gql/SKILL.md) と [../gql/references/connect.md](../gql/references/connect.md) にあります。読み取りだけで、値はすべて STRING のパラメータで渡します。表、カラム、値の一覧は [../gql/references/schema.md](../gql/references/schema.md) です。MCP がつながらないときは、skill `setup` で準備します。

## 手順

1. **対象を 1 つのノードに決めます。** 人が言った名前をグラフのキーにします。推測では決めません。

   | 入力 | キー（パラメータ） | 決め方 |
   |---|---|---|
   | 関数・メソッド | `@repo`、`@path`、`@fqmn` | I2 |
   | クラス | `@repo`、`@path`、`@fqcn` | I9 |
   | ファイル | `@repo`、`@path` | `path` はリポジトリからの相対パスです |
   | Python モジュール、パッケージ | `@repo`、`@module` | I21 でファイルにします |
   | 配布物 | `@repo`、`@distribution` | I1 |
   | スタックトレースのフレーム（ファイルと行） | `@repo`、`@path`、`@line` | gql スキルのクックブックの F5 で関数を決め、L6 でその関数を動かす LangGraph のノードを引きます。フレームワーク層（ノード、ルート、Cloud Tasks、外部リソース）は L1〜L8 です |

   - 1 つのグラフに複数のリポジトリが入ります。`repo` を必ず決めます（I1）。
   - 単純名（`name`）は重なります。`calculate` のように名前だけのときは、クックブックの `F` のレシピで候補を並べ、人に選んでもらいます。
   - `fqmn` と `fqcn` も、同じリポジトリの中で重なることがあります。import ルートの外の緩いスクリプトはファイル名がモジュール名になるので、別のディレクトリの 2 つの `run.py` はどちらも `run.main` です。2 つの配布物が同じモジュールパスのパッケージを持つときも重なります。I2 と I9 は当たる行をすべて `path` 付きで返すので、2 行以上なら全部を見せて人に選んでもらいます。
   - Python のモジュールは `Files.module` です。`Modules` 表は Gemini がまとめたトピックで、Python のモジュールではありません。
2. **件数を先に数えます。** 呼び出し元、依存、下位クラス、配布物やリポジトリをまたぐ利用のように多くなりうる一覧は、先に件数を数え、それから `LIMIT` 付きのレシピで一覧します。数え方は [impact-recipes.md](resources/impact-recipes.md) の「使い方」にあります。件数が `LIMIT` を超えたら、レポートには件数と上位を書きます。
3. **入力の種類ごとにレシピを流します。**

   | 入力 | レシピ |
   |---|---|
   | 関数・メソッド | I3（直接の呼び出し元）、I4（3 段まで）、I5（候補）、I6（ほかのリポジトリ）、I7（下位クラスの同名メソッド）、I8（上書きしている祖先のメソッド） |
   | クラス | I10（下位クラス）、I11（メソッド）、I12（メソッドごとの呼び出し元の数）、I13（コンストラクタ）、I14（ほかのリポジトリ）。メソッドごとの呼び出し元は I3〜I6 |
   | ファイル | I15（import）、I16（依存、3 段まで）、I17（定義）、I18（トピック）、I19 と I20（ほかのリポジトリ） |
   | Python モジュール、パッケージ | I21（ファイル）、I22（外からの import）、I23（外からの呼び出し）。そのあとファイルごとに I15〜I20 |
   | 配布物 | I24（ほかの配布物からの呼び出し）、I25（import）、I26（継承）、I27 と I28（ほかのリポジトリ） |

4. **4 つの状態を分けます。** レポートの各節は、どの状態を書いたかを名乗ります。
   - **確定**: `MethodCalls`、`ClassInherits`、`FileImports`、`FileDependsOn`（リポジトリの中で相手が確定した辺）と、`crossref` が書く `CrossRepoCalls`、`CrossRepoRef` の行です。根拠の `path:line` を添え、`MethodCalls` には `resolution` と `site_kind`、`ClassInherits` と `FileImports` には `resolution`、`CrossRepoRef` には `kind` を添えます。
   - **候補**: `PossiblyCalls` の行です。`reason` と `candidate_count` を添えます。`reason` が `name-heuristic` の行は、名前が同じだけの候補です。
   - **解析の範囲外**: グラフが辺にしないと決めているものです。
     - v1 で扱わないもの（[LSP_RESOLUTION.md の 14 節](../../../docs/LSP_RESOLUTION.md#14-制限)）: ディスクリプタ（`__get__` / `__set__`）、`__getattr__` による転送、`super()` 経由でホストを呼ぶミックスイン、`singledispatch`、モジュールの `__getattr__`、単項演算子、`del`。呼び出しの解決は規約を解釈しない。LangGraph、FastAPI、Cloud Tasks、外部リソースはフレームワーク層の表にある。
     - `external`（標準ライブラリ、サードパーティ）、`builtin`、`dynamic` の呼び出し。数えるだけで辺になりません。ピアのリポジトリへの呼び出しと参照は、`crossref` のあとで `CrossRepoCalls` と `CrossRepoRef` になります。
     - リポジトリの中の `__init__` が確かに走ると言えない `C(...)`（`@dataclass`、`Enum`、外部の基底クラス、`__init__` の無いクラスなど）。
     - 基底クラスの型で受けた呼び出しが、下位クラスの上書きに届くこと（I8）。辺は基底のメソッドにだけあります。抽象メソッドだけは、実装への `iface-impl` の辺か `override` の候補になることがあります。
     - `if TYPE_CHECKING:` の中の import と、候補が `POSSIBLY_CALLS_MAX_CANDIDATES` を超えた呼び出し。
     - 走査しないファイル（`.pyi`、`SKIP_DIRS` のディレクトリなど）。ノードがありません。tree-sitter が抽出できなかったファイルは、`Files` の行（`module` が空）だけがあり、クラス、関数、呼び出し、継承、import の辺がありません。
     - ピアのリポジトリの相手には、Python の実行時規則を当てません。ピアのクラスの生成は、`__init__` ではなくクラスへの `CrossRepoRef`（kind `new`）になります。
     - 投入していないリポジトリ、ピアを渡さずに投入したリポジトリ、`crossref` を実行していないグラフには、リポジトリをまたぐ辺がありません（[CROSS_PROJECT.md の 8 節](../../../docs/CROSS_PROJECT.md#8-制限)）。
     - 前の投入の行。投入は上書きだけで行を消さないので、消えたり改名したりしたシンボルの行や、消えた呼び出しの辺が残ることがあります（[GRAPH_SCHEMA.md の 8 節](../../../docs/GRAPH_SCHEMA.md#8-このグラフが表していないもの)）。`--revision` で投入したスナップショットの中では起きません。スナップショットは一度だけ書き、作り直すときは `forget` で消してから投入します。ノードも辺と一緒に残るので、`validate` はこれらの行を見つけられません。孤立した辺の検査が見つけるのは、端のノードが無くなった辺だけです。コードを変えたあとに投入し直したグラフなら、そのことを「次に確かめること」にも書きます。
   - **記録なし**: 0 行です。「影響なし」とは書きません。辺が無いことは、呼んでいないことを意味しません。どの投入、ピア、`crossref` があれば埋まるかを書きます。0 行の見分け方は [../gql/SKILL.md](../gql/SKILL.md) に従います。
5. **レポートを書きます。** [resources/report-template.md](resources/report-template.md) の節の順に、事実と根拠を書きます。根拠の形は辺の種類で決まり、ひな形の「書き方の約束」にあります。

## 守ること

- `*_id` の値をレポートに書きません。キーで書きます。
- 候補を数えて確定に格上げしません。同じ候補が何件あっても候補のままで、確定と候補の件数は別々に書きます。
- グラフに書き込みません。パイプラインを走らせません。候補を確定させる作業はこのスキルの範囲外で、何があれば決まるかを書くところまでにします。
- ソースを開くのは、グラフが記録なしを返し、人が求めたときだけです。開いたら、そのことをレポートに書きます。
