"""imports[] with context/condition/block_id, exports and attribute_names (spec §4.1)."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())


def _parse(src: str) -> dict:
    return parse_entities("pkg/sub/mod.py", src, module="pkg.sub.mod", unit="pkg",
                          origin="package", filters=NO_FILTERS)


IMPORTS = '''import os.path, numpy as np
from ..pkg.mod import x as y, z
from . import (local_mod,
               other as o)
from .m import *
from __future__ import annotations
try:
    import ujson as json
except ImportError:
    import json
if TYPE_CHECKING:
    from typing import Sequence
elif sys.platform == "win32":
    import winreg
for plugin in plugins:
    import importlib
with ctx():
    import contextlib


def f():
    import inspect


class C:
    import decimal
'''


def _imp(kind, module, level, names, line, col, context="top", condition=None, block_id=None,
         raw=None, type_checking=False):
    return {"kind": kind, "module": module, "raw": module if raw is None else raw, "level": level,
            "names": [{"name": n, "alias": a, "line": nl, "col": nc} for n, a, nl, nc in names],
            "line": line, "col": col, "context": context, "condition": condition,
            "block_id": block_id, "type_checking": type_checking}


def test_import_records():
    assert _parse(IMPORTS)["imports"] == [
        _imp("import", "os.path", 0, [("os.path", None, 1, 10)], 1, 0),
        _imp("import", "numpy", 0, [("numpy", "np", 1, 16)], 1, 0),
        _imp("from", "pkg.pkg.mod", 2, [("x", "y", 2, 22), ("z", None, 2, 30)], 2, 0,
             raw="..pkg.mod"),
        _imp("from", "pkg.sub", 1, [("local_mod", None, 3, 15), ("other", "o", 4, 15)], 3, 0,
             raw="."),
        _imp("from", "pkg.sub.m", 1, [("*", None, 5, 15)], 5, 0, raw=".m"),
        _imp("from", "__future__", 0, [("annotations", None, 6, 23)], 6, 0),
        _imp("import", "ujson", 0, [("ujson", "json", 8, 11)], 8, 4, "try", None, "try@7"),
        _imp("import", "json", 0, [("json", None, 10, 11)], 10, 4, "try", None, "except@7:0"),
        _imp("from", "typing", 0, [("Sequence", None, 12, 23)], 12, 4, "type_checking",
             "TYPE_CHECKING", "if@11:0", type_checking=True),
        _imp("import", "winreg", 0, [("winreg", None, 14, 11)], 14, 4, "if",
             'not (TYPE_CHECKING) and (sys.platform == "win32")', "if@11:1"),
        _imp("import", "importlib", 0, [("importlib", None, 16, 11)], 16, 4, "loop", None, "for@15"),
        _imp("import", "contextlib", 0, [("contextlib", None, 18, 11)], 18, 4, "with", None,
             "with@17"),
        _imp("import", "inspect", 0, [("inspect", None, 22, 11)], 22, 4, "function"),
        _imp("import", "decimal", 0, [("decimal", None, 26, 11)], 26, 4),
    ]


def test_type_checking_wins_over_inner_blocks():
    rec = _parse("if typing.TYPE_CHECKING:\n    try:\n        import a\n    except ImportError:\n"
                 "        pass\n")
    assert [(i["context"], i["block_id"], i["type_checking"]) for i in rec["imports"]] == [
        ("type_checking", "try@2", True)]


def test_type_checking_only_branches():
    src = ("if X:\n    import a\nelif TYPE_CHECKING:\n    import b\n"
           "if not TYPE_CHECKING:\n    import c\nelif Y:\n    import d\nelse:\n    import e\n"
           "def f():\n    if TYPE_CHECKING:\n        import g\n    import h\n"
           "if TYPE_CHECKING:\n    def k():\n        import i\n    class C:\n        import j\n")
    assert [(i["module"], i["context"], i["type_checking"]) for i in _parse(src)["imports"]] == [
        ("a", "if", False), ("b", "type_checking", True), ("c", "if", False),
        ("d", "type_checking", True), ("e", "type_checking", True), ("g", "function", True),
        ("h", "function", False), ("i", "function", True), ("j", "type_checking", True)]


@pytest.mark.parametrize("src, expected, exact", [
    ('__all__ = ["A", "b"]\n', ["A", "b"], True),
    ('__all__ = ("A",)\n', ["A"], True),
    ('__all__ = ["A"]\n__all__ += ["B"]\n__all__.extend(["C"])\n__all__.append("D")\n',
     ["A", "B", "C", "D"], True),
    ('if X:\n    __all__ = ["a"]\nelse:\n    __all__ = ["b", "a"]\n', ["a", "b"], True),
    ('import core\n__all__ = core.__all__ + ["x"]\n', ["core"], False),
    ('__all__ = ["A"]\n__all__ += helper()\n', [], False),
    ('__all__ = []\n__all__.append(name)\n', [], False),
    ('__all__ = ["A"]\n__all__.extend(n for n in names)\n', [], False),
    ("for __all__ in groups:\n    pass\n", [], False),
    ('__all__ = ["\\udcff"]\n', [], False),
    ("import os\nfrom x import _private, Public\n\n\ndef helper():\n    pass\n\n\n"
     "def _hidden():\n    pass\n\n\nclass Fee:\n    pass\n\n\nVALUE = 1\n_cache = {}\n",
     ["os", "Public", "helper", "Fee", "VALUE"], True),
])
def test_exports(src, expected, exact):
    rec = _parse(src)
    assert (rec["exports"], rec["exports_exact"]) == (expected, exact)


def test_attribute_names_cover_attributes_and_dotted_names():
    src = ("self.repo.find(key)\nimport a.b.c\nfrom .pkg.mod import x\nobj.HANDLERS\n"
           "match v:\n    case Color.RED:\n        pass\n")
    assert _parse(src)["attribute_names"] == ["HANDLERS", "RED", "b", "c", "find", "mod", "pkg",
                                              "repo"]


def test_attribute_names_include_error_regions():
    assert "inside_error" in _parse("x = (a.inside_error\n")["attribute_names"]


GOLDEN = '''from iryo.kernel.logging import Logger


class Fee(Base):
    def total(self, a: int) -> int:
        return round(a)
'''


def test_complete_file_record():
    rec = parse_entities("libs/billing/src/iryo/billing/fee.py", GOLDEN, module="iryo.billing.fee",
                         unit="iryo-billing", origin="package", filters=NO_FILTERS)

    def site(kind, name, line, col, end_col, dotted, callee_shape=None, args_literal=()):
        return {"kind": kind, "name": name, "line": line, "col": col, "end_col": end_col,
                "dotted": dotted, "receiver": None, "receiver_pos": None, "receiver_shape": None,
                "operator": None, "operands": [], "args_literal": list(args_literal),
                "key_literal": None, "access": "load", "block_id": None, "class_body": None,
                "callee_shape": callee_shape, "result_called": False, "error_region": False}

    def member(name, qualname, kind, params, returns, ranges, start, end, sites, local_names):
        return {"name": name, "qualname": qualname, "member_kind": kind, "decorators": [],
                "is_async": False, "is_generator": False, "is_abstract": False, "overloads": 0,
                "params": params,
                "returns": returns, "name_ranges": ranges, "definitions": 1, "start_line": start,
                "end_line": end, "sites": sites, "local_names": local_names, "single_bindings": {}}

    assert rec == {
        "sha256": "", "module": "iryo.billing.fee", "unit": "iryo-billing", "origin": "package",
        "syntax_errors": [], "omitted_definitions": 0,
        "classes": [
            {"name": "<module>", "qualname": "<module>", "kind": "module", "class_decorators": [],
             "bases": [], "metaclass": None, "defines": ["Logger", "Fee"], "assigned": [],
             "instance_attrs": [], "name_ranges": [], "definitions": 1, "variants_differ": False,
             "start_line": 1, "end_line": 6,
             "members": [member("<module>", "<module>", "module_body", [], None, [], 1, 6,
                                [site("import", "logging", 1, 17, 24, "iryo.kernel.logging"),
                                 site("base", "Base", 4, 10, 14, "Base")],
                                ["Logger", "Fee"])]},
            {"name": "Fee", "qualname": "Fee", "kind": "class", "class_decorators": [],
             "bases": [{"text": "Base", "line": 4, "col": 10}], "metaclass": None,
             "defines": ["total"], "assigned": [], "instance_attrs": [],
             "name_ranges": [[4, 6, 4, 9]], "definitions": 1, "variants_differ": False,
             "start_line": 4, "end_line": 6,
             "members": [member("total", "Fee.total", "method",
                                [{"name": "self", "annotation": None, "has_default": False},
                                 {"name": "a", "annotation": "int", "has_default": False}],
                                "int", [[5, 8, 5, 13]], 5, 6,
                                [site("call", "round", 6, 15, 20, "round", "name", [None])],
                                ["self", "a"])]},
        ],
        "imports": [{"kind": "from", "module": "iryo.kernel.logging",
                     "raw": "iryo.kernel.logging", "level": 0,
                     "names": [{"name": "Logger", "alias": None, "line": 1, "col": 32}],
                     "line": 1, "col": 0, "context": "top", "condition": None, "block_id": None,
                     "type_checking": False}],
        "bindings": {
            "Logger": [{"kind": "import", "line": 1, "col": 32, "condition": None,
                        "block_id": None, "from_module": "iryo.kernel.logging", "module": None,
                        "imported": "Logger", "star": False}],
            "Fee": [{"kind": "class", "line": 4, "col": 6, "condition": None, "block_id": None,
                     "from_module": None, "module": None, "imported": None, "star": False}]},
        "exports": ["Logger", "Fee"], "exports_exact": True,
        "attribute_names": ["kernel", "logging"],
        "annotation_calls": 0,
    }
