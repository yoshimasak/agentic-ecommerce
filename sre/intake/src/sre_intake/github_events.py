"""GitHub webhook deliveries: the signature check, command parsing and event filters.

A command counts only on the first non-empty line of a comment, which is NFKC-folded
first, so full-width input from a Japanese IME (``／draft-fix``) still parses. A comment
that contains the SRE Agent's marker never starts a command: the orchestrator posts with
the repository owner's token, so GitHub reports those comments as ``OWNER``.
"""

import hashlib
import hmac
import re
import unicodedata
from typing import Any, Literal, NamedTuple

from sre_common.commands import CONVERSATION_ID_PATTERN, Command
from sre_common.markers import (
    AGENT_MARKER,
    LABEL_AGENT,
    LABEL_INCIDENT,
    LABEL_SWE,
    SWE_MARKER,
    incident_from_branch,
)

COLLABORATORS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
MAX_CONVERSATION_ID = 128

_INVESTIGATE = re.compile(r"^/investigate(?:\s+conversationId=(\S+))?(?:\s.*)?$")
_DRAFT_FIX = re.compile(r"^/draft-fix(?:\s.*)?$")
_IMPLEMENT = re.compile(r"^/implement(?:\s.*)?$")
_CONVERSATION_ID = re.compile(CONVERSATION_ID_PATTERN)


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Check ``X-Hub-Signature-256`` against the HMAC-SHA256 of the raw body.

    An empty secret never verifies, so a missing secret cannot open the relay.
    """
    if not secret or not header or not header.isascii():
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + digest, header)


class ParsedCommand(NamedTuple):
    kind: Literal["investigate", "draft_fix", "implement"]
    conversation_id: str | None


class Ignored(NamedTuple):
    """Why a delivery starts nothing."""

    reason: str


def _first_line(body: str) -> str:
    for line in body.splitlines():
        if line.strip():
            return unicodedata.normalize("NFKC", line).strip()
    return ""


def parse_command_text(body: str) -> ParsedCommand | None:
    """The command on the first non-empty line of ``body``, or ``None``."""
    line = _first_line(body)
    if match := _INVESTIGATE.match(line):
        conversation_id = match.group(1)
        if conversation_id is not None and not (
            len(conversation_id) <= MAX_CONVERSATION_ID
            and _CONVERSATION_ID.match(conversation_id)
        ):
            return None
        return ParsedCommand("investigate", conversation_id)
    if _DRAFT_FIX.match(line):
        return ParsedCommand("draft_fix", None)
    if _IMPLEMENT.match(line):
        return ParsedCommand("implement", None)
    return None


def _get(data: Any, *keys: str) -> Any:
    """``data[k1][k2]…``, or ``None`` when a level is missing or not an object."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _from_repo(payload: dict, repo: str) -> bool:
    full_name = _get(payload, "repository", "full_name")
    return isinstance(full_name, str) and full_name.casefold() == repo.casefold()


def command_from_issue_comment(payload: dict, *, repo: str) -> Command | Ignored:
    """The command in an ``issue_comment`` delivery. The first failing check wins."""
    if payload.get("action") != "created":
        return Ignored("action_not_created")
    if not _from_repo(payload, repo):
        return Ignored("wrong_repo")
    body = _get(payload, "comment", "body")
    body = body if isinstance(body, str) else ""
    if AGENT_MARKER in body or SWE_MARKER in body:
        return Ignored("agent_marker")
    if "Bot" in (
        _get(payload, "sender", "type"),
        _get(payload, "comment", "user", "type"),
    ):
        return Ignored("bot_sender")
    if _get(payload, "issue", "pull_request"):
        return Ignored("pull_request_comment")
    parsed = parse_command_text(body)
    if parsed is None:
        return Ignored("not_a_command")
    if _get(payload, "comment", "author_association") not in COLLABORATORS:
        return Ignored("not_collaborator")
    return Command(
        kind=parsed.kind,
        repo=repo,
        issue_number=_get(payload, "issue", "number"),
        issue_url=_get(payload, "issue", "html_url") or "",
        comment_id=_get(payload, "comment", "id"),
        author=_get(payload, "comment", "user", "login") or "",
        conversation_id=parsed.conversation_id,
        trigger_source="comment" if parsed.kind == "implement" else None,
    )


def command_from_issues(payload: dict, *, repo: str) -> Command | Ignored:
    """``issues`` イベント（``swe-agent`` ラベル付き新規作成／ラベル付与）から ``implement`` コマンドを生成する。"""
    if not _from_repo(payload, repo):
        return Ignored("wrong_repo")
    action = payload.get("action")
    if action not in ("opened", "labeled"):
        return Ignored("action_not_supported")
    body = _get(payload, "issue", "body")
    body = body if isinstance(body, str) else ""
    if AGENT_MARKER in body or SWE_MARKER in body:
        return Ignored("agent_marker")
    if "Bot" in (
        _get(payload, "sender", "type"),
        _get(payload, "issue", "user", "type"),
    ):
        return Ignored("bot_sender")
    if _get(payload, "issue", "pull_request"):
        return Ignored("pull_request_issue")

    raw_labels = _get(payload, "issue", "labels")
    issue_labels = {
        lbl.get("name")
        for lbl in (raw_labels if isinstance(raw_labels, list) else [])
        if isinstance(lbl, dict) and isinstance(lbl.get("name"), str)
    }
    if LABEL_AGENT in issue_labels or LABEL_INCIDENT in issue_labels:
        return Ignored("sre_incident_issue")

    if action == "labeled":
        added_label = _get(payload, "label", "name")
        if added_label != LABEL_SWE:
            return Ignored("not_swe_label")
    elif LABEL_SWE not in issue_labels:
        return Ignored("not_swe_label")

    owner = repo.split("/", 1)[0].casefold()
    sender_login = _get(payload, "sender", "login") or ""
    issue_assoc = _get(payload, "issue", "author_association")
    if (
        issue_assoc not in COLLABORATORS
        and sender_login.casefold() != owner
    ):
        return Ignored("not_collaborator")

    issue_number = _get(payload, "issue", "number")
    if not isinstance(issue_number, int) or issue_number < 1:
        return Ignored("missing_issue_number")
    return Command(
        kind="implement",
        repo=repo,
        issue_number=issue_number,
        issue_url=_get(payload, "issue", "html_url") or "",
        author=sender_login or (_get(payload, "issue", "user", "login") or ""),
        trigger_source="label",
    )


def command_from_pull_request(payload: dict, *, repo: str) -> Command | Ignored:
    """A ``pr_merged`` command when an SRE Agent branch was merged."""
    if not _from_repo(payload, repo):
        return Ignored("wrong_repo")
    # Only the closing delivery reports a merge. Later actions on a merged PR, such as
    # a label change, also carry merged=true and must not count again.
    if (
        payload.get("action") != "closed"
        or _get(payload, "pull_request", "merged") is not True
    ):
        return Ignored("not_merged")
    head_ref = _get(payload, "pull_request", "head", "ref")
    if not isinstance(head_ref, str) or incident_from_branch(head_ref) is None:
        return Ignored("not_agent_branch")
    return Command(
        kind="pr_merged",
        repo=repo,
        pr_number=_get(payload, "pull_request", "number"),
        head_ref=head_ref,
        merged_at=_get(payload, "pull_request", "merged_at"),
        merge_commit_sha=_get(payload, "pull_request", "merge_commit_sha") or "",
        author=_get(payload, "pull_request", "merged_by", "login") or "",
    )
