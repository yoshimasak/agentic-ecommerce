"""Real-pyright check of the facts sub-plan 06 relies on (pyright 1.1.414)."""
import asyncio
import json
import os
import sys

import pytest

from graph_generator.py_classify import ClassifyContext, DeclIndex, classify, external_fq, \
    normalize_locations
from graph_generator.py_model import Env, SessionGroup
from graph_generator.py_semantics import parse_hover
from graph_generator.py_session import PyrightSession
from tests.decl_builders import file_record, member, module_class

SRC = '''import collections.abc
import functools
from typing import Generic, Protocol, TypeVar, overload

T = TypeVar("T")


class Box(Generic[T]):
    pass


class Shape(Protocol):
    def area(self) -> float: ...


class Table(collections.abc.Mapping):
    pass


class Bag(collections.abc.Set):
    pass


class Person:
    @property
    def name(self) -> str:
        return "n"

    @name.setter
    def name(self, value: str) -> None:
        pass

    @functools.lru_cache
    def age(self) -> int:
        self.age()
        return 1

    @classmethod
    def build(cls) -> "Person":
        return cls()


@overload
def parse(x: int) -> int: ...
@overload
def parse(x: str) -> str: ...
def parse(x):
    return x


P = Person


def use(p: Person, u: Person | Box[int]) -> None:
    p.age()
    u.age()
    P()
    parse(1)
    len("x")
'''


def _pos(text: str, nth: int = 0) -> tuple[int, int]:
    """0-based (line, col) of the nth occurrence of a marker 'text' (col of its first char)."""
    lines = SRC.split("\n")
    hits = [(i, ln.index(text)) for i, ln in enumerate(lines) if text in ln]
    return hits[nth]


def _at(text: str, token: str, nth: int = 0) -> tuple[int, int]:
    line0, col0 = _pos(text, nth)
    return line0, col0 + text.index(token)


@pytest.mark.lsp
def test_pyright_facts_that_classification_and_h1_rely_on(tmp_path):
    proj = tmp_path / "proj" / "app"
    proj.mkdir(parents=True)
    path = str(proj / "sem.py")
    (proj / "sem.py").write_text(SRC, encoding="utf-8")
    env_dir = tmp_path / "env"
    (env_dir / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    (env_dir / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "pyrightconfig.json").write_text(json.dumps({
        "include": ["../proj"], "pythonVersion": "3.12", "pythonPlatform": "Linux",
        "venvPath": str(tmp_path), "venv": "env"}), encoding="utf-8")
    env = Env(str(env_dir), "empty", "empty", "3.12",
              site_packages=(str(env_dir / "lib" / "python3.12" / "site-packages"),))
    group = SessionGroup("g1", env, "3.12", ["app"], [], str(cfg), ["app/sem.py"])
    command = [sys.executable, "-m", "pyright.langserver", "--stdio"]

    async def probe():
        session = PyrightSession(group, command=command, index_timeout=120, request_timeout=30)
        await session.start()
        try:
            await session.open(path, SRC)
            out = {"version": session.version}
            for key, (text, token, nth) in {
                "generic": ("class Box(Generic[T])", "Generic", 0),
                "protocol": ("class Shape(Protocol)", "Protocol", 0),
                "mapping": ("(collections.abc.Mapping)", "Mapping", 0),
                "set": ("(collections.abc.Set)", "Set", 0),
                "lru_cache": ("@functools.lru_cache", "lru_cache", 0),
                "setter": ("@name.setter", "setter", 0),
                "overload_call": ("parse(1)", "parse", 0),
                "len": ('len("x")', "len", 0),
            }.items():
                out[key] = await session.definition(path, *_at(text, token, nth))
            for key, (text, token, nth) in {
                "h_instance": ("p.age()", "p", 0),
                "h_union": ("u.age()", "u", 0),
                "h_alias": ("    P()", "P", 0),
                "h_self": ("self.age()", "self", 0),
                "h_cls": ("return cls()", "cls", 0),
            }.items():
                out[key] = await session.hover(path, *_at(text, token, nth))
            out["td_self"] = await session.type_definition(path, *_at("self.age()", "self"))
            return out
        finally:
            await session.stop()

    out = asyncio.run(probe())
    assert out["version"] == "1.1.414"
    typeshed = out["len"][0][0].split(os.sep + "stdlib" + os.sep)[0]
    ctx = ClassifyContext(
        repo="r", repo_root=str(tmp_path / "proj"), scanned=frozenset({"app/sem.py"}),
        typeshed=typeshed, env=env, dists=[], base_stdlib_dirs=(), peer_roots={},
        unit_keys=frozenset({"app"}), unit_import_roots={"app": (str(tmp_path / "proj"),)})
    lines = SRC.split("\n")
    parse_lines = [i + 1 for i, ln in enumerate(lines) if ln.startswith("def parse(")]
    parse = member("parse", kind="function", start=parse_lines[-1], end=parse_lines[-1] + 1,
                   ranges=[[n, 4, n, 9] for n in parse_lines])
    decls = DeclIndex.from_entities(
        {"app/sem.py": file_record("app.sem", "app", [module_class(len(lines), [parse])])})

    def fq_of(key: str) -> list[str | None]:
        return [external_fq(classify(loc, ctx), ctx)
                for loc in normalize_locations(out[key], decls, ctx)]

    assert fq_of("generic") == ["typing.Generic"]
    assert fq_of("protocol") == ["typing.Protocol"]
    assert fq_of("mapping") == ["typing.Mapping"]
    assert fq_of("set") == ["typing.AbstractSet"]
    assert len(out["lru_cache"]) == 2 and fq_of("lru_cache") == ["functools.lru_cache"]
    assert out["setter"] == []
    assert len(out["overload_call"]) == 3
    assert len(normalize_locations(out["overload_call"], decls, ctx)) == 1
    assert classify(out["len"][0], ctx).kind == "builtin"
    assert parse_hover(out["h_instance"]).kind == "instance"
    assert parse_hover(out["h_union"]).kind == "union"
    assert parse_hover(out["h_alias"]).kind == "alias"
    assert parse_hover(out["h_self"]).kind == "self"
    assert parse_hover(out["h_cls"]).types == ("Self@Person",)
    td = classify(out["td_self"][0], ctx)
    assert decls.at(td.relpath, td.line0, td.col0).kind == "value"
