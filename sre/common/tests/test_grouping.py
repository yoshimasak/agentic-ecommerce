"""Unit tests for incident grouping logic."""

from datetime import UTC, datetime, timedelta

from sre_common.alerts import NormalizedAlert
from sre_common.incidents import RunTicket, decide_group


def test_first_alert_creates():
    """First alert creates a new incident."""
    alert = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert",
        state="open",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=None,
        summary="5xx errors",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=100.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)

    outcome = decide_group(
        alert=alert,
        indexed_incident_id=None,
        group=None,
        window_s=1800,
        received_at=received_at,
    )

    assert outcome == "created"


def test_alert_within_window_joins():
    """Alert within grouping window joins existing incident."""
    alert = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-2",
        state="open",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=None,
        summary="5xx errors",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=100.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)
    # Group's last alert was 1799 seconds ago - within window
    group = {"last_alert_at": received_at - timedelta(seconds=1799)}

    outcome = decide_group(
        alert=alert,
        indexed_incident_id=None,
        group=group,
        window_s=1800,
        received_at=received_at,
    )

    assert outcome == "joined"


def test_alert_after_window_creates_new():
    """Alert after grouping window creates new incident."""
    alert = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-3",
        state="open",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=None,
        summary="5xx errors",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=100.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)
    # Group's last alert was 1801 seconds ago - outside window
    group = {"last_alert_at": received_at - timedelta(seconds=1801)}

    outcome = decide_group(
        alert=alert,
        indexed_incident_id=None,
        group=group,
        window_s=1800,
        received_at=received_at,
    )

    assert outcome == "created"


def test_known_alert_is_duplicate():
    """Alert already indexed is a duplicate."""
    alert = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-4",
        state="open",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=None,
        summary="5xx errors",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=100.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)

    outcome = decide_group(
        alert=alert,
        indexed_incident_id="inc-20261102-100000-abc123",
        group=None,
        window_s=1800,
        received_at=received_at,
    )

    assert outcome == "duplicate"


def test_closed_known_alert_updates_and_unknown_is_ignored():
    """Closed known alert updates, closed unknown alert is ignored."""
    alert_known = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-5",
        state="closed",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=datetime(2026, 11, 2, 10, 10, 0, tzinfo=UTC),
        summary="5xx errors resolved",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=0.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    alert_unknown = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-6",
        state="closed",
        system="sales-api",
        signal="http_5xx",
        policy="HTTP 5xx",
        severity="CRITICAL",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=datetime(2026, 11, 2, 10, 10, 0, tzinfo=UTC),
        summary="5xx errors resolved",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="run.googleapis.com/request_count",
        metric_labels={},
        observed_value=0.0,
        threshold_value=1.0,
        synthetic=False,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 15, 0, tzinfo=UTC)

    outcome_known = decide_group(
        alert=alert_known,
        indexed_incident_id="inc-20261102-100000-abc123",
        group=None,
        window_s=1800,
        received_at=received_at,
    )
    outcome_unknown = decide_group(
        alert=alert_unknown,
        indexed_incident_id=None,
        group=None,
        window_s=1800,
        received_at=received_at,
    )

    assert outcome_known == "closed_updated"
    assert outcome_unknown == "closed_ignored"


def test_synthetic_alert_ignored_before_anything():
    """Synthetic alerts are always ignored."""
    alert = NormalizedAlert(
        source="cloud_monitoring",
        alert_id="test-alert-7",
        state="open",
        system="sales-api",
        signal="loyalty_points_zero",
        policy="Answer Quality",
        severity="WARNING",
        started_at=datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC),
        ended_at=None,
        summary="Quality degraded",
        url="https://console.cloud.google.com/monitoring",
        resource_type="cloud_run_revision",
        resource_labels={},
        metric_type="custom.googleapis.com/loyalty_points_zero",
        metric_labels={"prompt_version": "selftest"},
        observed_value=0.5,
        threshold_value=0.8,
        synthetic=True,
        raw={},
    )
    received_at = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)

    # Even with an indexed incident, synthetic is ignored
    outcome = decide_group(
        alert=alert,
        indexed_incident_id="inc-20261102-100000-abc123",
        group={"last_alert_at": received_at - timedelta(seconds=100)},
        window_s=1800,
        received_at=received_at,
    )

    assert outcome == "ignored_synthetic"


def test_run_ticket_task_id_and_path():
    """RunTicket generates correct task_id and path."""
    investigation_ticket = RunTicket(
        incident_id="inc-20261102-093000-a1b2c3", kind="investigation", attempt=2
    )
    fix_ticket = RunTicket(
        incident_id="inc-20261102-093000-a1b2c3", kind="fix", attempt=1
    )

    assert investigation_ticket.task_id == "investigation-inc-20261102-093000-a1b2c3-a2"
    assert investigation_ticket.path == "/investigations"

    assert fix_ticket.task_id == "fix-inc-20261102-093000-a1b2c3-a1"
    assert fix_ticket.path == "/fixes"
