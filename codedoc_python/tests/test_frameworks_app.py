"""Framework layer, application part (Phase 1.7): FastAPI routes, Cloud Tasks targets and
external resources."""

import pytest

from graph_generator.py_model import FrameworkFacts
from tests.framework_samples import FRAMEWORK_TREE, extract_sample, scan_sample

API = "mini_agent/api.py"
WORKER = "mini_agent/worker.py"
STORE = "mini_agent/store.py"
CONFIG = "mini_agent/config.py"
INVOKE = "mini_agent/worker.py|create_worker.app:POST /invoke"
DYN_SEARCH = '''def engine(name: str) -> str:
    return f"projects/p/locations/global/collections/c/engines/{name}/servingConfigs/s"
'''
SEARCH_KINDS = ("search_serving_config", "search_engine", "search_data_store")


@pytest.fixture
def facts(tmp_path, out_dir) -> FrameworkFacts:
    return extract_sample(scan_sample(tmp_path))


def _routes(facts: FrameworkFacts, relpath: str) -> dict:
    return {(r.method, r.path): r for r in facts.routes if r.relpath == relpath}


def _site(facts: FrameworkFacts, caller: str):
    [site] = [s for s in facts.task_sites if s.caller == caller]
    return site


def _resources(facts: FrameworkFacts, relpath: str) -> list:
    return [(r.kind, r.name, r.caller, r.api) for r in facts.resources if r.relpath == relpath]


def _search(facts: FrameworkFacts) -> list:
    return sorted((r.kind, r.name, r.relpath, r.caller, r.api) for r in facts.resources
                  if r.kind in SEARCH_KINDS)


def test_fastapi_routes_methods_paths_and_handlers(facts):
    routes = {(r.method, r.path, r.handler[1]): r for r in facts.routes
              if r.relpath in (API, WORKER) and r.handler is not None}
    assert {("POST", "/v1/chat", "create_app.<locals>.chat"),
            ("GET", "/v1/turns/{request_id}", "create_app.<locals>.get_turn"),
            ("POST", "/invoke", "create_worker.<locals>.invoke")} <= set(routes)
    assert routes[("POST", "/v1/chat", "create_app.<locals>.chat")].app == "create_app.app"
    assert all(r.handler[0] == r.relpath for r in routes.values())


def test_fastapi_router_prefix_and_include_router(facts):
    route = _routes(facts, API)[("POST", "/internal/complete")]
    assert route.handler == (API, "create_app.<locals>.complete")
    assert route.app == "create_app.internal"


def test_fastapi_add_api_route_and_api_route_methods(facts):
    routes = _routes(facts, API)
    assert routes[("GET", "/health")].handler == (API, "health")
    ping = (API, "create_app.<locals>.ping")
    assert routes[("GET", "/ping")].handler == routes[("HEAD", "/ping")].handler == ping
    assert len([r for r in facts.routes if r.relpath == API]) == 6


def test_cloud_tasks_enqueue_targets_the_unique_route_with_queue(facts):
    site = _site(facts, "Enqueuer.enqueue")
    assert (site.relpath, site.http_method, site.url_path, site.queue) == (
        "mini_agent/tasks.py", "POST", "/invoke", "inference")
    assert site.route == INVOKE


def test_cloud_tasks_unmatched_target_counted(facts):
    site = _site(facts, "Enqueuer.enqueue_report")
    assert (site.url_path, site.route) == ("/reports", None)
    assert facts.stats["unmatched_task_target"] == 1


def test_cloud_tasks_ambiguous_route_not_linked(tmp_path, out_dir):
    worker2 = FRAMEWORK_TREE[WORKER].replace("create_worker", "create_worker2")
    tree = {**FRAMEWORK_TREE, "mini_agent/worker2.py": worker2}
    facts = extract_sample(scan_sample(tmp_path, tree))
    assert {r.key for r in facts.routes if (r.method, r.path) == ("POST", "/invoke")} == {
        INVOKE, "mini_agent/worker2.py|create_worker2.app:POST /invoke"}
    assert _site(facts, "Enqueuer.enqueue").route is None
    assert facts.stats["ambiguous_task_target"] == 1


def test_firestore_collection_paths_groups_and_dynamic(facts):
    assert sorted(_resources(facts, STORE)) == sorted([
        ("firestore_collection", "turns", "Store._turn", "collection"),
        ("firestore_collection", "conversations/*/messages", "Store._messages", "collection"),
        ("firestore_collection_group", "checkpoints", "Store.checkpoints", "collection_group"),
        ("firestore_collection", "ops", "Store.ops", "document"),
        ("firestore_collection", "conversations", "Store._conv", "collection"),
        ("firestore_collection", "*/*/events", "Store._events", "collection"),
        ("firestore_collection", "conversations/*/messages", "Store.latest", "collection")])
    assert facts.stats["dynamic_resource"] == 1


def test_langfuse_prompts_literal_and_module_constant(facts):
    assert {(r.kind, r.name, r.caller, r.api, r.relpath) for r in facts.resources
            if r.kind == "langfuse_prompt"} == {
        ("langfuse_prompt", "answer-prompt", "load_answer_prompt", "get_prompt",
         "mini_agent/prompts.py"),
        ("langfuse_prompt", "answer-prompt", "publish", "create_prompt", "mini_agent/prompts.py"),
        ("langfuse_prompt", "answer-prompt", "refresh", "get_prompt", "mini_agent/admin.py")}


def test_env_vars_via_alias_get_and_getenv(facts):
    assert {("env_var", "WORKER_URL", "load", "environ"),
            ("env_var", "TASKS_QUEUE", "load", "environ.get"),
            ("env_var", "SEARCH_SERVING_CONFIG", "load", "getenv")} <= set(
        _resources(facts, CONFIG))


def test_agent_search_literal_and_path_helper(tmp_path, out_dir):
    base = extract_sample(scan_sample(tmp_path / "base"))
    assert {
        ("search_serving_config", "projects/123/locations/global/collections/default_collection"
         "/engines/faq-search/servingConfigs/default_search", "<module>", "literal"),
        ("search_serving_config", "projects/*/locations/global/collections/default_collection"
         "/engines/faq-engine/servingConfigs/default_search", "<module>", "literal"),
        ("search_serving_config", "projects/123/locations/global/dataStores/faq-store"
         "/servingConfigs/default_config", "serving_config", "serving_config_path"),
        ("tasks_queue", "inference", "Enqueuer.__init__", "queue_path"),
    } <= {(r.kind, r.name, r.caller, r.api) for r in base.resources}
    tree = {**FRAMEWORK_TREE, "mini_agent/dyn_search.py": DYN_SEARCH}
    extended = extract_sample(scan_sample(tmp_path / "dyn", tree))
    assert _search(extended) == _search(base)
    assert extended.stats["dynamic_resource"] == base.stats["dynamic_resource"] + 1


def test_resources_need_the_sdk_import(tmp_path, out_dir):
    data = scan_sample(tmp_path)
    assert "tools/mini_tools/report.py" in data.extracted_entities
    relpaths = {r.relpath for r in extract_sample(data).resources}
    assert STORE in relpaths
    assert "tools/mini_tools/report.py" not in relpaths
