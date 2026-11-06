"""G6 decorated targets, and the gate order (G1 before G6)."""
from gate_worlds import resolved, tgt
from rules_support import World, binding, file_rec, member, module_class, site

from graph_generator.py_gates import apply_gates


def deco_world(tmp_path):
    return World(tmp_path, {"app/deco.py": file_rec("app.deco", classes=[module_class([
        member("deprecated", line=1, params=("repl",)),
        member("new_impl", line=6),
        member("old", line=9, decorators=("deprecated(new_impl)",)),
        member("cached", line=12, decorators=("functools.lru_cache(maxsize=1)",)),
        member("plain", line=15)])],
        bindings={"deprecated": [binding("def", 1)], "new_impl": [binding("def", 6)],
                  "old": [binding("def", 9)], "cached": [binding("def", 12)],
                  "plain": [binding("def", 15)],
                  "functools": [binding("import", 0, module="functools")]})})


def test_g6_decorated_target_with_replacing_decorator(tmp_path):
    w = deco_world(tmp_path)
    old = tgt(w, "app/deco.py", "old")
    s = site(name="old", line=20, col=0)
    reject_old = w.gate_ctx(decorated_ok=lambda t: t.qualname != "old")
    out = apply_gates(resolved(w, "app/deco.py", "<module>", old, s), s, "app/deco.py", reject_old)
    assert (out.status, out.reason, out.candidates, out.syntactic_target) == (
        "ambiguous", "decorated", [old], "app.deco.deprecated")
    accepted = apply_gates(resolved(w, "app/deco.py", "<module>", old, s), s, "app/deco.py",
                           w.gate_ctx(decorated_ok=lambda t: True))
    assert accepted.status == "resolved"
    plain = tgt(w, "app/deco.py", "plain")
    assert apply_gates(resolved(w, "app/deco.py", "<module>", plain, s), s, "app/deco.py",
                       w.gate_ctx(decorated_ok=lambda t: False)).status == "resolved"


def test_g6_syntactic_target_skips_allowlisted_decorators(tmp_path):
    w = deco_world(tmp_path)
    cached = tgt(w, "app/deco.py", "cached")
    s = site(name="cached", line=20, col=0)
    out = apply_gates(resolved(w, "app/deco.py", "<module>", cached, s), s, "app/deco.py",
                      w.gate_ctx(decorated_ok=lambda t: False))
    assert out.syntactic_target == "functools.lru_cache"


def test_gates_run_in_order_g1_before_g6(tmp_path):
    w = deco_world(tmp_path)
    old, plain = tgt(w, "app/deco.py", "old"), tgt(w, "app/deco.py", "plain")
    s = site(name="old", line=20, col=0)
    rec = resolved(w, "app/deco.py", "<module>", old, s, candidates=[old, plain])
    out = apply_gates(rec, s, "app/deco.py", w.gate_ctx(decorated_ok=lambda t: False))
    assert (out.status, out.reason) == ("ambiguous", "union")
