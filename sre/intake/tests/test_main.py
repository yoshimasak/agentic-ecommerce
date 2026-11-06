import base64
import html
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sre_common.commands import Command
from sre_common.incidents import GroupResult, Rejection, RunTicket
from sre_common.markers import marker
from sre_common.orchestrator_api import OrchestratorError
from sre_common.tasks import EnqueueError
from sre_intake.config import load_intake_settings
from sre_intake.main import create_app

REPO = "yoshimasak/agentic-ecommerce"
INC = "inc-20261102-093000-a1b2c3"
GUID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
# The environment Terraform gives sre-intake, minus the settings that have defaults.
INTAKE_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "GITHUB_REPO": REPO,
}


@pytest.fixture
def client(store, enqueuer, orchestrator) -> TestClient:
    settings = load_intake_settings(INTAKE_ENV)
    return TestClient(create_app(store, enqueuer, orchestrator, settings))


def monitoring(
    incident_id: str = "0.nq7x8a1b2c3d",
    *,
    signal: str = "http_5xx",
    policy: str = "cymbal-shop-http-5xx",
) -> dict:
    """A Cloud Monitoring incident notification, payload version 1.2."""
    return {
        "incident": {
            "incident_id": incident_id,
            "started_at": 1793611800,
            "ended_at": None,
            "state": "open",
            "policy_name": policy,
            "policy_user_labels": {"system": "cymbal-shop", "signal": signal},
            "summary": "[Cymbal Store] アラート",
            "url": f"https://console.cloud.google.com/monitoring/alerting/incidents/{incident_id}",
            "severity": "ERROR",
            "resource": {
                "type": "cloud_run_revision",
                "labels": {"service_name": "shop-api"},
            },
            "metric": {"type": "run.googleapis.com/request_count", "labels": {}},
        },
        "version": "1.2",
    }


def envelope(
    payload: dict | None = None,
    *,
    published_at: datetime | None = None,
    data: str | None = None,
    message_id: str = "2070443601311540",
) -> dict:
    """A Pub/Sub push request body around ``payload`` (or raw ``data``)."""
    published = (published_at or datetime.now(UTC)).isoformat().replace("+00:00", "Z")
    if data is None:
        data = base64.b64encode(json.dumps(payload).encode()).decode()
    return {
        "message": {
            "data": data,
            "attributes": {},
            "messageId": message_id,
            "message_id": message_id,
            "publishTime": published,
            "publish_time": published,
        },
        "subscription": "projects/demo-project/subscriptions/sre-alerts-intake",
    }


def command(kind: str = "draft_fix", **fields) -> dict:
    values = {
        "kind": kind,
        "repo": REPO,
        "issue_number": 5,
        "issue_url": f"https://github.com/{REPO}/issues/5",
        "comment_id": 991,
        "author": "yoshimasak",
    }
    values.update(fields)
    return Command(**values).model_dump(mode="json")


def notice_text(body: str, incident_id: str | None) -> str:
    """The text of an intake comment as GitHub shows it, after its marker line."""
    first_line, text = body.split("\n", 1)
    assert first_line == marker(incident_id or "none", "notice")
    return html.unescape(text)


def test_alert_creates_incident_and_enqueues_once(client, store, enqueuer, json_logs):
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    response = client.post("/alerts/pubsub", json=envelope(monitoring()))
    assert response.status_code == 204
    assert enqueuer.calls == [
        {
            "queue": "sre-work",
            "path": "/investigations",
            "body": {"incident_id": INC, "attempt": 1},
            "task_id": f"investigation-{INC}-a1",
            "schedule_in_s": 0,
        }
    ]
    [(name, call)] = store.calls
    assert name == "group_alert"
    assert call["alert"].alert_key == "cloud_monitoring:0.nq7x8a1b2c3d"
    assert abs(datetime.now(UTC) - call["received_at"]) < timedelta(seconds=30)
    [line] = json_logs("alert_received")
    assert (
        line["incident_id"],
        line["alert_key"],
        line["signal"],
        line["outcome"],
    ) == (INC, "cloud_monitoring:0.nq7x8a1b2c3d", "http_5xx", "created")


def test_stale_message_is_acked_and_ignored(client, store, enqueuer, json_logs):
    two_hours_ago = datetime.now(UTC) - timedelta(hours=2)
    response = client.post(
        "/alerts/pubsub", json=envelope(monitoring(), published_at=two_hours_ago)
    )
    assert response.status_code == 204
    assert store.calls == []
    assert enqueuer.calls == []
    [line] = json_logs("alert_ignored")
    assert line["reason"] == "stale"
    assert json_logs("alert_received") == []


def test_unparseable_message_is_acked(client, store, json_logs):
    bodies = [
        envelope(data="%%% not base64 %%%"),
        envelope(data=base64.b64encode(b"not json").decode()),
        envelope({"incident": {"state": "open"}}),  # no incident_id: AlertParseError
        envelope(["not", "an", "object"]),
        {"subscription": "projects/demo-project/subscriptions/x"},
    ]
    for body in bodies:
        assert client.post("/alerts/pubsub", json=body).status_code == 204
    assert store.calls == []
    lines = json_logs("alert_unparseable")
    assert len(lines) == len(bodies)
    assert {line["severity"] for line in lines} == {"ERROR"}


def test_store_failure_returns_500(client, store, enqueuer, json_logs):
    store.error = RuntimeError("firestore unavailable")
    assert client.post("/alerts/pubsub", json=envelope(monitoring())).status_code == 500
    # A failed enqueue is retried by Pub/Sub too; the retry finds the incident queued.
    store.error = None
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    enqueuer.error = EnqueueError("queue unavailable")
    assert client.post("/alerts/pubsub", json=envelope(monitoring())).status_code == 500
    assert len(json_logs("alert_processing_failed")) == 2
    assert json_logs("alert_received") == []


def test_new_signal_on_finished_incident_comments(
    client, store, orchestrator, json_logs
):
    store.group_result = GroupResult("joined", INC, None, notify="loyalty_points_zero")
    store.incidents[INC] = {"incident_id": INC, "issue_number": 9}
    quality = monitoring(
        "0.qa1b2c3d4e5f", signal="loyalty_points_zero", policy="cymbal-shop-loyalty-points-zero"
    )
    response = client.post("/alerts/pubsub", json=envelope(quality))
    assert response.status_code == 204
    [(number, body)] = orchestrator.comments
    assert number == 9
    assert body.startswith(marker(INC, "notice"))
    assert "新しいシグナル loyalty_points_zero" in body
    assert notice_text(body, INC) == (
        "このインシデントに新しいシグナル loyalty_points_zero（cymbal-shop-loyalty-points-zero）が加わりました。"
        "調査し直すには、このIssueに /investigate とコメントしてください。"
    )
    # A failed comment is only logged: the alert is recorded, and a retry would come
    # back as a duplicate that never notifies.
    orchestrator.error = OrchestratorError(502, "GitHub unavailable")
    response = client.post("/alerts/pubsub", json=envelope(quality))
    assert response.status_code == 204
    assert len(json_logs("new_signal_notice_failed")) == 1
    # An incident without an issue yet has nowhere to comment.
    orchestrator.error = None
    store.incidents[INC]["issue_number"] = None
    assert client.post("/alerts/pubsub", json=envelope(quality)).status_code == 204
    assert len(orchestrator.comments) == 2


def test_investigate_conversation_opens_manual_incident(
    client, store, enqueuer, orchestrator
):
    store.manual_result = GroupResult(
        "created", INC, RunTicket(INC, "investigation", 1)
    )
    investigate = command(
        "investigate",
        conversation_id="conv-abc-123",
        issue_number=7,
        issue_url=f"https://github.com/{REPO}/issues/7",
        comment_id=1001,
    )
    response = client.post("/commands", json=investigate)
    assert response.json() == {"status": "enqueued", "incident_id": INC, "reason": None}
    [(_, call)] = [c for c in store.calls if c[0] == "open_manual"]
    assert {k: v for k, v in call.items() if k != "received_at"} == {
        "conversation_id": "conv-abc-123",
        "issue_number": 7,
        "issue_url": f"https://github.com/{REPO}/issues/7",
        "requested_by": "yoshimasak",
    }
    assert [c["task_id"] for c in enqueuer.calls] == [f"investigation-{INC}-a1"]
    assert enqueuer.calls[0]["path"] == "/investigations"
    assert orchestrator.comments == []

    # The same conversation from issue 8 joins; the answer points at issue 7.
    store.manual_result = GroupResult("joined", INC, None)
    store.incidents[INC] = {"incident_id": INC, "issue_number": 7}
    response = client.post(
        "/commands",
        json={**investigate, "issue_number": 8, "comment_id": 1002},
    )
    assert response.json() == {"status": "joined", "incident_id": INC, "reason": None}
    assert len(enqueuer.calls) == 1
    [(number, body)] = orchestrator.comments
    assert number == 8
    assert notice_text(body, INC) == (
        f"同じ会話を調査中です（{INC}）。結果は #7 に投稿します。"
    )


def test_rerun_and_rejections_comment_in_japanese(
    client, store, enqueuer, orchestrator
):
    # An issue without an incident: the hint names the manual command.
    response = client.post(
        "/commands", json=command("investigate", issue_number=4, comment_id=1)
    )
    assert response.json() == {
        "status": "rejected",
        "incident_id": None,
        "reason": "no_incident",
    }
    number, body = orchestrator.comments[-1]
    assert number == 4
    assert notice_text(body, None) == (
        "このIssueに紐づくインシデントがありません。"
        "会話を調べるには /investigate conversationId=<ID> とコメントしてください。"
    )
    # GitHub would drop "<ID>" as an unknown HTML tag, so it goes out escaped.
    assert "<ID>" not in body and "&lt;ID&gt;" in body

    store.issues[5] = INC
    expected = {
        Rejection("investigation_not_done", INC): (
            "調査が完了してから /draft-fix を実行してください。"
        ),
        Rejection("fix_exists", INC, pr_number=12): (
            "修正PRはすでにあります: #12。"
            "修正PRはインシデントごとに1件で、クローズされたPRも作り直しません。"
        ),
        Rejection("fix_in_progress", INC): "修正案を作成中です。",
    }
    for comment_id, (rejection, text) in enumerate(expected.items(), start=10):
        store.fix_result = rejection
        response = client.post("/commands", json=command(comment_id=comment_id))
        assert response.json() == {
            "status": "rejected",
            "incident_id": INC,
            "reason": rejection.reason,
        }
        number, body = orchestrator.comments[-1]
        assert (number, notice_text(body, INC)) == (5, text)

    store.rerun_result = Rejection("investigation_in_progress", INC)
    client.post("/commands", json=command("investigate", comment_id=20))
    assert notice_text(orchestrator.comments[-1][1], INC) == "調査を実行中です。"
    assert enqueuer.calls == []

    # A rerun on the incident's issue queues the next attempt.
    store.rerun_result = RunTicket(INC, "investigation", 2)
    response = client.post("/commands", json=command("investigate", comment_id=21))
    assert response.json() == {"status": "enqueued", "incident_id": INC, "reason": None}
    assert [c["task_id"] for c in enqueuer.calls] == [f"investigation-{INC}-a2"]
    assert ("request_rerun", {"incident_id": INC}) in store.calls


def test_draft_fix_enqueues_fix_task(client, store, enqueuer, orchestrator):
    store.issues[5] = INC
    store.fix_result = RunTicket(INC, "fix", 1)
    response = client.post("/commands", json=command("draft_fix", author="sre-oncall"))
    assert response.json() == {"status": "enqueued", "incident_id": INC, "reason": None}
    assert ("request_fix", {"incident_id": INC, "requested_by": "sre-oncall"}) in (
        store.calls
    )
    assert enqueuer.calls == [
        {
            "queue": "sre-work",
            "path": "/fixes",
            "body": {"incident_id": INC, "attempt": 1},
            "task_id": f"fix-{INC}-a1",
            "schedule_in_s": 0,
        }
    ]
    assert orchestrator.comments == []


def test_duplicate_comment_is_ignored(client, store, enqueuer, orchestrator):
    store.issues[5] = INC
    store.fix_result = RunTicket(INC, "fix", 1)
    first = client.post("/commands", json=command(comment_id=991))
    assert first.json()["status"] == "enqueued"
    again = client.post("/commands", json=command(comment_id=991))
    assert again.status_code == 200
    assert again.json() == {"status": "duplicate", "incident_id": None, "reason": None}
    assert store.names().count("request_fix") == 1
    assert len(enqueuer.calls) == 1
    assert list(store.commands) == ["comment-991"]
    assert orchestrator.comments == []


def test_pr_merged_schedules_resolution(client, store, enqueuer):
    merged = command(
        "pr_merged",
        issue_number=None,
        issue_url="",
        comment_id=None,
        pr_number=15,
        head_ref=f"sre-agent/{INC}",
        merged_at="2026-11-02T10:00:00Z",
        merge_commit_sha="0123456789abcdef0123456789abcdef01234567",
        delivery_id=GUID,
    )
    response = client.post("/commands", json=merged)
    assert response.json() == {"status": "enqueued", "incident_id": INC, "reason": None}
    assert enqueuer.calls == [
        {
            "queue": "sre-resolve",
            "path": "/resolutions",
            "body": {
                "incident_id": INC,
                "pr_number": 15,
                "merged_at": "2026-11-02T10:00:00+00:00",
            },
            "task_id": f"resolve-{INC}-pr15",
            "schedule_in_s": 300,
        }
    ]
    # GitHub redelivers with the same delivery GUID: a duplicate, no second task.
    again = client.post("/commands", json=merged)
    assert again.json() == {"status": "duplicate", "incident_id": None, "reason": None}
    assert len(enqueuer.calls) == 1
    assert list(store.commands) == [f"delivery-{GUID}"]
    # A merge of a branch that names no incident starts nothing.
    stray = {**merged, "head_ref": "sre-agent/not-an-incident", "delivery_id": "d2"}
    assert client.post("/commands", json=stray).json() == {
        "status": "ignored",
        "incident_id": None,
        "reason": "not_agent_branch",
    }
    assert len(enqueuer.calls) == 1
