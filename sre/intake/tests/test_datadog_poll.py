"""POST /datadog/poll: Datadog monitor alert events, pulled through the Datadog API."""

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sre_common.incidents import GroupResult, RunTicket
from sre_intake.config import load_intake_settings
from sre_intake.datadog_poll import DatadogApi, event_transition, title_transition
from sre_intake.main import create_app

INC = "inc-20261102-094000-a1b2c3"
TEMPLATE = Path(__file__).resolve().parents[3] / "infra/datadog/webhook-payload.json"
API_KEY = "dd-api-key-0123456789abcdef"
APP_KEY = "dd-app-key-fedcba9876543210"
INTAKE_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "GITHUB_REPO": "yoshimasak/agentic-ecommerce",
}
DATADOG_ENV = {
    "DATADOG_SITE": "us5.datadoghq.com",
    "DATADOG_API_KEY": API_KEY,
    "DATADOG_APP_KEY": APP_KEY,
}
# Monitors as infra/datadog defines them: id -> (name, signal, severity, resource
# type, priority, query).
MONITORS = {
    4321: (
        "cymbal-shop-http-5xx",
        "http_5xx",
        "ERROR",
        "cloud_run_revision",
        2,
        "sum(last_10m):sum:gcp.run.request_count{service_name:shop-*,response_code_class:5xx} by {service_name}.as_count() > 50",
    ),
    4324: (
        "cymbal-shop-loyalty-points-zero",
        "loyalty_points_zero",
        "WARNING",
        "generic_task",
        3,
        "avg(last_10m):avg:gcp.logging.user.order_accepted_zero_points{*} by {prompt_version,check} < 0.6",
    ),
}
STATUS = {
    "Triggered": "error",
    "Re-Triggered": "error",
    "Renotify": "error",
    "Recovered": "ok",
    "Warn": "warn",
    "No Data": "warn",
}


def by_event_id(event_log):
    """The event log's records keyed by Datadog event id (the log itself keys on the
    stable dedup key)."""
    return {r["datadog_event_id"]: r for r in event_log.records.values()}


def dd_monitor(monitor_id: int, system: str = "cymbal-shop") -> dict:
    """A monitor as GET /api/v1/monitor lists it."""
    name, signal, severity, resource_type, priority, query = MONITORS[monitor_id]
    return {
        "id": monitor_id,
        "name": name,
        "type": "query alert",
        "query": query,
        "message": "[Cymbal Store] Datadog の監視です。",
        "priority": priority,
        "overall_state": "Alert",
        "tags": [
            f"system:{system}",
            f"signal:{signal}",
            f"policy:{name}",
            f"severity:{severity}",
            f"resource_type:{resource_type}",
        ],
    }


def dd_event(
    event_id: str,
    transition: str,
    group: str,
    *,
    ago_s: float,
    monitor_id: int = 4321,
    title: str | None = None,
) -> dict:
    """A monitor alert event as GET /api/v2/events lists it."""
    name, signal, _, _, priority, query = MONITORS[monitor_id]
    timestamp_ms = int((time.time() - ago_s) * 1000)
    if title is None:
        title = f"[P{priority}] [{transition} on {{{group}}}] {name}"
    tags = ["monitor", *group.split(","), "system:cymbal-shop", f"signal:{signal}"]
    return {
        "id": event_id,
        "type": "event",
        "attributes": {
            "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "tags": tags,
            "message": "%%%\n[Cymbal Store] Datadog の監視です。\n%%%",
            "attributes": {
                "aggregation_key": f"{monitor_id}:{group}",
                "evt": {"id": f"81234{len(event_id)}", "source_id": 36},
                "monitor": {
                    "id": monitor_id,
                    "name": name,
                    "query": query,
                    "groups": [group],
                    "tags": dd_monitor(monitor_id)["tags"],
                    "type": "query alert",
                },
                "monitor_groups": [group],
                "monitor_id": monitor_id,
                "priority": str(priority),
                "status": STATUS[transition],
                "tags": tags,
                "timestamp": timestamp_ms,
                "title": title,
            },
        },
    }


def ts(event: dict) -> int:
    return event["attributes"]["attributes"]["timestamp"]


def key(event: dict, monitor_id: int = 4321) -> str:
    """The alert key of a cycle the event opened."""
    group = event["attributes"]["attributes"]["monitor_groups"][0]
    return f"datadog:{monitor_id}:{ts(event)}:{group}"


class FakeDatadog:
    """Datadog's monitor and event list endpoints behind an httpx MockTransport.

    The events endpoint applies the time filter and the ``@monitor.id`` terms of the
    query, sorts by ``sort`` and pages by ``page_size`` when it is set.
    """

    def __init__(self) -> None:
        self.monitors = [dd_monitor(4321), dd_monitor(4324)]
        self.events: list[dict] = []
        self.page_size: int | None = None
        self.status = 200
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"errors": ["Forbidden"]})
        if request.url.path == "/api/v1/monitor":
            return httpx.Response(200, json=self.monitors)
        if request.url.path != "/api/v2/events":
            return httpx.Response(404, json={"errors": ["Not found"]})
        params = request.url.params
        ids = {
            int(i) for i in re.findall(r"@monitor\.id:(\d+)", params["filter[query]"])
        }
        start, end = int(params["filter[from]"]), int(params["filter[to]"])
        # An event without a timestamp passes the time filter, so tests can serve one.
        matching = sorted(
            (
                e
                for e in self.events
                if e["attributes"]["attributes"]["monitor_id"] in ids
                and start
                <= e["attributes"]["attributes"].get("timestamp", start)
                <= end
            ),
            key=lambda e: e["attributes"]["attributes"].get("timestamp", 0),
            reverse=params.get("sort") == "-timestamp",
        )
        offset = int(params.get("page[cursor]", "0"))
        size = self.page_size or len(matching) or 1
        page = matching[offset : offset + size]
        body: dict = {"data": page, "meta": {"page": {}}}
        if offset + size < len(matching):
            body["meta"]["page"]["after"] = str(offset + size)
        return httpx.Response(200, json=body)

    def event_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == "/api/v2/events"]


class FakeEventLog:
    """The in-memory record of handled Datadog event ids."""

    def __init__(self) -> None:
        self.records: dict[str, dict] = {}
        self.error: Exception | None = None

    def seen(self, event_ids) -> set[str]:
        if self.error is not None:
            raise self.error
        return {event_id for event_id in event_ids if event_id in self.records}

    def mark(self, event_id: str, record: dict) -> None:
        if self.error is not None:
            raise self.error
        self.records[event_id] = record


@pytest.fixture
def datadog() -> FakeDatadog:
    return FakeDatadog()


@pytest.fixture
def event_log() -> FakeEventLog:
    return FakeEventLog()


def make_client(store, enqueuer, orchestrator, datadog, event_log, env) -> TestClient:
    settings = load_intake_settings(env)
    api = DatadogApi(
        "us5.datadoghq.com",
        API_KEY,
        APP_KEY,
        httpx.Client(transport=httpx.MockTransport(datadog.handle)),
    )
    app = create_app(
        store, enqueuer, orchestrator, settings, datadog=api, datadog_events=event_log
    )
    return TestClient(app)


@pytest.fixture
def client(store, enqueuer, orchestrator, datadog, event_log) -> TestClient:
    env = {**INTAKE_ENV, **DATADOG_ENV}
    return make_client(store, enqueuer, orchestrator, datadog, event_log, env)


def grouped(store) -> list[tuple[str, str]]:
    return [
        (call["alert"].alert_key, call["alert"].state)
        for name, call in store.calls
        if name == "group_alert"
    ]


def test_datadog_poll_disabled_without_datadog_env(
    store, enqueuer, orchestrator, datadog, event_log
):
    client = make_client(store, enqueuer, orchestrator, datadog, event_log, INTAKE_ENV)
    datadog.events = [
        dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60)
    ]
    response = client.post("/datadog/poll")
    assert response.status_code == 204
    assert response.content == b""
    assert datadog.requests == []
    assert store.calls == []
    assert event_log.records == {}


def test_datadog_poll_reads_shop_monitors_and_their_events(client, datadog, store):
    store.group_result = GroupResult("joined", INC, None)
    datadog.page_size = 1
    datadog.events = [
        dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=120),
        dd_event("ev-2", "Triggered", "service_name:shop-worker", ago_s=60),
    ]
    before_ms = int(time.time() * 1000)
    response = client.post("/datadog/poll")
    after_ms = int(time.time() * 1000)
    assert response.status_code == 200

    monitors, first, second = datadog.requests
    assert (monitors.method, monitors.url.host, monitors.url.path) == (
        "GET",
        "api.us5.datadoghq.com",
        "/api/v1/monitor",
    )
    assert dict(monitors.url.params) == {"monitor_tags": "system:cymbal-shop"}
    for request in datadog.requests:
        assert request.headers["DD-API-KEY"] == API_KEY
        assert request.headers["DD-APPLICATION-KEY"] == APP_KEY
    params = first.url.params
    assert params["filter[query]"] == "@monitor.id:4321 OR @monitor.id:4324"
    assert before_ms <= int(params["filter[to]"]) <= after_ms
    assert int(params["filter[to]"]) - int(params["filter[from]"]) == 21600 * 1000
    assert (params["sort"], params["page[limit]"]) == ("-timestamp", "1000")
    assert "page[cursor]" not in params
    # The second page repeats the query with the cursor of the first.
    assert second.url.params["page[cursor]"] == "1"
    assert second.url.params["filter[query]"] == params["filter[query]"]

    assert grouped(store) == [
        (key(datadog.events[0]), "open"),
        (key(datadog.events[1]), "open"),
    ]
    assert response.json() == {
        "status": "polled",
        "monitors": 2,
        "events": 2,
        "handled": 2,
        "skipped": 0,
        "unreadable": 0,
    }


def test_datadog_poll_page_cap_keeps_the_newest_events(
    client, datadog, store, json_logs
):
    store.group_result = GroupResult("joined", INC, None)
    datadog.page_size = 1
    datadog.events = [
        dd_event(f"ev-{n}", "Triggered", f"service_name:svc-{n}", ago_s=700 - 100 * n)
        for n in range(7)
    ]
    response = client.post("/datadog/poll")
    assert response.status_code == 200
    assert len(datadog.event_requests()) == 5
    # Five pages of one event each, newest first: the two oldest are cut off.
    assert grouped(store) == [(key(event), "open") for event in datadog.events[2:]]
    [line] = json_logs("datadog_events_truncated")
    assert (line["severity"], line["pages"], line["events"]) == ("WARNING", 5, 5)


def test_datadog_poll_triggered_event_opens_alert_once(
    client, datadog, store, enqueuer, event_log, json_logs
):
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    event = dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=90)
    datadog.events = [event]

    first = client.post("/datadog/poll")
    assert first.status_code == 200
    assert first.json()["handled"] == 1
    [(name, call)] = store.calls
    alert = call["alert"]
    assert alert.alert_key == f"datadog:4321:{ts(event)}:service_name:shop-api"
    assert (alert.source, alert.state, alert.system, alert.signal, alert.policy) == (
        "datadog",
        "open",
        "cymbal-shop",
        "http_5xx",
        "cymbal-shop-http-5xx",
    )
    assert (alert.severity, alert.resource_type) == ("ERROR", "cloud_run_revision")
    assert alert.resource_labels == {"service_name": "shop-api"}
    assert alert.metric_type == "gcp.run.request_count"
    assert alert.url == "https://us5.datadoghq.com/monitors/4321"
    assert (
        alert.summary == "[P2] [Triggered on {service_name:shop-api}] cymbal-shop-http-5xx"
    )
    assert alert.synthetic is False
    assert alert.raw["event_id"] == "ev-1"
    assert alert.raw["transition"] == "Triggered"
    # The payload has every key of the sre-datadog-v1 template.
    assert set(json.loads(TEMPLATE.read_text(encoding="utf-8"))) <= set(alert.raw)
    assert alert.raw["schema"] == "sre-datadog-v1"
    assert alert.started_at == datetime.fromtimestamp(ts(event) / 1000, tz=UTC)
    assert [task["task_id"] for task in enqueuer.calls] == [f"investigation-{INC}-a1"]
    [line] = json_logs("alert_received")
    assert (line["source"], line["test_marker"], line["datadog_event_id"]) == (
        "datadog",
        False,
        "ev-1",
    )
    assert line["outcome"] == "created"
    assert by_event_id(event_log)["ev-1"]["outcome"] == "created"

    # The next poll sees the same event and skips it by its id.
    again = client.post("/datadog/poll")
    assert again.status_code == 200
    assert again.json() == {
        "status": "polled",
        "monitors": 2,
        "events": 1,
        "handled": 0,
        "skipped": 0,
        "unreadable": 0,
    }
    assert len(store.calls) == 1
    assert len(enqueuer.calls) == 1


def test_datadog_poll_pairs_recovery_and_retrigger_with_their_cycle(
    client, datadog, store
):
    store.group_result = GroupResult("joined", INC, None)
    api, worker, web = (
        "service_name:shop-api",
        "service_name:shop-worker",
        "service_name:shop-web",
    )
    trigger = dd_event("ev-1", "Triggered", api, ago_s=3000)
    retrigger = dd_event("ev-2", "Re-Triggered", api, ago_s=2400)
    other_group = dd_event("ev-3", "Triggered", worker, ago_s=2300)
    recovery = dd_event("ev-4", "Recovered", api, ago_s=1800)
    next_cycle = dd_event("ev-5", "Triggered", api, ago_s=1200)
    next_recovery = dd_event("ev-6", "Recovered", api, ago_s=600)
    orphan = dd_event("ev-7", "Recovered", web, ago_s=300)
    datadog.events = [
        orphan,
        next_recovery,
        recovery,
        trigger,
        next_cycle,
        retrigger,
        other_group,
    ]

    response = client.post("/datadog/poll")
    assert response.status_code == 200
    assert response.json()["handled"] == 7
    assert grouped(store) == [
        (key(trigger), "open"),
        (key(trigger), "open"),
        (key(other_group), "open"),
        (key(trigger), "closed"),
        (key(next_cycle), "open"),
        (key(next_cycle), "closed"),
        # A recovery whose trigger the poller never saw closes nothing it knows.
        (key(orphan), "closed"),
    ]
    assert len({key(trigger), key(next_cycle), key(other_group), key(orphan)}) == 4


def test_datadog_poll_ignores_old_events_but_pairs_with_them(client, datadog, store):
    store.group_result = GroupResult("closed_updated", INC, None)
    old_trigger = dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=7200)
    recovery = dd_event("ev-2", "Recovered", "service_name:shop-api", ago_s=600)
    datadog.events = [old_trigger, recovery]

    response = client.post("/datadog/poll")
    assert response.status_code == 200
    assert response.json()["handled"] == 1
    assert grouped(store) == [(key(old_trigger), "closed")]


def test_datadog_poll_skips_unhandled_transitions_once(
    client, datadog, store, event_log, json_logs
):
    datadog.events = [
        dd_event("ev-1", "Warn", "service_name:shop-api", ago_s=300),
        dd_event("ev-2", "No Data", "service_name:shop-api", ago_s=200),
        dd_event("ev-3", "Renotify", "service_name:shop-api", ago_s=100),
    ]
    response = client.post("/datadog/poll")
    assert response.status_code == 200
    assert response.json()["skipped"] == 3
    assert store.calls == []
    lines = json_logs("datadog_event_skipped")
    assert [line["reason"] for line in lines] == [
        "transition:Warn",
        "transition:No Data",
        "transition:Renotify",
    ]
    assert sorted(by_event_id(event_log)) == ["ev-1", "ev-2", "ev-3"]

    again = client.post("/datadog/poll")
    assert again.json()["skipped"] == 0
    assert json_logs("datadog_event_skipped") == lines


def test_datadog_poll_test_notification_is_synthetic(client, datadog, store, json_logs):
    store.group_result = GroupResult("ignored_synthetic", None, None)
    title = "[P2] [Triggered on {service_name:shop-api}] [TEST] cymbal-shop-http-5xx"
    datadog.events = [
        dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60, title=title)
    ]
    response = client.post("/datadog/poll")
    assert response.status_code == 200
    [(_, call)] = store.calls
    assert call["alert"].synthetic is True
    [line] = json_logs("alert_received")
    assert (line["test_marker"], line["outcome"]) == (True, "ignored_synthetic")


def test_datadog_poll_selftest_group_is_synthetic(client, datadog, store):
    store.group_result = GroupResult("ignored_synthetic", None, None)
    datadog.events = [
        dd_event(
            "ev-1",
            "Triggered",
            "check:selftest,prompt_version:selftest",
            ago_s=60,
            monitor_id=4324,
        )
    ]
    assert client.post("/datadog/poll").status_code == 200
    [(_, call)] = store.calls
    alert = call["alert"]
    assert alert.synthetic is True
    assert (alert.signal, alert.severity, alert.resource_type) == (
        "loyalty_points_zero",
        "WARNING",
        "generic_task",
    )
    assert alert.metric_labels == {"check": "selftest", "prompt_version": "selftest"}


def test_datadog_poll_datadog_failure_is_502_and_marks_nothing(
    client, datadog, store, event_log, json_logs
):
    datadog.status = 403
    datadog.events = [
        dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60)
    ]
    response = client.post("/datadog/poll")
    assert response.status_code == 502
    assert response.json() == {"detail": "datadog poll failed: datadog_api"}
    [line] = json_logs("datadog_poll_failed")
    assert (line["severity"], line["reason"], line["status_code"]) == (
        "ERROR",
        "datadog_api",
        403,
    )
    assert store.calls == []
    assert event_log.records == {}
    for logged in json_logs():
        assert API_KEY not in str(logged) and APP_KEY not in str(logged)


def test_datadog_poll_store_failure_retries_event_next_poll(
    client, datadog, store, event_log, json_logs
):
    trigger = dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=120)
    recovery = dd_event("ev-2", "Recovered", "service_name:shop-api", ago_s=60)
    datadog.events = [trigger, recovery]
    store.error = RuntimeError("firestore unavailable")
    response = client.post("/datadog/poll")
    assert response.status_code == 500
    assert response.json() == {"detail": "datadog poll failed: processing"}
    [line] = json_logs("datadog_poll_failed")
    assert (line["reason"], line["datadog_event_id"], line["error_type"]) == (
        "processing",
        "ev-1",
        "RuntimeError",
    )
    # It stopped at the failed trigger, so the recovery never ran ahead of it.
    assert grouped(store) == [(key(trigger), "open")]
    assert event_log.records == {}

    store.error = None
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    retry = client.post("/datadog/poll")
    assert retry.status_code == 200
    assert retry.json()["handled"] == 2
    assert grouped(store)[1:] == [(key(trigger), "open"), (key(trigger), "closed")]
    assert sorted(by_event_id(event_log)) == ["ev-1", "ev-2"]


def test_datadog_poll_event_log_failure_is_500(client, datadog, store, event_log):
    datadog.events = [
        dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60)
    ]
    event_log.error = RuntimeError("firestore unavailable")
    response = client.post("/datadog/poll")
    assert response.status_code == 500
    assert response.json() == {"detail": "datadog poll failed: event_log"}
    assert store.calls == []


def test_datadog_poll_counts_unreadable_events(client, datadog, store, json_logs):
    store.group_result = GroupResult("joined", INC, None)
    readable = dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60)
    no_id = dd_event("", "Triggered", "service_name:shop-worker", ago_s=50)
    no_time = dd_event("ev-3", "Triggered", "service_name:shop-web", ago_s=40)
    del no_time["attributes"]["attributes"]["timestamp"]
    del no_time["attributes"]["timestamp"]
    datadog.events = [readable, no_id, no_time]
    response = client.post("/datadog/poll")
    assert response.status_code == 200
    assert response.json()["unreadable"] == 2
    assert response.json()["handled"] == 1
    assert grouped(store) == [(key(readable), "open")]
    [line] = json_logs("datadog_events_unreadable")
    assert (line["severity"], line["count"]) == ("WARNING", 2)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "[P2] [Triggered on {service_name:shop-api}] cymbal-shop-http-5xx",
            ("Triggered", "service_name:shop-api"),
        ),
        ("[P3] [Recovered] My Alert Name", ("Recovered", "")),
        (
            "[Re-Triggered on {check:selftest,prompt_version:selftest}] cymbal-shop-loyalty-points-zero",
            ("Re-Triggered", "check:selftest,prompt_version:selftest"),
        ),
        ("[P4] [Warn] test alert", ("Warn", "")),
        ("[No data on {host:a}] x", ("No Data", "host:a")),
        (
            "[P2] [TEST] [Triggered on {service_name:shop-api}] cymbal-shop-http-5xx",
            ("Triggered", "service_name:shop-api"),
        ),
        ("cymbal-shop-http-5xx", (None, "")),
        ("[Cymbal Store] no transition here", (None, "")),
    ],
)
def test_title_transition(title, expected):
    assert title_transition(title) == expected


def test_event_transition_prefers_title_then_status():
    assert event_transition("[Warn on {a:b}] x", "error") == "Warn"
    assert event_transition("[P2] [Recovered] x", "error") == "Recovered"
    # Without a transition in the title, an alerting event continues its cycle.
    assert event_transition("x", "error") == "Re-Triggered"
    assert event_transition("x", "ok") == "Recovered"
    assert event_transition("x", "warn") is None
    assert event_transition("x", "") is None


@pytest.mark.parametrize(
    ("datadog_env", "missing"),
    [
        ({"DATADOG_SITE": "us5.datadoghq.com"}, "DATADOG_API_KEY"),
        (
            {"DATADOG_SITE": "us5.datadoghq.com", "DATADOG_API_KEY": API_KEY},
            "DATADOG_APP_KEY",
        ),
        ({"DATADOG_API_KEY": API_KEY, "DATADOG_APP_KEY": APP_KEY}, "DATADOG_SITE"),
        ({**DATADOG_ENV, "DATADOG_SITE": "datadoghq.jp"}, "DATADOG_SITE"),
    ],
)
def test_datadog_settings_need_all_three_and_a_known_site(datadog_env, missing):
    # The message starts with the variable to fix.
    with pytest.raises(ValueError, match=rf"^{missing} "):
        load_intake_settings({**INTAKE_ENV, **datadog_env})


def test_datadog_settings_enabled_only_with_all_three():
    assert load_intake_settings(INTAKE_ENV).datadog_enabled is False
    settings = load_intake_settings({**INTAKE_ENV, **DATADOG_ENV})
    assert settings.datadog_enabled is True
    assert settings.datadog_site == "us5.datadoghq.com"
    assert API_KEY not in repr(settings) and APP_KEY not in repr(settings)


def test_datadog_poll_skips_an_event_datadog_reissued_under_a_new_id(
    client, datadog, store, event_log
):
    """Datadog rewrites event ids after the fact. The same transition of the same
    monitor group at the same timestamp must not open a second alert."""
    event = dd_event("ev-1", "Triggered", "service_name:shop-api", ago_s=60)
    datadog.events = [event]
    store.group_result = GroupResult("created", INC, RunTicket(INC, "investigation", 1))
    assert client.post("/datadog/poll").json()["handled"] == 1
    calls = len(store.calls)

    reissued = json.loads(json.dumps(event))
    reissued["id"] = "ev-1-rewritten"
    datadog.events = [reissued]
    again = client.post("/datadog/poll")
    assert again.status_code == 200
    assert again.json()["handled"] == 0
    assert len(store.calls) == calls
    assert list(by_event_id(event_log)) == ["ev-1"]
