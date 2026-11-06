"""G4 stdlib-shadow and G5 duplicate-package."""
from gate_worlds import quals, resolved, tgt
from rules_support import World, binding, file_rec, imp, member, module_class, site

from graph_generator.py_gates import apply_gates, record_site
from graph_generator.py_model import External, SiteRecord, Target


def shadow_world(tmp_path):
    """tools/logging.py is a loose script named like the stdlib; tools/run.py imports logging."""
    return World(tmp_path, {
        "tools/logging.py": file_rec("logging", classes=[module_class([member("getLogger", line=1)])],
                                     bindings={"getLogger": [binding("def", 1)]}, origin="script"),
        "tools/run.py": file_rec("run", bindings={
            "logging": [binding("import", 1, module="logging")],
            "os": [binding("import", 2, module="os")]},
            imports=[imp("import", "logging", [("logging", None)], 1),
                     imp("import", "os", [("os", None)], 2)], origin="script"),
        "other/logging.py": file_rec("logging", unit="other"),
    })


def external(w, s, module, qualname=None):
    site_json = record_site(w.entities["tools/run.py"], w.decls.member("tools/run.py", "<module>"), s)
    return SiteRecord(site=site_json, status="external", via="lsp",
                      external=External(dist="stdlib", evidence="location", module=module,
                                        qualname=qualname))


def test_g4_stdlib_shadow(tmp_path):
    w = shadow_world(tmp_path)
    stdlib = {"logging", "os"}
    s = site(name="getLogger", line=3, col=8, dotted="logging.getLogger")
    out = apply_gates(external(w, s, "logging", "getLogger"), s, "tools/run.py",
                      w.gate_ctx(stdlib=stdlib))
    assert (out.status, out.reason) == ("ambiguous", "stdlib-shadow")
    s_os = site(name="getcwd", line=4, col=3, dotted="os.getcwd")
    assert apply_gates(external(w, s_os, "os", "getcwd"), s_os, "tools/run.py",
                       w.gate_ctx(stdlib=stdlib)).status == "external"
    imp_site = site("import", name="logging", line=1, col=7)
    assert apply_gates(external(w, imp_site, "logging"), imp_site, "tools/run.py",
                       w.gate_ctx(stdlib=stdlib)).reason == "stdlib-shadow"
    assert apply_gates(external(w, s, "logging", "getLogger"), s, "tools/run.py",
                       w.gate_ctx(unit="nobody", stdlib=stdlib)).status == "external"


def test_g4_skips_a_relative_import_written_over_several_lines(tmp_path):
    entry = imp("from", "logging.base", [("emit", None)], 1, level=1)
    entry["names"][0]["line"] = 2
    w = World(tmp_path, {
        "logging/__init__.py": file_rec("logging"),
        "logging/base.py": file_rec("logging.base", classes=[module_class([member("emit", line=1)])],
                                    bindings={"emit": [binding("def", 1)]}),
        "logging/handlers2.py": file_rec("logging.handlers2", bindings={
            "emit": [binding("import", 2, from_module="logging.base", imported="emit")]},
            imports=[entry]),
    })
    s = site(name="emit", line=5, col=0)
    rec = resolved(w, "logging/handlers2.py", "<module>", tgt(w, "logging/base.py", "emit"), s)
    assert apply_gates(rec, s, "logging/handlers2.py", w.gate_ctx(stdlib={"logging"})).status == \
        "resolved"
    entry["level"] = 0
    absolute = World(tmp_path / "abs", w.entities)
    rec2 = resolved(absolute, "logging/handlers2.py", "<module>",
                    tgt(absolute, "logging/base.py", "emit"), s)
    assert apply_gates(rec2, s, "logging/handlers2.py",
                       absolute.gate_ctx(stdlib={"logging"})).reason == "stdlib-shadow"


def dup_world(tmp_path):
    return World(tmp_path, {
        "app/src/rezept/calc.py": file_rec("rezept.calc", classes=[module_class([
            member("fee", line=1)])], bindings={"fee": [binding("def", 1)]}),
        "legacy/src/rezept/calc.py": file_rec("rezept.calc", unit="legacy", classes=[
            module_class([member("fee", line=1)])], bindings={"fee": [binding("def", 1)]}),
        "app/src/billing.py": file_rec("billing", bindings={
            "calc": [binding("import", 1, from_module="rezept", imported="calc")]},
            imports=[imp("from", "rezept", [("calc", None)], 1)]),
        "app/src/clean.py": file_rec("clean", classes=[module_class([member("ok", line=1)])],
                                     bindings={"ok": [binding("def", 1)]}),
    })


def test_g5_duplicate_package(tmp_path):
    w = dup_world(tmp_path)
    dups = {"app": {"rezept": ["unit:app", "unit:legacy"]}}
    s = site(name="fee", line=2, col=5, dotted="calc.fee")
    out = apply_gates(resolved(w, "app/src/billing.py", "<module>",
                               tgt(w, "app/src/rezept/calc.py", "fee"), s), s,
                      "app/src/billing.py", w.gate_ctx(duplicates=dups))
    assert (out.status, out.reason) == ("ambiguous", "duplicate-package")
    assert quals(out.candidates) == [("app/src/rezept/calc.py", "fee"),
                                     ("legacy/src/rezept/calc.py", "fee")]
    imp_site = site("import", name="rezept", line=1, col=5)
    imp_rec = SiteRecord(site=out.site, status="resolved", via="lsp",
                         target=Target(unit="app", module="rezept.calc", qualname="",
                                       relpath="app/src/rezept/calc.py", line=1, kind="module"))
    assert apply_gates(imp_rec, imp_site, "app/src/billing.py",
                       w.gate_ctx(duplicates=dups)).reason == "duplicate-package"
    s_ok = site(name="ok", line=3, col=0)
    ok = resolved(w, "app/src/clean.py", "<module>", tgt(w, "app/src/clean.py", "ok"), s_ok)
    assert apply_gates(ok, s_ok, "app/src/clean.py",
                       w.gate_ctx(duplicates=dups)).status == "resolved"
    ext = SiteRecord(site=out.site, status="external", via="lsp",
                     external=External(dist="rezept", evidence="installed", module="rezept.calc",
                                       qualname="fee"))
    gated = apply_gates(ext, s, "app/src/billing.py", w.gate_ctx(duplicates=dups))
    assert (gated.status, gated.candidates) == ("ambiguous", [])


def test_g4_covers_the_module_r11_imported(tmp_path):
    w = World(tmp_path, {
        "app/json.py": file_rec("json", classes=[module_class([member("dumps", line=1)])],
                                bindings={"dumps": [binding("def", 1)]}),
        "app/dyn.py": file_rec("app.dyn", classes=[module_class(
            [member("use", line=5, end_line=7)], single_bindings={
                "mod": {"rhs_kind": "import_module", "rhs_text": 'importlib.import_module("json")',
                        "line": 2, "col": 0, "rhs_pos": None, "dict_items": None,
                        "module": "json"}})],
            bindings={"importlib": [binding("import", 1, module="importlib")],
                      "mod": [binding("assign", 2)], "use": [binding("def", 5)]}),
    })
    s = site(name="dumps", line=6, col=8, dotted="mod.dumps", receiver="mod",
             receiver_pos=[6, 4], receiver_shape="name", callee_shape="attribute")
    rec = resolved(w, "app/dyn.py", "use", tgt(w, "app/json.py", "dumps"), s,
                   via="convention:import_literal")
    out = apply_gates(rec, s, "app/dyn.py", w.gate_ctx(stdlib={"json"}))
    assert (out.status, out.reason) == ("ambiguous", "stdlib-shadow")
    assert apply_gates(rec, s, "app/dyn.py", w.gate_ctx(stdlib=set())).status == "resolved"
