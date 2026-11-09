"""SWE Agent の Gemini Enterprise Managed Agents 定義ファイル生成 CLI。"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from swe_agent.config import Settings, load_settings
from swe_agent.mcp import build_specs
from swe_agent.prompts import system_instruction_text, system_instructions

BASE_AGENT = "antigravity-preview-05-2026"
SKILL_NAMES = ("feature-design", "feature-pr", "gql", "impact")
AGENT_ID = "swe-developer"
DESCRIPTION = (
    "Cymbal Store（アパレル EC）の GitHub Issue 要件をもとに、Spanner Graph のコード知識グラフで"
    "既存構造と影響範囲を調べ、機能実装と単体テストを作成して実装 PR の下書き（SweDraft）を返す SWE エージェント。"
)
DEFAULT_DIR = Path(__file__).resolve().parents[3] / "agent-definitions"
_DEFINITION_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "GITHUB_READ_TOKEN": "unused",
}


def definition_settings() -> Settings:
    return load_settings(_DEFINITION_ENV)


def agent_definition(settings: Settings) -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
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
    bucket = f"gs://{settings.google_cloud_project}-swe-skills"
    return {
        "id": AGENT_ID,
        "base_agent": BASE_AGENT,
        "description": DESCRIPTION,
        "system_instruction": system_instruction_text(system_instructions("implement")),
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
    return {
        f"{AGENT_ID}.json": json.dumps(
            agent_definition(settings), ensure_ascii=False, indent=2
        )
        + "\n"
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m swe_agent.definition")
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
