"""R9 dispatch_literal (with the escape check) and R10 getattr_literal."""
from rule_worlds import call
from rules_support import (FakeSession, World, binding, file_rec, imp, klass, member, method,
                           module_class, operand, site)

from graph_generator.py_model import via_rule

DISPATCH = "app/dispatch.py"
DISPATCH_SRC = """def handle_a(x):
    return x
def handle_b(x):
    return x
HANDLERS = {"a": handle_a, "b": handle_b}
def run(key, x):
    if key in HANDLERS:
        HANDLERS[key](x)
    HANDLERS["a"](x)
    return HANDLERS.get(key)
"""


def dispatch_world(tmp_path, *, source=DISPATCH_SRC, other=None):
    items = [{"key": "a", "value": "handle_a", "line": 5, "col": 17},
             {"key": "b", "value": "handle_b", "line": 5, "col": 32}]
    entities = {DISPATCH: file_rec("app.dispatch", classes=[module_class(
        [member("handle_a", line=1, params=("x",)), member("handle_b", line=3, params=("x",)),
         member("run", line=6, params=("key", "x"), end_line=10)],
        single_bindings={"HANDLERS": {"rhs_kind": "dict_literal", "rhs_text": "{...}", "line": 5,
                                      "col": 0, "rhs_pos": None, "dict_items": items,
                                      "module": None}})],
        bindings={"handle_a": [binding("def", 1)], "handle_b": [binding("def", 3)],
                  "HANDLERS": [binding("assign", 5)], "run": [binding("def", 6)]})}
    entities.update(other or {})
    w = World(tmp_path, entities, sources={DISPATCH: source})
    sess = FakeSession(definition={(8, 8): [w.loc(DISPATCH, 5, 0)], (9, 4): [w.loc(DISPATCH, 5, 0)],
                                   (5, 17): [w.loc(DISPATCH, 1, 4)], (5, 32): [w.loc(DISPATCH, 3, 4)]})
    return w, sess


def table_site(line, col, key):
    """`HANDLERS[key](x)`: C2 anchors the call on the container with callee_shape subscript."""
    return site(name="HANDLERS", line=line, col=col,
                dotted=f'HANDLERS["{key}"]' if key else "HANDLERS[key]",
                callee_shape="subscript", key_literal=key)


def test_r9_literal_and_variable_keys(tmp_path):
    w, sess = dispatch_world(tmp_path)
    lit = call(w, sess, DISPATCH, "run", table_site(9, 4, "a"))
    assert (lit.status, lit.via, lit.target.qualname) == ("resolved", via_rule("dispatch_literal"),
                                                          "handle_a")
    var = call(w, sess, DISPATCH, "run", table_site(8, 8, None))
    assert (var.status, var.reason) == ("ambiguous", "dispatch")
    assert sorted(t.qualname for t in var.candidates) == ["handle_a", "handle_b"]
    assert call(w, sess, DISPATCH, "run", table_site(9, 4, "zz")) is None


def test_r9_does_not_fire_on_a_mutated_table(tmp_path):
    w, sess = dispatch_world(tmp_path, source=DISPATCH_SRC + 'HANDLERS["help"] = better_help\n')
    assert call(w, sess, DISPATCH, "run", table_site(9, 4, "a")) is None


def test_r9_uses_the_extractor_escape_flag_when_present(tmp_path):
    w, sess = dispatch_world(tmp_path)
    sb = w.entities[DISPATCH]["classes"][0]["members"][0]["single_bindings"]["HANDLERS"]
    sb["escapes"] = True
    assert call(w, sess, DISPATCH, "run", table_site(9, 4, "a")) is None
    sb["escapes"] = False
    assert call(w, sess, DISPATCH, "run", table_site(9, 4, "a")).status == "resolved"


def test_r9_does_not_fire_when_another_module_imports_or_dots_into_the_table(tmp_path):
    imported = {"app/other.py": file_rec("app.other", bindings={"HANDLERS": [
        binding("import", 1, from_module="app.dispatch", imported="HANDLERS")]},
        imports=[imp("from", "app.dispatch", [("HANDLERS", None)], 1)])}
    w, sess = dispatch_world(tmp_path, other=imported)
    assert call(w, sess, DISPATCH, "run", table_site(9, 4, "a")) is None
    dotted = {"app/other.py": file_rec("app.other", attribute_names=["HANDLERS"])}
    w2, sess2 = dispatch_world(tmp_path / "dot", other=dotted)
    assert call(w2, sess2, DISPATCH, "run", table_site(9, 4, "a")) is None


GETTER = "app/getter.py"


def getter_world(tmp_path, instance_attrs=()):
    rec = file_rec("app.getter", classes=[
        module_class([member("use", line=4, params=("r", "name"), end_line=9)]),
        klass("Repo", line=1, end_line=2, members=[method("Repo.save", line=2)],
              instance_attrs=instance_attrs)],
        bindings={"Repo": [binding("class", 1)], "use": [binding("def", 4)]})
    w = World(tmp_path, {GETTER: rec})
    sess = FakeSession(hover={(5, 12): "(parameter) r: Repo", (8, 17): "(variable) r: Repo"},
                       type_definition={(5, 12): [w.loc(GETTER, 1, 6)],
                                        (8, 17): [w.loc(GETTER, 1, 6)]})
    return w, sess


def getter_site(line, args, receiver=("r", 12, "name"), called=True):
    """`getattr(r, "save")(...)`: the getattr call carries result_called (no outer site)."""
    text, col, shape = receiver
    return site(name="getattr", line=line, col=4, dotted="getattr", result_called=called,
                args_literal=args, operands=[operand("receiver", text, line, col, shape=shape)])


def test_r10_getattr_literal_and_dynamic(tmp_path):
    w, sess = getter_world(tmp_path)
    lit = call(w, sess, GETTER, "use", getter_site(5, [None, "save"]))
    assert (lit.status, lit.via, lit.target.qualname) == ("resolved", via_rule("getattr_literal"),
                                                          "Repo.save")
    chained = getter_site(8, [None, "save"], receiver=("self.r", 17, "attribute_chain"))
    assert call(w, sess, GETTER, "use", chained).target.qualname == "Repo.save"
    dyn = call(w, sess, GETTER, "use", getter_site(6, []))
    assert (dyn.status, dyn.via) == ("dynamic", via_rule("getattr_literal"))
    assert call(w, sess, GETTER, "use", getter_site(5, [None, "missing"])) is None
    assert call(w, sess, GETTER, "use", getter_site(5, [None, "save"], called=False)) is None


def test_r10_instance_attribute_hides_the_method(tmp_path):
    w, sess = getter_world(tmp_path, instance_attrs=["save"])
    assert call(w, sess, GETTER, "use", getter_site(5, [None, "save"])) is None
