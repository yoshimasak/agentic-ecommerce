"""local_names over every binding form, class defines/assigned/instance_attrs, module bindings (spec §4.1)."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())


def _parse(src: str, relpath: str = "pkg/sub/mod.py", module: str | None = "pkg.sub.mod") -> dict:
    return parse_entities(relpath, src, module=module, unit="pkg", origin="package",
                          filters=NO_FILTERS)


def _members(rec: dict) -> dict[str, dict]:
    return {m["qualname"]: m for c in rec["classes"] for m in c["members"]}


LOCALS = '''def f(a, *rest, **kw):
    b = 1
    c += 1
    d: int = 2
    e: str
    for i, (j, k) in pairs():
        pass
    with open(p) as (fh, fh2):
        pass
    try:
        pass
    except ValueError as err:
        pass
    if (w := compute()):
        pass
    del gone
    import os.path
    from x import y as z
    def nested():
        nonlocal b
    class K:
        attr = 1
    global G
    squares = [n * n for n in range(3)]
    match cmd:
        case Point(x=px) | [px, *more]:
            pass
        case {"k": val, **others} if val:
            pass
        case Color.RED | str() as label:
            pass
    type Alias = list[int]
    type Pair[T] = tuple[T, T]
'''


def test_local_names_cover_every_binding_form():
    members = _members(_parse(LOCALS))
    assert members["f"]["local_names"] == [
        "a", "rest", "kw", "b", "c", "d", "e", "i", "j", "k", "fh", "fh2", "err", "w", "gone",
        "os", "z", "nested", "K", "G", "squares", "n", "px", "more", "val", "others", "label",
        "Alias", "Pair"]
    assert members["f.<locals>.nested"]["local_names"] == ["b"]


def test_lambda_local_names_are_its_params_and_walrus_targets():
    members = _members(_parse("g = lambda p, *q: (r := p)\n"))
    assert members["<lambda@1>"]["local_names"] == ["p", "q", "r"]


MONEY = '''class Money:
    currency = "JPY"
    rate: float

    def __add__(self, other):
        return self

    __radd__ = __add__

    def __eq__(self, other):
        return True

    __eq__ = total_ordering_helper(__eq__)
    import decimal
    for code in ("a", "b"):
        pass

    @property
    def amount(self):
        return 1

    class Meta:
        pass
'''


def test_class_defines_and_assigned():
    cls = next(c for c in _parse(MONEY)["classes"] if c["qualname"] == "Money")
    assert cls["defines"] == ["currency", "__add__", "__radd__", "__eq__", "decimal", "code",
                              "amount", "Meta"]
    assert cls["assigned"] == ["currency", "__radd__", "__eq__", "decimal", "code"]
    assert cls["instance_attrs"] == ["rate"]


@pytest.mark.parametrize("src, qualname, expected", [
    ("@dataclass\nclass Point:\n    x: int\n    y: int = 0\n    tags: ClassVar[list]\n",
     "Point", ["x", "tags"]),
    ("class Fee:\n    def __init__(self, rate):\n        self.rate = rate\n"
     "        self.total: int = 0\n        self.note: str\n        self.count += 1\n"
     "        self.a, (self.b, _) = pair\n        for self.i in range(3):\n            pass\n"
     "        with ctx() as self.h:\n            pass\n        other.x = 1\n        del self.gone\n",
     "Fee", ["rate", "total", "note", "count", "a", "b", "i", "h"]),
    ("class Fee:\n    def setup(this):\n        this.rate = 1\n", "Fee", ["rate"]),
    ("class Fee:\n    @staticmethod\n    def make(self):\n        self.rate = 1\n", "Fee", []),
    ("class Fee:\n    @classmethod\n    def make(cls):\n        cls.rate = 1\n", "Fee", ["rate"]),
    ("class Fee:\n    def run(self):\n        def inner():\n            self.later = 1\n"
     "        def shadow(self):\n            self.not_mine = 1\n        return inner\n",
     "Fee", ["later"]),
    ("class Fee:\n    def run(self):\n        class Inner:\n            def go(self):\n"
     "                self.own = 1\n            self.outer = 2\n",
     "Fee", ["outer"]),
    ("class Fee:\n    def run(self):\n        class Inner:\n            def go(self):\n"
     "                self.own = 1\n", "Fee.run.<locals>.Inner", ["own"]),
    ("def free(self):\n    self.x = 1\n\n\nclass Fee:\n    f = lambda self: self\n", "Fee", []),
])
def test_instance_attrs(src, qualname, expected):
    cls = next(c for c in _parse(src)["classes"] if c["qualname"] == qualname)
    assert cls["instance_attrs"] == expected


MODULE = '''import os.path
import numpy as np
from .core import helper
from ..pkg import tools as t
from . import sibling
from .speedups import *
try:
    from ._cext import escape
except ImportError:
    def escape(s):
        return s
if sys.platform == "win32":
    home = win_home
elif sys.version_info >= (3, 11):
    home = new_home
else:
    home = posix_home
if TYPE_CHECKING:
    from typing import Sequence
for name in names:
    LAST = name
with ctx() as handle:
    pass


class Fee:
    pass


def helper2():
    global G
    G = 1


(cached := 1)
del os
x: int
'''


def _b(kind, line, col, condition=None, block_id=None, from_module=None, module=None,
       imported=None, star=False):
    return {"kind": kind, "line": line, "col": col, "condition": condition, "block_id": block_id,
            "from_module": from_module, "module": module, "imported": imported, "star": star}


def test_module_bindings():
    rec = _parse(MODULE)
    assert rec["bindings"] == {
        "os": [_b("import", 1, 7, module="os")],
        "np": [_b("import", 2, 16, module="numpy")],
        "helper": [_b("import", 3, 18, from_module="pkg.sub.core", imported="helper")],
        "t": [_b("import", 4, 27, from_module="pkg.pkg", imported="tools")],
        "sibling": [_b("import", 5, 14, from_module="pkg.sub", imported="sibling")],
        "*": [_b("star_import", 6, 22, from_module="pkg.sub.speedups", star=True)],
        "escape": [_b("import", 8, 23, block_id="try@7", from_module="pkg.sub._cext",
                      imported="escape"),
                   _b("def", 10, 8, block_id="except@7:0")],
        "home": [_b("assign", 13, 4, 'sys.platform == "win32"', "if@12:0"),
                 _b("assign", 15, 4, 'not (sys.platform == "win32") and (sys.version_info >= (3, 11))',
                    "if@12:1"),
                 _b("assign", 17, 4,
                    'not (sys.platform == "win32") and not (sys.version_info >= (3, 11))',
                    "if@12:else")],
        "Sequence": [_b("import", 19, 23, "TYPE_CHECKING", "if@18:0", from_module="typing",
                        imported="Sequence")],
        "name": [_b("assign", 20, 4, block_id="for@20")],
        "LAST": [_b("assign", 21, 4, block_id="for@20")],
        "handle": [_b("assign", 22, 14, block_id="with@22")],
        "Fee": [_b("class", 26, 6)],
        "helper2": [_b("def", 30, 4)],
        "cached": [_b("assign", 35, 1)],
    }
    assert rec["classes"][0]["defines"] == [
        "os", "np", "helper", "t", "sibling", "escape", "home", "Sequence", "name", "LAST",
        "handle", "Fee", "helper2", "cached"]


def test_nested_if_conditions_are_joined():
    rec = _parse("if A:\n    if B:\n        x = 1\n    else:\n        x = 2\n")
    assert [(b["condition"], b["block_id"]) for b in rec["bindings"]["x"]] == [
        ("(A) and (B)", "if@2:0"), ("(A) and (not (B))", "if@2:else")]


def test_conditions_are_null_inside_try_and_loops():
    rec = _parse("try:\n    if A:\n        x = 1\nexcept E:\n    pass\nwhile B:\n    y = 1\n")
    assert [(b["condition"], b["block_id"]) for b in rec["bindings"]["x"]] == [(None, "if@2:0")]
    assert [(b["condition"], b["block_id"]) for b in rec["bindings"]["y"]] == [(None, "while@6")]


def test_unresolvable_relative_imports_have_no_from_module():
    rec = _parse("from .core import a\nfrom .... import b\n", relpath="run.py", module=None)
    assert rec["bindings"]["a"][0]["from_module"] is None
    assert rec["bindings"]["b"][0]["from_module"] is None
    assert rec["bindings"]["a"][0]["imported"] == "a"


def test_package_init_resolves_relative_imports_inside_itself():
    rec = _parse("from .core import a\nfrom .. import b\n", relpath="pkg/sub/__init__.py",
                 module="pkg.sub")
    assert rec["bindings"]["a"][0]["from_module"] == "pkg.sub.core"
    assert rec["bindings"]["b"][0]["from_module"] == "pkg"


def test_misparsed_type_statement_binds_nothing():
    rec = _parse("type(mock)._sig = checksig\n")
    assert rec["classes"][0]["members"][0]["local_names"] == []
    assert rec["bindings"] == {}


def test_global_and_nonlocal_in_a_class_body_bind_outside_the_class():
    rec = _parse("fn = a\n\n\nclass K:\n    global fn\n    fn = b\n    own = 1\n\n\n"
                 "def f():\n    x = 1\n\n    class L:\n        nonlocal x\n        x = 2\n")
    classes = {c["qualname"]: c for c in rec["classes"]}
    assert (classes["K"]["defines"], classes["K"]["assigned"]) == (["own"], ["own"])
    assert classes["f.<locals>.L"]["defines"] == []
    assert [(b["kind"], b["line"]) for b in rec["bindings"]["fn"]] == [("assign", 1), ("assign", 6)]
    assert _members(rec)["f"]["local_names"] == ["x", "L"]


def test_global_at_module_level_is_harmless():
    rec = _parse("global counter\ncounter = 1\n")
    assert rec["classes"][0]["members"][0]["local_names"] == ["counter"]
