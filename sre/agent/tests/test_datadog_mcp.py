"""The optional, read-only Datadog MCP server: settings, spec, headers, probe."""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import fake_mcp_server
import httpx
import pytest
from evidence_fakes import INCIDENT_ID, regression_raw
from fakes import FakeRunner, incident_doc, make_world
from google.antigravity.types import McpStreamableHttpServer

from sre_agent import workspace
from sre_agent.config import agent_secrets, load_settings
from sre_agent.definition import agent_definition
from sre_agent.investigate import run_investigation
from sre_agent.mcp import (
    DATADOG_OMIT_TOOLS,
    DATADOG_TOOLS,
    McpServerSpec,
    build_mcp_servers,
    build_specs,
    datadog_mcp_url,
    langfuse_basic,
    mcp_credentials,
    server_headers,
    usable_specs,
)
from sre_agent.selfcheck import check_servers, list_server_tools

PHASE4_NAMES = [
    "logging",
    "monitoring",
    "trace",
    "firestore",
    "spanner",
    "langfuse",
    "github",
]
US5_URL = (
    "https://mcp.us5.datadoghq.com/v1/mcp?toolsets=core,alerting"
    "&omit_tools=create_datadog_notebook,edit_datadog_notebook,"
    "delete_datadog_notebook,recover_datadog_notebook,upsert_datadog_dashboard,"
    "create_datadog_monitor,update_datadog_monitor"
)


def enable_datadog(env, api_key="k1", app_key="k2"):
    env.setenv("DATADOG_SITE", "us5.datadoghq.com")
    env.setenv("DATADOG_API_KEY", api_key)
    env.setenv("DATADOG_APP_KEY", app_key)
    return load_settings()


def skipped_records(caplog):
    return [r for r in caplog.records if r.getMessage() == "mcp_server_skipped"]


def test_datadog_disabled_by_default(base_env):
    settings = load_settings()

    assert settings.datadog_enabled is False
    assert [s.name for s in build_specs(settings)] == PHASE4_NAMES
    assert mcp_credentials(settings, "g").datadog_api_key == ""


def test_datadog_enabled_appends_server_last(base_env):
    settings = enable_datadog(base_env)
    specs = build_specs(settings)

    assert settings.datadog_enabled is True
    assert [s.name for s in specs] == [*PHASE4_NAMES, "datadog"]
    datadog = specs[-1]
    assert datadog.url == US5_URL == datadog_mcp_url("us5.datadoghq.com")
    assert (datadog.enabled_tools, datadog.auth, datadog.command) == (
        DATADOG_TOOLS,
        "datadog",
        None,
    )
    assert set(DATADOG_TOOLS) == {
        "search_datadog_monitors",
        "monitor_groups_search",
        "search_datadog_slos",
        "get_datadog_metric",
        "get_datadog_metric_context",
        "search_datadog_metrics",
        "search_datadog_events",
    }
    assert not set(DATADOG_TOOLS) & set(DATADOG_OMIT_TOOLS)


@pytest.mark.parametrize(
    ("datadog_env", "named"),
    [
        (
            {
                "DATADOG_SITE": "datadoghq.jp",
                "DATADOG_API_KEY": "k1",
                "DATADOG_APP_KEY": "k2",
            },
            "DATADOG_SITE",
        ),
        (
            # GOV sites have no MCP endpoint.
            {
                "DATADOG_SITE": "ddog-gov.com",
                "DATADOG_API_KEY": "k1",
                "DATADOG_APP_KEY": "k2",
            },
            "DATADOG_SITE",
        ),
        (
            {"DATADOG_SITE": "us5.datadoghq.com", "DATADOG_API_KEY": "k1"},
            "DATADOG_APP_KEY",
        ),
        (
            {"DATADOG_SITE": "us5.datadoghq.com", "DATADOG_APP_KEY": "k2"},
            "DATADOG_API_KEY",
        ),
        ({"DATADOG_API_KEY": "k1", "DATADOG_APP_KEY": "k2"}, "DATADOG_SITE"),
    ],
)
def test_datadog_site_validation_and_partial_config(base_env, datadog_env, named):
    for name, value in datadog_env.items():
        base_env.setenv(name, value)

    # The message starts with the variable it names; the others may follow.
    with pytest.raises(ValueError, match=rf"^{named} "):
        load_settings()


def test_datadog_headers_are_api_and_application_keys(base_env):
    settings = enable_datadog(base_env)
    specs = {s.name: s for s in build_specs(settings)}
    creds = mcp_credentials(settings, "g")

    assert server_headers(specs["datadog"], creds) == {
        "DD_API_KEY": "k1",
        "DD_APPLICATION_KEY": "k2",
    }
    assert server_headers(specs["logging"], creds) == {"Authorization": "Bearer g"}
    # mcp_credentials fills every field from the settings.
    assert creds.langfuse_basic == langfuse_basic(
        settings.langfuse_public_key, settings.langfuse_secret_key
    )
    assert creds.github_token == settings.github_read_token
    # The SDK config: Streamable HTTP, the key headers, the allowlist.
    servers = {s.name: s for s in build_mcp_servers(tuple(specs.values()), creds)}
    datadog = servers["datadog"]
    assert isinstance(datadog, McpStreamableHttpServer)
    assert (datadog.url, datadog.headers, datadog.enabled_tools) == (
        US5_URL,
        {"DD_API_KEY": "k1", "DD_APPLICATION_KEY": "k2"},
        list(DATADOG_TOOLS),
    )
    # Only the datadog server carries the keys.
    holding_key = [n for n, s in servers.items() if '"k2"' in s.model_dump_json()]
    assert holding_key == ["datadog"]


def test_datadog_keys_stay_out_of_repr(base_env):
    settings = enable_datadog(base_env, "dd-api-key-canary", "dd-app-key-canary")
    creds = mcp_credentials(settings, "g")

    text = repr(settings) + repr(creds) + repr(build_specs(settings))

    assert "dd-api-key-canary" not in text
    assert "dd-app-key-canary" not in text
    assert "us5.datadoghq.com" in repr(settings)


@pytest.mark.anyio
async def test_check_servers_flags_datadog_write_tools(base_env):
    settings = enable_datadog(base_env)
    datadog = build_specs(settings)[-1]
    creds = mcp_credentials(settings, "g")

    async def exposing(spec, creds):
        return [*DATADOG_TOOLS, "create_datadog_notebook"]

    (check,) = await check_servers([datadog], creds, lister=exposing)
    assert check.write_tools_exposed == ["create_datadog_notebook"]
    assert check.ok is False

    async def everything(spec, creds):
        return [*DATADOG_TOOLS, *DATADOG_OMIT_TOOLS]

    # Every write tool that omit_tools removes is also caught by the prefixes.
    (check,) = await check_servers([datadog], creds, lister=everything)
    assert check.write_tools_exposed == sorted(DATADOG_OMIT_TOOLS)

    async def read_only(spec, creds):
        return list(DATADOG_TOOLS)

    (check,) = await check_servers([datadog], creds, lister=read_only)
    assert (check.ok, check.missing_allowlisted, check.write_tools_exposed) == (
        True,
        [],
        [],
    )


@pytest.mark.anyio
async def test_unreachable_datadog_server_is_dropped(base_env, caplog):
    settings = enable_datadog(base_env, "dd-api-key-canary", "dd-app-key-canary")
    specs = build_specs(settings)
    creds = mcp_credentials(settings, "g")
    calls = []

    async def unreachable(spec, creds, timeout_s):
        calls.append((spec.name, timeout_s))
        raise httpx.ConnectError("connection refused")

    with caplog.at_level(logging.INFO, logger="sre_agent.mcp"):
        kept = await usable_specs(specs, creds, lister=unreachable)

    assert [s.name for s in kept] == PHASE4_NAMES
    assert calls == [("datadog", 5.0)]  # only the optional server is probed
    (record,) = skipped_records(caplog)
    assert (record.levelname, record.server, record.reason) == (
        "WARNING",
        "datadog",
        "error:ConnectError",
    )
    # The headers, and so the keys, are never logged.
    assert not any("dd-api-key-canary" in str(vars(r)) for r in caplog.records)

    async def missing_slos(spec, creds, timeout_s):
        return [t for t in DATADOG_TOOLS if t != "search_datadog_slos"]

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sre_agent.mcp"):
        kept = await usable_specs(specs, creds, lister=missing_slos)

    assert [s.name for s in kept] == PHASE4_NAMES
    (record,) = skipped_records(caplog)
    assert record.reason == "missing_tools:search_datadog_slos"

    async def task_group_failure(spec, creds, timeout_s):
        # The mcp client reports transport failures inside an anyio task group.
        raise ExceptionGroup(
            "unhandled errors in a TaskGroup", [httpx.ReadTimeout("t")]
        )

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sre_agent.mcp"):
        kept = await usable_specs(specs, creds, lister=task_group_failure)
    (record,) = skipped_records(caplog)
    assert record.reason == "error:ReadTimeout"

    async def healthy(spec, creds, timeout_s):
        return [*DATADOG_TOOLS, "validate_datadog_monitor"]

    caplog.clear()
    assert await usable_specs(specs, creds, lister=healthy) == specs
    assert skipped_records(caplog) == []


@pytest.fixture
def datadog_mcp(monkeypatch):
    """A Streamable HTTP MCP server on localhost that lists DATADOG_TOOLS and
    records the request headers and paths."""
    monkeypatch.setattr(fake_mcp_server, "PAGES", {None: (list(DATADOG_TOOLS), None)})
    state = SimpleNamespace(requests=[], status=200)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            headers = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append((self.path, headers))
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if state.status != 200:
                self._send(state.status, {"errors": ["Forbidden"]})
            elif (response := fake_mcp_server.handle(message)) is None:
                self._send(202, None)
            else:
                self._send(200, response)

        def do_GET(self):
            self._send(405, None)

        def _send(self, status, payload):
            body = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = datadog_mcp_url("us5.datadoghq.com").replace(
        "https://mcp.us5.datadoghq.com", f"http://127.0.0.1:{server.server_port}"
    )
    yield state
    server.shutdown()
    server.server_close()


@pytest.mark.anyio
async def test_probe_with_the_real_lister_sends_the_key_headers(
    base_env, caplog, datadog_mcp
):
    settings = enable_datadog(base_env)
    google = build_specs(settings)[0]
    datadog = McpServerSpec("datadog", datadog_mcp.url, "datadog", DATADOG_TOOLS)
    creds = mcp_credentials(settings, "g")

    kept = await usable_specs((google, datadog), creds, lister=list_server_tools)

    assert kept == (google, datadog)
    assert len(datadog_mcp.requests) >= 3  # initialize, initialized, tools/list
    for path, headers in datadog_mcp.requests:
        assert path == "/v1/mcp?" + US5_URL.split("?", 1)[1]
        assert (headers.get("dd_api_key"), headers.get("dd_application_key")) == (
            "k1",
            "k2",
        )
        assert "authorization" not in headers

    # Revoked keys: Datadog answers 403, and the run goes on without the server.
    datadog_mcp.status = 403
    with caplog.at_level(logging.INFO, logger="sre_agent.mcp"):
        kept = await usable_specs((google, datadog), creds, lister=list_server_tools)
    assert kept == (google,)
    (record,) = skipped_records(caplog)
    assert record.server == "datadog"
    assert record.reason.startswith("error:")


def test_agent_secrets_include_datadog_keys_only_when_set(base_env):
    settings = load_settings()
    assert "" not in agent_secrets(settings)
    assert set(agent_secrets(settings)) == {
        settings.github_read_token,
        settings.langfuse_public_key,
        settings.langfuse_secret_key,
    }

    settings = enable_datadog(base_env)
    assert {"k1", "k2"} <= set(agent_secrets(settings))
    assert "" not in agent_secrets(settings)


DATADOG_ENV = {
    "DATADOG_SITE": "us5.datadoghq.com",
    "DATADOG_API_KEY": "dd-api-key-canary",
    "DATADOG_APP_KEY": "dd-app-key-canary",
}


@pytest.mark.anyio
async def test_investigation_runs_without_unreachable_datadog(
    tmp_path, monkeypatch, caplog
):
    # The SDK's per-run app data stays under tmp_path, as in test_investigate.py.
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")
    raw = regression_raw()
    raw["summary_ja"] = "キー dd-api-key-canary と dd-app-key-canary が見えました"
    world = make_world(
        tmp_path / "down", [incident_doc()], runner=FakeRunner(raw), env=DATADOG_ENV
    )
    probed = []

    async def unreachable(spec, creds, timeout_s):
        probed.append(spec.name)
        raise httpx.ConnectError("connection refused")

    world.deps.mcp_lister = unreachable
    with caplog.at_level(logging.INFO, logger="sre_agent.mcp"):
        outcome = await run_investigation(INCIDENT_ID, 1, world.deps, world.settings)

    assert world.settings.datadog_enabled is True
    assert outcome.status == "done"
    assert probed == ["datadog"]  # only the optional server is probed
    (spec,) = world.runner.specs
    assert [s.name for s in spec.mcp_servers] == PHASE4_NAMES
    (record,) = skipped_records(caplog)
    assert (record.server, record.reason) == ("datadog", "error:ConnectError")
    # Step 9 redacts the Datadog keys from the posted package.
    _, _, update = world.orchestrator.calls[1]
    for text in (update.body, update.title):
        assert "dd-api-key-canary" not in text
        assert "dd-app-key-canary" not in text
        assert "[REDACTED]" in text

    # A Datadog server that lists every allowlisted tool joins the run, last.
    async def healthy(spec, creds, timeout_s):
        return list(DATADOG_TOOLS)

    world = make_world(
        tmp_path / "up",
        [incident_doc()],
        runner=FakeRunner(regression_raw()),
        env=DATADOG_ENV,
    )
    world.deps.mcp_lister = healthy
    outcome = await run_investigation(INCIDENT_ID, 1, world.deps, world.settings)

    assert outcome.status == "done"
    (spec,) = world.runner.specs
    assert [s.name for s in spec.mcp_servers] == [*PHASE4_NAMES, "datadog"]


def test_definition_lists_datadog_only_when_enabled(base_env):
    disabled = load_settings()
    enabled = enable_datadog(base_env, "dd-api-key-canary", "dd-app-key-canary")

    tools = agent_definition("investigate", enabled)["tools"]
    datadog = [t for t in tools if t.get("name") == "datadog"]
    # No headers key: a definition never carries the keys.
    assert datadog == [{"type": "mcp_server", "name": "datadog", "url": US5_URL}]
    for definition in (
        agent_definition("investigate", disabled),
        agent_definition("fix", enabled),
    ):
        assert all(t.get("name") != "datadog" for t in definition["tools"])
    text = json.dumps(agent_definition("investigate", enabled))
    assert "dd-api-key-canary" not in text and "dd-app-key-canary" not in text
