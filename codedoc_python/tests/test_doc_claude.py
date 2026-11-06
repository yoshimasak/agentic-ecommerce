"""CLAUDE.md (English) gives a coding agent this variant's commands and invariants."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TEXT = (Path(__file__).resolve().parents[1] / "CLAUDE.md").read_text(encoding="utf-8")


def test_sections_follow_the_sibling_format():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == [
        "Project overview", "Environment & commands", "Architecture",
        "Test fixtures (`test_codes/`)"]


@pytest.mark.parametrize("fact", [
    "pyright 1.1.414", "uv venv --python 3.13 .venv", "Never create `graph_query_agent/.env`",
    "-m lsp", "--cov-fail-under=85", "evaluate --env", "InstructionProvider", "ID_SCHEME = 1",
    "https://spanner.googleapis.com/mcp", ".claude/skills/gql", "python -m graph_generator skill",
    "codedoc-python", "never generated from pyright output",
    "never add comments to fixture code", "scripts/gql_lint.py", "Python 3.12 on Linux",
    "`GOOGLE_CLOUD_PROJECT` has no hardcoded default", "-m network --no-cov",
    "uv run --python 3.12 python test_codes/_gt/"])
def test_key_facts_are_stated(fact):
    assert fact in TEXT


def test_written_in_english():
    japanese = [line for line in TEXT.splitlines() if re.search(r"[぀-ヿ一-鿿]", line)]
    assert len(japanese) <= 2, japanese
