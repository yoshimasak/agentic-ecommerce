"""A Datadog alert joins the incident a Cloud Monitoring alert opened (sre-state-test).

The test uses a fresh group key and fresh alert ids, registers every document it
creates for deletion, and deletes the incident recursively, with its alerts.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from sre_common.alerts import from_cloud_monitoring, from_datadog
from sre_common.incidents import FirestoreIncidentStore

pytestmark = pytest.mark.integration


@pytest.fixture
def track(fs_sre_test):
    """Register a document for deletion after the test, whatever its outcome."""
    refs = []

    def register(collection: str, doc_id: str) -> None:
        refs.append(fs_sre_test.collection(collection).document(doc_id))

    yield register
    for ref in refs:
        fs_sre_test.recursive_delete(ref)


def _cloud_monitoring(payload: dict, group: str, incident_id: str) -> dict:
    incident = {
        **payload["incident"],
        "incident_id": incident_id,
        "policy_user_labels": {
            **payload["incident"]["policy_user_labels"],
            "system": group,
        },
    }
    return {**payload, "incident": incident}


def test_datadog_alert_joins_open_cloud_monitoring_incident_it(
    fs_sre_test,
    track,
    monitoring_http_5xx_open,
    monitoring_http_5xx_closed,
    datadog_http_5xx_triggered,
    datadog_http_5xx_recovered,
):
    hex_id = uuid.uuid4().hex
    group = f"it-{hex_id}"
    cm_open = from_cloud_monitoring(
        _cloud_monitoring(monitoring_http_5xx_open, group, f"0.it{hex_id}")
    )
    cm_closed = from_cloud_monitoring(
        _cloud_monitoring(monitoring_http_5xx_closed, group, f"0.it{hex_id}")
    )
    dd_triggered = from_datadog(
        {**datadog_http_5xx_triggered, "system": group, "cycle_key": hex_id}
    )
    dd_recovered = from_datadog(
        {**datadog_http_5xx_recovered, "system": group, "cycle_key": hex_id}
    )
    assert dd_triggered.alert_key == dd_recovered.alert_key
    track("incident_groups", group)
    track("alert_index", cm_open.alert_key)
    track("alert_index", dd_triggered.alert_key)

    store = FirestoreIncidentStore(fs_sre_test, window_s=1800)
    t0 = datetime.now(UTC)

    def group_alert(alert, seconds: int):
        return store.group_alert(alert, received_at=t0 + timedelta(seconds=seconds))

    created = group_alert(cm_open, 0)
    track("incidents", created.incident_id)
    assert created.outcome == "created"
    incident_id = created.incident_id

    joined = group_alert(dd_triggered, 720)
    assert (joined.outcome, joined.incident_id) == ("joined", incident_id)
    duplicate = group_alert(dd_triggered, 725)
    assert (duplicate.outcome, duplicate.incident_id) == ("duplicate", incident_id)
    closed = group_alert(dd_recovered, 900)
    assert (closed.outcome, closed.incident_id) == ("closed_updated", incident_id)
    group_closed = group_alert(cm_closed, 960)
    assert (group_closed.outcome, group_closed.incident_id) == (
        "group_closed",
        incident_id,
    )

    incident = store.get(incident_id)
    assert incident["alert_count"] == 2
    alerts = {
        doc.id: doc.to_dict()
        for doc in fs_sre_test.collection("incidents")
        .document(incident_id)
        .collection("alerts")
        .stream()
    }
    assert sorted(key.split(":", 1)[0] for key in alerts) == [
        "cloud_monitoring",
        "datadog",
    ]
    assert alerts[dd_triggered.alert_key]["state"] == "closed"
    assert not fs_sre_test.collection("incident_groups").document(group).get().exists
