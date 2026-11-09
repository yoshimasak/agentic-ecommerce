"""The draft-PR rule: when a fix PR opens without a human asking for one."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sre_agent.verify import VerifiedEvidence

COMPETING_CONFIDENCE = 0.5


class AutoFixDecision(NamedTuple):
    fire: bool
    reason: str


def _has_verified_cause_code(verified: VerifiedEvidence) -> bool:
    """shop/ 配下に実在検証済みの原因コード参照（role == 'cause'）が 1 件以上あるか判定する。"""
    for index, ref in enumerate(verified.draft.evidence.code):
        check = verified.checks.get(("code", index))
        if (
            ref.role == "cause"
            and ref.path.startswith("shop/")
            and check is not None
            and check.verified
        ):
            return True
    return False


def _has_competing_pr_hypothesis(verified: VerifiedEvidence, top_pr: int | None) -> bool:
    """確信度 0.5 以上の別仮説が異なる原因 PR を指しているか判定する。"""
    return any(
        h.confidence >= COMPETING_CONFIDENCE
        and h.caused_by_pr is not None
        and h.caused_by_pr != top_pr
        for h in verified.draft.hypotheses[1:]
    )


def should_auto_fix(
    incident: Mapping[str, Any],
    verified: VerifiedEvidence,
    *,
    now: datetime,
    min_confidence: float = 0.8,
    max_pr_age_h: int = 24,
    require_pr: bool = False,
) -> AutoFixDecision:
    """調査完了後に人間コメント（/draft-fix）無しで修正 PR を自動作成するか判定する。

    - ``require_pr=True``（厳格モード）: 直近 *max_pr_age_h* 時間以内にマージされた単一 PR による
      ``deploy_regression`` のみ自動発火する（``single_recent_pr``）。
    - ``require_pr=False``（既定）: 上記に加え、推奨対応が ``hotfix`` かつ ``shop/`` 配下に検証済みの
      原因コード参照（``CodeRef.role == 'cause'``）がある場合も ``verified_code_cause`` で自動発火する。
    """
    if (incident.get("fix") or {}).get("pr_number") is not None:
        return AutoFixDecision(False, "fix_exists")
    if incident.get("trigger") != "alert":
        return AutoFixDecision(False, "manual_trigger")
    hypotheses = verified.draft.hypotheses
    top = hypotheses[0] if hypotheses else None

    if require_pr:
        if top is None or top.kind != "deploy_regression":
            return AutoFixDecision(False, "not_deploy_regression")
        if top.confidence < min_confidence:
            return AutoFixDecision(False, "low_confidence")
        check = verified.checks.get(("hypothesis_pr", 0))
        pull = (
            verified.pulls.get(top.caused_by_pr) if top.caused_by_pr is not None else None
        )
        if check is None or not check.verified or pull is None:
            return AutoFixDecision(False, "no_verified_pr")
        if pull.merged_at is None:
            return AutoFixDecision(False, "pr_not_merged")
        opened_at = incident["opened_at"]
        if not opened_at - timedelta(hours=max_pr_age_h) <= pull.merged_at <= opened_at:
            return AutoFixDecision(False, "pr_too_old")
        if _has_competing_pr_hypothesis(verified, top.caused_by_pr):
            return AutoFixDecision(False, "competing_hypothesis")
        return AutoFixDecision(True, "single_recent_pr")

    if top is None:
        return AutoFixDecision(False, "no_hypothesis")
    if top.confidence < min_confidence:
        return AutoFixDecision(False, "low_confidence")
    if _has_competing_pr_hypothesis(verified, top.caused_by_pr):
        return AutoFixDecision(False, "competing_hypothesis")

    # 原因 PR が指定され検証できている場合は、マージ済み＆直近であれば single_recent_pr で発火
    if top.kind == "deploy_regression" and top.caused_by_pr is not None:
        check = verified.checks.get(("hypothesis_pr", 0))
        pull = verified.pulls.get(top.caused_by_pr)
        if check is not None and check.verified and pull is not None:
            if pull.merged_at is None:
                return AutoFixDecision(False, "pr_not_merged")
            opened_at = incident["opened_at"]
            if opened_at - timedelta(hours=max_pr_age_h) <= pull.merged_at <= opened_at:
                return AutoFixDecision(True, "single_recent_pr")

    # PR が無くても、hotfix 推奨かつ shop/ 配下に検証済みの原因コードがあれば自動 PR 起票する
    if verified.draft.recommendation != "hotfix":
        return AutoFixDecision(False, "not_hotfix")
    if not _has_verified_cause_code(verified):
        return AutoFixDecision(False, "no_verified_code_cause")
    return AutoFixDecision(True, "verified_code_cause")
