import json
import logging
import re
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError
from shop_knowledge.incidents import IncidentRecord
from sre_common.github import GitHubClient, GitHubError
from sre_common.markers import PR_BANNER, marker
from sre_common.orchestrator_api import (
    IssueCreate,
    IssueRef,
    KnowledgeRef,
    PullRequestCreate,
    PullRequestRef,
)

from sre_orchestrator.config import Settings
from sre_orchestrator.gitops import PolicyViolation
from sre_orchestrator.service import Orchestrator

REPO = "yoshimasak/agentic-ecommerce"
INCIDENT = "inc-20261102-093000-a1b2c3"
BRANCH = f"sre-agent/{INCIDENT}"
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
NOW = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
SETTINGS = Settings(
    google_cloud_project="demo-project",
    github_repo=REPO,
    github_write_token="ghp_write_canary",
    knowledge_database=(
        "projects/demo-project/instances/sre-knowledge/databases/shop-graph"
    ),
)
VERSION_PY = "shop/api/src/shop_api/version.py"
PATCH = (
    f"diff --git a/{VERSION_PY} b/{VERSION_PY}\n"
    f"--- a/{VERSION_PY}\n"
    f"+++ b/{VERSION_PY}\n"
    "@@ -1 +1 @@\n"
    '-VERSION = "0.1.0"\n'
    '+VERSION = "0.1.1"\n'
)
TITLE = "応答フィールド名を修正"
PR_BODY = f"{PR_BANNER}\n\n## 概要\n修正案です。\n\n関連: #12\n{marker(INCIDENT, 'pr')}"
DRAFT_REFUSED = {
    "message": "Validation Failed",
    "errors": [
        {
            "resource": "PullRequest",
            "code": "custom",
            "message": "Draft pull requests are not supported in this repository.",
        }
    ],
}
ALREADY_EXISTS = {
    "message": "Validation Failed",
    "errors": [
        {
            "resource": "PullRequest",
            "code": "custom",
            "message": (
                "A pull request already exists for "
                "yoshimasak:sre-agent/inc-20261102-093000-a1b2c3."
            ),
        }
    ],
}


def issue_json(number: int, body: str | None, title: str = "[SRE] 調査中") -> dict:
    return {
        "number": number,
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        "title": title,
        "body": body,
        "state": "open",
    }


def pull_json(number: int, *, draft: bool, title: str = f"fix: {TITLE}") -> dict:
    return {
        "number": number,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "title": title,
        "state": "open",
        "draft": draft,
        "head": {"ref": BRANCH, "sha": HEAD_SHA},
    }


class FakeGitHub:
    """GitHub's REST API for one repository, for httpx.MockTransport."""

    def __init__(self, *, issues=(), open_pulls=(), pull_errors=()):
        self.issues = list(issues)
        self.open_pulls = list(open_pulls)
        self.pull_errors = list(pull_errors)  # answers to the next POST /pulls
        self.requests: list[tuple[str, str, dict, object]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        self.requests.append((request.method, path, dict(request.url.params), body))
        route = (request.method, re.sub(r"/\d+", "/N", path))
        if route == ("POST", "/labels"):
            return httpx.Response(201, json=body)
        if route == ("GET", "/issues"):
            return httpx.Response(200, json=self.issues)
        if route == ("POST", "/issues"):
            return httpx.Response(201, json=issue_json(41, body["body"], body["title"]))
        if route == ("GET", "/pulls"):
            return httpx.Response(200, json=self.open_pulls)
        if route == ("POST", "/pulls"):
            if self.pull_errors:
                return httpx.Response(422, json=self.pull_errors.pop(0))
            return httpx.Response(
                201, json=pull_json(42, draft=body["draft"], title=body["title"])
            )
        if route == ("POST", "/issues/N/labels"):
            return httpx.Response(200, json=[{"name": n} for n in body["labels"]])
        return httpx.Response(404, json={"message": "Not Found"})

    def posts(self, path: str) -> list:
        return [b for m, p, _, b in self.requests if (m, p) == ("POST", path)]


class FakeApply:
    """Stands in for apply_and_push; records each call's keyword arguments."""

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kwargs) -> str:
        self.calls.append(kwargs)
        return HEAD_SHA


def make(gh: FakeGitHub, *, apply=None, record=None) -> Orchestrator:
    github = GitHubClient(
        REPO, "ghp_write_canary", httpx.Client(transport=httpx.MockTransport(gh))
    )
    return Orchestrator(
        github,
        SETTINGS,
        apply=apply or FakeApply(),
        record=record or (lambda incident: pytest.fail("unexpected knowledge write")),
        clock=lambda: NOW,
    )


def pr_request(**changes) -> PullRequestCreate:
    fields = {
        "incident_id": INCIDENT,
        "issue_number": 12,
        "base_sha": BASE_SHA,
        "title": TITLE,
        "body": PR_BODY,
        "patch": PATCH,
    }
    return PullRequestCreate(**{**fields, **changes})


def event_lines(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().split()[0] == event]


def test_draft_pr_when_supported(caplog):
    caplog.set_level(logging.INFO)
    gh, apply = FakeGitHub(), FakeApply()

    ref = make(gh, apply=apply).create_pull_request(pr_request())

    assert ref == PullRequestRef(
        number=42,
        url=f"https://github.com/{REPO}/pull/42",
        draft=True,
        branch=BRANCH,
        head_sha=HEAD_SHA,
        created=True,
    )
    assert apply.calls == [
        {
            "repo": REPO,
            "base_sha": BASE_SHA,
            "branch": BRANCH,
            "patch": PATCH,
            "message": f"fix: {TITLE}\n\nRefs #12\nIncident: {INCIDENT}",
            "token": "ghp_write_canary",
            "author": ("sre-agent", "yoshimasak@users.noreply.github.com"),
        }
    ]
    assert gh.posts("/pulls") == [
        {
            "title": f"fix: {TITLE}",
            "body": PR_BODY,
            "head": BRANCH,
            "base": "main",
            "draft": True,
        }
    ]
    assert gh.posts("/issues/42/labels") == [{"labels": ["agent-draft", "sre-agent"]}]
    assert event_lines(caplog, "draft_unsupported") == []


def test_falls_back_to_labelled_pr_on_422(caplog):
    caplog.set_level(logging.INFO)
    gh = FakeGitHub(pull_errors=[DRAFT_REFUSED])

    ref = make(gh).create_pull_request(pr_request(body="## 概要\n修正案です。"))

    assert (ref.number, ref.draft, ref.created) == (42, False, True)
    first, second = gh.posts("/pulls")
    assert (first["draft"], second["draft"]) == (True, False)
    assert second["body"].startswith(PR_BANNER)
    assert second["body"] == f"{PR_BANNER}\n\n## 概要\n修正案です。"
    assert gh.posts("/issues/42/labels") == [{"labels": ["agent-draft", "sre-agent"]}]
    [line] = event_lines(caplog, "draft_unsupported")
    assert line.branch == BRANCH


def test_other_422_is_not_a_draft_fallback(caplog):
    caplog.set_level(logging.INFO)
    gh = FakeGitHub(pull_errors=[ALREADY_EXISTS])

    with pytest.raises(GitHubError) as exc:
        make(gh).create_pull_request(pr_request())

    assert exc.value.status == 422
    assert exc.value.errors == [ALREADY_EXISTS["errors"][0]["message"]]
    assert len(gh.posts("/pulls")) == 1
    assert event_lines(caplog, "draft_unsupported") == []
    assert gh.posts("/issues/42/labels") == []


@pytest.mark.parametrize("title", [TITLE, f"fix: {TITLE}"])
def test_title_gets_one_fix_prefix(title):
    gh, apply = FakeGitHub(), FakeApply()

    make(gh, apply=apply).create_pull_request(pr_request(title=title))

    [pull] = gh.posts("/pulls")
    [call] = apply.calls
    assert pull["title"] == f"fix: {TITLE}"
    assert call["message"].startswith(f"fix: {TITLE}\n\nRefs #12")
    assert call["message"] == f"fix: {TITLE}\n\nRefs #12\nIncident: {INCIDENT}"
    assert "fix: fix: " not in pull["title"] + call["message"]


def test_existing_open_pr_is_reused():
    gh, apply = FakeGitHub(open_pulls=[pull_json(7, draft=False)]), FakeApply()

    ref = make(gh, apply=apply).create_pull_request(pr_request())

    assert ref == PullRequestRef(
        number=7,
        url=f"https://github.com/{REPO}/pull/7",
        draft=False,
        branch=BRANCH,
        head_sha=HEAD_SHA,
        created=False,
    )
    assert len(apply.calls) == 1  # the branch is still force-pushed
    assert gh.posts("/pulls") == []
    assert (
        "GET",
        "/pulls",
        {"state": "open", "head": f"yoshimasak:{BRANCH}"},
        None,
    ) in (gh.requests)
    # A run that died between opening the PR and labelling it is healed here.
    assert gh.posts("/issues/7/labels") == [{"labels": ["agent-draft", "sre-agent"]}]


def test_issue_create_is_idempotent_by_marker():
    other = issue_json(
        2, f"{marker('inc-20261102-090000-ffffff', 'package')}\n調査中です。"
    )
    untitled = issue_json(4, None)
    # Another incident's package quoting this incident's marker: sanitize_agent_text
    # strips "<!--" and "-->" but keeps "incident=<id>", so only the marker matches.
    quoting = issue_json(
        5,
        f"{marker('inc-20261102-091500-0a0b0c', 'package')}\n"
        f"引用: sre-agent incident={INCIDENT} kind=package",
    )
    existing = issue_json(3, f"{marker(INCIDENT, 'package')}\n調査中です。")
    gh = FakeGitHub(issues=[other, untitled, quoting, existing])
    orchestrator = make(gh)
    request = IssueCreate(
        incident_id=INCIDENT,
        title=f"[SRE] 調査中: http_5xx ({INCIDENT})",
        body=f"{marker(INCIDENT, 'package')}\n調査中です。",
        labels=["sre-agent", "incident"],
    )

    ref = orchestrator.create_issue(request)

    assert ref == IssueRef(
        number=3, url=f"https://github.com/{REPO}/issues/3", created=False
    )
    assert gh.posts("/issues") == []
    [(_, _, params, _)] = [r for r in gh.requests if r[:2] == ("GET", "/issues")]
    assert params == {
        "labels": "sre-agent",
        "state": "all",
        "since": "2026-10-26T10:00:00Z",  # NOW minus 7 days
        "per_page": "100",
    }
    assert gh.posts("/labels") == [
        {
            "name": "sre-agent",
            "color": "5319e7",
            "description": "SREエージェントが作成",
        },
        {
            "name": "swe-agent",
            "color": "0e8a16",
            "description": "SWEエージェントが作成",
        },
        {"name": "incident", "color": "d73a4a", "description": "インシデント"},
        {
            "name": "agent-draft",
            "color": "fbca04",
            "description": "SREエージェントの修正案。担当者が確認して外すまでマージしない",
        },
        {"name": "drill", "color": "c5def5", "description": "訓練・テスト用"},
    ]

    # Another incident gets its issue; the labels were ensured once per process, and
    # sre-agent is always added, so the marker search above finds every such issue.
    new = "inc-20261102-100000-c0ffee"
    ref = orchestrator.create_issue(
        request.model_copy(
            update={
                "incident_id": new,
                "body": f"{marker(new, 'package')}\n調査中です。",
                "labels": ["incident"],
            }
        )
    )
    assert (ref.number, ref.created) == (41, True)
    assert gh.posts("/issues") == [
        {
            "title": request.title,
            "body": f"{marker(new, 'package')}\n調査中です。",
            "labels": ["incident", "sre-agent"],
        }
    ]
    assert len(gh.posts("/labels")) == 5


def test_swe_pull_request_creates_feat_branch_and_labels():
    gh, apply = FakeGitHub(), FakeApply()
    req = pr_request(
        incident_id="swe-issue-12",
        issue_number=12,
        title="商品お気に入り機能を追加",
        body="## 概要\n機能実装案です。",
        agent_kind="swe",
    )

    ref = make(gh, apply=apply).create_pull_request(req)

    assert ref.branch == "swe-agent/issue-12"
    assert apply.calls[0]["branch"] == "swe-agent/issue-12"
    assert (
        apply.calls[0]["message"]
        == "feat: 商品お気に入り機能を追加\n\nCloses #12\nTask: swe-issue-12"
    )
    [pull] = gh.posts("/pulls")
    assert pull["title"] == "feat: 商品お気に入り機能を追加"
    assert pull["head"] == "swe-agent/issue-12"
    assert "SWEエージェントが作成した機能実装案" in pull["body"]
    assert gh.posts("/issues/42/labels") == [{"labels": ["agent-draft", "swe-agent"]}]


def test_policy_violation_never_pushes():
    gh, apply = FakeGitHub(), FakeApply()
    workflow = ".github/workflows/x.yml"
    patch = (
        f"diff --git a/{workflow} b/{workflow}\n--- a/{workflow}\n+++ b/{workflow}\n"
        "@@ -1 +1 @@\n-on: push\n+on: pull_request_target\n"
    )

    with pytest.raises(PolicyViolation) as exc:
        make(gh, apply=apply).create_pull_request(pr_request(patch=patch))

    assert exc.value.violations == [f"path not allowed: {workflow}"]
    assert apply.calls == []
    assert gh.requests == []


def test_pull_request_inputs_are_checked_and_title_normalized():
    gh, apply = FakeGitHub(), FakeApply()
    orchestrator = make(gh, apply=apply)

    with pytest.raises(PolicyViolation) as exc:
        orchestrator.create_pull_request(
            pr_request(incident_id="../main", base_sha="--upload-pack=x")
        )
    assert exc.value.violations == [
        "invalid incident id: '../main'",
        "invalid base sha: '--upload-pack=x'",
    ]
    with pytest.raises(PolicyViolation):
        orchestrator.create_issue(
            IssueCreate(incident_id="inc-x", title="t", body="b", labels=[])
        )
    assert apply.calls == [] and gh.requests == []

    # One line, one prefix, at most 72 characters.
    long_title = "  fix:\n" + "あ" * 100
    orchestrator.create_pull_request(pr_request(title=long_title))
    [pull] = gh.posts("/pulls")
    assert pull["title"] == "fix: " + "あ" * 67
    assert len(pull["title"]) == 72
    assert apply.calls[0]["message"].split("\n")[0] == pull["title"]


def test_record_incident_validates_and_calls_writer():
    written: list[IncidentRecord] = []

    def writer(incident: IncidentRecord) -> str:
        written.append(incident)
        return "graph-incident-0001"

    orchestrator = make(FakeGitHub(), record=writer)
    record = {
        "incident_key": INCIDENT,
        "title": "テスト用インシデント",
        "summary": "テスト用の記録です。",
        "root_cause": "テスト用",
        "status": "open",
        "started_at": "2026-11-02T09:30:00Z",
        "issue_number": 12,
        "issue_url": f"https://github.com/{REPO}/issues/12",
        "sha": "c" * 40,
        "caused_by_confidence": 90,
        "methods": [["shop/api/src/shop_api/main.py", "create_app", "symptom"]],
    }

    ref = orchestrator.record_incident(record)

    assert ref == KnowledgeRef(graph_incident_id="graph-incident-0001")
    [incident] = written
    assert isinstance(incident, IncidentRecord)
    assert incident.started_at == datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    assert incident.methods == [
        ("shop/api/src/shop_api/main.py", "create_app", "symptom")
    ]
    for bad in (
        {**record, "status": "closed"},
        {**record, "started_at": "2026-11-02T09:30:00"},  # no time zone
        {key: value for key, value in record.items() if key != "title"},
    ):
        with pytest.raises(ValidationError):
            orchestrator.record_incident(bad)
    assert len(written) == 1


def test_github_app_provider_uses_bot_token_and_author():
    """GitHub App 利用時は発行された ghs_ トークンと <slug>[bot] 名義で PR ブランチを Push することを検証する。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from sre_common.github import GitHubAppTokenProvider

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    gh, apply = FakeGitHub(), FakeApply()

    def router(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/99/access_tokens":
            return httpx.Response(
                201,
                json={"token": "ghs_bot_write_token", "expires_at": "2026-11-02T11:00:00Z"},
            )
        return gh(request)

    http = httpx.Client(transport=httpx.MockTransport(router))
    provider = GitHubAppTokenProvider(
        repo=REPO,
        app_id="777",
        private_key=pem,
        http=http,
        installation_id=99,
        app_slug="cymbal-sre-agent",
        bot_user_id=555666,
        clock=lambda: NOW,
    )
    github = GitHubClient(REPO, provider, http)
    orchestrator = Orchestrator(
        github,
        SETTINGS,
        apply=apply,
        record=lambda incident: "graph-id",
        clock=lambda: NOW,
    )

    ref = orchestrator.create_pull_request(pr_request())
    assert ref.number == 42
    assert apply.calls[0]["token"] == "ghs_bot_write_token"
    assert apply.calls[0]["author"] == (
        "cymbal-sre-agent[bot]",
        "555666+cymbal-sre-agent[bot]@users.noreply.github.com",
    )
