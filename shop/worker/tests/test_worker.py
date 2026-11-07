"""shop-worker の単体テスト。"""

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from shop_common import InMemoryFaultStore, configure_logging
from shop_common.faults import Faults

from shop_worker.claims import InMemoryClaimStore
from shop_worker.config import Settings
from shop_worker.main import ApiNotifier, create_app
from shop_worker.payment import InMemoryChargeLedger, MockPaymentGateway


class RecordingTransport(httpx.BaseTransport):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(json.loads(request.content))
        self.headers.append(request.headers)
        return httpx.Response(200, json={"status": "ok"})


@pytest.fixture
def env() -> dict[str, Any]:
    transport = RecordingTransport()
    ledger = InMemoryChargeLedger()
    fault_store = InMemoryFaultStore()
    app = create_app(
        claims=InMemoryClaimStore(),
        gateway=MockPaymentGateway(ledger, base_latency_ms=0),
        notifier=ApiNotifier("http://api.test", httpx.Client(transport=transport)),
        fault_store=fault_store,
        settings=Settings(project="demo"),
        faults_ttl_s=0,
        dispatch_deadline_s=0.2,
    )
    return {"client": TestClient(app), "ledger": ledger, "faults": fault_store, "api": transport}


TASK = {
    "order_id": "ord-20261106-abc12345",
    "request_id": "req-1",
    "customer_id": "cust-tanaka-vip",
    "amount_jpy": 46640,
    "payment_method": "credit_card",
    "earned_points": 4240,
    "items": [{"product_id": "prd-merino-knit", "sku": "KNIT-IVR-M", "quantity": 1}],
}


def _json_logs(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


def test_happy_path_charges_once_and_notifies(env: dict[str, Any]) -> None:
    res = env["client"].post("/invoke", json=TASK)
    assert res.status_code == 200
    assert res.json()["charge_count"] == 1
    assert env["ledger"].charge_count(TASK["order_id"]) == 1
    assert env["api"].calls[0]["status"] == "completed"
    assert env["api"].calls[0]["earned_points"] == 4240
    assert env["api"].calls[0]["step_path"] == ["claim", "authorize_capture", "grant_points", "notify_api"]


def test_redelivery_is_absorbed_by_idempotency_claim(env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("shop-worker")
    client = env["client"]
    assert client.post("/invoke", json=TASK).status_code == 200
    dup = client.post("/invoke", json=TASK, headers={"X-CloudTasks-TaskRetryCount": "1"})
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    assert env["ledger"].charge_count(TASK["order_id"]) == 1
    assert len(env["api"].calls) == 1
    logs = _json_logs(capsys)
    assert any(e["message"] == "duplicate_delivery_ignored" and e["attempt"] == 1 for e in logs)


def test_scenario2_latency_causes_timeout_and_retry_without_charge(
    env: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("shop-worker")
    env["faults"].write(Faults(payment_latency_ms=1000).model_dump())
    res = env["client"].post("/invoke", json=TASK)
    assert res.status_code == 504
    assert env["ledger"].charge_count(TASK["order_id"]) == 0
    logs = _json_logs(capsys)
    failed = [e for e in logs if e["message"] == "payment_task_failed"]
    assert failed and failed[0]["severity"] == "ERROR" and failed[0]["cause"] == "gateway_timeout"
    # クレームは解放されるので、遅延が収まれば再配信で成功する
    env["faults"].write(Faults().model_dump())
    res = env["client"].post("/invoke", json=TASK, headers={"X-CloudTasks-TaskRetryCount": "1"})
    assert res.status_code == 200 and res.json()["charge_count"] == 1


def test_scenario2_bypass_lock_causes_duplicate_charge(env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("shop-worker")
    env["faults"].write(Faults(bypass_idempotency_lock=True).model_dump())
    client = env["client"]
    assert client.post("/invoke", json=TASK).status_code == 200
    second = client.post("/invoke", json=TASK, headers={"X-CloudTasks-TaskRetryCount": "1"})
    assert second.status_code == 200
    assert second.json()["charge_count"] == 2
    assert env["ledger"].charge_count(TASK["order_id"]) == 2
    logs = _json_logs(capsys)
    dup = [e for e in logs if e["message"] == "duplicate_charge_detected"]
    assert dup and dup[0]["severity"] == "ERROR" and dup[0]["charge_count"] == 2 and dup[0]["attempt"] == 1
    assert env["api"].calls[-1]["charge_count"] == 2
    assert "claim_skipped" in env["api"].calls[-1]["step_path"]


def test_api_notifier_attaches_id_token_and_trace_header() -> None:
    transport = RecordingTransport()
    notifier = ApiNotifier(
        "https://shop-api.run.app",
        httpx.Client(transport=transport),
        auth_headers=lambda: {"Authorization": "Bearer worker-oidc-token"},
    )
    notifier.complete({"order_id": "ord-1", "status": "completed"}, "00-trace-span-01")
    assert transport.headers[0]["Authorization"] == "Bearer worker-oidc-token"
    assert transport.headers[0]["traceparent"] == "00-trace-span-01"

