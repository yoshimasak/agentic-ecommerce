"""The knowledge write-back after an SRE Agent PR merges: the incident's open record
goes back to the graph ``resolved``, fixed by that PR.

The ``IncidentFixedBy`` edge needs the PR's row, which only Phase 3's re-index
writes, so the resolution waits (``not_indexed``) until the row is there.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from shop_common import log_context

from sre_agent.config import Settings
from sre_agent.deps import AgentDeps
from sre_agent.knowledge import knowledge_enabled, record_from_store, record_json

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolveOutcome:
    status: Literal["recorded", "not_indexed", "ignored"]


def run_resolution(
    incident_id: str,
    pr_number: int,
    merged_at: datetime | None,
    deps: AgentDeps,
    settings: Settings,
) -> ResolveOutcome:
    """Record the incident resolved by *pr_number*. ``ignored`` unless that PR is
    the incident's fix and the incident reaches the graph (not a drill) with an open
    record; ``not_indexed`` until the PR's row exists."""
    with log_context(incident_id=incident_id, pr_number=pr_number):
        incident = deps.store.get(incident_id)
        reason = None
        if incident is None:
            reason = "no_incident"
        elif (incident.get("fix") or {}).get("pr_number") != pr_number:
            reason = "not_the_fix_pr"
        elif not knowledge_enabled(incident):
            reason = "drill"
        elif not (incident.get("knowledge") or {}).get("record"):
            reason = "no_open_record"
        if reason is not None:
            logger.info("resolution_ignored", extra={"reason": reason})
            return ResolveOutcome("ignored")
        if not deps.knowledge.pr_indexed(pr_number):
            logger.info("resolution_waiting_for_index")
            return ResolveOutcome("not_indexed")
        record = record_json(
            {
                **record_from_store(incident["knowledge"]["record"]),
                "status": "resolved",
                "resolved_at": merged_at,
                "fixed_by_pr": pr_number,
            }
        )
        deps.orchestrator.record_incident(record)
        deps.store.update(incident_id, {"knowledge.resolved_recorded_at": deps.clock()})
        logger.info("resolution_recorded")
        return ResolveOutcome("recorded")
