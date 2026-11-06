import pytest

from graph_generator.py_classify import DeclIndex
from graph_generator.py_model import Target
from graph_generator.py_semantics import ClassModel, ClassRef, Lookup
from tests.decl_builders import file_record, klass, member, module_class

REL = "app/models.py"
UNRESOLVED = ClassRef(False, "")


def ext(name: str) -> ClassRef:
    return ClassRef(False, name)


def ref(qualname: str) -> ClassRef:
    return ClassRef(True, qualname, REL)


def cls(qualname, *, bases=(), defs=(), assigns=(), decorators=(), kind="class",
        metaclass=None, extra_members=()):
    members = [member(f"{qualname}.{n}") for n in defs] + list(extra_members)
    defines = list(dict.fromkeys(list(defs) + list(assigns)))
    return klass(qualname, kind=kind, bases=bases, defines=defines, assigned=assigns,
                 members=members, metaclass=metaclass,
                 decorators=[{"text": t, "line": 1, "col": 1} for t in decorators])


def model(classes, bases, metas=None, decos=None, root=None) -> ClassModel:
    decls = DeclIndex.from_entities(
        {REL: file_record("app.models", "app", [module_class(400), *classes])}, root=root)
    return ClassModel(decls, {(REL, q): v for q, v in bases.items()},
                      {(REL, q): v for q, v in (metas or {}).items()},
                      {(REL, q): v for q, v in (decos or {}).items()})


def test_mro_is_c3():
    m = model([cls("A", defs=["m"]), cls("B", bases=["A"]), cls("C", bases=["A"], defs=["m"]),
               cls("D", bases=["B", "C"])],
              {"B": [ref("A")], "C": [ref("A")], "D": [ref("B"), ref("C")]})
    assert m.mro(ref("D")) == [ref("D"), ref("B"), ref("C"), ref("A"), ext("builtins.object")]
    assert m.lookup(ref("D"), "m") == Lookup("DEF", ref("C"), "C.m")
    assert m.lookup(ref("B"), "m") == Lookup("DEF", ref("A"), "A.m")
    assert m.lookup(ref("D"), "zz") == Lookup("NOT_FOUND")


@pytest.mark.parametrize("classes,bases,cls_name,name,expected", [
    ([cls("X", bases=["A", "B"]), cls("Y", bases=["B", "A"]), cls("Z", bases=["X", "Y"]),
      cls("A"), cls("B")],
     {"X": [ref("A"), ref("B")], "Y": [ref("B"), ref("A")], "Z": [ref("X"), ref("Y")]},
     "Z", "m", Lookup("UNKNOWN")),
    ([cls("LogMixin", defs=["__init__"]),
      cls("H", bases=["BaseRequestHandler", "LogMixin"])],
     {"H": [ext("socketserver.BaseRequestHandler"), ref("LogMixin")]},
     "H", "__init__", Lookup("UNKNOWN", ext("socketserver.BaseRequestHandler"))),
    ([cls("A", bases=["ABC"])], {"A": [ext("abc.ABC")]}, "A", "missing", Lookup("NOT_FOUND")),
    ([cls("Box", bases=["Generic[T]"])], {"Box": [ext("typing.Generic")]}, "Box", "missing",
     Lookup("NOT_FOUND")),
    ([cls("P", bases=["Protocol"], defs=["m"])], {"P": [ext("typing.Protocol")]}, "P", "m",
     Lookup("DEF", ref("P"), "P.m")),
    ([cls("P", bases=["Protocol"])], {"P": [ext("typing.Protocol")]}, "P", "missing",
     Lookup("UNKNOWN", ext("typing.Protocol"))),
    ([cls("C", bases=["Unknown"], defs=["m"])], {"C": [UNRESOLVED]}, "C", "m",
     Lookup("DEF", ref("C"), "C.m")),
    ([cls("C", bases=["Unknown"], defs=["m"])], {"C": [UNRESOLVED]}, "C", "other",
     Lookup("UNKNOWN", UNRESOLVED)),
    ([cls("C", bases=["Base"])], {}, "C", "m", Lookup("UNKNOWN")),
    ([cls("Base"), cls("C", bases=["Base", "Other"])], {"C": [ref("Base")]}, "C", "m",
     Lookup("UNKNOWN")),
    ([cls("V", defs=["__add__"], assigns=["__radd__"])], {}, "V", "__radd__",
     Lookup("UNKNOWN", ref("V"))),
    ([cls("Base", defs=["m"]), cls("Sub", bases=["Base"], assigns=["m"])],
     {"Sub": [ref("Base")]}, "Sub", "m", Lookup("UNKNOWN", ref("Sub"))),
    ([cls("C", defs=["m"], assigns=["m"])], {}, "C", "m", Lookup("UNKNOWN", ref("C"))),
    ([klass("C", defines=["Inner"])], {}, "C", "Inner", Lookup("UNKNOWN", ref("C"))),
    ([cls("C", defs=["__x", "__eq__"])], {}, "C", "__x", Lookup("UNKNOWN")),
    ([cls("C", defs=["__x", "__eq__"])], {}, "C", "__eq__", Lookup("DEF", ref("C"), "C.__eq__")),
    ([cls("C", defs=["__x"]), cls("D", bases=["C"], defs=["__x"])], {"D": [ref("C")]}, "D",
     "__x", Lookup("UNKNOWN")),
    ([cls("A", bases=["B"]), cls("B", bases=["A"])], {"A": [ref("B")], "B": [ref("A")]},
     "A", "m", Lookup("UNKNOWN")),
    ([cls("C", defs=["run"], extra_members=[member("C.run.<locals>.helper")])], {}, "C",
     "helper", Lookup("NOT_FOUND")),
    ([cls("C", extra_members=[member("C.full{get}", kind="property_get"),
                              member("C.full{set}", kind="property_set")])], {}, "C", "full",
     Lookup("DEF", ref("C"), "C.full{get}")),
])
def test_lookup_edge_cases(classes, bases, cls_name, name, expected):
    assert model(classes, bases).lookup(ref(cls_name), name) == expected


def test_external_classes_are_opaque():
    m = model([], {})
    assert m.lookup(ext("collections.OrderedDict"), "x") == Lookup(
        "UNKNOWN", ext("collections.OrderedDict"))
    assert m.lookup(ext("builtins.object"), "x") == Lookup("NOT_FOUND")


DC_CLASSES = [
    cls("Base", defs=["__eq__", "__lt__"]),
    cls("InitBase", defs=["__init__"]),
    cls("A", defs=["__init__"]),
    cls("B", bases=["A"], decorators=["dataclass"]),
    cls("NoEq", bases=["Base"], decorators=["dataclass(eq=False)"]),
    cls("Default", bases=["Base"], decorators=["dataclasses.dataclass()"]),
    cls("Ordered", bases=["Base"], decorators=["dataclass(order=True)"]),
    cls("NoInit", bases=["InitBase"], decorators=["dataclass(init=False)"]),
    cls("Flagged", bases=["Base"], decorators=["dataclass(eq=FLAG)"]),
    cls("Explicit", defs=["__eq__"], decorators=["dataclass"]),
    cls("TO", defs=["__lt__"], decorators=["total_ordering"]),
    cls("OrdBase", defs=["__gt__"]),
    cls("TO2", bases=["OrdBase"], defs=["__lt__"], decorators=["functools.total_ordering"]),
    cls("TO3", bases=["Ext"], defs=["__lt__"], decorators=["total_ordering"]),
    cls("Fin", defs=["m"], decorators=["final"]),
    cls("Attrs", defs=["m"], decorators=["attr.s"]),
    cls("Unresolved", defs=["m"], decorators=["mystery"]),
    cls("NoInfo", defs=["m"], decorators=["dataclass"]),
]
DC_BASES = {"B": [ref("A")], "NoEq": [ref("Base")], "Default": [ref("Base")],
            "Ordered": [ref("Base")], "NoInit": [ref("InitBase")], "Flagged": [ref("Base")],
            "TO2": [ref("OrdBase")], "TO3": [ext("ext.Mixin")]}
DC = "dataclasses.dataclass"
TOT = "functools.total_ordering"
DC_DECOS = {"B": [DC], "NoEq": [DC], "Default": [DC], "Ordered": [DC], "NoInit": [DC],
            "Flagged": [DC], "Explicit": [DC], "TO": [TOT], "TO2": [TOT], "TO3": [TOT],
            "Fin": ["typing.final"], "Attrs": ["attr.s"], "Unresolved": [None]}


@pytest.mark.parametrize("cls_name,name,expected", [
    ("B", "__init__", Lookup("SYNTH", ref("B"))),
    ("NoEq", "__eq__", Lookup("DEF", ref("Base"), "Base.__eq__")),
    ("Default", "__eq__", Lookup("SYNTH", ref("Default"))),
    ("Default", "__lt__", Lookup("DEF", ref("Base"), "Base.__lt__")),
    ("Ordered", "__lt__", Lookup("SYNTH", ref("Ordered"))),
    ("NoInit", "__init__", Lookup("DEF", ref("InitBase"), "InitBase.__init__")),
    ("Flagged", "__eq__", Lookup("UNKNOWN", ref("Flagged"))),
    ("Flagged", "__lt__", Lookup("DEF", ref("Base"), "Base.__lt__")),
    ("Explicit", "__eq__", Lookup("DEF", ref("Explicit"), "Explicit.__eq__")),
    ("TO", "__gt__", Lookup("SYNTH", ref("TO"))),
    ("TO", "__lt__", Lookup("DEF", ref("TO"), "TO.__lt__")),
    ("TO2", "__gt__", Lookup("DEF", ref("OrdBase"), "OrdBase.__gt__")),
    ("TO2", "__ge__", Lookup("SYNTH", ref("TO2"))),
    ("TO3", "__gt__", Lookup("UNKNOWN", ext("ext.Mixin"))),
    ("Fin", "m", Lookup("DEF", ref("Fin"), "Fin.m")),
    ("Attrs", "m", Lookup("UNKNOWN", ref("Attrs"))),
    ("Unresolved", "m", Lookup("UNKNOWN", ref("Unresolved"))),
    ("NoInfo", "m", Lookup("UNKNOWN", ref("NoInfo"))),
])
def test_synthesis_and_class_decorators(cls_name, name, expected):
    assert model(DC_CLASSES, DC_BASES, decos=DC_DECOS).lookup(ref(cls_name), name) == expected


def test_in_repo_class_decorators_must_return_their_argument(tmp_path):
    src = ("REGISTRY = []\n"
           "def register(cls):\n    REGISTRY.append(cls)\n    return cls\n"
           "def swap(cls):\n    return object\n")
    (tmp_path / "app").mkdir()
    (tmp_path / REL).write_text(src, encoding="utf-8")
    funcs = [member("register", kind="function", start=2, end=4),
             member("swap", kind="function", start=5, end=6)]
    decls = DeclIndex.from_entities({REL: file_record("app.models", "app", [
        module_class(6, funcs),
        cls("Kept", defs=["m"], decorators=["register"]),
        cls("Swapped", defs=["m"], decorators=["swap"])])}, root=str(tmp_path))

    def deco(q: str, line: int) -> Target:
        return Target(unit="app", module="app.models", qualname=q, relpath=REL, line=line)

    m = ClassModel(decls, {}, {}, {(REL, "Kept"): [deco("register", 2)],
                                   (REL, "Swapped"): [deco("swap", 5)]})
    assert m.lookup(ref("Kept"), "m") == Lookup("DEF", ref("Kept"), "Kept.m")
    assert m.lookup(ref("Swapped"), "m") == Lookup("UNKNOWN", ref("Swapped"))


def test_variants_differ_makes_the_class_unknown():
    split = klass("Split", defines=["m"], members=[member("Split.m")], bases=["A"],
                  variants_differ=True)
    child = cls("Child", bases=["Split"], defs=["own"])
    m = model([cls("A", defs=["m", "deep"]), split, child],
              {"Split": [ref("A")], "Child": [ref("Split")]})
    assert m.mro(ref("Split")) == [ref("Split"), ext("builtins.object")]
    assert m.lookup(ref("Split"), "m") == Lookup("UNKNOWN", ref("Split"))
    assert m.lookup(ref("Child"), "own") == Lookup("DEF", ref("Child"), "Child.own")
    assert m.lookup(ref("Child"), "deep") == Lookup("UNKNOWN", ref("Split"))
