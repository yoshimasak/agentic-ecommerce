# 配布物とリポジトリをまたぐ扱い

1 つのリポジトリに複数の配布物（Python のプロジェクト）があるとき、複数のリポジトリを 1 つの Spanner グラフに置くときに、同じ名前のシンボルを取り違えない仕組みと、リポジトリ間の依存をどう導出するかを説明します。
コマンドとピアの渡し方は [../README.md](../README.md#ピアリポジトリ)、表とカラムは [GRAPH_SCHEMA.md](GRAPH_SCHEMA.md)、1 つのリポジトリの中の解決は [LSP_RESOLUTION.md](LSP_RESOLUTION.md) に譲ります。

## 1. 問題: 同じ名前、同じコードでも相手が違う

- 1 つのリポジトリに配布物がいくつもあると、`Logger.log` や `Validator.validate` のような同じ名前のメンバーが別々の配布物にある。名前で繋ぐと別の配布物の定義に結び付く。
- import 文だけが違い、手続き部分がバイト単位で同じファイルがある。同じ行でも、どの配布物の関数を呼ぶかはそのファイルの import と、属するユニットの依存で決まる。
- 別のリポジトリでも、`src/iryo_shared/money.py` の `Price.add` のように、相対パスと qualname が完全に一致することがある。ノード ID にリポジトリが入っていなければ 1 ノードに混ざる。
- 別のリポジトリのパッケージは、pyright から見えなければ未解決になり、見えれば今度はそのリポジトリのどのノードかを決める必要がある。

## 2. 1 つのリポジトリの中の配布物

- 配布物はそれぞれユニットになり、自分の実行環境を持つ（[LSP_RESOLUTION.md](LSP_RESOLUTION.md#33-セッションと生成する設定)）。ある配布物から別の配布物への呼び出しは、相手の配布物のソースファイルに解決される。
- そうして確定した呼び出しは通常の `MethodCalls` で、両端の `distribution` カラムが境界を示す。配布物をまたぐかどうかは、この 2 つを比べれば分かる。
- 環境の site-packages に入った自分のリポジトリのユニットのコピーは、`direct_url.json` がこのリポジトリの下を指すときだけソースに戻す（分類の 4 行目）。名前が同じだけの PyPI のパッケージは外部のまま。
- 1 つのユニットから見える 2 つの提供元が同じモジュールパスを持つと、どちらにも確定しない（ゲート G5、理由 `duplicate-package`）。uv ワークスペースの共有 `.venv` に、同じパッケージを持つ 2 つのユニットが入っている場合も同じである。`.pth` の行で入ったメンバーはユニットそのものなので、2 つ目の提供元にはならない。

## 3. 同一性

ノード ID は（種別、リポジトリ、リポジトリからの相対パス、qualname）のハッシュです（[GRAPH_SCHEMA.md](GRAPH_SCHEMA.md#5-id-規則)）。

- 配布物名は ID の材料ではなく列である。`pyproject.toml` で名前を変えても ID は変わらない。
- リポジトリ名が材料に入るので、別のリポジトリの同じ相対パス・同じ qualname は別ノードになる。全ノード表に `repo` カラムがある。
- ID は抽出結果から作るので、pyright が失敗しても変わらない。
- `repo` は 1 つのグラフの中でリポジトリを分ける次元である。`ID_PREFIX` は ID の接頭辞で、グラフを分けない。どのプロパティグラフも同じ表を読むので、別の `ID_PREFIX` で投入した行も同じグラフに見える。グラフを分けるにはデータベースを分ける。

```
        Spanner DB / プロパティグラフ code_graph_a
  ┌────────────────────────────┐    ┌────────────────────────┐
  │ repo = "web"               │    │ repo = "shared"        │
  │ 配布物ごとの distribution   │    │ distribution =         │
  │ 配布物の間も MethodCalls    │    │   iryo-shared          │
  └─────────────┬──────────────┘    └───────────▲────────────┘
                │ Phase 1.6: ピアの相手は external（線なし）│
                └──── crossref: CrossRepoCalls / CrossRepoRef ──┘
```

通常のエッジ表（`MethodCalls`、`ClassInherits`、`FileImports`、`FileDependsOn`、`PossiblyCalls`）がリポジトリの境界を越えることはありません。

## 4. ピア: Phase 1.6 でほかのリポジトリを見る

ピアを渡さなければ、リポジトリは Phase 1.6 で孤立しています。別のリポジトリのパッケージへの import は、環境が無ければ `unresolved`、環境があれば配布物名付きの `external` になります。ピアは `analyze --repos`（マニフェストの全リポジトリが互いにピア）、`--peer [name=]path`、`PEER_REPOS` で渡します（[README](../README.md#ピアリポジトリ)）。

ピアを使う規則は 6 つです。

1. 発見。ピアは自分のリポジトリと同じく、ファイルだけで発見する。
2. 可視性。ピアのユニットが見えるのは、import する側のユニットがそのピアの配布物を依存として宣言しているときだけである。
3. 隠すエントリと重複。ピアのモジュールパスが目標の版の標準ライブラリにあれば、CPython が先に標準ライブラリを見つけるので隠す。import する側のユニット自身のルート、リポジトリ内の依存、ほかのピア、環境の site-packages、pyright 同梱のサードパーティのスタブのどれかにも同じパスがあれば重複で、隠したうえで、import されても相手になっても曖昧にする（G5）。重複は `units.json` の `duplicate_packages` に載る。「自分のリポジトリのコピーが勝つ」規則は無い。実行時はインストール順で決まるからである。
4. ビュー。隠すエントリは、生成するフィルタ済みのビューで取り除く。重複はトップレベルの名前ではなくモジュールパスごとに判定するので、`iryo.*` のような PEP 420 の名前空間は使える。
5. 順番と環境。ピアのルート（またはビュー）は、ユニット自身とリポジトリ内の依存のルートの後ろに並ぶ。ピアのユニットにも実行環境を作るので、ピアの中の import も解決できる。
6. ピアのファイル。相手や G3 の別名の連鎖がピアのファイルに届いたときに、同じ抽出器で読む。ただしモジュール直下の束縛とエクスポートは、G3 の選択肢の索引に要るので、全ファイルについて最初に読む。

ピアに着いた相手は分類の 7 行目で `external` になり、`{repo, relpath, qualname}` を持ちます。v1 では規則 R1〜R11 と U1 をピアの相手に当てません。ピアのクラスのコンストラクタ呼び出しは、`__init__` ではなくクラスを記録します。

## 5. `crossref`: 投入後にリポジトリ間のエッジを引く

`python -m graph_generator crossref` は、投入済みの全リポジトリの `resolutions.json` と `entities.json`（`OUTPUT_DIR/repos/*`）を読みます。導出は純関数でローカルに完結し、Spanner に触るのは書き込みだけです。投入済みのリポジトリが 1 つ以上あれば、`crossref_report.json` を毎回書きます（1 つだけのときは、ほかのリポジトリの相手がすべて `repo not ingested` で落ちます）。Spanner には書くエッジがあるときだけ書き、`--dry-run` のときは書きません。

| 記録 | 出力 |
|---|---|
| 呼び出し系のサイト（`call`、`decorator`、演算子など）で、相手がピアのメソッド | `CrossRepoCalls`（`site_kind` 付き） |
| 呼び出しの相手がピアのクラス（コンストラクタ） | `CrossRepoRef`（kind `new`） |
| `import` サイト | `CrossRepoRef`（kind `import`）。参照元は `<module>` 擬似クラス |
| `base` サイト | `CrossRepoRef`（kind `extends`） |

- 相手の `{repo, relpath, qualname}` から、Phase 8 と同じ `_make_id` でノード ID を計算する。名前で探すことはしない。
- 環境モードで、相手が（配布物、モジュール、qualname）として記録されている場合は、`direct_url.json` がその配布物を投入済みのちょうど 1 つのリポジトリのパスの中に置くときだけ対応付ける。
- 単純名で推測することは決してしない。

エッジにしなかったものは黙って捨てず、コンソールと `OUTPUT_DIR/crossref_report.json` に理由付きで出します。

```json
{"stats": {"repos": ["shared", "web"], "external_records": 4, "call_edges": 2, "ref_edges": 1,
           "not_edge_kind": 0, "not_cross_repo": 0,
           "drops_by_reason": {"no owner": 0, "two owners": 0, "node missing": 0,
                               "repo not ingested": 1}},
 "drops": [{"reason": "repo not ingested", "repo": "web", "source": "<relpath>:<line>:<col>",
            "target": "<repo>:<relpath>:<qualname>"}]}
```

| `stats` のキー | 意味 |
|---|---|
| `repos` | 読んだリポジトリの名前 |
| `external_records` | 調べた `external` の記録の数。同じエッジになる記録は 1 本に数えるので、エッジ、`not_*`、落とした件数の合計以上になる |
| `call_edges` / `ref_edges` | 導出した CrossRepoCalls / CrossRepoRef の本数 |
| `not_edge_kind` | 相手はほかのリポジトリにあるが、エッジにならない組み合わせ（クラスに着いた `with` や演算子、モジュールに着いた呼び出しなど）。落とさずに数える |
| `not_cross_repo` | リポジトリをまたがない外部の記録（標準ライブラリ、サードパーティなど） |
| `drops_by_reason` | 理由ごとの落とした件数 |

`drops` はサイトごとに 1 件です。`repo` は参照元のリポジトリ、`source` は参照元の位置、`target` はピアの相手なら `<repo>:<relpath>:<qualname>`、環境モードの相手なら `<配布物>:<module.qualname>` です。

| 理由 | 意味 | 対処 |
|---|---|---|
| `no owner` | どの投入済みリポジトリもその相手を持っていない | 持ち主のリポジトリを投入し、ピアとして渡して再投入する |
| `two owners` | 2 つ以上のリポジトリが持ち主になりうる | 同じ配布物を 2 つのリポジトリに置かない |
| `node missing` | 持ち主のリポジトリはあるが、そのノードが無い | 持ち主のリポジトリを最新のコードで再投入する |
| `repo not ingested` | ピアとして名前を付けたリポジトリがまだ投入されていない | そのリポジトリを同じ名前で投入する |

どれかのリポジトリを再投入したら `crossref` を再実行します。ID が決定的なので再実行は冪等です。

## 6. グラフでの見え方

配布物をまたぐ呼び出し（同じリポジトリ）:

```sql
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods)
WHERE caller.repo = 'iryo-kanri-system' AND caller.distribution <> callee.distribution
RETURN caller.distribution AS caller_distribution, callee.distribution AS callee_distribution,
       COUNT(*) AS calls
GROUP BY caller_distribution, callee_distribution
ORDER BY calls DESC;
```

ある配布物の関数を、ほかのどの配布物が呼んでいるか:

```sql
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods {distribution: 'iryo-billing'})
WHERE caller.distribution <> 'iryo-billing'
RETURN DISTINCT caller.distribution, caller.fqmn AS caller, callee.fqmn AS callee;
```

リポジトリをまたぐ呼び出しと参照:

```sql
GRAPH code_graph_a
MATCH (caller:Methods)-[x:CrossRepoCalls]->(callee:Methods)
WHERE callee.repo = 'shared'
RETURN caller.repo, caller.fqmn AS caller, callee.fqmn AS callee, x.site_kind;

GRAPH code_graph_a
MATCH (src:Classes)-[r:CrossRepoRef]->(tgt:Classes)
RETURN r.source_repo, r.target_repo, r.kind, COUNT(*) AS refs
GROUP BY r.source_repo, r.target_repo, r.kind
ORDER BY refs DESC;
```

`validate` はリポジトリ別のノード数と、リポジトリの組ごとの結合度を表示します。リポジトリ別のノード数で、投入漏れやリポジトリ名の衝突に気付けます。

## 7. 検証ランブック

フィクスチャ `test_codes/multi_repo/`（F3）は、相互に依存する 3 つのリポジトリ `shared`（配布物 `iryo-shared`）、`web`、`api` です。正解のリポジトリ間エッジの集合を `ground_truth/cases.py` の `CROSS_REPO_EDGES` に持ちます。わざと間違えやすくした対照も入っています。2 つのリポジトリにある同じモジュールパス、2 つのリポジトリで分岐した同じ配布物名、標準ライブラリと同名のピアのパッケージ、インストール済みのサードパーティでもあるピアのパッケージ、依存として宣言していないピア、持ち主の無いサードパーティのパッケージです。

上から順に実行します。件数の期待値と実測日は [LSP_RESOLUTION.md](LSP_RESOLUTION.md#13-正しさの検証) の検証表が持ちます。

| # | 検証 | コマンド（`codedoc_python/` で実行） | 合格条件 |
|---|---|---|---|
| 1 | 正解データの整合性 | `uv run --python 3.12 python test_codes/_gt/check_ground_truth.py test_codes/multi_repo` | 終了コード 0 |
| 2 | 実行時の確認 | `uv run --python 3.12 python test_codes/_gt/trace_oracle.py test_codes/multi_repo` | 終了コード 0。実行された全ケースが正解に着く |
| 3 | 解決と導出（環境なし） | `python -m graph_generator evaluate --fixture multi_repo` | 誤り 0、リポジトリ間エッジが正解の集合と完全一致 |
| 4 | 解決と導出（環境あり） | `python -m graph_generator evaluate --fixture multi_repo --env` | 同上 |
| 5 | 導出したエッジを見る | `python -m graph_generator evaluate --fixture multi_repo --dump-edges` | 書き出された `CrossRepoCalls` / `CrossRepoRef` と `drops` を目で確かめられる |
| 6 | 自動テスト | `.venv/bin/python -m pytest -q --no-cov -k crossref` | 全件成功 |

自分のリポジトリで確かめるときは、依存される側から順に `analyze --repo-name <name> --peer ...` で投入し、`crossref --dry-run` で導出結果と `crossref_report.json` の落とした理由を見てから `crossref` を実行します。

## 8. 制限

- ピアを渡さずに投入したリポジトリからは、リポジトリ間のエッジが引けない。名前による推測はしない。
- ピアの相手には規則 R1〜R11 と U1 を当てない。ピアのクラスのコンストラクタは `__init__` ではなくクラスへの `CrossRepoRef`（kind `new`）になる。
- リポジトリ間のエッジは `crossref` を実行するまでグラフに現れない。通常のエッジ表にはリポジトリをまたぐ行が無いという前提でクエリを書ける。
- 再投入も `crossref` も upsert だけで、行を消さない。消えたり改名したりしたシンボルの行と、ノード ID が変わる前の古い `CrossRepoCalls` / `CrossRepoRef` の行は残る。ほかのグラフの行と同じ制限で、`validate` が孤立エッジとして報告する。
- webapp のドキュメントビューアは 1 つの `OUTPUT_DIR` を配信する作りで、リポジトリを切り替える UI は無い。
