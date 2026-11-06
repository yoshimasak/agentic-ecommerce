"""evaluate metrics: completeness floor, node coverage, edge rate, QA answers,
cross-repo edge set and per-category counts (no pyright)."""

import pytest

from graph_generator import pipeline
from graph_generator.evaluate import (answer_question, build_view, completeness_min,
                                      cross_repo_check, edge_precision_recall, edge_rate,
                                      meets_rate, node_coverage, node_labels, per_category)
from graph_generator.setup_spanner_graph import write_columns


@pytest.mark.parametrize("n,need", [(1, 1), (7, 6), (20, 18), (45, 39), (100, 86), (106, 91),
                                    (120, 103)])
def test_completeness_min_is_floor_085n_plus_one(n, need):
    assert completeness_min(n) == need


@pytest.mark.parametrize("num,den,ok", [(17, 20, True), (16, 20, False), (0, 0, True),
                                        (85, 100, True), (84, 100, False)])
def test_meets_rate(num, den, ok):
    assert meets_rate(num, den) is ok


def _row(table, **values):
    return [values.get(c, "") for c in write_columns(table)]


def _graph():
    """Two files: shapes.py (Circle, area, make) and app.py (main), one extra dist."""
    f_sh, f_app = "F1", "F2"
    built = {"rows": {
        "Files": [_row("Files", file_id=f_sh, path="shapes.py", module="shapes", distribution="app"),
                  _row("Files", file_id=f_app, path="app.py", module="app", distribution="cli")],
        "Classes": [_row("Classes", class_id="C1", qualname="Circle", fqcn="shapes.Circle", file_id=f_sh),
                    _row("Classes", class_id="C0", qualname="<module>", fqcn="shapes.<module>", file_id=f_sh),
                    _row("Classes", class_id="C2", qualname="Shape", fqcn="shapes.Shape", file_id=f_sh),
                    _row("Classes", class_id="C3", qualname="<module>", fqcn="app.<module>", file_id=f_app)],
        "Methods": [_row("Methods", method_id="M1", name="area", class_id="C1", file_id=f_sh,
                         fqmn="shapes.Circle.area", distribution="app"),
                    _row("Methods", method_id="M2", name="make", class_id="C0", file_id=f_sh,
                         fqmn="shapes.make", distribution="app"),
                    _row("Methods", method_id="M3", name="main", class_id="C3", file_id=f_app,
                         fqmn="app.main", distribution="cli"),
                    _row("Methods", method_id="M4", name="__init__", class_id="C1", file_id=f_sh,
                         fqmn="shapes.Circle.__init__", distribution="app")]}}
    derived = {"rows": {
        "MethodCalls": [_row("MethodCalls", caller_method="M3", callee_method="M2"),
                        _row("MethodCalls", caller_method="M3", callee_method="M1"),
                        _row("MethodCalls", caller_method="M2", callee_method="M4")],
        "PossiblyCalls": [_row("PossiblyCalls", caller_method="M3", callee_method="M4")],
        "ClassInherits": [_row("ClassInherits", child_class="C1", parent_class="C2")],
        "FileImports": [_row("FileImports", source_file=f_app, target=f_sh)]}}
    return build_view([(".", built, derived)])


def test_node_coverage_matches_kind_fq_and_file():
    pins = [{"fq": "shapes.Circle", "kind": "class", "file": "shapes.py"},
            {"fq": "shapes.Circle.area", "kind": "method", "file": "shapes.py"},
            {"fq": "shapes.make", "kind": "method", "file": "other.py"},
            {"fq": "shapes.Gone", "kind": "class", "file": "shapes.py"}]
    assert node_coverage(pins, _graph()) == (2, 4)


def _rec(kind, status):
    return {"site": {"caller": "m.f", "kind": kind, "name": "x", "line": 1, "col": 0},
            "status": status}


def test_edge_rate_counts_call_sites_except_builtin():
    artifacts = {"a": {"files": {"m.py": {
        "calls": [_rec("call", "resolved"), _rec("call", "external"), _rec("call", "builtin"),
                  _rec("call", "unresolved"), _rec("call", "ambiguous"),
                  _rec("decorator", "resolved")],
        "imports": [_rec("import", "resolved")], "bases": []}}}}
    assert edge_rate(artifacts) == (2, 4)


QA = [
    ({"type": "node_exists", "subject": "shapes.Circle"}, ["exists"], "equals", True),
    ({"type": "node_exists", "subject": "app.py"}, ["exists"], "equals", True),
    ({"type": "node_exists", "subject": "shapes.Nope"}, ["exists"], "equals", False),
    ({"type": "node_exists", "subject": "shapes.Nope"}, ["missing"], "equals", True),
    ({"type": "callees_of", "subject": "app.main"}, ["shapes.make", "shapes.Circle.area"],
     "exact_set", True),
    ({"type": "callees_of", "subject": "app.main"}, ["shapes.make"], "contains_all", True),
    ({"type": "callees_of", "subject": "app.main"}, ["shapes.make"], "exact_set", False),
    ({"type": "possibly_callees_of", "subject": "app.main"}, ["shapes.Circle.__init__"],
     "equals", True),
    ({"type": "callers_of", "subject": "shapes.make"}, ["app.main"], "equals", True),
    ({"type": "cross_dist_callees_of", "subject": "app.main"},
     ["shapes.make", "shapes.Circle.area"], "exact_set", True),
    ({"type": "cross_dist_callees_of", "subject": "shapes.make"}, [], "exact_set", True),
    ({"type": "parents_of", "subject": "shapes.Circle"}, ["shapes.Shape"], "equals", True),
    ({"type": "children_of", "subject": "shapes.Shape"}, ["shapes.Circle"], "equals", True),
    ({"type": "methods_of", "subject": "shapes.Circle"}, ["area", "__init__"], "exact_set", True),
    ({"type": "class_file", "subject": "shapes.Circle"}, ["shapes.py"], "equals", True),
    ({"type": "imports_of", "subject": "app.py"}, ["shapes.py"], "equals", True),
    ({"type": "callees_of", "subject": "app.main"}, 2, "count_at_least", True),
    ({"type": "callees_of", "subject": "app.main"}, [3], "count_at_least", False),
    ({"type": "who_knows", "subject": "x"}, [], "equals", False),
]


@pytest.mark.parametrize("check,expected,match,ok", QA)
def test_answer_question(check, expected, match, ok):
    q = {"id": "Q", "question": "?", "check": check, "expected": expected, "match": match}
    assert answer_question(q, _graph())[0] is ok


def _xrow(table, src, dst, kind=None):
    if table == "CrossRepoCalls":
        return _row(table, edge_id="e", caller_method=src, callee_method=dst, site_kind="call")
    return _row(table, edge_id="e", source_class=src, target_class=dst, kind=kind)


def test_cross_repo_check_exact_missing_and_unexpected():
    mid = lambda r, p, q: pipeline._make_id("method", r, p, q)
    cid = lambda r, p, q: pipeline._make_id("class", r, p, q)
    expected = [
        {"table": "CrossRepoCalls", "kind": None, "source": "web:src/web/app.py:main",
         "target": "shared:src/iryo_shared/money.py:Price.add"},
        {"table": "CrossRepoRef", "kind": "import", "source": "web:src/web/app.py:<module>",
         "target": "shared:src/iryo_shared/money.py:<module>"},
    ]
    call = _xrow("CrossRepoCalls", mid("web", "src/web/app.py", "main"),
                 mid("shared", "src/iryo_shared/money.py", "Price.add"))
    imp = _xrow("CrossRepoRef", cid("web", "src/web/app.py", "<module>"),
                cid("shared", "src/iryo_shared/money.py", "<module>"), "import")
    new = _xrow("CrossRepoRef", cid("web", "src/web/app.py", "<module>"),
                cid("shared", "src/iryo_shared/money.py", "Price"), "new")
    labels = node_labels("shared", {"src/iryo_shared/money.py": {"classes": [
        {"qualname": "Price", "members": []}]}})
    ok = cross_repo_check(expected, {"CrossRepoCalls": [call], "CrossRepoRef": [imp]}, labels)
    assert ok == {"expected": 2, "actual": 2, "missing": [], "extra": [], "pass": True}
    bad = cross_repo_check(expected, {"CrossRepoCalls": [], "CrossRepoRef": [imp, new]}, labels)
    assert (bad["pass"], bad["expected"], bad["actual"]) == (False, 2, 2)
    assert bad["missing"] == ["CrossRepoCalls[None] web:src/web/app.py:main -> "
                              "shared:src/iryo_shared/money.py:Price.add"]
    assert bad["extra"] == ["CrossRepoRef[new] " + cid("web", "src/web/app.py", "<module>")
                            + " -> shared:src/iryo_shared/money.py:Price"]


def test_per_category_and_edge_precision_recall():
    results = [
        {"category": "IMP", "verdict": "correct",
         "edges": {"claims": 1, "good": 1, "expected": 1, "found": 1}},
        {"category": "IMP", "verdict": "wrong",
         "edges": {"claims": 1, "good": 0, "expected": 1, "found": 0}},
        {"category": "IMP", "verdict": "unanswered",
         "edges": {"claims": 0, "good": 0, "expected": 1, "found": 0}},
        {"category": "DYN", "verdict": "alternate",
         "edges": {"claims": 1, "good": 1, "expected": 1, "found": 0}},
    ]
    assert per_category(results) == {"IMP": {"total": 3, "complete": 1, "sound": 2},
                                     "DYN": {"total": 1, "complete": 1, "sound": 1}}
    assert edge_precision_recall(results) == {"precision": pytest.approx(2 / 3), "recall": 0.25}
    assert edge_precision_recall([]) == {"precision": 1.0, "recall": 1.0}
