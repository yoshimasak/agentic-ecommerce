"""Run the skills' recipes live through Google's Spanner remote MCP server, as an agent would.

Run from codedoc_python/ (needs Application Default Credentials and a database that holds this
repository's schema):
    .venv/bin/python -m scripts.cookbook_live [--database projects/P/instances/I/databases/D]
        [--graph NAME] [--placeholders] [--probe-readonly] [--json OUT]

Every recipe of the gql skill's cookbook and the impact skill's recipes runs with
execute_sql_readonly, through the same MCP client library and the same credential headers the
graph_query_agent uses. Each parameter takes a sample value from a seed query (the most-called
method, the most-imported file, ...); a recipe whose parameter has no sample is reported as
`no sample` and not run, unless --placeholders gives every missing parameter a dummy value: on an
empty database that still proves Spanner accepts every recipe (syntax, labels, properties,
parameters). --probe-readonly also sends one DML statement and expects the server to refuse it.
The report lists, per recipe, ok with its row count, empty, error with Spanner's message, or no
sample. It exits 1 on any error: a recipe that Spanner refuses is a bug in the skill.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECIPE_FILES = (ROOT / ".claude" / "skills" / "gql" / "references" / "cookbook.md",
                ROOT / ".claude" / "skills" / "impact" / "resources" / "impact-recipes.md")
SKILL_GRAPH = "code_graph_a"          # the graph name every recipe is written with
READ_TOOLS = ("create_session", "execute_sql_readonly")
PLACEHOLDER = "placeholder"
PROBE_DML = "UPDATE Files SET summary = summary WHERE FALSE"

_RECIPE = re.compile(r"^### (?P<id>[A-Z]\d+)\. (?P<title>.+?)\n(?P<body>.*?)(?=^### |^## |\Z)",
                     re.MULTILINE | re.DOTALL)
_FENCE = re.compile(r"^```(?:gql|sql)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_PARAM = re.compile(r"(?<![@\w])@(\w+)")

# Seed queries per parameter, tried in order; the first that returns a value gives the sample.
# The later ones serve graphs without calls, imports or subclasses.
SEEDS: dict[str, tuple[str, ...]] = {
    "repo": ("GRAPH code_graph_a MATCH (f:Files) RETURN f.repo AS repo, COUNT(*) AS files "
             "GROUP BY repo ORDER BY files DESC LIMIT 1",),
    "fqmn": ("GRAPH code_graph_a MATCH (a:Methods)-[:MethodCalls]->(m:Methods) "
             "RETURN m.fqmn AS fqmn, COUNT(*) AS callers GROUP BY fqmn ORDER BY callers DESC LIMIT 1",
             "GRAPH code_graph_a MATCH (m:Methods) WHERE m.member_kind <> 'module_body' "
             "RETURN m.fqmn AS fqmn ORDER BY fqmn LIMIT 1"),
    "fqcn": ("GRAPH code_graph_a MATCH (s:Classes)-[:ClassInherits]->(c:Classes) "
             "RETURN c.fqcn AS fqcn, COUNT(*) AS subclasses GROUP BY fqcn ORDER BY subclasses DESC LIMIT 1",
             "GRAPH code_graph_a MATCH (c:Classes) WHERE c.kind <> 'module' "
             "RETURN c.fqcn AS fqcn ORDER BY fqcn LIMIT 1"),
    "path": ("GRAPH code_graph_a MATCH (g:Files)-[:FileDependsOn]->(f:Files) "
             "RETURN f.path AS path, COUNT(*) AS dependents GROUP BY path ORDER BY dependents DESC LIMIT 1",
             "GRAPH code_graph_a MATCH (f:Files) RETURN f.path AS path ORDER BY path LIMIT 1"),
    "module": ("GRAPH code_graph_a MATCH (g:Files)-[:FileImports]->(f:Files) WHERE f.module <> '' "
               "RETURN f.module AS module, COUNT(*) AS importers GROUP BY module "
               "ORDER BY importers DESC LIMIT 1",
               "GRAPH code_graph_a MATCH (f:Files) WHERE f.module <> '' "
               "RETURN f.module AS module ORDER BY module LIMIT 1"),
    "distribution": ("GRAPH code_graph_a MATCH (f:Files) WHERE f.distribution <> '' "
                     "RETURN f.distribution AS distribution, COUNT(*) AS files "
                     "GROUP BY distribution ORDER BY files DESC LIMIT 1",),
    "topic": ("GRAPH code_graph_a MATCH (f:Files)-[:FileBelongsToModule]->(t:Modules) "
              "RETURN t.name AS topic, COUNT(*) AS files GROUP BY topic ORDER BY files DESC LIMIT 1",),
    "dir": ("GRAPH code_graph_a MATCH (f:Files) WHERE f.directory <> '' "
            "RETURN f.directory AS dir, COUNT(*) AS files GROUP BY dir ORDER BY files DESC LIMIT 1",),
    "node": ("GRAPH code_graph_a MATCH (n:LgNodes)-[:LgEdges]->(:LgNodes) "
             "WHERE n.kind = 'function' RETURN n.path AS node_path, COUNT(*) AS out_edges "
             "GROUP BY node_path ORDER BY out_edges DESC LIMIT 1",
             "GRAPH code_graph_a MATCH (n:LgNodes) WHERE n.kind = 'function' "
             "RETURN n.path AS node_path ORDER BY node_path LIMIT 1"),
    "key": ("GRAPH code_graph_a MATCH (:LgNodes)-[:LgNodeWritesKey]->(k:LgStateKeys) "
            "RETURN k.name AS key_name, COUNT(*) AS writers GROUP BY key_name "
            "ORDER BY writers DESC LIMIT 1",),
    "kind": ("GRAPH code_graph_a MATCH (r:Resources) RETURN r.kind AS resource_kind, "
             "COUNT(*) AS resources GROUP BY resource_kind ORDER BY resources DESC LIMIT 1",),
    "resource": ("GRAPH code_graph_a MATCH (:Methods)-[:MethodUsesResource]->(r:Resources) "
                 "RETURN r.name AS resource_name, COUNT(*) AS users GROUP BY resource_name "
                 "ORDER BY users DESC LIMIT 1",),
    "base_repo": ("GRAPH code_graph_a MATCH (c:Commits) RETURN c.repo AS base_repo, "
                  "COUNT(*) AS commits GROUP BY base_repo ORDER BY commits DESC LIMIT 1",),
    "sha": ("GRAPH code_graph_a MATCH (c:Commits) WHERE c.snapshot <> '' "
            "RETURN c.sha AS sha, c.committed_at AS committed_at "
            "ORDER BY committed_at DESC LIMIT 1",),
    "pr": ("GRAPH code_graph_a MATCH (p:PullRequests)-[:PullRequestClosesIssue]->(:Issues) "
           "RETURN p.number AS pr, COUNT(*) AS issues GROUP BY pr ORDER BY issues DESC LIMIT 1",
           "GRAPH code_graph_a MATCH (p:PullRequests) RETURN p.number AS pr "
           "ORDER BY pr DESC LIMIT 1"),
    "incident": ("GRAPH code_graph_a MATCH (i:Incidents) RETURN i.incident_key AS incident, "
                 "i.started_at AS started_at ORDER BY started_at DESC LIMIT 1",),
}
# Parameters whose sample needs no query. Line 1 always lies in a file's `<module>` member, so
# F5 has a row for any seeded path; H7 compares any text.
FIXED = {"part": "init", "line": "1", "text": "queue not found"}


@dataclass
class Recipe:
    id: str
    title: str
    source: str
    sql: str
    params: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    id: str
    title: str
    source: str
    status: str                       # ok | empty | error | no sample
    rows: int = 0
    message: str = ""
    params: dict[str, str] = field(default_factory=dict)


class QueryError(Exception):
    """The server answered a tool call with an error."""


def parameters(sql: str) -> list[str]:
    """Query parameter names in order of first use, ignoring string literals."""
    return list(dict.fromkeys(_PARAM.findall(_STRING.sub("''", sql))))


def recipes(text: str, source: str) -> list[Recipe]:
    """Every `### <ID>. <title>` recipe of a skill file with its one fenced query.
    A recipe without exactly one gql or sql block raises ValueError."""
    out = []
    for m in _RECIPE.finditer(text):
        blocks = _FENCE.findall(m.group("body"))
        if len(blocks) != 1:
            raise ValueError(f"{source} {m.group('id')}: {len(blocks)} query blocks, want 1")
        sql = blocks[0].strip()
        out.append(Recipe(m.group("id"), m.group("title").strip(), source, sql, parameters(sql)))
    return out


def load_recipes(files=RECIPE_FILES) -> list[Recipe]:
    out = []
    for path in files:
        out += recipes(Path(path).read_text(encoding="utf-8"), Path(path).name)
    return out


def with_graph(sql: str, graph: str) -> str:
    """The query with the skills' graph name replaced by the target graph's."""
    return re.sub(rf"\b{re.escape(SKILL_GRAPH)}\b", graph, sql)


def _text(result) -> str:
    return "\n".join(getattr(part, "text", "") or "" for part in (result.content or []))


def payload(result) -> dict:
    """The JSON object a tool call returned; QueryError when the call failed."""
    if result.isError:
        raise QueryError(_text(result)[:500] or "tool error")
    if result.structuredContent is not None:
        return result.structuredContent
    text = _text(result)
    return json.loads(text) if text.strip() else {}


def rows_of(result) -> list[list]:
    """The rows of an execute_sql_readonly result; an empty result has no `rows` key."""
    return payload(result).get("rows", [])


class SpannerMcp:
    """execute_sql_readonly through the Spanner remote MCP server: one MCP session and one
    Spanner session, opened by `async with`."""

    def __init__(self, url: str, headers: dict[str, str], database: str):
        self.url, self.headers, self.database = url, headers, database
        self.tools: list[str] = []
        self._stack = contextlib.AsyncExitStack()
        self._mcp = None
        self._session = ""

    async def __aenter__(self):
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        http = await self._stack.enter_async_context(create_mcp_http_client(
            headers=self.headers, timeout=httpx.Timeout(120.0)))
        read, write, _session_id = await self._stack.enter_async_context(
            streamable_http_client(self.url, http_client=http))
        self._mcp = await self._stack.enter_async_context(ClientSession(read, write))
        await self._mcp.initialize()
        self.tools = [tool.name for tool in (await self._mcp.list_tools()).tools]
        created = payload(await self._mcp.call_tool("create_session", {"database": self.database}))
        self._session = created["name"]
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def query(self, sql: str, params: dict[str, str]) -> list[list]:
        from mcp.shared.exceptions import McpError

        assert self._mcp is not None, "use SpannerMcp with `async with`"
        args = {"session": self._session, "sql": sql,
                "parameters": [{"name": k, "type": {"code": "STRING"}, "value": v}
                               for k, v in params.items()]}
        try:
            result = await self._mcp.call_tool("execute_sql_readonly", args)
        except McpError as e:              # a JSON-RPC error, reported like a failed query
            raise QueryError(f"MCP error: {e}"[:500]) from e
        return rows_of(result)


async def sample_values(client, names: set[str], graph: str) -> dict[str, str]:
    """name -> sample value from FIXED or the first seed query that returns a row."""
    out = {n: FIXED[n] for n in names if n in FIXED}
    for name in sorted(names - set(out)):
        for seed in SEEDS.get(name, ()):
            try:
                rows = await client.query(with_graph(seed, graph), {})
            except QueryError:
                continue
            if rows and rows[0] and rows[0][0] not in (None, ""):
                out[name] = str(rows[0][0])
                break
    return out


async def run(client, items: list[Recipe], graph: str, placeholders: bool) -> list[Outcome]:
    """Run every recipe once with sample (or placeholder) values."""
    samples = await sample_values(client, {p for r in items for p in r.params}, graph)
    outcomes = []
    for recipe in items:
        missing = [p for p in recipe.params if p not in samples]
        if missing and not placeholders:
            outcomes.append(Outcome(recipe.id, recipe.title, recipe.source, "no sample",
                                    message="no sample for " + ", ".join(f"@{p}" for p in missing)))
            continue
        values = {p: samples.get(p, PLACEHOLDER) for p in recipe.params}
        try:
            rows = await client.query(with_graph(recipe.sql, graph), values)
        except QueryError as e:
            outcomes.append(Outcome(recipe.id, recipe.title, recipe.source, "error",
                                    message=str(e), params=values))
            continue
        outcomes.append(Outcome(recipe.id, recipe.title, recipe.source,
                                "ok" if rows else "empty", rows=len(rows), params=values))
    return outcomes


async def probe_readonly(client) -> str:
    """'' when the server refused the DML statement, else what went wrong."""
    try:
        await client.query(PROBE_DML, {})
    except QueryError:
        return ""
    return f"execute_sql_readonly accepted DML: {PROBE_DML}"


def _default_database() -> str:
    from graph_query_agent import agent
    return agent.database_path()


def _client(database: str):
    from graph_query_agent import agent
    from graph_query_agent.config import SPANNER_MCP_URL
    return SpannerMcp(SPANNER_MCP_URL, agent.spanner_headers(None), database)


def _write_json(path: str, data: dict) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


async def _main(args, make_client) -> int:
    items = load_recipes()
    database = args.database or _default_database()
    async with make_client(database) as client:
        missing_tools = [t for t in READ_TOOLS if client.tools and t not in client.tools]
        outcomes = await run(client, items, args.graph, args.placeholders)
        probe = await probe_readonly(client) if args.probe_readonly else ""
    counts = {s: sum(o.status == s for o in outcomes) for s in ("ok", "empty", "error", "no sample")}
    for o in outcomes:
        detail = f"{o.rows} rows" if o.status == "ok" else o.message
        print(f"{o.source} {o.id:<4} {o.status:<9} {detail}".rstrip())
    problems = [f"missing tool: {t}" for t in missing_tools] + ([probe] if probe else [])
    for p in problems:
        print(f"PROBLEM: {p}")
    print(f"cookbook_live: {len(outcomes)} recipes on {database}: "
          + ", ".join(f"{s} {n}" for s, n in counts.items())
          + (" (read-only probe refused)" if args.probe_readonly and not probe else ""))
    if args.json:
        _write_json(args.json, {"database": database, "graph": args.graph, "counts": counts,
                                "problems": problems,
                                "recipes": [o.__dict__ for o in outcomes]})
    return 1 if counts["error"] or problems else 0


def main(argv: list[str] | None = None, make_client=_client) -> int:
    from graph_generator import config

    parser = argparse.ArgumentParser(prog="python -m scripts.cookbook_live",
                                     description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--database", help="projects/P/instances/I/databases/D "
                        "(default: the agent's, from GOOGLE_CLOUD_PROJECT or ADC and .env)")
    parser.add_argument("--graph", default=config.GRAPH_NAME, help="property graph name")
    parser.add_argument("--placeholders", action="store_true",
                        help="give parameters without a sample a dummy value")
    parser.add_argument("--probe-readonly", action="store_true",
                        help="also check that execute_sql_readonly refuses DML")
    parser.add_argument("--json", metavar="OUT", help="write the report as JSON")
    args = parser.parse_args(argv)
    return asyncio.run(_main(args, make_client))


if __name__ == "__main__":
    sys.exit(main())
