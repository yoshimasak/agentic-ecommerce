import os

from graph_generator.py_classify import (NO_POSITION, ClassifyContext, DeclIndex, classify,
                                         normalize_locations)
from graph_generator.py_model import Dist, Env
from tests.decl_builders import file_record, klass, member, module_class

FEE = "src/iryo/billing/fee.py"
FEE_SRC = (
    "class FeeCalculator:\n"
    "    def calculate(self, a):\n"
    "        return a\n"
    "def redo():\n"
    "    pass\n"
    "def redo():\n"
    "    pass\n"
)
STUB = "class FeeCalculator:\n    def calculate(self, a: int) -> int: ...\n"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _setup(tmp_path):
    repo = tmp_path / "repo"
    ts = tmp_path / "typeshed" / "stdlib"
    sp = tmp_path / "env" / "site-packages"
    base = tmp_path / "base"
    paths = {
        "fee": _write(repo / FEE, FEE_SRC),
        "fee_pyi": _write(repo / "src" / "iryo" / "billing" / "fee.pyi", STUB),
        "lone_pyi": _write(repo / "src" / "iryo" / "billing" / "lone.pyi", "def f() -> int: ...\n"),
        "init": _write(repo / "src" / "iryo" / "billing" / "__init__.py", "def setup():\n    pass\n"),
        "init_pyi": _write(repo / "src" / "iryo" / "billing" / "__init__.pyi",
                           "def setup() -> None: ...\n"),
        "copy": _write(sp / "iryo" / "billing" / "fee.py", FEE_SRC),
        "copy_new": _write(sp / "iryo" / "billing" / "newer.py", "def added():\n    pass\n"),
        "functools": _write(ts / "functools.pyi",
                            "@overload\ndef lru_cache(maxsize: int) -> int: ...\n"
                            "@overload\ndef lru_cache(maxsize: None) -> int: ...\n"),
        "posixpath": _write(ts / "posixpath.pyi", "def join(a, *p): ...\n"),
        "ntpath": _write(ts / "ntpath.pyi", "def join(a, *p): ...\n"),
        "posix_src": _write(base / "posixpath.py", "def join(a, *p):\n    return a\n"),
    }
    _write(repo / "src" / "iryo" / "billing" / "newer.py", "def other():\n    pass\n")
    calc = member("FeeCalculator.calculate", start=2, end=3, ranges=[[2, 8, 2, 17]])
    redo = member("redo", kind="function", start=6, end=7, definitions=2,
                  ranges=[[4, 4, 4, 8], [6, 4, 6, 8]])
    other = member("other", kind="function", start=1, end=2, ranges=[[1, 4, 1, 9]])
    setup = member("setup", kind="function", start=1, end=2, ranges=[[1, 4, 1, 9]])
    entities = {
        FEE: file_record("iryo.billing.fee", "iryo-billing", [
            module_class(7, [redo]),
            klass("FeeCalculator", start=1, end=3, name_ranges=[[1, 6, 1, 19]], members=[calc])]),
        "src/iryo/billing/newer.py": file_record("iryo.billing.newer", "iryo-billing",
                                                 [module_class(2, [other])]),
        "src/iryo/billing/__init__.py": file_record("iryo.billing", "iryo-billing",
                                                    [module_class(2, [setup])]),
    }
    wheel = (repo / "_wheels" / "iryo_billing-0.1-py3-none-any.whl").as_uri()
    ctx = ClassifyContext(
        repo="iryo", repo_root=str(repo),
        scanned=frozenset({FEE, "src/iryo/billing/newer.py", "src/iryo/billing/__init__.py"}),
        typeshed=str(tmp_path / "typeshed"),
        env=Env(str(tmp_path / "env"), "venv", "unit-venv", "3.12", site_packages=(str(sp),)),
        dists=[Dist("iryo-billing", "iryo-billing",
                    frozenset({paths["copy"], paths["copy_new"]}),
                    direct_url={"url": wheel, "archive_info": {}})],
        base_stdlib_dirs=(str(base),), peer_roots={}, unit_keys=frozenset({"iryo-billing"}),
        unit_import_roots={"iryo-billing": (str(repo / "src"),)})
    return ctx, DeclIndex.from_entities(entities, root=str(repo)), paths


def test_folds_merged_definitions_and_keeps_distinct_targets(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    redo_a, redo_b = (p["fee"], 3, 4, 3, 8), (p["fee"], 5, 4, 5, 8)
    calc = (p["fee"], 1, 8, 1, 17)
    assert normalize_locations([redo_a, redo_b], decls, ctx) == [redo_a]
    assert normalize_locations([redo_a, calc], decls, ctx) == [redo_a, calc]


def test_folds_overloads_and_os_path_twins(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    first, second = (p["functools"], 1, 4, 1, 13), (p["functools"], 3, 4, 3, 13)
    assert normalize_locations([first, second], decls, ctx) == [first]
    posix, nt = (p["posixpath"], 0, 4, 0, 8), (p["ntpath"], 0, 4, 0, 8)
    assert normalize_locations([posix, nt], decls, ctx) == [posix]


def test_stub_and_source_pairs_fold(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    stub, src = (p["posixpath"], 0, 4, 0, 8), (p["posix_src"], 0, 4, 0, 8)
    assert normalize_locations([src, stub], decls, ctx) == [stub]
    in_repo = (p["fee"], 1, 8, 1, 17)
    in_repo_stub = (p["fee_pyi"], 1, 8, 1, 17)
    assert normalize_locations([in_repo_stub, in_repo], decls, ctx) == [in_repo]
    assert normalize_locations([in_repo_stub], decls, ctx) == [in_repo]
    package_stub = (p["init_pyi"], 0, 4, 0, 9)
    assert normalize_locations([package_stub], decls, ctx) == [
        (os.path.realpath(p["init"]), 0, 4, 0, 9)]


def test_lone_in_repo_stub_stays_and_classifies_stub_only(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    loc = (p["lone_pyi"], 0, 4, 0, 5)
    assert normalize_locations([loc], decls, ctx) == [loc]
    assert classify(loc, ctx).kind == "stub-only"


def test_site_packages_copy_maps_to_the_source_node(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    mapped = normalize_locations([(p["copy"], 1, 8, 1, 17)], decls, ctx)
    assert mapped == [(os.path.realpath(p["fee"]), 1, 8, 1, 17)]
    c = classify(mapped[0], ctx)
    assert decls.at(c.relpath, c.line0, c.col0).qualname == "FeeCalculator.calculate"
    module = normalize_locations([(p["copy"], 0, 0, 0, 0)], decls, ctx)
    assert module == [(os.path.realpath(p["fee"]), 0, 0, 0, 0)]


def test_copy_without_a_matching_qualname_is_never_guessed(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    loc = (p["copy_new"], 0, 4, 0, 9)
    assert normalize_locations([loc], decls, ctx) == [loc]
    c = classify(loc, ctx)
    assert (c.kind, c.relpath, c.line0) == ("in-repo", "src/iryo/billing/newer.py", NO_POSITION)
    assert decls.at(c.relpath, c.line0, c.col0) is None


def test_realpath_dedupes_and_a_file_start_variable_is_not_the_module(tmp_path):
    ctx, decls, p = _setup(tmp_path)
    os.symlink(tmp_path / "repo", tmp_path / "alias")
    via_alias = (str(tmp_path / "alias" / FEE), 1, 8, 1, 17)
    assert normalize_locations([via_alias, (p["fee"], 1, 8, 1, 17)], decls, ctx) == [
        (os.path.realpath(p["fee"]), 1, 8, 1, 17)]
    module, variable = (p["fee"], 0, 0, 0, 0), (p["fee"], 0, 0, 0, 5)
    assert normalize_locations([module, variable], decls, ctx) == [module, variable]
