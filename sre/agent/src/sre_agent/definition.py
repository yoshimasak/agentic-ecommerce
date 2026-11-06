"""The SRE Agent's two agents as Gemini Enterprise Managed Agents definitions.

The service runs them on the local harness (``runner``); these files describe the
same agents in the Managed Agents ``CreateAgent`` body, with the same system
instructions and no secrets. Nothing creates them, nor the skills bucket the
definitions name.

    python -m sre_agent.definition --write ../agent-definitions
    python -m sre_agent.definition --check ../agent-definitions   # exits 1 on drift
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Literal

from sre_agent.config import Settings, load_settings
from sre_agent.mcp import build_specs
from sre_agent.prompts import system_instruction_text, system_instructions

BASE_AGENT = "antigravity-preview-05-2026"
# sre/skills holds the first six; gql and impact come from the codedoc image.
SKILL_NAMES = (
    "cloud-tasks",
    "deploy-regression",
    "evidence-package",
    "fix-pr",
    "observability-gap",
    "gql",
    "impact",
)
AGENT_IDS = {"investigate": "sre-investigator", "fix": "sre-fixer"}
DESCRIPTIONS = {
    "investigate": (
        "Cymbal Store（アパレル EC）の本番インシデントを読み取りだけで調査し、型付きの参照で根拠を示す"
        "証拠パッケージの下書き（EvidenceDraft）を返す SRE Agent の調査エージェント。"
    ),
    "fix": (
        "調査済みのインシデントに対して、shop/ の下だけを変える最小の修正と回帰テストを作り、"
        "修正 PR の下書き（FixDraft）を返す SRE Agent の修正エージェント。"
    ),
}
DEFAULT_DIR = Path(__file__).resolve().parents[3] / "agent-definitions"
# The definitions hold no secret and must not depend on the caller's environment.
_DEFINITION_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "GITHUB_READ_TOKEN": "unused",
    "LANGFUSE_PUBLIC_KEY": "unused",
    "LANGFUSE_SECRET_KEY": "unused",
}


def definition_settings() -> Settings:
    """The settings the committed definitions are generated from."""
    return load_settings(_DEFINITION_ENV)


def agent_definition(
    mode: Literal["investigate", "fix"], settings: Settings
) -> dict[str, Any]:
    """The Managed Agents body for *mode*.

    The investigator gets one ``mcp_server`` tool per MCP server with a URL (the
    github server runs over stdio inside sre-agent, which a Managed Agent cannot
    take). Google servers carry the X-Goog-User-Project header the Managed Agents
    docs require; no tool carries credentials.
    """
    tools: list[dict[str, Any]] = []
    if mode == "investigate":
        for spec in build_specs(settings):
            if spec.url is None:
                continue
            tool: dict[str, Any] = {
                "type": "mcp_server",
                "name": spec.name,
                "url": spec.url,
            }
            if spec.auth == "google":
                tool["headers"] = {"X-Goog-User-Project": settings.google_cloud_project}
            tools.append(tool)
    tools += [{"type": "code_execution"}, {"type": "filesystem"}]
    bucket = f"gs://{settings.google_cloud_project}-sre-skills"
    return {
        "id": AGENT_IDS[mode],
        "base_agent": BASE_AGENT,
        "description": DESCRIPTIONS[mode],
        "system_instruction": system_instruction_text(system_instructions(mode)),
        "tools": tools,
        "base_environment": {
            "type": "remote",
            "sources": [
                {
                    "type": "gcs",
                    "source": f"{bucket}/{skill}",
                    "target": f"/.agent/skills/{skill}",
                }
                for skill in SKILL_NAMES
            ],
            "network": {"allowlist": []},
        },
    }


def render_definitions(settings: Settings) -> dict[str, str]:
    """File name -> file text for both agents."""
    return {
        f"{AGENT_IDS[mode]}.json": json.dumps(
            agent_definition(mode, settings), ensure_ascii=False, indent=2
        )
        + "\n"
        for mode in ("investigate", "fix")
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sre_agent.definition")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--write", nargs="?", const=DEFAULT_DIR, type=Path, metavar="DIR"
    )
    action.add_argument(
        "--check", nargs="?", const=DEFAULT_DIR, type=Path, metavar="DIR"
    )
    args = parser.parse_args(argv)
    files = render_definitions(definition_settings())
    if args.write is not None:
        args.write.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (args.write / name).write_text(text, encoding="utf-8")
            print(f"wrote {args.write / name}")
        return 0
    drift = [
        name
        for name, text in files.items()
        if not (args.check / name).is_file()
        or (args.check / name).read_text(encoding="utf-8") != text
    ]
    for name in drift:
        print(
            f"{args.check / name} differs from the generated definition",
            file=sys.stderr,
        )
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
