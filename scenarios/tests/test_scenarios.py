"""shop_scenarios の単体テスト（shop-api / sre-intake を httpx MockTransport で代替）。"""

import argparse
import base64
import json
from typing import Any

import httpx
import pytest
from shop_common.alerts import build_monitoring_alert, wrap_as_pubsub_push

import shop_scenarios
from shop_scenarios import burst
from shop_scenarios.faults import parse_assignments


def test_parse_assignments() -> None:
    assert parse_assignments(["coupon_bug_enabled=true", "payment_latency_ms=1500"]) == {
        "coupon_bug_enabled": True,
        "payment_latency_ms": 1500,
    }
    with pytest.raises(ValueError, match="不明なフォルト"):
        parse_assignments(["nope=1"])
    with pytest.raises(ValueError, match="不正な値"):
        parse_assignments(["payment_latency_ms=-1"])


def test_monitoring_alert_matches_notification_schema() -> None:
    alert = build_monitoring_alert(
        signal="http_5xx", project_id="p", service_name="shop-api", revision_name="shop-api-00042-demo", observed_value=5
    )
    incident = alert["incident"]
    assert alert["version"] == "1.2"
    assert incident["state"] == "open"
    assert incident["policy_user_labels"] == {"system": "cymbal-shop", "signal": "http_5xx"}
    assert incident["resource"]["labels"]["service_name"] == "shop-api"
    assert incident["metric"]["type"] == "run.googleapis.com/request_count"
    envelope = wrap_as_pubsub_push(alert)
    decoded = json.loads(base64.b64decode(envelope["message"]["data"]))
    assert decoded["incident"]["incident_id"] == incident["incident_id"]


class FakeShop:
    """shop-api と sre-intake の最小モック。"""

    def __init__(self) -> None:
        self.faults: dict[str, Any] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.alerts: list[dict[str, Any]] = []
        self.put_history: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/faults" and request.method == "GET":
            return httpx.Response(200, json=self.faults)
        if path == "/internal/faults" and request.method == "PUT":
            self.faults = json.loads(request.content)
            self.put_history.append(self.faults)
            return httpx.Response(200, json=self.faults)
        if path == "/v1/orders" and request.method == "POST":
            body = json.loads(request.content)
            if self.faults.get("coupon_bug_enabled") and body.get("coupon_code"):
                return httpx.Response(500, json={"detail": "pricing calculation failed"})
            order_id = f"ord-{len(self.orders) + 1}"
            earned = 0 if (self.faults.get("silent_loyalty_bug") and body["member_tier"] == "vip") else 100
            self.orders[order_id] = {
                "order_id": order_id,
                "status": "completed",
                "charge_count": 2 if self.faults.get("bypass_idempotency_lock") else 1,
                "attempt": 1 if self.faults.get("bypass_idempotency_lock") else 0,
            }
            return httpx.Response(202, json={"order_id": order_id, "quote": {"earned_points": earned}})
        if path.startswith("/v1/orders/"):
            return httpx.Response(200, json=self.orders[path.rsplit("/", 1)[1]])
        if path == "/alerts/pubsub":
            self.alerts.append(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeShop:
    fake = FakeShop()

    def _client(base_url: str, *, auth: bool, timeout_s: float = 30.0) -> httpx.Client:
        return httpx.Client(base_url=base_url, transport=httpx.MockTransport(fake.handle))

    monkeypatch.setattr(shop_scenarios, "make_client", _client)
    monkeypatch.setattr(burst, "make_client", _client)
    return fake


def _args(**overrides: Any) -> argparse.Namespace:
    base = dict(
        scenario=1, api_url="http://api", intake_url="http://intake", project="demo", revision="",
        normal=4, abnormal=2, settle_s=1.0, fault_settle_s=0.0, timeout_s=5.0, auth=False,
        no_alert=False, keep_faults=False,
    )
    return argparse.Namespace(**{**base, **overrides})


def test_burst_scenario1_counts_5xx_and_pushes_alert(fake: FakeShop) -> None:
    summary = burst.run(_args(scenario=1))
    assert summary["sent"] == 6 and summary["http_5xx"] == 2 and summary["http_2xx"] == 4
    assert summary["alert"]["status"] == 204 and summary["alert"]["policy"] == "cymbal-shop-http-5xx"
    assert fake.put_history[0]["coupon_bug_enabled"] is True
    assert fake.faults == {}  # 元の設定に戻っている
    decoded = json.loads(base64.b64decode(fake.alerts[0]["message"]["data"]))
    assert decoded["incident"]["observed_value"] == "2.0"


def test_burst_scenario2_waits_for_settlement(fake: FakeShop) -> None:
    summary = burst.run(_args(scenario=2, keep_faults=True))
    assert summary["settlement"]["duplicate_charges"] == 6
    assert summary["alert"]["policy"] == "cymbal-shop-duplicate-charge"
    assert fake.faults["bypass_idempotency_lock"] is True  # keep_faults


def test_burst_scenario3_counts_zero_point_orders_without_alert(fake: FakeShop) -> None:
    summary = burst.run(_args(scenario=3, no_alert=True))
    assert summary["zero_point_vip_orders"] == 2
    assert "alert" not in summary and fake.alerts == []
