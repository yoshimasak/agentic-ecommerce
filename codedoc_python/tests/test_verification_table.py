"""scripts.verification_table: report dicts (master "Report shapes") become table rows."""
from __future__ import annotations

import pytest

from scripts.verification_table import format_row


def _report(**over) -> dict:
    base = {"fixture": "iryo-kanri-system", "mode": "no-env", "cases": 120,
            "verdicts": {"correct": 110, "alternate": 2, "wrong": 0, "unanswered": 8},
            "completeness": {"value": 112, "required": 103, "pass": True},
            "node_coverage": {"value": 0.967, "pass": True},
            "edge_rate": {"value": 0.9123, "pass": True},
            "qa": {"value": 0.95, "pass": True}, "cross_repo": None,
            "per_category": {}, "edges": {"precision": 1.0, "recall": 0.9}, "misses": [],
            "pass": True}
    base.update(over)
    return base


@pytest.mark.parametrize("report, expected", [
    (_report(),
     "| `iryo-kanri-system` | 既定 | 120 | 110 | 2 | 0 | 8 | 112（必要 103） | 0.967 | 0.912 | 0.950 | — | PASS |"),
    (_report(mode="env", edge_rate={"value": 0.8, "pass": False}, **{"pass": False}),
     "| `iryo-kanri-system` | `--env` | 120 | 110 | 2 | 0 | 8 | 112（必要 103） | 0.967 | 0.800（未達） | 0.950 | — | FAIL |"),
    (_report(fixture="multi_repo", cases=12, node_coverage=None, edge_rate=None, qa=None,
             verdicts={"correct": 12, "alternate": 0, "wrong": 0, "unanswered": 0},
             completeness={"value": 12, "required": 11, "pass": True},
             cross_repo={"expected": 9, "actual": 9, "missing": [], "extra": [], "pass": True}),
     "| `multi_repo` | 既定 | 12 | 12 | 0 | 0 | 0 | 12（必要 11） | — | — | — | 一致 | PASS |"),
    (_report(fixture="multi_repo", node_coverage=None, edge_rate=None, qa=None,
             cross_repo={"expected": 9, "actual": 8, "missing": ["a"], "extra": [], "pass": False}),
     "| `multi_repo` | 既定 | 120 | 110 | 2 | 0 | 8 | 112（必要 103） | — | — | — | 不一致（不足 1、余分 0） | PASS |"),
    ({"fixture": "py_layouts", "mode": "env", "error": "uv not found"},
     "| `py_layouts` | `--env` | エラー: uv not found |"),
])
def test_format_row(report, expected):
    assert format_row(report) == expected
