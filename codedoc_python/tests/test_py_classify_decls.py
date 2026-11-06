import pytest

from graph_generator.py_classify import DeclHit, DeclIndex
from graph_generator.py_model import Target
from tests.decl_builders import file_record, klass, member, module_class

REL = "src/app/reg.py"


def _entities() -> dict:
    run = member("Registry.run", start=5, end=7, ranges=[[5, 8, 5, 11]])
    getter = member("Registry.full{get}", kind="property_get", start=10, end=11,
                    ranges=[[10, 8, 10, 12]])
    setter = member("Registry.full{set}", kind="property_set", start=14, end=15,
                    ranges=[[14, 8, 14, 12]])
    helper = member("Registry.run.<locals>.helper", kind="function", start=6, end=7,
                    ranges=[[6, 12, 6, 18]])
    registry = klass("Registry", start=3, end=15, name_ranges=[[3, 6, 3, 14]],
                     members=[run, helper, getter, setter])
    redo = member("redo", kind="function", start=20, end=21, definitions=2,
                  ranges=[[17, 4, 17, 8], [20, 4, 20, 8]])
    ov = member("ov", kind="function", start=27, end=28,
                ranges=[[23, 4, 23, 6], [25, 4, 25, 6], [27, 4, 27, 6]])
    legacy = klass("Legacy", start=29, end=32, name_ranges=[[30, 6, 30, 12]])
    return {
        REL: file_record("app.reg", "app", [module_class(32, [redo, ov]), registry, legacy]),
        "scripts/main.py": file_record("main", "repo", [module_class(3)]),
        "tools/main.py": file_record("main", "repo", [module_class(3)]),
    }


@pytest.mark.parametrize("line0,col0,expected", [
    (4, 8, DeclHit("method", REL, "app.reg", "Registry.run", 5, "app")),
    (4, 10, DeclHit("method", REL, "app.reg", "Registry.run", 5, "app")),
    (2, 6, DeclHit("class", REL, "app.reg", "Registry", 3, "app")),
    (9, 8, DeclHit("method", REL, "app.reg", "Registry.full{get}", 10, "app")),
    (13, 8, DeclHit("method", REL, "app.reg", "Registry.full{set}", 14, "app")),
    (5, 12, DeclHit("method", REL, "app.reg", "Registry.run.<locals>.helper", 6, "app")),
    (16, 4, DeclHit("method", REL, "app.reg", "redo", 20, "app")),
    (19, 4, DeclHit("method", REL, "app.reg", "redo", 20, "app")),
    (22, 4, DeclHit("method", REL, "app.reg", "ov", 27, "app")),
    (24, 4, DeclHit("method", REL, "app.reg", "ov", 27, "app")),
    (0, 0, DeclHit("module", REL, "app.reg", "", 1, "app")),
    (29, 6, DeclHit("class", REL, "app.reg", "Legacy", 30, "app")),
    (28, 1, DeclHit("value", REL, "app.reg", "<module>", 29, "app")),
    (4, 12, DeclHit("value", REL, "app.reg", "Registry.run", 5, "app")),
    (5, 4, DeclHit("value", REL, "app.reg", "Registry.run.<locals>.helper", 6, "app")),
    (1, 0, DeclHit("value", REL, "app.reg", "<module>", 2, "app")),
])
def test_at_maps_name_ranges_merged_nodes_and_values(line0, col0, expected):
    idx = DeclIndex.from_entities(_entities())
    assert idx.at(REL, line0, col0) == expected


@pytest.mark.parametrize("relpath,line0,col0", [
    ("nope.py", 0, 0),
    (REL, -1, -1),
    (REL, 40, 0),
])
def test_at_returns_none_without_a_node(relpath, line0, col0):
    assert DeclIndex.from_entities(_entities()).at(relpath, line0, col0) is None


def test_lookups_by_qualname_and_module():
    idx = DeclIndex.from_entities(_entities())
    assert idx.file(REL)["module"] == "app.reg"
    assert idx.cls(REL, "Registry")["start_line"] == 3
    assert idx.member(REL, "Registry.full{set}")["member_kind"] == "property_set"
    assert idx.member_owner(REL, "Registry.run.<locals>.helper") == "Registry"
    assert idx.member_owner(REL, "redo") == "<module>"
    assert idx.module_file("app.reg") == REL
    assert idx.module_file("main") is None
    assert idx.module_files("main") == ["scripts/main.py", "tools/main.py"]
    assert idx.module_file("missing") is None
    assert idx.has_module("app") and idx.has_module("app.reg") and not idx.has_module("ap")
    assert idx.relpaths() == ["scripts/main.py", REL, "tools/main.py"]


def test_target_from_hits():
    idx = DeclIndex.from_entities(_entities())
    assert idx.target(idx.at(REL, 4, 8)) == Target(
        unit="app", module="app.reg", qualname="Registry.run", relpath=REL, line=5,
        kind="method")
    assert idx.target(idx.at(REL, 0, 0)).kind == "module"
    with pytest.raises(ValueError):
        idx.target(idx.at(REL, 1, 0))


@pytest.mark.parametrize("line,expected", [
    (5, "<module>"),
    (6, "Registry.run"),
    (7, "Registry.run.<locals>.helper"),
    (8, "<module>"),
    (1, "<module>"),
])
def test_scope_member_puts_def_lines_in_the_enclosing_scope(line, expected):
    assert DeclIndex.from_entities(_entities()).scope_member(REL, line)["qualname"] == expected


def test_enclosing_classes_innermost_first():
    inner = klass("Outer.Inner", start=3, end=5)
    outer = klass("Outer", start=1, end=8)
    idx = DeclIndex.from_entities({"m.py": file_record("m", "u", [module_class(8), outer, inner])})
    assert [c["qualname"] for c in idx.enclosing_classes("m.py", 4)] == ["Outer.Inner", "Outer"]
    assert [c["qualname"] for c in idx.enclosing_classes("m.py", 7)] == ["Outer"]


def test_source_and_parsed_need_a_root(tmp_path):
    (tmp_path / "m.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("def (:\n", encoding="utf-8")
    ents = {"m.py": file_record("m", "u", [module_class(2)]),
            "bad.py": file_record("bad", "u", [module_class(1)])}
    rooted = DeclIndex.from_entities(ents, root=str(tmp_path))
    assert rooted.source("m.py").startswith("def f")
    assert rooted.parsed("m.py").body[0].name == "f"
    assert rooted.parsed("bad.py") is None
    assert rooted.source("other.py") is None
    assert DeclIndex.from_entities(ents).source("m.py") is None
