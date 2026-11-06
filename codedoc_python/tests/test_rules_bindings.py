"""R4 partial, R5 alias, R11 import_literal: single bindings resolved through their right side."""
from rule_worlds import call
from rules_support import FakeSession, World, binding, file_rec, klass, member, method, module_class, site

from graph_generator.py_model import via_rule

HOF = "app/hof.py"


def hof_world(tmp_path):
    rec = file_rec("app.hof", classes=[module_class(
        [member("add", line=3, params=("a", "b")), member("partial", line=6, params=("f", "x")),
         member("use", line=9, end_line=11)],
        single_bindings={
            "add5": {"rhs_kind": "partial", "rhs_text": "functools.partial(add, 5)", "line": 5,
                     "col": 0, "rhs_pos": [5, 25], "dict_items": None, "module": None},
            "bad": {"rhs_kind": "partial", "rhs_text": "partial(add, 5)", "line": 7, "col": 0,
                    "rhs_pos": [7, 14], "dict_items": None, "module": None}})],
        bindings={"functools": [binding("import", 1, module="functools")],
                  "add": [binding("def", 3)], "add5": [binding("assign", 5)],
                  "partial": [binding("def", 6)], "bad": [binding("assign", 7)],
                  "use": [binding("def", 9)]})
    return World(tmp_path, {HOF: rec})


def test_r4_partial_of_functools(tmp_path):
    w = hof_world(tmp_path)
    defs = {(5, 25): [w.loc(HOF, 3, 4)], (7, 14): [w.loc(HOF, 3, 4)],
            (10, 4): [w.loc(HOF, 5, 0)], (11, 4): [w.loc(HOF, 7, 0)]}
    sess = FakeSession(definition=defs)
    rec = call(w, sess, HOF, "use", site(name="add5", line=10, col=4), w.loc(HOF, 5, 0))
    assert (rec.status, rec.via, rec.target.qualname, rec.syntactic_target) == (
        "resolved", via_rule("partial"), "add", "functools.partial")
    assert call(w, sess, HOF, "use", site(name="bad", line=11, col=4), w.loc(HOF, 7, 0)) is None
    twice = FakeSession(definition=dict(defs))
    twice.definitions[(10, 4)] = [w.loc(HOF, 5, 0), w.loc(HOF, 8, 0)]
    assert call(w, twice, HOF, "use", site(name="add5", line=10, col=4), w.loc(HOF, 5, 0)) is None


def test_h5_count_comes_from_the_context_when_set(tmp_path):
    w = hof_world(tmp_path)
    sess = FakeSession(definition={(5, 25): [w.loc(HOF, 3, 4)]})
    s = site(name="add5", line=10, col=4)
    assert call(w, sess, HOF, "use", s, w.loc(HOF, 5, 0)) is None
    rec = call(w, sess, HOF, "use", s, w.loc(HOF, 5, 0), definition_count=1)
    assert (rec.via, rec.target.qualname) == (via_rule("partial"), "add")
    assert call(w, sess, HOF, "use", s, w.loc(HOF, 5, 0), definition_count=2) is None
    assert sess.requests.count(("definition", 10, 4)) == 1


ALIAS = "app/alias.py"


def test_r5_alias_to_a_method_but_not_to_a_class(tmp_path):
    rec = file_rec("app.alias", classes=[
        module_class([member("use", line=8, end_line=10, sites=[
            site(name="fn", line=9, col=4), site(name="K", line=10, col=4)])], single_bindings={
            "fn": {"rhs_kind": "attribute", "rhs_text": "svc.run", "line": 5, "col": 0,
                   "rhs_pos": [5, 9], "dict_items": None, "module": None},
            "K": {"rhs_kind": "name", "rhs_text": "Svc", "line": 6, "col": 0, "rhs_pos": [6, 4],
                  "dict_items": None, "module": None}}),
        klass("Svc", line=1, end_line=2, members=[method("Svc.run", line=2)])],
        bindings={"Svc": [binding("class", 1)], "svc": [binding("assign", 4)],
                  "fn": [binding("assign", 5)], "K": [binding("assign", 6)],
                  "use": [binding("def", 8)]})
    w = World(tmp_path, {ALIAS: rec})
    sess = FakeSession(definition={(5, 9): [w.loc(ALIAS, 2, 8)], (6, 4): [w.loc(ALIAS, 1, 6)],
                                   (9, 4): [w.loc(ALIAS, 5, 0)], (10, 4): [w.loc(ALIAS, 6, 0)]},
                       hover={(10, 4): "(type) K = Svc"},
                       type_definition={(10, 4): [w.loc(ALIAS, 1, 6)]})
    fn = call(w, sess, ALIAS, "use", site(name="fn", line=9, col=4), w.loc(ALIAS, 5, 0))
    assert (fn.status, fn.via, fn.target.qualname) == ("resolved", via_rule("alias"), "Svc.run")
    k = call(w, sess, ALIAS, "use", site(name="K", line=10, col=4), w.loc(ALIAS, 6, 0))
    assert (k.via, k.target.kind, k.target.qualname) == (via_rule("init"), "class", "Svc")


def test_r5_name_rebound_in_the_class_body_is_not_single(tmp_path):
    rec = file_rec("app.cb", classes=[
        module_class([member("a", line=1), member("b", line=2)], single_bindings={
            "fn": {"rhs_kind": "name", "rhs_text": "a", "line": 3, "col": 0,
                   "rhs_pos": [3, 5], "dict_items": None, "module": None}}),
        klass("K", line=4, end_line=6, assigned=["fn"])],
        bindings={"a": [binding("def", 1)], "b": [binding("def", 2)], "fn": [binding("assign", 3)],
                  "K": [binding("class", 4)]})
    w = World(tmp_path, {"app/cb.py": rec})
    sess = FakeSession(definition={(6, 4): [w.loc("app/cb.py", 3, 0)],
                                   (3, 5): [w.loc("app/cb.py", 1, 4)]})
    in_class = site(name="fn", line=6, col=4, class_body="K")
    assert call(w, sess, "app/cb.py", "<module>", in_class, w.loc("app/cb.py", 3, 0)) is None
    at_module = site(name="fn", line=8, col=0)
    sess.definitions[(8, 0)] = [w.loc("app/cb.py", 3, 0)]
    assert call(w, sess, "app/cb.py", "<module>", at_module,
                w.loc("app/cb.py", 3, 0)).target.qualname == "a"


def test_r5_name_bound_at_the_start_of_the_file(tmp_path):
    rec = file_rec("app.first", classes=[
        module_class([member("use", line=6, end_line=7)], single_bindings={
            "fn": {"rhs_kind": "attribute", "rhs_text": "Svc.run", "line": 1, "col": 0,
                   "rhs_pos": [1, 9], "dict_items": None, "module": None}}),
        klass("Svc", line=3, end_line=4, members=[method("Svc.run", line=4)])],
        bindings={"fn": [binding("assign", 1)], "Svc": [binding("class", 3)],
                  "use": [binding("def", 6)]})
    w = World(tmp_path, {"app/first.py": rec})
    sess = FakeSession(definition={(1, 9): [w.loc("app/first.py", 4, 8)],
                                   (7, 4): [w.loc("app/first.py", 1, 0)]})
    got = call(w, sess, "app/first.py", "use", site(name="fn", line=7, col=4),
               w.loc("app/first.py", 1, 0))
    assert (got.status, got.via, got.target.qualname) == ("resolved", via_rule("alias"), "Svc.run")


DYN = "app/dyn.py"
CSV = "app/plugins/csv_out.py"


def dyn_world(tmp_path, *, conditional_export=False):
    export = ([binding("def", 2, block_id="try@1"), binding("assign", 4, block_id="except@1:0")]
              if conditional_export else [binding("def", 1)])
    return World(tmp_path, {
        DYN: file_rec("app.dyn", classes=[module_class(
            [member("use", line=5, end_line=7)], single_bindings={
                "mod": {"rhs_kind": "import_module",
                        "rhs_text": 'importlib.import_module("app.plugins.csv_out")', "line": 2,
                        "col": 0, "rhs_pos": None, "dict_items": None,
                        "module": "app.plugins.csv_out"},
                "other": {"rhs_kind": "import_module", "rhs_text": "importlib.import_module(NAME)",
                          "line": 3, "col": 0, "rhs_pos": None, "dict_items": None,
                          "module": None}})],
            bindings={"importlib": [binding("import", 1, module="importlib")],
                      "mod": [binding("assign", 2)], "other": [binding("assign", 3)],
                      "use": [binding("def", 5)]}),
        CSV: file_rec("app.plugins.csv_out", classes=[module_class([member("export", line=1)])],
                      bindings={"export": export}),
    })


def receiver_site(name, line, col):
    return site(name="export", line=line, col=col, dotted=f"{name}.export", receiver=name,
                receiver_pos=[line, 4], receiver_shape="name", callee_shape="attribute")


def test_r11_import_literal_module_function(tmp_path):
    w = dyn_world(tmp_path)
    sess = FakeSession(definition={(6, 4): [w.loc(DYN, 2, 0)], (7, 4): [w.loc(DYN, 3, 0)]})
    rec = call(w, sess, DYN, "use", receiver_site("mod", 6, 8))
    assert (rec.status, rec.via, rec.target.relpath, rec.target.qualname) == (
        "resolved", via_rule("import_literal"), CSV, "export")
    dyn = call(w, sess, DYN, "use", receiver_site("other", 7, 10))
    assert (dyn.status, dyn.via) == ("dynamic", via_rule("import_literal"))
    other_unit = dyn_world(tmp_path / "unit")
    other_unit.entities[CSV]["unit"] = "plugins"
    w3 = World(tmp_path / "unit2", other_unit.entities)
    sess3 = FakeSession(definition={(6, 4): [w3.loc(DYN, 2, 0)]})
    assert call(w3, sess3, DYN, "use", receiver_site("mod", 6, 8)) is None
    w2 = dyn_world(tmp_path / "cond", conditional_export=True)
    sess2 = FakeSession(definition={(6, 4): [w2.loc(DYN, 2, 0)]})
    assert call(w2, sess2, DYN, "use", receiver_site("mod", 6, 8)) is None


def test_r11_refuses_a_stdlib_module_name(tmp_path):
    w = World(tmp_path, {
        DYN: file_rec("app.dyn", classes=[module_class(
            [member("use", line=5, end_line=6)], single_bindings={
                "mod": {"rhs_kind": "import_module", "rhs_text": 'importlib.import_module("json")',
                        "line": 2, "col": 0, "rhs_pos": None, "dict_items": None,
                        "module": "json"}})],
            bindings={"importlib": [binding("import", 1, module="importlib")],
                      "mod": [binding("assign", 2)], "use": [binding("def", 5)]}),
        "app/json.py": file_rec("json", classes=[module_class([member("dumps", line=1)])],
                                bindings={"dumps": [binding("def", 1)]}),
    })
    sess = FakeSession(definition={(6, 4): [w.loc(DYN, 2, 0)]})
    s = site(name="dumps", line=6, col=8, dotted="mod.dumps", receiver="mod",
             receiver_pos=[6, 4], receiver_shape="name", callee_shape="attribute")
    same_unit = call(w, sess, DYN, "use", s)
    assert (same_unit.status, same_unit.target.relpath) == ("resolved", "app/json.py")
    assert call(w, sess, DYN, "use", s, stdlib=frozenset({"json", "os"})) is None


def test_r11_follows_the_importing_units_visible_roots(tmp_path):
    codes = "legacy/rezept/codes.py"
    w = World(tmp_path, {
        DYN: file_rec("app.dyn", classes=[module_class(
            [member("use", line=5, end_line=6)], single_bindings={
                "codes": {"rhs_kind": "import_module",
                          "rhs_text": 'importlib.import_module("rezept.codes")', "line": 2,
                          "col": 0, "rhs_pos": None, "dict_items": None,
                          "module": "rezept.codes"}})],
            bindings={"importlib": [binding("import", 1, module="importlib")],
                      "codes": [binding("assign", 2)], "use": [binding("def", 5)]}),
        codes: file_rec("rezept.codes", unit="legacy", classes=[module_class(
            [member("lookup", line=1)])], bindings={"lookup": [binding("def", 1)]}),
    })
    sess = FakeSession(definition={(6, 4): [w.loc(DYN, 2, 0)]})
    s = site(name="lookup", line=6, col=10, dotted="codes.lookup", receiver="codes",
             receiver_pos=[6, 4], receiver_shape="name", callee_shape="attribute")
    assert call(w, sess, DYN, "use", s) is None
    roots = {("rezept.codes", DYN): codes}
    rec = call(w, sess, DYN, "use", s, module_file=lambda module, rel: roots.get((module, rel)))
    assert (rec.status, rec.via, rec.target.relpath, rec.target.qualname) == (
        "resolved", via_rule("import_literal"), codes, "lookup")
