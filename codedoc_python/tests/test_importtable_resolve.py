"""Import-table mode: resolve through unconditional in-repo imports only (spec §5.9)."""
import pytest
from rules_support import binding, file_rec, imp, klass, member, method, module_class, site
from table_world import MAIN, resolve, table_world

from graph_generator.py_gates import apply_gates


@pytest.mark.parametrize("name, line, col, expected", [
    ("helper", 18, 4, ("resolved", "app/src/app/util.py", "helper")),
    ("Tool", 19, 4, ("resolved", "app/src/app/util.py", "Tool.__init__")),
    ("compute", 26, 4, ("resolved", "lib/src/lib/core.py", "compute")),
    ("reexported", 27, 4, ("resolved", "app/src/app/impl.py", "reexported")),
])
def test_resolve_through_unconditional_imports(tmp_path, name, line, col, expected):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "run", site(name=name, line=line, col=col))
    assert (rec.status, rec.target.relpath, rec.target.qualname) == expected
    assert rec.via == "import-table"


@pytest.mark.parametrize("name, line", [
    ("wrapped", 20), ("cond_fn", 21), ("star_fn", 31), ("extra", 31)])
def test_rebinding_conditional_binding_and_star_imports_stay_unresolved(tmp_path, name, line):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "run", site(name=name, line=line, col=4))
    assert (rec.status, rec.reason, rec.target) == ("unresolved", "no-answer", None)


def test_module_getattr_on_the_way_is_unresolved(tmp_path):
    extra = {"lib/src/lib/core.py": file_rec("lib.core", unit="lib", classes=[module_class(
        [member("compute", line=1), member("__getattr__", line=3, params=("name",))])],
        bindings={"compute": [binding("def", 1)], "__getattr__": [binding("def", 3)]})}
    w, table = table_world(tmp_path, extra=extra)
    rec = resolve(w, table, "run", site(name="compute", line=26, col=4))
    assert (rec.status, rec.reason) == ("unresolved", "no-answer")


def test_scope_check_parameter_shadows_module_import(tmp_path):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "g", site(name="f", line=11, col=4))
    assert (rec.status, rec.reason) == ("unresolved", "shadowed")
    local_var = resolve(w, table, "run", site(name="m", line=30, col=8, dotted="obj.m",
                                               receiver="obj", receiver_pos=[30, 4]))
    assert (local_var.status, local_var.reason) == ("unresolved", "shadowed")


def test_scope_check_local_import_is_resolved_unless_rebound(tmp_path):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "h", site(name="lh", line=15, col=4))
    assert (rec.status, rec.target.qualname) == ("resolved", "helper")
    rebound = resolve(w, table, "k", site(name="lh2", line=37, col=4))
    assert (rebound.status, rebound.reason) == ("unresolved", "shadowed")


def test_scope_check_ignores_an_import_inside_a_nested_def(tmp_path):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "outer", site(name="lh3", line=44, col=4))
    assert (rec.status, rec.reason, rec.target) == ("unresolved", "shadowed", None)


def test_scope_check_ignores_a_type_checking_import_in_a_function(tmp_path):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "tc", site(name="lh4", line=49, col=4))
    assert (rec.status, rec.reason, rec.target) == ("unresolved", "shadowed", None)


def test_global_rebinding_in_a_function_blocks_resolution(tmp_path):
    def glob(swap_locals):
        return {"app/src/app/glob.py": file_rec("app.glob", classes=[module_class([
            member("use", line=3, end_line=4),
            member("swap", line=6, end_line=8, local_names=swap_locals)])],
            bindings={"helper": [binding("import", 1, from_module="app.util", imported="helper")],
                      "use": [binding("def", 3)], "swap": [binding("def", 6)]},
            imports=[imp("from", "app.util", [("helper", None)], 1)])}

    rel = "app/src/app/glob.py"
    w, table = table_world(tmp_path, extra=glob(("helper",)))
    rec = table.resolve(rel, w.decls.member(rel, "use"), site(name="helper", line=4, col=4))
    assert (rec.status, rec.reason) == ("unresolved", "no-answer")
    w2, table2 = table_world(tmp_path / "plain", extra=glob(()))
    rec2 = table2.resolve(rel, w2.decls.member(rel, "use"), site(name="helper", line=4, col=4))
    assert (rec2.status, rec2.target.qualname) == ("resolved", "helper")


@pytest.mark.parametrize("dotted, line, dist, evidence", [
    ("yaml.safe_load", 22, "pyyaml", "declared-dependency"),
    ("json.dumps", 25, "stdlib", "name"),
    ("thing", 32, None, "unattributed"),
])
def test_labels_in_import_table_mode(tmp_path, dotted, line, dist, evidence):
    w, table = table_world(tmp_path)
    s = site(name=dotted.split(".")[-1], line=line, col=4, dotted=dotted)
    rec = resolve(w, table, "run", s)
    assert (rec.status, rec.external.dist, rec.external.evidence, rec.via) == (
        "external", dist, evidence, "import-table")


def test_builtin_name_in_import_table_mode(tmp_path):
    w, table = table_world(tmp_path)
    assert resolve(w, table, "run", site(name="len", line=28, col=4)).status == "builtin"


def test_duplicate_package_is_ambiguous(tmp_path):
    w, table = table_world(tmp_path, duplicates={"app": {"app.util": ["unit:app", "unit:lib"]}})
    rec = resolve(w, table, "run", site(name="helper", line=18, col=4))
    assert (rec.status, rec.reason) == ("ambiguous", "duplicate-package")


def test_import_sites_resolve_to_the_module(tmp_path):
    w, table = table_world(tmp_path)
    mod = resolve(w, table, "<module>", site("import", name="util", line=1, col=9))
    assert (mod.status, mod.target.kind, mod.target.relpath) == (
        "resolved", "module", "app/src/app/util.py")
    std = resolve(w, table, "<module>", site("import", name="json", line=5, col=7))
    assert (std.status, std.external.dist) == ("external", "stdlib")


def test_h3_external_base_gives_class_target(tmp_path):
    extra = {"app/src/app/handlers.py": file_rec("app.handlers", classes=[
        module_class([member("make", line=6, end_line=7)]),
        klass("Handler", line=2, end_line=4, bases=["BaseRequestHandler"],
              members=[method("Handler.__init__", line=3)])],
        bindings={"BaseRequestHandler": [binding("import", 1, from_module="socketserver",
                                                 imported="BaseRequestHandler")],
                  "Handler": [binding("class", 2)], "make": [binding("def", 6)]},
        imports=[imp("from", "socketserver", [("BaseRequestHandler", None)], 1)])}
    w, table = table_world(tmp_path, extra=extra)
    rel = "app/src/app/handlers.py"
    rec = table.resolve(rel, w.decls.member(rel, "make"), site(name="Handler", line=7, col=4))
    assert (rec.status, rec.target.kind, rec.target.qualname) == ("resolved", "class", "Handler")


def test_gates_apply_to_import_table_records(tmp_path):
    extra = {"app/src/app/compat.py": file_rec("app.compat", bindings={"reexported": [
        binding("import", 2, block_id="try@1", from_module="app.impl", imported="reexported"),
        binding("import", 4, block_id="except@1:0", from_module="app.slow", imported="reexported")]}),
        "app/src/app/slow.py": file_rec("app.slow", classes=[module_class(
            [member("reexported", line=1)])], bindings={"reexported": [binding("def", 1)]})}
    w, table = table_world(tmp_path, extra=extra)
    s = site(name="reexported", line=27, col=4)
    rec = resolve(w, table, "run", s)
    assert rec.status == "resolved"
    gated = apply_gates(rec, s, MAIN, w.gate_ctx())
    assert (gated.status, gated.reason) == ("ambiguous", "conditional-binding")


def test_resolve_decorator(tmp_path):
    extra = {"app/src/app/deco.py": file_rec("app.deco", classes=[module_class(
        [member("register", line=2, params=("fn",))])],
        bindings={"functools": [binding("import", 1, module="functools")],
                  "register": [binding("def", 2)]})}
    extra["app/src/app/starred.py"] = file_rec("app.starred", bindings={
        "*": [binding("star_import", 1, from_module="app._native")]})
    w, table = table_world(tmp_path, extra=extra)
    rel = "app/src/app/deco.py"
    assert table.resolve_decorator(rel, {"text": "functools.lru_cache(maxsize=1)"}) == \
        "functools.lru_cache"
    assert table.resolve_decorator("app/src/app/starred.py", {"text": "staticmethod"}) is None
    assert table.resolve_decorator(rel, {"text": "register"}).qualname == "register"
    assert table.resolve_decorator(rel, {"text": "staticmethod"}) == "builtins.staticmethod"
    assert table.resolve_decorator(rel, {"text": "unknown_name"}) is None


def test_class_body_binding_shadows_the_module_import(tmp_path):
    extra = {"app/src/app/kls.py": file_rec("app.kls", classes=[
        module_class(), klass("K", line=2, end_line=4, assigned=["helper"])],
        bindings={"helper": [binding("import", 1, from_module="app.util", imported="helper")],
                  "K": [binding("class", 2)]},
        imports=[imp("from", "app.util", [("helper", None)], 1)])}
    w, table = table_world(tmp_path, extra=extra)
    rel = "app/src/app/kls.py"
    mod = w.decls.member(rel, "<module>")
    in_class = site(name="helper", line=4, col=4, class_body="K")
    assert (table.resolve(rel, mod, in_class).reason, table.label_empty(rel, mod, in_class).status) == (
        "shadowed", "unresolved")
    at_module = site(name="helper", line=6, col=0)
    assert table.resolve(rel, mod, at_module).target.qualname == "helper"
