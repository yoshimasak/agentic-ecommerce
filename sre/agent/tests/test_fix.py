import json
from pathlib import Path

import pytest
from evidence_fakes import INCIDENT_ID
from fakes import (
    ISSUE,
    MAIN_SHA,
    PR_NUMBER,
    FakeClock,
    FakeRunner,
    FakeSandbox,
    incident_doc,
    make_tiny_repo,
    make_world,
)

from sre_agent import workspace
from sre_agent.fix import affected_projects, host_test_command, run_fix, run_tests
from sre_agent.render import TestRun
from sre_agent.sandbox import ExecResult

DRILL_EVIDENCE = (
    Path(__file__).resolve().parents[2]
    / "intake"
    / "drills"
    / "fix_drill_evidence.json"
)
TITLE = "解約の FAQ に回帰テストを追加"


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


def new_file_patch(*paths: str) -> str:
    """A patch that adds a two-line test file at each of *paths*."""
    return "".join(
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "index 0000000..e5c8e5b\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_cancel_answer():\n"
        "+    assert True\n"
        for path in paths
    )


def fix_draft(**overrides) -> dict:
    draft = {
        "title": TITLE,
        "summary_ja": "VIP 会員の獲得ポイントがキャンペーン倍率の参照で 0 にならないことを確かめるテストを追加しました。",
        "files": ["shop/api/tests/test_loyalty_points.py"],
        "tests_run": ["python -m pytest -q tests/test_loyalty_points.py"],
        "risk_ja": "テストの追加だけで、本番コードは変わりません。",
        "no_change_reason_ja": None,
    }
    draft.update(overrides)
    return draft


def fix_incident() -> dict:
    """An investigated incident on issue 3 whose fix is queued as attempt 1."""
    evidence = json.loads(DRILL_EVIDENCE.read_text(encoding="utf-8"))
    return incident_doc(
        issue_number=ISSUE,
        issue_url=f"https://github.com/yoshimasak/agentic-ecommerce/issues/{ISSUE}",
        investigation={"status": "done"},
        evidence={"draft": evidence, "checks": []},
        fix={"status": "queued", "attempt": 1, "requested_by": "yoshimasak"},
    )


async def fix(world):
    return await run_fix(INCIDENT_ID, 1, world.deps, world.settings)


def fix_world(tmp_path, *, draft=None, sandbox=None, clock=None):
    return make_world(
        tmp_path,
        [fix_incident()],
        runner=FakeRunner(draft or fix_draft()),
        sandbox=sandbox
        or FakeSandbox(patch=new_file_patch("shop/api/tests/test_loyalty_points.py")),
        clock=clock,
    )


@pytest.mark.anyio
async def test_fix_happy_path_opens_pr_and_comments(tmp_path):
    world = fix_world(tmp_path)

    outcome = await fix(world)

    (pr,) = [c[1] for c in world.orchestrator.calls if c[0] == "create_pull_request"]
    assert pr.base_sha == MAIN_SHA
    assert pr.patch == world.sandbox.patch
    assert pr.title == TITLE  # bare: the orchestrator adds "fix: "
    assert (pr.incident_id, pr.issue_number) == (INCIDENT_ID, ISSUE)
    assert pr.body.startswith("> [!CAUTION]")
    started, opened = world.orchestrator.comments()
    assert "修正案の作成を開始しました" in started
    assert f"修正PRを作成しました: #{PR_NUMBER}" in opened
    assert world.cloner.calls == [("yoshimasak/agentic-ecommerce", MAIN_SHA)]
    ((command, _, timeout_s),) = world.sandbox.test_commands()
    assert command == host_test_command("shop/api", world.sandbox.ws.repo)
    assert timeout_s == 240
    (spec,) = world.runner.specs
    assert (spec.mode, spec.mcp_servers, spec.timeout_s) == ("fix", [], 1080)
    assert [t.__name__ for t in spec.tools] == ["run_in_sandbox"]
    run = world.store.docs[INCIDENT_ID]["fix"]
    assert (run["status"], run["pr_number"], run["draft"]) == ("done", PR_NUMBER, False)
    assert (outcome.status, outcome.pr_number, outcome.reason) == (
        "done",
        PR_NUMBER,
        None,
    )
    assert world.sandbox.closed
    assert not world.sandbox.ws.root.exists()


@pytest.mark.anyio
async def test_tests_failing_blocks_pr(tmp_path):
    output = "\n".join(f"line {n}" for n in range(80)) + "\nFAILED tests/test_api.py"
    sandbox = FakeSandbox(
        patch=new_file_patch("shop/api/tests/test_loyalty_points.py"),
        results={"pytest": ExecResult(1, output, "", 900, False)},
    )
    world = fix_world(tmp_path, sandbox=sandbox)

    outcome = await fix(world)

    assert "create_pull_request" not in world.orchestrator.names()
    failed = world.orchestrator.comments()[-1]
    assert "修正案を作成できませんでした（理由: tests_failed）。" in failed
    assert "FAILED tests/test_api.py" in failed
    assert "line 29" not in failed  # only the last 50 lines
    run = world.store.docs[INCIDENT_ID]["fix"]
    assert (run["status"], run["error"]) == ("failed", "tests_failed")
    assert (outcome.status, outcome.reason) == ("failed", "tests_failed")


@pytest.mark.anyio
async def test_test_budget_caps_total_time(tmp_path):
    projects = ["shop/worker", "shop/web", "shop/api"]
    repo = tmp_path / "repo"
    clock = FakeClock()
    sandbox = FakeSandbox(clock=clock, seconds_per_test=200)

    runs = run_tests(
        sandbox,
        projects,
        repo,
        budget_s=420,
        per_project_s=240,
        clock=lambda: clock().timestamp(),
    )

    assert [c[2] for c in sandbox.test_commands()] == [240, 220]
    assert runs[2] == TestRun(
        "shop/api",
        host_test_command("shop/api", repo),
        124,
        "test budget exhausted",
    )

    clock = FakeClock()
    patch = new_file_patch(*(f"{p}/tests/test_budget.py" for p in projects))
    sandbox = FakeSandbox(patch=patch, clock=clock, seconds_per_test=200)
    world = fix_world(tmp_path / "flow", sandbox=sandbox, clock=clock)

    outcome = await fix(world)

    tests = sandbox.test_commands()
    assert [c[2] for c in tests] == [240, 220]
    # Sorted by affected_projects, shop/worker comes last and never starts.
    assert not any("/shop/worker &&" in c[0] for c in tests)
    assert (outcome.status, outcome.reason) == ("failed", "tests_timeout")
    failed = world.orchestrator.comments()[-1]
    assert "（理由: tests_timeout）" in failed
    assert "test budget exhausted" in failed
    assert "create_pull_request" not in world.orchestrator.names()


@pytest.mark.anyio
async def test_forbidden_path_blocks_pr_before_orchestrator(tmp_path):
    sandbox = FakeSandbox(
        patch=new_file_patch(
            "shop/api/tests/test_loyalty_points.py", ".github/workflows/ci.yml"
        )
    )
    world = fix_world(tmp_path, sandbox=sandbox)

    outcome = await fix(world)

    assert "create_pull_request" not in world.orchestrator.names()
    assert sandbox.test_commands() == []
    failed = world.orchestrator.comments()[-1]
    assert "（理由: patch_policy）" in failed
    assert ".github/workflows/ci.yml" in failed
    assert (outcome.status, outcome.reason) == ("failed", "patch_policy")


@pytest.mark.anyio
async def test_no_change_reason_comments_and_finishes(tmp_path):
    reason = "設定値の問題で、\nコードの変更は不要です"
    world = fix_world(
        tmp_path,
        draft=fix_draft(no_change_reason_ja=reason, files=[]),
        sandbox=FakeSandbox(patch=""),
    )

    outcome = await fix(world)

    assert "create_pull_request" not in world.orchestrator.names()
    notice = world.orchestrator.comments()[-1]
    assert (
        "コード修正は不要と判断しました: 設定値の問題で、 コードの変更は不要です"
        in notice
    )
    run = world.store.docs[INCIDENT_ID]["fix"]
    assert (run["status"], run["pr_number"]) == ("done", None)
    assert (outcome.status, outcome.pr_number) == ("no_change", None)

    empty = fix_world(tmp_path / "empty", sandbox=FakeSandbox(patch=""))

    outcome = await fix(empty)

    assert (outcome.status, outcome.reason) == ("failed", "empty_patch")
    assert "（理由: empty_patch）" in empty.orchestrator.comments()[-1]


def test_affected_projects_and_test_command(tmp_path):
    make_tiny_repo(tmp_path / "repo")
    repo = tmp_path / "repo"

    assert affected_projects(
        [
            "shop/api/src/shop_api/config.py",
            "shop/api/tests/test_x.py",
            "shop/data/catalog/tiers.txt",
        ],
        repo,
    ) == ["shop/api"]
    assert affected_projects(["shop/common/src/shop_common/logging.py"], repo) == [
        "shop/api",
        "shop/common",
        "shop/web",
        "shop/worker",
    ]
    assert affected_projects(["shop/data/catalog/tiers.txt"], repo) == []
    assert host_test_command("shop/api", Path("/w/r/repo")) == (
        "cd /w/r/repo/shop/api && PYTHONPATH=src:../common/src python -m pytest"
        ' -m "not integration" -q -p no:cacheprovider'
    )
