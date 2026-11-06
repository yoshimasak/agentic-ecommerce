"""The MCP servers a run may use, their credentials and their SDK configuration."""

import base64
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

from google.antigravity.types import McpStdioServer, McpStreamableHttpServer

from sre_agent.config import Settings

logger = logging.getLogger(__name__)

# Read tools of Datadog's core and alerting toolsets; enabled_tools hides the rest.
DATADOG_TOOLS = (
    "search_datadog_monitors",
    "monitor_groups_search",
    "search_datadog_slos",
    "get_datadog_metric",
    "get_datadog_metric_context",
    "search_datadog_metrics",
    "search_datadog_events",
)
# The write tools of those two toolsets, removed server-side by omit_tools.
DATADOG_OMIT_TOOLS = (
    "create_datadog_notebook",
    "edit_datadog_notebook",
    "delete_datadog_notebook",
    "recover_datadog_notebook",
    "upsert_datadog_dashboard",
    "create_datadog_monitor",
    "update_datadog_monitor",
)
# Servers a run can do without: each run probes them first and drops a silent one.
OPTIONAL_SERVERS = frozenset({"datadog"})


@dataclass(frozen=True)
class McpServerSpec:
    """One MCP server. Exactly one of *url* (Streamable HTTP) and *command* (stdio)
    is set; only ``github`` runs over stdio. *enabled_tools* None enables every tool."""

    name: str
    url: str | None
    auth: Literal["google", "langfuse", "github", "datadog"]
    enabled_tools: tuple[str, ...] | None
    command: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if (self.url is None) == (self.command is None):
            raise ValueError(
                f"MCP server {self.name}: set exactly one of url and command"
            )
        if (self.command is not None) != (self.auth == "github"):
            raise ValueError(f"MCP server {self.name}: only github runs over stdio")


@dataclass(frozen=True)
class McpCredentials:
    """Secrets for the servers; repr() never shows them."""

    google_token: str = field(repr=False)
    langfuse_basic: str = field(repr=False)
    github_token: str = field(repr=False)
    datadog_api_key: str = field(default="", repr=False)
    datadog_app_key: str = field(default="", repr=False)


def mcp_credentials(
    settings: Settings, google_token: str, *, github_token: str | None = None
) -> McpCredentials:
    """Every server's credentials: *google_token* (the run's reader token) plus
    the secrets in *settings*."""
    return McpCredentials(
        google_token=google_token,
        langfuse_basic=langfuse_basic(
            settings.langfuse_public_key, settings.langfuse_secret_key
        ),
        github_token=github_token or settings.github_read_token,
        datadog_api_key=settings.datadog_api_key,
        datadog_app_key=settings.datadog_app_key,
    )


def datadog_mcp_url(site: str) -> str:
    """Datadog's remote MCP endpoint for *site*, with the core and alerting
    toolsets and their write tools omitted."""
    return (
        f"https://mcp.{site}/v1/mcp?toolsets=core,alerting"
        f"&omit_tools={','.join(DATADOG_OMIT_TOOLS)}"
    )


def build_specs(settings: Settings) -> tuple[McpServerSpec, ...]:
    """The MCP server table, in table order; langfuse only when
    settings.langfuse_enabled, datadog last and only when settings.datadog_enabled."""
    specs = (
        McpServerSpec(
            name="logging",
            url="https://logging.googleapis.com/mcp",
            auth="google",
            enabled_tools=("list_log_entries", "list_log_names"),
        ),
        McpServerSpec(
            name="monitoring",
            url="https://monitoring.googleapis.com/mcp",
            auth="google",
            enabled_tools=(
                "list_timeseries",
                "query_range",
                "get_alert_policy",
                "list_alert_policies",
                "get_alert",
                "list_alerts",
                "list_metric_descriptors",
            ),
        ),
        McpServerSpec(
            name="trace",
            url="https://cloudtrace.googleapis.com/mcp",
            auth="google",
            enabled_tools=("list_traces", "get_trace"),
        ),
        McpServerSpec(
            name="firestore",
            url="https://firestore.googleapis.com/mcp",
            auth="google",
            enabled_tools=("get_document", "list_documents", "list_collections"),
        ),
        McpServerSpec(
            name="spanner",
            url="https://spanner.googleapis.com/mcp",
            auth="google",
            enabled_tools=("create_session", "execute_sql_readonly"),
        ),
        # Read-only by the --read-only flag and by the read-only token.
        McpServerSpec(
            name="github",
            url=None,
            auth="github",
            enabled_tools=None,
            command=(
                settings.github_mcp_command,
                "stdio",
                "--read-only",
                "--toolsets",
                "repos,issues,pull_requests",
            ),
        ),
    )
    if settings.langfuse_enabled:
        # Langfuse は任意（旧 SAKURA 版の AI トレース用）。キーがあるときだけ github の前に挟む。
        specs = specs[:-1] + (
            McpServerSpec(
                name="langfuse",
                url=f"{settings.langfuse_base_url}/api/public/mcp",
                auth="langfuse",
                enabled_tools=(
                    "getPrompt",
                    "listPrompts",
                    "listObservations",
                    "getObservation",
                    "listScores",
                    "queryMetrics",
                    "getHealth",
                ),
            ),
        ) + specs[-1:]
    if settings.datadog_enabled:
        specs += (
            McpServerSpec(
                name="datadog",
                url=datadog_mcp_url(settings.datadog_site),
                auth="datadog",
                enabled_tools=DATADOG_TOOLS,
            ),
        )
    return specs


def langfuse_basic(public_key: str, secret_key: str) -> str:
    """The Basic credential for Langfuse: base64("<pk>:<sk>")."""
    return base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()


def server_headers(spec: McpServerSpec, creds: McpCredentials) -> dict[str, str]:
    """HTTP headers for *spec*. Google servers get no x-goog-user-project: a
    service account bills its own project. stdio servers get none."""
    if spec.auth == "google":
        return {"Authorization": f"Bearer {creds.google_token}"}
    if spec.auth == "langfuse":
        return {"Authorization": f"Basic {creds.langfuse_basic}"}
    if spec.auth == "datadog":
        return {
            "DD_API_KEY": creds.datadog_api_key,
            "DD_APPLICATION_KEY": creds.datadog_app_key,
        }
    return {}


async def usable_specs(
    specs: Iterable[McpServerSpec],
    creds: McpCredentials,
    *,
    lister: Callable[..., Awaitable[Iterable[str]]],
    optional: frozenset[str] = OPTIONAL_SERVERS,
    timeout_s: float = 5.0,
) -> tuple[McpServerSpec, ...]:
    """*specs* without the optional servers that do not answer.

    Specs outside *optional* pass through unprobed. An optional spec stays only
    when ``await lister(spec, creds, timeout_s=timeout_s)`` (the selfcheck's
    list_server_tools) lists every tool in its enabled_tools. Otherwise it is
    dropped and ``mcp_server_skipped`` is logged with the reason, never the
    headers.
    """
    kept = []
    for spec in specs:
        if spec.name not in optional:
            kept.append(spec)
            continue
        try:
            tools = set(await lister(spec, creds, timeout_s=timeout_s))
        except Exception as exc:  # noqa: BLE001 - any failure drops the server
            reason = f"error:{type(_leaf(exc)).__name__}"
        else:
            missing = sorted(set(spec.enabled_tools or ()) - tools)
            if not missing:
                kept.append(spec)
                continue
            reason = f"missing_tools:{','.join(missing)}"
        logger.warning(
            "mcp_server_skipped", extra={"server": spec.name, "reason": reason}
        )
    return tuple(kept)


def _leaf(exc: BaseException) -> BaseException:
    """The one error inside nested single-error groups; anyio task groups wrap
    transport failures."""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


def build_mcp_servers(
    specs: Iterable[McpServerSpec], creds: McpCredentials
) -> list[McpStreamableHttpServer | McpStdioServer]:
    """SDK server configs for *specs*.

    The SDK models show their headers and env, credentials included, in repr():
    never log the returned list.
    """
    servers: list[McpStreamableHttpServer | McpStdioServer] = []
    for spec in specs:
        enabled = list(spec.enabled_tools) if spec.enabled_tools is not None else None
        if spec.url is not None:
            servers.append(
                McpStreamableHttpServer(
                    name=spec.name,
                    url=spec.url,
                    headers=server_headers(spec, creds),
                    timeout=30.0,
                    sse_read_timeout=300.0,
                    enabled_tools=enabled,
                )
            )
        else:
            servers.append(
                McpStdioServer(
                    name=spec.name,
                    command=spec.command[0],
                    args=list(spec.command[1:]),
                    env={"GITHUB_PERSONAL_ACCESS_TOKEN": creds.github_token},
                    enabled_tools=enabled,
                )
            )
    return servers
