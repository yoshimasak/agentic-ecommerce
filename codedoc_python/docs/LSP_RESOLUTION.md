# Phase 1.6: 呼び出し先の解決

呼び出し・継承・import の相手を、pyright（Microsoft の Python 言語サーバー）と Python の実行時規則で確定する仕組みと、それをどう検証しているかを説明します。
解決結果がどの表のどの行になるかは [GRAPH_SCHEMA.md](GRAPH_SCHEMA.md)、配布物とリポジトリをまたぐ扱いは [CROSS_PROJECT.md](CROSS_PROJECT.md)、設定とトラブルシューティングは [../README.md](../README.md) に譲ります。

## 1. 問題: 構文だけでは相手が分からない

tree-sitter は「どこで何という名前を呼んでいるか」までは正確に取れます。しかし「その名前がどの定義を指すか」は、Python の名前解決と実行時の規則を知らないと決まりません。フィクスチャ `test_codes/iryo-kanri-system` は、名前だけで繋ぐと間違える場面を集めたものです。

| 場面 | 例 | 名前だけで繋ぐと |
|---|---|---|
| 同名のメンバー | `Logger.log`、`Validator.validate`、`ReceiptFormatter.format` が別々のユニットにある | どれか 1 つに繋ぐ |
| import だけが違う同一コード | 受付と管理の 2 つのアプリに、手続き部分がバイト単位で同じファイルがある。import 先だけが違う | 両方を同じ相手に繋ぐ |
| 再エクスポートと別名 | `from iryo.billing import FeeCalculator`（`__init__.py` が再エクスポート）、`import x as y` | 宣言が見つからない |
| 条件付きの束縛 | `try: from ._speedups import *` / `except ImportError: ...`、`if sys.version_info >= (3, 11):` | 片方の定義に固定する |
| 継承と `super()` | 基底のメソッドを下位クラスが上書きする。`super().save()` は MRO の次のクラスを呼ぶ | 宣言したクラスに繋いで上書きを見落とす |
| コンストラクタ | `C()` が走らせる `__init__` は、外部の基底クラス、`@dataclass`、`Enum`、`__new__`、メタクラスの `__call__` で変わる | `C.__init__` に繋ぐ |
| 演算子と特殊メソッド | `a + b` は `__add__` か、右辺のクラスの `__radd__` か。`with` は `__enter__`、`p.name` はプロパティ | 何も繋がらない |
| デコレータ | 中身をそのまま呼ぶデコレータと、関数を置き換えるデコレータがある | 置き換えられた後の関数に繋ぐ |
| 値として渡る関数 | `functools.partial(f, 1)`、`fn = obj.method`、`HANDLERS[key](...)`、`getattr(obj, "m")()`、`importlib.import_module("a.b")` | 何も繋がらない |
| 同じモジュールの重複 | 2 つのユニットが同じパッケージを持ち、1 つの環境に入っている | 先に見つけた方に繋ぐ |
| パッケージごとの環境 | uv、Poetry、PDM、Hatch、Pipenv、Conda、pixi、setuptools、pip のプロジェクトが同じリポジトリにある | 別の環境のライブラリに繋ぐ |

このため CodeDoc は「相手を確定できた呼び出しだけをエッジにし、確定できないものは別扱いにする」方針を取ります。

## 2. なぜ pyright か

各呼び出しサイトで言語サーバーの `textDocument/definition` を投げ、返った定義位置を使います。2026-10-05/06 に比較した結果で pyright 1.1.414（2026-09-09 公開）を選び、PyPI の `pyright[nodejs]` で固定して入れます。Node.js を同梱し、インストール後はネットワークを使いません。

| 候補 | 版（日付） | 結果 |
|---|---|---|
| pyright | 1.1.414（2026-09-09） | 動的でない 78 の試験ケースで完全一致 72、部分 1、誤り 3、空 2。誤り 3 件は変数・引数を指したもので、分類で `dynamic` になる。Django（617 ファイル、37,141 サイト）で他のエンジンと 98.3% 一致 |
| basedpyright | 1.40.2（2026-10-04） | 呼び先に型が無いと外側の呼び出しの相手を返す。Django 全体で誤答 883 件。名前による防御を入れても 53 件が通り、正確に防ぐ方法が無い |
| ty | 0.0.84（2026-09-24） | ベータ版。注釈の無い関数の戻り値型を推論しない |
| pyrefly | 1.3.2（2026-09-28） | 一致率 68.5%。コール階層の URI に不具合 |
| jedi-language-server | 0.47.0 | 保守モード。6〜40 倍遅い |

pyright の答えは静的な型に基づきます。実行時に走るコードと食い違う場面（第 1 節の表の後半）があるので、答えはそのまま採らず、第 7〜9 節の判定を通します。

## 3. 発見とセッション

### 3.1 ユニット

ユニットは配布物 1 つ、またはメタデータの無いまとまりです。ファイルを持つ最も深いユニットのルートがそのファイルの持ち主です。どのルートにも入らないファイルはリポジトリ名のユニットに属します。

ディレクトリは次のどれかを持てばユニットのルートです（強い順）。

1. `[project]`、`[tool.poetry]`、`[tool.hatch]`、`[tool.pdm]`、`[tool.pixi]`、`[build-system]` のどれかを持つ `pyproject.toml`
2. `[metadata]` を持つ `setup.cfg`
3. `setup.py`
4. `Pipfile`
5. `environment.yml` / `environment.yaml`
6. `pixi.toml`
7. `requirements*.txt`

名前は `[project].name`、`[tool.poetry].name`、`setup.cfg` の `name`、`setup(...)` のリテラルの `name=`（`ast` で読む）、ディレクトリ名の順で決め、PEP 503 で正規化した形をキーにします。import ルートはマニフェストのビルド設定から読み、インストール済みの環境からは読みません。環境のメタデータは、import フック方式の編集可能インストールや、2 つのユニットが同じパッケージを持つ場合に正しくないからです。マネージャーごとの読み方は [README の表](../README.md#パッケージマネージャー対応) にあります。

### 3.2 環境を探す順番

ファイルだけを見て、最初に当たったものを使います。`PATH` は見ません。

1. 利用者の指定（`PY_ENV_INTERPRETER`、`PY_ENV_UNITS`）
2. `.pdm-python`。venv でなく `__pypackages__/X.Y/lib` があれば PEP 582 モード（空の環境にそのディレクトリを足す）
3. `<unit>/.venv`（ディレクトリ、シンボリックリンク、パスを書いたファイル）
4. pixi の `<unit>/.pixi/envs/default`
5. uv ワークスペースのルートの `.venv`（メンバーのユニット）
6. Poetry の中央の環境（ハッシュは Poetry と同じ方法で計算する）
7. Pipenv の環境
8. Hatch の環境
9. Conda（`environment.yml` の `prefix:` か `name:`）
10. `pyvenv.cfg` を持つ子ディレクトリ。確度が低いので警告する
11. どれも無ければ空の環境

環境から読むのは、版（`pyvenv.cfg`、Conda と pixi は `conda-meta/python-<版>-*.json`、PEP 582 は `__pypackages__/X.Y`、それ以外は `lib/python3.X` の名前）、site-packages、`*.dist-info/RECORD` と `METADATA`、`direct_url.json`、編集可能インストールのファイル（`.pth` のパス行、setuptools の `MAPPING`、hatchling の `map_module`。いずれも実行せず `ast` で読む）だけです。標準ライブラリの一覧は pyright 同梱の typeshed の `stdlib/VERSIONS` から目標の版で作ります。

空の環境は `OUTPUT_DIR/repos/<repo>/lsp/empty-env-<X.Y>/` で、最小の `pyvenv.cfg` と空の `site-packages` だけを持ちます。インタープリターが無いので何もダウンロードせず、何も走りません。pyright がシステムやユーザーの site-packages に逃げることもありません。

この順番は 2026-10-05/06 の試験で、23 のレイアウトすべてで正しい環境を選びました。

### 3.3 セッションと生成する設定

- 環境と目標の版が同じユニットは 1 つのグループになり、pyright を 1 つ共有します。環境の無いユニットは、版ごとの空の環境のグループに入ります。
- グループごとに `OUTPUT_DIR/repos/<repo>/lsp/<group>/pyrightconfig.json` を書き、そのディレクトリをワークスペースのルート（`rootUri` で唯一のワークスペースフォルダ）にします。リポジトリ自身の `pyrightconfig.json` や `[tool.pyright]` はルートの外にあるので読まれません。
- pyright は絶対パスの `include` を無視し、`exclude` を設定ファイルのディレクトリ基準で読みます。そこで両方を設定ディレクトリからの相対パス（例 `../../../../<repo>/iryo-billing/src`）で書きます。
- 実行環境（`executionEnvironments`）は、import ルートごとに 1 つ（`root` = その import ルート、`extraPaths` = ユニットの他の import ルート、リポジトリ内の依存、ピア、編集可能インストールのソース）と、import ルートの外にある緩いファイルのディレクトリごとに 1 つ（`root` = そのディレクトリ。スクリプトの `sys.path[0]` にあたる）を作ります。pyright はファイルを含む最初の実行環境を使い、`extraPaths` より `root` を先に探すからです。グループから届く全ユニット（依存先とピアを含む）の分を作り、深いルートを先に並べます。
- `extraPaths` のルートの中に隠すべきモジュール（重複や、ピアの隠すエントリ）があると、pyright ではそのモジュールだけを隠せません。その場合は許すエントリだけへのシンボリックリンクを並べたビュー `lsp/<group>/views/<unit>/<provider>/` を代わりに渡し、ビュー自体も実行環境にします。pyright がビューをたどり、ビューの実行環境を使うことは 2026-10-06 の試験で確かめました。
- サーバーは `VIRTUAL_ENV`、`CONDA_PREFIX`、`CONDA_DEFAULT_ENV`、`PYTHONPATH`、`PYTHONHOME` を外した環境変数で起動します。
- グループは重い順に、最大 `PY_LSP_MAX_SESSIONS` 個まで並列に動かします。

### 3.4 セッションの寿命

| 段階 | 動作 |
|---|---|
| 起動 | `PY_LSP_COMMAND`（既定 `pyright-langserver --stdio`）を shlex で分けて、作業ディレクトリ = 生成した設定のディレクトリで起動する。コマンドが単純な名前なら、実行中の Python の bin ディレクトリ（ツールの venv には固定版の pyright がある）、次に `PATH` の順に探す。パスならそのまま使う。版はログ行 `Pyright language server 1.1.414 starting` から読み（pyright は `serverInfo` を返さない）、1.1.414 以外なら警告する |
| 能力 | `textDocument.declaration`（無いと標準ライブラリの定義でスタブとソースの両方が返る）、`definition`、`typeDefinition`、`hover`（markdown）、`workspace.configuration`、`window.workDoneProgress` |
| サーバーからの要求 | `workspace/configuration` には節と `scopeUri` ごとに答え、`python.analysis.diagnosticMode = openFilesOnly` と `useLibraryCodeForTypes = true` を含める。`*/refresh`、`client/registerCapability`、`window/workDoneProgress/create`、未知の要求には `null` を返す（`-32601` を返すと pyright が終了した） |
| 準備完了 | ログ行 `Found N source files` か、最初の解析の進捗の終わりを待つ。上限は `PY_LSP_INDEX_TIMEOUT` |
| ファイルごと | `didOpen`、要求、`didClose` の順。開いていないファイルには何も返らない |
| タイムアウト | 1 要求ごとに `PY_LSP_REQUEST_TIMEOUT`。超えたサイトは `unresolved`（理由 `timeout`）。5 回続けて超えたら異常終了として扱う |
| サイトでの想定外の例外 | そのサイトを `unresolved`（`via` `none`、理由 `no-answer`）にし、ゲートは当てない。同じセッションで次のサイトに進み、異常終了には数えない。グループごとに最初の 1 回だけ、例外とサイトの位置を警告する（`group <gid>: <例外の型>: <メッセージ> at <relpath>:<行>:<桁>; such sites stay unresolved (no-answer) …`）。import 表モードでも同じ |
| 異常終了 | サーバーが終了した、ファイルの前に終了していた、要求のタイムアウト内に入力を読まなくなった、または要求が 5 回続けてタイムアウトしたとき。グループを 1 回だけ再起動して次のファイルから続ける（警告 `pyright failed (<理由>); restarting once …`）。2 回目はそのグループの残りのサイトを import 表モード（第 11 節）で解き、`pyright failed again` と警告する。ユニットの状態は `resolutions.json` の `units` に残る（第 12 節） |
| 通知の照合 | 条件は通知が届いた時点で照合し、履歴は走査しない |

位置はエンティティでは 1 始まりの行と 0 始まりの UTF-16 桁、LSP では 0 始まりの行と UTF-16 の文字位置です。変換はセッションの境界でだけ行います。

## 4. 実行時モデル

ある呼び出しサイトの正解は、次の条件で CPython が実際に走らせるものです。

- 目標の版とプラットフォームは 1 つに固定する（`PY_LSP_PYTHON_VERSION`、`PY_LSP_PLATFORM`。フィクスチャは 3.12 と Linux）。
- ユニットのコードは、自分の import ルート、リポジトリ内の依存のルート、見えるピアのルート、環境の site-packages の順に import できる。
- 緩いスクリプトは自分のディレクトリを `sys.path` の先頭にして走る。

ここから 3 つの規則が出ます。

- 提供元と重複。あるユニットにとって、モジュールパスの提供元は上の 4 つである。提供元は `realpath` で区別し、`.pth` のパス行と、`direct_url.json` の裏付けがある site-packages のコピーは、指している先のユニットそのものとして数える。2 つ以上の提供元を持つモジュールパスは重複で、どれが走るかはインストール順で決まるので、すべて曖昧にする（ゲート G5）。トップレベルのモジュール、通常のパッケージ、PEP 420 の名前空間の中のモジュールが対象で、名前空間のディレクトリ自体は合流するので衝突しない。
- 標準ライブラリの名前。CPython は site-packages より先に標準ライブラリを探すので、ピアや site-packages の同名モジュールは重複ではなく隠れる。リポジトリ内に標準ライブラリと同名のモジュールがあればゲート G4 が働く。
- 版に依存するコード。`sys.version_info` の分岐は、版が「既知」のときだけ決める。既知とは、見つけたインタープリターの版か、明示した `PY_LSP_PYTHON_VERSION` である。`requires-python` の下限や既定の 3.12 は既知ではない。既知でなければその分岐は曖昧にする（ゲート G3）。

## 5. サイトごとの手順

抽出が出すサイトの種類は次のとおりです。最初の 4 つは常に出し、残りはリポジトリ内のクラスが対応する特殊メソッドやプロパティを定義しているときだけ出します（要求の数を呼び出しの数に近く保つため）。注釈の中の呼び出しはサイトにせず、数だけ数えます。

| 種類 | 例 |
|---|---|
| `call` | `f(x)`、`obj.m()`、`Cls()` |
| `decorator` | `@cache`（定義時に走る） |
| `base` | `class A(B)` |
| `import` | `from a.b import c` |
| `operator` | `a + b`、`a == b`、`a += b`、`x in c` |
| `subscript` | `a[k]`、`a[k] = v` |
| `with` | `with Session() as s` |
| `attribute_get` / `attribute_set` | `p.full_name`、`p.full_name = x` |

呼び出し元はそのサイトを走らせるコードです。関数の本体ならその関数、ラムダの本体ならラムダ自身のメンバー、内包表記なら外側のスコープです。デコレータの式、引数の既定値、クラスの基底とキーワード、クラス本体は定義時に走るので、`def` / `class` を囲むスコープが呼び出し元です。トップレベルのコードは `<module>` です。

各サイトは次の順に処理します。

1. 呼び先のトークン（最後の名前、`base` はクラス名、`import` はモジュールの最後の名前）で `definition` を投げる。
2. 位置を正規化する。URI を復号して `realpath` をかけ、同じファイルの `@overload` の群を実装にまとめ、スタブとソースの組をまとめ、`ntpath` / `posixpath` を 1 つの標準ライブラリの相手として扱う。
3. 各位置を分類する（第 6 節）。
4. リポジトリ内の位置を宣言に対応付ける。pyright は相手の名前の範囲を返すので、その開始位置を `name_ranges` に含むノードが相手である。
5. 相手がクラス、変数、引数、または無いとき、およびサイトの種類が規則を要するとき（演算子、添字、`with`、プロパティ）に規則を当てる（第 8 節）。規則を要する種類（`operator`、`subscript`、`with`、`attribute_get`、`attribute_set`）は規則だけで解き、どの規則も当たらなければ pyright の答えを使わずに `unresolved`（理由 `no-rule`）にする。
6. 相手が抽象メソッドなら格上げを試す（第 8 節）。
7. ゲートを当てる（第 9 節）。
8. 記録を書く（第 12 節）。

## 6. 定義位置の分類

上から順に、最初に当たった行を使います。

| # | 位置 | 結果 |
|---|---|---|
| 1 | pyright 同梱の typeshed の `stdlib/builtins.pyi` | `builtin` |
| 2 | 同梱の typeshed のほかの `stdlib/` | `external`、配布物 `stdlib` |
| 3 | 同梱の typeshed の `stubs/<Dist>/` | `external`、配布物は `<Dist>` を正規化したもの |
| 4 | 環境の site-packages にある、リポジトリ内のユニットと同じキーの配布物のファイルで、`direct_url.json` の URL がこのリポジトリの下の `file://`（ソースディレクトリ、または `_wheels/` のホイールのようなアーカイブ）のもの | モジュールパスと qualname でユニットのソースファイルに戻し、宣言に対応付ける。戻せなければ `unresolved`。名前が同じだけでは足りない（PyPI の同名パッケージは外部のまま） |
| 5 | ほかの site-packages のファイル | `external`、配布物は `METADATA` の `Name` を正規化したもの。`<name>-stubs` はその配布物に写す |
| 6 | 元のインタープリターの標準ライブラリのディレクトリ | `external`、配布物 `stdlib` |
| 7 | ピアリポジトリの import ルートの中 | `external`。`crossref` のために `{repo, relpath, qualname}` を付ける |
| 8 | このリポジトリのスキャン対象のファイル | 宣言への対応付け（第 5 節の 4） |
| 9 | このリポジトリのスキャン対象外のファイル | `unresolved`（理由 `unscanned`） |
| 10 | それ以外 | `unresolved`（理由 `unknown-location`）。環境がおかしいと警告する |

- 1〜3 が先なのは、プロジェクトの venv に入った pyright が typeshed を site-packages の下に持つからです。
- 8 に環境が当たらないのは、`.venv` などがスキャン対象外のディレクトリだからです。
- 4、5、7 の qualname は、相手のファイルを同じ抽出器で必要になったときに読んで決めます。

## 7. 補助判定

規則と格上げは 5 つの補助判定を使います。どれも「分からない」と答えることがあり、そのときは必ずエッジにしません。

**H1 インスタンスの型。** 被演算子の値のクラスを、確実にインスタンスのときだけ返します。受け付ける形は、名前と属性の連鎖と、`C(...)`（C は H3 の条件 1〜3 を満たすリポジトリ内のクラス）です。名前と連鎖には最後の名前で `hover` を投げ、pyright のコードブロックの 1 行目を読みます。受け付けるのは 2026-10-06 に pyright 1.1.414 で採取し、テストに固定した次の形だけです。

| hover の 1 行目 | H1 での意味 |
|---|---|
| `(variable\|parameter\|constant\|property) name: T`（T は単一のクラス名。`Box[int]` のような型引数は可） | T のインスタンス |
| `… name: Self@C`（`self` など） | 囲むクラス C のインスタンス |
| `… name: A \| B` | 複数の型（規則は `union` と報告する） |
| `class C(...)` | クラスオブジェクト。H1 では分からない。R2 が当たる |
| `(type) X = C`（`R = Registry` のようなクラスの別名） | クラスオブジェクト。H1 では分からない。R2 が当たる |
| `… name: type[C]` | クラスオブジェクト。H1 では分からない。R2 が当たる |
| `(variable) def …`、`(function) …`、`(method) …`、その他 | 分からない |

インスタンスと判断したら `typeDefinition` で T の宣言を取り、リポジトリ内のクラス 1 つであることを確かめます。`typeDefinition` だけではインスタンスとクラスオブジェクトを区別できません（どちらにも `class Registry` を返す）。`Protocol` の型はどの規則でも分からない扱いです。

**H2 MRO と探索。** `mro(C)` は C の基底の C3 線形化です。基底は解決済みの `base` サイトから取り、リポジトリ内の基底は再帰的に展開し、外部や未解決の基底は不透明として扱います。`lookup(C, name)` は MRO を順にたどり、最初に当たったものを返します。

| 結果 | 条件 |
|---|---|
| `DEF` | リポジトリ内のクラスが `name` を `def` で定義している |
| `SYNTH` | リポジトリ内のクラスが `name` を生成し、明示の `def` が無い（`@dataclass` の `__init__`（`init=False` を除く）と `__eq__`（`eq=False` を除く）、`order=True` のときの順序の特殊メソッド、`functools.total_ordering`）。探索はここで終わり、エッジにはしない |
| `UNKNOWN` | リポジトリ内のクラスが `name` を代入で束縛している、許可リスト外のクラスデコレータがある、透明でない不透明なクラスに当たった、C3 線形化に失敗した |
| `NOT_FOUND` | リポジトリ内のクラスと透明なクラスだけを通って `object` まで着いた |

透明な不透明クラスは `abc.ABC` と `typing.Generic` です。許可するクラスデコレータは `dataclasses.dataclass`、`functools.total_ordering`、`typing.final`、`typing.runtime_checkable`、引数をそのまま返すリポジトリ内のデコレータです。

**H3 コンストラクタ。** `C(...)` が走らせる `__init__` です。次のすべてが成り立つときだけリポジトリ内の `__init__` を返します。成り立たなければ `__init__` へのエッジは作らず、記録はクラス自身に `resolved` します（`MethodCalls` の行にはならない）。

1. MRO の不透明なクラスがすべて標準のメタクラスを使う（`object`、`abc.ABC`、`typing.Generic`、組み込みの例外クラス、`collections.abc` の ABC、`int` `str` `float` `bytes` `tuple` `list` `dict` `set` `frozenset`）。`Enum`、`NamedTuple`、`TypedDict`、`Protocol`、不明なサードパーティの基底は外れる。
2. C の階層のリポジトリ内のメタクラスが `__call__` を定義しない。
3. MRO のリポジトリ内のクラスが `__new__` を定義しない。
4. `lookup(C, "__init__")` が `DEF`。

例: `class H(BaseRequestHandler, LogMixin)` は先に不透明な `BaseRequestHandler` に当たるので `UNKNOWN`。`@dataclass class B(A)` は `SYNTH` なので `A.__init__` へのエッジは無い。

**H4 透明なデコレータ。** デコレータの付いた関数の本体が呼び出しで走るのは、付いたデコレータがすべて透明なときだけです。外部では `staticmethod`、`classmethod`、`property` と `.setter` / `.getter` / `.deleter`、`functools.cached_property` / `cache` / `lru_cache`、`abc.abstractmethod`、`typing.overload` / `final` / `override`（`typing_extensions` も）、`contextlib.contextmanager` / `asynccontextmanager` です。リポジトリ内のデコレータは、引数をそのまま返すもの、引数を呼ぶ入れ子の関数を返すもの（`functools.wraps` の有無は問わない）、そのどちらかを返す工場だけを透明とみなします。

**H5 束縛が 1 つ。** 次のすべてが成り立つときだけ真です。抽出器がそのスコープで名前の束縛をちょうど 1 つ見つけた（引数、代入、`for`、`with`、`except`、walrus、`del`、import、`def`、`class` のすべてを数える）。内側のスコープが `global` / `nonlocal` で宣言していない。使う場所での `definition` が位置をちょうど 1 つ返す（pyright は束縛をすべて返す）。

## 8. 規則と格上げ

規則は自分の条件に当たったときだけ働き、`via = convention:<規則>` を記録します。補助判定が分からないと答えたら働かず、サイトは前の状態のままです。

| 規則 | 条件 | 結果 |
|---|---|---|
| R1 `init` | 相手がリポジトリ内のクラス C の `call`。または hover が `(type) X = C` で H5 が成り立つ変数の `call` | H3 がリポジトリ内の `__init__` を返せばそれに `resolved`。返さなければ C に `resolved`（エッジなし） |
| R2 `cls` | クラスメソッドの中の `cls(...)`、`type(self)(...)`、`self.__class__(...)`、H1 の hover がクラスオブジェクトを示す変数・引数・属性の `call` | C とリポジトリ内のすべての下位クラスに H3 を当てる。共通の `__init__` が 1 つなら `resolved`。違う `__init__` があるか、どれかが分からなければ `ambiguous`（理由 `cls-dispatch`） |
| R3 `call_object` | 相手が変数・引数・属性で、H1 が 1 つのクラス T を返す `call` | `lookup(T, "__call__")` が `DEF` なら `resolved` |
| R4 `partial` | H5 が成り立ち、`functools.partial(f, ...)` に束縛された呼び先 | `f` を解決して `resolved` |
| R5 `alias` | H5 が成り立ち、名前か属性（`fn = obj.method`）に束縛された呼び先 | 右辺が関数かメソッドなら `resolved` |
| R6 `dunder` | `operator` と `subscript` のサイトで、必要な被演算子の H1 が分かるとき | 下の表のプロトコル |
| R7 `with` | `with` / `async with` で H1 が 1 つのクラス T | `__enter__` と `__exit__`（`__aenter__` / `__aexit__`）のうち `lookup` が `DEF` のものに 1 つずつ `resolved` |
| R8 `property` | リポジトリ内のプロパティ名への `attribute_get` / `attribute_set` で、H1 が 1 つのクラス T | `lookup(T, name)` がそのプロパティなら、pyright が返したゲッターかセッターに `resolved`。クラスからの参照（`C.prop`）は H1 で外れる |
| R9 `dispatch_literal` | `NAME[key](...)` で、`NAME` が名前を値に持つモジュール直下の辞書リテラル、H5 が成り立ち、外に漏れていない | キーがリテラルならその値に `resolved`。変数なら全部の値を候補に `ambiguous`（理由 `dispatch`） |
| R10 `getattr_literal` | `getattr(obj, "m")(...)` で H1 が 1 つのクラス T | `lookup(T, "m")` が `DEF` なら `resolved`。名前がリテラルでなければ `dynamic` |
| R11 `import_literal` | H5 が成り立ち、`importlib.import_module("a.b")` に束縛された名前 | モジュール `a.b`（import する側のユニットから見えるルートで探す）。その後の `mod.f()` は、`f` の束縛が条件なしで 1 つなら `f` に `resolved`。リテラルでなければ `dynamic` |

R9 の「外に漏れていない」とは、定義したモジュールの中で `NAME` の参照がすべて「呼び出しの相手になる添字の読み出し」「`.get(...)`」「`in`」のどれかで、ほかのモジュールが `NAME` を import せず、ドットの後ろに使わず（`attribute_names` で確かめる）、`NAME` を公開したまま定義モジュールを `*` で import していないことです。

**R6 のプロトコル。** A = 左の被演算子の H1、B = 右の被演算子の H1 です。`UNKNOWN` か `SYNTH` が出たらエッジにしません。静的な型で `NOT_FOUND` でも、下位クラスが定義していれば実行時には走ります（`class Mixin: def f(self, v): return self + v` で、`class Combined(Mixin, Host)` なら `Host.__add__` が走る）。そこで `NOT_FOUND` に頼る結果では、その型のリポジトリ内の全下位クラスにも `lookup` をかけ、`DEF`、`SYNTH`、`UNKNOWN` のどれかが出たら `ambiguous` にします。

| サイト | 規則 |
|---|---|
| 二項演算 `a op b`（算術、ビット、`@`） | B が A の真の下位クラスで、`lookup(B, __rop__)` が `DEF` で A のものと違えば `B.__rop__` が先、それ以外は `A.__op__` が先。両方が `DEF` なら、先の方が `NotImplemented` を返しうるので両方を候補に `ambiguous`。片方だけが `DEF` で他方が `NOT_FOUND` ならそれに `resolved` |
| 比較 `==` `<` `<=` `>` `>=` | 反射の組（`__eq__`/`__eq__`、`__lt__`/`__gt__`、`__le__`/`__ge__`）で同じ手順。`!=` は `__ne__` が `DEF` のときだけ |
| `x in c` | `lookup(c の型, "__contains__")` が `DEF` なら `resolved`。それ以外はエッジなし |
| 累算代入 `a op= b` | `lookup(A, __iop__)` が `DEF` なら `resolved`。`NOT_FOUND` なら二項演算として扱う |
| 添字の読み書き | インスタンスの `__getitem__` / `__setitem__`。クラスオブジェクト（`Registry[int]` は `__class_getitem__`）は H1 で外れる |
| 単項演算、`del` | v1 では扱わない |

**格上げ U1（`iface-impl`）。** pyright の相手がリポジトリ内の ABC の抽象メソッド `m`（`@abstractmethod`、または ABC の中で本体が `...` か `raise NotImplementedError`）のときに試します。

- 受け手の型: 呼び出しの受け手に H1 をかけ、1 つのクラス T を得る。`m` を宣言したクラスではなく、呼び出し側が持つ静的な型である。
- 候補: T と、解決済みの `base` サイトから作った下位クラスの索引にある T のリポジトリ内の全下位クラスのうち、具象（抽象メンバーが残らず、`Protocol` でない）のもの K について `lookup(K, m)` を取る。どれかが `UNKNOWN` なら格上げしない。
- 異なる `DEF` が 1 つ: 相手 = その実装、`static_target` = 抽象メソッドの記録を 1 つ作る。Phase 9 は抽象メソッドへの `lsp` と実装への `iface-impl` の 2 本を書く。
- 2 つ以上: 相手 = 抽象メソッド、候補 = 実装たち、理由 `override` の記録を作る。
- 無い: 抽象メソッドだけ。
- `Protocol` のメンバーは格上げしない。

例: `def f(x: ReadOnlyRepo): x.save()` で、`save` が `Repo` の抽象メソッド、上書きが兄弟の `SqlRepo(Repo)` にだけあるとき、U1 は `ReadOnlyRepo` の下だけを探すので格上げしません。

## 9. ゲート

ゲートは規則の後に走り、候補の答えをより安全な状態に変えます。

| ゲート | 条件 | 結果 |
|---|---|---|
| G1 | まとめた後も、リポジトリ内の異なる相手が 2 つ以上 | `ambiguous`、候補 = その相手たち（pyright が複数を返したか H1 が複数の型を見つけたなら理由 `union`、それ以外は `ambiguous`） |
| G2 | リポジトリ内と外部の相手が混ざる | `ambiguous`（理由 `mixed`） |
| G3 | 条件付きの束縛（下に詳細） | 各候補を並べて `ambiguous`（理由 `conditional-binding`）。生きている分岐が決まり、pyright の答えがその分岐の相手なら除く |
| G4 | 呼び先の import ルートの名前が、標準ライブラリのモジュール名（typeshed の `VERSIONS`）でもあり、リポジトリ内のトップレベルモジュールでもある | `ambiguous`（理由 `stdlib-shadow`） |
| G5 | サイトが重複したモジュールパス（第 4 節）を import しているか、相手がその中にある | `ambiguous`、候補 = 各提供元の同名の宣言（理由 `duplicate-package`） |
| G6 | 相手の関数・メソッドに H4 が認めないデコレータがある | `ambiguous`、候補 = その関数、`syntactic_target` = デコレータ（理由 `decorated`） |
| G7 | 相手が変数・引数・属性で、どの規則も当たらなかった | `dynamic`、候補なし |
| G8 | 相手がこのリポジトリにあるが、それを含むノードが無い | `unresolved`（理由 `no-declaration`） |
| G9 | pyright が何も返さず、サイトがファイルの構文エラーより後ろにある | `unresolved`（理由 `syntax-error`） |

**G3 の詳細。** `try` / `except` の腕、`if` / `elif` / `else` の分岐、ループ、`with` や `match` の本体の中の束縛は条件付きです。エクスポートが分からないモジュール（ソースの無い拡張モジュールなど）からの `*` import は、すべての名前を条件付きで束縛します。検査は 2 通りです。

- (a) 別名の連鎖。呼び出し側のモジュールの、呼び先の最初の名前の束縛から、`from M import N` や `import M` + `M.N` の各段を経て定義まで連鎖をたどる。途中のどれかのモジュールが名前を条件付きで束縛していれば当たる。条件付きの `*` import で名前を出しているモジュールも含む。
- (b) 選択肢の索引。リポジトリとピアのどこかで、モジュール直下の条件付きの束縛の選択肢になっている宣言（関数かクラス）と、エクスポートの分からないモジュールからの `*` import より前に束縛された名前に印を付ける。相手が印の付いた関数か、印の付いたクラスのメンバーなら当たり、選択肢（の同名のメンバー）が候補になる。受け手の型がほかから来た場合（`p = Path(); p.walk()`）も当たる。

例外は 3 つです。束縛と同じ `if` / `try` のブロックの中での使用は確実とみなします。1 つのノードにまとまる選択肢は 1 つと数えます。条件が `TYPE_CHECKING`、`sys.platform` の比較か `startswith`、`os.name` の比較、版が既知のときの `sys.version_info` の比較（`[0]`、`[:2]`、`[:3]` を含む）なら、生きている分岐が決まり、その選択肢だけを数えます。R4、R5、R9 が解決した名前にも両方の検査をかけます。

## 10. status と理由

| status | 意味 | グラフでの扱い（[GRAPH_SCHEMA.md](GRAPH_SCHEMA.md#3-エッジ表)） |
|---|---|---|
| `resolved` | 相手が 1 つ。リポジトリ内の関数かメソッド、または `__init__` へのエッジが無いコンストラクタのクラス | 関数・メソッドなら `MethodCalls`。クラスならエッジなし |
| `external` | 相手がリポジトリの外（`stdlib`、サードパーティの配布物、ピアリポジトリ） | 配布物ごとに数える。ピアの相手は `crossref` に渡す |
| `builtin` | `builtins.pyi` | 数える。エッジ率の分母から除く |
| `ambiguous` | 相手の候補が複数 | グラフにある候補ごとに `PossiblyCalls` |
| `dynamic` | 相手が実行時のデータで決まる | 数える。エッジにしない |
| `unresolved` | 答えが無い | `call` のサイトだけ、名前による `PossiblyCalls` |

| `via` | 意味 |
|---|---|
| `lsp` | pyright の定義位置で確定 |
| `iface-impl` | 抽象メソッドの実装が 1 つに決まった（U1） |
| `convention:<規則>` | 第 8 節の規則で確定 |
| `import-table` | import 表モードで確定 |
| `none` | 確定していない |

`PossiblyCalls` の理由は `ambiguous`、`union`、`mixed`、`conditional-binding`、`stdlib-shadow`、`duplicate-package`、`decorated`、`dispatch`、`override`、`cls-dispatch`、`name-heuristic` です。`unresolved` の理由は `timeout`、`unscanned`、`unknown-location`、`no-declaration`、`syntax-error`、`stub-only`、`shadowed`（import 表モード）、`no-answer`、`stale`、`no-rule` です。`.py` の無いリポジトリ内の `.pyi` を pyright が答えたら `stub-only` になります。実行中に変わったファイルの記録と、そのファイルを指す記録は `stale` です。規則だけで解く種類のサイトで、どの規則も当たらなければ `no-rule` です。どのセッションのグループにも入らないファイルのサイトと、処理中に想定外の例外が起きたサイト（第 3.4 節）は `no-answer` で、警告が出ます。

## 11. import 表モード

pyright が起動しないとき、またはグループが 2 回落ちたときに使います。

- 先にスコープを見る。囲む関数のスコープで束縛された名前（引数を含む）を、モジュール直下の import より先に確かめる。ローカルに束縛された呼び先は、その束縛自体がこのモードで解ける import でない限り `unresolved` にする。`def g(f): f()` の隣に `from a import f` があっても安全なのはこのためである。
- 確定するのは、呼び先の名前（または最初のドット区切りの名前）がモジュール直下でリポジトリ内のモジュールの import によって条件なしに 1 回だけ束縛され、その名前がそこでトップレベルの `def` / `class` のときだけである（`via = import-table`）。`__init__` 経由の再エクスポートと `from x import y` の連鎖はたどる。モジュールは import する側のユニットから見えるルートを第 4 節の順に、重複の規則付きで探す。途中に `*` import、再束縛（`f = wrap(f)` など）、条件付きの束縛、モジュールの `__getattr__` があれば `unresolved`。
- 残りのラベル: 目標の版の標準ライブラリの import ルートは `external` `stdlib`。宣言された依存 1 つにだけ対応する import ルート（名前、同梱スタブのフォルダ、`yaml` → PyYAML のような短い別名表）はその配布物の `external`。分からない import ルートは配布物 `null` の `external`（評価では未回答で、誤りではない）。インスタンスの属性呼び出しは `unresolved`。
- ゲート G3〜G6 と H3 はこのモードでも当てる。import 表で確定したコンストラクタ呼び出しが `__init__` へのエッジを持つのは H3 が認めたときだけである。

通常のモードでは、これらの規則は pyright の空の答えに `external` か `unresolved` のラベルを付けるだけで、`resolved` は作りません。

## 12. `resolutions.json`

置き場所は `OUTPUT_DIR/repos/<repo>/resolutions.json` です。毎回作り直し、原子的に書きます。

```json
{"version": 1,
 "engine": {"name": "pyright", "version": "1.1.414", "config_hash": "sha256:…",
            "entities_version": 1, "mode": "env|no-env|import-table",
            "python_version": {"value": "3.12", "known": true}, "platform": "Linux"},
 "repo": "iryo-kanri-system",
 "units": {"patient-portal": {"group": "g1", "status": "ok"}},
 "files": {"patient-portal/src/iryo/portal/fees.py": {
    "sha256": "…",
    "calls": [{"site": {"caller": "iryo.portal.fees.fee_page", "kind": "call",
                        "name": "calculate", "line": 6, "col": 16},
               "status": "resolved", "via": "lsp",
               "target": {"unit": "iryo-billing", "module": "iryo.billing.fee",
                          "qualname": "FeeCalculator.calculate",
                          "relpath": "iryo-billing/src/iryo/billing/fee.py", "line": 14,
                          "kind": "method", "repo": null},
               "static_target": null, "external": null, "candidates": [],
               "syntactic_target": null, "reason": null}],
    "imports": [], "bases": []}},
 "stats": {"by_status": {}, "by_via": {}, "by_reason": {}, "external_by_distribution": {},
           "sites_total": 0, "elapsed_seconds": 0.0, "timeouts": 0}}
```

| フィールド | 内容 |
|---|---|
| `version` | 記録の形式の版（`RESOLUTIONS_VERSION`、現在 1） |
| `engine.version` | 起動ログから読んだ pyright の版 |
| `engine.config_hash` | 全グループの `pyrightconfig.json` から計算した `sha256:<16 進>` |
| `engine.mode` | 実行ごとに決める。ファイルを持つ全グループが import 表モードで終わったら `import-table`、どれかのグループが空でない環境を使ったら `env`、それ以外は `no-env` |
| `engine.python_version` | 目標の版と、それが既知かどうか（第 4 節） |
| `units.<key>` | `{group, status}`。`status` は `ok`、`restarted`（1 回再起動した）、`import-table`（2 回落ちて import 表モードになった） |
| `files.<relpath>.sha256` | 解決したときのファイルのハッシュ |
| `calls[]` / `imports[]` / `bases[]` | サイトごとの記録。`site` は呼び出し元（`module.qualname`）、種類、名前、1 始まりの行、0 始まりの UTF-16 桁 |
| `target` | `{unit, module, qualname, relpath, line, kind, repo}`。`kind` は `method` / `class` / `module`。`repo` はピアの相手のときだけ入る |
| `static_target` | U1 で格上げしたときの抽象メソッド |
| `external` | `{dist, evidence, module, qualname}`。`evidence` は `location` / `stub` / `installed` / `name` / `declared-dependency` / `unattributed` |
| `candidates[]` | `ambiguous` と `override` の候補（`target` と同じ形） |
| `syntactic_target` | 実行時に最初に入るコード（G6 のデコレータなど） |
| `reason` | 第 10 節の理由 |
| `stats` | status、`via`、理由、配布物ごとの件数、サイト数、所要秒数、タイムアウト数 |

Phase 9 のチェックポイントはこのファイルのハッシュを持ち、変わればエッジの書き込みをやり直します。

## 13. 正しさの検証

`python -m graph_generator evaluate` が `evaluate.py` を通して次を測ります。GCP は使いません。フィクスチャは Python 3.12 と Linux に固定し、`evaluate` は `PY_LSP_PYTHON_VERSION=3.12` を明示します。

| モード | 環境 |
|---|---|
| 既定（環境なし） | すべてのグループが空の環境を使う。ネットワークを使わない |
| `--env` | フィクスチャのサードパーティのパッケージをプロビジョニングし、評価専用の手順でフィクスチャのユニットをホイールにして入れる（site-packages からソースへ戻す分類 4 を試すため）。初回はネットワークを使う |

| 指標 | 数えるもの | F1 | F2 | F3 |
|---|---|---|---|---|
| 誤り | 別のリポジトリ内の相手、別の配布物、`ambiguous` / `dynamic` / `unresolved` が正解なのにエッジ、リポジトリ内が正解なのに `external` | 0 | 0 | 0 |
| 完全性 | 正解か、記載された代替と判定されたケース | ≥ floor(0.85·N)+1 | 同左 | 同左 |
| ノードカバレッジ | 宣言の固定点のうちノードとして存在するもの | ≥ 0.85 | — | — |
| エッジ率 | フィクスチャの全 `call` サイト（`builtin` を除く）のうち `resolved` か `external` のもの | ≥ 0.85 | — | — |
| QA | `qa_questions.json` の質問を導出した行から答えた正答率 | ≥ 85% | — | — |
| リポジトリ間エッジ | 正解の集合との完全一致 | — | — | 一致 |

F1 は `iryo-kanri-system`（医療管理システムの Python 版。12 ユニット、ユニットごとに違うパッケージマネージャー）、F2 は `py_layouts`（パッケージのレイアウトと環境の配置）、F3 は `multi_repo`（3 つのリポジトリ）です。

正解は pyright の出力から作りません。`ground_truth/cases.py` が正本で、`generate_manifest.py` が行番号を補った `manifest.json` を作り、`check_ground_truth.py`（stdlib だけ、`graph_generator` を import しない）が整合性を検査します。フィクスチャが PEP 695 の構文を使うので、これらの道具は `uv run --python 3.12` で動かします。`trace_oracle.py` は `uv run --python 3.12` で各アプリのデモを `sys.monitoring` の下で動かし、実行された全ケースが正解の相手（または記載された代替）に着くことを確かめます。

2026-10-07 に実行した結果は次のとおりです。作業ディレクトリ（`OUTPUT_DIR/eval_<fixture>`、`--env` では `eval_<fixture>_env`）は毎回作り直されます。

| フィクスチャ | モード | ケース | 正解 | 代替 | 誤り | 未回答 | 完全性 | ノードカバレッジ | エッジ率 | QA | リポジトリ間 | 結果 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `iryo-kanri-system` | 既定 | 146 | 144 | 0 | 0 | 2 | 144（必要 125） | 1.000 | 0.926 | 1.000 | — | PASS |
| `iryo-kanri-system` | `--env` | 146 | 145 | 0 | 0 | 1 | 145（必要 125） | 1.000 | 0.926 | 1.000 | — | PASS |
| `py_layouts` | 既定 | 46 | 44 | 0 | 0 | 2 | 44（必要 40） | — | — | — | — | PASS |
| `py_layouts` | `--env` | 46 | 46 | 0 | 0 | 0 | 46（必要 40） | — | — | — | — | PASS |
| `multi_repo` | 既定 | 25 | 25 | 0 | 0 | 0 | 25（必要 22） | — | — | — | 一致 | PASS |
| `multi_repo` | `--env` | 25 | 25 | 0 | 0 | 0 | 25（必要 22） | — | — | — | 一致 | PASS |

性能は 2026-10-05/06 に 32 コアのホスト 1 台で測りました。試験プロジェクトの 2,400 サイトが約 1.5 秒、Django 全体（617 ファイル、37,141 サイト）が 134 秒で、最大常駐メモリは 2.3 GB でした。hover と `typeDefinition` は規則が必要とするときだけ送ります。

## 14. 制限

- U1 は閉じた世界を仮定する。T の下位クラスがリポジトリの外に無いとみなす（C# 版と Java 版と同じ）。
- H3 は、不透明な基底の `__new__` が標準どおり `cls` のインスタンスを返すとみなす。
- v1 で扱わないもの: ディスクリプタ（`__get__` / `__set__`）、`__getattr__` による転送、`super()` 経由でホストを呼ぶミックスイン、`singledispatch`、モジュールの `__getattr__`、単項演算子、`del`。該当するケースは未回答のままで、誤りにはならない。
- フレームワークの規約（Django、FastAPI、Flask、SQLAlchemy、Celery、pytest のフィクスチャ、DI コンテナ）は解釈しない。文字列や引数名で相手を決めるものは `dynamic`、フレームワークへの呼び出しは `external` になる。
- ピアの相手には規則 R1〜R11 と U1 を当てない。ピアのクラスのコンストラクタ呼び出しは、`__init__` ではなくクラスを記録する。
- pyright は 1.1.414 に固定している。版を上げたら hover の採取をやり直し、`evaluate` を通す。1.1.411 と 1.1.414 の間でも振る舞いが変わった。
- import フック方式の編集可能インストールのうち、setuptools の `MAPPING` と hatchling の `map_module` 以外は読めない（警告を出す）。
- 大きなリポジトリではメモリを使う。`PY_LSP_MAX_SESSIONS` で同時に動かす数を絞る。
