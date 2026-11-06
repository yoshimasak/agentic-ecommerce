import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from google.cloud import run_v2
from shop_knowledge.incidents import SimilarIncident
from sre_common.github import PullInfo

from sre_agent.config import load_settings
from sre_agent.context import (
    SYNTHETIC_EXCLUSIONS,
    RevisionInfo,
    choose_primary,
    deploy_context,
    investigation_context,
    list_recent_revisions,
)
from sre_agent.workspace import Workspace

PROJECT = "demo-project"
REGION = "asia-northeast1"
SINCE = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
OPENED = datetime(2026, 11, 2, 9, 30, 12, tzinfo=UTC)
FULL_SHA = "0123456789abcdef0123456789abcdef01234567"
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


def revision(service, suffix, created, *, sha="", env=None, secrets=None):
    """A Cloud Run revision as RevisionsClient.list_revisions returns it."""
    variables = [run_v2.EnvVar(name=k, value=v) for k, v in (env or {}).items()]
    variables += [
        run_v2.EnvVar(
            name=k,
            value_source=run_v2.EnvVarSource(
                secret_key_ref=run_v2.SecretKeySelector(secret=s, version="latest")
            ),
        )
        for k, s in (secrets or {}).items()
    ]
    return run_v2.Revision(
        name=f"projects/{PROJECT}/locations/{REGION}/services/{service}/revisions/{service}-{suffix}",
        create_time=created,
        labels={"commit-sha": sha} if sha else {},
        containers=[
            run_v2.Container(
                image=f"{REGION}-docker.pkg.dev/{PROJECT}/shop/{service}:{sha or 'x'}",
                env=variables,
            )
        ],
    )


class FakeRunClient:
    def __init__(self, revisions):
        self.revisions = revisions
        self.parents = []

    def list_revisions(self, *, parent):
        self.parents.append(parent)
        # Oldest first: the caller must not rely on the listing order.
        service = parent.rsplit("/", 1)[-1]
        return sorted(self.revisions.get(service, []), key=lambda r: r.create_time)


class FakeGitHub:
    def __init__(self):
        self.resolved = []
        self.pulled = []

    def resolve_commit(self, ref):
        self.resolved.append(ref)
        return {"0123456789ab": FULL_SHA}.get(ref)

    def pulls_for_commit(self, sha):
        self.pulled.append(sha)
        return [
            PullInfo(
                number=7,
                url="https://github.com/yoshimasak/agentic-ecommerce/pull/7",
                title="refactor logging",
                state="closed",
                draft=False,
                merged_at=datetime(2026, 11, 2, 7, 30, tzinfo=UTC),
                merge_commit_sha=FULL_SHA,
                head_ref="feature/refactor",
                head_sha="f" * 40,
            )
        ]


def info(service, suffix, created, *, full_sha=None):
    return RevisionInfo(
        service=service,
        name=f"{service}-{suffix}",
        created_at=created,
        commit_sha_label=full_sha[:12] if full_sha else "",
        full_sha=full_sha,
        image="image",
        env={},
        env_changes=[],
        pulls=[],
    )


def alert(signal, started_at, *, service=None, alert_id=None):
    """An incident's alert doc: the normalized alert plus received_at."""
    return {
        "source": "cloud_monitoring",
        "alert_id": alert_id or f"0.{signal}",
        "state": "open",
        "system": "cymbal-shop",
        "signal": signal,
        "policy": f"shop-{signal.replace('_', '-')}",
        "severity": "ERROR",
        "started_at": started_at,
        "ended_at": None,
        "summary": f"{signal} is above the threshold",
        "url": "https://console.cloud.google.com/monitoring/alerting/incidents/x",
        "resource_type": "cloud_run_revision",
        "resource_labels": {"service_name": service} if service else {},
        "metric_type": f"logging.googleapis.com/user/{signal}",
        "metric_labels": {} if service else {"reason": "task_redelivery"},
        "observed_value": 3.0,
        "threshold_value": 1.0,
        "synthetic": False,
        "raw": {"incident": {"documentation": {"content": "runbook"}}},
        "received_at": started_at + timedelta(seconds=40),
    }


def workspace_at(root):
    root = Path(root)
    return Workspace(
        root=root,
        repo=root / "repo",
        pristine=root.parent / ".pristine" / root.name / "repo",
        replay=root / "replay",
        tools=root / "tools",
        out=root / "out",
        home=root / "home",
        scratch=root / "scratch",
        skills=root / "skills",
        harness_data=Path("/tmp/sre-harness") / root.name,
    )


def incident(trigger="alert", conversation_id=None):
    return {
        "incident_id": "inc-20261102-093012-a1b2c3",
        "trigger": trigger,
        "opened_at": OPENED,
        "conversation_id": conversation_id,
        "primary": {
            "service": "shop-api",
            "revision": "shop-api-00007-88s",
            "sha": FULL_SHA,
        },
    }


def test_revisions_with_env_changes_and_secret_masking():
    client = FakeRunClient(
        {
            "shop-api": [
                revision(
                    "shop-api",
                    "00007-88s",
                    SINCE + 5 * MINUTE,
                    sha="0123456789ab",
                    env={"TASKS_QUEUE": "inference-drill", "REGION": REGION},
                ),
                revision(
                    "shop-api",
                    "00006-x2k",
                    SINCE - 2 * HOUR,
                    sha="9030ff269f9f",
                    env={"TASKS_QUEUE": "inference", "REGION": REGION},
                ),
            ],
            "shop-worker": [
                revision(
                    "shop-worker",
                    "00011-9cj",
                    SINCE - HOUR,
                    env={"LANGFUSE_BASE_URL": "http://10.10.1.10:3000"},
                    secrets={
                        "LANGFUSE_SECRET_KEY": "langfuse-secret-key",
                        "LANGFUSE_PUBLIC_KEY": "projects/425394763663/secrets/langfuse-public-key",
                    },
                )
            ],
        }
    )

    api = list_recent_revisions(
        client, project=PROJECT, region=REGION, service="shop-api", since=SINCE
    )

    assert client.parents == [
        f"projects/{PROJECT}/locations/{REGION}/services/shop-api"
    ]
    assert [r.name for r in api] == ["shop-api-00007-88s", "shop-api-00006-x2k"]
    newer = api[0]
    assert newer.env_changes == ["TASKS_QUEUE: inference → inference-drill"]
    assert (newer.service, newer.created_at) == ("shop-api", SINCE + 5 * MINUTE)
    assert newer.commit_sha_label == "0123456789ab"
    assert newer.image.endswith("/shop-api:0123456789ab")
    assert newer.env == {"TASKS_QUEUE": "inference-drill", "REGION": REGION}
    assert (newer.full_sha, newer.pulls) == (None, [])

    (agent,) = list_recent_revisions(
        client, project=PROJECT, region=REGION, service="shop-worker", since=SINCE
    )
    assert agent.env["LANGFUSE_SECRET_KEY"] == "<secret:langfuse-secret-key>"
    assert agent.env["LANGFUSE_PUBLIC_KEY"] == "<secret:langfuse-public-key>"
    assert agent.commit_sha_label == ""
    assert agent.env_changes == []


def test_revisions_include_the_one_serving_at_window_start():
    client = FakeRunClient(
        {
            "shop-api": [
                revision("shop-api", "00001-aaa", SINCE - 3 * HOUR, env={"A": "1"}),
                revision(
                    "shop-api",
                    "00002-bbb",
                    SINCE - 2 * HOUR,
                    env={"A": "2", "B": "x"},
                ),
                revision("shop-api", "00003-ccc", SINCE + 5 * MINUTE, env={"A": "2"}),
            ],
            "shop-web": [
                revision("shop-web", f"0000{n}-ddd", SINCE + n * MINUTE)
                for n in (1, 2, 3)
            ]
            + [revision("shop-web", "00000-ddd", SINCE - HOUR)],
        }
    )

    result = list_recent_revisions(
        client, project=PROJECT, region=REGION, service="shop-api", since=SINCE
    )

    assert [r.name for r in result] == ["shop-api-00003-ccc", "shop-api-00002-bbb"]
    # Each revision is compared with the next-older one, listed or not.
    assert result[0].env_changes == ["-B"]
    assert result[1].env_changes == ["A: 1 → 2", "+B=x"]
    # At most `limit` revisions after `since`, plus the one serving at `since`.
    capped = list_recent_revisions(
        client,
        project=PROJECT,
        region=REGION,
        service="shop-web",
        since=SINCE,
        limit=2,
    )
    assert [r.name for r in capped] == [
        "shop-web-00003-ddd",
        "shop-web-00002-ddd",
        "shop-web-00000-ddd",
    ]


def test_deploy_context_resolves_full_sha_and_pulls():
    client = FakeRunClient(
        {
            "shop-api": [
                revision(
                    "shop-api", "00007-88s", SINCE + 5 * MINUTE, sha="0123456789ab"
                ),
                revision("shop-api", "00006-x2k", SINCE - HOUR, sha="deadbeef0000"),
            ],
            "shop-worker": [
                revision(
                    "shop-worker", "00012-abc", SINCE + 6 * MINUTE, sha="0123456789ab"
                ),
                revision("shop-worker", "00011-9cj", SINCE - HOUR),
            ],
        }
    )
    github = FakeGitHub()

    deploys = deploy_context(
        client,
        github,
        services=["shop-api", "shop-worker", "shop-api"],
        window_start=SINCE,
        project=PROJECT,
        region=REGION,
    )

    assert list(deploys) == ["shop-api", "shop-worker"]
    api_new, api_old = deploys["shop-api"]
    assert api_new.full_sha == FULL_SHA
    assert api_new.pulls == [7]
    # A label GitHub cannot resolve, and a revision with no label.
    assert (api_old.full_sha, api_old.pulls) == (None, [])
    agent_new, agent_old = deploys["shop-worker"]
    assert (agent_new.full_sha, agent_new.pulls) == (FULL_SHA, [7])
    assert (agent_old.full_sha, agent_old.pulls) == (None, [])
    # Each label is resolved once, however many services run it.
    assert github.resolved == ["0123456789ab", "deadbeef0000"]
    assert github.pulled == [FULL_SHA]


def test_choose_primary_is_deterministic():
    window_start = OPENED - 30 * MINUTE
    api_deploy = info(
        "shop-api", "00007-88s", OPENED - 10 * MINUTE, full_sha=FULL_SHA
    )
    deploys = {
        "shop-api": [
            # A deploy after the incident opened is neither the pointer nor the one
            # that served.
            info("shop-api", "00008-zzz", OPENED + 5 * MINUTE),
            api_deploy,
            info("shop-api", "00006-x2k", window_start - HOUR),
        ],
        "shop-worker": [info("shop-worker", "00011-9cj", window_start - HOUR)],
    }
    alerts = [
        alert("duplicate_charge", OPENED - 2 * MINUTE),
        alert("http_5xx", OPENED - MINUTE, service="shop-api"),
    ]

    chosen = choose_primary(
        alerts, deploys, window_start=window_start, opened_at=OPENED
    )
    assert chosen == ("shop-api", api_deploy)
    assert (
        choose_primary(
            list(reversed(alerts)), deploys, window_start=window_start, opened_at=OPENED
        )
        == chosen
    )
    # A deploy inside the window wins over the alerts' service names.
    agent_deploy = info("shop-worker", "00012-abc", OPENED - 5 * MINUTE)
    with_agent = {**deploys, "shop-worker": [agent_deploy]}
    assert choose_primary(
        alerts, with_agent, window_start=window_start, opened_at=OPENED
    ) == ("shop-worker", agent_deploy)

    # No deploy in the window: the service most alerts carry, and its revision that
    # served when the incident opened.
    serving = info("shop-api", "00006-x2k", window_start - HOUR)
    quiet = {
        "shop-api": [serving],
        "shop-web": [info("shop-web", "00004-q1w", window_start - 2 * HOUR)],
    }
    by_count = [
        alert("http_5xx", OPENED, service="shop-web", alert_id="0.a"),
        alert("http_5xx", OPENED, service="shop-api", alert_id="0.b"),
        alert("http_5xx", OPENED, service="shop-api", alert_id="0.c"),
    ]
    for order in (by_count, list(reversed(by_count))):
        assert choose_primary(
            order, quiet, window_start=window_start, opened_at=OPENED
        ) == ("shop-api", serving)

    # No service name anywhere and no deploy in the window: the default primary
    # (shop-api), with no revision when none is listed for it.
    no_names = [alert("duplicate_charge", OPENED), alert("payment_latency", OPENED)]
    without_api = {k: v for k, v in quiet.items() if k != "shop-api"}
    assert choose_primary(
        no_names, without_api, window_start=window_start, opened_at=OPENED
    ) == ("shop-api", None)


def test_investigation_context_keys(base_env):
    settings = load_settings()
    ws = workspace_at("/w/r1")
    alerts = [
        alert("duplicate_charge", OPENED - 4 * MINUTE),
        alert("http_5xx", OPENED - 5 * MINUTE, service="shop-api"),
    ]
    deploys = {
        "shop-api": [
            info("shop-api", "00007-88s", OPENED - 10 * MINUTE, full_sha=FULL_SHA)
        ]
    }
    similar = [
        SimilarIncident(
            incident_key="inc-20261020-101500-0f0f0f",
            title="チャット画面の文字化け",
            issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/3",
            root_cause="文字コードの指定漏れ",
            fix_pr_url="",
            distance=0.12,
        )
    ]

    ctx = investigation_context(
        incident(),
        alerts,
        deploys,
        similar,
        "agentic-ecommerce@0123456789ab",
        ws,
        settings,
        now=OPENED + 20 * MINUTE,
    )

    assert set(ctx) == {
        "incident_id",
        "trigger",
        "window",
        "alerts",
        "deploys",
        "primary",
        "similar_incidents",
        "conversation_id",
        "workspace",
        "knowledge",
        "synthetic_exclusions",
        "langfuse_ui",
    }
    # The earliest alert started at 09:25:12, so the window opens 30 minutes before.
    assert ctx["window"] == {
        "start": "2026-11-02T08:55:12Z",
        "end": "2026-11-02T09:50:12Z",
    }
    assert ctx["incident_id"] == "inc-20261102-093012-a1b2c3"
    assert (ctx["trigger"], ctx["conversation_id"]) == ("alert", None)
    assert [a["alert_key"] for a in ctx["alerts"]] == [
        "cloud_monitoring:0.http_5xx",
        "cloud_monitoring:0.duplicate_charge",
    ]
    assert all("raw" not in a for a in ctx["alerts"])
    assert ctx["deploys"]["shop-api"][0]["created_at"] == "2026-11-02T09:20:12Z"
    assert ctx["primary"] == incident()["primary"]
    assert ctx["similar_incidents"][0]["incident_key"] == "inc-20261020-101500-0f0f0f"
    assert ctx["workspace"] == {
        "root": "/w/r1",
        "repo": "/w/r1/repo",
        "replay": "/w/r1/replay",
        "tools": "/w/r1/tools",
        "out": "/w/r1/out",
        "scratch": "/w/r1/scratch",
        "skills": "/w/r1/skills",
    }
    assert ctx["knowledge"] == {
        "database": "projects/demo-project/instances/sre-knowledge/databases/shop-graph",
        "graph": "code_graph_a",
        "snapshot": "agentic-ecommerce@0123456789ab",
    }
    assert ctx["langfuse_ui"] == "http://localhost:3000/project/cymbal-shop"
    assert json.loads(json.dumps(ctx, ensure_ascii=False)) == ctx

    # A manual incident has no alerts: the window opens 30 minutes before opened_at.
    manual = investigation_context(
        incident("manual", "conv-1"), [], {}, [], None, ws, settings
    )
    assert manual["window"]["start"] == "2026-11-02T09:00:12Z"
    assert manual["knowledge"]["snapshot"] is None
    json.dumps(manual)


def test_requested_conversation_is_never_excluded(base_env):
    settings = load_settings()
    ws = workspace_at("/w/r1")
    prefixes = ["p2-trace-", "p2-eval-", "drill-"]

    manual = investigation_context(
        incident("manual", "drill-a-3"), [], {}, [], None, ws, settings
    )

    exclusions = manual["synthetic_exclusions"]
    assert exclusions["never_exclude"] == ["drill-a-3"]
    assert exclusions["conversation_prefixes"] == prefixes
    assert {k: v for k, v in exclusions.items() if k != "never_exclude"} == (
        SYNTHETIC_EXCLUSIONS
    )
    assert SYNTHETIC_EXCLUSIONS == {
        "log_names": ["cymbal-shop-synthetic"],
        "log_labels": {"synthetic": "true"},
        "request_ids": ["synthetic-check", "it-synthetic"],
        "langfuse_environments": ["it"],
        "conversation_prefixes": prefixes,
    }
    # The context holds a copy: changing it leaves the shared list alone.
    exclusions["conversation_prefixes"].append("p4drill-")
    assert SYNTHETIC_EXCLUSIONS["conversation_prefixes"] == prefixes

    from_alerts = investigation_context(
        incident(),
        [alert("http_5xx", OPENED, service="shop-api")],
        {},
        [],
        None,
        ws,
        settings,
    )
    assert from_alerts["synthetic_exclusions"]["never_exclude"] == []
