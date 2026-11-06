"""Call, decorator, base and import sites and their callers (spec §4.2, §4.3)."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())


def _parse(src: str) -> dict:
    return parse_entities("pkg/mod.py", src, module="pkg.mod", unit="pkg", origin="package",
                          filters=NO_FILTERS)


def _sites(src: str, qualname: str) -> list[dict]:
    rec = _parse(src)
    return next(m for c in rec["classes"] for m in c["members"] if m["qualname"] == qualname)["sites"]


def _short(sites: list[dict], keys: tuple[str, ...]) -> list[tuple]:
    return [(s["kind"], s["name"], s["line"], s["col"]) + tuple(s[k] for k in keys) for s in sites]


def test_every_site_carries_the_full_key_set():
    site = _sites("def f():\n    return round(x)\n", "f")[0]
    assert list(site) == ["kind", "name", "line", "col", "end_col", "dotted", "receiver",
                          "receiver_pos", "receiver_shape", "operator", "operands", "args_literal",
                          "key_literal", "access", "block_id", "class_body", "callee_shape",
                          "result_called", "error_region"]
    assert site == {"kind": "call", "name": "round", "line": 2, "col": 11, "end_col": 16,
                    "dotted": "round", "receiver": None, "receiver_pos": None,
                    "receiver_shape": None, "operator": None, "operands": [],
                    "args_literal": [None], "key_literal": None, "access": "load",
                    "block_id": None, "class_body": None, "callee_shape": "name",
                    "result_called": False, "error_region": False}


CALLS = [
    ("def f(self, key):\n    return self.repo.find(key)\n", "f",
     [("call", "find", 2, 21, "self.repo.find", "self.repo", [2, 16], "attribute_chain", "attribute")]),
    ('klog.Logger().log("a")\n', "<module>",
     [("call", "Logger", 1, 5, "klog.Logger", "klog", [1, 0], "name", "attribute"),
      ("call", "log", 1, 14, "klog.Logger().log", "klog.Logger()", [1, 5], "call", "attribute")]),
    ('"abc".upper()\n', "<module>",
     [("call", "upper", 1, 6, '"abc".upper', '"abc"', None, "other", "attribute")]),
    ("class B(A):\n    def f(self):\n        return super().describe()\n", "B.f",
     [("call", "super", 3, 15, "super", None, None, None, "name"),
      ("call", "describe", 3, 23, "super().describe", "super()", [3, 15], "call", "attribute")]),
    ('HANDLERS["a"](1)\n', "<module>",
     [("call", "HANDLERS", 1, 0, 'HANDLERS["a"]', None, None, None, "subscript")]),
    ("def f(self, k, x):\n    return self.table[k](x)\n", "f",
     [("call", "table", 2, 16, "self.table[k]", "self", [2, 11], "name", "subscript")]),
    ('get_table()["a"](1)\n', "<module>",
     [("call", "get_table", 1, 0, "get_table", None, None, None, "name")]),
    ("(lambda: 1)()\n", "<module>", []),
]


@pytest.mark.parametrize("src, qualname, expected", CALLS)
def test_call_sites(src, qualname, expected):
    keys = ("dotted", "receiver", "receiver_pos", "receiver_shape", "callee_shape")
    assert _short(_sites(src, qualname), keys) == expected


def test_subscript_callee_records_literal_key():
    site = _sites('HANDLERS["a"](1)\n', "<module>")[0]
    assert (site["key_literal"], site["callee_shape"]) == ("a", "subscript")


@pytest.mark.parametrize("src, expected", [
    ('getattr(Logger(), "log")("literal")\n',
     [("call", "getattr", 1, 0, True, [None, "log"],
       [{"role": "receiver", "shape": "call", "text": "Logger()", "line": 1, "col": 8}]),
      ("call", "Logger", 1, 8, False, [], [])]),
    ("type(self)(1)\n",
     [("call", "type", 1, 0, True, [None],
       [{"role": "receiver", "shape": "name", "text": "self", "line": 1, "col": 5}])]),
    ("make_adder(1)(2)\n",
     [("call", "make_adder", 1, 0, True, [None],
       [{"role": "receiver", "shape": "other", "text": "1", "line": None, "col": None}])]),
])
def test_called_results_mark_the_inner_call(src, expected):
    keys = ("result_called", "args_literal", "operands")
    assert _short(_sites(src, "<module>"), keys) == expected


@pytest.mark.parametrize("src, expected", [
    ('importlib.import_module("a.b")\n', ["a.b"]),
    ("getattr(obj, name)\n", [None, None]),
    ('getattr(obj, name, "default")\n', [None, None, "default"]),
    ('getattr(o, "m", None)\n', [None, "m", None]),
    ('f("a" "b", f"x{y}", b"z", *rest, "after")\n', ["ab", None, None]),
    ('f(x, key="v")\n', [None]),
    ("f()\n", []),
    ("f(x for x in xs)\n", [None]),
    ("f('\\u3042')\n", ["あ"]),
    ("f('\\ud800', 'ok')\n", [None, "ok"]),
])
def test_args_literal_is_positional_str_literals(src, expected):
    assert _sites(src, "<module>")[0]["args_literal"] == expected


DECORATED = '''import functools


@cache
@functools.lru_cache(maxsize=1)
@register("name")
@retry(times=compute())
@a.b(1)(2)
def handler():
    pass
'''


def test_decorator_sites():
    keys = ("dotted", "receiver", "args_literal")
    assert _short(_sites(DECORATED, "<module>"), keys) == [
        ("import", "functools", 1, 7, "functools", None, []),
        ("decorator", "cache", 4, 1, "cache", None, []),
        ("decorator", "lru_cache", 5, 11, "functools.lru_cache", "functools", []),
        ("decorator", "register", 6, 1, "register", None, ["name"]),
        ("decorator", "retry", 7, 1, "retry", None, []),
        ("call", "compute", 7, 13, "compute", None, []),
        ("call", "b", 8, 3, "a.b", "a", [None]),
    ]


def test_base_sites_skip_keywords_and_calls():
    src = "class A(Base, mod.Other, Generic[T], metaclass=Meta, **kw):\n    pass\n\n\n" \
          "class B(make_base()):\n    pass\n"
    assert _short(_sites(src, "<module>"), ("dotted", "receiver")) == [
        ("base", "Base", 1, 8, "Base", None),
        ("base", "Other", 1, 18, "mod.Other", "mod"),
        ("base", "Generic", 1, 25, "Generic[T]", None),
        ("call", "make_base", 5, 8, "make_base", None),
    ]


def test_import_sites_anchor_on_the_module_last_name():
    src = ("import a.b.c as d, e\nfrom ..pkg.mod import x\nfrom . import local_mod, other\n"
           "from .m import *\nfrom __future__ import annotations\n")
    assert _short(_sites(src, "<module>"), ("dotted",)) == [
        ("import", "c", 1, 11, "a.b.c"),
        ("import", "e", 1, 19, "e"),
        ("import", "mod", 2, 11, "..pkg.mod"),
        ("import", "local_mod", 3, 14, ".local_mod"),
        ("import", "other", 3, 25, ".other"),
        ("import", "m", 4, 6, ".m"),
        ("import", "__future__", 5, 5, "__future__"),
    ]


CALLERS = '''@deco(make_arg())
def outer(a=default_value(), *, b=lambda: lam_default()):
    total = sum(price(x) for x in items())
    key = lambda item: item_key(item)
    label = f"{fmt(total)}"

    def inner(c=inner_default()):
        return inner_body()
    return inner


class Fee(base_factory().Base, metaclass=meta_factory()):
    rate = rate_value()

    def calc(self, n=calc_default()):
        return calc_body()
'''


def test_callers_follow_where_code_runs():
    rec = _parse(CALLERS)
    by_member = {m["qualname"]: [s["name"] for s in m["sites"]]
                 for c in rec["classes"] for m in c["members"]}
    assert by_member == {
        "<module>": ["deco", "make_arg", "default_value", "base_factory", "Base", "meta_factory",
                     "rate_value", "calc_default"],
        "outer": ["sum", "price", "items", "fmt", "inner_default"],
        "<lambda@2>": ["lam_default"],
        "outer.<locals>.<lambda@4>": ["item_key"],
        "outer.<locals>.inner": ["inner_body"],
        "Fee.calc": ["calc_body"],
    }


def test_class_body_names_the_class_whose_body_runs_the_site():
    src = ("class Fee(make_base()):\n    rate = compute()\n    table = [norm(x) for x in raw()]\n\n"
           "    @register(tag())\n    def total(self, n=default()):\n        return calc(n)\n\n"
           "    class Inner:\n        value = inner_value()\n")
    rec = _parse(src)
    got = {(m["qualname"], s["name"]): s["class_body"]
           for c in rec["classes"] for m in c["members"] for s in m["sites"]}
    assert got == {("<module>", "make_base"): None, ("<module>", "compute"): "Fee",
                   ("<module>", "norm"): "Fee", ("<module>", "raw"): "Fee",
                   ("<module>", "register"): "Fee", ("<module>", "tag"): "Fee",
                   ("<module>", "default"): "Fee", ("Fee.total", "calc"): None,
                   ("<module>", "inner_value"): "Fee.Inner"}


@pytest.mark.parametrize("src, expected", [
    ("x = [*g()]\n", [("call", "g", 1, 6)]),
    ('print("==", *sys.version.split())\n', [("call", "print", 1, 0), ("call", "split", 1, 25)]),
    ("print(a, *s.split())\n", [("call", "print", 1, 0), ("call", "split", 1, 12)]),
    ("type(x).y = make()\n", [("call", "type", 1, 0), ("call", "make", 1, 12)]),
    ("type(a.b).c[k] = v\n", [("call", "type", 1, 0)]),
])
def test_tree_sitter_misparses_still_give_the_right_sites(src, expected):
    rec = _parse(src)
    assert _short(rec["classes"][0]["members"][0]["sites"], ()) == expected
    assert rec["annotation_calls"] == 0


def test_type_alias_values_are_annotations():
    rec = _parse("type Alias = make_alias()\n")
    assert rec["classes"][0]["members"][0]["sites"] == []
    assert rec["annotation_calls"] == 1


def test_annotation_calls_are_counted_not_emitted():
    rec = _parse("def f(x: make_type()) -> other():\n    y: build() = value()\n    return y\n")
    sites = [s["name"] for c in rec["classes"] for m in c["members"] for s in m["sites"]]
    assert sites == ["value"]
    assert rec["annotation_calls"] == 3


def _regions(src: str) -> dict[str, list[tuple]]:
    """Per member: (kind, name, line, col, error_region) of each site."""
    rec = _parse(src)
    return {m["qualname"]: [(s["kind"], s["name"], s["line"], s["col"], s["error_region"])
                            for s in m["sites"]]
            for c in rec["classes"] for m in c["members"]}


@pytest.mark.parametrize("src, expected", [
    ("class Service(Base)\n    def stop(self):\n        helper()\n\n\ndef later():\n    other()\n",
     {"<module>": [("base", "self", 2, 13, True), ("call", "helper", 3, 8, True),
                   ("call", "other", 7, 4, True)]}),
    ("def ok():\n    a()\n\n\nx = g(\n\nclass After:\n    def m(self):\n        return h()\n",
     {"<module>": [("call", "h", 9, 15, True)], "ok": [("call", "a", 2, 4, False)]}),
    ("def f():\n    print 'x'\n    return g()\n\n\ndef h():\n    k()\n",
     {"<module>": [("call", "k", 7, 4, True)], "f": [("call", "g", 3, 11, True)]}),
    ("@deco(1)\ndef f(a,\n      b c):\n    x()\n",
     {"<module>": [("decorator", "deco", 1, 1, True)], "f": [("call", "x", 4, 4, True)]}),
    ("@deco\nclass C(A,\n        B C):\n    x = f()\n\n\ndef later():\n    g()\n",
     {"<module>": [("decorator", "deco", 1, 1, True), ("base", "A", 2, 8, True),
                   ("base", "B", 3, 8, True), ("call", "f", 4, 8, True),
                   ("call", "g", 8, 4, True)]}),
    ("def f():\n    a()\n    b(\n    c()\ndef g():\n    d()\n",
     {"<module>": [], "f": [("call", "a", 2, 4, False), ("call", "c", 4, 4, True)]}),
])
def test_error_regions(src, expected):
    assert _regions(src) == expected


@pytest.mark.parametrize("broken, omitted, flagged", [
    ("print 'legacy'\n", 1, [("call", "late", 9, 4, True)]),
    ("try:\n    pass\nexcept ValueError, err:\n    pass\n", 1, [("call", "late", 12, 4, True)]),
    ("class Service(Base)\n    def stop(self):\n        late()\n", 1,
     [("base", "self", 6, 13, True), ("call", "late", 7, 8, True)]),
])
def test_the_first_syntax_error_splits_kept_from_omitted_code(broken, omitted, flagged):
    tail = "" if broken.startswith("class") else "\n\ndef after():\n    late()\n"
    rec = _parse("def before():\n    ok()\n\n\n" + broken + tail)
    assert [m["qualname"] for c in rec["classes"] for m in c["members"]] == ["<module>", "before"]
    assert rec["omitted_definitions"] == omitted
    assert _regions("def before():\n    ok()\n\n\n" + broken + tail) == {
        "<module>": flagged, "before": [("call", "ok", 2, 4, False)]}


def test_sites_of_omitted_definitions_lose_their_class_body():
    rec = _parse("class K:\n    x = f()\n    y = (\n\nclass L:\n    z = g()\n")
    sites = {s["name"]: (s["class_body"], s["error_region"])
             for c in rec["classes"] for m in c["members"] for s in m["sites"]}
    assert sites == {"f": ("K", False), "g": (None, True)}


def test_sites_are_sorted_by_position():
    sites = _sites("def f():\n    b(); a(c())\n", "f")
    assert [(s["line"], s["col"]) for s in sites] == sorted((s["line"], s["col"]) for s in sites)
