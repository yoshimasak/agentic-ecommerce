from datetime import UTC, datetime, timedelta

import pytest
from evidence_fakes import OPENED_AT, incident, pull_info, regression_raw, verify

from sre_agent.evidence import parse_draft
from sre_agent.rules import should_auto_fix

NOW = datetime(2026, 11, 2, 9, 50, tzinfo=UTC)


def decide(doc=None, raw=None, *, require_pr=False, **verifier_options):
    verified = verify(parse_draft(raw or regression_raw()), **verifier_options)
    return should_auto_fix(
        doc or incident(), verified, now=NOW, require_pr=require_pr
    )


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


def test_verified_code_cause_fires_without_pr():
    """PR が存在しない場合や configuration / cloud_tasks_retry でも hotfix + 検証済み shop/ 原因コードがあれば自動発火する。"""
    # PR 無し + configuration（Scenario 3 のようなケース）
    no_pr_config = hypothesis_raw(kind="configuration", caused_by_pr=None)
    assert decide(raw=no_pr_config, pulls={}) == (True, "verified_code_cause")

    # Cloud Tasks 再試行 + 二重決済（Scenario 2 のようなケース）
    retry_storm = hypothesis_raw(kind="cloud_tasks_retry", caused_by_pr=None)
    assert decide(raw=retry_storm, pulls={}) == (True, "verified_code_cause")

    # 経過観察（keep_watching）推奨のときは自動 PR を作らない
    watch_only = regression_raw()
    watch_only["recommendation"] = "keep_watching"
    watch_only["hypotheses"][0]["caused_by_pr"] = None
    assert decide(raw=watch_only, pulls={}) == (False, "not_hotfix")

    # 原因コード（role == 'cause'）が無いときは自動 PR を作らない
    no_cause = regression_raw()
    no_cause["hypotheses"][0]["caused_by_pr"] = None
    for code_ref in no_cause["evidence"]["code"]:
        code_ref["role"] = "symptom"
    assert decide(raw=no_cause, pulls={}) == (False, "no_verified_code_cause")


def competing_raw(confidence=0.6):
    raw = regression_raw()
    raw["hypotheses"][1].update(confidence=confidence, caused_by_pr=8)
    return raw


def hypothesis_raw(**changes):
    raw = regression_raw()
    raw["hypotheses"][0].update(changes)
    return raw


BLOCKING_STRICT_PR = {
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


@pytest.mark.parametrize("reason", list(BLOCKING_STRICT_PR))
def test_each_blocking_reason_when_require_pr(reason):
    assert decide(require_pr=True, **BLOCKING_STRICT_PR[reason]) == (False, reason)
