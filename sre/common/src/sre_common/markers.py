"""Markers, labels, and incident ID generation."""

import re
import secrets
from datetime import datetime

AGENT_MARKER = "<!-- sre-agent"
BRANCH_PREFIX = "sre-agent/"

LABEL_AGENT = "sre-agent"
LABEL_INCIDENT = "incident"
LABEL_DRAFT = "agent-draft"
LABEL_DRILL = "drill"

PR_BANNER = """> [!CAUTION]
> このPRはSREエージェントが作成した修正案です（agent-draft）。このままマージしないでください。担当者が内容を確認して引き取り、agent-draft ラベルを外してからマージします。"""


def marker(incident_id: str, kind: str) -> str:
    """Generate SRE Agent marker comment."""
    return f"{AGENT_MARKER} incident={incident_id} kind={kind} -->"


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
