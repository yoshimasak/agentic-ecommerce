"""Datadog monitor alerts for sre-intake, pulled from the Datadog API.

sre-webhooks stays private, so Datadog cannot push webhooks to it. Instead, Cloud
Scheduler calls sre-intake's ``POST /datadog/poll`` every minute, with an OIDC token.
Each poll:

1. lists the monitors tagged ``system:cymbal-shop`` (``GET /api/v1/monitor``);
2. lists their monitor alert events of the last ``context_s`` seconds
   (``GET /api/v2/events``, one ``@monitor.id`` term per monitor);
3. assigns each event its alert cycle (``assign_cycles``);
4. turns each Triggered, Re-Triggered and Recovered event younger than ``max_age_s``
   that no earlier poll recorded into an ``sre-datadog-v1`` payload, and hands it to
   the path ``POST /alerts/datadog`` uses (``from_datadog``, then ``process_alert``);
5. records each handled or skipped event id in ``datadog_events``, so later polls
   skip it.

The poller reads only documented fields: an event's ``id``, ``monitor_id``,
``monitor_groups``, ``title``, ``status`` and ``timestamp``, and a monitor's ``id``,
``name``, ``query`` and ``tags``. The routing literals of the payload come from the
monitor's tags (``system``, ``signal``, ``policy``, ``severity``, ``resource_type``).
The keys need only Datadog's Read Only role, which reads monitors and events.
"""

import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from google.cloud import firestore
from shop_common import log_context
from sre_common.alerts import (
    DATADOG_PAYLOAD_SCHEMA,
    AlertParseError,
    datadog_scope_key,
    from_datadog,
)

logger = logging.getLogger(__name__)

POLL_TAG = "system:cymbal-shop"
# The transitions the poller hands on; any other is recorded as skipped.
HANDLED_TRANSITIONS = frozenset({"Triggered", "Re-Triggered", "Recovered"})
# Datadog's monitor notification transitions, as event titles name them.
TRANSITIONS = (
    "Triggered",
    "Re-Triggered",
    "Recovered",
    "Warn",
    "Re-Warn",
    "No Data",
    "Re-No Data",
    "Renotify",
)
DATADOG_TIMEOUT_S = 10.0
EVENTS_PAGE_LIMIT = 1000  # the endpoint's maximum
MAX_EVENT_PAGES = 5
EVENT_LOG_COLLECTION = "datadog_events"
# Firestore reads at most this many documents per batch get here.
SEEN_BATCH = 100
# Severity and resource type of Phase 2's policy per signal, for a monitor whose tags
# do not name them.
SIGNAL_DEFAULTS = {
    "http_5xx": ("ERROR", "cloud_run_revision"),
    "duplicate_charge": ("CRITICAL", "cloud_run_revision"),
    "loyalty_points_zero": ("WARNING", "cloud_run_revision"),
    "payment_latency": ("WARNING", "cloud_run_revision"),
}
_UI_HOSTS = {"datadoghq.com": "app.datadoghq.com", "datadoghq.eu": "app.datadoghq.eu"}
_BRACKET = re.compile(r"\s*\[([^\[\]]*)\]")
_TRANSITION_NAMES = {name.casefold(): name for name in TRANSITIONS}
# The metric of a metric monitor query, e.g. sum(last_10m):sum:gcp.run.request_count{
_QUERY_METRIC = re.compile(r"^\s*\w+\(last_\w+\):\s*(?:\w+:)?([\w.]+)\{")


def ui_base(site: str) -> str:
    """The Datadog web UI of ``site``: app.datadoghq.com (US1), app.datadoghq.eu (EU1),
    and the site itself for the others."""
    return f"https://{_UI_HOSTS.get(site, site)}"


def metric_from_query(query: str) -> str:
    match = _QUERY_METRIC.match(query)
    return match.group(1) if match else ""


def title_transition(title: str) -> tuple[str | None, str]:
    """The transition and group that a monitor event title names in its leading brackets.

    Titles read like ``[P2] [Triggered on {service_name:shop-api}] cymbal-shop-http-5xx``:
    the priority, sometimes ``[TEST]``, then the transition, with the group when the
    monitor alerts per group. Returns ``(None, "")`` when no leading bracket names a
    transition.
    """
    position = 0
    while match := _BRACKET.match(title, position):
        name, on, scope = match.group(1).strip().partition(" on ")
        transition = _TRANSITION_NAMES.get(name.strip().casefold())
        if transition is not None:
            scope = scope.strip()
            if scope.startswith("{") and scope.endswith("}"):
                scope = scope[1:-1].strip()
            return transition, scope if on else ""
        position = match.end()
    return None, ""


def event_transition(title: str, status: str) -> str | None:
    """The event's transition: the one its title names, else one its status implies.

    Monitor alert events carry the status ``error``, ``warn`` or ``ok``. An ``error``
    event whose title names no transition counts as ``Re-Triggered``, so it continues
    an open cycle or opens one; an ``ok`` event counts as ``Recovered``.
    """
    transition, _ = title_transition(title)
    if transition is not None:
        return transition
    return {"error": "Re-Triggered", "ok": "Recovered"}.get(status)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _iso_ms(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def _strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        item.strip() for item in value if isinstance(item, str) and item.strip()
    )


@dataclass(frozen=True)
class Monitor:
    """The fields of a ``GET /api/v1/monitor`` item that the poller uses."""

    id: int
    name: str
    query: str
    tags: tuple[str, ...]

    @classmethod
    def from_api(cls, item: Any) -> "Monitor | None":
        if not isinstance(item, Mapping):
            return None
        monitor_id = _as_int(item.get("id"))
        if monitor_id is None:
            return None
        name, query = item.get("name"), item.get("query")
        return cls(
            id=monitor_id,
            name=name if isinstance(name, str) else "",
            query=query if isinstance(query, str) else "",
            tags=_strings(item.get("tags")),
        )

    def tag(self, key: str) -> str:
        """The value of the monitor's first ``key:value`` tag, or ``""``."""
        prefix = f"{key}:"
        return next((t[len(prefix) :] for t in self.tags if t.startswith(prefix)), "")

    def routing(self) -> dict[str, str]:
        """The payload's routing literals, from the monitor's tags."""
        signal = self.tag("signal")
        severity, resource_type = SIGNAL_DEFAULTS.get(signal, ("", ""))
        return {
            "system": self.tag("system") or "unknown",
            "signal": signal,
            "policy": self.tag("policy") or self.name or f"datadog-monitor-{self.id}",
            # Datadog may lower-case tag values; severities are ERROR and WARNING.
            "severity": (self.tag("severity") or severity).upper(),
            "resource_type": self.tag("resource_type") or resource_type,
        }


@dataclass(frozen=True)
class MonitorEvent:
    """The fields of a ``GET /api/v2/events`` monitor alert event that the poller uses."""

    event_id: str
    monitor_id: int
    timestamp_ms: int
    title: str
    status: str
    groups: tuple[str, ...]
    tags: tuple[str, ...]

    @classmethod
    def from_api(cls, item: Any) -> "MonitorEvent | None":
        """``None`` when the item lacks an id, a monitor id or a timestamp."""
        if not isinstance(item, Mapping):
            return None
        event_id, outer = item.get("id"), item.get("attributes")
        if (
            not isinstance(event_id, str)
            or not event_id
            or not isinstance(outer, Mapping)
        ):
            return None
        inner = outer.get("attributes")
        if not isinstance(inner, Mapping):
            return None
        monitor = inner.get("monitor")
        monitor_id = _as_int(inner.get("monitor_id"))
        if monitor_id is None and isinstance(monitor, Mapping):
            monitor_id = _as_int(monitor.get("id"))
        timestamp_ms = _as_int(inner.get("timestamp"))
        if timestamp_ms is None:
            timestamp_ms = _iso_ms(outer.get("timestamp"))
        if monitor_id is None or timestamp_ms is None:
            return None
        title, status = inner.get("title"), inner.get("status")
        return cls(
            event_id=event_id,
            monitor_id=monitor_id,
            timestamp_ms=timestamp_ms,
            title=title if isinstance(title, str) else "",
            status=status if isinstance(status, str) else "",
            groups=_strings(inner.get("monitor_groups")),
            tags=_strings(outer.get("tags")) or _strings(inner.get("tags")),
        )

    @property
    def transition(self) -> str | None:
        return event_transition(self.title, self.status)

    @property
    def scope(self) -> str:
        """The event's group as ``$ALERT_SCOPE`` writes it; the title's when unlisted."""
        return ",".join(self.groups) or title_transition(self.title)[1]

    @property
    def series(self) -> tuple[int, str]:
        """The monitor and normalized group whose cycles this event belongs to."""
        return self.monitor_id, datadog_scope_key(self.scope)


def _order(event: MonitorEvent) -> tuple[int, str]:
    return event.timestamp_ms, event.event_id


def dedup_key(event: MonitorEvent) -> str:
    """The key the event log dedups on. Datadog rewrites event ids after the fact (it
    re-segments stored events), so the id cannot be the key: the monitor, the event's
    own timestamp, its transition and its normalized group stay stable."""
    monitor_id, scope_key = event.series
    return (
        f"{monitor_id}:{event.timestamp_ms}:{event.transition or 'unknown'}:{scope_key}"
    )


def assign_cycles(events: Iterable[MonitorEvent]) -> dict[str, str]:
    """The alert cycle key of each handled event, by event id, walking oldest first.

    Datadog's ``$ALERT_CYCLE_KEY`` links a group's events from trigger to recovery, but
    the Events API does not return it, so the poller rebuilds the cycles per monitor
    and group. A cycle's key is the timestamp (ms) of the event that opened it, so
    every poll that sees that event derives the same key:

    - ``Triggered`` always opens a new cycle;
    - ``Re-Triggered`` continues the open cycle, or opens one when the poller never saw
      the cycle start;
    - ``Recovered`` belongs to the latest cycle and closes it; with no cycle before it,
      it gets a key of its own, which closes nothing.

    Other transitions get no key and change nothing.
    """
    cycles: dict[tuple[int, str], tuple[str, bool]] = {}  # series -> (key, open)
    keys: dict[str, str] = {}
    for event in sorted(events, key=_order):
        transition = event.transition
        if transition not in HANDLED_TRANSITIONS:
            continue
        latest = cycles.get(event.series)
        if transition == "Recovered":
            cycle = latest[0] if latest else str(event.timestamp_ms)
            cycles[event.series] = (cycle, False)
        elif transition == "Re-Triggered" and latest is not None and latest[1]:
            cycle = latest[0]
        else:
            cycle = str(event.timestamp_ms)
            cycles[event.series] = (cycle, True)
        keys[event.event_id] = cycle
    return keys


def to_payload(
    event: MonitorEvent, monitor: Monitor, cycle_key: str, transition: str, ui: str
) -> dict[str, str]:
    """The ``sre-datadog-v1`` payload of a monitor event.

    It has the 13 keys of ``infra/datadog/webhook-payload.json`` (``org_id`` is empty:
    events do not carry it), the routing literals from the monitor's tags, and the
    event id.
    """
    return {
        "schema": DATADOG_PAYLOAD_SCHEMA,
        "monitor_id": str(event.monitor_id),
        "cycle_key": cycle_key,
        "transition": transition,
        "alert_title": event.title,
        "event_title": event.title,
        "scope": event.scope,
        "metric": metric_from_query(monitor.query),
        "query": monitor.query,
        "tags": ", ".join(event.tags),
        "date_ms": str(event.timestamp_ms),
        "link": f"{ui}/monitors/{event.monitor_id}",
        "org_id": "",
        **monitor.routing(),
        "event_id": event.event_id,
    }


class DatadogApiError(Exception):
    """Datadog answered with a body the poller cannot read."""


class DatadogSource(Protocol):
    def monitors(self, tag: str) -> list: ...

    def monitor_events(
        self, monitor_ids: Sequence[int], *, from_ms: int, to_ms: int
    ) -> list: ...


class DatadogApi:
    """Read-only calls to the Datadog API of ``site``. Raises on a non-2xx answer."""

    def __init__(
        self, site: str, api_key: str, app_key: str, http: httpx.Client
    ) -> None:
        self.base_url = f"https://api.{site}"
        self.http = http
        self._headers = {
            "DD-API-KEY": api_key,
            "DD-APPLICATION-KEY": app_key,
            "Accept": "application/json",
        }

    def __repr__(self) -> str:  # never the keys
        return f"DatadogApi({self.base_url!r})"

    def _get(self, path: str, params: Mapping[str, str]) -> Any:
        response = self.http.get(
            f"{self.base_url}{path}",
            params=params,
            headers=self._headers,
            timeout=DATADOG_TIMEOUT_S,
        )
        response.raise_for_status()
        return response.json()

    def monitors(self, tag: str) -> list:
        """Every monitor carrying ``tag``."""
        body = self._get("/api/v1/monitor", {"monitor_tags": tag})
        if not isinstance(body, list):
            raise DatadogApiError("the monitor list is not an array")
        return body

    def monitor_events(
        self, monitor_ids: Sequence[int], *, from_ms: int, to_ms: int
    ) -> list:
        """The events of ``monitor_ids`` between two epoch-ms times, newest first.

        Newest first, so the page limit can only cut off the oldest events, which
        serve as cycle context, never the new ones.
        """
        params = {
            "filter[query]": " OR ".join(f"@monitor.id:{i}" for i in monitor_ids),
            "filter[from]": str(from_ms),
            "filter[to]": str(to_ms),
            "sort": "-timestamp",
            "page[limit]": str(EVENTS_PAGE_LIMIT),
        }
        events: list = []
        for _ in range(MAX_EVENT_PAGES):
            body = self._get("/api/v2/events", params)
            page = body.get("data") if isinstance(body, Mapping) else None
            if not isinstance(page, list):
                raise DatadogApiError("the event list has no data array")
            events.extend(page)
            meta = body.get("meta")
            paging = meta.get("page") if isinstance(meta, Mapping) else None
            cursor = paging.get("after") if isinstance(paging, Mapping) else None
            if not page or not isinstance(cursor, str) or not cursor:
                return events
            params = {**params, "page[cursor]": cursor}
        logger.warning(
            "datadog_events_truncated",
            extra={"pages": MAX_EVENT_PAGES, "events": len(events)},
        )
        return events


class EventLog(Protocol):
    def seen(self, event_ids: Iterable[str]) -> set[str]: ...

    def mark(self, event_id: str, record: dict) -> None: ...


class FirestoreEventLog:
    """Handled Datadog event ids, as documents ``datadog_events/{event id}``."""

    def __init__(self, client: firestore.Client) -> None:
        self.client = client

    def _ref(self, event_id: str) -> firestore.DocumentReference:
        doc_id = event_id.replace("/", "_")
        return self.client.collection(EVENT_LOG_COLLECTION).document(doc_id)

    def seen(self, event_ids: Iterable[str]) -> set[str]:
        """The given event ids that are recorded already."""
        by_doc_id = {self._ref(event_id).id: event_id for event_id in event_ids}
        refs = [self._ref(event_id) for event_id in by_doc_id.values()]
        found: set[str] = set()
        for start in range(0, len(refs), SEEN_BATCH):
            for snapshot in self.client.get_all(refs[start : start + SEEN_BATCH]):
                if snapshot.exists:
                    found.add(by_doc_id[snapshot.id])
        return found

    def mark(self, event_id: str, record: dict) -> None:
        self._ref(event_id).set(
            {**record, "event_id": event_id, "recorded_at": firestore.SERVER_TIMESTAMP}
        )


@dataclass(frozen=True)
class PollResult:
    monitors: int
    events: int
    handled: int
    skipped: int
    unreadable: int

    def as_dict(self) -> dict:
        return {"status": "polled", **asdict(self)}


class PollFailed(Exception):
    """A poll stopped; ``reason`` is ``datadog_api``, ``event_log`` or ``processing``."""

    def __init__(self, reason: str, cause: Exception, event_id: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.cause = cause
        self.event_id = event_id


def _alert_key(payload: Mapping[str, Any]) -> str | None:
    try:
        return from_datadog(payload).alert_key
    except AlertParseError:
        return None


def poll(
    source: DatadogSource,
    event_log: EventLog,
    handle: Callable[[dict], dict],
    *,
    tag: str = POLL_TAG,
    context_s: int,
    max_age_s: int,
    ui: str,
    now_ms: int | None = None,
) -> PollResult:
    """Read the alert events of the monitors tagged ``tag`` and hand on the new ones.

    ``handle`` takes an ``sre-datadog-v1`` payload and answers like
    ``POST /alerts/datadog``. Events are handled oldest first, and each is recorded
    only after ``handle`` returned. The first failure stops the poll with
    ``PollFailed``, so the next poll retries that event before any later one: a
    recovery never runs ahead of its trigger.
    """
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    try:
        monitors = {
            m.id: m
            for m in map(Monitor.from_api, source.monitors(tag))
            if m is not None and tag in m.tags
        }
        items = (
            source.monitor_events(
                sorted(monitors), from_ms=now_ms - context_s * 1000, to_ms=now_ms
            )
            if monitors
            else []
        )
    except Exception as exc:  # any failure to read Datadog
        raise PollFailed("datadog_api", exc) from exc

    events: list[MonitorEvent] = []
    unreadable = 0
    for item in items:
        event = MonitorEvent.from_api(item)
        if event is None:
            unreadable += 1
        elif event.monitor_id in monitors:
            events.append(event)
    if unreadable:
        logger.warning("datadog_events_unreadable", extra={"count": unreadable})

    cycles = assign_cycles(events)
    oldest_ms = now_ms - max_age_s * 1000
    fresh = sorted((e for e in events if e.timestamp_ms >= oldest_ms), key=_order)
    try:
        seen = set(event_log.seen([dedup_key(event) for event in fresh]))
    except Exception as exc:
        raise PollFailed("event_log", exc) from exc

    handled = skipped = 0
    for event in fresh:
        key = dedup_key(event)
        if key in seen:
            continue
        seen.add(key)
        transition = event.transition
        record: dict[str, Any] = {
            "monitor_id": event.monitor_id,
            "transition": transition,
            "event_ms": event.timestamp_ms,
            "datadog_event_id": event.event_id,
        }
        with log_context(datadog_event_id=event.event_id):
            if transition in HANDLED_TRANSITIONS:
                cycle = cycles[event.event_id]
                payload = to_payload(
                    event, monitors[event.monitor_id], cycle, transition, ui
                )
                try:
                    answer = handle(payload)
                except Exception as exc:
                    raise PollFailed("processing", exc, event.event_id) from exc
                record.update(
                    cycle_key=cycle,
                    alert_key=_alert_key(payload),
                    status=answer.get("status"),
                    outcome=answer.get("outcome"),
                    incident_id=answer.get("incident_id"),
                )
                handled += 1
            else:
                reason = f"transition:{transition or 'unknown'}"
                logger.warning(
                    "datadog_event_skipped",
                    extra={
                        "monitor_id": event.monitor_id,
                        "reason": reason,
                        "title": event.title,
                    },
                )
                record.update(status="skipped", reason=reason)
                skipped += 1
            try:
                event_log.mark(key, record)
            except Exception as exc:
                raise PollFailed("event_log", exc, event.event_id) from exc
    return PollResult(len(monitors), len(events), handled, skipped, unreadable)
