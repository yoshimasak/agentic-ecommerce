import logging
from datetime import timedelta

import pytest
from evidence_fakes import INCIDENT_ID, SHA, regression_raw, section
from fakes import (
    ISSUE,
    NOW,
    READER_TOKEN,
    FakeKnowledge,
    FakeMint,
    FakeRunner,
    incident_doc,
    make_world,
)
from shop_knowledge.incidents import SimilarIncident

from sre_agent import workspace
from sre_agent.investigate import run_investigation
from sre_agent.render import H_SIMILAR, MSG_STARTED, NONE_JA, SECTION_HEADINGS
from sre_agent.rules import AutoFixDecision
from sre_agent.tokens import TokenLifetimeError

RUN_ID = f"investigation-{INCIDENT_ID}-a1"


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


async def investigate(world, attempt=1):
    return await run_investigation(INCIDENT_ID, attempt, world.deps, world.settings)


def posted_body(world) -> str:
    """The last body delivered: the issue body, or the last comment."""
    for call in reversed(world.orchestrator.calls):
        if call[0] == "update_issue":
            return call[2].body
        if call[0] == "comment":
            return call[2]
    raise AssertionError("nothing was posted")


def similar(key, title):
    return SimilarIncident(
        incident_key=key,
        title=title,
        issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{len(key)}",
        root_cause="設定の誤り",
        fix_pr_url="",
        distance=0.1,
    )


@pytest.mark.anyio
async def test_alert_incident_posts_placeholder_then_package(tmp_path):
    world = make_world(tmp_path, [incident_doc()], runner=FakeRunner(regression_raw()))

    outcome = await investigate(world)

    assert world.orchestrator.names() == [
        "create_issue",
        "update_issue",
        "record_incident",
    ]
    _, created = world.orchestrator.calls[0]
    assert created.title.startswith("[SRE] 調査中:")
    assert created.labels == ["sre-agent", "incident"]
    assert created.incident_id == INCIDENT_ID
    _, number, update = world.orchestrator.calls[1]
    assert number == ISSUE
    positions = [update.body.index(f"\n{h}\n") for h in SECTION_HEADINGS]
    assert positions == sorted(positions)
    _, record = world.orchestrator.calls[2]
    assert record["status"] == "open"
    assert record["issue_number"] == ISSUE
    assert record["sha"] == SHA  # the revision that served when the incident opened

    doc = world.store.docs[INCIDENT_ID]
    assert doc["issue_number"] == ISSUE
    assert doc["investigation"]["status"] == "done"
    assert doc["investigation"]["tool_calls"] == 12
    assert doc["investigation"]["unverified_refs"] == 0
    assert doc["primary"] == {
        "service": "shop-worker",
        "revision": "shop-worker-00012-abc",
        "sha": SHA,
    }
    assert doc["evidence"]["draft"]["hypotheses"][0]["caused_by_pr"] == 7
    assert doc["knowledge"]["graph_incident_id"] == "graph-incident-1"
    assert world.cloner.calls == [("yoshimasak/agentic-ecommerce", SHA)]
    assert world.knowledge.snapshots == [SHA]
    assert world.sandbox.started and world.sandbox.closed

    assert outcome.status == "done"
    assert outcome.issue_number == ISSUE
    assert outcome.auto_fix == AutoFixDecision(True, "single_recent_pr")
    assert world.enqueuer.calls == [
        {
            "queue": "sre-work",
            "path": "/fixes",
            "body": {"incident_id": INCIDENT_ID, "attempt": 1},
            "task_id": f"fix-{INCIDENT_ID}-a1",
        }
    ]
    assert doc["fix"]["requested_by"] == "auto"


@pytest.mark.anyio
async def test_similar_failure_degrades_and_excludes_self(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    broken = FakeKnowledge(raises=RuntimeError("spanner unavailable"))
    world = make_world(
        tmp_path / "a",
        [incident_doc()],
        runner=FakeRunner(regression_raw()),
        knowledge=broken,
    )

    outcome = await investigate(world)

    assert outcome.status == "done"
    assert section(posted_body(world), H_SIMILAR) == NONE_JA
    assert "similar_incidents_failed" in [r.getMessage() for r in caplog.records]

    rows = [similar(INCIDENT_ID, "この調査自身"), similar("inc-old", "以前の障害")]
    working = FakeKnowledge(rows)
    world = make_world(
        tmp_path / "b",
        [incident_doc()],
        runner=FakeRunner(regression_raw()),
        knowledge=working,
    )

    await investigate(world)

    listed = section(posted_body(world), H_SIMILAR)
    assert "以前の障害" in listed
    assert "この調査自身" not in listed
    ((text, k),) = working.asked
    assert k == 4  # one more than shown, so dropping itself still leaves three
    assert "http_5xx" in text and "shop-worker" in text


@pytest.mark.anyio
async def test_manual_incident_posts_comments_only(tmp_path):
    world = make_world(
        tmp_path, [incident_doc("manual")], runner=FakeRunner(regression_raw())
    )

    outcome = await investigate(world)

    assert "create_issue" not in world.orchestrator.names()
    assert "update_issue" not in world.orchestrator.names()
    started, package = world.orchestrator.comments()
    assert started.splitlines()[0].startswith("<!-- sre-agent ")
    assert MSG_STARTED.format(incident_id=INCIDENT_ID) in started
    assert all(f"\n{h}\n" in package for h in SECTION_HEADINGS)
    assert [c[1] for c in world.orchestrator.calls if c[0] == "comment"] == [
        ISSUE,
        ISSUE,
    ]
    assert outcome.status == "done"
    assert outcome.auto_fix.reason == "manual_trigger"
    assert world.enqueuer.calls == []


@pytest.mark.anyio
async def test_agent_timeout_posts_failure_and_marks_failed(tmp_path):
    world = make_world(tmp_path, [incident_doc()], runner=FakeRunner(error="timeout"))

    outcome = await investigate(world)

    assert world.orchestrator.names() == ["create_issue", "update_issue"]
    _, _, update = world.orchestrator.calls[1]
    assert "調査に失敗しました（理由: timeout）" in update.body
    assert update.title.startswith("[SRE] 調査失敗:")
    run = world.store.docs[INCIDENT_ID]["investigation"]
    assert (run["status"], run["error"]) == ("failed", "timeout")
    assert outcome.status == "failed"
    assert outcome.auto_fix is None
    assert world.enqueuer.calls == []


@pytest.mark.anyio
async def test_failed_rerun_keeps_the_delivered_package(tmp_path):
    """A rerun that fails leaves the package an earlier attempt posted in the issue
    body and says so in a notice; only a body that never held a package is replaced."""
    delivered = incident_doc(
        issue_number=ISSUE,
        issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{ISSUE}",
        investigation={"status": "queued", "attempt": 2},
        evidence={"draft": regression_raw(), "checks": []},
    )
    world = make_world(tmp_path, [delivered], runner=FakeRunner(error="timeout"))

    outcome = await investigate(world, attempt=2)

    assert world.orchestrator.names() == ["comment"]
    _, number, body = world.orchestrator.calls[0]
    assert number == ISSUE
    assert f"incident={INCIDENT_ID} kind=notice" in body
    assert "再調査に失敗しました（試行 2、理由: timeout）。本文は前回の調査結果のままです。" in body
    run = world.store.docs[INCIDENT_ID]["investigation"]
    assert (run["status"], run["error"]) == ("failed", "timeout")
    assert (outcome.status, outcome.issue_number, outcome.auto_fix) == (
        "failed",
        ISSUE,
        None,
    )

    # The first attempt's failure still replaces its placeholder with the failure body.
    never = incident_doc(
        issue_number=ISSUE,
        issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{ISSUE}",
        investigation={"status": "queued", "attempt": 2},
    )
    world = make_world(tmp_path, [never], runner=FakeRunner(error="timeout"))

    await investigate(world, attempt=2)

    assert world.orchestrator.names() == ["update_issue"]
    assert world.orchestrator.calls[0][2].title.startswith("[SRE] 調査失敗:")


@pytest.mark.anyio
async def test_stale_or_running_claims_do_nothing(tmp_path):
    running = {"status": "running", "lease_until": NOW + timedelta(seconds=60)}
    cases = {
        "stale": incident_doc(investigation={"attempt": 2}),
        "in_progress": incident_doc(investigation=running),
        "finished": incident_doc(investigation={"status": "done"}),
    }
    for expected, doc in cases.items():
        world = make_world(tmp_path / expected, [doc])

        outcome = await investigate(world)

        assert (outcome.status, outcome.issue_number, outcome.auto_fix) == (
            expected,
            None,
            None,
        )
        assert world.orchestrator.calls == []
        assert world.mint.calls == []
        assert world.runner.specs == []
        assert world.store.docs[INCIDENT_ID]["investigation"] == doc["investigation"]


@pytest.mark.anyio
async def test_secrets_redacted_from_posted_body(tmp_path):
    raw = regression_raw()
    world = make_world(tmp_path, [incident_doc()])
    token = world.settings.github_read_token
    raw["summary_ja"] = f"トークン {token} が見えました"
    raw["hypotheses"][0]["explanation_ja"] = f"MCP の {READER_TOKEN} と {token}"
    world.runner.output = raw

    await investigate(world)

    _, _, update = world.orchestrator.calls[1]
    for text in (update.body, update.title):
        assert token not in text
        assert READER_TOKEN not in text
        assert "[REDACTED]" in text


@pytest.mark.anyio
async def test_drill_incident_skips_knowledge(tmp_path):
    world = make_world(
        tmp_path, [incident_doc("drill")], runner=FakeRunner(regression_raw())
    )

    outcome = await investigate(world)

    assert outcome.status == "done"
    assert "record_incident" not in world.orchestrator.names()
    assert world.store.docs[INCIDENT_ID]["knowledge"]["record"] is None
    assert outcome.auto_fix.reason == "manual_trigger"


@pytest.mark.anyio
async def test_sandbox_closed_and_workspace_removed_on_failure(tmp_path):
    world = make_world(
        tmp_path, [incident_doc()], runner=FakeRunner(raises=RuntimeError("boom"))
    )

    outcome = await investigate(world)

    assert outcome.status == "failed"
    assert "調査に失敗しました（理由: internal_error）" in posted_body(world)
    assert world.sandbox.started and world.sandbox.closed
    root = tmp_path / "workspace"
    assert world.sandbox.ws.root == root / RUN_ID
    assert not (root / RUN_ID).exists()
    assert not (root / ".pristine" / RUN_ID).exists()
    assert not world.sandbox.ws.harness_data.exists()
    run = world.store.docs[INCIDENT_ID]["investigation"]
    assert (run["status"], run["error"]) == ("failed", "internal_error")


@pytest.mark.anyio
async def test_reader_token_minted_with_deadline_margin(tmp_path):
    world = make_world(
        tmp_path / "ok", [incident_doc()], runner=FakeRunner(regression_raw())
    )

    await investigate(world)

    assert world.mint.calls == [1800]  # INVESTIGATION_TIMEOUT_S + 300
    (spec,) = world.runner.specs
    assert spec.timeout_s == 1500

    expiring = FakeMint(raises=TokenLifetimeError("expires in 900 s"))
    world = make_world(tmp_path / "short", [incident_doc()], mint=expiring)

    outcome = await investigate(world)

    assert expiring.calls == [1800]
    assert outcome.status == "failed"
    assert "調査に失敗しました（理由: token_lifetime）" in posted_body(world)
    assert world.runner.specs == []
