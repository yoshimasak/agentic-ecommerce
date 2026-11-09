import hashlib
import hmac
from datetime import UTC, datetime

import pytest
from github_payloads import INC, MERGE_SHA, REPO, comment_payload, pr_payload
from sre_common.commands import Command
from sre_intake.github_events import (
    Ignored,
    command_from_issue_comment,
    command_from_issues,
    command_from_pull_request,
    parse_command_text,
    verify_signature,
)


def test_signature_matches_github_vector():
    secret = "It's a Secret to Everybody"
    body = b"Hello, World!"
    good = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert verify_signature(secret, body, good) is True
    assert verify_signature(secret, body, "sha256=00") is False
    assert verify_signature(secret, body, None) is False
    # A body changed after signing, or a header that is not ASCII, fails too.
    assert verify_signature(secret, b"Hello, World?", good) is False
    assert verify_signature(secret, body, "sha256=ü") is False
    # An empty secret never verifies, even against its own digest.
    empty = "sha256=" + hmac.new(b"", body, hashlib.sha256).hexdigest()
    assert verify_signature("", body, empty) is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/investigate conversationId=abc-123", ("investigate", "abc-123")),
        ("/investigate", ("investigate", None)),
        ("/draft-fix", ("draft_fix", None)),
        ("/draft-fix お願いします", ("draft_fix", None)),
        ("/implement", ("implement", None)),
        ("/implement フロントにも追加して", ("implement", None)),
        ("／implement", ("implement", None)),
        ("please /draft-fix", None),
        ("/investigate conversationId=../x", None),
        ("\n\n/draft-fix", ("draft_fix", None)),
    ],
)
def test_parse_command_text_cases(text, expected):
    assert parse_command_text(text) == expected


def test_parse_command_text_folds_fullwidth():
    assert parse_command_text("／draft-fix") == ("draft_fix", None)
    assert parse_command_text("/investigate conversationId＝abc") == (
        "investigate",
        "abc",
    )
    assert parse_command_text("／ｉｎｖｅｓｔｉｇａｔｅ") == ("investigate", None)
    # An ideographic space after the command folds to a plain space.
    assert parse_command_text("/draft-fix　お願いします") == ("draft_fix", None)


def test_command_must_be_on_first_line():
    assert parse_command_text("調査お願いします\n/draft-fix") is None
    payload = comment_payload("調査お願いします\n/draft-fix")
    assert command_from_issue_comment(payload, repo=REPO) == Ignored("not_a_command")


def test_comment_with_agent_marker_is_ignored():
    body = f"<!-- sre-agent incident={INC} kind=package -->\n/draft-fix"
    payload = comment_payload(body, association="OWNER")
    assert command_from_issue_comment(payload, repo=REPO) == Ignored("agent_marker")
    # The marker counts anywhere in the body, and it is checked before the sender,
    # the thread kind and the author's association.
    anywhere = comment_payload(
        f"/draft-fix\n<!-- sre-agent incident={INC} kind=notice -->"
    )
    assert command_from_issue_comment(anywhere, repo=REPO) == Ignored("agent_marker")
    first = comment_payload(
        body, user_type="Bot", pull_request=True, association="NONE"
    )
    assert command_from_issue_comment(first, repo=REPO) == Ignored("agent_marker")


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"action": "edited"}, "action_not_created"),
        ({"repo": "someone-else/agentic-ecommerce"}, "wrong_repo"),
        ({"login": "github-actions[bot]", "user_type": "Bot"}, "bot_sender"),
        ({"pull_request": True}, "pull_request_comment"),
        ({"association": "CONTRIBUTOR"}, "not_collaborator"),
    ],
)
def test_issue_comment_filters(overrides, reason):
    payload = comment_payload("/draft-fix", **overrides)
    assert command_from_issue_comment(payload, repo=REPO) == Ignored(reason)


def test_issue_comment_to_command():
    assert command_from_issue_comment(comment_payload("/draft-fix"), repo=REPO) == (
        Command(
            kind="draft_fix",
            repo="yoshimasak/agentic-ecommerce",
            issue_number=3,
            issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/3",
            comment_id=991,
            author="yoshimasak",
        )
    )
    # The web UI ends lines with CRLF; a MEMBER may ask about a conversation.
    payload = comment_payload(
        "/investigate conversationId=abc-123\r\nよろしくお願いします",
        association="MEMBER",
        login="sre-oncall",
        issue_number=8,
        comment_id=992,
    )
    assert command_from_issue_comment(payload, repo=REPO) == Command(
        kind="investigate",
        repo=REPO,
        issue_number=8,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/8",
        comment_id=992,
        author="sre-oncall",
        conversation_id="abc-123",
    )


def test_pull_request_merged_agent_branch():
    assert command_from_pull_request(pr_payload(), repo=REPO) == Command(
        kind="pr_merged",
        repo=REPO,
        pr_number=15,
        head_ref=f"sre-agent/{INC}",
        merged_at=datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        merge_commit_sha=MERGE_SHA,
        author="yoshimasak",
    )
    closed_unmerged = pr_payload(merged=False)
    assert command_from_pull_request(closed_unmerged, repo=REPO) == Ignored(
        "not_merged"
    )
    # Only the closing delivery reports the merge: a later label on a merged PR does not.
    relabelled = pr_payload(action="labeled")
    assert command_from_pull_request(relabelled, repo=REPO) == Ignored("not_merged")
    feature = pr_payload(head_ref="feature/refactor")
    assert command_from_pull_request(feature, repo=REPO) == Ignored("not_agent_branch")
    other_repo = pr_payload(repo="someone-else/agentic-ecommerce")
    assert command_from_pull_request(other_repo, repo=REPO) == Ignored("wrong_repo")


def _issues_payload(
    *,
    action: str = "labeled",
    labels: tuple[str, ...] = ("swe-agent",),
    added_label: str = "swe-agent",
    association: str = "OWNER",
    sender_login: str = "yoshimasak",
    sender_type: str = "User",
    body: str = "お気に入り機能を追加したい",
) -> dict:
    payload: dict = {
        "action": action,
        "repository": {"full_name": REPO},
        "sender": {"login": sender_login, "type": sender_type},
        "issue": {
            "number": 21,
            "html_url": f"https://github.com/{REPO}/issues/21",
            "body": body,
            "author_association": association,
            "user": {"login": sender_login, "type": sender_type},
            "labels": [{"name": name} for name in labels],
        },
    }
    if action == "labeled":
        payload["label"] = {"name": added_label}
    return payload


def test_issues_event_triggers_swe_implement_and_filters_noise():
    expected = Command(
        kind="implement",
        repo=REPO,
        issue_number=21,
        issue_url=f"https://github.com/{REPO}/issues/21",
        author="yoshimasak",
        trigger_source="label",
    )
    assert command_from_issues(_issues_payload(action="labeled"), repo=REPO) == expected
    assert command_from_issues(_issues_payload(action="opened"), repo=REPO) == expected

    # 無関係なラベル・SRE インシデント・Bot・非コラボレーターは除外
    assert command_from_issues(
        _issues_payload(action="labeled", labels=("bug",), added_label="bug"), repo=REPO
    ) == Ignored("not_swe_label")
    assert command_from_issues(
        _issues_payload(action="opened", labels=("enhancement",)), repo=REPO
    ) == Ignored("not_swe_label")
    assert command_from_issues(
        _issues_payload(labels=("swe-agent", "incident")), repo=REPO
    ) == Ignored("sre_incident_issue")
    assert command_from_issues(
        _issues_payload(sender_type="Bot"), repo=REPO
    ) == Ignored("bot_sender")
    assert command_from_issues(
        _issues_payload(association="NONE", sender_login="stranger"), repo=REPO
    ) == Ignored("not_collaborator")
