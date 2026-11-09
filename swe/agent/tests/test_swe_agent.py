"""SWE Agent パッケージ（config / deps_sync / implement / skills / definition）の単体テスト。"""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sre_common.github import GitHubClient
from sre_common.orchestrator_api import OrchestratorClient
from sre_common.swe_tasks import InMemorySweTaskStore

from swe_agent import sandbox as sandbox_mod
from swe_agent.config import Settings, load_settings
from swe_agent.definition import DEFAULT_DIR, main as definition_main
from swe_agent.deps_sync import DependencySyncError, sync_workspace_dependencies
from swe_agent.implement import SweDeps, run_implement
from swe_agent.main import create_app
from swe_agent.mcp import ReaderToken
from swe_agent.runner import AgentRun, RunSpec
from swe_agent.sandbox import ExecResult, Workspace, prepare_workspace

REPO = "yoshimasak/agentic-ecommerce"
BASE_SHA = "1" * 40
HEAD_SHA = "2" * 40
NOW = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)
SECRET_CANARY = "test-read-token-canary"
READER_CANARY = "ya29.secret-canary"


@pytest.fixture(autouse=True)
def isolated_harness_root(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_mod, "HARNESS_DATA_ROOT", tmp_path / "swe-harness")


def test_load_settings_defaults_and_modes():
    env = {
        "GOOGLE_CLOUD_PROJECT": "demo-proj",
        "READER_SA_EMAIL": "sre-reader@demo-proj.iam.gserviceaccount.com",
        "ORCHESTRATOR_URL": "https://orch.test",
        "GITHUB_READ_TOKEN": SECRET_CANARY,
    }
    s = load_settings(env)
    assert s.model_location == "global"
    assert s.model_name == "gemini-3.8-flash"
    assert (
        s.knowledge_database
        == "projects/demo-proj/instances/sre-knowledge/databases/shop-graph"
    )
    assert SECRET_CANARY not in repr(s)

    tokyo = load_settings({**env, "MODEL_MODE": "tokyo"})
    assert (tokyo.model_location, tokyo.model_name) == (
        "asia-northeast1",
        "gemini-3.5-flash",
    )


def test_sync_workspace_dependencies_installs_wheels_only_and_rejects_bad_toml(tmp_path):
    ws = prepare_workspace(tmp_path / "ws", "sync-test")
    base_venv = tmp_path / "base-venv"
    (base_venv / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    (base_venv / "bin").mkdir(parents=True)
    (base_venv / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")

    api_dir = ws.repo / "shop" / "api"
    api_dir.mkdir(parents=True)
    (api_dir / "pyproject.toml").write_text(
        '[project]\nname = "shop-api"\nversion = "0.1.0"\n'
        'dependencies = ["fastapi>=0.115.0", "humanize>=4.9.0", "shop-common"]\n'
        '[tool.uv.sources]\nshop-common = { path = "../common" }\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n',
        encoding="utf-8",
    )

    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        if cmd[:2] == ["uv", "venv"]:
            site = ws.venv / "lib" / "python3.12" / "site-packages"
            site.mkdir(parents=True, exist_ok=True)
            (ws.venv / "bin").mkdir(parents=True, exist_ok=True)
            (ws.venv / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    report = sync_workspace_dependencies(ws, base_venv=base_venv, run=fake_run)
    assert report.installed is True
    assert report.external_requirements == ["fastapi>=0.115.0", "humanize>=4.9.0"]
    install_cmd = commands[-1]
    assert "--only-binary" in install_cmd
    assert ":all:" in install_cmd
    assert "shop-common" not in install_cmd
    pth = ws.venv / "lib" / "python3.12" / "site-packages" / "_base_shop_venv.pth"
    assert str(base_venv / "lib" / "python3.12" / "site-packages") in pth.read_text()

    # 不正な URL 依存を追加した場合は uv 実行前に拒否する
    (api_dir / "pyproject.toml").write_text(
        '[project]\nname = "shop-api"\nversion = "0.1.0"\n'
        'dependencies = ["evil @ https://evil.invalid/pkg.whl"]\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n',
        encoding="utf-8",
    )
    before_count = len(commands)
    with pytest.raises(DependencySyncError, match="disallowed dependency"):
        sync_workspace_dependencies(ws, base_venv=base_venv, run=fake_run)
    assert len(commands) == before_count


class _FakeRunner:
    def __init__(self, output: dict | None = None, *, edit_fn=None, error=None):
        self.output = output
        self.edit_fn = edit_fn
        self.error = error
        self.specs: list[RunSpec] = []

    async def run(self, spec: RunSpec) -> AgentRun:
        self.specs.append(spec)
        if self.edit_fn is not None:
            self.edit_fn(spec.workspace)
        return AgentRun(
            output=self.output,
            text="",
            stop_reason="UNSPECIFIED",
            usage=None,
            tool_calls=8,
            sandbox_calls=2,
            calls_by_server={"spanner": 2, "builtin": 4, "host": 2},
            failed_calls=0,
            duration_s=12.5,
            error=self.error,
        )


class _LocalGitSandbox:
    """テスト用の実 git パッチ抽出＋疑似 pytest サンドボックス。"""

    def __init__(self, ws: Workspace, *, test_exit_code: int = 0):
        self.ws = ws
        self.test_exit_code = test_exit_code
        self.started = False
        self.closed = False
        self.commands: list[str] = []

    def start(self) -> None:
        self.started = True

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult:
        self.commands.append(command)
        if "git -C" in command and "diff --cached" in command:
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(self.ws.home),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "LC_ALL": "C",
            }
            done = subprocess.run(
                ["/bin/bash", "-c", command],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return ExecResult(done.returncode, done.stdout, done.stderr, 10, False)
        if "pytest" in command:
            out = "5 passed in 0.12s" if self.test_exit_code == 0 else "FAILED test_x.py"
            return ExecResult(self.test_exit_code, out, "", 20, False)
        return ExecResult(0, "", "", 5, False)

    def close(self) -> None:
        self.closed = True


def _seed_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(path.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "LC_ALL": "C",
    }

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@e", *args],
            cwd=path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    api_dir = path / "shop" / "api"
    (api_dir / "src" / "shop_api").mkdir(parents=True)
    (api_dir / "pyproject.toml").write_text(
        '[project]\nname = "shop-api"\nversion = "0.1.0"\ndependencies = ["fastapi>=0.115.0"]\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n',
        encoding="utf-8",
    )
    (api_dir / "src" / "shop_api" / "favorites.py").write_text(
        "FAVORITES_ENABLED = False\n", encoding="utf-8"
    )
    git("add", "-A")
    git("commit", "-q", "-m", "initial")
    return git("rev-parse", "HEAD")


@pytest.mark.anyio
async def test_run_implement_creates_swe_pr_and_redacts_secrets(tmp_path):
    origin = tmp_path / "origin"
    sha = _seed_git_repo(origin)

    comments_posted: list[tuple[int, str]] = []
    prs_created: list[dict] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == f"/repos/{REPO}/issues/18":
            return httpx.Response(
                200,
                json={
                    "number": 18,
                    "html_url": f"https://github.com/{REPO}/issues/18",
                    "title": "商品のお気に入り登録 API を追加したい",
                    "body": "会員がお気に入り商品を登録・取得できるようにしてください。",
                    "state": "open",
                },
            )
        if p == f"/repos/{REPO}/issues/18/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "user": {"login": "yoshimasak", "type": "User"},
                        "body": "GET と POST の両方をお願いします",
                        "created_at": "2026-11-09T00:50:00Z",
                    },
                    {
                        "user": {"login": "cymbal-bot[bot]", "type": "Bot"},
                        "body": "<!-- swe-agent task=swe-issue-18 kind=notice -->\nold",
                        "created_at": "2026-11-09T00:51:00Z",
                    },
                ],
            )
        if p == f"/repos/{REPO}/git/refs/heads/main":
            return httpx.Response(200, json={"object": {"sha": sha}})
        return httpx.Response(404)

    def orch_handler(request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        if request.url.path == "/v1/issues/18/comments":
            comments_posted.append((18, data["body"]))
            return httpx.Response(200, json={"id": 1, "url": "https://example/c/1"})
        if request.url.path == "/v1/pull-requests":
            prs_created.append(data)
            return httpx.Response(
                200,
                json={
                    "number": 77,
                    "url": f"https://github.com/{REPO}/pull/77",
                    "draft": True,
                    "branch": "swe-agent/issue-18",
                    "head_sha": HEAD_SHA,
                    "created": True,
                },
            )
        return httpx.Response(404)

    def edit_workspace(ws: Workspace) -> None:
        target = ws.repo / "shop" / "api" / "src" / "shop_api" / "favorites.py"
        target.write_text("FAVORITES_ENABLED = True\n", encoding="utf-8")

    draft_out = {
        "title": "商品お気に入り登録 API の追加",
        "summary_ja": f"お気に入り API を実装しました（token={SECRET_CANARY} / {READER_CANARY}）。",
        "design_notes_ja": "既存の shop_api ルーター構成に合わせて実装しました。",
        "files": ["shop/api/src/shop_api/favorites.py"],
        "added_dependencies": [],
        "tests_run": ["cd shop/api && pytest -q -> passed"],
        "risk_ja": "既存 API への破壊的変更はありません。",
        "cannot_implement_reason_ja": None,
    }

    store = InMemorySweTaskStore(clock=lambda: NOW)
    ticket = store.request_implement(
        issue_number=18,
        issue_url=f"https://github.com/{REPO}/issues/18",
        requested_by="yoshimasak",
        trigger_source="label",
    )
    sandboxes: list[_LocalGitSandbox] = []

    def make_sb(ws: Workspace) -> _LocalGitSandbox:
        sb = _LocalGitSandbox(ws)
        sandboxes.append(sb)
        return sb

    def clone_local(ws: Workspace, _repo: str, commit_sha: str) -> None:
        sandbox_mod.clone_for_run(
            ws, repo=REPO, sha=commit_sha, token="unused", remote_url=str(origin)
        )

    settings = Settings(
        google_cloud_project="demo-proj",
        reader_sa_email="sre-reader@demo-proj.iam.gserviceaccount.com",
        orchestrator_url="https://orch.test",
        github_read_token=SECRET_CANARY,
        workspace_root=str(tmp_path / "workspaces"),
        skills_dir=str(Path(__file__).resolve().parents[2] / "skills"),
    )
    deps = SweDeps(
        store=store,
        runner=_FakeRunner(draft_out, edit_fn=edit_workspace),
        orchestrator=OrchestratorClient(
            "https://orch.test",
            httpx.Client(transport=httpx.MockTransport(orch_handler)),
            lambda: "orch-tok",
        ),
        github=GitHubClient(
            REPO,
            SECRET_CANARY,
            httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
        knowledge=type(
            "_K", (), {"nearest_snapshot": lambda self, s: f"agentic-ecommerce@{s[:12]}", "predict_dims": lambda self: 768}
        )(),
        mint_token=lambda _s: ReaderToken(READER_CANARY, NOW + timedelta(hours=1)),
        sandbox_factory=make_sb,
        cloner=clone_local,
        venv_initializer=lambda ws, _b: ws.venv.mkdir(parents=True, exist_ok=True),
        clock=lambda: NOW,
    )

    app = create_app(deps, settings)
    client = TestClient(app)
    resp = client.post(
        "/tasks",
        json={
            "task_id": ticket.task_id,
            "issue_number": ticket.issue_number,
            "attempt": ticket.attempt,
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "done", "pr_number": 77}

    assert len(prs_created) == 1
    pr_req = prs_created[0]
    assert pr_req["agent_kind"] == "swe"
    assert pr_req["incident_id"] == "swe-issue-18"
    assert pr_req["issue_number"] == 18
    assert SECRET_CANARY not in pr_req["body"]
    assert READER_CANARY not in pr_req["body"]
    assert "[REDACTED]" in pr_req["body"]
    assert len(comments_posted) == 2
    assert "機能実装を開始しました" in comments_posted[0][1]
    assert "実装PRを作成しました: #77" in comments_posted[1][1]
    assert sandboxes[0].started and sandboxes[0].closed


def test_skills_and_managed_agent_definition(tmp_path):
    skills_dir = Path(__file__).resolve().parents[2] / "skills"
    for skill_name in ("feature-design", "feature-pr"):
        text = (skills_dir / skill_name / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\n")
        for heading in ("## いつ使うか", "## 手順", "## 根拠として集めるもの", "## 結論の基準"):
            assert heading in text, (skill_name, heading)

    out_dir = tmp_path / "defs"
    assert definition_main(["--write", str(out_dir)]) == 0
    assert (out_dir / "swe-developer.json").is_file()
    assert definition_main(["--check", str(out_dir)]) == 0
    assert DEFAULT_DIR.name == "agent-definitions"
