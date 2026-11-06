import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sre_common.alerts import (
    DATADOG_PAYLOAD_SCHEMA,
    AlertParseError,
    datadog_test_marker,
    from_datadog,
)

TRIGGERED_KEY = "datadog:4321:7013247395566583297:service_name:shop-api"
TEMPLATE = Path(__file__).resolve().parents[3] / "infra/datadog/webhook-payload.json"
TEMPLATE_VARIABLES = {
    "$ALERT_ID",
    "$ALERT_CYCLE_KEY",
    "$ALERT_TRANSITION",
    "$ALERT_TITLE",
    "$EVENT_TITLE",
    "$ALERT_SCOPE",
    "$ALERT_METRIC",
    "$ALERT_QUERY",
    "$TAGS",
    "$DATE",
    "$LINK",
    "$ORG_ID",
}
HTTP_5XX_LITERALS = {
    "system": "cymbal-shop",
    "signal": "http_5xx",
    "policy": "cymbal-shop-http-5xx",
    "severity": "ERROR",
    "resource_type": "cloud_run_revision",
}


def test_parses_datadog_http_5xx_triggered(datadog_http_5xx_triggered):
    alert = from_datadog(datadog_http_5xx_triggered)
    assert alert.source == "datadog"
    assert alert.alert_id == "4321:7013247395566583297:service_name:shop-api"
    assert alert.alert_key == TRIGGERED_KEY
    assert alert.state == "open"
    assert alert.system == "cymbal-shop"
    assert alert.signal == "http_5xx"
    assert alert.policy == "cymbal-shop-http-5xx"
    assert alert.severity == "ERROR"
    assert alert.resource_type == "cloud_run_revision"
    assert alert.resource_labels == {"service_name": "shop-api"}
    assert alert.metric_labels == {}
    assert alert.metric_type == "gcp.run.request_count"
    assert alert.started_at == datetime(2026, 11, 2, 9, 40, tzinfo=UTC)
    assert alert.ended_at is None
    assert alert.url == "https://us5.datadoghq.com/event/jump_to?event_id=8123456789"
    assert alert.group_key == "cymbal-shop"
    assert alert.synthetic is False
    assert alert.observed_value is None
    assert alert.threshold_value is None
    assert alert.summary == "[Triggered on {service_name:shop-api}] cymbal-shop-http-5xx"
    assert alert.raw == datadog_http_5xx_triggered


def test_datadog_recovered_has_same_alert_key_and_closes(
    datadog_http_5xx_triggered, datadog_http_5xx_recovered
):
    alert = from_datadog(datadog_http_5xx_recovered)
    assert alert.state == "closed"
    # A recovery carries only its own time, so it starts and ends then.
    assert alert.ended_at == datetime(2026, 11, 2, 9, 50, tzinfo=UTC)
    assert alert.started_at == alert.ended_at
    assert alert.alert_key == from_datadog(datadog_http_5xx_triggered).alert_key


def test_datadog_retriggered_and_renotify_are_open_with_same_key(
    datadog_http_5xx_triggered,
):
    for transition in ("Re-Triggered", "Renotify"):
        alert = from_datadog({**datadog_http_5xx_triggered, "transition": transition})
        assert alert.state == "open"
        assert alert.ended_at is None
        assert alert.alert_key == TRIGGERED_KEY


def test_datadog_alert_ids_differ_per_group_and_cycle(datadog_http_5xx_triggered):
    base = from_datadog(datadog_http_5xx_triggered).alert_key
    other_group = from_datadog(
        {**datadog_http_5xx_triggered, "scope": "service_name:shop-worker"}
    ).alert_key
    other_cycle = from_datadog(
        {**datadog_http_5xx_triggered, "cycle_key": "7013247395566583298"}
    ).alert_key
    assert len({base, other_group, other_cycle}) == 3

    spaced = from_datadog(
        {**datadog_http_5xx_triggered, "scope": "prompt_version:2, check:point_back"}
    )
    sorted_scope = from_datadog(
        {**datadog_http_5xx_triggered, "scope": "check:point_back,prompt_version:2"}
    )
    assert spaced.alert_key == sorted_scope.alert_key
    assert spaced.alert_id == "4321:7013247395566583297:check:point_back,prompt_version:2"


def test_datadog_scope_splits_resource_and_metric_labels(datadog_http_5xx_triggered):
    reason = from_datadog({**datadog_http_5xx_triggered, "scope": "reason:task_redelivery"})
    assert reason.metric_labels == {"reason": "task_redelivery"}
    assert reason.resource_labels == {}

    queue = from_datadog({**datadog_http_5xx_triggered, "scope": "queue_id:inference"})
    assert queue.resource_labels == {"queue_id": "inference"}
    assert queue.metric_labels == {}

    everything = from_datadog({**datadog_http_5xx_triggered, "scope": "*"})
    assert everything.resource_labels == {}
    assert everything.metric_labels == {}
    assert everything.alert_id.endswith(":*")

    # Empty items, "*", items without ":" and items without a key are dropped.
    noisy = from_datadog(
        {**datadog_http_5xx_triggered, "scope": " queue_id:inference, ,*, bare, :orphan"}
    )
    assert noisy.resource_labels == {"queue_id": "inference"}
    assert noisy.metric_labels == {}
    assert noisy.alert_key == from_datadog(
        {**datadog_http_5xx_triggered, "scope": "queue_id:inference"}
    ).alert_key


def test_datadog_selftest_and_test_notifications_are_synthetic(
    datadog_loyalty_points_zero_selftest, datadog_http_5xx_triggered
):
    selftest = from_datadog(datadog_loyalty_points_zero_selftest)
    assert selftest.synthetic is True
    assert selftest.metric_labels == {"check": "selftest", "prompt_version": "selftest"}
    assert selftest.resource_labels == {}
    assert datadog_test_marker(datadog_loyalty_points_zero_selftest) is False

    test_notification = {
        **datadog_http_5xx_triggered,
        "event_title": "[P2] [Triggered] [TEST] cymbal-shop-http-5xx",
    }
    assert from_datadog(test_notification).synthetic is True
    assert datadog_test_marker(test_notification) is True
    assert datadog_test_marker(datadog_http_5xx_triggered) is False
    # The marker counts in either title.
    in_alert_title = {
        **datadog_http_5xx_triggered,
        "alert_title": "[TEST] [Triggered on {service_name:shop-api}] cymbal-shop-http-5xx",
    }
    assert datadog_test_marker(in_alert_title) is True


def test_datadog_missing_routing_fields_default_to_unknown_group(
    datadog_http_5xx_triggered,
):
    payload = {
        key: value
        for key, value in datadog_http_5xx_triggered.items()
        if key not in ("system", "signal", "policy", "severity", "resource_type")
    }
    alert = from_datadog(payload)
    assert alert.system == "unknown"
    assert alert.group_key == "unknown"
    assert alert.signal == ""
    assert alert.policy == "datadog-monitor-4321"
    assert alert.severity == ""
    assert alert.resource_type == ""

    # Empty or non-string literals count as absent: an empty group key could never be
    # a Firestore document id.
    blank = from_datadog(
        {**datadog_http_5xx_triggered, "system": "", "policy": "", "signal": None}
    )
    assert (blank.system, blank.policy, blank.signal) == (
        "unknown",
        "datadog-monitor-4321",
        "",
    )


def _without(payload: dict, key: str) -> dict:
    return {k: v for k, v in payload.items() if k != key}


BAD_PAYLOADS = {
    "no schema": lambda p: _without(p, "schema"),
    "other schema": lambda p: {**p, "schema": "other"},
    "empty cycle_key": lambda p: {**p, "cycle_key": ""},
    "no monitor_id": lambda p: _without(p, "monitor_id"),
    "no data transition": lambda p: {**p, "transition": "No Data"},
    "non-numeric date_ms": lambda p: {**p, "date_ms": "abc"},
}


@pytest.mark.parametrize("case", BAD_PAYLOADS, ids=list(BAD_PAYLOADS))
def test_datadog_bad_payloads_raise_parse_error(case, datadog_http_5xx_triggered):
    with pytest.raises(AlertParseError):
        from_datadog(BAD_PAYLOADS[case](datadog_http_5xx_triggered))


def test_terraform_payload_template_round_trips(datadog_http_5xx_triggered):
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    assert set(template) == {
        "schema",
        "monitor_id",
        "cycle_key",
        "transition",
        "alert_title",
        "event_title",
        "scope",
        "metric",
        "query",
        "tags",
        "date_ms",
        "link",
        "org_id",
    }
    assert template["schema"] == DATADOG_PAYLOAD_SCHEMA
    variables = [value for key, value in template.items() if key != "schema"]
    assert set(variables) == TEMPLATE_VARIABLES
    assert len(variables) == len(TEMPLATE_VARIABLES)

    # What Datadog sends: each variable replaced by its value, plus the literals.
    filled = {
        key: datadog_http_5xx_triggered[key] for key in template if key != "schema"
    }
    filled["schema"] = template["schema"]
    alert = from_datadog({**filled, **HTTP_5XX_LITERALS})
    assert alert.alert_key == TRIGGERED_KEY
    assert alert.signal == "http_5xx"
