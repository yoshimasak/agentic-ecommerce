"""FirestoreIncidentStore through the real client classes, over an in-memory API.

Each test runs the store's real transaction and write-batch code without a database.
The integration tests cover the server side.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fake_firestore import fake_client
from google.api_core import exceptions

from sre_common.alerts import NormalizedAlert
from sre_common.incidents import (
    RETRY_BASE_S,
    RETRY_CAP_S,
    FirestoreIncidentStore,
    GroupResult,
    Rejection,
    RunTicket,
)

T0 = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_alert(
    alert_id: str,
    *,
    system: str = "cymbal-shop",
    signal: str = "http_5xx",
    state: str = "open",
    service: str = "shop-api",
) -> NormalizedAlert:
    return NormalizedAlert(
        source="cloud_monitoring",
        alert_id=alert_id,
        state=state,
        system=system,
        signal=signal,
        policy="policy",
        severity="CRITICAL",
        started_at=T0,
        ended_at=at(600) if state == "closed" else None,
        summary="summary",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={"service_name": service},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=1.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def waits() -> list[float]:
    return []


@pytest.fixture
def fake_store(clock, waits):
    client, fake = fake_client()
    store = FirestoreIncidentStore(client, clock=clock)
    store._sleep = waits.append  # record retry backoff instead of sleeping
    return store, fake


@pytest.fixture
def store(fake_store) -> FirestoreIncidentStore:
    return fake_store[0]


def pointer(store: FirestoreIncidentStore, group_key: str) -> dict | None:
    return (
        store.client.collection("incident_groups").document(group_key).get().to_dict()
    )


def test_alert_lifecycle_runs_real_transactions(store):
    created = store.group_alert(make_alert("a"), received_at=at(0))
    incident_id = created.incident_id
    ticket = RunTicket(incident_id, "investigation", 1)
    assert created == GroupResult("created", incident_id, ticket)

    other = make_alert("b", signal="duplicate_charge", service="shop-worker")
    assert store.group_alert(other, received_at=at(60)) == GroupResult(
        "joined", incident_id, ticket
    )
    assert store.group_alert(make_alert("a"), received_at=at(61)) == GroupResult(
        "duplicate", incident_id, ticket
    )
    incident = store.get(incident_id)
    assert incident["alert_count"] == 2
    assert incident["open_alerts"] == 2
    assert incident["signals"] == ["http_5xx", "duplicate_charge"]
    assert incident["services"] == ["shop-api", "shop-worker"]
    assert incident["last_alert_at"] == at(60)
    assert pointer(store, "cymbal-shop") == {
        "incident_id": incident_id,
        "last_alert_at": at(60),
    }

    close_a = make_alert("a", state="closed")
    assert store.group_alert(close_a, received_at=at(600)) == GroupResult(
        "closed_updated", incident_id, ticket
    )
    # A redelivered close counts nothing, so the other open alert keeps the group.
    assert store.group_alert(close_a, received_at=at(601)) == GroupResult(
        "closed_updated", incident_id, ticket
    )
    assert store.get(incident_id)["open_alerts"] == 1

    close_b = make_alert("b", signal="duplicate_charge", state="closed")
    assert store.group_alert(close_b, received_at=at(660)) == GroupResult(
        "group_closed", incident_id, ticket
    )
    assert pointer(store, "cymbal-shop") is None
    states = {alert["alert_id"]: alert["state"] for alert in store.alerts(incident_id)}
    assert states == {"a": "closed", "b": "closed"}
    assert store.get(incident_id)["last_alert_at"] == at(60)

    after = store.group_alert(make_alert("c"), received_at=at(700))
    assert after.outcome == "created"
    assert after.incident_id != incident_id


def test_alert_committed_late_never_moves_last_alert_at_back(store):
    created = store.group_alert(make_alert("a"), received_at=at(100))
    # Received first but committed second, as concurrent transactions can.
    store.group_alert(make_alert("b"), received_at=at(40))
    assert pointer(store, "cymbal-shop")["last_alert_at"] == at(100)
    assert store.get(created.incident_id)["last_alert_at"] == at(100)


def test_close_after_the_window_keeps_the_newer_incidents_pointer(store):
    older = store.group_alert(make_alert("a"), received_at=at(0)).incident_id
    newer = store.group_alert(make_alert("b"), received_at=at(1801)).incident_id
    assert newer != older

    closed = store.group_alert(make_alert("a", state="closed"), received_at=at(1900))
    assert closed == GroupResult(
        "closed_updated", older, RunTicket(older, "investigation", 1)
    )
    assert pointer(store, "cymbal-shop")["incident_id"] == newer
    joined = store.group_alert(make_alert("c"), received_at=at(1950))
    assert (joined.outcome, joined.incident_id) == ("joined", newer)


def test_redelivered_close_keeps_the_newer_incidents_pointer(store):
    older = store.group_alert(make_alert("a"), received_at=at(0)).incident_id
    close_a = make_alert("a", state="closed")
    assert store.group_alert(close_a, received_at=at(60)).outcome == "group_closed"
    newer = store.group_alert(make_alert("b"), received_at=at(120)).incident_id
    assert newer != older

    redelivered = store.group_alert(close_a, received_at=at(180))
    assert (redelivered.outcome, redelivered.incident_id) == ("closed_updated", older)
    assert pointer(store, "cymbal-shop")["incident_id"] == newer
    joined = store.group_alert(make_alert("c"), received_at=at(240))
    assert (joined.outcome, joined.incident_id) == ("joined", newer)


def test_open_manual_joins_only_while_queued_or_live_inside_the_window(store, clock):
    def request(
        issue: int, seconds: float, conversation: str = "conv-1"
    ) -> GroupResult:
        return store.open_manual(
            conversation_id=conversation,
            issue_number=issue,
            issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{issue}",
            requested_by="tester",
            received_at=at(seconds),
        )

    first = request(7, 0)
    incident_id = first.incident_id
    ticket = RunTicket(incident_id, "investigation", 1)
    assert first == GroupResult("created", incident_id, ticket)
    assert request(8, 10) == GroupResult("joined", incident_id, ticket)
    incident = store.get(incident_id)
    assert (incident["trigger"], incident["delivery"], incident["issue_number"]) == (
        "manual",
        "comment",
        7,
    )
    assert incident["last_alert_at"] == at(10)
    assert store.incident_for_issue(7) == incident_id
    assert store.incident_for_issue(8) is None

    assert store.claim_run(incident_id, "investigation", 1, lease_s=120) == "claimed"
    assert request(8, 20) == GroupResult("joined", incident_id, None)
    outside = request(9, 20 + 1801)
    assert outside.outcome == "created"
    assert outside.incident_id != incident_id

    dead = request(10, 0, conversation="conv-2").incident_id
    assert store.claim_run(dead, "investigation", 1, lease_s=1) == "claimed"
    clock.advance(2)
    after_dead = request(11, 30, conversation="conv-2")
    assert after_dead.outcome == "created"
    assert after_dead.incident_id != dead


def test_claim_renew_and_finish_follow_the_attempt(store, clock):
    incident_id = store.group_alert(make_alert("a"), received_at=at(0)).incident_id

    assert store.claim_run("inc-missing", "investigation", 1, lease_s=60) == "missing"
    # A fix that was never requested has nothing to claim.
    assert store.claim_run(incident_id, "fix", 0, lease_s=60) == "stale"
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "in_progress"
    assert store.claim_run(incident_id, "investigation", 2, lease_s=60) == "stale"

    clock.advance(30)
    assert store.renew_run(incident_id, "investigation", 1, lease_s=60) is True
    assert store.get(incident_id)["investigation"]["lease_until"] == at(90)
    assert store.renew_run(incident_id, "investigation", 2, lease_s=60) is False
    assert store.request_rerun(incident_id) == Rejection(
        "investigation_in_progress", incident_id
    )

    clock.advance(30)
    store.finish_run(incident_id, "investigation", 1, "done", {"model": "m"})
    investigation = store.get(incident_id)["investigation"]
    assert investigation["status"] == "done"
    assert (investigation["started_at"], investigation["finished_at"]) == (T0, at(60))
    assert (investigation["duration_s"], investigation["model"]) == (60.0, "m")
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "finished"
    assert store.renew_run(incident_id, "investigation", 1, lease_s=60) is False

    assert store.request_rerun(incident_id) == RunTicket(
        incident_id, "investigation", 2
    )
    investigation = store.get(incident_id)["investigation"]
    assert (investigation["status"], investigation["lease_until"]) == ("queued", None)
    assert (investigation["started_at"], investigation["finished_at"]) == (None, None)
    clock.advance(10)
    assert store.claim_run(incident_id, "investigation", 2, lease_s=60) == "claimed"
    assert store.get(incident_id)["investigation"]["started_at"] == at(70)


def test_reclaim_is_logged_once_after_its_commit(fake_store, clock, caplog):
    store, fake = fake_store
    caplog.set_level(logging.INFO, logger="sre_common.incidents")
    incident_id = store.group_alert(make_alert("a"), received_at=at(0)).incident_id
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"

    clock.advance(61)
    fake.abort_commits = 2
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    reclaims = [r for r in caplog.records if r.getMessage() == "run_reclaimed"]
    assert len(reclaims) == 1
    assert reclaims[0].old_lease_until == at(60).isoformat()
    assert store.get(incident_id)["investigation"]["started_at"] == T0


def test_transactions_outlast_the_aborts_of_a_storm_with_backoff(fake_store, waits):
    store, fake = fake_store
    # One of ten concurrent alerts can lose nine races before it commits.
    fake.abort_commits = 10
    assert store.group_alert(make_alert("a"), received_at=at(0)).outcome == "created"
    assert fake.commit_calls == 11
    assert len(waits) == 10
    caps = [min(RETRY_CAP_S, RETRY_BASE_S * 2**retry) for retry in range(1, 11)]
    assert all(0 <= wait <= cap for wait, cap in zip(waits, caps, strict=True))


def test_fix_requests_commands_and_close_group(store):
    incident_id = store.group_alert(make_alert("a"), received_at=at(0)).incident_id
    assert store.request_fix("inc-missing", "tester") == Rejection("no_incident", None)
    assert store.request_rerun("inc-missing") == Rejection("no_incident", None)
    assert store.request_fix(incident_id, "tester") == Rejection(
        "investigation_not_done", incident_id
    )
    assert store.claim_run(incident_id, "investigation", 1, lease_s=60) == "claimed"
    store.finish_run(incident_id, "investigation", 1, "done", {})

    assert store.request_fix(incident_id, "alice") == RunTicket(incident_id, "fix", 1)
    assert store.request_fix(incident_id, "bob") == RunTicket(incident_id, "fix", 2)
    assert store.claim_run(incident_id, "fix", 1, lease_s=60) == "stale"
    assert store.claim_run(incident_id, "fix", 2, lease_s=60) == "claimed"
    assert store.request_fix(incident_id, "alice") == Rejection(
        "fix_in_progress", incident_id
    )
    assert store.request_rerun(incident_id) == Rejection("fix_in_progress", incident_id)
    store.finish_run(incident_id, "fix", 2, "done", {"pr_number": 12})
    assert store.request_fix(incident_id, "alice") == Rejection(
        "fix_exists", incident_id, pr_number=12
    )
    assert store.request_rerun(incident_id) == RunTicket(
        incident_id, "investigation", 2
    )
    fix = store.get(incident_id)["fix"]
    assert (fix["status"], fix["pr_number"], fix["requested_by"]) == ("done", 12, "bob")

    assert store.record_command("comment-991", {"kind": "draft_fix"}) is True
    assert store.record_command("comment-991", {"kind": "draft_fix"}) is False
    assert store.close_group("cymbal-shop") == incident_id
    assert store.close_group("cymbal-shop") is None


def test_set_issue_and_seed_drill_write_the_issue_index_atomically(store):
    with pytest.raises(exceptions.NotFound):
        store.set_issue(
            "inc-missing", 4, "https://github.com/yoshimasak/agentic-ecommerce/issues/4"
        )
    assert store.incident_for_issue(4) is None

    incident_id = store.group_alert(make_alert("a"), received_at=at(0)).incident_id
    store.set_issue(
        incident_id, 4, "https://github.com/yoshimasak/agentic-ecommerce/issues/4"
    )
    assert store.get(incident_id)["issue_number"] == 4
    assert store.incident_for_issue(4) == incident_id

    evidence = {"hypotheses": [{"kind": "unknown"}]}
    drill_id = store.seed_drill(
        issue_number=5,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/5",
        evidence=evidence,
    )
    drill = store.get(drill_id)
    assert (drill["trigger"], drill["delivery"]) == ("drill", "comment")
    assert drill["investigation"]["status"] == "done"
    assert drill["evidence"] == {"draft": evidence, "checks": []}
    assert store.incident_for_issue(5) == drill_id
    assert store.request_fix(drill_id, "tester") == RunTicket(drill_id, "fix", 1)
