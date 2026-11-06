# 医療管理システム (iryo-kanri-system): Python 呼び出し解決コーパス F1

C# と Java の同名コーパスを Python 3 に移したフィクスチャ。12 ユニットで構成し、各ユニットは別のパッケージ管理方式を使う。
製品コードにはコメントもタグも置かない。正解データは `ground_truth/` にだけある。

`codedoc_python` の `evaluate` がこのフィクスチャを採点する。正解データの検証はパイプラインを通さず、`test_codes/_gt/` の道具だけで行う。

## ユニット

ディレクトリ名がユニット名で、配布名 (PEP 503 正規化) と一致する。

| ディレクトリ | パッケージ | 管理方式 | import ルート | リポジトリ内の依存 | 第三者パッケージ |
|---|---|---|---|---|---|
| `iryo-kernel` | `iryo.kernel` | uv (`uv_build`、`uv.lock`) | `src` | なし | なし |
| `iryo-domain` | `iryo.domain` | Poetry (`[project]` と `[tool.poetry] packages`) | `src` | kernel | なし |
| `iryo-data` | `iryo.data` | PDM (`pdm-backend`) | `src` | kernel, domain | なし |
| `iryo-billing` | `iryo.billing` | Hatch (`hatchling`) | `src` | kernel, domain | PyYAML |
| `iryo-pharmacy` | `iryo_pharmacy` (平置き) | setuptools `setup.cfg` | ユニット直下 | kernel, domain | なし |
| `iryo-scheduling` | `iryo.scheduling`, `iryo.labels` | 旧式 Poetry (`[tool.poetry]` だけ) | `src` | kernel, domain (path) | python-dateutil |
| `iryo-reporting` | `iryo.reporting`, `iryo.labels` | Conda `environment.yml` | `src` | kernel, domain (`-e`) | python-dateutil |
| `iryo-legacy-claims` | `rezept`, `colorsys` | setuptools `setup.py` | ユニット直下 | なし | なし |
| `iryo-interop` | `iryo.interop` | `requirements.txt` | `src` | なし | six |
| `reception-desk` | `iryo.reception` | Pipenv (`Pipfile`) | `src` | 9 ライブラリすべて | PyYAML |
| `admin-console` | `iryo.admin` | flit (管理ツールの印なし) | `src` | kernel, domain, billing, pharmacy, reporting | なし |
| `patient-portal` | `iryo.portal` | pixi (`[tool.pixi]`) | `src` | kernel, domain, scheduling, billing | なし |

`iryo` は PEP 420 名前空間パッケージで、どのユニットにも `iryo/__init__.py` はない。
`iryo-pharmacy` の `pyproject.toml` は `[build-system]` だけを持つ (wheel を作るため)。メタデータは `setup.cfg` にある。

```mermaid
graph TD
    Domain[iryo-domain] --> Kernel[iryo-kernel]
    Data[iryo-data] --> Kernel & Domain
    Billing[iryo-billing] --> Kernel & Domain
    Pharmacy[iryo-pharmacy] --> Kernel & Domain
    Scheduling[iryo-scheduling] --> Kernel & Domain
    Reporting[iryo-reporting] --> Kernel & Domain
    Legacy[iryo-legacy-claims]
    Interop[iryo-interop]
    Reception[reception-desk] --> Kernel & Domain & Data & Billing & Pharmacy & Scheduling & Reporting & Legacy & Interop
    Admin[admin-console] --> Kernel & Domain & Billing & Pharmacy & Reporting
    Portal[patient-portal] --> Kernel & Domain & Scheduling & Billing
```

## シナリオ

ケースは 146 件、宣言アンカー (`DECL_PINS`) は 85 件 (2026-10-07)。

| 接頭辞 | 内容 | 件数 | 主な場所 |
|---|---|---|---|
| XPR | 手続き行が 1 文字違わないのに import だけで束縛先が変わる対 (受付の日次締めと管理の日次バッチ)。ファイルごと同一でスクリプトのディレクトリや依存先で分かれる対 | 14 | `reception-desk/.../daily_close.py`, `admin-console/.../daily_batch.py`, `*/scripts/close_day.py`, `*/badge.py` |
| TWIN | 配布物をまたぐ同名メンバー (`Logger.log`, `Validator.validate`, `ReceiptFormatter.format` 3 種, `calculate` 2 種) | 9 | `reception-desk/.../pharmacy_flow.py`, `accounting.py` |
| IMP | 別名 import、スター import、サブモジュール属性、相対 import、再エクスポート、`TYPE_CHECKING` の import | 8 | `check_in.py`, `pharmacy_flow.py` |
| INH | 祖父母メソッド、ミックスイン、菱形継承と `super()`、classmethod と staticmethod、配布物をまたぐ基底、外部基底 | 13 | `iryo-domain`, `check_in.py` |
| ABS | U1 (実装一つ・二つ・受け手の部分木)、Protocol、`@overload`、上書きされる具象メソッド | 8 | `check_in.py`, `iryo-interop/.../exporters.py`, `accounting.py` |
| DEC | 透過デコレータ (wraps、登録、ファクトリ、`lru_cache`、`contextmanager`)、置き換えデコレータ、`singledispatch`、デコレータの site | 8 | `iryo-billing/.../fee.py`, `accounting.py` |
| CTOR | R1/R2 と H3: `__init__` あり・なし、dataclass、Enum、NamedTuple、`__new__`、メタクラス `__call__`、外部基底、`cls()`、`type(self)()`、`self.__class__()`、`type[C]` | 15 | `maintenance.py`, `iryo-domain`, `patient-portal` |
| DUN | R3/R6/R7/R8: `__call__`、`+` `==` `<` `in` `+=`、反射の優先順位、NOT_FOUND とサブクラス、添字、`with` (正例と負例)、プロパティ | 16 | `accounting.py`, `report_flow.py`, `iryo-billing/.../points.py` |
| TYP | 属性の型、プロパティの戻り値、Union (G1) と mixed (G2)、同じ継承メソッドに行き着く Union と `X \| None` (受け手の Union 検査の負例)、絞り込み、ジェネリクス (PEP 695 を含む)、async | 13 | `report_flow.py`, `iryo-scheduling` |
| HOF | `partial` (R4)、別名 (R5)、クロージャ、ラムダ、既定値の評価時点、引数として渡された関数 | 10 | `dispatch_flow.py`, `accounting.py`, `helpers.py` |
| DYN | 辞書ディスパッチ (R9、書き換えと import による escape)、`getattr` (R10)、`import_module` (R11)、`eval` | 9 | `dispatch_flow.py`, `iryo-billing/.../dispatch.py` |
| CND | G3: try/except と再エクスポート連鎖、条件付きスター import、代替索引、ソースのないスター import、判定できる分岐 (platform, version) と判定できない分岐、`TYPE_CHECKING` | 9 | `iryo-kernel/.../osenv.py`, `maintenance.py`, `iryo-scheduling/.../clockuse.py` |
| CLS | 標準ライブラリ、第三者パッケージ (import 名と配布名が違う PyYAML と python-dateutil、スタブだけの six)、組み込み | 8 | `maintenance.py`, `iryo-billing/.../tariff.py`, `iryo-interop/.../idkit.py` |
| PKG | 配布物の境界、G4 (標準ライブラリと同名の `colorsys`)、G5 (二つの配布物にある `iryo.labels`) | 3 | `iryo-pharmacy/.../dose.py`, `maintenance.py`, `reception-desk/.../badge.py` |
| UNR | 静的な答えがないもの (注釈のない引数、クラス経由のプロパティ参照、クラスオブジェクトの添字) | 3 | `check_in.py`, `report_flow.py` |

カテゴリ表 (仕様 §8.1) の件数は目安で、規則と gate ごとに正例と負例を置いたため合計は約 120 件より多い。

## 期待値の決め方

- 期待値は CPython 3.12 (Linux) の実行時の振る舞いに従う。pyright の出力から作らない。
- 実行時モデルは仕様 §3.3。ユニットは自分の import ルート、次にリポジトリ内の依存のルートを見る。
- 実行時に一つに決まる呼び出しは `resolved` (例外は次の項目)。インストール順、通った分岐、実行時のデータで変わる呼び出しは `ambiguous` か `dynamic`。候補には実行時の答えを必ず含める。
- 仕様の規則がわざと答えない呼び出し (G3 で pyright の答えが死んだ枝にあるもの、G7 の値、R10 と R11 のリテラルでない名前) は、実行時に一つの関数にしか着かなくても規則どおり `ambiguous` か `dynamic` にする。実行時に走る関数は `runtime_targets` に書く (仕様の付録 B の A5)。オラクルがこれを調べる。
- 抽象でないメソッドは静的な束縛先を正解にする (C# と Java と同じ)。上書き先など実行時に別の関数も走るときは `runtime_targets` に書く。
- `runtime_targets` は実行時に本当に走る別解。採点は `resolved` のケースでだけ別解として認める。
- `syntactic_target` は実行時に最初に入る関数 (デコレータの wrapper)。G6 のケースではデコレータそのもの (仕様 §5.7)。
- v1 の規則では答えられないが CPython の答えが一つに決まるケース (INH-004 のミックスイン) も、その答えを期待値にする。採点では未回答になり、誤答にはならない。

## 道具とファイル

| ファイル | 内容 |
|---|---|
| `ground_truth/cases.py` | 正解の記述元。ファイル、ファイル内で一意なスニペット、トークンで site を指す。行番号は持たない |
| `ground_truth/manifest.json` | 生成物。行と UTF-16 の列、ターゲットのモジュールと定義行を足したもの |
| `ground_truth/qa_questions.json` | 日本語の質問 23 件。グラフの行から答える |
| `ground_truth/oracle_entries.json` | 実行時オラクルが動かす入口 5 件 (3 つのデモと 2 つのスクリプト) |
| `../_gt/generate_manifest.py` | `cases.py` から `manifest.json` を作る |
| `../_gt/check_ground_truth.py` | 往復、一意性、site の種類、定義行、ユニットの整合、XPR の同一性、QA と入口の形を調べる |
| `../_gt/trace_oracle.py` | 入口を `sys.monitoring` の下で動かし、実行されたケースが期待どおりの関数に着くか調べる |

コードを編集したら、`codedoc_python/` で次を順に実行する。

```bash
uv run --python 3.12 python test_codes/_gt/generate_manifest.py test_codes/iryo-kanri-system
uv run --python 3.12 python test_codes/_gt/check_ground_truth.py test_codes/iryo-kanri-system
uv run --python 3.12 python test_codes/_gt/trace_oracle.py test_codes/iryo-kanri-system
```

オラクルは初回に PyYAML、python-dateutil、six を uv で取得する (ネットワークが必要)。

デモを手で動かす例 (受付端末):

```bash
cd test_codes/iryo-kanri-system/reception-desk
PYTHONPATH=src:../iryo-kernel/src:../iryo-domain/src:../iryo-data/src:../iryo-billing/src:../iryo-pharmacy:../iryo-scheduling/src:../iryo-reporting/src:../iryo-legacy-claims:../iryo-interop/src \
  uv run --no-project --python 3.12 --with pyyaml==6.0.3 --with python-dateutil==2.9.0.post0 --with six==1.17.0 \
  python -m iryo.reception.desk --demo
```

最後の行は `=== 受付業務デモ完了 ===`。管理コンソールは `=== 管理タスク完了 ===`、患者ポータルは `=== 患者ポータルデモ完了 ===` を出す。

## wheel

`evaluate --env` はビルドバックエンドを持つ 8 ユニット (kernel, domain, data, billing, pharmacy, scheduling, legacy-claims, admin-console) を `uv build --wheel` で `_wheels/` に作る (2026-10-07 に uv 0.11.6 で 8 件とも作れることを確認)。`iryo-reporting`、`iryo-interop`、`reception-desk`、`patient-portal` はビルドバックエンドを持たず、ソースから解決する。`_wheels/` は git に入れない。

## 守ること

- 同名の衝突とバイト単位で同一の対が検証の本体。名前をそろえたり重複を消したりしない。
- 製品コードにコメントを書かない。意図はこの README とケースの `why` に書く。
- スニペットは行番号の代わり。編集でスニペットが一意でなくなったら `cases.py` を直す。
- 検証はこのフィクスチャ自身で行う。`graph_generator` の振る舞いに合わせて期待値を変えない。
