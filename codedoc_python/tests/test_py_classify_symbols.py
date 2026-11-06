import pytest

from graph_generator.py_classify import (ClassifyContext, classified_symbol, classify,
                                         external_fq, external_symbol, module_of_path)
from graph_generator.py_model import Dist, Env

TYPING = (
    "import sys\n"
    "Protocol: _SpecialForm\n"
    "if sys.version_info >= (3, 11):\n"
    "    Generic: type[_Generic]\n"
    "    def final(f: _T) -> _T: ...\n"
    "class Mapping(Collection[_KT]):\n"
    "    flag: bool\n"
    "    def get(self, key): ...\n"
    "def helper():\n"
    "    local = 1\n"
    "IOError = OSError\n"
)
BUILTINS = (
    "class property:\n"
    "    def getter(self, fget): ...\n"
    "    def setter(self, fset): ...\n"
)


@pytest.fixture
def ts(tmp_path):
    std = tmp_path / "typeshed" / "stdlib"
    std.mkdir(parents=True)
    (std / "typing.pyi").write_text(TYPING, encoding="utf-8")
    (std / "builtins.pyi").write_text(BUILTINS, encoding="utf-8")
    return std


@pytest.mark.parametrize("line0,col0,expected", [
    (1, 0, ("typing", "Protocol")),
    (3, 4, ("typing", "Generic")),
    (4, 8, ("typing", "final")),
    (5, 6, ("typing", "Mapping")),
    (7, 8, ("typing", "Mapping.get")),
    (10, 0, ("typing", "IOError")),
    (0, 0, ("typing", "")),
    (6, 4, None),
    (9, 4, None),
    (2, 0, None),
])
def test_external_symbol_names_defs_classes_and_module_variables(ts, line0, col0, expected):
    assert external_symbol(str(ts / "typing.pyi"), str(ts), line0, col0) == expected


def test_external_symbol_reads_nested_defs(ts):
    assert external_symbol(str(ts / "builtins.pyi"), str(ts), 2, 8) == (
        "builtins", "property.setter")


@pytest.mark.parametrize("rel,expected", [
    ("pkg/mod.py", "pkg.mod"),
    ("pkg/__init__.pyi", "pkg"),
    ("yaml-stubs/__init__.pyi", "yaml"),
    ("os/path.pyi", "os.path"),
    ("builtins.pyi", "builtins"),
    ("_speedups.cpython-312-x86_64-linux-gnu.so", None),
    ("__init__.py", None),
])
def test_module_of_path(tmp_path, rel, expected):
    assert module_of_path(str(tmp_path / rel), str(tmp_path)) == expected


def test_module_of_path_outside_root(tmp_path):
    assert module_of_path(str(tmp_path / "a.py"), str(tmp_path / "root")) is None


def test_classified_symbol_picks_the_root_per_row(tmp_path, ts):
    stubs = tmp_path / "typeshed" / "stubs" / "PyYAML" / "yaml"
    stubs.mkdir(parents=True)
    (stubs / "__init__.pyi").write_text("def safe_load(stream): ...\n", encoding="utf-8")
    sp = tmp_path / "env" / "site-packages"
    (sp / "requests").mkdir(parents=True)
    (sp / "requests" / "api.py").write_text("def get(url):\n    pass\n", encoding="utf-8")
    peer = tmp_path / "peer" / "src" / "shared"
    peer.mkdir(parents=True)
    (peer / "util.py").write_text("class Tool:\n    pass\n", encoding="utf-8")
    ctx = ClassifyContext(
        repo="r", repo_root=str(tmp_path / "repo"), scanned=frozenset(),
        typeshed=str(tmp_path / "typeshed"),
        env=Env(str(tmp_path / "env"), "venv", "unit-venv", "3.12", site_packages=(str(sp),)),
        dists=[Dist("requests", "requests", frozenset({str(sp / "requests" / "api.py")}))],
        base_stdlib_dirs=(), peer_roots={str(tmp_path / "peer" / "src"): ("shared", "s")},
        unit_keys=frozenset(), unit_import_roots={})
    cases = [
        ((str(ts / "builtins.pyi"), 2, 8, 2, 14), "builtins.property.setter"),
        ((str(ts / "typing.pyi"), 3, 4, 3, 27), "typing.Generic"),
        ((str(stubs / "__init__.pyi"), 0, 4, 0, 13), "yaml.safe_load"),
        ((str(sp / "requests" / "api.py"), 0, 4, 0, 7), "requests.api.get"),
        ((str(peer / "util.py"), 0, 6, 0, 10), "shared.util.Tool"),
    ]
    for loc, expected in cases:
        assert external_fq(classify(loc, ctx), ctx) == expected
    assert classified_symbol(classify((str(peer / "util.py"), 0, 6, 0, 10), ctx), ctx) == (
        "shared.util", "Tool")
    assert external_fq(classify((str(tmp_path / "repo" / "a.py"), 0, 0, 0, 0), ctx), ctx) is None


def test_external_symbol_rereads_a_changed_file(tmp_path):
    f = tmp_path / "pkg" / "mod.py"
    f.parent.mkdir()
    f.write_text("def old():\n    pass\n", encoding="utf-8")
    assert external_symbol(str(f), str(tmp_path), 0, 4) == ("pkg.mod", "old")
    f.write_text("def renamed():\n    pass\n", encoding="utf-8")
    assert external_symbol(str(f), str(tmp_path), 0, 4) == ("pkg.mod", "renamed")
