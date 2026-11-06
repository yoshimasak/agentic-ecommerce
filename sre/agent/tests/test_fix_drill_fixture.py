import json
from pathlib import Path

from sre_agent.evidence import parse_draft

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "intake"
    / "drills"
    / "fix_drill_evidence.json"
)


def test_fix_drill_fixture_is_valid_evidence():
    draft = parse_draft(json.loads(FIXTURE.read_text(encoding="utf-8")))

    paths = [ref.path for ref in draft.evidence.code]
    assert "shop/api/tests/test_api.py" in paths
    assert all(path.startswith("shop/") for path in paths)
    assert draft.hypotheses[0].caused_by_pr is None  # a drill never auto-fixes
