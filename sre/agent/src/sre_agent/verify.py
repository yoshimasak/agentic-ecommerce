"""Check every reference in an evidence draft against its source.

``verify_evidence`` gives each reference one ``RefCheck``, keyed by ``(kind,
index)``. The kinds are ``alert``, ``slo``, ``log``, ``trace``, ``checkpoint``,
``code``, ``pr``, ``commit`` and ``revision`` for the evidence lists (index = list
position); ``hypothesis_pr`` and ``hypothesis_commit`` (index = hypothesis
position); ``state_diff`` (0 = last good, 1 = first bad); ``repro_checkpoint``
(index 0); and ``path_log`` (index = execution-path position). Only a verified
check carries a URL, so only verified references ever become links.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import httpx
from sre_common.github import GitHubClient, PullInfo

from sre_agent.context import RevisionInfo
from sre_agent.evidence import CheckpointRef, CodeRef, EvidenceDraft, LogRef
from sre_agent.links import (
    checkpoint_console_url,
    checkpoint_doc_id,
    code_url,
    commit_url,
    langfuse_trace_url,
    log_entry_url,
    log_filter_value,
    pull_url,
    revision_console_url,
    utc_text,
)
from sre_agent.tokens import ReaderToken
from sre_agent.workspace import Workspace, pristine_commit_exists, pristine_file_lines

logger = logging.getLogger(__name__)

Reason = Literal["", "not_found", "line_out_of_range", "check_failed"]
KNOWN_SLOS = frozenset(
    (service, "availability")
    for service in ("shop-web", "shop-api", "shop-worker")
)
EVIDENCE_KINDS = {
    "alerts": "alert",
    "slos": "slo",
    "logs": "log",
    "traces": "trace",
    "checkpoints": "checkpoint",
    "code": "code",
    "prs": "pr",
    "commits": "commit",
    "revisions": "revision",
}
SHOP_DATABASE = "(default)"
REGION = "asia-northeast1"
LOGGING_ENTRIES_LIST = "https://logging.googleapis.com/v2/entries:list"
LOG_WINDOW = timedelta(minutes=1)
LOG_MAX_PAGES = 3
HTTP_TIMEOUT_S = 10.0


class Verifier(Protocol):
    def code_lines(self, sha: str, path: str) -> int | None: ...

    def commit_exists(self, sha: str) -> bool: ...

    def pull(self, number: int) -> PullInfo | None: ...

    def log_entry_exists(self, insert_id: str, ts: datetime) -> bool: ...

    def trace_exists(self, trace_id: str) -> bool: ...

    def checkpoint_doc(
        self, thread_id: str, ns: str, checkpoint_id: str
    ) -> dict | None: ...

    def revision_exists(self, service: str, name: str) -> bool: ...

    def alert_url(self, alert_key: str) -> str | None: ...


@dataclass(frozen=True)
class RefCheck:
    kind: str
    index: int
    verified: bool
    url: str
    reason: Reason


@dataclass
class VerifiedEvidence:
    draft: EvidenceDraft
    checks: dict[tuple[str, int], RefCheck]
    pulls: dict[int, PullInfo]
    state_diff: list[dict] | None

    @property
    def unverified_count(self) -> int:
        return sum(not check.verified for check in self.checks.values())


def verify_evidence(
    draft: EvidenceDraft,
    verifier: Verifier,
    *,
    repo: str,
    project: str,
    langfuse_ui: str,
    region: str = REGION,
    database: str = SHOP_DATABASE,
) -> VerifiedEvidence:
    """Check every reference in *draft*, including the hypotheses' PRs and commits,
    the state diff's checkpoints, the replayed checkpoint and the execution path's
    log entries.

    Each check runs inside ``try``: an exception makes it ``check_failed``, so no
    reference is dropped. The same lookup is made once, however often it is cited.
    """
    checks: dict[tuple[str, int], RefCheck] = {}
    pulls: dict[int, PullInfo] = {}
    docs: dict[tuple[str, int], dict] = {}
    cache: dict[tuple, Any] = {}

    def ask(method: str, *args: Any) -> Any:
        key = (method, *args)
        if key not in cache:
            cache[key] = getattr(verifier, method)(*args)
        return cache[key]

    def check(kind: str, index: int, run: Callable[[], tuple[Reason, str]]) -> None:
        try:
            reason, url = run()
        except Exception:
            # Any failure, whatever its type, leaves the reference unverified.
            logger.warning(
                "ref_check_failed", extra={"kind": kind, "index": index}, exc_info=True
            )
            reason, url = "check_failed", ""
        checks[(kind, index)] = RefCheck(kind, index, not reason, url, reason)

    def alert(key: str) -> tuple[Reason, str]:
        url = ask("alert_url", key)
        return ("not_found", "") if url is None else ("", url)

    def slo(service: str, slo_id: str) -> tuple[Reason, str]:
        return ("", "") if (service, slo_id) in KNOWN_SLOS else ("not_found", "")

    def log(ref: LogRef) -> tuple[Reason, str]:
        if not ask("log_entry_exists", ref.insert_id, ref.timestamp):
            return "not_found", ""
        return "", log_entry_url(project, ref.insert_id, ref.timestamp)

    def trace(trace_id: str) -> tuple[Reason, str]:
        if not ask("trace_exists", trace_id):
            return "not_found", ""
        return "", langfuse_trace_url(langfuse_ui, trace_id)

    def checkpoint(
        ref: CheckpointRef, keep: tuple[str, int] | None = None
    ) -> tuple[Reason, str]:
        doc = ask("checkpoint_doc", ref.thread_id, ref.checkpoint_ns, ref.checkpoint_id)
        if doc is None:
            return "not_found", ""
        if keep is not None:
            docs[keep] = doc
        doc_id = checkpoint_doc_id(ref.checkpoint_ns, ref.checkpoint_id)
        return "", checkpoint_console_url(project, database, ref.thread_id, doc_id)

    def code(ref: CodeRef) -> tuple[Reason, str]:
        lines = ask("code_lines", ref.sha, ref.path)
        if lines is None:
            return "not_found", ""
        if ref.line > lines:
            return "line_out_of_range", ""
        return "", code_url(repo, ref.sha, ref.path, ref.line)

    def pull(number: int) -> tuple[Reason, str]:
        info = ask("pull", number)
        if info is None:
            return "not_found", ""
        pulls[number] = info
        return "", pull_url(repo, number)

    def commit(sha: str) -> tuple[Reason, str]:
        if not ask("commit_exists", sha):
            return "not_found", ""
        return "", commit_url(repo, sha)

    def revision(service: str, name: str) -> tuple[Reason, str]:
        if not ask("revision_exists", service, name):
            return "not_found", ""
        return "", revision_console_url(project, region, service)

    ev = draft.evidence
    for i, a in enumerate(ev.alerts):
        check("alert", i, lambda a=a: alert(a.alert_key))
    for i, s in enumerate(ev.slos):
        check("slo", i, lambda s=s: slo(s.service, s.slo_id))
    for i, entry in enumerate(ev.logs):
        check("log", i, lambda entry=entry: log(entry))
    for i, t in enumerate(ev.traces):
        check("trace", i, lambda t=t: trace(t.trace_id))
    for i, c in enumerate(ev.checkpoints):
        check("checkpoint", i, lambda c=c: checkpoint(c))
    for i, ref in enumerate(ev.code):
        check("code", i, lambda ref=ref: code(ref))
    for i, p in enumerate(ev.prs):
        check("pr", i, lambda p=p: pull(p.number))
    for i, c in enumerate(ev.commits):
        check("commit", i, lambda c=c: commit(c.sha))
    for i, r in enumerate(ev.revisions):
        check("revision", i, lambda r=r: revision(r.service, r.revision))
    for i, h in enumerate(draft.hypotheses):
        if h.caused_by_pr is not None:
            check("hypothesis_pr", i, lambda h=h: pull(h.caused_by_pr))
        if h.caused_by_commit:
            check("hypothesis_commit", i, lambda h=h: commit(h.caused_by_commit))
    if ev.state_diff is not None:
        for i, c in enumerate((ev.state_diff.last_good, ev.state_diff.first_bad)):
            check("state_diff", i, lambda i=i, c=c: checkpoint(c, ("state_diff", i)))
    if draft.judgments.repro.checkpoint is not None:
        repro = draft.judgments.repro.checkpoint
        check("repro_checkpoint", 0, lambda: checkpoint(repro))
    for i, hop in enumerate(draft.execution_path):
        if hop.log is not None:
            check("path_log", i, lambda hop=hop: log(hop.log))

    state_diff = None
    before, after = docs.get(("state_diff", 0)), docs.get(("state_diff", 1))
    if before is not None and after is not None:
        state_diff = diff_values_json(
            before.get("values_json") or {}, after.get("values_json") or {}
        )
    return VerifiedEvidence(draft, checks, pulls, state_diff)


def diff_values_json(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict]:
    """The channels whose ``values_json`` preview differs, sorted by key, as
    ``{"key", "before", "after"}``; a channel missing on one side is None there."""
    return [
        {"key": key, "before": before.get(key), "after": after.get(key)}
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    ]


class LiveVerifier:
    """``Verifier`` against the real sources.

    Code and commits come from the pristine clone; PRs from GitHub; log entries
    from Cloud Logging and checkpoints from the ``shop`` Firestore database, both
    with the reader's credentials (*firestore_reader* is a client made with them);
    traces from Langfuse's Observations API v2; revisions from *deploys* and alert
    URLs from the incident's *alerts*.
    """

    def __init__(
        self,
        ws: Workspace,
        github: GitHubClient,
        reader: ReaderToken,
        langfuse_base: str,
        langfuse_basic: str,
        firestore_reader: Any,
        deploys: Mapping[str, Sequence[RevisionInfo]],
        alerts: Sequence[Mapping[str, Any]],
        http: httpx.Client,
        *,
        project: str = "demo-project",
    ) -> None:
        self.ws = ws
        self.github = github
        self.reader = reader
        self.langfuse_base = langfuse_base.rstrip("/")
        self._langfuse_basic = langfuse_basic
        self.firestore_reader = firestore_reader
        self.deploys = deploys
        self.alerts = alerts
        self.http = http
        self.project = project

    def code_lines(self, sha: str, path: str) -> int | None:
        return pristine_file_lines(self.ws, sha, path)

    def commit_exists(self, sha: str) -> bool:
        return pristine_commit_exists(self.ws, sha)

    def pull(self, number: int) -> PullInfo | None:
        return self.github.get_pull(number)

    def log_entry_exists(self, insert_id: str, ts: datetime) -> bool:
        """``entries:list`` with ``insertId`` within a minute either side of *ts*.

        Raises when the search is still incomplete after LOG_MAX_PAGES pages (an
        empty page with a token means Logging has not searched everything yet).
        """
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        body: dict[str, Any] = {
            "resourceNames": [f"projects/{self.project}"],
            "filter": (
                f"insertId={log_filter_value(insert_id)}"
                f' AND timestamp>="{utc_text(ts - LOG_WINDOW)}"'
                f' AND timestamp<="{utc_text(ts + LOG_WINDOW)}"'
            ),
            "orderBy": "timestamp desc",
            "pageSize": 1,
        }
        headers = {"Authorization": f"Bearer {self.reader.token}"}
        for _ in range(LOG_MAX_PAGES):
            response = self.http.post(
                LOGGING_ENTRIES_LIST, json=body, headers=headers, timeout=HTTP_TIMEOUT_S
            )
            response.raise_for_status()
            page = response.json()
            if page.get("entries"):
                return True
            if not page.get("nextPageToken"):
                return False
            body["pageToken"] = page["nextPageToken"]
        raise RuntimeError(f"log search for {insert_id!r} incomplete")

    def trace_exists(self, trace_id: str) -> bool:
        """True when the trace has an observation. 404 and an empty page are False;
        any other status raises httpx.HTTPStatusError.

        ``GET /api/public/traces/{id}`` is not used: on Langfuse v4's default
        ``events_only`` write mode it answers 404 for every trace.
        """
        response = self.http.get(
            f"{self.langfuse_base}/api/public/v2/observations",
            params={"traceId": trace_id, "limit": 1, "fields": "core"},
            headers={"Authorization": f"Basic {self._langfuse_basic}"},
            timeout=HTTP_TIMEOUT_S,
        )
        if response.status_code == 404:
            return False
        if response.status_code != 200:
            raise httpx.HTTPStatusError(
                f"Langfuse observations answered {response.status_code}",
                request=response.request,
                response=response,
            )
        data = response.json().get("data")
        if not isinstance(data, list):
            raise TypeError("Langfuse observations response has no data list")
        # The filter is trusted only as far as the rows say so.
        return any(
            isinstance(row, dict) and row.get("traceId") == trace_id for row in data
        )

    def checkpoint_doc(
        self, thread_id: str, ns: str, checkpoint_id: str
    ) -> dict | None:
        if "/" in thread_id or "/" in checkpoint_id:
            return None  # not one document id: never a path into other documents
        snapshot = (
            self.firestore_reader.collection("lg_threads")
            .document(thread_id)
            .collection("checkpoints")
            .document(checkpoint_doc_id(ns, checkpoint_id))
            .get()
        )
        return snapshot.to_dict() if snapshot.exists else None

    def revision_exists(self, service: str, name: str) -> bool:
        return any(r.name == name for r in self.deploys.get(service, ()))

    def alert_url(self, alert_key: str) -> str | None:
        for alert in self.alerts:
            # NormalizedAlert.alert_key's rule; the store keeps no key in the doc.
            key = f"{alert['source']}:{str(alert['alert_id']).replace('/', '_')}"
            if key == alert_key:
                return alert.get("url") or ""
        return None
