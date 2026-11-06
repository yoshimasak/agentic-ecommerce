"""sre-agent: runs the investigations, fixes and knowledge write-backs that Cloud
Tasks delivers, and the selfcheck.

- ``POST /investigations`` and ``POST /fixes`` take ``{incident_id, attempt}``. A
  live run answers 409, so Cloud Tasks delivers again later; anything else answers
  200 with the outcome's status. A run that crashed stops renewing its lease, and
  the retry, at least 150 s later, finds it expired and reclaims the run.
- ``POST /resolutions`` answers 503 while the PR is not indexed yet, so Cloud Tasks
  polls; otherwise 200.
- ``POST /selfcheck`` always answers 200 with the report, failed checks included:
  a retry would repeat a Gemini-billed smoke run.
"""

import logging
from datetime import datetime

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from google.cloud import firestore, run_v2, spanner, tasks_v2
from pydantic import BaseModel
from shop_common import configure_logging
from sre_common.github import GitHubClient, parse_github_credential
from sre_common.incidents import FirestoreIncidentStore
from sre_common.orchestrator_api import OrchestratorClient, id_token_provider
from sre_common.tasks import CloudTasksEnqueuer

from sre_agent.config import Settings, load_settings
from sre_agent.deps import AgentDeps, SpannerKnowledgeReader
from sre_agent.fix import run_fix
from sre_agent.investigate import run_investigation
from sre_agent.mcp import langfuse_basic
from sre_agent.resolve import run_resolution
from sre_agent.runner import AntigravityRunner
from sre_agent.sandbox import CloudRunSandbox, NoSandbox, sandbox_available
from sre_agent.selfcheck import run_selfcheck
from sre_agent.tokens import ReaderToken, mint_reader_token
from sre_agent.verify import LiveVerifier
from sre_agent.workspace import Workspace, clone_for_run

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 30.0
# Opening a PR fetches, applies and pushes on the orchestrator; a fix run keeps
# about 300 s of its 1800 s deadline for the clone, the patch and the PR.
ORCHESTRATOR_TIMEOUT_S = 120.0


class RunRequest(BaseModel):
    incident_id: str
    attempt: int


class ResolutionRequest(BaseModel):
    incident_id: str
    pr_number: int
    merged_at: datetime | None = None


def _status(status: str) -> JSONResponse:
    code = 409 if status == "in_progress" else 200
    return JSONResponse(status_code=code, content={"status": status})


def create_app(deps: AgentDeps, settings: Settings) -> FastAPI:
    app = FastAPI(title="sre-agent")

    @app.post("/investigations")
    async def investigations(body: RunRequest) -> JSONResponse:
        outcome = await run_investigation(
            body.incident_id, body.attempt, deps, settings
        )
        return _status(outcome.status)

    @app.post("/fixes")
    async def fixes(body: RunRequest) -> JSONResponse:
        outcome = await run_fix(body.incident_id, body.attempt, deps, settings)
        return _status(outcome.status)

    @app.post("/resolutions")
    def resolutions(body: ResolutionRequest) -> JSONResponse:
        outcome = run_resolution(
            body.incident_id, body.pr_number, body.merged_at, deps, settings
        )
        code = 503 if outcome.status == "not_indexed" else 200
        return JSONResponse(status_code=code, content={"status": outcome.status})

    @app.post("/selfcheck")
    async def selfcheck() -> dict:
        try:
            return await run_selfcheck(deps, settings)
        except Exception as exc:  # the answer is always 200
            logger.exception("selfcheck_failed")
            return {"error": f"{type(exc).__name__}: {exc}"}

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
    # No built-in client metrics: the sre-agent account has no Monitoring role.
    client = spanner.Client(project=project, disable_builtin_metrics=True)
    return client.instance(instance).database(database)


def build_app() -> FastAPI:
    """The uvicorn factory: ``uvicorn sre_agent.main:build_app --factory``."""
    configure_logging("sre-agent")
    # httpx logs every request at INFO; the flows log their own outcomes.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    http = httpx.Client(timeout=HTTP_TIMEOUT_S)
    read_perms = {"contents": "read", "issues": "read", "pull_requests": "read"}
    token_source = parse_github_credential(
        settings.github_read_token,
        repo=settings.github_repo,
        http=http,
        permissions=read_perms,
    )
    github = GitHubClient(settings.github_repo, token_source, http)
    basic = langfuse_basic(settings.langfuse_public_key, settings.langfuse_secret_key)

    def firestore_reader(token: ReaderToken) -> firestore.Client:
        return firestore.Client(
            project=settings.google_cloud_project,
            database=settings.shop_firestore_database,
            credentials=token.credentials(),
        )

    def sandbox_factory(ws: Workspace):
        return CloudRunSandbox(ws.root) if sandbox_available() else NoSandbox()

    def cloner(ws: Workspace, repo: str, sha: str) -> None:
        clone_token = (
            github.token if github.uses_github_app else settings.github_read_token
        )
        clone_for_run(ws, repo=repo, sha=sha, token=clone_token)

    def verifier_factory(ws, token, deploys, alerts) -> LiveVerifier:
        return LiveVerifier(
            ws,
            github,
            token,
            settings.langfuse_base_url,
            basic,
            firestore_reader(token),
            deploys,
            alerts,
            http,
            project=settings.google_cloud_project,
        )

    deps = AgentDeps(
        store=FirestoreIncidentStore(
            firestore.Client(
                project=settings.google_cloud_project,
                database=settings.firestore_database,
            )
        ),
        runner=AntigravityRunner(settings),
        orchestrator=OrchestratorClient(
            settings.orchestrator_url,
            httpx.Client(timeout=ORCHESTRATOR_TIMEOUT_S),
            id_token_provider(settings.orchestrator_url),
        ),
        github=github,
        run_client=run_v2.RevisionsClient(),
        knowledge=SpannerKnowledgeReader(
            _knowledge_database(settings.knowledge_database)
        ),
        enqueuer=CloudTasksEnqueuer(
            tasks_v2.CloudTasksClient(),
            project=settings.google_cloud_project,
            region=settings.region,
            target_url=settings.agent_url,
            sa_email=settings.tasks_sa_email,
        ),
        mint_token=lambda min_valid_s: mint_reader_token(
            settings.reader_sa_email, min_valid_s=min_valid_s
        ),
        sandbox_factory=sandbox_factory,
        cloner=cloner,
        verifier_factory=verifier_factory,
        firestore_reader=firestore_reader,
    )
    return create_app(deps, settings)
