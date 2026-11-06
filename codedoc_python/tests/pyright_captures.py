"""Capture pyright answers for the frozen fixtures in tests/fixtures/pyright/<version>/.

Run `.venv/bin/python tests/pyright_captures.py --write` after a pyright
upgrade (spec §12: captures are re-taken on every upgrade). The lsp-marked
test in test_lsp_integration.py re-captures and compares with the frozen
files. Paths in location answers are written with the placeholders
{project} (the probe project root) and {typeshed} (pyright's bundled
typeshed-fallback directory).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys

ROOT_NAME = "cap proj #1 100% 会計"
CAPTURED = "2026-10-06"

PROJECT = {
    "app/__init__.py": "",
    "app/hov.py": '''from dataclasses import dataclass
from enum import Enum
from typing import Generic, Protocol, Type, TypeVar

T = TypeVar("T")


@dataclass
class Account:
    owner: str
    balance: int = 0


class Color(Enum):
    RED = 1


class Registry:
    def __call__(self) -> int:
        return 1

    def __getitem__(self, key: int) -> int:
        return key

    @property
    def full(self) -> int:
        return 1

    @classmethod
    def build(cls) -> "Registry":
        return cls()

    def run(self) -> None:
        self()
        self.reg = Registry()
        self.reg()


class Box(Generic[T]):
    def get(self) -> T | None:
        return None


class Other:
    pass


class Proto(Protocol):
    def m(self) -> int: ...


R = Registry
REG = Registry()
reg2 = Registry()


def use(inst: Registry, x: Registry | None, t: Type[Registry], c: type[Registry],
        both: Registry | Other, p: Proto, b: Box[int]) -> None:
    local = Registry
    loc = Registry()
    inst()
    x()
    t()
    c()
    local()
    loc()
    R()
    REG()
    reg2()
    both()
    p.m()
    b.get()
    k = Registry[int]
    g = Registry.full
    h = inst.full
    fn = len
    fn("x")
    print(REG.full, reg2.full, loc.full)
    Account("x")
    Color(1)
    use(inst, x, t, c, both, p, b)
''',
    "app/deco.py": '''import functools


def logged(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        return f(*args, **kwargs)
    return wrapper


def replace(f):
    def other() -> int:
        return 2
    return other


@logged
def new() -> int:
    return 1


@replace
def old() -> None:
    return None


def run() -> None:
    new()
    old()
''',
    "app/ctx.py": '''class Session:
    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def factory() -> Session:
    return Session()


def go() -> None:
    with Session() as s:
        s.__enter__()
    with factory() as t:
        t.__exit__()
''',
    "app/stubbed.py": "def func(x):\n    return x\n",
    "app/stubbed.pyi": "def func(x: int) -> int: ...\n",
    "app/locs.py": '''import collections
import os
from typing import overload

from app import stubbed
from app.hov import Registry


@overload
def conv(x: int) -> int: ...
@overload
def conv(x: str) -> str: ...
def conv(x):
    return x


def redo() -> int:
    return 1


def redo() -> int:
    return 2


try:
    from json import loads
except ImportError:
    def loads(s):
        return s


def main() -> None:
    conv(1)
    redo()
    loads("1")
    os.path.join("a", "b")
    print("x")
    collections.OrderedDict()
    stubbed.func(1)
    Registry().run()
    r = Registry()
    r.run()
''',
    "会計/__init__.py": "",
    "会計/計算.py": '''class 計算機:
    def 合計(self, a: int, b: int) -> int:
        return a + b


def 合計(a: int, b: int) -> int:
    return a + b
''',
    "app/main.py": '''from 会計.計算 import 合計, 計算機

x = 合計(1, 2)
y = 計算機()
z = y.合計(1, 2)
''',
}

# (id, file, line fragment, token, spec_form); spec_form names the spec §5.4 H1 row the capture shows.
HOVERS = [
    ("class_name", "app/hov.py", "R = Registry", "Registry", "class"),
    ("type_alias_module", "app/hov.py", "    R()", "R", "type_alias"),
    ("constant_at_call", "app/hov.py", "    REG()", "REG", "callable_variable"),
    ("module_variable_at_call", "app/hov.py", "    reg2()", "reg2", "callable_variable"),
    ("constant_instance", "app/hov.py", "    print(REG.full", "REG", "instance"),
    ("module_variable_instance", "app/hov.py", "    print(REG.full", "reg2", "instance"),
    ("parameter_instance", "app/hov.py", "    inst()", "inst", "instance"),
    ("parameter_union_none", "app/hov.py", "    x()", "x", "union"),
    ("parameter_union_classes", "app/hov.py", "    both()", "both", "union"),
    ("parameter_typing_Type", "app/hov.py", "    t()", "t", "type_of"),
    ("parameter_builtin_type", "app/hov.py", "    c()", "c", "type_of"),
    ("local_class_alias", "app/hov.py", "    local()", "local", "type_of"),
    ("local_at_call", "app/hov.py", "    loc()", "loc", "callable_variable"),
    ("local_instance", "app/hov.py", "    print(REG.full", "loc", "instance"),
    ("self", "app/hov.py", "        self()", "self", "self"),
    ("self_attribute", "app/hov.py", "        self.reg()", "reg", "instance"),
    ("cls_parameter", "app/hov.py", "        return cls()", "cls", "type_of"),
    ("protocol_parameter", "app/hov.py", "    p.m()", "p", "instance"),
    ("generic_instance", "app/hov.py", "    b.get()", "b", "instance"),
    ("subscripted_class", "app/hov.py", "    k = Registry[int]", "Registry", "class"),
    ("class_level_property", "app/hov.py", "    g = Registry.full", "full", "other"),
    ("instance_property", "app/hov.py", "    h = inst.full", "full", "instance"),
    ("callable_variable", "app/hov.py", '    fn("x")', "fn", "callable_variable"),
    ("function", "app/hov.py", "    use(inst", "use", "function"),
    ("method", "app/locs.py", "    r.run()", "run", "method"),
    ("module", "app/locs.py", "    os.path.join", "os", "module"),
    ("overloaded_stdlib_function", "app/locs.py", "    os.path.join", "join", "function"),
    ("stdlib_class", "app/locs.py", "    collections.OrderedDict()", "OrderedDict", "class"),
    ("decorated_wrapped", "app/deco.py", "    new()", "new", "function"),
    ("decorated_replaced", "app/deco.py", "    old()", "old", "function"),
    ("with_instance", "app/ctx.py", "        s.__enter__()", "s", "instance"),
    ("with_factory_instance", "app/ctx.py", "        t.__exit__()", "t", "instance"),
    ("japanese_class_constructor", "app/main.py", "y = 計算機()", "計算機", "class"),
    ("dataclass_constructor", "app/hov.py", '    Account("x")', "Account", "class"),
    ("enum_call", "app/hov.py", "    Color(1)", "Color", "class"),
    ("japanese_instance", "app/main.py", "z = y.合計", "y", "instance"),
]

# (id, method, file, line fragment, token)
LOCATIONS = [
    ("overloads_stdlib", "definition", "app/locs.py", "    os.path.join", "join"),
    ("builtin_print", "definition", "app/locs.py", '    print("x")', "print"),
    ("in_repo_overloads", "definition", "app/locs.py", "    conv(1)", "conv"),
    ("redefinition", "definition", "app/locs.py", "    redo()", "redo"),
    ("conditional_import", "definition", "app/locs.py", '    loads("1")', "loads"),
    ("stub_and_source", "definition", "app/locs.py", "    stubbed.func(1)", "func"),
    ("stdlib_class", "definition", "app/locs.py", "    collections.OrderedDict()", "OrderedDict"),
    ("method_on_variable", "definition", "app/locs.py", "    r.run()", "run"),
    ("method_on_constructor", "definition", "app/locs.py", "    Registry().run()", "run"),
    ("constructor", "definition", "app/locs.py", "    Registry().run()", "Registry"),
    ("import_module_token", "definition", "app/locs.py", "from app import stubbed", "stubbed"),
    ("variable_target", "definition", "app/hov.py", "    loc()", "loc"),
    ("parameter_target", "definition", "app/hov.py", "    inst()", "inst"),
    ("japanese_function", "definition", "app/main.py", "x = 合計(1, 2)", "合計"),
    ("japanese_method", "definition", "app/main.py", "z = y.合計(1, 2)", "合計"),
    ("typedef_self", "typeDefinition", "app/hov.py", "        self()", "self"),
    ("typedef_instance", "typeDefinition", "app/main.py", "z = y.合計", "y"),
    ("typedef_call_callee", "typeDefinition", "app/main.py", "y = 計算機()", "計算機"),
    ("typedef_class_alias", "typeDefinition", "app/hov.py", "    R()", "R"),
    ("typedef_type_parameter", "typeDefinition", "app/hov.py", "    c()", "c"),
]


def position(source: str, fragment: str, token: str) -> tuple[int, int]:
    """0-based (line, UTF-16 column) of token inside the first line containing fragment."""
    for i, line in enumerate(source.split("\n")):
        start = line.find(fragment)
        if start >= 0:
            col = line.index(token, start)
            return i, len(line[:col].encode("utf-16-le")) // 2
    raise ValueError(f"{fragment!r} not found")


def build_project(workdir: str) -> tuple[str, str]:
    """Write the probe project, an empty env and a pyright config; return (project root, config dir)."""
    root = os.path.join(workdir, ROOT_NAME)
    for rel, text in PROJECT.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    lsp_dir = os.path.join(workdir, "out dir", "lsp")
    env_dir = os.path.join(lsp_dir, "empty-env-3.12")
    os.makedirs(os.path.join(env_dir, "lib", "python3.12", "site-packages"), exist_ok=True)
    with open(os.path.join(env_dir, "pyvenv.cfg"), "w", encoding="utf-8") as f:
        f.write("version = 3.12.0\n")
    config_dir = os.path.join(lsp_dir, "g1")
    os.makedirs(config_dir, exist_ok=True)
    rel_root = os.path.relpath(root, config_dir)
    config = {"include": [rel_root],
              "executionEnvironments": [{"root": rel_root, "extraPaths": []}],
              "pythonVersion": "3.12", "pythonPlatform": "Linux",
              "venvPath": "..", "venv": "empty-env-3.12"}
    with open(os.path.join(config_dir, "pyrightconfig.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=1)
    return root, config_dir


def _placeholder(path: str, root: str) -> str:
    root = os.path.realpath(root)
    if path == root or path.startswith(root + os.sep):
        return "{project}" + path[len(root):]
    marker = os.sep + "typeshed-fallback"
    if marker in path:
        return "{typeshed}" + path[path.index(marker) + len(marker):]
    return path


async def capture(command: list[str], workdir: str) -> dict:
    """Run pyright on the probe project and return {"hover_forms": ..., "locations": ...}."""
    from graph_generator.lsp_client import path_to_uri
    from graph_generator.py_model import Env, SessionGroup
    from graph_generator.py_session import PyrightSession, hover_first_line

    root, config_dir = build_project(workdir)
    env = Env(prefix=os.path.join(os.path.dirname(config_dir), "empty-env-3.12"), kind="empty",
              source="empty", python_version="3.12")
    group = SessionGroup(group_id="g1", env=env, python_version="3.12", units=["cap"],
                         exec_envs=[], config_dir=config_dir, files=sorted(PROJECT))
    session = PyrightSession(group, command=command, index_timeout=120, request_timeout=60)
    await session.start()
    hovers, locations = [], []
    try:
        for rel, text in PROJECT.items():
            if rel.endswith(".py"):
                await session.open(os.path.join(root, rel), text)
        for ident, rel, fragment, token, form in HOVERS:
            line, col = position(PROJECT[rel], fragment, token)
            raw = await session._client.request("textDocument/hover", {
                "textDocument": {"uri": path_to_uri(os.path.join(root, rel))},
                "position": {"line": line, "character": col}})
            value = ((raw or {}).get("contents") or {}).get("value")
            hovers.append({"id": ident, "file": rel, "line": line, "character": col,
                           "token": token, "spec_form": form, "value": value,
                           "first_line": hover_first_line(raw)})
        for ident, method, rel, fragment, token in LOCATIONS:
            line, col = position(PROJECT[rel], fragment, token)
            path = os.path.join(root, rel)
            call = session.definition if method == "definition" else session.type_definition
            result = [[_placeholder(p, root), *rest] for p, *rest in await call(path, line, col)]
            locations.append({"id": ident, "method": method, "file": rel, "line": line,
                              "character": col, "token": token, "result": result})
    finally:
        await session.stop()
    meta = {"pyright": session.version, "captured": CAPTURED, "python_version": "3.12",
            "platform": "Linux", "project_root": ROOT_NAME}
    return {"hover_forms": {**meta, "project": PROJECT, "hovers": hovers},
            "locations": {**meta, "project": PROJECT, "locations": locations}}


def pyright_command() -> list[str]:
    """pyright-langserver next to this interpreter (the tool venv), else on PATH."""
    exe = (shutil.which("pyright-langserver", path=os.path.dirname(sys.executable))
           or shutil.which("pyright-langserver"))
    if exe is None:
        raise RuntimeError("pyright-langserver not found; install pyright[nodejs]==1.1.414")
    return [exe, "--stdio"]


def main() -> None:
    import tempfile
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with tempfile.TemporaryDirectory() as workdir:
        data = asyncio.run(capture(pyright_command(), workdir))
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pyright",
                       data["hover_forms"]["pyright"])
    if "--write" in sys.argv:
        os.makedirs(out, exist_ok=True)
        for name in ("hover_forms", "locations"):
            with open(os.path.join(out, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(data[name], f, ensure_ascii=False, indent=1)
                f.write("\n")
        print(f"wrote {out}")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
