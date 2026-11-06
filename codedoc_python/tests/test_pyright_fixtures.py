"""The frozen pyright 1.1.414 captures hold the probed forms (no pyright needed)."""

import json
import os

import pytest

from graph_generator.py_session import hover_first_line

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "pyright", "1.1.414")


def frozen(name):
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


EXPECTED_HOVERS = {
    'class_name': ('class', 'class Registry()'),
    'type_alias_module': ('type_alias', '(type) R = Registry'),
    'constant_at_call': ('callable_variable', '(constant) def REG() -> int'),
    'module_variable_at_call': ('callable_variable', '(variable) def reg2() -> int'),
    'constant_instance': ('instance', '(constant) REG: Registry'),
    'module_variable_instance': ('instance', '(variable) reg2: Registry'),
    'parameter_instance': ('instance', '(parameter) inst: Registry'),
    'parameter_union_none': ('union', '(parameter) x: Registry | None'),
    'parameter_union_classes': ('union', '(parameter) both: Registry | Other'),
    'parameter_typing_Type': ('type_of', '(parameter) t: type[Registry]'),
    'parameter_builtin_type': ('type_of', '(parameter) c: type[Registry]'),
    'local_class_alias': ('type_of', '(variable) local: type[Registry]'),
    'local_at_call': ('callable_variable', '(variable) def loc() -> int'),
    'local_instance': ('instance', '(variable) loc: Registry'),
    'self': ('self', '(parameter) self: Self@Registry'),
    'self_attribute': ('instance', '(variable) reg: Registry'),
    'cls_parameter': ('type_of', '(parameter) cls: type[Self@Registry]'),
    'protocol_parameter': ('instance', '(parameter) p: Proto'),
    'generic_instance': ('instance', '(parameter) b: Box[int]'),
    'subscripted_class': ('class', 'class Registry()'),
    'class_level_property': ('other', '(property) full: property'),
    'instance_property': ('instance', '(property) full: int'),
    'callable_variable': ('callable_variable', '(variable) def fn('),
    'function': ('function', '(function) def use('),
    'method': ('method', '(method) def run() -> None'),
    'module': ('module', '(module) os'),
    'overloaded_stdlib_function': ('function', '(function) def join('),
    'stdlib_class': ('class', 'class OrderedDict(...): ...'),
    'decorated_wrapped': ('function', '(function) def new() -> int'),
    'decorated_replaced': ('function', '(function) def old() -> int'),
    'with_instance': ('instance', '(variable) s: Session'),
    'with_factory_instance': ('instance', '(variable) t: Session'),
    'japanese_class_constructor': ('class', 'class 計算機()'),
    'dataclass_constructor': ('class', 'class Account('),
    'enum_call': ('class', 'class Color(value: object)'),
    'japanese_instance': ('instance', '(variable) y: 計算機'),
}

EXPECTED_LOCATIONS = {
    'overloads_stdlib': [('{typeshed}/stdlib/posixpath.pyi', 155, 4, 155, 8), ('{typeshed}/stdlib/posixpath.pyi', 151, 4, 151, 8), ('{typeshed}/stdlib/posixpath.pyi', 153, 4, 153, 8)],
    'builtin_print': [('{typeshed}/stdlib/builtins.pyi', 2075, 4, 2075, 9), ('{typeshed}/stdlib/builtins.pyi', 2083, 4, 2083, 9)],
    'in_repo_overloads': [('{project}/app/locs.py', 9, 4, 9, 8), ('{project}/app/locs.py', 11, 4, 11, 8), ('{project}/app/locs.py', 12, 4, 12, 8)],
    'redefinition': [('{project}/app/locs.py', 16, 4, 16, 8), ('{project}/app/locs.py', 20, 4, 20, 8)],
    'conditional_import': [('{project}/app/locs.py', 27, 8, 27, 13)],
    'stub_and_source': [('{project}/app/stubbed.py', 0, 4, 0, 8)],
    'stdlib_class': [('{typeshed}/stdlib/collections/__init__.pyi', 380, 6, 380, 17)],
    'method_on_variable': [('{project}/app/hov.py', 32, 8, 32, 11)],
    'method_on_constructor': [('{project}/app/hov.py', 32, 8, 32, 11)],
    'constructor': [('{project}/app/hov.py', 17, 6, 17, 14)],
    'import_module_token': [('{project}/app/stubbed.py', 0, 0, 0, 0)],
    'variable_target': [('{project}/app/hov.py', 59, 4, 59, 7)],
    'parameter_target': [('{project}/app/hov.py', 56, 8, 56, 22)],
    'japanese_function': [('{project}/会計/計算.py', 5, 4, 5, 6)],
    'japanese_method': [('{project}/会計/計算.py', 1, 8, 1, 10)],
    'typedef_self': [('{project}/app/hov.py', 32, 12, 32, 16)],
    'typedef_instance': [('{project}/会計/計算.py', 0, 6, 0, 9)],
    'typedef_call_callee': [('{project}/会計/計算.py', 0, 6, 0, 9)],
    'typedef_class_alias': [('{project}/app/hov.py', 17, 6, 17, 14)],
    'typedef_type_parameter': [('{project}/app/hov.py', 17, 6, 17, 14)],
}


def test_frozen_hovers_are_the_probed_forms():
    data = frozen("hover_forms")
    assert (data["pyright"], data["python_version"], data["platform"]) == ("1.1.414", "3.12", "Linux")
    assert {h["id"]: (h["spec_form"], h["first_line"]) for h in data["hovers"]} == EXPECTED_HOVERS


@pytest.mark.parametrize("hover", frozen("hover_forms")["hovers"], ids=lambda h: h["id"])
def test_hover_first_line_matches_every_raw_capture(hover):
    result = {"contents": {"kind": "markdown", "value": hover["value"]}}
    assert hover_first_line(result) == hover["first_line"]


def test_frozen_locations_are_the_probed_answers():
    data = frozen("locations")
    assert data["pyright"] == "1.1.414"
    got = {loc["id"]: [tuple(r) for r in loc["result"]] for loc in data["locations"]}
    assert got == EXPECTED_LOCATIONS


def test_capture_positions_point_at_their_tokens():
    data = frozen("hover_forms")
    for hover in data["hovers"]:
        line = data["project"][hover["file"]].split("\n")[hover["line"]]
        utf16 = line.encode("utf-16-le")
        start = hover["character"] * 2
        assert utf16[start:start + len(hover["token"].encode("utf-16-le"))].decode("utf-16-le") == hover["token"]
