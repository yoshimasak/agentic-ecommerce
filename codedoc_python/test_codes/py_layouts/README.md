# py_layouts: パッケージ配置と環境検出のフィクスチャ F2

小さなユニットを 23 個並べ、import ルートの決め方と環境の見つけ方を一通り試すフィクスチャ。ケースは 46 件 (2026-10-07)。
`evaluate` は no-env と env の両モードで、誤答 0 と完全性 floor(0.85·N)+1 だけを判定する。
環境のレイアウトは発見処理 (仕様 §3.2) の単体テストに使う。採点では使わない。

製品コードにコメントは書かない。正解は `ground_truth/` にある。

## ユニットと import ルート

| ディレクトリ | 配布名 | 試すこと | import ルート |
|---|---|---|---|
| `cfg-pkgdir` | layout-cfg-pkgdir | `setup.cfg` の `package_dir = =lib` | `lib` |
| `hatch-sources` | layout-hatch-sources | hatchling の `packages` と `sources` | `code` |
| `poetry-from` | layout-poetry-from | Poetry の `packages` の `from` | `pysrc` |
| `pdm-pkgdir` | layout-pdm-pkgdir | pdm-backend の `package-dir` | `source` |
| `flit-flat` | layout-flit-flat | flit の平置きモジュール。子 venv `venv/` (低信頼) | ユニット直下 |
| `uv-ws/packages/ws-alpha`, `ws-beta` | ws-alpha, ws-beta | uv ワークスペースのメンバー (ルートは `[project]` を持たないのでユニットではない) | `src` |
| `ns-one`, `ns-two` | layout-ns-one, layout-ns-two | PEP 420 名前空間 `layoutns` を二つの配布物が分けて持つ | `src` |
| `dup-a`, `dup-b` | layout-dup-a, layout-dup-b | 通常パッケージ `sharedfmt` を二つのユニットが持つ | `src` |
| `stray-src` | layout-stray-src | `src/straypkg` の隣に迷子の `straypkg/` | `src` |
| `poetry-central` | layout-poetry-central | Poetry の中央 venv | `src` |
| `pipenv-central` | pipenv-central | Pipenv の中央 venv (`Pipfile` だけ) | ユニット直下 |
| `hatch-central` | layout-hatch-central | Hatch の中央 venv。ファイル選択の設定なし | `src` |
| `conda-named` | conda-named | `environment.yml` の `name:` で探す Conda 環境 | `src` |
| `pixi-local` | pixi-local | `.pixi/envs/default` の pixi 環境 | `src` |
| `pdm-pep582` | layout-pdm-pep582 | `.pdm-python` と `__pypackages__/3.12/lib` (PEP 582) | ユニット直下 |
| `cfg-flat` | layout-cfg-flat | setuptools の平置き。編集可能インストールは import フック (`MAPPING`) | ユニット直下 |
| `hatch-exact` | layout-hatch-exact | hatchling の `dev-mode-exact`。編集可能インストールは `map_module` | `src` |
| `pth-lib` | layout-pth-lib | 編集可能インストールが `.pth` のパス行 | `src` |
| `editables-app` | editables-app | 上の三つを `-e` で使う。`.venv` に三種類の編集可能ファイル | `src` |
| `consumer` | layout-consumer | ほぼ全部に依存するアプリ。ケースの大半がここ | `src` |

`_decoy/` はどのユニットにも属さない (リポジトリのフォールバックユニット)。
リポジトリ直下の `pyrightconfig.json` は `_decoy/venv` と `_decoy/shadow` を指す偽の設定。生成した設定がワークスペースのルートなので、pyright はこれを読まない。読んだ場合は `layout_cfg` が偽物に解決され、LAY-001、LAY-002、LAY-012 が誤答になる。

## 環境のレイアウト

環境の名前は絶対パスのハッシュで、編集可能インストールのファイルにも絶対パスが入る。そのため環境は git に入れず、`test_codes/_gt/make_layout_envs.py` がフィクスチャの写しの中に作る。何もインストールせず、何も実行しない。

```bash
cp -r test_codes/py_layouts /tmp/layouts
uv run --python 3.12 python test_codes/_gt/make_layout_envs.py /tmp/layouts --home /tmp/layouts-home
```

出力の JSON は、ユニットごとに発見処理が選ぶべき環境を示す。

| ユニット | 環境 | source (03 の値) |
|---|---|---|
| `poetry-central` | `<home>/.cache/pypoetry/virtualenvs/layout-poetry-central-<hash8>-py3.12` | `poetry-central` |
| `pipenv-central` | `<home>/.local/share/virtualenvs/pipenv-central-<hash8>` | `pipenv` |
| `hatch-central` | `<home>/.local/share/hatch/env/virtual/layout-hatch-central/<hash8>/layout-hatch-central` | `hatch` |
| `conda-named` | `<home>/miniforge3/envs/layout-conda` (`conda-meta/`) | `conda` |
| `pixi-local` | `pixi-local/.pixi/envs/default` (`conda-meta/`) | `pixi` |
| `pdm-pep582` | `pdm-pep582/__pypackages__/3.12` (`lib` を追加パスに) | `pdm-python` |
| `editables-app` | `editables-app/.venv` | `unit-venv` |
| `ws-alpha`, `ws-beta` | `uv-ws/.venv` (メンバーは `.pth` で入る) | `uv-workspace` |
| `flit-flat` | `flit-flat/venv` (低信頼) | `child-pyvenv` |
| それ以外 | なし (合成した空の環境) | — |

ハッシュは各ツールの計算どおり。Poetry は `realpath(プロジェクト)` の sha256、Pipenv は `realpath(プロジェクト)/Pipfile` の sha256 の先頭 6 バイト、Hatch は `realpath(プロジェクト)` の sha256。いずれも urlsafe base64 の先頭 8 文字。Pipenv と Hatch は `os.getcwd()` から上へたどってプロジェクトを探すので、シンボリックリンクを含まない実パスを使う (2026-10-07 に pipenv 2026.8.0 で確認)。
正規の置き場所 `/home/admin/dev/code/codedoc_python/test_codes/py_layouts` で `--home` を省いた場合 (`.fixture_home/`) の名前は次のとおり (2026-10-07 に Poetry と Hatch の実装でも確認)。

| 管理ツール | ディレクトリ名 |
|---|---|
| Poetry | `.fixture_home/.cache/pypoetry/virtualenvs/layout-poetry-central-Sb8q_fCC-py3.12` |
| Pipenv | `.fixture_home/.local/share/virtualenvs/pipenv-central-UUmIMhsR` |
| Hatch | `.fixture_home/.local/share/hatch/env/virtual/layout-hatch-central/Ea_4uUQ9/layout-hatch-central` |

`editables-app/.venv` の中身:

| ファイル | 種類 |
|---|---|
| `__editable___layout_cfg_flat_1_0_0_finder.py` と `__editable__.layout_cfg_flat-1.0.0.pth` | setuptools の import フック。`MAPPING = {'layout_flat': '<絶対パス>/cfg-flat/layout_flat'}` |
| `_editable_impl_layout_hatch_exact.py` と `_layout_hatch_exact.pth` | hatchling の `F.map_module('layout_exact', '<絶対パス>/hatch-exact/src/layout_exact/__init__.py')` |
| `layout_pth_lib.pth` | パス行 `<絶対パス>/pth-lib/src` |
| `*.dist-info/` | `METADATA`、`RECORD`、`direct_url.json` (`dir_info.editable = true`) |
| `_virtualenv.pth` | uv の venv にあるもの (`import _virtualenv`)。発見処理は実行しない |

## シナリオ

| 接頭辞 | 内容 | 件数 |
|---|---|---|
| LAY | 各バックエンドの import ルート、偽の pyrightconfig を読まないこと | 15 |
| WS | uv ワークスペースのメンバー間とメンバー外からの依存 | 3 |
| NS | 名前空間を二つの配布物で分ける | 3 |
| DUP | 二つのユニットが同じ通常パッケージを持つ (G5) と、その負の対照 | 3 |
| STRAY | `src` の隣の迷子ディレクトリ | 2 |
| REL | 相対 import (`from ..x`、`from . import x`) | 3 |
| SCR | `import` ルートの外のスクリプトと tests | 3 |
| CLS | 標準ライブラリ、第三者パッケージ (six)、組み込み | 5 |
| ENV | 環境レイアウトを持つユニットの中の呼び出し | 7 |
| PKG | `__main__.py` とモジュール属性の呼び出し | 2 |

## 道具

`codedoc_python/` で実行する。

```bash
uv run --python 3.12 python test_codes/_gt/generate_manifest.py test_codes/py_layouts
uv run --python 3.12 python test_codes/_gt/check_ground_truth.py test_codes/py_layouts
uv run --python 3.12 python test_codes/_gt/trace_oracle.py test_codes/py_layouts
```

オラクルは入口 10 件を動かす。six は uv で取得する。

## 守ること

- 迷子ディレクトリ、重複パッケージ、偽の設定は検証の本体。整理しない。
- 環境は git に入れない (`.gitignore` 参照)。`make_layout_envs.py` を写しに対して使う。
- 製品コードにコメントを書かない。
