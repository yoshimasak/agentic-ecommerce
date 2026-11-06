"""CLI (master C7): parsing, peers, provisioning, pickle guard, commands (no GCP)."""

import inspect
import json
import os
import pickle
import sys
import types

import pytest

from graph_generator import __main__ as m
from graph_generator import config, pipeline
from graph_generator.pipeline import PipelineData, source_hash
from tests.conftest import SAMPLE_TREE, FakeSpannerDb, write_tree


def _args(**kw):
    return types.SimpleNamespace(**kw)


def _run_main(monkeypatch, argv, command):
    seen = {}
    monkeypatch.setattr(m, command, lambda args: seen.setdefault("args", args))
    monkeypatch.setattr(sys, "argv", ["prog", *argv])
    m.main()
    return seen["args"]


def test_analyze_parses_peers_and_provision(monkeypatch):
    args = _run_main(monkeypatch, ["analyze", "/src/web", "--repo-name", "web",
                                   "--peer", "shared=/src/shared", "--peer", "/src/api",
                                   "--provision-env"], "cmd_analyze")
    assert args.target_dir == "/src/web" and args.repo_name == "web"
    assert args.peer == ["shared=/src/shared", "/src/api"] and args.provision_env is True


def test_generate_graph_has_resolution_flags_and_wiki_does_not(monkeypatch):
    args = _run_main(monkeypatch, ["generate", "graph", "/src/web", "--peer", "/p"], "cmd_graph")
    assert args.peer == ["/p"] and args.provision_env is False
    monkeypatch.setattr(sys, "argv", ["prog", "generate", "wiki", "/src/web", "--peer", "/p"])
    with pytest.raises(SystemExit) as ei:
        m.main()
    assert ei.value.code == 2


def test_evaluate_choices_and_env_flag(monkeypatch):
    args = _run_main(monkeypatch, ["evaluate", "--fixture", "py_layouts", "--env"], "cmd_evaluate")
    assert args.fixture == "py_layouts" and args.env is True
    assert args.dump_edges is False and args.quiet_misses is False
    monkeypatch.setattr(sys, "argv", ["prog", "evaluate", "--fixture", "php_plain"])
    with pytest.raises(SystemExit) as ei:
        m.main()
    assert ei.value.code == 2


def test_removed_commands_and_flags(monkeypatch):
    assert not hasattr(m, "cmd_run") and not hasattr(m, "cmd_upload_graph")
    assert not hasattr(pipeline, "run_pipeline")
    for argv in (["upload", "graph", "/x"], ["analyze", "/x", "--include-vendor"]):
        monkeypatch.setattr(sys, "argv", ["prog", *argv])
        with pytest.raises(SystemExit) as ei:
            m.main()
        assert ei.value.code == 2


def test_main_without_command_prints_help(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["prog"])
    with pytest.raises(SystemExit) as ei:
        m.main()
    assert ei.value.code == 1
    assert "Available commands" in capsys.readouterr().out


def _peer_dir(root, rel):
    """A peer repo directory with a minimal project file."""
    path = os.path.join(str(root), rel)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "pyproject.toml"), "w", encoding="utf-8") as f:
        f.write(f'[project]\nname = "{os.path.basename(path)}"\n')
    return os.path.realpath(path)


def _named(peers):
    return [(p.name, p.root) for p in peers]


@pytest.mark.parametrize("spec,name,rel", [
    ("shared={root}/x/shared", "shared", "x/shared"),
    ("{root}/web", "web", "web"),
    (" api = {root}/api ", "api", "api"),
    ("{root}/a=b/repo", "repo", "a=b/repo"),
    ("会計={root}/会計 repo", "会計", "会計 repo"),
])
def test_peer_spec_forms(tmp_path, monkeypatch, spec, name, rel):
    monkeypatch.setattr(config, "PEER_REPOS", None)
    root = _peer_dir(tmp_path, rel)
    peers = m._peers_for("web-app", str(tmp_path), _args(peer=[spec.format(root=tmp_path)]))
    assert _named(peers) == [(name, root)]


def test_peer_relative_path_is_resolved(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PEER_REPOS", None)
    root = _peer_dir(tmp_path, "libs/shared")
    monkeypatch.chdir(tmp_path)
    assert _named(m._peers_for("web", str(tmp_path), _args(peer=["libs/shared"]))) == [
        ("shared", root)]


def test_peers_from_flags_then_peer_repos(tmp_path, monkeypatch, capsys):
    shared, api = _peer_dir(tmp_path, "shared"), _peer_dir(tmp_path, "api")
    monkeypatch.setattr(config, "PEER_REPOS", f"iryo-api={api}")
    assert _named(m._peers_for("web", str(tmp_path), _args(peer=[shared]))) == [
        ("shared", shared), ("iryo-api", api)]
    monkeypatch.setattr(config, "PEER_REPOS", None)
    assert m._peers_for("web", str(tmp_path), _args()) == []
    monkeypatch.setattr(config, "PEER_REPOS", f"shared={api}")
    with pytest.raises(SystemExit) as ei:
        m._peers_for("web", str(tmp_path), _args(peer=[f"shared={shared}"]))
    assert ei.value.code == 1 and capsys.readouterr().out.startswith("Error:")
    monkeypatch.setattr(config, "PEER_REPOS", None)
    with pytest.raises(SystemExit) as ei:
        m._peers_for("web", str(tmp_path), _args(peer=["shared="]))  # not the cwd
    assert ei.value.code == 1 and capsys.readouterr().out.startswith("Error:")


@pytest.mark.parametrize("flag,env,expected", [
    (False, False, False), (True, False, True), (False, True, True)])
def test_provision_from_args(monkeypatch, flag, env, expected):
    monkeypatch.setattr(config, "PY_ENV_PROVISION", env)
    assert m._provision_from_args(_args(provision_env=flag)) is expected


def test_pickle_guard(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    target = tmp_path / "web"
    target.mkdir()
    path = m._pipeline_data_path()
    os.makedirs(os.path.dirname(path))

    saved = PipelineData(target_dir=str(target), repo="web", file_hashes={"a.py": "1"})
    m._save_pipeline_data(saved)
    loaded = m._load_pipeline_data(str(target), "web")
    assert loaded is not None and loaded.file_hashes == {"a.py": "1"}  # spec §2.6 rule 2

    assert m._load_pipeline_data(str(tmp_path / "api"), "web") is None   # other target
    assert m._load_pipeline_data(str(target), "api") is None             # other repo

    old = PipelineData(target_dir=str(target), repo="web")
    del old.peers, old.provision                                         # written by an older version
    with open(path, "wb") as f:
        pickle.dump(old, f)
    backfilled = m._load_pipeline_data(str(target), "web")
    assert backfilled.peers == [] and backfilled.provision is False

    with open(path, "wb") as f:
        pickle.dump({"not": "pipeline data"}, f)
    assert m._load_pipeline_data(str(target), "web") is None
    with open(path, "wb") as f:
        f.write(b"\x80\x04garbage")
    assert m._load_pipeline_data(str(target), "web") is None
    assert "Ignoring" in capsys.readouterr().out


def test_cmd_graph_rescans_with_peers_and_provision(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(config, "PEER_REPOS", None)
    target = write_tree(tmp_path / "web", SAMPLE_TREE)
    shared = _peer_dir(tmp_path, "shared")
    seen = []
    monkeypatch.setattr(m, "run_graph_pipeline", seen.append)
    m.cmd_graph(_args(target_dir=target, repo_name=None, repos=None,
                      peer=[f"shared={shared}"], provision_env=True))
    data = seen[0]
    assert data.repo == "web" and set(data.file_hashes) == set(SAMPLE_TREE)
    assert _named(data.peers) == [("shared", shared)]
    assert data.provision is True
    assert os.path.isfile(os.path.join(str(tmp_path / "out"), "repos", "web", "entities.json"))


def test_cmd_graph_refreshes_a_stale_pickle(tmp_path, monkeypatch):
    """Spec §2.6 rule 3: a pickle never skips Phases 1 and 1.5. The file list
    and hashes are rescanned and no stale entity record survives."""
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(config, "PEER_REPOS", None)
    target = write_tree(tmp_path / "web", SAMPLE_TREE)
    old = os.path.join(target, "old.py")
    stale = PipelineData(
        target_dir=target, repo="web", file_list=[old], file_hashes={"old.py": "0" * 64},
        extracted_entities={"iryo/billing/fee.py": {"sha256": "0" * 64, "module": "stale"},
                            "old.py": {"sha256": "0" * 64}})
    with m._repo_output_dir("web"):
        m._save_pipeline_data(stale)
    seen = []
    monkeypatch.setattr(m, "run_graph_pipeline", seen.append)
    m.cmd_graph(_args(target_dir=target, repo_name=None, repos=None, peer=[], provision_env=False))
    data = seen[0]
    fee = os.path.join(target, "iryo", "billing", "fee.py")
    assert sorted(data.file_hashes) == sorted(SAMPLE_TREE)
    assert data.file_hashes["iryo/billing/fee.py"] == source_hash(fee)
    assert fee in data.file_list and old not in data.file_list
    record = data.extracted_entities.get("iryo/billing/fee.py")
    assert record is None or record["sha256"] == data.file_hashes["iryo/billing/fee.py"]
    assert "old.py" not in data.extracted_entities


def test_cmd_graph_uses_matching_pickle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    target = write_tree(tmp_path / "web", SAMPLE_TREE)
    with m._repo_output_dir("web"):
        m._save_pipeline_data(PipelineData(target_dir=target, repo="web",
                                           file_summaries={"/x": "要約"}))
    seen = []
    monkeypatch.setattr(m, "run_graph_pipeline", seen.append)
    m.cmd_graph(_args(target_dir=target, repo_name=None, repos=None, peer=[], provision_env=False))
    assert seen[0].file_summaries.get("/x") == "要約"


def test_cmd_docs_and_analyze(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(config, "PEER_REPOS", None)
    (tmp_path / "web").mkdir()
    (tmp_path / "api").mkdir()
    manifest = tmp_path / "repos.json"
    manifest.write_text(json.dumps([{"name": "web", "path": str(tmp_path / "web")},
                                    str(tmp_path / "api")]), encoding="utf-8")

    async def fake_docs(target_dir, repo=""):
        return PipelineData(target_dir=target_dir, repo=repo, timings={"phase1_scan": 0.1})
    monkeypatch.setattr(m, "run_docs_pipeline", fake_docs)
    m.cmd_docs(_args(target_dir=None, repos=str(manifest), repo_name=None))
    for repo in ("web", "api"):
        assert os.path.isfile(os.path.join(str(tmp_path / "out"), "repos", repo,
                                           "pipeline_data.pkl"))
    graphs = []
    monkeypatch.setattr(m, "run_graph_pipeline", graphs.append)
    shared = _peer_dir(tmp_path, "shared")
    m.cmd_analyze(_args(target_dir=str(tmp_path / "web"), repos=None, repo_name="w",
                        peer=[shared], provision_env=False))
    assert graphs[0].repo == "w" and _named(graphs[0].peers) == [("shared", shared)]


def test_cmd_missing_target_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    with pytest.raises(SystemExit):
        m.cmd_docs(_args(target_dir=None, repos=None, repo_name=None))
    with pytest.raises(SystemExit):
        m.cmd_graph(_args(target_dir=str(tmp_path / "nope"), repos=None, repo_name=None,
                          peer=[], provision_env=False))


@pytest.mark.parametrize("fixture,ok,expected_fixtures,code", [
    ("all", True, ["iryo-kanri-system", "py_layouts", "multi_repo"], 0),
    ("multi_repo", False, ["multi_repo"], 1),
])
def test_cmd_evaluate_uses_contract_signature(monkeypatch, fixture, ok, expected_fixtures, code):
    calls = {}
    fake = types.ModuleType("graph_generator.evaluate")
    fake.FIXTURES = ("iryo-kanri-system", "py_layouts", "multi_repo")

    def run_evaluation(fixtures, repo_root, *, env_mode=False, printer=print,
                       dump_edges=False, quiet_misses=False):
        calls.update(fixtures=fixtures, repo_root=repo_root, env_mode=env_mode,
                     dump_edges=dump_edges, quiet_misses=quiet_misses)
        return ok
    fake.run_evaluation = run_evaluation
    monkeypatch.setitem(sys.modules, "graph_generator.evaluate", fake)
    with pytest.raises(SystemExit) as ei:
        m.cmd_evaluate(_args(fixture=fixture, env=True, dump_edges=False, quiet_misses=False))
    assert ei.value.code == code
    assert calls["fixtures"] == expected_fixtures and calls["env_mode"] is True
    assert calls["dump_edges"] is False and calls["quiet_misses"] is False
    assert os.path.isdir(os.path.join(calls["repo_root"], "graph_generator"))


def test_cmd_crossref_dry_run(monkeypatch):
    seen = {}
    fake = types.ModuleType("graph_generator.crossref")
    fake.run_crossref = lambda printer=print, write=True: seen.setdefault("write", write)
    monkeypatch.setitem(sys.modules, "graph_generator.crossref", fake)
    m.cmd_crossref(_args(dry_run=True))
    assert seen["write"] is False


def test_cmd_init_defaults_and_force(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "getcwd", lambda: str(tmp_path))
    monkeypatch.setattr(config, "GCP_PROJECT", None)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    m.cmd_init(_args(force=False))
    env = (tmp_path / ".env").read_text()
    assert f"SPANNER_DATABASE={config.SPANNER_DATABASE}" in env
    assert "# GOOGLE_CLOUD_PROJECT=" in env  # no project given: ADC / gcloud default
    m.cmd_init(_args(force=False))  # exists, no --force: unchanged
    monkeypatch.setattr("builtins.input", lambda *a: "myproj")
    m.cmd_init(_args(force=True))
    assert "GOOGLE_CLOUD_PROJECT=myproj" in (tmp_path / ".env").read_text()


def test_timing_report_banner_and_monotonic_clock(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    data = PipelineData(target_dir="/x", timings={"phase1_scan": 1.2,
                                                  "phase1c_lsp_resolution": 63.4})
    m._print_timing_report(data, 65.1)
    m._print_banner("Test", "/x")
    out = capsys.readouterr().out
    assert "TIMING REPORT" in out and "Phase 1.6: pyright Resolution" in out
    for module in (m, pipeline):
        assert "time.time()" not in inspect.getsource(module)


def test_cmd_setup_spanner_and_project_report(monkeypatch, capsys):
    import graph_generator.setup_spanner_graph as s
    calls = []
    for name in ("create_instance", "create_database", "verify"):
        monkeypatch.setattr(s, name, lambda *a, _n=name, **k: calls.append((_n, a[0])))
    monkeypatch.setattr(config, "GCP_PROJECT", None)
    m.cmd_setup_spanner(_args(instance=None, database=None, region=None, skip_instance=True))
    out = capsys.readouterr().out
    assert "Skipping instance creation" in out and "ADC / gcloud default" in out
    assert calls == [("create_database", None), ("verify", None)]
    monkeypatch.setattr(config, "GCP_PROJECT", "my-project")
    m._check_config()  # reports, never exits
    assert "Project:     my-project" in capsys.readouterr().out


def test_project_label_uses_the_adc_project_or_says_unresolved(monkeypatch):
    import google.auth
    monkeypatch.setattr(config, "GCP_PROJECT", None)
    assert m._project_label() == "ADC / gcloud default (unresolved)"  # lookup fails
    monkeypatch.setattr(google.auth, "default", lambda *a, **k: (object(), "adc-project"))
    assert m._project_label() == "adc-project (ADC / gcloud default)"
    monkeypatch.setattr(config, "GCP_PROJECT", "my-project")
    assert m._project_label() == "my-project"


def test_cmd_validate_with_fake_db(monkeypatch, capsys):
    db = FakeSpannerDb(sql_rows={
        "GROUP BY source_repo": [["web", "shared", 4]],
        "GROUP BY repo": [["web", 10], ["api", 7]],
        "COUNT(*)": [[3]],
    })
    monkeypatch.setattr(m, "_get_spanner_db", lambda: db)
    m.cmd_validate(_args())
    out = capsys.readouterr().out
    assert "GRAPH VALIDATION" in out and "Orphan checks" in out and "Project:" in out
    assert "web=10" in out and "api=7" in out and "web → shared" in out
