import json
import os
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: mark test as integration test")


@pytest.fixture
def fs_sre_test():
    """Client for the sre-state-test database. Integration tests never touch sre-state."""
    if os.environ.get("SRE_IT") != "1":
        pytest.skip("integration test: set SRE_IT=1 to run")
    from google.cloud import firestore

    return firestore.Client(project="demo-project", database="sre-state-test")


@pytest.fixture
def fixtures_dir():
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def monitoring_http_5xx_open(fixtures_dir):
    with open(fixtures_dir / "monitoring_http_5xx_open.json") as f:
        return json.load(f)


@pytest.fixture
def monitoring_duplicate_charge_open(fixtures_dir):
    with open(fixtures_dir / "monitoring_duplicate_charge_open.json") as f:
        return json.load(f)


@pytest.fixture
def monitoring_http_5xx_closed(fixtures_dir):
    with open(fixtures_dir / "monitoring_http_5xx_closed.json") as f:
        return json.load(f)


@pytest.fixture
def monitoring_loyalty_points_zero_selftest(fixtures_dir):
    with open(fixtures_dir / "monitoring_loyalty_points_zero_selftest.json") as f:
        return json.load(f)


@pytest.fixture
def datadog_http_5xx_triggered(fixtures_dir):
    with open(fixtures_dir / "datadog_http_5xx_triggered.json") as f:
        return json.load(f)


@pytest.fixture
def datadog_http_5xx_recovered(fixtures_dir):
    with open(fixtures_dir / "datadog_http_5xx_recovered.json") as f:
        return json.load(f)


@pytest.fixture
def datadog_loyalty_points_zero_selftest(fixtures_dir):
    with open(fixtures_dir / "datadog_loyalty_points_zero_selftest.json") as f:
        return json.load(f)
