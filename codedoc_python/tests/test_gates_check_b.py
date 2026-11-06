"""G3 check (b): the alternatives index over conditional bindings, peers included."""
from functools import partial

from gate_worlds import conditional_world, quals, tgt
from rules_support import World, binding, file_rec, imp, member, module_class

from graph_generator.py_gates import decide_condition
from graph_generator.py_model import Target


def test_alternatives_marks_members_of_conditionally_bound_classes(tmp_path):
    w = conditional_world(tmp_path)
    alts = w.bindings.alternatives(tgt(w, "app/fastpath.py", "Path.walk"))
    assert quals(alts) == [("app/fastpath.py", "Path.walk"), ("app/slowpath.py", "Path.walk")]
    assert quals(w.bindings.alternatives(tgt(w, "app/slowpath.py", "Path"))) == [
        ("app/fastpath.py", "Path"), ("app/slowpath.py", "Path")]


def test_alternatives_marks_names_bound_before_an_unknown_star_import(tmp_path):
    w = conditional_world(tmp_path)
    assert quals(w.bindings.alternatives(tgt(w, "app/markup.py", "escape"))) == [
        ("app/markup.py", "escape")]
    assert w.bindings.alternatives(tgt(w, "app/markup.py", "unescape")) is None


def test_alternatives_none_for_plain_bindings_and_skipped_entries(tmp_path):
    w = conditional_world(tmp_path)
    assert w.bindings.alternatives(tgt(w, "app/models.py", "Model")) is None
    run = tgt(w, "app/winimpl.py", "run")
    assert quals(w.bindings.alternatives(run)) == [("app/posiximpl.py", "run"),
                                                   ("app/winimpl.py", "run")]
    assert w.bindings._alternatives(run, None, frozenset({((None, "app/plat.py"), "run")})) is None


def test_alternatives_decided_dead_answer_fires_with_the_live_ones(tmp_path):
    w = conditional_world(tmp_path)
    linux = partial(decide_condition, version="3.12", version_known=True, platform="Linux")
    win, posix = tgt(w, "app/winimpl.py", "run"), tgt(w, "app/posiximpl.py", "run")
    assert quals(w.bindings._alternatives(win, linux)) == [("app/posiximpl.py", "run")]
    assert w.bindings._alternatives(posix, linux) is None
    plan9 = partial(decide_condition, version="3.12", version_known=True, platform="Plan9")
    assert quals(w.bindings._alternatives(posix, plan9)) == [("app/posiximpl.py", "run"),
                                                             ("app/winimpl.py", "run")]


def test_alternatives_cover_peer_bindings(tmp_path):
    peers = {
        ("shared", "src/shared/compat.py"): {"module": "shared.compat", "unit": "iryo-shared",
            "exports": ["Path"], "bindings": {"Path": [
                binding("import", 2, block_id="try@1", from_module="shared.fast", imported="Path"),
                binding("import", 4, block_id="except@1:0", from_module="shared.slow",
                        imported="Path")]}},
        ("shared", "src/shared/fast.py"): {"module": "shared.fast", "unit": "iryo-shared",
            "exports": ["Path"], "bindings": {"Path": [binding("class", 1)]}},
        ("shared", "src/shared/slow.py"): {"module": "shared.slow", "unit": "iryo-shared",
            "exports": ["Path"], "bindings": {"Path": [binding("class", 1)]}},
    }
    w = conditional_world(tmp_path, peers=peers)
    peer_path = Target(unit="iryo-shared", module="shared.fast", qualname="Path",
                       relpath="src/shared/fast.py", line=1, kind="class", repo="shared")
    alts = w.bindings.alternatives(peer_path)
    assert sorted((t.repo, t.module) for t in alts) == [("shared", "shared.fast"),
                                                       ("shared", "shared.slow")]


def test_name_escapes_through_imports_dots_and_star_imports(tmp_path):
    table = {"app/table.py": file_rec("app.table", classes=[module_class([member("a", line=1)])],
                                      bindings={"a": [binding("def", 1)],
                                                "TABLE": [binding("assign", 3)]})}

    def world(name, other):
        return World(tmp_path / name, {**table, "app/other.py": other})

    quiet = world("quiet", file_rec("app.other", attribute_names=["lower"]))
    assert quiet.bindings._name_escapes("app/table.py", "TABLE") is False
    imported = world("imported", file_rec("app.other", imports=[
        imp("from", "app.table", [("TABLE", None)], 1)]))
    assert imported.bindings._name_escapes("app/table.py", "TABLE") is True
    dotted = world("dotted", file_rec("app.other", attribute_names=["TABLE"]))
    assert dotted.bindings._name_escapes("app/table.py", "TABLE") is True
    bound = world("bound", file_rec("app.other", bindings={"TABLE": [
        binding("import", 1, from_module="app.table", imported="TABLE")]}))
    assert bound.bindings._name_escapes("app/table.py", "TABLE") is True
    local = world("local", file_rec("app.other", imports=[
        imp("from", "app.table", [("TABLE", None)], 3, level=1, context="function")]))
    assert local.bindings._name_escapes("app/table.py", "TABLE") is True
    star = world("star", file_rec("app.other", imports=[imp("from", "app.table", [("*", None)], 1)]))
    assert star.bindings._name_escapes("app/table.py", "TABLE") is True
    assert star.bindings._name_escapes("app/table.py", "_PRIVATE") is False
    star.entities["app/table.py"]["exports_exact"] = False
    assert star.bindings._name_escapes("app/table.py", "_PRIVATE") is True
