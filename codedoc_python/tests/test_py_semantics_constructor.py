import pytest

from graph_generator.py_classify import DeclIndex
from graph_generator.py_semantics import ClassModel, ClassRef, Lookup
from tests.decl_builders import binding, file_record, klass, member, module_class

REL = "app/models.py"


def ext(name: str) -> ClassRef:
    return ClassRef(False, name)


def ref(qualname: str) -> ClassRef:
    return ClassRef(True, qualname, REL)


def cls(qualname, *, bases=(), defs=(), decorators=(), kind="class", metaclass=None,
        abstract=()):
    members = [member(f"{qualname}.{n}", is_abstract=n in abstract) for n in defs]
    return klass(qualname, kind=kind, bases=bases, defines=list(defs), members=members,
                 metaclass=metaclass,
                 decorators=[{"text": t, "line": 1, "col": 1} for t in decorators])


CLASSES = [
    cls("Plain", defs=["__init__"]),
    cls("Bare"),
    cls("Child", bases=["Plain"]),
    cls("Color", bases=["Enum"], defs=["__init__"]),
    cls("Point", bases=["NamedTuple"]),
    cls("Movie", bases=["TypedDict"]),
    cls("Proto", bases=["Protocol"], defs=["__init__"]),
    cls("Err", bases=["Exception"], defs=["__init__"]),
    cls("MyDict", bases=["dict"], defs=["__init__"]),
    cls("MyMap", bases=["Mapping"], defs=["__init__"]),
    cls("Abstract", bases=["ABC"], defs=["__init__"]),
    cls("Gen", bases=["Generic[T]"], defs=["__init__"]),
    cls("Shape", defs=["__new__", "__init__"]),
    cls("Circle", bases=["Shape"], defs=["__init__"]),
    cls("CallMeta", bases=["type"], defs=["__call__"]),
    cls("QuietMeta", bases=["type"], defs=["__prepare__"]),
    cls("WithCallMeta", defs=["__init__"], metaclass="CallMeta"),
    cls("WithQuietMeta", defs=["__init__"], metaclass="QuietMeta"),
    cls("WithAbcMeta", defs=["__init__"], metaclass="ABCMeta"),
    cls("WithEnumMeta", defs=["__init__"], metaclass="EnumMeta"),
    cls("WithLostMeta", defs=["__init__"], metaclass="lost"),
    cls("Inherits", bases=["WithCallMeta"]),
    cls("LogMixin", defs=["__init__"]),
    cls("H", bases=["BaseRequestHandler", "LogMixin"]),
    cls("A", defs=["__init__"]),
    cls("B", bases=["A"], decorators=["dataclass"]),
    cls("Session", decorators=["dataclass"], defs=["__enter__"]),
]
BASES = {
    "Child": [ref("Plain")], "Color": [ext("enum.Enum")], "Point": [ext("typing.NamedTuple")],
    "Movie": [ext("typing.TypedDict")], "Proto": [ext("typing.Protocol")],
    "Err": [ext("builtins.Exception")], "MyDict": [ext("builtins.dict")],
    "MyMap": [ext("typing.Mapping")], "Abstract": [ext("abc.ABC")],
    "Gen": [ext("typing.Generic")], "Circle": [ref("Shape")],
    "CallMeta": [ext("builtins.type")], "QuietMeta": [ext("builtins.type")],
    "Inherits": [ref("WithCallMeta")],
    "H": [ext("socketserver.BaseRequestHandler"), ref("LogMixin")], "B": [ref("A")],
}
METAS = {"WithCallMeta": ref("CallMeta"), "WithQuietMeta": ref("QuietMeta"),
         "WithAbcMeta": ext("abc.ABCMeta"), "WithEnumMeta": ext("enum.EnumMeta")}
DECOS = {"B": ["dataclasses.dataclass"], "Session": ["dataclasses.dataclass"]}


@pytest.fixture
def m() -> ClassModel:
    decls = DeclIndex.from_entities(
        {REL: file_record("app.models", "app", [module_class(400), *CLASSES])})
    return ClassModel(decls, {(REL, q): v for q, v in BASES.items()},
                      {(REL, q): v for q, v in METAS.items()},
                      {(REL, q): v for q, v in DECOS.items()})


@pytest.mark.parametrize("name,expected", [
    ("Plain", Lookup("DEF", ref("Plain"), "Plain.__init__")),
    ("Child", Lookup("DEF", ref("Plain"), "Plain.__init__")),
    ("Bare", Lookup("NOT_FOUND")),
    ("Err", Lookup("DEF", ref("Err"), "Err.__init__")),
    ("MyDict", Lookup("DEF", ref("MyDict"), "MyDict.__init__")),
    ("MyMap", Lookup("DEF", ref("MyMap"), "MyMap.__init__")),
    ("Abstract", Lookup("DEF", ref("Abstract"), "Abstract.__init__")),
    ("Gen", Lookup("DEF", ref("Gen"), "Gen.__init__")),
    ("WithQuietMeta", Lookup("DEF", ref("WithQuietMeta"), "WithQuietMeta.__init__")),
    ("WithAbcMeta", Lookup("DEF", ref("WithAbcMeta"), "WithAbcMeta.__init__")),
    ("Color", Lookup("UNKNOWN")),
    ("Point", Lookup("UNKNOWN")),
    ("Movie", Lookup("UNKNOWN")),
    ("Proto", Lookup("UNKNOWN")),
    ("Shape", Lookup("UNKNOWN")),
    ("Circle", Lookup("UNKNOWN")),
    ("WithCallMeta", Lookup("UNKNOWN")),
    ("Inherits", Lookup("UNKNOWN")),
    ("WithEnumMeta", Lookup("UNKNOWN")),
    ("WithLostMeta", Lookup("UNKNOWN")),
    ("H", Lookup("UNKNOWN")),
    ("B", Lookup("SYNTH", ref("B"))),
])
def test_constructor_target(m, name, expected):
    assert m.constructor_target(ref(name)) == expected


def test_h3_preconditions_ignore_where_init_comes_from(m):
    assert m.h3_preconditions(ref("Session")) is True
    assert m.h3_preconditions(ref("B")) is True
    assert m.h3_preconditions(ref("Circle")) is False
    assert m.constructor_target(ext("builtins.dict")) == Lookup("UNKNOWN")


def test_subclasses_are_transitive_and_sorted(m):
    assert m.subclasses(ref("Plain")) == [ref("Child")]
    assert m.subclasses(ref("WithCallMeta")) == [ref("Inherits")]
    assert m.subclasses(ref("Shape")) == [ref("Circle")]
    assert m.subclasses(ext("builtins.Exception")) == [ref("Err")]
    assert m.subclasses(ref("Circle")) == []


def test_is_protocol_needs_a_direct_protocol_base():
    decls = DeclIndex.from_entities({REL: file_record("app.models", "app", [
        module_class(9), cls("P", bases=["Protocol"]), cls("Impl", bases=["P"]),
        cls("Guess", kind="protocol", bases=["Protocol"])])})
    m = ClassModel(decls, {(REL, "P"): [ext("typing.Protocol")], (REL, "Impl"): [ref("P")],
                           (REL, "Guess"): [ClassRef(False, "")]}, {})
    assert m.is_protocol(ref("P")) is True
    assert m.is_protocol(ref("Impl")) is False
    assert m.is_protocol(ref("Guess")) is True
    assert m.is_protocol(ext("typing_extensions.Protocol")) is True


def test_is_concrete_drops_only_certain_abstract_classes():
    decls = DeclIndex.from_entities({REL: file_record("app.models", "app", [
        module_class(9),
        cls("Repo", bases=["ABC"], defs=["save"], abstract=["save"]),
        cls("SqlRepo", bases=["Repo"], defs=["save"]),
        cls("ReadOnly", bases=["Repo"]),
        cls("Meta", defs=["save"], abstract=["save"], metaclass="ABCMeta"),
        cls("Loose", defs=["save"], abstract=["save"]),
        cls("Proto", bases=["Protocol"]),
        cls("Lost", bases=["X"])])})
    m = ClassModel(decls, {(REL, "Repo"): [ext("abc.ABC")], (REL, "SqlRepo"): [ref("Repo")],
                           (REL, "ReadOnly"): [ref("Repo")],
                           (REL, "Proto"): [ext("typing.Protocol")]},
                   {(REL, "Meta"): ext("abc.ABCMeta")})
    assert m.is_concrete(ref("Repo")) is False
    assert m.is_concrete(ref("ReadOnly")) is False
    assert m.is_concrete(ref("SqlRepo")) is True
    assert m.is_concrete(ref("Meta")) is False
    assert m.is_concrete(ref("Loose")) is True
    assert m.is_concrete(ref("Proto")) is False
    assert m.is_concrete(ref("Lost")) is True


def _hierarchy(classes, bases, bindings=None) -> ClassModel:
    decls = DeclIndex.from_entities({REL: file_record(
        "app.models", "app", [module_class(50), cls("Base"), *classes], bindings=bindings or {})})
    return ClassModel(decls, {(REL, q): v for q, v in bases.items()}, {})


UNRESOLVED = ClassRef(False, "")
DJANGO_VIEW = {"View": [binding("import", from_module="django.views", imported="View")]}


@pytest.mark.parametrize("classes,bases,bindings,expected", [
    ([cls("A", bases=["Base"])], {"A": [ref("Base")]}, None, True),
    ([cls("A", bases=["Generic[T]"])], {"A": [ext("typing.Generic")]}, None, True),
    ([cls("A", bases=["View"])], {"A": [UNRESOLVED]}, DJANGO_VIEW, True),
    ([cls("A", bases=["make_base()"])], {"A": [UNRESOLVED]}, None, False),
    ([cls("A", bases=["six.with_metaclass(Meta, Base)"])], {"A": [UNRESOLVED]},
     {"six": [binding("import", module="six")]}, False),
    ([cls("A", bases=['BASES["x"]'])], {"A": [UNRESOLVED]}, {"BASES": [binding()]}, False),
    ([cls("A", bases=["Mystery"])], {"A": [UNRESOLVED]}, None, False),
    ([cls("A", bases=["Base"])], {}, None, False),
    ([cls("A", bases=["models.Thing"])], {"A": [UNRESOLVED]},
     {"models": [binding("import", from_module="app", imported="models")]}, False),
    ([cls("A", bases=["View"])], {"A": [UNRESOLVED]},
     {**DJANGO_VIEW, "*": [binding("star_import", from_module="lib")]}, False),
])
def test_subclasses_complete(classes, bases, bindings, expected):
    assert _hierarchy(classes, bases, bindings).subclasses_complete(ref("Base")) is expected


def test_variants_differ_blocks_constructors_completeness_and_abstractness():
    split = klass("Split", bases=["ABC"], defines=["__init__", "save"],
                  members=[member("Split.__init__"), member("Split.save", is_abstract=True)],
                  variants_differ=True)
    decls = DeclIndex.from_entities({REL: file_record("app.models", "app", [
        module_class(9), split, cls("Child", bases=["Split"], defs=["__init__"])])})
    m = ClassModel(decls, {(REL, "Split"): [ext("abc.ABC")], (REL, "Child"): [ref("Split")]}, {})
    assert m.constructor_target(ref("Split")) == Lookup("UNKNOWN")
    assert m.constructor_target(ref("Child")) == Lookup("UNKNOWN")
    assert m.subclasses_complete(ref("Split")) is False
    assert m.is_concrete(ref("Split")) is True
