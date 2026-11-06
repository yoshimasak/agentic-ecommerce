from datetime import UTC, datetime

import pytest

from sre_common.alerts import AlertParseError, NormalizedAlert, from_cloud_monitoring


def test_parses_http_5xx_open(monitoring_http_5xx_open):
    alert = from_cloud_monitoring(monitoring_http_5xx_open)
    assert alert.alert_id == "0.nq7x8a1b2c3d"
    assert alert.state == "open"
    assert alert.system == "cymbal-shop"
    assert alert.signal == "http_5xx"
    assert alert.policy == "cymbal-shop-http-5xx"
    assert alert.resource_labels["service_name"] == "shop-api"
    assert alert.started_at == datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    assert alert.alert_key == "cloud_monitoring:0.nq7x8a1b2c3d"
    assert alert.group_key == "cymbal-shop"
    assert alert.synthetic is False


def test_parses_duplicate_charge_reason_label(monitoring_duplicate_charge_open):
    alert = from_cloud_monitoring(monitoring_duplicate_charge_open)
    assert alert.signal == "duplicate_charge"
    assert alert.metric_labels == {"reason": "task_redelivery"}


def test_closed_state_sets_ended_at(monitoring_http_5xx_closed):
    alert = from_cloud_monitoring(monitoring_http_5xx_closed)
    assert alert.state == "closed"
    assert alert.ended_at is not None
    assert alert.ended_at == datetime(2026, 11, 2, 10, 0, tzinfo=UTC)


def test_selftest_quality_alert_is_synthetic(monitoring_loyalty_points_zero_selftest):
    alert = from_cloud_monitoring(monitoring_loyalty_points_zero_selftest)
    assert alert.synthetic is True


def test_missing_fields_raise_parse_error():
    # Missing incident
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({"version": "1.2"})

    # Invalid started_at
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {
                "incident_id": "0.test",
                "state": "open",
                "started_at": "abc"
            }
        })

    # Unknown state
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {
                "incident_id": "0.test",
                "state": "acknowledged",
                "started_at": 1793611800
            }
        })


def test_missing_user_labels_default_to_unknown_group():
    payload = {
        "incident": {
            "incident_id": "0.test",
            "state": "open",
            "started_at": 1793611800,
            "summary": "Test",
            "url": "http://example.com",
            "policy_name": "test-policy",
            "severity": "ERROR",
            "metric": {"type": "test.metric"},
            "resource": {"type": "test_resource", "labels": {}}
        }
    }
    alert = from_cloud_monitoring(payload)
    assert alert.system == "unknown"
    assert alert.signal == ""


def test_malformed_payloads_raise_parse_error():
    """Test that malformed payloads raise AlertParseError instead of other exceptions."""
    # incident: null
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({"incident": None})

    # incident_id: null
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": None, "state": "open", "started_at": 1793611800}
        })

    # incident_id: 123 (not a string)
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": 123, "state": "open", "started_at": 1793611800}
        })

    # incident_id: "" (empty string)
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": "", "state": "open", "started_at": 1793611800}
        })

    # started_at: "nan"
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": "0.test", "state": "open", "started_at": "nan"}
        })

    # started_at: "inf"
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": "0.test", "state": "open", "started_at": "inf"}
        })

    # started_at: 1e20 (overflow)
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {"incident_id": "0.test", "state": "open", "started_at": 1e20}
        })


def test_null_nested_maps_handled_gracefully():
    """Test that null nested maps are handled gracefully with defaults."""
    # policy_user_labels: null, metric: null, resource: null should all work
    alert = from_cloud_monitoring({
        "incident": {
            "incident_id": "0.test",
            "state": "open",
            "started_at": 1793611800,
            "policy_user_labels": None,
            "metric": None,
            "resource": None
        }
    })
    assert alert.system == "unknown"
    assert alert.signal == ""
    assert alert.metric_labels == {}
    assert alert.resource_labels == {}

    # policy_name: null should be handled
    alert2 = from_cloud_monitoring({
        "incident": {
            "incident_id": "0.test",
            "state": "open",
            "started_at": 1793611800,
            "policy_name": None,
            "metric": {"type": "test"},
            "resource": {"type": "test"}
        }
    })
    assert alert2.policy == ""

    # Non-string label value should be handled
    alert3 = from_cloud_monitoring({
        "incident": {
            "incident_id": "0.test",
            "state": "open",
            "started_at": 1793611800,
            "policy_user_labels": {"system": 123},
            "metric": {"type": "test"},
            "resource": {"type": "test"}
        }
    })
    assert alert3.system == "unknown"


def test_oserror_from_large_epoch():
    """Test that OSError from very large epoch values is handled."""
    # started_at with OSError-triggering value (1e17)
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {
                "incident_id": "0.test",
                "state": "open",
                "started_at": 1e17
            }
        })
    
    # ended_at with OSError-triggering value (1e17) - should not crash
    alert = from_cloud_monitoring({
        "incident": {
            "incident_id": "0.test",
            "state": "closed",
            "started_at": 1793611800,
            "ended_at": 1e17
        }
    })
    # ended_at should be None since conversion failed
    assert alert.ended_at is None
    
    # Negative epoch that triggers OSError
    with pytest.raises(AlertParseError):
        from_cloud_monitoring({
            "incident": {
                "incident_id": "0.test",
                "state": "open",
                "started_at": -1e17
            }
        })
