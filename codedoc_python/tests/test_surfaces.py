"""Surfaces: the webapp, its image and the agent-access files are present, the custom MCP
server is gone, and the webapp closes the agent's MCP sessions when it stops."""

import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("rel", [
    "webapp/main.py", "webapp/Dockerfile", "webapp/requirements.txt",
    "webapp/frontend/package.json", "Dockerfile", ".dockerignore", ".gcloudignore",
    "sample_prompt.txt", ".mcp.json", ".claude/settings.json", ".agents/mcp_config.json",
    ".env.example", "scripts/cookbook_live.py", "scripts/agent_ask.py",
])
def test_surface_file_present(rel):
    assert os.path.isfile(os.path.join(ROOT, rel))


def test_the_custom_mcp_server_is_gone():
    # Agents use Google's Spanner remote MCP server (see .claude/skills/gql/).
    assert not os.path.exists(os.path.join(ROOT, "mcp_server"))
    assert not os.path.exists(os.path.join(ROOT, ".claude", "skills", "codedoc-query"))


def test_no_agent_state_or_nested_env_copied():
    assert not os.path.exists(os.path.join(ROOT, "graph_query_agent", ".adk"))
    assert not os.path.exists(os.path.join(ROOT, "graph_query_agent", ".env"))


def test_the_webapp_closes_the_agent_runner_on_shutdown(monkeypatch):
    from fastapi.testclient import TestClient

    from webapp import main

    closed = []

    async def fake_close():
        closed.append(True)

    monkeypatch.setattr(main.runner, "close", fake_close)
    with TestClient(main.app):
        assert closed == []
    assert closed == [True]
