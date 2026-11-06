"""The selfcheck: the MCP servers, sre-reader's read-only access, the sandbox's
isolation, the knowledge graph, a harness smoke run and secrets left on disk."""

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
import httpx
import httpx2
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp import types as mcp_types
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from sre_agent.config import agent_secrets
from sre_agent.mcp import (
    McpCredentials,
    McpServerSpec,
    build_mcp_servers,
    build_specs,
    mcp_credentials,
    server_headers,
)
from sre_agent.prompts import SmokeResult, smoke_prompt
from sre_agent.runner import INVESTIGATION_BUDGET, RunSpec
from sre_agent.sandbox import NoSandbox, Sandbox
from sre_agent.tools import _read_file, make_run_in_sandbox
from sre_agent.workspace import _LOCAL_GIT_ENV, Workspace, cleanup, prepare_workspace

logger = logging.getLogger(__name__)

# Tool-name prefixes of GitHub writes; --read-only must hide every one of them.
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
# Per server, the tool-name prefixes of writes it must never list. Datadog hides
# write tools through omit_tools, the Read Only role and MCP Write Access off.
WRITE_TOOL_PREFIXES = {
    "github": GITHUB_WRITE_PREFIXES,
    "datadog": (
        "create_",
        "edit_",
        "delete_",
        "recover_",
        "upsert_",
        "update_",
        "trigger_",
    ),
}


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
    """Every tool name the server lists, across all pages, within *timeout_s*.

    URL servers get server_headers(). The github stdio server gets its token only
    through the child's environment, never argv, and no other variable of ours
    except PATH.
    """
    with anyio.fail_after(timeout_s):
        if spec.url is not None:
            return await _list_http_tools(spec, creds, timeout_s)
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


async def _list_http_tools(
    spec: McpServerSpec, creds: McpCredentials, timeout_s: float
) -> list[str]:
    # The transport turns an HTTP error into a bare "Server returned an error
    # response"; keep the status and body, which name causes like PERMISSION_DENIED.
    http_errors: list[str] = []

    async def note_http_error(response: httpx2.Response) -> None:
        if response.status_code < 400:
            return
        try:
            body = " ".join((await response.aread()).decode(errors="replace").split())
        except (httpx2.HTTPError, httpx2.StreamError) as exc:
            body = f"(body unreadable: {_describe(exc)})"
        method = response.request.method
        http_errors.append(f"HTTP {response.status_code} from {method}: {body[:300]}")

    try:
        async with (
            httpx2.AsyncClient(
                headers=server_headers(spec, creds),
                timeout=timeout_s,
                event_hooks={"response": [note_http_error]},
            ) as http,
            streamable_http_client(spec.url, http_client=http) as (read, write),
        ):
            return await _list_tools(read, write)
    except Exception as exc:
        if not http_errors:
            raise
        raise RuntimeError(f"{_describe(exc)} ({'; '.join(http_errors)})") from exc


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
    """Check each server's live tool list against its allowlist.

    A server is ok when it lists every allowlisted tool and, for the servers in
    WRITE_TOOL_PREFIXES, no write tool.
    """
    checks = []
    for spec in specs:
        try:
            tools = list(await lister(spec, creds))
        except Exception as exc:  # noqa: BLE001 - reported per server
            checks.append(ServerCheck(spec.name, False, [], [], [], _describe(exc)))
            continue
        allowlist = spec.enabled_tools if spec.enabled_tools is not None else ()
        missing = sorted(set(allowlist) - set(tools))
        prefixes = WRITE_TOOL_PREFIXES.get(spec.name, ())
        exposed = sorted(t for t in tools if t.startswith(prefixes))
        ok = not missing and not exposed
        checks.append(ServerCheck(spec.name, ok, tools, missing, exposed, None))
    return checks


def _describe(exc: BaseException) -> str:
    """The leaf errors of *exc*; anyio task groups wrap the real cause."""
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(_describe(e) for e in exc.exceptions)
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def reader_write_denied(
    token: str, *, project: str, http: httpx.Client, database: str = "(default)"
) -> bool:
    """True iff Firestore answers 403 to a write made with *token*."""
    url = (
        f"https://firestore.googleapis.com/v1/projects/{project}"
        f"/databases/{database}/documents/selfcheck/probe"
    )
    response = http.patch(
        url, headers={"Authorization": f"Bearer {token}"}, json={"fields": {}}
    )
    return response.status_code == 403


SECRET_SCAN_MAX_BYTES = 10 * 1024 * 1024
SMOKE_TIMEOUT_S = 600
PROBE_TIMEOUT_S = 60
SCAN_INTERVAL_S = 15
TOKEN_MARGIN_S = 300
KNOWLEDGE_QUERY = "チャット画面の文字化け"
PROBE_OUTPUT_CHARS = 300
SANDBOX_FLAGS = (
    "metadata_unreachable",
    "env_hidden",
    "egress_blocked",
    "workspace_writable",
    "git_trusted",
)
# The Phase 0 probes, plus a count of the host's GitHub token in every process
# environment the sandbox can see.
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


def scan_for_secrets(paths: Iterable[Path | str], secrets: Iterable[str]) -> list[str]:
    """The regular files under *paths* holding any of *secrets*, sorted. Links are
    never followed, and files over SECRET_SCAN_MAX_BYTES are skipped."""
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
    """The sandbox's isolation, probed in a fresh workspace: each flag is True only
    when the probe proves it. ``git_trusted`` runs git in the sandbox on a repo the
    host created, as every fix's patch command does; ``uid`` is the sandbox's user
    id, for the runbook; ``probes`` keeps each probe's exit code and output ends."""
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
        report.update(
            metadata_unreachable="METADATA-UNREACHABLE" in out["metadata"],
            # grep -c prints the count; it exits 1 when the count is 0.
            env_hidden=out["env"] == "0",
            egress_blocked=out["egress"] != "200" and "Error" in out["egress"],
            workspace_writable=(
                results["write"].exit_code == 0
                and out["write"] == nonce
                and _read_back(ws, target.name) == nonce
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
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        report["error"] = _describe(exc)
    finally:
        if sandbox is not None:
            sandbox.close()
        cleanup(ws)
    return report


def _read_back(ws: Workspace, name: str) -> str | None:
    """What the sandbox wrote to scratch/*name*, read without following links."""
    try:
        return _read_file(ws.scratch, name).strip()
    except (OSError, UnicodeDecodeError):
        return None


async def run_selfcheck(deps, settings) -> dict:
    """Every check, each reported on its own; nothing here raises. Logs
    ``selfcheck_complete`` with the report.

    The MCP check covers every server of build_specs() and never drops one, so an
    optional server that does not answer (datadog) shows as not ok.
    """
    report: dict = {
        "mcp": [],
        "reader_write_denied": False,
        "sandbox": {},
        "knowledge": {},
        "harness": {},
        "secrets_on_disk": [],
        "error": None,
    }
    token = None
    try:
        token = deps.mint_token(settings.investigation_timeout_s + TOKEN_MARGIN_S)
    except Exception as exc:  # noqa: BLE001 - reported
        report["error"] = f"reader token: {_describe(exc)}"
    gh_token = (
        deps.github.token
        if getattr(deps.github, "uses_github_app", False)
        else settings.github_read_token
    )
    credentials = mcp_credentials(
        settings, token.token if token else "", github_token=gh_token
    )
    report["mcp"] = [
        dataclasses.asdict(check)
        for check in await check_servers(build_specs(settings), credentials)
    ]
    if token is not None:
        try:
            with httpx.Client(timeout=30.0) as http:
                report["reader_write_denied"] = reader_write_denied(
                    token.token, project=settings.google_cloud_project, http=http
                )
        except Exception as exc:  # noqa: BLE001 - reported
            report["reader_write_denied"] = False
            report["error"] = report["error"] or f"reader write: {_describe(exc)}"
    report["sandbox"] = await asyncio.to_thread(
        sandbox_probes, deps.sandbox_factory, Path(settings.workspace_root)
    )
    report["knowledge"] = _knowledge_check(deps.knowledge)
    if token is None:
        report["harness"] = {
            "calls_ok_by_server": {},
            "skills": [],
            "cookbook_f5_line": "",
            "error": "no reader token",
        }
    else:
        secrets = [
            token.token,
            credentials.github_token,
            *agent_secrets(settings),
            credentials.langfuse_basic,
        ]
        try:
            report["harness"], report["secrets_on_disk"] = await _harness_check(
                deps, settings, credentials, secrets
            )
        except Exception as exc:  # noqa: BLE001 - reported
            report["harness"] = {
                "calls_ok_by_server": {},
                "skills": [],
                "cookbook_f5_line": "",
                "error": _describe(exc),
            }
    logger.info("selfcheck_complete", extra=report)
    return report


def _knowledge_check(knowledge) -> dict:
    """``ML.PREDICT`` and a similar-incident search, as the service account."""
    result = {"predict_dims": None, "similar_ok": False, "error": None}
    try:
        result["predict_dims"] = knowledge.predict_dims()
    except Exception as exc:  # noqa: BLE001 - reported
        result["error"] = f"predict: {_describe(exc)}"
    try:
        result["similar_ok"] = isinstance(knowledge.similar(KNOWLEDGE_QUERY), list)
    except Exception as exc:  # noqa: BLE001 - reported
        result["error"] = result["error"] or f"similar: {_describe(exc)}"
    return result


async def _harness_check(
    deps, settings, credentials, secrets
) -> tuple[dict, list[str]]:
    """The smoke prompt on the harness with every MCP server; meanwhile /tmp, $HOME
    and the workspace root are scanned for the run's secrets."""
    ws = prepare_workspace(
        Path(settings.workspace_root),
        f"selfcheck-harness-{uuid4().hex[:12]}",
        skills_src=Path(settings.skills_dir),
    )
    roots = [Path("/tmp"), Path.home(), Path(settings.workspace_root)]
    found: set[str] = set()
    try:
        spec = RunSpec(
            "smoke",
            ws,
            smoke_prompt(ws.root, settings),
            build_mcp_servers(build_specs(settings), credentials),
            [make_run_in_sandbox(NoSandbox(), ws)],
            SmokeResult,
            SMOKE_TIMEOUT_S,
            INVESTIGATION_BUDGET,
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
    harness = {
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
