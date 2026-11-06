"""Receiver union check (spec planning amendment A1)."""
from rules_support import FakeSession, World, binding, file_rec, klass, member, method, module_class, run, site

from graph_generator.py_model import SiteRecord
from graph_generator.py_rules import receiver_union_check

UNION = "app/union.py"


def union_world(tmp_path, *, loud=False):
    """AuditLog.write; Mirror.write; Quiet has no write; Base.write is inherited by Left/Right;
    with `loud`, LoudQuiet(Quiet) defines write."""
    classes = [
        module_class([member("use", line=20, params=("sink",), end_line=21)]),
        klass("AuditLog", line=1, end_line=2, members=[method("AuditLog.write", line=2)]),
        klass("Mirror", line=4, end_line=5, members=[method("Mirror.write", line=5)]),
        klass("Quiet", line=7, end_line=7),
        klass("Base", line=9, end_line=10, members=[method("Base.write", line=10)]),
        klass("Left", line=12, end_line=12, bases=["Base"]),
        klass("Right", line=14, end_line=14, bases=["Base"])]
    bases = {(UNION, "Left"): [(UNION, "Base")], (UNION, "Right"): [(UNION, "Base")]}
    if loud:
        classes.append(klass("LoudQuiet", line=16, end_line=17, bases=["Quiet"],
                             members=[method("LoudQuiet.write", line=17)]))
        bases[(UNION, "LoudQuiet")] = [(UNION, "Quiet")]
    rec = file_rec("app.union", classes=classes, bindings={
        c["name"]: [binding("class", c["start_line"])] for c in classes[1:]})
    return World(tmp_path, {UNION: rec}, bases=bases)


CLASS_LINE = {"AuditLog": 1, "Mirror": 4, "Quiet": 7, "Base": 9, "Left": 12, "Right": 14}


def check(w, hover, classes, owner="AuditLog", status="resolved", errors=()):
    sess = FakeSession(hover={(21, 4): hover},
                       type_definition={(21, 4): [w.loc(UNION, CLASS_LINE[c], 6) for c in classes]},
                       errors=errors)
    s = site(name="write", line=21, col=9, dotted="sink.write", receiver="sink",
             receiver_pos=[21, 4], receiver_shape="name", callee_shape="attribute")
    target = w.decls.target(w.decls.at(UNION, CLASS_LINE[owner], 8))
    rec = SiteRecord(site={"caller": "app.union.use", "kind": "call", "name": "write",
                           "line": 21, "col": 9}, status=status, via="lsp", target=target)
    return run(receiver_union_check(w.rule_ctx(sess, UNION, "use"), s, rec))


def test_union_with_a_member_pyright_dropped_is_mixed(tmp_path):
    w = union_world(tmp_path)
    out = check(w, "(parameter) sink: AuditLog | StringIO", ["AuditLog"])
    assert (out.status, out.reason, [t.qualname for t in out.candidates]) == (
        "ambiguous", "mixed", ["AuditLog.write"])


def test_union_of_in_repo_classes(tmp_path):
    w = union_world(tmp_path)
    out = check(w, "(parameter) sink: AuditLog | Mirror", ["AuditLog", "Mirror"])
    assert (out.status, out.reason, sorted(t.qualname for t in out.candidates)) == (
        "ambiguous", "union", ["AuditLog.write", "Mirror.write"])


def test_union_that_reaches_one_method_is_kept(tmp_path):
    w = union_world(tmp_path)
    same = check(w, "(parameter) sink: Left | Right", ["Left", "Right"], owner="Base")
    assert (same.status, same.target.qualname) == ("resolved", "Base.write")
    missing = check(w, "(parameter) sink: AuditLog | Quiet", ["AuditLog", "Quiet"])
    assert missing.status == "resolved"
    optional = check(w, "(parameter) sink: AuditLog | None", ["AuditLog"])
    assert optional.status == "resolved"
    plain = check(w, "(parameter) sink: AuditLog", ["AuditLog"])
    assert plain.status == "resolved"
    already = check(w, "(parameter) sink: AuditLog | Mirror", ["AuditLog", "Mirror"],
                    status="ambiguous")
    assert already.status == "ambiguous" and already.reason is None


def test_union_member_dropped_from_type_definition_still_counts(tmp_path):
    w = union_world(tmp_path)
    out = check(w, "(parameter) sink: AuditLog | StringIO", [])
    assert (out.status, out.reason, [t.qualname for t in out.candidates]) == (
        "ambiguous", "mixed", ["AuditLog.write"])


def test_union_with_a_failed_type_definition_is_mixed(tmp_path):
    w = union_world(tmp_path)
    out = check(w, "(parameter) sink: AuditLog | Mirror", ["AuditLog", "Mirror"],
                errors={("type_definition", 21, 4)})
    assert (out.status, out.reason, [t.qualname for t in out.candidates]) == (
        "ambiguous", "mixed", ["AuditLog.write"])
    no_hover = check(w, "(parameter) sink: AuditLog | Mirror", ["AuditLog", "Mirror"],
                     errors={("hover", 21, 4)})
    assert no_hover.status == "resolved"


def test_union_member_without_the_method_gets_the_subclass_check(tmp_path):
    w = union_world(tmp_path, loud=True)
    out = check(w, "(parameter) sink: AuditLog | Quiet", ["AuditLog", "Quiet"])
    assert (out.status, out.reason, sorted(t.qualname for t in out.candidates)) == (
        "ambiguous", "union", ["AuditLog.write", "LoudQuiet.write"])
