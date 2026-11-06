"""single_bindings: names bound exactly once whose right side a rule uses (spec §4.1, §5.4 H5)."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, name_references, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())


def _single(src: str, qualname: str = "<module>") -> dict:
    rec = parse_entities("pkg/mod.py", src, module="pkg.mod", unit="pkg", origin="package",
                         filters=NO_FILTERS)
    member = next(m for c in rec["classes"] for m in c["members"] if m["qualname"] == qualname)
    return member["single_bindings"]


def _entry(kind, text, line, col, rhs_pos=None, dict_items=None, module=None, callee_pos=None):
    return {"rhs_kind": kind, "rhs_text": text, "line": line, "col": col, "rhs_pos": rhs_pos,
            "dict_items": dict_items, "module": module, "callee_pos": callee_pos}


@pytest.mark.parametrize("src, qualname, expected", [
    ("fn = handler\n", "<module>", {"fn": _entry("name", "handler", 1, 0, [1, 5])}),
    ("def f(obj):\n    fn = obj.method\n    return fn()\n", "f",
     {"fn": _entry("attribute", "obj.method", 2, 4, [2, 13])}),
    ("part = functools.partial(scale, 2)\n", "<module>",
     {"part": _entry("partial", "functools.partial(scale, 2)", 1, 0, [1, 25], callee_pos=[1, 17])}),
    ("part = partial(obj.scale)\n", "<module>",
     {"part": _entry("partial", "partial(obj.scale)", 1, 0, [1, 19], callee_pos=[1, 7])}),
    ("part = partial(make()(1))\n", "<module>",
     {"part": _entry("partial", "partial(make()(1))", 1, 0, None, callee_pos=[1, 7])}),
    ('mod = importlib.import_module("kernel.guard")\n', "<module>",
     {"mod": _entry("import_module", 'importlib.import_module("kernel.guard")', 1, 0,
                    module="kernel.guard", callee_pos=[1, 16])}),
    ("mod = import_module(name)\n", "<module>",
     {"mod": _entry("import_module", "import_module(name)", 1, 0, callee_pos=[1, 6])}),
    ("fn: Callable = obj.method\n", "<module>",
     {"fn": _entry("attribute", "obj.method", 1, 0, [1, 19])}),
    ("a = b = obj.method\n", "<module>",
     {"a": _entry("attribute", "obj.method", 1, 0, [1, 12]),
      "b": _entry("attribute", "obj.method", 1, 4, [1, 12])}),
    ("x = compute()\ny = [1, 2]\nz = lambda: 1\n", "<module>", {}),
])
def test_single_binding_entries(src, qualname, expected):
    assert _single(src, qualname) == expected


HANDLERS = '''HANDLERS = {"a": handle_a, "b": mod.handle_b}


def dispatch(key, value):
    if key in HANDLERS:
        return HANDLERS[key](value)
    return HANDLERS.get(key, default)(value)
'''


def test_dict_literal_of_names_with_escape_flag():
    entry = _single(HANDLERS)["HANDLERS"]
    assert entry["rhs_kind"] == "dict_literal"
    assert entry["dict_items"] == [{"key": "a", "value": "handle_a", "line": 1, "col": 17},
                                   {"key": "b", "value": "mod.handle_b", "line": 1, "col": 36}]
    assert (entry["rhs_pos"], entry["escapes"]) == (None, False)


@pytest.mark.parametrize("use", [
    "register(HANDLERS)\n",
    "HANDLERS['c'] = other\n",
    "h = HANDLERS['a']\n",
    "for k in HANDLERS:\n    pass\n",
    "HANDLERS.update(more)\n",
    "def f(HANDLERS=None):\n    return HANDLERS\n",
])
def test_dict_literal_escapes(use):
    assert _single(HANDLERS + use)["HANDLERS"]["escapes"] is True


def test_attribute_and_keyword_uses_of_the_same_name_do_not_escape():
    src = HANDLERS + "obj.HANDLERS = 1\ncall(HANDLERS=1)\n"
    assert _single(src)["HANDLERS"]["escapes"] is False


@pytest.mark.parametrize("src", [
    '{"a": f, **rest}', '{"a": f()}', "{1: f}", "{k: v for k, v in pairs}", '{"a": "f"}',
    '{"a": f, "a": 1}',
])
def test_dicts_that_are_not_name_tables(src):
    assert _single(f"TABLE = {src}\n") == {}


def test_a_repeated_key_keeps_its_place_and_its_last_value():
    entry = _single('TABLE = {"a": f, "b": g, "a": h}\n')["TABLE"]
    assert entry["dict_items"] == [{"key": "a", "value": "h", "line": 1, "col": 30},
                                   {"key": "b", "value": "g", "line": 1, "col": 22}]
    assert _single('TABLE = {"a": 1, "a": f}\n')["TABLE"]["dict_items"] == [
        {"key": "a", "value": "f", "line": 1, "col": 22}]


@pytest.mark.parametrize("src, qualname", [
    ("fn = a.b\nfn = c.d\n", "<module>"),
    ("def f(fn=None):\n    fn = obj.m\n", "f"),
    ("def f(xs):\n    for fn in xs:\n        pass\n    fn = obj.m\n", "f"),
    ("fn = obj.m\n\n\ndef g():\n    global fn\n", "<module>"),
    ("def f():\n    fn = obj.m\n\n    def g():\n        nonlocal fn\n", "f"),
    ("try:\n    pass\nexcept E as fn:\n    pass\n", "<module>"),
    ("fn = obj.m\ndel fn\n", "<module>"),
    ("fn = obj.m\nfn += 1\n", "<module>"),
    ("def f():\n    fn = a.m\n\n\ndef f():\n    fn = a.m\n", "f"),
    ("fn = obj.m\nvalues = [fn for fn in xs]\n", "<module>"),
    ("fn = obj.m\n\n\nclass K:\n    global fn\n    fn = other\n", "<module>"),
    ("def f():\n    fn = obj.m\n\n    class K:\n        def g(self):\n            nonlocal fn\n", "f"),
    ("def g():\n    global fn\n    fn = obj.m\n", "g"),
    ("def f():\n    fn = 1\n\n    def g():\n        nonlocal fn\n        fn = obj.m\n",
     "f.<locals>.g"),
])
def test_names_bound_more_than_once_have_no_entry(src, qualname):
    assert _single(src, qualname) == {}


@pytest.mark.parametrize("call, module", [
    ('importlib.import_module(".plugins", __package__)', "pkg.plugins"),
    ('importlib.import_module(".plugins", package=__package__)', "pkg.plugins"),
    ('importlib.import_module("..plugins", __package__)', None),
    ('importlib.import_module(".plugins", "pkg")', None),
    ('importlib.import_module(".plugins")', None),
])
def test_relative_import_module_literals_resolve_only_against___package__(call, module):
    assert _single(f"mod = {call}\n")["mod"]["module"] == module


def test_right_side_text_is_capped():
    text = "obj." + "x" * 300
    entry = _single(f"fn = {text}\n")["fn"]
    assert entry["rhs_text"] == text[:200]


def test_comments_inside_a_dispatch_table_are_ignored():
    entry = _single('TABLE = {\n    "a": f,  # first\n    "b": g,\n}\n')["TABLE"]
    assert [item["key"] for item in entry["dict_items"]] == ["a", "b"]


REFERENCES = '''from x import HANDLERS as other
HANDLERS = {"a": f}
HANDLERS["a"](1)
HANDLERS.get("a")(2)
ok = "a" in HANDLERS
copy = HANDLERS
HANDLERS["b"] = g
del HANDLERS
obj.HANDLERS = call(HANDLERS=1)


def use(HANDLERS, *more):
    global G
    for HANDLERS in more:
        pass
    return [HANDLERS for HANDLERS in more]


import HANDLERS
from HANDLERS.sub import name
'''


def test_augmented_assignment_is_a_store():
    assert [(r["line"], r["col"], r["context"]) for r in name_references(
        "T = {}\nT += other\nT[k] += 1\n", "T")] == [(1, 0, "store"), (2, 0, "store"),
                                                       (3, 0, "other")]


def test_name_references_contexts():
    assert [(r["line"], r["col"], r["context"]) for r in name_references(REFERENCES, "HANDLERS")] == [
        (2, 0, "store"), (3, 0, "subscript_call"), (4, 0, "get_call"), (5, 12, "in_test"),
        (6, 7, "other"), (7, 0, "other"), (8, 4, "del"),
        (12, 8, "store"), (14, 8, "store"), (16, 12, "other"), (16, 25, "store"),
        (19, 7, "store")]
