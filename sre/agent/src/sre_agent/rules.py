"""The draft-PR rule: when a fix PR opens without a human asking for one."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sre_agent.verify import VerifiedEvidence

COMPETING_CONFIDENCE = 0.5


class AutoFixDecision(NamedTuple):
    fire: bool
    reason: str


def should_auto_fix(
    incident: Mapping[str, Any],
    verified: VerifiedEvidence,
    *,
    now: datetime,
    min_confidence: float = 0.8,
    max_pr_age_h: int = 24,
) -> AutoFixDecision:
    """Fire only for a single recent PR. The first failing check gives the reason:

    1. the incident already has a fix PR (``fix_exists``): one per incident, even
       after a human closed it unmerged;
    2. a human or a drill started it (``manual_trigger``);
    3. the top hypothesis is not a deploy regression (``not_deploy_regression``);
    4. its confidence is below *min_confidence* (``low_confidence``);
    5. its ``caused_by_pr`` is not a verified PR (``no_verified_pr``);
    6. that PR is not merged (``pr_not_merged``);
    7. it merged more than *max_pr_age_h* hours before the incident opened, or
       after (``pr_too_old``);
    8. another hypothesis with confidence of at least 0.5 names a different PR
       (``competing_hypothesis``).

    Otherwise it fires with ``single_recent_pr``. Ages count from ``opened_at``,
    not *now*, so a rerun decides as the first run did.
    """
    if (incident.get("fix") or {}).get("pr_number") is not None:
        return AutoFixDecision(False, "fix_exists")
    if incident.get("trigger") != "alert":
        return AutoFixDecision(False, "manual_trigger")
    hypotheses = verified.draft.hypotheses
    top = hypotheses[0] if hypotheses else None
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
    if any(
        h.confidence >= COMPETING_CONFIDENCE
        and h.caused_by_pr is not None
        and h.caused_by_pr != top.caused_by_pr
        for h in hypotheses[1:]
    ):
        return AutoFixDecision(False, "competing_hypothesis")
    return AutoFixDecision(True, "single_recent_pr")
