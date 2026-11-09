import os
from dataclasses import asdict

import pytest

from sre_agent.config import load_settings

REQUIRED = {
    "google_cloud_project",
    "reader_sa_email",
    "orchestrator_url",
    "agent_url",
    "tasks_sa_email",
    "github_read_token",
}


def test_defaults_and_model_modes(base_env):
    settings = load_settings()
    assert (settings.model_location, settings.model_name) == (
        "global",
        "gemini-3.8-flash",
    )
    values = asdict(settings)
    assert {k: values[k] for k in REQUIRED} == {
        k: os.environ[k.upper()] for k in REQUIRED
    }
    assert {k: v for k, v in values.items() if k not in REQUIRED} == {
        "model_mode": "global",
        # Optional; the base_env fixture sets both, which enables the langfuse server.
        "langfuse_public_key": os.environ["LANGFUSE_PUBLIC_KEY"],
        "langfuse_secret_key": os.environ["LANGFUSE_SECRET_KEY"],
        "github_repo": "yoshimasak/agentic-ecommerce",
        "github_mcp_command": "github-mcp-server",
        "langfuse_base_url": "http://10.10.1.10:3000",
        "langfuse_ui_base": "http://localhost:3000/project/cymbal-shop",
        "firestore_database": "sre-state",
        "shop_firestore_database": "(default)",
        # Derived from GOOGLE_CLOUD_PROJECT when KNOWLEDGE_DATABASE is unset.
        "knowledge_database": (
            f"projects/{os.environ['GOOGLE_CLOUD_PROJECT']}/instances/sre-knowledge"
            "/databases/shop-graph"
        ),
        "tasks_queue": "sre-work",
        "region": "asia-northeast1",
        "investigation_timeout_s": 1500,
        "fix_timeout_s": 1080,
        "fix_test_budget_s": 420,
        "fix_test_project_s": 240,
        "lease_seconds": 120,
        "workspace_root": "/workspace",
        "skills_dir": "/app/skills",
        "replay_harness": "/app/tools/replay.py",
        "shop_venv": "/opt/shop-venv",
        "auto_fix_min_confidence": 0.8,
        "auto_fix_max_pr_age_h": 24,
        "auto_fix_require_pr": False,
        "datadog_site": "",
        "datadog_api_key": "",
        "datadog_app_key": "",
    }

    base_env.setenv("MODEL_MODE", "tokyo")
    base_env.setenv("FIX_TIMEOUT_S", "900")
    settings = load_settings()
    assert (settings.model_location, settings.model_name) == (
        "asia-northeast1",
        "gemini-3.5-flash",
    )
    assert settings.fix_timeout_s == 900

    base_env.setenv("MODEL_MODE", "osaka")
    with pytest.raises(ValueError, match="MODEL_MODE"):
        load_settings()


def test_required_env_missing_raises(base_env):
    base_env.delenv("READER_SA_EMAIL")
    with pytest.raises(ValueError, match="READER_SA_EMAIL"):
        load_settings()

    base_env.setenv("READER_SA_EMAIL", "")
    with pytest.raises(ValueError, match="READER_SA_EMAIL"):
        load_settings()
