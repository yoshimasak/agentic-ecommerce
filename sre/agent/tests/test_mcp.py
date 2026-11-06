from datetime import UTC, datetime

import pytest
from google.antigravity.types import McpStdioServer, McpStreamableHttpServer

from sre_agent.config import load_settings
from sre_agent.mcp import (
    McpCredentials,
    McpServerSpec,
    build_mcp_servers,
    build_specs,
    langfuse_basic,
    server_headers,
)
from sre_agent.tokens import ReaderToken


def test_server_table_names_urls_and_allowlists(base_env):
    settings = load_settings()
    specs = {s.name: s for s in build_specs(settings)}

    assert [s.name for s in build_specs(settings)] == [
        "logging",
        "monitoring",
        "trace",
        "firestore",
        "spanner",
        "langfuse",
        "github",
    ]
    assert specs["spanner"].enabled_tools == ("create_session", "execute_sql_readonly")
    assert specs["firestore"].enabled_tools == (
        "get_document",
        "list_documents",
        "list_collections",
    )
    assert specs["logging"].enabled_tools == ("list_log_entries", "list_log_names")
    github = specs["github"]
    assert (github.enabled_tools, github.url, github.auth) == (None, None, "github")
    assert github.command == (
        settings.github_mcp_command,
        "stdio",
        "--read-only",
        "--toolsets",
        "repos,issues,pull_requests",
    )
    assert specs["langfuse"].url == "http://10.10.1.10:3000/api/public/mcp"
    assert specs["logging"].url == "https://logging.googleapis.com/mcp"

    # Langfuse は任意: キーが無ければサーバー一覧に入らない。
    base_env.delenv("LANGFUSE_PUBLIC_KEY")
    base_env.delenv("LANGFUSE_SECRET_KEY")
    without = load_settings()
    assert not without.langfuse_enabled
    assert "langfuse" not in [s.name for s in build_specs(without)]


def test_headers_per_auth_kind(base_env):
    specs = {s.name: s for s in build_specs(load_settings())}
    basic = langfuse_basic("pk-lf-1", "sk-lf-2")
    assert basic == "cGstbGYtMTpzay1sZi0y"
    creds = McpCredentials(
        google_token="g", langfuse_basic=basic, github_token="ghp-canary"
    )

    assert server_headers(specs["logging"], creds) == {"Authorization": "Bearer g"}
    assert server_headers(specs["langfuse"], creds) == {
        "Authorization": f"Basic {basic}"
    }
    assert server_headers(specs["github"], creds) == {}

    servers = {s.name: s for s in build_mcp_servers(tuple(specs.values()), creds)}
    holding_token = [
        n for n, s in servers.items() if "ghp-canary" in s.model_dump_json()
    ]
    assert holding_token == ["github"]
    assert servers["github"].env == {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp-canary"}
    assert "ghp-canary" not in repr(list(specs.values()))


def test_build_mcp_servers_sets_enabled_tools_and_timeouts(base_env):
    specs = build_specs(load_settings())
    creds = McpCredentials(google_token="g", langfuse_basic="b", github_token="t")

    servers = build_mcp_servers(specs, creds)

    assert [s.name for s in servers] == [s.name for s in specs]
    for spec, server in zip(specs, servers):
        if spec.url is not None:
            assert isinstance(server, McpStreamableHttpServer)
            assert (server.url, server.timeout, server.sse_read_timeout) == (
                spec.url,
                30.0,
                300.0,
            )
            assert server.enabled_tools == list(spec.enabled_tools)
            assert server.headers == server_headers(spec, creds)
        else:
            assert isinstance(server, McpStdioServer)
            assert (server.command, server.args) == (
                spec.command[0],
                list(spec.command[1:]),
            )
            assert server.env == {"GITHUB_PERSONAL_ACCESS_TOKEN": "t"}
            assert server.enabled_tools is None

    # An empty allowlist enables nothing; only None enables everything.
    closed = McpServerSpec(
        name="logging", url="https://x.test/mcp", auth="google", enabled_tools=()
    )
    assert build_mcp_servers((closed,), creds)[0].enabled_tools == []


def test_spec_needs_exactly_one_transport():
    with pytest.raises(ValueError, match="exactly one"):
        McpServerSpec(name="x", url=None, auth="google", enabled_tools=None)
    with pytest.raises(ValueError, match="exactly one"):
        McpServerSpec(
            name="github",
            url="https://x.test",
            auth="github",
            enabled_tools=None,
            command=("g",),
        )
    with pytest.raises(ValueError, match="only github"):
        McpServerSpec(
            name="x", url=None, auth="google", enabled_tools=None, command=("x",)
        )
    with pytest.raises(ValueError, match="only github"):
        McpServerSpec(
            name="github", url="https://x.test", auth="github", enabled_tools=None
        )


def test_secrets_stay_out_of_repr(base_env):
    settings = load_settings()
    creds = McpCredentials(
        google_token="google-token-canary",
        langfuse_basic=langfuse_basic(
            settings.langfuse_public_key, settings.langfuse_secret_key
        ),
        github_token=settings.github_read_token,
    )
    token = ReaderToken(token="reader-token-canary", expiry=datetime.now(UTC))

    text = repr(settings) + repr(creds) + repr(token)

    for secret in (
        settings.github_read_token,
        settings.langfuse_secret_key,
        creds.langfuse_basic,
        creds.google_token,
        token.token,
    ):
        assert secret not in text
    assert settings.reader_sa_email in repr(settings)
