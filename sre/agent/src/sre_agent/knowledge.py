"""The incident as a record for the knowledge graph (``shop_knowledge.incidents``)."""

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from shop_knowledge.incidents import IncidentRecord

from sre_agent.verify import VerifiedEvidence

_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def knowledge_enabled(incident: Mapping[str, Any]) -> bool:
    """Drill incidents never reach the graph."""
    return incident.get("trigger") != "drill"


def build_incident_record(
    incident: Mapping[str, Any],
    verified: VerifiedEvidence,
    *,
    title: str,
    primary_revision: str | None,
    primary_sha: str | None,
    status: Literal["open", "resolved"],
    fixed_by_pr: int | None = None,
    resolved_at: datetime | None = None,
    alerts: Sequence[Mapping[str, Any]] = (),
) -> dict:
    """The fields of an ``IncidentRecord``, validated, as a dict.

    The root cause, LangGraph node and error signature come from the top
    hypothesis; ``caused_by_sha`` is its commit only when verified. The methods are
    the verified code references with a qualname and the role ``cause`` or
    ``symptom``; the graph links them at *primary_sha*, so they are kept only when
    that is a full commit SHA. ``started_at`` is the earliest of *alerts*' start
    times, or ``opened_at`` without alerts.
    """
    draft = verified.draft
    top = draft.hypotheses[0] if draft.hypotheses else None
    caused_by_sha = None
    if top is not None and top.caused_by_commit:
        check = verified.checks.get(("hypothesis_commit", 0))
        if check is not None and check.verified:
            caused_by_sha = top.caused_by_commit
    methods = []
    sha = primary_sha or ""
    if _FULL_SHA.fullmatch(sha):
        methods = list(
            dict.fromkeys(
                (ref.path, ref.qualname, ref.role)
                for i, ref in enumerate(draft.evidence.code)
                if ref.qualname
                and ref.role in ("cause", "symptom")
                and _verified(verified, ("code", i))
            )
        )
    starts = [a["started_at"] for a in alerts if a.get("started_at") is not None]
    record = IncidentRecord(
        incident_key=incident["incident_id"],
        title=title,
        summary=draft.summary_ja,
        root_cause=(
            "\n".join(part for part in (top.title_ja, top.explanation_ja) if part)
            if top
            else ""
        ),
        status=status,
        started_at=min(starts) if starts else incident["opened_at"],
        resolved_at=resolved_at,
        issue_number=incident.get("issue_number") or 0,
        issue_url=incident.get("issue_url") or "",
        revision=primary_revision or "",
        sha=sha,
        lg_node=top.lg_node if top else "",
        error_signature=top.error_signature if top else "",
        caused_by_sha=caused_by_sha,
        caused_by_confidence=round(top.confidence * 100) if top else 0,
        fixed_by_pr=fixed_by_pr,
        methods=methods,
    )
    return record.model_dump()


def _verified(verified: VerifiedEvidence, key: tuple[str, int]) -> bool:
    check = verified.checks.get(key)
    return check is not None and check.verified


def record_json(record: Mapping[str, Any]) -> dict:
    """*record* validated as an ``IncidentRecord``, in its JSON form: what the
    orchestrator API takes (times as text, methods as lists)."""
    return IncidentRecord.model_validate(record).model_dump(mode="json")


def record_for_store(record: Mapping[str, Any]) -> dict:
    """A JSON-form record as a Firestore map. Firestore arrays cannot hold arrays,
    so each method becomes ``{path, qualname, role}``."""
    return {
        **record,
        "methods": [
            {"path": path, "qualname": qualname, "role": role}
            for path, qualname, role in record.get("methods") or ()
        ],
    }


def record_from_store(stored: Mapping[str, Any]) -> dict:
    """The JSON-form record that ``record_for_store`` stored."""
    return {
        **stored,
        "methods": [
            [method["path"], method["qualname"], method["role"]]
            for method in stored.get("methods") or ()
        ],
    }
