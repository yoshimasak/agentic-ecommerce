import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from github_payloads import INC, REPO, comment_payload, pr_payload
from sre_common.commands import Command
from sre_intake import webhooks
from sre_intake.config import WebhookSettings
from sre_intake.webhooks import HttpIntakeForwarder, create_app

SECRET = "test-webhook-secret"
INTAKE_URL = "https://sre-intake.test"
DELIVERY = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
SIGNED = object()


class FakeIntake:
    """sre-intake behind an httpx MockTransport: records requests, answers or fails."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.answer: dict = {"status": "enqueued", "incident_id": INC, "reason": None}
        self.error: Exception | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return httpx.Response(self.status, json=self.answer)


@pytest.fixture
def intake() -> FakeIntake:
    return FakeIntake()


@pytest.fixture
def client(intake: FakeIntake) -> TestClient:
    http = httpx.Client(transport=httpx.MockTransport(intake.handle))
    forwarder = HttpIntakeForwarder(INTAKE_URL, http, lambda: "intake-id-token")
    settings = WebhookSettings(
        intake_url=INTAKE_URL, github_repo=REPO, github_webhook_secret=SECRET
    )
    return TestClient(create_app(settings, forwarder))


def post_event(
    client: TestClient,
    event: str,
    payload: dict,
    *,
    delivery: str = DELIVERY,
    signature: object = SIGNED,
) -> httpx.Response:
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
    }
    if signature is SIGNED:
        digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        headers["X-Hub-Signature-256"] = f"sha256={digest}"
    elif signature is not None:
        headers["X-Hub-Signature-256"] = signature
    return client.post("/github", content=body, headers=headers)


def test_bad_signature_is_401_and_not_forwarded(client, intake):
    for signature in ("sha256=00", None):
        response = post_event(
            client, "issue_comment", comment_payload(), signature=signature
        )
        assert response.status_code == 401
    assert intake.requests == []


def test_ping_answers_pong(monkeypatch, json_logs):
    # build_app wires the production relay from the environment Terraform sets.
    monkeypatch.setenv("INTAKE_URL", INTAKE_URL)
    monkeypatch.setenv("GITHUB_REPO", REPO)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    client = TestClient(webhooks.build_app())
    ping = {"zen": "Keep it logically awesome.", "hook_id": 12345}
    response = post_event(client, "ping", ping)
    assert response.status_code == 200
    assert response.json() == {"status": "pong"}
    [line] = json_logs("github_ping")
    assert (line["service"], line["delivery_id"]) == ("sre-webhooks", DELIVERY)
    assert client.get("/health").json() == {"status": "ok"}


def test_valid_comment_is_forwarded_and_status_returned(client, intake):
    response = post_event(client, "issue_comment", comment_payload("/draft-fix"))
    assert response.status_code == 200
    assert response.json() == {"status": "enqueued", "incident_id": INC, "reason": None}
    [request] = intake.requests
    assert (request.method, str(request.url)) == ("POST", f"{INTAKE_URL}/commands")
    assert request.headers["Authorization"] == "Bearer intake-id-token"
    assert request.extensions["timeout"] == {
        "connect": 10.0,
        "read": 10.0,
        "write": 10.0,
        "pool": 10.0,
    }
    assert Command.model_validate_json(request.content) == Command(
        kind="draft_fix",
        repo=REPO,
        issue_number=3,
        issue_url=f"https://github.com/{REPO}/issues/3",
        comment_id=991,
        author="yoshimasak",
        delivery_id=DELIVERY,
    )
    # A merged SRE Agent PR is forwarded the same way; its delivery id is its dedup key.
    intake.answer = {"status": "enqueued", "incident_id": INC, "reason": None}
    response = post_event(client, "pull_request", pr_payload(), delivery="d-merge-15")
    assert response.status_code == 200
    merged = Command.model_validate_json(intake.requests[1].content)
    assert (merged.kind, merged.pr_number, merged.dedup_key) == (
        "pr_merged",
        15,
        "delivery-d-merge-15",
    )


def test_forward_failure_is_502(client, intake, json_logs):
    intake.status = 500
    intake.answer = {"detail": "Internal Server Error"}
    response = post_event(client, "issue_comment", comment_payload())
    assert response.status_code == 502
    intake.error = httpx.ConnectError("connection refused")
    response = post_event(client, "issue_comment", comment_payload(comment_id=992))
    assert response.status_code == 502
    assert len(intake.requests) == 2
    assert len(json_logs("intake_forward_failed")) == 2


def test_ignored_event_returns_reason(client, intake, json_logs):
    body = f"<!-- sre-agent incident={INC} kind=notice -->\n/draft-fix"
    response = post_event(client, "issue_comment", comment_payload(body))
    assert response.status_code == 200
    assert response.json() == {"status": "ignored", "reason": "agent_marker"}
    assert intake.requests == []
    [line] = json_logs("github_event_ignored")
    assert (line["event"], line["reason"], line["delivery_id"]) == (
        "issue_comment",
        "agent_marker",
        DELIVERY,
    )
    # Events the relay does not handle are ignored with their own reason.
    response = post_event(client, "push", {"ref": "refs/heads/main"}, delivery="d-push")
    assert response.json() == {"status": "ignored", "reason": "unsupported_event"}
    assert json_logs("github_event_ignored")[-1]["reason"] == "unsupported_event"
    assert intake.requests == []

    # issues イベント（swe-agent ラベル付与）は /commands に転送される
    swe_issue = {
        "action": "labeled",
        "repository": {"full_name": "yoshimasak/agentic-ecommerce"},
        "sender": {"login": "yoshimasak", "type": "User"},
        "label": {"name": "swe-agent"},
        "issue": {
            "number": 25,
            "html_url": "https://github.com/yoshimasak/agentic-ecommerce/issues/25",
            "body": "お気に入り機能",
            "author_association": "OWNER",
            "user": {"login": "yoshimasak", "type": "User"},
            "labels": [{"name": "swe-agent"}],
        },
    }
    response = post_event(client, "issues", swe_issue, delivery="d-swe")
    assert response.status_code == 200
    assert len(intake.requests) == 1
    forwarded = json.loads(intake.requests[0].content)
    assert forwarded["kind"] == "implement"
    assert forwarded["issue_number"] == 25
