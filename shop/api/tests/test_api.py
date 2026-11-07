"""shop-api の単体テスト（インメモリストア + 記録用ディスパッチャ）。"""

import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from shop_common import InMemoryFaultStore, configure_logging
from shop_common.faults import Faults

from shop_api.config import Settings
from shop_api.main import create_app
from shop_api.pricing import PricingValidationError, calculate_order_pricing, compute_loyalty_points
from shop_api.store import InMemoryOrderStore


class RecordingDispatcher:
    def __init__(self) -> None:
        self.tasks: list[dict[str, Any]] = []

    def enqueue(self, task_id: str, payload: dict[str, Any], trace_header: str | None) -> None:
        self.tasks.append({"task_id": task_id, "payload": payload, "trace": trace_header})


@pytest.fixture
def env() -> dict[str, Any]:
    store = InMemoryOrderStore()
    dispatcher = RecordingDispatcher()
    fault_store = InMemoryFaultStore()
    app = create_app(store, dispatcher, fault_store, Settings(project="demo"), faults_ttl_s=0)
    return {"client": TestClient(app), "store": store, "dispatcher": dispatcher, "faults": fault_store}


VIP_CART = {
    "customer_id": "cust-tanaka-vip",
    "member_tier": "vip",
    "items": [
        {"product_id": "prd-merino-knit", "sku": "KNIT-IVR-M", "quantity": 1},
        {"product_id": "prd-wide-trousers", "sku": "TRS-GRY-M", "quantity": 1},
    ],
}


def test_products_include_stock(env: dict[str, Any]) -> None:
    res = env["client"].get("/v1/products")
    assert res.status_code == 200
    products = res.json()
    assert len(products) == 50
    assert products[0]["image_url"].startswith("/static/images/products/")
    assert products[0]["gender"] in ("women", "men", "unisex")
    assert products[0]["is_featured_knit"] is True
    assert products[0]["variants"][0]["stock"] > 0


def test_quote_vip_with_coupon_and_points(env: dict[str, Any]) -> None:
    res = env["client"].post(
        "/v1/cart/quote", json={**VIP_CART, "coupon_code": "vip20", "points_to_use": 3000}
    )
    assert res.status_code == 200
    q = res.json()
    assert q["subtotal_jpy"] == 53000
    assert q["coupon_code"] == "VIP20"
    assert q["coupon_discount_jpy"] == 10600
    assert q["points_used"] == 3000
    net = 53000 - 10600 - 3000
    assert q["shipping_jpy"] == 0
    assert q["tax_jpy"] == int(net * 0.10)
    assert q["total_jpy"] == net + int(net * 0.10)
    assert q["earned_points"] == int(net * 0.10)


def test_quote_rejects_invalid_coupon_and_non_vip(env: dict[str, Any]) -> None:
    client = env["client"]
    assert client.post("/v1/cart/quote", json={**VIP_CART, "coupon_code": "NOPE"}).status_code == 400
    res = client.post("/v1/cart/quote", json={**VIP_CART, "member_tier": "gold", "coupon_code": "VIP20"})
    assert res.status_code == 400
    assert "VIP" in res.json()["detail"]


def test_scenario1_coupon_bug_returns_500_with_stacktrace(
    env: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("shop-api")
    env["faults"].write(Faults(coupon_bug_enabled=True).model_dump())
    res = env["client"].post("/v1/cart/quote", json={**VIP_CART, "coupon_code": "AUTUMN10"})
    assert res.status_code == 500
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    errors = [entry for entry in lines if entry.get("message", "").startswith("pricing_calculation_failed")]
    assert errors, lines
    assert errors[0]["severity"] == "ERROR"
    assert "ZeroDivisionError" in errors[0]["message"]
    assert "_apply_discount_cap" in errors[0]["message"]
    assert errors[0]["coupon_code"] == "AUTUMN10"
    # クーポン無しなら正常に処理できる（回帰はクーポン経路に限定される）
    assert env["client"].post("/v1/cart/quote", json=VIP_CART).status_code == 200


def test_scenario3_silent_loyalty_bug_returns_zero_points_without_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faults = Faults(silent_loyalty_bug=True)
    with caplog.at_level(logging.DEBUG):
        assert compute_loyalty_points(50000, "vip", faults) == 0
        # gold/silver/regular はテーブルにキーがあるため正常
        assert compute_loyalty_points(50000, "gold", faults) == 2500
    assert caplog.records == []
    assert compute_loyalty_points(50000, "vip", Faults()) == 5000


def test_scenario3_via_api_returns_200_and_zero_points(env: dict[str, Any]) -> None:
    env["faults"].write(Faults(silent_loyalty_bug=True).model_dump())
    res = env["client"].post("/v1/cart/quote", json=VIP_CART)
    assert res.status_code == 200
    assert res.json()["earned_points"] == 0


def test_create_order_reserves_stock_and_enqueues(env: dict[str, Any]) -> None:
    client, store, dispatcher = env["client"], env["store"], env["dispatcher"]
    before = store.get_stock()["KNIT-IVR-M"]
    res = client.post(
        "/v1/orders",
        json={**VIP_CART, "coupon_code": "BUNDLE30", "points_to_use": 1000, "payment_method": "apple_pay"},
        headers={"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"},
    )
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["status"] == "pending"
    assert store.get_stock()["KNIT-IVR-M"] == before - 1
    assert len(dispatcher.tasks) == 1
    task = dispatcher.tasks[0]
    assert task["task_id"] == body["order_id"]
    assert task["payload"]["amount_jpy"] == body["quote"]["total_jpy"]
    assert task["trace"].startswith("00-0af76519")
    assert store.get_customer("cust-tanaka-vip").available_points == 12800 - 1000

    order = client.get(f"/v1/orders/{body['order_id']}").json()
    assert order["masked_payment_ref"].startswith("Apple Pay")
    assert client.get("/v1/orders", params={"customer_id": "cust-tanaka-vip"}).json()[0]["order_id"] == body["order_id"]


def test_create_order_rejects_insufficient_points_and_stock(env: dict[str, Any]) -> None:
    client = env["client"]
    assert client.post("/v1/orders", json={**VIP_CART, "points_to_use": 999999}).status_code == 422
    assert client.post("/v1/orders", json={**VIP_CART, "points_to_use": 400000}).status_code == 400
    too_many = {**VIP_CART, "items": [{"product_id": "prd-leather-tote", "sku": "BAG-TAU-F", "quantity": 20}]}
    assert client.post("/v1/orders", json=too_many).status_code == 400


def test_complete_marks_completed_and_grants_points(env: dict[str, Any]) -> None:
    client, store = env["client"], env["store"]
    accepted = client.post("/v1/orders", json=VIP_CART).json()
    earned = accepted["quote"]["earned_points"]
    res = client.post(
        "/internal/complete",
        json={
            "order_id": accepted["order_id"],
            "request_id": accepted["request_id"],
            "status": "completed",
            "charge_count": 1,
            "attempt": 0,
            "step_path": ["authorize", "capture", "grant_points"],
            "earned_points": earned,
        },
    )
    assert res.status_code == 200
    order = store.get_order(accepted["order_id"])
    assert order.status == "completed"
    assert order.charge_count == 1
    assert store.get_customer("cust-tanaka-vip").available_points == 12800 + earned


def test_complete_failure_releases_stock(env: dict[str, Any]) -> None:
    client, store = env["client"], env["store"]
    before = store.get_stock()["TRS-GRY-M"]
    accepted = client.post("/v1/orders", json={**VIP_CART, "points_to_use": 500}).json()
    assert store.get_stock()["TRS-GRY-M"] == before - 1
    client.post(
        "/internal/complete",
        json={
            "order_id": accepted["order_id"],
            "request_id": accepted["request_id"],
            "status": "payment_failed",
            "fallback_reason": "gateway_timeout",
            "charge_count": 0,
            "attempt": 2,
        },
    )
    assert store.get_stock()["TRS-GRY-M"] == before
    assert store.get_customer("cust-tanaka-vip").available_points == 12800


def test_duplicate_charge_logs_error(env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("shop-api")
    client = env["client"]
    accepted = client.post("/v1/orders", json=VIP_CART).json()
    client.post(
        "/internal/complete",
        json={
            "order_id": accepted["order_id"],
            "request_id": accepted["request_id"],
            "status": "completed",
            "charge_count": 2,
            "attempt": 1,
        },
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    dup = [entry for entry in lines if entry.get("message") == "duplicate_charge_detected"]
    assert dup and dup[0]["severity"] == "ERROR" and dup[0]["charge_count"] == 2


def test_faults_endpoint_requires_token_when_configured() -> None:
    app = create_app(
        InMemoryOrderStore(), RecordingDispatcher(), InMemoryFaultStore(), Settings(demo_admin_token="s3cret")
    )
    client = TestClient(app)
    assert client.get("/internal/faults").status_code == 403
    res = client.put(
        "/internal/faults", json={"coupon_bug_enabled": True}, headers={"X-Demo-Admin-Token": "s3cret"}
    )
    assert res.status_code == 200 and res.json()["coupon_bug_enabled"] is True


def test_pricing_shipping_threshold() -> None:
    from shop_common.models import CartItem

    cheap = [CartItem(product_id="prd-broadcloth-shirt", sku="SHT-WHT-M", quantity=1)]
    q = calculate_order_pricing(cheap, "regular", "", 0, Faults())
    assert q.shipping_jpy == 800 and q.earned_points == 210
    with pytest.raises(PricingValidationError):
        calculate_order_pricing(cheap, "regular", "BUNDLE30", 0, Faults())


def test_firestore_order_store_list_orders_sorts_without_composite_index() -> None:
    from datetime import UTC, datetime
    from shop_common.models import CartItem, OrderRecord
    from shop_api.store import FirestoreOrderStore

    class _FakeDoc:
        def __init__(self, data: dict[str, Any]) -> None:
            self._data = data

        def to_dict(self) -> dict[str, Any]:
            return self._data

    class _FakeQuery:
        def __init__(self, docs: list[_FakeDoc]) -> None:
            self._docs = docs

        def where(self, *, filter: Any) -> "_FakeQuery":
            return self

        def stream(self) -> list[_FakeDoc]:
            return self._docs

    class _FakeClient:
        def __init__(self, docs: list[_FakeDoc]) -> None:
            self._query = _FakeQuery(docs)

        def collection(self, name: str) -> _FakeQuery:
            assert name == "orders"
            return self._query

    quote = calculate_order_pricing(
        [CartItem(product_id="prd-broadcloth-shirt", sku="SHT-WHT-M", quantity=1)], "regular", "", 0, Faults()
    )
    older = OrderRecord(
        order_id="ord-older",
        request_id="req-1",
        customer_id="cust-tanaka-vip",
        member_tier="vip",
        items=[],
        quote=quote,
        payment_method="credit_card",
        masked_payment_ref="VISA **** 4242",
        shipping_address_label="東京都港区南青山 5-10-1",
        status="completed",
        created_at=datetime(2026, 11, 6, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 11, 6, 10, 0, tzinfo=UTC),
    )
    newer = older.model_copy(
        update={
            "order_id": "ord-newer",
            "created_at": datetime(2026, 11, 6, 11, 0, tzinfo=UTC),
            "updated_at": datetime(2026, 11, 6, 11, 0, tzinfo=UTC),
        }
    )
    store = FirestoreOrderStore(
        _FakeClient([_FakeDoc(older.model_dump(mode="json")), _FakeDoc(newer.model_dump(mode="json"))])
    )
    result = store.list_orders("cust-tanaka-vip", limit=1)
    assert [o.order_id for o in result] == ["ord-newer"]

