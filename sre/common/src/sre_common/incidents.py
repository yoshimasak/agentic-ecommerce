"""Incident store on Firestore: alert grouping, commands and run claims.

Collections (database ``sre-state``):

- ``incidents/{incident_id}``, with ``alerts/{alert_key}`` (the normalized alert plus
  ``received_at`` and ``state``);
- ``alert_index/{alert_key}`` -> ``{incident_id, state}``;
- ``incident_groups/{group_key}`` -> ``{incident_id, last_alert_at}``;
- ``issue_index/{issue_number}`` -> ``{incident_id}``, the latest incident on the issue;
- ``commands/{dedup_key}``.

Every method is atomic: one transaction when it reads before it writes, otherwise one
write batch or a single read or write. A transaction reads every document before it
writes any, as Firestore requires.

``last_alert_at`` is the intake receive time of the latest open alert or
``/investigate`` request that created or joined the incident. Transactions write the
later of the stored value and their own, so commits in any order never move it back.
An incident counts its ``open_alerts``, so closing its last alert frees the group
without reading the other alerts.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from google.cloud import firestore

from sre_common.alerts import NormalizedAlert
from sre_common.markers import new_incident_id

logger = logging.getLogger(__name__)

Outcome = Literal[
    "created",
    "joined",
    "duplicate",
    "closed_updated",
    "closed_ignored",
    "group_closed",
    "ignored_synthetic",
]
RunKind = Literal["investigation", "fix"]
RejectionReason = Literal[
    "no_incident",
    "investigation_not_done",
    "investigation_in_progress",
    "fix_exists",
    "fix_in_progress",
]
ClaimResult = Literal["claimed", "in_progress", "stale", "finished", "missing"]
FinishStatus = Literal["done", "failed"]

# A transaction that lost a race is retried. Under optimistic concurrency (the
# Enterprise databases) the losing commit aborts; under pessimistic locking (the
# emulator) contending transactions time out on each other's locks, after about 2 s.
# The client's default of 5 immediate attempts does not outlast a 10-alert storm on
# one group document, so each retry first waits a random, growing delay and the
# contenders spread out instead of colliding again. The cap lets that window grow
# well past a lock timeout.
MAX_TXN_ATTEMPTS = 25
RETRY_BASE_S = 0.05
RETRY_CAP_S = 8.0


@dataclass(frozen=True)
class RunTicket:
    """An investigation or fix attempt to enqueue."""

    incident_id: str
    kind: RunKind
    attempt: int

    @property
    def task_id(self) -> str:
        return f"{self.kind}-{self.incident_id}-a{self.attempt}"

    @property
    def path(self) -> str:
        return "/investigations" if self.kind == "investigation" else "/fixes"


@dataclass(frozen=True)
class GroupResult:
    """What grouping an alert or opening a manual incident did."""

    outcome: Outcome
    incident_id: str | None
    enqueue: RunTicket | None
    notify: str | None = None


@dataclass(frozen=True)
class Rejection:
    """Why a rerun or fix request starts nothing."""

    reason: RejectionReason
    incident_id: str | None
    pr_number: int | None = None


def decide_group(
    *,
    alert: NormalizedAlert,
    indexed_incident_id: str | None,
    group: dict | None,
    window_s: int,
    received_at: datetime,
) -> Outcome:
    """Decide how an alert groups. Pure; the first matching rule wins."""
    if alert.synthetic:
        return "ignored_synthetic"
    if alert.state == "closed":
        return "closed_updated" if indexed_incident_id is not None else "closed_ignored"
    if indexed_incident_id is not None:
        return "duplicate"
    last_alert_at = group.get("last_alert_at") if group else None
    if (
        last_alert_at is not None
        and (received_at - last_alert_at).total_seconds() <= window_s
    ):
        return "joined"
    return "created"


class IncidentStore(Protocol):
    def group_alert(
        self, alert: NormalizedAlert, *, received_at: datetime
    ) -> GroupResult: ...

    def open_manual(
        self,
        *,
        conversation_id: str,
        issue_number: int,
        issue_url: str,
        requested_by: str,
        received_at: datetime,
    ) -> GroupResult: ...

    def record_command(self, key: str, command: dict) -> bool: ...

    def get(self, incident_id: str) -> dict | None: ...

    def alerts(self, incident_id: str) -> list[dict]: ...

    def incident_for_issue(self, issue_number: int) -> str | None: ...

    def set_issue(
        self, incident_id: str, issue_number: int, issue_url: str
    ) -> None: ...

    def update(self, incident_id: str, fields: dict) -> None: ...

    def request_rerun(self, incident_id: str) -> RunTicket | Rejection: ...

    def request_fix(
        self, incident_id: str, requested_by: str
    ) -> RunTicket | Rejection: ...

    def claim_run(
        self, incident_id: str, kind: RunKind, attempt: int, lease_s: int
    ) -> ClaimResult: ...

    def renew_run(
        self, incident_id: str, kind: RunKind, attempt: int, lease_s: int
    ) -> bool: ...

    def finish_run(
        self,
        incident_id: str,
        kind: RunKind,
        attempt: int,
        status: FinishStatus,
        run_fields: dict,
    ) -> None: ...

    def close_group(self, group_key: str) -> str | None: ...

    def seed_drill(
        self, *, issue_number: int, issue_url: str, evidence: dict
    ) -> str: ...


def _read(
    transaction: firestore.Transaction, ref: firestore.DocumentReference
) -> dict | None:
    """The document's data as read in ``transaction``; ``None`` when it is missing."""
    return ref.get(transaction=transaction).to_dict()


def _live(run: dict, now: datetime) -> bool:
    """A run is live while it is ``running`` and its lease has not run out."""
    lease_until = run.get("lease_until")
    return (
        run.get("status") == "running" and lease_until is not None and lease_until > now
    )


def _later(stored: datetime | None, received_at: datetime) -> datetime:
    return received_at if stored is None else max(stored, received_at)


def _ticket(incident_id: str, incident: dict) -> RunTicket | None:
    """The current investigation ticket while it is queued, so a lost enqueue heals."""
    investigation = incident["investigation"]
    if investigation["status"] != "queued":
        return None
    return RunTicket(incident_id, "investigation", investigation["attempt"])


def _services(alert: NormalizedAlert) -> list[str]:
    service = alert.resource_labels.get("service_name")
    return [service] if service else []


def _new_incident(
    *,
    incident_id: str,
    group_key: str | None,
    trigger: Literal["alert", "manual", "drill"],
    opened_at: datetime,
    delivery: Literal["issue_body", "comment"],
    alert_count: int = 0,
    open_alerts: int = 0,
    signals: list[str] | None = None,
    services: list[str] | None = None,
    conversation_id: str | None = None,
    requested_by: str | None = None,
    issue_number: int | None = None,
    issue_url: str | None = None,
    investigation_status: Literal["queued", "done"] = "queued",
    evidence_draft: dict | None = None,
) -> dict:
    return {
        "incident_id": incident_id,
        "group_key": group_key,
        "trigger": trigger,
        "opened_at": opened_at,
        "last_alert_at": opened_at,
        "alert_count": alert_count,
        "open_alerts": open_alerts,
        "signals": signals or [],
        "services": services or [],
        "conversation_id": conversation_id,
        "requested_by": requested_by,
        "issue_number": issue_number,
        "issue_url": issue_url,
        "delivery": delivery,
        "primary": {"service": None, "revision": None, "sha": None},
        "investigation": {
            "status": investigation_status,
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
        },
        "evidence": {"draft": evidence_draft, "checks": []},
        "fix": {
            "status": "none",
            "attempt": 0,
            "requested_by": None,
            "pr_number": None,
            "pr_url": None,
            "draft": None,
            "error": None,
        },
        "knowledge": {
            "record": None,
            "graph_incident_id": None,
            "recorded_at": None,
            "resolved_recorded_at": None,
        },
    }


class FirestoreIncidentStore:
    """``IncidentStore`` on Firestore. Leases are set and checked with ``clock``."""

    def __init__(
        self,
        client: firestore.Client,
        *,
        window_s: int = 1800,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.window_s = window_s
        self.clock = clock or (lambda: datetime.now(UTC))
        self._sleep = time.sleep

    def _incident_ref(self, incident_id: str) -> firestore.DocumentReference:
        return self.client.collection("incidents").document(incident_id)

    def _group_ref(self, group_key: str) -> firestore.DocumentReference:
        return self.client.collection("incident_groups").document(group_key)

    def _index_ref(self, alert_key: str) -> firestore.DocumentReference:
        return self.client.collection("alert_index").document(alert_key)

    def _issue_ref(self, issue_number: int) -> firestore.DocumentReference:
        return self.client.collection("issue_index").document(str(issue_number))

    def _transact[T](self, fn: Callable[[firestore.Transaction], T]) -> T:
        """Run ``fn`` in one transaction and return its result.

        The client retries an aborted commit up to ``MAX_TXN_ATTEMPTS`` times; each
        retry waits a full-jitter, capped exponential delay before it reads again.
        The transactional wrapper keeps per-run state, so each call makes its own.
        """
        attempts = 0

        def attempt(transaction: firestore.Transaction) -> T:
            nonlocal attempts
            if attempts:
                cap = min(RETRY_CAP_S, RETRY_BASE_S * 2**attempts)
                self._sleep(random.uniform(0, cap))
            attempts += 1
            return fn(transaction)

        transaction = self.client.transaction(max_attempts=MAX_TXN_ATTEMPTS)
        return firestore.transactional(attempt)(transaction)

    # Grouping

    def group_alert(
        self, alert: NormalizedAlert, *, received_at: datetime
    ) -> GroupResult:
        index_ref = self._index_ref(alert.alert_key)
        group_ref = self._group_ref(alert.group_key)

        def grouped(transaction: firestore.Transaction) -> GroupResult:
            index = _read(transaction, index_ref)
            group = _read(transaction, group_ref)
            indexed_id = index["incident_id"] if index else None
            outcome = decide_group(
                alert=alert,
                indexed_incident_id=indexed_id,
                group=group,
                window_s=self.window_s,
                received_at=received_at,
            )
            if outcome in ("ignored_synthetic", "closed_ignored"):
                return GroupResult(outcome, None, None)
            if outcome in ("duplicate", "closed_updated"):
                incident_ref = self._incident_ref(indexed_id)
                incident = _read(transaction, incident_ref)
                if incident is None:
                    return GroupResult(outcome, indexed_id, None)
                if outcome == "duplicate":
                    return GroupResult(
                        outcome, indexed_id, _ticket(indexed_id, incident)
                    )
                return self._close_alert(
                    transaction, alert, index, incident_ref, incident, group_ref, group
                )
            if outcome == "joined":
                incident_ref = self._incident_ref(group["incident_id"])
                incident = _read(transaction, incident_ref)
                if incident is not None:
                    return self._join_alert(
                        transaction,
                        alert,
                        received_at,
                        incident_ref,
                        incident,
                        group_ref,
                        group,
                    )
                # The pointer names an incident that no longer exists: start anew.
            return self._create_alert_incident(
                transaction, alert, received_at, group_ref
            )

        return self._transact(grouped)

    def _write_alert(
        self,
        transaction: firestore.Transaction,
        alert: NormalizedAlert,
        received_at: datetime,
        incident_ref: firestore.DocumentReference,
    ) -> None:
        alert_doc = alert.model_dump()
        alert_doc.update(received_at=received_at, state=alert.state)
        transaction.set(
            incident_ref.collection("alerts").document(alert.alert_key), alert_doc
        )
        transaction.set(
            self._index_ref(alert.alert_key),
            {"incident_id": incident_ref.id, "state": alert.state},
        )

    def _create_alert_incident(
        self,
        transaction: firestore.Transaction,
        alert: NormalizedAlert,
        received_at: datetime,
        group_ref: firestore.DocumentReference,
    ) -> GroupResult:
        incident_id = new_incident_id(received_at)
        incident_ref = self._incident_ref(incident_id)
        transaction.create(
            incident_ref,
            _new_incident(
                incident_id=incident_id,
                group_key=alert.group_key,
                trigger="alert",
                opened_at=received_at,
                delivery="issue_body",
                alert_count=1,
                open_alerts=1,
                signals=[alert.signal],
                services=_services(alert),
            ),
        )
        self._write_alert(transaction, alert, received_at, incident_ref)
        transaction.set(
            group_ref, {"incident_id": incident_id, "last_alert_at": received_at}
        )
        return GroupResult(
            "created", incident_id, RunTicket(incident_id, "investigation", 1)
        )

    def _join_alert(
        self,
        transaction: firestore.Transaction,
        alert: NormalizedAlert,
        received_at: datetime,
        incident_ref: firestore.DocumentReference,
        incident: dict,
        group_ref: firestore.DocumentReference,
        group: dict,
    ) -> GroupResult:
        incident_id = incident_ref.id
        new_signal = alert.signal not in incident["signals"]
        updates = {
            "alert_count": firestore.Increment(1),
            "open_alerts": firestore.Increment(1),
            "last_alert_at": _later(incident.get("last_alert_at"), received_at),
            "signals": firestore.ArrayUnion([alert.signal]),
        }
        if services := _services(alert):
            updates["services"] = firestore.ArrayUnion(services)
        transaction.update(incident_ref, updates)
        transaction.update(
            group_ref,
            {"last_alert_at": _later(group.get("last_alert_at"), received_at)},
        )
        self._write_alert(transaction, alert, received_at, incident_ref)
        # A new signal on a finished investigation would otherwise never be shown.
        finished = incident["investigation"]["status"] in ("done", "failed")
        notify = alert.signal if new_signal and finished else None
        return GroupResult(
            "joined", incident_id, _ticket(incident_id, incident), notify
        )

    def _close_alert(
        self,
        transaction: firestore.Transaction,
        alert: NormalizedAlert,
        index: dict,
        incident_ref: firestore.DocumentReference,
        incident: dict,
        group_ref: firestore.DocumentReference,
        group: dict | None,
    ) -> GroupResult:
        incident_id = incident_ref.id
        open_alerts = incident.get("open_alerts", 0)
        # A redelivered close finds the alert closed already and changes nothing.
        if index.get("state") == "open":
            open_alerts -= 1
            transaction.update(
                incident_ref.collection("alerts").document(alert.alert_key),
                {"state": "closed", "ended_at": alert.ended_at},
            )
            transaction.update(self._index_ref(alert.alert_key), {"state": "closed"})
            transaction.update(incident_ref, {"open_alerts": firestore.Increment(-1)})
        enqueue = _ticket(incident_id, incident)
        # Only the pointed incident frees the group; a newer one keeps its pointer.
        if (
            open_alerts <= 0
            and group is not None
            and group.get("incident_id") == incident_id
        ):
            transaction.delete(group_ref)
            return GroupResult("group_closed", incident_id, enqueue)
        return GroupResult("closed_updated", incident_id, enqueue)

    def open_manual(
        self,
        *,
        conversation_id: str,
        issue_number: int,
        issue_url: str,
        requested_by: str,
        received_at: datetime,
    ) -> GroupResult:
        group_key = f"manual:{conversation_id}"
        group_ref = self._group_ref(group_key)

        def opened(transaction: firestore.Transaction) -> GroupResult:
            group = _read(transaction, group_ref)
            incident_ref = self._incident_ref(group["incident_id"]) if group else None
            incident = _read(transaction, incident_ref) if incident_ref else None
            if incident is not None and self._joinable(incident, group, received_at):
                # The incident keeps its own thread: issue and issue_index stay put.
                transaction.update(
                    incident_ref,
                    {
                        "alert_count": firestore.Increment(1),
                        "last_alert_at": _later(
                            incident.get("last_alert_at"), received_at
                        ),
                    },
                )
                transaction.update(
                    group_ref,
                    {"last_alert_at": _later(group.get("last_alert_at"), received_at)},
                )
                return GroupResult(
                    "joined", incident_ref.id, _ticket(incident_ref.id, incident)
                )
            incident_id = new_incident_id(received_at)
            transaction.create(
                self._incident_ref(incident_id),
                _new_incident(
                    incident_id=incident_id,
                    group_key=group_key,
                    trigger="manual",
                    opened_at=received_at,
                    delivery="comment",
                    alert_count=1,
                    conversation_id=conversation_id,
                    requested_by=requested_by,
                    issue_number=issue_number,
                    issue_url=issue_url,
                ),
            )
            transaction.set(
                group_ref, {"incident_id": incident_id, "last_alert_at": received_at}
            )
            transaction.set(self._issue_ref(issue_number), {"incident_id": incident_id})
            return GroupResult(
                "created", incident_id, RunTicket(incident_id, "investigation", 1)
            )

        return self._transact(opened)

    def _joinable(self, incident: dict, group: dict, received_at: datetime) -> bool:
        """Join while the investigation is queued or live and the window is open."""
        investigation = incident["investigation"]
        active = investigation["status"] == "queued" or _live(
            investigation, self.clock()
        )
        last = group.get("last_alert_at")
        return (
            active
            and last is not None
            and (received_at - last).total_seconds() <= self.window_s
        )

    def close_group(self, group_key: str) -> str | None:
        group_ref = self._group_ref(group_key)

        def closed(transaction: firestore.Transaction) -> str | None:
            group = _read(transaction, group_ref)
            if group is None:
                return None
            transaction.delete(group_ref)
            return group["incident_id"]

        return self._transact(closed)

    # Commands, reads and simple writes

    def record_command(self, key: str, command: dict) -> bool:
        command_ref = self.client.collection("commands").document(key)

        def recorded(transaction: firestore.Transaction) -> bool:
            if _read(transaction, command_ref) is not None:
                return False
            transaction.set(command_ref, command)
            return True

        return self._transact(recorded)

    def get(self, incident_id: str) -> dict | None:
        return self._incident_ref(incident_id).get().to_dict()

    def alerts(self, incident_id: str) -> list[dict]:
        alerts_ref = self._incident_ref(incident_id).collection("alerts")
        return [doc.to_dict() for doc in alerts_ref.stream()]

    def incident_for_issue(self, issue_number: int) -> str | None:
        index = self._issue_ref(issue_number).get().to_dict()
        return index["incident_id"] if index else None

    def set_issue(self, incident_id: str, issue_number: int, issue_url: str) -> None:
        batch = self.client.batch()
        batch.update(
            self._incident_ref(incident_id),
            {"issue_number": issue_number, "issue_url": issue_url},
        )
        batch.set(self._issue_ref(issue_number), {"incident_id": incident_id})
        batch.commit()

    def update(self, incident_id: str, fields: dict) -> None:
        self._incident_ref(incident_id).update(fields)

    def seed_drill(self, *, issue_number: int, issue_url: str, evidence: dict) -> str:
        now = self.clock()
        incident_id = new_incident_id(now)
        batch = self.client.batch()
        batch.create(
            self._incident_ref(incident_id),
            _new_incident(
                incident_id=incident_id,
                group_key=None,
                trigger="drill",
                opened_at=now,
                delivery="comment",
                issue_number=issue_number,
                issue_url=issue_url,
                investigation_status="done",
                evidence_draft=evidence,
            ),
        )
        batch.set(self._issue_ref(issue_number), {"incident_id": incident_id})
        batch.commit()
        return incident_id

    # Requests

    def _requeue(
        self,
        transaction: firestore.Transaction,
        incident_ref: firestore.DocumentReference,
        incident: dict,
        kind: RunKind,
        **fields: object,
    ) -> RunTicket:
        """Queue the next attempt; the queued attempt it supersedes claims ``stale``."""
        attempt = incident[kind]["attempt"] + 1
        reset = {
            "attempt": attempt,
            "status": "queued",
            "lease_until": None,
            "started_at": None,
            "finished_at": None,
            "duration_s": None,
            "error": None,
            **fields,
        }
        transaction.update(
            incident_ref, {f"{kind}.{name}": value for name, value in reset.items()}
        )
        return RunTicket(incident_ref.id, kind, attempt)

    def request_rerun(self, incident_id: str) -> RunTicket | Rejection:
        incident_ref = self._incident_ref(incident_id)

        def rerun(transaction: firestore.Transaction) -> RunTicket | Rejection:
            incident = _read(transaction, incident_ref)
            if incident is None:
                return Rejection("no_incident", None)
            now = self.clock()
            if _live(incident["investigation"], now):
                return Rejection("investigation_in_progress", incident_id)
            if _live(incident["fix"], now):
                return Rejection("fix_in_progress", incident_id)
            # A fix PR does not block a rerun, and the rerun leaves the fix alone.
            return self._requeue(transaction, incident_ref, incident, "investigation")

        return self._transact(rerun)

    def request_fix(self, incident_id: str, requested_by: str) -> RunTicket | Rejection:
        incident_ref = self._incident_ref(incident_id)

        def fix(transaction: firestore.Transaction) -> RunTicket | Rejection:
            incident = _read(transaction, incident_ref)
            if incident is None:
                return Rejection("no_incident", None)
            if incident["investigation"]["status"] != "done":
                return Rejection("investigation_not_done", incident_id)
            pr_number = incident["fix"].get("pr_number")
            if pr_number is not None:
                return Rejection("fix_exists", incident_id, pr_number)
            if _live(incident["fix"], self.clock()):
                return Rejection("fix_in_progress", incident_id)
            return self._requeue(
                transaction, incident_ref, incident, "fix", requested_by=requested_by
            )

        return self._transact(fix)

    # Run lifecycle

    def claim_run(
        self, incident_id: str, kind: RunKind, attempt: int, lease_s: int
    ) -> ClaimResult:
        incident_ref = self._incident_ref(incident_id)

        def claim(
            transaction: firestore.Transaction,
        ) -> tuple[ClaimResult, datetime | None]:
            incident = _read(transaction, incident_ref)
            if incident is None:
                return "missing", None
            run = incident[kind]
            # A fix that was never requested has no attempt to claim.
            if attempt != run["attempt"] or run["status"] == "none":
                return "stale", None
            if run["status"] in ("done", "failed"):
                return "finished", None
            now = self.clock()
            if _live(run, now):
                return "in_progress", None
            updates = {
                f"{kind}.status": "running",
                f"{kind}.lease_until": now + timedelta(seconds=lease_s),
            }
            if run.get("started_at") is None:
                updates[f"{kind}.started_at"] = now
            transaction.update(incident_ref, updates)
            # A running run with an expired lease is dead: this claim reclaims it.
            dead_lease = run.get("lease_until") if run["status"] == "running" else None
            return "claimed", dead_lease

        result, dead_lease = self._transact(claim)
        # Logged once the claim has committed, never per retried attempt.
        if dead_lease is not None:
            logger.info(
                "run_reclaimed",
                extra={
                    "incident_id": incident_id,
                    "kind": kind,
                    "attempt": attempt,
                    "old_lease_until": dead_lease.isoformat(),
                },
            )
        return result

    def renew_run(
        self, incident_id: str, kind: RunKind, attempt: int, lease_s: int
    ) -> bool:
        incident_ref = self._incident_ref(incident_id)

        def renew(transaction: firestore.Transaction) -> bool:
            incident = _read(transaction, incident_ref)
            if incident is None:
                return False
            run = incident[kind]
            if run["attempt"] != attempt or run["status"] != "running":
                return False
            transaction.update(
                incident_ref,
                {f"{kind}.lease_until": self.clock() + timedelta(seconds=lease_s)},
            )
            return True

        return self._transact(renew)

    def finish_run(
        self,
        incident_id: str,
        kind: RunKind,
        attempt: int,
        status: FinishStatus,
        run_fields: dict,
    ) -> None:
        incident_ref = self._incident_ref(incident_id)

        def finish(transaction: firestore.Transaction) -> None:
            incident = _read(transaction, incident_ref)
            if incident is None or incident[kind]["attempt"] != attempt:
                return
            now = self.clock()
            updates: dict[str, object] = {
                f"{kind}.status": status,
                f"{kind}.finished_at": now,
            }
            started_at = incident[kind].get("started_at")
            if started_at is not None:
                updates[f"{kind}.duration_s"] = (now - started_at).total_seconds()
            updates.update(
                {f"{kind}.{name}": value for name, value in run_fields.items()}
            )
            transaction.update(incident_ref, updates)

        self._transact(finish)
