"""Graph Query Agent.

One ADK agent answers questions about an indexed codebase from the Spanner code
graph. It reads the gql skill (.claude/skills/gql/, the folder coding agents
read) through ADK's SkillToolset, and queries Spanner through Google's Spanner
remote MCP server with only its two read tools. Its own instruction names the
database and the graph and nothing of the schema: a schema change regenerates
the skill (`python -m graph_generator skill`) and reaches this agent with it.

    adk run graph_query_agent        (from codedoc_python/)
"""
from __future__ import annotations

import sys
import threading

import google.auth
import google.auth.transport.requests
import google.oauth2.credentials
from google.adk.agents import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.skills import load_skill_from_dir
from google.adk.skills.prompt import format_skills_as_xml
from google.adk.tools import skill_toolset
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams
from google.genai import types

# All env-derived settings come from config.py (which loads the root .env).
from .config import (GEMINI_TIMEOUT_MS, GRAPH_NAME, MODEL, PROJECT_ID, SKILL_DIR,
                     SPANNER_DATABASE, SPANNER_INSTANCE, SPANNER_MCP_URL)

READ_TOOLS = ["create_session", "execute_sql_readonly"]
# ADK 1.29's SkillToolset takes no tool filter and its injected text names
# run_skill_script; _ReadSkillTools offers and names only these two. The skill
# catalog goes into every request, so list_skills adds nothing.
SKILL_TOOLS = ("load_skill", "load_skill_resource")
SKILL_INSTRUCTION = (
    "The skill listed below holds the instructions for this task. Before your first query, "
    "call `load_skill` with its name and follow it; read the files it names with "
    "`load_skill_resource`.")
MODEL_ATTEMPTS = 4
_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

# What the model is told the two read tools take. ADK 1.29 inlines every $ref of
# an MCP tool's input schema, and execute_sql_readonly's schema is recursive (a
# typed value holds values, a type holds types), so the default conversion never
# ends. The model gets the parts the gql skill uses, every value a string; the
# call still goes to the server unchanged.
_STRING = {"type": "string"}
READ_TOOL_SCHEMAS: dict[str, dict] = {
    "create_session": {
        "type": "object",
        "properties": {"database": {
            "type": "string",
            "description": "projects/<project>/instances/<instance>/databases/<database>"}},
        "required": ["database"],
    },
    "execute_sql_readonly": {
        "type": "object",
        "properties": {
            "session": {"type": "string",
                        "description": "The session name that create_session returned"},
            "sql": {"type": "string", "description": "One GQL or SQL query"},
            "parameters": {
                "type": "array",
                "description": "One entry per @name in the query",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": _STRING,
                        "type": {"type": "object", "properties": {"code": _STRING},
                                 "required": ["code"]},
                        "value": _STRING,
                    },
                    "required": ["name", "type", "value"],
                },
            },
        },
        "required": ["session", "sql"],
    },
}

INSTRUCTION = """\
あなたは、Python のコードベースのグラフ(Spanner Graph)に GQL で問い合わせて、コードの構造についての質問に答えるエージェントです。
- 最初の問い合わせの前に load_skill でスキル `{skill}` を読み、その手順と規則に従ってください。表、カラム、値は references/schema.md に、クエリ例は references/cookbook.md にあり、load_skill_resource で要る分だけ読めます。references のファイル名は、スキルの本文に書かれた名前だけを使ってください。
- データベースは `{database}`、グラフは `{graph}` です。create_session でこのデータベースのセッションを作り、返った name で execute_sql_readonly を呼んでください。値はクエリに埋め込まず、すべてパラメータで渡してください。
- 答えは日本語で書き、根拠のパスと行(path:line)と、つながりの確かさ(確定か候補か)を添えてください。グラフに無いことは「記録が無い」と書き、推測で補わないでください。
"""


def _settings_line() -> str:
    project = PROJECT_ID or "ADC / gcloud default (GOOGLE_CLOUD_PROJECT is not set)"
    return (f"[graph_query_agent] graph {GRAPH_NAME} on Spanner "
            f"{SPANNER_INSTANCE}/{SPANNER_DATABASE}, project: {project}")


# Printed to stderr when the agent starts (adk run, webapp).
print(_settings_line(), file=sys.stderr)

_auth_lock = threading.Lock()
_auth: dict = {}


def _credentials():
    """Application Default Credentials, refreshed when expired, and the project
    to query and bill: the setting, else the ADC / gcloud default."""
    with _auth_lock:
        if "credentials" not in _auth:
            credentials, adc_project = google.auth.default(scopes=_SCOPES)
            project = PROJECT_ID or adc_project
            if not project:
                shown = "ADC / gcloud default (unresolved)"
            elif PROJECT_ID:
                shown = project
            else:
                shown = f"{project} (ADC / gcloud default)"
            print(f"[graph_query_agent] Spanner project: {shown}", file=sys.stderr)
            _auth.update(credentials=credentials, project=project)
        credentials = _auth["credentials"]
        if not credentials.valid:
            credentials.refresh(google.auth.transport.requests.Request())
        return credentials, _auth["project"]


def spanner_headers(_context: ReadonlyContext | None = None) -> dict[str, str]:
    """McpToolset's header provider: a fresh OAuth token (tokens last an hour)
    and, for a person's credentials, the project that pays for the API quota.
    A service account bills its own project and sends no such header."""
    credentials, project = _credentials()
    headers = {"Authorization": f"Bearer {credentials.token}"}
    if isinstance(credentials, google.oauth2.credentials.Credentials):
        quota_project = getattr(credentials, "quota_project_id", None) or project
        if quota_project:
            headers["x-goog-user-project"] = quota_project
    return headers


def database_path() -> str:
    _, project = _credentials()
    if not project:
        raise RuntimeError("no Google Cloud project: set GOOGLE_CLOUD_PROJECT or the "
                           "ADC / gcloud default project")
    return f"projects/{project}/instances/{SPANNER_INSTANCE}/databases/{SPANNER_DATABASE}"


def instruction(_context: ReadonlyContext) -> str:
    # An InstructionProvider: ADK neither substitutes {state} placeholders in
    # it nor reads it before the first turn, when credentials are needed.
    return INSTRUCTION.format(skill=SKILL.name, database=database_path(), graph=GRAPH_NAME)


class _ReadSkillTools(skill_toolset.SkillToolset):
    """SkillToolset that offers, and names to the model, only SKILL_TOOLS."""

    async def get_tools(self, readonly_context: ReadonlyContext | None = None):
        tools = await super().get_tools(readonly_context)
        return [tool for tool in tools if tool.name in SKILL_TOOLS]

    async def process_llm_request(self, *, tool_context, llm_request) -> None:
        llm_request.append_instructions(
            [SKILL_INSTRUCTION, format_skills_as_xml(self._list_skills())])


class _ReadSpannerTools(McpToolset):
    """McpToolset whose read tools declare READ_TOOL_SCHEMAS to the model."""

    async def get_tools(self, readonly_context: ReadonlyContext | None = None):
        tools = await super().get_tools(readonly_context)
        for tool in tools:
            schema = READ_TOOL_SCHEMAS.get(tool.name)
            if schema is not None:
                tool._mcp_tool = tool._mcp_tool.model_copy(update={"inputSchema": schema})
        return tools


def tool_error(tool, args, tool_context, error: Exception) -> dict:
    """Hand a failed tool call (an unknown tool name, a lost MCP connection) back to
    the model as a result; ADK 1.29 would otherwise end the turn with the error."""
    return {"error": f"{type(error).__name__}: {str(error)[:500]}"}


SKILL = load_skill_from_dir(SKILL_DIR)

skill_tools = _ReadSkillTools(skills=[SKILL])

spanner_tools = _ReadSpannerTools(
    connection_params=StreamableHTTPConnectionParams(url=SPANNER_MCP_URL, timeout=60.0),
    tool_filter=READ_TOOLS,
    header_provider=spanner_headers,
)

root_agent = Agent(
    name="graph_query_agent",
    model=MODEL,
    description="Python コードのグラフ(Spanner Graph)に GQL で問い合わせて、構造の質問に答えるエージェント",
    instruction=instruction,
    tools=[skill_tools, spanner_tools],
    on_tool_error_callback=tool_error,
    generate_content_config=types.GenerateContentConfig(http_options=types.HttpOptions(
        timeout=GEMINI_TIMEOUT_MS,
        retry_options=types.HttpRetryOptions(attempts=MODEL_ATTEMPTS, initial_delay=1.0,
                                             max_delay=8.0))),
)
