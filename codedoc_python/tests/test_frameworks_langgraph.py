"""Framework layer, LangGraph part (Phase 1.7): graphs, nodes, edges, state keys and access."""

import json

import pytest

from graph_generator.py_model import FRAMEWORK_NOT_LINKED, FrameworkFacts
from tests.framework_samples import FRAMEWORK_TREE, extract_sample, line_of, scan_sample

G = "mini_agent/graph.py"
STATE = "mini_agent/state.py"
SUB = "mini_agent/graph.py|build_sub_graph|g"
MAIN = "mini_agent/graph.py|build_main_graph|g"


@pytest.fixture
def facts(tmp_path, out_dir) -> FrameworkFacts:
    return extract_sample(scan_sample(tmp_path))


def _nodes(facts: FrameworkFacts, graph: str) -> dict:
    return {n.name: n for n in facts.nodes if n.graph == graph}


def _edges(facts: FrameworkFacts, graph: str, kind: str) -> list:
    return [e for e in facts.edges if e.graph == graph and e.kind == kind]


def _graph_of(facts: FrameworkFacts, relpath: str):
    [graph] = [g for g in facts.graphs if g.relpath == relpath]
    return graph


def test_graphs_holders_names_and_schemas(facts):
    assert {(g.holder, g.name, g.state_schema, g.schema) for g in facts.graphs
            if g.relpath == G} == {
        ("build_sub_graph", "build_sub_graph", "SubState", (STATE, "SubState")),
        ("build_main_graph", "main", "MainState", (STATE, "MainState"))}


def test_nodes_actions_kinds_and_invokes(facts):
    assert {(n.name, n.kind, n.action) for n in facts.nodes if n.graph == MAIN} == {
        ("classify", "function", (G, "classify")),
        ("brain", "function", (G, "build_main_graph.<locals>.brain")),
        ("fallback", "function", (G, "fallback")),
        ("compose", "function", (G, "build_main_graph.<locals>.compose")),
        ("__start__", "start", None),
        ("__end__", "end", None)}
    assert _nodes(facts, MAIN)["brain"].invokes == SUB
    assert _nodes(facts, SUB)["answer"].action == (G, "build_sub_graph.<locals>.answer")


def test_subgraph_node_paths_prefix_the_parent_node(facts):
    assert {n.path for n in facts.nodes if n.graph == SUB} == {
        "brain/retrieve", "brain/rank", "brain/answer", "brain/__start__", "brain/__end__"}
    assert all(n.path == n.name for n in facts.nodes if n.graph == MAIN)


def test_static_entry_and_finish_edges(facts):
    assert {(e.source, e.target) for e in _edges(facts, MAIN, "static")} == {
        ("__start__", "classify"), ("fallback", "compose"), ("compose", "__end__")}
    assert {(e.source, e.target) for e in _edges(facts, SUB, "static")} == {
        ("__start__", "retrieve"), ("retrieve", "rank"), ("answer", "__end__")}
    assert {e.branch for e in facts.edges if e.kind == "static"} == {""}


def test_conditional_edges_from_path_map_router_returns_and_lambda(facts):
    lam = f"build_main_graph.<locals>.<lambda@{line_of(FRAMEWORK_TREE[G], 'lambda s:')}>"
    assert {(e.source, e.target, e.branch, e.router)
            for e in _edges(facts, MAIN, "conditional")} == {
        ("classify", "brain", "plan", (G, "route_intent")),
        ("classify", "fallback", "other", (G, "route_intent")),
        ("brain", "fallback", "fallback", (G, lam)),
        ("brain", "compose", "compose", (G, lam))}
    after_rank = (G, "build_sub_graph.<locals>.after_rank")
    assert {(e.source, e.target, e.branch, e.router)
            for e in _edges(facts, SUB, "conditional")} == {
        ("rank", "answer", "answer", after_rank),
        ("rank", "__end__", "__end__", after_rank)}
    assert facts.stats["dynamic_router"] == 0


def test_state_keys_types_and_reducers(facts):
    main = {k.name: k for k in facts.state_keys if k.schema == (STATE, "MainState")}
    assert set(main) == {"user_message", "intent", "answer", "fallback_reason", "reply", "path"}
    assert (main["path"].reducer, main["path"].type) == (
        "operator.add", "Annotated[list, operator.add]")
    sub = [k for k in facts.state_keys if k.schema == (STATE, "SubState")]
    assert {k.name for k in sub} == {"query", "chunks", "answer", "fallback_reason"}
    assert {k.reducer for k in sub} == {""}


def test_state_reads_and_writes(facts):
    assert {(a.node, a.key, a.access) for a in facts.state_access
            if a.graph in (MAIN, SUB)} == {
        ("retrieve", "query", "read"), ("retrieve", "chunks", "write"),
        ("rank", "chunks", "read"), ("rank", "fallback_reason", "write"),
        ("rank", "chunks", "write"),
        ("answer", "chunks", "read"), ("answer", "answer", "write"),
        ("answer", "fallback_reason", "write"),
        ("classify", "user_message", "read"), ("classify", "intent", "write"),
        ("brain", "user_message", "read"), ("brain", "answer", "write"),
        ("brain", "fallback_reason", "write"),
        ("compose", "answer", "read"), ("compose", "reply", "write"),
        ("compose", "path", "write"),
        ("fallback", "answer", "write")}


def test_keyword_arguments_and_imported_action(facts):
    graph = _graph_of(facts, "mini_agent/kwargs_graph.py")
    assert graph.schema == (STATE, "MainState")
    assert _nodes(facts, graph.key)["only"].action == (G, "fallback")
    assert ("__start__", "only") in {(e.source, e.target)
                                     for e in _edges(facts, graph.key, "static")}


def test_dynamic_and_unknown_names_are_counted_not_edged(facts):
    graph = _graph_of(facts, "mini_agent/dynamic.py")
    assert _nodes(facts, graph.key)["x"].action is None
    assert (facts.stats["dynamic_action"], facts.stats["dynamic_node"],
            facts.stats["unknown_node"]) == (1, 1, 1)
    assert not [e for e in facts.edges if e.target == "missing"]


def test_files_without_a_langgraph_import_yield_nothing(facts):
    keyed = [*facts.nodes, *facts.edges, *facts.state_access]
    relpaths = ({g.relpath for g in facts.graphs}
                | {fact.graph.split("|", 1)[0] for fact in keyed}
                | {fact.relpath for fact in [*facts.routes, *facts.task_sites, *facts.resources]})
    assert "mini_agent/graph.py" in relpaths
    assert "mini_agent/fake_graph.py" not in relpaths


def test_framework_facts_json_roundtrip(facts):
    payload = facts.to_json()
    assert payload["version"] == 1
    assert [g["schema"] for g in payload["graphs"] if g["relpath"] == G] == [
        [STATE, "SubState"], [STATE, "MainState"]]
    assert FrameworkFacts.from_json(json.loads(json.dumps(payload))) == facts
    assert set(facts.stats) == set(FRAMEWORK_NOT_LINKED)
