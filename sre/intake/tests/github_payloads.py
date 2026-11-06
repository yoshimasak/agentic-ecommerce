"""GitHub webhook delivery bodies for the tests, with the fields GitHub sends."""

REPO = "yoshimasak/agentic-ecommerce"
INC = "inc-20261102-093000-a1b2c3"
MERGE_SHA = "0123456789abcdef0123456789abcdef01234567"


def comment_payload(
    body: str = "/draft-fix",
    *,
    action: str = "created",
    repo: str = REPO,
    association: str = "OWNER",
    login: str = "yoshimasak",
    user_type: str = "User",
    pull_request: bool = False,
    issue_number: int = 3,
    comment_id: int = 991,
) -> dict:
    """An ``issue_comment`` delivery body."""
    issue = {
        "number": issue_number,
        "html_url": f"https://github.com/{repo}/issues/{issue_number}",
        "title": "[SRE] 調査中",
        "state": "open",
    }
    if pull_request:
        issue["pull_request"] = {
            "url": f"https://api.github.com/repos/{repo}/pulls/{issue_number}",
            "html_url": f"https://github.com/{repo}/pull/{issue_number}",
            "diff_url": f"https://github.com/{repo}/pull/{issue_number}.diff",
            "patch_url": f"https://github.com/{repo}/pull/{issue_number}.patch",
            "merged_at": None,
        }
    user = {"login": login, "type": user_type}
    return {
        "action": action,
        "issue": issue,
        "comment": {
            "id": comment_id,
            "body": body,
            "html_url": f"https://github.com/{repo}/issues/{issue_number}#issuecomment-{comment_id}",
            "user": user,
            "author_association": association,
        },
        "repository": {"full_name": repo, "name": repo.split("/")[1]},
        "sender": user,
    }


def pr_payload(
    *,
    action: str = "closed",
    merged: bool = True,
    head_ref: str = f"sre-agent/{INC}",
    repo: str = REPO,
    number: int = 15,
) -> dict:
    """A ``pull_request`` delivery body."""
    return {
        "action": action,
        "number": number,
        "pull_request": {
            "number": number,
            "html_url": f"https://github.com/{repo}/pull/{number}",
            "state": "closed" if action == "closed" else "open",
            "merged": merged,
            "merged_at": "2026-11-02T10:00:00Z" if merged else None,
            "merge_commit_sha": MERGE_SHA if merged else None,
            "merged_by": {"login": "yoshimasak", "type": "User"} if merged else None,
            "head": {"ref": head_ref, "sha": "f" * 40},
            "base": {"ref": "main", "sha": "e" * 40},
        },
        "repository": {"full_name": repo, "name": repo.split("/")[1]},
        "sender": {"login": "yoshimasak", "type": "User"},
    }
