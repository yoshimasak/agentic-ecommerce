"""docs/LSP_RESOLUTION.md owns Phase 1.6: cases, engine choice, discovery and sessions,
runtime model, algorithm, classification, helpers, rules, gates, statuses,
resolutions.json, verification and limits (spec §10)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from graph_generator.py_model import POSSIBLY_REASONS, RULES, STATUSES, UNRESOLVED_REASONS

TEXT = (Path(__file__).resolve().parents[1] / "docs" / "LSP_RESOLUTION.md").read_text(encoding="utf-8")

SECTIONS = [
    "1. 問題: 構文だけでは相手が分からない", "2. なぜ pyright か", "3. 発見とセッション",
    "4. 実行時モデル", "5. サイトごとの手順", "6. 定義位置の分類", "7. 補助判定",
    "8. 規則と格上げ", "9. ゲート", "10. status と理由", "11. import 表モード",
    "12. `resolutions.json`", "13. 正しさの検証", "14. 制限"]


def test_sections_in_order():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == SECTIONS


@pytest.mark.parametrize("fact", [
    *(f"R{i}" for i in range(1, 12)), *(f"G{i}" for i in range(1, 10)),
    *(f"H{i}" for i in range(1, 6)), "U1", *STATUSES, *POSSIBLY_REASONS, *UNRESOLVED_REASONS,
    *RULES, "Pyright language server 1.1.414 starting", "Found N source files", "Self@C",
    "(type) X = C", "type[C]", "direct_url.json", "2026-10-05/06", "閉じた世界", "__new__",
    "PY_LSP_PYTHON_VERSION=3.12", "trace_oracle.py", "check_ground_truth.py"])
def test_owned_facts_are_stated(fact):
    assert fact in TEXT


def test_classification_table_has_ten_rows():
    rows = re.findall(r"^\| (\d+) \|", TEXT, re.MULTILINE)
    assert rows == [str(i) for i in range(1, 11)]


def test_verification_table_has_a_row_per_fixture_and_mode():
    rows = re.findall(r"^\| `(iryo-kanri-system|py_layouts|multi_repo)` \| (既定|`--env`) \|",
                      TEXT, re.MULTILINE)
    assert rows == [(f, m) for f in ("iryo-kanri-system", "py_layouts", "multi_repo")
                    for m in ("既定", "`--env`")]
