from datetime import UTC, datetime

import pytest

from sre_common.commands import Command


def test_command_dedup_key_prefers_comment_then_delivery():
    # Comment ID takes precedence
    cmd = Command(
        kind="investigate",
        repo="yoshimasak/agentic-ecommerce",
        comment_id=991,
        delivery_id="test-delivery"
    )
    assert cmd.dedup_key == "comment-991"

    # Delivery ID when no comment ID
    cmd = Command(
        kind="pr_merged",
        repo="yoshimasak/agentic-ecommerce",
        delivery_id="72d3162e-cc78-11e3-81ab-4c9367dc0958",
        pr_number=123,
        merged_at=datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
    )
    assert cmd.dedup_key == "delivery-72d3162e-cc78-11e3-81ab-4c9367dc0958"

    # Neither raises ValueError
    cmd = Command(
        kind="investigate",
        repo="yoshimasak/agentic-ecommerce"
    )
    with pytest.raises(ValueError):
        _ = cmd.dedup_key
