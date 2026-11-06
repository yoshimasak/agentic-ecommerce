"""Unit tests for graph_generator.py_session against the scripted fake server."""

import asyncio
import json
import os
import sys

import pytest

from graph_generator.lsp_client import LspConnectionError, LspTimeout, path_to_uri
from graph_generator.py_model import Env, SessionGroup
from graph_generator.py_session import (
    CLIENT_CAPABILITIES,
    SETTINGS,
    PyrightSession,
    clean_env,
    config_answer,
    hover_first_line,
)

FAKE = os.path.join(os.path.dirname(__file__), "fake_lsp_server.py")
READY = ["Pyright language server 1.1.414 starting", "Found 2 source files"]


def run(coro):
    return asyncio.run(coro)


def make_session(tmp_path, script=None, *, request_timeout=5.0, index_timeout=5.0,
                 base_env=None, config_name="out dir #1/lsp/g1 会計", command=None):
    config_dir = tmp_path / config_name
    config_dir.mkdir(parents=True)
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps(script or {}), encoding="utf-8")
    env = Env(prefix=str(tmp_path / "empty-env-3.12"), kind="empty", source="empty",
              python_version="3.12")
    group = SessionGroup(group_id="g1", env=env, python_version="3.12", units=["u"],
                         exec_envs=[], config_dir=str(config_dir), files=[])
    return PyrightSession(group, command=command or [sys.executable, FAKE, str(script_path)],
                          index_timeout=index_timeout, request_timeout=request_timeout,
                          base_env=dict(os.environ) if base_env is None else base_env)


async def fake_state(session):
    return await session._client.request("fake/state", None)


def loc_json(path, line, col, end_col):
    return {"uri": path_to_uri(path),
            "range": {"start": {"line": line, "character": col},
                      "end": {"line": line, "character": end_col}}}


def test_clean_env_removes_interpreter_and_pyright_override_variables():
    base = {"PATH": "/usr/bin", "HOME": "/home/x", "VIRTUAL_ENV": "/v", "CONDA_PREFIX": "/c",
            "CONDA_DEFAULT_ENV": "base", "PYTHONPATH": "/p", "PYTHONHOME": "/h",
            "PYRIGHT_PYTHON_FORCE_VERSION": "latest", "PYRIGHT_PYTHON_PYLANCE_VERSION": "1"}
    assert clean_env(base) == {"PATH": "/usr/bin", "HOME": "/home/x"}
    assert "VIRTUAL_ENV" in base


@pytest.mark.parametrize("section, expected", [
    ("python", {"analysis": {"diagnosticMode": "openFilesOnly", "useLibraryCodeForTypes": True}}),
    ("python.analysis", {"diagnosticMode": "openFilesOnly", "useLibraryCodeForTypes": True}),
    ("python.analysis.diagnosticMode", "openFilesOnly"),
    ("python.analysis.useLibraryCodeForTypes", True),
    ("python.pythonPath", None),
    ("pyright", None),
    ("", SETTINGS),
])
def test_config_answer_walks_dotted_sections(section, expected):
    assert config_answer(section, "file:///ws") == expected


def test_capabilities_declare_declaration_links_and_markdown_hover():
    td = CLIENT_CAPABILITIES["textDocument"]
    assert td["declaration"]["linkSupport"] is True
    assert td["definition"]["linkSupport"] is True
    assert td["typeDefinition"]["linkSupport"] is True
    assert td["hover"]["contentFormat"][0] == "markdown"
    assert CLIENT_CAPABILITIES["workspace"]["configuration"] is True
    assert CLIENT_CAPABILITIES["window"]["workDoneProgress"] is True


def test_start_uses_config_dir_as_root_cwd_and_only_workspace_folder(tmp_path):
    base_env = {**os.environ, "VIRTUAL_ENV": "/v", "PYTHONPATH": "/p", "KEEP_ME": "yes"}
    session = make_session(tmp_path, {"logs": READY, "log_delay": 0.02}, base_env=base_env)
    config_dir = session.group.config_dir

    async def body():
        await session.start()
        try:
            assert session.version == "1.1.414"
            assert session.is_alive
            return await fake_state(session)
        finally:
            await session.stop()
    state = run(body())
    init = state["initialize"]
    assert init["rootUri"] == path_to_uri(config_dir)
    assert "%20%231" in init["rootUri"] and "%E4%BC%9A" in init["rootUri"]
    assert init["workspaceFolders"] == [{"uri": path_to_uri(config_dir), "name": "g1 会計"}]
    assert init["capabilities"] == CLIENT_CAPABILITIES
    assert init["processId"] == os.getpid()
    assert state["cwd"] == config_dir
    assert state["env"]["VIRTUAL_ENV"] is None and state["env"]["PYTHONPATH"] is None
    assert state["env"]["KEEP_ME"] == "yes"
    assert state["config"] == [
        {"section": "python", "answer": SETTINGS["python"]},
        {"section": "python.analysis", "answer": SETTINGS["python"]["analysis"]},
        {"section": "pyright", "answer": None}]
    assert state["replies"] == {m: {"result": None, "error": None} for m in (
        "client/registerCapability", "window/workDoneProgress/create",
        "workspace/diagnostic/refresh", "bogus/serverRequest")}
    assert not session.is_alive


@pytest.mark.parametrize("logs, progress_end, version", [
    (["Pyright language server 1.1.414 starting", "Found 1 source file"], False, "1.1.414"),
    (["Pyright language server 1.1.414 starting", "No source files found."], False, "1.1.414"),
    (["Pyright language server 1.1.414 starting"], True, "1.1.414"),
    (["Found 12 source files"], False, None),
])
def test_readiness_forms_and_version_parse(tmp_path, logs, progress_end, version):
    session = make_session(tmp_path, {"logs": logs, "progress_end": progress_end})

    async def body():
        await session.start()
        try:
            return session.version
        finally:
            await session.stop()
    assert run(body()) == version


def test_readiness_timeout_raises_and_stops_the_server(tmp_path):
    session = make_session(tmp_path, {"logs": ["Pyright language server 1.1.414 starting"]},
                           index_timeout=0.5)

    async def body():
        with pytest.raises(LspTimeout):
            await session.start()
        assert not session.is_alive
    run(body())


def test_start_with_missing_command_raises_connection_error(tmp_path):
    session = make_session(tmp_path, command=[str(tmp_path / "no-such-pyright-langserver"), "--stdio"])

    async def body():
        with pytest.raises(LspConnectionError):
            await session.start()
    run(body())


def test_open_and_close_send_each_notification_once(tmp_path):
    session = make_session(tmp_path, {"logs": READY})
    path = str(tmp_path / "proj #1" / "会計" / "計算.py")

    async def body():
        await session.start()
        try:
            await session.open(path, "x = 1\n")
            await session.open(path, "x = 1\n")
            await session.close(path)
            await session.close(path)
            return await fake_state(session)
        finally:
            await session.stop()
    state = run(body())
    assert state["opened"] == [path]
    assert state["closed"] == [path]
    assert state["texts"][path] == "x = 1\n"


def test_definition_returns_realpath_locations_from_both_result_shapes(tmp_path):
    real_dir = tmp_path / "real 会計"
    real_dir.mkdir()
    target = real_dir / "計算.py"
    target.write_text("def f():\n    pass\n", encoding="utf-8")
    link_dir = tmp_path / "link #2"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    caller = str(tmp_path / "main.py")
    link = {"targetUri": path_to_uri(str(link_dir / "計算.py")),
            "targetRange": {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 8}},
            "targetSelectionRange": {"start": {"line": 0, "character": 4},
                                     "end": {"line": 0, "character": 5}}}
    answers = [
        {"method": "textDocument/definition", "path": caller, "line": 2, "character": 4,
         "result": [loc_json(str(link_dir / "計算.py"), 0, 4, 5), link,
                    {"uri": "untitled:Untitled-1", "range": link["targetRange"]}]},
        {"method": "textDocument/definition", "path": caller, "line": 3, "character": 0,
         "result": loc_json(str(target), 0, 4, 5)},
    ]
    session = make_session(tmp_path, {"logs": READY, "answers": answers})

    async def body():
        await session.start()
        try:
            before_open = await session.definition(caller, 2, 4)
            await session.open(caller, "")
            many = await session.definition(caller, 2, 4)
            single = await session.definition(caller, 3, 0)
            nothing = await session.definition(caller, 9, 9)
            return before_open, many, single, nothing
        finally:
            await session.stop()
    before_open, many, single, nothing = run(body())
    expected = (os.path.realpath(str(target)), 0, 4, 0, 5)
    assert before_open == []
    assert many == [expected]
    assert single == [expected]
    assert nothing == []


@pytest.mark.parametrize("value, first", [
    ("```python\n(variable) y: 計算機\n```\n---\ndoc", "(variable) y: 計算機"),
    ("```python\n(function) def 合計(\n    a: int,\n    b: int\n) -> int\n```", "(function) def 合計("),
    ("```python\n  class Registry()  \n```", "class Registry()"),
    ("plain text, no code block", None),
    ("```python\n\n```", None),
])
def test_hover_first_line_of_markdown(value, first):
    assert hover_first_line({"contents": {"kind": "markdown", "value": value}}) == first


def test_hover_first_line_of_other_content_shapes():
    assert hover_first_line(None) is None
    assert hover_first_line({"contents": "```python\n(module) os\n```"}) == "(module) os"
    assert hover_first_line({"contents": [{"language": "python", "value": "(type) R = Registry"},
                                          "doc"]}) == "(type) R = Registry"


def test_type_definition_and_hover_requests(tmp_path):
    caller = str(tmp_path / "main.py")
    cls_file = str(tmp_path / "m.py")
    answers = [
        {"method": "textDocument/typeDefinition", "path": caller, "line": 3, "character": 0,
         "result": [loc_json(cls_file, 0, 6, 9)]},
        {"method": "textDocument/hover", "path": caller, "line": 3, "character": 0,
         "result": {"contents": {"kind": "markdown", "value": "```python\n(variable) y: C\n```"}}},
    ]
    session = make_session(tmp_path, {"logs": READY, "answers": answers})

    async def body():
        await session.start()
        try:
            await session.open(caller, "")
            return (await session.type_definition(caller, 3, 0),
                    await session.hover(caller, 3, 0),
                    await session.hover(caller, 5, 0))
        finally:
            await session.stop()
    tdef, hover, missing = run(body())
    assert tdef == [(os.path.realpath(cls_file), 0, 6, 0, 9)]
    assert hover == "(variable) y: C"
    assert missing is None


def test_request_timeout_raises_lsp_timeout_and_session_survives(tmp_path):
    caller = str(tmp_path / "main.py")
    answers = [{"method": "textDocument/definition", "path": caller, "line": 0, "character": 0,
                "result": None, "delay": 1.0},
               {"method": "textDocument/definition", "path": caller, "line": 1, "character": 0,
                "result": [loc_json(caller, 0, 0, 1)]}]
    session = make_session(tmp_path, {"logs": READY, "answers": answers}, request_timeout=0.2)

    async def body():
        await session.start()
        try:
            await session.open(caller, "")
            with pytest.raises(LspTimeout):
                await session.definition(caller, 0, 0)
            assert session.is_alive
            return await session.definition(caller, 1, 0)
        finally:
            await session.stop()
    assert run(body()) == [(os.path.realpath(caller), 0, 0, 0, 1)]


def test_crash_raises_connection_error_and_marks_session_dead(tmp_path):
    caller = str(tmp_path / "main.py")
    session = make_session(tmp_path, {"logs": READY,
                                      "crash_on": {"method": "textDocument/definition", "after": 1}})

    async def body():
        await session.start()
        try:
            await session.open(caller, "")
            assert await session.definition(caller, 0, 0) == []
            with pytest.raises(LspConnectionError):
                await session.definition(caller, 0, 0)
            assert not session.is_alive
        finally:
            await session.stop()
    run(body())
