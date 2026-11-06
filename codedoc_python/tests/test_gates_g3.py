"""G3 conditional bindings in apply_gates: check (a), check (b), decided branches, R4/R5/R9 names."""
import pytest
from gate_worlds import conditional_world, quals, resolved, tgt
from rules_support import World, binding, file_rec, klass, member, method, module_class, site

from graph_generator.py_gates import apply_gates, record_site
from graph_generator.py_model import External, SiteRecord, via_rule


def test_g3_check_a_reexport_and_constructor(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="Path", line=2, col=4)
    rec = resolved(w, "app/usepath.py", "<module>", tgt(w, "app/fastpath.py", "Path"), s,
                   via=via_rule("init"))
    out = apply_gates(rec, s, "app/usepath.py", w.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "conditional-binding")
    assert quals(out.candidates) == [("app/fastpath.py", "Path"), ("app/slowpath.py", "Path")]


def test_g3_check_b_method_call_on_instance_of_conditional_class(tmp_path):
    w = conditional_world(tmp_path)
    walk = tgt(w, "app/fastpath.py", "Path.walk")
    s = site(name="walk", line=3, col=2, dotted="p.walk", receiver="p", receiver_pos=[3, 0],
             receiver_shape="name")
    out = apply_gates(resolved(w, "app/usepath.py", "<module>", walk, s), s,
                      "app/usepath.py", w.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "conditional-binding")
    assert quals(out.candidates) == [("app/fastpath.py", "Path.walk"),
                                     ("app/slowpath.py", "Path.walk")]
    s2 = site(name="walk", line=5, col=6, dotted="q.walk", receiver="q", receiver_pos=[5, 4])
    out2 = apply_gates(resolved(w, "app/usepath.py", "g", walk, s2), s2, "app/usepath.py",
                       w.gate_ctx())
    assert out2.status == "ambiguous"


def test_g3_escape_before_unknown_star_import(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="escape", line=2, col=0)
    out = apply_gates(resolved(w, "app/main.py", "<module>", tgt(w, "app/markup.py", "escape"),
                               s), s, "app/main.py", w.gate_ctx())
    assert (out.status, out.reason, quals(out.candidates)) == (
        "ambiguous", "conditional-binding", [("app/markup.py", "escape")])
    s2 = site(name="unescape", line=3, col=0)
    out2 = apply_gates(resolved(w, "app/main.py", "<module>",
                                tgt(w, "app/markup.py", "unescape"), s2), s2, "app/main.py",
                       w.gate_ctx())
    assert out2.status == "resolved"


def test_g3_decided_branch_keeps_the_live_answer_only(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="run", line=7, col=0)
    live = resolved(w, "app/plat.py", "<module>", tgt(w, "app/posiximpl.py", "run"), s)
    assert apply_gates(live, s, "app/plat.py", w.gate_ctx()).status == "resolved"
    dead = resolved(w, "app/plat.py", "<module>", tgt(w, "app/winimpl.py", "run"), s)
    out = apply_gates(dead, s, "app/plat.py", w.gate_ctx())
    assert (out.status, quals(out.candidates)) == ("ambiguous", [("app/posiximpl.py", "run")])
    assert apply_gates(live, s, "app/plat.py", w.gate_ctx(platform="Plan9")).status == "ambiguous"


def clock_world(tmp_path):
    """app.service binds Clock to FrozenClock under TYPE_CHECKING, else to SystemClock;
    run() (lines 7-9) builds `clock = Clock()` and calls clock.now() on line 9."""
    clocks = file_rec("app.clocks", classes=[
        module_class(),
        klass("FrozenClock", line=1, end_line=2, members=[method("FrozenClock.now", line=2)]),
        klass("SystemClock", line=4, end_line=5, members=[method("SystemClock.now", line=5)])],
        bindings={"FrozenClock": [binding("class", 1)], "SystemClock": [binding("class", 4)]})
    service = file_rec("app.service", classes=[module_class(
        [member("run", line=7, end_line=9, local_names=("clock",))])],
        bindings={"TYPE_CHECKING": [binding("import", 1, from_module="typing",
                                            imported="TYPE_CHECKING")],
                  "Clock": [binding("import", 3, block_id="if@2:0", condition="TYPE_CHECKING",
                                    from_module="app.clocks", imported="FrozenClock"),
                            binding("import", 5, block_id="if@2:else",
                                    condition="not (TYPE_CHECKING)", from_module="app.clocks",
                                    imported="SystemClock")],
                  "run": [binding("def", 7)]})
    return World(tmp_path, {"app/clocks.py": clocks, "app/service.py": service})


def test_g3_dead_alternative_answer_on_a_local_receiver_is_ambiguous(tmp_path):
    w = clock_world(tmp_path)
    s = site(name="now", line=9, col=10, dotted="clock.now", receiver="clock",
             receiver_pos=[9, 4], receiver_shape="name", callee_shape="attribute")
    dead = resolved(w, "app/service.py", "run", tgt(w, "app/clocks.py", "FrozenClock.now"), s)
    out = apply_gates(dead, s, "app/service.py", w.gate_ctx())
    assert (out.status, out.reason, quals(out.candidates)) == (
        "ambiguous", "conditional-binding", [("app/clocks.py", "SystemClock.now")])
    live = resolved(w, "app/service.py", "run", tgt(w, "app/clocks.py", "SystemClock.now"), s)
    assert apply_gates(live, s, "app/service.py", w.gate_ctx()).status == "resolved"


def test_g3_type_checking_only_binding_never_matches(tmp_path):
    w = conditional_world(tmp_path)
    s = site(name="Model", line=5, col=0)
    rec = resolved(w, "app/types.py", "<module>", tgt(w, "app/models.py", "Model"), s,
                   via=via_rule("init"))
    out = apply_gates(rec, s, "app/types.py", w.gate_ctx())
    assert (out.status, out.reason, out.candidates) == ("ambiguous", "conditional-binding", [])


def test_g3_external_answer_with_conditional_alternatives(tmp_path):
    w = World(tmp_path, {"app/js.py": file_rec("app.js", bindings={"dumps": [
        binding("import", 2, block_id="try@1", from_module="ujson", imported="dumps"),
        binding("import", 4, block_id="except@1:0", from_module="json", imported="dumps")]})})
    s = site(name="dumps", line=6, col=0)
    rec = SiteRecord(site=record_site(w.entities["app/js.py"],
                                      w.decls.member("app/js.py", "<module>"), s),
                     status="external", via="lsp",
                     external=External(dist="stdlib", evidence="location", module="json",
                                       qualname="dumps"))
    assert apply_gates(rec, s, "app/js.py", w.gate_ctx()).status == "ambiguous"


def test_g3_use_inside_the_binding_block_is_certain(tmp_path):
    def thing(mod):
        return file_rec(mod, classes=[module_class(), klass("Thing", line=1, end_line=2)],
                        bindings={"Thing": [binding("class", 1)]})

    w = conditional_world(tmp_path, extra={
        "app/fast2.py": thing("app.fast2"), "app/slow2.py": thing("app.slow2"),
        "app/blocky.py": file_rec("app.blocky", bindings={"Thing": [
            binding("import", 2, block_id="try@1", from_module="app.fast2", imported="Thing"),
            binding("import", 5, block_id="except@1:0", from_module="app.slow2",
                    imported="Thing")]})})
    target = tgt(w, "app/fast2.py", "Thing")
    inside = site(name="Thing", line=3, col=4, block_id="try@1")
    rec = resolved(w, "app/blocky.py", "<module>", target, inside, via=via_rule("init"))
    assert apply_gates(rec, inside, "app/blocky.py", w.gate_ctx()).status == "resolved"
    after = site(name="Thing", line=7, col=0)
    rec2 = resolved(w, "app/blocky.py", "<module>", target, after, via=via_rule("init"))
    assert apply_gates(rec2, after, "app/blocky.py", w.gate_ctx()).status == "ambiguous"


def narrow_world(tmp_path, *, nested=False):
    """app.sel binds g to fa under `if X:` (line 2) and to fb in the else arm (line 6); the
    block also defines h(), whose body calls g() on line 3. With `nested`, an inner `if Y:`
    rebinds g to fb on line 3, between the first binding and a use on line 4."""
    def fn(module, name):
        return file_rec(module, classes=[module_class([member(name, line=1)])],
                        bindings={name: [binding("def", 1)]})
    g = [binding("import", 2, block_id="if@1:0", condition="X", from_module="app.fa",
                 imported="fa")]
    if nested:
        g.append(binding("import", 3, block_id="if@3:0", condition="(X) and (Y)",
                         from_module="app.fb", imported="fb"))
    g.append(binding("import", 6, block_id="if@1:else", condition="not (X)",
                     from_module="app.fb", imported="fb"))
    return World(tmp_path, {"app/fa.py": fn("app.fa", "fa"), "app/fb.py": fn("app.fb", "fb"),
                            "app/fc.py": fn("app.fc", "fc"),
                            "app/sel.py": file_rec("app.sel", classes=[module_class(
                                [member("h", line=3, end_line=3)])],
                                bindings={"g": g, "h": [binding("def", 3)]})})


def union(w, s, answers, *, form="08", caller="<module>"):
    """pyright's several answers as 08 writes them (ambiguous/union) or in the pre-gate form."""
    site_json = record_site(w.entities["app/sel.py"], w.decls.member("app/sel.py", caller), s)
    if form == "08":
        return SiteRecord(site=site_json, status="ambiguous", via="lsp", candidates=answers,
                          reason="union")
    return SiteRecord(site=site_json, status="resolved", via="lsp", target=answers[-1],
                      candidates=list(reversed(answers)))


def test_g3_same_block_use_narrows_pyright_union(tmp_path):
    w = narrow_world(tmp_path)
    fa, fb, fc = (tgt(w, f"app/{n}.py", n) for n in ("fa", "fb", "fc"))
    inside = site(name="g", line=4, col=4, block_id="if@1:0")
    for form in ("08", "pre"):
        out = apply_gates(union(w, inside, [fa, fb], form=form), inside, "app/sel.py", w.gate_ctx())
        assert (out.status, out.target.qualname, out.candidates) == ("resolved", "fa", [])
    outside_answers = apply_gates(union(w, inside, [fb, fc]), inside, "app/sel.py", w.gate_ctx())
    assert (outside_answers.status, outside_answers.reason) == ("ambiguous", "union")
    after = site(name="g", line=8, col=0)
    out = apply_gates(union(w, after, [fa, fb]), after, "app/sel.py", w.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "union")
    in_function = site(name="g", line=3, col=19, block_id="if@1:0")
    out = apply_gates(union(w, in_function, [fa, fb], caller="h"), in_function, "app/sel.py",
                      w.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "union")
    nested = narrow_world(tmp_path / "nested", nested=True)
    nfa, nfb = tgt(nested, "app/fa.py", "fa"), tgt(nested, "app/fb.py", "fb")
    out = apply_gates(union(nested, inside, [nfa, nfb]), inside, "app/sel.py", nested.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "union")


def alias_world(tmp_path):
    """`make` is imported only under an undecidable `if FLAG:`; fn, p and TABLE resolve to it."""
    return World(tmp_path, {
        "app/pure.py": file_rec("app.pure", classes=[module_class([member("make", line=1)])],
                                bindings={"make": [binding("def", 1)]}),
        "app/aliases.py": file_rec("app.aliases", classes=[module_class(single_bindings={
            "fn": {"rhs_kind": "name", "rhs_text": "make", "line": 3, "col": 0,
                   "rhs_pos": [3, 5], "dict_items": None, "module": None},
            "p": {"rhs_kind": "partial", "rhs_text": "functools.partial(make, 1)", "line": 4,
                  "col": 0, "rhs_pos": [4, 22], "dict_items": None, "module": None},
            "TABLE": {"rhs_kind": "dict_literal", "rhs_text": '{"a": make}', "line": 5, "col": 0,
                      "rhs_pos": None, "dict_items": [{"key": "a", "value": "make", "line": 5,
                                                       "col": 15}], "module": None}})],
            bindings={"make": [binding("import", 2, block_id="if@1:0", condition="FLAG",
                                       from_module="app.pure", imported="make")],
                      "functools": [binding("import", 1, module="functools")],
                      "fn": [binding("assign", 3)], "p": [binding("assign", 4)],
                      "TABLE": [binding("assign", 5)]}),
    })


@pytest.mark.parametrize("dotted, via, extra", [
    ("fn", via_rule("alias"), {}),
    ("p", via_rule("partial"), {}),
    ('TABLE["a"]', via_rule("dispatch_literal"), {"callee_shape": "subscript", "key_literal": "a"}),
])
def test_g3_runs_on_names_resolved_by_r4_r5_r9(tmp_path, dotted, via, extra):
    w = alias_world(tmp_path)
    make = tgt(w, "app/pure.py", "make")
    s = site(name=dotted.split("[")[0], line=8, col=0, dotted=dotted, **extra)
    out = apply_gates(resolved(w, "app/aliases.py", "<module>", make, s, via=via), s,
                      "app/aliases.py", w.gate_ctx())
    assert (out.status, out.reason) == ("ambiguous", "conditional-binding")
    plain = apply_gates(resolved(w, "app/aliases.py", "<module>", make, s, via="lsp"), s,
                        "app/aliases.py", w.gate_ctx())
    assert plain.status == "resolved"
