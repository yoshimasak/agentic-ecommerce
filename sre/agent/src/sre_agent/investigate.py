"""The investigation flow: from a claimed incident to a verified evidence package on
its GitHub thread, a knowledge-graph record and, for a single recent PR, a fix run.

A run that fails once its thread exists posts the failure there and finishes
``failed`` with one of the reasons ``timeout``, ``budget:<stop_reason>``,
``agent_error``, ``no_structured_output``, ``token_lifetime``, ``clone_failed`` or
``internal_error``. A failure before that propagates: the request answers 500,
Cloud Tasks retries after the lease has run out, and the retry reclaims the run.
"""

import dataclasses
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from shop_common import log_context
from shop_knowledge.incidents import SimilarIncident
from sre_common.incidents import RunTicket
from sre_common.markers import LABEL_AGENT, LABEL_INCIDENT
from sre_common.orchestrator_api import IssueCreate, IssueUpdate

from sre_agent.config import Settings, agent_secrets
from sre_agent.context import (
    choose_primary,
    deploy_context,
    investigation_context,
    investigation_window,
)
from sre_agent.deps import AgentDeps, Heartbeat, RunFailed
from sre_agent.evidence import EvidenceDraft, parse_draft
from sre_agent.knowledge import (
    build_incident_record,
    knowledge_enabled,
    record_for_store,
    record_json,
)
from sre_agent.mcp import (
    build_mcp_servers,
    build_specs,
    mcp_credentials,
    usable_specs,
)
from sre_agent.prompts import investigation_prompt
from sre_agent.render import (
    MSG_RERUN,
    MSG_RERUN_FAILED,
    MSG_STARTED,
    RenderedIssue,
    RunMeta,
    comment_body,
    render_failure,
    render_package,
    render_placeholder,
)
from sre_agent.rules import AutoFixDecision, should_auto_fix
from sre_agent.runner import INVESTIGATION_BUDGET, AgentRun, RunSpec
from sre_agent.tokens import TokenLifetimeError
from sre_agent.tools import make_export_checkpoints, make_run_in_sandbox
from sre_agent.verify import VerifiedEvidence, verify_evidence
from sre_agent.workspace import cleanup, prepare_workspace

logger = logging.getLogger(__name__)

KIND = "investigation"
# The reader token must outlive the run's timeout by this margin (Review Focus 5).
TOKEN_MARGIN_S = 300
SHOP_SERVICES = ("shop-web", "shop-api", "shop-worker")


@dataclass(frozen=True)
class InvestigationOutcome:
    """``status`` is the claim result when the run was not claimed, else ``done``
    or ``failed``."""

    status: str
    issue_number: int | None
    auto_fix: AutoFixDecision | None


async def run_investigation(
    incident_id: str, attempt: int, deps: AgentDeps, settings: Settings
) -> InvestigationOutcome:
    with log_context(incident_id=incident_id, run_kind=KIND, attempt=attempt):
        claim = deps.store.claim_run(incident_id, KIND, attempt, settings.lease_seconds)
        if claim != "claimed":
            logger.info("run_not_claimed", extra={"claim": claim})
            return InvestigationOutcome(claim, None, None)
        heartbeat = Heartbeat(
            deps.store, incident_id, KIND, attempt, settings.lease_seconds
        )
        heartbeat.start()
        run = _Investigation(incident_id, attempt, deps, settings)
        try:
            return await run.execute()
        finally:
            heartbeat.stop()
            run.release()


class _Investigation:
    def __init__(
        self, incident_id: str, attempt: int, deps: AgentDeps, settings: Settings
    ) -> None:
        self.incident_id = incident_id
        self.attempt = attempt
        self.deps = deps
        self.settings = settings
        self.ws = None
        self.sandbox = None
        self.delivered = False

    async def execute(self) -> InvestigationOutcome:
        alerts = self.deps.store.alerts(self.incident_id)
        incident = self._ensure_thread(self.deps.store.get(self.incident_id), alerts)
        try:
            verified, rendered, primary = await self._investigate(incident, alerts)
        except RunFailed as failure:
            reason = failure.reason
        except TokenLifetimeError as exc:
            logger.warning("reader_token_too_short", extra={"error": str(exc)})
            reason = "token_lifetime"
        except Exception:
            logger.exception("investigation_error")
            reason = "internal_error"
        else:
            incident = {**incident, "primary": primary}
            self._record_knowledge(incident, verified, rendered, alerts)
            decision = self._auto_fix(incident, verified)
            return InvestigationOutcome("done", incident["issue_number"], decision)
        self._fail(incident, alerts, reason)
        return InvestigationOutcome("failed", incident.get("issue_number"), None)

    def release(self) -> None:
        if self.sandbox is not None:
            self.sandbox.close()
        if self.ws is not None:
            cleanup(self.ws)

    def _ensure_thread(self, incident: dict, alerts: list[dict]) -> dict:
        """The incident with its thread: a new issue holding the placeholder for an
        alert incident, or the started notice on a requested one's issue."""
        orchestrator = self.deps.orchestrator
        if incident["delivery"] == "issue_body":
            if incident.get("issue_number") is None:
                placeholder = render_placeholder(incident, alerts)
                issue = orchestrator.create_issue(
                    IssueCreate(
                        incident_id=self.incident_id,
                        title=placeholder.title,
                        body=placeholder.body,
                        labels=[LABEL_AGENT, LABEL_INCIDENT],
                    )
                )
                self.deps.store.set_issue(self.incident_id, issue.number, issue.url)
                incident = {
                    **incident,
                    "issue_number": issue.number,
                    "issue_url": issue.url,
                }
        else:
            orchestrator.comment(
                incident["issue_number"],
                comment_body(
                    self.incident_id,
                    "notice",
                    MSG_STARTED.format(incident_id=self.incident_id),
                ),
            )
        return incident

    async def _investigate(
        self, incident: dict, alerts: list[dict]
    ) -> tuple[VerifiedEvidence, RenderedIssue, dict]:
        deps, settings = self.deps, self.settings
        token = deps.mint_token(settings.investigation_timeout_s + TOKEN_MARGIN_S)
        now = deps.clock()

        window_start, _ = investigation_window(incident, alerts, now=now)
        services = {
            name
            for alert in alerts
            if (name := (alert.get("resource_labels") or {}).get("service_name"))
        }
        deploys = deploy_context(
            deps.run_client,
            deps.github,
            services=sorted(services | set(SHOP_SERVICES)),
            window_start=window_start,
            project=settings.google_cloud_project,
            region=settings.region,
        )
        # The clone, the snapshot and the knowledge record all follow the revision
        # that served when the incident opened.
        service, revision = choose_primary(
            alerts, deploys, window_start=window_start, opened_at=incident["opened_at"]
        )
        if revision is not None and revision.full_sha:
            sha = revision.full_sha
        else:
            sha = deps.github.head_sha("main")
        primary = {
            "service": service,
            "revision": revision.name if revision is not None else None,
            "sha": sha,
        }
        incident = {**incident, "primary": primary}
        similar = self._similar(incident, alerts)
        snapshot = self._snapshot(sha)

        self.ws = ws = prepare_workspace(
            Path(settings.workspace_root),
            f"{KIND}-{self.incident_id}-a{self.attempt}",
            skills_src=Path(settings.skills_dir),
        )
        try:
            deps.cloner(ws, settings.github_repo, sha)
        except Exception as exc:
            logger.warning("clone_failed", extra={"error_type": type(exc).__name__})
            raise RunFailed("clone_failed") from exc
        # 再生ハーネス（旧 SAKURA 版の LangGraph 用）はイメージに無いことがあるので、あるときだけ置く。
        if Path(settings.replay_harness).is_file():
            shutil.copyfile(settings.replay_harness, ws.tools / "replay.py")
        self.sandbox = sandbox = deps.sandbox_factory(ws)
        sandbox.start()

        gh_token = (
            deps.github.token
            if getattr(deps.github, "uses_github_app", False)
            else settings.github_read_token
        )
        credentials = mcp_credentials(settings, token.token, github_token=gh_token)
        # An optional server (datadog) that does not answer is dropped, and the
        # run goes ahead with the others.
        specs = await usable_specs(
            build_specs(settings), credentials, lister=deps.mcp_lister
        )
        context = investigation_context(
            incident, alerts, deploys, similar, snapshot, ws, settings, now=now
        )
        run = await deps.runner.run(
            RunSpec(
                "investigate",
                ws,
                investigation_prompt(context),
                build_mcp_servers(specs, credentials),
                [
                    make_run_in_sandbox(sandbox, ws),
                    make_export_checkpoints(deps.firestore_reader(token), ws),
                ],
                EvidenceDraft,
                settings.investigation_timeout_s,
                INVESTIGATION_BUDGET,
            )
        )
        if run.error is not None:
            raise RunFailed(run.error)
        draft = _parse(run)
        verified = verify_evidence(
            draft,
            deps.verifier_factory(ws, token, deploys, alerts),
            repo=settings.github_repo,
            project=settings.google_cloud_project,
            langfuse_ui=settings.langfuse_ui_base,
            region=settings.region,
            database=settings.shop_firestore_database,
        )
        meta = RunMeta(
            model=settings.model_name,
            location=settings.model_location,
            duration_s=run.duration_s,
            tool_calls=run.tool_calls,
            sandbox_calls=run.sandbox_calls,
            attempt=self.attempt,
        )
        secrets = [token.token, credentials.github_token, *agent_secrets(settings)]
        rendered = render_package(
            incident,
            verified,
            similar,
            meta,
            repo=settings.github_repo,
            project=settings.google_cloud_project,
            secrets=secrets,
        )

        self._deliver(incident, rendered)
        if self.attempt > 1 and incident["delivery"] == "issue_body":
            deps.orchestrator.comment(
                incident["issue_number"],
                comment_body(
                    self.incident_id, "notice", MSG_RERUN.format(attempt=self.attempt)
                ),
            )
        deps.store.update(
            self.incident_id,
            {
                "evidence": {
                    "draft": draft.model_dump(mode="json"),
                    "checks": [dataclasses.asdict(c) for c in verified.checks.values()],
                },
                "primary": primary,
            },
        )
        run_fields = {
            "duration_s": run.duration_s,
            "model": settings.model_name,
            "location": settings.model_location,
            "tool_calls": run.tool_calls,
            "sandbox_calls": run.sandbox_calls,
            "calls_by_server": run.calls_by_server,
            "unverified_refs": verified.unverified_count,
        }
        deps.store.finish_run(self.incident_id, KIND, self.attempt, "done", run_fields)
        logger.info(
            "investigation_complete",
            extra={
                **run_fields,
                "issue_number": incident["issue_number"],
                "primary_service": service,
                "hypothesis_kind": draft.hypotheses[0].kind
                if draft.hypotheses
                else None,
            },
        )
        return verified, rendered, primary

    def _similar(self, incident: dict, alerts: list[dict]) -> list[SimilarIncident]:
        """Past incidents like this one, never itself; ``[]`` on any failure."""
        labels = sorted(
            {
                str(value)
                for alert in alerts
                for value in (alert.get("metric_labels") or {}).values()
            }
        )
        words = [
            *(incident.get("signals") or []),
            *(incident.get("services") or []),
            *labels,
        ]
        if not words:
            return []  # nothing to compare with, as for a requested conversation
        try:
            return self.deps.knowledge.similar(
                " ".join(words), exclude_key=self.incident_id
            )
        except Exception as exc:  # noqa: BLE001 - similarity never fails a run
            logger.warning(
                "similar_incidents_failed",
                extra={"error_type": type(exc).__name__, "error": str(exc)[:300]},
            )
            return []

    def _snapshot(self, sha: str) -> str | None:
        try:
            return self.deps.knowledge.nearest_snapshot(sha)
        except Exception as exc:  # noqa: BLE001 - a missing snapshot is no failure
            logger.warning(
                "nearest_snapshot_failed",
                extra={"error_type": type(exc).__name__, "error": str(exc)[:300]},
            )
            return None

    def _deliver(self, incident: dict, issue: RenderedIssue) -> None:
        """The issue body for an alert incident, a comment for a requested one."""
        number = incident["issue_number"]
        if incident["delivery"] == "issue_body":
            self.deps.orchestrator.update_issue(
                number, IssueUpdate(title=issue.title, body=issue.body)
            )
        else:
            self.deps.orchestrator.comment(number, issue.body)
        self.delivered = True

    def _fail(self, incident: dict, alerts: list[dict], reason: str) -> None:
        if not self.delivered:
            try:
                if _holds_package(incident):
                    # A failed rerun must not replace the package an earlier attempt posted.
                    self.deps.orchestrator.comment(
                        incident["issue_number"],
                        comment_body(
                            self.incident_id,
                            "notice",
                            MSG_RERUN_FAILED.format(
                                attempt=self.attempt, reason=reason
                            ),
                        ),
                    )
                else:
                    self._deliver(incident, render_failure(incident, alerts, reason))
            except Exception:
                logger.exception("failure_notice_failed")
        self.deps.store.finish_run(
            self.incident_id, KIND, self.attempt, "failed", {"error": reason}
        )
        logger.warning("investigation_failed", extra={"reason": reason})

    def _record_knowledge(
        self,
        incident: dict,
        verified: VerifiedEvidence,
        rendered: RenderedIssue,
        alerts: list[dict],
    ) -> None:
        """Record the incident ``open`` in the graph; a failure is only logged."""
        if not knowledge_enabled(incident):
            return
        primary = incident["primary"]
        try:
            record = record_json(
                build_incident_record(
                    incident,
                    verified,
                    title=rendered.title,
                    primary_revision=primary["revision"],
                    primary_sha=primary["sha"],
                    status="open",
                    alerts=alerts,
                )
            )
            ref = self.deps.orchestrator.record_incident(record)
            self.deps.store.update(
                self.incident_id,
                {
                    "knowledge.record": record_for_store(record),
                    "knowledge.graph_incident_id": ref.graph_incident_id,
                    "knowledge.recorded_at": self.deps.clock(),
                },
            )
        except Exception as exc:
            logger.exception(
                "knowledge_record_failed", extra={"error_type": type(exc).__name__}
            )

    def _auto_fix(self, incident: dict, verified: VerifiedEvidence) -> AutoFixDecision:
        """Apply the draft-PR rule; when it fires, request and enqueue the fix."""
        settings = self.settings
        decision = should_auto_fix(
            incident,
            verified,
            now=self.deps.clock(),
            min_confidence=settings.auto_fix_min_confidence,
            max_pr_age_h=settings.auto_fix_max_pr_age_h,
            require_pr=settings.auto_fix_require_pr,
        )
        logger.info(
            "auto_fix_decision",
            extra={"fire": decision.fire, "reason": decision.reason},
        )
        if not decision.fire:
            return decision
        try:
            ticket = self.deps.store.request_fix(self.incident_id, "auto")
            if not isinstance(ticket, RunTicket):
                logger.info("auto_fix_rejected", extra={"reason": ticket.reason})
                return decision
            result = self.deps.enqueuer.enqueue(
                queue=settings.tasks_queue,
                path=ticket.path,
                body={"incident_id": ticket.incident_id, "attempt": ticket.attempt},
                task_id=ticket.task_id,
            )
            logger.info(
                "run_enqueued", extra={"task_id": ticket.task_id, "result": result}
            )
        except Exception:
            # The fix stays queued; a /draft-fix supersedes it.
            logger.exception("auto_fix_enqueue_failed")
        return decision


def _holds_package(incident: dict) -> bool:
    """Whether the incident's issue body holds a package from an earlier attempt:
    the store keeps that attempt's draft, which only a finished run writes."""
    return (
        incident["delivery"] == "issue_body"
        and incident.get("issue_number") is not None
        and (incident.get("evidence") or {}).get("draft") is not None
    )


def _parse(run: AgentRun) -> EvidenceDraft:
    """The run's draft; a draft that does not validate counts as no output."""
    output: Any = run.output
    try:
        return parse_draft(output)
    except ValidationError as exc:
        logger.warning(
            "draft_invalid",
            extra={
                "error_count": exc.error_count(),
                "locations": [".".join(map(str, e["loc"])) for e in exc.errors()[:10]],
            },
        )
        raise RunFailed("no_structured_output") from exc
