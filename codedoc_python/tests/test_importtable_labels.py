"""Normal mode: label_empty labels pyright's empty answers as external or unresolved (spec §5.9)."""
import pytest
from rules_support import binding, file_rec, imp, site
from table_world import MAIN, resolve, table_world


@pytest.mark.parametrize("dotted, line, dist, evidence, module, qualname", [
    ("yaml.safe_load", 22, "pyyaml", "declared-dependency", "yaml", "safe_load"),
    ("requests.get", 23, "requests", "declared-dependency", "requests", "get"),
    ("mystery.x", 24, None, "unattributed", "mystery", "x"),
    ("json.dumps", 25, "stdlib", "name", "json", "dumps"),
    ("thing", 32, None, "unattributed", "shadowpkg", "thing"),
])
def test_label_empty_external_labels(tmp_path, dotted, line, dist, evidence, module, qualname):
    w, table = table_world(tmp_path)
    s = site(name=dotted.split(".")[-1], line=line, col=4, dotted=dotted)
    rec = resolve(w, table, "run", s, "label_empty")
    assert (rec.status, rec.external.dist, rec.external.evidence, rec.via) == (
        "external", dist, evidence, "none")
    assert (rec.external.module, rec.external.qualname) == (module, qualname)


def test_label_empty_never_resolves(tmp_path):
    w, table = table_world(tmp_path)
    rec = resolve(w, table, "run", site(name="helper", line=18, col=4), "label_empty")
    assert (rec.status, rec.reason, rec.via) == ("unresolved", "no-answer", "none")
    local = resolve(w, table, "run", site(name="m", line=30, col=8, dotted="obj.m",
                                          receiver="obj", receiver_pos=[30, 4]), "label_empty")
    assert (local.status, local.reason) == ("unresolved", "no-answer")
    builtin = resolve(w, table, "run", site(name="len", line=28, col=4), "label_empty")
    assert builtin.status == "unresolved"
    operator = resolve(w, table, "run", site("operator", name="+", line=28, col=6), "label_empty")
    assert operator.status == "unresolved"


def test_label_empty_import_sites(tmp_path):
    w, table = table_world(tmp_path)
    in_repo = resolve(w, table, "<module>", site("import", name="util", line=1, col=9),
                      "label_empty")
    assert (in_repo.status, in_repo.reason) == ("unresolved", "no-answer")
    std = resolve(w, table, "<module>", site("import", name="json", line=5, col=7), "label_empty")
    assert (std.status, std.external.dist, std.external.module) == ("external", "stdlib", "json")


def test_label_empty_relative_import_over_several_lines(tmp_path):
    entry = imp("from", "app.missing", [("gone", None)], 1, level=1)
    entry["names"][0]["line"] = 2
    rel = "app/src/app/rel.py"
    extra = {rel: file_rec("app.rel", bindings={
        "gone": [binding("import", 2, from_module="app.missing", imported="gone")]},
        imports=[entry])}
    w, table = table_world(tmp_path, extra=extra)
    rec = table.label_empty(rel, w.decls.member(rel, "<module>"), site(name="gone", line=5, col=0))
    assert (rec.status, rec.reason, rec.via) == ("unresolved", "no-answer", "none")


def test_module_file_follows_the_visible_roots(tmp_path):
    w, table = table_world(tmp_path)
    assert table.module_file("app.util", MAIN) == "app/src/app/util.py"
    assert table.module_file("lib.core", MAIN) == "lib/src/lib/core.py"
    assert table.module_file("shadowpkg", MAIN) is None
    assert table.module_file("nothing.here", MAIN) is None
