"""Revision snapshots (`--revision`, py_model.snapshot_name) and `forget` (no GCP)."""

import json
import os
import re
import sys

import pytest

from graph_generator import __main__ as m
from graph_generator import config
from graph_generator.py_model import snapshot_name
from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC, forget_repo
from tests.conftest import SAMPLE_TREE, FakeSpannerDb, write_tree

SHA = "0123456789abcdef0123456789abcdef01234567"


def _run_cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["prog", *argv])
    m.main()


def _no_pipeline(monkeypatch):
    def _fail(*args, **kwargs):
        pytest.fail("a pipeline ran")
    monkeypatch.setattr(m, "run_graph_pipeline", _fail)
    monkeypatch.setattr(m, "run_docs_pipeline", _fail)


def test_snapshot_name_takes_the_first_12_chars():
    assert snapshot_name("web", "0123456789abcdef0123456789abcdef01234567") == "web@0123456789ab"


def test_snapshot_name_rejects_short_or_upper_case_sha(tmp_path, monkeypatch, capsys):
    for bad in (SHA[:12], SHA.upper(), SHA[:39] + "g", SHA + "0", SHA + "\n", ""):
        with pytest.raises(ValueError):
            snapshot_name("web", bad)
    # The CLI says why and stops before any phase or output.
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    _no_pipeline(monkeypatch)
    with pytest.raises(SystemExit) as ei:
        _run_cli(monkeypatch, "generate", "graph", str(tmp_path), "--revision", SHA.upper())
    assert ei.value.code == 1
    assert ("Error: --revision needs a full 40-character lower-case commit SHA"
            in capsys.readouterr().out)
    assert not (tmp_path / "out").exists()


def test_generate_graph_revision_names_the_snapshot_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(config, "PEER_REPOS", None)
    target = write_tree(tmp_path / "src", SAMPLE_TREE)
    seen = []
    monkeypatch.setattr(m, "run_graph_pipeline",
                        lambda data: seen.append((data.repo, config.OUTPUT_DIR)))
    _run_cli(monkeypatch, "generate", "graph", target, "--repo-name", "web", "--revision", SHA)
    [(repo, out)] = seen
    assert repo == "web@0123456789ab"
    assert out.endswith(os.path.join("repos", "web@0123456789ab"))
    assert os.path.isfile(os.path.join(out, "entities.json"))   # Phase 1.5 wrote there too


def test_revision_with_a_repos_manifest_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    _no_pipeline(monkeypatch)
    manifest = tmp_path / "repos.json"
    manifest.write_text(json.dumps([{"name": "web", "path": str(tmp_path)}]), encoding="utf-8")
    for command in (["generate", "graph"], ["analyze"]):
        with pytest.raises(SystemExit) as ei:
            _run_cli(monkeypatch, *command, "--repos", str(manifest), "--revision", SHA)
        assert ei.value.code == 1
        assert ("Error: --revision takes one target directory, not --repos"
                in capsys.readouterr().out)
    with pytest.raises(SystemExit) as ei:   # the wiki track has no snapshots
        _run_cli(monkeypatch, "generate", "wiki", str(tmp_path), "--revision", SHA)
    assert ei.value.code == 2


class _GraphDb(FakeSpannerDb):
    """Holds rows and answers forget's two query shapes from them: a node
    table's keys of one repo, and the edges with an end among @keys."""

    def __init__(self):
        super().__init__()
        self.nodes = {
            "Methods": [("m1", "web"), ("m2", "web"), ("m4", "web"), ("m3", "api")],
            "Files": [("f1", "web"), ("f2", "api")]}
        self.edges = {"MethodCalls": [
            ("e1", "m1", "m2"),    # inside web
            ("e2", "m3", "m1"),    # only the destination is in web
            ("e3", "m3", "m3"),    # api only: stays
            ("e4", "m2", "m3"),    # only the source is in web
            ("e5", "m1", "m4")]}   # ends in two key batches: found twice, deleted once
        self.queries: list[tuple[str, dict]] = []

    def sql_result(self, sql, params):
        self.queries.append((sql, params))
        table = re.search(r"\bFROM (\w+)", sql).group(1)
        if table in NODE_SPEC:
            return [[key] for key, repo in self.nodes.get(table, []) if repo == params["repo"]]
        keys = set(params["keys"])
        return [[eid] for eid, src, dst in self.edges.get(table, []) if src in keys or dst in keys]


def test_forget_deletes_edges_touching_the_repo_then_its_nodes(monkeypatch, capsys):
    monkeypatch.setattr(config, "SPANNER_BATCH_SIZE", 2)
    db, lines = _GraphDb(), []

    def _never(prompt):
        pytest.fail("asked although confirm=True")
    counts = forget_repo(db, "web", confirm=True, printer=lines.append, ask=_never)

    tables = [table for table, _keyset in db.deletes]
    first_node = next(i for i, table in enumerate(tables) if table in NODE_SPEC)
    assert all(table in EDGE_SPEC for table in tables[:first_node])
    assert all(table in NODE_SPEC for table in tables[first_node:])
    deleted: dict[str, list[str]] = {}
    for table, keyset in db.deletes:
        assert 0 < len(keyset.keys) <= 2                       # SPANNER_BATCH_SIZE keys a batch
        deleted.setdefault(table, []).extend(key for (key,) in keyset.keys)
    assert {table: sorted(keys) for table, keys in deleted.items()} == {
        "MethodCalls": ["e1", "e2", "e4", "e5"], "Methods": ["m1", "m2", "m4"], "Files": ["f1"]}
    assert set(counts) == set(NODE_SPEC) | set(EDGE_SPEC)
    assert {table: n for table, n in counts.items() if n} == {
        "MethodCalls": 4, "Methods": 3, "Files": 1}
    assert lines[-1] == "  Deleted 8 rows of repo 'web'."
    # Every statement comes from NODE_SPEC / EDGE_SPEC.
    sqls = [sql for sql, _params in db.queries]
    assert {re.search(r"FROM (\w+)", sql).group(1)
            for sql in sqls if sql.endswith("WHERE repo = @repo")} == set(NODE_SPEC)
    assert "SELECT method_id FROM Methods WHERE repo = @repo" in sqls
    assert ("SELECT edge_id FROM MethodCalls WHERE caller_method IN UNNEST(@keys) "
            "OR callee_method IN UNNEST(@keys)") in sqls
    assert all(0 < len(params["keys"]) <= 2 for _sql, params in db.queries if "keys" in params)

    # The CLI: `forget web --yes` deletes without asking.
    cli_db = _GraphDb()
    monkeypatch.setattr(m, "_get_spanner_db", lambda: cli_db)
    _run_cli(monkeypatch, "forget", "web", "--yes")
    assert {table for table, _keyset in cli_db.deletes} == {"MethodCalls", "Methods", "Files"}
    assert "Deleted 8 rows of repo 'web'." in capsys.readouterr().out


def test_forget_aborts_without_yes(monkeypatch, capsys):
    db, lines, prompts = _GraphDb(), [], []

    def _answer(text):
        def ask(prompt):
            prompts.append(prompt)
            return text
        return ask

    def _closed_stdin(prompt):
        raise EOFError

    for ask in (_answer("no"), _answer("YES"), _closed_stdin):
        assert forget_repo(db, "web", confirm=False, printer=lines.append, ask=ask) == {}
        assert db.deletes == [] and lines[-1] == "Aborted."
    assert prompts == ["Type 'yes' to delete these rows: "] * 2
    # A repository without rows has nothing to confirm.
    empty = forget_repo(db, "nobody", confirm=False, printer=lines.append, ask=_closed_stdin)
    assert set(empty) == set(NODE_SPEC) | set(EDGE_SPEC) and set(empty.values()) == {0}
    assert db.deletes == []

    # The CLI asks on stdin, and anything but "yes" exits 1.
    monkeypatch.setattr(m, "_get_spanner_db", lambda: db)
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    with pytest.raises(SystemExit) as ei:
        _run_cli(monkeypatch, "forget", "web")
    assert ei.value.code == 1 and db.deletes == []
    assert "Aborted." in capsys.readouterr().out
    # Only "yes" deletes.
    counts = forget_repo(db, "web", confirm=False, printer=lines.append, ask=_answer("yes"))
    assert counts["Files"] == 1 and db.deletes
