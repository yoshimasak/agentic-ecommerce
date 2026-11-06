from datetime import UTC, datetime

import pytest
from evidence_fakes import INCIDENT_ID, regression_raw
from fakes import NOW, PR_NUMBER, FakeKnowledge, FakeRunner, incident_doc, make_world
from shop_knowledge.incidents import IncidentRecord

from sre_agent import workspace
from sre_agent.investigate import run_investigation
from sre_agent.resolve import run_resolution

MERGED_AT = datetime(2026, 11, 2, 12, 0, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


def records(world):
    return [
        call[1] for call in world.orchestrator.calls if call[0] == "record_incident"
    ]


@pytest.mark.anyio
async def test_resolution_waits_for_indexed_pr_then_records_resolved(tmp_path):
    knowledge = FakeKnowledge(indexed=(False, True))
    world = make_world(
        tmp_path,
        [incident_doc()],
        runner=FakeRunner(regression_raw()),
        knowledge=knowledge,
    )
    # The investigation records the incident open; the fix run then opens PR 15.
    await run_investigation(INCIDENT_ID, 1, world.deps, world.settings)
    world.store.update(INCIDENT_ID, {"fix.pr_number": PR_NUMBER})
    (opened,) = records(world)

    first = run_resolution(
        INCIDENT_ID, PR_NUMBER, MERGED_AT, world.deps, world.settings
    )

    assert first.status == "not_indexed"
    assert len(records(world)) == 1
    assert world.store.docs[INCIDENT_ID]["knowledge"]["resolved_recorded_at"] is None

    second = run_resolution(
        INCIDENT_ID, PR_NUMBER, MERGED_AT, world.deps, world.settings
    )

    assert second.status == "recorded"
    assert knowledge.pr_checks == [PR_NUMBER, PR_NUMBER]
    _, resolved = records(world)
    assert resolved["status"] == "resolved"
    assert resolved["fixed_by_pr"] == PR_NUMBER
    record = IncidentRecord.model_validate(resolved)
    assert record.resolved_at == MERGED_AT
    # Everything else is the record the investigation wrote, methods included.
    unchanged = {
        k: v
        for k, v in resolved.items()
        if k not in ("status", "resolved_at", "fixed_by_pr")
    }
    assert unchanged == {
        k: v
        for k, v in opened.items()
        if k not in ("status", "resolved_at", "fixed_by_pr")
    }
    assert record.methods == [
        ("shop/common/src/shop_common/logging.py", "_JsonFormatter.format", "cause")
    ]
    assert world.store.docs[INCIDENT_ID]["knowledge"]["resolved_recorded_at"] == NOW


def test_resolution_ignores_other_prs(tmp_path):
    knowledge = FakeKnowledge()
    stored = {"record": {"incident_key": INCIDENT_ID}, "graph_incident_id": "g"}
    other = incident_doc(fix={"pr_number": PR_NUMBER}, knowledge=stored)
    drill = incident_doc("drill", fix={"pr_number": PR_NUMBER}, knowledge=stored)

    for doc, pr_number in ((other, PR_NUMBER + 1), (drill, PR_NUMBER)):
        world = make_world(tmp_path, [doc], knowledge=knowledge)

        outcome = run_resolution(
            INCIDENT_ID, pr_number, MERGED_AT, world.deps, world.settings
        )

        assert outcome.status == "ignored"
        assert world.orchestrator.calls == []
        assert (
            world.store.docs[INCIDENT_ID]["knowledge"].get("resolved_recorded_at")
            is None
        )
    assert knowledge.pr_checks == []
