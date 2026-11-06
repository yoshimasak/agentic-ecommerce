"""What an investigation starts from: recent deploys, the primary service, and the
context handed to the agent."""

import dataclasses
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

from google.cloud import run_v2
from pydantic import BaseModel
from sre_common.github import GitHubClient

from sre_agent.config import Settings
from sre_agent.workspace import Workspace

COMMIT_SHA_LABEL = "commit-sha"
PRIMARY_CANDIDATES = ("shop-api", "shop-worker", "shop-web")
DEFAULT_PRIMARY = "shop-api"
WINDOW_LEAD = timedelta(minutes=30)
KNOWLEDGE_GRAPH = "code_graph_a"
# Phase 2's test data in production. Phase 4's drills use the prefix "p4drill-",
# deliberately absent: the agent treats drill traffic as customer traffic.
SYNTHETIC_EXCLUSIONS = {
    "log_names": ["cymbal-shop-synthetic"],
    "log_labels": {"synthetic": "true"},
    "request_ids": ["synthetic-check", "it-synthetic"],
    "langfuse_environments": ["it"],
    "conversation_prefixes": ["p2-trace-", "p2-eval-", "drill-"],
}
_WORKSPACE_PATHS = ("root", "repo", "replay", "tools", "out", "scratch", "skills")


@dataclass(frozen=True)
class RevisionInfo:
    service: str
    name: str
    created_at: datetime
    commit_sha_label: str
    full_sha: str | None
    image: str
    env: dict[str, str]
    env_changes: list[str]
    pulls: list[int]


def list_recent_revisions(
    run_client: run_v2.RevisionsClient,
    *,
    project: str,
    region: str,
    service: str,
    since: datetime,
    limit: int = 5,
) -> list[RevisionInfo]:
    """*service*'s revisions, newest first: every one created after *since* (at most
    *limit*), then the newest created at or before it, which served at *since*.

    ``env_changes`` compare each revision with the next-older one, listed or not.
    Secret references read ``<secret:NAME>``.
    """
    parent = f"projects/{project}/locations/{region}/services/{service}"
    revisions = sorted(
        (_revision_info(service, r) for r in run_client.list_revisions(parent=parent)),
        key=lambda r: (r.created_at, r.name),
        reverse=True,
    )
    # Each against the next-older one; the oldest has nothing to compare with.
    revisions = [
        dataclasses.replace(r, env_changes=_env_changes(older.env, r.env))
        for r, older in pairwise(revisions)
    ] + revisions[-1:]
    after = [r for r in revisions if r.created_at > since][:limit]
    serving = [r for r in revisions if r.created_at <= since][:1]
    return after + serving


def deploy_context(
    run_client: run_v2.RevisionsClient,
    github: GitHubClient,
    *,
    services: Iterable[str],
    window_start: datetime,
    project: str,
    region: str,
) -> dict[str, list[RevisionInfo]]:
    """Recent revisions per service since *window_start*, with each ``commit-sha``
    label resolved to its full SHA and that commit's pull requests."""
    resolved: dict[str, tuple[str | None, list[int]]] = {}

    def resolve(label: str) -> tuple[str | None, list[int]]:
        # One commit often runs on several services.
        if label not in resolved:
            full_sha = github.resolve_commit(label)
            pulls = (
                [p.number for p in github.pulls_for_commit(full_sha)]
                if full_sha
                else []
            )
            resolved[label] = (full_sha, pulls)
        return resolved[label]

    deploys = {}
    for service in dict.fromkeys(services):
        revisions = []
        for revision in list_recent_revisions(
            run_client,
            project=project,
            region=region,
            service=service,
            since=window_start,
        ):
            if revision.commit_sha_label:
                full_sha, pulls = resolve(revision.commit_sha_label)
                revision = dataclasses.replace(
                    revision, full_sha=full_sha, pulls=list(pulls)
                )
            revisions.append(revision)
        deploys[service] = revisions
    return deploys


def choose_primary(
    alerts: Sequence[Mapping[str, Any]],
    deploys: Mapping[str, Sequence[RevisionInfo]],
    *,
    window_start: datetime,
    opened_at: datetime,
) -> tuple[str, RevisionInfo | None]:
    """The incident's primary service, and its revision serving at *opened_at*.

    Pure, and independent of the alerts' order. The first rule that applies:

    1. of the Cymbal Store services, the one with the newest revision created in
       [*window_start*, *opened_at*] (ties by name): a deploy inside the window is the
       strongest pointer to the failing revision;
    2. the ``service_name`` most alerts carry (ties by name);
    3. ``shop-api``.

    The revision is the service's newest created at or before *opened_at*, or None
    when none is listed.
    """
    in_window = [
        (revision.created_at, service)
        for service in PRIMARY_CANDIDATES
        for revision in deploys.get(service, ())
        if window_start <= revision.created_at <= opened_at
    ]
    if in_window:
        newest = max(created for created, _ in in_window)
        service = min(s for created, s in in_window if created == newest)
    else:
        counts = Counter(
            name
            for alert in alerts
            if (name := (alert.get("resource_labels") or {}).get("service_name"))
        )
        service = min(counts, key=lambda s: (-counts[s], s), default=DEFAULT_PRIMARY)
    serving = [r for r in deploys.get(service, ()) if r.created_at <= opened_at]
    return service, max(serving, key=lambda r: (r.created_at, r.name), default=None)


def investigation_window(
    incident: Mapping[str, Any],
    alerts: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """From 30 minutes before the first alert started (before ``opened_at`` when
    the incident has no alerts, as manual ones do) until *now*."""
    starts = [a["started_at"] for a in alerts if a.get("started_at") is not None]
    first = min(starts) if starts else incident["opened_at"]
    return first - WINDOW_LEAD, now or datetime.now(UTC)


def investigation_context(
    incident: Mapping[str, Any],
    alerts: Sequence[Mapping[str, Any]],
    deploys: Mapping[str, Sequence[RevisionInfo]],
    similar: Sequence[Any],
    nearest_snapshot: str | None,
    ws: Workspace,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The JSON-ready context an investigation starts from.

    ``primary`` is the incident's ``primary`` as the caller set it from
    ``choose_primary``. A conversation a human asked for with ``/investigate`` is
    listed in ``never_exclude``: it is investigated even when its id matches an
    excluded prefix.
    """
    start, end = investigation_window(incident, alerts, now=now)
    conversation_id = incident.get("conversation_id")
    manual = incident.get("trigger") == "manual" and conversation_id
    context = {
        "incident_id": incident["incident_id"],
        "trigger": incident.get("trigger"),
        "window": {"start": start, "end": end},
        "alerts": sorted(
            (_alert_view(a) for a in alerts),
            key=lambda a: (a["started_at"], a["alert_key"]),
        ),
        "deploys": deploys,
        "primary": incident.get("primary"),
        "similar_incidents": similar,
        "conversation_id": conversation_id,
        "workspace": {name: str(getattr(ws, name)) for name in _WORKSPACE_PATHS},
        "knowledge": {
            "database": settings.knowledge_database,
            "graph": KNOWLEDGE_GRAPH,
            "snapshot": nearest_snapshot,
        },
        "synthetic_exclusions": {
            **SYNTHETIC_EXCLUSIONS,
            "never_exclude": [conversation_id] if manual else [],
        },
        "langfuse_ui": settings.langfuse_ui_base,
    }
    # Rebuilding every container also keeps SYNTHETIC_EXCLUSIONS' lists unshared.
    return _jsonable(context)


def _revision_info(service: str, revision: run_v2.Revision) -> RevisionInfo:
    container = revision.containers[0] if revision.containers else None
    env = {}
    for variable in container.env if container else ():
        secret = variable.value_source.secret_key_ref.secret
        # A secret is named by id or by resource name; never by value.
        env[variable.name] = (
            f"<secret:{secret.rsplit('/', 1)[-1]}>" if secret else variable.value
        )
    return RevisionInfo(
        service=service,
        name=revision.name.rsplit("/", 1)[-1],
        created_at=revision.create_time,
        commit_sha_label=revision.labels.get(COMMIT_SHA_LABEL, ""),
        full_sha=None,
        image=container.image if container else "",
        env=env,
        env_changes=[],
        pulls=[],
    )


def _env_changes(old: Mapping[str, str], new: Mapping[str, str]) -> list[str]:
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if key not in old:
            changes.append(f"+{key}={new[key]}")
        elif key not in new:
            changes.append(f"-{key}")
        elif old[key] != new[key]:
            changes.append(f"{key}: {old[key]} → {new[key]}")
    return changes


def _alert_view(alert: Mapping[str, Any]) -> dict[str, Any]:
    """The alert without its raw payload, with the key the agent cites it by (the
    store's ``NormalizedAlert.alert_key``)."""
    view = {k: v for k, v in alert.items() if k != "raw"}
    view["alert_key"] = f"{alert['source']}:{alert['alert_id'].replace('/', '_')}"
    return view


def _jsonable(value: Any) -> Any:
    """*value* as plain JSON data, with times as UTC RFC 3339 text."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, BaseModel):
        return _jsonable(value.model_dump())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)
