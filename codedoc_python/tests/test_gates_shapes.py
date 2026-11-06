"""Gates on record shapes: G1 union, G2 mixed, G7 dynamic, G8 no-declaration, G9 syntax-error."""
from gate_worlds import conditional_world, quals, resolved, tgt
from rules_support import site

from graph_generator.py_gates import apply_gates
from graph_generator.py_model import External, SiteRecord, Target


def test_g1_union_and_folded_duplicates(tmp_path):
    w = conditional_world(tmp_path)
    a, b = tgt(w, "app/winimpl.py", "run"), tgt(w, "app/posiximpl.py", "run")
    s = site(name="run", line=7, col=0)
    rec = resolved(w, "app/plat.py", "<module>", a, s, candidates=[a, b])
    out = apply_gates(rec, s, "app/plat.py", w.gate_ctx(platform="Plan9"))
    assert (out.status, out.reason, quals(out.candidates)) == (
        "ambiguous", "union", [("app/posiximpl.py", "run"), ("app/winimpl.py", "run")])
    unescape = tgt(w, "app/markup.py", "unescape")
    same = resolved(w, "app/main.py", "<module>", unescape, s, candidates=[unescape, unescape])
    out = apply_gates(same, s, "app/main.py", w.gate_ctx())
    assert (out.status, out.target, out.candidates) == ("resolved", unescape, [])


def test_g1_leaves_the_u1_override_record_alone(tmp_path):
    w = conditional_world(tmp_path)
    a, b = tgt(w, "app/markup.py", "unescape"), tgt(w, "app/usepath.py", "g")
    s = site(name="unescape", line=3, col=0)
    rec = resolved(w, "app/main.py", "<module>", a, s, candidates=[b], reason="override")
    assert apply_gates(rec, s, "app/main.py", w.gate_ctx()).status == "resolved"


def test_g2_mixed_in_repo_and_external(tmp_path):
    w = conditional_world(tmp_path)
    a = tgt(w, "app/models.py", "Model")
    s = site(name="Model", line=9, col=0)
    ext = External(dist="stdlib", evidence="location", module="json", qualname="dumps")
    out = apply_gates(resolved(w, "app/main.py", "<module>", a, s, external=ext), s,
                      "app/main.py", w.gate_ctx())
    assert (out.status, out.reason, out.candidates) == ("ambiguous", "mixed", [a])
    only_ext = SiteRecord(site={}, status="external", via="lsp", external=ext)
    assert apply_gates(only_ext, s, "app/main.py", w.gate_ctx()).status == "external"


def test_g7_g8_g9(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="x", line=10, col=0)
    value = Target(unit="app", module="app.main", qualname="<module>", relpath="app/main.py",
                   line=10, kind="value")
    rec = resolved(w, "app/main.py", "<module>", value, s)
    assert apply_gates(rec, s, "app/main.py", w.gate_ctx()).status == "dynamic"
    nodecl = resolved(w, "app/main.py", "<module>", None, s)
    out = apply_gates(nodecl, s, "app/main.py", w.gate_ctx())
    assert (out.status, out.reason) == ("unresolved", "no-declaration")
    label = SiteRecord(site=rec.site, status="external", via="none",
                       external=External(dist=None, evidence="unattributed", module="zz"))
    out = apply_gates(label, s, "app/main.py", w.gate_ctx(syntax_errors=[5]))
    assert (out.status, out.reason, out.external) == ("unresolved", "syntax-error", None)
    assert apply_gates(label, s, "app/main.py", w.gate_ctx(syntax_errors=[11])).status == "external"
    table = SiteRecord(site=rec.site, status="unresolved", via="import-table", reason="no-answer")
    assert apply_gates(table, s, "app/main.py", w.gate_ctx(syntax_errors=[5])).reason == "no-answer"
    answered = SiteRecord(site=rec.site, status="unresolved", via="none", reason="no-declaration")
    assert apply_gates(answered, s, "app/main.py",
                       w.gate_ctx(syntax_errors=[5])).reason == "no-declaration"
    kept = apply_gates(resolved(w, "app/main.py", "<module>", tgt(w, "app/models.py", "Model"), s),
                       s, "app/main.py", w.gate_ctx())
    assert kept.status == "resolved"


def test_g9_error_region_whatever_pyright_answered(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="Model", line=9, col=0, error_region=True)
    rec = resolved(w, "app/main.py", "<module>", tgt(w, "app/models.py", "Model"), s)
    out = apply_gates(rec, s, "app/main.py", w.gate_ctx())
    assert (out.status, out.reason, out.target, out.candidates) == (
        "unresolved", "syntax-error", None, [])
