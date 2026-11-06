"""scripts.doccheck: each check on small inputs, then the real repository."""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from scripts import doccheck

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("heading, expected", [
    ("CLI リファレンス", "cli-リファレンス"),
    ("鮮度とレジューム", "鮮度とレジューム"),
    ("5. ID 規則", "5-id-規則"),
    ("webapp と MCP サーバーをローカルで動かす", "webapp-と-mcp-サーバーをローカルで動かす"),
    ("`resolutions.json`", "resolutionsjson"),
    ("環境の用意（--provision-env）", "環境の用意--provision-env"),
])
def test_slug_follows_github(heading, expected):
    assert doccheck.slug(heading.replace("`", "")) == expected


def test_anchors_skip_code_and_number_duplicates():
    md = "# 概要\n```\n# not a heading\n```\n## 概要\n### `units.json`\n"
    assert doccheck.anchors(md) == {"概要", "概要-1", "unitsjson"}


def test_links_resolve(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "A.md").write_text("# 1. 問題\n[up](../README.md#使い方)\n", encoding="utf-8")
    (tmp_path / "README.md").write_text(
        "## 使い方\n[a](docs/A.md#1-問題) [b](docs/B.md) [c](docs/A.md#nope) "
        "[d](https://example.com/x) ![img](pic.png) [e](#使い方) [f](#none)\n"
        "```\n[g](missing.md)\n```\n`HANDLERS[key](...)`\n", encoding="utf-8")
    errors = doccheck.check_links(tmp_path, ("README.md", "docs/A.md", "docs/C.md"))
    assert errors == ["README.md: broken link docs/B.md",
                      "README.md: missing anchor docs/A.md#nope",
                      "README.md: missing anchor #none",
                      "docs/C.md: missing"]


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers()
    gen = sub.add_parser("generate").add_subparsers()
    g = gen.add_parser("graph")
    g.add_argument("target_dir", nargs="?")
    g.add_argument("--peer", action="append")
    e = sub.add_parser("evaluate")
    e.add_argument("--fixture", choices=["py_layouts", "all"])
    return p


def test_cli_surface_walks_nested_commands():
    s = doccheck.cli_surface(_parser())
    assert s == {"commands": {"generate", "generate graph", "evaluate"},
                 "flags": {"--peer", "--fixture"}, "positionals": {"target_dir"},
                 "choices": {"py_layouts", "all"}}


def test_check_cli_reports_undocumented_terms():
    readme = "| `generate graph [target_dir]` | `--peer` |\n| `evaluate` | `--fixture all` |\n"
    errors = doccheck.check_cli(readme, doccheck.cli_surface(_parser()))
    assert errors == ["README.md: CLI term py_layouts not documented"]
    assert doccheck.check_cli("`evaluate`", {"commands": {"setup spanner"}, "flags": set(),
                                             "positionals": set(), "choices": set()}) == [
        "README.md: command `setup spanner` not documented"]


def test_real_cli_matches_contract_c7():
    s = doccheck.cli_surface(doccheck.cli_parser())
    assert {"init", "analyze", "generate wiki", "generate graph", "validate", "crossref",
            "evaluate", "setup spanner", "skill"} <= s["commands"]
    assert {"--force", "--repo-name", "--repos", "--peer", "--provision-env", "--dry-run",
            "--fixture", "--env", "--dump-edges", "--quiet-misses", "--instance",
            "--database", "--region", "--skip-instance", "--check"} <= s["flags"]
    assert {"iryo-kanri-system", "py_layouts", "multi_repo", "all"} <= s["choices"]


def test_config_keys_come_from_env_reads_only():
    src = ("import os\nA = _env('SPANNER_DATABASE', 'x')\nB = _env_int('PY_LSP_MAX_SESSIONS', 2)\n"
           "C = os.environ.get('PY_ENV_UNITS')\nD = os.getenv('PEER_REPOS', '')\n"
           "E = {}.get('NOT_A_KEY')\nF = _env('lowercase', '')\n")
    assert doccheck.config_keys(src) == {"SPANNER_DATABASE", "PY_LSP_MAX_SESSIONS",
                                         "PY_ENV_UNITS", "PEER_REPOS"}
    assert doccheck.module_constants(src) == {"A", "B", "C", "D", "E", "F"}


def test_check_config_rows():
    readme = ("## 設定リファレンス\n| キー | 既定値 |\n|---|---|\n| `SPANNER_DATABASE` | x |\n"
              "| `INTELEPHENSE_PATH` | y |\n| `SKIP_DIRS`(コード定数) | z |\n## 次\n| `PEER_REPOS` | |\n")
    errors = doccheck.check_config(readme, {"SPANNER_DATABASE", "PEER_REPOS"}, {"SKIP_DIRS"})
    assert errors == ["README.md: config key PEER_REPOS has no row in 設定リファレンス",
                      "README.md: 設定リファレンス lists INTELEPHENSE_PATH, which nothing reads"]


def test_check_tables():
    doc = ("## 2. ノード表\n| 表 | カラム |\n|---|---|\n| Files | `file_id` `path` |\n"
           "| DbTables | `table_id` |\n## 3. エッジ表\n| 表 | カラム |\n|---|---|\n"
           "| DirContainsFile | `edge_id` `dir_id` `file_id` |\n")
    node = {"Files": ("file_id", [("file_id", "str"), ("path", "str"), ("repo", "str")]),
            "Classes": ("class_id", [("class_id", "str")])}
    edge = {"DirContainsFile": EDGE_SPEC["DirContainsFile"]}
    assert doccheck.check_tables(doc, node, edge) == [
        "docs/GRAPH_SCHEMA.md: Files.repo not listed",
        "docs/GRAPH_SCHEMA.md: table Classes not listed",
        "docs/GRAPH_SCHEMA.md: lists DbTables, which is not in the schema"]


@pytest.mark.parametrize("text, expected", [
    ("短い文です。\n", []),
    ("これは強力です。\n", ["x: marketing word 強力"]),
    ("`強力` はコードの中\n```\n網羅的\n```\n", []),
    ("完了しました！\n", ["x: exclamation mark"]),
    ("done! ok\n", ["x: exclamation mark"]),
    ("a != b と ![図](x.png)\n", []),
    ("<!-- BEGIN schema facts: generated -->\n本文です。\n<!-- END -->\n", []),
    ("結果 \U0001F680\n", ["x: emoji"]),
    ("| 2026-10-06 | 〔16で記入〕 |\n", ["x: unfilled placeholder 〔16で記入〕"]),
])
def test_check_prose(text, expected):
    assert doccheck.check_prose("x", text) == expected


def test_check_gql_lints_graph_blocks_only():
    doc = ("```sql\nSELECT 1 FROM INFORMATION_SCHEMA.TABLES;\n```\n"
           "```sql\nGRAPH g\nMATCH (c:Classes) RETURN c.namespace;\n```\n")
    assert doccheck.check_gql("d.md", doc, NODE_SPEC, EDGE_SPEC) == [
        "d.md: statement 1: Classes has no column namespace"]


def test_repository_docs_pass():
    assert doccheck.run(ROOT) == []
