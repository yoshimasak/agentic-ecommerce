"""The orchestrator's writes: issues, comments, fix PRs and incidents in the graph.

It is the only holder of the GitHub write token. It enforces the patch policy (on the
text with check_patch, then on git's staged result in apply_and_push), the fix branch
name, the labels and the do-not-merge banner. It does not check an incident's fix
state: the incident store's run claims and request_fix gate that.
"""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from shop_knowledge.incidents import IncidentRecord
from sre_common.github import GitHubClient, GitHubError, is_draft_unsupported
from sre_common.markers import (
    AGENT_MARKER,
    LABEL_AGENT,
    LABEL_DRAFT,
    LABEL_DRILL,
    LABEL_INCIDENT,
    LABEL_SWE,
    PR_BANNER,
    SWE_PR_BANNER,
    branch_for,
    incident_from_branch,
    swe_branch_for,
    swe_task_id,
)
from sre_common.orchestrator_api import (
    CommentRef,
    IssueCreate,
    IssueRef,
    IssueUpdate,
    KnowledgeRef,
    PullRequestCreate,
    PullRequestRef,
)
from sre_common.patch_policy import (
    MAX_BYTES,
    MAX_FILES,
    SWE_MAX_BYTES,
    SWE_MAX_FILES,
    check_patch,
)

from sre_orchestrator.config import Settings
from sre_orchestrator.gitops import PolicyViolation, apply_and_push

logger = logging.getLogger(__name__)

# (name, color, description). Descriptions are GitHub UI text, so they are Japanese.
LABELS = (
    (LABEL_AGENT, "5319e7", "SREエージェントが作成"),
    (LABEL_SWE, "0e8a16", "SWEエージェントが作成"),
    (LABEL_INCIDENT, "d73a4a", "インシデント"),
    (
        LABEL_DRAFT,
        "fbca04",
        "SREエージェントの修正案。担当者が確認して外すまでマージしない",
    ),
    (LABEL_DRILL, "c5def5", "訓練・テスト用"),
)
PR_LABELS = [LABEL_DRAFT, LABEL_AGENT]
SWE_PR_LABELS = [LABEL_DRAFT, LABEL_SWE]
ISSUE_LOOKBACK = timedelta(days=7)
SUBJECT_MAX = 72
_SHA = re.compile(r"[0-9a-f]{40}")


def ensure_banner(body: str, banner: str = PR_BANNER) -> str:
    """*body*, starting with *banner*: the banner is prepended when it is missing."""
    return body if body.startswith(banner) else f"{banner}\n\n{body}"


def subject_for(title: str) -> str:
    """The PR title and commit subject for a fix draft's *title*.

    Whitespace is folded so the subject is one line. ``fix: `` is added unless the
    title starts with ``fix:``, in this one place only, then the result is cut to 72
    characters.
    """
    title = " ".join(title.split())
    subject = title if title.startswith("fix:") else f"fix: {title}"
    return subject[:SUBJECT_MAX].rstrip()


def swe_subject_for(title: str) -> str:
    """SWE エージェントの PR タイトル・コミット件名を正規化する（既定接頭辞 ``feat: ``）。"""
    title = " ".join(title.split())
    has_prefix = title.startswith(("feat:", "fix:", "refactor:", "chore:", "docs:"))
    subject = title if has_prefix else f"feat: {title}"
    return subject[:SUBJECT_MAX].rstrip()


def _incident_violations(incident_id: str) -> list[str]:
    """[] when *incident_id* is a well-formed incident id, the only kind a branch takes."""
    if incident_from_branch(branch_for(incident_id)) == incident_id:
        return []
    return [f"invalid incident id: {incident_id!r}"]


def _swe_task_violations(task_id: str, issue_number: int) -> list[str]:
    """SWE タスク ID と Issue 番号の整合性を検査する。"""
    if issue_number < 1:
        return [f"invalid issue number: {issue_number!r}"]
    expected = swe_task_id(issue_number)
    if task_id != expected:
        return [f"invalid swe task id: {task_id!r} (expected {expected!r})"]
    return []


class Orchestrator:
    """*record* writes one IncidentRecord to the knowledge graph and returns its id:
    Phase 3's ``record_incident`` bound to the database."""

    def __init__(
        self,
        github: GitHubClient,
        settings: Settings,
        *,
        apply: Callable[..., str] = apply_and_push,
        record: Callable[[IncidentRecord], str],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._github = github
        self._settings = settings
        self._apply = apply
        self._record = record
        self._clock = clock
        self._labels_ready = False

    def _ensure_labels(self) -> None:
        """Create the four labels, once per process (an existing label is fine)."""
        if self._labels_ready:
            return
        for name, color, description in LABELS:
            self._github.ensure_label(name, color, description)
        self._labels_ready = True

    def create_issue(self, req: IssueCreate) -> IssueRef:
        """Open the incident's issue, or return the one a lost earlier call opened.

        That issue carries the incident's marker; it is searched among the sre-agent
        issues updated in the last 7 days. The sre-agent label is always added, so the
        search finds every issue opened here.
        """
        if violations := _incident_violations(req.incident_id):
            raise PolicyViolation(violations)
        self._ensure_labels()
        tag = f"{AGENT_MARKER} incident={req.incident_id} "
        since = self._clock() - ISSUE_LOOKBACK
        for issue in self._github.list_issues(label=LABEL_AGENT, since=since):
            if tag in (issue.body or ""):
                logger.info("issue_exists", extra={"issue_number": issue.number})
                return IssueRef(number=issue.number, url=issue.url, created=False)
        labels = list(dict.fromkeys([*req.labels, LABEL_AGENT]))
        issue = self._github.create_issue(req.title, req.body, labels)
        logger.info("issue_created", extra={"issue_number": issue.number})
        return IssueRef(number=issue.number, url=issue.url, created=True)

    def update_issue(self, number: int, req: IssueUpdate) -> None:
        self._github.update_issue(number, title=req.title, body=req.body)

    def comment(self, number: int, body: str) -> CommentRef:
        comment = self._github.create_comment(number, body)
        return CommentRef(id=comment.id, url=comment.url)

    def create_pull_request(self, req: PullRequestCreate) -> PullRequestRef:
        """Push the fix/feature to its agent branch and open its labelled PR.

        A draft when the repository allows one. When GitHub refuses drafts, a normal PR
        with the agent-draft label and the banner. Any other GitHub error propagates.
        An open PR for the branch is reused (the branch is still force-pushed).
        """
        is_swe = req.agent_kind == "swe"
        violations = (
            _swe_task_violations(req.incident_id, req.issue_number)
            if is_swe
            else _incident_violations(req.incident_id)
        )
        if not _SHA.fullmatch(req.base_sha):
            violations.append(f"invalid base sha: {req.base_sha!r}")
        if violations:
            raise PolicyViolation(violations)
        max_files = SWE_MAX_FILES if is_swe else MAX_FILES
        max_bytes = SWE_MAX_BYTES if is_swe else MAX_BYTES
        if violations := check_patch(req.patch, max_files=max_files, max_bytes=max_bytes):
            raise PolicyViolation(violations)
        branch = (
            swe_branch_for(req.issue_number) if is_swe else branch_for(req.incident_id)
        )
        subject = swe_subject_for(req.title) if is_swe else subject_for(req.title)
        banner = SWE_PR_BANNER if is_swe else PR_BANNER
        pr_labels = SWE_PR_LABELS if is_swe else PR_LABELS
        commit_footer = (
            f"Closes #{req.issue_number}\nTask: {req.incident_id}"
            if is_swe
            else f"Refs #{req.issue_number}\nIncident: {req.incident_id}"
        )
        self._ensure_labels()
        write_token = (
            self._github.token
            if self._github.uses_github_app
            else self._settings.github_write_token
        )
        author = self._github.git_author(
            (self._settings.git_author_name, self._settings.git_author_email)
        )
        head_sha = self._apply(
            repo=self._settings.github_repo,
            base_sha=req.base_sha,
            branch=branch,
            patch=req.patch,
            message=f"{subject}\n\n{commit_footer}",
            token=write_token,
            author=author,
        )
        pull = self._github.find_open_pull(branch)
        created = pull is None
        if pull is None:
            body = ensure_banner(req.body, banner=banner)
            base = self._settings.pr_base_branch
            try:
                pull = self._github.create_pull(
                    title=subject, body=body, head=branch, base=base, draft=True
                )
            except GitHubError as err:
                if not is_draft_unsupported(err):
                    raise
                logger.info("draft_unsupported", extra={"branch": branch})
                pull = self._github.create_pull(
                    title=subject, body=body, head=branch, base=base, draft=False
                )
        # Also on reuse: it heals a PR whose run died before labelling it.
        self._github.add_labels(pull.number, pr_labels)
        logger.info(
            "pull_request_ready",
            extra={
                "pr_number": pull.number,
                "draft": pull.draft,
                "pr_created": created,  # not "created": LogRecord has that attribute
                "head_sha": head_sha,
            },
        )
        return PullRequestRef(
            number=pull.number,
            url=pull.url,
            draft=pull.draft,
            branch=branch,
            head_sha=head_sha,
            created=created,
        )

    def record_incident(self, record: dict) -> KnowledgeRef:
        """Validate *record* as an IncidentRecord, then write it to the graph.

        An invalid record raises pydantic's ValidationError before any write.
        """
        incident = IncidentRecord.model_validate(record)
        graph_incident_id = self._record(incident)
        logger.info(
            "knowledge_recorded",
            extra={"graph_incident_id": graph_incident_id, "status": incident.status},
        )
        return KnowledgeRef(graph_incident_id=graph_incident_id)
