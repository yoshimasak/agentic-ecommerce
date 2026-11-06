"""Real-pyright tests for lsp_client and py_session (run with -m lsp)."""

import asyncio
import json
import os
import unicodedata

import pytest

from tests import pyright_captures as captures
from graph_generator.lsp_client import path_to_uri, uri_to_path
from graph_generator.py_model import Env, SessionGroup
from graph_generator.py_session import PyrightSession

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "pyright", "1.1.414")


def _session(config_dir: str) -> PyrightSession:
    env = Env(prefix=os.path.join(os.path.dirname(config_dir), "empty-env-3.12"), kind="empty",
              source="empty", python_version="3.12")
    group = SessionGroup(group_id="g1", env=env, python_version="3.12", units=["cap"],
                         exec_envs=[], config_dir=config_dir, files=[])
    return PyrightSession(group, command=captures.pyright_command(), index_timeout=120,
                          request_timeout=30)


@pytest.mark.lsp
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_definitions_resolve_under_space_hash_percent_and_japanese_paths(tmp_path, form):
    workdir = tmp_path / unicodedata.normalize(form, "作業 プロジェクト #2 50%")
    workdir.mkdir()
    root, config_dir = captures.build_project(str(workdir))
    main = os.path.join(root, "app", "main.py")
    text = captures.PROJECT["app/main.py"]

    async def body():
        session = _session(config_dir)
        await session.start()
        try:
            await session.open(main, text)
            func = await session.definition(main, *captures.position(text, "x = 合計(1, 2)", "合計"))
            meth = await session.definition(main, *captures.position(text, "z = y.合計(1, 2)", "合計"))
            hover = await session.hover(main, *captures.position(text, "z = y.合計", "y"))
            tdef = await session.type_definition(main, *captures.position(text, "z = y.合計", "y"))
            await session.close(main)
            return session.version, func, meth, hover, tdef
        finally:
            await session.stop()
    version, func, meth, hover, tdef = asyncio.run(body())
    target = os.path.realpath(os.path.join(root, "会計", "計算.py"))
    assert version == "1.1.414"
    assert func == [(target, 5, 4, 5, 6)]
    assert meth == [(target, 1, 8, 1, 10)]
    assert hover == "(variable) y: 計算機"
    assert tdef == [(target, 0, 6, 0, 9)]
    assert os.path.relpath(func[0][0], os.path.realpath(root)) == os.path.join("会計", "計算.py")
    assert unicodedata.is_normalized(form, func[0][0])
    assert uri_to_path(path_to_uri(func[0][0])) == func[0][0]


@pytest.mark.lsp
def test_pyright_captures_match_frozen_fixtures(tmp_path):
    data = asyncio.run(captures.capture(captures.pyright_command(), str(tmp_path)))
    for name in ("hover_forms", "locations"):
        with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as f:
            frozen = json.load(f)
        assert data[name] == frozen, f"re-capture {name}: tests/pyright_captures.py --write"
