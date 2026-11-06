"""docs/CROSS_PROJECT.md owns distributions and repos, identity, peers, crossref,
the verification runbook and the limits (spec §10)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from scripts.gql_lint import lint_gql

TEXT = (Path(__file__).resolve().parents[1] / "docs" / "CROSS_PROJECT.md").read_text(encoding="utf-8")

SECTIONS = [
    "1. 問題: 同じ名前、同じコードでも相手が違う", "2. 1 つのリポジトリの中の配布物", "3. 同一性",
    "4. ピア: Phase 1.6 でほかのリポジトリを見る", "5. `crossref`: 投入後にリポジトリ間のエッジを引く",
    "6. グラフでの見え方", "7. 検証ランブック", "8. 制限"]


def test_sections_in_order():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == SECTIONS


@pytest.mark.parametrize("fact", [
    "no owner", "two owners", "node missing", "repo not ingested", "crossref_report.json",
    "direct_url.json", "iryo-shared", "CROSS_REPO_EDGES", "duplicate_packages", "PEER_REPOS",
    "--peer [name=]path", "CrossRepoCalls", "CrossRepoRef", "distribution"])
def test_owned_facts_are_stated(fact):
    assert fact in TEXT


def test_report_stats_keys_are_explained():
    table = TEXT.split("| `stats` のキー | 意味 |", 1)[1].split("\n\n", 1)[0]
    for key in ("repos", "external_records", "call_edges", "ref_edges", "not_edge_kind",
                "not_cross_repo", "drops_by_reason"):
        assert f"`{key}`" in table, key


def test_gql_examples_fit_the_schema():
    blocks = re.findall(r"^```sql\n(.*?)^```", TEXT, re.MULTILINE | re.DOTALL)
    assert blocks
    for block in blocks:
        assert lint_gql(block, NODE_SPEC, EDGE_SPEC) == []
