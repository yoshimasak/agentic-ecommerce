from datetime import timedelta

from evidence_fakes import (
    INCIDENT_ID,
    OPENED_AT,
    REPO,
    SHA,
    alert_doc,
    incident,
    regression_raw,
    verify,
)
from shop_knowledge.incidents import IncidentRecord

from sre_agent.evidence import parse_draft
from sre_agent.knowledge import build_incident_record, knowledge_enabled

LOGGING_PY = "shop/common/src/shop_common/logging.py"


def build(verified, **options):
    return build_incident_record(
        incident(),
        verified,
        title="[SRE] PR の回帰",
        primary_revision="shop-worker-00012-abc",
        primary_sha=SHA,
        status="open",
        **options,
    )


def test_record_maps_fields_and_validates():
    draft = parse_draft(regression_raw())
    first = OPENED_AT - timedelta(minutes=2)
    alerts = [alert_doc(OPENED_AT), alert_doc(first, alert_id="0.def456")]

    record = build(verify(draft), alerts=alerts)

    parsed = IncidentRecord.model_validate(record)
    assert parsed.caused_by_confidence == 90
    assert parsed.methods == [(LOGGING_PY, "_JsonFormatter.format", "cause")]
    assert parsed.status == "open"
    top = draft.hypotheses[0]
    assert record["incident_key"] == INCIDENT_ID
    assert record["title"] == "[SRE] PR の回帰"
    assert record["summary"] == draft.summary_ja
    assert record["root_cause"] == f"{top.title_ja}\n{top.explanation_ja}"
    assert record["started_at"] == first  # the earliest alert
    assert (record["issue_number"], record["issue_url"]) == (
        3,
        f"https://github.com/{REPO}/issues/3",
    )
    assert (record["revision"], record["sha"]) == ("shop-worker-00012-abc", SHA)
    assert (record["lg_node"], record["error_signature"]) == (
        "brain/answer",
        "TypeError: Object of type bytes is not JSON serializable",
    )
    assert record["caused_by_sha"] == SHA
    assert (record["fixed_by_pr"], record["resolved_at"]) == (None, None)

    # Unverified references stay out; without alerts the incident's open time counts.
    unverified = build(verify(draft, commits=set(), lines=None))
    assert unverified["caused_by_sha"] is None
    assert unverified["methods"] == []
    assert unverified["started_at"] == OPENED_AT

    # Methods: symptoms count too; context, a missing qualname and repeats do not.
    raw = regression_raw()
    cause = raw["evidence"]["code"][0]
    raw["evidence"]["code"] += [
        dict(cause, qualname="configure_logging", role="symptom"),
        dict(cause, qualname="_ContextFilter.filter", role="context"),
        dict(cause, qualname=""),
        cause,
    ]
    assert build(verify(parse_draft(raw)))["methods"] == [
        (LOGGING_PY, "_JsonFormatter.format", "cause"),
        (LOGGING_PY, "configure_logging", "symptom"),
    ]
    # Without a full commit SHA for the revision the graph could not place them.
    no_sha = build_incident_record(
        incident(),
        verify(draft),
        title="t",
        primary_revision=None,
        primary_sha=None,
        status="open",
    )
    assert (no_sha["methods"], no_sha["sha"], no_sha["revision"]) == ([], "", "")


def test_drill_incident_has_no_record():
    assert knowledge_enabled({"trigger": "drill"}) is False
    assert knowledge_enabled({"trigger": "alert"}) is True
    assert knowledge_enabled({"trigger": "manual"}) is True
