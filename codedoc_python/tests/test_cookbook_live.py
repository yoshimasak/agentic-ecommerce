"""scripts.cookbook_live without a network: recipe parsing, sample values, placeholders,
result decoding, the read-only probe and the report. The live run is not part of the suite."""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from scripts import cookbook_live as live
from scripts.gql_lint import lint_gql

DOC = """# Cookbook

## Find

### F1. A method by its key

```gql
GRAPH code_graph_a
MATCH (m:Methods {fqmn: @fqmn})
WHERE m.repo = @repo
RETURN m.qualname AS qualname
```

Prose with an e-mail a@b.example and @@version.

### F2. Plain SQL

```sql
SELECT path FROM Files WHERE STRPOS(path, @part) > 0 AND path <> '@not_a_param'
```
"""


class FakeClient:
    """Answers queries from a function; records what it was asked."""

    def __init__(self, answer, tools=("create_session", "execute_sql_readonly")):
        self.answer, self.tools, self.asked = answer, list(tools), []

    async def query(self, sql, params):
        self.asked.append((sql, dict(params)))
        return self.answer(sql, params)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_parameters_ignore_strings_mail_and_system_variables():
    assert live.parameters("WHERE a = @fqmn AND b = 'x@y' AND c = @@v AND d = @repo OR e = @fqmn") \
        == ["fqmn", "repo"]


def test_recipes_parse_ids_titles_queries_and_parameters():
    items = live.recipes(DOC, "doc.md")
    assert [(r.id, r.title, r.params) for r in items] == [
        ("F1", "A method by its key", ["fqmn", "repo"]), ("F2", "Plain SQL", ["part"])]
    assert items[0].sql.startswith("GRAPH code_graph_a") and items[0].source == "doc.md"


@pytest.mark.parametrize("body", ["no block\n", "```gql\nGRAPH g\n```\n```gql\nGRAPH g\n```\n"])
def test_a_recipe_needs_exactly_one_query(body):
    with pytest.raises(ValueError, match="query blocks, want 1"):
        live.recipes(f"### F1. Broken\n{body}", "doc.md")


def test_with_graph_replaces_the_whole_name_only():
    sql = "GRAPH code_graph_a MATCH (f:Files) RETURN 'code_graph_ab' AS x"
    assert live.with_graph(sql, "g2") == "GRAPH g2 MATCH (f:Files) RETURN 'code_graph_ab' AS x"


def _result(structured=None, text="", error=False):
    content = [types.SimpleNamespace(text=text)] if text else []
    return types.SimpleNamespace(isError=error, structuredContent=structured, content=content)


def test_results_decode_rows_and_errors():
    assert live.rows_of(_result({"metadata": {}, "rows": [["a", "1"]]})) == [["a", "1"]]
    assert live.rows_of(_result({"metadata": {}})) == []                  # no rows key: no rows
    assert live.rows_of(_result(text=json.dumps({"rows": [["b"]]}))) == [["b"]]
    assert live.payload(_result(text="")) == {}
    with pytest.raises(live.QueryError, match="Syntax error"):
        live.rows_of(_result(text="Syntax error: Expected )", error=True))


def test_samples_come_from_the_first_seed_that_answers():
    def answer(sql, _params):
        if "MethodCalls" in sql:
            raise live.QueryError("no such graph")
        if "member_kind <> 'module_body'" in sql:
            return [["pkg.mod.f"]]
        return []
    client = FakeClient(answer)
    samples = asyncio.run(live.sample_values(client, {"fqmn", "repo", "part"}, "g2"))
    assert samples == {"fqmn": "pkg.mod.f", "part": live.FIXED["part"]}
    assert all(sql.startswith("GRAPH g2 ") for sql, _p in client.asked)


def test_run_reports_ok_empty_error_and_no_sample():
    items = live.recipes(DOC, "doc.md")
    items.append(live.Recipe("F3", "Broken", "doc.md", "GRAPH code_graph_a MATCH", []))

    def answer(sql, params):
        if sql.endswith("MATCH"):
            raise live.QueryError("Syntax error")
        if sql.startswith("SELECT"):
            return [["a.py"]]
        return []
    without = asyncio.run(live.run(FakeClient(answer), items, "code_graph_a", placeholders=False))
    assert [(o.id, o.status) for o in without] == [("F1", "no sample"), ("F2", "ok"), ("F3", "error")]
    assert without[0].message == "no sample for @fqmn, @repo"
    filled = asyncio.run(live.run(FakeClient(answer), items, "code_graph_a", placeholders=True))
    assert [(o.id, o.status) for o in filled] == [("F1", "empty"), ("F2", "ok"), ("F3", "error")]
    assert filled[0].params == {"fqmn": live.PLACEHOLDER, "repo": live.PLACEHOLDER}


def test_the_read_only_probe_wants_a_refusal():
    def refuse(_sql, _params):
        raise live.QueryError("DML statements may not be performed in single-use transactions")
    assert asyncio.run(live.probe_readonly(FakeClient(refuse))) == ""
    assert "accepted DML" in asyncio.run(live.probe_readonly(FakeClient(lambda s, p: [])))


def _main(tmp_path, answer, tools=("create_session", "execute_sql_readonly"), *extra):
    out = tmp_path / "report.json"
    code = live.main(["--database", "projects/p/instances/i/databases/d", "--graph", "code_graph_a",
                      "--placeholders", "--probe-readonly", "--json", str(out), *extra],
                     make_client=lambda database: FakeClient(answer, tools))
    return code, json.loads(out.read_text(encoding="utf-8"))


def test_main_passes_when_every_recipe_runs_and_the_probe_is_refused(tmp_path, capsys):
    def answer(sql, _params):
        if sql.startswith("UPDATE"):
            raise live.QueryError("refused")
        return []
    code, report = _main(tmp_path, answer)
    assert code == 0 and report["counts"]["error"] == 0 and report["problems"] == []
    assert report["database"] == "projects/p/instances/i/databases/d"
    assert len(report["recipes"]) == len(live.load_recipes())
    assert "(read-only probe refused)" in capsys.readouterr().out


def test_main_fails_on_a_missing_read_tool_or_an_accepted_write(tmp_path):
    code, report = _main(tmp_path, lambda s, p: [], ("create_session",))
    assert code == 1
    assert "missing tool: execute_sql_readonly" in report["problems"]
    assert any("accepted DML" in p for p in report["problems"])


def test_every_seed_query_fits_the_schema():
    for name, seeds in live.SEEDS.items():
        for seed in seeds:
            assert lint_gql(seed, NODE_SPEC, EDGE_SPEC) == [], (name, seed)


def test_a_json_rpc_error_is_reported_as_a_failed_query():
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    class Session:
        async def call_tool(self, name, args):
            raise McpError(ErrorData(code=-32602, message="Invalid params"))

    client = live.SpannerMcp("https://example.invalid/mcp", {}, "projects/p/instances/i/databases/d")
    client._mcp, client._session = Session(), "projects/p/instances/i/databases/d/sessions/s"
    with pytest.raises(live.QueryError, match="MCP error: Invalid params"):
        asyncio.run(client.query("SELECT 1", {}))
