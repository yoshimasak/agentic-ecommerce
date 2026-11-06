"""BindingIndex alias chains: from-imports, import M + M.N, __init__ re-exports, star imports."""
from gate_worlds import conditional_world, quals
from rules_support import World, binding, file_rec, imp, member, module_class

from graph_generator.py_gates import record_site


def test_alias_chain_follows_from_import_to_the_conditional_reexport(tmp_path):
    w = conditional_world(tmp_path)
    steps = w.bindings.alias_chain("app/usepath.py", "Path")
    assert [(s["relpath"], s["name"]) for s in steps] == [
        ("app/usepath.py", "Path"), ("app/reexp.py", "Path")]
    assert steps[-1]["conditional"] and steps[-1]["end"] == "conditional"
    assert quals(steps[-1]["alternatives"]) == [("app/fastpath.py", "Path"),
                                                ("app/slowpath.py", "Path")]


def test_alias_chain_import_module_then_attribute_and_init_reexport(tmp_path):
    w = World(tmp_path, {
        "pkg/__init__.py": file_rec("pkg", bindings={
            "helper": [binding("import", 1, from_module="pkg.impl", imported="helper")]},
            imports=[imp("from", "pkg.impl", [("helper", None)], 1, level=1)]),
        "pkg/impl.py": file_rec("pkg.impl", classes=[module_class([member("helper", line=1)])],
                                bindings={"helper": [binding("def", 1)]}),
        "pkg/sub.py": file_rec("pkg.sub", classes=[module_class([member("tool", line=1)])],
                               bindings={"tool": [binding("def", 1)]}),
        "use.py": file_rec("use", bindings={"pkg": [binding("import", 1, module="pkg")]},
                           imports=[imp("import", "pkg.sub", [("pkg.sub", None)], 1)]),
    })
    via_init = w.bindings.alias_chain("use.py", "pkg.helper")
    assert [s["relpath"] for s in via_init] == ["use.py", "pkg/__init__.py", "pkg/impl.py"]
    assert via_init[-1]["end"] == "def"
    assert via_init[-1]["target"].qualname == "helper"
    via_sub = w.bindings.alias_chain("use.py", "pkg.sub.tool")
    assert [s["relpath"] for s in via_sub] == ["use.py", "pkg/__init__.py", "pkg/sub.py"]
    assert (via_sub[-1]["end"], via_sub[-1]["target"].relpath) == ("def", "pkg/sub.py")


def test_alias_chain_stops_outside_the_repo_and_after_a_class(tmp_path):
    w = conditional_world(tmp_path)
    ext = w.bindings.alias_chain("app/types.py", "TYPE_CHECKING")
    assert ext[-1]["end"] == "external"
    assert (ext[-1]["target"].module, ext[-1]["target"].qualname) == ("typing", "TYPE_CHECKING")
    cls = w.bindings.alias_chain("app/fastpath.py", "Path.walk")
    assert cls[-1]["end"] == "class" and cls[-1]["rest"] == ["walk"]
    missing = w.bindings.alias_chain("app/fastpath.py", "nothing")
    assert missing[-1]["end"] == "missing"


def test_alias_chain_through_known_star_import(tmp_path):
    w = World(tmp_path, {
        "app/helpers.py": file_rec("app.helpers", classes=[module_class([member("slugify", line=1)])],
                                   bindings={"slugify": [binding("def", 1)]}),
        "app/compat.py": file_rec("app.compat", bindings={
            "*": [binding("star_import", 1, from_module="app.helpers")]},
            imports=[imp("from", "app.helpers", [("*", None)], 1)]),
        "app/user.py": file_rec("app.user", bindings={
            "slugify": [binding("import", 1, from_module="app.compat", imported="slugify")]}),
    })
    steps = w.bindings.alias_chain("app/user.py", "slugify")
    assert [s["relpath"] for s in steps] == ["app/user.py", "app/compat.py", "app/helpers.py"]
    assert steps[1]["bindings"][0]["_src"] == "star"
    assert steps[-1]["end"] == "def"


def test_module_lookup_prefers_the_importing_unit(tmp_path):
    w = World(tmp_path, {
        "a/util.py": file_rec("util", unit="a"),
        "b/util.py": file_rec("util", unit="b"),
        "a/main.py": file_rec("main", unit="a"),
        "c/main.py": file_rec("cmain", unit="c"),
    })
    assert w.bindings._module_relpath("util", "a/main.py") == "a/util.py"
    assert w.bindings._module_relpath("util", "c/main.py") is None
    assert w.bindings._module_relpath("absent", "a/main.py") is None


def test_alias_chain_through_package_attribute_and_resolved_relative_import(tmp_path):
    w = World(tmp_path, {
        "pkg/__init__.py": file_rec("pkg"),
        "pkg/impl.py": file_rec("pkg.impl", classes=[module_class([member("helper", line=1)])],
                                bindings={"helper": [binding("def", 1)]}),
        "pkg/use.py": file_rec("pkg.use", bindings={
            "h": [binding("import", 1, from_module="pkg.impl", imported="helper")],
            "impl_mod": [binding("import", 2, from_module="pkg", imported="impl")],
            "lost": [binding("import", 3, imported="helper")]}),
        "pkg/rel.py": file_rec("pkg.rel", bindings={
            "helper": [binding("import", 1, from_module="pkg.impl", imported="helper")]},
            imports=[imp("from", "pkg.impl", [("helper", None)], 1, level=1)]),
    })
    for relpath, name in (("pkg/use.py", "h"), ("pkg/use.py", "impl_mod.helper"),
                          ("pkg/rel.py", "helper")):
        steps = w.bindings.alias_chain(relpath, name)
        assert (steps[-1]["end"], steps[-1]["target"].relpath) == ("def", "pkg/impl.py"), name
    lost = w.bindings.alias_chain("pkg/use.py", "lost")
    assert (lost[-1]["end"], lost[-1]["target"].kind) == ("unknown", "unknown")


def star_world(tmp_path, *, mid_all=False, base_exact=True):
    """app.user defines run() on line 1, then `from app.mid import *` on line 3; app.mid
    star-imports app.base, which defines run."""
    mid_bindings = {"*": [binding("star_import", 1, from_module="app.base")]}
    if mid_all:
        mid_bindings["__all__"] = [binding("assign", 2)]
    w = World(tmp_path, {
        "app/base.py": file_rec("app.base", classes=[module_class([member("run", line=1)])],
                                bindings={"run": [binding("def", 1)]}),
        "app/mid.py": file_rec("app.mid", bindings=mid_bindings, exports=[]),
        "app/user.py": file_rec("app.user", classes=[module_class([member("run", line=1)])],
                                bindings={"run": [binding("def", 1)],
                                          "*": [binding("star_import", 3, from_module="app.mid")]}),
    })
    w.entities["app/base.py"]["exports_exact"] = base_exact
    return w


def test_star_import_through_a_module_without_all(tmp_path):
    reexported = star_world(tmp_path)
    steps = reexported.bindings.alias_chain("app/user.py", "run")
    assert [s["relpath"] for s in steps] == ["app/user.py", "app/mid.py", "app/base.py"]
    assert steps[-1]["target"].relpath == "app/base.py"
    listed = star_world(tmp_path / "all", mid_all=True)
    assert listed.bindings.alias_chain("app/user.py", "run")[-1]["target"].relpath == "app/user.py"
    unknown = star_world(tmp_path / "unknown", base_exact=False)
    last = unknown.bindings.alias_chain("app/user.py", "run")[-1]
    assert last["end"] == "conditional"
    assert sorted(t.kind for t in last["alternatives"]) == ["method", "unknown"]


def test_record_site_caller_is_bare_without_a_module():
    s = {"kind": "call", "name": "f", "line": 3, "col": 4}
    assert record_site({"module": "app.x"}, {"qualname": "C.m"}, s)["caller"] == "app.x.C.m"
    assert record_site({"module": None}, {"qualname": "main"}, s) == {
        "caller": "main", "kind": "call", "name": "f", "line": 3, "col": 4}
