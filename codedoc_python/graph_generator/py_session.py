"""pyright session lifecycle and requests (spec §5.1).

One PyrightSession serves one SessionGroup. pyright-langserver runs with cwd
= the group's generated config directory, which is also rootUri and the only
workspace folder, so the repo's own pyright settings are never read (§3.6).
Positions are LSP-native here (0-based line, UTF-16 character); callers
convert entity positions at this boundary. Every returned path is a realpath.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping
from typing import Any

from .lsp_client import LspClient, LspConnectionError, path_to_uri, uri_to_path
from .py_model import SessionGroup

Location = tuple[str, int, int, int, int]   # (abs realpath, start_line0, start_col0, end_line0, end_col0)

_LINK = {"dynamicRegistration": False, "linkSupport": True}

CLIENT_CAPABILITIES: dict = {
    "general": {"positionEncodings": ["utf-16"]},
    "workspace": {"configuration": True, "workspaceFolders": True},
    "window": {"workDoneProgress": True},
    "textDocument": {
        "synchronization": {"dynamicRegistration": False, "didSave": False},
        "declaration": dict(_LINK),
        "definition": dict(_LINK),
        "typeDefinition": dict(_LINK),
        "hover": {"dynamicRegistration": False, "contentFormat": ["markdown", "plaintext"]},
    },
}

SETTINGS: dict = {"python": {"analysis": {"diagnosticMode": "openFilesOnly",
                                          "useLibraryCodeForTypes": True}}}

_REMOVED_ENV = ("VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYTHONPATH", "PYTHONHOME",
                "PYRIGHT_PYTHON_FORCE_VERSION", "PYRIGHT_PYTHON_PYLANCE_VERSION")
_LOG = "window/logMessage"
_PROGRESS = "$/progress"
_READY_RE = re.compile(r"Found \d+ source files?\b|No source files found")
_VERSION_RE = re.compile(r"Pyright language server (\S+) starting")
_PY_BLOCK_RE = re.compile(r"```python[^\n]*\n(.*?)(?:\n```|\Z)", re.S)


def clean_env(base: Mapping[str, str]) -> dict[str, str]:
    """Server environment: interpreter variables removed (§3.6), plus the two
    pyright-python overrides that would make the wrapper download another pyright."""
    return {k: v for k, v in base.items() if k not in _REMOVED_ENV}


def config_answer(section: str, scope_uri: str | None) -> Any:
    """workspace/configuration answer for one item: SETTINGS walked along the dotted section."""
    node: Any = SETTINGS
    for part in section.split(".") if section else ():
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def hover_first_line(result: Any) -> str | None:
    """First line inside the first ```python block of a hover result, stripped."""
    if not isinstance(result, dict):
        return None
    contents = result.get("contents")
    parts = contents if isinstance(contents, list) else [contents]
    texts = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict) and part.get("language") == "python":
            texts.append("```python\n" + str(part.get("value", "")) + "\n```")
        elif isinstance(part, dict):
            texts.append(str(part.get("value", "")))
    match = _PY_BLOCK_RE.search("\n".join(texts))
    if match is None:
        return None
    first = match.group(1).split("\n", 1)[0].strip()
    return first or None


def _locations(result: Any) -> list[Location]:
    items = result if isinstance(result, list) else ([result] if result else [])
    out: list[Location] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "targetUri" in item:
            uri = item.get("targetUri")
            rng = item.get("targetSelectionRange") or item.get("targetRange")
        else:
            uri = item.get("uri")
            rng = item.get("range")
        if not uri or not rng:
            continue
        try:
            path = os.path.realpath(uri_to_path(uri))
        except ValueError:
            continue
        loc = (path, rng["start"]["line"], rng["start"]["character"],
               rng["end"]["line"], rng["end"]["character"])
        if loc not in out:
            out.append(loc)
    return out


def _position(path: str, line0: int, col0: int) -> dict:
    return {"textDocument": {"uri": path_to_uri(path)},
            "position": {"line": line0, "character": col0}}


def _is_version_line(params: Any) -> bool:
    return bool(_VERSION_RE.search(params["message"]))


def _is_ready_line(params: Any) -> bool:
    return bool(_READY_RE.search(params["message"]))


def _is_progress_end(params: Any) -> bool:
    return params["value"]["kind"] == "end"


class PyrightSession:
    """One pyright-langserver process for one session group."""

    def __init__(self, group: SessionGroup, *, command: list[str], index_timeout: float,
                 request_timeout: float, base_env: Mapping[str, str] | None = None) -> None:
        self.group = group
        self.version: str | None = None
        self._command = list(command)
        self._index_timeout = index_timeout
        self._open: set[str] = set()
        self._client = LspClient(
            self._command, cwd=group.config_dir, config_answer=config_answer,
            default_timeout=request_timeout, watch_notifications={_LOG, _PROGRESS},
            workspace_folders=[group.config_dir],
            env=clean_env(os.environ if base_env is None else base_env))

    @property
    def is_alive(self) -> bool:
        return self._client.is_alive

    async def start(self) -> None:
        """Launch, initialize and wait for readiness; on failure the process is stopped and the error re-raised."""
        try:
            await self._client.start()
        except OSError as e:
            raise LspConnectionError(f"cannot start {self._command[0]!r}: {e}") from e
        waiters = [asyncio.ensure_future(self._client.wait_notification(
                       _LOG, pred, self._index_timeout))
                   for pred in (_is_version_line, _is_ready_line)]
        waiters.append(asyncio.ensure_future(self._client.wait_notification(
            _PROGRESS, _is_progress_end, self._index_timeout)))
        version, found, progress = waiters
        try:
            root = self.group.config_dir
            await self._client.request("initialize", {
                "processId": os.getpid(),
                "clientInfo": {"name": "codedoc-python"},
                "rootUri": path_to_uri(root),
                "workspaceFolders": [{"uri": path_to_uri(root),
                                      "name": os.path.basename(root.rstrip("/"))}],
                "capabilities": CLIENT_CAPABILITIES,
            }, timeout=self._index_timeout)
            await self._client.notify("initialized", {})
            await _first_success([found, progress])
            if version.done() and not version.cancelled() and version.exception() is None:
                self.version = _VERSION_RE.search(version.result()["message"]).group(1)
        except BaseException:
            await self.stop()
            raise
        finally:
            for task in waiters:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def stop(self) -> None:
        self._open.clear()
        await self._client.stop()

    async def open(self, path: str, text: str) -> None:
        if path in self._open:
            return
        await self._client.notify("textDocument/didOpen", {"textDocument": {
            "uri": path_to_uri(path), "languageId": "python", "version": 1, "text": text}})
        self._open.add(path)

    async def close(self, path: str) -> None:
        if path not in self._open:
            return
        self._open.discard(path)
        await self._client.notify("textDocument/didClose",
                                  {"textDocument": {"uri": path_to_uri(path)}})

    async def definition(self, path: str, line0: int, col0: int) -> list[Location]:
        return _locations(await self._client.request(
            "textDocument/definition", _position(path, line0, col0)))

    async def type_definition(self, path: str, line0: int, col0: int) -> list[Location]:
        return _locations(await self._client.request(
            "textDocument/typeDefinition", _position(path, line0, col0)))

    async def hover(self, path: str, line0: int, col0: int) -> str | None:
        return hover_first_line(await self._client.request(
            "textDocument/hover", _position(path, line0, col0)))


async def _first_success(tasks: list[asyncio.Future]) -> Any:
    pending = set(tasks)
    error: BaseException | None = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.exception() is None:
                return task.result()
            error = task.exception()
    assert error is not None
    raise error
