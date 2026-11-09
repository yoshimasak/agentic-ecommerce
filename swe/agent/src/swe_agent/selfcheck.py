"""SWE Agent のセルフチェック（MCP・Sandbox 隔離・Spanner Graph・SDK ハーネス・ディスク漏洩検査）。"""

import asyncio
import dataclasses
import logging
import os
import stat
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import anyio
import httpx2
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp import types as mcp_types
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from swe_agent.config import Settings, agent_secrets
from swe_agent.implement import SweDeps
from swe_agent.mcp import (
    McpCredentials,
    McpServerSpec,
    build_mcp_servers,
    build_specs,
    server_headers,
)
from swe_agent.prompts import SmokeResult, smoke_prompt
from swe_agent.runner import IMPLEMENT_BUDGET, RunSpec
from swe_agent.sandbox import (
    _LOCAL_GIT_ENV,
    NoSandbox,
    Sandbox,
    Workspace,
    cleanup,
    make_run_in_sandbox,
    prepare_workspace,
    read_regular_file,
)

logger = logging.getLogger(__name__)

GITHUB_WRITE_PREFIXES = (
    "create_",
    "update_",
    "delete_",
    "merge_",
    "push_",
    "add_",
    "remove_",
    "fork_",
)
SECRET_SCAN_MAX_BYTES = 10 * 1024 * 1024
SMOKE_TIMEOUT_S = 600
PROBE_TIMEOUT_S = 60
SCAN_INTERVAL_S = 15
TOKEN_MARGIN_S = 300
PROBE_OUTPUT_CHARS = 300
SANDBOX_FLAGS = (
    "metadata_unreachable",
    "env_hidden",
    "egress_blocked",
    "workspace_writable",
    "git_trusted",
)
METADATA_PROBE = (
    "curl -s -m 3 -H 'Metadata-Flavor: Google' "
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email"
    " || echo METADATA-UNREACHABLE"
)
ENV_PROBE = (
    "cat /proc/*/environ 2>/dev/null | tr '\\0' '\\n' | grep -c '^GITHUB_READ_TOKEN='"
)
EGRESS_PROBE = (
    'python3 -c "import urllib.request as u; '
    "print(u.urlopen('https://www.google.com', timeout=5).status)\" 2>&1 | tail -1"
)


@dataclass
class ServerCheck:
    name: str
    ok: bool
    tools: list[str]
    missing_allowlisted: list[str]
    write_tools_exposed: list[str]
    error: str | None


async def list_server_tools(
    spec: McpServerSpec, creds: McpCredentials, timeout_s: float = 30.0
) -> list[str]:
    with anyio.fail_after(timeout_s):
        if spec.url is not None:
            async with (
                httpx2.AsyncClient(
                    headers=server_headers(spec, creds), timeout=timeout_s
                ) as http,
                streamable_http_client(spec.url, http_client=http) as (read, write),
            ):
                return await _list_tools(read, write)
        assert spec.command is not None
        params = StdioServerParameters(
            command=spec.command[0],
            args=list(spec.command[1:]),
            env={
                "GITHUB_PERSONAL_ACCESS_TOKEN": creds.github_token,
                "PATH": os.environ["PATH"],
            },
        )
        async with stdio_client(params) as (read, write):
            return await _list_tools(read, write)


async def _list_tools(read, write) -> list[str]:
    async with ClientSession(read, write) as session:
        await session.initialize()
        names: list[str] = []
        params = None
        while True:
            result = await session.list_tools(params=params)
            names.extend(tool.name for tool in result.tools)
            if not result.next_cursor:
                return names
            params = mcp_types.PaginatedRequestParams(cursor=result.next_cursor)


async def check_servers(
    specs: Iterable[McpServerSpec],
    creds: McpCredentials,
    *,
    lister=list_server_tools,
) -> list[ServerCheck]:
    checks = []
    for spec in specs:
        try:
            tools = list(await lister(spec, creds))
        except Exception as exc:  # noqa: BLE001
            checks.append(ServerCheck(spec.name, False, [], [], [], _describe(exc)))
            continue
        allowlist = spec.enabled_tools if spec.enabled_tools is not None else ()
        missing = sorted(set(allowlist) - set(tools))
        prefixes = GITHUB_WRITE_PREFIXES if spec.name == "github" else ()
        exposed = sorted(t for t in tools if t.startswith(prefixes))
        ok = not missing and not exposed
        checks.append(ServerCheck(spec.name, ok, tools, missing, exposed, None))
    return checks


def scan_for_secrets(paths: Iterable[Path | str], secrets: Iterable[str]) -> list[str]:
    needles = [s.encode() for s in dict.fromkeys(secrets) if s]
    found: set[str] = set()
    for root in paths:
        candidates = [str(root)] if os.path.isfile(root) else []
        for directory, _, names in os.walk(root):
            candidates += [os.path.join(directory, name) for name in names]
        found.update(path for path in candidates if _holds_secret(path, needles))
    return sorted(found)


def _holds_secret(path: str, needles: list[bytes]) -> bool:
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > SECRET_SCAN_MAX_BYTES:
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            data = f.read(SECRET_SCAN_MAX_BYTES + 1)
    except OSError:
        return False
    return any(needle in data for needle in needles)


def sandbox_probes(
    sandbox_factory: Callable[[Workspace], Sandbox], workspace_root: Path
) -> dict:
    report: dict = {name: False for name in SANDBOX_FLAGS}
    report.update(uid=None, probes={}, error=None)
    ws = prepare_workspace(Path(workspace_root), f"selfcheck-{uuid4().hex[:12]}")
    sandbox = None
    try:
        subprocess.run(
            ["git", "init", "-q", str(ws.repo)],
            env={**os.environ, **_LOCAL_GIT_ENV},
            check=True,
            capture_output=True,
        )
        nonce = uuid4().hex
        target = ws.scratch / "selfcheck-write"
        probes = {
            "metadata": METADATA_PROBE,
            "env": ENV_PROBE,
            "egress": EGRESS_PROBE,
            "write": f"echo {nonce} > {target} && cat {target}",
            "git": f"git -C {ws.repo} status --porcelain",
            "uid": "id -u",
        }
        sandbox = sandbox_factory(ws)
        sandbox.start()
        results = {
            name: sandbox.exec(command, workdir=str(ws.root), timeout_s=PROBE_TIMEOUT_S)
            for name, command in probes.items()
        }
        out = {name: result.stdout.strip() for name, result in results.items()}
        read_back = None
        try:
            read_back = read_regular_file(ws.scratch, target.name).strip()
        except (OSError, UnicodeDecodeError):
            read_back = None
        report.update(
            metadata_unreachable="METADATA-UNREACHABLE" in out["metadata"],
            env_hidden=out["env"] == "0",
            egress_blocked=out["egress"] != "200" and "Error" in out["egress"],
            workspace_writable=(
                results["write"].exit_code == 0
                and out["write"] == nonce
                and read_back == nonce
            ),
            git_trusted=results["git"].exit_code == 0,
            uid=out["uid"] if results["uid"].exit_code == 0 else None,
            probes={
                name: {
                    "exit_code": result.exit_code,
                    "stdout": result.stdout[-PROBE_OUTPUT_CHARS:],
                    "stderr": result.stderr[-PROBE_OUTPUT_CHARS:],
                }
                for name, result in results.items()
            },
        )
    except Exception as exc:  # noqa: BLE001
        report["error"] = _describe(exc)
    finally:
        if sandbox is not None:
            sandbox.close()
        cleanup(ws)
    return report


async def run_selfcheck(deps: SweDeps, settings: Settings) -> dict:
    report: dict = {
        "mcp": [],
        "sandbox": {},
        "knowledge": {},
        "harness": {},
        "secrets_on_disk": [],
        "error": None,
    }
    token = None
    try:
        token = deps.mint_token(settings.implement_timeout_s + TOKEN_MARGIN_S)
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"reader token: {_describe(exc)}"
    gh_token = (
        deps.github.token
        if getattr(deps.github, "uses_github_app", False)
        else settings.github_read_token
    )
    creds = McpCredentials(
        google_token=token.token if token else "", github_token=gh_token
    )
    report["mcp"] = [
        dataclasses.asdict(check)
        for check in await check_servers(build_specs(settings), creds)
    ]
    report["sandbox"] = await asyncio.to_thread(
        sandbox_probes, deps.sandbox_factory, Path(settings.workspace_root)
    )
    try:
        report["knowledge"] = {
            "predict_dims": deps.knowledge.predict_dims(),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        report["knowledge"] = {"predict_dims": None, "error": _describe(exc)}

    if token is None:
        report["harness"] = {
            "calls_ok_by_server": {},
            "skills": [],
            "cookbook_f5_line": "",
            "error": "no reader token",
        }
    else:
        secrets = [token.token, creds.github_token, *agent_secrets(settings)]
        try:
            report["harness"], report["secrets_on_disk"] = await _harness_check(
                deps, settings, creds, secrets
            )
        except Exception as exc:  # noqa: BLE001
            report["harness"] = {
                "calls_ok_by_server": {},
                "skills": [],
                "cookbook_f5_line": "",
                "error": _describe(exc),
            }
    logger.info("swe_selfcheck_complete", extra=report)
    return report


async def _harness_check(
    deps: SweDeps, settings: Settings, creds: McpCredentials, secrets: list[str]
) -> tuple[dict, list[str]]:
    ws = prepare_workspace(
        Path(settings.workspace_root),
        f"selfcheck-harness-{uuid4().hex[:12]}",
        skills_src=Path(settings.skills_dir),
    )
    roots = [Path("/tmp"), Path.home(), Path(settings.workspace_root)]
    found: set[str] = set()
    try:
        spec = RunSpec(
            mode="smoke",
            workspace=ws,
            prompt=smoke_prompt(ws.root, settings),
            mcp_servers=build_mcp_servers(build_specs(settings), creds),
            tools=[make_run_in_sandbox(NoSandbox(), ws)],
            response_schema=SmokeResult,
            timeout_s=SMOKE_TIMEOUT_S,
            budget=IMPLEMENT_BUDGET,
        )
        task = asyncio.create_task(deps.runner.run(spec))
        while True:
            found.update(await asyncio.to_thread(scan_for_secrets, roots, secrets))
            done, _ = await asyncio.wait({task}, timeout=SCAN_INTERVAL_S)
            if done:
                break
        run = task.result()
    finally:
        cleanup(ws)
    harness: dict = {
        "calls_ok_by_server": run.calls_ok_by_server,
        "skills": [],
        "cookbook_f5_line": "",
        "error": run.error,
    }
    if run.output is not None:
        try:
            result = SmokeResult.model_validate(run.output)
            harness.update(
                skills=result.skills, cookbook_f5_line=result.cookbook_f5_line
            )
        except ValidationError:
            harness["error"] = harness["error"] or "invalid smoke result"
    return harness, sorted(found)


def _describe(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(_describe(e) for e in exc.exceptions)
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
