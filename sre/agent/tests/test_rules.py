from datetime import UTC, datetime, timedelta

import pytest
from evidence_fakes import OPENED_AT, incident, pull_info, regression_raw, verify

from sre_agent.evidence import parse_draft
from sre_agent.rules import should_auto_fix

NOW = datetime(2026, 11, 2, 9, 50, tzinfo=UTC)


def decide(doc=None, raw=None, **verifier_options):
    verified = verify(parse_draft(raw or regression_raw()), **verifier_options)
    return should_auto_fix(doc or incident(), verified, now=NOW)


def test_single_recent_pr_fires():
    assert OPENED_AT == datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    merged = datetime(2026, 11, 2, 7, 30, tzinfo=UTC)
    assert decide(pulls={7: pull_info(merged_at=merged)}) == (True, "single_recent_pr")
    # The boundaries of "recent" are inclusive; an unmerged PR never fires.
    assert decide(pulls={7: pull_info(merged_at=OPENED_AT - timedelta(hours=24))}).fire
    assert decide(pulls={7: pull_info(merged_at=OPENED_AT)}).fire
    assert decide(pulls={7: pull_info(merged_at=None)}) == (False, "pr_not_merged")
    # The thresholds: 0.8 is confident enough; another PR competes from 0.5 up.
    assert decide(raw=hypothesis_raw(confidence=0.8)).fire
    assert decide(raw=competing_raw(confidence=0.49)).fire
    assert decide(raw=competing_raw(confidence=0.5)) == (False, "competing_hypothesis")


def competing_raw(confidence=0.6):
    raw = regression_raw()
    raw["hypotheses"][1].update(confidence=confidence, caused_by_pr=8)
    return raw


def hypothesis_raw(**changes):
    raw = regression_raw()
    raw["hypotheses"][0].update(changes)
    return raw


BLOCKING = {
    "fix_exists": {"doc": incident(fix={"status": "done", "pr_number": 15})},
    "manual_trigger": {"doc": incident(trigger="manual")},
    "not_deploy_regression": {"raw": hypothesis_raw(kind="ai_asset")},
    "low_confidence": {"raw": hypothesis_raw(confidence=0.7)},
    "no_verified_pr": {"pulls": {}},
    "pr_too_old": {
        "pulls": {7: pull_info(merged_at=datetime(2026, 11, 1, 3, 30, tzinfo=UTC))}
    },
    "competing_hypothesis": {"raw": competing_raw()},
}


@pytest.mark.parametrize("reason", list(BLOCKING))
def test_each_blocking_reason(reason):
    assert decide(**BLOCKING[reason]) == (False, reason)
