"""Test data shared by the evidence, verification, rendering, rule and knowledge tests."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sre_common.github import PullInfo

from sre_agent.render import RunMeta, render_package
from sre_agent.verify import verify_evidence

FIXTURE = Path(__file__).with_name("fixtures") / "evidence_regression.json"
REPO = "yoshimasak/agentic-ecommerce"
PROJECT = "demo-project"
LANGFUSE_UI = "http://localhost:3000/project/cymbal-shop"
INCIDENT_ID = "inc-20261102-093012-a1b2c3"
SHA = "0123456789abcdef0123456789abcdef01234567"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
OPENED_AT = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
MERGED_AT = datetime(2026, 11, 2, 7, 30, tzinfo=UTC)
ALERT_KEY = "cloud_monitoring:0.abc123"
ALERT_URL = (
    "https://console.cloud.google.com/monitoring/alerting/incidents/0.abc123"
    "?project=demo-project"
)
META = RunMeta(
    model="gemini-3.8-flash",
    location="global",
    duration_s=312.4,
    tool_calls=57,
    sandbox_calls=4,
    attempt=1,
)


def regression_raw() -> dict:
    """A fresh copy of the single-PR deploy-regression draft."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def pull_info(number: int = 7, merged_at: datetime | None = MERGED_AT) -> PullInfo:
    return PullInfo(
        number=number,
        url=f"https://github.com/{REPO}/pull/{number}",
        title="refactor log formatting",
        state="closed" if merged_at else "open",
        draft=False,
        merged_at=merged_at,
        merge_commit_sha=SHA if merged_at else None,
        head_ref="feature/log-format",
        head_sha="f" * 40,
    )


def incident(**overrides) -> dict:
    """An alert incident as the store holds it."""
    doc = {
        "incident_id": INCIDENT_ID,
        "trigger": "alert",
        "opened_at": OPENED_AT,
        "signals": ["http_5xx"],
        "services": ["shop-worker"],
        "conversation_id": None,
        "issue_number": 3,
        "issue_url": f"https://github.com/{REPO}/issues/3",
        "primary": {"service": None, "revision": None, "sha": None},
        "fix": {"status": "none", "pr_number": None},
    }
    doc.update(overrides)
    return doc


def alert_doc(started_at: datetime = OPENED_AT, **overrides) -> dict:
    """An incident's alert as the store holds it: the normalized alert plus state."""
    doc = {
        "source": "cloud_monitoring",
        "alert_id": "0.abc123",
        "state": "open",
        "system": "cymbal-shop",
        "signal": "http_5xx",
        "policy": "cymbal-shop-http-5xx",
        "severity": "ERROR",
        "started_at": started_at,
        "ended_at": None,
        "summary": "5xx ratio is above the threshold",
        "url": ALERT_URL,
        "resource_type": "cloud_run_revision",
        "resource_labels": {"service_name": "shop-worker"},
        "received_at": started_at,
    }
    doc.update(overrides)
    return doc


class FakeVerifier:
    """Every reference exists unless told otherwise; methods named in *raises* raise.

    *lines* is one line count for every file, or a path -> count map (a path not in
    it does not exist). *commits* None means every commit exists. *checkpoint_docs*
    None means every checkpoint exists with empty ``values_json``.
    """

    def __init__(
        self,
        *,
        lines=200,
        commits=None,
        pulls=None,
        logs=True,
        traces=True,
        checkpoint_docs=None,
        revisions=True,
        alert_urls=None,
        raises=(),
    ):
        self.lines = lines
        self.commits = commits
        self.pulls = {7: pull_info()} if pulls is None else pulls
        self.logs = logs
        self.traces = traces
        self.checkpoint_docs = checkpoint_docs
        self.revisions = revisions
        self.alert_urls = {ALERT_KEY: ALERT_URL} if alert_urls is None else alert_urls
        self.raises = set(raises)
        self.calls = []

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name in self.raises:
            raise RuntimeError(f"{name} failed")

    def code_lines(self, sha, path):
        self._call("code_lines", sha, path)
        return self.lines.get(path) if isinstance(self.lines, dict) else self.lines

    def commit_exists(self, sha):
        self._call("commit_exists", sha)
        return self.commits is None or sha in self.commits

    def pull(self, number):
        self._call("pull", number)
        return self.pulls.get(number)

    def log_entry_exists(self, insert_id, ts):
        self._call("log_entry_exists", insert_id, ts)
        return self.logs

    def trace_exists(self, trace_id):
        self._call("trace_exists", trace_id)
        return self.traces

    def checkpoint_doc(self, thread_id, ns, checkpoint_id):
        self._call("checkpoint_doc", thread_id, ns, checkpoint_id)
        if self.checkpoint_docs is None:
            return {"values_json": {}}
        return self.checkpoint_docs.get((thread_id, ns, checkpoint_id))

    def revision_exists(self, service, name):
        self._call("revision_exists", service, name)
        return self.revisions

    def alert_url(self, alert_key):
        self._call("alert_url", alert_key)
        return self.alert_urls.get(alert_key)


def verify(draft, **verifier_options):
    return verify_evidence(
        draft,
        FakeVerifier(**verifier_options),
        repo=REPO,
        project=PROJECT,
        langfuse_ui=LANGFUSE_UI,
    )


def render(verified, *, similar=(), secrets=(), doc=None):
    return render_package(
        doc or incident(),
        verified,
        list(similar),
        META,
        repo=REPO,
        project=PROJECT,
        secrets=list(secrets),
    )


def section(body: str, heading: str) -> str:
    """The text under *heading* up to the next heading of its level or above, or
    the footer rule."""
    level = len(heading.split(" ", 1)[0])
    lines = body.split("\n")
    start = lines.index(heading) + 1
    end = start
    while end < len(lines):
        line = lines[end]
        marks = len(line) - len(line.lstrip("#"))
        if line == "---" or (0 < marks <= level and line[marks : marks + 1] == " "):
            break
        end += 1
    return "\n".join(lines[start:end]).strip()
