"""docs/GRAPH_SCHEMA.md owns tables, the worked example, the ID formula, the GQL
cookbook and the limits (spec §10); its examples must match the code."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from graph_generator import config, pipeline
from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from scripts.gql_lint import lint_gql

ROOT = Path(__file__).resolve().parents[1]
F1 = ROOT / "test_codes" / "iryo-kanri-system"
TEXT = (ROOT / "docs" / "GRAPH_SCHEMA.md").read_text(encoding="utf-8")

SECTIONS = [
    "1. 問題: ファイルでは答えられない問い", "2. ノード表", "3. エッジ表",
    "4. 具体例: F1 の `fee_page` から `FeeCalculator.calculate` へ", "5. ID 規則",
    "6. プロパティグラフと接続", "7. GQL クエリ集", "8. このグラフが表していないもの"]


def test_sections_in_order():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == SECTIONS


@pytest.mark.parametrize("fact", [
    "_make_id(kind, repo, relpath, qualname)", "ID_SCHEME", "<locals>", "<lambda@L>",
    "Cls.prop{get}", "<module>", "POSSIBLY_CALLS_MAX_CANDIDATES", "codedoc-python",
    "TYPE_CHECKING", "Files.module"])
def test_owned_facts_are_stated(fact):
    assert fact in TEXT


def test_every_table_is_listed_with_all_its_columns():
    for table, spec in {**NODE_SPEC, **EDGE_SPEC}.items():
        row = re.search(rf"^\| {table} \|(.*)$", TEXT, re.MULTILINE)
        assert row, table
        for col, _type in spec[1]:
            assert f"`{col}`" in row.group(1), f"{table}.{col}"


def test_gql_examples_fit_the_schema():
    blocks = re.findall(r"^```sql\n(.*?)^```", TEXT, re.MULTILINE | re.DOTALL)
    assert blocks
    for block in blocks:
        assert lint_gql(block, NODE_SPEC, EDGE_SPEC) == []


def test_worked_example_code_is_the_f1_code():
    blocks = re.findall(r"^```python\n(.*?)^```", TEXT, re.MULTILINE | re.DOTALL)
    fees = (F1 / "patient-portal/src/iryo/portal/fees.py").read_text(encoding="utf-8")
    fee = (F1 / "iryo-billing/src/iryo/billing/fee.py").read_text(encoding="utf-8")
    assert blocks[0] == fees
    assert blocks[1] == "".join(fee.splitlines(keepends=True)[:15])


@pytest.mark.parametrize("kind, relpath, qualname", [
    ("file", "patient-portal/src/iryo/portal/fees.py", ""),
    ("file", "iryo-billing/src/iryo/billing/fee.py", ""),
    ("class", "patient-portal/src/iryo/portal/fees.py", "<module>"),
    ("class", "iryo-billing/src/iryo/billing/fee.py", "FeeCalculator"),
    ("method", "patient-portal/src/iryo/portal/fees.py", "<module>"),
    ("method", "patient-portal/src/iryo/portal/fees.py", "fee_page"),
    ("method", "iryo-billing/src/iryo/billing/fee.py", "FeeCalculator.calculate"),
    ("method", "iryo-billing/src/iryo/billing/pointmath.py", "PointMath.to_yen"),
])
def test_worked_example_ids_match_make_id(kind, relpath, qualname, monkeypatch):
    monkeypatch.setattr(config, "ID_PREFIX", "a")
    node_id = pipeline._make_id(kind, "iryo-kanri-system", relpath, qualname)
    assert f"`{node_id}`" in TEXT
