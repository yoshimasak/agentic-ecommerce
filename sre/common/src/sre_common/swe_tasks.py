"""SWE エージェントの Issue 実装タスク状態ストア（Firestore ``sre-state`` DB の ``swe_tasks`` コレクション）。

1 つの GitHub Issue（``swe-issue-<issue_number>``）につき同時に走る実装タスクは最大 1 件に制限し、
以下の排他ルールをトランザクションで保証する:
- ``swe-agent`` ラベル付きでの Issue 新規作成時には GitHub から ``opened`` と ``labeled`` の 2 つの
  Webhook がほぼ同時に届くため、既に ``queued`` / 生存リース付き ``running`` / 完了済み PR ありの
  場合はラベル起点の重複起動を ``already_active`` / ``already_done`` として静かにスキップする。
- ``/implement`` コメント起点の場合は、実行中でなければ ``attempt`` を 1 増やして再実行（ブランチ更新）を許可する。
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from google.cloud import firestore

from sre_common.incidents import ClaimResult, FinishStatus
from sre_common.markers import swe_task_id

logger = logging.getLogger(__name__)

TriggerSource = Literal["label", "comment"]
SweRejectionReason = Literal["in_progress", "already_active", "already_done"]

MAX_TXN_ATTEMPTS = 15
RETRY_BASE_S = 0.05
RETRY_CAP_S = 4.0


@dataclass(frozen=True)
class SweTaskTicket:
    """Cloud Tasks ``swe-work`` キューへ投入する SWE 実装実行チケット。"""

    task_id: str
    issue_number: int
    attempt: int

    @property
    def cloud_task_id(self) -> str:
        return f"implement-{self.task_id}-a{self.attempt}"

    @property
    def path(self) -> str:
        return "/tasks"


@dataclass(frozen=True)
class SweRejection:
    """SWE タスクを起動しない理由。"""

    reason: SweRejectionReason
    task_id: str
    pr_number: int | None = None


def _live_lease(doc: dict, now: datetime) -> bool:
    """タスクが ``running`` かつリース有効期限内であるか判定する。"""
    if doc.get("status") != "running":
        return False
    lease = doc.get("lease_until")
    if not isinstance(lease, datetime):
        return False
    if lease.tzinfo is None:
        lease = lease.replace(tzinfo=UTC)
    return lease > now


def _new_swe_task(
    *,
    task_id: str,
    issue_number: int,
    issue_url: str,
    requested_by: str,
    trigger_source: TriggerSource,
    now: datetime,
) -> dict[str, object]:
    return {
        "task_id": task_id,
        "issue_number": issue_number,
        "issue_url": issue_url,
        "requested_by": requested_by,
        "trigger_source": trigger_source,
        "created_at": now,
        "updated_at": now,
        "status": "queued",
        "attempt": 1,
        "lease_until": None,
        "started_at": None,
        "finished_at": None,
        "duration_s": None,
        "pr_number": None,
        "pr_url": None,
        "draft": None,
        "error": None,
    }


class SweTaskStore(Protocol):
    def request_implement(
        self,
        *,
        issue_number: int,
        issue_url: str,
        requested_by: str,
        trigger_source: TriggerSource,
    ) -> SweTaskTicket | SweRejection: ...

    def get(self, task_id: str) -> dict | None: ...

    def claim_run(self, task_id: str, attempt: int, lease_s: int) -> ClaimResult: ...

    def renew_run(self, task_id: str, attempt: int, lease_s: int) -> bool: ...

    def finish_run(
        self, task_id: str, attempt: int, status: FinishStatus, run_fields: dict
    ) -> None: ...


class FirestoreSweTaskStore:
    """Firestore 上の ``SweTaskStore`` 実装。"""

    def __init__(
        self,
        client: firestore.Client,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.clock = clock or (lambda: datetime.now(UTC))
        self._sleep = time.sleep

    def _ref(self, task_id: str) -> firestore.DocumentReference:
        return self.client.collection("swe_tasks").document(task_id)

    def _transact[T](self, fn: Callable[[firestore.Transaction], T]) -> T:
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

    def request_implement(
        self,
        *,
        issue_number: int,
        issue_url: str,
        requested_by: str,
        trigger_source: TriggerSource,
    ) -> SweTaskTicket | SweRejection:
        task_id = swe_task_id(issue_number)
        ref = self._ref(task_id)

        def op(transaction: firestore.Transaction) -> SweTaskTicket | SweRejection:
            snap = ref.get(transaction=transaction)
            doc = snap.to_dict() if snap.exists else None
            now = self.clock()
            if doc is None:
                transaction.create(
                    ref,
                    _new_swe_task(
                        task_id=task_id,
                        issue_number=issue_number,
                        issue_url=issue_url,
                        requested_by=requested_by,
                        trigger_source=trigger_source,
                        now=now,
                    ),
                )
                return SweTaskTicket(task_id=task_id, issue_number=issue_number, attempt=1)

            is_queued = doc.get("status") == "queued"
            is_running = _live_lease(doc, now)
            if is_queued or is_running:
                reason: SweRejectionReason = (
                    "already_active" if trigger_source == "label" else "in_progress"
                )
                return SweRejection(reason, task_id, doc.get("pr_number"))

            if trigger_source == "label" and doc.get("pr_number") is not None:
                return SweRejection("already_done", task_id, doc.get("pr_number"))

            next_attempt = int(doc.get("attempt", 0)) + 1
            transaction.update(
                ref,
                {
                    "attempt": next_attempt,
                    "status": "queued",
                    "requested_by": requested_by,
                    "trigger_source": trigger_source,
                    "issue_url": issue_url or doc.get("issue_url", ""),
                    "updated_at": now,
                    "lease_until": None,
                    "started_at": None,
                    "finished_at": None,
                    "duration_s": None,
                    "error": None,
                },
            )
            return SweTaskTicket(
                task_id=task_id, issue_number=issue_number, attempt=next_attempt
            )

        return self._transact(op)

    def get(self, task_id: str) -> dict | None:
        snap = self._ref(task_id).get()
        return snap.to_dict() if snap.exists else None

    def claim_run(self, task_id: str, attempt: int, lease_s: int) -> ClaimResult:
        ref = self._ref(task_id)

        def op(transaction: firestore.Transaction) -> ClaimResult:
            snap = ref.get(transaction=transaction)
            doc = snap.to_dict() if snap.exists else None
            if doc is None:
                return "missing"
            if doc.get("attempt") != attempt or doc.get("status") == "none":
                return "stale"
            if doc.get("status") in ("done", "failed"):
                return "finished"
            now = self.clock()
            if _live_lease(doc, now):
                return "in_progress"
            updates: dict[str, object] = {
                "status": "running",
                "lease_until": now + timedelta(seconds=lease_s),
                "updated_at": now,
            }
            if doc.get("started_at") is None:
                updates["started_at"] = now
            transaction.update(ref, updates)
            return "claimed"

        return self._transact(op)

    def renew_run(self, task_id: str, attempt: int, lease_s: int) -> bool:
        ref = self._ref(task_id)

        def op(transaction: firestore.Transaction) -> bool:
            snap = ref.get(transaction=transaction)
            doc = snap.to_dict() if snap.exists else None
            if (
                doc is None
                or doc.get("attempt") != attempt
                or doc.get("status") != "running"
            ):
                return False
            now = self.clock()
            transaction.update(
                ref,
                {
                    "lease_until": now + timedelta(seconds=lease_s),
                    "updated_at": now,
                },
            )
            return True

        return self._transact(op)

    def finish_run(
        self, task_id: str, attempt: int, status: FinishStatus, run_fields: dict
    ) -> None:
        ref = self._ref(task_id)

        def op(transaction: firestore.Transaction) -> None:
            snap = ref.get(transaction=transaction)
            doc = snap.to_dict() if snap.exists else None
            if doc is None or doc.get("attempt") != attempt:
                return
            now = self.clock()
            updates: dict[str, object] = {
                "status": status,
                "finished_at": now,
                "updated_at": now,
                **run_fields,
            }
            started_at = doc.get("started_at")
            if isinstance(started_at, datetime):
                if started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=UTC)
                updates["duration_s"] = (now - started_at).total_seconds()
            transaction.update(ref, updates)

        self._transact(op)


class InMemorySweTaskStore:
    """単体テスト用のインメモリ ``SweTaskStore`` 実装。"""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self.docs: dict[str, dict] = {}
        self.clock = clock or (lambda: datetime.now(UTC))

    def request_implement(
        self,
        *,
        issue_number: int,
        issue_url: str,
        requested_by: str,
        trigger_source: TriggerSource,
    ) -> SweTaskTicket | SweRejection:
        task_id = swe_task_id(issue_number)
        doc = self.docs.get(task_id)
        now = self.clock()
        if doc is None:
            self.docs[task_id] = _new_swe_task(
                task_id=task_id,
                issue_number=issue_number,
                issue_url=issue_url,
                requested_by=requested_by,
                trigger_source=trigger_source,
                now=now,
            )
            return SweTaskTicket(task_id=task_id, issue_number=issue_number, attempt=1)
        if doc.get("status") == "queued" or _live_lease(doc, now):
            reason: SweRejectionReason = (
                "already_active" if trigger_source == "label" else "in_progress"
            )
            return SweRejection(reason, task_id, doc.get("pr_number"))
        if trigger_source == "label" and doc.get("pr_number") is not None:
            return SweRejection("already_done", task_id, doc.get("pr_number"))
        next_attempt = int(doc.get("attempt", 0)) + 1
        doc.update(
            attempt=next_attempt,
            status="queued",
            requested_by=requested_by,
            trigger_source=trigger_source,
            issue_url=issue_url or doc.get("issue_url", ""),
            updated_at=now,
            lease_until=None,
            started_at=None,
            finished_at=None,
            duration_s=None,
            error=None,
        )
        return SweTaskTicket(
            task_id=task_id, issue_number=issue_number, attempt=next_attempt
        )

    def get(self, task_id: str) -> dict | None:
        doc = self.docs.get(task_id)
        return dict(doc) if doc is not None else None

    def claim_run(self, task_id: str, attempt: int, lease_s: int) -> ClaimResult:
        doc = self.docs.get(task_id)
        if doc is None:
            return "missing"
        if doc.get("attempt") != attempt:
            return "stale"
        if doc.get("status") in ("done", "failed"):
            return "finished"
        now = self.clock()
        if _live_lease(doc, now):
            return "in_progress"
        doc["status"] = "running"
        doc["lease_until"] = now + timedelta(seconds=lease_s)
        doc["updated_at"] = now
        if doc.get("started_at") is None:
            doc["started_at"] = now
        return "claimed"

    def renew_run(self, task_id: str, attempt: int, lease_s: int) -> bool:
        doc = self.docs.get(task_id)
        if (
            doc is None
            or doc.get("attempt") != attempt
            or doc.get("status") != "running"
        ):
            return False
        now = self.clock()
        doc["lease_until"] = now + timedelta(seconds=lease_s)
        doc["updated_at"] = now
        return True

    def finish_run(
        self, task_id: str, attempt: int, status: FinishStatus, run_fields: dict
    ) -> None:
        doc = self.docs.get(task_id)
        if doc is None or doc.get("attempt") != attempt:
            return
        now = self.clock()
        doc["status"] = status
        doc["finished_at"] = now
        doc["updated_at"] = now
        if isinstance(doc.get("started_at"), datetime):
            doc["duration_s"] = (now - doc["started_at"]).total_seconds()
        doc.update(run_fields)
