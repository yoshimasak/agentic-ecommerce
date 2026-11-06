"""The live harness smoke test; it runs only with SRE_IT=1.

It runs the real Antigravity harness locally with NoSandbox, real Gemini and the
sre-reader token. It needs:

- ADC holding Token Creator on sre-reader, and Vertex AI access in the project;
- SKILLS_DIR: sre/skills/* plus codedoc's gql and impact skills;
- GITHUB_READ_TOKEN, and github-mcp-server on PATH (or GITHUB_MCP_COMMAND).

Langfuse is reachable only inside the VPC, so its server is left out here.
"""

import os
import shutil
from pathlib import Path

import pytest

from sre_agent import workspace
from sre_agent.config import load_settings
from sre_agent.mcp import McpCredentials, build_mcp_servers, build_specs
from sre_agent.prompts import SMOKE_PROMPT, SmokeResult
from sre_agent.runner import INVESTIGATION_BUDGET, AntigravityRunner, RunSpec
from sre_agent.sandbox import NoSandbox
from sre_agent.tokens import mint_reader_token
from sre_agent.tools import make_run_in_sandbox
from sre_agent.workspace import cleanup, prepare_workspace

pytestmark = pytest.mark.integration

# The deterministic values; non-empty environment variables override them.
LIVE_DEFAULTS = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "GITHUB_READ_TOKEN": "unset",
    "LANGFUSE_PUBLIC_KEY": "unused",
    "LANGFUSE_SECRET_KEY": "unused",
}
SERVERS = ("logging", "monitoring", "trace", "firestore", "spanner", "github")
SMOKE_TIMEOUT_S = 600


@pytest.mark.anyio
async def test_harness_reaches_each_mcp_server_and_loads_skills_it(
    tmp_path, monkeypatch
):
    skills_dir = os.environ.get("SKILLS_DIR", "")
    if not skills_dir or not Path(skills_dir, "gql").is_dir():
        pytest.fail("SKILLS_DIR must hold sre/skills/* plus the gql and impact skills")
    if not os.environ.get("GITHUB_READ_TOKEN"):
        pytest.fail("GITHUB_READ_TOKEN is not set")
    settings = load_settings(
        {**LIVE_DEFAULTS, **{k: v for k, v in os.environ.items() if v}}
    )
    if shutil.which(settings.github_mcp_command) is None:
        pytest.fail(f"{settings.github_mcp_command} not found: set GITHUB_MCP_COMMAND")
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")
    ws = prepare_workspace(tmp_path, "smoke", skills_src=Path(skills_dir))
    token = mint_reader_token(
        settings.reader_sa_email, min_valid_s=SMOKE_TIMEOUT_S + 300
    )
    creds = McpCredentials(
        google_token=token.token,
        langfuse_basic="",
        github_token=settings.github_read_token,
    )
    specs = [s for s in build_specs(settings) if s.name in SERVERS]
    spec = RunSpec(
        "smoke",
        ws,
        SMOKE_PROMPT.format(workspace=ws.root),
        build_mcp_servers(specs, creds),
        [make_run_in_sandbox(NoSandbox(), ws)],
        SmokeResult,
        SMOKE_TIMEOUT_S,
        INVESTIGATION_BUDGET,
    )

    try:
        run = await AntigravityRunner(settings).run(spec)
    finally:
        cleanup(ws)

    report = (run.error, run.calls_by_server, run.calls_ok_by_server, run.text[-2000:])
    assert run.error is None, report
    missing = [s for s in SERVERS if run.calls_ok_by_server.get(s, 0) < 1]
    assert not missing, (missing, report, run.output)
    output = SmokeResult.model_validate(run.output)
    assert {"deploy-regression", "evidence-package", "gql", "impact"} <= set(
        output.skills
    ), output
    assert "F5" in output.cookbook_f5_line, output
