"""sre-orchestrator: the SRE Agent's only GitHub writer, plus the knowledge write-back.

The routes are the ones ``sre_common.orchestrator_api.OrchestratorClient`` calls. Errors
map to JSON responses, so the client always reads a ``detail``:

- PolicyViolation → 422 ``{"detail": {"violations": [...]}}``;
- PatchApplyError → 409 ``{"detail": "patch does not apply"}``;
- GitHubError, and a failed git fetch or push → 502;
- an invalid incident record → 422 with pydantic's errors;
- anything else → 500 ``{"detail": "internal error"}``.

Each failure is logged once, named by its event, with the incident or issue bound.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import Annotated, Any

import httpx
from fastapi import Body, FastAPI, HTTPException, Request, Response
from google.cloud import spanner
from pydantic import BaseModel, ValidationError
from shop_common import configure_logging, log_context, trace_from_headers
from shop_knowledge.incidents import record_incident
from sre_common.github import GitHubClient, GitHubError, parse_github_credential
from sre_common.orchestrator_api import (
    CommentRef,
    IssueCreate,
    IssueRef,
    IssueUpdate,
    KnowledgeRef,
    PullRequestCreate,
    PullRequestRef,
)

from sre_orchestrator.config import Settings, load_settings
from sre_orchestrator.gitops import GitCommandError, PatchApplyError, PolicyViolation
from sre_orchestrator.service import Orchestrator

logger = logging.getLogger(__name__)


class CommentCreate(BaseModel):
    body: str


def _github_detail(err: GitHubError) -> str:
    detail = f"GitHub API error {err.status}: {err.message}"
    return f"{detail} ({'; '.join(err.errors)})" if err.errors else detail


def create_app(orchestrator: Orchestrator, settings: Settings) -> FastAPI:
    app = FastAPI(title="sre-orchestrator")

    @contextmanager
    def handling(request: Request, **fields: Any) -> Iterator[None]:
        """Bind the request's log context; turn failures into HTTP errors."""
        trace = trace_from_headers(request.headers, settings.google_cloud_project)
        with log_context(trace=trace, **fields):
            try:
                yield
            except HTTPException:
                raise
            except PolicyViolation as exc:
                logger.warning("patch_rejected", extra={"violations": exc.violations})
                raise HTTPException(422, {"violations": exc.violations}) from None
            except PatchApplyError as exc:
                logger.warning("patch_apply_failed", extra={"error": str(exc)})
                raise HTTPException(409, "patch does not apply") from None
            except GitHubError as exc:
                logger.error(
                    "github_error",
                    extra={
                        "github_status": exc.status,
                        "github_message": exc.message,
                        "github_errors": exc.errors,
                    },
                )
                raise HTTPException(502, _github_detail(exc)) from None
            except GitCommandError as exc:
                logger.error("git_failed", extra={"error": str(exc)})
                raise HTTPException(502, str(exc)) from None
            except Exception:
                logger.exception("internal_error")
                raise HTTPException(500, "internal error") from None

    @app.post("/v1/issues")
    def create_issue(body: IssueCreate, request: Request) -> IssueRef:
        with handling(request, incident_id=body.incident_id):
            return orchestrator.create_issue(body)

    @app.patch("/v1/issues/{number}", status_code=204)
    def update_issue(number: int, body: IssueUpdate, request: Request) -> Response:
        with handling(request, issue_number=number):
            orchestrator.update_issue(number, body)
        return Response(status_code=204)

    @app.post("/v1/issues/{number}/comments")
    def comment(number: int, body: CommentCreate, request: Request) -> CommentRef:
        with handling(request, issue_number=number):
            return orchestrator.comment(number, body.body)

    @app.post("/v1/pull-requests")
    def create_pull_request(
        body: PullRequestCreate, request: Request
    ) -> PullRequestRef:
        with handling(
            request, incident_id=body.incident_id, issue_number=body.issue_number
        ):
            return orchestrator.create_pull_request(body)

    @app.post("/v1/knowledge/incidents")
    def knowledge_incident(
        request: Request, record: Annotated[dict[str, Any], Body()]
    ) -> KnowledgeRef:
        key = record.get("incident_key")
        with handling(request, incident_id=key if isinstance(key, str) else None):
            try:
                return orchestrator.record_incident(record)
            except ValidationError as exc:
                errors = exc.errors(
                    include_url=False, include_context=False, include_input=False
                )
                raise HTTPException(422, errors) from None

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _knowledge_database(path: str):
    """The Spanner database named by ``projects/P/instances/I/databases/D``."""
    parts = path.split("/")
    if len(parts) != 6 or parts[0::2] != ["projects", "instances", "databases"]:
        raise ValueError(
            f"KNOWLEDGE_DATABASE must be projects/P/instances/I/databases/D: {path!r}"
        )
    _, project, _, instance, _, database = parts
    # No built-in client metrics: the sre-orchestrator account has no Monitoring role.
    client = spanner.Client(project=project, disable_builtin_metrics=True)
    return client.instance(instance).database(database)


def build_app() -> FastAPI:
    """The uvicorn factory: ``uvicorn sre_orchestrator.main:build_app --factory``."""
    configure_logging("sre-orchestrator")
    settings = load_settings()
    database = _knowledge_database(settings.knowledge_database)
    http = httpx.Client()
    token_source = parse_github_credential(
        settings.github_write_token, repo=settings.github_repo, http=http
    )
    github = GitHubClient(settings.github_repo, token_source, http)
    orchestrator = Orchestrator(
        github, settings, record=partial(record_incident, database)
    )
    return create_app(orchestrator, settings)
