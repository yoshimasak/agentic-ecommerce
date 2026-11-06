import asyncio
import json
import logging
from pathlib import Path

import pytest
from google.antigravity import LocalAgentConfig
from google.antigravity.connections.connection import resolve_active_tools
from google.antigravity.hooks import policy
from google.antigravity.hooks.hooks import HookContext
from google.antigravity.proto import localharness_pb2
from google.antigravity.types import (
    BuiltinTools,
    ServiceTier,
    StopReason,
    ToolResult,
    UsageMetadata,
    VertexEndpoint,
)

from sre_agent import workspace
from sre_agent.config import load_settings
from sre_agent.evidence import EvidenceDraft, FixDraft
from sre_agent.mcp import McpCredentials, build_mcp_servers, build_specs
from sre_agent.prompts import FIX_IDENTITY_JA, SECTIONS_FIX
from sre_agent.runner import (
    FIX_BUDGET,
    INVESTIGATION_BUDGET,
    AntigravityRunner,
    RunSpec,
    ToolAudit,
    build_agent_config,
)
from sre_agent.workspace import prepare_workspace

APPROVE = policy.Decision.APPROVE
FILE_TOOLS = [
    BuiltinTools.VIEW_FILE,
    BuiltinTools.CREATE_FILE,
    BuiltinTools.EDIT_FILE,
    BuiltinTools.LIST_DIR,
    BuiltinTools.SEARCH_DIR,
    BuiltinTools.FIND_FILE,
]


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


@pytest.fixture
def ws(tmp_path):
    skill = tmp_path / "skills-src" / "gql"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: gql\ndescription: x\n---\n")
    return prepare_workspace(
        tmp_path / "work", "run-1", skills_src=tmp_path / "skills-src"
    )


def run_in_sandbox(command: str, workdir: str = "") -> str:
    """Stands in for the per-run run_in_sandbox tool."""
    return "exit=0"


def export_checkpoints(conversation_id: str, limit: int = 30) -> str:
    """Stands in for the per-run export_checkpoints tool."""
    return ""


def mcp_servers(settings):
    creds = McpCredentials(
        google_token="g-token", langfuse_basic="b", github_token="ghp-canary"
    )
    return build_mcp_servers(build_specs(settings), creds)


def investigate_spec(ws, settings, **overrides):
    values = {
        "mode": "investigate",
        "workspace": ws,
        "prompt": "調査してください",
        "mcp_servers": mcp_servers(settings),
        "tools": [run_in_sandbox, export_checkpoints],
        "response_schema": EvidenceDraft,
        "timeout_s": 1200,
        "budget": INVESTIGATION_BUDGET,
    }
    return RunSpec(**{**values, **overrides})


def config_for(spec, settings):
    return build_agent_config(spec, settings, ToolAudit(f.__name__ for f in spec.tools))


def approved(config):
    return {p.tool for p in config.policies if p.decision == APPROVE}


def test_builtin_shell_disabled_and_file_tools_only(base_env, ws):
    settings = load_settings()
    config = config_for(investigate_spec(ws, settings), settings)

    caps = config.capabilities
    assert caps.enabled_tools == [*FILE_TOOLS, BuiltinTools.FINISH]
    assert caps.disabled_tools is None
    assert resolve_active_tools(caps) == {*FILE_TOOLS, BuiltinTools.FINISH}
    assert BuiltinTools.RUN_COMMAND not in resolve_active_tools(caps)
    assert caps.enable_subagents is False
    # Nothing approves the shell, and no wildcard approves every tool.
    assert not [p for p in config.policies if p.tool in ("run_command", "*")]
    # The harness denies tools no rule matches, so finish has its own rule.
    assert "finish" in approved(config)


def test_workspace_only_policy_and_custom_tool_allowed(base_env, ws):
    settings = load_settings()
    config = config_for(investigate_spec(ws, settings), settings)

    assert config.workspaces == [str(ws.root.resolve())]
    contained = [
        p for p in config.policies if p.name == policy.WORKSPACE_ONLY_POLICY_NAME
    ]
    assert {p.tool for p in contained} == {"view_file", "create_file", "edit_file"}
    assert {t.value for t in FILE_TOOLS} | {
        "run_in_sandbox",
        "export_checkpoints",
    } <= approved(config)
    assert config.tools == [run_in_sandbox, export_checkpoints]
    # Every other rule approves; only the workspace_only markers deny.
    assert [p for p in config.policies if p.decision != APPROVE] == contained
    # The harness keeps workspace containment on: the SDK turns it off only for
    # allow_all() without workspace_only().
    proto, _ = policy._to_policy_config_proto(config.policies)
    assert proto.workspace_containment == (
        localharness_pb2.PolicyConfig.WORKSPACE_CONTAINMENT_UNSPECIFIED
    )


def test_mcp_allowlists_become_server_policies(base_env, ws):
    settings = load_settings()
    config = config_for(investigate_spec(ws, settings), settings)

    rules = approved(config)
    assert "spanner/create_session" in rules
    assert "spanner/execute_sql_readonly" in rules
    assert not [p for p in config.policies if p.tool == "spanner/execute_sql"]
    # Exactly the allowlisted tools; github has no allowlist, so its server is
    # approved as a whole (its read-only mode and token guard it).
    specs = build_specs(settings)
    expected = {
        f"{s.name}/{t}" for s in specs if s.enabled_tools for t in s.enabled_tools
    } | {"github/*"}
    assert {r for r in rules if "/" in r} == expected
    # The second guard: enabled_tools hides the rest from the model.
    servers = {s.name: s for s in config.mcp_servers}
    assert list(servers) == [s.name for s in specs]
    assert servers["spanner"].enabled_tools == [
        "create_session",
        "execute_sql_readonly",
    ]


def test_model_location_follows_mode(base_env, ws):
    cases = [
        ("global", "global", "gemini-3.8-flash"),
        ("tokyo", "asia-northeast1", "gemini-3.5-flash"),
    ]
    for mode, location, model in cases:
        base_env.setenv("MODEL_MODE", mode)
        settings = load_settings()
        config = config_for(investigate_spec(ws, settings), settings)

        assert (config.vertex, config.project, config.location, config.model) == (
            True,
            "demo-project",
            location,
            model,
        )
        text_model = config.models[0]
        assert text_model.name == model
        assert text_model.endpoint == VertexEndpoint(
            project="demo-project", location=location
        )


def test_skills_and_output_limits(base_env, ws):
    settings = load_settings()
    config = config_for(investigate_spec(ws, settings), settings)

    assert config.skills_paths == [str(ws.skills)]
    assert ws.skills.is_relative_to(ws.root)
    assert (ws.skills / "gql" / "SKILL.md").is_file()
    assert config.capabilities.mcp_max_output_bytes == 131072
    assert config.capabilities.tool_output_truncation_config.max_tokens == 20000
    assert json.loads(config.response_schema) == EvidenceDraft.model_json_schema()
    # The SDK's app data and transcripts stay outside the workspace, in the run's
    # directory that cleanup() removes.
    assert config.app_data_dir == str(ws.harness_data)
    assert not ws.harness_data.is_relative_to(ws.root)
    assert Path(config.save_dir).parent == ws.harness_data
    assert config.budget_config == INVESTIGATION_BUDGET
    assert (
        INVESTIGATION_BUDGET.max_model_calls,
        INVESTIGATION_BUDGET.max_tool_calls,
    ) == (
        140,
        250,
    )
    assert (FIX_BUDGET.max_model_calls, FIX_BUDGET.max_tool_calls) == (50, 100)


def test_fix_mode_has_no_mcp_servers(base_env, ws):
    settings = load_settings()
    spec = RunSpec(
        "fix", ws, "直してください", [], [run_in_sandbox], FixDraft, 1080, FIX_BUDGET
    )
    config = config_for(spec, settings)

    assert config.mcp_servers == []
    assert not [p for p in config.policies if "/" in p.tool]
    assert config.system_instructions.identity == FIX_IDENTITY_JA
    assert config.system_instructions.sections == SECTIONS_FIX
    assert json.loads(config.response_schema) == FixDraft.model_json_schema()
    assert config.budget_config == FIX_BUDGET
    with pytest.raises(ValueError, match="MCP"):
        RunSpec(
            "fix",
            ws,
            "直してください",
            mcp_servers(settings),
            [run_in_sandbox],
            FixDraft,
            1080,
            FIX_BUDGET,
        )


@pytest.mark.anyio
async def test_tool_audit_counts_by_server(caplog):
    caplog.set_level(logging.INFO, logger="sre_agent.runner")
    audit = ToolAudit(["run_in_sandbox", "export_checkpoints"])
    ctx = HookContext()

    await audit.run(
        ctx,
        ToolResult(
            name="list_log_entries",
            server_name="logging",
            result={"entries": [{"textPayload": "payload-canary"}]},
        ),
    )
    await audit.run(
        ctx,
        ToolResult(
            name="list_log_entries", server_name="logging", error="PERMISSION_DENIED"
        ),
    )
    await audit.run(
        ctx, ToolResult(name="run_in_sandbox", result="exit=0\npayload-canary")
    )

    assert audit.calls_by_server == {"logging": 2, "host": 1}
    assert audit.calls_ok_by_server == {"logging": 1, "host": 1}
    assert (audit.tool_calls, audit.failed_calls, audit.sandbox_calls) == (3, 1, 1)
    lines = [r for r in caplog.records if r.getMessage() == "tool_call"]
    assert [(r.server, r.tool, r.ok) for r in lines] == [
        ("logging", "list_log_entries", True),
        ("logging", "list_log_entries", False),
        ("host", "run_in_sandbox", True),
    ]
    assert "payload-canary" not in repr([vars(r) for r in caplog.records])

    # The harness's own tools are builtins.
    await audit.run(ctx, ToolResult(name=BuiltinTools.VIEW_FILE, result="text"))
    assert audit.calls_by_server == {"logging": 2, "host": 1, "builtin": 1}
    last = [r for r in caplog.records if r.getMessage() == "tool_call"][-1]
    assert (last.server, last.tool, last.ok) == ("builtin", "view_file", True)


class FakeResponse:
    """What Agent.chat() returns, reduced to the parts the runner reads."""

    def __init__(
        self, output=None, text="", stop_reason=StopReason.UNSPECIFIED, usage=None
    ):
        self._output = output
        self._text = text
        self.stop_reason = stop_reason
        self.usage_metadata = usage

    async def structured_output(self):
        return self._output

    async def text(self):
        return self._text


class FakeAgent:
    """Stands in for google.antigravity.Agent; *chat* scripts the turn."""

    def __init__(self, config, chat):
        self.config = config
        self._chat = chat
        self.prompt = None
        self.exited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        self.exited = True

    async def chat(self, prompt):
        self.prompt = prompt
        return await self._chat(self)


def factory(chat, made):
    def make(config):
        agent = FakeAgent(config, chat)
        made.append(agent)
        return agent

    return make


@pytest.mark.anyio
async def test_runner_timeout_returns_error(base_env, ws):
    settings = load_settings()
    made = []

    async def hang(agent):
        audit = agent.config.hooks[0]
        await audit.run(HookContext(), ToolResult(name="run_in_sandbox", result="ok"))
        await asyncio.sleep(60)

    runner = AntigravityRunner(settings, agent_factory=factory(hang, made))
    run = await runner.run(investigate_spec(ws, settings, timeout_s=0.2))

    assert run.error == "timeout"
    assert run.output is None
    assert run.duration_s < 10
    assert isinstance(made[0].config, LocalAgentConfig)
    # The session is closed, so the harness process is torn down.
    assert made[0].exited
    # Calls made before the timeout are still counted.
    assert (run.tool_calls, run.sandbox_calls, run.calls_by_server) == (
        1,
        1,
        {"host": 1},
    )


@pytest.mark.anyio
async def test_runner_returns_output_and_flags_budget_stops(base_env, ws):
    settings = load_settings()
    spec = investigate_spec(ws, settings)
    made = []

    async def finish(agent):
        audit = agent.config.hooks[0]
        await audit.run(
            HookContext(),
            ToolResult(name="list_log_names", server_name="logging", result={}),
        )
        usage = UsageMetadata(total_token_count=1234, service_tier=ServiceTier.STANDARD)
        return FakeResponse({"summary_ja": "要約"}, "完了", usage=usage)

    run = await AntigravityRunner(settings, agent_factory=factory(finish, made)).run(
        spec
    )
    assert made[0].prompt == spec.prompt
    assert (run.output, run.text, run.stop_reason, run.error) == (
        {"summary_ja": "要約"},
        "完了",
        "UNSPECIFIED",
        None,
    )
    # JSON-ready: the service tier comes out as its string value.
    assert run.usage == {"total_token_count": 1234, "service_tier": "standard"}
    assert type(run.usage["service_tier"]) is str
    assert (run.calls_by_server, run.calls_ok_by_server, run.failed_calls) == (
        {"logging": 1},
        {"logging": 1},
        0,
    )

    async def budget_stop(agent):
        return FakeResponse(stop_reason=StopReason.MAX_TOOL_CALLS_EXCEEDED)

    async def text_only(agent):
        return FakeResponse(text="スキーマなしの文章")

    async def harness_died(agent):
        raise RuntimeError("Failed to connect to WebSocket")

    outcomes = []
    for chat in (budget_stop, text_only, harness_died):
        runner = AntigravityRunner(settings, agent_factory=factory(chat, made))
        run = await runner.run(spec)
        outcomes.append((run.error, run.output))
    assert outcomes == [
        ("budget:MAX_TOOL_CALLS_EXCEEDED", None),
        ("no_structured_output", None),
        ("agent_error", None),
    ]
