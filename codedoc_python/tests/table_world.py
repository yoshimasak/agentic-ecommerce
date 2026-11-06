"""Shared repo for the py_importtable tests of sub-plan 07.

app (import root app/src, depends on lib) declares pyyaml and requests. Its
first visible root is an env site-packages that also provides `shadowpkg`.
app.util binds `wrapped` twice and `cond_fn` in try/except; app.starry binds
star_fn before a star import from app._native, which has no source.
"""
from __future__ import annotations

import os

from rules_support import World, binding, file_rec, imp, klass, member, method, module_class

from graph_generator.py_importtable import ImportTable
from graph_generator.py_model import Discovery, Unit

MAIN = "app/src/app/main.py"
MAIN_SRC = """from app.util import helper, Tool, wrapped, cond_fn, f, extra
import yaml
import requests
import mystery
import json
from lib.core import compute
from app import reexported
from shadowpkg import thing
from app.starry import star_fn
def g(f):
    f()

def h():
    from app.util import helper as lh
    lh()

def run():
    helper()
    Tool()
    wrapped()
    cond_fn()
    yaml.safe_load("")
    requests.get("")
    mystery.x()
    json.dumps({})
    compute()
    reexported()
    len([])
    obj = Tool()
    obj.m()
    star_fn()
    thing()

def k():
    from app.util import helper as lh2
    lh2 = wrap(lh2)
    lh2()

def outer():
    lh3 = make()
    def inner():
        from app.util import helper as lh3
        return lh3
    lh3()

def tc():
    if TYPE_CHECKING:
        from app.util import helper as lh4
    lh4()
"""
UTIL_NAMES = ["helper", "Tool", "wrapped", "cond_fn", "f", "extra"]


def _main_rec():
    b = {n: [binding("import", 1, from_module="app.util", imported=n)] for n in UTIL_NAMES}
    b.update({m: [binding("import", line, module=m)]
              for line, m in [(2, "yaml"), (3, "requests"), (4, "mystery"), (5, "json")]})
    b["compute"] = [binding("import", 6, from_module="lib.core", imported="compute")]
    b["reexported"] = [binding("import", 7, from_module="app", imported="reexported")]
    b["thing"] = [binding("import", 8, from_module="shadowpkg", imported="thing")]
    b["star_fn"] = [binding("import", 9, from_module="app.starry", imported="star_fn")]
    b.update({n: [binding("def", line)]
              for n, line in [("g", 10), ("h", 13), ("run", 17), ("k", 34), ("outer", 39),
                              ("tc", 46)]})
    imports = [imp("from", "app.util", [(n, None) for n in UTIL_NAMES], 1),
               imp("import", "yaml", [("yaml", None)], 2),
               imp("import", "requests", [("requests", None)], 3),
               imp("import", "mystery", [("mystery", None)], 4),
               imp("import", "json", [("json", None)], 5),
               imp("from", "lib.core", [("compute", None)], 6),
               imp("from", "app", [("reexported", None)], 7),
               imp("from", "shadowpkg", [("thing", None)], 8),
               imp("from", "app.starry", [("star_fn", None)], 9),
               imp("from", "app.util", [("helper", "lh")], 14, context="function"),
               imp("from", "app.util", [("helper", "lh2")], 35, context="function"),
               imp("from", "app.util", [("helper", "lh3")], 42, context="function"),
               imp("from", "app.util", [("helper", "lh4")], 48, context="function",
                   condition="TYPE_CHECKING", block_id="if@47:0", type_checking=True)]
    return file_rec("app.main", classes=[module_class([
        member("g", line=10, params=("f",), end_line=11),
        member("h", line=13, end_line=15, local_names=("lh",)),
        member("run", line=17, end_line=32, local_names=("obj",)),
        member("k", line=34, end_line=37, local_names=("lh2",)),
        member("outer", line=39, end_line=44, local_names=("lh3", "inner")),
        member("outer.<locals>.inner", line=41, col=8, end_line=43, local_names=("lh3",)),
        member("tc", line=46, end_line=49, local_names=("lh4",))])],
        bindings=b, imports=imports)


def table_world(tmp_path, *, duplicates=None, extra=None):
    entities = {
        "app/src/app/__init__.py": file_rec("app", bindings={
            "reexported": [binding("import", 1, from_module="app.impl", imported="reexported")]},
            imports=[imp("from", "app.impl", [("reexported", None)], 1)]),
        "app/src/app/impl.py": file_rec("app.impl", classes=[module_class(
            [member("reexported", line=1)])], bindings={"reexported": [binding("def", 1)]}),
        "app/src/app/util.py": file_rec("app.util", classes=[
            module_class([member("helper", line=1), member("wrapped", line=6),
                          member("cond_fn", line=10, col=8), member("f", line=14)]),
            klass("Tool", line=3, end_line=4, members=[method("Tool.__init__", line=4)])],
            bindings={"helper": [binding("def", 1)], "Tool": [binding("class", 3)],
                      "wrapped": [binding("def", 6), binding("assign", 7)],
                      "cond_fn": [binding("def", 10, block_id="try@9"),
                                  binding("assign", 12, block_id="except@9:0")],
                      "f": [binding("def", 14)],
                      "*": [binding("star_import", 15, from_module="app.extras")]},
            imports=[imp("from", "app.extras", [("*", None)], 15)]),
        "app/src/app/extras.py": file_rec("app.extras", classes=[module_class(
            [member("extra", line=1)])], bindings={"extra": [binding("def", 1)]}),
        "app/src/app/starry.py": file_rec("app.starry", classes=[module_class(
            [member("star_fn", line=1)])], bindings={
                "star_fn": [binding("def", 1)],
                "*": [binding("star_import", 2, from_module="app._native")]},
            imports=[imp("from", "app._native", [("*", None)], 2, level=1)]),
        "app/src/shadowpkg/__init__.py": file_rec("shadowpkg", classes=[module_class(
            [member("thing", line=1)])], bindings={"thing": [binding("def", 1)]}),
        "lib/src/lib/__init__.py": file_rec("lib", unit="lib"),
        "lib/src/lib/core.py": file_rec("lib.core", unit="lib", classes=[module_class(
            [member("compute", line=1)])], bindings={"compute": [binding("def", 1)]}),
        MAIN: _main_rec(),
    }
    entities.update(extra or {})
    w = World(tmp_path, entities, sources={MAIN: MAIN_SRC})
    site_pkgs = os.path.join(w.root, "env", "site-packages")
    os.makedirs(os.path.join(site_pkgs, "shadowpkg"))
    open(os.path.join(site_pkgs, "shadowpkg", "__init__.py"), "w").close()
    units = [Unit(key="app", display_name="app", root="app", managers=("uv",),
                  import_roots=("app/src",), in_repo_deps=("lib",),
                  declared_deps=("pyyaml", "requests")),
             Unit(key="lib", display_name="lib", root="lib", managers=("uv",),
                  import_roots=("lib/src",))]
    disc = Discovery(repo="repo", repo_root=w.root, units=units,
                     unit_of_file={rel: rec["unit"] for rel, rec in entities.items()},
                     envs={}, python_version="3.12", python_version_known=True, platform="Linux")
    table = ImportTable(
        disc, entities, w.decls, stdlib=frozenset({"json", "os", "sys", "functools"}),
        stub_dists={"pyyaml": frozenset({"yaml"})},
        visible_roots={"app": [site_pkgs, os.path.join(w.root, "app/src"), "lib/src"],
                       "lib": ["lib/src"]},
        duplicates=duplicates or {})
    return w, table


def resolve(w, table, caller, s, mode="resolve"):
    member_ = w.decls.member(MAIN, caller)
    return getattr(table, mode)(MAIN, member_, s)
