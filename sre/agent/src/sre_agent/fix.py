"""The fix flow: from an investigated incident to a tested patch, and a PR that
sre-orchestrator opens.

The agent edits the workspace copy inside the sandbox; the host takes the patch git
made there, checks it against the patch policy, runs the affected projects' tests
in the sandbox and only then hands it to the orchestrator. A failure posts
``MSG_FIX_FAILED`` on the incident's issue and finishes the run ``failed``.
"""

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError
from shop_common import log_context
from sre_common.orchestrator_api import OrchestratorError, PullRequestCreate
from sre_common.patch_policy import changed_paths, check_patch

from sre_agent.config import Settings
from sre_agent.deps import AgentDeps, Heartbeat, RunFailed
from sre_agent.evidence import FixDraft
from sre_agent.prompts import fix_prompt
from sre_agent.render import (
    FIX_MODE_DRAFT,
    FIX_MODE_LABELLED,
    MSG_FIX_FAILED,
    MSG_FIX_OPENED,
    MSG_FIX_STARTED,
    MSG_NO_CHANGE,
    REDACTED,
    TestRun,
    comment_body,
    render_pr_body,
    sanitize_agent_text,
)
from sre_agent.runner import FIX_BUDGET, RunSpec
from sre_agent.sandbox import TIMEOUT_EXIT_CODE, ExecResult, NoSandbox, Sandbox
from sre_agent.tools import PatchError, generate_patch, make_run_in_sandbox
from sre_agent.workspace import cleanup, prepare_workspace

logger = logging.getLogger(__name__)

KIND = "fix"
TEST_TAIL_LINES = 50
# A project needs at least this much of the test budget to start.
MIN_PROJECT_S = 30
BUDGET_EXHAUSTED = "test budget exhausted"
DETAIL_MAX_CHARS = 6000


@dataclass(frozen=True)
class FixOutcome:
    """``status`` is the claim result when the run was not claimed, else ``done``,
    ``no_change`` or ``failed`` (with ``reason``)."""

    status: str
    pr_number: int | None
    reason: str | None


def affected_projects(paths: Iterable[str], repo: Path) -> list[str]:
    """The Cymbal Store projects (``shop/<p>`` holding a ``pyproject.toml`` in *repo*)
    whose tests cover *paths*, sorted. A change under ``shop/common`` affects
    every project; a path outside every project, such as ``shop/data``, none."""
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
    """The unit tests of *project*, run in the sandbox against the workspace code."""
    return (
        f"cd {repo}/{project} && PYTHONPATH=src:../common/src python -m pytest"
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
    """Run each project's tests in turn, each for at most *per_project_s* and all
    within *budget_s*. A project that would start with less than MIN_PROJECT_S of
    the budget left is recorded with exit code 124 and ``test budget exhausted``,
    and nothing after it runs."""
    started = clock()
    runs = []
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


async def run_fix(
    incident_id: str, attempt: int, deps: AgentDeps, settings: Settings
) -> FixOutcome:
    with log_context(incident_id=incident_id, run_kind=KIND, attempt=attempt):
        claim = deps.store.claim_run(incident_id, KIND, attempt, settings.lease_seconds)
        if claim != "claimed":
            logger.info("run_not_claimed", extra={"claim": claim})
            return FixOutcome(claim, None, None)
        heartbeat = Heartbeat(
            deps.store, incident_id, KIND, attempt, settings.lease_seconds
        )
        heartbeat.start()
        run = _Fix(incident_id, attempt, deps, settings)
        try:
            return await run.execute()
        finally:
            heartbeat.stop()
            run.release()


class _Fix:
    def __init__(
        self, incident_id: str, attempt: int, deps: AgentDeps, settings: Settings
    ) -> None:
        self.incident_id = incident_id
        self.attempt = attempt
        self.deps = deps
        self.settings = settings
        gh_token = (
            deps.github.token
            if getattr(deps.github, "uses_github_app", False)
            else settings.github_read_token
        )
        self.secrets = [
            gh_token,
            settings.github_read_token,
            settings.langfuse_secret_key,
            settings.langfuse_public_key,
        ]
        self.ws = None
        self.sandbox = None

    async def execute(self) -> FixOutcome:
        incident = self.deps.store.get(self.incident_id)
        self._notice(incident, MSG_FIX_STARTED.format(incident_id=self.incident_id))
        try:
            return await self._fix(incident)
        except RunFailed as failure:
            reason, detail = failure.reason, failure.detail
        except Exception:
            logger.exception("fix_error")
            reason, detail = "internal_error", ""
        text = MSG_FIX_FAILED.format(reason=reason)
        if detail:
            text += "\n\n" + _fenced(self._redact(detail)[-DETAIL_MAX_CHARS:])
        try:
            self._notice(incident, text)
        except Exception:
            logger.exception("failure_notice_failed")
        self.deps.store.finish_run(
            self.incident_id, KIND, self.attempt, "failed", {"error": reason}
        )
        logger.warning("fix_failed", extra={"reason": reason})
        return FixOutcome("failed", None, reason)

    def release(self) -> None:
        if self.sandbox is not None:
            self.sandbox.close()
        if self.ws is not None:
            cleanup(self.ws)

    async def _fix(self, incident: dict) -> FixOutcome:
        deps, settings = self.deps, self.settings
        base_sha = deps.github.head_sha("main")
        self.ws = ws = prepare_workspace(
            Path(settings.workspace_root),
            f"{KIND}-{self.incident_id}-a{self.attempt}",
            skills_src=Path(settings.skills_dir),
        )
        try:
            deps.cloner(ws, settings.github_repo, base_sha)
        except Exception as exc:
            logger.warning("clone_failed", extra={"error_type": type(exc).__name__})
            raise RunFailed("clone_failed") from exc
        sandbox = deps.sandbox_factory(ws)
        if isinstance(sandbox, NoSandbox):
            raise RunFailed("no_sandbox")  # the patch and the tests need one
        self.sandbox = sandbox
        sandbox.start()

        evidence = incident["evidence"]["draft"]
        run = await deps.runner.run(
            RunSpec(
                "fix",
                ws,
                fix_prompt(incident, evidence, base_sha, ws),
                mcp_servers=[],
                tools=[make_run_in_sandbox(sandbox, ws)],
                response_schema=FixDraft,
                timeout_s=settings.fix_timeout_s,
                budget=FIX_BUDGET,
            )
        )
        if run.error is not None:
            raise RunFailed(run.error)
        try:
            fix = FixDraft.model_validate(run.output)
        except ValidationError as exc:
            raise RunFailed("no_structured_output") from exc

        try:
            patch = generate_patch(sandbox, ws, base_sha)
        except PatchError as exc:
            raise RunFailed("patch_failed", str(exc)) from exc
        if not patch.strip():
            if not fix.no_change_reason_ja:
                raise RunFailed("empty_patch")
            reason = " ".join(
                sanitize_agent_text(fix.no_change_reason_ja, self.secrets).split()
            )
            self._notice(incident, MSG_NO_CHANGE.format(reason=reason))
            deps.store.finish_run(self.incident_id, KIND, self.attempt, "done", {})
            logger.info("fix_not_needed")
            return FixOutcome("no_change", None, None)
        violations = check_patch(patch)
        if violations:
            raise RunFailed("patch_policy", "\n".join(violations))

        # Projects are listed from the pristine clone, which the sandbox cannot write.
        projects = affected_projects(changed_paths(patch), ws.pristine)
        tests = run_tests(
            sandbox,
            projects,
            ws.repo,
            budget_s=settings.fix_test_budget_s,
            per_project_s=settings.fix_test_project_s,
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
                    incident_id=self.incident_id,
                    issue_number=incident["issue_number"],
                    base_sha=base_sha,
                    # Bare: the orchestrator adds "fix: " in exactly one place.
                    title=self._redact(fix.title),
                    body=render_pr_body(
                        incident,
                        evidence,
                        fix,
                        tests,
                        repo=settings.github_repo,
                        secrets=self.secrets,
                    ),
                    patch=patch,
                )
            )
        except OrchestratorError as exc:
            raise RunFailed("pr_failed", f"{exc.status}: {exc.detail}") from exc
        mode = FIX_MODE_DRAFT if pull.draft else FIX_MODE_LABELLED
        try:
            self._notice(incident, MSG_FIX_OPENED.format(number=pull.number, mode=mode))
        except Exception:
            # The PR exists either way; the run must still record it.
            logger.exception("fix_notice_failed")
        deps.store.finish_run(
            self.incident_id,
            KIND,
            self.attempt,
            "done",
            {"pr_number": pull.number, "pr_url": pull.url, "draft": pull.draft},
        )
        logger.info(
            "fix_complete",
            extra={"pr_number": pull.number, "draft": pull.draft, "projects": projects},
        )
        return FixOutcome("done", pull.number, None)

    def _notice(self, incident: dict, text: str) -> None:
        self.deps.orchestrator.comment(
            incident["issue_number"], comment_body(self.incident_id, "notice", text)
        )

    def _redact(self, text: str) -> str:
        for secret in sorted({s for s in self.secrets if s}, key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        return text


def _output(result: ExecResult) -> str:
    return "\n".join(part for part in (result.stdout, result.stderr) if part).rstrip()


def _fenced(text: str) -> str:
    """*text* as a fenced code block that its own backticks cannot close."""
    fence = "`" * max(3, _longest_backtick_run(text) + 1)
    return f"{fence}\n{text}\n{fence}"


def _longest_backtick_run(text: str) -> int:
    longest = current = 0
    for char in text:
        current = current + 1 if char == "`" else 0
        longest = max(longest, current)
    return longest
