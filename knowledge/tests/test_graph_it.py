"""Facts about this repository's code, read from its snapshot in shop-graph.

The snapshot is `agentic-ecommerce@<sha12>` of KNOWLEDGE_SHA (default: main). Tables and columns
are codedoc's (NODE_SPEC / EDGE_SPEC): edge tables carry no `repo` or `file_id`, so every
query reaches them through their end nodes. Cymbal Store has no LangGraph graph, so the
framework-layer facts checked here are the FastAPI routes, the Cloud Tasks enqueue site and
the Firestore resources that the code names literally.
"""

import pytest
from google.cloud.spanner_v1 import param_types

from shop_knowledge.ids import snapshot_name

pytestmark = pytest.mark.integration

API_MAIN_PY = "shop/api/src/shop_api/main.py"
API_TASKS_PY = "shop/api/src/shop_api/tasks.py"
API_STORE_PY = "shop/api/src/shop_api/store.py"
WORKER_PAYMENT_PY = "shop/worker/src/shop_worker/payment.py"


@pytest.fixture
def snap(knowledge_sha):
    return snapshot_name("agentic-ecommerce", knowledge_sha)


def rows(db, sql, **params):
    """Every row of one query, as tuples; every parameter is a STRING."""
    with db.snapshot() as snapshot:
        result = snapshot.execute_sql(
            sql, params=params, param_types={name: param_types.STRING for name in params})
        return [tuple(row) for row in result]


def resources_used(db, snap, path):
    """(member qualname, resource kind, resource name) of the code in one file."""
    return set(rows(db, """
        SELECT m.qualname, r.kind, r.name
        FROM MethodUsesResource u
        JOIN Methods m ON m.method_id = u.method_id
        JOIN Files f ON f.file_id = m.file_id
        JOIN Resources r ON r.resource_id = u.resource_id
        WHERE m.repo = @snap AND f.path = @path""", snap=snap, path=path))


def test_no_langgraph_nodes_in_cymbal_store(graph_db, snap):
    """Cymbal Store は LangGraph を使わないので、スナップショットに LgNodes は無い。"""
    found = rows(graph_db, "SELECT COUNT(*) FROM LgNodes WHERE repo = @snap", snap=snap)
    assert found == [(0,)]


def test_routes_per_service(graph_db, snap):
    routes: dict[str, set] = {}
    for distribution, method, path in rows(
            graph_db, "SELECT distribution, method, path FROM ApiRoutes WHERE repo = @snap",
            snap=snap):
        routes.setdefault(distribution, set()).add((method, path))
    # 注文 API（shop-api）の主要ルートと、決済ワーカー（shop-worker）の配信先。
    assert {("POST", "/v1/cart/quote"), ("POST", "/v1/orders"),
            ("GET", "/v1/orders/{order_id}"), ("POST", "/internal/complete"),
            ("PUT", "/internal/faults"), ("GET", "/healthz")} <= routes["shop-api"]
    assert {("POST", "/invoke"), ("GET", "/healthz")} <= routes["shop-worker"]
    assert {("GET", "/"), ("GET", "/healthz"), ("POST", "/api/cart/quote")} <= routes["shop-web"]


def test_pricing_functions_are_indexed_with_callers(graph_db, snap):
    """F5 / C10 が引けるように、価格計算の関数とその呼び出し関係が入っている。"""
    callers = set(rows(graph_db, """
        SELECT caller.qualname, callee.qualname
        FROM MethodCalls c
        JOIN Methods caller ON caller.method_id = c.caller_id
        JOIN Methods callee ON callee.method_id = c.callee_id
        WHERE caller.repo = @snap AND callee.repo = @snap
          AND callee.qualname IN ('compute_loyalty_points', '_apply_discount_cap',
                                  '_compute_coupon_discount')""", snap=snap))
    assert ("calculate_order_pricing", "compute_loyalty_points") in callers
    assert ("calculate_order_pricing", "_compute_coupon_discount") in callers
    assert ("_compute_coupon_discount", "_apply_discount_cap") in callers


def test_enqueue_site_targets_worker_invoke(graph_db, snap):
    targets = rows(graph_db, """
        SELECT r.method, r.path, r.distribution
        FROM MethodEnqueuesTo e
        JOIN Methods m ON m.method_id = e.method_id
        JOIN Files f ON f.file_id = m.file_id
        JOIN ApiRoutes r ON r.route_id = e.route_id
        WHERE m.repo = @snap AND f.path = @path""", snap=snap, path=API_TASKS_PY)
    assert ("POST", "/invoke", "shop-worker") in targets


def test_resources_used_by_shop_code(graph_db, snap):
    store = {(kind, name) for _q, kind, name in resources_used(graph_db, snap, API_STORE_PY)}
    assert {("firestore_collection", "orders"),
            ("firestore_collection", "inventory"),
            ("firestore_collection", "customers")} <= store

    ledger = {(kind, name) for _q, kind, name in
              resources_used(graph_db, snap, WORKER_PAYMENT_PY)}
    assert ("firestore_collection", "charges/*/entries") in ledger   # the helper-chain rule

    config = {(kind, name) for _q, kind, name in
              resources_used(graph_db, snap, "shop/api/src/shop_api/config.py")}
    assert {("env_var", "GOOGLE_CLOUD_PROJECT"), ("env_var", "TASKS_QUEUE"),
            ("env_var", "TASK_DISPATCH_DEADLINE_S")} <= config


def test_snapshot_commit_row(graph_db, knowledge_sha, snap):
    found = rows(graph_db,
                 "SELECT snapshot, position FROM Commits WHERE repo = 'agentic-ecommerce' AND sha = @sha",
                 sha=knowledge_sha)
    assert len(found) == 1, found
    snapshot, position = found[0]
    assert snapshot == snap
    assert position >= 1
