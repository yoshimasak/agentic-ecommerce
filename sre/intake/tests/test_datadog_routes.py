"""POST /alerts/datadog: a Datadog sre-datadog-v1 payload, straight into alert grouping."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sre_common.incidents import GroupResult, RunTicket
from sre_common.tasks import EnqueueError
from sre_intake.config import load_intake_settings
from sre_intake.main import create_app

INC = "inc-20261102-094000-a1b2c3"
FIXTURES = Path(__file__).resolve().parents[2] / "common/tests/fixtures"
TRIGGERED_KEY = "datadog:4321:7013247395566583297:service_name:shop-api"
INTAKE_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "GITHUB_REPO": "yoshimasak/agentic-ecommerce",
}


def now_ms() -> str:
    return str(int(time.time() * 1000))


def fixture(name: str, **fields) -> dict:
    """A sre-common Datadog fixture, dated now unless ``fields`` says otherwise."""
    payload = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return {**payload, "date_ms": now_ms(), **fields}


@pytest.fixture
def client(store, enqueuer, orchestrator) -> TestClient:
    settings = load_intake_settings(INTAKE_ENV)
    return TestClient(create_app(store, enqueuer, orchestrator, settings))


def test_datadog_alert_creates_incident_and_enqueues_once(
    client, store, enqueuer, json_logs
):
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    response = client.post(
        "/alerts/datadog", json=fixture("datadog_http_5xx_triggered.json")
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "accepted",
        "incident_id": INC,
        "outcome": "created",
    }
    [task] = enqueuer.calls
    assert (task["task_id"], task["path"], task["queue"]) == (
        f"investigation-{INC}-a1",
        "/investigations",
        "sre-work",
    )
    [(name, call)] = store.calls
    assert name == "group_alert"
    assert call["alert"].alert_key == TRIGGERED_KEY
    assert abs(datetime.now(UTC) - call["received_at"]) < timedelta(seconds=30)
    [line] = json_logs("alert_received")
    assert line["source"] == "datadog"
    assert line["test_marker"] is False
    assert (line["incident_id"], line["alert_key"], line["signal"], line["outcome"]) == (
        INC,
        TRIGGERED_KEY,
        "http_5xx",
        "created",
    )


def test_datadog_test_notification_logs_marker(client, store, json_logs):
    store.group_result = GroupResult("ignored_synthetic", None, None)
    payload = fixture(
        "datadog_http_5xx_triggered.json",
        event_title="[P2] [Triggered] [TEST] cymbal-shop-http-5xx",
    )
    response = client.post("/alerts/datadog", json=payload)
    assert response.status_code == 200
    assert response.json() == {
        "status": "accepted",
        "incident_id": None,
        "outcome": "ignored_synthetic",
    }
    [(_, call)] = store.calls
    assert call["alert"].synthetic is True
    [line] = json_logs("alert_received")
    assert line["test_marker"] is True


def test_datadog_stale_alert_is_acknowledged_and_ignored(
    client, store, enqueuer, json_logs
):
    two_hours_ago = str(int((time.time() - 7200) * 1000))
    response = client.post(
        "/alerts/datadog",
        json=fixture("datadog_http_5xx_triggered.json", date_ms=two_hours_ago),
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ignored", "reason": "stale"}
    assert store.calls == []
    assert enqueuer.calls == []
    [line] = json_logs("alert_ignored")
    assert (line["reason"], line["source"]) == ("stale", "datadog")
    assert json_logs("alert_received") == []


def test_unparseable_datadog_alert_is_acknowledged(client, store, json_logs):
    response = client.post(
        "/alerts/datadog",
        json=fixture("datadog_http_5xx_triggered.json", transition="No Data"),
    )
    assert response.status_code == 200
    assert response.json() == {"status": "unparseable"}
    assert store.calls == []
    [line] = json_logs("alert_unparseable")
    assert (line["severity"], line["source"]) == ("ERROR", "datadog")
    assert "No Data" in line["error"]


def test_datadog_store_failure_returns_500(client, store, enqueuer, json_logs):
    store.error = RuntimeError("firestore unavailable")
    payload = fixture("datadog_http_5xx_triggered.json")
    assert client.post("/alerts/datadog", json=payload).status_code == 500
    # A failed enqueue answers 500 too; a retry finds the incident queued.
    store.error = None
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    enqueuer.error = EnqueueError("queue unavailable")
    assert client.post("/alerts/datadog", json=payload).status_code == 500
    lines = json_logs("alert_processing_failed")
    assert [line["source"] for line in lines] == ["datadog", "datadog"]
    assert json_logs("alert_received") == []


def test_datadog_new_signal_on_finished_incident_comments(
    client, store, orchestrator, json_logs
):
    store.group_result = GroupResult("joined", INC, None, notify="payment_latency")
    store.incidents[INC] = {"incident_id": INC, "issue_number": 9}
    payload = fixture(
        "datadog_http_5xx_triggered.json",
        monitor_id="4325",
        scope="queue_id:inference",
        signal="payment_latency",
        policy="cymbal-shop-payment-latency",
        severity="WARNING",
        resource_type="cloud_tasks_queue",
    )
    response = client.post("/alerts/datadog", json=payload)
    assert response.status_code == 200
    assert response.json() == {"status": "accepted", "incident_id": INC, "outcome": "joined"}
    [(number, body)] = orchestrator.comments
    assert number == 9
    assert "新しいシグナル payment_latency" in body
    assert "cymbal-shop-payment-latency" in body
