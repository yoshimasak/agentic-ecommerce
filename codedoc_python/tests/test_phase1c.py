"""pipeline.phase1c_lsp_resolution glue (Phase 1.6) with the heavy parts replaced."""

import hashlib
import json
import os

import pytest

from graph_generator import config, pipeline, py_envs, py_layout, py_provision, resolution
from graph_generator import treesitter_parser
from graph_generator.py_model import Dist, Discovery, Env, Layout, Unit
from graph_generator.resolution import StaleEntitiesError

from tests.resolution_fakes import one_unit_repo, write_tree

ARTIFACT = {"engine": {"mode": "no-env", "version": "1.1.414"},
            "stats": {"sites_total": 3, "by_status": {"resolved": 3}, "timeouts": 0}}


def make_data(tmp_path, provision=False):
    env = Env(prefix=str(tmp_path / "empty-env-3.12"), kind="empty", source="empty",
              python_version="3.12")
    units = [Unit(key="app", display_name="app", root="", managers=("uv",), import_roots=("",),
                  declared_deps=("pyyaml",)),
             Unit(key="tools", display_name="tools", root="tools", managers=("pip",),
                  import_roots=("tools",))]
    disc = Discovery(repo="demo", repo_root=str(tmp_path / "repo"), units=units,
                     unit_of_file={}, envs={"app": env, "tools": env}, python_version="3.12",
                     python_version_known=True, platform="Linux")
    data = pipeline.PipelineData(target_dir=str(tmp_path / "repo"))
    data.discovery = disc
    data.extracted_entities = {"a.py": {"sha256": "x"}}
    data.provision = provision
    return data


@pytest.fixture
def heavy(tmp_path, out_dir, monkeypatch):
    """Everything after the entity refresh is replaced: envs, layout, units.json, resolver."""
    calls = []
    layout = Layout(groups=[], providers={}, duplicates={})
    monkeypatch.setattr(config, "PY_LSP_COMMAND", "/opt/pyright-langserver --stdio")
    monkeypatch.setattr(config, "PY_LSP_INDEX_TIMEOUT", 300)
    monkeypatch.setattr(config, "PY_LSP_REQUEST_TIMEOUT", 15)
    monkeypatch.setattr(config, "PY_LSP_MAX_SESSIONS", 2)
    monkeypatch.setattr(py_envs, "typeshed_dir", lambda: "/ts")
    monkeypatch.setattr(py_envs, "read_dists", lambda env: calls.append(("read_dists", env.kind)) or [])
    monkeypatch.setattr(py_envs, "stdlib_modules", lambda version, typeshed=None: frozenset({"os"}))
    monkeypatch.setattr(py_envs, "stub_distributions",
                        lambda typeshed=None: {"types-pyyaml": frozenset({"yaml"})})

    def build_layout(disc, peers, out_dir, *, dists, stdlib, stub_names, skip_dirs):
        calls.append(("build_layout", out_dir, dists, stdlib, stub_names,
                      {k: e.prefix for k, e in disc.envs.items()}))
        return layout

    monkeypatch.setattr(py_layout, "build_layout", build_layout)
    monkeypatch.setattr(py_layout, "write_layout", lambda lay, disc, skip: calls.append(("write_layout",)))
    monkeypatch.setattr(py_layout, "units_json", lambda disc, lay, peers: {
        "version": 1, "units": [{"key": u.key, "name": "会計"} for u in disc.units]})

    def run(entities, disc, lay, peers, out_dir, cfg):
        calls.append(("run_resolution", out_dir, cfg, dict(entities)))
        return ARTIFACT

    monkeypatch.setattr(resolution, "run_resolution", run)
    return calls, layout


@pytest.fixture
def wired(heavy, monkeypatch):
    """heavy, plus a recorded no-op entity refresh."""
    calls, layout = heavy

    def refresh(data, identities=False):
        calls.append(("refresh", identities))
        return []

    monkeypatch.setattr(pipeline, "_refresh_entities", refresh)
    return calls, layout


def test_phase1c_builds_the_layout_writes_units_json_and_stores_the_artifact(tmp_path, out_dir,
                                                                             wired, capsys):
    calls, layout = wired
    data = make_data(tmp_path)
    pipeline.phase1c_lsp_resolution(data)
    assert [c[0] for c in calls] == ["refresh", "read_dists", "build_layout", "write_layout",
                                     "run_resolution"]
    assert calls[0] == ("refresh", False)
    build = calls[2]
    assert build[1] == out_dir and build[2] == {str(tmp_path / "empty-env-3.12"): []}
    assert build[3] == frozenset({"os"}) and build[4] == frozenset({"yaml"})
    cfg = calls[4][2]
    assert (cfg.command, cfg.index_timeout, cfg.request_timeout, cfg.max_sessions) == (
        ["/opt/pyright-langserver", "--stdio"], 300.0, 15.0, 2)
    assert data.layout is layout and data.resolutions is ARTIFACT
    assert data.timings["phase1c_lsp_resolution"] >= 0
    with open(os.path.join(out_dir, "units.json"), "rb") as f:
        raw = f.read()
    assert raw.isascii() and json.loads(raw)["units"][0] == {"key": "app", "name": "会計"}
    assert "[Phase 1.6] Resolution (no-env, pyright 1.1.414): 3 sites" in capsys.readouterr().out


def test_provision_envs_runs_before_the_layout(tmp_path, out_dir, wired, monkeypatch):
    calls, _ = wired
    data = make_data(tmp_path, provision=True)
    provisioned = Env(prefix=os.path.join(out_dir, "envs", "app"), kind="provisioned",
                      source="provisioned", python_version="3.12")

    def provision_envs(disc, peers, out, **kw):
        calls.append(("provision_envs", peers, out, kw))
        disc.envs["app"] = provisioned
        return {"app": [{"requirement": "broken==1", "reason": "no wheel"}]}

    monkeypatch.setattr(py_provision, "provision_envs", provision_envs)
    pipeline.phase1c_lsp_resolution(data)
    assert [c[0] for c in calls][:3] == ["refresh", "provision_envs", "read_dists"]
    assert calls[1][1:] == (data.peers, out_dir, {"printer": pipeline._print})
    build = next(c for c in calls if c[0] == "build_layout")
    assert build[5] == {"app": provisioned.prefix, "tools": str(tmp_path / "empty-env-3.12")}
    assert sorted(build[2]) == sorted([provisioned.prefix, str(tmp_path / "empty-env-3.12")])


def test_envs_that_share_a_prefix_get_their_dists_merged(tmp_path, out_dir, wired, monkeypatch):
    calls, _ = wired
    data = make_data(tmp_path)
    empty = data.discovery.envs["app"]
    data.discovery.envs["tools"] = Env(prefix=empty.prefix, kind="pep582", source="pdm-python",
                                       python_version="3.12",
                                       extra_paths=("/repo/__pypackages__/3.12/lib",))

    def dist(name):
        return Dist(name=name, key=name, files=frozenset())

    found = {"empty": [dist("a")], "pep582": [dist("a"), dist("b")]}
    monkeypatch.setattr(py_envs, "read_dists", lambda env: found[env.kind])
    pipeline.phase1c_lsp_resolution(data)
    build = next(c for c in calls if c[0] == "build_layout")
    assert {prefix: [d.key for d in dists] for prefix, dists in build[2].items()} == {
        empty.prefix: ["a", "b"]}


def test_stale_entities_are_refreshed_once_then_resolved(tmp_path, out_dir, wired, monkeypatch):
    calls, _ = wired
    attempts = []

    def run(entities, disc, lay, peers, out_dir, cfg):
        attempts.append(1)
        if len(attempts) == 1:
            raise StaleEntitiesError(["a.py"])
        return ARTIFACT

    monkeypatch.setattr(resolution, "run_resolution", run)
    data = make_data(tmp_path)
    pipeline.phase1c_lsp_resolution(data)
    assert len(attempts) == 2
    assert [c for c in calls if c[0] == "refresh"] == [("refresh", False), ("refresh", False)]
    assert data.resolutions is ARTIFACT


def test_entities_still_stale_after_the_retry_refuse_to_run(tmp_path, out_dir, wired, monkeypatch):
    def run(entities, disc, lay, peers, out_dir, cfg):
        raise StaleEntitiesError(["a.py"])

    monkeypatch.setattr(resolution, "run_resolution", run)
    data = make_data(tmp_path)
    with pytest.raises(StaleEntitiesError):
        pipeline.phase1c_lsp_resolution(data)
    assert data.resolutions == {}


def test_a_missing_discovery_is_rebuilt_before_the_refresh(tmp_path, out_dir, wired, monkeypatch):
    calls, _ = wired
    data = make_data(tmp_path)
    disc, data.discovery = data.discovery, None

    def discover(d):
        calls.append(("discover",))
        d.discovery = disc

    monkeypatch.setattr(pipeline, "_discover", discover)
    pipeline.phase1c_lsp_resolution(data)
    assert [c[0] for c in calls][:2] == ["discover", "refresh"]
    assert calls[1] == ("refresh", True)
    assert data.discovery is disc


def scanned(tmp_path, files):
    """PipelineData after Phase 1 and the real phase1b: file list, hashes, discovery, entities."""
    root = os.path.realpath(write_tree(str(tmp_path / "repo"), files))
    rels = sorted(files)
    disc, _ = one_unit_repo(tmp_path, root, dict.fromkeys(rels))
    data = pipeline.PipelineData(target_dir=root)
    data.file_list = [os.path.join(root, rel) for rel in rels]
    data.file_hashes = {rel: pipeline.source_hash(path) for rel, path in zip(rels, data.file_list)}
    data.discovery = disc
    pipeline.phase1b_treesitter_entities(data)
    return data


FILES = {"app/a.py": "def a():\n    return 1\n",
         "app/b.py": "def b():\n    return 2\n",
         "app/c.py": "def c():\n    return 3\n"}


def test_refresh_re_extracts_changed_files_and_drops_deleted_ones(tmp_path, out_dir, heavy):
    calls, _ = heavy
    data = scanned(tmp_path, FILES)
    root = data.target_dir
    with open(os.path.join(root, "app/b.py"), "a", encoding="utf-8") as f:
        f.write("\n\ndef b2():\n    return b()\n")
    os.remove(os.path.join(root, "app/c.py"))
    write_tree(root, {"app/new.py": "def n():\n    return 0\n"})
    pipeline.phase1c_lsp_resolution(data)
    entities = next(c for c in calls if c[0] == "run_resolution")[3]
    assert sorted(entities) == ["app/a.py", "app/b.py"]
    with open(os.path.join(root, "app/b.py"), "rb") as f:
        assert entities["app/b.py"]["sha256"] == hashlib.sha256(f.read()).hexdigest()
    assert [m["qualname"] for m in entities["app/b.py"]["classes"][0]["members"]] == [
        "<module>", "b", "b2"]
    assert sorted(data.file_hashes) == ["app/a.py", "app/b.py"]
    assert data.file_list == [os.path.join(root, "app/a.py"), os.path.join(root, "app/b.py")]


def test_refresh_refuses_when_a_changed_file_cannot_be_re_extracted(tmp_path, out_dir, heavy,
                                                                    monkeypatch):
    calls, _ = heavy
    data = scanned(tmp_path, FILES)
    with open(os.path.join(data.target_dir, "app/b.py"), "a", encoding="utf-8") as f:
        f.write("x = 1\n")
    real = treesitter_parser.parse_entities

    def failing(relpath, content, **kwargs):
        if relpath == "app/b.py":
            raise RuntimeError("boom")
        return real(relpath, content, **kwargs)

    monkeypatch.setattr(treesitter_parser, "parse_entities", failing)
    with pytest.raises(StaleEntitiesError) as exc:
        pipeline.phase1c_lsp_resolution(data)
    assert exc.value.relpaths == ["app/b.py"]
    assert not any(c[0] == "run_resolution" for c in calls)


def test_a_file_that_never_had_entities_does_not_stop_phase_1_6(tmp_path, out_dir, heavy,
                                                                monkeypatch, capsys):
    calls, _ = heavy
    real = treesitter_parser.parse_entities

    def failing(relpath, content, **kwargs):
        if relpath == "app/c.py":
            raise RuntimeError("boom")
        return real(relpath, content, **kwargs)

    monkeypatch.setattr(treesitter_parser, "parse_entities", failing)
    data = scanned(tmp_path, FILES)
    assert sorted(data.extracted_entities) == ["app/a.py", "app/b.py"]
    pipeline.phase1c_lsp_resolution(data)
    entities = next(c for c in calls if c[0] == "run_resolution")[3]
    assert sorted(entities) == ["app/a.py", "app/b.py"]
    assert data.resolutions is ARTIFACT


def test_run_graph_pipeline_starts_with_phase1c(tmp_path, monkeypatch):
    order = []

    class Stop(Exception):
        pass

    def checkpoint(data):
        order.append("graph checkpoint")
        raise Stop

    monkeypatch.setattr(pipeline, "phase1c_lsp_resolution", lambda data: order.append("phase1c"))
    monkeypatch.setattr(pipeline, "phase1d_frameworks", lambda data: order.append("phase1d"))
    monkeypatch.setattr(pipeline, "_load_graph_checkpoint", checkpoint)
    with pytest.raises(Stop):
        pipeline.run_graph_pipeline(make_data(tmp_path))
    assert order == ["phase1c", "phase1d", "graph checkpoint"]
