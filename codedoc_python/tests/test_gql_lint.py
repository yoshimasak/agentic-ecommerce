"""scripts.gql_lint: each mistake class is caught; valid queries pass."""
from __future__ import annotations

import pytest

from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from scripts.gql_lint import gql_blocks, lint_gql


def _lint(text: str) -> list[str]:
    return lint_gql(text, NODE_SPEC, EDGE_SPEC)


@pytest.mark.parametrize("query", [
    "GRAPH g\nMATCH (c:Methods)-[e:MethodCalls]->(m:Methods {fqmn: 'a.b.C.f'})\n"
    "RETURN c.fqmn, e.resolution, e.call_line",
    "GRAPH g\nMATCH (m:Methods)<-[e:MethodCalls]-(c:Methods)\nWHERE m.name = 'f'\nRETURN c.fqmn",
    "GRAPH g\nMATCH (child:Classes)-[:ClassInherits]->{1,5}(a:Classes {qualname: 'Base'})\n"
    "RETURN DISTINCT child.fqcn",
    "GRAPH g\nMATCH (a:Methods)-[e:MethodCalls]->(b:Methods)\n"
    "WHERE a.distribution <> b.distribution\n"
    "RETURN a.distribution AS caller_dist, b.distribution AS callee_dist, COUNT(*) AS calls\n"
    "GROUP BY caller_dist, callee_dist ORDER BY calls DESC LIMIT 20",
    "GRAPH g\nMATCH (f:Files)-[:FileDefinesClass]->(c:Classes)-[:ClassDefinesMethod]->(m:Methods)\n"
    "WHERE f.module = 'iryo.billing.fee'\nRETURN c.qualname AS cls, m.qualname AS member, m.member_kind",
    "-- comment line\nGRAPH g MATCH (x:Files) RETURN COUNT(x) AS n;\n"
    "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES",
    "GRAPH g\nMATCH (a:Methods {fqmn: 'p.m.Cls.prop{get}'})-[e:MethodCalls]->(b)\n"
    "RETURN b.fqmn",
])
def test_valid_queries_pass(query):
    assert _lint(query) == []


@pytest.mark.parametrize("query, expected", [
    ("MATCH (a:Files) RETURN a.path", "does not start with GRAPH"),
    ("GRAPH g\nRETURN 1", "no MATCH"),
    ("GRAPH g\nMATCH (a:Files)", "no RETURN"),
    ("GRAPH g\nMATCH (a:Files RETURN a.path", "unbalanced brackets"),
    ("GRAPH g\nMATCH (a:DbTables) RETURN a.name", "unknown node label DbTables"),
    ("GRAPH g\nMATCH (a:Methods)-[e:Calls]->(b:Methods) RETURN a.name", "unknown edge label Calls"),
    ("GRAPH g\nMATCH (a:Classes) RETURN a.namespace", "Classes has no column namespace"),
    ("GRAPH g\nMATCH (a:Classes {fqmn: 'x'}) RETURN a.name", "Classes has no column fqmn"),
    ("GRAPH g\nMATCH (c:Classes)-[:FileDefinesClass]->(f:Files) RETURN f.path",
     "FileDefinesClass goes Files -> Classes, not Classes -> Files"),
    ("GRAPH g\nMATCH (a:Classes)-[i:ClassInherits]->{1,3}(b:Classes) RETURN i.kind",
     "i is a quantified edge variable"),
    ("GRAPH g\nMATCH (a:Methods) RETURN a", "RETURN a returns a graph element"),
    ("GRAPH g\nMATCH (a:Methods) RETURN b.name", "unknown variable b"),
    ("GRAPH g\nMATCH (a:Methods)-[x:MethodCalls]->(a:Files) RETURN a.name",
     "variable a bound to Methods and Files"),
    ("GRAPH g\nMATCH (a:Methods) ~~ (b:Methods) RETURN a.name", "unrecognized pattern text"),
    ("GRAPH g\nMATCH (a:Methods)-[:MethodCalls]->(b) RETURN b.fqcn", "Methods has no column fqcn"),
    ("GRAPH g\nMATCH (a:Methods)-[:MethodCalls]->(b:Methods) RETURN a.fqmn, b.fqmn",
     "RETURN names fqmn twice"),
    ("GRAPH g\nMATCH (a:Files) RETURN a.path AS p, COUNT(*) AS n GROUP BY p HAVING n > 1",
     "HAVING is not GQL"),
    ("GRAPH g\nMATCH (order:Files) RETURN order.path AS p", "variable order is a reserved word"),
    ("GRAPH g\nMATCH (a:Files) RETURN a.path AS from", "RETURN name from is a reserved word"),
    ("GRAPH g\nMATCH (a:Files) RETURN a.embedding AS v", "never return embedding"),
    ("GRAPH g\nMATCH (a:Files) RETURN COUNT(*) AS rows", "RETURN name rows is a reserved word"),
    ("GRAPH g\nMATCH (new:Files) RETURN new.path AS p", "variable new is a reserved word"),
])
def test_mistakes_are_reported(query, expected):
    errors = _lint(query)
    assert any(expected in e for e in errors), errors


def test_statements_are_numbered():
    errors = _lint("GRAPH g MATCH (a:Files) RETURN a.path;\nGRAPH g MATCH (b:Nope) RETURN b.x")
    assert errors and all(e.startswith("statement 2:") for e in errors)


@pytest.mark.parametrize("query", [
    "GRAPH g\nMATCH (a:Methods)-[:MethodCalls]->(b:Methods) RETURN a.fqmn AS caller, b.fqmn AS callee",
    "GRAPH g\nMATCH (m:Methods {fqmn: @fqmn})-[e]-(n)\n"
    "RETURN ARRAY_TO_STRING(LABELS(e), ',') AS edge_labels, m IS SOURCE OF e AS outgoing,\n"
    "       COUNT(*) AS edges GROUP BY edge_labels, outgoing ORDER BY edges DESC",
    "GRAPH g\nMATCH (a:Files)-[:FileDependsOn]->(b:Files) RETURN a.path AS path, COUNT(*) AS deps\n"
    "GROUP BY path NEXT FILTER deps > 3 RETURN path, deps",
])
def test_aliases_functions_and_next_pass(query):
    assert _lint(query) == []


def test_gql_blocks_pair_fences_whatever_their_tags():
    doc = ("```bash\nGRAPH not gql\n```\n"       # a bash block is never GQL
           "```\nplain\n```\n"
           "```sql\nGRAPH g MATCH (f:Files) RETURN f.path;\n```\n"
           "```gql\nGRAPH g MATCH (c:Classes) RETURN c.fqcn\n```\n"
           "```sql\nSELECT 1\n```\n")
    assert gql_blocks(doc) == ["GRAPH g MATCH (f:Files) RETURN f.path;\n",
                               "GRAPH g MATCH (c:Classes) RETURN c.fqcn\n"]
