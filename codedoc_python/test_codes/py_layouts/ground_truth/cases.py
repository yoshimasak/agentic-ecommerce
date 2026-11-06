# -*- coding: utf-8 -*-
"""Ground truth for py_layouts (source of record).

Same format as iryo-kanri-system: file + unique snippet + token; lines and
UTF-16 columns are derived into manifest.json by generate_manifest.py.
Expectations follow CPython 3.12 on Linux under the runtime model of spec
§3.3 (each unit sees its own import roots, then its in-repo dependencies).
"""

C = "consumer/src/layout_consumer/"
DEMO = "consumer-demo"


def method(fq, dist, file):
    return {"fq": fq, "distribution": dist, "kind": "method", "file": file}


def klass(fq, dist, file):
    return {"fq": fq, "distribution": dist, "kind": "class", "file": file}


def module(fq, dist, file):
    return {"fq": fq, "distribution": dist, "kind": "module", "file": file}


def resolved(*targets):
    return {"status": "resolved", "targets": list(targets), "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def ambiguous(*candidates):
    return {"status": "ambiguous", "targets": [], "candidates": list(candidates), "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def external(dist):
    return {"status": "external", "targets": [], "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": [], "external": {"dist": dist}}


def plain(status):
    return {"status": status, "targets": [], "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def case(cid, file, snippet, token, kind, expect, why, entry=DEMO, occurrence=1):
    return {"id": cid, "category": cid.split("-")[0], "file": file, "snippet": snippet, "token": token,
            "occurrence": occurrence, "site_kind": kind, "expect": expect, "why": why, "entry": entry}


CFG = "cfg-pkgdir/lib/layout_cfg/tools.py"
DUP_A = method("sharedfmt.fmt", "layout-dup-a", "dup-a/src/sharedfmt/__init__.py")
DUP_B = method("sharedfmt.fmt", "layout-dup-b", "dup-b/src/sharedfmt/__init__.py")

CASES: list[dict] = []
DECL_PINS: list[dict] = []

# ── packaging units ───────────────────────────────────────────────────────────
CASES += [
    case("WS-001", "uv-ws/packages/ws-alpha/src/ws_alpha/main.py", 'return "alpha:" + str(beta_total(values))',
         "beta_total", "call",
         resolved(method("ws_beta.api.beta_total", "ws-beta", "uv-ws/packages/ws-beta/src/ws_beta/api.py")),
         "uv ワークスペースのメンバー間依存 ([tool.uv.sources] workspace = true)", entry="ws-alpha"),
    case("WS-003", "uv-ws/packages/ws-alpha/src/ws_alpha/main.py", "print(alpha_report([1, 2, 3]))", "alpha_report",
         "call",
         resolved(method("ws_alpha.main.alpha_report", "ws-alpha", "uv-ws/packages/ws-alpha/src/ws_alpha/main.py")),
         "メンバー内の呼び出し", entry="ws-alpha"),
    case("DUP-003", "dup-b/src/dup_b_tools/show.py", 'return "[" + fmt(value) + "]"', "fmt", "call",
         resolved(DUP_B),
         "dup-b 自身から見た提供元は自分のルートだけ。同じパスでも曖昧にならない (負の対照)", entry="dup-b-show"),
]
DECL_PINS += [
    {"fq": "layout_cfg.tools.CfgFormatter", "kind": "class", "file": CFG},
    {"fq": "sharedfmt.fmt", "kind": "method", "file": "dup-a/src/sharedfmt/__init__.py"},
    {"fq": "sharedfmt.fmt", "kind": "method", "file": "dup-b/src/sharedfmt/__init__.py"},
    {"fq": "core.stray_value", "kind": "method", "file": "stray-src/straypkg/core.py"},
]

# ── consumer ──────────────────────────────────────────────────────────────────
CASES += [
    case("LAY-001", C + "roots.py", "str(cfg_tool(1))", "cfg_tool", "call",
         resolved(method("layout_cfg.tools.cfg_tool", "layout-cfg-pkgdir", CFG)),
         "setup.cfg の package_dir (= lib) が import ルート。リポジトリの pyrightconfig.json の extraPaths "
         "(_decoy/shadow) は読まれない"),
    case("LAY-002", C + "roots.py", "CfgFormatter().render(2)", "render", "call",
         resolved(method("layout_cfg.tools.CfgFormatter.render", "layout-cfg-pkgdir", CFG)),
         "同じ import ルートのクラスのメソッド。偽物 (_decoy) にも同名クラスがある"),
    case("LAY-003", C + "roots.py", 'hatch_tool("x")', "hatch_tool", "call",
         resolved(method("layout_hatch.core.hatch_tool", "layout-hatch-sources", "hatch-sources/code/layout_hatch/core.py")),
         "hatchling の packages と sources で import ルートは code"),
    case("LAY-004", C + "roots.py", 'poetry_tool("y")', "poetry_tool", "call",
         resolved(method("layout_poetry.core.poetry_tool", "layout-poetry-from", "poetry-from/pysrc/layout_poetry/core.py")),
         "Poetry の packages の from (= pysrc)。__init__ の再エクスポートを経由する"),
    case("LAY-005", C + "roots.py", "str(counter.bump())", "bump", "call",
         resolved(method("layout_pdm.core.PdmCounter.bump", "layout-pdm-pkgdir", "pdm-pkgdir/source/layout_pdm/core.py")),
         "pdm-backend の package-dir (= source)"),
    case("LAY-006", C + "roots.py", 'flit_tool("z")', "flit_tool", "call",
         resolved(method("layout_flit.flit_tool", "layout-flit-flat", "flit-flat/layout_flit/__init__.py")),
         "flit はモジュールのあるディレクトリ (ユニット直下) が import ルート"),
    case("LAY-007", C + "roots.py", "str(pc_tool(1))", "pc_tool", "call",
         resolved(method("layout_pc.pc_tool", "layout-poetry-central", "poetry-central/src/layout_pc/__init__.py")),
         "旧式 [tool.poetry] の packages from src"),
    case("LAY-008", C + "roots.py", "str(hc_tool(2))", "hc_tool", "call",
         resolved(method("layout_hatch_central.hc_tool", "layout-hatch-central",
                         "hatch-central/src/layout_hatch_central/__init__.py")),
         "ファイル選択の設定がない hatchling。プロジェクト名と同じパッケージが src にある"),
    case("LAY-009", C + "roots.py", "flat_tool(3),", "flat_tool", "call",
         resolved(method("layout_flat.flat_tool", "layout-cfg-flat", "cfg-flat/layout_flat/__init__.py")),
         "setup.cfg の平置きパッケージ (import フック方式の編集可能インストールでもソースから解決する)"),
    case("LAY-010", C + "roots.py", "exact_tool(4),", "exact_tool", "call",
         resolved(method("layout_exact.exact_tool", "layout-hatch-exact", "hatch-exact/src/layout_exact/__init__.py")),
         "dev-mode-exact の hatchling ユニット。宣言どおり src から解決する"),
    case("LAY-011", C + "roots.py", "pth_tool(5),", "pth_tool", "call",
         resolved(method("layout_pthlib.pth_tool", "layout-pth-lib", "pth-lib/src/layout_pthlib/__init__.py")),
         "uv_build の module-name で別名のモジュール"),
    case("LAY-012", C + "roots.py", "from layout_cfg.tools import CfgFormatter, cfg_tool", "tools", "import",
         resolved(module("layout_cfg.tools", "layout-cfg-pkgdir", CFG)),
         "FileImports: 偽物の _decoy/shadow/layout_cfg/tools.py ではなく lib の方"),
    case("LAY-013", C + "roots.py", "from layout_poetry import poetry_tool", "layout_poetry", "import",
         resolved(module("layout_poetry", "layout-poetry-from", "poetry-from/pysrc/layout_poetry/__init__.py")),
         "パッケージの import は __init__.py に着く"),
    case("WS-002", C + "roots.py", "alpha_report([4, 5])", "alpha_report", "call",
         resolved(method("ws_alpha.main.alpha_report", "ws-alpha", "uv-ws/packages/ws-alpha/src/ws_alpha/main.py")),
         "ワークスペース外のユニットからメンバーを名前で依存する"),
    case("NS-001", C + "shared.py", "str(one(3))", "one", "call",
         resolved(method("layoutns.one.api.one", "layout-ns-one", "ns-one/src/layoutns/one/api.py")),
         "PEP 420 名前空間 layoutns を二つの配布物が分けて持つ。名前空間ディレクトリは衝突しない"),
    case("NS-002", C + "shared.py", "str(two_api.two(3))", "two", "call",
         resolved(method("layoutns.two.api.two", "layout-ns-two", "ns-two/src/layoutns/two/api.py")),
         "もう一方の配布物のポーション"),
    case("NS-003", C + "shared.py", "import layoutns.two.api as two_api", "api", "import",
         resolved(module("layoutns.two.api", "layout-ns-two", "ns-two/src/layoutns/two/api.py")),
         "名前空間をまたぐ import の site"),
    case("DUP-001", C + "shared.py", "fmt(9)", "fmt", "call",
         ambiguous(DUP_A, DUP_B),
         "G5: 通常パッケージ sharedfmt を二つのユニットが持ち、両方に依存する。どちらが読まれるかはパス順"),
    case("DUP-002", C + "shared.py", "from sharedfmt import fmt", "sharedfmt", "import",
         ambiguous(module("sharedfmt", "layout-dup-a", "dup-a/src/sharedfmt/__init__.py"),
                   module("sharedfmt", "layout-dup-b", "dup-b/src/sharedfmt/__init__.py")),
         "重複したモジュールパスの import も曖昧"),
    case("STRAY-001", C + "shared.py", "stray_value()]", "stray_value", "call",
         resolved(method("straypkg.core.stray_value", "layout-stray-src", "stray-src/src/straypkg/core.py")),
         "src の隣にある迷子ディレクトリ straypkg は import ルートではない。pyright の root 優先に注意"),
    case("STRAY-002", C + "shared.py", "from straypkg.core import stray_value", "core", "import",
         resolved(module("straypkg.core", "layout-stray-src", "stray-src/src/straypkg/core.py")),
         "FileImports も src 側"),
    case("REL-001", C + "nested/deep.py", "return depth.label(len(all_roots()))", "all_roots", "call",
         resolved(method("layout_consumer.roots.all_roots", "layout-consumer", C + "roots.py")),
         "二段の相対 import (from ..roots)"),
    case("REL-002", C + "nested/deep.py", "return depth.label(len(all_roots()))", "label", "call",
         resolved(method("layout_consumer.nested.depth.label", "layout-consumer", C + "nested/depth.py")),
         "from . import depth のモジュール属性"),
    case("REL-003", C + "nested/deep.py", "from . import depth", "depth", "import",
         resolved(module("layout_consumer.nested.depth", "layout-consumer", C + "nested/depth.py")),
         "モジュール名のない from . import の site は名前ごとに置く"),
    case("SCR-001", "consumer/scripts/report.py", "print(summarize(all_roots()))", "summarize", "call",
         resolved(method("report_helpers.summarize", "layout-consumer", "consumer/scripts/report_helpers.py")),
         "スクリプトのディレクトリが sys.path[0]。隣の report_helpers を読む", entry="consumer-report"),
    case("SCR-002", "consumer/scripts/report.py", "print(summarize(all_roots()))", "all_roots", "call",
         resolved(method("layout_consumer.roots.all_roots", "layout-consumer", C + "roots.py")),
         "import ルートの外のスクリプトから自ユニットのパッケージを使う", entry="consumer-report"),
    case("SCR-003", "consumer/tests/test_smoke.py", "assert len(shared_lines()) == 4", "shared_lines", "call",
         resolved(method("layout_consumer.shared.shared_lines", "layout-consumer", C + "shared.py")),
         "tests/ のファイル (origin test) からの呼び出し", entry="consumer-smoke"),
    case("CLS-001", C + "classify.py", "data = tomllib.loads('clinic = \"いりょう\"')", "loads", "call",
         external("stdlib"), "3.11 以降の標準ライブラリ tomllib"),
    case("CLS-002", C + "classify.py", 'text = six.ensure_text(b"layout")', "ensure_text", "call",
         external("six"), "宣言した第三者パッケージ。スタブは typeshed の stubs/six"),
    case("CLS-003", C + "classify.py", "names = sorted(data)", "sorted", "call",
         plain("builtin"), "組み込み関数"),
    case("LAY-014", C + "roots.py", "CfgFormatter().render(2)", "CfgFormatter", "call",
         resolved(klass("layout_cfg.tools.CfgFormatter", "layout-cfg-pkgdir", CFG)),
         "__init__ を持たないクラスの呼び出しはクラスそのもの (R1)"),
    case("LAY-015", C + "roots.py", "counter = PdmCounter()", "PdmCounter", "call",
         resolved(method("layout_pdm.core.PdmCounter.__init__", "layout-pdm-pkgdir",
                         "pdm-pkgdir/source/layout_pdm/core.py")),
         "別の import ルートのクラスの __init__ (R1)"),
    case("PKG-001", C + "__main__.py", "sys.exit(main(sys.argv[1:]))", "main", "call",
         resolved(method("layout_consumer.app.main", "layout-consumer", C + "app.py")),
         "python -m layout_consumer の入口 __main__.py"),
    case("PKG-002", C + "app.py", "for line in roots.all_roots()", "all_roots", "call",
         resolved(method("layout_consumer.roots.all_roots", "layout-consumer", C + "roots.py")),
         "from パッケージ import モジュール で束縛したモジュール属性の呼び出し"),
    case("CLS-005", C + "app.py", "args = parser.parse_args(argv)", "parse_args", "call",
         external("stdlib"), "標準ライブラリ argparse のメソッド"),
]
DECL_PINS += [
    {"fq": "layout_consumer.app.main", "kind": "method", "file": C + "app.py"},
    {"fq": "layout_consumer.__main__.<module>", "kind": "method", "file": C + "__main__.py"},
    {"fq": "_decoy.shadow.layout_cfg.tools.cfg_tool", "kind": "method", "file": "_decoy/shadow/layout_cfg/tools.py"},
]

# ── environment layouts ───────────────────────────────────────────────────────
CASES += [
    case("ENV-001", "conda-named/src/layout_conda/core.py", "return conda_tool(5)", "conda_tool", "call",
         resolved(method("layout_conda.core.conda_tool", "conda-named", "conda-named/src/layout_conda/core.py")),
         "environment.yml だけのユニット。名前はディレクトリ名", entry="conda-run"),
    case("ENV-002", "pixi-local/src/layout_pixi/core.py", "return pixi_tool(6)", "pixi_tool", "call",
         resolved(method("layout_pixi.core.pixi_tool", "pixi-local", "pixi-local/src/layout_pixi/core.py")),
         "pixi.toml のユニット", entry="pixi-run"),
    case("ENV-003", "pdm-pep582/layout_582/core.py", "return pep582_tool(7)", "pep582_tool", "call",
         resolved(method("layout_582.core.pep582_tool", "layout-pdm-pep582", "pdm-pep582/layout_582/core.py")),
         "PDM の PEP 582 モード (distribution = false) のユニット", entry="pep582-run"),
    case("ENV-004", "editables-app/src/layout_editables/main.py", "return [flat_tool(1), exact_tool(2), pth_tool(3)]",
         "flat_tool", "call",
         resolved(method("layout_flat.flat_tool", "layout-cfg-flat", "cfg-flat/layout_flat/__init__.py")),
         "requirements の -e パス依存。環境の MAPPING を実行せずソースから解決する", entry="editables-run"),
    case("ENV-005", "editables-app/src/layout_editables/main.py", "return [flat_tool(1), exact_tool(2), pth_tool(3)]",
         "exact_tool", "call",
         resolved(method("layout_exact.exact_tool", "layout-hatch-exact", "hatch-exact/src/layout_exact/__init__.py")),
         "map_module 方式の編集可能インストールの元", entry="editables-run"),
    case("ENV-006", "editables-app/src/layout_editables/main.py", "return [flat_tool(1), exact_tool(2), pth_tool(3)]",
         "pth_tool", "call",
         resolved(method("layout_pthlib.pth_tool", "layout-pth-lib", "pth-lib/src/layout_pthlib/__init__.py")),
         ".pth パス行方式の編集可能インストールの元", entry="editables-run"),
    case("ENV-007", "pipenv-central/layout_pipenv/tasks.py", 'print(pipenv_task(b" pipenv "))', "pipenv_task",
         "call",
         resolved(method("layout_pipenv.tasks.pipenv_task", "pipenv-central", "pipenv-central/layout_pipenv/tasks.py")),
         "Pipfile だけのユニット。平置きパッケージがユニット直下にある", entry="pipenv-task"),
    case("CLS-004", "pipenv-central/layout_pipenv/tasks.py", "return six.ensure_str(raw).strip()", "ensure_str",
         "call", external("six"), "Pipfile で宣言した第三者パッケージ", entry="pipenv-task"),
]
