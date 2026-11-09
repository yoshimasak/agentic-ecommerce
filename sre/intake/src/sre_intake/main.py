"""sre-intake: groups alerts into incidents and runs the commands GitHub users give.

``POST /alerts/pubsub`` takes Cloud Monitoring notifications from the push subscription
``sre-alerts-intake``; ``POST /commands`` takes the commands sre-webhooks relays.
``POST /alerts/datadog`` takes one Datadog ``sre-datadog-v1`` payload, and
``POST /datadog/poll``, which Cloud Scheduler calls every minute, pulls Datadog monitor
alert events through the same path (``datadog_poll``). The incident store records each
decision before anything is enqueued, and its ticket names the Cloud Tasks task, so a
retried request never starts a second run.
"""

import base64
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any, Literal

import httpx
from fastapi import Body, FastAPI, HTTPException, Response
from fastapi.responses import JSONResponse
from google.cloud import firestore, tasks_v2
from pydantic import BaseModel
from shop_common import configure_logging, log_context
from sre_common.alerts import (
    AlertParseError,
    NormalizedAlert,
    datadog_test_marker,
    from_cloud_monitoring,
    from_datadog,
)
from sre_common.commands import Command
from sre_common.incidents import (
    FirestoreIncidentStore,
    GroupResult,
    IncidentStore,
    Rejection,
    RunTicket,
)
from sre_common.markers import incident_from_branch, swe_task_id
from sre_common.orchestrator_api import OrchestratorClient, id_token_provider
from sre_common.swe_tasks import (
    FirestoreSweTaskStore,
    SweRejection,
    SweTaskStore,
    SweTaskTicket,
)
from sre_common.tasks import CloudTasksEnqueuer, TaskEnqueuer

from sre_intake import messages
from sre_intake.config import IntakeSettings, load_intake_settings
from sre_intake.datadog_poll import (
    DATADOG_TIMEOUT_S,
    DatadogApi,
    DatadogSource,
    EventLog,
    FirestoreEventLog,
    PollFailed,
    poll,
    ui_base,
)

logger = logging.getLogger(__name__)

# process_alert's outcome for an alert it did not group because it was too old.
STALE = "stale"
ORCHESTRATOR_TIMEOUT_S = 30.0


class CommandResult(BaseModel):
    status: Literal["enqueued", "joined", "rejected", "duplicate", "ignored"]
    incident_id: str | None = None
    reason: str | None = None


def enqueue_run(
    enqueuer: TaskEnqueuer, settings: IntakeSettings, ticket: RunTicket
) -> str:
    """Enqueue an investigation or fix attempt; ``exists`` counts as success."""
    result = enqueuer.enqueue(
        queue=settings.tasks_queue,
        path=ticket.path,
        body={"incident_id": ticket.incident_id, "attempt": ticket.attempt},
        task_id=ticket.task_id,
    )
    logger.info("run_enqueued", extra={"task_id": ticket.task_id, "result": result})
    return result


def process_alert(
    store: IncidentStore,
    enqueuer: TaskEnqueuer,
    settings: IntakeSettings,
    alert: NormalizedAlert,
    *,
    published_at: datetime,
    received_at: datetime,
    orchestrator: OrchestratorClient | None = None,
) -> GroupResult:
    """Group one alert into an incident and start what it needs.

    An alert published more than ``max_alert_age_s`` before it was received is stale:
    it logs ``alert_ignored`` and comes back with outcome ``stale``, and the store is
    never called. Otherwise the store groups it, and a ticket in the result is enqueued.
    When a new signal joins a finished incident (``notify``) and an orchestrator is
    given, the incident's issue gets a ``new_signal`` comment.

    Store and enqueue errors propagate, so the caller answers 500 and Pub/Sub retries.
    A failed comment is only logged: the alert is already recorded, and a retry would
    come back as a duplicate that never notifies.
    """
    age_s = (received_at - published_at).total_seconds()
    if age_s > settings.max_alert_age_s:
        logger.info(
            "alert_ignored",
            extra={
                "reason": "stale",
                "alert_key": alert.alert_key,
                "signal": alert.signal,
                "age_s": round(age_s),
            },
        )
        return GroupResult(STALE, None, None)
    result = store.group_alert(alert, received_at=received_at)
    with log_context(incident_id=result.incident_id):
        if result.enqueue is not None:
            enqueue_run(enqueuer, settings, result.enqueue)
        if result.notify and orchestrator is not None:
            _notify_new_signal(store, orchestrator, result, alert)
    return result


def _notify_new_signal(
    store: IncidentStore,
    orchestrator: OrchestratorClient,
    result: GroupResult,
    alert: NormalizedAlert,
) -> None:
    signal = result.notify
    try:
        incident = store.get(result.incident_id) or {}
        issue_number = incident.get("issue_number")
        if issue_number is None:
            logger.info("new_signal_not_noticed", extra={"signal": signal})
            return
        body = messages.new_signal(
            result.incident_id, signal=signal, policy=alert.policy
        )
        orchestrator.comment(issue_number, body)
    except Exception as exc:  # the notice must never fail the alert
        logger.exception(
            "new_signal_notice_failed",
            extra={"signal": signal, "error_type": type(exc).__name__},
        )
        return
    logger.info(
        "new_signal_noticed", extra={"signal": signal, "issue_number": issue_number}
    )


def handle_datadog_alert(
    store: IncidentStore,
    enqueuer: TaskEnqueuer,
    settings: IntakeSettings,
    payload: Mapping[str, Any],
    *,
    orchestrator: OrchestratorClient | None = None,
) -> dict:
    """Group one ``sre-datadog-v1`` payload; ``POST /alerts/datadog`` and the poller.

    A payload ``from_datadog`` rejects is acknowledged as ``unparseable`` and logged at
    ERROR: it never becomes valid, so a retry cannot help. An alert dated more than
    ``max_alert_age_s`` ago is ``ignored`` as stale. Otherwise ``process_alert`` groups
    it, and the answer names the incident and the outcome. Store and enqueue errors
    propagate.
    """
    try:
        alert = from_datadog(payload)
    except AlertParseError as exc:
        logger.error(
            "alert_unparseable",
            extra={
                "source": "datadog",
                "error_type": type(exc).__name__,
                "error": str(exc)[:500],
            },
        )
        return {"status": "unparseable"}
    received_at = datetime.now(UTC)
    age_s = (received_at - alert.started_at).total_seconds()
    if age_s > settings.max_alert_age_s:
        logger.info(
            "alert_ignored",
            extra={
                "reason": "stale",
                "source": "datadog",
                "alert_key": alert.alert_key,
                "signal": alert.signal,
                "age_s": round(age_s),
            },
        )
        return {"status": "ignored", "reason": "stale"}
    result = process_alert(
        store,
        enqueuer,
        settings,
        alert,
        published_at=alert.started_at,
        received_at=received_at,
        orchestrator=orchestrator,
    )
    logger.info(
        "alert_received",
        extra={
            "incident_id": result.incident_id,
            "alert_key": alert.alert_key,
            "signal": alert.signal,
            "outcome": result.outcome,
            "source": "datadog",
            "test_marker": datadog_test_marker(payload),
        },
    )
    return {
        "status": "accepted",
        "incident_id": result.incident_id,
        "outcome": result.outcome,
    }


def _decode_push(envelope: dict) -> tuple[datetime, NormalizedAlert]:
    """The publish time and the alert of a Pub/Sub push request body.

    Raises ``ValueError`` (``AlertParseError`` is one) or ``TypeError`` when a part is
    missing or malformed.
    """
    message = envelope.get("message")
    if not isinstance(message, dict):
        raise TypeError("the push request has no message")
    published = message.get("publishTime") or message.get("publish_time")
    if not isinstance(published, str):
        raise TypeError("the message has no publishTime")
    published_at = datetime.fromisoformat(published)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    payload = json.loads(base64.b64decode(message.get("data") or "", validate=True))
    if not isinstance(payload, dict):
        raise TypeError("the message data is not a JSON object")
    return published_at, from_cloud_monitoring(payload)


def create_app(
    store: IncidentStore,
    enqueuer: TaskEnqueuer,
    orchestrator: OrchestratorClient,
    settings: IntakeSettings,
    *,
    datadog: DatadogSource | None = None,
    datadog_events: EventLog | None = None,
    swe_store: SweTaskStore | None = None,
    swe_enqueuer: TaskEnqueuer | None = None,
) -> FastAPI:
    """The app. ``POST /datadog/poll`` polls only when the settings enable Datadog and
    both ``datadog`` (the API) and ``datadog_events`` (the event-id log) are given."""
    app = FastAPI(title="sre-intake")
    handle_datadog = partial(
        handle_datadog_alert, store, enqueuer, settings, orchestrator=orchestrator
    )

    @app.post("/alerts/pubsub", status_code=204)
    def alerts_pubsub(envelope: Annotated[dict[str, Any], Body()]) -> Response:
        # Pub/Sub retries anything but a success code, so only a store or enqueue error
        # answers 500. A message that can never parse is acknowledged and logged.
        message = envelope.get("message")
        message_id = None
        if isinstance(message, dict):
            message_id = message.get("messageId") or message.get("message_id")
        with log_context(message_id=message_id):
            try:
                published_at, alert = _decode_push(envelope)
            except (ValueError, TypeError) as exc:
                logger.error(
                    "alert_unparseable",
                    extra={"error_type": type(exc).__name__, "error": str(exc)[:500]},
                )
                return Response(status_code=204)
            try:
                result = process_alert(
                    store,
                    enqueuer,
                    settings,
                    alert,
                    published_at=published_at,
                    received_at=datetime.now(UTC),
                    orchestrator=orchestrator,
                )
            except Exception as exc:  # Pub/Sub retries a 500
                logger.exception(
                    "alert_processing_failed",
                    extra={
                        "alert_key": alert.alert_key,
                        "error_type": type(exc).__name__,
                    },
                )
                return Response(status_code=500)
            if result.outcome != STALE:
                logger.info(
                    "alert_received",
                    extra={
                        "incident_id": result.incident_id,
                        "alert_key": alert.alert_key,
                        "signal": alert.signal,
                        "outcome": result.outcome,
                    },
                )
        return Response(status_code=204)

    @app.post("/alerts/datadog")
    def alerts_datadog(payload: Annotated[dict[str, Any], Body()]) -> Any:
        try:
            return handle_datadog(payload)
        except Exception as exc:  # a store or enqueue error
            logger.exception(
                "alert_processing_failed",
                extra={"source": "datadog", "error_type": type(exc).__name__},
            )
            return JSONResponse(
                status_code=500, content={"detail": "alert processing failed"}
            )

    @app.post("/datadog/poll")
    def datadog_poll() -> Response:
        # Without the Datadog settings there is nothing to poll; Cloud Scheduler still
        # gets a success.
        if not settings.datadog_enabled or datadog is None or datadog_events is None:
            return Response(status_code=204)
        try:
            result = poll(
                datadog,
                datadog_events,
                handle_datadog,
                context_s=settings.datadog_context_s,
                max_age_s=settings.max_alert_age_s,
                ui=ui_base(settings.datadog_site),
            )
        except PollFailed as exc:
            response = getattr(exc.cause, "response", None)
            extra = {
                "reason": exc.reason,
                "error_type": type(exc.cause).__name__,
                "status_code": getattr(response, "status_code", None),
                "datadog_event_id": exc.event_id,
            }
            if exc.reason == "datadog_api":
                # No traceback: Datadog's side failed, and the status code says how.
                logger.error("datadog_poll_failed", extra=extra)
            else:
                logger.exception("datadog_poll_failed", extra=extra)
            return JSONResponse(
                status_code=502 if exc.reason == "datadog_api" else 500,
                content={"detail": f"datadog poll failed: {exc.reason}"},
            )
        if result.handled or result.skipped:
            logger.info(
                "datadog_polled",
                extra={
                    "monitors": result.monitors,
                    "events": result.events,
                    "handled": result.handled,
                    "skipped": result.skipped,
                },
            )
        return JSONResponse(content=result.as_dict())

    def start_or_reject(
        command: Command, outcome: RunTicket | Rejection
    ) -> CommandResult:
        with log_context(incident_id=outcome.incident_id):
            if isinstance(outcome, Rejection):
                orchestrator.comment(command.issue_number, messages.rejection(outcome))
                return CommandResult(
                    status="rejected",
                    incident_id=outcome.incident_id,
                    reason=outcome.reason,
                )
            enqueue_run(enqueuer, settings, outcome)
            return CommandResult(status="enqueued", incident_id=outcome.incident_id)

    def investigate_conversation(command: Command) -> CommandResult:
        result = store.open_manual(
            conversation_id=command.conversation_id,
            issue_number=command.issue_number,
            issue_url=command.issue_url,
            requested_by=command.author,
            received_at=datetime.now(UTC),
        )
        with log_context(incident_id=result.incident_id):
            # A join still enqueues while its investigation is queued: a lost enqueue
            # heals, and an existing task answers "exists".
            if result.enqueue is not None:
                enqueue_run(enqueuer, settings, result.enqueue)
            if result.outcome != "joined":
                return CommandResult(status="enqueued", incident_id=result.incident_id)
            # The incident keeps its own thread: answer here and point there.
            incident = store.get(result.incident_id) or {}
            thread = incident.get("issue_number")
            if thread is None:
                logger.warning("manual_joined_without_issue")
            else:
                body = messages.manual_joined(result.incident_id, thread)
                orchestrator.comment(command.issue_number, body)
            return CommandResult(status="joined", incident_id=result.incident_id)

    def schedule_resolution(command: Command) -> CommandResult:
        incident_id = incident_from_branch(command.head_ref)
        if incident_id is None or command.pr_number is None:
            return CommandResult(status="ignored", reason="not_agent_branch")
        task_id = f"resolve-{incident_id}-pr{command.pr_number}"
        merged_at = command.merged_at.isoformat() if command.merged_at else None
        with log_context(incident_id=incident_id):
            result = enqueuer.enqueue(
                queue=settings.resolve_queue,
                path="/resolutions",
                body={
                    "incident_id": incident_id,
                    "pr_number": command.pr_number,
                    "merged_at": merged_at,
                },
                task_id=task_id,
                schedule_in_s=settings.resolve_delay_s,
            )
            logger.info(
                "resolution_enqueued", extra={"task_id": task_id, "result": result}
            )
        return CommandResult(status="enqueued", incident_id=incident_id)

    def start_swe_implement(command: Command) -> CommandResult:
        assert command.issue_number is not None
        task_id = swe_task_id(command.issue_number)
        if swe_store is None or swe_enqueuer is None:
            if command.trigger_source == "comment":
                orchestrator.comment(command.issue_number, messages.swe_disabled(task_id))
            return CommandResult(
                status="rejected", incident_id=task_id, reason="swe_disabled"
            )
        source = command.trigger_source or "comment"
        outcome = swe_store.request_implement(
            issue_number=command.issue_number,
            issue_url=command.issue_url,
            requested_by=command.author,
            trigger_source=source,
        )
        with log_context(swe_task_id=task_id, issue_number=command.issue_number):
            if isinstance(outcome, SweRejection):
                if outcome.reason == "in_progress":
                    orchestrator.comment(
                        command.issue_number, messages.swe_in_progress(task_id)
                    )
                    return CommandResult(
                        status="rejected", incident_id=task_id, reason=outcome.reason
                    )
                return CommandResult(
                    status="ignored", incident_id=task_id, reason=outcome.reason
                )
            assert isinstance(outcome, SweTaskTicket)
            result = swe_enqueuer.enqueue(
                queue=settings.swe_tasks_queue,
                path=outcome.path,
                body={
                    "task_id": outcome.task_id,
                    "issue_number": outcome.issue_number,
                    "attempt": outcome.attempt,
                },
                task_id=outcome.cloud_task_id,
            )
            logger.info(
                "swe_run_enqueued",
                extra={"cloud_task_id": outcome.cloud_task_id, "result": result},
            )
            return CommandResult(status="enqueued", incident_id=task_id)

    def run_command(command: Command, key: str) -> CommandResult:
        if command.repo.casefold() != settings.github_repo.casefold():
            return CommandResult(status="ignored", reason="wrong_repo")
        # GitHub redelivers with the same comment id or delivery GUID, so the record
        # comes first and a repeat starts nothing.
        record = {**command.model_dump(mode="json"), "received_at": datetime.now(UTC)}
        if not store.record_command(key, record):
            return CommandResult(status="duplicate")
        if command.kind == "pr_merged":
            return schedule_resolution(command)
        if command.kind == "implement":
            return start_swe_implement(command)
        if command.kind == "investigate" and command.conversation_id is not None:
            return investigate_conversation(command)
        incident_id = store.incident_for_issue(command.issue_number)
        if incident_id is None:
            return start_or_reject(command, Rejection("no_incident", None))
        if command.kind == "investigate":
            return start_or_reject(command, store.request_rerun(incident_id))
        return start_or_reject(
            command, store.request_fix(incident_id, requested_by=command.author)
        )

    @app.post("/commands")
    def commands(command: Command) -> CommandResult:
        try:
            key = command.dedup_key
        except ValueError:
            raise HTTPException(
                422, "a command needs a comment_id or a delivery_id"
            ) from None
        if command.kind != "pr_merged" and command.issue_number is None:
            raise HTTPException(422, "an issue command needs an issue_number")
        with log_context(
            command_kind=command.kind,
            dedup_key=key,
            issue_number=command.issue_number,
            conversation_id=command.conversation_id,
        ):
            try:
                result = run_command(command, key)
            except Exception as exc:  # the relay answers GitHub with 502
                logger.exception(
                    "command_failed", extra={"error_type": type(exc).__name__}
                )
                return JSONResponse(
                    status_code=500, content={"detail": "command failed"}
                )
            logger.info(
                "command_handled",
                extra={
                    "status": result.status,
                    "incident_id": result.incident_id,
                    "reason": result.reason,
                },
            )
        return result

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def build_app() -> FastAPI:
    """The uvicorn factory: ``uvicorn sre_intake.main:build_app --factory``."""
    configure_logging("sre-intake")
    # httpx logs every orchestrator request at INFO; intake logs its own outcomes.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_intake_settings()
    firestore_client = firestore.Client(
        project=settings.google_cloud_project, database=settings.firestore_database
    )
    store = FirestoreIncidentStore(firestore_client, window_s=settings.group_window_s)
    tasks_client = tasks_v2.CloudTasksClient()
    enqueuer = CloudTasksEnqueuer(
        tasks_client,
        project=settings.google_cloud_project,
        region=settings.region,
        target_url=settings.agent_url,
        sa_email=settings.tasks_sa_email,
    )
    swe_store: SweTaskStore | None = None
    swe_enqueuer: TaskEnqueuer | None = None
    if settings.swe_agent_url:
        swe_store = FirestoreSweTaskStore(firestore_client)
        swe_enqueuer = CloudTasksEnqueuer(
            tasks_client,
            project=settings.google_cloud_project,
            region=settings.region,
            target_url=settings.swe_agent_url,
            sa_email=settings.tasks_sa_email,
        )
    orchestrator = OrchestratorClient(
        settings.orchestrator_url,
        httpx.Client(timeout=ORCHESTRATOR_TIMEOUT_S),
        id_token_provider(settings.orchestrator_url),
    )
    datadog, datadog_events = None, None
    if settings.datadog_enabled:
        datadog = DatadogApi(
            settings.datadog_site,
            settings.datadog_api_key,
            settings.datadog_app_key,
            httpx.Client(timeout=DATADOG_TIMEOUT_S),
        )
        datadog_events = FirestoreEventLog(firestore_client)
    return create_app(
        store,
        enqueuer,
        orchestrator,
        settings,
        datadog=datadog,
        datadog_events=datadog_events,
        swe_store=swe_store,
        swe_enqueuer=swe_enqueuer,
    )
