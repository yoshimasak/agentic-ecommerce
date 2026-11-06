import json
import os

import pytest

from graph_generator import config, pipeline

MANAGER_VARS = ("POETRY_CONFIG_DIR", "POETRY_CACHE_DIR", "POETRY_VIRTUALENVS_PATH", "WORKON_HOME",
                "PIPENV_CUSTOM_VENV_NAME", "HATCH_DATA_DIR", "HATCH_CONFIG", "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME", "XDG_DATA_HOME", "CONDA_ENVS_PATH", "CONDA_ENVS_DIRS",
                "MAMBA_ROOT_PREFIX")


def write(root, rel, text=""):
    path = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in MANAGER_VARS:
        monkeypatch.delenv(var, raising=False)
    return home


def test_phase1_scan_discovers_units_and_writes_units_json(tmp_path, monkeypatch, fake_home):
    repo = tmp_path / "repo"
    write(repo, "libs/a/pyproject.toml", '[project]\nname = "a"\n')
    write(repo, "libs/a/src/a/__init__.py", "X = 1\n")
    write(repo, "tools/run.py", "print(1)\n")
    out = tmp_path / "out"
    monkeypatch.setattr(config, "OUTPUT_DIR", str(out))
    monkeypatch.setattr(config, "PY_ENV_INTERPRETER", "")
    monkeypatch.setattr(config, "PY_ENV_UNITS", "")
    monkeypatch.setattr(config, "PY_LSP_PYTHON_VERSION", "3.12")
    monkeypatch.setattr(config, "PY_LSP_PLATFORM", "Linux")
    data = pipeline.PipelineData(target_dir=str(repo))
    pipeline.phase1_scan(data)
    disc = data.discovery
    assert [u.key for u in disc.units] == ["repo", "a"]
    assert disc.unit_of_file == {"libs/a/src/a/__init__.py": "a", "tools/run.py": "repo"}
    assert (disc.python_version, disc.python_version_known) == ("3.12", True)
    assert disc.envs["a"].prefix == os.path.realpath(str(out / "lsp" / "empty-env-3.12"))
    with open(out / "units.json", encoding="utf-8") as f:
        doc = json.load(f)
    assert doc["repo"] == "repo" and [u["key"] for u in doc["units"]] == ["repo", "a"]
    assert doc["execution_environments"] == []
