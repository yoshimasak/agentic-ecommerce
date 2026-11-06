"""Filtered sites: operators, subscripts, with, property access (spec §4.2 "only if")."""

import pytest

from graph_generator.treesitter_parser import SiteFilters, parse_entities


def _sites(src: str, dunders: set[str] = frozenset(), properties: set[str] = frozenset(),
           qualname: str = "<module>") -> list[dict]:
    rec = parse_entities("pkg/mod.py", src, module="pkg.mod", unit="pkg", origin="package",
                         filters=SiteFilters(frozenset(dunders), frozenset(properties)))
    return next(m for c in rec["classes"] for m in c["members"] if m["qualname"] == qualname)["sites"]


def _kinds(sites: list[dict], *kinds: str) -> list[dict]:
    return [s for s in sites if s["kind"] in kinds]


def _ops(sites: list[dict]) -> list[tuple]:
    return [(s["name"], s["line"], s["col"], s["end_col"], s["operator"],
             [(o["role"], o["shape"], o["text"], o["line"], o["col"]) for o in s["operands"]])
            for s in _kinds(sites, "operator")]


@pytest.mark.parametrize("src, dunders, expected", [
    ("m2 = m1 + Money(2)\n", set(), []),
    ("m2 = m1 + Money(2)\n", {"__add__"},
     [("+", 1, 8, 9, "+", [("left", "name", "m1", 1, 5), ("right", "call", "Money(2)", 1, 10)])]),
    ("m3 = 3 + m1\n", {"__radd__"},
     [("+", 1, 7, 8, "+", [("left", "other", "3", None, None), ("right", "name", "m1", 1, 9)])]),
    ("y = a.total == b.total != c\n", {"__eq__"},
     [("==", 1, 12, 14, "==", [("left", "attribute_chain", "a.total", 1, 6),
                               ("right", "attribute_chain", "b.total", 1, 17)])]),
    ("y = a == b != c\n", {"__eq__", "__ne__"},
     [("==", 1, 6, 8, "==", [("left", "name", "a", 1, 4), ("right", "name", "b", 1, 9)]),
      ("!=", 1, 11, 13, "!=", [("left", "name", "b", 1, 9), ("right", "name", "c", 1, 14)])]),
    ("z = x in c\nw = x not in c\nv = x is not c\n", {"__contains__"},
     [("in", 1, 6, 8, "in", [("left", "name", "x", 1, 4), ("right", "name", "c", 1, 9)]),
      ("not in", 2, 6, 12, "not in", [("left", "name", "x", 2, 4), ("right", "name", "c", 2, 13)])]),
    ("total += item\n", {"__iadd__"},
     [("+=", 1, 6, 8, "+=", [("left", "name", "total", 1, 0), ("right", "name", "item", 1, 9)])]),
    ("total += item\n", {"__add__"},
     [("+=", 1, 6, 8, "+=", [("left", "name", "total", 1, 0), ("right", "name", "item", 1, 9)])]),
    ("ok = a < b\n", {"__gt__"},
     [("<", 1, 7, 8, "<", [("left", "name", "a", 1, 5), ("right", "name", "b", 1, 9)])]),
    ("s = f'{a @ b}'\n", {"__matmul__"},
     [("@", 1, 9, 10, "@", [("left", "name", "a", 1, 7), ("right", "name", "b", 1, 11)])]),
    ("def f(x: A | B) -> C | None:\n    return x\n", {"__or__"}, []),
    ("ok = a and b or not c\nn = -a\n", {"__and__", "__or__", "__neg__", "__bool__"}, []),
])
def test_operator_sites(src, dunders, expected):
    assert _ops(_sites(src, dunders)) == expected


def test_operator_sites_go_to_the_running_member():
    src = "def f(a, b):\n    return [x + b for x in a]\n\n\ng = lambda p, q: p * q\n"
    assert [s["name"] for s in _sites(src, {"__add__", "__mul__"}, qualname="f")] == ["+"]
    assert [s["name"] for s in _sites(src, {"__add__", "__mul__"}, qualname="<lambda@5>")] == ["*"]


def _subs(sites: list[dict]) -> list[tuple]:
    return [(s["name"], s["line"], s["col"], s["access"], s["key_literal"], s["dotted"],
             [(o["role"], o["shape"], o["text"], o["line"], o["col"]) for o in s["operands"]])
            for s in _kinds(sites, "subscript")]


@pytest.mark.parametrize("src, dunders, expected", [
    ('v = reg["k"]\n', {"__getitem__"},
     [("__getitem__", 1, 7, "load", "k", 'reg["k"]', [("object", "name", "reg", 1, 4)])]),
    ('v = reg["k"]\n', {"__setitem__"}, []),
    ('reg["k"] = v\n', {"__setitem__"},
     [("__setitem__", 1, 3, "store", "k", 'reg["k"]', [("object", "name", "reg", 1, 0)])]),
    ("self.items[i] += 1\n", {"__getitem__", "__setitem__"},
     [("__setitem__", 1, 10, "augmented", None, "self.items[i]",
       [("object", "attribute_chain", "self.items", 1, 5)])]),
    ("box[k] += 1\n", {"__getitem__"},
     [("__setitem__", 1, 3, "augmented", None, "box[k]", [("object", "name", "box", 1, 0)])]),
    ("box[k] += 1\n", {"__setitem__"},
     [("__setitem__", 1, 3, "augmented", None, "box[k]", [("object", "name", "box", 1, 0)])]),
    ("box[k] += 1\n", {"__iadd__"}, []),
    ("a, reg[k] = pair\n", {"__setitem__"},
     [("__setitem__", 1, 6, "store", None, "reg[k]", [("object", "name", "reg", 1, 3)])]),
    ('del reg["k"]\n', {"__getitem__", "__setitem__", "__delitem__"}, []),
    ("def f(x: dict[str, int]) -> list[int]:\n    return x\n", {"__getitem__"}, []),
])
def test_subscript_sites(src, dunders, expected):
    assert _subs(_sites(src, dunders)) == expected


WITH = "with Session() as s, open(p) as f:\n    pass\n\n\nasync def g():\n    async with Lock() as lk:\n        pass\n"


@pytest.mark.parametrize("dunders, qualname, expected", [
    ({"__enter__"}, "<module>",
     [("with", 1, 0, "Session()", [("context", "call", "Session()", 1, 5)]),
      ("with", 1, 19, "open(p)", [("context", "call", "open(p)", 1, 21)])]),
    ({"__enter__"}, "g", []),
    ({"__aenter__"}, "g",
     [("async with", 6, 10, "Lock()", [("context", "call", "Lock()", 6, 15)])]),
    (set(), "<module>", []),
])
def test_with_sites(dunders, qualname, expected):
    sites = _kinds(_sites(WITH, dunders, qualname=qualname), "with")
    assert [(s["name"], s["line"], s["col"], s["dotted"],
             [(o["role"], o["shape"], o["text"], o["line"], o["col"]) for o in s["operands"]])
            for s in sites] == expected


PROPS = '''i6 = p.full_name
p.full_name = "c d"
p.full_name()
del p.full_name
p.other = 1
p.full_name += "x"
x = obj.a.full_name.upper()


class Child(Base):
    @Base.full_name.setter
    def full_name(self, value):
        pass


class Odd(mod.full_name):
    pass


class Odder(mod.full_name[T]):
    pass


with ctx() as p.full_name:
    pass
show((p.full_name, 1))
'''


def test_property_access_sites():
    sites = _kinds(_sites(PROPS, properties={"full_name"}), "attribute_get", "attribute_set")
    assert [(s["kind"], s["line"], s["col"], s["access"], s["receiver"], s["receiver_shape"],
             s["receiver_pos"], s["dotted"],
             [(o["role"], o["shape"], o["text"], o["line"], o["col"]) for o in s["operands"]])
            for s in sites] == [
        ("attribute_get", 1, 7, "load", "p", "name", [1, 5], "p.full_name",
         [("receiver", "name", "p", 1, 5)]),
        ("attribute_set", 2, 2, "store", "p", "name", [2, 0], "p.full_name",
         [("receiver", "name", "p", 2, 0)]),
        ("attribute_set", 6, 2, "augmented", "p", "name", [6, 0], "p.full_name",
         [("receiver", "name", "p", 6, 0)]),
        ("attribute_get", 7, 10, "load", "obj.a", "attribute_chain", [7, 8], "obj.a.full_name",
         [("receiver", "attribute_chain", "obj.a", 7, 8)]),
        ("attribute_get", 11, 10, "load", "Base", "name", [11, 5], "Base.full_name",
         [("receiver", "name", "Base", 11, 5)]),
        ("attribute_set", 24, 16, "store", "p", "name", [24, 14], "p.full_name",
         [("receiver", "name", "p", 24, 14)]),
        ("attribute_get", 26, 8, "load", "p", "name", [26, 6], "p.full_name",
         [("receiver", "name", "p", 26, 6)]),
    ]


@pytest.mark.parametrize("src, expected", [
    ("type(self).full_name = v\n", [("attribute_set", "full_name", 11, "store")]),
    ("type(self).cache[k] = v\n",
     [("attribute_get", "cache", 11, "load"), ("subscript", "__setitem__", 16, "store")]),
    ("print(a, *p.full_name.split())\n", [("attribute_get", "full_name", 12, "load")]),
    ("x = [*p.cache.copy()]\n", [("attribute_get", "cache", 8, "load")]),
    ("rows = [*p.full_name]\n", [("attribute_get", "full_name", 11, "load")]),
])
def test_misparsed_statements_keep_the_access_of_their_targets(src, expected):
    sites = _sites(src, {"__getitem__", "__setitem__"}, {"full_name", "cache", "split", "copy"})
    assert [(s["kind"], s["name"], s["col"], s["access"])
            for s in _kinds(sites, "attribute_get", "attribute_set", "subscript")] == expected


def test_property_sites_need_a_property_name():
    assert _kinds(_sites(PROPS), "attribute_get", "attribute_set") == []
