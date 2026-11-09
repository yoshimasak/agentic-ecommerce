"""Markers, labels, and incident ID generation."""

import re
import secrets
from datetime import datetime

AGENT_MARKER = "<!-- sre-agent"
SWE_MARKER = "<!-- swe-agent"
BRANCH_PREFIX = "sre-agent/"
SWE_BRANCH_PREFIX = "swe-agent/"

LABEL_AGENT = "sre-agent"
LABEL_SWE = "swe-agent"
LABEL_INCIDENT = "incident"
LABEL_DRAFT = "agent-draft"
LABEL_DRILL = "drill"

PR_BANNER = """> [!CAUTION]
> このPRはSREエージェントが作成した修正案です（agent-draft）。このままマージしないでください。担当者が内容を確認して引き取り、agent-draft ラベルを外してからマージします。"""

SWE_PR_BANNER = """> [!CAUTION]
> このPRはSWEエージェントが作成した機能実装案です（agent-draft）。このままマージしないでください。担当者が内容とテスト結果を確認して引き取り、agent-draft ラベルを外してからマージします。"""


def marker(incident_id: str, kind: str) -> str:
    """Generate SRE Agent marker comment."""
    return f"{AGENT_MARKER} incident={incident_id} kind={kind} -->"


def swe_marker(task_id: str, kind: str) -> str:
    """SWE エージェントが投稿するコメント・PR 用の識別マーカーを生成する。"""
    return f"{SWE_MARKER} task={task_id} kind={kind} -->"


def swe_task_id(issue_number: int) -> str:
    """Issue 番号から SWE タスク ID を生成する。"""
    if issue_number < 1:
        raise ValueError(f"issue_number must be >= 1, got {issue_number!r}")
    return f"swe-issue-{issue_number}"


def issue_from_swe_task_id(task_id: str) -> int | None:
    """SWE タスク ID から Issue 番号を取り出す（形式外なら None）。"""
    match = re.match(r"^swe-issue-([1-9]\d*)$", task_id)
    return int(match.group(1)) if match else None


def swe_branch_for(issue_number: int) -> str:
    """Issue 番号から SWE エージェント用の PR ブランチ名を生成する。"""
    if issue_number < 1:
        raise ValueError(f"issue_number must be >= 1, got {issue_number!r}")
    return f"{SWE_BRANCH_PREFIX}issue-{issue_number}"


def issue_from_swe_branch(ref: str) -> int | None:
    """ブランチ名から SWE エージェントの対象 Issue 番号を取り出す（形式外なら None）。"""
    match = re.match(r"^swe-agent/issue-([1-9]\d*)$", ref)
    return int(match.group(1)) if match else None


def branch_for(incident_id: str) -> str:
    """Generate branch name for an incident."""
    return f"{BRANCH_PREFIX}{incident_id}"


def incident_from_branch(ref: str) -> str | None:
    """Extract incident ID from branch name, or None if not an SRE Agent branch."""
    match = re.match(r"^sre-agent/(inc-\d{8}-\d{6}-[0-9a-f]{6})$", ref)
    if match:
        return match.group(1)
    return None


def new_incident_id(now: datetime) -> str:
    """Generate a new incident ID."""
    timestamp = now.strftime("%Y%m%d-%H%M%S")
    random_hex = secrets.token_hex(3)
    return f"inc-{timestamp}-{random_hex}"
