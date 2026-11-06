# Connecting to the graph

The graph is a Cloud Spanner database. Agents reach it through Google's Spanner remote MCP server,
`https://spanner.googleapis.com/mcp`: Streamable HTTP, OAuth 2.0 with IAM, no API keys. The server is
on whenever the Spanner API is on. Its read tools are `create_session` and `execute_sql_readonly`; the
other tools administer instances, change schemas or write data and are not for this graph's agents.
Sources: Google's [Use the Spanner remote MCP server](https://docs.cloud.google.com/spanner/docs/use-spanner-mcp)
and the [execute_sql_readonly reference](https://docs.cloud.google.com/spanner/docs/reference/mcp/spanner/mcp/tools_list/execute_sql_readonly),
checked 2026-10-30.

**Access.** The caller's own Google identity, with `roles/spanner.databaseReader` on the database and
`roles/mcp.toolUser` on the project. A person's credentials also send `x-goog-user-project: <project>`
for quota, which needs `roles/serviceusage.serviceUsageConsumer` on that project (owners and editors
have it); a service account bills its own project and sends no such header.

## Claude Code

`.mcp.json` in `codedoc_python/`; it holds no secret:

```json
{
  "mcpServers": {
    "spanner": {
      "type": "http",
      "url": "https://spanner.googleapis.com/mcp",
      "headersHelper": "printf '{\"Authorization\": \"Bearer %s\", \"x-goog-user-project\": \"%s\"}' \"$(gcloud auth print-access-token)\" \"${GOOGLE_CLOUD_PROJECT:-$(gcloud config get-value project 2>/dev/null)}\""
    }
  }
}
```

- Start Claude Code in `codedoc_python/`. It reads `.mcp.json` and `.claude/settings.json` from the
  directory where the session starts, so a session started in a parent directory can load this skill
  but neither the server nor the deny rules.
- `headersHelper` runs at each connection and prints fresh headers: a gcloud access token, which lasts
  about an hour, and the project for `x-goog-user-project`, taken from `GOOGLE_CLOUD_PROJECT` in the
  environment Claude Code runs in, else from `gcloud config get-value project`.
- Claude Code asks once before it uses a project's `.mcp.json`; `/mcp` then lists `spanner`.
- `.claude/settings.json` denies the tools that write or administer: `mcp__spanner__execute_sql`,
  `mcp__spanner__commit`, `mcp__spanner__update_database_schema`, `mcp__spanner__create_database`,
  `mcp__spanner__create_instance` and `mcp__spanner__update_instance`.

## Antigravity

`.agents/mcp_config.json`:

```json
{
  "mcpServers": {
    "spanner": {
      "serverUrl": "https://spanner.googleapis.com/mcp",
      "authProviderType": "google_credentials",
      "enabledTools": ["create_session", "execute_sql_readonly"]
    }
  }
}
```

- `google_credentials` uses Application Default Credentials
  (`gcloud auth application-default login`), and `enabledTools` offers only the two read tools.
- Antigravity reads workspace skills from `.agents/skills/`. `python -m graph_generator skill` copies
  the repository's four skills (`gql`, `setup`, `analysis`, `impact`) there from `.claude/skills/`,
  file for file.
- The `agy` CLI does not read this workspace file; see the `setup` skill.

## Gemini CLI

`.gemini/settings.json`, with your project in place of `<project>`:

```json
{
  "mcpServers": {
    "spanner": {
      "httpUrl": "https://spanner.googleapis.com/mcp",
      "authProviderType": "google_credentials",
      "oauth": { "scopes": ["https://www.googleapis.com/auth/cloud-platform"] },
      "headers": { "x-goog-user-project": "<project>" },
      "includeTools": ["create_session", "execute_sql_readonly"],
      "timeout": 30000
    }
  }
}
```

`google_credentials` uses Application Default Credentials.

## Codex

`.codex/config.toml` (trusted projects) or `~/.codex/config.toml`:

```toml
[mcp_servers.spanner]
url = "https://spanner.googleapis.com/mcp"
bearer_token_env_var = "SPANNER_MCP_ACCESS_TOKEN"
env_http_headers = { "x-goog-user-project" = "GOOGLE_CLOUD_PROJECT" }
enabled_tools = ["create_session", "execute_sql_readonly"]
```

Start Codex with `GOOGLE_CLOUD_PROJECT` exported (the `x-goog-user-project` header comes from it) and
after `export SPANNER_MCP_ACCESS_TOKEN="$(gcloud auth print-access-token)"`; start it again when the
token expires (about an hour).

## ADK (graph_query_agent)

`graph_query_agent/agent.py` loads this skill folder with ADK's `SkillToolset`, offering the model
`load_skill` and `load_skill_resource`, and queries through the Spanner MCP server with
`McpToolset(connection_params=StreamableHTTPConnectionParams(url=...), tool_filter=["create_session", "execute_sql_readonly"], header_provider=...)`.
The header provider returns a fresh Application Default Credentials token, plus `x-goog-user-project`
for a person's credentials. ADK 1.29 inlines every `$ref` of an MCP tool's input schema, and the
schema of `execute_sql_readonly` is recursive (a typed value holds values), so the default conversion
never ends (`RecursionError`, seen 2026-10-30). The agent therefore declares a plain schema for the two
read tools, every parameter value a string, and sends the call to the server unchanged; an ADK agent of
your own needs the same. The agent's own instruction names the database and the graph; the schema
and the queries come from this skill. Its settings are in `graph_query_agent/config.py`, under the
pipeline's keys: `GOOGLE_CLOUD_PROJECT`, `SPANNER_INSTANCE`, `SPANNER_DATABASE`, `GRAPH_NAME` and
`GEMINI_MODEL`. `adk run graph_query_agent` and the webapp's chat (`/api/chat`) use it, and the webapp
image (the root `Dockerfile`) ships this skill folder.

## Without MCP

Any agent with a shell and gcloud can run the same GQL, with `GOOGLE_CLOUD_PROJECT` exported:

```bash
gcloud spanner databases execute-sql codedoc-python --instance=codedoc-instance \
  --project="$GOOGLE_CLOUD_PROJECT" \
  --sql="GRAPH code_graph_a MATCH (f:Files) RETURN f.path AS path LIMIT 5"
```

Run queries only. gcloud cannot bind parameters, so values go into the query text: quote them
carefully.

## Checked live

On 2026-10-30, through this server, on a test database that held this repository's schema of that
day and no rows:
- Every recipe that [cookbook.md](cookbook.md) and the impact skill's
  [impact-recipes.md](../../impact/resources/impact-recipes.md) held that day, 60 queries (F1 to F4,
  C1 to C28, I1 to I28), ran with `execute_sql_readonly` and placeholder values, with no error
  (`scripts/cookbook_live.py --placeholders --probe-readonly`).
- `tools/list` returned 16 tools. The six that write or administer (`execute_sql`, `commit`,
  `update_database_schema`, `create_database`, `create_instance`, `update_instance`) are the ones
  `.claude/settings.json` denies; the other ten only read.
- A DML statement sent to `execute_sql_readonly` was refused. A query reading a property the label
  lacks was refused, and so was one returning two columns named `fqmn` ("Ambiguous name").
- `graph_query_agent`'s own MCP tools listed the two read tools, opened a session and ran a query with
  a bound parameter.

On 2026-11-03, through this server, on a database holding the revision snapshots of one repository
(no topics, pull requests or incidents yet):
- Every recipe that [cookbook.md](cookbook.md) and
  [impact-recipes.md](../../impact/resources/impact-recipes.md) hold, 78 queries (F1 to F5, C1 to
  C28, L1 to L8, H1 to H9, I1 to I28), ran with `execute_sql_readonly` and no error.
  - With sample values (`scripts/cookbook_live.py --probe-readonly`): 35 ok, 40 empty, 3 no sample,
    0 error. The three without a sample are C8 (`@topic`), H6 (`@pr`) and H8 (`@incident`).
  - With placeholder values (`--placeholders --probe-readonly`): 35 ok, 43 empty, 0 no sample,
    0 error.
- A DML statement sent to `execute_sql_readonly` was refused again. `ML.PREDICT` on the model
  `HistoryEmbedding`, in the form H7 uses, ran through it and returned a 768-dimension vector.
- `tools/list` returned the same 16 tools.

Not checked yet: whether each answer is right (the runs count rows, they do not compare them with the
code), and a Gemini model calling the tools (`scripts/agent_ask.py`).
