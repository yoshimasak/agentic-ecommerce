import pytest

from graph_generator.py_classify import DeclIndex
from graph_generator.py_model import Target
from graph_generator.py_semantics import TRANSPARENT_DECORATORS, single_binding, transparent
from tests.decl_builders import binding, file_record, klass, member, module_class

SRC = '''import functools


def register(func):
    return func


def retry(times):
    def deco(func):
        @functools.wraps(func)
        def wrapper(*a):
            return func(*a)
        return wrapper
    return deco


def replace(func):
    return print


class Person:
    @property
    def name(self):
        return "n"

    @name.setter
    def name(self, value):
        pass

    @name.deleter
    def name(self):
        pass
'''


def _d(text, line, col=1):
    return {"text": text, "line": line, "col": col}


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "m.py").write_text(SRC, encoding="utf-8")
    funcs = [member("register", kind="function", start=4, end=5),
             member("retry", kind="function", start=8, end=14),
             member("replace", kind="function", start=17, end=18)]
    getter = member("Person.name{get}", kind="property_get", name="name", start=23, end=24,
                    decorators=[_d("property", 22, 5)])
    setter = member("Person.name{set}", kind="property_set", name="name", start=27, end=28,
                    decorators=[_d("name.setter", 26, 5)])
    deleter = member("Person.name{del}", kind="property_del", name="name", start=31, end=32,
                     decorators=[_d("name.deleter", 30, 5)])
    ents = {"m.py": file_record("m", "u", [
        module_class(32, funcs),
        klass("Person", start=21, end=32, members=[getter, setter, deleter])],
        bindings={"functools": [binding("import", module="functools")]})}
    decls = DeclIndex.from_entities(ents, root=str(tmp_path))

    def target(q, line):
        return Target(unit="u", module="m", qualname=q, relpath="m.py", line=line)

    table = {"register": target("register", 4), "retry": target("retry", 8),
             "replace": target("replace", 17), "property": "builtins.property"}

    def resolve(deco):
        head = deco["text"].split("(", 1)[0]
        return table.get(head, table.get(deco["text"]))

    return decls, resolve, table


@pytest.mark.parametrize("fq", sorted(TRANSPARENT_DECORATORS))
def test_external_allowlist(setup, fq):
    decls, _resolve, _table = setup
    assert transparent([_d("x", 1)], "m.py", decls, lambda d: fq) is True


@pytest.mark.parametrize("decorators,expected", [
    ([], True),
    ([_d("register", 3)], True),
    ([_d("retry(3)", 3)], True),
    ([_d("retry", 3)], False),
    ([_d("replace", 3)], False),
    ([_d("register", 3), _d("replace", 4)], False),
    ([_d("name.setter", 26, 5)], True),
    ([_d("name.deleter", 30, 5)], True),
    ([_d("name.setter", 99, 5)], False),
    ([_d("other.setter", 26, 5)], False),
    ([_d("Base.name.setter", 26, 5)], False),
    ([_d("unknown_deco", 3)], False),
])
def test_transparent(setup, decorators, expected):
    decls, resolve, _table = setup
    assert transparent(decorators, "m.py", decls, resolve) is expected


def test_external_decorators_outside_the_allowlist_are_not_transparent(setup):
    decls, _resolve, _table = setup
    for fq in ("functools.singledispatch", "functools.wraps", "click.command", ""):
        assert transparent([_d("x", 1)], "m.py", decls, lambda d, fq=fq: fq) is False


def _scenario():
    outer = member("outer", kind="function", start=5, end=12, local_names=["fn", "dup", "g"],
                   single_bindings={"fn": {"rhs_kind": "name"}})
    inner = member("outer.<locals>.g", kind="function", start=7, end=8)
    shadow = member("outer.<locals>.h", kind="function", start=9, end=10, local_names=["dup"])
    rebinder = member("rebind", kind="function", start=13, end=15, local_names=["OTHER"])
    method = member("C.m", start=17, end=18)
    records = {
        "plain": file_record("m", "u", [module_class(20, [outer, inner, shadow, rebinder]),
                                        klass("C", start=16, end=18, members=[method])],
                             bindings={"HANDLERS": [binding()], "TWICE": [binding(), binding()],
                                       "OTHER": [binding()]}),
        "starred": file_record("m", "u", [module_class(20, [outer])],
                               bindings={"HANDLERS": [binding()], "*": [binding("star_import")]}),
    }
    return records, {m["qualname"]: m for m in (outer, inner, shadow, rebinder, method)}


@pytest.mark.parametrize("name,scope,record,count,expected", [
    ("HANDLERS", "<module>", "plain", 1, True),
    ("HANDLERS", "C.m", "plain", 1, True),
    ("HANDLERS", "outer.<locals>.g", "plain", 1, True),
    ("HANDLERS", "<module>", "plain", 2, False),
    ("TWICE", "<module>", "plain", 1, False),
    ("OTHER", "<module>", "plain", 1, False),
    ("HANDLERS", "<module>", "starred", 1, False),
    ("fn", "outer", "plain", 1, True),
    ("fn", "outer.<locals>.g", "plain", 1, True),
    ("dup", "outer", "plain", 1, False),
    ("missing", "outer", "plain", 1, False),
])
def test_single_binding(name, scope, record, count, expected):
    records, members = _scenario()
    rec = records[record]
    scope_member = rec["classes"][0]["members"][0] if scope == "<module>" else members[scope]
    assert single_binding(name, scope_member, rec, count) is expected


@pytest.mark.parametrize("class_body,expected", [
    (None, True), ("Plain", True), ("Shadows", False), ("Missing", False)])
def test_single_binding_sees_class_body_bindings(class_body, expected):
    rec = file_record("m", "u", [
        module_class(9), klass("Plain", start=2, end=3, defines=["x"], assigned=["x"]),
        klass("Shadows", start=4, end=5, defines=["HANDLERS"], assigned=["HANDLERS"])],
        bindings={"HANDLERS": [binding()]})
    body = rec["classes"][0]["members"][0]
    assert single_binding("HANDLERS", body, rec, 1, class_body=class_body) is expected
