# 影響調査レポートのひな形

impact スキルが書くレポートの節と順序です。各節は、書いた内容が **確定**、**候補**、**解析の範囲外**、**記録なし** のどれかを見出しで名乗ります。状態の混ざる節（要約、根拠、次に確かめること）は、行ごとに状態を書きます。レシピの番号は [impact-recipes.md](impact-recipes.md) のものです。

```markdown
# 影響調査: <対象のキー>

調べた日: YYYY-MM-DD
データベース: `<instance>/<database>`、グラフ: `<graph>`

## 1. 対象とキー（確定: ノードの事実）
- 種類: <関数・メソッド / クラス / ファイル / Python モジュール / 配布物>
- キー: repo `<repo>`、path `<path>`、fqmn `<fqmn>`（クラスは fqcn、モジュールは module、配布物は distribution）
- 所在: `<path>:<start_line>`〜`<end_line>`、配布物 `<distribution>`、クラス `<class_fqcn>`（I2 / I9）
- キーの決め方: <I2 / I9 で 1 行だった / 同じ fqmn が <n> 件あり、人が path を選んだ>

## 2. 要約（行ごとに状態を書く）
- 確定 <n> 件、候補 <m> 件、解析の範囲外 <k> 項目、記録なし <j> 項目
- 確定の影響が及ぶ配布物: <一覧>。候補だけの配布物: <一覧>
- 確定の影響が及ぶほかのリポジトリ: <一覧>
- 一番大きな影響（確定）: <一文。根拠の path:line 付き>

## 3. 確定した影響（確定）

### 3.1 呼び出し元
- 直接（I3）: <caller_fqmn>、`<caller_path>:<call_line>`、resolution `<resolution>`、site_kind `<site_kind>`
- 3 段まで（I4）: <件数>（配布物ごと: <配布物> <件数>）
- コンストラクタ（I13）: <called_name>、`<caller_path>:<call_line>`、resolution `<resolution>`
- クラスのメソッドごと（I12）: <method_fqmn> <callers> 件

### 3.2 継承とオーバーライド
- 下位クラス（I10）: <subclass_fqcn>（親 <parent_fqcn>、resolution `<resolution>`）、`<subclass_path>:<subclass_line>`
- 下位クラスの同名メソッド（I7）: <override_fqmn>、`<override_path>:<override_line>`
- 対象が上書きしている祖先のメソッド（I8）: <base_method_fqmn>、`<base_path>:<base_line>`

### 3.3 import と依存
- import するファイル（I15、I22）: `<importer_path>`、imported_module `<imported_module>`、resolution `<resolution>`
- 依存するファイル（I16）: <件数>（配布物ごと: <配布物> <件数>）

### 3.4 配布物をまたぐ利用
- 呼び出し（I3 の caller_distribution、I24）: <呼ぶ側の配布物> から <callee_fqmn> へ <件数>
- import と継承（I25、I26）: <importer_distribution> から `<imported_path>`、<child_fqcn> が <base_fqcn> を継承（resolution `<resolution>`）

### 3.5 リポジトリをまたぐ利用
- 呼び出し（I6、I20、I27）: <caller_repo>、<caller_fqmn>、`<caller_path>:<caller_line>`（定義の行）、site_kind `<site_kind>`
- 参照（I14、I19、I28）: <ref_repo>、kind `<import / extends / new>`、`<source_path>`

## 4. 候補（候補）
| 呼び出し元 | 呼ばれる名前 | reason | candidate_count | 根拠（定義の行） |
|---|---|---|---|---|
| <caller_fqmn> | <called_name> | <reason> | <n> | `<caller_path>:<caller_line>` |

## 5. 解析の範囲外（解析の範囲外）
- <項目>: <理由>（例: `singledispatch` で振り分ける呼び出し、`external` の呼び出し、`__init__` が確かでない `C(...)`、ピアを渡さずに投入したリポジトリ）
- 祖先のメソッドの呼び出し元（I8 の祖先で I3）: <件数>。受け手が下位クラスのときに対象へ届くことがありますが、辺ではありません
- 前の投入の行: コードを変えたあとに投入し直したグラフでは、消えたシンボルや呼び出しの行が残っていることがあります

## 6. 記録なし（記録なし）
- <項目>（<レシピ>、0 行）: 埋めるのに要るもの <どの投入、どのピア、crossref の実行など>

## 7. 根拠（行ごとに状態を書く）
- `<path>:<line>`（<確定 / 候補>）: <何の根拠か>
- ソースを開いたとき: <開いたファイルと理由（グラフが記録なしを返し、人が求めた）>

| レシピ | パラメータ | 行数 |
|---|---|---|
| I3 | repo = <repo>、path = <path>、fqmn = <fqmn> | <n> |

## 8. 次に確かめること（候補、解析の範囲外、記録なしを埋める作業）
- <確かめること>（例: 理由が decorated の候補のデコレータを読む、呼ぶ側のリポジトリをピアとして投入して crossref を実行する、作り直したグラフで古い行が残っていないか確かめる）
```

## 書き方の約束

- 節に書くことがなければ「記録なし（<レシピ>、0 行）」と書き、節は消しません。
- 確定と候補を同じ文や同じ表の行に混ぜません。件数も別々に書きます。
- 「影響なし」とは書きません。0 行は 6 節に、何があれば埋まるかと一緒に書きます。
- `*_id` の値は書きません。キー（`repo`、`path`、`fqmn`、`fqcn`、`module`、`distribution`）で書きます。
- 長い一覧は件数と上位だけを書き、全件は 7 節のレシピとパラメータから再現できるようにします。
- ソースを開いたときは、開いたファイルとその理由を 7 節に書きます。
- 根拠の形は辺の種類で決まります。

| 辺 | 根拠 |
|---|---|
| `MethodCalls`（I3、I13） | `caller_path:call_line`。呼び出し元と呼び出し先の組ごとに 1 本なので、最初の呼び出しの行です。同じ組の 2 か所目からは行がありません |
| `PossiblyCalls`（I5） | `caller_path:caller_line`。呼び出し元の定義の行で、呼び出しの行は記録されていないと書きます |
| `CrossRepoCalls`（I6、I20） | `caller_path:caller_line`。呼び出し元の定義の行で、呼び出しの行は記録されていないと書きます |
| `ClassInherits`（I10、I26） | 下位クラスの `path:start_line`。クラスの定義の始まりの行で、デコレータがあれば最初のデコレータの行です |
| `CrossRepoRef`（I14、I19） | `source_path`。`extends` は下位クラスの定義の始まりの行を添え、`import` と `new` は行がありません |
| `FileImports`、`FileDependsOn`（I15、I16、I22） | ファイルの `path` だけで、行はありません |
