"""swe-agent: Cloud Tasks ``swe-work`` キューから Issue 機能実装タスクを受け取り実行する FastAPI サービス。"""

import logging

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from google.cloud import firestore, spanner
from pydantic import BaseModel
from shop_common import configure_logging
from sre_common.github import GitHubClient, parse_github_credential
from sre_common.orchestrator_api import OrchestratorClient, id_token_provider
from sre_common.swe_tasks import FirestoreSweTaskStore

from swe_agent.config import Settings, load_settings
from swe_agent.implement import SpannerKnowledgeReader, SweDeps, run_implement
from swe_agent.mcp import mint_reader_token
from swe_agent.runner import AntigravityRunner
from swe_agent.sandbox import (
    CloudRunSandbox,
    NoSandbox,
    Workspace,
    clone_for_run,
    sandbox_available,
)
from swe_agent.selfcheck import run_selfcheck

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 30.0
ORCHESTRATOR_TIMEOUT_S = 120.0


class SweTaskRequest(BaseModel):
    task_id: str
    issue_number: int
    attempt: int


def create_app(deps: SweDeps, settings: Settings) -> FastAPI:
    app = FastAPI(title="swe-agent")

    @app.post("/tasks")
    async def tasks(body: SweTaskRequest) -> JSONResponse:
        outcome = await run_implement(
            body.task_id, body.issue_number, body.attempt, deps, settings
        )
        code = 409 if outcome.status == "in_progress" else 200
        return JSONResponse(
            status_code=code,
            content={"status": outcome.status, "pr_number": outcome.pr_number},
        )

    @app.post("/selfcheck")
    async def selfcheck() -> dict:
        try:
            return await run_selfcheck(deps, settings)
        except Exception as exc:  # noqa: BLE001
            logger.exception("swe_selfcheck_failed")
            return {"error": f"{type(exc).__name__}: {exc}"}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _knowledge_database(path: str):
    parts = path.split("/")
    if len(parts) != 6 or parts[0::2] != ["projects", "instances", "databases"]:
        raise ValueError(
            f"KNOWLEDGE_DATABASE must be projects/P/instances/I/databases/D: {path!r}"
        )
    _, project, _, instance, _, database = parts
    client = spanner.Client(project=project, disable_builtin_metrics=True)
    return client.instance(instance).database(database)


def build_app() -> FastAPI:
    configure_logging("swe-agent")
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

    def sandbox_factory(ws: Workspace):
        return CloudRunSandbox(ws.root) if sandbox_available() else NoSandbox()

    def cloner(ws: Workspace, repo: str, sha: str) -> None:
        clone_token = (
            github.token if github.uses_github_app else settings.github_read_token
        )
        clone_for_run(ws, repo=repo, sha=sha, token=clone_token)

    deps = SweDeps(
        store=FirestoreSweTaskStore(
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
        knowledge=SpannerKnowledgeReader(
            _knowledge_database(settings.knowledge_database)
        ),
        mint_token=lambda min_valid_s: mint_reader_token(
            settings.reader_sa_email, min_valid_s=min_valid_s
        ),
        sandbox_factory=sandbox_factory,
        cloner=cloner,
    )
    return create_app(deps, settings)
