import os
import subprocess

import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: needs live Google Cloud resources; runs only with SRE_IT=1")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("SRE_IT") == "1":
        return
    skip = pytest.mark.skip(reason="integration test: set SRE_IT=1 to run")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


def _database(name: str):
    """A database of the knowledge instance; the test is skipped unless SRE_IT=1."""
    if os.environ.get("SRE_IT") != "1":
        pytest.skip("integration test: set SRE_IT=1 to run")
    from google.cloud import spanner

    # No built-in client metrics: their export to Cloud Monitoring only adds noise here.
    client = spanner.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "demo-project"),
                            disable_builtin_metrics=True)
    return client.instance(os.environ.get("SPANNER_INSTANCE", "sre-knowledge")).database(name)


@pytest.fixture
def graph_db():
    return _database("shop-graph")


@pytest.fixture
def test_db():
    return _database("shop-graph-test")


@pytest.fixture
def knowledge_sha():
    """The indexed commit: KNOWLEDGE_SHA, else main."""
    return os.environ.get("KNOWLEDGE_SHA") or subprocess.run(
        ["git", "rev-parse", "main"], capture_output=True, text=True, check=True).stdout.strip()
