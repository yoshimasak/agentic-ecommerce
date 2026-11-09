"""sre-intake における SWE エージェントのコマンド受付・重複排除の単体テスト。"""

import httpx
from fastapi.testclient import TestClient
from sre_common.incidents import GroupResult, RunTicket
from sre_common.orchestrator_api import OrchestratorClient
from sre_common.swe_tasks import InMemorySweTaskStore
from sre_intake.config import IntakeSettings
from sre_intake.main import create_app


class _FakeIncidentStore:
    def __init__(self) -> None:
        self.commands: dict[str, dict] = {}

    def record_command(self, key: str, command: dict) -> bool:
        if key in self.commands:
            return False
        self.commands[key] = command
        return True

    def group_alert(self, alert, *, received_at):  # pragma: no cover
        return GroupResult("created", "inc-1", RunTicket("inc-1", "investigation", 1))


class _FakeEnqueuer:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def enqueue(self, **kwargs) -> str:
        self.calls.append(kwargs)
        return "created"


def test_intake_dispatches_swe_implement_and_suppresses_label_duplicates():
    comments_posted: list[tuple[int, str]] = []

    def orch_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/comments"):
            issue_num = int(request.url.path.split("/")[3])
            import json

            comments_posted.append((issue_num, json.loads(request.content)["body"]))
            return httpx.Response(200, json={"id": 1, "url": "https://example/c/1"})
        return httpx.Response(404)

    orchestrator = OrchestratorClient(
        "https://orch.test",
        httpx.Client(transport=httpx.MockTransport(orch_handler)),
        lambda: "tok",
    )
    settings = IntakeSettings(
        google_cloud_project="demo-project",
        tasks_sa_email="sre-tasks@demo-project.iam.gserviceaccount.com",
        agent_url="https://sre-agent.test",
        orchestrator_url="https://orch.test",
        github_repo="yoshimasak/agentic-ecommerce",
        swe_agent_url="https://swe-agent.test",
        swe_tasks_queue="swe-work",
    )
    swe_store = InMemorySweTaskStore()
    swe_enqueuer = _FakeEnqueuer()
    app = create_app(
        _FakeIncidentStore(),
        _FakeEnqueuer(),
        orchestrator,
        settings,
        swe_store=swe_store,
        swe_enqueuer=swe_enqueuer,
    )
    client = TestClient(app)

    # 1. opened イベント由来の implement -> swe-work キューへ投入
    res1 = client.post(
        "/commands",
        json={
            "kind": "implement",
            "repo": "yoshimasak/agentic-ecommerce",
            "issue_number": 30,
            "issue_url": "https://github.com/yoshimasak/agentic-ecommerce/issues/30",
            "author": "yoshimasak",
            "trigger_source": "label",
            "delivery_id": "deliv-1",
        },
    )
    assert res1.status_code == 200
    assert res1.json() == {"status": "enqueued", "incident_id": "swe-issue-30", "reason": None}
    assert swe_enqueuer.calls == [
        {
            "queue": "swe-work",
            "path": "/tasks",
            "body": {"task_id": "swe-issue-30", "issue_number": 30, "attempt": 1},
            "task_id": "implement-swe-issue-30-a1",
        }
    ]

    # 2. 直後に届く labeled イベント由来の implement -> 重複コメント無しで ignored
    res2 = client.post(
        "/commands",
        json={
            "kind": "implement",
            "repo": "yoshimasak/agentic-ecommerce",
            "issue_number": 30,
            "issue_url": "https://github.com/yoshimasak/agentic-ecommerce/issues/30",
            "author": "yoshimasak",
            "trigger_source": "label",
            "delivery_id": "deliv-2",
        },
    )
    assert res2.json() == {
        "status": "ignored",
        "incident_id": "swe-issue-30",
        "reason": "already_active",
    }
    assert len(swe_enqueuer.calls) == 1
    assert comments_posted == []

    # 3. 実行中に /implement コメント -> Issue に実行中通知コメントを返して rejected
    swe_store.claim_run("swe-issue-30", 1, lease_s=120)
    res3 = client.post(
        "/commands",
        json={
            "kind": "implement",
            "repo": "yoshimasak/agentic-ecommerce",
            "issue_number": 30,
            "issue_url": "https://github.com/yoshimasak/agentic-ecommerce/issues/30",
            "author": "yoshimasak",
            "trigger_source": "comment",
            "comment_id": 777,
        },
    )
    assert res3.json() == {
        "status": "rejected",
        "incident_id": "swe-issue-30",
        "reason": "in_progress",
    }
    assert len(comments_posted) == 1
    assert "実行中です" in comments_posted[0][1]
