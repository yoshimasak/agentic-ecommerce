import os
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest

from sre_agent.config import Settings

REQUIRED_ENV = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "GITHUB_READ_TOKEN": "github-read-token-canary",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
    "LANGFUSE_SECRET_KEY": "langfuse-secret-canary",
}


def pytest_collection_modifyitems(config, items):
    if os.environ.get("SRE_IT") == "1":
        return
    skip = pytest.mark.skip(reason="integration test: set SRE_IT=1 to run")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def clean_env(monkeypatch):
    """No variable that Settings reads."""
    for f in fields(Settings):
        monkeypatch.delenv(f.name.upper(), raising=False)
    return monkeypatch


@pytest.fixture
def base_env(clean_env):
    """Every required variable, nothing else that Settings reads."""
    for name, value in REQUIRED_ENV.items():
        clean_env.setenv(name, value)
    return clean_env


class FakeImpersonatedCredentials:
    """Stands in for google.auth.impersonated_credentials.Credentials."""

    instances: ClassVar[list["FakeImpersonatedCredentials"]] = []
    expiry_after_refresh = timedelta(seconds=3600)
    now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.refreshed_with = []
        self.token = None
        self.expiry = None
        self.instances.append(self)

    def refresh(self, request):
        self.refreshed_with.append(request)
        self.token = "minted-token-canary"
        # google-auth keeps expiry as naive UTC.
        self.expiry = (self.now + self.expiry_after_refresh).replace(tzinfo=None)


@pytest.fixture
def fake_impersonation(monkeypatch):
    class Fake(FakeImpersonatedCredentials):
        instances: ClassVar[list[FakeImpersonatedCredentials]] = []

    monkeypatch.setattr("sre_agent.tokens.impersonated_credentials.Credentials", Fake)
    return Fake
