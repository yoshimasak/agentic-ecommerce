"""R1 init, R2 cls, R3 call_object (spec §5.5)."""
from rule_worlds import MIX, MODELS, call, mixin_world, models_world
from rules_support import (FakeSession, World, binding, file_rec, klass, member, method,
                           module_class, operand, site)

from graph_generator.py_model import via_rule


def test_r1_class_target_gets_init_only_through_h3(tmp_path):
    w = models_world(tmp_path)
    sess = FakeSession()
    rec = call(w, sess, MODELS, "use", site(name="Registry", line=15, col=4), w.loc(MODELS, 1, 6))
    assert (rec.status, rec.via, rec.target.qualname) == ("resolved", via_rule("init"),
                                                          "Registry.__init__")
    plain = call(w, sess, MODELS, "use", site(name="Plain", line=16, col=4), w.loc(MODELS, 4, 6))
    assert (plain.status, plain.target.kind, plain.target.qualname) == ("resolved", "class", "Plain")
    data = call(w, sess, MODELS, "use", site(name="Data", line=20, col=4), w.loc(MODELS, 7, 6))
    assert (data.target.kind, data.target.qualname) == ("class", "Data")
    deco = call(w, sess, MODELS, "<module>", site("decorator", name="Registry", line=13, col=1),
                w.loc(MODELS, 1, 6))
    assert (deco.via, deco.target.qualname) == (via_rule("init"), "Registry.__init__")


def test_r1_fixed_alias_and_r2_for_a_rebound_alias(tmp_path):
    alias_hover = {(17, 4): "(type) R = Registry"}
    w = models_world(tmp_path)
    sess = FakeSession(definition={(17, 4): [w.loc(MODELS, 12, 0)],
                                   (12, 4): [w.loc(MODELS, 1, 6)]},
                       type_definition={(17, 4): [w.loc(MODELS, 1, 6)]}, hover=alias_hover)
    rec = call(w, sess, MODELS, "use", site(name="R", line=17, col=4), w.loc(MODELS, 12, 0))
    assert (rec.status, rec.via, rec.target.qualname) == ("resolved", via_rule("init"),
                                                          "Registry.__init__")
    w2 = models_world(tmp_path / "rebound", rebound=True)
    two = [w2.loc(MODELS, 12, 0), w2.loc(MODELS, 13, 0)]
    sess2 = FakeSession(definition={(17, 4): two},
                        type_definition={(17, 4): [w2.loc(MODELS, 1, 6)]}, hover=alias_hover)
    rec2 = call(w2, sess2, MODELS, "use", site(name="R", line=17, col=4), *two)
    assert (rec2.status, rec2.via, rec2.reason) == ("ambiguous", via_rule("cls"), "cls-dispatch")
    assert sorted(t.qualname for t in rec2.candidates) == ["Registry.__init__", "Sub.__init__"]


SHAPES = "app/shapes.py"


def shapes_world(tmp_path, *, rebind_type=False):
    bindings = {"Shape": [binding("class", 1)], "Circle": [binding("class", 12)],
                "Square": [binding("class", 15)], "Base": [binding("class", 17)],
                "Leaf": [binding("class", 20)], "make": [binding("def", 22)]}
    if rebind_type:
        bindings["type"] = [binding("assign", 25)]
    rec = file_rec("app.shapes", classes=[
        module_class([member("make", line=22, params=("kind",), end_line=23)]),
        klass("Shape", line=1, end_line=10, members=[
            method("Shape.__init__", line=2),
            method("Shape.create", line=5, kind="classmethod", params=("cls",), end_line=6),
            method("Shape.clone", line=8, end_line=10)]),
        klass("Circle", line=12, end_line=13, bases=["Shape"],
              members=[method("Circle.__init__", line=13)]),
        klass("Square", line=15, end_line=15, bases=["Shape"]),
        klass("Base", line=17, end_line=19, members=[
            method("Base.__init__", line=18),
            method("Base.create", line=19, kind="classmethod", params=("cls",))]),
        klass("Leaf", line=20, end_line=20, bases=["Base"])],
        bindings=bindings)
    return World(tmp_path, {SHAPES: rec}, bases={
        (SHAPES, "Circle"): [(SHAPES, "Shape")], (SHAPES, "Square"): [(SHAPES, "Shape")],
        (SHAPES, "Leaf"): [(SHAPES, "Base")]})


def test_r2_cls_call_fans_out_over_subclasses(tmp_path):
    w = shapes_world(tmp_path)
    sess = FakeSession()
    rec = call(w, sess, SHAPES, "Shape.create", site(name="cls", line=6, col=15),
               w.loc(SHAPES, 5, 19))
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", via_rule("cls"), "cls-dispatch")
    assert sorted(t.qualname for t in rec.candidates) == ["Circle.__init__", "Shape.__init__"]
    common = call(w, sess, SHAPES, "Base.create", site(name="cls", line=19, col=40),
                  w.loc(SHAPES, 19, 20))
    assert (common.status, common.target.qualname) == ("resolved", "Base.__init__")
    twice = call(w, sess, SHAPES, "Shape.create", site(name="cls", line=6, col=15),
                 w.loc(SHAPES, 5, 19), w.loc(SHAPES, 6, 8))
    assert twice is None


def test_r2_incomplete_subclass_index_keeps_known_candidates(tmp_path):
    cls_call = site(name="cls", line=15, col=30)
    complete = mixin_world(tmp_path, dynamic=False)
    rec = call(complete, FakeSession(), MIX, "Solo.make", cls_call, complete.loc(MIX, 15, 17))
    assert (rec.status, rec.via, rec.target.qualname) == ("resolved", via_rule("cls"),
                                                          "Solo.__init__")
    dynamic = mixin_world(tmp_path / "dynamic", dynamic=True)
    rec = call(dynamic, FakeSession(), MIX, "Solo.make", cls_call, dynamic.loc(MIX, 15, 17))
    assert (rec.status, rec.reason, [t.qualname for t in rec.candidates]) == (
        "ambiguous", "cls-dispatch", ["Solo.__init__"])


def test_r2_type_self_and_dunder_class(tmp_path):
    w = shapes_world(tmp_path)
    sess = FakeSession()
    type_self = site(name="type", line=9, col=15, dotted="type", result_called=True,
                     operands=[operand("receiver", "self", 9, 20)])
    rec = call(w, sess, SHAPES, "Shape.clone", type_self)
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", via_rule("cls"), "cls-dispatch")
    dunder = site(name="__class__", line=10, col=20, dotted="self.__class__")
    assert call(w, sess, SHAPES, "Shape.clone", dunder).reason == "cls-dispatch"
    not_called = dict(type_self, result_called=False)
    assert call(w, sess, SHAPES, "Shape.clone", not_called) is None
    w2 = shapes_world(tmp_path / "rebound", rebind_type=True)
    assert call(w2, sess, SHAPES, "Shape.clone", type_self) is None


def test_r2_class_object_parameter(tmp_path):
    w = shapes_world(tmp_path)
    sess = FakeSession(hover={(23, 4): "(parameter) kind: type[Shape]"},
                       type_definition={(23, 4): [w.loc(SHAPES, 1, 6)]})
    rec = call(w, sess, SHAPES, "make", site(name="kind", line=23, col=4), w.loc(SHAPES, 22, 9))
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", via_rule("cls"), "cls-dispatch")


GREET = "app/greet.py"


def test_r3_call_object_needs_a_defined_dunder_call(tmp_path):
    rec = file_rec("app.greet", classes=[
        module_class([member("use", line=6, params=("g", "m"), end_line=8)]),
        klass("Greeter", line=1, end_line=2, members=[method("Greeter.__call__", line=2)]),
        klass("Mute", line=4, end_line=4)],
        bindings={"Greeter": [binding("class", 1)], "Mute": [binding("class", 4)],
                  "use": [binding("def", 6)]})
    w = World(tmp_path, {GREET: rec})
    sess = FakeSession(hover={(7, 4): "(parameter) g: Greeter", (8, 4): "(parameter) m: Mute"},
                       type_definition={(7, 4): [w.loc(GREET, 1, 6)], (8, 4): [w.loc(GREET, 4, 6)]})
    g = call(w, sess, GREET, "use", site(name="g", line=7, col=4), w.loc(GREET, 6, 8))
    assert (g.status, g.via, g.target.qualname) == ("resolved", via_rule("call_object"),
                                                    "Greeter.__call__")
    assert call(w, sess, GREET, "use", site(name="m", line=8, col=4), w.loc(GREET, 6, 22)) is None


def test_rules_do_not_fire_on_function_targets(tmp_path):
    w = models_world(tmp_path)
    sess = FakeSession()
    assert call(w, sess, MODELS, "use", site(name="use", line=21, col=4),
                w.loc(MODELS, 14, 4)) is None
    assert call(w, sess, MODELS, "use", site("import", name="models", line=1, col=0)) is None
    assert sess.requests == []
