import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sre_common.commands import Command

from sre_intake import admin, webhooks
from sre_intake.config import WebhookSettings

INTAKE_DIR = Path(__file__).resolve().parents[1]
CLOSED = "inc-20261102-093000-a1b2c3"
SEEDED = "inc-20261103-120000-d4e5f6"


class FakeAdminStore:
    """Records the admin's store calls and returns fixed incident ids."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def close_group(self, group_key: str) -> str | None:
        self.calls.append(("close_group", {"group_key": group_key}))
        return CLOSED

    def seed_drill(self, *, issue_number: int, issue_url: str, evidence: dict) -> str:
        self.calls.append(
            (
                "seed_drill",
                {
                    "issue_number": issue_number,
                    "issue_url": issue_url,
                    "evidence": evidence,
                },
            )
        )
        return SEEDED


def test_close_group_and_seed_drill(monkeypatch, capsys):
    # The drills run the CLI from sre/intake, with the fixture path relative to it.
    monkeypatch.chdir(INTAKE_DIR)
    store = FakeAdminStore()

    assert admin.main(["close-group", "cymbal-shop"], store=store) == 0
    assert store.calls == [("close_group", {"group_key": "cymbal-shop"})]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"group_key": "cymbal-shop", "incident_id": CLOSED}
    ]

    argv = [
        "seed-drill-incident",
        "--issue",
        "5",
        "--fixture",
        "drills/fix_drill_evidence.json",
    ]
    assert admin.main(argv, store=store) == 0
    fixture = json.loads(
        (INTAKE_DIR / "drills" / "fix_drill_evidence.json").read_text()
    )
    issue_url = "https://github.com/yoshimasak/agentic-ecommerce/issues/5"
    assert store.calls[1] == (
        "seed_drill",
        {"issue_number": 5, "issue_url": issue_url, "evidence": fixture},
    )
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"incident_id": SEEDED, "issue_number": 5, "issue_url": issue_url}
    ]

    # The fixture is the drill's evidence draft: what /draft-fix works from.
    [hypothesis] = fixture["hypotheses"]
    assert (hypothesis["kind"], hypothesis["title_ja"]) == (
        "unknown",
        "回帰テストの欠落（ドリル）",
    )
    assert [(ref["path"], ref["role"]) for ref in fixture["evidence"]["code"]] == [
        ("shop/api/src/shop_api/pricing.py", "context"),
        ("shop/api/tests/test_api.py", "context"),
    ]
    assert fixture["recommendation"] == "hotfix"
    assert fixture["recommendation_note_ja"] == (
        "shop/api/tests/test_api.py に、VIP 会員の通常注文で compute_loyalty_points が "
        "0 より大きいポイントを返すことを確かめる回帰テストを1件追加する（本番コードは変更しない）"
    )


def test_command_reaches_intake_directly_or_through_the_relay(capsys):
    """Without a public relay, an operator submits /draft-fix and /investigate:
    straight to sre-intake, or as a signed delivery through the private relay,
    which forwards the very Command the direct route sends."""
    forwarded = []
    answer = {"status": "enqueued", "incident_id": CLOSED}

    class Forwarder:
        def forward(self, path, body):
            forwarded.append((path, body))
            return answer

    relay = TestClient(
        webhooks.create_app(
            WebhookSettings(
                intake_url="https://intake.example",
                github_repo=admin.REPO,
                github_webhook_secret="hook-secret",
            ),
            Forwarder(),
        )
    )
    sent = []

    def handler(request):
        sent.append(request)
        if request.url.path == "/github":
            headers = {k: v for k, v in request.headers.items() if k.startswith("x-")}
            reply = relay.post("/github", content=request.content, headers=headers)
            return httpx.Response(reply.status_code, json=reply.json())
        return httpx.Response(200, json=answer)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    audiences = []

    def id_token(audience):
        audiences.append(audience)
        return "id-token-canary"

    argv = ["command", "--kind", "draft_fix", "--issue", "5", "--via", "intake"]
    assert admin.main(argv, http=http, id_token=id_token) == 0
    direct = sent[-1]
    assert str(direct.url) == f"{admin.INTAKE_URL}/commands"
    assert direct.headers["Authorization"] == "Bearer id-token-canary"
    command = Command.model_validate_json(direct.content)
    assert (command.kind, command.issue_number, command.comment_id) == (
        "draft_fix",
        5,
        None,
    )
    assert command.dedup_key == f"delivery-{command.delivery_id}"
    assert command.delivery_id.startswith("admin-")
    assert command.issue_url == "https://github.com/yoshimasak/agentic-ecommerce/issues/5"

    argv = ["command", "--kind", "investigate", "--issue", "7"]
    argv += ["--conversation-id", "p4drill-2-1"]
    assert (
        admin.main(
            argv, http=http, id_token=id_token, webhook_secret=lambda: "hook-secret"
        )
        == 0
    )
    relayed = sent[-1]
    assert str(relayed.url) == f"{admin.WEBHOOKS_URL}/github"
    assert relayed.headers["Authorization"] == "Bearer id-token-canary"
    ((path, body),) = forwarded
    assert path == "/commands"
    assert body == Command(
        kind="investigate",
        repo=admin.REPO,
        issue_number=7,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/7",
        author="admin-cli",
        conversation_id="p4drill-2-1",
        delivery_id=relayed.headers["X-GitHub-Delivery"],
    ).model_dump(mode="json")
    assert audiences == [admin.INTAKE_URL, admin.WEBHOOKS_URL]
    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [p["answer"] for p in printed] == [answer, answer]

    # A wrong secret never gets through the relay.
    forwarded.clear()
    assert (
        admin.main(argv, http=http, id_token=id_token, webhook_secret=lambda: "x") == 1
    )
    assert forwarded == []


def test_pr_merged_relays_a_signed_pull_request_delivery(capsys):
    """With the relay private, GitHub's pull_request delivery never arrives, so an
    operator records the human merge of an SRE Agent PR: the CLI reads the PR and
    sends the closed+merged delivery through the relay, which forwards pr_merged."""
    forwarded = []

    class Forwarder:
        def forward(self, path, body):
            forwarded.append((path, body))
            return {"status": "recorded"}

    relay = TestClient(
        webhooks.create_app(
            WebhookSettings(
                intake_url="https://intake.example",
                github_repo=admin.REPO,
                github_webhook_secret="hook-secret",
            ),
            Forwarder(),
        )
    )
    pull = {
        "number": 12,
        "merged": True,
        "merged_at": "2026-11-03T12:00:00Z",
        "merge_commit_sha": "a" * 40,
        "head": {"ref": "sre-agent/inc-20261103-120000-a1b2c3"},
        "merged_by": {"login": "yoshimasak"},
    }
    unmerged = dict(pull, number=13, merged=False)

    def handler(request):
        if request.url.host == "api.github.com":
            assert request.headers["Authorization"] == "Bearer gh-read-canary"
            number = int(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(200, json=pull if number == 12 else unmerged)
        headers = {k: v for k, v in request.headers.items() if k.startswith("x-")}
        assert headers["x-github-event"] == "pull_request"
        reply = relay.post("/github", content=request.content, headers=headers)
        return httpx.Response(reply.status_code, json=reply.json())

    http = httpx.Client(transport=httpx.MockTransport(handler))
    kwargs = dict(
        http=http,
        id_token=lambda audience: "id-token-canary",
        webhook_secret=lambda: "hook-secret",
        github_token=lambda: "gh-read-canary",
    )
    assert admin.main(["pr-merged", "--pr", "12"], **kwargs) == 0
    ((path, body),) = forwarded
    assert path == "/commands"
    command = Command.model_validate(body)
    assert (command.kind, command.pr_number, command.head_ref) == (
        "pr_merged",
        12,
        "sre-agent/inc-20261103-120000-a1b2c3",
    )
    assert command.merge_commit_sha == "a" * 40

    # An unmerged PR is refused before anything reaches the relay.
    forwarded.clear()
    assert admin.main(["pr-merged", "--pr", "13"], **kwargs) == 2
    assert forwarded == []
    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert printed[-1] == {"pr": 13, "error": "not_merged"}
