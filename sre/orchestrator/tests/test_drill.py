import base64
import io
import json
from datetime import UTC, datetime
from unittest import mock

import httpx
import pytest
from google.oauth2.credentials import Credentials
from sre_common.github import (
    CommentInfo,
    GitHubClient,
    GitHubError,
    IssueInfo,
    PullInfo,
)

from sre_orchestrator import drill

REPO_URL = "https://github.com/yoshimasak/agentic-ecommerce"


def issue(number: int, title: str) -> IssueInfo:
    return IssueInfo(
        number=number,
        url=f"{REPO_URL}/issues/{number}",
        title=title,
        body="",
        state="open",
    )


def pull(number: int, head_ref: str) -> PullInfo:
    return PullInfo(
        number=number,
        url=f"{REPO_URL}/pull/{number}",
        title="fix: x",
        state="open",
        draft=False,
        merged_at=None,
        merge_commit_sha=None,
        head_ref=head_ref,
        head_sha="b" * 40,
    )


def run(client, *argv: str) -> tuple[int, list[dict], str]:
    out, err = io.StringIO(), io.StringIO()
    code = drill.main(list(argv), client=client, out=out, err=err)
    return (
        code,
        [json.loads(line) for line in out.getvalue().splitlines()],
        err.getvalue(),
    )


def test_drill_cli_commands_call_client():
    # autospec: every call must match GitHubClient's real signatures.
    client = mock.create_autospec(GitHubClient, instance=True)
    client.create_comment.return_value = CommentInfo(
        id=901, url=f"{REPO_URL}/issues/3#issuecomment-901"
    )
    client.create_issue.return_value = issue(5, "drill: orchestrator token check")
    client.get_pull.side_effect = lambda number: {
        42: pull(42, "sre-agent/inc-20261102-093000-a1b2c3"),
        43: pull(43, "feature/human-work"),
        44: pull(44, "sre-agent/not-an-incident"),
    }.get(number)
    client.list_issues.return_value = [issue(6, "[SRE] a"), issue(7, "[SRE] b")]

    assert run(client, "comment", "--issue", "3", "--body", "/draft-fix") == (
        0,
        [{"id": 901, "url": f"{REPO_URL}/issues/3#issuecomment-901"}],
        "",
    )
    client.create_comment.assert_called_once_with(3, "/draft-fix")

    code, [created], _ = run(
        client, "create-issue", "--title", "drill: orchestrator token check"
    )
    assert code == 0
    assert created == {
        "number": 5,
        "url": f"{REPO_URL}/issues/5",
        "title": "drill: orchestrator token check",
        "state": "open",
    }
    client.create_issue.assert_called_once_with(
        "drill: orchestrator token check", "", labels=["drill"]
    )
    client.ensure_label.assert_called_once_with("drill", "c5def5", "訓練・テスト用")

    assert run(client, "close-issue", "5") == (
        0,
        [{"number": 5, "state": "closed"}],
        "",
    )
    client.close_issue.assert_called_once_with(5)

    assert run(client, "close-pr", "42", "--delete-branch") == (
        0,
        [
            {
                "number": 42,
                "state": "closed",
                "deleted_branch": "sre-agent/inc-20261102-093000-a1b2c3",
            }
        ],
        "",
    )
    client.close_pull.assert_called_once_with(42)
    client.delete_branch.assert_called_once_with("sre-agent/inc-20261102-093000-a1b2c3")

    # Only SRE Agent branches are ever deleted; nothing is closed otherwise.
    for number, branch in (
        (43, "feature/human-work"),
        (44, "sre-agent/not-an-incident"),
    ):
        code, printed, err = run(client, "close-pr", str(number), "--delete-branch")
        assert (code, printed) == (1, [])
        assert branch in json.loads(err)["error"]
    client.close_pull.assert_called_once_with(42)
    assert client.delete_branch.call_count == 1

    code, printed, _ = run(
        client, "list-issues", "--label", "incident", "--since", "2026-11-03T09:00:00Z"
    )
    assert code == 0
    assert [line["number"] for line in printed] == [6, 7]
    client.list_issues.assert_called_once_with(
        label="incident", since=datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
    )
    # Any offset is converted; a time without one is read as UTC.
    for since in ("2026-11-03T18:00:00+09:00", "2026-11-03T09:00:00.5"):
        assert drill.iso_time(since) == datetime(2026, 11, 3, 9, 0, tzinfo=UTC)

    client.close_issue.side_effect = GitHubError(404, "Not Found", [])
    code, printed, err = run(client, "close-issue", "999")
    assert (code, printed) == (1, [])
    assert json.loads(err) == {
        "error": "GitHub API error 404: Not Found",
        "status": 404,
        "errors": [],
    }


def test_drill_token_from_env_else_secret_manager():
    def no_fetch(project, secret):
        raise AssertionError("Secret Manager must not be read")

    # A value pasted with a trailing newline still works.
    assert drill.resolve_token({"GITHUB_WRITE_TOKEN": "ghp_env\n"}, fetch=no_fetch) == (
        "ghp_env"
    )
    assert (
        drill.resolve_token({}, fetch=lambda project, secret: f"{project}/{secret}")
        == "demo-project/github-write-token"
    )

    seen = []

    def secret_manager(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/secrets/missing/versions/latest:access"):
            return httpx.Response(404, json={"error": {"message": "Secret not found"}})
        data = base64.b64encode(b"ghp_from_secret_manager\n").decode()
        return httpx.Response(200, json={"name": "x", "payload": {"data": data}})

    http = httpx.Client(transport=httpx.MockTransport(secret_manager))
    # User ADC with the quota project from GOOGLE_CLOUD_QUOTA_PROJECT.
    credentials = Credentials(token="ya29.adc", quota_project_id="demo-project")

    token = drill.secret_value(
        "demo-project", "github-write-token", http=http, credentials=credentials
    )

    assert token == "ghp_from_secret_manager"
    [request] = seen
    assert str(request.url) == (
        "https://secretmanager.googleapis.com/v1/projects/demo-project"
        "/secrets/github-write-token/versions/latest:access"
    )
    assert request.headers["authorization"] == "Bearer ya29.adc"
    assert request.headers["x-goog-user-project"] == "demo-project"
    with pytest.raises(RuntimeError, match="404.*Secret not found"):
        drill.secret_value(
            "demo-project", "missing", http=http, credentials=credentials
        )
