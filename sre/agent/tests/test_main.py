from datetime import timedelta

from evidence_fakes import INCIDENT_ID, OPENED_AT
from fakes import NOW, PR_NUMBER, FakeKnowledge, incident_doc, make_world
from fastapi.testclient import TestClient
from shop_knowledge.incidents import IncidentRecord

from sre_agent import main
from sre_agent.main import create_app


def test_routes_status_codes(tmp_path, monkeypatch):
    record = IncidentRecord(
        incident_key=INCIDENT_ID,
        title="[SRE] テスト",
        summary="テスト用の記録です。",
        root_cause="テスト用",
        status="open",
        started_at=OPENED_AT,
    ).model_dump(mode="json")
    doc = incident_doc(
        investigation={"status": "running", "lease_until": NOW + timedelta(seconds=60)},
        fix={"pr_number": PR_NUMBER},
        knowledge={"record": record, "graph_incident_id": "graph-incident-1"},
    )
    world = make_world(tmp_path, [doc], knowledge=FakeKnowledge(indexed=(False, True)))
    client = TestClient(create_app(world.deps, world.settings))
    run = {"incident_id": INCIDENT_ID, "attempt": 1}
    resolution = {
        "incident_id": INCIDENT_ID,
        "pr_number": PR_NUMBER,
        "merged_at": "2026-11-02T12:00:05Z",
    }

    # A live run: Cloud Tasks retries the delivery later.
    response = client.post("/investigations", json=run)
    assert (response.status_code, response.json()) == (409, {"status": "in_progress"})
    # Anything else is answered, so the task is not retried.
    response = client.post("/fixes", json=run)
    assert (response.status_code, response.json()) == (200, {"status": "stale"})
    # Until the re-index has the PR, Cloud Tasks polls.
    response = client.post("/resolutions", json=resolution)
    assert (response.status_code, response.json()) == (503, {"status": "not_indexed"})
    response = client.post("/resolutions", json=resolution)
    assert (response.status_code, response.json()) == (200, {"status": "recorded"})
    assert world.orchestrator.names() == ["record_incident"]
    assert client.get("/health").json() == {"status": "ok"}

    async def failing_selfcheck(deps, settings):
        raise RuntimeError("sandbox CLI missing")

    monkeypatch.setattr(main, "run_selfcheck", failing_selfcheck)
    response = client.post("/selfcheck", json={})
    assert response.status_code == 200  # never retried: a selfcheck costs Gemini calls
    assert "sandbox CLI missing" in response.json()["error"]
