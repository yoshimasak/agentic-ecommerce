"""evaluate on a tiny real fixture.

Phases 1 and 1.5 and the graph builders are real; Phase 1.6 is replaced by a
scripted resolver that answers from the real entities, so the scorer, metrics
and QA run end to end without pyright. The lsp-marked test runs the same
fixture through real pyright.
"""

import json

import pytest

from graph_generator import evaluate, pipeline
from graph_generator.py_model import RESOLUTIONS_VERSION, fq

SHAPES = (
    "class Circle:\n"
    "    def __init__(self, r):\n"
    "        self.r = r\n"
    "\n"
    "    def area(self):\n"
    "        return 3 * self.r * self.r\n"
    "\n"
    "\n"
    "def make(r):\n"
    "    return Circle(r)\n"
)
APP = (
    "from shapes import make\n"
    "\n"
    "\n"
    "def main():\n"
    "    c = make(2)\n"
    "    print(c.area())\n"
)


def _want(qualname):
    return {"fq": f"shapes.{qualname}", "distribution": "tiny", "kind": "method",
            "file": "shapes.py"}


def _case(cid, snippet, token, line, col, expect):
    return {"id": cid, "category": cid.split("-")[0], "file": "app.py", "snippet": snippet,
            "token": token, "occurrence": 1, "site_kind": "call", "line": line, "col": col,
            "why": "tiny fixture", "entry": None,
            "expect": {"targets": [], "candidates": [], "static_target": None,
                       "syntactic_target": None, "runtime_targets": [], **expect}}


MANIFEST = {
    "version": 1, "fixture": "iryo-kanri-system", "python_version": "3.12", "platform": "Linux",
    "repos": [{"name": "tiny", "dir": "."}],
    "cases": [
        _case("HOF-001", "c = make(2)", "make", 5, 8,
              {"status": "resolved", "targets": [_want("make")]}),
        _case("CLS-001", "print(c.area())", "print", 6, 4, {"status": "builtin"}),
        _case("TYP-001", "print(c.area())", "area", 6, 12,
              {"status": "resolved", "targets": [_want("Circle.area")]}),
    ],
    "decl_pins": [{"fq": "shapes.Circle", "kind": "class", "file": "shapes.py"},
                  {"fq": "shapes.Circle.area", "kind": "method", "file": "shapes.py"},
                  {"fq": "shapes.make", "kind": "method", "file": "shapes.py"}],
    "cross_repo_edges": [],
}
QA = {"version": 1, "fixture": "iryo-kanri-system", "language": "ja", "questions": [
    {"id": "Q1", "question": "main は何を呼ぶか", "check": {"type": "callees_of", "subject": "app.main"},
     "expected": ["shapes.make", "shapes.Circle.area"], "match": "exact_set"},
    {"id": "Q2", "question": "Circle クラスはあるか",
     "check": {"type": "node_exists", "subject": "shapes.Circle"}, "expected": ["exists"],
     "match": "equals"}]}


def write_tiny(root):
    """The tiny fixture under <root>/test_codes/iryo-kanri-system (one repo, no unit markers)."""
    fixture = root / "test_codes" / "iryo-kanri-system"
    (fixture / "ground_truth").mkdir(parents=True)
    (fixture / "shapes.py").write_text(SHAPES, encoding="utf-8")
    (fixture / "app.py").write_text(APP, encoding="utf-8")
    (fixture / "ground_truth" / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (fixture / "ground_truth" / "qa_questions.json").write_text(
        json.dumps(QA, ensure_ascii=False), encoding="utf-8")
    (fixture / "ground_truth" / "cases.py").write_text("CASES = [dict(id='x')]\n", encoding="utf-8")
    return fixture


ANSWERS = {"make": "make", "area": "Circle.area", "Circle": "Circle.__init__", "print": None}


def scripted_phase1c(data):
    """Answer every call site the extractor found, from the extractor's own records."""
    shapes = data.extracted_entities["shapes.py"]
    lines = {m["qualname"]: m["start_line"] for c in shapes["classes"] for m in c["members"]}
    files = {}
    for rel, rec in data.extracted_entities.items():
        calls = []
        for cls in rec["classes"]:
            for member in cls["members"]:
                for site in member["sites"]:
                    if site["kind"] != "call":
                        continue
                    qualname = ANSWERS[site["name"]]
                    target = None if qualname is None else {
                        "unit": shapes["unit"], "module": shapes["module"], "qualname": qualname,
                        "relpath": "shapes.py", "line": lines[qualname], "kind": "method",
                        "repo": None}
                    calls.append({
                        "site": {"caller": fq(rec["module"], member["qualname"]),
                                 "kind": "call", "name": site["name"], "line": site["line"],
                                 "col": site["col"]},
                        "status": "builtin" if target is None else "resolved",
                        "via": "convention:init" if qualname == "Circle.__init__" else "lsp",
                        "target": target, "static_target": None,
                        "external": None, "candidates": [], "syntactic_target": None,
                        "reason": None})
        files[rel] = {"sha256": rec["sha256"], "calls": calls, "imports": [], "bases": []}
    data.resolutions = {"version": RESOLUTIONS_VERSION,
                        "engine": {"name": "pyright", "version": "scripted"},
                        "repo": data.repo, "units": {}, "files": files, "stats": {}}


def test_tiny_fixture_end_to_end_with_scripted_resolution(tmp_path, out_dir, monkeypatch):
    write_tiny(tmp_path)
    monkeypatch.setattr(pipeline, "phase1c_lsp_resolution", scripted_phase1c)
    report = evaluate.evaluate_fixture("iryo-kanri-system", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None)
    assert report["verdicts"] == {"correct": 3, "alternate": 0, "wrong": 0, "unanswered": 0}
    assert report["node_coverage"] == {"value": 1.0, "pass": True}
    assert report["edge_rate"] == {"value": 1.0, "pass": True}
    assert report["qa"] == {"value": 1.0, "pass": True, "misses": []}
    assert report["edges"] == {"precision": 1.0, "recall": 1.0}
    assert report["pass"] is True


def test_ground_truth_directory_is_not_scanned(tmp_path, out_dir, monkeypatch):
    write_tiny(tmp_path)
    seen = {}

    def spy(data):
        seen["files"] = sorted(data.extracted_entities)
        scripted_phase1c(data)

    monkeypatch.setattr(pipeline, "phase1c_lsp_resolution", spy)
    evaluate.evaluate_fixture("iryo-kanri-system", str(tmp_path), env_mode=False,
                              printer=lambda *a: None)
    assert seen["files"] == ["app.py", "shapes.py"]


@pytest.mark.lsp
def test_tiny_fixture_with_real_pyright(tmp_path, out_dir):
    write_tiny(tmp_path)
    report = evaluate.evaluate_fixture("iryo-kanri-system", str(tmp_path), env_mode=False)
    assert report["verdicts"] == {"correct": 3, "alternate": 0, "wrong": 0, "unanswered": 0}
    assert report["pass"] is True
