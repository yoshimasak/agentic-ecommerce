"""SWE エージェントの機能実装オーケストレーションフロー。

GitHub Issue の取得 → Spanner Graph スナップショット解決 → ワークスペース＆venv 準備 →
Antigravity SDK ハーネスによる設計・実装・テスト → ホスト側パッチ検証・依存同期・pytest 最終確認 →
sre-orchestrator 経由での Draft PR 作成・Issue 通知を一気通貫で実行する。
"""

import contextvars
import logging
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError
from shop_common import log_context
from shop_knowledge.incidents import nearest_snapshot
from sre_common.github import GitHubClient
from sre_common.markers import AGENT_MARKER, SWE_MARKER, swe_task_id
from sre_common.orchestrator_api import (
    OrchestratorClient,
    OrchestratorError,
    PullRequestCreate,
)
from sre_common.patch_policy import (
    SWE_MAX_BYTES,
    SWE_MAX_FILES,
    changed_paths,
    check_patch,
)
from sre_common.swe_tasks import SweTaskStore

from swe_agent.config import Settings, agent_secrets
from swe_agent.deps_sync import (
    DependencySyncError,
    ensure_workspace_venv,
    make_sync_dependencies_tool,
    sync_workspace_dependencies,
)
from swe_agent.mcp import (
    McpCredentials,
    ReaderToken,
    TokenLifetimeError,
    build_mcp_servers,
    build_specs,
)
from swe_agent.prompts import SweDraft, implement_prompt
from swe_agent.render import (
    MSG_SWE_CANNOT,
    MSG_SWE_FAILED,
    MSG_SWE_OPENED,
    MSG_SWE_STARTED,
    REDACTED,
    SWE_MODE_DRAFT,
    SWE_MODE_LABELLED,
    TestRun,
    fenced_detail,
    render_swe_pr_body,
    sanitize_agent_text,
    swe_comment_body,
)
from swe_agent.runner import IMPLEMENT_BUDGET, AgentRunner, RunSpec
from swe_agent.sandbox import (
    TIMEOUT_EXIT_CODE,
    ExecResult,
    NoSandbox,
    PatchError,
    Sandbox,
    cleanup,
     generate_patch,
    make_run_in_sandbox,
    prepare_workspace,
    Workspace,
)

logger = logging.getLogger(__name__)

TOKEN_MARGIN_S = 300
MIN_PROJECT_S = 30
BUDGET_EXHAUSTED = "test budget exhausted"
TEST_TAIL_LINES = 50
DETAIL_MAX_CHARS = 6000

PREDICT_DIMS_SQL = (
    "SELECT ARRAY_LENGTH(embeddings.values) AS dims "
    "FROM ML.PREDICT(MODEL HistoryEmbedding, "
    "(SELECT 'お気に入り商品機能の追加' AS content, 'RETRIEVAL_QUERY' AS task_type))"
)


class RunFailed(Exception):
    """実装フローが途中で停止した理由と補足詳細を保持する例外。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class KnowledgeReader(Protocol):
    def nearest_snapshot(self, sha: str) -> str | None: ...

    def predict_dims(self) -> int: ...


class SpannerKnowledgeReader:
    """Spanner Graph データベースから最新スナップショット名と埋め込み疎通を読むリーダ。"""

    def __init__(
        self,
        database: Any,
        *,
        nearest_fn: Callable[..., str | None] = nearest_snapshot,
    ) -> None:
        self.database = database
        self._nearest_fn = nearest_fn

    def nearest_snapshot(self, sha: str) -> str | None:
        return self._nearest_fn(self.database, sha)

    def predict_dims(self) -> int:
        with self.database.snapshot() as snapshot:
            rows = [list(row) for row in snapshot.execute_sql(PREDICT_DIMS_SQL)]
        return rows[0][0]


@dataclass
class SweDeps:
    """SWE 実行フローが必要とする外部クライアントとファクトリ群。"""

    store: SweTaskStore
    runner: AgentRunner
    orchestrator: OrchestratorClient
    github: GitHubClient
    knowledge: KnowledgeReader
    mint_token: Callable[[int], ReaderToken]
    sandbox_factory: Callable[[Workspace], Sandbox]
    cloner: Callable[[Workspace, str, str], None]
    venv_initializer: Callable[[Workspace, Path], None] | None = None
    deps_syncer: Callable[[Workspace, Path], Any] | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


class Heartbeat:
    """実行中の SWE タスクリースを ``lease_s / 3`` 秒ごとにバックグラウンド更新する。"""

    def __init__(
        self, store: SweTaskStore, task_id: str, attempt: int, lease_s: int
    ) -> None:
        self._renew = lambda: store.renew_run(task_id, attempt, lease_s)
        self._interval = lease_s / 3
        self._stop = threading.Event()
        ctx = contextvars.copy_context()
        self._thread = threading.Thread(target=ctx.run, args=(self._loop,), daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._renew():
                    logger.warning("lease_lost")
                    return
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "lease_renew_failed", extra={"error_type": type(exc).__name__}
                )


@dataclass(frozen=True)
class ImplementOutcome:
    status: str
    pr_number: int | None
    reason: str | None


def affected_projects(paths: Iterable[str], repo: Path) -> list[str]:
    """変更されたパス群から単体テスト実行が必要な ``shop/<pkg>`` 一覧を返す。"""
    projects = {
        f"shop/{manifest.parent.name}"
        for manifest in Path(repo, "shop").glob("*/pyproject.toml")
    }
    found: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if len(parts) < 3 or parts[0] != "shop":
            continue
        project = f"shop/{parts[1]}"
        if project == "shop/common":
            found |= projects
        elif project in projects:
            found.add(project)
    return sorted(found)


def host_test_command(project: str, repo: Path) -> str:
    return (
        f"cd {repo}/{project} && "
        "PYTHONPATH=src:../common/src:../../scenarios/src python -m pytest"
        ' -m "not integration" -q -p no:cacheprovider'
    )


def run_tests(
    sandbox: Sandbox,
    projects: Sequence[str],
    repo: Path,
    *,
    budget_s: float,
    per_project_s: float,
    clock: Callable[[], float] = time.monotonic,
) -> list[TestRun]:
    """影響を受けた全パッケージの単体テストを隔離サンドボックス内で順番に実行する。"""
    started = clock()
    runs: list[TestRun] = []
    for project in projects:
        command = host_test_command(project, repo)
        left = budget_s - (clock() - started)
        if left < MIN_PROJECT_S:
            runs.append(TestRun(project, command, TIMEOUT_EXIT_CODE, BUDGET_EXHAUSTED))
            break
        result = sandbox.exec(
            command, workdir=str(repo), timeout_s=int(min(per_project_s, left))
        )
        runs.append(TestRun(project, command, result.exit_code, _output(result)))
    return runs


async def run_implement(
    task_id: str,
    issue_number: int,
    attempt: int,
    deps: SweDeps,
    settings: Settings,
) -> ImplementOutcome:
    """SWE タスクをクレームし、Issue 要件の設計・実装・テスト・PR 作成を実行する。"""
    expected_id = swe_task_id(issue_number)
    if task_id != expected_id:
        return ImplementOutcome("invalid_task", None, "task_id_mismatch")
    with log_context(swe_task_id=task_id, issue_number=issue_number, attempt=attempt):
        claim = deps.store.claim_run(task_id, attempt, settings.lease_seconds)
        if claim != "claimed":
            logger.info("swe_run_not_claimed", extra={"claim": claim})
            return ImplementOutcome(claim, None, None)
        heartbeat = Heartbeat(deps.store, task_id, attempt, settings.lease_seconds)
        heartbeat.start()
        flow = _ImplementFlow(task_id, issue_number, attempt, deps, settings)
        try:
            return await flow.execute()
        finally:
            heartbeat.stop()
            flow.release()


class _ImplementFlow:
    def __init__(
        self,
        task_id: str,
        issue_number: int,
        attempt: int,
        deps: SweDeps,
        settings: Settings,
    ) -> None:
        self.task_id = task_id
        self.issue_number = issue_number
        self.attempt = attempt
        self.deps = deps
        self.settings = settings
        self.ws: Workspace | None = None
        self.sandbox: Sandbox | None = None
        gh_token = (
            deps.github.token
            if getattr(deps.github, "uses_github_app", False)
            else settings.github_read_token
        )
        self.secrets: list[str] = [gh_token, *agent_secrets(settings)]

    async def execute(self) -> ImplementOutcome:
        self._notice(
            MSG_SWE_STARTED.format(task_id=self.task_id, attempt=self.attempt)
        )
        try:
            return await self._implement()
        except RunFailed as failure:
            reason, detail = failure.reason, failure.detail
        except TokenLifetimeError as exc:
            logger.warning("reader_token_too_short", extra={"error": str(exc)})
            reason, detail = "token_lifetime", ""
        except Exception:
            logger.exception("swe_implement_error")
            reason, detail = "internal_error", ""

        text = MSG_SWE_FAILED.format(reason=reason)
        if detail:
            text += "\n\n" + fenced_detail(detail[-DETAIL_MAX_CHARS:], self.secrets)
        try:
            self._notice(text)
        except Exception:
            logger.exception("swe_failure_notice_failed")
        self.deps.store.finish_run(
            self.task_id, self.attempt, "failed", {"error": reason}
        )
        logger.warning("swe_implement_failed", extra={"reason": reason})
        return ImplementOutcome("failed", None, reason)

    def release(self) -> None:
        if self.sandbox is not None:
            self.sandbox.close()
        if self.ws is not None:
            cleanup(self.ws)

    async def _implement(self) -> ImplementOutcome:
        deps, settings = self.deps, self.settings
        token = deps.mint_token(settings.implement_timeout_s + TOKEN_MARGIN_S)
        self.secrets.append(token.token)

        issue = deps.github.get_issue(self.issue_number)
        if issue is None:
            raise RunFailed("issue_not_found")
        raw_comments = deps.github.list_issue_comments(self.issue_number, limit=25)
        user_comments = [
            {"author": c["author"], "body": c["body"]}
            for c in raw_comments
            if AGENT_MARKER not in c["body"]
            and SWE_MARKER not in c["body"]
            and c.get("user_type") != "Bot"
        ]

        base_sha = deps.github.head_sha("main")
        snapshot = self._snapshot(base_sha)

        self.ws = ws = prepare_workspace(
            Path(settings.workspace_root),
            f"implement-{self.task_id}-a{self.attempt}",
            skills_src=Path(settings.skills_dir),
        )
        try:
            deps.cloner(ws, settings.github_repo, base_sha)
        except Exception as exc:
            logger.warning("clone_failed", extra={"error_type": type(exc).__name__})
            raise RunFailed("clone_failed") from exc

        base_venv = Path(settings.shop_venv)
        init_venv = deps.venv_initializer or (
            lambda w, b: ensure_workspace_venv(w, base_venv=b)
        )
        init_venv(ws, base_venv)

        sandbox = deps.sandbox_factory(ws)
        if isinstance(sandbox, NoSandbox):
            raise RunFailed("no_sandbox")
        self.sandbox = sandbox
        sandbox.start()

        gh_token = (
            deps.github.token
            if getattr(deps.github, "uses_github_app", False)
            else settings.github_read_token
        )
        self.secrets.append(gh_token)
        creds = McpCredentials(google_token=token.token, github_token=gh_token)
        specs = build_specs(settings)

        prompt = implement_prompt(
            task_id=self.task_id,
            issue_number=self.issue_number,
            issue_title=issue.title,
            issue_body=issue.body,
            comments=user_comments,
            base_sha=base_sha,
            knowledge_database=settings.knowledge_database,
            snapshot=snapshot,
            ws=ws,
        )
        run = await deps.runner.run(
            RunSpec(
                mode="implement",
                workspace=ws,
                prompt=prompt,
                mcp_servers=build_mcp_servers(specs, creds),
                tools=[
                    make_run_in_sandbox(sandbox, ws),
                    make_sync_dependencies_tool(ws, base_venv=base_venv),
                ],
                response_schema=SweDraft,
                timeout_s=settings.implement_timeout_s,
                budget=IMPLEMENT_BUDGET,
            )
        )
        if run.error is not None:
            raise RunFailed(run.error)
        try:
            draft = SweDraft.model_validate(run.output)
        except ValidationError as exc:
            raise RunFailed("no_structured_output") from exc

        try:
            patch = generate_patch(sandbox, ws, base_sha)
        except PatchError as exc:
            raise RunFailed("patch_failed", str(exc)) from exc

        if not patch.strip():
            if not draft.cannot_implement_reason_ja:
                raise RunFailed("empty_patch")
            reason = " ".join(
                sanitize_agent_text(draft.cannot_implement_reason_ja, self.secrets).split()
            )
            self._notice(MSG_SWE_CANNOT.format(reason=reason))
            deps.store.finish_run(self.task_id, self.attempt, "done", {})
            logger.info("swe_cannot_implement")
            return ImplementOutcome("no_change", None, None)

        violations = check_patch(
            patch, max_files=SWE_MAX_FILES, max_bytes=SWE_MAX_BYTES
        )
        if violations:
            raise RunFailed("patch_policy", "\n".join(violations))

        touched = changed_paths(patch)
        if any(p.endswith("/pyproject.toml") for p in touched):
            sync_fn = deps.deps_syncer or (
                lambda w, b: sync_workspace_dependencies(w, base_venv=b)
            )
            try:
                sync_fn(ws, base_venv)
            except DependencySyncError as exc:
                raise RunFailed("dependency_policy", str(exc)) from exc

        projects = affected_projects(touched, ws.pristine)
        tests = run_tests(
            sandbox,
            projects,
            ws.repo,
            budget_s=settings.test_budget_s,
            per_project_s=settings.test_project_s,
            clock=lambda: deps.clock().timestamp(),
        )
        failed = next((t for t in tests if t.exit_code != 0), None)
        if failed is not None:
            reason = (
                "tests_timeout"
                if failed.exit_code == TIMEOUT_EXIT_CODE
                else "tests_failed"
            )
            tail = "\n".join(failed.tail.splitlines()[-TEST_TAIL_LINES:])
            raise RunFailed(reason, f"{failed.project}:\n{tail}")

        try:
            pull = deps.orchestrator.create_pull_request(
                PullRequestCreate(
                    incident_id=self.task_id,
                    issue_number=self.issue_number,
                    base_sha=base_sha,
                    title=self._redact(draft.title),
                    body=render_swe_pr_body(
                        task_id=self.task_id,
                        issue_number=self.issue_number,
                        draft=draft,
                        tests=tests,
                        secrets=self.secrets,
                    ),
                    patch=patch,
                    agent_kind="swe",
                )
            )
        except OrchestratorError as exc:
            raise RunFailed("pr_failed", f"{exc.status}: {exc.detail}") from exc

        mode = SWE_MODE_DRAFT if pull.draft else SWE_MODE_LABELLED
        try:
            self._notice(MSG_SWE_OPENED.format(number=pull.number, mode=mode))
        except Exception:
            logger.exception("swe_notice_failed")

        deps.store.finish_run(
            self.task_id,
            self.attempt,
            "done",
            {
                "pr_number": pull.number,
                "pr_url": pull.url,
                "draft": pull.draft,
                "tool_calls": run.tool_calls,
                "sandbox_calls": run.sandbox_calls,
            },
        )
        logger.info(
            "swe_implement_complete",
            extra={"pr_number": pull.number, "draft": pull.draft, "projects": projects},
        )
        return ImplementOutcome("done", pull.number, None)

    def _snapshot(self, sha: str) -> str | None:
        try:
            return self.deps.knowledge.nearest_snapshot(sha)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "nearest_snapshot_failed",
                extra={"error_type": type(exc).__name__, "error": str(exc)[:300]},
            )
            return None

    def _notice(self, text: str) -> None:
        self.deps.orchestrator.comment(
            self.issue_number, swe_comment_body(self.task_id, "notice", text)
        )

    def _redact(self, text: str) -> str:
        for secret in sorted({s for s in self.secrets if s}, key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        return text


def _output(result: ExecResult) -> str:
    return "\n".join(part for part in (result.stdout, result.stderr) if part).rstrip()
