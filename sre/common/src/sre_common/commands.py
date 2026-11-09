"""GitHub command parsing."""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator

CONVERSATION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]*$"


class Command(BaseModel):
    """A command from GitHub (issue comment or PR merge)."""

    kind: Literal["investigate", "draft_fix", "implement", "pr_merged"]
    repo: str
    issue_number: int | None = None
    issue_url: str = ""
    comment_id: int | None = None
    author: str = ""
    conversation_id: str | None = None
    trigger_source: Literal["comment", "label"] | None = None
    pr_number: int | None = None
    head_ref: str = ""
    merged_at: datetime | None = None
    merge_commit_sha: str = ""
    delivery_id: str = ""

    @field_validator("conversation_id")
    @classmethod
    def validate_conversation_id(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if len(v) > 128:
            raise ValueError("conversation_id exceeds 128 characters")
        if not re.match(CONVERSATION_ID_PATTERN, v):
            raise ValueError(
                f"conversation_id must match {CONVERSATION_ID_PATTERN}"
            )
        return v

    @property
    def dedup_key(self) -> str:
        """Deduplication key for this command."""
        if self.comment_id is not None:
            return f"comment-{self.comment_id}"
        if self.delivery_id:
            return f"delivery-{self.delivery_id}"
        raise ValueError("Command has neither comment_id nor delivery_id")
