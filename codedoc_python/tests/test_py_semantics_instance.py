import asyncio

import pytest

from graph_generator.lsp_client import LspConnectionError, LspTimeout
from graph_generator.py_classify import ClassifyContext, DeclIndex
from graph_generator.py_model import Env
from graph_generator.py_semantics import ClassModel, ClassRef, InstanceType, instance_type
from tests.decl_builders import file_record, klass, member, module_class

REL = "app/models.py"


class FakeSession:
    """Scripted stand-in for PyrightSession: answers keyed by (line0, col0)."""

    def __init__(self, hover=None, type_definition=None, definition=None, error=None):
        self._answers = {"hover": hover or {}, "type_definition": type_definition or {},
                         "definition": definition or {}}
        self._error = error
        self.calls: list[tuple[str, int, int]] = []

    async def _answer(self, method, line0, col0, default):
        self.calls.append((method, line0, col0))
        if self._error is not None:
            raise self._error
        return self._answers[method].get((line0, col0), default)

    async def hover(self, path, line0, col0):
        return await self._answer("hover", line0, col0, None)

    async def type_definition(self, path, line0, col0):
        return await self._answer("type_definition", line0, col0, [])

    async def definition(self, path, line0, col0):
        return await self._answer("definition", line0, col0, [])


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path.resolve())


@pytest.fixture
def world(tmp_path):
    models = _write(tmp_path / "repo" / REL, "\n" * 30)
    ts = tmp_path / "ts" / "stdlib"
    builtins = _write(ts / "builtins.pyi", "class int:\n    pass\nclass str:\n    pass\n")
    nonetype = _write(ts / "types.pyi", "class NoneType:\n    pass\n")
    od = _write(ts / "collections" / "__init__.pyi", "class OrderedDict(dict):\n    pass\n")

    def c(q, start, end, col_end, members=(), bases=(), defines=()):
        return klass(q, start=start, end=end, name_ranges=[[start, 6, start, col_end]],
                     members=list(members), bases=bases, defines=defines)

    classes = [
        c("Registry", 3, 4, 14, [member("Registry.__call__", start=4, ranges=[[4, 8, 4, 16]])],
          defines=["__call__"]),
        c("Registry2", 6, 7, 15),
        c("Holder", 9, 11, 12, [member("Holder.run", start=10, end=11, ranges=[[10, 8, 10, 11]])],
          defines=["run"]),
        c("Proto", 13, 14, 11, bases=["Protocol"]),
        c("Session", 16, 17, 13, [member("Session.__enter__", start=17, ranges=[[17, 8, 17, 17]])],
          defines=["__enter__"]),
        c("Shape", 19, 20, 11, [member("Shape.__new__", start=20, ranges=[[20, 8, 20, 15]])],
          defines=["__new__"]),
    ]
    def call(line, col, class_body=None):
        return {"kind": "call", "name": "R", "line": line, "col": col, "class_body": class_body}

    funcs = [member("make", kind="function", start=24, ranges=[[24, 4, 24, 8]]),
             member("use", kind="function", start=26, end=30, ranges=[[26, 4, 26, 7]],
                    local_names=["inst", "x", "t"], sites=[call(27, 4), call(33, 4, "Shadow")])]
    classes.append(klass("Shadow", start=32, end=33, name_ranges=[[32, 6, 32, 12]],
                         defines=["R"], assigned=["R"]))
    other = _write(tmp_path / "repo" / "app" / "other.py", "\nR = 1\n")
    one_r = {"R": [{"kind": "assign", "line": 22, "condition": None, "block_id": None,
                    "from_module": None, "star": False}]}
    two_r = {"R": one_r["R"] * 2}
    ctx = ClassifyContext(
        repo="r", repo_root=str(tmp_path / "repo"), scanned=frozenset({REL, "app/other.py"}),
        typeshed=str(tmp_path / "ts"), env=Env(str(tmp_path / "env"), "empty", "empty", "3.12"),
        dists=[], base_stdlib_dirs=(), peer_roots={}, unit_keys=frozenset({"app"}),
        unit_import_roots={})

    def build(bindings):
        decls = DeclIndex.from_entities(
            {REL: file_record("app.models", "app", [module_class(40, funcs), *classes],
                              bindings=bindings),
             "app/other.py": file_record("app.other", "app", [module_class(2)],
                                         bindings=bindings)})
        model = ClassModel(decls, {(REL, "Proto"): [ClassRef(False, "typing.Protocol")]}, {})
        return decls, model

    locs = {
        "Registry": (models, 2, 6, 2, 14), "Registry2": (models, 5, 6, 5, 15),
        "Holder": (models, 8, 6, 8, 12), "Proto": (models, 12, 6, 12, 11),
        "Session": (models, 15, 6, 15, 13), "Shape": (models, 18, 6, 18, 11),
        "make": (models, 23, 4, 23, 8), "R_bind": (models, 21, 0, 21, 1),
        "R_bind2": (models, 22, 0, 22, 1), "R_other": (other, 1, 0, 1, 1),
        "int": (builtins, 0, 6, 0, 9), "str": (builtins, 2, 6, 2, 9),
        "None": (nonetype, 0, 6, 0, 14), "OrderedDict": (od, 0, 6, 0, 17),
    }
    return {"models": models, "ctx": ctx, "build": build, "locs": locs,
            "one_r": one_r, "two_r": two_r}


def _run(world, session, operand, bindings=None):
    decls, model = world["build"](bindings or world["one_r"])
    return asyncio.run(instance_type(session, world["models"], operand, REL, decls, model,
                                     world["ctx"]))


def _operand(shape="name", text="inst", line=27, col=4):
    return {"role": "receiver", "shape": shape, "text": text, "line": line, "col": col}


REG = ClassRef(True, "Registry", REL)
REG2 = ClassRef(True, "Registry2", REL)


@pytest.mark.parametrize("hover,types,expected", [
    ("(parameter) inst: Registry", ["Registry"], InstanceType("one", (REG,))),
    ("(parameter) inst: Registry", ["Registry2"], InstanceType("unknown")),
    ("(parameter) inst: int", ["int"], InstanceType("unknown")),
    ("(parameter) inst: Proto", ["Proto"], InstanceType("unknown")),
    ("(parameter) inst: Registry", [], InstanceType("unknown")),
    ("(parameter) inst: Registry | Registry2 | None", ["Registry", "Registry2", "None"],
     InstanceType("union", (REG, REG2))),
    ("(parameter) inst: int | str", ["int", "str"], InstanceType("unknown")),
    ("(parameter) inst: type[Registry] | None", ["Registry", "None"], InstanceType("unknown")),
    ("class Registry()", ["Registry"], InstanceType("class_object", (REG,))),
    ("(parameter) inst: type[Registry]", ["Registry"], InstanceType("class_object", (REG,))),
    ("(parameter) inst: type[Proto]", ["Proto"], InstanceType("unknown")),
    ("class OD(...): ...", ["OrderedDict"],
     InstanceType("class_object", (ClassRef(False, "collections.OrderedDict", dist="stdlib"),))),
])
def test_hover_then_type_definition(world, hover, types, expected):
    session = FakeSession(hover={(26, 4): hover},
                          type_definition={(26, 4): [world["locs"][t] for t in types]})
    assert _run(world, session, _operand()) == expected


def test_self_and_cls_come_from_the_enclosing_class(world):
    holder = ClassRef(True, "Holder", REL)
    s = FakeSession(hover={(10, 8): "(parameter) self: Self@Holder"})
    assert _run(world, s, _operand(text="self", line=11, col=8)) == InstanceType("one", (holder,))
    assert all(m != "type_definition" for m, _l, _c in s.calls)
    s = FakeSession(hover={(10, 8): "(parameter) cls: type[Self@Holder]"})
    assert _run(world, s, _operand(text="cls", line=11, col=8)) == InstanceType(
        "class_object", (holder,))
    s = FakeSession(hover={(26, 4): "(parameter) self: Self@Holder"})
    assert _run(world, s, _operand(text="self")) == InstanceType("unknown")


@pytest.mark.parametrize("raw_defs,bindings,line,shape,fixed", [
    (["R_bind"], "one_r", 27, "name", True),
    (["R_bind", "R_bind2"], "one_r", 27, "name", False),
    (["R_bind"], "two_r", 27, "name", False),
    (["R_bind"], "one_r", 27, "attribute_chain", False),
    (["R_bind"], "one_r", 33, "name", False),
    (["R_other"], "one_r", 27, "name", False),
    (["R_bind"], "one_r", 29, "name", False),
])
def test_module_alias_is_fixed_only_with_h5(world, raw_defs, bindings, line, shape, fixed):
    pos = (line - 1, 4)
    session = FakeSession(hover={pos: "(type) R = Registry"},
                          type_definition={pos: [world["locs"]["Registry"]]},
                          definition={pos: [world["locs"][d] for d in raw_defs]})
    got = _run(world, session, _operand(shape=shape, text="R", line=line),
               bindings=world[bindings])
    assert got == InstanceType("class_object", (REG,), fixed_alias=fixed)


@pytest.mark.parametrize("defs,expected", [
    (["Session"], InstanceType("one", (ClassRef(True, "Session", REL),))),
    (["Shape"], InstanceType("unknown")),
    (["make"], InstanceType("unknown")),
    (["Registry", "Registry2"], InstanceType("unknown")),
    (["Proto"], InstanceType("unknown")),
])
def test_constructor_call_operands_need_h3_conditions_1_to_3(world, defs, expected):
    session = FakeSession(definition={(26, 4): [world["locs"][d] for d in defs]})
    assert _run(world, session, _operand(shape="call", text="X()")) == expected


@pytest.mark.parametrize("hover", ["(variable) def loc() -> int", "(function) def fn() -> int",
                                   "(method) def run() -> None", None])
def test_other_hovers_are_unknown_without_more_requests(world, hover):
    session = FakeSession(hover={(26, 4): hover})
    assert _run(world, session, _operand()) == InstanceType("unknown")
    assert [m for m, _l, _c in session.calls] == ["hover"]


def test_other_shapes_and_request_failures(world):
    session = FakeSession()
    assert _run(world, session, _operand(shape="other", text="1", line=None, col=None)) == \
        InstanceType("unknown")
    assert _run(world, session, _operand(shape="other")) == InstanceType("unknown")
    assert session.calls == []
    assert _run(world, FakeSession(error=LspTimeout("slow")), _operand()) == InstanceType(
        "unknown")
    with pytest.raises(LspConnectionError):
        _run(world, FakeSession(error=LspConnectionError("gone")), _operand())
