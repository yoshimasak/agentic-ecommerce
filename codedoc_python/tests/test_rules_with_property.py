"""R7 with and R8 property."""
from rule_worlds import MODELS, call, models_world
from rules_support import FakeSession, World, binding, file_rec, klass, member, method, module_class, operand, run, site

from graph_generator.py_model import via_rule
from graph_generator.py_rules import apply_with

CTX = "app/ctx.py"


def ctx_world(tmp_path):
    rec = file_rec("app.ctx", classes=[
        module_class([member("use", line=7, params=("h",), end_line=10)]),
        klass("Session", line=1, end_line=3, members=[method("Session.__enter__", line=2),
                                                      method("Session.__exit__", line=3)]),
        klass("Half", line=4, end_line=5, members=[method("Half.__enter__", line=5)])],
        bindings={"Session": [binding("class", 1)], "Half": [binding("class", 4)],
                  "use": [binding("def", 7)]})
    return World(tmp_path, {CTX: rec})


def test_r7_with_records_each_defined_method(tmp_path):
    w = ctx_world(tmp_path)
    sess = FakeSession(definition={(8, 9): [w.loc(CTX, 1, 6)],
                                   (10, 9): [w.loc("_typeshed/stdlib/builtins.pyi", 9, 4)]},
                       hover={(9, 9): "(parameter) h: Half"},
                       type_definition={(9, 9): [w.loc(CTX, 4, 6)]})
    full = site("with", name="with", line=8, col=9,
                operands=[operand("context", "Session()", 8, 9, shape="call")])
    recs = run(apply_with(w.rule_ctx(sess, CTX, "use"), full))
    assert [(r.status, r.via, r.target.qualname) for r in recs] == [
        ("resolved", via_rule("with"), "Session.__enter__"),
        ("resolved", via_rule("with"), "Session.__exit__")]
    assert call(w, sess, CTX, "use", full).target.qualname == "Session.__enter__"
    half = site("with", name="with", line=9, col=9, operands=[operand("context", "h", 9, 9)])
    assert [r.target.qualname for r in run(apply_with(w.rule_ctx(sess, CTX, "use"), half))] == [
        "Half.__enter__"]
    builtin = site("with", name="with", line=10, col=9,
                   operands=[operand("context", 'open("f")', 10, 9, shape="call")])
    assert run(apply_with(w.rule_ctx(sess, CTX, "use"), builtin)) == []
    assert call(w, sess, CTX, "use", builtin).status == "unresolved"
    async_full = dict(full, name="async with")
    assert run(apply_with(w.rule_ctx(sess, CTX, "use"), async_full)) == []


PERSON = "app/person.py"


def test_r8_property_getter_setter_and_class_level_access(tmp_path):
    rec = file_rec("app.person", classes=[
        module_class([member("use", line=7, params=("p",), end_line=11)]),
        klass("Person", line=1, end_line=5, members=[
            method("Person.full_name{get}", line=3, kind="property_get", decorators=("property",)),
            method("Person.full_name{set}", line=5, kind="property_set", params=("self", "v"),
                   decorators=("full_name.setter",))])],
        bindings={"Person": [binding("class", 1)], "use": [binding("def", 7)]})
    w = World(tmp_path, {PERSON: rec})
    sess = FakeSession(hover={(8, 4): "(parameter) p: Person", (9, 4): "(parameter) p: Person",
                              (10, 4): "class Person()"},
                       type_definition={(8, 4): [w.loc(PERSON, 1, 6)], (9, 4): [w.loc(PERSON, 1, 6)],
                                        (10, 4): [w.loc(PERSON, 1, 6)]})
    get = site("attribute_get", name="full_name", line=8, col=6, dotted="p.full_name",
               operands=[operand("receiver", "p", 8, 4)])
    rec = call(w, sess, PERSON, "use", get, w.loc(PERSON, 3, 8))
    assert (rec.status, rec.via, rec.target.qualname) == ("resolved", via_rule("property"),
                                                          "Person.full_name{get}")
    put = site("attribute_set", name="full_name", line=9, col=6, dotted="p.full_name",
               access="store", operands=[operand("receiver", "p", 9, 4)])
    assert call(w, sess, PERSON, "use", put, w.loc(PERSON, 5, 8)).target.qualname == \
        "Person.full_name{set}"
    assert call(w, sess, PERSON, "use", put, w.loc(PERSON, 3, 8)).status == "unresolved"
    deleted = dict(get, access="del")
    assert call(w, sess, PERSON, "use", deleted, w.loc(PERSON, 3, 8)).status == "unresolved"
    cls_level = site("attribute_get", name="full_name", line=10, col=11, dotted="Person.full_name",
                     operands=[operand("receiver", "Person", 10, 4)])
    assert call(w, sess, PERSON, "use", cls_level, w.loc(PERSON, 3, 8)).status == "unresolved"
    sess.hovers[(11, 4)] = "(parameter) p: Person"
    sess.type_definitions[(11, 4)] = [w.loc(PERSON, 1, 6)]
    sess.definitions[(11, 6)] = [w.loc(PERSON, 3, 8), w.loc(PERSON, 5, 8)]
    aug = site("attribute_set", name="full_name", line=11, col=6, dotted="p.full_name",
               access="augmented", operands=[operand("receiver", "p", 11, 4)])
    recs = run(apply_with(w.rule_ctx(sess, PERSON, "use"), aug))
    assert [r.target.qualname for r in recs] == ["Person.full_name{get}", "Person.full_name{set}"]
    sess.definitions[(11, 6)] = [w.loc(PERSON, 5, 8)]
    recs = run(apply_with(w.rule_ctx(sess, PERSON, "use"), aug))
    assert [r.target.qualname for r in recs] == ["Person.full_name{set}"]


def test_r8_needs_the_lookup_to_find_a_property(tmp_path):
    rec = file_rec("app.size", classes=[
        module_class([member("use", line=6, params=("b",), end_line=7)]),
        klass("Box", line=1, end_line=4, members=[
            method("Box.size", line=2),
            method("Box.size{get}", line=4, kind="property_get", decorators=("property",))])],
        bindings={"Box": [binding("class", 1)], "use": [binding("def", 6)]})
    w = World(tmp_path, {"app/size.py": rec})
    sess = FakeSession(hover={(7, 4): "(parameter) b: Box"},
                       type_definition={(7, 4): [w.loc("app/size.py", 1, 6)]})
    get = site("attribute_get", name="size", line=7, col=6, dotted="b.size",
               operands=[operand("receiver", "b", 7, 4)])
    rec = call(w, sess, "app/size.py", "use", get, w.loc("app/size.py", 4, 8))
    assert (rec.status, rec.reason, rec.target) == ("unresolved", "no-rule", None)


def test_class_object_attribute_gives_no_edge(tmp_path):
    w = models_world(tmp_path)
    sess = FakeSession(hover={(19, 4): "(type) R = Registry"},
                       type_definition={(19, 4): [w.loc(MODELS, 1, 6)]})
    attr = site("attribute_get", name="prop", line=19, col=6, dotted="R.prop",
                operands=[operand("receiver", "R", 19, 4)])
    rec = call(w, sess, MODELS, "use", attr)
    assert (rec.status, rec.target) == ("unresolved", None)


def test_r6_augmented_subscript_gives_the_load_and_the_store(tmp_path):
    rec = file_rec("app.box", classes=[
        module_class([member("use", line=5, params=("box",), end_line=6)]),
        klass("Box", line=1, end_line=3, members=[method("Box.__getitem__", line=2),
                                                  method("Box.__setitem__", line=3)])],
        bindings={"Box": [binding("class", 1)], "use": [binding("def", 5)]})
    w = World(tmp_path, {"app/box.py": rec})
    sess = FakeSession(hover={(6, 4): "(parameter) box: Box"},
                       type_definition={(6, 4): [w.loc("app/box.py", 1, 6)]})
    aug = site("subscript", name="[", line=6, col=7, dotted="box", access="augmented",
               operands=[operand("object", "box", 6, 4)])
    recs = run(apply_with(w.rule_ctx(sess, "app/box.py", "use"), aug))
    assert [(r.via, r.target.qualname) for r in recs] == [
        (via_rule("dunder"), "Box.__getitem__"), (via_rule("dunder"), "Box.__setitem__")]
    assert call(w, sess, "app/box.py", "use", aug).target.qualname == "Box.__getitem__"
