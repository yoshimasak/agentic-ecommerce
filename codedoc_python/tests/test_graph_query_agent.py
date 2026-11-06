"""graph_query_agent: one ADK agent that reads the gql skill and queries the graph through
Google's Spanner remote MCP server with only its two read tools; its settings come from the
root .env and its instruction names the database and nothing of the schema."""
from __future__ import annotations

import asyncio
import importlib
import os
import re
from pathlib import Path

import google.auth
import google.oauth2.credentials
import pytest

from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from graph_query_agent import agent
from graph_query_agent import config as agent_config

ROOT = Path(__file__).resolve().parents[1]


class FakeServiceAccount:
    """Credentials that are not a person's: no quota project header."""

    def __init__(self, valid: bool = True):
        self.valid, self.token, self.refreshed = valid, "sa-token", 0

    def refresh(self, _request):
        self.valid, self.token, self.refreshed = True, "fresh-token", self.refreshed + 1


@pytest.fixture
def adc(monkeypatch):
    """Install ADC credentials and project; the agent's cache and project setting start empty."""
    monkeypatch.setattr(agent, "_auth", {})
    monkeypatch.setattr(agent, "PROJECT_ID", None)

    def install(credentials, project="adc-proj"):
        monkeypatch.setattr(google.auth, "default", lambda scopes=None: (credentials, project))
        return credentials
    return install


def _person(quota=None):
    return google.oauth2.credentials.Credentials(token="user-token", quota_project_id=quota)


# -- tools ---------------------------------------------------------------------

def test_the_agent_offers_the_skill_tools_and_only_the_two_read_tools():
    assert agent.root_agent.tools == [agent.skill_tools, agent.spanner_tools]
    assert agent.spanner_tools.tool_filter == ["create_session", "execute_sql_readonly"]
    assert agent.spanner_tools._connection_params.url == "https://spanner.googleapis.com/mcp"
    assert agent.spanner_tools._header_provider is agent.spanner_headers
    names = [tool.name for tool in asyncio.run(agent.skill_tools.get_tools())]
    assert names == ["load_skill", "load_skill_resource"]
    assert agent.root_agent.on_tool_error_callback is agent.tool_error


def test_the_agent_reads_the_skill_folder_coding_agents_read():
    assert agent_config.SKILL_DIR == ROOT / ".claude" / "skills" / "gql"
    assert agent.SKILL.name == "gql"
    assert {"cookbook.md", "schema.md"} <= set(agent.SKILL.resources.references)


def test_the_skill_catalog_names_only_the_offered_tools():
    class Request:
        def __init__(self):
            self.parts: list[str] = []

        def append_instructions(self, items):
            self.parts += items

    request = Request()
    asyncio.run(agent.skill_tools.process_llm_request(tool_context=None, llm_request=request))
    text = "\n".join(request.parts)
    assert "<name>\ngql\n</name>" in text and "`load_skill`" in text
    assert "run_skill_script" not in text and "list_skills" not in text


def test_a_failed_tool_call_goes_back_to_the_model():
    out = agent.tool_error(None, {}, None, ValueError("boom " * 200))
    assert out["error"].startswith("ValueError: boom") and len(out["error"]) <= 520


def test_a_stalled_model_request_fails_and_answers_are_retried():
    http = agent.root_agent.generate_content_config.http_options
    assert http.timeout == agent_config.GEMINI_TIMEOUT_MS == 60_000
    assert http.retry_options.attempts == agent.MODEL_ATTEMPTS == 4


# -- instruction -------------------------------------------------------------------

def test_instruction_names_the_database_graph_and_skill_but_no_schema(adc):
    adc(_person(), project="my-proj")
    text = agent.instruction(None)
    assert (f"`projects/my-proj/instances/{agent.SPANNER_INSTANCE}/databases/"
            f"{agent.SPANNER_DATABASE}`") in text
    assert f"`{agent.GRAPH_NAME}`" in text and "`gql`" in text
    assert [t for t in {**NODE_SPEC, **EDGE_SPEC} if re.search(rf"\b{t}\b", text)] == []


def test_instruction_is_a_provider_so_braces_survive(adc):
    # A plain-string instruction goes through ADK's {state} templating; the skill's
    # `Cls.prop{get}` must reach the model as written.
    adc(_person(), project="my-proj")
    assert callable(agent.root_agent.instruction)
    text, bypass = asyncio.run(agent.root_agent.canonical_instruction(None))
    assert bypass is True and "my-proj" in text


# -- credentials and project -----------------------------------------------------------

def test_a_persons_headers_carry_a_token_and_the_quota_project(adc):
    adc(_person(quota="quota-proj"))
    assert agent.spanner_headers(None) == {"Authorization": "Bearer user-token",
                                           "x-goog-user-project": "quota-proj"}


def test_without_a_quota_project_the_query_project_pays(adc):
    adc(_person(), project="adc-proj")
    assert agent.spanner_headers(None)["x-goog-user-project"] == "adc-proj"


def test_a_service_account_sends_no_quota_project_and_is_refreshed(adc):
    creds = adc(FakeServiceAccount(valid=False))
    assert agent.spanner_headers(None) == {"Authorization": "Bearer fresh-token"}
    assert creds.refreshed == 1
    agent.spanner_headers(None)
    assert creds.refreshed == 1            # still valid: no second refresh


def test_the_configured_project_wins(adc, monkeypatch, capsys):
    adc(_person(), project="adc-proj")
    monkeypatch.setattr(agent, "PROJECT_ID", "cfg-proj")
    assert agent.database_path().startswith("projects/cfg-proj/instances/")
    assert "[graph_query_agent] Spanner project: cfg-proj" in capsys.readouterr().err


def test_the_adc_project_is_named_as_such(adc, capsys):
    adc(_person(), project="adc-proj")
    assert agent.database_path().startswith("projects/adc-proj/")
    assert "Spanner project: adc-proj (ADC / gcloud default)" in capsys.readouterr().err


def test_no_project_fails_fast(adc, capsys):
    adc(_person(), project=None)
    with pytest.raises(RuntimeError, match="no Google Cloud project"):
        agent.database_path()
    assert "Spanner project: ADC / gcloud default (unresolved)" in capsys.readouterr().err


def test_the_agent_package_imports_nothing_from_the_pipeline():
    for name in ("agent.py", "config.py", "__init__.py"):
        source = (ROOT / "graph_query_agent" / name).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+graph_generator", source, re.MULTILINE), name


# -- settings --------------------------------------------------------------------------

@pytest.fixture
def reload_config(monkeypatch):
    import dotenv
    seen = []
    monkeypatch.setattr(dotenv, "load_dotenv", lambda path=None, **kw: seen.append(path))
    for key in ("GEMINI_MODEL", "SPANNER_INSTANCE", "SPANNER_DATABASE", "GRAPH_NAME",
                "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    yield lambda: (importlib.reload(agent_config), seen)
    monkeypatch.undo()
    importlib.reload(agent_config)


def test_config_reads_only_the_root_dotenv_and_defaults(reload_config):
    cfg, seen = reload_config()
    assert seen == [ROOT / ".env"]
    assert (cfg.MODEL, cfg.SPANNER_INSTANCE, cfg.SPANNER_DATABASE, cfg.GRAPH_NAME) == (
        "gemini-3.5-flash", "codedoc-instance", "codedoc-python", "code_graph_a")
    assert cfg.PROJECT_ID is None


@pytest.mark.parametrize("value, expected", [("my-proj", "my-proj"), ("", None), ("  ", None)])
def test_config_env_overrides(reload_config, monkeypatch, value, expected):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-x")
    monkeypatch.setenv("SPANNER_DATABASE", "other-db")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", value)
    cfg, _seen = reload_config()
    assert (cfg.MODEL, cfg.SPANNER_DATABASE, cfg.PROJECT_ID) == ("gemini-x", "other-db", expected)


def test_the_agent_defaults_match_the_pipeline_defaults():
    source = (ROOT / "graph_generator" / "config.py").read_text(encoding="utf-8")
    for key, value in (("SPANNER_INSTANCE", "codedoc-instance"),
                       ("SPANNER_DATABASE", "codedoc-python"), ("GEMINI_MODEL", "gemini-3.5-flash")):
        assert re.search(rf'_env\("{key}", "{re.escape(value)}"\)', source), key
    assert re.search(r'GRAPH_NAME_DEFAULT = "code_graph_a"', source)


@pytest.mark.parametrize("project, shown", [
    (None, "project: ADC / gcloud default (GOOGLE_CLOUD_PROJECT is not set)"),
    ("my-proj", "project: my-proj")])
def test_settings_line_names_the_project_or_the_adc_default(monkeypatch, project, shown):
    monkeypatch.setattr(agent, "PROJECT_ID", project)
    line = agent._settings_line()
    assert line.startswith("[graph_query_agent] graph ") and line.endswith(shown)


def test_no_nested_dotenv_in_the_agent_package():
    assert not (ROOT / "graph_query_agent" / ".env").exists()


def test_adk_run_finds_the_root_dotenv(tmp_path, monkeypatch):
    # `adk run graph_query_agent` walks up from the agent directory and loads the
    # first .env, which is the root one here.
    from google.adk.cli.utils.envs import load_dotenv_for_agent
    (tmp_path / "graph_query_agent").mkdir()
    (tmp_path / ".env").write_text("CODEDOC_C1_PROBE=root\n", encoding="utf-8")
    monkeypatch.setenv("CODEDOC_C1_PROBE", "x")
    monkeypatch.delenv("CODEDOC_C1_PROBE")
    load_dotenv_for_agent("graph_query_agent", str(tmp_path))
    assert os.environ["CODEDOC_C1_PROBE"] == "root"


# -- the read tools' declared schemas ---------------------------------------------------

RECURSIVE_SCHEMA = {
    "type": "object",
    "properties": {"session": {"type": "string"}, "sql": {"type": "string"},
                   "parameters": {"type": "array", "items": {"$ref": "#/$defs/Parameter"}}},
    "$defs": {
        "Parameter": {"type": "object", "properties": {"value": {"$ref": "#/$defs/Value"}}},
        "Value": {"type": "object",
                  "properties": {"listValue": {"type": "array", "items": {"$ref": "#/$defs/Value"}}}},
    },
}


def _mcp_tools(names):
    from google.adk.tools.mcp_tool.mcp_tool import McpTool
    from mcp import types as mcp_types
    return [McpTool(mcp_tool=mcp_types.Tool(name=n, inputSchema=RECURSIVE_SCHEMA),
                    mcp_session_manager=agent.spanner_tools._mcp_session_manager) for n in names]


def test_adk_cannot_declare_the_servers_recursive_schema():
    # Why READ_TOOL_SCHEMAS exists: the server's own schema never converts in ADK 1.29.
    with pytest.raises(RecursionError):
        _mcp_tools(["execute_sql_readonly"])[0]._get_declaration()


def test_the_read_tools_declare_plain_string_parameters(monkeypatch):
    from google.adk.tools.mcp_tool import McpToolset

    async def listed(self, readonly_context=None):
        return _mcp_tools(["create_session", "execute_sql_readonly"])

    monkeypatch.setattr(McpToolset, "get_tools", listed)
    tools = asyncio.run(agent.spanner_tools.get_tools())
    assert set(agent.READ_TOOL_SCHEMAS) == set(agent.READ_TOOLS)
    declared = {t.name: t._get_declaration().parameters for t in tools}
    assert declared["create_session"].required == ["database"]
    query = declared["execute_sql_readonly"]
    assert query.required == ["session", "sql"]
    item = query.properties["parameters"].items
    assert item.required == ["name", "type", "value"]
    assert item.properties["value"].type.value == "STRING"
    assert [t.raw_mcp_tool.name for t in tools] == ["create_session", "execute_sql_readonly"]
