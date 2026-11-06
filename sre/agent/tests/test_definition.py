import json
from pathlib import Path

from sre_agent.config import load_settings
from sre_agent.definition import (
    BASE_AGENT,
    SKILL_NAMES,
    agent_definition,
    definition_settings,
    main,
)
from sre_agent.prompts import (
    FIX_IDENTITY_JA,
    IDENTITY_JA,
    SECTIONS_FIX,
    SECTIONS_INVESTIGATE,
)

COMMITTED = Path(__file__).resolve().parents[2] / "agent-definitions"
KEYS = [
    "id",
    "base_agent",
    "description",
    "system_instruction",
    "tools",
    "base_environment",
]


def test_definition_shape(base_env):
    settings = load_settings()
    investigator = agent_definition("investigate", settings)
    fixer = agent_definition("fix", settings)

    assert list(investigator) == KEYS
    assert list(fixer) == KEYS
    assert (investigator["id"], fixer["id"]) == ("sre-investigator", "sre-fixer")
    assert investigator["base_agent"] == fixer["base_agent"] == BASE_AGENT
    assert BASE_AGENT == "antigravity-preview-05-2026"

    tools = {t.get("name", t["type"]): t for t in investigator["tools"]}
    assert tools["spanner"] == {
        "type": "mcp_server",
        "name": "spanner",
        "url": "https://spanner.googleapis.com/mcp",
        "headers": {"X-Goog-User-Project": "demo-project"},
    }
    # One entry per MCP row with a URL: github runs over stdio inside sre-agent,
    # and a Managed Agent takes remote Streamable HTTP servers only.
    assert list(tools) == [
        "logging",
        "monitoring",
        "trace",
        "firestore",
        "spanner",
        "langfuse",
        "code_execution",
        "filesystem",
    ]
    assert tools["langfuse"] == {
        "type": "mcp_server",
        "name": "langfuse",
        "url": "http://10.10.1.10:3000/api/public/mcp",
    }
    assert fixer["tools"] == [{"type": "code_execution"}, {"type": "filesystem"}]

    assert len(SKILL_NAMES) == 7
    assert set(SKILL_NAMES) == {
        "cloud-tasks",
        "deploy-regression",
        "evidence-package",
        "fix-pr",
        "observability-gap",
        "gql",
        "impact",
    }
    for definition in (investigator, fixer):
        text = json.dumps(definition, ensure_ascii=False)
        assert "Authorization" not in text
        assert "canary" not in text and "pk-lf-test" not in text
        environment = definition["base_environment"]
        assert environment["type"] == "remote"
        assert environment["network"] == {"allowlist": []}
        assert environment["sources"] == [
            {
                "type": "gcs",
                "source": f"gs://demo-project-sre-skills/{skill}",
                "target": f"/.agent/skills/{skill}",
            }
            for skill in SKILL_NAMES
        ]

    # The same instructions the runner gives the harness.
    for definition, identity, sections in (
        (investigator, IDENTITY_JA, SECTIONS_INVESTIGATE),
        (fixer, FIX_IDENTITY_JA, SECTIONS_FIX),
    ):
        assert definition["system_instruction"].startswith(identity)
        for section in sections:
            assert section.content in definition["system_instruction"]


def test_committed_definitions_match_generated(tmp_path, capsys):
    assert main(["--check", str(COMMITTED)]) == 0
    settings = definition_settings()
    for name, mode in (
        ("sre-investigator.json", "investigate"),
        ("sre-fixer.json", "fix"),
    ):
        committed = json.loads((COMMITTED / name).read_text(encoding="utf-8"))
        assert committed == agent_definition(mode, settings)

    # --check notices drift: a changed file and a missing one.
    assert main(["--write", str(tmp_path)]) == 0
    assert main(["--check", str(tmp_path)]) == 0
    changed = tmp_path / "sre-fixer.json"
    changed.write_text(changed.read_text(encoding="utf-8").replace("sre-fixer", "x"))
    (tmp_path / "sre-investigator.json").unlink()
    capsys.readouterr()
    assert main(["--check", str(tmp_path)]) == 1
    out = capsys.readouterr()
    assert "sre-fixer.json" in out.err + out.out
    assert "sre-investigator.json" in out.err + out.out
