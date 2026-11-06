"""Shared repo for the BindingIndex and gate tests of sub-plan 07.

app.reexp binds Path in try/except (from app.fastpath / app.slowpath);
app.usepath imports it; app.markup defines escape() before a star import
from app._cext, which has no source; app.plat splits run() by platform;
app.types imports Model only under TYPE_CHECKING.
"""
from __future__ import annotations

from rules_support import World, binding, file_rec, imp, klass, member, method, module_class

from graph_generator.py_gates import record_site
from graph_generator.py_model import SiteRecord


def path_class(module):
    return file_rec(module, classes=[
        module_class(),
        klass("Path", line=1, end_line=3, members=[method("Path.walk", line=2)])],
        bindings={"Path": [binding("class", 1)]})


def conditional_world(tmp_path, extra=None, peers=None):
    entities = {
        "app/__init__.py": file_rec("app"),
        "app/fastpath.py": path_class("app.fastpath"),
        "app/slowpath.py": path_class("app.slowpath"),
        "app/reexp.py": file_rec("app.reexp", bindings={"Path": [
            binding("import", 2, block_id="try@1", from_module="app.fastpath", imported="Path"),
            binding("import", 4, block_id="except@1:0", from_module="app.slowpath",
                    imported="Path")]},
            imports=[imp("from", "app.fastpath", [("Path", None)], 2, context="try",
                         block_id="try@1"),
                     imp("from", "app.slowpath", [("Path", None)], 4, context="try",
                         block_id="except@1:0")]),
        "app/usepath.py": file_rec("app.usepath", classes=[
            module_class([member("g", line=4, params=("q",))])],
            bindings={"Path": [binding("import", 1, from_module="app.reexp", imported="Path")],
                      "p": [binding("assign", 2)], "g": [binding("def", 4)]},
            imports=[imp("from", "app.reexp", [("Path", None)], 1)]),
        "app/markup.py": file_rec("app.markup", classes=[
            module_class([member("escape", line=1, params=("s",)),
                          member("unescape", line=8, params=("s",))])],
            bindings={"escape": [binding("def", 1)], "unescape": [binding("def", 8)],
                      "*": [binding("star_import", 4, block_id="try@3", from_module="app._cext")]},
            imports=[imp("from", "app._cext", [("*", None)], 4, level=1, context="try",
                         block_id="try@3")]),
        "app/main.py": file_rec("app.main", bindings={
            "escape": [binding("import", 1, from_module="app.markup", imported="escape")],
            "unescape": [binding("import", 1, from_module="app.markup", imported="unescape")]},
            imports=[imp("from", "app.markup", [("escape", None), ("unescape", None)], 1)]),
        "app/winimpl.py": file_rec("app.winimpl", classes=[
            module_class([member("run", line=1)])], bindings={"run": [binding("def", 1)]}),
        "app/posiximpl.py": file_rec("app.posiximpl", classes=[
            module_class([member("run", line=1)])], bindings={"run": [binding("def", 1)]}),
        "app/plat.py": file_rec("app.plat", bindings={
            "sys": [binding("import", 1, module="sys")],
            "run": [binding("import", 3, block_id="if@2:0", condition='sys.platform == "win32"',
                            from_module="app.winimpl", imported="run"),
                    binding("import", 5, block_id="if@2:else",
                            condition='not (sys.platform == "win32")',
                            from_module="app.posiximpl", imported="run")]},
            imports=[imp("import", "sys", [("sys", None)], 1),
                     imp("from", "app.winimpl", [("run", None)], 3, context="if",
                         condition='sys.platform == "win32"', block_id="if@2:0"),
                     imp("from", "app.posiximpl", [("run", None)], 5, context="if",
                         condition='not (sys.platform == "win32")', block_id="if@2:else")]),
        "app/models.py": file_rec("app.models", classes=[
            module_class(), klass("Model", line=1, end_line=2)],
            bindings={"Model": [binding("class", 1)]}),
        "app/types.py": file_rec("app.types", bindings={
            "TYPE_CHECKING": [binding("import", 1, from_module="typing", imported="TYPE_CHECKING")],
            "Model": [binding("import", 3, block_id="if@2:0", condition="TYPE_CHECKING",
                              from_module="app.models", imported="Model")]},
            imports=[imp("from", "typing", [("TYPE_CHECKING", None)], 1),
                     imp("from", "app.models", [("Model", None)], 3, context="type_checking",
                         condition="TYPE_CHECKING", block_id="if@2:0")]),
    }
    entities.update(extra or {})
    return World(tmp_path, entities, peers=peers)


def tgt(w, relpath, qualname):
    """The Target pyright's answer maps to for a class or member of the world."""
    for c in w.entities[relpath]["classes"]:
        if c["qualname"] == qualname and c["kind"] != "module":
            r = c["name_ranges"][0]
            return w.decls.target(w.decls.at(relpath, r[0] - 1, r[1]))
        for m in c["members"]:
            if m["qualname"] == qualname:
                r = m["name_ranges"][0]
                return w.decls.target(w.decls.at(relpath, r[0] - 1, r[1]))
    raise KeyError(qualname)


def quals(targets):
    """(relpath, qualname) of the graph targets, sorted; pseudo targets are left out."""
    return sorted((t.relpath, t.qualname) for t in targets if t.relpath)


def resolved(w, relpath, caller, target, s, via="lsp", **kw):
    return SiteRecord(site=record_site(w.entities[relpath], w.decls.member(relpath, caller), s),
                      status="resolved", via=via, target=target, **kw)
