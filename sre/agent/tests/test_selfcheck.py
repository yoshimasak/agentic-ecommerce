import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import anyio
import fake_mcp_server
import pytest

from sre_agent import selfcheck, workspace
from sre_agent.config import load_settings
from sre_agent.mcp import McpCredentials, McpServerSpec, build_specs
from sre_agent.sandbox import ExecResult, NoSandbox
from sre_agent.selfcheck import (
    check_servers,
    list_server_tools,
    reader_write_denied,
    sandbox_probes,
    scan_for_secrets,
)

FAKE_SERVER = Path(__file__).with_name("fake_mcp_server.py")
CREDS = McpCredentials(google_token="g", langfuse_basic="b", github_token="ghp-canary")


@pytest.mark.anyio
async def test_check_servers_flags_missing_allowlisted_and_write_tools(base_env):
    specs = {s.name: s for s in build_specs(load_settings())}
    listings = {
        "logging": ["list_log_entries", "get_bucket"],
        "trace": ["get_trace", "list_traces"],
        "github": ["get_file_contents", "create_issue", "list_issues"],
    }

    async def lister(spec, creds):
        if spec.name == "spanner":
            denied = PermissionError("PERMISSION_DENIED: spanner.sessions.create")
            raise ExceptionGroup("unhandled errors in a TaskGroup", [denied])
        return listings[spec.name]

    names = ["logging", "trace", "spanner", "github"]
    checks = {
        c.name: c
        for c in await check_servers([specs[n] for n in names], CREDS, lister=lister)
    }

    assert checks["logging"].ok is False
    assert checks["logging"].missing_allowlisted == ["list_log_names"]
    assert checks["logging"].write_tools_exposed == []
    assert (checks["trace"].ok, checks["trace"].error) == (True, None)
    assert checks["trace"].tools == listings["trace"]
    assert checks["github"].ok is False
    assert checks["github"].write_tools_exposed == ["create_issue"]
    assert checks["github"].missing_allowlisted == []
    assert checks["spanner"].ok is False
    assert (
        checks["spanner"].error
        == "PermissionError: PERMISSION_DENIED: spanner.sessions.create"
    )


def test_reader_write_denied_true_only_on_403():
    class FakeHttp:
        def __init__(self, status):
            self.status, self.calls = status, []

        def patch(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return SimpleNamespace(status_code=self.status)

    for status, denied in ((403, True), (200, False), (401, False), (404, False)):
        http = FakeHttp(status)
        assert (
            reader_write_denied("tok", project="demo-project", http=http)
            is denied
        )

    ((url, kwargs),) = http.calls
    assert url == (
        "https://firestore.googleapis.com/v1/projects/demo-project"
        "/databases/(default)/documents/selfcheck/probe"
    )
    assert kwargs["headers"] == {"Authorization": "Bearer tok"}


def _stdio_spec(*args: str) -> McpServerSpec:
    return McpServerSpec(
        name="github",
        url=None,
        auth="github",
        enabled_tools=None,
        command=(sys.executable, str(FAKE_SERVER), *args),
    )


@pytest.mark.anyio
async def test_github_stdio_server_lists_pages_with_only_the_token(base_env, tmp_path):
    # The github spec as built from Settings, with a stand-in for the binary.
    report = tmp_path / "child.json"
    binary = tmp_path / "github-mcp-server"
    binary.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_SERVER}" "{report}" "$@"\n'
    )
    binary.chmod(0o755)
    base_env.setenv("GITHUB_MCP_COMMAND", str(binary))
    settings = load_settings()
    (github,) = [s for s in build_specs(settings) if s.name == "github"]
    creds = McpCredentials(
        google_token="g", langfuse_basic="b", github_token=settings.github_read_token
    )
    spawned = []
    real_stdio_client = selfcheck.stdio_client
    base_env.setattr(
        selfcheck, "stdio_client", lambda p: spawned.append(p) or real_stdio_client(p)
    )

    (check,) = await check_servers([github], creds)

    assert (check.ok, check.error) == (True, None)
    assert check.tools == fake_mcp_server.TOOL_NAMES  # both pages, in order
    (params,) = spawned
    assert (params.command, params.args) == (
        str(binary),
        ["stdio", "--read-only", "--toolsets", "repos,issues,pull_requests"],
    )
    assert params.env == {
        "GITHUB_PERSONAL_ACCESS_TOKEN": settings.github_read_token,
        "PATH": os.environ["PATH"],
    }
    child = json.loads(report.read_text())
    assert child["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == settings.github_read_token
    # Nothing else of ours reaches the child: no GITHUB_READ_TOKEN, no other secret.
    assert "GITHUB_READ_TOKEN" not in child["env"]
    assert settings.langfuse_secret_key not in child["env"].values()
    assert not any(settings.github_read_token in arg for arg in child["argv"])


@pytest.mark.anyio
async def test_list_server_tools_times_out_on_a_silent_server(tmp_path):
    spec = _stdio_spec(str(tmp_path / "child.json"), "--silent")
    # The outer scope only turns a missing timeout into a failure instead of a hang.
    with anyio.move_on_after(15) as outer:
        with pytest.raises(TimeoutError):
            await list_server_tools(spec, CREDS, timeout_s=1.0)
    assert not outer.cancelled_caught


@pytest.fixture
def http_mcp():
    """A Streamable HTTP MCP server on localhost that answers in JSON."""
    state = SimpleNamespace(authorization=[], fail=False)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state.authorization.append(self.headers.get("Authorization"))
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if state.fail:
                error = {
                    "code": 403,
                    "status": "PERMISSION_DENIED",
                    "message": "denied",
                }
                self._send(403, {"error": error})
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
    state.spec = McpServerSpec(
        name="logging",
        url=f"http://127.0.0.1:{server.server_port}/mcp",
        auth="google",
        enabled_tools=("list_issues",),
    )
    yield state
    server.shutdown()
    server.server_close()


@pytest.mark.anyio
async def test_list_server_tools_http_sends_headers_and_pages(http_mcp):
    assert await list_server_tools(http_mcp.spec, CREDS) == fake_mcp_server.TOOL_NAMES
    assert len(http_mcp.authorization) >= 4  # initialize, initialized, two pages
    assert set(http_mcp.authorization) == {"Bearer g"}


@pytest.mark.anyio
async def test_list_server_tools_keeps_http_status_on_failure(http_mcp):
    http_mcp.fail = True
    (check,) = await check_servers([http_mcp.spec], CREDS)
    assert check.ok is False
    assert "HTTP 403" in check.error
    assert "PERMISSION_DENIED" in check.error


class ProbeSandbox:
    """Answers the selfcheck probes as a well-isolated sandbox does."""

    def __init__(self):
        self.ws = None
        self.git_ready_at_start = None
        self.commands = []
        self.closed = False

    def start(self):
        # The host must have created the repo before the sandbox starts.
        self.git_ready_at_start = (self.ws.repo / ".git").is_dir()

    def close(self):
        self.closed = True

    def exec(self, command, *, workdir, timeout_s):
        self.commands.append(command)
        if command.startswith("echo ") and "&& cat" in command:
            nonce, path = re.match(r"echo (\S+) > (\S+) &&", command).groups()
            Path(path).write_text(nonce + "\n")
            return ExecResult(0, nonce + "\n", "", 5, False)
        answers = {
            "metadata.google.internal": "METADATA-UNREACHABLE\n",
            "/proc/*/environ": "0\n",
            "urlopen": "urllib.error.URLError: <urlopen error [Errno -3] Temporary"
            " failure in name resolution>\n",
            "id -u": "1000\n",
        }
        for needle, stdout in answers.items():
            if needle in command:
                # grep -c exits 1 when it counts nothing; the count is what matters.
                return ExecResult(
                    1 if needle == "/proc/*/environ" else 0, stdout, "", 5, False
                )
        if "status --porcelain" in command:
            assert str(self.ws.repo) in command
            return ExecResult(0, "", "", 5, False)
        raise AssertionError(f"unexpected probe: {command}")


def test_sandbox_probes_and_secret_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")
    sandbox = ProbeSandbox()

    def factory(ws):
        sandbox.ws = ws
        return sandbox

    report = sandbox_probes(factory, tmp_path / "workspace")

    flags = (
        "metadata_unreachable",
        "env_hidden",
        "egress_blocked",
        "workspace_writable",
        "git_trusted",
    )
    assert {name: report[name] for name in flags} == dict.fromkeys(flags, True)
    assert report["uid"] == "1000"
    assert sandbox.git_ready_at_start is True
    assert sandbox.closed
    assert any("grep -c '^GITHUB_READ_TOKEN='" in c for c in sandbox.commands)
    assert not sandbox.ws.root.exists()
    # A sandbox that runs nothing (local runs) passes no check.
    local = sandbox_probes(lambda ws: NoSandbox(), tmp_path / "local")
    assert not any(local[name] for name in flags)

    leaked = tmp_path / "disk" / "cache" / "session.json"
    leaked.parent.mkdir(parents=True)
    leaked.write_text('{"Authorization": "Bearer ya29.secret-canary"}')
    (tmp_path / "disk" / "clean.txt").write_text("nothing here")
    big = tmp_path / "disk" / "big.bin"
    big.write_bytes(b"ya29.secret-canary" + b"\0" * (10 * 1024 * 1024))
    (tmp_path / "disk" / "link").symlink_to(leaked)

    found = scan_for_secrets([tmp_path / "disk"], ["ya29.secret-canary", ""])

    assert found == [str(leaked)]
    assert scan_for_secrets([tmp_path / "missing"], ["x"]) == []
