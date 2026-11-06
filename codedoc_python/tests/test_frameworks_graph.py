"""The framework layer in the graph: Phase 1.7 writes frameworks.json and data.frameworks,
and Phases 8 and 9 turn its facts into 5 node tables and 9 edge tables (pure builders)."""
from __future__ import annotations

import json
import os

from graph_generator import __main__ as cli
from graph_generator import pipeline, py_frameworks, skill
from graph_generator.pipeline import (EDGE_COLUMNS, NODE_COLUMNS, _load_graph_checkpoint,
                                      _make_id, _save_graph_checkpoint, build_node_rows,
                                      derive_edge_rows)
from graph_generator.py_model import (HTTP_METHODS, LG_EDGE_KINDS, LG_NODE_KINDS, LG_NODE_ROLES,
                                      RESOURCE_APIS, RESOURCE_KINDS)
from tests.framework_samples import scan_sample

G = "mini_agent/graph.py"
SUB = "mini_agent/graph.py|build_sub_graph|g"
MAIN = "mini_agent/graph.py|build_main_graph|g"
FRAMEWORK_NODES = ("LgGraphs", "LgNodes", "LgStateKeys", "ApiRoutes", "Resources")
FRAMEWORK_EDGES = ("LgGraphHasNode", "LgEdges", "LgNodeRuns", "LgNodeInvokesGraph",
                   "LgNodeReadsKey", "LgNodeWritesKey", "RouteHandledBy", "MethodEnqueuesTo",
                   "MethodUsesResource")


def _phase17(tmp_path):
    """The sample after Phases 1, 1.5 and 1.7, run in the repo's output dir as the CLI does."""
    with cli._repo_output_dir("mini"):
        data = scan_sample(tmp_path)
        pipeline.phase1d_frameworks(data)
    return data


def _dicts(rows: dict, columns: dict, table: str) -> list[dict]:
    return [dict(zip(columns[table], row)) for row in rows[table]]


def _method(rel: str, qualname: str) -> str:
    return _make_id("method", "mini", rel, qualname)


def _node(graph: str, name: str) -> str:
    return _make_id("lg_node", "mini", graph, name)


def test_phase1d_writes_frameworks_json_and_sets_data(tmp_path, out_dir, capsys):
    data = _phase17(tmp_path)
    with open(os.path.join(out_dir, "repos", "mini", "frameworks.json"), encoding="utf-8") as f:
        written = json.load(f)
    assert written["version"] == 1 and written == data.frameworks
    assert sorted(g["relpath"] for g in data.frameworks["graphs"]) == [
        "mini_agent/dynamic.py", G, G, "mini_agent/kwargs_graph.py"]
    assert data.timings["phase1d_frameworks"] >= 0
    out = capsys.readouterr().out
    assert "[Phase 1.7] Framework layer: graphs=4 lg_nodes=" in out
    assert "not linked: {" in out and "'extraction_error'" not in out


def test_framework_node_rows_ids_and_columns(tmp_path, out_dir):
    data = _phase17(tmp_path)
    rows = build_node_rows(data)["rows"]

    graphs = {g["holder"]: g for g in _dicts(rows, NODE_COLUMNS, "LgGraphs")}
    assert graphs["build_main_graph"]["graph_id"] == _make_id(
        "lg_graph", "mini", G, "build_main_graph|g")
    assert (graphs["build_main_graph"]["name"], graphs["build_main_graph"]["state_schema"]) == (
        "main", "MainState")
    assert graphs["build_main_graph"]["file_id"] == _make_id("file", "mini", G, "")

    [retrieve] = [n for n in _dicts(rows, NODE_COLUMNS, "LgNodes") if n["path"] == "brain/retrieve"]
    assert retrieve["lg_node_id"] == _make_id(
        "lg_node", "mini", "mini_agent/graph.py|build_sub_graph|g", "retrieve")
    assert retrieve["kind"] == "function" and retrieve["name"] == "retrieve"
    assert retrieve["graph_id"] == _make_id("lg_graph", "mini", G, "build_sub_graph|g")

    [path_key] = [k for k in _dicts(rows, NODE_COLUMNS, "LgStateKeys")
                  if k["name"] == "path"]
    assert path_key["schema_class"] == "mini_agent.state.MainState"
    assert path_key["reducer"] == "operator.add"
    assert path_key["state_key_id"] == _make_id(
        "state_key", "mini", "mini_agent/state.py", "MainState.path")

    routes = {(r["method"], r["path"]): r for r in _dicts(rows, NODE_COLUMNS, "ApiRoutes")}
    complete = routes[("POST", "/internal/complete")]
    assert complete["distribution"] == "mini-agent" and complete["app"] == "create_app.internal"
    assert complete["route_id"] == _make_id(
        "api_route", "mini", "mini_agent/api.py", "create_app.internal:POST /internal/complete")

    resources = {(r["kind"], r["name"]): r for r in _dicts(rows, NODE_COLUMNS, "Resources")}
    messages = resources[("firestore_collection", "conversations/*/messages")]
    assert messages["resource_id"] == _make_id(
        "resource", "mini", "firestore_collection", "conversations/*/messages")
    assert len(resources) == len(rows["Resources"])         # one row per resource


def test_framework_edge_rows(tmp_path, out_dir):
    data = _phase17(tmp_path)
    edges = derive_edge_rows(data)["rows"]

    def pairs(table: str, *extra: str) -> set[tuple]:
        src, dst = EDGE_COLUMNS[table][1:3]
        return {(e[src], e[dst], *(e[c] for c in extra))
                for e in _dicts(edges, EDGE_COLUMNS, table)}

    runs = pairs("LgNodeRuns", "role")
    assert (_node(MAIN, "brain"), _method(G, "build_main_graph.<locals>.brain"), "action") in runs
    assert (_node(MAIN, "classify"), _method(G, "route_intent"), "router") in runs
    assert (_node(MAIN, "brain"), _make_id("lg_graph", "mini", G, "build_sub_graph|g")) in \
        pairs("LgNodeInvokesGraph")
    assert (_node(SUB, "rank"), _make_id("state_key", "mini", "mini_agent/state.py",
                                         "SubState.fallback_reason")) in pairs("LgNodeWritesKey")
    assert (_make_id("api_route", "mini", "mini_agent/api.py", "create_app.app:POST /v1/chat"),
            _method("mini_agent/api.py", "create_app.<locals>.chat")) in pairs("RouteHandledBy")
    assert (_method("mini_agent/tasks.py", "Enqueuer.enqueue"),
            _make_id("api_route", "mini", "mini_agent/worker.py", "create_worker.app:POST /invoke"),
            "inference") in pairs("MethodEnqueuesTo", "queue")
    assert (_method("mini_agent/store.py", "Store._turn"),
            _make_id("resource", "mini", "firestore_collection", "turns"),
            "collection") in pairs("MethodUsesResource", "api")

    plan = next(e for e in data.frameworks["edges"]
                if e["graph"] == MAIN and (e["source"], e["target"]) == ("classify", "brain"))
    data.frameworks["edges"].append({**plan, "branch": "again"})
    lg_edges = derive_edge_rows(data)["rows"]
    branches = [e["branch"] for e in _dicts(lg_edges, EDGE_COLUMNS, "LgEdges")
                if (e["source_node"], e["target_node"]) == (_node(MAIN, "classify"),
                                                           _node(MAIN, "brain"))]
    assert sorted(branches) == ["again", "plan"]


def test_framework_rows_empty_without_facts(tmp_path, out_dir):
    data = _phase17(tmp_path)
    nodes_with, edges_with = build_node_rows(data)["rows"], derive_edge_rows(data)["rows"]
    assert all(nodes_with[t] for t in FRAMEWORK_NODES) and all(edges_with[t] for t in
                                                                FRAMEWORK_EDGES)
    data.frameworks = {}
    nodes, edges = build_node_rows(data)["rows"], derive_edge_rows(data)["rows"]
    assert all(nodes[t] == [] for t in FRAMEWORK_NODES)
    assert all(edges[t] == [] for t in FRAMEWORK_EDGES)
    assert {t: r for t, r in nodes.items() if t not in FRAMEWORK_NODES} == \
        {t: r for t, r in nodes_with.items() if t not in FRAMEWORK_NODES}
    assert {t: r for t, r in edges.items() if t not in FRAMEWORK_EDGES} == \
        {t: r for t, r in edges_with.items() if t not in FRAMEWORK_EDGES}


def test_frameworks_change_restarts_from_phase8(tmp_path, out_dir, capsys):
    data = _phase17(tmp_path)
    _save_graph_checkpoint(data, "phase10")
    assert _load_graph_checkpoint(data) == "phase10"
    data.frameworks["routes"] = data.frameworks["routes"][1:]
    assert _load_graph_checkpoint(data) is None
    assert "rewriting nodes and edges from Phase 8" in capsys.readouterr().out


def test_phase1d_survives_an_extractor_error_in_one_file(tmp_path, out_dir, monkeypatch):
    real = py_frameworks._extract_file

    def failing(relpath, text, record):
        if relpath == "mini_agent/api.py":
            raise RuntimeError("boom")
        return real(relpath, text, record)

    monkeypatch.setattr(py_frameworks, "_extract_file", failing)
    data = _phase17(tmp_path)
    assert data.frameworks["stats"]["extraction_error"] == 1
    assert len(data.frameworks["graphs"]) == 4
    assert not any(r["relpath"] == "mini_agent/api.py" for r in data.frameworks["routes"])
    with open(os.path.join(out_dir, "repos", "mini", "error_log.txt"), encoding="utf-8") as f:
        assert "[Phase 1.7] mini_agent/api.py: RuntimeError: boom" in f.read()


def test_framework_values_follow_py_model():
    assert tuple(skill.VALUES["LgNodes.kind"]) == LG_NODE_KINDS
    assert tuple(skill.VALUES["LgEdges.kind"]) == LG_EDGE_KINDS
    assert tuple(skill.VALUES["LgNodeRuns.role"]) == LG_NODE_ROLES
    assert tuple(skill.VALUES["Resources.kind"]) == RESOURCE_KINDS
    assert tuple(skill.VALUES["MethodUsesResource.api"]) == RESOURCE_APIS
    assert tuple(skill.VALUES["ApiRoutes.method"]) == HTTP_METHODS
