"""run_resolution orchestration against FakeSession (no pyright)."""

import hashlib
import json
import os

import pytest

from graph_generator import pipeline, py_envs, resolution
from graph_generator.lsp_client import LspConnectionError, LspTimeout
from graph_generator.py_model import STATUSES, Dist, Env, Peer, SiteRecord, Target, Unit, via_rule
from graph_generator.py_semantics import ClassRef
from graph_generator.resolution import (
    ResolutionConfig,
    StaleEntitiesError,
    resolutions_hash,
    run_resolution,
)

from tests.resolution_fakes import (
    FakeScript,
    add_site,
    decl_loc,
    empty_env,
    extract,
    fake_typeshed,
    module_loc,
    one_unit_repo,
    site_pos,
    write_tree,
)

UTIL = '''def helper(x):
    return x


class Base:
    def run(self):
        return helper(0)
'''

MAIN = '''from app.util import helper
from app import util


class Child(util.Base):
    def go(self):
        return helper(1)


def main():
    print(helper(2))
    missing()
'''


@pytest.fixture
def typeshed(tmp_path, monkeypatch):
    path = fake_typeshed(tmp_path)
    os.makedirs(os.path.join(path, "stubs"), exist_ok=True)
    monkeypatch.setattr(py_envs, "typeshed_dir", lambda: path)
    return path


def cfg(max_sessions=2):
    return ResolutionConfig(command=["unused"], index_timeout=5.0, request_timeout=1.0,
                            max_sessions=max_sessions)


def demo_repo(tmp_path):
    root = write_tree(str(tmp_path / "repo"), {"app/__init__.py": "", "app/util.py": UTIL,
                                              "app/main.py": MAIN})
    entities = extract(root, ["app/__init__.py", "app/main.py", "app/util.py"])
    return root, entities


def demo_answers(root, entities, typeshed):
    m = "app/main.py"
    print_loc = (os.path.join(typeshed, "stdlib", "builtins.pyi"), 1, 4, 1, 9)
    return {
        (m,) + site_pos(entities, m, "util", "import"): [module_loc(root, "app/util.py")],
        (m,) + site_pos(entities, m, "app", "import"): [module_loc(root, "app/__init__.py")],
        (m,) + site_pos(entities, m, "Base", "base"): [decl_loc(root, "app/util.py", "class", "Base")],
        (m,) + site_pos(entities, m, "helper", "call", 0): [decl_loc(root, "app/util.py", "def", "helper")],
        (m,) + site_pos(entities, m, "helper", "call", 1): [decl_loc(root, "app/util.py", "def", "helper")],
        (m,) + site_pos(entities, m, "print", "call"): [print_loc],
    }


def records(artifact, rel, bucket):
    return {(r["site"]["kind"], r["site"]["name"], r["site"]["line"]): r
            for r in artifact["files"][rel][bucket]}


def test_resolves_imports_bases_and_calls_and_writes_the_artifact(tmp_path, typeshed):
    root, entities = demo_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed))
    out = str(tmp_path / "out")
    artifact = run_resolution(entities, disc, layout, [], out, cfg(), session_factory=script.factory)

    calls = records(artifact, "app/main.py", "calls")
    helper_calls = [r for (kind, name, _), r in calls.items() if name == "helper"]
    assert [r["status"] for r in helper_calls] == ["resolved", "resolved"]
    assert {(r["target"]["relpath"], r["target"]["qualname"], r["via"]) for r in helper_calls} == {
        ("app/util.py", "helper", "lsp")}
    assert helper_calls[0]["site"]["caller"] in ("app.main.Child.go", "app.main.main")
    assert [r["status"] for (k, n, _), r in calls.items() if n == "print"] == ["builtin"]
    assert [r["status"] for (k, n, _), r in calls.items() if n == "missing"] != ["resolved"]
    bases = list(artifact["files"]["app/main.py"]["bases"])
    assert [(b["status"], b["target"]["qualname"], b["target"]["kind"]) for b in bases] == [
        ("resolved", "Base", "class")]
    imports = artifact["files"]["app/main.py"]["imports"]
    assert {i["target"]["relpath"] for i in imports} == {"app/util.py", "app/__init__.py"}

    assert artifact["version"] == 1 and artifact["repo"] == "demo"
    assert artifact["engine"]["name"] == "pyright" and artifact["engine"]["version"] == "1.1.414"
    assert artifact["engine"]["mode"] == "no-env"
    assert artifact["engine"]["python_version"] == {"value": "3.12", "known": True}
    assert artifact["engine"]["platform"] == "Linux" and artifact["engine"]["entities_version"] == 1
    assert artifact["engine"]["config_hash"].startswith("sha256:")
    assert artifact["units"] == {"app": {"group": "g1", "status": "ok"}}
    assert set(artifact["files"]) == set(entities)
    for rel, entry in artifact["files"].items():
        assert entry["sha256"] == entities[rel]["sha256"]
        assert set(entry) == {"sha256", "calls", "imports", "bases"}
    stats = artifact["stats"]
    assert set(stats) == {"by_status", "by_via", "by_reason", "external_by_distribution",
                          "sites_total", "elapsed_seconds", "timeouts"}
    flat = [r for f in artifact["files"].values() for b in ("calls", "imports", "bases") for r in f[b]]
    assert stats["sites_total"] == len(flat) == sum(stats["by_status"].values())
    assert set(stats["by_status"]) <= set(STATUSES)
    assert stats["elapsed_seconds"] >= 0 and stats["timeouts"] == 0
    for r in flat:
        assert SiteRecord.from_json(r).to_json() == r
        assert set(r["site"]) == {"caller", "kind", "name", "line", "col"}
    with open(os.path.join(out, "resolutions.json"), encoding="utf-8") as f:
        assert json.load(f) == artifact
    stable = {k: v for k, v in artifact.items() if k != "stats"}
    assert resolutions_hash(artifact) == hashlib.sha256(
        json.dumps(stable, sort_keys=True).encode()).hexdigest()


def test_every_base_is_resolved_before_any_import_or_call(tmp_path, typeshed):
    root, entities = demo_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed))
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    kinds = []
    for _, rel, line0, col0 in script.requests:
        site = next(s for c in entities[rel]["classes"] for m in c["members"] for s in m["sites"]
                    if s["line"] - 1 == line0 and s["col"] == col0)
        kinds.append(site["kind"])
    assert kinds.index("base") < min(i for i, k in enumerate(kinds) if k != "base")
    assert kinds.count("base") == 1


def test_class_model_gets_resolved_bases_and_metaclasses(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {
        "app/__init__.py": "",
        "app/util.py": UTIL,
        "app/kinds.py": "import abc\nfrom dataclasses import dataclass\nfrom app import util\n\n\n"
                        "class K(util.Base, Mystery):\n    pass\n\n\n"
                        "class M(metaclass=abc.ABCMeta):\n    pass\n\n\n"
                        "@dataclass\nclass D:\n    x: int = 0\n"})
    entities = extract(root, ["app/__init__.py", "app/kinds.py", "app/util.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    k = "app/kinds.py"
    meta = next(c for c in entities[k]["classes"] if c["qualname"] == "M")["metaclass"]
    abc_loc = (os.path.join(typeshed, "stdlib", "abc.pyi"), 0, 6, 0, 13)
    dataclass_loc = (os.path.join(typeshed, "stdlib", "dataclasses.pyi"), 0, 4, 0, 13)
    script = FakeScript(root=disc.repo_root, definitions={
        (k,) + site_pos(entities, k, "Base", "base"): [decl_loc(disc.repo_root, "app/util.py", "class", "Base")],
        (k, meta["line"] - 1, meta["col"]): [abc_loc],
        (k,) + site_pos(entities, k, "dataclass", "decorator"): [dataclass_loc]})
    seen = {}
    real = resolution.ClassModel

    class Recording(real):
        def __init__(self, decls, bases, metaclasses, class_decorators=None):
            seen["bases"], seen["metaclasses"] = bases, metaclasses
            seen["class_decorators"] = class_decorators
            super().__init__(decls, bases, metaclasses, class_decorators)

    monkeypatch.setattr(resolution, "ClassModel", Recording)
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    base_refs = seen["bases"][(k, "K")]
    assert (base_refs[0].in_repo, base_refs[0].qualname, base_refs[0].relpath) == (True, "Base", "app/util.py")
    assert (base_refs[1].in_repo, base_refs[1].qualname) == (False, "")
    meta_ref = seen["metaclasses"][(k, "M")]
    assert (meta_ref.in_repo, meta_ref.qualname) == (False, "abc.ABCMeta")
    assert seen["class_decorators"][(k, "D")] == ["dataclasses.dataclass"]
    assert seen["class_decorators"][(k, "K")] == []


def test_decorator_identities_reach_the_transparency_check(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {
        "app/__init__.py": "",
        "app/deco.py": "import functools\n\n\ndef logged(f):\n    return f\n\n\n@functools.cache\ndef cached():\n"
                       "    return 1\n\n\n@logged\ndef plain():\n    return 2\n\n\ndef use():\n    cached()\n    plain()\n"})
    entities = extract(root, ["app/__init__.py", "app/deco.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    d = "app/deco.py"
    r = disc.repo_root
    script = FakeScript(root=r, definitions={
        (d,) + site_pos(entities, d, "cache", "decorator"): [(os.path.join(typeshed, "stdlib", "functools.pyi"), 0, 4, 0, 9)],
        (d,) + site_pos(entities, d, "logged", "decorator"): [decl_loc(r, d, "def", "logged")],
        (d,) + site_pos(entities, d, "cached", "call"): [decl_loc(r, d, "def", "cached")],
        (d,) + site_pos(entities, d, "plain", "call"): [decl_loc(r, d, "def", "plain")]})
    seen = []

    def recording_transparent(decorators, relpath, decls, resolve_decorator):
        seen.append([resolve_decorator(dec) for dec in decorators])
        return True

    monkeypatch.setattr(resolution, "transparent", recording_transparent)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    flat = [x if isinstance(x, str) else (x.relpath, x.qualname) for ids in seen for x in ids]
    assert "functools.cache" in flat
    assert (d, "logged") in flat
    calls = records(artifact, d, "calls")
    assert {n: rec["status"] for (k, n, _), rec in calls.items() if k == "call"} == {
        "cached": "resolved", "plain": "resolved"}


def test_heaviest_group_first_and_session_limit(tmp_path, typeshed):
    files = {f"app/m{i}.py": f"def f{i}():\n    return {i}\n\n\ndef g{i}():\n    return f{i}()\n" for i in range(5)}
    root = write_tree(str(tmp_path / "repo"), {"app/__init__.py": "", **files})
    entities = extract(root, ["app/__init__.py"] + sorted(files))
    groups = [["app/m0.py"], ["app/m1.py", "app/m2.py", "app/m3.py"], ["app/__init__.py", "app/m4.py"]]
    disc, layout = one_unit_repo(tmp_path, root, entities, groups=groups)
    script = FakeScript(root=disc.repo_root)
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(max_sessions=1),
                   session_factory=script.factory)
    assert [g for g, *_ in script.requests[:1]] == ["g2"]
    assert script.max_live == 1
    order = [g for g, _ in script.opened]
    assert order.index("g2") < order.index("g3") < order.index("g1")
    assert script.starts == 3


def test_groups_that_fit_keep_their_session_across_waves(tmp_path, typeshed):
    root, entities = demo_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities,
                                 groups=[["app/main.py"], ["app/__init__.py", "app/util.py"]])
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed))
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(max_sessions=2),
                   session_factory=script.factory)
    assert script.starts == 2
    assert script.max_live == 2
    assert script.live == 0


def three_file_repo(tmp_path):
    files = {f"app/{c}.py": f"def f_{c}():\n    return 1\n\n\ndef g_{c}():\n    return f_{c}()\n" for c in "abcd"}
    root = write_tree(str(tmp_path / "repo"), files)
    entities = extract(root, sorted(files))
    return root, entities


def test_a_crash_restarts_once_and_continues_with_the_next_file(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): [decl_loc(r, f"app/{c}.py", "def", f"f_{c}")]
               for c in "abcd"}
    answers[("app/b.py",) + site_pos(entities, "app/b.py", "f_b")] = "crash"
    script = FakeScript(root=r, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    status = {rel: [c["status"] for c in f["calls"]] for rel, f in artifact["files"].items()}
    assert status["app/a.py"] == ["resolved"]
    assert status["app/c.py"] == ["resolved"] and status["app/d.py"] == ["resolved"]
    b = artifact["files"]["app/b.py"]["calls"][0]
    assert (b["status"], b["reason"]) == ("unresolved", "no-answer")
    assert artifact["units"]["app"]["status"] == "restarted"
    assert script.starts == 2
    assert "restarting once" in capsys.readouterr().out


def test_a_second_crash_switches_the_group_to_import_table_mode(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): "crash" for c in "bc"}
    answers[("app/a.py",) + site_pos(entities, "app/a.py", "f_a")] = [decl_loc(r, "app/a.py", "def", "f_a")]
    script = FakeScript(root=r, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    a = artifact["files"]["app/a.py"]["calls"][0]
    d = artifact["files"]["app/d.py"]["calls"][0]
    assert (a["status"], a["via"]) == ("resolved", "lsp")
    assert d["via"] in ("import-table", "none")
    assert artifact["units"]["app"]["status"] == "import-table"
    assert artifact["engine"]["mode"] == "import-table"
    assert script.starts == 2
    assert "import-table mode" in capsys.readouterr().out


def test_a_server_that_cannot_start_puts_every_site_in_import_table_mode(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root,
                        start_errors=[LspConnectionError("no such file"), LspConnectionError("again")])
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    flat = [r for f in artifact["files"].values() for b in ("calls", "imports", "bases") for r in f[b]]
    assert flat and all(r["via"] in ("import-table", "none") for r in flat)
    assert artifact["engine"]["mode"] == "import-table" and artifact["engine"]["version"] is None
    assert script.starts == 2


def test_a_start_timeout_in_the_parallel_wave_gets_one_serial_retry(tmp_path, typeshed):
    root, entities = demo_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities,
                                 groups=[["app/main.py"], ["app/__init__.py", "app/util.py"]])
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed),
                        start_errors=[LspTimeout("not ready")])
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(max_sessions=2),
                              session_factory=script.factory)
    helper = [c for c in artifact["files"]["app/main.py"]["calls"] if c["site"]["name"] == "helper"]
    assert [c["status"] for c in helper] == ["resolved", "resolved"]
    assert artifact["units"]["app"]["status"] == "ok"
    assert script.starts == 3


def test_a_failed_serial_retry_falls_back_to_import_table_mode(tmp_path, typeshed):
    root, entities = demo_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities,
                                 groups=[["app/main.py"], ["app/__init__.py", "app/util.py"]])
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed),
                        start_errors=[LspTimeout("not ready"), LspTimeout("still not ready")])
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(max_sessions=2),
                              session_factory=script.factory)
    assert {c["via"] for c in artifact["files"]["app/main.py"]["calls"]} <= {"import-table", "none"}
    assert artifact["units"]["app"]["status"] == "import-table"


def test_request_timeouts_become_unresolved_timeout_and_are_counted(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): "timeout" for c in "ab"}
    script = FakeScript(root=disc.repo_root, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    for c in "ab":
        rec = artifact["files"][f"app/{c}.py"]["calls"][0]
        assert (rec["status"], rec["reason"], rec["via"]) == ("unresolved", "timeout", "none")
    assert artifact["stats"]["timeouts"] == 2
    assert artifact["stats"]["by_reason"]["timeout"] == 2
    assert artifact["units"]["app"]["status"] == "ok"


def test_stale_entities_are_refused_before_any_session_starts(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    with open(os.path.join(root, "app/b.py"), "a", encoding="utf-8") as f:
        f.write("x = 1\n")
    os.remove(os.path.join(root, "app/c.py"))
    script = FakeScript(root=disc.repo_root)
    with pytest.raises(StaleEntitiesError) as exc:
        run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                       session_factory=script.factory)
    assert exc.value.relpaths == ["app/b.py", "app/c.py"]
    assert script.starts == 0
    assert not os.path.exists(tmp_path / "out" / "resolutions.json")


def test_a_file_edited_before_it_is_opened_is_stale(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): [decl_loc(r, f"app/{c}.py", "def", f"f_{c}")]
               for c in "abcd"}

    def edit(_starts):
        with open(os.path.join(root, "app/c.py"), "a", encoding="utf-8") as f:
            f.write("\n")

    script = FakeScript(root=r, definitions=answers, on_start=edit)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    c = artifact["files"]["app/c.py"]["calls"][0]
    assert (c["status"], c["via"], c["reason"]) == ("unresolved", "none", "stale")
    assert artifact["files"]["app/d.py"]["calls"][0]["status"] == "resolved"
    assert "app/c.py" not in {rel for _, rel in script.opened}
    out = capsys.readouterr().out
    assert out.count("changed during Phase 1.6") == 1 and "app/c.py" in out


def test_files_in_no_group_stay_unresolved_with_a_warning(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities, groups=[["app/a.py", "app/b.py", "app/c.py"]])
    script = FakeScript(root=disc.repo_root)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    d = artifact["files"]["app/d.py"]["calls"][0]
    assert (d["status"], d["reason"]) == ("unresolved", "no-answer")
    assert "belong to no session group" in capsys.readouterr().out


def test_engine_mode_is_env_when_a_group_uses_a_real_environment(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    venv = empty_env(tmp_path)
    env = Env(prefix=venv.prefix, kind="venv", source="unit-venv", python_version="3.12",
              site_packages=venv.site_packages)
    disc, layout = one_unit_repo(tmp_path, root, entities, env=env)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root).factory)
    assert artifact["engine"]["mode"] == "env"


def test_config_hash_follows_the_generated_pyright_configs(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    config_dir = layout.groups[0].config_dir
    os.makedirs(config_dir, exist_ok=True)
    hashes = []
    for content in ('{"pythonVersion": "3.12"}', '{"pythonVersion": "3.11"}'):
        with open(os.path.join(config_dir, "pyrightconfig.json"), "w", encoding="utf-8") as f:
            f.write(content)
        artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                                  session_factory=FakeScript(root=disc.repo_root).factory)
        hashes.append(artifact["engine"]["config_hash"])
    assert hashes[0] != hashes[1] and all(h.startswith("sha256:") for h in hashes)


def test_peer_targets_carry_the_peer_repo_relpath_and_qualname(tmp_path, typeshed):
    peer_root = write_tree(str(tmp_path / "peers" / "shared"), {
        "src/iryo_shared/__init__.py": "",
        "src/iryo_shared/core.py": "class Core:\n    pass\n\n\ndef make():\n    return Core()\n"})
    peer = Peer(name="shared", root=peer_root, units=(
        Unit(key="iryo-shared", display_name="iryo-shared", root="", managers=("uv",),
             import_roots=("src",)),))
    root = write_tree(str(tmp_path / "repo"), {
        "app/main.py": "from iryo_shared.core import make\n\n\ndef run():\n    return make()\n"})
    entities = extract(root, ["app/main.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    m = "app/main.py"
    script = FakeScript(root=disc.repo_root, definitions={
        (m,) + site_pos(entities, m, "make"): [decl_loc(peer_root, "src/iryo_shared/core.py", "def", "make")]})
    artifact = run_resolution(entities, disc, layout, [peer], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    rec = next(c for c in artifact["files"][m]["calls"] if c["site"]["name"] == "make")
    assert rec["status"] == "external"
    assert rec["target"] == {"unit": "iryo-shared", "module": "iryo_shared.core", "qualname": "make",
                             "relpath": "src/iryo_shared/core.py", "line": 5, "kind": "method",
                             "repo": "shared"}
    assert (rec["external"]["dist"], rec["external"]["module"], rec["external"]["qualname"]) == (
        "iryo-shared", "iryo_shared.core", "make")


def test_a_with_site_keeps_both_r7_records_and_gates_see_the_caller(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {"app/ctx.py": (
        "class S:\n    def __enter__(self):\n        return self\n\n"
        "    def __exit__(self, *a):\n        return None\n\n\n"
        "def go():\n    with S() as s:\n        return s\n")})
    entities = extract(root, ["app/ctx.py"])
    go = next(m for c in entities["app/ctx.py"]["classes"] for m in c["members"]
              if m["qualname"] == "go")
    go["sites"].append({"kind": "with", "name": "S", "line": 10, "col": 9, "end_col": 10,
                        "dotted": "S", "receiver": None, "receiver_pos": None, "operator": None,
                        "operands": [{"role": "context", "shape": "call", "text": "S()",
                                      "line": 10, "col": 9}],
                        "args_literal": [], "key_literal": None, "access": "load",
                        "block_id": None})
    disc, layout = one_unit_repo(tmp_path, root, entities)
    enter = Target(unit="app", module="app.ctx", qualname="S.__enter__", relpath="app/ctx.py", line=2)
    leave = Target(unit="app", module="app.ctx", qualname="S.__exit__", relpath="app/ctx.py", line=5)

    async def with_records(ctx, site):
        return [SiteRecord(site={}, status="resolved", via=via_rule("with"), target=t)
                for t in (enter, leave)]

    callers = []
    real_gates = resolution.apply_gates

    def gates(record, site, relpath, ctx):
        callers.append(record.site.get("caller"))
        return real_gates(record, site, relpath, ctx)

    monkeypatch.setattr(resolution, "apply_with", with_records)
    monkeypatch.setattr(resolution, "apply_gates", gates)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root).factory)
    withs = [r for r in artifact["files"]["app/ctx.py"]["calls"] if r["site"]["kind"] == "with"]
    assert [(r["status"], r["via"], r["target"]["qualname"]) for r in withs] == [
        ("resolved", "convention:with", "S.__enter__"), ("resolved", "convention:with", "S.__exit__")]
    assert {r["site"]["caller"] for r in withs} == {"app.ctx.go"}
    assert callers and all(callers)


PROPS = """class Registry:
    @property
    def full(self):
        return 1

    def __add__(self, other):
        return self

    def __getitem__(self, key):
        return key


def use(r, items):
    r + r
    r[0]
    r.full = 2
    return Registry.full


class Store:
    def __getitem__(self, key):
        return key

    def __setitem__(self, key, value):
        return None
"""


@pytest.mark.parametrize("kind, line, col, name, decl", [
    ("attribute_get", 17, 20, "full", "full"),
    ("attribute_set", 16, 6, "full", "full"),
    ("operator", 14, 6, "+", "__add__"),
    ("subscript", 15, 5, "[", "__getitem__"),
])
def test_rule_only_kinds_never_take_the_raw_answer(tmp_path, typeshed, monkeypatch, kind, line, col,
                                                   name, decl):
    async def no_rule(ctx, site, answers, hits):
        return None

    monkeypatch.setattr(resolution, "apply_rules", no_rule)
    root = write_tree(str(tmp_path / "repo"), {"app/props.py": PROPS})
    entities = extract(root, ["app/props.py"])
    add_site(entities, "app/props.py", "use", kind, name, line, col)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root, definitions={
        ("app/props.py", line - 1, col): [decl_loc(disc.repo_root, "app/props.py", "def", decl)]})
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    [rec] = [r for r in artifact["files"]["app/props.py"]["calls"] if r["site"]["kind"] == kind]
    assert (rec["status"], rec["via"], rec["reason"], rec["target"]) == (
        "unresolved", "none", "no-rule", None)
    assert ("g1", "app/props.py", line - 1, col) in script.requests


def test_a_rule_record_for_a_rule_only_kind_is_kept(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {"app/props.py": PROPS})
    entities = extract(root, ["app/props.py"])
    add_site(entities, "app/props.py", "use", "operator", "+", 14, 6, operator="+")
    disc, layout = one_unit_repo(tmp_path, root, entities)
    add = Target(unit="app", module="app.props", qualname="Registry.__add__",
                 relpath="app/props.py", line=6)

    async def rules(ctx, site, answers, hits):
        if site["kind"] == "operator":
            return SiteRecord(site={}, status="resolved", via=via_rule("dunder"), target=add)
        return None

    monkeypatch.setattr(resolution, "apply_rules", rules)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root).factory)
    [rec] = [r for r in artifact["files"]["app/props.py"]["calls"]
             if r["site"]["kind"] == "operator"]
    assert (rec["status"], rec["via"], rec["target"]["qualname"]) == (
        "resolved", "convention:dunder", "Registry.__add__")
    assert rec["site"]["caller"] == "app.props.use"


def test_a_with_site_naming_a_function_is_no_rule(tmp_path, typeshed, monkeypatch):
    async def nothing(ctx, site):
        return []

    async def no_rule(ctx, site, answers, hits):
        return None

    monkeypatch.setattr(resolution, "apply_with", nothing)
    monkeypatch.setattr(resolution, "apply_rules", no_rule)
    root = write_tree(str(tmp_path / "repo"), {"app/ctx.py": (
        "def opener():\n    return open('x')\n\n\n"
        "def go():\n    with opener() as f:\n        return f\n")})
    entities = extract(root, ["app/ctx.py"])
    add_site(entities, "app/ctx.py", "go", "with", "opener", 6, 4, operands=[
        {"role": "context", "shape": "call", "text": "opener()", "line": 6, "col": 9}])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root, definitions={
        ("app/ctx.py", 5, 4): [decl_loc(disc.repo_root, "app/ctx.py", "def", "opener")]})
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    [rec] = [r for r in artifact["files"]["app/ctx.py"]["calls"] if r["site"]["kind"] == "with"]
    assert (rec["status"], rec["via"], rec["reason"]) == ("unresolved", "none", "no-rule")


def test_receiver_union_check_runs_after_the_upgrade_and_before_the_gates(tmp_path, typeshed,
                                                                         monkeypatch):
    root, entities = demo_repo(tmp_path)
    util = next(m for c in entities["app/util.py"]["classes"] for m in c["members"]
                if m["qualname"] == "helper")
    util["is_abstract"] = True
    disc, layout = one_unit_repo(tmp_path, root, entities)
    script = FakeScript(root=disc.repo_root, definitions=demo_answers(disc.repo_root, entities, typeshed))
    order = []

    async def upgrade(ctx, site, record):
        order.append(("upgrade", site["name"]))
        return record

    async def union_check(ctx, site, record):
        order.append(("union", site["name"]))
        assert record.site["caller"]
        return record

    real_gates = resolution.apply_gates

    def gates(record, site, relpath, ctx):
        order.append(("gates", site["name"]))
        return real_gates(record, site, relpath, ctx)

    monkeypatch.setattr(resolution, "apply_upgrade", upgrade)
    monkeypatch.setattr(resolution, "receiver_union_check", union_check)
    monkeypatch.setattr(resolution, "apply_gates", gates)
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    helper = [step for step, name in order if name == "helper"]
    assert helper[:3] == ["upgrade", "union", "gates"]
    assert ("union", "Base") not in order
    assert order.count(("union", "print")) == 1


def test_a_union_of_two_peer_classes_is_ambiguous_without_a_target(tmp_path, typeshed):
    peer_root = write_tree(str(tmp_path / "peers" / "shared"), {
        "src/shared/__init__.py": "",
        "src/shared/a.py": "class PeerA:\n    def run(self):\n        return 1\n",
        "src/shared/b.py": "class PeerB:\n    def run(self):\n        return 2\n"})
    peer = Peer(name="shared", root=peer_root, units=(
        Unit(key="shared", display_name="shared", root="", managers=("uv",),
             import_roots=("src",)),))
    root = write_tree(str(tmp_path / "repo"), {"app/main.py": (
        "from shared.a import PeerA\nfrom shared.b import PeerB\n\n\n"
        "def go(x: PeerA | PeerB):\n    return x.run()\n")})
    entities = extract(root, ["app/main.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    m = "app/main.py"
    script = FakeScript(root=disc.repo_root, definitions={
        (m,) + site_pos(entities, m, "run"): [decl_loc(peer_root, "src/shared/a.py", "def", "run"),
                                              decl_loc(peer_root, "src/shared/b.py", "def", "run")]})
    artifact = run_resolution(entities, disc, layout, [peer], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    [rec] = [c for c in artifact["files"][m]["calls"] if c["site"]["name"] == "run"]
    assert (rec["status"], rec["reason"]) == ("ambiguous", "union")
    assert (rec["target"], rec["candidates"], rec["external"]) == (None, [], None)


def test_peer_files_come_from_the_phase1_scan_rules(tmp_path):
    peer_root = write_tree(str(tmp_path / "peers" / "shared"), {
        "src/shared/core.py": "def make():\n    return 1\n",
        "src/shared/build/gen.py": "def gen():\n    return 1\n",
        ".venv/lib/x.py": "def x():\n    return 1\n",
        "tools/py312/pyvenv.cfg": "home = /usr/bin\n",
        "tools/py312/lib/y.py": "def y():\n    return 1\n"})
    os.symlink(os.path.join(peer_root, "src/shared/core.py"),
               os.path.join(peer_root, "src/shared/alias.py"))
    peer = Peer(name="shared", root=os.path.join(str(tmp_path), "peers", ".", "shared"), units=(
        Unit(key="shared", display_name="shared", root="", managers=("uv",),
             import_roots=("src",)),))
    with open(os.path.join(os.fsencode(peer_root), b"src/shared/bad\xff.py"), "wb") as f:
        f.write(b"def bad():\n    return 1\n")
    found = resolution._peer_entities([peer])
    assert sorted(found) == [("shared", "src/shared/core.py")]
    record = found[("shared", "src/shared/core.py")]
    assert record["sha256"] == pipeline.source_hash(os.path.join(peer_root, "src/shared/core.py"))
    assert record["module"] == "shared.core"


def test_files_changed_during_the_run_make_their_records_stale(tmp_path, typeshed, capsys):
    root = write_tree(str(tmp_path / "repo"), {
        "app/a.py": "from app.b import helper\n\n\ndef run():\n    return helper()\n",
        "app/b.py": "def helper():\n    return 1\n\n\ndef twice():\n    return helper()\n",
        "app/c.py": "def own():\n    return 1\n\n\ndef use():\n    return own()\n"})
    entities = extract(root, ["app/a.py", "app/b.py", "app/c.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    helper = [decl_loc(r, "app/b.py", "def", "helper")]
    script = FakeScript(root=r, definitions={
        ("app/a.py",) + site_pos(entities, "app/a.py", "helper"): helper,
        ("app/b.py",) + site_pos(entities, "app/b.py", "helper"): helper,
        ("app/c.py",) + site_pos(entities, "app/c.py", "own"): [decl_loc(r, "app/c.py", "def", "own")]})

    def edit():
        with open(os.path.join(root, "app/b.py"), "a", encoding="utf-8") as f:
            f.write("# edited\n")

    script.on_stop = edit
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    status = {rel: [(c["status"], c["reason"]) for c in f["calls"]]
              for rel, f in artifact["files"].items()}
    assert status["app/a.py"] == [("unresolved", "stale")]
    assert status["app/b.py"] == [("unresolved", "stale")]
    assert status["app/c.py"] == [("resolved", None)]
    assert artifact["stats"]["by_reason"]["stale"] == 2
    assert capsys.readouterr().out.count("changed during Phase 1.6") == 1


def test_a_session_found_dead_counts_as_a_crash(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): [decl_loc(r, f"app/{c}.py", "def", f"f_{c}")]
               for c in "abcd"}
    answers[("app/a.py",) + site_pos(entities, "app/a.py", "f_a")] = "exit"
    script = FakeScript(root=r, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    assert artifact["units"]["app"]["status"] == "restarted"
    assert script.starts == 2 and script.live == 0
    assert [c["status"] for c in artifact["files"]["app/b.py"]["calls"]] == ["resolved"]
    assert "pyright failed (pyright exited); restarting once" in capsys.readouterr().out


def test_five_timeouts_in_a_row_restart_the_session(tmp_path, typeshed, capsys):
    calls = "".join(f"    f{i}()\n" for i in range(7))
    defs = "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(7))
    root = write_tree(str(tmp_path / "repo"), {"app/a.py": defs + "def main():\n" + calls,
                                              "app/b.py": "def g():\n    return 1\n\n\ndef h():\n    return g()\n"})
    entities = extract(root, ["app/a.py", "app/b.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {("app/a.py",) + site_pos(entities, "app/a.py", f"f{i}"): "timeout" for i in range(7)}
    answers[("app/b.py",) + site_pos(entities, "app/b.py", "g")] = [decl_loc(r, "app/b.py", "def", "g")]
    script = FakeScript(root=r, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    reasons = [c["reason"] for c in artifact["files"]["app/a.py"]["calls"]]
    assert reasons == ["timeout"] * 5 + ["no-answer"] * 2
    assert [c["status"] for c in artifact["files"]["app/b.py"]["calls"]] == ["resolved"]
    assert artifact["units"]["app"]["status"] == "restarted" and script.starts == 2
    assert "5 requests in a row timed out" in capsys.readouterr().out


def test_metaclass_answers_pass_the_gates(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {
        "app/kinds.py": "import abc\n\n\nclass M(metaclass=abc.ABCMeta):\n    pass\n"})
    entities = extract(root, ["app/kinds.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    k = "app/kinds.py"
    meta = entities[k]["classes"][1]["metaclass"]
    abc_loc = (os.path.join(typeshed, "stdlib", "abc.pyi"), 0, 6, 0, 13)
    script = FakeScript(root=disc.repo_root, definitions={(k, meta["line"] - 1, meta["col"]): [abc_loc]})
    gated = []

    def gates(record, site, relpath, ctx):
        gated.append((site["kind"], site["line"], site["col"], site["dotted"], record.site["caller"]))
        return SiteRecord(site=record.site, status="ambiguous", via=record.via,
                          reason="conditional-binding")

    seen = {}
    real = resolution.ClassModel

    class Recording(real):
        def __init__(self, decls, bases, metaclasses, class_decorators=None):
            seen["metaclasses"] = metaclasses
            super().__init__(decls, bases, metaclasses, class_decorators)

    monkeypatch.setattr(resolution, "apply_gates", gates)
    monkeypatch.setattr(resolution, "ClassModel", Recording)
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    assert ("base", meta["line"], meta["col"], "abc.ABCMeta", "app.kinds.<module>") in gated
    assert seen["metaclasses"][(k, "M")] == ClassRef(in_repo=False, qualname="")


def test_unknown_locations_warn_once_per_group(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities, groups=[["app/a.py", "app/b.py"],
                                                                   ["app/c.py", "app/d.py"]])
    elsewhere = str(tmp_path / "elsewhere" / "lib.py")
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"):
               [(elsewhere, 0, 4, 0, 7)] for c in "abcd"}
    script = FakeScript(root=disc.repo_root, definitions=answers)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    out = capsys.readouterr().out
    assert out.count("the environment looks wrong") == 2
    assert "group g1: pyright answered " + elsewhere in out
    assert {c["reason"] for f in artifact["files"].values() for c in f["calls"]} == {
        "unknown-location"}


BOM_SOURCE = "\ufeffdef first():\n    return 1\n\n\ndef second():\n    return first()\n"
CP932_SOURCE = ("# -*- coding: cp932 -*-\ndef 登録(x):\n    return x\n\n\n"
                "def 確認():\n    return 登録(1)\n")


def test_real_phase1b_records_pass_the_hash_check_for_bom_and_cp932_files(tmp_path, typeshed,
                                                                          out_dir):
    root = os.path.realpath(write_tree(str(tmp_path / "repo"), {
        "pkg/__init__.py": "", "pkg/bom.py": BOM_SOURCE.encode("utf-8"),
        "pkg/sjis.py": CP932_SOURCE.encode("cp932")}))
    rels = ["pkg/__init__.py", "pkg/bom.py", "pkg/sjis.py"]
    disc, layout = one_unit_repo(tmp_path, root, dict.fromkeys(rels))
    data = pipeline.PipelineData(target_dir=root)
    data.file_list = [os.path.join(root, rel) for rel in rels]
    data.file_hashes = {rel: pipeline.source_hash(os.path.join(root, rel)) for rel in rels}
    data.discovery = disc
    pipeline.phase1b_treesitter_entities(data)
    entities = data.extracted_entities
    with open(os.path.join(root, "pkg/sjis.py"), "rb") as f:
        assert entities["pkg/sjis.py"]["sha256"] == hashlib.sha256(f.read()).hexdigest()
    script = FakeScript(root=root, definitions={
        ("pkg/bom.py",) + site_pos(entities, "pkg/bom.py", "first"):
            [decl_loc(root, "pkg/bom.py", "def", "first")],
        ("pkg/sjis.py",) + site_pos(entities, "pkg/sjis.py", "登録"):
            [decl_loc(root, "pkg/sjis.py", "def", "登録")]})
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out2"), cfg(),
                              session_factory=script.factory)
    got = {rel: [(c["status"], (c["target"] or {}).get("qualname")) for c in f["calls"]]
           for rel, f in artifact["files"].items()}
    assert got["pkg/bom.py"] == [("resolved", "first")]
    assert got["pkg/sjis.py"] == [("resolved", "登録")]
    assert script.texts["pkg/bom.py"] == BOM_SOURCE[1:]
    assert script.texts["pkg/sjis.py"] == CP932_SOURCE


def test_each_group_classifies_and_gates_with_its_own_env_and_version(tmp_path, typeshed,
                                                                      monkeypatch):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities,
                                 groups=[["app/a.py", "app/b.py"], ["app/c.py", "app/d.py"]])
    first = layout.groups[0].env
    other = Env(prefix=str(tmp_path / "venv311"), kind="venv", source="unit-venv",
                python_version="3.11")
    layout.groups[1].env, layout.groups[1].python_version = other, "3.11"
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): [decl_loc(r, f"app/{c}.py", "def", f"f_{c}")]
               for c in "abcd"}
    read = []

    def read_dists(env):
        read.append(env.prefix)
        return [Dist(name=os.path.basename(env.prefix), key=os.path.basename(env.prefix),
                     files=frozenset())]

    monkeypatch.setattr(py_envs, "read_dists", read_dists)
    monkeypatch.setattr(py_envs, "stdlib_modules",
                        lambda version, typeshed=None: frozenset({"std" + version}))
    monkeypatch.setattr(py_envs, "base_stdlib_dirs", lambda env: (env.prefix + "/base",))
    seen = {}
    real_classify, real_gates = resolution.classify, resolution.apply_gates

    def classify(loc, ctx):
        seen[os.path.basename(loc[0])] = (ctx.env, ctx.dists, ctx.base_stdlib_dirs)
        return real_classify(loc, ctx)

    def gates(record, site, relpath, ctx):
        seen[relpath] = (ctx.version, ctx.stdlib)
        return real_gates(record, site, relpath, ctx)

    monkeypatch.setattr(resolution, "classify", classify)
    monkeypatch.setattr(resolution, "apply_gates", gates)
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=FakeScript(root=r, definitions=answers).factory)
    assert seen["a.py"] == (first, read_dists(first), (first.prefix + "/base",))
    assert seen["c.py"] == (other, read_dists(other), (other.prefix + "/base",))
    assert seen["app/a.py"] == ("3.12", frozenset({"std3.12"}))
    assert seen["app/c.py"] == ("3.11", frozenset({"std3.11"}))
    assert sorted(read[:2]) == sorted([first.prefix, other.prefix])


def test_an_error_reply_is_no_answer_and_still_passes_the_gates(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    entities["app/b.py"]["syntax_errors"] = [1]
    disc, layout = one_unit_repo(tmp_path, root, entities)
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): "error" for c in "ab"}
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root,
                                                         definitions=answers).factory)
    a = artifact["files"]["app/a.py"]["calls"][0]
    b = artifact["files"]["app/b.py"]["calls"][0]
    assert (a["status"], a["via"], a["reason"]) == ("unresolved", "none", "no-answer")
    assert (b["status"], b["reason"]) == ("unresolved", "syntax-error")
    assert artifact["units"]["app"]["status"] == "ok"


def test_a_peer_file_changed_during_the_run_makes_records_pointing_into_it_stale(
        tmp_path, typeshed, capsys):
    peer_root = write_tree(str(tmp_path / "peers" / "shared"), {
        "src/iryo_shared/__init__.py": "",
        "src/iryo_shared/core.py": "def make():\n    return 1\n"})
    peer = Peer(name="shared", root=peer_root, units=(
        Unit(key="iryo-shared", display_name="iryo-shared", root="", managers=("uv",),
             import_roots=("src",)),))
    root = write_tree(str(tmp_path / "repo"), {
        "app/main.py": "from iryo_shared.core import make\n\n\ndef run():\n    return make()\n"})
    entities = extract(root, ["app/main.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    m = "app/main.py"
    script = FakeScript(root=disc.repo_root, definitions={
        (m,) + site_pos(entities, m, "make"): [decl_loc(peer_root, "src/iryo_shared/core.py", "def", "make")]})

    def edit():
        with open(os.path.join(peer_root, "src/iryo_shared/core.py"), "a", encoding="utf-8") as f:
            f.write("# edited\n")

    script.on_stop = edit
    artifact = run_resolution(entities, disc, layout, [peer], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    [rec] = [c for c in artifact["files"][m]["calls"] if c["site"]["name"] == "make"]
    assert (rec["status"], rec["reason"], rec["target"]) == ("unresolved", "stale", None)
    assert "shared:src/iryo_shared/core.py" in capsys.readouterr().out


def test_another_pyright_version_is_reported(tmp_path, typeshed, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root,
                                                         version="1.1.411").factory)
    assert artifact["engine"]["version"] == "1.1.411"
    assert ("pyright 1.1.411 answered, but codedoc_python is verified with 1.1.414 only"
            in capsys.readouterr().out)


def test_every_metaclass_keyword_reaches_the_class_model(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {
        "app/kinds.py": "import abc\n\n\nclass M(metaclass=abc.ABCMeta):\n    pass\n\n\n"
                        "class N:\n    pass\n"})
    entities = extract(root, ["app/kinds.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    seen = {}
    real = resolution.ClassModel

    class Recording(real):
        def __init__(self, decls, bases, metaclasses, class_decorators=None):
            seen["metaclasses"] = metaclasses
            super().__init__(decls, bases, metaclasses, class_decorators)

    monkeypatch.setattr(resolution, "ClassModel", Recording)
    script = FakeScript(root=disc.repo_root,
                        start_errors=[LspConnectionError("no such file"), LspConnectionError("again")])
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    assert seen["metaclasses"] == {("app/kinds.py", "M"): ClassRef(in_repo=False, qualname="")}


def test_sites_of_a_changed_file_without_a_group_are_stale(tmp_path, typeshed):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities, groups=[["app/a.py", "app/b.py", "app/c.py"]])
    script = FakeScript(root=disc.repo_root)

    def edit():
        with open(os.path.join(root, "app/d.py"), "a", encoding="utf-8") as f:
            f.write("# edited\n")

    script.on_stop = edit
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    d = artifact["files"]["app/d.py"]["calls"][0]
    assert (d["status"], d["reason"]) == ("unresolved", "stale")


AUGMENTED = """class Box:
    def __getitem__(self, key):
        return key

    def __setitem__(self, key, value):
        return None


class Gauge:
    @property
    def size(self):
        return 1

    @size.setter
    def size(self, value):
        return None


def bump(b: Box, g: Gauge):
    b[0] += 1
    g.size += 1
"""


@pytest.mark.parametrize("kind, name, line, col, loads, stores", [
    ("subscript", "[", 20, 5, ("Box.__getitem__", 2), ("Box.__setitem__", 5)),
    ("attribute_get", "size", 21, 6, ("Gauge.size{get}", 11), ("Gauge.size{set}", 15)),
])
def test_an_augmented_site_writes_the_load_and_the_store(tmp_path, typeshed, monkeypatch, kind,
                                                         name, line, col, loads, stores):
    root = write_tree(str(tmp_path / "repo"), {"app/aug.py": AUGMENTED})
    entities = extract(root, ["app/aug.py"])
    add_site(entities, "app/aug.py", "bump", kind, name, line, col, access="augmented")
    disc, layout = one_unit_repo(tmp_path, root, entities)
    targets = [Target(unit="app", module="app.aug", qualname=q, relpath="app/aug.py", line=n)
               for q, n in (loads, stores)]
    asked = []

    async def r6_r8(ctx, site):
        asked.append((site["kind"], site.get("access")))
        return [SiteRecord(site={}, status="resolved", via=via_rule("dunder"), target=t)
                for t in targets]

    monkeypatch.setattr(resolution, "apply_with", r6_r8)
    monkeypatch.setattr(resolution._Shared, "decorated_ok", lambda self, target: True)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=disc.repo_root).factory)
    recs = [r for r in artifact["files"]["app/aug.py"]["calls"] if r["site"]["kind"] == kind]
    assert [(r["status"], r["target"]["qualname"]) for r in recs] == [
        ("resolved", loads[0]), ("resolved", stores[0])]
    assert {r["site"]["caller"] for r in recs} == {"app.aug.bump"}
    assert asked == [(kind, "augmented")]


def test_a_failing_lower_layer_costs_one_site_and_one_warning(tmp_path, typeshed, monkeypatch,
                                                              capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    r = disc.repo_root
    answers = {(f"app/{c}.py",) + site_pos(entities, f"app/{c}.py", f"f_{c}"): [decl_loc(r, f"app/{c}.py", "def", f"f_{c}")]
               for c in "abcd"}
    real = resolution.classify

    def classify(loc, ctx):
        if loc[0].endswith(("b.py", "c.py")):
            raise KeyError("boom")
        return real(loc, ctx)

    monkeypatch.setattr(resolution, "classify", classify)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=FakeScript(root=r, definitions=answers).factory)
    status = {rel: [(c["status"], c["reason"]) for c in f["calls"]]
              for rel, f in artifact["files"].items()}
    assert status["app/b.py"] == status["app/c.py"] == [("unresolved", "no-answer")]
    assert status["app/a.py"] == status["app/d.py"] == [("resolved", None)]
    assert artifact["units"]["app"]["status"] == "ok"
    out = capsys.readouterr().out
    line, col = site_pos(entities, "app/b.py", "f_b")
    assert out.count("KeyError") == 1
    assert f"group g1: KeyError: 'boom' at app/b.py:{line + 1}:{col}" in out


def test_import_table_mode_survives_a_failing_lookup(tmp_path, typeshed, monkeypatch, capsys):
    root, entities = three_file_repo(tmp_path)
    disc, layout = one_unit_repo(tmp_path, root, entities)
    real = resolution.ImportTable.resolve

    def resolve(self, relpath, member, site):
        if relpath == "app/b.py":
            raise ValueError("bad chain")
        return real(self, relpath, member, site)

    monkeypatch.setattr(resolution.ImportTable, "resolve", resolve)
    script = FakeScript(root=disc.repo_root,
                        start_errors=[LspConnectionError("no such file"), LspConnectionError("again")])
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                              session_factory=script.factory)
    b = artifact["files"]["app/b.py"]["calls"][0]
    assert (b["status"], b["via"], b["reason"]) == ("unresolved", "none", "no-answer")
    assert artifact["files"]["app/a.py"]["calls"][0]["via"] in ("import-table", "none")
    assert "ValueError: bad chain at app/b.py:" in capsys.readouterr().out


def test_rules_get_the_group_stdlib_and_the_raw_definition_count(tmp_path, typeshed, monkeypatch):
    root = write_tree(str(tmp_path / "repo"), {"app/m.py": (
        "class Registry:\n    pass\n\n\nclass Other:\n    pass\n\n\n"
        "def make():\n    return Registry()\n")})
    entities = extract(root, ["app/m.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    layout.groups[0].python_version = "3.11"
    r = disc.repo_root
    registry = decl_loc(r, "app/m.py", "class", "Registry")
    other = decl_loc(r, "app/m.py", "class", "Other")
    monkeypatch.setattr(py_envs, "stdlib_modules",
                        lambda version, typeshed=None: frozenset({"std" + version}))
    monkeypatch.setattr(resolution.ImportTable, "module_file",
                        lambda self, module, from_relpath: f"{module} seen from {from_relpath}")
    seen = []

    async def rules(ctx, site, answers, hits):
        seen.append((site["name"], ctx.stdlib, ctx.definition_count, len(answers),
                     ctx.module_file("pkg.mod", "app/m.py")))
        return None

    monkeypatch.setattr(resolution, "apply_rules", rules)
    script = FakeScript(root=r, definitions={
        ("app/m.py",) + site_pos(entities, "app/m.py", "Registry"): [registry, registry, other]})
    run_resolution(entities, disc, layout, [], str(tmp_path / "out"), cfg(),
                   session_factory=script.factory)
    assert seen == [("Registry", frozenset({"std3.11"}), 2, 2, "pkg.mod seen from app/m.py")]
