"""config: spec §2.5 settings, scan rules, and .env.example parity."""

import importlib
import os
import pathlib
import re

import pytest

from graph_generator import config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_KEYS = (
    "GOOGLE_CLOUD_PROJECT", "SPANNER_INSTANCE", "SPANNER_DATABASE", "GRAPH_NAME", "PY_LSP_COMMAND",
    "PY_LSP_INDEX_TIMEOUT", "PY_LSP_REQUEST_TIMEOUT", "PY_LSP_MAX_SESSIONS",
    "PY_LSP_PYTHON_VERSION", "PY_LSP_PLATFORM", "PY_ENV_INTERPRETER", "PY_ENV_UNITS",
    "PY_ENV_PROVISION", "PEER_REPOS", "POSSIBLY_CALLS_MAX_CANDIDATES",
    "EMBED_MODEL", "EMBED_LOCATION", "HISTORY_EMBED_MODEL", "GITHUB_TOKEN",
)


@pytest.fixture
def reload_config(monkeypatch):
    """Re-import config under a controlled environment (no .env file)."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)

    def _reload(**env):
        for key in _KEYS:
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        return importlib.reload(config)

    yield _reload
    monkeypatch.undo()
    importlib.reload(config)


def test_defaults(reload_config):
    c = reload_config()
    assert c.GCP_PROJECT is None  # no default project: the ADC / gcloud default applies
    assert (c.SPANNER_INSTANCE, c.SPANNER_DATABASE, c.GRAPH_NAME) == (
        "codedoc-instance", "codedoc-python", "code_graph_a")
    assert c.PY_LSP_COMMAND == "pyright-langserver --stdio"
    assert (c.PY_LSP_INDEX_TIMEOUT, c.PY_LSP_REQUEST_TIMEOUT, c.PY_LSP_MAX_SESSIONS) == (300, 15, 2)
    assert c.PY_LSP_PYTHON_VERSION is None and c.PY_LSP_PLATFORM == "Linux"
    assert c.PY_ENV_INTERPRETER is None and c.PY_ENV_UNITS is None
    assert c.PY_ENV_PROVISION is False and c.PEER_REPOS is None
    assert c.POSSIBLY_CALLS_MAX_CANDIDATES == 5
    assert c.SOURCE_EXTENSIONS == {".py"}


@pytest.mark.parametrize("env,attr,expected", [
    ({"GOOGLE_CLOUD_PROJECT": "my-project"}, "GCP_PROJECT", "my-project"),
    ({"GOOGLE_CLOUD_PROJECT": ""}, "GCP_PROJECT", None),
    ({"PY_LSP_PYTHON_VERSION": "3.11"}, "PY_LSP_PYTHON_VERSION", "3.11"),
    ({"PY_LSP_PYTHON_VERSION": "  "}, "PY_LSP_PYTHON_VERSION", None),
    ({"PY_ENV_PROVISION": "1"}, "PY_ENV_PROVISION", True),
    ({"PY_ENV_PROVISION": "0"}, "PY_ENV_PROVISION", False),
    ({"PY_LSP_MAX_SESSIONS": "4"}, "PY_LSP_MAX_SESSIONS", 4),
    ({"PY_ENV_UNITS": ""}, "PY_ENV_UNITS", None),
    ({"PEER_REPOS": "shared=/abs/shared"}, "PEER_REPOS", "shared=/abs/shared"),
    ({"PY_LSP_PLATFORM": "Windows"}, "PY_LSP_PLATFORM", "Windows"),
])
def test_overrides(reload_config, env, attr, expected):
    assert getattr(reload_config(**env), attr) == expected


@pytest.mark.parametrize("name", [
    "INTELEPHENSE_PATH", "LSP_INDEX_TIMEOUT", "LSP_REQUEST_TIMEOUT",
    "INCLUDE_VENDOR", "DB_SCHEMA_DETECTORS",
])
def test_php_settings_are_gone(name):
    assert not hasattr(config, name)


@pytest.mark.parametrize("name,skipped", [
    (".git", True), (".venv", True), ("venv", True), ("env", True),
    ("__pycache__", True), ("build", True), ("dist", True), (".tox", True),
    (".nox", True), (".mypy_cache", True), (".pytest_cache", True), (".ruff_cache", True),
    ("node_modules", True), ("site-packages", True), ("__pypackages__", True),
    (".eggs", True), ("iryo_billing.egg-info", True), (".pixi", True),
    ("src", False), ("envs", False), ("tests", False), ("会計", False),
])
def test_is_skip_dir(name, skipped):
    assert config.is_skip_dir(name) is skipped


def test_embedding_and_github_settings_defaults(reload_config):
    c = reload_config()
    assert (c.EMBED_MODEL, c.EMBED_LOCATION, c.HISTORY_EMBED_MODEL, c.GITHUB_TOKEN) == (
        "text-embedding-005", "us-central1", "text-multilingual-embedding-002", None)
    c = reload_config(EMBED_MODEL="text-multilingual-embedding-002",
                      EMBED_LOCATION="asia-northeast1", HISTORY_EMBED_MODEL="m2",
                      GITHUB_TOKEN=" github_pat_x ")
    assert (c.EMBED_MODEL, c.EMBED_LOCATION, c.HISTORY_EMBED_MODEL, c.GITHUB_TOKEN) == (
        "text-multilingual-embedding-002", "asia-northeast1", "m2", "github_pat_x")
    assert reload_config(GITHUB_TOKEN="").GITHUB_TOKEN is None     # empty means unset


def test_env_example_lists_every_setting():
    source = pathlib.Path(ROOT, "graph_generator", "config.py").read_text(encoding="utf-8")
    keys = set(re.findall(r'_env(?:_int|_opt)?\("([A-Z0-9_]+)"', source))
    example = pathlib.Path(ROOT, ".env.example").read_text(encoding="utf-8")
    listed = set(re.findall(r"^#?\s*([A-Z0-9_]+)=", example, flags=re.M))
    assert keys <= listed, sorted(keys - listed)
    assert not listed & {"INTELEPHENSE_PATH", "LSP_INDEX_TIMEOUT", "LSP_REQUEST_TIMEOUT",
                         "INCLUDE_VENDOR"}
    assert "\n# GOOGLE_CLOUD_PROJECT=" in example  # shown, but unset by default
    assert "claude-cws-498905" not in example and "development-459201" not in example
