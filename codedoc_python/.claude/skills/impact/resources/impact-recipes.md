# 影響調査レシピ I1〜I28

impact スキルが使う GQL です。各レシピは `### I<番号>. <題名>` の見出し、そのすぐ下の `gql` のブロック 1 つ、短い説明でできています。`scripts/cookbook_live.py` はこの形を読み、全レシピを Spanner のリモート MCP サーバーで流します。2026-10-30 に、スキーマだけのテスト用データベースで全レシピを流し、エラーが無いことを確かめました（`--placeholders`）。行のあるグラフでの答えは、まだ確かめていません。

## 使い方

値はすべて STRING のパラメータで渡し、クエリの文字列に埋め込みません。渡し方は [../../gql/SKILL.md](../../gql/SKILL.md) に従います。

| パラメータ | 渡す値 | 値を確かめるレシピ |
|---|---|---|
| `@repo` | ノードの `repo`。投入したときのリポジトリ名です | I1 |
| `@path` | `Files.path`。リポジトリからの相対パスです | I2、I9、I21 |
| `@fqmn` | `Methods.fqmn`。`<module>.<qualname>` の形です | I2 |
| `@fqcn` | `Classes.fqcn`。`<module>.<qualname>` の形です | I9 |
| `@module` | `Files.module`。Python のモジュール名で、トピックの `Modules` ではありません | I21 |
| `@distribution` | `distribution`。PEP 503 で正規化した配布物名です | I1 |

- メソッドとクラスのレシピは、`@repo`、`@path`、`@fqmn`（クラスは `@fqcn`）の 3 つで 1 つのノードを指します。`fqmn` と `fqcn` は、同じリポジトリの中でも別のファイルと重なることがあるからです。
- グラフ名は既定の `code_graph_a` で書いてあります。`GRAPH_NAME` が違うデータベースでは 1 行目を置き換えます。
- 多くなりうる一覧は、先に件数を数えてから `LIMIT` 付きで流します。ふつうのレシピは、最後の `RETURN` から後ろを `RETURN COUNT(*) AS n` に替えて数えます。`RETURN DISTINCT` と `GROUP BY` のレシピは、説明にある式で数えます。数える式には `*_id` を使ってかまいませんが、レポートには書きません。
- 1 行は確定か候補のどちらか一方です。候補を返すのは `PossiblyCalls` を読む I5 だけです。I18 のトピックは Gemini がまとめたもので、確定の事実ではありません。ほかは確定の辺とノードの事実です。
- 名前から探すときや、ここに無い問いには、gql スキルのクックブック（[../../gql/references/cookbook.md](../../gql/references/cookbook.md)）を ID で引きます。名前から探すレシピは ID が `F` で始まります。

## 共通

### I1. グラフにあるリポジトリと配布物

```gql
GRAPH code_graph_a
MATCH (f:Files)
RETURN f.repo AS repo, f.distribution AS distribution, COUNT(*) AS files
GROUP BY repo, distribution
ORDER BY repo, distribution
LIMIT 200
```

`@repo` と `@distribution` に渡す値をここで確かめます。`repo` は `--repo-name` で付けた名前で、省略したときは解析したディレクトリの名前です。

## メソッドと関数

### I2. メソッドの所在（キーを決める）

```gql
GRAPH code_graph_a
MATCH (f:Files)-[:FileDefinesClass]->(c:Classes)-[:ClassDefinesMethod]->(m:Methods {repo: @repo, fqmn: @fqmn})
RETURN f.path AS path, m.start_line AS start_line, m.end_line AS end_line, c.fqcn AS class_fqcn,
       m.member_kind AS member_kind, m.signature AS signature, m.decorators AS decorators,
       m.distribution AS distribution
ORDER BY path, start_line
LIMIT 20
```

1 行ならキーが決まります。以降のメソッドのレシピには、その行の `path` を `@path` に渡します。2 行以上なら、同じ `fqmn` が別のファイルにあります（同じファイル名の緩いスクリプト、いくつもの `conftest.py`、同じパッケージを持つ 2 つの配布物など）。行を並べて人に選んでもらいます。同じ `path` の行が 2 つあるなら、別の `ID_PREFIX` で投入した行が同じ表にあり、以降のレシピの結果も混ざるので、人に確かめます。0 行なら名前が違うので、クックブックの `F` のレシピで探し直します。モジュール直下の関数は `class_fqcn` が `.<module>` で終わります。トップレベルのコードは、`member_kind` が `module_body` の擬似メンバー `<module>` です。

### I3. 直接の呼び出し元（確定）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (caller:Methods)-[e:MethodCalls]->(target:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN cf.path AS caller_path, e.call_line AS call_line, caller.fqmn AS caller_fqmn,
       caller.distribution AS caller_distribution, e.site_kind AS site_kind, e.resolution AS resolution,
       e.callee_name AS called_name
ORDER BY caller_path, call_line
LIMIT 200
```

根拠は `caller_path:call_line` です。`MethodCalls` は呼び出し元と呼び出し先の組ごとに 1 本で、`call_line` はその組の最初の呼び出しの行です。同じ組の 2 か所目からの呼び出しは行になりません。数えるときは `RETURN COUNT(*) AS n` にします。組ごとに 1 本なので、呼び出し元のメソッドの数になります。`resolution` が `iface-impl` の行は、抽象メソッドの実装が 1 つに決まった呼び出しです。`site_kind` が `call` 以外の行は、演算子、添字、`with`、プロパティ、デコレータで走るものです。呼び出し元が `<module>` なら、import や実行のときに走るトップレベルのコードです。`caller_distribution` が対象と違う行は、配布物をまたぐ利用です。再帰する関数では、対象自身も呼び出し元に並びます。

### I4. 3 段までの呼び出し元（確定）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (caller:Methods)-[:MethodCalls]->{1,3}(target:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN DISTINCT caller.distribution AS caller_distribution, cf.path AS caller_path, caller.start_line AS caller_line,
       caller.fqmn AS caller_fqmn
ORDER BY caller_distribution, caller_path, caller_line
LIMIT 200
```

1〜3 段の呼び出し元をまとめて並べます。段の数と途中の呼び出し元は返さないので、道筋は I3 を呼び出し元ごとにたどります。`MethodCalls` はリポジトリをまたがないので、ここに出るのは同じリポジトリの呼び出し元だけです。再帰や呼び出しの循環があると、対象自身も並びます。数えるときは `RETURN COUNT(DISTINCT caller.method_id) AS n` にします。

### I5. 呼び出し元の候補（PossiblyCalls）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (caller:Methods)-[p:PossiblyCalls]->(target:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN p.reason AS reason, p.candidate_count AS candidate_count, cf.path AS caller_path,
       caller.start_line AS caller_line, caller.fqmn AS caller_fqmn, p.callee_name AS called_name
ORDER BY reason, caller_path
LIMIT 200
```

候補です。確定には数えません。`PossiblyCalls` には呼び出しの行が無いので、根拠は呼び出し元のファイルと定義の行（`caller_path:caller_line`）にし、呼び出しの行は記録されていないと書き添えます。`candidate_count` は、その呼び出し元と候補の組を最初に書いたサイトの候補の数で、大きいほど当てになりません。行は呼び出し元と候補の組ごとに 1 つなので、同じ呼び出し元のいくつかのサイトの候補がまとまることがあります。候補が `POSSIBLY_CALLS_MAX_CANDIDATES`（既定 5）を超えたサイトは行を書かないので、ここに出ない呼び出しもあります。`reason` の値と、それを出す規則とゲートは [LSP_RESOLUTION.md の 10 節](../../../../docs/LSP_RESOLUTION.md#10-status-と理由) にあります。

### I6. ほかのリポジトリからの呼び出し（CrossRepoCalls）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (caller:Methods)-[x:CrossRepoCalls]->(target:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN x.source_repo AS caller_repo, cf.path AS caller_path, caller.start_line AS caller_line,
       caller.fqmn AS caller_fqmn, x.site_kind AS site_kind, x.symbol AS symbol
ORDER BY caller_repo, caller_path
LIMIT 200
```

`crossref` が書く確定の辺です。呼び出しの行は記録されないので、根拠は呼び出し元のファイルと定義の行（`caller_path:caller_line`）にし、そのことを書き添えます。0 行は、呼ぶ側のリポジトリを投入していない、ピアとして渡していない、`crossref` を実行していない、のどれでも起きます。

### I7. 下位クラスの同名メソッド（オーバーライドと実装）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (child:Classes)-[:ClassInherits]->{1,5}(c:Classes)
MATCH (child:Classes)-[:ClassDefinesMethod]->(o:Methods)
WHERE o.qualname = CONCAT(child.qualname, SUBSTR(target.qualname, LENGTH(c.qualname) + 1))
MATCH (sf:Files)-[:FileDefinesClass]->(child:Classes)
RETURN DISTINCT child.fqcn AS subclass_fqcn, o.fqmn AS override_fqmn, sf.path AS override_path,
       o.start_line AS override_line, o.member_kind AS member_kind
ORDER BY subclass_fqcn
LIMIT 200
```

対象のクラスの下位クラス（5 段まで）のうち、クラス本体で同じ名前のメンバーを定義しているものです。qualname のクラス名の後ろが同じものだけを選ぶので、メソッドの中の入れ子の関数は入らず、プロパティのアクセサは同じ種類（`{get}` なら `{get}`）だけが並びます。継承（`ClassInherits`）は確定の辺で、名前が同じことはノードの事実です。対象はクラス本体のメソッドに限ります。モジュール直下の関数（クラスが `<module>`）では 0 行です。数えるときは `RETURN COUNT(DISTINCT o.method_id) AS n` にします。

### I8. 対象が上書きしている祖先のメソッド

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes)-[:ClassDefinesMethod]->(target:Methods {fqmn: @fqmn})
MATCH (c:Classes)-[:ClassInherits]->{1,5}(base:Classes)
MATCH (base:Classes)-[:ClassDefinesMethod]->(b:Methods)
WHERE b.qualname = CONCAT(base.qualname, SUBSTR(target.qualname, LENGTH(c.qualname) + 1))
MATCH (bf:Files)-[:FileDefinesClass]->(base:Classes)
RETURN DISTINCT base.fqcn AS base_fqcn, b.fqmn AS base_method_fqmn, bf.path AS base_path, b.start_line AS base_line
ORDER BY base_fqcn
LIMIT 50
```

対象のクラスの祖先（リポジトリの中のもの、5 段まで）のうち、クラス本体で同じ名前のメンバーを定義しているものです。外部のクラスはノードが無いので出ません。上書きしていることは「継承とオーバーライド」に確定として書けます。祖先のメソッドを I3 で引くと、基底クラスの型で受けた呼び出しが見えます。グラフはそうした呼び出しを祖先のメソッドへの辺にし、受け手が下位クラスのときに対象のメソッドが走ることは辺にしません。抽象メソッドだけは、実装への `iface-impl` の辺か理由 `override` の候補になることがあります。祖先の呼び出し元は、件数と一緒にレポートの「解析の範囲外」に書き、確定にも候補にも数えません。数えるときは `RETURN COUNT(DISTINCT b.method_id) AS n` にします。

## クラス

### I9. クラスの所在（キーを決める）

```gql
GRAPH code_graph_a
MATCH (f:Files)-[:FileDefinesClass]->(c:Classes {repo: @repo, fqcn: @fqcn})
RETURN f.path AS path, c.start_line AS start_line, c.end_line AS end_line, c.kind AS class_kind,
       c.decorators AS decorators, c.metaclass AS metaclass, c.distribution AS distribution
ORDER BY path, start_line
LIMIT 20
```

1 行ならキーが決まります。以降のクラスのレシピには、その行の `path` を `@path` に渡します。2 行以上なら同じ `fqcn` が別のファイルにあるので、行を並べて人に選んでもらいます。クラスの `start_line` は定義の始まりの行で、デコレータがあれば最初のデコレータの行です。`class_kind` の値は [../../gql/references/schema.md](../../gql/references/schema.md) にあります。

### I10. 下位クラス（5 段まで）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes {fqcn: @fqcn})
MATCH (child:Classes)-[:ClassInherits]->{1,5}(c:Classes)
MATCH (child:Classes)-[i:ClassInherits]->(parent:Classes)
MATCH (sf:Files)-[:FileDefinesClass]->(child:Classes)
RETURN DISTINCT child.distribution AS subclass_distribution, sf.path AS subclass_path,
       child.start_line AS subclass_line, child.fqcn AS subclass_fqcn, parent.fqcn AS parent_fqcn,
       i.resolution AS resolution
ORDER BY subclass_distribution, subclass_path, subclass_line
LIMIT 200
```

リポジトリの中の確定した継承だけをたどります。1 行は、下位クラスとその直接の親の組です。親には、対象の階層の外のクラス（ミックスインなど）も並びます。根拠は `subclass_path:subclass_line`（下位クラスの定義の始まりの行）です。ほかのリポジトリの下位クラスは I14 の `extends` です。数えるときは `RETURN COUNT(DISTINCT child.class_id) AS n` にします。

### I11. クラスのメソッド

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes {fqcn: @fqcn})-[:ClassDefinesMethod]->(m:Methods)
RETURN m.start_line AS start_line, m.end_line AS end_line, m.fqmn AS method_fqmn, m.member_kind AS member_kind,
       m.decorators AS decorators
ORDER BY start_line
LIMIT 200
```

入れ子の関数とラムダも、一番外側の定義が属するクラスのメソッドとして並びます（`method_fqmn` に `<locals>` を含みます）。各メソッドの呼び出し元は I12 で数え、I3 で並べます（`@path` はこのクラスの `path`）。

### I12. メソッドごとの呼び出し元の数（確定、1 段）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes {fqcn: @fqcn})-[:ClassDefinesMethod]->(m:Methods)
MATCH (caller:Methods)-[:MethodCalls]->(m:Methods)
RETURN m.fqmn AS method_fqmn, COUNT(*) AS callers
GROUP BY method_fqmn
ORDER BY callers DESC, method_fqmn
LIMIT 200
```

`MethodCalls` は呼び出し元と呼び出し先の組ごとに 1 本なので、`callers` は呼び出し元の数です。クラスの中からの呼び出し（`self.m()` など）も数えます。呼び出し元の無いメソッドは並びません。呼び出し元のあるメソッドの数は `RETURN COUNT(DISTINCT m.method_id) AS n` で数えます。

### I13. コンストラクタの呼び出し元（`__init__` への MethodCalls）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes {fqcn: @fqcn})-[:ClassDefinesMethod]->(ctor:Methods {name: '__init__', member_kind: 'method'})
MATCH (caller:Methods)-[e:MethodCalls]->(ctor:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN e.resolution AS resolution, e.callee_name AS called_name, cf.path AS caller_path, e.call_line AS call_line,
       caller.fqmn AS caller_fqmn, e.site_kind AS site_kind
ORDER BY resolution, caller_path, call_line
LIMIT 200
```

`resolution` が `convention:init` の行は `C(...)` の形の生成です。`called_name` は書かれた名前で、この `__init__` を継承する下位クラスの生成もここに入ります。`convention:cls` は `cls(...)` や `type(self)(...)`、`lsp` は `super().__init__(...)` のような直接の呼び出しです。`C(...)` が辺になるのは、リポジトリの中の `__init__` が確かに走るときだけです。クラスが自分の `__init__` を持たなければ 0 行で、その生成は `__init__` を定義する祖先の I13 に `called_name` 付きで出るか、辺がありません。

### I14. ほかのリポジトリからの参照（CrossRepoRef）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes {fqcn: @fqcn})
MATCH (src:Classes)-[r:CrossRepoRef]->(c:Classes)
MATCH (sf:Files)-[:FileDefinesClass]->(src:Classes)
RETURN r.kind AS ref_kind, r.source_repo AS ref_repo, sf.path AS source_path, src.start_line AS source_line,
       src.fqcn AS source_fqcn, r.symbol AS symbol
ORDER BY ref_kind, ref_repo, source_path
LIMIT 200
```

`crossref` が書く確定の辺です。`ref_kind` が `import` の参照元は import した側のファイルの `<module>` 擬似クラス、`extends` は下位クラス、`new` は生成した関数が属するクラス（モジュール直下の関数なら `<module>`）です。参照の行は記録されません。`extends` の `source_path:source_line` は下位クラスの定義の始まりの行で、`<module>` の `source_line` はいつも 1 です。ほかのリポジトリからのメソッドの呼び出しは、メソッドごとに I6、ファイルごとに I20 で引きます。

## ファイル

### I15. ファイルを import するファイル（FileImports）

```gql
GRAPH code_graph_a
MATCH (src:Files)-[e:FileImports]->(tf:Files {repo: @repo, path: @path})
RETURN src.distribution AS importer_distribution, src.path AS importer_path, src.module AS importer_module,
       e.import AS imported_module, e.resolution AS resolution
ORDER BY importer_distribution, importer_path
LIMIT 200
```

実行される import で、相手がこのファイルに確定したものだけです（`if TYPE_CHECKING:` の中の import は除きます）。行は記録されないので、根拠は `importer_path` です。`imported_module` は import が指すモジュール名で、どの名前を取り込んだかは記録されません。パッケージの `__init__.py` から再エクスポートした名前を使うとき、import の辺は `__init__.py` に向きます。定義したファイルへのつながりは、確定した呼び出しか継承がそこに届くときだけ、I16 の `FileDependsOn` に出ます。ほかのリポジトリからの import は I19 の `import` です。

### I16. ファイルに依存するファイル（3 段まで、FileDependsOn）

```gql
GRAPH code_graph_a
MATCH (dep:Files)-[:FileDependsOn]->{1,3}(tf:Files {repo: @repo, path: @path})
RETURN DISTINCT dep.distribution AS dependent_distribution, dep.path AS dependent_path, dep.module AS dependent_module
ORDER BY dependent_distribution, dependent_path
LIMIT 200
```

`FileDependsOn` は、確定した import、呼び出し、継承の相手のファイルです（自分自身は除きます）。循環があると対象のファイル自身も並ぶことがあります。数えるときは `RETURN COUNT(DISTINCT dep.path) AS n` にします。

### I17. ファイルが定義するクラスと関数

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes)
OPTIONAL MATCH (c:Classes)-[:ClassDefinesMethod]->(m:Methods)
RETURN c.start_line AS class_line, c.fqcn AS class_fqcn, c.kind AS class_kind, m.start_line AS member_line,
       m.end_line AS member_end_line, m.fqmn AS member_fqmn, m.member_kind AS member_kind
ORDER BY class_line, member_line
LIMIT 300
```

クラスとそのメンバーを行の順に並べます。`<module>` 擬似クラスには、モジュール直下の関数とトップレベルのコード（`member_kind` が `module_body`）が入ります。メンバーの呼び出し元は、`member_fqmn` とこのファイルの `path` で I3 を引きます。

### I18. ファイルの機能トピック（FileBelongsToModule）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileBelongsToModule]->(t:Modules)
RETURN t.name AS topic
ORDER BY topic
LIMIT 20
```

トピック（`Modules`）は Gemini がまとめたもので、Python のモジュールではなく、実行ごとに変わります。影響の根拠には使わず、説明の手がかりにだけ使います。ファイル名（拡張子を除く）が同じファイルが 2 つ以上あると、そのファイルはトピックに結び付きません。

### I19. ほかのリポジトリからの参照（ファイルのクラスと `<module>`）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(c:Classes)
MATCH (src:Classes)-[r:CrossRepoRef]->(c:Classes)
MATCH (sf:Files)-[:FileDefinesClass]->(src:Classes)
RETURN r.kind AS ref_kind, c.qualname AS target_qualname, r.source_repo AS ref_repo, sf.path AS source_path,
       src.start_line AS source_line, src.fqcn AS source_fqcn, r.symbol AS symbol
ORDER BY ref_kind, target_qualname, ref_repo
LIMIT 200
```

I14 をファイルのすべてのクラスに広げたものです。`target_qualname` が `<module>` の `import` の行は、このモジュールそのものの import です。`source_line` の読み方は I14 と同じです。

### I20. ほかのリポジトリからの呼び出し（ファイルの関数とメソッド）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, path: @path})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(m:Methods)
MATCH (caller:Methods)-[x:CrossRepoCalls]->(m:Methods)
MATCH (cf:Files)-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(caller:Methods)
RETURN x.source_repo AS caller_repo, m.qualname AS callee_qualname, cf.path AS caller_path,
       caller.start_line AS caller_line, caller.fqmn AS caller_fqmn, x.site_kind AS site_kind
ORDER BY caller_repo, callee_qualname, caller_path
LIMIT 200
```

`crossref` が書く確定の辺です。呼び出しの行は記録されないので、根拠は呼び出し元のファイルと定義の行（`caller_path:caller_line`）にし、そのことを書き添えます。

## Python モジュール

### I21. モジュールのファイル（パッケージは下位モジュールも）

```gql
GRAPH code_graph_a
MATCH (f:Files {repo: @repo})
WHERE f.module = @module OR STARTS_WITH(f.module, CONCAT(@module, '.'))
RETURN f.module AS module_name, f.path AS path, f.distribution AS distribution, f.origin AS origin
ORDER BY module_name, path
LIMIT 200
```

パッケージ `a.b` は `module` が `a.b` の `__init__.py` と、`a.b.` で始まる下位モジュールのファイルです。PEP 420 の名前空間パッケージには `__init__.py` が無いので、下位モジュールのファイルだけが並び、配布物をまたぐことがあります。1 つのモジュール名に 2 つ以上のファイルが当たることもあります（同じファイル名の緩いスクリプト、いくつもの `conftest.py`、同じパッケージを持つ 2 つの配布物）。対象のファイルを人と決め、`path` ごとにファイルのレシピ（I15〜I20）を流します。

### I22. パッケージの外からの import（FileImports）

```gql
GRAPH code_graph_a
MATCH (src:Files)-[e:FileImports]->(f:Files {repo: @repo})
WHERE (f.module = @module OR STARTS_WITH(f.module, CONCAT(@module, '.')))
  AND NOT (src.module = @module OR STARTS_WITH(src.module, CONCAT(@module, '.')))
RETURN f.module AS imported_module, src.distribution AS importer_distribution, src.path AS importer_path,
       e.resolution AS resolution
ORDER BY imported_module, importer_distribution, importer_path
LIMIT 200
```

`@module`（パッケージなら下位モジュールも）を、その外のファイルが import している辺です。パッケージの中どうしの import は除きます。

### I23. パッケージの外からの呼び出し（確定、呼ばれる関数ごと）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(m:Methods)
WHERE tf.module = @module OR STARTS_WITH(tf.module, CONCAT(@module, '.'))
MATCH (caller:Methods)-[:MethodCalls]->(m:Methods)
MATCH (cc:Classes)-[:ClassDefinesMethod]->(caller:Methods)
WHERE NOT (cc.module = @module OR STARTS_WITH(cc.module, CONCAT(@module, '.')))
RETURN tf.path AS callee_path, m.fqmn AS callee_fqmn, COUNT(*) AS callers
GROUP BY callee_path, callee_fqmn
ORDER BY callers DESC, callee_fqmn
LIMIT 200
```

パッケージの外にある呼び出し元の数を、呼ばれる関数ごとに数えます。呼び出し元の一覧は、`callee_path` と `callee_fqmn` で I3 を引きます。呼ばれる関数の数は `RETURN COUNT(DISTINCT m.method_id) AS n` で数えます。

## 配布物

### I24. 同じリポジトリのほかの配布物からの呼び出し（MethodCalls）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, distribution: @distribution})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(m:Methods)
MATCH (caller:Methods)-[:MethodCalls]->(m:Methods)
WHERE caller.distribution <> @distribution
RETURN caller.distribution AS caller_distribution, tf.path AS callee_path, m.fqmn AS callee_fqmn, COUNT(*) AS callers
GROUP BY caller_distribution, callee_path, callee_fqmn
ORDER BY callers DESC, callee_fqmn
LIMIT 200
```

配布物の境界をまたぐ確定の呼び出しを、呼ぶ側の配布物と呼ばれる関数ごとに数えます。呼び出し元の一覧は、`callee_path` と `callee_fqmn` で I3 を引きます。呼ばれる関数の数は `RETURN COUNT(DISTINCT m.method_id) AS n` で数えます。

### I25. ほかの配布物からの import（FileImports）

```gql
GRAPH code_graph_a
MATCH (src:Files)-[:FileImports]->(tf:Files {repo: @repo, distribution: @distribution})
WHERE src.distribution <> @distribution
RETURN src.distribution AS importer_distribution, tf.path AS imported_path, tf.module AS imported_module,
       COUNT(*) AS importers
GROUP BY importer_distribution, imported_path, imported_module
ORDER BY importers DESC, imported_path
LIMIT 200
```

import するファイルの一覧は、`imported_path` で I15 を引きます。import されるファイルの数は `RETURN COUNT(DISTINCT tf.path) AS n` で数えます。

### I26. ほかの配布物からの継承（ClassInherits）

```gql
GRAPH code_graph_a
MATCH (child:Classes)-[i:ClassInherits]->(base:Classes {repo: @repo, distribution: @distribution})
WHERE child.distribution <> @distribution
MATCH (cf:Files)-[:FileDefinesClass]->(child:Classes)
RETURN base.fqcn AS base_fqcn, child.distribution AS child_distribution, cf.path AS child_path,
       child.start_line AS child_line, child.fqcn AS child_fqcn, i.resolution AS resolution
ORDER BY base_fqcn, child_distribution, child_path
LIMIT 200
```

根拠は `child_path:child_line`（下位クラスの定義の始まりの行）です。

### I27. ほかのリポジトリからの呼び出し（CrossRepoCalls）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, distribution: @distribution})-[:FileDefinesClass]->(:Classes)-[:ClassDefinesMethod]->(m:Methods)
MATCH (caller:Methods)-[x:CrossRepoCalls]->(m:Methods)
RETURN x.source_repo AS caller_repo, tf.path AS callee_path, m.fqmn AS callee_fqmn, COUNT(*) AS callers
GROUP BY caller_repo, callee_path, callee_fqmn
ORDER BY callers DESC, callee_fqmn
LIMIT 200
```

呼び出し元の一覧は、`callee_path` と `callee_fqmn` で I6 を引きます。呼ばれる関数の数は `RETURN COUNT(DISTINCT m.method_id) AS n` で数えます。

### I28. ほかのリポジトリからの参照（CrossRepoRef）

```gql
GRAPH code_graph_a
MATCH (tf:Files {repo: @repo, distribution: @distribution})-[:FileDefinesClass]->(c:Classes)
MATCH (src:Classes)-[r:CrossRepoRef]->(c:Classes)
RETURN r.source_repo AS ref_repo, r.kind AS ref_kind, tf.path AS target_path, c.qualname AS target_qualname,
       COUNT(*) AS refs
GROUP BY ref_repo, ref_kind, target_path, target_qualname
ORDER BY refs DESC, target_path
LIMIT 200
```

参照元の一覧は、`target_path` で I19 を引きます。参照されるクラスの数は `RETURN COUNT(DISTINCT c.class_id) AS n` で数えます。
