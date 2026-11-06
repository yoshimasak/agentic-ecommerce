"""The Datadog poller on Firestore (sre-state-test): grouping and event-id dedup.

Datadog is the fake from test_datadog_poll; the incident store and the event log are
the real Firestore ones. The monitor carries a fresh system tag, so the poll groups
into a fresh incident group, and every document the test creates is deleted.
"""

import uuid
from functools import partial

import httpx
import pytest
from sre_common.incidents import FirestoreIncidentStore
from sre_intake.config import load_intake_settings
from sre_intake import datadog_poll
from sre_intake.datadog_poll import (
    DatadogApi,
    FirestoreEventLog,
    poll,
    ui_base,
)
from sre_intake.main import handle_datadog_alert
from test_datadog_poll import (
    API_KEY,
    APP_KEY,
    DATADOG_ENV,
    INTAKE_ENV,
    FakeDatadog,
    dd_event,
    dd_monitor,
    key,
)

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


def test_datadog_poll_groups_and_dedups_on_firestore_it(
    fs_sre_test, track, enqueuer, orchestrator
):
    hex_id = uuid.uuid4().hex
    system = f"it-{hex_id}"
    datadog = FakeDatadog()
    datadog.monitors = [dd_monitor(4321, system=system)]
    trigger = dd_event(
        f"it-{hex_id}-1", "Triggered", "service_name:shop-api", ago_s=300
    )
    recovery = dd_event(
        f"it-{hex_id}-2", "Recovered", "service_name:shop-api", ago_s=60
    )
    datadog.events = [trigger, recovery]
    alert_key = key(trigger)
    track("incident_groups", system)
    track("alert_index", alert_key)
    # The event log keys on the stable dedup key (Datadog rewrites event ids).
    keys = {
        event["id"]: datadog_poll.dedup_key(datadog_poll.MonitorEvent.from_api(event))
        for event in (trigger, recovery)
    }
    track("datadog_events", keys[trigger["id"]])
    track("datadog_events", keys[recovery["id"]])

    settings = load_intake_settings({**INTAKE_ENV, **DATADOG_ENV})
    store = FirestoreIncidentStore(fs_sre_test, window_s=1800)
    event_log = FirestoreEventLog(fs_sre_test)
    api = DatadogApi(
        "us5.datadoghq.com",
        API_KEY,
        APP_KEY,
        httpx.Client(transport=httpx.MockTransport(datadog.handle)),
    )
    handle = partial(
        handle_datadog_alert, store, enqueuer, settings, orchestrator=orchestrator
    )

    def run():
        return poll(
            api,
            event_log,
            handle,
            tag=f"system:{system}",
            context_s=settings.datadog_context_s,
            max_age_s=settings.max_alert_age_s,
            ui=ui_base(settings.datadog_site),
        )

    first = run()
    assert (first.handled, first.skipped) == (2, 0)
    records = {
        event["id"]: fs_sre_test.collection("datadog_events")
        .document(keys[event["id"]].replace("/", "_"))
        .get()
        .to_dict()
        for event in (trigger, recovery)
    }
    assert {record["outcome"] for record in records.values()} == {
        "created",
        "group_closed",
    }
    incident_id = records[trigger["id"]]["incident_id"]
    track("incidents", incident_id)
    assert records[recovery["id"]]["incident_id"] == incident_id
    assert records[trigger["id"]]["alert_key"] == alert_key

    incident = store.get(incident_id)
    assert (incident["alert_count"], incident["open_alerts"]) == (1, 0)
    assert incident["signals"] == ["http_5xx"]
    alert = (
        fs_sre_test.collection("incidents")
        .document(incident_id)
        .collection("alerts")
        .document(alert_key)
        .get()
        .to_dict()
    )
    assert (alert["state"], alert["source"]) == ("closed", "datadog")
    assert not fs_sre_test.collection("incident_groups").document(system).get().exists
    # The close carries the still-queued investigation's ticket too, so a lost enqueue
    # heals; Cloud Tasks keeps one task per task id.
    assert [task["task_id"] for task in enqueuer.calls] == [
        f"investigation-{incident_id}-a1"
    ] * 2

    # Both event ids are recorded, so the next poll hands nothing to the store.
    assert event_log.seen(
        [keys[trigger["id"]], keys[recovery["id"]], "never-seen"]
    ) == {
        keys[trigger["id"]],
        keys[recovery["id"]],
    }
    second = run()
    assert (second.events, second.handled, second.skipped) == (2, 0, 0)
    assert store.get(incident_id)["alert_count"] == 1
    assert len(enqueuer.calls) == 2
