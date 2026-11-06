"""Rows of the verification table in docs/LSP_RESOLUTION.md §13, from real runs.

Run from codedoc_python/:  .venv/bin/python -m scripts.verification_table

It runs `evaluate_fixture` for every fixture in both modes (env mode needs uv
and, on its first run, the network), prints one Markdown row per run in the
table's column order, and exits 1 if any run failed its gates.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _count(x) -> int:
    return x if isinstance(x, int) else len(x)


def _metric(m: dict | None) -> str:
    if m is None:
        return "—"
    v = m["value"]
    text = f"{v:.3f}" if isinstance(v, float) else str(v)
    return text if m["pass"] else f"{text}（未達）"


def _cross(c: dict | None) -> str:
    if c is None:
        return "—"
    if c["pass"]:
        return "一致"
    return f"不一致（不足 {_count(c['missing'])}、余分 {_count(c['extra'])}）"


def format_row(report: dict) -> str:
    """One table row: fixture, mode, cases, the four verdicts, the gates, result."""
    mode = "`--env`" if report["mode"] == "env" else "既定"
    if "error" in report:
        return f"| `{report['fixture']}` | {mode} | エラー: {report['error']} |"
    v = report["verdicts"]
    comp = report["completeness"]
    cells = [f"`{report['fixture']}`", mode, str(report["cases"]), str(v["correct"]),
             str(v["alternate"]), str(v["wrong"]), str(v["unanswered"]),
             f"{comp['value']}（必要 {comp['required']}）",
             _metric(report["node_coverage"]), _metric(report["edge_rate"]),
             _metric(report["qa"]), _cross(report["cross_repo"]),
             "PASS" if report["pass"] else "FAIL"]
    return "| " + " | ".join(cells) + " |"


def main() -> int:
    from graph_generator.evaluate import FIXTURES, evaluate_fixture

    ok = True
    for fixture in FIXTURES:
        for env_mode in (False, True):
            report = evaluate_fixture(fixture, str(ROOT), env_mode=env_mode,
                                      printer=lambda *args, **kwargs: None)
            print(format_row(report))
            ok = ok and bool(report.get("pass"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
