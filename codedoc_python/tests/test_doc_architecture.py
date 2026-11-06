"""docs/ARCHITECTURE.md owns phases, components, data flow, run modes, checkpoints,
the query stack and the design decisions (spec §10)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TEXT = (Path(__file__).resolve().parents[1] / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")

SECTIONS = [
    "1. 解決したい問題", "2. 2 トラック設計", "3. コンポーネント地図", "4. フェーズ表",
    "5. データの流れ", "6. 実行モードと `PipelineData` の受け渡し", "7. チェックポイントと鮮度の設計",
    "8. `NODE_SPEC` / `EDGE_SPEC` を唯一の定義にする", "9. 並行・レート制限・リトライ",
    "10. 問い合わせの経路", "11. 検証アーキテクチャ", "12. 主要な設計判断"]


def test_sections_in_order():
    assert re.findall(r"^## (.+)$", TEXT, re.MULTILINE) == SECTIONS


@pytest.mark.parametrize("fact", [
    "phase1_scan", "phase1b_treesitter_entities", "phase1c_lsp_resolution", "phase8_write_nodes",
    "phase9_write_edges", "phase10_generate_embeddings", "build_node_rows", "derive_edge_rows",
    "run_docs_pipeline", "run_graph_pipeline", "pipeline_data.pkl", "graph_checkpoint.json",
    "InstructionProvider", "ID_SCHEME", "PY_LSP_MAX_SESSIONS", "py_model.py", "py_layout.py",
    "py_session.py", "py_classify.py", "py_semantics.py", "py_rules.py", "py_importtable.py",
    "py_provision.py", "scripts/gql_lint.py", "graph_generator/skill.py", "SkillToolset",
    "McpToolset", "execute_sql_readonly", "scripts/cookbook_live.py"])
def test_owned_facts_are_stated(fact):
    assert fact in TEXT
