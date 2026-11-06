"""README.md: the usage manual owns setup, settings, CLI, outputs and operations (spec §10)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TEXT = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")

SECTIONS = [
    "これは何か", "前提条件", "セットアップ", "設定リファレンス", "CLI リファレンス",
    "パッケージマネージャー対応", "環境のプロビジョニング", "ピアリポジトリ", "出力",
    "鮮度とレジューム", "グラフへの問い合わせ", "トラブルシューティング",
    "リポジトリ構成"]


def test_sections_in_order():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == SECTIONS


@pytest.mark.parametrize("fact", [
    "pyright[nodejs]==1.1.414", "uv venv --python 3.13 .venv", "pyright --version",
    "--provision-env", "--peer [name=]path", "PEER_REPOS", "PY_ENV_UNITS", "PY_ENV_INTERPRETER",
    "units.json", "resolutions.json", "envs/<unit>/", "lsp/<group>/pyrightconfig.json",
    "lsp/empty-env-<X.Y>/", "eval_<fixture>/", "eval_envs/<fixture>/<repo>/envs/<unit>/",
    "uv not found on PATH", "crossref_report.json", "https://spanner.googleapis.com/mcp",
    "execute_sql_readonly", "roles/mcp.toolUser", ".agents/mcp_config.json", "scripts.cookbook_live",
    "Poetry", "PDM", "Hatch", "Pipenv", "Conda", "pixi", "setuptools", "uv.lock",
    "provision_failures", "duplicate_packages", "graph_query_agent/.env"])
def test_owned_facts_are_stated(fact):
    assert fact in TEXT


def test_one_project_setting_without_a_hardcoded_default():
    row = re.search(r"^\| `GOOGLE_CLOUD_PROJECT` \|(.*)$", TEXT, re.MULTILINE).group(1)
    assert "ADC / gcloud" in row
    assert "development-459201" not in TEXT and "claude-cws-498905" not in TEXT


def test_package_manager_table_has_a_row_per_manager():
    section = TEXT.split("## パッケージマネージャー対応\n", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| (uv|Poetry|PDM|Hatch|Pipenv|Conda / mamba|pixi|setuptools|pip) \|",
                      section, re.MULTILINE)
    assert rows == ["uv", "Poetry", "PDM", "Hatch", "Pipenv", "Conda / mamba", "pixi",
                    "setuptools", "pip"]
