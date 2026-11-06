"""Fakes for the investigation, fix and resolution flows and the app."""

import copy
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from evidence_fakes import (
    INCIDENT_ID,
    OPENED_AT,
    PROJECT,
    REPO,
    SHA,
    FakeVerifier,
    alert_doc,
    pull_info,
)
from google.cloud import run_v2
from sre_common.incidents import Rejection, RunTicket, _new_incident
from sre_common.orchestrator_api import (
    CommentRef,
    IssueRef,
    KnowledgeRef,
    PullRequestRef,
)

from sre_agent.config import load_settings
from sre_agent.deps import AgentDeps, SpannerKnowledgeReader
from sre_agent.runner import AgentRun
from sre_agent.sandbox import ExecResult
from sre_agent.tokens import ReaderToken

REQUIRED_ENV = {
    "GOOGLE_CLOUD_PROJECT": PROJECT,
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "GITHUB_READ_TOKEN": "github-read-token-canary",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-canary",
    "LANGFUSE_SECRET_KEY": "langfuse-secret-canary",
}
READER_TOKEN = "reader-token-canary"
MAIN_SHA = "b" * 40
NOW = OPENED_AT + timedelta(minutes=5)
ISSUE = 3
PR_NUMBER = 15
SHOP_PROJECTS = ("api", "common", "web", "worker")
# Tests run as "python -m pytest"; pytest's own tmp paths also contain "pytest".
TEST_COMMAND = "python -m pytest"
# No user or system git config, so a developer's settings never apply.
GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def issue_url(number: int) -> str:
    return f"https://github.com/{REPO}/issues/{number}"


class FakeClock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def incident_doc(trigger="alert", **overrides) -> dict:
    """A whole incident document as the store creates it, with *overrides* merged
    into it one level deep (``investigation={"status": "done"}`` keeps the rest)."""
    if trigger == "alert":
        doc = _new_incident(
            incident_id=INCIDENT_ID,
            group_key="cymbal-shop",
            trigger="alert",
            opened_at=OPENED_AT,
            delivery="issue_body",
            alert_count=1,
            open_alerts=1,
            signals=["http_5xx"],
            services=["shop-worker"],
        )
    else:
        doc = _new_incident(
            incident_id=INCIDENT_ID,
            group_key="manual:conv-1" if trigger == "manual" else None,
            trigger=trigger,
            opened_at=OPENED_AT,
            delivery="comment",
            alert_count=1 if trigger == "manual" else 0,
            conversation_id="conv-1" if trigger == "manual" else None,
            requested_by="yoshimasak" if trigger == "manual" else None,
            issue_number=ISSUE,
            issue_url=issue_url(ISSUE),
        )
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(doc.get(key), dict):
            doc[key] = {**doc[key], **value}
        else:
            doc[key] = value
    return doc


def _live(run: dict, now) -> bool:
    lease = run.get("lease_until")
    return run.get("status") == "running" and lease is not None and lease > now


def _reject_nested_arrays(value, path: str) -> None:
    """Firestore refuses an array that holds an array."""
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_nested_arrays(item, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for item in value:
            if isinstance(item, list | tuple):
                raise TypeError(f"{path}: Firestore arrays cannot contain arrays")
            _reject_nested_arrays(item, path)


class FakeStore:
    """An in-memory IncidentStore with the Firestore store's run semantics."""

    def __init__(self, incidents=(), alerts=None, *, clock):
        self.docs = {doc["incident_id"]: copy.deepcopy(doc) for doc in incidents}
        self.alert_docs = copy.deepcopy(alerts or {})
        self.clock = clock
        self.calls = []

    def get(self, incident_id):
        return copy.deepcopy(self.docs.get(incident_id))

    def alerts(self, incident_id):
        return copy.deepcopy(self.alert_docs.get(incident_id, []))

    def set_issue(self, incident_id, issue_number, issue_url):
        self.calls.append(("set_issue", incident_id, issue_number))
        self.docs[incident_id].update(issue_number=issue_number, issue_url=issue_url)

    def update(self, incident_id, fields):
        self.calls.append(("update", incident_id, sorted(fields)))
        for path, value in fields.items():
            _reject_nested_arrays(value, path)
            target = self.docs[incident_id]
            *parents, last = path.split(".")
            for name in parents:
                target = target.setdefault(name, {})
            target[last] = copy.deepcopy(value)

    def claim_run(self, incident_id, kind, attempt, lease_s):
        self.calls.append(("claim_run", incident_id, kind, attempt))
        doc = self.docs.get(incident_id)
        if doc is None:
            return "missing"
        run = doc[kind]
        if attempt != run["attempt"] or run["status"] == "none":
            return "stale"
        if run["status"] in ("done", "failed"):
            return "finished"
        now = self.clock()
        if _live(run, now):
            return "in_progress"
        run.update(status="running", lease_until=now + timedelta(seconds=lease_s))
        if run.get("started_at") is None:
            run["started_at"] = now
        return "claimed"

    def renew_run(self, incident_id, kind, attempt, lease_s):
        run = self.docs[incident_id][kind]
        if run["attempt"] != attempt or run["status"] != "running":
            return False
        run["lease_until"] = self.clock() + timedelta(seconds=lease_s)
        return True

    def finish_run(self, incident_id, kind, attempt, status, run_fields):
        self.calls.append(("finish_run", incident_id, kind, status))
        run = self.docs[incident_id][kind]
        if run["attempt"] != attempt:
            return
        for name, value in run_fields.items():
            _reject_nested_arrays(value, f"{kind}.{name}")
        run.update(status=status, finished_at=self.clock(), **copy.deepcopy(run_fields))

    def request_fix(self, incident_id, requested_by):
        self.calls.append(("request_fix", incident_id, requested_by))
        doc = self.docs[incident_id]
        if doc["investigation"]["status"] != "done":
            return Rejection("investigation_not_done", incident_id)
        if doc["fix"].get("pr_number") is not None:
            return Rejection("fix_exists", incident_id, doc["fix"]["pr_number"])
        if _live(doc["fix"], self.clock()):
            return Rejection("fix_in_progress", incident_id)
        attempt = doc["fix"]["attempt"] + 1
        doc["fix"].update(
            attempt=attempt,
            status="queued",
            requested_by=requested_by,
            lease_until=None,
            error=None,
        )
        return RunTicket(incident_id, "fix", attempt)


class FakeRunner:
    """Returns *output*, or fails with *error* (an AgentRun error) or *raises*."""

    def __init__(self, output=None, *, error=None, raises=None):
        self.output = output
        self.error = error
        self.raises = raises
        self.specs = []

    async def run(self, spec):
        self.specs.append(spec)
        if self.raises is not None:
            raise self.raises
        return AgentRun(
            output=None if self.error else copy.deepcopy(self.output),
            text="",
            stop_reason="",
            usage=None,
            tool_calls=12,
            sandbox_calls=2,
            calls_by_server={"logging": 6, "github": 4, "host": 2},
            failed_calls=0,
            duration_s=95.2,
            error=self.error,
        )


class FakeOrchestrator:
    """Records every call in order; the knowledge write must be JSON, as on the wire."""

    def __init__(self, *, issue_number=ISSUE, pr_draft=False):
        self.issue_number = issue_number
        self.pr_draft = pr_draft
        self.calls = []

    def names(self):
        return [call[0] for call in self.calls]

    def comments(self):
        return [call[2] for call in self.calls if call[0] == "comment"]

    def create_issue(self, req):
        self.calls.append(("create_issue", req))
        return IssueRef(
            number=self.issue_number, url=issue_url(self.issue_number), created=True
        )

    def update_issue(self, number, req):
        self.calls.append(("update_issue", number, req))

    def comment(self, number, body):
        self.calls.append(("comment", number, body))
        return CommentRef(id=len(self.calls), url=f"{issue_url(number)}#c")

    def create_pull_request(self, req):
        self.calls.append(("create_pull_request", req))
        return PullRequestRef(
            number=PR_NUMBER,
            url=f"https://github.com/{REPO}/pull/{PR_NUMBER}",
            draft=self.pr_draft,
            branch=f"sre-agent/{req.incident_id}",
            head_sha="c" * 40,
            created=True,
        )

    def record_incident(self, record):
        json.dumps(record)  # OrchestratorClient posts it as JSON
        self.calls.append(("record_incident", record))
        return KnowledgeRef(graph_incident_id="graph-incident-1")


class FakeGitHub:
    def __init__(self):
        self.calls = []

    def head_sha(self, ref="main"):
        self.calls.append(("head_sha", ref))
        return MAIN_SHA

    def resolve_commit(self, ref):
        return {SHA[:12]: SHA}.get(ref)

    def pulls_for_commit(self, sha):
        return [pull_info()]

    def get_pull(self, number):
        return pull_info() if number == 7 else None


def revision(service, suffix, created, *, sha=""):
    """A Cloud Run revision as RevisionsClient.list_revisions returns it."""
    return run_v2.Revision(
        name=(
            f"projects/{PROJECT}/locations/asia-northeast1/services/{service}"
            f"/revisions/{service}-{suffix}"
        ),
        create_time=created,
        labels={"commit-sha": sha} if sha else {},
        containers=[run_v2.Container(image=f"{service}:{sha or 'x'}")],
    )


class FakeRunClient:
    """shop-worker was deployed ten minutes before the incident opened."""

    def __init__(self, revisions=None):
        if revisions is None:
            revisions = {
                "shop-worker": [
                    revision(
                        "shop-worker", "00011-xyz", OPENED_AT - timedelta(days=2)
                    ),
                    revision(
                        "shop-worker",
                        "00012-abc",
                        OPENED_AT - timedelta(minutes=10),
                        sha=SHA[:12],
                    ),
                ]
            }
        self.revisions = revisions
        self.parents = []

    def list_revisions(self, *, parent):
        self.parents.append(parent)
        return list(self.revisions.get(parent.rsplit("/", 1)[-1], []))


class FakeKnowledge(SpannerKnowledgeReader):
    """The real reader's ``similar`` over a scripted ``similar_incidents``; the
    other graph reads are scripted. *indexed* answers ``pr_indexed`` in turn and
    repeats its last answer."""

    def __init__(self, rows=(), *, raises=None, indexed=(True,), dims=768):
        super().__init__(None, similar_fn=self._similar_incidents)
        self.rows = list(rows)
        self.raises = raises
        self.indexed = list(indexed)
        self.dims = dims
        self.asked = []
        self.snapshots = []
        self.pr_checks = []

    def _similar_incidents(self, database, text, *, k):
        self.asked.append((text, k))
        if self.raises is not None:
            raise self.raises
        return list(self.rows)

    def nearest_snapshot(self, sha):
        self.snapshots.append(sha)
        return f"agentic-ecommerce@{sha[:12]}"

    def pr_indexed(self, number):
        self.pr_checks.append(number)
        return self.indexed.pop(0) if len(self.indexed) > 1 else self.indexed[0]

    def predict_dims(self):
        return self.dims


class FakeEnqueuer:
    def __init__(self):
        self.calls = []

    def enqueue(self, *, queue, path, body, task_id, schedule_in_s=0):
        self.calls.append(
            {"queue": queue, "path": path, "body": body, "task_id": task_id}
        )
        return "created"


class FakeSandbox:
    """Scripted results by a substring of the command. The patch command writes
    *patch* to ``ws.out/fix.patch``. Each test command advances *clock* by
    *seconds_per_test*."""

    def __init__(self, *, patch="", results=None, clock=None, seconds_per_test=0):
        self.ws = None
        self.patch = patch
        self.results = results or {}
        self.clock = clock
        self.seconds_per_test = seconds_per_test
        self.commands = []
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def close(self):
        self.closed = True

    def exec(self, command, *, workdir, timeout_s):
        self.commands.append((command, workdir, timeout_s))
        if "fix.patch" in command:
            (self.ws.out / "fix.patch").write_text(self.patch, encoding="utf-8")
            return ExecResult(0, "", "", 30, False)
        if TEST_COMMAND in command and self.clock is not None:
            self.clock.advance(self.seconds_per_test)
        for needle, result in self.results.items():
            if needle in command:
                return result(command) if callable(result) else result
        return ExecResult(0, "1 passed in 0.10s", "", 100, False)

    def test_commands(self):
        return [c for c in self.commands if TEST_COMMAND in c[0]]


def make_tiny_repo(path: Path) -> None:
    """A git repository shaped like this one: the Cymbal Store projects and their data."""
    for project in SHOP_PROJECTS:
        (path / "shop" / project).mkdir(parents=True)
        (path / "shop" / project / "pyproject.toml").write_text(
            f'[project]\nname = "shop-{project}"\n'
        )
    (path / "shop" / "data" / "catalog").mkdir(parents=True)
    (path / "shop" / "data" / "catalog" / "tiers.txt").write_text("Cymbal 会員ランク regular/silver/gold/vip\n")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "tiny"]):
        subprocess.run(
            ["git", "-C", str(path), *args],
            env=GIT_ENV,
            check=True,
            capture_output=True,
        )


class TinyRepoCloner:
    def __init__(self, raises=None):
        self.raises = raises
        self.calls = []

    def __call__(self, ws, repo, sha):
        self.calls.append((repo, sha))
        if self.raises is not None:
            raise self.raises
        make_tiny_repo(ws.pristine)
        make_tiny_repo(ws.repo)


class FakeMint:
    def __init__(self, raises=None):
        self.raises = raises
        self.calls = []

    def __call__(self, min_valid_s):
        self.calls.append(min_valid_s)
        if self.raises is not None:
            raise self.raises
        return ReaderToken(token=READER_TOKEN, expiry=NOW + timedelta(hours=1))


@dataclass
class World:
    settings: object
    clock: FakeClock
    store: FakeStore
    runner: FakeRunner
    orchestrator: FakeOrchestrator
    github: FakeGitHub
    knowledge: FakeKnowledge
    enqueuer: FakeEnqueuer
    sandbox: FakeSandbox
    cloner: TinyRepoCloner
    mint: FakeMint
    verifier_calls: list
    deps: AgentDeps


def make_settings(tmp_path: Path, **env):
    skills = tmp_path / "skills-src" / "gql"
    skills.mkdir(parents=True, exist_ok=True)
    (skills / "SKILL.md").write_text("---\nname: gql\ndescription: x\n---\n")
    harness = tmp_path / "replay-src.py"
    harness.write_text("print('replay')\n")
    return load_settings(
        {
            **REQUIRED_ENV,
            "WORKSPACE_ROOT": str(tmp_path / "workspace"),
            "SKILLS_DIR": str(tmp_path / "skills-src"),
            "REPLAY_HARNESS": str(harness),
            **env,
        }
    )


def make_world(
    tmp_path: Path,
    incidents,
    *,
    alerts=None,
    runner=None,
    knowledge=None,
    sandbox=None,
    cloner=None,
    mint=None,
    verifier=None,
    clock=None,
    env=None,
) -> World:
    clock = clock or FakeClock()
    settings = make_settings(tmp_path, **(env or {}))
    if alerts is None:
        alerts = {
            doc["incident_id"]: [alert_doc()]
            for doc in incidents
            if doc["trigger"] == "alert"
        }
    store = FakeStore(incidents, alerts, clock=clock)
    runner = runner or FakeRunner()
    orchestrator = FakeOrchestrator()
    github = FakeGitHub()
    knowledge = knowledge or FakeKnowledge()
    enqueuer = FakeEnqueuer()
    sandbox = sandbox or FakeSandbox()
    cloner = cloner or TinyRepoCloner()
    mint = mint or FakeMint()
    verifier_calls = []

    def sandbox_factory(ws):
        sandbox.ws = ws
        return sandbox

    def verifier_factory(ws, token, deploys, alerts):
        verifier_calls.append((ws, token, deploys, alerts))
        return verifier or FakeVerifier()

    deps = AgentDeps(
        store=store,
        runner=runner,
        orchestrator=orchestrator,
        github=github,
        run_client=FakeRunClient(),
        knowledge=knowledge,
        enqueuer=enqueuer,
        mint_token=mint,
        sandbox_factory=sandbox_factory,
        cloner=cloner,
        verifier_factory=verifier_factory,
        firestore_reader=lambda token: object(),
        clock=clock,
    )
    return World(
        settings,
        clock,
        store,
        runner,
        orchestrator,
        github,
        knowledge,
        enqueuer,
        sandbox,
        cloner,
        mint,
        verifier_calls,
        deps,
    )
