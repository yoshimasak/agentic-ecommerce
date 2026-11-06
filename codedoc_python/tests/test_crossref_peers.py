"""Peers: build_peer, the per-repo peer list of the CLI (--repos, --peer,
PEER_REPOS) and the crossref command (spec §7.2, §7.3)."""

import json
import os
import types

import pytest

from graph_generator import __main__ as m
from graph_generator import config, crossref, py_units
from graph_generator.pipeline import PipelineData


def _project(root, name, deps=()):
    root.mkdir(parents=True)
    dep_list = ", ".join(f'"{d}"' for d in deps)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1"\ndependencies = [{dep_list}]\n'
        '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n',
        encoding="utf-8")
    pkg = root / "src" / name.replace("-", "_")
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    return root


def test_build_peer_discovers_units_from_files(tmp_path, monkeypatch):
    root = _project(tmp_path / "shared", "iryo-shared")
    bad = os.path.join(os.fsencode(str(root)), b"src", b"iryo_shared", b"caf\xe9.py")  # not UTF-8
    with open(bad, "wb") as f:
        f.write(b"x = 1\n")
    seen, discover = [], py_units.discover_units
    monkeypatch.setattr(py_units, "discover_units",
                        lambda repo_root, files, *a: seen.append(files) or discover(repo_root, files, *a))
    peer = crossref.build_peer("shared", str(root))
    assert (peer.name, peer.root) == ("shared", os.path.realpath(root))
    assert [u.key for u in peer.units] == ["iryo-shared"]
    assert seen == [["src/iryo_shared/__init__.py"]]  # Phase 1's file rules (01's scan_source_files)
    with pytest.raises(ValueError, match="directory not found"):
        crossref.build_peer("gone", str(tmp_path / "gone"))


def _args(**kw):
    base = {"target_dir": None, "repo_name": None, "repos": None, "peer": []}
    return types.SimpleNamespace(**{**base, **kw})


def _three_repos(tmp_path):
    roots = {name: _project(tmp_path / name, dist) for name, dist in
             (("shared", "iryo-shared"), ("web", "web"), ("api", "api"))}
    manifest = tmp_path / "repos.json"
    manifest.write_text(json.dumps([{"name": n, "path": str(p)} for n, p in roots.items()]),
                        encoding="utf-8")
    return roots, manifest


def _shape(peers):
    return [(p.name, p.root, [u.key for u in p.units]) for p in peers]


def test_repos_manifest_makes_every_repo_a_peer_of_the_others(tmp_path, monkeypatch):
    roots, manifest = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", None)
    peers = m._peers_for("web", str(roots["web"]), _args(repos=str(manifest)))
    assert _shape(peers) == [("shared", os.path.realpath(roots["shared"]), ["iryo-shared"]),
                             ("api", os.path.realpath(roots["api"]), ["api"])]


def test_peer_flags_then_peer_repos_with_units(tmp_path, monkeypatch):
    roots, _ = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", f"iryo-api={roots['api']}")
    peers = m._peers_for("web", str(roots["web"]),
                         _args(target_dir=str(roots["web"]), peer=[str(roots["shared"])]))
    assert _shape(peers) == [("shared", os.path.realpath(roots["shared"]), ["iryo-shared"]),
                             ("iryo-api", os.path.realpath(roots["api"]), ["api"])]


@pytest.mark.parametrize("flag", ["shared=/elsewhere", "web=/not/the/target", "/no/such/dir",
                                  "shared=", "other={shared}", "me={web}"])
def test_bad_peers_exit_with_an_error(tmp_path, monkeypatch, capsys, flag):
    roots, manifest = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", None)
    peer = [flag.format(**{k: str(v) for k, v in roots.items()})]
    with pytest.raises(SystemExit) as exc:
        m._peers_for("web", str(roots["web"]), _args(repos=str(manifest), peer=peer))
    assert exc.value.code == 1
    assert capsys.readouterr().out.startswith("Error:")


@pytest.mark.parametrize("flag", ["web={api}", "{web}", "other={web}"])
def test_the_repo_itself_is_never_its_own_peer(tmp_path, monkeypatch, capsys, flag):
    roots, _ = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", None)
    peer = [flag.format(**{k: str(v) for k, v in roots.items()})]
    with pytest.raises(SystemExit):
        m._peers_for("web", str(roots["web"]), _args(target_dir=str(roots["web"]), peer=peer))
    assert "the repo being ingested" in capsys.readouterr().out


def test_duplicate_manifest_names_exit(tmp_path, monkeypatch, capsys):
    roots, _ = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", None)
    manifest = tmp_path / "dup.json"
    manifest.write_text(json.dumps([{"name": "shared", "path": str(roots["shared"])},
                                    {"name": "shared", "path": str(roots["api"])},
                                    {"name": "web", "path": str(roots["web"])}]), encoding="utf-8")
    with pytest.raises(SystemExit):
        m._peers_for("web", str(roots["web"]), _args(repos=str(manifest)))
    assert "names two paths" in capsys.readouterr().out


def test_peer_reached_through_a_link_keeps_the_link_name(tmp_path, monkeypatch):
    roots, _ = _three_repos(tmp_path)
    monkeypatch.setattr(config, "PEER_REPOS", None)
    (tmp_path / "links").mkdir()
    os.symlink(roots["shared"], tmp_path / "links" / "shared-link")
    peers = m._peers_for("web", str(roots["web"]),
                         _args(peer=[str(tmp_path / "links" / "shared-link")]))
    assert _shape(peers) == [("shared-link", os.path.realpath(roots["shared"]), ["iryo-shared"])]


def _record_peers(seen):
    return lambda data: seen.setdefault(data.repo, [(p.name, [u.key for u in p.units])
                                                    for p in data.peers])


PER_REPO = {"shared": [("web", ["web"]), ("api", ["api"])],
            "web": [("shared", ["iryo-shared"]), ("api", ["api"])],
            "api": [("shared", ["iryo-shared"]), ("web", ["web"])]}


def test_cmd_analyze_sets_peers_per_repo(tmp_path, monkeypatch, out_dir):
    roots, manifest = _three_repos(tmp_path)
    monkeypatch.setattr(config, "GCP_PROJECT", "test-project")
    monkeypatch.setattr(config, "PEER_REPOS", None)

    async def fake_docs(target_dir, repo=""):
        return PipelineData(target_dir=target_dir, repo=repo)

    seen = {}
    monkeypatch.setattr(m, "run_docs_pipeline", fake_docs)
    monkeypatch.setattr(m, "run_graph_pipeline", _record_peers(seen))
    m.cmd_analyze(_args(repos=str(manifest)))
    assert seen == PER_REPO


def test_cmd_graph_sets_peers_per_repo(tmp_path, monkeypatch, out_dir):
    roots, manifest = _three_repos(tmp_path)
    monkeypatch.setattr(config, "GCP_PROJECT", "test-project")
    monkeypatch.setattr(config, "PEER_REPOS", None)
    for name in ("phase1_scan", "phase1b_treesitter_entities", "_load_summaries_from_disk"):
        monkeypatch.setattr(m, name, lambda data: None)
    seen = {}
    monkeypatch.setattr(m, "run_graph_pipeline", _record_peers(seen))
    m.cmd_graph(_args(repos=str(manifest)))
    assert seen == PER_REPO


def test_cmd_crossref_maps_dry_run_to_write_false(monkeypatch):
    seen = []
    monkeypatch.setattr(crossref, "run_crossref", lambda printer, write: seen.append(write))
    m.cmd_crossref(types.SimpleNamespace(dry_run=True))
    m.cmd_crossref(types.SimpleNamespace(dry_run=False))
    assert seen == [False, True]
