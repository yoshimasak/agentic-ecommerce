"""Runs the SRE Agent on the Antigravity SDK's local harness.

The harness gets the file tools and ``finish`` only: its shell (``run_command``)
is not enabled, so ``run_in_sandbox`` is the model's only way to run a command.
File tools stay inside the run's workspace, and MCP tools are approved by
allowlist.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from google.antigravity import Agent, LocalAgentConfig
from google.antigravity.hooks import policy
from google.antigravity.hooks.hooks import HookContext, PostToolCallHook
from google.antigravity.types import (
    BudgetConfig,
    BuiltinTools,
    CapabilitiesConfig,
    McpStdioServer,
    McpStreamableHttpServer,
    StopReason,
    ToolOutputTruncationConfig,
    ToolResult,
)
from pydantic import BaseModel

from sre_agent.config import Settings
from sre_agent.prompts import system_instructions
from sre_agent.workspace import Workspace

logger = logging.getLogger(__name__)

SANDBOX_TOOL = "run_in_sandbox"
FILE_TOOLS = (
    BuiltinTools.VIEW_FILE,
    BuiltinTools.CREATE_FILE,
    BuiltinTools.EDIT_FILE,
    BuiltinTools.LIST_DIR,
    BuiltinTools.SEARCH_DIR,
    BuiltinTools.FIND_FILE,
)
# The SDK's default (4096 bytes) would spill MCP outputs to files outside the
# workspace, where the file tools cannot read them.
MCP_MAX_OUTPUT_BYTES = 131072
TOOL_OUTPUT_MAX_TOKENS = 20000
INVESTIGATION_BUDGET = BudgetConfig(max_model_calls=140, max_tool_calls=250)
FIX_BUDGET = BudgetConfig(max_model_calls=50, max_tool_calls=100)
LOGGED_ERROR_CHARS = 300


@dataclass(frozen=True)
class RunSpec:
    """One agent run. The MCP server configs hold credentials, so repr() leaves
    them out."""

    mode: Literal["investigate", "fix", "smoke"]
    workspace: Workspace
    prompt: str
    mcp_servers: Sequence[McpStreamableHttpServer | McpStdioServer] = field(repr=False)
    tools: Sequence[Callable[..., Any]]
    response_schema: type[BaseModel]
    timeout_s: float
    budget: BudgetConfig

    def __post_init__(self) -> None:
        if self.mode == "fix" and self.mcp_servers:
            raise ValueError("a fix run gets no MCP servers")


@dataclass(frozen=True)
class AgentRun:
    """What a run produced.

    ``error`` is None, ``timeout``, ``budget:<stop reason>``, ``agent_error`` or
    ``no_structured_output``. ``usage`` is the turn's token usage as a dict.
    """

    output: dict[str, Any] | None
    text: str
    stop_reason: str
    usage: dict[str, Any] | None
    tool_calls: int
    sandbox_calls: int
    calls_by_server: dict[str, int]
    failed_calls: int
    duration_s: float
    error: str | None
    calls_ok_by_server: dict[str, int] = field(default_factory=dict)


class ToolAudit(PostToolCallHook):
    """Counts a run's tool calls by server: the MCP server's name, ``host`` for the
    custom tools named *custom_tools*, ``builtin`` for the harness's own tools.

    Logs one ``tool_call`` line per call with its server, tool and outcome; never
    the call's arguments or output.
    """

    def __init__(self, custom_tools: Iterable[str]) -> None:
        self._custom = frozenset(custom_tools)
        self.calls_by_server: dict[str, int] = {}
        self.calls_ok_by_server: dict[str, int] = {}
        self.failed_calls = 0
        self.sandbox_calls = 0

    @property
    def tool_calls(self) -> int:
        return sum(self.calls_by_server.values())

    async def run(self, context: HookContext, data: ToolResult) -> None:
        tool = str(data.name)
        if data.server_name:
            server = data.server_name
        elif tool in self._custom:
            server = "host"
        else:
            server = "builtin"
        ok = data.error is None
        self.calls_by_server[server] = self.calls_by_server.get(server, 0) + 1
        if ok:
            self.calls_ok_by_server[server] = self.calls_ok_by_server.get(server, 0) + 1
        else:
            self.failed_calls += 1
        if server == "host" and tool == SANDBOX_TOOL:
            self.sandbox_calls += 1
        fields: dict[str, Any] = {"server": server, "tool": tool, "ok": ok}
        if not ok:
            # The error text says why the call failed; it is not the tool's output.
            fields["error"] = data.error[:LOGGED_ERROR_CHARS]
        logger.info("tool_call", extra=fields)


def build_agent_config(
    spec: RunSpec, settings: Settings, audit: ToolAudit
) -> LocalAgentConfig:
    """The harness configuration for *spec*.

    The harness denies every tool no policy matches (fail-closed), so ``finish``
    needs its own rule like the others; without one, no run returns its output.
    """
    ws = spec.workspace
    policies = [
        *policy.workspace_only([ws.root]),
        *[policy.allow(t.value) for t in FILE_TOOLS],
        policy.allow(BuiltinTools.FINISH.value),
        *[policy.allow(f.__name__) for f in spec.tools],
    ]
    for server in spec.mcp_servers:
        if server.enabled_tools is None:
            policies += policy.allow(server)
        else:
            policies += policy.allow(server, server.enabled_tools)
    return LocalAgentConfig(
        vertex=True,
        project=settings.google_cloud_project,
        location=settings.model_location,
        model=settings.model_name,
        system_instructions=system_instructions(spec.mode),
        workspaces=[str(ws.root)],
        tools=list(spec.tools),
        capabilities=CapabilitiesConfig(
            enabled_tools=[*FILE_TOOLS, BuiltinTools.FINISH],
            enable_subagents=False,
            mcp_max_output_bytes=MCP_MAX_OUTPUT_BYTES,
            tool_output_truncation_config=ToolOutputTruncationConfig(
                max_tokens=TOOL_OUTPUT_MAX_TOKENS
            ),
        ),
        policies=policies,
        mcp_servers=list(spec.mcp_servers),
        skills_paths=[str(ws.skills)],
        app_data_dir=str(ws.harness_data),
        # Without it the SDK keeps each run's transcript in a fresh /tmp directory
        # that nothing removes; here cleanup() removes it with the run.
        save_dir=str(ws.harness_data / "transcripts"),
        response_schema=spec.response_schema,
        budget_config=spec.budget,
        hooks=[audit],
    )


class AgentRunner(Protocol):
    async def run(self, spec: RunSpec) -> AgentRun: ...


class AntigravityRunner:
    """Runs a spec in one harness session: one ``chat`` turn, bounded by the spec's
    timeout."""

    def __init__(
        self,
        settings: Settings,
        agent_factory: Callable[[LocalAgentConfig], Any] = Agent,
    ) -> None:
        self._settings = settings
        self._agent_factory = agent_factory

    async def run(self, spec: RunSpec) -> AgentRun:
        audit = ToolAudit(f.__name__ for f in spec.tools)
        config = build_agent_config(spec, self._settings, audit)
        Path(config.save_dir).mkdir(parents=True, exist_ok=True)
        turn: dict[str, Any] = {}
        error = None
        started = time.monotonic()

        async def converse() -> None:
            async with self._agent_factory(config) as agent:
                response = await agent.chat(spec.prompt)
                turn["output"] = await response.structured_output()
                turn["text"] = await response.text()
                turn["stop_reason"] = response.stop_reason
                turn["usage"] = response.usage_metadata

        try:
            await asyncio.wait_for(converse(), timeout=spec.timeout_s)
        except Exception as exc:  # noqa: BLE001 - every SDK failure fails the run
            if isinstance(exc, TimeoutError) and (
                time.monotonic() - started >= spec.timeout_s
            ):
                error = "timeout"
            else:
                logger.warning(
                    "agent_run_failed",
                    extra={
                        "mode": spec.mode,
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:LOGGED_ERROR_CHARS],
                    },
                )
                error = "agent_error"
        duration_s = time.monotonic() - started

        reason = turn.get("stop_reason") or StopReason.UNSPECIFIED
        stop_reason = reason.value if isinstance(reason, StopReason) else str(reason)
        output = turn.get("output")
        if not isinstance(output, dict):
            output = None
        if error is None and stop_reason != StopReason.UNSPECIFIED.value:
            error = f"budget:{stop_reason}"
        elif error is None and output is None:
            error = "no_structured_output"
        usage = turn.get("usage")
        run = AgentRun(
            output=output,
            text=turn.get("text", ""),
            stop_reason=stop_reason,
            usage=(
                usage.model_dump(mode="json", exclude_none=True)
                if usage is not None
                else None
            ),
            tool_calls=audit.tool_calls,
            sandbox_calls=audit.sandbox_calls,
            calls_by_server=dict(audit.calls_by_server),
            failed_calls=audit.failed_calls,
            duration_s=round(duration_s, 3),
            error=error,
            calls_ok_by_server=dict(audit.calls_ok_by_server),
        )
        logger.info(
            "agent_run_complete",
            extra={
                "mode": spec.mode,
                "duration_s": run.duration_s,
                "tool_calls": run.tool_calls,
                "sandbox_calls": run.sandbox_calls,
                "calls_by_server": run.calls_by_server,
                "failed_calls": run.failed_calls,
                "stop_reason": run.stop_reason,
                "error": run.error,
            },
        )
        return run
