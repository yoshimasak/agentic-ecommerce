"""Drill CLI: issues, comments and PRs on the repository, with the write token.

    python -m sre_orchestrator.drill create-issue --title T [--body B]
    python -m sre_orchestrator.drill comment --issue N --body B
    python -m sre_orchestrator.drill close-issue N
    python -m sre_orchestrator.drill close-pr N [--delete-branch]
    python -m sre_orchestrator.drill list-issues --label L --since ISO

The token is GITHUB_WRITE_TOKEN, else the latest version of the Secret Manager secret
github-write-token in GOOGLE_CLOUD_PROJECT (default demo-project), read with ADC;
run it with GOOGLE_CLOUD_QUOTA_PROJECT=demo-project. The repository is
GITHUB_REPO (default yoshimasak/agentic-ecommerce).

Each result is printed as one JSON object per line; a failure prints one JSON object on
stderr and exits 1. Issues it creates carry the label drill. ``--delete-branch``
deletes only ``sre-agent/<incident id>`` branches.
"""

import argparse
import base64
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TextIO

import google.auth
import google.auth.transport.requests
import httpx
from sre_common.github import GitHubClient, GitHubError, IssueInfo
from sre_common.markers import BRANCH_PREFIX, LABEL_DRILL, incident_from_branch

from sre_orchestrator.service import LABELS

DEFAULT_REPO = "yoshimasak/agentic-ecommerce"
DEFAULT_PROJECT = "demo-project"
WRITE_TOKEN_SECRET = "github-write-token"
_SECRET_MANAGER = "https://secretmanager.googleapis.com/v1"
_CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"


class DrillError(Exception):
    """A drill command that must not run as asked."""


def secret_value(project: str, secret: str, *, http=None, credentials=None) -> str:
    """The latest version of Secret Manager *secret*, stripped, read with ADC.

    The credentials add ``x-goog-user-project`` when they carry a quota project, which
    google.auth.default() takes from GOOGLE_CLOUD_QUOTA_PROJECT.
    """
    if credentials is None:
        credentials, _ = google.auth.default(scopes=[_CLOUD_PLATFORM])
    if not credentials.valid:
        credentials.refresh(google.auth.transport.requests.Request())
    headers: dict[str, str] = {}
    credentials.apply(headers)
    url = (
        f"{_SECRET_MANAGER}/projects/{project}/secrets/{secret}/versions/latest:access"
    )
    client = http or httpx.Client(timeout=20.0)
    try:
        response = client.get(url, headers=headers)
    finally:
        if http is None:
            client.close()
    if not response.is_success:
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text[:200]
        raise RuntimeError(
            f"Secret Manager returned {response.status_code} for {secret}: {message}"
        )
    return base64.b64decode(response.json()["payload"]["data"]).decode("utf-8").strip()


def resolve_token(
    env: Mapping[str, str] = os.environ,
    *,
    fetch: Callable[[str, str], str] | None = None,
) -> str:
    """GITHUB_WRITE_TOKEN, else the github-write-token secret (see secret_value)."""
    token = env.get("GITHUB_WRITE_TOKEN", "").strip()
    if token:
        return token
    project = env.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_PROJECT
    return (fetch or secret_value)(project, WRITE_TOKEN_SECRET)


def iso_time(text: str) -> datetime:
    """An ISO 8601 time in UTC; one without an offset is read as UTC."""
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).replace(microsecond=0)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m sre_orchestrator.drill",
        description="Drill writes to the repository's issues and PRs.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-issue", help="open an issue labelled drill")
    create.add_argument("--title", required=True)
    create.add_argument("--body", default="")
    comment = commands.add_parser("comment", help="comment on an issue or PR")
    comment.add_argument("--issue", type=int, required=True)
    comment.add_argument("--body", required=True)
    close_issue = commands.add_parser("close-issue", help="close an issue")
    close_issue.add_argument("number", type=int)
    close_pr = commands.add_parser("close-pr", help="close a PR unmerged")
    close_pr.add_argument("number", type=int)
    close_pr.add_argument(
        "--delete-branch",
        action="store_true",
        help=f"also delete its {BRANCH_PREFIX}<incident id> branch",
    )
    listing = commands.add_parser(
        "list-issues", help="issues with a label, updated since"
    )
    listing.add_argument("--label", required=True)
    listing.add_argument(
        "--since", required=True, type=iso_time, help="ISO 8601 (UTC if no offset)"
    )
    return parser


def _issue(issue: IssueInfo) -> dict:
    return {
        "number": issue.number,
        "url": issue.url,
        "title": issue.title,
        "state": issue.state,
    }


def _run(args: argparse.Namespace, client: GitHubClient) -> list[dict]:
    """Carry out one command; returns the results to print."""
    if args.command == "create-issue":
        [label] = [label for label in LABELS if label[0] == LABEL_DRILL]
        client.ensure_label(*label)
        return [
            _issue(client.create_issue(args.title, args.body, labels=[LABEL_DRILL]))
        ]
    if args.command == "comment":
        comment = client.create_comment(args.issue, args.body)
        return [{"id": comment.id, "url": comment.url}]
    if args.command == "close-issue":
        client.close_issue(args.number)
        return [{"number": args.number, "state": "closed"}]
    if args.command == "close-pr":
        branch = None
        if args.delete_branch:
            pull = client.get_pull(args.number)
            if pull is None:
                raise DrillError(f"pull request #{args.number} not found")
            if incident_from_branch(pull.head_ref) is None:
                raise DrillError(
                    f"refusing to delete {pull.head_ref}: not an SRE Agent branch"
                )
            branch = pull.head_ref
        client.close_pull(args.number)
        if branch:
            client.delete_branch(branch)
        return [{"number": args.number, "state": "closed", "deleted_branch": branch}]
    return [_issue(i) for i in client.list_issues(label=args.label, since=args.since)]


def main(
    argv: Sequence[str] | None = None,
    *,
    client: GitHubClient | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    args = _parser().parse_args(argv)
    out, err = out or sys.stdout, err or sys.stderr
    try:
        if client is None:
            repo = os.environ.get("GITHUB_REPO") or DEFAULT_REPO
            client = GitHubClient(repo, resolve_token(), httpx.Client())
        results = _run(args, client)
    except GitHubError as exc:
        failure = {"error": str(exc), "status": exc.status, "errors": exc.errors}
        print(json.dumps(failure, ensure_ascii=False), file=err)
        return 1
    except (DrillError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=err)
        return 1
    for result in results:
        print(json.dumps(result, ensure_ascii=False), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
