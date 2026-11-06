import json
from datetime import UTC, datetime
from pathlib import Path

from sre_agent.config import load_settings
from sre_agent.context import investigation_context
from sre_agent.prompts import SECTIONS_INVESTIGATE, investigation_prompt
from sre_agent.workspace import Workspace


def workspace_at(root):
    root = Path(root)
    return Workspace(
        root=root,
        repo=root / "repo",
        pristine=root.parent / ".pristine" / root.name / "repo",
        replay=root / "replay",
        tools=root / "tools",
        out=root / "out",
        home=root / "home",
        scratch=root / "scratch",
        skills=root / "skills",
        harness_data=Path("/tmp/sre-harness") / root.name,
    )


def test_prompts_carry_the_exclusion_rule(base_env):
    settings = load_settings()
    incident = {
        "incident_id": "inc-20261102-093012-a1b2c3",
        "trigger": "manual",
        "opened_at": datetime(2026, 11, 2, 9, 30, 12, tzinfo=UTC),
        "conversation_id": "drill-a-3",
        "primary": None,
    }
    ctx = investigation_context(
        incident, [], {}, [], None, workspace_at("/w/r1"), settings
    )

    sections = "\n".join(s.content for s in SECTIONS_INVESTIGATE)
    assert "synthetic_exclusions" in sections
    assert "never_exclude" in sections

    prompt = investigation_prompt(ctx)
    embedded = json.loads(prompt.split("```json\n", 1)[1].split("\n```", 1)[0])
    assert embedded == ctx
    assert embedded["synthetic_exclusions"] == ctx["synthetic_exclusions"]
    assert embedded["synthetic_exclusions"]["never_exclude"] == ["drill-a-3"]
    # The signal -> skill mapping, and the skill this manual incident needs.
    for skill in (
        "deploy-regression",
        "cloud-tasks",
        "observability-gap",
    ):
        assert f"`{skill}`" in prompt
    assert "この入力に当てはまるスキル: `observability-gap`" in prompt
