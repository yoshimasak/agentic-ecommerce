import json
import os

import pytest

from graph_generator.py_semantics import HoverInfo, parse_hover

# First lines of the ```python hover block, captured from pyright 1.1.414
# (pyright[nodejs] from PyPI) on 2026-10-06, declaration capability on.
CAPTURED = [
    ("(parameter) inst: Registry", "instance", ("Registry",)),
    ("(parameter) b: Box[int]", "instance", ("Box[int]",)),
    ("(variable) oi: Inner", "instance", ("Inner",)),
    ("(variable) reg: Registry2", "instance", ("Registry2",)),
    ("(property) full: int", "instance", ("int",)),
    ("(property) full: property", "instance", ("property",)),
    ("(variable) s: set[Registry]", "instance", ("set[Registry]",)),
    ("(parameter) self: Self@Holder", "self", ("Holder",)),
    ("(variable) x: Self@Registry", "self", ("Registry",)),
    ("(parameter) x: Registry | None", "union", ("Registry", "None")),
    ("(parameter) a: Registry | Registry2 | None", "union", ("Registry", "Registry2", "None")),
    ("(parameter) two: app.m1.Logger | app.m2.Logger", "union",
     ("app.m1.Logger", "app.m2.Logger")),
    ("(parameter) sink: AuditLog | StringIO", "union", ("AuditLog", "StringIO")),
    ("(parameter) t: type[Registry] | None", "union", ("type[Registry]", "None")),
    ("class Registry()", "class_object", ("Registry",)),
    ("class Account(", "class_object", ("Account",)),
    ("class OD(...): ...", "class_object", ("OD",)),
    ("class Color(value: object)", "class_object", ("Color",)),
    ("(type) R = Registry", "alias", ("Registry",)),
    ("(type) OD2 = OrderedDict[_KT@OrderedDict, _VT@OrderedDict]", "alias", ("OrderedDict",)),
    ("(parameter) t: type[Registry]", "class_object", ("Registry",)),
    ("(variable) local: type[Registry]", "class_object", ("Registry",)),
    ("(variable) k: type[Registry]", "class_object", ("Registry",)),
    ("(parameter) cls: type[Self@Registry]", "class_object", ("Self@Registry",)),
    ("(constant) def REG() -> int", "unknown", ()),
    ("(variable) def loc() -> int", "unknown", ()),
    ("(variable) def g(a: int) -> int", "unknown", ()),
    ("(variable) def cb(int) -> int", "unknown", ()),
    ("(variable) def lam(q: Unknown) -> Unknown", "unknown", ()),
    ("(function) def fn(a: int) -> int", "unknown", ()),
    ("(method) def run() -> None", "unknown", ()),
    ("(module) firstvar", "unknown", ()),
    ("(type) TR = type[Registry]", "unknown", ()),
    ("(type) PA = TypeAliasType", "unknown", ()),
    ("(variable) c: Literal[Color.RED]", "unknown", ()),
    ("(parameter) x: T@tv", "unknown", ()),
    ("class 計算機()", "class_object", ("計算機",)),
    ("(variable) y: 計算機", "instance", ("計算機",)),
    ("(constant) REG: Registry", "instance", ("Registry",)),
    ("(variable) def fn(", "unknown", ()),
]


@pytest.mark.parametrize("first_line,kind,types", CAPTURED)
def test_captured_hover_forms(first_line, kind, types):
    assert parse_hover(first_line) == HoverInfo(kind, types, first_line)


@pytest.mark.parametrize("first_line", [None, "", "   ", "(variable) x: Unknown",
                                        "(variable) x: Callable[..., Any]",
                                        "(variable) x: (a: int) -> int"])
def test_anything_else_is_unknown(first_line):
    assert parse_hover(first_line).kind == "unknown"


FROZEN = os.path.join(os.path.dirname(__file__), "fixtures", "pyright", "1.1.414",
                      "hover_forms.json")
SPEC_FORM_KINDS = {
    "class": {"class_object"}, "type_alias": {"alias"}, "type_of": {"class_object"},
    "instance": {"instance"}, "union": {"union"}, "self": {"self"},
    "callable_variable": {"unknown"}, "function": {"unknown"}, "method": {"unknown"},
    "module": {"unknown"}, "other": {"instance", "unknown"},
}


def test_frozen_captures_from_sub_plan_05_agree_with_h1():
    with open(FROZEN, encoding="utf-8") as f:
        hovers = json.load(f)["hovers"]
    assert hovers
    for h in hovers:
        assert parse_hover(h["first_line"]).kind in SPEC_FORM_KINDS[h["spec_form"]], h["id"]
