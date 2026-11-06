"""Operator CLI for the incident store and the commands, run locally with the user's
ADC and gcloud login.

    python -m sre_intake.admin list-incidents [--limit N]
    python -m sre_intake.admin show-incident ID
    python -m sre_intake.admin close-group KEY
    python -m sre_intake.admin seed-drill-incident --issue N --fixture PATH
    python -m sre_intake.admin command --kind draft_fix --issue N [--via webhooks|intake]
    python -m sre_intake.admin command --kind investigate --issue N [--conversation-id X]
    python -m sre_intake.admin pr-merged --pr N   (record a human merge of an SRE Agent PR)

It works on the ``sre-state`` database of the demo project and prints one JSON object
per line. ``close-group shop`` starts the next alert in a new incident, without
waiting out the grouping window; drills run it before each run.

``command`` submits ``/draft-fix``, ``/investigate`` or ``/investigate
conversationId=X`` on issue N without a GitHub comment, as the same ``Command`` the
relay sends, with the caller's gcloud ID token:

- ``--via intake`` posts it to sre-intake's ``POST /commands``. sre-intake takes
  internal traffic only, so this works only from inside the project's VPC;
- ``--via webhooks`` (the default) posts the ``issue_comment`` delivery GitHub would
  send, signed with the webhook secret from Secret Manager, to the relay, which
  turns it into that ``Command`` and forwards it to sre-intake. The relay is
  IAM-protected, so the caller needs ``run.invoker`` on sre-webhooks.
"""

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from google.cloud import firestore
from sre_common.commands import Command
from sre_common.incidents import FirestoreIncidentStore, IncidentStore

PROJECT = "demo-project"
DATABASE = "sre-state"
REPO = "yoshimasak/agentic-ecommerce"
INTAKE_URL = "https://sre-intake-425394763663.asia-northeast1.run.app"
WEBHOOKS_URL = "https://sre-webhooks-425394763663.asia-northeast1.run.app"
WEBHOOK_SECRET = "github-webhook-secret"
READ_TOKEN_SECRET = "github-read-token"
GITHUB_API = "https://api.github.com"
COMMAND_AUTHOR = "admin-cli"
COMMAND_TIMEOUT_S = 30.0

# The fields list-incidents shows; show-incident prints the whole document.
SUMMARY_FIELDS = (
    "incident_id",
    "trigger",
    "group_key",
    "opened_at",
    "last_alert_at",
    "alert_count",
    "signals",
    "services",
    "conversation_id",
    "issue_number",
)


def _json_default(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _print(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=_json_default))


def _summary(incident: dict) -> dict:
    investigation = incident.get("investigation") or {}
    fix = incident.get("fix") or {}
    return {
        **{name: incident.get(name) for name in SUMMARY_FIELDS},
        "investigation": {
            "status": investigation.get("status"),
            "attempt": investigation.get("attempt"),
        },
        "fix": {
            "status": fix.get("status"),
            "attempt": fix.get("attempt"),
            "pr_number": fix.get("pr_number"),
        },
    }


def recent_incidents(client: firestore.Client, limit: int) -> list[dict]:
    """The newest incidents first, by ``opened_at``."""
    query = (
        client.collection("incidents")
        .order_by("opened_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
    )
    return [doc.to_dict() for doc in query.stream()]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sre_intake.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list-incidents", help="the newest incidents")
    listing.add_argument("--limit", type=int, default=10)
    show = commands.add_parser("show-incident", help="one incident document")
    show.add_argument("incident_id")
    close = commands.add_parser(
        "close-group", help="start the group's next alert in a new incident"
    )
    close.add_argument("group_key")
    seed = commands.add_parser(
        "seed-drill-incident", help="an incident with finished evidence on an issue"
    )
    seed.add_argument("--issue", type=int, required=True)
    seed.add_argument("--fixture", type=Path, required=True)
    command = commands.add_parser(
        "command", help="submit /investigate or /draft-fix without a GitHub comment"
    )
    command.add_argument("--kind", choices=["investigate", "draft_fix"], required=True)
    command.add_argument("--issue", type=int, required=True)
    command.add_argument("--conversation-id")
    command.add_argument("--via", choices=["webhooks", "intake"], default="webhooks")
    command.add_argument("--author", default=COMMAND_AUTHOR)
    merged = commands.add_parser(
        "pr-merged",
        help="tell the SRE Agent a human merged its PR (the webhook relay is private)",
    )
    merged.add_argument("--pr", type=int, required=True)
    return parser


def operator_command(
    kind: str, issue: int, *, conversation_id: str | None, author: str
) -> Command:
    """The Command the relay would send for the comment on issue *issue*, keyed by a
    fresh delivery id."""
    return Command(
        kind=kind,
        repo=REPO,
        issue_number=issue,
        issue_url=f"https://github.com/{REPO}/issues/{issue}",
        author=author,
        conversation_id=conversation_id,
        delivery_id=f"admin-{uuid4()}",
    )


def comment_delivery(command: Command) -> dict:
    """The ``issue_comment`` payload GitHub sends for *command*'s comment, from the
    repository owner. It has no comment id, so the delivery id keys the command."""
    text = "/draft-fix" if command.kind == "draft_fix" else "/investigate"
    if command.conversation_id:
        text += f" conversationId={command.conversation_id}"
    user = {"login": command.author, "type": "User"}
    return {
        "action": "created",
        "repository": {"full_name": command.repo},
        "issue": {"number": command.issue_number, "html_url": command.issue_url},
        "comment": {"body": text, "author_association": "OWNER", "user": user},
        "sender": user,
    }


def submit_command(
    command: Command,
    *,
    via: str,
    http: httpx.Client,
    id_token: Callable[[str], str],
    webhook_secret: Callable[[], str],
) -> httpx.Response:
    """POST *command* to sre-intake, or its signed delivery to the relay."""
    if via == "intake":
        return http.post(
            f"{INTAKE_URL}/commands",
            json=command.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {id_token(INTAKE_URL)}"},
            timeout=COMMAND_TIMEOUT_S,
        )
    body = json.dumps(comment_delivery(command)).encode()
    digest = hmac.new(webhook_secret().encode(), body, hashlib.sha256).hexdigest()
    return http.post(
        f"{WEBHOOKS_URL}/github",
        content=body,
        headers={
            "Authorization": f"Bearer {id_token(WEBHOOKS_URL)}",
            "Content-Type": "application/json",
            "X-GitHub-Event": "issue_comment",
            "X-GitHub-Delivery": command.delivery_id,
            "X-Hub-Signature-256": f"sha256={digest}",
        },
        timeout=COMMAND_TIMEOUT_S,
    )


def pull_request_delivery(pull: dict) -> dict:
    """The ``pull_request`` ``closed`` payload GitHub sends when *pull* (a REST PR
    object) is merged; the relay turns it into a ``pr_merged`` command."""
    return {
        "action": "closed",
        "repository": {"full_name": REPO},
        "pull_request": pull,
        "sender": pull.get("merged_by") or {"login": COMMAND_AUTHOR},
    }


def submit_pull_request(
    pull: dict,
    *,
    http: httpx.Client,
    id_token: Callable[[str], str],
    webhook_secret: Callable[[], str],
) -> httpx.Response:
    """POST the signed ``pull_request`` delivery for *pull* to the private relay."""
    body = json.dumps(pull_request_delivery(pull)).encode()
    digest = hmac.new(webhook_secret().encode(), body, hashlib.sha256).hexdigest()
    return http.post(
        f"{WEBHOOKS_URL}/github",
        content=body,
        headers={
            "Authorization": f"Bearer {id_token(WEBHOOKS_URL)}",
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": f"admin-{uuid4()}",
            "X-Hub-Signature-256": f"sha256={digest}",
        },
        timeout=COMMAND_TIMEOUT_S,
    )


def gcloud_read_token() -> str:
    return _gcloud(
        "secrets",
        "versions",
        "access",
        "latest",
        f"--secret={READ_TOKEN_SECRET}",
        f"--project={PROJECT}",
    )


def _run_pr_merged(
    args: argparse.Namespace,
    *,
    http: httpx.Client | None,
    id_token: Callable[[str], str] | None,
    webhook_secret: Callable[[], str] | None,
    github_token: Callable[[], str] | None,
) -> int:
    client = http or httpx.Client()
    token = (github_token or gcloud_read_token)()
    got = client.get(
        f"{GITHUB_API}/repos/{REPO}/pulls/{args.pr}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=COMMAND_TIMEOUT_S,
    )
    if not got.is_success:
        _print({"pr": args.pr, "error": f"github_{got.status_code}"})
        return 1
    pull = got.json()
    if pull.get("merged") is not True:
        _print({"pr": args.pr, "error": "not_merged"})
        return 2
    response = submit_pull_request(
        pull,
        http=client,
        id_token=id_token or gcloud_id_token,
        webhook_secret=webhook_secret or gcloud_webhook_secret,
    )
    result = {
        "pr": args.pr,
        "head_ref": (pull.get("head") or {}).get("ref"),
        "merge_commit_sha": pull.get("merge_commit_sha"),
        "http_status": response.status_code,
    }
    try:
        result["answer"] = response.json()
    except ValueError:
        result["answer"] = response.text[:500]
    _print(result)
    return 0 if response.is_success else 1


def _gcloud(*args: str) -> str:
    # The demo project pays for the calls unless the caller chose otherwise.
    env = {"CLOUDSDK_BILLING_QUOTA_PROJECT": PROJECT, **os.environ}
    done = subprocess.run(
        ["gcloud", *args], check=True, capture_output=True, text=True, env=env
    )
    return done.stdout.strip()


def gcloud_id_token(audience: str) -> str:
    """The active gcloud account's ID token. Cloud Run accepts a user's token
    without an audience; *audience* names the service it is for."""
    return _gcloud("auth", "print-identity-token")


def gcloud_webhook_secret() -> str:
    return _gcloud(
        "secrets",
        "versions",
        "access",
        "latest",
        f"--secret={WEBHOOK_SECRET}",
        f"--project={PROJECT}",
    )


def _run_command(
    args: argparse.Namespace,
    *,
    http: httpx.Client | None,
    id_token: Callable[[str], str] | None,
    webhook_secret: Callable[[], str] | None,
) -> int:
    if args.conversation_id and args.kind != "investigate":
        _print({"error": "--conversation-id goes with --kind investigate"})
        return 2
    command = operator_command(
        args.kind, args.issue, conversation_id=args.conversation_id, author=args.author
    )
    response = submit_command(
        command,
        via=args.via,
        http=http or httpx.Client(),
        id_token=id_token or gcloud_id_token,
        webhook_secret=webhook_secret or gcloud_webhook_secret,
    )
    result = {
        "via": args.via,
        "kind": command.kind,
        "issue_number": command.issue_number,
        "delivery_id": command.delivery_id,
        "http_status": response.status_code,
    }
    try:
        result["answer"] = response.json()
    except ValueError:
        result["answer"] = response.text[:500]
    _print(result)
    return 0 if response.is_success else 1


def main(
    argv: Sequence[str] | None = None,
    *,
    store: IncidentStore | None = None,
    http: httpx.Client | None = None,
    id_token: Callable[[str], str] | None = None,
    webhook_secret: Callable[[], str] | None = None,
    github_token: Callable[[], str] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "command":
        return _run_command(
            args, http=http, id_token=id_token, webhook_secret=webhook_secret
        )
    if args.command == "pr-merged":
        return _run_pr_merged(
            args,
            http=http,
            id_token=id_token,
            webhook_secret=webhook_secret,
            github_token=github_token,
        )
    if store is None:
        store = FirestoreIncidentStore(
            firestore.Client(project=PROJECT, database=DATABASE)
        )
    if args.command == "list-incidents":
        for incident in recent_incidents(store.client, args.limit):
            _print(_summary(incident))
    elif args.command == "show-incident":
        incident = store.get(args.incident_id)
        if incident is None:
            _print({"incident_id": args.incident_id, "error": "not_found"})
            return 1
        _print(incident)
    elif args.command == "close-group":
        _print(
            {
                "group_key": args.group_key,
                "incident_id": store.close_group(args.group_key),
            }
        )
    else:
        evidence = json.loads(args.fixture.read_text(encoding="utf-8"))
        issue_url = f"https://github.com/{REPO}/issues/{args.issue}"
        incident_id = store.seed_drill(
            issue_number=args.issue, issue_url=issue_url, evidence=evidence
        )
        _print(
            {
                "incident_id": incident_id,
                "issue_number": args.issue,
                "issue_url": issue_url,
            }
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
