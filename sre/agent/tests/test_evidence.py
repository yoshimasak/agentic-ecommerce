from datetime import UTC, datetime

from evidence_fakes import SHA, regression_raw

from sre_agent.evidence import EvidenceDraft, clamp_draft, parse_draft


def test_regression_fixture_parses():
    draft = parse_draft(regression_raw())

    top = draft.hypotheses[0]
    assert (top.rank, top.kind, top.confidence) == (1, "deploy_regression", 0.9)
    assert (top.caused_by_pr, top.caused_by_commit) == (7, SHA)
    [code] = draft.evidence.code
    assert (code.path, code.line, code.qualname, code.role, code.sha) == (
        "shop/common/src/shop_common/logging.py",
        64,
        "_JsonFormatter.format",
        "cause",
        SHA,
    )
    assert draft.evidence.logs[0].timestamp == datetime(
        2026, 11, 2, 9, 31, 5, 123456, tzinfo=UTC
    )
    assert draft.recommendation == "hotfix"

    # Hypotheses are kept in rank order, and a time without a zone is UTC.
    raw = regression_raw()
    raw["hypotheses"].reverse()
    raw["since"] = "2026-11-02T09:30:12"
    draft = parse_draft(raw)
    assert [h.rank for h in draft.hypotheses] == [1, 2]
    assert draft.since == datetime(2026, 11, 2, 9, 30, 12, tzinfo=UTC)


def test_clamp_draft_truncates_overlong_fields():
    raw = regression_raw()
    raw["summary_ja"] = "あ" * 500
    log = raw["evidence"]["logs"][0]
    raw["evidence"]["logs"] = [
        dict(log, insert_id=f"log-{i}", summary_ja="い" * 300) for i in range(40)
    ]
    raw["hypotheses"][0]["explanation_ja"] = "う" * 3000
    raw["next_checks_ja"] = ["え" * 2500] * 12

    clamped = clamp_draft(raw)

    assert len(clamped["summary_ja"]) == 200
    assert len(clamped["evidence"]["logs"]) == 20
    assert {len(entry["summary_ja"]) for entry in clamped["evidence"]["logs"]} == {200}
    assert len(clamped["hypotheses"][0]["explanation_ja"]) == 2000
    assert [len(check) for check in clamped["next_checks_ja"]] == [2000] * 10
    assert len(raw["summary_ja"]) == 500  # the input is left alone

    draft = parse_draft(raw)
    assert len(draft.summary_ja) == 200
    assert [entry.insert_id for entry in draft.evidence.logs] == [
        f"log-{i}" for i in range(20)
    ]


def test_schema_has_no_verification_fields():
    names = set()

    def walk(node):
        if isinstance(node, dict):
            names.update((node.get("properties") or {}).keys())
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(EvidenceDraft.model_json_schema())

    assert "verified" not in names
    assert "url" not in names
    # The walk reached the nested reference models.
    assert {"insert_id", "trace_id", "checkpoint_id", "caused_by_pr", "line"} <= names
