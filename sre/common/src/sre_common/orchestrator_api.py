"""Orchestrator API client."""

import time
from typing import Callable, Literal

import httpx
from pydantic import BaseModel

import google.auth
import google.auth.transport.requests
import google.oauth2.id_token


class IssueCreate(BaseModel):
    """Request to create an issue."""

    incident_id: str
    title: str
    body: str
    labels: list[str]


class IssueUpdate(BaseModel):
    """Request to update an issue."""

    title: str | None = None
    body: str


class IssueRef(BaseModel):
    """Reference to an issue."""

    number: int
    url: str
    created: bool


class CommentRef(BaseModel):
    """Reference to a comment."""

    id: int
    url: str


class PullRequestCreate(BaseModel):
    """Request to create a pull request."""

    incident_id: str
    issue_number: int
    base_sha: str
    title: str
    body: str
    patch: str
    agent_kind: Literal["sre", "swe"] = "sre"


class PullRequestRef(BaseModel):
    """Reference to a pull request."""

    number: int
    url: str
    draft: bool
    branch: str
    head_sha: str
    created: bool


class KnowledgeRef(BaseModel):
    """Reference to a knowledge graph incident."""

    graph_incident_id: str


class OrchestratorError(Exception):
    """Orchestrator API error."""

    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(f"Orchestrator error {status}: {detail}")


def id_token_provider(audience: str) -> Callable[[], str]:
    """Create an ID token provider with caching."""
    cache = {"token": None, "fetch_time": 0}

    def get_token() -> str:
        now = time.time()
        # Refresh if not cached or more than 3000s (50 minutes) since fetch
        if cache["token"] is None or now >= cache["fetch_time"] + 3000:
            token = google.oauth2.id_token.fetch_id_token(
                google.auth.transport.requests.Request(), audience
            )
            # Cache for exactly 3000s (50 minutes) from fetch time
            cache["token"] = token
            cache["fetch_time"] = now
        return cache["token"]

    return get_token


class OrchestratorClient:
    """Client for the SRE orchestrator API."""

    def __init__(
        self,
        base_url: str,
        http: httpx.Client,
        id_token: Callable[[], str],
    ):
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.id_token = id_token

    def _request(
        self, method: str, path: str, json: dict | None = None
    ) -> httpx.Response:
        """Make an authenticated request."""
        token = self.id_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}{path}"
        response = self.http.request(method, url, headers=headers, json=json)

        if response.status_code >= 400:
            body = response.json() if response.content else {}
            detail = body.get("detail", "Unknown error")
            raise OrchestratorError(response.status_code, detail)

        return response

    def create_issue(self, req: IssueCreate) -> IssueRef:
        """Create an issue."""
        response = self._request("POST", "/v1/issues", json=req.model_dump())
        data = response.json()
        return IssueRef(**data)

    def update_issue(self, number: int, req: IssueUpdate) -> None:
        """Update an issue."""
        self._request("PATCH", f"/v1/issues/{number}", json=req.model_dump())

    def comment(self, number: int, body: str) -> CommentRef:
        """Create a comment on an issue."""
        response = self._request(
            "POST", f"/v1/issues/{number}/comments", json={"body": body}
        )
        data = response.json()
        return CommentRef(**data)

    def create_pull_request(self, req: PullRequestCreate) -> PullRequestRef:
        """Create a pull request."""
        response = self._request(
            "POST",
            "/v1/pull-requests",
            json=req.model_dump(exclude_defaults=True),
        )
        data = response.json()
        return PullRequestRef(**data)

    def record_incident(self, record: dict) -> KnowledgeRef:
        """Record an incident in the knowledge graph."""
        response = self._request("POST", "/v1/knowledge/incidents", json=record)
        data = response.json()
        return KnowledgeRef(**data)
