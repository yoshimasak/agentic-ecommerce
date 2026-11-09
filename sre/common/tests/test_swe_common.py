"""SWE エージェント向け共通ライブラリ（markers / patch_policy / swe_tasks）の単体テスト。"""

from datetime import UTC, datetime, timedelta

import pytest
from sre_common.markers import (
    issue_from_swe_branch,
    issue_from_swe_task_id,
    swe_branch_for,
    swe_marker,
    swe_task_id,
)
from sre_common.patch_policy import check_pyproject_toml
from sre_common.swe_tasks import InMemorySweTaskStore, SweRejection, SweTaskTicket


VALID_PYPROJECT = """\
[project]
name = "shop-api"
version = "0.1.0"
requires-python = ">=3.12,<3.14"
dependencies = [
    "fastapi>=0.115.0",
    "humanize>=4.9.0",
    "pydantic[email]>=2.0",
    "shop-common",
]

[dependency-groups]
dev = [
    "pytest>=8.3.0",
]

[tool.uv.sources]
shop-common = { path = "../common" }

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""


def test_swe_markers_and_branches():
    assert swe_task_id(42) == "swe-issue-42"
    assert issue_from_swe_task_id("swe-issue-42") == 42
    assert issue_from_swe_task_id("swe-issue-0") is None
    assert issue_from_swe_task_id("inc-20261109-000000-abcdef") is None

    assert swe_branch_for(42) == "swe-agent/issue-42"
    assert issue_from_swe_branch("swe-agent/issue-42") == 42
    assert issue_from_swe_branch("sre-agent/inc-20261109-000000-abcdef") is None
    assert swe_marker("swe-issue-42", "notice") == (
        "<!-- swe-agent task=swe-issue-42 kind=notice -->"
    )

    with pytest.raises(ValueError, match="issue_number"):
        swe_task_id(0)


def test_check_pyproject_toml_allows_pypi_and_blocks_unsafe_specs():
    assert check_pyproject_toml(VALID_PYPROJECT, path="shop/api/pyproject.toml") == []

    # shop/<pkg>/pyproject.toml 以外のパスは拒否
    assert check_pyproject_toml(VALID_PYPROJECT, path="pyproject.toml") == [
        "pyproject not allowed at path: pyproject.toml"
    ]

    # URL / git+ / file: 依存は拒否
    for bad_dep in (
        "evil @ https://evil.example/pkg.whl",
        "git+https://github.com/evil/repo.git",
        "evil @ file:///etc/passwd",
        "../outside",
    ):
        bad_toml = VALID_PYPROJECT.replace('"humanize>=4.9.0",', f'"{bad_dep}",')
        violations = check_pyproject_toml(bad_toml, path="shop/api/pyproject.toml")
        assert any("disallowed dependency specifier" in v for v in violations), bad_dep

    # カスタムビルドバックエンドへの書き換えを拒否
    custom_backend = VALID_PYPROJECT.replace("hatchling.build", "setuptools.build_meta")
    assert check_pyproject_toml(custom_backend, path="shop/api/pyproject.toml") == [
        "invalid build-system in shop/api/pyproject.toml: must remain hatchling.build"
    ]

    # tool.uv.sources による外部パス差し替えを拒否
    hijacked_source = VALID_PYPROJECT.replace('"../common"', '"../../../sre/common"')
    violations = check_pyproject_toml(hijacked_source, path="shop/api/pyproject.toml")
    assert any("disallowed tool.uv.sources" in v for v in violations)


def test_swe_task_store_deduplicates_label_burst_and_allows_comment_rerun():
    now = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)
    clock_now = [now]
    store = InMemorySweTaskStore(clock=lambda: clock_now[0])

    # 1. 初回ラベル付与（opened）でチケット発行
    first = store.request_implement(
        issue_number=10,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/10",
        requested_by="yoshimasak",
        trigger_source="label",
    )
    assert first == SweTaskTicket(task_id="swe-issue-10", issue_number=10, attempt=1)

    # 2. 直後に届く labeled イベントは already_active として静かにスキップ
    dup_label = store.request_implement(
        issue_number=10,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/10",
        requested_by="yoshimasak",
        trigger_source="label",
    )
    assert dup_label == SweRejection("already_active", "swe-issue-10", None)

    # 3. 実行中に /implement コメントが来た場合は in_progress を返す
    assert store.claim_run("swe-issue-10", 1, lease_s=120) == "claimed"
    while_running = store.request_implement(
        issue_number=10,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/10",
        requested_by="yoshimasak",
        trigger_source="comment",
    )
    assert while_running == SweRejection("in_progress", "swe-issue-10", None)

    # 4. 完了後: ラベル再付与は already_done でスキップし、/implement コメントは attempt=2 を開始
    clock_now[0] = now + timedelta(seconds=45)
    store.finish_run(
        "swe-issue-10",
        1,
        "done",
        {"pr_number": 55, "pr_url": "https://github.com/x/y/pull/55", "draft": True},
    )
    after_done_label = store.request_implement(
        issue_number=10,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/10",
        requested_by="yoshimasak",
        trigger_source="label",
    )
    assert after_done_label == SweRejection("already_done", "swe-issue-10", 55)

    rerun = store.request_implement(
        issue_number=10,
        issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/10",
        requested_by="yoshimasak",
        trigger_source="comment",
    )
    assert rerun == SweTaskTicket(task_id="swe-issue-10", issue_number=10, attempt=2)
