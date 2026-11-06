"""Definitions: the <module> pseudo-class, classes, members, qualified names, folding (spec §4.1, §4.4)."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())


def _parse(src: str) -> dict:
    return parse_entities("pkg/mod.py", src, module="pkg.mod", unit="pkg", origin="package",
                          filters=NO_FILTERS)


def _members(rec: dict) -> dict[str, dict]:
    return {m["qualname"]: m for c in rec["classes"] for m in c["members"]}


def _classes(rec: dict) -> dict[str, dict]:
    return {c["qualname"]: c for c in rec["classes"]}


def test_record_keys_and_module_pseudo_class():
    rec = parse_entities("pkg/mod.py", "import os\n\n\ndef helper():\n    return os.getcwd()\n",
                         module="pkg.mod", unit="pkg", origin="script", filters=NO_FILTERS)
    assert list(rec) == ["sha256", "module", "unit", "origin", "syntax_errors",
                         "omitted_definitions", "classes", "imports", "bindings", "exports",
                         "exports_exact", "attribute_names", "annotation_calls"]
    assert (rec["sha256"], rec["module"], rec["unit"], rec["origin"]) == ("", "pkg.mod", "pkg", "script")
    module = rec["classes"][0]
    assert (module["name"], module["qualname"], module["kind"]) == ("<module>", "<module>", "module")
    assert (module["start_line"], module["end_line"], module["bases"], module["metaclass"]) == (1, 5, [], None)
    body = module["members"][0]
    assert body["qualname"] == "<module>" and body["member_kind"] == "module_body"
    assert (body["name_ranges"], body["definitions"], body["start_line"], body["end_line"]) == ([], 1, 1, 5)
    assert [m["qualname"] for m in module["members"]] == ["<module>", "helper"]


PATIENT = '''class Patient:
    def describe(self):
        return self.name

    @classmethod
    def create(cls, name):
        return cls(name)

    @staticmethod
    def normalize(text):
        return text.strip()

    @property
    def full_name(self):
        return self.name

    @full_name.setter
    def full_name(self, value):
        self.name = value

    @full_name.deleter
    def full_name(self):
        del self.name
'''

OVERLOADS = '''from typing import overload


@overload
def parse(value: int) -> int: ...
@overload
def parse(value: str) -> str: ...
def parse(value):
    return value
'''

REPO = '''from abc import ABC, abstractmethod


class Repo(ABC):
    @abstractmethod
    def find(self, key): ...

    def save(self, item):
        """Store one item."""
        ...

    def delete(self, key):
        raise NotImplementedError("subclass")

    def count(self):
        return 0

    def documented(self):
        """Doc."""
        x = 1
        ...

    def refuse(self):
        raise ValueError("no")
'''


@pytest.mark.parametrize("src, qualname, expected", [
    ("def f(a, b: int = 1, *args, c, **kw) -> str:\n    pass\n", "f", {
        "name": "f", "member_kind": "function", "returns": "str", "is_async": False,
        "params": [{"name": "a", "annotation": None, "has_default": False},
                   {"name": "b", "annotation": "int", "has_default": True},
                   {"name": "*args", "annotation": None, "has_default": False},
                   {"name": "c", "annotation": None, "has_default": False},
                   {"name": "**kw", "annotation": None, "has_default": False}],
        "name_ranges": [[1, 4, 1, 5]], "definitions": 1, "start_line": 1, "end_line": 2}),
    ("def g(p, /, q, *, r: str = 'x'): ...\n", "g", {
        "params": [{"name": "p", "annotation": None, "has_default": False},
                   {"name": "q", "annotation": None, "has_default": False},
                   {"name": "r", "annotation": "str", "has_default": True}]}),
    ("async def fetch_total():\n    return 1\n", "fetch_total", {"is_async": True}),
    (PATIENT, "Patient.describe", {"member_kind": "method", "start_line": 2}),
    (PATIENT, "Patient.create", {"member_kind": "classmethod", "decorators": [
        {"text": "classmethod", "line": 5, "col": 5}], "start_line": 6}),
    (PATIENT, "Patient.normalize", {"member_kind": "staticmethod"}),
    (PATIENT, "Patient.full_name{get}", {"name": "full_name", "member_kind": "property_get"}),
    (PATIENT, "Patient.full_name{set}", {"member_kind": "property_set", "decorators": [
        {"text": "full_name.setter", "line": 17, "col": 15}]}),
    (PATIENT, "Patient.full_name{del}", {"member_kind": "property_del"}),
    ("class Child(Base):\n    @Base.full_name.setter\n    def full_name(self, value):\n"
     "        pass\n", "Child.full_name{set}", {"name": "full_name", "member_kind": "property_set"}),
    ("@app.route('/x')\n@logged\ndef view():\n    pass\n", "view", {
        "start_line": 3, "decorators": [{"text": "app.route('/x')", "line": 1, "col": 5},
                                        {"text": "logged", "line": 2, "col": 1}]}),
    ("def outer():\n    def inner():\n        pass\n    return inner\n", "outer.<locals>.inner",
     {"member_kind": "function", "name": "inner"}),
    ("class C:\n    def m(self):\n        def helper():\n            pass\n", "C.m.<locals>.helper",
     {"member_kind": "function"}),
    ("lam = lambda x, y=1: x\n", "<lambda@1>", {
        "name": "<lambda@1>", "member_kind": "lambda", "name_ranges": [[1, 6, 1, 12]],
        "params": [{"name": "x", "annotation": None, "has_default": False},
                   {"name": "y", "annotation": None, "has_default": True}]}),
    ("def f():\n    key = lambda p: p.name\n", "f.<locals>.<lambda@2>", {"member_kind": "lambda"}),
    ("class C:\n    key = staticmethod(lambda p: p)\n", "C.<lambda@2>", {"member_kind": "lambda"}),
    ("pair = (lambda: 1, lambda: 2)\n", "<lambda@1>", {
        "definitions": 2, "name_ranges": [[1, 8, 1, 14], [1, 19, 1, 25]]}),
    (OVERLOADS, "parse", {
        "overloads": 2, "definitions": 1, "start_line": 8, "end_line": 9, "decorators": [],
        "name_ranges": [[5, 4, 5, 9], [7, 4, 7, 9], [8, 4, 8, 9]],
        "params": [{"name": "value", "annotation": None, "has_default": False}]}),
    ("if sys.platform == 'win32':\n    def home():\n        return 'C:'\nelse:\n"
     "    def home():\n        return '/'\n", "home", {
        "definitions": 2, "name_ranges": [[2, 8, 2, 12], [5, 8, 5, 12]],
        "start_line": 5, "end_line": 6}),
    (REPO, "Repo.find", {"is_abstract": True}),
    (REPO, "Repo.save", {"is_abstract": True}),
    (REPO, "Repo.delete", {"is_abstract": True}),
    (REPO, "Repo.count", {"is_abstract": False}),
    (REPO, "Repo.documented", {"is_abstract": False}),
    (REPO, "Repo.refuse", {"is_abstract": False}),
    ("class Base:\n    def hook(self):\n        ...\n", "Base.hook", {"is_abstract": False}),
    ("def 計算(値):\n    return 値\n", "計算", {
        "name_ranges": [[1, 4, 1, 6]],
        "params": [{"name": "値", "annotation": None, "has_default": False}]}),
])
def test_member_fields(src, qualname, expected):
    member = _members(_parse(src))[qualname]
    assert {key: member[key] for key in expected} == expected


@pytest.mark.parametrize("src, qualname, expected", [
    ("def g():\n    yield 1\n", "g", True),
    ("def g():\n    x = yield\n", "g", True),
    ("def g():\n    yield from h()\n", "g", True),
    ("async def agen():\n    yield 1\n", "agen", True),
    ("class C:\n    def m(self):\n        yield self\n", "C.m", True),
    ("def f():\n    return 1\n", "f", False),
    ("def f():\n    def inner():\n        yield 1\n    return inner\n", "f", False),
    ("def f():\n    def inner():\n        yield 1\n    return inner\n", "f.<locals>.inner", True),
    ("def f():\n    k = lambda: (yield)\n", "f", False),
    ("def f():\n    k = lambda: (yield)\n", "f.<locals>.<lambda@2>", True),
    ("def f(xs):\n    return [(yield) for x in xs]\n", "f", False),
])
def test_is_generator(src, qualname, expected):
    assert _members(_parse(src))[qualname]["is_generator"] is expected


def test_member_owners_follow_the_nearest_class():
    rec = _parse("class C:\n    def m(self):\n        def helper():\n            pass\n"
                 "        return lambda: helper()\n\n\ndef outer():\n    class Local:\n"
                 "        def go(self):\n            pass\n    def inner():\n        pass\n")
    owners = {m["qualname"]: c["qualname"] for c in rec["classes"] for m in c["members"]}
    assert owners == {"<module>": "<module>", "outer": "<module>", "outer.<locals>.inner": "<module>",
                      "C.m": "C", "C.m.<locals>.helper": "C", "C.m.<locals>.<lambda@5>": "C",
                      "outer.<locals>.Local.go": "outer.<locals>.Local"}


def test_params_and_nested_definitions_are_local_names():
    rec = _parse("def f(self, a, *rest, **kw):\n    def inner():\n        pass\n"
                 "    class K:\n        pass\n")
    assert _members(rec)["f"]["local_names"][:6] == ["self", "a", "rest", "kw", "inner", "K"]


@pytest.mark.parametrize("src, qualname, expected", [
    ("class A:\n    pass\n", "A", {
        "name": "A", "kind": "class", "bases": [], "metaclass": None, "class_decorators": [],
        "start_line": 1, "end_line": 2, "name_ranges": [[1, 6, 1, 7]], "definitions": 1,
        "variants_differ": False}),
    ("class A(Base, mod.Other, Generic[T], metaclass=abc.ABCMeta):\n    pass\n", "A", {
        "kind": "abc", "metaclass": {"text": "abc.ABCMeta", "line": 1, "col": 51},
        "bases": [{"text": "Base", "line": 1, "col": 8}, {"text": "mod.Other", "line": 1, "col": 18},
                  {"text": "Generic[T]", "line": 1, "col": 25}]}),
    ("class P(Protocol[T]):\n    pass\n", "P", {"kind": "protocol"}),
    ("class R(abc.ABC):\n    pass\n", "R", {"kind": "abc"}),
    ("@dataclass(eq=False)\nclass Fee:\n    pass\n", "Fee", {
        "kind": "dataclass", "start_line": 1, "name_ranges": [[2, 6, 2, 9]],
        "class_decorators": [{"text": "dataclass(eq=False)", "line": 1, "col": 1}]}),
    ("@dataclasses.dataclass\nclass Fee:\n    pass\n", "Fee", {"kind": "dataclass"}),
    ("class Color(enum.IntEnum):\n    RED = 1\n", "Color", {"kind": "enum"}),
    ("class Mode(StrEnum):\n    A = 'a'\n", "Mode", {"kind": "enum"}),
    ("class Pair(NamedTuple):\n    left: int\n", "Pair", {"kind": "namedtuple"}),
    ("class Row(TypedDict, total=False):\n    id: int\n", "Row", {"kind": "typeddict"}),
    ("class BillingError(Base):\n    pass\n", "BillingError", {"kind": "exception"}),
    ("class Refused(ValueError):\n    pass\n", "Refused", {"kind": "exception"}),
    ("class Outer:\n    class Inner:\n        pass\n", "Outer.Inner", {"name": "Inner"}),
    ("def f():\n    class Local:\n        pass\n", "f.<locals>.Local", {"name": "Local"}),
    ("try:\n    class C:\n        pass\nexcept ImportError:\n    class C(Base):\n        pass\n", "C", {
        "definitions": 2, "name_ranges": [[2, 10, 2, 11], [5, 10, 5, 11]],
        "bases": [{"text": "Base", "line": 5, "col": 12}], "start_line": 5}),
])
def test_class_fields(src, qualname, expected):
    cls = _classes(_parse(src))[qualname]
    assert {key: cls[key] for key in expected} == expected


DEBUG_HANDLER = '''if DEBUG:
    @trace_and_replace
    def handler():
        pass
else:
    def handler():
        pass
'''


@pytest.mark.parametrize("src, qualname, decorators", [
    (DEBUG_HANDLER, "handler", [{"text": "trace_and_replace", "line": 2, "col": 5}]),
    ("@a\ndef f():\n    pass\n\n\n@b\ndef f():\n    pass\n", "f",
     [{"text": "a", "line": 1, "col": 1}, {"text": "b", "line": 6, "col": 1}]),
    (OVERLOADS.replace("def parse(value):", "@logged\ndef parse(value):"), "parse",
     [{"text": "logged", "line": 8, "col": 1}]),
])
def test_merged_definitions_keep_every_decorator(src, qualname, decorators):
    assert _members(_parse(src))[qualname]["decorators"] == decorators


@pytest.mark.parametrize("second, differ", [
    ("class Fee(A):", False),
    ("class Fee(B):", True),
    ("class Fee(A, B):", True),
    ("class Fee(A, metaclass=M):", True),
    ("@dataclass\n    class Fee(A):", True),
])
def test_merged_classes_flag_differing_variants(second, differ):
    src = f"if X:\n    class Fee(A):\n        pass\nelse:\n    {second}\n        pass\n"
    cls = _classes(_parse(src))["Fee"]
    assert (cls["definitions"], cls["variants_differ"]) == (2, differ)


def test_class_defines_lists_defs_and_nested_classes_once():
    rec = _parse(PATIENT + "\n    class Meta:\n        pass\n")
    defines = _classes(rec)["Patient"]["defines"]
    assert defines[:5] == ["describe", "create", "normalize", "full_name", "Meta"]


def test_definitions_inside_error_nodes_are_omitted():
    rec = _parse("def f(:\n    x = g(\n\nclass A:\n    def m(self): return h()\n")
    assert rec["syntax_errors"] == [1, 4]
    assert [c["qualname"] for c in rec["classes"]] == ["<module>"]
    assert list(_members(rec)) == ["<module>"]
    assert rec["omitted_definitions"] == 3


def test_definitions_from_the_first_error_line_on_are_omitted():
    rec = _parse("def ok():\n    return 1\n\n\nx = g(\n\nclass After:\n    def m(self):\n"
                 "        return h()\n")
    assert rec["syntax_errors"] == [5]
    assert list(_members(rec)) == ["<module>", "ok"]
    assert [c["qualname"] for c in rec["classes"]] == ["<module>"]
    assert rec["omitted_definitions"] == 2
    assert rec["classes"][0]["defines"] == ["ok", "After"]


def test_a_class_header_without_colon_invents_no_definitions():
    rec = _parse("class Service(Base)\n    def stop(self):\n        helper()\n\n\n"
                 "def later():\n    other()\n")
    assert rec["syntax_errors"] == [1]
    assert [c["qualname"] for c in rec["classes"]] == ["<module>"]
    assert list(_members(rec)) == ["<module>"]
    assert rec["omitted_definitions"] == 2


def test_unclosed_call_is_a_syntax_error():
    assert _parse("def f():\n    return g(1,\n\n\nx = 1\n")["syntax_errors"] == [2]


@pytest.mark.parametrize("src, omitted", [
    ("def f[T = int]() -> T: ...\n\n\ndef after():\n    pass\n", 2),
    ("class Box[T = int]:\n    pass\n\n\ndef after():\n    pass\n", 2),
])
def test_syntax_tree_sitter_cannot_parse_starts_an_error_region(src, omitted):
    rec = _parse(src)
    assert (rec["syntax_errors"], rec["omitted_definitions"]) == ([1], omitted)
    assert list(_members(rec)) == ["<module>"]


@pytest.mark.parametrize("src, line", [
    ("def f():\n    try:\n        g()\n    except E, e:\n        h()\n", 4),
    ("def f():\n    print 'x'\n    return g()\n", 2),
    ("def f():\nreturn g()\n", 2),
    ("def f():\n    return 1\n        g()\n", 3),
])
def test_cpython_syntax_errors_are_reported_where_tree_sitter_is_lenient(src, line):
    rec = _parse(src)
    assert rec["syntax_errors"] == [line]
    assert "f" in _members(rec)
    assert rec["omitted_definitions"] == 0


def test_clean_file_has_no_syntax_errors():
    rec = _parse("x = 1\n")
    assert (rec["syntax_errors"], rec["omitted_definitions"]) == ([], 0)
