"""evaluate orchestration with fake pipeline phases: fresh eval dirs, pinned
settings, empty envs (no-env), provisioning and wheels (env), peers and crossref
(multi-repo), reports, run_evaluation and the CLI. No pyright, no network."""

import copy
import json
import os
import types

import pytest

from graph_generator import config, evaluate, pipeline, py_provision
from graph_generator.py_model import (ENTITIES_VERSION, RESOLUTIONS_VERSION, UNITS_VERSION,
                                      Discovery, Env, Peer, Unit)
from graph_generator.setup_spanner_graph import write_columns


def _row(table, **values):
    return [values.get(c, "") for c in write_columns(table)]


def _dump(name, doc):
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    with open(os.path.join(config.OUTPUT_DIR, name), "w", encoding="utf-8") as f:
        json.dump(doc, f)


def _unit(key, deps=()):
    return Unit(key=key, display_name=key, root="", managers=("uv",), import_roots=("src",),
                in_repo_deps=tuple(deps))


def fake_pipeline(monkeypatch, repos):
    """repos: name -> {"units", "entities", "files", "built", "derived"}; returns a call log."""
    log = []

    def scan(data):
        spec = repos[data.repo]
        log.append({"repo": data.repo, "out": config.OUTPUT_DIR,
                    "version": config.PY_LSP_PYTHON_VERSION, "platform": config.PY_LSP_PLATFORM,
                    "interpreter": config.PY_ENV_INTERPRETER, "units_manifest": config.PY_ENV_UNITS,
                    "peers": sorted(p.name for p in data.peers), "provision": data.provision})
        dev = Env(prefix="/dev/.venv", kind="venv", source="unit-venv", python_version="3.11")
        data.discovery = Discovery(repo=data.repo, repo_root=data.target_dir,
                                   units=list(spec["units"]), unit_of_file={},
                                   envs={u.key: dev for u in spec["units"]}, python_version="3.12",
                                   python_version_known=True, platform="Linux")

    def extract(data):
        data.extracted_entities = copy.deepcopy(repos[data.repo]["entities"])
        _dump("entities.json", {"version": ENTITIES_VERSION, "repo": data.repo,
                                "entities": data.extracted_entities})

    def resolve(data):
        log[-1]["envs"] = {k: (e.kind, e.prefix) for k, e in data.discovery.envs.items()}
        data.resolutions = {"version": RESOLUTIONS_VERSION, "repo": data.repo,
                            "engine": {"name": "pyright", "version": "1.1.414"}, "units": {},
                            "files": copy.deepcopy(repos[data.repo]["files"]), "stats": {}}
        _dump("resolutions.json", data.resolutions)
        _dump("units.json", {"version": UNITS_VERSION, "repo": data.repo, "units": []})

    monkeypatch.setattr(pipeline, "phase1_scan", scan)
    monkeypatch.setattr(pipeline, "phase1b_treesitter_entities", extract)
    monkeypatch.setattr(pipeline, "phase1c_lsp_resolution", resolve)
    monkeypatch.setattr(pipeline, "build_node_rows", lambda data: repos[data.repo]["built"])
    monkeypatch.setattr(pipeline, "derive_edge_rows", lambda data: repos[data.repo]["derived"])
    return log


def _member(qualname):
    return {"name": qualname.rsplit(".", 1)[-1], "qualname": qualname, "member_kind": "method"}


def _cls(qualname, members):
    return {"name": qualname, "qualname": qualname, "kind": "class", "bases": [],
            "members": [_member(m) for m in members]}


def _target(qualname, module, relpath, unit, repo=None):
    return {"unit": unit, "module": module, "qualname": qualname, "relpath": relpath, "line": 1,
            "kind": "method", "repo": repo}


def _rec(line, col, caller, status, target=None, external=None):
    return {"site": {"caller": caller, "kind": "call", "name": "x", "line": line, "col": col},
            "status": status, "via": "lsp", "target": target, "static_target": None,
            "external": external, "candidates": [], "syntactic_target": None, "reason": None}


def _case(cid, line, col, expect, file="app.py"):
    return {"id": cid, "category": cid.split("-")[0], "file": file, "snippet": "s", "token": "t",
            "occurrence": 1, "site_kind": "call", "line": line, "col": col, "why": "w",
            "entry": None, "expect": {"targets": [], "candidates": [], "static_target": None,
                                      "syntactic_target": None, "runtime_targets": [], **expect}}


def _tiny_repo():
    """app.py: main() calls shapes.make (line 3), print (line 4), c.area() (line 4)."""
    entities = {"shapes.py": {"module": "shapes", "unit": "tiny", "classes": [
        _cls("<module>", ["<module>", "make"]), _cls("Circle", ["Circle.area"])]},
        "app.py": {"module": "app", "unit": "tiny", "classes": [_cls("<module>", ["<module>", "main"])]}}
    files = {"app.py": {"sha256": "0", "imports": [], "bases": [], "calls": [
        _rec(3, 8, "app.main", "resolved", _target("make", "shapes", "shapes.py", "tiny")),
        _rec(4, 4, "app.main", "builtin", external={"dist": "stdlib", "evidence": "location",
                                                     "module": "builtins", "qualname": "print"}),
        _rec(4, 12, "app.main", "resolved", _target("Circle.area", "shapes", "shapes.py", "tiny"))]}}
    built = {"rows": {
        "Files": [_row("Files", file_id="F1", path="shapes.py"), _row("Files", file_id="F2", path="app.py")],
        "Classes": [_row("Classes", class_id="C1", fqcn="shapes.Circle", file_id="F1")],
        "Methods": [_row("Methods", method_id="M1", name="area", class_id="C1", file_id="F1",
                         fqmn="shapes.Circle.area", distribution="tiny"),
                    _row("Methods", method_id="M2", name="make", file_id="F1", fqmn="shapes.make",
                         distribution="tiny"),
                    _row("Methods", method_id="M3", name="main", file_id="F2", fqmn="app.main",
                         distribution="tiny")]}}
    derived = {"rows": {"MethodCalls": [_row("MethodCalls", caller_method="M3", callee_method="M2"),
                                        _row("MethodCalls", caller_method="M3", callee_method="M1")]}}
    return {"units": [_unit("tiny")], "entities": entities, "files": files, "built": built,
            "derived": derived}


def _write_fixture(root, fixture, manifest, qa=None):
    gt = root / "test_codes" / fixture / "ground_truth"
    gt.mkdir(parents=True)
    (gt / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if qa is not None:
        (gt / "qa_questions.json").write_text(json.dumps(qa), encoding="utf-8")
    for repo in manifest["repos"]:
        (root / "test_codes" / fixture / repo["dir"]).mkdir(parents=True, exist_ok=True)
    return root / "test_codes" / fixture


TINY = "shapes.py"
TINY_MANIFEST = {
    "version": 1, "fixture": "iryo-kanri-system", "python_version": "3.12", "platform": "Linux",
    "repos": [{"name": "tiny", "dir": "."}],
    "cases": [
        _case("HOF-001", 3, 8, {"status": "resolved", "targets": [
            {"fq": "shapes.make", "distribution": "tiny", "kind": "method", "file": TINY}]}),
        _case("CLS-001", 4, 4, {"status": "builtin"}),
        _case("TYP-001", 4, 12, {"status": "resolved", "targets": [
            {"fq": "shapes.Circle.area", "distribution": "tiny", "kind": "method", "file": TINY}]}),
    ],
    "decl_pins": [{"fq": "shapes.Circle", "kind": "class", "file": TINY},
                  {"fq": "shapes.Circle.area", "kind": "method", "file": TINY},
                  {"fq": "shapes.make", "kind": "method", "file": TINY}],
    "cross_repo_edges": [],
}
TINY_QA = {"version": 1, "fixture": "iryo-kanri-system", "language": "ja", "questions": [
    {"id": "Q1", "question": "main は何を呼ぶか", "check": {"type": "callees_of", "subject": "app.main"},
     "expected": ["shapes.make", "shapes.Circle.area"], "match": "exact_set"},
    {"id": "Q2", "question": "Circle はあるか", "check": {"type": "node_exists", "subject": "shapes.Circle"},
     "expected": ["exists"], "match": "equals"}]}


def fake_provisioning(monkeypatch):
    """Fake py_provision: envs, wheels and installs are recorded, nothing runs."""
    seen = {"installs": {}}

    def provision_envs(disc, peers, out_dir, **kw):
        seen["provision"] = (sorted(u.key for u in disc.units), sorted(p.name for p in peers),
                             out_dir)
        for u in disc.units:
            disc.envs[u.key] = Env(prefix=os.path.join(out_dir, "envs", u.key), kind="provisioned",
                                   source="provisioned", python_version="3.12")
        return {u.key: ([{"requirement": "nowheel==1", "reason": "no wheel"}]
                        if u.key == "tiny" else []) for u in disc.units}

    def build_fixture_wheels(fixture_dir, units, wheels_dir, **kw):
        seen.setdefault("wheels", []).append((fixture_dir, [u.key for u in units], wheels_dir))
        if any(u.key in seen.get("unbuildable", ()) for u in units):
            raise RuntimeError(f"uv build failed for unit {units[0].key}: no backend")
        return [os.path.join(wheels_dir, f"{u.key.replace('-', '_')}-0.1-py3-none-any.whl")
                for u in units]

    def install_wheels(env, wheels, **kw):
        seen["installs"][os.path.basename(env.prefix)] = [os.path.basename(w) for w in wheels]
        return []

    for name, fn in (("provision_envs", provision_envs),
                     ("build_fixture_wheels", build_fixture_wheels),
                     ("install_wheels", install_wheels)):
        monkeypatch.setattr(py_provision, name, fn)
    monkeypatch.setattr(evaluate.shutil, "which", lambda name: f"/usr/bin/{name}")
    return seen


PINNED = ("PY_LSP_PYTHON_VERSION", "PY_LSP_PLATFORM", "PY_ENV_INTERPRETER", "PY_ENV_UNITS",
          "PY_ENV_PROVISION", "PEER_REPOS")


def test_pinned_settings_pins_and_restores(monkeypatch):
    for name, value in zip(PINNED, ("3.9", "Windows", "/venv", "/units.json", True, "x=/x")):
        monkeypatch.setattr(config, name, value)
    skip = set(config.SKIP_DIRS)
    with evaluate.pinned_settings():
        assert tuple(getattr(config, n) for n in PINNED) == ("3.12", "Linux", None, None, False, None)
        assert config.SKIP_DIRS == skip | {"ground_truth"}
    assert tuple(getattr(config, n) for n in PINNED) == ("3.9", "Windows", "/venv", "/units.json",
                                                          True, "x=/x")
    assert config.SKIP_DIRS == skip


def test_ingest_no_env_switches_output_dir_and_uses_the_empty_env(tmp_path, out_dir, monkeypatch):
    repo = _tiny_repo()
    repo["built"]["method_id_map"] = {"app.py|main": "M3"}
    log = fake_pipeline(monkeypatch, {"tiny": repo})
    root, run_out = tmp_path / "tiny", tmp_path / "eval" / "repos" / "tiny"
    root.mkdir()
    run = evaluate._ingest("tiny", str(root), str(run_out), peers=[], env_mode=False)
    assert config.OUTPUT_DIR == out_dir
    assert (log[0]["out"], log[0]["peers"], log[0]["provision"]) == (str(run_out), [], False)
    kind, prefix = log[0]["envs"]["tiny"]
    assert kind == "empty" and prefix.startswith(str(run_out / "lsp"))
    meta = json.loads((run_out / "graph_meta.json").read_text(encoding="utf-8"))
    assert (meta["repo"], meta["target_dir"]) == ("tiny", str(root))
    assert run["data"].method_id_map == {"app.py|main": "M3"}
    assert run["built"] is repo["built"] and run["provision_failures"] == {}


def test_ingest_env_mode_provisions_units_and_installs_closure_wheels(tmp_path, out_dir,
                                                                      monkeypatch):
    repo = _tiny_repo()
    repo["units"] = [_unit("tiny", deps=("lib-core",)), _unit("lib-core")]
    log = fake_pipeline(monkeypatch, {"tiny": repo})
    seen = fake_provisioning(monkeypatch)
    root, run_out = tmp_path / "tiny", tmp_path / "eval" / "repos" / "tiny"
    root.mkdir()
    peer = Peer(name="shared", root=str(tmp_path / "shared"), units=(_unit("iryo-shared"),))
    out, env_root = [], tmp_path / "persist" / "tiny"
    run = evaluate._ingest("tiny", str(root), str(run_out), peers=[peer], env_mode=True,
                           env_root=str(env_root), printer=out.append)
    assert seen["provision"] == (["lib-core", "tiny"], ["shared"], str(env_root))
    assert seen["wheels"] == [(str(root), ["tiny"], str(root / "_wheels")),
                              (str(root), ["lib-core"], str(root / "_wheels"))]
    assert seen["installs"] == {"tiny": ["tiny-0.1-py3-none-any.whl", "lib_core-0.1-py3-none-any.whl"],
                                "lib-core": ["lib_core-0.1-py3-none-any.whl"]}
    assert log[0]["envs"] == {"tiny": ("provisioned", str(env_root / "envs" / "tiny")),
                              "lib-core": ("provisioned", str(env_root / "envs" / "lib-core"))}
    assert run["provision_failures"] == {"tiny": [{"requirement": "nowheel==1", "reason": "no wheel"}],
                                         "lib-core": []}
    assert ("  [evaluate] tiny/tiny: not installed: "
            "{'requirement': 'nowheel==1', 'reason': 'no wheel'}") in out


def test_ingest_env_mode_keeps_going_when_a_wheel_cannot_be_built(tmp_path, out_dir, monkeypatch):
    repo = _tiny_repo()
    repo["units"] = [_unit("tiny", deps=("lib-core",)), _unit("lib-core")]
    fake_pipeline(monkeypatch, {"tiny": repo})
    seen = fake_provisioning(monkeypatch)
    seen["unbuildable"] = {"lib-core"}
    root, run_out = tmp_path / "tiny", tmp_path / "eval" / "repos" / "tiny"
    root.mkdir()
    out = []
    run = evaluate._ingest("tiny", str(root), str(run_out), peers=[], env_mode=True,
                           env_root=str(tmp_path / "persist" / "tiny"), printer=out.append)
    assert seen["installs"] == {"tiny": ["tiny-0.1-py3-none-any.whl"], "lib-core": []}
    assert run["provision_failures"]["lib-core"] == [
        {"requirement": "wheel:lib-core", "reason": "uv build failed for unit lib-core: no backend"}]
    assert any("lib-core: not installed" in line for line in out)


def test_no_env_run_pins_settings_uses_empty_envs_and_passes_all_f1_gates(tmp_path, out_dir,
                                                                          monkeypatch):
    log = fake_pipeline(monkeypatch, {"tiny": _tiny_repo()})
    _write_fixture(tmp_path, "iryo-kanri-system", TINY_MANIFEST, TINY_QA)
    stale = os.path.join(out_dir, "eval_iryo-kanri-system", "stale.txt")
    os.makedirs(os.path.dirname(stale))
    open(stale, "w").close()
    monkeypatch.setattr(config, "PY_LSP_PYTHON_VERSION", "3.9")
    monkeypatch.setattr(config, "PY_ENV_INTERPRETER", "/some/venv")

    report = evaluate.evaluate_fixture("iryo-kanri-system", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None)

    assert not os.path.exists(stale)
    entry = log[0]
    assert entry["out"] == os.path.join(out_dir, "eval_iryo-kanri-system", "repos", "tiny")
    assert (entry["version"], entry["platform"], entry["interpreter"], entry["units_manifest"],
            entry["provision"]) == ("3.12", "Linux", None, None, False)
    assert config.PY_LSP_PYTHON_VERSION == "3.9" and config.PY_ENV_INTERPRETER == "/some/venv"
    kind, prefix = entry["envs"]["tiny"]
    assert kind == "empty" and prefix.startswith(entry["out"])
    assert os.path.isfile(os.path.join(entry["out"], "graph_meta.json"))
    assert report == {
        "fixture": "iryo-kanri-system", "mode": "no-env", "cases": 3,
        "verdicts": {"correct": 3, "alternate": 0, "wrong": 0, "unanswered": 0},
        "completeness": {"value": 3, "required": 3, "pass": True},
        "node_coverage": {"value": 1.0, "pass": True},
        "edge_rate": {"value": 1.0, "pass": True},
        "qa": {"value": 1.0, "pass": True, "misses": []},
        "cross_repo": None,
        "per_category": {"HOF": {"total": 1, "complete": 1, "sound": 1},
                         "CLS": {"total": 1, "complete": 1, "sound": 1},
                         "TYP": {"total": 1, "complete": 1, "sound": 1}},
        "edges": {"precision": 1.0, "recall": 1.0},
        "misses": [],
        "pass": True}


def test_wrong_answer_fails_the_zero_wrong_gate_and_is_printed(tmp_path, out_dir, monkeypatch):
    repo = _tiny_repo()
    repo["files"]["app.py"]["calls"][0]["target"] = _target("Circle.area", "shapes", "shapes.py", "tiny")
    fake_pipeline(monkeypatch, {"tiny": repo})
    _write_fixture(tmp_path, "py_layouts", {**TINY_MANIFEST, "fixture": "py_layouts"})
    report = evaluate.evaluate_fixture("py_layouts", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None)
    assert (report["node_coverage"], report["edge_rate"], report["qa"], report["cross_repo"]) == \
        (None, None, None, None)
    assert report["verdicts"]["wrong"] == 1 and report["pass"] is False
    assert report["completeness"] == {"value": 2, "required": 3, "pass": False}
    miss = report["misses"][0]
    assert (miss["id"], miss["verdict"]) == ("HOF-001", "wrong")
    assert miss["expected"]["targets"][0]["fq"] == "shapes.make"
    assert miss["got"]["records"][0]["target"] == {"fq": "shapes.Circle.area",
                                                   "distribution": "tiny", "kind": "method",
                                                   "file": "shapes.py"}
    out = []
    assert evaluate.print_report(report, printer=out.append) is False
    text = "\n".join(out)
    assert "WRONG HOF-001: expected resolved shapes.make@tiny; got resolved shapes.Circle.area@tiny" in text
    assert "[FAIL] Zero wrong" in text and "[FAIL] Completeness" in text and "RESULT: FAIL" in text
    assert "Node coverage" not in text


def test_print_report_lists_misses_unless_quiet(tmp_path, out_dir, monkeypatch):
    repo = _tiny_repo()
    repo["files"]["app.py"]["calls"][2]["status"] = "unresolved"
    repo["files"]["app.py"]["calls"][2]["target"] = None
    repo["files"]["app.py"]["calls"][2]["reason"] = "no-answer"
    del repo["derived"]["rows"]["MethodCalls"][1]
    fake_pipeline(monkeypatch, {"tiny": repo})
    _write_fixture(tmp_path, "iryo-kanri-system", TINY_MANIFEST, TINY_QA)
    report = evaluate.evaluate_fixture("iryo-kanri-system", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None)
    assert report["verdicts"]["unanswered"] == 1 and report["pass"] is False
    assert report["qa"] == {"value": 0.5, "pass": False, "misses": [
        {"id": "Q1", "question": "main は何を呼ぶか", "actual": "shapes.make"}]}
    loud, quiet = [], []
    evaluate.print_report(report, printer=loud.append)
    evaluate.print_report(report, printer=quiet.append, quiet_misses=True)
    assert any("TYP-001" in line and "unresolved (no-answer)" in line for line in loud)
    assert any(line.startswith("  QA miss Q1") for line in loud)
    assert not any("TYP-001" in line or "QA miss" in line for line in quiet)
    assert any("[FAIL] QA" in line for line in quiet)


def test_env_mode_uses_its_own_eval_dir_and_kept_envs(tmp_path, out_dir, monkeypatch):
    log = fake_pipeline(monkeypatch, {"tiny": _tiny_repo()})
    fake_provisioning(monkeypatch)
    _write_fixture(tmp_path, "py_layouts", {**TINY_MANIFEST, "fixture": "py_layouts"})
    report = evaluate.evaluate_fixture("py_layouts", str(tmp_path), env_mode=True,
                                       printer=lambda *a: None)
    assert log[0]["out"] == os.path.join(out_dir, "eval_py_layouts_env", "repos", "tiny")
    assert log[0]["envs"]["tiny"] == (
        "provisioned", os.path.join(out_dir, "eval_envs", "py_layouts", "tiny", "envs", "tiny"))
    assert (report["mode"], report["pass"]) == ("env", True)
    assert report["provision_failures"] == {"tiny": {"tiny": [
        {"requirement": "nowheel==1", "reason": "no wheel"}]}}


def test_env_mode_without_uv_is_an_error_report(tmp_path, out_dir, monkeypatch):
    _write_fixture(tmp_path, "py_layouts", {**TINY_MANIFEST, "fixture": "py_layouts"})
    monkeypatch.setattr(evaluate.shutil, "which", lambda name: None)
    report = evaluate.evaluate_fixture("py_layouts", str(tmp_path), env_mode=True,
                                       printer=lambda *a: None)
    assert (report["pass"], report["mode"]) == (False, "env")
    assert report["error"].startswith("uv not found on PATH")


def _multi_repos():
    shared = {"units": [_unit("iryo-shared")],
              "entities": {"src/iryo_shared/money.py": {"module": "iryo_shared.money",
                                                        "unit": "iryo-shared", "classes": [
                  _cls("<module>", ["<module>"]), _cls("Price", ["Price.add"])]}},
              "files": {}, "built": {"rows": {}}, "derived": {"rows": {}}}
    peer = _target("Price.add", "iryo_shared.money", "src/iryo_shared/money.py", "iryo-shared",
                   repo="shared")
    web = {"units": [_unit("web")],
           "entities": {"src/web/app.py": {"module": "web.app", "unit": "web", "classes": [
               _cls("<module>", ["<module>", "main"])]}},
           "files": {"src/web/app.py": {"sha256": "0", "imports": [], "bases": [], "calls": [
               _rec(5, 6, "web.app.main", "external", peer,
                    external={"dist": "iryo-shared", "evidence": "location",
                              "module": "iryo_shared.money", "qualname": "Price.add"})]}},
           "built": {"rows": {}}, "derived": {"rows": {}}}
    return {"shared": shared, "web": web}


MULTI_MANIFEST = {
    "version": 1, "fixture": "multi_repo", "python_version": "3.12", "platform": "Linux",
    "repos": [{"name": "shared", "dir": "shared"}, {"name": "web", "dir": "web"}],
    "cases": [_case("XRP-001", 5, 6, {
        "status": "external", "external": {"dist": "iryo-shared"},
        "targets": [{"fq": "iryo_shared.money.Price.add", "distribution": "iryo-shared",
                     "kind": "method", "file": "shared/src/iryo_shared/money.py"}]},
        file="web/src/web/app.py")],
    "decl_pins": [],
    "cross_repo_edges": [{"table": "CrossRepoCalls", "kind": None,
                          "source": "web:src/web/app.py:main",
                          "target": "shared:src/iryo_shared/money.py:Price.add"}],
}


def test_multi_repo_ingests_with_peers_and_checks_the_exact_edge_set(tmp_path, out_dir, monkeypatch):
    log = fake_pipeline(monkeypatch, _multi_repos())
    fixture_dir = _write_fixture(tmp_path, "multi_repo", MULTI_MANIFEST)
    for name, project in (("shared", "iryo-shared"), ("web", "web")):
        (fixture_dir / name / "pyproject.toml").write_text(
            f'[project]\nname = "{project}"\nversion = "0.1"\n', encoding="utf-8")
    report = evaluate.evaluate_fixture("multi_repo", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None)
    assert {e["repo"]: e["peers"] for e in log} == {"shared": ["web"], "web": ["shared"]}
    assert report["verdicts"]["correct"] == 1
    assert report["cross_repo"] == {"expected": 1, "actual": 1, "missing": [], "extra": [],
                                    "pass": True}
    assert report["node_coverage"] is None and report["pass"] is True


def test_multi_repo_missing_edge_fails_and_lists_it(tmp_path, out_dir, monkeypatch):
    repos = _multi_repos()
    repos["web"]["files"]["src/web/app.py"]["calls"][0]["target"]["qualname"] = "Price.gone"
    fake_pipeline(monkeypatch, repos)
    _write_fixture(tmp_path, "multi_repo", MULTI_MANIFEST)
    report = evaluate.evaluate_fixture("multi_repo", str(tmp_path), env_mode=False,
                                       printer=lambda *a: None, dump_edges=True)
    assert report["cross_repo"]["pass"] is False and report["pass"] is False
    assert report["cross_repo"]["missing"] == [
        "CrossRepoCalls[None] web:src/web/app.py:main -> shared:src/iryo_shared/money.py:Price.add"]
    dumped = json.loads(open(report["edges_path"], encoding="utf-8").read())
    assert dumped["crossref"]["drops"][0]["reason"] == "node missing"
    out = []
    evaluate.print_report(report, printer=out.append)
    assert any(line.startswith("  missing cross-repo edge:") for line in out)


def test_missing_manifest_is_an_error_report(tmp_path, out_dir):
    report = evaluate.evaluate_fixture("py_layouts", str(tmp_path), env_mode=True,
                                       printer=lambda *a: None)
    assert report["error"].startswith("manifest.json not found") and report["mode"] == "env"
    assert report["pass"] is False
    out = []
    assert evaluate.print_report(report, printer=out.append) is False
    assert out[0].startswith("  ERROR [py_layouts, env]")
    assert out[1] == ("  HINT:  uv run --python 3.12 python test_codes/_gt/generate_manifest.py"
                      " test_codes/py_layouts")


def test_run_evaluation_is_false_when_any_fixture_fails(tmp_path, out_dir, monkeypatch):
    fake_pipeline(monkeypatch, {"tiny": _tiny_repo()})
    _write_fixture(tmp_path, "iryo-kanri-system", TINY_MANIFEST, TINY_QA)
    out = []
    assert evaluate.run_evaluation(["iryo-kanri-system"], str(tmp_path), printer=out.append,
                                   quiet_misses=True) is True
    assert evaluate.run_evaluation(["iryo-kanri-system", "py_layouts"], str(tmp_path),
                                   printer=out.append) is False
    assert sum("RESULT: PASS" in line for line in out) == 2


@pytest.mark.parametrize("argv,fixtures,env_mode,ok,code", [
    (["evaluate"], list(evaluate.FIXTURES), False, True, 0),
    (["evaluate", "--fixture", "multi_repo", "--env", "--dump-edges", "--quiet-misses"],
     ["multi_repo"], True, False, 1),
])
def test_cli_evaluate(monkeypatch, argv, fixtures, env_mode, ok, code):
    from graph_generator import __main__ as m
    seen = {}

    def fake_run(fx, repo_root, *, env_mode=False, printer=print, dump_edges=False,
                 quiet_misses=False):
        seen.update(fixtures=fx, env_mode=env_mode, dump=dump_edges, quiet=quiet_misses,
                    root=repo_root)
        return ok

    monkeypatch.setattr(evaluate, "run_evaluation", fake_run)
    monkeypatch.setattr("sys.argv", ["prog", *argv])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == code
    assert (seen["fixtures"], seen["env_mode"]) == (fixtures, env_mode)
    assert seen["dump"] == ("--dump-edges" in argv) and seen["quiet"] == ("--quiet-misses" in argv)
    assert os.path.isdir(os.path.join(seen["root"], "graph_generator"))
