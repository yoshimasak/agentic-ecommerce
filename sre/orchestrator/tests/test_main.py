import json
import logging

import pytest
from fastapi.testclient import TestClient
from shop_common import configure_logging
from shop_knowledge.incidents import IncidentRecord
from sre_common.github import GitHubError
from sre_common.orchestrator_api import (
    CommentRef,
    IssueCreate,
    IssueRef,
    IssueUpdate,
    KnowledgeRef,
    OrchestratorClient,
    OrchestratorError,
    PullRequestCreate,
    PullRequestRef,
)

from sre_orchestrator import main
from sre_orchestrator.config import Settings
from sre_orchestrator.gitops import GitCommandError, PatchApplyError, PolicyViolation

INCIDENT = "inc-20261102-093000-a1b2c3"
SETTINGS = Settings(
    google_cloud_project="demo-project",
    github_repo="yoshimasak/agentic-ecommerce",
    github_write_token="ghp_write_canary",
    knowledge_database=(
        "projects/demo-project/instances/sre-knowledge/databases/shop-graph"
    ),
)
ISSUE_URL = "https://github.com/yoshimasak/agentic-ecommerce/issues/3"
PULL = PullRequestRef(
    number=42,
    url="https://github.com/yoshimasak/agentic-ecommerce/pull/42",
    draft=False,
    branch=f"sre-agent/{INCIDENT}",
    head_sha="b" * 40,
    created=True,
)
PR_REQUEST = PullRequestCreate(
    incident_id=INCIDENT,
    issue_number=3,
    base_sha="a" * 40,
    title="応答フィールド名を修正",
    body="本文",
    patch="diff --git a/shop/x.py b/shop/x.py\n",
)
RECORD = {
    "incident_key": INCIDENT,
    "title": "テスト用インシデント",
    "summary": "テスト用の記録です。",
    "root_cause": "テスト用",
    "status": "open",
    "started_at": "2026-11-02T09:30:00Z",
}


class FakeOrchestrator:
    """Records each call; ``errors[method]`` makes that method raise."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.errors: dict[str, BaseException] = {}

    def _call(self, method: str, *args):
        self.calls.append((method, *args))
        if method in self.errors:
            raise self.errors[method]

    def create_issue(self, req: IssueCreate) -> IssueRef:
        self._call("create_issue", req)
        return IssueRef(number=3, url=ISSUE_URL, created=True)

    def update_issue(self, number: int, req: IssueUpdate) -> None:
        self._call("update_issue", number, req)

    def comment(self, number: int, body: str) -> CommentRef:
        self._call("comment", number, body)
        return CommentRef(id=901, url=f"{ISSUE_URL}#issuecomment-901")

    def create_pull_request(self, req: PullRequestCreate) -> PullRequestRef:
        self._call("create_pull_request", req)
        return PULL

    def record_incident(self, record: dict) -> KnowledgeRef:
        self._call("record_incident", record)
        IncidentRecord.model_validate(record)  # as the real service does
        return KnowledgeRef(graph_incident_id="graph-incident-0001")


@pytest.fixture
def root_logger():
    """Restores the root logger's handlers and level after the test."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield root
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def json_logs(capsys, root_logger):
    """The service's JSON logging; returns a reader for its lines so far.

    httpx2's own "HTTP Request: ..." lines (from the test client) are left out.
    """
    configure_logging("sre-orchestrator")

    def read() -> list[dict]:
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return [line for line in lines if line["message"].split()[0] != "HTTP"]

    return read


def test_routes_and_error_mapping(json_logs):
    fake = FakeOrchestrator()
    http = TestClient(main.create_app(fake, SETTINGS), base_url="http://orchestrator")
    client = OrchestratorClient("http://orchestrator", http, id_token=lambda: "tok")

    # Every route, through the client that sre-agent and sre-intake use.
    issue = IssueCreate(incident_id=INCIDENT, title="t", body="b", labels=["sre-agent"])
    assert client.create_issue(issue) == IssueRef(number=3, url=ISSUE_URL, created=True)
    assert client.update_issue(3, IssueUpdate(body="本文")) is None
    assert client.comment(3, "コメント") == CommentRef(
        id=901, url=f"{ISSUE_URL}#issuecomment-901"
    )
    assert client.create_pull_request(PR_REQUEST) == PULL
    assert client.record_incident(RECORD) == KnowledgeRef(
        graph_incident_id="graph-incident-0001"
    )
    assert fake.calls == [
        ("create_issue", issue),
        ("update_issue", 3, IssueUpdate(body="本文")),
        ("comment", 3, "コメント"),
        ("create_pull_request", PR_REQUEST),
        ("record_incident", RECORD),
    ]
    assert http.patch("/v1/issues/3", json={"body": "x"}).status_code == 204
    assert http.get("/health").json() == {"status": "ok"}
    assert json_logs() == []  # success lines come from the service, not the routes

    def failure(method: str, error: BaseException, call) -> tuple[int, object]:
        fake.errors = {method: error}
        with pytest.raises(OrchestratorError) as exc:
            call()
        return exc.value.status, exc.value.detail

    def pr():
        return client.create_pull_request(PR_REQUEST)

    violations = ["path not allowed: infra/main.tf", "mode change: shop/run.sh"]
    assert failure("create_pull_request", PolicyViolation(violations), pr) == (
        422,
        {"violations": violations},
    )
    response = http.post("/v1/pull-requests", json=PR_REQUEST.model_dump())
    assert response.json() == {"detail": {"violations": violations}}
    assert failure(
        "create_pull_request", PatchApplyError("error: patch failed: x:1"), pr
    ) == (409, "patch does not apply")
    already = GitHubError(
        422,
        "Validation Failed",
        ["A pull request already exists for yoshimasak:sre-agent/x."],
    )
    assert failure("create_pull_request", already, pr) == (
        502,
        (
            "GitHub API error 422: Validation Failed "
            "(A pull request already exists for yoshimasak:sre-agent/x.)"
        ),
    )
    assert failure(
        "comment", GitHubError(404, "Not Found", []), lambda: client.comment(99, "x")
    ) == (502, "GitHub API error 404: Not Found")
    assert failure(
        "create_pull_request", GitCommandError("git push failed (128): denied"), pr
    ) == (502, "git push failed (128): denied")
    assert failure(
        "create_issue", RuntimeError("boom"), lambda: client.create_issue(issue)
    ) == (500, "internal error")
    fake.errors = {}
    with pytest.raises(OrchestratorError) as exc:
        client.record_incident({**RECORD, "status": "closed"})
    assert exc.value.status == 422
    assert [error["loc"] for error in exc.value.detail] == [["status"]]

    # Each failure is one line named by its event, with the request's context bound.
    lines = [
        (
            line["severity"],
            line["message"].split("\n")[0],
            line.get("incident_id"),
            line.get("issue_number"),
        )
        for line in json_logs()
    ]
    assert lines == [
        ("WARNING", "patch_rejected", INCIDENT, 3),
        ("WARNING", "patch_rejected", INCIDENT, 3),
        ("WARNING", "patch_apply_failed", INCIDENT, 3),
        ("ERROR", "github_error", INCIDENT, 3),
        ("ERROR", "github_error", None, 99),
        ("ERROR", "git_failed", INCIDENT, 3),
        ("ERROR", "internal_error", INCIDENT, None),
    ]


def test_build_app_wires_settings_and_knowledge_database(monkeypatch, root_logger):
    opened = []

    class FakeSpanner:
        def __init__(self, **kwargs):
            opened.append(("client", kwargs))

        def instance(self, name):
            opened.append(("instance", name))
            return self

        def database(self, name):
            opened.append(("database", name))
            return f"database:{name}"

    env = {
        "GOOGLE_CLOUD_PROJECT": "demo-project",
        "GITHUB_REPO": "yoshimasak/agentic-ecommerce",
        "GITHUB_WRITE_TOKEN": "ghp_write_canary\n",
        "KNOWLEDGE_DATABASE": (
            "projects/demo-project/instances/sre-knowledge/databases/shop-graph"
        ),
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(main.spanner, "Client", FakeSpanner)

    app = main.build_app()

    assert opened == [
        ("client", {"project": "demo-project", "disable_builtin_metrics": True}),
        ("instance", "sre-knowledge"),
        ("database", "shop-graph"),
    ]
    assert TestClient(app).get("/health").json() == {"status": "ok"}
    paths = {
        (route.path, method)
        for route in app.routes
        for method in getattr(route, "methods", None) or ()
    }
    assert {
        ("/v1/issues", "POST"),
        ("/v1/issues/{number}", "PATCH"),
        ("/v1/issues/{number}/comments", "POST"),
        ("/v1/pull-requests", "POST"),
        ("/v1/knowledge/incidents", "POST"),
        ("/health", "GET"),
    } <= paths

    monkeypatch.setenv("KNOWLEDGE_DATABASE", "shop-graph")
    with pytest.raises(ValueError, match="KNOWLEDGE_DATABASE"):
        main.build_app()
