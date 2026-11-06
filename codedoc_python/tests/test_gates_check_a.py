"""G3 check (a): conditional bindings along the alias chain, and strict single chains."""
from gate_worlds import conditional_world, quals
from rules_support import World, binding, file_rec, imp, member, module_class



def cc(w, relpath, name, **kw):
    args = dict(version="3.12", version_known=True, platform="Linux", use_block=None)
    args.update(kw)
    return w.bindings.chain_conditional(relpath, name, **args)


def test_chain_conditional_reexport_in_try_except(tmp_path):
    w = conditional_world(tmp_path)
    assert quals(cc(w, "app/usepath.py", "Path")) == [("app/fastpath.py", "Path"),
                                                      ("app/slowpath.py", "Path")]


def test_chain_conditional_unknown_star_import_rebinds_earlier_names(tmp_path):
    w = conditional_world(tmp_path)
    alts = cc(w, "app/main.py", "escape")
    assert sorted((t.kind, t.qualname) for t in alts) == [("method", "escape"),
                                                          ("unknown", "escape")]
    assert cc(w, "app/main.py", "unescape") is None


def test_chain_conditional_conditional_star_import_of_known_exports(tmp_path):
    w = World(tmp_path, {
        "app/helpers.py": file_rec("app.helpers", classes=[module_class([member("slugify", line=1)])],
                                   bindings={"slugify": [binding("def", 1)]}),
        "app/compat.py": file_rec("app.compat", bindings={
            "*": [binding("star_import", 2, block_id="try@1", from_module="app.helpers")]},
            imports=[imp("from", "app.helpers", [("*", None)], 2, context="try",
                         block_id="try@1")]),
        "app/user.py": file_rec("app.user", bindings={
            "slugify": [binding("import", 1, from_module="app.compat", imported="slugify")]}),
    })
    assert sorted(t.kind for t in cc(w, "app/user.py", "slugify")) == ["method", "unbound"]


def test_chain_conditional_decided_platform_returns_the_live_alternative(tmp_path):
    w = conditional_world(tmp_path)
    assert quals(cc(w, "app/plat.py", "run")) == [("app/posiximpl.py", "run")]
    assert quals(cc(w, "app/plat.py", "run", platform="Windows")) == [("app/winimpl.py", "run")]
    assert quals(cc(w, "app/plat.py", "run", platform="Plan9")) == [
        ("app/posiximpl.py", "run"), ("app/winimpl.py", "run")]


def test_chain_conditional_type_checking_import_is_unbound_at_runtime(tmp_path):
    w = conditional_world(tmp_path)
    assert [t.kind for t in cc(w, "app/types.py", "Model")] == ["unbound"]


def split_world(tmp_path, else_condition):
    """app.split defines f in both arms of `if FLAG:` (one merged node)."""
    merged = member("f", line=2, col=8)
    merged["name_ranges"].append([4, 8, 4, 9])
    return conditional_world(tmp_path, extra={
        "app/split.py": file_rec("app.split", classes=[module_class([merged])], bindings={
            "f": [binding("def", 2, block_id="if@1:0", condition="FLAG"),
                  binding("def", 4, block_id="if@1:else", condition=else_condition)]})})


def test_chain_conditional_none_for_unconditional_and_merged_nodes(tmp_path):
    w = split_world(tmp_path, "not (FLAG)")
    assert cc(w, "app/fastpath.py", "Path") is None
    assert cc(w, "app/split.py", "f") is None


def test_else_arm_without_its_condition_may_leave_the_name_unbound(tmp_path):
    w = split_world(tmp_path, None)
    assert sorted(t.kind for t in cc(w, "app/split.py", "f")) == ["method", "unbound"]


def test_chain_conditional_same_block_use_is_certain(tmp_path):
    w = conditional_world(tmp_path)
    assert quals(cc(w, "app/reexp.py", "Path", use_block="try@1", use_line=3)) == [
        ("app/fastpath.py", "Path")]
    assert quals(cc(w, "app/reexp.py", "Path", use_block="try@1")) == [
        ("app/fastpath.py", "Path"), ("app/slowpath.py", "Path")]


def test_same_block_use_after_a_nested_rebinding_is_not_certain(tmp_path):
    w = conditional_world(tmp_path, extra={"app/nested.py": file_rec("app.nested", bindings={
        "Path": [binding("import", 2, block_id="try@1", from_module="app.fastpath",
                         imported="Path"),
                 binding("import", 4, block_id="if@3:0", condition="FLAG",
                         from_module="app.slowpath", imported="Path")]})})
    alts = cc(w, "app/nested.py", "Path", use_block="try@1", use_line=5)
    assert quals(alts) == [("app/fastpath.py", "Path"), ("app/slowpath.py", "Path")]
    assert quals(cc(w, "app/nested.py", "Path", use_block="try@1", use_line=3)) == [
        ("app/fastpath.py", "Path")]


def strict_world(tmp_path):
    return World(tmp_path, {
        "lib/a.py": file_rec("lib.a", classes=[module_class([
            member("f", line=1), member("g", line=3), member("__getattr__", line=8,
                                                              params=("name",))])],
            bindings={"f": [binding("def", 1)], "g": [binding("def", 3), binding("assign", 5)],
                      "__getattr__": [binding("def", 8)]}),
        "lib/b.py": file_rec("lib.b", classes=[module_class([member("h", line=1)])],
                             bindings={"h": [binding("def", 1)],
                                       "*": [binding("star_import", 2, from_module="lib._native")]},
                             imports=[imp("from", "lib._native", [("*", None)], 2, level=1)]),
        "lib/c.py": file_rec("lib.c", classes=[module_class([member("k", line=1)])],
                             bindings={"k": [binding("def", 1)]}),
        "lib/d.py": file_rec("lib.d", bindings={"*": [binding("star_import", 1, from_module="lib.c")]},
                             imports=[imp("from", "lib.c", [("*", None)], 1)]),
        "lib/e.py": file_rec("lib.e", classes=[module_class([
            member("m", line=1), member("swap", line=3, end_line=5, local_names=("m",))])],
            bindings={"m": [binding("def", 1)], "swap": [binding("def", 3)]}),
        "use.py": file_rec("use", bindings={
            "f": [binding("import", 1, from_module="lib.a", imported="f")],
            "g": [binding("import", 1, from_module="lib.a", imported="g")],
            "h": [binding("import", 2, from_module="lib.b", imported="h")],
            "k": [binding("import", 3, from_module="lib.d", imported="k")],
            "m": [binding("import", 4, from_module="lib.e", imported="m")]}),
    })


def test_single_chain_end_rejects_rebinding_stars_and_module_getattr(tmp_path):
    w = strict_world(tmp_path)
    chain, end = w.bindings.alias_chain, w.bindings._single_chain_end
    f = end(chain("use.py", "f"), getattr_from=None)
    assert (f.relpath, f.qualname) == ("lib/a.py", "f")
    assert end(chain("use.py", "f"), getattr_from=1) is None
    assert end(chain("use.py", "g"), getattr_from=None) is None
    assert end(chain("use.py", "h"), getattr_from=None) is None
    assert end(chain("use.py", "k"), getattr_from=None) is None
    assert end(chain("app_missing.py", "x"), getattr_from=None) is None


def test_single_chain_end_rejects_a_global_rebinding_in_a_function(tmp_path):
    w = strict_world(tmp_path)
    assert w.bindings._single_chain_end(w.bindings.alias_chain("use.py", "m"),
                                        getattr_from=None) is None
    w.entities["lib/e.py"]["classes"][0]["members"][2]["local_names"] = []
    fresh = World(tmp_path / "fresh", w.entities)
    m = fresh.bindings._single_chain_end(fresh.bindings.alias_chain("use.py", "m"),
                                         getattr_from=None)
    assert (m.relpath, m.qualname) == ("lib/e.py", "m")


def test_star_import_from_a_module_with_computed_all(tmp_path):
    w = World(tmp_path, {
        "app/dyn.py": file_rec("app.dyn", classes=[module_class([member("run", line=1)])],
                               bindings={"run": [binding("def", 1)]}, exports=["other"]),
        "app/user.py": file_rec("app.user", classes=[module_class([member("run", line=1)])],
                                bindings={"run": [binding("def", 1)],
                                          "*": [binding("star_import", 3, from_module="app.dyn")]}),
    })
    assert cc(w, "app/user.py", "run") is None
    w.entities["app/dyn.py"]["exports_exact"] = False
    assert sorted(t.kind for t in cc(w, "app/user.py", "run")) == ["method", "unknown"]


def test_else_arm_after_an_arm_without_bindings_stays_undecided(tmp_path):
    def impl(module):
        return file_rec(module, classes=[module_class([member("run", line=1)])],
                        bindings={"run": [binding("def", 1)]})
    w = World(tmp_path, {
        "app/w.py": impl("app.w"), "app/p.py": impl("app.p"),
        "app/plat2.py": file_rec("app.plat2", bindings={
            "sys": [binding("import", 1, module="sys")],
            "run": [binding("import", 3, block_id="if@2:0", condition='sys.platform == "win32"',
                            from_module="app.w", imported="run"),
                    binding("import", 7, block_id="if@2:else",
                            condition='not (sys.platform == "win32") and not (os.environ.get("FAST"))',
                            from_module="app.p", imported="run")]}),
    })
    alts = cc(w, "app/plat2.py", "run")
    assert sorted(t.kind for t in alts) == ["method", "unbound"]


def test_same_block_use_after_an_unknown_star_import_is_not_certain(tmp_path):
    def impl(module):
        return file_rec(module, classes=[module_class([member("escape", line=1)])],
                        bindings={"escape": [binding("def", 1)]})
    w = World(tmp_path, {
        "app/fast.py": impl("app.fast"),
        "app/m.py": file_rec("app.m", bindings={
            "escape": [binding("import", 2, block_id="try@1", from_module="app.fast",
                               imported="escape")],
            "*": [binding("star_import", 4, block_id="try@1", from_module="app._cext")]}),
    })
    assert quals(cc(w, "app/m.py", "escape", use_block="try@1", use_line=3)) == [
        ("app/fast.py", "escape")]
    alts = cc(w, "app/m.py", "escape", use_block="try@1", use_line=5)
    assert sorted(t.kind for t in alts) == ["method", "unbound", "unknown"]
