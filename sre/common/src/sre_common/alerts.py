"""Alert normalization: Cloud Monitoring notifications and Datadog monitor alerts."""

from datetime import UTC, datetime
from typing import Any, Literal, Mapping

from pydantic import BaseModel

# The sre-datadog-v1 payload: infra/datadog/webhook-payload.json names its 13 keys,
# filled with Datadog's notification variables, next to the routing literals system,
# signal, policy, severity and resource_type.
DATADOG_PAYLOAD_SCHEMA = "sre-datadog-v1"
DATADOG_OPEN_TRANSITIONS = frozenset({"Triggered", "Re-Triggered", "Renotify"})
DATADOG_CLOSED_TRANSITIONS = frozenset({"Recovered"})
# The monitored-resource labels of cloud_run_revision, cloud_tasks_queue and
# generic_task. Every other scope key is a metric label.
DATADOG_RESOURCE_LABEL_KEYS = frozenset(
    {
        "service_name",
        "revision_name",
        "configuration_name",
        "location",
        "project_id",
        "queue_id",
        "job",
        "namespace",
        "task_id",
    }
)
# Datadog puts this in the title of a monitor's Test Notifications.
DATADOG_TEST_MARKER = "[TEST]"


class AlertParseError(ValueError):
    """Raised when alert payload cannot be parsed."""


class NormalizedAlert(BaseModel):
    """Normalized alert from any monitoring system."""

    source: Literal["cloud_monitoring", "datadog"]
    alert_id: str
    state: Literal["open", "closed"]
    system: str
    signal: str
    policy: str
    severity: str
    started_at: datetime
    ended_at: datetime | None
    summary: str
    url: str
    resource_type: str
    resource_labels: dict[str, str]
    metric_type: str
    metric_labels: dict[str, str]
    observed_value: float | None
    threshold_value: float | None
    synthetic: bool
    raw: dict

    @property
    def alert_key(self) -> str:
        """Unique key for this alert."""
        alert_id_safe = self.alert_id.replace("/", "_")
        return f"{self.source}:{alert_id_safe}"

    @property
    def group_key(self) -> str:
        """Key for grouping alerts into incidents."""
        return self.system


def from_cloud_monitoring(payload: Mapping[str, Any]) -> NormalizedAlert:
    """Parse Cloud Monitoring incident payload v1.2."""
    try:
        if "incident" not in payload:
            raise AlertParseError("Missing incident field")

        incident = payload["incident"]

        # Require incident to be a Mapping
        if not isinstance(incident, Mapping):
            raise AlertParseError("incident must be a mapping")

        # Required fields
        if "incident_id" not in incident:
            raise AlertParseError("Missing incident_id")

        alert_id = incident["incident_id"]

        # Require incident_id to be a non-empty string
        if not isinstance(alert_id, str) or not alert_id:
            raise AlertParseError("incident_id must be a non-empty string")

        if "state" not in incident:
            raise AlertParseError("Missing state")

        state = incident["state"]
        if state not in ("open", "closed"):
            raise AlertParseError(f"Unknown state: {state}")

        if "started_at" not in incident:
            raise AlertParseError("Missing started_at")

        try:
            started_at_ts = float(incident["started_at"])
            started_at = datetime.fromtimestamp(started_at_ts, tz=UTC)
        except (ValueError, TypeError, OverflowError, OSError):
            raise AlertParseError(f"Invalid started_at: {incident['started_at']}")

        ended_at = None
        if incident.get("ended_at"):
            try:
                ended_at_ts = float(incident["ended_at"])
                ended_at = datetime.fromtimestamp(ended_at_ts, tz=UTC)
            except (ValueError, TypeError, OverflowError, OSError):
                pass

        # Policy user labels - use `or {}` for nested maps
        policy_user_labels = incident.get("policy_user_labels") or {}
        system = policy_user_labels.get("system", "unknown")
        signal = policy_user_labels.get("signal", "")

        # Ensure label values are strings
        if not isinstance(system, str):
            system = "unknown"
        if not isinstance(signal, str):
            signal = ""

        # Metric labels
        metric = incident.get("metric") or {}
        metric_labels = metric.get("labels") or {}

        # Synthetic check
        synthetic = metric_labels.get("prompt_version") == "selftest"

        # Resource labels
        resource = incident.get("resource") or {}
        resource_labels = resource.get("labels") or {}

        # Observed and threshold values
        observed_value = None
        if "observed_value" in incident:
            try:
                observed_value = float(incident["observed_value"])
            except (ValueError, TypeError):
                pass

        threshold_value = None
        if "threshold_value" in incident:
            try:
                threshold_value = float(incident["threshold_value"])
            except (ValueError, TypeError):
                pass

        policy_name = incident.get("policy_name", "")
        if not isinstance(policy_name, str):
            policy_name = ""

        return NormalizedAlert(
            source="cloud_monitoring",
            alert_id=alert_id,
            state=state,
            system=system,
            signal=signal,
            policy=policy_name,
            severity=incident.get("severity", ""),
            started_at=started_at,
            ended_at=ended_at,
            summary=incident.get("summary", ""),
            url=incident.get("url", ""),
            resource_type=resource.get("type", ""),
            resource_labels=resource_labels,
            metric_type=metric.get("type", ""),
            metric_labels=metric_labels,
            observed_value=observed_value,
            threshold_value=threshold_value,
            synthetic=synthetic,
            raw=dict(payload),
        )
    except AlertParseError:
        raise
    except (TypeError, ValueError, OverflowError, OSError, AttributeError) as e:
        raise AlertParseError(f"Invalid alert payload: {e}")


def datadog_test_marker(payload: Mapping[str, Any]) -> bool:
    """True when ``[TEST]`` is in the payload's ``event_title`` or ``alert_title``."""
    return any(
        isinstance(payload.get(key), str) and DATADOG_TEST_MARKER in payload[key]
        for key in ("event_title", "alert_title")
    )


def _literal(payload: Mapping[str, Any], key: str, default: str) -> str:
    """A routing literal; absent, empty or non-string values give ``default``."""
    value = payload.get(key)
    return value if isinstance(value, str) and value else default


def _text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _datadog_scope(scope: Any) -> tuple[dict[str, str], dict[str, str], str]:
    """Resource labels, metric labels and the normalized scope of ``$ALERT_SCOPE``.

    Items are split on ``,`` and stripped. Empty items, ``*``, items without ``:`` and
    items without a key are dropped; the rest split on their first ``:``. The
    normalized scope is the sorted ``key:value`` items joined by ``,``, or ``*``.
    """
    if scope is None:
        scope = ""
    if not isinstance(scope, str):
        raise AlertParseError("scope must be a string")
    resource_labels: dict[str, str] = {}
    metric_labels: dict[str, str] = {}
    items: list[str] = []
    for raw_item in scope.split(","):
        item = raw_item.strip()
        if not item or item == "*" or ":" not in item:
            continue
        key, value = (part.strip() for part in item.split(":", 1))
        if not key:
            continue
        labels = resource_labels if key in DATADOG_RESOURCE_LABEL_KEYS else metric_labels
        labels[key] = value
        items.append(f"{key}:{value}")
    return resource_labels, metric_labels, ",".join(sorted(items)) or "*"


def datadog_scope_key(scope: str) -> str:
    """The normalized scope ``from_datadog`` puts in alert ids: sorted items, or ``*``."""
    return _datadog_scope(scope)[2]


def from_datadog(payload: Mapping[str, Any]) -> NormalizedAlert:
    """Parse an ``sre-datadog-v1`` payload into a ``NormalizedAlert``.

    Each failed rule raises ``AlertParseError`` naming the field. ``$ALERT_CYCLE_KEY``
    stays the same from trigger to recovery, so every delivery of one cycle (retries,
    ``Re-Triggered``, ``Renotify``, ``Recovered``) shares one ``alert_key``, while
    another group or a new cycle gets a new one. A recovery carries only its own
    time, so a closed alert starts and ends at its recovery time.
    """
    try:
        if not isinstance(payload, Mapping):
            raise AlertParseError("payload must be a mapping")
        if payload.get("schema") != DATADOG_PAYLOAD_SCHEMA:
            raise AlertParseError(
                f"schema must be {DATADOG_PAYLOAD_SCHEMA}, got {payload.get('schema')!r}"
            )
        monitor_id = payload.get("monitor_id")
        if not isinstance(monitor_id, str) or not monitor_id:
            raise AlertParseError("monitor_id must be a non-empty string")
        cycle_key = payload.get("cycle_key")
        if not isinstance(cycle_key, str) or not cycle_key:
            raise AlertParseError("cycle_key must be a non-empty string")

        transition = payload.get("transition")
        if transition in DATADOG_OPEN_TRANSITIONS:
            state: Literal["open", "closed"] = "open"
        elif transition in DATADOG_CLOSED_TRANSITIONS:
            state = "closed"
        else:
            raise AlertParseError(f"transition not handled: {transition!r}")

        date_ms = payload.get("date_ms")
        if isinstance(date_ms, bool) or not isinstance(date_ms, (str, int, float)):
            raise AlertParseError(f"date_ms must be epoch milliseconds, got {date_ms!r}")
        try:
            started_at = datetime.fromtimestamp(float(date_ms) / 1000, tz=UTC)
        except (ValueError, TypeError, OverflowError, OSError):
            raise AlertParseError(
                f"date_ms must be epoch milliseconds, got {date_ms!r}"
            ) from None
        ended_at = started_at if state == "closed" else None

        resource_labels, metric_labels, normalized_scope = _datadog_scope(
            payload.get("scope")
        )
        synthetic = (
            datadog_test_marker(payload)
            or metric_labels.get("prompt_version") == "selftest"
        )
        return NormalizedAlert(
            source="datadog",
            alert_id=f"{monitor_id}:{cycle_key}:{normalized_scope}",
            state=state,
            system=_literal(payload, "system", "unknown"),
            signal=_literal(payload, "signal", ""),
            policy=_literal(payload, "policy", f"datadog-monitor-{monitor_id}"),
            severity=_literal(payload, "severity", ""),
            started_at=started_at,
            ended_at=ended_at,
            summary=_text(payload, "alert_title"),
            url=_text(payload, "link"),
            resource_type=_literal(payload, "resource_type", ""),
            resource_labels=resource_labels,
            metric_type=_text(payload, "metric"),
            metric_labels=metric_labels,
            observed_value=None,
            threshold_value=None,
            synthetic=synthetic,
            raw=dict(payload),
        )
    except AlertParseError:
        raise
    except (TypeError, ValueError, OverflowError, OSError, AttributeError) as e:
        raise AlertParseError(f"Invalid Datadog payload: {e}") from None
