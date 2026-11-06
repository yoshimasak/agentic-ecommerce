"""Integration tests for FirestoreIncidentStore on the sre-state-test database.

Every test uses fresh uuid group keys, conversation ids and alert ids. Each document is
registered for deletion as soon as its id is known, and incidents are deleted
recursively, with their alerts.
"""

import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from sre_common.alerts import NormalizedAlert
from sre_common.incidents import (
    FirestoreIncidentStore,
    GroupResult,
    Rejection,
    RunTicket,
)

pytestmark = pytest.mark.integration


def fresh(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def make_alert(
    alert_id: str, system: str, signal: str = "http_5xx", state: str = "open"
) -> NormalizedAlert:
    return NormalizedAlert(
        source="cloud_monitoring",
        alert_id=alert_id,
        state=state,
        system=system,
        signal=signal,
        policy="Test Policy",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=datetime(2026, 11, 2, 10, 10, 0, tzinfo=UTC)
        if state == "closed"
        else None,
        summary="Test alert",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={"service_name": "shop-api"},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=100.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )


@pytest.fixture
def store(fs_sre_test) -> FirestoreIncidentStore:
    return FirestoreIncidentStore(fs_sre_test, window_s=1800)


@pytest.fixture
def track(fs_sre_test):
    """Register a document for deletion after the test, whatever its outcome."""
    refs = []

    def register(collection: str, doc_id: str) -> None:
        refs.append(fs_sre_test.collection(collection).document(doc_id))

    yield register
    for ref in refs:
        fs_sre_test.recursive_delete(ref)


def new_system(track) -> str:
    system = fresh("system")
    track("incident_groups", system)
    return system


def new_alert(track, system: str, signal: str = "http_5xx") -> NormalizedAlert:
    alert = make_alert(fresh("alert"), system, signal)
    track("alert_index", alert.alert_key)
    return alert


def open_incident(store: FirestoreIncidentStore, track) -> str:
    result = store.group_alert(
        new_alert(track, new_system(track)), received_at=datetime.now(UTC)
    )
    track("incidents", result.incident_id)
    assert result.outcome == "created"
    return result.incident_id


def reclaim_records(caplog) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == "sre_common.incidents"
        and record.getMessage() == "run_reclaimed"
    ]


def test_concurrent_storm_creates_one_incident_it(fs_sre_test, store, track):
    system = new_system(track)
    alerts = [new_alert(track, system) for _ in range(10)]
    start = datetime.now(UTC)
    received = [start + timedelta(milliseconds=10 * i) for i in range(10)]

    # Latest first, so later receive times tend to commit before earlier ones.
    pairs = list(zip(alerts, received))[::-1]
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [
            pool.submit(store.group_alert, alert, received_at=received_at)
            for alert, received_at in pairs
        ]
    # Register what the storm created before a failed alert can raise.
    created = {f.result().incident_id for f in futures if f.exception() is None}
    for incident_id in created:
        track("incidents", incident_id)
    results = [future.result() for future in futures]

    assert sorted(result.outcome for result in results) == ["created"] + ["joined"] * 9
    incident_id = results[0].incident_id
    ticket = RunTicket(incident_id, "investigation", 1)
    assert all(result.incident_id == incident_id for result in results)
    assert all(result.enqueue == ticket for result in results)

    incident = store.get(incident_id)
    assert incident["alert_count"] == 10
    assert incident["open_alerts"] == 10
    assert incident["investigation"] == {
        "status": "queued",
        "attempt": 1,
        "lease_until": None,
        "started_at": None,
        "finished_at": None,
        "duration_s": None,
        "model": None,
        "location": None,
        "tool_calls": None,
        "sandbox_calls": None,
        "calls_by_server": None,
        "unverified_refs": None,
        "error": None,
    }
    assert incident["last_alert_at"] == max(received)
    group = fs_sre_test.collection("incident_groups").document(system).get().to_dict()
    assert group == {"incident_id": incident_id, "last_alert_at": max(received)}


def test_redelivered_alert_is_duplicate_and_still_enqueues_while_queued_it(
    store, track
):
    alert = new_alert(track, new_system(track))
    received_at = datetime.now(UTC)

    first = store.group_alert(alert, received_at=received_at)
    incident_id = first.incident_id
    track("incidents", incident_id)
    ticket = RunTicket(incident_id, "investigation", 1)
    assert first == GroupResult("created", incident_id, ticket)

    second = store.group_alert(alert, received_at=received_at + timedelta(seconds=5))
    assert second == GroupResult("duplicate", incident_id, ticket)

    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    third = store.group_alert(alert, received_at=received_at + timedelta(seconds=10))
    assert third == GroupResult("duplicate", incident_id, None)
    assert store.get(incident_id)["alert_count"] == 1


def test_all_alerts_closed_frees_the_group_it(fs_sre_test, store, track):
    system = new_system(track)
    first, second = new_alert(track, system), new_alert(track, system)
    t0 = datetime.now(UTC)

    created = store.group_alert(first, received_at=t0)
    incident_id = created.incident_id
    track("incidents", incident_id)
    ticket = RunTicket(incident_id, "investigation", 1)
    assert created == GroupResult("created", incident_id, ticket)
    joined = store.group_alert(second, received_at=t0 + timedelta(seconds=1))
    assert joined == GroupResult("joined", incident_id, ticket)

    # The investigation is still queued, so the closes carry its ticket too.
    close_first = make_alert(first.alert_id, system, state="closed")
    close_second = make_alert(second.alert_id, system, state="closed")
    assert store.group_alert(
        close_first, received_at=t0 + timedelta(seconds=60)
    ) == GroupResult("closed_updated", incident_id, ticket)
    assert store.group_alert(
        close_second, received_at=t0 + timedelta(seconds=61)
    ) == GroupResult("group_closed", incident_id, ticket)
    assert not fs_sre_test.collection("incident_groups").document(system).get().exists

    recreated = store.group_alert(
        new_alert(track, system), received_at=t0 + timedelta(seconds=120)
    )
    track("incidents", recreated.incident_id)
    assert recreated.outcome == "created"
    assert recreated.incident_id != incident_id

    # A redelivered close of the older incident leaves the newer incident's pointer.
    assert store.group_alert(
        close_second, received_at=t0 + timedelta(seconds=130)
    ) == GroupResult("closed_updated", incident_id, ticket)
    later = store.group_alert(
        new_alert(track, system), received_at=t0 + timedelta(seconds=140)
    )
    assert later == GroupResult(
        "joined",
        recreated.incident_id,
        RunTicket(recreated.incident_id, "investigation", 1),
    )


def test_manual_incident_joins_only_while_running_it(store, track):
    conversation = fresh("conv")
    track("incident_groups", f"manual:{conversation}")
    track("issue_index", "7")
    track("issue_index", "8")
    t0 = datetime.now(UTC)

    def request(issue: int, seconds: float) -> GroupResult:
        return store.open_manual(
            conversation_id=conversation,
            issue_number=issue,
            issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{issue}",
            requested_by="tester",
            received_at=t0 + timedelta(seconds=seconds),
        )

    created = request(7, 0)
    incident_id = created.incident_id
    track("incidents", incident_id)
    assert created == GroupResult(
        "created", incident_id, RunTicket(incident_id, "investigation", 1)
    )
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"

    assert request(8, 10) == GroupResult("joined", incident_id, None)
    assert store.get(incident_id)["issue_number"] == 7
    assert store.incident_for_issue(7) == incident_id
    assert store.incident_for_issue(8) is None

    store.finish_run(incident_id, "investigation", 1, "done", {})
    newer = request(7, 20)
    track("incidents", newer.incident_id)
    assert newer == GroupResult(
        "created", newer.incident_id, RunTicket(newer.incident_id, "investigation", 1)
    )
    assert newer.incident_id != incident_id
    assert store.incident_for_issue(7) == newer.incident_id

    # Queued, but past the window since the last request: a new incident again.
    late = request(7, 20 + 1801)
    track("incidents", late.incident_id)
    assert late.outcome == "created"
    assert late.incident_id not in (incident_id, newer.incident_id)


def test_new_signal_on_finished_incident_sets_notify_it(store, track):
    system = new_system(track)
    t0 = datetime.now(UTC)

    created = store.group_alert(new_alert(track, system, "http_5xx"), received_at=t0)
    incident_id = created.incident_id
    track("incidents", incident_id)
    ticket = RunTicket(incident_id, "investigation", 1)
    assert created == GroupResult("created", incident_id, ticket)

    # A new signal while the investigation is queued is investigated with it.
    queued_join = store.group_alert(
        new_alert(track, system, "duplicate_charge"),
        received_at=t0 + timedelta(seconds=10),
    )
    assert queued_join == GroupResult("joined", incident_id, ticket)

    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    store.finish_run(incident_id, "investigation", 1, "done", {})

    noticed = store.group_alert(
        new_alert(track, system, "loyalty_points_zero"),
        received_at=t0 + timedelta(seconds=100),
    )
    assert noticed == GroupResult("joined", incident_id, None, notify="loyalty_points_zero")
    repeated = store.group_alert(
        new_alert(track, system, "loyalty_points_zero"),
        received_at=t0 + timedelta(seconds=200),
    )
    assert repeated == GroupResult("joined", incident_id, None)
    assert store.get(incident_id)["signals"] == [
        "http_5xx",
        "duplicate_charge",
        "loyalty_points_zero",
    ]


def test_record_command_dedups_by_key_it(fs_sre_test, store, track):
    comment_key = "comment-991"
    delivery_key = f"delivery-{uuid.uuid4()}"
    # comment-991 is a fixed key, so clear any copy that an aborted run left behind.
    fs_sre_test.collection("commands").document(comment_key).delete()
    track("commands", comment_key)
    track("commands", delivery_key)

    assert store.record_command(comment_key, {"kind": "draft_fix"}) is True
    assert store.record_command(comment_key, {"kind": "draft_fix"}) is False
    assert store.record_command(delivery_key, {"kind": "pr_merged"}) is True
    assert store.record_command(delivery_key, {"kind": "pr_merged"}) is False


def test_claim_renew_finish_lifecycle_it(store, track):
    incident_id = open_incident(store, track)

    assert store.claim_run(incident_id, "investigation", 1, lease_s=1) == "claimed"
    assert store.claim_run(incident_id, "investigation", 1, lease_s=1) == "in_progress"
    assert store.claim_run(incident_id, "investigation", 0, lease_s=1) == "stale"

    time.sleep(1.5)
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    lease_until = store.get(incident_id)["investigation"]["lease_until"]
    assert store.renew_run(incident_id, "investigation", 1, lease_s=120) is True
    assert store.get(incident_id)["investigation"]["lease_until"] > lease_until

    store.finish_run(incident_id, "investigation", 1, "done", {})
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "finished"
    assert store.renew_run(incident_id, "investigation", 1, lease_s=60) is False


def test_expired_lease_is_reclaimed_and_rerunnable_it(store, track, caplog):
    caplog.set_level(logging.INFO, logger="sre_common.incidents")
    reclaimed = open_incident(store, track)
    rerun = open_incident(store, track)
    refixed = open_incident(store, track)

    # The same attempt's retry reclaims its dead run.
    assert store.claim_run(reclaimed, "investigation", 1, lease_s=1) == "claimed"
    dead_lease = store.get(reclaimed)["investigation"]["lease_until"]
    time.sleep(1.5)
    assert store.claim_run(reclaimed, "investigation", 1, lease_s=60) == "claimed"
    reclaims = reclaim_records(caplog)
    assert len(reclaims) == 1
    assert reclaims[0].incident_id == reclaimed
    assert reclaims[0].old_lease_until == dead_lease.isoformat()

    # A dead investigation is rerunnable, and its old attempt goes stale.
    assert store.claim_run(rerun, "investigation", 1, lease_s=1) == "claimed"
    time.sleep(1.5)
    assert store.request_rerun(rerun) == RunTicket(rerun, "investigation", 2)
    assert store.claim_run(rerun, "investigation", 1, lease_s=60) == "stale"

    # A dead fix can be requested again.
    assert store.claim_run(refixed, "investigation", 1, lease_s=60) == "claimed"
    store.finish_run(refixed, "investigation", 1, "done", {})
    assert store.request_fix(refixed, "tester") == RunTicket(refixed, "fix", 1)
    assert store.claim_run(refixed, "fix", 1, lease_s=1) == "claimed"
    time.sleep(1.5)
    assert store.request_fix(refixed, "tester") == RunTicket(refixed, "fix", 2)
    assert len(reclaim_records(caplog)) == 1


def test_request_fix_rules_it(store, track):
    incident_id = open_incident(store, track)

    assert store.request_fix(incident_id, "tester") == Rejection(
        "investigation_not_done", incident_id
    )
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    store.finish_run(incident_id, "investigation", 1, "done", {})

    assert store.request_fix(incident_id, "tester") == RunTicket(incident_id, "fix", 1)
    assert store.request_fix(incident_id, "tester") == RunTicket(incident_id, "fix", 2)
    assert store.claim_run(incident_id, "fix", 2, lease_s=60) == "claimed"
    assert store.request_fix(incident_id, "tester") == Rejection(
        "fix_in_progress", incident_id
    )

    store.finish_run(incident_id, "fix", 2, "done", {"pr_number": 12})
    exists = Rejection("fix_exists", incident_id, pr_number=12)
    assert store.request_fix(incident_id, "tester") == exists
    assert store.request_fix(incident_id, "tester") == exists


def test_request_rerun_increments_attempt_it(store, track):
    incident_id = open_incident(store, track)

    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    assert store.request_rerun(incident_id) == Rejection(
        "investigation_in_progress", incident_id
    )
    store.finish_run(incident_id, "investigation", 1, "done", {})

    assert store.request_rerun(incident_id) == RunTicket(
        incident_id, "investigation", 2
    )
    assert store.get(incident_id)["investigation"]["status"] == "queued"

    # A recorded fix PR does not block a rerun, and the rerun leaves the fix alone.
    store.update(incident_id, {"fix.status": "done", "fix.pr_number": 99})
    fix = store.get(incident_id)["fix"]
    assert store.request_rerun(incident_id) == RunTicket(
        incident_id, "investigation", 3
    )
    incident = store.get(incident_id)
    assert incident["fix"] == fix
    assert incident["fix"]["pr_number"] == 99
    assert incident["investigation"]["status"] == "queued"


def test_close_group_clears_pointer_it(fs_sre_test, store, track):
    system = new_system(track)
    created = store.group_alert(new_alert(track, system), received_at=datetime.now(UTC))
    track("incidents", created.incident_id)

    assert store.close_group(system) == created.incident_id
    assert not fs_sre_test.collection("incident_groups").document(system).get().exists
    assert store.close_group(fresh("system")) is None

    after = store.group_alert(new_alert(track, system), received_at=datetime.now(UTC))
    track("incidents", after.incident_id)
    assert after.outcome == "created"
    assert after.incident_id != created.incident_id
