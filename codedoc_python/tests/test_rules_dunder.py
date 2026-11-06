"""R6 dunder: binary, reflected, comparison, `in`, augmented and subscript protocols."""
from rule_worlds import MIX, MODELS, call, mixin_world, models_world
from rules_support import FakeSession, World, binding, file_rec, klass, member, method, module_class, operand, site

from graph_generator.py_model import via_rule

VEC = "app/vec.py"
PARAMS = {"a": "Num", "b": "Num", "p": "Plain2", "v": "Vec", "lone": "Lone"}
CLASS_LINE = {"Num": 10, "Plain2": 17, "Vec": 1, "Lone": 34}


def vec_world(tmp_path):
    rec = file_rec("app.vec", classes=[
        module_class([member("use", line=19, params=tuple(PARAMS), end_line=31)]),
        klass("Vec", line=1, end_line=2, members=[method("Vec.__radd__", line=2)]),
        klass("Mixin", line=3, end_line=5, members=[method("Mixin.f", line=4, params=("self", "v"),
                                                           end_line=5)]),
        klass("Host", line=6, end_line=7, members=[method("Host.__add__", line=7)]),
        klass("Combined", line=8, end_line=8, bases=["Mixin", "Host"]),
        klass("Num", line=10, end_line=16, members=[
            method(f"Num.{n}", line=11 + i) for i, n in enumerate(
                ["__add__", "__radd__", "__eq__", "__contains__", "__iadd__", "__getitem__"])]),
        klass("Plain2", line=17, end_line=17),
        klass("Plain3", line=32, end_line=33, bases=["Plain2"],
              members=[method("Plain3.__iadd__", line=33)]),
        klass("Lone", line=34, end_line=34)],
        bindings={n: [binding("class", line)] for n, line in [
            ("Vec", 1), ("Mixin", 3), ("Host", 6), ("Combined", 8), ("Num", 10),
            ("Plain2", 17), ("Plain3", 32), ("Lone", 34)]})
    return World(tmp_path, {VEC: rec}, bases={
        (VEC, "Combined"): [(VEC, "Mixin"), (VEC, "Host")], (VEC, "Plain3"): [(VEC, "Plain2")]})


def op_site(w, sess, line, op, left, right, op_col=6):
    """Script hovers for `left op right` on `line` and return the operator site."""
    operands = []
    for role, (text, col) in (("left", left), ("right", right)):
        if text in PARAMS:
            sess.hovers[(line, col)] = f"(parameter) {text}: {PARAMS[text]}"
            sess.type_definitions[(line, col)] = [w.loc(VEC, CLASS_LINE[PARAMS[text]], 6)]
        operands.append(operand(role, text, line, col,
                                shape="name" if text.isidentifier() else "other"))
    return site("operator", name=op, line=line, col=op_col, dotted=op, operator=op,
                operands=operands)


def test_r6_mixin_self_plus_v_is_ambiguous(tmp_path):
    w = vec_world(tmp_path)
    sess = FakeSession(hover={(5, 15): "(parameter) self: Self@Mixin",
                              (5, 22): "(parameter) v: Vec"},
                       type_definition={(5, 22): [w.loc(VEC, 1, 6)]})
    s = site("operator", name="+", line=5, col=20, dotted="+", operator="+",
             operands=[operand("left", "self", 5, 15), operand("right", "v", 5, 22)])
    rec = call(w, sess, VEC, "Mixin.f", s)
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", via_rule("dunder"), "ambiguous")
    assert sorted(t.qualname for t in rec.candidates) == ["Host.__add__", "Vec.__radd__"]


def test_r6_mixin_under_a_dynamic_base_is_ambiguous(tmp_path):
    s = site("operator", name="+", line=5, col=20, dotted="+", operator="+",
             operands=[operand("left", "self", 5, 15), operand("right", "v", 5, 22)])
    out = {}
    for dynamic in (False, True):
        w = mixin_world(tmp_path / str(dynamic), dynamic=dynamic)
        sess = FakeSession(hover={(5, 15): "(parameter) self: Self@Mixin",
                                  (5, 22): "(parameter) v: Vec"},
                           type_definition={(5, 22): [w.loc(MIX, 9, 6)]})
        rec = call(w, sess, MIX, "Mixin.f", s)
        out[dynamic] = (rec.status, rec.reason, sorted(t.qualname for t in rec.candidates))
    assert out[False] == ("ambiguous", "ambiguous", ["Host.__add__", "Vec.__radd__"])
    assert out[True] == ("ambiguous", "ambiguous", ["Vec.__radd__"])


def test_r6_binary_protocol(tmp_path):
    w = vec_world(tmp_path)
    sess = FakeSession()
    one = call(w, sess, VEC, "use", op_site(w, sess, 20, "+", ("a", 4), ("p", 8)))
    assert (one.status, one.target.qualname) == ("resolved", "Num.__add__")
    both = call(w, sess, VEC, "use", op_site(w, sess, 21, "+", ("a", 4), ("b", 8)))
    assert (both.status, sorted(t.qualname for t in both.candidates)) == (
        "ambiguous", ["Num.__add__", "Num.__radd__"])
    reflected = call(w, sess, VEC, "use", op_site(w, sess, 27, "+", ("p", 4), ("v", 8)))
    assert (reflected.status, reflected.target.qualname) == ("resolved", "Vec.__radd__")
    unknown = call(w, sess, VEC, "use", op_site(w, sess, 28, "+", ("x", 4), ("a", 8)))
    assert (unknown.status, unknown.reason) == ("unresolved", "no-rule")
    literal = call(w, sess, VEC, "use", op_site(w, sess, 30, "+", ("a", 4), ("1", 8)))
    assert literal.status == "unresolved"


def test_r6_comparisons_in_and_augmented(tmp_path):
    w = vec_world(tmp_path)
    sess = FakeSession()
    eq = call(w, sess, VEC, "use", op_site(w, sess, 22, "==", ("a", 4), ("b", 9)))
    assert (eq.status, eq.target.qualname) == ("resolved", "Num.__eq__")
    ne = call(w, sess, VEC, "use", op_site(w, sess, 23, "!=", ("a", 4), ("b", 9)))
    assert ne.status == "unresolved"
    contains = call(w, sess, VEC, "use", op_site(w, sess, 24, "in", ("1", 4), ("a", 9)))
    assert (contains.status, contains.target.qualname) == ("resolved", "Num.__contains__")
    iadd = call(w, sess, VEC, "use", op_site(w, sess, 25, "+=", ("a", 4), ("p", 9)))
    assert (iadd.status, iadd.target.qualname) == ("resolved", "Num.__iadd__")
    fallback = call(w, sess, VEC, "use", op_site(w, sess, 29, "+=", ("lone", 4), ("a", 12)))
    assert (fallback.status, fallback.target.qualname) == ("resolved", "Num.__radd__")
    blocked = call(w, sess, VEC, "use", op_site(w, sess, 31, "+=", ("p", 4), ("a", 9)))
    assert (blocked.status, sorted(t.qualname for t in blocked.candidates)) == (
        "ambiguous", ["Num.__radd__", "Plain3.__iadd__"])


def test_r6_subscript_load_and_store(tmp_path):
    w = vec_world(tmp_path)
    sess = FakeSession(hover={(26, 4): "(parameter) a: Num"},
                       type_definition={(26, 4): [w.loc(VEC, 10, 6)]})
    load = site("subscript", name="[", line=26, col=5, dotted="a",
                operands=[operand("object", "a", 26, 4)])
    rec = call(w, sess, VEC, "use", load)
    assert (rec.status, rec.via, rec.target.qualname) == ("resolved", via_rule("dunder"),
                                                          "Num.__getitem__")
    store = dict(load, access="store")
    assert call(w, sess, VEC, "use", store).status == "unresolved"
    delete = dict(load, access="del")
    assert call(w, sess, VEC, "use", delete).status == "unresolved"


def test_class_object_subscript_gives_no_edge(tmp_path):
    w = models_world(tmp_path)
    sess = FakeSession(hover={(18, 4): "(type) R = Registry"},
                       type_definition={(18, 4): [w.loc(MODELS, 1, 6)]})
    sub = site("subscript", name="[", line=18, col=5, dotted="R",
               operands=[operand("object", "R", 18, 4)])
    rec = call(w, sess, MODELS, "use", sub)
    assert (rec.status, rec.reason, rec.target) == ("unresolved", "no-rule", None)
